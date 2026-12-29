# ETOS load tests

Lightweight load tests for ETOS. Each test execution sleeps for a configurable time and
writes a small log file, so many testruns can be started against an ETOS cluster to put it
under load without needing any real test code. Every testrun is then verified: it must
pass, and the log of each test execution must have been collected.

The tests only need a shell, `sleep` and `date` in the test runner image, so they work with
any execution space provider. ETOS still checks out an IUT for each testrun, but the tests
never use it, so configure an IUT provider that is cheap to check out.

## Installation

```bash
pip install ./test/load ./cli
```

This installs the `etos-load` command. Running testruns also needs `etosctl` from the
ETOS client (`./cli`).

## Test suites

The [suites](suites) directory contains v1beta1 test suites:

| Suite | Test executions | Sleep |
|---|---|---|
| `sleep-60s.yaml` | 1 | 60 s |
| `sleep-300s.yaml` | 1 | 300 s |
| `sleep-60s-10-tests.yaml` | 10 in one suite | 60 s |
| `sleep-60s-5-suites.yaml` | 1 in each of 5 suites | 60 s |

The time from the start of a testrun until its tests run varies between testruns. Long
sleeps make sure that the tests of many testruns run at the same time.

Other suites can be generated:

```bash
etos-load suite --name my-load --sleep 30 --tests 5 --suites 2 -o my-load.yaml
```

The test suite is given to ETOS as a URL, so host the suite file somewhere the ETOS
cluster can download it from.

Each test execution writes `etos-load-<suite>.<test>.log` to its log directory, with one
line containing its ID, the hostname of the test runner and the start and end time.

## Running a load test

```bash
etos-load run https://etos.example.com \
    --identity pkg:example/my-artifact@1.0.0 \
    --test-suite https://example.com/suites/sleep-60s.yaml \
    --count 20 --concurrency 10 --interval 5 \
    --timeout 1800
```

This starts 20 testruns with `etosctl -v testrun v1beta1 start`, at most 10 at the same
time and at least 5 seconds apart. The providers and datasets to use are passed on to
etosctl with `--iut-provider`, `--execution-space-provider`, `--log-area-provider` and
`--dataset`. The number of test executions in the suite is read from the suite URL, or can
be given with `--tests`.

Each testrun gets its own etosctl workspace in the output directory (`etos-load-results`
by default) with the etosctl output in `client.log` and its verification result in
`result.json`. A testrun that exceeds `--timeout` is aborted. A summary is printed when all
testruns are done:

```
Testruns: 20, passed: 19, failed: 1
Max concurrent testruns: 20, tests: 18

Timing (s)                  min      p50      p95      max
duration                   88.0     95.0    121.0    130.0
time_to_first_test         70.1     74.3     98.2    101.5
time_after_last_test       16.2     18.9     20.3     22.0

Failed testruns:
  run-07 (suite ID 0b3c...): Expected 1 test logs but found 0
```

The command exits with a non-zero exit code if any testrun failed. Use `--json` to also
write the summary to a file.

### Timings

`Max concurrent` is the largest number of testruns (etosctl running) and of test
executions that were running at the same time.

- `duration`: from the start of etosctl until it exited.
- `time_to_first_test`: from the start of etosctl until the first test execution started.
- `time_after_last_test`: from the end of the last test execution until etosctl exited,
  which includes collecting the logs.

The last two compare the clocks of the client host and the test runner hosts, so they are
only as accurate as the clock synchronization between those hosts.

## Running testruns in other ways

To spread the load over several hosts, for example from parallel CI jobs, start each
testrun with etosctl directly and verify it with `etos-load check`:

```bash
mkdir -p workspace
etosctl -v testrun v1beta1 start -w workspace \
    -i pkg:example/my-artifact@1.0.0 \
    -s https://example.com/suites/sleep-60s.yaml \
    https://etos.example.com > workspace/client.log 2>&1
etos-load check workspace --tests 1 --exit-code $?
```

`etosctl` must run with `-v` so that the client log contains the suite ID and the result.
`check` writes `result.json` to the workspace. Collect the workspaces, or only their
`result.json` files, and summarize them with:

```bash
etos-load report results/
```

## Development

```bash
cd test/load
tox
```
