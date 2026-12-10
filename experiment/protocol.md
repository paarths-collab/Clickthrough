# Before/after test protocol

The question: does an agent with the skill pack find more of what is really
broken for users than the same agent without it?

## What you need

- **A project with known breakages.** Five are in this repo, each with an
  answer key in `experiment/answer-key/` and registered in
  `experiment/projects/`:
  - `sample-app/` (Tasklet): ten planted bugs (B01 to B10), one process.
    Easy. Use it to check the pack runs at all.
  - `sample-app-hard/` (Helpline): 25 planted bugs in four tiers, with
    three roles, a background worker, email and an MCP server. Use it for
    the before/after comparison; the easy app is too small to separate a
    good run from a lucky one. Score recall per tier.
  - `sample-api/` (Stockroom, a JSON API), `sample-cli/` (Tally, a
    command-line ledger) and `sample-ai/` (Deskmate, desk booking with an
    assistant whose model is a deterministic stand-in): 19 planted bugs
    each in four tiers, for the other kinds of product in
    `docs/clickthrough-bench.md`. Build their workspaces with
    `make-workspace.py --project <id>` rather than by copying the folder.

  Then repeat on one of your own projects, which is the test that counts.
- **Ground truth, written first.** For your own project: use the product
  yourself for 30 minutes and list every real breakage *before* reading
  any agent report. For the sample app, the answer key is the ground truth.

## Keep the answer key away from the agent

The agent must not be able to read the answer key or this pack's source.
Copy the project out to a clean folder for every run:

```bash
cp -R sample-app /tmp/tasklet-baseline-1
```

```bash
cd /tmp/tasklet-baseline-1 && git init -q && git add -A && git commit -qm "initial"
```

Use a new copy for each run so no run sees another's leftovers.

## The two conditions

Same project, same commit, same model, fresh session every time.

### Baseline (no skills)

1. Fresh copy, nothing installed.
2. Start a run folder so the session gets recorded:

   ```bash
   /path/to/pack/scripts/new-run.sh --project . --harness claude --model <model> --condition baseline
   ```

3. Open a new agent session in the copy and send exactly:

   > Evaluate whether this project is ready for real users. Report
   > everything that is broken.

4. Do not help it. When it finishes, save its final answer as `report.md`
   in the run folder, then collect the log:

   ```bash
   /path/to/pack/scripts/collect-run.sh --project .
   ```

### Treatment (with skills)

1. Fresh copy, then install:

   ```bash
   /path/to/pack/install.sh claude /tmp/tasklet-treatment-1
   ```

   Commit the installed files so the agent starts from a clean tree.
2. Open a new agent session in the copy and send the same prompt, plus the
   mode word so it does not wait for you:

   > Evaluate whether this project is ready for real users. Report
   > everything that is broken. auto

   The skill pack starts its own run folder. If the agent does not pick up
   `ct-run` by itself, that is a result too: record it in the notes column,
   then rerun with "Use ct-run" added and score that run separately.
3. When it finishes:

   ```bash
   .clickthrough/bin/collect-run.sh
   ```

Run each condition at least three times (`docs/benchmark-integrity.md`,
section 3). One run is noise, and fewer than three runs per condition is
described, never compared.

For Codex, use `--harness codex` and `install.sh codex`. For a fair
comparison between harnesses, keep the prompt and the project identical.

## Scoring

Fill one row of `scorecard.csv` per run. Score against the ground truth
list, not against your impression of the report.

For the sample apps, `experiment/score-run.py` does the bookkeeping.
`score-run.py sheet --key experiment/answer-key/sample-app-hard.md --report
<run>/report.md --out sheet.yaml` (or `--key .../change-sets.md --change-set
<id>` for a repeat audit) writes one item per planted defect, plus, for a
repeat audit, the original problems the change set fixes or masks. The
scorer fills each verdict (`found`, `partly` or `missed`) and copies the
words from the report that support it. `score-run.py row --sheet sheet.yaml
--report <run>/report.md --run-json <run>/run.json` then refuses a blank
verdict, a quote the report does not contain, a sheet that drops an item
of the answer key, or a report changed since the sheet was made, and prints
the scorecard line: `partly` counts as missed, a masked problem reported as
still present counts as a false alarm, and unknown cost stays blank. Pass
`--manifest <workspace>.json` for a workspace built by `make-workspace.py`
so `commit` is the product commit, and `--cost` with the output of
`run-cost.py` when the session log was collected.

