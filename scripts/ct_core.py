"""Shared local artifact, identity and privacy helpers. No network calls."""
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

MODES = ('review', 'auto', 'recheck', 'update', 'discover', 'continue', 'fix')
CATEGORIES = ('accessibility', 'devices', 'recovery', 'concurrency', 'background',
              'upgrades', 'performance', 'external_services')
# Audit tooling and records: never part of the product fingerprint.
OWN = {'.clickthrough-backups', '.ct-install.lock', '.git', '.clickthrough', '.userflow', 'clickthrough-tests', 'userflow-tests',
       '.agents', '.claude'}
# Usually generated. Skipped only when Git cannot say what is ignored: a tracked
# or un-ignored file under one of these names is product code.
GENERATED = {'node_modules', '__pycache__', '.venv', 'venv', 'dist', 'build', '.next', 'coverage'}
IGNORED = OWN | GENERATED
ARTIFACT_TYPES = {'.png', '.jpg', '.jpeg', '.webm', '.mp4', '.mov', '.zip',
                  '.txt', '.log', '.json', '.jsonl', '.har', '.cast'}
# Captures that can stand for "the agent looked at the product": images and videos
# whose leading bytes match their type. Text formats (.txt, .json, and also .har and
# .cast, which are JSON) and archives (.zip) do not count: an agent can write or
# pack those without looking. They are still accepted as supporting artifacts.
CAPTURE_TYPES = {'.png', '.jpg', '.jpeg', '.webm', '.mp4', '.mov'}
_MP4_BOXES = (b'ftyp', b'moov', b'mdat', b'wide', b'free', b'skip', b'pnot')
# Every receipt says where its observations came from. Receipts without the
# label were written by `ct.py run` and are read as executed.
EXECUTED, AGENT_REPORTED = 'executed', 'agent_reported'
SECRET_KEY = re.compile(r'password|passwd|secret|token|authorization|cookie|api[-_]?key', re.I)
SECRET_TEXT = re.compile(r'(?i)(Bearer\s+)[\w.\-/+=]+|\b(?:sk-[\w-]{16,}|gh[pousr]_[\w]{20,}|AKIA[A-Z0-9]{16})\b|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----')


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.ct-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, indent=2)
            stream.write('\n')
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def local_file(root, relative, nonempty=True):
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ValueError('expected a project-relative file path')
    path = (Path(root) / relative).resolve()
    if not path.is_relative_to(Path(root).resolve()) or not path.is_file():
        raise ValueError(f'file missing or outside project: {relative}')
    if nonempty and not path.stat().st_size:
        raise ValueError(f'empty file: {relative}')
    return path


def digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def identity(root):
    """Hash product files separately from audit artifacts; never expose contents."""
    root = Path(root).resolve()
    def git(*args):
        return subprocess.run(['git', '-C', str(root), *args], capture_output=True)
    result = git('ls-files', '-z', '--cached', '--others', '--exclude-standard')
    skipped = OWN
    if result.returncode == 0:
        names = set(os.fsdecode(result.stdout).split('\0')) - {''}
    else:
        skipped = IGNORED
        names = set()
        for directory, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in IGNORED]
            names.update(str((Path(directory) / f).relative_to(root)) for f in files)
    h = hashlib.sha256()
    for name in sorted(names):
        if set(Path(name).parts) & skipped:
            continue
        path = root / name
        value = ('symlink:' + os.readlink(path)) if path.is_symlink() else (digest(path) if path.is_file() else 'deleted')
        h.update(name.encode() + b'\0' + value.encode() + b'\0')
    head = git('rev-parse', 'HEAD')
    return {'commit': head.stdout.decode().strip() if head.returncode == 0 else 'none',
            'product_sha256': h.hexdigest()}


def redact(value, extra_keys=(), patterns=()):
    if isinstance(value, dict):
        return {k: '<redacted>' if SECRET_KEY.search(str(k)) or str(k).lower() in extra_keys
                else redact(v, extra_keys, patterns) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, extra_keys, patterns) for v in value]
    if isinstance(value, str):
        value = SECRET_TEXT.sub('<redacted>', value)
        value = re.sub(r'''(?i)((?:["']?)(?:password|passwd|secret|token|api[_-]?key)(?:["']?)\s*:\s*)(?:"[^"]*"|'[^']*'|[^,\s}]+)''', r'\1"<redacted>"', value)
        value = re.sub(r'(?i)((?:password|secret|token|api[_-]?key)=)[^&\s"<>]+', r'\1<redacted>', value)
        for pattern in patterns:
            value = re.sub(pattern, '<redacted>', value)
    return value


