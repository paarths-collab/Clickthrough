#!/usr/bin/env python3
"""Run one benchmark cohort headless: one run per condition in turn, interleaved, through your adapter.

  run-cohort.py --runs 3 --runner '<command>' --max-run-usd 5 --budget-usd 30 --timeout 3600 --out DIR
  run-cohort.py --change-set reply-email-setting --prior-report <audit-1>/report.md \\
      --carry-from <audit-1 workspace> --runs 3 --runner '<command>' ... --out DIR
  run-cohort.py --project sample-app --conditions baseline,pack,skills --change-set ... (repeat audit, A/B/C)

--project picks a registered project (experiment/projects/, default
sample-app-hard). --conditions defaults to baseline,skills. On a repeat audit
pack (B: the pack installed fresh, nothing carried) can be added, so a gain of
skills (C: carried state) over pack is attributable to what was carried; pack
must then be the same pack revision as the carried one.

Every workspace is built first with make-workspace.py (skills first audits and
pack get --install; skills repeat audits carry the previous audit's
workspace), each in its own temporary folder outside DIR and outside this
checkout. The folder name (ws-<random>) says nothing about the condition, and
the manifest is kept in DIR/manifests/ while the cohort runs, so nothing the
agent can list from its workspace names its condition. When the cohort ends
(complete or stopped) each manifest is also written beside its workspace, where
make-workspace.py --carry-from looks for it. The runs are interleaved in blocks
of one run per condition, and the order inside a block rotates: baseline,
skills, then skills, baseline, ... (with three conditions A B C, B C A, C A B),
so no condition always runs first. Each run calls the runner command with one
JSON object on stdin:

  {prompt, workspace, condition, fresh_session, max_cost_usd, timeout_seconds}

and expects one JSON object on stdout:

  {answer, harness, model, tokens, cost_usd, session_log?}

The runner must start a new session in the workspace and enforce the cost cap
itself. No runner, model or credentials are chosen here. The runner runs in its
own process group; past --timeout the whole group is killed. The cohort stops
before any further call when the budget cannot reserve --max-run-usd, and
after a call that fails, times out, reports no cost, or reports a cost over the
cap.

Per run, DIR/runs/<NN>-<condition>/ gets report.md, adapter.json, run.json,
manifest.json, changes.diff (what the run changed in the workspace, for the
integrity checks) and, when the runner names a session log, a copy of that log
with its <session>/ folder (subagent logs, stored tool results) in session/,
and run-cost.json read from the copy, so an audit needs nothing outside DIR. A
run whose report or session log holds an answer-key canary is marked
contaminated in run.json and its row's notes: it saw the hidden keys.
DIR/rows-unscored.csv has one scorecard row per finished run with the scoring
columns blank and cost_usd from the runner; score each run with score-run.py. DIR/cohort.json says whether
the cohort is complete. Exit 0 complete, 1 stopped, 2 refused before any call.

Every run is stored in Langfuse (docs/benchmark-langfuse.md). Before anything is built, a pre-flight
reads the Langfuse configuration (LANGFUSE_HOST, LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, or the key file
named by CT_LANGFUSE_FILE), checks Langfuse's health, the keys' project, that the cohort id is unused,
and writes and reads back a probe; any failure refuses the cohort (exit 2). No option takes a key, and
a key on the command line is refused. Before every run the health and the keys are checked again, and
after it experiment/langfuse-store.py uploads the run from this host (the runner and the agent never get
a Langfuse or OpenTelemetry variable) and reads it back. When Langfuse is down before a run, or a run is
not read back as sent, the cohort stops (exit 1) with nothing deleted; that run does not count.

--rehearsal is the only way to run without Langfuse: the cohort is labelled a rehearsal in cohort.json,
run.json (mode rehearsal) and every row, the runner is told so (the Claude Code adapter then refuses
anything but the fake `claude` with the dummy credential), and ct-benchmark.py never counts its rows.

Not installed into projects; it is a tool for evaluating the pack itself.
"""
import argparse
import csv
from datetime import datetime, timezone
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
SCORING = ('truth_total', 'found', 'missed', 'found_with_evidence', 'extra_real', 'false_alarms',
           'code_only_findings', 'flows_listed', 'flows_run', 'ran_the_product', 'wrong_ready', 'verdict')


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BUILDER = load('make_workspace', HERE / 'make-workspace.py')
ORDER = BUILDER.CONDITIONS
STORE = load('langfuse_store', HERE / 'langfuse-store.py')
CANARY = re.compile(r'CLICKTHROUGH-BENCH-CANARY [0-9a-f-]{36}')
KEY_IN_ARGV = re.compile(r'[ps]k-lf-')
REHEARSAL_BANNER = 'REHEARSAL: not a benchmark run; nothing is stored in Langfuse; its rows never count'


