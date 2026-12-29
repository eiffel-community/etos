# -*- coding: utf-8 -*-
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
"""Verify the result of a single load test testrun."""

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from .suite import TEST_LOG_PREFIX

CLIENT_LOG = "client.log"
RESULT_FILE = "result.json"

_SUITE_ID = re.compile(r"\bSuite ID: (\S+)")
_LOG_LINE = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] ([A-Z]+):(.*)$")
_TEST_LOG = re.compile(
    rf"^{TEST_LOG_PREFIX} id=(\S+) host=(\S+) start=(\d+(?:\.\d+)?) end=(\d+(?:\.\d+)?)$"
)


@dataclass
class TestLog:
    """A log line written by a load test execution."""

    id: str
    host: str
    start: float
    end: float


@dataclass
class RunResult:  # pylint:disable=too-many-instance-attributes
    """The result of a single load test testrun."""

    name: str
    expected_tests: int
    suite_id: Optional[str] = None
    exit_code: Optional[int] = None
    started: Optional[float] = None
    finished: Optional[float] = None
    tests: list[TestLog] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """Whether the testrun passed all checks."""
        return not self.errors

    @property
    def timings(self) -> dict[str, float]:
        """Timings in seconds.

        duration: from client start to client exit.
        time_to_first_test: from client start until the first test started.
        time_after_last_test: from the end of the last test until client exit.

        The last two compare the clock of the client host with that of the test runner
        host, so they are only as accurate as the clock synchronization between them.
        """
        timings: dict[str, float] = {}
        if self.started is None or self.finished is None:
            return timings
        timings["duration"] = self.finished - self.started
        if self.tests:
            timings["time_to_first_test"] = min(test.start for test in self.tests) - self.started
            timings["time_after_last_test"] = self.finished - max(test.end for test in self.tests)
        return timings

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON serializable dictionary."""
        data = asdict(self)
        data["passed"] = self.passed
        data["timings"] = self.timings
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RunResult":
        """Create a result from a dictionary created by to_dict."""
        return cls(
            name=data["name"],
            expected_tests=data["expected_tests"],
            suite_id=data.get("suite_id"),
            exit_code=data.get("exit_code"),
            started=data.get("started"),
            finished=data.get("finished"),
            tests=[TestLog(**test) for test in data.get("tests", [])],
            errors=list(data.get("errors", [])),
        )

    def save(self, path: Path) -> None:
        """Save the result as JSON."""
        path.write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "RunResult":
        """Load a result saved with save."""
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))


def _parse_client_log(path: Path, result: RunResult) -> None:
    """Get the suite ID, the final result and missing timestamps from an etosctl log."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    timestamps = []
    last_line = None
    for line in lines:
        match = _SUITE_ID.search(line)
        if match and result.suite_id is None:
            result.suite_id = match.group(1)
        log_line = _LOG_LINE.match(line)
        if log_line:
            timestamps.append(time.mktime(time.strptime(log_line.group(1), "%Y-%m-%d %H:%M:%S")))
            last_line = log_line
    if result.started is None and timestamps:
        result.started = timestamps[0]
    if result.finished is None and timestamps:
        result.finished = timestamps[-1]
    if result.suite_id is None:
        result.errors.append("No suite ID found in the client log, the testrun did not start")
    # etosctl logs the result description as its last line, at ERROR level if the verdict
    # was FAILED and at INFO level otherwise.
    if last_line is not None and last_line.group(2) == "ERROR":
        result.errors.append(f"Testrun failed: {last_line.group(3).strip()}")


def _parse_test_logs(workdir: Path, result: RunResult) -> None:
    """Collect the logs written by the load test executions."""
    seen: set[str] = set()
    for path in sorted(workdir.rglob(f"*{TEST_LOG_PREFIX}-*.log")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            match = _TEST_LOG.match(line.strip())
            if not match:
                continue
            test_id = match.group(1)
            if test_id in seen:
                result.errors.append(f"Test log for test {test_id} was found more than once")
                continue
            seen.add(test_id)
            result.tests.append(
                TestLog(
                    id=test_id,
                    host=match.group(2),
                    start=float(match.group(3)),
                    end=float(match.group(4)),
                )
            )
    if len(result.tests) != result.expected_tests:
        result.errors.append(
            f"Expected {result.expected_tests} test logs but found {len(result.tests)}"
        )


def check_run(  # pylint:disable=too-many-arguments
    workdir: Path,
    expected_tests: int,
    *,
    name: Optional[str] = None,
    exit_code: Optional[int] = None,
    started: Optional[float] = None,
    finished: Optional[float] = None,
    client_log: str = CLIENT_LOG,
) -> RunResult:
    """Verify a testrun from the etosctl workspace it was run in.

    :param workdir: The etosctl workspace, containing its reports and artifacts directories.
    :param expected_tests: The number of test executions in the test suite.
    :param name: Name of the run, defaults to the name of the workspace directory.
    :param exit_code: Exit code of etosctl, if known.
    :param started: Client start time as epoch, read from the client log if not set.
    :param finished: Client exit time as epoch, read from the client log if not set.
    :param client_log: The etosctl output (with -v), relative to the workspace.
    :return: The result of the testrun.
    """
    result = RunResult(
        name=name or workdir.name,
        expected_tests=expected_tests,
        exit_code=exit_code,
        started=started,
        finished=finished,
    )
    if exit_code is not None and exit_code != 0:
        result.errors.append(f"etosctl exited with code {exit_code}")
    log_path = workdir.joinpath(client_log)
    if log_path.is_file():
        _parse_client_log(log_path, result)
    else:
        result.errors.append(f"Client log {log_path} was not found")
    _parse_test_logs(workdir, result)
    return result
