"""Tests for scripts/ct_graph.py and ct-graph.py: identity, storage, provenance, validation and queries."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ct_graph  # noqa: E402

CLI = ROOT / 'scripts' / 'ct-graph.py'
ENV = dict(os.environ, GIT_AUTHOR_NAME='Test Fixture', GIT_AUTHOR_EMAIL='fixture@example.com',
           GIT_COMMITTER_NAME='Test Fixture', GIT_COMMITTER_EMAIL='fixture@example.com')

SERVER = """const http = require('http');
function handle(req, res) {
  const p = req.url;
  if (req.method === 'GET' && p === '/api/tasks') {
    return list(res);
  }
  if (req.method === 'POST' && p === '/api/tasks') {
    db.prepare('INSERT INTO tasks (title) VALUES (?)').run('x');
    return created(res);
  }
  if (req.method === 'DELETE' && (m = p.match(/^\\/api\\/tasks\\/(\\d+)$/))) {
    db.prepare('DELETE FROM tasks WHERE id = ?').run(m[1]);
    sendMail('removed');
    return gone(res);
  }
}
http.createServer(handle).listen(process.env.PORT);
"""
LIST_PAGE = """<html><body><a href="new.html">New</a>
<script>
api('GET', '/api/tasks');
api('DELETE', `/api/tasks/${id}`);
</script></body></html>
"""
NEW_PAGE = """<html><body><a href="/list.html">Back</a>
<script>
api('POST', '/api/tasks', { title });
fetch('/api/unknown-thing');
</script></body></html>
"""
REGISTRY = {
    'version': 2, 'product': {'name': 'Fixture', 'purpose': 'tasks'},
    'personas': [{'id': 'P1', 'name': 'Owner', 'auth': 'owner@example.test / ' + 'hunter' + '2-pass'}],
    'surfaces': [
        {'id': 'S1', 'type': 'page', 'name': 'Task list', 'location': '/list.html'},
        {'id': 'S2', 'type': 'page', 'name': 'New task', 'location': '/new.html'},
        {'id': 'S3', 'type': 'endpoint', 'name': 'Create', 'location': 'POST /api/tasks'},
        {'id': 'S4', 'type': 'menu', 'name': 'Sidebar', 'location': 'sidebar'},
    ],
    'goals': [{'id': 'G1', 'title': 'Manage tasks'}],
    'flows': [
        {'id': 'F1', 'goal': 'G1', 'title': 'Create a task', 'persona': 'P1', 'priority': 'P0',
         'surfaces': ['S2', 'S3'], 'test_file': 'clickthrough-tests/F1.py', 'status': 'untested'},
        {'id': 'F2', 'goal': 'G1', 'title': 'See tasks', 'persona': 'P1', 'priority': 'P1',
         'surfaces': ['S1'], 'test_file': 'clickthrough-tests/F2.py', 'status': 'untested'},
    ],
}
FILES = {
    'server.js': SERVER,
    'public/list.html': LIST_PAGE,
    'public/new.html': NEW_PAGE,
    'lib.js': 'module.exports = { add: (a, b) => a + b };\n',
    'clickthrough-tests/F1.py': '# F1\n',
    'clickthrough-tests/F2.py': '# F2\n',
}


def make_project(root, files=FILES, registry=REGISTRY, git=True):
    root = Path(root)
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    if registry is not None:
        (root / '.clickthrough').mkdir(exist_ok=True)
        (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))
    if git:
        for args in (['init', '-q'], ['add', '-A'], ['-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'base']):
            subprocess.run(['git', *args], cwd=root, env=ENV, check=True, capture_output=True)
    return root


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = make_project(tmp.name)

    def build(self, **kw):
        return ct_graph.build(self.root, **kw)

    def cli(self, *args):
        out = subprocess.run([sys.executable, str(CLI), '--project', str(self.root), *args], capture_output=True, text=True)
        return out.returncode, json.loads(out.stdout) if out.stdout.strip() else out.stderr


class IdentityTest(unittest.TestCase):
    def test_route_normalization(self):
        cases = {
            '/orders/123': '/orders/:id', '/orders/456/': '/orders/:id', '/orders/:orderId': '/orders/:id',
            '/orders/{id}': '/orders/:id', '/orders/<int:id>': '/orders/:id', '/orders/[id]': '/orders/:id',
            '/api/tickets/(d+)$': '/api/tickets/:id', '/api/invites/([a-f0-9]+)$': '/api/invites/:id',
            '^/api/x/(\\d+)/y$': '/api/x/:id/y', '/o/3f2504e0-4f89-11d3-9a0c-0305e82c3301': '/o/:id',
            '/a//b?x=1#f': '/a/b', '/': '/', '/orders/bulk': '/orders/bulk', 'query listTasks': 'query listTasks',
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(ct_graph.normalize_route(raw), want)
        self.assertEqual(ct_graph.api_id('get', '/orders/7'), ct_graph.api_id('GET', '/orders/:id'))
        self.assertNotEqual(ct_graph.api_id('GET', '/orders/:id'), ct_graph.api_id('DELETE', '/orders/:id'))
        self.assertNotEqual(ct_graph.api_id('GET', '/orders/:id'), ct_graph.api_id('GET', '/orders/bulk'))
        self.assertEqual(ct_graph.screen_id('/index.html'), 'screen:/')
        self.assertEqual(ct_graph.screen_id('/docs/index.html'), 'screen:/docs')

    def test_merging_the_same_fact_keeps_one_node_and_both_sources(self):
        g = ct_graph.Graph()
        g.node('api:GET /x', 'api', prov={'source': 'inventory', 'ref': 'a.js:1'})
        g.node('api:GET /x', 'api', prov={'source': 'inventory', 'ref': 'b.js:9'})
        g.node('api:GET /x', 'api', prov={'source': 'inventory', 'ref': 'a.js:1'})
        g.edge('screen:/', 'calls', 'api:GET /x', confidence='low')
        g.edge('screen:/', 'calls', 'api:GET /x', confidence='medium')
        g.edge('screen:/', 'calls', 'api:GET /x', confidence='low')
        self.assertEqual(len(g.nodes['api:GET /x']['prov']), 2)
        self.assertEqual(len(g.edges), 1)
        self.assertEqual(next(iter(g.edges.values()))['discovery']['confidence'], 'medium')
        with self.assertRaises(ValueError):
            g.node('x', 'not-a-type')
        with self.assertRaises(ValueError):
            g.edge('a', 'not-an-edge', 'b')

    def test_dimensions_are_separate_fields(self):
        g = ct_graph.Graph()
        e = g.edge('ev:receipt:r/1', 'verifies', 'flow:F1', confidence='high',
                   observation={'status': 'observed', 'ref': 'x', 'revision': 'y'})
        self.assertEqual(set(e), {'id', 'from', 'type', 'to', 'attrs', 'prov', 'discovery', 'observation', 'verification'})
        self.assertEqual((e['discovery']['confidence'], e['observation']['status'], e['verification']['status']),
                         ('high', 'observed', 'unverified'))


class BuildTest(Base):
    def test_construction_from_inventory_client_calls_and_registry(self):
        graph, stats = self.build()
        idx = ct_graph.Index(graph)
        for nid in ('api:GET /api/tasks', 'api:POST /api/tasks', 'api:DELETE /api/tasks/:id', 'screen:/list.html',
                    'screen:/new.html', 'action:/new.html#POST /api/tasks', 'action:/list.html#DELETE /api/tasks/:id',
                    'flow:F1', 'flow:F2', 'goal:G1', 'surface:S3', 'state:persona:P1', 'data:table:tasks',
                    'service:email', 'config:env:PORT', 'file:server.js'):
            self.assertIsNotNone(idx.node(nid), nid)
        edges = idx.edges
        edges = set(edges)
        self.assertIn('action:/new.html#POST /api/tasks|calls|api:POST /api/tasks', edges)
        self.assertIn('screen:/list.html|calls|api:GET /api/tasks', edges)
        self.assertIn('screen:/list.html|navigates_to|screen:/new.html', edges)
        self.assertIn('screen:/new.html|navigates_to|screen:/list.html', edges)  # a cycle
        self.assertIn('surface:S3|located_at|api:POST /api/tasks', edges)
        self.assertIn('flow:F1|performs|action:/new.html#POST /api/tasks', edges)
        self.assertIn('flow:F1|requires|state:persona:P1', edges)
        self.assertIn('api:DELETE /api/tasks/:id|deletes|data:table:tasks', edges)
        self.assertEqual(idx.edges['api:DELETE /api/tasks/:id|deletes|data:table:tasks']['discovery']['confidence'], 'low')
        self.assertNotIn('surface:S3|located_at|api:GET /api/tasks', edges)  # the method in a location is kept
        # A call to a route the scan did not find is kept, marked undeclared, low confidence.
        unknown = idx.node('api:GET /api/unknown-thing')
        self.assertFalse(unknown['attrs']['declared'])
        self.assertEqual(idx.edges['screen:/new.html|calls|api:GET /api/unknown-thing']['discovery']['confidence'], 'low')
        # An unresolvable location is recorded as such, never guessed.
        self.assertFalse(idx.node('surface:S4')['attrs']['location_resolved'])
        self.assertEqual(stats['nodes'], len(graph['nodes']))
        for e in graph['edges']:  # nothing is proof without a receipt
            self.assertEqual(e['verification']['status'], 'unverified', e['id'])

    def test_output_is_deterministic_and_ids_survive_moved_lines(self):
        first, _ = self.build(full=True)
        text = (self.root / ct_graph.GRAPH_FILE).read_bytes()
        again, _ = self.build(full=True)
        self.assertEqual((self.root / ct_graph.GRAPH_FILE).read_bytes(), text)
        self.assertEqual(first['content_sha256'], again['content_sha256'])
        (self.root / 'server.js').write_text('\n\n// moved\n' + SERVER)
        moved, _ = self.build()
        self.assertEqual({n['id'] for n in moved['nodes']}, {n['id'] for n in first['nodes']})
        self.assertEqual({e['id'] for e in moved['edges']}, {e['id'] for e in first['edges']})

    def test_multiple_callers_and_multiple_effects(self):
        files = dict(FILES)
        files['public/other.html'] = "<script>api('POST', '/api/tasks', {});</script>\n"
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        root = make_project(tmp, files)
        graph, _ = ct_graph.build(root)
        idx = ct_graph.Index(graph)
        callers = {e['from'] for e in idx.edges_of('api:POST /api/tasks', 'in', {'calls'})}
        self.assertEqual(callers, {'action:/new.html#POST /api/tasks', 'action:/other.html#POST /api/tasks'})
        effects = {(e['type'], e['to']) for e in idx.edges_of('api:DELETE /api/tasks/:id', 'out')}
        self.assertTrue({('deletes', 'data:table:tasks'), ('triggers', 'service:email')} <= effects, effects)

    def test_missing_registry_still_builds_the_code_layers(self):
        (self.root / '.clickthrough/flows.yaml').unlink()
        graph, _ = self.build()
        types = {n['type'] for n in graph['nodes']}
        self.assertIn('api', types)
        self.assertNotIn('flow', types)

    def test_no_raw_secret_or_personal_value_reaches_the_graph(self):
        token = 'sk_live_' + 'Zx9' * 8
        password = 'hunter' + '2-pass'
        email = 'owner@' + 'example.test'
        files = dict(FILES)
        files['crontab'] = '0 * * * * curl -H "Authorization: Bearer ' + token + '" https://x.test/run\n'
        files['public/key.html'] = "<script>api('GET', '/api/keys/" + token + "');</script>\n"
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        root = make_project(tmp, files)
        (root / '.clickthrough/requirements.yaml').write_text(yaml.safe_dump({'version': 1, 'requirements': [
            {'id': 'RQ001', 'source': 'PRD.md', 'quote': 'Mail ' + email + ' must work', 'quote_sha256': '0' * 64, 'links': ['F1']}]}))
        ct_graph.build(root)
        text = (root / ct_graph.GRAPH_FILE).read_text()
        for value in (token, password, email, 'Mail '):
            self.assertNotIn(value, text)
        self.assertIn('req:RQ001|covered_by|flow:F1', text)


class StorageTest(Base):
    def test_corrupt_partial_and_incompatible_files_are_ignored_and_rebuilt(self):
        good, _ = self.build()
        path = self.root / ct_graph.GRAPH_FILE
        text = path.read_text()
        for label, broken in (('garbage', 'not json{'), ('partial', text[:len(text) // 2]), ('empty', ''),
                              ('schema', json.dumps(dict(json.loads(text), schema=99))),
                              ('list', '[]')):
            with self.subTest(label):
                path.write_text(broken)
                graph, problems = ct_graph.load(self.root)
                self.assertIsNone(graph)
                self.assertTrue(problems)
                rebuilt, info = ct_graph.ensure(self.root)
                self.assertTrue(info['rebuilt'])
                self.assertEqual(rebuilt['content_sha256'], good['content_sha256'])

    def test_edited_content_is_detected(self):
        self.build()
        path = self.root / ct_graph.GRAPH_FILE
        data = json.loads(path.read_text())
        data['nodes'][0]['label'] = 'edited'
        path.write_text(json.dumps(data))
        graph, problems = ct_graph.load(self.root)
        self.assertIsNone(graph)
        self.assertIn('content_sha256', problems[0])

    def test_validation_drops_dangling_and_unknown_items(self):
        graph, _ = self.build()
        data = json.loads(json.dumps(graph))
        data['edges'].append({'id': 'x', 'from': 'api:GET /api/tasks', 'type': 'calls', 'to': 'nowhere:1'})
        data['edges'].append({'id': 'y', 'from': 'api:GET /api/tasks', 'type': 'teleports', 'to': 'flow:F1'})
        data['nodes'].append({'id': 'z', 'type': 'spaceship'})
        data['content_sha256'] = ct_graph.content_sha256({'nodes': data['nodes'], 'edges': data['edges']})
        clean, problems = ct_graph.validate(data, {})
        self.assertEqual(len(clean['edges']), len(graph['edges']))
        self.assertEqual(len(clean['nodes']), len(graph['nodes']))
        self.assertEqual(len(problems), 3, problems)

    def test_staleness_follows_the_inputs(self):
        graph, _ = self.build()
        self.assertEqual(ct_graph.staleness(self.root, graph), [])
        (self.root / 'lib.js').write_text('module.exports = {};\n')
        self.assertIn('product files changed', ct_graph.staleness(self.root, graph))
        registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        registry['flows'][0]['title'] = 'Renamed'
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
        self.assertIn('flows.yaml changed', ct_graph.staleness(self.root, graph))
        graph, info = ct_graph.ensure(self.root)
        self.assertTrue(info['rebuilt'])
        self.assertEqual(ct_graph.staleness(self.root, graph), [])

    def test_concurrent_builds_leave_one_valid_graph(self):
        procs = [subprocess.Popen([sys.executable, str(CLI), '--project', str(self.root), 'build'],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(4)]
        for p in procs:
            out, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, err)
        graph, problems = ct_graph.load(self.root)
        self.assertIsNotNone(graph, problems)
        self.assertEqual(problems, [])
        leftovers = [p.name for p in (self.root / '.clickthrough').iterdir() if p.name.startswith('.ct-')]
        self.assertEqual(leftovers, [])

    def test_cache_folder_is_git_ignored_and_graph_is_outside_the_product_fingerprint(self):
        import ct_core
        before = ct_core.identity(self.root)['product_sha256']
        self.build()
        self.assertEqual(ct_core.identity(self.root)['product_sha256'], before)
        status = subprocess.run(['git', 'status', '--porcelain', '--untracked-files=all'], cwd=self.root,
                                capture_output=True, text=True).stdout
        self.assertNotIn('graph', status)


class QueryTest(Base):
    def test_neighbors_reachability_and_cycles_terminate(self):
        graph, _ = self.build()
        idx = ct_graph.Index(graph)
        reach = idx.reachable('screen:/list.html')
        self.assertIn('screen:/new.html', reach)
        self.assertIn('api:POST /api/tasks', reach)
        found = idx.neighbors('api:POST /api/tasks', 'in', depth=3, limit=5)
        self.assertLessEqual(len(found), 5)
        self.assertEqual(len({n for n, _, _ in found}), len(found))

    def test_path_respects_required_states(self):
        g = ct_graph.Graph()
        for nid in ('screen:/', 'screen:/login', 'screen:/admin', 'screen:/shop'):
            g.node(nid, 'screen')
        g.node('state:logged_in', 'state')
        g.node('action:/login#POST /api/login', 'action')
        g.edge('screen:/', 'navigates_to', 'screen:/admin')
        g.edge('screen:/', 'navigates_to', 'screen:/login')
        g.edge('screen:/login', 'contains', 'action:/login#POST /api/login')
        g.edge('action:/login#POST /api/login', 'changes_state', 'state:logged_in')
        g.edge('state:logged_in', 'navigates_to', 'screen:/admin')
        g.edge('screen:/admin', 'requires', 'state:logged_in')
        g.edge('screen:/admin', 'navigates_to', 'screen:/shop')
        g.edge('screen:/shop', 'navigates_to', 'screen:/')  # a cycle
        idx = ct_graph.Index(g.to_dict())
        chain = idx.path('screen:/', 'screen:/admin')
        self.assertEqual([e.split('|')[1] for e in chain], ['navigates_to', 'contains', 'changes_state', 'navigates_to'])
        given = idx.path('screen:/', 'screen:/admin', given=['state:logged_in'])
        self.assertEqual(given, ['screen:/|navigates_to|screen:/admin'])
        self.assertIsNone(idx.path('screen:/shop', 'screen:/nowhere'))

    def test_gaps(self):
        self.build()
        code, out = self.cli('gaps')
        self.assertEqual(code, 0, out)
        self.assertIn('api:GET /api/unknown-thing', out['apis_called_but_not_found_by_scanner'])
        self.assertIn('api:DELETE /api/tasks/:id', out['not_reached_by_any_flow'])
        self.assertNotIn('api:POST /api/tasks', out['not_reached_by_any_flow'])

    def test_cli_show_and_errors(self):
        code, out = self.cli('show', 'api:POST /api/tasks')
        self.assertEqual(code, 0, out)
        self.assertTrue(out['rebuilt'])
        self.assertEqual(out['node']['type'], 'api')
        code, out = self.cli('show', 'api:GET /nope')
        self.assertEqual(code, 1)
        code, out = self.cli('neighbors', 'flow:F1', '--direction', 'out', '--type', 'performs')
        self.assertEqual([n['id'] for n in out['neighbors']], ['action:/new.html#POST /api/tasks'])
        code, out = self.cli('status')
        self.assertEqual((code, out['valid'], out['stale_reasons']), (0, True, []))

    def test_large_generated_fixture_stays_within_bounds(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        files = {}
        for f in range(100):
            rows = ['const express = require("express");', 'const app = express();']
            rows += ['app.get("/r%d/item%d/:id", (req, res) => res.send("ok"));' % (f, r) for r in range(20)]
            files['src/routes%03d.js' % f] = '\n'.join(rows) + '\n'
        for p in range(200):
            files['public/p%03d.html' % p] = "<a href='p%03d.html'>n</a><script>api('POST', '/r%d/item%d/7');</script>\n" % (
                (p + 1) % 200, p % 100, p % 20)
        root = make_project(tmp, files, registry=None)
        start = time.monotonic()
        graph, cold = ct_graph.build(root)
        cold_s = time.monotonic() - start
        self.assertEqual(sum(1 for n in graph['nodes'] if n['type'] == 'api' and n['attrs']['declared']), 2000)
        start = time.monotonic()
        _, warm = ct_graph.build(root)
        warm_s = time.monotonic() - start
        self.assertEqual(warm['files_analyzed'], 0)
        (root / 'src/routes000.js').write_text(files['src/routes000.js'] + 'app.post("/extra", (q, s) => 1);\n')
        _, one = ct_graph.build(root)
        self.assertEqual((one['files_analyzed'], one['nodes_added']), (1, 1))
        idx = ct_graph.Index(graph)
        start = time.monotonic()
        for _ in range(100):
            idx.neighbors('api:GET /r5/item5/:id', 'in', depth=3)
        query_s = (time.monotonic() - start) / 100
        self.assertLess(cold_s, 120)
        self.assertLess(warm_s, cold_s)
        self.assertLess(query_s, 0.5)


class ProofTest(unittest.TestCase):
    """Verification comes only from receipts the gate accepts, recomputed on every load."""

    @classmethod
    def setUpClass(cls):
        import test_ct_lifecycle
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        helper = test_ct_lifecycle.LifecycleTest('test_all_install_modes_preserve_user_content')
        cls.ct, cls.runner, cls.run_id = helper.ready_project(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def verifies(self, graph):
        return {e['id']: e for e in graph['edges'] if e['type'] == 'verifies' and e['to'].startswith('flow:')}

    def test_a_verified_receipt_verifies_its_flow_and_a_hand_edit_cannot_add_proof(self):
        graph, _ = ct_graph.build(self.root)
        edges = self.verifies(graph)
        self.assertEqual(len(edges), 1)
        edge = next(iter(edges.values()))
        self.assertEqual(edge['to'], 'flow:F1')
        self.assertEqual(edge['verification']['status'], 'verified')
        self.assertEqual(edge['observation']['status'], 'observed')
        self.assertEqual(edge['verification']['env'], 'local')
        # Forge proof on another edge and on the receipt edge, with a matching hash.
        path = self.root / ct_graph.GRAPH_FILE
        data = json.loads(path.read_text())
        other = next(e for e in data['edges'] if e['type'] != 'verifies')
        other['verification'] = {'status': 'verified', 'ref': 'forged', 'revision': 'x', 'env': 'local', 'persona': None}
        data['content_sha256'] = ct_graph.content_sha256({'nodes': data['nodes'], 'edges': data['edges']})
        path.write_text(json.dumps(data))
        loaded, problems = ct_graph.load(self.root)
        self.assertIsNotNone(loaded)
        self.assertEqual({e['id']: e for e in loaded['edges']}[other['id']]['verification']['status'], 'unverified')
        self.assertTrue(any('not backed' in p for p in problems), problems)

    def test_a_stale_receipt_cannot_become_fresh_by_rebuilding(self):
        value = self.root / 'value.txt'
        original = value.read_text()
        try:
            value.write_text('changed product')
            graph, _ = ct_graph.build(self.root)
            edge = next(iter(self.verifies(graph).values()))
            self.assertEqual(edge['verification']['status'], 'stale')
            again, _ = ct_graph.build(self.root, full=True)
            self.assertEqual(next(iter(self.verifies(again).values()))['verification']['status'], 'stale')
            # And a stored claim of verified for it is replaced by what the receipt says now.
            path = self.root / ct_graph.GRAPH_FILE
            data = json.loads(path.read_text())
            for e in data['edges']:
                if e['type'] == 'verifies':
                    e['verification']['status'] = 'verified'
            data['content_sha256'] = ct_graph.content_sha256({'nodes': data['nodes'], 'edges': data['edges']})
            path.write_text(json.dumps(data))
            loaded, _ = ct_graph.load(self.root)
            self.assertEqual(next(iter(self.verifies(loaded).values()))['verification']['status'], 'stale')
        finally:
            value.write_text(original)

    def test_graph_and_cache_do_not_change_the_gate(self):
        ct_graph.build(self.root)
        out = subprocess.run([sys.executable, str(self.ct / 'bin/ct-check.py'), '--json', '--require-ready'],
                             cwd=self.root, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual(json.loads(out.stdout)['verdict'], 'READY')

    def test_installed_copy_runs(self):
        out = subprocess.run([sys.executable, str(self.ct / 'bin/ct-graph.py'), 'build'], cwd=self.root,
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('stats', json.loads(out.stdout))


if __name__ == '__main__':
    unittest.main()
