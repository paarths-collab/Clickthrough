# Cursor and Codex integrations

Clickthrough's rules block, read-only MCP server and "check before done" hook
were first built for Claude Code. This page says how to switch each one on in
Cursor and in the OpenAI Codex CLI, and how much of that has been checked.

Everything here is opt-in. The installer copies the scripts into
`.clickthrough/bin/` in every mode, as it does for the Claude Code hook and the
MCP server, but it never creates or changes a file under `.cursor/` or
`.codex/` unless you ask for the MCP server with `--agents` (below). Nothing
else below runs until you copy an example from `integrations/` into place
yourself.

**One MCP server for all three clients (v2.1).** With the package installed,
`clickthrough init MODE . --agents claude,codex,cursor` registers the same
server, `clickthrough mcp`, in `.mcp.json`, `.cursor/mcp.json` and
`.codex/config.toml`, keeping other entries and refusing symlinks
([one-mcp.md](one-mcp.md)). That entry holds no path, so it works from a
subfolder and in a client that expands no `${...}`. It has not been run inside
Codex or Cursor (not live-tested); the examples in `integrations/` are
unchanged.

## What was checked, and what was not

- The file formats were checked against the official documentation on
  2026-12-09 (sources at the end). None of those pages shows a date or a
  version number, so the date of reading is the only version there is.
- Every `cursor.com/docs/...` address answered `308` and redirected to a page
  under `docs.grok.com/build/agents-window/`, titled "Grok Build", that keeps
  Cursor's file names (`.cursor/hooks.json`, `.cursor/mcp.json`,
  `.cursor/rules/`). The Cursor facts below come from those pages. If your
  Cursor build differs, doubt the Cursor column first.
- The `developers.openai.com/codex/...` addresses redirected to pages under
  `learn.chatgpt.com/docs/` titled Codex.
- **Nothing was run inside Cursor or Codex.** `cursor-agent` 2026.11.22 was
  installed on the test machine, but `cursor-agent status` answered
  "Not logged in", and starting an agent needs a sign-in, so no Cursor session,
  hook or MCP connection was exercised. The Codex CLI was not installed.
  Whether each harness accepts these files exactly as written, and what the
  agent does with a follow-up, is unverified.
- What was run is our side of each contract, in `tests/test_integrations.py`:
  the example files parse, the Cursor rule equals the rules template, the example
  hook commands run through `sh`, and the finish check answers stop events
  shaped as the documentation describes them with the gate's verdict set to
  READY, NOT READY and CANNOT TELL, with the gate missing, hanging or printing
  garbage, and with malformed input.

## What works

| Piece | Claude Code | Cursor | Codex CLI |
| :- | :- | :- | :- |
| Skills (`ct-*`) | `.claude/skills/` (installer) | `.agents/skills/` (installer, `cursor` mode) | `.agents/skills/` (installer, `codex` mode) |
| Rules block | `CLAUDE.md` (installer) | `AGENTS.md` (installer), or the project rule `integrations/cursor/clickthrough.mdc` | `AGENTS.md` (installer) |
| Read-only MCP server | `--with-mcp` ([MCP server](mcp.md)) | `integrations/cursor/mcp.example.json` | `integrations/codex/config.example.toml` |
| One MCP server, `clickthrough mcp` (v2.1, package) | `--agents claude` writes `.mcp.json` | `--agents cursor` writes `.cursor/mcp.json` (not live-tested) | `--agents codex` writes `.codex/config.toml` (not live-tested) |
| Check before "done" | `Stop` hook, `--with-hook` ([hooks](hooks.md)) | `stop` hook, `integrations/cursor/hooks.example.json`; it cannot stop the turn, it sends one follow-up message | `Stop` hook, `integrations/codex/hooks.example.json`; a block continues the turn |

## The finish check: `ct-agent-hook.py`

Both hook examples run `.clickthrough/bin/ct-agent-hook.py`, with
`--harness cursor` or `--harness codex`. It turns the harness's stop event into
the event `ct-hook.py` reads, runs `ct-hook.py`, and writes the answer in the
harness's format. The checking, the "at most once per product state" memory and
the state file are the Claude Code hook's own ([hooks](hooks.md), "What it
checks"); the adapter adds no check. In a multi-root Cursor workspace it checks
the project whose copy of the script is running, when that is one of the roots,
and otherwise the first root with a registry.

