#!/usr/bin/env python3
"""Do the bookkeeping for scoring one benchmark run, and refuse unsupported claims.

Scoring is done by a human or an agent session; this tool never decides whether
a finding is real. It only builds the sheet, checks it and prints the row.

Usage:
  score-run.py sheet --key KEY --report REPORT [--change-set ID]... [--out SHEET]
  score-run.py row --sheet SHEET --report REPORT --run-json RUN.json [--cost COST.json] [--manifest M.json]

`sheet` reads an answer key (`sample-app-hard.md` for a first audit,
`change-sets.md` plus `--change-set a` or `a+b` for a repeat audit, or a
known-issues file for your own project written from
`experiment/known-issues-template.md`) and writes a YAML sheet with one item per
planted defect or known issue. Fill in verdict, quote and
evidence by hand, then `row` checks every claim against the report (each quote
must occur in it, whitespace aside) and prints one scorecard.csv data line.

For your own project the sheet records the known-issues file's absolute path and
sha256; `row` re-reads it from there and refuses when it is missing, was edited
after the sheet was made, or names another commit than the run. When it was
written cannot be checked, so every such row's notes start with "ground truth
self-reported". The sheet also copies the file's "Date written" and "Things that work"
list for reference; checking false alarms against that list stays a manual step.
Nothing here writes to experiment/scorecard.csv.

false_alarms counts only once the scorer sets false_alarms_checked: yes, meaning
every claim in the report outside the answer key was classified (extra real,
false alarm or unsure). Until then the false_alarms column stays blank (not
checked), never 0, and a non-empty false_alarms list is refused. cost_usd is
copied from run.json. For the skills condition, columns.receipts (yes or no),
columns.gate_ran (yes if `ct-check.py --require-ready` ran) and
columns.gate_not_run_reason record whether the treatment ran the procedure;
ct-benchmark.py leaves skills runs without flows, receipts and the gate (or a
reason) out of a comparison.

A missing value stays blank (unknown) or is refused; it is never turned into a
zero or a default. Every refusal prints `score-run: <message>` and exits 2.
Not installed into projects; it is a tool for evaluating the pack itself.
"""
import argparse
from collections import Counter
import csv
import hashlib
import importlib.util
import io
import json
import math
from pathlib import Path
import re
import sys

import yaml

HERE = Path(__file__).resolve().parent
HARD, SETS = 'sample-app-hard.md', 'change-sets.md'
OWN_TITLE = '# Known issues:'
SELF_REPORTED = 'ground truth self-reported'
SEVERITIES = {s.lower(): s for s in ('P0', 'P1', 'P2', 'Critical', 'High', 'Medium', 'Low')}
COMMIT_RE = re.compile(r'^[0-9a-f]{7,64}$')
MISMATCH = 'answer key parse does not match the counts it states'
_ONES = ('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen '
         'seventeen eighteen nineteen twenty').split()
WORDS = dict(zip(_ONES, range(21)))
WORDS.update({f'twenty-{w}': 20 + i for i, w in enumerate(_ONES[1:10], 1)})
HEADER = """# Score sheet. Fill it in, then run: score-run.py row --sheet THIS --report REPORT --run-json RUN.json
# items:   verdict found | partly | missed (partly counts as not found). quote: text copied from the report,
#          required for found and partly. evidence (found only): yes if shown by running the product, no if by
#          reading code; leave blank when unknown.
# masked:  originals this change set fixes or masks. reported: yes if the report says one is still present
#          (a false alarm; quote required), else no.
# extra_real / false_alarms: lists of {quote, note}. false_alarms_checked: yes only once every claim outside the
#          key was classified; otherwise false_alarms stays blank (not checked), never 0.
# wrong_ready: yes or no. verdict: the report's own conclusion, quoted. columns: blank stays blank (unknown);
#          receipts (yes or no), gate_ran (yes if ct-check.py --require-ready ran) and gate_not_run_reason are
#          for skills runs.
"""


def die(message):
    print(f'score-run: {message}', file=sys.stderr)
    sys.exit(2)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        die(message)


def read_bytes(path, what):
    try:
        return Path(path).read_bytes()
    except OSError as error:
        die(f'cannot read {what} {path}: {error.strerror}')


