---
name: ct-fix
description: Fix what a user-flow or security audit found, one finding at a time - reproduce it with the flow's test, make the smallest fix, prove the flow now works for real, check nothing else broke, and record it. Use after ct-run when asked to fix, resolve or repair the findings, or when given a report.md or flows.yaml with failures.
---

# Fix what the audit found

Input: `.clickthrough/flows.yaml` (flows with `fail` or `likely_broken`) and
the run's `report.md`. Output: fixes, each proven by a real run, and an
updated registry. Read `.clickthrough/guide.md` first.

## Before you start

- **Ask the human which findings to fix**, unless they said "all". Show the
  list worst first: Critical/High security, then P0, then the rest.
- **Branch.** Work on a branch, never directly on the default branch.
- **No production.** Same rule as the audit: local or test data only.
- Anything that changes access rules, data deletion, billing, or a
  migration on shared data: describe the change and get a yes first.
- A fix that would contradict an approved case expectation
  (`ct-approve.py list`) stops and asks the human; the expectation is not
  edited to fit the fix.

- **Ask the graph.** `python3 .clickthrough/bin/ct-graph.py ask` `diagnose --target F4` (MCP `graph`) gives the
  first confirmed failure, its likely class and the flows sharing it; after the fix, `impact --file <path>`
  lists the flows to run first. Neither replaces a rerun below.

## For each finding, in order

1. **Reproduce.** Run the flow's test (or walk it) and watch it fail. Run it
   through `ct.py run` so a failing receipt is on record: `ct-history.py bugs` cannot verify a fix it
   never saw fail. A report from a user, not an audit, goes through `ct-repro`
   first. If a snapshot was saved before the failing run (`ct-env.py
   snapshot list`), run `ct-env.py snapshot restore NAME` before each rerun. For a
   `likely_broken` flow with no test, write the test first from the flow's
   steps. If it does not fail, the finding may be wrong: mark it
   `pass` with evidence, or note why it cannot be reproduced, and move on.
2. **Find the break.** Follow the hop where it breaks (guide, Trace mode):
   both sides of the boundary, not just the side that threw.
3. **Smallest fix at the cause.** Fix the mismatch where it is, not the
   symptom downstream. Match the project's conventions. Do not weaken a
   check, skip a test, catch-and-ignore an error, or widen permissions to
   make a flow pass.
4. **Prove it.** Rerun the flow's test through `ct.py run`: it must now pass
   for real, and check the result, not the message (saved data, other user's
   view, email, audit row). Then run the other routes to the same goal and the
   flows that share the files you changed (`ct-affected.py --since-receipts`
   lists them, comparing against what each flow last ran on: run these first;
   the gate still requires every flow rerun on the changed product; `CANNOT NARROW` means run every flow). One command selects, runs and gates them:
   `ct-affected.py --since-receipts --json | ct-parallel.py - --new-run --gate --update --target local --environment '<stack, data>' -- python3 '{test_file}'`
   (on `CANNOT NARROW` it refuses: use `ct-parallel.py --needs-run` instead).
   Its `change_check` is a change check, not a release verdict. A test
   that passes only sometimes is not a fix: `ct-repeat.py` (see `ct-parallel`).
   If `python3 .clickthrough/bin/ct-risk.py` calls the change consequential, the
   finding is fixed only after `ct-risk.py gate` passes, which needs a current
   independent review.
5. **Keep the test.** The flow test stays in `clickthrough-tests/` so the bug
   cannot come back silently. Add a unit test too if the project has the
   pattern.
6. **Record it.** In `.clickthrough/flows.yaml`, the flow gets `status: pass`
   and its new `last_run` (written by `ct.py run`). In `.clickthrough/bugs.yaml`,
   the bug gets `status: fixed` and `fixed_in: {commit: "<sha>", run: "<run-id>"}`,
   with the run that holds the passing receipt, and keeps its `flows`: they and
   their tests are the regression check, and `ct-check.py` reports a fixed bug
   without them. Then run
   `python3 .clickthrough/bin/ct-history.py bugs --fail-on unverified_fix,test_changed`
   and report its verdict: the bug's `gate_verdict` (`--json`) or the first line
   of the text output, which outranks what the receipts alone read. `fix_verified` needs an executed failing receipt
   before the fix and an executed passing one after, on a changed product; an
   agent-reported pass never verifies. A critical/high bug found by running
   (`how_known: ran`) is invalid as `fixed` in `ct-check.py` unless its flow
   failed on record before `fixed_in.run` (run the test before the fix), or a
   person accepted it under `fix_without_failing_run` in `approvals.yaml`;
   never write that acceptance yourself, and never relabel `how_known` to
   avoid the rule (`found_in.run`, `proof`, a ledger snapshot or the last
   commit's `bugs.yaml` still mark it as run), nor lower its severity to
   avoid it (a snapshot's critical/high severity is the one judged). Exit 3 means a fixed bug is not
   verified or its regression test changed since the fix (`docs/history.md`). In `decisions.md`: what was wrong, what you
   changed, how you proved it.
   If the flow's test imports code from outside `clickthrough-tests/` (a
   `testutils/` helper, or product modules a test loads in process), a change
   to any of those files after the failure, your fix included, gives `CANNOT
   TELL (files a regression test imports changed since its flow failed ...)`
   naming the files. The gate cannot tell a fix from a weakened helper there:
   report it and ask a person to read the diff and run
   `ct-approve.py test FLOW --by WHO`; do not approve it yourself. A test that
   drives the product from outside (subprocess, HTTP, browser) is not held.
   Keep a regression test's expected values in the test or under
   `clickthrough-tests/`: a data file it reads from elsewhere is in no test
   hash, so a change there is not held (docs/approved-rules.md).
7. **Commit one fix per finding**, with the flow id in the message.

Stop and report instead of guessing when a fix needs a product decision
(what should happen is not in the intent) or access you do not have.

## When done

- Run the project's own checks (lint, typecheck, tests).
- Run every P0 flow test again. Fixes break other things.
- Report three lists: **fixed and proven** (flow, what changed, evidence),
  **not fixed** (why), **newly broken** (anything that failed after a fix).
- Say plainly: "Fixed by this session. A fresh session should run
  `ct-run recheck` before calling it ready." The fixer does not give the
  release verdict.
