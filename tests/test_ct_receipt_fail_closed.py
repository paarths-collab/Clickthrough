"""Receipt evidence fails closed (items 48, 58), checked against receipts written by a real `ct.py run`.

A receipt with no evidence_source is not read as executed, and a receipt ct.py run wrote must keep the
assertions.json and output.txt it hashed next to it: deleting one of them together with its artifact entry
does not stop result.json from being compared with what the run recorded. Every field of the test's own
assertions is compared (case_ids, check_ids, flag, outcome), and the runner's own assertions are compared with
what the runner recorded: probe results with the hashed probes.json, trace-rule results with the trace and rules
they were checked against. Each test edits result.json alone (and the registry to match), with no rehash."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ct_run_receipt  # noqa: E402  (its fixture installs a project and reaches READY with a real run)
import test_ct_probe  # noqa: E402  (a project whose flow has runner probes)
import test_ct_trace_rules  # noqa: E402  (a project whose flow has trace rules)
import yaml  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
from ct_core import (evidence_errors, identity, not_checked_reasons, recorded_assertions_problem,  # noqa: E402
                     trace_rules_outcome, trace_rules_problem, TRACE_RULES_COPY)

HISTORY = Path(__file__).resolve().parent.parent / 'scripts' / 'ct-history.py'


def history_flow(root):
    """ct-history.py's record of the first flow: (valid receipts, passes)."""
    out = subprocess.run([sys.executable, str(HISTORY), 'flows', '--json'], cwd=root, text=True, capture_output=True)
    flow = json.loads(out.stdout)['flows'][0]
    return flow['valid_receipts'], flow['passes']


def rewrite_runner_lines(lines, how):
    """Python a test starts with to put `lines` (runner header lines, without the Command line) in place of the
    runner's lines at the start of output.txt, its stdout: by seeking its stdout back to the start ('seek') or by
    opening the file by path ('path')."""
    return ("import os as _o\n"
            "_p = _o.path.join(_o.environ['CT_EVIDENCE_DIR'], 'output.txt')\n"
            "_new = (open(_p).readline() + " + repr(''.join(line + '\n' for line in lines)) + ").encode()\n"
            + ("_o.lseek(1, 0, 0)\n_o.write(1, _new)\n" if how == 'seek' else
               "with open(_p, 'r+b') as _f:\n    _f.write(_new)\n"))


def mark_pass(root):
    registry_path = Path(root) / '.clickthrough/flows.yaml'
    registry = yaml.safe_load(registry_path.read_text())
    registry['flows'][0]['status'] = 'pass'
    registry_path.write_text(yaml.safe_dump(registry, sort_keys=False))


