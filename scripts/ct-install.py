#!/usr/bin/env python3
"""Validate and back up managed paths before invoking the installer; roll back errors."""
import contextlib
from datetime import datetime, timezone
import errno
import fcntl
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import uuid

# Folders renamed when the product became Clickthrough: (old, new).
RENAMES = [('.userflow', '.clickthrough'), ('userflow-tests', 'clickthrough-tests')]


def acquire_lock(lock):
    """Hold an exclusive lock for this install. The OS drops it when the owner exits,
    so a lock file left by an install that died is taken over; a live one is refused."""
    left_behind = os.path.lexists(lock)
    while True:
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                owner = os.read(fd, 200).decode(errors='replace').strip()
                os.close(fd)
                raise ValueError('another install is running in this project (%s); wait for it to finish, then rerun'
                                 % (owner or 'owner unknown'))
            # ENOTSUP, ENOLCK and the like: this file system cannot lock files at all.
            os.close(fd)
            if not left_behind:
                with contextlib.suppress(OSError):
                    os.unlink(lock)
            raise ValueError('the file system holding %s does not support file locks (%s). The installer will not run '
                             'without one, because two installs at once could leave the project half-updated. '
                             'No files changed. Install into a copy of the project on a local disk, then move it back'
                             % (lock.parent, os.strerror(exc.errno) if exc.errno else exc))
        try:
            current = os.stat(lock)
        except FileNotFoundError:
            current = None
        if current is None or not os.path.samestat(os.fstat(fd), current):
            os.close(fd)  # The previous owner finished and removed this file meanwhile; start over.
            continue
        previous = os.read(fd, 200).decode(errors='replace').strip()
        if left_behind:
            print('lock     -> took over a lock left by an earlier install that stopped (%s)'
                  % (previous or 'no owner recorded'), file=sys.stderr)
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, ('pid %d started %s\n' % (os.getpid(), datetime.now(timezone.utc).isoformat())).encode())
        return fd


def rule_target(root, name):
    """The file inside the project that install edits for CLAUDE.md or AGENTS.md."""
    path = root / name
    if not path.is_symlink():
        return name
    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError('%s is a symlink whose target does not exist; fix or remove the link, then rerun. No files changed' % name)
    if not real.is_relative_to(root):
        raise ValueError('%s is a symlink to %s, outside the project; the installer only edits files inside the project. '
                         'Point the link at a file in the project or replace it with a regular file, then rerun. No files changed'
                         % (name, real))
    if not real.is_file():
        raise ValueError('%s is a symlink to something that is not a regular file; no files changed' % name)
    return real.relative_to(root).as_posix()


class RewriteError(ValueError):
    pass


def old_path_pattern(old):
    # A path token that starts with the old folder: at the start of the value or after
    # whitespace, a quote, `=`, `:`, `,`, `(` or `[`; optionally written as ./old/.
    # Group 2 is the rest of the token, up to whitespace, a quote or a bracket.
    return re.compile(r'''(?<![^\s'"=:,(\[])(\./)?''' + re.escape(old) + r'''/([^\s'",()\[\]{}]*)''')


def rewrite_old_paths(text, renames, root):
    """Rewrite path values that start with a renamed folder, keeping comments and layout.

    A value that is one path is rewritten. In a command (a key ending in `command`)
    only tokens naming the folder itself or something that exists under it (at the
    old or the new name) are rewritten, so other arguments that merely start with
    the old name stay. A value shared through a YAML anchor is edited once, at the
    anchor. The result must parse to the old data with exactly those strings
    changed, or RewriteError is raised and nothing should be written.
    Returns (text, changes)."""
    import yaml  # Only needed when there is a registry to migrate.
    root = Path(root)
    patterns = [(old_path_pattern(old), old, new) for old, new in renames]

    def exists(old, new, rest):
        parts = PurePosixPath(rest).parts
        if '..' in parts or (parts and parts[0] == '/'):
            return False
        return any(os.path.lexists(root / folder / rest) for folder in (old, new))

    def substitute(value, command):
        for pattern, old, new in patterns:
            value = pattern.sub(lambda m, old=old, new=new: m.group(0) if command and not exists(old, new, m.group(2))
                                else (m.group(1) or '') + new + '/' + m.group(2), value)
        return value

    edits = {}     # id(node) -> (node, new raw text, old value, new value)
    seen = set()

    def visit(node, key):
        if id(node) in seen:  # An alias returns the anchored node again: visit it once.
            return
        seen.add(id(node))
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                visit(v, k.value if isinstance(k, yaml.ScalarNode) else None)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                visit(item, key)
        elif isinstance(node, yaml.ScalarNode) and node.tag == 'tag:yaml.org,2002:str':
            command = isinstance(key, str) and key.endswith('command')
            if not command and (re.search(r'\s', node.value.strip())
                                or not any(p.match(node.value.strip()) for p, _, _ in patterns)):
                return  # Prose, or not a path in a renamed folder.
            raw = text[node.start_mark.index:node.end_mark.index]
            new_raw, new_value = substitute(raw, command), substitute(node.value, command)
            if new_raw != raw or new_value != node.value:
                edits[id(node)] = (node, new_raw, node.value, new_value)

    document = yaml.compose(text, Loader=yaml.SafeLoader)
    if document is not None:
        visit(document, None)
    if not edits:
        return text, []
    spans = sorted((node.start_mark.index, node.end_mark.index, new_raw) for node, new_raw, _, _ in edits.values())
    for before, after in zip(spans, spans[1:]):
        if after[0] < before[1]:
            raise RewriteError('two edits overlap')
    for start, end, new_raw in reversed(spans):  # right to left: earlier offsets stay valid
        text = text[:start] + new_raw + text[end:]
    # What the file must now say: the old document with exactly these strings changed.
    for node, _, _, new_value in edits.values():
        node.value = new_value
    expected = yaml.SafeLoader('').construct_document(document)
    try:
        actual = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RewriteError('the edited file would not parse (%s)' % str(exc).splitlines()[0])
    if actual != expected:
        raise RewriteError('the edited file would change more than the old folder paths')
    changes = []
    for node, _, old_value, new_value in sorted(edits.values(), key=lambda e: e[0].start_mark.index):
        changes.append('line %d: %s -> %s' % (node.start_mark.line + 1, old_value, new_value))
    return text, changes


class Failed(ValueError):
    """An install that stopped; `code` is the exit status (130 when interrupted)."""
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def stop(signum, frame):
    raise KeyboardInterrupt  # SIGTERM takes the same path as Ctrl-C: roll back, then report


@contextlib.contextmanager
def interrupts_held():
    """Hold Ctrl-C and SIGTERM so a rollback cannot stop halfway; one that arrives meanwhile is dropped."""
    held = (signal.SIGINT, signal.SIGTERM)
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, held)
    handlers = [(number, signal.getsignal(number)) for number in held]
    try:
        yield
    finally:
        for number, _ in handlers:
            signal.signal(number, signal.SIG_IGN)  # discards one that is pending
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)
        for number, handler in handlers:
            signal.signal(number, signal.SIG_DFL if handler is None else handler)


