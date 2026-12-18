"""The audit dashboard: counts, escaping, safe links and stale-audit behaviour."""
import hashlib
from html.parser import HTMLParser
import html
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import unquote
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tests'))
import test_ct_lifecycle  # noqa: E402  (reuses its minimal valid READY project)
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import identity, review_record_hash  # noqa: E402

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

    def receipt_edit(self, root, change):
        data = yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())
        path = root / data['flows'][0]['last_run']['result']
        receipt = json.loads(path.read_text())
        change(receipt)
        path.write_text(json.dumps(receipt))

    def test_a_list_where_an_id_belongs_replaces_the_green_page_with_the_checkers_errors(self):
        def edit(change):
            return lambda root: self.edit_flows(root, change)
        breaks = {'goal': edit(lambda d: d['flows'][0].update(goal=['G1'])),
                  'persona id': edit(lambda d: d['personas'][0].update(id=['P1'])),
                  'flow persona': edit(lambda d: d['flows'][0].update(persona=['P1'])),
                  'goal id': edit(lambda d: d['goals'][0].update(id=['G1'])),
                  'run_id': lambda root: self.receipt_edit(root, lambda r: r.update(run_id=['a']))}
        for name, break_it in breaks.items():
            with self.subTest(name):
                root = self.project()
                self.assertIn('class="verdict ok">READY<', self.page(root))
                break_it(root)
                page = self.page(root)
                self.assertNotIn('class="verdict ok"', page)
                self.assertIn('Audit invalid or stale', page)

    def test_a_build_that_fails_does_not_leave_the_old_green_page(self):
        root = self.project()
        self.assertIn('class="verdict ok">READY<', self.page(root))
        code = ('import importlib.util, sys\n'
                f'spec = importlib.util.spec_from_file_location("dashboard", {DASHBOARD!r})\n'
                'dashboard = importlib.util.module_from_spec(spec)\n'
                'spec.loader.exec_module(dashboard)\n'
                'def build(*args):\n    raise TypeError("shape <nobody> expected")\n'
                'dashboard.build = build\n'
                f'sys.exit(dashboard.main(["--project", {str(root)!r}]))\n')
        out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertIn('could not be built', out.stderr)
        page = (root / '.clickthrough/runs/dashboard.html').read_text()
        self.assertNotIn('READY<', page)
        self.assertIn('could not be built', page)
        self.assertIn('shape &lt;nobody&gt; expected', page)

    def test_half_an_emoji_in_receipt_text_does_not_stop_the_page(self):
        root = self.project()
        self.receipt_edit(root, lambda r: r['assertions'][0].update(observed='saved \ud83d'))
        self.assertIn('saved ?', self.page(root))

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
        # A checker that crashed prints no "stale" either: it must have run and judged.
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertEqual(json.loads(check.stdout)['verdict'], 'READY')
        self.assertNotIn('stale', check.stdout)

    def test_relative_out_is_read_from_the_project_not_the_cwd(self):
        root = self.project()
        with tempfile.TemporaryDirectory() as elsewhere:
            out = subprocess.run([sys.executable, DASHBOARD, '--project', str(root), '--out', '.clickthrough/runs/audit.html'],
                                 capture_output=True, text=True, cwd=elsewhere)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertFalse((Path(elsewhere) / '.clickthrough').exists())
        self.assertTrue((root / '.clickthrough/runs/audit.html').is_file())


# ---- the flow map, evidence viewer and history views --------------------------------------------------

PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 24
HOSTILE = ['<script>alert(1)</script>', '"><img src=x onerror=alert(1)>', "'><svg onload=alert(1)>"]
# The original policy plus img-src, which the evidence viewer needs to show screenshots from the same folder.
CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'"


def html_escape(text):
    return html.escape(text, quote=True)


class Tags(HTMLParser):
    """What a browser would see: start tags with attributes."""
    def __init__(self, text):
        super().__init__()
        self.tags = []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def named(self, tag):
        return [a for t, a in self.tags if t == tag]


class ViewsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.TemporaryDirectory()
        cls.ready = Path(cls.base.name) / 'ready'
        cls.ready.mkdir()
        test_ct_lifecycle.LifecycleTest('call').ready_project(cls.ready)

    @classmethod
    def tearDownClass(cls):
        cls.base.cleanup()

    # -- fixtures --
    def project(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / 'project'
        shutil.copytree(self.ready, root)
        return root

    def registry(self, root, change):
        path = root / '.clickthrough/flows.yaml'
        data = yaml.safe_load(path.read_text())
        change(data)
        path.write_text(yaml.safe_dump(data))

    def generate(self, root):
        out = subprocess.run([sys.executable, DASHBOARD, '--project', str(root)], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        return (root / '.clickthrough/runs/dashboard.html').read_text()

    def checker(self, root):
        out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-check.py'), '--json', '--file', str(root / '.clickthrough/flows.yaml')],
                             cwd=root, capture_output=True, text=True)
        return json.loads(out.stdout)

    def receipt(self, root, flow, run, status='pass', source='executed', at='2098-01-01T00:00:00+00:00', product='a' * 64,
                test='t' * 64, files=None, assertions=None, extra=None, attempt='att1'):
        """Write run.json and a receipt that ct-history accepts. files: {project-relative path: bytes}."""
        runs = root / '.clickthrough/runs' / run
        runs.mkdir(parents=True, exist_ok=True)
        (runs / 'run.json').write_text(json.dumps({'run_id': run, 'product_sha256': product}))
        folder = runs / 'evidence' / (attempt + flow)
        folder.mkdir(parents=True, exist_ok=True)
        assertions = assertions or [{'expected': f'{flow} works', 'observed': 'it did' if status == 'pass' else 'it did not',
                                     'passed': status == 'pass'}]
        steps = (extra or {}).get('steps', [{'do': 'open the page', 'saw': 'the page'}])
        # What ct.py run (assertions.json, output.txt) or ct.py record (observations.json) keeps next to a receipt.
        kept = ({'output.txt': b'ok\n', 'assertions.json': json.dumps(assertions).encode()} if source == 'executed'
                else {'observations.json': json.dumps({'steps': steps, 'assertions': assertions}).encode()})
        files = {**{f'.clickthrough/runs/{run}/evidence/{attempt}{flow}/{name}': data for name, data in kept.items()},
                 **(files or {})}
        arts = []
        for rel, data in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(data)
            arts.append({'path': rel, 'sha256': hashlib.sha256(data).hexdigest()})
        receipt = {'version': 1, 'evidence_source': source, 'flow_id': flow, 'run_id': run, 'product_sha256': product,
                   'commit': 'none', 'status': status, 'recorded_at': at, 'environment': {'target': 'local', 'description': 'fixture'},
                   'assertions': assertions, 'artifacts': arts}
        if source == 'executed':
            receipt.update(command=['python3', f'clickthrough-tests/{flow}.py'], exit_code=0 if status == 'pass' else 1,
                           test_sha256=test, test_file=f'clickthrough-tests/{flow}.py')
        else:
            receipt.update(tool='browser tool', steps=steps)
        receipt.update(extra or {})
        path = folder / 'result.json'
        path.write_text(json.dumps(receipt))
        return str(path.relative_to(root))

    def register(self, root, flow, result, run, status):
        """Point a registry flow at a receipt."""
        def change(data):
            f = next(x for x in data['flows'] if x['id'] == flow)
            f.update(status=status, last_run={'commit': 'none', 'run_id': run, 'result': result, 'evidence': []})
        self.registry(root, change)

    def add_flows(self, root, specs, goals=(), surfaces=()):
        def change(data):
            base = {k: v for k, v in data['flows'][0].items() if k not in ('last_run', 'status')}
            data['goals'].extend(goals)
            data['surfaces'].extend(surfaces)
            for spec in specs:
                data['flows'].append({**base, 'status': 'untested', **spec})
        self.registry(root, change)

    def seal(self, root, run, name, record):
        folder = root / '.clickthrough/runs' / run / 'reviews'
        folder.mkdir(parents=True, exist_ok=True)
        record['record_sha256'] = review_record_hash(record)
        (folder / name).write_text(json.dumps(record))

    def assert_safe(self, page, root):
        """No script, strict CSP, and every link and image points at a real file inside the project."""
        self.assertNotIn('<script', page.lower())
        for hostile in HOSTILE:
            self.assertNotIn(hostile, page)
        tags = Tags(page)
        self.assertEqual(tags.named('script'), [])
        self.assertEqual([a for a in tags.named('meta') if a.get('http-equiv') == 'Content-Security-Policy'][0]['content'], CSP)
        self.assertEqual(tags.named('link'), [])
        for attrs in tags.named('img') + tags.named('a') + tags.named('svg'):
            self.assertFalse([k for k in attrs if k.startswith('on')], attrs)
        runs = (root / '.clickthrough/runs').resolve()
        for img in tags.named('img'):
            target = (runs / unquote(img['src'])).resolve()
            self.assertTrue(target.is_file() and target.is_relative_to(runs), img['src'])
            self.assertNotRegex(img['src'], r'^(/|[A-Za-z][A-Za-z0-9+.-]*:)')
        for a in tags.named('a'):
            href = a.get('href', '')
            if href.startswith('#'):
                continue
            target = (runs / unquote(href)).resolve()
            self.assertTrue(target.is_file() and target.is_relative_to(root.resolve()), href)
        self.assertNotRegex(page, r'(?i)(https?:)?//[a-z]')

    def small_audit(self, root):
        """F1 executed pass, F2 agent-reported pass, F3 executed fail with probes and captures (G2), F4 blocked, F5 untested.
        S2 is in no flow; S3 is excluded."""
        def shot(run, flow, name):
            return f'.clickthrough/runs/{run}/evidence/att1{flow}/{name}'
        self.add_flows(root, [
            {'id': 'F2', 'goal': 'G1', 'title': 'Agent walk'}, {'id': 'F3', 'goal': 'G2', 'title': 'Saves the task'},
            {'id': 'F4', 'goal': 'G2', 'title': 'Blocked flow'}, {'id': 'F5', 'goal': 'G2', 'title': 'Untested flow'}],
            goals=[{'id': 'G2', 'title': 'Manage tasks'}],
            surfaces=[{'id': 'S2', 'type': 'cli', 'source': 'both', 'name': 'Uncovered surface', 'location': 'other'},
                      {'id': 'S3', 'type': 'cli', 'source': 'both', 'name': 'Excluded surface', 'location': 'third', 'excluded': 'internal only'}])
        r = self.receipt(root, 'F2', 'run-x', source='agent_reported',
                         files={shot('run-x', 'F2', 'step-2.png'): PNG, shot('run-x', 'F2', 'step-1.png'): PNG})
        self.register(root, 'F2', r, 'run-x', 'pass')
        probe = {'expected': 'runner probe task-api (http) backs: tasks row', 'observed': 'pass: after the test: found',
                 'passed': True, 'source': 'runner', 'probe_id': 'task-api'}
        forged = {'expected': 'runner probe fake backs: email', 'observed': 'pass', 'passed': True, 'source': 'runner', 'probe_id': 'fake'}
        own = {'expected': 'task saved', 'observed': 'saved', 'passed': True, 'case_ids': ['S1-C1']}
        outcome = {'checked_by': 'runner', 'claimed_by_test_only': ['welcome email'],
                   'probes': [{'id': 'task-api', 'kind': 'http', 'backs': 'tasks row', 'verdict': 'pass',
                               'before': {'held': False, 'observed': 'absent', 'error': False},
                               'after': {'held': True, 'observed': 'found', 'error': False}}]}
        r = self.receipt(root, 'F3', 'run-x', status='fail', extra={'outcome_checks': outcome},
                         assertions=[own, probe, forged, {**own, 'expected': 'email sent', 'passed': False}],
                         files={shot('run-x', 'F3', 'step-1.png'): PNG, shot('run-x', 'F3', 'failure.png'): PNG,
                                shot('run-x', 'F3', 'trace.zip'): b'PK', shot('run-x', 'F3', 'video.webm'): b'\x1a\x45\xdf\xa3'})
        self.register(root, 'F3', r, 'run-x', 'fail')
        self.registry(root, lambda d: [f.update(status='blocked') for f in d['flows'] if f['id'] == 'F4'])

    # -- tests --
    def test_the_three_views_render_for_a_small_audit(self):
        root = self.project()
        self.small_audit(root)
        page = self.generate(root)
        self.assert_safe(page, root)
        for anchor in ('id="flow-map"', 'id="evidence-viewer"', 'id="history"'):
            self.assertIn(anchor, page)
        # Flow map: one inline SVG per goal, statuses in words, who produced the evidence, the uncovered surface.
        self.assertEqual(page.count('<svg'), 2)
        for label in ('PASS \u00b7 executed', 'PASS \u00b7 agent-reported', 'FAIL \u00b7 executed', 'BLOCKED', 'UNTESTED'):
            self.assertIn(label, page)
        self.assertRegex(page, r'S2</td><td>Uncovered surface</td><td class="wrap"><strong>no flow covers this surface')
        self.assertIn('excluded from testing: internal only', page)
        self.assertIn('1 of the passes agent-reported, not executed', page)
        # Evidence viewer: assertions, runner probe marked and a forged label not, reproduction command, traces and video linked.
        self.assertIn('checked by the runner: probe task-api', page)
        self.assertEqual(page.count('checked by the runner'), 1)
        self.assertIn('claims to be a runner probe, but the receipt has no matching probe record', page)
        self.assertIn('Claimed by the test only', page)
        self.assertIn('python3 clickthrough-tests/F3.py', page)
        self.assertIn('This walk cannot be rerun as is', page)
        sources = [a['src'] for a in Tags(page).named('img')]
        self.assertEqual(len(sources), 4)
        self.assertTrue(all('run-x' in s and s.endswith('.png') for s in sources))
        self.assertLess(page.index('step 1: '), page.index('step 2: '))
        self.assertIn('Trace (open with Playwright', page)
        self.assertRegex(page, r'<a href="[^"]*trace\.zip" class="wrap">')
        self.assertRegex(page, r'<a href="[^"]*video\.webm" class="wrap">')
        for forbidden in ('<video', 'data:', '<iframe', '<object', '<embed'):
            self.assertNotIn(forbidden, page)
        # History: stability labels from ct-history, and the strip marks agent-reported runs.
        self.assertIn('passing_agent_reported_only', page)
        self.assertIn('class="cell c-pass agent"', page)

    def test_page_verdict_is_the_checkers_and_review_notice_and_fingerprint_are_shown(self):
        for audit in (lambda root: None, self.small_audit):
            root = self.project()
            audit(root)
            page = self.generate(root)
            checked = self.checker(root)
            self.assertRegex(page, r'class="verdict (ok|warn|bad)">%s<' % re.escape(html_escape(checked['verdict'])))
            self.assertEqual('class="verdict ok"' in page, checked['verdict'] == 'READY')
            self.assertIn('Independent review (reported by ct-check.py): ' + html_escape(checked['reviews']['notice']), page)
            self.assertLess(page.index('class="verdict'), page.index('Independent review (reported by ct-check.py)'))
            self.assertIn(identity(root)['product_sha256'], page)
            self.assertRegex(page, r'<dt>Generated at</dt><dd>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC</dd>')
        # After the product changes, the fingerprint on a regenerated page changes, so an old page is recognisable.
        old = identity(root)['product_sha256']
        (root / 'value.txt').write_text('changed')
        new_page = self.generate(root)
        self.assertNotIn(old, new_page.split('Evidence fingerprint')[0])
        self.assertIn(identity(root)['product_sha256'], new_page)

    def test_hostile_text_is_escaped_in_every_new_field(self):
        root = self.project()
        h = HOSTILE
        self.small_audit(root)

        def change(data):
            data['goals'][1]['title'] = h[0]
            data['surfaces'][1]['name'] = h[0]
            data['surfaces'][2]['name'] = h[1]
            data['surfaces'][2]['excluded'] = h[2]
            for f in data['flows']:
                if f['id'] in ('F2', 'F3'):
                    f['title'] = h[1]
                    f['surfaces'] = [h[0]]
        self.registry(root, change)
        evil = '.clickthrough/runs/run-y/evidence/att1F2/x"><img src=x onerror=alert(1)>.png'
        r = self.receipt(root, 'F2', 'run-y', assertions=[{'expected': h[0], 'observed': h[1], 'passed': True, 'case_ids': [h[2]]}],
                         extra={'tool': h[0], 'steps': [{'do': h[1], 'saw': h[2]}], 'environment': {'target': h[0], 'description': h[1]},
                                'command': [h[0], h[1]], 'outcome_checks': {'skipped': h[2], 'claimed_by_test_only': [h[0]],
                                                                          'probes': [{'id': h[1], 'kind': h[2], 'backs': h[0], 'verdict': h[1]}]}},
                         files={evil: PNG, '.clickthrough/runs/run-y/evidence/att1F2/<b>trace</b>.zip': b'PK'})
        self.register(root, 'F2', r, 'run-y', 'pass')
        for run in ('run-y', 'run-x'):
            self.seal(root, run, 'r1.json', {'review_id': 'rev-' + run, 'kind': 'evidence', 'packet': {'product': {}},
                                             'reviewer': {'harness': h[0], 'model': h[1], 'fresh_session': True},
                                             'findings': [{'id': h[2], 'target': t, 'kind': h[0], 'severity': h[1], 'statement': h[2],
                                                           'state': 'open', 'history': [{'state': 'open'}]} for t in ('F2', 'F3', h[0])]})
        page = self.generate(root)
        self.assert_safe(page, root)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', page)
        self.assertNotIn('onerror=alert(1)>', page)
        self.assertNotIn('<b>trace</b>', page)
        names = {t for t, _ in Tags(page).tags}
        self.assertFalse(names & {'script', 'iframe', 'object', 'embed', 'form', 'b', 'input', 'button'}, names)
        self.assertIn('Review findings not tied to a flow', page)

    def test_receipt_text_is_redacted_like_export(self):
        root = self.project()
        self.small_audit(root)
        secret = {'expected': 'sent Authorization: Bearer abcdef123456secret', 'observed': 'url https://x.test/?token=hunter2value&a=1',
                  'passed': True}
        r = self.receipt(root, 'F3', 'run-x', assertions=[secret],
                         extra={'command': ['curl', '-H', 'Authorization: Bearer abcdef123456secret'],
                                'environment': {'target': 'local', 'description': 'api_key=hunter2value'}})
        self.register(root, 'F3', r, 'run-x', 'pass')
        self.seal(root, 'run-x', 'r1.json', {
            'review_id': 'rev1', 'kind': 'evidence', 'packet': {'product': {}}, 'reviewer': {'harness': 'h'},
            'findings': [{'id': 'R1', 'target': 'F3', 'kind': 'other', 'severity': 'low', 'state': 'open',
                          'statement': 'saw password: hunter2value on screen', 'history': [{'state': 'open'}]}]})
        page = self.generate(root)
        for leaked in ('abcdef123456secret', 'hunter2value'):
            self.assertNotIn(leaked, page)
        self.assertIn('&lt;redacted&gt;', page)

    def test_images_are_shown_only_when_they_are_this_runs_unchanged_captures(self):
        root = self.project()
        self.small_audit(root)
        outside = root.parent / 'outside.png'
        outside.write_bytes(PNG)
        run = '.clickthrough/runs/run-z/evidence/att1F2'
        r = self.receipt(root, 'F2', 'run-z', files={f'{run}/good.png': PNG, f'{run}/fake.png': b'this is text, not a png',
                                                      f'{run}/changed.png': PNG})
        (root / run / 'changed.png').write_bytes(PNG + b'1')            # edited after the receipt hashed it
        (root / 'elsewhere.png').write_bytes(PNG)
        (root / run / 'link.png').symlink_to(outside)                    # points outside the project
        (root / run / 'inside.png').symlink_to(root / 'elsewhere.png')   # inside the project, outside this run
        receipt = json.loads((root / r).read_text())
        for rel in (f'{run}/link.png', f'{run}/inside.png', 'elsewhere.png', '../outside.png'):
            receipt['artifacts'].append({'path': rel, 'sha256': hashlib.sha256(PNG).hexdigest()})
        (root / r).write_text(json.dumps(receipt))
        self.register(root, 'F2', r, 'run-z', 'pass')
        page = self.generate(root)
        self.assert_safe(page, root)
        shown = [a['src'] for a in Tags(page).named('img') if 'run-z' in a['src']]
        self.assertEqual(len(shown), 1, shown)
        self.assertTrue(shown[0].endswith('good.png'))
        self.assertGreaterEqual(page.count('not shown as an image'), 6)
        self.assertIn('changed since it was recorded', page)

    def test_review_findings_for_the_run_are_shown_and_tampered_records_are_not_trusted(self):
        root = self.project()
        self.small_audit(root)

        def finding(ident, target, statement):
            return {'id': ident, 'target': target, 'kind': 'unsupported_pass', 'severity': 'high', 'statement': statement,
                    'state': 'open', 'history': [{'state': 'open'}]}
        record = {'review_id': 'rev1', 'kind': 'evidence', 'packet': {'product': {}},
                  'reviewer': {'harness': 'h', 'model': 'm', 'fresh_session': True},
                  'findings': [finding('R1', 'F3', 'the failure has no screenshot'), finding('R2', 'F2', 'a different flow')]}
        self.seal(root, 'run-x', 'ok.json', record)
        self.seal(root, 'run-x', 'bad.json', dict(record, review_id='rev2', findings=[finding('R9', 'F3', 'forged statement')]))
        bad = root / '.clickthrough/runs/run-x/reviews/bad.json'
        edited = json.loads(bad.read_text())
        edited['findings'][0]['statement'] = 'edited after sealing'
        bad.write_text(json.dumps(edited))
        page = self.generate(root)
        f3 = page[page.index('<strong>F3</strong>: Saves the task'):]
        f3 = f3[:f3.index('</details>')]
        self.assertIn('rev1:R1', f3)
        self.assertIn('the failure has no screenshot', f3)
        self.assertNotIn('a different flow', f3)
        self.assertIn('review record bad.json is unusable', page)
        self.assertNotIn('edited after sealing', page)
        self.assertNotIn('forged statement', page)

    def test_history_strip_stability_and_latest_two_runs_when_product_changed(self):
        root = self.project()
        self.add_flows(root, [{'id': 'F2'}, {'id': 'F3'}, {'id': 'F4'}])
        # run-a on product A, run-b on product B. F2 fails after the product changed; F3 also after its test changed; F4 stays green.
        self.receipt(root, 'F2', 'run-a', product='a' * 64, at='2098-01-01T00:00:00+00:00')
        self.receipt(root, 'F3', 'run-a', product='a' * 64, at='2098-01-01T00:00:01+00:00', test='1' * 64)
        self.receipt(root, 'F4', 'run-a', product='a' * 64, at='2098-01-01T00:00:02+00:00')
        self.receipt(root, 'F2', 'run-b', status='fail', product='b' * 64, at='2098-02-01T00:00:00+00:00')
        self.receipt(root, 'F3', 'run-b', status='fail', product='b' * 64, at='2098-02-01T00:00:01+00:00', test='2' * 64)
        self.receipt(root, 'F4', 'run-b', product='b' * 64, at='2098-02-01T00:00:02+00:00')
        page = self.generate(root)
        history = page[page.index('id="history"'):]
        self.assertIn('Previous run <code class="wrap">run-a</code>', history)
        self.assertIn('latest run <code class="wrap">run-b</code>', history)
        self.assertIn('2 changed status, 1 did not', history)
        rows = dict(re.findall(r'<tr><td>(F\d)</td><td><strong>PASS</strong> \(executed\)</td>'
                               r'<td><strong>FAIL</strong> \(executed\)</td>(.*?)</tr>', history))
        self.assertEqual(set(rows), {'F2', 'F3'})
        self.assertIn('<td>yes</td><td>no</td><td class="wrap">changed: product</td>', rows['F2'])
        self.assertIn('<td>yes</td><td>yes</td><td class="wrap">changed: product, test</td>', rows['F3'])
        self.assertIn('<span class="cell c-pass" title="run-a', history)
        self.assertIn('<span class="cell c-fail" title="run-b', history)
        self.assertIn('<strong>failing</strong>', history)

    def test_history_says_flaky_when_nothing_but_the_result_changed(self):
        root = self.project()
        self.add_flows(root, [{'id': 'F2'}])
        self.receipt(root, 'F2', 'run-a', at='2098-01-01T00:00:00+00:00')
        self.receipt(root, 'F2', 'run-b', status='fail', at='2098-02-01T00:00:00+00:00')
        page = self.generate(root)
        history = page[page.index('id="history"'):]
        self.assertIn('same product, same test, same evidence source, different result: flaky', history)
        self.assertIn('<td>no</td><td>no</td>', history)
        self.assertIn('<strong>flaky</strong>', history)

    def test_history_never_counts_an_invalid_receipt(self):
        root = self.project()
        self.add_flows(root, [{'id': 'F2'}])
        r = self.receipt(root, 'F2', 'run-a', at='2098-01-01T00:00:00+00:00')
        (root / r).with_name('output.txt').write_text('edited after the run')   # its hash no longer matches
        page = self.generate(root)
        history = page[page.index('id="history"'):]
        self.assertIn('invalid receipt(s), not counted', history)
        self.assertNotIn('<span class="cell c-pass" title="run-a', history)

    def test_empty_audits_render_all_three_views(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for text in (None, yaml.safe_dump({'version': 2, 'flows': [], 'goals': [], 'surfaces': []})):
                if text:
                    (root / '.clickthrough/flows.yaml').write_text(text)
                page = self.generate(root)
                for title in ('Flow map', 'Evidence viewer', 'History'):
                    self.assertIn(f'<h2>{title}</h2>', page)
                self.assertIn('No goals or flows registered', page)
                self.assertIn('Every registered surface is used by at least one flow', page)
                self.assertIn('No run with a valid receipt is on record', page)
                self.assertNotIn('class="verdict ok"', page)
                self.assertNotIn('<script', page.lower())
                self.assertEqual(Tags(page).named('svg'), [])

    def test_150_flow_audit_is_grouped_collapsed_and_complete(self):
        root = self.project()
        goals = [{'id': f'GX{n}', 'title': f'Goal {n}'} for n in range(5)]
        statuses = ['untested', 'blocked', 'likely_broken', 'unverified', 'untested']
        specs = [{'id': f'FX{n:03d}', 'goal': f'GX{n % 5}', 'title': f'Flow number {n}', 'status': statuses[n % 5]} for n in range(149)]
        self.add_flows(root, specs, goals=goals)
        for n in range(0, 149, 7):                                   # some recorded history, mixed
            self.receipt(root, f'FX{n:03d}', 'run-a', at='2098-01-01T00:00:00+00:00', product='a' * 64)
            self.receipt(root, f'FX{n:03d}', 'run-b', status='fail' if n % 2 else 'pass', at='2098-02-01T00:00:00+00:00', product='b' * 64)
        page = self.generate(root)
        self.assert_safe(page, root)
        self.assertEqual(self.checker(root)['coverage']['total'], 150)
        self.assertEqual(page.count('<svg'), 6)                      # five new goals, plus G1 holding F1
        for n in range(149):
            self.assertIn(f'<title>FX{n:03d}: Flow number {n} [', page)            # on the map
            self.assertIn(f'<strong>FX{n:03d}</strong>: Flow number {n}', page)    # in the evidence viewer
        # Above the size limit every group starts collapsed; in a small audit they start open.
        opened = [a for t, a in Tags(page).tags if t == 'details' and 'open' in a]
        self.assertEqual(opened, [])
        self.assertRegex(page, r'Goal 0</strong> <span class="muted">\(30 flows: ')
        self.assertIn('Latest two runs compared', page)
        self.assertRegex(page, r'\d+ changed status, \d+ did not')
        self.assertIn('<details open>', self.generate(self.project()))

    def test_images_resolve_from_a_nested_output_folder(self):
        root = self.project()
        self.small_audit(root)
        out = subprocess.run([sys.executable, DASHBOARD, '--project', str(root), '--out', '.clickthrough/runs/reports/deep/audit.html'],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        page = (root / '.clickthrough/runs/reports/deep/audit.html').read_text()
        images = Tags(page).named('img')
        self.assertEqual(len(images), 4)
        for a in images:
            self.assertTrue((root / '.clickthrough/runs/reports/deep' / unquote(a['src'])).resolve().is_file())

    def test_csp_keeps_its_deny_by_default_form(self):
        page = self.generate(self.project())
        content = re.search(r'Content-Security-Policy" content="([^"]*)"', page).group(1)
        self.assertEqual(content, CSP)
        self.assertNotRegex(content, r'script-src|connect-src|frame-src|object-src|\*|http')


class QualifiedReadyTest(unittest.TestCase):
    """A READY that carries a note ("READY (1 lower-priority flow failing: F2)") is shown as READY."""

    def test_a_qualified_ready_is_green(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('ct_dashboard_module', DASHBOARD)
        dashboard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dashboard)
        current = {'commit': 'abc1234', 'product_sha256': '0' * 64}
        verdict = 'READY (1 lower-priority flow failing: F2)'
        page = dashboard.verdict_section({'verdict': verdict, 'errors': [], 'exit_code': 0}, current, 'now')
        self.assertIn('class="verdict ok">' + html_escape(verdict) + '<', page)
        self.assertIn('Reported by ct-check.py with no errors.', page)
        for check in ({'verdict': verdict, 'errors': ['bad'], 'exit_code': 1},
                      {'verdict': 'CANNOT TELL (flaky on this product and test: F1)', 'errors': [], 'exit_code': 2}):
            page = dashboard.verdict_section(check, current, 'now')
            self.assertNotIn('class="verdict ok"', page)


if __name__ == '__main__':
    unittest.main()
