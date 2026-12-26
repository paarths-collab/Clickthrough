#!/usr/bin/env python3
"""Run one benchmark cohort headless: baseline and skills runs, interleaved, through your adapter.

  run-cohort.py --runs 2 --runner '<command>' --max-run-usd 5 --budget-usd 20 --timeout 3600 --out DIR
  run-cohort.py --change-set reply-email-setting --prior-report <audit-1>/report.md \\
      --carry-from <audit-1 workspace> --runs 2 --runner '<command>' ... --out DIR

Every workspace is built first with make-workspace.py (skills first audits get
--install; repeat audits carry the first audit's workspace), each in its own
temporary folder outside DIR and outside this checkout. Then the runs go
baseline, skills, baseline, skills, ... Each run calls the runner command
with one JSON object on stdin:

  {prompt, workspace, condition, fresh_session, max_cost_usd, timeout_seconds}

and expects one JSON object on stdout:

  {answer, harness, model, tokens, cost_usd, session_log?}

The runner must start a new session in the workspace and enforce the cost cap
itself. No runner, model or credentials are chosen here. The cohort stops
before any further call when the budget cannot reserve --max-run-usd, and
after a call that fails, reports no cost, or reports a cost over the cap.

Per run, DIR/runs/<NN>-<condition>/ gets report.md, adapter.json, run.json,
manifest.json and, when the runner names a session log, run-cost.json.
DIR/rows-unscored.csv has one scorecard row per finished run with the scoring
columns blank; score each run with score-run.py. DIR/cohort.json says whether
the cohort is complete. Exit 0 complete, 1 stopped, 2 refused before any call.

Revision mode compares two Clickthrough revisions instead (SPEC v2.2 section 10):

  run-cohort.py --revisions afe28aa HEAD --plan minimal --runner '<command>' \\
      --max-run-usd 5 --budget-usd 400 --timeout 3600 --out DIR [--dry-run]
  run-cohort.py --revisions A B --scenario 3 --scenario 7 --pairs 3 ...

Both conditions get the same product, steps, prompts, caps and runner; each gets
the pack of its own revision, exported from Git (never the working tree) to a
folder outside the workspace and installed with --with-mcp, so each has the
Clickthrough MCP server of its revision and no other (the request names only
`clickthrough` in mcp_servers). Scenarios (experiment/revision-scenarios.json,
SPEC section 11) are lists of steps: fresh sessions, all charged to the run,
and mechanical setup (seed the registry, apply a change, corrupt the graph).
Whatever the treatment builds, its graph included, is built inside the charged
sessions. Pairs are interleaved and the order inside a pair alternates. The
budget must cover every session at --max-run-usd. --dry-run builds nothing, calls
nothing, and prints the plan with the projected maximum spend. Results go to
DIR/revisions.json and DIR/runs/; the baseline/skills scorecard is not touched.

Not installed into projects; it is a tool for evaluating the pack itself.
"""
import argparse
import csv
from datetime import datetime, timezone
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

HERE = Path(__file__).resolve().parent
SCORING = ('truth_total', 'found', 'missed', 'found_with_evidence', 'extra_real', 'false_alarms',
           'code_only_findings', 'flows_listed', 'flows_run', 'ran_the_product', 'receipts', 'gate_ran',
           'gate_not_run_reason', 'wrong_ready', 'verdict')


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BUILDER = load('make_workspace', HERE / 'make-workspace.py')


class Refused(Exception):
    pass


class Stop(Exception):
    def __init__(self, reason, cost=None):
        super().__init__(reason)
        self.cost = cost


