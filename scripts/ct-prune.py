#!/usr/bin/env python3
"""List or remove old run evidence under .clickthrough/runs/.

Dry run unless --delete is given. A run named by flows.yaml or bugs.yaml, the
CURRENT run, and a run holding an open or unreadable review record are never
removed, whatever their age. Receipts must be in the history ledger first. A
folder is a run only if it holds a run.json. See docs/retention.md.
"""
import argparse
import importlib.util
import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ct_core import load_review  # noqa: E402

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


def not_a_run(path):
    """Why a directory is not a run, or None. The runner writes run.json first (ct-new-run.py), so a
    folder without a readable run.json (a dashboard folder, a --save folder, anything else) is left alone."""
    marker = path / 'run.json'
    if os.path.islink(marker) or not os.path.isfile(marker):
        return 'no run.json'
    try:
        data = json.loads(marker.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 'run.json is not readable JSON'
    return None if isinstance(data, dict) else 'run.json is not a JSON object'


def current_run(runs_dir):
    """The run id in runs/CURRENT, or None when there is no CURRENT file."""
    path = runs_dir / 'CURRENT'
    if not os.path.lexists(path):
        return None
    try:
        return path.read_text(encoding='utf-8').strip()
    except (OSError, ValueError) as error:
        raise Refused(f'cannot read .clickthrough/runs/CURRENT: {error}; cannot tell which run is current')


def review_summary(run_path):
    """Review records under a run: counts of findings by state and the records that cannot be trusted.

    A record is trusted only if ct_core.load_review accepts it (well formed, hash intact), the same test
    the readiness gate applies. None when the run has no reviews folder."""
    folder = run_path / 'reviews'
    if not os.path.lexists(folder):
        return None
    summary = {'records': 0, 'open': 0, 'resolved': 0, 'accepted': 0, 'invalid': []}
    if os.path.islink(folder) or not os.path.isdir(folder):
        summary['invalid'].append('reviews')
        return summary
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith('.json'))
    except OSError as error:
        raise Refused(f'cannot read reviews of run {run_path.name!r}: {error}; nothing was deleted')
    for name in names:
        file = folder / name
        record, problem = (None, 'not a regular file') if os.path.islink(file) or not os.path.isfile(file) \
            else load_review(file)
        if problem:
            summary['invalid'].append(name)
            continue
        summary['records'] += 1
        for finding in record['findings']:
            summary[finding['state']] += 1
    return summary if summary['records'] or summary['invalid'] else None


def unsnapshotted_receipts(root, doomed):
    """({run id: receipts of that run missing from the history ledger}, {run id: receipts history could not
    parse}), using ct-history.py's own definitions of a valid receipt (live_facts) and of being in the
    ledger (read_ledger, by key). A receipt history cannot parse is never recorded, so deleting its run
    would lose it without a trace."""
    spec = importlib.util.spec_from_file_location('ct_history', Path(__file__).with_name('ct-history.py'))
    history = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(history)
    try:
        ledger, _problems = history.read_ledger(root)
        live, invalid = history.live_facts(root)
    except (history.Invalid, OSError) as error:
        raise Refused(f'cannot check the history ledger: {error}; run ct-history.py snapshot, '
                      'or pass --no-history to delete without checking')
    missing = {}
    for key, fact in live.items():
        if fact['run_id'] in doomed and key not in ledger:
            missing[fact['run_id']] = missing.get(fact['run_id'], 0) + 1
    unparsable = {}
    for bad in invalid:
        run_id = bad['path'].split('/')[2]  # .clickthrough/runs/<run>/evidence/<attempt>/result.json
        if run_id in doomed:
            unparsable.setdefault(run_id, []).append({'path': bad['path'], 'problems': bad['problems']})
    return missing, unparsable


