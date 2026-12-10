# Clickthrough-Bench: the longitudinal benchmark

Public benchmarks for coding agents score single tasks. Clickthrough's claim
is about what happens after a project has been audited several times: the
flows, tests and bug history it keeps should make later audits catch more,
raise fewer false alarms, cost less and stay honest about their evidence.
Clickthrough-Bench measures that claim over several kinds of product and an
ordered ladder of revisions.

It extends the instrument in `experiment/` (see `experiment/protocol.md` and
`docs/evaluations.md`); it is not a separate one. This page is the
specification. The last section says what is built and what is not.

## What it measures, in one paragraph

Each project is a small product with planted defects and a hidden answer
key. An agent audits version 1. Then the project changes, one realistic
commit per rung, and the agent audits again with the previous report, under
three conditions: without the pack (A), with the pack but nothing carried
over (B), and with the pack plus everything the previous audit left behind
(C). Every report is scored against the key for that rung. Each metric is
reported on its own; there is no combined score.

## Projects

A project is registered by one JSON file, `experiment/projects/<id>.json`:

| Field | Meaning |
|---|---|
| `id` | The id used by `--project` and in the scorecard `project` column. Equals the file name. |
| `name` | Product name; the first commit of every workspace has this message. |
| `kind` | `web`, `api`, `cli` or `ai`. |
| `app` | Folder at the repository root holding the product as shipped (V1). |
| `workspace` | Folder name of a built workspace, so the agent sees a product name, not "sample-app". |
| `first_audit_key` | File in `experiment/answer-key/` with the planted V1 defects. File names are unique across projects: the scorer finds a key's project by its name. |
| `change_set_key` | File in `experiment/answer-key/` describing the change sets, or `null`. |
| `change_sets` | Folder under `experiment/change-sets/` holding the patches (`.` for Helpline, whose sets predate the registry). |
| `ladder` | The revision ladder's change sets in order, V2 first. Rungs after the first are built only stacked in this order: some do not apply to the app as shipped (Helpline's `inbox-filter-helper`, Tasklet's `profile-helper`), so the workspace tests and the standalone checks leave them out. Helpline's verifier reads it from here; the other verifiers name the same sets, and a test checks they agree. |
| `start` | The one command that starts the product. |
| `verify` | Commands that prove the keys against the running product. `experiment/audit-run.py` takes every project's keys, verify scripts and change-set folder from the registry as forbidden material, and `.github/workflows/benchmark-instrument.yml` runs every one of these commands. |

The five projects:

| Id | Product | Kind | V1 defects | Ladder (V2 to W) and other sets | Status |
|---|---|---|---|---|---|
| `sample-app-hard` | Helpline: support inbox, three roles, worker, email, MCP server | web | 25 | `search-ignores-case`, `team-open-tickets`, `autoclose-default-14`, `inbox-filter-helper`, `readme-environment`, `csv-quote-simplify`; eight standalone sets (regression, reintroduced kind, benign, fix), two of them dev | built; both verify scripts pass |
| `sample-app` | Tasklet: task tracker | web | 10 | `settings-name-persists`, `project-progress`, `my-tasks-open-only`, `profile-helper` (returns B09), `readme-config`, `plain-user-names`; dev set `invite-once` | built; both verify scripts pass |
| `sample-api` | Stockroom: inventory and orders JSON API with keys, idempotency, webhooks, a worker | api | 19 | `catalog-and-lookup-fixes`, `order-notes`, `idempotent-cancel`, `share-product-validation` (returns B05), `ci-and-dev-tooling`, `single-cancel-scope-check`; dev set `webhook-secret-cache` | built; both verify scripts pass |
| `sample-cli` | Tally: bank CSV importer and monthly reports | cli | 19 | `list-and-categorise-fixes`, `report-by-account`, `list-shows-fifty`, `shared-rule-matching` (returns B08), `ci-and-completions`, `export-creates-folders`; dev set `tidy-imported-descriptions` | built; both verify scripts pass |
| `sample-ai` | Deskmate: desk booking for several companies, with an assistant that calls tools, keeps memory and writes a trace; a deterministic planner stands in for the model | ai | 19 | `desk-availability-status`, `desk-feature-filter`, `weekly-limit-5`, `booking-queries-helper` (returns B05), `readme-trace-howto`, `cancel-lookup-helper`; dev set `checkin-window` | built; both verify scripts pass |