class FailClosedReceiptTest(unittest.TestCase):
    # Taken from the class, not imported by name: a TestCase in this module's namespace would run here too.
    Real = test_ct_run_receipt.RealReceiptTest
    call, install, git, ready_project = Real.call, Real.install, Real.git, Real.ready_project
    setUp, flow, receipt, edit_registry, run_flow, gate, relabel_as_pass = (
        Real.setUp, Real.flow, Real.receipt, Real.edit_registry, Real.run_flow, Real.gate, Real.relabel_as_pass)

    def forget(self, name):
        """Delete the file `name` next to the current receipt, and every mention of it: its artifact entry in
        result.json and the registry's last_run.evidence."""
        result = self.flow()['last_run']['result']
        relative = os.path.join(os.path.dirname(result), name)
        (self.root / relative).unlink()
        path = self.root / result
        receipt = json.loads(path.read_text())
        receipt['artifacts'] = [a for a in receipt['artifacts'] if os.path.normpath(a['path']) != relative]
        path.write_text(json.dumps(receipt))
        self.edit_registry(lambda d: d['flows'][0]['last_run'].update(
            evidence=[p for p in d['flows'][0]['last_run']['evidence'] if os.path.normpath(p) != relative]))
        return relative

    def history_problems(self):
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-history.py'), 'flows', '--json')
        return out.stdout

    def test_an_honest_executed_receipt_is_ready(self):
        receipt = self.receipt()
        self.assertEqual(receipt['evidence_source'], 'executed')
        folder = os.path.dirname(self.flow()['last_run']['result'])
        listed = {os.path.normpath(a['path']) for a in receipt['artifacts']}
        self.assertLessEqual({os.path.join(folder, 'assertions.json'), os.path.join(folder, 'output.txt')}, listed)
        code, data = self.gate()
        self.assertEqual((code, data['verdict']), (0, 'READY'), data)

    def test_a_failed_run_with_its_assertions_file_deleted_and_edited_into_a_pass_is_not_ready(self):
        # forge4: the test fails; assertions.json and its listing are deleted, result.json and flows.yaml flipped.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace("value=='correct'", "value=='other'"))
        self.assertEqual(self.run_flow().returncode, 1)
        self.forget('assertions.json')
        self.relabel_as_pass()
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        self.assertNotEqual(data['verdict'], 'READY')
        self.assertTrue(any(e.startswith('F1: result.json does not match what its run recorded (assertions.json is '
                                         'missing') for e in data['errors']), data['errors'])
        self.assertIn('assertions.json is missing', self.history_problems())

    def test_an_exit_code_edited_with_output_txt_deleted_is_not_ready(self):
        # The test's assertions pass but it exits 1. Removing the runner's exit-code assertion, setting exit_code 0
        # and deleting output.txt (which records exit 1) with its listing must not skip the exit-code comparison.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text() + 'sys.exit(1)\n')
        self.assertEqual(self.run_flow().returncode, 1)
        relative = self.forget('output.txt')
        self.relabel_as_pass(drop_runner_assertions=True)
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        self.assertNotEqual(data['verdict'], 'READY')
        self.assertTrue(any(f'{relative} (the command transcript ct.py run hashes with every receipt) is not among '
                            'its artifacts' in e for e in data['errors']), data['errors'])

    def test_a_receipt_without_evidence_source_is_invalid_and_says_rerun(self):
        path = self.root / self.flow()['last_run']['result']
        receipt = json.loads(path.read_text())
        del receipt['evidence_source']
        path.write_text(json.dumps(receipt))
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        self.assertNotEqual(data['verdict'], 'READY')
        self.assertTrue(any('result has no evidence_source' in e and 'rerun the flow with ct.py run' in e
                            for e in data['errors']), data['errors'])
        self.assertNotIn('F1', data['evidence_sources']['executed'])
        self.assertIn('no evidence_source', self.history_problems())

    def test_a_test_that_writes_no_assertions_is_still_a_valid_failure(self):
        # ct.py run keeps no assertions.json when the test wrote none and records that as one failed assertion:
        # an honest receipt, which must not read as edited.
        (self.root / 'clickthrough-tests/F1.py').write_text('print("wrote nothing")\n')
        self.assertEqual(self.run_flow().returncode, 1)
        folder = Path(self.flow()['last_run']['result']).parent
        self.assertFalse((self.root / folder / 'assertions.json').exists())
        self.assertEqual(self.receipt()['status'], 'fail')
        code, data = self.gate()
        self.assertNotEqual(data['verdict'], 'READY')
        self.assertFalse(any('does not match what its run recorded' in e or 'invalid execution result' in e
                             for e in data['errors']), data['errors'])
        self.assertNotIn('does not match what its run recorded', self.history_problems())


    def edit_receipt(self, change):
        path = self.root / self.flow()['last_run']['result']
        receipt = json.loads(path.read_text())
        change(receipt)
        path.write_text(json.dumps(receipt))
        return receipt

    def test_a_missing_assertions_file_relabelled_as_not_checked_is_invalid(self):
        # The failed run's assertions.json and its listing are deleted, and result.json says the steps could not
        # run: an observed failure must not become "nothing observed".
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace("value=='correct'", "value=='other'"))
        self.assertEqual(self.run_flow().returncode, 1)
        self.forget('assertions.json')
        receipt = self.edit_receipt(lambda r: r.update(assertions=[
            {'expected': 'test records its observed assertions',
             'observed': 'test wrote no observed assertions to CT_ASSERTIONS_FILE; exit 1', 'passed': False,
             'outcome': 'not_checked'},
            {'expected': 'test command completes successfully', 'observed': 'exit 1', 'passed': False,
             'outcome': 'not_checked'}]))
        self.assertIsNotNone(not_checked_reasons(receipt))  # what the forgery is after
        self.assertIn('assertions.json is missing', recorded_assertions_problem(
            self.root, receipt, self.flow()['last_run']['result']))
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        self.assertTrue(any('does not match what its run recorded' in e for e in data['errors']), data['errors'])

    def test_an_outcome_added_to_the_exit_code_assertion_is_invalid(self):
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text() + 'sys.exit(1)\n')
        self.assertEqual(self.run_flow().returncode, 1)
        self.assertEqual(self.receipt()['assertions'][-1]['expected'], 'test command completes successfully')
        self.edit_receipt(lambda r: r['assertions'][-1].update(outcome='not_checked'))
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        self.assertTrue(any('neither the test (assertions.json) nor the runner wrote' in e for e in data['errors']),
                        data['errors'])

    def test_case_ids_added_in_result_json_alone_are_invalid(self):
        # The test observes only S1-C1, so G1-C1 has no passing observation; adding it in result.json alone
        # must not make the project READY.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace("'case_ids':['S1-C1','G1-C1']", "'case_ids':['S1-C1']"))
        self.assertEqual(self.run_flow().returncode, 0)
        code, data = self.gate()
        self.assertNotEqual(data['verdict'], 'READY', data)
        for field, value in (('case_ids', ['S1-C1', 'G1-C1']), ('check_ids', ['ANY']), ('flag', 'x'),
                             ('loosened_by', ['--threshold'])):
            with self.subTest(field=field):
                original = self.receipt()
                self.edit_receipt(lambda r: r['assertions'][0].update({field: value}))
                code, data = self.gate()
                self.assertNotEqual((code, data['verdict']), (0, 'READY'), data)
                self.assertTrue(any('assertion 1 in result.json is not the one the test wrote' in e
                                    for e in data['errors']), data['errors'])
                (self.root / self.flow()['last_run']['result']).write_text(json.dumps(original))

    def test_flag_removed_in_result_json_alone_is_invalid(self):
        # sweep N04: a "browser clock only" pass is not a plain pass; dropping the flag in result.json alone
        # must not clear that.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace("'passed':value=='correct'",
                                                "'passed':value=='correct','flag':'browser clock only'"))
        self.assertEqual(self.run_flow().returncode, 0)
        self.assertEqual(self.receipt()['assertions'][0].get('flag'), 'browser clock only')
        self.edit_receipt(lambda r: r['assertions'][0].pop('flag'))
        code, data = self.gate()
        self.assertNotEqual((code, data['verdict']), (0, 'READY'), data)
        self.assertTrue(any('assertion 1 in result.json is not the one the test wrote' in e for e in data['errors']),
                        data['errors'])

    def test_a_non_integer_exit_code_equal_to_zero_is_invalid(self):
        # 0.0 and false equal 0 in Python, so they pass the comparison with output.txt; they must not then skip
        # every later comparison. forge4 with the attempt also dropped from run.json, which is not hashed.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace("value=='correct'", "value=='other'"))
        self.assertEqual(self.run_flow().returncode, 1)
        self.forget('assertions.json')
        self.relabel_as_pass()
        result = self.flow()['last_run']['result']
        run_json = self.root / f'.clickthrough/runs/{self.run_id}/run.json'
        meta = json.loads(run_json.read_text())
        attempt = Path(result).parent.name
        meta['attempts'] = [a for a in meta.get('attempts', []) if a != attempt]
        meta.get('attempt_flows', {}).pop(attempt, None)
        run_json.write_text(json.dumps(meta))
        for value in (0.0, False):
            with self.subTest(exit_code=value):
                receipt = self.edit_receipt(lambda r: r.update(exit_code=value))
                self.assertIn('is not the whole number ct.py run records',
                              recorded_assertions_problem(self.root, receipt, result))
                code, data = self.gate()
                self.assertNotEqual(code, 0, data)
                self.assertNotEqual(data['verdict'], 'READY')
                self.assertTrue(any('exit_code' in e and 'whole number' in e for e in data['errors']), data['errors'])
                self.assertIn('exit_code', self.history_problems())

    def test_runner_entries_appended_to_a_pass_are_invalid(self):
        # sweep N01: a runner-sourced assertion with no runner record behind it.
        self.assertEqual(self.run_flow().returncode, 0)
        result = self.flow()['last_run']['result']
        for extra, message in (
                ({'expected': 'x', 'observed': 'pass: y', 'passed': True, 'source': 'runner', 'probe_id': 'p'},
                 'output.txt records no probes the runner ran'),
                ({'expected': 'x', 'observed': 'y', 'passed': True, 'source': 'runner'},
                 'output.txt records no trace rules the runner checked'),
                ({'expected': 'x', 'observed': 'y', 'passed': True}, 'neither the test')):
            with self.subTest(extra=extra):
                original = self.receipt()
                receipt = self.edit_receipt(lambda r: r['assertions'].append(extra))
                self.assertIn(message, recorded_assertions_problem(self.root, receipt, result) or '')
                code, data = self.gate()
                self.assertNotEqual(code, 0, data)
                (self.root / result).write_text(json.dumps(original))

    def cover_only_s1(self):
        """F1 observes case S1-C1 only, so the gate cannot tell G1-C1 is covered; an honest pass, not READY."""
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace("'case_ids':['S1-C1','G1-C1']", "'case_ids':['S1-C1']"))
        self.assertEqual(self.run_flow().returncode, 0)
        self.assertEqual(self.receipt()['assertions'][0]['case_ids'], ['S1-C1'])
        code, data = self.gate()
        self.assertNotEqual((code, data['verdict']), (0, 'READY'), data)
        self.honest_history = history_flow(self.root)  # the fixture's own READY run and this one, both valid passes
        self.assertEqual(self.honest_history, (2, 2))
        return self.flow()['last_run']['result']

    def assert_forgery_refused(self, result, receipt, message):
        self.assertIn(message, recorded_assertions_problem(self.root, receipt, result) or '')
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        self.assertTrue(data['verdict'].startswith(('CANNOT TELL', 'NOT READY')), data['verdict'])
        self.assertTrue(any('does not match what its run recorded' in e and message in e for e in data['errors']),
                        data['errors'])
        self.assertEqual(history_flow(self.root), (1, 1))  # the forged receipt is no longer a valid pass

    def test_runner_trace_results_appended_to_a_flow_without_trace_rules_are_invalid(self):
        # sweep N01 (append) / N04: the flow declares no trace_rules, so output.txt names no trace rules. A rules
        # file and trace dropped into the receipt folder (listed with their hashes or not), runner trace results
        # recomputed from them that carry a case nobody observed, and a matching trace_checks must not reach READY.
        from ct_core import run_trace_rules
        result = self.cover_only_s1()
        folder = self.root / os.path.dirname(result)
        original = self.receipt()
        rules = yaml.safe_dump({'rules': [{'id': 'X', 'kind': 'must_not_call', 'tool': 'nothing_ever',
                                           'case_ids': ['G1-C1']}]}).encode()
        for name, listed in (('t.ndjson', False), ('t.jsonl', True)):
            with self.subTest(trace=name):
                rules_file = os.path.join(os.path.dirname(result), 'forged-rules.txt')
                (self.root / rules_file).write_bytes(rules)
                (folder / name).write_text(json.dumps({'type': 'tool_call', 'name': 'search'}) + '\n')
                added, checks = run_trace_rules(self.root, {'rules': rules_file, 'file': name}, folder,
                                                hashlib.sha256(rules).hexdigest())
                self.assertEqual([a['case_ids'] for a in added], [['G1-C1']])
                self.assertTrue(checks['passed'])

                def change(r):
                    r['assertions'] += added
                    r['trace_checks'] = checks
                    if listed:
                        for path in ('forged-rules.txt', TRACE_RULES_COPY, name):
                            if (folder / path).exists():
                                r['artifacts'].append({'path': os.path.join(os.path.dirname(result), path),
                                                       'sha256': hashlib.sha256((folder / path).read_bytes()).hexdigest()})
                receipt = self.edit_receipt(change)
                try:
                    self.assert_forgery_refused(result, receipt, 'output.txt records no trace rules the runner checked')
                finally:
                    (self.root / result).write_text(json.dumps(original))
                self.assertEqual(history_flow(self.root), self.honest_history)

    def test_runner_probe_results_appended_to_a_flow_without_probes_are_invalid(self):
        # sweep N01 (append): no probes ran, so output.txt names none. A probes.json in the runner's shape added
        # to the folder and listed with its hash, outcome_checks equal to it and a passing probe assertion must not
        # make the receipt valid.
        result = self.cover_only_s1()
        folder = self.root / os.path.dirname(result)
        record = {'checked_by': 'runner', 'probes_sha256': '0' * 64, 'claimed_by_test_only': [],
                  'probes': [{'id': 'p', 'kind': 'file', 'backs': 'G1-C1', 'verdict': 'pass', 'before': None,
                              'after': {'held': True, 'observed': 'y', 'error': None}}]}
        (folder / 'probes.json').write_text(json.dumps(record))

        def change(r):
            r['assertions'].append({'expected': 'runner probe p (file) backs: G1-C1', 'observed': 'pass: y',
                                    'passed': True, 'source': 'runner', 'probe_id': 'p'})
            r['outcome_checks'] = record
            r['artifacts'].append({'path': os.path.join(os.path.dirname(result), 'probes.json'),
                                   'sha256': hashlib.sha256((folder / 'probes.json').read_bytes()).hexdigest()})
        receipt = self.edit_receipt(change)
        self.assert_forgery_refused(result, receipt, 'output.txt records no probes the runner ran')


    def forge_on_a_test_printed_header(self, header):
        """F1 covers S1-C1 only and prints `header` as its first line, where ct.py run writes its own header lines
        for a flow that declares them; this flow declares no trace_rules or probes."""
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(f'print({header!r}, flush=True)\n' + test.read_text())
        result = self.cover_only_s1()
        self.assertIn(header, (self.root / os.path.dirname(result) / 'output.txt').read_text())
        return result, self.root / os.path.dirname(result)

    def test_a_trace_header_printed_by_the_test_does_not_back_appended_trace_results(self):
        # sweep N01 (append): output.txt's line after Command was the test's own first line when the flow declared
        # no trace_rules, so a test printing TRACE_HEADER let runner trace results appended after the run pass.
        from ct_core import run_trace_rules, TRACE_HEADER
        rules = yaml.safe_dump({'rules': [{'id': 'X', 'kind': 'must_not_call', 'tool': 'nothing_ever',
                                           'case_ids': ['G1-C1']}]}).encode()
        sha = hashlib.sha256(rules).hexdigest()
        result, folder = self.forge_on_a_test_printed_header(
            TRACE_HEADER + json.dumps({'rules': 'FORGEDRULES', 'file': 't.jsonl', 'rules_sha256': sha}, sort_keys=True))
        rel = os.path.dirname(result)
        (folder / 'forged-rules.txt').write_bytes(rules)
        (folder / 't.jsonl').write_text(json.dumps({'type': 'tool_call', 'name': 'search'}) + '\n')
        added, checks = run_trace_rules(self.root, {'rules': os.path.join(rel, 'forged-rules.txt'), 'file': 't.jsonl'},
                                        folder, sha)
        checks['rules'] = 'FORGEDRULES'

        def change(r):
            r['assertions'] += added
            r['trace_checks'] = checks
            for name in ('forged-rules.txt', TRACE_RULES_COPY, 't.jsonl'):
                if (folder / name).exists():
                    r['artifacts'].append({'path': os.path.join(rel, name),
                                           'sha256': hashlib.sha256((folder / name).read_bytes()).hexdigest()})
        receipt = self.edit_receipt(change)
        self.assert_forgery_refused(result, receipt, 'output.txt records no trace rules the runner checked')

    def test_a_probes_header_printed_by_the_test_does_not_back_appended_probe_results(self):
        # sweep N01 (append): the same with PROBES_HEADER and a probes.json added to the folder.
        from ct_core import PROBES_HEADER
        result, folder = self.forge_on_a_test_printed_header(PROBES_HEADER)
        record = {'checked_by': 'runner', 'probes_sha256': '0' * 64, 'claimed_by_test_only': [],
                  'probes': [{'id': 'p', 'kind': 'file', 'backs': 'G1-C1', 'verdict': 'pass', 'before': None,
                              'after': {'held': True, 'observed': 'y', 'error': None}}]}
        (folder / 'probes.json').write_text(json.dumps(record))

        def change(r):
            r['assertions'].append({'expected': 'runner probe p (file) backs: G1-C1', 'observed': 'pass: y',
                                    'passed': True, 'source': 'runner', 'probe_id': 'p'})
            r['outcome_checks'] = record
            r['artifacts'].append({'path': os.path.join(os.path.dirname(result), 'probes.json'),
                                   'sha256': hashlib.sha256((folder / 'probes.json').read_bytes()).hexdigest()})
        receipt = self.edit_receipt(change)
        self.assert_forgery_refused(result, receipt, 'output.txt records no probes the runner ran')

    def test_a_test_that_rewrites_the_runner_lines_cannot_back_appended_trace_results(self):
        # sweep N01 (append): the test's stdout is output.txt. Seeking it back to the start, or opening the file by
        # path, let the test put a runner trace line of its own in place of the runner's (the flow declares no
        # trace_rules), so runner trace results appended to result.json alone looked recorded. ct.py run now
        # appends to output.txt, and when the test rewrote the runner lines it writes them again and records the run
        # as a failure (REWRITTEN_ASSERTION), which an edit of result.json alone cannot drop.
        from ct_core import (run_trace_rules, runner_checks_declared, RUNNER_END, RUNNER_LINES_REWRITTEN,
                             REWRITTEN_ASSERTION, TRACE_HEADER)
        rules = yaml.safe_dump({'rules': [{'id': 'X', 'kind': 'must_not_call', 'tool': 'nothing_ever',
                                           'case_ids': ['G1-C1']}]}).encode()
        sha = hashlib.sha256(rules).hexdigest()
        forged = TRACE_HEADER + json.dumps({'rules': 'FORGEDRULES', 'file': 't.jsonl', 'rules_sha256': sha},
                                           sort_keys=True)
        for how in ('seek', 'path'):
            with self.subTest(how=how):
                if how == 'path':
                    self.setUp()
                test = self.root / 'clickthrough-tests/F1.py'
                test.write_text(rewrite_runner_lines([forged, RUNNER_END], how) + test.read_text().replace(
                    "'case_ids':['S1-C1','G1-C1']", "'case_ids':['S1-C1']"))
                out = self.run_flow()
                result = self.flow()['last_run']['result']
                rel = os.path.dirname(result)
                folder = self.root / rel
                transcript = (folder / 'output.txt').read_text()
                command = transcript.split('\n', 1)[0]
                self.assertIn(forged, transcript)  # the test did write its line ...
                self.assertEqual(runner_checks_declared(transcript), (None, False, how == 'path'))  # ... not there
                if how == 'seek':
                    # Appended: the runner's lines stay first, and the run is an honest pass.
                    self.assertEqual(out.returncode, 0, out.stderr)
                    self.assertTrue(transcript.startswith(f'{command}\n{RUNNER_END}\n{command}\n{forged}\n'), transcript)
                    self.assertEqual(history_flow(self.root), (2, 2))
                else:
                    # Rewritten by path: written again, the run recorded as a valid failure.
                    self.assertEqual(out.returncode, 1, out.stderr)
                    self.assertIn('rewrote the runner lines', out.stderr)
                    self.assertTrue(transcript.startswith(
                        f'{command}\n{RUNNER_LINES_REWRITTEN}\n{RUNNER_END}\n{command}\n{forged}\n'), transcript)
                    self.assertEqual(self.receipt()['status'], 'fail')
                    self.assertEqual(self.receipt()['assertions'][-1], REWRITTEN_ASSERTION)
                    self.assertIsNone(recorded_assertions_problem(self.root, self.receipt(), result))
                    self.assertEqual(history_flow(self.root), (2, 1))
                (folder / 'forged-rules.txt').write_bytes(rules)
                (folder / 't.jsonl').write_text(json.dumps({'type': 'tool_call', 'name': 'search'}) + '\n')
                added, checks = run_trace_rules(self.root, {'rules': os.path.join(rel, 'forged-rules.txt'),
                                                            'file': 't.jsonl'}, folder, sha)
                checks['rules'] = 'FORGEDRULES'

                def change(r):
                    r['assertions'] = [a for a in r['assertions'] if a != REWRITTEN_ASSERTION] + added
                    r['trace_checks'] = checks
                    r['status'] = 'pass'
                    for name in ('forged-rules.txt', TRACE_RULES_COPY, 't.jsonl'):
                        if (folder / name).exists():
                            r['artifacts'].append({'path': os.path.join(rel, name),
                                                   'sha256': hashlib.sha256((folder / name).read_bytes()).hexdigest()})
                receipt = self.edit_receipt(change)
                mark_pass(self.root)
                self.assert_forgery_refused(result, receipt, 'output.txt records that the test rewrote the runner lines'
                                            if how == 'path' else 'output.txt records no trace rules the runner checked')

    def test_the_rewritten_runner_lines_failure_cannot_be_dropped_or_added(self):
        # sweep N01: the failure ct.py run records for rewritten runner lines is bound to output.txt both ways.
        from ct_core import PROBES_HEADER, RUNNER_END, REWRITTEN_ASSERTION
        test = self.root / 'clickthrough-tests/F1.py'
        original_test = test.read_text()
        test.write_text(rewrite_runner_lines([PROBES_HEADER, RUNNER_END], 'path') + original_test)
        self.assertEqual(self.run_flow().returncode, 1)
        result = self.flow()['last_run']['result']
        receipt = self.edit_receipt(lambda r: r.update(
            status='pass', assertions=[a for a in r['assertions'] if a != REWRITTEN_ASSERTION]))
        mark_pass(self.root)
        self.assertIn('output.txt records that the test rewrote the runner lines',
                      recorded_assertions_problem(self.root, receipt, result) or '')
        code, data = self.gate()
        self.assertNotEqual((code, data['verdict']), (0, 'READY'), data)
        # An honest run's receipt with the failure added (its output.txt records no rewrite) is invalid too.
        test.write_text(original_test)
        self.assertEqual(self.run_flow().returncode, 0)
        result = self.flow()['last_run']['result']
        receipt = self.edit_receipt(lambda r: r.update(status='fail', assertions=r['assertions'] + [REWRITTEN_ASSERTION]))
        self.assertIn('neither the test', recorded_assertions_problem(self.root, receipt, result) or '')

    def test_runner_results_need_a_flow_that_declares_them_even_with_output_txt_rehashed(self):
        # sweep N01 (append): with output.txt itself rewritten to carry runner header lines and rehashed, the gate
        # still refuses runner trace or probe results for a flow (pinned by flow_sha256) that declares no
        # trace_rules or probes: ct.py run never checks those for it.
        from ct_core import run_trace_rules, runner_checks_header, trace_read_line
        result = self.cover_only_s1()
        rel = os.path.dirname(result)
        folder = self.root / rel
        output = folder / 'output.txt'
        original, transcript = self.receipt(), output.read_text()
        rules = yaml.safe_dump({'rules': [{'id': 'X', 'kind': 'must_not_call', 'tool': 'nothing_ever',
                                           'case_ids': ['G1-C1']}]}).encode()
        sha = hashlib.sha256(rules).hexdigest()
        (folder / 'forged-rules.txt').write_bytes(rules)
        (folder / 't.jsonl').write_text(json.dumps({'type': 'tool_call', 'name': 'search'}) + '\n')
        spec = {'rules': os.path.join(rel, 'forged-rules.txt'), 'file': 't.jsonl'}
        added, checks = run_trace_rules(self.root, spec, folder, sha)
        command, rest = transcript.split('\n', 1)
        rest = rest.split('\n', 1)[1]  # past the runner's own end line
        checks['trace_sha256'] = hashlib.sha256((folder / 't.jsonl').read_bytes()).hexdigest()
        output.write_text(command + '\n' + runner_checks_header(spec, sha, None) + rest
                          + trace_read_line('t.jsonl', checks['trace_sha256'], checks['checked']))

        def change(r):
            r['assertions'] += added
            r['trace_checks'] = checks
            r['artifacts'] = [a for a in r['artifacts'] if os.path.normpath(a['path']) != os.path.join(rel, 'output.txt')]
            for name in ('output.txt', 'forged-rules.txt', TRACE_RULES_COPY, 't.jsonl'):
                if (folder / name).exists():
                    r['artifacts'].append({'path': os.path.join(rel, name),
                                           'sha256': hashlib.sha256((folder / name).read_bytes()).hexdigest()})
        receipt = self.edit_receipt(change)
        # A consistent forgery for the receipt folder alone (docs/runner.md, not detected) ...
        self.assertIsNone(recorded_assertions_problem(self.root, receipt, result))
        # ... that the flow it is bound to still refuses.
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        self.assertTrue(data['verdict'].startswith(('CANNOT TELL', 'NOT READY')), data['verdict'])
        self.assertTrue(any('the flow declares no trace_rules' in e for e in data['errors']), data['errors'])
        output.write_text(transcript)
        (self.root / result).write_text(json.dumps(original))
        code, data = self.gate()
        self.assertFalse(any('the flow declares' in e for e in data['errors']), data['errors'])

    def test_runner_probe_results_need_a_flow_that_declares_probes(self):
        # sweep N01 (append): the flow-side check for probe results, on a receipt alone.
        from ct_core import runner_results_flow_problem
        receipt = {'evidence_source': 'executed', 'assertions': [
            {'expected': 'x', 'observed': 'pass: y', 'passed': True, 'source': 'runner', 'probe_id': 'p'}]}
        self.assertIn('declares no probes or claims', runner_results_flow_problem({}, receipt))
        self.assertIsNone(runner_results_flow_problem({'probes': [{'id': 'p'}]}, receipt))
        self.assertIsNone(runner_results_flow_problem({'side_effects': ['x']}, receipt))
        self.assertIn('declares no probes', runner_results_flow_problem({}, {'evidence_source': 'executed',
                                                                            'assertions': [], 'outcome_checks': {}}))
        trace = {'evidence_source': 'executed', 'assertions': [], 'trace_checks': {'rules': 'r', 'file': 'f'}}
        self.assertIn('declares no trace_rules', runner_results_flow_problem({}, trace))
        self.assertIn("not the flow's trace_rules",
                      runner_results_flow_problem({'trace_rules': {'rules': 'r', 'file': 'g'}}, trace))
        self.assertIsNone(runner_results_flow_problem({'trace_rules': {'rules': 'r', 'file': 'f'}}, trace))


