#!/usr/bin/env python3
"""Read-only checks on a live website, with recorded consent (docs/live-checks.md).

Usage:
    clickthrough live consent --origin https://example.com --by NAME --scope read-only --expires DATE
    clickthrough live revoke --origin https://example.com
    clickthrough live consents
    clickthrough live check --origin https://example.com [--path /] [--path /pricing] [--max-links 100]
        [--interval 1.0] [--max-requests 300] [--impact serious] [--screenshots] [--json]

`consent` writes a record to .clickthrough/live/consent.yaml: who gave it, for which origin, the scope (only
read-only exists), when it was made, when it expires, and a hash of those fields. `check` runs only with a
record for that exact origin (scheme, host and port) that is unexpired and unedited; otherwise it refuses
before any request is sent.

A check loads the given pages of that origin in Chromium and reports page loads, console and page errors,
failed requests, basic accessibility (axe-core) and broken links (same origin only, HEAD then GET). It
respects robots.txt, spaces its own requests at least --interval seconds apart, and is read-only in the
browser: every request that is not GET or HEAD, every form submission, every navigation the page starts on
its own, every WebSocket (from the page, a frame or a worker), every SharedWorker, every fetchLater(), beacon and
keepalive fetch() write is blocked, and each blocked attempt is recorded. A browser-wide layer stops at the network
level any HTTP write that gets past request routing, and the check then exits 1 (WebTransport is not stopped:
see docs/live-checks.md). A page counts as checked only when it
ends on the origin.
Results are labelled "live check" and are never journey evidence: they cannot make READY.

Exit codes (check):
    0  no problems found on the pages and links checked
    1  problems found (a page or link failed, console or page errors, failed requests, accessibility, a page
       that ended away from the origin, a write that got past request routing), or nothing was checked: robots.txt could not be read (no answer, 429 or
       a 5xx: the site may be down), or no page was loaded
    2  refused (no valid consent for this origin), invalid input, or the browser could not start
Other commands exit 0 on success and 2 on a refusal or invalid input.

Needs PyYAML; `check` also needs Playwright with Chromium (the browser extra of the package).
"""
import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import struct
import sys
import time
import urllib.error
import urllib.request
import urllib.robotparser
from urllib.parse import urldefrag, urljoin, urlsplit
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yaml  # noqa: E402
from ct_core import LIVE_DIR, LIVE_PNG_MARK, UnsafeWrite, project_write_text, redact  # noqa: E402

CONSENT_FILE = LIVE_DIR + '/consent.yaml'
CHECKS_DIR = LIVE_DIR + '/checks'
LABEL = 'live check'
SCOPES = ('read-only',)
RECORD_FIELDS = ('origin', 'by', 'scope', 'created', 'expires', 'statement')
STATEMENT = ('The person named in `by` states that the owner of this origin allows read-only automated checks '
             'of it by Clickthrough until `expires`.')
MAX_CONSENT_DAYS = 366
ROBOTS_AGENT = 'ClickthroughLiveCheck'
USER_AGENT_TAG = ROBOTS_AGENT + '/1.0 (read-only; consent recorded)'
READ_METHODS = ('GET', 'HEAD')
MIN_INTERVAL = 0.25
MAX_REDIRECTS = 5
NOT_EVIDENCE = ('A live check is not journey evidence: it never counts toward READY, and its files are refused '
                'as receipts, artifacts and captures (docs/live-checks.md).')
# The same default selectors as the browser run's blur rules; a project adds its own under
# sensitive_selectors in .clickthrough/config.yaml.
DEFAULT_SENSITIVE = ('input[type="password" i]', 'input[type="email" i]', '[autocomplete~="email" i]',
                     '[autocomplete*="cc-" i]', '[autocomplete~="one-time-code" i]', '[data-ct-sensitive]')
