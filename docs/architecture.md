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
| `scripts/ct-inventory.py` | Scans the source for pages, routes, commands, MCP tools, jobs, webhooks, outbound calls, email sends, data writes and env vars. |
| `scripts/ct-affected.py` | Maps a Git diff to the flows it could affect, or exits 3 when it cannot narrow the change. |
| `scripts/ct-pairs.py` | Prints an all-pairs (or full) set of combinations from a case card's `dimensions`. |
| `skills/ct-discover/SKILL.md` | Maps pages, forms, endpoints, tools, jobs and roles. |
| `skills/ct-flows/SKILL.md` | Turns the surface map into flows, with variants and routes to each goal. |
| `skills/ct-cases/SKILL.md` | Lists every case and path for one component or workflow. |

## Memory

Memory holds the state that later runs and the gate read.

| File | What it does |
|---|---|
| `templates/flows.yaml` | Template for the flow registry, copied to `.clickthrough/flows.yaml`. |
| `templates/case-card.yaml` | Template for a case card. |
| `templates/coverage.yaml`, `templates/bugs.yaml` | Templates for the coverage file and the bug register. |
| `scripts/ct-new-run.py` | Creates a private run folder with `run.json` recording the product identity. `scripts/new-run.sh` wraps it. |
| `scripts/ct-prune.py` | Lists or removes old run folders that no registry or bug entry references. |
| `scripts/ct_core.py` | Shared helpers: atomic JSON writes, registry reads, flow digests and the locked registry update. |

## Execute

Execute runs a flow's test command, or records a walk an agent did itself. It
writes receipts and does not decide readiness.

| File | What it does |
|---|---|
| `scripts/ct.py` (`run`, `record`) | Runs one registered flow's command under a timeout, or writes an agent-reported receipt. |
| `scripts/ct_record.py` | Writes the `agent_reported` receipt for `ct.py record`. Executes nothing. |
| `scripts/ct_quick.py` | Runs configured browser checks. `ct.py init`, `check` and `verify` forward here. Results are scoped checks. |
| `scripts/ct-env.py` | Starts, seeds, resets and stops the local environment declared in the registry's `run:` block. |
| `scripts/ct-double.py` | Local stand-in for outside services (email, LLM and webhook presets) that records every request. |
| `skills/ct-test/SKILL.md` | Writes one end-to-end test per flow against the running product. |

## Verify

Verify decides whether stored evidence still supports a verdict.

| File | What it does |
|---|---|
| `scripts/ct-check.py` | Validates the registry and receipts, applies the readiness rules and prints the verdict. `--require-ready` is the gate. |
| `scripts/ct_core.py` (`evidence_errors`) | Checks each receipt against the registry, the product hash, the test hash, the run and the artifact hashes. |
| `scripts/ct-repeat.py` | Runs one flow 2 to 20 times and reports `stable_pass`, `stable_fail` or `flaky`. |
| `scripts/ct-mutate.py` | Plants listed faults in throwaway copies and reports which flow tests notice. |
| `scripts/ct-review.py` | Builds a packet for a separate reviewer session (plan or evidence) and tracks its findings. |
| `scripts/ct-hook.py` | Opt-in Claude Code Stop hook. Runs `ct-check.py --json` and blocks once per product fingerprint if evidence does not support "done". |
| `scripts/ct-evals.py`, `scripts/ct-benchmark.py` | Run skill behaviour evals through separate adapters, and summarise repeated cohorts. `install.sh` does not copy them. |
| `skills/ct-evaluate/SKILL.md` | Writes the per-flow report and verdict after the flows have run. |
| `skills/ct-ready-check/SKILL.md` | Quick check by the session that built a change, before it says "done". |

## Protect

Protect keeps approved expectations, reviewed tests and secrets from silent change or leaks.

| File | What it does |
|---|---|
| `scripts/ct-approve.py` | Records who approved case expectations or the plan, and pins a hash that `ct-check.py` compares on every run. |
| `scripts/ct-guard.py` | Lists protected paths changed relative to a trusted base revision. |
| `scripts/ct_core.py` (`redact`) | Redacts credential-like keys and values in receipts and exports. |
| `scripts/ct.py export` | Writes a redacted copy of a text or JSON file to a new path. Binary files are refused. |
| `scripts/ct-install.py`, `install.sh` | Validate instruction markers, back up replaced files and roll back on error. |
| `skills/ct-security/SKILL.md` | Tests what each user, key and agent can do that it must not. |

## Report

| File | What it does |
|---|---|
| `scripts/ct-dashboard.py` | Writes one static HTML page with the verdict, flow status, bugs and linked evidence. No JavaScript, no network. |
| `scripts/ct-mcp.py` | Read-only MCP server exposing audit state (verdict, next flows, last receipt) as tools. |
| `scripts/ct.py` (`status`, `resume`, `recheck`) | Prints audit state, optionally saving a summary or comparing with an earlier one. |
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
   and evidence to `CT_EVIDENCE_DIR`. A timeout kills the process group. No
   usable assertions makes the run a recorded failure.
