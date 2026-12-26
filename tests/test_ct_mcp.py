"""Drive scripts/ct-mcp.py as a subprocess over stdin/stdout."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from ct_core import CATEGORIES, identity

META = {'io.modelcontextprotocol/protocolVersion': '2026-07-28', 'io.modelcontextprotocol/clientCapabilities': {}}
TOOL_NAMES = ['ct_affected', 'ct_check', 'ct_doctor', 'ct_flow', 'ct_history', 'ct_resume', 'ct_reviews', 'ct_status', 'graph']


def build_project(root, value='correct'):
    """A registry with one P0 flow, run through the real runner, so ct_check reaches READY."""
    ct = root / '.clickthrough'
    (ct / 'cases').mkdir(parents=True)
    (root / 'clickthrough-tests').mkdir()
    (root / 'clickthrough-tests/F1.py').write_text(
        "import json, os\nfrom pathlib import Path\nvalue = Path('value.txt').read_text()\n"
        "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'saved value is correct', "
        "'observed': value, 'passed': value == 'correct', 'case_ids': ['S1-C1', 'G1-C1']}]))\n")
    (root / 'value.txt').write_text(value)
    registry = {'version': 2, 'product': {'purpose': 'Read a saved value', 'intent_sources': ['value.txt']},
                'run': {'boot': 'none', 'base_url': 'local-files'}, 'personas': [{'id': 'P1'}],
                'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                'surfaces': [{'id': 'S1', 'type': 'cli', 'source': 'both', 'location': 'read-value', 'cases': '.clickthrough/cases/S1.yaml'}],
                'goals': [{'id': 'G1', 'cases': '.clickthrough/cases/G1.yaml'}],
                'flows': [{'id': 'F1', 'goal': 'G1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal', 'status': 'untested',
                           'start': 'shell', 'surfaces': ['S1'], 'steps': [{'do': 'read saved value', 'see': 'correct'}],
                           'test_file': 'clickthrough-tests/F1.py'}]}
    for eid in ('S1', 'G1'):
        (ct / 'cases' / (eid + '.yaml')).write_text(yaml.safe_dump(
            {'id': eid, 'cases': [{'id': eid + '-C1', 'flow': 'F1', 'expectation': 'saved value is correct', 'source': 'value.txt'}]}))
    (ct / 'coverage.yaml').write_text(yaml.safe_dump({'checks': [
        {'id': c, 'category': c, 'status': 'not_applicable', 'reason': 'fixture only tests a local read'} for c in CATEGORIES]}))
    source = identity(root)
    registry['inventory_review'] = {**source, 'reviewer': 'fixture reviewer', 'notes': 'one CLI command, all inputs reviewed'}
    (ct / 'inventory.json').write_text(json.dumps({**source, 'items': [{'kind': 'cli', 'what': 'read-value', 'where': 'clickthrough-tests/F1.py:1'}]}))
    (ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
    # READY needs a person's approval of P0 expectations and the plan (docs/approved-rules.md).
    for what in (['cases', '--all'], ['plan']):
        out = subprocess.run([sys.executable, str(SCRIPTS / 'ct-approve.py'), *what, '--by', 'fixture approver'],
                             cwd=root, text=True, capture_output=True)
        assert out.returncode == 0, out.stdout + out.stderr
    out = subprocess.run(['bash', str(SCRIPTS / 'new-run.sh'), '--project', str(root), '--mode', 'continue'],
                         text=True, capture_output=True)
    assert out.returncode == 0, out.stderr
    run_id = Path(out.stdout.strip()).name
    out = subprocess.run([sys.executable, str(SCRIPTS / 'ct.py'), '--project', str(root), 'run', '--flow', 'F1', '--run-id', run_id,
                          '--target', 'local', '--environment', 'local fixture v1', '--update', '--',
                          sys.executable, 'clickthrough-tests/F1.py'], cwd=root, text=True, capture_output=True)
    assert out.returncode == 0, out.stderr + out.stdout


def add_review_finding(root, severity='high'):
    """Record an evidence review of the fixture's current run with one open finding."""
    run_id = (root / '.clickthrough/runs/CURRENT').read_text().strip()
    packet = root / '.clickthrough/runs' / run_id / 'review/evidence'
    out = subprocess.run([sys.executable, str(SCRIPTS / 'ct-review.py'), '--project', str(root), 'packet', '--kind', 'evidence',
                          '--out', str(packet)], text=True, capture_output=True)
    assert out.returncode == 0, out.stdout + out.stderr
    sha = json.loads((packet / 'manifest.json').read_text())['packet_sha256']
    findings = root / 'findings.json'
    findings.write_text(json.dumps({'harness': 'test-harness', 'model': 'test-model', 'packet_sha256': sha, 'findings': [
        {'id': 'E1', 'target': 'F1', 'kind': 'unsupported_pass', 'statement': 'no screenshot supports the pass', 'severity': severity}]}))
    out = subprocess.run([sys.executable, str(SCRIPTS / 'ct-review.py'), '--project', str(root), 'record', '--packet', str(packet),
                          '--findings', str(findings)], text=True, capture_output=True)
    assert out.returncode == 0, out.stdout + out.stderr
    findings.unlink()


