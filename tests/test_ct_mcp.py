"""Drive scripts/ct-mcp.py as a subprocess over stdin/stdout."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from ct_core import CATEGORIES, identity

META = {'io.modelcontextprotocol/protocolVersion': '2026-07-28', 'io.modelcontextprotocol/clientCapabilities': {}}
TOOL_NAMES = ['ct_check', 'ct_doctor', 'ct_flow', 'ct_resume', 'ct_status']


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


class Session:
    """One server process; requests are written and answered one line at a time."""

    def __init__(self, project, *extra):
        self.process = subprocess.Popen([sys.executable, str(SCRIPTS / 'ct-mcp.py'), '--project', str(project), *extra],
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
        self.assertFalse({'ct_run', 'ct_export', 'ct_recheck'} & names)
        before = (self.root / '.clickthrough/flows.yaml').read_bytes()
        for name in sorted(names):
            s.call(name, {'flow_id': 'F1'} if name == 'ct_flow' else {})
        self.assertEqual((self.root / '.clickthrough/flows.yaml').read_bytes(), before)
        s.close()


if __name__ == '__main__':
    unittest.main()
