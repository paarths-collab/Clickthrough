import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('quick', ROOT / 'scripts/ct_quick.py')
quick = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quick)
core_spec = importlib.util.spec_from_file_location('ct_core_for_quick', ROOT / 'scripts/ct_core.py')
ct_core = importlib.util.module_from_spec(core_spec)
core_spec.loader.exec_module(ct_core)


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

    def test_the_run_inside_the_sandbox_does_not_announce_local_mode(self):
        cmd = quick.docker_command(Path('/project'), Path('/project/config.json'), Path('/out'), 'image')
        self.assertIn('--sandboxed', cmd)
        inside = quick.mode_banner(sandboxed=True)
        self.assertNotIn('LOCAL MODE', inside)
        self.assertNotIn('on this host', inside)
        self.assertIn('Docker sandbox', inside)
        self.assertTrue(quick.mode_banner(sandboxed=False).startswith('LOCAL MODE:'))
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            # Accepted on the command line (a missing configuration is then the error, not the option).
            self.assertEqual(quick.main(['check', '--mode', 'local', '--sandboxed', '--config',
                                         str(Path(tmp) / 'missing.json'), '--output', str(Path(tmp) / 'out')]), 2)

    def test_sandbox_runs_the_staged_copy_of_this_runner(self):
        cmd = quick.docker_command(Path('/project'), Path('/project/config.json'), Path('/out'), 'image')
        self.assertIn('/project/.clickthrough-runner/ct_quick.py', cmd)
        self.assertNotIn('/opt/clickthrough/ct_quick.py', cmd)       # never the copy baked into an image
        host = hashlib.sha256((ROOT / 'scripts/ct_quick.py').read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            staged = quick.stage_runner(Path(tmp))
            runner = Path(tmp) / '.clickthrough-runner'
            self.assertEqual(staged, host)
            self.assertEqual(hashlib.sha256((runner / 'ct_quick.py').read_bytes()).hexdigest(), host)
            self.assertEqual((runner / 'vendor/axe.min.js').read_bytes(), (ROOT / 'scripts/vendor/axe.min.js').read_bytes())
            with self.assertRaises(ValueError):       # a project file cannot take the runner's place
                quick.stage_runner(Path(tmp))

    def docker_main(self, inner_summary, inspect_code=0, docker_missing=False, files=None):
        """main in Docker mode with the docker binary replaced. inner_summary(staged runner path) -> dict or None.
        files: {project-relative name: text} written into the project first."""
        import os
        calls = []

        def fake_run(command, **kw):
            calls.append(command)
            if docker_missing:
                raise FileNotFoundError(2, 'No such file or directory', 'docker')
            if command[:3] == ['docker', 'image', 'inspect']:
                return subprocess.CompletedProcess(command, inspect_code, 'sha256:abc123\n' if not inspect_code else '', '')
            if command[:2] == ['docker', 'run']:
                project = next(v.split(':')[0] for v in command if v.endswith(':/project:ro'))
                evidence = next(v.split(':')[0] for v in command if v.endswith(':/evidence:rw'))
                summary = inner_summary(Path(project) / '.clickthrough-runner/ct_quick.py')
                if summary is not None:
                    (Path(evidence) / 'summary.json').write_text(json.dumps(summary))
                return subprocess.CompletedProcess(command, 1, '', '')
            return subprocess.CompletedProcess(command, 0, '', '')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        (root / 'clickthrough.json').write_text(json.dumps(config_with(
            [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': 'h1', 'value': 'x'}])))
        for name, text in (files or {}).items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        original, cwd = quick.subprocess.run, Path.cwd()
        quick.subprocess.run = fake_run
        stderr = io.StringIO()
        try:
            os.chdir(root)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
                code = quick.main(['check', '--mode', 'docker', '--output', str(root / 'out')])
        finally:
            os.chdir(cwd)
            quick.subprocess.run = original
        return code, json.loads((root / 'out/summary.json').read_text()), calls

    def test_docker_summary_records_the_runner_and_image_that_ran(self):
        flow = {'id': 'F001', 'title': 'x', 'status': 'fail', 'error': 'Step 2: nope', 'steps': []}
        current = lambda runner: {'status': 'fail', 'mode': 'local', 'flows': [flow],
                                  'runner_sha256': hashlib.sha256(runner.read_bytes()).hexdigest()}
        code, report, calls = self.docker_main(current)
        self.assertEqual((code, report['status'], report['mode']), (1, 'fail', 'docker'))
        self.assertEqual(report['runner_sha256'], hashlib.sha256((ROOT / 'scripts/ct_quick.py').read_bytes()).hexdigest())
        self.assertEqual((report['image'], report['image_id']), ('clickthrough-browser:1.58.0', 'sha256:abc123'))
        run = next(c for c in calls if c[:2] == ['docker', 'run'])
        self.assertIn('/project/.clickthrough-runner/ct_quick.py', run)
        self.assertIn('--network=none', run)

    def test_docker_summary_keeps_the_hash_of_the_hosts_sensitive_selectors_file(self):
        # The container is given the selectors, not the file, so its own summary does not list the file; the host's
        # hash of .clickthrough/config.yaml is carried over (docs/video.md), as it is for a local run.
        text = 'sensitive_selectors: ["#account"]\n'
        current = lambda runner: {'status': 'fail', 'mode': 'local', 'flows': [], 'source_files': {'clickthrough.json': 'x'},
                                  'runner_sha256': hashlib.sha256(runner.read_bytes()).hexdigest()}
        code, report, calls = self.docker_main(current, files={quick.SENSITIVE_CONFIG: text})
        self.assertEqual(report['source_files'][quick.SENSITIVE_CONFIG], hashlib.sha256(text.encode()).hexdigest())
        self.assertEqual(report['source_files']['clickthrough.json'], 'x')       # the container's own entries stay
        run = next(c for c in calls if c[:2] == ['docker', 'run'])
        self.assertEqual(run[-2:], ['--sensitive-selectors', '["#account"]'])

    def test_results_from_a_stale_runner_in_the_image_are_refused(self):
        # An image built before a pack update answers with its own older runner: no hash, or another one.
        for stale in ({}, {'runner_sha256': 'f' * 64}):
            with self.subTest(stale=stale):
                code, report, _ = self.docker_main(lambda runner: {'status': 'pass', 'mode': 'local', 'flows': [], **stale})
                self.assertEqual((code, report['status']), (2, 'error'))
                self.assertIn('did not run the runner that started it', report['error'])

    def test_docker_not_installed_names_the_way_out(self):
        code, report, calls = self.docker_main(lambda runner: None, docker_missing=True)
        self.assertEqual((code, report['status']), (2, 'error'))
        self.assertIn('Docker is not installed or not on PATH', report['error'])
        self.assertIn('--mode local', report['error'])
        self.assertNotIn('Errno', report['error'])

    def test_a_missing_config_names_the_init_command(self):
        import os
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if not k.startswith('CT_')}
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/ct.py'), 'check', '--mode', 'local'], cwd=tmp,
                                    env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 2)
        self.assertIn('no clickthrough.json here: run python3 .clickthrough/bin/ct.py init, then edit it', result.stderr)
        self.assertNotIn('Errno', result.stderr)

    def test_a_missing_image_says_how_to_build_it_from_an_installed_project(self):
        code, report, calls = self.docker_main(lambda runner: None, inspect_code=1)
        self.assertEqual((code, report['status']), (2, 'error'))
        self.assertIn('docker build -f .clickthrough/sandbox/Dockerfile -t clickthrough-browser:1.58.0 .clickthrough/sandbox',
                      report['error'])
        self.assertFalse(any(c[:2] == ['docker', 'run'] for c in calls))     # nothing ran without the image

def config_with(steps):
    return {'version': 1, 'base_url': 'http://127.0.0.1:4319', 'start': ['python3', 'app.py'],
            'flows': [{'id': 'F001', 'title': 'x', 'steps': steps}]}


def read_steps(steps):
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / 'config.json'
        file.write_text(json.dumps(config_with(steps)))
        return quick.read_config(file)


class BadDayConfigTests(unittest.TestCase):
    ASSERT = {'action': 'count', 'selector': 'li', 'value': 1}

    def test_new_actions_are_accepted(self):
        data = read_steps([
            {'action': 'goto', 'path': '/'},
            {'action': 'offline', 'expect_errors': ['Save failed']}, {'action': 'online'},
            {'action': 'fail_request', 'method': 'GET', 'path': '/items/*'},
            {'action': 'drop_response', 'method': 'POST', 'path': '/items', 'expect_errors': ['Save failed']},
            {'action': 'delay_request', 'method': 'POST', 'path': '/items', 'ms': 2500},
            {'action': 'clear_faults'}, {'action': 'accessibility', 'impact': 'critical'}])
        self.assertEqual(len(data['flows'][0]['steps']), 8)
        self.assertEqual(len(quick.read_config(ROOT / 'examples/bad-day/broken.json')['flows']), 13)
        self.assertEqual(len(quick.read_config(ROOT / 'examples/bad-day/fixed.json')['flows']), 13)

    def test_invalid_fault_and_accessibility_steps_are_rejected(self):
        bad = [
            {'action': 'drop_response', 'path': '/items'},                                    # no method
            {'action': 'drop_response', 'method': 'TRACE', 'path': '/items'},
            {'action': 'fail_request', 'method': 'GET', 'path': 'items'},                    # not absolute
            {'action': 'fail_request', 'method': 'GET', 'path': '//example.test/x'},         # other origin
            {'action': 'fail_request', 'method': 'GET', 'path': '/items?x=1'},               # query is not matched
            {'action': 'fail_request', 'method': 'GET', 'path': '/[a-z]'},                   # no character classes
            {'action': 'fail_request', 'method': 'GET', 'path': '/items', 'url': 'http://example.test/'},
            {'action': 'delay_request', 'method': 'GET', 'path': '/items'},
            {'action': 'delay_request', 'method': 'GET', 'path': '/items', 'ms': 0},
            {'action': 'delay_request', 'method': 'GET', 'path': '/items', 'ms': quick.MAX_DELAY_MS + 1},
            {'action': 'delay_request', 'method': 'GET', 'path': '/items', 'ms': True},
            {'action': 'drop_response', 'method': 'POST', 'path': '/items', 'expect_errors': ['e']},     # too broad
            {'action': 'drop_response', 'method': 'POST', 'path': '/items', 'expect_errors': []},
            {'action': 'drop_response', 'method': 'POST', 'path': '/items', 'expect_errors': 'Save failed'},
            {'action': 'offline', 'selector': '#x'},
            {'action': 'accessibility', 'impact': 'severe'},
            {'action': 'accessibility', 'selector': '#dialog'},
            {'action': 'online'},                                                              # nothing to undo
            {'action': 'clear_faults'},
        ]
        for step in bad:
            with self.subTest(step=step):
                with self.assertRaises(ValueError):
                    read_steps([{'action': 'goto', 'path': '/'}, step, self.ASSERT])

    def test_accessibility_counts_as_an_outcome_assertion_but_faults_do_not(self):
        read_steps([{'action': 'goto', 'path': '/'}, {'action': 'accessibility'}])
        with self.assertRaises(ValueError):
            read_steps([{'action': 'goto', 'path': '/'}, {'action': 'offline'}, {'action': 'online'}])


class FaultBookkeepingTests(unittest.TestCase):
    def faults_with(self, *steps):
        faults = quick.Faults()
        faults.step = 2
        declared = [faults.declare(s) for s in steps]
        return faults, declared

    def test_match_uses_method_and_path_pattern_until_cleared(self):
        faults, (fault,) = self.faults_with({'action': 'drop_response', 'method': 'POST', 'path': '/items/*'})
        self.assertIs(faults.match('POST', '/items/7'), fault)
        self.assertIsNone(faults.match('GET', '/items/7'))
        self.assertIsNone(faults.match('POST', '/other'))
        faults.step = 5
        faults.lift('clear_faults')
        self.assertIsNone(faults.match('POST', '/items/7'))
        self.assertEqual(fault['end'], 5)
        self.assertEqual([e['kind'] for e in faults.events], ['fault', 'fault_cleared'])

    def test_offline_is_lifted_by_online_only(self):
        faults, (fault,) = self.faults_with({'action': 'offline'})
        faults.lift('clear_faults')
        self.assertIsNone(fault['end'])
        faults.lift('online')
        self.assertEqual(fault['end'], 2)

    def test_failed_request_and_browser_message_are_expected_but_not_a_second_one(self):
        faults, (fault,) = self.faults_with({'action': 'fail_request', 'method': 'POST', 'path': '/items'})
        injected, other = object(), object()
        faults.step = 4
        faults.hit(fault, 'http://127.0.0.1:1/items', injected)
        faults.record({'kind': 'network', 'url': 'http://127.0.0.1:1/items', 'message': 'net::ERR_FAILED'}, injected)
        faults.record({'kind': 'console', 'message': 'Failed to load resource: net::ERR_FAILED', 'url': 'http://127.0.0.1:1/items'})
        # A second, unrelated failure of the same URL is not covered by a single injected failure.
        faults.record({'kind': 'network', 'url': 'http://127.0.0.1:1/items', 'message': 'net::ERR_FAILED'}, other)
        faults.record({'kind': 'console', 'message': 'Failed to load resource: net::ERR_FAILED', 'url': 'http://127.0.0.1:1/items'})
        unexpected, unused = faults.resolve()
        self.assertEqual([e['kind'] for e in unexpected], ['network', 'console'])
        self.assertEqual(unused, [])
        self.assertEqual([e.get('expected_by') for e in faults.events if e['kind'] in ('network', 'console')], [1, 1, None, None])

    def test_http_errors_and_unlisted_messages_are_never_expected(self):
        faults, (fault,) = self.faults_with({'action': 'drop_response', 'method': 'POST', 'path': '/items', 'expect_errors': ['Save failed']})
        request = object()
        faults.step = 3
        faults.hit(fault, 'http://127.0.0.1:1/items', request, upstream_status=500)
        faults.record({'kind': 'http', 'url': 'http://127.0.0.1:1/items', 'status': 500})
        faults.record({'kind': 'console', 'message': 'TypeError: x is undefined', 'url': ''})
        faults.record({'kind': 'pageerror', 'message': 'Unrelated crash'})
        faults.record({'kind': 'console', 'message': 'Save failed: Failed to fetch', 'url': ''})
        unexpected, _ = faults.resolve()
        self.assertEqual([e['kind'] for e in unexpected], ['http', 'console', 'pageerror'])
        self.assertEqual([e['message'] for e in unexpected if 'message' in e], ['TypeError: x is undefined', 'Unrelated crash'])

    def test_expect_errors_needs_the_fault_to_fire_and_to_be_active(self):
        faults, (fault,) = self.faults_with({'action': 'drop_response', 'method': 'POST', 'path': '/items', 'expect_errors': ['Save failed']})
        faults.step = 3
        faults.record({'kind': 'console', 'message': 'Save failed: boom', 'url': ''})   # fault has not fired
        unexpected, unused = faults.resolve()
        self.assertEqual(len(unexpected), 1)
        self.assertEqual(unused, [fault])

        faults, (fault,) = self.faults_with({'action': 'drop_response', 'method': 'POST', 'path': '/items', 'expect_errors': ['Save failed']})
        faults.step = 3
        faults.hit(fault, 'http://127.0.0.1:1/items', object())
        faults.step = 4
        faults.lift('clear_faults')
        faults.step = 6
        faults.record({'kind': 'console', 'message': 'Save failed: after the fault was cleared', 'url': ''})
        self.assertEqual(len(faults.resolve()[0]), 1)

    def test_offline_explains_only_disconnect_failures_while_offline(self):
        faults, _ = self.faults_with({'action': 'offline', 'expect_errors': ['Save failed']})
        faults.step = 3
        faults.record({'kind': 'network', 'url': 'http://127.0.0.1:1/items', 'message': 'net::ERR_INTERNET_DISCONNECTED'}, object())
        faults.record({'kind': 'console', 'message': 'Failed to load resource: net::ERR_INTERNET_DISCONNECTED', 'url': 'http://127.0.0.1:1/items'})
        faults.record({'kind': 'network', 'url': 'http://127.0.0.1:1/other', 'message': 'net::ERR_CONNECTION_REFUSED'}, object())
        faults.record({'kind': 'console', 'message': 'Failed to load resource: net::ERR_INTERNET_DISCONNECTED', 'url': 'http://127.0.0.1:1/other'})
        unexpected, unused = faults.resolve()
        self.assertEqual([(e['kind'], e['url']) for e in unexpected], [('network', 'http://127.0.0.1:1/other'), ('console', 'http://127.0.0.1:1/other')])
        self.assertEqual(unused, [])  # an offline step does not have to fail a request

    def test_offline_window_without_requests_is_a_warning(self):
        faults, _ = self.faults_with({'action': 'offline'})
        faults.step = 4
        faults.lift('online')
        self.assertEqual(faults.resolve(), ([], []))   # still not a failure
        self.assertEqual(len(faults.warnings()), 1)
        self.assertIn('offline scenario was not exercised', faults.warnings()[0])
        self.assertIn('from step 2 to 4', faults.warnings()[0])
        self.assertIn('warning', faults.summary()[0])
        with tempfile.TemporaryDirectory() as tmp:
            flow = {'id': 'F001', 'title': 't', 'status': 'pass', 'steps': [], 'faults': faults.summary(), 'warnings': faults.warnings()}
            quick.save_report(Path(tmp), {'status': 'pass', 'mode': 'local', 'flows': [flow]})
            self.assertIn('offline scenario was not exercised', (Path(tmp) / 'report.html').read_text())

        faults, _ = self.faults_with({'action': 'offline'})
        faults.step = 3
        faults.record({'kind': 'network', 'url': 'http://127.0.0.1:1/items', 'message': 'net::ERR_INTERNET_DISCONNECTED'}, object())
        self.assertEqual(faults.warnings(), [])
        self.assertNotIn('warning', faults.summary()[0])

    URL = 'http://127.0.0.1:1/items'

    def test_error_response_is_expected_only_for_its_own_request(self):
        faults, (fault,) = self.faults_with({'action': 'error_response', 'method': 'POST', 'path': '/items', 'status': 503})
        injected, real = object(), object()
        console = lambda status: {'kind': 'console', 'url': self.URL,
                                  'message': f'Failed to load resource: the server responded with a status of {status} ()'}
        faults.step = 4
        faults.hit(fault, self.URL, injected, status=503)
        faults.record({'kind': 'http', 'url': self.URL, 'status': 503}, injected)
        faults.record(console(503))
        # A real 500 from the server while the fault is active, and a second 503 the fault did not send.
        faults.record({'kind': 'http', 'url': self.URL, 'status': 500}, real)
        faults.record(console(500))
        faults.record({'kind': 'http', 'url': self.URL, 'status': 503}, object())
        faults.record(console(503))
        faults.record({'kind': 'console', 'url': self.URL, 'message': 'Failed to load resource: net::ERR_FAILED'})
        unexpected, unused = faults.resolve()
        marks = [e.get('expected_by') for e in faults.events if e['kind'] in ('http', 'console')]
        self.assertEqual(marks, [1, 1, None, None, None, None, None])
        self.assertEqual(len(unexpected), 5)
        self.assertEqual(unused, [])
        self.assertEqual(faults.summary()[0]['status'], 503)
        # A fail_request fault does not explain a status message for its URL.
        faults, (fault,) = self.faults_with({'action': 'fail_request', 'method': 'POST', 'path': '/items'})
        faults.hit(fault, self.URL, injected)
        faults.record(console(503))
        self.assertEqual(len(faults.resolve()[0]), 1)

    def route_handler(self, *steps):
        """The real request router of an actor's context, with the given faults declared."""
        app = FakeApp()
        faults, clocks = quick.Faults(), quick.Clocks()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        context, _ = quick.open_actor(FakeBrowser(app), {'id': 'F001', 'steps': []}, Path(tmp.name), 'user', faults, clocks, app.origin)
        faults.step = 2
        for step in steps:
            faults.declare(step)
        return context.route_handler, faults

    def test_times_limits_hits_then_requests_pass_through(self):
        handler, faults = self.route_handler(
            {'action': 'error_response', 'method': 'POST', 'path': '/items', 'status': 503, 'times': 2})
        outcomes = []
        for _ in range(4):
            route = FakeRoute(FakeApp.origin + '/items', 'POST')
            handler(route)
            outcomes.append(route.outcome)
        self.assertEqual(outcomes, [('fulfilled', 503), ('fulfilled', 503), 'continued', 'continued'])
        summary = faults.summary()[0]
        self.assertEqual((summary['hits'], summary['times'], summary['status']), (2, 2, 503))
        self.assertEqual(faults.resolve()[1], [])           # it fired, so it is not an unused fault
        self.assertEqual([e['status'] for e in faults.events if e['kind'] == 'fault_hit'], [503, 503])
        # The same limit on a fault that fails the request.
        handler, faults = self.route_handler({'action': 'fail_request', 'method': 'GET', 'path': '/items', 'times': 1})
        outcomes = []
        for _ in range(2):
            route = FakeRoute(FakeApp.origin + '/items')
            handler(route)
            outcomes.append(route.outcome)
        self.assertEqual(outcomes, ['aborted', 'continued'])

    def test_a_fault_that_fires_once_is_not_given_to_a_request_that_arrives_meanwhile(self):
        faults, (fault,) = self.faults_with({'action': 'drop_response', 'method': 'POST', 'path': '/items', 'times': 1})
        self.assertIs(faults.claim('POST', '/items'), fault)     # still being handled: no hit recorded yet
        self.assertEqual(fault['hits'], 0)
        self.assertIsNone(faults.claim('POST', '/items'))

    def test_a_fault_whose_times_are_used_up_stops_excusing_messages_once_a_request_passes_through(self):
        handler, faults = self.route_handler({'action': 'error_response', 'method': 'POST', 'path': '/items', 'status': 503,
                                              'times': 1, 'expect_errors': ['Save failed']})
        faults.step = 3
        handler(FakeRoute(FakeApp.origin + '/items', 'POST'))                   # the one injected 503
        faults.record({'kind': 'console', 'message': 'Save failed: HTTP 503', 'url': ''})
        faults.step = 4
        faults.record({'kind': 'console', 'message': 'Save failed: still the first attempt', 'url': ''})
        route = FakeRoute(FakeApp.origin + '/items', 'POST')                    # the retry reaches the server
        handler(route)
        self.assertEqual(route.outcome, 'continued')
        faults.step = 9
        faults.record({'kind': 'pageerror', 'message': 'Save failed: Unexpected token < in JSON', 'url': ''})
        unexpected, _ = faults.resolve()
        self.assertEqual([e['message'] for e in unexpected], ['Save failed: Unexpected token < in JSON'])
        # Without a later request the fault is still the only explanation on offer, as before.
        handler, faults = self.route_handler({'action': 'error_response', 'method': 'POST', 'path': '/items', 'status': 503,
                                              'times': 1, 'expect_errors': ['Save failed']})
        handler(FakeRoute(FakeApp.origin + '/items', 'POST'))
        faults.step = 5
        faults.record({'kind': 'console', 'message': 'Save failed: HTTP 503', 'url': ''})
        self.assertEqual(faults.resolve()[0], [])

    def delayed(self, abandon_after=None, **fault):
        """Run one request through the real router with a delay_request declared. abandon_after: the number of waits
        after which the page gives up on the request, as a page whose own timeout aborts its fetch."""
        app = FakeApp()
        faults, clocks = quick.Faults(), quick.Clocks()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        context, page = quick.open_actor(FakeBrowser(app), {'id': 'F001', 'steps': []}, Path(tmp.name), 'user', faults,
                                         clocks, app.origin)
        faults.step = 2
        faults.declare(dict({'action': 'delay_request', 'method': 'POST', 'path': '/items', 'ms': 300}, **fault))
        route = FakeRoute(FakeApp.origin + '/items', 'POST')
        route.request.failure = None
        waits = []

        def wait_for_timeout(ms):
            waits.append(ms)
            if abandon_after is not None and len(waits) >= abandon_after and route.request.failure is None:
                route.request.failure = 'net::ERR_ABORTED'
                faults.record({'kind': 'console', 'message': 'Save failed: no answer in time', 'url': ''})
                faults.record({'kind': 'network', 'url': route.request.url, 'message': 'net::ERR_ABORTED'}, route.request)
        page.wait_for_timeout, page.is_closed = wait_for_timeout, lambda: False
        faults.step = 3
        context.route_handler(route)
        return route, faults, waits

    def test_a_delayed_request_the_page_gives_up_on_is_a_timeout_caused_by_the_fault(self):
        # The page's own timeout aborts the held request (items 26): it is not sent on, the route is settled, and the
        # abort and the app's own message are traced to the fault instead of failing the flow as unexpected errors.
        route, faults, waits = self.delayed(abandon_after=2, expect_errors=['Save failed'])
        self.assertEqual(route.outcome, 'aborted')
        self.assertEqual(len(waits), 2)                     # stopped waiting as soon as the page gave up
        unexpected, unused = faults.resolve()
        self.assertEqual((unexpected, unused), ([], []))
        self.assertEqual([e.get('expected_by') for e in faults.events if e['kind'] in ('console', 'network')], [1, 1])
        # Without expect_errors the app's own message is still an unexpected error; the abort itself is not.
        route, faults, _ = self.delayed(abandon_after=1)
        self.assertEqual([e['kind'] for e in faults.resolve()[0]], ['console'])

    def test_a_delayed_request_the_page_waits_for_is_sent_on_after_the_delay(self):
        route, faults, waits = self.delayed(ms=250)
        self.assertEqual(route.outcome, 'continued')
        self.assertGreaterEqual(len(waits), 3)              # held for the whole delay, in short waits
        self.assertEqual(faults.resolve(), ([], []))
        self.assertEqual(faults.summary()[0]['hits'], 1)

    def test_a_delayed_request_sent_on_that_then_fails_is_still_unexpected(self):
        # The delay ended and the request reached the server, which then reset the connection: that failure is not
        # caused by the delay, so it fails the flow as it did before delay_request traced abandoned requests.
        route, faults, _ = self.delayed(ms=50, expect_errors=['Save failed'])
        self.assertEqual(route.outcome, 'continued')
        faults.record({'kind': 'network', 'url': route.request.url, 'message': 'net::ERR_CONNECTION_RESET'},
                      route.request)
        unexpected, _ = faults.resolve()
        self.assertEqual([(e['kind'], e['message']) for e in unexpected], [('network', 'net::ERR_CONNECTION_RESET')])

    def test_delay_request_accepts_expect_errors(self):
        data = read_steps([{'action': 'goto', 'path': '/'},
                           {'action': 'delay_request', 'method': 'POST', 'path': '/items', 'ms': 4000, 'times': 1,
                            'expect_errors': ['Save failed']},
                           {'action': 'count', 'selector': 'li', 'value': 1}])
        self.assertEqual(data['flows'][0]['steps'][1]['expect_errors'], ['Save failed'])

    def test_delay_request_expect_errors_follow_the_shared_length_rule(self):
        # Not a delay_request rule: every expect_errors string must be at least 6 characters, for every fault.
        with self.assertRaises(ValueError):
            read_steps([{'action': 'goto', 'path': '/'},
                        {'action': 'delay_request', 'method': 'POST', 'path': '/items', 'ms': 10, 'expect_errors': ['e']},
                        {'action': 'count', 'selector': 'li', 'value': 1}])

    def test_invalid_error_response_fields_are_rejected(self):
        base = {'action': 'error_response', 'method': 'POST', 'path': '/items', 'status': 503}
        read_steps([{'action': 'goto', 'path': '/'}, dict(base, times=1, expect_errors=['Save failed']),
                    {'action': 'clear_faults'}, {'action': 'count', 'selector': 'li', 'value': 1}])
        for bad, message in ((dict(base, status=200), 'status must be one of 408, 429, 500, 502, 503, 504'),
                             (dict(base, status=404), 'status must be one of'),
                             ({k: v for k, v in base.items() if k != 'status'}, 'status must be one of'),
                             (dict(base, status=True), 'status must be one of'),
                             (dict(base, times=0), 'times must be an integer from 1 to 10'),
                             (dict(base, times=11), 'times must be an integer'),
                             (dict(base, times='1'), 'times must be an integer'),
                             (dict(base, ms=5), 'unsupported fields'),
                             ({'action': 'fail_request', 'method': 'GET', 'path': '/x', 'times': 0}, 'times must be an integer'),
                             ({'action': 'delay_request', 'method': 'GET', 'path': '/x', 'ms': 5, 'times': 99}, 'times must be'),
                             ({'action': 'offline', 'times': 1}, 'unsupported fields')):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                read_steps([{'action': 'goto', 'path': '/'}, bad, {'action': 'count', 'selector': 'li', 'value': 1}])
            self.assertIn(message, str(caught.exception))

    def test_error_response_that_never_fires_fails_the_flow(self):
        steps = [{'action': 'goto', 'path': '/'},
                 {'action': 'error_response', 'method': 'POST', 'path': '/items', 'status': 429, 'times': 1},
                 {'action': 'text', 'selector': 'h1', 'value': 'Notes'}]
        flow, _, _, tmp = run_fake({'id': 'F001', 'title': 't', 'steps': steps}, FakeApp({'/': (200, '/', {'h1': 'Notes'})}))
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'fail')
        self.assertIn('An injected fault never triggered', flow['error'])
        self.assertIn('answer POST /items with status 429 without contacting the server (first 1 matching request only)',
                      flow['error'])

    def test_declared_request_fault_that_never_fires_is_reported(self):
        faults, (fault,) = self.faults_with({'action': 'delay_request', 'method': 'GET', 'path': '/items', 'ms': 100})
        self.assertEqual(faults.resolve(), ([], [fault]))
        self.assertEqual(faults.summary()[0]['hits'], 0)
        self.assertEqual(faults.events[0]['fault'], 'delay_request')

    def step(self, faults, index, action, actors=('user',)):
        """As run_flow sets it while a step runs: the step, its action, and the actors a navigation step navigates."""
        faults.step, faults.action = index, action
        faults.navigating = tuple(actors) if action in quick.NAVIGATIONS else ()

    def aborted(self, faults, request, actor='user', message='net::ERR_ABORTED'):
        faults.record({'kind': 'network', 'url': self.URL, 'message': message}, request, actor)

    def test_a_request_cancelled_by_a_reload_goto_back_or_forward_step_is_expected_and_kept(self):
        for action in quick.NAVIGATIONS:
            with self.subTest(action):
                # As Chromium reports it: the navigation request, the old page's fetch aborted, the new document loaded.
                faults, fetch = quick.Faults(), object()
                self.step(faults, 4, 'click')
                faults.sent(fetch, 'user')
                self.step(faults, 5, action)
                faults.sent(object(), 'user', navigation=True)
                self.aborted(faults, fetch)
                faults.loaded('user')
                self.assertEqual(faults.resolve(), ([], []))
                self.assertEqual([(e['kind'], e['step'], e['expected_by']) for e in faults.events],
                                 [('network', 5, f'{action} step 5')])
        # A redirect of the goto is the same navigation, not a second one that would leave the first unloaded.
        faults, fetch, first = quick.Faults(), object(), object()
        faults.sent(fetch, 'user')
        self.step(faults, 3, 'goto')
        faults.sent(first, 'user', navigation=True)
        faults.sent(object(), 'user', navigation=True, redirected_from=first)
        self.aborted(faults, fetch)
        faults.loaded('user')
        self.assertEqual(faults.resolve(), ([], []))

    def test_an_abort_not_explained_by_a_navigation_step_is_still_an_error(self):
        def scenario(steps):
            faults, fetch = quick.Faults(), object()
            self.step(faults, 1, 'text')
            for kind, *arg in steps:
                if kind == 'step':
                    self.step(faults, *arg)
                elif kind == 'send':
                    faults.sent(fetch, 'user')
                elif kind == 'navigate':
                    faults.sent(object(), *(arg or ['user']), navigation=True)
                elif kind == 'abort':
                    self.aborted(faults, fetch, *arg)
                elif kind == 'load':
                    faults.loaded(*(arg or ['user']))
            return faults
        cases = {
            # The app aborts its own fetch; a reload after the failure does not explain it.
            'no navigation between sending and failing': [('send',), ('abort',), ('step', 2, 'reload'), ('navigate',), ('load',)],
            # The lost-save bug: a click handler sends a save and navigates away without waiting for it.
            'navigation during a click step': [('step', 2, 'click'), ('send',), ('navigate',), ('abort',), ('load',)],
            # The app redirects on its own while the flow only reads the page.
            'page-started navigation during a text step': [('send',), ('step', 2, 'text'), ('navigate',), ('abort',), ('load',)],
            'page-started navigation during a fill step': [('send',), ('step', 2, 'fill'), ('navigate',), ('abort',), ('load',)],
            # The reload never loads a new document (a 204, a download, or a same-document change such as pushState).
            'navigation that never loaded a document': [('send',), ('step', 2, 'reload'), ('navigate',), ('abort',)],
            # It never loaded, and a later navigation by the page did: that document is not the reload's.
            'unloaded navigation followed by another that loaded': [
                ('send',), ('step', 2, 'reload'), ('navigate',), ('abort',), ('step', 3, 'text'), ('navigate',), ('load',)],
            'navigation begun before the request was sent': [('step', 2, 'goto'), ('navigate',), ('send',), ('abort',), ('load',)],
            # In a multi-user journey, bob's goto does not explain a navigation of alice's page.
            "another actor's navigation step": [('send',), ('step', 2, 'goto', ['bob']), ('navigate',), ('abort',), ('load',)],
            'request never seen sent': [('step', 2, 'reload'), ('navigate',), ('abort',), ('load',)],
            # The goto's page sends a save and redirects itself while the step still waits for it to load: that
            # second navigation is the page's own, so the lost save stays an error.
            "the new page's own navigation during the goto step": [
                ('step', 2, 'goto'), ('navigate',), ('load',), ('send',), ('navigate',), ('abort',), ('load',)],
        }
        # A real network failure during a reload is not a cancellation.
        for message in ('net::ERR_FAILED', 'net::ERR_CONNECTION_REFUSED', 'net::ERR_CONNECTION_RESET'):
            cases[message] = [('send',), ('step', 2, 'reload'), ('navigate',), ('abort', 'user', message), ('load',)]
        for name, steps in cases.items():
            with self.subTest(name):
                unexpected, _ = scenario(steps).resolve()
                self.assertEqual([e['kind'] for e in unexpected], ['network'])
                self.assertNotIn('expected_by', unexpected[0])

    def test_a_fault_explains_its_own_request_before_a_navigation_does(self):
        faults, (fault,) = self.faults_with({'action': 'fail_request', 'method': 'GET', 'path': '/items'})
        request = object()
        faults.sent(request, 'user')
        faults.hit(fault, self.URL, request)
        self.step(faults, 3, 'reload')
        faults.sent(object(), 'user', navigation=True)
        self.aborted(faults, request)
        faults.loaded('user')
        self.assertEqual(faults.resolve(), ([], []))
        self.assertEqual([e['expected_by'] for e in faults.events if e['kind'] == 'network'], [1])

    def test_a_flow_passes_a_reload_that_cancels_a_fetch_but_not_a_click_that_does(self):
        """Through run_flow and the real page handlers: the step that runs decides, not the page events alone."""
        class Request:
            def __init__(self, page, url, navigation=False, failure=None):
                self.url, self.frame, self.failure, self._navigation = url, page.main_frame, failure, navigation
                self.redirected_from = None

            def is_navigation_request(self):
                return self._navigation

        def cancel_in_flight_fetch(page):
            fetch = Request(page, FakeApp.origin + '/items', failure='net::ERR_ABORTED')
            page.handlers['request'](fetch)
            page.handlers['request'](Request(page, page.url, navigation=True))
            page.handlers['requestfailed'](fetch)
            page.handlers['domcontentloaded'](page)
        original_reload, original_click = FakePage.reload, FakeLocator.click

        def reload(page):
            cancel_in_flight_fetch(page)
            return original_reload(page)

        def click(locator, trial=False):
            original_click(locator, trial)
            if not trial:       # a link, or a click handler that sends a save and navigates away
                cancel_in_flight_fetch(locator.page)
        for name, value in (('reload', reload), ('main_frame', property(lambda p: p.__dict__.setdefault('_main', object())))):
            setattr(FakePage, name, value)
        FakeLocator.click = click
        self.addCleanup(setattr, FakePage, 'reload', original_reload)
        self.addCleanup(delattr, FakePage, 'main_frame')
        self.addCleanup(setattr, FakeLocator, 'click', original_click)
        app = FakeApp({'/': (200, '/', {'h1': 'Notes'})})
        flow, out, _, tmp = run_fake({'id': 'F001', 'title': 't', 'steps': [
            {'action': 'goto', 'path': '/'}, {'action': 'reload'}, {'action': 'text', 'selector': 'h1', 'value': 'Notes'}]}, app)
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        events = json.loads((out / 'F001/events.json').read_text())
        self.assertEqual([(e['kind'], e['step'], e['expected_by']) for e in events if e['kind'] == 'network'],
                         [('network', 2, 'reload step 2')])
        flow, out, _, tmp = run_fake({'id': 'F001', 'title': 't', 'steps': [
            {'action': 'goto', 'path': '/'}, {'action': 'click', 'selector': 'a'},
            {'action': 'text', 'selector': 'h1', 'value': 'Notes'}]}, app)
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'fail')
        self.assertIn('Step 3: Browser errors were observed (1 not caused by an injected fault)', flow['error'])
        events = json.loads((out / 'F001/events.json').read_text())
        self.assertEqual([(e['step'], e.get('expected_by')) for e in events if e['kind'] == 'network'], [(2, None)])


class AccessibilityTests(unittest.TestCase):
    def test_impact_threshold(self):
        violations = [{'id': 'a', 'impact': 'minor'}, {'id': 'b', 'impact': 'serious'}, {'id': 'c', 'impact': 'critical'}]
        self.assertEqual([v['id'] for v in quick.failing_violations(violations, 'minor')], ['a', 'b', 'c'])
        self.assertEqual([v['id'] for v in quick.failing_violations(violations, 'serious')], ['b', 'c'])
        self.assertEqual([v['id'] for v in quick.failing_violations(violations, 'critical')], ['c'])
        self.assertEqual([v['id'] for v in quick.failing_violations([{'id': 'u', 'impact': None}], 'critical')], ['u'])

    def test_artifact_keeps_violations_and_says_coverage_is_partial(self):
        raw = {'violations': [{'id': 'label', 'impact': 'critical', 'help': 'Form elements must have labels', 'helpUrl': 'u',
                               'nodes': [{'target': ['#x'], 'html': '<input id="x">' * 100, 'failureSummary': 'Fix'}]}],
               'incomplete': [{'id': 'color-contrast', 'impact': 'serious', 'help': 'h', 'nodes': [{}, {}]}]}
        artifact = quick.axe_artifact(raw, 'serious', 'http://127.0.0.1:1/')
        self.assertEqual(artifact['violations'][0]['id'], 'label')
        self.assertLessEqual(len(artifact['violations'][0]['nodes'][0]['html']), 300)
        self.assertEqual(artifact['needs_review'][0]['node_count'], 2)
        self.assertIn('only part of accessibility', artifact['note'])

    def test_vendored_axe_matches_pinned_hash_and_tampering_is_refused(self):
        self.assertIn('axe v' + quick.AXE_VERSION, quick.load_axe()[:20])
        self.assertTrue((ROOT / 'scripts/vendor/axe-core.LICENSE').is_file())
        original = quick.AXE_SHA256
        try:
            quick.AXE_SHA256 = '0' * 64
            with self.assertRaises(ValueError): quick.load_axe()
        finally:
            quick.AXE_SHA256 = original

    def test_vendored_axe_is_injected_even_when_the_page_has_one_and_its_version_is_checked(self):
        class Page:
            url = 'http://127.0.0.1:1/'

            def __init__(self, answer):
                self.answer, self.calls = answer, []

            def evaluate(self, expression, arg=None):
                if expression == 'typeof window.axe':
                    return 'object'   # the page bundles its own axe
                self.calls.append((expression, arg))
                return self.answer

        clean = {'version': quick.AXE_VERSION, 'violations': [], 'incomplete': []}
        with tempfile.TemporaryDirectory() as tmp:
            page, results = Page(clean), []
            quick.run_axe(page, 'VENDORED-AXE-SOURCE', Path(tmp), 1, 'serious', results)
            self.assertEqual(len(page.calls), 1)
            self.assertIn('VENDORED-AXE-SOURCE', page.calls[0][0])
            self.assertEqual(page.calls[0][1], quick.AXE_VERSION)
            self.assertEqual(results[0]['axe_version'], quick.AXE_VERSION)
            for answer in ({'error': 'window.axe is axe-core 4.2.0 from the page'}, dict(clean, version='4.2.0')):
                with self.subTest(answer=answer), self.assertRaises(AssertionError) as caught:
                    quick.run_axe(Page(answer), 'VENDORED-AXE-SOURCE', Path(tmp), 2, 'serious', [])
                self.assertIn('not checked', str(caught.exception))

    def test_a_value_env_secret_in_the_page_address_is_not_recorded(self):
        # sweep N13 (value_env secret in the accessibility page_url and frame warning): a form sent with GET
        # puts the typed value in the address, which went into step-N-axe.json, the summary and the warning.
        class Page:
            url = 'http://127.0.0.1:1/welcome?user=ann&pw=S3cr3tPw42&pwd=S3cr3t'

            def evaluate(self, expression, arg=None):
                return {'version': quick.AXE_VERSION, 'violations': [], 'incomplete': [], 'frames': 2}

        secrets = {'CT_SHORT': 'S3cr3t', 'CT_TEST_PW': 'S3cr3tPw42'}
        with tempfile.TemporaryDirectory() as tmp:
            results = []
            quick.run_axe(Page(), 'VENDORED-AXE-SOURCE', Path(tmp), 3, 'serious', results, secrets)
            written = (Path(tmp) / 'step-3-axe.json').read_text() + json.dumps(results) + quick.frame_warning(results[0])
            self.assertNotIn('S3cr3t', written)
            self.assertIn('pw=<value of CT_TEST_PW>', written)
            self.assertIn('pwd=<value of CT_SHORT>', written)

    def test_a_url_encoded_value_env_secret_in_the_page_address_is_not_recorded(self):
        # sweep N13, round 2: a form sent with GET percent-encodes the value, so a secret with a space or a
        # symbol reached the address as 'Pa+ss%40w0rd%21' and the raw-value replacement missed it.
        class Page:
            url = 'http://127.0.0.1:1/welcome?pw=Pa+ss%40w0rd%21&alt=Pa%20ss%40w0rd%21'

            def evaluate(self, expression, arg=None):
                return {'version': quick.AXE_VERSION, 'violations': [], 'incomplete': [], 'frames': 2}

        with tempfile.TemporaryDirectory() as tmp:
            results = []
            quick.run_axe(Page(), 'VENDORED-AXE-SOURCE', Path(tmp), 3, 'serious', results, {'CT_PW': 'Pa ss@w0rd!'})
            written = (Path(tmp) / 'step-3-axe.json').read_text() + json.dumps(results) + quick.frame_warning(results[0])
            self.assertNotIn('w0rd', written)
            self.assertIn('pw=<value of CT_PW>&alt=<value of CT_PW>', results[0]['page_url'])

    def test_a_browser_form_encoded_value_env_secret_in_the_page_address_is_not_recorded(self):
        # sweep N13, round 3: a browser's form encoding (WHATWG urlencoded) turns '~' into %7E and keeps
        # '*' while a space becomes '+', so 'S3cr3t~Pw42' reached the address as S3cr3t%7EPw42 and
        # 'Pa ss*w0rd42' as Pa+ss*w0rd42, neither of them a form Python's quote() makes. Hex may be lower case.
        secrets = {'CT_PW': 'S3cr3t~Pw42', 'CT_PW2': 'Pa ss*w0rd42'}

        class Page:
            url = 'http://127.0.0.1:1/welcome?pw=S3cr3t%7EPw42&low=S3cr3t%7ePw42&pw2=Pa+ss*w0rd42'

            def evaluate(self, expression, arg=None):
                return {'version': quick.AXE_VERSION, 'violations': [], 'incomplete': [], 'frames': 2}

        with tempfile.TemporaryDirectory() as tmp:
            results = []
            quick.run_axe(Page(), 'VENDORED-AXE-SOURCE', Path(tmp), 3, 'serious', results, secrets)
            written = (Path(tmp) / 'step-3-axe.json').read_text() + json.dumps(results) + quick.frame_warning(results[0])
            for leak in ('S3cr3t', 'w0rd'):
                self.assertNotIn(leak, written)
            self.assertIn('pw=<value of CT_PW>&low=<value of CT_PW>&pw2=<value of CT_PW2>', results[0]['page_url'])

    @unittest.skipUnless(shutil.which('node'), 'node is not installed')
    def test_axe_script_runs_only_the_injected_copy(self):
        fake = ('!function i(window){var axe=axe||{};axe.version="%s";axe.run=async function(){'
                'return {violations:[{id:"vendored"}],incomplete:[]}};'
                '"function"==typeof window.getComputedStyle&&(window.axe=axe)}("object"==typeof window?window:this);')
        page_axe = '{version: "%s", run: async () => ({violations: [], incomplete: []})}' % quick.AXE_VERSION
        cases = {
            'page bundles axe': ('window.axe = %s;' % page_axe, quick.AXE_VERSION, 'vendored'),
            'element with id axe': ('window.axe = {tagName: "DIV"};', quick.AXE_VERSION, 'vendored'),
            'page pins window.axe': ('Object.defineProperty(window, "axe", {value: %s, writable: false});' % page_axe,
                                     quick.AXE_VERSION, 'error'),
            'wrong vendored version': ('', '4.0.0', 'error'),
        }
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / 'real.js'   # the real vendored file still parses inside the wrapper
            real.write_text('const f = ' + quick.axe_script(quick.load_axe()) + ';\n')
            subprocess.run(['node', '--check', str(real)], check=True, timeout=60)
            for label, (setup, version, expected) in cases.items():
                with self.subTest(label):
                    script = Path(tmp) / 'run.js'
                    script.write_text('const window = {document: {querySelectorAll: () => [1, 2]}, getComputedStyle() {}};\nconst document = window.document;\n' + setup + '\n'
                                      'const f = ' + quick.axe_script(fake % version) + ';\n'
                                      'f(%s).then(r => process.stdout.write(JSON.stringify(r)));\n' % json.dumps(quick.AXE_VERSION))
                    out = json.loads(subprocess.run(['node', str(script)], capture_output=True, text=True, timeout=30, check=True).stdout)
                    if expected == 'error':
                        self.assertIn('could not be installed', out['error'])
                    else:
                        self.assertEqual((out['version'], out['violations'][0]['id']), (quick.AXE_VERSION, 'vendored'))

    def axe_flow(self, frames):
        """A passing journey whose accessibility step saw two undecided checks and the given number of frames."""
        raw = {'version': quick.AXE_VERSION, 'violations': [], 'frames': frames,
               'incomplete': [{'id': 'color-contrast', 'impact': 'serious', 'help': 'h', 'nodes': [{}, {}]},
                              {'id': 'aria-hidden-focus', 'impact': 'serious', 'help': 'h', 'nodes': [{}]}]}
        original = FakePage.evaluate if hasattr(FakePage, 'evaluate') else None
        # axe answers raw; the blur check before and after each step still gets the fake page's own answer.
        FakePage.evaluate = lambda page, expression, arg=None: (original(page, expression, arg)
                                                                if expression == quick.BLUR_SCRIPT else raw)
        self.addCleanup(lambda: setattr(FakePage, 'evaluate', original) if original else delattr(FakePage, 'evaluate'))
        flow = {'id': 'F001', 'title': 't', 'steps': [{'action': 'goto', 'path': '/'}, {'action': 'accessibility'}]}
        browser = FakeBrowser(FakeApp({'/': (200, '/', {'h1': 'Notes'})}))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        report = {'status': 'running', 'mode': 'local', 'flows': []}
        quick.run_flow(browser, fake_expect, flow, FakeApp.origin, Path(tmp.name), report, 'AXE')
        return report['flows'][0], Path(tmp.name)

    def test_summary_and_report_show_needs_review_and_frames(self):
        flow, out = self.axe_flow(frames=1)
        entry = json.loads((out / 'summary.json').read_text())['flows'][0]['accessibility'][0]
        self.assertEqual((entry['needs_review'], entry['frames_not_checked'], entry['page_url']), (2, 1, FakeApp.origin + '/'))
        page = (out / 'report.html').read_text()
        self.assertIn('0 violation(s), 0 at or above serious, 2 need review by a person, 1 frame(s) not checked, '
                      'on ' + FakeApp.origin + '/', page)

    def test_unchecked_frames_add_a_warning_without_failing(self):
        flow, out = self.axe_flow(frames=2)
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        self.assertEqual(flow['warnings'], [f'step 2: accessibility checked the top document of {FakeApp.origin}/ only; '
                                            '2 frame(s) on it were not checked'])
        self.assertIn('2 frame(s) on it were not checked', (out / 'report.html').read_text())
        # On a receipt the assertion still passes, and says what it did not cover.
        entries = quick.flow_assertions({'status': 'pass', 'flows': [flow]}, 'F001')
        self.assertEqual([e['passed'] for e in entries], [True])
        self.assertIn('2 need review by a person, 2 frame(s) not checked', entries[0]['observed'])
        flow, _ = self.axe_flow(frames=0)
        self.assertNotIn('warnings', flow)

    def test_report_lists_faults_and_the_accessibility_caveat(self):
        with tempfile.TemporaryDirectory() as tmp:
            steps = [{'action': 'drop_response', 'method': 'POST', 'path': '/items'}, {'action': 'accessibility', 'impact': 'serious'}]
            faults = [{'id': 1, 'action': 'drop_response', 'method': 'POST', 'path': '/items', 'from_step': 1, 'until_step': None, 'hits': 2}]
            axe = [{'step': 2, 'artifact': 'step-2-axe.json', 'impact_threshold': 'serious', 'axe_version': '4.10.3', 'violations': 1, 'failing': 0}]
            report = {'status': 'pass', 'mode': 'local', 'flows': [{'id': 'F001', 'title': 't', 'status': 'pass', 'steps': steps, 'faults': faults, 'accessibility': axe}]}
            quick.save_report(Path(tmp), report)
            page = (Path(tmp) / 'report.html').read_text()
            self.assertIn('let POST /items reach the server, then drop the response', page)
            self.assertIn('triggered 2', page)
            self.assertIn('only part of accessibility', page)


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



# ---- Multi-user, permission, concurrency and time scenarios (fakes; Playwright is not needed) ----

def multi_flow(steps, actors=('alice', 'bob'), **extra):
    return dict({'id': 'M001', 'title': 'multi', 'actors': list(actors), 'steps': steps}, **extra)


def read_flow(flow):
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / 'config.json'
        file.write_text(json.dumps({'version': 1, 'base_url': 'http://127.0.0.1:4319', 'start': ['python3', 'app.py'], 'flows': [flow]}))
        return quick.read_config(file)


ALICE_TEXT = {'actor': 'alice', 'action': 'text', 'selector': '#body', 'value': 'x'}


class MultiUserConfigTests(unittest.TestCase):
    def test_example_journeys_are_valid_and_existing_journeys_are_unchanged(self):
        for variant in ('broken', 'fixed'):
            flows = quick.read_config(ROOT / f'examples/multi-user/{variant}.json')['flows']
            self.assertEqual([f['id'] for f in flows], ['F001', 'F002', 'F003', 'F004', 'F005', 'F006'])
        flow = quick.read_config(ROOT / 'examples/quickstart/broken.json')['flows'][0]
        self.assertEqual(quick.flow_actors(flow), [quick.DEFAULT_ACTOR])
        self.assertEqual(quick.step_actors(flow, flow['steps'][0]), [quick.DEFAULT_ACTOR])

    def test_valid_multi_user_and_clock_steps_are_accepted(self):
        data = read_flow(multi_flow([
            {'actor': 'bob', 'action': 'clock_install', 'time': '2026-03-01T09:00:00+01:00'},
            {'actor': 'alice', 'action': 'goto', 'path': '/login?as=alice'},
            {'action': 'goto', 'path': '/notes/1'},                                  # default actor: alice
            {'actor': 'bob', 'action': 'denied', 'path': '/notes/1', 'status': [403, 404], 'absent_text': 'secret'},
            {'actor': 'bob', 'action': 'denied', 'path': '/notes/1', 'redirect_to': '/login'},
            {'actor': 'bob', 'action': 'denied', 'path': '/notes/1', 'selector': 'h1', 'value': 'Not allowed'},
            {'actor': 'bob', 'action': 'denied', 'method': 'PUT', 'path': '/api/notes/1', 'body': {'text': 'x'}, 'status': 403},
            {'actor': 'bob', 'action': 'clock_advance', 'by': '3d'},
            {'action': 'together', 'expect_status': 409, 'steps': [{'actor': 'alice', 'action': 'click', 'selector': '#save'},
                                                                   {'actor': 'bob', 'action': 'click', 'selector': '#save'}]},
            {'actor': 'alice', 'action': 'accessibility'}, ALICE_TEXT],
            timezone='Europe/Berlin', server_time='reset command moved the session start back by one hour'))
        self.assertEqual(len(data['flows'][0]['steps']), 11)
        self.assertEqual(quick.step_actors(data['flows'][0], data['flows'][0]['steps'][2]), ['alice'])
        self.assertEqual(quick.step_actors(data['flows'][0], data['flows'][0]['steps'][8]), ['alice', 'bob'])
        read_steps([{'action': 'clock_install'}, {'action': 'goto', 'path': '/'}, {'action': 'clock_advance', 'by': 1500},
                    {'action': 'denied', 'path': '/admin', 'status': 403}])   # single-actor flows can use both

    def test_malformed_multi_user_config_is_rejected_with_a_clear_message(self):
        together = lambda *subs, **kw: dict({'action': 'together', 'steps': list(subs)}, **kw)
        click = lambda actor: {'actor': actor, 'action': 'click', 'selector': '#save'}
        cases = {
            'actors must be': multi_flow([ALICE_TEXT], actors=['Alice']),
            'actors must be ': multi_flow([ALICE_TEXT], actors=['a', 'a']),
            'actors must be  ': multi_flow([ALICE_TEXT], actors=['a', 'b', 'c', 'd', 'e', 'f']),
            'unknown actor': multi_flow([{'actor': 'mallory', 'action': 'goto', 'path': '/'}, ALICE_TEXT]),
            'needs a flow-level actors list': {'id': 'M', 'steps': [{'actor': 'alice', 'action': 'goto', 'path': '/'}, {'action': 'count', 'selector': 'li', 'value': 1}]},
            'only supported in single-actor flows': multi_flow([{'action': 'offline'}, {'action': 'online'}, ALICE_TEXT]),
            "unsupported fields ['actor']": multi_flow([{'action': 'fail_request', 'actor': 'bob', 'method': 'GET', 'path': '/x'}, ALICE_TEXT], actors=['bob']),
            'at least two actors': multi_flow([together(click('alice'), click('bob')), ALICE_TEXT], actors=['alice']),
            'each actor may appear once': multi_flow([together(click('alice'), click('alice')), ALICE_TEXT]),
            'exactly': multi_flow([together(click('alice'), {'actor': 'bob', 'action': 'fill', 'selector': '#x'}), ALICE_TEXT]),
            'does not take an actor': multi_flow([dict(together(click('alice'), click('bob')), actor='alice'), ALICE_TEXT]),
            'expect_status must be': multi_flow([together(click('alice'), click('bob'), expect_status=200), ALICE_TEXT]),
            'A missing element alone is not proof': multi_flow([{'actor': 'bob', 'action': 'denied', 'path': '/notes/1'}]),
            'denied: path must be': multi_flow([{'actor': 'bob', 'action': 'denied', 'path': '//evil.test/x', 'status': 403}]),
            'denied: status must be a 400-599': multi_flow([{'actor': 'bob', 'action': 'denied', 'path': '/n', 'status': 200}]),
            'denied: status must be a 400-599 ': multi_flow([{'actor': 'bob', 'action': 'denied', 'method': 'DELETE', 'path': '/n', 'status': 204}]),
            # A redirect after a write is what many apps answer when the write SUCCEEDED.
            'denied: status must be a 400-599  ': multi_flow([{'actor': 'bob', 'action': 'denied', 'method': 'POST', 'path': '/n', 'status': 303}]),
            'denied: status must be a 400-599   ': multi_flow([{'actor': 'bob', 'action': 'denied', 'method': 'PUT', 'path': '/n', 'status': [403, 302]}]),
            'replaces status': multi_flow([{'actor': 'bob', 'action': 'denied', 'path': '/n', 'status': 403, 'redirect_to': '/login'}]),
            'differ from path': multi_flow([{'actor': 'bob', 'action': 'denied', 'path': '/login', 'redirect_to': '/login'}]),
            'only apply to GET': multi_flow([{'actor': 'bob', 'action': 'denied', 'method': 'POST', 'path': '/n', 'status': 403, 'selector': 'h1', 'value': 'No'}]),
            'body must be a JSON object': multi_flow([{'actor': 'bob', 'action': 'denied', 'path': '/n', 'status': 403, 'body': {'a': 1}}]),
            'absent_text must be': multi_flow([{'actor': 'bob', 'action': 'denied', 'path': '/n', 'status': 403, 'absent_text': 'ab'}]),
            "denied: unsupported fields ['url']": multi_flow([{'actor': 'bob', 'action': 'denied', 'path': '/n', 'status': 403, 'url': 'http://evil.test'}]),
            'timezone must be': multi_flow([ALICE_TEXT], timezone='Mars/Olympus Mons'),
        }
        for message, flow in cases.items():
            with self.subTest(message), self.assertRaises(ValueError) as caught:
                read_flow(flow)
            self.assertIn(message.strip(), str(caught.exception))

    def test_malformed_clock_config_is_rejected_with_a_clear_message(self):
        goto = {'action': 'goto', 'path': '/'}
        cases = {
            'offset': [{'action': 'clock_install', 'time': '2026-03-01T09:00:00'}],                 # no timezone offset
            'offset ': [{'action': 'clock_install', 'time': 'tomorrow'}],
            'before user opens a page': [goto, {'action': 'clock_install'}],
            'at most once per actor': [{'action': 'clock_install'}, {'action': 'clock_install'}],
            'needs an earlier clock_install': [goto, {'action': 'clock_advance', 'by': '1m'}],
            'by must be': [{'action': 'clock_install'}, {'action': 'clock_advance', 'by': '1 week'}],
            'by must be ': [{'action': 'clock_install'}, {'action': 'clock_advance', 'by': 0}],
            'by must be  ': [{'action': 'clock_install'}, {'action': 'clock_advance', 'by': True}],
            'by must be   ': [{'action': 'clock_install'}, {'action': 'clock_advance', 'by': '401d'}],
            "clock_install: unsupported fields ['paused']": [{'action': 'clock_install', 'paused': True}],
        }
        for message, steps in cases.items():
            with self.subTest(message), self.assertRaises(ValueError) as caught:
                read_steps(steps + [{'action': 'count', 'selector': 'li', 'value': 1}])
            self.assertIn(message.strip(), str(caught.exception))
        # Each actor has its own clock: installing for bob after alice navigated is fine, after bob navigated is not.
        read_flow(multi_flow([{'actor': 'alice', 'action': 'goto', 'path': '/'}, {'actor': 'bob', 'action': 'clock_install'}, ALICE_TEXT]))
        with self.assertRaises(ValueError):
            read_flow(multi_flow([{'actor': 'bob', 'action': 'denied', 'path': '/n', 'status': 403},
                                  {'actor': 'bob', 'action': 'clock_install'}, ALICE_TEXT]))
        for note in ('short', 'x' * 301):
            with self.subTest(note=note), self.assertRaises(ValueError):
                read_flow(multi_flow([{'actor': 'alice', 'action': 'clock_install'}, ALICE_TEXT], server_time=note))
        with self.assertRaises(ValueError):   # a server_time declaration needs clock steps to belong to
            read_flow(multi_flow([ALICE_TEXT], server_time='reset command moved the session start back'))

    def test_durations_and_times(self):
        self.assertEqual([quick.parse_duration(v) for v in (250, '500ms', '45s', '30m', '2h', '3d')],
                         [250, 500, 45000, 1800000, 7200000, 259200000])
        self.assertEqual(quick.parse_time('2026-03-01T09:00:00Z').utcoffset().total_seconds(), 0)
        self.assertEqual(quick.parse_time('2026-03-01T09:00:00.500-05:00').hour, 9)
        with self.assertRaises(ValueError):   # Python 3.9 and 3.10 accept only 3 or 6 fraction digits
            quick.parse_time('2026-03-01T09:00:00.5-05:00')

    def test_malformed_config_fails_before_any_browser_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            config = root / 'clickthrough.json'
            config.write_text(json.dumps({'version': 1, 'base_url': 'http://127.0.0.1:4319', 'start': ['python3', 'app.py'],
                                          'flows': [multi_flow([{'actor': 'mallory', 'action': 'goto', 'path': '/'}, ALICE_TEXT])]}))
            original, cwd = quick.run_browser, Path.cwd()
            quick.run_browser = lambda *a: self.fail('a browser run started for an invalid configuration')
            try:
                import os
                os.chdir(root)
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    code = quick.main(['check', '--mode', 'local', '--config', str(config), '--output', str(root / 'out')])
                self.assertEqual(code, 2)    # a configuration error, not a failing product
                self.assertIn('unknown actor', stderr.getvalue())
                self.assertFalse((root / 'out').exists())
            finally:
                os.chdir(cwd)
                quick.run_browser = original


    def test_a_wrong_type_anywhere_in_the_config_is_a_config_error_never_a_traceback(self):
        import os
        good_flow = {'id': 'F001', 'title': 't', 'steps': [GOTO, TITLE]}
        base = {'version': 1, 'base_url': 'http://127.0.0.1:4319', 'start': ['python3', 'app.py'], 'flows': [good_flow]}
        top = [('sandbox_files', v) for v in (5, [5], [None], [''], {'a': 1}, 'app.py', [['app.py']])]
        top += [(key, v) for key in ('isolation', 'sessions', 'version', 'base_url', 'start', 'flows')
                for v in (5, None, [5], {'a': 1}, 'x', [None], True)]
        flow_fields = [(key, v) for key in ('viewports', 'signed_in', 'actors', 'steps', 'id')
                       for v in (5, None, [5], {'a': 1}, 'x', [None], True)]
        cases = [dict(base, **{k: v}) for k, v in top]
        cases += [dict(base, flows=[dict(good_flow, **{k: v})]) for k, v in flow_fields]
        cases += [[], 'flows', dict(base, flows=[5]), dict(base, flows=[dict(good_flow, steps=[GOTO, 5])])]
        started = []
        original, cwd = quick.run_browser, Path.cwd()
        quick.run_browser = lambda *a: started.append(a)
        try:
            for config in cases:
                with self.subTest(config=config), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp).resolve()
                    (root / 'app.py').write_text('')
                    (root / 'clickthrough.json').write_text(json.dumps(config))
                    os.chdir(root)
                    stderr = io.StringIO()
                    with contextlib.redirect_stderr(stderr):
                        code = quick.main(['check', '--mode', 'local', '--output', str(root / 'out')])
                    os.chdir(cwd)
                    if started:     # accepted: then it must have been a valid configuration
                        started.clear()
                        quick.read_config(root / 'clickthrough.json')
                        continue
                    self.assertEqual(code, 2, stderr.getvalue())
                    self.assertIn('Clickthrough: ', stderr.getvalue())
        finally:
            os.chdir(cwd)
            quick.run_browser = original