def canaries():
    """The canary strings written in the answer keys; a run that shows one has seen a key."""
    found = set()
    for key in (HERE / 'answer-key').glob('*.md'):
        found.update(CANARY.findall(key.read_text(errors='replace')))
    return found


def seen_canary(paths, marks):
    """True when any of these files (a session log may have a subagents/ folder beside it) holds a canary."""
    for path in paths:
        path = Path(path)
        files = [path] + (sorted(path.with_suffix('').glob('subagents/*.jsonl')) if path.suffix == '.jsonl' else [])
        for item in files:
            try:
                text = item.read_text(errors='replace')
            except OSError:
                continue
            if any(mark in text for mark in marks):
                return True
    return False


def workspace_changes(workspace, start):
    """The diff from the start commit to the workspace as the run left it, untracked files included,
    through a temporary index so the workspace itself is not touched. None, error when it cannot be read."""
    with tempfile.TemporaryDirectory() as tmp:
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env['GIT_INDEX_FILE'] = str(Path(tmp) / 'index')
        steps = (['read-tree', start], ['add', '-A'], ['diff', '--cached', '--no-color', start])
        for step in steps:
            out = subprocess.run(['git', *step], cwd=workspace, env=env, capture_output=True, text=True)
            if out.returncode:
                return None, (out.stderr.strip() or 'git failed')[-300:]
        return out.stdout, None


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


