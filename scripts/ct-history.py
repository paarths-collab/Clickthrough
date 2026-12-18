#!/usr/bin/env python3
"""Per-flow stability history and bug-fix verification from run receipts.

  ct-history.py flows [--flow ID] [--json] [--fail-on flaky]
  ct-history.py bugs [--json] [--fail-on regressed,unverified_fix,test_changed]
  ct-history.py snapshot [--json]

Read-only over .clickthrough/ except `snapshot`, which appends to its own
ledger .clickthrough/history.jsonl so facts survive `ct-prune.py`. The ledger is
not tamper-proof. A receipt that fails validation or cannot be read is listed
and never counted, as a pass or as a failure. See docs/history.md.

Exit codes: 0 normal, 1 invalid input, 3 a --fail-on condition is present.
"""
import argparse
import fcntl
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ct_core import (AGENT_REPORTED, ARTIFACT_TYPES, EXECUTED, assertion_problem, capture_problem,  # noqa: E402
                     content_digest, content_digests, digest, identity, local_file, unchecked_reasons,
                     recorded_assertions_problem, support_digest_at, support_digests, support_files, test_imports)

LEDGER = '.clickthrough/history.jsonl'
STABLE_MIN = 3  # consecutive executed receipts of one outcome before a flow reads as stable
FAIL_ON = ('regressed', 'flaky', 'unverified_fix', 'test_changed')
TEST_CHANGED = ('changed', 'missing', 'moved')  # regression_test statuses that --fail-on test_changed reports
# Worst first. The overall verdict of a bug that names several flows is the worst of its flows.
BUG_ORDER = ('regressed', 'fix_not_on_record', 'no_failing_run_before_fix', 'no_passing_run_after_fix',
             'fix_unproven_same_fingerprint', 'fixed_but_unstable', 'fix_agent_reported_only', 'fix_verified')
BUG_TEXT = {
    'fix_verified': 'fix verified (an executed failing run before the fix, an executed passing run after it)',
    'fixed_but_unstable': 'not verified: fixed but unstable (the flow also failed on the passing product '
                          'fingerprint after the fix)',
    'fix_agent_reported_only': 'not verified: the fail before or the pass after the fix is only agent-reported; '
                               'an executed failing run and an executed passing run are needed',
    'no_failing_run_before_fix': 'no failing run on record before the fix',
    'no_passing_run_after_fix': 'no passing run after the fix',
    'regressed': 'regressed (a failing run after the fix passed)',
    'fix_not_on_record': 'fix point not on record (no receipt for this flow in fixed_in.run or at fixed_in.commit)',
    'fix_unproven_same_fingerprint': 'not verified: every pass after the fix has the same product fingerprint as the last failure',
}
REGRESSION_TEXT = {
    'unchanged': 'regression test unchanged since the proving run',
    'changed': 'regression test changed since the fix: review the diff',
    'missing': 'regression test missing: flows.yaml names no test_file for this flow, or the file is gone',
    'moved': 'regression test moved: flows.yaml names a different file than the one that proved the fix',
    'unknown': 'regression test not comparable: no executed passing run after the fix recorded a test hash',
}
FACT_FIELDS = ('flow_id', 'run_id', 'attempt', 'recorded_at', 'status', 'product_sha256', 'test_sha256',
               'evidence_source', 'commit')
# Also written to the ledger, outside FACT_FIELDS so records written before it existed still match: whether a
# failing receipt only recorded steps that could not run. The gate reads the ledger's value, not the receipt's,
# so relabelling an old failure "not checked" afterwards does not remove it.
NOT_CHECKED_FIELD = 'not_checked'
# Likewise: the hash of the shared test helpers the receipt ran with, so a pruned pass stays a helper baseline.
SUPPORT_FIELD = 'test_support_sha256'
# Likewise: the hash of the project files outside the tests folder that the test imports (receipt
# `test_imports_sha256`), so a helper there that changed after a flow failed is noticed (regression_changes).
IMPORTS_FIELD = 'test_imports_sha256'
EXTRA_FIELDS = (NOT_CHECKED_FIELD, SUPPORT_FIELD, IMPORTS_FIELD)
APPROVALS = '.clickthrough/approvals.yaml'
SHA256 = re.compile(r'[0-9a-f]{64}')