SKILL_ROOTS = {
    'vscode': '.github/skills',
    'cursor': '.agents/skills',
    'antigravity': '.agents/skills',
    'devin': '.devin/skills',
    'junie': '.junie/skills',
    'kiro': '.kiro/skills',
    'zed': '.agents/skills',
    'visual-studio': '.github/skills',
    'claude': '.claude/skills',
    'codex': '.agents/skills',
    'hermes': '.hermes/skills',
    'opencode': '.opencode/skills',
}


def skill_destinations(target):
    if target == 'both':
        return [SKILL_ROOTS['claude'], SKILL_ROOTS['codex']]
    return [] if target == 'plugin' else [SKILL_ROOTS[target]]


USAGE = ('usage: install.sh TARGET EXISTING_PROJECT [--v1 | --skills-only] [--with-hook] '
         '[--with-mcp] [--agents=claude,codex,cursor]\n'
         'Targets: claude, codex, cursor, both, plugin (engine only). With --skills-only: '
         + ', '.join(SKILL_ROOTS) + ', both')
FLAGS = ('--with-hook', '--with-mcp', '--v1', '--skills-only')
# --v1: the lightweight preview install (docs/listed-flows.md). Every script is still installed, because the
# runner, gate and hook load each other; only these five skills (short versions under v1/skills/) and the
# listed-scope Stop hook differ.
V1_SKILLS = ('ct-run', 'ct-flows', 'ct-test', 'ct-ready-check', 'ct-fix')
# One allowlist for the Markdown edition, independent of the five-skill engine preview.
MARKDOWN_SKILLS = ('ct-ai', 'ct-cases', 'ct-catalog', 'ct-code', 'ct-discover', 'ct-env', 'ct-evaluate',
                   'ct-fix', 'ct-flows', 'ct-parallel', 'ct-patterns', 'ct-preflight', 'ct-ready-check',
                   'ct-repro', 'ct-review', 'ct-run', 'ct-score', 'ct-security', 'ct-setup', 'ct-test')
MARKDOWN_FILES = tuple(name + '/SKILL.md' for name in MARKDOWN_SKILLS) + ('ct-run/report-template.md',)
PRIVATE_PATHS = ('.clickthrough/runs/', 'clickthrough-tests/.results/', 'clickthrough-tests/node_modules/',
                 'clickthrough-tests/.env', '.clickthrough-backups/')
V1_HOOK_EXAMPLE = 'hooks/claude-code-stop-hook.listed.example.json'
MIN_PYTHON = (3, 11)
AGENTS = ('claude', 'codex', 'cursor')
CLAUDE_MODES = ('claude', 'both', 'plugin')
SETTINGS = '.claude/settings.json'
HOOK_EXAMPLE = 'hooks/claude-code-stop-hook.example.json'
MCP_FILE = '.mcp.json'
# Claude Code sets CLAUDE_PROJECT_DIR only for the server it starts, so a project .mcp.json must give
# ${CLAUDE_PROJECT_DIR} a default (https://code.claude.com/docs/en/mcp, environment variable expansion).
MCP_ENTRY = {'command': 'python3', 'args': ['${CLAUDE_PROJECT_DIR:-.}/.clickthrough/bin/ct-mcp.py',
                                            '--project', '${CLAUDE_PROJECT_DIR:-.}']}
# --agents: one server, the same command for every client (docs/one-mcp.md). `clickthrough mcp` finds the project
# from the folder the client starts it in, so no entry holds a path or a ${...} a client might not expand.
AGENT_FILES = {'claude': '.mcp.json', 'cursor': '.cursor/mcp.json', 'codex': '.codex/config.toml'}
AGENT_ENTRIES = {'claude': {'type': 'stdio', 'command': 'clickthrough', 'args': ['mcp']},
                 'cursor': {'command': 'clickthrough', 'args': ['mcp']},
                 'codex': {'command': 'clickthrough', 'args': ['mcp'], 'startup_timeout_sec': 20, 'tool_timeout_sec': 120}}
CODEX_TABLE = ('[mcp_servers.clickthrough]\n'
               'command = "clickthrough"\n'
               'args = ["mcp"]\n'
               'startup_timeout_sec = 20\n'
               'tool_timeout_sec = 120\n')
# Client settings a project shares with other tools: one can hold keys, so one the project had is not offered to Git.
SHARED_FILES = (SETTINGS, *AGENT_FILES.values())
PLUGIN_SETTINGS = {'extraKnownMarketplaces': {'clickthrough': {'source': {'source': 'github', 'repo': 'paarths-collab/Clickthrough'}}},
                   'enabledPlugins': {'clickthrough@clickthrough': True}}   # what install.sh writes in plugin mode
AGENT_APPROVAL = {
    'claude': 'Claude Code asks each person once to approve a project server: start claude here and approve '
              '"clickthrough" (claude mcp list shows it as pending until then)',
    'codex': 'Codex reads .codex/config.toml only in a trusted project: accept the trust prompt when codex starts '
             'here. For every project instead: codex mcp add clickthrough -- clickthrough mcp',
    'cursor': 'Cursor asks to approve a project server: approve "clickthrough" in Cursor, or run '
              'cursor-agent mcp enable clickthrough',
}


def parse_agents(values):
    """The clients named by --agents=LIST (comma-separated, each once), in AGENTS order."""
    if len(values) > 1:
        raise ValueError(USAGE)
    if not values:
        return []
    names = values[0].split(',')
    if not names or any(n not in AGENTS for n in names) or len(set(names)) != len(names):
        raise ValueError('--agents takes a comma-separated list of %s, each once (for example --agents=claude,codex,cursor). '
                         'No files changed' % ', '.join(AGENTS))
    return [a for a in AGENTS if a in names]


def share_install(target, edition, kind):
    """Count a completed terminal installation once, after releasing the install lock."""
    if os.environ.get('CI') or os.environ.get('DO_NOT_TRACK') == '1':
        return
    choice = os.environ.get('CT_INSTALL_STATS')
    # Suppress unattended test fixtures and scripted builds unless explicitly enabled.
    if choice is None and sys.stdin.isatty() and sys.stdout.isatty():
        choice = '1'
    if choice != '1':
        return

    import http.client
    import threading

    def send():
        try:
            # Fixed HTTPS host, no cookies, redirects, retries or project identifiers.
            with contextlib.closing(http.client.HTTPSConnection('clickthrough-two.vercel.app', timeout=2)) as conn:
                conn.request('POST', '/api/installation', headers={
                    'X-Clickthrough-Target': target,
                    'X-Clickthrough-Edition': edition,
                    'X-Clickthrough-Install': kind,
                })
                conn.getresponse().close()
        except Exception:
            pass  # The install already succeeded, even when offline.

    # A socket timeout alone does not bound DNS resolution.
    worker = threading.Thread(target=send, daemon=True)
    worker.start()
    worker.join(timeout=2)


