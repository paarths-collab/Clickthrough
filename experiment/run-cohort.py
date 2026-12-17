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
import shlex
import subprocess
import sys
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--change-set', action='append', default=[], metavar='ID', help='repeat audit: apply this set')
    parser.add_argument('--prior-report', help="repeat audit: the first audit's report, given to both conditions")
    parser.add_argument('--carry-from', help='repeat audit: the first audit workspace the skills condition carries')
    parser.add_argument('--runs', type=int, required=True, help='runs per condition')
    parser.add_argument('--runner', required=True, help='adapter command; JSON request on stdin, JSON reply on stdout')
    parser.add_argument('--max-run-usd', type=float, required=True, help='cap the runner must enforce per run')
    parser.add_argument('--budget-usd', type=float, required=True, help='total for the cohort')
    parser.add_argument('--timeout', type=float, required=True, help='seconds per run')
    parser.add_argument('--out', required=True, help='new folder for the results')
    parser.add_argument('--allow-dirty-pack', action='store_true',
                        help='run although the pack has uncommitted changes; skills rows get pack revision unknown')
    args = parser.parse_args(argv)
    try:
        revision = check_plan(args)
    except Refused as error:
        print(f'run-cohort: {error}', file=sys.stderr)
        return 2
    return run_cohort(args, revision)


if __name__ == '__main__':
    sys.exit(main())