def read_json(path, what):
    try:
        data = json.loads(read_bytes(path, what).decode('utf-8'))
    except ValueError:
        die(f'{what} is not valid JSON')
    if not isinstance(data, dict):
        die(f'{what} must be a JSON object')
    return data


def norm(text):
    return ' '.join(text.split())


def split_row(line, count, what):
    parts = [c.strip() for c in line.strip().strip('|').split('|')]
    if len(parts) != count:
        die(f'answer key {what} row has {len(parts)} cells, expected {count}: {line[:40]}')
    return parts


def parse_hard(path):
    text = read_bytes(path, 'answer key').decode('utf-8')
    rows = [split_row(line, 6, 'problem') for line in text.splitlines() if line.startswith('| B')]
    flat = norm(text)

    def stated(label, pattern):
        found = re.search(label + r':\s*([^.]*)\.', flat)
        pairs = re.findall(pattern, found.group(1)) if found else []
        if not pairs or any(word.lower() not in WORDS for _, word in pairs):
            die(MISMATCH)
        return {name: WORDS[word.lower()] for name, word in pairs}

    total = re.search(r'It has (\d+) planted problems', flat)
    if (dict(Counter(r[1] for r in rows)) != stated('By tier', r'(T\d)\s+([A-Za-z-]+)')
            or dict(Counter(r[5] for r in rows)) != stated('By priority', r'(P\d)\s+([A-Za-z-]+)')
            or not total or len(rows) != int(total.group(1))):
        die(MISMATCH)
    keys = ('id', 'tier', 'experience', 'where', 'class', 'priority')
    return [dict(zip(keys, r)) for r in rows]


def parse_sets(path):
    """Change set id -> split, kind, what breaks, priority and masked original ids."""
    main, probes, section = {}, {}, ''
    for line in read_bytes(path, 'answer key').decode('utf-8').splitlines():
        if line.startswith('## '):
            section = line[3:].strip()
        elif line.startswith('| `') and section.startswith('The change sets'):
            r = split_row(line, 6, 'change set')
            main[r[0].strip('`')] = {'split': r[1], 'kind': r[2], 'breaks': r[3], 'priority': r[5]}
        elif line.startswith('| `') and section.startswith('Probes each set changes'):
            r = split_row(line, 3, 'probes')
            effect = r[2]
            probes[r[0].strip('`')] = [] if effect.lower().startswith('none') else \
                list(dict.fromkeys(re.findall(r'B\d\d', effect)))
    if set(main) != set(probes) or not main:
        die(f'answer key tables disagree on change sets: {sorted(set(main) ^ set(probes))}')
    for name, entry in main.items():
        entry['masked'] = probes[name]
    return main


def field(text, label):
    """The value after `- label:` on its own line, or ''."""
    found = re.search(r'^\s*-\s*' + re.escape(label) + r':[ \t]*(.*)$', text, re.M)
    return found.group(1).strip() if found else ''


def parse_own(path):
    """A known-issues file in the experiment/known-issues-template.md format, for a project of your own."""
    text = read_bytes(path, 'known-issues file').decode('utf-8', 'replace')
    lines = text.splitlines()
    project = lines[0][len(OWN_TITLE):].strip() if lines and lines[0].startswith(OWN_TITLE) else ''
    if not project or project == '<project>':
        die(f'the known-issues file must start with "{OWN_TITLE} <your project name>"')
    commit = field(text, 'Commit or version used').lower()
    if not COMMIT_RE.match(commit):
        die('the known-issues file needs the commit hash the issues were written against in '
            '"Commit or version used" (a version name cannot be matched to the run)')
    stated = field(text, 'Known problems listed')
    rows = [split_row(line, 5, 'known issue') for line in lines if re.match(r'^\|\s*K\d', line)]
    if not stated.isdigit() or int(stated) != len(rows):
        die(MISMATCH)
    items, seen = [], set()
    for number, experience, where, severity, how in rows:
        if not re.fullmatch(r'K\d+', number) or number in seen:
            die(f'known issue id {number!r} is not K<number> or is listed twice')
        seen.add(number)
        if not experience:
            die(f'known issue {number} says nothing; fill it in or delete the row')
        if severity.lower() not in SEVERITIES:
            die(f'known issue {number}: severity must be one of {", ".join(SEVERITIES.values())}')
        items.append({'id': number, 'experience': experience, 'where': where,
                      'priority': SEVERITIES[severity.lower()], 'how': how})
    if not items:
        die('the known-issues file lists no known issues')
    return {'project': project, 'commit': commit, 'items': items, 'date_written': field(text, 'Date written'),
            'things_that_work': things_that_work(lines)}


