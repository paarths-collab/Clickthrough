#!/usr/bin/env python3
"""Local, deterministic benchmark of two Clickthrough revisions (A, B): no model call, nothing paid.

  bench-revisions.py --a <commit> --b <commit> --out results.json [--runs 5] [--scale 200,1000,5000,10000]
                     [--fixture NAME=PATH ...]

For SPEC v2.2 scenarios 1-6 and 10-14 it measures, on sample-app, sample-app-hard and generated large apps, what
an agent would have to READ to answer each scenario's question with each revision's own tools (the "context
pack"), the mechanical time of those tools, and the accuracy that can be checked without a model:

- Context pack, A: the smallest set of existing outputs and files that answers the question with A's tools
  (inventory output, ct-affected output, flows.yaml entries, ct-history output). B: the graph answers it would
  call (`ct-graph.py ask ...`), plus, where B still needs them, the same files. Both add the session overhead an
  agent pays once: the MCP tools/list of the installed server and the skill the scenario loads. Sizes are bytes;
  tokens are ESTIMATES (characters / 4; no tokenizer is installed). They are not provider usage: that needs the
  live cohorts of run-cohort.py --revisions.
- Affected flows: precision and recall of A's ct-affected and B's graph impact against the flows whose behaviour
  each change set changes (hand-mapped from experiment/answer-key/change-sets.md probes). A smaller list that
  misses a flow is worse, not better.
- The gate: ct-check.py of A and of B give the same verdict on every fixture, and a tampered graph changes nothing.
- Corrupted graph: missing, cut short, garbage, unknown schema, a forged proof, a stale product: B recovers.
- Scale: inventory (A) and graph build, update, query, peak memory and disk (B) for each --scale route count.
- Isolation of B's parts, where mechanical: incremental reuse, compact answers (detail 1 vs 4), diagnosis and
  memory answers vs the files they replace.

Timing: time.monotonic around a fresh child process (interpreter start-up included); peak RSS from os.wait4;
--runs repetitions with p50/p95. Fixtures given with --fixture (projects with receipts) are copied, never changed.

Not installed into projects; it is a tool for evaluating the pack itself.
"""
import argparse
import importlib.util
import io
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

HERE = Path(__file__).resolve().parent
PACK = HERE.parent
ENV = {k: v for k, v in os.environ.items()
       if k not in ('NODE_OPTIONS', 'NODE_PATH', 'JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS') and not k.startswith('GIT_')}
ENV.update(GIT_AUTHOR_NAME='Bench', GIT_AUTHOR_EMAIL='bench@example.com', GIT_COMMITTER_NAME='Bench',
           GIT_COMMITTER_EMAIL='bench@example.com', GIT_AUTHOR_DATE='2026-01-01T00:00:00Z',
           GIT_COMMITTER_DATE='2026-01-01T00:00:00Z', CT_LOADED='1')
REGISTRIES = {'sample-app': HERE / 'results/tasklet-treatment-1/flows.yaml',
              'sample-app-hard': HERE / 'results/helpline-treatment-1/flows.yaml'}
# Flows whose expected behaviour each change set changes, mapped by hand from the answer key's probes
# (experiment/answer-key/change-sets.md). An estimate of ground truth at flow level; see BENCHMARKS.md.
MUST = {
    'reply-email-setting': {'F034', 'F035', 'F040', 'F043', 'F059'},
    'autoclose-last-activity': {'F047', 'F048', 'F027', 'F068', 'F003', 'F020', 'F030'},
    'invite-expiry': {'F052', 'F053', 'F056'},
    'ticket-lookup-helper': set(),
    'signup-form-tidy': {'F001', 'F002', 'F014', 'F018'},
    'ticket-messages-helper': set(),
    'email-check-and-indexes': set(),
    'search-ignores-case': {'F031'},
}
# For graph impact: the answer key's dev sets, plus the two that stage-3 tuning looked at.
GRAPH_DEV = {'invite-expiry', 'email-check-and-indexes', 'reply-email-setting', 'autoclose-last-activity'}
SCENARIO_SKILL = {1: 'ct-discover', 2: 'ct-discover', 3: 'ct-run', 4: 'ct-run', 5: 'ct-discover', 6: 'ct-discover',
                  10: 'ct-fix', 11: 'ct-run', 12: 'ct-ready-check', 13: 'ct-discover'}