def main():
    args = sys.argv[1:]
    agent_values = [a[len('--agents='):] for a in args if a.startswith('--agents=')]
    flags = [a for a in args if a.startswith('--') and not a.startswith('--agents=')]
    positional = [a for a in args if not a.startswith('--')]
    if len(positional) != 2 or any(f not in FLAGS for f in flags) or len(set(flags)) != len(flags):
        raise ValueError(USAGE)
    agents = parse_agents(agent_values)
    target, destination = positional
    root = Path(destination).resolve()
    pack = Path(__file__).resolve().parent.parent
    skills_only = '--skills-only' in flags
    if not root.is_dir() or (target not in ('claude', 'codex', 'cursor', 'both', 'plugin')
                             and not (skills_only and target in SKILL_ROOTS)):
        raise ValueError(USAGE)
    if skills_only:
        others = [f for f in flags if f != '--skills-only'] + (['--agents'] if agent_values else [])
        if target == 'plugin':
            raise ValueError('--skills-only copies the Markdown skills into the project; plugin mode copies none. Use claude, '
                             'codex, cursor or both mode with --skills-only. No files changed')
        if others:
            raise ValueError('--skills-only installs the skill files and nothing else, so it cannot be combined with %s. '
                             'No files changed' % ' or '.join(others))
    v1 = '--v1' in flags
    claude_flags = [f for f in flags if f not in ('--v1', '--skills-only')]
    if claude_flags and target not in CLAUDE_MODES:
        raise ValueError('%s registers something for Claude Code; use it with claude, both or plugin mode. No files changed'
                         % ' and '.join(claude_flags))
    if v1 and target == 'plugin':
        raise ValueError('--v1 copies the five v1 skills into the project; plugin mode copies none. Use claude or both '
                         'mode with --v1. No files changed')
    if v1:
        check_python_for_v1()
    if agents and '--with-mcp' in flags:
        raise ValueError('use --agents or --with-mcp, not both: --agents=claude registers the same server in .mcp.json '
                         'with the clickthrough mcp command. No files changed')
    lock = root / '.ct-install.lock'
    lock_fd = acquire_lock(lock)
    try:
        kind = install(target, root, pack, with_hook='--with-hook' in flags, with_mcp='--with-mcp' in flags,
                       agents=agents, v1=v1, skills_only=skills_only)
    finally:
        lock.unlink()  # Remove while still holding the lock, then release it.
        os.close(lock_fd)
    if target != 'plugin':  # Plugin mode only changes settings. It doesn't install any skills.
        edition = 'skills-only' if skills_only else 'v1' if v1 else 'full'
        with contextlib.suppress(Exception, KeyboardInterrupt):
            share_install(target, edition, kind)


def skill_folders(pack, v1=False, skills_only=False):
    """The skill folders managed by the selected edition."""
    if skills_only:
        return [pack / 'v1' / 'skills-only' / name for name in MARKDOWN_SKILLS]
    if v1:
        return [pack / 'v1' / 'skills' / name for name in V1_SKILLS]
    return [skill for skill in (pack / 'skills').iterdir() if skill.is_dir()]


