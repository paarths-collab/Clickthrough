"""The audit dashboard: counts, escaping, safe links and stale-audit behaviour."""
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tests'))
import test_ct_lifecycle  # noqa: E402  (reuses its minimal valid READY project)

DASHBOARD = str(ROOT / 'scripts/ct-dashboard.py')
PAYLOAD = '<script>alert(1)</script>'


class DashboardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.TemporaryDirectory()
        cls.ready = Path(cls.base.name) / 'ready'
        cls.ready.mkdir()
        test_ct_lifecycle.LifecycleTest('call').ready_project(cls.ready)

    @classmethod
    def tearDownClass(cls):
        cls.base.cleanup()

    def project(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / 'project'
        shutil.copytree(self.ready, root)
        return root

    def edit_flows(self, root, change):
        path = root / '.clickthrough/flows.yaml'
        data = yaml.safe_load(path.read_text())
        change(data)
        path.write_text(yaml.safe_dump(data))

    def generate(self, root, *extra):
        return subprocess.run([sys.executable, DASHBOARD, '--project', str(root), *extra], capture_output=True, text=True)

    def page(self, root):
        out = self.generate(root)
        self.assertEqual(out.returncode, 0, out.stderr)
        return (root / '.clickthrough/runs/dashboard.html').read_text()

    def count(self, page, key):
        return int(re.search(r'data-count="%s">(\d+)<' % key, page).group(1))

    def test_ready_audit_is_green_self_contained_and_private(self):
        root = self.project()
        page = self.page(root)
        self.assertIn('class="verdict ok">READY<', page)
        self.assertEqual((self.count(page, 'pass'), self.count(page, 'untested'), self.count(page, 'total')), (1, 0, 1))
        self.assertNotIn('<script', page.lower())
        self.assertNotRegex(page, r'(?i)(https?:)?//[a-z]')
        self.assertIn('local view of private audit data', page)
        self.assertIn('<meta name="viewport"', page)
        self.assertIn('prefers-color-scheme:dark', page)
        # Evidence is linked by a relative path, never embedded.
        href = re.search(r'<a href="([^"]+)" class="wrap">\.clickthrough/runs/', page).group(1)
        self.assertNotRegex(href, r'^(/|[A-Za-z][A-Za-z0-9+.-]*:)')
        self.assertTrue((root / '.clickthrough/runs' / href).is_file())
        self.assertNotIn('<img', page)

    def test_counts_keep_every_status_separate(self):
        root = self.project()
        def add(data):
            base = data['flows'][0]
            for fid, status in (('F2', 'untested'), ('F3', 'blocked'), ('F4', 'likely_broken'), ('F5', 'unverified'), ('F6', 'untested')):
                data['flows'].append({**base, 'id': fid, 'status': status, 'finding': 'finding for ' + fid})
        self.edit_flows(root, add)
        (root / '.clickthrough/bugs.yaml').write_text(yaml.safe_dump({'version': 1, 'bugs': [
            {'id': 'B1', 'title': 'Bad thing', 'severity': 'high', 'status': 'open', 'how_known': 'read', 'flows': ['F4'], 'where': 'a.py:1', 'confidence': 'low'},
            {'id': 'B2', 'title': 'Fixed thing', 'severity': 'low', 'status': 'fixed', 'how_known': 'read', 'flows': ['F1']}]}))
        page = self.page(root)
        self.assertEqual([self.count(page, k) for k in ('pass', 'fail', 'likely_broken', 'blocked', 'unverified', 'untested', 'total')],
                         [1, 0, 1, 1, 1, 2, 6])
        self.assertNotIn('class="verdict ok"', page)
        self.assertIn('Open, high (1)', page)
        self.assertIn('Affects flows: F4', page)
        self.assertNotIn('Fixed thing', page)
        self.assertIn('finding for F3', page)

    def test_registry_text_is_escaped(self):
        root = self.project()
        def inject(data):
            data['flows'][0]['title'] = PAYLOAD
            data['flows'][0]['finding'] = '<img src=x onerror=alert(1)>'
            data['product']['name'] = PAYLOAD
        self.edit_flows(root, inject)
        page = self.page(root)
        self.assertNotIn(PAYLOAD, page)
        self.assertNotIn('<img', page)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', page)

    def test_only_project_relative_existing_files_are_linked(self):
        root = self.project()
        evidence = ['javascript:alert(1)', 'https://evil.example/x', '/etc/passwd', '../outside.txt', 'missing.txt', 'value.txt']
        self.edit_flows(root, lambda d: d['flows'][0]['last_run'].update(evidence=evidence))
        page = self.page(root)
        hrefs = re.findall(r'href="([^"]*)"', page)
        for bad in ('javascript', 'evil.example', 'etc/passwd', 'outside.txt', 'missing.txt'):
            self.assertFalse([h for h in hrefs if bad in h], bad)
            self.assertIn(bad, page)  # still shown, as escaped text
        self.assertTrue([h for h in hrefs if h.endswith('value.txt')])
        # A file literally named like a URL scheme is still not linked.
        (root / 'javascript:alert(1)').write_text('x')
        self.assertFalse([h for h in re.findall(r'href="([^"]*)"', self.page(root)) if 'javascript' in h])

    def test_invalid_audit_leads_with_errors_and_is_not_green(self):
        root = self.project()
        (root / 'value.txt').write_text('changed after the evidence was recorded')
        page = self.page(root)
        self.assertIn('Audit invalid or stale', page)
        self.assertIn('stale result; product content changed', page)
        self.assertLess(page.index('Audit invalid or stale'), page.index('>Verdict<'))
        self.assertLess(page.index('Audit invalid or stale'), page.index('Flows by status'))
        self.assertNotIn('class="verdict ok"', page)
        self.assertIn('NO: product content has changed', page)

    def test_missing_registry_is_reported_not_passed(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.generate(Path(tmp))
            self.assertEqual(out.returncode, 0, out.stderr)
            page = (Path(tmp) / '.clickthrough/runs/dashboard.html').read_text()
            self.assertIn('Audit invalid or stale', page)
            self.assertIn('cannot read', page)
            self.assertNotIn('class="verdict ok"', page)

    def test_refuses_to_write_outside_project_or_over_non_html(self):
        root = self.project()
        outside = root.parent / 'outside.html'
        for target in (str(outside), str(root / '../outside.html'), str(root / '.clickthrough/flows.yaml')):
            out = self.generate(root, '--out', target)
            self.assertEqual(out.returncode, 2, target)
        self.assertFalse(outside.exists())
        self.assertEqual(yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())['version'], 2)
        (root / 'escape').symlink_to(root.parent)
        self.assertEqual(self.generate(root, '--out', str(root / 'escape/x.html')).returncode, 2)
        self.assertFalse((root.parent / 'x.html').exists())

    def test_custom_output_links_are_relative_to_the_page(self):
        root = self.project()
        out = self.generate(root, '--out', str(root / '.clickthrough/runs/reports/audit.html'))
        self.assertEqual(out.returncode, 0, out.stderr)
        page = (root / '.clickthrough/runs/reports/audit.html').read_text()
        href = re.search(r'<a href="([^"]+)" class="wrap">\.clickthrough/runs/', page).group(1)
        self.assertTrue((root / '.clickthrough/runs/reports' / href).resolve().is_file())
        self.assertIn('class="verdict ok">READY<', page)

    def test_output_outside_runs_is_refused_so_the_page_cannot_stale_the_audit(self):
        root = self.project()
        for target in (str(root / 'reports/audit.html'), 'audit.html', str(root / '.clickthrough/audit.html')):
            out = self.generate(root, '--out', target)
            self.assertEqual(out.returncode, 2, target)
            self.assertIn('.clickthrough/runs/', out.stderr)
        self.assertFalse((root / 'reports').exists())
        self.assertFalse((root / 'audit.html').exists())
        (root / '.clickthrough/runs/out').symlink_to(root)
        self.assertEqual(self.generate(root, '--out', '.clickthrough/runs/out/x.html').returncode, 2)
        self.assertFalse((root / 'x.html').exists())
        check = subprocess.run([sys.executable, str(root / '.clickthrough/bin/ct-check.py'), '--json'],
                               cwd=root, capture_output=True, text=True)
        self.assertNotIn('stale', check.stdout)

    def test_relative_out_is_read_from_the_project_not_the_cwd(self):
        root = self.project()
        with tempfile.TemporaryDirectory() as elsewhere:
            out = subprocess.run([sys.executable, DASHBOARD, '--project', str(root), '--out', '.clickthrough/runs/audit.html'],
                                 capture_output=True, text=True, cwd=elsewhere)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertFalse((Path(elsewhere) / '.clickthrough').exists())
        self.assertTrue((root / '.clickthrough/runs/audit.html').is_file())

if __name__ == '__main__':
    unittest.main()
