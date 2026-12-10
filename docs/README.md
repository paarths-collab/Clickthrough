# Clickthrough documentation

[Project overview](../README.md) · [Changelog](../CHANGELOG.md)

## Start here

| Goal | Guide |
|---|---|
| Install for your agent, upgrade or migrate | [Installation](installation.md) |
| Map and audit a product with an agent | [Audit workflow](audit-workflow.md) |
| Run your first configured browser journey | [Browser quickstart](quickstart.md) |
| Explore the three browser demos | [Demos](demos.md) |
| Understand receipts, commands and release verdicts | [Runner reference](runner.md) |

## Set up a trustworthy audit

- [Approve expectations and scope](approved-rules.md).
- [Choose applicable check categories](applicability.md) and [check requirements coverage](requirements-check.md).
- [Prepare a local environment](environments.md) and [simulate outside services](service-doubles.md).
- [Reuse existing tests](existing-tests.md) or [record an agent's own walkthrough](native-evidence.md).
- [Review evidence independently](fresh-review.md) and [check that tests detect faults](test-the-tests.md).

## Tool catalog

Each is a separate script installed into `.clickthrough/bin/`.

| Need | Tool | Guide |
|---|---|---|
| A person approves expectations and the plan (`cases`, `plan`), a changed test after a recorded failure (`test FLOW...` or `test --all-changed`), the inventory review (`inventory`); `list` shows what was agreed | `ct-approve.py` | [approved rules](approved-rules.md) |
| Record a walk the agent did by hand, labelled as agent-reported | `ct.py record` | [native evidence](native-evidence.md) |
| Start, reset and stop a declared local environment | `ct-env.py` | [environments](environments.md) |
| Offline, failed, dropped and slow requests; accessibility | quick-check steps | [quickstart](quickstart.md) |
| Re-run a flow to tell stable from flaky | `ct-repeat.py` | [flaky detection](flaky.md) |
| Pick the flows to run first after a change (the gate still requires every flow rerun on the changed product) | `ct-affected.py` | [change-aware selection](change-aware.md) |
| Plant listed faults and see which tests notice | `ct-mutate.py` | [test the tests](test-the-tests.md) |
| Cover pairs of options with few cases | `ct-pairs.py` | [pairwise](pairwise.md) |
| Hand a sealed packet to a separate reviewer session | `ct-review.py` | [fresh review](fresh-review.md) |
| Static HTML view of the audit | `ct-dashboard.py` | [dashboard](dashboard.md) |
| Read-only audit state for MCP clients | `ct-mcp.py` | [MCP server](mcp.md) (`install.sh … --with-mcp`) |
| Optional Claude Code Stop hook (`install.sh … --with-hook`) and SessionStart note | `ct-hook.py` | [hooks](hooks.md) |
| Gaps and mechanical conflicts between requirements and flows | `ct-intent.py` | [requirements check](requirements-check.md) |
| Per-flow pass and fail history; whether a fix is on record | `ct-history.py` | [history](history.md) |
| Check what an AI agent inside the product did, from a recorded trace | `ct-trace.py` | [AI checks](ai-checks.md) |
| Run several flows at once without losing results | `ct-parallel.py` | [parallel runs](parallel.md) |
| Select, run and gate the flows a change affects in one command (a change check: READY still needs every flow rerun) | `ct-parallel.py --affected-since REF --new-run --gate` | [parallel runs](parallel.md) |
| Verdict on the pull request: summary, annotations, JUnit | `ct-summary.py` | [pull requests](pull-requests.md) |
| Run every local flow with one command: CI, your own machine, a pre-push hook | `ct-run-all.py` | [GitHub checks](github-checks.md) |
| Post the verdict to a commit or pull request from any machine, no Actions needed | `ct-github.py` | [GitHub checks](github-checks.md) |
| Which check categories apply to this repository, with the evidence | `ct-applicable.py` | [applicability](applicability.md) |
| Use tests you already have as flow evidence | `ct-adopt.py` | [existing tests](existing-tests.md) |
| Compare screenshots with baselines a person approved | `ct-visual.py` | [visual checks](visual-checks.md) |
| Three runnable browser demos | `examples/` | [demos](demos.md) |
| The runner itself checks saved data and side effects | `probes` in a flow | [outcome checks](outcome-checks.md) |
| Several users in one journey, denial checks, browser clock | quick-check steps | [multi-user and time](multi-user.md) |
| Remove old run folders that nothing references | `ct-prune.py` | [retention](retention.md) |

## Integrate and contribute

- [Pull requests and CI](pull-requests.md), [GitHub checks](github-checks.md), [agent hooks](hooks.md) and [read-only MCP](mcp.md).
- [Architecture, trust boundaries and contributor checks](architecture.md).
- [Behavioral evaluations and benchmarks](evaluations.md). The recorded hard-demo baseline and treatment both found 25/25 planted issues; the treatment added a reusable flow/test record at higher initial cost. These exploratory runs do not establish a detection improvement.
- Demo projects: [sample app](../sample-app/) (10 planted bugs) and [hard sample app](../sample-app-hard/) (25 planted bugs).

The [skills directory](../skills/) contains the agent instructions; the
[full guide](../templates/guide.md) is installed as `.clickthrough/guide.md`.