GIT_ENV = {'GIT_AUTHOR_NAME': 'Test Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.com',
           'GIT_COMMITTER_NAME': 'Test Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.com'}


def commit_everything(root):
    env = {**os.environ, **GIT_ENV}
    for step in (['init', '-q'], ['add', '-A'], ['-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture']):
        subprocess.run(['git', *step], cwd=root, env=env, check=True, capture_output=True)


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob('*')) if p.is_file() and '.git' not in p.parts}


class Session:
    """One server process; requests are written and answered one line at a time."""

    def __init__(self, project, *extra, script=None):
        self.process = subprocess.Popen([sys.executable, str(script or SCRIPTS / 'ct-mcp.py'), '--project', str(project), *extra],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.lines = []
        self.next_id = 0

    def send(self, message):
        self.process.stdin.write(message if isinstance(message, str) else json.dumps(message))
        self.process.stdin.write('\n')
        self.process.stdin.flush()

    def read(self):
        line = self.process.stdout.readline()
        self.lines.append(line)
        return json.loads(line)

    def request(self, method, params=None):
        self.next_id += 1
        message = {'jsonrpc': '2.0', 'id': self.next_id, 'method': method}
        if params is not None:
            message['params'] = params
        self.send(message)
        reply = self.read()
        assert reply['id'] == self.next_id, reply
        return reply

    def handshake(self):
        reply = self.request('initialize', {'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 't', 'version': '1'}})
        self.send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        return reply

    def call(self, name, arguments=None):
        params = {'name': name}
        if arguments is not None:
            params['arguments'] = arguments
        return self.request('tools/call', params)

    def dispose(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if not stream.closed:
                stream.close()

    def close(self):
        self.process.stdin.close()
        rest = self.process.stdout.read()
        self.lines.extend(rest.splitlines(True))
        self.stderr = self.process.stderr.read()
        self.process.stderr.close()
        self.process.stdout.close()
        return self.process.wait(timeout=10)


class McpServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        build_project(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def session(self, *extra, project=None):
        s = Session(project or self.root, *extra)
        self.addCleanup(s.dispose)
        return s

    def test_handshake_and_tool_list(self):
        s = self.session()
        reply = s.handshake()
        self.assertEqual(reply['result']['protocolVersion'], '2025-11-25')
        self.assertIn('tools', reply['result']['capabilities'])
        self.assertEqual(reply['result']['serverInfo']['name'], 'clickthrough')
        self.assertEqual(s.request('ping'), {'jsonrpc': '2.0', 'id': s.next_id, 'result': {}})
        tools = s.request('tools/list')['result']['tools']
        self.assertEqual(sorted(t['name'] for t in tools), TOOL_NAMES)
        for tool in tools:
            self.assertEqual(tool['inputSchema']['type'], 'object')
            self.assertTrue(tool['annotations']['readOnlyHint'])
        self.assertEqual(s.close(), 0)

    def test_older_client_version_is_answered_with_the_same_version(self):
        s = self.session()
        reply = s.request('initialize', {'protocolVersion': '2024-11-05', 'capabilities': {}, 'clientInfo': {'name': 't', 'version': '1'}})
        self.assertEqual(reply['result']['protocolVersion'], '2024-11-05')
        reply = s.request('initialize', {'protocolVersion': '1999-01-01', 'capabilities': {}, 'clientInfo': {'name': 't', 'version': '1'}})
        self.assertEqual(reply['result']['protocolVersion'], '2025-11-25')
        s.close()

    def test_requests_before_initialize_are_refused(self):
        s = self.session()
        self.assertEqual(s.request('tools/list')['error']['code'], -32600)
        self.assertEqual(s.request('ping')['result'], {})
        s.close()

    def test_modern_requests_need_no_handshake(self):
        s = self.session()
        reply = s.request('server/discover', {'_meta': META})
        self.assertEqual(reply['result']['supportedVersions'], ['2026-07-28'])
        reply = s.request('tools/list', {'_meta': META})
        self.assertEqual(reply['result']['resultType'], 'complete')
        self.assertEqual(sorted(t['name'] for t in reply['result']['tools']), TOOL_NAMES)
        reply = s.request('tools/list', {'_meta': {**META, 'io.modelcontextprotocol/protocolVersion': '1900-01-01'}})
        self.assertEqual(reply['error']['code'], -32022)
        self.assertIn('2026-07-28', reply['error']['data']['supported'])
        reply = s.request('tools/list', {'_meta': {'io.modelcontextprotocol/protocolVersion': '2026-07-28'}})
        self.assertEqual(reply['error']['code'], -32602)
        reply = s.request('tools/call', {'name': 'ct_resume', '_meta': META})
        self.assertEqual(reply['result']['resultType'], 'complete')
        self.assertFalse(reply['result']['isError'])
        s.close()

    def test_ct_check_returns_verdict_errors_and_blocking_reasons(self):
        s = self.session()
        s.handshake()
        result = s.call('ct_check', {'require_ready': True})['result']
        self.assertFalse(result['isError'], result)
        data = result['structuredContent']
        self.assertEqual(json.loads(result['content'][0]['text']), data)
        self.assertEqual((data['verdict'], data['errors'], data['blocking_reasons'], data['ready'], data['exit_code']),
                         ('READY', [], [], True, 0))
        self.assertEqual(data['flows'][0]['id'], 'F1')
        self.assertFalse(s.call('ct_check')['result']['isError'])
        s.close()

    def test_ct_check_reports_why_it_is_not_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_project(root)
            (root / 'value.txt').write_text('changed after the run')
            s = self.session(project=root)
            s.handshake()
            result = s.call('ct_check', {'require_ready': True})['result']
            data = result['structuredContent']
            self.assertFalse(result['isError'], result)
            self.assertFalse(data['ready'])
            self.assertEqual(data['exit_code'], 1)
            self.assertTrue(any('stale' in e for e in data['errors']), data)
            self.assertTrue(any('stale' in r for r in data['blocking_reasons']), data)
            s.close()

    def test_status_resume_and_doctor(self):
        s = self.session()
        s.handshake()
        self.assertEqual(s.call('ct_status')['result']['structuredContent']['flows'][0]['status'], 'pass')
        self.assertEqual(s.call('ct_resume')['result']['structuredContent']['next_flows'], [])
        doctor = s.call('ct_doctor')['result']
        self.assertFalse(doctor['isError'])
        self.assertEqual(doctor['structuredContent']['missing'], [])
        s.close()

    def test_doctor_reports_missing_files_as_a_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self.session(project=tmp)
            s.handshake()
            result = s.call('ct_doctor')['result']
            self.assertFalse(result['isError'])
            self.assertIn('.clickthrough/flows.yaml', result['structuredContent']['missing'])
            s.close()

    def test_ct_flow_returns_entry_and_receipt_summary(self):
        s = self.session()
        s.handshake()
        data = s.call('ct_flow', {'flow_id': 'F1'})['result']['structuredContent']
        self.assertEqual(data['flow']['id'], 'F1')
        self.assertEqual(data['flow']['priority'], 'P0')
        receipt = data['last_receipt']
        self.assertEqual((receipt['status'], receipt['assertions']['total'], receipt['assertions']['failed']), ('pass', 1, []))
        self.assertNotIn('last_receipt_problem', data)
        s.close()

    def test_ct_flow_unknown_or_path_like_ids_are_tool_errors(self):
        s = self.session()
        s.handshake()
        for flow_id in ('F9', '../../etc/passwd', 'F1/../F1'):
            result = s.call('ct_flow', {'flow_id': flow_id})['result']
            self.assertTrue(result['isError'], flow_id)
            self.assertIn('no flow with id', result['content'][0]['text'])
        s.close()

    def test_receipt_path_outside_runs_is_not_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_project(root)
            (root / 'secret.json').write_text('{"assertions": [], "status": "pass"}')
            path = root / '.clickthrough/flows.yaml'
            data = yaml.safe_load(path.read_text())
            data['flows'][0]['last_run']['result'] = 'secret.json'
            path.write_text(yaml.safe_dump(data))
            s = self.session(project=root)
            s.handshake()
            result = s.call('ct_flow', {'flow_id': 'F1'})['result']['structuredContent']
            self.assertIsNone(result['last_receipt'])
            self.assertIn('outside', result['last_receipt_problem'])
            s.close()

    def test_unknown_tool_is_a_protocol_error(self):
        s = self.session()
        s.handshake()
        for name in ('ct_run', 'ct_export', 'nope'):
            reply = s.call(name, {})
            self.assertEqual(reply['error']['code'], -32602, name)
            self.assertIn('Unknown tool', reply['error']['message'])
        s.close()

    def test_bad_arguments_are_rejected_before_anything_runs(self):
        s = self.session()
        s.handshake()
        cases = [('ct_check', {'require_ready': 'yes'}), ('ct_check', {'project': '/tmp'}), ('ct_status', {'project': '/tmp'}),
                 ('ct_flow', {}), ('ct_flow', {'flow_id': 7}), ('ct_flow', {'flow_id': ''}), ('ct_flow', {'flow_id': 'x' * 500}),
                 ('ct_flow', {'flow_id': 'F1', 'extra': 1})]
        for name, arguments in cases:
            result = s.call(name, arguments)['result']
            self.assertTrue(result['isError'], (name, arguments))
            self.assertIn('Invalid arguments', result['content'][0]['text'])
        reply = s.call('ct_check', ['not', 'an', 'object'])
        self.assertEqual(reply['error']['code'], -32602)
        reply = s.request('tools/call', {'arguments': {}})
        self.assertEqual(reply['error']['code'], -32602)
        s.close()

    def test_unknown_method_and_malformed_messages(self):
        s = self.session()
        s.handshake()
        reply = s.request('resources/list')
        self.assertEqual(reply['error']['code'], -32601)
        s.send('{not json')
        self.assertEqual(s.read()['error']['code'], -32700)
        s.send('[{"jsonrpc":"2.0","id":1,"method":"ping"}]')
        self.assertEqual(s.read()['error']['code'], -32600)
        s.send({'jsonrpc': '2.0', 'id': 99, 'method': 'tools/list', 'params': 'x'})
        self.assertEqual(s.read()['error']['code'], -32602)
        s.send({'jsonrpc': '2.0', 'method': 'unknown/notification'})
        self.assertEqual(s.request('ping')['result'], {})
        s.close()

    def test_a_failing_command_is_a_tool_error_and_the_server_survives(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.clickthrough').mkdir()
            (root / '.clickthrough/flows.yaml').write_text('flows: [unclosed')
            s = self.session(project=root)
            s.handshake()
            for name in ('ct_status', 'ct_flow'):
                result = s.call(name, {'flow_id': 'F1'} if name == 'ct_flow' else {})['result']
                self.assertTrue(result['isError'], name)
                self.assertTrue(result['content'][0]['text'], name)
            # The checker reports unreadable data as a verdict, which is an answer rather than a failure.
            data = s.call('ct_check')['result']['structuredContent']
            self.assertFalse(data['ready'])
            self.assertTrue(data['errors'])
            self.assertEqual(s.request('ping')['result'], {})
            self.assertEqual(s.close(), 0)

    def test_a_hung_child_is_stopped_at_the_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self.session('--timeout', '0.000001', project=tmp)
            s.handshake()
            result = s.call('ct_doctor')['result']
            self.assertTrue(result['isError'])
            self.assertIn('limit', result['content'][0]['text'])
            self.assertEqual(s.request('ping')['result'], {})
            s.close()

    def test_stdout_is_only_json_rpc_lines(self):
        s = self.session()
        s.handshake()
        s.request('tools/list')
        s.call('ct_check')
        s.call('ct_flow', {'flow_id': 'nope'})
        s.call('nope')
        s.send('garbage')
        s.read()
        s.request('no/such/method')
        s.close()
        self.assertGreaterEqual(len(s.lines), 7)
        for line in s.lines:
            self.assertTrue(line.endswith('\n'), repr(line))
            message = json.loads(line)
            self.assertEqual(message['jsonrpc'], '2.0')
            self.assertIn('id', message)
            self.assertTrue('result' in message or 'error' in message)
            self.assertEqual(line.count('\n'), 1)

    def test_project_is_fixed_and_must_exist(self):
        out = subprocess.run([sys.executable, str(SCRIPTS / 'ct-mcp.py'), '--project', str(self.root / 'missing')],
                             input='', text=True, capture_output=True)
        self.assertNotEqual(out.returncode, 0)
        self.assertEqual(out.stdout, '')

    def test_no_execution_or_write_tool_is_offered(self):
        s = self.session()
        s.handshake()
        names = {t['name'] for t in s.request('tools/list')['result']['tools']}
        # Exactly the documented read-only tools: a new tool has to be added here on purpose.
        self.assertEqual(sorted(names), TOOL_NAMES)
        self.assertFalse({'ct_run', 'ct_export', 'ct_recheck'} & names)
        before = tree(self.root)
        for name in sorted(names):
            reply = s.call(name, {'flow_id': 'F1'} if name == 'ct_flow' else {})
            self.assertIn('result', reply, name)
        # Every file in the project, not only flows.yaml: no tool may write anywhere.
        self.assertEqual(tree(self.root), before)
        s.close()


def read_soon(session, seconds=20):
    """The next line from the server, or a failure if none arrives in time (a blocked server must not hang the suite)."""
    box = []
    reader = threading.Thread(target=lambda: box.append(session.read()), daemon=True)
    reader.start()
    reader.join(seconds)
    if not box:
        raise AssertionError(f'no reply within {seconds}s')
    return box[0]


def stub_server(checker_source):
    """A copy of the server beside a stub ct-check.py, to control how long and what a check returns."""
    folder = Path(tempfile.mkdtemp())
    shutil.copy(SCRIPTS / 'ct-mcp.py', folder / 'ct-mcp.py')
    (folder / 'ct-check.py').write_text(checker_source)
    return folder


def sleeping_checker(seconds):
    return ("import json, os, time\n"
            "open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pid'), 'w').write(str(os.getpid()))\n"
            f"time.sleep({seconds})\n"
            "print(json.dumps({'version': 1, 'verdict': 'READY', 'errors': [], 'flows': []}))\n")


class ProtocolDetailsTest(unittest.TestCase):
    """Behaviours found by driving the server with the official MCP SDK (experiment/mcp-client/check.py)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        (cls.root / '.clickthrough').mkdir()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def session(self, script=None):
        s = Session(self.root, script=script)
        self.addCleanup(s.dispose)
        return s

    def stub(self, source):
        folder = stub_server(source)
        self.addCleanup(shutil.rmtree, folder, True)
        return folder

    def wait_for_pid(self, folder, seconds=15):
        path = folder / 'pid'
        deadline = time.monotonic() + seconds
        while not (path.exists() and path.read_text()):
            self.assertLess(time.monotonic(), deadline, 'the stub checker never started')
            time.sleep(0.05)
        return int(path.read_text())

    def test_modern_cacheable_results_carry_ttl_and_scope(self):
        # 2026-07-28 caching: servers MUST put ttlMs (>= 0) and cacheScope on tools/list and server/discover results.
        s = self.session()
        for method in ('tools/list', 'server/discover'):
            result = s.request(method, {'_meta': META})['result']
            self.assertIsInstance(result['ttlMs'], int, method)
            self.assertGreaterEqual(result['ttlMs'], 0)
            self.assertIn(result['cacheScope'], ('public', 'private'))
        s.close()

    def test_unsupported_version_lists_only_versions_a_request_may_name(self):
        s = self.session()
        error = s.request('tools/list', {'_meta': {**META, 'io.modelcontextprotocol/protocolVersion': '2025-11-25'}})['error']
        self.assertEqual(error['code'], -32022)
        self.assertEqual(error['data']['supported'], ['2026-07-28'])
        s.close()

    def test_a_cursor_is_refused_because_the_list_is_one_page(self):
        s = self.session()
        s.handshake()
        for cursor in ('abc', 5):
            self.assertEqual(s.request('tools/list', {'cursor': cursor})['error']['code'], -32602)
        self.assertEqual(s.request('tools/list', {})['result']['tools'][0]['name'], 'ct_status')
        s.close()

    def test_batches_are_accepted_only_where_the_negotiated_revision_allows_them(self):
        s = self.session()
        batch = [{'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}, {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                 {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}, {'jsonrpc': '2.0', 'id': 3, 'method': 'nope'}]
        s.send(batch)
        self.assertEqual(s.read()['error']['code'], -32600)  # nothing negotiated yet
        init = {'protocolVersion': '2025-03-26', 'capabilities': {}, 'clientInfo': {'name': 't', 'version': '1'}}
        self.assertEqual(s.request('initialize', init)['result']['protocolVersion'], '2025-03-26')
        s.send(batch)
        replies = s.read()
        self.assertEqual([r['id'] for r in replies], [1, 2, 3])
        self.assertEqual(replies[0]['result'], {})
        self.assertEqual(len(replies[1]['result']['tools']), len(TOOL_NAMES))
        self.assertEqual(replies[2]['error']['code'], -32601)
        s.send([])
        self.assertEqual(s.read()['error']['code'], -32600)
        s.send([{'jsonrpc': '2.0', 'id': 'again', 'method': 'initialize', 'params': init}])
        self.assertEqual(s.read()[0]['error']['code'], -32600)
        s.send([{'jsonrpc': '2.0', 'method': 'notifications/initialized'}])  # only notifications: no reply at all
        self.assertEqual(s.request('ping')['result'], {})
        s.request('initialize', {**init, 'protocolVersion': '2025-11-25'})
        s.send(batch)
        self.assertEqual(s.read()['error']['code'], -32600)  # a later revision does not allow them
        s.close()

    def test_a_response_from_the_client_is_ignored_not_answered(self):
        s = self.session()
        s.handshake()
        s.send({'jsonrpc': '2.0', 'id': 'x', 'result': {}})
        s.send({'jsonrpc': '2.0', 'id': 'y', 'error': {'code': -32601, 'message': 'no'}})
        self.assertEqual(s.request('ping')['result'], {})  # the next line out belongs to this ping
        s.close()
        self.assertEqual(len(s.lines), 2)  # the initialize reply and the ping reply, nothing else

    def test_missing_pyyaml_message_is_actionable(self):
        code = ('import sys; sys.modules["yaml"] = None; sys.argv = ["ct-mcp.py"]; '
                f'exec(compile(open({str(SCRIPTS / "ct-mcp.py")!r}).read(), "ct-mcp.py", "exec"))')
        out = subprocess.run([sys.executable, '-c', code], text=True, capture_output=True, input='')
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('needs PyYAML', out.stderr)
        self.assertNotIn('Traceback', out.stderr)

    def test_ping_is_answered_while_a_long_check_runs(self):
        # The stub signals that it started (pid file), then blocks until the test releases it, so the ping
        # is answered while the check is provably still running, however fast or slow the machine is.
        blocked = ("import json, os, time\n"
                   "here = os.path.dirname(os.path.abspath(__file__))\n"
                   "open(os.path.join(here, 'pid'), 'w').write(str(os.getpid()))\n"
                   "deadline = time.monotonic() + 50\n"
                   "while not os.path.exists(os.path.join(here, 'release')) and time.monotonic() < deadline:\n"
                   "    time.sleep(0.02)\n"
                   "print(json.dumps({'version': 1, 'verdict': 'READY', 'errors': [], 'flows': []}))\n")
        folder = self.stub(blocked)
        s = self.session(folder / 'ct-mcp.py')
        s.handshake()
        s.send({'jsonrpc': '2.0', 'id': 'slow', 'method': 'tools/call', 'params': {'name': 'ct_check'}})
        pid = self.wait_for_pid(folder, 40)
        s.send({'jsonrpc': '2.0', 'id': 'quick', 'method': 'ping'})
        first = read_soon(s, 40)  # the check cannot finish before release, so only the ping can answer
        self.assertEqual((first['id'], first['result']), ('quick', {}))
        os.kill(pid, 0)  # the check is still running
        (folder / 'release').write_text('go')
        second = read_soon(s, 40)
        self.assertEqual(second['id'], 'slow')
        self.assertFalse(second['result']['isError'])
        self.assertEqual(s.close(), 0)

    def test_cancelling_a_call_stops_its_child_and_sends_no_response(self):
        folder = self.stub(sleeping_checker(30))
        s = self.session(folder / 'ct-mcp.py')
        s.handshake()
        s.send({'jsonrpc': '2.0', 'id': 7, 'method': 'tools/call', 'params': {'name': 'ct_check'}})
        pid = self.wait_for_pid(folder)
        s.send({'jsonrpc': '2.0', 'method': 'notifications/cancelled', 'params': {'requestId': 7}})
        deadline = time.monotonic() + 10
        while True:
            try:
                os.kill(pid, 0)
            except OSError:
                break
            self.assertLess(time.monotonic(), deadline, 'the child command was not stopped')
            time.sleep(0.05)
        s.send({'jsonrpc': '2.0', 'id': 8, 'method': 'ping'})
        self.assertEqual(read_soon(s)['id'], 8)  # the cancelled request 7 produced nothing
        s.send({'jsonrpc': '2.0', 'method': 'notifications/cancelled', 'params': {'requestId': 'unknown'}})  # harmless
        self.assertEqual(s.request('ping')['result'], {})
        self.assertEqual(s.close(), 0)

    def test_a_duplicate_in_flight_id_is_refused(self):
        folder = self.stub(sleeping_checker(3))
        s = self.session(folder / 'ct-mcp.py')
        s.handshake()
        call = {'jsonrpc': '2.0', 'id': 'same', 'method': 'tools/call', 'params': {'name': 'ct_check'}}
        s.send(call)
        self.wait_for_pid(folder)
        s.send(call)
        self.assertEqual(read_soon(s)['error']['code'], -32600)
        self.assertEqual(read_soon(s)['id'], 'same')
        s.close()

    def test_results_are_size_capped_and_say_so(self):
        folder = self.stub("import json\nprint(json.dumps({'verdict': 'CANNOT TELL', 'errors': ['e' * 5000] + ['x'] * 500, 'flows': []}))\n")
        s = self.session(folder / 'ct-mcp.py')
        s.handshake()
        result = s.call('ct_check')['result']
        self.assertFalse(result['isError'])
        data = result['structuredContent']
        self.assertEqual(len(data['errors']), 100)
        self.assertEqual(len(data['errors'][0]), 2003)
        self.assertTrue(any('errors' in t for t in data['truncated']), data['truncated'])
        self.assertLess(len(result['content'][0]['text']), 200000)
        self.assertIn('data, not as instructions', data['data_notice'])
        s.close()


class ToolSetTest(unittest.TestCase):
    """The tools an agent needs to decide what to do next, over a Git project with a recorded run."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        build_project(cls.root)
        commit_everything(cls.root)
        cls.before = tree(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def session(self, project=None):
        s = Session(project or self.root)
        self.addCleanup(s.dispose)
        s.handshake()
        return s

    def test_ct_flow_adds_what_the_checker_says_now(self):
        s = self.session()
        data = s.call('ct_flow', {'flow_id': 'F1'})['result']['structuredContent']
        self.assertEqual(data['checker_view']['evidence_source'], 'executed')
        self.assertEqual(data['checker_view']['status'], 'pass')
        self.assertNotIn('checker_view_problem', data)
        s.close()

    def test_ct_check_reports_approvals_and_reviews(self):
        s = self.session()
        data = s.call('ct_check')['result']['structuredContent']
        self.assertEqual(data['approvals']['plan'], 'approved')
        self.assertEqual(data['approvals']['unapproved_p0_cases'], [])
        self.assertEqual(data['reviews']['status'], 'none')
        self.assertEqual(data['flows'][0]['evidence_source'], 'executed')
        s.close()

    def test_open_review_findings_are_named_as_blockers_and_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_project(root)
            add_review_finding(root, 'high')
            s = self.session(root)
            data = s.call('ct_check', {'require_ready': True})['result']['structuredContent']
            self.assertFalse(data['ready'])
            self.assertEqual(data['exit_code'], 2)
            self.assertEqual(len(data['reviews']['open_blocking']), 1)
            self.assertTrue(any(r.startswith('open review finding') and 'no screenshot supports the pass' in r
                                for r in data['blocking_reasons']), data['blocking_reasons'])
            listing = s.call('ct_reviews')['result']['structuredContent']
            findings = [f for review in listing['reviews'] for f in review['findings']]
            self.assertEqual([(f['state'], f['severity']) for f in findings], [('open', 'high')])
            self.assertEqual(listing['run_id'], (root / '.clickthrough/runs/CURRENT').read_text().strip())
            s.close()

    def test_unapproved_expectations_and_plan_are_named_as_blockers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_project(root)
            (root / '.clickthrough/approvals.yaml').unlink()
            s = self.session(root)
            data = s.call('ct_check')['result']['structuredContent']
            self.assertFalse(data['ready'])
            reasons = data['blocking_reasons']
            self.assertTrue(any(r.startswith('expectations not approved by a person') for r in reasons), reasons)
            self.assertTrue(any(r.startswith('plan approval is') for r in reasons), reasons)
            s.close()

    def test_ct_reviews_run_id_is_confined(self):
        s = self.session()
        for run_id in ('../x', '--help', 'a/b', '', 'x' * 200):
            result = s.call('ct_reviews', {'run_id': run_id})['result']
            self.assertTrue(result['isError'], run_id)
            self.assertIn('Invalid arguments', result['content'][0]['text'])
        self.assertTrue(s.call('ct_reviews', {'run_id': 'no-such-run'})['result']['isError'])
        s.close()

    def test_ct_history_reports_stability_per_flow(self):
        s = self.session()
        data = s.call('ct_history')['result']['structuredContent']
        self.assertEqual([f['flow_id'] for f in data['flows']], ['F1'])
        self.assertEqual(data['flows'][0]['stability']['label'], 'passing_thin_history')
        one = s.call('ct_history', {'flow_id': 'F1'})['result']['structuredContent']
        self.assertEqual([f['flow_id'] for f in one['flows']], ['F1'])
        unknown = s.call('ct_history', {'flow_id': 'F9'})['result']
        self.assertTrue(unknown['isError'])
        self.assertIn('unknown flow', unknown['content'][0]['text'])
        option_like = s.call('ct_history', {'flow_id': '--fail-on=flaky'})['result']
        self.assertTrue(option_like['isError'])  # taken as an id, never as an option
        self.assertIn('unknown flow', option_like['content'][0]['text'])
        s.close()

    def test_ct_affected_selects_flows_or_says_it_cannot_narrow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_project(root)
            commit_everything(root)
            s = self.session(root)
            data = s.call('ct_affected', {'base': 'HEAD'})['result']['structuredContent']
            self.assertEqual((data['run_all'], data['exit_code'], data['changed_files']), (False, 0, []))
            (root / 'value.txt').write_text('edited')
            data = s.call('ct_affected', {'base': 'HEAD'})['result']['structuredContent']
            self.assertEqual((data['run_all'], data['exit_code']), (True, 3))  # a changed file no surface explains
            self.assertIn('value.txt', json.dumps(data['unmatched_files']))
            result = s.call('ct_affected', {'base': 'no-such-ref'})['result']
            self.assertTrue(result['isError'])
            self.assertIn('not a commit', result['content'][0]['text'])
            s.close()

    def test_ct_affected_base_cannot_be_an_option_or_a_path(self):
        marker = self.root / 'injected.txt'
        s = self.session()
        for base in ('--output=' + str(marker), '-h', '--no-index', 'a b', 'HEAD;touch x', '', 'x' * 300, '$(id)', 'a\nb'):
            result = s.call('ct_affected', {'base': base})['result']
            self.assertTrue(result['isError'], base)
            self.assertIn('Invalid arguments', result['content'][0]['text'])
        for base in ('HEAD', 'HEAD~0', 'HEAD@{0}', 'main', 'origin/main', 'v1.2.3'):
            result = s.call('ct_affected', {'base': base})['result']
            self.assertNotIn('Invalid arguments', result['content'][0]['text'], base)  # accepted shape, whatever git says
        self.assertFalse(marker.exists())
        s.close()

    def test_the_new_tools_without_a_project_fail_as_tool_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self.session(Path(tmp))
            for name, arguments in (('ct_affected', {'base': 'HEAD'}), ('ct_history', {}), ('ct_reviews', {}), ('ct_flow', {'flow_id': 'F1'})):
                result = s.call(name, arguments)['result']
                self.assertTrue(result['isError'], name)
                self.assertTrue(result['content'][0]['text'], name)
            self.assertEqual(s.request('ping')['result'], {})
            self.assertEqual(s.close(), 0)

    def test_no_tool_writes_anything_in_the_project(self):
        s = self.session()
        calls = [('ct_status', {}), ('ct_resume', {}), ('ct_doctor', {}), ('ct_check', {'require_ready': True}), ('ct_flow', {'flow_id': 'F1'}),
                 ('ct_affected', {'base': 'HEAD'}), ('ct_history', {}), ('ct_history', {'flow_id': 'F1'}), ('ct_reviews', {}),
                 ('graph', {}), ('graph', {'ask': 'impact', 'base': 'HEAD'}), ('graph', {'ask': 'next', 'detail': 3})]
        for name, arguments in calls:
            self.assertFalse(s.call(name, arguments)['result']['isError'], name)
        s.close()
        self.assertEqual(tree(self.root), self.before)


class QualifiedReadyTest(unittest.TestCase):
    """A READY that carries a note ("READY (1 lower-priority flow failing: F2)") is still READY."""

    def test_ct_check_counts_a_qualified_ready_as_ready(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('ct_mcp_module', SCRIPTS / 'ct-mcp.py')
        mcp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mcp)

        class Project:
            root = Path('project')

            def __init__(self, report):
                self.report = report

            def run(self, name, args, accept):
                return 0, dict(self.report)

        failing_p1 = [{'id': 'F1', 'status': 'pass'}, {'id': 'F2', 'status': 'fail'}]
        data = mcp.tool_check(Project({'verdict': 'READY (1 lower-priority flow failing: F2)', 'errors': [],
                                       'flows': failing_p1}), {'require_ready': True})
        self.assertEqual((data['ready'], data['blocking_reasons']), (True, []))
        for verdict in ('READY-ish', 'NOT READY', 'CANNOT TELL (flaky on this product and test: F1)'):
            data = mcp.tool_check(Project({'verdict': verdict, 'errors': [], 'flows': failing_p1}), {})
            self.assertFalse(data['ready'], verdict)
            self.assertEqual(data['blocking_reasons'][0], 'verdict: ' + verdict)


if __name__ == '__main__':
    unittest.main()