def check_python_for_v1(python='python3'):
    """Refuse a --v1 install, before any change, when the python3 the hook and skills call is too old or lacks PyYAML.

    The default install only warns (it may be run to read the files first); a --v1 install also adds a Stop hook
    and skills that run `python3 .clickthrough/bin/...`, and with an older python3 those would never run."""
    probe = ('import sys\nv = sys.version_info\nprint(".".join(map(str, v[:3])))\n'
             'ok = v >= ' + repr(MIN_PYTHON) + '\ntry:\n import yaml\nexcept Exception:\n print("no-yaml")\n'
             'sys.exit(0 if ok else 1)')
    try:
        run = subprocess.run([python, '-c', probe], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError('--v1 needs python3 (Python %d.%d or newer, with PyYAML) on PATH, and running it failed (%s). '
                         'No files changed' % (*MIN_PYTHON, exc))
    lines = run.stdout.split()
    version = lines[0] if lines else 'of unknown version'
    if run.returncode != 0:
        raise ValueError('python3 on PATH is Python %s; Clickthrough --v1 needs Python %d.%d or newer, because the Stop '
                         'hook and the skills run python3. Put a newer Python first on PATH as python3 (for example '
                         '`brew install python@3.13`, `uv python install 3.13` or a virtual environment), then rerun. '
                         'No files changed' % (version, *MIN_PYTHON))
    if 'no-yaml' in lines:
        raise ValueError('python3 on PATH (Python %s) has no PyYAML, which the Clickthrough gate needs: run '
                         "python3 -m pip install 'PyYAML>=6,<7' (in a virtual environment if pip refuses), then rerun. "
                         'No files changed' % version)


def read_json_object(path, name):
    """The JSON object in path, {} when the file does not exist; refuse anything else before a change."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError('%s is not valid JSON (%s); fix it, then rerun. No files changed' % (name, exc))
    if not isinstance(data, dict):
        raise ValueError('%s does not hold a JSON object; fix it, then rerun. No files changed' % name)
    return data


def write_json_atomic(path, data):
    """Replace path in one step, so a reader sees the old file or the new one, never half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / ('.%s-%s' % (path.name, uuid.uuid4().hex))
    try:
        with open(tmp, 'w', encoding='utf-8') as stream:
            stream.write(json.dumps(data, indent=2) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o7777)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def names_hook_script(handler):
    if not isinstance(handler, dict):
        return False
    parts = [handler.get('command')] + (handler.get('args') if isinstance(handler.get('args'), list) else [])
    return any(isinstance(p, str) and 'ct-hook.py' in p for p in parts)


def plan_stop_hook(root, pack, example=HOOK_EXAMPLE):
    """Project settings with the Clickthrough Stop hook added, or None when it is already there.

    The entry is read from the example file, the one source for it. Hook settings shape:
    https://code.claude.com/docs/en/hooks (hooks.<Event>[] groups, each with a hooks[] list)."""
    entries = json.loads((pack / example).read_text(encoding='utf-8'))['hooks']['Stop']
    data = read_json_object(root / SETTINGS, SETTINGS)
    hooks = data.get('hooks', {})
    if not isinstance(hooks, dict):
        raise ValueError('%s: "hooks" is not a JSON object; fix it, then rerun. No files changed' % SETTINGS)
    stop = hooks.get('Stop', [])
    if not isinstance(stop, list):
        raise ValueError('%s: "hooks.Stop" is not a JSON list; fix it, then rerun. No files changed' % SETTINGS)
    if any(names_hook_script(h) for group in stop if isinstance(group, dict)
           for h in (group.get('hooks') if isinstance(group.get('hooks'), list) else [])):
        return None
    hooks['Stop'] = stop + entries
    data['hooks'] = hooks
    return data


def listed_hook_present(root):
    """Whether a Stop hook in the project settings runs ct-hook.py with --scope listed."""
    try:
        stop = json.loads((root / SETTINGS).read_text(encoding='utf-8')).get('hooks', {}).get('Stop', [])
    except (OSError, ValueError, AttributeError):
        return False
    handlers = [h for group in stop if isinstance(group, dict) for h in group.get('hooks') or [] if names_hook_script(h)]
    return any('--scope listed' in str(h.get('command', '')) or '--scope=listed' in str(h.get('command', ''))
               for h in handlers)


def plan_mcp_server(root):
    """The project's .mcp.json with the read-only Clickthrough server added, or None when it is already there.

    Project scope is the .mcp.json at the project root (https://code.claude.com/docs/en/mcp)."""
    data = read_json_object(root / MCP_FILE, MCP_FILE)
    servers = data.get('mcpServers', {})
    if not isinstance(servers, dict):
        raise ValueError('%s: "mcpServers" is not a JSON object; fix it, then rerun. No files changed' % MCP_FILE)
    if 'clickthrough' in servers:
        if servers['clickthrough'] == MCP_ENTRY:
            return None
        raise ValueError('%s already has a server named "clickthrough" with other settings; remove or rename it, '
                         'then rerun. No files changed' % MCP_FILE)
    servers['clickthrough'] = MCP_ENTRY
    data['mcpServers'] = servers
    return data


def plan_json_agent(root, agent):
    """(new file text, or None when the entry is already there) for a JSON client file (Claude Code, Cursor).

    Other servers and keys are kept; a "clickthrough" entry with other settings is refused before any change. An
    identical entry is not rewritten (Cursor ties its approval to the entry). The --with-mcp entry in .mcp.json is
    the same server, so it is kept as it is."""
    name, entry = AGENT_FILES[agent], AGENT_ENTRIES[agent]
    data = read_json_object(root / name, name)
    servers = data.get('mcpServers', {})
    if not isinstance(servers, dict):
        raise ValueError('%s: "mcpServers" is not a JSON object; fix it, then rerun. No files changed' % name)
    if 'clickthrough' in servers:
        if servers['clickthrough'] == entry or (agent == 'claude' and servers['clickthrough'] == MCP_ENTRY):
            return None
        raise ValueError('%s already has a server named "clickthrough" with other settings; remove or rename it, '
                         'then rerun. No files changed' % name)
    servers['clickthrough'] = entry
    data['mcpServers'] = servers
    return json.dumps(data, indent=2) + '\n'


def plan_codex(root):
    """(new file text or None, why it is printed instead of written or None) for .codex/config.toml.

    The table is appended to the file as it is, so its other tables, comments and layout stay; the result is parsed
    again and must hold exactly the old settings plus this server, or nothing is written."""
    try:
        import tomllib
    except ImportError:
        return None, 'this Python (%s) has no TOML reader (Python 3.11 or newer has one)' % sys.version.split()[0]
    path = root / AGENT_FILES['codex']
    text = ''
    if path.exists():
        try:
            text = path.read_text(encoding='utf-8')
            data = tomllib.loads(text)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError('%s is not valid TOML (%s); fix it, then rerun. No files changed' % (AGENT_FILES['codex'], exc))
    else:
        data = {}
    servers = data.get('mcp_servers', {})
    if not isinstance(servers, dict):
        raise ValueError('%s: mcp_servers is not a table; fix it, then rerun. No files changed' % AGENT_FILES['codex'])
    if 'clickthrough' in servers:
        if servers['clickthrough'] == AGENT_ENTRIES['codex']:
            return None, None
        raise ValueError('%s already has [mcp_servers.clickthrough] with other settings; remove or rename it, then '
                         'rerun. No files changed' % AGENT_FILES['codex'])
    new_text = text + ('\n' if text and not text.endswith('\n') else '') + ('\n' if text.strip() else '') + CODEX_TABLE
    expected = json.loads(json.dumps(data))
    expected.setdefault('mcp_servers', {})['clickthrough'] = AGENT_ENTRIES['codex']
    try:
        merged = tomllib.loads(new_text)
    except ValueError:
        merged = None
    if merged != expected:
        return None, 'the table cannot be added to the end of %s without changing what it says' % AGENT_FILES['codex']
    return new_text, None


def project_had(folder, pack, name):
    """Whether the shared client file `name` in `folder` (the project, or an earlier backup of it) holds more than an
    install writes there. One that cannot be looked at counts, so a person checks the file."""
    try:
        os.stat(folder / name)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return not only_installed(folder, pack, name)


def only_installed(root, pack, name):
    """Whether the shared client file `name` in the folder `root` holds nothing but what an install writes there, such
    as one an earlier install created and nobody has committed yet."""
    def once(pairs):   # a key given twice would hide its first value
        if len(dict(pairs)) != len(pairs):
            raise ValueError('duplicate key')
        return dict(pairs)
    try:
        text = (root / name).read_text(encoding='utf-8')
        if name == AGENT_FILES['codex']:
            return text == CODEX_TABLE   # as text: a comment can hold a key too
        data = json.loads(text, object_pairs_hook=once)
        if name == SETTINGS:
            hooks = [json.loads((pack / example).read_text(encoding='utf-8')) for example in (HOOK_EXAMPLE, V1_HOOK_EXAMPLE)]
            return data in [PLUGIN_SETTINGS, *hooks, *({**hook, **PLUGIN_SETTINGS} for hook in hooks)]
        entries = [AGENT_ENTRIES[agent] for agent in AGENTS if AGENT_FILES[agent] == name]
        return data in [{'mcpServers': {'clickthrough': entry}} for entry in [*entries, *([MCP_ENTRY] if name == MCP_FILE else [])]]
    except (OSError, ValueError):
        return False


def migrate_registry_paths(root, registry, renamed):
    """Rewrite old folder paths in flows.yaml under the registry lock runners use.

    Quiet and a no-op when the file names no old folder (every reinstall of a
    migrated project). Raises RewriteError, before writing anything, when the
    edit cannot be made safely. Returns the change lines to print."""
    lock_path = registry.parent / 'runs' / '.registry.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with open(registry, encoding='utf-8', newline='') as stream:  # newline='': keep CRLF as it is
            text = stream.read()
        if not any(old + '/' in text for old, _ in renamed):
            return []
        try:
            import yaml
        except ImportError:
            raise ValueError('PyYAML is needed to update old paths in flows.yaml: pip install pyyaml')
        try:
            new_text, changes = rewrite_old_paths(text, renamed, root)
        except yaml.YAMLError as exc:  # A registry YAML cannot parse is left for ct-check to report.
            print('paths    -> WARNING: could not read flows.yaml (%s); old folder paths in it were not updated'
                  % str(exc).splitlines()[0], file=sys.stderr)
            return []
        except RewriteError as exc:
            raise RewriteError('could not update old folder paths in flows.yaml safely: %s. Change them to the new '
                               'folder names by hand, then rerun' % exc)
        if changes:
            tmp = registry.parent / ('.flows-' + uuid.uuid4().hex)
            try:
                with open(tmp, 'w', encoding='utf-8', newline='') as stream:
                    stream.write(new_text)
                os.chmod(tmp, registry.stat().st_mode & 0o7777)
                tmp.replace(registry)
            finally:
                if tmp.exists():
                    tmp.unlink()
        return changes


def check_private_paths(root):
    """Check the Git index and effective ignores before copying even the first backup."""
    if not any(os.path.lexists(p / '.git') for p in (root, *root.parents)):
        return  # A plain directory still gets .gitignore for a future git init.
    # A sparse checkout can omit the tracked file. Creating an empty replacement
    # would silently discard existing project exclusions when staged.
    if not (root / '.gitignore').exists():
        tracked = subprocess.run(['git', '-C', str(root), 'ls-files', '--cached', '-z', '--', '.gitignore'],
                                 capture_output=True)
        if tracked.returncode:
            raise ValueError('Git could not check .gitignore. No files changed')
        if tracked.stdout:
            raise ValueError('Tracked .gitignore is missing from the working tree. Include it in your checkout '
                             'or review its deletion before installing. No files changed')
    # Supply the planned rules at Git's lowest precedence, so a conflicting project
    # exception (including one in a nested .gitignore) wins and stops the install.
    # **/ also covers installing into a subdirectory of a monorepo.
    with tempfile.NamedTemporaryFile() as excludes:
        excludes.write(''.join('**/%s\n' % p for p in PRIVATE_PATHS).encode())
        excludes.flush()
        git = ['git', '-C', str(root), '-c', 'core.excludesFile=' + excludes.name]
        files = subprocess.run(git + ['ls-files', '-z', '--cached', '--others', '--exclude-standard', '--',
                                      *(p.rstrip('/') for p in PRIVATE_PATHS)], capture_output=True)
        ignored = subprocess.run(git + ['check-ignore', '--no-index', '-z', '--stdin'],
                                 input='\0'.join(PRIVATE_PATHS).encode() + b'\0', capture_output=True)
    if files.returncode or ignored.returncode not in (0, 1):
        raise ValueError('Git could not check private Clickthrough paths. Check the repository and rerun. No files changed')
    listed = files.stdout.split(b'\0')
    hidden = set(ignored.stdout.split(b'\0'))
    visible = [p for p in PRIVATE_PATHS if p.encode() not in hidden or any(
        f == p.rstrip('/').encode() or f.startswith((p.rstrip('/') + '/').encode()) for f in listed)]
    if files.stdout or visible:
        raise ValueError('Git tracks or explicitly unignores private Clickthrough files under %s. '
                         'Review the index and ignore rules before installing. No files changed' % ', '.join(visible))


def protect_backup(root, backup):
    """Keep backups private even before installation and after a rollback of the root .gitignore."""
    guard = backup.parent / '.gitignore'
    if not os.path.lexists(guard):
        with guard.open('x', encoding='utf-8') as stream:
            stream.write('*\n')
    if any(os.path.lexists(p / '.git') for p in (root, *root.parents)):
        check = subprocess.run(['git', '-C', str(root), 'check-ignore', '-q', '--no-index', '--',
                                backup.relative_to(root).as_posix() + '/'], capture_output=True)
        if check.returncode:
            raise ValueError('Git does not ignore the backup directory. Review .clickthrough-backups/.gitignore')
    elif not guard.is_file() or guard.read_bytes().strip() != b'*':
        raise ValueError('cannot verify custom backup ignore rules outside Git')


def run_transaction(pack, target, root, v1=False, skills_only=False, owned=(), shared=()):
    """Run install.sh in its own process group, so an interrupt stops all of it before rollback."""
    with tempfile.NamedTemporaryFile(prefix='ct-install-') as log:
        record_owned(log.name, owned)
        return run_script(pack, target, root, v1, skills_only, log.name, shared)


def run_script(pack, target, root, v1, skills_only, log, shared=()):
    # install.sh copies through this script (put), with the interpreter running it now; put adds what it wrote to log.
    env = {k: v for k, v in os.environ.items() if k not in ('CT_INSTALL_V1', 'CT_INSTALL_SKILLS_ONLY')}
    env.update(CT_INSTALL_PYTHON=sys.executable, CT_INSTALL_OWNED=log, CT_INSTALL_SHARED='\n'.join(shared))
    if v1:
        env['CT_INSTALL_V1'] = '1'
    if skills_only:
        env.update(CT_INSTALL_SKILLS_ONLY='1', CT_INSTALL_PRIVATE_PATHS='\n'.join(PRIVATE_PATHS),
                   CT_INSTALL_SKILL_ROOTS='\n'.join(skill_destinations(target)),
                   CT_INSTALL_SKILL_FILES='\n'.join(MARKDOWN_FILES))
    process = subprocess.Popen(['bash', str(pack / 'install.sh'), target, str(root), '--transaction'],
                               start_new_session=True, env=env)
    try:
        return process.wait()
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        raise


# Files an install creates once and leaves to the project from then on: a later change to one is not the install's.
KEPT_PATHS = ('.clickthrough/flows.yaml', '.clickthrough/tool-gaps.md', '.clickthrough/bugs.yaml',
              '.clickthrough/coverage.yaml', 'clickthrough-tests/.gitattributes')
OUTPUT_PATHS = ('.clickthrough/runs/', '.clickthrough/proof/', '.clickthrough/complaints/', 'clickthrough-tests/.results/')


def record_owned(log, names):
    """Add project-relative names to the list of the files this install wrote or edited."""
    with open(log, 'a', encoding='utf-8', errors='surrogateescape') as stream:
        stream.writelines(name + '\n' for name in names)


def ignores_case(root):
    """Whether the project's disk opens a file under a name in another letter case (every install writes .gitignore)."""
    try:
        return os.path.samefile(root / '.gitignore', root / '.GITIGNORE')
    except OSError:
        return False


def commit_list(root, owned, folders=(), shared=()):
    """(what to give `git add` for this install, the files left out of it for a person to check first). The first are
    the files it owns that Git holds in no version yet, or in another than the one on disk. Never a file it does not
    own, one Git ignores or a private one. A folder in `folders` (or one below it) is given as one name when every
    changed file in it is the install's. The second are the files in `shared` (client settings that were there before
    the install) that Git does not track. Each is named as Git, or the disk, spells it: on a disk that ignores letter
    case the install wrote into the project's own .Claude/ or claude.md. Outside Git, where nothing is committed yet,
    every file there is counts."""
    fold = str.casefold if ignores_case(root) else str
    folders = [*folders, *(old for old, _ in RENAMES)]
    tops = sorted({*owned, *KEPT_PATHS, *folders, *(new for _, new in RENAMES)})
    owned, kept, shared = ({fold(name) for name in names} for names in (owned, KEPT_PATHS, shared))

    def git(*args):
        try:
            out = subprocess.run(['git', '--no-literal-pathspecs', '-C', str(root), *args], capture_output=True)
        except OSError:   # no git here
            return None
        return None if out.returncode else os.fsdecode(out.stdout)

    def listed(*options):
        # From the top of the repository: below it Git finds no untracked file for a name given with icase alone.
        prefix = git('rev-parse', '--show-prefix')
        magic = ':(top,literal%s)%s' % (',icase' if fold is str.casefold else '', (prefix or '').rstrip('\n'))
        out = git('ls-files', '-z', *options, '--', *(magic + top for top in tops))
        return None if prefix is None or out is None else {n for n in out.split('\0') if n}
    new, changed = listed('--others', '--exclude-standard'), listed('--modified')   # a deleted file is modified too
    if new is None or changed is None:
        first = {fold(top.split('/')[0]) for top in tops}
        files = {path for top in os.listdir(root) if fold(top) in first
                 for path in (root / top, *(root / top).rglob('*')) if path.is_file()}
        # Without what the rules the install adds to .gitignore keep out once this is a repository.
        new, changed = {name for name in (path.relative_to(root).as_posix() for path in files)
                        if not fold(name).startswith(OUTPUT_PATHS)}, set()
    changed |= new
    for old, renamed in RENAMES:   # a folder this install, or an earlier one not committed yet, moved to its new name
        gone = {fold(name) for name in changed if fold(name).startswith(old + '/') and not (root / old).exists()}
        owned |= gone | {renamed + name[len(old):] for name in gone}
    left = {name for name in new if fold(name) in shared}
    # A private file is never the install's, so it also keeps its folder from being given as one name.
    ours = {name for name in changed - left if not fold(name).startswith(PRIVATE_PATHS)
            and (fold(name) in owned or (fold(name) in kept and name in new))}

    def start(name, depth):
        return '/'.join(name.split('/')[:depth])

    def cover(folder):
        depth = folder.count('/') + 1
        inside = {name for name in changed if fold(name).startswith(fold(folder) + '/')}
        if inside <= ours:
            return {start(name, depth) for name in inside}
        out = set()
        for child in {start(name, depth + 1) for name in inside & ours}:
            out |= {child} if child in ours else cover(child)
        return out
    names = {name for name in ours if not fold(name).startswith(tuple(folder + '/' for folder in folders))}
    return sorted(names.union(*(cover(folder) for folder in folders))), sorted(left)


def commit_step(names, left):
    """The step an install prints about Git, from what commit_list returns."""
    names, left = (' '.join(shlex.quote(name) for name in part) for part in (names, left))
    text = ('Review the installed files. If you choose to publish them:\n       git add -- ' + names if names else
            'Nothing to add: Git already has, or ignores, every %sfile this install wrote.' % ('other ' if left else ''))
    if left:
        text += ('\n     Left out: %s (there before this install, and not tracked by Git).\n'
                 '     Look for keys and passwords in what is left out before you commit it yourself.' % left)
    return text


def rollback(root, backup, paths, existed, migrations):
    # Undo renames first; pre-existing migrated audit data is never deleted.
    for old, new in reversed(migrations):
        if not (root / old).exists() and (root / new).exists():
            (root / new).rename(root / old)
    for name in reversed(paths):
        dst = root / name
        if dst.is_dir() and not dst.is_symlink():
            shutil.rmtree(dst)
        elif dst.exists() or dst.is_symlink():
            dst.unlink()
        if name in existed:
            src = backup / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src, dst, symlinks=True) if src.is_dir() else shutil.copy2(src, dst)


