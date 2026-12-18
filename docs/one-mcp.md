# One Clickthrough MCP server for Claude Code, Codex and Cursor

Status: v2.1, unreleased. Not part of the 2.0 line.

One local MCP server, `clickthrough mcp` (the [package](package.md) command; the
same `ct-mcp.py` as [MCP server](mcp.md)), is what Claude Code, Codex and Cursor
all start, with the same command, over stdio. Every client reads and writes the
same project record in `.clickthrough/`. There is no login, no account and no
API key: the server is a child process of the client and has no network
listener.

## Install it for every client at once

```bash
clickthrough init both . --agents claude,codex,cursor
```

(`--agents` takes any of the three, comma-separated, with any mode;
`install.sh MODE PROJECT --agents=claude,codex,cursor` does the same.) It adds
one entry, `clickthrough mcp`, to each client's project file:

| Client | File | Entry |
| - | - | - |
| Claude Code | `.mcp.json` | `"clickthrough": {"type": "stdio", "command": "clickthrough", "args": ["mcp"]}` under `mcpServers` |
| Cursor | `.cursor/mcp.json` | `"clickthrough": {"command": "clickthrough", "args": ["mcp"]}` under `mcpServers` |
| Codex | `.codex/config.toml` | `[mcp_servers.clickthrough]` with `command = "clickthrough"`, `args = ["mcp"]`, `startup_timeout_sec = 20`, `tool_timeout_sec = 120` |

- **No path in any entry.** With no `--project`, the server serves the first
  folder at or above the folder it was started in that has `.clickthrough/`,
  and stops at the Git root. A client starts its server in the folder it was
  started in, which can be a subfolder of the project, so a relative path or a
  `${...}` the client does not expand would break; this does not. A
  `--project` value that is empty or still holds a literal `${` is treated the
  same way.
- **Other entries are kept.** Other servers and keys stay. A `clickthrough`
  entry with other settings, a file that does not parse, or an `mcpServers` /
  `mcp_servers` that is not an object or table is refused before anything
  changes ("No files changed"). An identical entry is not rewritten, so a rerun
  leaves each file byte for byte as it was (Cursor ties its approval to the
  entry). The `--with-mcp` entry in `.mcp.json` is the same server and is kept
  as it is; `--agents` and `--with-mcp` cannot be given together.
- **Codex's TOML** is appended to as text, so its comments and layout stay;
  the result is parsed again and must say exactly what the old file said plus
  the new table, or nothing is written. When the installer's Python has no TOML
  reader (before 3.11) the table is printed for you to add, not written.
- **Never through a symlink.** A symlink anywhere in `.mcp.json`,
  `.cursor/mcp.json` or `.codex/config.toml` (the file or its folder) is
  refused before any change. The files are written with the installer's `put`
  helper, which opens every folder without following links, so a link put in
  place after that check is refused too. They are backed up with the other
  managed paths and restored if the install fails.
- **Approval and trust are printed, never written**: they live in each
  person's home folder and are each person's decision. Claude Code asks once
  to approve a project server; Codex reads `.codex/config.toml` only in a
  project the person trusts; Cursor asks to approve it
  (`cursor-agent mcp enable clickthrough`). Nothing is written to
  `~/.claude.json`, `~/.codex/` or `~/.cursor/`.
- **`clickthrough` must be on the PATH the client sees.** The installer says so
  when it is not. A clone without the package can keep using `--with-mcp`
  (Claude Code) or the examples in `integrations/`.

## What the server offers

Without `.clickthrough/mcp.yaml` it is exactly the read-only server of
[MCP server](mcp.md): nine tools, nothing written. The file is the person's
opt-in to more groups: prove, explore and notes. It is read once when the server starts, so every
client that starts the server on the project gets the same tools; a change
needs a restart of the server.

```yaml
# .clickthrough/mcp.yaml
prove:
  runner: "python3 {test_file}"  # how one flow's test runs; split into words, never run by a shell
  timeout: 300                   # seconds per flow (1 to 3600, default 300)
  environment: "local dev stack" # optional, non-secret; recorded in each receipt
explore:
  enabled: true                  # start Microsoft's Playwright MCP; its tools appear as explore_*
  start_timeout: 30              # optional: seconds to wait for it at the first tool list (default 30)
notes:
  enabled: true                  # add_note: a note on a run's timeline (docs/capture-timeline.md)
```

