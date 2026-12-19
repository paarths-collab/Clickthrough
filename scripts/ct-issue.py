#!/usr/bin/env python3
"""Draft a GitHub issue from a failed step of a Clickthrough run (docs/github-issue.md).

  clickthrough issue RUN [--flow ID] [--step N]         print the draft (nothing is sent or saved)
  clickthrough issue RUN ... --out issue.md             also save it, as a new project-relative .md file
  clickthrough issue RUN ... --post [--repo owner/name] create the issue on GitHub (needs --post)

RUN is a run id under .clickthrough/runs/. The draft is built from the failing receipt of that run
(the latest one of --flow when several flows failed): a title, steps to reproduce from the flow in
flows.yaml (the failing step marked: --step N, else the step the browser quick check recorded as
failed when its browser steps are the ones listed; with flows.yaml do/see steps the failed browser
action is named and no step is marked), expected against observed for each failed assertion, a timeline excerpt (the flow's attempts
in the run, the quick check's step log and the last lines of the test transcript), the evidence that
stays on this machine (project-relative paths and sha256; screenshots, recordings and traces are
counted, never attached) and the environment.

The draft is default-deny for raw text (ct_core.shareable_view, docs/shareable-output.md): it holds only
structured safe facts (ids, statuses, step numbers and the quick check's step names, counts, the exit code,
timestamps, project file names and hashes). Every free text written by the person or the product (the flow's
title and steps, expected and observed values, the finding, the environment description, the transcript) is
left out as "[raw text left out; rerun with --include-raw]". With --include-raw that text goes in, and every
piece of it goes through the cleaner of `ct.py export --from-browser-run` (the project and
home folders, other machine paths and file URLs replaced, credentials masked with ct_core.redact),
plus masks for what raw transcripts hold (URL credentials, github_pat_ and Slack tokens, private key
blocks, data: URLs, URL-encoded or JSON-escaped folders; long encoded runs in transcript lines).
A draft that still holds a secret signature, the project folder or the home folder is refused, and
--post refuses a draft holding the token it would post with.

Posting needs --post and a repository (--repo, or the `origin` remote on GitHub). It uses ct-github.py's
request path and token handling: the token comes from GH_TOKEN / GITHUB_TOKEN (GH_ENTERPRISE_TOKEN /
GITHUB_ENTERPRISE_TOKEN for --host) or `gh auth token`, never from an argument, and is never printed.
Exactly one request is sent: POST /repos/OWNER/NAME/issues with the draft's title and body. No hook
runs this command; the MCP server's ct_issue_draft tool only drafts.

Exit status: 0 drafted (and posted with --post), 1 refused or failed.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ct_core import RAW_LEFT_OUT, SECRET_TEXT, add_include_raw, flow_digest, read_registry, shareable_view  # noqa: E402


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CT = _load('ct_runner_for_issue', 'ct.py')          # shareable_cleaner, CAPTURE_KINDS
CG = _load('ct_github_for_issue', 'ct-github.py')   # api_base, valid_repo, repo_from_remote, user_token, send

RUN_ID = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$')
MAX_BODY = 65000           # GitHub refuses an issue body over 65536 characters
MAX_TITLE = 200
MAX_ASSERTIONS = 10
MAX_STEPS = 40
MAX_TRANSCRIPT_LINES = 12
MAX_ATTEMPTS = 10
MAX_EVIDENCE = 20
MAX_RECEIPT_BYTES = 5 * 1024 * 1024
SECTIONS = ('Summary', 'Steps to reproduce', 'Expected and observed', 'Timeline excerpt', 'Evidence kept locally',
            'Environment')
FOOTER = ('Drafted by `clickthrough issue`. Screenshots, recordings and traces stay on the reporter\'s machine and are '
          'not attached; this machine\'s project and home folders and credentials of known shapes were masked. Review '
          'before posting.')
FOOTER_DEFAULT = ('Drafted by `clickthrough issue`. Only structured facts are in it (ids, statuses, step numbers and '
                  'names, counts, timestamps, project file names and hashes); text written by the reporter or the '
                  'product (titles, steps, expected and observed values, the transcript) was left out, and '
                  '`--include-raw` puts it in, redacted. Screenshots, recordings and traces stay on the reporter\'s '
                  'machine and are not attached. Review before posting.')


MAX_TRANSCRIPT_LINE = 300
# Credential shapes a raw test transcript holds that ct_core.redact (built for structured data) does not mask.
# Applied to every piece of text before and after the shareable cleaner, and checked again on the whole draft.
PEM_BLOCK = re.compile(r'-----BEGIN ((?:[A-Z0-9]+ )*)PRIVATE KEY-----.*?(?:-----END \1PRIVATE KEY-----|\Z)', re.S)
EXTRA_SECRETS = (
    (re.compile(r'-----(?:BEGIN|END) (?:[A-Z0-9]+ )*PRIVATE KEY-----'), '<redacted private key>'),
    # user:password@ in any scheme://... URL (postgres, https, amqp, redis, ...)
    (re.compile(r'(?i)\b([a-z][a-z0-9+.-]*://)[^\s/?#@:]+:[^\s/?#@]*@'), r'\1<redacted>@'),
    (re.compile(r'\bgithub_pat_\w{20,}'), '<redacted>'),
    (re.compile(r'\bxox[abposr]-[\w-]{10,}'), '<redacted>'),
    (re.compile(r'\b(?:glpat-[\w-]{20,}|AIza[\w-]{35}|(?:sk|rk|pk)_(?:live|test)_\w{16,}|npm_\w{36})'), '<redacted>'),
    (re.compile(r'(?i)\bdata:[\w.+-]+/[\w.+-]+(?:;[\w.=-]+)*,[^\s"\'<>)\]]*'), '<data URL>'),
    # The value of an Authorization or Proxy-Authorization header in any scheme (Basic, Bearer, Digest, token, ...)
    # and of a Cookie or Set-Cookie header, up to the end of the line or the closing quote. A value already
    # masked (starting with <) is left alone, so the guard below does not match what this replaced.
    (re.compile(r'(?i)\b((?:proxy-)?authorization|(?:set-)?cookie)(\\?["\']?\s*[:=]\s*\\?["\']?)(?!<)[^\s"\'\\][^"\'\\\r\n]*'),
     r'\1\2<redacted>'),
    # NAME=value and NAME: value where NAME has a secret segment (AWS_SECRET_ACCESS_KEY, db.password, apiToken,
    # "private_key": "...", ?token=...). A quoted value is masked to its closing quote.
    (re.compile(r'(?i)\b([\w.-]*?(?:secret|password|passwd|pwd|token|credentials?|private[_-]?key|access[_-]?key'
                r'|api[_-]?key|(?<=[_.-])pass(?![a-z]))(?:[_.-][A-Za-z0-9]+)*\\?["\']?\s*[:=]\s*)'
                r'(?!\\?["\']?<)(?:\\?"[^"\r\n]*"|\\?\'[^\'\r\n]*\'|[^\s"\',;&}<]+)'), r'\1<redacted>'),
    # A header name followed by its value as the next item of a list (Node's rawHeaders, however long the list):
    # "X-Session", "..." -> "X-Session", "<redacted>".
    (re.compile(r'(?i)(\\?"[\w-]*(?:auth|cookie|token|secret|session|password|api[-_]?key|csrf|xsrf)[\w-]*\\?"'
                r'\s*,\s*\\?")(?!<)(?:[^"\\\r\n]|\\[^"])*'), r'\1<redacted>'),
    # A three-segment JSON Web Token of any length (header.payload.signature), without a Bearer prefix.
    (re.compile(r'\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*'), '<redacted token>'),
    # --password X, --token X, -p X on a command line.
    (re.compile(r'(?<![\w-])(--?(?:password|passwd|pwd|pass|token|secret|api-key|access-token)|-p)(\s+)'
                r'(?!["\']?<)(?:"[^"\r\n]*"|\'[^\'\r\n]*\'|[^\s"\']+)'), r'\1\2<redacted>'),
)
# A Windows user folder (C:\Users\NAME, also JSON-escaped), from this machine or another; never a web route.
WINDOWS_USER = re.compile(r'(?i)\b[A-Z]:(?:\\+|/)(?:Users|Documents and Settings)(?:\\+|/)[^\\/\s"\'<>]+')
# A long run of base64 / hex in a transcript line (a key body, an encoded image, a token of unknown shape).
ENCODED_RUN = re.compile(r'[A-Za-z0-9+/_-]{48,}={0,2}')


def encoded(match):
    """An encoded run has digits and few slashes; a long folder or route path is kept for the cleaner."""
    run = match.group(0)
    return '<encoded text>' if re.search(r'\d', run) and run.count('/') * 16 <= len(run) else run


def mask_extra(text):
    text = PEM_BLOCK.sub('<redacted private key>', text)
    for pattern, replacement in EXTRA_SECRETS:
        text = pattern.sub(replacement, text)
    return WINDOWS_USER.sub('<local path>', text)


def encoded_places(place):
    """The forms a folder takes in URLs and JSON: /a/b as %2Fa%2Fb and \\/a\\/b."""
    from urllib.parse import quote
    return {quote(place, safe=''), quote(place, safe='/'), place.replace('/', '\\/')} - {place}


class Refusal(Exception):
    """Why no draft (or no post). Never holds a token."""


def kind_of(path):
    lower = path.lower()
    return next((kind for kind, endings in CT.CAPTURE_KINDS if lower.endswith(endings)), None)


def read_json(path, what):
    try:
        if path.stat().st_size > MAX_RECEIPT_BYTES:
            raise Refusal(f'{what} is larger than {MAX_RECEIPT_BYTES} bytes')
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise Refusal(f'cannot read {what}: {exc.__class__.__name__}')


def run_folder(root, run_id):
    if not isinstance(run_id, str) or not RUN_ID.match(run_id):
        raise Refusal('RUN must be a run id (letters, digits, ".", "_", "-"), as listed under .clickthrough/runs/')
    runs = (root / '.clickthrough/runs').resolve()
    folder = (runs / run_id).resolve()
    if folder.parent != runs or not (folder / 'run.json').is_file():
        raise Refusal(f'no run named {run_id} (.clickthrough/runs/{run_id}/run.json is missing)')
    return runs, folder


def receipts(root, runs, folder):
    """[(attempt name, receipt, receipt path)] for every attempt of the run with a readable receipt, oldest first."""
    meta = read_json(folder / 'run.json', 'run.json')
    names = meta.get('attempts') if isinstance(meta, dict) and isinstance(meta.get('attempts'), list) else []
    evidence = folder / 'evidence'
    if evidence.is_dir():
        names = names + sorted(p.name for p in evidence.iterdir() if p.name not in names)
    found = []
    for name in names:
        if not isinstance(name, str) or not RUN_ID.match(name):
            continue
        path = (evidence / name / 'result.json').resolve()
        if not path.is_relative_to(runs) or not path.is_file():
            continue
        try:
            receipt = read_json(path, 'a receipt')
        except Refusal:
            continue
        if isinstance(receipt, dict) and isinstance(receipt.get('assertions'), list):
            found.append((name, receipt, path))
    found.sort(key=lambda item: str(item[1].get('recorded_at') or ''))
    return found


def pick_failure(found, flow_id):
    failing = [item for item in found if item[1].get('status') == 'fail']
    if flow_id is not None:
        failing = [item for item in failing if item[1].get('flow_id') == flow_id]
        if not failing:
            raise Refusal(f'the run has no failing receipt for flow {flow_id}')
    if not failing:
        raise Refusal('the run has no failing receipt: an issue is drafted from a failed step')
    flows = sorted({str(item[1].get('flow_id')) for item in failing})
    if len(flows) > 1:
        raise Refusal('several flows failed in this run (%s); choose one with --flow' % ', '.join(flows[:20]))
    return failing[-1]


def browser_flow(attempt_folder, flow_id):
    """The quick check's record of this flow (CT_EVIDENCE_DIR/browser/summary.json), or None."""
    path = attempt_folder / 'browser' / 'summary.json'
    if not path.is_file():
        return None
    try:
        report = read_json(path, 'the browser summary')
    except Refusal:
        return None
    flows = report.get('flows') if isinstance(report, dict) else None
    for flow in flows if isinstance(flows, list) else []:
        if isinstance(flow, dict) and flow.get('id') == flow_id:
            return flow
    return None