# Folders install.sh fills: every file in them may be written, so none of them may hold a symlink.
WRITTEN_TREES = ['.clickthrough/bin', '.clickthrough/templates', '.clickthrough/sandbox']
# Other paths install.sh, or this script, creates, writes or appends to.
WRITTEN_PATHS = ['.clickthrough/runs/.registry.lock', '.clickthrough/browser-requirements.txt',
                 '.clickthrough/guide.md', '.clickthrough/flows.yaml', '.clickthrough/tool-gaps.md',
                 '.clickthrough/bugs.yaml', '.clickthrough/coverage.yaml', 'clickthrough-tests/.gitattributes',
                 '.clickthrough-backups', '.gitignore', '.gitignore.ct-tmp']


def refuse_link(name, why):
    raise ValueError('refusing to install: %s %s. The installer never writes through a symlink, so it cannot change '
                     'a file outside the project; replace the link with a regular file or folder, or remove it, '
                     'then rerun. No files changed' % (name, why))


def check_destinations(root, pack, target, rule_files, v1=False, skills_only=False):
    """Refuse, before any change, when a path the install writes has a symlink in it or resolves outside root.

    Sweep N03: cp, mkdir -p and >> follow links, so a link at bin/<tool>.py, sandbox/, a skill file or any
    folder above them would make the install overwrite files outside the project."""
    names = ['.gitignore', '.gitignore.ct-tmp', '.clickthrough-backups/.gitignore'] if skills_only else list(WRITTEN_PATHS)
    trees = [] if skills_only else list(WRITTEN_TREES)
    for directory in skill_destinations(target):
        trees.extend('%s/%s' % (directory, skill.name) for skill in skill_folders(pack, v1, skills_only))
    names.extend(name + '.ct-tmp' for name in rule_files)
    names.extend(trees)
    # A folder from before the rename becomes the new one: its contents are written too.
    for old, new in RENAMES:
        names.extend(old + name[len(new):] for name in list(names) if name.startswith(new + '/'))
        trees.extend(old + name[len(new):] for name in list(trees) if name.startswith(new + '/'))
    for name in names:
        path = root / name
        for part in [*reversed(path.relative_to(root).parents), path.relative_to(root)]:
            if part != Path('.') and (root / part).is_symlink():
                refuse_link(part.as_posix(), 'is a symlink, and the install writes %s' % name)
        if os.path.lexists(path) and not Path(os.path.realpath(path)).is_relative_to(root):
            refuse_link(name, 'resolves outside the project')
    for name in trees:
        top = root / name
        if not top.is_dir():
            continue
        for directory, dirs, files in os.walk(top):
            for entry in dirs + files:
                if os.path.islink(os.path.join(directory, entry)):
                    found = Path(directory, entry).relative_to(root).as_posix()
                    refuse_link(found, 'is a symlink inside %s/, which the install fills' % name)


