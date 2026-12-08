# Clickthrough MCP server

`scripts/ct-mcp.py` is a small local [Model Context Protocol](https://modelcontextprotocol.io)
server. It lets a coding agent ask for audit state through tools instead of
parsing CLI text: what the verdict is, what blocks it, what is left to run, and
what one flow's last receipt says. It needs only Python and PyYAML, the same as
the rest of the pack.

It is read-only. Execution stays with the CLI on purpose (see
[What it does not do](#what-it-does-not-do)).

## Register it

The server speaks MCP over stdio: the client starts it as a child process and
exchanges newline-delimited JSON-RPC messages on its standard input and output.
Point `--project` at the product root (the directory that contains
`.clickthrough/`). The project is fixed when the server starts.

Claude Code:

```bash
claude mcp add clickthrough -- python3 /path/to/clickthrough/scripts/ct-mcp.py --project /path/to/product
```

Other MCP clients take the same command and arguments in their configuration.
The common JSON form is:

```json
{
  "mcpServers": {
    "clickthrough": {
      "command": "python3",
      "args": ["/path/to/clickthrough/scripts/ct-mcp.py", "--project", "/path/to/product"]
    }
  }
}
```

Use the Python that has PyYAML installed. If the server is registered in the
product's own `.mcp.json`, `--project .` also works for clients that start
servers in the project directory; an absolute path is safer. `--timeout SECONDS`
(default 60) bounds each child command.

Nothing is written to standard output except protocol messages. Log lines go to
standard error.

## Tools

All tools are read-only and take no path arguments.

| Tool | Arguments | Returns |
| - | - | - |
| `ct_status` | none | `ct.py status`: verdict, errors, warnings, per-flow status, `next_flows`. |
| `ct_resume` | none | `ct.py resume`: flows that have not passed, the next action, and errors that make earlier passes untrustworthy. |
| `ct_doctor` | none | `ct.py doctor`: Python and PyYAML versions and the required audit files that are missing. Missing files are a result, not a tool error. |
| `ct_check` | `require_ready` (boolean, optional) | `ct-check.py --json`: `verdict`, `errors`, `warnings`, `blocking_reasons`, coverage, flow and bug summaries, plus `exit_code` and `ready`. |
| `ct_flow` | `flow_id` (string, required) | One flow's registry entry and a summary of its last receipt (status, run, time, assertion counts, failed expectations, artifact count). |

Notes on results:

- Each result carries the JSON as `structuredContent` and the same JSON as text.
- `ready` is true only when the verdict is exactly `READY`, there are no errors
  and the checker exited 0. Anything else, including a checker that reports
  invalid data, is not ready. `blocking_reasons` lists the verdict, errors,
  flows that have not passed and open critical or high bugs.
- A receipt summary is what was recorded. It does not say whether the receipt is
  still current; `ct_check` does.
- `flow_id` is looked up among the ids in the registry. It is never used to build
  a path. The receipt location comes from the registry and is read only when it
  resolves inside `.clickthrough/runs/`.

## Errors

- An unknown tool, malformed `tools/call` parameters, an unknown method, or a
  malformed message returns a JSON-RPC error (`-32602`, `-32601`, `-32600`,
  `-32700`).
- Arguments are validated against the tool's declared input schema before
  anything runs. A bad argument (wrong type, unknown property, missing
  `flow_id`) returns a tool result with `isError: true` and the reason, so the
  model can correct itself.
- If the underlying command fails, exits unexpectedly, produces no JSON or
  exceeds the timeout, the tool returns `isError: true` with the command's
  message. The server keeps running.

## Protocol

The server was written against the MCP specification published at
modelcontextprotocol.io. It serves both eras of the protocol:

- the stateless revision `2026-07-28`: every request carries
  `_meta["io.modelcontextprotocol/protocolVersion"]` and
  `_meta["io.modelcontextprotocol/clientCapabilities"]`; `server/discover` is
  implemented; an unsupported version gets error `-32022`;
- the `initialize` handshake used by `2025-11-25` and earlier: the server answers
  with the client's version when it knows it, otherwise `2025-11-25`, and
  accepts the `notifications/initialized` notification. Requests other than
  `ping` and `server/discover` before `initialize` are refused.

It declares the `tools` capability only. There are no resources, prompts,
subscriptions or list-changed notifications. Requests are handled one at a time,
so a call that is running cannot be cancelled before its timeout.

## What it does not do

- It does not run flows or any project command. There is no `run`, `recheck`,
  `export` or `new-run` tool. Executing project code and recording receipts is a
  decision for a person or a supervised agent using `ct.py` directly, where the
  target and data rules are enforced and visible.
- It does not write the registry, receipts, run folders or any other file.
- It does not accept a project path, file path or command from the caller.
- It does not make a result more trustworthy than the checker does. Receipts
  record observations written by tests; independent verification is still
  needed.
- It has no network listener and no authentication, because it has no network
  transport. Anyone who can start it on the machine can read what the CLI shows.
