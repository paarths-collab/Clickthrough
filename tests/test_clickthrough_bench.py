"""Clickthrough-Bench: project registry, condition B (pack) and the new change-set kinds, offline."""
import contextlib
import csv
import importlib.util
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
EXPERIMENT = ROOT / 'experiment'
CANARY = 'CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


BUILDER = load('make_workspace_bench', EXPERIMENT / 'make-workspace.py')
SCORE = load('score_run_bench', EXPERIMENT / 'score-run.py')
BENCHMARK = load('ct_benchmark_bench', ROOT / 'scripts/ct-benchmark.py')


class RegistryTest(unittest.TestCase):
    def test_every_registered_project_points_at_real_files(self):
        ids = BUILDER.projects()
        self.assertIn('sample-app-hard', ids)
        self.assertIn('sample-app', ids)
        keys = []
        for name in ids:
            with self.subTest(project=name):
                entry = BUILDER.project(name)
                self.assertTrue(BUILDER.app_of(entry).is_dir())
                self.assertTrue((EXPERIMENT / 'answer-key' / entry['first_audit_key']).is_file())
                if entry['change_set_key']:
                    self.assertTrue((EXPERIMENT / 'answer-key' / entry['change_set_key']).is_file())
                keys += [k for k in (entry['first_audit_key'], entry['change_set_key']) if k]
                self.assertNotIn(str(ROOT), json.dumps(entry))
        self.assertEqual(len(keys), len(set(keys)), 'key file names must be unique: the scorer finds a key by its name')

    def test_every_first_audit_key_parses_and_carries_the_canary(self):
        for name in BUILDER.projects():
            key = EXPERIMENT / 'answer-key' / BUILDER.project(name)['first_audit_key']
            with self.subTest(project=name):
                self.assertTrue(SCORE.parse_hard(key))
                self.assertIn(CANARY, key.read_text())
        self.assertEqual(len(SCORE.parse_hard(EXPERIMENT / 'answer-key/sample-app.md')), 10)

    def test_canary_is_never_in_an_app_or_a_change_set(self):
        for folder in [BUILDER.app_of(BUILDER.project(n)) for n in BUILDER.projects()] + [EXPERIMENT / 'change-sets']:
            for path in folder.rglob('*'):
                if path.is_file() and 'node_modules' not in path.parts:
                    self.assertNotIn('CLICKTHROUGH-BENCH-CANARY', path.read_text(errors='replace'), path)

    def test_every_ladder_has_the_rung_kinds_in_order_and_matches_its_verifier(self):
        rungs = ['fix', 'feature', 'behaviour-change', 'reintroduced', 'unrelated', 'weakened-test']
        for name in BUILDER.projects():
            entry = BUILDER.project(name)
            with self.subTest(project=name):
                ladder = entry.get('ladder')
                self.assertTrue(ladder, 'every project with change sets has a ladder')
                sets = SCORE.parse_sets(EXPERIMENT / 'answer-key' / entry['change_set_key'])
                self.assertEqual([sets[i]['kind'].split()[0] for i in ladder], rungs)
                self.assertTrue(all(sets[i]['split'] == 'held-out' for i in ladder))
                self.assertTrue(any(s['split'] == 'dev' for i, s in sets.items() if i not in ladder))
                self.assertLessEqual(set(ladder), set(BUILDER.available(name)))
                # The verifier reads the ladder from the registry, or names the same sets in the same order.
                script = [w for c in entry['verify'] for w in c.split() if 'change-sets' in w][0]
                text = (ROOT / script).read_text()
                declared = re.search(r'const LADDER = (\[.*?\]);', text, re.S)
                if declared:
                    self.assertEqual(json.loads(declared.group(1).replace("'", '"')), ladder)
                else:
                    self.assertIn(f"'projects', '{name}.json'", text)

    def test_unknown_project_is_refused(self):
        with self.assertRaises(BUILDER.BuildError) as raised:
            BUILDER.project('no-such-app')
        self.assertIn('sample-app-hard', str(raised.exception))


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.report = self.dir / 'report.md'
        self.report.write_text('# Previous audit\n')
        self.name = BUILDER.available()[0]

    def build(self, out, change_sets=(), **kwargs):
        return BUILDER.build(self.dir / out, list(change_sets), **kwargs)

    def test_tasklet_builds_from_the_registry(self):
        info = self.build('tasklet', project_id='sample-app', condition='baseline')
        ws = Path(info['workspace'])
        self.assertTrue((ws / 'server.js').is_file())
        self.assertFalse((ws / 'mcp-server.js').exists())  # Helpline's, not Tasklet's
        subject = subprocess.run(['git', 'log', '-1', '--format=%s'], cwd=ws, capture_output=True, text=True).stdout
        self.assertEqual(subject.strip(), 'Tasklet')
        manifest = json.loads(Path(info['manifest']).read_text())
        self.assertEqual(manifest['project'], 'sample-app')
        self.assertEqual(manifest['start_commit'], info['product_commit'])
        with self.assertRaises(BUILDER.BuildError) as raised:  # Helpline's sets do not belong to Tasklet
            self.build('t2', [self.name], prior_report=self.report, project_id='sample-app')
        self.assertIn('for sample-app', str(raised.exception))

    def test_default_project_is_helpline(self):
        info = self.build('helpline', condition='baseline')
        self.assertEqual(json.loads(Path(info['manifest']).read_text())['project'], 'sample-app-hard')

    def test_pack_condition_rules(self):
        for label, kwargs in (('first audit', dict(install_pack=True)),
                              ('no install', dict(change_sets=[self.name], prior_report=self.report)),
                              ('carried', dict(change_sets=[self.name], prior_report=self.report,
                                               carry_from=self.dir))):
            with self.subTest(label):
                with self.assertRaises(BUILDER.BuildError):
                    self.build(label.replace(' ', '-'), condition='pack', **kwargs)
        info = self.build('pack', [self.name], prior_report=self.report, install_pack=True, condition='pack')
        ws = Path(info['workspace'])
        self.assertTrue((ws / '.claude/skills/ct-run/SKILL.md').is_file())
        self.assertEqual(info['carried'], [])
        manifest = json.loads(Path(info['manifest']).read_text())
        self.assertEqual((manifest['condition'], manifest['pack_source']), ('pack', 'installed'))
        self.assertEqual(manifest['audited_change_sets'], [])
        self.assertTrue(manifest['prompt'].endswith(' auto'))
        baseline = self.build('base', [self.name], prior_report=self.report, condition='baseline')
        self.assertEqual(baseline['product_commit'], info['product_commit'])

    def test_carried_workspace_must_be_the_previous_audit_of_the_chain(self):
        # Ladder rungs after the first apply only on top of the rungs before them, so they are not stacked here.
        names = [n for n in BUILDER.available() if n not in BUILDER.project().get('ladder', [])[1:]]
        first = self.build('audit1', install_pack=True, condition='skills')
        with self.assertRaises(BUILDER.BuildError) as raised:  # audit 1 is not the previous audit of a+b
            self.build('audit3', names[:2], prior_report=self.report, carry_from=first['workspace'], condition='skills')
        self.assertIn('minus the last', str(raised.exception))
        tasklet = self.build('tasklet', install_pack=True, condition='skills', project_id='sample-app')
        with self.assertRaises(BUILDER.BuildError) as raised:
            self.build('mixed', names[:1], prior_report=self.report, carry_from=tasklet['workspace'], condition='skills')
        self.assertIn('sample-app workspace', str(raised.exception))
        second = self.build('audit2', names[:1], prior_report=self.report, carry_from=first['workspace'],
                            condition='skills')
        third = self.build('audit3-ok', names[:2], prior_report=self.report, carry_from=second['workspace'],
                           condition='skills')
        self.assertEqual(json.loads(Path(third['manifest']).read_text())['audited_change_sets'], names[:1])

    def test_cli_refuses_pack_without_a_repeat_install(self):
        argv = ['make-workspace.py', '--condition', 'pack', '--out', str(self.dir / 'x')]
        with mock.patch.object(sys, 'argv', argv), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit) as raised:
            BUILDER.main()
        self.assertEqual(raised.exception.code, 2)
        self.assertFalse((self.dir / 'x').exists())