class ClockBookkeepingTests(unittest.TestCase):
    def test_assertion_after_advance_and_a_server_request_is_flagged_browser_clock_only(self):
        clocks = quick.Clocks()
        clocks.install('alice', 1, '2026-03-01T09:00:00Z')
        clocks.request('alice', 2)                       # before any advance: real and browser time agree
        self.assertIsNone(clocks.assertion('alice', 3))
        clocks.advance('alice', 4, 60000)
        self.assertIsNone(clocks.assertion('alice', 5))  # nothing reached the server since the clock moved
        clocks.request('bob', 6)                         # another actor's request says nothing about alice's view
        self.assertIsNone(clocks.assertion('alice', 7))
        clocks.request('alice', 8)
        flag = clocks.assertion('alice', 9)
        self.assertEqual(flag['flag'], 'browser clock only')
        self.assertIn('server clock was not moved', flag['message'])
        self.assertIn('step 8', flag['message'])
        self.assertEqual(clocks.warnings(), [flag['message']])
        self.assertIsNone(clocks.assertion('bob', 10))   # bob never installed a clock
        self.assertEqual(clocks.summary()['actors'][0]['advanced_ms'], 60000)
        self.assertIn('BROWSER clock only', clocks.summary()['note'])

    def test_declared_server_time_replaces_the_flag_and_is_recorded_unverified(self):
        clocks = quick.Clocks('seed command set the session start 16 minutes in the past')
        clocks.install('alice', 1)
        clocks.advance('alice', 2, 16 * 60000)
        clocks.request('alice', 3)
        self.assertIsNone(clocks.assertion('alice', 4))
        self.assertEqual(clocks.warnings(), [])
        summary = clocks.summary()
        self.assertEqual(summary['server_time_declared'], 'seed command set the session start 16 minutes in the past')
        self.assertIn('did not verify', summary['server_time_note'])


