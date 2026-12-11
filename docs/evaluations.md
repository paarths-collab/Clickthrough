# Measuring Clickthrough

The saved scorecard contains exploratory runs and one small pilot cohort, not
evidence of a recall gain. The hard demo's earlier baseline and treatment both
found 25/25 planted issues. They used different commit IDs, and the notes record
prompt/triggering limitations. The pilot cohort (four headless runs, two per
condition) is not a comparison: neither skills run executed the procedure (no
flows run, no receipts, no gate), so `ct-benchmark.py` leaves both out. Both
conditions found 24 or 25 of 25, and the skills runs used about three times the
tokens; [benchmark results](benchmark-results.md) has the numbers and what would
have to be run to learn more.

Cost so far: the baseline run took 12 minutes and 192,969 tokens, the skills
run 49 minutes and 478,810 tokens. That is one run each, on different product
commits, with the skill loaded by hand: not a comparison, and not a measure of
what the pack costs.

There are no case studies on real projects yet; every recorded run is on the
two bundled demo apps. `experiment/score-run.py` can score a run on your own
project against a known-issues list written first
(`experiment/known-issues-template.md`); such rows say "ground truth
self-reported", because when the list was written cannot be checked.

Use `experiment/protocol.md` with fresh sessions, hidden answer keys, the same
product commit, harness and model, and at least two runs per condition. Keep the
product revision separate from commits that only install the pack. Record
`audit_index` (1 for initial audit, 2+ for repeat audits), pack revision, budget,
confirmed findings, false alarms, wrong readiness, time, tokens and human help.
Do not combine initial and repeat-audit costs. Test supported harness activation
separately from explicitly loading the skill. Include a real project and API/CLI
products before generalizing from the bundled web demos.

```bash
python3 scripts/ct-benchmark.py experiment/scorecard.csv
```

The summarizer groups exact product commit/harness/model/audit-index cohorts
and, for the skills condition, pack revision (the `pack_revision` column; the
baseline has no pack). Skills runs of different pack revisions are separate
cohorts and are never pooled. A blank revision, as in every row recorded before
the column existed, is reported as "pack revision unknown" and is not
comparable. It reports medians, cost per confirmed issue (tokens, minutes and
`cost_usd` dollars per found or extra real issue) and, for repeat audits, totals
of regressions caught and missed, false alarms, dollars and wrong verdicts. A
blank `false_alarms` means the extra claims were not checked: precision and the
false-alarm total are then unknown (null), not computed as if it were 0. A blank
`cost_usd` makes the dollar total null. When only some runs of a condition
leave `false_alarms` or `cost_usd` blank, that condition's median of the column
(and of precision or dollars per confirmed issue) is withheld and listed under
`median_unknown`, rather than taken from the checked runs alone. First audits (`audit_index`
1 or blank) and repeat audits are listed separately and never pooled.

A skills run counts only when it shows that the treatment ran the procedure:
`flows_listed` and `flows_run` above 0, `receipts` yes, and `gate_ran` yes
(`ct-check.py --require-ready` ran) or a `gate_not_run_reason`. Other skills
runs are left out of the cohort's numbers and listed under `excluded_runs` with
the reasons.

It labels a cohort as not comparison-ready, and says why, when it has fewer than
two runs per condition (counting only skills runs that ran the procedure), unequal or (for repeat audits) unrecorded budgets,
unequal or missing `prior_run` (both conditions must get the same prior report),
or an unknown pack revision. Repeat cohorts are marked `measurement: true` only
when their change set is listed as held-out in
`experiment/answer-key/change-sets.md`. Dev sets and sets missing from that file
are still summarized but marked `measurement: false` and never pooled. Only
comparison-ready, measurement cohorts go into the per-model, per-pack-revision
totals.

A scorecard row that contradicts itself stops the summary with exit code 2 and
the run id: `found` above `truth_total`, `missed` other than `truth_total -
found`, `found_with_evidence` above `found`, `wrong_ready` not yes or no, or
`condition` not baseline or skills, `receipts` or `gate_ran` other than yes, no
or blank, or `flows_run` above `flows_listed`. Blank numbers stay unknown, not
zero.

## Repeat audits

