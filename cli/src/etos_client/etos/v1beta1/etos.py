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
"""ETOS v1beta1."""

import logging
import shutil
import signal
import time
from json import JSONDecodeError
from pathlib import Path
from types import FrameType
from typing import Optional
from uuid import uuid4

from etos_lib.lib.http import Http
from requests.exceptions import HTTPError, ReadTimeout, RequestException
from urllib3.util import Retry

from etos_lib.messaging.types import Conclusion, Result, Verdict

from etos_client.etos.v1beta1.schema.request import RequestSchema
from etos_client.etos.v1beta1.schema.response import ResponseSchema
from etos_client.etos.v1beta1.test_run import TestRun as V1Beta1TestRun
from etos_client.shared.baggage import Baggage
from etos_client.shared.downloader import Downloader
from etos_client.shared.utilities import directories
from etos_client.sse.v2alpha.client import SSEClient as SSEV2AlphaClient

# Max total time for a ping request including delays with backoff factor 0.5 will be:
# 0.5 + 1.5 + 3.5 + 7.5 + 15.5 = 28.5 (seconds)
HTTP_RETRY_PARAMETERS = Retry(
    total=5,  # limit the total number of retries only (regardless of error type)
    connect=None,
    read=None,
    status_forcelist=[500, 502, 503, 504],  # Common temporary error status codes
    backoff_factor=0.5,
    raise_on_redirect=True,  # Raise an exception if too many redirects
)

# (connect, read) timeouts in seconds for the start request. The API downloads and validates
# the test suite, looks up the artifact and creates the testrun before it responds, which
# depends on external services and can take well over 10 seconds.
START_REQUEST_TIMEOUT = (10, 120)


class _EtosSignalInterrupt(KeyboardInterrupt):
    """Represent a SIGINT or SIGTERM received while waiting for an ETOS run."""

    def __init__(self, signum: int) -> None:
        """Store the signal that interrupted the run."""
        self.signum = signum
        super().__init__(signal.Signals(signum).name)


