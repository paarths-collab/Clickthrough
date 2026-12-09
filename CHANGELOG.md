# Changes

## 2.0.0 (unreleased)

Readiness is now an evidence-backed gate. Open critical/high findings, unexecuted
flows, incomplete quality checks, missing case observations, and stale evidence
prevent READY. `--require-ready` provides a CI exit code; `--json` provides a
machine-readable summary.

New local runner commands provide diagnosis, progress, continuation, recheck
planning, command execution with assertions, report comparisons and sanitized
exports. Receipts bind product content, flow expectations, test file, run,
environment, command, observations and evidence hashes. Binary evidence stays
private. Independent verification is still needed to judge assertion quality.

Installation validates markers, backs up managed paths, and restores them on
installer errors. Run creation uses serialized JSON and unique IDs and supports
all documented modes. Discovery adds missed Astro/SvelteKit/Next.js/Python/cron
cases, local runtime-schema merging and explicit scan limitations. The inventory
now lists pages from React Router, TanStack Router, Vue Router, Angular, Remix /
React Router v7 file routes, Expo Router and React Navigation; computed or
run-time route tables are reported as "could not determine" (full list in the
`ct-inventory.py` docstring). Existing audits will see new uncovered pages, which
is intended.

Service doubles support required fields, route overrides, response sequences,
delays, disconnections and recursive credential redaction. CI includes Linux and
macOS lifecycle/regression coverage. Optional behavioral evaluations use separate
runner/grader adapters with declared caps; benchmark summaries reject unmatched
or single-run comparisons.

Human approval is part of the gate. P0 case expectations and the plan's
not-applicable and excluded entries must be approved with `ct-approve.py`; until
then the gate answers CANNOT TELL. Existing audits get CANNOT TELL until approvals
are recorded in `.clickthrough/approvals.yaml`. Protect that file with `ct-guard.py`.

`ct.py record` stores a walk done by hand as an agent-reported receipt. The gate
does not count it as executed unless `--accept-agent-reported` is passed, and the
verdict then says how many passes were agent-reported.

New tools: `ct-env.py` (declared local environments), `ct-repeat.py` (flaky
detection), `ct-affected.py` (change-aware selection), `ct-mutate.py` (planted
faults), `ct-pairs.py` (pairwise cases), `ct-review.py` (sealed review packets),
`ct-dashboard.py` (static HTML), `ct-mcp.py` (read-only MCP server), `ct-hook.py`
(optional stop hook, off by default) and `ct-prune.py` (evidence retention, dry
run by default). Quick checks gain offline, failed, dropped and slow request
steps and an accessibility step using a vendored axe-core 4.10.3. New skills:
`ct-repro`, `ct-env`, `ct-review`.

`ct-env.py` gains `prove` (runs the recipe from stopped, including a `run.dirty`
change that `reset_check` must notice, and records which checks held, tied to a
digest of the recipe and its scripts), `accounts init` and `accounts check`
(generated test values in the git-ignored `env.test`; a per-role sign-in check
that must fail with a wrong password), `snapshot` (save and restore data through
project-declared commands, hash-checked, marked before-run or after-run), `clock`
(move a product-provided test time seam and read it back as
`seam_reports_target`) and `job` (run a declared scheduled job now). None of their
records is read by the gate. `examples/env-recipe/` is a tested recipe using
every `run:` key except `install`.

`ct-mutate.py` does not link `node_modules` or `.venv` into its copies unless
`--link-deps` is given. `ct-env.py` runs `run.stop` only when it is an argument
array; a string is treated as a description and skipped. A capture for an
agent-reported receipt must be an image or video inside the run folder.

The gate reads recorded review findings: an open critical or high finding blocks
READY, a tampered record is an error, and the output says when no current
independent review is on record. `--require-review` makes a missing review block.

More tools: `ct-intent.py` (requirement gaps and mechanical conflicts),
`ct-trace.py` (checks on a recorded AI-agent trace), `ct-parallel.py` (several
flows at once), `ct-history.py` (per-flow history and fix verification) and
`ct-summary.py` (pull-request summary, annotations, JUnit). `ct.py run --update`
now edits `flows.yaml` in place, keeping comments, and concurrent updates no
longer overwrite each other. The CI template executes the flows before the gate.

A flow can declare `probes`: HTTP, command or file checks that the runner runs
before and after the test, so saved data and side effects are observed by the
runner and not only reported by the test. Quick checks gain several actors per
journey, a `denied` step, a best-effort simultaneous step and browser-clock
steps; results after a clock change are marked "browser clock only".