The pack's case rests on later audits: stored flows, tests and bug history should
catch regressions after a code change faster or more reliably. On
`sample-app-hard` a first audit cannot show a recall gain (the agent alone finds
all 25), so measure the repeat audit instead. `experiment/protocol.md` ("Repeat
audits after a change") has the procedure. The instrument:

- `experiment/change-sets/*.patch`: realistic commits on the hard demo, with
  regressions, reintroduced kinds of bug, benign refactors and a fix. Hidden
  key: `experiment/answer-key/change-sets.md`.
- `experiment/make-workspace.py`: builds a clean workspace with chosen change
  sets applied (fails if a patch does not apply), carries the first audit's
  state for the skills condition only, adds the same prior report for both
  conditions, and prints the product commit and the prompt.
- `node experiment/answer-key/verify-change-sets.js`: boots the unchanged app
  and each changed build and shows that each planted defect is present and the
  benign sets change nothing the probes can observe.
- `experiment/run-cohort.py`: runs one cohort headless through a runner command
  you supply (no default runner, model or account). It has the same cost rules
  as `ct-evals.py`. `experiment/claude-runner-example.py` is an example Claude
  Code runner, confined and with a cost cap; see `experiment/protocol.md`,
  "Running a cohort headless".
- `experiment/score-run.py`: builds the score sheet from the answer key and
  refuses quotes that are not in the report.

No repeat-audit cohort has been run yet. Until one has, nothing here says
whether the pack helps on repeat audits.

## Behavioral eval adapters

`ct-evals.py` runs every prompt in `evals/`, respecting its repetition count,
through a runner and a **separate grader session**. Both adapters are executable
commands that read one JSON object from stdin and write JSON to stdout.

Runner input: `prompt`, `settings` (including allowed tools and turn limit),
`fresh_session`, `max_cost_usd`, `timeout_seconds`.
Runner output: `answer`, `harness`, `model`, `tokens`, `cost_usd`.
The adapter must install/load this pack and enforce the requested session/tool,
turn and spending limits. Never expose the grader criteria to the runner.

Grader input: `prompt`, `answer`, `criteria`, `fresh_session`, `max_cost_usd`,
`timeout_seconds`. Output: boolean `passed`, `reasons`, `cost_usd`.

```bash
python3 scripts/ct-evals.py --runner 'python my_runner.py' \
  --grader 'python my_grader.py' --budget-usd 2 --max-call-usd 0.05 \
  --out evals/results/run.json
```

Each runner/grader pair reserves two capped calls before dispatch. Adapter errors,
unknown cost or over-cap reports stop further calls. Provider-side cost limits
must be enforced by the adapters; this CLI cannot stop a provider billing after
an adapter is terminated. No provider or paid model is selected automatically.

The optional weekly/manual GitHub workflow runs only when repository variables
`CT_EVAL_RUNNER`, `CT_EVAL_GRADER`, `CT_EVAL_BUDGET_USD` and
`CT_EVAL_MAX_CALL_USD` are configured. The executable adapters must be present on
the runner. `CT_EVAL_API_KEY` is passed from Actions secrets if required. Results
are retained for seven days. Without adapters the workflow is skipped, not
reported as a behavioral pass. PR CI always runs deterministic regression and
lifecycle tests without model access.

## Cost capture for a recorded run

Run costs in the experiment scorecard were typed in by hand. To measure them from
the collected session logs instead:

```bash
scripts/collect-run.sh                       # copies the session log, and subagent logs, into raw/
python3 experiment/run-cost.py .clickthrough/runs/<run>/raw --run-json .clickthrough/runs/<run>/run.json
```

`collect-run.sh` finds Claude Code subagent logs, which sit at
`projects/<folder>/<session>/subagents/<agent>.jsonl`, and copies them with the
session id in the file name. It sets `ended_at` in `run.json` only when it
copied a log.

`experiment/run-cost.py` reads a session file (with its `subagents/` folder) or a
folder of logs and prints JSON. It is not installed into projects. A token
count is only meaningful with its definition, so the output states it:

- `input`, `output`, `cache_creation` and `cache_read` are the `usage` fields
  `input_tokens`, `output_tokens`, `cache_creation_input_tokens` and
  `cache_read_input_tokens` of each assistant message, counted once per
  `message.id` (streaming writes several lines per message).
- `total` is `input + output + cache_creation + cache_read`: a plain count, not
  weighted by price. Cache reads cost far less per token and are usually most
  of the total, so compare the kinds, not only the total.
- A kind that no log reports is `null`, and so is the `total`; nothing is estimated.
- `wall_minutes` runs from the first to the last timestamp. `active_minutes`
  leaves out gaps longer than `--gap-minutes` (default 5).
- `by_phase` starts a phase at each `Skill` tool call, or at a `Read` of
  `skills/<name>/SKILL.md`, named after the skill. Time before the first one is under
  `(before first skill)`; when the first message is itself a `Skill` call,
  that phase has no messages and zero tokens. `by_tool` gives the tokens of
  the turns that issued each tool (a turn using two tools counts in both), the
  call count, and the size of the results returned.
- Lines that cannot be parsed are counted in `skipped_lines`. No log lines at
  all exits 2.

`--run-json` writes `tokens` (the total), `minutes` (wall) and a
`tokens_breakdown` into `run.json`, leaving its other keys unchanged. It
refuses, and changes nothing, when the total is unknown. Logs can contain
secrets the agent read: keep them out of git.
