#!/usr/bin/env python3
"""List or remove old run evidence under .clickthrough/runs/.

Dry run unless --delete is given. A run named by flows.yaml or bugs.yaml is
never removed, whatever its age. See docs/retention.md.
"""
import argparse
import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

import yaml

# Registry file -> (list section, fields whose strings reference runs or run paths).
REFERENCES = {
    'flows.yaml': ('flows', ('last_run',)),
    'bugs.yaml': ('bugs', ('found_in', 'fixed_in', 'proof', 'evidence')),
}


class Refused(Exception):
    pass


def positive_int(text):
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError('must be a positive integer')
    return int(text)


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def referenced_segments(root):
    """Every path segment (or whole id) named by a registry reference.

    flows.yaml is required and must hold a `flows` list: without it nothing can
    be called unreferenced. bugs.yaml is optional, but when present it must hold
    a `bugs` list, so a typo cannot hide references.
    """
    segments = set()
    for filename, (section, fields) in REFERENCES.items():
        path = root / '.clickthrough' / filename
        if not os.path.lexists(path):
            if filename == 'flows.yaml':
                raise Refused('.clickthrough/flows.yaml is missing: cannot tell which runs are referenced')
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
            raise Refused(f'cannot parse {filename}: {error}')
        entries = data.get(section) if isinstance(data, dict) else None
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            raise Refused(f'{filename}: expected a list under {section!r}; '
                          'cannot tell which runs are referenced')
        for entry in entries:
            for field in fields:
                for text in strings(entry.get(field)):
                    segments.update(text.replace('\\', '/').split('/'))
    return segments


def _raise(error):
    raise error


def scan_run(path):
    """Newest mtime and total size inside a run, without following symlinks."""
    newest, size = os.lstat(path).st_mtime, 0
    for dirpath, dirnames, filenames in os.walk(path, onerror=_raise):
        for name in dirnames + filenames:
            st = os.lstat(os.path.join(dirpath, name))
            newest = max(newest, st.st_mtime)
            size += 0 if stat.S_ISDIR(st.st_mode) else st.st_size
    return newest, size


def prune(project, older_than, delete):
    root = project.resolve()
    clickthrough = root / '.clickthrough'
    runs_dir = clickthrough / 'runs'
    for link in (clickthrough, runs_dir):
        if os.path.islink(link):
            raise Refused(f'{link.relative_to(root)} is a symlink; refusing to follow it')
    referenced = referenced_segments(root)
    if os.path.lexists(runs_dir) and not runs_dir.resolve().is_relative_to(root):
        raise Refused('.clickthrough/runs resolves outside the project')
    names = sorted(os.listdir(runs_dir)) if os.path.isdir(runs_dir) else []
    now, runs, skipped = time.time(), [], []
    # Phase 1: scan every run. A scan failure refuses the whole operation, so
    # nothing has been deleted when it happens.
    for name in names:
        path = runs_dir / name
        if os.path.islink(path) or not os.path.isdir(path):
            skipped.append({'name': name, 'reason': 'symlink' if os.path.islink(path) else 'not a directory'})
            continue
        try:
            newest, size = scan_run(path)
        except OSError as error:
            raise Refused(f'cannot scan run {name!r}: {error}; nothing was deleted')
        entry = {'run_id': name, 'age_days': round((now - newest) / 86400, 2), 'size_bytes': size,
                 'referenced': name in referenced, 'status': 'kept'}
        if entry['age_days'] > older_than and not entry['referenced']:
            entry['status'] = 'would_remove'
        runs.append(entry)
    # Phase 2: delete. A failure is recorded on its run and the rest continue,
    # so the report always says what was actually removed.
    if delete:
        for entry in runs:
            if entry['status'] != 'would_remove':
                continue
            try:  # rmtree unlinks symlinks inside a run without following them
                shutil.rmtree(runs_dir / entry['run_id'])
                entry['status'] = 'removed'
            except OSError as error:
                entry['status'], entry['error'] = 'error', str(error)
    candidates = [r for r in runs if r['status'] in ('removed', 'would_remove')]
    summary = {'kept': sum(1 for r in runs if r['status'] == 'kept'),
               'removed' if delete else 'would_remove': len(candidates),
               'bytes_freed': sum(r['size_bytes'] for r in candidates)}
    if delete:
        summary['errors'] = sum(1 for r in runs if r['status'] == 'error')
    return {'older_than_days': older_than, 'mode': 'delete' if delete else 'dry-run',
            'runs': runs, 'skipped': skipped, 'summary': summary}


def main(argv=None):
    parser = argparse.ArgumentParser(description='List or remove old evidence runs (dry run by default).')
    parser.add_argument('--project', default='.', help='project root containing .clickthrough/')
    parser.add_argument('--older-than', type=positive_int, required=True, metavar='DAYS',
                        help='only runs whose newest file is older than this many days')
    parser.add_argument('--delete', action='store_true', help='remove unreferenced old runs')
    args = parser.parse_args(argv)
    try:
        report = prune(Path(args.project), args.older_than, args.delete)
    except (Refused, OSError) as error:
        print(f'ct-prune: refused: {error}', file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    s = report['summary']
    verb = 'removed' if args.delete else 'would remove'
    count = s.get('removed', s.get('would_remove', 0))
    print(f"ct-prune: kept {s['kept']}, {verb} {count}, bytes freed {s['bytes_freed']}", file=sys.stderr)
    return 1 if any(r['status'] == 'error' for r in report['runs']) else 0


if __name__ == '__main__':
    sys.exit(main())
