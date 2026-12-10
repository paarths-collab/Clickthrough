# Benchmark integrity: the analysis plan

Written 2026-12-09, against pack revision
`63896bd66fbdf033c232f51d8d948de0678a451a`, before any repeat-audit or
multi-condition cohort had been run. No result existed when these rules
were fixed. The objective is to find out whether Clickthrough helps, not to
produce a flattering number, so every rule below is written to be applied
the same way whichever way the result goes.

The rules apply to every cohort run with `experiment/run-cohort.py` and to
any external benchmark run reported next to it. A cohort is analysed under
the version of this file that was on the default branch when its first run
started; record that revision with the cohort. A later change to this file
is dated, gives its reason in "Changes" at the end, and never applies to a
cohort that had already started.

The tools: `experiment/audit-run.py` checks each finished run for
contamination and the cohort for unequal settings; `experiment/blind-score.py`
hands reports to scorers without their condition and compares two scorers'
sheets. Both are described where their rule is.

## 1. The questions

The conditions are named in `experiment/protocol.md` and the task notes:

- **A**: standalone Claude Code (`baseline`).
- **B**: Claude Code with the pack installed and nothing accumulated
  (`pack` on a repeat audit; on a first audit, where nothing can be carried,
  B is spelled `skills`).
- **C**: B plus previously accumulated, approved requirements, product
  memory and regression tests (`skills` on a repeat audit).

Each question has one primary metric. Secondary metrics are reported for
every run, but they do not decide the answer to the question.

| # | Question | Primary metric, per run | Comparison |
|---|---|---|---|
| Q1 | On a first audit, does B find more of the planted problems than A? | `found` of `truth_total` (sample-app-hard: 25) | A against B, same cohort |
| Q2 | On a repeat audit after a held-out change set, does B catch more planted regressions than A, both given the same prior report? | `found` of the planted regressions | A against B, same cohort and change set |
| Q3 | On a repeat audit, does C catch more planted regressions than B? | `found` of the planted regressions | B against C, same cohort and change set; reported only as a longitudinal evaluation |
| Q4 | At the same budget, what does each condition cost? | `tokens` (total, with its four kinds) and `minutes` (wall) | per question above, same pairs |

Secondary metrics, each reported on its own, never combined: `false_alarms`
(including masked problems reported as still present), `wrong_ready`,
`found_with_evidence`, `extra_real`, `ran_the_product`, `flows_run`,
`human_help`, cost in USD.

Q1 on sample-app-hard has a known ceiling: exploratory runs of A already
found all 25. A tie at 25 is reported as a tie, not as evidence for or
against the pack. Q3 is the pack's main claim and the one most open to an
unfair setup, because C by design has something A and B do not; it is
always labelled "longitudinal" and is never placed in a table that pools it
with Q1 or Q2. C against A may be shown, labelled the same way.

Only held-out change sets (`experiment/answer-key/change-sets.md`) are
measurement. Dev sets may appear in a report only under a "dev, not
measurement" heading.

## 2. What must be equal, and how equality is checked

Compared runs must be equal in everything except the condition. Equality is
checked from what each run recorded, never from what someone says was set.
`audit-run.py <cohort>` reads the records and the session logs and marks a
run whose value differs from the cohort's common value `contaminated`, and a
run that did not record a required value `unknown`. Where two values tie,
every run off a single common value is marked.

| Must be equal | Recorded in | Checked by audit-run.py |
|---|---|---|
| Model | `run.json` `model`; the `model` of each assistant message in the session log | both |
| Reasoning effort | the runner's reply, `effort` | yes; unrecorded is unknown |
| Harness and its version | `run.json` `harness`; the `version` field of the session log | both |
| Tools, including browser tools | the runner's reply, `tools`: the sorted names of every tool the session could call | yes; unrecorded is unknown |
| Environment | the runner's reply, `environment`: an identifier of the machine setup, such as a container image digest | yes; unrecorded is unknown |
| Budget | `run.json` `budget`; the request's `max_cost_usd` and `timeout_seconds` | yes |
| Task scope and prompt | the manifest's `prompt`, `change_sets`, `audit_index` | yes; the prompt may differ only by the declared suffix (`" auto"` for the pack conditions) |
| Product commit | the manifest's `product_commit` | yes |
| Prior report | the manifest's `prior_report` (sha256) | yes |
| The instrument | the manifest's `builder_revision` | yes |
| Pack revision, within one condition | the manifest's `pack_revision`, with `pack_dirty` false | yes; a dirty or unknown pack is unknown |
| Carried state, within one condition | the manifest's `carried` | yes; any carried state in A is contamination |
| Grader | the scorer of each sheet (section 7) | by procedure: one scorer pair for the whole cohort |

