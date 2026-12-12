"""Runner-executed outcome probes: check saved data and side effects independently of the test.

A flow in flows.yaml may declare `probes`. The registry is reviewed by a person;
test output is not. `ct.py run` runs each probe itself, before the test (the
expected state must be absent) and after it (the state must be present), and
records the results as runner observations. Three kinds, kept small:

  http     GET a path on the local target's own base URL; assert status (2xx unless declared), body text,
           JSON pointer values (type-strict)
  command  an argument array run with ct-env's minimal environment; assert exit code and stdout text
  file     a file or folder inside the project exists / contains text

Nothing here reaches a target that is not on this machine: whether a probe runs is
decided from the target's URL and data rules, never its name. Commands run only on
a target with `data: writable-test`. A probe that cannot run is recorded as
`skipped`, which the release gate does not count as verified. A command probe
trusts the project's own script.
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
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlparse
from ct_core import SECRET_KEY, redact, target_url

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


def probes_sha256(probes):
    """Hash of the declared probes, as recorded in `outcome_checks.probes_sha256`."""
    return hashlib.sha256(json.dumps(probes, sort_keys=True, default=str).encode()).hexdigest()


def declared_ids(probes):
    """The id of each declared probe, with the same default `plan` uses."""
    return [p.get('id', f'probe-{n}') if isinstance(p, dict) else f'probe-{n}' for n, p in enumerate(probes or [], 1)]


def _off_limits(root, path):
    """Is the resolved path, inside root, in one of OFF_LIMITS? Without regard to letter case: macOS and
    Windows open .git as .GIT too, and resolve() keeps the spelling it was given."""
    return any(part.casefold() in OFF_LIMITS for part in path.relative_to(root).parts)


# ---- validation: everything is refused before anything runs ---------------------

POINTER_INDEX = re.compile(r'0|[1-9][0-9]*')   # RFC 6901 array index: ASCII digits, no leading zero


def _pointer_problem(path):
    """Why a JSON pointer is malformed, or None."""
    if not isinstance(path, str) or (path and not path.startswith('/')):
        return 'must be empty or start with /'
    for part in path[1:].split('/') if path else []:
        if re.search(r'~(?![01])', part):
            return f'{part!r}: "~" must be written ~0 and "/" ~1'
        if part.isdigit() and not POINTER_INDEX.fullmatch(part):
            return f'{part!r}: an array index is ASCII digits without a leading zero'
    return None


def validate(root, flow):
    """Shape checks that do not depend on the target. Returns the probe items; raises ProbeError.

    ct-check.py calls this at its flows stage so the gate and the runner agree on what is valid."""
    root = Path(root).resolve()
    probes = flow.get('probes')
    if probes is None:
        probes = []
    if not isinstance(probes, list):
        raise ProbeError('probes must be a list')
    claimed = claims(flow)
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
            item.update(_http_shape(where, probe))
        elif kind == 'command':
            item.update(_command_shape(where, probe))
        else:
            item.update(_file_plan(where, probe, root))
        item.update({k: probe[k] for k in ASSERTS[kind] if k in probe})
        if kind == 'command':
            item.setdefault('exit_code', 0)
        if kind == 'file':
            item.setdefault('exists', True)
        out.append(item)
    return out


def target_place(target, run):
    """(loopback base URL or None, why the target is not on this machine or None).

    Decided from the target's properties: its `url` (else `run.base_url`, for the
    target named local only, as the runner reads it) must be an http(s) URL on this machine. A target with no http(s)
    URL at all is a local process (a CLI, a job): file and command probes may run,
    http probes have nothing to reach."""
    # Read the URL as the runner does (ct_core.target_url): the target's url, else run.base_url only for the
    # target named local, $NAME expanded; then the scheme case-insensitive, space ignored, //host a web URL.
    declared, value = target_url({'run': run}, target)
    if not isinstance(declared, str):
        return None, None
    if value is None:
        return None, f'base URL {declared} names a variable that is not set or is empty'
    if re.search(r'[\\\x00-\x1f\x7f]', value):
        # A browser drops tabs and newlines, even inside the scheme, and reads \\ as /: never this machine.
        return None, f'base URL {value!r} has a backslash or control character, so it is not this machine'
    if value.startswith('//'):
        value = 'http:' + value
    scheme = value.split(':', 1)[0].lower() if ':' in value else ''
    if scheme not in ('http', 'https'):
        return None, None
    value = scheme + value[len(scheme):]
    try:
        url, _ = _ct_env().loopback_url(value, 'the target base URL')
    except ValueError:
        return None, f'base URL host {urlparse(value).hostname or value} is not this machine'
    return f'{url.scheme}://{url.netloc}', None


def plan(root, registry, flow, target_name):
    """Validate a flow's probes and decide which of them can run against this target.

    Raises ProbeError for unsafe or malformed config, before anything runs. A probe
    that cannot run here (target not on this machine, no base URL, a command on a
    target without `data: writable-test`) is kept with a `skip` reason: it is
    recorded as `skipped`, and the release gate treats the flow as not verified."""
    probes = flow.get('probes')
    out = validate(root, flow)
    target = next((t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == target_name), {})
    run = registry.get('run') if isinstance(registry.get('run'), dict) else {}
    base, remote = target_place(target, run)
    writable = target.get('data') == 'writable-test' and bool(target.get('confirmed_by'))
    for item in out:
        skip = None
        if remote:
            skip = f'target {target_name} is not local: {remote}; probes only run against a target on this machine'
        elif item['kind'] == 'http':
            if base is None:
                skip = f'target {target_name} has no http(s) base URL on this machine to probe'
            else:
                url = base + item['path']
                if _origin(url) != _origin(base):
                    raise ProbeError(f'probe {item["id"]}: path leaves the target origin')
                item.update(url=url, origin=_origin(base))
        elif item['kind'] == 'command' and not writable:
            skip = (f'target {target_name} does not have data: writable-test and confirmed_by; '
                    'command probes only run against a writable test target')
        item['skip'] = skip
    skipped = [p for p in out if p['skip']]
    summary = None
    if skipped:
        summary = f'{len(skipped)} of {len(out)} probes not run: ' + '; '.join(sorted({p["skip"] for p in skipped}))
    env = None
    if any(p['kind'] == 'command' and not p['skip'] for p in out):
        # Only this machine's base URL, as the test gets it from ct.py: run.base_url is not borrowed.
        env, _, _ = _ct_env().child_env(run, base or '')
        if not base:
            del env['CT_BASE_URL']
    return {'probes': out, 'claims': claims(flow), 'skipped': summary, 'env': env,
            'probes_sha256': probes_sha256(probes if probes is not None else [])}


def _origin(url):
    parsed = urlparse(url)
    return parsed.scheme, (parsed.hostname or '').lower(), parsed.port or (443 if parsed.scheme == 'https' else 80)


def _http_shape(where, probe):
    path = probe.get('path')
    if not isinstance(path, str) or not path.startswith('/') or path.startswith('//') or '\\' in path \
            or any(ord(c) < 33 for c in path):
        raise ProbeError(f'{where}: path must be a path on the target such as /api/items/1, not a URL')
    if 'json' in probe:
        pointers = probe['json']
        if not isinstance(pointers, dict) or not pointers or any(not isinstance(k, str) for k in pointers):
            raise ProbeError(f'{where}: json must map JSON pointers (such as /items/0/title) to expected values')
        for key in pointers:
            problem = _pointer_problem(key)
            if problem:
                raise ProbeError(f'{where}: json pointer {key!r} is not valid: {problem}')
    return {'path': path}


def _command_shape(where, probe):
    argv = probe.get('run')
    if isinstance(argv, str):
        raise ProbeError(f'{where}: run must be an argument array such as [python3, scripts/count-rows.py]; '
                         'a shell string is refused')
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        raise ProbeError(f'{where}: run must be a nonempty array of strings')
    return {'run': list(argv)}


def _file_plan(where, probe, root):
    relative = probe.get('path')
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ProbeError(f'{where}: path must be project-relative')
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ProbeError(f'{where}: path escapes the project')
    if _off_limits(root, path):
        raise ProbeError(f'{where}: path is inside {", ".join(sorted(OFF_LIMITS))}, which the audit or the test writes')
    if 'exists' in probe and type(probe['exists']) is not bool:
        raise ProbeError(f'{where}: exists must be true or false')
    return {'path': relative, 'resolved': str(path)}


# ---- execution -------------------------------------------------------------------------

def run_phase(root, plan_, phase):
    """Run every probe that can run here once. Returns {probe id: observation}.

    Never raises for a probe's own failure: whatever goes wrong while one probe runs
    (a timeout, a refused redirect, a bug in a check) is recorded as its error."""
    results = {}
    for probe in plan_['probes']:
        if probe.get('skip') or (phase == 'before' and not probe['before']):
            continue
        try:
            held, observed, detail = RUN[probe['kind']](Path(root).resolve(), probe, plan_)
            # held None: the part that was read cannot answer, which is no more an observation than a timeout.
            results[probe['id']] = {'held': held, 'observed': observed, 'detail': detail,
                                    'error': observed if held is None else None}
        except ProbeFailure as exc:
            results[probe['id']] = {'held': None, 'observed': str(exc), 'detail': {}, 'error': str(exc)}
        except Exception as exc:  # noqa: BLE001 - a probe must never abort the run after the test ran
            message = f'probe could not be evaluated: {type(exc).__name__}: {exc}'
            results[probe['id']] = {'held': None, 'observed': message, 'detail': {}, 'error': message}
    return results


class ProbeFailure(Exception):
    """A probe that could not produce an observation (timeout, refused redirect, no connection)."""


def _clip(text, limit):
    text = redact(text)
    return text if len(text) <= limit else text[:limit] + f'... [{len(text) - limit} more characters]'


def _checks(pairs):
    """pairs: (name, ok, observed) for each declared assertion; ok is None when it cannot be decided.
    Returns (held, observed text): held is False if any assertion failed, else None if any is undecided."""
    oks = [ok for _, ok, _ in pairs]
    held = False if False in oks else None if None in oks else True
    marks = {True: 'ok', False: 'no', None: 'unknown'}
    return held, '; '.join(f'{name} {marks[ok]}: {seen}' for name, ok, seen in pairs)


def _text_check(name, needle, text, cut):
    """A `*_contains` or `*_excludes` assertion. cut says why `text` is only part of the output (else None).
    Text found in a part is there; text not found in a part proves nothing, in either phase."""
    found = needle in text
    if cut and not found:
        return name, None, f'{needle!r} not found, but {cut}'
    return name, found != name.endswith('excludes'), f'{needle!r} {"found" if found else "not found"}'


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
    """RFC 6901 JSON pointer lookup. Raises KeyError when the path is absent.

    An array index must be ASCII digits without a leading zero ("-" and anything
    else is absent)."""
    value = document
    if path == '':
        return value
    for part in path[1:].split('/'):
        part = part.replace('~1', '/').replace('~0', '~')
        if isinstance(value, list):
            if not POINTER_INDEX.fullmatch(part) or int(part) >= len(value):
                raise KeyError(path)
            value = value[int(part)]
        elif isinstance(value, dict) and part in value:
            value = value[part]
        else:
            raise KeyError(path)
    return value


def same_json(got, expected):
    """Type-strict JSON equality. true/false match only booleans; null only null; strings only
    strings. Numbers compare by value, so 1 equals 1.0 (JSON has one number type), but a
    boolean is never a number. Lists compare in order, objects by their keys and values."""
    if isinstance(got, bool) or isinstance(expected, bool):
        return type(got) is bool and type(expected) is bool and got == expected
    if isinstance(got, (int, float)) or isinstance(expected, (int, float)):
        return isinstance(got, (int, float)) and isinstance(expected, (int, float)) and got == expected
    if isinstance(got, list) or isinstance(expected, list):
        return isinstance(got, list) and isinstance(expected, list) and len(got) == len(expected) \
            and all(same_json(a, b) for a, b in zip(got, expected))
    if isinstance(got, dict) or isinstance(expected, dict):
        return isinstance(got, dict) and isinstance(expected, dict) and set(got) == set(expected) \
            and all(same_json(got[k], expected[k]) for k in got)
    return type(got) is type(expected) and got == expected


def _deadline(work, seconds, label):
    """Run work() in a helper thread and give up after `seconds` overall.

    A socket timeout applies to each read separately, so a server that sends a byte
    at a time could otherwise hold a probe far past its timeout. On timeout the
    helper is abandoned (it is a daemon thread; its own socket timeout ends it)."""
    box = {}

    def target():
        try:
            box['value'] = work()
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller's thread
            box['error'] = exc
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise ProbeFailure(f'{label} exceeded {seconds:g}s overall')
    if 'error' in box:
        raise box['error']
    return box['value']


def _fetch(probe):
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
        short = bool(getattr(response, 'length', None))  # Content-Length bytes that never arrived
    except (OSError, ValueError) as exc:
        raise ProbeFailure(f'GET {probe["path"]} failed while reading: {exc}')
    finally:
        response.close()
    return status, raw, short


def _http(root, probe, plan_):
    status, raw, short = _deadline(lambda: _fetch(probe), probe['timeout'], f'GET {probe["path"]}')
    body = raw[:MAX_BODY].decode('utf-8', errors='replace')
    cut = ('the response was cut at the 1 MB limit' if len(raw) > MAX_BODY
           else 'the response ended before its Content-Length' if short else None)
    pairs = []
    if 'status' in probe:
        pairs.append(('status', status == probe['status'], f'HTTP {status}'))
    else:
        # An error page is not the saved state: without a declared status, only a 2xx counts.
        pairs.append(('status 2xx', 200 <= status < 300, f'HTTP {status}'))
    for key in ('body_contains', 'body_excludes'):
        if key in probe:
            pairs.append(_text_check(key, probe[key], body, cut))
    if 'json' in probe:
        try:
            document = json.loads(body)
        except ValueError:
            document = None
            pairs.append(('json', None if cut else False, 'body is not JSON' + (f': {cut}' if cut else '')))
        if document is not None or body.strip() == 'null':
            for path, expected in probe['json'].items():
                try:
                    got = pointer(document, path)
                    # Redacted by key before it is text: "ok: value" no longer looks like `password: value`.
                    shown = '<redacted>' if SECRET_KEY.search(path) else _text(redact(got))[:OBSERVED]
                    pairs.append((f'json {path}', same_json(got, expected), shown))
                except KeyError:
                    pairs.append((f'json {path}', False, 'absent'))
    held, observed = _checks(pairs)
    return held, _clip(f'GET {probe["path"]}: {observed}', OBSERVED), {
        'status': status, 'body_excerpt': _clip(body, EXCERPT), 'truncated': cut is not None}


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
    for key in ('stdout_contains', 'stdout_excludes'):
        if key in probe:
            pairs.append(_text_check(key, probe[key], stdout, 'stdout was cut at the 1 MB limit' if cut else None))
    held, observed = _checks(pairs)
    return held, _clip(observed, OBSERVED), {'exit_code': code, 'stdout_excerpt': _clip(stdout, EXCERPT),
                                            'stderr_excerpt': _clip(stderr, EXCERPT), 'truncated': cut}


def _walk(root, folder, deadline, label):
    """Files under folder, depth first in name order, at most MAX_FILES. Symbolic links to
    folders are not followed; a linked file counts only if it resolves inside the project.
    Stops as soon as MAX_FILES are found, and fails the probe past the deadline."""
    files, stack = [], [folder]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                entries = sorted(entries, key=lambda e: e.name)
        except OSError:
            continue
        subfolders = []
        for entry in entries:
            if time.monotonic() > deadline:
                raise ProbeFailure(f'{label}: exceeded its timeout while listing files')
            try:
                if entry.is_dir(follow_symlinks=False):
                    subfolders.append(entry.path)
                elif entry.is_file():
                    path = Path(entry.path)
                    resolved = path.resolve()
                    if resolved.is_relative_to(root) and not _off_limits(root, resolved):
                        files.append(path)
                        if len(files) >= MAX_FILES:
                            return files, True
            except OSError:
                continue
        stack.extend(reversed(subfolders))
    return files, False


def _file(root, probe, plan_):
    deadline = time.monotonic() + probe['timeout']
    path = Path(probe['resolved'])
    # Re-resolve: a link created since validation must not lead outside the project.
    real = path.resolve()
    if not real.is_relative_to(root) or _off_limits(root, real):
        raise ProbeFailure(f'{probe["path"]} now resolves outside the allowed project folders')
    capped = False
    if real.is_dir():
        files, capped = _walk(root, real, deadline, probe['path'])
    else:
        files = [real] if real.is_file() else []
    exists = bool(files)
    pairs = [('exists', exists == probe['exists'], 'present' if exists else 'absent')]
    if 'contains' in probe:
        hit, cut = None, False
        for f in files:
            if time.monotonic() > deadline:
                raise ProbeFailure(f'{probe["path"]}: exceeded its timeout while reading files')
            with open(f, 'rb') as stream:
                raw = stream.read(MAX_BODY + 1)
            cut = cut or len(raw) > MAX_BODY
            if probe['contains'] in raw[:MAX_BODY].decode('utf-8', errors='replace'):
                hit = f
                break
        # Not found in only part of the files, or of a file, is undecided: it may be in the rest.
        unread = [why for why, partial in ((f'only the first {MAX_FILES} files were read', capped),
                                           ('a file was cut at the 1 MB limit', cut)) if partial and not hit]
        pairs.append(('contains', True if hit else None if unread else False,
                      f'{probe["contains"]!r} ' + (f'found in {hit.relative_to(root)}' if hit else 'not found')
                      + (f' ({", ".join(unread)})' if unread else '')))
    held, observed = _checks(pairs)
    return held, _clip(f'{probe["path"]}: {observed}', OBSERVED), {'files_seen': len(files), 'capped': capped}


RUN = {'http': _http, 'command': _command, 'file': _file}


# ---- conclusion -------------------------------------------------------------------------

def conclude(plan_, before, after):
    """Runner assertions for the receipt, and the `outcome_checks` record.

    pass           absent before (or before-check turned off), present after
    proved_nothing present before AND after: stale data would pass it, so it is a failure
    fail / error   not present after, or the probe could not run or could not decide
    skipped        not run against this target (`reason` says why). It adds no assertion,
                   so the test's own result stands, and the release gate does not count
                   the flow as verified."""
    results, assertions = [], []
    for probe in plan_['probes']:
        if probe.get('skip'):
            results.append({'id': probe['id'], 'kind': probe['kind'], 'backs': probe['backs'], 'verdict': 'skipped',
                            'reason': probe['skip'], 'before': None, 'after': None})
            continue
        b, a = before.get(probe['id']), after.get(probe['id'])
        if a is None or a['error']:
            verdict, why = 'error', 'after the test the probe gave no answer: ' + (a['observed'] if a else 'not run')
        elif probe['before'] and (b is None or b['error']):
            verdict, why = 'error', ('before the test the probe gave no answer, so stale data is not ruled out: '
                                     + (b['observed'] if b else 'not run'))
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
    backed = [p['backs'] for p in plan_['probes'] if not p.get('skip')]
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
        lines.append('probes not run: ' + record['skipped'] + ' (the release gate will not count this flow as verified)')
    for r in record['probes']:
        lines.append(f'runner probe {r["id"]} ({r["kind"]}): {r["verdict"]} - backs {_text(r["backs"])}')
    for claim in record['claimed_by_test_only']:
        lines.append('claimed by the test only (no runner probe): ' + _text(claim))
    return lines
