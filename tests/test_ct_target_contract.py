"""The runner's target contract (scripts/ct_core.py run_guard, scripts/ct.py run and record).

A target's `data:` rule decides what may run there, whatever the target is called; `local` means this
machine; and the test is told which target and URL it runs against."""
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
from ct_core import identity, read_registry, run_guard  # noqa: E402

# Writes what it was told into its observation, so the receipt shows it.
TEST = ("import json, os\nfrom pathlib import Path\n"
        "seen = {k: os.environ.get(k) for k in ('CT_TARGET', 'CT_BASE_URL')}\n"
        "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'told where it runs', "
        "'observed': json.dumps(seen), 'passed': True}]))\n"
        "Path('.clickthrough/runs/ran.marker').write_text('ran')\n")
PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 16


class TargetContractTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def project(self, targets, flow_extra=None, base_url='http://127.0.0.1:4318'):
        root = self.root
        (root / 'clickthrough-tests').mkdir(exist_ok=True)
        (root / 'clickthrough-tests/F1.py').write_text(TEST)
        (root / 'app.txt').write_text('the product\n')
        flow = {'id': 'F1', 'status': 'untested', 'test_file': 'clickthrough-tests/F1.py', **(flow_extra or {})}
        registry = {'version': 2, 'run': {'base_url': base_url}, 'targets': targets, 'flows': [flow]}
        (root / '.clickthrough/runs/R1/evidence').mkdir(parents=True, exist_ok=True)
        (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))
        (root / '.clickthrough/runs/R1/run.json').write_text(json.dumps({'run_id': 'R1', **identity(root)}))

    def ct(self, *args, env=None):
        return subprocess.run([sys.executable, str(ROOT / 'scripts/ct.py'), '--project', str(self.root), *args],
                              cwd=self.root, text=True, capture_output=True, timeout=120, env={**os.environ, **(env or {})})

    def run_flow(self, target='local', env=None):
        return self.ct('run', '--flow', 'F1', '--run-id', 'R1', '--target', target, '--environment', 'fixture', '--update',
                       '--', sys.executable, 'clickthrough-tests/F1.py', env=env)

    def record_flow(self, target='local'):
        shot = self.root / '.clickthrough/runs/R1/shot.png'
        shot.write_bytes(PNG)
        (self.root / 'obs.json').write_text(json.dumps({'tool': 'browser', 'steps': [{'do': 'open', 'saw': 'home'}],
                                                        'assertions': [{'expected': 'x', 'observed': 'x', 'passed': True, 'capture': '.clickthrough/runs/R1/shot.png'}]}))
        return self.ct('record', '--flow', 'F1', '--run-id', 'R1', '--target', target, '--environment', 'fixture',
                       '--observations', 'obs.json', '--artifact', '.clickthrough/runs/R1/shot.png')

    def assert_refused(self, out, *words):
        self.assertNotEqual(out.returncode, 0, out.stdout)
        for word in words:
            self.assertIn(word, out.stderr)
        self.assertFalse((self.root / '.clickthrough/runs/ran.marker').exists(), 'the test ran')
        self.assertEqual(list((self.root / '.clickthrough/runs/R1/evidence').glob('*/result.json')), [])
        self.assertEqual(read_registry(self.root)['flows'][0]['status'], 'untested')

    def local(self, **extra):
        return {'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture', **extra}

    def test_a_read_only_target_refuses_a_flow_without_read_only_whatever_its_name(self):
        staging = {'name': 'staging', 'url': 'https://staging.example.test', 'data': 'read-only', 'confirmed_by': 'fixture'}
        self.project([self.local(), staging])
        self.assert_refused(self.run_flow('staging'), 'read_only')
        self.assert_refused(self.record_flow('staging'), 'read_only')
        self.project([self.local(data='read-only')])
        self.assert_refused(self.run_flow(), 'read_only')

    def test_a_read_only_flow_runs_on_a_read_only_target(self):
        staging = {'name': 'staging', 'url': 'https://staging.example.test', 'data': 'read-only', 'confirmed_by': 'fixture'}
        self.project([staging], flow_extra={'read_only': True})
        out = self.run_flow('staging')
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_a_data_rule_that_is_not_one_of_the_two_is_refused(self):
        self.project([self.local(data='writable')])
        self.assert_refused(self.run_flow(), "data: 'writable'", 'writable-test', 'read-only')
        self.assert_refused(self.record_flow(), 'writable-test, read-only')

    def test_local_means_this_machine(self):
        for target, base in ((self.local(url='https://app.example.com'), 'http://127.0.0.1:4318'),
                             (self.local(), 'https://app.example.com')):
            with self.subTest(target=target, base=base):
                self.project([target], base_url=base)
                self.assert_refused(self.run_flow(), 'app.example.com', 'not this machine')
                self.assert_refused(self.record_flow(), 'not this machine')

    def test_local_means_this_machine_however_the_url_is_written(self):
        # A client reads the scheme case-insensitively, ignores surrounding space and takes //host as a host.
        for url in ('HTTPS://app.example.com', 'Http://app.example.com:8080/', ' https://app.example.com',
                    '//app.example.com'):
            with self.subTest(url=url):
                self.project([self.local(url=url)])
                self.assert_refused(self.run_flow(), 'app.example.com', 'not this machine')
                with self.assertRaisesRegex(ValueError, 'not this machine'):
                    run_guard(self.root, read_registry(self.root), 'F1', 'local', 'R1')

    def test_a_url_variable_that_is_set_but_empty_is_refused(self):
        # What a missing CI secret expands to: there is no URL, so the test must not run against a default.
        staging = {'name': 'staging', 'url': '$CT_FIXTURE_STAGING_URL', 'data': 'writable-test', 'confirmed_by': 'fixture'}
        self.project([self.local(), staging])
        self.assert_refused(self.run_flow('staging', env={'CT_FIXTURE_STAGING_URL': '',
                                                          'CT_BASE_URL': 'https://staging.example.test'}), 'empty')
        self.project([self.local(url='${CT_FIXTURE_LOCAL_URL}')])
        self.assert_refused(self.run_flow(env={'CT_FIXTURE_LOCAL_URL': ' '}), 'empty')

    def test_a_variable_set_but_empty_inside_a_longer_url_is_refused(self):
        staging = {'name': 'staging', 'url': 'https://$CT_FIXTURE_STAGING_HOST/app', 'data': 'writable-test',
                   'confirmed_by': 'fixture'}
        self.project([self.local(), staging])
        self.assert_refused(self.run_flow('staging', env={'CT_FIXTURE_STAGING_HOST': ''}), 'empty')
        out = self.run_flow('staging', env={'CT_FIXTURE_STAGING_HOST': 's.example.test'})
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_a_local_url_a_browser_reads_as_another_host_is_refused(self):
        # Python reads the host after the last @ (127.0.0.1); a browser reads \ as / and goes to prod.example.com.
        for url in ('https://prod.example.com\\@127.0.0.1:8443/', 'http://prod.example.com\\@localhost',
                    'http://127.0.0.1\t.prod.example.com/', '\x01https://prod.example.com', 'ht\ttps://prod.example.com',
                    'https\n://prod.example.com'):
            with self.subTest(url=url):
                self.project([self.local(url=url)])
                self.assert_refused(self.run_flow(), 'not this machine')

    def test_the_test_is_told_the_target_and_its_declared_url_not_the_shells(self):
        self.project([self.local(url='$CT_FIXTURE_LOCAL_URL')])
        # An unset variable leaves nothing to check or to tell the test: refused.
        self.assert_refused(self.run_flow(), 'not set')
        env = {'CT_FIXTURE_LOCAL_URL': 'http://127.0.0.1:4318', 'CT_BASE_URL': 'https://elsewhere.example.com',
               'CT_TARGET': 'production'}
        out = self.run_flow(env=env)
        self.assertEqual(out.returncode, 0, out.stderr)
        receipt = json.loads((self.root / read_registry(self.root)['flows'][0]['last_run']['result']).read_text())
        self.assertEqual(json.loads(receipt['assertions'][0]['observed']),
                         {'CT_TARGET': 'local', 'CT_BASE_URL': 'http://127.0.0.1:4318'})
        self.assertEqual(receipt['environment']['base_url'], '$CT_FIXTURE_LOCAL_URL')

    def test_without_a_url_an_inherited_base_url_is_not_passed_on(self):
        self.project([self.local()], base_url=None)
        out = self.run_flow(env={'CT_BASE_URL': 'https://elsewhere.example.com'})
        self.assertEqual(out.returncode, 0, out.stderr)
        receipt = json.loads((self.root / read_registry(self.root)['flows'][0]['last_run']['result']).read_text())
        self.assertEqual(json.loads(receipt['assertions'][0]['observed']), {'CT_TARGET': 'local', 'CT_BASE_URL': None})
        self.assertNotIn('base_url', receipt['environment'])

    def test_a_stated_deployed_revision_is_recorded_and_repeated_by_the_gate(self):
        self.project([self.local(), {'name': 'staging', 'url': 'https://staging.example.test', 'data': 'writable-test',
                                     'confirmed_by': 'fixture'}])
        refused = self.ct('run', '--flow', 'F1', '--run-id', 'R1', '--target', 'local', '--environment', 'fixture',
                          '--deployed-revision', 'abc123', '--', sys.executable, 'clickthrough-tests/F1.py')
        self.assert_refused(refused, 'staging or production')
        for how in ('run', 'record'):
            with self.subTest(how=how):
                if how == 'run':
                    out = self.ct('run', '--flow', 'F1', '--run-id', 'R1', '--target', 'staging', '--environment', 'fixture',
                                  '--deployed-revision', 'abc123', '--update', '--', sys.executable, 'clickthrough-tests/F1.py')
                else:
                    shot = self.root / '.clickthrough/runs/R1/shot.png'
                    shot.write_bytes(PNG)
                    (self.root / '.clickthrough/runs/R1/obs.json').write_text(json.dumps({
                        'tool': 'browser', 'steps': [{'do': 'open', 'saw': 'home'}],
                        'assertions': [{'expected': 'x', 'observed': 'x', 'passed': True, 'capture': '.clickthrough/runs/R1/shot.png'}]}))
                    out = self.ct('record', '--flow', 'F1', '--run-id', 'R1', '--target', 'staging', '--environment',
                                  'fixture', '--deployed-revision', 'abc123', '--observations', '.clickthrough/runs/R1/obs.json',
                                  '--artifact', '.clickthrough/runs/R1/shot.png', '--update')
                self.assertEqual(out.returncode, 0, out.stderr)
                receipt = json.loads((self.root / read_registry(self.root)['flows'][0]['last_run']['result']).read_text())
                self.assertEqual(receipt['environment']['deployed_revision'], 'abc123')
                gate = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-check.py'), '--file',
                                       str(self.root / '.clickthrough/flows.yaml'), '--json'], cwd=self.root, text=True,
                                      capture_output=True, timeout=120)
                self.assertEqual(json.loads(gate.stdout)['deployed_revisions_stated_by_caller'], {'F1': 'abc123'})

    def test_a_direct_caller_of_run_guard_cannot_skip_the_declared_target(self):
        self.project([self.local(), {'name': 'staging', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                     flow_extra={'target': 'staging'})
        with self.assertRaisesRegex(ValueError, "declared for target staging, not local"):
            run_guard(self.root, read_registry(self.root), 'F1', 'local', 'R1')


if __name__ == '__main__':
    unittest.main()