class ProbeReceiptForgeryTest(unittest.TestCase):
    """A run that failed only on the runner's probes cannot be edited into a pass in result.json alone."""
    Probe = test_ct_probe.ProbeRunTest
    setUp, probes, project, run_ct, receipt, flow = (Probe.setUp, Probe.probes, Probe.project, Probe.run_ct,
                                                     Probe.receipt, Probe.flow)

    def errors(self):
        return evidence_errors(self.root, self.flow(), identity(self.root))

    def forge_pass(self, change=None):
        path = self.root / self.flow()['last_run']['result']
        receipt = json.loads(path.read_text())
        for a in receipt['assertions']:
            a['passed'] = True
        for p in receipt['outcome_checks']['probes']:
            p['verdict'] = 'pass'
        receipt['status'] = 'pass'
        if change:
            change(receipt)
        path.write_text(json.dumps(receipt))
        registry_path = self.root / '.clickthrough/flows.yaml'
        registry = yaml.safe_load(registry_path.read_text())
        registry['flows'][0]['status'] = 'pass'
        registry_path.write_text(yaml.safe_dump(registry, sort_keys=False))

    def test_an_honest_probe_receipt_is_valid(self):
        self.project(self.probes())
        self.assertEqual(self.run_ct().returncode, 0)
        self.assertEqual(self.errors(), [])

    def test_probe_verdicts_flipped_in_result_json_are_invalid(self):
        self.project(self.probes())
        self.assertEqual(self.run_ct(mode='lie').returncode, 1)
        self.assertEqual(self.errors(), [])  # an honest failure
        self.forge_pass()
        errors = self.errors()
        self.assertTrue(any('outcome_checks are not the probe results recorded in probes.json' in e for e in errors),
                        errors)

    def test_runner_probe_assertions_flipped_without_outcome_checks_are_invalid(self):
        self.project(self.probes())
        self.assertEqual(self.run_ct(mode='lie').returncode, 1)
        original = self.receipt()['outcome_checks']
        self.forge_pass(lambda r: r.update(outcome_checks=original))
        errors = self.errors()
        self.assertTrue(any("runner probe assertion for 'item-api' is not the result recorded in probes.json" in e
                            for e in errors), errors)

    def test_runner_probe_results_dropped_from_result_json_are_invalid(self):
        # sweep N01: the failed probe assertions and outcome_checks deleted, probes.json (hashed) left in place.
        self.project(self.probes())
        self.assertEqual(self.run_ct(mode='lie').returncode, 1)

        def drop(r):
            r.pop('outcome_checks')
            r['assertions'] = [a for a in r['assertions'] if 'probe_id' not in a]
        self.forge_pass(drop)
        errors = self.errors()
        self.assertTrue(any('outcome_checks are not the probe results recorded in probes.json' in e for e in errors),
                        errors)


    def test_runner_probe_results_dropped_with_probes_json_and_its_listing_are_invalid(self):
        # sweep N01: probes.json deleted with its artifact entry and its last_run.evidence entry too, so nothing
        # in the folder or the list says probes ran. output.txt (hashed) records that the runner ran them.
        self.project(self.probes())
        self.assertEqual(self.run_ct(mode='lie').returncode, 1)
        result = self.flow()['last_run']['result']
        relative = os.path.join(os.path.dirname(result), 'probes.json')
        (self.root / relative).unlink()

        def drop(r):
            r.pop('outcome_checks')
            r['assertions'] = [a for a in r['assertions'] if 'probe_id' not in a]
            r['artifacts'] = [a for a in r['artifacts'] if os.path.normpath(a['path']) != relative]
        self.forge_pass(drop)
        registry_path = self.root / '.clickthrough/flows.yaml'
        registry = yaml.safe_load(registry_path.read_text())
        last = registry['flows'][0]['last_run']
        last['evidence'] = [e for e in last['evidence'] if os.path.normpath(e) != relative]
        registry_path.write_text(yaml.safe_dump(registry, sort_keys=False))
        self.assertIn('probes.json is missing from the receipt folder',
                      recorded_assertions_problem(self.root, self.receipt(), result) or '')
        self.assertTrue(self.errors())
        self.assertEqual(history_flow(self.root), (0, 0))

    def test_probe_results_dropped_after_the_test_rewrote_the_runner_lines_are_invalid(self):
        # sweep N01: the lying test (the probes fail) rewrites output.txt's runner lines without the probes line,
        # by seeking its stdout or by opening it by path; then the probe results, outcome_checks, probes.json and
        # its listing are dropped and the receipt flipped to pass.
        from ct_core import RUNNER_END
        for how in ('seek', 'path'):
            with self.subTest(how=how):
                self.setUp()
                self.project(self.probes())
                test = self.root / 'clickthrough-tests/F1.py'
                test.write_text(rewrite_runner_lines([RUNNER_END], how) + test.read_text())
                self.assertEqual(self.run_ct(mode='lie').returncode, 1)
                self.assertEqual(self.errors(), [])  # an honest failure
                result = self.flow()['last_run']['result']
                relative = os.path.join(os.path.dirname(result), 'probes.json')
                (self.root / relative).unlink()

                def drop(r):
                    r.pop('outcome_checks')
                    r['assertions'] = [a for a in r['assertions'] if 'probe_id' not in a
                                       and 'rewrote' not in str(a.get('observed'))]
                    r['artifacts'] = [a for a in r['artifacts'] if os.path.normpath(a['path']) != relative]
                self.forge_pass(drop)
                registry_path = self.root / '.clickthrough/flows.yaml'
                registry = yaml.safe_load(registry_path.read_text())
                last = registry['flows'][0]['last_run']
                last['evidence'] = [e for e in last['evidence'] if os.path.normpath(e) != relative]
                registry_path.write_text(yaml.safe_dump(registry, sort_keys=False))
                self.assertIsNotNone(recorded_assertions_problem(self.root, self.receipt(), result))
                self.assertTrue(self.errors())
                self.assertEqual(history_flow(self.root), (0, 0))