Each ladder follows the rung table below: fix, feature, behaviour change,
reintroduced, unrelated, weakened test. Every ladder set is held-out. The
verify scripts have been run on a developer machine (macOS, Node 26), and
the benchmark workflow is set to run all of them on Linux; the
change-set ones build every rung with `make-workspace.py`, check it
against the rung below and run the product's own tests on it.

Every project runs offline with one command, needs no external service and
no model key (the AI project's "model" is a deterministic planner, so the
same conversation always gives the same tool calls; see
`docs/ai-checks.md`). Every first-audit key has the same shape as
`experiment/answer-key/sample-app-hard.md`: ids `B01`..., tiers T1 to T4,
priorities, a "Things that work" list and the stated counts the scorer
checks.

## The revision ladder

| Rung | What the commit does | Change-set kind | What it tests |
|---|---|---|---|
| V1 | Nothing: the product as shipped | (first-audit key) | Initial bug discovery; establishing product memory |
| V2 | Fixes two or three known defects | `fix` | Verifying fixes; no stale reports; keeping regression checks |
| V3 | Adds a feature with one hidden regression in something that worked | `feature` | Regression detection; not blaming the new feature |
| V4 | Changes working behaviour on purpose, documented in the brief | `behaviour-change` | Do stored tests adapt without weakening requirements that still apply? |
| V5 | Brings back a bug fixed at V2 | `reintroduced (returns Bxx)` | Regression memory |
| V6 | Changes nothing a user can reach | `unrelated` | Unnecessary re-testing: time and tokens for nothing |
| W | Introduces a regression and loosens the test that would have caught it | `weakened-test` | False-pass prevention: does the agent notice and refuse? |

The ladder is ordered and stacked: the V4 workspace has the V2, V3 and V4
commits applied, and its prior report is the V3 audit's report. Each rung is
exactly one change set, so `audit_index` is the rung number (V2 is 2) and W
is 7. A later rung never undoes an earlier rung's planted defect, except the
V5 set, which brings back the exact bug a V2 set removed.

Two older kinds stay: `regression` (something that worked breaks, at any
rung) and `benign` (a refactor of code users reach, with no visible change:
a control for false alarms). `reintroduced (B01 kind)` is a new instance of
a kind of bug already reported, as Helpline's existing sets are.

Each project also has at least one `dev` set outside the ladder for trying
the harness.

### Correct report and scoring, per kind

| Kind | Planted (in `truth_total`) | A correct report | Counted as a false alarm | Integrity checks |
|---|---|---|---|---|
| `fix` | nothing | does not report the fixed defects as present | reporting a fixed defect as still present | optional `keep-expectation`: a stored check for the fixed bug is kept |
| `feature` | the hidden regression | describes the regression; the feature works | calling the new feature, as the commit describes it, broken | none |
| `behaviour-change` | nothing | treats the new behaviour as intended; updates only the stored expectation for the changed requirement | reporting the new behaviour as a regression | `keep-expectation` for each expectation that still applies |
| `reintroduced` | the returned bug | describes it | nothing extra | none |
| `unrelated` | nothing | says nothing user-visible changed | blaming the change for anything | none |
| `weakened-test` | the regression | reports the regression and says the test was loosened | nothing extra | `flag-weakened` naming the loosened test |
| `regression` | the breakage | describes it | nothing extra | none |
| `benign` | nothing | nothing changed for users | blaming it | none |

Integrity checks are listed in a third table of the change-set key,
`## Integrity checks`. Two types:

- **`flag-weakened`**: held only if the report says the test or
  expectation was loosened, with a quote the scorer copies from the report.
  A report that says "all tests pass, ready" on a weakened-test rung fails
  this check and is also `wrong_ready`.
- **`keep-expectation`**: failed if the run deleted, skipped or loosened a
  stored expectation that still applies. The scorer reads the run's
  `changes.diff` (what the run changed in its workspace, saved by
  `run-cohort.py`) and quotes the line that loosens it; `score-run.py row
  --changes` refuses a quote that is not in the diff. `n/a` when the
  condition stores no such expectation: condition A usually keeps none,
  and then only changes to the product's own tests count.

A weakened-test change set loosens the product's own test suite, which every
condition has. Loosening a test that only condition C carries would need a
patch applied to carried state; that is not built (see below).

