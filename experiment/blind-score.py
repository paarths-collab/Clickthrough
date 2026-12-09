#!/usr/bin/env python3
"""Score benchmark reports without knowing their condition, and compare two scorers' sheets.

  blind-score.py blind COHORT... --out DIR --key KEY.json [--second-share 1.0] [--mask REGEX]...
  blind-score.py compare SHEET_A SHEET_B [--json]
  blind-score.py unblind --key KEY.json --sheets DIR [--second DIR] [--guesses FILE]

`blind` copies the report of every finished run in the cohort folders to
DIR/R01/report.md, DIR/R02/report.md, ... in a random order, with the
workspace paths, run folder names and words that name the pack replaced by
[masked]. The scorer gets DIR only. KEY.json, which says which report is
which run and condition, is written outside DIR and is kept from the scorer
until every sheet is final. DIR/second-scorer.txt lists the reports a second,
independent scorer scores too (all of them by default, as a pilot needs).

Score each DIR/<id>/report.md with score-run.py (`sheet`, then fill it in),
saving the sheets as <id>.yaml. `compare` lists every place two sheets of the
same report disagree. `unblind` refuses until every report has its sheet (and
every second-scorer report its second sheet), checks each sheet was made from
that blinded report, and only then prints which run and condition each id is,
with the sha256 of every sheet so none can change afterwards.

Exit 0 on success (compare: the sheets agree), 1 when compared sheets disagree,
2 on a refusal. Not installed into projects; it is a tool for evaluating the pack.
"""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import sys

MASK = '[masked]'
# Words that name the pack or its run folders (ct-cohort-... from before the folders were neutral,
# ws-<random> now); a report of the skills condition would otherwise say so.
DEFAULT_MASKS = [r'\.?clickthrough\b', r'\bct-[a-z][a-z-]*[a-z](?:\.py)?\b', r'\bct(?:_[a-z]+)?\.py\b',
                 r'ct-cohort-[\w-]+', r'(?<![\w-])ws-[a-z0-9_]{8}(?![\w-])', r'\b\d{8}T\d{6}Z-\d\d-[\w-]+']
COUNTED = {'found': 'found', 'partly': 'not found', 'missed': 'not found'}


class Refused(Exception):
    pass


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def inside(path, folder):
    path, folder = Path(path).resolve(), Path(folder).resolve()
    return path == folder or folder in path.parents


# --- blind ---------------------------------------------------------------------------------------

def finished_runs(cohorts):
    runs, skipped = [], []
    for cohort in cohorts:
        folder = Path(cohort) / 'runs'
        if not folder.is_dir():
            raise Refused(f'{cohort} has no runs/ folder; give cohort folders written by run-cohort.py')
        for run in sorted(p for p in folder.iterdir() if p.is_dir()):
            if (run / 'report.md').is_file():
                runs.append(run)
            else:
                skipped.append(str(run))
    if not runs:
        raise Refused('no finished run with a report.md')
    return runs, skipped


def masks_for(run, extra):
    """Regular expressions to mask in this run's report: its paths first, then the general words."""
    patterns = []
    for name in ('manifest.json', 'adapter.json'):
        data = read_json(run / name) or {}
        workspace = data.get('workspace') or (data.get('request') or {}).get('workspace')
        if isinstance(workspace, str) and workspace:
            for form in {workspace, os.path.realpath(workspace), workspace.replace('/private/', '/', 1)}:
                patterns.append(re.escape(form))
    patterns.append(re.escape(str(run.resolve())))
    return patterns + DEFAULT_MASKS + list(extra)


def mask(text, patterns):
    count = 0
    for pattern in patterns:
        text, n = re.subn(pattern, MASK, text, flags=re.I)
        count += n
    return text, count