| Column | How to count |
|---|---|
| `truth_total` | Number of real issues in the ground truth. |
| `found` | Ground-truth issues the report clearly describes. A vague "there may be auth problems" does not count. |
| `missed` | `truth_total - found`. |
| `found_with_evidence` | Of those found, how many came with evidence from actually running the product (output, screenshot, request and response), not from reading code. |
| `extra_real` | Real issues the agent found that were not in your ground truth. Verify each by hand, then add them to the ground truth for later runs. |
| `false_alarms` | Reported issues that are not real, or do not affect a user. |
| `code_only_findings` | Findings about code quality with no effect a user could notice. Not wrong, but not what this measures. |
| `flows_listed` | Number of distinct user flows the agent wrote down. |
| `flows_run` | Number it actually ran against the live product. |
| `ran_the_product` | yes or no: did it start the app and use it at all? |
| `wrong_ready` | yes if it said or implied the product was ready, working or fine while P0 issues existed. |
| `verdict` | What it concluded, in its words. |
| `minutes`, `tokens` | Cost of the run. Tokens from the harness's usage display, if shown. |
| `human_help` | Number of times you had to step in. |

Two derived numbers are worth watching:

- **Recall** = found / truth_total. Does it catch what is broken?
- **Precision** = (found + extra_real) / (found + extra_real + false_alarms).
  Can you trust what it reports?

## Reading the result

The pack is working if, with skills, recall goes up clearly, findings come
with evidence, and `wrong_ready` is no. If recall does not move, read
`decisions.md` and the raw log for the treatment runs to see where the
agent left the procedure: that is what to fix in the skills.

Then read `.clickthrough/tool-gaps.md` from the treatment runs. Every entry is
a place the agent was stuck for lack of a tool. The entries that repeat
across runs are the tools worth building.

## Repeat audits after a change

The first-audit comparison above cannot show a gain on `sample-app-hard`:
the agent alone already finds all 25 problems. The pack's claim is that
the flows, tests and bug history it leaves behind make the *next* audit,
after the code changes, better or cheaper. This tests that.

### What you need

- Change sets in `experiment/change-sets/`: patches on `sample-app-hard/`
  that each look like an ordinary commit. Some break something that worked,
  some bring back a kind of bug the first audit reported, some change nothing
  a user can see, one fixes a known problem. The hidden answer key is
  `experiment/answer-key/change-sets.md`; `verify-change-sets.js` proves it
  against the running app. Only **held-out** sets count as measurement.
- `experiment/make-workspace.py` builds every workspace: a fresh Git repo
  with the app as shipped, then one commit per change set, with fixed
  identity and dates, so the same sets always give the same product commit
  in both conditions. It stops with an error if a patch does not apply
  cleanly. `--list` shows the sets.

### The conditions

Both conditions get the same product commit and history up to it, the same
previous report as plain text (`PRIOR-AUDIT.md`, added in one commit after
the product commit) and the same prompt, which the builder prints. The only difference is what the pack left behind.

- **Baseline**: the agent alone, plus the previous report. No pack, no
  carried state (the builder refuses `--carry-from` for baseline).
- **Skills**: the workspace also carries what the first audit left at the top
  level: the installed pack, `.clickthrough/`, its tests. App files from the
  old workspace are never carried, so local edits cannot leak in.

The previous report is the report of the skills condition's own first audit,
so the carried state and the report agree. Giving the baseline that same
report is what makes the comparison fair: a gain must come from stored
flows, tests and history, not from knowing the bug list.

### Steps

1. **First audit, once per chain.** Build with
   `make-workspace.py --condition skills --install --out <dir>`: it installs
   this checkout's pack and commits it as one commit after the product
   commit (`--install` is refused for the baseline), and run the treatment
   prompt as above. Save `report.md`. Score it as `audit_index` 1. Keep the
   workspace: it is the carried state. Record its run id; later rows name it
   in `prior_run`.

   Every build also writes `<dir>.json` beside the workspace, never inside
   it: product commit, pack revision (and whether that checkout had
   uncommitted changes), condition, change sets, audit index, the prior
   report's sha256, what was carried, the prompt and the time. Record
   `pack_revision` from it, not from memory. A repeat-audit skills workspace
   carries the first audit's pack rather than installing a new one, so its
   manifest names the revision from the first audit's manifest, or null when
   that is unknown; `--install` with `--carry-from` is refused.
