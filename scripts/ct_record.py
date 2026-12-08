"""Receipts for flows an agent walked with its own browser or computer-use tools.

Nothing is executed here. The receipt is labelled `agent_reported` so the gate
never counts it as a runner-executed test. Hashes bind the files; they do not
prove the observations are true, and the label itself is not authenticated.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import uuid
import contextlib
import sys
from ct_core import (AGENT_REPORTED, ARTIFACT_TYPES, assertion_problem, atomic_json, capture_problem, executed_failures,
                     flow_digest, hash_artifacts, interrupts_held, local_file, read_registry, redact, registry_lock, result_fields,
                     run_guard, run_inputs, save_result_in_place, walk_binding_problems, walk_captures, WALK_BINDING)


def read_observations(root, relative):
    data = json.loads(local_file(root, relative).read_text())
    if not isinstance(data, dict):
        raise ValueError('observations must be a JSON object with steps and assertions')
    steps = data.get('steps')
    if not isinstance(steps, list) or not steps or any(
            not isinstance(s, dict) or not isinstance(s.get('do'), str) or not s['do'].strip()
            or not isinstance(s.get('saw', ''), str) for s in steps):
        raise ValueError('observations need steps: a nonempty list of {"do": ..., "saw": ...}')
    if not isinstance(data.get('tool', ''), str):
        raise ValueError('tool must be a string naming the browser or computer tool used')
    problem = assertion_problem(data.get('assertions'))
    if problem:
        raise ValueError(problem)
    return data


def warn_executed_failure(root, flow, product_sha256):
    """Say at record time what the gate will say: a walk does not outweigh a test that failed on this product."""
    try:
        failures = executed_failures(root)
    except ValueError as exc:
        print(f'Clickthrough: warning: could not read the run history ({exc}); the gate will check it', file=sys.stderr)
        return
    same = [x['key'] for x in failures if x['flow_id'] == flow.get('id') and x['product_sha256'] == product_sha256
            and not x['unchecked']]
    if same:
        print(f"Clickthrough: warning: {flow.get('id')} failed in an executed test on the same product "
              f"({', '.join(same[:3])}); this agent-reported pass will not count toward READY, even with "
              '--accept-agent-reported. Fix the product or the test and rerun it', file=sys.stderr)


def record(root, args):
    root = Path(root)
    registry = read_registry(root)
    flow, source = run_guard(root, registry, args.flow, args.target, args.run_id)
    started_with = run_inputs(registry, flow, args.target)
    # Observations and the environment are kept in the receipt; strip secrets the
    # agent may have copied from the screen (tokens, passwords, API keys).
    observations = redact(read_observations(root, args.observations))
    environment = redact(args.environment)
    revision = getattr(args, 'deployed_revision', None)
    for path in args.artifact:
        if local_file(root, path).suffix.lower() not in ARTIFACT_TYPES:
            raise ValueError(f'unsupported artifact type: {path}')
    assertions = observations['assertions']
    status = 'pass' if all(a['passed'] for a in assertions) else 'fail'
    # Captures the walk names are evidence of the receipt even when not passed with --artifact.
    named = sorted(walk_captures(observations['steps'], assertions) - set(args.artifact))
    for path in named:
        if not capture_problem(root, args.run_id, path):
            args.artifact.append(path)
    problems = [capture_problem(root, args.run_id, p) for p in args.artifact]
    if status == 'pass' and all(problems):
        raise ValueError('an agent-reported pass needs --artifact with a capture of the product (a screenshot or '
                         f'video saved under .clickthrough/runs/{args.run_id}/); observations alone are not evidence'
                         + ''.join('; ' + p for p in problems))
    if status == 'pass':
        unbound = walk_binding_problems(root, flow, args.run_id, observations['steps'], assertions, set(args.artifact))
        if unbound:
            raise ValueError('an agent-reported pass must show the walk step by step: ' + '; '.join(unbound)
                             + ' (docs/native-evidence.md)')
        warn_executed_failure(root, flow, source['product_sha256'])
    attempt = root / '.clickthrough/runs' / args.run_id / 'evidence' / uuid.uuid4().hex
    attempt.mkdir(mode=0o700)
    copy = attempt / 'observations.json'
    atomic_json(copy, observations)
    artifacts = hash_artifacts(root, {str(copy.relative_to(root)), *args.artifact})
    receipt = {'version': 1, 'evidence_source': AGENT_REPORTED, 'walk_binding': WALK_BINDING, 'flow_id': args.flow, 'run_id': args.run_id, **source,
               'flow_sha256': flow_digest(flow), 'tool': observations.get('tool', ''), 'steps': observations['steps'],
               'status': status, 'recorded_at': datetime.now(timezone.utc).isoformat(),
               'environment': {'target': args.target, 'description': environment, 'stubs': (registry.get('run') or {}).get('stubs', []),
                               # As the caller stated it; the gate repeats it and never verifies it.
                               **({'deployed_revision': redact(revision)} if revision else {})},
               'assertions': assertions, 'artifacts': artifacts}
    receipt_path = attempt / 'result.json'
    update = {'status': status, 'last_run': {'commit': source['commit'], 'run_id': args.run_id,
              'result': str(receipt_path.relative_to(root)), 'evidence': [a['path'] for a in artifacts], 'target': args.target}}
    with contextlib.ExitStack() as stack:
        if args.update:
            stack.enter_context(registry_lock(root))   # waiting here can still be interrupted
        # From the receipt to the printed result nothing stops halfway (see ct.py run).
        stack.enter_context(interrupts_held(drop=True))
        atomic_json(receipt_path, receipt)
        if args.update:
            # Only this flow's result fields change, in place; other flows' results,
            # comments and layout survive (the same edit as `ct.py run --update`).
            save_result_in_place(root, args.flow, args.target, started_with, result_fields(update),
                                 receipt_path.relative_to(root), locked=True)
        print(json.dumps({**update, 'evidence_source': AGENT_REPORTED}, indent=2))
    return 0 if status == 'pass' else 1
