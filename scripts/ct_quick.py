"""Configured browser checks. Results are scoped checks, never release approval."""
import argparse
from datetime import datetime, timezone
import fnmatch
import hashlib
import html
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlparse
import uuid
import tempfile
import shutil


IMPACTS = ('minor', 'moderate', 'serious', 'critical')
METHODS = ('GET', 'POST', 'PUT', 'PATCH', 'DELETE')
REQUEST_FAULTS = ('fail_request', 'drop_response', 'delay_request')
FAULT_FIELDS = {'offline': {'expect_errors'}, 'online': set(), 'clear_faults': set(),
                'fail_request': {'method', 'path', 'expect_errors'}, 'drop_response': {'method', 'path', 'expect_errors'},
                'delay_request': {'method', 'path', 'ms'}, 'accessibility': {'impact'}}
ASSERTIONS = ('text', 'count', 'usable', 'accessibility')
ERROR_KINDS = ('pageerror', 'console', 'network', 'http')
MAX_DELAY_MS = 10000
# axe-core is vendored (MPL-2.0, see vendor/axe-core.LICENSE) and checked against this hash before every use.
AXE_VERSION = '4.10.3'
AXE_SHA256 = '880970c081707360e64f34cea25ff91892f5bc95675b0776925b9709dd8a68bb'
AXE_NOTE = 'Automated checks cover only part of accessibility. A clean result does not mean the page is accessible.'


def validate_step(step):
    action = step.get('action')
    if action not in ('goto', 'fill', 'click', 'reload', 'text', 'count', 'usable', *FAULT_FIELDS):
        raise ValueError('unsupported step action')
    if action == 'goto' and (not step.get('path', '').startswith('/') or step['path'].startswith('//')):
        raise ValueError('goto needs a local absolute path')
    if action not in FAULT_FIELDS:
        return
    extra = set(step) - {'action'} - FAULT_FIELDS[action]
    if extra:
        raise ValueError(f'{action}: unsupported fields {sorted(extra)}')
    if action in REQUEST_FAULTS:
        pattern = step.get('path')
        if step.get('method') not in METHODS:
            raise ValueError(f'{action}: method must be one of {", ".join(METHODS)}')
        if not isinstance(pattern, str) or not re.fullmatch(r'/[A-Za-z0-9/_.~%*-]{0,199}', pattern) or pattern.startswith('//'):
            raise ValueError(f'{action}: path must be a path on the configured app, such as /items or /items/*')
    if action == 'delay_request':
        ms = step.get('ms')
        if isinstance(ms, bool) or not isinstance(ms, int) or not 1 <= ms <= MAX_DELAY_MS:
            raise ValueError(f'delay_request: ms must be an integer from 1 to {MAX_DELAY_MS}')
    if 'expect_errors' in step:
        expected = step['expect_errors']
        if not isinstance(expected, list) or not expected or len(expected) > 5 or not all(isinstance(x, str) and len(x) >= 6 for x in expected):
            raise ValueError(f'{action}: expect_errors must be 1 to 5 strings of at least 6 characters')
    if action == 'accessibility' and step.get('impact', 'serious') not in IMPACTS:
        raise ValueError(f'accessibility: impact must be one of {", ".join(IMPACTS)}')


def validate_fault_order(steps):
    offline = faults = 0
    for step in steps:
        action = step['action']
        if action == 'offline':
            offline += 1
        elif action == 'online':
            if not offline:
                raise ValueError('online needs an earlier offline step')
            offline = 0
        elif action in REQUEST_FAULTS:
            faults += 1
        elif action == 'clear_faults':
            if not faults:
                raise ValueError('clear_faults needs an earlier request fault')
            faults = 0


