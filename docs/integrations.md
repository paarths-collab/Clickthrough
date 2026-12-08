# Cursor and Codex integrations

Clickthrough's skills, rules block, MCP server and optional "check when the agent
finishes" hook were first built for Claude Code. This page says what works in
Cursor and in the OpenAI Codex CLI, how to switch each piece on by hand, and how
much of it has been checked.

Everything here is opt-in. The installer does not create any file under
`.cursor/` or `.codex/`, and nothing in `integrations/` runs until you copy it
into place yourself.

## Read this first: nothing was run inside Cursor or Codex

- The documentation was read on 2026-12-08 (sources below). The files in
  `integrations/` follow that documentation.
- **No Cursor or Codex session was started.** Neither product was launched, no
  hook was triggered by either harness, and no MCP server was started by either
  client. Whether a hook actually fires, whether the harness accepts the
  config files exactly as written, and what the agent does with a follow-up is
  untested.
- What was run for real is our side of each contract: the example files parse,
  the Cursor rule equals the template, and the adapter and `ct-hook.py` produce
  the documented output for synthetic input shaped like the documented hook
  events (`tests/test_integrations.py`).
- **Cursor's documentation could not be read at its own address.** Every
  `cursor.com/docs/...` page I requested answered `308` and redirected to
  `docs.grok.com/build/agents-window/...`, pages titled "Grok Build, Agents Window"
  that keep Cursor's file names (`.cursor/hooks.json`, `.cursor/mcp.json`,
  `CURSOR_PROJECT_DIR`) and describe themselves as Grok Build, not Cursor. I used
  those pages, cross-checked against search-result excerpts of the cursor.com
  pages and Cursor forum threads, and mark below which facts rest on which. If
  your Cursor build differs, the Cursor column is the one to doubt.

## What works

| Piece | Claude Code | Cursor | Codex CLI |
| :- | :- | :- | :- |
| Skills (`ct-*`) | `.claude/skills/` (installer) | `.agents/skills/` (installer, `cursor` / `codex` / `both`); documented, but a forum thread reports it not loading in some builds | `.agents/skills/` (installer); documented |
| Rules block | `CLAUDE.md` (installer) | `AGENTS.md` (installer), or a `.cursor/rules/clickthrough.mdc` rule (this page) | `AGENTS.md` (installer) |
| Read-only MCP server | `claude mcp add` ([MCP](mcp.md)) | `.cursor/mcp.json` (`integrations/cursor/mcp.example.json`) | `config.toml` (`integrations/codex/config.example.toml`) |
| Check when the agent finishes | `Stop` hook, `ct-hook.py` ([hooks](hooks.md)) | `stop` hook through `integrations/cursor/ct-cursor-hook.py`; **cannot block**, it sends a follow-up message | `Stop` hook, `ct-hook.py` unchanged; blocks by continuing the turn |

### Cursor

| Feature | Documented | What Clickthrough provides |
| :- | :- | :- |
| Project rules | `.cursor/rules/*.mdc`; frontmatter `description`, `globs`, `alwaysApply`; with `alwaysApply: true` the rule is in every chat; a plain `.md` file in that folder is ignored | `integrations/cursor/clickthrough.mdc`: `alwaysApply: true` plus the exact text of `templates/rules-snippet.md` |
| Legacy `.cursorrules` | Not covered by any page I could read | Not supported as far as the documentation shows; not built |
| `AGENTS.md` | Plain markdown, project root; nested files are described on the Grok Build page, unclear on Cursor's | Already handled by the installer |
| Skills | `.agents/skills/` and `.cursor/skills/` (project), `~/.agents/skills/`, `~/.cursor/skills/`; `SKILL.md` with `name` and `description` | Already handled by the installer |
| MCP | `.cursor/mcp.json` (project) and `~/.cursor/mcp.json` (global), merged, project wins; top-level `mcpServers`; `${workspaceFolder}` and `${env:NAME}` expand in `command`, `args`, `env`, `url`, `headers` | `integrations/cursor/mcp.example.json` |
| Hooks | `.cursor/hooks.json` (project, commands run from the project root) and `~/.cursor/hooks.json`; `"version": 1`; per-entry `command`, `timeout`, `loop_limit`. `stop` input: common fields plus `status` (`completed`, `aborted`, `error`) and `loop_count`. `stop` output: only an optional `followup_message`, submitted as the next user message. `stop` does not block. Exit `0` uses the JSON, `2` blocks (for permission hooks), other codes fail open | `integrations/cursor/hooks.example.json` and `integrations/cursor/ct-cursor-hook.py` |
| Showing a message to the user from `stop` | Not documented (the only `stop` output is `followup_message`) | The "unverified" notice goes to standard error only; the agent does not see it |

