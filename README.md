# Clickthrough

**Help your coding agent check whether the product actually works for its users.**

Clickthrough is a skill pack and local toolkit for Claude Code, Codex and Cursor.
It guides an agent through mapping user journeys, testing the running product,
and reporting what passed, what broke, and what it could not verify—with evidence.

[Get started](#get-started) · [Try a browser demo](docs/quickstart.md) · [Documentation](docs/README.md) · [Changelog](CHANGELOG.md)

## How it works

```mermaid
flowchart LR
    Map["Map pages, endpoints, commands and jobs"] --> Plan["Define journeys and expected outcomes"]
    Plan --> Review["Person reviews expectations and scope"]
    Review --> Run["Agent tests the running product"]
    Run --> Evidence["Save results and evidence"]
    Evidence --> Verdict["Report readiness and gaps"]
```

Use it for a release audit, a feature check, or reproducing a user complaint.
The audit skills work across web, API, CLI, mobile, desktop and firmware projects;
your agent needs suitable tools and access to exercise each product. The bundled
configured browser runner uses Playwright and Chromium.

## Choose your starting point

| You want to… | Start here |
|---|---|
| See a working example before installing | [Browser demo](docs/quickstart.md): three planted failures, then the same checks against the corrected app |
| Audit your own product with an agent | [Install and ask](#get-started) below |
| Run specific browser journeys | [Configure a browser check](docs/quickstart.md#configure-your-application) |
| Bring an existing test suite | [Use existing tests as flow evidence](docs/existing-tests.md) |
| Add a readiness check to CI | [Pull requests and CI](docs/pull-requests.md) |

A passing browser check covers its configured journeys. It is **not a full
release verdict**.

## Get started

### 1. Install in your project

You need **Git, Bash and Python 3.11+**, plus an agent that can run your app.
Run this from the root of the project you want to test. It clones the pack's
`main` branch into a fresh temporary directory and installs support for all
three agents:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install 'PyYAML>=6,<7'
ct_pack_dir="$(mktemp -d)"
git clone --depth 1 --branch main https://github.com/paarths-collab/Clickthrough.git "$ct_pack_dir"
bash "$ct_pack_dir/install.sh" both .
python3 .clickthrough/bin/ct.py doctor
```

If your project already has a Python environment, activate it and skip creating
`.venv`. Use the same environment for subsequent commands. `doctor` reports
missing requirements and the next step; browser dependencies are optional until
you use the [browser runner](docs/quickstart.md).

The installer adds skills, agent instructions and the `.clickthrough/` toolkit.
It preserves audit records and backs up replaced files. Review the changes and
commit the shared setup when you want teammates to use it. See
[installation options, plugins and upgrades](docs/installation.md).

<details>
<summary>Prefer the Claude Code plugin?</summary>

```text
/plugin marketplace add paarths-collab/Clickthrough
/plugin install clickthrough@clickthrough
```

Claude Code v2.1.275 or later also supports the one-step command
`/plugin install clickthrough --marketplace paarths-collab/Clickthrough`.
See [plugin setup](docs/installation.md#claude-code-plugin) for project setup
and team installation.

</details>

### 2. Ask your agent to audit

Start a fresh agent session in your project, then paste:

```text
Is this project ready for real users? Use ct-run. auto.
Audit only: do not change product code. Use local or test data only.
Put missing access, credentials and setup questions in the tester kit.
```

In Claude Code, the short command is `/ct-run auto`; `/ct-run` pauses for review
after mapping and listing flows. With the plugin, use `/clickthrough:ct-run`.
Before a building session says “done”, ask it to run `/ct-ready-check`.

For a large project, [discover first, then test](docs/audit-workflow.md).
By default, a small or unspecified budget stops after mapping to show the scope.
Set `CT_BUDGET` to `small`, `medium`, `large` or `metered` to guide the work;
metered use asks for a spending cap first. Plan and expectation approvals still
come from a person.

### 3. Read the evidence and next steps

From your project root:

```bash
python3 .clickthrough/bin/ct.py status
python3 .clickthrough/bin/ct.py resume
python3 .clickthrough/bin/ct-check.py --json --require-ready
```

`status` shows progress, `resume` identifies unfinished or stale work, and the
last command checks the recorded evidence. **The gate does not run tests.**
See the [audit workflow](docs/audit-workflow.md) for reports, reruns and fixes.

## What you get

```mermaid
flowchart TD
    Audit["Product audit"] --> Registry["Flow map, cases and bug register"]
    Audit --> Runs["Run receipts and captured evidence"]
    Registry --> Gate["Release gate"]
    Runs --> Gate
    Gate --> Result["READY / NOT READY / CANNOT TELL"]
    Runs --> Report["Reports and evidence for review"]
```

| Result | Meaning |
|---|---|
| **READY** | The recorded audit meets the gate's coverage, approval and evidence requirements. Read any qualifications printed with the verdict. |
| **NOT READY** | Executed evidence shows a blocking failure, such as a failed P0 flow or an unresolved critical/high bug. |
| **CANNOT TELL** | Evidence, coverage or approvals are missing, stale or insufficient. The output explains what to resolve. |

Raw runs and bug recordings stay private and Git-ignored. Review and sanitize
exports before sharing them. Hashes detect changed or missing evidence; they do
not prove assertions are truthful or tests are strong. A weakened test can pass
after a rerun. Use [protected tests and approvals](docs/approved-rules.md),
[independent review](docs/fresh-review.md) and [test-the-tests checks](docs/test-the-tests.md)
where needed. After a product change, [change-aware selection](docs/change-aware.md)
helps order testing; the gate still requires every flow rerun on the changed product.

<details>
<summary>Recording a person's approvals</summary>

`ct-approve.py` records agreed expectations (`cases`) and scope (`plan`), a
changed test after a recorded failure (`test FLOW...` or `test --all-changed`),
and the inventory review (`inventory`). Its `list` command shows what was agreed.
These commands record a person's decision; they do not replace review.
See [approved rules](docs/approved-rules.md) for instructions.

</details>

See [trust boundaries](docs/architecture.md#trust-boundaries-stated-in-the-code-and-docs).

## Useful requests

| Ask your agent to… | Skill |
|---|---|
| Audit readiness across the product | `ct-run` |
| Check its work before saying “done” | `ct-ready-check` |
| Cover the cases of one feature or workflow | `ct-cases` |
| Check permissions across users, roles and keys | `ct-security` |
| Investigate software issues in the code | `ct-code` |
| Reproduce a user complaint | `ct-repro` |
| Fix a failure and prove the fix with a run | `ct-fix` |
| Prepare a disposable test environment | `ct-env` |

Find the full tool catalog in the [documentation index](docs/README.md).

## Learn more

- [Runnable demos](docs/demos.md): browser journeys with planted defects.
- [Evaluations and benchmarks](docs/evaluations.md): methods, results and limitations. The recorded hard-demo baseline and treatment both found 25/25 planted issues; those exploratory runs do not establish a detection improvement.
- [Architecture and contributor checks](docs/architecture.md): how the toolkit works and how to verify changes.
- [MIT license](LICENSE).
