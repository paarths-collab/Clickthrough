"""Runner-executed outcome probes: check saved data and side effects independently of the test.

A flow in flows.yaml may declare `probes`. The registry is reviewed by a person;
test output is not. `ct.py run` runs each probe itself, before the test (the
expected state must be absent) and after it (the state must be present), and
records the results as runner observations. Three kinds, kept small:

  http     GET a path on the local target's own base URL; assert status, body text, JSON pointer values
  command  an argument array run with ct-env's minimal environment; assert exit code and stdout text
  file     a file or folder inside the project exists / contains text

Nothing here reaches a non-local target. Commands run only against a local target
with `data: writable-test`. A command probe trusts the project's own script.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import ssl
import subprocess
import tempfile
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlparse
from ct_core import redact

HERE = Path(__file__).resolve().parent
RUNNER = 'runner'           # `source` of every assertion this module writes
KINDS = {
    'http': {'path', 'status', 'body_contains', 'body_excludes', 'json'},
    'command': {'run', 'exit_code', 'stdout_contains', 'stdout_excludes'},
    'file': {'path', 'exists', 'contains'},
}
COMMON = {'id', 'kind', 'backs', 'before', 'timeout'}
ASSERTS = {'http': ('status', 'body_contains', 'body_excludes', 'json'),
           'command': ('exit_code', 'stdout_contains', 'stdout_excludes'),
           'file': ('exists', 'contains')}
DEFAULT_TIMEOUT, MAX_TIMEOUT = 10, 120
MAX_BODY = 1024 * 1024      # bytes read from a response, a command's output or one file
MAX_FILES = 500             # files searched in a folder
EXCERPT = 2000              # characters of redacted output kept in the evidence
OBSERVED = 300              # characters of redacted output in an assertion's `observed`
# Folders a file probe may not look in: the audit's own records and the tests,
# which the test process writes to freely.
OFF_LIMITS = {'.clickthrough', 'clickthrough-tests', '.git'}
SAFE_ID = re.compile(r'[A-Za-z0-9_.-]+')


class ProbeError(ValueError):
    """Registry probes that must not run. Raised before anything executes."""


def _ct_env():
    spec = importlib.util.spec_from_file_location('ct_env', HERE / 'ct-env.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def claims(flow):
    """The flow's `persisted` and `side_effects` entries, in order."""
    out = []
    for field in ('persisted', 'side_effects'):
        value = flow.get(field) or []
        out.extend(value if isinstance(value, list) else [value])
    return out


def _text(value):
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


# ---- validation: everything is refused before anything runs ---------------------

def plan(root, registry, flow, target_name):
    """Validate a flow's probes. Returns the plan; raises ProbeError for unsafe or malformed config.

    The plan's `skipped` says why probes will not run (a non-local target); they are
    still validated, so a hostile entry is refused wherever it would run."""
    root = Path(root).resolve()
    probes = flow.get('probes')
    if probes is None:
        probes = []
    if not isinstance(probes, list):
        raise ProbeError('probes must be a list')
    claimed = claims(flow)
    target = next((t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == target_name), {})
    run = registry.get('run') if isinstance(registry.get('run'), dict) else {}
    out, seen = [], set()
    for n, probe in enumerate(probes, 1):
        if not isinstance(probe, dict):
            raise ProbeError(f'probe {n} must be a mapping')
        pid = probe.get('id', f'probe-{n}')
        where = f'probe {pid}'
        if not isinstance(pid, str) or not SAFE_ID.fullmatch(pid) or pid in seen:
            raise ProbeError(f'probe {n}: id must be unique letters, digits, ".", "_" or "-"')
        seen.add(pid)
        kind = probe.get('kind')
        if kind not in KINDS:
            raise ProbeError(f'{where}: kind must be one of {", ".join(sorted(KINDS))}')
        unknown = set(probe) - COMMON - KINDS[kind]
        if unknown:
            raise ProbeError(f'{where}: unknown keys {", ".join(sorted(map(str, unknown)))} for kind {kind}')
        backs = probe.get('backs')
        if backs is None or not any(backs == c for c in claimed):
            raise ProbeError(f'{where}: backs must repeat one of the flow\'s persisted or side_effects entries exactly')
        if not any(k in probe for k in ASSERTS[kind]) and kind != 'command':
            raise ProbeError(f'{where}: needs at least one of {", ".join(ASSERTS[kind])}')
        if 'before' in probe and type(probe['before']) is not bool:
            raise ProbeError(f'{where}: before must be true or false')
        timeout = probe.get('timeout', DEFAULT_TIMEOUT)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= MAX_TIMEOUT:
            raise ProbeError(f'{where}: timeout must be a number of seconds above 0 and at most {MAX_TIMEOUT}')
        item = {'id': pid, 'kind': kind, 'backs': backs, 'before': probe.get('before', True), 'timeout': float(timeout)}
        for key in ('body_contains', 'body_excludes', 'stdout_contains', 'stdout_excludes', 'contains'):
            if key in probe and (not isinstance(probe[key], str) or not probe[key]):
                raise ProbeError(f'{where}: {key} must be nonempty text')
        for key in ('status', 'exit_code'):
            if key in probe and (isinstance(probe[key], bool) or not isinstance(probe[key], int)):
                raise ProbeError(f'{where}: {key} must be a whole number')
        if kind == 'http':
            item.update(_http_plan(where, probe, target, run, target_name == 'local'))
        elif kind == 'command':
            item.update(_command_plan(where, probe, target))
        else:
            item.update(_file_plan(where, probe, root))
        item.update({k: probe[k] for k in ASSERTS[kind] if k in probe})
        if kind == 'command':
            item.setdefault('exit_code', 0)
        if kind == 'file':
            item.setdefault('exists', True)
        out.append(item)
    skipped = None
    if out and target_name != 'local':
        skipped = f'target {target_name} is not local; registry probes only run against a local target'
    env = None
    if any(p['kind'] == 'command' for p in out) and not skipped:
        base = _base_url(target, run, required=False) or str(run.get('base_url') or '')
        env, _, _ = _ct_env().child_env(run, base)
    declared = hashlib.sha256(json.dumps(probes, sort_keys=True, default=str).encode()).hexdigest()
    return {'probes': out, 'claims': claimed, 'skipped': skipped, 'env': env, 'probes_sha256': declared}


