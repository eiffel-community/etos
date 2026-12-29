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
"""Tests for summarizing load test results."""

from etos_load.check import RunResult
from etos_load.check import TestLog as Log
from etos_load.report import format_summary, load_results, max_concurrent, percentile, summarize


def result(name, started, finished, errors=None):
    """Create a result with a single test log."""
    return RunResult(
        name=name,
        expected_tests=1,
        suite_id=f"id-{name}",
        started=started,
        finished=finished,
        tests=[Log(id="1.1", host="runner", start=started + 1, end=finished - 1)],
        errors=errors or [],
    )


def test_percentile():
    """Test the nearest-rank percentile."""
    values = [float(value) for value in range(1, 21)]
    assert percentile(values, 50) == 10.0
    assert percentile(values, 95) == 19.0
    assert percentile([3.0], 95) == 3.0


def test_max_concurrent():
    """Test that only overlapping intervals count, not intervals that only touch."""
    assert max_concurrent([]) == 0
    assert max_concurrent([(0, 10), (10, 20)]) == 1
    assert max_concurrent([(0, 10), (5, 15), (9, 30), (20, 25)]) == 3


def test_summarize():
    """Test that results are counted and failures listed."""
    results = [result("run-1", 0, 10), result("run-2", 0, 20, ["Testrun failed: boom"])]
    summary = summarize(results)
    assert (summary["total"], summary["passed"], summary["failed"]) == (2, 1, 1)
    assert summary["timings"]["duration"] == {"min": 10, "p50": 10, "p95": 20, "max": 20}
    assert summary["max_concurrent"] == {"testruns": 2, "tests": 2}
    assert summary["failures"] == [
        {"name": "run-2", "suite_id": "id-run-2", "errors": ["Testrun failed: boom"]}
    ]
    text = format_summary(summary)
    assert "Testruns: 2, passed: 1, failed: 1" in text
    assert "Max concurrent testruns: 2, tests: 2" in text
    assert "run-2 (suite ID id-run-2): Testrun failed: boom" in text


def test_load_results(tmp_path):
    """Test that results are found recursively in directories."""
    for name in ("run-1", "run-2"):
        tmp_path.joinpath(name).mkdir()
        result(name, 0, 10).save(tmp_path.joinpath(name, "result.json"))
    assert [loaded.name for loaded in load_results([tmp_path])] == ["run-1", "run-2"]
