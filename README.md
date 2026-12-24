<div align="center">

# Clickthrough

**Check the journeys your users depend on. See what failed and what went untested.**

20 Markdown skills for local web apps · V1 preview

</div>

## v1: skills only

Ask your coding agent to check a journey. It writes a reusable test, runs
it against your app and saves evidence. For example, a task can appear in
the list after you click Save and still be missing when you sign in again.
Clickthrough asks the agent to check both.

**Start with `ct-run`.** The skills-only install includes all 20 skills.
Say what you want to test in the prompt, for example
`/ct-run test that teammates see each other's notes`. It asks follow-up
questions, maps the whole codebase, lists every journey it finds and asks
which part you want checked. It asks again whenever it is stuck or sees more than one way to
go on. `/ct-run auto` does the same without asking anything.
The agent records which skills it used and why. They share the
same journey list, reusable tests and private run history.

| What you need | Skills |
|---|---|
| Check the app | [ct-run](v1/skills-only/ct-run/SKILL.md) starts a run, resumes work or rechecks saved journeys. [ct-ready-check](v1/skills-only/ct-ready-check/SKILL.md) checks a builder's own change. |
| Prepare a project | [ct-setup](v1/skills-only/ct-setup/SKILL.md) checks the installation and privacy. [ct-preflight](v1/skills-only/ct-preflight/SKILL.md) diagnoses startup. [ct-env](v1/skills-only/ct-env/SKILL.md) prepares isolated services and fixtures. |
| Decide what to cover | [ct-discover](v1/skills-only/ct-discover/SKILL.md) maps the codebase and its entry points. [ct-catalog](v1/skills-only/ct-catalog/SKILL.md) lists every journey the map supports. [ct-flows](v1/skills-only/ct-flows/SKILL.md) maintains the agreed list. |
| Choose revealing tests | [ct-cases](v1/skills-only/ct-cases/SKILL.md) selects inputs and state transitions. [ct-patterns](v1/skills-only/ct-patterns/SKILL.md) shows where to look for hidden failures. |
| Run the checks | [ct-test](v1/skills-only/ct-test/SKILL.md) tests one journey and saves evidence. [ct-parallel](v1/skills-only/ct-parallel/SKILL.md) coordinates batches when the data and outputs can be isolated. |
| Check specific risks | [ct-security](v1/skills-only/ct-security/SKILL.md) checks documented access rules. [ct-ai](v1/skills-only/ct-ai/SKILL.md) checks assistant actions and memory. [ct-code](v1/skills-only/ct-code/SKILL.md) traces a problem through the source. |
| Interpret results | [ct-evaluate](v1/skills-only/ct-evaluate/SKILL.md) reconciles evidence with the plan. [ct-review](v1/skills-only/ct-review/SKILL.md) gives a fresh, read-only opinion. [ct-score](v1/skills-only/ct-score/SKILL.md) scores a completed benchmark against a hidden key. |
| Investigate or repair | [ct-repro](v1/skills-only/ct-repro/SKILL.md) reproduces a complaint without editing the product. [ct-fix](v1/skills-only/ct-fix/SKILL.md) makes requested repairs and reruns the list. |

For example, a private support note should be visible to an agent and
absent from the customer portal and test inbox. If the mail worker never
runs, the report flags email privacy as unverified.

### Install the skills

Run this in the root folder of your project. It downloads Clickthrough to a
new temporary folder and installs the skills for Claude Code. It needs Git,
Bash and `python3` (3.9 or newer) with the standard library.

```bash
pack=$(mktemp -d) &&
git clone --depth 1 --branch main https://github.com/paarths-collab/Clickthrough.git "$pack" &&
bash "$pack/install.sh" claude . --skills-only
```

For another client, replace `claude` with its name from the
[table of 12 clients](docs/skills-only-integrations.md), such as `cursor` or
`codex`. `both` installs the Claude Code and Codex paths. If you already have
a checkout of Clickthrough, run its `install.sh` in the same way, with your
project's path in place of the dot. The installer copies 20 `SKILL.md` files and
the report template, backs up replaced files and adds private paths to
`.gitignore`. You can also copy all 20 folders under
[`v1/skills-only/`](v1/skills-only/) into your agent’s skills directory
by hand. Keep `report-template.md` next to `ct-run/SKILL.md`.

Upgrading from the earlier five-skill preview or a manual subset works
with the same command. It replaces same-named skill files, keeps backups
in `.clickthrough-backups/` and preserves the journey list, tests and
reports. For a manual install, ask `ct-setup` to check the copy and
protect the private paths before testing.

If Git hides the skills and a nested `.gitignore` could expose other
files, the installer leaves those rules intact and warns that the install
is local. Review the rules before sharing. The backup directory has its
own ignore rule to protect previous files even if installation fails.

No Clickthrough runtime, rules, hooks or MCP server are needed. Keep
`--skills-only` on installer commands. For the original engine targets, omitting it installs the full pack.
Earlier engine settings, hooks and extra skills are left in place. Review
installer warnings before mixing modes.

### Run your first check

Use a Git checkout with a commit, Bash or zsh, `shasum` or `sha256sum`, a way
to check listening processes and your usual local development environment.
Install at the Git root, also in a monorepo. The agent needs a YAML reader
and an end-to-end test framework such as Playwright. The bundled Playwright
example needs Node 20.12 or newer.
Use disposable accounts and test data. The agent checks service destinations
before startup. Within existing client permissions, it can restore locked
dependencies and fetch public build images for an isolated source build.
If the project has no browser test runner, it can add Playwright and Chromium
for `clickthrough-tests/` only. Chromium goes into Playwright's shared browser
cache. No global packages. Your product's own dependencies stay as they are. Missing permissions become explicit gaps.

Open a new session in your project and **say what you want to test**.

