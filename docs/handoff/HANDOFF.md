# Handoff: state of Clickthrough work (2026-12-19)

Read this first if you are a new session picking up the work. Everything below is on GitHub.

## Rules the owner set (still in force)

- **Testing:** GitHub Actions is turned off for this repo. Before merging any Clickthrough PR, run the full CI set locally: `scripts/verify` in Docker on Python 3.11, 3.12, 3.13, 3.14 and 3.15-rc (images from `mirror.gcr.io/library/python`; Docker Hub rate-limits), plus the demo (`examples/*/verify_demo.py`, local and `CT_DEMO_MODE=docker`). Then merge directly, without waiting for GitHub CI.
- **Test prefix:** `env -u NODE_OPTIONS -u NODE_PATH -u JAVA_TOOL_OPTIONS -u _JAVA_OPTIONS CT_LOADED=1 scripts/verify --jobs 3`
- **Never** weaken, skip or quarantine a test to get green. A failure that repeats on a lone rerun is real. Known load flakes that pass on a lone rerun: `test_ct_install` SIGTERM, `test_ct_inventory` timeout, `test_ct_parallel*`, `test_ct_parallel_supersede`.
- **Never** tag a release or publish to PyPI/npm without the owner's go-ahead.
- **Licensing:** Clickthrough is MIT. Never copy AGPL code (for example the Proofline session recorder): ideas and export formats only.
- **Scope:** no login, accounts or API keys (deferred commercial scope).
- **Branches:** name them `feature/<topic>` (CLAUDE.md).
- **Fake secrets in tests:** build them by string concatenation at runtime. GitHub push protection blocks literal token-shaped strings, such as Slack tokens or Slack webhook URLs.
- **Merging:** GitHub can merge a stale head. Merge with `-f sha=<tested sha>` and confirm `main`'s tree equals the tested tree.

## Merged into main (f3b40b3)

| PR | What |
|---|---|
| #16 | v2.0.0 integration: runner, receipts, outcome probes, readiness gate |
| #20 | Parallel test barrier |
| #19 | macOS fixes |
| #17 | Package (`pip install clickthrough`, `clickthrough init`, uvx) |
| #18 | One MCP server for Claude Code, Codex and Cursor (`clickthrough mcp`) |
| #21 | v2.1 extras: API from traffic, recorder import, video, live checks |
| #22 | v2.0 fixes: inventory scanner_sha256, visual, N2, N5, N01, N6 |

## Open: v2.2 (draft PR #23, branch `feature/v22-discovery-graph`, head 0370b38)

Contents: the product graph, incremental discovery, evidence ingestion, compact queries (one MCP `graph` tool), failure diagnosis, cross-session memory, token/time accounting, and the graph view.

- **Tests:** Docker on Python 3.11–3.15 passed, 3,313 tests each, 0 failures. Mergeable, no conflict.
- **Local benchmarks** (token figures are chars/4 estimates):
  - Session resume: −98%
  - Roles: −90%
  - Repeat discovery: −77%
  - Diagnosis: −68%
  - Small change: −67%
  - Full cycle: −40%
  - First discovery: about the same
  - 0 false READY
  - Affected-flow recall 1.0 (ct-affected missed 14 must-run flows)
- **Weak:** impact precision is low (a background job selects all flows); shared-code, new-feature and rename savings are under 50%.
- **Waiting on the owner:**
  - Budget for the live A/B cohorts. Minimal plan: 54 sessions, $108 at a $2 cap per session. Harness: `experiment/run-cohort.py --revisions A B --plan minimal --dry-run`.
  - Whether to merge before or after the live numbers. Recommended: after.
- **Full specification and evidence:** `docs/handoff/v22-evidence/`. Start with SPEC.md (the owner's spec), PROGRESS.md (all stages), BENCHMARKS-final.md and bench-stage9.json. BRIEF.md has the rules given to stage agents. Local paths are replaced by `<scratch>`/`<clone>`.

## Unfinished: raw text left out of shareable output (the last v2.0.0 blocker)

- **Owner's decision:** shareable output (export, capture timeline, GitHub issue) is default-deny for raw text. It holds structured safe facts only. Raw text is included only with `--include-raw`, and even then it is redacted.
- **Branch:** `release/export-default-deny`. It merges `m1/export-final`, `v21/x-capture-timeline` and `v21/x-github-issue` onto 4f57725, plus WIP commit 07d110c with 14 files from a stopped helper. That WIP is untested and unfinished.
- **Why default-deny:** pattern-based redaction leaked after 3 rounds. The leaked shapes were:
  - joined `--opt="multi word"`
  - `password's`
  - rawHeaders lists longer than 2
  - `X-Auth: Basic ...`
  - JS assignments
  - URLs and JSON nested inside JSON strings
  - console text
  - HTML data-* attributes
  - NAME=value
  - encoded observed values
  - `curl -u`
  - `DB_PASS=`
- **Plan:** one shared ct_core helper for the safe view and `--include-raw`, used by all three features. Add tests for every leak shape above, built with concatenated fake values, then an adversarial pass. Then merge main into the branch, run local CI and merge.
- **Push status:** if `release/export-default-deny` and the `m1/export-*` branches are missing on GitHub, push protection blocked a fake Slack webhook in `tests/test_ct_export.py` (commits 9129da9 and 8b8df6a). The owner must allow it at the unblock URL GitHub prints, or the test must build the URL by concatenation in new commits.

## Other branches (backups, not for merging as-is)

- `m1/export-privacy`, `phase1/T2-export-leaks`: earlier export rounds.
- `v21/x-capture-timeline`, `v21/x-github-issue`: the v2.1 extras, folded into export-default-deny.
- `step2/*` (Dec 11): early repair versions, most likely superseded. Compare with main before deleting.

## Left to do (priority order)

1. Finish raw-text default-deny, then release v2.0.0. The release needs the owner's go-ahead.
2. Live A/B cohorts for v2.2 (needs budget), then merge #23.
3. Phase 2: run on 5 real projects chosen by the owner, with zero false READY.
4. Live Codex and Cursor sessions with the MCP server. These need the owner's logins.
5. v2.2 improvements: impact precision, a background-job rule that misses nothing, a browser test tier for the graph view, layout on big graphs.
6. Investigate a rare `test_ct_install` SIGTERM hang under load.
7. Fresh held-out change sets. reply-email-setting and autoclose-last-activity are now dev sets for graph impact.
