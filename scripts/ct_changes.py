"""Notice that the product or a flow's test inputs changed, cheaply and then exactly.

Used by `ct-watch.py` (rerun affected flows while you edit) and by
`ct-parallel.py --stop-on-change` (stop a batch the code has moved past).
Standard library plus the read-only helpers of ct_core; it writes nothing.

Two levels:

- `quick_scan(root)` is cheap and runs every poll. In Git it records HEAD, every
  changed or untracked file `git status` lists (ignored files are not listed),
  each listed file's size and modification time (so editing an already modified
  file again is seen), the same for nested repositories and submodules, and the
  audit inputs a receipt depends on (flows.yaml, case cards, test files, shared
  test helpers). Outside Git it returns None: callers then compare `exact_state`
  on a longer interval.
- `file_scan(root)` is the same shape outside Git (the size and modification time
  of each product file and audit input), taken once a change is known, so that
  `changed_paths` can name the files.
- `exact_state(root)` is the product fingerprint receipts record plus a digest of
  the audit inputs that make a receipt stale. A flow's `status`, `last_run` and
  `finding` are left out, so a runner writing its result never counts as a change.
  A file that vanishes while it is read makes it read the tree again.

`changed_paths(before, after)` names the paths whose entry differs between two
scans. It says what changed, never who changed it.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import (content_digest, identity, own_path, product_files, read_registry,  # noqa: E402
                     run_inputs, support_digest, support_files, tool_output)

# Markers in the Git folder while an operation leaves the tree half done.
GIT_OPERATIONS = ('MERGE_HEAD', 'rebase-merge', 'rebase-apply', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'BISECT_LOG')
# How deep quick_scan follows nested repositories and submodules.
NESTED_DEPTH = 3


def _git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], capture_output=True)


def _signature(path):
    """(size, mtime_ns) of a path, 'missing' when it is gone."""
    try:
        stat = os.lstat(path)
    except OSError:
        return 'missing'
    return f'{stat.st_size}:{stat.st_mtime_ns}'


def _registry_refs(root):
    """Project-relative paths of the audit inputs a receipt depends on, besides the product."""
    names = {'.clickthrough/flows.yaml'}
    cases = Path(root) / '.clickthrough/cases'
    if cases.is_dir():
        names |= {str(p.relative_to(root)) for p in cases.rglob('*') if p.is_file()}
    try:
        registry = read_registry(root)
    except Exception:  # an unreadable registry still changes the flows.yaml entry
        return names, None
    for entry in [e for key in ('flows', 'surfaces', 'goals') for e in registry.get(key) or []]:
        if isinstance(entry, dict):
            for ref in (entry.get('test_file'), entry.get('cases')):
                if isinstance(ref, str) and ref:
                    names.add(os.path.normpath(ref))
    names |= set(support_files(root, registry))
    return names, registry


def _status_entries(root, depth, prefix=''):
    """{path: signature} for what `git status` lists under `root`, nested repositories included."""
    # status names paths from the top of the repository, which may be above `root` (a project in a subfolder):
    # list this folder only, and take its own path off each name.
    inside = _git(root, 'rev-parse', '--show-prefix')
    listed = _git(root, 'status', '--porcelain=v2', '-z', '--untracked-files=all', '--ignore-submodules=none',
                  '--', '.')
    if inside.returncode != 0 or listed.returncode != 0:
        return None
    above = len(os.fsdecode(inside.stdout).rstrip('\n'))
    entries = {}
    records = os.fsdecode(listed.stdout).split('\0')
    i = 0
    while i < len(records):
        record = records[i]
        i += 1
        if not record or record.startswith('#'):
            continue
        kind = record[0]
        if kind == '?':
            name, line = record[2:], '?'
        elif kind == '1':
            parts = record.split(' ', 8)
            name, line = parts[8], ' '.join(parts[1:3])
        elif kind == '2':
            parts = record.split(' ', 9)
            name, line = parts[9], ' '.join(parts[1:3])
            i += 1  # the original path of a rename follows
        elif kind == 'u':
            parts = record.split(' ', 10)
            name, line = parts[10], 'unmerged'
        else:
            continue
        name = name[above:].rstrip('/')
        if own_path(name) or (kind == '?' and tool_output(name)):
            continue
        path = Path(root) / name
        entries[prefix + name] = line + ' ' + _signature(path)
        if depth > 0 and path.is_dir() and not path.is_symlink() and (path / '.git').exists():
            nested = _status_entries(path, depth - 1, prefix + name + '/')
            nested_head = _git(path, 'rev-parse', 'HEAD')
            entries[prefix + name + '/HEAD'] = nested_head.stdout.decode(errors='replace').strip()
            entries.update(nested or {})
    return entries


def quick_scan(root):
    """A cheap record of the tree: {'head': ..., 'entries': {path: signature}}, or None outside Git."""
    root = Path(root).resolve()
    head = _git(root, 'rev-parse', 'HEAD')
    entries = _status_entries(root, NESTED_DEPTH)
    if entries is None:
        return None
    return _scan(root, head.stdout.decode(errors='replace').strip() if head.returncode == 0 else 'none', entries)


def file_scan(root):
    """The shape of quick_scan outside Git: every product file's size and modification time, and the audit
    inputs'. It reads no content: whether anything changed is for exact_state to say; this names the files."""
    root = Path(root).resolve()
    return _scan(root, 'none', {name: _signature(root / name) for name in product_files(root)})


