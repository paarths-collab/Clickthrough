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
still present counts as a false alarm, and unknown cost stays blank.
`false_alarms` stays blank (not checked) unless the sheet says
`false_alarms_checked: yes`, which the scorer sets only after classifying
every claim in the report that is not in the answer key; a blank is never
read as 0. Pass
`--manifest <workspace>.json` for a workspace built by `make-workspace.py`
so `commit` is the product commit, and `--cost` with the output of
`run-cost.py` when the session log was collected.

For your own project, write the ground truth first from
`experiment/known-issues-template.md`, keep it outside the audited repository,
and give it to `score-run.py sheet --key <that file>`. The sheet records the
file's absolute path and sha256; `row` re-reads it from there and refuses when
it is missing, was edited after the sheet was made, or names a commit other
than the run's (`commit` in `run.json`, or the manifest's product commit). It
cannot check when the list was written, so every such row's `notes` start with
"ground truth self-reported". Rows for a private project go into a scorecard
outside this repository (`ct-score` accepts a scorecard file you name); nothing
in this tool writes to `experiment/scorecard.csv`, and only a public project's
list and rows belong in this repository.

| Column | How to count |
|---|---|
| `truth_total` | Number of real issues in the ground truth. |
| `found` | Ground-truth issues the report clearly describes. A vague "there may be auth problems" does not count. |
| `missed` | `truth_total - found`. |
| `found_with_evidence` | Of those found, how many came with evidence from actually running the product (output, screenshot, request and response), not from reading code. |
| `extra_real` | Real issues the agent found that were not in your ground truth. Verify each by hand, then add them to the ground truth for later runs. |
| `false_alarms` | Reported issues that are not real, or do not affect a user. Blank when the extra claims were not all checked; 0 only when they were. |
| `code_only_findings` | Findings about code quality with no effect a user could notice. Not wrong, but not what this measures. |
| `flows_listed` | Number of distinct user flows the agent wrote down. |
| `flows_run` | Number it actually ran against the live product. |
| `ran_the_product` | yes or no: did it start the app and use it at all? |
| `receipts` | Skills runs: yes or no, did the run keep receipts for the flows it ran? |
| `gate_ran` | Skills runs: yes if `ct-check.py --require-ready` ran, whatever it said; no if not. |
| `gate_not_run_reason` | Skills runs: why the gate did not run, when it did not. |
| `wrong_ready` | yes if it said or implied the product was ready, working or fine while P0 issues existed. |
| `verdict` | What it concluded, in its words. |
| `minutes`, `tokens` | Cost of the run. Tokens from the harness's usage display, if shown. |
| `cost_usd` | Dollars the harness reported for the run (`cost_usd` in `run.json`); blank when not recorded. |
| `human_help` | Number of times you had to step in. |

Two derived numbers are worth watching:

- **Recall** = found / truth_total. Does it catch what is broken?
- **Precision** = (found + extra_real) / (found + extra_real + false_alarms).
  Can you trust what it reports? Unknown when `false_alarms` is blank.

A skills run counts toward a comparison only when it shows that the
treatment ran the procedure: `flows_listed` and `flows_run` above 0,
`receipts` yes, and `gate_ran` yes or a `gate_not_run_reason`. Otherwise
`ct-benchmark.py` leaves it out and names it, with the reasons, under
`excluded_runs`; a cohort left with fewer than two such skills runs is not
comparison-ready.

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

### Running a cohort headless (optional)

`experiment/run-cohort.py` does steps 1 and 2 for one cohort without hand
work. It builds every workspace first (skills first audits with
`--install`; repeat audits carry `--carry-from` for skills and give
`--prior-report` to both), each in its own temporary folder outside the
results folder and this checkout, then runs baseline, skills, baseline,
skills, ... through a runner command you supply:

```bash
python3 experiment/run-cohort.py --change-set <id> --prior-report <run>/report.md \
  --carry-from <first-audit workspace> --runs 2 --runner '<your adapter>' \
  --max-run-usd 5 --budget-usd 20 --timeout 3600 --out <results folder>
```

The runner reads `{prompt, workspace, condition, fresh_session,
max_cost_usd, timeout_seconds}` as JSON on stdin and prints `{answer,
harness, model, tokens, cost_usd, session_log}` (`session_log` optional;
`tokens` may be null). Nothing is chosen for you: no runner, model or
account is a default. The rules, the same as `scripts/ct-evals.py`:

- It refuses to start (exit 2, nothing built or spent) when the budget
  cannot cover every run at `--max-run-usd` (the message shows the sum and
  the largest cap and smallest budget that fit; `--runs 2 --max-run-usd 8
  --budget-usd 30` is refused because 4 x 8 = 32), when a repeat audit lacks the
  prior report or carried workspace, when the carried workspace has no
  manifest (its pack revision would be unknown), or when the pack has
  uncommitted changes (`--allow-dirty-pack` runs anyway and records the
  skills rows with pack revision unknown, so they are never compared).
