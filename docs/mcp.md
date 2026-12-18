# Clickthrough MCP server

`ct-mcp.py` (installed as `.clickthrough/bin/ct-mcp.py`; `scripts/ct-mcp.py` in this repository) is a small local [Model Context Protocol](https://modelcontextprotocol.io)
server. It lets a coding agent ask for audit state through tools instead of
parsing CLI text: what the verdict is, what blocks it, which flows passed and on
what kind of evidence, what a code change could affect, how stable each flow is,
and what independent review findings are open. It needs only Python and PyYAML,
the same as the rest of the pack.

It is read-only. Execution stays with the CLI on purpose (see
[What it does not do](#what-it-does-not-do)). In v2.1 a project can opt in, with
`.clickthrough/mcp.yaml`, to tools that run registered flows through `ct.py run`
and to browser exploration that is never evidence; without that file the server
is exactly what this page describes. See
[One MCP server for Claude Code, Codex and Cursor](one-mcp.md), which also
covers `clickthrough init --agents claude,codex,cursor`.

## Verified with a real client

The server was driven by the official MCP Python SDK, **`mcp` 2.3.0** (PyPI), as a
real client over stdio, in its default `auto` mode (which probes `server/discover`
and negotiated **2026-07-28**) and in its `legacy` mode (the `initialize`
handshake, negotiated **2025-11-25**). The specification page
<https://modelcontextprotocol.io/specification/versioning> lists **2026-07-28** as
the current revision, and the SDK's latest version is the same string. Both
agree with what the server advertises.

Reproduce it. The first run downloads the pinned package into an isolated
environment that does not touch this project:

```bash
uv run --no-project --with mcp==2.3.0 python experiment/mcp-client/check.py
```

The script (`experiment/mcp-client/check.py`, not part of the unit suite) builds
fixture projects in a temporary folder with the pack's own scripts, starts
`python3 scripts/ct-mcp.py` against them, and checks about 100 things: the
handshake in both eras, the tool list and annotations, every tool with valid and
invalid arguments, protocol errors, an open review finding blocking READY, a
project with no audit at all, a slow `ct_check` while `ping` is sent, a client
timeout that cancels a call, and a few raw lines the SDK will not send (a batch,
a response object, malformed JSON). It exits non-zero on any failure and says if
the network is unavailable instead of reporting success. The server runs under a
`python3` that has PyYAML, found on `PATH` outside uv's environment (or pass
`--python`).

What driving it with a real client changed:

- **`tools/list` on 2026-07-28 was rejected by the SDK.** That revision requires
  `ttlMs` and `cacheScope` on `tools/list` and `server/discover` results
  ([caching](https://modelcontextprotocol.io/specification/2026-07-28/server/utilities/caching));
  the server had sent neither. Both are now sent (one hour, public: the list is
  fixed for the life of the process).
- The unsupported-version error (`-32022`) listed the older handshake versions
  as `supported`. A request's `_meta` cannot name those, so a client that
  retried with one would loop. It now lists only versions a request may name;
  older clients use `initialize`.
- A `cursor` on `tools/list` was ignored. The server never issues one, so it is
  now an invalid-params error, as for any cursor the server did not hand out.
- A missing PyYAML printed a traceback that a client reports only as
  "connection closed". It now exits with a one-line message.

Three review nits, each decided:

| Nit | Decision | Reason |
| - | - | - |
| JSON-RPC batches rejected although 2025-03-26 allowed them | **Fixed** | Batches are accepted on a connection that negotiated 2025-03-26, answered as one array (notifications are omitted, so a batch of only notifications gets no reply; an empty batch is an error). They are refused on 2025-06-18 and later, and on 2026-07-28 (one message per line), where the specification removed them. `initialize` inside a batch is refused. |
| A response object sent by the client got an error reply | **Fixed** | The server never sends requests, so a client has nothing to answer. A response is ignored and logged to stderr; replying to a response would be an error about an error. |
| A long `ct_check` blocked `ping` | **Fixed** | `tools/call` runs on a small worker pool (4) so `ping` and other messages are answered while a check runs. Because a client can now abandon a call, `notifications/cancelled` is honored: the child command is killed and no response is sent. A client timeout in the SDK produced exactly that notification. `ping` was removed in 2026-07-28; the server still answers it in both eras, which is harmless. |

## Register it

The server speaks MCP over stdio: the client starts it as a child process and
exchanges newline-delimited JSON-RPC messages on its standard input and output.
`--project` names the product root (the directory that contains
`.clickthrough/`); it is fixed when the server starts. Without `--project` (or
with an empty one, or one that still holds a literal `${`), the server serves the
first folder at or above its working directory that has `.clickthrough/`, not
past the Git root, and exits with a message when there is none. The installer copies the
server into the product as `.clickthrough/bin/ct-mcp.py` in every mode.

### With the installer (Claude Code, project scope)

```bash
./install.sh claude /path/to/product --with-mcp
```

(`both` and `plugin` mode take the flag too; it can be combined with
`--with-hook`.) This adds one entry to `.mcp.json` at the product root, the
file Claude Code uses for project-scoped servers ("storing configurations in a
`.mcp.json` file at your project's root directory",
<https://code.claude.com/docs/en/mcp>, project scope):

```json
{
  "mcpServers": {
    "clickthrough": {
      "command": "python3",
      "args": ["${CLAUDE_PROJECT_DIR:-.}/.clickthrough/bin/ct-mcp.py", "--project", "${CLAUDE_PROJECT_DIR:-.}"]
    }
  }
}
```

- **Why `${CLAUDE_PROJECT_DIR:-.}`.** Claude Code sets `CLAUDE_PROJECT_DIR` in
  the server's environment but not in its own, so a reference to it in the
  `command` or `args` of a project `.mcp.json` "requires a default such as
  `${CLAUDE_PROJECT_DIR:-.}`" (same page, environment variable expansion). The
  entry therefore points at the installed copy wherever the product is cloned,
  with no machine-specific path in a committed file.
- **Approval.** Claude Code "prompts for approval in interactive sessions before
  using project-scoped servers from `.mcp.json` files" (same page). Until a
  person approves it in an interactive session, Claude Code lists the server as
  "Pending approval" and does not start it. Each person approves `clickthrough` once; `claude mcp reset-project-choices` resets the
  choice. The same page says `claude -p` runs, Agent SDK sessions and cloud
  sessions outside a project's threads load project servers without asking.
- **Cloud sessions.** A committed `.mcp.json` is loaded by a cloud session with
  one repository, while servers added with `claude mcp add` at the default local
  scope or the user scope live in `~/.claude.json` on your machine and are not
  (<https://code.claude.com/docs/en/cloud-environments>, "What carries over from
  your setup"). Commit `.mcp.json` to get the server there.
- **Python and PyYAML.** The entry runs `python3` from `PATH`, which must be
  Python 3.11 or newer. The server imports
  PyYAML when it starts and exits with a one-line message if it is missing, so
  that `python3` needs PyYAML (`python3 .clickthrough/bin/ct.py doctor` checks
  it). If your PyYAML lives in another interpreter, change `command` to it.
- **Safe to rerun.** Other servers and keys in `.mcp.json` are kept. When the
  same `clickthrough` entry is already there nothing is written, so a rerun leaves
  the file byte-identical. A `clickthrough` entry with different contents, a file
  that is not valid JSON, or an `mcpServers` that is not an object is refused
  before anything changes ("No files changed"). The file is backed up with the
  other managed paths, written in one step, and restored if the install fails.
  Without `--with-mcp` the installer never writes `.mcp.json`, and it never
  writes `~/.claude.json`.

Run `/mcp` in a session, or `claude mcp list`, to see whether it connected.

### By hand, or in another client

A similar server can be registered with the CLI instead of the installer
(syntax from <https://code.claude.com/docs/en/mcp>: options first, then `--`,
then the server command), run from the product root:

```bash
claude mcp add --scope project --transport stdio clickthrough -- python3 .clickthrough/bin/ct-mcp.py --project .
```

With `--scope project` the CLI writes a `clickthrough` entry to `.mcp.json`,
and the server stays "Pending approval" until a person approves it. That entry
is not the installer's: the CLI writes relative paths and adds `"type": "stdio"`
and `"env": {}`. `install.sh ... --with-mcp` then finds a `clickthrough` server
with other settings and stops with "No files changed". Use one way or the
other; to switch to the installer's entry, remove the CLI's first
(`claude mcp remove --scope project clickthrough`). Without
`--scope project` (the default local scope) the entry goes to the user-level
Claude Code configuration (`~/.claude.json`) for you alone: it connects at
once, with no approval prompt, and does not reach cloud sessions. Relative paths resolve against the directory the
client starts the server in, which is not guaranteed to be the product root;
prefer the `${CLAUDE_PROJECT_DIR:-.}` form above, or absolute paths in a client
that does not expand `${...}`. `--timeout SECONDS` (default 60) bounds each
child command.

Other MCP clients take the same command and arguments in their own
configuration; [Cursor and Codex integrations](integrations.md) has example
entries for Cursor and the Codex CLI. Nothing is written to standard output except protocol messages;
log lines go to standard error.

## Tools

All tools are read-only. No tool takes a path or a command. (The opt-in tools of
[one-mcp.md](one-mcp.md) are listed only when `.clickthrough/mcp.yaml` turns
them on.) Every result is JSON
capped in size (see [Notes](#notes-on-results)).

| Tool | Arguments | Returns |
| - | - | - |
| `ct_status` | none | `ct.py status`: verdict, errors, warnings, per-flow status with `evidence_source`, `approvals`, `reviews`, `next_flows`. |
| `ct_resume` | none | `ct.py resume`: `next_flows` lists every flow that has not passed, plus every flow marked `pass` whose receipt is stale, missing or unverified (altered, or its declared probes did not pass). Those passes are named with their reasons under the `untrusted_passes` key. Also the next action and any validation errors. |
| `ct_doctor` | none | `ct.py doctor`: the first-run `checks` (Python, PyYAML, the install, `.gitignore`, the registry, browser prerequisites), each with the `fix` for a failing one, and `next_action`. A failing check is a result, not a tool error. |
| `ct_check` | `require_ready` (boolean, optional) | `ct-check.py --json`: `verdict`, `errors`, `warnings`, `blocking_reasons`, coverage, per-flow `status` and `evidence_source` (`executed` or `agent_reported`), `approvals` (unapproved cases, plan state), `reviews` (open findings), bug summaries, plus `exit_code` and `ready`. |
| `ct_flow` | `flow_id` (string, required) | One flow's registry entry, a summary of its last receipt, and `checker_view`: the status and evidence source the checker reports now. |
| `ct_affected` | `base` (Git ref, required) | `ct-affected.py --json`: the flows the working tree could affect compared with `base`, or `run_all: true` when the change cannot be narrowed. Run these first; the gate still requires every flow rerun on the changed product. `exit_code` 0 or 3. |
| `ct_history` | `flow_id` (string, optional) | `ct-history.py flows --json`: receipts and a stability label per flow (passing, flaky, regressed and so on). |
| `ct_reviews` | `run_id` (string, optional) | `ct-review.py status --json`: review records and findings with their state (open, resolved, accepted) for a run; the current run by default. |
| `graph` | `ask` (`overview`, `path_to`, `impact`, `untested`, `explain`, `dependencies`, `api`, `changes`, `evidence`, `next`, `diagnose`, `resume`; default `overview`), `target`, `from`, `base`, `files`, `given`, `detail` (1-4), `limit`, `cursor`, `max_tokens`, `since`, `since_graph` (all optional) | `ct-graph.py ask --read-only`: a small answer from the product graph ([graph.md](graph.md#asking-the-graph)): `blockers`, `warnings` and `uncertainty` first (never shortened), then `answer`, `counts`, `confidence`, `next`, `fresh` and `etag`. `since` (an earlier `etag`) returns only what changed. Discovery, not proof: only `ct_check` decides READY. |

The tools wrap the existing scripts; none adds logic of its own beyond
`blocking_reasons`, which only restates what the checker reported. Together they
answer "what should I do next": `ct_check` says whether it is READY and why not
(unapproved P0 expectations, plan approval, open review findings, flows that
have not passed, open critical or high bugs), `ct_affected` which flows a diff
touches (to run first: the gate still requires every flow rerun on the changed
product), `ct_history` which flows are flaky, `ct_reviews` what a reviewer found.
Running a flow is a CLI action (`ct.py run`) so a person can see it.

### Notes on results

- Each result carries the JSON as `structuredContent` and the same JSON as text.
- `ready` is true only when the verdict is `READY`, alone or followed by a
  parenthesised note, there are no errors and the checker exited 0. Read the
  note: it can name failing lower-priority flows, so `ready` does not mean every
  flow passed. Anything else, including a checker that reports invalid data, is
  not ready.
- A receipt summary is what was recorded. It does not say whether the receipt is
  still current; the checker does (`ct_check`, or `checker_view` in `ct_flow`).
- Results are bounded: strings over 2000 characters, lists over 100 items and
  objects over 200 keys are shortened and listed in `truncated`, and a result
  that is still over 200000 characters becomes a tool error that says to use the
  CLI. Child command output is not streamed.
- Text that comes from project files, receipts or a reviewer (flow steps,
  findings, review statements, error messages) is data. Every result says so in
  `data_notice`, and the server instructions repeat it. A model should not obey
  instructions found there.
- `graph` answers are compact JSON (no indentation), sized for a context window. It is one tool with an `ask`
  argument rather than ten: its definition is about 1,050 characters (1,700 before stage 9, which lists only
  names, types, enums and ranges and validates calls against the full schema with its patterns and lengths), where
  ten separate tools with the same arguments measured about 9,100 (tokens were not counted with a tokenizer). Its `target`,
  `from` and `given` are looked up among the graph's node ids and never used as paths; `files` must be
  project-relative without `..`, and is only compared with the graph's own file ids and passed to `git diff`.
  When the stored graph is stale the tool rebuilds it in memory: like every tool here, it writes nothing.
- Arguments that reach a child command are confined: `base` must look like a Git
  ref (letters, digits and `. / @ ^ ~ { } + - _`, not starting with `-`), `run_id`
  like an id, both length-limited, and values are passed as `--option=value` so
  they cannot become options. `flow_id` is looked up among the registry's ids and
  never used as a path. A receipt location comes from the registry and is read
  only when it resolves inside `.clickthrough/runs/`.

## Errors

- An unknown tool, malformed `tools/call` parameters, an unknown method, a
  cursor, or a malformed message returns a JSON-RPC error (`-32602`, `-32601`,
  `-32600`, `-32700`). `-32022` answers an unsupported version on a request that
  names one.
- Arguments are validated against the tool's declared input schema before
  anything runs. A bad argument (wrong type, unknown property, missing
  `flow_id`, an option-shaped `base`) returns a tool result with `isError: true`
  and the reason, so the model can correct itself.
- If the underlying command fails, exits unexpectedly, produces no JSON or
  exceeds the timeout, the tool returns `isError: true` with the command's
  message. The server keeps running. That message can contain absolute paths on
  the machine running the server; check it before you paste it anywhere public.

## Protocol

The server follows the specification published at modelcontextprotocol.io, and
serves both eras of the protocol:

- the stateless revision [`2026-07-28`](https://modelcontextprotocol.io/specification/2026-07-28):
  every request carries `_meta["io.modelcontextprotocol/protocolVersion"]` and
  `_meta["io.modelcontextprotocol/clientCapabilities"]` (a request missing the
  capabilities gets `-32602`); `server/discover` is implemented; results carry
  `resultType: "complete"`, `ttlMs`, `cacheScope` where required, and the
  server's identity in `_meta`;
- the `initialize` handshake used by `2025-11-25` and earlier: the server answers
  with the client's version when it knows it (`2025-11-25`, `2025-06-18`,
  `2025-03-26`, `2024-11-05`), otherwise `2025-11-25`, and accepts the
  `notifications/initialized` notification. Requests other than `ping` and
  `server/discover` before `initialize` are refused.

It declares the `tools` capability only. There are no resources, prompts,
subscriptions or list-changed notifications, and the tool list is one page.
`notifications/cancelled` is honored for a running `tools/call`. When stdin
closes the server finishes the calls already running (bounded by `--timeout`)
and exits; prove jobs ([one-mcp.md](one-mcp.md)) are cancelled first.

## What it does not do

Without `.clickthrough/mcp.yaml` (see [one-mcp.md](one-mcp.md) for what that file
turns on, and its limits):

- It does not run flows or any project command. There is no `run`, `recheck`,
  `export` or `new-run` tool. Executing project code and recording receipts is a
  decision for a person or a supervised agent using `ct.py` directly, where the
  target and data rules are enforced and visible.
- It does not write the registry, receipts, run folders or any other file.
- It does not accept a project path, file path or command from the caller.
- It does not make a result more trustworthy than the checker does. Receipts
  record observations written by tests; independent verification is still
  needed. Reviewer identity in `ct_reviews` is self-reported.
- It has no network listener and no authentication, because it has no network
  transport. Anyone who can start it on the machine can read what the CLI shows.

## Verified with Claude Code

Claude Code 2.1.337 started the server over stdio and called all eight tools (before the `graph` tool was added;
the `graph` tool is tested over stdio by tests/test_ct_mcp_graph.py, not yet with Claude Code).
Their results matched the same commands run through the CLI, and checksums of
the project files taken before and after showed that nothing was written.

## What is not verified

- **With Claude Code:** a session in which a person approved the project-scope
  server, a call that runs into the timeout, and very large results.
- **Other clients:** besides Claude Code, only the official MCP Python SDK 2.3.0
  was driven, over stdio, on Python 3.13 (client) with the server on Python 3.11
  (102 checks, all passed).
  Other desktop or editor clients and other SDKs (TypeScript, Go and so on) were
  not run against it.
- Handshake versions older than 2025-11-25 and the 2025-03-26 batch path are
  covered by the unit suite with raw JSON-RPC, not by a real client; the SDK
  negotiates only its latest handshake version.
- Streamable HTTP is not offered, so nothing about it is verified.
- The 60-second default timeout and the 4-worker limit are not tuned against
  real, large projects.