class Invalid(Exception):
    """Input the tool cannot work with: exit 1."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print(f'ct-history: {message}', file=sys.stderr)
        sys.exit(1)


# ---- time and sorting -------------------------------------------------------

def parse_time(text):
    """Aware datetime from an ISO timestamp, or None. Naive times cannot be ordered, so they are refused."""
    if not isinstance(text, str):
        return None
    try:
        when = datetime.fromisoformat(text[:-1] + '+00:00' if text.endswith('Z') else text)
    except ValueError:
        return None
    return when if when.tzinfo is not None else None


def order(fact):
    return (fact['_when'], fact['run_id'], fact['attempt'])


# ---- receipts ---------------------------------------------------------------

def receipt_paths(root):
    """Every .clickthrough/runs/<run>/evidence/<attempt>/result.json. Symlinks are never followed."""
    runs = root / '.clickthrough' / 'runs'
    found = []
    if not runs.is_dir() or runs.is_symlink():
        return found
    for run in sorted(runs.iterdir()):
        evidence = run / 'evidence'
        if run.is_symlink() or not run.is_dir() or evidence.is_symlink() or not evidence.is_dir():
            continue
        for attempt in sorted(evidence.iterdir()):
            result = attempt / 'result.json'
            if not attempt.is_symlink() and attempt.is_dir() and result.is_file() and not result.is_symlink():
                found.append(result)
    return found


def receipt_problems(root, receipt, run_id, result_path=None):
    """Why a receipt cannot be trusted as history, or []. Unlike the readiness gate this does not compare
    against the current product: an old receipt is expected to describe an older product. result_path (project
    relative) lets its result.json be compared with the assertions.json its run wrote next to it."""
    problems = []
    if 'evidence_source' not in receipt:
        return ['no evidence_source: nothing says whether ct.py run executed it or an agent reported it; rerun the flow']
    source = receipt.get('evidence_source')
    if source not in (EXECUTED, AGENT_REPORTED):
        return [f'unknown evidence_source {source!r}']
    if receipt.get('version') != 1:
        problems.append('not a version 1 receipt')
    if receipt.get('run_id') != run_id:
        problems.append('run_id does not match the run folder')
    for field in ('flow_id', 'product_sha256'):
        if not isinstance(receipt.get(field), str) or not receipt[field]:
            problems.append(f'{field} missing')
    if receipt.get('status') not in ('pass', 'fail'):
        problems.append('status is not pass or fail')
    if parse_time(receipt.get('recorded_at')) is None:
        problems.append('recorded_at is missing or not a timezone-aware timestamp')
    environment = receipt.get('environment')
    if not isinstance(environment, dict) or not environment.get('target'):
        problems.append('environment.target missing')
    if source == EXECUTED:
        if not isinstance(receipt.get('command'), list) or not receipt['command']:
            problems.append('executed receipt has no command')
        if type(receipt.get('exit_code')) is not int:
            problems.append('executed receipt has no exit_code')
        if not isinstance(receipt.get('test_sha256'), str) or not receipt['test_sha256']:
            problems.append('executed receipt has no test_sha256')
    else:
        if 'command' in receipt or 'exit_code' in receipt:
            problems.append('agent-reported receipt claims a command')
        steps = receipt.get('steps')
        if not isinstance(steps, list) or not steps or any(not isinstance(s, dict) or not s.get('do') for s in steps):
            problems.append('agent-reported receipt has no steps')
    assertions = receipt.get('assertions')
    problem = assertion_problem(assertions)
    if problem:
        problems.append(problem)
    else:
        passed = all(a['passed'] for a in assertions)
        if receipt.get('status') == 'pass' and (not passed or (source == EXECUTED and receipt.get('exit_code') != 0)):
            problems.append('pass receipt contains a failed assertion or a nonzero exit code')
        if receipt.get('status') == 'fail' and passed:
            problems.append('fail receipt has no failed assertion')
    artifacts = receipt.get('artifacts')
    if not isinstance(artifacts, list) or not artifacts:
        problems.append('no hashed artifacts')
        artifacts = []
    for artifact in artifacts:
        try:
            path = local_file(root, artifact['path'])
            if path.suffix.lower() not in ARTIFACT_TYPES:
                problems.append(f"artifact type not allowed: {artifact['path']}")
            elif digest(path) != artifact.get('sha256'):
                problems.append(f"artifact changed since the run: {artifact['path']}")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            problems.append(f'artifact unusable: {exc}')
    # The readiness gate's own capture rule (ct_core.capture_problem), so history and the gate agree.
    if source == AGENT_REPORTED and receipt.get('status') == 'pass' and all(
            capture_problem(root, run_id, a.get('path')) for a in artifacts if isinstance(a, dict)):
        problems.append('agent-reported pass has no capture: an image or video saved under '
                        f'.clickthrough/runs/{run_id}/ whose content matches its type')
    try:
        meta = json.loads(local_file(root, f'.clickthrough/runs/{run_id}/run.json').read_text())
        if not isinstance(meta, dict) or meta.get('run_id') != run_id or meta.get('product_sha256') != receipt.get('product_sha256'):
            problems.append('receipt does not match its run.json')
    except (OSError, ValueError):
        problems.append('run.json missing or unreadable')
    changed = recorded_assertions_problem(root, receipt, result_path)
    if changed:
        problems.append(f'result.json does not match what its run recorded: {changed}')
    return problems


def make_fact(root, path):
    """(fact, None) for a trustworthy receipt, else (None, {'path', 'flow_id', 'problems'})."""
    rel = path.relative_to(root).as_posix()
    run_id, attempt = path.parent.parent.parent.name, path.parent.name
    flow_id = None
    try:
        receipt = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(receipt, dict):
            raise ValueError('receipt is not a JSON object')
    except (OSError, ValueError) as exc:  # UnicodeDecodeError is a ValueError
        return None, {'path': rel, 'flow_id': None, 'problems': [f'unreadable: {exc}']}
    if isinstance(receipt.get('flow_id'), str):
        flow_id = receipt['flow_id']
    problems = receipt_problems(root, receipt, run_id, rel)
    if problems:
        return None, {'path': rel, 'flow_id': flow_id, 'problems': problems}
    executed = receipt.get('evidence_source', EXECUTED) == EXECUTED
    test_file = receipt.get('test_file')
    fact = {'key': rel, 'flow_id': flow_id, 'run_id': run_id, 'attempt': attempt,
            # Not a ledger field (the ledger format is unchanged), so a ledger-only fact has no test_file.
            'test_file': test_file if executed and isinstance(test_file, str) and test_file else None,
            'recorded_at': receipt['recorded_at'], 'status': receipt['status'],
            'product_sha256': receipt['product_sha256'],
            'test_sha256': receipt.get('test_sha256') if receipt.get('evidence_source', EXECUTED) == EXECUTED else None,
            'evidence_source': receipt.get('evidence_source', EXECUTED),
            'commit': receipt.get('commit') if isinstance(receipt.get('commit'), str) else None,
            NOT_CHECKED_FIELD: unchecked_reasons(root, receipt) is not None,
            SUPPORT_FIELD: receipt.get(SUPPORT_FIELD) if executed and isinstance(receipt.get(SUPPORT_FIELD), str) else None,
            IMPORTS_FIELD: receipt.get(IMPORTS_FIELD) if executed and isinstance(receipt.get(IMPORTS_FIELD), str) else None}
    return fact, None


def live_facts(root):
    facts, invalid = {}, []
    for path in receipt_paths(root):
        fact, bad = make_fact(root, path)
        if fact:
            facts[fact['key']] = fact
        else:
            invalid.append(bad)
    return facts, invalid


# ---- ledger -----------------------------------------------------------------

def ledger_problem(record):
    if not isinstance(record, dict):
        return 'not a JSON object'
    for field in ('key', 'flow_id', 'run_id', 'attempt', 'recorded_at', 'status', 'product_sha256', 'evidence_source'):
        if not isinstance(record.get(field), str) or not record[field]:
            return f'{field} missing'
    for field in ('test_sha256', 'commit'):
        if record.get(field) is not None and not isinstance(record[field], str):
            return f'{field} is not a string or null'
    if record['status'] not in ('pass', 'fail'):
        return 'status is not pass or fail'
    if record.get(NOT_CHECKED_FIELD) is not None and not isinstance(record[NOT_CHECKED_FIELD], bool):
        return f'{NOT_CHECKED_FIELD} is not true, false or null'
    for field in (SUPPORT_FIELD, IMPORTS_FIELD):
        if record.get(field) is not None and not isinstance(record[field], str):
            return f'{field} is not a string or null'
    if record['evidence_source'] not in (EXECUTED, AGENT_REPORTED):
        return 'unknown evidence_source'
    if parse_time(record['recorded_at']) is None:
        return 'recorded_at is not a timezone-aware timestamp'
    if record['key'] != f".clickthrough/runs/{record['run_id']}/evidence/{record['attempt']}/result.json":
        return 'key does not match run_id and attempt'
    return None


# A ledger line of this kind records each bug's severity, status and how_known as bugs.yaml said at a
# snapshot, so a severity lowered later can be named (the gate's READY verdict does), and a bug once recorded
# as found by running is not closed as only traced or read. It is not a receipt fact. Snapshots written before
# how_known was recorded lack it.
BUGS_KIND = 'bugs'
BUG_STATE_FIELDS = ('severity', 'status', 'how_known')


def bug_states(bugs):
    """{bug id: {'severity', 'status', 'how_known'}} for the bugs.yaml entries that have a string id."""
    return {b['id']: {f: b.get(f) if isinstance(b.get(f), str) else None for f in BUG_STATE_FIELDS}
            for b in bugs if isinstance(b, dict) and isinstance(b.get('id'), str) and b['id']}


def bug_snapshot_problem(record):
    states = record.get('bugs')
    if not isinstance(states, dict) or not all(
            isinstance(k, str) and isinstance(v, dict) and all(v.get(f) is None or isinstance(v.get(f), str)
                                                              for f in BUG_STATE_FIELDS)
            for k, v in states.items()):
        return 'bugs record: bugs is not {id: {severity, status, how_known}}'
    if not isinstance(record.get('snapshot_at'), str) or parse_time(record['snapshot_at']) is None:
        return 'bugs record: snapshot_at is not a timezone-aware timestamp'
    return None


def read_bug_snapshots(root):
    """The bug records of the ledger in file order: [{'snapshot_at', 'bugs'}]. Malformed ones are skipped
    (read_ledger reports them)."""
    path = root / LEDGER
    if not os.path.lexists(path) or path.is_symlink() or not path.is_file():
        return []
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, ValueError):
        return []
    out = []
    for line in lines:
        try:
            record = json.loads(line) if line.strip() else None
        except ValueError:
            continue
        if isinstance(record, dict) and record.get('kind') == BUGS_KIND and not bug_snapshot_problem(record):
            out.append({'snapshot_at': record['snapshot_at'], 'bugs': record['bugs']})
    return out


def recorded_as_ran(root, bug_id):
    """The snapshot_at of the last ledger snapshot that recorded the bug as found by running (how_known: ran), or
    None. A bug relabelled traced or read later was still seen failing."""
    earlier = [s for s in read_bug_snapshots(root) if (s['bugs'].get(bug_id) or {}).get('how_known') == 'ran']
    return earlier[-1]['snapshot_at'] if earlier else None


def severity_downgrades(root, bugs, blocking=('critical', 'high')):
    """Bugs whose severity bugs.yaml now gives below blocking, whatever their status, while a ledger snapshot
    recorded it as blocking: [{bug, from, to, status, recorded_at}] (the last such snapshot). A bug lowered in the
    same edit that marks it fixed or duplicate is named too, and the gate judges it at the recorded severity."""
    snapshots = read_bug_snapshots(root)
    out = []
    for bug_id, now in sorted(bug_states(bugs).items()):
        if now['severity'] in blocking:
            continue
        earlier = [s for s in snapshots if (s['bugs'].get(bug_id) or {}).get('severity') in blocking]
        if earlier:
            last = earlier[-1]
            out.append({'bug': bug_id, 'from': last['bugs'][bug_id]['severity'], 'to': now['severity'],
                        'status': now['status'], 'recorded_at': last['snapshot_at']})
    return out


def vanished_records(root, bugs, flow_ids, facts=None, blocking=('critical', 'high')):
    """What the history records that bugs.yaml and flows.yaml no longer hold, so a READY that rests on deleting it
    can name it: ({'bugs': [{bug, severity, status, recorded_at}] for bugs a ledger snapshot recorded as blocking
    that bugs.yaml no longer lists (the last snapshot that did), 'flows': [{flow, run}] for flows with an executed
    failure on record that flows.yaml no longer lists (the first such run)}. Re-filing a bug under a new id at a
    lower severity, or renaming a failed flow, shows up here."""
    listed = set(bug_states(bugs))
    gone = {}
    for snap in read_bug_snapshots(root):
        for bug_id, state in snap['bugs'].items():
            if bug_id not in listed and state.get('severity') in blocking:
                gone[bug_id] = {'bug': bug_id, 'severity': state['severity'], 'status': state.get('status'),
                                'recorded_at': snap['snapshot_at']}
    if facts is None:
        try:
            facts = observed_facts(root)
        except Invalid:
            facts = []
    flows = {}
    for f in sorted(facts, key=lambda f: f['recorded_at']):
        if f['status'] == 'fail' and f['evidence_source'] == EXECUTED and f['flow_id'] not in flow_ids:
            flows.setdefault(f['flow_id'], f['run_id'])
    return {'bugs': [gone[k] for k in sorted(gone)],
            'flows': [{'flow': k, 'run': flows[k]} for k in sorted(flows)]}


def read_ledger(root):
    """(facts by key, problems). Malformed lines are reported and skipped; the first record for a key wins.
    Bug records (kind "bugs") are not facts: they are read by read_bug_snapshots."""
    path = root / LEDGER
    facts, problems = {}, []
    if not os.path.lexists(path):
        return facts, problems
    if path.is_symlink() or not path.is_file():
        raise Invalid(f'{LEDGER} is not a regular file')
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, ValueError) as exc:
        raise Invalid(f'cannot read {LEDGER}: {exc}')
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            problems.append({'line': number, 'problem': 'not valid JSON'})
            continue
        if isinstance(record, dict) and record.get('kind') == BUGS_KIND:
            problem = bug_snapshot_problem(record)
            if problem:
                problems.append({'line': number, 'problem': problem})
            continue
        problem = ledger_problem(record)
        if problem:
            problems.append({'line': number, 'problem': problem})
        elif record['key'] in facts:
            problems.append({'line': number, 'problem': 'duplicate key; the earlier record is used'})
        else:
            facts[record['key']] = {k: record.get(k) for k in ('key', *FACT_FIELDS, *EXTRA_FIELDS)}
    return facts, problems


def same_facts(a, b):
    return all(a.get(k) == b.get(k) for k in FACT_FIELDS)


# ---- merging ---------------------------------------------------------------

def merged_history(root):
    """All facts by key, each marked source live, ledger or both; plus invalid receipts and ledger problems."""
    live, invalid = live_facts(root)
    ledger, ledger_problems = read_ledger(root)
    invalid_keys = {i['path'] for i in invalid}
    facts, conflicts = {}, []
    for key, fact in live.items():
        fact = dict(fact, source='live')
        if key in ledger:
            fact['source'] = 'both'
            if not same_facts(fact, ledger[key]):
                conflicts.append(key)
                fact['ledger_conflict'] = True
        facts[key] = fact
    for key, fact in ledger.items():
        # A receipt still on disk that now fails validation is not counted, whatever the ledger once said.
        if key not in facts and key not in invalid_keys:
            facts[key] = dict(fact, source='ledger')
    for fact in facts.values():
        fact['_when'] = parse_time(fact['recorded_at'])
    for i in invalid:
        if i['path'] in ledger:
            i['ledger_has_earlier_record'] = True
    return facts, invalid, ledger_problems, conflicts


def read_registry(root):
    """flows.yaml as a mapping, or None when the file does not exist."""
    path = root / '.clickthrough' / 'flows.yaml'
    if not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise Invalid(f'cannot parse flows.yaml: {exc}')
    return data if isinstance(data, dict) else {}


def read_registry_flows(root):
    """Flow entries from flows.yaml, or None when the file does not exist."""
    data = read_registry(root)
    if data is None:
        return None
    flows = data.get('flows')
    if not isinstance(flows, list) or any(not isinstance(f, dict) for f in flows):
        raise Invalid('flows.yaml must be an object containing a flows list')
    return flows


# ---- flows ------------------------------------------------------------------

def group_key(fact):
    return (fact['product_sha256'], fact['test_sha256'], fact['evidence_source'])


def same_helpers(a, b):
    """Whether two facts ran with the same shared test helpers; unknown on either side counts as the same."""
    return a.get(SUPPORT_FIELD) is None or b.get(SUPPORT_FIELD) is None or a[SUPPORT_FIELD] == b[SUPPORT_FIELD]


def describe(fact):
    return {k: fact.get(k) for k in ('run_id', 'attempt', 'recorded_at', 'status', 'product_sha256',
                                     'test_sha256', 'evidence_source', 'source')}


def analyse_flow(flow_id, facts):
    seq = sorted(facts, key=order)
    transitions = []
    for a, b in zip(seq, seq[1:]):
        if a['status'] == b['status']:
            continue
        changed = [name for name, same in (('product', a['product_sha256'] == b['product_sha256']),
                                           ('test', a['test_sha256'] == b['test_sha256']),
                                           ('helpers', same_helpers(a, b)),
                                           ('evidence_source', a['evidence_source'] == b['evidence_source'])) if not same]
        transitions.append({'kind': f"{a['status']}_to_{b['status']}", 'from': describe(a), 'to': describe(b),
                            'same_product_and_test': not changed,
                            'verdict': 'flaky' if not changed else 'changed', 'changed': changed})
    groups = {}
    for fact in seq:
        groups.setdefault(group_key(fact), []).append(fact)
    mixed = [{'product_sha256': k[0], 'test_sha256': k[1], 'evidence_source': k[2],
              'passes': sum(f['status'] == 'pass' for f in g), 'fails': sum(f['status'] == 'fail' for f in g)}
             for k, g in groups.items()
             if any(same_helpers(p, x) for p in g if p['status'] == 'pass' for x in g if x['status'] == 'fail')]
    passes = sum(f['status'] == 'pass' for f in seq)
    result = {'flow_id': flow_id, 'receipts': [describe(f) for f in seq], 'valid_receipts': len(seq),
              'passes': passes, 'fails': len(seq) - passes, 'transitions': transitions,
              'flaky_groups': mixed, 'streak': None}
    if not seq:
        result['stability'] = {'label': 'no_valid_receipts', 'detail': 'no valid receipt on record'}
        return result
    length = 0
    for fact in reversed(seq):
        if fact['status'] != seq[-1]['status']:
            break
        length += 1
    streak = seq[len(seq) - length:]
    executed = sum(f['evidence_source'] == EXECUTED for f in streak)
    result['streak'] = {'status': seq[-1]['status'], 'length': length, 'executed': executed,
                        'agent_reported': length - executed, 'since_run': streak[0]['run_id'],
                        'distinct_product_fingerprints': len({f['product_sha256'] for f in streak})}
    current = [m for m in mixed if m['product_sha256'] == seq[-1]['product_sha256']]  # mixed outcomes on today's product
    if current:
        label = 'flaky'
    elif mixed:
        label = 'was_flaky'
    elif seq[-1]['status'] == 'fail':
        label = 'stable_fail' if length >= STABLE_MIN else 'failing'
    elif executed >= STABLE_MIN:
        label = 'stable_pass'
    elif executed == 0:
        label = 'passing_agent_reported_only'
    else:
        label = 'passing_thin_history'
    flaky_n = sum(t['verdict'] == 'flaky' for t in transitions)
    detail = (f"{len(seq)} valid receipts: {passes} pass, {len(seq) - passes} fail; current streak "
              f"{length} {seq[-1]['status']} ({executed} executed, {length - executed} agent-reported); "
              f"{len(transitions)} transitions, {flaky_n} on an unchanged product and test")
    if label == 'flaky':
        detail += '; on the latest product fingerprint: ' + ', '.join(
            f"{m['passes']} pass / {m['fails']} fail ({m['evidence_source']})" for m in current)
    result['stability'] = {'label': label, 'detail': detail}
    return result


def flows_report(root, only=None):
    facts, invalid, ledger_problems, conflicts = merged_history(root)
    registry = read_registry_flows(root)
    registered = [f.get('id') for f in registry if isinstance(f.get('id'), str)] if registry is not None else None
    by_flow = {}
    for fact in facts.values():
        by_flow.setdefault(fact['flow_id'], []).append(fact)
    ids = set(by_flow) | {i['flow_id'] for i in invalid if i['flow_id']} | set(registered or [])
    if only:
        if only not in ids:
            raise Invalid(f'unknown flow {only!r}: no receipt and not in flows.yaml')
        ids = {only}
    flows = []
    for flow_id in sorted(ids):
        item = analyse_flow(flow_id, by_flow.get(flow_id, []))
        item['registered'] = None if registered is None else flow_id in registered
        item['ledger_only_receipts'] = sum(1 for f in by_flow.get(flow_id, []) if f['source'] == 'ledger')
        item['invalid_receipts'] = [i for i in invalid if i['flow_id'] == flow_id]
        flows.append(item)
    unattributed = [] if only else [i for i in invalid if not i['flow_id']]
    return {'flows': flows, 'unattributed_invalid_receipts': unattributed,
            'ledger_problems': ledger_problems, 'ledger_conflicts': conflicts}


# ---- bugs -------------------------------------------------------------------

def read_bugs(root):
    path = root / '.clickthrough' / 'bugs.yaml'
    if not path.is_file():
        raise Invalid('.clickthrough/bugs.yaml does not exist')
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise Invalid(f'cannot parse bugs.yaml: {exc}')
    bugs = data.get('bugs') if isinstance(data, dict) else None
    if not isinstance(bugs, list) or any(not isinstance(b, dict) for b in bugs):
        raise Invalid('bugs.yaml must be an object containing a bugs list')
    return bugs


def fixed_in_of(bug):
    """(run, commit) named by fixed_in. The template and the ct-fix skill use {commit, run}; a bare string is read as a commit."""
    fixed = bug.get('fixed_in')
    if isinstance(fixed, dict):
        run, commit = fixed.get('run'), fixed.get('commit')
    elif isinstance(fixed, str):
        run, commit = None, fixed
    else:
        run = commit = None
    return (run if isinstance(run, str) and run else None), (commit if isinstance(commit, str) and commit else None)


def commit_matches(a, b):
    return bool(a and b and min(len(a), len(b)) >= 7 and (a.startswith(b) or b.startswith(a)))


def assess_flow_fix(seq, run, commit):
    anchor, via = [f for f in seq if run and f['run_id'] == run], 'run'
    if not anchor:
        anchor, via = [f for f in seq if commit_matches(f.get('commit'), commit)], 'commit'
    if not anchor:
        return {'verdict': 'fix_not_on_record'}
    fix_at = min(order(f) for f in anchor)
    anchor_keys = {f['key'] for f in anchor}
    before = [f for f in seq if order(f) < fix_at and f['key'] not in anchor_keys]
    after = [f for f in seq if order(f) >= fix_at]
    result = {'fix_point': {'via': via, 'receipts': len(anchor), 'recorded_at': min(anchor, key=order)['recorded_at']}}
    failed = [f for f in before if f['status'] == 'fail']
    if not failed:
        result['verdict'] = 'no_failing_run_before_fix'
        return result
    last_fail = failed[-1]
    result['failing_before_fix'] = describe(last_fail)
    passed = [f for f in after if f['status'] == 'pass']
    if not passed:
        result['verdict'] = 'no_passing_run_after_fix'
        return result
    proving = next((f for f in passed if f['product_sha256'] != last_fail['product_sha256']), None)
    if proving is None:
        result['verdict'] = 'fix_unproven_same_fingerprint'
        result['passing_after_fix'] = describe(passed[0])
        return result
    result['passing_after_fix'] = describe(proving)
    used = [last_fail, proving]
    later = next((f for f in after if order(f) > order(proving) and f['status'] == 'fail'), None)
    if later:
        result['verdict'] = 'regressed'
        result['failing_after_pass'] = dict(describe(later), same_fingerprint_as_pass=later['product_sha256'] == proving['product_sha256'])
        used.append(later)
    else:
        # Verified needs a runner-executed fail before the fix and a runner-executed pass after it.
        executed_fails = [f for f in failed if f['evidence_source'] == EXECUTED]
        executed_proof = executed_fails and next(
            (f for f in passed if f['evidence_source'] == EXECUTED
             and f['product_sha256'] != executed_fails[-1]['product_sha256']), None)
        fingerprints = {proving['product_sha256']}
        if executed_proof:
            last_fail, proving = executed_fails[-1], executed_proof
            result['failing_before_fix'], result['passing_after_fix'] = describe(last_fail), describe(proving)
            used = [last_fail, proving]
            fingerprints.add(proving['product_sha256'])
        # A failure at or after the fix point on the product that then passed: that pass may be luck.
        unstable = next((f for f in after if f['status'] == 'fail' and f['product_sha256'] in fingerprints), None)
        if unstable:
            result['verdict'] = 'fixed_but_unstable'
            result['failing_on_fixed_product'] = describe(unstable)
            used.append(unstable)
        elif not executed_proof:
            result['verdict'] = 'fix_agent_reported_only'
        else:
            result['verdict'] = 'fix_verified'
    result['uses_ledger_only_facts'] = any(f['source'] == 'ledger' for f in used)
    return result


def regression_test(root, registry_test_file, proving):
    """Is the test on disk the test that proved the fix? `proving` is the passing_after_fix fact, or None."""
    result = {'test_file': registry_test_file or None, 'proving_test_file': None, 'proving_test_sha256': None,
              'current_test_sha256': None, 'status': 'unknown'}
    if proving:
        result['proving_test_file'] = proving.get('test_file')
        result['proving_test_sha256'] = proving.get('test_sha256')
    try:
        # An emptied test file is still a file (nonempty=False): it reports as changed, not missing.
        path = local_file(root, registry_test_file, nonempty=False)
    except (OSError, ValueError):
        result['status'] = 'missing'
        return result
    old_file, old_hash = result['proving_test_file'], result['proving_test_sha256']
    # Byte for byte, line endings included (content_digests).
    result['current_test_sha256'] = old_hash if old_hash and old_hash in content_digests(path) else content_digest(path)
    if not old_hash:
        return result  # nothing recorded the proving test's hash: agent-reported, or no passing run to compare
    if old_file and os.path.normpath(old_file) != os.path.normpath(registry_test_file):
        result['status'] = 'moved'
    else:
        result['status'] = 'unchanged' if result['current_test_sha256'] == old_hash else 'changed'
    return result


def bugs_report(root):
    facts, invalid, ledger_problems, conflicts = merged_history(root)
    bugs = read_bugs(root)
    registry = {f['id']: f for f in read_registry_flows(root) or [] if isinstance(f.get('id'), str)}
    by_flow = {}
    for fact in facts.values():
        by_flow.setdefault(fact['flow_id'], []).append(fact)
    out, skipped = [], []
    for bug in bugs:
        bug_id = bug.get('id')
        flows = bug.get('flows') if isinstance(bug.get('flows'), list) else []
        flows = [f for f in flows if isinstance(f, str)]
        run, commit = fixed_in_of(bug)
        missing = []
        if not flows:
            missing.append('flows (bugs.yaml has no field naming a regression test other than the flows list)')
        if not run and not commit:
            missing.append('fixed_in (a commit and/or the run that proved the fix)')
        if missing:
            skipped.append({'id': bug_id, 'status': bug.get('status'), 'missing': missing})
            continue
        results = {}
        for flow_id in flows:
            seq = sorted(by_flow.get(flow_id, []), key=order)
            results[flow_id] = assess_flow_fix(seq, run, commit)
            shown = results[flow_id].get('passing_after_fix')
            proving = next((f for f in seq if shown and (f['run_id'], f['attempt']) == (shown['run_id'], shown['attempt'])), None)
            test_file = registry.get(flow_id, {}).get('test_file')
            results[flow_id]['regression_test'] = regression_test(root, test_file if isinstance(test_file, str) else None, proving)
        overall = min((r['verdict'] for r in results.values()), key=BUG_ORDER.index)
        entry = {'id': bug_id, 'status': bug.get('status'), 'fixed_in': {'run': run, 'commit': commit},
                 'verdict': overall, 'text': BUG_TEXT[overall], 'flows': results}
        if not bug.get('fixed_in') and bug.get('status') == 'fixed':
            entry['note'] = 'status is fixed but fixed_in is empty'
        entry['regression_test_changed'] = [fid for fid, r in results.items() if r['regression_test']['status'] in TEST_CHANGED]
        out.append(entry)
    # The readiness gate's own conclusions, from the same functions ct-check.py calls, so the two cannot disagree.
    gate = gate_findings(root, bugs, read_registry(root) or {})
    for entry in out:
        entry['came_back'] = gate['came_back'].get(entry['id'])
        entry['fixed_again'] = entry['id'] in gate['fixed_again']
        mine = [c for c in gate['regression_tests_changed'] if c['bug'] == entry['id']]
        entry['regression_test_changed'] = list(dict.fromkeys(
            [fid for fid in entry['regression_test_changed'] if entry['flows'][fid]['regression_test']['status'] == 'missing']
            + [c['flow'] for c in mine if not c['approved_by']]))
        for fid, r in entry['flows'].items():
            r['gate_regression_test'] = next((c for c in mine if c['flow'] == fid), None)
        # What the readiness gate concludes for this bug, which outranks `verdict` (receipts alone).
        entry['gate_verdict'] = ('came_back' if entry['came_back'] else
                                 'test_changed' if entry['regression_test_changed'] else 'clear')
    return {'bugs': out, 'gate': gate, 'not_assessable': skipped, 'unattributed_invalid_receipts': [i for i in invalid if not i['flow_id']],
            'invalid_receipts': len(invalid), 'ledger_problems': ledger_problems, 'ledger_conflicts': conflicts}


# ---- snapshot ---------------------------------------------------------------

def snapshot(root):
    clickthrough = root / '.clickthrough'
    if clickthrough.is_symlink():
        raise Invalid('.clickthrough is a symlink; refusing to write the ledger')
    path = root / LEDGER
    if os.path.lexists(path) and (path.is_symlink() or not path.is_file()):
        raise Invalid(f'{LEDGER} is not a regular file')
    live, invalid = live_facts(root)
    now = datetime.now(timezone.utc).isoformat()
    # Hold the lock across read and append so two snapshots cannot add the same fact twice.
    with open(path, 'a+', encoding='utf-8') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        text = stream.read()
        ledger, problems = read_ledger(root)
        new, present, conflicts = [], 0, []
        for key in sorted(live, key=lambda k: (parse_time(live[k]['recorded_at']), live[k]['run_id'], live[k]['attempt'])):
            if key not in ledger:
                new.append(live[key])
            elif same_facts(live[key], ledger[key]):
                present += 1
            else:
                conflicts.append(key)  # append-only: the earlier record stays, and the difference is reported
        lines = ''.join(json.dumps({'v': 1, **{k: f.get(k) for k in ('key', *FACT_FIELDS, *EXTRA_FIELDS)},
                                    'snapshot_at': now},
                                   sort_keys=True) + '\n' for f in new)
        # Each bug's severity, status and how_known, whenever they differ from the last bug record: a
        # severity lowered later is then named by the gate, and so is a bug found by running relabelled later.
        try:
            states = bug_states(read_bugs(root))
        except Invalid:
            states = None
        recorded = read_bug_snapshots(root)
        bugs_recorded = bool(states) and (not recorded or recorded[-1]['bugs'] != states)
        if bugs_recorded:
            lines += json.dumps({'v': 1, 'kind': BUGS_KIND, 'bugs': states, 'snapshot_at': now}, sort_keys=True) + '\n'
        if lines:
            stream.write(('\n' if text and not text.endswith('\n') else '') + lines)
    return {'ledger': LEDGER, 'appended': len(new), 'already_in_ledger': present,
            'invalid_receipts_skipped': len(invalid), 'conflicts_not_overwritten': conflicts,
            'ledger_problems': problems, 'bug_severities_recorded': bugs_recorded}


# ---- the readiness gate's history rules (ct-check.py uses these; `bugs --fail-on` reports them) ----------

def unchecked(ledger_value, live_state):
    """Whether a failing executed receipt only recorded steps that could not run, so it observed nothing.

    ledger_value is the ledger's `not_checked` for it (True, False, or None for no record or a record written
    before the field existed). live_state is what the receipt on disk says: None when no receipt is there,
    'invalid' when it is there but does not validate, else its own not-checked reading (True or False).
    Once the ledger recorded the field, it decides and the receipt must agree, so relabelling a recorded
    failure afterwards does not remove it; a pruned not-checked run stays not checked."""
    if isinstance(ledger_value, bool):
        return ledger_value and live_state in (None, True)
    return live_state is True


def observed_facts(root):
    """Every fact on record, live receipts and ledger, each with `_when` and `source`. Raises Invalid.

    A receipt or ledger line can add facts but never remove one: a ledger record stays when the receipt at
    its key is emptied, replaced or loses its run.json, and when a valid receipt says something else than its
    ledger record both are kept. A failing executed receipt in which no step could run (unchecked()) observed
    nothing and is left out, live or ledger copy alike."""
    root = Path(root)
    live, invalid = live_facts(root)
    ledger = read_ledger(root)[0]
    spoiled = {bad['path'] for bad in invalid}
    facts = {}
    for key, record in ledger.items():
        here = live.get(key)
        if here is not None and same_facts(here, record):
            continue  # counted once, below, with the ledger's reading of not_checked
        state = 'invalid' if key in spoiled else None  # a differing valid receipt says nothing about this record
        if record['status'] == 'fail' and record['evidence_source'] == EXECUTED \
                and unchecked(record.get(NOT_CHECKED_FIELD), state):
            continue
        facts[key + ('#ledger' if here is not None else '')] = dict(record, source='ledger', test_file=None)
    for key, fact in live.items():
        record = ledger.get(key)
        same = record is not None and same_facts(fact, record)
        if fact['status'] == 'fail' and fact['evidence_source'] == EXECUTED \
                and unchecked(record.get(NOT_CHECKED_FIELD) if same else None, fact[NOT_CHECKED_FIELD]):
            continue
        merged = dict(fact, source='both' if same else 'live')
        for field in (SUPPORT_FIELD, IMPORTS_FIELD):
            if same and not merged.get(field):
                merged[field] = record.get(field)
        facts[key] = merged
    out = [dict(f, _when=parse_time(f['recorded_at'])) for f in facts.values()]
    return sorted((f for f in out if f['_when'] is not None), key=order)


def read_approvals(root):
    """approvals.yaml as a mapping, or {} when it is absent or unreadable (ct-check.py reports why)."""
    try:
        data = yaml.safe_load((Path(root) / APPROVALS).read_text(encoding='utf-8'))
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def excused_receipts(approvals):
    """{flow id: failing receipts a person excused under `flaky`} for excuses that name who, why and receipts."""
    out = {}
    entries = approvals.get('flaky') if isinstance(approvals.get('flaky'), dict) else {}
    for fid, entry in entries.items():
        if isinstance(entry, dict) and all(isinstance(entry.get(k), str) and entry[k].strip() for k in ('excused_by', 'reason')) \
                and isinstance(entry.get('receipts'), list):
            out[str(fid)] = {str(x) for x in entry['receipts']}
    return out


def fixed_bug_entries(bugs):
    return [b for b in bugs if isinstance(b, dict) and b.get('status') == 'fixed' and isinstance(b.get('id'), str)
            and isinstance(b.get('flows'), list)]


def came_back(facts, bugs, current_product, excused=None):
    """({bug id: sentence}, {bug id: way out}, {bug ids that came back and are fixed again}).

    A bug marked fixed has come back when its flow failed after the first pass at or after the fix point
    fixed_in names. It is fixed again, and no longer counted, when after the last such failure the flow passed
    on the current product and that product is not the one that failed (a pass on the product that failed is
    a flaky result; a pass on another product that is no longer current says nothing about the current one and
    needs a rerun). The way out follows the latest such pass. Failing receipts a person excused under `flaky`
    are not counted."""
    excused = excused or {}
    back, way_out, again = {}, {}, set()
    for bug in fixed_bug_entries(bugs):
        run, commit = fixed_in_of(bug)
        if not run and not commit:
            continue
        for fid in [f for f in bug['flows'] if isinstance(f, str)]:
            seq = [f for f in facts if f['flow_id'] == fid
                   and not (f['status'] == 'fail' and f['key'].split('#')[0] in excused.get(fid, ()))]
            anchor = [f for f in seq if run and f['run_id'] == run] or [f for f in seq if commit_matches(f.get('commit'), commit)]
            if not anchor:
                continue
            fix_at = min(order(f) for f in anchor)
            proving = next((f for f in seq if order(f) >= fix_at and f['status'] == 'pass'), None)
            fails = [f for f in seq if proving and order(f) > order(proving) and f['status'] == 'fail']
            if not fails:
                continue
            last = fails[-1]
            later = [f for f in seq if order(f) > order(last) and f['status'] == 'pass']
            if any(f['product_sha256'] == current_product != last['product_sha256'] for f in later):
                again.add(bug['id'])
                continue
            back[bug['id']] = (f"bug {bug['id']} was marked fixed and has come back: flow {fid} failed in run "
                               f"{fails[0]['run_id']} after run {proving['run_id']} proved the fix")
            if later and later[-1]['product_sha256'] == last['product_sha256']:
                way_out[bug['id']] = (
                    f"bug {bug['id']}: {fid} passed again in run {later[-1]['run_id']}, but on the product that failed "
                    f"in run {last['run_id']}, which is a flaky result, not a fix. Fix the product and rerun {fid}, or "
                    f"have a person excuse that failure under `flaky` in {APPROVALS} (docs/flaky.md)")
            elif later:
                # Passed on another product than the one that failed, but that product is no longer the current
                # one: nothing says the current product is fixed, and nothing here is flaky.
                way_out[bug['id']] = (
                    f"bug {bug['id']}: {fid} passed again in run {later[-1]['run_id']}, but on an older product, not "
                    f"the current one, so it does not show the current product is fixed. Rerun {fid} on the current "
                    f"product: a pass there after run {last['run_id']} clears this; if it is not fixed, set its status "
                    f"to open")
            else:
                way_out[bug['id']] = (
                    f"bug {bug['id']}: if it is not fixed, set its status to open; once it is fixed again, rerun {fid}: "
                    f"a pass on the current product after run {last['run_id']} clears this")
            break
    return back, way_out, again


def test_pin_problem(pin, test_file, currents, supports, helpers_checked, imports=None):
    """Why the gate does not count a test approval (`tests` in approvals.yaml) for a flow naming test_file, or
    None when it does: 'no_approver', 'test_file_changed', 'test_changed', 'helpers_changed' or
    'imports_changed' (imports is the current hash of what the test imports from outside the tests folder,
    given when the gate compares it; the pin must hold the same). currents is
    content_digests() of the test file, supports is the set of support_digests(); the pinned helper hash is
    compared only when helpers_checked (the helpers differ from what ran), so an older pin without one counts
    until they do. A hash that is not a string (a hand-edited file) counts as changed."""
    if not isinstance(pin, dict) or not isinstance(pin.get('approved_by'), str) or not pin['approved_by'].strip():
        return 'no_approver'
    if pin.get('test_file') != test_file:
        return 'test_file_changed'
    if not isinstance(pin.get('test_sha256'), str) or pin['test_sha256'] not in currents:
        return 'test_changed'
    if helpers_checked and (not isinstance(pin.get(SUPPORT_FIELD), str) or pin[SUPPORT_FIELD] not in supports):
        return 'helpers_changed'
    if imports is not None and pin.get(IMPORTS_FIELD) != imports:
        return 'imports_changed'
    return None


def regression_changes(root, facts, flows, approvals, support, bugs=()):
    """Flows whose test differs from what ran when the flow was tested before, for every flow with an
    observed executed failure on record, whatever bugs.yaml says (it is not pinned).

    Every executed fact of such a flow, failures and passes alike, is a baseline; a later failure never removes
    an earlier pass, and adding facts only adds baselines. The test on disk must be the same file with the same
    content, and the shared helpers the same where a fact recorded them, as in all of them; otherwise a person
    must have approved the current content (ct-approve.py test). Returns entries
    {bug, flow, test_file, proving_test_file, run, status, approved_by, approved_on, restorable, versions_in,
    helpers_differ, imports_differ}; an approval counts as test_pin_problem() says.

    For a flow with a failure on record, the project files the test imports that no helper hash covers (outside the
    tests folder, or Git-ignored or compiled ones in it)
    (receipt test_imports_sha256, ct_core.test_imports) are compared the same way: a helper in testutils/ that
    changed after the failure is 'imports_changed' until a person approves the test.
    The flows of a bug marked fixed are covered too, failure on record or not.

    support is support_digests() (or one hash). Test and helper hashes are byte for byte, line endings included,
    so a change that only converts line endings counts as a change. A fact recorded before receipts kept the helper hash is compared
    with the helpers Git holds at its commit; when Git cannot show them, the helpers count as changed if there
    are any, so a person approves them once (ct-approve.py test)."""
    pins = approvals.get('tests') if isinstance(approvals.get('tests'), dict) else {}
    supports = {support} if isinstance(support, str) else set(support)
    at_commit = {}
    registry = {'flows': flows}
    out = []
    for flow in flows:
        fid, test_file = flow.get('id'), flow.get('test_file')
        if not isinstance(fid, str) or not isinstance(test_file, str) or not test_file:
            continue
        seq = [f for f in facts if f['flow_id'] == fid and f['evidence_source'] == EXECUTED]
        # A flow that failed, or the regression test of a bug marked fixed (found by reading, it may never have
        # failed on record): either way its tested content is pinned by what ran.
        if not any(f['status'] == 'fail' for f in seq) and not any(fid in b['flows'] for b in fixed_bug_entries(bugs)):
            continue
        try:
            currents = content_digests(local_file(root, test_file, nonempty=False))
        except (OSError, ValueError):
            continue  # a missing test file is reported where the registry is checked
        moved = [f for f in seq if f.get('test_file') and os.path.normpath(f['test_file']) != os.path.normpath(test_file)]
        edited = [f for f in seq if SHA256.fullmatch(str(f.get('test_sha256') or '')) and f['test_sha256'] not in currents]
        helpers = [f for f in seq if SHA256.fullmatch(str(f.get(SUPPORT_FIELD) or '')) and f[SUPPORT_FIELD] not in supports]
        if not helpers:
            # Recorded before receipts kept the helper hash: compare with what Git holds at that commit.
            for f in seq:
                if SHA256.fullmatch(str(f.get(SUPPORT_FIELD) or '')):
                    continue
                commit = f.get('commit')
                if commit not in at_commit:
                    at_commit[commit] = support_digest_at(root, registry, commit)
                if at_commit[commit] is None:
                    if support_files(root, registry):
                        helpers.append(f)
                elif at_commit[commit] not in supports:
                    helpers.append(f)
        # What the test imports from outside the tests folder (a helper in testutils/, product code): compared
        # only for a flow with a failure on record that recorded it, against every run of it that recorded it.
        # A failure recorded before receipts kept that hash cannot show what the test imported then: when the test
        # imports anything from outside the tests folder now, it counts as changed, so a person approves it once.
        imports, imported, unrecorded = [], None, []
        if any(f['status'] == 'fail' for f in seq):
            current = test_imports(root, test_file)
            imported = current['sha256']
            imports = [f for f in seq if SHA256.fullmatch(str(f.get(IMPORTS_FIELD) or '')) and f[IMPORTS_FIELD] != imported]
            if current['files']:
                unrecorded = [f for f in seq if f['status'] == 'fail' and not SHA256.fullmatch(str(f.get(IMPORTS_FIELD) or ''))]
                imports += unrecorded
        changed_files = imported_files_changed(root, imports, current['files']) if imports else []
        if not changed_files and unrecorded and len(unrecorded) == len(imports):
            # Nothing recorded what the test imported then: name what it imports now, for the person to review.
            changed_files = sorted(current['files'])
        status, group = next(((name, g) for name, g in (('moved', moved), ('changed', edited), ('helpers_changed', helpers),
                                                         ('imports_changed', imports)) if g),
                             (None, None))
        if status is None:
            continue
        base = next((f for f in reversed(group) if f['status'] == 'pass'), group[0])
        pin = pins.get(fid)
        approved = test_pin_problem(pin, test_file, currents, supports, bool(helpers), imported if imports else None) is None
        versions = {}
        for f in seq:
            if SHA256.fullmatch(str(f.get('test_sha256') or '')):
                versions.setdefault((os.path.normpath(f.get('test_file') or test_file), f['test_sha256'],
                                     f.get(SUPPORT_FIELD) if SHA256.fullmatch(str(f.get(SUPPORT_FIELD) or '')) else None),
                                    []).append(f['run_id'])
        listing = next((b for b in bugs if b in fixed_bug_entries(bugs) and fid in b['flows']), None) \
            or next((b for b in bugs if isinstance(b, dict) and isinstance(b.get('id'), str)
                     and isinstance(b.get('flows'), list) and fid in b['flows']), None)
        out.append({'bug': listing['id'] if listing else None, 'flow': fid, 'test_file': test_file,
                    'proving_test_file': base.get('test_file') or test_file, 'run': base['run_id'], 'status': status,
                    'approved_by': pin['approved_by'].strip() if approved else None,
                    'approved_on': str(pin.get('approved_on') or '') if approved else None,
                    'restorable': len({(k[0], k[1]) for k in versions}) <= 1 and len({k[2] for k in versions if k[2]}) <= 1
                    and len({f[IMPORTS_FIELD] for f in seq if SHA256.fullmatch(str(f.get(IMPORTS_FIELD) or ''))}) <= 1
                    and not unrecorded,
                    'versions_in': sorted({runs[-1] for runs in versions.values()})[:6],
                    'helpers_differ': bool(helpers), 'imports_differ': bool(imports),
                    'imports_unrecorded_in': [f['run_id'] for f in unrecorded][:6],
                    'imports_changed_files': changed_files})
    return out


def imported_files_changed(root, facts, now):
    """The files no helper hash covers that a test imports now ({path: hash}) and that differ from what one of
    `facts` recorded (added, removed or changed), read from the newest of their receipts still on disk; [] when
    none of them is (pruned, or recorded before receipts kept the list)."""
    for fact in reversed(facts):
        try:
            then = json.loads((Path(root) / fact['key']).read_text(encoding='utf-8')).get('test_imports')
        except (OSError, ValueError):
            continue
        if isinstance(then, dict) and SHA256.fullmatch(str(fact.get(IMPORTS_FIELD) or '')):
            return sorted(p for p in set(then) | set(now) if then.get(p) != now.get(p))
    return []


def regression_note(entry):
    """The sentence ct-check.py warns with, and `bugs` prints, for one regression_changes() entry."""
    fid, tf, run = entry['flow'], entry['test_file'], entry['run']
    test = 'regression test' if entry['bug'] else 'test'
    what = {'changed': f"{test} {tf} of flow {fid} differs from the test that ran in run {run}",
            'moved': f"flow {fid} now names {test} {tf}, but run {run} ran {entry['proving_test_file']}",
            'helpers_changed': f"the shared test helpers that {test} {tf} of flow {fid} may use differ from those "
                               f"of run {run}",
            'imports_changed': (f"the files that {test} {tf} of flow {fid} imports that no helper hash covers differ "
                                f"from those of run {run}" + (f" ({', '.join(entry['imports_changed_files'][:5])})"
                                                              if entry.get('imports_changed_files') else "")
                                if not entry.get('imports_unrecorded_in') else
                                f"{test} {tf} of flow {fid} imports files that no helper hash covers"
                                + (f" ({', '.join(entry['imports_changed_files'][:5])})"
                                   if entry.get('imports_changed_files') else "")
                                + f", and its failure in run {entry['imports_unrecorded_in'][0]} was recorded before "
                                "receipts kept their hash, so the gate cannot tell whether they changed since")}[entry['status']]
    lead = f"bug {entry['bug']}: {what}" if entry['bug'] else f"{what}, and a failure of {fid} is on record"
    if entry['approved_by']:
        return (f"{lead}; {entry['approved_by']} approved this test content on {entry['approved_on']}. The gate "
                "cannot judge whether the new assertions are sound")
    every = (" or, for a helper change that touches several flows, ct-approve.py test --all-changed --by WHO"
             if entry['status'] in ('helpers_changed', 'imports_changed') else "")
    return (f"{lead}. The gate cannot judge whether the new assertions are sound: have a person review the change "
            f"and approve it (ct-approve.py test {fid} --by WHO{every})"
            + ((f", or restore the files it imports as they were in run {run}" if entry['status'] == 'imports_changed'
                else f", or restore the test that ran in run {run}") if entry['restorable'] else
               "; restoring files does not clear it, because that failure did not record what the test imported"
               if entry['status'] == 'imports_changed' and entry.get('imports_unrecorded_in') else
               "; restoring an older version does not clear it, because runs on record passed or failed with different "
               "versions (last in " + ('runs ' if len(entry['versions_in']) > 1 else 'run ')
               + ", ".join(entry['versions_in']) + ")"))


def gate_findings(root, bugs, flows_data):
    """What the readiness gate concludes from history for these bugs and this flows.yaml: came back, fixed
    again, and changed tests. `bugs --fail-on regressed,test_changed` reports exactly these."""
    facts = observed_facts(root)
    approvals = read_approvals(root)
    flows = flows_data.get('flows') if isinstance(flows_data, dict) and isinstance(flows_data.get('flows'), list) else []
    flows = [f for f in flows if isinstance(f, dict)]
    back, way_out, again = came_back(facts, bugs, identity(root)['product_sha256'], excused_receipts(approvals))
    changes = regression_changes(root, facts, flows, approvals, support_digests(root, flows_data), bugs)
    return {'came_back': back, 'way_out': way_out, 'fixed_again': sorted(again), 'regression_tests_changed': changes,
            'notes': [regression_note(c) for c in changes]}


# ---- output -----------------------------------------------------------------

def short(value):
    return value[:12] if value else '-'


def print_flows(report):
    for flow in report['flows']:
        stab = flow['stability']
        reg = '' if flow['registered'] is not False else '  [not in flows.yaml]'
        print(f"{flow['flow_id']}: {stab['label']}{reg}\n  {stab['detail']}")
        for r in flow['receipts']:
            print(f"    {r['recorded_at']}  {r['run_id']}/{short(r['attempt'])}  {r['status'].upper():4}  "
                  f"product={short(r['product_sha256'])} test={short(r['test_sha256'])}  {r['evidence_source']}"
                  + ('  [ledger only: receipt no longer on disk]' if r['source'] == 'ledger' else ''))
        for t in flow['transitions']:
            if t['verdict'] == 'flaky':
                print(f"    FLAKY: {t['kind']} between {t['from']['run_id']} and {t['to']['run_id']} with the same "
                      "product fingerprint and test hash")
            else:
                print(f"    change: {t['kind']} between {t['from']['run_id']} and {t['to']['run_id']}; "
                      f"{', '.join(t['changed'])} changed")
        for g in flow['flaky_groups']:
            print(f"    mixed outcomes on product={short(g['product_sha256'])} test={short(g['test_sha256'])}: "
                  f"{g['passes']} pass, {g['fails']} fail")
        for bad in flow['invalid_receipts']:
            print(f"    INVALID, not counted: {bad['path']}: {'; '.join(bad['problems'])}")
        if flow['ledger_only_receipts']:
            print(f"    {flow['ledger_only_receipts']} receipt(s) known only from {LEDGER}")
    for bad in report['unattributed_invalid_receipts']:
        print(f"INVALID, not counted (flow unknown): {bad['path']}: {'; '.join(bad['problems'])}")
    notes(report)


def notes(report):
    for p in report['ledger_problems']:
        print(f"ledger line {p['line']} ignored: {p['problem']}")
    for key in report['ledger_conflicts']:
        print(f'ledger disagrees with the receipt on disk (the receipt is used): {key}')


GATE_HEADLINE = {'came_back': 'came back (readiness gate)',
                 'test_changed': 'regression test changed and not approved by a person (readiness gate)'}


def print_bugs(report):
    """Text output. Where the readiness gate has a finding for a bug, the headline says it first, and the
    receipts' own reading follows as such, so the first line never says less than the exit code."""
    for bug in report['bugs']:
        fixed = bug['fixed_in']
        gate = GATE_HEADLINE.get(bug.get('gate_verdict'))
        text = f"{gate}; the receipts alone read: {bug['text']}" if gate else bug['text']
        print(f"{bug['id']}: {text}  [status {bug['status']}, fixed_in run={fixed['run'] or '-'} commit={short(fixed['commit'])}]")
        if bug.get('note'):
            print(f"  {bug['note']}")
        for flow_id, r in bug['flows'].items():
            print(f"  {flow_id}: {'receipts alone: ' if gate else ''}{BUG_TEXT[r['verdict']]}")
            for label, key in (('failing before fix', 'failing_before_fix'), ('passing after fix', 'passing_after_fix'),
                               ('failing after that pass', 'failing_after_pass'),
                               ('also failing on the fixed product', 'failing_on_fixed_product')):
                if key in r:
                    x = r[key]
                    extra = '  (same product fingerprint as the pass: may be flakiness)' if x.get('same_fingerprint_as_pass') else ''
                    print(f"    {label}: {x['run_id']} {x['recorded_at']} product={short(x['product_sha256'])} {x['evidence_source']}{extra}")
            if r.get('uses_ledger_only_facts'):
                print(f'    some of these facts come from {LEDGER} only')
            rt, gated = r['regression_test'], r.get('gate_regression_test')
            # The gate's finding replaces a receipts' test line that would contradict it (docs/history.md).
            if not gated or gated['approved_by'] or rt['status'] in TEST_CHANGED:
                print(f"    {REGRESSION_TEXT[rt['status']]}" + (f" ({rt['test_file']})" if rt['test_file'] else ''))
            if gated:
                print(f"    readiness gate: {regression_note(gated)}")
        if bug.get('came_back'):
            print(f"  readiness gate: {bug['came_back']}")
            print(f"  {report['gate']['way_out'][bug['id']]}")
        elif bug.get('fixed_again'):
            print("  readiness gate: it came back and was fixed again (a later pass on the current product)")
    for s in report['not_assessable']:
        print(f"{s['id']}: not assessed; missing {'; '.join(s['missing'])}")
    for c in report['gate']['regression_tests_changed']:
        if not c['bug']:
            print(f"{c['flow']}: {regression_note(c)}")
    if report['invalid_receipts']:
        print(f"{report['invalid_receipts']} receipt(s) failed validation and were not counted (see `flows`)")
    notes(report)


