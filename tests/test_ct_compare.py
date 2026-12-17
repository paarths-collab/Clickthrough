"""Assertion-level before/after comparison (scripts/ct_compare.py): the dashboard's "Latest two runs compared"
across a sequence of runs, and `ct.py status --compare` on a real run. Audit items 52 and 65."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tests'))
import test_ct_dashboard  # noqa: E402  (its receipt fixtures; no test class is imported into this module)
import test_ct_lifecycle  # noqa: E402  (its minimal READY project, installed and run for real)
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import redact  # noqa: E402  (the helper the dashboard and ct.py use; its patterns may widen)
import ct_compare  # noqa: E402

SECRET = 'Bearer abcdefghijklmnopqrstuvwxyz0123'


def history(page):
    return page[page.index('id="history"'):]


def compared(page):
    """The "Latest two runs compared" part of the history section."""
    part = history(page)
    return part[part.index('Latest two runs compared'):part.index('Run history per flow')]


class DashboardSequenceTest(unittest.TestCase):
    """Runs on changed revisions, a partial run and a reintroduced bug, compared two at a time."""
    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.TemporaryDirectory()
        cls.ready = Path(cls.base.name) / 'ready'
        cls.ready.mkdir()
        test_ct_lifecycle.LifecycleTest('call').ready_project(cls.ready)

    @classmethod
    def tearDownClass(cls):
        cls.base.cleanup()

    project = test_ct_dashboard.ViewsTest.project
    registry = test_ct_dashboard.ViewsTest.registry
    add_flows = test_ct_dashboard.ViewsTest.add_flows
    receipt = test_ct_dashboard.ViewsTest.receipt
    generate = test_ct_dashboard.ViewsTest.generate

    def total(self, flow, run, shown, status='pass', product='a' * 64, at='', test='t' * 64, more=()):
        passed = status == 'pass'
        self.receipt(self.root, flow, run, status=status, product=product, at=at, test=test,
                     assertions=[{'expected': 'list loads', 'observed': 'loaded', 'passed': True},
                                 {'expected': 'total shows 3 items', 'observed': shown, 'passed': passed}, *more])

    def test_changed_revisions_partial_run_and_reintroduced_bug(self):
        self.root = self.project()
        self.add_flows(self.root, [{'id': 'F2'}, {'id': 'F3'}, {'id': 'F4'}])
        extra = {'expected': 'empty list says so', 'observed': 'No items yet', 'passed': True}
        # run-1, revision A: everything passes.
        for n, flow in enumerate(('F2', 'F3', 'F4')):
            self.total(flow, 'run-1', '3 items', at=f'2098-01-01T00:00:0{n}+00:00')
        # run-2, revision B: a bug in F2's total; F4's test gained an assertion; F3 observed the same.
        self.total('F2', 'run-2', '2 items', status='fail', product='b' * 64, at='2098-02-01T00:00:00+00:00')
        self.total('F3', 'run-2', '3 items', product='b' * 64, at='2098-02-01T00:00:01+00:00')
        self.total('F4', 'run-2', '3 items', product='b' * 64, at='2098-02-01T00:00:02+00:00', test='u' * 64, more=[extra])
        part = compared(self.generate(self.root))
        self.assertIn('Previous run <code class="wrap">run-1</code>', part)
        self.assertIn('3 flows have a valid receipt in both: 1 changed status, 2 did not', part)
        self.assertIn('Of the 3 flows with a valid receipt in both runs, 2 recorded different assertions or steps, '
                      '1 recorded the same, and 0 could not be compared', part)
        rows = dict(re.findall(r'<tr><td>(F\d)</td><td class="wrap"><ul>(.*?)</ul></td></tr>', part))
        self.assertEqual(set(rows), {'F2', 'F4'})
        self.assertEqual(rows['F2'], '<li>“total shows 3 items”: “3 items” (passed) → “2 items” (failed)</li>')
        self.assertEqual(rows['F4'], '<li>added: “empty list says so”: “No items yet” (passed)</li>')

        # run-3, revision C: a partial run of F2 alone, which fixes it.
        self.total('F2', 'run-3', '3 items', product='c' * 64, at='2098-03-01T00:00:00+00:00')
        part = compared(self.generate(self.root))
        self.assertIn('Previous run <code class="wrap">run-2</code>', part)
        self.assertIn('latest run <code class="wrap">run-3</code>', part)
        self.assertIn('1 flows have a valid receipt in both: 1 changed status, 0 did not', part)
        self.assertIn('2 flows have a valid receipt in only one of the two runs', part)   # F3 and F4: wording unchanged
        rows = dict(re.findall(r'<tr><td>(F\d)</td><td class="wrap"><ul>(.*?)</ul></td></tr>', part))
        self.assertEqual(rows, {'F2': '<li>“total shows 3 items”: “2 items” (failed) → “3 items” (passed)</li>'})

        # run-4, revision D: the bug comes back in F2; F4 runs again, as in run-2, but was not in run-3.
        self.total('F2', 'run-4', '2 items', status='fail', product='d' * 64, at='2098-04-01T00:00:00+00:00')
        self.total('F4', 'run-4', '3 items', product='d' * 64, at='2098-04-01T00:00:01+00:00', test='u' * 64, more=[extra])
        page = self.generate(self.root)
        part = compared(page)
        self.assertIn('1 flows have a valid receipt in both: 1 changed status, 0 did not', part)
        self.assertIn('1 flows have a valid receipt in only one of the two runs', part)    # F4: not in run-3
        rows = dict(re.findall(r'<tr><td>(F\d)</td><td class="wrap"><ul>(.*?)</ul></td></tr>', part))
        self.assertEqual(rows, {'F2': '<li>“total shows 3 items”: “3 items” (passed) → “2 items” (failed)</li>'})
        # The whole sequence stays in F2's history: P F P F, each transition on a changed product.
        row = re.search(r'<tr><td>F2: .*?</tr>', history(page)[history(page).index('Run history per flow'):]).group(0)
        self.assertEqual(re.findall(r'<span class="cell c-(pass|fail)" title="(run-\d)', row)[:4],
                         [('pass', 'run-1'), ('fail', 'run-2'), ('pass', 'run-3'), ('fail', 'run-4')])

        # run-5, revision E: F2 still fails the same way; F4's test lost the assertion it gained in run-2.
        self.total('F2', 'run-5', '2 items', status='fail', product='e' * 64, at='2098-05-01T00:00:00+00:00')
        self.total('F4', 'run-5', '3 items', product='e' * 64, at='2098-05-01T00:00:01+00:00', test='v' * 64)
        part = compared(self.generate(self.root))
        self.assertIn('2 flows have a valid receipt in both: 0 changed status, 2 did not', part)
        self.assertIn('Of the 2 flows with a valid receipt in both runs, 1 recorded different assertions or steps, '
                      '1 recorded the same, and 0 could not be compared', part)
        rows = dict(re.findall(r'<tr><td>(F\d)</td><td class="wrap"><ul>(.*?)</ul></td></tr>', part))
        self.assertEqual(rows, {'F4': '<li>removed: “empty list says so”, was “No items yet” (passed)</li>'})
        self.assertNotIn('Not compared', part)

    def test_steps_are_compared_text_is_redacted_and_a_deleted_receipt_drops_out_of_the_pairs(self):
        self.root = self.project()
        self.add_flows(self.root, [{'id': 'F2'}, {'id': 'F3'}])
        png = {}
        for run, saw, at in (('run-a', 'Welcome back', '2098-01-01T00:00:00+00:00'),
                             ('run-b', 'Server error <script>alert(1)</script> ' + SECRET, '2098-02-01T00:00:00+00:00')):
            failed = run == 'run-b'
            png = {f'.clickthrough/runs/{run}/evidence/att1F2/step.png': test_ct_dashboard.PNG}
            self.receipt(self.root, 'F2', run, source='agent_reported', at=at, status='fail' if failed else 'pass', files=png,
                         extra={'steps': [{'do': 'open the page', 'saw': 'the page'}, {'do': 'sign in', 'saw': saw}]},
                         assertions=[{'expected': 'signed in', 'observed': saw, 'passed': not failed}])
            r = self.receipt(self.root, 'F3', run, at=at.replace(':00+', ':01+'))
        (self.root / r).unlink()   # F3's latest receipt is gone: ct-history no longer counts it, so F3 is in one run only
        part = compared(self.generate(self.root))
        self.assertNotIn(SECRET, part)
        self.assertNotIn('<script>alert(1)', part)
        self.assertNotIn(SECRET.split()[1], part)
        self.assertIn('&lt;redacted&gt;', part)
        row = re.search(r'<tr><td>F2</td><td class="wrap"><ul>(.*?)</ul></td></tr>', part).group(1)
        self.assertIn('<li>“signed in”: “Welcome back” (passed) → “Server error &lt;script&gt;', row)
        self.assertIn('<li>step 2: do “sign in”, saw “Welcome back” → do “sign in”, saw “Server error', row)
        self.assertNotIn('step 1', row)
        self.assertIn('1 flows have a valid receipt in only one of the two runs', part)
        self.assertNotIn('Not compared', part)

    def test_a_receipt_known_from_the_ledger_only_is_named_not_compared(self):
        self.root = self.project()
        self.add_flows(self.root, [{'id': 'F2'}, {'id': 'F3'}])
        gone = None
        for run, at, shown in (('run-a', '2098-01-01T00:00:0', 'Welcome back'), ('run-b', '2098-02-01T00:00:0', 'Hello again')):
            self.receipt(self.root, 'F2', run, at=at + '0+00:00',
                         assertions=[{'expected': 'greets the user', 'observed': shown, 'passed': True}])
            gone = self.receipt(self.root, 'F3', run, at=at + '1+00:00')
        out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-history.py'), '--project', str(self.root), 'snapshot'],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        (self.root / gone).unlink()   # pruned after the snapshot: ct-history still counts it, from the ledger
        part = compared(self.generate(self.root))
        self.assertIn('2 flows have a valid receipt in both', part)
        self.assertIn('Of the 2 flows with a valid receipt in both runs, 1 recorded different assertions or steps, '
                      '0 recorded the same, and 1 could not be compared', part)
        rows = dict(re.findall(r'<tr><td>(F\d)</td><td class="wrap"><ul>(.*?)</ul></td></tr>', part))
        self.assertEqual(rows, {'F2': '<li>“greets the user”: “Welcome back” (passed) → “Hello again” (passed)</li>'})
        self.assertIn('<p>Not compared: F3 (the latest receipt is gone (known from the ledger only)).</p>', part)


class RecordTest(unittest.TestCase):
    """ct_compare.recorded and diff on receipts written by hand: which list is read, which receipt is refused, and how
    assertions are matched."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name, receipt, files=()):
        """A receipt in its own folder; files: {name in that folder: JSON, or text when a str}, each listed among
        the artifacts."""
        folder = Path('.clickthrough/runs/run-1/evidence') / name
        (self.root / folder).mkdir(parents=True)
        receipt = dict(receipt, artifacts=[])
        for fname, data in dict(files).items():
            (self.root / folder / fname).write_text(data if isinstance(data, str) else json.dumps(data))
            receipt['artifacts'].append({'path': str(folder / fname), 'sha256': '0' * 64})
        (self.root / folder / 'result.json').write_text(json.dumps(receipt))
        return str(folder / 'result.json')

    def record(self, name, receipt, files=()):
        found, why = ct_compare.recorded(self.root, self.write(name, receipt, files))
        self.assertIsNone(why)
        return found

    @staticmethod
    def said(expected, observed, passed=True):
        return {'expected': expected, 'observed': observed, 'passed': passed}

    def test_an_agent_reported_receipt_is_read_from_the_observations_it_lists(self):
        kept = {'tool': 'browser', 'steps': [{'do': 'open the page', 'saw': 'the cart'}],
                'assertions': [self.said('cart shows 3 items', '3 items')]}
        receipt = {'evidence_source': 'agent_reported', 'steps': [{'do': 'something else', 'saw': 'not this'}],
                   'assertions': [self.said('a summary', 'not this either')]}
        found = self.record('att1', receipt, {'observations.json': kept})
        self.assertEqual((found['assertions'], found['steps']), (kept['assertions'], kept['steps']))
        # Not listed among the artifacts: the receipt's own lists.
        found = self.record('att2', receipt)
        self.assertEqual((found['assertions'], found['steps']), (receipt['assertions'], receipt['steps']))
        # Listed but gone: refused, with the reason.
        path = self.write('att3', receipt, {'observations.json': kept})
        (self.root / Path(path).parent / 'observations.json').unlink()
        self.assertEqual(ct_compare.recorded(self.root, path),
                         (None, 'the observations.json its receipt lists is gone or unreadable'))

    def test_an_executed_receipt_that_disagrees_with_its_assertions_json_is_refused(self):
        wrote = [self.said('saved value is correct', 'correct')]
        # Next to the receipt, what ct.py run keeps: the test's assertions.json and output.txt with the exit code.
        kept = {'assertions.json': wrote, 'output.txt': 'Clickthrough: the command exited with code 0\n'}
        receipt = {'evidence_source': 'executed', 'exit_code': 0, 'status': 'pass', 'assertions': wrote}
        self.assertEqual(self.record('att1', receipt, kept)['assertions'], wrote)
        edited = dict(receipt, assertions=[self.said('saved value is correct', 'edited afterwards')])
        found, why = ct_compare.recorded(self.root, self.write('att2', edited, kept))
        self.assertIsNone(found)
        self.assertIn('its result.json does not match what its run recorded', why)
        self.assertIn('assertion 1 in result.json is not the one the test wrote', why)

    def test_removed_assertions_and_assertions_sharing_a_text_matched_by_occurrence(self):
        before = {'assertions': [self.said('row shows', 'apples'), self.said('row shows', 'pears'),
                                 self.said('total shows', '2'), self.said('footer shows', 'help')], 'steps': None}
        after = {'assertions': [self.said('row shows', 'pears'), self.said('total shows', '1', False)], 'steps': None}
        self.assertEqual(ct_compare.diff(before, after), {
            'changed': [{'expected': 'row shows', 'before': {'observed': 'apples', 'passed': True},
                         'after': {'observed': 'pears', 'passed': True}},
                        {'expected': 'total shows', 'before': {'observed': '2', 'passed': True},
                         'after': {'observed': '1', 'passed': False}}],
            'added': [],
            'removed': [{'expected': 'row shows', 'observed': 'pears', 'passed': True},
                        {'expected': 'footer shows', 'observed': 'help', 'passed': True}],
            'steps': []})
        # Two identical assertions where there was one: the second is added, not hidden behind the first.
        once = {'assertions': [self.said('row shows', 'pears')], 'steps': None}
        twice = {'assertions': [self.said('row shows', 'pears')] * 2, 'steps': None}
        self.assertEqual(ct_compare.diff(once, twice)['added'], [{'expected': 'row shows', 'observed': 'pears', 'passed': True}])
        self.assertEqual(ct_compare.diff(twice, once)['removed'], [{'expected': 'row shows', 'observed': 'pears', 'passed': True}])
        self.assertTrue(ct_compare.unchanged(ct_compare.diff(twice, twice)))


