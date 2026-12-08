"""The readiness gate, not ct-affected's selection, is what guarantees a release.

A narrowed selection only orders the work. These tests run only the selected flows on a
changed product and check that a flow the selection left out can never count as passing:
`ct-check.py --require-ready` is not READY until it is rerun, through every entry point.
"""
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
from ct_core import CATEGORIES, identity  # noqa: E402

GIT_ENV = {'GIT_AUTHOR_NAME': 'Test Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.com',
           'GIT_COMMITTER_NAME': 'Test Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.com'}
TEST = ("import json, os\nfrom pathlib import Path\n"
        "value = Path('{folder}/value.txt').read_text()\n"
        "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{{'expected': 'saved value is correct', "
        "'observed': value, 'passed': value == 'correct', 'case_ids': ['{surface}-C1', 'G1-{flow}']}}]))\n")


class GateGuaranteeTest(unittest.TestCase):
    def call(self, root, *args):
        return subprocess.run(list(args), cwd=root, text=True, capture_output=True, env={**os.environ, **GIT_ENV},
                              timeout=600)

    def git(self, root, *args):
        out = self.call(root, 'git', '-c', 'commit.gpgsign=false', *args)
        self.assertEqual(out.returncode, 0, out.stderr)

    def gate(self, root):
        out = self.call(root, sys.executable, str(root / '.clickthrough/bin/ct-check.py'), '--json', '--require-ready')
        return out.returncode, json.loads(out.stdout)

    def run_flow(self, root, flow, run_id):
        out = self.call(root, sys.executable, str(root / '.clickthrough/bin/ct.py'), 'run', '--flow', flow,
                        '--run-id', run_id, '--target', 'local', '--environment', 'local fixture', '--update', '--',
                        sys.executable, f'clickthrough-tests/{flow}.py')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def new_run(self, root):
        out = self.call(root, 'bash', str(root / '.clickthrough/bin/new-run.sh'), '--project', str(root), '--mode', 'continue')
        self.assertEqual(out.returncode, 0, out.stderr)
        return Path(out.stdout.strip()).name

    def parallel(self, root, *args):
        return self.call(root, sys.executable, str(root / '.clickthrough/bin/ct-parallel.py'), '--project', str(root),
                         '--target', 'local', '--environment', 'local fixture', *args, '--',
                         sys.executable, '{test_file}', '{flow_id}')

    def ready_project(self, root):
        """Two flows over two surfaces (F1: a/, F2: b/), both passing, READY and committed."""
        self.git(root, 'init', '-q')
        out = self.call(root, 'bash', str(ROOT / 'install.sh'), 'both', str(root))
        self.assertEqual(out.returncode, 0, out.stderr)
        ct = root / '.clickthrough'
        (ct / 'cases').mkdir()
        surfaces, flows, goal_cases = [], [], []
        for flow, surface, folder in (('F1', 'S1', 'a'), ('F2', 'S2', 'b')):
            (root / folder).mkdir()
            (root / folder / 'value.txt').write_text('correct')
            (root / 'clickthrough-tests').mkdir(exist_ok=True)
            # A test that takes the flow id as an argument too, as ct-parallel passes it.
            (root / 'clickthrough-tests' / f'{flow}.py').write_text(TEST.format(folder=folder, surface=surface, flow=flow))
            surfaces.append({'id': surface, 'type': 'cli', 'source': 'both', 'location': f'read-{folder}',
                             'covers': [f'{folder}/*'], 'cases': f'.clickthrough/cases/{surface}.yaml'})
            flows.append({'id': flow, 'goal': 'G1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal',
                          'status': 'untested', 'start': 'shell', 'surfaces': [surface],
                          'steps': [{'do': 'read saved value', 'see': 'correct'}],
                          'test_file': f'clickthrough-tests/{flow}.py'})
            (ct / 'cases' / f'{surface}.yaml').write_text(yaml.safe_dump({'id': surface, 'cases': [
                {'id': f'{surface}-C1', 'flow': flow, 'expectation': 'saved value is correct', 'source': f'{folder}/value.txt'}]}))
            goal_cases.append({'id': f'G1-{flow}', 'flow': flow, 'expectation': 'saved value is correct',
                               'source': f'{folder}/value.txt'})
        (ct / 'cases/G1.yaml').write_text(yaml.safe_dump({'id': 'G1', 'cases': goal_cases}))
        (ct / 'coverage.yaml').write_text(yaml.safe_dump({'checks': [
            {'id': c, 'category': c, 'status': 'not_applicable', 'reason': 'fixture only tests a local read'}
            for c in CATEGORIES]}))
        (root / '.gitignore').write_text((root / '.gitignore').read_text() + '.clickthrough/runs/\n')
        registry = {'version': 2, 'product': {'purpose': 'Read saved values', 'intent_sources': ['a/value.txt', 'b/value.txt']},
                    'run': {'boot': 'none', 'base_url': 'local-files'}, 'personas': [{'id': 'P1'}],
                    'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                    'surfaces': surfaces, 'goals': [{'id': 'G1', 'cases': '.clickthrough/cases/G1.yaml'}], 'flows': flows}
        source = identity(root)
        registry['inventory_review'] = {**source, 'reviewer': 'fixture reviewer', 'notes': 'two CLI commands reviewed'}
        (ct / 'inventory.json').write_text(json.dumps({**source, 'items': [
            {'kind': 'cli', 'what': f'read-{x}', 'where': f'clickthrough-tests/F{i}.py:1'} for i, x in ((1, 'a'), (2, 'b'))]}))
        (ct / 'flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))
        for what in (['cases', '--all'], ['plan']):
            out = self.call(root, sys.executable, str(ROOT / 'scripts/ct-approve.py'), *what, '--by', 'fixture approver')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        run_id = self.new_run(root)
        for flow in ('F1', 'F2'):
            self.run_flow(root, flow, run_id)
        self.git(root, 'add', '-A')
        self.git(root, 'commit', '-qm', 'ready')
        code, result = self.gate(root)
        self.assertEqual((code, result['verdict']), (0, 'READY'), result)

    def change_a(self, root):
        """Change only a/, which only F1's surface covers; the selection leaves F2 out."""
        (root / 'a/value.txt').write_text('correct')  # same text: the selection still sees a change
        (root / 'a/notes.txt').write_text('a note beside the value\n')
        out = self.call(root, sys.executable, str(root / '.clickthrough/bin/ct-affected.py'), '--base', 'HEAD', '--json')
        report = json.loads(out.stdout)
        self.assertEqual((out.returncode, report['flows_to_run']), (0, ['F1']), report)

    def rereview_code_map(self, root):
        # The code map is bound to the product too; re-review it so that only flow receipts stand
        # between this change and READY.
        ct = root / '.clickthrough'
        source = identity(root)
        inventory = json.loads((ct / 'inventory.json').read_text())
        (ct / 'inventory.json').write_text(json.dumps({**inventory, **source}))
        registry = yaml.safe_load((ct / 'flows.yaml').read_text())
        registry['inventory_review'] = {**registry['inventory_review'], **source}
        (ct / 'flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))

    def assert_left_out_flow_is_stale(self, root):
        code, result = self.gate(root)
        self.assertNotEqual(code, 0, result)
        self.assertNotEqual(result['verdict'], 'READY', result)
        self.assertTrue(any('F2' in e and 'stale' in e for e in result['errors']), result['errors'])

    def test_running_only_the_selected_flows_never_reaches_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.ready_project(root)
            self.change_a(root)
            self.rereview_code_map(root)
            self.run_flow(root, 'F1', self.new_run(root))
            self.assert_left_out_flow_is_stale(root)
            # Committing the change does not make the old receipt count either.
            self.git(root, 'add', '-A')
            self.git(root, 'commit', '-qm', 'change a')
            self.assert_left_out_flow_is_stale(root)

    def test_affected_since_with_the_gate_is_not_ready_until_needs_run_reruns_the_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.ready_project(root)
            self.change_a(root)
            out = self.parallel(root, '--affected-since', 'HEAD', '--new-run', '--update', '--gate', '--require-ready')
            summary = json.loads(out.stdout)
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
            self.assertEqual([f['id'] for f in summary['flows']], ['F1'])
            self.assertEqual(summary['change_check']['not_reverified'], ['F2'])
            self.assertNotEqual(summary['gate']['verdict'], 'READY', summary['gate'])
            self.rereview_code_map(root)
            self.assert_left_out_flow_is_stale(root)
            # --needs-run picks up exactly the flow the selection left out, and only then is it READY.
            out = self.parallel(root, '--needs-run', '--new-run', '--update', '--gate', '--require-ready')
            summary = json.loads(out.stdout)
            self.assertEqual([f['id'] for f in summary['flows']], ['F2'], out.stderr)
            self.assertEqual((out.returncode, summary['gate']['verdict']), (0, 'READY'), summary['gate'].get('errors'))


if __name__ == '__main__':
    unittest.main()
