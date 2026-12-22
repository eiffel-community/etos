# Copyright Axis Communications AB.
#
# For a full list of individual contributors, please see the commit history.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Get ETOS sse events."""

import logging
import time
from json import JSONDecodeError, loads
from typing import Callable, Iterable, Optional

from etos_lib.messaging.events import Error, Event, Ping, Shutdown, Unknown, parse
from urllib3.exceptions import HTTPError, MaxRetryError, ReadTimeoutError
from urllib3.poolmanager import PoolManager
from urllib3.util import Retry, Timeout

CHUNK_SIZE = 500
# The SSE server emits a ping every 15 seconds (see etos-api pkg/sse/v2alpha).
# Without a socket read timeout a half-open TCP connection (e.g. when the server
# pod is rescheduled) would leave the blocking stream read hanging forever, so the
# client would never reconnect and replay durably stored events. A read timeout of
# four missed pings detects a dead connection while tolerating transient slowness.
CONNECT_TIMEOUT = 30
READ_TIMEOUT = 60
STREAM_TIMEOUT = Timeout(connect=CONNECT_TIMEOUT, read=READ_TIMEOUT)
# Status codes that indicate a transient (non-permanent) error and should be retried.
# RETRY_AFTER_STATUS_CODES is {413, 429, 503}. 502 (Bad Gateway) and 504 (Gateway
# Timeout) are added to cover the case where the SSE server is temporarily
# unavailable, e.g. while restarting due to an upgrade or a crash.
RETRY_STATUS_CODES = Retry.RETRY_AFTER_STATUS_CODES | {502, 504}
# During the initial connection 404 is also retried, since it means the test run
# has not started yet.
INITIAL_RETRY_STATUS_CODES = RETRY_STATUS_CODES | {404}
RETRIES = Retry(
    total=None,
    read=0,
    connect=10,
    status=10,
    backoff_factor=1,
    status_forcelist=RETRY_STATUS_CODES,
)


class LogRetry(Retry):
    """A Retry class that logs progress during initial connection attempts."""

    def __init__(self, *args, **kwargs):
        """Initialize logging and attempt counter."""
        self.logger = logging.getLogger(__name__)
        self._attempt_count = 0
        super().__init__(*args, **kwargs)

    def increment(
        self, method=None, url=None, response=None, error=None, _pool=None, _stacktrace=None
    ):
        """Override increment to add logging for initial connection attempts."""
        self._attempt_count += 1
        new_retry = super().increment(method, url, response, error, _pool, _stacktrace)

        # Copy counter to new retry instance
        if hasattr(new_retry, "_attempt_count"):
            new_retry._attempt_count = self._attempt_count  # pylint: disable=protected-access

        # Log progress for 404 responses (test run not ready) at specific intervals
        is_404_response = response is not None and response.status == 404
        is_logging_interval = self._attempt_count in [4, 8, 12, 16, 20]

        if is_404_response and is_logging_interval:
            self.logger.info("Still waiting for test run to start...")

        return new_retry


class ServerShutdown(Exception):
    """Server wants the client to shut down."""


class RetryableServerError(Exception):
    """The server reported an error and the client should reconnect."""


class NonRetryableServerError(Exception):
    """The server reported an error that the client cannot recover from.

    This happens, for instance, when the events after the last received event have expired
    from the event stream, in which case reconnecting would silently lose events.
    """


class NoResponse(HTTPError):
    """Empty response from the SSE server."""


class HTTPStatusError(HTTPError):
    """A bad status request from the SSE server."""


class HTTPWrongContentType(HTTPError):
    """Wrong content type from the SSE server."""