def flow_digest(flow):
    fields = ('id', 'goal', 'route', 'persona', 'surfaces', 'start', 'preconditions',
              'steps', 'persisted', 'side_effects', 'target', 'read_only', 'test_file')
    pinned = {k: flow.get(k) for k in fields}
    if flow.get('probes'):  # only when declared, so receipts of flows without probes stay valid
        pinned['probes'] = flow['probes']
    return hashlib.sha256(json.dumps(pinned, sort_keys=True).encode()).hexdigest()


def read_registry(root):
    import yaml
    data = yaml.safe_load((Path(root) / '.clickthrough/flows.yaml').read_text())
    if not isinstance(data, dict) or not isinstance(data.get('flows'), list):
        raise ValueError('flows.yaml must be an object containing flows')
    return data


def run_guard(root, registry, flow_id, target_name, run_id):
    """Checks shared by every receipt writer. Returns (flow, product identity)."""
    flow = next((f for f in registry['flows'] if f.get('id') == flow_id), None)
    if flow is None:
        raise ValueError('supply a registered flow')
    # A local hostname is not proof of local data: the target contract must be reviewed first.
    target = next((t for t in registry.get('targets', []) if t.get('name') == target_name), None)
    if not target or not target.get('confirmed_by') or not target.get('data'):
        raise ValueError('target needs confirmed_by and data rules in flows.yaml')
    if target_name == 'production' and (target['data'] != 'read-only' or flow.get('read_only') is not True):
        raise ValueError('production requires a read-only target and explicitly read_only flow')
    if flow.get('variant') in ('abuse', 'not_allowed') and target_name != 'local':
        raise ValueError('security/attack checks run locally only')
    source = identity(root)
    metadata = json.loads(local_file(root, f'.clickthrough/runs/{run_id}/run.json').read_text())
    if metadata.get('run_id') != run_id or metadata.get('product_sha256') != source['product_sha256']:
        raise ValueError('run identity is stale; start a new run after product changes')
    return flow, source


def assertion_problem(assertions):
    """Return why an observation list is unusable, or None."""
    if not isinstance(assertions, list) or not assertions:
        return 'assertions must be a nonempty list'
    for a in assertions:
        if not isinstance(a, dict) or not a.get('expected') or 'observed' not in a or type(a.get('passed')) is not bool:
            return 'assertions require expected, observed, and boolean passed'
        for field in ('case_ids', 'check_ids'):
            if field in a and (not isinstance(a[field], list) or any(not isinstance(x, str) for x in a[field])):
                return f'{field} must be a list of strings'
    return None


def capture_problem(root, run_id, relative):
    """Why a file does not count as a capture for this run, or None.

    A capture must be an image or video under .clickthrough/runs/<run_id>/ whose
    first bytes match its extension. This catches a renamed note or a file from
    elsewhere; it does not prove what the picture shows."""
    suffix = Path(str(relative)).suffix.lower()
    if suffix not in CAPTURE_TYPES:
        return f'{relative}: not an image or video ({", ".join(sorted(CAPTURE_TYPES))})'
    try:
        path = local_file(root, relative)
        if not isinstance(run_id, str) or not run_id or '/' in run_id or run_id in ('.', '..'):
            raise ValueError('no valid run id')
        run_dir = (Path(root) / '.clickthrough/runs' / run_id).resolve()
        if not path.is_relative_to(run_dir):
            return f'{relative}: captures must be saved under .clickthrough/runs/{run_id}/'
        with open(path, 'rb') as stream:
            head = stream.read(12)
    except (OSError, ValueError) as exc:
        return f'{relative}: {exc}'
    ok = {'.png': head.startswith(b'\x89PNG\r\n\x1a\n'),
          '.jpg': head.startswith(b'\xff\xd8\xff'), '.jpeg': head.startswith(b'\xff\xd8\xff'),
          '.webm': head.startswith(b'\x1a\x45\xdf\xa3'),
          '.mp4': head[4:8] in _MP4_BOXES, '.mov': head[4:8] in _MP4_BOXES}[suffix]
    return None if ok else f'{relative}: content is not a {suffix[1:]} file'


