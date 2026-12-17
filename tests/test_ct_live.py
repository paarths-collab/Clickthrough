"""Read-only live checks with recorded consent (scripts/ct-live.py, docs/live-checks.md).

Every check here runs against a local HTTP server started by the test, never a real site. The tests that
drive Chromium need Playwright with Chromium in the Python that runs them, or in the Python named by
CT_BROWSER_PYTHON; without one they are skipped, and say so.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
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
from unittest import mock
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'
SCRIPT = SCRIPTS / 'ct-live.py'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
spec = importlib.util.spec_from_file_location('ct_live_under_test', SCRIPT)
live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live)
import ct_core  # noqa: E402

BROWSER_PYTHON = os.environ.get('CT_BROWSER_PYTHON') or sys.executable
WRITES = ('POST', 'PUT', 'DELETE', 'PATCH')

PAGE = b'''<!doctype html><html lang="en"><head><title>Home</title></head><body><main>
<h1>Home</h1>
<a href="/ok">ok</a> <a href="/missing">missing</a> <a href="/private/secret">private</a>
<a href="/redirect">redirect</a> <a href="/no-head">no head</a> <a href="https://other.invalid/x">other</a>
<a href="/ok#part">same page, other fragment</a>
<form><label>Email <input type="email" autocomplete="email" value="person@example.com"></label></form>
<p><input id="pw" type="password" aria-label="Password" value="hunter22"
  style="display:block;width:300px;height:80px;background:#00ff00;border:0"></p>
<div id="mine" class="mine" style="width:300px;height:80px;background:#00ff00">account 1234</div>
<div id="shown" style="width:300px;height:80px;background:#0000ff">not sensitive</div>
</main></body></html>'''

WRITES_PAGE = b'''<!doctype html><html lang="en"><head><title>Writes</title></head><body><main><h1>Writes</h1>
<form id="post" method="post" action="/form-post"><input name="a" value="1"></form>
<form id="get" method="get" action="/form-get"><input name="q" value="1"></form>
<script>
fetch('/api/items', {method: 'POST', body: '{}'}).catch(() => {});
fetch('/api/items/1', {method: 'PUT', body: '{}'}).catch(() => {});
fetch('/api/items/1', {method: 'DELETE'}).catch(() => {});
const x = new XMLHttpRequest(); x.open('PATCH', '/api/items/1'); x.send('{}');
navigator.sendBeacon('/beacon', 'b');
try { new WebSocket('ws://' + location.host + '/socket'); } catch (e) {}
document.getElementById('post').submit();
document.getElementById('get').requestSubmit();
setTimeout(() => { location.href = '/elsewhere'; }, 100);
window.open('/popup');
console.error('page says something broke');
</script></main></body></html>'''

SHARED_WORKER_PAGE = b'''<!doctype html><html lang="en"><head><title>Shared</title></head><body><main><h1>Shared</h1>
<script>
try { new SharedWorker('/sw.js'); } catch (e) {}
const frame = document.createElement('iframe');
document.body.appendChild(frame);
try { new frame.contentWindow.SharedWorker('/sw.js?frame'); } catch (e) {}
</script></main></body></html>'''
SHARED_WORKER_JS = (b"fetch('/shared-post', {method: 'POST', body: 'x'}).catch(() => {});\n"
                    b"fetch('/shared-del', {method: 'DELETE'}).catch(() => {});\n")


class Site:
    """A local site that records every request it receives."""

    def __init__(self, robots=b'User-agent: *\nDisallow: /private\n', robots_status=200):
        self.robots, self.robots_status = robots, robots_status
        self.down = False       # True: every request answers 500
        self.requests = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, status, body=b'', kind='text/html', headers=()):
                self.send_response(status)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(body)))
                for name, value in headers:
                    self.send_header(name, value)
                self.end_headers()
                if self.command != 'HEAD':
                    self.wfile.write(body)

            def handle_any(self):
                site.requests.append((self.command, self.path, time.monotonic(), self.headers.get('User-Agent', '')))
                length = int(self.headers.get('Content-Length') or 0)
                if length:
                    self.rfile.read(length)
                path = self.path.split('?')[0]
                if site.down:
                    return self.answer(500, b'down')
                if self.command not in ('GET', 'HEAD'):
                    return self.answer(200, b'written')
                if path == '/robots.txt':
                    return self.answer(site.robots_status, site.robots, 'text/plain')
                if path == '/':
                    return self.answer(200, PAGE)
                if path == '/writes':
                    return self.answer(200, WRITES_PAGE)
                if path == '/shared':
                    return self.answer(200, SHARED_WORKER_PAGE)
                if path == '/sw.js':
                    return self.answer(200, SHARED_WORKER_JS, 'text/javascript')
                if path in ('/ok', '/elsewhere', '/form-get', '/private/secret') or path.startswith('/link'):
                    return self.answer(200, b'<!doctype html><html lang="en"><title>t</title><main>ok</main></html>')
                if path == '/redirect':
                    return self.answer(302, headers=[('Location', '/ok')])
                if path == '/no-head':
                    return self.answer(405 if self.command == 'HEAD' else 200, b'fine')
                return self.answer(404, b'not found')

            do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = handle_any

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def paths(self, method=None):
        return [p for m, p, _, _ in self.requests if method is None or m == method]


def env():
    return {**os.environ, 'no_proxy': '127.0.0.1,localhost', 'NO_PROXY': '127.0.0.1,localhost'}


def run_live(root, *args, python=sys.executable):
    return subprocess.run([python, str(SCRIPT), '--project', str(root), *args], capture_output=True, text=True,
                          env=env(), timeout=240)


def png_pixels(data):
    """The (r, g, b) pixels of an 8-bit RGB or RGBA, non-interlaced PNG (as Chromium writes screenshots)."""
    assert data.startswith(b'\x89PNG\r\n\x1a\n')
    pos, idat = 8, b''
    while pos < len(data):
        size = int.from_bytes(data[pos:pos + 4], 'big')
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + size]
        if kind == b'IHDR':
            width, height = int.from_bytes(body[:4], 'big'), int.from_bytes(body[4:8], 'big')
            depth, color, interlace = body[8], body[9], body[12]
            assert depth == 8 and color in (2, 6) and interlace == 0, (depth, color, interlace)
            step = 3 if color == 2 else 4
        elif kind == b'IDAT':
            idat += body
        pos += 12 + size
    raw, stride, previous, pixels = zlib.decompress(idat), width * step, bytearray(width * step), []
    for row in range(height):
        start = row * (stride + 1)
        kind, line = raw[start], bytearray(raw[start + 1:start + 1 + stride])
        for i in range(stride):
            left = line[i - step] if i >= step else 0
            up, corner = previous[i], previous[i - step] if i >= step else 0
            if kind == 1:
                line[i] = (line[i] + left) & 255
            elif kind == 2:
                line[i] = (line[i] + up) & 255
            elif kind == 3:
                line[i] = (line[i] + (left + up) // 2) & 255
            elif kind == 4:
                guess = left + up - corner
                best = min((abs(guess - left), 0, left), (abs(guess - up), 1, up), (abs(guess - corner), 2, corner))[2]
                line[i] = (line[i] + best) & 255
        pixels += [tuple(line[i:i + 3]) for i in range(0, stride, step)]
        previous = line
    return pixels


def tomorrow():
    return (datetime.now(timezone.utc) + timedelta(days=2)).strftime('%Y-%m-%d')


class Project(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / '.clickthrough').mkdir()
        self.site = Site()
        self.addCleanup(self.site.close)

    def consent(self, origin=None, expires=None):
        out = run_live(self.root, 'consent', '--origin', origin or self.site.origin, '--by', 'Site Owner',
                       '--scope', 'read-only', '--expires', expires or tomorrow())
        self.assertEqual(out.returncode, 0, out.stderr)
        return out

    def write_record(self, **changes):
        """A hashed record written as the consent command would, with other times (for expiry tests)."""
        now = datetime.now(timezone.utc)
        record = live.make_record(self.site.origin, 'Site Owner', 'read-only', now + timedelta(days=1), now)
        record.update(changes)
        record['hash'] = live.record_hash(record)
        live.write_consents(self.root, [record])
        return record


class ConsentTest(Project):
    def test_consent_writes_a_hashed_record_for_one_origin(self):
        out = self.consent(self.site.origin + '/')
        data = yaml.safe_load((self.root / '.clickthrough/live/consent.yaml').read_text())
        [record] = data['consents']
        self.assertEqual(set(record), {'origin', 'by', 'scope', 'created', 'expires', 'statement', 'hash'})
        self.assertEqual((record['origin'], record['by'], record['scope']), (self.site.origin, 'Site Owner', 'read-only'))
        self.assertEqual(record['hash'], live.record_hash(record))
        self.assertTrue(record['expires'].endswith('T00:00:00Z'))
        self.assertIn('cannot verify', out.stdout)
        listing = run_live(self.root, 'consents')
        self.assertIn(f'{self.site.origin}: allows read-only checks until', listing.stdout)
        self.assertEqual(self.site.requests, [])   # recording consent sends nothing

    def test_clickthrough_live_runs_this_tool(self):
        out = subprocess.run([sys.executable, '-m', 'clickthrough', 'live', '--project', str(self.root), 'consent',
                              '--origin', self.site.origin, '--by', 'Site Owner', '--scope', 'read-only',
                              '--expires', tomorrow()], capture_output=True, text=True,
                             env={**env(), 'PYTHONPATH': str(ROOT / 'src')}, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue((self.root / '.clickthrough/live/consent.yaml').is_file())

    def test_consent_refuses_bad_input(self):
        past = (datetime.now(timezone.utc) - timedelta(days=1)).strftime('%Y-%m-%d')
        far = (datetime.now(timezone.utc) + timedelta(days=400)).strftime('%Y-%m-%d')
        for origin, scope, expires, says in ((self.site.origin, 'read-only', past, 'not in the future'),
                                             (self.site.origin, 'read-only', far, 'at most 366 days'),
                                             (self.site.origin + '/shop', 'read-only', tomorrow(), 'no path'),
                                             ('ftp://example.com', 'read-only', tomorrow(), 'http:// or https://'),
                                             ('https://u:p@example.com', 'read-only', tomorrow(), 'no user name'),
                                             (self.site.origin, 'read-write', tomorrow(), 'invalid choice')):
            with self.subTest(origin=origin, scope=scope, expires=expires):
                out = run_live(self.root, 'consent', '--origin', origin, '--by', 'X', '--scope', scope, '--expires', expires)
                self.assertEqual(out.returncode, 2)
                self.assertIn(says, out.stderr)
        self.assertFalse((self.root / '.clickthrough/live/consent.yaml').exists())

    def test_origins_are_compared_exactly_after_normalising(self):
        self.assertEqual(live.normalize_origin('HTTPS://Example.COM:443/'), 'https://example.com')
        self.assertEqual(live.normalize_origin('http://example.com:8080'), 'http://example.com:8080')
        self.assertNotEqual(live.normalize_origin('http://example.com'), live.normalize_origin('https://example.com'))

    def test_check_refuses_without_consent_and_sends_nothing(self):
        out = run_live(self.root, 'check', '--origin', self.site.origin)
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn('no consent is recorded for ' + self.site.origin, out.stderr)
        self.assertEqual(self.site.requests, [])
        self.assertFalse((self.root / '.clickthrough/live/checks').exists())

    def test_check_refuses_expired_consent(self):
        now = datetime.now(timezone.utc)
        self.write_record(created=live.iso(now - timedelta(days=10)), expires=live.iso(now - timedelta(seconds=1)))
        out = run_live(self.root, 'check', '--origin', self.site.origin)
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn('it expired at', out.stderr)
        self.assertEqual(self.site.requests, [])
        self.assertIn('does not allow checks: it expired', run_live(self.root, 'consents').stdout)

    def test_check_refuses_consent_for_another_origin(self):
        other_port = self.site.origin.rsplit(':', 1)[0] + ':1'
        for origin in (other_port, self.site.origin.replace('http://', 'https://'), 'http://localhost:'
                       + self.site.origin.rsplit(':', 1)[1]):
            with self.subTest(consented=origin):
                self.consent(origin)
                out = run_live(self.root, 'check', '--origin', self.site.origin)
                self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
                self.assertIn('consent covers one exact origin', out.stderr)
                run_live(self.root, 'revoke', '--origin', origin)
        self.assertEqual(self.site.requests, [])

    def test_check_refuses_an_edited_record(self):
        self.consent()
        path = self.root / '.clickthrough/live/consent.yaml'
        data = yaml.safe_load(path.read_text())
        data['consents'][0]['expires'] = '2099-01-01T00:00:00Z'      # stretched by hand
        path.write_text(yaml.safe_dump(data))
        out = run_live(self.root, 'check', '--origin', self.site.origin)
        self.assertEqual(out.returncode, 2)
        self.assertIn('edited after it was written', out.stderr)
        self.assertEqual(self.site.requests, [])

    def test_a_hand_made_record_longer_than_the_cap_is_refused(self):
        # The hash has no key: a record written by hand hashes correctly. Its length is checked when it is read.
        self.write_record(expires='2036-01-01T00:00:00Z')
        out = run_live(self.root, 'check', '--origin', self.site.origin)
        self.assertEqual(out.returncode, 2, out.stdout)
        self.assertIn('lasts more than 366 days', out.stderr)
        self.assertEqual(self.site.requests, [])
        now = datetime.now(timezone.utc)
        within = live.make_record(self.site.origin, 'Site Owner', 'read-only',
                                  live.parse_expires((now + timedelta(days=365)).strftime('%Y-%m-%d'), now), now)
        self.assertIsNone(live.consent_problem(within, self.site.origin, now))

    def test_revoke_removes_consent(self):
        self.consent()
        self.assertEqual(run_live(self.root, 'revoke', '--origin', self.site.origin).returncode, 0)
        out = run_live(self.root, 'check', '--origin', self.site.origin)
        self.assertEqual(out.returncode, 2)
        self.assertEqual(self.site.requests, [])

    @unittest.skipUnless(hasattr(os, 'symlink'), 'no symlinks')
    def test_consent_is_never_written_through_a_symlink(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (self.root / '.clickthrough/live').symlink_to(outside)
        out = run_live(self.root, 'consent', '--origin', self.site.origin, '--by', 'X', '--scope', 'read-only',
                       '--expires', tomorrow())
        self.assertEqual(out.returncode, 2)
        self.assertEqual(list(outside.iterdir()), [])


class RobotsAndRateTest(Project):
    def limiter(self, interval=0.3):
        return live.RateLimit(interval)

    def test_robots_disallow_is_respected_for_links(self):
        robots = live.Robots(self.site.origin, self.limiter(0.01))
        links = [self.site.origin + p for p in ('/ok', '/private/secret', '/missing', '/redirect', '/no-head')]
        results = {r['url'].rsplit('/', 1)[-1]: r for r in live.check_links(links, self.site.origin, robots,
                                                                               self.limiter(0.01), 100)}
        self.assertEqual(results['secret']['result'], 'not checked: robots.txt disallows it')
        self.assertNotIn('/private/secret', self.site.paths())
        self.assertEqual(results['ok']['result'], 'ok')
        self.assertEqual((results['missing']['result'], results['missing']['status']), ('broken', 404))
        self.assertEqual(results['redirect']['result'], 'redirect (not followed)')
        self.assertEqual((results['no-head']['method'], results['no-head']['result']), ('GET', 'ok'))
        self.assertEqual(set(self.site.paths()) - {'/robots.txt', '/ok', '/missing', '/redirect', '/no-head'}, set())
        self.assertTrue(all(ua.startswith(live.ROBOTS_AGENT) for _, _, _, ua in self.site.requests))

    def test_robots_status_rules(self):
        for status, body, allowed in ((404, b'', True), (403, b'', False), (500, b'', False),
                                      (200, b'User-agent: ClickthroughLiveCheck\nDisallow: /\n', False),
                                      (200, b'User-agent: other\nDisallow: /\n', True)):
            with self.subTest(status=status, body=body):
                self.site.robots_status, self.site.robots = status, body
                robots = live.Robots(self.site.origin, self.limiter(0.01))
                self.assertEqual(robots.allows(self.site.origin + '/ok'), allowed, robots.rule)
        self.site.close()
        unreachable = live.Robots(self.site.origin, self.limiter(0.01))
        self.assertFalse(unreachable.allows(self.site.origin + '/ok'))
        self.assertIn('could not be read', unreachable.rule)

    def test_crawl_delay_is_read(self):
        self.site.robots = b'User-agent: *\nCrawl-delay: 2\n'
        self.assertEqual(live.Robots(self.site.origin, self.limiter(0.01)).crawl_delay, 2.0)

    def test_rate_limit_spaces_requests(self):
        clock = [0.0]
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            clock[0] += seconds
        limit = live.RateLimit(1.5, clock=lambda: clock[0], sleep=sleep)
        limit.wait()
        clock[0] += 0.5
        limit.wait()
        limit.wait()
        self.assertEqual(slept, [1.0, 1.5])
        self.assertEqual(limit.count, 3)

    def test_rate_limit_is_enforced_on_real_requests(self):
        limiter = self.limiter(0.3)
        robots = live.Robots(self.site.origin, limiter)
        links = [f'{self.site.origin}/link{i}' for i in range(5)]
        live.check_links(links, self.site.origin, robots, limiter, 100)
        times = [t for _, _, t, _ in self.site.requests]
        self.assertEqual(len(times), 6)
        gaps = [b - a for a, b in zip(times, times[1:])]
        self.assertGreaterEqual(min(gaps), 0.28, gaps)

    def test_max_links_caps_link_checks(self):
        limiter = self.limiter(0.01)
        robots = live.Robots(self.site.origin, limiter)
        results = live.check_links([f'{self.site.origin}/link{i}' for i in range(5)], self.site.origin, robots, limiter, 2)
        self.assertEqual([r['result'] for r in results].count('ok'), 2)
        self.assertEqual(len(self.site.paths('HEAD')), 2)

    def test_interval_below_the_floor_is_refused_before_any_request(self):
        self.consent()
        out = run_live(self.root, 'check', '--origin', self.site.origin, '--interval', '0.01')
        self.assertEqual(out.returncode, 2)
        self.assertIn('at least 0.25 seconds', out.stderr)
        self.assertEqual(self.site.requests, [])


class NothingCheckedTest(Project):
    """A site that is down, or a run that loads no page, is never reported as 'no problems found'. The browser is a
    stand-in here: no page is loaded in these runs, so only the check's own robots.txt request reaches the site."""

    def run_check(self, origin):
        self.consent(origin)
        sync_api = mock.MagicMock()
        sync_api.sync_playwright.return_value.__enter__.return_value.chromium.launch.return_value.new_page \
            .return_value.evaluate.return_value = 'Agent'
        out = []
        with mock.patch.dict(sys.modules, {'playwright': mock.MagicMock(), 'playwright.sync_api': sync_api}), \
                mock.patch('builtins.print', lambda *a, **k: out.append(' '.join(map(str, a)))):
            code = live.main(['--project', str(self.root), 'check', '--origin', origin, '--interval', '0.25', '--json'])
        return code, json.loads('\n'.join(out))

    def test_an_unreachable_origin_is_not_a_pass(self):
        self.site.close()
        code, report = self.run_check(self.site.origin)
        self.assertEqual(code, 1)
        self.assertEqual(report['outcome'], 'problems found')
        self.assertTrue(any(p.startswith('robots.txt could not be read') for p in report['problems']), report['problems'])
        self.assertIn('no page was loaded: nothing on the site was checked', report['problems'])

    def test_a_site_answering_500_is_not_a_pass(self):
        for down in (False, True):          # robots.txt answers 500; then every request does
            with self.subTest(down=down):
                self.site.robots_status, self.site.down = 500, down
                code, report = self.run_check(self.site.origin)
                self.assertEqual(code, 1)
                self.assertTrue(any('robots.txt could not be read' in p and 'HTTP 500' in p for p in report['problems']),
                                report['problems'])
                self.assertIn('no page was loaded: nothing on the site was checked', report['problems'])
                self.assertEqual(report['pages'][0]['result'], 'not loaded: robots.txt disallows it')

    def test_a_run_that_loads_no_page_is_not_a_pass(self):
        self.site.robots = b'User-agent: *\nDisallow: /\n'
        code, report = self.run_check(self.site.origin)
        self.assertEqual(code, 1)
        self.assertEqual(report['problems'], ['no page was loaded: nothing on the site was checked'])
        self.assertEqual(self.site.paths(), ['/robots.txt'])

    def test_no_report_folder_is_left_when_the_browser_cannot_start(self):
        self.consent()
        sync_api = mock.MagicMock()
        sync_api.sync_playwright.return_value.__enter__.return_value.chromium.launch.side_effect = RuntimeError('no')
        with mock.patch.dict(sys.modules, {'playwright': mock.MagicMock(), 'playwright.sync_api': sync_api}), \
                mock.patch('sys.stderr'):
            code = live.main(['--project', str(self.root), 'check', '--origin', self.site.origin, '--interval', '0.25'])
        self.assertEqual(code, 2)
        checks = self.root / '.clickthrough/live/checks'
        self.assertEqual(list(checks.iterdir()) if checks.exists() else [], [])