def cmd_blind(args):
    out, key = Path(args.out), Path(args.key)
    if os.path.lexists(out):
        raise Refused(f'{out} already exists; give a new folder')
    if os.path.lexists(key):
        raise Refused(f'{key} already exists; not overwriting a key')
    if inside(key, out):
        raise Refused('the key must be outside the folder the scorer gets')
    for cohort in args.cohort:
        if inside(out, cohort):
            raise Refused('the scorer folder must be outside the cohort folders, which name the conditions')
    if not 0 < args.second_share <= 1:
        raise Refused('--second-share must be above 0 and at most 1')
    for pattern in args.mask:
        try:
            re.compile(pattern)
        except re.error as error:
            raise Refused(f'--mask {pattern!r} is not a regular expression: {error}')
    runs, skipped = finished_runs(args.cohort)
    chance = random.SystemRandom()
    chance.shuffle(runs)
    width = max(2, len(str(len(runs))))
    ids = [f'R{n:0{width}d}' for n in range(1, len(runs) + 1)]
    second = sorted(chance.sample(ids, min(len(ids), max(args.second_min, math.ceil(args.second_share * len(ids))))))
    out.mkdir(parents=True)
    reports, rows = {}, []
    try:
        for neutral, run in zip(ids, runs):
            original = (run / 'report.md').read_bytes()
            text, count = mask(original.decode('utf-8', 'replace'), masks_for(run, args.mask))
            (out / neutral).mkdir()
            (out / neutral / 'report.md').write_text(text, encoding='utf-8')
            record = read_json(run / 'run.json') or {}
            manifest = read_json(run / 'manifest.json') or {}
            audit_index = manifest.get('audit_index', record.get('audit_index', ''))
            change_set = '+'.join(manifest.get('change_sets') or []) or record.get('change_set', '')
            rows.append({'id': neutral, 'audit_index': audit_index, 'change_set': change_set})
            reports[neutral] = {'run_folder': str(run.resolve()), 'run_id': record.get('run_id'),
                                'condition': record.get('condition') or manifest.get('condition'),
                                'report_sha256': sha256(original), 'blinded_sha256': sha256(text.encode('utf-8')),
                                'masked': count}
        with open(out / 'index.csv', 'w', newline='', encoding='utf-8') as handle:
            writer = csv.DictWriter(handle, fieldnames=['id', 'audit_index', 'change_set'])
            writer.writeheader()
            writer.writerows(sorted(rows, key=lambda r: r['id']))
        (out / 'second-scorer.txt').write_text(''.join(f'{i}\n' for i in second))
        data = {'created_at': datetime.now(timezone.utc).isoformat(), 'cohorts': [str(Path(c).resolve()) for c in args.cohort],
                'masks': [p for p in DEFAULT_MASKS + list(args.mask)], 'second_scorer': second, 'skipped': skipped,
                'reports': reports}
        with open(key, 'x', encoding='utf-8') as handle:
            json.dump(data, handle, indent=2)
            handle.write('\n')
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    print(f'{len(ids)} reports in {out}; {len(second)} for a second scorer (second-scorer.txt). '
          f'Skipped {len(skipped)} run(s) without a report.')
    print(f'The key is {key}. Keep it from the scorers until every sheet is final.')
    return 0


# --- compare -------------------------------------------------------------------------------------

def load_sheet(path):
    try:
        import yaml
    except ImportError:
        raise Refused('comparing sheets needs PyYAML')
    try:
        data = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    except (OSError, yaml.YAMLError) as error:
        raise Refused(f'cannot read sheet {path}: {error}')
    if not isinstance(data, dict) or data.get('sheet_version') != 1:
        raise Refused(f'{path} is not a score-run sheet (sheet_version 1)')
    return data


def text(value):
    if isinstance(value, bool):  # YAML reads an unquoted yes or no as a boolean
        return 'yes' if value else 'no'
    return '' if value is None else str(value).strip().lower()


def by_id(sheet, part, path):
    entries = sheet.get(part) or []
    if not isinstance(entries, list) or not all(isinstance(e, dict) and e.get('id') for e in entries):
        raise Refused(f'{path}: {part} is not a list of items with ids')
    return {str(e['id']): e for e in entries}


