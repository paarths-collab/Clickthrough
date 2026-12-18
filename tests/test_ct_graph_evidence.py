"""Execution evidence in the product graph (v2.2 stage 3): receipts, captures, probes, imported sessions and
reviews become observations and, only through the gate's own checks, proof. Includes the negative controls of
the specification (fake success, stale receipt, imported session, inferred relationship, hand edits, expected
refusals)."""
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
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ct_graph  # noqa: E402

ENV = dict(os.environ, GIT_AUTHOR_NAME='Test Fixture', GIT_AUTHOR_EMAIL='fixture@example.com',
           GIT_COMMITTER_NAME='Test Fixture', GIT_COMMITTER_EMAIL='fixture@example.com')
for _name in ('NODE_OPTIONS', 'NODE_PATH', 'JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS'):
    ENV.pop(_name, None)

SERVER = """const http = require('http');
function handle(req, res) {
  const p = req.url;
  if (req.method === 'GET' && p === '/api/tasks') {
    return list(res);
  }
  if (req.method === 'POST' && p === '/api/tasks') {
    return created(res);
  }
  if (req.method === 'DELETE' && (m = p.match(/^\\/api\\/tasks\\/(\\d+)$/))) {
    return gone(res);
  }
}
http.createServer(handle).listen(3000);
"""
PAGE = """<html><body><script>
api('GET', '/api/tasks');
api('POST', '/api/tasks', { title });
api('DELETE', `/api/tasks/${id}`);
</script></body></html>
"""
# The secret-shaped and personal values below must never reach the graph: they are built at run time.
SECRET = 'tok_' + 'Zx9' * 8
EMAIL = 'dana' + '@' + 'customer.test'

# One test file for every flow; what it does is chosen by CT_FLOW_ID. It writes the browser's capture (a HAR
# file) into the evidence folder, as a Playwright test with recordHar would, and its own assertions.
TEST = r'''
import json, os
from pathlib import Path
flow = os.environ['CT_FLOW_ID']
SECRET, EMAIL = %r, %r
def entry(method, path, status, kind, page='page_1', redirect=''):
    return {'pageref': page, '_resourceType': kind, 'startedDateTime': '2026-12-18T10:00:00Z',
            'request': {'method': method, 'url': 'http://localhost:3000' + path + '?email=' + EMAIL,
                        'headers': [{'name': 'Authorization', 'value': 'Bearer ' + SECRET}],
                        'queryString': [{'name': 'email', 'value': EMAIL}],
                        'postData': {'mimeType': 'application/json', 'text': json.dumps({'token': SECRET})}},
            'response': {'status': status, 'headers': [], 'redirectURL': redirect,
                         'content': {'mimeType': 'application/json', 'text': json.dumps({'email': EMAIL})}}}
pages = [{'id': 'page_1', 'title': 'Tasks for ' + EMAIL}]
if flow == 'F1':      # a real save: the API answers 201 and the data is there
    entries = [entry('GET', '/login.html', 302, 'document', redirect='http://localhost:3000/list.html'),
               entry('GET', '/list.html', 200, 'document'), entry('GET', '/api/tasks', 200, 'fetch'),
               entry('POST', '/api/tasks', 201, 'fetch')]
    Path('data').mkdir(exist_ok=True)
    Path('data/tasks.txt').write_text('Buy milk')
    checks = [{'expected': 'Saved is shown', 'observed': 'Saved', 'passed': True, 'case_ids': ['S1-C1']}]
elif flow == 'F2':    # a fake success: the page says Saved, the API failed, nothing was stored
    entries = [entry('GET', '/list.html', 200, 'document'), entry('POST', '/api/tasks', 500, 'fetch')]
    checks = [{'expected': 'Saved is shown', 'observed': 'Saved', 'passed': True, 'case_ids': ['S1-C2']}]
    # What a browser check records per step: the console text is never copied, only counted.
    browser = Path(os.environ['CT_EVIDENCE_DIR']) / 'browser' / 'F2'
    browser.mkdir(parents=True)
    (browser / 'events.json').write_text(json.dumps([
        {'kind': 'http', 'url': 'http://localhost:3000/api/tasks?email=' + EMAIL, 'status': 500, 'sent_at_step': 2},
        {'kind': 'console', 'message': 'Failed for ' + EMAIL + ' ' + SECRET, 'url': ''}]))
else:                 # F3, a refusal the flow expects: a visitor may not delete
    entries = [entry('GET', '/list.html', 200, 'document'), entry('DELETE', '/api/tasks/7', 403, 'fetch')]
    checks = [{'expected': 'Delete is refused', 'observed': 'refused', 'passed': True, 'case_ids': ['S1-C3']}]
evidence = Path(os.environ['CT_EVIDENCE_DIR'])
(evidence / 'network.har').write_text(json.dumps({'log': {'version': '1.2', 'pages': pages, 'entries': entries}}))
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps(checks))
''' % (SECRET, EMAIL)