| Situation | Cursor answer | Codex answer |
| :- | :- | :- |
| Stale or failing flows (the gate says NOT READY or CANNOT TELL because evidence no longer holds) | `{"followup_message": ...}` naming the flows and the one command that reruns them, once per product state | `{"decision": "block", "reason": ...}`, the same text, once per product state |
| Nothing stale or failing (the gate may say READY, or CANNOT TELL because flows are untested) | `{}` | `{}` |
| The check could not run: no checker, no `ct-hook.py`, a crash, a timeout, unreadable output, or audit data with errors | `{}`; a CANNOT TELL note on standard error | `{"systemMessage": "Clickthrough: CANNOT TELL ..."}`, which Codex shows to the user |
| The stop event is not a JSON object, or a field it relies on has the wrong type | as above, CANNOT TELL; nothing is run | as above, CANNOT TELL; nothing is run |
| Already continued: Cursor `loop_count` above 0, or `status` not `completed`; Codex `stop_hook_active` true | `{}`; nothing is run | `{}`; nothing is run |

Guarantees:

- **It never says READY.** Its answers are a block naming flows, a CANNOT TELL
  note, or nothing. The release verdict comes only from
  `python3 .clickthrough/bin/ct-check.py --json --require-ready`, in a fresh
  session or in CI. The hook runs the checker with `--json` and nothing else,
  and changes none of the gate's options.
- **It never blocks for something it could not check.** A check that could not
  run is CANNOT TELL, is not remembered, and is checked again at the next stop.
- **It never blocks forever.** It blocks at most once per product state, never
  when the harness says the turn was already continued, and the Cursor example
  sets `loop_limit` to 1. `ct-hook.py` is cut off after `CT_AGENT_HOOK_TIMEOUT`
  seconds (default: `CT_HOOK_TIMEOUT` plus 15, so 45), and the checker inside
  it after `CT_HOOK_TIMEOUT` (30). On macOS and Linux, cutting off `ct-hook.py`
  also stops the checker it started. The examples' `timeout` (60 seconds) is the
  outer limit while the adapter's limit stays below it: if you raise
  `CT_HOOK_TIMEOUT` above 45 or `CT_AGENT_HOOK_TIMEOUT` above 60, raise the
  example `timeout` too.
- **It always exits 0.** Both harnesses treat exit code 2 from a stop hook as
  "continue": Codex uses standard error as the continuation prompt, and Cursor
  documents exit 2 as a block. `python3` itself exits 2 when it cannot open a
  script, so both example commands end in `|| echo ...`: a missing or deleted
  script still answers JSON with exit 0, `{}` for Cursor and for Codex a
  `systemMessage` saying the check did not run.
- Its only write is `ct-hook.py`'s `.clickthrough/runs/hook-state.json`. It
  makes no model calls and never runs the project's tests.

The `python3` the hook runs needs PyYAML, as for the rest of the pack
(`python3 .clickthrough/bin/ct.py doctor` checks it). Without it the result is
CANNOT TELL, not a block.

## Cursor

What the documentation says (Grok Build pages, see above):