def _base_url(target, run, required=True):
    """The local target's own base URL (its `url`, else run.base_url), loopback only."""
    value = target.get('url') or run.get('base_url')
    if not required and (not isinstance(value, str) or not value.startswith(('http://', 'https://'))):
        return None
    try:
        url, port = _ct_env().loopback_url(value, 'the target base URL')
    except ValueError as exc:
        raise ProbeError(f'http probes need a local base URL: {exc}') from None
    return f'{url.scheme}://{url.netloc}'


def _origin(url):
    parsed = urlparse(url)
    return parsed.scheme, (parsed.hostname or '').lower(), parsed.port or (443 if parsed.scheme == 'https' else 80)


def _http_plan(where, probe, target, run, local):
    path = probe.get('path')
    if not isinstance(path, str) or not path.startswith('/') or path.startswith('//') or '\\' in path \
            or any(ord(c) < 33 for c in path):
        raise ProbeError(f'{where}: path must be a path on the target such as /api/items/1, not a URL')
    if 'json' in probe:
        pointers = probe['json']
        if not isinstance(pointers, dict) or not pointers or any(not isinstance(k, str) or (k and not k.startswith('/'))
                                                              for k in pointers):
            raise ProbeError(f'{where}: json must map JSON pointers (such as /items/0/title) to expected values')
    if not local:
        return {'path': path}  # never run: no base URL is resolved for a target probes do not reach
    base = _base_url(target, run)
    url = base + path
    if _origin(url) != _origin(base):
        raise ProbeError(f'{where}: path leaves the target origin')
    return {'path': path, 'url': url, 'origin': _origin(base)}


def _command_plan(where, probe, target):
    argv = probe.get('run')
    if isinstance(argv, str):
        raise ProbeError(f'{where}: run must be an argument array such as [python3, scripts/count-rows.py]; '
                         'a shell string is refused')
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        raise ProbeError(f'{where}: run must be a nonempty array of strings')
    if target.get('data') != 'writable-test' or not target.get('confirmed_by'):
        raise ProbeError(f'{where}: command probes need a target with data: writable-test and confirmed_by')
    return {'run': list(argv)}


def _file_plan(where, probe, root):
    relative = probe.get('path')
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ProbeError(f'{where}: path must be project-relative')
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ProbeError(f'{where}: path escapes the project')
    if set(path.relative_to(root).parts) & OFF_LIMITS:
        raise ProbeError(f'{where}: path is inside {", ".join(sorted(OFF_LIMITS))}, which the audit or the test writes')
    if 'exists' in probe and type(probe['exists']) is not bool:
        raise ProbeError(f'{where}: exists must be true or false')
    return {'path': relative, 'resolved': str(path)}


# ---- execution -------------------------------------------------------------------------

def run_phase(root, plan_, phase):
    """Run every probe once. Returns {probe id: observation}. Never raises for a probe's own failure."""
    if plan_['skipped']:
        return {}
    results = {}
    for probe in plan_['probes']:
        if phase == 'before' and not probe['before']:
            continue
        try:
            held, observed, detail = RUN[probe['kind']](Path(root).resolve(), probe, plan_)
            results[probe['id']] = {'held': held, 'observed': observed, 'detail': detail, 'error': None}
        except ProbeFailure as exc:
            results[probe['id']] = {'held': None, 'observed': str(exc), 'detail': {}, 'error': str(exc)}
    return results


