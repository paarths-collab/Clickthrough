import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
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
        self.assertEqual(len(quick.read_config(ROOT / 'examples/bad-day/broken.json')['flows']), 4)
        self.assertEqual(len(quick.read_config(ROOT / 'examples/bad-day/fixed.json')['flows']), 4)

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

    def test_declared_request_fault_that_never_fires_is_reported(self):
        faults, (fault,) = self.faults_with({'action': 'delay_request', 'method': 'GET', 'path': '/items', 'ms': 100})
        self.assertEqual(faults.resolve(), ([], [fault]))
        self.assertEqual(faults.summary()[0]['hits'], 0)
        self.assertEqual(faults.events[0]['fault'], 'delay_request')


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
                    script.write_text('const window = {document: {}, getComputedStyle() {}};\nconst document = window.document;\n' + setup + '\n'
                                      'const f = ' + quick.axe_script(fake % version) + ';\n'
                                      'f(%s).then(r => process.stdout.write(JSON.stringify(r)));\n' % json.dumps(quick.AXE_VERSION))
                    out = json.loads(subprocess.run(['node', str(script)], capture_output=True, text=True, timeout=30, check=True).stdout)
                    if expected == 'error':
                        self.assertIn('could not be installed', out['error'])
                    else:
                        self.assertEqual((out['version'], out['violations'][0]['id']), (quick.AXE_VERSION, 'vendored'))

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


if __name__ == '__main__': unittest.main()