def read_config(path):
    data = json.loads(path.read_text())
    if data.get('version') != 1 or not data.get('flows'):
        raise ValueError('configuration needs version: 1 and nonempty flows')
    url = urlparse(data.get('base_url', ''))
    if url.scheme != 'http' or url.hostname != '127.0.0.1' or not url.port:
        raise ValueError('base_url must be http://127.0.0.1:PORT')
    if not isinstance(data.get('start'), list) or not data['start'] or not all(isinstance(x, str) for x in data['start']):
        raise ValueError('start must be a nonempty command argument array')
    if len(data['flows']) > 100:
        raise ValueError('at most 100 flows per configured run')
    ids = set()
    for flow in data['flows']:
        fid = flow.get('id', '')
        if not re.fullmatch(r'[A-Za-z0-9_-]+', fid) or fid in ids:
            raise ValueError('flow IDs must be unique safe filenames')
        ids.add(fid)
        if not flow.get('steps') or not any(s.get('action') in ASSERTIONS for s in flow['steps']):
            raise ValueError(f'{fid}: needs steps and an outcome assertion')
        if len(flow['steps']) > 100:
            raise ValueError('at most 100 steps per flow')
        for step in flow['steps']:
            validate_step(step)
        validate_fault_order(flow['steps'])
    return data


class Faults:
    """Bookkeeping for injected faults and for the errors they explain.

    An error is expected only when it can be traced to a fault that actually
    fired: the exact request a fault failed or dropped, requests that failed
    while the browser was offline, the browser's own "Failed to load resource"
    message for those requests, and messages that contain a string the test
    declared in expect_errors while that fault was active. Everything else,
    including every HTTP error, stays an unexpected error.
    """

    def __init__(self):
        self.events = []
        self.faults = []
        self.step = 0
        self._requests = {}
        self._result = None

    def record(self, event, request=None):
        event['step'] = self.step
        self.events.append(event)
        if request is not None:
            self._requests[id(event)] = request

    def declare(self, step):
        fault = {'id': len(self.faults) + 1, 'action': step['action'], 'start': self.step, 'end': None, 'hits': 0,
                 'urls': [], 'requests': [], 'expect_errors': list(step.get('expect_errors', []))}
        fault.update({k: step[k] for k in ('method', 'path', 'ms') if k in step})
        self.faults.append(fault)
        self.events.append({'kind': 'fault', 'step': self.step, 'id': fault['id'], 'fault': fault['action'],
                            **{k: fault[k] for k in ('method', 'path', 'ms', 'expect_errors') if fault.get(k)}})
        return fault

    def lift(self, action):
        kinds = ('offline',) if action == 'online' else REQUEST_FAULTS
        ids = []
        for fault in self.faults:
            if fault['end'] is None and fault['action'] in kinds:
                fault['end'] = self.step
                ids.append(fault['id'])
        self.events.append({'kind': 'fault_cleared', 'step': self.step, 'ids': ids})

    def match(self, method, path):
        for fault in self.faults:
            if fault['end'] is None and fault['action'] in REQUEST_FAULTS and fault['method'] == method \
                    and fnmatch.fnmatchcase(path, fault['path']):
                return fault

    def hit(self, fault, url, request=None, **extra):
        fault['hits'] += 1
        fault['urls'].append(url)
        if request is not None:
            fault['requests'].append(request)
        self.events.append({'kind': 'fault_hit', 'step': self.step, 'id': fault['id'], 'fault': fault['action'],
                            'method': fault.get('method'), 'url': url, **extra})

    @staticmethod
    def _active(fault, step):
        return fault['start'] <= step and (fault['end'] is None or step < fault['end'])

    def resolve(self):
        """Tag expected errors; return (unexpected errors, request faults that never fired)."""
        if self._result:
            return self._result
        errors = [e for e in self.events if e['kind'] in ERROR_KINDS]
        for event in (e for e in errors if e['kind'] == 'network'):
            request = self._requests.get(id(event))
            for fault in self.faults:
                caused = request is not None and any(r is request for r in fault['requests'])
                if not caused and fault['action'] == 'offline' and self._active(fault, event['step']) \
                        and 'ERR_INTERNET_DISCONNECTED' in str(event.get('message')):
                    fault['hits'] += 1
                    fault['urls'].append(event['url'])
                    caused = True
                if caused:
                    event['expected_by'] = fault['id']
                    break
        for event in (e for e in errors if e['kind'] in ('console', 'pageerror')):
            message = str(event.get('message'))
            candidates = [f for f in self.faults if f['hits'] and self._active(f, event['step'])]
            if message.startswith('Failed to load resource') and 'net::ERR_' in message:
                for fault in candidates:
                    if event.get('url') in fault['urls']:
                        fault['urls'].remove(event['url'])  # one browser message per failed request
                        event['expected_by'] = fault['id']
                        break
                continue
            for fault in candidates:
                if any(text in message for text in fault['expect_errors']):
                    event['expected_by'] = fault['id']
                    break
        unexpected = [e for e in errors if 'expected_by' not in e]
        unused = [f for f in self.faults if f['action'] in REQUEST_FAULTS and not f['hits']]
        self._result = (unexpected, unused)
        return self._result

    def warnings(self):
        """Offline windows in which no request failed. The flow still passes, but the app was never seen
        trying the network while offline, so the offline scenario may not have been exercised."""
        return [f'offline from step {f["from_step"]} to {f["until_step"] or "the end"}: {f["warning"]}'
                for f in self.summary() if 'warning' in f]

    def summary(self):
        self.resolve()   # offline hits are counted here
        quiet = 'no request was made (or failed) while the browser was offline, so the offline scenario was not exercised'
        return [{'id': f['id'], 'action': f['action'], 'from_step': f['start'], 'until_step': f['end'], 'hits': f['hits'],
                 **{k: f[k] for k in ('method', 'path', 'ms') if k in f},
                 **({'warning': quiet} if f['action'] == 'offline' and not f['hits'] else {})} for f in self.faults]


