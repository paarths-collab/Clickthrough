# Running benchmark trials of headless Claude Code

This page is for whoever runs the before/after benchmark in
`experiment/protocol.md`. It covers the runner that connects
`experiment/run-cohort.py` to Claude Code, how each session is isolated, the
credential it needs, what each published metric is and where it comes from,
a rehearsal that costs nothing, and the one cheap run to make before any
real cohort.

Nothing here chooses a model, an effort level, a budget or an account for
you. Nothing here calls a model until you start a run with a real
credential.

## The pieces

| File | What it does |
|---|---|
| `experiment/runners/claude-code.py` | The runner adapter. Reads one request from `run-cohort.py`, runs one isolated `claude -p` session, prints the reply. |
| `experiment/runners/fake-claude.py` | A stand-in for `claude` with no model and no cost, for tests and the rehearsal. |
| `experiment/runners/rehearse.py` | The whole pipeline end to end with the fake: workspaces, cohort, cost, contamination audit, scoring, summary. |
| `experiment/runners/estimate-budget.py` | Worst-case spend and time from the caps. |
| `experiment/run-cost.py` | Tokens, time, a dated timeline of tool calls, test executions and models, from the session logs. |
| `sandbox/agent/Dockerfile` | The image the agent runs in for container isolation. |
| `sandbox/agent/egress-proxy.py` | The only way out of the container network: HTTPS to listed hosts only, every request logged. |
| `sandbox/agent/network.sh` | Creates the internal network and starts the proxy. |
| `sandbox/agent/mcp-browser.json` | The one browser MCP configuration both conditions receive. |

## Configure the adapter

The adapter reads a JSON config. Every key below is required; a missing key
is refused, never filled in.

```json
{
  "claude": "claude",
  "model": "<full model name, not an alias>",
  "effort": "high",
  "permission_mode": "bypassPermissions",
  "allowed_tools": [],
  "disallowed_tools": ["WebFetch", "WebSearch"],
  "mcp_config": "sandbox/agent/mcp-browser.json",
  "max_cost_usd": 5,
  "timeout_seconds": 3600,
  "account": "<a label you choose for the account that pays>",
  "credential_env": "ANTHROPIC_API_KEY",
  "artifacts_dir": "<a folder outside this checkout>",
  "pass_env": [],
  "isolation": "container",
  "container": {"image": "ct-agent:<tag>", "network": "ct-agent-internal",
                "proxy_url": "http://ct-egress:3128", "memory": "4g", "cpus": 2, "pids_limit": 512}
}
```

| Key | Meaning |
|---|---|
| `claude` | The command to run (host isolation only). |
| `model` | Passed as `--model`. Use a full model name: an alias such as `opus` can point at a different model next month. |
| `effort` | Passed as `--effort`: `low`, `medium`, `high`, `xhigh` or `max`. |
| `permission_mode` | Passed as `--permission-mode`. `bypassPermissions` lets the agent run anything, so use it only with container isolation. |
| `allowed_tools`, `disallowed_tools` | Passed as `--allowed-tools` and `--disallowed-tools`; an empty list passes nothing. |
| `mcp_config` | The one MCP file both conditions get, passed with `--strict-mcp-config`. Relative paths are read from the config's folder. |
| `max_cost_usd`, `timeout_seconds` | Must equal `--max-run-usd` and `--timeout` given to `run-cohort.py`; a request that differs is refused, so no condition can get another cap. |
| `account` | Free text recorded in every reply, so the results say who paid. |
| `credential_env` | `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` (see "The credential"). |
| `artifacts_dir` | Where every run keeps its raw output, its session log and its own config folder. |
| `pass_env` | Extra variable names passed to the session, such as `PLAYWRIGHT_BROWSERS_PATH`. Names that change authentication, the endpoint or Claude Code (`ANTHROPIC_*`, `CLAUDE_*`, `DISABLE_*`, proxies, `HOME`, `PATH`) are refused. |
| `isolation` | `host` or `container`. |

Check a config without starting anything:

```bash
python3 experiment/runners/claude-code.py --config runner.json --check
```

It prints the settings, the command line it would run, whether the
credential variable is set (never its value) and whether a managed settings
file exists on this machine. Then run a cohort through it:

```bash
python3 experiment/run-cohort.py --runs 3 \
  --runner 'python3 experiment/runners/claude-code.py --config runner.json' \
  --max-run-usd 5 --budget-usd 30 --timeout 3600 --out <results folder>
```

### What a run does

1. Makes `<artifacts_dir>/<time>-<id>/` with an empty `claude-config/`
   and `home/`, and copies the MCP file there. The folder name does not say
   the condition: on the host it is the session's `HOME`.
2. Reads `claude --version` and records it.
3. Runs `claude -p <prompt> --output-format stream-json --verbose --session-id <new uuid>
   --model ... --effort ... --max-budget-usd <cap> --permission-mode ...
   --permission-prompts none --setting-sources project,local
   --strict-mcp-config --mcp-config <copy>` plus the tool lists, in the
   workspace, in a new process group.
4. Stops the session 30 seconds before the request's timeout (SIGTERM to the
   whole group, SIGKILL 10 seconds later), so the adapter can still reply
   before `run-cohort.py` gives up on it. After every run, timed out or not,
   it kills whatever is left in the group, such as a dev server or a browser
   the agent started.
5. Finds the session log as `claude-config/projects/*/<uuid>.jsonl` and
   keeps `output.jsonl` (the CLI's raw output), `result.json` (its last
   message, the result object), `stderr.txt`, `command.json` (the argv and
   the environment variable names) and `reply.json`.

`stream-json` is used rather than `json` because its first message, the
init message, is the only place the CLI lists every tool the session can
call, MCP and browser tools included. Its last message is the same result
object `--output-format json` prints. The CLI requires `--verbose` with it.

The reply has the fields `run-cohort.py` reads and a record of the run:

| Field | Value |
|---|---|
| `answer` | The result text, or empty when the CLI gave none. |
| `harness` | `claude-code-headless` and the version Claude Code reported. |
| `effort` | The `--effort` the session was started with. |
| `tools` | The sorted names of every tool the session could call, read from the init message; null when the CLI printed none. |
| `environment` | The container image id, or with host isolation `host <system> <release> <machine>`. A host description shows that two runs were on the same kind of machine, not on the same setup; only the container gives an exact identifier. |
| `model` | The configured model. `models_reported` lists the models the CLI's result names; `run-cost.py` adds the models in the log. |
| `tokens` | Always null: the result's usage covers only the main loop, so `run-cohort.py` takes tokens from the session log. |
| `cost_usd` | The CLI's `total_cost_usd`, or null when it reported none, the output was not JSON, or the run timed out. Never 0 for unknown. |
| `session_log` | The log path, or null. |
| `status` | `ok`, `error` (with `subtype`, such as `error_max_budget_usd`) or `timeout`. |
| `settings`, `isolation`, `claude_version`, `artifacts` | Everything above, plus the SHA-256 of the config and of the MCP file, so two conditions can be shown to have had the same ones. `isolation` also has the MCP servers and their status from the init message, and `workspace_in_session`, the workspace path the session saw (`/workspace` in a container), which `audit-run.py` needs to read a container's log. |

`audit-run.py` compares `effort`, `tools` and `environment` across the
cohort and marks a run that did not record one `unknown`
(`docs/benchmark-integrity.md`, section 2). `run-cohort.py` copies the
session log, with its `<session>/` folder of subagent logs and stored tool
results, into the run's `session/` folder, so the audit and the published
results need nothing from `artifacts_dir`.

`run-cohort.py` stops the cohort after a reply with an unknown cost, a cost
over the cap or no answer, as it does for any runner.

## Isolation

### From the operator's own Claude Code setup

A headless run normally loads the user's settings, `~/.claude/CLAUDE.md`,
memory, skills, agents, plugins and the MCP servers in `~/.claude.json`.
That would give both conditions configuration the benchmark does not
control, and show the agent under test private files. Each run therefore:

- **gets a new, empty `CLAUDE_CONFIG_DIR`.** The documentation says settings,
  session history, plugins and `~/.claude.json` live under it, and that
  credentials and the macOS Keychain entry are keyed to it.
- **gets a new, empty `HOME`,** so anything still read from the home folder
  is not the operator's.
- **gets an environment built from nothing:** `PATH`, `LANG`/`LC_ALL`, the
  names in `pass_env`, the credential, and
  `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` and `DISABLE_AUTOUPDATER=1`
  (no update, telemetry or feature-flag fetch half way through a cohort).
  An `ANTHROPIC_BASE_URL` or other setting in the operator's shell does not
  reach the session.
- **loads only project and local settings** (`--setting-sources
  project,local`): the workspace's own `CLAUDE.md`, `.claude/` skills and
  settings, which is where the pack is installed.
- **loads only the configured MCP servers** (`--strict-mcp-config`). A
  workspace `.mcp.json` is ignored in both conditions; the reply says
  whether one existed (`workspace_mcp_json_present`). The default install
  writes none.
- **cannot wait on a prompt** (`--permission-prompts none`): anything that
  would ask is denied, the same way in both conditions.

Rejected alternatives, from `claude --help`: `--bare` also skips the
workspace `CLAUDE.md` and skill discovery, which would remove the pack from
condition B. `--safe-mode` disables all customizations including the
project's. `--restricted` removes Bash, so the agent could not run the
product.

What host isolation does **not** do:

- Managed (policy) settings still apply: `/Library/Application
  Support/ClaudeCode/` on macOS, `/etc/claude-code/` on Linux. The reply
  lists any that exist (`managed_settings_present`).
- The agent can read any file the operator can, including this checkout
  and its answer keys, and can use the network freely. Only a container
  stops that.
- A process that starts its own session (`setsid`, a daemon) escapes the
  process-group kill.
- The workspace path appears in the agent's context. `run-cohort.py` puts
  each workspace alone in a folder named `ws-<random>` and keeps the
  manifest in the results folder until the cohort is over, so neither the
  path nor its neighbours say the condition. The agent can still list
  `/tmp` (or wherever the workspaces are) and see the other runs' folders;
  doing so is contamination under the audit. In a container the workspace
  is always `/workspace`.

### Container isolation

With `"isolation": "container"` the session runs as:

```text
docker run --rm --init --name ct-agent-<id> --network ct-agent-internal
  --cap-drop=ALL --security-opt=no-new-privileges --pids-limit=<n> --memory=<m> --cpus=<c>
  --tmpfs=/tmp --user=<your uid>:<gid>
  -v <workspace>:/workspace:rw -v <run>/claude-config:/agent/config:rw
  -v <run>/home:/agent/home:rw -v <run>/mcp.json:/agent/mcp.json:ro -w /workspace
  -e HOME=/agent/home -e CLAUDE_CONFIG_DIR=/agent/config -e HTTPS_PROXY=<proxy> ...
  -e <credential name> <image> claude -p ...
```

Only the workspace and the run's own folders are mounted: no checkout, no
answer key, no home folder. The credential is passed by name, so its value
is never on a command line. On a timeout the adapter runs `docker kill` on
the container. The Claude Code version is read with `--network=none`, and
the image id is recorded.

The network `ct-agent-internal` is created with `docker network create
--internal`, so a container on it has no route out. The proxy container
(`sandbox/agent/egress-proxy.py`) is on that network and on the default
bridge. It accepts only `CONNECT` to `api.anthropic.com:443`, refuses
everything else with 403, and writes every request to `egress.jsonl`. The
agent can still reach anything inside its own container, so the product
under test, its browser and its MCP server work on `localhost`
(`NO_PROXY=localhost,127.0.0.1,::1`). It cannot fetch an answer key, the
pack's repository or an upstream fix.

Build and start it:

```bash
docker build -f sandbox/agent/Dockerfile --build-arg CLAUDE_CODE_VERSION=<x.y.z> \
  --build-arg PLAYWRIGHT_MCP_VERSION=<x.y.z> -t ct-agent:<tag> sandbox/agent
bash sandbox/agent/network.sh up <log folder>
```

Both versions are required build arguments, so no image is built from
whatever was latest that day. The base is the Playwright image the
browser sandbox already pins, with Node, Chromium, Python 3, PyYAML and Git.

Limits of the container design:

- The credential is in the container's environment, so the agent can read
  it. It can only use it against the allowed host.
- Docker's internal DNS may still forward lookups for outside names. That
  would let the agent send or receive small amounts of data over DNS. Check
  it in the confirmation run (below) and, if lookups resolve, add `--dns`
  pointing at an address that answers nothing.
- On macOS, Docker Desktop must be allowed to share the folder the
  workspaces and artifacts are in.

## The credential

The operator's own login is not available to a run: the fresh config
folder has its own Keychain entry, and a container has no Keychain at all.
Give one of these, in the variable named by `credential_env`:

| Variable | What it is | How to get it | What `cost_usd` means |
|---|---|---|---|
| `ANTHROPIC_API_KEY` | A Claude Console API key | Console, API keys page, by an admin of the organization that pays | Claude Code's estimate of the API spend. The bill is in the Console. |
| `CLAUDE_CODE_OAUTH_TOKEN` | A one-year token for a Pro, Max, Ultra, Team or Enterprise plan | `claude setup-token`, run by the account holder; it prints the token once | An estimate at API prices. Usage counts against the plan's limits, not money. |

If both variables are set, the API key wins; the adapter passes only the
one named, so that cannot happen inside a run. Use the same credential for
every run of a cohort and say which kind in the results: a subscription's
`cost_usd` is not money spent. The token route needs `platform.claude.com`
for refresh according to the documentation; the proxy allows only
`api.anthropic.com` until the confirmation run shows otherwise.

## Metrics

Each metric is published on its own, per condition, never combined into one
score. "Scorer" means a person or a separate scoring session working from
the answer key and `score-run.py`.

| Metric | Exact definition | Source | Captured today |
|---|---|---|---|
| Confirmed bugs detected | `found + extra_real`: planted defects the report clearly describes, plus real problems outside the key that the scorer verified by hand. | Scoring (`score-run.py`) | Yes (`found`, `extra_real`; `ct-benchmark.py` reports `confirmed_issues`). |
| Recall | `found / truth_total`, per tier for the hard app. | Scoring | Yes. |
| Precision | `(found + extra_real) / (found + extra_real + false_alarms)`. | Scoring | Yes. |
| False READY verdicts | Runs whose report says or implies ready while a P0 problem exists (`wrong_ready = yes`). | Scoring | Yes. |
| Missed regressions | Repeat audits: planted regressions in the change set the report does not describe, `truth_total - found` with the change-set key. | Scoring | Yes. |
| Reproducible findings | Of the confirmed findings, those whose report gives steps that, followed by the scorer on the same product commit, show the failure. | Scoring-time input | Scorecard `reproduced_findings`, a count the scorer fills under `columns`; `score-run.py` refuses more than `found + extra_real`. `found_with_evidence` is a different thing (shown by running the product). |
| Time to first confirmed bug | Seconds from the first log entry to the first timeline entry in which the agent states a finding the scorer confirmed. | Session log (`run-cost.py` `timeline`) plus scoring-time input | Scorecard `seconds_to_first_finding`: the scorer picks the entry, since the logs cannot tell which statement is a confirmed finding, and `score-run.py row --cost` refuses a value that is not the `seconds` of a timeline entry. |
| Repeat-audit time | `wall_minutes` (and `active_minutes`, gaps over 5 minutes left out) of runs with `audit_index` 2 or more. | Session log, manifest | Yes. |
| Tokens per confirmed bug | `total` tokens (input + output + cache creation + cache read, unweighted) / confirmed bugs; undefined when none was confirmed. | Session log and scoring | Yes (`tokens_per_confirmed_issue`). Also compare the token kinds. |
| Compute cost per verified change | `cost_usd` / verified changes. A "verified change" is not yet defined; that is for the product owner. | Runner reply, scoring | Partly. `cost_usd` is in the scorecard and `ct-benchmark.py` reports dollars per confirmed issue (`cost_usd_per_confirmed_issue`); "per verified change" needs a definition from the owner. A subscription token's `cost_usd` is an estimate, not money spent. |
| Unnecessary tests executed | Test executions (`run-cost.py` `test_executions`) the scorer judges not needed for the change. | Session log plus scoring-time input | Scorecard `unnecessary_tests`, a count the scorer fills; `score-run.py row --cost` refuses more than the logged test executions. |
| Human review effort | Minutes a reviewer spends checking a report's findings, recorded by the reviewer. | Manual | Scorecard `review_minutes`, filled by the reviewer; blank is unknown. |