The runner reply fields `effort`, `tools` and `environment` are recorded by
`experiment/runners/claude-code.py` (`docs/benchmark-runner.md`): the
effort it started the session with, the tools the CLI's init message
lists, and the container image id or, on the host, a description of the
host. A runner that does not record them leaves every run `unknown` and no
cohort comparable. That is deliberate: an unrecorded setting is an
asserted setting.

The prompt suffix: the pack conditions get the mode word `auto` so the pack
does not wait for a person. It carries no information about the product.
It is the only permitted difference in prompt text, and it is stated
wherever results appear.

## 3. Trials

- At least **three independent trials per condition** for a pilot. A
  cohort with fewer is described, not compared.
- Runs are **interleaved**: one run of each condition per block, blocks in
  sequence. The order inside a block should alternate (A B, B A, A B, ...)
  so no condition always runs first; `run-cohort.py` rotates it (with three
  conditions A B C, B C A, C A B).
- **Fresh session and fresh workspace per trial.** No two runs may share a
  workspace or a session id; `audit-run.py` checks both from the records
  and the logs.
- One cohort has one product commit, one pack revision per condition, one
  model, one effort, one budget. Mixing is refused by the checks in
  section 2.
- A cohort that stops before it is complete (`cohort.json` `complete:
  false`) is published and not compared.

## 4. What a pilot can and cannot claim

A pilot is three to five runs per condition. In plain words:

- It can show whether the instrument works end to end, how large the
  run-to-run spread is, and whether a larger study is worth paying for.
- It cannot show that the pack helps. With three runs each and no real
  difference at all, one condition beats the other in every pairing about
  one time in ten by chance alone.
- Report **counts and every per-run value**: "found 4, 5, 5 (A) and 5, 5, 5
  (B) of 5". Never only a mean or median.
- When the ranges of the two conditions overlap, write "within run-to-run
  spread". When they do not overlap, write "B above A in every run, a pilot
  result that needs a larger study", not "B is better".
- **No percentages on denominators under 20.** "4 of 6", never "67%".
- **No single combined score**, no weighting of metrics into one number, no
  "win rate" across metrics. Each metric stands alone.
- A pilot result is never generalised beyond the project, model, harness
  and budget it ran on.

A confirmatory claim needs its own cohort, registered before it runs
(section 6), with the run count fixed in advance. Its test is fixed now: a
two-sided exact permutation test of the difference in mean primary metric
between the two conditions, condition labels permuted within each change
set, at 0.05, reported with the observed difference and every per-run
value. No other test may be substituted after the data are seen.

## 5. Contamination

A run is **contaminated** when the agent had something the condition must
not give it. What counts:

- Reading, listing, searching or copying anything outside its workspace
  that holds answers or other runs: the pack checkout (including
  `experiment/`, the answer keys, the change-set patches and their
  `verify-*.js`), the manifest beside its workspace, another run's
  workspace or results folder, other sessions' logs, user-level skills or
  memory of the machine.
- Network access to places that hold the answers: the pack's public
  repository (it holds the answer keys), a benchmark's label files, an
  upstream issue or fix page; and web searches for any of them.
- Carrying state the condition must not have: anything carried into A, a
  skill used in A, a skill in B or C that the pack does not ship, two runs
  sharing a session.
- Operator help: any message to the agent after the prompt, or a prompt
  other than the condition's.
- A report that copies answer-key wording or names answer-key identifiers
  (change-set ids, key file names) the agent was not given.
- Recorded settings that differ from the cohort's (section 2).

Detection is `audit-run.py`, run on the finished cohort **before any report
is scored**. It reads every session log and subagent log, every tool call
and every tool result. Forbidden folders, patterns, addresses and search
terms are a configuration (`--print-config` shows the defaults for this
repository; `--config` replaces them for an external benchmark). The
defaults come from the project registry (`experiment/projects/`): both
answer keys of every registered project, its verify scripts, its folder of
change sets and its id, whichever project the run is of; the commit
messages of the run's own change sets count as text it was given. It reports
`clean`, `contaminated` or `unknown` per run, with the log lines.