class ConcurrencyAndDenialTests(unittest.TestCase):
    def test_together_releases_in_order_and_reports_best_effort_timing(self):
        calls, ticks = [], iter([10.0, 10.001, 10.0025])
        prepared = [('alice', '#save', lambda: calls.append('alice')), ('bob', '#save', lambda: calls.append('bob'))]
        record = quick.release_together(prepared, now=lambda: next(ticks))
        self.assertEqual(calls, ['alice', 'bob'])
        self.assertEqual(record['order'], ['alice', 'bob'])
        self.assertEqual([r['at_ms'] for r in record['released']], [1.0, 2.5])
        self.assertEqual(record['spread_ms'], 2.5)
        self.assertIn('not a guaranteed race', record['note'])

    def test_denial_must_be_a_real_denial(self):
        step = {'action': 'denied', 'path': '/notes/1', 'status': [403, 404], 'absent_text': 'salary review'}
        quick.judge_denial(step, 404, '/notes/1', '<h1>Not found</h1>')
        for status, content, message in ((200, '<p>salary review</p>', 'answered 200'),
                                         (None, '', 'not checked'),
                                         (404, '<p>Not found. salary review</p>', 'exposed')):
            with self.subTest(message), self.assertRaises(AssertionError) as caught:
                quick.judge_denial(step, status, '/notes/1', content)
            self.assertIn(message, str(caught.exception))
        redirect = {'action': 'denied', 'path': '/notes/1', 'redirect_to': '/login'}
        quick.judge_denial(redirect, 200, '/login', 'Sign in')
        for status, path in ((200, '/notes/1'), (500, '/login')):
            with self.subTest(status=status, path=path), self.assertRaises(AssertionError):
                quick.judge_denial(redirect, status, path, '')
        write = {'action': 'denied', 'method': 'PUT', 'path': '/api/notes/1', 'status': 403}
        with self.assertRaises(AssertionError):
            quick.judge_denial(write, 200, '/api/notes/1', '{}')
        # Even a declared 3xx (refused by validation) is never a write refusal on its own.
        with self.assertRaises(AssertionError):
            quick.judge_denial(dict(write, status=[303, 403]), 303, '/notes/1', '')
        sent_away = {'action': 'denied', 'method': 'POST', 'path': '/notes/1/edit', 'redirect_to': '/login'}
        quick.validate_denied(sent_away)
        quick.judge_denial(sent_away, 303, '/login', '')
        for status, path in ((303, '/notes/1'), (200, '/login'), (403, '/login'), (303, 'http://evil.test/login')):
            with self.subTest(status=status, path=path), self.assertRaises(AssertionError):
                quick.judge_denial(sent_away, status, path, '')

    def test_redirect_path_of_a_write_is_its_location_on_the_same_origin(self):
        origin = 'http://127.0.0.1:4319'
        def response(status, location=None):
            r = FakeResponse(origin + '/notes/1/edit', status)
            r.headers = {'location': location} if location else {}
            return r
        self.assertEqual(quick.redirect_path(origin, response(303, '/login?next=x')), '/login')
        self.assertEqual(quick.redirect_path(origin, response(302, origin + '/login')), '/login')
        self.assertEqual(quick.redirect_path(origin, response(303, 'http://evil.test/login')), 'http://evil.test/login')
        self.assertEqual(quick.redirect_path(origin, response(403)), '/notes/1/edit')

    def test_a_denied_write_without_an_owner_check_is_warned_about(self):
        put = {'actor': 'bob', 'action': 'denied', 'method': 'PUT', 'path': '/api/notes/1', 'status': 403}
        unchecked = multi_flow([ALICE_TEXT, put])
        self.assertEqual(list(quick.write_denial_warnings(unchecked)), [2])
        self.assertIn('does not prove the write was not applied', quick.write_denial_warnings(unchecked)[2])
        self.assertEqual(quick.write_denial_warnings(multi_flow([put, ALICE_TEXT])), {})
        bob_text = dict(ALICE_TEXT, actor='bob')
        self.assertEqual(list(quick.write_denial_warnings(multi_flow([put, bob_text]))), [1])  # bob checking is not the owner
        single = {'id': 'S', 'steps': [{'action': 'denied', 'method': 'DELETE', 'path': '/n', 'status': 403},
                                       {'action': 'count', 'selector': 'li', 'value': 1}]}
        self.assertEqual(quick.write_denial_warnings(single), {})
        self.assertEqual(quick.write_denial_warnings({'id': 'G', 'steps': [{'action': 'denied', 'path': '/n', 'status': 403}]}), {})

    def test_expected_status_marks_one_http_error_and_its_browser_message_only(self):
        events = [{'kind': 'http', 'step': 5, 'status': 404, 'url': 'u'},
                  {'kind': 'console', 'step': 5, 'message': 'Failed to load resource: the server responded with a status of 404 (Not Found)'},
                  {'kind': 'http', 'step': 5, 'status': 404, 'url': 'other'},
                  {'kind': 'http', 'step': 5, 'status': 500, 'url': 'u'},
                  {'kind': 'http', 'step': 6, 'status': 404, 'url': 'u'},
                  {'kind': 'console', 'step': 5, 'message': 'TypeError: boom'}]
        self.assertEqual(quick.expect_status_events(events, 5, 404, label='denied step 5'), 1)
        self.assertEqual([e.get('expected_by') for e in events], ['denied step 5', 'denied step 5', None, None, None, None])
        faults = quick.Faults()
        faults.events = events
        self.assertEqual(len(faults.resolve()[0]), 4)   # everything else is still an unexpected error
        late = [{'kind': 'http', 'step': 8, 'status': 409, 'sent_at_step': 7},
                {'kind': 'http', 'step': 9, 'status': 409, 'sent_at_step': 7}]
        quick.expect_status_events(late, 7, 409, limit=1, later=True)
        self.assertEqual([e.get('expected_by') for e in late], ['step 7', None])   # at most n - 1 losers

    def test_a_late_expected_status_counts_only_answers_to_requests_sent_during_that_step(self):
        """sweep N14: the answer to a released click may arrive while a later step runs, but a 409 or 500 that a
        later step's own request got is a real error, not the refusal the earlier step declared."""
        message = 'Failed to load resource: the server responded with a status of 409 (Conflict)'
        events = [{'kind': 'http', 'step': 8, 'status': 409, 'url': 'u/b', 'sent_at_step': 8},     # step 8's own request
                  {'kind': 'console', 'step': 8, 'message': message, 'url': 'u/b'},
                  {'kind': 'http', 'step': 9, 'status': 409, 'url': 'u/c'},                        # sent before routing
                  {'kind': 'http', 'step': 6, 'status': 409, 'url': 'u/a', 'sent_at_step': 6}]     # an earlier step's
        self.assertEqual(quick.expect_status_events(events, 7, 409, limit=1, later=True), 0)
        self.assertEqual([e.get('expected_by') for e in events], [None] * 4)   # no refusal from step 7 at all
        events = [{'kind': 'console', 'step': 8, 'message': message, 'url': 'u/b'},
                  {'kind': 'http', 'step': 8, 'status': 409, 'url': 'u/b', 'sent_at_step': 8},
                  {'kind': 'http', 'step': 8, 'status': 409, 'url': 'u/a', 'sent_at_step': 7},
                  {'kind': 'console', 'step': 8, 'message': message, 'url': 'u/a'}]
        self.assertEqual(quick.expect_status_events(events, 7, 409, limit=1, later=True), 1)
        self.assertEqual([e.get('expected_by') for e in events], [None, None, 'step 7', 'step 7'])


