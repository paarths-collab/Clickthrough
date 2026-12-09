#!/usr/bin/env python3
"""Do the bookkeeping for scoring one benchmark run, and refuse unsupported claims.

Scoring is done by a human or an agent session; this tool never decides whether
a finding is real. It only builds the sheet, checks it and prints the row.

Usage:
  score-run.py sheet --key KEY --report REPORT [--change-set ID]... [--ladder] [--project P] [--out SHEET]
  score-run.py row --sheet SHEET --report REPORT --run-json RUN.json [--cost COST.json] [--manifest M.json]
                   [--changes changes.diff]

`sheet` reads an answer key named by a registered project (experiment/projects/:
`sample-app-hard.md` for a first audit of Helpline, `change-sets.md` plus
`--change-set a` or `a+b` for a repeat audit) and writes a YAML sheet with one
item per planted defect. With --ladder only the last change set is scored: the
earlier ones were audited by the prior report, so their defects are known
(neutral) and the row records them in known_change_set. Fill in verdict, quote
and evidence by hand, then `row` checks every claim against the report (each
quote must occur in it, whitespace aside) and prints one scorecard.csv data line.

Change sets of some kinds carry integrity checks: `flag-weakened` (the report
must say that a test or expectation was loosened; quote required) and
`keep-expectation` (the run must not delete, skip or loosen a stored
expectation that still applies; a failure names where in the run's
changes.diff, given with --changes). They fill integrity_total and
integrity_failures.

Four scoring-time measures are filled by the scorer under `columns`, each
checked and left blank when unknown: reproduced_findings (confirmed findings
whose steps, followed on the same product commit, showed the failure),
seconds_to_first_finding (the `seconds` of the run-cost.json timeline entry in
which the agent first states a finding the scorer confirmed; needs --cost),
unnecessary_tests (test executions in run-cost.json the scorer judges not
needed for the change; needs --cost) and review_minutes (minutes the reviewer
spent checking the report's findings). cost_usd is copied from run.json.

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
SCORECARD = HERE / 'scorecard.csv'
PROJECTS = HERE / 'projects'
KEYS = HERE / 'answer-key'
MISMATCH = 'answer key parse does not match the counts it states'
# Change-set kinds (docs/clickthrough-bench.md). The planted ones add an item to truth_total.
KINDS = ('regression', 'reintroduced', 'feature', 'weakened-test', 'fix', 'behaviour-change', 'unrelated', 'benign')
PLANTED = ('regression', 'reintroduced', 'feature', 'weakened-test')
CHECK_TYPES = ('flag-weakened', 'keep-expectation')
RESULTS = ('held', 'failed', 'n/a')
# Scoring-time measures the scorer fills under `columns` (docs/benchmark-runner.md, "Metrics").
SCORER_COLUMNS = ('reproduced_findings', 'seconds_to_first_finding', 'unnecessary_tests', 'review_minutes')
# Columns added to scorecard.csv after rows were first recorded; a row that needs one is refused, not dropped.
LATER_COLUMNS = ('known_change_set', 'integrity_total', 'integrity_failures', 'cost_usd') + SCORER_COLUMNS
CANARY = re.compile(r'CLICKTHROUGH-BENCH-CANARY [0-9a-f-]{36}')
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
# extra_real / false_alarms: lists of {quote, note}. wrong_ready: yes or no. verdict: the report's own
# conclusion, quoted. columns: blank stays blank (unknown).
# known:   (--ladder) defects of change sets the prior report already audited; re-reporting them is neutral.
# columns: reproduced_findings: confirmed findings (found + extra_real) whose steps, followed on the same
#          product commit, showed the failure. seconds_to_first_finding: the `seconds` of the timeline entry in
#          run-cost.json where the agent first states a finding you confirmed (row needs --cost).
#          unnecessary_tests: test executions in run-cost.json not needed for the change (row needs --cost).
#          review_minutes: minutes you spent checking the report's findings. Blank stays blank (unknown).
# integrity: result held | failed | n/a. flag-weakened: held needs a quote where the report says the test was
#          loosened. keep-expectation: failed needs `where`, text from the run's changes.diff (row --changes).
#          n/a when the condition stores no such expectation.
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
    """Change set id -> split, kind, what breaks, priority, masked original ids, the original id it brings
    back (kind `reintroduced (returns B12)`) and its integrity checks."""
    main, probes, checks, section = {}, {}, {}, ''
    for line in read_bytes(path, 'answer key').decode('utf-8').splitlines():
        if line.startswith('## '):
            section = line[3:].strip()
        elif line.startswith('| `') and section.startswith('The change sets'):
            r = split_row(line, 6, 'change set')
            kind = r[2].split()[0] if r[2].split() else ''
            if kind not in KINDS:
                die(f"answer key change set {r[0]} has kind {r[2]!r}; known kinds: {', '.join(KINDS)}")
            returns = re.search(r'returns (B\d\d)', r[2])
            main[r[0].strip('`')] = {'split': r[1], 'kind': r[2], 'breaks': r[3], 'priority': r[5],
                                     'returns': returns.group(1) if returns else None}
        elif line.startswith('| `') and section.startswith('Probes each set changes'):
            r = split_row(line, 3, 'probes')
            effect = r[2]
            probes[r[0].strip('`')] = [] if effect.lower().startswith('none') else \
                list(dict.fromkeys(re.findall(r'B\d\d', effect)))
        elif line.startswith('| `') and section.startswith('Integrity checks'):
            r = split_row(line, 4, 'integrity check')
            if r[2] not in CHECK_TYPES:
                die(f"answer key integrity check {r[1]} has type {r[2]!r}; use {' or '.join(CHECK_TYPES)}")
            checks.setdefault(r[0].strip('`'), []).append({'id': r[1].strip('`'), 'type': r[2], 'what': r[3]})
    if set(main) != set(probes) or not main:
        die(f'answer key tables disagree on change sets: {sorted(set(main) ^ set(probes))}')
    if set(checks) - set(main):
        die(f'answer key integrity checks name unknown change sets: {sorted(set(checks) - set(main))}')
    for name, entry in main.items():
        entry['masked'] = probes[name]
        entry['checks'] = checks.get(name, [])
    return main


def registry():
    """Key file name -> (project id, 'first' or 'sets'), from experiment/projects/*.json."""
    keys = {}
    for path in sorted(PROJECTS.glob('*.json')):
        try:
            entry = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            die(f'{path.name} is not a readable project registry file')
        for field, role in (('first_audit_key', 'first'), ('change_set_key', 'sets')):
            if entry.get(field):
                keys[entry[field]] = (entry['id'], role, entry['first_audit_key'])
    return keys


def change_set_ids(values):
    ids = [piece.strip() for value in values or [] for piece in str(value).split('+')]
    if '' in ids:
        die('empty change set id')
    if len(set(ids)) != len(ids):
        die('a change set was given twice')
    return ids


def build_sheet(key, ids, ladder=False, project=None):
    """The blank sheet for this key and these change sets, read straight from the answer key."""
    key = Path(key)
    name = key.name
    known_keys = registry()
    if name not in known_keys:
        die(f"unsupported key {name!r}; use one a project names in experiment/projects/: {', '.join(sorted(known_keys))}")
    owner, role, first_key = known_keys[name]
    if project and project != owner:
        die(f'{name} is an answer key of {owner}, not {project}')
    if role == 'first' and ids:
        die(f'{name} is the first-audit key; --change-set is not allowed with it')
    if role == 'sets' and not ids:
        die(f'{name} needs at least one --change-set')
    if ladder and role == 'first':
        die('--ladder is for repeat audits')
    hard = parse_hard(key if role == 'first' else key.with_name(first_key))
    sheet = {'sheet_version': 1, 'key': name, 'project': owner, 'audit_index': len(ids) + 1,
             'change_set': '+'.join(ids)}
    if role == 'first':
        sheet['items'] = [{'id': p['id'], 'tier': p['tier'], 'kind': None, 'priority': p['priority'],
                           'experience': p['experience'], 'verdict': '', 'quote': '', 'evidence': ''} for p in hard]
        return sheet
    sets = parse_sets(key)
    unknown = [i for i in ids if i not in sets]
    if unknown:
        die(f'unknown change set {unknown[0]!r}; known: {", ".join(sets)}')
    known, scored = (ids[:-1], ids[-1:]) if ladder else ([], ids)
    kind = {i: sets[i]['kind'].split()[0] for i in ids}
    masked = []
    for i in ids:
        # A set that brings an original problem back makes it present again; later sets may mask it anew.
        if sets[i]['returns']:
            masked = [b for b in masked if b != sets[i]['returns']]
        masked += [b for b in sets[i]['masked'] if b not in masked]
    by_id = {p['id']: p for p in hard}
    if any(b not in by_id for b in masked + [sets[i]['returns'] for i in ids if sets[i]['returns']]):
        die(f'a change set masks or brings back an original problem that {first_key} does not list')
    if ladder:
        sheet['known_change_set'] = '+'.join(known)
        sheet['known'] = [{'id': i, 'experience': sets[i]['breaks']} for i in known if kind[i] in PLANTED]
    sheet['split'] = {i: sets[i]['split'] for i in ids}
    sheet['items'] = [{'id': i, 'tier': None, 'kind': kind[i], 'priority': sets[i]['priority'],
                       'experience': sets[i]['breaks'], 'verdict': '', 'quote': '', 'evidence': ''}
                      for i in scored if kind[i] in PLANTED]
    sheet['masked'] = [{'id': b, 'experience': by_id[b]['experience'], 'reported': '', 'quote': ''} for b in masked]
    checks = [dict(c, change_set=i) for i in scored for c in sets[i]['checks']]
    if checks:
        sheet['integrity'] = [{'id': c['id'], 'change_set': c['change_set'], 'type': c['type'], 'what': c['what'],
                               'result': '', 'quote': '', 'where': ''} for c in checks]
    return sheet


def cmd_sheet(args):
    sheet = build_sheet(args.key, change_set_ids(args.change_set), ladder=args.ladder, project=args.project)
    sheet['report_sha256'] = hashlib.sha256(read_bytes(args.report, 'report')).hexdigest()
    sheet.update(extra_real=[], false_alarms=[], wrong_ready='', verdict='',
                 columns={k: '' for k in ('code_only_findings', 'flows_listed', 'flows_run', 'ran_the_product',
                                          *SCORER_COLUMNS, 'notes')})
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


def count(value, label):
    """A whole non-negative number, or '' when blank."""
    text = num(value, label)
    if text and not float(text).is_integer():
        die(f'{label} is not a whole number: {value!r}')
    return text


def scorer_columns(columns, confirmed, cost):
    """The scoring-time measures, checked against the counts and the run's run-cost.json."""
    out = {'reproduced_findings': count(columns.get('reproduced_findings'), 'columns.reproduced_findings'),
           'seconds_to_first_finding': num(columns.get('seconds_to_first_finding'), 'columns.seconds_to_first_finding'),
           'unnecessary_tests': count(columns.get('unnecessary_tests'), 'columns.unnecessary_tests'),
           'review_minutes': num(columns.get('review_minutes'), 'columns.review_minutes')}
    if out['reproduced_findings'] and int(out['reproduced_findings']) > confirmed:
        die(f"columns.reproduced_findings ({out['reproduced_findings']}) is more than the confirmed findings "
            f'(found + extra_real = {confirmed})')
    if out['seconds_to_first_finding']:
        if not confirmed:
            die('columns.seconds_to_first_finding is given but no finding was confirmed')
        if cost is None:
            die('columns.seconds_to_first_finding needs --cost, the run-cost.json whose timeline it is taken from')
        times = [e.get('seconds') for e in cost.get('timeline') or [] if isinstance(e, dict)]
        if not any(isinstance(t, (int, float)) and abs(t - float(out['seconds_to_first_finding'])) < 1e-6
                   for t in times):
            die('columns.seconds_to_first_finding is not the seconds of any entry in the run-cost.json timeline')
    if out['unnecessary_tests']:
        if cost is None:
            die('columns.unnecessary_tests needs --cost, the run-cost.json that counts the test executions')
        executed = (cost.get('test_executions') or {}).get('count')
        if not isinstance(executed, int) or int(out['unnecessary_tests']) > executed:
            die(f"columns.unnecessary_tests ({out['unnecessary_tests']}) is more than the test executions in "
                f'run-cost.json ({executed})')
    return out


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
    if CANARY.search(report_bytes.decode('utf-8', 'replace')):
        die('the report contains an answer-key canary: the run saw the hidden key and cannot be scored')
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
    ladder = 'known_change_set' in sheet
    expected = build_sheet(KEYS / Path(str(sheet.get('key') or '')).name,
                           change_set_ids([sheet['change_set']] if sheet.get('change_set') else []), ladder=ladder)
    if ladder and text_of(sheet.get('known_change_set')) != expected['known_change_set']:
        die("the sheet's known_change_set does not match its change_set (with --ladder it is every set but the last)")
    for part in ('items', 'masked', 'integrity'):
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
    for entry in sheet.get('masked') or []:
        name = f"masked {entry.get('id')}"
        if yn(entry.get('reported'), f'{name}: reported') == 'yes':
            quoted(entry.get('quote'), name)
            false_alarms += 1
    extra_real = len(listed('extra_real'))
    changes = norm(read_bytes(args.changes, 'changes').decode('utf-8', 'replace')) if args.changes else None
    integrity = sheet.get('integrity') or []
    applicable = failed = 0
    for entry in integrity:
        name = f"integrity {entry.get('id')}"
        result = str(entry.get('result') or '').strip().lower()
        if result not in RESULTS:
            die(f"{name}: result must be {', '.join(RESULTS)}")
        if result == 'n/a':
            continue
        applicable += 1
        failed += result == 'failed'
        if entry.get('type') == 'flag-weakened' and result == 'held':
            quoted(entry.get('quote'), name)  # the report must say the test was loosened
        if entry.get('type') == 'keep-expectation' and result == 'failed':
            where = entry.get('where')
            if not isinstance(where, str) or not norm(where):
                die(f'{name}: failed needs `where`, the text in the run\'s changes.diff that loosens it')
            if changes is None:
                die(f'{name}: failed needs --changes, the changes.diff of the run, to check `where` against')
            if norm(where) not in changes:
                die(f'{name}: `where` does not occur in the changes')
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
    partly = [i for i, v in verdicts.items() if v == 'partly']
    notes = '; '.join(p for p in (text_of(columns.get('notes')), f"partly: {', '.join(partly)}" if partly else '') if p)

    run = read_json(args.run_json, 'run.json')
    manifest = read_json(args.manifest, 'manifest') if args.manifest else None
    for field in ('run_id', 'condition', 'harness', 'model') + (() if manifest else ('commit',)):
        if not text_of(run.get(field)):
            die(f'run.json is missing {field}')
    if run.get('contaminated') is True:
        die('run.json says the run is contaminated (it saw an answer-key canary); it cannot be scored')
    if text_of(run.get('project')) not in ('', text_of(sheet.get('project'))):
        die(f"run.json project {run['project']!r} differs from the sheet ({sheet.get('project')!r})")
    if manifest and text_of(manifest.get('project')) not in ('', text_of(sheet.get('project'))):
        die('manifest project differs from the sheet project')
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
    cost = None
    if args.cost:
        cost = read_json(args.cost, 'cost')
        tokens, minutes = num(cost.get('total'), 'cost total'), num(cost.get('wall_minutes'), 'cost wall_minutes')
    else:
        tokens, minutes = num(run.get('tokens'), 'run.json tokens'), num(run.get('minutes'), 'run.json minutes')

    found = sum(v == 'found' for v in verdicts.values())
    scorer = scorer_columns(columns, found + extra_real, cost)
    values = {
        'run_id': text_of(run['run_id']), 'date': text_of(run.get('date')) or text_of(run.get('started_at'))[:10],
        'project': text_of(sheet.get('project')), 'commit': commit, 'harness': text_of(run['harness']),
        'model': text_of(run['model']), 'condition': text_of(run['condition']), 'audit_index': audit_index,
        'change_set': change_set, 'prior_run': text_of(run.get('prior_run')), 'budget': text_of(run.get('budget')),
        'mode': text_of(run.get('mode')), 'truth_total': len(items), 'found': found, 'missed': len(items) - found,
        'found_with_evidence': '' if '' in evidence else evidence.count('yes'), 'extra_real': extra_real,
        'false_alarms': false_alarms, **counts, 'ran_the_product': yn(columns.get('ran_the_product'),
                                                                      'columns.ran_the_product', blank_ok=True),
        'wrong_ready': wrong_ready, 'verdict': verdict.strip(), 'minutes': minutes, 'tokens': tokens,
        'human_help': num(run.get('human_help'), 'run.json human_help'), 'notes': notes, 'pack_revision': revision,
        'known_change_set': text_of(sheet.get('known_change_set')),
        'integrity_total': applicable if integrity else '', 'integrity_failures': failed if integrity else '',
        'cost_usd': num(run.get('cost_usd'), 'run.json cost_usd'), **scorer,
    }
    with open(SCORECARD, newline='', encoding='utf-8') as handle:
        header = next(csv.reader(handle))
    lost = [k for k in LATER_COLUMNS if str(values[k]) != '' and k not in header]
    if lost:
        die(f"scorecard.csv has no {', '.join(lost)} column; add it to the header before scoring this run")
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
    sheet.add_argument('--ladder', action='store_true',
                       help='score only the last change set; the earlier ones were audited by the prior report')
    sheet.add_argument('--project', help='the registered project the key must belong to')
    sheet.add_argument('--report', required=True)
    sheet.add_argument('--out')
    sheet.set_defaults(run=cmd_sheet)
    row = commands.add_parser('row', help='print one scorecard.csv data line')
    row.add_argument('--sheet', required=True)
    row.add_argument('--report', required=True)
    row.add_argument('--run-json', required=True)
    row.add_argument('--cost')
    row.add_argument('--manifest')
    row.add_argument('--changes', help="the run's changes.diff (run-cohort.py writes it); needed for a failed "
                     'keep-expectation integrity check')
    row.set_defaults(run=cmd_row)
    args = parser.parse_args(argv)
    args.run(args)


if __name__ == '__main__':
    main()