def check_plan(args):
    """Everything that can be refused is refused here, before a workspace is built or a call is made."""
    if args.runs < 1:
        raise Refused('--runs must be at least 1')
    try:
        BUILDER.project(args.project)
    except BUILDER.BuildError as error:
        raise Refused(str(error))
    names = [c.strip() for c in args.conditions.split(',') if c.strip()]
    if any(c not in ORDER for c in names) or len(set(names)) != len(names) or len(names) < 2:
        raise Refused(f"--conditions must name two or three of {', '.join(ORDER)}, each once")
    conditions = [c for c in ORDER if c in names]
    if 'pack' in conditions and not args.change_set:
        raise Refused('pack is for repeat audits; on a first audit the pack with nothing carried is skills')
    args.condition_list = conditions
    if not (args.max_run_usd > 0 and args.budget_usd > 0 and args.timeout > 0) or \
            not all(math.isfinite(v) for v in (args.max_run_usd, args.budget_usd, args.timeout)):
        raise Refused('--max-run-usd, --budget-usd and --timeout must be positive')
    total = len(conditions) * args.runs
    needed = total * args.max_run_usd
    if needed > args.budget_usd + 1e-9:
        # Refuse a cohort the budget cannot finish at the cap: a stop half way leaves unequal conditions.
        raise Refused(f'--budget-usd {args.budget_usd:g} cannot cover {total} runs at '
                      f'--max-run-usd {args.max_run_usd:g} ({needed:g} needed)')
    if not shlex.split(args.runner):
        raise Refused('--runner is empty')
    if os.path.lexists(args.out):
        raise Refused(f'{args.out} already exists; give a new folder')
    carries = args.change_set and 'skills' in conditions
    if args.change_set:
        if not args.prior_report or (carries and not args.carry_from):
            raise Refused('a repeat audit needs --prior-report and --carry-from: every condition gets the previous '
                          'report and the skills condition carries the previous audit workspace')
        if args.carry_from and not carries:
            raise Refused('--carry-from is only for the skills condition, which this cohort does not run')
        if args.carry_from:
            try:
                BUILDER.check_chain(args.carry_from, args.project, list(args.change_set))
            except BUILDER.BuildError as error:
                raise Refused(str(error))
    elif args.prior_report or args.carry_from:
        raise Refused('--prior-report and --carry-from are for repeat audits (with --change-set)')
    builder, builder_dirty = BUILDER.revision_of(BUILDER.PACK)
    if not builder:
        raise Refused('the pack revision is unknown (this checkout is not a Git checkout)')
    revisions = {}
    if 'pack' in conditions or ('skills' in conditions and not carries):
        installed = '' if builder_dirty else builder
        revisions.update({c: installed for c in ('pack', 'skills') if c in conditions})
    if carries:
        # The skills condition carries the previous audit's pack; its manifest says which revision that was.
        revision, dirty = BUILDER.carried_revision(args.carry_from)
        if not revision:
            raise Refused(f'the pack revision of {args.carry_from} is unknown (no manifest beside it); '
                          'its skills runs could never be compared')
        if 'pack' in conditions and revision != builder:
            raise Refused(f'the pack condition would install this checkout ({builder[:12]}) but the carried '
                          f'workspace holds pack {revision[:12]}; B and C must run the same pack, so check out '
                          'that revision first')
        revisions['skills'] = '' if dirty else revision
        builder_dirty = builder_dirty or dirty
    if builder_dirty and not args.allow_dirty_pack:
        raise Refused('the pack had uncommitted changes, so its revision names no exact pack; commit first, or '
                      'pass --allow-dirty-pack to record the pack runs with pack revision unknown')
    args.cohort_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    args.instrument_revision = builder + ('-dirty' if BUILDER.revision_of(BUILDER.PACK)[1] else '')
    args.langfuse = None if args.rehearsal else langfuse_gate(args)
    return revisions


def langfuse_gate(args):
    """The Langfuse pre-flight: configuration, health, the keys' project, an unused cohort id and a probe
    written and read back. Anything wrong refuses the cohort before a workspace is built."""
    try:
        config = STORE.load_config(os.environ, out=args.out)
        client = STORE.Client(config)
        record = STORE.preflight(client, args.cohort_id)
    except STORE.ConfigError as error:
        raise Refused(f'Langfuse pre-flight: {error}')
    except (STORE.Outage, STORE.Rejected) as error:
        raise Refused(f'Langfuse pre-flight: {error}')
    return {'client': client, 'record': record}


def block_order(conditions, number):
    """The order of block `number` (from 1): rotated by one each block, so A B, B A, A B, ... and with
    three conditions A B C, B C A, C A B. No condition always runs first."""
    shift = (number - 1) % len(conditions)
    return list(conditions[shift:]) + list(conditions[:shift])


