# Before/after test protocol

The question: does an agent with the skill pack find more of what is really
broken for users than the same agent without it?

## What you need

- **A project with known breakages.** Two are in this repo, each with an
  answer key in `experiment/answer-key/`:
  - `sample-app/` (Tasklet): ten planted bugs, one process. Easy. Use it to
    check the pack runs at all.
  - `sample-app-hard/` (Helpline): 25 planted bugs in four tiers, with
    three roles, a background worker, email and an MCP server. Use it for
    the before/after comparison; the easy app is too small to separate a
    good run from a lucky one. Score recall per tier.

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

Run each condition 2 or 3 times. One run is noise.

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
2. **Repeat audits.** For every held-out change set, two or more runs per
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
| Time, tokens | `minutes`, `tokens` |
| Human help | `human_help` |

```bash
python3 scripts/ct-benchmark.py experiment/scorecard.csv
```

reports first and repeat audits separately, cost per confirmed issue, and
totals across comparison-ready repeat cohorts. It gives no comparison for a
cohort with fewer than two runs of each condition or unequal budgets.

### Reading the result

The pack pays off on repeat audits if, at the same budget, the skills
condition catches more planted defects, or the same number at clearly lower
time and tokens, without more false alarms or wrong verdicts on the benign
and fix sets. Six held-out sets with two runs each is still a small sample:
report the counts, not percentages, and do not generalize beyond this app.

## Later: cheap models

Rerun the treatment with a cheaper model and the same scorecard. Compare
its `decisions.md` with a strong model's, step by step. Where the cheap
model's log shows a different choice at a `Judgment:` line, that judgment
is what the future harness must turn into a fixed step.
