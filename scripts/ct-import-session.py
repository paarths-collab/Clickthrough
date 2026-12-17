#!/usr/bin/env python3
"""Import someone else's session recording as a draft bug and a draft journey: reported, not proven.

    ct-import-session.py [--project DIR] FILE [--json]
    ct-import-session.py [--project DIR] list [--json]
    ct-import-session.py [--project DIR] link IMPORT_ID --run-id RUN --flow FLOW [--json]

`clickthrough import-session FILE` runs this script (docs/import.md).

FILE is a session-recorder ZIP export (a `report.md` and a `network.har`, at the
top of the archive or in one folder) or a plain HAR file. The archive is read in
memory and never extracted: an entry with an absolute path, a `..` part, a drive
letter or a backslash, a symbolic link, an encrypted entry, a duplicate name, an
entry larger than its limit, or too many entries refuses the whole import, and
nothing is written. Other entries (screenshots, videos) are checked, then left
unread. Nothing from the file is run.

The import writes `.clickthrough/imports/<id>/` (Git-ignored by its own
.gitignore): `import.json`, `draft-bug.yaml`, `draft-journey.yaml` and
`requests.json` (method, redacted URL and status of each request; no headers,
cookies or bodies). Both drafts carry `draft: true` and the label
"reported, not proven". They are not in flows.yaml or bugs.yaml, so the gate
never reads them; copied there with `draft:` they are an error, and a receipt or
artifact under `.clickthrough/imports/` is refused as evidence.

`link` records that a Clickthrough run reproduced (or did not reproduce) the
import: FLOW must be a registered flow (not a draft) and RUN must hold a valid
receipt for it, recorded after the import, as `ct-history.py flows` lists it.
An executed failing receipt is `reproduced`, an executed passing one
`not_reproduced`; an agent-reported receipt or none is refused. The link is
written into the import's `import.json`; the gate is unchanged by it: record the
bug in bugs.yaml (how_known: ran, found_in.run) to make it count.

Exit codes: 0 done, 1 refused or invalid input. Needs PyYAML for the drafts.
"""
import argparse
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qsl, urlsplit, urlunsplit

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import IMPORTS_DIR, UnsafeWrite, project_write_text, redact  # noqa: E402

try:
    import yaml
except ImportError:
    yaml = None

LABEL = 'reported, not proven'
MAX_FILE = 64 * 1024 * 1024          # the file given, ZIP or HAR
MAX_ENTRIES = 2000                   # entries in a ZIP
MAX_ENTRY = 32 * 1024 * 1024         # any one ZIP entry, uncompressed
MAX_TOTAL = 256 * 1024 * 1024        # every ZIP entry together, uncompressed
MAX_RATIO = 200                      # uncompressed / compressed, for an entry over 1 MiB
MAX_REPORT = 1024 * 1024             # report.md
MAX_HAR = MAX_ENTRY                  # network.har
MAX_REQUESTS = 5000                  # requests kept from a HAR
MAX_TEXT = 2000                      # characters kept of one report field
REPORT_NAME, HAR_NAME = 'report.md', 'network.har'
STATIC = re.compile(r'\.(?:js|mjs|css|png|jpe?g|gif|svg|webp|ico|woff2?|ttf|otf|map|mp4|webm)$', re.I)


class Refused(ValueError):
    """The file or the request is refused; nothing was written."""


def now():
    return datetime.now(timezone.utc).isoformat()


def shown(name):
    """An entry name safe to print: no control characters, at most 120 characters."""
    return repr(re.sub(r'[\x00-\x1f\x7f]', '?', str(name))[:120])


# ---- reading the file ---------------------------------------------------------------------

