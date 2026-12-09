---
name: ct-parallel
description: Test a long flow list (hundreds of flows) by splitting it into batches - helper agents in parallel where the harness has them, or several sessions one after another - each with its own test data, with one lead that merges results into the registry and keeps going until every flow is tested. Use in ct-run when the catalogue has more flows than one session can finish, or when asked to continue an audit.
---

# Check all of it: batches, helpers, and carrying on

(Listing the flows in parallel is in `ct-catalog`. This skill is for
checking them, where shared test data makes parallel work harder.)

One agent cannot write and run three hundred flows in one session. The
work has to be split and continued, without anyone stopping early or two
helpers breaking each other's data.

## Roles

- **Lead** (the session that ran `ct-run`): owns `.clickthrough/flows.yaml`,
  the stack, the batch plan and the report. Only the lead writes the
  registry.
- **Helpers:** each takes one batch, writes tests and runs them, and
  returns results. Helpers never write the registry, never reset shared
  data, never stop or restart the stack.

## 1. Plan the batches

Group untested flows by area into batches small enough for one helper to
finish (about 15 to 30 flows, P0 batches first). Depth work is batch work
too: add one batch per area for the `ct-cases` files of its P0 components
and P0 workflows (understand, list every case and path, test them), 
one batch for retrying `blocked` flows with service doubles or newly
provided access, and one batch per area for proving the `ct-code` and
`ct-security` suspicions found by reading. A run is not done while these batches are open. Write the plan to
`.clickthrough/batches.md`: batch id, area, flow ids, status.

## 2. Give every helper its own data

Shared data is the main way parallel testing produces false bugs. Before a
batch starts, the lead creates for it:
- its own tenant or workspace (or its own database, if tenants do not
  exist), seeded with an account per role;
- a unique prefix for every record the helper creates.

Helpers clean up only inside their own tenant. A global reset happens only
when no helper is running: `ct-env.py` refuses `up`, `seed`, `reset` and `down`
while a `ct-parallel.py` batch uses that target, so seed before the batch.

## 3. Start helpers

Use the harness's way of running agents in parallel (Claude Code
subagents, Codex or Cursor background agents). Give each helper, in its
prompt: the batch's flows (ids, starts, steps), its tenant and accounts,
the base URL, the test folder and naming (`clickthrough-tests/<flow-id>-*`),
`.clickthrough/guide.md` and the skills `ct-test`, `ct-cases`, `ct-patterns`,
`ct-security`, and what to return: per flow, status, evidence paths, and a
one-line finding for failures, in YAML.

Without parallel agents, run the batches one after another in this
session.

## 4. Verify, then merge

Every batch gets a **tester** and a separate **verifier** (another helper,
or the lead). The verifier never trusts the tester's word:
- reruns every failure alone in a clean tenant (flaky or real?). When one
  rerun cannot tell, use `ct-repeat.py` (below);
- reads each pass's test and evidence and checks that it really asserts
  what the flow says (a test that only takes a screenshot, or checks a
  success message, is not a pass); for P0 tests, `ct-mutate.py` shows whether
  the test fails when a fault is planted (`ct-test`);
- reruns a sample of passes.

**Proof for every bug.** When the verifier reproduces a failure, it
records it, so a human can see the bug without rerunning anything:
- screens: a video of the whole flow and a step trace (for Playwright,
  `video: 'on'` and `trace: 'on'`; other tools have the same), showing the
  user's steps and the wrong result;
- APIs, CLIs, jobs, tools: a transcript of every request and response, or
  command, output and exit code (a terminal recording when the tool is
  interactive);
- plus the data check that shows what was saved, sent or leaked.
Save it in `.clickthrough/proof/<bug-id>/` (private and Git-ignored; it outlives the session locally), name it after the flow (`F031.webm`, `F031-trace.zip`,
`F031.txt`), keep each file small (short clip, low resolution; under
about 5 MB), and mask passwords, tokens and personal data. Link it from
the bug's `proof:` in the bug register. A bug found by running with no
proof stays unconfirmed.

Only verified results go into the registry; results the verifier changed
are noted in `decisions.md`. Keep every test file path the tester wrote.
Each failure goes into the bug register (`.clickthrough/bugs.yaml`): add it to
an existing bug with the same cause, or open a new one.