`runner` can also be a list of words. It must name `{test_file}` (so each flow
runs its own test, which `ct.py run` binds in the receipt) and start with a
program. A file with a problem leaves that group off; the server logs why and
`ct_doctor` reports it as the `mcp.yaml` check.

### Prove: run and check through the existing paths

| Tool | Arguments | What it does |
| - | - | - |
| `run_journey` | `flow_id`, `wait_seconds` (0 to 55, default 20) | Runs one flow registered in `flows.yaml` through `ct-parallel.py --new-run --target local --update FLOW -- RUNNER`, which runs `ct.py run`. |
| `rerun_affected` | `base` (a Git ref), `wait_seconds` | `ct-parallel.py --affected-since BASE`: `ct-affected.py` selects the flows the working tree could affect (every flow when it cannot narrow the change), and each runs as above. |
| `run_status` | `job_id`, `wait_seconds` (default 0) | The job's state (`queued`, `running`, `done`, `failed`, `cancelled`), its last progress lines and, when it ended, the batch summary and each flow's receipt. |
| `run_cancel` | `job_id` | Stops a queued or running job and everything it started. |
| `check_outcome` | `flow_id` | Runs the outcome probes the flow declares, once, now, through `ct_probe.plan` and `ct_probe.run_phase` (the code `ct.py run` uses after a test), and reports what each saw. Records nothing; not evidence. |
| `ready_check` | none | `ct-check.py --require-ready`: `verdict`, `ready` (true only for READY with no errors), `blocking_reasons`, `errors`, `exit_code`. Read-only. |

- **Only registered flows, no command text.** A flow id must have an id's shape
  (letters, digits, `.`, `_`, `-`, not starting with `-`) and be registered
  with a `test_file`; anything else is refused before anything runs. Every
  input schema refuses extra arguments, so there is no way to pass a command,
  an option or a path. The command comes only from `mcp.yaml`.
- **The CLI's rules apply.** Because each flow is an ordinary `ct.py run`, the
  receipt, the registry update, `registry_lock`, the stack lock that `ct-env.py`
  honours (`reset`, `seed`, `up`, `down` refuse while a batch runs), the
  target's `isolation`, the probes and the binding of the test file are the
  CLI's. Flows run on the `local` target only; a flow declared for another
  target is refused.
- **Long runs.** Both run tools return the result when the batch ends within
  `wait_seconds`; otherwise they return the job id and `run_status` follows it.
  Job records are kept in `.clickthrough/jobs/` (git-ignored by its own
  `.gitignore`), so another server can read a job's state; only the server that
  started a job can cancel it.
- **Cancellation.** A job runs `ct-parallel.py` in a session of its own with a
  fresh owner token in `CT_OWNER_TOKENS` (the cancel-lifecycle work in
  `ct_core`). `run_cancel` sends SIGTERM to `ct-parallel.py`, which stops each
  `ct.py run` and what its test started; whatever is left in its process group
  after the grace period is killed, and `stop_owned` then stops every process
  that still carries the job's token, also one that left for a session of its
  own. Cancelling the `tools/call` request that is waiting on a job
  (`notifications/cancelled`) cancels the job. When the client closes the
  server's input, or stops the server with SIGTERM or SIGHUP, the server
  cancels its running jobs before it exits. A server killed with SIGKILL cannot
  do that: its batch then runs on until each flow ends or reaches its timeout.

### Notes: a note on a run's timeline