class ProbeFailure(Exception):
    """A probe that could not produce an observation (timeout, refused redirect, no connection)."""


def _clip(text, limit):
    text = redact(text)
    return text if len(text) <= limit else text[:limit] + f'... [{len(text) - limit} more characters]'


def _checks(pairs):
    """pairs: (name, ok, observed) for each declared assertion. Returns (held, observed text)."""
    held = all(ok for _, ok, _ in pairs)
    return held, '; '.join(f'{name} {"ok" if ok else "no"}: {seen}' for name, ok, seen in pairs)


class _SameOrigin(urllib.request.HTTPRedirectHandler):
    def __init__(self, origin):
        self.origin = origin

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        newurl = urljoin(req.full_url, newurl)
        if _origin(newurl) != self.origin:
            fp.close()
            raise ProbeFailure(f'refused redirect off the target origin (HTTP {code})')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def pointer(document, path):
    """RFC 6901 JSON pointer lookup. Raises KeyError when the path is absent."""
    value = document
    if path == '':
        return value
    for part in path[1:].split('/'):
        part = part.replace('~1', '/').replace('~0', '~')
        if isinstance(value, list):
            if not part.isdigit() or int(part) >= len(value):
                raise KeyError(path)
            value = value[int(part)]
        elif isinstance(value, dict) and part in value:
            value = value[part]
        else:
            raise KeyError(path)
    return value


def _http(root, probe, plan_):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SameOrigin(probe['origin']),
                                         urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    request = urllib.request.Request(probe['url'], method='GET', headers={'Accept': 'application/json, */*'})
    try:
        response = opener.open(request, timeout=probe['timeout'])
    except urllib.error.HTTPError as exc:
        response = exc
    except ProbeFailure:
        raise
    except (OSError, ValueError) as exc:
        raise ProbeFailure(f'GET {probe["path"]} failed: {exc}')
    try:
        status = response.status if hasattr(response, 'status') and response.status else response.code
        raw = response.read(MAX_BODY + 1)
    except (OSError, ValueError) as exc:
        raise ProbeFailure(f'GET {probe["path"]} failed while reading: {exc}')
    finally:
        response.close()
    body = raw[:MAX_BODY].decode('utf-8', errors='replace')
    pairs = []
    if 'status' in probe:
        pairs.append(('status', status == probe['status'], f'HTTP {status}'))
    if 'body_contains' in probe:
        pairs.append(('body_contains', probe['body_contains'] in body, f'{probe["body_contains"]!r} {"found" if probe["body_contains"] in body else "not found"}'))
    if 'body_excludes' in probe:
        pairs.append(('body_excludes', probe['body_excludes'] not in body, f'{probe["body_excludes"]!r} {"found" if probe["body_excludes"] in body else "not found"}'))
    if 'json' in probe:
        try:
            document = json.loads(body)
        except ValueError:
            document = None
            pairs.append(('json', False, 'body is not JSON' + (' (cut at the size limit)' if len(raw) > MAX_BODY else '')))
        if document is not None or body.strip() == 'null':
            for path, expected in probe['json'].items():
                try:
                    got = pointer(document, path)
                    pairs.append((f'json {path}', got == expected, _text(got)[:OBSERVED]))
                except KeyError:
                    pairs.append((f'json {path}', False, 'absent'))
    held, observed = _checks(pairs)
    return held, _clip(f'GET {probe["path"]}: {observed}', OBSERVED), {
        'status': status, 'body_excerpt': _clip(body, EXCERPT), 'truncated': len(raw) > MAX_BODY}


