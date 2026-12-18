"""Incremental discovery: a build that reuses unchanged files gives the same facts as a clean build, falls back
to reading everything when reuse cannot be trusted, and the impact of a change is never narrower than
ct-affected.py's selection."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ct_graph  # noqa: E402
from test_ct_graph import ENV, FILES, make_project  # noqa: E402

PY_FILES = {
    'api/__init__.py': '',
    'api/app.py': 'from flask import Flask\nfrom api.orders import bp\napp = Flask(__name__)\n'
                  'app.register_blueprint(bp, url_prefix="/orders")\n\n@app.get("/health")\ndef health():\n    return "ok"\n',
    'api/orders.py': 'from flask import Blueprint\nbp = Blueprint("orders", __name__)\n\n'
                     '@bp.post("/<int:order_id>/cancel")\ndef cancel(order_id):\n    return "ok"\n',
}


def inventory():
    spec = importlib.util.spec_from_file_location('ct_inventory_incremental_test', ROOT / 'scripts/ct-inventory.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(root, *args):
    subprocess.run(['git', '-c', 'commit.gpgsign=false', *args], cwd=root, env=ENV, check=True, capture_output=True)


class IncrementalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = make_project(tmp.name, {**FILES, **PY_FILES})

    def same_as_clean(self, label):
        incremental, stats = ct_graph.build(self.root)
        clean_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, clean_dir)
        clean_root = Path(clean_dir) / 'p'
        shutil.copytree(self.root, clean_root, ignore=shutil.ignore_patterns('graph'))
        clean, clean_stats = ct_graph.build(clean_root, full=True)
        self.assertEqual(ct_graph.canonical_facts(incremental), ct_graph.canonical_facts(clean), label)
        self.assertEqual(clean_stats['files_reused'], 0)
        return stats

    def test_incremental_equals_clean_after_each_kind_of_change(self):
        first = self.same_as_clean('first build')
        self.assertEqual(first['files_reused'], 0)
        unchanged = self.same_as_clean('unchanged')
        self.assertEqual((unchanged['files_analyzed'], unchanged['cache_hit_rate']), (0, 1.0))
        self.assertEqual((unchanged['nodes_added'], unchanged['edges_removed']), (0, 0))
        steps = [
            ('modify', lambda r: (r / 'server.js').write_text(FILES['server.js'].replace("'/api/tasks')", "'/api/todo')", 1))),
            ('add', lambda r: (r / 'public/extra.html').write_text("<script>api('PUT', '/api/tasks/1');</script>\n")),
            ('python', lambda r: (r / 'api/orders.py').write_text(PY_FILES['api/orders.py'].replace('cancel")', 'refund")'))),
            ('delete', lambda r: (r / 'public/list.html').unlink()),
            ('rename', lambda r: (r / 'public/new.html').rename(r / 'public/create.html')),
        ]
        for label, change in steps:
            with self.subTest(label):
                change(self.root)
                stats = self.same_as_clean(label)
                self.assertEqual(stats['full_rescan_reasons'], [], label)
                self.assertLessEqual(stats['files_analyzed'], 1, (label, stats))
                self.assertGreater(stats['files_reused'], 0)
        self.assertEqual(stats['renamed'], [['public/new.html', 'public/create.html']])
        self.assertGreater(stats['invalidated_relationships'], 0)

    def test_inventory_scan_with_cache_equals_scan_without(self):
        module = inventory()
        cache = {}
        module.scan(str(self.root), [], file_cache=cache)
        cache = json.loads(json.dumps(cache))
        (self.root / 'api/app.py').write_text(PY_FILES['api/app.py'] + '\n@app.delete("/x/<id>")\ndef rm(id):\n    pass\n')
        diag_a, diag_b = [], []
        plain = module.scan(str(self.root), diag_a)
        cached = module.scan(str(self.root), diag_b, file_cache=cache)
        key = lambda i: json.dumps(i, sort_keys=True)
        self.assertEqual(sorted(map(key, plain)), sorted(map(key, cached)))
        self.assertEqual(sorted(map(key, diag_a)), sorted(map(key, diag_b)))
        self.assertEqual(cache['stats']['analyzed'], 1)
        self.assertIn('DELETE /orders/x/<id>'.replace('/orders', ''), [i['what'] for i in cached])

    def test_engine_change_corrupt_cache_and_shared_config_fall_back_to_a_full_read(self):
        ct_graph.build(self.root)
        path = self.root / ct_graph.CACHE_FILE
        data = json.loads(path.read_text())
        data['engine'] = 'an older scanner'
        path.write_text(json.dumps(data))
        _, stats = ct_graph.build(self.root)
        self.assertIn('the scanner or graph engine changed', stats['full_rescan_reasons'])
        self.assertEqual(stats['files_reused'], 0)
        path.write_text('{broken')
        _, stats = ct_graph.build(self.root)
        self.assertTrue(any('unreadable' in r for r in stats['full_rescan_reasons']), stats['full_rescan_reasons'])
        self.same_as_clean('after a corrupt cache')
        (self.root / 'package.json').write_text('{"dependencies": {"nuxt": "3"}}\n')
        _, stats = ct_graph.build(self.root)
        self.assertIn('a package.json or app/routes file changed', stats['full_rescan_reasons'])
        _, stats = ct_graph.build(self.root, full=True)
        self.assertIn('full rebuild requested', stats['full_rescan_reasons'])

    def test_branch_switch_reuses_by_content_and_stays_exact(self):
        ct_graph.build(self.root)
        git(self.root, 'checkout', '-q', '-b', 'other')
        (self.root / 'server.js').write_text(FILES['server.js'] + "if (p === '/api/other') {}\n")
        (self.root / 'public/branch.html').write_text("<script>api('POST', '/api/branch');</script>\n")
        git(self.root, 'add', '-A')
        git(self.root, 'commit', '-q', '-m', 'other')
        on_other = self.same_as_clean('on the other branch')
        self.assertEqual(on_other['files_analyzed'], 2)
        git(self.root, 'checkout', '-q', '-')
        back = self.same_as_clean('back on the first branch')
        self.assertLessEqual(back['files_analyzed'], 2)


class ImpactTest(unittest.TestCase):
    """The graph's impact is a superset of ct-affected.py's selection, for every change set of the benchmark."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.root = Path(cls.tmp) / 'app'
        shutil.copytree(ROOT / 'sample-app-hard', cls.root, ignore=shutil.ignore_patterns('node_modules', '*.db*'))
        (cls.root / '.clickthrough').mkdir()
        shutil.copy(ROOT / 'experiment/results/helpline-treatment-1/flows.yaml', cls.root / '.clickthrough/flows.yaml')
        git(cls.root, 'init', '-q')
        git(cls.root, 'add', '-A')
        git(cls.root, 'commit', '-q', '-m', 'base')
        git(cls.root, 'tag', 'base')
        cls.graph, _ = ct_graph.build(cls.root)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def affected(self):
        out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-affected.py'), '--base', 'base', '--project',
                              str(self.root), '--json'], capture_output=True, text=True)
        return json.loads(out.stdout)

    def test_never_narrower_than_ct_affected_on_the_change_sets(self):
        patches = sorted((ROOT / 'experiment/change-sets').glob('*.patch'))
        self.assertGreaterEqual(len(patches), 8)
        for patch in patches:
            with self.subTest(patch.stem):
                git(self.root, 'apply', str(patch))
                try:
                    graph, _ = ct_graph.ensure(self.root)
                    result = ct_graph.impact(self.root, graph, base='base')
                    expected = self.affected()
                    self.assertTrue(set(expected['flows_to_run']) <= set(result['flows_to_run']), patch.stem)
                    self.assertEqual(result['run_all'], expected['run_all'])
                    if result['run_all']:
                        self.assertEqual(len(result['flows_to_run']), len(expected['flows_to_run']))
                finally:
                    git(self.root, 'checkout', '-q', '--', '.')
                    git(self.root, 'clean', '-fdq', '-e', '.clickthrough')

    def test_impact_reuses_the_graph_file_cache_for_ct_affected_scan(self):
        # The speed-up hands ct-affected the items of a cached scan: they must be those of a fresh scan.
        git(self.root, 'apply', str(ROOT / 'experiment/change-sets/invite-expiry.patch'))
        self.addCleanup(git, self.root, 'checkout', '-q', '--', '.')
        ct_graph.ensure(self.root)
        affected = ct_graph.affected_module()
        shared = ct_graph._affected_cache(self.root, affected)
        plain = affected.load_inventory_items(self.root, ct_graph.inventory_module())
        self.assertEqual(shared['inventory'][1:], plain)
        self.assertEqual(affected.analyse(self.root, 'base', cache=shared)['flows_to_run'],
                         affected.analyse(self.root, 'base')['flows_to_run'])

    def test_a_route_change_reaches_the_screens_that_call_it(self):
        git(self.root, 'apply', str(ROOT / 'experiment/change-sets/invite-expiry.patch'))
        try:
            graph, _ = ct_graph.ensure(self.root)
            result = ct_graph.impact(self.root, graph, base='base')
            self.assertEqual(result['attribution'], {'server.js': 'route-span'})
            self.assertIn('api:GET /api/invites/:id', result['reached']['api'])
            self.assertIn('screen:/accept.html', result['reached']['screen'])
            self.assertTrue(result['added_by_graph'])
        finally:
            git(self.root, 'checkout', '-q', '--', '.')

    def test_unreadable_base_means_run_everything(self):
        result = ct_graph.impact(self.root, self.graph, base='no-such-ref')
        self.assertTrue(result['run_all'])
        self.assertEqual(result['ct_affected_verdict'], 'ERROR')
        self.assertEqual(len(result['flows_to_run']), sum(1 for n in self.graph['nodes'] if n['type'] == 'flow'))

    def test_a_change_before_the_first_route_takes_the_whole_file(self):
        server = self.root / 'server.js'
        original = server.read_text()
        try:
            lines = original.splitlines(True)
            first_route = next(i for i, row in enumerate(lines) if "'/api/" in row)
            lines.insert(first_route - 1, '  console.log("preamble");\n')
            server.write_text(''.join(lines))
            graph, _ = ct_graph.ensure(self.root)
            result = ct_graph.impact(self.root, graph, files=['server.js'])
            self.assertEqual(result['attribution'], {'server.js': 'whole-file'})
        finally:
            server.write_text(original)

    def edit(self, name, old, new):
        path = self.root / name
        original = path.read_text()
        self.assertIn(old, original)
        path.write_text(original.replace(old, new, 1))
        self.addCleanup(path.write_text, original)

    def test_a_line_before_the_method_checks_of_a_path_block_reaches_each_method(self):
        self.edit('server.js', "return json(res, 404, { error: 'Canned reply not found.' });",
                  "return json(res, 404, { error: 'No such canned reply.' });")
        graph, _ = ct_graph.ensure(self.root)
        result = ct_graph.impact(self.root, graph, files=['server.js'])
        self.assertEqual(result['attribution'], {'server.js': 'route-span'})
        self.assertEqual(sorted(result['reached']['api']), ['api:DELETE /api/canned/:id', 'api:PUT /api/canned/:id'])
        self.assertIn('F063', result['flows_to_run'])  # Admin edits and deletes a canned reply

    def test_a_changed_helper_that_sends_email_reaches_the_journeys_that_check_email(self):
        self.edit('server.js', "if (status === 'closed' && ticket.status !== 'closed' && isStaff(actor)) {",
                  "if (status === 'closed' && isStaff(actor)) {")
        graph, _ = ct_graph.ensure(self.root)
        result = ct_graph.impact(self.root, graph, files=['server.js'])
        self.assertEqual(result['attribution'], {'server.js': 'route-span'})
        self.assertIn('F037', result['effect_observers'])  # its surfaces include the 'ticket was closed' email
        self.assertTrue(set(result['effect_observers']) <= set(result['flows_to_run']))
        self.assertNotIn('F065', result['added_by_graph'])  # the export does not send or check email

    def test_a_helper_that_only_sends_email_selects_the_journeys_that_check_email(self):
        # reply-email-setting (a dev change set): a guard inside notifyCustomer, which the reply route calls as a
        # statement and which writes nothing but the email. Only journeys that check an email can see it.
        git(self.root, 'apply', str(ROOT / 'experiment/change-sets/reply-email-setting.patch'))
        self.addCleanup(git, self.root, 'checkout', '-q', '--', '.')
        graph, _ = ct_graph.ensure(self.root)
        result = ct_graph.impact(self.root, graph, base='base')
        self.assertEqual(result['attribution'], {'server.js': 'route-span:helper-effect'})
        self.assertTrue({'F034', 'F035', 'F040', 'F043', 'F059'} <= set(result['flows_to_run']))
        self.assertEqual(set(result['graph_selection']), set(result['effect_observers']))
        self.assertTrue(result['not_observing_effect'])
        self.assertFalse(set(result['not_observing_effect']) & set(result['flows_to_run']))
        self.assertTrue(set(self.affected()['flows_to_run']) <= set(result['flows_to_run']))

    def test_a_helper_that_also_writes_data_is_not_narrowed_to_email(self):
        self.edit('server.js', "if (status === 'closed' && ticket.status !== 'closed' && isStaff(actor)) {",
                  "if (status === 'closed' && isStaff(actor)) {")
        graph, _ = ct_graph.ensure(self.root)
        result = ct_graph.impact(self.root, graph, files=['server.js'])
        self.assertEqual(result['attribution'], {'server.js': 'route-span'})  # setStatus also updates tickets
        self.assertFalse(result['not_observing_effect'])

    def test_a_background_job_change_means_every_journey(self):
        self.edit('worker.js', 'for (const mail of queued) deliver(mail);', 'for (const mail of queued.slice(0, 5)) deliver(mail);')
        graph, _ = ct_graph.ensure(self.root)
        result = ct_graph.impact(self.root, graph, files=['worker.js'])
        self.assertTrue(result['broadened'])
        self.assertEqual(len(result['flows_to_run']), sum(1 for n in graph['nodes'] if n['type'] == 'flow'))

    def test_an_added_comment_reaches_nothing_new(self):
        self.edit('server.js', "  if (method === 'GET' && p === '/api/canned') {",
                  "  // canned replies\n  if (method === 'GET' && p === '/api/canned') {")
        graph, _ = ct_graph.ensure(self.root)
        result = ct_graph.impact(self.root, graph, files=['server.js'])
        self.assertEqual(result['attribution'], {'server.js': 'whole-file'})  # nothing reached: the safe fallback


if __name__ == '__main__':
    unittest.main()