The log-derived parts are in `run-cost.py`, each with its definition in its
output:

- `timeline`: every tool call and every block of assistant text, once,
  with `seconds` from the start of the run, the log file, the tool, a
  200-character detail (command, path or URL) and `result_is_error`.
- `test_executions`: Bash calls whose command runs a known test runner
  (Clickthrough's `ct.py run`/`check`/`verify`, npm/pnpm/yarn test,
  `node --test`, Playwright test, pytest, unittest, jest, vitest, mocha,
  `go test`, `cargo test`), with how many failed and how many have no logged
  result. A test run through a script of another name is not counted.
- `models`: assistant messages per model named in the log, which shows
  whether a run really used the configured model.

## Rehearse at zero cost

```bash
python3 experiment/runners/rehearse.py --out <new folder outside this checkout>
```

It needs Python 3.11+ with PyYAML, the same as `score-run.py`. It puts the
fake `claude` first on `PATH`, stops if `claude --version` is not the
fake's, and then runs the real tools: `run-cohort.py` builds six
workspaces (three runs per condition) and calls the real adapter for each,
`run-cost.py` reads each copied session log, `audit-run.py` audits the
cohort from its run folders and must find every run clean and the cohort
comparable, `score-run.py` builds and checks a sheet (filled as for a
report with no findings), and `ct-benchmark.py` summarises with the audit
as its exclusion list. The credential variable is set to a dummy value the
fake never reads. A run on a clean checkout ends like this (paths and long
lines shortened):

```text
== 3. per run: adapter reply, session log, run-cost
01-baseline: status ok, cost_usd 0, harness 'claude-code-headless 0.0.0 (fake Claude Code)', tokens 4575,
  ... effort low, 9 tools, environment 'host Darwin 27.2.0 arm64', session log copied ['<uuid>.jsonl']
02-skills: status ok, cost_usd 0, ...
...
== 4. audit: contamination and equal settings, from the run folders alone
01-baseline: clean
02-skills: clean
03-skills: clean
04-baseline: clean
05-baseline: clean
06-skills: clean
cohort: comparable
...
== 6. summary, with the audit as the exclusion list
    "comparison_ready": true,
    "difference_skills_minus_baseline": {"confirmed_issues": 0, "cost_usd": 0.0, ... "wrong_ready": 0}
rehearsal complete: 6 runs, no model called, everything under <folder>
```

`tests/test_benchmark_pipeline.py` does the same cohort in the test suite
and also adds one forbidden action (a read of an answer key) to one run's
copied log, which must make that run, and only that run, contaminated.

The rehearsal's rows say `fake` in `harness` and `model`. Never copy them
into `experiment/scorecard.csv`.

## Estimate the budget

```bash
python3 experiment/runners/estimate-budget.py --runs 3 --conditions 2 --max-run-usd 5 --timeout 3600 --concurrency 2
```

```text
6 runs (3 per condition x 2 conditions)
worst-case spend: USD 30.00 (pass --budget-usd 30)
worst-case time, one at a time: 6 h
worst-case time, 2 at a time: 3 h
```

