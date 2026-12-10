"""Tests for scripts/ct-review.py: fresh-session review packets, findings and their states."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parent.parent
REVIEW = ROOT / 'scripts' / 'ct-review.py'
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import digest  # noqa: E402

SECRET = 'sk-plantedsecretvalue0123456789'
REGISTRY = {
    'version': 2,
    'product': {'name': 'Demo', 'purpose': 'Keep a task list', 'intent_sources': ['README.md', 'described by the owner']},
    'personas': [{'id': 'P1', 'name': 'Owner', 'goal': 'Track tasks', 'auth': 'owner@example.com / seeded'}],
    'areas': [{'id': 'A1', 'name': 'Tasks', 'status': 'tested'}, {'id': 'A2', 'name': 'Billing', 'status': 'excluded', 'note': 'not built yet'}],
    'surfaces': [{'id': 'S1', 'area': 'A1', 'type': 'page', 'name': 'Tasks', 'location': '/tasks', 'source': 'both',
                  'personas': ['P1'], 'reach': 'sidebar', 'cases': '.clickthrough/cases/S1.yaml', 'note': 'BUILDER NOTE'}],
    'goals': [{'id': 'G1', 'title': 'Add a task', 'persona': 'P1'}],
    'flows': [{'id': 'F1', 'goal': 'G1', 'route': 'sidebar', 'title': 'Owner adds a task', 'persona': 'P1',
               'priority': 'P0', 'variant': 'normal', 'surfaces': ['S1'], 'start': 'login',
               'steps': [{'do': 'Add a task', 'see': 'Task in list'}], 'persisted': ['tasks row'],
               'test_file': 't/F1.test.js', 'target': 'local', 'status': 'pass', 'finding': 'RESULT FINDING TEXT',
               'last_run': {'commit': 'none', 'run_id': 'r1', 'result': '.clickthrough/runs/r1/evidence/F1/result.json',
                            'evidence': ['.clickthrough/runs/r1/evidence/F1/log.txt']}}],
}


def run(root, *args, check=True):
    out = subprocess.run([sys.executable, str(REVIEW), '--project', str(root), *args], capture_output=True, text=True)
    if check and out.returncode:
        raise AssertionError(out.stdout + out.stderr)
    return out


def packet_text(directory):
    return '\n'.join(p.read_text(errors='replace') for p in Path(directory).rglob('*') if p.is_file())


class ReviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.root = Path(self.tmp.name)
        ct = root / '.clickthrough'
        evidence = ct / 'runs/r1/evidence/F1'
        evidence.mkdir(parents=True)
        (ct / 'cases').mkdir()
        (root / 't').mkdir()
        (root / 't/F1.test.js').write_text('test\n')
        (root / 'README.md').write_text('A task list for small teams.\n')
        (ct / 'flows.yaml').write_text(yaml.safe_dump(REGISTRY))
        (ct / 'cases/S1.yaml').write_text(yaml.safe_dump({'id': 'S1', 'purpose': 'list tasks', 'cases': [
            {'id': 'S1-C1', 'flow': 'F1', 'expectation': 'Task visible after reload', 'status': 'pass'}]}))
        (ct / 'coverage.yaml').write_text(yaml.safe_dump({'version': 1, 'checks': [
            {'id': 'Q01', 'category': 'upgrades', 'status': 'not_applicable', 'reason': 'first release', 'flows': []},
            {'id': 'Q02', 'category': 'devices', 'status': 'pass', 'expected': 'phone viewport works', 'flows': ['F1']}]}))
        (ct / 'bugs.yaml').write_text(yaml.safe_dump({'version': 1, 'bugs': [
            {'id': 'B1', 'title': 'Save button hidden on phone', 'severity': 'medium', 'status': 'open', 'flows': ['F1']}]}))
        (ct / 'runs/r1/run.json').write_text(json.dumps({'version': 1, 'run_id': 'r1'}))
        (ct / 'runs/r1/decisions.md').write_text('# Decision log\nBUILDER NARRATIVE\n')
        (ct / 'runs/CURRENT').write_text('r1\n')
        (evidence / 'log.txt').write_text(f'GET /tasks\nAuthorization: Bearer {SECRET}\nurl?token=abc123def\n200 OK\n')
        (evidence / 'shot.png').write_bytes(b'\x89PNG\r\n\x1a\n' + bytes(range(256)))
        artifacts = [{'path': f'.clickthrough/runs/r1/evidence/F1/{n}', 'sha256': digest(evidence / n)} for n in ('log.txt', 'shot.png')]
        (evidence / 'result.json').write_text(json.dumps({
            'version': 1, 'flow_id': 'F1', 'status': 'pass', 'run_id': 'r1', 'environment': {'target': 'local'},
            'source': 'browser', 'assertions': [{'expected': 'Task in list', 'observed': 'Task in list', 'passed': True,
                                                 'case_ids': ['S1-C1'], 'headers': [{'name': 'Cookie', 'value': 'session=s3cr3tcookie'}]}],
            'artifacts': artifacts}))
        self.runs = ct / 'runs'

    def tearDown(self):
        self.tmp.cleanup()

    def packet(self, kind, name=None, *extra):
        out = self.runs / 'r1/review' / (name or kind)
        run(self.root, 'packet', '--kind', kind, '--out', str(out), *extra)
        return out

    def findings(self, packet, findings, **extra):
        path = self.root / 'findings.json'
        try:
            sha = json.loads((packet / 'manifest.json').read_text())['packet_sha256']
        except (OSError, ValueError, KeyError):
            sha = None
        data = {'harness': 'test-harness', 'model': 'test-model', 'packet_sha256': sha, 'findings': findings, **extra}
        path.write_text(json.dumps({k: v for k, v in data.items() if v is not None}))
        return run(self.root, 'record', '--packet', str(packet), '--findings', str(path), check=False)

    def test_plan_packet_has_no_results_or_builder_notes(self):
        packet = self.packet('plan')
        text = packet_text(packet)
        for leaked in ('result.json', 'assertions', 'RESULT FINDING TEXT', 'BUILDER NOTE', 'BUILDER NARRATIVE',
                       '"status"', 'last_run', 'owner@example.com', 'B1'):
            self.assertNotIn(leaked, text)
        spec = json.loads((packet / 'spec.json').read_text())
        self.assertEqual(spec['coverage'][0], {'id': 'Q01', 'category': 'upgrades', 'flows': [], 'not_applicable': True, 'reason': 'first release'})
        self.assertNotIn('not_applicable', spec['coverage'][1])
        self.assertEqual(spec['case_cards']['S1']['cases'][0]['expectation'], 'Task visible after reload')
        self.assertEqual({'id': 'A2', 'name': 'Billing', 'excluded': True, 'reason': 'not built yet'}, spec['areas'][1])
        self.assertTrue((packet / 'sources/README.md').is_file())
        manifest = json.loads((packet / 'manifest.json').read_text())
        self.assertIn('S1-C1', manifest['ids'])
        self.assertIn('Q01', manifest['ids'])
        self.assertIn('product_sha256', manifest['product'])
        self.assertIn('Which user journeys, roles or failure cases are missing', (packet / 'REVIEW.md').read_text())
        # An empty `examined` never counts, so the instructions never suggest one.
        self.assertNotIn('an empty list when you read only', (packet / 'REVIEW.md').read_text())

    def test_evidence_packet_redacts_and_lists_binaries(self):
        packet = self.packet('evidence')
        text = packet_text(packet)
        for secret in (SECRET, 'abc123def', 's3cr3tcookie'):
            self.assertNotIn(secret, text)
        self.assertNotIn('BUILDER NARRATIVE', text)
        flows = json.loads((packet / 'flows.json').read_text())
        self.assertEqual(flows[0]['receipt']['source'], 'browser')
        self.assertEqual(flows[0]['receipt']['environment'], {'target': 'local'})
        self.assertTrue((packet / 'artifacts/.clickthrough/runs/r1/evidence/F1/log.txt').is_file())
        self.assertFalse((packet / 'artifacts/.clickthrough/runs/r1/evidence/F1/shot.png').exists())
        manifest = json.loads((packet / 'manifest.json').read_text())
        shot = next(a for a in manifest['artifacts'] if a['path'].endswith('shot.png'))
        self.assertFalse(shot['copied'])
        self.assertEqual(shot['sha256'], digest(self.runs / 'r1/evidence/F1/shot.png'))
        self.assertIn('verdict', json.loads((packet / 'checker.json').read_text())['output'])
        self.assertEqual(json.loads((packet / 'bugs.json').read_text())[0]['id'], 'B1')
        self.assertIn('B1', manifest['ids'])
        self.assertIn('S1-C1', manifest['ids'])
        expected = json.loads((packet / 'expectations.json').read_text())
        self.assertEqual(expected['coverage'][1]['status'], 'pass')
        self.assertEqual(expected['case_cards']['S1']['cases'][0]['expectation'], 'Task visible after reload')
        full = self.packet('evidence', 'with-binaries', '--include-binaries')
        self.assertTrue((full / 'artifacts/.clickthrough/runs/r1/evidence/F1/shot.png').is_file())

    def test_record_rejects_unknown_ids_kinds_and_changed_packets(self):
        packet = self.packet('plan')
        out = self.findings(packet, [{'id': 'R1', 'target': 'F999', 'kind': 'missing_journey', 'statement': 'x', 'severity': 'high'}])
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('F999', out.stderr)
        out = self.findings(packet, [{'id': 'R1', 'target': 'F1', 'kind': 'unsupported_pass', 'statement': 'x', 'severity': 'high'}])
        self.assertNotEqual(out.returncode, 0)
        self.assertFalse((self.runs / 'r1/reviews').exists())
        (packet / 'spec.json').write_text('{}')
        out = self.findings(packet, [])
        self.assertIn('packet changed', out.stderr)

    def test_findings_cannot_disappear(self):
        packet = self.packet('plan')
        out = self.findings(packet, [
            {'id': 'R1', 'target': 'G1', 'kind': 'missing_failure_case', 'statement': 'No flow for an empty title', 'severity': 'high'},
            {'id': 'R2', 'target': 'Q01', 'kind': 'weak_not_applicable', 'statement': f'Upgrades matter; key {SECRET}', 'severity': 'low'}])
        self.assertEqual(out.returncode, 0, out.stderr)
        status = json.loads(run(self.root, 'status', '--json').stdout)
        review = status['reviews'][0]
        self.assertIn('cannot prove', status['limit'])
        self.assertEqual([f['state'] for f in review['findings']], ['open', 'open'])
        self.assertNotIn(SECRET, json.dumps(review))
        rid = review['review_id']
        run(self.root, 'resolve', '--finding', f'{rid}:R1', '--change', 'added flow F2 for an empty title')
        run(self.root, 'accept', '--finding', f'{rid}:R2', '--by', 'product owner', '--reason', 'no earlier version exists')
        self.assertNotEqual(run(self.root, 'resolve', '--finding', f'{rid}:R1', '--change', 'again', check=False).returncode, 0)
        self.assertNotEqual(run(self.root, 'accept', '--finding', f'{rid}:R9', '--by', 'x', '--reason', 'y', check=False).returncode, 0)
        self.assertNotEqual(run(self.root, 'resolve', '--finding', f'{rid}:R1', '--change', ' ', check=False).returncode, 0)
        text = run(self.root, 'status').stdout
        self.assertIn('[resolved]', text)
        self.assertIn('added flow F2 for an empty title', text)
        self.assertIn('accepted by product owner: no earlier version exists', text)
        self.assertIn('cannot prove the reviewer ran in a separate session', text)
        review = json.loads(run(self.root, 'status', '--json').stdout)['reviews'][0]
        self.assertEqual([f['state'] for f in review['findings']], ['resolved', 'accepted'])
        self.assertFalse(review['tampered'])
        # A hand edit that drops a finding is reported, not silently accepted.
        path = self.runs / 'r1/reviews' / (rid + '.json')
        record = json.loads(path.read_text())
        record['findings'].pop()
        path.write_text(json.dumps(record))
        self.assertIn('edited outside ct-review', run(self.root, 'status').stdout)

    def test_launch_passes_packet_to_adapter_and_stores_output(self):
        packet = self.packet('evidence')
        adapter = self.root / 'reviewer.py'
        adapter.write_text(
            "import json,os,sys\nr=json.load(sys.stdin)\n"
            "assert r['fresh_session'] is True and r['max_cost_usd']==0.5 and r['timeout_seconds']==60\n"
            "assert os.path.isfile(os.path.join(r['packet'],'manifest.json')) and 'Questions' in r['instructions']\n"
            "assert os.getcwd()==os.path.realpath(r['packet'])\n"
            "print(json.dumps({'harness':'fake','model':'fake-1','cost_usd':0.2,'packet_sha256':r['packet_sha256'],"
            "'findings':[{'id':'E1','target':'F1','kind':'unsupported_pass','statement':'screenshot not in packet','severity':'medium'}]}))\n")
        out = run(self.root, 'launch', '--packet', str(packet), '--reviewer', f'{sys.executable} {adapter}',
                  '--timeout', '60', '--max-cost-usd', '0.5', check=False)
        self.assertEqual(out.returncode, 0, out.stderr)
        review = json.loads(run(self.root, 'status', '--json').stdout)['reviews'][0]
        self.assertEqual(review['reviewer']['model'], 'fake-1')
        self.assertEqual(review['adapter']['command'], f'{sys.executable} {adapter}')
        self.assertEqual(review['adapter']['output']['cost_usd'], 0.2)
        self.assertEqual(review['findings'][0]['target'], 'F1')
        self.assertEqual(review['packet']['sha256'], json.loads((packet / 'manifest.json').read_text())['packet_sha256'])
        out = run(self.root, 'launch', '--packet', str(packet), '--reviewer', f'{sys.executable} {adapter}',
                  '--timeout', '60', '--max-cost-usd', '0.1', check=False)
        self.assertNotEqual(out.returncode, 0)
        self.assertEqual(len(json.loads(run(self.root, 'status', '--json').stdout)['reviews']), 1)
        handoff = run(self.root, 'launch', '--packet', str(packet)).stdout
        self.assertIn('NEW session', handoff)

    def test_refuses_to_write_outside_runs_folder(self):
        for out in (self.root / 'elsewhere', self.runs / '../escape', self.runs):
            result = run(self.root, 'packet', '--kind', 'plan', '--out', str(out), check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('outside the private runs folder', result.stderr)
        self.assertFalse((self.root / 'elsewhere').exists())
        self.assertFalse((self.root / '.clickthrough/escape').exists())
        (self.runs / 'link').symlink_to(self.root)
        result = run(self.root, 'packet', '--kind', 'plan', '--out', str(self.runs / 'link/out'), check=False)
        self.assertNotEqual(result.returncode, 0)


    def set_evidence(self, paths):
        registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        registry['flows'][0]['last_run']['evidence'] = paths
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))

    def snapshot(self, skip):
        return {p: p.read_bytes() for p in self.root.rglob('*')
                if p.is_file() and not p.resolve().is_relative_to(skip.resolve())}

    def test_traversal_in_evidence_paths_never_writes_outside_the_packet(self):
        readme = self.root / 'README.md'
        absolute = str(self.root.resolve()).lstrip('/')
        self.set_evidence(['../' * 40 + absolute + '/README.md',            # resolves to the product's own README
                           't/../../' + self.root.name + '/README.md',       # the same file by a sideways path
                           '.clickthrough/runs/r1/evidence/F1/../F1/log.txt'])
        before = self.snapshot(self.runs / 'r1/review')
        packet = self.packet('evidence')
        self.assertEqual(readme.read_text(), 'A task list for small teams.\n')
        self.assertEqual(self.snapshot(self.runs / 'r1/review'), before)  # nothing outside the packet changed
        self.assertTrue((packet / 'artifacts/README.md').is_file())
        self.assertTrue((packet / 'artifacts/.clickthrough/runs/r1/evidence/F1/log.txt').is_file())
        manifest = json.loads((packet / 'manifest.json').read_text())
        listed = {f['path'] for f in manifest['files']} | {'REVIEW.md', 'manifest.json'}
        on_disk = {p.relative_to(packet).as_posix() for p in packet.rglob('*') if p.is_file()}
        self.assertEqual(on_disk, listed)
        copied = [entry for entry in manifest['artifacts'] if entry.get('copied')]
        self.assertEqual(len(copied), 4, manifest['artifacts'])   # with none copied, the loop checks nothing
        for entry in copied:
            self.assertIn(entry['packet_path'], listed)
        self.assertEqual(self.findings(packet, []).returncode, 0)

    def test_packet_redacts_more_than_core_patterns(self):
        pem = ('-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEAplantedkeybody0123456789\n'
               'QUJDREVGR0hJSktMTU5PUFFSU1RVVldY\n-----END RSA PRIVATE KEY-----')
        planted = {
            'AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMIplantedEXAMPLEKEY': 'wJalrXUtnFEMIplantedEXAMPLEKEY',
            'DATABASE_URL=postgres://admin:hunter2plant@db:5432/app': 'hunter2plant',
            pem: 'plantedkeybody0123456789',
            'Cookie: sid=plantedsessionid42; theme=dark': 'plantedsessionid42',
            'Authorization: Basic cGxhbnRlZDpiYXNpY2F1dGg=': 'cGxhbnRlZDpiYXNpY2F1dGg',
            '{"Authorization": "Basic cGxhbnRlZDpqc29u"}': 'cGxhbnRlZDpqc29u',
            "{'Authorization': 'Basic cGxhbnRlZDpkaWN0'}": 'cGxhbnRlZDpkaWN0',
            '{"cookie": "sid=plantedjsoncookie"}': 'plantedjsoncookie',
            "headers: {'Set-Cookie': 'session=planteddictcookie'}": 'planteddictcookie',
            'sent {\\"Cookie\\": \\"sid=plantedescapedcookie\\"}': 'plantedescapedcookie',
        }
        evidence = self.runs / 'r1/evidence/F1'
        (evidence / 'env.log').write_text('\n'.join(planted) + '\nstill readable line\n')
        (evidence / 'events.jsonl').write_text('\n'.join(json.dumps({'line': k}) for k in planted) + '\n')
        self.set_evidence(['.clickthrough/runs/r1/evidence/F1/env.log', '.clickthrough/runs/r1/evidence/F1/events.jsonl'])
        packet = self.packet('evidence')
        text = packet_text(packet)
        for secret in planted.values():
            self.assertNotIn(secret, text)
        self.assertNotIn('QUJDREVGR0hJSktMTU5PUFFSU1RVVldY', text)
        self.assertIn('still readable line', text)
        self.assertIn('postgres://admin:<redacted>@db', text)

    def test_findings_need_the_packet_hash_and_a_packet_without_extra_files(self):
        packet = self.packet('plan')
        out = self.findings(packet, [], packet_sha256='')
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('packet_sha256', out.stderr)
        (packet / 'sources/extra.md').write_text('added after the packet was built\n')
        out = self.findings(packet, [])
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('not in its manifest', out.stderr)
        (packet / 'sources/extra.md').unlink()
        self.assertEqual(self.findings(packet, []).returncode, 0)
        manifest = json.loads((packet / 'manifest.json').read_text())
        manifest['files'] = [{'no_path': 1}]
        (packet / 'manifest.json').write_text(json.dumps(manifest))
        out = self.findings(packet, [])
        self.assertNotEqual(out.returncode, 0)
        self.assertNotIn('Traceback', out.stderr)

    def test_hand_edits_to_state_or_history_are_reported_and_never_crash_status(self):
        packet = self.packet('plan')
        self.assertEqual(self.findings(packet, [
            {'id': 'R1', 'target': 'G1', 'kind': 'missing_failure_case', 'statement': 'No empty-title flow', 'severity': 'high'},
            {'id': 'R2', 'target': 'G1', 'kind': 'missing_role', 'statement': 'No admin', 'severity': 'low'}]).returncode, 0)
        status = json.loads(run(self.root, 'status', '--json').stdout)
        self.assertIn('keyless', status['integrity'])
        self.assertIn('keyless', run(self.root, 'status').stdout)
        rid = status['reviews'][0]['review_id']
        self.assertFalse(status['reviews'][0]['tampered'])
        path = self.runs / 'r1/reviews' / (rid + '.json')
        clean = path.read_text()
        # open -> resolved by hand, with a plausible history entry
        record = json.loads(clean)
        record['findings'][0]['state'] = 'resolved'
        record['findings'][0]['history'].append({'state': 'resolved', 'at': 'now', 'change': 'trust me'})
        path.write_text(json.dumps(record))
        review = json.loads(run(self.root, 'status', '--json').stdout)['reviews'][0]
        self.assertTrue(review['tampered'])
        self.assertIn('WARNING: tampered', run(self.root, 'status').stdout)
        out = run(self.root, 'resolve', '--finding', f'{rid}:R2', '--change', 'x', check=False)
        self.assertNotEqual(out.returncode, 0)  # resolving would re-seal the edit
        self.assertIn('tampered', out.stderr)
        # a hand-written history entry without `change`
        record = json.loads(clean)
        record['findings'][0]['state'] = 'resolved'
        record['findings'][0]['history'].append({'state': 'resolved', 'at': 'now'})
        path.write_text(json.dumps(record))
        for args in (('status',), ('status', '--json')):
            out = run(self.root, *args, check=False)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('tampered', out.stdout)
        # not even JSON
        path.write_text('{"findings": [')
        out = run(self.root, 'status', check=False)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('invalid or tampered', out.stdout)
        # the untouched record still resolves cleanly
        path.write_text(clean)
        run(self.root, 'resolve', '--finding', f'{rid}:R1', '--change', 'added flow F2')
        self.assertFalse(json.loads(run(self.root, 'status', '--json').stdout)['reviews'][0]['tampered'])


if __name__ == '__main__':
    unittest.main()