How the adapter behaves (it shells out to `ct-hook.py`, so the checker, the
"block once per state" memory and the "could not check means unverified, never
blocks" rule are the same as in Claude Code):

| Situation | Output |
| :- | :- |
| Input is not JSON, not an object, or fields have the wrong type | `{}` and a one-line "unverified" note on standard error |
| `loop_count` above 0 (a follow-up was already sent) | `{}`, checker not run |
| `status` is `aborted` or `error` | `{}`, checker not run |
| No workspace root has `.clickthrough/flows.yaml` | `{}` |
| `ct-hook.py` missing, crashed, printed non-JSON, or timed out | `{}` and a note: unverified, not remembered |
| `ct-hook.py` allows | `{}` |
| `ct-hook.py` blocks | `{"followup_message": "<its reason>"}`, once per product state |

Enable it:

1. `./install.sh cursor /path/to/project` (skills to `.agents/skills/`, rules to
   `AGENTS.md`, scripts to `.clickthrough/bin/`).
2. Rules, only if you prefer a Cursor rule to `AGENTS.md`: copy
   `integrations/cursor/clickthrough.mdc` to `.cursor/rules/clickthrough.mdc`.
   Do not keep both: the same block would load twice.
3. MCP: copy `integrations/cursor/mcp.example.json` to `.cursor/mcp.json`, or merge
   its `clickthrough` entry into an existing file.
4. Finish check: copy `integrations/cursor/ct-cursor-hook.py` into
   `.clickthrough/bin/` (next to `ct-hook.py`), then merge
   `integrations/cursor/hooks.example.json` into `.cursor/hooks.json`.
5. Restart Cursor or reload the window so it re-reads hooks and MCP servers
   (I could not confirm from the documentation whether this is required).

Turn it off by deleting the `stop` entry (or the file), and the `clickthrough`
entry in `.cursor/mcp.json`.

### Codex CLI

| Feature | Documented | What Clickthrough provides |
| :- | :- | :- |
| `AGENTS.md` | `~/.codex/AGENTS.md` (or `AGENTS.override.md`), then one file per directory from the project root down to the working directory, closest last; combined size limit `project_doc_max_bytes` (32 KiB default) | Already handled by the installer |
| Skills | `.agents/skills` in each directory from the working directory up to the repository root, `$HOME/.agents/skills`, `/etc/codex/skills`; `SKILL.md` with `name` and `description` | Already handled by the installer |
| MCP | `[mcp_servers.<name>]` in `~/.codex/config.toml`, or `.codex/config.toml` in a trusted project; `command` required; `args`, `cwd`, `env`, `startup_timeout_sec`, `tool_timeout_sec`, `enabled` optional; `codex mcp add NAME -- COMMAND ARGS` writes it. Variable expansion is not described | `integrations/codex/config.example.toml` (absolute paths to fill in) |
| Hooks | `hooks.json` in `.codex/` (trusted project), `~/.codex/`, or inline `[hooks]` in `config.toml` (one format per layer). Event `Stop`; input includes `cwd`, `session_id`, `turn_id`, `stop_hook_active`, `last_assistant_message`; output JSON; `{"decision": "block", "reason": ...}` continues the turn using `reason` as the new prompt; `systemMessage` is a shared field; `timeout` in seconds. Hooks must be reviewed and trusted (`/hooks`) before they run; changed hooks are skipped until trusted | `integrations/codex/hooks.example.json`, which runs `ct-hook.py` unchanged. The contract matches the Claude Code one, so no adapter was written |
| `notify` | An external program run on events; not a path for feeding a result back to the agent, and reported as ignored in a project's `.codex/config.toml` | Not supported as far as the documentation shows for this purpose; not built |

Enable it:

1. `./install.sh codex /path/to/project` (skills to `.agents/skills/`, rules to
   `AGENTS.md`, `ct-hook.py` and `ct-mcp.py` to `.clickthrough/bin/`).
2. MCP: add the table from `integrations/codex/config.example.toml` to
   `~/.codex/config.toml` with your absolute paths, or run the `codex mcp add`
   command shown in that file.
3. Finish check: merge `integrations/codex/hooks.example.json` into
   `<project>/.codex/hooks.json`, or into `~/.codex/hooks.json` (the command finds
   the project through `git rev-parse --show-toplevel`, so it needs a git
   checkout). Start Codex, open `/hooks`, review and trust the new hook.
   If the layer already declares hooks inline in `config.toml`, add it there
   instead; Codex warns when one layer uses both formats.

Turn it off from `/hooks`, or delete the entry.

`ct-hook.py` allows by printing `{}`; the Codex page says output on exit 0 must be
JSON, and `{}` is JSON, but I did not see an example with an empty object.

## Safety properties kept

- Block at most once per product state, never when the harness says the turn is
  already continuing (`stop_hook_active` for Codex, `loop_count` for Cursor).
- A check that cannot run (timeout, crash, unreadable output, invalid audit data)
  is reported as unverified and never blocks, and is not remembered.
- Nothing edits the product, the registry or settings; the one write is
  `.clickthrough/runs/hook-state.json`.
- Not a release verdict. Neither hook runs `--require-ready`.

## Regenerating the Cursor rule

`integrations/cursor/clickthrough.mdc` is generated from `templates/rules-snippet.md`.
After editing the template run `python3 integrations/render-cursor-rule.py --write`;
`tests/test_integrations.py` fails while the two differ.

## Sources

Read on 2026-12-08.

Cursor (the first group are the addresses Cursor documents live at; they redirected, see above):

- Rules: <https://cursor.com/docs/context/rules>, <https://cursor.com/docs/rules> -> <https://docs.grok.com/build/agents-window/rules> (Grok Build page; `.mdc`, frontmatter fields, `.md` ignored, `AGENTS.md`). Search excerpts of the cursor.com pages gave the same rules.
- Hooks: <https://cursor.com/docs/hooks>, <https://cursor.com/docs/agent/hooks> -> <https://docs.grok.com/build/agents-window/hooks> (Grok Build page; locations, events, `stop` input and `followup_message` output, exit codes, `loop_limit`, working directory). Corroboration for Cursor itself: a staff-style reply that `stop` has one output, `followup_message`, at <https://forum.cursor.com/t/let-a-stop-hook-run-end-of-turn-work-without-rendering-below-the-final-answer/165472>, and search excerpts of <https://cursor.com/docs/hooks.md> (`.cursor/hooks.json`, `version: 1`). `status` and `loop_count` rest on the Grok Build page only.
- MCP: <https://cursor.com/docs/context/mcp>, <https://cursor.com/docs/mcp> -> <https://docs.grok.com/build/agents-window/mcp> (Grok Build page; `.cursor/mcp.json`, `${workspaceFolder}`). Search excerpts of the cursor.com page gave the same shape.
- Skills: search excerpt of <https://cursor.com/docs/skills>, and <https://docs.grok.com/build/agents-window/skills>. Problem report: <https://forum.cursor.com/t/cursor-agent-skills-in-agents-skills/161142>.
- Legacy `.cursorrules`: not covered on any page read.

Codex (<https://developers.openai.com/codex/...> redirects to <https://learn.chatgpt.com/docs/...>, pages titled Codex):

- AGENTS.md: <https://developers.openai.com/codex/guides/agents-md> -> <https://learn.chatgpt.com/docs/agent-configuration/agents-md>
- Skills: <https://developers.openai.com/codex/skills> -> <https://learn.chatgpt.com/docs/build-skills>
- MCP: <https://developers.openai.com/codex/mcp> -> <https://learn.chatgpt.com/docs/extend/mcp?surface=cli>
- Hooks: <https://developers.openai.com/codex/hooks> -> <https://learn.chatgpt.com/docs/hooks>
- Config files and trust: <https://developers.openai.com/codex/config-basic> -> <https://learn.chatgpt.com/docs/config-file/config-basic>
- `notify`: search excerpts of <https://developers.openai.com/codex/config-sample> and <https://developers.openai.com/codex/config-advanced>; the config-basic page does not mention it.
