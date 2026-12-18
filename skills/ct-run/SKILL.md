---
name: ct-run
description: Check whether a product actually works for the people who use it. Use when asked if a project is ready, done, working, shippable or safe to release; when asked to evaluate, QA, review or find what is broken; or after an agent claims a build is complete. Runs the product for real and tests every user flow end to end (frontend, backend, database, MCP), instead of reviewing code.
argument-hint: "[auto|discover|continue|recheck|update|fix]"
---

# ct-run: is this product usable?

You are about to answer "can a real person use this?". A code review cannot
answer that. You answer it by starting the product, acting as each kind of
user, and recording what happens on every flow.

Read `.clickthrough/guide.md` now. Its rules apply to everything below.

## This skill is a procedure, not advice

Loading this skill means you follow its steps in order. A free-form audit
(read all the code, poke the app with your own scripts, write up what you
found) is not this procedure, even when it finds real bugs: it leaves no
flow list, no tests, no receipts and no gate verdict, so nobody can tell
what was covered. Bugs you suspect from reading go into the flows and are
proved by flow tests (guide, hard rule 4); they do not replace the phases.

Two rules hold in every mode, with or without a human watching:

- **Always know the next step.** It is the first unchecked line of the
  checklist below. Do it; do not skip ahead, do not swap in your own plan.
  When a step cannot be done (a tool is denied, the product will not start,
  the budget says stop), record why in `decisions.md` and follow what the
  step says to do in that case. `decisions.md` is pruned with the run: a
  judgment a later run must keep (a changed priority, an expectation you
  chose because the intent was silent) also goes where it lasts, in the case
  card (the expectation's `source`, or a `notes:` line) or in an ADR the team
  keeps, and the report names where. A step that says "stop" moves you straight to
  "Finishing".
- **You may not end the session without the gate.** Your last command before
  the final answer is
  `python3 .clickthrough/bin/ct-check.py --require-ready`, whatever stage the
  audit reached (a partial audit gives CANNOT TELL; that is the honest
  answer). Run it without a pipe or filter (no `| tail`, `| grep`) and read
  the whole output: the verdict line starts `Verdict from the registry:` and
  comes after the errors. The final answer quotes that line. When the gate
  prints errors and no verdict line (for example while the registry has no flows),
  quote the error count and the first error, and report CANNOT TELL (never
  READY, and never a verdict of your own presented as the gate's). If the audit stopped
  before phase 5, the final answer also names the step that stopped it, why,
  and what would let the next session continue (`.clickthrough/next.md`).

At each step, append one line to `decisions.md` as you start it:
`## <n>. <step> - started` (the guide's format follows under it). A session
log should show where every step began.

## Checklist

1. Before you start: steps 1 to 5 below (builder, mode, run folder, what
   was provided and the budget, the registry).
2. Phase 1, `ct-preflight`.
3. Phase 2, `ct-discover`.
4. Phase 3, `ct-catalog` and `ct-flows`, then the plan sign-off (review
   mode) or "plan not human-approved" (auto mode).
5. Stop here in `discover` mode, and when the budget says discover first.
6. Phase 4, `ct-parallel` with `ct-test` and `ct-cases`.
7. Phase 5, `ct-evaluate`.
8. Finishing, which ends with the gate.

`recheck`, `fix`, `update` and `continue` start at the line their mode
(below) sends them to. Every mode ends with line 8.

To load a phase skill: in Claude Code use the Skill tool with its name; in
other harnesses read its `SKILL.md` (next to this one). Load it when you reach
its line, follow it fully, run the `ct-check.py --stage` command it ends with,
and only then go to the next line.

Right after `new-run.sh` (step 3 below) and steps 4 and 5, your next action
is loading `ct-preflight`. Do not read the product's source files before
that: phase 1 reads the docs and starts the product, and phase 2 reads the
code with `ct-inventory.py`. When you find yourself writing your own probe
script before the flow list exists, you have left the procedure: go back to
the first unchecked line.

## Before you start

1. **Are you the builder?** If this session wrote or changed the product's
   code, you carry the builder's assumptions and will test what you meant to
   build, not what a user meets. Say so to the human and recommend a fresh
   session. If they want you to continue anyway (or in auto mode, where
   nobody can answer), continue and start the run with `--independent no`. If you did not build it, use `--independent yes`.
   Say which in the report. Either way, hand the plan and the evidence to a
   fresh session with `.clickthrough/bin/ct-review.py` (`packet`, `launch`,
   `record`; see `docs/fresh-review.md`): its open critical or high findings
   block READY in `ct-check.py`.
2. **Pick the mode** from the request:
   - `review` (default): stop for the human after discovery and after the
     flow list. The stop after the flow list is the plan sign-off (see
     "Plan sign-off" below).
   - `auto`: the request says "auto", "unattended" or "don't stop". Do not
     stop for review and do not approve anything. Record that the map and
     flows were not human-checked; the report says "plan not human-approved"
     and lists the unapproved not-applicable and excluded entries.
   - `recheck`: fixes were made after an earlier report. Go straight to
     `ct-evaluate` in recheck mode. `ct.py recheck` lists the flows that need
     running: every flow that has not passed, and every pass whose receipt is
     stale, missing or unverified. A changed product invalidates the old receipts.
     Flows that have tests rerun in one command:
     `ct-parallel.py --needs-run --new-run --gate --update --target local --environment '<stack, data>' -- python3 '{test_file}'`
     (`--affected-since REF` instead of `--needs-run` checks only what a change
     touched; that is a change check, not a release verdict).
     When the registry declares a local stack (`run:`), `ct-run-all.py -- python3 '{test_file}'`
     boots and seeds it, runs every local flow that has a test and stops it;
     it never gates, so run the gate after it.
   - `fix`: the request says "fix", "resolve" or "repair". Run the audit
     first if there is no report for this commit, then follow `ct-fix`.
     Fixing is builder work: say that a fresh session should run
     `ct-run recheck` before anyone calls it ready, and that the new
     evidence needs a new `ct-review.py packet --kind evidence` review.
   - `update`: the product changed since the registry was written. Run
     `ct-discover` in update mode (it uses `ct-intent.py` and
     `ct-affected.py`), then carry on from there.
   - `discover`: the request says "discover", "map" or "list first". Run
     phases 1 to 3 (preflight, discover, catalog with every workflow
     card), save the registry, the code map and the cards, and stop.
     Do not start testing in this mode, not even a few flows: the human
     decides when testing starts.
     Report: entry points, surfaces, workflows, flows by priority, and
     the tester kit. The human looks at the full list; a later session
     tests it with `continue`.
   - `continue`: an earlier session left `.clickthrough/next.md` (or ran in
     `discover` mode). Read it and `batches.md`; `ct.py resume` lists the
     flows not yet passing and the stale evidence. Then, before the next
     batches:
     1. **Retry what was blocked.** The skills and tools may be newer than
        the run that wrote the registry. Re-read `ct-env` and
        `ct-preflight` step 9, and for every `blocked` flow try again with
        what is available now: a local version of the service, the staging
        target or sandbox keys the human has since provided, or a service
        double (`ct-double.py`). Keep a flow `blocked` only after all three
        fail, and write why in its finding.
     2. **Do the depth work that is missing** (`ct-cases` files for P0
        components and workflows); it is part of the batches, not optional.
     3. Then carry on testing the next batches (`ct-parallel`).
   A user's report that something is broken is not a mode: reproduce it first
   with `ct-repro`.
   If `.clickthrough/bin/new-run.sh` does not exist, the project is not set
   up yet: load `ct-setup` and follow it first.
3. **Start the run:** `.clickthrough/bin/new-run.sh --harness <claude|codex|cursor|other> --model <your model id> --mode <mode> --independent <yes|no>`.
   Keep the printed folder; everything from this session goes there.
4. **Check what the human provided** for this audit: a staging URL, test
   accounts, an inbox, permissions (`CT_*` environment variables, the
   registry's `targets:`). What is missing is asked for in preflight
   (`ct-preflight` step 9), not guessed.
   **Usage budget.** A full audit can use a lot of a usage plan, and you
   cannot see the human's plan. Read `CT_BUDGET` (`small`, `medium`,
   `large` or `metered`). If it is not set, ask in review mode ("Which
   plan are you on, and for Team or Enterprise, which seat?") and map the
   answer with the table in `.clickthrough/guide.md` ("Usage budget"); in
   auto mode, treat it as `small`.
   - `small` or unknown: run in `discover` mode first even when asked for
     a full audit: map everything, stop, and tell the human how many
     flows and workflows there are, how many sessions testing may take,
     and how to continue. Testing starts when they say so. Discover mode
     is still phases 1 to 3 in full (preflight, discover, catalog and
     flows), not a code read. When you stop for the budget, the final answer
     says so in these words: "Stopped after phase 3: CT_BUDGET is <value, or
     'not set', which auto mode treats as small>. Set CT_BUDGET=medium or
     large, or say 'continue', to test the flows."
   - `metered` (pay per use): ask for a cap in tokens or minutes before
     testing, and run `python3 .clickthrough/bin/ct-budget.py set --tokens N --count total|uncached`
     (or `--minutes M`) `--by "<their words, where>"`. If they give only money,
     say the pack cannot turn money into tokens and ask for tokens or minutes,
     or suggest Claude Code's own `--max-budget-usd` for a headless run. On
     other sizes a cap is optional. Stop at it (docs/budgets.md). The
     budget is a cooperative cap, not a security control: it stops an
     honest agent that keeps going by accident, not one that decides to
     remove it. Never remove, raise or work around it; reaching it is
     stopped work, never a pass.
     In auto mode, with no cap stated in the request, nobody can answer:
     stop after phase 3 as for `small`, and say that a cap is needed.
   - `medium` and `large`: carry on.
   The scope never shrinks: every flow is still tested, over as many
   sessions as it takes.
5. **Ask the graph, then read `.clickthrough/flows.yaml`.** `python3 .clickthrough/bin/ct-graph.py ask` `resume`
   (new session), `overview` and `next` (MCP `graph`) give proof by state, blockers and what to run without
   reading receipts; they order work, they are not evidence. If the registry has content, continue from
   what is not done. Do not start again from nothing. Read the team's decision
   context too: `python3 .clickthrough/bin/ct-intent.py --context` lists the
   ADRs (`docs/adr/`, `doc/adr/`, `adr/`, `docs/decisions/` and other common
   layouts) and `CLAUDE.md` / `AGENTS.md`. Treat them as intent and decision
   context and cite the ones you rely on as sources (`product.intent_sources`,
   or a case's `source`), as `ct-discover` describes. When the human states
   how something should behave, record it as a case expectation with
   `source: "described by <role>"` and ask them to approve it (`ct-cases`,
   `ct-approve.py cases`). A flow that contradicts an approved expectation is a
   question for the human, not a change.

## The phases, in order: list everything, then check everything

Each phase is its own skill. Load and follow it fully before moving on. Do
not merge phases or skip one because it looks unnecessary. Reading the code
to "get a feel" first is not phase 1: phase 1 starts the product, and
`ct-code` and `ct-security` reading runs alongside phase 3, not instead of it.

| # | Skill | Question it answers | Moves on when |
|---|---|---|---|
| 1 | `ct-preflight` | Does the software even run? | The real product is up with seed data (built with `ct-env` if needed), with an inbox if it sends email. If not: record the blocker and what a tester needs, then carry on; flows that cannot run are traced in code (guide, Trace mode). |
| 2 | `ct-discover` | What can a user touch? | `ct-check.py --stage discover` has no errors. In review mode, the human has seen the map. |
| 3 | `ct-catalog` + `ct-flows` (helpers in parallel, one area each) | What will a user try to do, all of it? | Every entry point in the code map belongs to a surface, every surface has its flows, and `ct-check.py --stage flows` shows no uncovered entry points. The total is the "Y" in "tested X of Y". In review mode, the human has seen the list. |
| 4 | `ct-parallel` with `ct-test` and `ct-cases` (helpers in parallel, each with its own data) | How do we check each flow for real? | Every flow is tested or blocked with a reason, batch by batch, or `.clickthrough/next.md` says exactly what is left. |
| 5 | `ct-evaluate` | What happens when a user does it? | The report is written, states "tested X of Y" per area, and `ct-check.py --stage evaluate` has no errors. |

After installing test tooling, regenerate/reconcile inventory and start a fresh
testing run if the product fingerprint changed since preflight. Keep the discovery
run as history. Do not reuse stale receipts.

### Plan sign-off

"Run only what applies" is safe only when a person agreed to what is
skipped. After phase 3, show the human, in one message: how many flows
there are, every `not_applicable` coverage check with its reason, and every
excluded surface and area with its reason. When they agree, run
`python3 .clickthrough/bin/ct-approve.py plan --by "<who, where>"` (and
`ct-approve.py cases` for the P0 expectations they approved, see `ct-cases`).

- **Ask once at first setup**, and again only on a significant scope change:
  `ct-check.py` warns "plan approval ... is stale" when flows were added or
  removed or a not-applicable or excluded entry was added, removed or
  re-worded. Gather such changes and ask once, at the end of the session,
  not as they happen.
- **Never ask per routine run.** Running flows and recording results does not
  stale the approval.
- Never run `ct-approve.py` without the human's agreement in this
  conversation, and never in `auto` mode.
- If the shell holds production or cloud credentials, propose an `isolation:`
  block on the target to the human (`docs/isolation.md`). Never remove or widen
  a target's `isolation:` without the human's approval. When a test needs
  another variable, tell the human its name and why; add it to `env` only
  after they approve.
- A flow's test that changed after a failure on record (or a fixed bug's
  regression test that changed) keeps READY away until a person reads the
  change and approves it: `ct-approve.py test FLOW... --by "<who, where>"`, or
  `test --all-changed` for every changed test the gate lists. The gate compares
  hashes; it cannot judge the new assertions, so never approve your own edit.
- `ct-approve.py inventory --by ... --notes ...` records the inventory review
  (see `ct-discover`); `ct-approve.py list` shows every approval and whether it
  is still current.
- Anything else you are unsure about does not become a question: put it in
  the report as unverified.

READY needs a current plan approval whenever anything is not applicable or
excluded (docs/approved-rules.md).

Before sign-off, `python3 .clickthrough/bin/ct-applicable.py` proposes which
check categories apply. When the audit tests a change, run
`python3 .clickthrough/bin/ct-risk.py` (docs/risk.md). For a consequential
change: if flows or case cards changed, hand over a `ct-review.py packet --kind plan`
before testing, even in auto mode; matched sign-in or billing files add
`ct-security` to the batch; `p0-surface` matches get `ct-cases` for their flows.

Do not test before the list is complete, and do not stop testing because
the P0 flows are done: P0 decides the order, not the scope. If the session
cannot finish, follow `ct-parallel` section 5 (save a checkpoint, `next.md`, tell the
human to continue) instead of ending with "not covered".

Three kinds of bug, all in one bug register (`.clickthrough/bugs.yaml`):
- **user flows** (`ct-patterns`, `ct-cases`): what a person hits;
- **security** (`ct-security`): what another tenant, a lower role, a key
  or an agent can do that they must not;
- **software** (`ct-code`): what is wrong in the code even when no flow
  shows it yet (swallowed errors, wrong writes, jobs that never catch up,
  races, config drift, broken builds and tests).
Start the `ct-code` and `ct-security` reading in parallel with listing
(helpers per area; reading changes no data), and prove what they find
during testing.

## Finishing

You come here after phase 5, or from any step that stopped. Do every step.

1. Run `.clickthrough/bin/collect-run.sh`. If it finds no session log (common
   for a subagent), note that in `decisions.md` and carry on. Then
   `python3 .clickthrough/bin/ct-budget.py status --save` records the measured
   tokens and minutes in `run.json`, or says they are unknown.
2. Tell the human, in this order, in plain words first (the report's "In plain words"): the verdict; the worst things a user will
   hit, in plain words; what you could not verify and why; where the report
   is; which files you added or changed. `python3 .clickthrough/bin/ct-dashboard.py`
   writes a local page (`.clickthrough/runs/dashboard.html`, private) with the
   gate's verdict, flow counts, bugs and evidence links; it decides nothing.
   For a pull request, `ct-summary.py --run` turns the gate's output into a
   job summary, annotations and JUnit (`docs/pull-requests.md`). Do not soften it and do not pad
   it. Do not commit anything unless asked.
   Only when the human asks to post the verdict on GitHub:
   `python3 .clickthrough/bin/ct-github.py status` prints the request, and
   nothing is sent without `--send`. It posts only a verdict about the
   checked-out commit: it refuses when product files differ from HEAD, when
   the approvals, bugs, case cards, flow definitions, tests or test helpers
   are not committed (only the result fields a run writes into `flows.yaml`
   and run output may stay uncommitted), or when a receipt was recorded for
   another tree (`--allow-mismatch` posts a "Not for this commit" status
   that is never success). Since you do not commit unless asked, tell the
   human that the files you added or changed must be committed before the
   verdict can be posted. A status from your
   machine is an attestation, not enforcement (`docs/github-checks.md`).
   If your harness will not let you write `report.md` (some subagents
   cannot), put the whole report in your final message and say plainly that
   the file was not written.
3. Run the gate: `python3 .clickthrough/bin/ct-check.py --require-ready`.
   This is the last command before your final answer, in every mode and at
   every stage. Run it without a pipe or filter and read the whole output.
   Quote its verdict line, which starts `Verdict from the registry:`, in the
   final answer (errors and
   no verdict line: quote the error count and the first error, and say
   CANNOT TELL). If the audit stopped early, say which checklist step
   stopped it, why, and what the next session needs (`.clickthrough/next.md`).
   For the verdict on a change, `python3 .clickthrough/bin/ct-risk.py gate`
   runs this gate and, for a consequential change, also requires a current
   independent review.
4. Do not fix anything. If the human asks for fixes, that is a builder's
   job, done in another session, followed by `ct-run recheck`.
5. Old runs hold screenshots, video and logs, and nothing expires them. Only
   when the human asks: `python3 .clickthrough/bin/ct-history.py snapshot`
   first (it keeps each receipt's facts after the run is gone), then
   `ct-prune.py --older-than 90` to list, and `--delete` to remove runs the
   registry and bug register do not reference (`docs/retention.md`). Facts kept
   only in that ledger are history, not release evidence.

## The words you may use

- **READY**: the authoritative `ct-check.py --require-ready` gate passes: fresh receipts, every flow executed, required coverage checked, P0 expectations and the not-applicable list approved by a person, no blocking serious bugs, and no open critical/high review finding. If the gate says "no current independent review on record", repeat that next to READY; `--require-review` turns it into CANNOT TELL, and counts only a review that `ct-review.py launch --reviewer` recorded and that lists what it examined (one recorded by hand counts only with `--accept-self-reported-review`). Use it where the review records are: review records live in the Git-ignored runs folder, so a fresh CI checkout has none and the flag can only give CANNOT TELL there. Passes recorded with `ct.py record` are agent-reported and keep the verdict at CANNOT TELL unless the gate is run with `--accept-agent-reported`: then READY says how many were.
- **NOT READY**: a P0 flow failed, or a confirmed critical/high bug remains unresolved.
- **CANNOT TELL**: the product would not run, P0 flows are unverified, or
  part of the list is still untested. Say how much: "tested X of Y".

"It should work", "the code looks correct" and "tests pass" are none of
these. If you did not see it work, you do not know that it works.