PROBE = {'id': 'saved', 'kind': 'file', 'path': 'data/tasks.txt', 'contains': 'Buy milk', 'backs': 'task Buy milk is stored'}
REGISTRY = {
    'version': 2, 'product': {'purpose': 'Keep tasks', 'intent_sources': ['README.md']},
    'run': {'boot': 'none', 'base_url': 'local-files'},
    'personas': [{'id': 'P1', 'name': 'Owner', 'auth': EMAIL + ' / ' + 'hunter' + '2-pass'},
                 {'id': 'P2', 'name': 'Visitor', 'auth': 'none (logged out)'}],
    'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
    'surfaces': [{'id': 'S1', 'type': 'page', 'source': 'both', 'location': '/list.html', 'cases': '.clickthrough/cases/S1.yaml'}],
    'goals': [{'id': 'G1'}],
    'flows': [
        {'id': 'F1', 'goal': 'G1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal', 'status': 'untested',
         'start': 'list page, logged out', 'preconditions': 'data reset to seed', 'surfaces': ['S1'],
         'steps': [{'do': 'type Buy milk, click Save', 'see': 'Saved'}], 'persisted': ['task Buy milk is stored'],
         'probes': [PROBE], 'test_file': 'clickthrough-tests/flow.py'},
        {'id': 'F2', 'goal': 'G1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal', 'status': 'untested',
         'start': 'list page', 'surfaces': ['S1'], 'steps': [{'do': 'type Buy milk, click Save', 'see': 'Saved'}],
         'persisted': ['task Buy milk is stored'], 'probes': [dict(PROBE, path='data/fake.txt')],
         'test_file': 'clickthrough-tests/flow.py'},
        {'id': 'F3', 'goal': 'G1', 'persona': 'P2', 'priority': 'P1', 'variant': 'not_allowed', 'status': 'untested',
         'start': 'list page, logged out', 'surfaces': ['S1'], 'steps': [{'do': 'click Delete', 'see': 'refused'}],
         'test_file': 'clickthrough-tests/flow.py'},
    ],
}
CARD = {'id': 'S1', 'cases': [{'id': 'S1-C1', 'flow': 'F1', 'expectation': 'a saved task is listed', 'source': 'README.md'},
                              {'id': 'S1-C2', 'flow': 'F2', 'expectation': 'a saved task is listed', 'source': 'README.md'},
                              {'id': 'S1-C3', 'flow': 'F3', 'expectation': 'visitors cannot delete', 'source': 'README.md'}]}


def call(root, *args):
    return subprocess.run(list(map(str, args)), cwd=root, env=ENV, capture_output=True, text=True)


def git(root, *args):
    out = call(root, 'git', '-c', 'commit.gpgsign=false', *args)
    assert out.returncode == 0, out.stderr


def run_project(root):
    """Install, register three flows and run each with ct.py run (the runner's probes included)."""
    files = {'server.js': SERVER, 'public/list.html': PAGE, 'README.md': 'Tasks are saved and listed.\n',
             'clickthrough-tests/flow.py': TEST, '.gitignore': 'data/\n'}
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    git(root, 'init', '-q')
    out = call(root, 'bash', ROOT / 'install.sh', 'both', root)
    assert out.returncode == 0, out.stderr
    ct = root / '.clickthrough'
    (ct / 'cases').mkdir(exist_ok=True)
    (ct / 'cases/S1.yaml').write_text(yaml.safe_dump(CARD))
    (ct / 'flows.yaml').write_text(yaml.safe_dump(REGISTRY, sort_keys=False))
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '-m', 'fixture')
    out = call(root, sys.executable, ROOT / 'scripts/ct-approve.py', 'cases', '--by', 'fixture approver', 'S1-C1', 'S1-C3')
    assert out.returncode == 0, out.stdout + out.stderr
    out = call(root, 'bash', ct / 'bin/new-run.sh', '--project', root, '--mode', 'continue')
    assert out.returncode == 0, out.stderr
    run_id = Path(out.stdout.strip()).name
    for fid in ('F1', 'F2', 'F3'):
        out = call(root, sys.executable, ct / 'bin/ct.py', 'run', '--flow', fid, '--run-id', run_id, '--target', 'local',
                   '--environment', 'local fixture', '--update', '--', sys.executable, 'clickthrough-tests/flow.py')
        assert out.returncode in (0, 1), out.stdout + out.stderr
    return run_id


class EvidenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.run_id = run_project(cls.root)
        cls.graph, cls.stats = ct_graph.build(cls.root)
        cls.edges = {e['id']: e for e in cls.graph['edges']}
        cls.nodes = {n['id']: n for n in cls.graph['nodes']}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def edges_of(self, frm=None, kind=None, to=None):
        return [e for e in self.graph['edges'] if (frm is None or e['from'] == frm) and (kind is None or e['type'] == kind)
                and (to is None or e['to'] == to)]

    def receipt(self, fid):
        return next(e['from'] for e in self.edges_of(kind='verifies', to='flow:' + fid))

    def test_registry_records_the_expected_outcomes(self):
        registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        status = {f['id']: f['status'] for f in registry['flows']}
        self.assertEqual(status, {'F1': 'pass', 'F2': 'fail', 'F3': 'pass'})

    def test_a_real_save_is_observed_and_its_outcome_verified(self):
        ev = self.receipt('F1')
        flow_edge = self.edges_of(ev, 'verifies', 'flow:F1')[0]
        self.assertEqual(flow_edge['verification']['status'], 'verified')
        effect = ct_graph.effect_id('F1', 'task Buy milk is stored')
        self.assertIn(effect, self.nodes)
        self.assertEqual(self.edges_of('flow:F1', 'triggers', effect)[0]['discovery']['confidence'], 'high')
        self.assertEqual(self.edges_of(ev, 'verifies', effect)[0]['verification']['status'], 'verified')
        self.assertEqual(self.edges_of(ev, 'verifies', 'case:S1-C1')[0]['verification']['status'], 'verified')
        calls = self.edges_of('flow:F1', 'calls', 'api:POST /api/tasks')[0]
        self.assertEqual(calls['observation']['status'], 'observed')
        self.assertEqual(calls['observation']['source'], 'network')
        self.assertEqual(calls['attrs']['statuses'], [201])
        self.assertEqual(calls['verification']['status'], 'unverified')  # an observation is never proof
        self.assertEqual(calls['discovery']['confidence'], 'medium')
        # The page the capture names: the screen calls the GET, and the action on it calls the POST.
        action = ct_graph.action_id('/list.html', 'POST', '/api/tasks')
        self.assertEqual(self.edges_of(action, 'calls', 'api:POST /api/tasks')[0]['observation']['status'], 'observed')
        performs = self.edges_of('flow:F1', 'performs', action)[0]
        self.assertEqual(performs['observation']['status'], 'observed')
        self.assertTrue(performs['attrs']['observed_order'])
        redirect = self.edges_of('screen:/login.html', 'redirects_to', 'screen:/list.html')[0]
        self.assertEqual(redirect['attrs']['status'], 302)
        visits = sorted((e['attrs']['order'], e['to']) for e in self.edges_of('flow:F1', 'visits')
                        if e['attrs'].get('observed_order'))
        self.assertEqual([t for _, t in visits], ['screen:/login.html', 'screen:/list.html'])
        self.assertFalse(self.edges_of(ev, 'contradicts'))

    def test_fake_success_is_not_verified_and_is_flagged(self):
        """Negative control: the UI says success, the API answered 500 and the probe found nothing."""
        ev = self.receipt('F2')
        self.assertEqual(self.edges_of(ev, 'verifies', 'flow:F2')[0]['verification']['status'], 'failed')
        effect = ct_graph.effect_id('F2', 'task Buy milk is stored')
        self.assertEqual(self.edges_of(ev, 'verifies', effect)[0]['verification']['status'], 'failed')
        self.assertTrue(self.edges_of(ev, 'contradicts', effect))
        contradicted_api = self.edges_of(ev, 'contradicts', 'api:POST /api/tasks')
        self.assertEqual(contradicted_api[0]['attrs']['status'], 500)
        self.assertTrue(self.nodes['flow:F2']['attrs']['contradicted'])
        self.assertEqual(self.nodes[ev]['attrs']['browser_events'], {'console': 1, 'http': 1})
        step = self.edges_of('flow:F2', 'calls', 'api:POST /api/tasks')
        step = [e for e in step if e['id'].endswith('#step-errors')][0]
        self.assertEqual((step['attrs']['error_statuses'], step['attrs']['steps']), ([500], [2]))
        self.assertNotEqual(self.edges_of(ev, 'verifies', 'case:S1-C2')[0]['verification']['status'], 'verified')
        verified = [e['to'] for e in self.graph['edges'] if e['verification']['status'] == 'verified']
        self.assertNotIn(effect, verified)
        self.assertNotIn('flow:F2', verified)

    def test_an_expected_refusal_is_the_negative_case_succeeding(self):
        ev = self.receipt('F3')
        self.assertEqual(self.edges_of(ev, 'verifies', 'flow:F3')[0]['verification']['status'], 'verified')
        self.assertEqual(self.edges_of(ev, 'verifies', 'case:S1-C3')[0]['verification']['status'], 'verified')
        calls = self.edges_of('flow:F3', 'calls', 'api:DELETE /api/tasks/:id')[0]
        self.assertEqual(calls['attrs']['statuses'], [403])
        self.assertTrue(calls['attrs']['expected_negative'])
        self.assertFalse(self.edges_of(ev, 'contradicts'))
        self.assertNotIn('contradicted', self.nodes['flow:F3']['attrs'])

    def test_inferred_relationships_are_never_verified(self):
        """Negative control: discovery (static calls, derived performs, states) cannot become proof."""
        for e in self.graph['edges']:
            if e['type'] != 'verifies':
                self.assertEqual(e['verification']['status'], 'unverified', e['id'])
        static = self.edges_of('screen:/list.html', 'contains', ct_graph.action_id('/list.html', 'DELETE', '/api/tasks/:id'))
        self.assertTrue(static)

    def test_states_and_approvals(self):
        self.assertEqual(self.edges_of('flow:F3', 'requires', 'state:auth:signed_out')[0]['discovery']['confidence'], 'low')
        self.assertTrue(self.edges_of('flow:F1', 'changes_state', 'state:auth:signed_in'))
        self.assertTrue(self.edges_of('flow:F1', 'requires', 'state:data:seeded'))
        self.assertTrue(self.edges_of('flow:F2', 'requires', 'state:auth:signed_in'))
        states = sorted(n for n in self.nodes if n.startswith('state:'))
        self.assertEqual(states, ['state:auth:signed_in', 'state:auth:signed_out', 'state:data:seeded',
                                  'state:persona:P1', 'state:persona:P2'])
        approval = {c: self.nodes['case:' + c]['attrs']['approval'] for c in ('S1-C1', 'S1-C2', 'S1-C3')}
        self.assertEqual(approval, {'S1-C1': 'approved', 'S1-C2': 'not_approved', 'S1-C3': 'approved'})

    def test_no_raw_value_from_the_capture_reaches_the_graph(self):
        text = (self.root / ct_graph.GRAPH_FILE).read_text()
        for value in (SECRET, EMAIL, 'Bearer', 'hunter2', 'Buy milk', 'Tasks for', 'postData'):
            self.assertNotIn(value, text)

    def test_hand_edited_proof_is_replaced_by_what_the_receipts_say(self):
        """Negative control: a graph edited to claim the fake success verified is rejected on load."""
        path = self.root / ct_graph.GRAPH_FILE
        original = path.read_text()
        try:
            data = json.loads(original)
            effect = ct_graph.effect_id('F2', 'task Buy milk is stored')
            for e in data['edges']:
                if e['to'] in (effect, 'flow:F2', 'case:S1-C2') or e['type'] == 'calls':
                    e['verification'] = {'status': 'verified', 'ref': 'forged', 'revision': 'x', 'env': 'local', 'persona': None}
            data['content_sha256'] = ct_graph.content_sha256({'nodes': data['nodes'], 'edges': data['edges']})
            path.write_text(json.dumps(data))
            loaded, problems = ct_graph.load(self.root)
            edges = {e['id']: e for e in loaded['edges']}
            for e in edges.values():
                if e['to'] in (effect, 'flow:F2'):
                    self.assertIn(e['verification']['status'], ('failed', 'unverified'), e['id'])
                if e['type'] == 'calls':
                    self.assertEqual(e['verification']['status'], 'unverified')
            self.assertTrue(any('not backed' in p for p in problems))
        finally:
            path.write_text(original)


class StaleAndImportedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run_id = run_project(self.root)

    def test_stale_receipt_cannot_become_verified_by_rebuilding(self):
        """Negative control: after a product change the old pass is stale, observations included."""
        graph, _ = ct_graph.build(self.root)
        effect = ct_graph.effect_id('F1', 'task Buy milk is stored')
        status = {e['to']: e['verification']['status'] for e in graph['edges'] if e['type'] == 'verifies'}
        self.assertEqual(status[effect], 'verified')
        (self.root / 'server.js').write_text(SERVER.replace('created(res)', 'created(res, 1)'))
        for full in (False, True):
            graph, _ = ct_graph.build(self.root, full=full)
            status = {e['to']: e['verification']['status'] for e in graph['edges'] if e['type'] == 'verifies'}
            self.assertEqual(status['flow:F1'], 'stale')
            self.assertEqual(status[effect], 'stale')
            self.assertEqual(status['case:S1-C1'], 'stale')
            calls = next(e for e in graph['edges'] if e['id'] == ct_graph.edge_id('flow:F1', 'calls', 'api:POST /api/tasks'))
            self.assertFalse(calls['observation']['fresh'])
        graph, info = ct_graph.ensure(self.root)
        self.assertNotIn('verified', {e['verification']['status'] for e in graph['edges'] if e['to'] == 'flow:F1'})

    def test_an_imported_session_is_observation_only(self):
        """Negative control: an imported recording never becomes verification, even if the graph is edited."""
        har = self.root / 'session.har'
        har.write_text(json.dumps({'log': {'version': '1.2', 'entries': [
            {'request': {'method': 'POST', 'url': 'http://localhost:3000/api/tasks', 'headers': []},
             'response': {'status': 500, 'headers': [], 'content': {'mimeType': 'application/json'}}},
            {'request': {'method': 'GET', 'url': 'http://localhost:3000/api/reports/42', 'headers': []},
             'response': {'status': 200, 'headers': [], 'content': {'mimeType': 'application/json'}}}]}}))
        out = call(self.root, sys.executable, ROOT / 'scripts/ct-import-session.py', '--project', self.root, har, '--json')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        graph, _ = ct_graph.build(self.root)
        imports = [n for n in graph['nodes'] if n['id'].startswith('ev:import:')]
        self.assertEqual(len(imports), 1)
        nid = imports[0]['id']
        edges = [e for e in graph['edges'] if e['from'] == nid]
        self.assertEqual({e['to'] for e in edges}, {'api:POST /api/tasks', 'api:GET /api/reports/:id'})
        for e in edges:
            self.assertEqual(e['observation']['source'], 'import')
            self.assertEqual(e['verification']['status'], 'unverified')
            self.assertEqual(e['discovery']['confidence'], 'low')
        undeclared = next(n for n in graph['nodes'] if n['id'] == 'api:GET /api/reports/:id')
        self.assertFalse(undeclared['attrs']['declared'])
        # Forge proof on the import's edges: the load resets it, the import backs nothing.
        path = self.root / ct_graph.GRAPH_FILE
        data = json.loads(path.read_text())
        for e in data['edges']:
            if e['from'] == nid:
                e['verification'] = {'status': 'verified', 'ref': 'import', 'revision': None, 'env': None, 'persona': None}
        data['content_sha256'] = ct_graph.content_sha256({'nodes': data['nodes'], 'edges': data['edges']})
        path.write_text(json.dumps(data))
        loaded, _ = ct_graph.load(self.root)
        self.assertEqual({e['verification']['status'] for e in loaded['edges'] if e['from'] == nid}, {'unverified'})
        # A new import makes the stored graph out of date.
        self.assertEqual(ct_graph.staleness(self.root, graph), [])
        (self.root / '.clickthrough/imports' / nid[len('ev:import:'):] / 'import.json').write_text(
            json.dumps({**json.loads((self.root / '.clickthrough/imports' / nid[len('ev:import:'):] / 'import.json').read_text()),
                        'requests': 3}))
        self.assertIn('imported sessions or review records changed', ct_graph.staleness(self.root, graph))

    def test_review_findings_are_referenced_not_copied(self):
        import ct_core
        statement = 'F1 saves nothing for ' + EMAIL
        record = {'version': 2, 'review_id': 'evidence-1', 'kind': 'evidence', 'run_id': self.run_id,
                  'packet': {'product': {}}, 'reviewer': {},
                  'findings': [{'id': 'R1', 'target': 'F1', 'kind': 'wrong', 'severity': 'high', 'statement': statement,
                                'state': 'open', 'history': [{'state': 'open'}]},
                               {'id': 'R2', 'target': 'F3', 'kind': 'wrong', 'severity': 'low', 'statement': 'x',
                                'state': 'resolved', 'history': [{'state': 'resolved', 'change': 'fixed'}]}]}
        record['record_sha256'] = ct_core.review_record_hash(record)
        folder = self.root / '.clickthrough/runs' / self.run_id / 'reviews'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'evidence-1.json').write_text(json.dumps(record))
        graph, _ = ct_graph.build(self.root)
        node = next(n for n in graph['nodes'] if n['id'] == 'ev:review:evidence-1')
        self.assertEqual((node['attrs']['open'], node['attrs']['intact'], node['attrs']['findings']), ({'high': 1}, True, 2))
        links = [e for e in graph['edges'] if e['to'] == 'ev:review:evidence-1']
        self.assertEqual([(e['from'], e['type'], e['attrs']['open_findings']) for e in links], [('flow:F1', 'affected_by', 1)])
        self.assertNotIn(statement, (self.root / ct_graph.GRAPH_FILE).read_text())
        self.assertNotIn(EMAIL, (self.root / ct_graph.GRAPH_FILE).read_text())

    def test_an_edited_capture_is_not_read(self):
        har = next((self.root / '.clickthrough/runs' / self.run_id).rglob('network.har'))
        registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        f1 = next(f for f in registry['flows'] if f['id'] == 'F1')
        if not str(har).endswith(str(Path(f1['last_run']['result']).parent / 'network.har')):
            har = self.root / Path(f1['last_run']['result']).parent / 'network.har'
        data = json.loads(har.read_text())
        data['log']['entries'].append({'request': {'method': 'PATCH', 'url': 'http://localhost:3000/api/admin', 'headers': []},
                                       'response': {'status': 200, 'headers': [], 'content': {}}})
        har.write_text(json.dumps(data))
        graph, _ = ct_graph.build(self.root)
        self.assertNotIn('api:PATCH /api/admin', {n['id'] for n in graph['nodes']})
        ev = next(e['from'] for e in graph['edges'] if e['type'] == 'verifies' and e['to'] == 'flow:F1')
        node = next(n for n in graph['nodes'] if n['id'] == ev)
        self.assertTrue(any('capture changed' in p for p in node['attrs']['problems']))