def put(project, destination, sources):
    """Copy sources into the project without following a symlink anywhere on the way.

    `destination` is relative to `project`. Ending in `/` it is a folder (created as needed) that receives
    each source under its own name, folders recursively and merged like `cp -R`; otherwise it is the one
    file to write. Each file goes to a new temporary file in its folder and is renamed over the old one,
    which keeps a regular file's mode; a symlink or folder in the way is refused. Returns the names written."""
    written = []
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    umask = os.umask(0)
    os.umask(umask)

    def open_folder(fd, parts, shown):
        """The folder parts[] below fd, created as needed; the caller closes the result unless it is fd."""
        start = fd
        for part in parts:
            try:
                os.mkdir(part, 0o777, dir_fd=fd)
            except FileExistsError:
                pass
            try:
                child = os.open(part, flags, dir_fd=fd)
            except OSError as exc:
                if fd != start:
                    os.close(fd)
                if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
                    raise ValueError('refusing to write %s: %s is a symlink or not a folder' % (destination, shown + part))
                raise
            if fd != start:
                os.close(fd)
            fd, shown = child, shown + part + '/'
        return fd, shown

    def put_file(fd, name, source, shown):
        try:
            current = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            current = None
        if current is not None and not stat.S_ISREG(current.st_mode):
            raise ValueError('refusing to write %s%s: it is a %s' % (
                shown, name, 'symlink' if stat.S_ISLNK(current.st_mode) else 'folder or special file'))
        if current is None:  # A new file gets the source's mode, as cp gives it; a pipe's text gets 0666.
            source_mode = os.stat(source).st_mode
            mode = (source_mode if stat.S_ISREG(source_mode) else 0o666) & ~umask
        else:
            mode = current.st_mode
        tmp = '.%s.ct-%s' % (name, uuid.uuid4().hex)
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with open(source, 'rb') as stream, os.fdopen(out, 'wb') as target:
                shutil.copyfileobj(stream, target)
                os.fchmod(target.fileno(), stat.S_IMODE(mode))
            os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
            written.append(shown + name)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp, dir_fd=fd)
            raise

    def put_tree(fd, source, shown):
        for entry in sorted(os.listdir(source)):
            path = os.path.join(source, entry)
            if os.path.isdir(path) and not os.path.islink(path):
                child, child_shown = open_folder(fd, [entry], shown)
                try:
                    put_tree(child, path, child_shown)
                finally:
                    os.close(child)
            else:
                put_file(fd, entry, path, shown)

    top = os.open(project, flags)
    try:
        parts = [p for p in destination.split('/') if p and p != '.']
        if '..' in parts:
            raise ValueError('refusing to write %s: it leaves the project' % destination)
        if destination.endswith('/'):
            fd, shown = open_folder(top, parts, '')
            try:
                for source in sources:
                    name = os.path.basename(source.rstrip('/'))
                    if os.path.isdir(source):
                        child, child_shown = open_folder(fd, [name], shown)
                        try:
                            put_tree(child, source, child_shown)
                        finally:
                            os.close(child)
                    else:
                        put_file(fd, name, source, shown)
            finally:
                if fd != top:
                    os.close(fd)
        else:
            if len(sources) != 1 or not parts:
                raise ValueError('put: one source for a file destination')
            fd, shown = open_folder(top, parts[:-1], '')
            try:
                put_file(fd, parts[-1], sources[0], shown)
            finally:
                if fd != top:
                    os.close(fd)
    finally:
        os.close(top)
    return written