The gate no longer reports READY when a flow's declared probes were skipped,
missing or failed, when the pass was agent-reported on a flow with probes, or
when an open review finding sits in an older run. An HTTP probe needs a 2xx
unless `status` is declared, JSON comparison is type-strict, and a `denied`
write needs a 400-599 status or an exact `redirect_to`.

`ct-github.py` posts the verdict as a commit status, a check run (GitHub App
token) or one updatable pull-request comment from any machine. It is a dry run
unless `--send` is given and refuses to post a pass for a different tree.
`ct-github-app.py` runs it with a short-lived, one-repository token from your
own GitHub App and revokes the token afterwards; Clickthrough ships no App.
`experiment/score-run.py` scores runs on your own project against a known-issues
list; those rows say the ground truth is self-reported.
`ct-prune.py` keeps runs that review records, the history ledger or the run
marker depend on; `--include-reviewed` and `--no-history` lift two of those.
Skills and the guide now name the tools, and a test checks every script, doc
and subcommand they reference.

More routes to a false READY are closed. A hand-walked pass recorded after an
executed failure on the same product gives CANNOT TELL. A critical or high bug
marked fixed needs a flow and a run on record. With no plan approval, a failing
flow at any priority gives CANNOT TELL. The product fingerprint now covers git
submodules and nested repositories, so receipts in projects that have them go
stale and need re-running; projects without them are unaffected.

`ct.py status`, `resume` and `recheck` list passes whose receipt is stale,
missing or unverified, and `recheck` no longer reruns flows whose receipts are
still valid. `ct.py record` accepts GIF recordings. Quick checks report a step
that could not run as `not_checked` (exit 2), can write runner assertions under
`ct.py run`, and `denied` with `absent_text` reads the real responses.

New tools: `ct-applicable.py` (which check categories apply, with evidence),
`ct-adopt.py` (existing test suites as flow evidence) and `ct-visual.py`
(approved screenshot baselines). `ct-dashboard.py` gains a flow map, an evidence
viewer and history. `ct-mcp.py` was checked against the official MCP Python SDK
and gains affected-flow, history and review tools. `ct-history.py bugs` reports
a regression test changed since the fix (`--fail-on test_changed`,
`unverified_fix`).

Safety: `ct-guard.py` exits 2 when it could not verify and protects a default
set of paths; `ct-repeat.py --reset-between` and the service double's control
endpoints refuse unsafe targets and browser origins; the Stop hook checks the
worktree being edited; `ct-approve.py` keeps comments and writes atomically;
plugin-mode install text states where the plugin does not load. `ct-env.py` no longer
reports a server it did not start as healthy, refuses a database URL that points
off the machine unless the target lists it under `remote_dependencies`, runs text
seed and reset commands with `bash -e -o pipefail`, and accepts `run.reset_check`.

After an independent review: a failing executed receipt that was edited or lost
its run record still blocks a hand-walked pass, whatever the flow definition says
now; a critical or high bug marked fixed needs a valid executed pass of one of
its flows in the named run. `ct-env.py` also refuses bare dotted host values,
`jdbc:` URLs and hosts hidden behind an `@` in the query (write a local file as
`./app.db`), and `ct-repeat.py --reset-between` goes through `ct-env.py reset`.
The service double's control endpoints answer only a loopback Host, so call them
through `127.0.0.1` or `localhost`. `ct-github.py --input` refuses a verdict made
for another tree, and `ct-check.py --json` adds `product_sha256` and `commit`.
`ct-visual.py` decides on pixel counts, `ct-applicable.py` says "cannot tell"
unless it can positively classify a repository as having no interface, and
`ct-adopt.py` records failures outside test cases.

The installer recovers from a stale lock, follows a symlinked rules file inside
the project, rewrites old test paths during migration, and stops when both old
and new audit folders exist.

Development: `scripts/verify` runs lint and tests; CI calls it and reports changes
to protected paths.

Cursor and the Codex CLI get opt-in examples in `integrations/`: a Cursor
project rule generated from the rules block, MCP server entries for both, and a
stop hook for each that runs `ct-agent-hook.py`. That script runs the Stop hook's
check and answers in each harness's format; it never says READY, blocks at most
once per product state, and says CANNOT TELL when the check cannot run. The
installer copies the script but enables nothing. Nothing was run inside Cursor
or Codex; see docs/integrations.md for what was checked.

