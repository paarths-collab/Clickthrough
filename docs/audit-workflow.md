# Your first product audit

[Documentation](README.md) · [Installation](installation.md)

An audit maps the product, agrees what should happen, runs the journeys, and
reports the evidence. Start in a fresh agent session with the pack installed.
A browser quick check is a separate, scoped workflow: see [quickstart](quickstart.md).

## Discover first, then test

For a large product, use the two prompts below. The discovery step lets you
review scope before spending time on execution. These prompts authorize local
test setup and downloads; adjust them to your project's constraints.

*Step 1, discover everything* (stops when the map is done):

```
Discover every user flow and workflow in this project. Use ct-run discover. auto. Map every page, endpoint, tool and job, and write a workflow card for every goal. Do not test yet.

You may build a local test copy of the product and download the tools it needs (database, auth server, browser), pinned by version. Run only against local or test data; never write to a remote or production database. Put what you need from me in the tester kit.
```

*Step 2, test everything* (new session; repeat until the report says every flow is tested):

```
Test the user-flow map. Use ct-run continue. auto. Audit only: do not change product code.

You may build a local test copy of the product and download the tools it needs, pinned by version, and use service doubles for outside services. Run only against local or test data; never write to a remote or production database. Put what you need from me in the tester kit.
```

## Review the plan

Before accepting a release verdict, review the journeys, priorities and expected
outcomes. A person approves the plan and P0 expectations; the agent records
that approval with `ct-approve.py`. Missing approvals block READY.
See [approved rules](approved-rules.md) for the exact requirements.

## Budget the work

Set `CT_BUDGET` in the agent session's environment to `small`, `medium`, `large`
or `metered`. Small or unspecified budgets map first and stop to show the size
of the job. Metered use asks for a spending cap. The installed
`.clickthrough/guide.md` contains the plan-to-budget table and full instructions;
the source is the [pack guide](../templates/guide.md).

## Find your results

| Path in your project | What to look for |
|---|---|
| `.clickthrough/flows.yaml` | The flow map and each flow's status |
| `.clickthrough/cases/` | Cases and expected outcomes |
| `.clickthrough/bugs.yaml` | Recorded bugs and their status |
| `.clickthrough/runs/` | Run records, receipts and captured evidence |
| `.clickthrough/proof/` | Bug recordings and transcripts |
| `.clickthrough/next.md` | Handoff note for continuing a long audit |
| `clickthrough-tests/` | Reusable flow tests |

Use the [dashboard](dashboard.md) to browse the audit. Configured browser checks
also write `report.html` in their output folder; see [quickstart](quickstart.md).
Keep raw captures private and review sanitized exports before sharing.

## Continue, fix and recheck

From the product root, with the Python environment active:

```bash
python3 .clickthrough/bin/ct.py status
python3 .clickthrough/bin/ct.py resume
python3 .clickthrough/bin/ct-check.py --json --require-ready
```

`resume` lists unfinished work and passes whose evidence cannot be trusted.
Ask the agent to use `ct-run continue` to keep auditing. When you want product
changes, ask for `ct-fix`: fixes need a real run proving the outcome.
A product change can make earlier evidence stale. Change-aware selection helps
order the work; a full READY verdict still needs all flows rerun on the changed
product. See [change-aware selection](change-aware.md) and [the runner](runner.md).

The gate reads records and executes nothing. `--require-ready` makes a valid
but non-READY audit exit nonzero; without it, exit zero only means the data
validated. Read the verdict and its reasons, not just a successful shell command.
For automated execution, see [run all flows and publish checks](github-checks.md).

## Understand the limits

Executed tests and agent-reported walks are labelled separately. A trace of
code is not an executed flow, and a service double proves only the simulated
interaction. Missing tools, credentials or access should remain explicit gaps.
See [native evidence](native-evidence.md), [service doubles](service-doubles.md)
and [trust boundaries](architecture.md#trust-boundaries-stated-in-the-code-and-docs).