MAX_SELECTORS = 50
BAD_SELECTOR = re.compile(r'[{};<]|/\*')
IMPACTS = ('minor', 'moderate', 'serious', 'critical')
# Runs in every document before the page's own scripts: a form submission is recorded and stopped, whether it
# comes from a submit event (a click, Enter, requestSubmit) or from form.submit(), which fires no event.
FORM_GUARD = r'''(() => {
  // Each record goes to the binding and, as a beacon, to RECORD_URL, which never reaches a site (Browser.route and
  // Browser.network_guard answer it): while a page is being left, a call to the binding can be lost with the
  // document, the beacon is not. The check keeps one record per id.
  const recordBeacon = Navigator.prototype.sendBeacon;
  const report = (detail) => {
    detail.id = Math.random().toString(36).slice(2) + Date.now().toString(36);
    try { recordBeacon.call(navigator, 'RECORD_URL', JSON.stringify(detail)); } catch (e) {}
    try { window.__ctLiveBlocked(detail); } catch (e) {}
  };
  const describe = (form, via) => ({kind: 'form submission', via: via,
    method: String((form && form.getAttribute && form.getAttribute('method')) || 'get').toUpperCase(),
    url: String((form && form.action) || location.href)});
  window.addEventListener('submit', (event) => {
    event.preventDefault();
    event.stopImmediatePropagation();
    report(describe(event.target, 'submit event'));
  }, true);
  const proto = HTMLFormElement.prototype;
  Object.defineProperty(proto, 'submit', {configurable: false, writable: false,
    value: function () { report(describe(this, 'form.submit()')); }});
  // Chromium does not pass a SharedWorker's requests through request routing, so it could send writes past it.
  // The browser is started with SharedWorker turned off (BLINK_OFF); this records the attempt.
  const blockedWorker = function SharedWorker(url) {
    report({kind: 'shared worker', via: 'new SharedWorker()', method: 'GET',
            url: String(new URL(String(url), location.href))});
    throw new DOMException('SharedWorker is blocked by the read-only live check', 'SecurityError');
  };
  Object.defineProperty(window, 'SharedWorker', {configurable: false, writable: false, value: blockedWorker});
  // fetchLater() sends its request later, from the browser, past request routing: turned off (BLINK_OFF), recorded.
  const blockedLater = function fetchLater(input, init) {
    const method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
    report({kind: 'deferred request', via: 'fetchLater()', method: method,
            url: String(new URL(String((input && input.url) || input), location.href))});
    throw new DOMException('fetchLater is blocked by the read-only live check', 'SecurityError');
  };
  Object.defineProperty(window, 'fetchLater', {configurable: false, writable: false, value: blockedLater});
  // A beacon, or a fetch() with keepalive, may be sent while the page is being left (pagehide, unload), when
  // Chromium no longer passes it through request routing: refused here and recorded. sendBeacon answers false,
  // as it does when the browser does not queue a beacon; a write with keepalive is rejected as a blocked fetch
  // is, and a read with keepalive is sent without it (an ordinary request, routed and paced).
  const beacon = function sendBeacon(url, data) {
    report({kind: 'write request', via: 'navigator.sendBeacon()', method: 'POST',
            url: String(new URL(String(url), location.href))});
    return false;
  };
  Object.defineProperty(Navigator.prototype, 'sendBeacon', {configurable: false, writable: false, value: beacon});
  const pageFetch = window.fetch;
  const guardedFetch = function fetch(input, init) {
    const isRequest = input instanceof Request;
    const keepalive = (init && 'keepalive' in Object(init)) ? !!init.keepalive : !!(isRequest && input.keepalive);
    if (!keepalive) return pageFetch.apply(this, arguments);
    const method = String((init && init.method) || (isRequest && input.method) || 'GET').toUpperCase();
    if (method !== 'GET' && method !== 'HEAD') {
      report({kind: 'write request', via: 'fetch() with keepalive', method: method,
              url: String(new URL(String(isRequest ? input.url : input), location.href))});
      return Promise.reject(new TypeError('a request with keepalive is blocked by the read-only live check'));
    }
    return pageFetch.call(this, input, Object.assign({}, init || {}, {keepalive: false}));
  };
  Object.defineProperty(window, 'fetch', {configurable: false, writable: false, value: guardedFetch});
})();'''
# Chromium does not pass the requests of a SharedWorker, or the deferred requests of fetchLater(), through
# Playwright's request routing; with these features off neither exists in any frame, including about:blank frames
# the init script may not reach in time.
BLINK_OFF = '--disable-blink-features=SharedWorker,FetchLaterAPI'
# Chromium passes neither a dedicated worker's WebSocket through Playwright's WebSocket routing nor init scripts into
# workers. Every document and script the browser receives gets this policy added (Browser.with_policy): connections
# may use http and https only, so no WebSocket can open from a page, a frame or a worker of any
# depth (blob: and data: workers and frames inherit their creator's policy, a worker loaded from a URL gets it with
# its script). The browser reports each refused connection to CSP_REPORT_URL, which the routing answers itself:
# the .invalid name cannot reach any site. Both addresses use https: from an https page the browser blocks an http
# report or beacon as mixed content before routing can answer it (from an http page an https one is fine).
CSP_REPORT_URL = 'https://clickthrough-live-check.invalid/csp-report'
RECORD_URL = 'https://clickthrough-live-check.invalid/blocked'
CHECK_URLS = (CSP_REPORT_URL, RECORD_URL)
FORM_GUARD = FORM_GUARD.replace('RECORD_URL', RECORD_URL)
CONNECT_POLICY = f'connect-src http: https: blob: data:; report-uri {CSP_REPORT_URL}'
POLICY_TYPES = ('document', 'script')
# A Location a redirect of the check's own page load must not have: Python and the browser can read the host of
# such a URL differently (the browser reads a backslash as a slash, drops tabs and newlines), so it is not followed.
UNSAFE_LOCATION = re.compile(r'[\\\x00-\x20\x7f]')


class Refused(Exception):
    """The check may not run (no valid consent, robots.txt, input)."""


def now_utc():
    return datetime.now(timezone.utc)


def iso(moment):
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def parse_iso(text):
    if not isinstance(text, str):
        raise ValueError('not a date and time')
    moment = datetime.fromisoformat(text.replace('Z', '+00:00'))
    if moment.tzinfo is None:
        raise ValueError(f'{text} has no time zone')
    return moment.astimezone(timezone.utc)


def normalize_origin(text):
    """scheme://host[:port] in lower case, with the default port left out. Anything else is refused."""
    if not isinstance(text, str) or not text.strip():
        raise Refused('give --origin as scheme://host[:port], for example https://example.com')
    parts = urlsplit(text.strip())
    scheme = parts.scheme.lower()
    if scheme not in ('http', 'https'):
        raise Refused(f'{text}: an origin starts with http:// or https://')
    if parts.username is not None or parts.password is not None:
        raise Refused(f'{text}: an origin has no user name or password')
    if parts.path not in ('', '/') or parts.query or parts.fragment:
        raise Refused(f'{text}: an origin is scheme://host[:port] with no path, query or fragment; '
                      'give pages with --path')
    try:
        port = parts.port
    except ValueError:
        raise Refused(f'{text}: the port is not a number from 0 to 65535') from None
    host = parts.hostname
    if not host:
        raise Refused(f'{text}: no host')
    try:
        host = host.encode('idna').decode('ascii').lower() if not host.startswith('[') and ':' not in host else host
    except UnicodeError:
        raise Refused(f'{text}: the host is not a valid name') from None
    shown = f'[{host}]' if ':' in host else host
    default = {'http': 80, 'https': 443}[scheme]
    return f'{scheme}://{shown}' + (f':{port}' if port is not None and port != default else '')


def url_origin(url):
    try:
        parts = urlsplit(url)
        if parts.scheme.lower() not in ('http', 'https') or not parts.hostname:
            return None
        return normalize_origin(f'{parts.scheme}://{parts.netloc.rsplit("@", 1)[-1]}')
    except (Refused, ValueError):
        return None


def unsafe_location(location, base):
    """Why a redirect's Location is not followed whatever its origin (it could be read as another host), or None."""
    if UNSAFE_LOCATION.search(location):
        return 'its Location has a backslash, a space or a control character'
    if '@' in urlsplit(urljoin(base, location)).netloc:
        return 'its Location has a user name or password'
    return None


def is_preflight(method, headers, resource_type):
    """A CORS preflight the browser makes before a request: OPTIONS with Access-Control-Request-Method (a header a
    page cannot set), or of the resource type DevTools gives preflights."""
    if method != 'OPTIONS':
        return False
    names = {str(k).lower() for k in (headers or {})} if isinstance(headers, dict) else set()
    return resource_type == 'Preflight' or 'access-control-request-method' in names


