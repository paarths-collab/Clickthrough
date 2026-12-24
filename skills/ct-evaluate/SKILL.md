---
name: ct-evaluate
description: Phase 5 of Clickthrough. Act as the user against the real running product - run every flow test, walk the most important flows by hand, sweep the navigation, capture console, network and server errors, classify each failure, and write a per-flow report with evidence and a READY / NOT READY / CANNOT TELL verdict. Reports only; never fixes. Use after ct-test, or in recheck mode after the builder has fixed things.
---

# ct-evaluate: what happens when a user does it?

This is the phase that produces the answer. You run every flow against the
real product, collect evidence, and report what a user would experience.
You do not fix anything and you do not explain anything away.

Follow `.clickthrough/guide.md`. Log each step in `decisions.md`.

## Mindset

- You are the user. You do not know how the code works and you do not care.
  Do not open source files to decide whether something works. Open them
  only after a failure, to say where it breaks.
- A fresh context is best. If this session built the product or wrote the
  flow tests long ago in a crowded context, say so in the report.
- Before the verdict, get the evidence reviewed by a session that is not
  this one: `.clickthrough/bin/ct-review.py packet --kind evidence --out
  .clickthrough/runs/<run>/review/evidence`, then `ct-review.py launch
  --packet <dir> --reviewer "<adapter command>" --max-cost-usd N`, which runs
  the reviewer and records its findings (see `docs/fresh-review.md`). Without
  `--reviewer`, `launch` only prints how to hand the packet over, and the
  findings are then recorded by hand with `ct-review.py record`.
  `ct-check.py` blocks READY while a critical or high review finding is open,
  and says "no current independent review on record" when there is none for
  this product and `flows.yaml`. `--require-review` makes that block READY,
  and counts only a review `launch` recorded by running a reviewer that lists
  what it examined: a review recorded by hand counts only with
  `--accept-self-reported-review`, which READY then names.
  `ct-review.py status` lists every finding. You close one with
  `ct-review.py resolve --finding <review>:<id> --change "<what changed>"`,
  or with `ct-review.py accept --finding <review>:<id> --by "<who>" --reason "<why>"`
  when a person decides to leave it; never close one yourself without saying
  which. Report the reviewer as self-reported; never write "independently
  verified".
- Expect the product to be broken. Your job is to find out how, not to
  confirm that it is fine.

## Steps

1. **Clean start.** Stop the product, reset the data, start it again from
   the commands in the registry. If there is no stop command, stop the
   process that `run.boot` started. Note the commit. If it will not start,
   the verdict is CANNOT TELL; stop and report.
2. **Run every flow test through the runner**: `python3 .clickthrough/bin/ct.py run
   --flow <id> --run-id <run-id> --target local --environment '<stack>' --update
   -- <test command>`, or many at once with `ct-parallel.py` (see `ct-parallel`).
   The runner sets `CT_EVIDENCE_DIR` and `CT_ASSERTIONS_FILE`, keeps the test's
   output, and gives each attempt its own folder under
   `.clickthrough/runs/<run-id>/evidence/`. Reset data between flows
   (`ct-env.py reset`) if the tests do not do it themselves.
3. **Rerun each failure once, on its own, with a capture of every step**,
   after a reset, through `ct.py run` again: the new attempt keeps the first
   one's evidence. Turn on the per-step capture for this rerun: for a
   Playwright test, `trace: 'on'` (the trace keeps a screenshot of each
   action; add `video: 'on'` when the failure needs proof, see `ct-parallel`);
   the quick check (`ct.py check`) saves `step-<n>.png` for every step
   anyway; with other tools, save a screenshot or the output of each step
   under `CT_EVIDENCE_DIR`. Same result: real failure. Different result: record it as flaky, and treat flaky
   as a failure, because users hit it too. To be sure which, use
   `python3 .clickthrough/bin/ct-repeat.py --times 5 --flow <id> ...`
   (`ct-parallel` shows the full command); `flaky` exits 3 and is never
   recorded as a pass (`docs/flaky.md`).
4. **Walk every P0 flow by hand**, through the user's door, as its own
   pass separate from its test, in a way that lets you see what they see (a
   browser or screenshots for a UI; the real output for a CLI, API or
   library). Follow the flow's steps as written. You
   are checking what tests miss: the page looks broken, the message is
   confusing or absent, the button is there but off-screen, the user is
   left with no idea what happened. Save what you saw in `evidence/walk/`.
   If you have no way to see the screen, log a tool gap and say the walk
   was not done.
   **A failed flow that is not P0** may be walked from the per-step
   captures of its step-3 rerun instead of being run a third time. Look at
   every captured image or output, step by step against the flow's steps;
   reading the step text or the test log is not a walk. If the rerun has no
   per-step capture, or the captures do not show what the user saw, walk it
   by hand. In `report.md`, under "Seen on the walk", list the flows walked
   from captures and where the captures are.
   A flow you can only walk with your own browser or computer tools, not
   with a test, can be kept with `ct.py record --flow <id> --run-id <run-id>
   --target local --environment '<stack>' --observations <file>.json
   --artifact <capture>` (see `docs/native-evidence.md`): it needs the steps,
   each naming the flow step it covers (`flow_step`), the observations, and for
   each passing assertion its own screenshot or video of the product (`capture`)
   saved inside `.clickthrough/runs/<run-id>/`. A text note, HAR or trace does not count as
   the capture. Prefer a test when you can write one: a
   test is reusable and anyone can rerun it; a recorded walk is one
   observation. Recorded passes are labelled agent-reported and do not count
   toward READY unless the gate is run with `--accept-agent-reported`; say
   so in the report.
