# Architecture

This note is for contributors. It covers the six jobs the pack is organised
around, how a verdict is produced, where state lives, and what the code says
it can and cannot prove. The repository does not name these six jobs itself;
the grouping is this note's. A file that serves two jobs appears under each.
Paths are relative to the pack root; `.clickthrough/` paths are in a user's product.

## Discover

Discover finds what a user can reach and turns it into flows. The inventory is a heuristic map.

| File | What it does |
|---|---|
| `scripts/ct-inventory.py` | Scans the source for pages, routes, commands, MCP tools, jobs, webhooks, outbound calls, email sends, data writes and env vars. Adds the entry points seen in captured traffic (HAR) as observed items, with the differences both ways. |
| `scripts/ct_traffic.py`, `scripts/ct-api.py` | Read HAR files into normalised endpoints for the inventory and the gate's out-of-date check; `ct-api.py` lists them and exports OpenAPI 3.1. Read only; nothing is fetched. |
| `scripts/ct-affected.py` | Maps a Git diff to the flows it could affect, to run first (the gate still requires every flow rerun on the changed product), or exits 3 when it cannot narrow the change. |
| `scripts/ct-pairs.py` | Prints an all-pairs (or full) set of combinations from a case card's `dimensions`; `--check` verifies a card's cases. |
| `scripts/ct-intent.py` | Reports gaps, questions and conflicts between the registry and the intent sources it names. Never writes `flows.yaml`; `--record` writes the source hashes. |
| `scripts/ct-applicable.py` | Proposes which check categories apply to a repository, with the file and line of each signal it found. |
| `scripts/ct-adopt.py` | Scans a project's existing end-to-end tests and wraps one as a flow test (`scan`, `propose`, `wrap`, among others). |
| `scripts/ct-graph.py`, `scripts/ct_graph.py` | Builds `.clickthrough/graph/graph.json`, a derived index joining the inventory, client calls, the registry, requirements and receipts, and answers queries on it (neighbors, paths, gaps, the impact of a change, never narrower than `ct-affected.py`). Rebuilds only changed files; proof is recomputed from receipts on every load, through a verification cache keyed by every input ([graph](graph.md)). Not part of the gate. |
| `scripts/ct_graph_query.py` | Small answers from the graph for agents (`ct-graph.py ask`, the MCP `graph` tool): overview, path, impact, untested, explain, dependencies, api, changes, evidence, next; paging, size budgets that never cut blockers, deltas by etag, project text as data ([graph](graph.md#asking-the-graph)). |
| `scripts/ct_graph_diagnose.py` | `ask diagnose`: for failing journeys, the first confirmed failure in order, a likely class with its evidence, failures sharing a cause grouped once, source references, repro steps, history (flaky, regression) and the next verification; a cause is "confirmed" only by a 5xx in the run's own capture plus a failed outcome probe ([graph](graph.md#why-a-journey-failed)). |
| `scripts/ct_graph_view.py` | The graph view (`ct-graph.py view`, and `graph.html` next to the dashboard): one self-contained HTML page drawn from the same `ask` answers and graph fields agents read, bounded (600 nodes embedded, 150 drawn by default), sanitised, read-only ([graph](graph.md#graph-view)). Decides nothing. |
| `scripts/ct_graph_memory.py` | `.clickthrough/memory.json` (verified causes and confirmed fixes recorded from receipts, a person's or an agent's notes; invalidated by dependency hashes, bounded, per project) and `ask resume` ([graph](graph.md#memory-across-sessions)). |
| `scripts/ct-requirements.py` | Records stated requirements as verbatim quotes from intent files or ticket exports, maps each to flows, and reports quotes that are gone, unmapped or new. Writes only `.clickthrough/requirements.yaml`; not part of the gate. |
| `skills/ct-discover/SKILL.md` | Maps pages, forms, endpoints, tools, jobs and roles. |
| `skills/ct-flows/SKILL.md` | Turns the surface map into flows, with variants and routes to each goal. |
| `skills/ct-cases/SKILL.md` | Lists every case and path for one component or workflow. |

## Memory

Memory holds the state that later runs and the gate read.

Durable "why" has no register of its own. Intended behaviour lives in case cards
(`expectation` and `source`) pinned by `ct-approve.py`, and the flows that run it
check it. Paths that need more review live in `.clickthrough/risk.yaml` rules with
a `why` (`scripts/ct-risk.py`). Architectural decisions live in the team's ADRs or
`CLAUDE.md` / `AGENTS.md`: `scripts/ct-intent.py` (`--context`, and the
`decision_context` of its report) lists the ADRs found in common layouts and
those files, and whether the registry cites each; `ct-discover` and `ct-run` read
them as context and cite them, but nothing checks them against the product. A
run's `decisions.md` is a work log, pruned with the run, so a priority change or
judgment that must last is also written in the case card or an ADR.

| File | What it does |
|---|---|
| `templates/flows.yaml` | Template for the flow registry, copied to `.clickthrough/flows.yaml`. |
| `templates/case-card.yaml` | Template for a case card. |
| `templates/coverage.yaml`, `templates/bugs.yaml` | Templates for the coverage file and the bug register, copied to `.clickthrough/`. |
| `scripts/ct-history.py` | Per-flow stability and bug-fix verification from receipts (`flows`, `bugs`); `snapshot` appends what it saw to the ledger `.clickthrough/history.jsonl`, so facts survive pruning. |
| `scripts/ct_compare.py` | What a flow's run observed compared with an earlier receipt: changed, added and removed assertions and changed steps. Used by `ct-dashboard.py` and `ct.py status --compare`; decides nothing. |
| `scripts/ct-new-run.py` | Creates a private run folder with `run.json` recording the product identity. `scripts/new-run.sh` wraps it. |
| `scripts/ct-import-session.py` | Reads a session-recorder ZIP or a HAR (in memory, never extracted) into a draft bug and a draft journey under `.clickthrough/imports/`, labelled reported, not proven; `link` records the run that reproduced it. Never evidence; not part of the gate. |
| `scripts/ct-complaint.py` | Starts complaint records (`new`) and checks each one's outcome against validated receipts, the registry and the bug register (`check`). Prints no complaint text; not part of the gate. |
| `scripts/ct-prune.py` | Lists old run folders, and removes them only with `--delete`. A run named by the registry or the bug register, the `CURRENT` run and a run with an open review record are kept; receipts must be in the ledger first. |
| `scripts/ct_core.py` | Shared helpers: atomic JSON writes, registry reads, flow digests and the locked registry update. |

## Execute

Execute runs a flow's test command, or records a walk an agent did itself. It
writes receipts and does not decide readiness.

| File | What it does |
|---|---|
| `scripts/ct.py` (`run`, `record`) | Runs one registered flow's command under a timeout, or writes an agent-reported receipt. Refuses a `--target` other than the flow's declared `target:`. |
| `scripts/ct_probe.py` | Runs a flow's declared `probes` (HTTP, command, file) before and after its test, independently of the test. |
| `scripts/ct_isolate.py` | Applies a target's `isolation:` to the test command `ct.py run` starts: listed variables only, and on macOS a `sandbox-exec` profile checked before each test. |
| `scripts/ct-run-all.py` | The one-command run: starts the stack, seeds it, runs every local flow with a `test_file` through `ct.py run --update`, and stops the stack. Never gates. |
| `scripts/ct-parallel.py` | Runs several registered flows at once, each through `ct.py run`; flows in one `serial_group` never overlap. |
| `scripts/ct-watch.py` | Foreground watcher: when the tree settles after a change, reports what `ct-affected.py --since-receipts` selects, or reruns it through `ct-parallel.py --stop-on-change` on the local target. Not an OS service. |
| `scripts/ct_changes.py` | Cheap scan of the working tree and the exact product and audit state, for `ct-watch.py` and `ct-parallel.py --stop-on-change`. Writes nothing. |
| `scripts/ct_record.py` | Writes the `agent_reported` receipt for `ct.py record`. Executes nothing. |
| `scripts/ct_quick.py` | Runs configured browser checks. `ct.py init`, `check` and `verify` forward here. Results are scoped checks. |
| `scripts/ct-env.py` | Starts, seeds, resets and stops the local environment declared in the registry's `run:` block. |
| `scripts/ct_env_accounts.py`, `ct_env_snapshot.py`, `ct_env_clock.py`, `ct_env_prove.py`, `ct_env_run.py` | ct-env's `accounts`, `snapshot`, `clock`/`job` and `prove` subcommands, and their shared helpers. Their records under `runs/env/` are informational; no gate reads them. |
| `scripts/ct-double.py` | Local stand-in for outside services (email, LLM and webhook presets) that records every request. |
| `scripts/ct-trace.py` | Checks a recorded AI-agent trace against per-flow rules and appends one assertion per rule (`check`); converts a provider transcript to a trace (`convert`). |
| `skills/ct-test/SKILL.md` | Writes one end-to-end test per flow against the running product. |
| `scripts/ct-budget.py`, `scripts/ct_usage.py` | A token or minute cap a person sets, counted from the Claude Code session logs; `hook` stops new work at the cap. Changes no flow status. |

## Verify

Verify decides whether stored evidence still supports a verdict.

| File | What it does |
|---|---|
| `scripts/ct-check.py` | Validates the registry and receipts, applies the readiness rules and prints the verdict. `--require-ready` is the gate. |
| `scripts/ct_core.py` (`evidence_errors`) | Checks each receipt against the registry, the product hash, the test hash, the run and the artifact hashes. |
| `scripts/ct-repeat.py` | Runs one flow 2 to 20 times and reports `stable_pass`, `stable_fail` or `flaky`. |
| `scripts/ct-mutate.py` | Plants listed faults in throwaway copies and reports which flow tests notice. A fault counts as caught only when the test exits non-zero and records a failed assertion, twice. |
| `scripts/ct-visual.py` | Compares journey screenshots with baseline images a person approved (`baseline approve`, `compare`). |
| `scripts/ct-review.py` | Builds a packet for a separate reviewer session (plan or evidence) and tracks its findings. |
| `scripts/ct-hook.py` | Opt-in Claude Code Stop hook. Runs `ct-check.py --json` and blocks once per product fingerprint if evidence does not support "done". |
| `scripts/ct-agent-hook.py` | Opt-in finish check for Cursor and Codex. Runs `ct-hook.py` and answers in each harness's stop-hook format; says CANNOT TELL when the check cannot run. |
| `scripts/ct-evals.py`, `scripts/ct-benchmark.py` | Run skill behaviour evals through separate adapters, and summarise repeated cohorts. `install.sh` does not copy them. |
| `skills/ct-evaluate/SKILL.md` | Writes the per-flow report and verdict after the flows have run. |
| `skills/ct-ready-check/SKILL.md` | Quick check by the session that built a change, before it says "done". |
| `scripts/ct-risk.py` | Marks a change consequential by path rules (built-in and `.clickthrough/risk.yaml`); `gate` runs `ct-check.py --require-ready` and adds `--require-review` for such a change. Only raises the bar, and only where it is called. |

## Protect

Protect makes changes to approved expectations and reviewed tests visible, and keeps secrets out of shared output. The gate itself does not judge test strength: a changed test of a flow that failed before, or of a fixed bug, needs a person's approval, but a weakened test of a flow that never failed, rerun and passing, still counts.

| File | What it does |
|---|---|
| `scripts/ct-approve.py` | Records who approved case expectations or the plan, and pins a hash that `ct-check.py` compares on every run. |
| `scripts/ct-guard.py` | Lists protected paths changed relative to a trusted base revision. The CI template's `protected-paths` job runs the base revision's copy. |
| `scripts/ct_core.py` (`redact`) | Redacts credential-like keys and values in receipts, and in exports made with `--include-raw`. |
| `scripts/ct_core.py` (`shareable_view`) | Decides what a shareable output shows: structured facts only, raw text left out ([shareable output](shareable-output.md)). |
| `scripts/ct.py export` | Writes a copy of a text or JSON file that can be shared to a new path, or (`--from-browser-run`) a Markdown summary of a quick-check run. Raw text is left out, or with `--include-raw` redacted. Binary files are refused, except blurred videos with `--include-blurred-video` ([video](video.md)). |
| `scripts/ct-install.py`, `install.sh` | Validate instruction markers, back up replaced files and roll back on error. |
| `skills/ct-security/SKILL.md` | Tests what each user, key and agent can do that it must not. |

## Report

| File | What it does |
|---|---|
| `scripts/ct-dashboard.py` | Writes one static HTML page with the verdict, flow status, bugs and linked evidence. No JavaScript, no network. Also writes the graph view (`graph.html`, `ct_graph_view.py`) next to it and links it. |
| `scripts/ct-mcp.py` | Read-only MCP server exposing audit state (verdict, next flows, last receipt) as tools. |
| `scripts/ct.py` (`doctor`, `status`, `resume`, `recheck`) | First-run check, and audit state, optionally saving a summary or comparing with an earlier one. |
| `scripts/ct-summary.py` | Presents the gate's JSON on a pull request: job summary, annotations, JUnit XML. Posts nothing. |
| `scripts/ct-github.py` | Publishes the verdict as a commit status, check run or comment, with a token the caller supplies. |
| `scripts/ct-github-app.py` | Runs `ct-github.py status` or `check` with a short-lived token from the user's own GitHub App, then revokes it. Ships no App. |
| `templates/ci-github.yml` | GitHub Actions template: runs `ct-run-all.py`, then `ct-summary.py --run`, which runs the gate and presents it; a separate job runs the protected-path guard. |
| `scripts/collect-run.sh` | Copies a harness session log into a run folder. Copies only. |
| `skills/ct-score/SKILL.md` | Scores an audit against known problems and adds a scorecard row. |

## How a readiness verdict is produced

1. **Registry.** `.clickthrough/flows.yaml` has a `targets` list and a `run:`
   block at the top level. Each flow has `test_file`, `status` and `last_run`.
   `ct-check.py` validates it.
2. **Run.** `new-run.sh` creates `.clickthrough/runs/<run-id>/` with `run.json`
   holding the product hash. `ct.py run --flow F --run-id R --target T
   --environment E -- <command>` checks the target and run identity, then runs
   the command with no shell. The test writes assertions to `CT_ASSERTIONS_FILE`
   and evidence to `CT_EVIDENCE_DIR`. A timeout or a stop sends the process group SIGTERM, then
   SIGKILL after 10 seconds; processes the command leaves running in it, or
   elsewhere with this run's `CT_OWNER_TOKENS` token, are stopped when it exits. No
   usable assertions makes the run a recorded failure.
3. **Receipt.** `result.json` is written under `runs/<run-id>/evidence/<attempt>/`.
   It holds the flow, test and product hashes, the target, the command, exit
   code, assertions, probe results (`outcome_checks`), artifact hashes and
   `evidence_source: executed`. Without
   `--update` the registry is unchanged.
4. **Registry update.** With `--update`, `save_result_in_place` writes the status and
   `last_run` under a lock. A receipt whose flow definition, target or
   stubs changed during the run is kept, and the registry is left for an
   explicit merge.
5. **Gate.** `ct-check.py` reads files only and runs nothing. It re-reads every
   receipt (`evidence_errors`: product, test, run and artifact hashes, the
   target, and the shared test helpers, whose hash `ct.py run` records: an
   executed receipt without it is an error, as is one that no longer matches)
   and reports drift, then applies the verdict rules and prints one of three
   verdicts:
   - **READY**: every flow ran, every P0 flow passed on executed evidence,
     coverage checks passed, P0 expectations and the plan approved by a person,
     no open critical/high bug or review finding. A READY that rests on
     something accepted by a flag or a person carries it in brackets, for
     example `READY (... accepted with --accept-deployed-target)`.
   - **NOT READY**: a P0 flow fails, or an open or `wont_fix` critical/high bug
     found by running remains.
   - **CANNOT TELL**: the evidence does not settle it, and the reason is printed
     in brackets: invalid data, P0 flows not verified or not checked, a flaky
     flow, passes that are agent-reported or ran against a deployed target,
     observations made only with the browser clock moved, missing approvals or
     coverage, open review findings. When a P0 flow looks broken in code, or a
     critical/high bug is only traced or read, it says `CANNOT TELL, likely NOT
     READY`.

Agent-reported evidence replaces step 2: `ct.py record` writes a receipt with
`evidence_source: agent_reported` and runs nothing. Steps 3 to 5 still apply,
and a pass needs a captured image or video inside the run folder.

### The one-command run

`ct-run-all.py` does steps 2 to 4 for every local flow from a clean start:
`ct-env.py up` and `seed`, a fresh run folder, then for each flow with a
`test_file` whose target is the one being run, `ct-env.py reset` (when declared)
and `ct.py run --update`, and finally `ct-env.py down`, also after an error or an
interrupt. When a credential the registry names is unset it runs no flow, so the
gate answers CANNOT TELL instead of reporting a product failure
(`--allow-missing-env` overrides). It never gates: step 5 is a separate command.
The CI template calls it.

`ct-check.py` exits 1 for invalid data, and 2 under `--require-ready` when the
data is valid but the verdict is not READY, or when the verdict is NOT READY
whatever else is wrong (a fixed bug that came back). Exit 0 without the flag means the
data validated, not that the product is ready.

## Where state lives

| Path | Contents |
|---|---|
| `.clickthrough/flows.yaml`, `coverage.yaml`, `bugs.yaml` | Registry (targets, `run:` block, flow status), coverage checks, bug register. |
| `.clickthrough/cases/<id>.yaml`, `.clickthrough/approvals.yaml` | Case cards, and the pins written by `ct-approve.py` (plus a person's `flaky:` excuses). |
| `.clickthrough/intent-sources.json`, `.clickthrough/history.jsonl` | Intent-source hashes from `ct-intent.py --record`; the history ledger from `ct-history.py snapshot`. |
| `.clickthrough/baselines/` | Approved screenshot baselines for `ct-visual.py`. |
| `.clickthrough/requirements.yaml` | Requirement quotes and their links, written by `ct-requirements.py`. Holds no approval. |
| `.clickthrough/inventory.json` | Output of `ct-inventory.py`. |
| `.clickthrough/graph/` | The product graph of `ct-graph.py`, and its per-file cache (Git-ignored by its own `.gitignore`). Derived: deleting them loses nothing. |
| `.clickthrough/memory.json` | Facts no other record keeps (`ct_graph_memory.py`): verified causes, fixes confirmed by a later pass, a person's accepted limitations and decisions, open questions. Not derived; may be committed like `history.jsonl`. |
| `.clickthrough/runs/<run-id>/` | `run.json`, `decisions.md`, `raw/`, `evidence/<attempt>/` (receipts and captures). `runs/CURRENT` points to the latest run. |
| `.clickthrough/runs/dashboard.html`, `runs/graph.html`, `runs/<run-id>/summary.json` | Dashboard, its graph view, and a summary saved with `ct.py status --save`. |
| `.clickthrough/runs/hook-state.json`, `runs/env/<target>.json` | Stop-hook state and `ct-env` process records. |
| `.clickthrough/runs/watch/` | `ct-watch.py`'s lock (`watch.lock`, holding its pid), its last cycle (`status.json`) and the last batch's output. |
| `.clickthrough/runs/budget.json`, `runs/budget-state.json` | The cap a person set (with its history), and the budget hook's counters and the session logs it read. |
| `.clickthrough/imports/<id>/` | Imported sessions: drafts and redacted requests, Git-ignored by their own `.gitignore`; never evidence ([import](import.md)). |
| `.clickthrough/proof/<bug-id>/`, `.clickthrough/complaints/`, `.clickthrough/next.md` | Bug recordings, complaint records and the note for a long audit. |
| `.clickthrough/bin/`, `.clickthrough/templates/`, `.clickthrough/guide.md` | Installed scripts, templates and guide. |
| `clickthrough-tests/` | Flow test files. |
| `.clickthrough-backups/` | Files the installer replaced. |

`install.sh` adds Git ignore rules for `runs/`, `proof/`, `complaints/`,
`.clickthrough-backups/`, the installer lock, `clickthrough-tests/.results/` and
`clickthrough-tests/stack/env.test`, in every mode.

## Trust boundaries stated in the code and docs

- **Executed versus agent-reported.** Every receipt carries `evidence_source`.
  A receipt without the label is invalid, not read as executed
  (`scripts/ct_core.py`, `docs/native-evidence.md`).
- **Drift, not truth.** Receipts bind results to hashes of the product, the test,
  the flow expectations and the artifacts. They "detect drift and missing
  evidence; they cannot certify the truth of assertions" (`docs/runner.md`).
  The commit is recorded for reference only; content hashes decide staleness.
  Git-ignored runtime data is outside `product_sha256` (`scripts/ct_core.py`).
- **Local is a label.** "A local hostname is not proof of local data"
  (`scripts/ct_core.py`). Target checks are procedural guards, not network
  isolation. Without `isolation:` on the target the test command runs with the
  user's environment, files and network; with `sandbox-exec` (macOS) it runs
  under a profile checked before the test (`docs/isolation.md`). The quick
  check's local mode runs project code with no OS network isolation
  (`docs/runner.md`, `scripts/ct_quick.py`).
- **Approvals are text.** `ct-approve.py --by` requires a non-empty string and
  records it as given. It does not check who the name refers to. The pin makes
  later edits visible.
- **Reviews and seals are self-reported or hashes.** `ct-review.py` records the
  packet hash and the reviewer's self-reported harness, model and fresh-session
  flag. It cannot prove a separate session (`docs/fresh-review.md`). Its "seal"
  is a list of SHA-256 hashes, not a signature, and a deleted review file is not
  detected.
- **The gate judges test changes by history, not test strength.** It answers
  CANNOT TELL for a test edited and not rerun, or deleted (stale or missing
  evidence), and for a changed test (or shared helper) of a flow with a failure
  on record or of a fixed bug, rerun or not, until a person approves the new
  content (`ct-approve.py test`; docs/approved-rules.md, "Regression test
  changes"). A weakened test of a flow that never failed, rerun and passing,
  still gives READY. Those are caught by `ct-guard.py` (changes under protected
  paths against a base revision) and by `ct-mutate.py` (the faults someone
  listed). A receipt forged with every file made consistent is not detected
  locally.
- **Guard needs a trusted base.** `ct-guard.py` compares against `--base`. Run it
  from a trusted checkout (`docs/approved-rules.md`). The enforcement boundary is
  the guard run from the base revision in CI (the template's `protected-paths`
  job) with required reviewers on the protected paths.
- **No authentication on the MCP server.** `ct-mcp.py` has no network listener and
  no authentication. Anyone who can start it can read what the CLI shows
  (`docs/mcp.md`).
- **Doubles prove call shape only.** `ct-double.py` shows the product calls a
  service correctly, not that the real service behaves the same.
- **Redaction is best effort** (`docs/runner.md`). Review exports before sharing.
- **Budget counts are plain token counts from the harness log.** They are not plan usage or money, and the budget is a cooperative cap, not a security control: it stops an honest agent that keeps going by accident, not one that decides to remove it (`docs/budgets.md`).
- **Risk rules are path patterns.** A match is a reason for more review; no match is not a judgment of safety. `ct-risk.py gate` raises the bar only where it is called, and the review it requires is self-reported as independent (`docs/risk.md`).

## Deliberately not built

- **No driver for the product in the audit.** The agent drives the product with
  its own tools; the pack records and checks. `ct_quick.py` is the exception: a
  configured browser check whose results are scoped and write no receipt.
- **The gate executes nothing.** `ct-check.py` reads files; running is `ct.py
  run`, `ct-run-all.py` or `ct-parallel.py`, started by a person or an agent.
- **No execution through MCP.** `ct-mcp.py` has no tool that runs a flow or
  writes a file, and no network transport.
- **No hosted service.** Nothing is posted anywhere unless asked: `ct-summary.py`
  writes files and standard output, the dashboard is one static page with no
  JavaScript, and only `ct-github.py` and `ct-github-app.py` call an API, with a
  key or token the caller gives.
- **No isolation of the product.** The app `ct-env` boots and the outcome
  probes run on the host with the user's permissions and network; only the
  test command can be isolated (`docs/isolation.md`).
- **No OS service.** `ct-watch.py` runs only while someone keeps it running:
  it does not detach, install a login item or service unit, or start from the
  installer or a hook.

## Running the tests

From the pack root:

```bash
python3 -m unittest discover -s tests
```

`scripts/verify` runs the CI checks (shell syntax, skill frontmatter, unit tests,
an installer smoke test, and lint if `ruff` is installed); `--fast` and `--slow`
run one test tier from `tests/tiers.txt`, and `CT_VERIFY_SKIP` names steps not
to run. A skipped step is
reported as skipped, not passed.