def read_input(path):
    """The bytes of FILE: a regular file (not a symbolic link), at most MAX_FILE bytes."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise Refused(f'cannot read {Path(path).name}: {exc.strerror}')
    if stat.S_ISLNK(info.st_mode):
        raise Refused(f'{Path(path).name} is a symbolic link; give the file itself')
    if not stat.S_ISREG(info.st_mode):
        raise Refused(f'{Path(path).name} is not a regular file')
    if info.st_size > MAX_FILE:
        raise Refused(f'{Path(path).name} is {info.st_size} bytes, over the {MAX_FILE}-byte limit')
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise Refused(f'{Path(path).name} is not a regular file')
        data = stream.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise Refused(f'{Path(path).name} is over the {MAX_FILE}-byte limit')
    return data


def entry_problem(info):
    """Why one ZIP entry refuses the archive, or None."""
    name = info.filename
    if not name or '\x00' in name or '\\' in name:
        return f'entry {shown(name)} has an empty name, a NUL or a backslash'
    if name.startswith('/') or re.match(r'^[A-Za-z]:', name):
        return f'entry {shown(name)} has an absolute path'
    if any(part == '..' for part in name.split('/')):
        return f'entry {shown(name)} leaves the archive (a .. part)'
    mode = info.external_attr >> 16
    if info.create_system == 3 and stat.S_ISLNK(mode):
        return f'entry {shown(name)} is a symbolic link'
    if info.flag_bits & 0x1:
        return f'entry {shown(name)} is encrypted'
    if info.file_size > MAX_ENTRY:
        return f'entry {shown(name)} is {info.file_size} bytes uncompressed, over the {MAX_ENTRY}-byte limit'
    if info.file_size > 1024 * 1024 and info.file_size > MAX_RATIO * max(info.compress_size, 1):
        return f'entry {shown(name)} expands more than {MAX_RATIO} times (a likely zip bomb)'
    return None


def read_member(archive, info, limit):
    if info.file_size > limit:
        raise Refused(f'entry {shown(info.filename)} is {info.file_size} bytes, over its {limit}-byte limit')
    with archive.open(info) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise Refused(f'entry {shown(info.filename)} is over its {limit}-byte limit')
    return data


def find(entries, base):
    """The one entry named `base` at the top or in one folder; None when there is none."""
    found = [i for i in entries if not i.is_dir() and PurePosixPath(i.filename).name.lower() == base
             and len(PurePosixPath(i.filename).parts) <= 2]
    if len(found) > 1:
        raise Refused(f'the archive has {len(found)} {base} files; expected one')
    return found[0] if found else None


def read_zip(data):
    """(report text or None, HAR bytes or None, entry count) from a ZIP, refusing the archive on any bad entry."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        entries = archive.infolist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, OSError) as exc:
        raise Refused(f'not a readable ZIP archive: {exc}')
    if len(entries) > MAX_ENTRIES:
        raise Refused(f'the archive has {len(entries)} entries, over the {MAX_ENTRIES}-entry limit')
    seen, total = set(), 0
    for info in entries:
        problem = entry_problem(info)
        if problem:
            raise Refused(problem + '; nothing was imported')
        key = info.filename.rstrip('/').lower()
        if key in seen:
            raise Refused(f'entry {shown(info.filename)} appears twice; nothing was imported')
        seen.add(key)
        total += info.file_size
    if total > MAX_TOTAL:
        raise Refused(f'the archive expands to {total} bytes, over the {MAX_TOTAL}-byte limit; nothing was imported')
    report_info, har_info = find(entries, REPORT_NAME), find(entries, HAR_NAME)
    if report_info is None and har_info is None:
        raise Refused(f'the archive has neither {REPORT_NAME} nor {HAR_NAME}; nothing was imported')
    try:
        report = read_member(archive, report_info, MAX_REPORT).decode('utf-8', 'replace') if report_info else None
        har = read_member(archive, har_info, MAX_HAR) if har_info else None
    except (zipfile.BadZipFile, RuntimeError, EOFError, OSError, ValueError) as exc:
        if isinstance(exc, Refused):
            raise
        raise Refused(f'the archive could not be read: {exc}; nothing was imported')
    return report, har, len(entries)


