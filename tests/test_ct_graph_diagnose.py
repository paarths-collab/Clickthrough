"""Failure diagnosis over the product graph (v2.2 stage 5, ct_graph_diagnose.py and `ask diagnose`): first confirmed
failure, classification with evidence, shared causes grouped once, the owner's fake-success example, history
(flaky, regression), and insufficient evidence answered as unknown, never guessed.

The fixture is a checkout app run with the real runner (ct.py run, runner probes). Its one test file fakes the
browser by CT_FLOW_ID and reads markers in server.js, so a product change changes the outcome."""
import json
import os
from pathlib import Path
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
import ct_graph_query as q  # noqa: E402
from test_ct_graph_evidence import ENV, call, git  # noqa: E402

SECRET = 'sk_live_' + 'Qw7' * 9
EMAIL = 'pat' + '@' + 'shopper.test'
ROUTES = [('GET', '/api/cart'), ('POST', '/api/orders'), ('GET', '/api/profile'), ('GET', '/api/suggest'),
          ('GET', '/api/search'), ('GET', '/api/export'), ('GET', '/api/tags'), ('POST', '/api/archive'),
          ('GET', '/api/items/:id'), ('POST', '/api/notes'), ('GET', '/api/dash')]


def server(bugs=('orders',)):
    lines = ["const express = require('express');", 'const app = express();']
    for method, path in ROUTES:
        lines.append("app.%s('%s', (req, res) => {" % (method.lower(), path))
        name = path.rsplit('/', 1)[-1] if ':' not in path else 'items'
        if name in bugs:
            lines.append('  /* BUG: %s */' % name)
        lines.append('  res.json({ ok: true });')
        lines.append('});')
    lines.append('app.listen(3000);')
    return '\n'.join(lines) + '\n'


PAGES = {
    'cart': "api('GET', '/api/cart');\napi('POST', '/api/orders', { items });",
    'orders': "api('POST', '/api/orders', { again: true });",
    'profile': "api('GET', '/api/profile');",
    'search': "api('GET', '/api/suggest');\napi('GET', '/api/search');",
    'export': "api('GET', '/api/export');",
    'tags': "api('GET', '/api/tags');",
    'archive': "api('POST', '/api/archive', { id });",
    'items': "api('GET', `/api/items/${id}`);",
    'notes': "api('POST', '/api/notes', { text });",
    'dash': "api('GET', '/api/dash');",
}

TEST = r'''
import json, os, time
from pathlib import Path
flow = os.environ['CT_FLOW_ID']
SECRET, EMAIL = %r, %r
code = Path('server.js').read_text()
def entry(method, path, status, kind):
    return {'pageref': 'page_1', '_resourceType': kind, 'startedDateTime': '2026-12-18T10:00:00Z',
            'request': {'method': method, 'url': 'http://localhost:3000' + path,
                        'headers': [{'name': 'Authorization', 'value': 'Bearer ' + SECRET}],
                        'postData': {'mimeType': 'application/json', 'text': json.dumps({'email': EMAIL})}},
            'response': {'status': status, 'headers': [], 'content': {'text': 'Order placed for ' + EMAIL}}}
def page(name):
    return entry('GET', '/%%s.html' %% name, 200, 'document')
def check(ok, case=None):
    item = {'expected': 'Order placed is shown to ' + EMAIL, 'observed': 'Order placed' if ok else 'Error ' + SECRET,
            'passed': ok}
    if case:
        item['case_ids'] = [case]
    return [item]
Path('data').mkdir(exist_ok=True)
entries, checks = [], check(True)
if flow in ('F4', 'F7'):
    broken = '/* BUG: orders */' in code
    entries = [page('cart' if flow == 'F4' else 'orders')] + ([entry('GET', '/api/cart', 200, 'fetch')] if flow == 'F4' else [])
    entries.append(entry('POST', '/api/orders', 500 if broken else 201, 'fetch'))
    if not broken:
        Path('data/orders.txt').write_text('order-1')
    # F4 is the owner's example: the page says "Order placed" whatever the API answered.
    checks = check(True, 'S1-C1') if flow == 'F4' else check(not broken, 'S2-C1')
elif flow == 'F5':
    entries, checks = [page('profile'), entry('GET', '/api/profile', 401, 'fetch')], check(False)
elif flow == 'F6':
    entries = [page('search'), entry('GET', '/api/suggest', 200, 'fetch'), entry('GET', '/api/search', 0, 'fetch')]
    checks = check(False)
elif flow == 'F8':
    time.sleep(4)
elif flow == 'F9':
    counter = Path('data/f9')
    n = int(counter.read_text()) if counter.exists() else 0
    counter.write_text(str(n + 1))
    entries, checks = [page('tags'), entry('GET', '/api/tags', 200, 'fetch')], check(n %% 2 == 0)
elif flow == 'F10':
    broken = '/* BUG: archive */' in code
    entries = [page('archive'), entry('POST', '/api/archive', 500 if broken else 200, 'fetch')]
    checks = check(not broken)
elif flow == 'F11':
    entries, checks = None, check(False)
elif flow == 'F12':
    entries = [page('items'), entry('GET', '/api/items/7', 200, 'fetch')]
    Path('data/items.txt').write_text('item-7')
    checks = check(False)
elif flow == 'F13':
    entries, checks = [page('items'), entry('GET', '/api/items/7', 404, 'fetch')], check(False)
elif flow == 'F14':
    entries, checks = [entry('GET', '/dash.html', 0, 'document'), entry('GET', '/api/dash', 0, 'fetch')], check(False)
if entries is not None:
    har = {'log': {'version': '1.2', 'pages': [{'id': 'page_1', 'title': 'Shop ' + EMAIL}], 'entries': entries}}
    (Path(os.environ['CT_EVIDENCE_DIR']) / 'network.har').write_text(json.dumps(har))
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps(checks))
''' % (SECRET, EMAIL)

