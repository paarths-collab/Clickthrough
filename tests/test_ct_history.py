"""ct-history.py: per-flow stability history, bug-fix verification and the pruning-proof ledger."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import atomic_json, hash_artifacts  # noqa: E402

HISTORY = str(ROOT / 'scripts/ct-history.py')
BASE = datetime(2030, 1, 1, tzinfo=timezone.utc)
FIX_COMMIT = 'f' * 40


class Fixture:
    """A project directory with fabricated receipts: same file layout and fields the runner writes."""

    def __init__(self, base):
        self.root = Path(base) / 'project'
        (self.root / '.clickthrough/runs').mkdir(parents=True)
        self.counter = 0

    def receipt(self, run, flow, status, product='P1', test='T1', minute=0, source='executed',
                commit='c' * 40, attempt=None, observed='observed text'):
        self.counter += 1
        attempt = attempt or f'a{self.counter:03d}'
        run_dir = self.root / '.clickthrough/runs' / run
        directory = run_dir / 'evidence' / attempt
        directory.mkdir(parents=True)
        atomic_json(run_dir / 'run.json', {'version': 1, 'run_id': run, 'product_sha256': product})
        (directory / 'output.txt').write_text('output ' + attempt)
        files = {str((directory / 'output.txt').relative_to(self.root))}
        passed = status == 'pass'
        receipt = {'version': 1, 'evidence_source': source, 'flow_id': flow, 'run_id': run, 'commit': commit,
                   'product_sha256': product, 'flow_sha256': 'x', 'status': status,
                   'recorded_at': (BASE + timedelta(minutes=minute)).isoformat(),
                   'environment': {'target': 'local', 'description': 'fixture'},
                   'assertions': [{'expected': 'it works', 'observed': observed, 'passed': passed}]}
        if source == 'executed':
            receipt.update(test_file='clickthrough-tests/F.py', test_sha256=test, command=['true'],
                           exit_code=0 if passed else 1)
        else:
            receipt['steps'] = [{'do': 'open the page', 'saw': 'the page'}]
            if passed:
                (directory / 'shot.png').write_bytes(b'\x89PNG\r\n\x1a\n' + b'fixture')
                files.add(str((directory / 'shot.png').relative_to(self.root)))
        receipt['artifacts'] = hash_artifacts(self.root, files)
        atomic_json(directory / 'result.json', receipt)
        return directory

    def write(self, name, data):
        (self.root / '.clickthrough' / name).write_text(yaml.safe_dump(data))

    def bugs(self, *bugs):
        self.write('bugs.yaml', {'version': 1, 'bugs': list(bugs)})

    def run(self, *args):
        out = subprocess.run([sys.executable, HISTORY, '--project', str(self.root), *args], text=True, capture_output=True)
        try:
            return out, json.loads(out.stdout)
        except ValueError:
            return out, None

    def tree(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in sorted(self.root.rglob('*')) if p.is_file()}


class HistoryTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fx = Fixture(tmp.name)

    def flow(self, flow_id='F1', *extra):
        out, data = self.fx.run('flows', '--json', '--flow', flow_id, *extra)
        self.assertEqual(out.returncode, 0, out.stderr)
        return data['flows'][0]


class FlowHistoryTest(HistoryTestCase):
    def test_three_executed_passes_are_a_stable_pass(self):
        for i in range(3):
            self.fx.receipt(f'r{i}', 'F1', 'pass', minute=i)
        flow = self.flow()
        self.assertEqual(flow['stability']['label'], 'stable_pass')
        self.assertEqual((flow['valid_receipts'], flow['passes'], flow['fails']), (3, 3, 0))
        self.assertEqual(flow['streak']['length'], 3)
        self.assertEqual(flow['streak']['executed'], 3)
        self.assertEqual([r['run_id'] for r in flow['receipts']], ['r0', 'r1', 'r2'])

    def test_receipts_are_ordered_by_time_not_by_run_name(self):
        self.fx.receipt('z-early', 'F1', 'fail', minute=0)
        self.fx.receipt('a-late', 'F1', 'pass', minute=5)
        flow = self.flow()
        self.assertEqual([r['run_id'] for r in flow['receipts']], ['z-early', 'a-late'])
        self.assertEqual(flow['transitions'][0]['kind'], 'fail_to_pass')

    def test_one_pass_is_not_called_stable(self):
        self.fx.receipt('r0', 'F1', 'pass')
        self.assertEqual(self.flow()['stability']['label'], 'passing_thin_history')

    def test_a_pass_then_fail_on_the_same_product_and_test_is_flaky(self):
        self.fx.receipt('r0', 'F1', 'pass', minute=0)
        self.fx.receipt('r1', 'F1', 'fail', minute=1)
        self.fx.receipt('r2', 'F1', 'pass', minute=2)
        flow = self.flow()
        self.assertEqual(flow['stability']['label'], 'flaky')
        self.assertEqual([t['verdict'] for t in flow['transitions']], ['flaky', 'flaky'])
        self.assertTrue(all(t['same_product_and_test'] for t in flow['transitions']))
        self.assertEqual((flow['flaky_groups'][0]['passes'], flow['flaky_groups'][0]['fails']), (2, 1))
        out, _ = self.fx.run('flows')
        self.assertIn('FLAKY', out.stdout)

    def test_a_flip_with_a_changed_product_is_a_change_not_flakiness(self):
        self.fx.receipt('r0', 'F1', 'pass', product='P1', minute=0)
        self.fx.receipt('r1', 'F1', 'fail', product='P2', minute=1)
        flow = self.flow()
        self.assertEqual(flow['transitions'][0]['verdict'], 'changed')
        self.assertEqual(flow['transitions'][0]['changed'], ['product'])
        self.assertEqual(flow['flaky_groups'], [])
        self.assertEqual(flow['stability']['label'], 'failing')

    def test_a_flip_with_a_changed_test_is_a_change(self):
        self.fx.receipt('r0', 'F1', 'pass', test='T1', minute=0)
        self.fx.receipt('r1', 'F1', 'fail', test='T2', minute=1)
        t = self.flow()['transitions'][0]
        self.assertEqual((t['verdict'], t['changed']), ('changed', ['test']))

    def test_flakiness_in_an_older_state_is_remembered_but_not_current(self):
        self.fx.receipt('r0', 'F1', 'pass', product='P1', minute=0)
        self.fx.receipt('r1', 'F1', 'fail', product='P1', minute=1)
        self.fx.receipt('r2', 'F1', 'pass', product='P2', minute=2)
        flow = self.flow()
        self.assertEqual(flow['stability']['label'], 'was_flaky')
        out, _ = self.fx.run('flows', '--fail-on', 'flaky')
        self.assertEqual(out.returncode, 0)

    def test_fail_on_flaky_exits_3_only_when_flaky(self):
        self.fx.receipt('r0', 'F1', 'pass', minute=0)
        self.fx.receipt('r1', 'F1', 'fail', minute=1)
        out, data = self.fx.run('flows', '--json', '--fail-on', 'flaky')
        self.assertEqual(out.returncode, 3)
        self.assertEqual(data['fail_on']['present'], ['F1'])
        self.assertEqual(self.fx.run('flows')[0].returncode, 0)

    def test_agent_reported_passes_are_never_a_stable_pass(self):
        for i in range(4):
            self.fx.receipt(f'r{i}', 'F1', 'pass', source='agent_reported', minute=i)
        flow = self.flow()
        self.assertEqual(flow['stability']['label'], 'passing_agent_reported_only')
        self.assertEqual((flow['streak']['executed'], flow['streak']['agent_reported']), (0, 4))
        self.assertIsNone(flow['receipts'][0]['test_sha256'])

    def test_switching_between_agent_and_runner_is_not_called_flaky(self):
        self.fx.receipt('r0', 'F1', 'pass', source='agent_reported', minute=0)
        self.fx.receipt('r1', 'F1', 'fail', source='executed', minute=1)
        t = self.flow()['transitions'][0]
        self.assertEqual(t['verdict'], 'changed')
        self.assertIn('evidence_source', t['changed'])

    def test_a_failing_streak_of_three_is_stable_fail(self):
        for i in range(3):
            self.fx.receipt(f'r{i}', 'F1', 'fail', minute=i)
        self.assertEqual(self.flow()['stability']['label'], 'stable_fail')


class InvalidReceiptTest(HistoryTestCase):
    def test_an_altered_artifact_makes_the_receipt_invalid_and_uncounted(self):
        self.fx.receipt('r0', 'F1', 'pass', minute=0)
        self.fx.receipt('r1', 'F1', 'pass', minute=1)
        bad = self.fx.receipt('r2', 'F1', 'pass', minute=2)
        (bad / 'output.txt').write_text('edited afterwards')
        flow = self.flow()
        self.assertEqual(flow['valid_receipts'], 2)
        self.assertEqual(flow['passes'], 2)
        self.assertEqual(flow['stability']['label'], 'passing_thin_history')
        self.assertEqual(len(flow['invalid_receipts']), 1)
        self.assertIn('artifact changed', flow['invalid_receipts'][0]['problems'][0])
        out, _ = self.fx.run('flows')
        self.assertIn('INVALID, not counted', out.stdout)

    def test_an_unreadable_receipt_is_listed_and_not_attributed(self):
        self.fx.receipt('r0', 'F1', 'pass')
        broken = self.fx.root / '.clickthrough/runs/r9/evidence/x'
        broken.mkdir(parents=True)
        (broken / 'result.json').write_text('{not json')
        out, data = self.fx.run('flows', '--json')
        self.assertEqual(out.returncode, 0)
        self.assertEqual(len(data['unattributed_invalid_receipts']), 1)
        self.assertIn('unreadable', data['unattributed_invalid_receipts'][0]['problems'][0])
        self.assertEqual(data['flows'][0]['valid_receipts'], 1)

    def test_a_flow_with_only_invalid_receipts_has_no_pass(self):
        bad = self.fx.receipt('r0', 'F1', 'pass')
        (bad / 'output.txt').write_text('edited')
        flow = self.flow()
        self.assertEqual(flow['stability']['label'], 'no_valid_receipts')
        self.assertEqual(flow['passes'], 0)

    def test_a_pass_that_claims_failed_assertions_is_invalid(self):
        path = self.fx.receipt('r0', 'F1', 'pass') / 'result.json'
        data = json.loads(path.read_text())
        data['assertions'][0]['passed'] = False
        path.write_text(json.dumps(data))
        flow = self.flow()
        self.assertEqual(flow['valid_receipts'], 0)
        self.assertIn('failed assertion', flow['invalid_receipts'][0]['problems'][0])

    def test_an_agent_reported_pass_without_a_capture_is_invalid(self):
        directory = self.fx.receipt('r0', 'F1', 'pass', source='agent_reported')
        path = directory / 'result.json'
        data = json.loads(path.read_text())
        data['artifacts'] = [a for a in data['artifacts'] if not a['path'].endswith('.png')]
        path.write_text(json.dumps(data))
        self.assertEqual(self.flow()['valid_receipts'], 0)

    def test_a_receipt_that_disagrees_with_its_run_is_invalid(self):
        directory = self.fx.receipt('r0', 'F1', 'pass', product='P1')
        run_json = self.fx.root / '.clickthrough/runs/r0/run.json'
        atomic_json(run_json, {'version': 1, 'run_id': 'r0', 'product_sha256': 'OTHER'})
        flow = self.flow()
        self.assertEqual(flow['valid_receipts'], 0)
        self.assertIn('run.json', flow['invalid_receipts'][0]['problems'][0])
        self.assertTrue(directory.exists())

    def test_old_receipts_are_valid_history_even_though_the_product_moved_on(self):
        # The readiness gate calls these stale; history must still count them.
        self.fx.receipt('r0', 'F1', 'pass', product='OLD')
        self.assertEqual(self.flow()['valid_receipts'], 1)


class BugFixTest(HistoryTestCase):
    def bug(self, **fields):
        self.fx.bugs({'id': 'B1', 'title': 't', 'severity': 'high', 'status': 'fixed', 'flows': ['F1'],
                      'fixed_in': {'commit': FIX_COMMIT, 'run': 'fix'}, **fields})
        out, data = self.fx.run('bugs', '--json')
        self.assertEqual(out.returncode, 0, out.stderr)
        return data

    def test_fail_then_pass_on_a_changed_product_is_a_verified_fix(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('fix', 'F1', 'pass', product='P2', minute=10)
        data = self.bug()
        self.assertEqual(data['bugs'][0]['verdict'], 'fix_verified')
        result = data['bugs'][0]['flows']['F1']
        self.assertEqual(result['failing_before_fix']['run_id'], 'found')
        self.assertEqual(result['passing_after_fix']['run_id'], 'fix')
        out, _ = self.fx.run('bugs')
        self.assertIn('fix verified', out.stdout)

    def test_no_failing_run_before_the_fix(self):
        self.fx.receipt('fix', 'F1', 'pass', product='P2', minute=10)
        self.assertEqual(self.bug()['bugs'][0]['verdict'], 'no_failing_run_before_fix')

    def test_no_passing_run_after_the_fix(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('fix', 'F1', 'fail', product='P2', minute=10)
        self.assertEqual(self.bug()['bugs'][0]['verdict'], 'no_passing_run_after_fix')

    def test_a_later_failure_is_a_regression(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('fix', 'F1', 'pass', product='P2', minute=10)
        self.fx.receipt('later', 'F1', 'fail', product='P3', minute=20)
        data = self.bug()
        self.assertEqual(data['bugs'][0]['verdict'], 'regressed')
        self.assertFalse(data['bugs'][0]['flows']['F1']['failing_after_pass']['same_fingerprint_as_pass'])
        out, _ = self.fx.run('bugs', '--fail-on', 'regressed,flaky')
        self.assertEqual(out.returncode, 3)
        self.assertEqual(self.fx.run('bugs')[0].returncode, 0)

    def test_a_later_failure_on_the_same_fingerprint_is_flagged_as_possibly_flaky(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('fix', 'F1', 'pass', product='P2', minute=10)
        self.fx.receipt('later', 'F1', 'fail', product='P2', minute=20)
        result = self.bug()['bugs'][0]['flows']['F1']
        self.assertTrue(result['failing_after_pass']['same_fingerprint_as_pass'])

    def test_a_pass_on_the_failing_fingerprint_does_not_prove_a_fix(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('fix', 'F1', 'pass', product='P1', minute=10)
        self.assertEqual(self.bug()['bugs'][0]['verdict'], 'fix_unproven_same_fingerprint')

    def test_a_fix_run_with_no_receipt_for_the_flow_is_not_on_record(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('elsewhere', 'F1', 'pass', product='P2', minute=10)
        self.assertEqual(self.bug()['bugs'][0]['verdict'], 'fix_not_on_record')

    def test_the_fix_commit_locates_the_fix_when_the_run_is_gone(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('other', 'F1', 'pass', product='P2', minute=10, commit=FIX_COMMIT)
        self.assertEqual(self.bug()['bugs'][0]['verdict'], 'fix_verified')

    def test_a_bare_commit_string_in_fixed_in_is_understood(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('other', 'F1', 'pass', product='P2', minute=10, commit=FIX_COMMIT)
        data = self.bug(fixed_in=FIX_COMMIT[:12])
        self.assertEqual(data['bugs'][0]['verdict'], 'fix_verified')

    def test_failures_in_the_fix_run_itself_are_not_before_the_fix(self):
        self.fx.receipt('fix', 'F1', 'fail', product='P2', minute=10)
        self.fx.receipt('fix', 'F1', 'pass', product='P2', minute=11)
        self.assertEqual(self.bug()['bugs'][0]['verdict'], 'no_failing_run_before_fix')

    def test_a_bug_naming_several_flows_reports_the_worst(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('fix', 'F1', 'pass', product='P2', minute=10)
        self.fx.receipt('found', 'F2', 'fail', product='P1', minute=0)
        self.fx.receipt('fix', 'F2', 'fail', product='P2', minute=10)
        data = self.bug(flows=['F1', 'F2'])
        self.assertEqual(data['bugs'][0]['verdict'], 'no_passing_run_after_fix')
        self.assertEqual(data['bugs'][0]['flows']['F1']['verdict'], 'fix_verified')

    def test_bugs_without_flows_or_fixed_in_are_listed_as_not_assessable(self):
        self.fx.bugs({'id': 'B1', 'status': 'open', 'flows': ['F1'], 'fixed_in': None},
                     {'id': 'B2', 'status': 'fixed', 'flows': [], 'fixed_in': {'run': 'r', 'commit': 'abc'}})
        out, data = self.fx.run('bugs', '--json')
        self.assertEqual(out.returncode, 0)
        self.assertEqual(data['bugs'], [])
        self.assertIn('fixed_in', data['not_assessable'][0]['missing'][0])
        self.assertIn('flows', data['not_assessable'][1]['missing'][0])
        text, _ = self.fx.run('bugs')
        self.assertIn('not assessed', text.stdout)

    def test_agent_reported_receipts_alone_never_verify_a_fix(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0, source='agent_reported')
        self.fx.receipt('fix', 'F1', 'pass', product='P2', minute=10, source='agent_reported')
        data = self.bug()
        self.assertEqual(data['bugs'][0]['verdict'], 'fix_agent_reported_only')
        out, _ = self.fx.run('bugs')
        self.assertNotIn('fix verified', out.stdout)
        self.assertIn('only agent-reported', out.stdout)

    def test_an_agent_reported_pass_after_an_executed_fail_is_not_verified(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('fix', 'F1', 'pass', product='P2', minute=10, source='agent_reported')
        self.assertEqual(self.bug()['bugs'][0]['verdict'], 'fix_agent_reported_only')

    def test_executed_receipts_verify_even_when_agent_reports_are_mixed_in(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=1, source='agent_reported')
        self.fx.receipt('fix', 'F1', 'pass', product='P2', minute=10, source='agent_reported')
        self.fx.receipt('fix', 'F1', 'pass', product='P2', minute=11)
        result = self.bug()['bugs'][0]['flows']['F1']
        self.assertEqual(result['verdict'], 'fix_verified')
        self.assertEqual(result['failing_before_fix']['evidence_source'], 'executed')
        self.assertEqual(result['passing_after_fix']['evidence_source'], 'executed')

    def test_a_failure_on_the_fixed_product_before_the_pass_is_unstable_not_verified(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('fix', 'F1', 'fail', product='P2', minute=10)
        self.fx.receipt('again', 'F1', 'fail', product='P2', minute=11)
        self.fx.receipt('again2', 'F1', 'pass', product='P2', minute=12)
        data = self.bug()
        self.assertEqual(data['bugs'][0]['verdict'], 'fixed_but_unstable')
        self.assertEqual(data['bugs'][0]['flows']['F1']['failing_on_fixed_product']['run_id'], 'fix')
        self.assertEqual(self.flow()['stability']['label'], 'flaky')
        out, _ = self.fx.run('bugs')
        self.assertIn('unstable', out.stdout)
        self.assertNotIn('fix verified', out.stdout)

    def test_an_agent_reported_pass_needs_a_real_capture_under_its_run(self):
        directory = self.fx.receipt('r0', 'F1', 'pass', source='agent_reported')
        self.assertEqual(self.flow()['valid_receipts'], 1)
        # A renamed text file is not an image, whatever its suffix.
        (directory / 'shot.png').write_bytes(b'just a note')
        path = directory / 'result.json'
        data = json.loads(path.read_text())
        data['artifacts'] = hash_artifacts(self.fx.root, [a['path'] for a in data['artifacts']])
        path.write_text(json.dumps(data))
        flow = self.flow()
        self.assertEqual(flow['valid_receipts'], 0)
        self.assertIn('no capture', '; '.join(flow['invalid_receipts'][0]['problems']))
        # A real image saved outside the run folder does not count either.
        elsewhere = self.fx.root / 'shots'
        elsewhere.mkdir()
        (elsewhere / 'shot.png').write_bytes(b'\x89PNG\r\n\x1a\n' + b'fixture')
        data['artifacts'] = hash_artifacts(self.fx.root, [a['path'] for a in data['artifacts']
                                                           if not a['path'].endswith('.png')] + ['shots/shot.png'])
        path.write_text(json.dumps(data))
        self.assertEqual(self.flow()['valid_receipts'], 0)

    def test_invalid_receipts_cannot_prove_a_fix(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        bad = self.fx.receipt('fix', 'F1', 'pass', product='P2', minute=10)
        (bad / 'output.txt').write_text('edited')
        self.assertEqual(self.bug()['bugs'][0]['verdict'], 'fix_not_on_record')


class LedgerTest(HistoryTestCase):
    def ledger(self):
        path = self.fx.root / '.clickthrough/history.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_snapshot_is_idempotent(self):
        self.fx.receipt('r0', 'F1', 'pass', minute=0)
        self.fx.receipt('r1', 'F1', 'fail', minute=1)
        out, data = self.fx.run('snapshot', '--json')
        self.assertEqual((out.returncode, data['appended']), (0, 2))
        before = (self.fx.root / '.clickthrough/history.jsonl').read_bytes()
        out, data = self.fx.run('snapshot', '--json')
        self.assertEqual((out.returncode, data['appended'], data['already_in_ledger']), (0, 0, 2))
        self.assertEqual((self.fx.root / '.clickthrough/history.jsonl').read_bytes(), before)
        self.fx.receipt('r2', 'F1', 'pass', minute=2)
        self.assertEqual(self.fx.run('snapshot', '--json')[1]['appended'], 1)
        self.assertEqual(len(self.ledger()), 3)

    def test_ledger_holds_only_ids_and_listed_fields_never_free_text(self):
        self.fx.receipt('r0', 'F1', 'pass', observed='SECRET-FREE-TEXT-MARKER')
        self.fx.run('snapshot')
        text = (self.fx.root / '.clickthrough/history.jsonl').read_text()
        self.assertNotIn('SECRET-FREE-TEXT-MARKER', text)
        self.assertNotIn('it works', text)
        self.assertNotIn('output.txt', text)
        record = self.ledger()[0]
        self.assertEqual(set(record), {'v', 'key', 'flow_id', 'run_id', 'attempt', 'recorded_at', 'status', 'product_sha256',
                                       'test_sha256', 'evidence_source', 'commit', 'snapshot_at'})

    def test_snapshot_never_records_invalid_receipts(self):
        bad = self.fx.receipt('r0', 'F1', 'pass')
        (bad / 'output.txt').write_text('edited')
        out, data = self.fx.run('snapshot', '--json')
        self.assertEqual((data['appended'], data['invalid_receipts_skipped']), (0, 1))

    def test_history_survives_pruning_and_says_so(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('fix', 'F1', 'pass', product='P2', minute=10)
        self.fx.run('snapshot')
        shutil.rmtree(self.fx.root / '.clickthrough/runs/found')
        flow = self.flow()
        self.assertEqual(flow['valid_receipts'], 2)
        self.assertEqual(flow['ledger_only_receipts'], 1)
        self.assertEqual([r['source'] for r in flow['receipts']], ['ledger', 'both'])
        self.fx.bugs({'id': 'B1', 'status': 'fixed', 'flows': ['F1'], 'fixed_in': {'run': 'fix', 'commit': FIX_COMMIT}})
        out, data = self.fx.run('bugs', '--json')
        self.assertEqual(data['bugs'][0]['verdict'], 'fix_verified')
        self.assertTrue(data['bugs'][0]['flows']['F1']['uses_ledger_only_facts'])
        text, _ = self.fx.run('flows')
        self.assertIn('ledger only', text.stdout)

    def test_without_a_snapshot_pruned_history_is_gone(self):
        self.fx.receipt('found', 'F1', 'fail', product='P1', minute=0)
        self.fx.receipt('fix', 'F1', 'pass', product='P2', minute=10)
        shutil.rmtree(self.fx.root / '.clickthrough/runs/found')
        self.fx.bugs({'id': 'B1', 'status': 'fixed', 'flows': ['F1'], 'fixed_in': {'run': 'fix'}})
        self.assertEqual(self.fx.run('bugs', '--json')[1]['bugs'][0]['verdict'], 'no_failing_run_before_fix')

    def test_a_receipt_that_turns_invalid_is_not_revived_by_the_ledger(self):
        directory = self.fx.receipt('r0', 'F1', 'pass')
        self.fx.run('snapshot')
        (directory / 'output.txt').write_text('edited afterwards')
        flow = self.flow()
        self.assertEqual(flow['valid_receipts'], 0)
        self.assertTrue(flow['invalid_receipts'][0]['ledger_has_earlier_record'])

    def test_bad_ledger_lines_are_reported_and_ignored(self):
        self.fx.receipt('r0', 'F1', 'pass')
        self.fx.run('snapshot')
        with open(self.fx.root / '.clickthrough/history.jsonl', 'a') as f:
            f.write('garbage\n{"key": "x"}\n')
        out, data = self.fx.run('flows', '--json')
        self.assertEqual(out.returncode, 0)
        self.assertEqual(len(data['ledger_problems']), 2)
        self.assertEqual(data['flows'][0]['valid_receipts'], 1)
        self.assertEqual(self.fx.run('snapshot', '--json')[1]['appended'], 0)

    def test_a_ledger_that_disagrees_with_the_receipt_is_flagged_and_never_overwritten(self):
        self.fx.receipt('r0', 'F1', 'fail')
        self.fx.run('snapshot')
        path = self.fx.root / '.clickthrough/history.jsonl'
        record = json.loads(path.read_text())
        record['status'] = 'pass'
        path.write_text(json.dumps(record) + '\n')
        out, data = self.fx.run('flows', '--json')
        self.assertEqual(len(data['ledger_conflicts']), 1)
        self.assertEqual(data['flows'][0]['receipts'][0]['status'], 'fail')
        before = path.read_bytes()
        out, data = self.fx.run('snapshot', '--json')
        self.assertEqual(len(data['conflicts_not_overwritten']), 1)
        self.assertEqual(path.read_bytes(), before)

    def test_a_missing_final_newline_does_not_corrupt_the_next_record(self):
        self.fx.receipt('r0', 'F1', 'pass', minute=0)
        self.fx.run('snapshot')
        path = self.fx.root / '.clickthrough/history.jsonl'
        path.write_text(path.read_text().rstrip('\n'))
        self.fx.receipt('r1', 'F1', 'pass', minute=1)
        self.fx.run('snapshot')
        self.assertEqual(len(self.ledger()), 2)

    def test_a_symlinked_ledger_is_refused(self):
        self.fx.receipt('r0', 'F1', 'pass')
        target = self.fx.root.parent / 'elsewhere.jsonl'
        target.write_text('')
        os.symlink(target, self.fx.root / '.clickthrough/history.jsonl')
        out, _ = self.fx.run('snapshot')
        self.assertEqual(out.returncode, 1)
        self.assertEqual(target.read_text(), '')


class ReadOnlyAndInputTest(HistoryTestCase):
    def test_flows_and_bugs_change_nothing(self):
        self.fx.receipt('r0', 'F1', 'fail', minute=0)
        self.fx.receipt('r1', 'F1', 'pass', product='P2', minute=1)
        self.fx.bugs({'id': 'B1', 'status': 'fixed', 'flows': ['F1'], 'fixed_in': {'run': 'r1'}})
        before = self.fx.tree()
        for args in (('flows',), ('flows', '--json'), ('bugs',), ('bugs', '--json', '--fail-on', 'regressed')):
            self.assertEqual(self.fx.run(*args)[0].returncode, 0)
        self.assertEqual(self.fx.tree(), before)
        self.assertFalse((self.fx.root / '.clickthrough/history.jsonl').exists())

    def test_flows_lists_registered_flows_with_no_receipts(self):
        self.fx.write('flows.yaml', {'version': 2, 'flows': [{'id': 'F1'}, {'id': 'F2'}]})
        self.fx.receipt('r0', 'F1', 'pass')
        out, data = self.fx.run('flows', '--json')
        by_id = {f['flow_id']: f for f in data['flows']}
        self.assertEqual(by_id['F2']['stability']['label'], 'no_valid_receipts')
        self.assertTrue(by_id['F1']['registered'])

    def test_exit_1_for_invalid_input(self):
        out = subprocess.run([sys.executable, HISTORY, '--project', str(self.fx.root.parent / 'nowhere'), 'flows'],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 1)
        self.assertEqual(self.fx.run('flows', '--flow', 'NOPE')[0].returncode, 1)
        self.assertEqual(self.fx.run('flows', '--fail-on', 'bogus')[0].returncode, 1)
        self.assertEqual(self.fx.run('bugs')[0].returncode, 1)  # no bugs.yaml
        (self.fx.root / '.clickthrough/bugs.yaml').write_text('bugs: [unclosed')
        self.assertEqual(self.fx.run('bugs')[0].returncode, 1)
        (self.fx.root / '.clickthrough/bugs.yaml').write_text('bug: []\n')
        self.assertEqual(self.fx.run('bugs')[0].returncode, 1)
        self.assertEqual(self.fx.run('nonsense')[0].returncode, 1)

    def test_symlinked_run_folders_are_not_followed(self):
        outside = self.fx.root.parent / 'outside'
        shutil.copytree(self.fx.receipt('r0', 'F1', 'pass').parent.parent, outside)
        shutil.rmtree(self.fx.root / '.clickthrough/runs/r0')
        os.symlink(outside, self.fx.root / '.clickthrough/runs/r0')
        out, data = self.fx.run('flows', '--json')
        self.assertEqual(data['flows'], [])


class RealReceiptTest(unittest.TestCase):
    """Receipts written by the real runner and recorder must pass this tool's validation."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'product'
        self.outside = Path(tmp.name) / 'outside'
        for path in (self.root / 'clickthrough-tests', self.root / '.clickthrough', self.outside):
            path.mkdir(parents=True)
        (self.root / 'value.txt').write_text('correct')
        (self.root / 'clickthrough-tests/F1.py').write_text('# registered test\n')
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump({
            'version': 2, 'run': {'boot': 'none', 'base_url': 'local-files'},
            'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
            'flows': [{'id': 'F1', 'status': 'untested', 'test_file': 'clickthrough-tests/F1.py'}]}))
        (self.outside / 't.py').write_text(
            "import json, os, sys\n"
            "open(os.environ['CT_ASSERTIONS_FILE'], 'w').write(json.dumps("
            "[{'expected': 'ok', 'observed': 'seen', 'passed': sys.argv[1] == 'pass'}]))\n"
            "sys.exit(0 if sys.argv[1] == 'pass' else 1)\n")
        out = subprocess.run(['bash', str(ROOT / 'scripts/new-run.sh'), '--project', str(self.root), '--mode', 'continue'],
                             text=True, capture_output=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.run_id = Path(out.stdout.strip()).name

    def ct(self, *args):
        return subprocess.run([sys.executable, str(ROOT / 'scripts/ct.py'), '--project', str(self.root), *args],
                              text=True, capture_output=True)

    def test_runner_and_recorder_receipts_are_valid_history(self):
        for outcome in ('fail', 'pass'):
            out = self.ct('run', '--flow', 'F1', '--run-id', self.run_id, '--target', 'local', '--environment', 'fixture',
                          '--', sys.executable, str(self.outside / 't.py'), outcome)
            self.assertIn(out.returncode, (0, 1), out.stderr)
        shot = f'.clickthrough/runs/{self.run_id}/shot.png'
        (self.root / shot).write_bytes(b'\x89PNG\r\n\x1a\n' + b'fixture')
        (self.root / '.clickthrough/obs.json').write_text(json.dumps({
            'tool': 'browser', 'steps': [{'do': 'open', 'saw': 'page'}],
            'assertions': [{'expected': 'ok', 'observed': 'seen', 'passed': True}]}))
        out = self.ct('record', '--flow', 'F1', '--run-id', self.run_id, '--target', 'local', '--environment', 'fixture',
                      '--observations', '.clickthrough/obs.json', '--artifact', shot)
        self.assertEqual(out.returncode, 0, out.stderr)
        out = subprocess.run([sys.executable, HISTORY, '--project', str(self.root), 'flows', '--json'],
                             text=True, capture_output=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        flow = json.loads(out.stdout)['flows'][0]
        self.assertEqual(flow['invalid_receipts'], [])
        self.assertEqual(sorted(r['status'] for r in flow['receipts']), ['fail', 'pass', 'pass'])
        self.assertEqual(sorted(r['evidence_source'] for r in flow['receipts']), ['agent_reported', 'executed', 'executed'])
        self.assertTrue(all(r['product_sha256'] == flow['receipts'][0]['product_sha256'] for r in flow['receipts']))
        self.assertEqual(flow['stability']['label'], 'flaky')  # same product and test, mixed outcomes


if __name__ == '__main__':
    unittest.main()