class NeverEvidenceTest(unittest.TestCase):
    """Live check results cannot make READY: not as a receipt, an artifact, observations or a capture."""

    @classmethod
    def setUpClass(cls):
        from test_ct_mcp import build_project
        cls.tmp = tempfile.TemporaryDirectory()
        cls.template = Path(cls.tmp.name).resolve() / 'template'
        cls.template.mkdir()
        build_project(cls.template)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / 'p'
        shutil.copytree(self.template, self.root, symlinks=True)
        self.registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        self.last = self.registry['flows'][0]['last_run']

    def check(self):
        out = subprocess.run([sys.executable, str(SCRIPTS / 'ct-check.py'), '--file', str(self.root / '.clickthrough/flows.yaml'),
                              '--json', '--require-ready'], capture_output=True, text=True)
        return out.returncode, json.loads(out.stdout)

    def save(self, registry):
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))

    def test_a_receipt_under_live_cannot_make_ready(self):
        code, report = self.check()
        self.assertEqual((code, report['verdict']), (0, 'READY'))    # the fixture is READY to begin with
        folder = self.root / '.clickthrough/live/checks/x'
        folder.mkdir(parents=True)
        (folder / 'result.json').write_bytes((self.root / self.last['result']).read_bytes())
        self.save(dict(self.registry, flows=[dict(self.registry['flows'][0],
                                                  last_run=dict(self.last, result='.clickthrough/live/checks/x/result.json'))]))
        code, report = self.check()
        self.assertNotEqual(code, 0)
        self.assertNotEqual(report['verdict'], 'READY')
        self.assertTrue(any('.clickthrough/live/' in e and 'never journey evidence' in e for e in report['errors']), report['errors'])

    def test_an_artifact_under_live_cannot_make_ready(self):
        shot = self.root / '.clickthrough/live/checks/x/page-1.png'
        shot.parent.mkdir(parents=True)
        shot.write_bytes(live.mark_png(png()))
        receipt_path = self.root / self.last['result']
        receipt = json.loads(receipt_path.read_text())
        receipt['artifacts'].append({'path': '.clickthrough/live/checks/x/page-1.png',
                                     'sha256': hashlib.sha256(shot.read_bytes()).hexdigest()})
        receipt_path.write_text(json.dumps(receipt))
        code, report = self.check()
        self.assertNotEqual(code, 0)
        self.assertNotEqual(report['verdict'], 'READY')
        self.assertTrue(any('.clickthrough/live/' in e for e in report['errors']), report['errors'])

    def test_ct_py_refuses_live_files_and_marked_screenshots(self):
        folder = self.root / '.clickthrough/live/checks/x'
        folder.mkdir(parents=True)
        (folder / 'page-1.png').write_bytes(live.mark_png(png()))
        (folder / 'observations.json').write_text(json.dumps({'tool': 'live', 'steps': [{'do': 'look', 'saw': 'page'}],
                                                              'assertions': [{'expected': 'x', 'observed': 'x', 'passed': True}]}))
        run_id = self.last['run_id']
        # The marked screenshot copied into the run folder is still refused as a capture.
        copy = self.root / '.clickthrough/runs' / run_id / 'copied.png'
        copy.write_bytes((folder / 'page-1.png').read_bytes())
        self.assertIn('live check screenshot', ct_core.capture_problem(self.root, run_id, str(copy.relative_to(self.root))))
        plain = self.root / '.clickthrough/runs' / run_id / 'plain.png'
        plain.write_bytes(png())
        self.assertIsNone(ct_core.capture_problem(self.root, run_id, str(plain.relative_to(self.root))))
        common = ['--flow', 'F1', '--run-id', run_id, '--target', 'local', '--environment', 'local']
        # Recorded as the capture of an agent-reported pass, the copy is not a capture: the pass is refused.
        walk = self.root / '.clickthrough/runs' / run_id / 'walk.json'
        walk.write_text(json.dumps({'tool': 'browser', 'steps': [{'do': 'look', 'saw': 'page'}],
                                                         'assertions': [{'expected': 'x', 'observed': 'x', 'passed': True}]}))
        out = subprocess.run([sys.executable, str(SCRIPTS / 'ct.py'), '--project', str(self.root), 'record', *common,
                              '--observations', str(walk.relative_to(self.root)), '--artifact', str(copy.relative_to(self.root))],
                             cwd=self.root, capture_output=True, text=True)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('live check screenshot', out.stderr + out.stdout)
        before = sorted(p for p in (self.root / '.clickthrough/runs').rglob('result.json'))
        for argv, says in ((['record', *common, '--observations', '.clickthrough/live/checks/x/observations.json'], 'never journey evidence'),
                           (['record', *common, '--observations', 'value.txt', '--artifact', '.clickthrough/live/checks/x/page-1.png'],
                            'never journey evidence'),
                           (['run', *common, '--artifact', '.clickthrough/live/checks/x/page-1.png', '--', sys.executable,
                             'clickthrough-tests/F1.py'], 'never journey evidence')):
            with self.subTest(argv=argv[0]):
                out = subprocess.run([sys.executable, str(SCRIPTS / 'ct.py'), '--project', str(self.root), *argv],
                                     cwd=self.root, capture_output=True, text=True)
                self.assertNotEqual(out.returncode, 0)
                self.assertIn(says, out.stderr + out.stdout)
        self.assertEqual(sorted(p for p in (self.root / '.clickthrough/runs').rglob('result.json')), before)

    def test_a_live_check_report_alone_is_not_ready(self):
        """A project whose only result is a live check report: the gate does not see it as a pass."""
        registry = dict(self.registry, flows=[{k: v for k, v in self.registry['flows'][0].items() if k != 'last_run'}])
        registry['flows'][0]['status'] = 'untested'
        self.save(registry)
        folder = self.root / '.clickthrough/live/checks/x'
        folder.mkdir(parents=True)
        (folder / 'report.json').write_text(json.dumps({'label': 'live check', 'counts_as_journey_evidence': False,
                                                        'outcome': 'no problems found on the pages and links checked'}))
        code, report = self.check()
        self.assertNotEqual(code, 0)
        self.assertNotEqual(report['verdict'], 'READY')