def load_axe():
    source = (Path(__file__).resolve().parent / 'vendor' / 'axe.min.js').read_bytes()
    if hashlib.sha256(source).hexdigest() != AXE_SHA256:
        raise ValueError('vendored axe-core does not match the pinned hash')
    return source.decode()


def failing_violations(violations, impact):
    floor = IMPACTS.index(impact)
    # A violation with no recognised impact is treated as failing, never as a pass.
    return [v for v in violations if v.get('impact') not in IMPACTS or IMPACTS.index(v['impact']) >= floor]


def axe_artifact(raw, impact, url):
    node = lambda n: {'target': n.get('target'), 'html': str(n.get('html', ''))[:300], 'failure': n.get('failureSummary')}
    brief = lambda v: {'id': v.get('id'), 'impact': v.get('impact'), 'help': v.get('help'), 'helpUrl': v.get('helpUrl'),
                       'nodes': [node(n) for n in v.get('nodes', [])[:20]], 'node_count': len(v.get('nodes', []))}
    return {'tool': 'axe-core', 'version': AXE_VERSION, 'page_url': url, 'impact_threshold': impact, 'note': AXE_NOTE,
            'violations': [brief(v) for v in raw.get('violations', [])],
            'needs_review': [{'id': v.get('id'), 'impact': v.get('impact'), 'help': v.get('help'), 'node_count': len(v.get('nodes', []))}
                             for v in raw.get('incomplete', [])]}


def axe_script(source):
    """A page function that always installs the vendored axe-core and runs that copy, never one the page
    already has (a bundled axe, or an element with id="axe"). Evaluated, unlike a script tag, it is not
    blocked by the page's CSP."""
    return ('async (pinned) => {\nconst before = window.axe;\n' + source + '\n;const mine = window.axe;\n'
            'if (!mine || mine === before || typeof mine.run !== "function" || mine.version !== pinned) {\n'
            '  return {error: "the vendored axe-core " + pinned + " could not be installed on this page; window.axe is "'
            ' + (mine && mine.version ? "axe-core " + mine.version + " from the page" : typeof mine)};\n}\n'
            'const r = await mine.run(document, {resultTypes: ["violations", "incomplete"]});\n'
            'return {version: mine.version, violations: r.violations, incomplete: r.incomplete};\n}')


def run_axe(page, source, folder, index, impact, results):
    raw = page.evaluate(axe_script(source), AXE_VERSION)
    if raw.get('error') or raw.get('version') != AXE_VERSION:
        raise AssertionError('accessibility: not checked: ' + str(raw.get('error') or 'axe-core reported a different version'))
    artifact = axe_artifact(raw, impact, page.url)
    failing = failing_violations(artifact['violations'], impact)
    name = f'step-{index}-axe.json'
    (folder / name).write_text(json.dumps(artifact, indent=2))
    results.append({'step': index, 'artifact': name, 'impact_threshold': impact, 'axe_version': AXE_VERSION,
                    'violations': len(artifact['violations']), 'failing': len(failing)})
    if failing:
        found = ', '.join(f'{v["id"]} ({v["impact"]})' for v in failing)
        raise AssertionError(f'accessibility: {len(failing)} violation(s) at or above {impact}: {found}; see {name}')


