<div align="center">

# Clickthrough

**Verify that the user journeys you care about actually work before you ship, with evidence from the current version of your application.**

A skill pack for AI coding agents: you list the journeys that matter and
confirm the list, the agent writes one real test per journey against the
running app and reports each journey with evidence. An optional local engine
adds a gate that checks that evidence against the current version.

Early preview · web apps · Claude Code · Python 3.11+ for the engine

</div>

---

## v1: skills only

Five skills and nothing else: `ct-run` (the procedure), `ct-flows`,
`ct-test`, `ct-ready-check` and `ct-fix`. No scripts, hooks, rules file or
build step are installed. Claude Code uses what is already there (your
project's own commands, git, and Playwright or your end-to-end framework)
to learn the app and its journeys, start it with your existing dev setup,
run a browser test per journey, check what was saved, collect evidence and
say what it could not verify. It is for web apps, checked by an agent in
Claude Code.

**1. Install** into your project. The installer runs with `python3` (3.9 or
newer) and needs nothing else:

```bash
git clone --depth 1 --branch main https://github.com/paarths-collab/Clickthrough.git /tmp/clickthrough
bash /tmp/clickthrough/install.sh claude . --skills-only
```

**2. Ask**, in a new session (not the one that built the product):

```
Check that the user journeys I care about work. Use ct-run.
```

The agent asks which journeys matter, writes them to
`.clickthrough/flows.yaml` and asks you to confirm the list. Then it starts
the app from your working tree, writes one test per journey in
`clickthrough-tests/` and runs them. Before it starts the app, it checks
that the app's database, auth, storage, email and payment services are
local or a test instance you named; otherwise it asks you (with
`/ct-run auto`, it runs no tests and says why). It asks before installing
Playwright (the browser download is hundreds of MB). `/ct-run auto` does
not stop for you; the report then says the list was not reviewed by a
person. No rules file is installed, so ask the session that built
something to run `ct-ready-check` before it says it is done. `ct-fix` fixes
failed journeys.

**Test accounts:** write them yourself in `clickthrough-tests/.env`, which
git ignores, with names such as `CT_P1_EMAIL` and `CT_P1_PASSWORD` for
persona P1. The agent reads only the variable names and never asks for
credentials in chat.

**What you get:** a folder per check, `.clickthrough/runs/<UTC time>/`,
with `report.md` and `evidence/` (for each journey: the Playwright trace,
screenshots, the saved data read back, the test command with its exit code,
and a copy of the test as it ran). Screens and traces can hold personal
data and what the tests typed, test passwords included, so the run folder
is kept out of git: do not share it. The report names the commit, the
uncommitted files and a fingerprint of their content, where the app's data
services point, and how the app was started and confirmed, and gives each
listed journey one result:

- `checked`: a test drove the running app through the journey and every
  expected result was seen, on screen and in what was saved;
- `failed`: an expected result was not seen; the report says what the user
  hits;
- `couldn't verify`: with the reason, for example the app did not start, a
  test account was missing, or the agent could not confirm which version of
  the app answered.

Journeys not on the list are not checked, and the report says so.

**What it cannot do:** skills alone cannot guarantee build identity (that
the app that answered was built from your current source), workflow
compliance (that the agent followed every step) or a trustworthy readiness
verdict. The results come from an agent following the skills; nothing
enforces the steps or stops the agent from claiming completion. The
evidence files are what support each result.

**Stricter mode:** `install.sh ... --v1`, in the next section, installs the
engine: the runner, the listed-flows gate, approvals by a person and an
optional Stop hook. Its five skills have the same names and replace these,
and it starts from the same journey list in `.clickthrough/flows.yaml`.

## Stricter option: the v1 preview engine

- **For:** web apps (browser or HTTP API), checked by an agent in Claude Code.
- **Five skills:** `ct-run` (the procedure), `ct-flows` (write the journeys),
  `ct-test` (one end-to-end test per journey, run through the runner),
  `ct-ready-check` (before a building session says "done") and `ct-fix`.
- **One verdict:** `ct-check.py --scope listed --require-ready`, the
  [listed-flows gate](docs/listed-flows.md). It answers for the listed
  journeys only:
  - `LISTED FLOWS READY (...)`: every listed P0 journey passed with a test
    run against a build of the current source, uncommitted changes included
    ([build provenance](docs/build-provenance.md)). It always adds
    "application coverage not checked": journeys nobody listed may be broken.
  - `NOT READY`: a listed P0 journey failed, or a confirmed critical/high bug
    is open.
  - `CANNOT TELL (<reason>)`: for example the list is not approved by a
    person, evidence is stale (the product, flow or test changed since the
    run), the app that answered is not shown to be a build of the current
    source, a journey is untested, or a test changed after its journey failed
    and no person has approved the change.
- **What it does not do:** discover every page and endpoint of your app,
  judge whether a test is strong enough, or stop an agent from claiming
  completion. The optional Stop hook reminds the agent once when evidence is
  stale or failing; it can be turned off or bypassed.

## v1 preview quick start

**1. Install** into your project (needs bash, git, and a `python3` that is
Python 3.11 or newer with PyYAML):

```bash
git clone --depth 1 --branch main https://github.com/paarths-collab/Clickthrough.git /tmp/clickthrough
bash /tmp/clickthrough/install.sh claude . --v1 --with-hook
```

`--v1` installs the five v1 skills, rules that point at the listed-flows
gate, and, with `--with-hook`, a Stop hook that runs that gate. All scripts
are installed, because they depend on each other. With `--v1` the installer
stops before changing anything when `python3` is older than 3.11 or has no
PyYAML, since the hook and the skills run `python3`. It backs up files it
replaces, never deletes anything and is safe to run again.

**2. Check** that the runner starts:

```bash
python3 .clickthrough/bin/ct.py doctor
```

**3. Ask**, in a new session (not the one that built the product):

```
/ct-run
```

The agent asks which journeys matter, writes them as flows, and asks you to
approve the list (`ct-approve.py plan --by "your name"`; it never approves for
you). Then it writes and runs a test per journey and quotes the gate's
verdict. `/ct-run auto` does not stop for you; the verdict then says the list
was not approved by a person.

## v1 preview requirements

bash, git and Python 3.11+ with PyYAML (`python3 -m pip install 'PyYAML>=6,<7'`).
Browser tests need a browser automation tool; the agent installs one as a dev
dependency inside `clickthrough-tests/` or uses your project's own.

Codex and Cursor install modes exist (`install.sh codex|cursor|both`), but the
v1 preview has been tested with Claude Code only, and the Stop hook is a
Claude Code feature.

## The full pack

Everything below describes the full pack. It is unchanged by the v1 preview and is what
`install.sh` installs without `--v1` or `--skills-only`: discovery of pages, endpoints and jobs, workflow cards,
coverage checks and the full gate, whose plain `READY` also requires the code map, every area
covered and the coverage checks. Its route discovery (`ct-inventory.py`) is heuristic and misses
routes in some frameworks; read its warnings.

## Why

Agents say "done" when the code looks right. Users find out it isn't.
**clickthrough** makes the agent stop reading code and start using the product:

1. **Map** everything a user can touch: pages, endpoints, commands, jobs.
2. **List** every flow, including every route to the same goal.
3. **Test** each flow against the running app, security included.
4. **Report** flow by flow, with proof: "tested 42 of 42, 3 broken, here's how".

## Try it and see the evidence

Run the [browser demo](docs/quickstart.md): three seeded failures, the same checks
against the corrected app, and a local HTML report with screenshots, video,
traces and before/after results. Then use `ct.py init` and `ct.py check` for your
own configured journeys. This is a scoped check, not a full release verdict.

## Quick start

**1. Install.** Ask your agent, from your project root:

```bash
git clone --depth 1 --branch main https://github.com/paarths-collab/Clickthrough.git /tmp/clickthrough && bash /tmp/clickthrough/install.sh both .
```

Commit what it adds and merge it into your default branch.
It preserves audit records, validates instruction markers, and backs up replaced files. It is safe to run again.

Or install the `clickthrough` command as a Python package (2.1 development
version, built from a clone; it is not on PyPI) and run `clickthrough init`,
which installs the same files through the same installer:

```bash
python3 -m pip wheel --no-deps -w /tmp/clickthrough/dist /tmp/clickthrough
pipx install /tmp/clickthrough/dist/clickthrough-2.1.0.dev0-py3-none-any.whl   # or: uv tool install, or pip in a virtual environment
clickthrough init both .
```

The wheel is written inside the clone, so nothing is added to your project.
`uvx --from /tmp/clickthrough/dist/clickthrough-2.1.0.dev0-py3-none-any.whl clickthrough mcp` runs the MCP server without
installing anything. Every tool is a subcommand (`clickthrough history`, `clickthrough check`);
see [the package](docs/package.md).

**2. Ask.** In a new session (not the one that built the product):

```
/ct-run auto
```

That is the Claude Code slash command; `/ct-run` alone stops for your review
after the map and the flow list. Before a building session says "done", it
runs `/ct-ready-check`. In other agents, or in words, ask: "Is this project
ready for real users? Use ct-run. auto"

For a large product, do it in two steps, so you see the whole map before
any testing starts.

On a small usage plan (or if you don't say), the agent does this by itself:
it maps everything first, stops, and tells you how big the job is. Set
`CT_BUDGET` (`small`, `medium`, `large` or `metered`) in the session's
environment to tell it your budget; the guide has a table mapping Claude,
ChatGPT/Codex and Cursor plans and seats to these sizes. On `metered`
(pay per use) it asks for a spending cap first. Every bug it reports comes
with proof in `.clickthrough/proof/`: a video and trace of the failing flow,
or a request and response transcript.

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

Prefer the Claude Code plugin? `/plugin install clickthrough --marketplace paarths-collab/Clickthrough`
(Claude Code v2.1.275 or later). On an older version use two steps:
`/plugin marketplace add paarths-collab/Clickthrough`, then
`/plugin install clickthrough@clickthrough`. The plugin is per person: cloud
sessions do not load it, so for a team use the install command above.
With the plugin the commands are also `/clickthrough:ct-run` and
`/clickthrough:ct-ready-check`.

**Set up before the rename (user-flow-qa, `uf-*` skills)?** Run the install
again. It moves `.userflow/` to `.clickthrough/` and `userflow-tests/` to
`clickthrough-tests/`, updates the rules block, and lists the old `uf-*`
skill folders for you to delete. Environment variables `UF_*` (such as
`UF_BUDGET`) are now `CT_*`. Plugin users: uninstall `user-flow-qa` and
install `clickthrough`.

## What you get

| Ask for | Skill |
|---|---|
| A full release audit | `ct-run` |
| A check before the agent says "done" | `ct-ready-check` |
| Every case of one feature or workflow | `ct-cases` |
| What other users, roles, keys or agents can reach | `ct-security` |
| Software issues in the code (swallowed errors, wrong writes, jobs that never catch up, races, config drift) | `ct-code` |
| Fixes, each proven by a real run | `ct-fix` |
| A throwaway test copy of your app | `ct-env` |

More in [`skills/`](skills/). Try it on the bundled demo apps with planted bugs:
[`sample-app/`](sample-app/) (10 bugs) and [`sample-app-hard/`](sample-app-hard/) (25 bugs).

## Requirements

bash, git and Python 3.11+ to install; PyYAML for the checker and runner.
The agent picks its own tools to drive your product.


## Evidence-backed release checks

The runner captures observed assertions and hashes the product, test and evidence.
The release gate rejects stale evidence, missing coverage and unresolved critical/high
bugs. Blocked and traced flows are shown separately from executed flows.

What the gate does not judge is whether a test is strong enough. A test edited
and not rerun, or deleted, leaves stale or missing evidence, so the gate answers
CANNOT TELL. A test (or shared helper) of a flow with a failure on record, or of
a fixed bug, that changed since it ran gives CANNOT TELL until a person approves
the new content, rerun or not. So do the files outside the tests folder that
such a test imports, product modules loaded in process included: a fix there
needs a person's approval too. A weakened test of a flow that never failed,
rerun and passing, gives READY. Weakened tests are caught elsewhere: `ct-guard.py` lists changes under protected paths
(such as `clickthrough-tests/`) against a base revision, `ct-history.py bugs
--fail-on test_changed` flags a changed regression test of a fixed bug, and
`ct-mutate.py` shows whether a test notices the faults you listed. Receipts
detect drift, not forgery: someone who rewrites every file consistently is not
caught locally. The enforcement boundary is the guard run from the base revision
in CI (the template's `protected-paths` job), with required reviewers on the
protected paths. [Release limits](docs/release-limits.md) lists the known trust
assumptions and narrowed claims a release decision has to accept.

```bash
python3 .clickthrough/bin/ct.py doctor
python3 .clickthrough/bin/ct.py resume
python3 .clickthrough/bin/ct-check.py --json --require-ready
```

See [the runner and upgrade guide](docs/runner.md),
[service-double failure scenarios](docs/service-doubles.md), and
[behavioral evaluations and benchmarks](docs/evaluations.md),
[benchmark results](docs/benchmark-results.md), and
[work left out of the 2026-12-12 baseline](docs/unmerged-work.md).

### More tools

Each is a separate script installed into `.clickthrough/bin/`.

| Need | Tool | Guide |
|---|---|---|
| A person approves expectations and the plan (`cases`, `plan`), a changed test after a recorded failure (`test FLOW...` or `test --all-changed`), the inventory review (`inventory`); `list` shows what was agreed | `ct-approve.py` | [approved rules](docs/approved-rules.md) |
| Record a walk the agent did by hand, labelled as agent-reported | `ct.py record` | [native evidence](docs/native-evidence.md) |
| Start, reset and stop a declared local environment | `ct-env.py` | [environments](docs/environments.md) |
| Check the environment recipe from stopped, test accounts per role, data snapshots, a server test clock and scheduled jobs | `ct-env.py prove`, `accounts`, `snapshot`, `clock`, `job` | [environments](docs/environments.md) |
| Offline, failed, dropped and slow requests; accessibility | quick-check steps | [quickstart](docs/quickstart.md) |
| Re-run a flow to tell stable from flaky | `ct-repeat.py` | [flaky detection](docs/flaky.md) |
| Pick the flows to run first after a change (the gate still requires every flow rerun on the changed product) | `ct-affected.py` | [change-aware selection](docs/change-aware.md) |
| Plant listed faults and see which tests notice | `ct-mutate.py` | [test the tests](docs/test-the-tests.md) |
| Cover pairs of options with few cases | `ct-pairs.py` | [pairwise](docs/pairwise.md) |
| Hand a sealed packet to a separate reviewer session | `ct-review.py` | [fresh review](docs/fresh-review.md) |
| Static HTML view of the audit | `ct-dashboard.py` | [dashboard](docs/dashboard.md) |
| Read-only audit state for MCP clients | `ct-mcp.py` | [MCP server](docs/mcp.md) (`install.sh … --with-mcp`) |
| Optional Claude Code Stop hook (`install.sh … --with-hook`) and SessionStart note | `ct-hook.py` | [hooks](docs/hooks.md) |
| Optional Cursor and Codex rule, MCP and finish-check examples | `ct-agent-hook.py`, `integrations/` | [Cursor and Codex](docs/integrations.md) |
| Mechanical requirements review: questions, gaps and textual conflicts between requirements and flows (it does not infer unstated requirements) | `ct-intent.py` | [requirements check](docs/requirements-check.md) |
| Per-flow pass and fail history; whether a fix is on record | `ct-history.py` | [history](docs/history.md) |
| Check what an AI agent inside the product did, from a recorded trace: tool calls, memory, handoffs and model messages (not system-prompt or instruction changes) | `ct-trace.py` | [AI checks](docs/ai-checks.md) |
| Run several flows at once without losing results | `ct-parallel.py` | [parallel runs](docs/parallel.md) |
| Select, run and gate the flows a change affects in one command (a change check: READY still needs every flow rerun) | `ct-parallel.py --affected-since REF --new-run --gate` | [parallel runs](docs/parallel.md) |
| Rerun affected flows first while you edit (stops a batch the code has moved past; READY still needs every flow rerun) | `ct-watch.py` | [watch](docs/watch.md) |
| Verdict on the pull request: summary, annotations, JUnit | `ct-summary.py` | [pull requests](docs/pull-requests.md) |
| Run every local flow with one command: CI, your own machine, a pre-push hook | `ct-run-all.py` | [GitHub checks](docs/github-checks.md) |
| Post the verdict to a commit or pull request from any machine, no Actions needed | `ct-github.py` | [GitHub checks](docs/github-checks.md) |
| Post that verdict as your own GitHub App (check run or status; once the App is pinned as the expected source, people without the key cannot post it, but the key's owner and a coding agent on that machine can) | `ct-github-app.py` | [GitHub checks](docs/github-checks.md) |
| Which check categories apply to this repository, from framework and dependency signals, with the evidence (databases and services are identified by the agent, not this tool) | `ct-applicable.py` | [applicability](docs/applicability.md) |
| Use tests you already have as flow evidence | `ct-adopt.py` | [existing tests](docs/existing-tests.md) |
| Compare screenshots with baselines a person approved | `ct-visual.py` | [visual checks](docs/visual-checks.md) |
| The API the runs were seen to call, from captured traffic (HAR): normalised endpoints in the inventory next to the static scan, differences both ways, OpenAPI 3.1 export | `ct-api.py`, `ct-inventory.py --har` | [API from traffic](docs/api-from-traffic.md) |
| Video of each browser journey and Playwright test run with a step timeline; password, email, card and marked fields blurred while recording | `ct.py check`, `ct.py run`, `ct.py export --include-blurred-video` | [video](docs/video.md) |
| Four runnable browser demos | `examples/` | [demos](docs/demos.md) |
| The runner itself checks saved data and side effects | `probes` in a flow | [outcome checks](docs/outcome-checks.md) |
| Several users in one journey, denial checks, browser clock | quick-check steps | [multi-user and time](docs/multi-user.md) |
| Remove old run folders that nothing references | `ct-prune.py` | [retention](docs/retention.md) |
| Read-only checks of a live site after a person records consent: page loads, broken links, console errors, failed requests, basic accessibility; robots.txt and pacing respected, writes blocked in the browser; never counts toward READY | `ct-live.py` (`clickthrough live`) | [live checks](docs/live-checks.md) |
| Record stated requirements as checked quotes and map each to a flow | `ct-requirements.py` | [requirements import](docs/requirements-import.md) |
| Turn a user complaint into a reproduction (`ct-repro` skill) and check its outcome against the receipts | `ct-complaint.py` | [complaints](docs/complaints.md) |
| Import a recorded session (session-recorder ZIP or HAR) as a draft bug and a draft journey, reported, not proven, and link the run that reproduces it | `clickthrough import-session` (`ct-import-session.py`) | [importing a session](docs/import.md) |
| Give a flow's test only the variables you list; on macOS only, also hide your home folder and limit writes and network (env-only is a hygiene filter, not a secret boundary; no sandbox on Linux) | `isolation:` on a target, `ct_isolate.py doctor` | [isolation](docs/isolation.md) |
| A token or minute cap a person sets, counted from the session log; an optional Claude Code hook stops new work at it | `ct-budget.py` | [budgets](docs/budgets.md) |
| Which changed files are consequential (path rules), and a gate that then requires a current independent review | `ct-risk.py` | [consequential changes](docs/risk.md) |

The `ct-env` and `ct-review` skills drive the matching tools. Contributors: see the
[architecture note](docs/architecture.md).
Raw recordings stay private and Git-ignored. Share reviewed sanitized exports.

The recorded hard-demo baseline and treatment both found 25/25 planted issues;
the treatment produced a reusable flow/test record at higher initial cost. These
exploratory runs do not establish a detection improvement. The benchmark tooling
requires repeated comparable cohorts before presenting a comparison, and there
is none yet. A small headless pilot (4 runs, 2 per condition) is preliminary and
not one: the treatment did not execute the procedure (no flow list, per-flow
tests, receipts or gate), so it measured loading the pack, not using it, and no
comparison is claimed. See [benchmark results](docs/benchmark-results.md).

## License

[MIT](LICENSE)
