# Installation and upgrades

[Documentation](README.md) · [Project overview](../README.md)

## Requirements

Use Git, Bash and Python 3.11+. The checker and runner require PyYAML in the
Python environment you run them with. The agent also needs your application's
runtime, test data and tools. Browser checks additionally require the pinned
Playwright and Chromium versions; follow the [browser quickstart](quickstart.md).

For a first installation, follow the [README setup](../README.md#get-started).
The clone command explicitly selects `main`, the default branch.

## Choose an agent

From a clone of this pack, run one of these commands, replacing
`/path/to/project` with your application's root:

| Agent | Install command | Skills and instructions |
|---|---|---|
| Claude Code | `bash install.sh claude /path/to/project` | `.claude/skills/` and `CLAUDE.md` |
| Codex | `bash install.sh codex /path/to/project` | `.agents/skills/` and `AGENTS.md` |
| Cursor | `bash install.sh cursor /path/to/project` | `.agents/skills/` and `AGENTS.md` |
| All three | `bash install.sh both /path/to/project` | Both sets above |

All modes install the local toolkit under `.clickthrough/`. Review the
installer's list of changed files before committing the shared setup.
Raw runs, recordings and backups are ignored by Git.

## Optional integrations

For Claude Code, append `--with-hook` for the Stop hook or `--with-mcp` for the
read-only MCP server after the project path. These options apply to `claude`,
`both` and `plugin` modes. Read [hooks](hooks.md) and [MCP setup](mcp.md) for
configuration and the separate Cursor/Codex integrations.

## Claude Code plugin

The plugin is an alternative to copying skills for a personal Claude Code
installation. Add the marketplace, then install:

```text
/plugin marketplace add paarths-collab/Clickthrough
/plugin install clickthrough@clickthrough
```

Use `/clickthrough:ct-run` and `/clickthrough:ct-ready-check` with the plugin.
Plugin installation does not set up the project's Python dependencies and audit
files: follow [the runner setup](runner.md) and run `doctor` before an audit.
Avoid installing duplicate copies of the same skills.

`bash install.sh plugin /path/to/project` enables the plugin in project settings;
it does not download it. Each collaborator must also install the plugin.
For teams using cloud sessions, prefer the copied-skills installation above;
see [hooks](hooks.md) for the loading and session details.

## Update an existing installation

Clone the current `main` into a fresh temporary directory, as in the README,
and rerun the installer for your project. It updates scripts, skills and the
guide while preserving audit records, validates instruction markers, and backs
up replaced files in `.clickthrough-backups/`. See the [runner guide](runner.md)
for locking, rollback and recovery behavior.

After updating, run this from the product root in your Python environment:

```bash
python3 .clickthrough/bin/ct.py doctor
```

### Migrating from user-flow-qa

Rerun the installer. It moves `.userflow/` to `.clickthrough/` and
`userflow-tests/` to `clickthrough-tests/`, updates the rules block, and lists
old `uf-*` skill folders for you to delete. Rename environment variables from
`UF_*` to `CT_*`, including `UF_BUDGET` to `CT_BUDGET`. Plugin users should
uninstall `user-flow-qa` and install `clickthrough`.

## If setup is incomplete

Start with `doctor`: its output includes a fix for each missing requirement.
Use the same Python environment for installing dependencies and running commands.
Missing inventory or coverage on a fresh installation is the next audit stage,
not a failed installation. See [doctor's checks](runner.md#start-inspect-and-continue).
