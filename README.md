<div align="center">

# Clickthrough

**Verify that the user journeys you care about actually work before you ship, with evidence from the current version of your application.**

A skill pack and local toolkit for AI coding agents: you list the journeys
that matter, a person approves the list, the agent writes one real test per
journey against the running app, and a gate reports whether those journeys
pass on this version.

Early preview · web apps · Claude Code · Python 3.11+

</div>

---

## What the v1 preview is

- **For:** web apps (browser or HTTP API), checked by an agent in Claude Code.
- **Five skills:** `ct-run` (the procedure), `ct-flows` (write the journeys),
  `ct-test` (one end-to-end test per journey, run through the runner),
  `ct-ready-check` (before a building session says "done") and `ct-fix`.
- **One verdict:** `ct-check.py --scope listed --require-ready`, the
  [listed-flows gate](docs/listed-flows.md). It answers for the listed
  journeys only:
  - `LISTED FLOWS READY (...)`: every listed P0 journey passed with a test
    run on this version. It always adds "application coverage not checked":
    journeys nobody listed may be broken.
  - `NOT READY`: a listed P0 journey failed, or a confirmed critical/high bug
    is open.
  - `CANNOT TELL (<reason>)`: for example the list is not approved by a
    person, evidence is stale (the product, flow or test changed since the
    run), a journey is untested, or a test changed after its journey failed
    and no person has approved the change.
- **What it does not do:** discover every page and endpoint of your app,
  judge whether a test is strong enough, or stop an agent from claiming
  completion. The optional Stop hook reminds the agent once when evidence is
  stale or failing; it can be turned off or bypassed.

## Quick start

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

## Requirements

bash, git and Python 3.11+ with PyYAML (`python3 -m pip install 'PyYAML>=6,<7'`).
Browser tests need a browser automation tool; the agent installs one as a dev
dependency inside `clickthrough-tests/` or uses your project's own.

Codex and Cursor install modes exist (`install.sh codex|cursor|both`), but the
v1 preview has been tested with Claude Code only, and the Stop hook is a
Claude Code feature.

## The full pack

Everything from before the v1 preview is still here and unchanged. Install it
without `--v1`:

```bash
bash /tmp/clickthrough/install.sh both .
```

It installs all skills (discovery of pages, endpoints and jobs, workflow
cards, coverage checks, security, AI-agent checks, fresh-session review) and
uses the full gate, `ct-check.py --require-ready`, whose plain `READY` also
requires the code map, every area covered and the coverage checks. The route
discovery it depends on (`ct-inventory.py`) is heuristic and misses routes in
some frameworks; read its warnings.

- [Browser demo](docs/quickstart.md): seeded failures, the same checks on the
  corrected app, and a local HTML report with screenshots, video and traces.
  Also [multi-user and time](docs/multi-user.md) and [all demos](docs/demos.md).
- [The runner and upgrade guide](docs/runner.md), [approved rules](docs/approved-rules.md),
  [hooks](docs/hooks.md), [parallel runs](docs/parallel.md),
  [outcome checks](docs/outcome-checks.md), [flaky detection](docs/flaky.md),
  [test the tests](docs/test-the-tests.md), [fresh review](docs/fresh-review.md),
  [history](docs/history.md), [GitHub checks](docs/github-checks.md),
  [pull requests](docs/pull-requests.md), [budgets](docs/budgets.md),
  [the package](docs/package.md), [MCP server](docs/mcp.md),
  [Cursor and Codex](docs/integrations.md), [architecture](docs/architecture.md).
- Demo apps with planted bugs: [`sample-app/`](sample-app/) and
  [`sample-app-hard/`](sample-app-hard/).

## What the gate checks, and its limits

The runner records the assertions a test made and hashes the product, the
test and the evidence. The gate rejects stale or missing evidence, passes an
agent reported without a test run (unless you accept them), and, in full
scope, missing coverage. A test of a journey with a failure on record that
changed since it ran gives CANNOT TELL until a person approves the new
content.

What it does not judge is whether a test is strong enough: a weakened test of
a journey that never failed, rerun and passing, still counts.
`ct-guard.py` (changes under protected paths), `ct-history.py bugs --fail-on test_changed`
and `ct-mutate.py` (do tests notice planted faults) help there. Receipts
detect drift, not forgery. [Release limits](docs/release-limits.md) lists the
known trust assumptions.

```bash
python3 .clickthrough/bin/ct.py resume
python3 .clickthrough/bin/ct-check.py --scope listed --json --require-ready
```

## Evaluations

No benchmark yet shows that Clickthrough improves bug detection, time or
token use over an agent without it. The recorded hard-demo baseline and
treatment both found the 25 planted issues; a small headless pilot did not
execute the procedure and supports no comparison. See
[benchmark results](docs/benchmark-results.md) and
[evaluations](docs/evaluations.md).

## License

[MIT](LICENSE)