`ct-requirements.py` records the product's stated requirements as verbatim
quotes from intent files or local ticket exports, and `check` reports a quote
that is gone, a requirement mapped to no flow, and new requirement-like
sentences nobody has recorded. A paraphrase is refused, a goal link alone is
not a mapping, and a ticket record stores the id, url, quote hash and a title
cut to 80 characters, and the full quote only with `--keep-text`.
It reads no code, contacts no ticket system and is not part of the gate.

`ct-complaint.py` starts a complaint record (`new`, refused unless the
complaints folder is Git-ignored) and `check`s it: a `reproduced` outcome needs
a valid failing receipt for the linked flow in the named run, recorded after
the complaint arrived, with evidence from that receipt and an executed failure
on record. Links to flows and bugs are checked, and possible personal data is
reported by field path only. It prints no complaint text and is not part of
the gate.

`ct-watch.py` is a foreground watcher: when the tree settles after a change it
reports what the change affects, or (given a test command, `--update` and
`--environment`) reruns those flows on the local stack, one run per cycle, and
copies the gate verdict. It is not an OS service and starts only when someone
runs it. `ct-parallel.py --stop-on-change` stops a batch when the product or a
flow's test inputs change while it runs; it never records or removes a receipt.
`ct-new-run.py --keep-current` creates a run without moving `runs/CURRENT`.

A target can declare `isolation:` in flows.yaml. With `env` (required, any OS)
the test command `ct.py run` starts gets only the listed variables, the base
names and the runner's `CT_*` variables; files and network are not isolated.
With `mechanism: sandbox-exec` (macOS only) it also runs under a generated
profile that hides HOME, limits writes and the network, and denies the
keychain, clipboard and app-launch services (`open` included); a check under
the same profile must show each of these before every test, or nothing runs.
With `network: unrestricted`, Unix sockets such as SSH agents stay reachable. The receipt records
what was applied, by name and hash. The gate is unchanged. Linux, Docker and
CPU or memory limits for `ct.py run` are not built; see docs/isolation.md.
`ct.py check --mode docker` now reports an out-of-memory kill as a failure
naming the 2g limit.

`ct-risk.py` marks a change consequential by path rules (built-in and `.clickthrough/risk.yaml`), and its `gate` adds `--require-review` to the readiness gate for such a change; it only raises the bar, only where it is called, and the review it asks for is self-reported as independent (docs/risk.md).
`ct-budget.py` records a token or minute cap a person sets, counts it from the Claude Code session logs, and with its opt-in hook stops new work at the cap; the counts are not plan usage or money, and the budget is a cooperative cap, not a security control: it stops an honest agent that keeps going by accident, not one that decides to remove it (docs/budgets.md).

### Migration

Reinstall, convert P0 case cards to structured YAML, fill coverage.yaml, regenerate
and reconcile inventory, and execute fresh receipts. Historical records are
preserved but cannot establish current readiness. See docs/runner.md. Previously
tracked recordings are not automatically removed from Git or published history.

### Limits

Inventory remains heuristic. Evidence hashes do not establish the truth of an
assertion. Provider sandbox declarations and exclusion reasons require review.
Target checks do not isolate network access. Automated redaction is not a guarantee
of anonymity. Changed-product rechecks conservatively rerun all flows; selective
reuse of old receipts is intentionally not a full release verdict. Live model
evaluations require explicitly configured adapters and credentials.

The gate now also answers CANNOT TELL for a check observed with the browser
clock only, a P0 flow that was not checked, a pass against a deployed target
(unless `--accept-deployed-target`), and a P0 flow that failed then passed on
the same product and test. Mutually duplicate critical bugs, changed shared
test helpers and changed stubs are errors. The quick check gains keyboard,
duplicate-submit, signed-in session reuse and injected-response steps, and its
setup errors exit 2. `ct.py doctor` exits 0 on a fresh install and names the
fix for each failing check; `ct.py run` exports `CT_FLOW_ID` and refuses a
`--target` that differs from the flow's declared target. `ct-run-all.py` runs
every local flow with one command, and the CI template uses it, runs the
protected-paths guard from the base revision and uploads only the JUnit file
by default. The installer copies the sandbox Dockerfile and
`browser-requirements.txt`; the sandbox image no longer bakes in a runner copy.
The service double starts without a machine-name lookup. `scripts/verify`
gains `--fast`, `--slow` and per-module timings.