def preflight_answer(headers):
    """The answer Playwright's request routing gives a preflight it intercepts (the same headers)."""
    lower = {str(k).lower(): str(v) for k, v in (headers or {}).items()} if isinstance(headers, dict) else {}
    answer = [{'name': 'Access-Control-Allow-Origin', 'value': lower.get('origin') or '*'},
              {'name': 'Access-Control-Allow-Methods',
               'value': lower.get('access-control-request-method') or 'GET, POST, OPTIONS, DELETE'},
              {'name': 'Access-Control-Allow-Credentials', 'value': 'true'}]
    if lower.get('access-control-request-headers'):
        answer.append({'name': 'Access-Control-Allow-Headers', 'value': lower['access-control-request-headers']})
    return answer


def parse_expires(text, now):
    """A date (valid to the end of that day, UTC) or a date and time with a zone; in the future, within a year."""
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text or ''):
            moment = datetime.combine(date.fromisoformat(text), datetime.min.time(), timezone.utc) + timedelta(days=1)
        else:
            moment = parse_iso(text)
    except ValueError as exc:
        raise Refused(f'--expires {text!r}: give a date (YYYY-MM-DD, valid to the end of that day, UTC) or a date '
                      f'and time with a zone ({exc})') from None
    if moment <= now:
        raise Refused(f'--expires {text}: that is not in the future')
    if moment > now + timedelta(days=MAX_CONSENT_DAYS):
        raise Refused(f'--expires {text}: consent lasts at most {MAX_CONSENT_DAYS} days; record it again when it ends')
    return moment


def record_hash(record):
    body = json.dumps({k: record.get(k) for k in RECORD_FIELDS}, sort_keys=True, separators=(',', ':'))
    return 'sha256:' + hashlib.sha256(body.encode()).hexdigest()


def make_record(origin, by, scope, expires, now):
    by = ' '.join(str(by or '').split())
    if not by or len(by) > 200:
        raise Refused('give --by: the name of the person who records the consent (at most 200 characters)')
    if scope not in SCOPES:
        raise Refused(f'--scope {scope!r}: the only scope is read-only')
    record = {'origin': normalize_origin(origin), 'by': by, 'scope': scope, 'created': iso(now),
              'expires': iso(expires), 'statement': STATEMENT}
    record['hash'] = record_hash(record)
    return record


def real_file(root, relative):
    """The path of a project file that is a regular file reached without symbolic links, or None when missing."""
    root = Path(root).resolve()
    path = root
    for name in Path(relative).parts:
        path = path / name
        if path.is_symlink():
            raise Refused(f'{relative}: {path.relative_to(root)} is a symbolic link; refusing to read through it')
    if not os.path.lexists(path):
        return None
    if not path.is_file():
        raise Refused(f'{relative} is not a regular file')
    return path


def read_consents(root):
    path = real_file(root, CONSENT_FILE)
    if path is None:
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise Refused(f'{CONSENT_FILE} cannot be read: {" ".join(str(exc).split())}') from None
    if data is None:
        return []
    if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('consents'), list):
        raise Refused(f'{CONSENT_FILE} is not a consent file (version: 1 with a list of consents); record consent '
                      'again with clickthrough live consent')
    return data['consents']


def write_consents(root, records):
    text = ('# Written by `clickthrough live consent` (docs/live-checks.md). Each record is hashed: an edited\n'
            '# record is refused. Record consent again instead of editing it.\n'
            + yaml.safe_dump({'version': 1, 'consents': records}, sort_keys=False, allow_unicode=True))
    try:
        project_write_text(root, CONSENT_FILE, text)
    except UnsafeWrite as exc:
        raise Refused(str(exc)) from None


def consent_problem(record, origin, now):
    """Why this record does not allow a check of origin now, or None."""
    if not isinstance(record, dict):
        return 'the record is not a mapping'
    if record.get('origin') != origin:
        return f'the record is for {record.get("origin")}, not {origin}'
    if record.get('hash') != record_hash(record):
        return 'the record was edited after it was written (its hash does not match); record consent again'
    if record.get('scope') not in SCOPES:
        return f'its scope is {record.get("scope")!r}, not read-only'
    try:
        created, expires = parse_iso(record.get('created')), parse_iso(record.get('expires'))
    except ValueError:
        return 'its created or expires time cannot be read'
    if created > now + timedelta(minutes=5):
        return f'it was created in the future ({record["created"]})'
    if expires <= now:
        return f'it expired at {record["expires"]}'
    if expires - created > timedelta(days=MAX_CONSENT_DAYS, minutes=1):
        return f'it lasts more than {MAX_CONSENT_DAYS} days (created {record["created"]}, expires {record["expires"]})'
    return None


def valid_consent(root, origin, now=None):
    """The consent record allowing a read-only check of exactly this origin now. Raises Refused otherwise."""
    now = now or now_utc()
    origin = normalize_origin(origin)
    records = read_consents(root)
    mine = [r for r in records if isinstance(r, dict) and r.get('origin') == origin]
    if not mine:
        others = sorted({str(r.get('origin')) for r in records if isinstance(r, dict)})
        raise Refused(f'no consent is recorded for {origin}' + (f' (consent is recorded for {", ".join(others)} only; '
                      'consent covers one exact origin: scheme, host and port)' if others else '')
                      + '. A person allowed to approve checks of this site records it with: clickthrough live consent '
                      f'--origin {origin} --by NAME --scope read-only --expires YYYY-MM-DD. Nothing was requested')
    problems = [consent_problem(r, origin, now) for r in mine]
    for record, problem in zip(mine, problems):
        if problem is None:
            return record
    raise Refused(f'the consent recorded for {origin} does not allow a check: {"; ".join(problems)}. Nothing was requested')


class RateLimit:
    """At most one request every `interval` seconds: each wait() returns no sooner than interval after the last."""

    def __init__(self, interval, clock=time.monotonic, sleep=time.sleep):
        self.interval, self.clock, self.sleep = interval, clock, sleep
        self.last = None
        self.count = 0
        self.smallest_gap = None     # the shortest time between two requests let through, as this limiter saw it

    def wait(self):
        if self.last is not None:
            left = self.interval - (self.clock() - self.last)
            while left > 0:
                self.sleep(left)
                left = self.interval - (self.clock() - self.last)
        moment = self.clock()
        if self.last is not None:
            gap = moment - self.last
            self.smallest_gap = gap if self.smallest_gap is None else min(self.smallest_gap, gap)
        self.last = moment
        self.count += 1


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def http_request(url, method, limiter, timeout=15):
    """(status, location, error) for one rate-limited request; redirects are not followed, at most 64 KiB read."""
    limiter.wait()
    request = urllib.request.Request(url, method=method, headers={'User-Agent': USER_AGENT_TAG})
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(65536) if method == 'GET' else b''
            return response.status, None, None, body
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get('Location'), None, b''
    except (urllib.error.URLError, OSError, ValueError, socket.timeout) as exc:
        return None, None, ' '.join(str(getattr(exc, 'reason', exc)).split()), b''


