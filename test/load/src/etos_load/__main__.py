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
"""Command line interface for ETOS load tests."""

import argparse
import json
import logging
import sys
import urllib.request
from pathlib import Path
from typing import Optional

import yaml

from .check import RESULT_FILE, check_run
from .report import format_summary, load_results, summarize
from .runner import RunConfig, run_many
from .suite import DEFAULT_TEST_RUNNER, count_tests, dump, generate


def _suite(args: argparse.Namespace) -> int:
    """Generate a load test suite."""
    definition = generate(
        args.name,
        sleep=args.sleep,
        tests=args.tests,
        suites=args.suites,
        test_runner=args.test_runner,
    )
    if args.output:
        Path(args.output).write_text(dump(definition), encoding="utf-8")
    else:
        sys.stdout.write(dump(definition))
    return 0


def _expected_tests(test_suite: str, tests: Optional[int]) -> int:
    """Get the number of test executions, from arguments or by downloading the suite."""
    if tests is not None:
        return tests
    if not test_suite.startswith(("http://", "https://")):
        raise SystemExit("--tests is required when --test-suite is not an HTTP(S) URL")
    with urllib.request.urlopen(test_suite, timeout=60) as response:
        return count_tests(yaml.safe_load(response.read()))


def _report(results_paths: list[Path], json_output: Optional[str]) -> int:
    """Print a summary of results and return the exit code."""
    summary = summarize(load_results(results_paths))
    print(format_summary(summary))
    if json_output:
        Path(json_output).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return 0 if summary["total"] > 0 and summary["failed"] == 0 else 1


def _run(args: argparse.Namespace) -> int:
    """Run a load test."""
    config = RunConfig(
        cluster=args.cluster,
        identity=args.identity,
        test_suite=args.test_suite,
        iut_provider=args.iut_provider,
        execution_space_provider=args.execution_space_provider,
        log_area_provider=args.log_area_provider,
        dataset=args.dataset,
        timeout=args.timeout,
        etosctl=args.etosctl,
    )
    output = Path(args.output)
    run_many(
        config,
        output,
        count=args.count,
        expected_tests=_expected_tests(args.test_suite, args.tests),
        concurrency=args.concurrency,
        interval=args.interval,
    )
    return _report([output], args.json)


def _check(args: argparse.Namespace) -> int:
    """Verify a testrun that was started outside of the load test driver."""
    workdir = Path(args.workspace)
    result = check_run(workdir, args.tests, exit_code=args.exit_code, client_log=args.client_log)
    result.save(workdir.joinpath(RESULT_FILE))
    if result.passed:
        print(f"Testrun {result.name} (suite ID {result.suite_id}) passed")
        return 0
    print(f"Testrun {result.name} (suite ID {result.suite_id}) failed:")
    for error in result.errors:
        print(f"  {error}")
    return 1


def parser() -> argparse.ArgumentParser:
    """Create the argument parser."""
    root = argparse.ArgumentParser(prog="etos-load", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)

    suite = commands.add_parser("suite", help="Generate a v1beta1 load test suite.")
    suite.add_argument("--name", default="etos-load", help="Name of the suite definition.")
    suite.add_argument("--sleep", type=float, default=1, help="Seconds that each test sleeps.")
    suite.add_argument("--tests", type=int, default=1, help="Test executions per suite.")
    suite.add_argument("--suites", type=int, default=1, help="Number of suites.")
    suite.add_argument("--test-runner", default=DEFAULT_TEST_RUNNER, help="Test runner image.")
    suite.add_argument("-o", "--output", help="Write to this file instead of stdout.")
    suite.set_defaults(func=_suite)

    run = commands.add_parser("run", help="Start testruns with etosctl and verify them.")
    run.add_argument("cluster", help="URL of the ETOS cluster.")
    run.add_argument("-i", "--identity", required=True, help="Artifact to test, purl or ID.")
    run.add_argument(
        "-s", "--test-suite", required=True, help="Load test suite, URL or name, for etosctl."
    )
    run.add_argument(
        "--tests",
        type=int,
        help="Test executions in the suite. Counted from the suite if it is an HTTP(S) URL.",
    )
    run.add_argument("-n", "--count", type=int, default=1, help="Number of testruns.")
    run.add_argument(
        "-c", "--concurrency", type=int, help="Maximum testruns at a time. Default: --count."
    )
    run.add_argument(
        "--interval", type=float, default=0, help="Minimum seconds between testrun starts."
    )
    run.add_argument("--iut-provider", help="IUT provider for etosctl.")
    run.add_argument("--execution-space-provider", help="Execution space provider for etosctl.")
    run.add_argument("--log-area-provider", help="Log area provider for etosctl.")
    run.add_argument(
        "--dataset", action="append", default=[], help="Dataset for etosctl, can be repeated."
    )
    run.add_argument("--timeout", type=int, help="Maximum seconds for each testrun.")
    run.add_argument("-o", "--output", default="etos-load-results", help="Results directory.")
    run.add_argument("--json", help="Also write the summary as JSON to this file.")
    run.add_argument("--etosctl", default="etosctl", help="The etosctl executable.")
    run.set_defaults(func=_run)

    check = commands.add_parser(
        "check", help="Verify a testrun that was started with 'etosctl -v testrun v1beta1 start'."
    )
    check.add_argument("workspace", help="The etosctl workspace of the testrun.")
    check.add_argument(
        "--tests", type=int, required=True, help="Test executions in the load test suite."
    )
    check.add_argument(
        "--client-log",
        default="client.log",
        help="etosctl output, relative to the workspace. Default: client.log.",
    )
    check.add_argument("--exit-code", type=int, help="Exit code of etosctl, if known.")
    check.set_defaults(func=_check)

    report = commands.add_parser("report", help="Summarize results of earlier testruns.")
    report.add_argument("results", nargs="+", type=Path, help="Result files or directories.")
    report.add_argument("--json", help="Also write the summary as JSON to this file.")
    report.set_defaults(func=lambda args: _report(args.results, args.json))
    return root


def main(argv: Optional[list[str]] = None) -> int:
    """Run the etos-load command line interface."""
    args = parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] %(levelname)s:%(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