def stop(process):
    if process and process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def compare(current, previous):
    old = {f['id']: f['status'] for f in previous.get('flows', [])}
    changes = [{'id': f['id'], 'before': old.get(f['id'], 'not_run'), 'after': f['status']} for f in current['flows']]
    changes += [{'id': fid, 'before': status, 'after': 'removed'} for fid, status in old.items() if fid not in {f['id'] for f in current['flows']}]
    return changes


def describe_step(step):
    action = step.get('action')
    selector = step.get('selector', '')
    value = step.get('value', '')
    target = f'{step.get("method", "")} {step.get("path", "")}'
    return {'offline': 'Fault: take the browser offline', 'online': 'Fault cleared: bring the browser back online',
            'clear_faults': 'Fault cleared: remove all request faults',
            'fail_request': f'Fault: fail {target} before it reaches the server',
            'drop_response': f'Fault: let {target} reach the server, then drop the response',
            'delay_request': f'Fault: delay {target} by {step.get("ms", "")} ms',
            'accessibility': f'Run axe-core on the current page; fail on {step.get("impact", "serious")} or worse. Covers only part of accessibility',
            'goto': f'Open {step.get("path", "")}', 'reload': 'Reload the page',
            'fill': f'Enter “{value}” into {selector}', 'click': f'Click {selector}',
            'text': f'Confirm {selector} displays “{value}”',
            'count': f'Confirm {value} matching elements for {selector}',
            'usable': f'Confirm {selector} is visible and unobstructed'}.get(action, str(step))


def save_report(out, report):
    (out / 'summary.json').write_text(json.dumps(report, indent=2))
    esc = lambda x: html.escape(str(x))
    cards = []
    for flow in report['flows']:
        evidence = ''.join(f'<a href="{esc(p)}">{esc("Recording" if p.endswith(".webm") else Path(p).name)}</a> ' for p in flow.get('artifacts', {}))
        screenshots = [p for p in flow.get('artifacts', {}) if p.endswith('.png')]
        preview = next((p for p in screenshots if p.endswith('failure.png')), max(screenshots, key=lambda p: int(re.search(r'step-(\d+)', p).group(1)) if re.search(r'step-(\d+)', p) else 0) if screenshots else None)
        visual = f'<details><summary>View captured screen</summary><img style="max-width:100%" alt="Captured flow result" src="{esc(preview)}"></details>' if preview else ''
        steps = ''.join(f'<li>{esc(describe_step(s))}</li>' for s in flow.get('steps', []))
        faults = ''.join(f'<li>{esc(describe_step(f))} (steps {f["from_step"]}–{esc(f["until_step"] or "end")}; triggered {f["hits"]}×)</li>' for f in flow.get('faults', []))
        faults = f'<p>Injected faults, each recorded in events.json. Errors they caused are marked expected there; all other errors still fail the flow.</p><ul>{faults}</ul>' if faults else ''
        axe = ''.join(f'<li>Step {a["step"]}: {a["violations"]} violation(s), {a["failing"]} at or above {esc(a["impact_threshold"])} (axe-core {esc(a["axe_version"])}; <a href="{esc(a["artifact"])}">details</a>)</li>' for a in flow.get('accessibility', []))
        axe = f'<p>Accessibility checks. {esc(AXE_NOTE)}</p><ul>{axe}</ul>' if axe else ''
        warnings = ''.join(f'<li>{esc(w)}</li>' for w in flow.get('warnings', []))
        warnings = f'<p><strong>Warnings</strong></p><ul>{warnings}</ul>' if warnings else ''
        cards.append(f'<article><h2>{esc(flow["id"])} · {esc(flow["title"])} — {esc(flow["status"])}</h2><p>{esc(flow.get("error", "All configured assertions passed."))}</p>{warnings}<ol>{steps}</ol>{faults}{axe}<p>{evidence}</p>{visual}</article>')
    changes = ''.join(f'<li>{esc(c["id"])}: {esc(c["before"])} → {esc(c["after"])}</li>' for c in report.get('changes', []))
    (out / 'report.html').write_text('''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Clickthrough evidence</title><style>body{font:16px system-ui;max-width:960px;margin:40px auto;padding:0 20px;color:#172535;background:#f4f6fa}article{background:white;border:1px solid #ccd5e0;border-radius:12px;padding:20px;margin:20px 0}h1{font-size:36px}a{color:#145cc2}li{margin:8px 0}code{overflow-wrap:anywhere}</style>'''
        + f'<h1>Clickthrough · {esc(report["status"])}</h1><p>Configured browser checks only. This is not a whole-product readiness verdict.</p><p>Mode: {esc(report["mode"])}</p><p>{esc(report.get("error", ""))}</p><p>Private evidence: traces and recordings may contain sensitive data. Review before sharing.</p><p>{len(report["flows"])} journeys checked · {sum(f["status"] == "pass" for f in report["flows"])} passed</p><h2>Changes since previous run</h2><ul>{changes or "<li>No previous run supplied.</li>"}</ul>' + ''.join(cards) + '</html>')


