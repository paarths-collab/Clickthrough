# Measuring Clickthrough

The saved scorecard contains exploratory runs, not evidence of a recall gain.
The hard demo's baseline and treatment both found 25/25 planted issues. They used
different commit IDs, and the notes record prompt/triggering limitations.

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
comparable. It reports medians, cost per confirmed issue (tokens and minutes
per found or extra real issue) and, for repeat audits, totals of regressions
caught and missed, false alarms and wrong verdicts. First audits (`audit_index`
1 or blank) and repeat audits are listed separately and never pooled.

It labels a cohort as not comparison-ready, and says why, when it has fewer than
two runs per condition, unequal or (for repeat audits) unrecorded budgets,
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
`condition` not baseline or skills. Blank numbers stay unknown, not zero.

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