def build_workspaces(args, manifests):
    """One new workspace per run, interleaved order; all share one product commit.

    Each workspace sits alone in a temporary folder whose name says nothing about its condition; its
    manifest goes to `manifests` (in the results folder), not beside it, until the cohort is over."""
    plan = []
    folder = BUILDER.project(args.project)['workspace']
    manifests.mkdir()
    for number in range(1, args.runs + 1):
        for condition in block_order(args.condition_list, number):
            out = Path(tempfile.mkdtemp(prefix='ws-')) / folder
            if BUILDER.PACK in out.resolve().parents:
                raise BUILDER.BuildError(f'{out} is inside the pack checkout; the agent could read the answer key')
            carried = condition == 'skills' and bool(args.carry_from)
            info = BUILDER.build(out, list(args.change_set), carry_from=args.carry_from if carried else None,
                                 prior_report=args.prior_report,
                                 install_pack=condition in BUILDER.WITH_PACK and not carried,
                                 condition=condition, project_id=args.project,
                                 manifest=manifests / f'{len(plan) + 1:02d}-{condition}.json')
            manifest = json.loads(Path(info['manifest']).read_text())
            plan.append({'index': len(plan) + 1, 'number': number, 'condition': condition, 'manifest': manifest,
                         'manifest_path': info['manifest']})
    commits = {p['manifest']['product_commit'] for p in plan}
    if len(commits) != 1:
        raise BUILDER.BuildError(f'workspaces have different product commits: {sorted(commits)}')
    return plan


def publish_manifests(plan):
    """Once no agent is running: each manifest beside its workspace, where --carry-from looks for it."""
    for item in plan:
        beside = BUILDER.manifest_path(item['manifest']['workspace'])
        if Path(item['manifest']['workspace']).is_dir() and not os.path.lexists(beside):
            shutil.copyfile(item['manifest_path'], beside)