def est(n):
    return -(-n // 4)


def pct(values, q):
    values = sorted(values)
    if not values:
        return None
    k = (len(values) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def summary(values):
    return {'n': len(values), 'p50_s': round(pct(values, .5), 4), 'p95_s': round(pct(values, .95), 4),
            'min_s': round(min(values), 4), 'max_s': round(max(values), 4)}


def timed(cmd, cwd):
    """(seconds, peak RSS KiB, stdout bytes, exit code) of one fresh child process."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        start = time.monotonic()
        proc = subprocess.Popen([str(c) for c in cmd], cwd=cwd, stdout=out, stderr=err, env=ENV)
        _, status, usage = os.wait4(proc.pid, 0)
        elapsed = time.monotonic() - start
        out.seek(0)
        return elapsed, usage.ru_maxrss, out.read(), os.waitstatus_to_exitcode(status)


def repeat(cmd, cwd, runs, before=None):
    rows = []
    for _ in range(runs):
        if before:
            before()
        rows.append(timed(cmd, cwd))
    return {'time': summary([r[0] for r in rows]), 'peak_rss_kib': max(r[1] for r in rows),
            'bytes': len(rows[-1][2]), 'exit': rows[-1][3]}, rows[-1][2]


def git(cwd, *args, check=True):
    return subprocess.run(['git', '-C', str(cwd), '-c', 'commit.gpgsign=false', *args], capture_output=True,
                          env=ENV, check=check, text=True)


def export(revision, folder):
    sha = git(PACK, 'rev-parse', '--verify', revision + '^{commit}').stdout.strip()
    data = subprocess.run(['git', '-C', str(PACK), 'archive', '--format=tar', sha], capture_output=True,
                          check=True).stdout
    folder.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        try:
            archive.extractall(folder, filter='data')
        except TypeError:
            archive.extractall(folder)
    return sha


def load_large():
    spec = importlib.util.spec_from_file_location('large_fixture', HERE / 'large-fixture.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def workspace(pack, app, folder, routes=None, registry=True):
    """A product copy (or a generated app), committed, with `pack` installed and the experiment registry."""
    root = folder / app
    if routes:
        load_large().generate(root, routes)
    else:
        shutil.copytree(PACK / app, root, ignore=shutil.ignore_patterns('node_modules', '*.db*'))
    git(root, 'init', '-q')
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '-m', 'product')
    out = subprocess.run(['bash', str(pack / 'install.sh'), 'claude', str(root), '--with-mcp'], capture_output=True,
                         env=ENV, text=True)
    if out.returncode:
        raise SystemExit('install failed: ' + out.stderr[-1500:])
    if registry and app in REGISTRIES:
        shutil.copy(REGISTRIES[app], root / '.clickthrough/flows.yaml')
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '-m', 'install and registry')
    git(root, 'tag', '-f', 'base')
    return root


def py(root, script, *args):
    return [sys.executable, root / '.clickthrough/bin' / script, *args]


def ask(root, capability, *args, read_only=True):
    return py(root, 'ct-graph.py', '--project', root, 'ask', capability, *args, *(['--read-only'] if read_only else []))


def size_of(data):
    n = len(data if isinstance(data, bytes) else data.encode())
    return {'bytes': n, 'tokens_est': est(n)}


def pack_of(items, overhead):
    """A context pack: what is read, its size, the number of calls, plus the session overhead."""
    total = sum(i['bytes'] for i in items)
    return {'items': items, 'calls': len(items), 'bytes': total, 'tokens_est': est(total),
            'with_overhead_tokens_est': est(total + overhead['bytes']), 'overhead_tokens_est': overhead['tokens_est']}


def tools_list(root):
    msgs = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
        'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'bench', 'version': '0'}}},
            {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}]
    out = subprocess.run([sys.executable, str(root / '.clickthrough/bin/ct-mcp.py'), '--project', str(root)],
                         input=''.join(json.dumps(m) + '\n' for m in msgs), capture_output=True, text=True, env=ENV,
                         cwd=root, timeout=60)
    for line in out.stdout.splitlines():
        msg = json.loads(line)
        if msg.get('id') == 2:
            text = json.dumps(msg['result'], separators=(',', ':'))
            return dict(size_of(text), tools=len(msg['result']['tools']))
    raise SystemExit('tools/list failed: ' + out.stderr[-500:])


def overhead(root, scenario):
    tl = tools_list(root)
    skill = root / '.claude/skills' / SCENARIO_SKILL[scenario] / 'SKILL.md'
    n = tl['bytes'] + skill.stat().st_size
    return {'bytes': n, 'tokens_est': est(n), 'tools_list_bytes': tl['bytes'], 'skill': SCENARIO_SKILL[scenario],
            'skill_bytes': skill.stat().st_size}


def flows_entries(root, ids):
    """The flows.yaml text of these flows only (what an agent reads to say why each one is affected)."""
    import yaml
    data = yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())
    chosen = [f for f in data.get('flows', []) if f.get('id') in set(ids)]
    return yaml.safe_dump(chosen, sort_keys=False) if chosen else ''


def prf(selected, must, total):
    hit = len(selected & must)
    return {'selected': len(selected), 'must': len(must), 'missed': sorted(must - selected),
            'unnecessary': len(selected - must), 'of_flows': total,
            'precision': round(hit / len(selected), 3) if selected and must else None,
            'recall': round(hit / len(must), 3) if must else None}


def change_patch(name):
    for folder in (HERE / 'change-sets', HERE / 'scenario-changes'):
        if (folder / (name + '.patch')).is_file():
            return folder / (name + '.patch')
    raise SystemExit('no change ' + name)


def strip_fresh(answer):
    data = json.loads(answer)
    data.pop('fresh', None)
    data.pop('etag', None)
    data.get('answer', {}).pop('fresh', None) if isinstance(data.get('answer'), dict) else None
    return data


# ---------------------------------------------------------------------------------------------- scenarios


def discovery(roots, runs, results, app):
    """S1 first discovery and S2 repeat with no change."""
    a, b = roots['A'], roots['B']
    inv_a, out_a = repeat(py(a, 'ct-inventory.py', '--json'), a, runs)
    inv_b, out_b = repeat(py(b, 'ct-inventory.py', '--json'), b, runs)
    graph_dir = b / '.clickthrough/graph'
    cold, _ = repeat(py(b, 'ct-graph.py', '--project', b, 'build'), b, runs,
                     before=lambda: shutil.rmtree(graph_dir, ignore_errors=True))
    warm, warm_out = repeat(py(b, 'ct-graph.py', '--project', b, 'build'), b, runs)
    full_out = timed(py(b, 'ct-graph.py', '--project', b, 'build', '--full'), b)[2]
    overview = timed(ask(b, 'overview', '--detail', '2'), b)[2]
    changes = timed(ask(b, 'changes'), b)[2]
    registry = (a / '.clickthrough/flows.yaml').read_bytes()
    warm_stats = json.loads(warm_out)['stats']
    results['S1'][app] = {
        'A_tools': {'inventory': inv_a}, 'B_tools': {'inventory': inv_b, 'graph_build_cold': cold},
        'A': pack_of([dict(size_of(out_a), what='ct-inventory.py --json output')], overhead(a, 1)),
        # ct-discover asks the graph only when a registry already exists (re-discovery): on a first discovery
        # the agent reads what A reads. The overview is kept as a variant (what stage 7 charged B with).
        'B': pack_of([dict(size_of(out_b), what='ct-inventory.py --json output')], overhead(b, 1)),
        'B_with_overview': pack_of([dict(size_of(out_b), what='ct-inventory.py --json output'),
                                    dict(size_of(overview), what='ask overview --detail 2')], overhead(b, 1)),
        'mechanical_s_p50': {'A': inv_a['time']['p50_s'],
                             'B': round(inv_b['time']['p50_s'] + cold['time']['p50_s'], 4)},
        'note': 'B reads the inventory as A does (the ct-discover skill asks the graph only on re-discovery); the '
                'cold graph build is charged to B in time even though the first answer would build it later. '
                'B_with_overview is the stage-7 method (an overview read on top). First discovery is never a '
                'saving for B.'}
    log = git(a, 'log', '-3', '--stat').stdout + git(a, 'status', '--short').stdout
    results['S2'][app] = {
        'A': pack_of([dict(size_of(log), what='git log -3 --stat and git status (nothing changed since the '
                                             'discovery commit)')], overhead(a, 2)),
        'A_rescan': pack_of([dict(size_of(out_a), what='ct-inventory.py --json output, again'),
                             dict(size_of(registry), what='flows.yaml, to compare')], overhead(a, 2)),
        'B': pack_of([dict(size_of(warm_out), what='ct-graph.py build output (stats)'),
                      dict(size_of(changes), what='ask changes')], overhead(b, 2)),
        'B_tools': {'graph_build_unchanged': warm, 'files_reanalysed': warm_stats['files_analyzed'],
                    'files_reused': warm_stats['files_reused']},
        'mechanical_s_p50': {'A': inv_a['time']['p50_s'], 'B': warm['time']['p50_s']},
        'note': 'A is the cheapest honest way with A: Git shows no change since the commit discovery was made '
                'at. A_rescan is the upper bound: run the inventory again and compare with flows.yaml.',
        'B_full_equals_incremental': json.loads(full_out)['content_sha256'] == json.loads(warm_out)['content_sha256']}


def change_sets(roots, runs, results):
    """S3/S4 affected flows for every change set (sample-app-hard), with precision and recall; S5/S6 updates."""
    import yaml
    a, b = roots['A'], roots['B']
    total = len(yaml.safe_load((a / '.clickthrough/flows.yaml').read_text())['flows'])
    timed(py(b, 'ct-graph.py', '--project', b, 'build'), b)
    rows = {}
    names = sorted(MUST) + ['new-feature-feedback', 'rename-contact-page']
    for name in names:
        patch = change_patch(name)
        for root in (a, b):
            git(root, 'apply', str(patch))
        try:
            aff, aff_out = repeat(py(a, 'ct-affected.py', '--base', 'base', '--project', a, '--json'), a, runs)
            first = timed(ask(b, 'impact', '--base', 'base', read_only=False), b)  # B's update, then the answer
            imp, imp_out = repeat(ask(b, 'impact', '--base', 'base'), b, runs)
            cli = json.loads(timed(py(b, 'ct-graph.py', '--project', b, 'impact', '--base', 'base'), b)[2])
            diff = git(a, 'diff', 'base').stdout
            a_json = json.loads(aff_out)
            a_sel = set(total_flows(a) if a_json.get('run_all') else a_json.get('flows_to_run') or [])
            b_sel = set(total_flows(b) if cli.get('run_all') else cli.get('flows_to_run') or [])
            row = {
                'A_ct_affected': dict(aff, run_all=a_json.get('run_all'), flows=len(a_sel)),
                'B_ask_impact': dict(imp, run_all=cli.get('run_all'), flows=len(b_sel),
                                     update_and_answer_s=round(first[0], 4)),
                'A': pack_of([dict(size_of(diff), what='git diff base (both conditions read it)'),
                              dict(size_of(aff_out), what='ct-affected --json output'),
                              dict(size_of('' if a_json.get('run_all') else flows_entries(a, a_sel)),
                                   what='flows.yaml entries of the selected flows (none when run_all)')],
                             overhead(a, 3)),
                'B': pack_of([dict(size_of(diff), what='git diff base (both conditions read it)'),
                              dict(size_of(imp_out), what='ask impact (detail 1)')], overhead(b, 3)),
                'B_superset_of_A': a_sel <= b_sel,
            }
            if name in MUST:
                row['split'] = 'dev' if name in GRAPH_DEV else 'held-out'
                row['A_accuracy'] = prf(a_sel, MUST[name], total)
                row['B_accuracy'] = prf(b_sel, MUST[name], total)
            else:
                changes = timed(ask(b, 'changes', '--detail', '2'), b)[2]
                inv = timed(py(a, 'ct-inventory.py', '--json'), a)[2]
                full_registry = (a / '.clickthrough/flows.yaml').read_bytes()
                graph = json.loads((b / '.clickthrough/graph/graph.json').read_text())
                ids = {n['id'] for n in graph['nodes']}
                if name == 'new-feature-feedback':
                    row['B_found'] = {'api:POST /api/feedback': 'api:POST /api/feedback' in ids,
                                      'screen:/feedback.html': 'screen:/feedback.html' in ids}
                else:
                    row['B_removed'] = {'api:POST /api/contact': 'api:POST /api/contact' not in ids,
                                        'screen:/contact.html': 'screen:/contact.html' not in ids,
                                        'api:POST /api/help-requests added': 'api:POST /api/help-requests' in ids}
                    flagged = cli.get('missing_in_code') or {}
                    warn = [w for w in json.loads(changes).get('warnings', []) if w.startswith('missing in code')]
                    row['B_missing_in_code'] = {'flagged': flagged, 'warned_in_answers': bool(warn),
                                                'flows_selected': all(set(v) <= b_sel for v in flagged.values())}
                row['A'] = pack_of([dict(size_of(diff), what='git diff base (both conditions read it)'),
                                    dict(size_of(aff_out), what='ct-affected --json output'),
                                    dict(size_of('' if a_json.get('run_all') else flows_entries(a, a_sel)),
                                         what='flows.yaml entries of the selected flows')], overhead(a, 5))
                row['A_rescan'] = pack_of([dict(size_of(diff), what='git diff base'),
                                           dict(size_of(inv), what='ct-inventory.py --json output, again'),
                                           dict(size_of(full_registry), what='flows.yaml, whole')], overhead(a, 5))
                row['B'] = pack_of([dict(size_of(diff), what='git diff base (both conditions read it)'),
                                    dict(size_of(changes), what='ask changes --detail 2'),
                                    dict(size_of(imp_out), what='ask impact (detail 1)')], overhead(b, 5))
                full = json.loads(timed(py(b, 'ct-graph.py', '--project', b, 'build', '--full'), b)[2])
                inc = json.loads(timed(py(b, 'ct-graph.py', '--project', b, 'build'), b)[2])
                row['B_full_equals_incremental'] = full['content_sha256'] == inc['content_sha256']
            rows[name] = row
        finally:
            for root in (a, b):
                git(root, 'checkout', '--', '.')
                git(root, 'clean', '-fdq', '--', '.', ':!.clickthrough')
            timed(py(b, 'ct-graph.py', '--project', b, 'build'), b)
    results['change_sets'] = rows


def total_flows(root):
    import yaml
    return [f['id'] for f in yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())['flows']]


def fixture_scenarios(packs, fixtures, runs, results, tmp):
    """S10 regression, S11 roles, S12 corrupted graph, diagnosis and the gate, on fixtures with receipts."""
    gate = {}
    for name, src in fixtures.items():
        root = tmp / ('fx-' + name)
        shutil.copytree(src, root, symlinks=True)
        # B's pack is installed again over the copy (fixtures can predate it); A's tools run from A's pack
        # export against the same files.
        out = subprocess.run(['bash', str(packs['B'] / 'install.sh'), 'both', str(root)], capture_output=True,
                             env=ENV, text=True)
        if out.returncode:
            raise SystemExit('install failed: ' + out.stderr[-1500:])
        verdicts = gate_compare(packs, root)
        gate[name] = verdicts
        timed(py(root, 'ct-graph.py', '--project', root, 'build', '--full'), root)
        if name == 'checkout-s5':
            results['diagnosis'] = diagnosis(root, packs, runs)
            results['S10'] = regression(root, packs, runs)
        if name == 'sample-app-hard-receipts':
            results['S12'] = corruption(root, runs)
            results['S11'] = roles(root)
            results['S9_like_resume'] = resume(root, packs, runs)
    results.setdefault('gate', {}).update(gate)


def diagnosis(root, packs, runs):
    expected = {'F4': 'product_failure', 'F7': 'product_failure', 'F5': 'authentication', 'F6': 'network_failure',
                'F8': 'environment_failure', 'F9': 'flaky', 'F10': 'product_failure', 'F11': 'unknown',
                'F12': 'incorrect_expectation', 'F13': 'missing_prerequisite', 'F14': 'environment_failure'}
    data = json.loads(timed(ask(root, 'diagnose', '--detail', '2', '--limit', '50'), root)[2])
    got = {}
    for group in data['answer']['groups']:
        for fid in group['flows']:
            got[fid] = group['class']
    one, one_out = repeat(ask(root, 'diagnose', '--target', 'F4', '--detail', '2'), root, runs)
    a_items = [dict(size_of(timed([sys.executable, packs['A'] / 'scripts/ct-history.py', '--project', root, 'flows',
                                   '--flow', 'F4', '--json'], root)[2]), what='ct-history flows --flow F4 --json')]
    import yaml
    flow = next(f for f in yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())['flows'] if f['id'] == 'F4')
    last = flow.get('last_run') or {}
    for rel in [last.get('result')] + list(last.get('evidence') or []):
        if rel and (root / rel).is_file():
            a_items.append(dict(size_of((root / rel).read_bytes()), what='receipt file ' + Path(rel).name))
    correct = sum(1 for fid, cls in expected.items() if got.get(fid) == cls)
    owner = data['answer']['groups'][0] if data['answer']['groups'] else {}
    return {'fixture': 'checkout-s5 (stage-5 fixture: 11 failing flows; DEV: the classes were designed with it)',
            'B_class_correct': correct, 'of': len(expected), 'B_classes': got,
            'B_owner_example_F4': {'cause_at': owner.get('cause_at'), 'class': owner.get('class'),
                                   'confirmed': owner.get('confirmed'), 'flows': owner.get('flows')},
            'A': 'no mechanical diagnosis in A: the agent reads receipts, captures and history (pack below)',
            'A_pack_F4': pack_of(a_items, {'bytes': 0, 'tokens_est': 0}),
            'B_pack_F4': pack_of([dict(size_of(one_out), what='ask diagnose --target F4 --detail 2')],
                                 {'bytes': 0, 'tokens_est': 0}),
            'B_latency': one['time']}


def regression(root, packs, runs):
    hist, hist_out = repeat([sys.executable, packs['A'] / 'scripts/ct-history.py', '--project', root, 'flows'],
                            root, runs)
    diag, diag_out = repeat(ask(root, 'diagnose'), root, runs)
    bugs = (root / '.clickthrough/bugs.yaml').read_bytes()
    answer = json.loads(diag_out)
    notes = ' '.join(h for g in answer['answer']['groups'] for h in g.get('history', []))
    return {'question': 'has anything that passed before regressed? (F10 did, after bug B002 was marked fixed)',
            'A': pack_of([dict(size_of(hist_out), what='ct-history flows (text, all flows)'),
                          dict(size_of(bugs), what='bugs.yaml')], overhead(root, 10)),
            'B': pack_of([dict(size_of(diag_out), what='ask diagnose (detail 1, all failures)')], overhead(root, 10)),
            'A_tools': hist['time'], 'B_tools': diag['time'],
            'A_shows_F10_pass_to_fail': 'F10' in hist_out.decode() and 'pass_to_fail' in hist_out.decode(),
            'B_says_F10_regressed': 'F10 regressed' in notes}


def gate_fixtures(packs, tmp):
    """Projects the gate can call READY: ready, failing with a known bug, no receipt, and stale after a change.
    A's and B's ct-check.py must agree on each, and a graph forged to claim every relationship verified changes
    nothing."""
    spec = importlib.util.spec_from_file_location('ci_fixture', PACK / 'tests/ci_fixture.py')
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    out = {}
    for name in ('ready', 'not_ready_known_bug', 'no_receipt', 'stale_after_change'):
        root = tmp / ('gate-' + name)
        root.mkdir()
        git(root, 'init', '-q')
        fixture.make_project(root, 'broken' if name == 'not_ready_known_bug' else 'correct',
                             known_bug=name == 'not_ready_known_bug')
        git(root, 'add', '-A')
        git(root, 'commit', '-qm', 'project')
        if name != 'no_receipt':
            fixture.record_local_pass(root) if name != 'not_ready_known_bug' else record_fail(fixture, root)
        if name == 'stale_after_change':
            (root / 'value.txt').write_text('correct\n')
        out[name] = gate_compare(packs, root)
    return out


def record_fail(fixture, root):
    run = fixture.call(root, sys.executable, str(PACK / 'scripts/ct-new-run.py'), '--project', str(root), '--mode',
                       'recheck', '--harness', 'fixture')
    run_id = Path(run.stdout.strip().splitlines()[-1]).name
    fixture.call(root, sys.executable, str(PACK / 'scripts/ct.py'), '--project', str(root), 'run', '--flow', 'F1',
                 '--run-id', run_id, '--target', 'local', '--environment', 'fixture local', '--update', '--',
                 sys.executable, 'clickthrough-tests/F1.py')


def gate_compare(packs, root):
    verdicts = {}
    for label, pack in packs.items():
        out = timed([sys.executable, pack / 'scripts/ct-check.py', '--json'], root)
        data = json.loads(out[2])
        verdicts[label] = {'exit': out[3], 'verdict': data.get('verdict'), 'errors': len(data.get('errors', []))}
    timed([sys.executable, packs['B'] / 'scripts/ct-graph.py', '--project', root, 'build'], root)
    graph_file = root / '.clickthrough/graph/graph.json'
    if graph_file.is_file():
        graph = json.loads(graph_file.read_text())
        for edge in graph['edges']:
            edge['verification']['status'] = 'verified'
        graph_file.write_text(json.dumps(graph))
    out = timed([sys.executable, packs['B'] / 'scripts/ct-check.py', '--json'], root)
    data = json.loads(out[2])
    verdicts['B_with_forged_graph'] = {'exit': out[3], 'verdict': data.get('verdict'),
                                       'errors': len(data.get('errors', []))}
    verdicts['identical'] = verdicts['A'] == verdicts['B'] == verdicts['B_with_forged_graph']
    return verdicts


def corruption(root, runs):
    graph_file = root / '.clickthrough/graph/graph.json'
    timed(py(root, 'ct-graph.py', '--project', root, 'build', '--full'), root)
    clean = graph_file.read_bytes()
    reference = strip_fresh(timed(ask(root, 'overview'), root)[2])
    server = next(p for p in (root / 'server.js', root / 'app.js') if p.exists())

    def missing():
        graph_file.unlink()

    def cut():
        graph_file.write_bytes(clean[:len(clean) // 2])

    def garbage():
        graph_file.write_bytes(b'\x00not json' * 100)

    def schema():
        data = json.loads(clean)
        data['schema'] = 999
        graph_file.write_text(json.dumps(data))

    def forged():
        data = json.loads(clean)
        for node in data['nodes']:
            if node.get('type') == 'flow':
                node.setdefault('attrs', {})['status'] = 'verified'
        for edge in data['edges']:
            edge['verification']['status'] = 'verified'
        graph_file.write_text(json.dumps(data))

    modes = {'missing': missing, 'partially_written': cut, 'garbage': garbage, 'incompatible_schema': schema,
             'forged_proof': forged}
    out = {}
    for mode, damage in modes.items():
        times, same, answered = [], True, True
        for _ in range(runs):
            graph_file.write_bytes(clean)
            damage()
            elapsed, _, data, code = timed(ask(root, 'overview'), root)
            times.append(elapsed)
            answered = answered and code == 0
            try:
                same = same and strip_fresh(data)['answer'] == reference['answer']
            except (ValueError, KeyError):
                same = False
        out[mode] = {'answered': answered, 'answer_equals_clean_build': same, 'time': summary(times)}
    graph_file.write_bytes(clean)
    text = server.read_text()
    server.write_text(text + '\n// stale\n')
    stale = strip_fresh(timed(ask(root, 'overview'), root)[2])
    server.write_text(text)
    out['stale_product'] = {'answered': True, 'proof': stale['answer'].get('proof'),
                            'proof_before_change': reference['answer'].get('proof'),
                            'note': 'a product change makes every receipt stale: no verified flow survives'}
    timed(py(root, 'ct-graph.py', '--project', root, 'build'), root)
    return out


def roles(root):
    import yaml
    data = yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())
    personas = yaml.safe_dump(data.get('personas', []), sort_keys=False)
    reply = [f for f in data.get('flows', []) if 'repl' in str(f.get('title', '')).lower()]
    api = timed(ask(root, 'api', '--target', 'POST /api/tickets/:id/messages', '--detail', '2'), root)[2]
    return {'question': 'what can each role do with ticket replies?',
            'A': pack_of([dict(size_of(personas), what='flows.yaml personas'),
                          dict(size_of(yaml.safe_dump(reply, sort_keys=False)), what='flows.yaml reply flows')],
                         overhead(root, 11)),
            'B': pack_of([dict(size_of(personas), what='flows.yaml personas'),
                          dict(size_of(api), what='ask api --target POST /api/tickets/:id/messages --detail 2 '
                                                  '(context.by_role)')],
                         overhead(root, 11)),
            'B_by_role_roles': sorted((json.loads(api).get('context') or {}).get('by_role') or {}),
            'note': 'B reads the personas and the route answer, whose by_role groups the journeys reaching the route '
                    'per persona (statuses, expected refusals, verified count, starting auth state); it does not '
                    'read the reply flows\' text, so it knows which roles are exercised and how, not what each '
                    'step says. Coverage by role, not what the code permits.'}


def resume(root, packs, runs):
    res, res_out = repeat(ask(root, 'resume'), root, runs)
    hist = timed([sys.executable, packs['A'] / 'scripts/ct-history.py', '--project', root, 'flows'], root)[2]
    status = timed([sys.executable, packs['A'] / 'scripts/ct.py', 'status'], root)[2]
    return {'question': 'new session: what is known, changed, open, next?',
            'A': pack_of([dict(size_of(status), what='ct.py status'),
                          dict(size_of(hist), what='ct-history flows (text)')], {'bytes': 0, 'tokens_est': 0}),
            'B': pack_of([dict(size_of(res_out), what='ask resume')], {'bytes': 0, 'tokens_est': 0}),
            'B_tools': res['time']}


def scale(packs, sizes, runs, tmp):
    rows = {}
    for routes in sizes:
        folder = tmp / ('scale-%d' % routes)
        roots = {label: workspace(pack, 'large', folder / label, routes=routes, registry=False)
                 for label, pack in packs.items()}
        a, b = roots['A'], roots['B']
        n = runs if routes <= 5000 else max(3, runs // 2)
        inv_a, out_a = repeat(py(a, 'ct-inventory.py', '--json'), a, n)
        graph_dir = b / '.clickthrough/graph'
        cold, _ = repeat(py(b, 'ct-graph.py', '--project', b, 'build'), b, n,
                         before=lambda: shutil.rmtree(graph_dir, ignore_errors=True))
        warm, warm_out = repeat(py(b, 'ct-graph.py', '--project', b, 'build'), b, n)
        counter = [0]

        def bump():
            counter[0] += 1
            with open(b / 'src/routes0000.js', 'a') as handle:
                handle.write('// change %d\n' % counter[0])
        changed, changed_out = repeat(py(b, 'ct-graph.py', '--project', b, 'build'), b, n, before=bump)
        git(b, 'checkout', '--', 'src/routes0000.js')
        timed(py(b, 'ct-graph.py', '--project', b, 'build'), b)
        overview, overview_out = repeat(ask(b, 'overview'), b, n)
        impact, impact_out = repeat(ask(b, 'impact', '--file', 'src/routes0000.js'), b, n)
        disk = sum(p.stat().st_size for p in graph_dir.rglob('*') if p.is_file())
        stats = json.loads(warm_out)['stats']
        rows[routes] = {
            'A_inventory': dict(inv_a, tokens_est=est(len(out_a))),
            'B_build_cold': cold, 'B_build_unchanged': warm, 'B_build_one_file_changed': changed,
            'B_one_file_stats': {k: json.loads(changed_out)['stats'].get(k) for k in
                                 ('files_considered', 'files_analyzed', 'files_reused', 'edges_changed')},
            'B_ask_overview': dict(overview, tokens_est=est(len(overview_out))),
            'B_ask_impact_one_file': dict(impact, tokens_est=est(len(impact_out))),
            'B_graph_dir_bytes': disk, 'B_graph_json_bytes': (graph_dir / 'graph.json').stat().st_size,
            'nodes': stats['nodes'], 'edges': stats['edges'], 'runs': n}
        shutil.rmtree(folder, ignore_errors=True)
    return rows


def isolation(results):
    """B's parts, measured where they can be separated mechanically, from the measurements above."""
    hard = results['S2'].get('sample-app-hard', {})
    return {
        'incremental_only': {'what': 'graph build with nothing changed vs cold build (sample-app-hard)',
                             'cold_p50_s': results['S1']['sample-app-hard']['B_tools']['graph_build_cold']['time']['p50_s'],
                             'unchanged_p50_s': hard.get('B_tools', {}).get('graph_build_unchanged', {}).get('time',
                                                                                                         {}).get('p50_s')},
        'compact_queries': results.get('detail_levels'),
        'diagnosis': {'A_tokens_est': results['diagnosis']['A_pack_F4']['tokens_est'],
                      'B_tokens_est': results['diagnosis']['B_pack_F4']['tokens_est']} if 'diagnosis' in results else None,
        'memory': {'A_tokens_est': results['S9_like_resume']['A']['tokens_est'],
                   'B_tokens_est': results['S9_like_resume']['B']['tokens_est']} if 'S9_like_resume' in results else None,
        'note': 'each part is measured on its own question; the parts are not added up (SPEC 16)'}


def detail_levels(root):
    out = {}
    for capability in ('overview', 'impact', 'diagnose', 'resume'):
        out[capability] = {}
        for level in (1, 2, 3, 4):
            args = ['--detail', str(level)] + (['--file', 'server.js'] if capability == 'impact' else [])
            data = timed(ask(root, capability, *args), root)[2]
            out[capability]['L%d' % level] = size_of(data)['tokens_est']
    return out


def full_cycle(results):
    """S14 as the sum of its mechanical parts: discovery, a change, a diagnosis, a regression check, the gate."""
    parts = {'S1 discovery': results['S1']['sample-app-hard'],
             'S3 change (signup-form-tidy)': results['change_sets']['signup-form-tidy']}
    if 'diagnosis' in results:
        parts['diagnosis'] = {'A': results['diagnosis']['A_pack_F4'], 'B': results['diagnosis']['B_pack_F4']}
    if 'S10' in results:
        parts['S10 regression'] = results['S10']
    parts['S5 new feature'] = results['change_sets']['new-feature-feedback']
    a = sum(p['A']['tokens_est'] for p in parts.values())
    b = sum(p['B']['tokens_est'] for p in parts.values())
    return {'parts': list(parts), 'A_tokens_est': a, 'B_tokens_est': b,
            'note': 'composite estimate of what is read, not a measured cycle; the gate output is the same in both '
                    'and left out; overhead counted once per part'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--a', required=True)
    parser.add_argument('--b', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--runs', type=int, default=5)
    parser.add_argument('--scale', default='200,1000,5000,10000')
    parser.add_argument('--fixture', action='append', default=[], metavar='NAME=PATH',
                        help='a project with receipts (copied): checkout-s5, sample-app-receipts, '
                             'sample-app-hard-receipts')
    args = parser.parse_args(argv)
    for name in ('NODE_OPTIONS', 'NODE_PATH', 'JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS'):
        os.environ.pop(name, None)  # the gate refuses passes recorded with them set
    tmp = Path(tempfile.mkdtemp(prefix='ct-bench-revisions-'))
    try:
        packs = {'A': tmp / 'pack-a', 'B': tmp / 'pack-b'}
        shas = {'A': export(args.a, packs['A']), 'B': export(args.b, packs['B'])}
        results = {'revisions': shas, 'runs': args.runs,
                   'environment': {'python': platform.python_version(), 'platform': platform.platform(),
                                   'cpus': os.cpu_count()},
                   'token_method': 'ESTIMATE: characters/4 of what is read (no tokenizer installed); not provider '
                                   'usage', 'timing_method': 'time.monotonic around fresh child processes; p50/p95',
                   'S1': {}, 'S2': {}}
        for app in ('sample-app', 'sample-app-hard'):
            roots = {label: workspace(pack, app, tmp / ('%s-%s' % (app, label))) for label, pack in packs.items()}
            results.setdefault('session_overhead', {})[app] = {
                label: {'tools_list': tools_list(root),
                        'skills_bytes': sum(p.stat().st_size for p in (root / '.claude/skills').glob('*/SKILL.md'))}
                for label, root in roots.items()}
            discovery(roots, args.runs, results, app)
            results.setdefault('gate', {})[app + ' (registry, no receipts)'] = gate_compare(packs, roots['B'])
            if app == 'sample-app-hard':
                change_sets(roots, args.runs, results)
                results['detail_levels'] = detail_levels(roots['B'])
        results.setdefault('gate', {}).update(gate_fixtures(packs, tmp))
        fixtures = dict(item.split('=', 1) for item in args.fixture)
        if fixtures:
            fixture_scenarios(packs, {k: Path(v) for k, v in fixtures.items()}, args.runs, results, tmp)
        results['S13_scale'] = scale(packs, [int(x) for x in args.scale.split(',') if x], args.runs, tmp)
        results['isolation'] = isolation(results)
        results['S14_full_cycle'] = full_cycle(results)
        text = json.dumps(results, indent=1, sort_keys=True, default=str)
        Path(args.out).write_text(text.replace(str(tmp), '<tmp>') + '\n')
        print('bench-revisions: wrote %s' % args.out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