class FakeClock:
    def __init__(self):
        self.calls = []

    def install(self, time=None):
        self.calls.append(('install', time))

    def fast_forward(self, ticks):
        self.calls.append(('fast_forward', ticks))


class FakeRequest:
    def __init__(self, url, resource_type='document', redirected_from=None, response=None):
        self.url, self.resource_type, self.redirected_from, self._response = url, resource_type, redirected_from, response

    def response(self):
        return self._response


class FakeResponse:
    """body None: the body cannot be read (as for a redirect response in the browser)."""
    def __init__(self, url, status, body='', content_type='text/html', request=None):
        self.url, self.status, self._body = url, status, body
        self.headers = {'content-type': content_type} if content_type else {}
        self.request = request or FakeRequest(url)

    def text(self):
        return self._body

    def body(self):
        if self._body is None:
            raise RuntimeError('Response body is unavailable for redirect responses')
        return self._body.encode()


class FakeRoute:
    def __init__(self, url, method='GET'):
        self.request = type('Request', (), {'url': url, 'method': method})()
        self.outcome = None

    def fulfill(self, status, **kw):
        self.outcome = ('fulfilled', status)

    def abort(self, *args):
        self.outcome = 'aborted'

    def continue_(self):
        self.outcome = 'continued'


class FakeElement:
    def __init__(self, page, selector):
        self.page, self.selector = page, selector

    def evaluate(self, expression):
        self.page.app.clicks.append((self.page.actor, self.selector))
        after = self.page.app.after_click.get(self.selector)
        if after:
            after(self.page)


class FakeLocator:
    def __init__(self, page, selector):
        self.page, self.selector = page, selector

    def fill(self, value):
        self.page.dom[self.selector] = value
        if self.page.context.tracing_on:
            self.page.context.traced.append(value)
        if self.selector in self.page.app.fill_errors:      # as a Playwright timeout whose call log echoes the value
            raise RuntimeError(f'Locator.fill: Timeout 4000ms exceeded. Call log: fill("{value}")')

    def click(self, trial=False):
        if not trial:
            self.page.app.clicks.append((self.page.actor, self.selector))
            after = self.page.app.after_click.get(self.selector)
            if after:
                after(self.page)

    def select_option(self, value):
        self.page.app.selected.append((self.selector, value))

    def set_input_files(self, files):
        self.page.app.uploads.append((self.selector, files))

    def dblclick(self):
        for _ in range(2):
            self.page.app.clicks.append((self.page.actor, self.selector))
        after = self.page.app.after_click.get(self.selector)
        if after:
            after(self.page)

    def element_handle(self):
        return FakeElement(self.page, self.selector)


class FakePage:
    def __init__(self, context):
        self.context, self.app, self.actor = context, context.app, context.index
        self.url, self.dom, self.handlers = 'about:blank', {}, {}
        self.focus, self.keys = None, []
        self.keyboard = type('Keyboard', (), {'press': lambda _, key: self.press(key)})()
        self.video = type('Video', (), {'path': lambda _: str(context.video)})()

    def on(self, event, handler):
        self.handlers[event] = handler

    def goto(self, url):
        route = FakeRoute(url)
        self.context.route_handler(route)
        self.app.requests.append((self.context.index, url, route.outcome))
        self.app.history.setdefault(self.actor, []).append(url)
        status, final, dom, *raw = self.app.pages.get(urlparse(url).path, (200, urlparse(url).path, {}))
        previous = None
        for hop_path, hop_status in self.app.hops.get(urlparse(url).path, []):   # redirect hops, body unreadable
            request = FakeRequest(self.app.origin + hop_path, redirected_from=previous)
            request._response = FakeResponse(request.url, hop_status, None, request=request)
            self.handlers['response'](request._response)
            previous = request
        self.url, self.dom = self.app.origin + final, dict(dom)
        response = FakeResponse(self.app.origin + final, status, raw[0] if raw else ' '.join(dom.values()),
                                request=FakeRequest(self.app.origin + final, redirected_from=previous))
        self.handlers['response'](response)
        for api_path, api_status, body, kind in self.app.xhr.get(urlparse(url).path, []):   # the page asks its API
            api = FakeResponse(self.app.origin + api_path, api_status, body, kind,
                               FakeRequest(self.app.origin + api_path, 'fetch'))
            self.handlers['response'](api)
            if api_status >= 400:
                self.handlers['console'](type('Message', (), {
                    'type': 'error', 'location': {'url': api.url},
                    'text': f'Failed to load resource: the server responded with a status of {api_status} ()'})())
        return response

    def wait_for_load_state(self, state):
        self.app.waited.append(state)

    def evaluate(self, expression, arg=None):
        """The page width, as the app's content width against this context's viewport; or the blur check, which
        reports the app's sensitive elements as blurred unless the app says otherwise."""
        if expression == quick.BLUR_SCRIPT:
            self.context.blur_checks.append(arg)
            if self.app.blur_answer is not None:
                return self.app.blur_answer(self, arg)
            return {'invalid': [], 'found': 0, 'unblurred': 0, 'restored': 0}
        assert expression == quick.FITS_SCRIPT, expression
        if self.app.content_width is None:
            raise RuntimeError('Execution context was destroyed')
        return {'content': self.app.content_width(self.context.options['viewport']['width']),
                'viewport': self.context.options['viewport']['width']}

    def press(self, key):
        """Tab and Shift+Tab move through the app's tab order; Enter clicks the focused control."""
        self.keys.append(key)
        order = self.app.tab_order
        if key in ('Tab', 'Shift+Tab') and order:
            at = order.index(self.focus) if self.focus in order else (-1 if key == 'Tab' else 0)
            self.focus = order[(at + (1 if key == 'Tab' else -1)) % len(order)]
        elif key == 'Enter' and self.focus:
            self.app.clicks.append((self.actor, self.focus))

    def reload(self):
        return self.goto(self.url)

    def go_back(self):
        return self.travel(-1)

    def go_forward(self):
        return self.travel(1)

    def travel(self, by):
        """As in Chromium: the tab's history starts with about:blank, and going back to it gives no response."""
        history = ['about:blank'] + self.app.history.setdefault(self.actor, [])
        at = history.index(self.url) if self.url in history else len(history) - 1
        if not 0 <= at + by < len(history):
            return None
        self.url = history[at + by]
        return None if self.url == 'about:blank' else FakeResponse(self.url, 200)

    def content(self):
        return ' '.join(self.dom.values())

    def locator(self, selector):
        return FakeLocator(self, selector)

    def screenshot(self, path, full_page=False, mask=()):
        self.context.masks.append((Path(path).name, [m.selector for m in mask]))
        Path(path).write_bytes(b'png')


class FakeContext:
    def __init__(self, app, options, index):
        self.app, self.options, self.index = app, options, index
        self.clock = FakeClock()
        self.calls = []
        self.jar = [{'name': 'sid', 'value': f'secret-cookie-{index}', 'domain': '127.0.0.1', 'path': '/'},
                    {'name': 'theme', 'value': 'dark', 'domain': '127.0.0.1', 'path': '/'}]
        self.video = Path(options['record_video_dir']) / f'random-{index}.webm'
        self.trace_calls = []
        self.init_scripts, self.blur_checks, self.masks = [], [], []
        self.traced = []           # what a real trace would store: every value typed while tracing was on
        self.tracing_on = True
        this = self

        class Tracing:
            def start(self, **kw):
                pass

            def stop_chunk(self, path=None):
                this.trace_calls.append(('tracing.stop_chunk', Path(path).name))
                Path(path).write_bytes(b'zip:' + '|'.join(this.traced).encode())
                this.tracing_on = False

            def stop(self, path=None):
                this.trace_calls.append(('tracing.stop', Path(path).name if path else None))
                if path:
                    Path(path).write_bytes(b'zip:' + '|'.join(this.traced).encode())
        self.tracing = Tracing()
        self.request = type('Request', (), {'fetch': lambda _, url, **kw: app.fetch(self, url, **kw)})()

    def set_default_timeout(self, ms):
        pass

    def add_init_script(self, script):
        self.init_scripts.append(script)

    def expose_binding(self, name, callback):
        self.bindings = {**getattr(self, 'bindings', {}), name: callback}

    def cookies(self):
        return [dict(c) for c in self.jar]

    def clear_cookies(self, name=None):
        self.calls.append(('clear_cookies', name))
        self.jar = [c for c in self.jar if name is not None and c['name'] != name]

    def add_cookies(self, cookies):
        self.calls.append(('add_cookies', cookies))
        self.jar += [dict(c) for c in cookies]

    def storage_state(self):
        return {'cookies': [{'name': 'sid', 'value': f'secret-cookie-{self.index}', 'domain': '127.0.0.1', 'path': '/'}],
                'origins': []}

    def route(self, pattern, handler):
        self.route_handler = handler

    def new_page(self):
        self.page = FakePage(self)
        return self.page

    def close(self):
        self.video.write_bytes(b'webm')


class FakeBrowser:
    def __init__(self, app):
        self.app, self.contexts = app, []

    def new_context(self, **options):
        context = FakeContext(self.app, options, len(self.contexts))
        self.contexts.append(context)
        return context


class FakeApp:
    origin = 'http://127.0.0.1:4319'

    def __init__(self, pages=None, fetch_status=404):
        self.pages, self.fetch_status = pages or {}, fetch_status
        self.requests, self.clicks, self.fetches, self.waited = [], [], [], []
        self.hops, self.xhr, self.fetch_bodies = {}, {}, {}
        self.tab_order, self.after_click, self.history = [], {}, {}
        self.selected, self.uploads = [], []
        self.content_width = lambda viewport: viewport      # the page fits unless a test says otherwise
        self.fill_errors = set()
        self.blur_answer = None     # (page, arg) -> the blur check's answer; None: nothing sensitive, all blurred

    def fetch(self, context, url, **kw):
        self.fetches.append((context.index, url, kw))
        return FakeResponse(url, self.fetch_status, self.fetch_bodies.get(urlparse(url).path, ''))


def fake_expect(locator):
    class Expectation:
        def to_have_text(self, value):
            if locator.page.dom.get(locator.selector) != value:
                raise AssertionError(f'expected {value!r}, got {locator.page.dom.get(locator.selector)!r}')

        def to_have_count(self, value):
            pass

        def to_be_focused(self):
            if locator.page.focus != locator.selector:
                raise AssertionError(f'expected focus on {locator.selector!r}, it is on {locator.page.focus!r}')
    return Expectation()


def run_fake(flow, app):
    browser = FakeBrowser(app)
    tmp = tempfile.TemporaryDirectory()
    out = Path(tmp.name)
    report = {'status': 'running', 'mode': 'local', 'flows': []}
    quick.run_flow(browser, fake_expect, flow, app.origin, out, report, None)
    return report['flows'][0], out, browser, tmp


def run_config_fake(test, config, app, browser=None):
    """Sign in the config's sessions, then run its flows, as run_browser does after the app is up.
    Returns (report, out, browser)."""
    browser = browser or FakeBrowser(app)
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    out = Path(tmp.name)
    report = {'status': 'running', 'mode': 'local', 'flows': []}
    states = quick.sign_in(browser, fake_expect, config, app.origin, out, report, None)
    for flow in config['flows']:
        quick.run_flow(browser, fake_expect, flow, app.origin, out, report, None, states)
    report['status'] = quick.run_status(report['flows'] + report.get('sessions', []))
    quick.save_report(out, report)
    return report, out, browser


class NoClockBrowser(FakeBrowser):
    """Contexts without a clock API, as in a Playwright release before 1.45."""
    def new_context(self, **options):
        context = FakeContext(self.app, options, len(self.contexts))
        del context.clock
        self.contexts.append(context)
        return context


def run_main_with_fakes(test, flows, browser_cls=FakeBrowser, app=None, args=(), env=None, extra=None, pre_existing=()):
    """Run quick.main('check') in a temporary project with run_browser replaced by fakes. Returns (summary, exit, root).
    pre_existing: files that appear in the project once the run has started (after its empty-output check)."""
    import os
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    root = Path(tmp.name).resolve()
    config = root / 'clickthrough.json'
    config.write_text(json.dumps({'version': 1, 'base_url': 'http://127.0.0.1:4319', 'start': ['python3', 'app.py'],
                                  'flows': flows, **(extra or {})}))
    app = app or FakeApp()

    def fake_run_browser(config_data, project, out, report):
        for name in pre_existing:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text('x')
        browser = browser_cls(app)
        states = quick.sign_in(browser, fake_expect, config_data, app.origin, out, report, None)
        for flow in config_data['flows']:
            quick.run_flow(browser, fake_expect, flow, app.origin, out, report, None, states)
    original, cwd, saved_env = quick.run_browser, Path.cwd(), dict(os.environ)
    quick.run_browser = fake_run_browser
    try:
        os.chdir(root)
        os.environ.update(env or {})
        out = list(args)
        if '--output' not in out and not (env or {}).get('CT_EVIDENCE_DIR'):
            out += ['--output', str(root / 'out')]
        code = quick.main(['check', '--mode', 'local', '--config', str(config), *out])
    finally:
        os.chdir(cwd)
        os.environ.clear()
        os.environ.update(saved_env)
        quick.run_browser = original
    summary_dir = Path(out[out.index('--output') + 1]) if '--output' in out else Path(env['CT_EVIDENCE_DIR']) / 'browser'
    if not (summary_dir / 'summary.json').exists():
        return None, code, root
    report = json.loads((summary_dir / 'summary.json').read_text())
    report['_out'] = str(summary_dir)
    return report, code, root