def run_browser(config, root, out, report):
    from playwright.sync_api import sync_playwright, expect
    axe_source = load_axe() if any(s['action'] == 'accessibility' for f in config['flows'] for s in f['steps']) else None
    process = None
    log = (out / 'server.log').open('w')
    try:
        # Never adopt an already-running service as the configured application.
        import socket
        address = urlparse(config['base_url'])
        with socket.socket() as probe:
            if probe.connect_ex(('127.0.0.1', address.port)) == 0:
                raise ValueError('configured port already in use; choose an unused port')
        env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'TMPDIR') if k in os.environ}
        env.update(HOME=str(out), CT_DATA_DIR=str(out / 'data'), PYTHONDONTWRITEBYTECODE='1')
        process = subprocess.Popen(config['start'], cwd=root, env=env, stdout=log, stderr=log, start_new_session=True)
        deadline = time.monotonic() + 20
        while True:
            if process.poll() is not None:
                raise ValueError('application exited before health check; inspect server.log')
            try:
                with urllib.request.urlopen(config['base_url'] + '/health', timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise ValueError('application health check timed out')
            time.sleep(.1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for flow in config['flows']:
                folder = out / flow['id']
                folder.mkdir()
                result = {'id': flow['id'], 'title': flow.get('title', flow['id']), 'status': 'pass', 'steps': flow['steps']}
                report['flows'].append(result)
                faults = Faults()
                result['accessibility'] = []
                context = browser.new_context(viewport=flow.get('viewport', {'width': 1280, 'height': 800}), record_video_dir=str(folder), service_workers='block')
                context.set_default_timeout(4000)
                origin = config['base_url']

                def route_request(route):
                    # Browser routing is defense in depth, not host network isolation.
                    request = route.request
                    if not request.url.startswith(origin + '/'):
                        return route.abort()
                    fault = faults.match(request.method, urlparse(request.url).path)
                    if not fault:
                        return route.continue_()
                    try:
                        if fault['action'] == 'delay_request':
                            faults.hit(fault, request.url)
                            page.wait_for_timeout(fault['ms'])
                            return route.continue_()
                        if fault['action'] == 'drop_response':
                            # The request really reaches the server; the browser never sees the answer.
                            status = route.fetch().status
                            faults.hit(fault, request.url, request, upstream_status=status)
                        else:
                            faults.hit(fault, request.url, request)
                        route.abort('failed')
                    except Exception as exc:
                        faults.record({'kind': 'network', 'url': request.url, 'message': f'fault injection failed: {exc}'})
                        route.abort('failed')
                context.route('**/*', route_request)
                context.tracing.start(screenshots=True, snapshots=True, sources=False)
                page = context.new_page()
                page.on('pageerror', lambda err: faults.record({'kind': 'pageerror', 'message': str(err)}))
                page.on('console', lambda msg: faults.record({'kind': 'console', 'message': msg.text, 'url': msg.location.get('url', '')}) if msg.type == 'error' else None)
                page.on('requestfailed', lambda req: faults.record({'kind': 'network', 'url': req.url, 'message': req.failure}, req))
                page.on('response', lambda res: faults.record({'kind': 'http', 'url': res.url, 'status': res.status}) if res.status >= 400 else None)
                index = 0
                try:
                    for index, step in enumerate(flow['steps'], 1):
                        action = step['action']
                        faults.step = index
                        locator = page.locator(step['selector']) if 'selector' in step else None
                        if action == 'goto': page.goto(origin + step['path'])
                        elif action == 'reload': page.reload()
                        elif action == 'fill': locator.fill(step['value'])
                        elif action == 'click': locator.click()
                        elif action == 'text': expect(locator).to_have_text(step['value'])
                        elif action == 'count': expect(locator).to_have_count(step['value'])
                        elif action == 'usable':
                            expect(locator).to_be_visible()
                            locator.click(trial=True)  # Checks occlusion and actionability without activation.
                        elif action == 'offline':
                            faults.declare(step)
                            context.set_offline(True)
                        elif action == 'online':
                            context.set_offline(False)
                            faults.lift(action)
                        elif action in REQUEST_FAULTS:
                            faults.declare(step)
                        elif action == 'clear_faults':
                            faults.lift(action)
                        elif action == 'accessibility':
                            run_axe(page, axe_source, folder, index, step.get('impact', 'serious'), result['accessibility'])
                        page.screenshot(path=str(folder / f'step-{index}.png'), full_page=True)
                    unexpected, unused = faults.resolve()
                    if unexpected:
                        raise AssertionError(f'Browser errors were observed ({len(unexpected)} not caused by an injected fault); inspect events.json')
                    if unused:
                        raise AssertionError('An injected fault never triggered, so its scenario was not exercised: ' + describe_step(unused[0]) + f' (declared at step {unused[0]["start"]})')
                except Exception as exc:
                    result['status'] = 'fail'
                    result['error'] = f'Step {index}: {exc}'
                    page.screenshot(path=str(folder / 'failure.png'), full_page=True)
                finally:
                    context.tracing.stop(path=str(folder / 'trace.zip'))
                    context.close()
                    faults.resolve()
                    result['faults'] = faults.summary()
                    if faults.warnings():
                        result['warnings'] = faults.warnings()
                    (folder / 'events.json').write_text(json.dumps(faults.events, indent=2))
                    result['artifacts'] = {str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir() if p.is_file()}
                    save_report(out, report)
            browser.close()
    finally:
        stop(process)
        log.close()


def docker_command(root, config, out, image):
    return ['docker', 'run', '--rm', '--init', '--network=none', '--read-only', '--cap-drop=ALL',
            '--security-opt=no-new-privileges', '--pids-limit=256', '--memory=2g', '--cpus=2',
            '--shm-size=256m', '--tmpfs=/tmp:rw,nosuid,size=512m', f'--user={os.getuid()}:{os.getgid()}', '-e', 'HOME=/tmp',
            '-v', f'{root}:/project:ro', '-v', f'{out}:/evidence:rw', '-w', '/project', image,
            'python', '/opt/clickthrough/ct_quick.py', 'check', '--config', '/project/' + str(config.relative_to(root)),
            '--mode', 'local', '--output', '/evidence']


def verify(out):
    report = json.loads((out / 'summary.json').read_text())
    if report.get('status') != 'pass' or not report.get('flows'):
        raise ValueError('run is incomplete or did not pass')
    if report.get('selected_flows', len(report['flows'])) != len(report['flows']):
        raise ValueError('selected flow results are missing')
    for flow in report['flows']:
        if flow.get('status') != 'pass':
            raise ValueError('flow did not pass')
        artifacts = flow.get('artifacts', {})
        for suffix in ('.png', '.zip', '.webm', '.json'):
            if not any(p.endswith(suffix) for p in artifacts):
                raise ValueError('missing required browser evidence: ' + suffix)
        for name, digest in artifacts.items():
            file = (out / name).resolve()
            if not file.is_relative_to(out.resolve()) or not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest() != digest:
                raise ValueError('missing or altered evidence: ' + name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['init', 'check', 'verify'])
    parser.add_argument('--config', default='clickthrough.json')
    parser.add_argument('--mode', choices=['docker', 'local'], default='docker')
    parser.add_argument('--image', default='clickthrough-browser:1.58.0')
    parser.add_argument('--output')
    parser.add_argument('--compare')
    parser.add_argument('--flow', help='run one configured flow; partial coverage only')
    args = parser.parse_args(argv)
    root = Path.cwd().resolve()
    path = Path(args.config).resolve()
    if args.action == 'init':
        with path.open('x') as stream:
            json.dump({'version': 1, 'base_url': 'http://127.0.0.1:4318', 'start': ['python3', 'app.py'],
                       'flows': [{'id': 'F001', 'title': 'Homepage loads', 'steps': [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': 'h1', 'value': 'Your app title'}]}]}, stream, indent=2)
        print('Created ' + str(path) + '; edit the start command, port and expected behavior before running.')
        return 0
    if args.action == 'verify':
        verify(Path(args.output or '.'))
        print('Recorded artifacts match their hashes. This does not certify assertion truth.')
        return 0
    config = read_config(path)
    total_flows = len(config['flows'])
    if args.flow:
        config['flows'] = [f for f in config['flows'] if f['id'] == args.flow]
        if not config['flows']:
            raise ValueError('unknown flow ID')
    source_files = {}
    for name in [str(path.relative_to(root)), *config.get('sandbox_files', [])]:
        file = (root / name).resolve()
        if not file.is_relative_to(root) or not file.is_file():
            raise ValueError('declared source file is missing or outside the project')
        source_files[name] = hashlib.sha256(file.read_bytes()).hexdigest()
    previous = json.loads(Path(args.compare).read_text()) if args.compare else None
    if not path.is_relative_to(root):
        raise ValueError('config must be inside the project')
    out = Path(args.output).resolve() if args.output else root / '.clickthrough/runs' / ('browser-' + uuid.uuid4().hex)
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    if list(out.iterdir()):
        raise ValueError('output directory must be empty; prior evidence is never overwritten')
    started = time.monotonic()
    report = {'run_id': uuid.uuid4().hex, 'recorded_at': datetime.now(timezone.utc).isoformat(), 'source_files': source_files, 'version': 1, 'status': 'running', 'mode': args.mode, 'config_sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'flows': [], 'configured_flows': total_flows, 'selected_flows': len(config['flows']), 'config_file': str(path.relative_to(root))}
    if args.mode == 'docker':
        # Explicitly prebuilt image: no installs or credential forwarding during execution.
        snapshot = tempfile.TemporaryDirectory(prefix='ct-project-')
        stage = Path(snapshot.name)
        for name in [*config.get('sandbox_files', []), str(path.relative_to(root))]:
            source = (root / name).resolve()
            if not source.is_relative_to(root) or not source.is_file() or Path(name).is_absolute():
                raise ValueError('sandbox_files must name project-relative files inside the project')
            dest = stage / source.relative_to(root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        command = docker_command(stage, stage / path.relative_to(root), out, args.image)
        if args.flow:
            command += ['--flow', args.flow]
        name = 'ct-' + uuid.uuid4().hex
        command[2:2] = ['--name', name]
        try:
            result = subprocess.run(command, timeout=600)
            if not (out / 'summary.json').exists():
                raise ValueError('sandbox did not produce results; start Docker and build sandbox/Dockerfile first')
            report = json.loads((out / 'summary.json').read_text())
            report['mode'] = 'docker'
            if result.returncode and report['status'] == 'pass':
                report.update(status='error', error='sandbox exited unsuccessfully')
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            report.update(status='error', error=str(exc))
        finally:
            try:
                subprocess.run(['docker', 'rm', '-f', name], capture_output=True, timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                pass
            snapshot.cleanup()
    else:
        print('LOCAL MODE: executes trusted project code on this host; no OS network isolation.', flush=True)
        try:
            run_browser(config, root, out, report)
            report['status'] = 'pass' if all(f['status'] == 'pass' for f in report['flows']) else 'fail'
        except Exception as exc:
            report.update(status='error', error=str(exc))
    report['duration_seconds'] = round(time.monotonic() - started, 2)
    for name, digest in source_files.items():
        file = root / name
        if not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest() != digest:
            report.update(status='error', error='Declared source changed during execution: ' + name)
    if previous:
        report['changes'] = compare(report, previous)
        report['comparison_note'] = 'Statuses only; changed requirements or environments can explain differences.'
    save_report(out, report)
    if report['status'] == 'pass':
        verify(out)
    print(str(out / 'report.html'))
    return 0 if report['status'] == 'pass' else (1 if report['status'] == 'fail' else 2)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError) as exc:
        sys.exit('Clickthrough: ' + str(exc))
