"""Exercise installation, execution, continuation, recheck and private export."""
import concurrent.futures
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import CATEGORIES, identity


class LifecycleTest(unittest.TestCase):
    def call(self, root, *args, env=None):
        return subprocess.run(list(args), cwd=root, text=True, capture_output=True, env=env and {**os.environ, **env})

    def install(self, root, mode='both'):
        return self.call(root, 'bash', str(ROOT / 'install.sh'), mode, str(root))

    def test_all_install_modes_preserve_user_content(self):
        for mode in ('claude', 'codex', 'cursor', 'both', 'plugin'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for name in ('CLAUDE.md', 'AGENTS.md'):
                    (root / name).write_text('Before\n<!-- clickthrough:start -->\nold\n<!-- clickthrough:end -->\nAfter\n')
                (root / '.claude').mkdir()
                (root / '.claude/settings.json').write_text('{"existing": true}')
                for _ in range(2):
                    result = self.install(root, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                for name in ('CLAUDE.md', 'AGENTS.md'):
                    self.assertTrue((root / name).read_text().startswith('Before\n'))
                    self.assertTrue((root / name).read_text().endswith('After\n'))
                self.assertTrue(json.loads((root / '.claude/settings.json').read_text())['existing'])
                for script in ('ct.py', 'ct_core.py', 'ct-new-run.py'):
                    self.assertTrue((root / '.clickthrough/bin' / script).is_file())
                self.assertIn('.clickthrough/proof/', (root / '.gitignore').read_text())
                self.assertTrue(list((root / '.clickthrough-backups').glob('*/manifest.json')))

    def test_malformed_markers_leave_project_unchanged(self):
        for content in ('prefix\n<!-- clickthrough:start -->\nprivate instructions\n',
                        '<!-- clickthrough:end -->\n<!-- clickthrough:start -->\n',
                        '<!-- clickthrough:start -->\n<!-- user-flow-qa:end -->\n'):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / 'CLAUDE.md').write_text(content)
                out = self.install(root)
                self.assertNotEqual(out.returncode, 0)
                self.assertEqual((root / 'CLAUDE.md').read_text(), content)
                self.assertFalse((root / '.agents').exists())

    def test_failed_install_restores_migrated_audit_and_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pack, root = base / 'pack', base / 'project'
            (pack / 'scripts').mkdir(parents=True)
            (pack / 'templates').mkdir()
            (pack / 'skills/ct-run').mkdir(parents=True)
            root.mkdir()
            shutil.copy2(ROOT / 'install.sh', pack / 'install.sh')
            shutil.copy2(ROOT / 'scripts/ct-install.py', pack / 'scripts/ct-install.py')
            shutil.copy2(ROOT / 'templates/rules-snippet.md', pack / 'templates/rules-snippet.md')
            (pack / 'skills/ct-run/SKILL.md').write_text('new skill')
            (root / '.userflow/bin').mkdir(parents=True)
            (root / '.userflow/bin/old-tool').write_text('keep old tool')
            (root / 'CLAUDE.md').write_text('keep user instructions')
            # Missing guide forces a failure after rules, skills and migration changed.
            out = self.call(root, 'bash', str(pack / 'install.sh'), 'both', str(root))
            self.assertNotEqual(out.returncode, 0)
            self.assertEqual((root / 'CLAUDE.md').read_text(), 'keep user instructions')
            self.assertEqual((root / '.userflow/bin/old-tool').read_text(), 'keep old tool')
            self.assertFalse((root / '.agents/skills/ct-run').exists())

    def test_parallel_starts_and_mode_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def start(mode):
                out = self.call(root, 'bash', str(ROOT / 'scripts/new-run.sh'), '--project', tmp, '--mode', mode, '--model', 'model"quoted')
                self.assertEqual(out.returncode, 0, out.stderr)
                return Path(out.stdout.strip())
            with concurrent.futures.ThreadPoolExecutor() as pool:
                paths = list(pool.map(start, ['discover', 'continue', 'fix', 'recheck', 'auto']))
            self.assertEqual(len(set(paths)), 5)
            for p in paths:
                self.assertEqual(json.loads((p / 'run.json').read_text())['model'], 'model"quoted')

    def git(self, root, *args):
        env = dict(os.environ, GIT_AUTHOR_NAME='Test Fixture', GIT_AUTHOR_EMAIL='fixture@example.com',
                   GIT_COMMITTER_NAME='Test Fixture', GIT_COMMITTER_EMAIL='fixture@example.com')
        out = subprocess.run(['git', '-c', 'commit.gpgsign=false', *args], cwd=root, env=env, text=True, capture_output=True)
        self.assertEqual(out.returncode, 0, out.stderr)

    def ready_project(self, root, git=False, files=None):
        """Install, register one flow, run it and reach READY. Returns (ct dir, runner, run id)."""
        tmp = str(root)
        if git:
            self.git(root, 'init', '-q')
        for name, text in (files or {}).items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        self.assertEqual(self.install(root).returncode, 0)
        ct = root / '.clickthrough'
        tests = root / 'clickthrough-tests'
        test = tests / 'F1.py'
        test.write_text("import json, os, sys, time\nfrom pathlib import Path\nif os.environ.get('CT_FIXTURE_CRASH'): sys.exit(3)\nif os.environ.get('CT_FIXTURE_HANG'): time.sleep(60)\nvalue=Path('value.txt').read_text()\nPath(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected':'saved value is correct','observed':value,'passed':value=='correct','case_ids':['S1-C1','G1-C1']}]))\n")
        (root / 'value.txt').write_text('correct')
        registry = {'version': 2, 'product': {'purpose': 'Read a saved value', 'intent_sources': ['value.txt']},
            'run': {'boot': 'none', 'base_url': 'local-files'}, 'personas': [{'id': 'P1'}],
            'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
            'surfaces': [{'id': 'S1', 'type': 'cli', 'source': 'both', 'location': 'read-value', 'cases': '.clickthrough/cases/S1.yaml'}],
            'goals': [{'id': 'G1', 'cases': '.clickthrough/cases/G1.yaml'}],
            'flows': [{'id': 'F1', 'goal': 'G1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal', 'status': 'untested', 'start': 'shell', 'surfaces': ['S1'], 'steps': [{'do': 'read saved value', 'see': 'correct'}], 'test_file': 'clickthrough-tests/F1.py'}]}
        (ct / 'cases').mkdir()
        for eid in ('S1', 'G1'):
            (ct / 'cases' / (eid + '.yaml')).write_text(yaml.safe_dump({'id': eid, 'cases': [{'id': eid + '-C1', 'flow': 'F1', 'expectation': 'saved value is correct', 'source': 'value.txt'}]}))
        (ct / 'coverage.yaml').write_text(yaml.safe_dump({'checks': [{'id': c, 'category': c, 'status': 'not_applicable', 'reason': 'fixture only tests a local read'} for c in CATEGORIES]}))
        source = identity(root)
        registry['inventory_review'] = {**source, 'reviewer': 'fixture reviewer', 'notes': 'one CLI command, all inputs reviewed'}
        (ct / 'inventory.json').write_text(json.dumps({**source, 'items': [{'kind': 'cli', 'what': 'read-value', 'where': 'clickthrough-tests/F1.py:1'}]}))
        (ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
        # READY needs a person's approval of P0 expectations and of the not-applicable
        # list (docs/approved-rules.md). Approving before the run also shows runs do not stale it.
        for what in (['cases', '--all'], ['plan']):
            out = self.call(root, sys.executable, str(ROOT / 'scripts/ct-approve.py'), *what, '--by', 'fixture approver')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        out = self.call(root, 'bash', str(ct / 'bin/new-run.sh'), '--project', tmp, '--mode', 'continue')
        self.assertEqual(out.returncode, 0, out.stderr)
        run_id = Path(out.stdout.strip()).name
        runner = str(ct / 'bin/ct.py')
        out = self.call(root, sys.executable, runner, 'resume')
        self.assertEqual(json.loads(out.stdout)['next_flows'], ['F1'])
        out = self.call(root, sys.executable, runner, 'run', '--flow', 'F1', '--run-id', run_id, '--target', 'local', '--environment', 'local fixture v1', '--update', '--', sys.executable, 'clickthrough-tests/F1.py')
        self.assertEqual(out.returncode, 0, out.stderr)
        out = self.call(root, sys.executable, str(ct / 'bin/ct-check.py'), '--json', '--require-ready')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual(json.loads(out.stdout)['verdict'], 'READY')
        return ct, runner, run_id

    def test_full_local_lifecycle_and_stale_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct, runner, run_id = self.ready_project(root)
            out = self.call(root, sys.executable, runner, 'status', '--save', '.clickthrough/runs/' + run_id + '/summary.json')
            self.assertEqual(out.returncode, 0, out.stderr)
            # A no-op recheck reuses receipts that are still valid (this used to list every flow).
            out = self.call(root, sys.executable, runner, 'recheck')
            self.assertEqual(json.loads(out.stdout)['next_flows'], [])
            (root / 'value.txt').write_text('broken')
            out = self.call(root, sys.executable, str(ct / 'bin/ct-check.py'), '--json', '--require-ready')
            self.assertEqual(out.returncode, 1)
            self.assertTrue(any('stale' in e for e in json.loads(out.stdout)['errors']))

    def summary(self, root, runner, action):
        out = self.call(root, sys.executable, runner, action)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_untouched_ready_project_has_nothing_to_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, runner, _ = self.ready_project(root)
            for action in ('status', 'resume'):
                result = self.summary(root, runner, action)
                self.assertEqual(result['next_flows'], [])
                self.assertEqual(result['untrusted_passes'], {})
                self.assertEqual(result['stale_flows'], [])
            result = self.summary(root, runner, 'recheck')
            self.assertEqual((result['next_flows'], result['reused_receipts']), ([], ['F1']))

    def test_stale_pass_is_listed_to_rerun_by_every_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, runner, _ = self.ready_project(root)
            (root / 'value.txt').write_text('changed product')
            for action in ('status', 'resume', 'recheck'):
                result = self.summary(root, runner, action)
                self.assertEqual(result['next_flows'], ['F1'], action)
                self.assertEqual(result['stale_flows'], ['F1'], action)
                self.assertIn('stale', ' '.join(result['untrusted_passes']['F1']), action)
                self.assertIn('F1', result['evidence_problems'], action)
                self.assertIn('1 flow', result['next_action'], action)
            self.assertEqual(self.summary(root, runner, 'recheck')['reused_receipts'], [])

    def test_pass_with_missing_receipt_is_listed_to_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct, runner, _ = self.ready_project(root)
            flow = yaml.safe_load((ct / 'flows.yaml').read_text())['flows'][0]
            (root / flow['last_run']['result']).unlink()
            result = self.summary(root, runner, 'resume')
            self.assertEqual(result['next_flows'], ['F1'])
            self.assertIn('F1', result['untrusted_passes'])

    def test_pass_whose_probes_did_not_verify_is_listed_to_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct, runner, _ = self.ready_project(root)
            # Stand in for a gate that reports unverified probes while the receipt is valid.
            (ct / 'bin/ct-check.py').write_text(
                'import json, subprocess, sys\n'
                'out = subprocess.run([sys.executable, %r] + sys.argv[1:], capture_output=True, text=True)\n'
                'data = json.loads(out.stdout)\n'
                'data["probes_not_verified"] = {"F1": "probe did not pass"}\n'
                'print(json.dumps(data))\n' % str(ROOT / 'scripts/ct-check.py'))
            result = self.summary(root, runner, 'resume')
            self.assertEqual(result['next_flows'], ['F1'])
            self.assertIn('probe did not pass', ' '.join(result['untrusted_passes']['F1']))
            self.assertEqual(result['stale_flows'], [])

    def gate(self, root, ct):
        out = self.call(root, sys.executable, str(ct / 'bin/ct-check.py'), '--json', '--require-ready')
        return out.returncode, json.loads(out.stdout)

    def test_ready_survives_committing_the_same_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct, _, _ = self.ready_project(root, git=True)
            self.git(root, 'add', '-A')
            self.git(root, 'commit', '-qm', 'record audit')
            code, result = self.gate(root, ct)
            self.assertEqual((code, result['verdict']), (0, 'READY'), result)

    def test_tracked_source_in_a_build_named_folder_makes_evidence_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct, _, _ = self.ready_project(root, git=True, files={'src/build/handler.py': 'VALUE = 1\n'})
            (root / 'src/build/handler.py').write_text('VALUE = 2\n')
            code, result = self.gate(root, ct)
            self.assertEqual(code, 1)
            self.assertTrue(any('stale' in e for e in result['errors']), result)

    def test_crashed_or_hung_rerun_replaces_the_earlier_pass(self):
        for env, timeout in (({'CT_FIXTURE_CRASH': '1'}, '30'), ({'CT_FIXTURE_HANG': '1'}, '1')):
            with self.subTest(env=env), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ct, runner, run_id = self.ready_project(root)
                out = self.call(root, sys.executable, runner, 'run', '--flow', 'F1', '--run-id', run_id, '--target', 'local',
                                '--environment', 'local fixture v1', '--timeout', timeout, '--update', '--',
                                sys.executable, 'clickthrough-tests/F1.py', env=env)
                self.assertNotEqual(out.returncode, 0)
                flow = yaml.safe_load((ct / 'flows.yaml').read_text())['flows'][0]
                self.assertEqual(flow['status'], 'fail', out.stderr)
                code, result = self.gate(root, ct)
                self.assertNotEqual(code, 0)
                self.assertNotEqual(result.get('verdict'), 'READY')

    def test_export_masks_nested_credentials_and_does_not_touch_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = {'password': 'fake-password', 'nested': {'api_key': 'fake-key'}, 'url': 'https://example.test/?token=fake-token', 'email': 'synthetic@example.test'}
            (root / 'input.json').write_text(json.dumps(original))
            out = self.call(root, sys.executable, str(ROOT / 'scripts/ct.py'), 'export', 'input.json', '--out', 'sanitized.json', '--redact-key', 'email', '--include-raw')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn('fake-', (root / 'sanitized.json').read_text())
            self.assertEqual(json.loads((root / 'input.json').read_text()), original)
            out = self.call(root, sys.executable, str(ROOT / 'scripts/ct.py'), 'export', 'input.json', '--out', '../escape.json')
            self.assertNotEqual(out.returncode, 0)


if __name__ == '__main__':
    unittest.main()