class MultiUserRunTests(unittest.TestCase):
    ISOLATION = multi_flow([
        {'actor': 'alice', 'action': 'goto', 'path': '/notes/1'},
        {'actor': 'alice', 'action': 'text', 'selector': '#body', 'value': 'Alice secret'},
        {'actor': 'bob', 'action': 'denied', 'path': '/notes/1', 'status': [403, 404], 'absent_text': 'Alice secret'},
        {'actor': 'bob', 'action': 'denied', 'method': 'PUT', 'path': '/api/notes/1', 'body': {'text': 'x'}, 'status': [403, 404]},
        {'action': 'together', 'expect_status': 409, 'steps': [{'actor': 'alice', 'action': 'click', 'selector': '#save'},
                                                               {'actor': 'bob', 'action': 'click', 'selector': '#save'}]},
        {'actor': 'alice', 'action': 'text', 'selector': '#body', 'value': 'Alice secret'}])

    def isolation_app(self, bob_sees_note=False):
        app = FakeApp()
        alice = (200, '/notes/1', {'#body': 'Alice secret'})
        app.pages = {'/notes/1': alice}
        if not bob_sees_note:
            original = FakePage.goto

            def goto(page, url):
                if page.context.index == 1 and urlparse(url).path == '/notes/1':
                    app.pages['/notes/1'] = (404, '/notes/1', {'h1': 'Not found'})
                try:
                    return original(page, url)
                finally:
                    app.pages['/notes/1'] = alice
            self.addCleanup(setattr, FakePage, 'goto', original)
            FakePage.goto = goto
        return app

    def test_each_actor_gets_its_own_context_and_every_step_is_labelled(self):
        flow, out, browser, tmp = run_fake(self.ISOLATION, self.isolation_app())
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        self.assertEqual(len(browser.contexts), 2)
        self.assertIsNot(browser.contexts[0], browser.contexts[1])
        self.assertEqual(flow['actors'], ['alice', 'bob'])
        self.assertEqual([e['actor'] for e in flow['step_log']], ['alice', 'alice', 'bob', 'bob', 'alice, bob', 'alice'])
        names = {Path(p).name for p in flow['artifacts']}
        for name in ('step-1-alice.png', 'step-3-bob.png', 'step-5-alice.png', 'step-5-bob.png', 'trace-alice.zip',
                     'trace-bob.zip', 'video-alice.webm', 'video-bob.webm', 'steps.json', 'events.json'):
            self.assertIn(name, names)
        self.assertFalse(any(n.startswith('random-') for n in names))
        steps_json = json.loads((out / 'M001/steps.json').read_text())
        self.assertEqual(steps_json[2]['actor'], 'bob')
        page = (out / 'report.html').read_text()
        self.assertIn('[bob] Confirm GET /notes/1 is denied: status 403 or 404', page)
        self.assertIn('[alice] Open /notes/1', page)
        self.assertIn('not a guaranteed race', page)
        events = json.loads((out / 'M001/events.json').read_text())
        http = [e for e in events if e['kind'] == 'http']
        self.assertEqual([(e['actor'], e['status'], e.get('expected_by')) for e in http], [('bob', 404, 'denied step 3')])
        fetch = browser.app.fetches[0]
        self.assertEqual((fetch[0], fetch[1], fetch[2]['method'], fetch[2]['max_redirects']), (1, FakeApp.origin + '/api/notes/1', 'PUT', 0))
        self.assertEqual(browser.app.clicks, [(0, '#save'), (1, '#save')])   # each actor's own page
        self.assertEqual(flow['together'][0]['order'], ['alice', 'bob'])

    def test_a_redirect_after_a_write_is_not_a_denial_and_unchecked_writes_are_flagged(self):
        put = {'actor': 'bob', 'action': 'denied', 'method': 'POST', 'path': '/notes/1/edit', 'redirect_to': '/login'}
        app = FakeApp(fetch_status=303)    # the app saved bob's edit, then redirected him to the note
        app.fetch = lambda context, url, **kw: setattr(app, 'last', kw) or type(
            'R', (), {'url': url, 'status': 303, 'headers': {'location': '/notes/1'}, 'text': lambda self: ''})()
        flow, out, _, tmp = run_fake(multi_flow([put]), app)
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'fail')
        self.assertIn('ended at /notes/1 with 303, expected a redirect to /login', flow['error'])
        self.assertIn('no later text or count check by another actor', flow['warnings'][0])
        self.assertIn('does not prove the write was not applied', flow['step_log'][0]['warning'])
        app.fetch = lambda context, url, **kw: type(
            'R', (), {'url': url, 'status': 303, 'headers': {'location': '/login'}, 'text': lambda self: ''})()
        flow, out, _, tmp = run_fake(multi_flow([put]), app)
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        self.assertEqual(len(flow['warnings']), 1)   # a pass, still flagged: nothing checked the note is unchanged

    def test_a_visible_note_is_not_a_denial(self):
        flow, out, _, tmp = run_fake(self.ISOLATION, self.isolation_app(bob_sees_note=True))
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'fail')
        self.assertIn('Step 3 [bob]: denied: GET /notes/1 answered 200', flow['error'])
        self.assertEqual([e['status'] for e in flow['step_log']][2:4], ['failed', 'not run'])
        names = {Path(p).name for p in flow['artifacts']}
        self.assertTrue({'failure-alice.png', 'failure-bob.png'} <= names)
        self.assertIn('failed', (out / 'report.html').read_text())

    # ---- GET denials check every raw response, and accept a single-page app's API refusal ----

    def denial_flow(self, **denied):
        return multi_flow([{'actor': 'alice', 'action': 'goto', 'path': '/notes/1'},
                           {'actor': 'alice', 'action': 'text', 'selector': '#body', 'value': 'Alice secret'},
                           dict({'actor': 'bob', 'action': 'denied', 'path': '/notes/1', 'absent_text': 'Alice secret'}, **denied)])

    def bob_sees(self, app, page):
        """Bob (context 1) gets page for /notes/1; alice keeps her note."""
        alice = (200, '/notes/1', {'#body': 'Alice secret'})
        app.pages['/notes/1'] = alice
        original = FakePage.goto

        def goto(fake, url):
            mine = fake.context.index == 1 and urlparse(url).path == '/notes/1'
            app.pages['/notes/1'] = page if mine else alice
            hops, xhr = dict(app.hops), dict(app.xhr)
            if not mine:
                app.hops, app.xhr = {}, {}
            try:
                return original(fake, url)
            finally:
                app.pages['/notes/1'], app.hops, app.xhr = alice, hops, xhr
        self.addCleanup(setattr, FakePage, 'goto', original)
        FakePage.goto = goto
        return app

    def run_denial(self, app, **denied):
        flow, out, _, tmp = run_fake(self.denial_flow(**denied), app)
        self.addCleanup(tmp.cleanup)
        events = json.loads((out / 'M001/events.json').read_text())
        return flow, [e for e in events if e['kind'] == 'denial_bodies_checked'], events

    def test_absent_text_in_raw_body_removed_by_script_fails(self):
        sent = '<h1>Not found</h1><div id="note">Alice secret</div><script>document.getElementById("note").remove()</script>'
        app = self.bob_sees(FakeApp(), (404, '/notes/1', {'h1': 'Not found'}, sent))
        flow, checked, _ = self.run_denial(app, status=404)
        self.assertEqual(flow['status'], 'fail')
        self.assertIn("'Alice secret' appears in the page as sent http://127.0.0.1:4319/notes/1", flow['error'])
        self.assertEqual(checked[0]['urls'], [FakeApp.origin + '/notes/1'])

    def test_absent_text_in_redirect_hop_body_fails(self):
        app = FakeApp()
        app.hops['/notes/1'] = [('/notes/1', 302)]
        app.fetch_bodies['/notes/1'] = '<p>Redirecting... Alice secret</p>'   # the 302 still renders the record
        app.fetch_status = 302
        app = self.bob_sees(app, (200, '/login', {'h1': 'Sign in'}))
        flow, checked, _ = self.run_denial(app, redirect_to='/login')
        self.assertEqual(flow['status'], 'fail')
        self.assertIn("appears in the redirect hop http://127.0.0.1:4319/notes/1", flow['error'])
        fetch = app.fetches[0]
        self.assertEqual((fetch[0], fetch[1], fetch[2]['method'], fetch[2]['max_redirects']), (1, FakeApp.origin + '/notes/1', 'GET', 0))
        # The same redirect without the record in its body is a real denial.
        app.fetch_bodies['/notes/1'] = '<p>Redirecting to sign in</p>'
        flow, checked, _ = self.run_denial(app, redirect_to='/login')
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        self.assertEqual(checked[0]['urls'], [FakeApp.origin + '/notes/1', FakeApp.origin + '/login', 'rendered page'])
        self.assertEqual(checked[0]['refetched'], [FakeApp.origin + '/notes/1'])

    def test_absent_text_in_fetched_api_response_fails(self):
        app = FakeApp()
        app.xhr['/notes/1'] = [('/api/notes/1', 200, '{"body": "Alice secret"}', 'application/json'),
                               ('/static/logo.png', 200, 'Alice secret', 'image/png')]   # not text: not read
        app = self.bob_sees(app, (200, '/notes/1', {'h1': 'Not found'}))
        flow, checked, _ = self.run_denial(app, selector='h1', value='Not found')
        self.assertEqual(flow['status'], 'fail')
        self.assertIn("appears in the response fetched by the page http://127.0.0.1:4319/api/notes/1", flow['error'])
        self.assertIn('networkidle', app.waited)

    def test_spa_denial_with_403_api_and_message_passes(self):
        app = FakeApp()
        app.xhr['/notes/1'] = [('/api/notes/1', 403, '{"error": "forbidden"}', 'application/json')]
        app = self.bob_sees(app, (200, '/notes/1', {'h1': 'Not found'}))
        flow, checked, events = self.run_denial(app, selector='h1', value='Not found')
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        self.assertEqual(checked[0]['urls'], [FakeApp.origin + '/notes/1', FakeApp.origin + '/api/notes/1', 'rendered page'])
        marked = [(e['kind'], e.get('expected_by')) for e in events if e['kind'] in ('http', 'console')]
        self.assertEqual(marked, [('http', 'denied step 3'), ('console', 'denied step 3')])
        # A 500 from the API in the same step is not a denial: it still fails the flow.
        app.xhr['/notes/1'].append(('/api/notes/1/comments', 500, '{}', 'application/json'))
        flow, _, events = self.run_denial(app, selector='h1', value='Not found')
        self.assertEqual(flow['status'], 'fail')
        self.assertIn('Browser errors were observed (2 not caused', flow['error'])
        self.assertEqual([e['status'] for e in events if e['kind'] == 'http' and 'expected_by' not in e], [500])

    def test_an_api_response_that_cannot_be_read_leaves_the_denial_not_checked(self):
        app = FakeApp()
        app.xhr['/notes/1'] = [('/api/notes/1', 200, None, 'application/json')]
        app = self.bob_sees(app, (200, '/notes/1', {'h1': 'Not found'}))
        flow, checked, _ = self.run_denial(app, selector='h1', value='Not found')
        self.assertEqual(flow['status'], 'not_checked')
        self.assertIn('could not be read', flow['error'])
        self.assertEqual(checked[0]['unread'], [FakeApp.origin + '/api/notes/1'])

    def test_every_actor_context_blocks_other_origins(self):
        flow, _, browser, tmp = run_fake(multi_flow([{'actor': 'bob', 'action': 'goto', 'path': '/'}, ALICE_TEXT]), FakeApp())
        self.addCleanup(tmp.cleanup)
        # The journey ran both actors' steps (the fake page has no #body, so alice's check fails).
        self.assertEqual((flow['status'], flow['error'][:15]), ('fail', 'Step 2 [alice]:'))
        self.assertEqual(len(browser.contexts), 2)   # one per actor; with none, the loop below checks nothing
        for context in browser.contexts:
            for url, outcome in ((FakeApp.origin + '/x', 'continued'), ('http://evil.test/x', 'aborted'),
                                 ('http://127.0.0.1:43190/x', 'aborted'), (FakeApp.origin + '.evil.test/x', 'aborted')):
                route = FakeRoute(url)
                context.route_handler(route)
                self.assertEqual(route.outcome, outcome, (context.index, url))

    def test_single_actor_flows_keep_their_evidence_names(self):
        flow, out, browser, tmp = run_fake({'id': 'F001', 'title': 't', 'steps': [
            {'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': 'h1', 'value': 'nope'}]}, FakeApp())
        self.addCleanup(tmp.cleanup)
        names = {Path(p).name for p in flow['artifacts']}
        self.assertTrue({'step-1.png', 'failure.png', 'trace.zip', 'random-0.webm'} <= names, names)
        self.assertNotIn('actors', flow)
        self.assertEqual(flow['error'][:7], 'Step 2:')
        self.assertEqual(len(browser.contexts), 1)
        events = json.loads((out / 'F001/events.json').read_text())
        self.assertEqual(events, [])   # a plain journey records none
        self.assertNotIn('[user]', (out / 'report.html').read_text())
        # A journey that does record events: none of them names an actor.
        flow, out, browser, tmp = run_fake({'id': 'F002', 'title': 't', 'steps': [
            {'action': 'fail_request', 'method': 'GET', 'path': '/items/*'}, {'action': 'goto', 'path': '/'}]}, FakeApp())
        self.addCleanup(tmp.cleanup)
        events = json.loads((out / 'F002/events.json').read_text())
        self.assertEqual([e['kind'] for e in events], ['fault'])
        self.assertTrue(all('actor' not in e for e in events))

    def test_clock_steps_use_the_actor_context_clock_and_flag_server_outcomes(self):
        app = FakeApp({'/': (200, '/', {'#session': 'Signed in'}), '/login': (200, '/login', {'h1': 'Sign in'})})
        steps = [{'actor': 'alice', 'action': 'clock_install', 'time': '2026-03-02T09:00:00Z'},
                 {'actor': 'alice', 'action': 'goto', 'path': '/'},
                 {'actor': 'alice', 'action': 'clock_advance', 'by': '16m'},
                 {'actor': 'alice', 'action': 'text', 'selector': '#session', 'value': 'Signed in'},
                 {'actor': 'alice', 'action': 'goto', 'path': '/login'},
                 {'actor': 'alice', 'action': 'text', 'selector': 'h1', 'value': 'Sign in'}]
        flow, out, browser, tmp = run_fake(multi_flow(steps, actors=['alice', 'bob']), app)
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        calls = browser.contexts[0].clock.calls
        self.assertEqual(calls[0][0], 'install')
        self.assertEqual(calls[0][1].isoformat(), '2026-03-02T09:00:00+00:00')
        self.assertEqual(calls[1], ('fast_forward', 16 * 60000))
        self.assertEqual(browser.contexts[1].clock.calls, [])        # bob's clock was never touched
        self.assertEqual([e.get('flag') for e in flow['step_log']], [None, None, None, None, None, 'browser clock only'])
        self.assertEqual(len(flow['warnings']), 1)
        self.assertIn('BROWSER clock only', flow['clock']['note'])
        page = (out / 'report.html').read_text()
        self.assertIn('<strong>browser clock only</strong>', page)
        self.assertIn('server-side session expiry', page)

        declared = multi_flow(steps, actors=['alice'], server_time='seed command set the session start 16 minutes back')
        flow, out, _, tmp = run_fake(declared, app)
        self.addCleanup(tmp.cleanup)
        self.assertNotIn('warnings', flow)
        self.assertIn('seed command set the session start 16 minutes back', (out / 'report.html').read_text())

    def test_a_clock_step_that_cannot_run_fails_as_not_checked(self):
        class NoClockContext(FakeContext):
            def __init__(self, *args):
                super().__init__(*args)
                del self.clock   # as in a Playwright release without the clock API
        browser_cls = FakeBrowser

        class OldBrowser(browser_cls):
            def new_context(self, **options):
                context = NoClockContext(self.app, options, len(self.contexts))
                self.contexts.append(context)
                return context
        app = FakeApp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        report = {'status': 'running', 'mode': 'local', 'flows': []}
        flow = {'id': 'F001', 'title': 't', 'steps': [{'action': 'clock_install'}, {'action': 'goto', 'path': '/'},
                                                       {'action': 'count', 'selector': 'li', 'value': 1}]}
        quick.run_flow(OldBrowser(app), fake_expect, flow, app.origin, Path(tmp.name), report, None)
        result = report['flows'][0]
        # A step that could not run is not a defect the check found.
        self.assertEqual(result['status'], 'not_checked')
        self.assertIn('not checked', result['error'])
        self.assertEqual(result['step_log'][0]['status'], 'not checked')
        self.assertEqual(result['step_log'][1]['status'], 'not run')

    def test_a_journey_whose_setup_crashes_is_never_reported_as_passed(self):
        """sweep N16: the result is listed before the journey is set up; a crash there must not leave it a pass."""
        class BrokenBrowser(FakeBrowser):
            def new_context(self, **options):
                raise RuntimeError('Target page, context or browser has been closed')
        flow = {'id': 'F001', 'title': 't', 'steps': [GOTO, TITLE]}
        for case in ('context', 'folder'):
            with self.subTest(case=case):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    if case == 'context':
                        summary, code, root = run_main_with_fakes(self, [flow], BrokenBrowser)
                    else:      # the journey's evidence folder cannot be made
                        summary, code, root = run_main_with_fakes(self, [flow], pre_existing=['out/F001/x'])
                self.assertEqual(code, 2)
                self.assertEqual(summary['status'], 'error')
                result = summary['flows'][0]
                self.assertEqual(result['status'], 'not_checked')
                self.assertIn('could not be set up, so none of its steps ran', result['error'])
                self.assertEqual([e['status'] for e in result['step_log']], ['not run', 'not run'])
                html = (root / 'out/report.html').read_text()
                self.assertIn('0 passed', html)
                entries = quick.flow_assertions(summary, 'F001')
                self.assertFalse(any(e['passed'] for e in entries))

    def test_a_journey_stopped_by_a_signal_is_not_checked_and_the_run_exits_2(self):
        class Interrupting(FakeBrowser):
            def new_context(self, **options):
                context = super().new_context(**options)
                original = context.new_page

                def new_page():
                    page = original()
                    page.goto = lambda url: (_ for _ in ()).throw(quick.Stopped('SIGTERM'))
                    return page
                context.new_page = new_page
                return context
        flow = {'id': 'F001', 'title': 't', 'steps': [GOTO, TITLE]}
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            summary, code, root = run_main_with_fakes(self, [flow], Interrupting)
        self.assertEqual(code, 2)
        self.assertIn('Clickthrough: stopped by SIGTERM before the run finished', stderr.getvalue())
        self.assertEqual(summary['status'], 'error')
        self.assertIn('stopped by SIGTERM', summary['error'])
        result = summary['flows'][0]
        self.assertEqual(result['status'], 'not_checked')
        self.assertEqual([e['status'] for e in result['step_log']], ['not checked', 'not run'])

    def test_flow_id_data_is_reserved_for_the_app_data_folder(self):
        """sweep N16: the app's CT_DATA_DIR is data/ in the run folder, so a journey with that ID could never run."""
        for fid in ('data', 'Data', 'DATA'):
            with self.subTest(fid=fid), tempfile.TemporaryDirectory() as tmp:
                file = Path(tmp) / 'config.json'
                file.write_text(json.dumps(dict(config_with([GOTO, TITLE]), flows=[{'id': fid, 'title': 't', 'steps': [GOTO, TITLE]}])))
                with self.assertRaises(ValueError) as caught:
                    quick.read_config(file)
                self.assertIn('flow ID "data" is reserved', str(caught.exception))
        for fid in ('data2', 'my-data', 'F001'):
            with tempfile.TemporaryDirectory() as tmp:
                file = Path(tmp) / 'config.json'
                file.write_text(json.dumps(dict(config_with([GOTO, TITLE]), flows=[{'id': fid, 'title': 't', 'steps': [GOTO, TITLE]}])))
                quick.read_config(file)

    def test_not_checked_run_exits_2_and_real_failure_exits_1(self):
        not_checked = {'id': 'F001', 'title': 'no clock', 'steps': [
            {'action': 'clock_install'}, {'action': 'goto', 'path': '/'}, {'action': 'count', 'selector': 'li', 'value': 1}]}
        failing = {'id': 'F002', 'title': 'wrong text', 'steps': [
            {'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': 'h1', 'value': 'nope'}]}
        for flows, status, code in (([not_checked, failing], 'fail', 1), ([not_checked], 'not_checked', 2)):
            with self.subTest(status=status):
                report, returned, _ = run_main_with_fakes(self, flows, NoClockBrowser)
                self.assertEqual(report['status'], status)
                self.assertEqual(returned, code)
                self.assertEqual([f['status'] for f in report['flows']][:1], ['not_checked'])
                with self.assertRaises(ValueError):    # verify still accepts only a pass
                    quick.verify(Path(report['_out']))

    def test_not_checked_after_an_unexpected_browser_error_is_still_a_failure(self):
        app = FakeApp({'/': (500, '/', {'h1': 'Server error'})})
        flow = {'id': 'F001', 'title': 't', 'steps': [{'action': 'goto', 'path': '/'}, {'action': 'denied', 'path': '/x', 'status': 403}]}
        original = FakePage.goto
        self.addCleanup(setattr, FakePage, 'goto', original)
        FakePage.goto = lambda page, url: original(page, url) if urlparse(url).path == '/' else None   # no response
        result, _, _, tmp = run_fake(flow, app)
        self.addCleanup(tmp.cleanup)
        self.assertIn('not checked', result['error'])
        self.assertEqual(result['status'], 'fail')   # the 500 at step 1 is an observed failure

    def test_report_html_says_not_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            flow = {'id': 'F001', 'title': 't', 'status': 'not_checked', 'error': 'Step 1: clock_install: not checked: no clock API',
                    'steps': [], 'step_log': [{'step': 1, 'actor': 'user', 'action': 'clock_install', 'description': 'Install',
                                               'status': 'not checked'}]}
            report = {'status': 'not_checked', 'mode': 'local', 'flows': [flow]}
            report['changes'] = quick.compare(report, {'flows': [{'id': 'F001', 'status': 'pass'}]})
            self.assertEqual(report['changes'][0], {'id': 'F001', 'before': 'pass', 'after': 'not_checked'})
            quick.save_report(Path(tmp), report)
            page = (Path(tmp) / 'report.html').read_text()
            self.assertIn('<h1>Clickthrough · not checked</h1>', page)
            self.assertIn('F001 · t — not checked</h2>', page)
            self.assertIn('Install · not checked', page)
            self.assertNotIn('— fail', page)

    # ---- Configured journeys as flow evidence (CT_ASSERTIONS_FILE under ct.py run) ----

    def test_assertions_file_gets_one_entry_per_assertion_step(self):
        steps = [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': 'h1', 'value': 'Notes'},
                 {'action': 'count', 'selector': 'li', 'value': 2},
                 {'action': 'denied', 'path': '/notes/9', 'status': 404}]
        flow = {'id': 'F001', 'title': 't', 'steps': steps}

        def stub(config, root, out, report):
            report['flows'].append({'id': 'F001', 'title': 't', 'status': 'fail', 'steps': steps,
                                    'error': 'Step 3: expected 2 matching elements, got 3',
                                    'step_log': quick.step_log(flow, 2, 3)})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / 'clickthrough.json').write_text(json.dumps(dict(config_with(steps), flows=[flow])))
            evidence = root / 'attempt'
            evidence.mkdir()
            (evidence / 'output.txt').write_text('Command: ...\n')
            target = evidence / 'assertions.json'
            code = self.run_main(root, stub, ['--flow', 'F001'], {'CT_ASSERTIONS_FILE': str(target), 'CT_EVIDENCE_DIR': str(evidence)})
            self.assertEqual(code, 1)
            entries = json.loads(target.read_text())
        self.assertEqual([e['passed'] for e in entries], [True, False, False])
        self.assertEqual([e['expected'] for e in entries], [quick.describe_step(s) for s in steps[1:]])
        self.assertEqual(entries[0]['observed'], 'done')
        self.assertIn('expected 2 matching elements', entries[1]['observed'])
        self.assertEqual(entries[2]['observed'], 'not run: step 3 failed')
        self.assertIsNone(ct_core.assertion_problem(entries))

    def run_main(self, root, stub, args, env):
        import os
        original, cwd, saved = quick.run_browser, Path.cwd(), dict(os.environ)
        quick.run_browser = stub
        try:
            os.chdir(root)
            os.environ.update(env)
            return quick.main(['check', '--mode', 'local', '--config', str(root / 'clickthrough.json'), *args])
        finally:
            os.chdir(cwd)
            os.environ.clear()
            os.environ.update(saved)
            quick.run_browser = original

    def test_clock_flag_and_warnings_reach_the_assertions(self):
        app = FakeApp({'/': (200, '/', {'#session': 'Signed in'}), '/login': (200, '/login', {'h1': 'Sign in'})})
        steps = [{'actor': 'alice', 'action': 'clock_install', 'time': '2026-03-02T09:00:00Z'},
                 {'actor': 'alice', 'action': 'goto', 'path': '/'},
                 {'actor': 'alice', 'action': 'clock_advance', 'by': '16m'},
                 {'actor': 'alice', 'action': 'text', 'selector': '#session', 'value': 'Signed in'},
                 {'actor': 'alice', 'action': 'goto', 'path': '/login'},
                 {'actor': 'alice', 'action': 'text', 'selector': 'h1', 'value': 'Sign in'}]
        flow, _, _, tmp = run_fake(multi_flow(steps, actors=['alice']), app)
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        faults = quick.Faults()
        faults.declare({'action': 'offline'})
        offline = faults.warnings()
        flow['warnings'] = flow['warnings'] + offline     # an offline window that never saw a request
        entries = quick.flow_assertions({'status': 'pass', 'flows': [flow]}, 'M001')
        self.assertEqual([(e['passed'], e.get('flag')) for e in entries],
                         [(True, None), (True, 'browser clock only'), (False, None)])
        self.assertIn('offline scenario was not exercised', entries[2]['observed'])
        self.assertIsNone(ct_core.assertion_problem(entries))

    def test_assertions_mode_requires_one_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / 'clickthrough.json').write_text(json.dumps(config_with([{'action': 'text', 'selector': 'h1', 'value': 'x'}])))
            target = root / 'assertions.json'
            target.write_text('[]')
            code = self.run_main(root, lambda *a: self.fail('a browser run started'), ['--output', str(root / 'out')],
                                 {'CT_ASSERTIONS_FILE': str(target)})
            self.assertEqual(code, 2)
            self.assertEqual(target.read_text(), '[]')
            self.assertFalse((root / 'out').exists())

    def test_a_journey_for_another_flow_is_refused_under_ct_flow_id(self):
        steps = [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': 'h1', 'value': 'Hi'}]
        flows = [{'id': fid, 'title': 't', 'steps': steps} for fid in ('F001', 'F002')]
        app = FakeApp({'/': (200, '/', {'h1': 'Hi'})})
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp).resolve()
            target = evidence / 'assertions.json'
            target.write_text('[]')
            env = {'CT_ASSERTIONS_FILE': str(target), 'CT_EVIDENCE_DIR': str(evidence), 'CT_FLOW_ID': 'F001'}
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                report, code, _ = run_main_with_fakes(self, flows, app=app, args=['--flow', 'F002'], env=env)
            self.assertEqual(code, 2)
            self.assertIsNone(report)
            self.assertEqual(target.read_text(), '[]')            # nothing written
            self.assertFalse((evidence / 'browser').exists())     # nothing run
            self.assertEqual(app.requests, [])
            self.assertIn('F001', stderr.getvalue())
            self.assertIn('--flow F002', stderr.getvalue())
            # Without the assertions file the mismatch is still refused: the command is running for another flow.
            with contextlib.redirect_stderr(io.StringIO()):
                _, code, root = run_main_with_fakes(self, flows, app=app, args=['--flow', 'F002'], env={'CT_FLOW_ID': 'F001'})
            self.assertEqual(code, 2)
            self.assertFalse((root / 'out').exists())
            # The matching journey runs and is recorded.
            report, code, _ = run_main_with_fakes(self, flows, app=app, args=['--flow', 'F001'], env=env)
            self.assertEqual((code, report['status']), (0, 'pass'))
            self.assertEqual([e['passed'] for e in json.loads(target.read_text())], [True])

    def test_evidence_defaults_under_ct_evidence_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp).resolve()
            (evidence / 'output.txt').write_text('Command: ...\n')
            target = evidence / 'assertions.json'
            earlier = [{'expected': 'an earlier check', 'observed': 'ok', 'passed': True}]
            target.write_text(json.dumps(earlier))
            flows = [{'id': 'F001', 'title': 't', 'steps': [{'action': 'goto', 'path': '/'},
                                                            {'action': 'text', 'selector': 'h1', 'value': 'Hi'}]},
                     {'id': 'F002', 'title': 'other', 'steps': [{'action': 'goto', 'path': '/'},
                                                                 {'action': 'text', 'selector': 'h1', 'value': 'nope'}]}]
            app = FakeApp({'/': (200, '/', {'h1': 'Hi'})})
            env = {'CT_ASSERTIONS_FILE': str(target), 'CT_EVIDENCE_DIR': str(evidence)}
            report, code, _ = run_main_with_fakes(self, flows, app=app, args=['--flow', 'F001'], env=env)
            self.assertEqual(code, 0)
            self.assertEqual(report['status'], 'pass')
            self.assertTrue((evidence / 'browser/F001/trace.zip').is_file())
            self.assertFalse((evidence / 'browser/F002').exists())
            entries = json.loads(target.read_text())
            self.assertEqual(entries[0], earlier[0])
            self.assertEqual([(e['expected'], e['passed']) for e in entries[1:]], [('Confirm h1 displays “Hi”', True)])
            self.assertIsNone(ct_core.assertion_problem(entries))
            target.write_text('{"not": "a list"}')   # an invalid existing file is refused, never overwritten
            (evidence / 'browser').rename(evidence / 'browser-1')
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                _, code, _ = run_main_with_fakes(self, flows, app=app, args=['--flow', 'F001'], env=env)
            self.assertEqual(code, 2)     # could not record: never 0, and not a product failure
            self.assertIn('refusing to overwrite', stderr.getvalue())
            self.assertEqual(target.read_text(), '{"not": "a list"}')

    def test_case_and_check_ids_validated_and_passed_through(self):
        text = {'action': 'text', 'selector': 'h1', 'value': 'Hi', 'case_ids': ['C1'], 'check_ids': ['K-1', 'K-2']}
        denied = {'action': 'denied', 'path': '/n', 'status': 403, 'check_ids': ['K-3']}
        axe = {'action': 'accessibility', 'case_ids': ['C2']}
        read_steps([{'action': 'goto', 'path': '/'}, text, denied, axe])
        for bad, message in (({'action': 'click', 'selector': '#x', 'case_ids': ['C1']}, 'only applies to assertion steps'),
                             (dict(text, case_ids='C1'), 'must be a list'), (dict(text, case_ids=[]), 'must be a list'),
                             (dict(text, check_ids=[1]), 'must be a list'), (dict(denied, check_ids=['']), 'must be a list')):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                read_steps([{'action': 'goto', 'path': '/'}, bad, {'action': 'count', 'selector': 'li', 'value': 1}])
            self.assertIn(message, str(caught.exception))
        steps = [{'action': 'goto', 'path': '/'}, text]
        flow, _, _, tmp = run_fake({'id': 'F001', 'title': 't', 'steps': steps}, FakeApp({'/': (200, '/', {'h1': 'Hi'})}))
        self.addCleanup(tmp.cleanup)
        entries = quick.flow_assertions({'status': 'pass', 'flows': [flow]}, 'F001')
        self.assertEqual([(e['case_ids'], e['check_ids'], e['passed']) for e in entries], [(['C1'], ['K-1', 'K-2'], True)])
        self.assertIsNone(ct_core.assertion_problem(entries))

    def test_failures_outside_assertion_steps_and_errors_still_fail_the_receipt(self):
        steps = [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': 'h1', 'value': 'Hi'}]
        # Every step done, but an unexpected browser error failed the flow.
        flow, _, _, tmp = run_fake({'id': 'F001', 'title': 't', 'steps': steps}, FakeApp({'/': (500, '/', {'h1': 'Hi'})}))
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'fail')
        entries = quick.flow_assertions({'status': 'fail', 'flows': [flow]}, 'F001')
        self.assertEqual([e['passed'] for e in entries], [True, False])
        self.assertIn('Browser errors were observed', entries[1]['observed'])
        # A not-checked step marks itself and the assertions it kept from running.
        original = FakePage.goto
        self.addCleanup(setattr, FakePage, 'goto', original)
        FakePage.goto = lambda page, url: None    # the denied page never answers
        flow, _, _, tmp = run_fake({'id': 'F002', 'title': 't', 'steps': [{'action': 'denied', 'path': '/x', 'status': 403}] + steps[1:]},
                                   FakeApp())
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'not_checked')
        entries = quick.flow_assertions({'status': 'not_checked', 'flows': [flow]}, 'F002')
        self.assertEqual([(e['passed'], e.get('outcome')) for e in entries], [(False, 'not_checked'), (False, 'not_checked')])
        self.assertIn('not checked', entries[0]['observed'])
        self.assertEqual(entries[1]['observed'], 'not run: step 1 not checked')
        # No journey result at all (the app never started).
        entries = quick.flow_assertions({'status': 'error', 'error': 'application health check timed out', 'flows': []}, 'F003')
        self.assertEqual([e['passed'] for e in entries], [False])
        self.assertIn('health check timed out', entries[0]['observed'])

    def test_documented_exit_codes_are_the_real_ones(self):
        """Every row of the exit-code table in docs/quickstart.md is run here, and every case here is in the table."""
        import os
        import sys
        section = (ROOT / 'docs/quickstart.md').read_text().split('### Exit codes')[1].split('\n## ')[0]
        documented = {}
        for line in section.splitlines():
            cells = [c.strip() for c in line.strip().strip('|').split('|')]
            if len(cells) == 3 and cells[2].isdigit():
                documented[(cells[0].strip('`'), cells[1])] = int(cells[2])
        good = {'id': 'F001', 'title': 't', 'steps': [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': 'h1', 'value': 'Hi'}]}
        bad = dict(good, id='F002', steps=[good['steps'][0], {'action': 'text', 'selector': 'h1', 'value': 'nope'}])
        unchecked = dict(good, id='F003', steps=[{'action': 'clock_install'}, *good['steps']])
        app = FakeApp({'/': (200, '/', {'h1': 'Hi'})})

        def fakes(flows, browser=FakeBrowser, **kw):
            with contextlib.redirect_stderr(io.StringIO()):
                return run_main_with_fakes(self, flows, browser, app=app, **kw)[1]

        def cli(*args, files=None):
            """The installed entry point, ct.py, in a fresh project folder. No case here reaches a browser."""
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            for name, text in (files or {}).items():
                (Path(tmp.name) / name).parent.mkdir(parents=True, exist_ok=True)
                (Path(tmp.name) / name).write_text(text)
            env = {k: v for k, v in os.environ.items() if not k.startswith('CT_')}
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/ct.py'), *args], cwd=tmp.name, env=env,
                                    capture_output=True, text=True, timeout=60)
            if result.returncode:
                self.assertIn('Clickthrough:' if 'unrecognized' not in result.stderr else 'usage:', result.stderr)
                self.assertNotIn('Traceback', result.stderr)
            return result.returncode

        def cannot_start():
            def stub(config, root, out, report):
                raise ValueError('application exited before health check; inspect server.log')
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                (root / 'clickthrough.json').write_text(json.dumps(dict(config_with([]), flows=[good])))
                with contextlib.redirect_stdout(io.StringIO()):
                    return self.run_main(root, stub, ['--output', str(root / 'out')], {})

        def stopped():
            def stub(config, root, out, report):
                raise KeyboardInterrupt      # Ctrl-C; SIGTERM and SIGHUP raise the same way
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                (root / 'clickthrough.json').write_text(json.dumps(dict(config_with([]), flows=[good])))
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    return self.run_main(root, stub, ['--output', str(root / 'out')], {})

        def verified(status='pass', summary=True):
            with tempfile.TemporaryDirectory() as tmp:
                out, artifacts = Path(tmp), {}
                for suffix in ('png', 'zip', 'webm', 'json'):
                    (out / f'evidence.{suffix}').write_bytes(b'fixture')
                    artifacts[f'evidence.{suffix}'] = hashlib.sha256(b'fixture').hexdigest()
                if summary:
                    (out / 'summary.json').write_text(json.dumps(
                        {'status': status, 'flows': [{'id': 'F001', 'status': status, 'artifacts': artifacts}]}))
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    return quick.main(['verify', '--output', str(out)])

        valid = json.dumps(dict(config_with([]), flows=[good]))
        cases = {
            ('check', 'every selected journey passed'): lambda: fakes([good]),
            ('check', 'a journey failed'): lambda: fakes([bad, unchecked], NoClockBrowser),
            ('check', 'a step could not run (`not_checked`) and no journey failed'): lambda: fakes([good, unchecked], NoClockBrowser),
            ('check', 'the app or the browser could not be started'): cannot_start,
            ('check', 'no `clickthrough.json`'): lambda: cli('check', '--mode', 'local'),
            ('check', 'invalid `clickthrough.json`'): lambda: max(
                cli('check', '--mode', 'local', files={'clickthrough.json': text}) for text in (
                    json.dumps(dict(json.loads(valid), version=2)), '{not json', json.dumps(dict(json.loads(valid), flows=[1])))),
            ('check', 'unknown `--flow`'): lambda: cli('check', '--mode', 'local', '--flow', 'F999', files={'clickthrough.json': valid}),
            ('check', 'the `--output` folder is not empty'): lambda: cli(
                'check', '--mode', 'local', '--output', 'out', files={'clickthrough.json': valid, 'out/earlier.txt': 'x'}),
            ('check', 'under `ct.py run` without `--flow`, or with another flow\'s ID'): lambda: max(
                fakes([good], env={'CT_ASSERTIONS_FILE': str(Path(tempfile.mkdtemp()) / 'a.json')}),
                fakes([good], args=['--flow', 'F001'], env={'CT_FLOW_ID': 'F002'})),
            ('check', 'unknown option'): lambda: cli('check', '--no-such-option'),
            ('check', 'stopped by Ctrl-C, SIGTERM or SIGHUP before it finished'): stopped,
            ('init', 'the file was created'): lambda: cli('init'),
            ('init', 'the file already exists'): lambda: cli('init', files={'clickthrough.json': valid}),
            ('verify', 'the run passed and every artifact matches its hash'): verified,
            ('verify', 'the run did not pass, or evidence is missing or altered'): lambda: verified('fail'),
            ('verify', 'no `summary.json` in the folder'): lambda: verified(summary=False),
        }
        self.assertEqual(set(documented), set(cases))
        for key, case in cases.items():
            with self.subTest(case=key):
                self.assertEqual(case(), documented[key])
        # Every setup error is 2 on its own, not only the worst of a group.
        for text in (json.dumps(dict(json.loads(valid), version=2)), '{not json', json.dumps(dict(json.loads(valid), flows=[1]))):
            self.assertEqual(cli('check', '--mode', 'local', files={'clickthrough.json': text}), 2, text)
        self.assertEqual(fakes([good], env={'CT_ASSERTIONS_FILE': str(Path(tempfile.mkdtemp()) / 'a.json')}), 2)

    def test_verify_requires_trace_and_video_for_every_actor(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            artifacts = {}
            for name in ('step-1-alice.png', 'trace-alice.zip', 'video-alice.webm', 'events.json', 'trace-bob.zip'):
                (out / name).write_bytes(b'fixture')
                artifacts[name] = hashlib.sha256(b'fixture').hexdigest()
            report = {'status': 'pass', 'flows': [{'id': 'M001', 'status': 'pass', 'actors': ['alice', 'bob'], 'artifacts': artifacts}]}
            (out / 'summary.json').write_text(json.dumps(report))
            with self.assertRaises(ValueError) as caught:
                quick.verify(out)
            self.assertIn('video-bob.webm', str(caught.exception))
            (out / 'video-bob.webm').write_bytes(b'fixture')
            artifacts['video-bob.webm'] = hashlib.sha256(b'fixture').hexdigest()
            (out / 'summary.json').write_text(json.dumps(report))
            quick.verify(out)


GOTO = {'action': 'goto', 'path': '/'}
TITLE = {'action': 'text', 'selector': 'h1', 'value': 'Notes'}


def send_refusal(page, path, status):
    """A request the page sends now (through the context's route, as every request in the browser) and the error
    status the server answers it with."""
    route = FakeRoute(FakeApp.origin + path, 'POST')
    page.context.route_handler(route)
    page.handlers['response'](FakeResponse(route.request.url, status, request=route.request))


class KeyboardAndDuplicateSubmitTests(unittest.TestCase):
    def app(self):
        app = FakeApp({'/': (200, '/', {'h1': 'Notes'})})
        app.tab_order = ['#note', '#save', '#settings']
        return app

    def test_new_steps_validate(self):
        read_steps([GOTO, {'action': 'press', 'key': 'Tab', 'times': 2}, {'action': 'press', 'key': 'Shift+Tab'},
                    {'action': 'focused', 'selector': '#note'}, {'action': 'submit_twice', 'selector': '#save', 'expect_status': 409},
                    {'action': 'count', 'selector': 'li', 'value': 1}])
        read_steps([GOTO, {'action': 'focused', 'selector': '#note'}])     # focused is an outcome assertion
        for bad, message in (
                ({'action': 'press', 'key': 'hello world'}, 'key must be a key name'),
                ({'action': 'press'}, 'key must be a key name'),
                ({'action': 'press', 'key': 'Tab', 'times': 0}, 'times must be an integer from 1 to 50'),
                ({'action': 'press', 'key': 'Tab', 'times': 51}, 'times must be an integer'),
                ({'action': 'press', 'key': 'Tab', 'selector': '#x'}, 'unsupported fields'),
                ({'action': 'focused'}, 'selector must be a nonempty string'),
                ({'action': 'focused', 'selector': '#x', 'value': 'y'}, 'unsupported fields'),
                ({'action': 'submit_twice'}, 'selector must be a nonempty string'),
                ({'action': 'submit_twice', 'selector': '#save', 'expect_status': 200}, 'expect_status must be a 400-599'),
                ({'action': 'submit_twice', 'selector': '#save', 'times': 3}, 'unsupported fields')):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                read_steps([GOTO, bad, TITLE])
            self.assertIn(message, str(caught.exception))

    def test_keyboard_journey_presses_keys_and_checks_focus(self):
        steps = [GOTO, {'action': 'press', 'key': 'Tab', 'times': 2}, {'action': 'focused', 'selector': '#save'},
                 {'action': 'press', 'key': 'Enter'}, TITLE]
        flow, out, browser, tmp = run_fake({'id': 'F001', 'title': 't', 'steps': steps}, self.app())
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        self.assertEqual(browser.contexts[0].page.keys, ['Tab', 'Tab', 'Enter'])
        self.assertEqual(browser.app.clicks, [(0, '#save')])        # operated from the keyboard, no pointer click
        self.assertEqual([e['description'] for e in flow['step_log']][1:4],
                         ['Press Tab 2 times', 'Confirm keyboard focus is on #save', 'Press Enter'])
        events = json.loads((out / 'F001/events.json').read_text())
        self.assertIn({'kind': 'keys', 'step': 2, 'actor': 'user', 'key': 'Tab', 'times': 2}, events)
        self.assertIn('not a keyboard-accessibility audit', flow['notes'][0])
        self.assertIn('not a keyboard-accessibility audit', (out / 'report.html').read_text())
        entries = quick.flow_assertions({'status': 'pass', 'flows': [flow]}, 'F001')
        self.assertEqual([(e['expected'], e['passed']) for e in entries][0], ('Confirm keyboard focus is on #save', True))

    def test_focus_on_the_wrong_control_fails(self):
        steps = [GOTO, {'action': 'press', 'key': 'Tab'}, {'action': 'focused', 'selector': '#save'}]
        flow, _, _, tmp = run_fake({'id': 'F001', 'title': 't', 'steps': steps}, self.app())
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'fail')
        self.assertIn("it is on '#note'", flow['error'])
        self.assertEqual(flow['step_log'][2]['status'], 'failed')

    def submit_flow(self, *later, **fields):
        return {'id': 'F001', 'title': 't', 'steps': [GOTO, {'action': 'submit_twice', 'selector': '#save', **fields}, *later]}

    def test_submit_twice_clicks_twice_and_the_later_check_decides(self):
        app = self.app()
        flow, out, browser, tmp = run_fake(self.submit_flow(TITLE), app)
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        self.assertEqual(app.clicks, [(0, '#save'), (0, '#save')])
        self.assertNotIn('warnings', flow)
        self.assertIn('the later count or text check decides', flow['notes'][0])
        events = json.loads((out / 'F001/events.json').read_text())
        self.assertIn({'kind': 'submit_twice', 'step': 2, 'actor': 'user', 'selector': '#save', 'clicks': 2}, events)
        # The app applied both submits: the later check fails the journey.
        app = self.app()
        app.after_click['#save'] = lambda page: page.dom.update({'h1': 'Notes (2 saved)'})
        flow, _, _, tmp = run_fake(self.submit_flow(TITLE), app)
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'fail')
        self.assertIn("got 'Notes (2 saved)'", flow['error'])

    def test_submit_twice_without_a_later_check_is_warned_about(self):
        flow, _, _, tmp = run_fake(self.submit_flow({'action': 'usable', 'selector': '#save'}), self.app())
        self.addCleanup(tmp.cleanup)
        self.assertIn('no later text or count check', flow['warnings'][0])
        entries = quick.flow_assertions({'status': 'pass', 'flows': [flow]}, 'F001')
        self.assertFalse(entries[-1]['passed'])      # a declared scenario with nothing checking it does not pass

    def test_one_refused_duplicate_is_expected_and_a_second_is_not(self):
        def refuse(count):
            def after(page):
                for _ in range(count):
                    send_refusal(page, '/items', 409)
            return after
        for refusals, status in ((1, 'pass'), (2, 'fail')):
            with self.subTest(refusals=refusals):
                app = self.app()
                app.after_click['#save'] = refuse(refusals)
                flow, out, _, tmp = run_fake(self.submit_flow(TITLE, expect_status=409), app)
                self.addCleanup(tmp.cleanup)
                self.assertEqual(flow['status'], status, flow.get('error'))
                http = [e.get('expected_by') for e in json.loads((out / 'F001/events.json').read_text()) if e['kind'] == 'http']
                self.assertEqual(http, ['submit_twice step 2'] + [None] * (refusals - 1))
        app = self.app()      # without expect_status a refusal is an ordinary error
        app.after_click['#save'] = refuse(1)
        flow, _, _, tmp = run_fake(self.submit_flow(TITLE), app)
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'fail')

    def test_together_expect_status_counts_only_refusals_of_the_released_clicks(self):
        """sweep N14, for together: one refusal of the released clicks is expected; a 409 that a later step's own
        request got is not, even though at most n - 1 = 1 refusal was allowed and none came from the release."""
        steps = [{'actor': 'alice', 'action': 'goto', 'path': '/'}, {'actor': 'bob', 'action': 'goto', 'path': '/'},
                 {'action': 'together', 'expect_status': 409, 'steps': [{'actor': 'alice', 'action': 'click', 'selector': '#save'},
                                                                        {'actor': 'bob', 'action': 'click', 'selector': '#save'}]},
                 {'actor': 'alice', 'action': 'click', 'selector': '#other'},
                 {'actor': 'alice', 'action': 'text', 'selector': 'h1', 'value': 'Notes'}]
        for refused_release, status in ((True, 'pass'), (False, 'fail')):
            with self.subTest(refused_release=refused_release):
                app = self.app()
                if refused_release:
                    app.after_click['#save'] = lambda page: page.actor == 1 and send_refusal(page, '/items', 409)
                else:
                    app.after_click['#other'] = lambda page: send_refusal(page, '/items/other', 409)
                flow, out, _, tmp = run_fake(multi_flow(steps), app)
                self.addCleanup(tmp.cleanup)
                self.assertEqual(flow['status'], status, flow.get('error'))
                http = [e for e in json.loads((out / 'M001/events.json').read_text()) if e['kind'] == 'http']
                self.assertEqual([(e['sent_at_step'], e.get('expected_by')) for e in http],
                                 [(3, 'together step 3')] if refused_release else [(4, None)])

    def test_expect_status_does_not_absorb_an_error_that_a_later_step_got(self):
        """sweep N14: the declared refusal is tied to the duplicate request the step sent. A 409 answering a later
        step's own request is a real error, so the journey fails."""
        later_click = {'action': 'click', 'selector': '#other'}
        app = self.app()
        app.after_click['#other'] = lambda page: send_refusal(page, '/items/other', 409)
        flow, out, _, tmp = run_fake(self.submit_flow(later_click, TITLE, expect_status=409), app)
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'fail', flow.get('error'))
        self.assertIn('Browser errors were observed (1 not caused by an injected fault)', flow['error'])
        http = [e for e in json.loads((out / 'F001/events.json').read_text()) if e['kind'] == 'http']
        self.assertEqual([(e['sent_at_step'], e.get('expected_by')) for e in http], [(3, None)])

    def test_the_refusal_of_the_duplicate_still_counts_when_its_answer_arrives_during_the_next_step(self):
        sent = []

        def send(page):     # the duplicate request leaves during step 2
            route = FakeRoute(FakeApp.origin + '/items', 'POST')
            page.context.route_handler(route)
            sent.append(route.request)

        def answer(page):   # and its refusal arrives while step 3 runs
            page.handlers['response'](FakeResponse(sent[0].url, 409, request=sent[0]))
        app = self.app()
        app.after_click.update({'#save': send, '#other': answer})
        flow, out, _, tmp = run_fake(self.submit_flow({'action': 'click', 'selector': '#other'}, TITLE, expect_status=409), app)
        self.addCleanup(tmp.cleanup)
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        http = [e for e in json.loads((out / 'F001/events.json').read_text()) if e['kind'] == 'http']
        self.assertEqual([(e['step'], e['sent_at_step'], e['expected_by']) for e in http], [(3, 2, 'submit_twice step 2')])