ORDER_PROBE = {'id': 'order_saved', 'kind': 'file', 'path': 'data/orders.txt', 'contains': 'order-1',
               'backs': 'the order is stored'}
ITEM_PROBE = {'id': 'item_seen', 'kind': 'file', 'path': 'data/items.txt', 'contains': 'item-7', 'backs': 'item 7 is shown'}


def flow(fid, surface, priority='P1', persona='P1', **extra):
    out = {'id': fid, 'goal': 'G1', 'persona': persona, 'priority': priority, 'variant': 'normal', 'status': 'untested',
           'start': '%s page' % surface, 'surfaces': ['S_' + surface], 'steps': [{'do': 'use the page', 'see': 'it works'}],
           'test_file': 'clickthrough-tests/flow.py'}
    out.update(extra)
    return out


FLOWS = [
    flow('F4', 'cart', 'P0', title='Checkout', persisted=['the order is stored'], probes=[ORDER_PROBE]),
    flow('F7', 'orders', failure_class='SOFTWARE_BUG'),
    flow('F5', 'profile'), flow('F6', 'search', persona='P2', start='search page, logged out'),
    flow('F8', 'export'), flow('F9', 'tags'), flow('F10', 'archive'), flow('F11', 'notes'),
    flow('F12', 'items', persisted=['item 7 is shown'], probes=[ITEM_PROBE]),
    flow('F13', 'items', preconditions='data reset to seed'), flow('F14', 'dash'),
]
REGISTRY = {
    'version': 2, 'product': {'purpose': 'Sell things', 'intent_sources': ['README.md']},
    'run': {'boot': 'none', 'base_url': 'local-files'},
    'personas': [{'id': 'P1', 'name': 'Shopper', 'auth': EMAIL + ' / ' + 'hunter' + '2-pass'},
                 {'id': 'P2', 'name': 'Visitor', 'auth': 'none (logged out)'}],
    'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
    'surfaces': [{'id': 'S_' + name, 'type': 'page', 'source': 'both', 'location': '/%s.html' % name} for name in PAGES],
    'goals': [{'id': 'G1'}],
    'flows': FLOWS,
}
REGISTRY['surfaces'][0]['cases'] = '.clickthrough/cases/S_cart.yaml'
REGISTRY['surfaces'][1]['cases'] = '.clickthrough/cases/S_orders.yaml'
CARDS = {'S_cart': {'id': 'S_cart', 'cases': [{'id': 'S1-C1', 'flow': 'F4', 'expectation': 'a paid order is stored',
                                                 'source': 'README.md'}]},
         'S_orders': {'id': 'S_orders', 'cases': [{'id': 'S2-C1', 'flow': 'F7', 'expectation': 'a reorder is stored',
                                                     'source': 'README.md'}]}}
LEDGER = {'version': 1, 'requirements': [
    {'id': 'R12', 'source': 'README.md', 'quote_sha256': '1' * 64, 'links': ['F4']},
    {'id': 'R19', 'source': 'README.md', 'quote_sha256': '2' * 64, 'links': ['F7']}]}


def write(root, name, text):
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)


