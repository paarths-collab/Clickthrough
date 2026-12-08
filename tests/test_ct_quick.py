import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('quick', ROOT / 'scripts/ct_quick.py')
quick = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quick)


class QuickTests(unittest.TestCase):
    def test_configs_and_unsafe_paths(self):
        data = quick.read_config(ROOT / 'examples/quickstart/broken.json')
        self.assertEqual(len(data['flows']), 3)
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'config.json'
            for mutation in ('target', 'flow', 'path', 'assertion'):
                bad = json.loads(json.dumps(data))
                if mutation == 'target': bad['base_url'] = 'https://production.example.test'
                if mutation == 'flow': bad['flows'][0]['id'] = '../../escape'
                if mutation == 'path': bad['flows'][0]['steps'][0]['path'] = '//example.test'
                if mutation == 'assertion': bad['flows'][0]['steps'] = [{'action': 'reload'}]
                file.write_text(json.dumps(bad))
                with self.assertRaises(ValueError): quick.read_config(file)

    def test_missing_and_tampered_artifacts_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            artifacts = {}
            for suffix in ('png', 'zip', 'webm', 'json'):
                name = 'evidence.' + suffix
                (out / name).write_bytes(b'fixture')
                artifacts[name] = hashlib.sha256(b'fixture').hexdigest()
            report = {'status':'pass','flows':[{'id':'F001','status':'pass','artifacts':artifacts}]}
            (out / 'summary.json').write_text(json.dumps(report))
            quick.verify(out)
            (out / 'evidence.png').write_bytes(b'changed')
            with self.assertRaises(ValueError): quick.verify(out)
            (out / 'evidence.png').write_bytes(b'fixture')
            del artifacts['evidence.webm']
            (out / 'summary.json').write_text(json.dumps(report))
            with self.assertRaises(ValueError): quick.verify(out)

    def test_report_escapes_content_and_preserves_removed_flows(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = {'status':'fail','mode':'local','config_sha256':'abc','flows':[{'id':'F001','title':'<script>alert(1)</script>','status':'fail','error':'<img src=x>', 'steps':[]}]}
            report['changes'] = quick.compare(report, {'flows':[{'id':'F002','status':'pass'}]})
            self.assertEqual(report['changes'][1]['after'], 'removed')
            quick.save_report(Path(tmp), report)
            page = (Path(tmp) / 'report.html').read_text()
            self.assertNotIn('<script>', page)
            self.assertIn('&lt;script&gt;', page)

    def test_sandbox_has_no_network_or_host_credentials(self):
        cmd = quick.docker_command(Path('/project'), Path('/project/config.json'), Path('/out'), 'image')
        for flag in ('--network=none','--read-only','--cap-drop=ALL','--security-opt=no-new-privileges'):
            self.assertIn(flag, cmd)
        self.assertNotIn('--privileged', cmd)
        self.assertNotIn('/var/run/docker.sock', ' '.join(cmd))

class GuardTests(unittest.TestCase):
    def test_changed_or_deleted_protected_test_is_flagged(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def run(*cmd): return subprocess.run(cmd, cwd=root, text=True, capture_output=True)
            run('git','init','-q')
            (root / 'checks.py').write_text('assert True\n')
            run('git','add','checks.py')
            # Synthetic repository only; no publishing.
            env = dict(__import__('os').environ, GIT_AUTHOR_NAME='Test Fixture', GIT_AUTHOR_EMAIL='fixture@example.com', GIT_COMMITTER_NAME='Test Fixture', GIT_COMMITTER_EMAIL='fixture@example.com')
            subprocess.run(['git','-c','commit.gpgsign=false','commit','-qm','test fixture'], cwd=root, env=env, check=True)
            command = (__import__('sys').executable, str(ROOT / 'scripts/ct-guard.py'), '--base','HEAD','--path','checks.py')
            self.assertEqual(run(*command).returncode, 0)
            (root / 'checks.py').write_text('# skipped\n')
            self.assertEqual(run(*command).returncode, 1)
            (root / 'checks.py').unlink()
            self.assertEqual(run(*command).returncode, 1)


if __name__ == '__main__': unittest.main()