# ---- report.md ----------------------------------------------------------------------------

def clean(text):
    text = redact(re.sub(r'[\x00-\x08\x0b-\x1f\x7f]', '', str(text))).strip()
    return text[:MAX_TEXT] + (' [cut]' if len(text) > MAX_TEXT else '')


def parse_report(text):
    """Title, steps, expected, actual and start URL from a Markdown bug report.

    The first `# ` heading is the title. Under a `##` heading that names steps, each list item is a step; under
    one that names expected or actual behaviour, the text is kept. The first http(s) URL is the start page."""
    out = {'title': '', 'steps': [], 'expected': '', 'actual': '', 'url': ''}
    section, buffers = None, {'expected': [], 'actual': []}
    for line in text.splitlines():
        heading = re.match(r'^(#{1,6})\s+(.*?)\s*#*\s*$', line)
        if heading:
            level, words = len(heading.group(1)), heading.group(2).lower()
            if level == 1 and not out['title']:
                out['title'] = clean(heading.group(2))
                section = None
            elif 'step' in words or 'reproduce' in words:
                section = 'steps'
            elif 'expected' in words:
                section = 'expected'
            elif 'actual' in words or 'observed' in words or 'what happened' in words:
                section = 'actual'
            else:
                section = None
            continue
        if not out['url']:
            found = re.search(r'https?://[^\s<>()\[\]"\'`]+', line)
            if found:
                out['url'] = clean_url(found.group(0))
        item = re.match(r'^\s*(?:[-*+]|\d+[.)])\s+(.*)$', line)
        if section == 'steps' and item and item.group(1).strip() and len(out['steps']) < 100:
            out['steps'].append(clean(item.group(1)))
        elif section in buffers and line.strip():
            buffers[section].append(line.strip())
    for key, lines in buffers.items():
        out[key] = clean(' '.join(lines))
    return out


# ---- network.har --------------------------------------------------------------------------

def clean_url(url):
    """A URL without user info or fragment, every query value replaced, and secret-looking text redacted."""
    try:
        parts = urlsplit(str(url))
        host = parts.hostname or ''
        if parts.port:
            host += f':{parts.port}'
        query = '&'.join(f'{k}=<redacted>' for k, _ in parse_qsl(parts.query, keep_blank_values=True))
        url = urlunsplit((parts.scheme, host, parts.path, query, ''))
    except ValueError:
        url = '<unreadable URL>'
    return redact(url)[:500]


