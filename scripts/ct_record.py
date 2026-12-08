"""Receipts for flows an agent walked with its own browser or computer-use tools.

Nothing is executed here. The receipt is labelled `agent_reported` so the gate
never counts it as a runner-executed test. Hashes bind the files; they do not
prove the observations are true.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import uuid
from ct_core import (AGENT_REPORTED, ARTIFACT_TYPES, CAPTURE_TYPES, assertion_problem, atomic_json, digest,
                     flow_digest, hash_artifacts, local_file, read_registry, run_guard, save_flow_result)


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


def record(root, args):
    root = Path(root)
    registry = read_registry(root)
    registry_hash = digest(root / '.clickthrough/flows.yaml')
    flow, source = run_guard(root, registry, args.flow, args.target, args.run_id)
    observations = read_observations(root, args.observations)
    for path in args.artifact:
        if local_file(root, path).suffix.lower() not in ARTIFACT_TYPES:
            raise ValueError(f'unsupported artifact type: {path}')
    assertions = observations['assertions']
    status = 'pass' if all(a['passed'] for a in assertions) else 'fail'
    if status == 'pass' and not any(Path(p).suffix.lower() in CAPTURE_TYPES for p in args.artifact):
        raise ValueError('an agent-reported pass needs --artifact with a capture of the product '
                         '(screenshot, video, trace or HAR); observations alone are not evidence')
    attempt = root / '.clickthrough/runs' / args.run_id / 'evidence' / uuid.uuid4().hex
    attempt.mkdir(mode=0o700)
    copy = attempt / 'observations.json'
    atomic_json(copy, observations)
    artifacts = hash_artifacts(root, {str(copy.relative_to(root)), *args.artifact})
    receipt = {'version': 1, 'evidence_source': AGENT_REPORTED, 'flow_id': args.flow, 'run_id': args.run_id, **source,
               'flow_sha256': flow_digest(flow), 'tool': observations.get('tool', ''), 'steps': observations['steps'],
               'status': status, 'recorded_at': datetime.now(timezone.utc).isoformat(),
               'environment': {'target': args.target, 'description': args.environment, 'stubs': registry.get('run', {}).get('stubs', [])},
               'assertions': assertions, 'artifacts': artifacts}
    receipt_path = attempt / 'result.json'
    atomic_json(receipt_path, receipt)
    update = {'status': status, 'last_run': {'commit': source['commit'], 'run_id': args.run_id,
              'result': str(receipt_path.relative_to(root)), 'evidence': [a['path'] for a in artifacts], 'target': args.target}}
    if args.update:
        save_flow_result(root, registry, registry_hash, flow, update)
    print(json.dumps({**update, 'evidence_source': AGENT_REPORTED}, indent=2))
    return 0 if status == 'pass' else 1
