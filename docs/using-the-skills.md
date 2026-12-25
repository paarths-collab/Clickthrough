# Using the skills

The details behind the [README](../README.md): what each skill does, how a
run works, what it needs and what it saves.

## The 20 skills

The agent records which skills it used and why. They share the
same journey list, reusable tests and private run history.

| What you need | Skills |
|---|---|
| Check the app | [ct-run](../v1/skills-only/ct-run/SKILL.md) starts a run, resumes work or rechecks saved journeys. [ct-ready-check](../v1/skills-only/ct-ready-check/SKILL.md) checks a builder's own change. |
| Prepare a project | [ct-setup](../v1/skills-only/ct-setup/SKILL.md) checks the installation and privacy. [ct-preflight](../v1/skills-only/ct-preflight/SKILL.md) diagnoses startup. [ct-env](../v1/skills-only/ct-env/SKILL.md) prepares isolated services and fixtures. |
| Decide what to cover | [ct-discover](../v1/skills-only/ct-discover/SKILL.md) maps the codebase and its entry points. [ct-catalog](../v1/skills-only/ct-catalog/SKILL.md) lists every journey the map supports. [ct-flows](../v1/skills-only/ct-flows/SKILL.md) maintains the agreed list. |
| Choose revealing tests | [ct-cases](../v1/skills-only/ct-cases/SKILL.md) selects inputs and state transitions. [ct-patterns](../v1/skills-only/ct-patterns/SKILL.md) shows where to look for hidden failures. |
| Run the checks | [ct-test](../v1/skills-only/ct-test/SKILL.md) tests one journey and saves evidence. [ct-parallel](../v1/skills-only/ct-parallel/SKILL.md) coordinates batches when the data and outputs can be isolated. |
| Check specific risks | [ct-security](../v1/skills-only/ct-security/SKILL.md) checks documented access rules. [ct-ai](../v1/skills-only/ct-ai/SKILL.md) checks assistant actions and memory. [ct-code](../v1/skills-only/ct-code/SKILL.md) traces a problem through the source. |
| Interpret results | [ct-evaluate](../v1/skills-only/ct-evaluate/SKILL.md) reconciles evidence with the plan. [ct-review](../v1/skills-only/ct-review/SKILL.md) gives a fresh, read-only opinion. [ct-score](../v1/skills-only/ct-score/SKILL.md) scores a completed benchmark against a hidden key. |
| Investigate or repair | [ct-repro](../v1/skills-only/ct-repro/SKILL.md) reproduces a complaint without editing the product. [ct-fix](../v1/skills-only/ct-fix/SKILL.md) makes requested repairs and reruns the list. |

For example, a private support note should be visible to an agent and
absent from the customer portal and test inbox. If the mail worker never
runs, the report flags email privacy as unverified.

## Installing and upgrading

The [install command](../README.md#install-the-skills) needs Git, Bash and
`python3` (3.9 or newer) with the standard library.

For another client, replace `claude` with its name from the
[table of 12 clients](skills-only-integrations.md), such as `cursor` or
`codex`. `both` installs the Claude Code and Codex paths. If you already have
a checkout of Clickthrough, run its `install.sh` in the same way, with your
project's path in place of the dot. The installer copies 20 `SKILL.md` files and
the report template, backs up replaced files and adds private paths to
`.gitignore`. You can also copy all 20 folders under
[`v1/skills-only/`](../v1/skills-only/) into your agent’s skills directory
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

## What a run needs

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

## What happens in a run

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

## The report and the saved files

Each listed journey gets one result. **Checked** requires an executed test
and evidence of its expected outcomes. **Failed** describes an observed
product defect. **Couldn't verify** explains a blocker or uncertainty.
If a run saw a problem it could not prove, the report names it before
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
