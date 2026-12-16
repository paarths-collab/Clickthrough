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
- `--record`: once the attempts are done, write the verdict to
  `.clickthrough/flows.yaml` (see "Recording the result").
- `--reset-between`: run `ct-env.py reset` between attempts, so the reset goes
  through every check `ct-env reset` makes (see `docs/environments.md`):
  `--target` must be `local`, and that target must have `confirmed_by`,
  `data: writable-test` and a `run.base_url` on this machine; every `run.env`
  value must point at a local service (`remote_dependencies` do not count for a
  reset), and `run.reset` and `run.reset_check` must name no host off this machine;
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
- `--suite-command` and `--deployed-revision REV`: passed to each attempt's
  `ct.py run`, with the meaning they have there ([runner.md](runner.md),
  [parallel.md](parallel.md)).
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

Run with `--record` and `ct-repeat.py` writes the verdict over all attempts to
the flow in `.clickthrough/flows.yaml`. It writes the way `ct.py run --update`
does: under the registry lock, changing only the flow's `status`, `last_run`
and `finding`, so comments, layout and other flows stay as they are.
`--update` is refused: it would record each attempt on its own, and a later
pass would replace an earlier failure.

- `stable_pass`: the last attempt's pass.
- `stable_fail`: the last failing attempt, with the usual finding.
- `flaky`: `status: fail`, `last_run` pointing at the newest failing receipt,
  and a `finding` that names every passing and every failing receipt. A pass is
  never recorded for a flaky flow, and no receipt is deleted.
- `error`: nothing is written.

The report says what happened in `registry_updated` and, when it wrote,
`recorded`. `--record` never sets `failure_class` or a bug: for a failure or a
flaky flow, set `failure_class` (`SOFTWARE_BUG`, or `TEST_DEFECT` if the test
itself is racy) and add a `bugs.yaml` entry; the gate keeps asking for them.

The flow, its target and the stubs are read before the first attempt. If any
of them changed by the time the attempts are done, nothing is written, the
report gives `record_error` naming the receipt (as `ct.py run --update` does)
and the fields it would have written in `registry_patch`, and the exit code is
1. Repeat the run against the current `flows.yaml`.

Without `--record` the registry is never written. For `stable_pass` and
`stable_fail` the report includes `registry_patch`, the fields `ct.py run
--update` would have written for the last attempt. Do not rerun with
`--update` to record it: that is one more attempt, and could differ.

## What the readiness gate does

Rerunning a flow until it passes does not hide a failure from the gate.
`ct-check.py` treats a flow as flaky when its registry entry is an executed
pass and an executed failure of the same flow is on record with the same
product fingerprint and the same test: the same test file hash and the same
shared helpers (`test_support_sha256`). It reads both the live receipts
and the `ct-history.py` ledger, so a failing run removed by `ct-prune.py` still
counts. Receipts from `ct-repeat.py` and from single `ct.py run` calls count
alike: a `stable_pass` recorded after an earlier failure on the same product
and test is still flaky. The product is the one the pass ran on: a pass on
another product (one that went stale when the product changed back) is stale,
not flaky, and the gate only warns that the current product matches one on
which the flow failed before. A receipt that reads as a pass while the ledger
or its own `assertions.json` records it as a failure is an error, never both
outcomes.

- A P0 flow that is flaky, and any flaky flow while no current plan approval
  settles priorities, turns a READY verdict into
  `CANNOT TELL (flaky on this product and test: F001 failed in <receipt>,
  passed in <receipt>; see docs/flaky.md)`. Otherwise it is a warning.
- `ct-check.py --json` lists every flaky flow under `flaky`.
- More passes never clear it. It clears when the product, the test file or
  a shared helper changes, so the failing receipt no longer matches, or when a
  person records an excuse. A test bug fixed in a shared helper is a changed
  test, not a flaky one: with a failure on record, the gate asks a person to
  approve the change (`ct-approve.py test`) instead.
- A failing receipt whose unpassed assertions are all `outcome: not_checked`
  observed nothing and is not counted. A failing receipt with no known test or
  helper hash is counted as the same test.

### Excusing a failure caused by the environment

When a failure was caused by something outside the product and the test (the
CI runner lost its network, for example), a person can record an excuse under
`flaky` in `.clickthrough/approvals.yaml`:

```yaml
flaky:
  F001:
    excused_by: Dana Lee
    excused_on: 2026-12-08
    reason: the CI runner lost its network during that run
    receipts:
      - .clickthrough/runs/RUN_ID/evidence/ATTEMPT/result.json
```

The excuse must name a person (`excused_by`), a reason, and every failing
receipt of that flow on this product and test under `receipts`. A failure
recorded later is not in the list, so the finding comes back. `excused_on` is
optional. An excused flow no longer blocks: the gate warns, and READY names
the person and the reason. The gate cannot prove a person wrote the excuse, so
protect `approvals.yaml` with `ct-guard.py` and code review.
