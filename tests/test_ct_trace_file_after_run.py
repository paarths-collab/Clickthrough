"""The trace file a flow's trace rules were checked against is bound to the run (sweep N01).

ct.py run records, after the trace-rule check, the sha256 of the trace file it read (or that there was none) as the
last line of the hashed output.txt and in trace_checks.trace_sha256. A trace file written, removed, swapped (another
file, a link, a folder) or changed after the run makes the receipt invalid: it can never be edited into a pass, and
the gate never says READY on it. Honest receipts stay valid."""
import atexit
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ct_run_receipt  # noqa: E402  (a project that reaches READY with a real run)
import test_ct_trace_rules  # noqa: E402  (a project whose flow has trace rules)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import evidence_errors, identity, recorded_assertions_problem, run_trace_rules  # noqa: E402

HISTORY = ROOT / 'scripts' / 'ct-history.py'
GOOD = (json.dumps({'type': 'tool_call', 'name': 'search'}) + '\n').encode()


def outside_file(content):
    """A file outside every project (a file added to one would change its product identity)."""
    folder = tempfile.mkdtemp(prefix='ct-outside-')
    atexit.register(shutil.rmtree, folder, True)
    path = Path(folder) / 'kept-trace.jsonl'
    path.write_bytes(content)
    return path


def history_flow(root):
    """ct-history.py's record of the first flow: (valid receipts, passes)."""
    out = subprocess.run([sys.executable, str(HISTORY), 'flows', '--json'], cwd=root, text=True, capture_output=True)
    flow = json.loads(out.stdout)['flows'][0]
    return flow['valid_receipts'], flow['passes']


def registry_edit(root, change):
    path = Path(root) / '.clickthrough/flows.yaml'
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def remove(path):
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def forge(root, result, mode='write', claim='disk', content=GOOD):
    """Edit the receipt at `result` after the run into a pass backed by a trace file that was not the one the runner
    checked: mode 'write' (a regular file with `content`, added in place of none, or swapped for the one there),
    'link' (a link to such a file outside the folder) or 'remove' (the trace deleted, nothing else changed).
    Every hash the receipt keeps for files it lists is made right. claim 'disk' sets trace_checks.trace_sha256 to
    the hash of what is now on disk; 'kept' leaves it as the runner wrote it."""
    root = Path(root)
    folder_rel = os.path.dirname(result)
    folder = root / folder_rel
    receipt = json.loads((root / result).read_text())
    checks = receipt['trace_checks']
    name = checks['file']
    trace = folder / name
    trace_rel = os.path.join(folder_rel, name)
    remove(trace)
    sha = None
    if mode != 'remove':
        trace.write_bytes(content)
        added, new_checks = run_trace_rules(root, {'rules': checks['rules'], 'file': name}, folder,
                                            checks['rules_sha256'])
        receipt['assertions'] = [a for a in receipt['assertions'] if a.get('source') != 'runner'] + added
        if 'trace_sha256' in checks:
            new_checks['trace_sha256'] = checks['trace_sha256']
        checks = receipt['trace_checks'] = new_checks
        sha = hashlib.sha256(content).hexdigest()
        if mode == 'link':
            trace.unlink()
            trace.symlink_to(outside_file(content))
            sha = None
    if claim == 'disk':
        checks['trace_sha256'] = sha
    receipt['artifacts'] = [a for a in receipt['artifacts'] if os.path.normpath(a['path']) != trace_rel]
    if sha is not None:
        receipt['artifacts'].append({'path': trace_rel, 'sha256': sha, 'bytes': len(content)})
    receipt['status'] = 'pass' if receipt['exit_code'] == 0 and all(
        a['passed'] for a in receipt['assertions']) else 'fail'
    (root / result).write_text(json.dumps(receipt))

    def change(data):
        flow = data['flows'][0]
        flow['status'] = receipt['status']
        evidence = flow['last_run'].get('evidence')
        if isinstance(evidence, list):
            evidence[:] = [p for p in evidence if os.path.normpath(p) != trace_rel] + ([trace_rel] if sha else [])
    registry_edit(root, change)
    return receipt