def transcript_tail(path):
    """The last lines of the transcript, with private key blocks (which span lines) masked whole first, long
    encoded runs (key bodies, image bytes) replaced and every line cut to MAX_TRANSCRIPT_LINE characters."""
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return []
    lines = mask_extra(text).splitlines()
    kept = [line for line in lines if line.strip() and not line.startswith('Command: ')][-MAX_TRANSCRIPT_LINES:]
    kept = [ENCODED_RUN.sub(encoded, line) for line in kept]
    return [line if len(line) <= MAX_TRANSCRIPT_LINE else line[:MAX_TRANSCRIPT_LINE] + ' ...' for line in kept]


def browser_action(quick, number):
    """What the quick check's browser action NUMBER does, with typed text masked, or None."""
    steps = quick.get('steps') if isinstance(quick.get('steps'), list) else []
    if not 1 <= number <= len(steps):
        return None
    from ct_quick import describe_step
    item = dict(steps[number - 1]) if isinstance(steps[number - 1], dict) else {'action': str(steps[number - 1])}
    if item.get('action') == 'fill':
        item['value'] = '<entered text>'
    try:
        return describe_step(item)
    except (KeyError, TypeError, ValueError):
        return str(item.get('action'))


def close_fences(body):
    """A cut body whose ``` block was left open gets its closing fence back."""
    fences = sum(1 for line in body.splitlines() if line.startswith('```'))
    if fences % 2 == 0:
        return body
    head, sep, note = body.rpartition('\n\n')
    return f'{head}\n```{sep}{note}' if sep else body + '\n```'