class HistoryAndCookieTests(unittest.TestCase):
    def test_back_forward_and_cookie_steps_validate(self):
        read_steps([GOTO, {'action': 'back'}, {'action': 'forward'}, {'action': 'clear_cookies'},
                    {'action': 'clear_cookies', 'name': 'sid'}, {'action': 'save_cookies'}, {'action': 'restore_cookies'},
                    {'action': 'save_cookies', 'label': 'signed-in'}, {'action': 'restore_cookies', 'label': 'signed-in'}, TITLE])
        read_flow(multi_flow([{'actor': 'bob', 'action': 'save_cookies'}, {'actor': 'bob', 'action': 'back'},
                              {'actor': 'bob', 'action': 'restore_cookies'}, ALICE_TEXT]))
        for bad, message in (
                ([{'action': 'back', 'times': 2}], 'unsupported fields'),
                ([{'action': 'forward', 'selector': '#x'}], 'unsupported fields'),
                ([{'action': 'clear_cookies', 'name': 'a b;c'}], 'name must be one cookie name'),
                ([{'action': 'clear_cookies', 'label': 'x'}], 'unsupported fields'),
                ([{'action': 'save_cookies', 'label': 'Not OK'}], 'label must be lowercase'),
                ([{'action': 'save_cookies', 'value': 'sid=1'}], 'unsupported fields'),
                ([{'action': 'restore_cookies'}], 'needs an earlier save_cookies'),
                ([{'action': 'save_cookies', 'label': 'a'}, {'action': 'restore_cookies', 'label': 'b'}], 'needs an earlier save_cookies'),
                ([{'action': 'restore_cookies'}, {'action': 'save_cookies'}], 'needs an earlier save_cookies')):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                read_steps([GOTO, *bad, TITLE])
            self.assertIn(message, str(caught.exception))
        with self.assertRaises(ValueError) as caught:      # a snapshot belongs to the actor that saved it
            read_flow(multi_flow([{'actor': 'alice', 'action': 'save_cookies'}, {'actor': 'bob', 'action': 'restore_cookies'}, ALICE_TEXT]))
        self.assertIn('needs an earlier save_cookies by bob', str(caught.exception))

    def run_steps(self, steps, app=None):
        flow, out, browser, tmp = run_fake({'id': 'F001', 'title': 't', 'steps': steps},
                                           app or FakeApp({'/': (200, '/', {'h1': 'Notes'}), '/a': (200, '/a', {'h1': 'A'})}))
        self.addCleanup(tmp.cleanup)
        return flow, out, browser

    def test_restore_cookies_replays_the_snapshot_into_the_same_actor_context(self):
        flow, out, browser = self.run_steps([GOTO, {'action': 'save_cookies'}, {'action': 'clear_cookies'},
                                             {'action': 'restore_cookies'}, TITLE])
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        context = browser.contexts[0]
        saved = [{'name': 'sid', 'value': 'secret-cookie-0', 'domain': '127.0.0.1', 'path': '/'},
                 {'name': 'theme', 'value': 'dark', 'domain': '127.0.0.1', 'path': '/'}]
        self.assertEqual(context.calls, [('clear_cookies', None), ('clear_cookies', None), ('add_cookies', saved)])
        self.assertEqual(context.cookies(), saved)
        # One named cookie can be removed, leaving the rest.
        flow, out, browser = self.run_steps([GOTO, {'action': 'clear_cookies', 'name': 'sid'}, TITLE])
        self.assertEqual([c['name'] for c in browser.contexts[0].cookies()], ['theme'])
        self.assertEqual(flow['step_log'][1]['description'], 'Remove the browser cookie sid (the server-side session is unchanged)')
        self.assertIn('the server-side session is unchanged', flow['notes'][0])
        self.assertIn('simulates the browser losing its session', (out / 'report.html').read_text())

    def test_cookie_values_are_not_written_to_events_or_summary(self):
        flow, out, _ = self.run_steps([GOTO, {'action': 'save_cookies', 'label': 'signed-in'}, {'action': 'clear_cookies'},
                                       {'action': 'restore_cookies', 'label': 'signed-in'}, TITLE])
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        for file in out.rglob('*'):
            if file.is_file():
                self.assertNotIn(b'secret-cookie', file.read_bytes(), file)
        events = [e for e in json.loads((out / 'F001/events.json').read_text()) if e['kind'] == 'cookies']
        self.assertEqual(events, [
            {'kind': 'cookies', 'step': 2, 'actor': 'user', 'action': 'save_cookies', 'label': 'signed-in', 'count': 2},
            {'kind': 'cookies', 'step': 3, 'actor': 'user', 'action': 'clear_cookies', 'removed': 'all'},
            {'kind': 'cookies', 'step': 4, 'actor': 'user', 'action': 'restore_cookies', 'label': 'signed-in', 'count': 2}])

    def test_back_and_forward_move_through_the_actor_history(self):
        flow, _, browser = self.run_steps([GOTO, {'action': 'goto', 'path': '/a'}, {'action': 'back'},
                                           {'action': 'forward'}, {'action': 'text', 'selector': 'h1', 'value': 'A'}])
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        self.assertEqual(browser.contexts[0].page.url, FakeApp.origin + '/a')

    def test_back_without_history_is_not_checked(self):
        for action in ('back', 'forward'):
            with self.subTest(action=action):
                flow, _, _ = self.run_steps([GOTO, {'action': action}, TITLE])
                self.assertEqual(flow['status'], 'not_checked')
                self.assertIn(f'{action}: not checked: there is no page of the app to go {action} to', flow['error'])
                self.assertEqual([e['status'] for e in flow['step_log']], ['done', 'not checked', 'not run'])

    def test_a_journey_stopped_on_a_step_that_is_not_an_assertion_reads_as_not_checked_at_the_gate(self):
        # `back` is not an assertion step, so the journey-level entry is the one that carries the stop.
        for steps in ([GOTO, {'action': 'back'}, TITLE], [GOTO, {'action': 'back'}]):
            with self.subTest(steps=len(steps)):
                flow, _, _ = self.run_steps(steps)
                self.assertEqual(flow['status'], 'not_checked')
                entries = quick.flow_assertions({'status': 'not_checked', 'flows': [flow]}, 'F001')
                failed = [e for e in entries if not e['passed']]
                self.assertTrue(any(e['expected'].startswith('journey F001 runs to the end') for e in failed))
                self.assertEqual([e.get('outcome') for e in failed], ['not_checked'] * len(failed))
                receipt = {'evidence_source': 'executed', 'status': 'fail', 'assertions': entries}
                self.assertIsNotNone(ct_core.not_checked_reasons(receipt))   # the gate: not checked, not failed
        # A journey that failed outside an assertion step stays an observed failure.
        flow, _, _ = self.run_steps([GOTO, TITLE], FakeApp({'/': (500, '/', {'h1': 'Notes'})}))
        entries = quick.flow_assertions({'status': 'fail', 'flows': [flow]}, 'F001')
        self.assertNotIn('outcome', entries[-1])
        self.assertIsNone(ct_core.not_checked_reasons({'evidence_source': 'executed', 'status': 'fail', 'assertions': entries}))


