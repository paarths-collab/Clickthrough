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
`ct-prune.py` keeps runs that review records, the history ledger or the run
marker depend on; `--include-reviewed` and `--no-history` lift two of those.
Skills and the guide now name the tools, and a test checks every script, doc
and subcommand they reference.

The installer recovers from a stale lock, follows a symlinked rules file inside
the project, rewrites old test paths during migration, and stops when both old
and new audit folders exist.

Development: `scripts/verify` runs lint and tests; CI calls it and reports changes
to protected paths.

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
