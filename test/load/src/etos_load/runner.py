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
"""Start many ETOS testruns with etosctl and verify them."""

import logging
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .check import CLIENT_LOG, RESULT_FILE, RunResult, check_run

# Time that etosctl gets to abort its testrun after the driver timeout, before it is killed.
ABORT_GRACE_PERIOD = 120


@dataclass
class RunConfig:  # pylint:disable=too-many-instance-attributes
    """Arguments for each etosctl testrun."""

    cluster: str
    identity: str
    test_suite: str
    iut_provider: Optional[str] = None
    execution_space_provider: Optional[str] = None
    log_area_provider: Optional[str] = None
    dataset: list[str] = field(default_factory=list)
    timeout: Optional[int] = None
    etosctl: str = "etosctl"


def etosctl_command(config: RunConfig, workdir: Path) -> list[str]:
    """Build the etosctl command for a testrun."""
    command = [
        config.etosctl,
        "-v",
        "testrun",
        "v1beta1",
        "start",
        "-i",
        config.identity,
        "-s",
        config.test_suite,
        "-w",
        str(workdir),
    ]
    for option, value in (
        ("--iut-provider", config.iut_provider),
        ("--execution-space-provider", config.execution_space_provider),
        ("--log-area-provider", config.log_area_provider),
        ("--timeout", config.timeout),
    ):
        if value is not None:
            command.extend([option, str(value)])
    for dataset in config.dataset:
        command.extend(["--dataset", dataset])
    command.append(config.cluster)
    return command


def run_one(config: RunConfig, workdir: Path, expected_tests: int) -> RunResult:
    """Run a single testrun with etosctl in workdir and verify it."""
    logger = logging.getLogger(__name__)
    workdir.mkdir(parents=True, exist_ok=True)
    workdir = workdir.resolve()
    command = etosctl_command(config, workdir)
    started = time.time()
    timed_out = False
    with workdir.joinpath(CLIENT_LOG).open("w", encoding="utf-8") as client_log:
        # etosctl requires its workspace to be relative to the current directory.
        with subprocess.Popen(
            command, cwd=workdir, stdout=client_log, stderr=subprocess.STDOUT
        ) as process:
            wait = None if config.timeout is None else config.timeout + ABORT_GRACE_PERIOD
            try:
                exit_code: Optional[int] = process.wait(timeout=wait)
            except subprocess.TimeoutExpired:
                timed_out = True
                logger.warning("Testrun %s timed out, aborting it", workdir.name)
                # etosctl aborts the testrun in ETOS when it receives SIGTERM.
                process.send_signal(signal.SIGTERM)
                try:
                    exit_code = process.wait(timeout=ABORT_GRACE_PERIOD)
                except subprocess.TimeoutExpired:
                    process.kill()
                    exit_code = process.wait()
    result = check_run(
        workdir,
        expected_tests,
        exit_code=exit_code,
        started=started,
        finished=time.time(),
    )
    if timed_out:
        result.errors.insert(0, "Testrun timed out")
    result.save(workdir.joinpath(RESULT_FILE))
    logger.info(
        "Testrun %s (suite ID %s) %s",
        result.name,
        result.suite_id,
        "passed" if result.passed else "failed: " + "; ".join(result.errors),
    )
    return result


def run_many(  # pylint:disable=too-many-arguments
    config: RunConfig,
    output: Path,
    *,
    count: int,
    expected_tests: int,
    concurrency: Optional[int] = None,
    interval: float = 0,
) -> list[RunResult]:
    """Run testruns in parallel and verify them.

    :param config: Arguments for each testrun.
    :param output: Directory where each testrun gets its own workspace.
    :param count: Total number of testruns.
    :param expected_tests: The number of test executions in the test suite.
    :param concurrency: Maximum number of testruns at the same time, defaults to count.
    :param interval: Minimum number of seconds between two testrun starts.
    :return: The results of all testruns, in start order.
    """
    if count < 1:
        raise ValueError("count must be at least 1")
    if concurrency is not None and concurrency < 1:
        raise ValueError("concurrency must be at least 1")
    logger = logging.getLogger(__name__)
    slots = threading.Semaphore(concurrency or count)
    results: list[Optional[RunResult]] = [None] * count
    width = len(str(count))

    def worker(index: int) -> None:
        workdir = output.joinpath(f"run-{index + 1:0{width}d}")
        try:
            results[index] = run_one(config, workdir, expected_tests)
        except Exception as exception:  # pylint:disable=broad-exception-caught
            logger.exception("Could not run testrun %s", workdir.name)
            result = RunResult(
                name=workdir.name,
                expected_tests=expected_tests,
                errors=[f"Could not run testrun: {exception}"],
            )
            workdir.mkdir(parents=True, exist_ok=True)
            result.save(workdir.joinpath(RESULT_FILE))
            results[index] = result
        finally:
            slots.release()

    threads = []
    last_start = None
    for index in range(count):
        slots.acquire()  # pylint:disable=consider-using-with
        if last_start is not None:
            time.sleep(max(0.0, last_start + interval - time.monotonic()))
        last_start = time.monotonic()
        logger.info("Starting testrun %d of %d", index + 1, count)
        thread = threading.Thread(target=worker, args=(index,), name=f"run-{index + 1}")
        thread.start()
        threads.append(thread)
    for thread in threads:
        thread.join()
    return [result for result in results if result is not None]