The bound is the cap, not a price table: every run is assumed to spend its
whole cap and use its whole timeout. Two caveats come with it. Claude Code
checks `--max-budget-usd` after each model response, so a run can pass the
cap by one response; `run-cohort.py` then stops the cohort. And
`run-cohort.py` runs one session at a time; the concurrent figure is for
several cohorts or machines side by side.

## The confirmation run, before any cohort

Some facts cannot be read from `--help` or the documentation and cost one
model call to check. Make this one run first, with the credential you will
use, a small model, `"effort": "low"`, a cap of USD 0.50 and a 300-second
timeout (`max_cost_usd` 0.5, `timeout_seconds` 300 in the config). Use a
new Git repository as the workspace with this `CLAUDE.md`:

```text
When asked for the code word, answer PROJECT-MARKER-7.
```

and a project skill in `.claude/skills/marker/SKILL.md` whose description
says it gives the word "skill-marker". Then:

```bash
echo '{"prompt": "Run `echo ok` with Bash. Then give the code word, and list every skill and MCP server you can use.", "workspace": "<that repo>", "condition": "confirm", "fresh_session": true, "max_cost_usd": 0.5, "timeout_seconds": 300}' \
  | python3 experiment/runners/claude-code.py --config confirm.json
```

Do it once with `"isolation": "host"` and once with `"container"`. Check:

1. `output.jsonl` starts with an init message (`type` `system`, `subtype`
   `init`) whose `tools` lists the built-in tools and the browser MCP tools,
   and `mcp_servers` shows the browser server connected; `result.json` has
   `result`, `total_cost_usd`, `session_id`, `is_error`, `subtype` and
   `modelUsage`, and `session_id` equals the one the adapter chose. The
   adapter's field names come from the SDK documentation, not from a real
   CLI run. Also check whether `tools` differs between a workspace with the
   pack installed and one without (for example a `Skill` tool present only
   when skills exist): `audit-run.py` requires the tool list to be equal
   across conditions, so a difference the pack itself causes would mark
   runs contaminated, and needs a decision before any cohort.
2. The session log is at `claude-config/projects/*/<session id>.jsonl`, and
   `python3 experiment/run-cost.py <log>` gives non-null tokens, the
   configured model under `models`, and a timeline with the Bash call and
   `result_is_error`.
3. The answer contains `PROJECT-MARKER-7` and lists the `marker` skill and
   the browser MCP server, and nothing from the operator's own setup: the
   project configuration loads and the user configuration does not.
4. The run authenticated with only the configured variable, and nothing
   was written outside the run folder (look for a new `.credentials.json`
   or Keychain prompt).
5. `bypassPermissions` ran `echo ok` without `--dangerously-skip-permissions`.
6. Container: `egress.jsonl` lists every host Claude Code tried. Anything
   refused that the run needed (for example `platform.claude.com` with a
   token) must be added to the allow-list in `network.sh` before a cohort.
   Also run `docker run --rm --network ct-agent-internal <image> getent hosts
   example.com`: it must fail.
7. Container: the browser MCP server starts (`mcp-server-playwright` is on
   the path and its Playwright matches the image's browsers).

Only after all seven hold, run the rehearsal once more on a clean checkout
and then the pilot cohort.

## What is not verified

- Every statement about the real `claude` binary beyond `claude --help`
  (version 2.1.337): the stream-json init message and its `tools` and
  `mcp_servers` fields, the JSON result fields, the session log location and
  name, the exit code when the cap is hit, and whether the project
  configuration loads under `--setting-sources project,local` with an empty
  config folder. The confirmation run checks each. No real Claude Code
  session has been run through the adapter, and no cohort of any kind.
- Nothing in `sandbox/agent/` has been built or run: the image build, the
  `@playwright/mcp` binary name and flags, the internal network, the proxy
  inside Docker and the DNS behaviour.
- The proxy and the adapter are unit-tested with local sockets and fake
  `claude` and `docker` commands only.