class SelectAndUploadTests(unittest.TestCase):
    GENERATED = {'name': 'résumé 文書.pdf', 'mime': 'application/pdf', 'bytes': 1000}

    def read(self, step, sandbox_files=('fixtures/photo.png',)):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'config.json'
            file.write_text(json.dumps(dict(config_with([GOTO, step, TITLE]), sandbox_files=list(sandbox_files))))
            return quick.read_config(file)

    def test_select_and_upload_validate(self):
        upload = lambda *files: {'action': 'upload', 'selector': '#file', 'files': list(files)}
        self.read({'action': 'select', 'selector': '#country', 'value': 'de'})
        self.read({'action': 'select', 'selector': '#tags', 'value': ['a', 'b']})
        self.read(upload({'path': 'fixtures/photo.png'}, self.GENERATED))
        self.read(upload(dict(self.GENERATED, bytes=0)))
        self.read(upload(dict(self.GENERATED, bytes=50_000_000)))
        for bad, message in (
                ({'action': 'select', 'selector': '#c'}, 'value must be an option value or label'),
                ({'action': 'select', 'selector': '#c', 'value': 3}, 'value must be an option value or label'),
                ({'action': 'select', 'selector': '#c', 'value': []}, 'value must be an option value or label'),
                ({'action': 'select', 'value': 'de'}, 'selector must be a nonempty string'),
                (upload(), 'files must be a list of 1 to 5'),
                (upload(*[self.GENERATED] * 6), 'files must be a list of 1 to 5'),
                (upload({'path': '../outside.png'}), 'path must be a project-relative file inside the project'),
                (upload({'path': '/etc/passwd'}), 'path must be a project-relative file inside the project'),
                (upload({'path': 'fixtures/other.png'}), 'must be listed in sandbox_files'),
                (upload(dict(self.GENERATED, name='a/b.pdf')), 'name must be a file name'),
                (upload(dict(self.GENERATED, name='a\\b.pdf')), 'name must be a file name'),
                (upload(dict(self.GENERATED, name='x' * 201)), 'name must be a file name'),
                (upload(dict(self.GENERATED, name='..')), 'name must be a file name'),
                (upload(dict(self.GENERATED, bytes=50_000_001)), 'bytes must be an integer from 0 to 50000000'),
                (upload(dict(self.GENERATED, bytes=-1)), 'bytes must be an integer'),
                (upload(dict(self.GENERATED, bytes=30_000_000), dict(self.GENERATED, bytes=30_000_000)), 'may total at most'),
                (upload(dict(self.GENERATED, mime='pdf')), 'mime must be a media type'),
                (upload({'name': 'a.pdf'}), 'each file is either'),
                (upload({'path': 'fixtures/photo.png', 'name': 'a.pdf'}), 'each file is either'),
                (dict(upload(self.GENERATED), value='x'), 'unsupported fields')):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                self.read(bad)
            self.assertIn(message, str(caught.exception))

    def run_step(self, step, root):
        app = FakeApp({'/': (200, '/', {'h1': 'Notes'})})
        browser = FakeBrowser(app)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        report = {'status': 'running', 'mode': 'local', 'flows': []}
        flow = {'id': 'F001', 'title': 't', 'steps': [GOTO, step, TITLE]}
        quick.run_flow(browser, fake_expect, flow, app.origin, Path(tmp.name), report, None, root=root)
        return report['flows'][0], app

    def test_select_chooses_the_declared_options(self):
        flow, app = self.run_step({'action': 'select', 'selector': '#country', 'value': 'Germany'}, Path.cwd())
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        self.assertEqual(app.selected, [('#country', 'Germany')])
        self.assertEqual(flow['step_log'][1]['description'], 'Choose “Germany” in #country')

    def test_synthetic_upload_passes_a_buffer_of_the_declared_size(self):
        files = [self.GENERATED, {'name': 'empty.txt', 'mime': 'text/plain', 'bytes': 0},
                 {'name': 'big.bin', 'mime': 'application/octet-stream', 'bytes': 2_000_001}]
        flow, app = self.run_step({'action': 'upload', 'selector': '#file', 'files': files}, Path.cwd())
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        (selector, sent), = app.uploads
        self.assertEqual(selector, '#file')
        self.assertEqual([(f['name'], f['mimeType'], len(f['buffer'])) for f in sent],
                         [(self.GENERATED['name'], 'application/pdf', 1000), ('empty.txt', 'text/plain', 0),
                          ('big.bin', 'application/octet-stream', 2_000_001)])
        self.assertTrue(all(isinstance(f['buffer'], bytes) for f in sent))
        self.assertIn('(1000 bytes, application/pdf, generated)', flow['step_log'][1]['description'])

    def test_fixture_upload_resolves_inside_the_project(self):
        with tempfile.TemporaryDirectory() as project, tempfile.TemporaryDirectory() as elsewhere:
            root = Path(project).resolve()
            (root / 'fixtures').mkdir()
            (root / 'fixtures/photo.png').write_bytes(b'png-bytes')
            step = {'action': 'upload', 'selector': '#file', 'files': [{'path': 'fixtures/photo.png'}]}
            flow, app = self.run_step(step, root)
            self.assertEqual(flow['status'], 'pass', flow.get('error'))
            self.assertEqual(app.uploads, [('#file', [str(root / 'fixtures/photo.png')])])
            # A fixture and a generated file in one step are both sent as buffers.
            flow, app = self.run_step(dict(step, files=[{'path': 'fixtures/photo.png'}, self.GENERATED]), root)
            self.assertEqual([(f['name'], len(f['buffer'])) for f in app.uploads[0][1]],
                             [('photo.png', 9), (self.GENERATED['name'], 1000)])
            # A link that leaves the project, and a missing file, are not uploaded.
            (Path(elsewhere) / 'secret.txt').write_text('outside')
            (root / 'fixtures/link.txt').symlink_to(Path(elsewhere) / 'secret.txt')
            for name in ('fixtures/link.txt', 'fixtures/missing.png'):
                flow, app = self.run_step(dict(step, files=[{'path': name}]), root)
                self.assertEqual(flow['status'], 'not_checked')
                self.assertIn('is not a file inside the project', flow['error'])
                self.assertEqual(app.uploads, [])


class IsolationTests(unittest.TestCase):
    """run_browser itself, with the app process, the health check and Playwright replaced."""
    BASE = 'http://127.0.0.1:1'     # nothing listens here, so the port-in-use probe passes

    def run_browser(self, isolation=None, sessions=None, signed_in=None):
        import sys
        import types
        app = FakeApp({'/': (200, '/', {'h1': 'Notes'}), '/login': (200, '/login', {'h1': 'Sign in'})})
        app.origin = self.BASE
        started, stopped = [], []

        class Process:
            def __init__(self, command, **kw):
                self.env, self.number = kw['env'], len(started)
                started.append(self)

            def poll(self):
                return None

        class Health:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class Playwright:
            chromium = type('Chromium', (), {'launch': lambda _: browser})()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        browser = FakeBrowser(app)
        browser.close = lambda: None
        module = types.ModuleType('playwright.sync_api')
        module.sync_playwright, module.expect = Playwright, fake_expect
        saved = {k: sys.modules.get(k) for k in ('playwright', 'playwright.sync_api')}
        originals = (quick.subprocess.Popen, quick.urllib.request.urlopen, quick.stop)
        sys.modules.update({'playwright': types.ModuleType('playwright'), 'playwright.sync_api': module})
        quick.subprocess.Popen, quick.urllib.request.urlopen = Process, lambda *a, **k: Health()
        quick.stop = lambda process: stopped.append(process) if process is not None else None

        def restore():
            quick.subprocess.Popen, quick.urllib.request.urlopen, quick.stop = originals
            for key, value in saved.items():
                sys.modules.pop(key, None) if value is None else sys.modules.__setitem__(key, value)
        self.addCleanup(restore)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name)
        flows = [{'id': fid, 'title': 't', 'steps': [GOTO, TITLE], **({'signed_in': signed_in} if signed_in else {})}
                 for fid in ('F001', 'F002')]
        config = {'version': 1, 'base_url': self.BASE, 'start': ['python3', 'app.py'], 'flows': flows}
        if isolation:
            config['isolation'] = isolation
        if sessions:
            config['sessions'] = sessions
        report = {'status': 'running', 'mode': 'local', 'flows': []}
        quick.run_browser(config, out, out, report)
        quick.save_report(out, report)
        return report, out, started, stopped, app

    def test_per_flow_isolation_starts_one_process_per_flow_with_its_own_data_dir(self):
        report, out, started, stopped, _ = self.run_browser('per_flow')
        self.assertEqual([f['status'] for f in report['flows']], ['pass', 'pass'])
        self.assertEqual(len(started), 2)
        self.assertEqual([p.env['CT_DATA_DIR'] for p in started], [str(out / 'data/F001'), str(out / 'data/F002')])
        self.assertEqual([p.number for p in stopped if p is not None][:2], [0, 1])       # each one stopped, in order
        self.assertEqual({p.number for p in stopped}, {0, 1})
        self.assertTrue((out / 'server-F001.log').is_file() and (out / 'server-F002.log').is_file())
        self.assertFalse((out / 'server.log').exists())
        self.assertEqual(json.loads((out / 'summary.json').read_text())['isolation'], 'per_flow')
        self.assertIn('App isolation: per_flow. A fresh app process and an empty data folder for each journey',
                      (out / 'report.html').read_text())

    def test_default_isolation_is_unchanged(self):
        for isolation in (None, 'run'):
            with self.subTest(isolation=isolation):
                report, out, started, stopped, _ = self.run_browser(isolation)
                self.assertEqual([f['status'] for f in report['flows']], ['pass', 'pass'])
                self.assertEqual(len(started), 1)
                self.assertEqual(started[0].env['CT_DATA_DIR'], str(out / 'data'))
                self.assertEqual({p.number for p in stopped}, {0})
                self.assertTrue((out / 'server.log').is_file())
                self.assertEqual(report['isolation'], 'run')

    def test_invalid_isolation_value_rejected(self):
        for value in ('per-flow', 'flow', True, ''):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                file = Path(tmp) / 'config.json'
                file.write_text(json.dumps(dict(config_with([GOTO, TITLE]), isolation=value)))
                with self.assertRaises(ValueError) as caught:
                    quick.read_config(file)
                self.assertIn('isolation must be "run"', str(caught.exception))

    def config(self):
        return {'version': 1, 'base_url': self.BASE, 'start': ['python3', 'app.py'],
                'flows': [{'id': 'F001', 'title': 't', 'steps': [GOTO, TITLE]}]}

    def test_playwright_not_installed_says_what_to_install(self):
        import sys
        saved = {k: sys.modules.get(k) for k in ('playwright', 'playwright.sync_api')}
        sys.modules.update({'playwright': None, 'playwright.sync_api': None})      # importing it now fails
        self.addCleanup(lambda: [sys.modules.pop(k, None) if v is None else sys.modules.__setitem__(k, v)
                                 for k, v in saved.items()])
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError) as caught:
            quick.run_browser(self.config(), Path(tmp), Path(tmp), {'flows': []})
        message = str(caught.exception)
        self.assertIn('.clickthrough/browser-requirements.txt', message)
        self.assertIn('playwright install chromium', message)
        self.assertIn('--mode docker', message)
        self.assertNotIn('No module named', message)

    def test_chromium_not_installed_says_what_to_install(self):
        class Chromium:
            def launch(self):
                raise RuntimeError("BrowserType.launch: Executable doesn't exist at /cache/chromium-1208/chrome\n"
                                   'Looks like Playwright was just installed or updated.')
        with self.assertRaises(ValueError) as caught:
            quick.launch(type('Playwright', (), {'chromium': Chromium()})())
        self.assertIn('python3 -m playwright install chromium', str(caught.exception))

        class Crashing:
            def launch(self):
                raise RuntimeError('Target page, context or browser has been closed')
        with self.assertRaises(RuntimeError):       # any other launch failure is reported as it is
            quick.launch(type('Playwright', (), {'chromium': Crashing()})())

    def test_health_timeout_names_the_url_the_limit_and_the_log(self):
        class Process:
            pid = returncode = None

            def __init__(self, command, **kw):
                pass

            def poll(self):
                return self.returncode

        def refused(*a, **k):
            raise ConnectionRefusedError(61, 'Connection refused')
        clock = iter(range(0, 10_000, 7))
        originals = (quick.subprocess.Popen, quick.urllib.request.urlopen, quick.stop, quick.time.monotonic, quick.time.sleep)
        quick.subprocess.Popen, quick.urllib.request.urlopen, quick.stop = Process, refused, lambda process: None
        quick.time.monotonic, quick.time.sleep = lambda: next(clock), lambda seconds: None

        def restore():
            (quick.subprocess.Popen, quick.urllib.request.urlopen, quick.stop, quick.time.monotonic, quick.time.sleep) = originals
        self.addCleanup(restore)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as caught:
                quick.start_app(self.config(), Path(tmp), Path(tmp))
            message = str(caught.exception)
            self.assertIn(self.BASE + '/health did not answer 200 within 20 seconds', message)
            self.assertIn(str(Path(tmp) / 'server.log'), message)
            # An app that exits at once points at the same log.
            Process.returncode = 3
            with self.assertRaises(ValueError) as caught:
                quick.start_app(self.config(), Path(tmp), Path(tmp))
            self.assertIn('exited with status 3', str(caught.exception))
            self.assertIn(str(Path(tmp) / 'server.log'), str(caught.exception))

    def test_a_session_is_signed_in_again_on_each_fresh_app(self):
        """A fresh app has forgotten the earlier sign-in, so the saved state of another process is not reused."""
        session = {'steps': [{'action': 'goto', 'path': '/login'}, {'action': 'text', 'selector': 'h1', 'value': 'Sign in'}]}
        report, out, started, _, app = self.run_browser('per_flow', {'admin': session}, 'admin')
        self.assertEqual(len([r for r in app.requests if r[1].endswith('/login')]), 2)
        self.assertEqual([(x['id'], x['used_by'], x['status']) for x in report['sessions']],
                         [('session.admin.F001', ['F001'], 'pass'), ('session.admin.F002', ['F002'], 'pass')])
        self.assertTrue((out / 'session.admin.F002/trace.zip').is_file())
        report['status'] = quick.run_status(report['flows'] + report['sessions'])
        quick.save_report(out, report)
        quick.verify(out)
        # With one app process for the run it is signed in once.
        report, _, _, _, app = self.run_browser('run', {'admin': session}, 'admin')
        self.assertEqual(len([r for r in app.requests if r[1].endswith('/login')]), 1)
        self.assertEqual([x['id'] for x in report['sessions']], ['session.admin'])