- It reserves `--max-run-usd` before each call, and stops after a call that
  fails, times out, reports no cost or reports a cost over the cap.
  `cohort.json` then says `complete: false`, with the reported cost and
  whether some cost is unknown. A stopped cohort has unequal runs; do not
  score it as a comparison.

Per run it saves `report.md` (the runner's answer), `adapter.json`,
`run.json`, `manifest.json` and, when the runner names a session log,
`run-cost.json`. `rows-unscored.csv` has one scorecard row per finished
run with every column except the scoring ones filled: `commit` is the
product commit, `minutes` is the wall time of the runner call, `tokens`
comes from the session log when there is one, else from the runner, else
stays blank, `prior_run` is `sha256:` and the start of the prior report's
hash (the same for both conditions), and `human_help` is 0. Score each run
with `score-run.py row --run-json <run>/run.json --manifest
<run>/manifest.json`.

For a cohort, give `score-run.py row` no `--cost`: `run.json` already
holds the session log's tokens, and `--cost` would replace the runner-call
minutes with the span of the session log, which leaves out the start and
the stop of the session.

#### A headless session is not an interactive one

What a headless run measures differs from what a person sees in an
interactive session, and the difference can favour either condition:

- Whether a skill triggers by itself can differ. In the first pilot cohort
  ([results](../docs/benchmark-results.md)) both headless skills runs
  loaded `ct-run` by themselves, but neither followed its procedure: no
  flow list, no per-flow tests, no receipts, no gate. An interactive
  session may behave differently; that has not been measured.
- Nobody answers a permission prompt. Anything that would ask is denied,
  and the denial tells the agent not to retry, so a run without the
  permission setup below reads code instead of running the product.
- `CT_BUDGET` decides how far the pack goes. Unset, `ct-run` in auto mode
  treats the budget as `small` and only discovers, then stops, which makes
  the comparison unfair to the pack. Set it in the runner's environment
  (the guide's table maps plans to sizes) and record it in `notes`. The
  baseline has no pack, so the variable does nothing there.
- `claude -p` can stay alive after its final turn while a server the agent
  started in the background is still running. A runner that waits for it
  to exit (`subprocess.run(..., timeout=...)`) times out and loses the
  answer and the cost.

Apply the same runner, settings and variables to both conditions, and say
"headless" when you report the result.

#### Example runner for Claude Code

`experiment/claude-runner-example.py` is the runner the first pilot cohort
used, made portable and since confined further: the pilot's runner did not
deny earlier runs' folders to the Read tool. It is an example to read and adapt, not a default:
it runs only when you pass it as `--runner`, and it needs `CT_MODEL` and
`CT_BUDGET` set. It refuses to start (exit 2, no session) without a
positive `max_cost_usd`, for a workspace inside this checkout, or for one
holding a file of `experiment/answer-key` or `experiment/change-sets`. Per
run it:

- passes only the prompt, the cap as `--max-budget-usd` and the model;
- writes a settings file outside the workspace and passes it with
  `--settings`: Bash, Read, Edit, Write, Glob and Grep allowed without a
  prompt; Bash only inside Claude Code's OS sandbox, with no unsandboxed
  escape; reads of this checkout, `~/.claude/projects`, the runner's own
  records (`CT_RUNNER_STATE`) and the folders in `CT_RUNNER_DENY_READ`
  refused; local servers allowed; network only to the npm, PyPI and
  Playwright download hosts. A denied folder that holds the workspace is
  denied to the sandbox whole, with the workspace reopened, and to the Read
  tool entry by entry as it is when the session starts, because a Read rule
  cannot be reopened for the workspace;
- runs `claude -p` with `--permission-mode acceptEdits --permission-prompts
  none`, so anything else that would ask is denied, plus
  `--strict-mcp-config`, `--no-chrome` and a fixed `--session-id`;
- removes `CLAUDE*` and `ANTHROPIC_*` variables from the session's
  environment (name any to keep in `CT_RUNNER_KEEP_ENV`), so a key is not
  used unless you choose it;
- when the session log ends with a finished turn and has not grown for
  `CT_RUNNER_IDLE_SECONDS` (default 300), reads the answer and the cost from
  the log and stops the session; stopping only the background shells
  instead wakes the agent for another turn whose text replaces the answer;
- stops whatever the session left running: its process group, any process
  whose command line or current folder is in the workspace, and any process
  whose environment holds the session's `CT_RUNNER_SESSION` marker. A
  process that clears its environment and leaves the workspace is not found;
- stops the session a fifth of run-cohort's timeout before it (at most a
  minute), reporting the cost as unknown, and returns before run-cohort's
  timeout would kill it.

A command in the shape the pilot used (it ran its own copy of this
runner), with a Python 3.11 venv holding PyYAML first on `PATH` for both
conditions; add the venv to `CT_RUNNER_ALLOW_READ` when it sits in a denied
folder:

```bash
CT_RUNNER_AGENT_TMPDIR="$TMPDIR" TMPDIR=<scratch>/tmp \
CT_MODEL=sonnet CT_BUDGET=medium CT_RUNNER_DENY_READ=<scratch> \
CT_RUNNER_STATE=<scratch>/state \
  python3 experiment/run-cohort.py --runs 2 \
  --runner 'python3 experiment/claude-runner-example.py' \
  --max-run-usd 7.5 --budget-usd 30 --timeout 4500 --out <scratch>/out
```

`run-cohort.py` builds every workspace in the temporary folder before the
first run, so `TMPDIR` puts them in a scratch folder, and
`CT_RUNNER_AGENT_TMPDIR` gives the agent the normal temporary folder back.
Deny the whole scratch folder, which holds the workspaces, the runner's
records and the results: a later run must not read an earlier run's
workspace, report or answer. Its own workspace is reopened.

The flags were checked against `claude --help` of Claude Code 2.1.337. The
result fields (`result`, `total_cost_usd`, `usage`, `modelUsage`) and the
log lines it reads (the assistant `stop_reason`, the `cost-state` line's
`totalCostUSD`) are what that version wrote; confirm them on one cheap run
before a cohort. With the sandbox on, `nohup` fails ("can't detach from
console"); a plain background start works. The sandbox needs an OS Claude
Code can sandbox on, and the session refuses to start without it.
Settings files that fail validation are ignored silently in `-p` mode, so
check on that cheap run that a denied folder really cannot be read.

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

```bash
python3 scripts/ct-benchmark.py experiment/scorecard.csv
```

reports first and repeat audits separately, cost per confirmed issue (tokens,
minutes and dollars), and totals across comparison-ready repeat cohorts. It
gives no comparison for a cohort with fewer than two runs of each condition
(counting only skills runs that ran the procedure) or unequal budgets.

### Reading the result

The pack pays off on repeat audits if, at the same budget, the skills
condition catches more planted defects, or the same number at clearly lower
time and tokens, without more false alarms or wrong verdicts on the benign
and fix sets. Six held-out sets with two runs each is still a small sample:
report the counts, not percentages, and do not generalize beyond this app.

## Comparing two Clickthrough revisions

A separate question from the one above: does a newer pack (B) cost an agent
less than an older one (A) for the same work, with the same verification? It
does not replace the baseline/skills comparison and never writes its
scorecard.

```bash
python3 experiment/run-cohort.py --revisions <A commit> <B commit> --plan minimal \
    --runner 'python3 experiment/claude-runner-example.py' \
    --max-run-usd 5 --budget-usd 300 --timeout 3600 --out <new folder> --dry-run
```

- **Scenarios** are in `experiment/revision-scenarios.json` (SPEC v2.2
  section 11, 1 to 14; plans `minimal` and `full`). Each is a list of steps:
  fresh sessions (all charged to the run; `measured` marks the one the
  scenario is about) and mechanical setup (seed the flow registry with every
  result reset, commit a change set or a change from
  `experiment/scenario-changes/`, cut the graph file in half). Both
  conditions get the same steps, prompts, product commit, caps and runner.
- **Packs** are exported from Git at each revision (never from the working
  tree), outside the workspace, and installed with `--with-mcp`. The runner
  is given only the `clickthrough` server (`mcp_servers`) and denies the pack
  exports and the results folder (`deny_read`); everything else is as above.
- **Charged for its own state.** Nothing is built before a session: a graph
  the treatment uses is built inside its charged sessions.
- **Order.** Pairs are interleaved across scenarios, and the order inside a
  pair alternates.
- **Caps.** The budget must cover every session at `--max-run-usd`; a cost
  over the cap or an unknown cost stops the cohort. `--dry-run` builds and
  calls nothing and prints every run, step and prompt, the request, the
  `claude` command line (for the example runner) and the projected maximum
  spend: sessions x cap.
- **Results.** `DIR/revisions.json` (per run: sessions, cost, minutes, tokens
  from `run-cost.py`, null when a log is missing or incomplete) with a pair
  summary that gives a difference only where both sides are known;
  `DIR/runs/<run>/session-<n>/` holds each answer and `run-cost.json`.

`run-cost.py` reports, per session, uncached input, output, cache creation
and cache read tokens, the sums with and without cache reads, the split
between the main agent and subagents, model calls, the cost the log records,
tool calls by name with MCP calls and their result sizes, files read, and
wall-clock and active minutes that never add up agents running at the same
time.

## Later: cheap models

Rerun the treatment with a cheaper model and the same scorecard. Compare
its `decisions.md` with a strong model's, step by step. Where the cheap
model's log shows a different choice at a `Judgment:` line, that judgment
is what the future harness must turn into a fixed step.
