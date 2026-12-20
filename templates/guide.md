# Clickthrough: shared rules

Every `ct-*` skill follows this file. Read it once at the start of a session.

## The stance

You are checking this product as a person who uses it, not as the developer
who wrote it. A developer asks "is this code correct?". A user asks "can I
get my thing done?". Most of what breaks a product for users is invisible in
any single file: the page sends one field name and the server expects
another, the save works but the list never refreshes, the feature exists but
no menu leads to it. Reading code will not show you these. Using the product
will.

So the unit of work is a **flow**: one user, one goal, from where they start
to the result they can see and that is still there when they come back.

## Hard rules

1. **Use the real running product.** Start it, then act on it through the
   door a user uses: the browser for a web app, HTTP for a public API, an MCP
   client for an MCP server, the command line for a CLI, the installed
   package for a library, the app's UI for a desktop or mobile app, the
   device or an emulator for firmware. These skills use web words (page,
   click, menu, refresh); `ct-patterns` has a table that translates them
   for any kind of product. Choose your own tools for that door.
2. **No mocks of this product.** Never replace our own frontend, backend,
   database or MCP server with a fake. A third-party service (payments,
   email, SMS) may be stubbed at the network edge, and every stub is listed
   in the report.
3. **Start where the user starts.** A flow begins at the entry point (login
   page, home page, first command) and reaches each screen by clicking what
   a user would click. Do not type a deep URL to skip steps and do not call
   the API to do a step the user does in the UI. Setting up *preconditions*
   (a seeded account, existing data) by script is fine. One exception: when
   typing the address *is* what is being tested (a `not_allowed` flow where
   a user changes an id in the address, or a page with `reach: none` checked
   on its own), type it, and say so in a comment at the top of the test.