def draft(root, run_id, flow_id=None, step=None, redact_keys=(), redact_patterns=(), include_raw=False):
    """{'title', 'body', 'sections': [{'heading', 'text'}], 'flow', 'run', 'attempt'} for the failure. Raw text
    only with include_raw (--include-raw); else only structured safe facts (ct_core.shareable_view)."""
    root = Path(root).resolve()
    runs, folder = run_folder(root, run_id)
    found = receipts(root, runs, folder)
    attempt, receipt, receipt_path = pick_failure(found, flow_id)
    flow_id = str(receipt.get('flow_id'))
    try:
        registry = read_registry(root)
    except Exception as exc:  # a registry the checker would report; the draft cannot do without the flow
        raise Refusal(f'cannot read .clickthrough/flows.yaml: {exc.__class__.__name__}')
    flow = next((f for f in registry.get('flows') or [] if isinstance(f, dict) and f.get('id') == flow_id), None)
    if flow is None:
        raise Refusal(f'flow {flow_id} of the failing receipt is not in flows.yaml')
    attempt_folder = receipt_path.parent
    quick = browser_flow(attempt_folder, flow_id)

    artifacts = [a for a in receipt.get('artifacts') or [] if isinstance(a, dict) and isinstance(a.get('path'), str)]
    captures = sorted({a['path'] for a in artifacts if kind_of(a['path'])}
                      | {name for name in ((quick or {}).get('artifacts') or {}) if isinstance(name, str)},
                      key=len, reverse=True)
    shareable = CT.shareable_cleaner(root, captures, tuple(k.lower() for k in redact_keys), list(redact_patterns))
    folders = sorted({(form, label) for base, label in ((root, '<project>'), (Path.home(), '<home>'))
                      for place in {str(base), os.path.realpath(base)} if len(place) > 1
                      for form in encoded_places(place)}, key=lambda item: len(item[0]), reverse=True)

    def clean(value, paths=True):
        """The shareable cleaner, with transcript credential shapes and URL- or JSON-encoded folders masked too."""
        text = mask_extra(str(value))
        for form, label in folders:
            text = re.sub(re.escape(form), label, text, flags=re.I)
        return mask_extra(shareable(text, paths=paths))

    def flow_routes(steps):
        return {s[k] for s in steps if isinstance(s, dict) for k in ('path', 'redirect_to')
                if isinstance(s.get(k), str) and s[k].startswith('/')}
    view = shareable_view(include_raw, lambda value, paths=True, **_: clean(value, paths), root,
                          flow_routes((quick or {}).get('steps') or []) | flow_routes(flow.get('steps') or []))

    def short(digest):
        """The first 16 characters of a hash; the marker whole when it is not one."""
        shown = str(view(digest, 'hash'))
        return shown if shown == RAW_LEFT_OUT else shown[:16]

    def said(value, paths=True):
        """Free text from the person or the product: cleaned with --include-raw, else left out."""
        return view(value, paths=paths)

    # Steps: the flow as registered (do / see); the quick check's configured steps when the flow lists none.
    configured = [s for s in flow.get('steps') or [] if isinstance(s, (dict, str))]
    described = []
    for item in configured[:MAX_STEPS]:
        if isinstance(item, dict):
            do, see = item.get('do'), item.get('see')
            if do is None and 'value' in item:  # a browser-style step: typed text is not shown
                item = {**item, 'value': '<entered text>'}
            if do is None and not include_raw:   # a browser-style step: its name from its action, route, selector
                described.append((view.step(item), None))
            else:
                described.append((said(do if do is not None else json.dumps(item, sort_keys=True), paths=False),
                                  said(see, paths=False) if see else None))
        else:
            described.append((said(item, paths=False), None))
    # The quick check's step_log numbers its own browser actions (the steps of its config), not the do/see steps
    # of flows.yaml, so its failed number marks a step only when those browser actions are the steps listed.
    quick_failed, listed = None, 'flows.yaml' if described else None
    if quick:
        log = quick.get('step_log') if isinstance(quick.get('step_log'), list) else []
        quick_failed = next((e.get('step') for e in log if isinstance(e, dict) and e.get('status') == 'failed'
                             and isinstance(e.get('step'), int) and not isinstance(e.get('step'), bool)), None)
        if not described and isinstance(quick.get('steps'), list):
            for number in range(1, min(len(quick['steps']), MAX_STEPS) + 1):
                described.append((clean(browser_action(quick, number), paths=False) if include_raw else
                                  view.step(quick['steps'][number - 1]), None))
            listed = 'quick check' if described else None
    if step is not None:
        if not described:
            raise Refusal(f'--step {step}: flow {flow_id} lists no steps in flows.yaml')
        if not 1 <= step <= len(described):
            raise Refusal(f'--step must be between 1 and {len(described)} for flow {flow_id}')
        failed_step, step_source = step, 'given with --step'
    elif listed == 'quick check' and quick_failed is not None and 1 <= quick_failed <= len(described):
        failed_step, step_source = quick_failed, 'recorded as failed by the browser quick check'
    else:
        failed_step, step_source = None, None

    failed = [a for a in receipt['assertions'] if isinstance(a, dict) and a.get('passed') is not True]
    environment = receipt.get('environment') if isinstance(receipt.get('environment'), dict) else {}
    where = f' at step {failed_step}' if failed_step else ''
    if include_raw:
        title_flow = clean(flow.get('title') or flow.get('route') or flow.get('goal') or '', paths=False)
        first = clean(failed[0].get('expected', 'the test passes'), paths=False) if failed else 'the test passes'
        title = f'{clean(flow_id)}{(": " + title_flow) if title_flow else ""} fails{where}: {first}'
    else:
        # Only ids and counts: the flow's title and the expected value are text the person wrote.
        title_flow = ''
        title = (f'{view(flow_id, "id")} fails{where} in Clickthrough run {view(run_id, "id")}: '
                 f'{len(failed)} failed assertion(s)')
    title = title if len(title) <= MAX_TITLE else title[:MAX_TITLE - 3].rstrip() + '...'

    sections = []
    summary = [f'Flow **{view(flow_id, "id")}**{(" (" + title_flow + ")") if title_flow else ""} failed in Clickthrough run '
               f'`{view(run_id, "id")}` on target `{view(environment.get("target", "unknown"), "id")}`'
               f'{(", priority " + view(flow["priority"], "id")) if flow.get("priority") else ""}.']
    if failed_step:
        summary.append(f'Failing step: {failed_step} ({step_source}).')
    elif quick_failed is not None and listed == 'flows.yaml':
        action = browser_action(quick, quick_failed)
        if action and not include_raw:
            action = view.step(quick['steps'][quick_failed - 1])
        elif action:
            action = clean(action, paths=False)
        summary.append(f'The browser quick check failed at its browser action {quick_failed}'
                       f'{(" (" + action + ")") if action else ""}, which is not numbered as the '
                       'flow\'s steps below; name the failing step with `--step N`.')
    else:
        summary.append('The failing step was not recorded; name it with `--step N`.')
    later = [item for item in found if item[1].get('flow_id') == flow_id
             and str(item[1].get('recorded_at') or '') > str(receipt.get('recorded_at') or '')]
    if later and later[-1][1].get('status') == 'pass':
        summary.append(f'Note: a later attempt of this flow in the same run passed '
                       f'({view(later[-1][1].get("recorded_at", "unknown time"), "timestamp")}); this draft reports the earlier failure.')
    if flow.get('finding'):
        summary.append(f'Finding on record: {said(flow["finding"], paths=False)}')
    if flow.get('failure_class'):
        summary.append(f'Failure class on record: {view(flow["failure_class"], "id")}')
    if receipt.get('flow_sha256') and receipt.get('flow_sha256') != flow_digest(flow):
        summary.append('Note: the flow in flows.yaml changed after this run, so the steps below may differ from the ones '
                       'that ran.')
    sections.append(('Summary', '\n'.join(summary)))

    steps = []
    persona = next((p for p in registry.get('personas') or [] if isinstance(p, dict) and p.get('id') == flow.get('persona')),
                   None)
    if flow.get('persona'):
        name = (persona or {}).get('name')
        steps.append(f'As persona {view(flow["persona"], "id")}{(" (" + said(name, paths=False) + ")") if name else ""}.')
    for key, label in (('start', 'Start'), ('preconditions', 'Preconditions')):
        if flow.get(key):
            steps.append(f'{label}: {said(flow[key], paths=False)}')
    if steps:
        steps.append('')
    for number, (do, see) in enumerate(described, 1):
        line = f'{number}. {do}' + (f' (expect: {see})' if see else '')
        if number == failed_step:
            line += ' **<- fails here**'
        steps.append(line)
    if len(configured) > MAX_STEPS:
        steps.append(f'({len(configured) - MAX_STEPS} more steps in flows.yaml)')
    if not described:
        steps.append('flows.yaml lists no steps for this flow.')
    sections.append(('Steps to reproduce', '\n'.join(steps)))

    pairs = []
    if failed_step and described and described[failed_step - 1][1]:
        pairs.append(f'At step {failed_step} the flow expects: {described[failed_step - 1][1]}')
        pairs.append('')
    for a in failed[:MAX_ASSERTIONS]:
        pairs += [f'- Expected: {said(a.get("expected"), paths=False)}', f'  Observed: {said(a.get("observed"))}']
    if len(failed) > MAX_ASSERTIONS:
        pairs.append(f'- ({len(failed) - MAX_ASSERTIONS} more failed assertions in the receipt)')
    passed = len(receipt['assertions']) - len(failed)
    exited = (f'the test command exited with {view(receipt["exit_code"], "number")}' if receipt.get('exit_code') is not None
              else 'the test command\'s exit code was not recorded')
    pairs.append(f'\n{len(failed)} failed and {passed} passed assertion(s); {exited}.')
    sections.append(('Expected and observed', '\n'.join(pairs)))

    timeline = []
    mine = [item for item in found if item[1].get('flow_id') == flow_id][-MAX_ATTEMPTS:]
    for name, other, _ in mine:
        marker = ' (this receipt)' if name == attempt else ''
        timeline.append(f'- {view(other.get("recorded_at", "unknown time"), "timestamp")}: '
                        f'{view(other.get("status"), "status")}{marker}')
    log = (quick or {}).get('step_log') if isinstance((quick or {}).get('step_log'), list) else []
    if log:
        timeline += ['', 'Browser quick check step log:']
        timeline += [f'- step {view(e.get("step"), "number")}: {view(e.get("status"), "status")}'
                     for e in log[:MAX_STEPS] if isinstance(e, dict)]
    tail = transcript_tail(attempt_folder / 'output.txt')
    if tail and not include_raw:
        timeline += ['', f'Last lines of the test transcript: {RAW_LEFT_OUT}']
    elif tail:
        timeline += ['', 'Last lines of the test transcript:', '', '```']
        timeline += [clean(line).replace('```', "'''") for line in tail]
        timeline.append('```')
    sections.append(('Timeline excerpt', '\n'.join(timeline)))

    evidence = []
    withheld = {}
    for a in artifacts:
        kind = kind_of(a['path'])
        if kind:
            withheld[kind] = withheld.get(kind, 0) + 1
        elif len(evidence) < MAX_EVIDENCE:
            evidence.append(f'- `{view(a["path"], "path")}` (sha256 {short(a.get("sha256", "?"))})')
    receipt_rel = receipt_path.relative_to(root).as_posix()
    evidence.insert(0, f'- Receipt: `{view(receipt_rel, "path")}`')
    if withheld:
        evidence.append('- Private captures kept locally, not attached: '
                        + ', '.join(f'{n} {k}{"s" if n != 1 else ""}' for k, n in sorted(withheld.items())))
    evidence.append('\nThese files are on the reporter\'s machine, relative to the project; ask for them if needed.')
    sections.append(('Evidence kept locally', '\n'.join(evidence)))

    env_lines = [f'- Target: {view(environment.get("target", "unknown"), "id")}',
                 f'- Environment: {said(environment.get("description", "not recorded"), paths=False)}']
    if environment.get('deployed_revision'):
        revision = environment['deployed_revision']
        kind = 'hash' if view.fact(revision, 'hash') is not None else 'version'
        env_lines.append(f'- Deployed revision: {view(revision, kind)}')
    if receipt.get('commit'):
        env_lines.append(f'- Commit: `{view(receipt["commit"], "hash")}`')
    if receipt.get('product_sha256'):
        env_lines.append(f'- Product fingerprint: `{short(receipt["product_sha256"])}`')
    env_lines.append(f'- Recorded: {view(receipt.get("recorded_at", "unknown"), "timestamp")}')
    env_lines.append(f'- OS: {clean(platform.system() or "unknown")}; Python {platform.python_version()}')
    sections.append(('Environment', '\n'.join(env_lines)))

    body = '\n\n'.join(f'## {heading}\n\n{text}' for heading, text in sections) + '\n\n---\n' \
        + (FOOTER if include_raw else FOOTER_DEFAULT) + '\n'
    if len(body) > MAX_BODY:
        body = close_fences(CG.bounded(body, MAX_BODY, '(Draft truncated to fit GitHub\'s limit.)'))
    text = title + '\n' + body
    if SECRET_TEXT.search(text) or PEM_BLOCK.search(text) or any(p.search(text) for p, _ in EXTRA_SECRETS):
        raise Refusal('a secret signature remains after redaction; nothing was drafted')
    for place in {str(root), str(Path.home()), os.path.realpath(Path.home())}:
        if len(place) > 1 and any(form.lower() in text.lower() for form in {place, *encoded_places(place)}):
            raise Refusal('a local folder remains after redaction; nothing was drafted')
    return {'title': title, 'body': body, 'sections': [{'heading': h, 'text': t} for h, t in sections],
            'flow': flow_id, 'run': run_id, 'attempt': attempt, 'failed_step': failed_step}