def main(argv=None):
    parser = Parser(description='Per-flow stability history and bug-fix verification from receipts.')
    parser.add_argument('--project', default='.', help='project root containing .clickthrough/')
    subs = parser.add_subparsers(dest='command', required=True, parser_class=Parser)
    flows = subs.add_parser('flows', help='receipt history and stability per flow')
    flows.add_argument('--flow', help='only this flow id')
    bugs = subs.add_parser('bugs', help='was each recorded fix verified by a fail then a pass on a changed product?')
    snap = subs.add_parser('snapshot', help=f'append receipt facts to {LEDGER} so they survive ct-prune')
    for sub in (flows, bugs, snap):
        sub.add_argument('--json', action='store_true')
    for sub in (flows, bugs):
        sub.add_argument('--fail-on', default='', help='comma list of regressed, flaky, unverified_fix, test_changed: '
                         'exit 3 when present (flaky is checked by `flows`, the others by `bugs`)')
    args = parser.parse_args(argv)
    root = Path(args.project).resolve()
    try:
        wanted = [w for w in getattr(args, 'fail_on', '').split(',') if w]
        unknown = [w for w in wanted if w not in FAIL_ON]
        if unknown:
            raise Invalid(f"--fail-on accepts {', '.join(FAIL_ON)}; got {', '.join(unknown)}")
        clickthrough = root / '.clickthrough'
        if not clickthrough.is_dir() or clickthrough.is_symlink():
            raise Invalid('.clickthrough/ not found (or is a symlink) under the project')
        if args.command == 'snapshot':
            report = snapshot(root)
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                print(f"{LEDGER}: appended {report['appended']}, already present {report['already_in_ledger']}, "
                      f"invalid receipts skipped {report['invalid_receipts_skipped']}")
                for key in report['conflicts_not_overwritten']:
                    print(f'ledger differs from the receipt on disk and was not overwritten: {key}')
                for p in report['ledger_problems']:
                    print(f"ledger line {p['line']} ignored: {p['problem']}")
            return 0
        present = []
        if args.command == 'flows':
            report = flows_report(root, args.flow)
            if 'flaky' in wanted:
                present = [f['flow_id'] for f in report['flows'] if f['stability']['label'] == 'flaky']
            printer = print_flows
        else:
            report = bugs_report(root)
            fixed = [b for b in report['bugs'] if b['status'] == 'fixed']
            by_condition = {
                # What the readiness gate counts as come back (fixed again excluded), not assess_flow_fix alone.
                'regressed': sorted(report['gate']['came_back']),
                'unverified_fix': [b['id'] for b in fixed if b['verdict'] != 'fix_verified']
                + [s['id'] for s in report['not_assessable'] if s['status'] == 'fixed'],
                'test_changed': [b['id'] for b in fixed if b['regression_test_changed']]
                + [c['flow'] for c in report['gate']['regression_tests_changed'] if not c['bug'] and not c['approved_by']]}
            conditions = {name: by_condition[name] for name in wanted if name in by_condition}
            for ids in conditions.values():
                present.extend(i for i in ids if i not in present)
            report['fail_on_conditions'] = conditions
            printer = print_bugs
        report['fail_on'] = {'requested': wanted, 'present': present}
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            printer(report)
            if present:
                for name, ids in report.get('fail_on_conditions', {}).items():
                    if ids:
                        print(f"--fail-on {name}: {', '.join(map(str, ids))}")
                if args.command == 'flows':
                    print(f"--fail-on: present in {', '.join(map(str, present))}")
        return 3 if present else 0
    except (Invalid, OSError) as exc:
        print(f'ct-history: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