def _scan(root, head, entries):
    refs, _ = _registry_refs(root)
    for name in refs:
        entries['audit:' + name] = _signature(root / name)
    return {'head': head, 'entries': entries}


def changed_paths(before, after, root=None):
    """Sorted paths whose entry differs between two quick scans. A moved HEAD adds the files Git says it changed."""
    if before is None or after is None:
        return []
    old, new = before['entries'], after['entries']
    names = {name for name in set(old) | set(new) if old.get(name) != new.get(name)}
    if before['head'] != after['head'] and root is not None:
        diff = _git(root, 'diff', '--name-only', '--relative', '-z', before['head'], after['head'], '--')
        if diff.returncode == 0:
            names |= set(os.fsdecode(diff.stdout).split('\0')) - {''}
        else:
            names.add('HEAD')
    return sorted(name[len('audit:'):] if name.startswith('audit:') else name for name in names)


REGISTRY = '.clickthrough/flows.yaml'


def relevant(paths, moved):
    """The paths without flows.yaml when the audit inputs did not change: then only result fields
    (status, last_run, finding) changed in it, which no receipt depends on."""
    return [name for name in paths if name != REGISTRY or moved['audit_changed']]


def audit_digest(root, registry=None):
    """Digest of the inputs that make a receipt stale besides the product: each flow's definition, target and
    stubs (as a receipt binds them, without status, last_run and finding), each test file, the case cards and
    the shared test helpers. Approvals, coverage, bugs and runs/ are left out."""
    root = Path(root).resolve()
    h = hashlib.sha256()
    try:
        registry = registry or read_registry(root)
    except Exception as exc:  # an unreadable registry is a state of its own: hash its bytes
        h.update(b'unreadable\0' + type(exc).__name__.encode())
        path = root / '.clickthrough/flows.yaml'
        h.update(path.read_bytes() if path.is_file() else b'missing')
        return h.hexdigest()
    flows = [f for f in registry.get('flows') or [] if isinstance(f, dict)]
    pinned = sorted((json.dumps(f.get('id'), default=str), json.dumps(run_inputs(registry, f, 'local'),
                                                                     sort_keys=True, default=str)) for f in flows)
    h.update(json.dumps([pinned, registry.get('run')], sort_keys=True, default=str).encode())
    refs, _ = _registry_refs(root)
    for name in sorted(refs - {'.clickthrough/flows.yaml'}):
        path = root / name
        try:
            value = content_digest(path) if path.is_file() else 'missing'
        except OSError:
            value = 'unreadable'
        h.update(name.encode() + b'\0' + value.encode() + b'\0')
    h.update(b'support\0' + support_digest(root, registry).encode())
    return h.hexdigest()


# How often exact_state reads the tree again when a file vanished (or was replaced) while it was read.
EXACT_ATTEMPTS = 5


def exact_state(root):
    """{'product_sha256', 'audit_sha256'}: the product fingerprint receipts record, and audit_digest.
    A file deleted or replaced between being listed and being read (an editor's temporary file, a build) is
    an OSError from the reader: the tree is still moving, so it is read again a moment later. Only when it
    keeps failing is the OSError raised."""
    for attempt in range(EXACT_ATTEMPTS):
        try:
            return {'product_sha256': identity(root)['product_sha256'], 'audit_sha256': audit_digest(root)}
        except OSError:
            if attempt == EXACT_ATTEMPTS - 1:
                raise
            time.sleep(0.1 * (attempt + 1))


def compare(before, after):
    """{'product_changed': bool, 'audit_changed': bool} between two exact states."""
    return {'product_changed': before['product_sha256'] != after['product_sha256'],
            'audit_changed': before['audit_sha256'] != after['audit_sha256']}


def git_operation(root):
    """The name of a Git operation in progress (a merge, rebase, cherry-pick, revert or bisect), or None."""
    found = _git(root, 'rev-parse', '--absolute-git-dir')
    if found.returncode != 0:
        return None
    folder = Path(os.fsdecode(found.stdout).strip())
    for marker in GIT_OPERATIONS:
        if (folder / marker).exists():
            return marker
    return None
