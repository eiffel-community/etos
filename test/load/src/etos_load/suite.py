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
"""Generate ETOS v1beta1 load test suites."""

import shlex
import uuid
from typing import Any

import yaml

DEFAULT_TEST_RUNNER = "ghcr.io/eiffel-community/etos-base-test-runner:ubuntu-noble"
TEST_LOG_PREFIX = "etos-load"
# Each test execution sleeps and then writes a single line to its own log file.
# The check command uses these files to verify that every test ran and to get timings.
SCRIPT = (
    'start=$(date +%s.%N) && sleep "$ETOS_LOAD_SLEEP" && end=$(date +%s.%N) && '
    f'echo "{TEST_LOG_PREFIX} id=$ETOS_LOAD_ID host=$(hostname) start=$start end=$end" '
    f'> "${{LOG_PATH:-.}}/{TEST_LOG_PREFIX}-$ETOS_LOAD_ID.log"'
)
# The test runner executes the first word of the command as a program, with the rest
# as its arguments, so the script must run in its own shell.
COMMAND = f"bash -c {shlex.quote(SCRIPT)}"
_ID_NAMESPACE = uuid.UUID("6f1f4a8e-3d0b-4c55-9a51-2b8f0c7d9e14")


def _format_seconds(seconds: float) -> str:
    """Format seconds for the sleep command, without a trailing '.0' for whole seconds."""
    return str(int(seconds)) if float(seconds).is_integer() else str(seconds)


def generate(
    name: str,
    sleep: float = 1,
    tests: int = 1,
    suites: int = 1,
    test_runner: str = DEFAULT_TEST_RUNNER,
) -> dict[str, Any]:
    """Generate a load test suite definition.

    :param name: Name of the suite definition.
    :param sleep: Seconds that each test execution sleeps.
    :param tests: Number of test executions in each suite.
    :param suites: Number of suites in the definition.
    :param test_runner: Test runner container image to execute the tests in.
    :return: A v1beta1 suite definition.
    """
    if sleep < 0:
        raise ValueError("sleep must not be negative")
    if tests < 1 or suites < 1:
        raise ValueError("tests and suites must be at least 1")
    definition: dict[str, Any] = {"name": name, "schemaVersion": "v1beta1", "suites": []}
    for suite_index in range(1, suites + 1):
        executions = []
        for test_index in range(1, tests + 1):
            load_id = f"{suite_index}.{test_index}"
            executions.append(
                {
                    "id": str(uuid.uuid5(_ID_NAMESPACE, f"{name}/{load_id}")),
                    "testCase": {"id": f"{TEST_LOG_PREFIX}/sleep-{load_id}", "version": "v1"},
                    "execution": {"command": COMMAND},
                    "environment": {
                        "testRunner": test_runner,
                        "environmentVariables": {
                            "ETOS_LOAD_ID": load_id,
                            "ETOS_LOAD_SLEEP": _format_seconds(sleep),
                        },
                    },
                }
            )
        definition["suites"].append({"priority": 1, "testExecutions": executions})
    return definition


def dump(definition: dict[str, Any]) -> str:
    """Dump a suite definition as YAML."""
    return yaml.safe_dump(definition, sort_keys=False, width=1000)


def count_tests(definition: dict[str, Any]) -> int:
    """Count the test executions in a suite definition."""
    return sum(len(suite.get("testExecutions", [])) for suite in definition.get("suites", []))