class ImpactWithCapturesTest(unittest.TestCase):
    """A journey's own capture narrows the journeys a route change reaches through a shared screen, and only
    while it can stand for what the journey sends now. Missing information never narrows."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        run_project(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def change(self, name, old, new):
        path = self.root / name
        original = path.read_text()
        path.write_text(original.replace(old, new, 1))
        self.addCleanup(path.write_text, original)

    def test_a_route_change_selects_only_the_journeys_whose_capture_sends_it(self):
        self.change('server.js', 'return gone(res);', 'return gone(res, 204);')
        graph, _ = ct_graph.ensure(self.root)
        result = ct_graph.impact(self.root, graph, files=['server.js'])
        self.assertEqual(result['attribution'], {'server.js': 'route-span'})
        self.assertEqual(result['graph_selection'], ['F3'])  # its capture shows DELETE /api/tasks/7
        self.assertEqual(sorted(result['excluded_by_capture']), ['F1', 'F2'])
        # Never narrower than ct-affected: what it selects stays.
        self.assertTrue(set(result['from_ct_affected']) <= set(result['flows_to_run']))
        self.assertIn('F3', result['flows_to_run'])

    def test_without_a_usable_capture_every_journey_on_the_screen_is_kept(self):
        """Negative control: when the client changed, a capture cannot show what the journey sends now."""
        self.change('server.js', 'return gone(res);', 'return gone(res, 204);')
        self.change('public/list.html', "api('GET', '/api/tasks');", "api('GET', '/api/tasks?all=1');")
        graph, _ = ct_graph.ensure(self.root)
        result = ct_graph.impact(self.root, graph, files=['server.js', 'public/list.html'])
        self.assertEqual(result['graph_selection'], ['F1', 'F2', 'F3'])
        self.assertEqual(result['excluded_by_capture'], {})


if __name__ == '__main__':
    unittest.main()