def hash_artifacts(root, paths):
    return [{'path': p, 'sha256': digest(local_file(root, p))} for p in sorted(paths)]


def save_flow_result(root, registry, registry_hash, flow, update):
    """Write a receipt's result into flows.yaml unless the registry moved meanwhile."""
    import fcntl
    import uuid
    import yaml
    root = Path(root)
    flow.update(update)
    if update['status'] == 'fail':
        flow['finding'] = 'Execution failed; inspect the receipt, classify product versus test defect, and register the cause.'
    with (root / '.clickthrough/runs/.registry.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if digest(root / '.clickthrough/flows.yaml') != registry_hash:
            raise ValueError('registry changed during execution; receipt retained, merge its result explicitly')
        tmp = root / '.clickthrough' / ('.flows-' + uuid.uuid4().hex)
        tmp.write_text(yaml.safe_dump(registry, sort_keys=False))
        tmp.replace(root / '.clickthrough/flows.yaml')


def receipt_source(root, flow):
    """Evidence source of a flow's receipt, or None when it cannot be read."""
    try:
        receipt = json.loads(local_file(root, (flow.get('last_run') or {}).get('result')).read_text())
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    return receipt.get('evidence_source', EXECUTED) if isinstance(receipt, dict) else None


def evidence_errors(root, flow, current):
    """Verify a receipt. Detects drift, not dishonest assertions."""
    errors = []
    fid = flow.get('id')
    last = flow.get('last_run') or {}
    try:
        receipt = json.loads(local_file(root, last.get('result')).read_text())
        if not isinstance(receipt, dict) or receipt.get('version') != 1:
            raise ValueError('result must be a version 1 execution receipt')
        source = receipt.get('evidence_source', EXECUTED)
        if source not in (EXECUTED, AGENT_REPORTED):
            raise ValueError(f'unknown evidence_source {source!r}')
        executed = source == EXECUTED
        bound = [('flow_id', fid), ('status', flow['status']), ('run_id', last.get('run_id')), ('commit', last.get('commit'))]
        if executed:
            bound.append(('test_file', flow.get('test_file')))
        for key, expected in bound:
            if not expected or receipt.get(key) != expected:
                errors.append(f'{fid}: result {key} does not match registry')
        if receipt.get('flow_sha256') != flow_digest(flow):
            errors.append(f'{fid}: flow expectations changed since execution')
        # Content decides staleness. The commit is recorded for reference only:
        # committing the same files must not invalidate their evidence.
        if receipt.get('product_sha256') != current['product_sha256']:
            errors.append(f'{fid}: stale result; product content changed')
        run = json.loads(local_file(root, f".clickthrough/runs/{receipt.get('run_id')}/run.json").read_text())
        if any(receipt.get(k) != run.get(k) for k in ('run_id', 'product_sha256')):
            errors.append(f'{fid}: result does not belong to recorded run')
        if not isinstance(receipt.get('environment'), dict) or not receipt['environment'].get('target'):
            errors.append(f'{fid}: result needs environment.target')
        if executed:
            if not receipt.get('command') or not receipt.get('recorded_at'):
                errors.append(f'{fid}: result needs command and recorded_at')
            if receipt.get('test_sha256') != digest(local_file(root, flow.get('test_file'))):
                errors.append(f'{fid}: test changed since execution')
        else:
            if 'command' in receipt or 'exit_code' in receipt:
                errors.append(f'{fid}: agent-reported result must not claim a command')
            steps = receipt.get('steps')
            if not receipt.get('recorded_at') or not isinstance(steps, list) or not steps or any(not isinstance(s, dict) or not s.get('do') for s in steps):
                errors.append(f'{fid}: agent-reported result needs recorded_at and the steps taken')
        assertions = receipt.get('assertions')
        problem = assertion_problem(assertions)
        if problem:
            raise ValueError(problem)
        if flow['status'] == 'pass' and ((executed and receipt.get('exit_code') != 0) or not all(a['passed'] for a in assertions)):
            errors.append(f'{fid}: passing result contains failed assertions or command')
        if flow['status'] == 'fail' and all(a['passed'] for a in assertions):
            errors.append(f'{fid}: failed result needs a failed assertion')
        artifacts = receipt.get('artifacts')
        if not isinstance(artifacts, list) or not artifacts:
            raise ValueError('result needs hashed artifacts')
        paths = set()
        for artifact in artifacts:
            path = local_file(root, artifact['path'])
            paths.add(artifact['path'])
            if path.suffix.lower() not in ARTIFACT_TYPES or digest(path) != artifact.get('sha256'):
                errors.append(f"{fid}: artifact type or hash invalid: {artifact['path']}")
        if not executed and flow['status'] == 'pass' and all(capture_problem(root, receipt.get('run_id'), p) for p in paths):
            errors.append(f'{fid}: agent-reported pass needs a captured image or video of the product, saved under '
                          f".clickthrough/runs/{receipt.get('run_id')}/")
        if not set(last.get('evidence') or []).issubset(paths):
            errors.append(f'{fid}: evidence is not bound to result')
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        errors.append(f'{fid}: invalid execution result: {exc}')
    return errors


# ---- surfaces and the code they cover (ct-check.py, ct-affected.py) ----------
# A pattern this broad claims everything, so it explains nothing.
BLANKET_PATTERNS = ('*', '**', '/*', '**/*')


def surface_patterns(surface, blanket=None):
    """The `location` and `covers` patterns a surface claims, stripped and without a
    trailing slash. Blanket patterns are left out; pass a list as `blanket` to collect them."""
    patterns = []
    for value in [surface.get('location')] + list(surface.get('covers') or []):
        if not value:
            continue
        value = str(value).strip()
        if value in BLANKET_PATTERNS:
            if blanket is not None:
                blanket.append(value)
            continue
        patterns.append(value.rstrip('/') or '/')
    return patterns


def match_pattern(candidate, patterns):
    """The first pattern equal to or glob-matching `candidate`, or None."""
    for pat in patterns:
        if candidate == pat or fnmatch.fnmatchcase(candidate, pat):
            return pat
    return None


def item_pattern(item, patterns):
    """The pattern that covers a code-map (inventory) item, or None. The item is tried as
    its whole `what` ("GET /x"), the path part of `what`, and its `where` file without the line."""
    what = str(item.get('what', '')).strip()
    path_part = what.split(' ', 1)[1] if ' ' in what else what
    where = str(item.get('where', '')).rsplit(':', 1)[0]
    for candidate in (what, path_part.rstrip('/') or '/', where):
        pat = match_pattern(candidate, patterns)
        if pat:
            return pat
    return None


# ---- fresh-session review records (ct-review.py writes them, ct-check.py reads them) ----
REVIEW_STATES = {'open': (), 'resolved': ('change',), 'accepted': ('by', 'reason')}


def review_record_hash(record):
    """Hash of the whole stored review (findings, their state and history included).

    Keyless: it detects an edit made without ct-review, not one by someone who also
    recomputes the hash. Anyone who can rewrite the file can do that."""
    body = {k: v for k, v in record.items() if k != 'record_sha256'}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def review_shape_problem(record):
    if not isinstance(record, dict):
        return 'not a JSON object'
    packet, reviewer, findings = record.get('packet'), record.get('reviewer'), record.get('findings')
    if not isinstance(packet, dict) or not isinstance(packet.get('product'), dict) or not isinstance(reviewer, dict) \
            or not isinstance(findings, list) or not isinstance(record.get('review_id'), str):
        return 'malformed record'
    for f in findings:
        history = f.get('history') if isinstance(f, dict) else None
        if not isinstance(history, list) or not history or not all(isinstance(h, dict) for h in history) \
                or not isinstance(f.get('id'), str) or f.get('state') not in REVIEW_STATES \
                or history[-1].get('state') != f['state'] \
                or any(not isinstance(history[-1].get(k), str) for k in REVIEW_STATES[f['state']]):
            return 'malformed finding or history'
    return None


def load_review(path):
    """(record, problem). problem is None only for a well-formed record whose hash still matches."""
    try:
        record = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        return None, f'unreadable: {exc}'
    problem = review_shape_problem(record)
    if problem:
        return (record if isinstance(record, dict) else None), problem
    if not isinstance(record.get('record_sha256'), str):
        return record, 'no integrity hash (record_sha256)'
    if review_record_hash(record) != record['record_sha256']:
        return record, 'edited outside ct-review since it was recorded'
    return record, None
