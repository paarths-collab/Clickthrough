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
import shutil
import signal
import subprocess
import sys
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


USAGE = 'usage: install.sh claude|codex|cursor|both|plugin EXISTING_PROJECT [--with-hook] [--with-mcp]'
FLAGS = ('--with-hook', '--with-mcp')
CLAUDE_MODES = ('claude', 'both', 'plugin')
SETTINGS = '.claude/settings.json'
HOOK_EXAMPLE = 'hooks/claude-code-stop-hook.example.json'
MCP_FILE = '.mcp.json'
# Claude Code sets CLAUDE_PROJECT_DIR only for the server it starts, so a project .mcp.json must give
# ${CLAUDE_PROJECT_DIR} a default (https://code.claude.com/docs/en/mcp, environment variable expansion).
MCP_ENTRY = {'command': 'python3', 'args': ['${CLAUDE_PROJECT_DIR:-.}/.clickthrough/bin/ct-mcp.py',
                                            '--project', '${CLAUDE_PROJECT_DIR:-.}']}


def main():
    args = sys.argv[1:]
    flags = [a for a in args if a.startswith('--')]
    positional = [a for a in args if not a.startswith('--')]
    if len(positional) != 2 or any(f not in FLAGS for f in flags) or len(set(flags)) != len(flags):
        raise ValueError(USAGE)
    target, destination = positional
    root = Path(destination).resolve()
    pack = Path(__file__).resolve().parent.parent
    if target not in ('claude', 'codex', 'cursor', 'both', 'plugin') or not root.is_dir():
        raise ValueError(USAGE)
    if flags and target not in CLAUDE_MODES:
        raise ValueError('%s registers something for Claude Code; use it with claude, both or plugin mode. No files changed'
                         % ' and '.join(flags))
    lock = root / '.ct-install.lock'
    lock_fd = acquire_lock(lock)
    try:
        install(target, root, pack, with_hook='--with-hook' in flags, with_mcp='--with-mcp' in flags)
    finally:
        lock.unlink()  # Remove while still holding the lock, then release it.
        os.close(lock_fd)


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


def plan_stop_hook(root, pack):
    """Project settings with the Clickthrough Stop hook added, or None when it is already there.

    The entry is read from the example file, the one source for it. Hook settings shape:
    https://code.claude.com/docs/en/hooks (hooks.<Event>[] groups, each with a hooks[] list)."""
    entries = json.loads((pack / HOOK_EXAMPLE).read_text(encoding='utf-8'))['hooks']['Stop']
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


def run_transaction(pack, target, root):
    """Run install.sh in its own process group, so an interrupt stops all of it before rollback."""
    process = subprocess.Popen(['bash', str(pack / 'install.sh'), target, str(root), '--transaction'],
                               start_new_session=True)
    try:
        return process.wait()
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        raise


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


def install(target, root, pack, with_hook=False, with_mcp=False):
    paths = ['.gitignore', '.clickthrough/bin', '.clickthrough/templates', '.clickthrough/guide.md',
             '.clickthrough/flows.yaml', '.clickthrough/bugs.yaml', '.clickthrough/tool-gaps.md', '.clickthrough/coverage.yaml']
    rules = []
    for mode, directory, rule in [('claude', '.claude/skills', 'CLAUDE.md'), ('codex', '.agents/skills', 'AGENTS.md')]:
        if target == 'both' or target == mode or (target == 'cursor' and mode == 'codex'):
            rules.append(rule)
            paths.extend(str(Path(directory) / skill.name) for skill in (pack / 'skills').iterdir() if skill.is_dir())
    if target == 'plugin':
        rules.append('CLAUDE.md')
    if target == 'plugin' or with_hook:
        paths.append(SETTINGS)
    if with_mcp:
        paths.append(MCP_FILE)
    # A symlinked CLAUDE.md or AGENTS.md is edited (and backed up) at its target.
    rule_files = list(dict.fromkeys(rule_target(root, name) for name in rules))
    paths.extend(name for name in rule_files if name not in paths)
    for name in paths:
        path = root / name
        if any(p.is_symlink() for p in [path, *path.parents] if p != root and p.is_relative_to(root)):
            raise ValueError(f'refusing symlink in managed path: {name}')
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
    hook_settings = plan_stop_hook(root, pack) if with_hook else None
    mcp_settings = plan_mcp_server(root) if with_mcp else None
    migrations = []
    for old, new in RENAMES:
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
    renamed = [(old, new) for old, new in RENAMES if (old, new) in migrations or not (root / old).exists()]
    registry = root / ('.userflow' if ('.userflow', '.clickthrough') in migrations else '.clickthrough') / 'flows.yaml'
    backup = root / '.clickthrough-backups' / uuid.uuid4().hex
    existed = []
    backed_up = False
    try:
        backup.mkdir(parents=True, mode=0o700)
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
        if run_transaction(pack, target, root):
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
              + ' (docs/hooks.md says how to turn it off)')
    if with_mcp:
        print('mcp      -> ' + ('registered the read-only Clickthrough MCP server in ' if mcp_settings is not None
                                else 'the Clickthrough MCP server is already in ') + MCP_FILE
              + '; Claude Code asks each person to approve it once, and it needs a python3 with PyYAML (docs/mcp.md)')
    print('Backup of replaced files: ' + str(backup))


if __name__ == '__main__':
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
