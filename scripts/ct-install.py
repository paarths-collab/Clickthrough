#!/usr/bin/env python3
"""Validate and back up managed paths before invoking the installer; roll back errors."""
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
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
        except OSError:
            owner = os.read(fd, 200).decode(errors='replace').strip()
            os.close(fd)
            raise ValueError('another install is running in this project (%s); wait for it to finish, then rerun'
                             % (owner or 'owner unknown'))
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


def old_path_pattern(old):
    # A path token that starts with the old folder: at the start of the value or after
    # whitespace, a quote, `=`, `:`, `,`, `(` or `[`; optionally written as ./old/.
    return re.compile(r'''(?<![^\s'"=:,(\[])(\./)?''' + re.escape(old) + '/')


def rewrite_old_paths(text, renames):
    """Rewrite path values that start with a renamed folder, keeping comments and layout.
    Commands (keys ending in `command`) have each such path token rewritten; any other
    string is rewritten only when the whole value is one path. Returns (text, changes)."""
    import yaml  # Only needed when there is a registry to migrate.
    patterns = [(old_path_pattern(old), new) for old, new in renames]
    edits = []

    def visit(node, key):
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                visit(v, k.value if isinstance(k, yaml.ScalarNode) else None)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                visit(item, key)
        elif isinstance(node, yaml.ScalarNode) and node.tag == 'tag:yaml.org,2002:str':
            command = isinstance(key, str) and key.endswith('command')
            if not command and re.search(r'\s', node.value.strip()):
                return  # Prose, not a path.
            start, end = node.start_mark.index, node.end_mark.index
            raw = new_raw = text[start:end]
            for pattern, new in patterns:
                if command or pattern.match(node.value.strip()):
                    new_raw = pattern.sub(lambda m, new=new: (m.group(1) or '') + new + '/', new_raw)
            if new_raw != raw:
                edits.append((start, end, new_raw, node.start_mark.line + 1, node.value))

    visit(yaml.compose(text), None)
    changes = []
    for start, end, new_raw, line, value in sorted(edits, reverse=True):
        text = text[:start] + new_raw + text[end:]
    for start, end, new_raw, line, value in sorted(edits):
        changes.append('line %d: %s -> %s' % (line, value, yaml.safe_load(new_raw)))
    return text, changes


def main():
    target, destination = sys.argv[1:]
    root = Path(destination).resolve()
    pack = Path(__file__).resolve().parent.parent
    if target not in ('claude', 'codex', 'cursor', 'both', 'plugin') or not root.is_dir():
        raise ValueError('usage: install.sh claude|codex|cursor|both|plugin EXISTING_PROJECT')
    lock = root / '.ct-install.lock'
    lock_fd = acquire_lock(lock)
    try:
        install(target, root, pack)
    finally:
        lock.unlink()  # Remove while still holding the lock, then release it.
        os.close(lock_fd)


def install(target, root, pack):
    paths = ['.gitignore', '.clickthrough/bin', '.clickthrough/templates', '.clickthrough/guide.md',
             '.clickthrough/flows.yaml', '.clickthrough/bugs.yaml', '.clickthrough/tool-gaps.md', '.clickthrough/coverage.yaml']
    rules = []
    for mode, directory, rule in [('claude', '.claude/skills', 'CLAUDE.md'), ('codex', '.agents/skills', 'AGENTS.md')]:
        if target == 'both' or target == mode or (target == 'cursor' and mode == 'codex'):
            rules.append(rule)
            paths.extend(str(Path(directory) / skill.name) for skill in (pack / 'skills').iterdir() if skill.is_dir())
    if target == 'plugin':
        rules.append('CLAUDE.md')
        paths.append('.claude/settings.json')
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
            text = registry.read_text(encoding='utf-8')
            try:
                new_text, changes = rewrite_old_paths(text, renamed)
            except ImportError:
                raise ValueError('PyYAML is needed to update old paths in flows.yaml: pip install pyyaml')
            except Exception as exc:  # A registry YAML cannot parse is left for ct-check to report.
                print('paths    -> WARNING: could not read flows.yaml (%s); old folder paths in it were not updated'
                      % str(exc).splitlines()[0], file=sys.stderr)
            else:
                if changes:
                    registry.write_text(new_text, encoding='utf-8')
        result = subprocess.run(['bash', str(pack / 'install.sh'), target, str(root), '--transaction'])
        if result.returncode:
            raise ValueError('installer step failed')
    except BaseException as exc:
        if not backed_up:
            raise  # Nothing in the project changed yet; a partial backup must not be restored.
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
        if isinstance(exc, ValueError):
            raise ValueError('installation failed (%s); managed paths restored from %s' % (exc, backup))
        raise
    for change in changes:
        print('paths    -> .clickthrough/flows.yaml ' + change)
    print('Backup of replaced files: ' + str(backup))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit('Install error: ' + str(exc))
