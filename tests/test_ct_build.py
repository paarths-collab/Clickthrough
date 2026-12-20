"""Build provenance end to end: ct.py build, ct.py run, the listed-scope gate and the Stop hook.

The fixture's "app" is a file: run.build.command records the source hash it built in .clickthrough/served-build
(outside the product), and run.build.served reads it back, as `docker inspect` reads the image of the container
that answers. Each test changes one link of the chain (the source, what answers, the record) and checks that
nothing counts as a pass of this source unless a build of this exact source answered it (docs/build-provenance.md).
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import BUILD_FIXTURE  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
import ct_build  # noqa: E402
from ct_core import identity  # noqa: E402

LISTED_READY = 'LISTED FLOWS READY ('
TEST = ("import json, os\nfrom pathlib import Path\nvalue=Path('value.txt').read_text()\n"
        "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected':'saved value is correct',"
        "'observed':value,'passed':value=='correct'}]))\n"
        "if os.environ.get('CT_FIXTURE_SWAP'):\n"
        "    Path('.clickthrough/served-build').write_text('sha256:another-build')\n"
        "raise SystemExit(0 if value=='correct' else 1)\n")


class BuildProvenanceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ct = self.root / '.clickthrough'
        self.env = {k: v for k, v in os.environ.items() if k not in ('CLAUDE_PROJECT_DIR', 'CT_FIXTURE_SWAP')}
        self.git('init', '-q')
        out = self.call('bash', str(ROOT / 'install.sh'), 'both', str(self.root))
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        (self.root / 'clickthrough-tests/F1.py').write_text(TEST)
        (self.root / 'value.txt').write_text('correct')
        (self.root / '.gitignore').write_text((self.root / '.gitignore').read_text() + 'secret.env\n')
        (self.root / 'secret.env').write_text('ignored by git, so not product\n')
        self.write_registry(dict(BUILD_FIXTURE))
        self.git('add', '-A')
        self.git('-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'fixture')
        out = self.call(sys.executable, str(self.ct / 'bin/ct-approve.py'), 'plan', '--by', 'fixture approver')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, *args, env=None):
        return subprocess.run(list(args), cwd=self.root, text=True, capture_output=True, env=env or self.env)

    def git(self, *args):
        out = self.call('git', *args)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def write_registry(self, build):
        registry = {'version': 2, 'product': {'purpose': 'Read a saved value', 'intent_sources': ['value.txt']},
                    'run': {'boot': 'none', 'base_url': 'local-files', **({'build': build} if build else {})},
                    'personas': [{'id': 'P1'}],
                    'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                    'flows': [{'id': 'F1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal', 'status': 'untested',
                               'start': 'shell', 'steps': [{'do': 'read saved value', 'see': 'correct'}],
                               'test_file': 'clickthrough-tests/F1.py'}]}
        (self.ct / 'flows.yaml').write_text(yaml.safe_dump(registry))

    def build(self):
        out = self.call(sys.executable, str(self.ct / 'bin/ct.py'), 'build')
        return out

    def run_flow(self, env=None):
        out = self.call('bash', str(self.ct / 'bin/new-run.sh'), '--project', str(self.root), '--mode', 'continue')
        self.assertEqual(out.returncode, 0, out.stderr)
        run_id = Path(out.stdout.strip()).name
        return self.call(sys.executable, str(self.ct / 'bin/ct.py'), 'run', '--flow', 'F1', '--run-id', run_id,
                         '--target', 'local', '--environment', 'local fixture', '--update', '--',
                         sys.executable, 'clickthrough-tests/F1.py', env=env)

    def report(self):
        out = self.call(sys.executable, str(self.ct / 'bin/ct-check.py'), '--scope', 'listed', '--json')
        return json.loads(out.stdout.strip().splitlines()[-1])

    def receipt(self):
        registry = yaml.safe_load((self.ct / 'flows.yaml').read_text())
        return json.loads((self.root / registry['flows'][0]['last_run']['result']).read_text())

    def hook(self):
        payload = {'session_id': 's1', 'cwd': str(self.root), 'hook_event_name': 'Stop', 'stop_hook_active': False}
        out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-hook.py'), '--scope', 'listed'], cwd=self.root,
                             text=True, capture_output=True, env=self.env, input=json.dumps(payload))
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def ready(self):
        out = self.build()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        out = self.run_flow()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertTrue(self.report()['verdict'].startswith(LISTED_READY), self.report())

    # ---- fingerprint, build, identify ------------------------------------------------------------------------
    def test_build_snapshots_uncommitted_and_untracked_source_and_records_provenance(self):
        (self.root / 'value.txt').write_text('correct')  # unchanged
        (self.root / 'new.py').write_text("print('untracked, not ignored')\n")
        (self.root / 'README.md').write_text('uncommitted edit\n')
        out = self.build()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        summary = json.loads(out.stdout)
        self.assertEqual(summary['source_sha256'], identity(self.root)['product_sha256'])
        self.assertEqual(summary['serving_now'], summary['artifact'])
        current = json.loads((self.ct / 'builds/current.json').read_text())
        record = json.loads((self.root / current['record']).read_text())
        src = self.root / record['snapshot']
        self.assertEqual((src / 'README.md').read_text(), 'uncommitted edit\n')
        self.assertTrue((src / 'new.py').is_file())
        self.assertFalse((src / 'secret.env').exists(), 'a file Git ignores is not product and is not copied')
        self.assertFalse((src / '.clickthrough').exists(), 'the audit folder is not product')
        statement = record['provenance']
        self.assertEqual((statement['_type'], statement['predicateType']),
                         ('https://in-toto.io/Statement/v1', 'https://slsa.dev/provenance/v1'))
        dependency = statement['predicate']['buildDefinition']['resolvedDependencies'][0]
        self.assertEqual(dependency['digest'], {'sha256': record['source_sha256']})
        # Snapshots never show up as untracked files of the project.
        self.assertNotIn('builds/', self.git('status', '--porcelain', '--untracked-files=all'))

    def test_a_failed_build_records_nothing(self):
        self.write_registry(dict(BUILD_FIXTURE, command='echo compiling; exit 3'))
        out = self.build()
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('the build command exited with code 3; nothing was recorded as built', out.stderr)
        self.assertFalse((self.ct / 'builds/current.json').exists())

    def test_an_artifact_command_that_prints_nothing_records_nothing(self):
        self.write_registry(dict(BUILD_FIXTURE, artifact='true'))
        out = self.build()
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('run.build.artifact `true` must exit 0 and print one line', out.stderr)
        self.assertFalse((self.ct / 'builds/current.json').exists())

    # ---- verify and bind -------------------------------------------------------------------------------------
    def test_a_build_of_this_source_answering_is_listed_flows_ready(self):
        self.ready()
        block = self.receipt()['build']
        self.assertTrue(block['verified'])
        self.assertEqual(block['source_sha256'], self.receipt()['product_sha256'])
        self.assertEqual(block['artifact'], block['served_before'])
        self.assertEqual(block['artifact'], block['served_after'])
        self.assertIn('each answered by a verified build of this source', self.report()['verdict'])
        self.assertEqual(self.hook(), {})

    def test_source_changed_after_the_build_cannot_be_run_or_counted(self):
        # The S1 case of the real-application validation: the source changes, the running app does not.
        self.ready()
        (self.root / 'value.txt').write_text('correct')
        (self.root / 'app.py').write_text("raise SystemExit('broken handler')\n")
        out = self.run_flow()
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('the source changed after the last build', out.stderr)
        report = self.report()
        self.assertTrue(report['verdict'].startswith('CANNOT TELL'), report)
        self.assertNotIn(LISTED_READY, report['verdict'])
        self.assertIs(report['build']['latest_build_source_current'], False)
        # The hook names the build as the first step, since ct.py run refuses until then.
        result = self.hook()
        self.assertEqual(result.get('decision'), 'block', result)
        self.assertIn('ct.py build` (the source changed after the last build', result['reason'])
        # Rebuilding from the changed source makes runs possible again.
        self.ready()
        self.assertIs(self.report()['build']['latest_build_source_current'], True)

    def test_another_build_answering_cannot_be_run(self):
        self.ready()
        (self.ct / 'served-build').write_text('sha256:release-image')
        out = self.run_flow()
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('runs sha256:release-image, not the build of this source', out.stderr)

    def test_no_build_recorded_cannot_be_run(self):
        out = self.run_flow()
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('no build of this source is recorded: run `ct.py build`', out.stderr)
        self.assertTrue(self.report()['verdict'].startswith('CANNOT TELL'))

    def test_the_app_changing_during_the_test_does_not_count(self):
        self.ready()
        (self.root / 'README.md').write_text('a new version\n')
        self.assertEqual(self.build().returncode, 0)
        out = self.run_flow(env={**self.env, 'CT_FIXTURE_SWAP': '1'})
        self.assertIn('the app changed while the test ran', out.stderr)
        block = self.receipt()['build']
        self.assertFalse(block['verified'])
        report = self.report()
        self.assertTrue(report['verdict'].startswith('CANNOT TELL'), report)
        self.assertIn('the app changed while the test ran', report['build']['unproven']['F1'])
        result = self.hook()
        self.assertEqual(result.get('decision'), 'block', result)
        self.assertIn('cannot tell whether the app that answered is a build of the current source', result['reason'])
        self.assertIn('ct.py build', result['reason'])
        self.assertEqual(self.hook(), {}, 'the same state never blocks twice')

    def test_a_tampered_build_record_does_not_count(self):
        self.ready()
        current = json.loads((self.ct / 'builds/current.json').read_text())
        record = self.root / current['record']
        record.write_text(record.read_text().replace('"artifact": "', '"artifact": "x'))
        report = self.report()
        self.assertTrue(report['verdict'].startswith('CANNOT TELL'), report)
        self.assertIn('the build record changed after the run', report['build']['unproven']['F1'])
        out = self.run_flow()
        self.assertIn('the provenance record changed after ct.py build wrote it', out.stderr)

    def test_without_run_build_the_listed_gate_cannot_tell_and_the_hook_says_why_once(self):
        self.write_registry(None)
        out = self.call(sys.executable, str(self.ct / 'bin/ct-approve.py'), 'plan', '--by', 'fixture approver')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        out = self.run_flow()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertNotIn('build', self.receipt())
        report = self.report()
        self.assertTrue(report['verdict'].startswith('CANNOT TELL'), report)
        self.assertIn('run.build is not declared', report['build']['problem'])
        result = self.hook()
        self.assertEqual(result.get('decision'), 'block', result)
        self.assertIn('declare run.build', result['reason'])
        self.assertEqual(self.hook(), {})


class SnapshotTest(unittest.TestCase):
    """The snapshot hashes like the product fingerprint, nested repositories and submodules included."""

    def git(self, root, *args):
        out = subprocess.run(['git', '-C', str(root), '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid',
                              *args], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def test_nested_repository_and_unchecked_out_submodule(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'app'
            (root / 'themes/casper').mkdir(parents=True)  # a submodule that is not checked out: an empty folder
            (root / 'app.py').write_text("print('app')\n")
            self.git(root, 'init', '-q')
            self.git(root, 'add', 'app.py')
            self.git(root, 'update-index', '--add', '--cacheinfo', '160000,' + 'a' * 40 + ',themes/casper')
            self.git(root, 'commit', '-qm', 'app')
            nested = root / 'vendor/lib'
            nested.mkdir(parents=True)
            (nested / 'lib.py').write_text("VALUE = 1\n")
            self.git(nested, 'init', '-q')
            self.git(nested, 'add', '-A')
            self.git(nested, 'commit', '-qm', 'lib')
            (nested / 'lib.py').write_text("VALUE = 2  # uncommitted in the nested repository\n")
            dest = Path(tmp) / 'snapshot'
            sha, _ = ct_build.snapshot(root, dest)
            self.assertEqual(sha, identity(root)['product_sha256'])
            self.assertEqual((dest / 'vendor/lib/lib.py').read_text(), "VALUE = 2  # uncommitted in the nested repository\n")
            self.assertTrue((dest / 'themes/casper').is_dir())
            self.assertFalse((dest / 'vendor/lib/.git').exists())
            (nested / 'lib.py').write_text("VALUE = 3\n")
            self.assertNotEqual(sha, identity(root)['product_sha256'], 'a change in the nested repository is a change')


class DockerPortTest(unittest.TestCase):
    def test_publishes_reads_docker_ps_ports(self):
        for ports, port, expected in (
                ('127.0.0.1:3101->3000/tcp', 3101, True),
                ('0.0.0.0:3101->3000/tcp, [::]:3101->3000/tcp', 3101, True),
                ('127.0.0.1:31010->3000/tcp', 3101, False),
                ('3000/tcp', 3000, False),
                ('0.0.0.0:8000-8010->8000-8010/tcp', 8005, True),
                ('0.0.0.0:8000-8010->8000-8010/tcp', 8011, False),
                ('', 80, False)):
            with self.subTest(ports=ports, port=port):
                self.assertEqual(ct_build.publishes(ports, port), expected)

    def test_docker_needs_a_base_url_on_this_machine(self):
        with self.assertRaisesRegex(ct_build.BuildProblem, 'not on this machine'):
            ct_build.served_by_docker('https://staging.example.invalid')


if __name__ == '__main__':
    unittest.main()