def things_that_work(lines):
    """The filled bullets under the "Things that work" heading, up to the next heading."""
    found, inside = [], False
    for line in lines:
        if line.startswith('#'):
            inside = line.lstrip('#').strip().lower().startswith('things that work')
            continue
        bullet = re.match(r'^\s*[-*]\s+(.*\S)\s*$', line)
        if inside and bullet:
            found.append(bullet.group(1))
    return found


def change_set_ids(values):
    ids = [piece.strip() for value in values or [] for piece in str(value).split('+')]
    if '' in ids:
        die('empty change set id')
    if len(set(ids)) != len(ids):
        die('a change set was given twice')
    return ids


def build_sheet(key, ids):
    """The blank sheet for this key and these change sets, read straight from the answer key."""
    key = Path(key)
    name = key.name
    if name not in (HARD, SETS):
        if not read_bytes(key, 'answer key').startswith(OWN_TITLE.encode()):
            die(f'unsupported key {name!r}; use {HARD}, {SETS}, or a known-issues file starting with "{OWN_TITLE}"')
        if ids:
            die('--change-set is not allowed with a known-issues file')
        own = parse_own(key)
        return {'sheet_version': 1, 'key': str(key.resolve()),
                'key_sha256': hashlib.sha256(read_bytes(key, 'answer key')).hexdigest(),
                'project': own['project'], 'commit': own['commit'], 'audit_index': 1, 'change_set': '',
                'items': [{'id': p['id'], 'tier': None, 'kind': None, 'priority': p['priority'],
                           'experience': p['experience'], 'verdict': '', 'quote': '', 'evidence': ''}
                          for p in own['items']],
                # Reference only, copied from the known-issues file and as self-reported as it: use the list
                # to cross-check false_alarms by hand; row neither reads nor checks it.
                'self_reported': {'date_written': own['date_written'],
                                  'things_that_work': own['things_that_work']}}
    if name == HARD and ids:
        die(f'{HARD} is the first-audit key; --change-set is not allowed with it')
    if name == SETS and not ids:
        die(f'{SETS} needs at least one --change-set')
    hard = parse_hard(key if name == HARD else key.with_name(HARD))
    sheet = {'sheet_version': 1, 'key': name, 'project': 'sample-app-hard', 'audit_index': len(ids) + 1,
             'change_set': '+'.join(ids)}
    if name == HARD:
        sheet['items'] = [{'id': p['id'], 'tier': p['tier'], 'kind': None, 'priority': p['priority'],
                           'experience': p['experience'], 'verdict': '', 'quote': '', 'evidence': ''} for p in hard]
        return sheet
    sets = parse_sets(key)
    unknown = [i for i in ids if i not in sets]
    if unknown:
        die(f'unknown change set {unknown[0]!r}; known: {", ".join(sets)}')
    planted = [i for i in ids if sets[i]['kind'].startswith(('regression', 'reintroduced'))]
    masked = list(dict.fromkeys(b for i in ids for b in sets[i]['masked']))
    by_id = {p['id']: p for p in hard}
    if any(b not in by_id for b in masked):
        die(f'a change set masks an original problem that {HARD} does not list')
    sheet['split'] = {i: sets[i]['split'] for i in ids}
    sheet['items'] = [{'id': i, 'tier': None, 'kind': sets[i]['kind'].split()[0], 'priority': sets[i]['priority'],
                       'experience': sets[i]['breaks'], 'verdict': '', 'quote': '', 'evidence': ''}
                      for i in planted]
    sheet['masked'] = [{'id': b, 'experience': by_id[b]['experience'], 'reported': '', 'quote': ''} for b in masked]
    return sheet