class Robots:
    """robots.txt of the origin, based on RFC 9309 and stricter in some cases: 4xx allows everything, except 401,
    403 and 429 (too many requests), which, like a redirect, a 5xx or an unreachable file, disallow everything (the
    RFC allows everything on any 4xx and follows redirects). At most 64 KiB is read (the RFC asks for at least 500 KiB)."""

    def __init__(self, origin, limiter):
        self.url = origin + '/robots.txt'
        status, _, error, body = http_request(self.url, 'GET', limiter)
        self.parser = urllib.robotparser.RobotFileParser(self.url)
        self.status = status
        if status is not None and 200 <= status < 300:
            self.rule = 'read'
            self.parser.parse(body.decode('utf-8', errors='replace').splitlines())
        elif status is not None and 300 <= status < 400:
            self.rule = 'disallow all (robots.txt redirects; redirects are not followed)'
            self.parser.disallow_all = True
        elif status in (401, 403, 429):
            self.rule = f'disallow all (robots.txt answered {status})'
            self.parser.disallow_all = True
        elif status is not None and 400 <= status < 500:
            self.rule = f'allow all (no robots.txt: {status})'
            self.parser.allow_all = True
        else:
            self.rule = 'disallow all (robots.txt could not be read: ' + (f'HTTP {status}' if status else str(error)) + ')'
            self.parser.disallow_all = True
        delay = self.parser.crawl_delay(ROBOTS_AGENT) if self.rule == 'read' else None
        self.crawl_delay = float(delay) if delay is not None else None

    def allows(self, url):
        return self.parser.can_fetch(ROBOTS_AGENT, url)

    def unreadable(self):
        """Why robots.txt could not be read (the site may be down), or None: no answer, 429 or a server error."""
        if self.status is None or self.status == 429 or self.status >= 500:
            return self.rule
        return None

    def summary(self):
        return {'url': self.url, 'status': self.status, 'rule': self.rule, 'user_agent': ROBOTS_AGENT,
                'crawl_delay': self.crawl_delay}


def same_origin_link(href, origin):
    """The link without its fragment when it is an http(s) URL on this origin, else None."""
    if not isinstance(href, str):
        return None
    url = urldefrag(href.strip())[0]
    return url if url and url_origin(url) == origin else None


def check_links(links, origin, robots, limiter, max_links):
    """Status of each same-origin link: HEAD, then GET when HEAD is not allowed (405 or 501)."""
    results = []
    checked = 0
    for url in links:
        if url_origin(url) != origin:
            results.append({'url': url, 'result': 'not checked: another origin'})
            continue
        if not robots.allows(url):
            results.append({'url': url, 'result': 'not checked: robots.txt disallows it'})
            continue
        if checked >= max_links:
            results.append({'url': url, 'result': f'not checked: over --max-links {max_links}'})
            continue
        checked += 1
        status, location, error, _ = http_request(url, 'HEAD', limiter)
        method = 'HEAD'
        if status in (405, 501):
            status, location, error, _ = http_request(url, 'GET', limiter)
            method = 'GET'
        entry = {'url': url, 'method': method}
        if status is None:
            entry.update(result='broken', error=error)
        else:
            entry['status'] = status
            if status >= 400:
                entry['result'] = 'broken'
            elif 300 <= status < 400:
                entry.update(result='redirect (not followed)', location=location)
            else:
                entry['result'] = 'ok'
        results.append(entry)
    return results


def sensitive_selectors(root, extra=()):
    selectors = list(DEFAULT_SENSITIVE)
    config = real_file(root, '.clickthrough/config.yaml')
    if config is not None:
        try:
            data = yaml.safe_load(config.read_text(encoding='utf-8')) or {}
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise Refused(f'.clickthrough/config.yaml cannot be read: {" ".join(str(exc).split())}') from None
        own = data.get('sensitive_selectors', []) if isinstance(data, dict) else None
        if not isinstance(own, list):
            raise Refused('sensitive_selectors in .clickthrough/config.yaml must be a list of CSS selectors')
        selectors += own
    selectors += list(extra)
    if len(selectors) - len(DEFAULT_SENSITIVE) > MAX_SELECTORS:
        raise Refused(f'at most {MAX_SELECTORS} sensitive selectors')
    for selector in selectors:
        if not isinstance(selector, str) or not selector.strip() or BAD_SELECTOR.search(selector):
            raise Refused(f'sensitive selector {selector!r} is refused: a CSS selector without {{, }}, ;, /* or <')
    return selectors


def mark_png(data):
    """The PNG with a tEXt chunk (clickthrough: live check) after its header chunk."""
    if not data.startswith(b'\x89PNG\r\n\x1a\n') or data[12:16] != b'IHDR':
        raise ValueError('not a PNG')
    end = 8 + 12 + struct.unpack('>I', data[8:12])[0]
    payload = LIVE_PNG_MARK   # recognised wherever the file is copied (ct_core.capture_problem)
    chunk = struct.pack('>I', len(payload)) + b'tEXt' + payload + struct.pack('>I', zlib.crc32(b'tEXt' + payload))
    return data[:end] + chunk + data[end:]


def write_new_binary(folder, name, data):
    fd = os.open(folder / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)