Then mark the batch done and save the registry, bug register and tests atomically.
Checkpoint after every batch. Commit only when the user has authorized commits.

## Rerunning written tests together: `ct-parallel.py`

Once a batch's tests exist, the lead (or a verifier) can rerun them
together instead of one `ct.py run` at a time:

```bash
python3 .clickthrough/bin/ct-parallel.py --run-id RUN_ID --target local \
  --environment '<stack, data>' --jobs 3 --update F010 F011 F012 \
  -- python3 '{test_file}'
```

`--all` runs every flow; `-` reads ids from stdin, so
`ct-affected.py --base main --json | ct-parallel.py - ...` reruns what a change
touched first; the gate still requires every flow rerun on the changed product. If `ct-affected.py` says `CANNOT NARROW` (exit 3), it lists every
flow and `ct-parallel.py` refuses until you pass `--all`: run everything.
`--affected-since REF --new-run --gate` does the selection, the run and the
gate in one command, and runs every flow itself on `CANNOT NARROW`.
`--needs-run` instead of `--affected-since REF` reruns what `ct.py resume`
lists: every flow not passing and every pass whose receipt is stale (the
command the Stop hook names). To compare each flow with the product state it
last ran on, pipe `ct-affected.py --since-receipts --json` into `ct-parallel.py -`.
A change-focused run is a change check, not a release verdict: its
`change_check` names the flows it did not re-verify.
Flows without a `test_file` are not run (`not_run`). Each flow still gets its own `ct.py run` receipt and the usual
checks; the JSON summary is a log, not evidence, and never a reason to
claim the run was faster or better. Flows that change the same data get the
same `serial_group` in flows.yaml and never run at the same time; when in
doubt, give them one. A flow reported `error` or `not_run` has no result:
fix the cause and rerun it. Exit code: 0 all passed, 1 a failure, 2 a flow
had no result, 130 interrupted. Details: `docs/parallel.md`.

This tool runs tests; it does not replace helpers writing them, the
separate verifier, or per-batch data.

**A watcher may already be running.** `ct-watch.py` reruns affected flows on
the local stack while code is edited (`docs/watch.md`). Before starting a
batch, read `.clickthrough/runs/watch/status.json`: while its `outcome` is
`running`, do not start a second batch on the same stack; wait, or read its
result. Its lines are a log, not evidence: the gate's verdict is only what
`ct-check.py` says. It is never a substitute for rerunning every flow.

## A flow that passes only sometimes: `ct-repeat.py`

A flow that passes only sometimes is a failing flow. Run it several times,
keeping every attempt's receipt:

```bash
python3 .clickthrough/bin/ct-repeat.py --times 5 --flow F010 --run-id RUN_ID \
  --target local --environment '<stack, data>' --reset-between \
  -- python3 clickthrough-tests/F010-short-name.py
```

Exit 0 `stable_pass`, 3 `flaky`, 4 `stable_fail`, 1 infrastructure error, 2
usage error. It never writes the registry (`--update` is refused). On `flaky`,
do not record a pass: set the flow `fail` (`SOFTWARE_BUG`, or `TEST_DEFECT` if
the test itself races), name the passing and failing receipts in the finding,
and add a bug (`docs/flaky.md`). `--reset-between` needs `run.reset`.

## Match the helpers to the machine

More helpers than the machine can carry produce timeouts that look like
bugs. Start with as many helpers as CPU cores minus one (at most 4 on a
small machine), watch the load and the product's response times, and run
fewer when timeouts appear. A failure that only happens under load is
rerun alone before it counts.

## 5. Carry on until the list is done

Keep starting batches until every flow is tested or blocked with a reason.
Keep the full catalogue, but obey every spending/time cap. A
smaller usage plan only means more sessions; the registry, the bug
register and `next.md` carry the work from one session to the next.
If this session cannot finish (time, context, cost, or a tool call denied by
the budget hook), do not drop flows and do not end with "not covered" alone:
- save the registry, tests and `batches.md`; commit only when authorized;
- write `.clickthrough/next.md`: what is done (X of Y), the next batches, and
  anything the next session needs to know;
- tell the human to start a new session with "Continue the user-flow
  audit. Use ct-run continue."

The report always states coverage as "tested X of Y flows" per area.