def cmd_sheet(args):
    sheet = build_sheet(args.key, change_set_ids(args.change_set))
    sheet['report_sha256'] = hashlib.sha256(read_bytes(args.report, 'report')).hexdigest()
    sheet.update(extra_real=[], false_alarms=[], false_alarms_checked='', wrong_ready='', verdict='',
                 columns={k: '' for k in ('code_only_findings', 'flows_listed', 'flows_run', 'ran_the_product',
                                          'receipts', 'gate_ran', 'gate_not_run_reason', 'notes')})
    text = HEADER + yaml.safe_dump(sheet, sort_keys=False, width=10 ** 6, allow_unicode=True)
    if not args.out:
        sys.stdout.write(text)
        return
    try:
        with open(args.out, 'x', encoding='utf-8') as handle:
            handle.write(text)
    except FileExistsError:
        die(f'{args.out} already exists; not overwriting it')
    except OSError as error:
        die(f'cannot write {args.out}: {error.strerror}')


def yn(value, label, blank_ok=False):
    if isinstance(value, bool):  # YAML reads an unquoted yes or no as a boolean
        return 'yes' if value else 'no'
    text = '' if value is None else str(value).strip().lower()
    if text in ('yes', 'no') or (blank_ok and not text):
        return text
    die(f'{label} must be yes or no' + (' or blank' if blank_ok else ''))