def prune(project, older_than, delete, include_reviewed=False, check_history=True):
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
    current = current_run(runs_dir) if os.path.isdir(runs_dir) else None
    now, runs, skipped = time.time(), [], []
    # Phase 1: scan every run. A scan failure refuses the whole operation, so
    # nothing has been deleted when it happens.
    for name in names:
        path = runs_dir / name
        if os.path.islink(path):
            skipped.append({'name': name, 'reason': 'symlink'})
            continue
        problem = 'not a directory' if not os.path.isdir(path) else not_a_run(path)
        if problem:
            skipped.append({'name': name, 'reason': f'not a run: {problem}'})
            continue
        try:
            newest, size = scan_run(path)
        except OSError as error:
            raise Refused(f'cannot scan run {name!r}: {error}; nothing was deleted')
        entry = {'run_id': name, 'age_days': round((now - newest) / 86400, 2), 'size_bytes': size,
                 'referenced': name in referenced, 'status': 'kept', 'kept_because': []}
        because = entry['kept_because']
        if entry['age_days'] <= older_than:
            because.append('too_recent')
        if entry['referenced']:
            because.append('referenced')
        if name == current:
            because.append('current_run')
        review = review_summary(path)
        if review:
            entry['review'] = review
            if review['open']:
                because.append('open_review_finding')
            if review['invalid']:
                because.append('review_record_invalid')
            if not review['open'] and not review['invalid'] and not include_reviewed:
                because.append('reviewed')
        runs.append(entry)
    # Phase 1b: a run that would otherwise go must have its receipts in the history ledger.
    doomed = {r['run_id'] for r in runs if not r['kept_because']}
    if doomed and check_history:
        missing, unparsable = unsnapshotted_receipts(root, doomed)
        if missing and delete:
            listing = ', '.join(f'{run} ({count})' for run, count in sorted(missing.items()))
            raise Refused(f'receipts of {listing} are not in .clickthrough/history.jsonl. Run '
                          'ct-history.py snapshot first, or pass --no-history to delete without recording them; '
                          'nothing was deleted')
        for entry in runs:
            if entry['run_id'] in missing:
                entry['kept_because'].append('history_not_snapshotted')
                entry['history_receipts_missing'] = missing[entry['run_id']]
            if entry['run_id'] in unparsable:
                entry['kept_because'].append('receipt_unparsable')
                entry['receipts_unparsable'] = unparsable[entry['run_id']]
    for entry in runs:
        if not entry['kept_because']:
            entry['status'] = 'would_remove'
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
    kept_by_reason = {}
    for entry in runs:
        for reason in entry['kept_because']:
            kept_by_reason[reason] = kept_by_reason.get(reason, 0) + 1
    summary = {'kept': sum(1 for r in runs if r['status'] == 'kept'), 'kept_by_reason': kept_by_reason,
               'not_runs': len(skipped),
               'removed' if delete else 'would_remove': len(candidates),
               'bytes_freed': sum(r['size_bytes'] for r in candidates)}
    if delete:
        summary['errors'] = sum(1 for r in runs if r['status'] == 'error')
    return {'older_than_days': older_than, 'mode': 'delete' if delete else 'dry-run',
            'include_reviewed': include_reviewed, 'history_checked': bool(check_history),
            'runs': runs, 'skipped': skipped, 'summary': summary}


def main(argv=None):
    parser = argparse.ArgumentParser(description='List or remove old evidence runs (dry run by default).')
    parser.add_argument('--project', default='.', help='project root containing .clickthrough/')
    parser.add_argument('--older-than', type=positive_int, required=True, metavar='DAYS',
                        help='only runs whose newest file is older than this many days')
    parser.add_argument('--delete', action='store_true', help='remove unreferenced old runs')
    parser.add_argument('--include-reviewed', action='store_true',
                        help='also remove runs whose review records have only resolved or accepted findings '
                             '(the record is the only trace of who accepted what); open findings and records '
                             'that cannot be verified still keep a run')
    parser.add_argument('--no-history', action='store_true',
                        help='delete runs whose receipts are not in .clickthrough/history.jsonl '
                             '(default: refuse; run ct-history.py snapshot first)')
    args = parser.parse_args(argv)
    try:
        report = prune(Path(args.project), args.older_than, args.delete, args.include_reviewed, not args.no_history)
    except (Refused, OSError) as error:
        print(f'ct-prune: refused: {error}', file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    s = report['summary']
    verb = 'removed' if args.delete else 'would remove'
    count = s.get('removed', s.get('would_remove', 0))
    reasons = ', '.join(f'{reason} {n}' for reason, n in s['kept_by_reason'].items())
    print(f"ct-prune: kept {s['kept']}" + (f' ({reasons})' if reasons else '') +
          f", {verb} {count}, bytes freed {s['bytes_freed']}, not runs {s['not_runs']}", file=sys.stderr)
    if s['kept_by_reason'].get('history_not_snapshotted'):
        print('ct-prune: run ct-history.py snapshot before --delete, or pass --no-history to delete '
              'without recording those receipts', file=sys.stderr)
    if s['kept_by_reason'].get('receipt_unparsable'):
        print('ct-prune: kept runs holding receipts ct-history.py could not parse (see receipts_unparsable): '
              'they were never recorded in the history ledger, so deleting them would lose them without a trace. '
              'Inspect them, then remove those runs by hand or pass --no-history', file=sys.stderr)
    return 1 if any(r['status'] == 'error' for r in report['runs']) else 0


if __name__ == '__main__':
    sys.exit(main())