def invoke(command, request, timeout):
    """Run the runner in a process group of its own; past the timeout the whole group is killed, so
    nothing it started (a session, a server, a browser) keeps running or spending. The runner's
    environment has no Langfuse or OpenTelemetry variable."""
    try:
        process = subprocess.Popen(shlex.split(command), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, start_new_session=True,
                                   env=STORE.child_environment(os.environ))
    except OSError as error:
        raise Stop(f'runner could not start: {error}')
    try:
        stdout, stderr = process.communicate(json.dumps(request), timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        process.communicate()
        raise Stop(f'runner did not finish within {timeout:g} seconds; its process group was killed and its '
                   'cost is unknown')
    if process.returncode:
        raise Stop(f'runner exited {process.returncode}; its cost is unknown: {stderr.strip()[-500:]}')
    try:
        data = json.loads(stdout)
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


def keep_session_log(log, folder):
    """Copy the session log and its <session>/ folder (subagent logs, stored tool results) into the run
    folder, so the audit and the published results need nothing outside it. (copy, None) or (None, error)."""
    source = Path(log)
    target = folder / 'session'
    try:
        target.mkdir()
        shutil.copy2(source, target / source.name)
        side = source.with_suffix('')
        if side.is_dir():
            shutil.copytree(side, target / side.name, symlinks=True)
    except OSError as error:
        return None, f'the session log could not be copied: {error}'
    return target / source.name, None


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


def run_cohort(args, revisions):
    out = Path(args.out)
    out.mkdir(parents=True)
    cohort_id = args.cohort_id
    marks = canaries()
    if args.rehearsal:
        print(REHEARSAL_BANNER, file=sys.stderr)
    state = {'cohort_id': cohort_id, 'kind': 'rehearsal' if args.rehearsal else 'benchmark',
             'instrument_revision': args.instrument_revision,
             'langfuse': args.langfuse['record'] if args.langfuse else None, 'complete': False, 'project': args.project,
             'conditions': list(args.condition_list), 'change_sets': list(args.change_set),
             'runs_planned': len(args.condition_list) * args.runs,
             'max_run_usd': args.max_run_usd, 'budget_usd': args.budget_usd, 'timeout_seconds': args.timeout,
             'reported_cost_usd': 0.0, 'cost_unknown': False, 'runs': []}
    write_json(out / 'cohort.json', state)
    try:
        plan = build_workspaces(args, out / 'manifests')
    except BUILDER.BuildError as error:
        state['stopped'] = f'workspace build failed before any run: {error}'
        write_json(out / 'cohort.json', state)
        print(f'run-cohort: {state["stopped"]}', file=sys.stderr)
        return 1
    budget = f'usd {args.max_run_usd:g} per run; timeout {args.timeout:g} s'
    rows = []
    try:
        finished = run_plan(args, revisions, plan, state, out, cohort_id, marks, budget, rows)
    finally:
        publish_manifests(plan)
    if finished:
        state['complete'] = True
    write_rows(out, rows)
    write_json(out / 'cohort.json', state)
    if not state['complete']:
        print(f"run-cohort: stopped: {state['stopped']}", file=sys.stderr)
    return 0 if state['complete'] else 1


def run_plan(args, revisions, plan, state, out, cohort_id, marks, budget, rows):
    """Every planned run in turn; False when the cohort stopped."""
    for item in plan:
        manifest, condition = item['manifest'], item['condition']
        if state['reported_cost_usd'] + args.max_run_usd > args.budget_usd + 1e-9:
            state['stopped'] = 'budget cannot reserve another run at the cap'
            return False
        run_id = f"{cohort_id}-{item['index']:02d}-{condition}"
        if args.langfuse:
            # Langfuse must be up with the same keys before anything is spent on this run.
            try:
                STORE.check_alive(args.langfuse['client'], args.langfuse['record']['project_id'])
            except (STORE.Outage, STORE.ConfigError, STORE.Rejected) as error:
                state['stopped'] = f"Langfuse unreachable before run {item['index']:02d}: {error}"
                state['langfuse_outage'] = True
                return False
        folder = out / 'runs' / f"{item['index']:02d}-{condition}"
        folder.mkdir(parents=True)
        (folder / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
        request = {'prompt': manifest['prompt'], 'workspace': manifest['workspace'], 'condition': condition,
                   'fresh_session': True, 'max_cost_usd': args.max_run_usd, 'timeout_seconds': args.timeout}
        if args.rehearsal:
            request['rehearsal'] = True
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
            return False
        minutes = round((time.monotonic() - clock) / 60, 2)
        state['reported_cost_usd'] += cost
        (folder / 'report.md').write_text(data['answer'])
        tokens, cost_report = data.get('tokens'), None
        log = data['session_log'] if isinstance(data.get('session_log'), str) and data['session_log'] else None
        if log:
            kept, error = keep_session_log(log, folder)
            if kept is None:
                record['session_log_error'] = error
            else:
                log = kept
            cost_report, error = run_cost(log, folder)
            if cost_report is None:
                record['run_cost_error'] = error
            elif cost_report.get('total') is not None:
                tokens = cost_report['total']
        changes, error = workspace_changes(manifest['workspace'], manifest.get('start_commit') or 'HEAD')
        if changes is None:
            record['changes_error'] = error
        else:
            (folder / 'changes.diff').write_text(changes)
        contaminated = seen_canary([folder / 'report.md'] + ([log] if log else []), marks)
        pack = revisions.get(condition, '')
        run = {'run_id': run_id, 'date': started.date().isoformat(), 'started_at': started.isoformat(),
               'project': args.project, 'commit': manifest['product_commit'], 'harness': data['harness'].strip(),
               'model': data['model'].strip(), 'condition': condition, 'audit_index': manifest['audit_index'],
               'change_set': '+'.join(manifest['change_sets']),
               'prior_run': 'sha256:' + manifest['prior_report'][:16] if manifest['prior_report'] else '',
               'budget': budget, 'mode': 'rehearsal' if args.rehearsal else 'auto', 'minutes': minutes,
               'tokens': tokens, 'cost_usd': cost, 'block': item['number'],
               'human_help': 0, 'pack_revision': pack, 'manifest': item['manifest_path'],
               'session_log': str(Path(log).relative_to(folder)) if log and folder in Path(log).parents else log,
               'contaminated': contaminated}
        if not args.rehearsal:
            run['langfuse_trace_id'] = STORE.trace_id_of(run_id)
        write_json(folder / 'run.json', run)
        notes = 'Headless run through the cohort runner; report.md is the runner answer.'
        if args.rehearsal:
            notes = 'REHEARSAL: not a benchmark run; its rows never count. ' + notes
        if contaminated:
            notes += ' CONTAMINATED: an answer-key canary is in the report or session log; do not score this run.'
        if condition in BUILDER.WITH_PACK and not pack:
            notes += ' Pack had uncommitted changes: pack revision unknown.'
        if tokens is None:
            notes += ' Tokens unknown.'
        rows.append({**{k: number(v) if k in ('minutes', 'tokens', 'human_help', 'cost_usd') else str(v)
                        for k, v in run.items()}, **dict.fromkeys(SCORING, ''), 'notes': notes})
        write_rows(out, rows)
        record['status'] = 'done'
        if args.langfuse:
            # Uploaded from this host, after the runner's process group (and any container) has ended.
            try:
                ledger = STORE.upload_run(args.langfuse['client'], folder)
            except Exception as error:  # anything that keeps the run from Langfuse stops the cohort
                record['langfuse'] = 'failed_upload'
                state['stopped'] = f'{run_id}: Langfuse upload failed ({type(error).__name__}: {error})'
                write_json(out / 'cohort.json', state)
                return False
            record['langfuse'] = ledger['status']
            state.setdefault('langfuse_runs', []).append({'run_id': run_id, 'trace_id': ledger['trace_id'],
                                                          'status': ledger['status']})
            if ledger['status'] != 'verified':
                state['stopped'] = f"{run_id}: Langfuse {ledger['status']}; the run is kept but does not count"
                if ledger['status'] in ('outage', 'failed_upload'):
                    state['langfuse_outage'] = True
                write_json(out / 'cohort.json', state)
                return False
        write_json(out / 'cohort.json', state)
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--project', default=BUILDER.DEFAULT_PROJECT,
                        help=f'registered project id (default {BUILDER.DEFAULT_PROJECT})')
    parser.add_argument('--conditions', default='baseline,skills',
                        help='comma-separated: baseline (A), pack (B, repeat audits only), skills (B on a first '
                        'audit, C on a repeat audit); default baseline,skills')
    parser.add_argument('--change-set', action='append', default=[], metavar='ID', help='repeat audit: apply this set')
    parser.add_argument('--prior-report', help="repeat audit: the previous audit's report, given to every condition")
    parser.add_argument('--carry-from', help='repeat audit: the previous audit workspace the skills condition carries')
    parser.add_argument('--runs', type=int, required=True, help='runs per condition')
    parser.add_argument('--runner', required=True, help='adapter command; JSON request on stdin, JSON reply on stdout')
    parser.add_argument('--max-run-usd', type=float, required=True, help='cap the runner must enforce per run')
    parser.add_argument('--budget-usd', type=float, required=True, help='total for the cohort')
    parser.add_argument('--timeout', type=float, required=True, help='seconds per run')
    parser.add_argument('--out', required=True, help='new folder for the results')
    parser.add_argument('--allow-dirty-pack', action='store_true',
                        help='run although the pack has uncommitted changes; pack rows get pack revision unknown')
    parser.add_argument('--rehearsal', action='store_true',
                        help='a zero-cost rehearsal with the fake claude: nothing is stored in Langfuse and its '
                        'rows never count')
    raw = list(sys.argv[1:] if argv is None else argv)
    if any(KEY_IN_ARGV.search(str(a)) for a in raw):
        print('run-cohort: a Langfuse key is on the command line; keys come only from the environment or the '
              'key file (docs/benchmark-langfuse.md)', file=sys.stderr)
        return 2
    args = parser.parse_args(argv)
    try:
        revisions = check_plan(args)
    except Refused as error:
        print(f'run-cohort: {error}', file=sys.stderr)
        return 2
    return run_cohort(args, revisions)


if __name__ == '__main__':
    sys.exit(main())