class SSEClient:
    """A client for reading an event stream from ETOS."""

    logger = logging.getLogger(__name__)
    __connected = False
    __shutdown = False

    def __init__(self, url: str, event_filter: list) -> None:
        """Set up a connection pool and retry strategy."""
        self.url = url
        self.event_filter = event_filter
        self.last_event_id = None
        self.__pool = PoolManager(retries=RETRIES)
        self.__release: Optional[Callable] = None

    @classmethod
    def version(cls) -> str:
        """SSE protocol version."""
        return "v2alpha"

    def __connect(
        self, stream_id: str, is_initial_connection=False, traceparent: Optional[str] = None
    ) -> Iterable[bytes]:
        """Handle connection for reconnections."""
        if is_initial_connection:
            # Use LogRetry with extended retries for initial connection
            retries = LogRetry(
                total=None,
                read=0,
                connect=20,  # More attempts for initial connection
                status=20,
                backoff_factor=2,  # Exponential backoff
                backoff_max=120,  # Cap at 2 minutes
                status_forcelist=INITIAL_RETRY_STATUS_CODES,
            )
            self.logger.info("Connecting to SSE server")
            self.logger.info("Waiting for test run to start...")
        else:
            # Standard retries for reconnections
            retries = RETRIES

        return self.__do_connect(stream_id, retries, traceparent)

    def __do_connect(
        self, stream_id: str, retries: Retry, traceparent: Optional[str] = None
    ) -> Iterable[bytes]:
        """Connect to an event-stream server with the given retry policy.

        Sets the attribute `__release` which must be closed before exiting.
        """
        headers = {
            "Cache-Control": "no-cache",
            "Accept": "text/event-stream",
        }
        if self.last_event_id is not None:
            headers["Last-Event-ID"] = str(self.last_event_id)
        if traceparent is not None:
            headers["traceparent"] = traceparent

        try:
            filter_param = "&".join(f"filter={value}" for value in self.event_filter)
            url = f"{self.url}/sse/{self.version()}/events/{stream_id}?{filter_param}"
            response = self.__pool.request(
                "GET",
                url,
                headers=headers,
                preload_content=False,
                retries=retries,
                timeout=STREAM_TIMEOUT,
            )
            self.__release = response.release_conn
        except MaxRetryError as exception:
            # `MaxRetryError.reason` is the underlying exception
            if exception.reason is not None:
                raise exception.reason
            raise
        if response.status >= 400:
            raise HTTPStatusError(f"Error code {response.status} when connecting to SSE server")
        if response.status == 204:
            raise NoResponse("Empty response from the SSE server")

        content_type = response.headers.get("Content-Type", None)
        if content_type is None:
            raise HTTPWrongContentType("Server did not respond with a content type")
        if not content_type.startswith("text/event-stream"):
            raise HTTPWrongContentType(
                f"Bad content type from server: {content_type!r}, expected text/event-stream"
            )
        self.__connected = True
        return response.stream(CHUNK_SIZE, True)

    def __del__(self) -> None:
        """Make sure we release the connection on object deletion."""
        self.close()

    def close(self) -> None:
        """Close down the SSE client."""
        self.__shutdown = True
        self.reset()

    def reset(self) -> None:
        """Reset the client. Must be done before reconnecting."""
        self.__pool.clear()
        if self.__release is not None:
            self.__release()
        self.__connected = False

    def __line_buffered(self, chunks: Iterable[bytes]) -> Iterable[bytes]:
        """Read chunks from a byte feed and yield complete lines.

        A line may be split across chunks, so any trailing incomplete line is
        buffered until the rest of it arrives.
        """
        buffer = b""
        for chunk in chunks:
            if len(chunk) == 0:
                continue
            lines = (buffer + chunk).splitlines(keepends=True)
            # A trailing '\r' may be the first half of a '\r\n' line-break.
            buffer = b"" if lines[-1].endswith(b"\n") else lines.pop()
            yield from lines

    def __read(self, chunks: Iterable[bytes]) -> Iterable[str]:
        """Read chunks from a byte feed and split them into SSE event blobs."""
        feed = b""
        for line in self.__line_buffered(chunks):
            if line == b"\n":
                yield feed.decode("utf-8")
                feed = b""
            else:
                feed += line

    def __stream(self, stream: Iterable[bytes]) -> Iterable[Event]:
        """Parse a feed of bytes into a feed of events.

        Event IDs are strictly increasing, but not contiguous, so only events that have
        already been received are dropped.
        """
        for event_str in self.__read(stream):
            event = self.__parse_event(event_str)
            if isinstance(event, Ping):
                self.__update_progress(event)
                continue
            if isinstance(event, Error):
                self.__raise_server_error(event)
            if event.id is None:
                yield event
                continue
            if self.__already_received(event):
                continue  # Ignore if already received
            self.last_event_id = event.id
            yield event
            if isinstance(event, Shutdown):
                raise ServerShutdown
            time.sleep(0.001)

    def __parse_event(self, feed: str) -> Event:
        """Parse an SSE event string into an ETOS event."""
        event = {}
        for line in feed.splitlines():
            _type, value = line.split(":", 1)
            event.setdefault(_type, "")
            event[_type] += value.strip()
        try:
            event["data"] = loads(event["data"])
        except JSONDecodeError:
            pass
        except KeyError:
            self.logger.warning("Received event without data field: %r", feed)
            return Unknown()
        return parse(event)

    def __already_received(self, event: Event) -> bool:
        """Check if an even has already been received."""
        if self.last_event_id is None:
            return False
        if event.id is None:
            return False
        return event.id <= self.last_event_id

    def __update_progress(self, ping: Ping) -> None:
        """Update the last event ID from a ping.

        The server sets the ID of a ping to its position in the event stream when it has
        passed events that were not sent to this client, so that a reconnect does not need to
        scan them again.
        """
        if ping.id is None:
            return
        if self.last_event_id is None or ping.id > self.last_event_id:
            self.last_event_id = ping.id

    def __raise_server_error(self, error: Error) -> None:
        """Raise an exception for an error event, depending on whether it can be retried."""
        retry = True
        reason = error.data
        if isinstance(error.data, dict):
            retry = error.data.get("retry", True) is not False
            reason = error.data.get("reason", error.data)
        if retry:
            raise RetryableServerError(reason)
        raise NonRetryableServerError(reason)

    def event_stream(
        self,
        stream_id: str,
        end_time: Optional[float] = None,
        traceparent: Optional[str] = None,
    ) -> Iterable[Event]:
        """Follow the ETOS SSE event stream.

        :param stream_id: ID of the testrun to stream events for.
        :param end_time: Time at which to stop following the stream.
        :param traceparent: W3C trace context of the testrun, sent on every connection.
        """
        stream = []
        while not self.__shutdown:
            if end_time is not None and time.time() >= end_time:
                raise TimeoutError("Timed out!")
            while self.__connected is False:
                stream = self.__connect(
                    stream_id, is_initial_connection=not bool(stream), traceparent=traceparent
                )
                time.sleep(1)
                if not stream:
                    self.logger.warning("Failed connecting to stream. Reconnecting")
                    self.reset()
                    continue
            try:
                yield from self.__stream(stream)
                self.logger.warning("Event stream closed by the SSE server. Reconnecting")
                self.reset()
            except JSONDecodeError:
                self.logger.warning("Could not decode the event stream. Reconnecting")
                self.reset()
            except RetryableServerError as error:
                self.logger.warning("Error from the SSE server: %s. Reconnecting", error)
                self.reset()
            except NonRetryableServerError as error:
                self.logger.error("Error from the SSE server, cannot continue: %s", error)
                self.close()  # close sets __shutdown to True, exiting the while loop.
            except ServerShutdown:
                self.logger.info("SSE server has requested a shut down")
                self.close()  # close sets __shutdown to True, exiting the while loop.
            except ReadTimeoutError:
                self.logger.warning(
                    "No data from the SSE server within %ds (connection likely dead). "
                    "Reconnecting",
                    READ_TIMEOUT,
                )
                self.reset()
            except HTTPError:
                self.logger.debug("HTTP error from the SSE server, reconnecting", exc_info=True)
                self.reset()
            else:
                # The server ended the stream without a shutdown event. Without a reset the
                # client would keep reading the finished response and never reconnect.
                self.logger.warning("SSE server ended the event stream. Reconnecting")
                self.reset()
        self.logger.info("Shutting down SSE client")
