---
name: ct-ready-check
description: Check run by the session that built or changed something, before it says done, fixed or working. Starts the app from the current source, reruns every listed flow, adds a flow for a new journey, and reports each flow as checked, failed or couldn't verify, with what was not verified. Use at the end of any build, feature or fix, before claiming it works. Clickthrough v1, skills only.
---

# Before you say it is done

You just built this, so you believe it works. Users will not read your code;
they will use it. Before you say "done", "fixed" or "working", check the
listed journeys on the version you are about to hand over.

## The check

1. **Start the app from the current source**: start a new run folder
   (`ct-run` step 1), then do `ct-run` step 2: record `git rev-parse HEAD`,
   `git status --porcelain` and the fingerprint, check that the data
   services are local or a test instance the user named, start every
   service from this working tree (build it now if it only runs as a built
   artifact), and confirm that every service answering is yours. A stale
   build answering is how old code gets a false pass. If the app does not
   start, say so: nothing is verified.
2. **Rerun every listed flow** in `.clickthrough/flows.yaml` with its test
   (`ct-test`), as in `ct-run` step 5. Nothing here tells which flows a
   change touched, so rerun them all. If no flows are listed yet, write the
   journeys your change touches with `ct-flows`, and their tests.
3. **A new journey** that the change adds gets a flow (`ct-flows`) and a
   test (`ct-test`). Tell the user the list changed and needs their
   confirmation; until they confirm, the report says "not reviewed by a
   person".
4. **If a flow fails, fix the product** (`ct-fix`), not the test. Do not
   weaken, skip or delete a test in `clickthrough-tests/`. A test you edit
   after its flow failed needs the user's review (see `ct-test`).
5. **Check the version again** before you report (`ct-run` step 2e). A fix
   is a new version: start the app again and rerun every listed flow, or
   mark the earlier results `couldn't verify (source changed after this
   check)`.

## What to say

Write `report.md` from `ct-run`'s `report-template.md` (Independent: no).
Then say:

- the summary line: of the listed journeys, how many were checked, failed
  and couldn't verify, and "journeys not on the list were not checked";
- **checked:** each flow, with its evidence folder;
- **failed:** each flow, and what the user hits;
- **couldn't verify:** each flow and why, and every part of the change that
  no listed flow covers;
- "Built and checked by the same session; a fresh session with ct-run gives
  a more independent check.";
- the limits line from the report.

An honest `failed` or `couldn't verify` is a correct outcome. Never treat
your own agreement as the user's. Never write "should work", "looks
correct" or "tests pass" as evidence: if you did not see it work, it is not
verified.