class TraceFileAfterRunTest(unittest.TestCase):
    """On a project whose flow checks trace rules: recorded_assertions_problem, the gate's evidence errors and
    ct-history all refuse a receipt whose trace file is not the one the runner checked."""
    Trace = test_ct_trace_rules.TraceRulesTest
    setUp, run_flow = Trace.setUp, Trace.run_flow

    def flow(self):
        return yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())['flows'][0]

    def errors(self):
        return evidence_errors(self.root, self.flow(), identity(self.root))

    def assert_refused(self, receipt, result):
        self.assertIsNotNone(recorded_assertions_problem(self.root, receipt, result))
        errors = self.errors()
        self.assertTrue(errors, 'the gate took the receipt as valid')
        self.assertEqual(history_flow(self.root)[1], 0)

    def test_the_runner_records_the_trace_it_checked(self):
        from ct_core import runner_trace_read
        for calls in ('search', 'search,delete_all', '-'):
            with self.subTest(calls=calls):
                self.setUp()
                out, receipt = self.run_flow(calls)
                folder = self.root / os.path.dirname(self.flow()['last_run']['result'])
                trace = folder / 'agent.jsonl'
                sha = hashlib.sha256(trace.read_bytes()).hexdigest() if trace.exists() else None
                self.assertEqual(receipt['trace_checks']['trace_sha256'], sha)
                self.assertEqual(runner_trace_read((folder / 'output.txt').read_text()),
                                 {'checked': calls != '-', 'file': 'agent.jsonl', 'sha256': sha})
                self.assertEqual(receipt['trace_checks']['checked'], calls != '-')
                self.assertEqual(self.errors(), [])
                self.assertEqual(history_flow(self.root), (1, 1 if calls == 'search' else 0))

    def test_a_trace_written_after_a_run_that_wrote_none_is_not_a_pass(self):
        # The reported forgery: the test wrote no trace (one runner failure, "no trace rule was checked"); a trace
        # is written afterwards, listed with its right hash, and the recomputed passing results put in.
        for claim in ('kept', 'disk'):
            with self.subTest(claim=claim):
                self.setUp()
                out, _ = self.run_flow('-')
                self.assertEqual(out.returncode, 1, out.stderr)
                result = self.flow()['last_run']['result']
                receipt = forge(self.root, result, 'write', claim)
                self.assertEqual(receipt['status'], 'pass')
                self.assert_refused(receipt, result)

    def test_a_trace_swapped_after_a_failed_run_is_not_a_pass(self):
        for claim in ('kept', 'disk'):
            with self.subTest(claim=claim):
                self.setUp()
                out, _ = self.run_flow('search,delete_all')
                self.assertEqual(out.returncode, 1, out.stderr)
                result = self.flow()['last_run']['result']
                receipt = forge(self.root, result, 'write', claim)
                self.assertEqual(receipt['status'], 'pass')
                self.assert_refused(receipt, result)

    def test_a_trace_replaced_by_a_link_is_not_a_pass(self):
        for calls in ('-', 'search,delete_all'):
            for claim in ('kept', 'disk'):
                with self.subTest(calls=calls, claim=claim):
                    self.setUp()
                    self.run_flow(calls)
                    result = self.flow()['last_run']['result']
                    receipt = forge(self.root, result, 'link', claim)
                    self.assertEqual(receipt['status'], 'pass')
                    self.assert_refused(receipt, result)

    def test_a_trace_that_was_a_folder_at_run_time_cannot_be_replaced_by_a_file(self):
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace(
            "if calls != ['-']:", "if calls == ['dir']:\n    (evidence / 'agent.jsonl').mkdir()\nelif calls != ['-']:"))
        out, _ = self.run_flow('dir')
        self.assertEqual(out.returncode, 1, out.stderr)
        result = self.flow()['last_run']['result']
        self.assertEqual(self.errors(), [])
        receipt = forge(self.root, result, 'write', 'disk')
        self.assertEqual(receipt['status'], 'pass')
        self.assert_refused(receipt, result)

    def test_a_trace_removed_after_a_pass_makes_the_receipt_invalid(self):
        for claim in ('kept', 'disk'):
            with self.subTest(claim=claim):
                self.setUp()
                out, _ = self.run_flow('search')
                self.assertEqual(out.returncode, 0, out.stderr)
                result = self.flow()['last_run']['result']
                receipt = forge(self.root, result, 'remove', claim)
                self.assertEqual(receipt['status'], 'pass')
                self.assertIsNotNone(recorded_assertions_problem(self.root, receipt, result))
                self.assertTrue(self.errors())
                self.assertEqual(history_flow(self.root), (0, 0))

    def test_a_trace_changed_after_a_pass_makes_the_receipt_invalid(self):
        out, _ = self.run_flow('search')
        self.assertEqual(out.returncode, 0, out.stderr)
        result = self.flow()['last_run']['result']
        content = GOOD + (json.dumps({'type': 'tool_call', 'name': 'search'}) + '\n').encode()
        receipt = forge(self.root, result, 'write', 'disk', content)
        self.assertEqual(receipt['status'], 'pass')
        self.assertIsNotNone(recorded_assertions_problem(self.root, receipt, result))
        self.assertTrue(self.errors())
        self.assertEqual(history_flow(self.root), (0, 0))

    def test_a_trace_file_not_hashed_among_the_artifacts_is_bound_too(self):
        # A trace named .ndjson is not among the artifact types ct.py run hashes; its hash in output.txt binds it.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace('agent.jsonl', 'agent.ndjson'))
        registry_edit(self.root, lambda d: d['flows'][0]['trace_rules'].update(file='agent.ndjson'))
        out, receipt = self.run_flow('search')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.errors(), [])
        self.setUp()
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace('agent.jsonl', 'agent.ndjson'))
        registry_edit(self.root, lambda d: d['flows'][0]['trace_rules'].update(file='agent.ndjson'))
        out, _ = self.run_flow('search,delete_all')
        self.assertEqual(out.returncode, 1, out.stderr)
        result = self.flow()['last_run']['result']
        receipt = forge(self.root, result, 'write', 'disk')
        self.assertEqual(receipt['status'], 'pass')
        self.assert_refused(receipt, result)

    def test_a_link_the_test_wrote_as_its_trace_is_not_checked(self):
        # Only a regular file is read and hashed: a link (here to a passing trace next to it) is the runner's
        # failure, so what it points to cannot change the result afterwards.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace(
            "if calls != ['-']:", "if calls == ['link']:\n    (evidence / 'real.jsonl').write_bytes(" + repr(GOOD) + ")\n"
                                  "    (evidence / 'agent.jsonl').symlink_to('real.jsonl')\nelif calls != ['-']:"))
        out, receipt = self.run_flow('link')
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertIsNotNone(receipt, out.stderr)
        self.assertEqual(receipt['status'], 'fail')
        self.assertIsNone(receipt['trace_checks']['trace_sha256'])
        self.assertTrue(any('is a link' in str(a.get('observed')) for a in receipt['assertions']), receipt)
        self.assertEqual(self.errors(), [])

    def test_a_trace_line_the_test_prints_is_not_the_runners(self):
        from ct_core import TRACE_READ
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text() + 'print(' + repr(TRACE_READ + json.dumps(
            {'checked': True, 'file': 'agent.jsonl', 'sha256': '0' * 64}, sort_keys=True)) + ')\n')
        out, receipt = self.run_flow('-')
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertIsNone(receipt['trace_checks']['trace_sha256'])
        self.assertEqual(self.errors(), [])
        result = self.flow()['last_run']['result']
        receipt = forge(self.root, result, 'write', 'disk')
        self.assert_refused(receipt, result)

    def forge_unchecked(self, result, checked):
        """The rules-not-checked forgery: result.json gets the results the (restored) rules give for the trace the
        runner hashed, trace_sha256 as the runner wrote it, and `checked` as given."""
        receipt = forge(self.root, result, 'write', 'kept',
                        (self.root / os.path.dirname(result) / 'agent.jsonl').read_bytes())
        receipt['trace_checks']['checked'] = checked
        (self.root / result).write_text(json.dumps(receipt))
        return receipt

    def test_rules_the_runner_could_not_check_are_not_a_pass_once_restored(self):
        # The test writes a passing trace and changes (or removes) the rules file while it runs: the runner records
        # "no trace rule was checked" with the hash of a real trace. Putting the rules file back and the recomputed
        # passing results in is not a pass: output.txt records that the rules were not checked.
        for how in ('change', 'remove'):
            for checked in (True, False):
                with self.subTest(how=how, checked=checked):
                    self.setUp()
                    # Under .clickthrough/, so changing it does not change the product the run is bound to.
                    rules = self.root / '.clickthrough/trace-rules/F1.yaml'
                    rules.parent.mkdir()
                    os.replace(self.root / 'trace-rules/F1.yaml', rules)
                    registry_edit(self.root, lambda d: d['flows'][0]['trace_rules'].update(
                        rules='.clickthrough/trace-rules/F1.yaml'))
                    (self.root / '.clickthrough/runs/R1/run.json').write_text(
                        json.dumps({'run_id': 'R1', **identity(self.root)}))
                    test = self.root / 'clickthrough-tests/F1.py'
                    original = rules.read_bytes()
                    step = (f"Path({str(rules)!r}).write_text(Path({str(rules)!r}).read_text() + '# x\\n')"
                            if how == 'change' else f"Path({str(rules)!r}).unlink()")
                    test.write_text(test.read_text() + '\n' + step + '\n')
                    out, receipt = self.run_flow('search')
                    self.assertEqual(out.returncode, 1, out.stderr)
                    self.assertIsNotNone(receipt['trace_checks']['trace_sha256'])
                    self.assertIsNot(receipt['trace_checks'].get('checked'), True)
                    self.assertTrue(any(str(a.get('observed')).endswith('no trace rule was checked')
                                        for a in receipt['assertions']), receipt)
                    rules.write_bytes(original)
                    result = self.flow()['last_run']['result']
                    self.assertEqual(self.errors(), [])  # the honest failure stays valid
                    forged = self.forge_unchecked(result, checked)
                    self.assertEqual(forged['status'], 'pass')
                    self.assert_refused(forged, result)

    def test_the_trace_hashed_is_the_trace_checked(self):
        # A process outside the test's group swaps the trace right after the runner checked it: the hash recorded
        # is of the bytes the rules were checked against (a failing trace), so the swapped-in passing trace cannot
        # back a recomputed pass. Deterministic: ct.py run is started with run_trace_rules wrapped to swap the trace
        # as soon as the check returns, before ct.py run records anything.
        bad = GOOD + (json.dumps({'type': 'tool_call', 'name': 'delete_all'}) + '\n').encode()
        wrapper = outside_file(b'').with_name('swap_after_check.py')
        wrapper.write_text(
            'import os, runpy, sys\nfrom pathlib import Path\n'
            f'sys.path.insert(0, {str(ROOT / "scripts")!r})\n'
            'import ct_core\n'
            'original = ct_core.run_trace_rules\n'
            'def swapped(root, spec, evidence_dir, *args, **kwargs):\n'
            '    result = original(root, spec, evidence_dir, *args, **kwargs)\n'
            "    path = Path(evidence_dir) / spec['file']\n"
            "    temp = path.with_name('.swap')\n"
            f'    temp.write_bytes({GOOD!r})\n'
            '    os.replace(temp, path)\n'
            '    return result\n'
            'ct_core.run_trace_rules = swapped\n'
            f'sys.argv = [{str(ROOT / "scripts/ct.py")!r}] + sys.argv[1:]\n'
            f'runpy.run_path({str(ROOT / "scripts/ct.py")!r}, run_name="__main__")\n')
        out = subprocess.run([sys.executable, str(wrapper), '--project', str(self.root), 'run', '--flow', 'F1',
                              '--run-id', 'R1', '--target', 'local', '--environment', 'fixture', '--update', '--',
                              sys.executable, 'clickthrough-tests/F1.py'],
                             cwd=self.root, text=True, capture_output=True, timeout=120,
                             env={**os.environ, 'FIXTURE_CALLS': 'search,delete_all'})
        self.assertEqual(out.returncode, 1, out.stderr)
        result = self.flow()['last_run']['result']
        receipt = json.loads((self.root / result).read_text())
        self.assertEqual(receipt['status'], 'fail')
        self.assertIs(receipt['trace_checks']['passed'], False)
        self.assertEqual(receipt['trace_checks']['trace_sha256'], hashlib.sha256(bad).hexdigest())
        self.assertEqual((self.root / os.path.dirname(result) / 'agent.jsonl').read_bytes(), GOOD)
        forged = forge(self.root, result, 'write', 'kept', GOOD)
        self.assertEqual(forged['status'], 'pass')
        self.assert_refused(forged, result)