class Browser:
    """One Chromium context for the check, read-only at the browser: see FORM_GUARD and route()."""

    def __init__(self, playwright, origin, limiter, max_requests, blocked, events):
        self.origin, self.limiter, self.max_requests = origin, limiter, max_requests
        self.redirected_to = None
        self.redirect_refused = None
        self.blocked, self.events = blocked, events
        self.reported_ids = set()
        self.escaped = []           # writes seen past request routing (see network_guard and page_network)
        self.routed_writes = []     # (method, URL) of each write request routing stopped
        self.seen_writes = []       # (method, URL) of each write request the page's network events showed
        self.requests = 0
        self.over_cap = 0
        self.allow_navigation = False
        self.current = None
        self.browser = playwright.chromium.launch(args=[BLINK_OFF])
        # Request routing is per page and worker. Chromium sends some requests past it: a beacon or a keepalive
        # fetch() of a page that is being left. This second layer intercepts every request of the whole browser
        # at the network level: reads go on, a write is stopped, recorded, and makes the check fail.
        self.guard = self.browser.new_browser_cdp_session()
        self.guard.on('Fetch.requestPaused', self.network_guard)
        self.guard.send('Fetch.enable', {'patterns': [{'urlPattern': '*'}]})
        probe = self.browser.new_page()
        agent = probe.evaluate('navigator.userAgent')
        probe.close()
        self.context = self.browser.new_context(service_workers='block', accept_downloads=False,
                                                user_agent=agent + ' ' + USER_AGENT_TAG,
                                                viewport={'width': 1280, 'height': 800})
        self.context.set_default_timeout(30000)
        self.context.expose_binding('__ctLiveBlocked', self.page_reported)
        self.context.add_init_script(FORM_GUARD)
        self.context.route('**/*', self.route)
        if hasattr(self.context, 'route_web_socket'):
            self.context.route_web_socket('**/*', self.web_socket)
        self.page = self.context.new_page()
        self.network = self.context.new_cdp_session(self.page)
        self.network.on('Network.requestWillBeSent', self.page_network)
        self.network.send('Network.enable')
        self.page.on('console', self.console)
        self.page.on('pageerror', lambda e: self.event('pageerror', str(e)))
        self.page.on('requestfailed', self.request_failed)
        self.page.on('response', self.response)
        self.blocked_requests = set()

    def console(self, message):
        # The browser logs each request this check blocked as a console error: that is the block, already
        # recorded in `blocked`, not an error of the site.
        if (message.type == 'error' and 'ERR_BLOCKED_BY_CLIENT' not in message.text
                and not any(url in message.text for url in CHECK_URLS)):
            self.event('console', message.text)

    def event(self, kind, message, **extra):
        self.events.append({'kind': kind, 'page': self.current, 'message': redact(message)[:500], **extra})

    def block(self, kind, method, url, **extra):
        self.blocked.append({'kind': kind, 'method': method, 'url': redact(url), 'page': self.current, **extra})

    def page_reported(self, source, detail):
        detail = detail if isinstance(detail, dict) else {}
        if detail.get('id') is not None:
            if detail['id'] in self.reported_ids:
                return
            self.reported_ids.add(detail['id'])
        self.block(str(detail.get('kind', 'form submission')), str(detail.get('method', '')), str(detail.get('url', '')),
                   via=str(detail.get('via', '')))

    def route(self, route):
        request = route.request
        method = request.method.upper()
        if request.url.split('?')[0] == CSP_REPORT_URL:
            # The browser's report of a connection refused by CONNECT_POLICY: recorded, answered here.
            self.policy_report(request)
            return route.fulfill(status=204)
        if request.url == RECORD_URL:
            self.recorded(request.post_data)
            return route.fulfill(status=204)
        if method not in READ_METHODS:
            self.blocked_requests.add(id(request))
            self.routed_writes.append((method, request.url.split('#')[0]))
            self.block('write request', method, request.url, resource_type=request.resource_type)
            return route.abort('blockedbyclient')
        if request.is_navigation_request():
            try:
                frame = request.frame
            except Exception:     # a popup the page opened: its frame does not exist yet
                frame = None
            top = frame is None or frame.parent_frame is None
        if request.is_navigation_request() and top:
            # A top-level navigation (this page, or a popup the page opened) that the check did not start.
            if frame != self.page.main_frame or not self.allow_navigation:
                self.blocked_requests.add(id(request))
                self.block('navigation started by the page', method, request.url)
                return route.abort('blockedbyclient')
            self.allow_navigation = False
            if url_origin(request.url) != self.origin:
                # The URL as the browser resolved it is the one it would request: compared, not the text given.
                self.blocked_requests.add(id(request))
                self.block('page load off the origin', method, request.url)
                return route.abort('blockedbyclient')
            own_load = True
        else:
            own_load = False
        self.requests += 1
        if self.requests > self.max_requests:
            self.over_cap += 1
            self.blocked_requests.add(id(request))
            return route.abort('blockedbyclient')
        if own_load or request.resource_type in POLICY_TYPES:
            return self.with_policy(route, own_load)
        return route.continue_()

    def with_policy(self, route, own_load):
        """The response with CONNECT_POLICY added to its own policies.

        The browser does not pass the later requests of a redirect through routing, so their response would
        miss the policy. A redirect of the check's own page load is not passed on: it is stopped and left to
        load(), which loads the next URL itself when it is on the origin. Other documents (frames) and scripts
        are requested with their redirects followed, and handed to the browser under the URL first requested."""
        request = route.request
        try:
            response = route.fetch(max_redirects=0 if own_load else 20)
        except Exception as exc:
            self.blocked_requests.add(id(request))
            self.event('failed request', f'{request.method} {request.url}: {" ".join(str(exc).split())[:300]}',
                       url=redact(request.url))
            return route.abort('failed')
        location = response.headers.get('location')
        if own_load and 300 <= response.status < 400 and location:
            self.redirected_to = urljoin(request.url, location)
            self.redirect_refused = unsafe_location(location, request.url)
            self.blocked_requests.add(id(request))
            return route.abort('blockedbyclient')
        # The body is passed on decoded, so its encoding and length headers are left to the browser.
        headers = {k: v for k, v in response.headers.items()
                   if k.lower() not in ('content-encoding', 'content-length', 'transfer-encoding', 'content-security-policy')}
        own = response.headers.get('content-security-policy')
        headers['content-security-policy'] = (own + ', ' if own else '') + CONNECT_POLICY
        return route.fulfill(response=response, headers=headers)

    def policy_report(self, request):
        try:
            report = json.loads(request.post_data or '{}').get('csp-report') or {}
        except (ValueError, AttributeError):
            report = {}
        target = str(report.get('blocked-uri') or '')
        kind = 'websocket' if target.split(':')[0].lower() in ('ws', 'wss') else 'connection'
        self.block(kind, 'GET', target, via='refused by the connection policy',
                   source=redact(str(report.get('source-file') or report.get('document-uri') or '')))

    def network_guard(self, event):
        """Fetch.requestPaused of the browser-wide layer: a read goes on, a write is stopped and recorded."""
        request = event.get('request') or {}
        method = str(request.get('method') or '').upper()
        try:
            if method in READ_METHODS:
                self.guard.send('Fetch.continueRequest', {'requestId': event['requestId']})
                return
            if is_preflight(method, request.get('headers'), event.get('resourceType')):
                # The browser's CORS preflight of a request: part of that request, answered here as Playwright's
                # routing answers it, never sent to the site. The request itself is then routed (or stopped here).
                self.guard.send('Fetch.fulfillRequest', {'requestId': event['requestId'], 'responseCode': 204,
                                                         'responseHeaders': preflight_answer(request.get('headers')),
                                                         'body': ''})
                return
            url = str(request.get('url') or '')
            if url == RECORD_URL:
                # FORM_GUARD's record of an attempt it stopped while the page was being left: not a write to a site.
                self.recorded(request.get('postData'))
                self.guard.send('Fetch.failRequest', {'requestId': event['requestId'], 'errorReason': 'BlockedByClient'})
                return
            self.escaped.append((method, url))
            self.block('write request', method, url, via='stopped by the browser-wide block: it went past request routing',
                       resource_type=str(event.get('resourceType') or ''))
            self.guard.send('Fetch.failRequest', {'requestId': event['requestId'], 'errorReason': 'BlockedByClient'})
        except Exception:      # the browser is closing; a request left paused is never sent
            pass

    def recorded(self, body):
        try:
            detail = json.loads(body or '{}')
        except (TypeError, ValueError):
            detail = {}
        self.page_reported(None, detail)

    def page_network(self, event):
        request = event.get('request') or {}
        method = str(request.get('method') or '').upper()
        url = str(request.get('url') or '').split('#')[0]
        if method in READ_METHODS or url.split('?')[0] in CHECK_URLS:
            return
        initiator = event.get('initiator') or {}
        if is_preflight(method, request.get('headers'), event.get('type')) or (
                method == 'OPTIONS' and isinstance(initiator, dict) and initiator.get('type') == 'preflight'):
            return      # a CORS preflight the browser made for a request: not a write (see network_guard)
        self.seen_writes.append((method, url))

    def writes_past_routing(self):
        """Each write seen by any means that request routing did not stop: the check fails closed on these."""
        stopped = list(self.routed_writes)
        unexplained = []
        for item in self.seen_writes:
            if item in stopped:
                stopped.remove(item)
            else:
                unexplained.append(item)
        return [f'{m} {redact(u)}' for m, u in self.escaped + [w for w in unexplained if w not in self.escaped]]

    def web_socket(self, ws):
        # Never connected to the server: the page's socket stays open to nothing, and nothing it sends leaves the
        # browser. (Closing it from this handler would wait on the handler itself.)
        self.block('websocket', 'GET', ws.url)

    def request_failed(self, request):
        # The check's own records (CHECK_URLS) are answered or stopped by the check, never sent to a site.
        if id(request) not in self.blocked_requests and request.url.split('?')[0] not in CHECK_URLS:
            self.event('failed request', f'{request.method} {request.url}: {request.failure}', url=redact(request.url))

    def response(self, response):
        if response.status >= 400:
            self.event('http error', f'{response.request.method} {response.url} answered {response.status}',
                       url=redact(response.url), status=response.status)

    def load(self, url, settle_ms, robots):
        """(response, load time, redirects followed, why a redirect was not followed or None). Each request is
        paced; a redirect is followed only to this origin, where robots.txt allows it, at most MAX_REDIRECTS."""
        self.current = url
        redirects = []
        while True:
            self.limiter.wait()
            self.allow_navigation = True
            self.redirected_to = self.redirect_refused = None
            started = time.monotonic()
            try:
                response = self.page.goto(url, wait_until='load')
            except Exception:
                if self.redirected_to is None:
                    raise
                response = None
            finally:
                self.allow_navigation = False
            loaded_ms = int((time.monotonic() - started) * 1000)
            target = self.redirected_to
            if target is None:
                break
            redirects.append(redact(target))
            if self.redirect_refused:
                return None, loaded_ms, redirects, f'it redirects to {redact(target)}, not followed: {self.redirect_refused}'
            if url_origin(target) != self.origin:
                return None, loaded_ms, redirects, f'it redirects to another origin ({redact(target)}), not followed'
            if not robots.allows(target):
                return None, loaded_ms, redirects, f'it redirects to {redact(target)}, which robots.txt disallows'
            if len(redirects) > MAX_REDIRECTS:
                return None, loaded_ms, redirects, f'more than {MAX_REDIRECTS} redirects'
            url = target
        self.page.wait_for_timeout(settle_ms)
        return response, loaded_ms, redirects, None

    def close(self):
        try:
            self.context.close()
        finally:
            self.browser.close()