The minimum supported Python is now 3.11 (3.10 reached end of life in October
2026); CI tests 3.11 and 3.15. `install.sh` gains opt-in `--with-hook` (the Stop
hook, merged into the project's `.claude/settings.json`) and `--with-mcp` (the
read-only MCP server, in the project's `.mcp.json`); without a flag no Claude
Code settings are touched. `ct-hook.py` gains an opt-in SessionStart note that
tells a new or compacted session an audit is in progress. Setup now defaults to
copied skills under Claude Code, and `/ct-run` takes a mode. The evaluate skill
reruns each failure once with a capture of every step, and failures that are not
P0 are walked from those captures instead of running a third time. Benchmark
tooling: `experiment/score-run.py` builds score sheets from the answer key and
refuses quotes that are not in the report; `experiment/run-cohort.py` runs a
cohort headless through a runner you supply, with cost caps.

`ct-repeat.py` stops the running test and still reports on Ctrl-C, SIGTERM or
SIGHUP, and `--record` writes the verdict over all attempts to `flows.yaml` (a
flaky flow as a failure). `ct-mutate.py` no longer counts a control that
recorded a failed assertion as passed, or a crash after a placeholder assertion
as caught. In the quick check a journey that stopped on a step that is not an
assertion is not checked rather than failed, a malformed `sandbox_files` is a
configuration error, and a used-up fault no longer excuses errors after the app
recovered. The quickstart gains bad-day recipes. With `CI` set, `scripts/verify`
fails when any step did not run.

Change-aware selection follows imports (JS/TS and Python) from a changed file
to the surfaces that use it, and `ct-affected.py --since-receipts` compares
each flow against the product its last receipt ran on instead of a ref you
pick; `ct-new-run.py` records the uncommitted files of each run for it. A
`ct-affected.py --json` error now has `verdict: "ERROR"` and `run_all: null`
instead of `run_all: true`. `ct-parallel.py` gains `--affected-since REF`,
`--needs-run`, `--new-run`, `--gate`, `--require-ready` and `--deadline`, holds
the stack lock for the whole batch (so `ct-env.py` refuses `up`, `seed`,
`reset` and `down` meanwhile), and reports a flow declared for another target
as not run. `ct-pairs.py --check` verifies that a card's cases cover every
pair. An empty credential variable now counts as missing in `ct-env.py` and
`ct-run-all.py`. `ct-summary.py` and `ct-github.py` accept
`--accept-deployed-target`. The guard now protects `.clickthrough/flows.yaml`
and `clickthrough.json` by default, so more pull requests are flagged for
review. A new workflow checks the benchmark app's planted bugs still behave as
recorded.

The gate keys its rules on recorded history. A flow that failed on record, or
the regression test of a fixed bug, needs a person's approval when its test
file, its content or its shared helpers changed since the runs on record
(`ct-approve.py test FLOW...` or `test --all-changed`); a later pass never
removes a recorded failure, and the history ledger keeps failures whose run was
pruned. A visual comparison that passed only with loosened settings or on a
screenshot supplied with `--image` is not a plain pass: the gate answers
CANNOT TELL and names the options. The inventory review is recorded with
`ct-approve.py inventory` and pins the entry points reviewed, so product edits
that change none of them keep it current; `ct-approve.py list` shows every
approval and whether it still holds.

An executed pass counts only when its recorded command runs the flow's test
file in one of the shapes listed in docs/runner.md, by path, without `-O`,
shadowing modules or an inherited variable that loads other code.
`--suite-command` declares a command that names no test file; `ct-parallel.py`,
`ct-run-all.py` and `ct-repeat.py` pass it to `ct.py run`, and
`ct-parallel.py` and `ct-repeat.py` pass `--deployed-revision` too.

`ct-guard.py` fails closed when the base ledger is in the tree but cannot be
read, reads which protected paths existed at the base from the tree (a
blobless clone cannot hide a deletion), refuses a protected path in a
submodule, and now protects `.clickthrough/baselines` by default.

Contracts: `ct-applicable.py` answers only "applies" or "cannot tell" and
offers "does not apply" as a suggestion resting on files it read.
`ct-affected.py` orders the work: run its flows first; the gate still requires
every flow rerun on the changed product. It narrows only when it understands
every module load in a file, and `.mcp.json` at the project root, which the
product fingerprint leaves out, no longer selects every flow.

`ct-adopt.py` reads JUnit reports with colour codes or characters XML forbids
without hiding a failure, keeps a pytest xfail that never ran from reading as a
pass, and refuses unknown encodings and deeply nested JSON cleanly.
`ct-inventory.py` opens only regular files (a FIFO named like source code no
longer hangs it) and reports a Python file its parser cannot handle. The quick
check's run inside the Docker sandbox says DOCKER MODE instead of LOCAL MODE.

`ct-github.py`, `ct-new-run.py` and `ct-affected.py` now leave out exactly what
the product fingerprint leaves out: a nested folder named like the pack's own
(`src/.agents/`) is product, so `ct-github.py` no longer posts a pass for a tree
with such an uncommitted change, while untracked tool caches and the root
`.mcp.json` no longer count as changes. `ct.py` accepts `--project` after any
command. `ct-approve.py list` shows test approvals and the changed tests
waiting for one. The Stop hook checks again when a shared test helper changes.

`ct.py doctor` checks all seven lines the installer adds to `.gitignore`, not
four: it now also reports an install lock, `clickthrough-tests/.results/` or
`clickthrough-tests/stack/env.test` that git does not ignore. A single-file line
is checked as that file. A test fails when the installer's list and the doctor's
list differ. The doctor asks git first, so a later `!` rule that un-ignores one
of these paths fails the check even when the installer's line is still in
`.gitignore`; only outside a Git repository does the line itself count.

A new run's `decisions.md` now starts as `templates/decisions.md` (the header
and the fixed entry format the guide asks for) instead of the header line alone.
`ct-new-run.py` uses the project's `.clickthrough/templates/decisions.md` and
falls back to the pack's copy.