def _stop_group(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    process.wait()


def _read(stream):
    stream.seek(0)
    raw = stream.read(MAX_BODY + 1)
    return raw[:MAX_BODY].decode('utf-8', errors='replace'), len(raw) > MAX_BODY


def _command(root, probe, plan_):
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            process = subprocess.Popen(probe['run'], cwd=root, env=plan_['env'], stdin=subprocess.DEVNULL,
                                       stdout=out, stderr=err, start_new_session=True)
        except OSError as exc:
            raise ProbeFailure(f'{probe["run"][0]} could not start: {exc}')
        try:
            code = process.wait(timeout=probe['timeout'])
        except subprocess.TimeoutExpired:
            _stop_group(process)
            raise ProbeFailure(f'exceeded {probe["timeout"]:g}s; its process group was stopped')
        except BaseException:
            _stop_group(process)
            raise
        _stop_group(process)  # anything it left running in its group
        stdout, cut = _read(out)
        stderr, _ = _read(err)
    pairs = [('exit_code', code == probe['exit_code'], f'exit {code}')]
    for key, want in (('stdout_contains', True), ('stdout_excludes', False)):
        if key in probe:
            found = probe[key] in stdout
            pairs.append((key, found == want, f'{probe[key]!r} {"found" if found else "not found"}'))
    held, observed = _checks(pairs)
    return held, _clip(observed, OBSERVED), {'exit_code': code, 'stdout_excerpt': _clip(stdout, EXCERPT),
                                            'stderr_excerpt': _clip(stderr, EXCERPT), 'truncated': cut}


def _file(root, probe, plan_):
    path = Path(probe['resolved'])
    # Re-resolve: a link created since validation must not lead outside the project.
    real = path.resolve()
    if not real.is_relative_to(root) or set(real.relative_to(root).parts) & OFF_LIMITS:
        raise ProbeFailure(f'{probe["path"]} now resolves outside the allowed project folders')
    if real.is_dir():
        files = sorted(p for p in real.rglob('*') if p.is_file() and p.resolve().is_relative_to(root))[:MAX_FILES]
    else:
        files = [real] if real.is_file() else []
    exists = bool(files)
    pairs = [('exists', exists == probe['exists'], 'present' if exists else 'absent')]
    if 'contains' in probe:
        hit = None
        for f in files:
            with open(f, 'rb') as stream:
                if probe['contains'] in stream.read(MAX_BODY).decode('utf-8', errors='replace'):
                    hit = f
                    break
        pairs.append(('contains', hit is not None,
                      f'{probe["contains"]!r} ' + (f'found in {hit.relative_to(root)}' if hit else 'not found')))
    held, observed = _checks(pairs)
    return held, _clip(f'{probe["path"]}: {observed}', OBSERVED), {'files_seen': len(files)}


RUN = {'http': _http, 'command': _command, 'file': _file}


# ---- conclusion -------------------------------------------------------------------------

def conclude(plan_, before, after):
    """Runner assertions for the receipt, and the `outcome_checks` record.

    pass           absent before (or before-check turned off), present after
    proved_nothing present before AND after: stale data would pass it, so it is a failure
    fail / error   not present after, or the probe could not run"""
    results, assertions = [], []
    for probe in plan_['probes'] if not plan_['skipped'] else []:
        b, a = before.get(probe['id']), after.get(probe['id'])
        if a is None or a['error']:
            verdict, why = 'error', 'after the test the probe could not run: ' + (a['observed'] if a else 'not run')
        elif probe['before'] and b and b['error']:
            verdict, why = 'error', 'before the test the probe could not run, so stale data is not ruled out: ' + b['observed']
        elif not a['held']:
            verdict, why = 'fail', 'after the test: ' + a['observed']
        elif probe['before'] and b['held']:
            verdict, why = 'proved_nothing', 'already held before the test, so it proves nothing: ' + b['observed']
        else:
            verdict, why = 'pass', 'after the test: ' + a['observed'] + (
                '' if probe['before'] else ' (before-check turned off: stale data not ruled out)')
        results.append({'id': probe['id'], 'kind': probe['kind'], 'backs': probe['backs'], 'verdict': verdict,
                        'before': _phase_record(b) if probe['before'] else 'not checked', 'after': _phase_record(a)})
        assertions.append({'expected': f'runner probe {probe["id"]} ({probe["kind"]}) backs: {_text(probe["backs"])}',
                           'observed': f'{verdict}: {why}', 'passed': verdict == 'pass',
                           'source': RUNNER, 'probe_id': probe['id']})
    backed = [p['backs'] for p in plan_['probes']] if not plan_['skipped'] else []
    test_only = [c for c in plan_['claims'] if not any(c == b for b in backed)]
    record = {'checked_by': RUNNER, 'probes_sha256': plan_['probes_sha256'], 'probes': results,
              'claimed_by_test_only': test_only}
    if plan_['skipped']:
        record['skipped'] = plan_['skipped']
    return assertions, record


def _phase_record(observation):
    if observation is None:
        return None
    return {'held': observation['held'], 'observed': observation['observed'], 'error': observation['error'],
            **observation['detail']}


def summary_lines(record):
    """Human-readable lines for the run output."""
    lines = []
    if record.get('skipped'):
        lines.append('probes not run: ' + record['skipped'])
    for r in record['probes']:
        lines.append(f'runner probe {r["id"]} ({r["kind"]}): {r["verdict"]} - backs {_text(r["backs"])}')
    for claim in record['claimed_by_test_only']:
        lines.append('claimed by the test only (no runner probe): ' + _text(claim))
    return lines
