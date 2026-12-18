#!/usr/bin/env python3
"""Independent review of the flow plan (before testing) or the evidence (before a verdict).

    packet  --kind plan|evidence [--run-id RUN] --out DIR   build what the reviewer may see
    launch  --packet DIR [--reviewer CMD --max-cost-usd N]  hand the packet to a fresh session
    record  --packet DIR --findings FILE                    store the reviewer's findings
    status  [--run-id RUN] [--json]                         list findings and their state
    resolve --finding REVIEW:ID --change TEXT               close a finding with what changed
    accept  --finding REVIEW:ID --by WHO --reason TEXT      leave it unchanged, saying who decided and why

A reviewer adapter is an executable command that reads one JSON object on stdin and
writes JSON on stdout (the ct-evals.py contract). No model or provider is chosen here.
This tool cannot prove the reviewer was a separate session; see docs/fresh-review.md.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import uuid
import yaml
from ct_core import (AGENT_REPORTED, CAPTURE_TYPES, atomic_json, digest, identity, load_review, local_file, redact,
                     redact_document, redact_stream,
                     review_record_hash, review_shape_problem)

HERE = Path(__file__).resolve().parent
SEVERITIES = ('critical', 'high', 'medium', 'low')
TEXT_TYPES = {'.txt', '.log', '.json', '.jsonl', '.har', '.cast', '.md', '.yaml', '.yml', '.csv', '.html'}
LIMIT = ('ct-review cannot prove the reviewer ran in a separate session. It records the packet hash, '
         'the adapter command, timestamps and the reviewer\'s self-reported harness and model; '
         'independence itself is self-reported.')
SEAL = ('The record hash is keyless: it catches an edit made outside ct-review, but anyone who can '
        'rewrite these files can also recompute the hashes.')
QUESTIONS = {
    'plan': [
        ('missing', 'Which user journeys, roles or failure cases are missing? Compare the purpose and intent sources with the personas, goals and flows.'),
        ('ambiguous', 'Which expectations (step `see`, `persisted`, case `expectation`, coverage `expected`) are ambiguous or cannot be tested as written?'),
        ('assumption', 'Which assumptions are unstated (data, accounts, order of steps, environment, who can do what)?'),
        ('not_applicable', 'What was marked not applicable or excluded without a good reason?'),
    ],
    'evidence': [
        ('unsupported_pass', 'Which passes lack an observation that supports the expectation?'),
        ('mismatch', 'Where does an assertion not match the expectation it claims to check?'),
        ('not_reproducible', 'Which findings or bugs cannot be reproduced or confirmed from this packet?'),
        ('unverified', 'What remains unverified (not run, only traced, blocked, missing artifacts or receipts)?'),
    ],
}
KINDS = {
    'plan': ('missing_journey', 'missing_role', 'missing_failure_case', 'ambiguous_expectation',
             'untestable_expectation', 'unstated_assumption', 'weak_not_applicable', 'other'),
    'evidence': ('unsupported_pass', 'assertion_mismatch', 'not_reproducible', 'unverified', 'other'),
}
# Plan reviewers see what was intended, never what happened.
PLAN_FIELDS = {
    'personas': ('id', 'name', 'goal', 'role', 'description'),
    'goals': ('id', 'title', 'persona', 'personas', 'cases'),
    'surfaces': ('id', 'area', 'type', 'name', 'location', 'source', 'personas', 'reach', 'leads_to', 'excluded', 'cases'),
    'flows': ('id', 'goal', 'route', 'title', 'persona', 'priority', 'variant', 'surfaces', 'start',
              'preconditions', 'steps', 'persisted', 'side_effects', 'target', 'read_only'),
}
RESULT_KEYS = {'status', 'result', 'results', 'observed', 'passed', 'last_run', 'evidence', 'note', 'notes'}


def now():
    return datetime.now(timezone.utc).isoformat()


def fail(message):
    sys.exit('ct-review: ' + message)


def scrub(value):
    """ct_core.redact with the packet's stricter pass (ct_core.STRICT_PATTERNS) and personal data masked,
    because a packet leaves the builder's hands. The patterns are ct_core's, shared with ct.py export,
    ct-summary, the dashboard and ct-trace. Still pattern-based: it cannot recognise every secret (see
    docs/fresh-review.md)."""
    return redact(value, personal=True, strict=True)


def scrub_text(text, suffix):
    """A text file scrubbed for the packet. JSON is scrubbed as a whole (redact_document), so a secret split
    across its strings, such as a private key printed one line per value, is caught; in an asciinema
    recording (.cast) the output events are also read as one stream, because a terminal splits text into
    chunks anywhere."""
    if suffix in ('.json', '.har'):
        try:
            return json.dumps(redact_document(json.loads(text), personal=True, strict=True), indent=2) + '\n'
        except ValueError:
            pass
    if suffix in ('.jsonl', '.cast'):
        records, parsed = [], []
        for line in text.splitlines():
            try:
                records.append(json.loads(line))
                parsed.append(True)
            except ValueError:
                records.append(line)
                parsed.append(False)
        if suffix == '.cast':
            for code in {r[1] for r in records if is_event(r)}:
                events = [r for r in records if is_event(r) and r[1] == code]
                for event, data in zip(events, redact_stream([e[2] for e in events], personal=True, strict=True)):
                    event[2] = data
        # An event's code ('o', 'i') is not text: read without it, a match that runs on from one event's
        # data reaches the next event's data instead of replacing its code.
        codes = {k: r.pop(1) for k, r in enumerate(records) if suffix == '.cast' and is_event(r)}
        records = redact_document(records, personal=True, strict=True)
        for k, code in codes.items():
            records[k].insert(1, code)
        return '\n'.join(json.dumps(r) if p else r for r, p in zip(records, parsed)) + '\n'
    return scrub(text)


def is_event(record):
    """An asciinema event: [time, code, data], the time a number and the code one of asciinema's event codes
    (o output, i input, m marker, r resize, x exit). Any other list (["Authorization", "Bearer ...", ...],
    [0.1, "password=...", "o"]) is data: its second item is text and is scrubbed like every other string,
    never set aside as a code."""
    return (isinstance(record, list) and len(record) >= 3 and isinstance(record[0], (int, float))
            and not isinstance(record[0], bool) and isinstance(record[1], str)
            and re.fullmatch(r'[oirmx]', record[1]) is not None and isinstance(record[2], str))


def load_yaml(path):
    with open(path, encoding='utf-8') as stream:
        return yaml.safe_load(stream) or {}


def runs_dir(root):
    path = (root / '.clickthrough/runs').resolve()
    if not path.is_dir():
        fail('no .clickthrough/runs folder; install Clickthrough and start a run first')
    return path


def current_run(root, run_id):
    runs = runs_dir(root)
    if not run_id:
        pointer = runs / 'CURRENT'
        run_id = pointer.read_text().strip() if pointer.is_file() else ''
    if not run_id or not re.fullmatch(r'[\w.\-]+', run_id) or not (runs / run_id / 'run.json').is_file():
        fail('no run: pass --run-id or start one with new-run.sh')
    return run_id


def inside_runs(root, path):
    runs = runs_dir(root)
    path = Path(path).resolve()
    if path == runs or not path.is_relative_to(runs):
        fail(f'refusing to write outside the private runs folder ({runs})')
    return path


def packet_hash(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


class Packet:
    def __init__(self, root, out, include_binaries):
        self.root, self.out, self.include_binaries = root, out, include_binaries
        self.files, self.listed, self.written = [], [], {}
        self.agent_reported = []  # agent-reported passes and the captures copied for them (evidence packets)

    def write_json(self, name, data):
        atomic_json(self.out / name, data)

    def write_text(self, name, text):
        path = self.out / name
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(text, encoding='utf-8')

    def copy(self, relative, into, binary=False):
        """Text is copied redacted; binaries are listed by path and hash unless asked for (or `binary`).
        Returns the manifest entry."""
        try:
            source = local_file(self.root, relative, nonempty=False)
        except ValueError as exc:
            self.listed.append({'path': relative, 'sha256': None, 'copied': False, 'note': str(exc)})
            return self.listed[-1]
        # The copy's place comes from where the source really is, never from the
        # raw registry text: `a/../../x` must not steer a write out of the packet.
        name = source.relative_to(self.root.resolve()).as_posix()
        entry = {'path': name, 'sha256': digest(source)}
        if name != relative:
            entry['registry_path_normalised'] = True
        target = into + '/' + name
        path = (self.out / target).resolve()
        if not path.is_relative_to((self.out / into).resolve()):
            entry.update(copied=False, note='refused: copy would land outside the packet folder')
            self.listed.append(entry)
            return entry
        if target in self.written:  # the same file named twice, e.g. `a/../a/log.txt`
            entry.update(self.written[target])
            self.listed.append(entry)
            return entry
        suffix = source.suffix.lower()
        text = None
        if suffix in TEXT_TYPES:
            try:
                text = source.read_text(encoding='utf-8')
            except UnicodeDecodeError:
                text = None
        if text is not None:
            self.write_text(target, scrub_text(text, suffix))
            entry.update(copied=True, redacted=True, packet_path=target)
        elif self.include_binaries or binary:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            path.write_bytes(source.read_bytes())
            entry.update(copied=True, redacted=False, packet_path=target)
        else:
            entry.update(copied=False, note='binary: listed by hash, not copied (use --include-binaries)')
        if entry['copied']:
            self.written[target] = {k: entry[k] for k in ('copied', 'redacted', 'packet_path')}
        self.listed.append(entry)
        return entry

    def seal(self):
        for path in sorted(p for p in self.out.rglob('*') if p.is_file()):
            self.files.append({'path': path.relative_to(self.out).as_posix(), 'sha256': digest(path)})
        return self.files


def lists(entry, key):
    value = entry.get(key) if isinstance(entry, dict) else None
    return list(value) if isinstance(value, list) else []


def pick(entry, fields):
    return {k: entry[k] for k in fields if k in entry}


def expectations(root, registry, results):
    """Case cards and coverage checks. Without results, only not-applicable reasons survive."""
    cards = {}
    for entity in (registry.get('surfaces') or []) + (registry.get('goals') or []):
        if not isinstance(entity, dict) or not entity.get('cases'):
            continue
        try:
            card = load_yaml(local_file(root, entity['cases']))
        except (ValueError, OSError, yaml.YAMLError) as exc:
            cards[entity.get('id')] = {'error': f'case card unreadable: {exc}'}
            continue
        if isinstance(card, dict):
            card = {k: v for k, v in card.items() if k not in RESULT_KEYS}
            card['cases'] = [{k: v for k, v in c.items() if k not in RESULT_KEYS} if isinstance(c, dict) else c
                             for c in lists(card, 'cases')]
        cards[entity.get('id')] = card
    coverage = []
    try:
        for check in lists(load_yaml(local_file(root, '.clickthrough/coverage.yaml')), 'checks'):
            if not isinstance(check, dict):
                continue
            item = pick(check, ('id', 'category', 'expected', 'flows'))
            if results:
                item.update(pick(check, ('status', 'reason', 'verification')))
            elif check.get('status') == 'not_applicable':
                item.update(not_applicable=True, reason=check.get('reason', ''))
            coverage.append(item)
    except (ValueError, OSError, yaml.YAMLError) as exc:
        coverage.append({'error': f'coverage.yaml unreadable: {exc}'})
    return cards, coverage


def plan_contents(root, registry, packet):
    spec = {'product': pick(registry.get('product') or {}, ('name', 'purpose', 'intent_sources'))}
    for key, fields in PLAN_FIELDS.items():
        spec[key] = [pick(e, fields) for e in registry.get(key) or [] if isinstance(e, dict)]
    spec['areas'] = []
    for area in registry.get('areas') or []:
        item = pick(area, ('id', 'name'))
        if area.get('status') == 'excluded':
            item.update(excluded=True, reason=area.get('note', ''))
        spec['areas'].append(item)
    for entity in spec['surfaces'] + spec['goals']:
        entity.pop('cases', None)
    spec['case_cards'], spec['coverage'] = expectations(root, registry, results=False)
    spec = scrub(spec)
    not_copied = []
    for source in spec['product'].get('intent_sources') or []:
        if isinstance(source, str) and not Path(source).is_absolute() and (root / source).is_file():
            packet.copy(source, 'sources')
        else:
            not_copied.append(source)
    spec['intent_sources_not_copied'] = not_copied
    packet.write_json('spec.json', spec)
    return spec['case_cards'], spec['coverage'], []


def evidence_contents(root, registry, packet):
    flows = []
    for flow in registry.get('flows') or []:
        if not isinstance(flow, dict):
            continue
        item = pick(flow, PLAN_FIELDS['flows'] + ('status', 'confidence', 'trace', 'failure_class', 'finding', 'bug', 'test_file', 'last_run'))
        last = flow.get('last_run') or {}
        receipt = None
        if isinstance(last, dict) and last.get('result'):
            try:
                receipt = json.loads(local_file(root, last['result']).read_text())
            except (ValueError, OSError) as exc:
                receipt = {'error': f'receipt unreadable: {exc}'}
        item['receipt'] = receipt
        paths = [a.get('path') for a in lists(receipt, 'artifacts') if isinstance(a, dict)]
        paths += lists(last, 'evidence')
        # For an agent-reported pass the captures are the only evidence the agent did not write itself,
        # so they are always copied: a reviewer who cannot see them cannot check the pass.
        walked = flow.get('status') == 'pass' and isinstance(receipt, dict) \
            and receipt.get('evidence_source') == AGENT_REPORTED
        captures = []
        for path in dict.fromkeys(p for p in paths if isinstance(p, str)):
            capture = walked and Path(path).suffix.lower() in CAPTURE_TYPES
            entry = packet.copy(path, 'artifacts', binary=capture)
            if capture:
                captures.append({k: entry.get(k) for k in ('path', 'sha256', 'packet_path')})
        if walked:
            packet.agent_reported.append({'flow': flow.get('id'), 'captures': captures,
                                          'copied': bool(captures) and all(c['packet_path'] for c in captures)})
        flows.append(item)
    packet.write_json('flows.json', scrub(flows))
    bugs = []
    if (root / '.clickthrough/bugs.yaml').is_file():
        try:
            bugs = lists(load_yaml(root / '.clickthrough/bugs.yaml'), 'bugs')
        except (OSError, yaml.YAMLError) as exc:
            bugs = [{'error': f'bugs.yaml unreadable: {exc}'}]
        for bug in bugs:
            for path in dict.fromkeys(lists(bug, 'proof') + lists(bug, 'evidence')):
                if isinstance(path, str):
                    packet.copy(path, 'artifacts')
    packet.write_json('bugs.json', scrub(bugs))
    cards, coverage = expectations(root, registry, results=True)
    packet.write_json('expectations.json', scrub({'case_cards': cards, 'coverage': coverage}))
    check = subprocess.run([sys.executable, str(HERE / 'ct-check.py'), '--json', '--file',
                            str(root / '.clickthrough/flows.yaml')], capture_output=True, text=True, cwd=root)
    try:
        checker = json.loads(check.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        checker = {'error': 'checker produced no JSON', 'stderr': check.stderr[-2000:]}
    packet.write_json('checker.json', scrub({'exit_code': check.returncode, 'output': checker}))
    return cards, coverage, bugs


def known_ids(registry, cards, coverage, bugs):
    ids = {'product'}
    for key in ('personas', 'areas', 'surfaces', 'goals', 'flows'):
        ids.update(e['id'] for e in registry.get(key) or [] if isinstance(e, dict) and isinstance(e.get('id'), str))
    for card in cards.values():
        ids.update(c['id'] for c in lists(card, 'cases') if isinstance(c, dict) and isinstance(c.get('id'), str))
    ids.update(c['id'] for c in coverage + bugs if isinstance(c, dict) and isinstance(c.get('id'), str))
    return sorted(ids)


def instructions(kind, manifest):
    lines = [f'# Independent {kind} review', '',
             'You are reviewing work you did not do. Read only the files in this folder.',
             'Do not open the builder\'s conversation, the product repository, or its',
             '`.clickthrough/` folder beyond this packet. Do not fix anything.', '',
             'Files: ' + ', '.join(f['path'] for f in manifest['files']) + '.', '']
    if kind == 'evidence':
        lines += ['Binary artifacts that were not copied are listed in `manifest.json` under',
                  '`artifacts` with their hash. A pass that rests only on an artifact you cannot',
                  'see is not confirmed by this packet: say so.', '']
    walked = manifest.get('agent_reported_passes') or []
    lines += ['## Questions', '']
    lines += [f'{n}. {text}' for n, (_, text) in enumerate(QUESTIONS[kind], 1)]
    if walked:
        lines += [f'{len(QUESTIONS[kind]) + 1}. Agent-reported passes ({", ".join(str(w["flow"]) for w in walked)}): '
                  'an agent walked these flows with its own tools; the captures in `artifacts/` are the only part '
                  'it did not write. Open each capture listed for them in `manifest.json` `agent_reported_passes`: '
                  'does each capture show what the assertion naming it says was observed? Report a capture that does '
                  'not, or is missing, as `unsupported_pass`.',
                  '', 'List in `examined` each of those flows with the sha256 of every capture you opened. '
                  'A review with no findings that does not list them all does not count as a current review.']
    lines += ['', 'List in `examined` every flow whose evidence you checked, with the sha256 of each artifact you '
              'opened for it (`"captures": []` for a flow whose JSON files only you read; list the flow all the same). '
              'A review whose `examined` is empty does not satisfy `ct-check.py --require-review`.']
    lines += ['', '## Findings file', '',
              'Write one JSON (or YAML) file:', '', '```json',
              json.dumps({'harness': 'your harness', 'model': 'your model id', 'fresh_session': True,
                          'packet_sha256': manifest['packet_sha256'],
                          'examined': [{'flow': walked[0]['flow'] if walked else 'one flow id you checked',
                                        'captures': ['sha256 of each artifact of this flow you opened']}],
                          'findings': [{'id': 'R1', 'target': 'one id from manifest.json ids',
                                        'kind': KINDS[kind][0], 'statement': 'what is wrong and why, in one or two sentences',
                                        'severity': 'high'}]}, indent=2), '```', '',
              '- `target`: a flow, case, surface, goal, persona, coverage check or bug id listed in',
              '  `manifest.json` `ids`, or `product` for the whole product.',
              '- `kind`: one of ' + ', '.join(f'`{k}`' for k in KINDS[kind]) + '.',
              '- `severity`: ' + ', '.join(f'`{s}`' for s in SEVERITIES) + '.',
              '- No findings is a valid answer only if you checked every question. Use an empty list.',
              '', '## Limit', '', LIMIT, '']
    return '\n'.join(lines)


def cmd_packet(args, root):
    run_id = current_run(root, args.run_id)
    out = inside_runs(root, args.out)
    if out.exists() and any(out.iterdir()):
        fail(f'{out} is not empty; use a new folder')
    try:
        registry = load_yaml(local_file(root, '.clickthrough/flows.yaml'))
    except (ValueError, OSError, yaml.YAMLError) as exc:
        fail(f'cannot read .clickthrough/flows.yaml: {exc}')
    if not isinstance(registry, dict):
        fail('flows.yaml must be a YAML object')
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    packet = Packet(root, out, args.include_binaries)
    if args.kind == 'plan':
        cards, coverage, bugs = plan_contents(root, registry, packet)
    else:
        cards, coverage, bugs = evidence_contents(root, registry, packet)
    files = packet.seal()
    manifest = {'version': 1, 'kind': args.kind, 'run_id': run_id, 'created_at': now(),
                'product': identity(root), 'registry_sha256': digest(root / '.clickthrough/flows.yaml'),
                'files': files, 'artifacts': packet.listed,
                **({'agent_reported_passes': packet.agent_reported} if args.kind == 'evidence' else {}),
                'ids': known_ids(registry, cards, coverage, bugs), 'kinds': list(KINDS[args.kind]),
                'questions': [{'id': q, 'text': t} for q, t in QUESTIONS[args.kind]], 'limit': LIMIT}
    manifest['packet_sha256'] = packet_hash(files)
    review = instructions(args.kind, manifest)
    (out / 'REVIEW.md').write_text(review, encoding='utf-8')
    manifest['review_sha256'] = hashlib.sha256(review.encode()).hexdigest()
    atomic_json(out / 'manifest.json', manifest)
    print(out)
    return 0


def read_packet(root, directory):
    directory = inside_runs(root, directory)
    try:
        manifest = json.loads((directory / 'manifest.json').read_text())
    except (OSError, ValueError) as exc:
        fail(f'not a review packet: {exc}')
    files = manifest.get('files') if isinstance(manifest, dict) else None
    if not isinstance(files, list) or not all(isinstance(e, dict) and isinstance(e.get('path'), str) for e in files) \
            or not all(isinstance(manifest.get(k), list) for k in ('ids', 'kinds')) \
            or not isinstance(manifest.get('product'), dict) or manifest.get('kind') not in KINDS \
            or not all(isinstance(manifest.get(k), str) for k in ('run_id', 'created_at', 'packet_sha256', 'registry_sha256')):
        fail('not a review packet: manifest.json is malformed')
    for entry in files:
        path = directory / entry['path']
        if not path.is_file() or digest(path) != entry.get('sha256'):
            fail(f"packet changed after it was built: {entry['path']}")
    review = directory / 'REVIEW.md'
    if not review.is_file() or digest(review) != manifest.get('review_sha256'):
        fail('packet changed after it was built: REVIEW.md')
    if packet_hash(files) != manifest.get('packet_sha256'):
        fail('packet manifest does not match its files')
    expected = {e['path'] for e in files} | {'REVIEW.md', 'manifest.json'}
    extra = sorted(p.relative_to(directory).as_posix() for p in directory.rglob('*')
                   if not p.is_dir() and p.relative_to(directory).as_posix() not in expected)
    if extra:
        fail('packet changed after it was built: files not in its manifest: ' + ', '.join(extra[:5]))
    return directory, manifest


def validate(manifest, data):
    if not isinstance(data, dict) or not isinstance(data.get('findings'), list):
        raise ValueError('findings file must be an object with a findings list')
    if not data.get('packet_sha256'):
        raise ValueError('findings file needs packet_sha256 (copy it from the packet manifest.json)')
    if data['packet_sha256'] != manifest['packet_sha256']:
        raise ValueError('findings were written for a different packet')
    ids, seen, errors = set(manifest['ids']), set(), []
    for n, finding in enumerate(data['findings'], 1):
        if not isinstance(finding, dict):
            errors.append(f'finding {n}: must be an object')
            continue
        fid = finding.get('id')
        if not isinstance(fid, str) or not fid or fid in seen or ':' in fid:
            errors.append(f'finding {n}: id must be a unique string without ":"')
        seen.add(fid)
        if finding.get('target') not in ids:
            errors.append(f"{fid}: unknown target {finding.get('target')!r}; use an id from the packet manifest")
        if finding.get('kind') not in manifest['kinds']:
            errors.append(f"{fid}: kind must be one of {', '.join(manifest['kinds'])}")
        if not isinstance(finding.get('statement'), str) or not finding['statement'].strip():
            errors.append(f'{fid}: statement is required')
        if finding.get('severity') not in SEVERITIES:
            errors.append(f"{fid}: severity must be one of {', '.join(SEVERITIES)}")
    examined = data.get('examined', [])
    if not isinstance(examined, list) or not all(
            isinstance(e, dict) and isinstance(e.get('flow'), str) and isinstance(e.get('captures'), list)
            and all(isinstance(c, str) for c in e['captures']) for e in examined):
        errors.append('examined must be a list of {"flow": FLOW_ID, "captures": [SHA256, ...]}')
    if errors:
        raise ValueError('\n'.join(errors))


def core(finding):
    return {k: finding.get(k) for k in ('id', 'target', 'kind', 'statement', 'severity')}


# The record hash and its checks live in ct_core so ct-check.py's readiness gate uses the same ones.
record_hash, shape_problem = review_record_hash, review_shape_problem


def store(root, directory, manifest, data, adapter=None):
    validate(manifest, data)
    examined = [{'flow': e['flow'], 'captures': list(e['captures'])} for e in data.get('examined', [])]
    in_packet = {f.get('sha256') for f in manifest['files']}
    data = scrub(data)  # findings are stored in the private run, but never with a pasted secret
    review_id = f"{manifest['kind']}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    at = now()
    findings = [{**core(f), 'state': 'open', 'history': [{'state': 'open', 'at': at}]} for f in data['findings']]
    record = {'version': 2, 'review_id': review_id, 'kind': manifest['kind'], 'run_id': manifest['run_id'],
              'recorded_at': at,
              'packet': {'path': directory.relative_to(root.resolve()).as_posix(), 'sha256': manifest['packet_sha256'],
                         'created_at': manifest['created_at'], 'product': manifest['product'],
                         'registry_sha256': manifest['registry_sha256']},
              'reviewer': {'harness': data.get('harness', 'unknown'), 'model': data.get('model', 'unknown'),
                           'fresh_session': data.get('fresh_session'), 'self_reported': True},
              'adapter': adapter, 'independence': LIMIT,
              # What the packet showed of agent-reported passes, and what the reviewer says it opened:
              # the gate compares both with the receipts it judges (ct-check.py read_reviews).
              # A capture counts as shown only if a file with its hash is in the sealed packet.
              'agent_reported_passes': [{'flow': w.get('flow'), 'captures': hashes,
                                         'copied': bool(hashes) and all(h in in_packet for h in hashes)}
                                        for w in manifest.get('agent_reported_passes') or [] if isinstance(w, dict)
                                        for hashes in [[c.get('sha256') for c in w.get('captures') or []
                                                        if isinstance(c, dict)]]],
              'examined': examined,
              'findings': findings}
    record['record_sha256'] = record_hash(record)
    path = runs_dir(root) / manifest['run_id'] / 'reviews' / (review_id + '.json')
    path.parent.mkdir(exist_ok=True, mode=0o700)
    atomic_json(path, record)
    return review_id, findings


def cmd_record(args, root):
    directory, manifest = read_packet(root, args.packet)
    try:
        data = load_yaml(args.findings)
        review_id, findings = store(root, directory, manifest, data)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        fail(f'findings rejected:\n{exc}')
    print(f'recorded {len(findings)} finding(s) as review {review_id}')
    return 0


def cmd_launch(args, root):
    directory, manifest = read_packet(root, args.packet)
    if not args.reviewer:
        print(f'Hand the packet to a NEW session that has none of this conversation:\n'
              f'  1. Copy {directory} to a folder outside this project.\n'
              f'  2. In a new session started in that folder, load the ct-review skill and read REVIEW.md.\n'
              f'  3. It writes findings.json there; it does not fix anything.\n'
              f'  4. Back here: ct-review.py record --packet {directory} --findings <copy>/findings.json\n'
              f'{LIMIT}')
        return 0
    if args.timeout <= 0 or args.max_cost_usd is None or args.max_cost_usd <= 0:
        fail('--reviewer needs a positive --timeout and --max-cost-usd')
    request = {'packet': str(directory), 'kind': manifest['kind'], 'packet_sha256': manifest['packet_sha256'],
               'instructions': (directory / 'REVIEW.md').read_text(), 'fresh_session': True,
               'max_cost_usd': args.max_cost_usd, 'timeout_seconds': args.timeout}
    started = now()
    try:
        out = subprocess.run(shlex.split(args.reviewer), input=json.dumps(request), text=True,
                             capture_output=True, timeout=args.timeout, cwd=directory)
        if out.returncode:
            raise ValueError('reviewer adapter failed: ' + out.stderr[-1000:])
        data = json.loads(out.stdout)
        if not isinstance(data, dict):
            raise ValueError('reviewer adapter must return a JSON object')
        cost = data.get('cost_usd')
        if not isinstance(cost, (int, float)) or not 0 <= cost <= args.max_cost_usd:
            raise ValueError('reviewer adapter did not honor/report the cost cap')
        adapter = {'command': args.reviewer, 'started_at': started, 'ended_at': now(), 'cost_usd': cost,
                   'max_cost_usd': args.max_cost_usd, 'timeout_seconds': args.timeout, 'output': scrub(data)}
        review_id, findings = store(root, directory, manifest, data, adapter)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        fail(f'review not recorded: {exc}')
    print(f'recorded {len(findings)} finding(s) from the reviewer adapter as review {review_id}')
    return 0


def reviews(root, run_id):
    folder = runs_dir(root) / run_id / 'reviews'
    return sorted(folder.glob('*.json')) if folder.is_dir() else []


def cmd_status(args, root):
    run_id = current_run(root, args.run_id)
    current = identity(root)['product_sha256']
    report = []
    for path in reviews(root, run_id):
        record, problem = load_review(path)
        entry = dict(record or {})
        entry.update(file=path.name, tampered=problem is not None, problem=problem)
        if problem is None or shape_problem(record) is None:
            entry['product_current'] = record['packet']['product'].get('product_sha256') == current
        report.append(entry)
    if args.json:
        print(json.dumps({'run_id': run_id, 'limit': LIMIT, 'integrity': SEAL, 'reviews': report}, indent=2))
        return 0
    print(f'Reviews for run {run_id}')
    print('Limit: ' + LIMIT)
    print('Integrity: ' + SEAL)
    if not report:
        print('No review recorded.')
    for record in report:
        if 'product_current' not in record:  # malformed: show nothing it claims
            print(f"\n{record['file']}\n  WARNING: invalid or tampered review record ({record['problem']}); its findings are not shown")
            continue
        reviewer = record['reviewer']
        adapter = record.get('adapter')
        via = adapter.get('command') if isinstance(adapter, dict) else 'findings file'
        print(f"\n{record['review_id']}  {record.get('kind')}  packet {str(record['packet'].get('sha256'))[:12]}  "
              f"reviewer {reviewer.get('harness')}/{reviewer.get('model')} (self-reported, via {via})")
        if not record['product_current']:
            print('  product changed since this packet was built')
        if record['tampered']:
            print(f"  WARNING: tampered: {record['problem']}")
        if not record['findings']:
            print('  no findings')
        for f in record['findings']:
            print(f"  [{f['state']}] {record['review_id']}:{f['id']}  {f.get('severity')}  {f.get('kind')}  {f.get('target')}: {f.get('statement')}")
            last = f['history'][-1]
            if f['state'] == 'resolved':
                print(f"      changed: {last['change']}")
            elif f['state'] == 'accepted':
                print(f"      accepted by {last['by']}: {last['reason']}")
    return 0


def transition(args, root, state, details):
    run_id = current_run(root, args.run_id)
    review_id, _, fid = args.finding.partition(':')
    path = runs_dir(root) / run_id / 'reviews' / (review_id + '.json')
    if not re.fullmatch(r'[\w.\-]+', review_id) or not path.is_file():
        fail(f'unknown review {review_id!r} in run {run_id}')
    record, problem = load_review(path)
    if problem:  # re-sealing would launder the edit
        fail(f'review {review_id} is invalid or tampered ({problem}); not changing it')
    finding = next((f for f in record['findings'] if f['id'] == fid), None)
    if finding is None:
        fail(f'unknown finding {args.finding}')
    if finding['state'] != 'open':
        fail(f"{args.finding} is already {finding['state']}; a finding changes state once, from open")
    if any(not str(v).strip() for v in details.values()):
        fail('a reason is required: ' + ', '.join(details))
    finding['state'] = state
    finding['history'].append({'state': state, 'at': now(), **details})
    record['record_sha256'] = record_hash(record)
    atomic_json(path, record)
    print(f'{args.finding}: {state}')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project', default='.')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('packet', help='build a review packet')
    p.add_argument('--kind', choices=('plan', 'evidence'), required=True)
    p.add_argument('--run-id')
    p.add_argument('--out', required=True)
    p.add_argument('--include-binaries', action='store_true')
    p = sub.add_parser('record', help='store a reviewer findings file')
    p.add_argument('--packet', required=True)
    p.add_argument('--findings', required=True)
    p = sub.add_parser('launch', help='run a reviewer adapter, or print how to hand over the packet')
    p.add_argument('--packet', required=True)
    p.add_argument('--reviewer')
    p.add_argument('--timeout', type=float, default=1800)
    p.add_argument('--max-cost-usd', type=float, help='adapter-enforced maximum for this review')
    p = sub.add_parser('status', help='list findings and their state')
    p.add_argument('--run-id')
    p.add_argument('--json', action='store_true')
    p = sub.add_parser('resolve', help='close a finding, saying what changed')
    p.add_argument('--run-id')
    p.add_argument('--finding', required=True, help='REVIEW_ID:FINDING_ID as shown by status')
    p.add_argument('--change', required=True)
    p = sub.add_parser('accept', help='accept a finding without a change, saying who and why')
    p.add_argument('--run-id')
    p.add_argument('--finding', required=True)
    p.add_argument('--by', required=True)
    p.add_argument('--reason', required=True)
    args = parser.parse_args()
    root = Path(args.project).resolve()
    if args.command == 'resolve':
        return transition(args, root, 'resolved', {'change': args.change})
    if args.command == 'accept':
        return transition(args, root, 'accepted', {'by': args.by, 'reason': args.reason})
    return {'packet': cmd_packet, 'record': cmd_record, 'launch': cmd_launch, 'status': cmd_status}[args.command](args, root)


if __name__ == '__main__':
    sys.exit(main())
