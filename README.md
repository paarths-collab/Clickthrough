<div align="center">

<img src="docs/images/banner.png" alt="Clickthrough. Your agent says it's done. Click through it first." width="100%">

**Your coding agent uses your app like a real user, then tells you what works, what is broken and what it could not check.**

[Install](#install-the-skills) · [First check](#run-your-first-check) · [All 20 skills](docs/using-the-skills.md) · [Limits](#limits)

</div>

## Maya saved a note. Leo never saw it.

<img src="docs/images/demo.gif" alt="Maya saves a note on a company. Leo opens the same company and sees no notes. The report names the failure. After the fix, Leo sees the note." width="100%">

Maya's screen looked fine. The note was in the database. A quick look by one
user would have passed.

Clickthrough had the agent sign in as Maya **and** as Leo. This is what it reported:

> **Problem seen: a note Maya writes on a company is invisible to Leo.**
>
> 3 listed · 2 checked · 1 failed · 0 couldn't verify

| Journey | Result | What happened |
|---|---|---|
| Leo reads the note Maya wrote | **Failed** | Expected 1 note. Leo saw "No notes". |
| A company Leo adds is still there after he signs in again | **Checked** | Listed once in a fresh browser. |
| Leo cannot change workspace settings | **Checked** | Maya can edit the name. Leo has no such page. |

In a separate run, `ct-fix` repaired the cause and Leo saw the note. The report
still asked a person to review the changed test before calling it fixed.

<sub>We added this bug to a local copy of [Twenty](https://github.com/twentyhq/twenty), an open source CRM, with made-up data. Both runs are real, from December 2026 with an earlier version of the skills, and shortened here. The clip is a sped-up replay with recreated agent screens. Clickthrough is not affiliated with Twenty.</sub>

## Install the skills

Run this in the root folder of your project:

```bash
pack=$(mktemp -d) &&
git clone --depth 1 --branch main https://github.com/paarths-collab/Clickthrough.git "$pack" &&
bash "$pack/install.sh" claude . --skills-only
```

This installs the skills for Claude Code. For another tool, replace `claude`
with its name, such as `cursor` or `codex`. See
[all 12 supported tools](docs/skills-only-integrations.md).

You need Git, Bash and `python3` (3.9 or newer). The installer backs up any file it replaces.

## Run your first check

Open a new session in your project and say what you want to test:

```text
/ct-run test that teammates see each other's notes
```

If your tool has no slash commands, write "Use ct-run to test that ...".

Your agent then:

1. **Asks** a few questions about what matters to you.
2. **Maps** your code and lists the journeys a user can take.
3. **Asks** which part you want checked.
4. **Tests** those journeys in your running app.
5. **Reports** the result of each one, with evidence.

Use test accounts and test data, never real customer data.

## Read the report

Every journey on the list gets one result:

| Result | What it means |
|---|---|
| **Checked** | The test ran and the expected result was seen. |
| **Failed** | The app did something wrong. |
| **Couldn't verify** | Something blocked the test. The report says what. |

Reports are saved in `.clickthrough/runs/`. Keep that folder private, because
screenshots and traces can contain personal data.

## Commands you will use

| Command | What it does |
|---|---|
| `/ct-run` | Asks what to test, then checks it. |
| `/ct-run auto` | Does the same without asking questions. |
| `/ct-run resume` | Continues a run that stopped early. |
| `/ct-run recheck` | Tests the saved journeys again after a change. |
| `/ct-ready-check` | Checks a change before your agent says it is done. |
| `/ct-fix` | Repairs a problem and tests it again. |

There are 20 skills in total. [See them all and how a run works](docs/using-the-skills.md).

## Limits

The skills guide your agent. They cannot force it to follow every step, and a
good report does not prove your app has no bugs. Journeys that are not on the
list stay untested. Look at the evidence before you release.

## Want stricter checks?

The full pack adds scripts that record each test run and refuse old or missing
evidence. It needs Python 3.11+ and more setup. Start with the skills, then see:

- [The full pack and the v1 preview engine](docs/full-pack.md)
- [Browser demo with planted bugs](docs/quickstart.md)
- [Known limits of the release check](docs/release-limits.md)

## License

[MIT](LICENSE)