def parse_har(data):
    """Requests (method, url, status, started) from HAR 1.2 JSON; headers, cookies and bodies are never read."""
    try:
        doc = json.loads(data.decode('utf-8-sig'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise Refused(f'{HAR_NAME} is not JSON: {exc}')
    log = doc.get('log') if isinstance(doc, dict) else None
    entries = log.get('entries') if isinstance(log, dict) else None
    if not isinstance(entries, list):
        raise Refused('not a HAR file: no log.entries list')
    requests = []
    for entry in entries[:MAX_REQUESTS]:
        if not isinstance(entry, dict):
            continue
        request = entry.get('request') if isinstance(entry.get('request'), dict) else {}
        response = entry.get('response') if isinstance(entry.get('response'), dict) else {}
        method = request.get('method')
        url = request.get('url')
        if not isinstance(method, str) or not re.fullmatch(r'[A-Za-z]{1,16}', method) or not isinstance(url, str):
            continue
        status_code = response.get('status')
        content = response.get('content') if isinstance(response.get('content'), dict) else {}
        mime = content.get('mimeType') if isinstance(content.get('mimeType'), str) else ''
        requests.append({'method': method.upper(), 'url': clean_url(url),
                         'status': status_code if type(status_code) is int else None,
                         'mime': re.sub(r'[^\w.+/-]', '', mime.split(';')[0])[:80],
                         'started': str(entry.get('startedDateTime', ''))[:40]})
    pages = [clean(p.get('title', '')) for p in (log.get('pages') or []) if isinstance(p, dict) and p.get('title')]
    return requests, pages[:100], len(entries)


def failed(request):
    return request['status'] is not None and (request['status'] >= 400 or request['status'] == 0)


def observed_api(requests):
    """Distinct `METHOD scheme://host/path` for requests that are not pages or static files."""
    seen = []
    for r in requests:
        path = urlsplit(r['url']).path
        if STATIC.search(path) or r['mime'].startswith(('image/', 'font/', 'text/css', 'text/html')) \
                or 'javascript' in r['mime']:
            continue
        parts = urlsplit(r['url'])
        key = f"{r['method']} {urlunsplit((parts.scheme, parts.netloc, parts.path, '', ''))}"
        if key not in seen:
            seen.append(key)
    return seen


# ---- the drafts ---------------------------------------------------------------------------

def drafts(import_id, report, requests, pages):
    failures = [r for r in requests if failed(r)][:50]
    title = report.get('title') or (f"{failures[0]['method']} {urlsplit(failures[0]['url']).path} returned "
                                     f"{failures[0]['status']}" if failures else 'Imported session (no title in the report)')
    steps = report.get('steps') or [f'open {p}' for p in pages] or \
        [f"{r['method']} {r['url']}" for r in requests if r['method'] == 'GET' and r['mime'] == 'text/html'][:20]
    bug = {'version': 1, 'draft': True, 'label': LABEL, 'imported_from': import_id,
           'id': None, 'title': title, 'severity': None, 'how_known': 'reported', 'status': 'open', 'flows': [],
           'reported': {'steps': steps, 'expected': report.get('expected', ''), 'actual': report.get('actual', ''),
                        'start_url': report.get('url', '')},
           'failed_requests': [{k: r[k] for k in ('method', 'url', 'status')} for r in failures],
           'next': 'Reproduce it with ct.py run on a registered flow, then ct-import-session.py link; record it in '
                   'bugs.yaml (how_known: ran, found_in.run) only after a run reproduced it.'}
    journey = {'version': 1, 'draft': True, 'label': LABEL, 'imported_from': import_id,
               'id': None, 'title': 'Reproduce: ' + title, 'goal': None, 'persona': None, 'priority': None,
               'variant': 'normal', 'start': report.get('url') or (urlsplit(requests[0]['url'])._replace(
                   path='/', query='').geturl() if requests else ''),
               'steps': [{'do': s, 'see': ''} for s in steps]
               + ([{'do': 'check the result', 'see': report['expected']}] if report.get('expected') else []),
               'test_file': None, 'status': 'untested',
               'next': 'Fill goal, persona and priority, write the test, add it to flows.yaml without `draft:`, '
                       'then run it with ct.py run.'}
    return bug, journey


def dump_yaml(doc):
    head = (f'# Imported session: {LABEL}. A draft; it never counts toward READY (docs/import.md).\n')
    return head + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)


# ---- writing ------------------------------------------------------------------------------

def write(root, relative, text):
    try:
        project_write_text(root, relative, text)
    except UnsafeWrite as exc:
        raise Refused(str(exc))


def ensure_folder(root):
    if not (root / '.clickthrough').is_dir() or (root / '.clickthrough').is_symlink():
        raise Refused(f'no .clickthrough/ folder in {root.name}; install Clickthrough first (clickthrough init)')
    ignore = f'{IMPORTS_DIR}/.gitignore'
    if not (root / ignore).is_file():
        write(root, ignore, '# Written by ct-import-session.py: imported recordings are private, never committed.\n*\n')


def import_file(root, path):
    data = read_input(path)
    sha = hashlib.sha256(data).hexdigest()
    import_id = 'IMP-' + sha[:12]
    folder = root / IMPORTS_DIR / import_id
    if (folder / 'import.json').is_file() and not folder.is_symlink():
        return {'id': import_id, 'already_imported': True, 'folder': f'{IMPORTS_DIR}/{import_id}'}
    if data[:4] == b'PK\x03\x04' or data[:4] == b'PK\x05\x06':
        kind = 'session-recorder-zip'
        report_text, har, entries = read_zip(data)
    else:
        kind, report_text, har, entries = 'har', None, data, None
    report = parse_report(report_text) if report_text else {}
    requests, pages, total = parse_har(har) if har is not None else ([], [], 0)
    if yaml is None:
        raise Refused('PyYAML is missing (python3 -m pip install pyyaml)')
    bug, journey = drafts(import_id, report, requests, pages)
    record = {'version': 1, 'id': import_id, 'label': LABEL, 'kind': kind, 'source_name': clean(Path(path).name)[:200],
              'source_sha256': sha, 'imported_at': now(), 'zip_entries': entries,
              'has_report': report_text is not None, 'has_har': har is not None,
              'requests': len(requests), 'requests_in_har': total, 'failed_requests': len(bug['failed_requests']),
              'reproductions': []}
    ensure_folder(root)
    base = f'{IMPORTS_DIR}/{import_id}'
    write(root, f'{base}/draft-bug.yaml', dump_yaml(bug))
    write(root, f'{base}/draft-journey.yaml', dump_yaml(journey))
    write(root, f'{base}/requests.json', json.dumps({'version': 1, 'label': LABEL, 'requests': requests,
                                                     'observed_api': observed_api(requests)}, indent=2) + '\n')
    write(root, f'{base}/import.json', json.dumps(record, indent=2) + '\n')   # last: marks the import complete
    return {**record, 'folder': base, 'already_imported': False}


def load_record(root, import_id):
    if not re.fullmatch(r'IMP-[0-9a-f]{12}', import_id or ''):
        raise Refused(f'{shown(import_id)} is not an import id (IMP- and 12 hex digits; see `list`)')
    path = root / IMPORTS_DIR / import_id / 'import.json'
    if path.is_symlink() or not path.is_file():
        raise Refused(f'no import {import_id} in {IMPORTS_DIR}/')
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise Refused(f'{IMPORTS_DIR}/{import_id}/import.json cannot be read: {exc}')
    if not isinstance(record, dict) or record.get('id') != import_id or not isinstance(record.get('reproductions'), list):
        raise Refused(f'{IMPORTS_DIR}/{import_id}/import.json is not an import record')
    return record


def list_imports(root):
    folder = root / IMPORTS_DIR
    out = []
    if folder.is_dir() and not folder.is_symlink():
        for child in sorted(folder.iterdir()):
            if re.fullmatch(r'IMP-[0-9a-f]{12}', child.name):
                try:
                    out.append(load_record(root, child.name))
                except Refused:
                    continue
    return out


def history_receipts(root, flow):
    script = Path(__file__).resolve().parent / 'ct-history.py'
    try:
        out = subprocess.run([sys.executable, '-B', str(script), '--project', str(root), 'flows', '--flow', flow, '--json'],
                             capture_output=True, text=True, timeout=300, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
        data = json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get('flows'), list):
        raise Refused('could not read the receipts (ct-history.py flows failed); nothing was linked')
    return [r for f in data['flows'] if isinstance(f, dict) and f.get('flow_id') == flow
            for r in (f.get('receipts') or []) if isinstance(r, dict)]


def after(stamp, start):
    try:
        return datetime.fromisoformat(stamp) >= datetime.fromisoformat(start)
    except (TypeError, ValueError):
        return False


def link(root, import_id, run_id, flow_id):
    record = load_record(root, import_id)
    if yaml is None:
        raise Refused('PyYAML is missing (python3 -m pip install pyyaml)')
    try:
        registry = yaml.safe_load((root / '.clickthrough/flows.yaml').read_text(encoding='utf-8'))
    except (OSError, yaml.YAMLError) as exc:
        raise Refused(f'.clickthrough/flows.yaml cannot be read: {exc}')
    flows = registry.get('flows') if isinstance(registry, dict) else None
    flow = next((f for f in flows or [] if isinstance(f, dict) and f.get('id') == flow_id), None)
    if flow is None:
        raise Refused(f'flow {shown(flow_id)} is not in .clickthrough/flows.yaml; register the journey first')
    if 'draft' in flow:
        raise Refused(f'flow {flow_id} is still a draft; remove `draft:` once its test is written, then run it')
    receipts = [r for r in history_receipts(root, flow_id) if r.get('run_id') == run_id
                and after(r.get('recorded_at'), record['imported_at'])]
    executed = [r for r in receipts if r.get('evidence_source') == 'executed']
    if not executed:
        what = 'only agent-reported receipts' if receipts else 'no valid receipt recorded after the import'
        raise Refused(f'run {shown(run_id)} has {what} for flow {flow_id}; a reproduction needs a run the test '
                      'executed (ct.py run). Nothing was linked')
    outcome = 'reproduced' if any(r.get('status') == 'fail' for r in executed) else 'not_reproduced'
    chosen = [r for r in executed if (r.get('status') == 'fail') == (outcome == 'reproduced')][-1]
    entry = {'run_id': run_id, 'flow': flow_id, 'outcome': outcome, 'attempt': chosen.get('attempt'),
             'receipt_recorded_at': chosen.get('recorded_at'), 'linked_at': now()}
    record['reproductions'] = [e for e in record['reproductions']
                               if not (e.get('run_id') == run_id and e.get('flow') == flow_id)] + [entry]
    write(root, f'{IMPORTS_DIR}/{import_id}/import.json', json.dumps(record, indent=2) + '\n')
    return {'id': import_id, 'label': LABEL, **entry}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog='ct-import-session.py', description=__doc__.split('\n\n')[0])
    parser.add_argument('--project', default='.', help='project root containing .clickthrough/')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('command', help='FILE to import, or `list`, or `link IMPORT_ID`')
    parser.add_argument('import_id', nargs='?')
    parser.add_argument('--run-id')
    parser.add_argument('--flow')
    args = parser.parse_args(argv)
    root = Path(args.project).resolve()
    try:
        if args.command == 'list':
            result = {'imports': list_imports(root)}
            lines = [f"{r['id']}  {r['label']}  {r.get('source_name', '')}  reproductions: "
                     + (', '.join(f"{e['outcome']} in run {e['run_id']} ({e['flow']})" for e in r['reproductions']) or 'none')
                     for r in result['imports']] or ['no imports']
        elif args.command == 'link':
            if not (args.import_id and args.run_id and args.flow):
                raise Refused('usage: ct-import-session.py link IMPORT_ID --run-id RUN --flow FLOW')
            result = link(root, args.import_id, args.run_id, args.flow)
            lines = [f"{result['id']}: {result['outcome']} by run {result['run_id']} (flow {result['flow']}). "
                     f"The import stays {LABEL}; the run's own receipt is the evidence."]
        else:
            if args.import_id or args.run_id or args.flow:
                raise Refused('usage: ct-import-session.py FILE (no other arguments)')
            result = import_file(root, args.command)
            if result['already_imported']:
                lines = [f"{result['id']}: already imported in {result['folder']}/; nothing was written"]
            else:
                lines = [f"{result['id']}: imported into {result['folder']}/ as a draft bug and a draft journey, "
                         f"{LABEL}. They never count toward READY.",
                         f"  {result['requests']} requests, {result['failed_requests']} failed; report.md "
                         f"{'read' if result['has_report'] else 'absent'}.",
                         '  Next: register the journey as a flow with a test, run it with ct.py run, then '
                         f"ct-import-session.py link {result['id']} --run-id RUN --flow FLOW."]
    except Refused as exc:
        if args.json:
            print(json.dumps({'error': str(exc)}))
        print(f'ct-import-session: refused: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2) if args.json else '\n'.join(lines))
    return 0


if __name__ == '__main__':
    sys.exit(main())