def png(width=2, height=2):
    import struct
    import zlib
    raw = b''.join(b'\0' + b'\xff\x00\x00' * width for _ in range(height))
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


def browser_available():
    probe = ('from playwright.sync_api import sync_playwright\nimport yaml\n'
             'with sync_playwright() as p:\n    p.chromium.launch().close()\n')
    try:
        return subprocess.run([BROWSER_PYTHON, '-c', probe], capture_output=True, timeout=120).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


BROWSER = browser_available()
NO_BROWSER = ('Playwright with Chromium is not installed in this Python; set CT_BROWSER_PYTHON to a Python that has '
              'them to run the browser tests of live checks')


@unittest.skipUnless(BROWSER, NO_BROWSER)
class BrowserCheckTest(Project):
    def check(self, *args):
        out = run_live(self.root, 'check', '--origin', self.site.origin, '--interval', '0.25', '--settle-ms', '700',
                       '--json', *args, python=BROWSER_PYTHON)
        self.assertIn(out.returncode, (0, 1), out.stdout + out.stderr)
        return out.returncode, json.loads(out.stdout)

    def test_writes_and_form_submissions_are_blocked_and_recorded(self):
        self.consent()
        code, report = self.check('--path', '/writes')
        written = [(m, p) for m, p, _, _ in self.site.requests if m not in ('GET', 'HEAD')]
        self.assertEqual(written, [])                                  # nothing but GET and HEAD reached the site
        self.assertNotIn('/elsewhere', self.site.paths())
        self.assertNotIn('/form-get?q=1', self.site.paths())
        blocked = {(b['kind'], b['method'], b['url'].replace(self.site.origin, '')) for b in report['blocked']}
        for method, path in (('POST', '/api/items'), ('PUT', '/api/items/1'), ('DELETE', '/api/items/1'),
                             ('PATCH', '/api/items/1'), ('POST', '/beacon')):
            self.assertIn(('write request', method, path), blocked)
        forms = {(b['method'], b['url'].replace(self.site.origin, ''), b['via']) for b in report['blocked']
                 if b['kind'] == 'form submission'}
        self.assertIn(('POST', '/form-post', 'form.submit()'), forms)
        self.assertIn(('GET', '/form-get', 'submit event'), forms)
        self.assertIn(('navigation started by the page', 'GET', '/elsewhere'), blocked)
        self.assertIn(('navigation started by the page', 'GET', '/popup'), blocked)
        self.assertNotIn('/popup', self.site.paths())
        self.assertTrue(any(b['kind'] == 'websocket' for b in report['blocked']), report['blocked'])
        # Blocked requests are recorded as blocked, not as failed requests of the site.
        self.assertEqual([e['kind'] for e in report['events']], ['console'], report['events'])
        self.assertTrue(any('page says something broke' in e['message'] for e in report['events'] if e['kind'] == 'console'))
        self.assertEqual(code, 1)

    def test_a_shared_worker_cannot_send_writes(self):
        # Chromium does not pass a SharedWorker's requests through request routing: it is turned off and recorded.
        self.consent()
        code, report = self.check('--path', '/shared')
        self.assertEqual([(m, p) for m, p, _, _ in self.site.requests if m not in ('GET', 'HEAD')], [])
        self.assertNotIn('/sw.js', self.site.paths())
        shared = [b for b in report['blocked'] if b['kind'] == 'shared worker']
        urls = [b['url'].replace(self.site.origin, '') for b in shared]
        self.assertIn('/sw.js', urls, report['blocked'])
        self.assertTrue(all(u.startswith('/sw.js') for u in urls), urls)   # the iframe's attempt, when it is seen
        self.assertEqual(report['pages'][0]['result'], 'loaded')

    def test_pages_links_robots_and_labels(self):
        self.consent()
        code, report = self.check('--path', '/', '--path', '/private/secret', '--screenshots',
                                  '--sensitive-selector', '#mine')
        self.assertEqual((report['label'], report['counts_as_journey_evidence']), ('live check', False))
        home, private = report['pages']
        self.assertEqual((home['result'], home['status']), ('loaded', 200))
        self.assertEqual(private['result'], 'not loaded: robots.txt disallows it')
        self.assertNotIn('/private/secret', self.site.paths())
        links = {r['url'].replace(self.site.origin, ''): r['result'] for r in report['links']}
        self.assertEqual(links['/missing'], 'broken')
        self.assertEqual(links['/ok'], 'ok')
        self.assertEqual(self.site.paths('HEAD').count('/ok'), 1)      # /ok and /ok#part are one link
        self.assertEqual(links['/private/secret'], 'not checked: robots.txt disallows it')
        self.assertFalse(any('other.invalid' in u for u in links))
        self.assertEqual(home['links']['other_origin_not_checked'], 1)
        self.assertEqual(home['accessibility']['result'], 'checked')
        self.assertEqual(code, 1)
        self.assertTrue(any('broken link' in p and '/missing' in p for p in report['problems']))
        folder = self.root / report['folder']
        shot = (folder / 'page-1.png').read_bytes()
        self.assertTrue(ct_core.png_live_mark(shot))
        # Masked: the password field and the --sensitive-selector element (both green on the page) are painted
        # over in the mask colour; the element that is not sensitive (blue) is shown.
        colours = {}
        for pixel in png_pixels(shot):
            colours[pixel] = colours.get(pixel, 0) + 1
        self.assertEqual(colours.get((0, 255, 0), 0), 0)
        self.assertGreaterEqual(colours.get((255, 0, 255), 0), 2 * 300 * 80)
        self.assertGreaterEqual(colours.get((0, 0, 255), 0), 300 * 80 // 2)
        self.assertEqual(json.loads((folder / 'report.json').read_text())['label'], 'live check')
        self.assertIn('checks/', (self.root / '.clickthrough/live/.gitignore').read_text())
        # Paced: requests the check itself makes (robots, pages, links) are at least the interval apart.
        paced = [t for m, p, t, ua in self.site.requests if live.ROBOTS_AGENT in ua and
                 (p in ('/robots.txt', '/') or m == 'HEAD' or p == '/no-head')]
        self.assertGreaterEqual(min(b - a for a, b in zip(paced, paced[1:])), 0.23)


if __name__ == '__main__':
    unittest.main()