def save(root, relative, issue):
    destination = CT.safe_output(Path(root).resolve(), relative)
    if destination.suffix.lower() != '.md':
        raise Refusal('--out must be a .md file')
    if destination.exists() or destination.is_symlink():
        raise Refusal('--out must name a new file')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('x', encoding='utf-8') as stream:
        stream.write('# ' + issue['title'] + '\n\n' + issue['body'])
    return destination


class Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write('ct-issue: %s\n' % message)
        sys.exit(1)


def parse(argv):
    parser = Parser(prog='clickthrough issue', allow_abbrev=False, description='Draft a GitHub issue from a failed step of a run; '
                    'post it only with --post.')
    parser.add_argument('run', help='run id under .clickthrough/runs/')
    parser.add_argument('--project', default='.', help='project root (default: current directory)')
    parser.add_argument('--flow', help='the failing flow to report, when several failed in the run')
    parser.add_argument('--step', type=int, help='the failing step (1-based) of the flow in flows.yaml')
    parser.add_argument('--out', help='also save the draft as this new project-relative .md file')
    parser.add_argument('--json', action='store_true', help='print the draft as JSON')
    add_include_raw(parser)
    parser.add_argument('--redact-key', action='append', default=[], help='an extra key whose values are masked')
    parser.add_argument('--redact-pattern', action='append', default=[], help='an extra regular expression to mask')
    parser.add_argument('--post', action='store_true', help='create the issue on GitHub (default: draft only)')
    parser.add_argument('--repo', help='owner/name to post to (default: the origin remote on GitHub)')
    parser.add_argument('--host', help='GitHub Enterprise Server host name (default: $GH_HOST, else github.com)')
    args = parser.parse_args(argv)
    if args.step is not None and args.step < 1:
        parser.error('--step must be 1 or more')
    if (args.repo or args.host) and not args.post:
        parser.error('--repo and --host go with --post')
    args.host = args.host or os.environ.get('GH_HOST') or 'github.com'
    return args


