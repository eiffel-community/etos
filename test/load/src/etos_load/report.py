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
"""Summarize the results of a load test."""

import math
from pathlib import Path
from typing import Any, Iterable

from .check import RESULT_FILE, RunResult


def load_results(paths: Iterable[Path]) -> list[RunResult]:
    """Load results from result files, or from directories containing result files."""
    results = []
    for path in paths:
        files = sorted(path.rglob(RESULT_FILE)) if path.is_dir() else [path]
        results.extend(RunResult.load(file) for file in files)
    return results


def percentile(values: list[float], percent: float) -> float:
    """Get a percentile of values using the nearest-rank method."""
    ordered = sorted(values)
    rank = max(1, math.ceil(percent / 100 * len(ordered)))
    return ordered[rank - 1]


def max_concurrent(intervals: Iterable[tuple[float, float]]) -> int:
    """Get the largest number of intervals that overlap at any point in time.

    Intervals that only touch, where one ends when the other starts, do not overlap.
    """
    events = []
    for start, end in intervals:
        events += [(start, 1), (end, -1)]
    # At equal times, ends (-1) sort before starts (+1).
    events.sort()
    current = highest = 0
    for _, change in events:
        current += change
        highest = max(highest, current)
    return highest


def summarize(results: list[RunResult]) -> dict[str, Any]:
    """Summarize load test results."""
    failed = [result for result in results if not result.passed]
    values: dict[str, list[float]] = {}
    for result in results:
        for name, value in result.timings.items():
            values.setdefault(name, []).append(value)
    timings = {
        name: {
            "min": min(timing),
            "p50": percentile(timing, 50),
            "p95": percentile(timing, 95),
            "max": max(timing),
        }
        for name, timing in values.items()
    }
    return {
        "total": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "timings": timings,
        "max_concurrent": {
            "testruns": max_concurrent(
                (result.started, result.finished)
                for result in results
                if result.started is not None and result.finished is not None
            ),
            "tests": max_concurrent(
                (test.start, test.end) for result in results for test in result.tests
            ),
        },
        "failures": [
            {"name": result.name, "suite_id": result.suite_id, "errors": result.errors}
            for result in failed
        ],
    }


def format_summary(summary: dict[str, Any]) -> str:
    """Format a summary created by summarize as text."""
    lines = [
        f"Testruns: {summary['total']}, passed: {summary['passed']}, "
        f"failed: {summary['failed']}"
    ]
    concurrent = summary["max_concurrent"]
    lines.append(f"Max concurrent testruns: {concurrent['testruns']}, tests: {concurrent['tests']}")
    if summary["timings"]:
        lines.append("")
        lines.append(f"{'Timing (s)':<22}{'min':>9}{'p50':>9}{'p95':>9}{'max':>9}")
        for name, timing in summary["timings"].items():
            lines.append(
                f"{name:<22}"
                + "".join(f"{timing[key]:>9.1f}" for key in ("min", "p50", "p95", "max"))
            )
    if summary["failures"]:
        lines.append("")
        lines.append("Failed testruns:")
        for failure in summary["failures"]:
            lines.append(
                f"  {failure['name']} (suite ID {failure['suite_id']}): "
                + "; ".join(failure["errors"])
            )
    return "\n".join(lines)