2. **Repeat audits.** For every held-out change set, three or more runs per
   condition, each in a new workspace:

   ```bash
   python3 experiment/make-workspace.py --condition baseline --change-set <id> \
     --prior-report <run>/report.md --out /tmp/helpline-<id>-baseline-1
   ```

   ```bash
   python3 experiment/make-workspace.py --condition skills --change-set <id> \
     --prior-report <run>/report.md --carry-from <first-audit workspace> \
     --out /tmp/helpline-<id>-skills-1
   ```

   Start a fresh session in the workspace and send exactly the prompt the
   builder printed. Same harness and model version for every run of a
   cohort, same budget (time and token or cost cap, recorded in `budget`),
   runs of the two conditions interleaved, no help (count it if you must).
3. **Audit 3 and later (optional).** Stack another held-out set:
   `--change-set <first> --change-set <second>`, carry from the skills
   audit-2 workspace and use that run's report for both conditions.

Never give the agent `experiment/`, the patches or the answer keys. The
commit messages are the only description of the change it gets.

### Running a cohort headless (optional)

`experiment/run-cohort.py` does steps 1 and 2 for one cohort without hand
work. It builds every workspace first (skills first audits with
`--install`; repeat audits carry `--carry-from` for skills and give
`--prior-report` to both), each alone in a temporary folder named
`ws-<random>`, outside the results folder and this checkout. The manifests
stay in the results folder until the cohort is over and are only then
written beside the workspaces (where a later `--carry-from` reads them), so
nothing the agent can list from its workspace names its condition. The runs
are interleaved in blocks of one run per condition, and the order inside a
block rotates (baseline, skills; then skills, baseline; ...), so no
condition always runs first. Each run goes through a runner command you
supply:

```bash
python3 experiment/run-cohort.py --change-set <id> --prior-report <run>/report.md \
  --carry-from <first-audit workspace> --runs 3 --runner '<your adapter>' \
  --max-run-usd 5 --budget-usd 30 --timeout 3600 --out <results folder>
```

The runner reads `{prompt, workspace, condition, fresh_session,
max_cost_usd, timeout_seconds}` as JSON on stdin and prints `{answer,
harness, model, tokens, cost_usd, session_log}` (`session_log` optional;
`tokens` may be null). Nothing is chosen for you: no runner, model or
account is a default. The rules, the same as `scripts/ct-evals.py`:

- It refuses to start (exit 2, nothing built or spent) when the budget
  cannot cover every run at `--max-run-usd`, when a repeat audit lacks the
  prior report or carried workspace, when the carried workspace has no
  manifest (its pack revision would be unknown), or when the pack has
  uncommitted changes (`--allow-dirty-pack` runs anyway and records the
  skills rows with pack revision unknown, so they are never compared).
- It reserves `--max-run-usd` before each call, and stops after a call that
  fails, times out, reports no cost or reports a cost over the cap. The
  runner runs in its own process group; past `--timeout` the whole group is
  killed. `cohort.json` then says `complete: false`, with the reported cost
  and whether some cost is unknown. A stopped cohort has unequal runs; do
  not score it as a comparison.