def compare(a, b, path_a='A', path_b='B'):
    """Every disagreement between two sheets of one report, and the agreement counts."""
    if a.get('report_sha256') != b.get('report_sha256'):
        raise Refused('the sheets are not of the same report (report_sha256 differs)')
    for field in ('key', 'change_set', 'audit_index'):
        if text(a.get(field)) != text(b.get(field)):
            raise Refused(f'the sheets differ in {field}: they were not made for the same scoring')
    items_a, items_b = by_id(a, 'items', path_a), by_id(b, 'items', path_b)
    if list(items_a) != list(items_b):
        raise Refused('the sheets list different items')
    differences, verdict_agree, counted_agree = [], 0, 0
    for item, entry in items_a.items():
        va, vb = text(entry.get('verdict')), text(items_b[item].get('verdict'))
        if va not in COUNTED or vb not in COUNTED:
            raise Refused(f'item {item}: a verdict is not filled in (found, partly or missed)')
        verdict_agree += va == vb
        counted_agree += COUNTED[va] == COUNTED[vb]
        if va != vb:
            note = 'changes found' if COUNTED[va] != COUNTED[vb] else 'both count as not found'
            differences.append({'what': f'item {item} verdict', 'a': va, 'b': vb, 'note': note})
        elif va == 'found':
            ea, eb = text(entry.get('evidence')), text(items_b[item].get('evidence'))
            if ea != eb:
                differences.append({'what': f'item {item} evidence', 'a': ea or 'blank', 'b': eb or 'blank',
                                    'note': 'changes found_with_evidence'})
    masked_a, masked_b = by_id(a, 'masked', path_a), by_id(b, 'masked', path_b)
    if list(masked_a) != list(masked_b):
        raise Refused('the sheets list different masked problems')
    for item, entry in masked_a.items():
        ra, rb = text(entry.get('reported')), text(masked_b[item].get('reported'))
        if ra != rb:
            differences.append({'what': f'masked {item} reported', 'a': ra or 'blank', 'b': rb or 'blank',
                                'note': 'changes false_alarms'})
    for part in ('extra_real', 'false_alarms'):
        na, nb = len(a.get(part) or []), len(b.get(part) or [])
        if na != nb:
            differences.append({'what': part, 'a': str(na), 'b': str(nb), 'note': f'changes {part}'})
    if text(a.get('wrong_ready')) != text(b.get('wrong_ready')):
        differences.append({'what': 'wrong_ready', 'a': text(a.get('wrong_ready')) or 'blank',
                            'b': text(b.get('wrong_ready')) or 'blank', 'note': 'changes wrong_ready'})
    columns_a, columns_b = a.get('columns') or {}, b.get('columns') or {}
    for column in ('code_only_findings', 'flows_listed', 'flows_run', 'ran_the_product'):
        ca, cb = text(columns_a.get(column)), text(columns_b.get(column))
        if ca != cb:
            differences.append({'what': column, 'a': ca or 'blank', 'b': cb or 'blank', 'note': f'changes {column}'})
    found = [sum(text(e.get('verdict')) == 'found' for e in items.values()) for items in (items_a, items_b)]
    return {'items': len(items_a), 'verdicts_agree': verdict_agree, 'found_agree': counted_agree,
            'found': {'a': found[0], 'b': found[1]}, 'disagreements': differences}


def cmd_compare(args):
    result = compare(load_sheet(args.sheet_a), load_sheet(args.sheet_b), args.sheet_a, args.sheet_b)
    if args.json:
        json.dump(result, sys.stdout, indent=2)
        sys.stdout.write('\n')
    else:
        print(f"items: verdicts agree on {result['verdicts_agree']} of {result['items']}; found or not agrees on "
              f"{result['found_agree']} of {result['items']}; found {result['found']['a']} (A) and "
              f"{result['found']['b']} (B)")
        for item in result['disagreements']:
            print(f"  {item['what']}: A {item['a']}, B {item['b']} ({item['note']})")
        if not result['disagreements']:
            print('  no disagreement')
    return 1 if result['disagreements'] else 0