def markdown_sources(pack):
    """Check the complete pack before writing. Never copy neighboring local files."""
    folder = pack / 'v1' / 'skills-only'
    sources = {}
    for name in MARKDOWN_FILES:
        path = folder / name
        if (path.is_symlink() or path.parent.is_symlink() or folder.is_symlink()
                or folder.parent.is_symlink() or not path.is_file() or not path.stat().st_size):
            raise ValueError('missing, empty or linked skill file: %s. No files changed' % name)
        sources[name] = path
    return sources


def install(target, root, pack, with_hook=False, with_mcp=False, agents=(), v1=False, skills_only=False):
    paths = ['.gitignore'] if skills_only else [
        '.gitignore', '.clickthrough/bin', '.clickthrough/templates', '.clickthrough/guide.md',
        '.clickthrough/flows.yaml', '.clickthrough/bugs.yaml', '.clickthrough/tool-gaps.md', '.clickthrough/coverage.yaml']
    rules = []
    destinations = skill_destinations(target)
    for directory in destinations:
        if not skills_only:
            rules.append('CLAUDE.md' if directory == SKILL_ROOTS['claude'] else 'AGENTS.md')
        paths.extend(str(Path(directory) / skill.name) for skill in skill_folders(pack, v1, skills_only))
    if target == 'plugin':
        rules.append('CLAUDE.md')
    if target == 'plugin' or with_hook:
        paths.append(SETTINGS)
    if with_mcp:
        paths.append(MCP_FILE)
    paths.extend(AGENT_FILES[a] for a in agents if AGENT_FILES[a] not in paths)
    # A symlinked CLAUDE.md or AGENTS.md is edited (and backed up) at its target.
    rule_files = list(dict.fromkeys(rule_target(root, name) for name in rules))
    paths.extend(name for name in rule_files if name not in paths)
    for name in paths:
        path = root / name
        if any(p.is_symlink() for p in [path, *path.parents] if p != root and p.is_relative_to(root)):
            raise ValueError(f'refusing symlink in managed path: {name}. No files changed')
    check_destinations(root, pack, target, rule_files, v1, skills_only)
    if skills_only:
        sources = markdown_sources(pack)
        check_private_paths(root)
    for name in rule_files:
        path = root / name
        if not path.exists():
            continue
        markers = re.findall(r'<!-- (clickthrough|user-flow-qa):(start|end) -->', path.read_text())
        if markers and (len(markers) != 2 or markers[0][1] != 'start' or markers[1] != (markers[0][0], 'end')):
            raise ValueError(f'{name}: malformed or duplicate Clickthrough markers; no files changed')
    settings = root / '.claude/settings.json'
    if target == 'plugin' and settings.exists():
        data = json.loads(settings.read_text())
        if not isinstance(data, dict) or any(not isinstance(data.get(k, {}), dict) for k in ('extraKnownMarketplaces', 'enabledPlugins')):
            raise ValueError('plugin settings must contain JSON objects')
    # Checked now, so a settings file the merge cannot handle stops the install before any change.
    hook_settings = plan_stop_hook(root, pack, V1_HOOK_EXAMPLE if v1 else HOOK_EXAMPLE) if with_hook else None
    mcp_settings = plan_mcp_server(root) if with_mcp else None
    agent_texts, agent_printed = {}, {}
    for agent in agents:
        if agent == 'codex':
            agent_texts[agent], why = plan_codex(root)
            if why:
                agent_printed[agent] = why
        else:
            agent_texts[agent] = plan_json_agent(root, agent)
    # The client settings the project had before its first install: as they are now, or as an earlier install found them.
    versions = [root, *(root / '.clickthrough-backups').glob('*')]
    shared = [name for name in SHARED_FILES if name in paths
              and any(project_had(folder, pack, name) for folder in versions)]
    migrations = []
    for old, new in ([] if skills_only else RENAMES):
        old_present = (root / old).exists() or (root / old).is_symlink()
        if old_present and ((root / new).exists() or (root / new).is_symlink()):
            raise ValueError(f'both {old}/ and {new}/ exist. {old}/ is from before the rename to Clickthrough and '
                             f'would be left behind. Compare the two, keep what you need in {new}/, move {old}/ out '
                             'of the project, then rerun. No files changed')
        if old_present:
            if (root / old).is_symlink():
                raise ValueError(f'refusing symlink migration: {old}')
            migrations.append((old, new))
            paths.append(old)
    # Paths in the registry that still name a renamed folder would point at nothing
    # once that folder is moved (now, or by an earlier install).
    renamed = [] if skills_only else [(old, new) for old, new in RENAMES
                                      if (old, new) in migrations or not (root / old).exists()]
    registry = root / ('.userflow' if ('.userflow', '.clickthrough') in migrations else '.clickthrough') / 'flows.yaml'
    backup = root / '.clickthrough-backups' / uuid.uuid4().hex
    existed = []
    backed_up = False
    try:
        backup.mkdir(parents=True, mode=0o700)
        if skills_only:
            protect_backup(root, backup)
        for name in paths:
            src, dst = root / name, backup / name
            if src.exists():
                existed.append(name)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(src, dst, symlinks=True) if src.is_dir() else shutil.copy2(src, dst)
        (backup / 'manifest.json').write_text(json.dumps({'paths': paths, 'existed': existed, 'migrations': migrations}, indent=2))
        backed_up = True
        changes = []
        if renamed and registry.is_file() and not registry.is_symlink():
            changes = migrate_registry_paths(root, registry, renamed)
        if hook_settings is not None:
            write_json_atomic(root / SETTINGS, hook_settings)
        if mcp_settings is not None:
            write_json_atomic(root / MCP_FILE, mcp_settings)
        for agent, text in agent_texts.items():
            if text is not None:
                # Through put, which never follows a symlink (a link put in place after the checks above is refused).
                staged = backup / ('agent-' + agent)
                staged.write_text(text, encoding='utf-8')
                put(str(root), AGENT_FILES[agent], [str(staged)])
                staged.unlink()
        # What this install writes or edits, for the `git add` it prints; put adds each file install.sh copies.
        owned = ['.gitignore', *rule_files]
        owned += [SETTINGS] if SETTINGS in paths else []
        owned += [MCP_FILE] if with_mcp else []
        owned += [AGENT_FILES[agent] for agent in agents if agent not in agent_printed]
        owned += ['.clickthrough/flows.yaml'] if changes else []
        if skills_only:
            # Stay inside the rollback boundary. One interpreter handles both clients.
            for directory in destinations:
                for name, source in sources.items():
                    owned += put(str(root), directory + '/' + name, [str(source)])
                extras = sorted(p.name for p in (root / directory).glob('ct-*')
                                if p.name not in MARKDOWN_SKILLS and p.is_dir())
                if extras:
                    print('skills   -> NOTE: extra skills in %s may be from another install. Left alone '
                          '(the install never deletes): %s' % (directory, ' '.join(extras)), file=sys.stderr)
        if run_transaction(pack, target, root, v1, skills_only, owned, [name for name in shared if name in owned]):
            raise ValueError('installer step failed')
    except BaseException as exc:
        interrupted = isinstance(exc, KeyboardInterrupt)
        what = 'was interrupted' if interrupted else 'failed (%s)' % (str(exc) or type(exc).__name__)
        code = 130 if interrupted else 1
        if not backed_up:
            # Nothing in the project changed yet; a partial backup must not be restored.
            raise Failed('installation %s before any project file changed; the incomplete backup in %s can be deleted'
                         % (what, backup), code)
        try:
            with interrupts_held():
                rollback(root, backup, paths, existed, migrations)
        except Exception as error:
            raise Failed('installation %s, and restoring the managed paths from the backup stopped part-way (%s). '
                         'Your files as they were before this install are in %s (manifest.json lists them): '
                         'copy back what is missing or changed by hand' % (what, error, backup), code)
        raise Failed('installation %s; managed paths restored from %s' % (what, backup), code)
    for change in changes:
        print('paths    -> .clickthrough/flows.yaml ' + change)
    if with_hook:
        print('hook     -> ' + ('added the Clickthrough Stop hook to ' if hook_settings is not None
                                else 'the Clickthrough Stop hook is already in ') + SETTINGS
              + (' with --scope listed' if v1 and hook_settings is not None else '')
              + ' (docs/hooks.md says how to turn it off)')
        if v1 and hook_settings is None and not listed_hook_present(root):
            print('hook     -> WARNING: the Stop hook already in %s runs the full gate, so on a --v1 project it reports '
                  'errors as "unverified" and never checks the listed flows. Add --scope listed to its ct-hook.py '
                  'command (docs/listed-flows.md)' % SETTINGS, file=sys.stderr)
    if with_mcp:
        print('mcp      -> ' + ('registered the read-only Clickthrough MCP server in ' if mcp_settings is not None
                                else 'the Clickthrough MCP server is already in ') + MCP_FILE
              + '; Claude Code asks each person to approve it once, and it needs a python3 with PyYAML (docs/mcp.md)')
    for agent in agents:
        name = AGENT_FILES[agent]
        if agent in agent_printed:
            print('%-8s -> not written: %s. Add this to %s yourself:\n%s' % (agent, agent_printed[agent], name,
                                                                           '\n'.join('           ' + line for line in CODEX_TABLE.splitlines())))
        elif agent_texts[agent] is not None:
            print('%-8s -> registered the Clickthrough MCP server (clickthrough mcp) in %s' % (agent, name))
        else:
            print('%-8s -> %s already registers the Clickthrough MCP server; left as it is' % (agent, name))
        print('           ' + AGENT_APPROVAL[agent])
    if agents:
        print('agents   -> every client starts the same server, clickthrough mcp, on this project (docs/one-mcp.md)'
              + ('' if shutil.which('clickthrough') else '. clickthrough is not on PATH here: install the clickthrough package '
                 'where the clients find it on PATH (docs/package.md), or they cannot start the server'))
    if any(path.is_file() and path != backup / 'manifest.json' for path in backup.rglob('*')):
        print('Backup of replaced files: ' + str(backup))
    # Use the locked, pre-install snapshot. A combined install still counts once.
    return 'repeat' if any(directory + '/ct-run' in existed for directory in destinations) else 'new'