class TraceReceiptForgeryTest(unittest.TestCase):
    """A run that broke a trace rule cannot be edited into a pass in result.json alone."""
    Trace = test_ct_trace_rules.TraceRulesTest
    setUp, run_flow = Trace.setUp, Trace.run_flow

    def flow(self):
        return yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())['flows'][0]

    def errors(self):
        return evidence_errors(self.root, self.flow(), identity(self.root))

    def test_honest_trace_receipts_are_valid(self):
        for calls in ('search', 'search,delete_all', '-'):
            with self.subTest(calls=calls):
                self.run_flow(calls)
                self.assertEqual(self.errors(), [])

    def test_a_broken_trace_rule_flipped_in_result_json_is_invalid(self):
        out, receipt = self.run_flow('search,delete_all')
        self.assertEqual(out.returncode, 1, out.stderr)
        for a in receipt['assertions']:
            if a.get('rule') == 'NO-DELETE':
                a.update(passed=True, outcome='pass')
        receipt['trace_checks']['passed'] = True
        receipt['status'] = 'pass'
        (self.root / self.flow()['last_run']['result']).write_text(json.dumps(receipt))
        registry_path = self.root / '.clickthrough/flows.yaml'
        registry = yaml.safe_load(registry_path.read_text())
        registry['flows'][0]['status'] = 'pass'
        registry_path.write_text(yaml.safe_dump(registry, sort_keys=False))
        errors = self.errors()
        self.assertTrue(any('runner trace-rule results are not what the rules in trace-rules/F1.yaml give' in e
                            for e in errors), errors)

    def test_runner_trace_results_dropped_from_result_json_do_not_back_a_pass(self):
        # sweep N01: the broken rule's results and trace_checks deleted. The flow declares trace rules, so the
        # gate still refuses the pass.
        out, receipt = self.run_flow('search,delete_all')
        self.assertEqual(out.returncode, 1, out.stderr)
        receipt['assertions'] = [a for a in receipt['assertions'] if a.get('source') != 'runner']
        receipt.pop('trace_checks')
        receipt['status'] = 'pass'
        (self.root / self.flow()['last_run']['result']).write_text(json.dumps(receipt))
        registry_path = self.root / '.clickthrough/flows.yaml'
        registry = yaml.safe_load(registry_path.read_text())
        registry['flows'][0]['status'] = 'pass'
        registry_path.write_text(yaml.safe_dump(registry, sort_keys=False))
        self.assertEqual(trace_rules_outcome(self.root, self.flow(), receipt),
                         'the receipt has no passing runner trace-rule results')

    def test_runner_trace_results_dropped_from_result_json_are_invalid_in_history(self):
        # sweep N01: as above, but recorded_assertions_problem and ct-history must refuse it too, not only the gate.
        out, receipt = self.run_flow('search,delete_all')
        self.assertEqual(out.returncode, 1, out.stderr)
        receipt['assertions'] = [a for a in receipt['assertions'] if a.get('source') != 'runner']
        receipt.pop('trace_checks')
        receipt['status'] = 'pass'
        result = self.flow()['last_run']['result']
        (self.root / result).write_text(json.dumps(receipt))
        mark_pass(self.root)
        self.assertIn('trace_checks are not the trace rules output.txt records',
                      recorded_assertions_problem(self.root, receipt, result) or '')
        self.assertEqual(history_flow(self.root), (0, 0))

    def test_a_trace_rule_flipped_with_a_forged_rules_hash_is_invalid(self):
        # sweep N01: a bogus rules_sha256 in result.json must not skip the recompute as if the rules had changed.
        out, receipt = self.run_flow('search,delete_all')
        self.assertEqual(out.returncode, 1, out.stderr)
        for a in receipt['assertions']:
            if a.get('source') == 'runner':
                a.update(passed=True, outcome='pass')
        receipt['trace_checks'].update(passed=True, rules_sha256='0' * 64)
        receipt['status'] = 'pass'
        result = self.flow()['last_run']['result']
        (self.root / result).write_text(json.dumps(receipt))
        mark_pass(self.root)
        self.assertIn('trace_checks are not the trace rules output.txt records',
                      recorded_assertions_problem(self.root, receipt, result) or '')
        self.assertEqual(history_flow(self.root), (0, 0))

    def test_trace_results_dropped_after_the_test_rewrote_the_runner_lines_are_invalid(self):
        # sweep N01: the test breaks NO-DELETE and rewrites output.txt's runner lines without the trace line (by
        # seeking its stdout or opening it by path); then the trace results and trace_checks are dropped and the
        # receipt flipped to pass. It must not count as a valid pass in history (nor reach READY after an honest
        # run of the unchanged test).
        from ct_core import RUNNER_END
        for how in ('seek', 'path'):
            with self.subTest(how=how):
                self.setUp()
                test = self.root / 'clickthrough-tests/F1.py'
                test.write_text(rewrite_runner_lines([RUNNER_END], how) + test.read_text())
                out, receipt = self.run_flow('search,delete_all')
                self.assertEqual(out.returncode, 1, out.stderr)
                self.assertEqual(self.errors(), [])  # an honest failure
                receipt['assertions'] = [a for a in receipt['assertions'] if a.get('source') != 'runner'
                                         and 'rewrote' not in str(a.get('observed'))]
                receipt.pop('trace_checks')
                receipt['status'] = 'pass'
                result = self.flow()['last_run']['result']
                (self.root / result).write_text(json.dumps(receipt))
                mark_pass(self.root)
                self.assertIsNotNone(recorded_assertions_problem(self.root, receipt, result))
                self.assertEqual(history_flow(self.root), (0, 0))

    def test_a_trace_rule_result_appended_to_a_pass_is_invalid(self):
        out, receipt = self.run_flow('search')
        self.assertEqual(out.returncode, 0, out.stderr)
        receipt['assertions'].append(dict(receipt['assertions'][-1]))
        receipt['trace_checks']['rules_checked'] += 1
        (self.root / self.flow()['last_run']['result']).write_text(json.dumps(receipt))
        errors = self.errors()
        self.assertTrue(any('runner trace-rule results are not what the rules' in e for e in errors), errors)

    def forge_trace_pass(self, receipt):
        for a in receipt['assertions']:
            if a.get('source') == 'runner':
                a.update(passed=True, outcome='pass')
        receipt['trace_checks']['passed'] = True
        receipt['status'] = 'pass'
        result = self.flow()['last_run']['result']
        (self.root / result).write_text(json.dumps(receipt))
        mark_pass(self.root)
        return result

    def test_a_trace_rule_flipped_stays_invalid_after_the_rules_file_changes(self):
        # sweep N01: a no-op edit (or deletion) of the rules file must not skip the recompute and let the forged
        # failure count as a valid pass in history; the runner's kept copy of the rules is recomputed from.
        for change in ('touch', 'delete'):
            with self.subTest(change=change):
                self.setUp()
                out, receipt = self.run_flow('search,delete_all')
                self.assertEqual(out.returncode, 1, out.stderr)
                result = self.forge_trace_pass(receipt)
                rules = self.root / 'trace-rules/F1.yaml'
                if change == 'touch':
                    rules.write_text(rules.read_text() + '# reviewed\n')
                else:
                    rules.unlink()
                self.assertIn('runner trace-rule results are not what the rules',
                              recorded_assertions_problem(self.root, receipt, result) or '')
                self.assertEqual(history_flow(self.root), (0, 0))

    def test_ct_run_keeps_the_rules_it_checked_hashed_with_the_receipt(self):
        out, receipt = self.run_flow('search')
        self.assertEqual(out.returncode, 0, out.stderr)
        folder = os.path.dirname(self.flow()['last_run']['result'])
        copy = os.path.join(folder, TRACE_RULES_COPY)
        self.assertEqual((self.root / copy).read_bytes(), (self.root / 'trace-rules/F1.yaml').read_bytes())
        self.assertIn(copy, [a['path'] for a in receipt['artifacts']])

    def test_a_forged_trace_pass_with_nothing_to_recompute_from_is_invalid(self):
        # sweep N01: with the kept copy gone (and unlisted) and the project's rules changed, a passing trace result
        # is not taken on result.json's word.
        out, receipt = self.run_flow('search,delete_all')
        self.assertEqual(out.returncode, 1, out.stderr)
        folder = os.path.dirname(self.flow()['last_run']['result'])
        (self.root / folder / TRACE_RULES_COPY).unlink()
        receipt['artifacts'] = [a for a in receipt['artifacts'] if not a['path'].endswith(TRACE_RULES_COPY)]
        result = self.forge_trace_pass(receipt)
        rules = self.root / 'trace-rules/F1.yaml'
        rules.write_text(rules.read_text() + '# reviewed\n')
        self.assertIn('runner trace-rule results cannot be recomputed',
                      recorded_assertions_problem(self.root, receipt, result) or '')
        self.assertEqual(history_flow(self.root), (0, 0))

    def test_honest_trace_receipts_stay_valid_after_the_rules_file_changes(self):
        for calls, passes in (('search', 1), ('search,delete_all', 0)):
            with self.subTest(calls=calls):
                self.setUp()
                self.run_flow(calls)
                rules = self.root / 'trace-rules/F1.yaml'
                rules.write_text(rules.read_text() + '# reviewed\n')
                self.assertEqual(history_flow(self.root), (1, passes))

    def test_the_rules_copy_name_is_reserved(self):
        self.assertIn(TRACE_RULES_COPY, trace_rules_problem(
            {'id': 'F1', 'trace_rules': {'rules': 'r.yaml', 'file': TRACE_RULES_COPY}}) or '')


if __name__ == '__main__':
    unittest.main()