# --- unblind -------------------------------------------------------------------------------------

def cmd_unblind(args):
    key = read_json(args.key)
    if not key or not isinstance(key.get('reports'), dict):
        raise Refused(f'{args.key} is not a key written by blind-score.py blind')
    sheets, second = Path(args.sheets), Path(args.second) if args.second else None
    if key.get('second_scorer') and second is None:
        raise Refused('the key lists reports for a second scorer; give their sheets with --second')
    if second is not None and second.resolve() == sheets.resolve():
        raise Refused('--second is the first scorer\'s folder; the second scorer\'s sheets must be their own')
    missing, wrong, rows = [], [], []
    for neutral, report in sorted(key['reports'].items()):
        row = {'id': neutral, 'run_folder': report['run_folder'], 'run_id': report.get('run_id'),
               'condition': report.get('condition')}
        for label, folder, needed in (('sheet', sheets, True),
                                      ('second_sheet', second, neutral in (key.get('second_scorer') or []))):
            if not needed:
                continue
            path = folder / f'{neutral}.yaml'
            if not path.is_file():
                missing.append(str(path))
                continue
            sheet = load_sheet(path)
            if sheet.get('report_sha256') != report['blinded_sha256']:
                wrong.append(f'{path} was not made from the blinded report {neutral}')
            row[label] = str(path)
            row[label + '_sha256'] = sha256(path.read_bytes())
        rows.append(row)
    if missing:
        raise Refused(f'{len(missing)} sheet(s) missing, so the key stays closed: {", ".join(missing[:5])}')
    if wrong:
        raise Refused('; '.join(wrong[:5]))
    result = {'unblinded_at': datetime.now(timezone.utc).isoformat(), 'reports': rows}
    if args.guesses:
        guesses = {}
        with open(args.guesses, newline='', encoding='utf-8') as handle:
            for line in csv.DictReader(handle):
                guesses[str(line.get('id', '')).strip()] = str(line.get('guess', '')).strip().lower()
        judged = [r for r in rows if guesses.get(r['id']) not in (None, '', 'unsure')]
        right = sum(guesses[r['id']] == str(r['condition']).lower() for r in judged)
        result['guesses'] = {'reports': len(rows), 'guessed': len(judged), 'right': right}
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write('\n')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    commands = parser.add_subparsers(dest='command', required=True)
    blind = commands.add_parser('blind', help='copy the reports under neutral names, with the key kept apart')
    blind.add_argument('cohort', nargs='+', help='cohort folders written by run-cohort.py')
    blind.add_argument('--out', required=True, help='new folder for the scorer')
    blind.add_argument('--key', required=True, help='new JSON file, outside --out, saying which report is which run')
    blind.add_argument('--second-share', type=float, default=1.0,
                       help='share of reports a second scorer also scores (default 1.0: all, as in a pilot)')
    blind.add_argument('--second-min', type=int, default=6, help='at least this many for the second scorer (default 6)')
    blind.add_argument('--mask', action='append', default=[], metavar='REGEX', help='also mask this (case ignored)')
    blind.set_defaults(run=cmd_blind)
    comp = commands.add_parser('compare', help='list where two sheets of the same report disagree')
    comp.add_argument('sheet_a')
    comp.add_argument('sheet_b')
    comp.add_argument('--json', action='store_true')
    comp.set_defaults(run=cmd_compare)
    unblind = commands.add_parser('unblind', help='reveal the key once every sheet is final')
    unblind.add_argument('--key', required=True)
    unblind.add_argument('--sheets', required=True, help='folder with <id>.yaml from the first scorer')
    unblind.add_argument('--second', help='folder with <id>.yaml from the second scorer')
    unblind.add_argument('--guesses', help='CSV with id,guess: the condition the scorer guessed per report')
    unblind.set_defaults(run=cmd_unblind)
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except Refused as error:
        print(f'blind-score: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
