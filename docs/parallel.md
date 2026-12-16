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
  refuses and asks for `--all`. A report with `"verdict": "ERROR"` is refused
  as "ct-affected failed: <its error>"; fix that error (often a bad base ref)
  rather than running everything. `--affected-since REF` (below) does both
  steps in one command.
- After `--` comes the test command. `{flow_id}` and `{test_file}` are replaced
  for each flow; at least one of them must appear. Only `{test_file}` binds the
  run to the flow's test: a pass from a command that names only `{flow_id}`
  (a dispatcher script) is recorded but does not count toward READY, because
  the receipt cannot show which test ran (see `--suite-command` in runner.md). Arguments are passed without
  a shell, as with `ct.py run`. The values come from flows.yaml as read just
  before that flow starts, not when ct-parallel started, and ct-parallel passes
  that flow's definition digest to `ct.py run --expect-flow-sha256`: if the flow
  (its `test_file` or any other field) changes between that read and the start,
  the runner refuses and nothing is recorded, so a receipt never names a test
  file the command did not run. Independently, `ct.py run` refuses any command
  with an argument naming another flow's `test_file` (one that is not this
  flow's own).
- Flow ids must be strings and `test_file` a path string; anything else is a
  usage error (exit 2) before any flow starts.
- `--jobs N` is how many flows run at once (default: CPU cores minus one, at
  most 4). More jobs than the machine or the product can carry produce
  timeouts that look like bugs; rerun a failure alone before it counts.
- `--timeout` is passed to every `ct.py run` (per flow, in seconds).
- `--deadline SECONDS` limits the whole batch. A flow starts only while its
  `--timeout` plus 15 seconds is left; the rest become `not_run` with reason
  `deadline: not enough time left`. A flow still running when the deadline
  passes is stopped as for SIGTERM and becomes `error` with reason `deadline`.
  Either way the summary has `deadline_reached: true` and the exit code is 2.
  An agent should set `--deadline` below its own tool-call time limit (stopping
  can take up to 10 more seconds), or run ct-parallel in the background:
  a harness that kills ct-parallel hard leaves its runners going, and they
  record results nobody reports.
- `--update` is passed to every `ct.py run`. Each run writes only its own flow's
  `status`, `last_run` and `finding`, under the registry lock, so results of
  flows finishing at the same moment all survive.
- `--suite-command` is passed to every `ct.py run`. Give it when one command
  runs each flow's test without naming its `test_file` (for example
  `-- npm test -- --grep '{flow_id}'`). Without it such a pass is recorded but
  never counts toward READY, because nothing shows the flow's own test ran;
  with it the receipt records `suite_command: true`, and the gate counts the
  pass only when `ct-check.py --accept-suite-command` (or `ct-parallel.py
  --gate --accept-suite-command`, which passes it on) is given, never for a
  flow with a failure on record or a fixed bug, and says in the READY verdict
  that it rests on a suite command (see [runner.md](runner.md)). A command that
  does name each test file does not need it.
- `--deployed-revision REV` is passed to every `ct.py run`: what a staging or
  production `--target` runs, as you state it. The receipt records it and the
  gate repeats it as stated, not verified. A local run refuses it.
- `--run-id` must be an existing run (`new-run.sh` / `ct-new-run.py`), or give
  `--new-run` to create one (`ct-new-run.py --mode recheck`); exactly one of the
  two. All flows record under it; each gets its own attempt folder and receipt.
- Flows without a `test_file` are not run and are reported as `not_run`.
- A flow whose `target:` in flows.yaml is not `--target` (`ct.py run` refuses
  it) is not run either: `not_run` with reason `declared for target staging, not
  local`. Picked up by `--all`, `--affected-since` or `--needs-run`, it does not
  change the exit code; named by id (or on stdin), it gives exit 2 like any flow
  that was asked for and not run.

## One command: run what a change affects, then the gate

```bash
python3 .clickthrough/bin/ct-parallel.py --affected-since main --new-run --gate --update \
  --target local --environment 'local stack v1' -- python3 '{test_file}'
```

- `--affected-since REF` runs the flows `ct-affected.py --base REF` selects.
  When it cannot narrow the change, every flow runs and the summary records
  `selection.verdict: "CANNOT NARROW"` with the files that caused it. When
  ct-affected fails (a ref that does not exist, no Git repository), ct-parallel
  exits 2 with its error and starts nothing.
- `--needs-run` runs the `next_flows` of `ct.py resume`: flows that are not
  passing, and passes whose receipt is no longer valid. After a full passing run
  with no product change it runs nothing.