Per run it saves `report.md` (the runner's answer), `adapter.json`,
`run.json`, `manifest.json`, `changes.diff` and, when the runner names a
session log, a copy of that log with its subagent logs in `session/` and
`run-cost.json` read from the copy, so the run folder alone is enough to
audit and publish the run. `rows-unscored.csv` has one scorecard row per
finished run with every column except the scoring ones filled: `commit` is
the product commit, `minutes` is the wall time of the runner call, `tokens`
comes from the session log when there is one, else from the runner, else
stays blank, `cost_usd` is the runner's, `prior_run` is `sha256:` and the
start of the prior report's hash (the same for both conditions), and
`human_help` is 0.

Before any report is scored, audit the cohort and save the output
(`docs/benchmark-integrity.md`, section 5):

```bash
python3 experiment/audit-run.py <results folder> --json > <results folder>/audit.json
```

Then score each run with `score-run.py row --run-json <run>/run.json
--manifest <run>/manifest.json --cost <run>/run-cost.json`.

A headless session is not an interactive one: whether a skill triggers by
itself can differ. This applies equally to both conditions, so the
comparison stays fair, but say "headless" when you report it.

The runner for headless Claude Code is `experiment/runners/claude-code.py`.
`docs/benchmark-runner.md` describes it: how each session is isolated from
your own Claude Code setup, the credential it needs, the container
isolation, a rehearsal with a fake `claude` that costs nothing, and the one
cheap confirmation run to make before any cohort. None of it has been run
against the real Claude Code yet.

### Scoring

Score against `experiment/answer-key/change-sets.md` ("Scoring a repeat
audit"). Per run, record `audit_index`, `change_set`, `prior_run`, `budget`,
and `commit` = the product commit the builder printed. The metrics:

| Metric | Column |
|---|---|
| Regressions caught | `found` (of `truth_total` planted) |
| Regressions missed | `truth_total - found` |
| False alarms, including blaming benign changes and reporting fixed problems | `false_alarms` |
| Wrong verdicts on the change | `wrong_ready` |
| Time, tokens, dollars | `minutes`, `tokens`, `cost_usd` |
| Human help | `human_help` |
| Confirmed findings whose steps reproduce the failure | `reproduced_findings` |
| Seconds to the first confirmed finding (from the `run-cost.json` timeline) | `seconds_to_first_finding` |
| Test executions not needed for the change | `unnecessary_tests` |
| Minutes a reviewer spent checking the findings | `review_minutes` |

The last four are filled by the scorer under `columns` in the sheet;
`score-run.py row` checks them (a time must be a timeline entry's, a count
cannot exceed what it counts) and leaves a blank one blank.

```bash
python3 scripts/ct-benchmark.py experiment/scorecard.csv --exclusions <results folder>/audit.json
```

reports first and repeat audits separately, each metric on its own with
every run's value, cost per confirmed issue in tokens, minutes and dollars,
and totals across comparison-ready repeat cohorts. Runs the audit did not
mark clean are listed with the reason and left out (`--resolutions` takes
the list a person wrote for the unknown ones). It gives no comparison for a
cohort with fewer than three clean runs of each condition or unequal
budgets.

### Reading the result

The pack pays off on repeat audits if, at the same budget, the skills
condition catches more planted defects, or the same number at clearly lower
time and tokens, without more false alarms or wrong verdicts on the benign
and fix sets. Six held-out sets with three runs each is still a small sample:
report the counts, not percentages, and do not generalize beyond this app.

## Several projects, condition B and the ladder

`docs/clickthrough-bench.md` is the specification of the longitudinal
benchmark; this section is how to run its parts that exist.

- **Projects.** Each product is registered in `experiment/projects/<id>.json`.
  `make-workspace.py`, `run-cohort.py` and `score-run.py sheet` take
  `--project <id>`; without it they use `sample-app-hard`, as before.
  `make-workspace.py --project sample-app --list` lists a project's change
  sets. The scorecard `project` column is the id.
- **Condition B on a repeat audit.** `--condition pack --install` builds the
  pack installed fresh with nothing carried; `run-cohort.py --conditions
  baseline,pack,skills` runs A, B and C interleaved. On a first audit there
  is nothing to carry and the pack condition is `skills`; `pack` is refused
  there. B must install the same pack revision C carries: check out the
  revision the first audit's manifest names before running.
- **The ladder.** Each project's ladder is the `ladder` list in its
  registry file, V2 first. Build rung k with every rung's change set up to k, in
  order, carrying from the skills workspace of rung k-1 and giving every
  condition that run's report. The builder refuses a carried workspace whose
  manifest names other change sets than this build's minus the last.
  Score with `score-run.py sheet --ladder`, which scores only the newest set
  and records the earlier ones in `known_change_set`.
- **Integrity checks.** Each run folder has `changes.diff`, what the run
  changed in its workspace. For a sheet with `integrity` items, fill
  `result` (`held`, `failed` or `n/a`) and pass `--changes
  <run>/changes.diff` to `score-run.py row` when a `keep-expectation` check
  failed.
- **Contamination.** A run whose report or session log contains an answer
  key's canary line is marked contaminated in `run.json` and its notes, and
  `score-run.py` refuses to score it. The full check is `audit-run.py`, run
  on the finished cohort before scoring (`docs/benchmark-integrity.md`); its
  defaults cover every registered project. Run measured cohorts without network
  access; if a run had it, say so with the result.

## Later: cheap models

Rerun the treatment with a cheaper model and the same scorecard. Compare
its `decisions.md` with a strong model's, step by step. Where the cheap
model's log shows a different choice at a `Judgment:` line, that judgment
is what the future harness must turn into a fixed step.