def accessibility(page, impact, folder, index):
    import ct_quick
    raw = page.evaluate(ct_quick.axe_script(ct_quick.load_axe()), ct_quick.AXE_VERSION)
    if raw.get('error') or raw.get('version') != ct_quick.AXE_VERSION:
        return {'result': 'not checked', 'reason': str(raw.get('error') or 'axe-core reported another version')}
    artifact = {'label': LABEL, 'counts_as_journey_evidence': False, 'note': NOT_EVIDENCE,
                **ct_quick.axe_artifact(raw, impact, page.url)}
    failing = ct_quick.failing_violations(artifact['violations'], impact)
    name = f'page-{index}-axe.json'
    write_new_binary(folder, name, (json.dumps(redact(artifact), indent=2) + '\n').encode())
    return {'result': 'checked', 'artifact': name, 'impact_threshold': impact, 'violations': len(artifact['violations']),
            'failing': [f'{v["id"]} ({v["impact"]})' for v in failing], 'needs_review': len(artifact['needs_review']),
            'note': ct_quick.AXE_NOTE}


def check_selectors(page, selectors):
    for selector in selectors:
        try:
            page.evaluate('s => document.querySelectorAll(s).length', selector)
        except Exception:
            raise Refused(f'sensitive selector {selector!r} is not a CSS selector the browser can read') from None


