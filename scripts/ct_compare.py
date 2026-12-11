"""What a flow's run observed, compared with an earlier run of the same flow: assertion by assertion, step by step.

Used by ct-dashboard.py ("Latest two runs compared") and `ct.py status --compare`. It reads receipts and writes
nothing; it decides no status and no readiness.

What is compared, for one flow:
- assertions, matched by their `expected` text (the second assertion with the same text is matched with the
  second one, and so on). For each, the observed value, `passed` and `outcome`. An executed receipt's list is the
  one in result.json: the assertions the test wrote in assertions.json plus those the runner added (the exit code,
  outcome probes); ct-history and the gate reject a result.json that disagrees with its assertions.json, and so
  does `recorded()` below. An agent-reported receipt's assertions and steps come from the observations.json its
  `ct.py record` kept among the hashed artifacts, or from result.json when there is none.
- steps (`do`, `saw`), by position, only when both receipts record steps (agent-reported walks). An executed
  receipt records no steps.

Text is returned as recorded. Callers redact it (ct_core.redact) before showing it.
"""
import json
import os

from ct_core import AGENT_REPORTED, EXECUTED, assertion_problem, local_file, recorded_assertions_problem

OBSERVATIONS_FILE = 'observations.json'


def _listed(receipt, relative):
    artifacts = receipt.get('artifacts') if isinstance(receipt.get('artifacts'), list) else []
    return any(isinstance(a, dict) and isinstance(a.get('path'), str) and os.path.normpath(a['path']) == relative
               for a in artifacts)


def recorded(root, result_path):
    """(record, None), or (None, why the receipt cannot be compared). record: {'evidence_source', 'assertions',
    'steps'}; steps is None for an executed receipt."""
    try:
        receipt = json.loads(local_file(root, result_path).read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return None, 'its receipt is gone or unreadable'
    if not isinstance(receipt, dict):
        return None, 'its receipt is not a JSON object'
    source = receipt.get('evidence_source', EXECUTED)
    if source not in (EXECUTED, AGENT_REPORTED):
        return None, f'its receipt has an unknown evidence_source {source!r}'
    assertions, steps = receipt.get('assertions'), None
    if source == AGENT_REPORTED:
        steps = receipt.get('steps')
        observations = os.path.join(os.path.dirname(os.path.normpath(result_path)), OBSERVATIONS_FILE)
        if _listed(receipt, observations):
            try:
                kept = json.loads(local_file(root, observations).read_text(encoding='utf-8'))
            except (OSError, ValueError):
                return None, f'the {OBSERVATIONS_FILE} its receipt lists is gone or unreadable'
            if not isinstance(kept, dict):
                return None, f'its {OBSERVATIONS_FILE} is not a JSON object'
            assertions, steps = kept.get('assertions'), kept.get('steps')
        if not isinstance(steps, list) or any(not isinstance(s, dict) for s in steps):
            return None, 'its receipt records no usable steps'
    else:
        changed = recorded_assertions_problem(root, receipt, result_path)
        if changed:
            return None, f'its result.json does not match what its run recorded ({changed})'
    problem = assertion_problem(assertions)
    if problem:
        return None, f'its receipt has no usable assertions ({problem})'
    return {'evidence_source': source, 'assertions': assertions, 'steps': steps}, None


def _view(assertion):
    shown = {'observed': assertion.get('observed'), 'passed': assertion.get('passed')}
    if 'outcome' in assertion:
        shown['outcome'] = assertion['outcome']
    return shown


def _keyed(assertions):
    seen, keyed = {}, {}
    for a in assertions:
        text = str(a.get('expected'))
        seen[text] = seen.get(text, 0) + 1
        keyed[(text, seen[text])] = a
    return keyed


def _step(step):
    return None if step is None else {'do': step.get('do'), 'saw': step.get('saw')}


def diff(before, after):
    """What changed from one record (recorded()) to the next: {'changed', 'added', 'removed', 'steps'}, each a list.
    All four empty means both runs recorded the same assertions and steps."""
    old, new = _keyed(before['assertions']), _keyed(after['assertions'])
    result = {'changed': [{'expected': k[0], 'before': _view(old[k]), 'after': _view(new[k])}
                          for k in new if k in old and _view(old[k]) != _view(new[k])],
              'added': [{'expected': k[0], **_view(new[k])} for k in new if k not in old],
              'removed': [{'expected': k[0], **_view(old[k])} for k in old if k not in new],
              'steps': []}
    a, b = before['steps'], after['steps']
    if a is not None and b is not None:
        for n in range(max(len(a), len(b))):
            x, y = _step(a[n] if n < len(a) else None), _step(b[n] if n < len(b) else None)
            if x != y:
                result['steps'].append({'step': n + 1, 'before': x, 'after': y})
    return result


def unchanged(found):
    return not any(found.values())
