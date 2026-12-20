"""The Stop hook with `--scope listed`: it reports on the listed flows and never traps the agent.

An installed project with flows only (no code map, surfaces, goals, areas or coverage matrix), a
person's plan approval and one executed flow. The hook must block at most once per state, allow when
Claude Code says a stop hook is already continuing, and let the agent finish with an honest NOT READY
or CANNOT TELL.
"""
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
from _support import BUILD_FIXTURE  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LISTED_READY = 'LISTED FLOWS READY ('


class ListedHookTest(unittest.TestCase):
    def call(self, root, *args):
        return subprocess.run(list(args), cwd=root, text=True, capture_output=True)

    def listed_project(self, root):
        out = self.call(root, 'bash', str(ROOT / 'install.sh'), 'both', str(root))
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        ct = root / '.clickthrough'
        (root / 'clickthrough-tests' / 'F1.py').write_text(
            "import json, os\nfrom pathlib import Path\nvalue=Path('value.txt').read_text()\n"
            "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected':'saved value is correct',"
            "'observed':value,'passed':value=='correct'}]))\nraise SystemExit(0 if value=='correct' else 1)\n")
        (root / 'value.txt').write_text('correct')
        registry = {'version': 2, 'product': {'purpose': 'Read a saved value', 'intent_sources': ['value.txt']},
                    'run': {'boot': 'none', 'base_url': 'local-files', 'build': dict(BUILD_FIXTURE)},
                    'personas': [{'id': 'P1'}],
                    'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                    'flows': [{'id': 'F1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal', 'status': 'untested',
                               'start': 'shell', 'steps': [{'do': 'read saved value', 'see': 'correct'}],
                               'test_file': 'clickthrough-tests/F1.py'}]}
        (ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
        out = self.call(root, sys.executable, str(ct / 'bin/ct-approve.py'), 'plan', '--by', 'fixture approver')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.run_flow(root)
        verdict = self.verdict(root)
        self.assertTrue(verdict.startswith(LISTED_READY), verdict)
        shutil.copy2(ROOT / 'scripts/ct-hook.py', ct / 'bin/ct-hook.py')
        return ct

    def run_flow(self, root):
        ct = root / '.clickthrough'
        # A build of the current source first: ct.py run checks that it is what answers (docs/build-provenance.md).
        out = self.call(root, sys.executable, str(ct / 'bin/ct.py'), 'build')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        out = self.call(root, 'bash', str(ct / 'bin/new-run.sh'), '--project', str(root), '--mode', 'continue')
        self.assertEqual(out.returncode, 0, out.stderr)
        run_id = Path(out.stdout.strip()).name
        return self.call(root, sys.executable, str(ct / 'bin/ct.py'), 'run', '--flow', 'F1', '--run-id', run_id,
                         '--target', 'local', '--environment', 'local fixture v1', '--update', '--',
                         sys.executable, 'clickthrough-tests/F1.py')

    def verdict(self, root, *extra):
        out = self.call(root, sys.executable, str(root / '.clickthrough/bin/ct-check.py'), '--json', *extra,
                        *(() if extra else ('--scope', 'listed')))
        return json.loads(out.stdout)['verdict']

    def hook(self, root, event=None, args=('--scope', 'listed')):
        payload = {'session_id': 's1', 'cwd': str(root), 'hook_event_name': 'Stop', 'stop_hook_active': False}
        payload.update(event or {})
        env = {k: v for k, v in os.environ.items() if k != 'CLAUDE_PROJECT_DIR'}
        out = subprocess.run([sys.executable, str(root / '.clickthrough/bin/ct-hook.py'), *args], cwd=root,
                             text=True, capture_output=True, env=env, input=json.dumps(payload))
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_listed_ready_project_is_allowed_silently(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.listed_project(root)
            self.assertEqual(self.hook(root), {})

    def test_the_full_gate_is_still_the_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.listed_project(root)
            self.assertEqual(self.verdict(root, '--scope', 'full'), 'CANNOT TELL (fix the errors above first)')
            # The hook without --scope runs the full gate: errors there are "unverified", said once, never a block.
            result = self.hook(root, args=())
            self.assertNotIn('decision', result)
            self.assertIn('unverified', result.get('systemMessage', ''))

    def test_stale_evidence_blocks_once_then_lets_the_agent_finish(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.listed_project(root)
            self.assertEqual(self.hook(root), {})
            (root / 'value.txt').write_text('changed')
            result = self.hook(root)
            self.assertEqual(result.get('decision'), 'block', result)
            self.assertIn('F1', result['reason'])
            self.assertIn('tell the user plainly that these flows are unverified', result['reason'])
            # Claude Code continuing the turn because of a stop hook: always allowed.
            self.assertEqual(self.hook(root, {'stop_hook_active': True}), {})
            # The same state never blocks twice, so an honest "unverified" report ends the session.
            self.assertEqual(self.hook(root), {})
            self.assertEqual(self.hook(root), {})

    def test_an_honest_not_ready_ends_the_session_after_one_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.listed_project(root)
            (root / 'value.txt').write_text('broken')
            out = self.run_flow(root)
            self.assertNotEqual(out.returncode, 0, out.stdout)
            registry = yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())
            registry['flows'][0].update(failure_class='SOFTWARE_BUG', finding='the saved value reads as broken', bug='B1')
            (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
            proof = registry['flows'][0]['last_run']['evidence'][-1]  # the run's own output.txt
            (root / '.clickthrough/bugs.yaml').write_text(yaml.safe_dump({'version': 1, 'bugs': [{
                'id': 'B1', 'title': 'saved value is wrong', 'severity': 'high', 'status': 'open', 'how_known': 'ran',
                'where': 'value.txt:1', 'confidence': 'high', 'proof': [proof], 'flows': ['F1']}]}))
            self.assertEqual(self.verdict(root), 'NOT READY')
            result = self.hook(root)
            self.assertEqual(result.get('decision'), 'block', result)
            self.assertIn('failing: F1', result['reason'])
            for _ in range(3):  # reporting NOT READY changes nothing the hook reads: it allows every time
                self.assertEqual(self.hook(root), {})

    def test_a_cannot_tell_from_an_unapproved_list_does_not_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.listed_project(root)
            (root / '.clickthrough/approvals.yaml').unlink()
            self.assertTrue(self.verdict(root).startswith('CANNOT TELL (the listed flows are not approved by a person'))
            for _ in range(2):  # only a person can approve: the agent says so and stops; the hook never traps it
                self.assertNotEqual(self.hook(root).get('decision'), 'block')

    def test_changing_the_scope_is_a_new_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.listed_project(root)
            self.assertEqual(self.hook(root), {})
            state = json.loads((root / '.clickthrough/runs/hook-state.json').read_text())['state']
            self.assertTrue(state.endswith(':--scope:listed'), state)

    def test_a_scope_typo_keeps_the_full_gate(self):
        sys.path.insert(0, str(ROOT / 'scripts'))
        import importlib.util
        spec = importlib.util.spec_from_file_location('ct_hook', ROOT / 'scripts/ct-hook.py')
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        self.assertEqual(hook.scope_args(['--scope', 'listed']), ['--scope', 'listed'])
        self.assertEqual(hook.scope_args(['--scope=listed']), ['--scope', 'listed'])
        for argv in ([], ['--scope'], ['--scope', 'list'], ['--scope', 'LISTED'], ['listed'], ['--scope=full']):
            with self.subTest(argv):
                self.assertEqual(hook.scope_args(argv), [])


if __name__ == '__main__':
    unittest.main()