| Feature | Documented | What Clickthrough provides |
| :- | :- | :- |
| Project rules | `.cursor/rules/*.mdc`, version-controlled; front matter `description`, `globs`, `alwaysApply`; with `alwaysApply: true` the rule is in every chat and the other two are ignored; a plain `.md` file in `.cursor/rules` is ignored | `integrations/cursor/clickthrough.mdc`: `alwaysApply: true` and the exact text of `templates/rules-snippet.md` |
| `AGENTS.md` | Plain markdown in the project root, no metadata | Already written by the installer |
| Legacy `.cursorrules` | Not mentioned on the rules page | Not provided |
| MCP | `.cursor/mcp.json` (project) and `~/.cursor/mcp.json`; top-level `mcpServers`; a stdio entry has `type` (`"stdio"`), `command`, `args`, `env`, `envFile`; `${workspaceFolder}` (the folder that holds `.cursor/mcp.json`), `${env:NAME}` and `${userHome}` are expanded in `command`, `args`, `env`, `url` and `headers`. The working directory of a stdio server is not stated | `integrations/cursor/mcp.example.json` |
| Hooks | `.cursor/hooks.json` (project; commands run from the project root) and `~/.cursor/hooks.json`; `"version": 1`; per entry `command` ("shell string, absolute path, or relative path"), `timeout` in seconds, `loop_limit` (stop hooks; default 5), `failClosed` (default `false`) | `integrations/cursor/hooks.example.json` |
| `stop` event | Input: the common fields (`conversation_id`, `generation_id`, `hook_event_name`, `workspace_roots`, ...) plus `status` (`completed`, `aborted`, `error`) and `loop_count`. Output: only `followup_message`, submitted as the next user message. Exit 0 uses the output, 2 blocks, other codes fail open. Environment: `CURSOR_PROJECT_DIR`, and `CLAUDE_PROJECT_DIR` as an alias | `ct-agent-hook.py --harness cursor` |
| Claude Code hooks | Hooks in `.claude/settings.json`, `.claude/settings.local.json` and `~/.claude/settings.json` are loaded too, on by default ("Third-Party Imports"); a Claude `Stop` hook that returns `decision: "block"` becomes a follow-up | See step 4 below |

Unverified: whether anything shows a `stop` hook's standard error to the user
(the CANNOT TELL note goes there because `stop` has no output field for the
user); whether a new `hooks.json` or `mcp.json` needs a restart or a reload of
the window; and whether the `cursor-agent` CLI, which the MCP page calls the
"legacy Cursor CLI", reads the same files. Forum reports describe
`followup_message` not being acted on in some versions and on Windows.

Switch it on:

1. `./install.sh cursor /path/to/project` puts the skills in `.agents/skills/`,
   the rules block in `AGENTS.md` and the scripts in `.clickthrough/bin/`.
2. Rules, only if you prefer a Cursor rule to `AGENTS.md`: copy
   `integrations/cursor/clickthrough.mdc` to `.cursor/rules/clickthrough.mdc`.
   Do not keep both, or the same block loads twice.
3. MCP: copy `integrations/cursor/mcp.example.json` to `.cursor/mcp.json`, or
   add its `clickthrough` entry to the file you have. `--project` is fixed when
   the server starts, as in [MCP server](mcp.md). With the package installed,
   `clickthrough init cursor . --agents cursor` writes a `clickthrough mcp`
   entry instead, which needs no `${workspaceFolder}` ([one-mcp.md](one-mcp.md)).
4. Finish check: add the `stop` entry from
   `integrations/cursor/hooks.example.json` to `.cursor/hooks.json`. If the
   project's `.claude/settings.json` already has the Clickthrough `Stop` hook
   (`install.sh ... --with-hook`) and third-party imports are on, Cursor
   already runs that one; adding this entry too would run the check twice.

Turn it off by deleting the `stop` entry and the `clickthrough` server entry.

## Codex CLI