class Etos:
    """Handle communication with ETOS v1beta1."""

    version = "v1beta1"
    logger = logging.getLogger(__name__)
    start_response = ResponseSchema
    start_request = RequestSchema

    def __init__(self, args: dict, sse_client: SSEV2AlphaClient):
        """Set up sse client and cluster variables."""
        self.correlation_id = str(uuid4())
        self.logger.info("Correlation ID for this ETOS testrun: %s", self.correlation_id)
        self.args = args
        self.cluster = args.get("<cluster>")
        assert self.cluster is not None
        self.sse_client = sse_client
        self.baggage = Baggage.from_env()
        self.baggage.add("correlation_id", self.correlation_id)
        self.logger.info("Running ETOS version %s", self.version)

    @property
    def headers(self) -> dict:
        """Generate and return headers for ETOS requests."""
        headers = {}
        try:
            headers["baggage"] = self.baggage.string
        except ValueError:
            self.logger.warning("Baggage size limit exceeded, dropping baggage")
        return headers

    def run(self) -> Result:
        """Run ETOS v1beta1."""
        error = self.__check()
        if error is not None:
            return Result(
                verdict=Verdict.INCONCLUSIVE, conclusion=Conclusion.FAILED, description=error
            )
        response, error = self.__start()
        if error is not None:
            return Result(
                verdict=Verdict.INCONCLUSIVE, conclusion=Conclusion.FAILED, description=error
            )
        assert response is not None
        return self.__wait(response)

    def __start(self) -> tuple[Optional[ResponseSchema], Optional[str]]:
        """Trigger ETOS, retrying with the same idempotency key on non-client errors."""
        request = self.start_request.from_args(self.args)
        self.baggage.add("parent_activity", request.parent_activity)
        url = f"{self.cluster}/api/{self.version}/testrun"
        self.logger.info("Triggering ETOS using %r", url)

        response_json = {}
        http = Http(
            retry=HTTP_RETRY_PARAMETERS.new(allowed_methods={"POST"}), timeout=START_REQUEST_TIMEOUT
        )
        headers = self.headers
        idempotency_key = str(uuid4())
        headers["Idempotency-Key"] = idempotency_key
        interrupt_signals = (signal.SIGINT, signal.SIGTERM)
        original_handlers = {signum: signal.getsignal(signum) for signum in interrupt_signals}

        def handle_interrupt(signum: int, _frame: Optional[FrameType]) -> None:
            raise _EtosSignalInterrupt(signum)

        try:
            for signum in interrupt_signals:
                signal.signal(signum, handle_interrupt)
            response = http.post(url, json=request.model_dump(), headers=headers)
        except ReadTimeout:
            self.logger.error("Timed out waiting for ETOS to respond to the start request.")
            if self.__abort_start(idempotency_key):
                return None, (
                    "Timed out waiting for ETOS to respond to the start request. The start "
                    "request was aborted, so no testrun will be executed."
                )
            return None, (
                "Timed out waiting for ETOS to respond to the start request. The testrun may "
                "still have been created, please contact ETOS support with correlation ID "
                f"{self.correlation_id}"
            )
        except _EtosSignalInterrupt as interrupt:
            self.logger.info(
                "Received %s; requesting ETOS to abort the start request.",
                signal.Signals(interrupt.signum).name,
            )
            for signum in interrupt_signals:
                signal.signal(signum, signal.SIG_IGN)
            self.__abort_start(idempotency_key)
            raise SystemExit(128 + interrupt.signum) from None
        finally:
            for signum, handler in original_handlers.items():
                signal.signal(signum, handler)
        try:
            response.raise_for_status()
            response_json = response.json()
        except HTTPError:
            self.logger.error("Failed to start ETOS.")
            if response.status_code == 502:
                return None, (
                    "ETOS start returned HTTP 502 Bad Gateway. The testrun may already exist; "
                    f"contact ETOS support with correlation ID {self.correlation_id}"
                )
            try:
                response_json = response.json()
            except JSONDecodeError:
                self.logger.info("Raw response from ETOS: %r", response.text)
                response_json = {}
            detail = response_json.get(
                "detail", "Unknown error from ETOS, please contact ETOS support"
            )
            if isinstance(detail, list):
                # FastAPI 422 validation errors return detail as a list of dicts.
                # Extract user-friendly messages from them.
                detail = "; ".join(
                    err.get("msg", str(err)) if isinstance(err, dict) else str(err)
                    for err in detail
                )
            elif not isinstance(detail, str):
                detail = str(detail)
            return None, detail
        return self.start_response.from_response(response_json), None

    def __abort_start(self, idempotency_key: str) -> bool:
        """Request that ETOS abort a start request that may still be running.

        :param idempotency_key: The Idempotency-Key of the start request.
        :return: True if ETOS confirmed that the start request is aborted.
        """
        url = f"{self.cluster}/api/{self.version}/testrun/start/{idempotency_key}"
        self.logger.info("Requesting ETOS start request abort using %r", url)
        http = Http(retry=HTTP_RETRY_PARAMETERS, timeout=START_REQUEST_TIMEOUT)
        try:
            abort_response = http.delete(url, headers=self.headers)
            if abort_response.status_code in (404, 405):
                self.logger.warning("This ETOS cluster does not support aborting start requests.")
                return False
            abort_response.raise_for_status()
        except RequestException as error:
            self.logger.error("Failed to abort ETOS start request: %s", error)
            return False
        return True

    def __abort(self, response: ResponseSchema) -> None:
        """Request that ETOS abort the active testrun."""
        url = f"{self.cluster}/api/{self.version}/testrun/{response.tercc}"
        self.logger.info("Requesting ETOS testrun abort using %r", url)
        http = Http(retry=HTTP_RETRY_PARAMETERS, timeout=START_REQUEST_TIMEOUT)
        abort_response = http.delete(url, headers=self.headers)
        abort_response.raise_for_status()

    def __wait(self, response: ResponseSchema) -> Result:
        """Wait for ETOS to finish."""
        report_dir, artifact_dir = directories(self.args)

        log_downloader = Downloader()
        clear_queue = True
        interrupt_signals = (signal.SIGINT, signal.SIGTERM)
        original_handlers = {signum: signal.getsignal(signum) for signum in interrupt_signals}
        interrupted_signal: Optional[int] = None

        def handle_interrupt(signum: int, _frame: Optional[FrameType]) -> None:
            raise _EtosSignalInterrupt(signum)

        log_downloader.start()
        end = time.time() + 24 * 60 * 60  # 24 hours

        test_run = V1Beta1TestRun(log_downloader, report_dir, artifact_dir)
        test_run.setup_logging(self.args["-v"])
        result = None
        try:
            for signum in interrupt_signals:
                signal.signal(signum, handle_interrupt)
            while time.time() < end:
                try:
                    result = self.__track(test_run, response, end)
                    break
                except SystemExit as exit:
                    clear_queue = False
                    result = Result(
                        verdict=Verdict.INCONCLUSIVE,
                        conclusion=Conclusion.FAILED,
                        description=str(exit),
                    )
                    break
        except _EtosSignalInterrupt as interrupt:
            interrupted_signal = interrupt.signum
            clear_queue = False
            self.logger.info(
                "Received %s; requesting ETOS to abort the active testrun.",
                signal.Signals(interrupt.signum).name,
            )
            for signum in interrupt_signals:
                signal.signal(signum, signal.SIG_IGN)
            try:
                self.__abort(response)
            except RequestException as error:
                self.logger.error("Failed to abort ETOS testrun: %s", error)
        finally:
            for signum, handler in original_handlers.items():
                signal.signal(signum, handler)
            log_downloader.stop(clear_queue)
            log_downloader.join()

        self.logger.info(
            "Downloaded a total of %d logs from test runners", len(log_downloader.downloads)
        )
        log_downloader.reconciler.log_summary()
        self.logger.info("Archiving reports.")
        shutil.make_archive(
            str(artifact_dir.joinpath("reports").relative_to(Path.cwd())), "zip", report_dir
        )
        self.logger.info("Reports: %s", report_dir)
        self.logger.info("Artifacts: %s", artifact_dir)

        if interrupted_signal is not None:
            self.logger.info("ETOS was interrupted")
            raise SystemExit(128 + interrupted_signal)
        if log_downloader.failed or log_downloader.reconciler.missing():
            return Result(
                verdict=Verdict.INCONCLUSIVE,
                conclusion=Conclusion.FAILED,
                description="ETOS logs did not download succesfully",
            )
        if result is not None:
            return result
        return Result(
            verdict=Verdict.INCONCLUSIVE,
            conclusion=Conclusion.INCONCLUSIVE,
            description="Got no result from ETOS so could not determine test result.",
        )

    def __track(self, test_run: V1Beta1TestRun, response: ResponseSchema, end: float) -> Result:
        """Track a testrun."""
        shutdown = test_run.track(
            self.sse_client,
            response,
            end,
        )
        # shutdown.data is already an etos_lib.messaging.types.Result.
        return shutdown.data

    def __check(self) -> Optional[str]:
        """Check connection to ETOS."""
        url = f"{self.cluster}/api/selftest/ping"
        self.logger.info("Checking connection to ETOS at %r.", url)
        http = Http(retry=HTTP_RETRY_PARAMETERS, timeout=5)
        response = http.get(url, headers=self.headers)
        try:
            response.raise_for_status()
        except HTTPError:
            return "Connection failed, please check your connection or contact ETOS support"
        self.logger.info("Connection successful.")
        return None