With `notes: {enabled: true}`, the server has one more tool, `add_note`
(arguments `run`, `text`, and optionally `flow_id` and `step`). It runs
`ct.py note --author agent` in a child process, so the rules are that
command's own: the folder must be a `ct.py check` result or a run under
`.clickthrough/runs/`, never through a symlink, and credentials in the text are
redacted before it is stored. The note shows in the timeline of the run's
`report.html`, the dashboard and `ct.py export`. It is an annotation, never
evidence: it changes no receipt and no result. See
[capture-timeline.md](capture-timeline.md#notes).

### Concurrency: one project, several clients

Two clients mean two server processes on one project. Prove jobs take an
exclusive lock, `.clickthrough/jobs/prove.lock`, so batches from different
servers run one after the other; a waiting job reports `queued`. Inside a batch
the existing locks still apply. Each batch writes a new run folder and each flow
a new attempt folder, so no receipt is overwritten. The read-only tools need no
lock.

### Explore: a browser to look around in, never evidence

With `explore: {enabled: true}`, the server starts Microsoft's Playwright MCP
as a child when a client first lists or calls tools (a client that only sends
`initialize` or `server/discover` starts nothing):

```text
npx -y @playwright/mcp@0.0.87 --headless --isolated --output-dir .clickthrough/explore/<session>
```

in `.clickthrough/explore/<session>/`, and passes its tools through, each
renamed `explore_<name>` (for example `explore_browser_navigate`,
`explore_browser_snapshot`) and described as exploration. Its
`browser_run_code_unsafe` tool, which runs code in Node.js outside the page, is
not passed through. The Playwright MCP drives a browser it must be able to
launch on the machine; Clickthrough does not install one for it.

Every explore call is appended to `.clickthrough/explore/<session>/log.jsonl`
with `"label": "exploration"` and `"evidence": false`, the tool name, the
arguments and the result text (both redacted with the receipts' redaction), and
the number of images, which are not stored. The folder has its own
`.gitignore` of `*`.

Exploration can never count:

- No explore tool writes a run, a receipt or the registry.
- `ct-check.py` and `ct-history.py` read receipts from `.clickthrough/runs/`
  only, and `ct_core.evidence_errors` now refuses a receipt under
  `.clickthrough/explore/`, and an artifact under it named in any receipt
  ("exploration is never evidence"), so such a receipt cannot make READY.
- `ct.py run --artifact` and `ct.py record --observations` / `--artifact`
  refuse a file under `.clickthrough/explore/` before anything runs.

Without Node.js and `npx`, or when the package cannot be fetched or does not
answer its handshake within `start_timeout`, the explore tools are absent for
the life of that server; every other tool works. `ct_doctor` (and
`clickthrough doctor`) says why: the `explore` check when `npx` is missing (fix:
install Node.js 18 or newer), the `explore-server` check when the child did not
start. The first start downloads the package, so it can take longer than later
ones.

**Licence.** `@playwright/mcp` is Apache-2.0 (npm registry metadata for 0.0.87,
read 2026-12-17). It is not vendored or redistributed: `npx` downloads it on
first use, from the npm registry the machine is set up for.

## What was tested, and what was not

- `tests/test_ct_mcp_one.py` drives the server over the real MCP stdio
  protocol: each prove tool; `run_journey` refusing unregistered flows and any
  extra argument; explore tools passed through and logged; a receipt or
  artifact under `.clickthrough/explore/` refused by the gate, and explore files
  refused by `ct.py run` and `ct.py record`; explore absent without `npx` (with
  the doctor message) and after a failed start, with the other tools working;
  `clickthrough init --agents` writing all three files without clobbering
  other entries or following symlinks; two server processes proving flows on
  one project with receipts and history valid; and cancelling a running
  `run_journey` (by `run_cancel`, by cancelling the request, by closing the
  server's input and by SIGTERM) leaving no process behind. The eight
  read-only tools and their tests were unchanged by this work (a ninth,
  `ct_issue_draft`, came later: [github-issue.md](github-issue.md)).
- The explore tests use a stand-in for the Playwright MCP, put on `PATH` as
  `npx`, because the test machine has no browser for it. The real
  `@playwright/mcp@0.0.87` was started once by hand on the build machine with
  the arguments above: it answered `initialize` (protocol 2025-06-18) and
  listed 25 `browser_*` tools, including `browser_run_code_unsafe`. No page was
  opened.
- **Codex and Cursor are not live-tested with this server.** The
  `clickthrough mcp` entries, the subfolder discovery and the prove and explore
  tools were not run inside Codex or Cursor; only the unit suite and the
  Playwright MCP start above were run. Claude Code was not run against them
  either.
- What the design relies on about the clients comes from an earlier check on
  the same day, against the eight-tool read-only server with `python3` entries
  and no login (Claude Code 2.1.351, Codex CLI 0.178.0, Cursor CLI
  2026.12.15): each client started the server and listed its tools; each
  started it in the folder the client was started in, so an entry with a
  relative path failed from a subfolder; the Cursor CLI did not expand
  `${workspaceFolder}` (so `integrations/cursor/mcp.example.json` works only in
  a client that does); Codex read a trusted project's `.codex/config.toml`;
  Codex and Cursor passed the server only a few environment variables; and
  Cursor asked for approval again when an entry changed. That check was not
  repeated for this change.
- Windows was not tested.