```text
/ct-run test that teammates see each other's notes
```

Name a feature, a page, a problem or a recent change in your own words. In
clients without skill slash commands, write "Use ct-run to test that ...".
The run starts like this.

1. **It asks follow-up questions** about what you want to test. For example,
   who should see the note, and whether anything is meant to stay private.
   If you only enter `/ct-run`, it asks what you want to test first.
2. **It maps the whole codebase.** Pages, endpoints, jobs and other ways in.
   It asks your agent to build a code graph with a tool such as
   [Graphify](https://github.com/Graphify-Labs/graphify) and use it. That
   tool is separate and optional. Clickthrough does not include it, and
   the agent asks before getting it. Without one it maps the code by hand.
3. **It lists every journey** it finds, grouped into parts, in
   `.clickthrough/map.md`.
4. **It asks which part you want checked,** with the one that matches your
   prompt first. The other parts stay on the map as not checked.

Then it works out the journeys of that part, builds from source and runs
the tests. It reconciles actual evidence with the plan and records unresolved
failures, changed inputs and the next high-priority gap in a private report.

- `/ct-run review` also pauses for confirmation of the list and priorities.
  Give test account **variable names** only. Set values privately in the
  ignored `clickthrough-tests/.env` or the environment.
- `/ct-run auto` runs unattended, for example overnight or in CI. It tests
  what the prompt names, or picks a part itself and says why. It records
  what it would have asked.
- `/ct-run resume` recovers unfinished work in this checkout. One run at a
  time holds a lock. If a session ended early, `resume` takes over from it.
- `/ct-run recheck` reruns the list after changes. Both resume and recheck
  start a new run. A previous pass never counts as current evidence.

By default, the agent rebuilds your current source and checks which
files the running app serves. It checks required submodules separately.
For example, a clean parent checkout can hide changes to a linked theme.
If a new server still serves an old interface, the affected journeys
stay unverified.

If you explicitly request a particular release image, the agent
records its immutable ID and labels the results **release only · checkout
unverified**. A release run cannot clear a source failure or verify a fix
in your checkout. A failed source build stays blocked.

**To check every change before handoff**, add these lines to your
`CLAUDE.md` or `AGENTS.md`. The installer leaves those files alone.

```text
After building or changing something users touch, use ct-ready-check before
saying it is done, fixed or working. Link its report and name every journey
it couldn't verify.
```

### Read the report and pick up later

Each listed journey gets one result. **Checked** requires an executed test
and evidence of its expected outcomes. **Failed** describes an observed
product defect. **Couldn't verify** explains a blocker or uncertainty.
If a run saw a problem it could not prove, the report names it next to
the totals. It also lists practice runs that failed and what was edited
afterwards.
Journeys outside the list stay untested.

| Where | What survives between sessions |
|---|---|
| `.clickthrough/flows.yaml` | The journey list, roles, expected results, priorities and stable IDs. |
| `.clickthrough/map.md` | The code map, your answers about the product and every journey found, by part. Review it, then commit it to share with teammates. |
| `.clickthrough/project.md` | Confirmed setup facts such as start commands, test roles and slow screens. Review it, then commit it to share with teammates. |
| `clickthrough-tests/` | Reusable tests and configuration. Review them before sharing. |
| `.clickthrough/runs/<UTC time>/report.md` | A local handoff with setup, source version, previous run, open failures, decisions and next actions. |
| `.clickthrough/runs/<UTC time>/evidence/` | Per-attempt test inputs, command, exit code, screenshots, traces and observations. |

Keep the run folders private. Traces and screenshots can contain credentials
and personal data. This history stays in this checkout and disappears if
you delete the run folders. A blocked run cannot clear a previous failure.
When a test or its helpers change after failure, the agent asks a person to
review the diff before accepting a new pass. The report lists what awaits
your review. Reply with the journey IDs you accept and it runs them again.

**Update or remove.** Running the installer again replaces edited copies of
the 20 skills and keeps the old ones in `.clickthrough-backups/`, which you
can delete once you no longer need them. To remove Clickthrough, delete the
20 `ct-*` folders from your agent's skills directory. Delete `.clickthrough/`
and `clickthrough-tests/` too if you do not want the list, tests and history.

**Limits.** The skills guide an agent. They cannot enforce the steps,
prove the running build matches your source or guarantee release readiness.
Review the evidence and gaps before making a release decision.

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
pack=$(mktemp -d) &&
git clone --depth 1 --branch main https://github.com/paarths-collab/Clickthrough.git "$pack" &&
bash "$pack/install.sh" claude . --v1 --with-hook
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
pack=$(mktemp -d) &&
git clone --depth 1 --branch main https://github.com/paarths-collab/Clickthrough.git "$pack" &&
bash "$pack/install.sh" both .
```

Commit what it adds and merge it into your default branch.
It preserves audit records, validates instruction markers, and backs up replaced files. It is safe to run again.

Or install the `clickthrough` command as a Python package (2.1 development
version, built from a clone; it is not on PyPI) and run `clickthrough init`,
which installs the same files through the same installer:

```bash
pack=$(mktemp -d) &&
git clone --depth 1 --branch main https://github.com/paarths-collab/Clickthrough.git "$pack" &&
python3 -m pip wheel --no-deps -w "$pack/dist" "$pack" &&
pipx install "$pack/dist/clickthrough-2.1.0.dev0-py3-none-any.whl" &&
clickthrough init both .
```

In place of `pipx install` you can use `uv tool install`, or `python3 -m pip install`
in a virtual environment. The wheel is written inside the clone, so nothing is added to your project.
In the same terminal,
`uvx --from "$pack/dist/clickthrough-2.1.0.dev0-py3-none-any.whl" clickthrough mcp` runs the MCP server without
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