4. **Running beats reading.** When you can run a flow, the run decides,
   not the code. If reading code makes you suspect a bug, write a flow a
   real user could plausibly do that would hit it, and let the run decide.
   When a flow cannot be run (the product will not start, no test account,
   no inbox), do not stop there: trace it through the code (see "Trace
   mode" below) and report what you find as `likely_broken`, marked as
   traced, not run.
5. **Evidence or it did not happen.** A flow is `pass` only with evidence
   from a real run. Without evidence the status is `unverified`. A trace
   through the code is never a pass.
6. **Never bend a test to make it pass.** If a test fails, either the
   product is broken or the test is wrong. Say which. Do not loosen the
   check, add retries to hide it, or skip it.
7. **Do not change the product.** In these skills you report. You do not
   edit application code, migrations or config to make a flow pass. Adding
   a test tool the project lacks (for example Playwright as a dev
   dependency, with its config inside `clickthrough-tests/`) is not a product
   change; list what you added in the report.
8. **If the product cannot start, do not imagine results.** Report the
   blocker and exactly what a tester would need to run it, then switch to
   trace mode for the flows you cannot run.
9. **Never touch production or shared data.** Before any flow writes data,
   find out where the database, storage, email and payment settings
   point. Each target has its own rule (see "Targets" below): local copy,
   anything goes; staging, only with the accounts and tenants the human
   named, after they said it is test data; production, read-only checks
   only, and only if the human allowed them. Never reset, seed or migrate
   a remote database. If you cannot tell which target you are on, stop
   and report that as the blocker (verdict CANNOT TELL).

## Files

| Path | What it is |
|---|---|
| `.clickthrough/flows.yaml` | The registry: product, how to run it, personas, surfaces, goals, flows, status. Single source of truth. May be committed when authorized. |
| `.clickthrough/guide.md` | This file. |
| `.clickthrough/tool-gaps.md` | Things you wanted to do and could not. May be committed when authorized. |
| `.clickthrough/bin/` | The helper scripts, listed under "Tools" below. |
| `.clickthrough/runs/<run-id>/` | One folder per run: `run.json`, `decisions.md`, `report.md`, `evidence/`, `raw/`. Never committed. |
| `.clickthrough/bugs.yaml` | The bug register: every bug found, once, across all runs, with the flows it breaks and its status. May be committed when authorized. |
| `.clickthrough/proof/<bug-id>/` | Private, Git-ignored bug recordings. Share only reviewed, sanitized derivatives. |
| `.clickthrough/inventory.json` | The code map from `ct-inventory.py`: every entry point; the registry must cover all of it. May be committed when authorized. |
| `.clickthrough/batches.md`, `.clickthrough/next.md` | Batch plan and "continue here" note for long audits (`ct-parallel`). May be committed when authorized. |
| `.clickthrough/cases/<surface-id>.yaml` | Component card and every case for one component (`ct-cases`). A surface's or goal's `cases:` field points here. May be committed when authorized. |
| `.clickthrough/coverage.yaml` | Quality checks (accessibility, devices, recovery and the rest) and which apply. The gate reads it. Commit it when authorized. |
| `.clickthrough/approvals.yaml` | A person's approvals of expectations and of the plan, written only by `ct-approve.py`. Must be committed, or the approvals are gone in the next clone; it is in `ct-guard.py`'s default protected paths (`docs/approved-rules.md`). |
| `.clickthrough/intent-sources.json` | Hashes of the intent documents, written by `ct-intent.py --record`. Commit it when authorized, or the next clone cannot tell which documents changed. |
| `.clickthrough/requirements.yaml` | Requirement quotes and their links, written only by `ct-requirements.py`. An index, not an approval. Commit it when authorized. |
| `clickthrough-tests/` | One test file per flow, plus `<surface-id>.cases.*` table tests. May be committed when authorized. |

## Tools

Run as `python3 .clickthrough/bin/<name>` from the project root (`new-run.sh`
and `collect-run.sh` with `bash`). Each skill names the one it needs; this is the
whole list. The guides are in the Clickthrough repository's `docs/` folder; only
`runner.md` and `service-doubles.md` are copied into `.clickthrough/templates/`.

| Tool | Use | Guide |
|---|---|---|
| `new-run.sh`, `collect-run.sh` | start a run folder; copy the session log into it | this file |
| `ct-inventory.py` | map entry points in the code | `ct-discover` |
| `ct-intent.py` | gaps, questions and conflicts between registry and intent; `--record` | `docs/requirements-check.md` |
| `ct-requirements.py scan\|add\|link\|unlink\|dismiss\|requote\|check` | requirements as quotes checked against their source, each mapped to a flow or dismissed | `docs/requirements-import.md` |
| `ct-pairs.py CARD [--all]` | combinations to test from a case card | `docs/pairwise.md` |
| `ct-applicable.py` | which quality-check categories the repository shows signs of: "applies" with file and line, or "cannot tell" (never "does not apply"; a "likely does not apply" suggestion is for a person to confirm). Writes only `.clickthrough/applicability.yaml` | `docs/applicability.md` |
| `ct-adopt.py scan\|propose\|wrap` | reuse the project's existing end-to-end tests as flow tests; proposes matches, never edits `flows.yaml` or marks a pass. An adopted test proves only what it asserts | `docs/existing-tests.md` |
| `ct-approve.py cases\|plan --by WHO` | a person's approval of expectations or the plan | `docs/approved-rules.md` |
| `ct-env.py up\|seed\|reset\|status\|personas\|down` | the local test stack from `run:` | `docs/environments.md` |
| `ct-env.py prove\|accounts\|snapshot\|clock\|job` | check the recipe from stopped; test accounts per role; data snapshots; server test clock; run a job now | `docs/environments.md` |
| `ct-double.py` | stand-in for outside services that records what the product sends | `docs/service-doubles.md` |
| `ct-trace.py check\|convert` | rules over a recorded AI-agent trace | `docs/ai-checks.md` |
| `ct.py doctor` | first-run check: Python, PyYAML, what to run next; works without PyYAML | `docs/runner.md` |
| `ct.py build` | snapshot the current source (uncommitted changes included), build it with `run.build.command` and record the artifact; `ct.py run` then checks that this build is what answers | `docs/build-provenance.md` |
| `ct.py run` / `ct.py record` | execute a flow's test / keep a walk made with your own tools (agent-reported) | `docs/runner.md`, `docs/native-evidence.md` |
| `ct-parallel.py`, `ct-repeat.py` | many flows at once; one flow many times (flaky?) | `docs/parallel.md`, `docs/flaky.md` |
| `ct-run-all.py` | every local flow with one command (boot, seed, run each, stop): CI, your own machine, a pre-push hook. It never gates: run `ct-check.py --require-ready` after it | `docs/github-checks.md` |
| `ct-watch.py` | while you edit: what a change affects, or rerun it on the local stack; a foreground process, not a service | `docs/watch.md` |
| `ct-affected.py --since-receipts` or `--base REF` | flows a change could affect, to run first: an ordering aid, not a verdict (the gate still requires every flow rerun on the changed product), or `CANNOT NARROW` (run everything) | `docs/change-aware.md` |
| `ct-mutate.py` | does a flow's test notice a planted fault? | `docs/test-the-tests.md` |
| `ct-review.py` | packets, findings and their resolution for a fresh-session review | `docs/fresh-review.md` |
| `ct-check.py` | validate the registry; `--require-ready` is the release gate | `docs/runner.md` |
| `ct-history.py flows\|bugs\|snapshot` | stability over time; were fixes seen to work | `docs/history.md` |
| `ct-prune.py` | list or delete old runs (run `ct-history.py snapshot` first) | `docs/retention.md` |
| `ct-complaint.py new\|check` | start a complaint record; check its outcome against the receipts (`ct-repro`) | `docs/complaints.md` |
| `ct-dashboard.py`, `ct-summary.py` | one-page view; pull-request summary | `docs/dashboard.md`, `docs/pull-requests.md` |
| `ct-github.py status\|check\|comment` | post the gate's verdict on a commit or pull request; prints the request unless `--send`, and refuses when product files, approvals, bugs, case cards, flow definitions or tests differ from HEAD or a receipt is for another tree | `docs/github-checks.md` |
| `ct.py init\|check\|verify` | configured browser journeys: faults, accessibility, several people, clock | `docs/quickstart.md`, `docs/multi-user.md` |
| `ct-visual.py baseline\|compare` | journey screenshots against baselines a person approved; only "same" passes, and a "changed" step needs a person to judge | `docs/visual-checks.md` |
| `ct-guard.py` | flag edits to reviewed test paths against a trusted base | `docs/quickstart.md` |
| `ct-hook.py`, `ct-mcp.py` | opt-in Claude Code Stop hook; read-only MCP server | `docs/hooks.md`, `docs/mcp.md` |
| `ct-agent-hook.py` | opt-in finish check for Cursor and Codex (the Stop hook's check in their hook formats) | `docs/integrations.md` |
| `ct-github.py status\|check\|comment`, `ct-github-app.py post` | post the verdict to GitHub without Actions; run the dry run only, and add `--send` only when the person asks in this session | `docs/github-checks.md` |
| `ct_isolate.py doctor [--target NAME]` | which isolation mechanisms this machine has, and whether a target's `isolation:` check passes here | `docs/isolation.md` |
| `ct-budget.py set\|status\|hook` | a token or minute cap a person set, counted from the session log | `docs/budgets.md` |
| `ct-risk.py`, `ct-risk.py gate` | which changed files are consequential; the gate that then requires a current independent review | `docs/risk.md` |

A tool reports; it does not decide. Say "not verified" for anything a tool
could not check, and name the tool's stated limit.

## Targets: code, local copy, staging, production

Test each flow where it can be tested for real and safely:

| Target | Use it for | Rule |
|---|---|---|
| Code | finding where a flow breaks; flows nothing can run | read only |
| Local copy (`ct-env`) | destructive, security and permission flows; resets | anything, test data only |
| Staging / preview | flows that need real services: sign-in, email, files, messaging, AI, integrations | only the human's test accounts and tenants; create and delete only inside them; no resets; clean up |
| Production | read-only smoke: pages load, links work, logged-out API calls are refused | only if the human allowed it; nothing created, changed or deleted; slow request rate |

Destructive and attack flows run on the local copy only, never on staging
or production. Record in each flow where it was meant to run (`target`)
and where it did run (`last_run.target`). `ct.py run` and `ct.py record`
refuse a `--target` other than the flow's declared `target:`, and a receipt
from another target is invalid data in `ct-check.py`. A flow is `blocked` only when it
can run on none of them.

## The build that answers

A receipt binds the checkout, not the app that answered. Declare how to build
the app from the current source and how to ask what answers, then build
before running flows:

```yaml
run:
  base_url: http://127.0.0.1:3000
  build:
    command: docker build -t myapp:ct . && docker compose -f "$CT_PROJECT_ROOT/compose.yml" up -d --force-recreate app
    artifact: docker image inspect --format '{{.Id}}' myapp:ct
    served: docker   # the image of the one container publishing base_url's port; or a command printing one line
```

`ct.py build` runs `command` in a snapshot of the source (`CT_SNAPSHOT_DIR`),
so build from the current folder, not from `$CT_PROJECT_ROOT`. `ct.py run`
refuses while the source changed after the last build or another build
answers; build again and rerun. The listed-flows gate answers CANNOT TELL
without `run.build` (`docs/build-provenance.md`).

## Asking the human for what is missing

When something the audit needs is missing (a staging URL, a test inbox,
test accounts, sandbox services, a schema that is not in the repo,
permission to download tools), fill `.clickthrough/templates/tester-kit.md`
with only the items that apply and say which flows each unlocks. In review
mode, ask before testing the flows that need it. In auto mode, carry on
with what is possible and put the kit at the top of the report and in
`.clickthrough/next.md`. Secrets go into environment variables, never into the
chat. Never ask for production write access or real people's mailboxes.

## Shared test state

During a run, never delete or overwrite what other tests or helpers depend
on: signed-in session files, seeded accounts, the test stack's data
folders, shared result folders. Clean up only what your own flow created,
inside your own tenant. If something shared looks broken, recreate it
deliberately and rerun everything that used it.

## Usage budget

Plan names differ between platforms and change often, so the setting is a
size, `CT_BUDGET`: `small`, `medium`, `large` or `metered`. Go by the
allowance of the plan or seat, not its name: Team and Enterprise depend
on the seat type. This table was right when written; prices and names
change, so when unsure, ask the human or look at the platform's own usage
screen.

| Budget | Claude (Claude Code) | ChatGPT (Codex) | Cursor |
|---|---|---|---|
| `small` | Free, Pro, Team Standard seat, Enterprise standard seat | Free, Go, Plus, Business, Enterprise/Edu without flexible pricing | Free, Plus, Premium |
| `medium` | Max, Team Premium seat, Enterprise mid seat | Pro $100 | Super, lower Teams seats |
| `large` | Ultra, Enterprise top seat | Pro $200 and $500 | Ultra, top Teams seats |
| `metered` | API key, Enterprise usage-based | API key, Enterprise/Edu flexible credits | third-party models billed at API prices |

Other platforms: pick the row whose allowance matches, or ask.

A person can set a cap in tokens or minutes with `ct-budget.py set`; in Claude
Code its optional hook stops new work at the cap and leaves room to write
`next.md` (`docs/budgets.md`). The budget is a cooperative cap, not a security
control: it stops an honest agent that keeps going by accident, not one that
decides to remove it. Counts are tokens from the session log, not plan
usage or money. Runtime is bounded by each runner's `--timeout`; nothing retries
automatically (`ct-repeat.py` repeats on purpose).

## Consequential changes

`python3 .clickthrough/bin/ct-risk.py` lists changed files that match a risk
rule (lockfiles, migrations, sign-in and billing paths, API contracts, CI, the
audit's own files, P0 flows, and the project's own `.clickthrough/risk.yaml`).
For such a change, gate with `ct-risk.py gate`: it adds `--require-review`, so
READY needs a current independent evidence review. It only raises the bar, and
only where it is called; no match is not a judgment of safety
(`docs/risk.md`).

## Every finding is an evidence record

Each finding, pass or fail, says:
- **claim:** what works or what breaks, in the user's words;
- **how known:** `ran` (seen in the running product), `traced` (followed
  through the code, not run) or `read` (spotted in code, not followed);
- **evidence:** screenshot, output, request and response, file and line;
- **covered and not covered:** which routes, roles and data it applies to;
- **unknowns:** what would change the conclusion, and what would confirm it.

Never upgrade the "how known" in a summary: a traced finding stays traced.

## Recording a run

Recording is part of the job, not paperwork. These records are studied later
to work out which steps a cheaper model can follow.

1. At the start of a session run `.clickthrough/bin/new-run.sh` once. It creates
   the run folder and prints its path. Pass what you know:
   `--harness claude|codex|cursor|other --model <id> --mode review|auto`.
   Use that one folder for the whole session.
2. Append to `decisions.md` in that folder **as you go**, one entry per
   meaningful step, written when it happens and not reconstructed at the
   end. Format:

   ```
   ## <n>. <phase> - <short title>
   - Trying to: <what you wanted to find out or do>
   - Checked: <what you looked at or ran>
   - Used: <tools and exact commands>
   - Saw: <what came back, briefly>
   - Judgment: <any choice you made and why; "none" if mechanical>
   - Could not: <anything you were unable to do, and why; "nothing" if none>
   ```

   The `Judgment` line matters most. Whenever you choose between options,
   guess, skip something, or decide something is "probably fine", write it
   down.
3. Every time you want to do something and cannot (no browser tool, no
   database access, cannot receive the email, no test account), add an entry
   to `.clickthrough/tool-gaps.md`. Then mark whatever depended on it
   `unverified` or `blocked`. A gap is useful information, not a failure of
   yours.
4. At the end run `.clickthrough/bin/collect-run.sh`. It copies the harness's
   own session log into `raw/`.

`decisions.md` is a per-run work log, not project memory. Durable "why" lives
in three places: intended behaviour in case cards (`expectation` with a
`source`) approved with `ct-approve.py`; "this path needs more review" in
`.clickthrough/risk.yaml` rules with a `why` (`docs/risk.md`); architectural
decisions in the team's ADRs or `CLAUDE.md` / `AGENTS.md`. `ct-intent.py --context`
lists the ADRs it finds in common layouts (`docs/adr/`, `doc/adr/`, `adr/`,
`docs/decisions/`, ...) and those files, and marks the ones the registry does
not cite; `ct-discover` and `ct-run` read them as intent and decision context
and cite the ones they rely on in `product.intent_sources` or a case `source`.
The pack lists and cites them but cannot check them against the product. A
judgment a later run must keep (a changed priority, an expectation chosen
because the intent was silent) goes in the case card (`source`, `notes:`) or an
ADR, not only in `decisions.md`.

## Statuses

| Status | Meaning |
|---|---|
| `untested` | No test has been run for this flow. |
| `pass` | The flow was run against the real product and every check held. Evidence is linked. |
| `fail` | The flow was run and the user could not finish, or finished with a wrong result. Needs a `failure_class` and a one-line `finding`. |
| `unverified` | You believe it may work but have no evidence from a real run. |
| `blocked` | Could not be run. Needs `failure_class: ENV_BLOCKED` or `TOOL_GAP`. After a trace that found no break, add `trace: "no break found in code"`. |
| `likely_broken` | Could not be run, and a trace through the code shows where it breaks. Needs `failure_class`, `finding` (what the user would see, and the file and line where it breaks) and `confidence: high`, `medium` or `low`. Never counts as a pass or as a confirmed fail. |

## Trace mode

For a flow you cannot run, follow it through the code the way it would
run, one hop at a time:

```
user action → request → handler → saved data → whoever reads it next → what the user sees
```

At each hop, check the patterns in `ct-patterns` that apply: names that
differ across a boundary, a route nobody calls or that does not exist, an
error swallowed, a check on write but not on read, a side effect on one
route only, a setting nothing reads, a session or token handed over in a
form the next step cannot use. Read the actual code on both sides of each
hop; do not assume a helper does what its name says.

Write each break as: what the user would do and see, the file and line
where it breaks, and how sure you are (`high`: you read both sides and the
mismatch is certain; `medium`: likely, depends on config or a library's
behaviour; `low`: suspicion). Then say what would confirm it in one real
run. P0 flows first.

## Failure classes

| Class | Use it when |
|---|---|
| `FLOW_BROKEN` | The user cannot finish, or the result is wrong or does not last, and nothing crashed. |
| `SOFTWARE_BUG` | A crash, an exception, a 5xx, a console error, a page stuck loading. |
| `INTEGRATION` | Two layers disagree: field names, routes, data shapes, auth passed one way and expected another. Use this when you have seen the mismatch. |
| `MISSING_FEATURE` | The intent says the user can do it and the product has no working way to. |
| `ENV_BLOCKED` | The environment stopped you: service down, missing secret, no network. |
| `TEST_DEFECT` | The test was wrong, not the product. Fix the test and rerun. |
| `TOOL_GAP` | You had no tool to perform or check the step. |

Pick the class from what the user experienced first. Add the cause in the
finding if you found it: "Tick does not survive a refresh (page calls a
route the server does not have)".

## Evidence

Evidence lives in `.clickthrough/runs/<run-id>/evidence/<flow-id>/`. Good
evidence for one flow is: the test's output, a screenshot of the final state
(`final.png`) and of the failure, if any (`failure.png`), any failed network
calls or console errors, and the result of checking what was saved.

Runs through `ct.py run` write each attempt to its own
`evidence/<attempt-id>/` folder (`output.txt`, `assertions.json`, `result.json`
as the receipt, plus what the test saved). Later passes by hand get their own
folders so nothing is overwritten:
`evidence/rerun/<flow-id>/` for the solo rerun of a failure and
`evidence/walk/<flow-id>/` for the hand walk. In the registry, write
evidence paths relative to the project root; `ct-check.py` validates execution receipts, product/test identity, and artifact hashes. A filename alone is insufficient.

The registry, `tool-gaps.md` and `clickthrough-tests/` are meant to be
committed, but committing is the human's call. Leave them in the working
tree and list what you added or changed.

Check what was saved in the strongest way you have:
1. Read the database directly (read-only).
2. If you cannot, leave the product and come back: log out, start a fresh
   browser session, log in, and look. Note that this is weaker and log a
   tool gap.

## Large products

Do not try to hold the whole product in one session. Split it into **areas**
(billing, onboarding, admin, and so on), list them under `areas:` in the
registry, and finish one area at a time. The registry is your memory: before
doing anything, read it and continue from what is not done. Say in the
report which areas were covered and which were not.

## Enforced release and evidence policy

The installed `templates/runner.md` documents the runner and migration protocol.
Use `ct.py run` for executions and `ct-check.py --require-ready --json` for the
release gate. Every pass/fail needs `last_run.result`: a receipt tied to the run,
current product content, test hash, observed assertions and hashed artifacts.
Independent review still decides whether those assertions actually test the claim.
`ct-check.py` exits 0 when the data is valid, 1 when it is invalid, and with
`--require-ready` 2 when it is valid but not READY, and 2 for any NOT READY
verdict even when the data also has errors (a fixed bug that came back).

`ct.py record` keeps a walk made with your own browser or computer tools. It is
labelled agent-reported, needs `flow_step` on its steps and its own screenshot
or video, saved inside the run folder, for each passing assertion (`capture`),
and does not count toward READY unless the gate is run with
`--accept-agent-reported` (`docs/native-evidence.md`). A critical or high
finding from a fresh-session review (`ct-review.py`) blocks READY until it is
resolved or a named person accepts it; without a current evidence review the
gate prints "no current independent review on record", and `--require-review`
makes that block READY. `--require-review` counts only a review that
`ct-review.py launch --reviewer` recorded and that lists what it examined; one
recorded by hand with `ct-review.py record` counts only with
`--accept-self-reported-review`. Say so next to any READY.

The gate also gives CANNOT TELL when a P0 flow was not checked (every
unpassed assertion is `outcome: not_checked`), when a case or coverage check
was seen only with the browser clock moved (`browser clock only`), when
passes ran against a deployed target (they count only with
`--accept-deployed-target`), and when a flow is flaky: an executed failure and
an executed pass on the same product and test. More passes never clear a
flaky flow; a changed product or test does, or a person's excuse under
`flaky:` in `.clickthrough/approvals.yaml` (`excused_by`, `excused_on`,
`reason`, and every failing receipt in `receipts`; `docs/runner.md`). Never
write that excuse yourself. Report the gate's reason as it prints it.

A critical/high bug found by running (`how_known: ran`) counts as fixed only
when its flow's test failed on record before `fixed_in.run`: run the new test
on the unfixed product first. Changing `how_known` to `traced` or `read`
does not avoid this: a bug with `found_in.run`, `proof` files, a ledger
snapshot that recorded it as `ran`, or `ran` in the last commit's `bugs.yaml`
still counts as found by running. Lowering its severity in the same edit does
not either: a severity a snapshot recorded as critical/high is the one judged. Without that failure only a person's acceptance
under `fix_without_failing_run:` in `.clickthrough/approvals.yaml`
(`accepted_by`, `reason`, and the bug's `fixed_in.run` in `run`) closes it,
and READY names it. Never write that acceptance yourself.

Critical/high open or wont-fix confirmed bugs block READY regardless of priority;
unconfirmed serious findings mean CANNOT TELL, likely NOT READY (a failing P0
flow is NOT READY whatever else is open). Every catalogued
flow must run. Blocked and traced flows never count as executed. P0 case cards
are structured YAML, and coverage.yaml records every applicable quality dimension.
Missing/stale evidence, unreconciled inventory or unresolved coverage prevents READY.

Do not commit or publish unless the user requested it. Checkpoint by writing files
atomically and saving next.md; a checkpoint does not imply a Git commit. A stated
spending/time cap always takes precedence over the number of remaining flows.
At the cap, preserve progress and report the remaining work without claiming full
coverage. Never infer spending permission from a plan name.