The Claude Code Stop hook example (and so `install.sh --with-hook`) now runs
`ct-hook.py` through a shell with `|| echo` a "cannot tell, not blocked"
message, as the Cursor and Codex examples do. Before, a missing script made
`python3` exit 2, which Claude Code treats as a block, so the agent was sent
back with python's error. An entry written by an earlier install is not
replaced. docs/hooks.md now says that Claude Code shows an intended block as
"stop hook problem", and that a worktree change made by a chained `cd` command
that fails is not checked.

The skills and the guide now name `ct-applicable.py` (in `ct-cases`, where
`coverage.yaml` is filled), `ct-adopt.py` and `ct-visual.py` (in `ct-test`) and
`ct-github.py` and `ct-run-all.py` (in `ct-run`), each with what it decides and
what it does not.

`ct-run` is now a checklist with one next step at a time. Headless sessions
loaded it and then ran their own audit: no phases, no flows, no gate. The skill
now says that a free-form audit is not the procedure, that the next action after
starting the run is loading `ct-preflight`, and that a session may not end
without running `ct-check.py --require-ready` and quoting its result (its error
count when it prints no verdict line), plus the step that stopped an audit
that ended early. Auto mode no longer waits for answers nobody can give: a
builder session continues with `--independent no`, and a metered budget with no
stated cap stops after phase 3. The words for a budget stop are given. The gate
is run without a pipe or filter, and the skill names its verdict line
(`Verdict from the registry:`), because a session that filtered the output
reported no verdict line when the gate had printed one.
`experiment/run-cost.py` no longer stops with a KeyError when the first thing
the agent does is a Skill call; the time before that call is reported under
"(before first skill)" with no messages and zero tokens.
`experiment/run-cohort.py` says the arithmetic when the budget cannot cover
every run at the cap, and names the largest cap and smallest budget that fit,
in cents, each one accepted when given back.
`experiment/claude-runner-example.py` is an example runner for
`run-cohort.py`: one headless Claude Code session per call, confined by a
settings file and the OS sandbox, with the cost cap passed on. It returns when
the session waits on a server after its final turn, stops what the session left
running (a daemon that left the workspace too, by a marker variable it
inherits), returns before `run-cohort.py`'s timeout, passes the cap with every
digit, and needs `CT_MODEL` and `CT_BUDGET`. A later session cannot read an
earlier run's workspace or answer: the runner's records are always denied, and
a denied folder that holds the workspace is denied to the Read tool entry by
entry. The protocol's inline reference
runner, which waited for ever in that case, is replaced by it, and the protocol
says how a headless run differs from an interactive session.
The first comparable benchmark cohort, a headless pilot on the hard demo with
two runs per condition, is in `experiment/scorecard.csv` and
`docs/benchmark-results.md`. It shows no measured gain: both conditions found
24 or 25 of 25 planted problems, and the pack cost about three times the tokens.
