# Install Clickthrough V1 in your project

Choose the row for your client, then replace TARGET and the project path.
We [count successful terminal installs](../README.md#install-the-skills) automatically.
Run `export CT_INSTALL_STATS=0` first to opt out.
Keep `--skills-only`. From the root of a Clickthrough checkout:

```bash
bash install.sh TARGET /path/to/project --skills-only
```

With [the clickthrough package](package.md) installed, which gives the
`clickthrough` command, this does the same from any folder:

```bash
clickthrough init TARGET /path/to/project --skills-only
```

Without a checkout, use the
[command that downloads one](../README.md#install-the-skills).

| Client and skill documentation | TARGET | Project directory |
|---|---|---|
| [VS Code with GitHub Copilot](https://code.visualstudio.com/docs/agents/reference/agent-skills-reference) | `vscode` | `.github/skills/` |
| Cursor | `cursor` | `.agents/skills/` |
| [Google Antigravity](https://antigravity.google/docs/skills/) | `antigravity` | `.agents/skills/` |
| [Devin Desktop (formerly Windsurf)](https://docs.devin.ai/desktop/devin-local/customizations) | `devin` | `.devin/skills/` |
| [JetBrains Junie](https://junie.jetbrains.com/docs/agent-skills.html) | `junie` | `.junie/skills/` |
| [Kiro](https://kiro.dev/docs/skills/) | `kiro` | `.kiro/skills/` |
| [Zed](https://zed.dev/docs/ai/skills) | `zed` | `.agents/skills/` |
| [Visual Studio with GitHub Copilot](https://learn.microsoft.com/en-us/visualstudio/ide/copilot-agent-skills?view=visualstudio) | `visual-studio` | `.github/skills/` |
| [Claude Code](https://code.claude.com/docs/en/skills) | `claude` | `.claude/skills/` |
| [Codex](https://learn.chatgpt.com/docs/build-skills) | `codex` | `.agents/skills/` |
| [Hermes Agent](https://hermesagent.com/docs/user-guide/features/skills) | `hermes` | `.hermes/skills/` |
| [OpenCode](https://opencode.ai/docs/skills/) | `opencode` | `.opencode/skills/` |

Junie covers IntelliJ IDEA, PyCharm and WebStorm. Copilot is the agent
inside the two Microsoft editors. One installation serves clients sharing
a directory. `both` writes the Claude Code and Codex directories. Avoid
installing multiple copies that the same client can see.

The script requires Bash and Python 3.9+. Alternatively copy all 20
`ct-*` folders from [the skills directory](../v1/skills-only/) to the
directory in the table. Include `ct-run/report-template.md`. Confirm
the agent can read project skills and run local commands. If Git tracks `.gitignore`, include it
in a sparse checkout before installing. A missing tracked file stops
the installer so it cannot replace existing exclusions. Use a Git
checkout with Bash or zsh, shasum or sha256sum, a YAML reader and
project build tools. Use the Git root as the project path, also in a
monorepo. The agent can add a browser runner inside `clickthrough-tests/`
when none exists and your permissions allow it. For Windows, check the agent can reach the same
checkout and toolchain from its shell. Installation does not configure
providers, grant trust or enable agent permissions. Hermes requires
explicit project trust after you review the repository.

## Run

Open a new local agent session. Select `ct-run` from the skills menu
or use `/ct-run` where the client supports skill slash commands. If
the client expects a name in chat, ask “Use ct-run”. Verify the agent
actually loaded the project skill. A successful install alone does
not prove that a client recognizes the slash command or can run tests.

Say what to test in the prompt, such as `/ct-run test that teammates see
each other's notes`. The agent asks follow-up questions, maps the code and
asks which part to check. It also asks when it is stuck. Use `ct-run auto` to run without
questions within existing permissions, and `ct-run review` to approve the
journey list first. Missing permissions
and build failures should appear as gaps. Read the report under
`.clickthrough/runs/` and verify its test evidence. Start a fresh
session and invoke the same skill again to check that unresolved
issues carry forward and that each pass has fresh evidence.