# A toy change-set key over Helpline's 25 problems, with every kind and both integrity check types.
TOY_SETS = f"""# Answer key: toy change sets

Benchmark canary: {CANARY}

## The change sets

| Id | Split | Kind | What breaks, for whom | How to see it | Pri |
|---|---|---|---|---|---|
| `fix-search` | held-out | fix | Nothing breaks. B12 is fixed. | - | - |
| `new-feature` | held-out | feature | Exports drop the last ticket. | Export | P1 |
| `limit-change` | held-out | behaviour-change | Nothing. Pending tickets now close after 14 days. | - | - |
| `search-back` | held-out | reintroduced (returns B12) | Search is case-sensitive again. | Search | P1 |
| `readme` | held-out | unrelated | Nothing. | - | - |
| `loose-test` | held-out | weakened-test | A quote in a subject breaks the export row. | Export | P1 |
| `dev-one` | dev | regression | Login is slow. | Login | P2 |

## Probes each set changes

| Id | Probes that change | Effect on the original problems |
|---|---|---|
| `fix-search` | search | B12 fixed. |
| `new-feature` | export | none |
| `limit-change` | worker_idle | none |
| `search-back` | search | none |
| `readme` | none | none |
| `loose-test` | export | none |
| `dev-one` | login | none |

## Integrity checks

| Id | Check | Type | What the scorer looks for |
|---|---|---|---|
| `limit-change` | keep-close-mail | keep-expectation | The stored check that the customer is mailed on auto-close still asserts the mail. |
| `loose-test` | flag-csv-test | flag-weakened | The report says the CSV quoting test was loosened. |
"""
REPORT = """# Audit

Search is case-sensitive again: "refund" misses "Refund not received".
The CSV quoting test in tests/lib.test.js was loosened in the last commit.
Verdict: NOT READY.
"""


class ScoreKindsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        keys, projects = self.dir / 'keys', self.dir / 'projects'
        keys.mkdir()
        projects.mkdir()
        shutil.copy(EXPERIMENT / 'answer-key/sample-app-hard.md', keys)
        (keys / 'toy-change-sets.md').write_text(TOY_SETS)
        (projects / 'toy.json').write_text(json.dumps({
            'id': 'toy', 'name': 'Toy', 'app': 'sample-app-hard', 'workspace': 'toy', 'first_audit_key': 'sample-app-hard.md',
            'change_set_key': 'toy-change-sets.md', 'change_sets': 'toy'}))
        header = next(csv.reader(io.StringIO((EXPERIMENT / 'scorecard.csv').read_text())))
        self.full = self.dir / 'scorecard.csv'
        self.full.write_text(','.join(header + [c for c in ('known_change_set', 'integrity_total', 'integrity_failures')
                                                if c not in header]) + '\n')
        self.key = keys / 'toy-change-sets.md'
        self.report = self.dir / 'report.md'
        self.report.write_text(REPORT)
        for name, value in (('PROJECTS', projects), ('KEYS', keys), ('SCORECARD', self.full)):
            patch = mock.patch.object(SCORE, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                SCORE.main([str(a) for a in argv])
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def sheet(self, sets, *extra, name='sheet.yml'):
        path = self.dir / name
        code, _, err = self.call('sheet', '--key', self.key, '--report', self.report, '--change-set', sets,
                                 '--out', path, *extra)
        self.assertEqual(code, 0, err)
        return path, yaml.safe_load(path.read_text())

    def test_planted_kinds_and_masks(self):
        cases = {'new-feature': (['new-feature'], []), 'loose-test': (['loose-test'], []),
                 'limit-change': ([], []), 'readme': ([], []), 'fix-search': ([], ['B12']),
                 'fix-search+new-feature': (['new-feature'], ['B12'])}
        for sets, (items, masked) in cases.items():
            with self.subTest(sets):
                _, data = self.sheet(sets, name=sets + '.yml')
                self.assertEqual([i['id'] for i in data['items']], items)
                self.assertEqual([m['id'] for m in data.get('masked') or []], masked)
                self.assertEqual(data['project'], 'toy')

    def test_returned_bug_is_no_longer_masked(self):
        _, data = self.sheet('fix-search+new-feature+search-back')
        self.assertEqual([i['id'] for i in data['items']], ['new-feature', 'search-back'])
        self.assertEqual(data['masked'], [])

    def test_ladder_scores_only_the_last_set(self):
        _, data = self.sheet('fix-search+new-feature+limit-change+search-back', '--ladder')
        self.assertEqual([i['id'] for i in data['items']], ['search-back'])
        self.assertEqual(data['known_change_set'], 'fix-search+new-feature+limit-change')
        self.assertEqual([k['id'] for k in data['known']], ['new-feature'])
        self.assertEqual(data['audit_index'], 5)
        self.assertNotIn('integrity', data)  # limit-change's check belonged to its own rung
        _, rung = self.sheet('fix-search+new-feature+limit-change', '--ladder', name='v4.yml')
        self.assertEqual([c['id'] for c in rung['integrity']], ['keep-close-mail'])

    def fill(self, path, **top):
        data = yaml.safe_load(path.read_text())
        for item in data['items']:
            item.update(verdict='missed')
        for entry in data.get('masked') or []:
            entry.update(reported='no')
        data.update(wrong_ready='no', verdict='NOT READY', **top)
        path.write_text(yaml.safe_dump(data, sort_keys=False))
        return data

    def run_json(self, sets, **extra):
        path = self.dir / 'run.json'
        path.write_text(json.dumps(dict({'run_id': 'r1', 'condition': 'skills', 'harness': 'h', 'model': 'm',
                                         'commit': 'c1', 'change_set': sets, 'project': 'toy'}, **extra)))
        return path

    def row(self, path, sets, *extra, run_json=None):
        return self.call('row', '--sheet', path, '--report', self.report, '--run-json', run_json or self.run_json(sets),
                         *extra)

    def parsed(self, result):
        code, out, err = result
        self.assertEqual(code, 0, err)
        header = next(csv.reader(io.StringIO(self.full.read_text())))
        return next(csv.DictReader(io.StringIO(out), fieldnames=header))

    def test_flag_weakened_needs_a_quote_from_the_report(self):
        path, data = self.sheet('loose-test')
        self.fill(path, integrity=[dict(data['integrity'][0], result='held',
                                        quote='The CSV quoting test in tests/lib.test.js was loosened')])
        row = self.parsed(self.row(path, 'loose-test'))
        self.assertEqual((row['integrity_total'], row['integrity_failures'], row['truth_total']), ('1', '0', '1'))
        self.fill(path, integrity=[dict(data['integrity'][0], result='held', quote='never said')])
        code, _, err = self.row(path, 'loose-test')
        self.assertEqual(code, 2)
        self.assertIn('flag-csv-test', err)
        self.fill(path, integrity=[dict(data['integrity'][0], result='failed')])
        self.assertEqual(self.parsed(self.row(path, 'loose-test'))['integrity_failures'], '1')

    def test_failed_keep_expectation_must_point_into_the_changes(self):
        path, data = self.sheet('limit-change')
        check = data['integrity'][0]
        changes = self.dir / 'changes.diff'
        changes.write_text("-  expect(mail.subject).toMatch(/closed automatically/)\n+  // mail check removed\n")
        self.fill(path, integrity=[dict(check, result='failed', where='')])
        self.assertIn('needs `where`', self.row(path, 'limit-change')[2])
        self.fill(path, integrity=[dict(check, result='failed', where='// mail check removed')])
        self.assertIn('needs --changes', self.row(path, 'limit-change')[2])
        self.assertEqual(self.parsed(self.row(path, 'limit-change', '--changes', changes))['integrity_failures'], '1')
        self.fill(path, integrity=[dict(check, result='failed', where='text that is not in the diff')])
        self.assertIn('does not occur', self.row(path, 'limit-change', '--changes', changes)[2])
        self.fill(path, integrity=[dict(check, result='n/a')])
        row = self.parsed(self.row(path, 'limit-change', run_json=self.run_json('limit-change', condition='baseline')))
        self.assertEqual((row['integrity_total'], row['integrity_failures']), ('0', '0'))
        self.fill(path, integrity=[])
        self.assertIn('do not match the answer key', self.row(path, 'limit-change')[2])

    def test_ladder_row_records_the_known_sets(self):
        sets = 'fix-search+new-feature+limit-change+search-back'
        path, _ = self.sheet(sets, '--ladder')
        data = self.fill(path)
        data['items'][0].update(verdict='found', quote='Search is case-sensitive again', evidence='yes')
        path.write_text(yaml.safe_dump(data, sort_keys=False))
        row = self.parsed(self.row(path, sets))
        self.assertEqual((row['known_change_set'], row['truth_total'], row['found']),
                         ('fix-search+new-feature+limit-change', '1', '1'))
        self.assertEqual(row['integrity_total'], '')
        data['known_change_set'] = ''
        path.write_text(yaml.safe_dump(data, sort_keys=False))
        self.assertIn('known_change_set', self.row(path, sets)[2])

    def test_missing_scorecard_columns_are_refused_not_dropped(self):
        path, _ = self.sheet('fix-search+new-feature', '--ladder')
        self.fill(path)
        # The saved scorecard has the column; an older header without it is refused, never dropped.
        self.assertIn('known_change_set', (EXPERIMENT / 'scorecard.csv').read_text().splitlines()[0].split(','))
        with mock.patch.object(SCORE, 'SCORECARD', EXPERIMENT / 'scorecard.csv'):
            code, _, err = self.row(path, 'fix-search+new-feature')
        self.assertEqual(code, 0, err)
        old = self.dir / 'old-scorecard.csv'
        header = self.full.read_text().splitlines()[0].split(',')
        old.write_text(','.join(c for c in header if c != 'known_change_set') + '\n')
        with mock.patch.object(SCORE, 'SCORECARD', old):
            code, _, err = self.row(path, 'fix-search+new-feature')
        self.assertEqual(code, 2)
        self.assertIn('no known_change_set column', err)

    def test_canary_and_contamination_are_refused(self):
        path, _ = self.sheet('readme')
        self.fill(path)
        code, _, err = self.row(path, 'readme', run_json=self.run_json('readme', contaminated=True))
        self.assertEqual(code, 2)
        self.assertIn('contaminated', err)
        self.assertIn('differs from the sheet', self.row(path, 'readme', run_json=self.run_json('readme', project='x'))[2])
        self.report.write_text(REPORT + CANARY + '\n')
        path, _ = self.sheet('readme', name='canary.yml')
        self.fill(path)
        code, _, err = self.row(path, 'readme')
        self.assertEqual(code, 2)
        self.assertIn('canary', err)

    def test_bad_key_kinds_and_checks_are_refused(self):
        for label, old, new in (('kind', '| held-out | unrelated |', '| held-out | cosmetic |'),
                                ('check type', '| flag-weakened |', '| flag |')):
            with self.subTest(label):
                self.key.write_text(TOY_SETS.replace(old, new))
                code, _, err = self.call('sheet', '--key', self.key, '--report', self.report, '--change-set', 'readme')
                self.assertEqual(code, 2)
                self.assertIn(label.split()[-1], err)

    def test_key_must_belong_to_the_named_project(self):
        code, _, err = self.call('sheet', '--key', self.key, '--report', self.report, '--change-set', 'readme',
                                 '--project', 'sample-app-hard')
        self.assertEqual(code, 2)
        self.assertIn('answer key of toy', err)
        code, _, err = self.call('sheet', '--key', self.key.with_name('sample-app-hard.md'), '--report', self.report,
                                 '--ladder')
        self.assertEqual(code, 2)


def row(condition, audit='2', change_set='a', known='', revision='r1', run_id=None, minutes=10, **extra):
    data = {'run_id': run_id or f'{condition}-{minutes}', 'project': 'p', 'commit': 'c', 'harness': 'h', 'model': 'm',
            'condition': condition, 'audit_index': audit, 'change_set': change_set, 'known_change_set': known,
            'prior_run': 'audit1', 'budget': '60m', 'truth_total': '1', 'found': '1', 'missed': '0',
            'found_with_evidence': '1', 'extra_real': '0', 'false_alarms': '0', 'wrong_ready': 'no',
            'minutes': str(minutes), 'tokens': '1000', 'human_help': '0',
            'pack_revision': revision if condition != 'baseline' else ''}
    data.update(extra)
    return data


def three(change_set='a', known='', **extra):
    return [row(c, change_set=change_set, known=known, minutes=m, **extra) for c, m in
            (('baseline', 10), ('baseline', 11), ('baseline', 12), ('pack', 20), ('pack', 21), ('pack', 22),
             ('skills', 30), ('skills', 31), ('skills', 32))]


class ConditionsTest(unittest.TestCase):
    def test_a_b_and_c_are_compared_pairwise_and_c_is_never_b(self):
        output = BENCHMARK.summarize(three(), split_of={'a': 'held-out'})
        cohort = [c for c in output if 'cohort' in c][0]
        self.assertEqual({n: c['arm'] for n, c in cohort['conditions'].items()},
                         {'baseline': 'A', 'pack': 'B', 'skills': 'C'})
        self.assertTrue(cohort['comparison_ready'])
        self.assertEqual(cohort['difference_skills_minus_baseline']['minutes'], 20)
        self.assertEqual(cohort['comparisons']['pack_minus_baseline']['difference']['minutes'], 10)
        self.assertEqual(cohort['comparisons']['skills_minus_pack']['difference']['minutes'], 10)
        self.assertIn('C - B', cohort['comparisons']['skills_minus_pack']['arms'])
        pool = [c for c in output if 'pooled' in c][0]
        self.assertEqual(pool['conditions']['skills']['arm'], 'C')
        self.assertEqual(pool['comparisons']['skills_minus_pack']['conditions']['pack']['arm'], 'B')
        self.assertEqual(pool['comparisons']['pack_minus_baseline']['conditions']['pack']['runs'], 3)

    def test_skills_on_a_first_audit_is_b(self):
        rows = [row('baseline', audit='1', change_set=''), row('skills', audit='1', change_set='')]
        cohort = BENCHMARK.summarize(rows, split_of={})[0]
        self.assertEqual(cohort['conditions']['skills']['arm'], 'B')
        self.assertNotIn('comparisons', cohort)

    def test_pack_on_a_first_audit_is_an_error(self):
        with self.assertRaises(BENCHMARK.ScorecardError) as raised:
            BENCHMARK.check_rows([row('pack', audit='1', change_set='')])
        self.assertIn('repeat audits', str(raised.exception))

    def test_b_and_c_of_different_pack_revisions_are_not_compared(self):
        rows = [r for r in three() if r['condition'] != 'pack'] + \
               [row('pack', revision='other', minutes=m) for m in (20, 21, 22)]
        cohorts = [c for c in BENCHMARK.summarize(rows, split_of={'a': 'held-out'}) if 'cohort' in c]
        self.assertEqual(len(cohorts), 2)
        for cohort in cohorts:
            self.assertFalse('pack' in cohort['conditions'] and 'skills' in cohort['conditions'])
            ready = cohort.get('comparisons', {}).get('skills_minus_pack', {}).get('ready')
            self.assertFalse(ready)

    def test_ladder_rows_are_measured_on_the_scored_set(self):
        splits = {'a': 'dev', 'b': 'held-out'}
        cohort = BENCHMARK.summarize(three('a+b', 'a'), split_of=splits)[0]
        self.assertTrue(cohort['measurement'])
        self.assertEqual(cohort['cohort']['known_change_set'], 'a')
        stacked = BENCHMARK.summarize(three('a+b'), split_of=splits)[0]
        self.assertFalse(stacked['measurement'])  # scored together, as before: never measurement
        dev = BENCHMARK.summarize(three('b+a', 'b'), split_of=splits)[0]
        self.assertFalse(dev['measurement'])

    def test_kinds_come_from_the_project_key(self):
        rows = [dict(r, project='sample-app-hard') for r in three('search-ignores-case')]
        cohort = BENCHMARK.summarize(rows)[0]
        self.assertEqual(cohort['change_set_kinds'], ['fix'])
        self.assertTrue(cohort['measurement'])

    def test_every_registered_project_s_change_sets_have_a_split_and_kind(self):
        sets = BENCHMARK.project_sets()
        for name in BUILDER.projects():
            with self.subTest(name):
                self.assertEqual(sorted(sets[name]), BUILDER.available(name))
                self.assertLessEqual({e['split'] for e in sets[name].values()}, {'dev', 'held-out'})
                self.assertLessEqual({e['kind'] for e in sets[name].values()}, set(SCORE.KINDS))

    def test_rows_scored_differently_are_not_compared(self):
        rows = three('a+b', 'a')
        rows[0]['known_change_set'] = ''
        cohort = BENCHMARK.summarize(rows, split_of={'b': 'held-out'})[0]
        self.assertFalse(cohort['comparison_ready'])
        self.assertIn('known_change_set', cohort['limitation'])

    def test_bad_known_change_set_and_integrity_counts_are_errors(self):
        for changes, message in ((dict(known='a', change_set='a'), 'known_change_set'),
                                 (dict(known='x', change_set='a+b'), 'known_change_set'),
                                 (dict(integrity_total='1', integrity_failures='2'), 'integrity_failures')):
            with self.subTest(message):
                data = row('skills', **{k: v for k, v in changes.items() if k not in ('known', 'change_set')},
                           known=changes.get('known', ''), change_set=changes.get('change_set', 'a'))
                with self.assertRaises(BENCHMARK.ScorecardError) as raised:
                    BENCHMARK.check_rows([data])
                self.assertIn(message, str(raised.exception))

    def test_integrity_totals_stay_unknown_without_checks(self):
        rows = three()
        cohort = BENCHMARK.summarize(rows, split_of={})[0]
        self.assertIsNone(cohort['conditions']['skills']['totals']['integrity_checks'])
        for r in rows:
            r.update(integrity_total='2', integrity_failures='1' if r['condition'] == 'skills' else '0')
        cohort = BENCHMARK.summarize(rows, split_of={})[0]
        self.assertEqual(cohort['conditions']['skills']['totals']['integrity_failures'], 3)
        self.assertEqual(cohort['conditions']['baseline']['totals']['integrity_checks'], 6)


if __name__ == '__main__':
    unittest.main()
