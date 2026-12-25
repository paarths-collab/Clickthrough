"""The `clickthrough` command: one entry point to the Clickthrough tools (docs/package.md).

Every command runs an existing script of the pack, with the Python running this command, so a
package install behaves as a clone does:

  clickthrough init [MODE [PROJECT]] [--skills-only | --v1] [--with-hook] [--with-mcp] [--agents claude,codex,cursor]
                                     install into a project (default: both .) through scripts/ct-install.py,
                                     the path install.sh takes, with the same backups and symlink refusals;
                                     --skills-only installs all 20 Markdown skills without the engine
                                     --v1 installs the preview engine with an optional listed-scope hook
                                     (docs/listed-flows.md); --agents registers `clickthrough mcp` for each
                                     client (docs/one-mcp.md)
  clickthrough mcp [--project DIR]   the MCP server over stdio (scripts/ct-mcp.py); without --project it
                                     serves the first folder with .clickthrough/ at or above the current one
  clickthrough doctor                first-run check of the project in the current folder (ct.py doctor)
  clickthrough check ...             the readiness gate (scripts/ct-check.py)
  clickthrough run ...               run a flow with assertions (ct.py run); also status, resume, recheck,
                                     record and export, as in ct.py
  clickthrough ct ...                any ct.py command, such as the browser quick check (ct.py check)
  clickthrough import-session FILE   a session-recorder ZIP or HAR as a draft bug and journey, reported, not
                                     proven (scripts/ct-import-session.py, docs/import.md)
  clickthrough TOOL ...              any other tool: scripts/ct-TOOL.py (clickthrough history, clickthrough risk)
  clickthrough version               the package version
"""
import os
import subprocess
import sys
from pathlib import Path

from clickthrough import __version__

HERE = Path(__file__).resolve().parent
ENGINE_MODES = ('claude', 'codex', 'cursor', 'both', 'plugin')
MODES = ENGINE_MODES + ('vscode', 'antigravity', 'devin', 'junie', 'kiro', 'zed', 'visual-studio', 'hermes', 'opencode')
# ct.py commands reachable directly; anything else of ct.py goes through `clickthrough ct`.
CT_PY_COMMANDS = ('doctor', 'run', 'status', 'resume', 'recheck', 'record', 'export')
SHELL_TOOLS = {'collect-run': 'collect-run.sh'}
INIT_FLAGS = ('--with-hook', '--with-mcp', '--v1', '--skills-only')
INIT_USAGE = ('usage: clickthrough init [%s [PROJECT]] [--skills-only | --v1] [--with-hook] [--with-mcp] [--agents claude,codex,cursor]\n'
              'Installs Clickthrough into PROJECT (default: both, in the current folder), as install.sh does; '
              'docs/package.md' % '|'.join(MODES))


def pack_root():
    """The folder laid out as the repository (install.sh, scripts/, skills/, ...).

    Installed from a wheel it is clickthrough/pack/; run from a clone or an editable install it is
    the repository root."""
    for candidate in (HERE / 'pack', HERE.parent.parent):
        if (candidate / 'install.sh').is_file() and (candidate / 'scripts' / 'ct.py').is_file():
            return candidate
    raise SystemExit('clickthrough: the Clickthrough files are missing from this installation (%s); '
                     'reinstall the package' % (HERE / 'pack'))


def tools(scripts):
    """Tool name -> script file name: scripts/ct-NAME.py is NAME."""
    found = {p.name[len('ct-'):-len('.py')]: p.name for p in scripts.glob('ct-*.py')}
    for name, script in SHELL_TOOLS.items():
        if (scripts / script).is_file():
            found[name] = script
    return found


def resolve(command, scripts):
    """(script path, leading arguments) for a command name, or None when there is no such command."""
    if command == 'mcp':
        return scripts / 'ct-mcp.py', []
    if command == 'check':
        return scripts / 'ct-check.py', []
    if command == 'ct':
        return scripts / 'ct.py', []
    if command in CT_PY_COMMANDS:
        return scripts / 'ct.py', [command]
    name = command[len('ct-'):] if command.startswith('ct-') else command
    name = name[:-len('.py')] if name.endswith('.py') else name
    found = tools(scripts).get(name)
    return (scripts / found, []) if found else None


def usage(scripts):
    names = sorted(set(tools(scripts)) - {'mcp', 'check', 'install'})
    return ('usage: clickthrough COMMAND [ARGUMENTS...]\n\n' + __doc__.split('\n\n', 1)[1].rstrip() + '\n\nTools: ' + ', '.join(names) + '\n'
            'Each takes the options of its script; add --help after the name for them.\n')


def init_arguments(args):
    """Translate `clickthrough init` arguments for ct-install.py.

    --agents LIST (or --agents=LIST) becomes --agents=LIST, which ct-install.py checks."""
    args = list(args)
    agents = []
    while '--agents' in args:
        at = args.index('--agents')
        if at + 1 >= len(args) or args[at + 1].startswith('-'):
            raise ValueError(INIT_USAGE)
        agents.append('--agents=' + args[at + 1])
        del args[at:at + 2]
    agents += [a for a in args if a.startswith('--agents=')]
    args = [a for a in args if not a.startswith('--agents=')]
    if len(agents) > 1 or any(a == '--agents=' for a in agents):
        raise ValueError(INIT_USAGE)
    flags = [a for a in args if a.startswith('-')]
    positional = [a for a in args if not a.startswith('-')]
    if (len(positional) > 2 or (positional and positional[0] not in MODES)
            or any(f not in INIT_FLAGS for f in flags)):
        raise ValueError(INIT_USAGE)
    mode = positional[0] if positional else 'both'
    if mode not in ENGINE_MODES and '--skills-only' not in flags:
        raise ValueError(INIT_USAGE)
    project = positional[1] if len(positional) > 1 else '.'
    return [mode, project, *flags, *agents]


def execute(script, args):
    """Run a pack script with this Python; on POSIX this process becomes it (stdio and signals pass through)."""
    command = ([os.environ.get('BASH', 'bash')] if script.suffix == '.sh' else [sys.executable]) + [str(script), *args]
    sys.stdout.flush()
    sys.stderr.flush()
    if os.name == 'posix':
        os.execvp(command[0], command)
    return subprocess.call(command)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    command = args.pop(0) if args else 'help'
    if command in ('version', '--version', '-V'):
        print('clickthrough ' + __version__)
        return 0
    pack = pack_root()
    scripts = pack / 'scripts'
    if command in ('help', '-h', '--help'):
        print(usage(scripts), end='')
        return 0
    if command == 'init':
        if any(a in ('-h', '--help') for a in args):
            print(INIT_USAGE)
            return 0
        try:
            install_args = init_arguments(args)
        except ValueError as exc:
            print('clickthrough: ' + str(exc), file=sys.stderr)
            return 2
        return execute(scripts / 'ct-install.py', install_args)
    found = resolve(command, scripts)
    if found is None:
        print('clickthrough: unknown command %r; run clickthrough help for the list' % command, file=sys.stderr)
        return 2
    script, leading = found
    return execute(script, leading + args)
