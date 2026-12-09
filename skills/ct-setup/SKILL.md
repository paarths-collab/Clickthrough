---
name: ct-setup
description: Set up Clickthrough in the current project - creates the .clickthrough folder (registry, guide, helper scripts), adds the readiness rules to CLAUDE.md or AGENTS.md, and copies the skills into the repository (claude mode, the default under Claude Code) or enables the Clickthrough plugin for collaborators who install it (plugin mode, not loaded in cloud sessions). Use when asked to set up or install Clickthrough, or when ct-run finds no .clickthrough folder.
---

# Set up Clickthrough in this project

Run from the project's root folder. The installer never deletes anything
and is safe to run again.

## 1. Find the installer

The installer is `install.sh` in the root of the Clickthrough pack.

- **Loaded from the plugin:** it is two folders above this skill's base
  directory: `<base directory>/../../install.sh`. `${CLAUDE_PLUGIN_ROOT}`
  points to the same pack root if it is set.
- **Not found:** fetch the pack (it is public):
  `git clone --depth 1 --branch main https://github.com/paarths-collab/Clickthrough.git <a temp folder>`
  and use `<that folder>/install.sh`. Never clone it inside the project.

## 2. Pick the mode

| Mode | What it does | Use when |
|---|---|---|
| `plugin` | `.clickthrough/`, rules in `CLAUDE.md`, and `.claude/settings.json` entries that enable this plugin for the repo. Skills are not copied. The entry does not download the plugin: each collaborator trusts the folder and runs `claude plugin install clickthrough@clickthrough --scope project` once per clone ([install scopes](https://code.claude.com/docs/en/discover-plugins)). Anthropic-hosted cloud sessions do not add the marketplace from the repository, so the skills are absent there ([what carries over](https://code.claude.com/docs/en/cloud-environments)). | Personal or local use of Claude Code, where each collaborator installs the plugin once per clone and nobody needs the skills in cloud sessions. |
| `claude` | Copies the skills into `.claude/skills/`, rules in `CLAUDE.md`. These travel with the clone, so cloud sessions get them. Do not also enable the plugin: the skills would load twice. | Claude Code. Default there: works for every collaborator and in cloud sessions with no extra install. |
| `codex` | Copies the skills into `.agents/skills/`, rules in `AGENTS.md`. | Codex. |
| `cursor` | Same files as `codex`: Cursor reads `.agents/skills/` and `AGENTS.md`. | Cursor. |
| `both` | `claude` and `codex` together; covers Cursor too. | More than one agent works on this repo. |

If the human named a mode, use it. Otherwise use `claude` under Claude
Code, `codex` under Codex, `cursor` under Cursor. Use `plugin` only when
the human asks for it.

## 3. Run it

```bash
bash <path to install.sh> <mode> .
```

Show the human what it printed.

## 4. Commit, if they agree

The files only reach cloud sessions once committed and pushed. Ask before
committing. The files to add are whatever the installer printed as
created or changed (typically `.clickthrough/`, `CLAUDE.md` or `AGENTS.md`,
`.gitignore`, and `.claude/settings.json` or the skills folder).
`.clickthrough/runs/` is ignored on purpose: run logs can hold secrets. So is
`clickthrough-tests/stack/env.test`, which holds local test values.

## 5. Next

Tell the human the three ways to use it:

- release check, in a **new** session: in Claude Code type `/ct-run auto` (runs without
  stopping for review), `/ct-run` (stops for review after the map and the
  flow list), `/ct-run discover` (map only, no testing) or `/ct-run recheck`
  (after fixes). Words after the command reach the skill as its mode. Or
  ask in words: "Is this project ready for real users? Use ct-run.";
- quick bug hunt: "Find what is broken for users. Use ct-patterns.";
- the building session runs `/ct-ready-check` before it says "done" (the
  rules now say so).

With the plugin the commands are also `/clickthrough:ct-run` and
`/clickthrough:ct-ready-check`; the short form works unless another
command already uses that name.

Optional, Claude Code only, and not enabled by the installer: a Stop hook
(`.clickthrough/bin/ct-hook.py`) that sends the agent back when evidence is
stale or failing. Rerun the installer with `--with-hook` to add it to the
project's `.claude/settings.json` (nothing else in the file changes); show the
human `docs/hooks.md` and do it only if they agree. `--with-mcp` likewise
registers the read-only MCP server in `.mcp.json`; each person approves it once.
