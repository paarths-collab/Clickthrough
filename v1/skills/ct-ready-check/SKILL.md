---
name: ct-ready-check
description: Check by the session that built or changed something, before it says done, ready, working or fixed. Reruns the listed flows the change may have touched, runs the listed-flows gate and reports its verdict word for word, with what was and was not verified. Use at the end of any build, feature or fix, before claiming it works. Clickthrough v1 preview.
---

# Before you say it is done

You just built this, so you believe it works. Users will not read your code;
they will use it. Before you say "done", check the listed journeys on the
version you are about to hand over.

## The check

1. **Start the product for real** the way its README says, on local or test
   data only. If it does not start, say so and stop: nothing is verified.
2. **Rerun the flows.** If `.clickthrough/flows.yaml` has flows with tests,
   rerun every one that is not passing or whose evidence is stale (a changed
   product makes every receipt stale):
   `python3 .clickthrough/bin/ct-parallel.py --needs-run --new-run --gate --scope listed --update --target local --environment "<stack, data>" -- python3 '{test_file}'`
   If the change adds a journey users depend on, add it as a flow (`ct-flows`)
   with a test (`ct-test`), and tell the user the list changed and needs
   their approval again.
3. **Run the gate**, without a pipe or filter:
   `python3 .clickthrough/bin/ct-check.py --scope listed --require-ready`
4. **If a flow fails, fix the product** (`ct-fix`), not the test, and go back
   to step 2. Do not weaken, skip or delete a test in `clickthrough-tests/`.

## What to say

- The gate's verdict line, word for word (it starts
  `Verdict from the registry:`). `LISTED FLOWS READY (...)` is about the
  listed flows only: add "application coverage not checked".
- **Verified by a test run:** each flow that passed.
- **Not verified:** each flow that failed, was not run or is stale, and every
  part of the change no listed flow covers.
- Then: "Built and checked by the same session. A fresh session with
  `ct-run` gives an independent verdict."

Finishing with an honest NOT READY or CANNOT TELL is a correct outcome. When
the gate says a person must approve something (the flow list, or a test that
changed after its flow failed), tell the user what and why, and stop; never
approve it yourself.

## The Stop hook

If the project installed the Clickthrough Stop hook, it may stop you once
when evidence is stale or a flow fails, naming the flows. It blocks at most
once for the same state and lets you finish after that. It is a reminder,
not a guarantee: it can be turned off or bypassed, so the verdict you report
must come from the gate, not from the hook staying quiet.

Never write "should work", "looks correct" or "tests pass" as evidence. If
you did not see it work, it is not verified.