def main(argv=None, _api_base=None):
    """`_api_base` lets the tests point the post at a local fake API, as in ct-github.py; the command line
    always uses HTTPS to the host from --host."""
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parse(argv)
    root = Path(args.project).resolve()
    try:
        issue = draft(root, args.run, args.flow, args.step, args.redact_key, args.redact_pattern, args.include_raw)
        saved = save(root, args.out, issue) if args.out else None
        posted = None
        if args.post:
            try:
                base = _api_base or CG.api_base(args.host)
                repo = CG.valid_repo(args.repo) if args.repo else CG.repo_from_remote(str(root), args.host)
                token, source = CG.user_token(args.host)
                if token in issue['title'] or token in issue['body']:
                    raise Refusal('not posted: the draft holds the token used to post it; remove it from the run\'s '
                                  'output and draft again')
                code, answer = CG.send(CG.request('POST', '/repos/%s/issues' % repo,
                                                  {'title': issue['title'], 'body': issue['body']}), base, token)
            except CG.Refusal as exc:
                raise Refusal('not posted: %s' % exc)
            link = answer.get('html_url') if isinstance(answer, dict) else None
            posted = {'repo': repo, 'status': code, 'token_from': source,
                      'url': CG.CS.clean(link, 300) if isinstance(link, str) else None}
        if args.json:
            print(json.dumps({**issue, 'posted': posted, 'saved': args.out if saved else None}, indent=2))
        else:
            sys.stdout.write('# ' + issue['title'] + '\n\n' + issue['body'])
        if posted:
            print('Posted the issue to %s (HTTP %s, token from %s).%s' % (
                posted['repo'], posted['status'], posted['token_from'], (' ' + posted['url']) if posted['url'] else ''),
                file=sys.stderr)
        else:
            print('DRAFT: nothing was sent.' + (f' Saved to {args.out}.' if saved else '')
                  + ' Add --post to create the issue on GitHub.', file=sys.stderr)
        return 0
    except (Refusal, ValueError) as exc:
        sys.stderr.write('ct-issue: %s\n' % exc)
        return 1


if __name__ == '__main__':
    sys.exit(main())
