# Running flows in parallel

`ct-parallel.py` starts several registered flows at the same time. Each flow is
an ordinary `ct.py run`: its own receipt, its own evidence folder, the same
pass/fail rules and the same `ct-check.py` checks. The tool only schedules
them.

```bash
python3 .clickthrough/bin/ct-parallel.py --run-id RUN_ID --target local \
  --environment 'local stack v1, seeded tenant A' --jobs 3 --timeout 300 --update \
  --all -- python3 '{test_file}'
```

- Pick flows by id (`F001 F002`), every flow (`--all`), or `-` to read ids from
  stdin. Stdin can be plain ids or the JSON from `ct-affected.py --json`:

  ```bash
  python3 .clickthrough/bin/ct-affected.py --base main --json \
    | python3 .clickthrough/bin/ct-parallel.py - --run-id RUN_ID --target local \
        --environment 'local stack v1' --update -- python3 '{test_file}'
  ```

  When ct-affected says it cannot narrow the change (`run_all`), ct-parallel
  refuses and asks for `--all`.
- After `--` comes the test command. `{flow_id}` and `{test_file}` are replaced
  for each flow; at least one of them must appear. Arguments are passed without
  a shell, as with `ct.py run`.
- `--jobs N` is how many flows run at once (default: CPU cores minus one, at
  most 4). More jobs than the machine or the product can carry produce
  timeouts that look like bugs; rerun a failure alone before it counts.
- `--timeout` is passed to every `ct.py run` (per flow, in seconds).
- `--update` is passed to every `ct.py run`. Each run writes only its own flow's
  `status`, `last_run` and `finding`, under the registry lock, so results of
  flows finishing at the same moment all survive.
- `--run-id` must be an existing run (`new-run.sh` / `ct-new-run.py`). All flows
  record under it; each gets its own attempt folder and receipt.
- Flows without a `test_file` are not run and are reported as `not_run`.

## Flows that share data: `serial_group`

Flows that change the same data, account, tenant or outside service must not
run at the same time, or they produce false failures. Give them the same
optional `serial_group` in flows.yaml:

```yaml
flows:
  - id: F010
    title: "Owner changes the billing plan"
    serial_group: billing-account-1
  - id: F011
    title: "Owner cancels the subscription"
    serial_group: billing-account-1
```

Flows of one group run one after another; flows of different groups, and flows
without a group, run alongside them up to `--jobs`. ct-parallel does not guess
which flows share data. Without a `serial_group`, it assumes they do not.

## Summary and exit code

ct-parallel prints a JSON summary:

```json
{
  "version": 1, "run_id": "...", "target": "local", "jobs": 3, "timeout_seconds": 300,
  "update": true, "interrupted": false, "exit_code": 1,
  "counts": {"pass": 5, "fail": 1, "error": 0, "not_run": 0},
  "note": "Schedule log, not evidence: ...",
  "flows": [
    {"id": "F001", "serial_group": null, "outcome": "pass", "exit_code": 0, "status": "pass",
     "duration_seconds": 4.2, "started_at": "...", "ended_at": "...", "run_id": "...",
     "result": ".clickthrough/runs/<run>/evidence/<attempt>/result.json",
     "log": ".clickthrough/runs/<run>/parallel/F001-<id>.log", "reason": null}
  ]
}
```

`outcome` per flow:

| outcome   | meaning |
|-----------|---------|
| `pass`    | `ct.py run` recorded a passing receipt |
| `fail`    | `ct.py run` recorded a failing receipt (assertion failed, crash, timeout = exit 124) |
| `error`   | the runner refused or stopped without a receipt (bad target, missing test file, registry could not be updated, interrupted); `reason` has its last error line |
| `not_run` | never started (no `test_file`, or interrupted before its turn) |

`exit_code` per flow is the `ct.py run` exit code. The tool's own exit code is
the worst outcome: `0` all passed (or nothing selected), `1` at least one
failure, `2` any `error` or `not_run`, or invalid arguments, `130` interrupted.
One flow crashing or failing never stops the others.

The summary is a log of what was started, not evidence. It never changes a
flow's result and says nothing about speed; the receipts and
`ct-check.py --require-ready` decide readiness exactly as for flows run one by
one. With `--update`, a run whose receipt was written but whose registry update
was refused (see below) is an `error`: its receipt is kept and named in `reason`.

## Ctrl-C

Ctrl-C (or SIGTERM) stops every running flow: ct-parallel signals each runner's
process group, and each `ct.py run` kills its test command's process group
before exiting. Interrupted flows record no result and leave the registry
unchanged; their partial output stays in the attempt folder. The summary is
still printed, with exit code 130.

## How `--update` edits flows.yaml

`ct.py run --update` (alone or through ct-parallel) takes the registry lock,
re-reads flows.yaml, and rewrites only this flow's `status`, `last_run` and
`finding` values in the text. Comments, blank lines, quoting and key order
elsewhere stay as they were; a missing key is added at the end of the flow's
entry. A `last_run` written as a block keeps block layout, but comments inside
the old `last_run` block are replaced with it.

It refuses, leaving flows.yaml untouched and the receipt in place, when:

- the flow's definition (steps, test file, target and so on), its target entry
  or the stubs changed while the test ran;
- the flow's entry uses YAML anchors, aliases or a merge key (`<<`), repeats a
  key, or its id appears more than once;
- the edited file would not parse to exactly the old registry with those three
  fields changed.

The message names the receipt so the result can be merged by hand.