5. **Sweep the navigation.** As each persona, try every item the product
   offers in its menus (or `--help`, docs, exported API). Each one must
   lead to something real and working, and record every failed request
   (any 4xx or 5xx, network error) and console error on each page while it
   loads and settles. A page that looks fine while one of its requests
   fails is a finding (data silently missing), unless the failure is an
   expected refusal you can name. Record each result in the
   report's Navigation table, with dead items and pages that have no way in.
6. **Collect errors seen along the way**, including during flows that
   passed: console errors, failed requests, and errors in the server log
   during the run. A flow that "passes" while the server logs an exception
   is a finding.
7. **Classify every failure** using the classes in the guide. For each,
   find where it breaks, working inward from what the user saw: the screen,
   then the request the page sent and the response it got, then the server
   log, then the database. Now you may read the code to name the cause.
   State the cause only if you saw it; otherwise say "cause not found".
   If the test itself was wrong, class it `TEST_DEFECT`, fix the test, and
   run it again. Do not count it against the product. If the defect was in
   a helper that other tests share, discard the run and rerun everything
   from a clean start. List test defects in the report.
8. **Update the registry.** For every flow set `status`, `failure_class`,
   `finding`, and `last_run` (commit, run id, evidence paths relative to
   the project root). The rules:
   - `pass` needs evidence from this run. No evidence: `unverified`.
   - Could not run it: trace it in code (guide, Trace mode). A break
     found: `likely_broken`, with class, finding and confidence. No break
     found: `blocked`, with `ENV_BLOCKED` or `TOOL_GAP` and
     `trace: "no break found in code"`. Every P0 flow you could not run
     gets traced; do P1 flows as time allows and say which you skipped.
   - A goal works only if every route to it works. If one route was not run
     (blocked, untested, only traced), never write that the goal works:
     name the route and mark it unverified. Example: "invite works in the
     app; the email-link route is unverified (no inbox)".
8b. **Update the bug register** (`.clickthrough/bugs.yaml`): one entry per
   cause, with every flow it breaks, severity, where it breaks, evidence,
   how it is known (`ran` or `traced`) and who verified it. Every `fail`
   and `likely_broken` flow names its bug (`bug: B007`). In recheck mode,
   mark bugs `fixed` with the commit and run that proved it; never delete
   a bug.
9. **Write `report.md`** in the run folder from the template. Findings go
   worst first, each written so a builder can act on it without asking you
   anything: what the user did, what they expected, what they got, where it
   breaks, and the evidence. If your harness refuses to write the file,
   return the whole report as text and say the file was not written.
10. **Check and conclude.** Run
    `python3 .clickthrough/bin/ct-check.py --stage evaluate`, fix every error,
    and use its verdict unless you have a stated reason not to.

## The verdict

- **READY**: `ct-check.py --require-ready` succeeds under the shared guide policy.
- **NOT READY**: any P0 flow fails or any confirmed critical/high bug remains unresolved.
- **CANNOT TELL**: the product would not run, or any P0 flow is
  `unverified`, `blocked` or `likely_broken`. If any P0 flow is
  `likely_broken`, say "CANNOT TELL, likely NOT READY" and lead with
  those flows. `ct-check.py` also gives CANNOT TELL for a P0 flow not
  checked, a flaky flow, passes only against a deployed target, and cases
  seen only with the browser clock moved: report its reason as printed.

Never round up. Nine of ten P0 flows passing is NOT READY. A flow you
believe works but did not run is not a pass.

## Recheck mode

After the builder has fixed things:

1. Clean start on the new commit.
2. Rerun every flow that failed, was blocked or was unverified.
3. Rerun every flow that passed before. Fixes break other things, and that
   is exactly what a builder does not check.
4. For a large product where a full rerun is too slow, rerun all P0 flows
   plus the flows `python3 .clickthrough/bin/ct-affected.py --since-receipts` lists
   (every flow sharing a surface with a changed file) first, and say so. If it
   prints `CANNOT NARROW` (exit 3), run everything. The flows it does not
   select were not re-verified: the gate still requires every flow rerun on the changed product.
5. Report what is now fixed, what is still broken, and what newly broke.

## What you must not do

- Fix application code, or suggest the product is fine "apart from" a P0
  failure.
- Mark something pass because the code looks right.
- Drop a flow from the report because it could not be tested. It goes under
  "Not verified" with what would be needed.

Use the runner's receipt path as `last_run.result`; filenames alone are not proof.
Compare the last summary with `ct.py status --compare <previous-summary.json>` to
show new failures, recoveries, removed flows, what each rerun flow observed
differently (`assertion_changes`) and remaining work. Raw evidence is
private; share a copy made with `ct.py export`, which leaves raw text out. Add
`--include-raw` only when the reader needs the text. A person must read that copy
before it is shared: masking by pattern is not complete. Do not commit raw
recordings. Save summaries under the current run with `ct.py status --save`.
`ct-history.py flows` shows each flow's stability over time (`flaky`,
`stable_pass`, ...) from the receipts, and `ct-dashboard.py` writes the
one-page view for the human (`docs/history.md`, `docs/dashboard.md`).
