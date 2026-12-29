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
"""Tests for verifying load test testruns."""

from etos_load.check import RunResult, check_run

SUITE_ID = "cd37a56b-56a1-4f05-bb85-3013f093f676"
PASSED = f"""[2026-01-01 10:00:00] INFO:Suite ID: {SUITE_ID}
[2026-01-01 10:00:30] INFO:Downloading test logs
[2026-01-01 10:01:30] INFO:Test suite finished successfully
"""
FAILED = f"""[2026-01-01 10:00:00] INFO:Suite ID: {SUITE_ID}
[2026-01-01 10:01:30] ERROR:Test case failed
"""


def write_test_log(workdir, load_id, start=100.0, end=101.0, name=None):
    """Write a test log like the load test command does, as downloaded by etosctl."""
    reports = workdir.joinpath("reports")
    reports.mkdir(parents=True, exist_ok=True)
    path = reports.joinpath(name or f"etos-load_sleep-{load_id}_etos-load-{load_id}.log")
    path.write_text(f"etos-load id={load_id} host=runner start={start} end={end}\n")


def test_check_passed(tmp_path):
    """Test that a testrun with a successful result and all test logs passes."""
    tmp_path.joinpath("client.log").write_text(PASSED)
    write_test_log(tmp_path, "1.1", 100.0, 101.0)
    write_test_log(tmp_path, "1.2", 102.0, 104.0)
    result = check_run(tmp_path, 2, exit_code=0, started=90.0, finished=110.0)
    assert result.passed, result.errors
    assert result.suite_id == SUITE_ID
    assert result.timings == {
        "duration": 20.0,
        "time_to_first_test": 10.0,
        "time_after_last_test": 6.0,
    }


def test_check_times_from_client_log(tmp_path):
    """Test that start and finish times are read from the client log if not given."""
    tmp_path.joinpath("client.log").write_text(PASSED)
    write_test_log(tmp_path, "1.1")
    result = check_run(tmp_path, 1)
    assert result.passed, result.errors
    assert result.timings["duration"] == 90.0


def test_check_failed_verdict(tmp_path):
    """Test that a testrun is failed if etosctl logs an error as result."""
    tmp_path.joinpath("client.log").write_text(FAILED)
    write_test_log(tmp_path, "1.1")
    result = check_run(tmp_path, 1, exit_code=0)
    assert result.errors == ["Testrun failed: Test case failed"]


def test_check_exit_code(tmp_path):
    """Test that a non-zero exit code fails the testrun."""
    tmp_path.joinpath("client.log").write_text(PASSED)
    write_test_log(tmp_path, "1.1")
    result = check_run(tmp_path, 1, exit_code=2)
    assert result.errors == ["etosctl exited with code 2"]


def test_check_missing_and_duplicate_logs(tmp_path):
    """Test that missing and duplicate test logs fail the testrun."""
    tmp_path.joinpath("client.log").write_text(PASSED)
    write_test_log(tmp_path, "1.1")
    write_test_log(tmp_path, "1.1", name="copy-etos-load-1.1.log")
    result = check_run(tmp_path, 2)
    assert result.errors == [
        "Test log for test 1.1 was found more than once",
        "Expected 2 test logs but found 1",
    ]


def test_check_not_started(tmp_path):
    """Test that a testrun without client log or suite ID fails."""
    result = check_run(tmp_path, 1, exit_code=1)
    assert not result.passed
    assert any("Client log" in error for error in result.errors)
    tmp_path.joinpath("client.log").write_text("Could not connect\n")
    result = check_run(tmp_path, 1)
    assert any("No suite ID" in error for error in result.errors)


def test_result_roundtrip(tmp_path):
    """Test that a saved result can be loaded again."""
    tmp_path.joinpath("client.log").write_text(PASSED)
    write_test_log(tmp_path, "1.1")
    result = check_run(tmp_path, 1, exit_code=0, started=90.0, finished=110.0)
    result.save(tmp_path.joinpath("result.json"))
    assert RunResult.load(tmp_path.joinpath("result.json")) == result
