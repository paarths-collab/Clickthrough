# The clickthrough package

Clickthrough is also a Python package (MIT; the bundled axe-core in
`scripts/vendor/` is MPL-2.0). It gives one command, `clickthrough`, and carries
the same files `install.sh` installs from: `install.sh`, `scripts/`, `skills/`,
`templates/`, `hooks/`, `sandbox/`, `integrations/` and the two docs the
installer copies. Tests, evals, the experiment and the sample apps are not in
it. `install.sh` keeps working as before; the package is another way to get
the same install.

Version 2.1.0.dev0 is a development version: it is not on PyPI. Build it from
a clone, as below, and install the file you built.

## Install

Python 3.11 to 3.15. PyYAML is installed with it.

```bash
# from a Clickthrough clone: build the wheel (no download needed)
python3 -m pip wheel --no-deps -w dist .
# then one of:
pipx install dist/clickthrough-2.1.0.dev0-py3-none-any.whl
uv tool install dist/clickthrough-2.1.0.dev0-py3-none-any.whl
python3 -m pip install dist/clickthrough-2.1.0.dev0-py3-none-any.whl   # inside a virtual environment
```

Or run it without installing: `uvx --from dist/clickthrough-2.1.0.dev0-py3-none-any.whl clickthrough version`.
Add the `browser` extra for the browser quick check (`ct.py check`):
`python3 -m pip install 'dist/clickthrough-2.1.0.dev0-py3-none-any.whl[browser]'`, then
`python3 -m playwright install chromium`. The extra pins the same Playwright as
`templates/browser-requirements.txt`.

`uv build` and `python3 -m build` also work: the build backend
(`build_backend/clickthrough_build.py`) uses only the standard library, so the
build downloads nothing. It writes the wheel and the source distribution.

In a git checkout the build ships only files git tracks (committed or added
with `git add`). An untracked file is left out whether git ignores it or not,
so a `.env` or a scratch file left in `scripts/` or `templates/` never ends up
in the wheel or the source distribution; the build names the untracked files
it left out on stderr. It always leaves out `__pycache__/` and `.pyc` files,
and a symlink (to a file or a folder) inside the shipped folders stops the
build. The files are read from the working tree, so an uncommitted edit to a
tracked file is shipped as it is: build a release from a clean checkout
(`git status` shows nothing).

In a git checkout the build needs a working `git`. If git is not on `PATH`, or
`git ls-files` fails (a broken git config, or git refusing a checkout another
user owns with "dubious ownership", as with a repository mounted into a
container or a build run through `sudo`), the build stops with an error and
writes nothing; it never falls back to shipping every file. For a checkout
another user owns, run the build as that user or add the checkout to git's
`safe.directory`. Outside a git checkout every file in the shipped folders is
packaged: an unpacked source distribution (with `PKG-INFO` at its root) builds
quietly, and any other tree, such as a copied folder, builds with a warning on
stderr that untracked files cannot be told apart there.

## Commands

| Command | Runs |
|---|---|
| `clickthrough init [MODE [PROJECT]] [--skills-only] [--v1] [--with-hook] [--with-mcp] [--agents claude,codex,cursor]` | `scripts/ct-install.py`, as with `install.sh`. For engine installs MODE is `claude`, `codex`, `cursor`, `both` or `plugin` (default `both`). PROJECT defaults to the current folder |
| `clickthrough mcp [--project DIR]` | the MCP server over stdio (`scripts/ct-mcp.py`, [MCP server](mcp.md); read-only unless `.clickthrough/mcp.yaml` turns on more, [one-mcp.md](one-mcp.md)) |
| `clickthrough doctor` | `ct.py doctor` for the project in the current folder |
| `clickthrough check ...` | the readiness gate, `scripts/ct-check.py` |
| `clickthrough run ...` | `ct.py run`; `status`, `resume`, `recheck`, `record` and `export` work the same way |
| `clickthrough ct ...` | any `ct.py` command, for example `clickthrough ct check` (the browser quick check) |
| `clickthrough <tool> ...` | the matching tool script, `ct-<tool>.py`: `clickthrough history`, `clickthrough risk`, `clickthrough watch` and every other tool |
| `clickthrough version` | the package version |

`clickthrough init claude . --skills-only` copies all 20 Markdown skills and
the report template and adds private paths to `.gitignore`. It accepts
[12 clients](skills-only-integrations.md) or `both` and cannot be combined with other
options. Without a client name it installs the Claude Code and Codex folders. The package still needs Python and its dependencies to install.
The project needs no Clickthrough runtime. All 20 skills come from
[`v1/skills-only/`](../v1/skills-only/), including complaint reproduction
and independent review. Use `ct-run` to begin.

Use `--v1` for the preview engine or omit both flags for the full pack.
Engine installs also support `--with-hook`, `--with-mcp` and `--agents LIST`
where applicable. See [MCP clients](one-mcp.md).
`clickthrough help` lists every tool. Each command takes the options of the
script it runs, and runs it with the Python that runs `clickthrough`.

`clickthrough init` installs the same files as `bash install.sh` with the same
mode, and has the same safety rules: it backs up the paths it replaces,
restores them if a step fails, and refuses to write through a symlink (a
`.clickthrough/bin` or `.claude/skills` that links elsewhere stops the install
before any change to that path). Only engine and full installs put tools
in `.clickthrough/bin/`.

## MCP clients

`clickthrough mcp` serves the first folder with `.clickthrough/` at or above the
current folder (not past the Git root); `--project DIR` names another.
`clickthrough init MODE . --agents claude,codex,cursor` writes the entry for
each client ([one-mcp.md](one-mcp.md)). For a client that starts it through uvx:

```json
{"mcpServers": {"clickthrough": {"command": "uvx", "args": ["--from", "/path/to/clickthrough-2.1.0.dev0-py3-none-any.whl", "clickthrough", "mcp", "--project", "."]}}}
```

`install.sh … --with-mcp` and `clickthrough init … --with-mcp` still register
the copy in `.clickthrough/bin/`, which needs no package.

The server reports the plugin release (`serverInfo.version`, the version in
`.claude-plugin/plugin.json` and the first CHANGELOG release, 2.0.0), not the
package's development version; it moves to 2.1 when 2.1 is released.

## What is tested

`tests/test_package.py` builds the wheel and the source distribution offline,
installs each into a new virtual environment and checks that `clickthrough
version`, `clickthrough doctor` and `clickthrough init` work, that `init`
installs the same files (content and mode) as `install.sh`, that it refuses a
symlinked target, that `clickthrough mcp` answers an MCP `initialize` over
stdio, and that the wheel holds exactly the git-tracked pack files: no tests,
no untracked files and no path of the machine that built it. On a throwaway
repository it plants an untracked `.env` and stray files and checks the build
leaves them out, that a symlinked folder stops the build, and that the build
stops, writing nothing, when git is missing from `PATH`, fails on a broken
config or a bad `GIT_DIR`, or refuses a checkout another user owns (that last
check runs as root only). `uv build` and
`python3 -m build` are checked when `uv` and `pyproject-build` are installed.
The pipx and uvx checks need to download PyYAML, so they run only with
`CT_TEST_NETWORK=1` (and pipx or uv installed) and are reported as skipped
otherwise.
