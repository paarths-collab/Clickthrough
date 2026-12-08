# Finding flaky flows

A flow that passes sometimes is a failing flow. Users hit the failure too.
`ct-repeat.py` runs one flow several times through `ct.py run` and reports one
verdict over all attempts. An earlier failure is never discarded because a later
attempt passed: every attempt keeps its own receipt, and the report lists all of
them in order.

## Usage

```bash
python3 .clickthrough/bin/ct-repeat.py --times 5 --flow F001 --run-id RUN_ID \
  --target local --environment 'local stack v1, seeded tenant A' \
  --timeout 300 --reset-between -- python3 clickthrough-tests/F001.py
```

Arguments are the same as `ct.py run`, plus:

- `--times N`: number of attempts, 2 to 20. Anything else is refused before any
  attempt runs.
- `--reset-between`: run `ct-env.py reset` between attempts, so the reset goes
  through every check `ct-env reset` makes (see `docs/environments.md`):
  `--target` must be `local`, and that target must have `confirmed_by`,
  `data: writable-test` and a `run.base_url` on this machine; every `run.env`
  value must point at a local service or be listed under `remote_dependencies`;
  `run.reset_check`, if declared, must pass after each reset; and ct-env writes
  its data record (`.clickthrough/runs/env/<target>-data.json`). These checks
  also run once before the first attempt, so a refused reset means no attempt
  runs and the report is an `error`. `run.reset` may be a string (run under
  `bash -e -o pipefail -c`) or an array of arguments (run as given, no shell).
  It gets a minimal environment plus only the variable names listed in
  `run.env`, not the whole shell environment. If `run.reset` is not declared, or
  the reset or its data check fails or times out, the run stops with an error.
  If `flows.yaml` cannot be parsed, no attempt runs and the report is an `error`
  with the parse message. Without this flag, attempts run back to back.
- `--reset-timeout SECONDS`: how long the reset command, and then the data check,
  may each run (default 300).
  When it is exceeded the command and its process group are killed and the run
  stops with an error.

Each attempt is a normal `ct.py run` without `--update`, so each writes its own
receipt at `.clickthrough/runs/RUN_ID/evidence/<attempt>/result.json`. Nothing is
deleted or overwritten. The test command must not change the product tree
(counters, caches and logs belong outside it), or the runner rejects later
attempts as stale and the run ends with an error.

## Verdict and exit codes

| Verdict | Meaning | Exit code |
|---|---|---|
| `stable_pass` | every attempt passed | 0 |
| `flaky` | some passed, some failed | 3 |
| `stable_fail` | every attempt failed | 4 |
| `error` | infrastructure problem, no product verdict | 1 |

Usage errors (such as `--times 1`) exit 2. Only `stable_pass` exits 0.

The run never stops at the first pass. It stops early only on infrastructure
errors that make more attempts meaningless: the runner refusing the target or
a stale run identity, a missing receipt, a missing or failing reset. These are
reported as `error` with the attempts so far, never as a product failure. Those
attempts stay on disk and still count as evidence.

An infrastructure error never hides flakiness already seen. If at least one
attempt passed and at least one failed before the run stopped, the verdict is
`flaky` (exit 3) and the report carries the `error` field as well. An error
before both outcomes were seen stays `error`.

Each `ct.py` call gets `--timeout` plus 120 seconds. If it does not return in
that time, `ct-repeat.py` kills it and every process group below it, including
the test command, which `ct.py` runs in a session of its own. If the process
list cannot be read (`ps` unavailable), only `ct.py` is killed and the error says
the test may still be running.

Ctrl-C, SIGTERM and SIGHUP (a closed terminal) stop the run cleanly: the
attempt in progress is stopped with its whole process tree, as above, and
leaves no receipt. The report is still printed with the attempts already run
and `error: "interrupted"`; its verdict follows the same rule (`flaky` if both
outcomes were seen, otherwise `error`), and the exit code is 130.

The output is JSON: every attempt (number, status, exit code, receipt path), the
counts, the verdict, `registry_updated` and `next_action`.

## Recording the result

`ct-repeat.py` never writes the registry (`--update` is refused). It prints the
registry change that was not made.

- `stable_pass` or `stable_fail`: the report includes `registry_patch`, the
  fields `ct.py run --update` would have written for the last attempt. Merge it
  into the flow in `.clickthrough/flows.yaml` by hand. Do not rerun with
  `--update` to record it: that is one more attempt, and for a flaky flow it
  could contradict the verdict.
- `flaky`: do not record a pass, and do not keep only the passing receipt.
  Register the instability as a finding: set the flow to `fail` with a
  `failure_class` (`SOFTWARE_BUG`, or `TEST_DEFECT` if the test itself is racy),
  a `finding` naming the passing and the failing receipts, `last_run.result`
  pointing at a failing receipt, and a `bugs.yaml` entry.
