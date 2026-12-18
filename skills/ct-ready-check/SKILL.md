---
name: ct-ready-check
description: Quick check by the session that built or changed something, before it says done, ready, working, fixed or complete. Starts the real product and walks the user flows the change touches, the way a user would, and reports what was verified by use and what was not. Use at the end of any build, feature or fix, before claiming it works.
---

# Before you say it is done

You just built this, so you believe it works. That belief is the problem:
the code you wrote looks right to you. Users will not read it; they will
use it. So before you say "done", use it the way they do, through their
door: the browser, the command line, the installed library, the app, the
API, the device. Any language, any kind of product; `ct-patterns` has a
table for translating the web words below. Pick your own tools.

This is not a release verdict. You may say "verified by use" for the flows
you walked. You may not say READY. A full check runs later in a fresh
session with `ct-run`.

## While you build (prevents most breaks)

- One name per field, the same everywhere it crosses a boundary (UI, API,
  database, config, CLI flags, file formats, tool schemas, docs). When you
  rename one, search for all.
- When you add or change a route, find every caller and every reader.
- When you add a setting, find the code that reads it. No reader, no
  setting.
- When you add a second way to reach a goal (shortcut, bulk, visitor form,
  MCP tool), give it the same checks and side effects as the first.
- When you add a permission check to a write, add it to the read.
- Everything new is reachable the way users find things (menu, `--help`,
  docs, exported API), or has a stated reason it is not.
- Every failure reaches the user as something they can act on (a message,
  an error value, a non-zero exit code), not silence or a crash.

## The check (10 to 30 minutes)

1. **Start it for real.** Follow the README as a new user would: install,
   build, and run every part it needs (or install the package into a fresh
   project). If it does not start, say so and stop. Do not report anything
   as working. Use a local or test database and services only; never
   write test data to production or shared data.
2. **List what you touched, as user goals.** In the user's words: "a
   customer resets their password", not "fixed reset handler". Add every
   other route to the same goal (see `ct-patterns`, section D). If the project
   has a registry, `python3 .clickthrough/bin/ct-affected.py --since-receipts`
   lists the registered flows changed since they last ran (`--base origin/main`
   for a pull request): run these first; the gate still requires every flow rerun on the changed product. `CANNOT NARROW` means it
   cannot tell, so walk every P0 flow. Flows that already have tests rerun in
   one command: `ct-parallel.py --affected-since origin/main --new-run --gate --update --target local --environment '<stack, data>' -- python3 '{test_file}'`
   (or pipe `ct-affected.py --since-receipts --json` into `ct-parallel.py -`).
   Its result is a change check, not a release verdict. `python3 .clickthrough/bin/ct-graph.py ask` `impact --base origin/main`
   (MCP `graph`) gives the same in one answer: affected flows, `first_test`, critical
   requirements, unknown dependencies; it never says READY.
   Then run `python3 .clickthrough/bin/ct-risk.py` (add `--base REF` if the branch
   did not start from the default branch). If it says
   CONSEQUENTIAL or CANNOT TELL, say so first in your answer, and say that a
   fresh-session evidence review is needed before READY (`ct-risk.py gate`).
   Never record, launch or accept a review of your own work.
3. **Walk each goal as the user.** Start where they start. Do what they
   do. Then check the result, not the message: come back later (refresh,
   rerun, relaunch), look from anyone else who should or must not see it,
   check anything it sends or writes, and look at what was saved.
4. **Try it wrong once.** One wrong input, and, if roles exist, one user
   who must not be allowed. They must be told why, and nothing must leak.
5. **Go deep on what you built.** For each component you added or
   changed, follow `ct-cases` at P1 depth at least: every value once,
   boundaries, each role, every action in every state.
6. **Run the questions.** Load `ct-patterns` and go through the sections
   that match the layers you touched. Each "Check" that applies, do it.
7. **Confirm it is still alive.** Every process still running, no errors
   or crashes in the logs from your flows.
8. **Leave a test behind:** one test per goal you walked, in
   `clickthrough-tests/`, doing what you did through the same door. Use the
   project's own test runner if it can.
   If a test is not practical yet and the project has a run open, you may
   keep the walk instead with `ct.py record`: your steps (each with its
   `flow_step`), what you saw, and a screenshot or video of the product saved
   inside that run's folder, named as `capture` on the assertion it shows
   (`docs/native-evidence.md`). It is one observation, labelled
   agent-reported, not a rerunnable test, and it does not count toward READY
   unless the gate is run with `--accept-agent-reported`.

If you find a break, fix it and walk that goal again from step 3. Do not
weaken, skip or delete an existing test in `clickthrough-tests/` to make a
flow pass: fix the product, or say why the test is wrong. `ct-guard.py`
flags edits to `clickthrough-tests/` in CI (the Clickthrough CI template runs it).

## What to say

Use exactly these three lists:

- **Verified by use:** goal, route, what you did, what you saw as the
  result.
- **Not verified:** goal or route, and why (no time, no way to see email,
  could not start a process).
- **Found and fixed during the check:** what broke, and that you walked it
  again.

Then: "Built and checked by the same session. Run `ct-run` in a fresh
session for a release verdict."

Never write "should work", "looks correct" or "tests pass" as evidence.
If you did not see it work, it is not verified.

## If someone asks what the gate says

You may run `python3 .clickthrough/bin/ct-check.py --require-ready` and quote
what it prints, exactly: `READY`, `NOT READY`, `CANNOT TELL (<reason>)` or
`CANNOT TELL, likely NOT READY (<reason>)`. Exit 0 is READY, 2 is valid data
that is not READY or any NOT READY verdict (also when the data has errors),
1 is other invalid data. Under the verdict it prints an
`Independent review:` line; without a recorded evidence review of this exact
product and registry (`ct-review.py`) it says "no current independent review
on record". Repeat that line next to READY.
`--require-review` turns a missing review into CANNOT TELL, and so does a
review recorded by hand (`ct-review.py record`) unless the gate is also given
`--accept-self-reported-review`, or one that lists nothing in `examined`. A READY that
counts "agent-reported" passes was run with `--accept-agent-reported`. Quoting
the gate is not your verdict: the release verdict still comes from a fresh
`ct-run` session.