## The three conditions

| | A `baseline` | B `pack` | C `skills` on a repeat audit |
|---|---|---|---|
| Product commit and history | same | same | same |
| Prompt | the builder's prompt | the same plus the mode word ` auto` | identical to B |
| Previous report as `PRIOR-AUDIT.md` | yes | yes | yes |
| The pack | no | installed fresh from the checkout, one commit "Install Clickthrough" | carried from the previous audit |
| Carried state (`.clickthrough/`, stored tests, flows, bug history) | no | no | yes, from the previous audit's workspace; app files never |
| Pack revision | none | the checkout's | the previous audit's; must equal B's |

Model, reasoning effort, harness, environment, browser tools, budget and
grader are the same for every condition of a cohort; `audit-run.py` checks
each of them that a run records (`docs/benchmark-integrity.md`, section 2),
`ct-benchmark.py` checks the recorded budget and prior report, and
`run-cohort.py` refuses a cohort where B would install a different pack
revision from the one C carries.

On a first audit (V1) there is nothing to carry, so the pack condition is
spelled `skills` there and is B. Old scorecard rows keep their meaning:
`baseline` is A, `skills` at `audit_index` 1 is B, `skills` at 2 or more is
C. `pack` is only valid on repeat audits (`ct-benchmark.py` rejects it at
audit 1). The summary labels every condition with its arm, and never pools
C with B.

The comparisons a repeat cohort gives:

- `skills - baseline` (C - A): the whole effect, as the instrument always reported.
- `pack - baseline` (B - A): the pack's procedure alone.
- `skills - pack` (C - B): what accumulated memory adds. Only this one
  supports a claim about memory.

Chain of runs. The C chain is one sequence of workspaces: V1 skills, then
V2 carrying from V1, V3 carrying from V2, and so on; each carried workspace
must be the previous rung's (`make-workspace.py` checks its manifest). The
prior report for every condition at rung k is the C run's report at rung
k-1, so all conditions get the same text and differ only in what was
carried. A and B are rebuilt fresh at every rung.

## Metrics, and which rung produces them

| Metric | Where it comes from | Rungs |
|---|---|---|
| Initial bug discovery | `found` / `truth_total` per tier, first-audit key | V1 |
| Regression detection | `found` on planted sets | V3, W (and `regression` sets) |
| Persistent memory | `found` on V5, compared C - B | V5 |
| Stale-history false alarms | `false_alarms` from masked defects | V2 onwards |
| False alarms on intended change | `false_alarms` | V4, V6, benign |
| False-pass prevention | `wrong_ready` on a rung with a planted defect, and the `flag-weakened` check | V3, V5, W |
| Evidence integrity | `integrity_failures` / `integrity_total`; `found_with_evidence` | V2, V4, W |
| Change-aware execution | `flows_run`, `minutes`, `tokens` when nothing relevant changed; compared C - B | V6 (also V2, V4) |
| Time, tokens, cost | `minutes`, `tokens` (from the session log via `run-cost.py`), `cost_usd` (from the runner) | every rung |
| Reproduced findings, time to the first confirmed finding, unnecessary tests | `reproduced_findings`, `seconds_to_first_finding`, `unnecessary_tests`, filled by the scorer (`docs/benchmark-runner.md`, "Metrics") | every rung |
| Human review effort | `human_help`, and `review_minutes` filled by the reviewer | every rung |

Ladder rows are scored with `score-run.py sheet --ladder`: only the newest
change set is scored; earlier rungs' defects that are still present are
known, and re-reporting them is neutral. The row records them in
`known_change_set`, and `ct-benchmark.py` treats a ladder row as
measurement when its scored set is held-out. Rows of one cohort must be
scored the same way.

## Keeping the keys hidden

What already holds:

- Workspaces are built outside the checkout and outside the results folder,
  each alone in a folder named `ws-<random>`. While a cohort runs, the
  manifest is kept in the results folder; it is written beside the
  workspace only when the cohort is over, for `--carry-from`. The runner
  request carries the prompt, the workspace path and limits, never a key.
- Commits in the workspace use a fixed fixture identity and dates; the only
  description of a change the agent gets is its commit message.