| Feature | Documented | What Clickthrough provides |
| :- | :- | :- |
| `AGENTS.md` | `AGENTS.override.md` or `AGENTS.md` in `~/.codex` (or `CODEX_HOME`), then one file per directory from the project root (usually the Git root) down to the working directory, later files taking precedence; combined size limit `project_doc_max_bytes`, 32 KiB by default | Already written by the installer |
| MCP | `[mcp_servers.<name>]` in `~/.codex/config.toml`, or in `.codex/config.toml` of a trusted project; `command` required; `args`, `env`, `env_vars`, `cwd`, `startup_timeout_sec` (10), `tool_timeout_sec` (60), `enabled`, `enabled_tools` optional; `codex mcp add <name> -- <command>` writes it. `${...}` expansion is not documented | `integrations/codex/config.example.toml`, with `<project>` to replace by an absolute path |
| Hooks | On by default (`[features] hooks = false` turns them off). `hooks.json` in `/etc/codex/`, `$CODEX_HOME/` or a trusted project's `.codex/`, or inline `[hooks]` in `config.toml`. Event, then matcher group, then handlers with `type`, `command`, `timeout` (seconds; 600 by default), `statusMessage`. Commands run in the session's working directory; the page's examples find repository files with `git rev-parse --show-toplevel`. Hooks that are not managed must be reviewed and trusted with `/hooks` before they run, and a changed hook is skipped until it is trusted again | `integrations/codex/hooks.example.json` |
| `Stop` event | Input: `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `model`, `turn_id`, `stop_hook_active`, `last_assistant_message`. Output: JSON on standard output with exit 0; `{"decision": "block", "reason": ...}` continues the turn with `reason` as the new prompt; `systemMessage` is a common field; exit 2 with a reason on standard error also continues | `ct-agent-hook.py --harness codex` |

Unverified: the hooks page shows commands with `$(...)` but does not say they
run through a shell; it does not show `{}` as a Stop answer (it says exit 0 with
no output is a success and that Stop expects JSON, and `{}` is JSON); it does not
say what Codex does when a Stop hook exits 1 or times out; and it does not say
where a stdio MCP server starts when `cwd` is not set.

Switch it on:

1. `./install.sh codex /path/to/project` puts the skills in `.agents/skills/`,
   the rules block in `AGENTS.md` and the scripts in `.clickthrough/bin/`.
2. MCP: add the table from `integrations/codex/config.example.toml` to
   `~/.codex/config.toml` with `<project>` replaced by the product's absolute
   path, or run the `codex mcp add` command shown in that file. A project's
   `.codex/config.toml` also works when Codex trusts the project, but an
   absolute path there is specific to one machine. With the package installed,
   `clickthrough init codex . --agents codex` writes a `clickthrough mcp` table
   there with no path ([one-mcp.md](one-mcp.md)); Codex still reads it only once
   the person trusts the project.
3. Finish check: add the `Stop` entry from
   `integrations/codex/hooks.example.json` to the project's `.codex/hooks.json`
   (trusted projects only) or to `~/.codex/hooks.json`. The command looks for
   `.clickthrough/bin/ct-agent-hook.py` from the session's working directory up
   to the Git root (`git rev-parse`) and no higher, so an install in a subfolder
   of a repository works when Codex runs in that folder or below it. When it
   finds none (Codex runs above the install, outside a Git checkout, or in a
   project without Clickthrough, which a `~/.codex/hooks.json` entry also
   covers) it answers with a `systemMessage` saying the check did not run.
   Start Codex, open `/hooks`, and review and trust the new hook.

Turn it off from `/hooks`, or delete the entry and the `[mcp_servers.clickthrough]`
table.

## Keeping the Cursor rule current

`integrations/cursor/clickthrough.mdc` is generated from
`templates/rules-snippet.md` by `integrations/render-cursor-rule.py`. After
editing the template, run `python3 integrations/render-cursor-rule.py --write`
in the pack; `tests/test_integrations.py` fails while the two differ. A
project that copied the rule earlier keeps its old copy: copy it again after
updating the pack.

## Sources

Read on 2026-12-09. No page gives a date or a version.

Cursor (each `cursor.com` address redirected with `308` to the Grok Build page
after the arrow):

- Hooks: <https://cursor.com/docs/hooks> -> <https://docs.grok.com/build/agents-window/hooks>
- Claude Code hooks in Cursor: <https://cursor.com/docs/reference/third-party-hooks> -> <https://docs.grok.com/build/agents-window/reference/third-party-hooks>
- Rules: <https://docs.grok.com/build/agents-window/rules>
- MCP: <https://docs.grok.com/build/agents-window/mcp>
- Reports of `followup_message` not being acted on: <https://forum.cursor.com/t/stop-hook-followup-message-not-captured-on-windows-execution-log-shows-despite-valid-json-on-stdout/155078>

Codex (each `developers.openai.com` address redirected with `308` to the page
after the arrow):

- Hooks: <https://developers.openai.com/codex/hooks> -> <https://learn.chatgpt.com/docs/hooks>
- AGENTS.md: <https://developers.openai.com/codex/guides/agents-md> -> <https://learn.chatgpt.com/docs/agent-configuration/agents-md>
- MCP: <https://learn.chatgpt.com/docs/extend/mcp?surface=cli>
