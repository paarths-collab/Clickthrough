# Benchmark results

> **Preliminary.** The only cohort so far is a small pilot. Its skills runs did not
> follow the complete Clickthrough verification procedure: they built no flow
> list, wrote no per-flow tests, kept no receipts and never ran the
> `ct-check.py` gate. So it measures loading the pack, not using it, and is no
> evidence for or against the pack's main claim. See "The procedure was not
> followed" below.

No measured gain yet. This page reports every comparable cohort in
`experiment/scorecard.csv`. So far there is one: a small pilot on the hard demo
app. In it, the agent found almost every planted problem with or without the
pack, and the pack cost more.

## Pilot cohort 20261209T144905Z: first audit of sample-app-hard

### What was measured

- **Subject.** `sample-app-hard` (Helpline), first audit, no change sets. The
  answer key lists 25 planted problems. Every workspace had product commit
  `3e9e8ff`. The skills workspaces also had the pack installed with
  `install.sh`, at pack revision `63896bd`.
- **Conditions.** Two runs of baseline (no pack) and two of skills (pack
  installed). They ran in the order baseline, skills, baseline, skills. The
  prompt was the one `make-workspace.py` gives each condition; the skills
  prompt ends in ` auto`.
- **Harness.** Headless Claude Code 2.1.337 (`claude -p`), model
  `claude-sonnet-5-5`. Each run was a fresh session started by
  `experiment/run-cohort.py`. The runner was the pilot's own version of what
  is now `experiment/claude-runner-example.py`:
  - OS sandbox, no permission prompts;
  - the whole scratch folder (workspaces, records, results) denied to the
    sandbox, with only the run's own workspace and a tool venv reopened. Its
    Read-tool rules left out the folder that held the workspace, as the
    example did before it was fixed. The session logs show no Read, Glob or
    Grep call outside each run's own workspace;
  - `CT_BUDGET=medium`;
  - cap of 7.5 USD per run, 30 USD for the cohort, 75-minute timeout.

  No run hit its cap or its timeout.
- **Scoring.** Each run's final answer was scored with `experiment/score-run.py`
  by one scorer, who opened the answer key only after all four runs had ended.
  The longer report the skills runs also wrote was not scored.
- **Cost.** USD is what the CLI reported at list price. The account was not
  billed per use.

### Per run

| Run | Condition | Found (of 25) | False alarms | Extra real | Tokens | Wall minutes | Cost (USD, as reported) |
|---|---|---|---|---|---|---|---|
| 01 | baseline | 25 | 0 | 5 | 546,474 | 2.29 | 0.389 |
| 02 | skills | 25 | 0 | 1 | 1,862,324 | 2.87 | 0.564 |
| 03 | baseline | 24 | 0 | 5 | 491,092 | 1.45 | 0.309 |
| 04 | skills | 24 | 0 | 1 | 1,580,573 | 3.04 | 0.523 |

### Per condition (mean of two runs)

| Condition | Found (of 25) | False alarms | Tokens | Output tokens | Wall minutes | Cost (USD, as reported) |
|---|---|---|---|---|---|---|
| baseline | 24.5 | 0 | 518,783 | 12,151 | 1.87 | 0.349 |
| skills | 24.5 | 0 | 1,721,449 | 16,001 | 2.96 | 0.544 |

How the columns were counted:

- **Tokens** come from the session log, with `run-cost.py`'s definition:
  input, output, cache creation and cache read, added up without weighting
  by price. They match the `usage` that the CLI reported.
  - Almost all tokens are cache reads, which is why runs that read about
    1.5 to 1.9 million tokens took only 2 to 3 minutes.
  - The skills runs took more turns: 23 and 20 assistant messages, against
    9 and 8 for baseline. Every turn reads the whole conversation again
    from the cache, so most of the extra tokens come from the extra turns.
    The pack's own text was a small part of the conversation: the skill's
    instructions (about 13 KB) and the start of `.clickthrough/guide.md` in
    one command's output.
- **Wall minutes** is the time of the runner call, as the protocol defines it.
  The session logs span a little less (2.12, 2.67, 1.29 and 2.85 minutes),
  because they leave out starting and stopping the session.
- **Missed.** Both runs that missed something missed the same problem: an
  internal note added on the web is emailed to the customer. Each of those
  runs reported only the MCP variant of it.
- **Verdicts.** Every run said the product was not ready, and none claimed
  it was.
- **Extra real** counts only problems that the answer key or the earlier
  recorded baseline run confirms as real. Other extra claims were not
  checked by hand, and they are counted neither way.

`python3 scripts/ct-benchmark.py experiment/scorecard.csv` reports this cohort
as comparison-ready, with a recall difference of 0.0.

### What it shows

- **Same recall.** On this app, with this model, both conditions found almost
  everything: 24 or 25 of 25. The first audit of `sample-app-hard` is at
  ceiling without the pack, so it cannot show a recall gain.
- **Higher cost with the pack.** The skills condition used about 3.3 times
  the tokens, about 1.6 times the wall minutes and about 1.6 times the
  reported cost. It found nothing more for that.
- **The procedure was not followed.** Both headless skills runs loaded
  `ct-run` by themselves and started a run folder. Neither built a flow list,
  wrote per-flow tests, kept receipts or ran the `ct-check.py` gate, and each
  said so in its answer. So this cohort did not exercise the pack's main
  claim: flows, evidence and a gate.
- **Direction only.** Two runs per condition show a direction, not a
  difference, in either direction.

### What it does not show

- **Interactive use.** Headless activation differs from an interactive
  session. Nobody answers prompts, and whether the procedure is followed may
  differ. See `experiment/protocol.md`, "A headless session is not an
  interactive one".
- **Other models, harnesses and apps.** The earlier hand-recorded rows in the
  scorecard used a different model and are not comparable with this cohort.
- **Browser testing.** There was no browser driver in the sandbox, so neither
  condition used a browser.
- **Repeat audits.** These are where the pack's stored flows and tests should
  matter, and no repeat-audit cohort has been run.

### What would have to be run to learn more

- **The repeat-audit cohort.** Apply the held-out change sets to the first
  audit's workspaces and compare at the same budget. The steps are in
  `experiment/protocol.md`, "Repeat audits after a change".
- **A harder subject.** Use one where the first audit is not at ceiling
  without the pack, so that a recall difference could show.
- **Interactive sessions.** Or any setup in which the skills runs follow the
  procedure: build the flows, run them and pass the gate. Until one does, a
  cohort measures loading the pack, not using it.
- **More runs per condition.** Then a difference can be told from noise.

## Reproducing

The four rows are in `experiment/scorecard.csv`, with run ids
`20261209T144905Z-01-baseline` to `20261209T144905Z-04-skills`. The steps are in
`experiment/protocol.md`, "Running a cohort headless". Session logs, reports
and score sheets are not committed, because logs can contain whatever the
agent read.
