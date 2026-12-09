"""Isolation declared on a target (scripts/ct_isolate.py): the block's rules, the environment the test gets,
the sandbox profile, the verdict on what the in-sandbox check saw, and `ct.py run` with it.

Runs on every OS. The real sandbox-exec runs are in test_ct_isolate_real.py."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ct_isolate  # noqa: E402
from _support import scaled  # noqa: E402

RUNNER = str(ROOT / 'scripts/ct.py')
PARALLEL = str(ROOT / 'scripts/ct-parallel.py')

# Writes the NAMES of its variables (never values) to the evidence folder, and passes unless told to fail.
NAMES_TEST = r'''
import json, os, sys
from pathlib import Path
Path(os.environ['CT_EVIDENCE_DIR'], 'env-names.json').write_text(json.dumps(sorted(os.environ)))
ok = os.environ.get('CT_FIXTURE_FAIL') is None and 'FAKE_SECRET' not in os.environ
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'fixture ran', 'observed': 'ran', 'passed': ok}]))
'''


def registry_with(isolation=None, flows=('F1',)):
    target = {'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}
    if isolation is not None:
        target['isolation'] = isolation
    return {'version': 2, 'targets': [target],
            'flows': [{'id': f, 'status': 'untested', 'test_file': f'clickthrough-tests/{f}.py'} for f in flows]}


class PolicyTest(unittest.TestCase):
    def pol(self, block):
        return ct_isolate.policy(registry_with(block), 'local')

    def refused(self, block, words):
        with self.assertRaises(ValueError) as caught:
            self.pol(block)
        self.assertIn(words, str(caught.exception))

    def test_no_block_is_no_policy(self):
        self.assertIsNone(ct_isolate.policy(registry_with(), 'local'))
        self.assertIsNone(ct_isolate.policy({}, 'local'))

    def test_env_is_required_and_has_no_default(self):
        self.refused({}, 'explicit env')
        self.refused({'mechanism': 'env-only'}, 'there is no default')
        self.assertEqual(self.pol({'env': []}), {'env': [], 'mechanism': 'env-only'})
        self.assertEqual(self.pol({'env': ['A', 'A', 'B']})['env'], ['A', 'B'])

    def test_names_only_and_never_code_loading_ones(self):
        self.refused({'env': 'A'}, 'list of environment variable NAMES')
        self.refused({'env': ['A=1']}, 'not a variable name')
        for name in ('NODE_OPTIONS', 'PYTHONPATH', 'LD_PRELOAD', 'DYLD_INSERT_LIBRARIES', 'BASH_ENV'):
            with self.subTest(name=name):
                self.refused({'env': [name]}, 'loads other code')

    def test_unknown_and_unbuilt_options_are_refused(self):
        self.refused({'env': [], 'extra': 1}, "unknown key 'extra'")
        self.refused({'env': [], 'mechanism': 'docker'}, 'docker mechanism is not built')
        self.refused({'env': [], 'mechanism': 'bwrap'}, 'bwrap mechanism (Linux) is not built')
        self.refused({'env': [], 'mechanism': 'chroot'}, 'mechanism must be')
        self.refused({'env': [], 'limits': {'memory': '2g'}}, 'does not cap CPU or memory')
        self.refused({'env': [], 'image': 'x'}, 'not built')
        self.refused([], 'must be a mapping')

    def test_env_only_takes_no_sandbox_options(self):
        for key in ('network', 'read', 'write', 'hide'):
            with self.subTest(key=key):
                self.refused({'env': [], key: []}, 'env-only hides no file and blocks no network')

    def test_sandbox_needs_an_explicit_network(self):
        self.refused({'env': [], 'mechanism': 'sandbox-exec'}, 'network is required')
        self.refused({'env': [], 'mechanism': 'auto', 'network': 'some'}, 'network is required')
        pol = self.pol({'env': ['A'], 'mechanism': 'sandbox-exec', 'network': 'none'})
        self.assertEqual(pol, {'env': ['A'], 'mechanism': 'sandbox-exec', 'network': 'none', 'read': [], 'write': [],
                               'hide': []})


class ChildEnvTest(unittest.TestCase):
    def test_only_base_listed_and_runner_names_pass(self):
        env = {'PATH': '/bin', 'HOME': '/h', 'A': '1', 'FAKE_SECRET': 's', 'AWS_SECRET_ACCESS_KEY': 'k',
               'CT_EVIDENCE_DIR': '/e', 'CT_FLOW_ID': 'F1', 'NODE_OPTIONS': '--require x'}
        child, passed, unset, withheld = ct_isolate.child_env({'env': ['A', 'MISSING']}, env)
        self.assertEqual(child, {'PATH': '/bin', 'HOME': '/h', 'A': '1', 'CT_EVIDENCE_DIR': '/e', 'CT_FLOW_ID': 'F1'})
        self.assertEqual((passed, unset, withheld), (['A'], ['MISSING'], 3))

    def test_base_names_are_the_ones_ct_env_gives_the_stack(self):
        self.assertEqual(ct_isolate.BASE_ENV, ct_isolate._ct_env().BASE_ENV)
        self.assertEqual(set(ct_isolate.BASE_ENV) & set(ct_isolate.CODE_LOADING_ENV), set())


def fake_executable(folder, name, body):
    path = Path(folder) / name
    path.write_text('#!/bin/sh\n' + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


class ResolveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.root = self.tmp / 'project'
        self.root.mkdir()
        original = ct_isolate.SANDBOX_EXEC
        self.addCleanup(setattr, ct_isolate, 'SANDBOX_EXEC', original)
        # Runs the command unwrapped: the check then sees the host as it is.
        ct_isolate.SANDBOX_EXEC = fake_executable(self.tmp, 'sandbox-exec', 'shift 2\n[ "$1" = "--" ] && shift\nexec "$@"\n')

    def plan(self, base_url='http://127.0.0.1:4173', **block):
        pol = ct_isolate.policy(registry_with({'env': [], 'mechanism': 'sandbox-exec', 'network': 'loopback', **block}), 'local')
        return ct_isolate.resolve(pol, self.root, base_url, platform='darwin')

    def refused(self, words, base_url='http://127.0.0.1:4173', **block):
        with self.assertRaises(ValueError) as caught:
            self.plan(base_url, **block)
        self.assertIn(words, str(caught.exception))

    def test_sandbox_exec_and_auto_are_macos_only(self):
        pol = {'env': [], 'mechanism': 'auto', 'network': 'none', 'read': [], 'write': [], 'hide': []}
        with self.assertRaises(ValueError) as caught:
            ct_isolate.resolve(pol, self.root, None, platform='linux')
        self.assertIn('found no sandbox here', str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            ct_isolate.resolve({**pol, 'mechanism': 'sandbox-exec'}, self.root, None, platform='linux')
        self.assertIn('macOS only', str(caught.exception))
        self.assertEqual(ct_isolate.resolve({'env': [], 'mechanism': 'env-only'}, self.root, None, platform='linux')['mechanism'],
                         'env-only')

    def test_a_missing_sandbox_exec_is_refused_not_skipped(self):
        ct_isolate.SANDBOX_EXEC = str(self.tmp / 'absent')
        self.refused('not on this machine')

    def test_paths_that_would_undo_the_isolation_are_refused(self):
        home = os.path.realpath(os.path.expanduser('~'))
        self.refused('does not exist', read=[str(self.tmp / 'nowhere')])
        self.refused('not an absolute path', read=['relative/path'])
        self.refused('is HOME or a folder holding it', read=['~'])
        self.refused('is HOME or a folder holding it', read=[os.path.dirname(home)])
        self.refused('is HOME or a folder holding it', write=['/'])
        self.refused('inside the project', write=[str(self.root)])
        (self.root / 'sub').mkdir()
        self.refused('inside the project', write=[str(self.root / 'sub')])
        self.refused('quote, backslash or control', read=['/tmp/a"b'])
        self.refused('relative to the project', hide=['/etc/passwd'])
        self.refused('inside the project', hide=['../outside'])
        for name in ('.ssh', '.aws'):
            path = Path(home) / name
            if path.exists():
                self.refused('credential path', read=[str(path)])
        docker = self.tmp / 'docker.sock'
        docker.write_text('')
        self.refused('reaches Docker', read=[str(docker)])

    def test_loopback_to_a_remote_target_is_refused(self):
        self.refused('cannot reach', base_url='https://staging.example.com')
        self.assertEqual(self.plan(base_url=None)['port'], None)
        self.assertEqual(self.plan()['port'], 4173)

    def test_profile_hides_home_limits_writes_and_denies_services(self):
        (self.root / '.env').write_text('SECRET=1')
        plan = self.plan(hide=['.env'])
        text = ct_isolate.profile(plan, '/ev', '/tmpdir')
        home = os.path.realpath(os.path.expanduser('~'))
        self.assertIn(f'(deny file-read* (subpath "{home}")', text)
        self.assertIn(f'(subpath "{self.root}")', text)
        self.assertIn(f'(deny file-read* (subpath "{self.root}/.env"))', text)
        # Later rules win: the hide list comes after the project is allowed, writes are denied then re-allowed.
        self.assertLess(text.index(f'(allow file-read* (subpath "{self.root}")'), text.index('(subpath "' + str(self.root) + '/.env")'))
        self.assertIn('(deny file-write*)\n(allow file-write* (subpath "/ev") (subpath "/tmpdir")', text)
        self.assertIn('(deny file-write* (literal "/ev/isolation.sb"))', text)
        self.assertIn('(deny network-outbound)\n(allow network-outbound (remote ip "localhost:*"))', text)
        for name, _ in ct_isolate.MACH_DENIED:
            self.assertIn(f'(global-name "{name}")', text)
        none = ct_isolate.profile({**plan, 'network': 'none'}, '/ev', '/tmpdir')
        self.assertNotIn('allow network-outbound', none)
        wide = ct_isolate.profile({**plan, 'network': 'unrestricted'}, '/ev', '/tmpdir')
        self.assertIn('(allow network-outbound)', wide)

    def test_a_sandbox_that_does_not_isolate_is_refused_and_leaves_no_attempt(self):
        # Acceptance: the fake runs the check unwrapped, so HOME, the network and the project are not
        # shown isolated, and nothing runs. The check is what backs the claim, not the profile.
        plan = self.plan()
        attempt = self.root / '.clickthrough/runs/R/evidence/a1'
        attempt.mkdir(parents=True)
        isolation = ct_isolate.Isolation(plan)
        with self.assertRaises(ValueError) as caught:
            isolation.start(attempt, {**os.environ, 'FAKE_SECRET': 's'}, ['true'])
        self.assertIn('isolation could not be shown, so the test was not run', str(caught.exception))
        self.assertIn('a write into the project', str(caught.exception))
        self.assertFalse(attempt.exists())
        self.assertIsNone(isolation.tmpdir)
        self.assertEqual(list(self.root.glob('.ct-isolation-check-*')), [])


def observed_ok(params):
    return {'env': params['expected_env'] + ['__CF_USER_TEXT_ENCODING'],
            'paths': {label: 'EPERM' for label, _ in params['paths']},
            'connect': {'outside': 'EPERM', 'loopback': 'ECONNREFUSED'},
            'mach': {name: 1100 for name, _ in ct_isolate.MACH_DENIED},
            'commands': {'keychain': 1, 'clipboard': 1},
            'writes': {'project': 'EPERM', 'evidence': 'written', 'tmpdir': 'written'}}


class JudgeTest(unittest.TestCase):
    """The verdict from recorded observations: every claim must be shown, anything else refuses."""

    plan = {'network': 'loopback', 'port': 4173}
    params = {'expected_env': ['CT_EVIDENCE_DIR', 'HOME', 'PATH'], 'paths': [('~/.ssh', '/h/.ssh'), ('hide: .env', '/p/.env')]}

    def problems(self, **change):
        observed = observed_ok(self.params)
        for key, value in change.items():
            observed[key] = {**observed[key], **value} if isinstance(value, dict) else value
        return ct_isolate.judge(self.plan, self.params, observed)

    def test_everything_shown_passes(self):
        problems, verified = self.problems()
        self.assertEqual(problems, [])
        self.assertEqual(verified['paths_denied'], ['~/.ssh', 'hide: .env'])
        self.assertEqual(verified['outside_connect'], 'denied (EPERM)')
        self.assertEqual(verified['services_denied'], ['AppleEvents', 'clipboard', 'keychain', 'opening apps and URLs'])

    def test_each_failure_is_named(self):
        cases = {
            'readable inside the sandbox': {'paths': {'~/.ssh': 'readable'}},
            'not shown denied': {'paths': {'hide: .env': 'ENOENT'}},
            'cannot tell whether the network is isolated': {'connect': {'outside': 'timeout'}},
            'this machine must stay reachable': {'connect': {'loopback': 'EPERM'}},
            'unexpected FAKE_SECRET': {'env': self.params['expected_env'] + ['FAKE_SECRET']},
            'missing HOME': {'env': ['CT_EVIDENCE_DIR', 'PATH']},
            'com.apple.pasteboard.1 (clipboard)': {'mach': {'com.apple.pasteboard.1': 0}},
            'could not look up macOS services': {'mach_error': 'OSError'},
            'commands that should fail inside succeeded: keychain': {'commands': {'keychain': 0}},
            'a write into the project': {'writes': {'project': 'written'}},
            'not writable inside the sandbox': {'writes': {'tmpdir': 'EPERM'}},
        }
        for words, change in cases.items():
            with self.subTest(words=words):
                problems, _ = self.problems(**change)
                self.assertTrue(any(words in p for p in problems), problems)

    def test_an_unreachable_address_without_a_denial_is_not_a_pass(self):
        # A machine with no route answers a timeout or EHOSTUNREACH too: only EPERM shows the sandbox did it.
        for answer in ('timeout', 'EHOSTUNREACH', 'ENETUNREACH', None):
            with self.subTest(answer=answer):
                problems, verified = self.problems(connect={'outside': answer})
                self.assertTrue(problems)
                self.assertNotIn('outside_connect', verified)

    def test_network_none_must_deny_loopback(self):
        plan = {'network': 'none', 'port': None}
        observed = observed_ok(self.params)
        problems, _ = ct_isolate.judge(plan, self.params, observed)
        self.assertTrue(any('network none' in p for p in problems))
        observed['connect']['loopback'] = 'EPERM'
        self.assertEqual(ct_isolate.judge(plan, self.params, observed)[0], [])

    def test_no_output_is_a_refusal(self):
        self.assertEqual(ct_isolate.judge(self.plan, self.params, None)[0], ['the check printed no result'])


def call(root, *args, env=None):
    return subprocess.run(list(args), cwd=root, text=True, capture_output=True, timeout=scaled(120),
                          env={**os.environ, **(env or {})})


class RunTest(unittest.TestCase):
    """ct.py run with env-only isolation declared on the target."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'clickthrough-tests').mkdir()
        (self.root / '.clickthrough').mkdir()

    def project(self, isolation, flows=('F1',)):
        for flow in flows:
            (self.root / 'clickthrough-tests' / f'{flow}.py').write_text(NAMES_TEST)
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry_with(isolation, flows)))
        out = call(self.root, sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(self.root))
        self.assertEqual(out.returncode, 0, out.stderr)
        return Path(out.stdout.strip()).name

    def run_flow(self, run_id, env=None, flow='F1'):
        return call(self.root, sys.executable, RUNNER, 'run', '--flow', flow, '--run-id', run_id, '--target', 'local',
                    '--environment', 'fixture', '--update', '--', sys.executable, f'clickthrough-tests/{flow}.py', env=env)

    def receipt(self, flow='F1'):
        entry = next(f for f in yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())['flows'] if f['id'] == flow)
        path = self.root / entry['last_run']['result']
        return json.loads(path.read_text()), path.parent

    def test_the_test_gets_only_the_listed_names_and_the_receipt_says_which(self):
        run_id = self.project({'env': ['CT_FIXTURE_A', 'CT_FIXTURE_UNSET']})
        out = self.run_flow(run_id, env={'CT_FIXTURE_A': 'value-a', 'FAKE_SECRET': 'secret-value-zz9'})
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        receipt, attempt = self.receipt()
        names = json.loads((attempt / 'env-names.json').read_text())
        self.assertIn('CT_FIXTURE_A', names)
        self.assertNotIn('FAKE_SECRET', names)
        self.assertTrue({'CT_ASSERTIONS_FILE', 'CT_EVIDENCE_DIR', 'CT_RECORD', 'CT_FLOW_ID', 'CT_TARGET'} <= set(names))
        self.assertTrue(set(names) <= {*ct_isolate.BASE_ENV, *ct_isolate.RUNNER_ENV, 'CT_FIXTURE_A', *ct_isolate.PLATFORM_ENV})
        record = receipt['isolation']
        self.assertEqual((record['mechanism'], record['env_passed'], record['env_unset']),
                         ('env-only', ['CT_FIXTURE_A'], ['CT_FIXTURE_UNSET']))
        self.assertEqual((record['files'], record['network']), ('not isolated', 'not isolated'))
        self.assertGreater(record['env_withheld_count'], 0)
        text = (attempt / 'result.json').read_text()
        self.assertNotIn('value-a', text)
        self.assertNotIn('secret-value-zz9', text)

    def test_without_isolation_the_receipt_has_no_record_and_the_shell_passes_through(self):
        run_id = self.project(None)
        (self.root / 'clickthrough-tests/F1.py').write_text(NAMES_TEST.replace("and 'FAKE_SECRET' not in os.environ", ''))
        out = self.run_flow(run_id, env={'FAKE_SECRET': 's'})
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        receipt, attempt = self.receipt()
        self.assertNotIn('isolation', receipt)
        self.assertIn('FAKE_SECRET', json.loads((attempt / 'env-names.json').read_text()))

    def test_a_code_loading_name_in_the_list_is_refused_before_anything_runs(self):
        run_id = self.project({'env': ['NODE_OPTIONS']})
        out = self.run_flow(run_id)
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn('loads other code', out.stderr)
        self.assertEqual(list((self.root / '.clickthrough/runs' / run_id).rglob('evidence/*')), [])

    def test_an_inherited_code_loading_variable_still_unbinds_an_isolated_run(self):
        # The gate input is unchanged: NODE_OPTIONS in the runner's shell still sets binding_problem, although
        # the isolated test never gets it. Counting such a run is a gate change, not made here.
        run_id = self.project({'env': []})
        out = self.run_flow(run_id, env={'NODE_OPTIONS': '--no-warnings'})
        receipt, attempt = self.receipt()
        self.assertIn('NODE_OPTIONS', receipt.get('binding_problem', ''), out.stderr)
        self.assertNotIn('NODE_OPTIONS', json.loads((attempt / 'env-names.json').read_text()))

    def test_a_failing_test_under_isolation_is_still_a_recorded_fail(self):
        run_id = self.project({'env': ['CT_FIXTURE_FAIL']})
        out = self.run_flow(run_id, env={'CT_FIXTURE_FAIL': '1'})
        self.assertNotEqual(out.returncode, 0)
        receipt, _ = self.receipt()
        self.assertEqual(receipt['status'], 'fail')
        self.assertEqual(receipt['isolation']['env_passed'], ['CT_FIXTURE_FAIL'])

    def test_a_sandbox_mechanism_this_machine_lacks_refuses_before_anything_runs(self):
        block = {'env': [], 'mechanism': 'sandbox-exec', 'network': 'none'}
        if sys.platform == 'darwin':
            block['read'] = ['/nonexistent-ct-isolation-path']
        run_id = self.project(block)
        out = self.run_flow(run_id)
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertRegex(out.stderr, 'macOS only|does not exist')
        self.assertEqual(list((self.root / '.clickthrough/runs' / run_id).rglob('evidence/*')), [])

    def test_the_private_tmpdir_is_removed_when_the_run_stops_before_the_test_starts(self):
        # A stop between isolation.start and the test (a before probe, or output.txt failing to open) still
        # calls close, which removes the private TMPDIR.
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location('ct_runner_isolation_close', RUNNER)
        ct = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ct)
        run_id = self.project({'env': []})
        calls = []

        class Fake:
            def start(self, attempt, env, command):
                calls.append('start')
                return list(command), env

            def close(self):
                calls.append('close')

        real_open = Path.open

        def failing_open(path, *args, **kwargs):
            if path.name == 'output.txt':
                raise OSError('disk full')
            return real_open(path, *args, **kwargs)
        argv = ['ct.py', '--project', str(self.root), 'run', '--flow', 'F1', '--run-id', run_id, '--target', 'local',
                '--environment', 'fixture', '--', sys.executable, 'clickthrough-tests/F1.py']
        with mock.patch.object(ct.ct_isolate, 'prepare', lambda *a: Fake()), mock.patch.object(Path, 'open', failing_open), \
                mock.patch.object(sys, 'argv', argv), self.assertRaises(OSError):
            ct.main()
        self.assertEqual(calls, ['start', 'close'])

    def test_parallel_flows_each_get_their_own_record(self):
        flows = ('F1', 'F2', 'F3')
        run_id = self.project({'env': ['CT_FIXTURE_A']}, flows)
        out = call(self.root, sys.executable, PARALLEL, '--project', str(self.root), '--run-id', run_id, '--target', 'local',
                   '--environment', 'fixture', '--all', '--jobs', '3', '--update', '--', sys.executable,
                   '{test_file}', env={'CT_FIXTURE_A': 'a', 'FAKE_SECRET': 's'})
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        attempts = set()
        for flow in flows:
            receipt, attempt = self.receipt(flow)
            self.assertEqual(receipt['isolation']['env_passed'], ['CT_FIXTURE_A'])
            attempts.add(attempt)
        self.assertEqual(len(attempts), 3)


