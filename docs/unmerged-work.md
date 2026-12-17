# Unmerged work at the 2026-12-12 baseline

The 2026-12-12 baseline (tag `baseline-2026-12-12` on `main`) took in every
completed branch that was ready. The work below was left out on purpose and is
kept on its branch. Nothing here was deleted. Every branch listed is on
`origin`.

## Deferred: benchmark work

| Branch | What it holds | Why it is not on main |
|---|---|---|
| `feature/benchmark-validation` | Benchmark tooling: five sample projects with answer keys and revision ladders, cohort checks, and storage of every run in self-hosted Langfuse (78 commits). | Benchmark work is deferred until the baseline is stable, and no run may start before Langfuse is set up. |
| `feature/bench-helpline-kinds`, `bench-longitudinal`, `bench-measurement`, `bench-sample-ai`, `bench-sample-api`, `bench-sample-cli`, `bench-tasklet-ladder`, `bench-validation` | The pieces that `feature/benchmark-validation` merged. | They are contained in `feature/benchmark-validation`. |

The pilot cohort that is already on main (`docs/benchmark-results.md`) is
labelled preliminary.

## New features held by the freeze

| Branch | What it holds | Why it is not on main |
|---|---|---|
| `feature/traffic-archive` | A daily workflow that archives GitHub clone and view counts beyond GitHub's 14-day window, with tests. | It is a new feature. Its one commit is also authored as "Claude", not as the project's commit identity, so it needs re-committing before any merge. |
| `codex/readme-refresh` | A README rewrite with diagrams and new `docs/README.md`, `docs/installation.md` and `docs/audit-workflow.md`. | It was written against the old main and conflicts with README changes in the baseline. It should be redone on top of the baseline. |

## Superseded

| Branch | What it holds | Why it is not on main |
|---|---|---|
| `feature/agent-integrations` | A first version of the Cursor and Codex integrations, far behind the 2026-12-12 baseline. | The integrations landed in another form through `feature/cursor-codex`. |
| `feature/gate-integration` tip `5b63032` | A second merge of `feature/gate-final` into `feature/integration-final`. | It merges an older `feature/gate-final` that lacks the fix refusing a wrapper whose path is a folder, `.` or a missing file. The baseline has the newer `feature/gate-final` through `feature/trial-merge` and a later merge. |
| `claude/gate-integration-47f330` | A copy of an earlier `feature/gate-integration` state. | All of its commits are in the baseline. |

## Unfinished work saved for review

Earlier sessions left edits uncommitted in their worktrees. Each set was saved
as one "Capture ... progress for review" commit on a `codex/review-*` branch.
Five were complete bug fixes and are in the baseline as their own commits:
`gate-integration`, `sweepfix-ci-guard`, `sweepfix-install-setup`,
`sweepfix-requirements` and `sweepfix-risk-budget`. The other eight stay on
their branches:

| Branch | What it holds | State |
|---|---|---|
| `codex/review-gate-final-20261210` | A "fix its line endings" reason for an adopted shell wrapper checked out with CRLF or without a final newline. The installer also writes `clickthrough-tests/.gitattributes`. | The installer writing a new file into a user's test folder changes their helper hash, which is a behaviour change to decide on first. |
| `codex/review-closeout-discover-20261210` | A PEP 668 venv hint in doctor and installer advice, new inventory scan-limit notes, and `--branch main` in the install fix. | Changes advice and inventory output, so recorded inventory reviews can go stale. No changelog entry. |
| `codex/review-closeout-isolation-20261210` | `ct.py run` kills whatever is left in the test's process group after a normal exit. | New behaviour: background processes a test starts get killed. |
| `codex/review-closeout-memory-20261210` | An empty `reset_check` counts as not declared. | Superseded by the `sweepfix-install-setup` fix in the baseline. |
| `codex/review-sweepfix-integrations-20261210` | Tests only: a visual baseline path in another letter case must be refused, and a damaged baseline index must be invalid input. | Incomplete. The tests fail because the fixes were never written. The bugs they show are real. |
| `codex/review-sweepfix-inventory-20261210` | The JavaScript comment blanker steps over regex literals. | Incomplete. Its own test for an unterminated comment fails. |
| `codex/review-sweepfix-signals-quick-20261210` | Tests that interrupting the quick check stops the app server it started. | Incomplete. The tests fail and can leave a server running. The bug looks real and is not fixed. |
| `codex/review-sweepfix-watch-isolate-20261210` | `ct-watch` names changed files outside Git. The macOS sandbox profile denies reading other processes' environments. | Mixed. The watch part looks like a bug fix that could be split out. The sandbox part conflicts with `docs/isolation.md` and can refuse runs on other macOS versions. |

## Other branches

- `codex/review-progress-20261210`: a branch review handoff and a capability
  backlog for reassessment. These are planning documents, not product code.
- `codex/review-website-v1-20261210` to `codex/review-website-v6-20261210`:
  six prototype versions of the project website. The website has its own
  repository.
- `feature/gate-final`, `feature/sweepfix-*`, `feature/closeout-*`,
  `feature/trial-merge`, `feature/integration-final` and the other branches
  merged into the baseline are kept as they are.

## Hosted CI checks not reproduced locally

GitHub Actions minutes were exhausted, so the baseline was verified on one
macOS machine (Apple silicon) and in Linux containers. The workflows and how
closely each was reproduced:

- **`pack tests`, Python 3.11 and 3.15, ubuntu-latest and macos-latest.**
  - `scripts/verify` was run with `CI=true`: shell syntax, frontmatter, unit
    tests, installer smoke test and lint (ruff 0.17.6).
  - Linux: Docker `python:3.11` and `python:3.15` (3.15.3), as a non-root user
    named `runner` with `--init`, like the hosted runner. These are Debian
    images, not Ubuntu. Without an init process, killed test processes stay as
    zombies and the process-stopping tests time out. With a home folder other
    than `/home/runner`, one export test can fail too (see below).
  - macOS: Python 3.11.16 from uv. The only macOS Python 3.15 available was
    3.15.0rc1, while the hosted runner used 3.15.2.
- **`pack tests`, protected-paths job.** It runs only on pull requests and
  needs a pull request's base commit, so it was not reproduced. The baseline
  changes protected paths (`tests/`, `.github/workflows`), so the
  independent review stood in for it.
- **`browser evidence demo`.** Run in `mcr.microsoft.com/playwright/python:v1.58.0-noble`
  with Python 3.13 from uv, and on macOS. The Docker-mode steps ran on macOS
  only, with the sandbox image built from `sandbox/Dockerfile` as the workflow
  builds it; Docker-in-Docker on Linux was not reproduced.
- **`benchmark answer keys`.** Run in `mcr.microsoft.com/playwright:v1.58.0-noble`
  (Ubuntu 24.04, Node 24.13) with Playwright's own Chromium.
- **`behavior evaluations`.** Not run. It is manual or scheduled, needs
  repository variables and an API key, and makes paid model calls.

### A gap found while reproducing CI

`ct.py export --from-browser-run` hides local paths, but a path inside the
running user's own home folder whose file name has a space is shown as
`<home>/out/Final Report.pdf`, keeping the folder and file name. The test
`test_long_spaced_names_spaced_file_names_and_paths_after_an_option_are_not_shared`
uses `/home/ci/...` as its example, so it fails only where the home folder is
`/home/ci`. It fails the same way on the commit before the baseline, so the
baseline did not cause it; it is left for a separate fix.
