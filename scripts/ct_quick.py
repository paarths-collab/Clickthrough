"""Configured browser checks. Results are scoped checks, never release approval."""
import argparse
from datetime import datetime, timezone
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
        if not flow.get('steps') or not any(s.get('action') in ('text', 'count', 'usable') for s in flow['steps']):
            raise ValueError(f'{fid}: needs steps and an outcome assertion')
        if len(flow['steps']) > 100:
            raise ValueError('at most 100 steps per flow')
        for step in flow['steps']:
            if step.get('action') not in ('goto', 'fill', 'click', 'reload', 'text', 'count', 'usable'):
                raise ValueError('unsupported step action')
            if step['action'] == 'goto' and (not step.get('path', '').startswith('/') or step['path'].startswith('//')):
                raise ValueError('goto needs a local absolute path')
    return data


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
    return {'goto': f'Open {step.get("path", "")}', 'reload': 'Reload the page',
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
        cards.append(f'<article><h2>{esc(flow["id"])} · {esc(flow["title"])} — {esc(flow["status"])}</h2><p>{esc(flow.get("error", "All configured assertions passed."))}</p><ol>{steps}</ol><p>{evidence}</p>{visual}</article>')
    changes = ''.join(f'<li>{esc(c["id"])}: {esc(c["before"])} → {esc(c["after"])}</li>' for c in report.get('changes', []))
    (out / 'report.html').write_text('''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Clickthrough evidence</title><style>body{font:16px system-ui;max-width:960px;margin:40px auto;padding:0 20px;color:#172535;background:#f4f6fa}article{background:white;border:1px solid #ccd5e0;border-radius:12px;padding:20px;margin:20px 0}h1{font-size:36px}a{color:#145cc2}li{margin:8px 0}code{overflow-wrap:anywhere}</style>'''
        + f'<h1>Clickthrough · {esc(report["status"])}</h1><p>Configured browser checks only. This is not a whole-product readiness verdict.</p><p>Mode: {esc(report["mode"])}</p><p>{esc(report.get("error", ""))}</p><p>Private evidence: traces and recordings may contain sensitive data. Review before sharing.</p><p>{len(report["flows"])} journeys checked · {sum(f["status"] == "pass" for f in report["flows"])} passed</p><h2>Changes since previous run</h2><ul>{changes or "<li>No previous run supplied.</li>"}</ul>' + ''.join(cards) + '</html>')


def run_browser(config, root, out, report):
    from playwright.sync_api import sync_playwright, expect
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
                events = []
                context = browser.new_context(viewport=flow.get('viewport', {'width': 1280, 'height': 800}), record_video_dir=str(folder), service_workers='block')
                context.set_default_timeout(4000)
                # Browser routing is defense in depth, not host network isolation.
                origin = config['base_url']
                context.route('**/*', lambda route: route.continue_() if route.request.url.startswith(origin + '/') else route.abort())
                context.tracing.start(screenshots=True, snapshots=True, sources=False)
                page = context.new_page()
                page.on('pageerror', lambda err: events.append({'kind': 'pageerror', 'message': str(err)}))
                page.on('console', lambda msg: events.append({'kind': 'console', 'message': msg.text}) if msg.type == 'error' else None)
                page.on('requestfailed', lambda req: events.append({'kind': 'network', 'url': req.url, 'message': req.failure}))
                page.on('response', lambda res: events.append({'kind': 'http', 'url': res.url, 'status': res.status}) if res.status >= 400 else None)
                try:
                    for index, step in enumerate(flow['steps'], 1):
                        action = step['action']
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
                        page.screenshot(path=str(folder / f'step-{index}.png'), full_page=True)
                    if events:
                        raise AssertionError('Browser errors were observed; inspect events.json')
                except Exception as exc:
                    result['status'] = 'fail'
                    result['error'] = f'Step {index}: {exc}'
                    page.screenshot(path=str(folder / 'failure.png'), full_page=True)
                finally:
                    context.tracing.stop(path=str(folder / 'trace.zip'))
                    context.close()
                    (folder / 'events.json').write_text(json.dumps(events, indent=2))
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