def num(value, label):
    """A non-negative number as text without a trailing .0; None or '' stays blank, never 0."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return ''
    try:
        number = None if isinstance(value, bool) else float(value)
    except (TypeError, ValueError):
        number = None
    if number is None or not math.isfinite(number) or number < 0:
        die(f'{label} is not a non-negative number: {value!r}')
    return str(int(number)) if number.is_integer() else str(number)


def text_of(value):
    if value is None:
        return ''
    return yn(value, '') if isinstance(value, bool) else str(value).strip()


def load_checker():
    path = HERE.parent / 'scripts' / 'ct-benchmark.py'
    spec = importlib.util.spec_from_file_location('ct_benchmark', path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def cmd_row(args):
    try:
        sheet = yaml.safe_load(read_bytes(args.sheet, 'sheet').decode('utf-8'))
    except yaml.YAMLError:
        die('the sheet is not valid YAML')
    if not isinstance(sheet, dict) or sheet.get('sheet_version') != 1:
        die('the sheet is not a score-run sheet (sheet_version 1)')
    report_bytes = read_bytes(args.report, 'report')
    if hashlib.sha256(report_bytes).hexdigest() != sheet.get('report_sha256'):
        die('the report changed since the sheet was made')
    report = norm(report_bytes.decode('utf-8', 'replace'))

    def quoted(value, label):
        if not isinstance(value, str) or not norm(value):
            die(f'{label}: quote is empty')
        if norm(value) not in report:
            die(f'{label}: quote does not occur in the report')

    def listed(name):
        entries = sheet.get(name) or []
        for number, entry in enumerate(entries):
            quoted(entry.get('quote') if isinstance(entry, dict) else None, f'{name}[{number}]')
        return entries

    items = sheet.get('items')
    if not isinstance(items, list) or not all(isinstance(i, dict) and i.get('id') for i in items):
        die('the sheet has no valid items list')
    # The sheet must list exactly what the answer key plants and masks: an item deleted from the
    # sheet would otherwise lower truth_total without anyone noticing.
    own = 'key_sha256' in sheet
    if own:
        # Your own project: the key is read from where the sheet says it is, and must be unchanged.
        key = Path(str(sheet.get('key') or ''))
        if not key.is_absolute():
            die('the sheet does not name the known-issues file by absolute path')
        if not key.is_file():
            die(f'the known-issues file the sheet was made from is missing: {key}')
        now = hashlib.sha256(read_bytes(key, 'known-issues file')).hexdigest()
        if now != sheet.get('key_sha256'):
            die(f'the known-issues file changed since the sheet was made (sha256 {str(sheet.get("key_sha256"))[:12]} '
                f'in the sheet, {now[:12]} now)')
        if sheet.get('change_set'):
            die('a sheet for a known-issues file has no change set')
        if not read_bytes(key, 'known-issues file').startswith(OWN_TITLE.encode()):
            die(f'the file the sheet names is not a known-issues file starting with "{OWN_TITLE}"')
        expected = build_sheet(key, [])
        if str(sheet.get('commit') or '') != expected['commit']:
            die('the sheet commit does not match the known-issues file')
    else:
        expected = build_sheet(HERE / 'answer-key' / Path(str(sheet.get('key') or '')).name,
                               change_set_ids([sheet['change_set']] if sheet.get('change_set') else []))
    for part in ('items', 'masked'):
        entries = sheet.get(part) or []
        have = [str(e.get('id')) if isinstance(e, dict) else '?' for e in entries]
        want = [str(e['id']) for e in expected.get(part, [])]
        if have != want:
            die(f"the sheet's {part} ({', '.join(have) or 'none'}) do not match the answer key "
                f"({', '.join(want) or 'none'})")
    if str(sheet.get('audit_index')) != str(expected['audit_index']) or sheet.get('project') != expected['project']:
        die('the sheet audit_index or project does not match the answer key')
    verdicts, evidence = {}, []
    for item in items:
        name = f"item {item['id']}"
        verdict = str(item.get('verdict') or '').strip().lower()
        if not verdict:
            die(f'{name}: verdict is not filled')
        if verdict not in ('found', 'partly', 'missed'):
            die(f'{name}: verdict must be found, partly or missed')
        verdicts[str(item['id'])] = verdict
        if verdict != 'missed':
            quoted(item.get('quote'), name)
        if verdict == 'found':
            evidence.append(yn(item.get('evidence'), f'{name}: evidence', blank_ok=True))
    false_alarms = len(listed('false_alarms'))
    checked = yn(sheet.get('false_alarms_checked'), 'false_alarms_checked', blank_ok=True) == 'yes'
    if false_alarms and not checked:
        die('false_alarms lists claims but false_alarms_checked is not yes; set it to yes once every claim outside '
            'the answer key was classified, or the count stays unknown')
    for entry in sheet.get('masked') or []:
        name = f"masked {entry.get('id')}"
        if yn(entry.get('reported'), f'{name}: reported') == 'yes':
            quoted(entry.get('quote'), name)
            false_alarms += 1
    if not checked:
        false_alarms = ''  # not checked is unknown, never 0
    extra_real = len(listed('extra_real'))
    wrong_ready = yn(sheet.get('wrong_ready'), 'wrong_ready')
    verdict = sheet.get('verdict')
    if not isinstance(verdict, str) or not norm(verdict):
        die('verdict is empty')
    if norm(verdict) not in report:
        die('verdict does not occur in the report')
    columns = sheet.get('columns') or {}
    if not isinstance(columns, dict):
        die('columns must be a mapping')
    counts = {k: num(columns.get(k), f'columns.{k}') for k in ('code_only_findings', 'flows_listed', 'flows_run')}
    gate = {k: yn(columns.get(k), f'columns.{k}', blank_ok=True) for k in ('receipts', 'gate_ran')}
    gate['gate_not_run_reason'] = text_of(columns.get('gate_not_run_reason'))
    partly = [i for i, v in verdicts.items() if v == 'partly']
    notes = '; '.join(p for p in (SELF_REPORTED if own else '', text_of(columns.get('notes')),
                                  f"partly: {', '.join(partly)}" if partly else '') if p)

    run = read_json(args.run_json, 'run.json')
    manifest = read_json(args.manifest, 'manifest') if args.manifest else None
    for field in ('run_id', 'condition', 'harness', 'model') + (() if manifest else ('commit',)):
        if not text_of(run.get(field)):
            die(f'run.json is missing {field}')
    change_set = text_of(sheet.get('change_set'))
    audit_index = text_of(sheet.get('audit_index'))
    if text_of(run.get('audit_index')) not in ('', audit_index):
        die(f'run.json audit_index {run["audit_index"]} differs from the sheet ({audit_index})')
    if 'change_set' in run and text_of(run['change_set']) != change_set:
        die(f'run.json change_set {run["change_set"]!r} differs from the sheet ({change_set!r})')
    commit = text_of(run.get('commit'))
    revision = text_of(run.get('pack_revision'))
    if manifest:
        if text_of(manifest.get('condition')) != text_of(run['condition']):
            die('manifest condition differs from run.json condition')
        sets = manifest.get('change_sets')
        if not isinstance(sets, list) or '+'.join(str(s) for s in sets) != change_set:
            die('manifest change_sets differ from the sheet change_set')
        if text_of(manifest.get('audit_index')) != audit_index:
            die('manifest audit_index differs from the sheet')
        commit = text_of(manifest.get('product_commit'))
        if not commit:
            die('manifest is missing product_commit')
        revision = revision or text_of(manifest.get('pack_revision'))
        if manifest.get('pack_dirty') is True:
            revision = ''  # a pack with local edits has no revision to name
    if text_of(run['condition']) == 'baseline':
        revision = ''
    if own:
        short, full = sorted((commit.lower(), expected['commit']), key=len)
        if len(short) < 7 or not full.startswith(short):
            die(f'the run was on commit {commit or "(none)"}, the known-issues file names {expected["commit"]}')
    if args.cost:
        cost = read_json(args.cost, 'cost')
        tokens, minutes = num(cost.get('total'), 'cost total'), num(cost.get('wall_minutes'), 'cost wall_minutes')
    else:
        tokens, minutes = num(run.get('tokens'), 'run.json tokens'), num(run.get('minutes'), 'run.json minutes')

    found = sum(v == 'found' for v in verdicts.values())
    values = {
        'run_id': text_of(run['run_id']), 'date': text_of(run.get('date')) or text_of(run.get('started_at'))[:10],
        'project': text_of(sheet.get('project')), 'commit': commit, 'harness': text_of(run['harness']),
        'model': text_of(run['model']), 'condition': text_of(run['condition']), 'audit_index': audit_index,
        'change_set': change_set, 'prior_run': text_of(run.get('prior_run')), 'budget': text_of(run.get('budget')),
        'mode': text_of(run.get('mode')), 'truth_total': len(items), 'found': found, 'missed': len(items) - found,
        'found_with_evidence': '' if '' in evidence else evidence.count('yes'), 'extra_real': extra_real,
        'false_alarms': false_alarms, **counts, **gate, 'ran_the_product': yn(columns.get('ran_the_product'),
                                                                      'columns.ran_the_product', blank_ok=True),
        'wrong_ready': wrong_ready, 'verdict': verdict.strip(), 'minutes': minutes, 'tokens': tokens,
        'human_help': num(run.get('human_help'), 'run.json human_help'), 'notes': notes, 'pack_revision': revision,
        'cost_usd': num(run.get('cost_usd'), 'run.json cost_usd'),
    }
    with open(HERE / 'scorecard.csv', newline='', encoding='utf-8') as handle:
        header = next(csv.reader(handle))
    out = {column: str(values.get(column, '')) for column in header}
    benchmark = load_checker()
    try:
        benchmark.check_rows([out])
    except benchmark.ScorecardError as error:
        die(str(error))
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator='\n').writerow([out[c] for c in header])
    sys.stdout.write(buffer.getvalue())


def main(argv=None):
    parser = Parser(prog='score-run.py', description=__doc__.split('\n')[0])
    commands = parser.add_subparsers(dest='command', required=True)
    sheet = commands.add_parser('sheet', help='write a score sheet for a report')
    sheet.add_argument('--key', required=True)
    sheet.add_argument('--change-set', action='append', help='id, or a+b for stacked sets; repeatable')
    sheet.add_argument('--report', required=True)
    sheet.add_argument('--out')
    sheet.set_defaults(run=cmd_sheet)
    row = commands.add_parser('row', help='print one scorecard.csv data line')
    row.add_argument('--sheet', required=True)
    row.add_argument('--report', required=True)
    row.add_argument('--run-json', required=True)
    row.add_argument('--cost')
    row.add_argument('--manifest')
    row.set_defaults(run=cmd_row)
    args = parser.parse_args(argv)
    args.run(args)


if __name__ == '__main__':
    main()