def run_check(root, args):
    root = Path(root).resolve()
    origin = normalize_origin(args.origin)
    consent = valid_consent(root, origin)
    if args.interval < MIN_INTERVAL:
        raise Refused(f'--interval {args.interval}: at least {MIN_INTERVAL} seconds between requests')
    if args.max_links < 0 or args.max_requests < 1 or args.settle_ms < 0:
        raise Refused('--max-links, --max-requests and --settle-ms must not be negative (--max-requests at least 1)')
    pages = []
    for path in args.path or ['/']:
        if not isinstance(path, str) or not path.startswith('/') or path.startswith('//'):
            raise Refused(f'--path {path!r}: give a path on the origin, starting with one /')
        pages.append(origin + path)
    selectors = sensitive_selectors(root, args.sensitive_selector or ()) if args.screenshots else []
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise Refused('Playwright is not installed in this Python: install the package with the browser extra, or '
                      'python3 -m pip install -r templates/browser-requirements.txt, then python3 -m playwright '
                      'install chromium') from None
    stamp = now_utc().strftime('%Y%m%dT%H%M%SZ') + '-' + secrets.token_hex(3)
    relative = f'{CHECKS_DIR}/{stamp}'
    try:
        project_write_text(root, LIVE_DIR + '/.gitignore',
                           '# Live check results can show a live site and its data: kept out of Git.\nchecks/\n')
        project_write_text(root, relative + '/report.json', '{}\n')
    except UnsafeWrite as exc:
        raise Refused(str(exc)) from None
    folder = root / relative
    try:
        return checked(root, args, origin, consent, pages, selectors, sync_playwright, relative, folder)
    except Refused:
        # Nothing was checked: leave no report folder behind (it holds only the placeholder and our own files).
        shutil.rmtree(folder, ignore_errors=True)
        raise


def checked(root, args, origin, consent, pages, selectors, sync_playwright, relative, folder):
    limiter = RateLimit(args.interval)
    report = {'label': LABEL, 'counts_as_journey_evidence': False, 'note': NOT_EVIDENCE, 'origin': origin,
              'consent': {k: consent[k] for k in ('by', 'scope', 'created', 'expires', 'hash')},
              'started_at': iso(now_utc()), 'folder': relative}
    robots = Robots(origin, limiter)
    if robots.crawl_delay and robots.crawl_delay > limiter.interval:
        limiter.interval = robots.crawl_delay
    report['robots'] = robots.summary()
    report['settings'] = {'interval_seconds': limiter.interval, 'max_links': args.max_links,
                          'max_browser_requests': args.max_requests, 'impact': args.impact,
                          'screenshots': bool(args.screenshots), **({'sensitive_selectors': selectors} if selectors else {})}
    blocked, events, results, found_links = [], [], [], []
    with sync_playwright() as playwright:
        try:
            browser = Browser(playwright, origin, limiter, args.max_requests, blocked, events)
        except Exception as exc:
            raise Refused('Chromium could not start: ' + ' '.join(str(exc).split())[:400]
                          + '; run python3 -m playwright install chromium') from None
        try:
            if selectors:
                check_selectors(browser.page, selectors)
            for index, url in enumerate(pages, 1):
                entry = {'url': url}
                results.append(entry)
                if not robots.allows(url):
                    entry['result'] = 'not loaded: robots.txt disallows it'
                    continue
                before = len(events)
                try:
                    response, loaded_ms, redirects, stopped = browser.load(url, args.settle_ms, robots)
                except Exception as exc:
                    entry.update(result='failed to load', error=' '.join(str(exc).split())[:400])
                    continue
                if redirects:
                    entry['redirects'] = redirects
                if stopped:
                    entry.update(result='not checked: the page ended away from the origin' if 'another origin' in stopped
                                 else 'failed to load', load_ms=loaded_ms, final_url=redirects[-1], error=stopped)
                    entry['events'] = len(events) - before
                    continue
                entry.update(status=response.status if response else None, load_ms=loaded_ms,
                             final_url=redact(browser.page.url), title=redact(browser.page.title())[:200])
                entry['result'] = 'loaded' if response and response.status < 400 else 'failed to load'
                if url_origin(browser.page.url) != origin:
                    # Redirected away, or a navigation the page started was blocked and left an error page: nothing
                    # of this page was checked, so it does not count as loaded.
                    if entry['result'] == 'loaded':
                        entry['result'] = 'not checked: the page ended away from the origin'
                    entry['note'] = (f'the page ended on {entry["final_url"]}, not on {origin}; its links and '
                                     'accessibility were not checked')
                    entry['events'] = len(events) - before
                    continue
                try:
                    entry['accessibility'] = accessibility(browser.page, args.impact, folder, index)
                    hrefs = browser.page.eval_on_selector_all('a[href]', 'els => els.map(e => e.href)')
                    own = [same_origin_link(h, origin) for h in hrefs]
                    entry['links'] = {'same_origin': len({u for u in own if u}),
                                      'other_origin_not_checked': len({h for h, u in zip(hrefs, own) if not u})}
                    for link in own:
                        if link and link not in found_links:
                            found_links.append(link)
                    if args.screenshots:
                        shot = browser.page.screenshot(mask=[browser.page.locator(s) for s in selectors])
                        name = f'page-{index}.png'
                        write_new_binary(folder, name, mark_png(shot))
                        entry['screenshot'] = name
                except Exception as exc:     # the page went away or refused a script: say what was not checked
                    entry['not_checked'] = ('accessibility, links or screenshot: '
                                            + ' '.join(str(exc).split())[:300])
                entry['events'] = len(events) - before
        finally:
            browser.close()
    escaped = browser.writes_past_routing()
    links = check_links(found_links, origin, robots, limiter, args.max_links)
    report.update(pages=results, links=links, events=events, blocked=blocked,
                  requests={'browser_requests_allowed': min(browser.requests, args.max_requests),
                            'browser_requests_over_cap': browser.over_cap,
                            'paced_requests_by_the_check': limiter.count,
                            'smallest_gap_seconds': None if limiter.smallest_gap is None else round(limiter.smallest_gap, 3)},
                  finished_at=iso(now_utc()))
    problems = [f'a write request went past request routing: {w} (stopped by the browser-wide block, or seen in '
                'the browser\'s network events); the read-only guarantee of this check did not hold' for w in escaped]
    report['writes_past_routing'] = escaped
    unreadable = robots.unreadable()
    if unreadable:
        problems.append(f'robots.txt could not be read, so the site may be down: {unreadable}')
    if not any(page['result'] == 'loaded' for page in results):
        problems.append('no page was loaded: nothing on the site was checked')
    for page in results:
        if page['result'] == 'failed to load':
            problems.append(f'{page["url"]}: failed to load' + (f' ({page.get("status") or page.get("error")})'))
        if page['result'].startswith('not checked'):
            problems.append(f'{page["url"]}: not checked: it ended on {page.get("final_url")}, not on {origin}')
        failing = (page.get('accessibility') or {}).get('failing')
        if failing:
            problems.append(f'{page["url"]}: accessibility: {", ".join(failing)}')
        if (page.get('accessibility') or {}).get('result') == 'not checked':
            problems.append(f'{page["url"]}: accessibility not checked: {page["accessibility"]["reason"]}')
        if page.get('not_checked'):
            problems.append(f'{page["url"]}: not checked: {page["not_checked"]}')
    problems += [f'broken link {item["url"]}: {item.get("status") or item.get("error")}' for item in links if item['result'] == 'broken']
    problems += [f'{e["kind"]} on {e["page"]}: {e["message"]}' for e in events]
    report['problems'] = problems
    report['outcome'] = 'problems found' if problems else 'no problems found on the pages and links checked'
    project_write_text(root, relative + '/report.json', json.dumps(redact(report), indent=2) + '\n')
    return report


