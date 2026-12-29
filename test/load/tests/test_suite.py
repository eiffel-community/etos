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
"""Tests for the load test suite generator."""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from etos_load.suite import COMMAND, count_tests, dump, generate

SUITES = Path(__file__).parent.parent.joinpath("suites")


def test_generate_unique_tests():
    """Test that each test execution gets a unique and stable ID and load ID."""
    definition = generate("load", sleep=2.5, tests=3, suites=2)
    executions = [ex for suite in definition["suites"] for ex in suite["testExecutions"]]
    assert count_tests(definition) == 6
    assert len({ex["id"] for ex in executions}) == 6
    load_ids = [ex["environment"]["environmentVariables"]["ETOS_LOAD_ID"] for ex in executions]
    assert load_ids == ["1.1", "1.2", "1.3", "2.1", "2.2", "2.3"]
    assert {ex["environment"]["environmentVariables"]["ETOS_LOAD_SLEEP"] for ex in executions} == {
        "2.5"
    }
    assert generate("load", sleep=2.5, tests=3, suites=2) == definition


def test_generate_integer_sleep():
    """Test that whole seconds are passed to the test without decimals."""
    definition = generate("load", sleep=60)
    variables = definition["suites"][0]["testExecutions"][0]["environment"]["environmentVariables"]
    assert variables["ETOS_LOAD_SLEEP"] == "60"


@pytest.mark.parametrize("path", sorted(SUITES.glob("*.yaml")), ids=lambda path: path.name)
def test_static_suites_are_generated(path):
    """Test that the static suites match the generator, so that they can be regenerated."""
    definition = yaml.safe_load(path.read_text(encoding="utf-8"))
    variables = definition["suites"][0]["testExecutions"][0]["environment"]["environmentVariables"]
    regenerated = generate(
        definition["name"],
        sleep=float(variables["ETOS_LOAD_SLEEP"]),
        tests=len(definition["suites"][0]["testExecutions"]),
        suites=len(definition["suites"]),
    )
    assert path.read_text(encoding="utf-8") == dump(regenerated)


def test_dump_is_json_compatible():
    """Test that the dumped suite only contains strings and lists where the schema wants it."""
    definition = yaml.safe_load(dump(generate("load", tests=2)))
    json.dumps(definition)
    for execution in definition["suites"][0]["testExecutions"]:
        assert all(
            isinstance(v, str) for v in execution["environment"]["environmentVariables"].values()
        )


def test_command_writes_test_log(tmp_path):
    """Test that the command writes its log when run like the test runner's executor.sh does.

    The test runner expands the command in a shell and then executes the first word with
    the rest as arguments.
    """
    env = dict(os.environ, LOG_PATH=str(tmp_path), ETOS_LOAD_ID="1.1", ETOS_LOAD_SLEEP="0")
    subprocess.run(["/bin/bash", "-c", f'run() {{ "$@"; }}; run {COMMAND}'], env=env, check=True)
    log = tmp_path.joinpath("etos-load-1.1.log").read_text(encoding="utf-8")
    assert log.startswith("etos-load id=1.1 ")
