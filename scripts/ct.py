#!/usr/bin/env python3
"""Local Clickthrough runner: doctor, status, resume, recheck, run, record and export.

Commands execute only when explicitly supplied to `run -- ...`. `record` writes
a receipt for a walk an agent did with its own tools; it executes nothing.
"""
import argparse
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
                     EXECUTED, read_registry, run_guard, assertion_problem, hash_artifacts, save_flow_result)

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
    registry_hash = digest(root / '.clickthrough/flows.yaml')
    if not args.command:
        raise ValueError('supply a registered flow and command after --')
    command = args.command[1:] if args.command[0] == '--' else args.command
    if not command or args.timeout <= 0:
        raise ValueError('command and positive timeout required')
    flow, source = run_guard(root, registry, args.flow, args.target, args.run_id)
    test = local_file(root, flow.get('test_file'))
    test_hash = digest(test)
    attempt = root / '.clickthrough/runs' / args.run_id / 'evidence' / uuid.uuid4().hex
    attempt.mkdir(mode=0o700)
    assertion_path = attempt / 'assertions.json'
    env = {**os.environ, 'CT_ASSERTIONS_FILE': str(assertion_path), 'CT_EVIDENCE_DIR': str(attempt), 'CT_RECORD': '1'}
    output = attempt / 'output.txt'
    with output.open('w') as stream:
        stream.write('Command: ' + json.dumps(command) + '\n')
        stream.flush()
        try:
            process = subprocess.Popen(command, cwd=root, env=env, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                code = process.wait(timeout=args.timeout)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                raise
        except subprocess.TimeoutExpired:
            code = 124
            stream.write('\nClickthrough: command exceeded timeout; process group stopped.\n')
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
    if problem:
        assertions = [{'expected': 'test records its observed assertions', 'observed': f'{problem}; exit {code}', 'passed': False}]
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
    receipt_path = attempt / 'result.json'
    atomic_json(receipt_path, receipt)
    update = {'status': status, 'last_run': {'commit': source['commit'], 'run_id': args.run_id,
              'result': str(receipt_path.relative_to(root)), 'evidence': [a['path'] for a in artifacts], 'target': args.target}}
    if args.update:
        save_flow_result(root, registry, registry_hash, flow, update)
    print(json.dumps(update, indent=2))
    return code if code else (0 if status == 'pass' else 1)


def safe_output(root, relative):
    path = (root / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(root):
        raise ValueError('output must be project-relative and inside the project')
    return path


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, yaml.YAMLError) as exc:
        sys.exit('Clickthrough: ' + str(exc))
