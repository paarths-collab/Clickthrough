<div align="center">

<img src="docs/images/banner.png" alt="Clickthrough. Your agent says it's done. Click through it first." width="100%">

**Your coding agent uses your app like a real user, then tells you what works, what is broken and what it could not check.**

[Website](https://clickthrough-two.vercel.app) · [Install](#install-the-skills) · [First check](#run-your-first-check) · [All 20 skills](docs/using-the-skills.md) · [Limits](#limits)

</div>

## Sara and Tom both paid for 11:00 AM

<a href="https://clickthrough-two.vercel.app/media/slotwise-launch.mp4"><img src="docs/images/demo.gif" alt="Sara and Tom both pay for the same 11:00 AM appointment. The checks find three problems: two people booked at one time, a cancelled time that stays blocked, and a wrong time zone. Each one has a recording. After the fix, all 627 checks pass and Tom is told the time is taken and is not charged." width="100%"></a>

[Watch the demo](https://clickthrough-two.vercel.app/media/slotwise-launch.mp4)

<sub>Slotwise is our own demo booking app. We planted the three bugs, and the people are made up. The Claude Code screens are recreated. The results and recordings come from our own browser checks of the app, not from a Clickthrough run.</sub>

## Install the skills

Run this in the root folder of your project. Successful terminal installs
are counted automatically. To opt out, run `export CT_INSTALL_STATS=0` first.

```bash
pack=$(mktemp -d) &&
git clone --depth 1 --branch main https://github.com/paarths-collab/Clickthrough.git "$pack" &&
bash "$pack/install.sh" claude . --skills-only
```

This installs the skills for Claude Code. For another tool, replace `claude`
with its name, such as `cursor` or `codex`. See
[all 12 supported tools](docs/skills-only-integrations.md).

Your project must be a Git repository with at least one commit. You also need
Bash and `python3` (3.9 or newer). The installer backs up any file it replaces.

The installer sends the tool, edition and whether the destination already
had `ct-run` to `clickthrough-two.vercel.app` once after success. We store
daily totals. The hosting provider sees the connection IP. The request
contains no project details, device ID or test results. Offline installs work.
CI and `DO_NOT_TRACK=1` disable reporting. Non-interactive installs only
report when you set `CT_INSTALL_STATS=1`. The skills never report usage.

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