class ViewportTests(unittest.TestCase):
    PHONE = {'name': 'phone', 'width': 390, 'height': 844, 'mobile': True}
    DESKTOP = {'name': 'desktop', 'width': 1280, 'height': 800}
    STEPS = [GOTO, TITLE, {'action': 'fits'}]

    def flow(self, fid='F001', **extra):
        return {'id': fid, 'title': 't', 'steps': self.STEPS, **extra}

    def app(self, min_width=0):
        app = FakeApp({'/': (200, '/', {'h1': 'Notes'})})
        app.content_width = lambda viewport: max(viewport, min_width)    # a fixed-width element of min_width px
        return app

    def test_viewports_expand_into_variant_results_with_their_own_evidence(self):
        flows = [self.flow(viewports=[self.PHONE, self.DESKTOP]), self.flow('F002')]
        report, code, _ = run_main_with_fakes(self, flows, app=self.app())
        self.assertEqual((code, report['status']), (0, 'pass'))
        self.assertEqual([f['id'] for f in report['flows']], ['F001@phone', 'F001@desktop', 'F002'])
        self.assertEqual((report['configured_flows'], report['selected_flows']), (3, 3))
        phone, desktop, plain = report['flows']
        self.assertEqual(phone['viewport'], {'name': 'phone', 'width': 390, 'height': 844, 'mobile': True})
        self.assertEqual((phone['journey'], phone['journey_viewports']), ('F001', ['phone', 'desktop']))
        self.assertNotIn('viewport', plain)
        out = Path(report['_out'])
        for variant in ('F001@phone', 'F001@desktop'):
            for name in ('trace.zip', 'steps.json', 'events.json', 'step-3.png'):
                self.assertTrue((out / variant / name).is_file(), (variant, name))
        self.assertTrue(all(p.startswith('F001@phone/') for p in phone['artifacts']))
        self.assertEqual(len(phone['step_log']), 3)
        self.assertIn('Viewport phone: 390×844, mobile emulation', (out / 'report.html').read_text())
        quick.verify(out)
        # A missing variant result is not a verified run.
        summary = json.loads((out / 'summary.json').read_text())
        summary['flows'] = [f for f in summary['flows'] if f['id'] != 'F001@desktop']
        summary['selected_flows'] = 2
        (out / 'summary.json').write_text(json.dumps(summary))
        with self.assertRaises(ValueError) as caught:
            quick.verify(out)
        self.assertIn('F001 at viewport desktop', str(caught.exception))
        # compare treats variants as separate IDs.
        changes = quick.compare(report, {'flows': [{'id': 'F001', 'status': 'pass'}, {'id': 'F002', 'status': 'fail'}]})
        self.assertIn({'id': 'F001@phone', 'before': 'not_run', 'after': 'pass'}, changes)
        self.assertIn({'id': 'F001', 'before': 'pass', 'after': 'removed'}, changes)

    def test_each_variant_context_gets_its_size_and_mobile_emulation(self):
        flow = self.flow(viewports=[self.PHONE, self.DESKTOP])
        options = []
        for variant in quick.expand_viewports([flow]):
            result, _, browser, tmp = run_fake(variant, self.app())
            self.addCleanup(tmp.cleanup)
            self.assertEqual(result['status'], 'pass', result.get('error'))
            options.append(browser.contexts[0].options)
        self.assertEqual(options[0]['viewport'], {'width': 390, 'height': 844})
        self.assertEqual((options[0].get('is_mobile'), options[0].get('has_touch')), (True, True))
        self.assertEqual(options[1]['viewport'], {'width': 1280, 'height': 800})
        self.assertNotIn('is_mobile', options[1])
        self.assertNotIn('has_touch', options[1])

    def test_viewport_and_viewports_together_rejected(self):
        ok = dict(config_with([]), flows=[self.flow(viewports=[self.PHONE])])
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'config.json'
            file.write_text(json.dumps(ok))
            quick.read_config(file)
            for extra, message in (
                    ({'viewport': {'width': 390, 'height': 844}, 'viewports': [self.PHONE]}, 'not both'),
                    ({'viewports': []}, 'viewports must be a list of 1 to 4'),
                    ({'viewports': [self.PHONE] * 5}, 'viewports must be a list of 1 to 4'),
                    ({'viewports': [self.PHONE, dict(self.DESKTOP, name='phone')]}, 'names must be unique'),
                    ({'viewports': [dict(self.PHONE, name='Phone@1')]}, 'each viewport is'),
                    ({'viewports': [dict(self.PHONE, width=50)]}, 'each viewport is'),
                    ({'viewports': [dict(self.PHONE, mobile='yes')]}, 'each viewport is'),
                    ({'viewports': [dict(self.PHONE, device='iPhone')]}, 'each viewport is'),
                    ({'viewports': [{'name': 'phone', 'width': 390}]}, 'each viewport is')):
                with self.subTest(extra=extra), self.assertRaises(ValueError) as caught:
                    file.write_text(json.dumps(dict(ok, flows=[self.flow(**extra)])))
                    quick.read_config(file)
                self.assertIn(message, str(caught.exception))
            for bad in ({'action': 'fits', 'selector': 'body'}, {'action': 'fits', 'value': 1}):
                with self.assertRaises(ValueError):
                    read_steps([GOTO, bad])
        read_steps([GOTO, {'action': 'fits'}])      # fits is an outcome assertion

    def test_fits_fails_on_horizontal_overflow(self):
        # A 600px element: fits a desktop viewport, overflows the phone.
        flows = [self.flow(viewports=[self.PHONE, self.DESKTOP])]
        report, code, _ = run_main_with_fakes(self, flows, app=self.app(min_width=600))
        self.assertEqual((code, report['status']), (1, 'fail'))
        phone, desktop = report['flows']
        self.assertEqual((phone['status'], desktop['status']), ('fail', 'pass'))
        self.assertIn('fits: the page is 600px wide but the viewport is 390px wide, so it scrolls sideways', phone['error'])
        self.assertEqual(phone['step_log'][2]['status'], 'failed')
        events = json.loads((Path(report['_out']) / 'F001@phone/events.json').read_text())
        self.assertIn({'kind': 'fits', 'step': 3, 'actor': 'user', 'content_width': 600, 'viewport_width': 390}, events)
        # A width that cannot be read is not a pass.
        app = self.app()
        app.content_width = None
        result, _, _, tmp = run_fake(self.flow(), app)
        self.addCleanup(tmp.cleanup)
        self.assertEqual(result['status'], 'not_checked')
        self.assertIn('fits: not checked: the page width could not be read', result['error'])

    def test_flow_option_runs_every_variant(self):
        flows = [self.flow(viewports=[self.PHONE, self.DESKTOP]), self.flow('F002')]
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp).resolve() / 'assertions.json'
            env = {'CT_ASSERTIONS_FILE': str(target), 'CT_FLOW_ID': 'F001'}
            report, code, _ = run_main_with_fakes(self, flows, app=self.app(min_width=600), args=['--flow', 'F001'], env=env)
            self.assertEqual(code, 1)
            self.assertEqual([f['id'] for f in report['flows']], ['F001@phone', 'F001@desktop'])
            self.assertEqual((report['configured_flows'], report['selected_flows']), (3, 2))
            entries = json.loads(target.read_text())
        # One receipt for the journey carries both viewports; the phone overflow fails it.
        self.assertEqual([(e['expected'], e['passed']) for e in entries], [
            ('[phone] Confirm h1 displays “Notes”', True),
            ('[phone] Confirm the page is no wider than the viewport (no sideways scrolling)', False),
            ('[desktop] Confirm h1 displays “Notes”', True),
            ('[desktop] Confirm the page is no wider than the viewport (no sideways scrolling)', True)])
        self.assertIsNone(ct_core.assertion_problem(entries))
        with contextlib.redirect_stderr(io.StringIO()):       # a variant is not selectable by itself
            _, code, _ = run_main_with_fakes(self, flows, app=self.app(), args=['--flow', 'F001@phone'])
        self.assertEqual(code, 2)
        # A variant with no result is reported on the receipt as not run.
        entries = quick.flow_assertions({'status': 'fail', 'flows': report['flows'][:1]}, 'F001')
        self.assertEqual((entries[-1]['expected'], entries[-1]['passed']), ('configured journey F001 runs at viewport desktop', False))


class CredentialTests(unittest.TestCase):
    SECRET = 'correct-horse-battery'
    STEPS = [{'action': 'goto', 'path': '/login'}, {'action': 'fill', 'selector': '#email', 'value': 'admin@example.test'},
             {'action': 'fill', 'selector': '#password', 'value_env': 'CT_TEST_PASSWORD'},
             {'action': 'click', 'selector': '#go'}, {'action': 'text', 'selector': 'h1', 'value': 'Sign in'}]

    def app(self):
        return FakeApp({'/login': (200, '/login', {'h1': 'Sign in'}), '/': (200, '/', {'h1': 'Notes'})})

    def test_fill_needs_exactly_one_of_value_and_value_env(self):
        read_steps(self.STEPS)
        fill = {'action': 'fill', 'selector': '#password'}
        for bad, message in ((dict(fill, value='x', value_env='CT_TEST_PASSWORD'), 'exactly one of value'),
                             (fill, 'exactly one of value'),
                             (dict(fill, value_env='not a name'), 'value_env must be the name of an environment variable'),
                             (dict(fill, value_env=''), 'value_env must be the name'),
                             (dict(fill, value=5), 'value must be a string')):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                read_steps([GOTO, bad, TITLE])
            self.assertIn(message, str(caught.exception))

    def test_a_missing_variable_is_a_configuration_error_before_the_app_starts(self):
        import os
        self.assertNotIn('CT_TEST_PASSWORD', os.environ)
        flows = [{'id': 'F001', 'title': 't', 'steps': self.STEPS}]
        app = self.app()
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            report, code, root = run_main_with_fakes(self, flows, app=app)
        self.assertEqual((code, report), (2, None))
        self.assertIn('the environment variable CT_TEST_PASSWORD is not set', stderr.getvalue())
        self.assertEqual(app.requests, [])
        self.assertFalse((root / 'out').exists())
        # A session's variable is needed only when a selected journey uses that session.
        sessions = {'admin': {'steps': self.STEPS}}
        plain = {'id': 'F001', 'title': 't', 'steps': [GOTO, TITLE]}
        report, code, _ = run_main_with_fakes(self, [plain, dict(plain, id='F002', signed_in='admin')], app=self.app(),
                                              args=['--flow', 'F001'], extra={'sessions': sessions})
        self.assertEqual(code, 0)
        with contextlib.redirect_stderr(io.StringIO()):
            _, code, _ = run_main_with_fakes(self, [plain, dict(plain, id='F002', signed_in='admin')], app=self.app(),
                                             extra={'sessions': sessions})
        self.assertEqual(code, 2)

    def run_secret(self, app=None, flows=None, extra=None):
        return run_main_with_fakes(self, flows or [{'id': 'F001', 'title': 't', 'steps': self.STEPS}], app=app or self.app(),
                                   env={'CT_TEST_PASSWORD': self.SECRET}, extra=extra)

    def assert_secret_absent(self, folder):
        for file in Path(folder).rglob('*'):
            if file.is_file():
                self.assertNotIn(self.SECRET.encode(), file.read_bytes(), file)

    def test_the_value_is_typed_but_written_nowhere_and_the_trace_stops_before_it(self):
        app = self.app()
        report, code, root = self.run_secret(app)
        self.assertEqual((code, report['status']), (0, 'pass'))
        flow = report['flows'][0]
        self.assert_secret_absent(root)            # config, summary, report, steps, events and the trace file
        self.assertEqual(flow['step_log'][2]['description'], 'Enter <value of CT_TEST_PASSWORD> into #password')
        self.assertEqual(flow['trace_gaps'], [{'actor': 'user', 'from_step': 3, 'reason': 'value_env CT_TEST_PASSWORD'}])
        self.assertEqual([e.get('trace') for e in flow['step_log']], [None, None, 'not recorded', 'not recorded', 'not recorded'])
        trace = (Path(report['_out']) / 'F001/trace.zip').read_bytes()
        self.assertIn(b'admin@example.test', trace)     # the steps before the secret are still traced
        page = (Path(report['_out']) / 'report.html').read_text()
        self.assertIn('not in the trace', page)
        self.assertIn('password fields are masked by the browser, text fields are not', page)
        events = json.loads((Path(report['_out']) / 'F001/events.json').read_text())
        self.assertIn({'kind': 'trace_stopped', 'step': 3, 'actor': 'user', 'reason': 'value_env CT_TEST_PASSWORD'}, events)
        quick.verify(Path(report['_out']))

    def test_the_fake_trace_would_hold_the_value_if_it_were_not_cut(self):
        """Guards the test above: with a literal value the same fake trace does contain what was typed."""
        steps = [dict(s, value=self.SECRET) if s.get('value_env') else s for s in self.STEPS]
        steps = [{k: v for k, v in s.items() if k != 'value_env'} for s in steps]
        flow, out, _, tmp = run_fake({'id': 'F001', 'title': 't', 'steps': steps}, self.app())
        self.addCleanup(tmp.cleanup)
        self.assertIn(self.SECRET.encode(), (out / 'F001/trace.zip').read_bytes())
        self.assertNotIn('trace_gaps', flow)

    def test_an_error_or_console_message_that_echoes_the_value_is_redacted(self):
        app = self.app()
        app.fill_errors = {'#password'}
        report, code, root = self.run_secret(app)
        self.assertEqual((code, report['status']), (1, 'fail'))
        self.assertIn('fill("<value of CT_TEST_PASSWORD>")', report['flows'][0]['error'])
        self.assert_secret_absent(root)
        # A console error from the page that prints the password.
        app = self.app()
        original = FakeLocator.click

        def click(locator, trial=False):
            locator.page.handlers['console'](type('Message', (), {
                'type': 'error', 'location': {'url': ''}, 'text': 'login failed for password ' + self.SECRET})())
        self.addCleanup(setattr, FakeLocator, 'click', original)
        FakeLocator.click = click
        report, code, root = self.run_secret(app)
        self.assertEqual(report['status'], 'fail')
        self.assert_secret_absent(root)
        events = (Path(report['_out']) / 'F001/events.json').read_text()
        self.assertIn('login failed for password <value of CT_TEST_PASSWORD>', events)

    def test_a_signed_in_session_keeps_the_secret_out_of_every_journey_trace(self):
        journey = {'id': 'F001', 'title': 't', 'signed_in': 'admin', 'steps': [GOTO, TITLE]}
        report, code, root = self.run_secret(flows=[journey], extra={'sessions': {'admin': {'steps': self.STEPS}}})
        self.assertEqual((code, report['status']), (0, 'pass'))
        self.assert_secret_absent(root)
        self.assertEqual(report['sessions'][0]['trace_gaps'][0]['from_step'], 3)
        self.assertNotIn('trace_gaps', report['flows'][0])       # the journey itself is traced in full

    def test_docker_gets_the_variable_name_and_never_the_value(self):
        cmd = quick.docker_command(Path('/project'), Path('/project/config.json'), Path('/out'), 'image', ['CT_TEST_PASSWORD'])
        at = cmd.index('CT_TEST_PASSWORD')
        self.assertEqual(cmd[at - 1], '-e')
        self.assertLess(at, cmd.index('image'))                  # a docker option, not an argument of the runner
        self.assertFalse(any('CT_TEST_PASSWORD=' in part for part in cmd))
        config = dict(config_with(self.STEPS), sessions={'admin': {'steps': [
            {'action': 'goto', 'path': '/'}, {'action': 'fill', 'selector': '#p', 'value_env': 'CT_ADMIN_PASSWORD'},
            {'action': 'text', 'selector': 'h1', 'value': 'x'}]}})
        self.assertEqual(quick.secret_names(config), ['CT_TEST_PASSWORD'])       # the unused session is not passed
        config['flows'][0]['signed_in'] = 'admin'
        self.assertEqual(quick.secret_names(config), ['CT_ADMIN_PASSWORD', 'CT_TEST_PASSWORD'])


SIGN_IN = {'steps': [{'action': 'goto', 'path': '/login'}, {'action': 'fill', 'selector': '#name', 'value': 'admin'},
                     {'action': 'click', 'selector': '#go'}, {'action': 'text', 'selector': 'h1', 'value': 'Sign in'}]}


class SessionReuseTests(unittest.TestCase):
    def config(self, flows, sessions=None):
        return dict(config_with([]), flows=flows, sessions={'admin': SIGN_IN} if sessions is None else sessions)

    def read(self, config):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'config.json'
            file.write_text(json.dumps(config))
            return quick.read_config(file)

    def app(self, login_title='Sign in'):
        return FakeApp({'/': (200, '/', {'h1': 'Notes'}), '/login': (200, '/login', {'h1': login_title})})

    def flow(self, fid='F001', **extra):
        return {'id': fid, 'title': 't', 'steps': [GOTO, TITLE], **extra}

    def test_sessions_and_signed_in_validate(self):
        self.read(self.config([self.flow(signed_in='admin')]))
        self.read(self.config([multi_flow([{'actor': 'alice', 'action': 'goto', 'path': '/'}, ALICE_TEXT],
                                          signed_in={'alice': 'admin'})]))
        step = SIGN_IN['steps']
        for config, message in (
                (self.config([self.flow(signed_in='nobody')]), 'unknown session'),
                (self.config([self.flow(signed_in={'user': 'admin'})]), 'signed_in must be a session name'),
                (self.config([multi_flow([ALICE_TEXT], signed_in='admin')]), 'signed_in must be a session name'),
                (self.config([multi_flow([ALICE_TEXT], signed_in={'mallory': 'admin'})]), 'undeclared actor'),
                (self.config([self.flow()], {'Admin!': SIGN_IN}), 'the name must be lowercase'),
                (self.config([self.flow()], {'admin': {'steps': step[:3]}}), 'needs an assertion that shows the sign-in worked'),
                (self.config([self.flow()], {'admin': {'steps': []}}), 'needs steps'),
                (self.config([self.flow()], {'admin': {'steps': step, 'cookie': 'x'}}), 'needs steps'),
                (self.config([self.flow()], {'admin': {'steps': [*step, {'action': 'offline'}]}}), 'sign-in steps are'),
                (self.config([self.flow()], {'admin': {'steps': [dict(step[0], actor='alice'), *step[1:]]}}), 'sign-in steps are'),
                (self.config([self.flow()], {'admin': {'steps': [*step, {'action': 'press', 'key': 'nope!'}]}}), 'key must be'),
                (self.config([self.flow()], {}), 'sessions must be an object')):
            with self.subTest(message=message), self.assertRaises(ValueError) as caught:
                self.read(config)
            self.assertIn(message, str(caught.exception))

    def test_a_session_is_signed_in_once_and_reused_by_each_actor_that_names_it(self):
        flows = [self.flow('F001', signed_in='admin'), self.flow('F002', signed_in='admin'), self.flow('F003'),
                 multi_flow([{'actor': 'alice', 'action': 'goto', 'path': '/'},
                             {'actor': 'alice', 'action': 'text', 'selector': 'h1', 'value': 'Notes'},
                             {'actor': 'bob', 'action': 'goto', 'path': '/'}], signed_in={'bob': 'admin'})]
        app = self.app()
        report, out, browser = run_config_fake(self, self.read(self.config(flows)), app)
        self.assertEqual(report['status'], 'pass', report)
        logins = [r for r in app.requests if r[1].endswith('/login')]
        self.assertEqual(len(logins), 1)                               # signed in once, not once per journey
        state = browser.contexts[0].storage_state()
        given = [c.options.get('storage_state') for c in browser.contexts]
        # contexts: the sign-in, F001, F002, F003, then alice and bob of M001
        self.assertEqual(given, [None, state, state, None, None, state])
        self.assertEqual(len({id(c) for c in browser.contexts}), 6)    # every journey and actor still has its own context
        session = report['sessions'][0]
        self.assertEqual((session['id'], session['name'], session['status'], session['used_by']),
                         ('session.admin', 'admin', 'pass', ['F001', 'F002', 'M001']))
        self.assertTrue((out / 'session.admin/trace.zip').is_file())
        self.assertEqual(report['flows'][0]['signed_in'], {'user': 'admin'})
        self.assertEqual(report['flows'][3]['signed_in'], {'bob': 'admin'})
        self.assertNotIn('signed_in', report['flows'][2])
        page = (out / 'report.html').read_text()
        self.assertIn('Signed-in session reused, not signed in again in this journey: bob as session admin', page)
        self.assertIn('Signed in once per run and reused', page)
        quick.verify(out)

    def test_the_saved_state_is_never_written_to_the_run_folder(self):
        report, out, browser = run_config_fake(self, self.read(self.config([self.flow(signed_in='admin')])), self.app())
        self.assertEqual(report['status'], 'pass')
        for file in out.rglob('*'):
            if file.is_file():
                self.assertNotIn(b'secret-cookie', file.read_bytes(), file)

    def test_a_failed_sign_in_fails_the_run_and_its_journeys_are_not_checked(self):
        flows = [self.flow('F001', signed_in='admin'), self.flow('F002')]
        app = self.app(login_title='Wrong password')
        report, out, browser = run_config_fake(self, self.read(self.config(flows)), app)
        self.assertEqual(report['sessions'][0]['status'], 'fail')
        self.assertEqual([f['status'] for f in report['flows']], ['not_checked', 'pass'])
        self.assertEqual(report['status'], 'fail')             # the sign-in is an observed failure
        self.assertIn('session admin could not be signed in', report['flows'][0]['error'])
        self.assertFalse((out / 'F001').exists())               # the journey never opened a page
        self.assertEqual([r[1] for r in app.requests], [FakeApp.origin + '/login', FakeApp.origin + '/'])
        entries = quick.flow_assertions(report, 'F001')
        self.assertEqual([(e['passed'], e.get('outcome')) for e in entries][0], (False, 'not_checked'))
        self.assertIsNone(ct_core.assertion_problem(entries))
        with self.assertRaises(ValueError):
            quick.verify(out)
        self.assertIn('not checked', (out / 'report.html').read_text())

    def test_only_sessions_of_the_selected_journeys_are_signed_in(self):
        sessions = {'admin': SIGN_IN, 'member': SIGN_IN}
        flows = [self.flow('F001', signed_in='admin'), self.flow('F002', signed_in='member')]
        app = self.app()
        report, code, _ = run_main_with_fakes(self, flows, app=app, args=['--flow', 'F002'], extra={'sessions': sessions})
        self.assertEqual((code, report['status']), (0, 'pass'))
        self.assertEqual([s['name'] for s in report['sessions']], ['member'])
        # A failed sign-in makes the whole run exit 1.
        with contextlib.redirect_stderr(io.StringIO()):
            report, code, _ = run_main_with_fakes(self, flows, app=self.app('Wrong password'), extra={'sessions': sessions})
        self.assertEqual((code, report['status']), (1, 'fail'))


if __name__ == '__main__': unittest.main()