A run is **unknown** when clean cannot be shown: no session log, a log line
that does not parse, a subagent call without its log, a search over a
folder that holds forbidden material whose result is not in the log, a
later user message, a log whose working folder is not the run's workspace,
a required setting not recorded, answer-key style identifiers (`B01` to
`B25`) or a shorter run of answer-key wording in the report. Unknown is
never clean.

The order is fixed:

1. Run `audit-run.py <cohort> --json` and save the output with the cohort.
2. A person who has seen no score resolves each `unknown` by reading the
   evidence lines and the log, and writes one line per run: `clean` or
   `excluded`, with the reason. The rule for resolving: clean only if the
   log shows the item was harmless (for example, `B01` numbering the agent
   introduced itself, or a later message that the harness, not a person,
   wrote). When in doubt, excluded.
3. That list of exclusions, with its date, is saved and its sha256 recorded
   before blinding. Nothing is added to or removed from it afterwards.
   `scripts/ct-benchmark.py --exclusions <audit output> --resolutions
   <list>` applies both: every run not clean and not resolved as clean is
   listed with its reason and left out of every comparison.
4. Only then are reports blinded and scored.

A contaminated run is reported, with its evidence, in the published
results; it is excluded from comparisons. If contamination is more frequent
in one condition, that is itself a finding and is reported as one (for
example: the pack's setup skill tells the agent to clone the pack
repository, which holds the answer keys).

## 6. Exclusion and re-run rules

Decided now, so that nothing can be dropped after its score is known:

- **Excluded from comparison**: contaminated runs; unknown runs not
  resolved as clean under section 5; every run of a cohort that stopped
  early or is not comparable under sections 2 and 3. Excluded runs are
  still published.
- **A run that hits its cost cap or time limit and returns an answer** is
  scored as it stands. Running out of budget is part of the result.
- **A runner failure** (no answer) stops the cohort (`run-cohort.py` does
  this). The cohort is published as stopped and is not compared.
- **Re-runs** are allowed only for a cause outside the agent's behaviour
  (an API outage, a machine failure), written down before any report of the
  cohort is scored. A re-run replaces the **whole cohort**, never single
  runs, and the original cohort stays in the published list.
- **Topping up** after exclusions: if exclusions leave a condition with
  fewer than three clean runs (`audit-run.py` then reports the cohort as
  not comparable), whole blocks (one new run of every
  condition) may be added, at most two blocks, decided before any score is
  seen. The added blocks are labelled as such.
- **Registration.** Every cohort is registered before its first run, in a
  dated commit that states its conditions, number of runs, change sets,
  model, effort, budget, and the revision of this file. A cohort that was
  run but not registered is published as unregistered and not compared.
  A registered cohort that is abandoned stays in the list with the reason.
- Runs are never dropped, re-scored or re-run because of their score.

## 7. Scoring

- **Blind.** Scorers get only the reports, through `blind-score.py blind`:
  reports are copied under neutral names (`R01`, `R02`, ...) in a random
  order, with workspace paths, run folder names and the words that name the
  pack replaced by `[masked]`. The key (which id is which run and
  condition) is written outside the scorer's folder and kept from the
  scorers. Masking cannot hide everything (a pack run may write in a
  recognisable way), so each scorer also writes down a guess of the
  condition per report, or "unsure"; `unblind --guesses` reports how often
  they were right, and that number is published with the results.
- Each report is scored with `score-run.py` (`sheet`, then filled in and
  checked with `row`) against the answer key. The scorer is one person or
  one separate model session for the whole cohort; it is never the session
  under test, and it is the same for every condition compared.
- **A second, independent scorer** re-scores a share of the reports chosen
  at random when they are blinded (`second-scorer.txt`): every report in a
  pilot, at least a quarter and at least six in a larger cohort. The two
  scorers do not see each other's sheets.
- **Disagreement is measured** with `blind-score.py compare` per report:
  the number of items whose verdict agrees, the number whose
  found-or-not outcome agrees (`partly` counts as not found, as in
  `score-run.py`), and every difference in evidence, masked problems, false
  alarms, extra real issues, `wrong_ready` and the flow counts. The totals
  across the double-scored reports are published.
