#!/usr/bin/env python3
"""Local Clickthrough runner: doctor, status, resume, recheck, run, record and export.

Commands execute only when explicitly supplied to `run -- ...`. `record` writes
a receipt for a walk an agent did with its own tools; it executes nothing.
"""
import argparse
import copy
import fcntl
import signal
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid
import yaml
from ct_core import (atomic_json, digest, identity, flow_digest, local_file, redact, SECRET_TEXT, ARTIFACT_TYPES,
                     EXECUTED, read_registry, run_guard, assertion_problem, hash_artifacts)
try:
    import ct_probe
except ImportError:  # an install that predates outcome probes copied no ct_probe.py
    ct_probe = None

HERE = Path(__file__).resolve().parent


def check(root):
    result = subprocess.run([sys.executable, str(HERE / 'ct-check.py'), '--file',
                             str(root / '.clickthrough/flows.yaml'), '--json'], capture_output=True, text=True)
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise ValueError(result.stderr.strip() or result.stdout.strip() or 'checker returned no result')


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ('init', 'check', 'verify'):
        from ct_quick import main as quick_main
        return quick_main(sys.argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', default='.')
    subs = parser.add_subparsers(dest='action', required=True)
    subs.add_parser('doctor')
    for name in ('status', 'resume', 'recheck'):
        sub = subs.add_parser(name)
        sub.add_argument('--compare', help='previous summary JSON for status changes')
        sub.add_argument('--save', help='project-relative private summary path under .clickthrough/runs/')
    run = subs.add_parser('run')
    run.add_argument('--flow', required=True)
    run.add_argument('--run-id', required=True)
    run.add_argument('--target', required=True, choices=('local', 'staging', 'production'))
    run.add_argument('--environment', required=True, help='non-secret environment/version description')
    run.add_argument('--timeout', type=float, default=300)
    run.add_argument('--artifact', action='append', default=[], help='additional project-relative evidence file')
    run.add_argument('--update', action='store_true', help='update the flow; failures still require triage and a bug')
    run.add_argument('command', nargs=argparse.REMAINDER)
    record = subs.add_parser('record', help='receipt for a walk an agent did with its own browser or computer tools')
    record.add_argument('--flow', required=True)
    record.add_argument('--run-id', required=True)
    record.add_argument('--target', required=True, choices=('local', 'staging', 'production'))
    record.add_argument('--environment', required=True, help='non-secret environment/version description')
    record.add_argument('--observations', required=True, help='project-relative JSON: tool, steps and assertions')
    record.add_argument('--artifact', action='append', default=[], help='project-relative capture (screenshot, video, trace, HAR)')
    record.add_argument('--update', action='store_true', help='update the flow; failures still require triage and a bug')
    export = subs.add_parser('export')
    export.add_argument('source', help='project-relative JSON/text artifact; binary exports are refused')
    export.add_argument('--out', required=True, help='project-relative destination; never overwrites input')
    export.add_argument('--redact-key', action='append', default=[])
    export.add_argument('--redact-pattern', action='append', default=[])
    args = parser.parse_args()
    root = Path(args.project).resolve()
    if args.action == 'doctor':
        needed = ['.clickthrough/flows.yaml', '.clickthrough/coverage.yaml', '.clickthrough/inventory.json']
        missing = [p for p in needed if not (root / p).is_file()]
        print(json.dumps({'python': sys.version.split()[0], 'pyyaml': yaml.__version__,
                          'missing': missing, 'next_action': 'Install, generate inventory and fill coverage' if missing else 'Run status'}, indent=2))
        return 1 if missing else 0
    if args.action in ('status', 'resume', 'recheck'):
        summary = check(root)
        registry = read_registry(root)
        summary['next_flows'] = [f['id'] for f in registry['flows'] if args.action == 'recheck' or f.get('status') != 'pass']
        if args.action == 'resume' and summary.get('errors'):
            summary['next_action'] = 'Resolve validation/stale evidence errors before trusting prior passes'
        else:
            summary['next_action'] = 'Execute next_flows, then require-ready' if summary['next_flows'] else 'Review verdict and unresolved checks'
        if args.compare:
            previous = json.loads(local_file(root, args.compare).read_text())
            before = {f['id']: f['status'] for f in previous.get('flows', [])}
            summary['changes'] = [{'id': f['id'], 'before': before.get(f['id'], 'not_catalogued'), 'after': f['status']}
                                  for f in summary.get('flows', []) if before.get(f['id']) != f['status']]
            summary['removed_flows'] = sorted(set(before) - {f['id'] for f in summary.get('flows', [])})
        if args.save:
            path = safe_output(root, args.save)
            if not path.is_relative_to(root / '.clickthrough/runs'):
                raise ValueError('save summaries under .clickthrough/runs/')
            atomic_json(path, summary)
        print(json.dumps(summary, indent=2))
        return 0
    if args.action == 'record':
        from ct_record import record
        return record(root, args)
    if args.action == 'export':
        source = local_file(root, args.source)
        if source.suffix.lower() not in ('.json', '.jsonl', '.txt', '.log', '.md'):
            raise ValueError('binary evidence stays private; manually review a sanitized derivative')
        destination = safe_output(root, args.out)
        if source == destination or destination.exists():
            raise ValueError('export destination must be a new file')
        original = source.read_text(encoding='utf-8')
        keys = tuple(k.lower() for k in args.redact_key)
        if source.suffix == '.json':
            output = json.dumps(redact(json.loads(original), keys, args.redact_pattern), indent=2)
        elif source.suffix == '.jsonl':
            output = '\n'.join(json.dumps(redact(json.loads(line), keys, args.redact_pattern)) for line in original.splitlines() if line.strip())
        else:
            output = redact(original, keys, args.redact_pattern)
        if SECRET_TEXT.search(output):
            raise ValueError('secret signature remains after redaction')
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open('x', encoding='utf-8') as stream:
            stream.write(output + '\n')
        print(json.dumps({'export': args.out, 'sha256': digest(destination),
                          'review_required': 'Inspect for personal data and unrecognized secrets before sharing. Binary originals remain private.'}))
        return 0
    registry = read_registry(root)
    if not args.command:
        raise ValueError('supply a registered flow and command after --')
    command = args.command[1:] if args.command[0] == '--' else args.command
    if not command or args.timeout <= 0:
        raise ValueError('command and positive timeout required')
    flow, source = run_guard(root, registry, args.flow, args.target, args.run_id)
    started_with = run_inputs(registry, flow, args.target)
    # Registry probes are validated before anything runs; unsafe ones refuse the whole run.
    if ct_probe is None and flow.get('probes'):
        raise ValueError('flow declares probes but ct_probe.py is not installed; reinstall Clickthrough')
    probes = ct_probe.plan(root, registry, flow, args.target) if ct_probe else None
    test = local_file(root, flow.get('test_file'))
    test_hash = digest(test)
    attempt = root / '.clickthrough/runs' / args.run_id / 'evidence' / uuid.uuid4().hex
    attempt.mkdir(mode=0o700)
    assertion_path = attempt / 'assertions.json'
    env = {**os.environ, 'CT_ASSERTIONS_FILE': str(assertion_path), 'CT_EVIDENCE_DIR': str(attempt), 'CT_RECORD': '1'}
    # Before the test: each probe's expected state must be absent, or it proves nothing.
    before = ct_probe.run_phase(root, probes, 'before') if probes else {}
    output = attempt / 'output.txt'
    with output.open('w') as stream:
        stream.write('Command: ' + json.dumps(command) + '\n')
        stream.flush()
        try:
            process = subprocess.Popen(command, cwd=root, env=env, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                code = process.wait(timeout=args.timeout)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                # The command runs in its own session, so a Ctrl-C or SIGTERM sent to
                # this runner never reaches it: stop its whole process group here.
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                raise
        except subprocess.TimeoutExpired:
            code = 124
            stream.write('\nClickthrough: command exceeded timeout; process group stopped.\n')
        except KeyboardInterrupt:
            stream.write('\nClickthrough: interrupted; process group stopped, no result recorded.\n')
            raise
    after = ct_probe.run_phase(root, probes, 'after') if probes else {}
    if identity(root)['product_sha256'] != source['product_sha256'] or digest(test) != test_hash:
        raise ValueError('product or test changed during execution; evidence retained, result not accepted')
    # A run that produced no usable assertions (hang, crash, bad file) is a recorded
    # failure. Raising here would leave an earlier pass standing in the registry.
    problem = None
    try:
        assertions = json.loads(assertion_path.read_text())
        problem = assertion_problem(assertions)
    except FileNotFoundError:
        problem = 'test wrote no observed assertions to CT_ASSERTIONS_FILE'
    except ValueError:
        problem = 'assertions file is not valid JSON'
    if not problem and any(isinstance(a, dict) and a.get('source') == 'runner' for a in assertions):
        problem = 'test assertions may not claim source "runner"; only the runner writes those'
    if problem:
        assertions = [{'expected': 'test records its observed assertions', 'observed': f'{problem}; exit {code}', 'passed': False}]
    outcome = None
    if probes and (probes['probes'] or probes['claims']):
        # Runner-observed: a failing or proved-nothing probe fails the flow even if the test passed.
        checked, outcome = ct_probe.conclude(probes, before, after)
        assertions = assertions + checked
        atomic_json(attempt / 'probes.json', outcome)
    status = 'pass' if code == 0 and all(a['passed'] for a in assertions) else 'fail'
    if status == 'fail' and all(a['passed'] for a in assertions):
        assertions.append({'expected': 'test command completes successfully', 'observed': f'exit {code}', 'passed': False})
    paths = {str(output.relative_to(root)), *args.artifact}
    paths.update(str(p.relative_to(root)) for p in attempt.rglob('*') if p.is_file() and p.suffix.lower() in ARTIFACT_TYPES)
    artifacts = hash_artifacts(root, paths)
    receipt = {'version': 1, 'evidence_source': EXECUTED, 'flow_id': args.flow, 'run_id': args.run_id, **source,
               'flow_sha256': flow_digest(flow), 'test_file': flow['test_file'], 'test_sha256': test_hash, 'command': command,
               'exit_code': code, 'status': status, 'recorded_at': datetime.now(timezone.utc).isoformat(),
               'environment': {'target': args.target, 'description': args.environment, 'stubs': registry.get('run', {}).get('stubs', [])},
               'assertions': assertions, 'artifacts': artifacts}
    if outcome is not None:
        receipt['outcome_checks'] = outcome
    receipt_path = attempt / 'result.json'
    atomic_json(receipt_path, receipt)
    if outcome is not None:
        # stderr: stdout is the registry patch that callers parse and merge.
        for line in ct_probe.summary_lines(outcome):
            print('Clickthrough: ' + line, file=sys.stderr)
    update = {'status': status, 'last_run': {'commit': source['commit'], 'run_id': args.run_id,
              'result': str(receipt_path.relative_to(root)), 'evidence': [a['path'] for a in artifacts], 'target': args.target}}
    if args.update:
        fields = dict(update)
        if status == 'fail':
            fields['finding'] = 'Execution failed; inspect the receipt, classify product versus test defect, and register the cause.'
        save_result_in_place(root, args.flow, args.target, started_with, fields, receipt_path.relative_to(root))
    print(json.dumps(update, indent=2))
    return code if code else (0 if status == 'pass' else 1)


def run_inputs(registry, flow, target_name):
    """What a receipt depends on in the registry: the flow definition and its probes, its target and the stubs."""
    target = next((t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == target_name), None)
    return flow_digest(flow), flow.get('probes'), target, (registry.get('run') or {}).get('stubs', [])


class UnsafeEdit(ValueError):
    pass


def save_result_in_place(root, flow_id, target_name, started_with, fields, receipt):
    """Write one flow's result fields into flows.yaml, under the registry lock.

    The registry is re-read while the lock is held and only this flow's `status`,
    `last_run` and `finding` values are rewritten in the text, so concurrent runs
    of other flows survive and the user's comments and layout stay as they were.
    The edit is accepted only if the edited file parses to exactly the registry
    read under the lock with those fields changed; otherwise nothing is written.
    """
    path = root / '.clickthrough/flows.yaml'
    lock_path = root / '.clickthrough/runs/.registry.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        text = path.read_text(encoding='utf-8')
        data = yaml.safe_load(text)
        try:
            if not isinstance(data, dict) or not isinstance(data.get('flows'), list):
                raise UnsafeEdit('flows.yaml must be an object containing flows')
            matches = [f for f in data['flows'] if isinstance(f, dict) and f.get('id') == flow_id]
            if len(matches) != 1:
                raise UnsafeEdit(f'flow {flow_id} appears {len(matches)} times')
            if run_inputs(data, matches[0], target_name) != started_with:
                raise ValueError(f'flow definition changed during execution (flow {flow_id}, its target or stubs); '
                                 f'receipt retained at {receipt}, merge its result explicitly')
            new_text = edit_flow_text(text, flow_id, fields)
            expected = copy.deepcopy(data)
            next(f for f in expected['flows'] if isinstance(f, dict) and f.get('id') == flow_id).update(fields)
            try:
                edited = yaml.safe_load(new_text)
            except yaml.YAMLError:
                edited = None
            if edited != expected:
                raise UnsafeEdit("a targeted edit would change more than this flow's result fields")
        except UnsafeEdit as exc:
            raise ValueError(f'cannot update flows.yaml safely: {exc}; receipt retained at {receipt}; '
                             'registry unchanged, merge the result by hand') from None
        tmp = path.parent / ('.flows-' + uuid.uuid4().hex)
        tmp.write_text(new_text, encoding='utf-8')
        os.chmod(tmp, path.stat().st_mode & 0o7777)
        tmp.replace(path)


def walk(node, seen=None):
    seen = set() if seen is None else seen
    if id(node) in seen:
        return
    seen.add(id(node))
    yield node
    if isinstance(node, (yaml.MappingNode, yaml.SequenceNode)):
        for child in node.value:
            for part in (child if isinstance(child, tuple) else (child,)):
                yield from walk(part, seen)


def edit_flow_text(text, flow_id, fields):
    """Return `text` with `fields` set in flow `flow_id`, leaving every other byte alone."""
    document = yaml.compose(text, Loader=yaml.SafeLoader)
    flows = None
    if isinstance(document, yaml.MappingNode):
        flows = next((v for k, v in document.value if k.value == 'flows'), None)
    if not isinstance(flows, yaml.SequenceNode):
        raise UnsafeEdit('flows is not a plain list')
    node = next((n for n in flows.value if isinstance(n, yaml.MappingNode)
                 and any(k.value == 'id' and isinstance(v, yaml.ScalarNode) and v.value == flow_id for k, v in n.value)), None)
    if node is None:
        raise UnsafeEdit(f'flow {flow_id} is not a plain mapping')
    # An alias makes the composer hand back the anchored node object again, so a
    # node met twice is shared: editing it in place would change another entry too.
    counts = {}
    def count(n):
        counts[id(n)] = counts.get(id(n), 0) + 1
        if counts[id(n)] == 1 and isinstance(n, (yaml.MappingNode, yaml.SequenceNode)):
            for child in n.value:
                for part in (child if isinstance(child, tuple) else (child,)):
                    count(part)
    count(document)
    if any(counts[id(n)] > 1 for n in walk(node)):
        raise UnsafeEdit(f'flow {flow_id} uses YAML anchors or aliases')
    if any(k.value == '<<' or k.tag == 'tag:yaml.org,2002:merge' for k, _ in node.value):
        raise UnsafeEdit(f'flow {flow_id} uses a YAML merge key')
    edits = []          # (start, end, replacement)
    missing = []
    for name, value in fields.items():
        pairs = [v for k, v in node.value if k.value == name]
        if len(pairs) > 1:
            raise UnsafeEdit(f'flow {flow_id} repeats the key {name}')
        if not pairs:
            missing.append((name, value))
            continue
        old = pairs[0]
        start, end = old.start_mark.index, node_end(old)
        if isinstance(old, yaml.MappingNode) and not old.flow_style and isinstance(value, dict):
            new = block(value, old.start_mark.column)
        else:
            new = inline(value)
        if start == end:
            new = ' ' + new
        if end > start and text[end - 1] == '\n':
            new += '\n'
        edits.append((start, end, new))
    if missing:
        if node.flow_style:
            close = node.end_mark.index - 1
            if text[close] != '}':
                raise UnsafeEdit(f'flow {flow_id} has an unexpected inline layout')
            edits.append((close, close, ''.join(f', {k}: {inline(v)}' for k, v in missing)))
        else:
            indent = ' ' * node.value[0][0].start_mark.column
            lines = ''.join(f'{indent}{k}: {inline(v)}\n' for k, v in missing)
            at = node_end(node.value[-1][1])
            if at == 0 or text[at - 1] != '\n':
                newline = text.find('\n', at)
                if newline < 0:
                    at, lines = len(text), '\n' + lines
                else:
                    at = newline + 1
            edits.append((at, at, lines))
    for start, end, new in sorted(edits, key=lambda e: e[0], reverse=True):
        text = text[:start] + new + text[end:]
    return text


def node_end(node):
    """End offset of a node's own text; a block collection ends at its last value, not at what follows."""
    if isinstance(node, yaml.MappingNode) and not node.flow_style and node.value:
        return node_end(node.value[-1][1])
    if isinstance(node, yaml.SequenceNode) and not node.flow_style and node.value:
        return node_end(node.value[-1])
    return node.end_mark.index


def inline(value):
    """One-line YAML for a value, safe inside a flow mapping."""
    return yaml.safe_dump([value], default_flow_style=True, sort_keys=False, width=10 ** 9).strip()[1:-1]


def block(value, column):
    lines = yaml.safe_dump(value, default_flow_style=False, sort_keys=False, width=10 ** 9).rstrip('\n').split('\n')
    return ('\n' + ' ' * column).join(lines)


def safe_output(root, relative):
    path = (root / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(root):
        raise ValueError('output must be project-relative and inside the project')
    return path


def stop(signum, frame):
    raise KeyboardInterrupt


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, stop)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('Clickthrough: interrupted; no result recorded', file=sys.stderr)
        sys.exit(130)
    except (ValueError, OSError, KeyError, TypeError, yaml.YAMLError) as exc:
        sys.exit('Clickthrough: ' + str(exc))
