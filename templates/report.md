# User-flow report

- Run: <run-id>
- Commit: <sha> (<clean | uncommitted changes>)
- Evaluator: <harness, model>
- Independent of the builder: <yes | no - explain>
- Mode: <review | auto | recheck>
- Areas covered: <all | list>   Areas not covered: <none | list>

## In plain words

<Five lines at most, for someone who will not read the rest: can people
use it; the worst things they will hit; how much was checked ("tested X
of Y flows"); what you need from the human to check the rest. No jargon,
no file names. Give the agent-reported count next to the flows tested, for
example "tested 32 of 42 flows; 10 are agent-reported, not executed by a test".>

## Verdict: <READY | NOT READY | CANNOT TELL>

<Two or three sentences in plain words: can a real user use this, and what
is the worst thing they will hit. Say how many passes are agent-reported
(`ct.py record`, not executed by a test). If the gate reports "no current
independent review on record", repeat that next to READY.>

Use the verdict from `ct-check.py --require-ready --json`. Fresh receipts, all
flows executed, reconciled inventory, required cases and coverage, and no blocking
critical/high bugs are required. Blocked/traced flows are not counted as executed.

## Is the software alive

| Check | Result | Note |
|---|---|---|
| Install | | |
| Build / typecheck | | |
| Existing tests | | |
| Boot with seed data | | |
| Each service responds | | |
| Testing tools work | | |

## Goals

One row per goal, one line per route. A goal works only if every route works.
Evidence is one of `executed` (a test ran it), `agent-reported` (recorded with
`ct.py record`, not run by a test), `traced` (read in code, not run) or `blocked`.

| Goal | Route | Flow | Priority | Status | Evidence |
|---|---|---|---|---|---|
| | | | | | |

Totals: P0 <pass>/<total>, P1 <pass>/<total>, P2 <pass>/<total>,
unverified <n>, blocked <n>, executed <n>, agent-reported <n>.
Take the executed and agent-reported counts from `ct-check.py --json`
(`coverage.executed`, `coverage.agent_reported`); do not count them by hand.

## All bugs

From `.clickthrough/bugs.yaml`: every bug found so far, once each, worst first.

| Bug | What happens | Severity | Kind | How known | Flows | Proof | Status |
|---|---|---|---|---|---|---|---|
| | | | | | | | |

## Findings

Worst first. Each one is written so the builder can act on it.

### <n>. <what the user experiences> [<CLASS>] [<P0|P1|P2>]
- Flow: <id and title>
- User did: <steps, briefly>
- Expected: <what the intent says>
- Got: <what happened>
- Breaks at: <step and layer, and the cause if you found it>
- Evidence: <paths>

## Software checklist (ct-code)

Every check, with how it was done. "Not done" needs a reason.

| # | Check | Result | How known (ran / traced / read / not done) | Bugs |
|---|---|---|---|---|
| 0 | Project's own build, typecheck, lint, tests, dependency audit | | | |
| 1 | Errors caught and ignored | | | |
| 2 | Partial failure without rollback | | | |
| 3 | Retries and timeouts | | | |
| 4 | Writes to the wrong field, table or type | | | |
| 5 | Code disagrees with schema | | | |
| 6 | Missing constraints, orphans, soft-delete leaks | | | |
| 7 | Time handling | | | |
| 8 | Numbers, money, paging ranges | | | |
| 9 | Jobs that never catch up | | | |
| 10 | Jobs not safe to run twice | | | |
| 11 | Unbounded queries, N+1 | | | |
| 12 | Races and lost updates | | | |
| 13 | Settings with silent defaults or overrides | | | |
| 14 | Values that differ between components | | | |
| 15 | Health checks and logs | | | |
| 16 | Dead code, not-implemented paths, debug output | | | |
| 17 | Duplicated logic that drifted | | | |
| 18 | Build and dependency health | | | |

## Security checklist (ct-security)

Every check, with how it was done. "Not done" needs a reason.

| # | Check | Result | How known (ran / traced / not done) | Flows or finding |
|---|---|---|---|---|
| 1 | Read without permission (ids, other tenant) | | | |
| 2 | Act above your role | | | |
| 3 | Mass assignment | | | |
| 4 | What keys and agents can do that needs a human | | | |
| 5 | Prompt injection to action | | | |
| 6 | Destructive and control-changing actions are audited | | | |
| 7 | Egress channels (webhooks, exports, integrations) | | | |
| 8 | SSRF | | | |
| 9 | Leaks through side doors (raw API, errors, emails, exports) | | | |
| 10 | Injection | | | |
| 11 | Crash on bad input | | | |
| 12 | Sessions (logout, links once, cookies, CSRF, removal) | | | |
| 13 | Brute force and rate limits | | | |
| 14 | Secrets | | | |
| 15 | Privacy export and erase complete | | | |
| 16 | Retention runs; legal pages exist | | | |
| 17 | Dependencies | | | |

## Coverage

| Area | Flows listed | Tested | Pass | Fail | Likely broken | Blocked |
|---|---|---|---|---|---|---|
| | | | | | | |

## Navigation

| Nav item | Opens | Result |
|---|---|---|
| | | |

Pages with no way in: <list or none>
Promised but not found: <list or none>

## Errors seen along the way

Console errors, failed network calls and server log errors seen during
flows, including flows that passed.

| Where | Error | Flow |
|---|---|---|
| | | |

## Seen on the walk, not counted as failures

<Things a user would find confusing or awkward that broke no flow: no
confirmation, no undo, unlabelled fields. One line each, or "none".>

Walked from rerun captures (not run a third time): <flow ids and capture paths, or "none">.

## Likely broken (traced in code, not run)

Flows that could not be run, where a trace through the code shows a break.
Worst first. Not confirmed: each needs one real run.

| Flow | What the user would see | Where it breaks | Confidence | What would confirm it |
|---|---|---|---|---|
| | | | | |

## What a tester needs to run this for real

<The filled tester kit (`.clickthrough/templates/tester-kit.md`): only the
items this product needs, each with the flows it unlocks. Exactly enough
for the next run to test the blocked flows.>

## Where flows ran

| Target | URL or how started | Data rule | Flows run |
|---|---|---|---|
| Code | | read only | |
| Local copy | | test data | |
| Staging | | human's test accounts and tenants | |
| Production | | read only | |

## Not verified

| Flow or surface | Why | What would be needed |
|---|---|---|
| | | |

## Stubs and limits

<Third-party services stubbed, things this run could not judge.>

- Flaky flows (different result on rerun): <list or none>
- Test defects found and fixed during this run: <list or none>
- Test tooling added to the project: <packages and files, or none>

## Changes since the previous audit

New failures, recovered flows, removed flows and still-blocked flows, from
`ct.py status --compare`, with the assertions each rerun flow observed
differently (`assertion_changes`). State whether this was a full audit or a narrower check.

## Quality dimensions

Summarize coverage.yaml: applicable checks, executions, failures, blocked checks,
and reasons for exclusions. Include supported browsers/devices, performance limits
and dataset sizes, and provider sandbox results separately from service doubles.

## Next action and cost

The next flows/checks to run, what unlocks them, elapsed time and observed usage.
Do not estimate token cost as if it were measured. Respect the user's cap.
Quote `ct-budget.py status` for tokens and minutes, or write "not measured".
