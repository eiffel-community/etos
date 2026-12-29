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
"""Tests for running load tests with etosctl."""

import json
import sys
import textwrap
import time

import pytest

from etos_load.__main__ import main
from etos_load import runner
from etos_load.runner import RunConfig, etosctl_command, run_many

FAKE_ETOSCTL = textwrap.dedent("""\
    import os, sys, time, uuid
    from pathlib import Path

    workdir = Path(sys.argv[sys.argv.index("-w") + 1])
    with open(os.environ["FAKE_ETOSCTL_STARTS"], "a") as starts:
        starts.write(f"{time.monotonic()}\\n")
    print(time.strftime("[%Y-%m-%d %H:%M:%S]") + f" INFO:Suite ID: {uuid.uuid4()}")
    time.sleep(float(os.environ.get("FAKE_ETOSCTL_SLEEP", "0")))
    if os.environ.get("FAKE_ETOSCTL_FAIL") == workdir.name:
        print(time.strftime("[%Y-%m-%d %H:%M:%S]") + " ERROR:Test case failed")
        sys.exit("Test case failed")
    reports = workdir / "reports"
    reports.mkdir(parents=True)
    now = time.time()
    (reports / "etos-load_sleep-1.1_etos-load-1.1.log").write_text(
        f"etos-load id=1.1 host=runner start={now} end={now}\\n"
    )
    print(time.strftime("[%Y-%m-%d %H:%M:%S]") + " INFO:Test suite finished successfully")
    """)


@pytest.fixture(name="etosctl")
def fixture_etosctl(tmp_path, monkeypatch):
    """Create a fake etosctl that starts and verifies a testrun with a single test."""
    script = tmp_path.joinpath("etosctl")
    script.write_text(f"#!{sys.executable}\n{FAKE_ETOSCTL}")
    script.chmod(0o755)
    starts = tmp_path.joinpath("starts")
    monkeypatch.setenv("FAKE_ETOSCTL_STARTS", str(starts))
    return script, starts


def test_etosctl_command(tmp_path):
    """Test that only the given options are passed to etosctl."""
    config = RunConfig(
        cluster="https://etos.example.com",
        identity="pkg:testrun/etos/load",
        test_suite="https://example.com/sleep-60s.yaml",
        execution_space_provider="my-provider",
        dataset=['{"a": 1}', '{"b": 2}'],
        timeout=600,
    )
    command = etosctl_command(config, tmp_path)
    assert command[:5] == ["etosctl", "-v", "testrun", "v1beta1", "start"]
    assert command[-1] == "https://etos.example.com"
    assert "--iut-provider" not in command
    assert command[command.index("--execution-space-provider") + 1] == "my-provider"
    assert command[command.index("--timeout") + 1] == "600"
    assert command.count("--dataset") == 2


def test_run_many(tmp_path, etosctl, monkeypatch):
    """Test that each testrun gets its own workspace and that failures are detected."""
    script, _ = etosctl
    monkeypatch.setenv("FAKE_ETOSCTL_FAIL", "run-2")
    config = RunConfig("https://etos.example.com", "id", "suite", etosctl=str(script))
    results = run_many(config, tmp_path.joinpath("out"), count=3, expected_tests=1)
    assert [result.name for result in results] == ["run-1", "run-2", "run-3"]
    assert [result.passed for result in results] == [True, False, True]
    assert all(result.suite_id for result in results)
    assert "Testrun failed: Test case failed" in results[1].errors
    for name in ("run-1", "run-2", "run-3"):
        assert tmp_path.joinpath("out", name, "result.json").is_file()


def test_run_many_concurrency_and_interval(tmp_path, etosctl, monkeypatch):
    """Test that the number of parallel testruns and the start interval are limited."""
    script, starts = etosctl
    monkeypatch.setenv("FAKE_ETOSCTL_SLEEP", "1")
    config = RunConfig("https://etos.example.com", "id", "suite", etosctl=str(script))
    begin = time.monotonic()
    results = run_many(
        config, tmp_path.joinpath("out"), count=4, expected_tests=1, concurrency=2, interval=0.2
    )
    assert all(result.passed for result in results)
    times = sorted(float(line) for line in starts.read_text().splitlines())
    assert all(later - earlier >= 0.15 for earlier, later in zip(times, times[1:]))
    # Two at a time, one second each.
    assert times[2] - times[0] >= 0.9
    assert time.monotonic() - begin >= 2


def test_run_many_timeout(tmp_path, etosctl, monkeypatch):
    """Test that a testrun is stopped and failed when it exceeds its timeout."""
    script, _ = etosctl
    monkeypatch.setenv("FAKE_ETOSCTL_SLEEP", "30")
    monkeypatch.setattr(runner, "ABORT_GRACE_PERIOD", 0)
    config = RunConfig("https://etos.example.com", "id", "suite", timeout=1, etosctl=str(script))
    begin = time.monotonic()
    results = run_many(config, tmp_path.joinpath("out"), count=1, expected_tests=1)
    assert time.monotonic() - begin < 10
    assert results[0].errors[0] == "Testrun timed out"
    assert results[0].exit_code != 0


def test_cli_run_and_report(tmp_path, etosctl, monkeypatch, capsys):
    """Test the run and report commands, including the exit code."""
    script, _ = etosctl
    output = tmp_path.joinpath("out")
    args = ["https://etos.example.com", "-i", "id", "-s", "suite", "--tests", "1", "-n", "2"]
    args += ["--etosctl", str(script)]
    summary = tmp_path.joinpath("summary.json")
    assert main(["run", *args, "-o", str(output), "--json", str(summary)]) == 0
    assert json.loads(summary.read_text())["passed"] == 2
    assert "Testruns: 2, passed: 2, failed: 0" in capsys.readouterr().out

    monkeypatch.setenv("FAKE_ETOSCTL_FAIL", "run-1")
    assert main(["run", *args, "-o", str(tmp_path.joinpath("out2"))]) == 1
    assert main(["report", str(output), str(tmp_path.joinpath("out2"))]) == 1
    assert main(["report", str(output)]) == 0
