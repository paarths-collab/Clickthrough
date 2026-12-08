#!/usr/bin/env python3
"""Local Clickthrough runner: doctor, status, resume, recheck, run, record and export.

Commands execute only when explicitly supplied to `run -- ...`. `record` writes
a receipt for a walk an agent did with its own tools; it executes nothing.
"""
import argparse
import contextlib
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
                     EXECUTED, evidence_errors, read_registry, run_guard, assertion_problem, hash_artifacts, run_inputs, result_fields,
                     registry_lock, interrupts_held, unblock_interrupts, save_result_in_place)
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
    run.add_argument('--expect-flow-sha256', help='refuse unless the flow still has this definition digest '
                     '(ct-parallel passes the digest of the flow it built the command from)')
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
        # A pass is only as good as its receipt. Use the gate's own validity test, and
        # its probe verdict, so a stale, missing, altered or unprobed pass is listed to rerun.
        current = identity(root)
        problems, untrusted = {}, {}
        for f in registry['flows']:
            if f.get('status') in ('pass', 'fail'):
                found = evidence_errors(root, f, current)
                if found:
                    problems[f['id']] = found
                    if f.get('status') == 'pass':
                        untrusted[f['id']] = list(found)
        for fid, reason in (summary.get('probes_not_verified') or {}).items():
            if any(f.get('id') == fid and f.get('status') == 'pass' for f in registry['flows']):
                untrusted.setdefault(fid, []).append(f'probes not verified: {reason}')
        summary['untrusted_passes'] = untrusted
        summary['stale_flows'] = [f['id'] for f in registry['flows'] if f['id'] in problems and f.get('status') == 'pass']
        summary['evidence_problems'] = problems
        summary['next_flows'] = [f['id'] for f in registry['flows'] if f.get('status') != 'pass' or f['id'] in untrusted]
        if args.action == 'recheck':
            summary['reused_receipts'] = [f['id'] for f in registry['flows'] if f.get('status') == 'pass' and f['id'] not in untrusted]
        if untrusted:
            summary['next_action'] = (f'Rerun next_flows: {len(untrusted)} flow(s) marked pass have a stale, missing or '
                                      'unverified receipt, then require-ready')
        elif args.action == 'resume' and summary.get('errors'):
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
    if args.expect_flow_sha256 and flow_digest(flow) != args.expect_flow_sha256:
        raise ValueError(f'flow {args.flow} changed after the command was built (test_file or another field); '
                         'nothing was run, build the command again from the current flows.yaml')
    other = other_test_file(root, registry, flow, command)
    if other:
        raise ValueError(f'the command runs {other}, the test file of another flow, but flow {args.flow} has test_file '
                         f'{flow.get("test_file")}; nothing was run, so no result can be recorded for the wrong file')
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
        process = None
        try:
            # Held while starting, so a stop cannot land after the test started but
            # before `process` names it; the test itself starts with signals unblocked.
            with interrupts_held():
                process = subprocess.Popen(command, cwd=root, env=env, stdout=stream, stderr=subprocess.STDOUT,
                                           start_new_session=True, preexec_fn=unblock_interrupts)
            code = process.wait(timeout=args.timeout)
        except BaseException as exc:
            # The command runs in its own session, so a Ctrl-C or SIGTERM sent to
            # this runner never reaches it: stop its whole process group here.
            if process is not None:
                with interrupts_held():
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
            if isinstance(exc, subprocess.TimeoutExpired):
                code = 124
                stream.write('\nClickthrough: command exceeded timeout; process group stopped.\n')
            elif isinstance(exc, KeyboardInterrupt):
                stream.write('\nClickthrough: interrupted; process group stopped, no result recorded.\n')
                raise
            else:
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
    update = {'status': status, 'last_run': {'commit': source['commit'], 'run_id': args.run_id,
              'result': str(receipt_path.relative_to(root)), 'evidence': [a['path'] for a in artifacts], 'target': args.target}}
    with contextlib.ExitStack() as stack:
        if args.update:
            # Waiting for another writer can still be interrupted: no receipt exists yet.
            stack.enter_context(registry_lock(root))
        # From writing the receipt to printing the result, Ctrl-C and SIGTERM are held
        # and then dropped: an interrupted run leaves no receipt, and a run that wrote
        # one always reports it (and its registry update) instead of claiming none.
        stack.enter_context(interrupts_held(drop=True))
        atomic_json(receipt_path, receipt)
        if outcome is not None:
            # stderr: stdout is the registry patch that callers parse and merge.
            for line in ct_probe.summary_lines(outcome):
                print('Clickthrough: ' + line, file=sys.stderr)
        if args.update:
            save_result_in_place(root, args.flow, args.target, started_with, result_fields(update),
                                 receipt_path.relative_to(root), locked=True)
        print(json.dumps(update, indent=2))
        sys.stdout.flush()
    return code if code else (0 if status == 'pass' else 1)


def other_test_file(root, registry, flow, command):
    """A command argument naming another flow's test file (and not this flow's), or None.

    The receipt records the flow's test_file and its hash; a command that runs a
    different flow's test would store that test's outcome as evidence for this one."""
    def resolved(value):
        try:
            return (root / value).resolve() if isinstance(value, str) and value else None
        except (OSError, RuntimeError, ValueError):
            return None
    own = resolved(flow.get('test_file'))
    others = {}
    for item in registry.get('flows') or []:
        path = resolved(item.get('test_file')) if isinstance(item, dict) else None
        if path is not None and path != own and path.is_file():
            others[path] = item['test_file']
    for arg in command:
        for part in {arg, arg.split('=', 1)[-1]}:
            path = resolved(part)
            if path in others:
                return others[path]
    return None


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