def write_json(path, data):
    path = Path(path)
    temporary = path.with_name('.' + path.name + '.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    os.replace(temporary, path)


def usd(value):
    """An amount with the digits it needs (up to 12), so the sum shows why it does not fit."""
    return f'{value:.12g}'


def check_plan(args):
    """Everything that can be refused is refused here, before a workspace is built or a call is made."""
    if args.runs is None:
        raise Refused('--runs is required (or --revisions for revision mode)')
    if args.runs < 1:
        raise Refused('--runs must be at least 1')
    if not (args.max_run_usd > 0 and args.budget_usd > 0 and args.timeout > 0) or \
            not all(math.isfinite(v) for v in (args.max_run_usd, args.budget_usd, args.timeout)):
        raise Refused('--max-run-usd, --budget-usd and --timeout must be positive')
    needed = 2 * args.runs * args.max_run_usd
    if needed > args.budget_usd + 1e-9:
        # Refuse a cohort the budget cannot finish at the cap: a stop half way leaves unequal conditions.
        # Say the arithmetic and the numbers that would fit: the cap rounded down to the cent and the budget
        # rounded up to it, each checked against the same test, so neither suggestion is refused again.
        runs = 2 * args.runs
        fits = math.floor(args.budget_usd / runs * 100 + 1e-6) / 100
        while fits > 0 and runs * fits > args.budget_usd + 1e-9:
            fits = round(fits - 0.01, 2)
        enough = math.ceil(needed * 100 - 1e-6) / 100
        while runs * args.max_run_usd > enough + 1e-9:
            enough = round(enough + 0.01, 2)
        give = (f'Give --max-run-usd {usd(fits)} or less, or --budget-usd {usd(enough)} or more' if fits > 0 else
                f'The budget is under a cent per run; give --budget-usd {usd(enough)} or more')
        raise Refused(f'--budget-usd {usd(args.budget_usd)} cannot cover {runs} runs at --max-run-usd '
                      f'{usd(args.max_run_usd)}: {runs} runs x {usd(args.max_run_usd)} = {usd(needed)} is more '
                      f'than {usd(args.budget_usd)}. {give}')
    if not shlex.split(args.runner):
        raise Refused('--runner is empty')
    if os.path.lexists(args.out):
        raise Refused(f'{args.out} already exists; give a new folder')
    if args.change_set:
        if not args.prior_report or not args.carry_from:
            raise Refused('a repeat audit needs --prior-report and --carry-from: both conditions get the previous '
                          'report and the skills condition carries the first audit workspace')
    elif args.prior_report or args.carry_from:
        raise Refused('--prior-report and --carry-from are for repeat audits (with --change-set)')
    builder, builder_dirty = BUILDER.revision_of(BUILDER.PACK)
    if not builder:
        raise Refused('the pack revision is unknown (this checkout is not a Git checkout)')
    revision, dirty = builder, builder_dirty
    if args.carry_from:
        # The skills condition carries the first audit's pack; its manifest says which revision that was.
        revision, dirty = BUILDER.carried_revision(args.carry_from)
        if not revision:
            raise Refused(f'the pack revision of {args.carry_from} is unknown (no manifest beside it); '
                          'its skills runs could never be compared')
    if (dirty or builder_dirty) and not args.allow_dirty_pack:
        raise Refused('the pack had uncommitted changes, so its revision names no exact pack; commit first, or '
                      'pass --allow-dirty-pack to record the skills runs with pack revision unknown')
    return '' if dirty else revision


def build_workspaces(args):
    """One new workspace per run, interleaved order; all share one product commit."""
    plan = []
    for number in range(1, args.runs + 1):
        for condition in ('baseline', 'skills'):
            out = Path(tempfile.mkdtemp(prefix=f'ct-cohort-{condition}-')) / 'helpline'
            if BUILDER.PACK in out.resolve().parents:
                raise BUILDER.BuildError(f'{out} is inside the pack checkout; the agent could read the answer key')
            skills = condition == 'skills'
            info = BUILDER.build(out, list(args.change_set), carry_from=args.carry_from if skills else None,
                                 prior_report=args.prior_report, install_pack=skills and not args.carry_from,
                                 condition=condition)
            manifest = json.loads(Path(info['manifest']).read_text())
            plan.append({'index': len(plan) + 1, 'number': number, 'condition': condition, 'manifest': manifest,
                         'manifest_path': info['manifest']})
    commits = {p['manifest']['product_commit'] for p in plan}
    if len(commits) != 1:
        raise BUILDER.BuildError(f'workspaces have different product commits: {sorted(commits)}')
    return plan


def invoke(command, request, timeout):
    try:
        out = subprocess.run(shlex.split(command), input=json.dumps(request), text=True, capture_output=True,
                             timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Stop(f'runner did not finish within {timeout:g} seconds; its cost is unknown')
    except OSError as error:
        raise Stop(f'runner could not start: {error}')
    if out.returncode:
        raise Stop(f'runner exited {out.returncode}; its cost is unknown: {out.stderr.strip()[-500:]}')
    try:
        data = json.loads(out.stdout)
    except ValueError:
        raise Stop('runner printed no JSON object; its cost is unknown')
    if not isinstance(data, dict):
        raise Stop('runner printed no JSON object; its cost is unknown')
    return data


def check_answer(data, cap):
    """The runner's reply; raise Stop for anything that makes the cost or the result unknown."""
    cost = data.get('cost_usd')
    if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost) or cost < 0:
        raise Stop('runner reported no cost_usd; its cost is unknown')
    if cost > cap + 1e-9:
        raise Stop(f'runner reported cost_usd {cost:g} over the cap {cap:g}', cost)
    for field in ('answer', 'harness', 'model'):
        if not isinstance(data.get(field), str) or not data[field].strip():
            raise Stop(f'runner returned no {field}', cost)
    tokens = data.get('tokens')
    if tokens is not None and (isinstance(tokens, bool) or not isinstance(tokens, (int, float)) or tokens < 0):
        raise Stop('runner reported tokens that are not a non-negative number or null', cost)
    return cost


def run_cost(log, folder):
    """Tokens and minutes from the session log, saved as run-cost.json; None when they cannot be read."""
    result = subprocess.run([sys.executable, str(HERE / 'run-cost.py'), str(log)], capture_output=True, text=True)
    if result.returncode:
        return None, result.stderr.strip()[-500:] or 'run-cost.py failed'
    (folder / 'run-cost.json').write_text(result.stdout)
    return json.loads(result.stdout), None


def number(value):
    if value is None:
        return ''
    return str(int(value)) if float(value).is_integer() else str(value)


def write_rows(out, rows):
    with open(HERE / 'scorecard.csv', newline='') as stream:
        header = next(csv.reader(stream))
    temporary = out / '.rows-unscored.csv.tmp'
    with open(temporary, 'w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=header, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temporary, out / 'rows-unscored.csv')


def run_cohort(args, revision):
    out = Path(args.out)
    out.mkdir(parents=True)
    cohort_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    state = {'cohort_id': cohort_id, 'complete': False, 'change_sets': list(args.change_set), 'runs_planned': 2 * args.runs,
             'max_run_usd': args.max_run_usd, 'budget_usd': args.budget_usd, 'timeout_seconds': args.timeout,
             'reported_cost_usd': 0.0, 'cost_unknown': False, 'runs': []}
    write_json(out / 'cohort.json', state)
    try:
        plan = build_workspaces(args)
    except BUILDER.BuildError as error:
        state['stopped'] = f'workspace build failed before any run: {error}'
        write_json(out / 'cohort.json', state)
        print(f'run-cohort: {state["stopped"]}', file=sys.stderr)
        return 1
    budget = f'usd {args.max_run_usd:g} per run; timeout {args.timeout:g} s'
    rows = []
    for item in plan:
        manifest, condition = item['manifest'], item['condition']
        if state['reported_cost_usd'] + args.max_run_usd > args.budget_usd + 1e-9:
            state['stopped'] = 'budget cannot reserve another run at the cap'
            break
        run_id = f"{cohort_id}-{item['index']:02d}-{condition}"
        folder = out / 'runs' / f"{item['index']:02d}-{condition}"
        folder.mkdir(parents=True)
        (folder / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
        request = {'prompt': manifest['prompt'], 'workspace': manifest['workspace'], 'condition': condition,
                   'fresh_session': True, 'max_cost_usd': args.max_run_usd, 'timeout_seconds': args.timeout}
        record = {'run_id': run_id, 'condition': condition, 'workspace': manifest['workspace'], 'folder': str(folder)}
        state['runs'].append(record)
        started = datetime.now(timezone.utc)
        clock = time.monotonic()
        try:
            data = invoke(args.runner, request, args.timeout)
            write_json(folder / 'adapter.json', {'request': request, 'response': data})
            cost = check_answer(data, args.max_run_usd)
        except Stop as stop:
            record['status'] = 'error'
            record['reason'] = str(stop)
            if stop.cost is None:
                state['cost_unknown'] = True
            else:
                state['reported_cost_usd'] += stop.cost
            state['stopped'] = f'{run_id}: {stop}'
            break
        minutes = round((time.monotonic() - clock) / 60, 2)
        state['reported_cost_usd'] += cost
        (folder / 'report.md').write_text(data['answer'])
        tokens, cost_report = data.get('tokens'), None
        if isinstance(data.get('session_log'), str) and data['session_log']:
            cost_report, error = run_cost(data['session_log'], folder)
            if cost_report is None:
                record['run_cost_error'] = error
            elif cost_report.get('total') is not None:
                tokens = cost_report['total']
        pack = revision if condition == 'skills' else ''
        run = {'run_id': run_id, 'date': started.date().isoformat(), 'started_at': started.isoformat(),
               'project': 'sample-app-hard', 'commit': manifest['product_commit'], 'harness': data['harness'].strip(),
               'model': data['model'].strip(), 'condition': condition, 'audit_index': manifest['audit_index'],
               'change_set': '+'.join(manifest['change_sets']),
               'prior_run': 'sha256:' + manifest['prior_report'][:16] if manifest['prior_report'] else '',
               'budget': budget, 'mode': 'auto', 'minutes': minutes, 'tokens': tokens, 'cost_usd': cost,
               'human_help': 0, 'pack_revision': pack, 'manifest': item['manifest_path']}
        write_json(folder / 'run.json', run)
        notes = 'Headless run through the cohort runner; report.md is the runner answer.'
        if condition == 'skills' and not pack:
            notes += ' Pack had uncommitted changes: pack revision unknown.'
        if tokens is None:
            notes += ' Tokens unknown.'
        rows.append({**{k: number(v) if k in ('minutes', 'tokens', 'human_help') else str(v)
                        for k, v in run.items()}, **dict.fromkeys(SCORING, ''), 'notes': notes})
        write_rows(out, rows)
        record['status'] = 'done'
        write_json(out / 'cohort.json', state)
    else:
        state['complete'] = True
    write_rows(out, rows)
    write_json(out / 'cohort.json', state)
    if not state['complete']:
        print(f"run-cohort: stopped: {state['stopped']}", file=sys.stderr)
    return 0 if state['complete'] else 1


SCENARIOS = HERE / 'revision-scenarios.json'
SCENARIO_CHANGES = HERE / 'scenario-changes'
SEED_REGISTRY = HERE / 'results/helpline-treatment-1/flows.yaml'
LARGE = load('large_fixture', HERE / 'large-fixture.py')
CONDITIONS = ('revision-a', 'revision-b')


def load_scenarios():
    data = json.loads(SCENARIOS.read_text())
    return data['plans'], {s['id']: s for s in data['scenarios']}


def resolve_revision(text):
    out = BUILDER.git(BUILDER.PACK, 'rev-parse', '--verify', f'{text}^{{commit}}', check=False)
    if out.returncode:
        raise Refused(f'{text} is not a commit of this checkout')
    return out.stdout.strip()


def sessions_of(scenario):
    return sum(1 for step in scenario['steps'] if 'session' in step)


def revision_plan(args):
    """(scenarios, pairs, revisions) after every refusal that can happen before a workspace is built."""
    plans, known = load_scenarios()
    if args.plan:
        if args.scenario or args.pairs:
            raise Refused('--plan names the scenarios and pairs; give either --plan or --scenario with --pairs')
        ids, pairs = plans[args.plan]['scenarios'], plans[args.plan]['pairs']
    else:
        ids, pairs = args.scenario, args.pairs
        if not ids or not pairs:
            raise Refused('give --plan minimal|full, or --scenario ID (repeatable) with --pairs N')
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise Refused(f'unknown scenario(s): {unknown}; known: {sorted(known)}')
    if pairs < 1:
        raise Refused('--pairs must be at least 1')
    if not (args.max_run_usd > 0 and args.budget_usd > 0 and args.timeout > 0) or \
            not all(math.isfinite(v) for v in (args.max_run_usd, args.budget_usd, args.timeout)):
        raise Refused('--max-run-usd, --budget-usd and --timeout must be positive')
    scenarios = [known[i] for i in ids]
    sessions = 2 * pairs * sum(sessions_of(s) for s in scenarios)
    if sessions * args.max_run_usd > args.budget_usd + 1e-9:
        raise Refused(f'--budget-usd {usd(args.budget_usd)} cannot cover {sessions} sessions at --max-run-usd '
                      f'{usd(args.max_run_usd)} ({usd(sessions * args.max_run_usd)})')
    if not shlex.split(args.runner):
        raise Refused('--runner is empty')
    if not args.dry_run and os.path.lexists(args.out):
        raise Refused(f'{args.out} already exists; give a new folder')
    revisions = [resolve_revision(r) for r in args.revisions]
    if revisions[0] == revisions[1]:
        raise Refused('the two revisions are the same commit')
    return scenarios, pairs, revisions


def schedule(scenarios, pairs):
    """Pair-major, interleaved: every scenario's pair n before any pair n+1; the order in a pair alternates."""
    order = []
    for pair in range(1, pairs + 1):
        for number, scenario in enumerate(scenarios):
            conditions = CONDITIONS if (pair + number) % 2 else CONDITIONS[::-1]
            for condition in conditions:
                order.append({'index': len(order) + 1, 'pair': pair, 'scenario': scenario, 'condition': condition})
    return order


def export_pack(revision, folder):
    """The pack at `revision`, from Git objects (never the working tree), in a new folder."""
    folder = Path(folder)
    folder.mkdir(parents=True)
    data = subprocess.run(['git', '-C', str(BUILDER.PACK), 'archive', '--format=tar', revision],
                          capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        try:
            archive.extractall(folder, filter='data')
        except TypeError:  # Python without extraction filters: the archive is this checkout's own
            archive.extractall(folder)
    return folder


def find_change(name):
    for folder in (BUILDER.CHANGE_SETS, SCENARIO_CHANGES):
        if (folder / f'{name}.patch').is_file():
            return folder / f'{name}.patch'
    raise BUILDER.BuildError(f'unknown change {name}')


def apply_step(root, step, hour):
    """Run one mechanical setup step in the workspace; commit what it changed."""
    kind = step['setup']
    if kind == 'apply':
        patch = find_change(step['change'])
        check = BUILDER.git(root, 'apply', '--check', str(patch), check=False)
        if check.returncode:
            raise BUILDER.BuildError(f"change {step['change']} does not apply: {check.stderr.strip()[-300:]}")
        BUILDER.git(root, 'apply', str(patch))
        BUILDER.commit(root, BUILDER.message_of(patch), hour)
    elif kind == 'seed_registry':
        import yaml
        registry = yaml.safe_load(SEED_REGISTRY.read_text())
        for flow in registry.get('flows', []):
            flow['status'] = 'untested'
            flow.pop('last_run', None)
        (root / '.clickthrough').mkdir(exist_ok=True)
        (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))
        BUILDER.commit(root, 'Add the flow registry\n', hour)
    elif kind == 'corrupt_graph':
        graph = root / '.clickthrough/graph/graph.json'
        if graph.is_file() and not graph.is_symlink():
            data = graph.read_bytes()
            graph.write_bytes(data[:len(data) // 2])
    else:
        raise BUILDER.BuildError(f'unknown setup step {kind}')


def build_revision_workspace(out, scenario, pack, revision, condition):
    """The scenario's product, committed with fixed dates (same commit in both conditions), then this
    condition's pack installed with its MCP server and committed."""
    root = Path(out)
    if scenario['product'] == 'large-fixture':
        LARGE.generate(root, scenario.get('routes', 1000))
    else:
        shutil.copytree(BUILDER.APP, root, ignore=BUILDER.SKIP)
    BUILDER.git(root, 'init', '-q')
    product = BUILDER.commit(root, 'Product\n', 8)
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    result = subprocess.run(['bash', str(pack / 'install.sh'), 'claude', str(root), '--with-mcp'],
                            capture_output=True, text=True, env=env)
    if result.returncode:
        raise BUILDER.BuildError('install.sh failed: ' + (result.stderr.strip() or result.stdout.strip())[-800:])
    for name in BUILDER.INSTALL_LEFTOVERS:
        path = root / name
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists() or path.is_symlink():
            path.unlink()
    BUILDER.commit(root, 'Install Clickthrough\n', 9)
    manifest = {'workspace': str(root), 'product_commit': product, 'condition': condition, 'pack_revision': revision,
                'scenario': scenario['id'], 'product': scenario['product'],
                'created_at': datetime.now(timezone.utc).isoformat()}
    BUILDER.manifest_path(root).write_text(json.dumps(manifest, indent=2) + '\n')
    return manifest


def mcp_servers(root):
    """The clickthrough entry of the workspace's .mcp.json, and nothing else."""
    try:
        data = json.loads((Path(root) / '.mcp.json').read_text())
        entry = data['mcpServers']['clickthrough']
    except (OSError, ValueError, KeyError, TypeError):
        raise BUILDER.BuildError('the installed pack registered no clickthrough MCP server in .mcp.json')
    return {'clickthrough': entry}


def session_tokens(reports):
    """Sums over the run's sessions of the run-cost figures; null when any session's figure is unknown."""
    out = {}
    for key in ('input', 'output', 'cache_creation', 'cache_read', 'combined_raw', 'excluding_cache_reads'):
        values = [r.get(key) if r and r.get('complete', True) else None for r in reports]
        out[key] = sum(values) if values and all(v is not None for v in values) else None
    return out


def run_revisions(args, scenarios, pairs, revisions):
    out = Path(args.out)
    out.mkdir(parents=True)
    scratch = Path(tempfile.mkdtemp(prefix='ct-revisions-'))
    packs = {c: export_pack(r, scratch / 'packs' / c) for c, r in zip(CONDITIONS, revisions)}
    state = {'mode': 'revisions', 'complete': False, 'revisions': dict(zip(CONDITIONS, revisions)),
             'scenarios': [s['id'] for s in scenarios], 'pairs': pairs, 'max_run_usd': args.max_run_usd,
             'budget_usd': args.budget_usd, 'timeout_seconds': args.timeout, 'reported_cost_usd': 0.0,
             'cost_unknown': False, 'runs': []}
    write_json(out / 'revisions.json', state)
    products = {}
    try:
        for item in schedule(scenarios, pairs):
            scenario, condition = item['scenario'], item['condition']
            name = f"{item['index']:03d}-s{scenario['id']:02d}-p{item['pair']}-{condition}"
            folder = out / 'runs' / name
            folder.mkdir(parents=True)
            workspace = Path(tempfile.mkdtemp(prefix=f'ct-rev-{condition}-')) / scenario['product']
            if BUILDER.PACK in workspace.resolve().parents or scratch in workspace.resolve().parents:
                raise BUILDER.BuildError(f'{workspace} is inside the pack checkout or the pack exports')
            manifest = build_revision_workspace(workspace, scenario, packs[condition],
                                                state['revisions'][condition], condition)
            if products.setdefault(scenario['id'], manifest['product_commit']) != manifest['product_commit']:
                raise BUILDER.BuildError(f"scenario {scenario['id']}: product commits differ between workspaces")
            (folder / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
            record = {'run': name, 'pair': item['pair'], 'scenario': scenario['id'], 'condition': condition,
                      'revision': state['revisions'][condition], 'sessions': [], 'status': 'running'}
            state['runs'].append(record)
            hour, reports = 10, []
            clock = time.monotonic()
            for number, step in enumerate(scenario['steps'], 1):
                if 'setup' in step:
                    apply_step(workspace, step, hour)
                    hour += 1
                    continue
                if state['reported_cost_usd'] + args.max_run_usd > args.budget_usd + 1e-9:
                    raise Stop('budget cannot reserve another session at the cap')
                request = {'prompt': step['session'], 'workspace': str(workspace), 'condition': condition,
                           'fresh_session': True, 'max_cost_usd': args.max_run_usd, 'timeout_seconds': args.timeout,
                           'mcp_servers': mcp_servers(workspace), 'deny_read': [str(scratch), str(out.resolve())]}
                sub = folder / f'session-{number}'
                sub.mkdir()
                started = time.monotonic()
                data = invoke(args.runner, request, args.timeout)
                write_json(sub / 'adapter.json', {'request': request, 'response': data})
                try:
                    cost = check_answer(data, args.max_run_usd)
                except Stop as stop:
                    if stop.cost is not None:
                        state['reported_cost_usd'] += stop.cost
                    raise
                state['reported_cost_usd'] += cost
                (sub / 'report.md').write_text(data['answer'])
                report, error = (None, 'the runner named no session log')
                if isinstance(data.get('session_log'), str) and data['session_log']:
                    report, error = run_cost(data['session_log'], sub)
                reports.append(report)
                record['sessions'].append({'step': number, 'role': step['role'], 'prompt_id': step['prompt_id'],
                                           'cost_usd': cost, 'minutes': round((time.monotonic() - started) / 60, 2),
                                           'run_cost_error': error if report is None else None,
                                           'complete': bool(report and report.get('complete', True)),
                                           'tokens': session_tokens([report])})
                write_json(out / 'revisions.json', state)
            measured = [r for r, s in zip(reports, record['sessions']) if s['role'] == 'measured']
            record.update(status='done', minutes=round((time.monotonic() - clock) / 60, 2),
                          cost_usd=round(sum(s['cost_usd'] for s in record['sessions']), 6),
                          tokens_all_sessions=session_tokens(reports), tokens_measured=session_tokens(measured))
            write_json(out / 'revisions.json', state)
        state['complete'] = True
    except Stop as stop:
        if state['runs']:
            state['runs'][-1].update(status='error', reason=str(stop))
        state['stopped'] = str(stop)
        if stop.cost is None and 'budget' not in str(stop):
            state['cost_unknown'] = True
    except BUILDER.BuildError as error:
        state['stopped'] = f'workspace or setup step failed: {error}'
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    state['pairs_summary'] = pair_summary(state['runs'])
    write_json(out / 'revisions.json', state)
    if not state['complete']:
        print(f"run-cohort: stopped: {state['stopped']}", file=sys.stderr)
    return 0 if state['complete'] else 1


def pair_summary(runs):
    """Per scenario and pair: A and B side by side; a difference only where both are known."""
    table = {}
    for run in runs:
        if run.get('status') != 'done':
            continue
        key = f"s{run['scenario']:02d}-p{run['pair']}"
        table.setdefault(key, {})[run['condition']] = {
            'cost_usd': run['cost_usd'], 'minutes': run['minutes'],
            'excluding_cache_reads': run['tokens_all_sessions']['excluding_cache_reads'],
            'combined_raw': run['tokens_all_sessions']['combined_raw']}
    for key, pair in table.items():
        if set(pair) == set(CONDITIONS):
            a, b = pair['revision-a'], pair['revision-b']
            pair['difference_b_minus_a'] = {k: (None if a[k] is None or b[k] is None else round(b[k] - a[k], 6))
                                            for k in a}
    return table


def dry_run(args, scenarios, pairs, revisions):
    """The plan: every run, its steps and prompts, the runner command and request, the caps; no workspace, no call."""
    runs = []
    for item in schedule(scenarios, pairs):
        scenario = item['scenario']
        runs.append({'index': item['index'], 'pair': item['pair'], 'scenario': scenario['id'],
                     'condition': item['condition'],
                     'revision': revisions[CONDITIONS.index(item['condition'])],
                     'workspace': f"$TMPDIR/ct-rev-{item['condition']}-XXXXXXXX/{scenario['product']}",
                     'steps': [{'session': s['session'], 'role': s['role'], 'max_cost_usd': args.max_run_usd,
                                'timeout_seconds': args.timeout} if 'session' in s else s
                               for s in scenario['steps']]})
    sessions = sum(1 for r in runs for s in r['steps'] if 'session' in s)
    example = {'prompt': '<step prompt>', 'workspace': '<workspace>', 'condition': '<condition>',
               'fresh_session': True, 'max_cost_usd': args.max_run_usd, 'timeout_seconds': args.timeout,
               'mcp_servers': {'clickthrough': '<the clickthrough entry of the workspace .mcp.json>'},
               'deny_read': ['<pack exports>', '<results folder>']}
    plan = {'mode': 'revisions', 'dry_run': True, 'revisions': dict(zip(CONDITIONS, revisions)),
            'scenarios': [s['id'] for s in scenarios], 'pairs': pairs, 'runs': len(runs), 'sessions': sessions,
            'max_run_usd': args.max_run_usd, 'budget_usd': args.budget_usd,
            'projected_max_spend_usd': round(sessions * args.max_run_usd, 2),
            'projected_max_spend_basis': 'every session at its hard cap (--max-run-usd, passed to the runner as '
                                         'the session budget); the cohort budget refuses a plan it cannot cover',
            'runner_command': shlex.split(args.runner), 'runner_request': example, 'plan': runs}
    runner = shlex.split(args.runner)
    if any(part.endswith('claude-runner-example.py') for part in runner):
        example_runner = load('claude_runner_example', HERE / 'claude-runner-example.py')
        plan['claude_command'] = example_runner.claude_command(
            '<step prompt>', args.max_run_usd, os.environ.get('CT_MODEL') or '<CT_MODEL>', '<settings.json>',
            '<session id>', '<mcp.json>', os.environ.get('CT_EFFORT') or None)
    json.dump(plan, sys.stdout, indent=1)
    sys.stdout.write('\n')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--change-set', action='append', default=[], metavar='ID', help='repeat audit: apply this set')
    parser.add_argument('--prior-report', help="repeat audit: the first audit's report, given to both conditions")
    parser.add_argument('--carry-from', help='repeat audit: the first audit workspace the skills condition carries')
    parser.add_argument('--runs', type=int, help='runs per condition')
    parser.add_argument('--revisions', nargs=2, metavar=('A', 'B'),
                        help='revision mode: compare the packs of these two commits of this checkout')
    parser.add_argument('--plan', choices=('minimal', 'full'), help='revision mode: a plan from revision-scenarios.json')
    parser.add_argument('--scenario', type=int, action='append', default=[], help='revision mode: a scenario id')
    parser.add_argument('--pairs', type=int, help='revision mode: pairs per scenario')
    parser.add_argument('--dry-run', action='store_true', help='revision mode: print the plan and spend; run nothing')
    parser.add_argument('--runner', required=True, help='adapter command; JSON request on stdin, JSON reply on stdout')
    parser.add_argument('--max-run-usd', type=float, required=True, help='cap the runner must enforce per run')
    parser.add_argument('--budget-usd', type=float, required=True, help='total for the cohort')
    parser.add_argument('--timeout', type=float, required=True, help='seconds per run')
    parser.add_argument('--out', required=True, help='new folder for the results')
    parser.add_argument('--allow-dirty-pack', action='store_true',
                        help='run although the pack has uncommitted changes; skills rows get pack revision unknown')
    args = parser.parse_args(argv)
    if args.revisions:
        if args.change_set or args.prior_report or args.carry_from or args.runs:
            print('run-cohort: revision mode takes scenarios, not --runs or repeat-audit options', file=sys.stderr)
            return 2
        try:
            scenarios, pairs, revisions = revision_plan(args)
        except Refused as error:
            print(f'run-cohort: {error}', file=sys.stderr)
            return 2
        if args.dry_run:
            return dry_run(args, scenarios, pairs, revisions)
        return run_revisions(args, scenarios, pairs, revisions)
    if args.dry_run or args.plan or args.scenario or args.pairs:
        print('run-cohort: --dry-run, --plan, --scenario and --pairs are for --revisions', file=sys.stderr)
        return 2
    try:
        revision = check_plan(args)
    except Refused as error:
        print(f'run-cohort: {error}', file=sys.stderr)
        return 2
    return run_cohort(args, revision)


if __name__ == '__main__':
    sys.exit(main())
