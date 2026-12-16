"""Agent-reported receipts (`ct.py record`) and how the gate keeps them apart from executed ones."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import CATEGORIES, digest, identity

RUNNER = str(ROOT / 'scripts/ct.py')
CHECK = str(ROOT / 'scripts/ct-check.py')
TEST = ("import json, os\nfrom pathlib import Path\nvalue=Path('value.txt').read_text()\n"
        "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected':'saved value is correct',"
        "'observed':value,'passed':value=='correct','case_ids':['S1-C1','G1-C1']}]))\n")


class RecordTest(unittest.TestCase):
    def call(self, root, *args):
        return subprocess.run(list(args), cwd=root, text=True, capture_output=True)

    def project(self, root, test_file=False):
        """One P0 flow, everything else complete, flow untested. Returns the run id."""
        ct = root / '.clickthrough'
        (ct / 'cases').mkdir(parents=True)
        (root / 'value.txt').write_text('correct')
        flow = {'id': 'F1', 'goal': 'G1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal', 'status': 'untested',
                'start': 'shell', 'surfaces': ['S1'], 'steps': [{'do': 'read saved value', 'see': 'correct'}]}
        if test_file:
            (root / 'clickthrough-tests').mkdir()
            (root / 'clickthrough-tests/F1.py').write_text(TEST)
            flow['test_file'] = 'clickthrough-tests/F1.py'
        registry = {'version': 2, 'product': {'purpose': 'Read a saved value', 'intent_sources': ['value.txt']},
                    'run': {'boot': 'none', 'base_url': 'local-files'}, 'personas': [{'id': 'P1'}],
                    'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                    'surfaces': [{'id': 'S1', 'type': 'cli', 'source': 'both', 'location': 'read-value', 'cases': '.clickthrough/cases/S1.yaml'}],
                    'goals': [{'id': 'G1', 'cases': '.clickthrough/cases/G1.yaml'}], 'flows': [flow]}
        for eid in ('S1', 'G1'):
            (ct / 'cases' / (eid + '.yaml')).write_text(yaml.safe_dump({'id': eid, 'cases': [{'id': eid + '-C1', 'flow': 'F1', 'expectation': 'saved value is correct', 'source': 'value.txt'}]}))
        (ct / 'coverage.yaml').write_text(yaml.safe_dump({'checks': [{'id': c, 'category': c, 'status': 'not_applicable', 'reason': 'fixture only tests a local read'} for c in CATEGORIES]}))
        source = identity(root)
        registry['inventory_review'] = {**source, 'reviewer': 'fixture reviewer', 'notes': 'one CLI command, all inputs reviewed'}
        (ct / 'inventory.json').write_text(json.dumps({**source, 'items': [{'kind': 'cli', 'what': 'read-value', 'where': 'value.txt:1'}]}))
        (ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
        # READY needs a person's approval of P0 expectations and the plan (docs/approved-rules.md).
        for what in (['cases', '--all'], ['plan']):
            out = self.call(root, sys.executable, str(ROOT / 'scripts/ct-approve.py'), *what, '--by', 'fixture approver')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        out = self.call(root, 'bash', str(ROOT / 'scripts/new-run.sh'), '--project', str(root), '--mode', 'continue')
        self.assertEqual(out.returncode, 0, out.stderr)
        return Path(out.stdout.strip()).name

    def walk(self, root, run_id, passed=True, capture='home.png', backed_by=None):
        """Write what an agent saw with its own browser tool, as files under the run. The observation step
        names the flow's one step; the assertion names `backed_by`, else the capture, as what shows it."""
        walk = root / '.clickthrough/runs' / run_id / 'walk'
        walk.mkdir()
        assertion = {'expected': 'saved value is correct', 'observed': 'correct' if passed else 'broken',
                     'passed': passed, 'case_ids': ['S1-C1', 'G1-C1']}
        if backed_by or capture:
            assertion['capture'] = backed_by or f'.clickthrough/runs/{run_id}/walk/{capture}'
        (walk / 'observations.json').write_text(json.dumps({
            'tool': 'browser tool of the coding agent',
            'steps': [{'do': 'run read-value', 'saw': 'the word correct', 'flow_step': 1}],
            'assertions': [assertion]}))
        args = ['--observations', f'.clickthrough/runs/{run_id}/walk/observations.json']
        if capture:
            (walk / capture).write_bytes(b'\x89PNG\r\n\x1a\nfixture capture')
            args += ['--artifact', f'.clickthrough/runs/{run_id}/walk/{capture}']
        return args

    def record(self, root, run_id, *extra):
        return self.call(root, sys.executable, RUNNER, '--project', str(root), 'record', '--flow', 'F1', '--run-id', run_id,
                         '--target', 'local', '--environment', 'local fixture v1', '--update', *extra)

    def gate(self, root, *flags):
        out = self.call(root, sys.executable, CHECK, '--file', str(root / '.clickthrough/flows.yaml'), '--json', *flags)
        return out.returncode, json.loads(out.stdout)

    def flow(self, root):
        return yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())['flows'][0]

    def receipt_path(self, root):
        return root / self.flow(root)['last_run']['result']

    def test_the_documented_observations_example_records_a_pass(self):
        doc = (ROOT / 'docs/native-evidence.md').read_text()
        example = doc.split('## Observations file')[1].split('```json\n')[1].split('```')[0]
        shown = doc.split('python3 .clickthrough/bin/ct.py record')[1].split('```')[0].split('--artifact ')[1].split()[0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            observations = json.loads(example.replace('RUN_ID', run_id))
            path = root / '.clickthrough/flows.yaml'
            registry = yaml.safe_load(path.read_text())
            registry['flows'][0]['steps'] = [{'do': s['do'], 'see': s['saw']} for s in observations['steps']]
            path.write_text(yaml.safe_dump(registry))
            shown = shown.replace('RUN_ID', run_id)
            named = {x['capture'] for x in observations['steps'] + observations['assertions'] if 'capture' in x}
            (root / shown).parent.mkdir()
            for number, capture in enumerate(sorted(named | {shown})):
                (root / capture).write_bytes(b'\x89PNG\r\n\x1a\nfixture capture %d' % number)
            saw = root / shown.replace('F001-after-reload.png', 'F001.json')
            saw.write_text(json.dumps(observations))
            out = self.record(root, run_id, '--observations', str(saw.relative_to(root)), '--artifact', shown)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(self.flow(root)['status'], 'pass')
        for rel in ('skills/ct-evaluate/SKILL.md', 'skills/ct-ready-check/SKILL.md', 'templates/guide.md'):
            self.assertIn('flow_step', (ROOT / rel).read_text(), rel)

    def test_recorded_pass_reaches_registry_with_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            out = self.record(root, run_id, *self.walk(root, run_id))
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(self.flow(root)['status'], 'pass')
            receipt = json.loads(self.receipt_path(root).read_text())
            self.assertEqual(receipt['evidence_source'], 'agent_reported')
            self.assertNotIn('command', receipt)
            self.assertEqual(receipt['steps'][0]['do'], 'run read-value')
            code, result = self.gate(root)
            self.assertEqual(code, 0, result)
            self.assertEqual(result['evidence_sources'], {'executed': [], 'agent_reported': ['F1']})
            self.assertEqual(result['flows'][0]['evidence_source'], 'agent_reported')
            self.assertEqual((result['coverage']['executed'], result['coverage']['agent_reported']), (0, 1))

    def test_pass_without_a_capture_is_refused(self):
        for capture in (None, 'notes.txt'):
            with self.subTest(capture=capture), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                run_id = self.project(root)
                out = self.record(root, run_id, *self.walk(root, run_id, capture=capture))
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('capture', out.stderr)
                self.assertEqual(self.flow(root)['status'], 'untested')
                self.assertFalse(list((root / '.clickthrough/runs' / run_id).rglob('result.json')))

    def observe(self, root, run_id, change):
        """Edit the observations file walk() wrote."""
        path = root / '.clickthrough/runs' / run_id / 'walk/observations.json'
        data = json.loads(path.read_text())
        change(data)
        path.write_text(json.dumps(data))

    def test_a_walked_pass_must_name_every_step_of_the_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            registry = yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())
            registry['flows'][0]['steps'] = [{'do': 'open', 'see': 'form'}, {'do': 'save', 'see': 'saved'},
                                             {'do': 'read saved value', 'see': 'correct'}]
            (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
            args = self.walk(root, run_id)
            self.observe(root, run_id, lambda d: d.update(steps=[{'do': 'open', 'saw': 'form', 'flow_step': 1},
                                                                  {'do': 'read', 'saw': 'correct', 'flow_step': 3}]))
            out = self.record(root, run_id, *args)
            self.assertNotEqual(out.returncode, 0, out.stdout)
            self.assertIn('no observation step names flow step 2 of F1', out.stderr)
            self.assertEqual(self.flow(root)['status'], 'untested')
            self.observe(root, run_id, lambda d: d['steps'].append({'do': 'save', 'saw': 'saved', 'flow_step': 2}))
            out = self.record(root, run_id, *args)
            self.assertEqual(out.returncode, 0, out.stderr)
            receipt = json.loads(self.receipt_path(root).read_text())
            self.assertEqual(receipt['walk_binding'], 1)
            self.assertEqual([s['flow_step'] for s in receipt['steps']], [1, 3, 2])

    def test_each_passing_assertion_needs_its_own_capture_under_the_run(self):
        def unnamed(root, run_id, data):
            del data['assertions'][0]['capture']
            return 'names no capture'

        def outside(root, run_id, data):
            (root / '.clickthrough/elsewhere').mkdir()
            (root / '.clickthrough/elsewhere/home.png').write_bytes(b'\x89PNG\r\n\x1a\nfixture capture')
            data['assertions'][0]['capture'] = '.clickthrough/elsewhere/home.png'
            return 'must be saved under'

        def shared(root, run_id, data):
            (root / f'.clickthrough/runs/{run_id}/walk/copy.png').write_bytes(b'\x89PNG\r\n\x1a\nfixture capture')
            data['assertions'].append({'expected': 'the page says saved', 'observed': 'saved', 'passed': True,
                                       'capture': f'.clickthrough/runs/{run_id}/walk/copy.png'})
            return 'rest on the same capture'
        for make in (unnamed, outside, shared):
            with self.subTest(make.__name__), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                run_id = self.project(root)
                args = self.walk(root, run_id)
                reasons = []
                self.observe(root, run_id, lambda d: reasons.append(make(root, run_id, d)))
                out = self.record(root, run_id, *args)
                self.assertNotEqual(out.returncode, 0, out.stdout)
                self.assertIn(reasons[0], out.stderr)
                self.assertEqual(self.flow(root)['status'], 'untested')

    def test_a_capture_named_by_an_assertion_is_kept_without_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            args = self.walk(root, run_id)
            out = self.record(root, run_id, *args[:2])   # --observations only
            self.assertEqual(out.returncode, 0, out.stderr)
            receipt = json.loads(self.receipt_path(root).read_text())
            self.assertIn(f'.clickthrough/runs/{run_id}/walk/home.png', [a['path'] for a in receipt['artifacts']])

    def test_the_gate_rechecks_a_bound_walk_and_warns_on_an_unbound_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            self.assertEqual(self.record(root, run_id, *self.walk(root, run_id)).returncode, 0)
            path = self.receipt_path(root)
            bound = json.loads(path.read_text())
            changed = json.loads(json.dumps(bound))
            del changed['assertions'][0]['capture']
            path.write_text(json.dumps(changed))
            code, result = self.gate(root, '--accept-agent-reported')
            self.assertEqual(code, 1, result)
            self.assertTrue(any('walk not bound: passing assertion 1' in e for e in result['errors']), result)
            # A receipt from before the binding (no walk_binding) validates as before, with a warning. ct.py
            # record wrote its observations.json from the same observations, so the copy matches it too.
            del changed['walk_binding']
            kept = path.parent / 'observations.json'
            observations = json.loads(kept.read_text())
            observations['assertions'] = changed['assertions']
            kept.write_text(json.dumps(observations))
            for artifact in changed['artifacts']:
                if artifact['path'].endswith('/observations.json'):
                    artifact['sha256'] = digest(kept)
            path.write_text(json.dumps(changed))
            code, result = self.gate(root, '--accept-agent-reported')
            self.assertEqual(code, 0, result)
            self.assertTrue(any("F1: walk not bound to the flow's steps" in w for w in result['warnings']), result)

    def test_removing_the_capture_from_a_receipt_invalidates_the_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            self.assertEqual(self.record(root, run_id, *self.walk(root, run_id)).returncode, 0)
            path = self.receipt_path(root)
            receipt = json.loads(path.read_text())
            receipt['artifacts'] = [a for a in receipt['artifacts'] if not a['path'].endswith('.png')]
            path.write_text(json.dumps(receipt))
            code, result = self.gate(root)
            self.assertEqual(code, 1)
            self.assertTrue(any('needs a captured image' in e for e in result['errors']), result)

    def test_gate_needs_explicit_flag_for_agent_reported_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            self.assertEqual(self.record(root, run_id, *self.walk(root, run_id)).returncode, 0)
            code, result = self.gate(root, '--require-ready')
            self.assertEqual(code, 2, result)
            self.assertNotEqual(result['verdict'], 'READY')
            self.assertIn('agent-reported', result['verdict'])
            self.assertIn('--accept-agent-reported', result['verdict'])
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertEqual(code, 0, result)
            self.assertTrue(result['verdict'].startswith('READY (1 of 1 passes agent-reported'), result['verdict'])

    def test_failing_walk_edited_into_a_pass_contradicts_its_observations(self):
        """result.json and flows.yaml edited to a pass while the hashed observations.json still records the failure:
        invalid evidence, never READY, even with --accept-agent-reported."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            self.assertEqual(self.record(root, run_id, *self.walk(root, run_id, passed=False)).returncode, 1)
            path = self.receipt_path(root)
            receipt = json.loads(path.read_text())
            kept = root / os.path.dirname(self.flow(root)['last_run']['result']) / 'observations.json'
            self.assertIs(json.loads(kept.read_text())['assertions'][0]['passed'], False)
            for edit in ('assertions', 'status'):
                edited = json.loads(json.dumps(receipt))
                edited['status'] = 'pass'
                if edit == 'assertions':
                    for a in edited['assertions']:
                        a.update(passed=True, observed='correct')
                path.write_text(json.dumps(edited))
                registry = yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())
                registry['flows'][0]['status'] = 'pass' if edit == 'assertions' else 'fail'
                (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
                code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
                self.assertNotEqual(code, 0, result)
                self.assertNotEqual(result['verdict'], 'READY')
                self.assertTrue(any('observations.json' in e for e in result['errors']), result['errors'])
            # An unedited receipt is not reported.
            path.write_text(json.dumps(receipt))
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertFalse(any('observations.json' in e for e in result['errors']), result['errors'])

    def test_recorded_failure_is_kept_as_a_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            out = self.record(root, run_id, *self.walk(root, run_id, passed=False, capture=None))
            self.assertEqual(out.returncode, 1, out.stderr)
            self.assertEqual(self.flow(root)['status'], 'fail')
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertNotEqual(code, 0)
            self.assertNotEqual(result['verdict'], 'READY')

    def test_relabelled_receipt_is_rejected_when_the_flow_has_no_test_file(self):
        # The evidence_source label is not authenticated. This catches a relabel only
        # because an `executed` receipt needs a test_file; an agent that also forges
        # a test file, command and test hash is not detected (docs/native-evidence.md).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            self.assertEqual(self.record(root, run_id, *self.walk(root, run_id)).returncode, 0)
            path = self.receipt_path(root)
            receipt = json.loads(path.read_text())
            receipt['evidence_source'] = 'executed'
            path.write_text(json.dumps(receipt))
            code, result = self.gate(root)
            self.assertEqual(code, 1)
            self.assertTrue(any('no test_file' in e for e in result['errors']), result)

    def test_a_receipt_without_evidence_source_is_invalid_not_executed(self):
        """A receipt that does not say where its observations came from is not read as executed: ct.py run and
        ct.py record always write the label, so a receipt without it is invalid evidence and must be rerun."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root, test_file=True)
            out = self.call(root, sys.executable, RUNNER, '--project', str(root), 'run', '--flow', 'F1', '--run-id', run_id,
                            '--target', 'local', '--environment', 'local fixture v1', '--update', '--',
                            sys.executable, 'clickthrough-tests/F1.py')
            self.assertEqual(out.returncode, 0, out.stderr)
            code, result = self.gate(root, '--require-ready')
            self.assertEqual((code, result['verdict']), (0, 'READY'), result)
            path = self.receipt_path(root)
            receipt = json.loads(path.read_text())
            self.assertEqual(receipt['evidence_source'], 'executed')
            del receipt['evidence_source']
            path.write_text(json.dumps(receipt))
            code, result = self.gate(root, '--require-ready')
            self.assertNotEqual(code, 0, result)
            self.assertNotEqual(result['verdict'], 'READY')
            self.assertTrue(any('result has no evidence_source' in e and 'rerun the flow' in e for e in result['errors']),
                            result['errors'])
            self.assertEqual(result['evidence_sources'], {'executed': [], 'agent_reported': []})

    def test_an_agent_reported_receipt_without_evidence_source_is_not_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            self.assertEqual(self.record(root, run_id, *self.walk(root, run_id)).returncode, 0)
            path = self.receipt_path(root)
            receipt = json.loads(path.read_text())
            del receipt['evidence_source']
            path.write_text(json.dumps(receipt))
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertNotEqual(code, 0, result)
            self.assertNotEqual(result['verdict'].split(' ')[0], 'READY', result['verdict'])
            self.assertTrue(any('result has no evidence_source' in e for e in result['errors']), result['errors'])

    def forget_observations(self, root):
        """Delete observations.json next to the current receipt, its artifact entry and its registry evidence."""
        result = self.flow(root)['last_run']['result']
        relative = os.path.join(os.path.dirname(result), 'observations.json')
        (root / relative).unlink()
        path = root / result
        receipt = json.loads(path.read_text())
        receipt['artifacts'] = [a for a in receipt['artifacts'] if os.path.normpath(a['path']) != relative]
        path.write_text(json.dumps(receipt))
        registry = yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())
        last = registry['flows'][0]['last_run']
        last['evidence'] = [p for p in last['evidence'] if os.path.normpath(p) != relative]
        (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))

    def test_deleting_observations_json_does_not_hide_an_edited_walk(self):
        """A failing walk edited into a pass, with observations.json and every mention of it deleted: ct.py record
        always keeps that copy, so its absence makes the receipt invalid, never READY."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            self.assertEqual(self.record(root, run_id, *self.walk(root, run_id, passed=False)).returncode, 1)
            self.forget_observations(root)
            path = self.receipt_path(root)
            receipt = json.loads(path.read_text())
            receipt['status'] = 'pass'
            for a in receipt['assertions']:
                a.update(passed=True, observed='correct')
            path.write_text(json.dumps(receipt))
            registry = yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())
            registry['flows'][0]['status'] = 'pass'
            (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertNotEqual(code, 0, result)
            self.assertNotEqual(result['verdict'].split(' ')[0], 'READY', result['verdict'])
            self.assertTrue(any('observations.json is missing from the receipt folder' in e for e in result['errors']),
                            result['errors'])

    def test_an_honest_walk_is_ready_and_without_its_observations_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            self.assertEqual(self.record(root, run_id, *self.walk(root, run_id)).returncode, 0)
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertEqual(code, 0, result)
            self.assertTrue(result['verdict'].startswith('READY'), result['verdict'])
            self.forget_observations(root)
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertNotEqual(code, 0, result)
            self.assertTrue(any('observations.json is missing' in e for e in result['errors']), result['errors'])

    def test_product_change_makes_recorded_receipt_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            self.assertEqual(self.record(root, run_id, *self.walk(root, run_id)).returncode, 0)
            (root / 'value.txt').write_text('broken')
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertEqual(code, 1)
            self.assertTrue(any('stale' in e for e in result['errors']), result)

    def test_capture_must_be_a_real_image_or_video_under_the_run(self):
        def outside(root, run_id):
            (root / '.clickthrough/elsewhere').mkdir()
            (root / '.clickthrough/elsewhere/home.png').write_bytes(b'\x89PNG\r\n\x1a\nfixture capture')
            return '.clickthrough/elsewhere/home.png', 'must be saved under'
        def renamed(root, run_id):
            path = f'.clickthrough/runs/{run_id}/walk/fake.png'
            (root / path).write_text('I saw the home page')
            return path, 'content is not a png file'
        def har(root, run_id):
            path = f'.clickthrough/runs/{run_id}/walk/requests.har'
            (root / path).write_text('{"log": {"entries": []}}')
            return path, 'not an image or video'
        for make in (outside, renamed, har):
            with self.subTest(make.__name__), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                run_id = self.project(root)
                args = self.walk(root, run_id, capture=None)
                path, reason = make(root, run_id)
                out = self.record(root, run_id, *args, '--artifact', path)
                self.assertNotEqual(out.returncode, 0, out.stdout)
                self.assertIn(reason, out.stderr)
                self.assertEqual(self.flow(root)['status'], 'untested')

    def gif(self, root, run_id, header=b'GIF89a', name='checkout.gif'):
        path = f'.clickthrough/runs/{run_id}/walk/{name}'
        (root / path).write_bytes(header + b'\x01\x00\x01\x00\x00\x00\x00;')
        return path

    def test_a_gif_recording_is_a_capture(self):
        for header in (b'GIF89a', b'GIF87a'):
            with self.subTest(header=header), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                run_id = self.project(root)
                args = self.walk(root, run_id, capture=None, backed_by=f'.clickthrough/runs/{run_id}/walk/checkout.gif')
                out = self.record(root, run_id, *args, '--artifact', self.gif(root, run_id, header))
                self.assertEqual(out.returncode, 0, out.stderr)
                receipt = json.loads(self.receipt_path(root).read_text())
                self.assertEqual(receipt['status'], 'pass')
                self.assertEqual(receipt['evidence_source'], 'agent_reported')
                self.assertTrue(any(a['path'].endswith('.gif') for a in receipt['artifacts']))
                code, result = self.gate(root, '--accept-agent-reported')
                self.assertEqual(code, 0, result)
                self.assertEqual(result['evidence_sources']['agent_reported'], ['F1'])

    def test_a_gif_can_support_a_screenshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            args = self.walk(root, run_id)
            out = self.record(root, run_id, *args, '--artifact', self.gif(root, run_id))
            self.assertEqual(out.returncode, 0, out.stderr)

    def test_a_text_file_named_gif_is_not_a_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            args = self.walk(root, run_id, capture=None)
            fake = f'.clickthrough/runs/{run_id}/walk/fake.gif'
            (root / fake).write_text('I saw the checkout page')
            out = self.record(root, run_id, *args, '--artifact', fake)
            self.assertNotEqual(out.returncode, 0, out.stdout)
            self.assertIn('content is not a gif file', out.stderr)
            self.assertEqual(self.flow(root)['status'], 'untested')

    def test_gate_rejects_a_gif_replaced_by_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            args = self.walk(root, run_id, capture=None, backed_by=f'.clickthrough/runs/{run_id}/walk/checkout.gif')
            self.assertEqual(self.record(root, run_id, *args, '--artifact', self.gif(root, run_id)).returncode, 0)
            path = self.receipt_path(root)
            receipt = json.loads(path.read_text())
            capture = next(a for a in receipt['artifacts'] if a['path'].endswith('.gif'))
            (root / capture['path']).write_text('not really a recording')
            capture['sha256'] = digest(root / capture['path'])
            path.write_text(json.dumps(receipt))
            code, result = self.gate(root, '--accept-agent-reported')
            self.assertEqual(code, 1)
            self.assertTrue(any('needs a captured image' in e for e in result['errors']), result)

    def test_gate_rejects_a_capture_replaced_by_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            self.assertEqual(self.record(root, run_id, *self.walk(root, run_id)).returncode, 0)
            path = self.receipt_path(root)
            receipt = json.loads(path.read_text())
            capture = next(a for a in receipt['artifacts'] if a['path'].endswith('.png'))
            (root / capture['path']).write_text('not really a screenshot')
            capture['sha256'] = digest(root / capture['path'])
            path.write_text(json.dumps(receipt))
            code, result = self.gate(root, '--accept-agent-reported')
            self.assertEqual(code, 1)
            self.assertTrue(any('needs a captured image' in e for e in result['errors']), result)

    def test_receipt_redacts_secrets_from_observations_and_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            args = self.walk(root, run_id)
            obs = root / args[1]
            data = json.loads(obs.read_text())
            data['steps'][0]['saw'] = 'header Authorization: Bearer abcdef0123456789secret'
            data['assertions'][0]['observed'] = 'url had token=abcdef0123456789secret'
            obs.write_text(json.dumps(data))
            out = self.call(root, sys.executable, RUNNER, '--project', str(root), 'record', '--flow', 'F1', '--run-id', run_id,
                            '--target', 'local', '--environment', 'staging api_key=abcdef0123456789secret', '--update', *args)
            self.assertEqual(out.returncode, 0, out.stderr)
            receipt = self.receipt_path(root)
            for path in (receipt, receipt.parent / 'observations.json'):
                text = path.read_text()
                self.assertNotIn('abcdef0123456789secret', text)
                self.assertIn('<redacted>', text)

    def test_record_reuses_target_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            args = self.walk(root, run_id)
            out = self.call(root, sys.executable, RUNNER, '--project', str(root), 'record', '--flow', 'F1', '--run-id', run_id,
                            '--target', 'staging', '--environment', 'staging', *args)
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('confirmed_by', out.stderr)

    # ---- an agent's walk against an executed failure on the same product ----

    def new_run(self, root):
        out = self.call(root, 'bash', str(ROOT / 'scripts/new-run.sh'), '--project', str(root), '--mode', 'continue')
        self.assertEqual(out.returncode, 0, out.stderr)
        return Path(out.stdout.strip()).name

    def execute(self, root, run_id, passing):
        """Run the flow's test with ct.py run --update. Only the test file changes, never the product."""
        (root / 'clickthrough-tests/F1.py').write_text(TEST if passing else TEST.replace("value=='correct'", 'False'))
        out = self.call(root, sys.executable, RUNNER, '--project', str(root), 'run', '--flow', 'F1', '--run-id', run_id,
                        '--target', 'local', '--environment', 'local fixture v1', '--update', '--',
                        sys.executable, 'clickthrough-tests/F1.py')
        self.assertEqual(out.returncode, 0 if passing else 1, out.stdout + out.stderr)
        self.assertEqual(self.flow(root)['status'], 'pass' if passing else 'fail')

    def test_walked_pass_does_not_override_an_executed_failure_on_the_same_product(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root, test_file=True)
            self.execute(root, run_id, passing=False)
            out = self.record(root, run_id, *self.walk(root, run_id))
            self.assertEqual(out.returncode, 0, out.stderr)
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertEqual(code, 2, result)
            self.assertEqual(result['verdict'],
                             'CANNOT TELL (agent-reported pass after an executed failure on the same product: F1)')
            self.assertEqual(list(result['agent_reported_over_executed_failure']), ['F1'])
            self.assertIn('failed in an executed test on the same product', out.stderr)

    def test_a_walk_after_a_run_whose_steps_could_not_run_counts(self):
        # The executed run observed nothing, so the agent's walk is the evidence there is, like any other walk.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root, test_file=True)
            # Only the installed quick check (ct.py check, bound to the flow's test file as its configuration) may
            # say a step could not run. No browser here: a stand-in at the installed path reports what it reports.
            (root / '.clickthrough/bin').mkdir()
            (root / '.clickthrough/bin/ct.py').write_text(
                "import json, os, sys\nfrom pathlib import Path\nevidence = Path(os.environ['CT_EVIDENCE_DIR'])\n"
                "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'saved value is correct', "
                "'observed': 'not run', 'passed': False, 'outcome': 'not_checked', 'case_ids': ['S1-C1', 'G1-C1']}]))\n"
                "(evidence / 'browser').mkdir()\n(evidence / 'browser/summary.json').write_text(json.dumps("
                "{'status': 'not_checked'}))\nsys.exit(2)\n")
            out = self.call(root, sys.executable, RUNNER, '--project', str(root), 'run', '--flow', 'F1', '--run-id', run_id,
                            '--target', 'local', '--environment', 'local fixture v1', '--update', '--',
                            sys.executable, '.clickthrough/bin/ct.py', 'check', '--config', 'clickthrough-tests/F1.py')
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertEqual(list(result['not_checked']), ['F1'], result)
            out = self.record(root, run_id, *self.walk(root, run_id))
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn('failed in an executed test', out.stderr)
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertEqual(code, 0, result)
            self.assertTrue(result['verdict'].startswith('READY (1 of 1 passes agent-reported'), result['verdict'])
            self.assertEqual(result['agent_reported_over_executed_failure'], {})

    def test_walked_pass_counts_once_the_product_changed_after_the_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root, test_file=True)
            self.execute(root, run_id, passing=False)
            (root / 'fix.txt').write_text('the fix')
            source = identity(root)
            ct = root / '.clickthrough'
            registry = yaml.safe_load((ct / 'flows.yaml').read_text())
            registry['inventory_review'].update(source)
            (ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
            inventory = json.loads((ct / 'inventory.json').read_text())
            (ct / 'inventory.json').write_text(json.dumps({**inventory, **source}))
            run_id = self.new_run(root)
            out = self.record(root, run_id, *self.walk(root, run_id))
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn('failed in an executed test', out.stderr)
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertEqual(code, 0, result)
            self.assertTrue(result['verdict'].startswith('READY (1 of 1 passes agent-reported'), result['verdict'])

    def test_executed_pass_after_failure_with_an_edited_test_needs_approval_then_only_warns(self):
        # Only the test file changed between the failure and the pass, so a person has to approve the new
        # test content first; once approved, the pass after a failure on the same product only warns.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root, test_file=True)
            self.execute(root, run_id, passing=False)
            self.execute(root, run_id, passing=True)
            code, result = self.gate(root, '--require-ready')
            self.assertEqual((code, result['verdict']),
                             (2, 'CANNOT TELL (test changed since its flow failed, not approved by a person: '
                                 'F1 clickthrough-tests/F1.py; a person who reviewed the change approves it with '
                                 'ct-approve.py test FLOW --by NAME)'), result)
            self.assertTrue(any('ct-approve.py test F1 --by WHO' in w and f'(last in run {run_id})' in w
                                for w in result['warnings']), result['warnings'])
            out = self.call(root, sys.executable, str(ROOT / 'scripts/ct-approve.py'), 'test', 'F1',
                            '--by', 'fixture approver')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            code, result = self.gate(root, '--require-ready')
            # READY names the approval it rests on.
            self.assertEqual(code, 0, result)
            self.assertRegex(result['verdict'], r'^READY \(test of F1 \(clickthrough-tests/F1\.py\) changed after its '
                                                r'flow failed approved by fixture approver on \d{4}-\d{2}-\d{2}\)$')
            self.assertTrue(any('passed after failing on the same product' in w and 'ct-repeat' in w
                                for w in result['warnings']), result['warnings'])

    def test_pruned_executed_failure_still_blocks_through_the_ledger(self):
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            failed_run = self.project(root, test_file=True)
            self.execute(root, failed_run, passing=False)
            out = self.call(root, sys.executable, str(ROOT / 'scripts/ct-history.py'), 'snapshot', '--json')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(json.loads(out.stdout)['appended'], 1)
            run_id = self.new_run(root)
            out = self.record(root, run_id, *self.walk(root, run_id))
            self.assertEqual(out.returncode, 0, out.stderr)
            shutil.rmtree(root / '.clickthrough/runs' / failed_run)  # what ct-prune.py does to an old run
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertEqual(code, 2, result)
            self.assertIn('agent-reported pass after an executed failure on the same product: F1', result['verdict'])

    def tampered_failure_then_walk(self, root, tamper, snapshot=False):
        """An executed failure, optionally snapshotted into the ledger, then tampered with; then a walked pass
        in a new run on the same product. Returns the gate's (code, result)."""
        failed_run = self.project(root, test_file=True)
        self.execute(root, failed_run, passing=False)
        failing = self.receipt_path(root)
        if snapshot:
            out = self.call(root, sys.executable, str(ROOT / 'scripts/ct-history.py'), 'snapshot', '--json')
            self.assertEqual(json.loads(out.stdout)['appended'], 1, out.stdout + out.stderr)
        tamper(root, failed_run, failing)
        run_id = self.new_run(root)
        out = self.record(root, run_id, *self.walk(root, run_id))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('failed in an executed test on the same product', out.stderr)
        return self.gate(root, '--require-ready', '--accept-agent-reported')

    def assert_still_blocked(self, code, result):
        self.assertEqual(code, 2, result)
        self.assertIn('agent-reported pass after an executed failure on the same product: F1', result['verdict'])
        self.assertTrue(any('no longer validates' in w and 'still counts as a failure' in w
                            for w in result['warnings']), result['warnings'])

    @staticmethod
    def edit_output(root, run_id, receipt):
        output = receipt.parent / 'output.txt'
        output.write_bytes(output.read_bytes() + b'x')

    @staticmethod
    def delete_run_json(root, run_id, receipt):
        (root / '.clickthrough/runs' / run_id / 'run.json').unlink()

    def test_changing_the_failing_runs_output_does_not_hide_the_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assert_still_blocked(*self.tampered_failure_then_walk(Path(tmp), self.edit_output))

    def test_deleting_the_failing_runs_run_json_does_not_hide_the_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assert_still_blocked(*self.tampered_failure_then_walk(Path(tmp), self.delete_run_json))

    def test_a_ledger_failure_counts_when_its_live_receipt_was_tampered_with(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assert_still_blocked(*self.tampered_failure_then_walk(Path(tmp), self.edit_output, snapshot=True))

    def test_a_ledger_failure_counts_when_its_receipt_was_rewritten_as_a_pass(self):
        def rewrite(root, run_id, receipt):
            data = json.loads(receipt.read_text())
            data.update(status='pass', exit_code=0, assertions=[dict(a, passed=True) for a in data['assertions']])
            receipt.write_text(json.dumps(data))
        with tempfile.TemporaryDirectory() as tmp:
            code, result = self.tampered_failure_then_walk(Path(tmp), rewrite, snapshot=True)
            self.assertEqual(code, 2, result)
            # The rewrite disagrees with the assertions the test recorded next to it, so the receipt is invalid
            # and still counts as the failure the ledger and its assertions.json record.
            self.assertTrue(any('no longer validates (result.json does not match what its run recorded' in w
                                and 'it still counts as a failure on this product' in w for w in result['warnings']),
                            result['warnings'])

    def test_changing_the_flow_definition_after_an_executed_failure_does_not_free_a_walked_pass(self):
        # Preconditions, steps and start are in the flow digest but pinned by no approval: editing them
        # after a failure must not make a walked pass on the same product count.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root, test_file=True)
            self.execute(root, run_id, passing=False)
            path = root / '.clickthrough/flows.yaml'
            registry = yaml.safe_load(path.read_text())
            registry['flows'][0]['preconditions'] = ['a saved value exists']
            path.write_text(yaml.safe_dump(registry))
            out = self.record(root, run_id, *self.walk(root, run_id))
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('failed in an executed test on the same product', out.stderr)
            code, result = self.gate(root, '--require-ready', '--accept-agent-reported')
            self.assertEqual(code, 2, result)
            self.assertIn('agent-reported pass after an executed failure on the same product: F1', result['verdict'])

    def test_update_edits_only_this_flows_result_in_place(self):
        # Comments and other changes made while the walk was recorded survive;
        # the old whole-file rewrite dropped the comments and refused any change.
        import argparse
        import contextlib
        import io
        import ct_record
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = self.project(root)
            path = root / '.clickthrough/flows.yaml'
            path.write_text('# keep this comment\n' + path.read_text())
            args = self.walk(root, run_id)
            real = ct_record.hash_artifacts

            def hash_and_edit(*a):
                with path.open('a') as stream:
                    stream.write('# written by another tool meanwhile\n')
                return real(*a)
            ct_record.hash_artifacts = hash_and_edit
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    code = ct_record.record(root, argparse.Namespace(
                        flow='F1', run_id=run_id, target='local', environment='local fixture v1',
                        observations=args[1], artifact=[args[3]], update=True))
            finally:
                ct_record.hash_artifacts = real
            self.assertEqual(code, 0)
            text = path.read_text()
            self.assertTrue(text.startswith('# keep this comment\n'))
            self.assertTrue(text.endswith('# written by another tool meanwhile\n'))
            self.assertEqual(self.flow(root)['status'], 'pass')
            self.assertEqual(json.loads(self.receipt_path(root).read_text())['evidence_source'], 'agent_reported')


if __name__ == '__main__':
    unittest.main()