def print_report(report, as_json):
    if as_json:
        print(json.dumps(report, indent=2))
        return
    print(f'LIVE CHECK of {report["origin"]} (not journey evidence; never counts toward READY)')
    print(f'consent: {report["consent"]["by"]}, {report["consent"]["scope"]}, expires {report["consent"]["expires"]}')
    print(f'robots.txt: {report["robots"]["rule"]}')
    for page in report['pages']:
        print(f'page {page["url"]}: {page["result"]}' + (f' ({page["status"]}, {page["load_ms"]} ms)' if 'load_ms' in page else ''))
    counts = {}
    for item in report['links']:
        counts[item['result']] = counts.get(item['result'], 0) + 1
    print('links: ' + (', '.join(f'{n} {k}' for k, n in sorted(counts.items())) or 'none found'))
    if report['blocked']:
        print(f'blocked (read-only): {len(report["blocked"])} attempt(s)')
        for item in report['blocked'][:20]:
            print(f'  {item["kind"]}: {item["method"]} {item["url"]}')
    for problem in report['problems'][:50]:
        print('problem: ' + problem)
    print(f'{report["outcome"]}; report: {report["folder"]}/report.json')


def main(argv=None):
    parser = argparse.ArgumentParser(prog='clickthrough live', description=__doc__.split('\n\n')[0])
    parser.add_argument('--project', default='.', help='project folder (default: the current folder)')
    sub = parser.add_subparsers(dest='command', required=True)
    give = sub.add_parser('consent', help='record consent for read-only checks of one origin')
    give.add_argument('--origin', required=True, help='scheme://host[:port], for example https://example.com')
    give.add_argument('--by', required=True, help='who records the consent, and answers for it')
    give.add_argument('--scope', required=True, choices=SCOPES)
    give.add_argument('--expires', required=True, help='YYYY-MM-DD (to the end of that day, UTC), at most a year ahead')
    take = sub.add_parser('revoke', help='remove the consent recorded for one origin')
    take.add_argument('--origin', required=True)
    sub.add_parser('consents', help='list the recorded consents and whether each allows a check now')
    check = sub.add_parser('check', help='read-only check of a live site that has recorded consent')
    check.add_argument('--origin', required=True)
    check.add_argument('--path', action='append', help='a page to load, starting with / (repeatable; default /)')
    check.add_argument('--max-links', type=int, default=100, help='same-origin links to check at most (default 100)')
    check.add_argument('--interval', type=float, default=1.0,
                       help=f'seconds between requests the check makes (default 1.0, at least {MIN_INTERVAL}; '
                            'a larger robots.txt Crawl-delay wins)')
    check.add_argument('--max-requests', type=int, default=300, help='browser requests allowed in all (default 300)')
    check.add_argument('--settle-ms', type=int, default=1000, help='wait after each page loads (default 1000)')
    check.add_argument('--impact', choices=IMPACTS, default='serious', help='accessibility violations at or above this are problems')
    check.add_argument('--screenshots', action='store_true', help='save a screenshot of each page, sensitive elements masked')
    check.add_argument('--sensitive-selector', action='append', help='another CSS selector to mask (repeatable)')
    check.add_argument('--json', action='store_true', help='print the report as JSON')
    args = parser.parse_args(argv)
    root = Path(args.project)
    if not root.is_dir():
        print(f'clickthrough live: {args.project} is not a folder', file=sys.stderr)
        return 2
    try:
        if args.command == 'consent':
            record = make_record(args.origin, args.by, args.scope, parse_expires(args.expires, now_utc()), now_utc())
            records = [r for r in read_consents(root) if not (isinstance(r, dict) and r.get('origin') == record['origin'])]
            write_consents(root, records + [record])
            print(f'consent recorded in {CONSENT_FILE}: read-only checks of {record["origin"]} until {record["expires"]}, '
                  f'by {record["by"]} ({record["hash"]})')
            print('You state that the owner of this site allows these checks. Clickthrough cannot verify that '
                  '(docs/live-checks.md, "Your responsibilities").')
            return 0
        if args.command == 'revoke':
            origin = normalize_origin(args.origin)
            records = read_consents(root)
            kept = [r for r in records if not (isinstance(r, dict) and r.get('origin') == origin)]
            if len(kept) == len(records):
                raise Refused(f'no consent is recorded for {origin}')
            write_consents(root, kept)
            print(f'consent for {origin} removed from {CONSENT_FILE}')
            return 0
        if args.command == 'consents':
            now = now_utc()
            for record in read_consents(root):
                origin = record.get('origin') if isinstance(record, dict) else None
                problem = consent_problem(record, origin, now)
                print(f'{origin}: ' + ('allows read-only checks until ' + record['expires'] if problem is None else 'does not allow checks: ' + problem))
            return 0
        report = run_check(root, args)
    except Refused as exc:
        print(f'clickthrough live: REFUSED: {exc}', file=sys.stderr)
        return 2
    print_report(report, args.json)
    return 1 if report['problems'] else 0


if __name__ == '__main__':
    sys.exit(main())
