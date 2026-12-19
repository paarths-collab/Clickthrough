---
name: ct-fix
description: Fix the flows that failed in a Clickthrough check, one at a time - reproduce the failure with the flow's test, make the smallest fix in the product, rerun the test through the runner, rerun the other flows, and record it. Use after ct-run when asked to fix, resolve or repair failing flows. Clickthrough v1 preview.
---

# Fix what failed

Input: `.clickthrough/flows.yaml` (flows with `status: fail`) and
`.clickthrough/bugs.yaml`. Output: fixes, each proven by a test run, and an
updated registry.

## Before you start

- Ask the user which failures to fix, unless they said "all". Worst first:
  P0 flows, then critical/high bugs, then the rest.
- Work on a branch, never directly on the default branch.
- Local or test data only, never production.
- A change to access rules, data deletion, billing or a migration on shared
  data: describe it and get a yes first.

## For each failing flow

1. **Reproduce.** Run the flow's test through the runner and watch it fail,
   so a failing receipt is on record:
   `python3 .clickthrough/bin/ct.py run --flow <id> --run-id <run> --target local --environment "<stack>" --update -- <test command>`
   If it does not fail, the finding may be wrong: say so and move on.
2. **Find the break** where it happens, on both sides of the boundary (page
   and API, API and database), not only where the error was thrown.
3. **Make the smallest fix at the cause**, in the product. Never weaken an
   assertion, skip the test, catch and ignore an error or widen permissions
   to make the flow pass.
4. **Prove it.** Rerun the flow's test through `ct.py run`: it must pass for
   real. Then rerun every other flow, because a fix can break another
   journey and a changed product makes every receipt stale:
   `python3 .clickthrough/bin/ct-parallel.py --needs-run --new-run --gate --scope listed --update --target local --environment "<stack, data>" -- python3 '{test_file}'`
5. **Record it.** The runner writes the flow's `status: pass` and `last_run`.
   In `.clickthrough/bugs.yaml` set the bug's `status: fixed` and
   `fixed_in: {commit: "<sha>", run: "<run id of the passing run>"}`, and
   keep its `flows`.

## A test you changed after its flow failed

If you edit a flow's test (or a helper or product file it imports) after
that flow failed, the gate answers CANNOT TELL until a person reads the
change and approves it. It cannot tell a corrected test from a weakened one.
Tell the user which test changed and why, and ask them to review the diff and
run `python3 .clickthrough/bin/ct-approve.py test <FLOW> --by "<their name>"`.
Never approve it yourself.

## When done

Run the project's own checks (lint, type checks, tests), then the gate:
`python3 .clickthrough/bin/ct-check.py --scope listed --require-ready`.
Report three lists: fixed and proven (flow, what changed, the passing run),
not fixed (why), newly broken. Then say: "Fixed by this session. A fresh
session should run `ct-run recheck` for an independent verdict."