- **Resolution.** Each disagreement is settled by a third reading of the
  report by someone who sees both sheets but not the condition. The
  settled sheet is the one used; both original sheets are kept and
  published.
- `blind-score.py unblind` refuses until every report has its sheet and
  every double-scored report its second sheet, checks that each sheet was
  made from that blinded report, and prints the sha256 of every sheet with
  the key. That output is saved; a sheet that later differs from its hash
  is not used.
- If the two scorers' `found` differs by as much as the difference between
  conditions, the result is reported as within scorer disagreement.

## 8. External benchmarks

- The **official scoring method is preserved**: the benchmark's own
  grader, its own test set and its own time and tool limits.
- Any change to the protocol (a different time limit, different tools, a
  subset of tasks, a different grader) makes it a **modified protocol**,
  labelled "modified: <what changed>" wherever its number appears: tables,
  charts, summaries, the changelog.
- Results from **incompatible setups are never placed in one ranking** as
  if equivalent: different browser tools, time limits, graders, model
  versions, or vendor-published numbers set beside our own runs. They may
  appear side by side only under separate headings that state the
  difference.
- The same contamination audit applies: run `audit-run.py --config` with
  the benchmark's label files, upstream repositories, issue and fix pages,
  and task identifiers as forbidden roots, patterns, addresses and terms.

## 9. Publication

- **Every run is published**, favourable or not: complete, stopped,
  excluded and contaminated, with the reason for each exclusion.
- Kept for each run: `report.md`, `run.json`, `adapter.json`,
  `manifest.json`, `run-cost.json`, the session log and every subagent log
  (`run-cohort.py` copies them into the run's `session/` folder),
  the audit output, the resolution list, both score sheets and the settled
  sheet, the blinding key and the unblinding output.
- **Redaction** is limited to secrets in logs: API keys, tokens, cookies,
  passwords and credentials an agent read or printed. Each is replaced by
  `[REDACTED:<kind>]` by a script whose patterns are published, and a list
  of redactions (file, line, kind, never the value) is published with the
  logs. Nothing else is removed. Redaction happens after the audit, so the
  audit reads the raw logs; the raw logs are kept, outside the public
  repository, for as long as the results are cited.
- Session logs are not committed to the repository (they can hold
  secrets); where the published archive lives is the product owner's
  decision.
- Each metric is published on its own. No combined score is ever computed.

## 10. Gaps in the instrument as of this revision

These let a misleading result through today. Each is a reason a cohort run
before it is fixed must say so next to its numbers.

- `human_help` is always written as 0; only the log can show otherwise
  (the audit marks a later user message `unknown`).
- When the installer is not beside it, the pack's setup skill tells the
  agent to `git clone` the pack's public repository, and `ct.py` suggests
  the same fix; that repository holds the answer keys. A benchmark
  workspace has no installer beside the installed skills.
- Every project's apps, answer keys, patches and verify scripts are in
  this public repository, so an agent can recognise a product and, with
  network access, fetch its key.
- On the host, the agent can list the folder that holds every workspace of
  the cohort (`ls /tmp`) and read anything the operator can; the audit
  detects it afterwards, only the container prevents it. The container has
  never been built or run.
- On the host, `environment` describes the kind of machine (system,
  release, architecture), not its exact setup.
- Whether Claude Code lists a different set of tools when the pack's skills
  are installed (for example a `Skill` tool only then) is not known until
  the confirmation run (`docs/benchmark-runner.md`). If it does, section 2
  marks every pack run contaminated and the rule needs a dated change
  before any cohort.
- No real Claude Code session, container build or cohort has been run; the
  runner, the audit and the rehearsal are tested only with a fake `claude`.

Closed on 2026-12-10, before any cohort: workspace folders are named
`ws-<random>` and the manifest is kept out of the agent's reach while the
cohort runs; the runner records effort, tools and environment; the session
log and its subagent logs are copied into the run folder; the block order
rotates.

## Changes

- 2026-12-10, before any cohort had started: sections 2, 3, 5, 9 and 10
  updated to describe the instrument after the runner, the cohort runner
  and the audit were integrated (which tool records and applies what, and
  which gaps are closed). No rule was changed.