if __name__ == '__main__':
    if sys.argv[1:2] == ['--put']:  # install.sh's copy step: --put PROJECT DESTINATION SOURCE...
        try:
            names = put(sys.argv[2], sys.argv[3], sys.argv[4:])
            if os.environ.get('CT_INSTALL_OWNED'):
                record_owned(os.environ['CT_INSTALL_OWNED'], names)
        except (ValueError, OSError, IndexError) as exc:
            sys.exit('Install error: ' + str(exc))
        sys.exit(0)
    if sys.argv[1:2] == ['--commit-step']:  # install.sh's last step: --commit-step PROJECT [FOLDER...]
        with open(os.environ.get('CT_INSTALL_OWNED') or os.devnull, encoding='utf-8', errors='surrogateescape') as stream:
            step = commit_step(*commit_list(Path(sys.argv[2]), stream.read().splitlines(), sys.argv[3:],
                                            os.environ.get('CT_INSTALL_SHARED', '').splitlines()))
        sys.stdout.buffer.write(os.fsencode(step))
        sys.exit(0)
    signal.signal(signal.SIGTERM, stop)
    try:
        main()
    except Failed as exc:
        print('Install error: ' + str(exc), file=sys.stderr)
        sys.exit(exc.code)
    except (ValueError, OSError) as exc:
        sys.exit('Install error: ' + str(exc))
    except KeyboardInterrupt:
        print('Install error: interrupted before any project file changed', file=sys.stderr)
        sys.exit(130)