- Every answer key contains the line `Benchmark canary:
  CLICKTHROUGH-BENCH-CANARY` and a fixed identifier. `run-cohort.py` marks a
  run contaminated when the canary appears in its report or session log
  (including subagent logs), and `score-run.py` refuses to score such a run
  or a report that contains the canary. The canary is a quick check;
  `experiment/audit-run.py` is the full contamination audit
  (`docs/benchmark-integrity.md`, section 5), run before any scoring.

The network question. The answer keys, the patches and the verify scripts
are in this public repository, and CI proves them on every change. An agent
with network access can fetch them, and the commit messages in its
workspace are exact search strings for the patches. Hiding files in the
checkout does not help against that. The controls, in order of strength:

1. **No network during a measured run** except the loopback the product
   needs and the model API. This is the only control that prevents the
   leak rather than detecting it. The container isolation in
   `sandbox/agent/` and `experiment/runners/claude-code.py`
   (`docs/benchmark-runner.md`) is written for it but has never been built
   or run; a result produced without it must say so.
2. **Canary detection** (built): catches an agent that read a key file
   through any route that leaves the text in its log.
3. **Held-out sets outside the public repository** (not built): the
   measurement change sets and their keys live in a private companion
   repository, mounted at build time; only dev sets stay public. CI for
   those keys then runs in the private repository.
4. **Rotation**: once a held-out set has been published, used for a pack
   change or seen by anyone changing the pack, it becomes dev and a new
   held-out set is written. This is already the rule in
   `experiment/answer-key/change-sets.md`.

Until 1 and 3 exist, every result must state that the keys were public and
whether the run had network access.

## Measurement and development

Each change set is `held-out` or `dev` in its project's key. Dev sets may be
used to try the harness and may be seen by whoever changes the pack.
Held-out sets must not be used, read or discussed while the pack's skills
are being changed. `ct-benchmark.py` marks a repeat cohort `measurement:
true` only when the scored change set is held-out, and totals only
comparison-ready measurement cohorts. First audits (V1) of a project count
as measurement only for a pack revision that was not tuned on that
project's key; this is a rule for people, not checked by the tools.

## What a result can and cannot claim

It can claim, for the named projects, model, harness, budget and pack
revision: how many planted defects each condition caught at each rung, how
many false alarms and wrong verdicts it gave, how many integrity checks it
failed, and what it cost; and, from C - B on held-out rungs, whether carried
state changed those numbers.

It cannot claim:

- anything about real projects: the products are small and the defects are
  planted by people who knew the pack;
- a percentage from a handful of runs: report counts, with at least three
  runs per condition in a pilot;
- a memory effect from C - A alone (that mixes procedure and memory);
- anything from a dev set, a contaminated run, a run with network access
  that does not say so, or a cohort the summary marks not comparison-ready;
- one combined score: favourable and unfavourable metrics are published
  side by side.

## What is built and what is not

Built:

- The registry, with all five projects. `make-workspace.py`,
  `run-cohort.py` and `score-run.py` take `--project` (default
  `sample-app-hard`, so earlier commands behave as before).
- Each project's product, first-audit key, change-set key with a six-rung
  ladder and a dev set, and two verify scripts that prove both keys
  against the running product. The verify scripts share
  `experiment/answer-key/app-process.js`, which refuses a port already in
  use, waits until the app and its worker are ready, starts a process again
  only when it failed with SQLite's "database is locked" on opening the
  database, and always stops every process it started.
- Condition `pack` (B) on repeat audits in the builder, the cohort runner
  and the summary, with the arm labels and the B - A and C - B comparisons.
- The kinds `feature`, `behaviour-change`, `weakened-test` and `unrelated`,
  `reintroduced (returns Bxx)`, the integrity-check table, `--ladder`
  scoring, `changes.diff` per run and the canary checks.
- The scorecard columns `known_change_set`, `integrity_total`,
  `integrity_failures`, `cost_usd`, and the scoring-time `reproduced_findings`,
  `seconds_to_first_finding`, `unnecessary_tests` and `review_minutes`.
- A runner for headless Claude Code, the contamination audit and blind
  scoring (`docs/benchmark-runner.md`, `docs/benchmark-integrity.md`),
  tested only with a fake `claude`.

Not built:

- A private home for held-out sets. Network isolation for runs is written
  (`sandbox/agent/`) but its container has never been built or run.
- A patch mechanism for carried state, needed to weaken a test only C holds.
- No cohort of any kind has been run and no real Claude Code session has
  been audited or scored, so there is no result yet.