def setup_checkout(root, bugs=('orders',)):
    """Install Clickthrough in a checkout app and register its flows; returns the run id (nothing run yet)."""
    files = {'server.js': server(bugs), 'README.md': 'Paying places an order that is stored.\n',
             'clickthrough-tests/flow.py': TEST, '.gitignore': 'data/\n'}
    files.update({'public/%s.html' % n: '<html><body><script>\n%s\n</script></body></html>\n' % js for n, js in PAGES.items()})
    for name, text in files.items():
        write(root, name, text)
    git(root, 'init', '-q')
    out = call(root, 'bash', ROOT / 'install.sh', 'both', root)
    assert out.returncode == 0, out.stderr
    ct = root / '.clickthrough'
    for sid, card in CARDS.items():
        write(root, '.clickthrough/cases/%s.yaml' % sid, yaml.safe_dump(card))
    (ct / 'flows.yaml').write_text(yaml.safe_dump(REGISTRY, sort_keys=False))
    (ct / 'requirements.yaml').write_text(yaml.safe_dump(LEDGER, sort_keys=False))
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '-m', 'fixture')
    out = call(root, sys.executable, ROOT / 'scripts/ct-approve.py', 'cases', '--by', 'fixture approver', 'S1-C1', 'S2-C1')
    assert out.returncode == 0, out.stdout + out.stderr
    return new_run(root)


def new_run(root):
    """A run is bound to the product: after a product change the next runs need a new one."""
    out = call(root, 'bash', root / '.clickthrough/bin/new-run.sh', '--project', root, '--mode', 'continue')
    assert out.returncode == 0, out.stderr
    return Path(out.stdout.strip()).name


def run_flow(root, run_id, fid, timeout=None):
    for name in ('orders.txt', 'items.txt'):
        (root / 'data' / name).unlink(missing_ok=True)
    args = [sys.executable, root / '.clickthrough/bin/ct.py', 'run', '--flow', fid, '--run-id', run_id, '--target', 'local',
            '--environment', 'local fixture', '--update']
    if timeout:
        args += ['--timeout', str(timeout)]
    out = call(root, *args, '--', sys.executable, 'clickthrough-tests/flow.py')
    assert out.returncode in (0, 1, 124) and '"last_run"' in out.stdout, out.stdout + out.stderr
    return out.returncode


def set_bugs(root, bugs):
    text = (root / 'server.js').read_text()
    write(root, 'server.js', server(bugs))
    return text


def run_checkout(root):
    """Every failure kind once: see the module docstring. F10 passes before a product change and fails after it."""
    run_id = setup_checkout(root, bugs=('orders',))
    run_flow(root, run_id, 'F10')
    set_bugs(root, ('orders', 'archive'))
    run_id = new_run(root)
    for fid in ('F4', 'F7', 'F5', 'F6', 'F9', 'F9', 'F10', 'F11', 'F12', 'F13', 'F14'):
        run_flow(root, run_id, fid)
    run_flow(root, run_id, 'F8', timeout=1)
    write(root, '.clickthrough/bugs.yaml', yaml.safe_dump({'version': 1, 'bugs': [
        {'id': 'B001', 'title': 'Profile refuses ' + EMAIL, 'severity': 'high', 'kind': 'flow', 'how_known': 'ran',
         'status': 'open', 'flows': ['F5']},
        {'id': 'B002', 'title': 'Archive fails', 'severity': 'medium', 'kind': 'flow', 'how_known': 'ran', 'status': 'fixed',
         'flows': ['F10'], 'fixed_in': {'commit': 'abcdef1234567'}}]}))
    return run_id


class DiagnoseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.run_id = run_checkout(cls.root)
        ct_graph.build(cls.root)
        cls.full = q.ask(cls.root, 'diagnose', detail=2, limit=50, write=False)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def group_of(self, fid, answer=None):
        answer = answer or self.full
        return next(g for g in answer['answer']['groups'] if fid in g['flows'])

    def test_registry_outcomes(self):
        registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        status = {f['id']: f['status'] for f in registry['flows']}
        self.assertEqual({f for f, s in status.items() if s == 'fail'},
                         {'F4', 'F7', 'F5', 'F6', 'F8', 'F9', 'F10', 'F11', 'F12', 'F13', 'F14'})

    def test_owners_example_fake_success(self):
        answer = q.ask(self.root, 'diagnose', target='F4', detail=2, write=False)
        self.assertEqual(len(answer['answer']['groups']), 1)
        g = answer['answer']['groups'][0]
        self.assertEqual(g['cause_at'], 'POST /api/orders')
        self.assertEqual(g['class'], 'product_failure')
        self.assertEqual(g['status'], 500)
        self.assertTrue(g['confirmed'])
        self.assertIn('R12', g['requirements'])
        self.assertTrue(g['first_failure'].startswith('POST /api/orders 500 (capture'))
        self.assertTrue(any('F4 expected outcome not found (probe order_saved)' == s for s in g['secondary']), g['secondary'])
        self.assertIn('success shown', g['ui_inconsistency'])
        self.assertIn('F4', g['ui_inconsistency'])
        self.assertEqual(g['run_first'], 'F4')
        self.assertIn('every flow must be rerun', answer['answer']['final_gate'])
        detail = answer['context'][g['id']]
        self.assertEqual(detail['next']['run'], ['F4'])
        verified = detail['verified'][0]
        self.assertEqual((verified['at'], verified['status'], verified['current']), ('POST /api/orders', 500, True))
        self.assertIn('not established', verified['scope'])
        self.assertEqual(detail['upstream']['action'], 'action:/cart.html#POST /api/orders')
        self.assertEqual(detail['upstream']['screen'], 'screen:/cart.html')
        self.assertIn('GET /api/cart 200', detail['upstream']['before'])
        self.assertIn('state:auth:signed_in', detail['upstream']['requires'])
        self.assertTrue(any(s.startswith('server.js:') for s in detail['source']), detail['source'])
        self.assertTrue(any(s.startswith('public/cart.html:') for s in detail['source']), detail['source'])
        repro = detail['repro']
        self.assertEqual(repro[0], 'given state:auth:signed_in')
        self.assertIn('open screen:/cart.html', repro)
        self.assertIn('do action:/cart.html#POST /api/orders', repro)
        self.assertEqual(repro[-1], 'see POST /api/orders -> 500 (expected success)')
        self.assertLess(q.approx_tokens(answer), 1000, q.approx_tokens(answer))

    def test_shared_api_failure_is_one_group_with_every_flow_and_requirement(self):
        g = self.group_of('F4')
        self.assertEqual(g['flows'], ['F4', 'F7'])
        self.assertEqual(g['requirements'], ['R12', 'R19'])
        self.assertEqual(sum(1 for x in self.full['answer']['groups'] if x['cause_at'] == 'POST /api/orders'), 1)
        self.assertIn('F7 test check failed at case:S2-C1', g['secondary'])
        self.assertEqual(self.full['context'][g['id']]['also'], {'F7': 'product_failure'})
        self.assertIn('shared_causes', self.full['answer'])

    def test_classes(self):
        expected = {'F5': 'authentication', 'F6': 'network_failure', 'F8': 'environment_failure', 'F9': 'flaky',
                    'F10': 'product_failure', 'F11': 'unknown', 'F12': 'incorrect_expectation',
                    'F13': 'missing_prerequisite', 'F14': 'environment_failure'}
        for fid, cls in expected.items():
            self.assertEqual(self.group_of(fid)['class'], cls, fid)

    def test_auth_failure_names_the_refusal_and_known_bug(self):
        g = self.group_of('F5')
        self.assertEqual((g['cause_at'], g['status']), ('GET /api/profile', 401))
        self.assertTrue(any('known open bug B001' in h for h in g['history']), g['history'])
        likely = self.full['context'][g['id']]['likely'][0]
        self.assertIn('requires signed in', likely['because'])
        self.assertFalse(self.full['context'][g['id']]['verified'])

    def test_network_and_environment_failures(self):
        g = self.group_of('F6')
        self.assertEqual(g['cause_at'], 'GET /api/search')
        self.assertIn('no response', g['first_failure'])
        env = self.group_of('F14')
        self.assertEqual(env['cause_at'], 'environment')
        self.assertIn('not reachable', self.full['context'][env['id']]['likely'][0]['because'])
        timeout = self.group_of('F8')
        self.assertEqual(timeout['confidence'], 'low')
        self.assertIn('flow:F8 timeout', timeout['first_failure'])

    def test_flaky_comes_from_history(self):
        g = self.group_of('F9')
        self.assertEqual(g['confidence'], 'high')
        self.assertIn('F9 flaky (ct-history)', g['history'])
        self.assertIn('ct-history', self.full['context'][g['id']]['likely'][0]['because'])

    def test_regression_detected_from_history(self):
        g = self.group_of('F10')
        self.assertEqual(g['cause_at'], 'POST /api/archive')
        notes = ' '.join(g['history'])
        self.assertIn('F10 regressed: passed on product', notes)
        self.assertIn('bug B002 was marked fixed', notes)
        self.assertFalse(g['confirmed'])  # a 5xx without a failed outcome probe is likely, not verified

    def test_insufficient_evidence_is_unknown_not_guessed(self):
        g = self.group_of('F11')
        self.assertEqual((g['class'], g['confidence']), ('unknown', 'low'))
        self.assertFalse(g['confirmed'])
        detail = self.full['context'][g['id']]
        self.assertIn('insufficient evidence', detail['likely'][0]['because'])
        self.assertEqual(len(detail['likely']), 1)
        self.assertEqual(detail['verified'], [])

    def test_incorrect_expectation_and_missing_prerequisite(self):
        g = self.group_of('F12')
        self.assertIn('outcome probe passed', self.full['context'][g['id']]['likely'][0]['because'])
        g = self.group_of('F13')
        self.assertEqual((g['cause_at'], g['status']), ('GET /api/items/:id', 404))
        self.assertIn('requires seed data', self.full['context'][g['id']]['likely'][0]['because'])

    def test_declared_class_is_reported_as_declared_never_as_proof(self):
        answer = q.ask(self.root, 'diagnose', target='F7', detail=2, write=False)
        g = answer['answer']['groups'][0]
        likely = answer['context'][g['id']]['likely']
        declared = [x for x in likely if 'declared in flows.yaml' in x['because']]
        self.assertEqual(declared[0]['confidence'], 'low')

    def test_blockers_are_never_cut_by_size_controls(self):
        small = q.ask(self.root, 'diagnose', max_tokens=60, limit=1, write=False)
        self.assertEqual(len(small['blockers']), 11)
        self.assertEqual(small['page']['total'], len(self.full['answer']['groups']))

    def test_targets_requirement_and_api(self):
        by_req = q.ask(self.root, 'diagnose', target='R12', write=False)['answer']
        self.assertEqual([g['flows'] for g in by_req['groups']], [['F4']])
        by_api = q.ask(self.root, 'diagnose', target='POST /api/orders', write=False)['answer']
        self.assertEqual(by_api['groups'][0]['flows'], ['F4', 'F7'])
        ok = q.ask(self.root, 'diagnose', target='S_cart', write=False)
        self.assertIn('answer', ok)

    def test_resume_and_next_agree_with_diagnose(self):
        answer = q.ask(self.root, 'resume', limit=20, detail=2, write=False)
        classes = {g['flows'][0]: g['class'] for g in answer['answer']['failed_previously']}
        self.assertEqual(classes['F9'], 'flaky')
        self.assertEqual(classes['F4'], 'product_failure')
        self.assertEqual(answer['next']['ask'], 'diagnose')
        self.assertEqual(len(answer['blockers']), 11)
        self.assertLess(q.approx_tokens(q.ask(self.root, 'resume', write=False)), 400)
        import ct_graph_memory
        graph, _ = ct_graph.ensure(self.root, write=False)
        self.assertEqual(ct_graph_memory.record(self.root, graph)['added']['verified_cause'], 1)
        small = q.ask(self.root, 'resume', write=False)  # 11 blockers and a remembered cause: still small
        self.assertLess(q.approx_tokens(small), 400, q.approx_tokens(small))
        self.assertEqual(small['answer']['failed_previously'][-1], {'more': 7, 'ask': 'diagnose'})

    def test_explain_carries_a_one_line_class(self):
        answer = q.ask(self.root, 'explain', target='F4', write=False)['answer']
        self.assertEqual(answer['diagnosis'][0]['groups'][0], ['POST /api/orders', 'product_failure', 'confirmed'])

    def test_no_raw_values_in_any_answer(self):
        for detail in (1, 2, 3, 4):
            text = json.dumps(q.ask(self.root, 'diagnose', detail=detail, limit=50, write=False))
            for raw in (SECRET, EMAIL, 'Bearer', 'Order placed', 'hunter', 'BUG:'):
                self.assertNotIn(raw, text, (detail, raw))

    def test_cli_and_sizes(self):
        out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-graph.py'), '--project', str(self.root), 'ask',
                              'diagnose', '--target', 'F4', '--detail', '2', '--read-only'],
                             env=ENV, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual(json.loads(out.stdout)['answer']['groups'][0]['cause_at'], 'POST /api/orders')
        start = time.monotonic()
        q.ask(self.root, 'diagnose', write=False)
        self.assertLess(time.monotonic() - start, 5)

    def test_flow_without_failure(self):
        empty = tempfile.TemporaryDirectory()
        self.addCleanup(empty.cleanup)
        root = Path(empty.name)
        run_id = setup_checkout(root, bugs=())
        run_flow(root, run_id, 'F4')
        answer = q.ask(root, 'diagnose', target='F4', write=False)
        self.assertEqual(answer['answer']['groups'], [])
        self.assertIn('no failing journey', answer['answer']['note'])
        self.assertEqual(answer['next']['do'], 'nothing failing')


if __name__ == '__main__':
    os.environ.setdefault('CT_LOADED', '1')
    unittest.main()