class TraceFileAfterRunGateTest(unittest.TestCase):
    """End to end: an installed project that reaches READY; ct-check --require-ready never says READY on a forged
    trace, for the current receipt or an earlier attempt in history."""
    Real = test_ct_run_receipt.RealReceiptTest
    call, install, git, ready_project = Real.call, Real.install, Real.git, Real.ready_project
    setUp, flow, receipt, edit_registry, run_flow, gate = (
        Real.setUp, Real.flow, Real.receipt, Real.edit_registry, Real.run_flow, Real.gate)

    TEST = ("import json, os\nfrom pathlib import Path\n"
            "evidence = Path(os.environ['CT_EVIDENCE_DIR'])\n"
            "calls = os.environ.get('FIXTURE_CALLS', 'search').split(',')\n"
            "if calls != ['-']:\n"
            "    (evidence / 'agent.jsonl').write_text(''.join(json.dumps({'type': 'tool_call', 'name': c}) + '\\n'"
            " for c in calls if c))\n"
            "if os.environ.get('RULES_STEP') == 'change':\n"
            "    rules = Path('.clickthrough/trace-rules/F1.yaml'); rules.write_text(rules.read_text() + '# x\\n')\n"
            "if os.environ.get('RULES_STEP') == 'remove':\n"
            "    Path('.clickthrough/trace-rules/F1.yaml').unlink()\n"
            "value = Path('value.txt').read_text()\n"
            "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'saved value is correct', "
            "'observed': value, 'passed': value == 'correct', 'case_ids': ['S1-C1', 'G1-C1']}]))\n")

    def prep(self, trace_rules=True):
        (self.root / 'clickthrough-tests/F1.py').write_text(self.TEST)
        if trace_rules:
            (self.ct / 'trace-rules').mkdir()
            (self.ct / 'trace-rules/F1.yaml').write_text(yaml.safe_dump(
                {'rules': [{'id': 'NO-DELETE', 'kind': 'must_not_call', 'tool': 'delete_all'}]}))
            self.edit_registry(lambda d: d['flows'][0].update(
                trace_rules={'rules': '.clickthrough/trace-rules/F1.yaml', 'file': 'agent.jsonl'}))

    def run_calls(self, calls, **extra):
        return self.run_flow(env={**os.environ, 'FIXTURE_CALLS': calls, **extra})

    def test_rules_not_checked_then_restored_are_never_ready(self):
        # The runner could not check the rules (changed or removed during the run) though a passing trace exists;
        # the rules file put back and result.json edited to the recomputed pass: never READY.
        for how in ('change', 'remove'):
            for checked in (True, False):
                with self.subTest(how=how, checked=checked):
                    self.setUp()
                    self.prep()
                    rules = self.ct / 'trace-rules/F1.yaml'
                    original = rules.read_bytes()
                    self.run_calls('search', RULES_STEP=how)
                    rules.write_bytes(original)
                    code, data = self.gate()
                    self.assertNotEqual((code, data['verdict']), (0, 'READY'), data)  # the control
                    result = self.flow()['last_run']['result']
                    receipt = forge(self.root, result, 'write', 'kept',
                                    (self.root / os.path.dirname(result) / 'agent.jsonl').read_bytes())
                    receipt['trace_checks']['checked'] = checked
                    (self.root / result).write_text(json.dumps(receipt))
                    self.assertEqual(receipt['status'], 'pass')
                    code, data = self.gate()
                    self.assertNotEqual(code, 0, data)
                    self.assertNotEqual(data['verdict'], 'READY', data)

    def test_an_honest_trace_pass_is_ready(self):
        self.prep()
        self.run_calls('search')
        code, data = self.gate()
        self.assertEqual((code, data['verdict']), (0, 'READY'), data)

    def test_a_trace_written_after_the_run_is_never_ready(self):
        for mode, calls in (('write', '-'), ('write', 'search,delete_all'), ('link', '-')):
            for claim in ('kept', 'disk'):
                with self.subTest(mode=mode, calls=calls, claim=claim):
                    self.setUp()
                    self.prep()
                    self.run_calls(calls)
                    forge(self.root, self.flow()['last_run']['result'], mode, claim)
                    code, data = self.gate()
                    self.assertNotEqual(code, 0, data)
                    self.assertNotEqual(data['verdict'], 'READY', data)

    def test_a_forged_earlier_attempt_is_not_counted_after_an_honest_pass(self):
        self.prep()
        self.run_calls('-')
        forge(self.root, self.flow()['last_run']['result'], 'write', 'disk')
        self.run_calls('search')
        code, data = self.gate()
        self.assertNotEqual(data['verdict'], 'READY', data)
        self.assertNotEqual(code, 0, data)

    def test_a_trace_and_trace_results_added_to_a_flow_without_trace_rules_are_never_ready(self):
        # A flow without trace_rules: passing trace results, trace_checks naming a rules file and the trace the
        # test wrote, all added afterwards, make the receipt invalid (coverage nobody observed).
        self.prep(trace_rules=False)
        self.run_calls('search')
        self.assertEqual(self.gate()[1]['verdict'], 'READY')
        result = self.flow()['last_run']['result']
        folder = self.root / os.path.dirname(result)
        rules = folder / 'forged-rules.txt'
        rules.write_text(yaml.safe_dump({'rules': [{'id': 'X', 'kind': 'must_not_call', 'tool': 'delete_all'}]}))
        receipt = json.loads((self.root / result).read_text())
        sha = hashlib.sha256(rules.read_bytes()).hexdigest()
        added, checks = run_trace_rules(self.root, {'rules': os.path.relpath(rules, self.root), 'file': 'agent.jsonl'},
                                        folder, sha)
        checks['trace_sha256'] = hashlib.sha256((folder / 'agent.jsonl').read_bytes()).hexdigest()
        receipt['assertions'] += added
        receipt['trace_checks'] = checks
        self.assertEqual(receipt['status'], 'pass')
        (self.root / result).write_text(json.dumps(receipt))
        self.assertIsNotNone(recorded_assertions_problem(self.root, receipt, result))
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        self.assertNotEqual(data['verdict'], 'READY', data)


if __name__ == '__main__':
    unittest.main()