class StatusCompareTest(unittest.TestCase):
    """`ct.py status --compare` on a project installed and run for real."""
    call = test_ct_lifecycle.LifecycleTest.call
    install = test_ct_lifecycle.LifecycleTest.install
    git = test_ct_lifecycle.LifecycleTest.git
    ready_project = test_ct_lifecycle.LifecycleTest.ready_project

    def rerun(self, root, ct, runner, value):
        (root / 'value.txt').write_text(value)
        out = self.call(root, 'bash', str(ct / 'bin/new-run.sh'), '--project', str(root), '--mode', 'continue')
        self.assertEqual(out.returncode, 0, out.stderr)
        run_id = Path(out.stdout.strip()).name
        self.call(root, sys.executable, runner, 'run', '--flow', 'F1', '--run-id', run_id, '--target', 'local',
                  '--environment', 'local fixture v2', '--update', '--', sys.executable, 'clickthrough-tests/F1.py')
        return run_id

    def status(self, root, runner, *extra):
        out = self.call(root, sys.executable, runner, 'status', *extra)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_compare_reports_what_the_run_observed_differently(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct, runner, run_id = self.ready_project(root)
            first = f'.clickthrough/runs/{run_id}/summary.json'
            saved = self.status(root, runner, '--save', first)
            receipt = saved['flows'][0]['receipt']
            self.assertRegex(receipt, rf'^\.clickthrough/runs/{run_id}/evidence/\w+/result\.json$')
            # The same receipt: nothing was observed again.
            again = self.status(root, runner, '--compare', first)
            self.assertEqual((again['assertion_changes'], again['assertions_not_compared']), ([], {}))
            # A new run observes a broken value that holds a credential.
            self.rerun(root, ct, runner, 'broken ' + SECRET)
            now = self.status(root, runner, '--compare', first)
            self.assertEqual(now['changes'], [{'id': 'F1', 'before': 'pass', 'after': 'fail'}])
            self.assertNotIn(SECRET.split()[1], json.dumps(now))
            [change] = now['assertion_changes']
            self.assertEqual(change['id'], 'F1')
            self.assertEqual(change['before_receipt'], receipt)
            self.assertNotEqual(change['after_receipt'], receipt)
            self.assertEqual(change['changed'], [{'expected': 'saved value is correct',
                                                  'before': {'observed': 'correct', 'passed': True},
                                                  'after': {'observed': redact('broken ' + SECRET), 'passed': False}}])
            self.assertIn('<redacted>', change['changed'][0]['after']['observed'])
            self.assertEqual((change['added'], change['removed'], change['steps']), ([], [], []))
            # A summary saved before summaries named receipts cannot be compared, and says why.
            old = json.loads((root / first).read_text())
            del old['flows'][0]['receipt']
            (root / '.clickthrough/runs/old.json').write_text(json.dumps(old))
            legacy = self.status(root, runner, '--compare', '.clickthrough/runs/old.json')
            self.assertEqual(legacy['assertion_changes'], [])
            self.assertIn('names no receipt', legacy['assertions_not_compared']['F1'])
            # A previous receipt that has been pruned is named, not compared.
            shutil.rmtree(root / Path(receipt).parent)
            pruned = self.status(root, runner, '--compare', first)
            self.assertEqual(pruned['assertions_not_compared'], {'F1': 'the previous receipt: its receipt is gone or unreadable'})


if __name__ == '__main__':
    unittest.main()
