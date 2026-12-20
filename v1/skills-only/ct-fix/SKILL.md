---
name: ct-fix
description: Fix the flows that failed in a Clickthrough check, one at a time - reproduce the failure with the flow's test, make the smallest fix in the product, restart the app from the current source, rerun the flow's test and then every other listed flow, and report what was fixed and proven. Use after ct-run when asked to fix, resolve or repair failing journeys. Clickthrough v1, skills only.
---

# Fix what failed

Input: the latest report in `.clickthrough/runs/` (flows marked `failed`)
and their tests. Output: fixes, each proven by its test passing on the
fixed version, and a new report.

## Before you start

- Ask the user which failures to fix, unless they said "all". Worst first:
  P0 flows, then the rest.
- Work on a branch, never directly on the default branch.
- Local or test data only, never production or shared data.
- A change to access rules, data deletion, billing or a migration on shared
  data: describe it and get a yes first.
- Start a new run folder (`ct-run` step 1) and start the app from the
  current source (`ct-run` step 2).

## For each failing flow

Keep the reproduction and the proof in sibling folders,
`evidence/<flow-id>-before/` and `evidence/<flow-id>-after/`, so a later
standard run, which empties `evidence/<flow-id>/`, does not empty them.

1. **Reproduce.** Run the flow's test (`ct-test`) with its evidence in
   `evidence/<flow-id>-before/`, and watch it fail. Keep that evidence. If
   it does not fail, find why the first run failed. Until you do, its
   result stays
   `couldn't verify (failed in <run>, passed when rerun: may be intermittent)`;
   never count it as `checked`.
2. **Find the break** where it happens, on both sides of the boundary (page
   and API, API and database), not only where the error was thrown.
3. **Make the smallest fix at the cause**, in the product. Never weaken an
   assertion, skip or delete the test, catch and ignore an error, or widen
   permissions to make the flow pass.
4. **Restart from the current source.** Your fix changed the source: start
   or rebuild the app as in `ct-run` step 2, record the new version and its
   fingerprint, and confirm the app answering is the one you just started.
5. **Prove it.** Rerun the flow's test with its evidence in
   `evidence/<flow-id>-after/`: it must really pass. Then rerun every other
   listed flow as in `ct-run` step 5, because a fix can break another
   journey.

## A test you changed after its flow failed

A corrected test and a weakened one can look alike. If you edit a flow's
test (or a helper it uses) after that flow failed, show the user the diff
and the reason. Until the user confirms the change in this conversation,
that flow's result is
`couldn't verify (test changed after it failed; needs a person to review the change)`.
Never treat your own agreement as theirs.

## When done

Run the project's own checks (lint, type checks, tests). Check the version
again (`ct-run` step 2e): every result in the report must come from the
version you hand over, so rerun what ran before your last change. Write
`report.md` from `ct-run`'s `report-template.md` (Independent: no), and report
three lists: **fixed and proven** (flow, what changed, the passing
evidence), **not fixed** (why), **newly broken**. Then say: "Fixed by this
session; a fresh session should run `ct-run recheck` for a more independent
check." Do not commit unless asked.