- `--gate` runs `ct-check.py --json` after the batch (not after Ctrl-C) and adds
  `gate: {verdict, errors, exit_code}`, with the verdict copied word for word,
  and `change_check: {selected, passed, failed, no_result, not_reverified,
  statement}`. The statement reads like "The 3 selected flow(s) passed, and 9
  flow(s) were not re-verified by this batch." It says READY only when the gate
  does. After a change to the product, a run of only the selected flows leaves
  the gate at `CANNOT TELL (fix the errors above first)`: each flow not rerun
  has a receipt recorded on the earlier product, which is an error ("stale")
  until that flow is rerun too. The gate requires every flow rerun on the
  changed product; `--needs-run` reruns the rest.
- `--gate` does not change the exit code. Add `--require-ready` to exit at least
  2 when the gate verdict is not READY.

## Stopping a batch the code has moved past: `--stop-on-change`

```bash
python3 .clickthrough/bin/ct-parallel.py --needs-run --new-run --gate --update --stop-on-change \
  --target local --environment 'local stack v1' -- python3 '{test_file}'
```

With `--stop-on-change`, ct-parallel records the product fingerprint and the
audit inputs (each flow's definition, test files, case cards, shared helpers)
when it starts, and checks them every `--change-interval` seconds (default 2).
When either changes, it stops the batch as for Ctrl-C:

- running flows become `error` with reason "superseded: product files changed
  while it ran (an edit, or the test writing into the project): PATHS";
- flows not yet started become `not_run` ("superseded: not started");
- the summary gains `superseded: true` and `superseded_by: {product_changed,
  audit_changed, paths}`, and the exit code is 2. With `--gate`, the gate still
  runs and its verdict is copied.

Why stop: a flow running across the change would have its result refused by
`ct.py run` anyway (it rechecks the product after the test). Flows not yet
started would have tested the new code validly; they are stopped because the
selection was made for the earlier state, not because their results would be
wrong. Flows that finished before the change keep their receipts, and the gate
judges them as always (stale against the new product).

It only stops: it never records, removes or rewrites a receipt, and it stops
only its own batch, never another process. A flow's `status`, `last_run` and
`finding` (what `--update` writes), files under `.clickthrough/runs/` and
Git-ignored files do not count as changes. It cannot tell an edit from a test
writing into the project, and says so. Without the option nothing changes and
the summary has no `superseded` key. In CI the checkout does not change during
a job, so there it never fires; the CI template's `concurrency` block cancels
older runs instead ([GitHub checks](github-checks.md)).

`--keep-current` (with `--new-run`) creates the run without moving
`.clickthrough/runs/CURRENT`, which `ct-review.py` reads by default.

When `ct-watch.py` runs on the project, a batch you start yourself prints a
warning and adds `watch_running: {pid}` to its summary: the two batches would
share one stack. See [watch](watch.md).

## One stack, shared data

Parallel flows do not get their own stack. They all use the one stack of
`--target`: the same port, the same database, the same seeded accounts, and the
same service doubles (a `ct-double.py` inbox is shared by every flow reading it).
So:

- For the whole batch ct-parallel holds a shared lock on
  `.clickthrough/runs/env/<target>.lock`. `ct-env.py up`, `seed`, `reset` and
  `down` take that lock exclusively, so they refuse to run while a batch runs
  ("a ct-parallel batch or another ct-env command is using this target"), and
  ct-parallel refuses to start while one of them runs. Two batches on one target
  may run together. Seed or reset before the batch, not during it.
- A flow that needs data no other flow touches creates its own (a fresh account,
  tenant or record); flows that change the same data get one `serial_group`.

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
  "version": 1, "run_id": "...", "target": "local", "selection": {"by": "all"},
  "jobs": 3, "timeout_seconds": 300, "deadline_seconds": null, "deadline_reached": false,
  "update": true, "interrupted": false, "error": null, "exit_code": 1,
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
| `error`   | the runner refused or stopped without a receipt (bad target, missing test file, flow changed before it started, registry could not be updated, interrupted, stopped after a ct-parallel error); `reason` has its last error line |
| `not_run` | never started (no `test_file`, declared for another target, not enough time left before `--deadline`, or interrupted or stopped before its turn) |

`exit_code` per flow is the `ct.py run` exit code. The tool's own exit code is
the worst outcome: `0` all passed (or nothing selected), `1` at least one
failure, `2` any `error` or `not_run`, the deadline reached, or invalid arguments,
`130` interrupted.
One flow crashing or failing never stops the others.

If ct-parallel itself hits an error while flows run (for example it cannot
create a log file), it stops every running flow as for Ctrl-C, still prints the
summary with the message in `error`, and exits `2`.

The summary is a log of what was started, not evidence. It never changes a
flow's result and says nothing about speed; the receipts and
`ct-check.py --require-ready` decide readiness exactly as for flows run one by
one. With `--update`, a run whose receipt was written but whose registry update
was refused (see below) is an `error`: its receipt is kept and named in `reason`.

## Ctrl-C

Ctrl-C (or SIGTERM, or SIGHUP when the terminal closes; under nohup SIGHUP
stays ignored) stops every running flow: ct-parallel sends SIGTERM to each
runner's process group, and each `ct.py run` stops its test command's process
group (SIGTERM, then SIGKILL after 10 seconds) and then what the test started
elsewhere (see runner.md), before exiting, including when the signal lands
while the test is starting. A runner still running 23 seconds later is killed,
and ct-parallel then stops every process still carrying the batch's
`CT_OWNER_TOKENS` token; nothing else is signalled.
The summary is still printed, with exit code 130.

What an interrupted `ct.py run` may leave behind is exact:

- Interrupted before its result was written (while the test or the outcome
  checks run, or while it waits for the registry lock): no `result.json`, the
  registry unchanged, and the runner prints "no result recorded" and exits 130.
  The attempt folder keeps what the test wrote so far: `output.txt`, its own
  files in `CT_EVIDENCE_DIR`, `assertions.json`, and `probes.json` if outcome
  checks ran. None of these is a receipt and nothing points at them.
- Once the runner starts writing `result.json`, Ctrl-C and SIGTERM are held
  until the registry update (with `--update`) and the printed result are done,
  and then ignored: the run finishes and reports normally. A result is never
  written without being reported, or reported as missing after being written.

SIGKILL cannot be held. A runner killed that way after writing `result.json`
can leave a receipt that no flow points at; with `--update` the registry is
either unchanged or fully updated, never half-written.

## How `--update` edits flows.yaml

`ct.py run --update` (alone or through ct-parallel) takes the registry lock,
re-reads flows.yaml, and rewrites only this flow's `status`, `last_run` and
`finding` values in the text. Comments, blank lines, quoting, key order and
line endings (CRLF stays CRLF) elsewhere stay as they were; a missing key is
added at the end of the flow's entry, also when that entry ends the file with an
empty value and no final newline. `ct.py record --update` makes the same edit. A `last_run` written as a block keeps block layout, but comments inside
the old `last_run` block are replaced with it.

It refuses, leaving flows.yaml untouched and the receipt in place, when:

- the flow's definition (steps, test file, target and so on), its target entry
  or the stubs changed while the test ran;
- the flow's entry uses YAML anchors, aliases or a merge key (`<<`), repeats a
  key, or its id appears more than once;
- the edited file would not parse to exactly the old registry with those three
  fields changed.

The message names the receipt so the result can be merged by hand.

## Resource limits

The limits are concurrency, timeouts/deadlines and Docker quick-check
resources; there are no host CPU or memory limits
([release limits](release-limits.md)).

What Clickthrough enforces:

- **Concurrency:** `ct-parallel.py --jobs N` runs at most N flows at once;
  `ct-mcp.py` answers at most 4 requests at a time.
- **Time:** `ct.py run --timeout` stops the test's whole process group;
  `ct-parallel.py --timeout` passes it to each run, and `--deadline` stops the
  batch. The group is signalled until it is empty, so a child forked while the
  stop lands is stopped too.
- **Leftover processes:** when the test command exits, anything it left running
  in its process group (a background server, a stray child) is stopped, and the
  transcript says so. The verdict does not change. A process that left the group
  with `setsid` or `setpgid` is not reached; nothing on the host can find it.
- **Memory, CPU and processes, in the Docker quick check only:**
  `ct.py check --mode docker` runs the browser check with `--memory=2g
  --memory-swap=2g --cpus=2 --pids-limit=256` (no swap on top of the 2g). When Docker reports the container was killed
  for running out of memory, the result is a failure that says "stopped by the
  2g memory limit", instead of an unexplained exit 137. When Docker cannot say,
  the result is judged as before.

What it does not do: Clickthrough does not cap CPU, memory or the number of
processes for tests run on the host, including every `ct.py run` and
`ct-parallel.py` run, with or without an `isolation:` block (`sandbox-exec`
limits files, network and services, not resources). A test that forks or
allocates without bound is stopped only by `--timeout`, and only if the machine
is still responsive by then. It does not
measure how much memory a test used, and it does not pick `--jobs` for you.
An `isolation:` block that asks for `limits` is refused
([isolation](isolation.md)).