class GateTest(unittest.TestCase):
    """A receipt with an isolation record is read by the gate exactly as before."""

    def test_an_isolated_pass_reaches_ready_and_an_unbound_one_does_not(self):
        import test_ct_lifecycle
        lifecycle = test_ct_lifecycle.LifecycleTest
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct, runner, run_id = lifecycle.ready_project(lifecycle(), root)
            path = ct / 'flows.yaml'
            data = yaml.safe_load(path.read_text())
            data['targets'][0]['isolation'] = {'env': []}
            path.write_text(yaml.safe_dump(data))

            def run(env=None):
                out = lifecycle.call(lifecycle(), root, sys.executable, runner, 'run', '--flow', 'F1', '--run-id', run_id,
                                     '--target', 'local', '--environment', 'local fixture v1', '--update', '--',
                                     sys.executable, 'clickthrough-tests/F1.py', env=env)
                receipt = json.loads((root / yaml.safe_load(path.read_text())['flows'][0]['last_run']['result']).read_text())
                gate = lifecycle.call(lifecycle(), root, sys.executable, str(ct / 'bin/ct-check.py'), '--json', '--require-ready')
                return out, receipt, gate

            out, receipt, gate = run()
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(receipt['isolation']['mechanism'], 'env-only')
            self.assertEqual((gate.returncode, json.loads(gate.stdout)['verdict']), (0, 'READY'), gate.stdout)
            # Unchanged gate input: an inherited NODE_OPTIONS still keeps the pass from counting.
            out, receipt, gate = run({'NODE_OPTIONS': '--no-warnings'})
            self.assertIn('NODE_OPTIONS', receipt['binding_problem'])
            self.assertNotEqual(json.loads(gate.stdout)['verdict'], 'READY', gate.stdout)


if __name__ == '__main__':
    unittest.main()
