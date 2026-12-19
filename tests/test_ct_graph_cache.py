"""The verification cache of the product graph (v2.2 stage 4): an unchanged project loads without rerunning the
receipt checks, any input change recomputes, and a cache file edited by hand, even one whose key and digest are
recomputed to match, cannot make the graph claim proof that the receipts do not give."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ct_core  # noqa: E402
import ct_graph  # noqa: E402
from test_ct_graph_evidence import run_project  # noqa: E402


def tree(root):
    out = {}
    for folder, _, files in os.walk(root):
        if '/.git' in folder + '/':
            continue
        for name in files:
            path = Path(folder, name)
            out[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def flow_status(graph, fid):
    return next(e['verification']['status'] for e in graph['edges'] if e['type'] == 'verifies' and e['to'] == 'flow:' + fid)


def forge(root, change):
    """Rewrite the cache as a forger who knows the scheme would: change the claims, keep the current key and
    recompute the digest."""
    path = root / ct_graph.VCACHE_FILE
    data = json.loads(path.read_text())
    registry = ct_graph.read_yaml(root / ct_graph.REGISTRY)
    data['key'] = ct_graph.verification_key(root, registry, ct_core.identity(root))
    change(data['verification'])
    data['sha256'] = ct_graph._vcache_digest(data['key'], data['verification'])
    path.write_text(json.dumps(data))


def clear_memos():
    for memo in (ct_graph._YAML_MEMO, ct_graph._RECEIPTS):
        memo.clear()


class VerificationCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        run_project(self.root)
        clear_memos()
        self.graph, self.stats = ct_graph.build(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def ensure(self, write=False):
        clear_memos()
        return ct_graph.ensure(self.root, write=write)

    def test_an_unchanged_project_hits_the_cache_and_gives_the_same_proof(self):
        self.assertTrue((self.root / ct_graph.VCACHE_FILE).is_file())
        graph, info = self.ensure()
        self.assertEqual(info['verification_cache'], 'hit')
        self.assertFalse(info['rebuilt'])
        self.assertEqual(ct_graph.canonical_facts(graph), ct_graph.canonical_facts(self.graph))
        self.assertEqual([flow_status(graph, f) for f in ('F1', 'F2', 'F3')], ['verified', 'failed', 'verified'])

    def test_a_rewritten_receipt_folder_file_recomputes_even_with_the_same_bytes(self):
        registry = ct_graph.read_yaml(self.root / ct_graph.REGISTRY)
        receipt = self.root / registry['flows'][0]['last_run']['result']
        receipt.write_bytes(receipt.read_bytes())  # same content, new ctime
        _, info = self.ensure()
        self.assertTrue(info['verification_cache'].startswith('miss'), info)

    def test_an_edited_cache_without_a_matching_digest_is_ignored(self):
        path = self.root / ct_graph.VCACHE_FILE
        data = json.loads(path.read_text())
        data['verification']['F2']['verification']['status'] = 'verified'
        path.write_text(json.dumps(data))
        graph, info = self.ensure()
        self.assertIn('digest', info['verification_cache'])
        self.assertEqual(flow_status(graph, 'F2'), 'failed')

    def test_a_forged_cache_with_matching_key_and_digest_cannot_grant_proof(self):
        def failed_to_verified(v):
            v['F2']['verification']['status'] = 'verified'
            for claim in v['F2']['cases'].values():
                claim['status'] = 'verified'
        forge(self.root, failed_to_verified)
        graph, info = self.ensure()
        self.assertIn('spot check', info['verification_cache'])
        self.assertEqual(flow_status(graph, 'F2'), 'failed')
        cases = {e['to']: e['verification']['status'] for e in graph['edges'] if e['type'] == 'verifies'}
        self.assertNotEqual(cases['case:S1-C2'], 'verified')

    def test_a_forged_cache_cannot_make_stale_evidence_fresh(self):
        (self.root / 'server.js').write_text((self.root / 'server.js').read_text() + '// changed\n')
        graph, _ = self.ensure(write=True)
        self.assertEqual(flow_status(graph, 'F1'), 'stale')

        def stale_to_verified(v):
            for fid in v:
                v[fid]['verification']['status'] = 'verified'
        forge(self.root, stale_to_verified)
        graph, info = self.ensure()
        self.assertTrue(info['verification_cache'].startswith('miss'), info)
        self.assertEqual([flow_status(graph, f) for f in ('F1', 'F2', 'F3')], ['stale', 'stale', 'stale'])

    def test_a_forged_cache_naming_other_flows_or_unknown_statuses_is_ignored(self):
        forge(self.root, lambda v: v.pop('F2'))
        _, info = self.ensure()
        self.assertIn('other flows', info['verification_cache'])
        ct_graph.build(self.root)  # a good cache again
        forge(self.root, lambda v: v['F1']['verification'].update(status='proven'))
        _, info = self.ensure()
        self.assertIn('spot check', info['verification_cache'])

    def test_the_key_does_not_depend_on_how_the_root_is_spelled(self):
        # macOS temp folders are reached through a link (/var -> /private/var); a linked root is the same project
        with tempfile.TemporaryDirectory() as other:
            link = Path(other) / 'link'
            link.symlink_to(self.root.resolve(), target_is_directory=True)
            registry = ct_graph.read_yaml(self.root / ct_graph.REGISTRY)
            keys = {ct_graph.verification_key(r, registry, ct_core.identity(r))
                    for r in (self.root, self.root.resolve(), link)}
            self.assertEqual(len(keys), 1)

    def test_a_verifier_change_changes_the_key(self):
        registry = ct_graph.read_yaml(self.root / ct_graph.REGISTRY)
        ident = ct_core.identity(self.root)
        key = ct_graph.verification_key(self.root, registry, ident)
        ct_graph._VERIFIER_SHA.clear()
        ct_graph._VERIFIER_SHA[('different code',)] = 'x'  # a stamp that no longer matches is recomputed
        self.assertEqual(ct_graph.verification_key(self.root, registry, ident), key)
        original = ct_graph.verifier_sha256
        try:
            ct_graph.verifier_sha256 = lambda: '0' * 64
            self.assertNotEqual(ct_graph.verification_key(self.root, registry, ident), key)
        finally:
            ct_graph.verifier_sha256 = original

    def test_a_cache_that_is_a_symbolic_link_is_not_read(self):
        path = self.root / ct_graph.VCACHE_FILE
        target = self.root / 'elsewhere.json'
        target.write_text(path.read_text())
        path.unlink()
        path.symlink_to(target)
        _, info = self.ensure()
        self.assertIn('not a regular file', info['verification_cache'])

    def test_read_only_ensure_writes_nothing_even_when_stale(self):
        (self.root / 'server.js').write_text((self.root / 'server.js').read_text() + '// changed\n')
        before = tree(self.root)
        graph, info = self.ensure(write=False)
        self.assertTrue(info['rebuilt'])
        self.assertFalse(info['written'])
        self.assertEqual(flow_status(graph, 'F1'), 'stale')
        self.assertEqual(tree(self.root), before)


if __name__ == '__main__':
    unittest.main()


class LabelCacheTest(unittest.TestCase):
    """labels.json (stage 9): redaction results keyed by a hash of the text, never the text; the same graph with,
    without or with a foreign cache; a label that needed redaction comes back redacted from the cache."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        run_project(self.root)
        self.secret = 'sk_live_' + 'A1b2C3d4E5f6G7h8I9j0K1l2'
        registry = ct_graph.read_yaml(self.root / ct_graph.REGISTRY)
        registry['flows'][0]['title'] = 'Saves a task with api_key=' + self.secret
        (self.root / ct_graph.REGISTRY).write_text(__import__('yaml').safe_dump(registry, sort_keys=False))
        self.addCleanup(self.tmp.cleanup)

    def build(self):
        clear_memos()
        ct_graph._LABELS.clear()
        return ct_graph.build(self.root)[0]

    def test_cache_holds_no_text_and_gives_the_same_graph(self):
        first = self.build()
        path = self.root / ct_graph.LABEL_CACHE_FILE
        text = path.read_text()
        self.assertNotIn(self.secret, text)
        self.assertNotIn('Saves a task', text)
        data = json.loads(text)
        self.assertTrue(data['labels'])
        self.assertTrue(all(len(k) == 24 for k in data['labels']))
        second = self.build()
        self.assertEqual(second['content_sha256'], first['content_sha256'])
        label = next(n['label'] for n in second['nodes'] if n['id'] == 'flow:F1')
        self.assertNotIn(self.secret, label)
        self.assertNotIn(self.secret, (self.root / ct_graph.GRAPH_FILE).read_text())
        path.unlink()
        self.assertEqual(self.build()['content_sha256'], first['content_sha256'])

    def test_a_cache_for_other_redaction_code_is_ignored(self):
        first = self.build()
        path = self.root / ct_graph.LABEL_CACHE_FILE
        data = json.loads(path.read_text())
        data['version'] = '0' * 16
        data['labels'] = {k: 'forged label' for k in data['labels']}
        path.write_text(json.dumps(data))
        again = self.build()
        self.assertEqual(again['content_sha256'], first['content_sha256'])
        self.assertNotIn('forged label', path.read_text())