3. **Receipt.** `result.json` is written under `runs/<run-id>/evidence/<attempt>/`.
   It holds the flow, test and product hashes, the command, exit code,
   assertions, artifact hashes and `evidence_source: executed`. Without
   `--update` the registry is unchanged.
4. **Registry update.** With `--update`, `save_result_in_place` writes the status and
   `last_run` under a lock. It refuses if `flows.yaml` changed during the run.
5. **Gate.** `ct-check.py` re-reads every receipt (`evidence_errors`) and reports
   drift. It then applies the verdict rules. Errors give CANNOT TELL. Open or
   `wont_fix` critical/high bugs block READY. A failing P0 flow gives NOT READY.
   READY also needs every flow run, coverage checks passed, P0 expectations and
   the plan approved, and no agent-reported passes unless
   `--accept-agent-reported` is given.

Agent-reported evidence replaces step 2: `ct.py record` writes a receipt with
`evidence_source: agent_reported` and runs nothing. Steps 3 to 5 still apply,
and a pass needs a captured image or video inside the run folder.

`ct-check.py` exits 1 for invalid data, and 2 under `--require-ready` when the
data is valid but the verdict is not READY. Exit 0 without the flag means the
data validated, not that the product is ready.

## Where state lives

| Path | Contents |
|---|---|
| `.clickthrough/flows.yaml`, `coverage.yaml`, `bugs.yaml` | Registry (targets, `run:` block, flow status), coverage checks, bug register. |
| `.clickthrough/cases/<id>.yaml`, `.clickthrough/approvals.yaml` | Case cards, and the pins written by `ct-approve.py`. |
| `.clickthrough/inventory.json` | Output of `ct-inventory.py`. |
| `.clickthrough/runs/<run-id>/` | `run.json`, `decisions.md`, `raw/`, `evidence/<attempt>/` (receipts and captures). `runs/CURRENT` points to the latest run. |
| `.clickthrough/runs/dashboard.html`, `runs/<run-id>/summary.json` | Dashboard, and a summary saved with `ct.py status --save`. |
| `.clickthrough/runs/hook-state.json`, `runs/env/<target>.json` | Stop-hook state and `ct-env` process records. |
| `.clickthrough/proof/<bug-id>/`, `.clickthrough/complaints/`, `.clickthrough/next.md` | Bug recordings, complaint records and the note for a long audit. |
| `.clickthrough/bin/`, `.clickthrough/templates/`, `.clickthrough/guide.md` | Installed scripts, templates and guide. |
| `clickthrough-tests/` | Flow test files. |
| `.clickthrough-backups/` | Files the installer replaced. |

`install.sh` adds Git ignore rules for `runs/`, `proof/`, `complaints/`,
`.clickthrough-backups/`, the installer lock and `clickthrough-tests/.results/`.

## Trust boundaries stated in the code and docs

- **Executed versus agent-reported.** Every receipt carries `evidence_source`.
  Receipts without the label are read as executed (`scripts/ct_record.py`,
  `docs/native-evidence.md`).
- **Drift, not truth.** Receipts bind results to hashes of the product, the test,
  the flow expectations and the artifacts. They "detect drift and missing
  evidence; they cannot certify the truth of assertions" (`docs/runner.md`).
  The commit is recorded for reference only; content hashes decide staleness.
  Git-ignored runtime data is outside `product_sha256` (`scripts/ct_core.py`).
- **Local is a label.** "A local hostname is not proof of local data"
  (`scripts/ct_core.py`). Target checks are procedural guards, not network
  isolation. Local mode runs project code with no OS network isolation
  (`docs/runner.md`, `scripts/ct_quick.py`).
- **Approvals are text.** `ct-approve.py --by` requires a non-empty string and
  records it as given. It does not check who the name refers to. The pin makes
  later edits visible.
- **Reviews and seals are self-reported or hashes.** `ct-review.py` records the
  packet hash and the reviewer's self-reported harness, model and fresh-session
  flag. It cannot prove a separate session (`docs/fresh-review.md`). Its "seal"
  is a list of SHA-256 hashes, not a signature, and a deleted review file is not
  detected.
- **Guard needs a trusted base.** `ct-guard.py` compares against `--base`. Run it
  from a trusted checkout (`docs/approved-rules.md`).
- **No authentication on the MCP server.** `ct-mcp.py` has no network listener and
  no authentication. Anyone who can start it can read what the CLI shows
  (`docs/mcp.md`).
- **Doubles prove call shape only.** `ct-double.py` shows the product calls a
  service correctly, not that the real service behaves the same.
- **Redaction is best effort** (`docs/runner.md`). Review exports before sharing.

## Running the tests

From the pack root:

```bash
python3 -m unittest discover -s tests
```

`scripts/verify` runs the CI checks (shell syntax, skill frontmatter, unit tests,
an installer smoke test, and lint if `ruff` is installed). A skipped step is
reported as skipped, not passed.
