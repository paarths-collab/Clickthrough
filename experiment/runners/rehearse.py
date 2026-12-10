#!/usr/bin/env python3
"""Rehearse the whole benchmark pipeline at zero cost, with a fake Claude Code in place of the real one.

  rehearse.py --out DIR [--runs 3] [--allow-dirty-pack] [--with-langfuse]

It runs every real step with the real tools and only the model replaced:

1. writes a runner config and puts experiment/runners/fake-claude.py first on PATH as `claude`;
2. run-cohort.py --rehearsal builds the workspaces with make-workspace.py and calls the real
   adapter (claude-code.py) for each run, which isolates the session, kills its process group and
   collects the session log. The cohort, its runs and its rows are labelled a rehearsal, nothing
   is stored in Langfuse, and the adapter refuses a rehearsal unless `claude` is the fake and the
   credential is the dummy below;
3. run-cost.py reads each session log, which run-cohort.py has copied into the run folder;
4. audit-run.py checks every run for contamination and the cohort for unequal settings, from the
   run folders alone, and its output is saved as audit.json; every run must come out clean and
   the cohort comparable (with --allow-dirty-pack the pack runs are unknown instead, as the
   analysis plan requires for a pack with local changes);
5. score-run.py builds a sheet from the answer key, which this script fills as a scorer would
   for a report with no findings (every item missed), then checks it and prints the row;
6. ct-benchmark.py summarises the scored rows, with audit.json as its exclusion list; every row
   is excluded as a rehearsal, so nothing here is ever a result.

With --with-langfuse (needs the Langfuse configuration of docs/benchmark-langfuse.md), after the
cohort langfuse-store.py uploads every run to Langfuse with environment "rehearsal" and reads it
back, then uploads again and checks that nothing was sent the second time. Still no model call.

No model is called and nothing is billed: the fake writes a session log and reports cost 0. The
credential variable is set to a dummy value because the adapter refuses to start without one;
the fake never reads it. Before anything runs, the script checks that `claude` on the rehearsal
PATH is the fake. Exit 0 when every step worked. Not installed into projects.
"""
import argparse
import csv
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

import yaml

HERE = Path(__file__).resolve().parent
EXPERIMENT = HERE.parent
PACK = EXPERIMENT.parent
KEY = EXPERIMENT / 'answer-key' / 'sample-app-hard.md'
# The published dummy the adapter requires for a rehearsal; it is not a key and the fake never reads it.
REHEARSAL_CREDENTIAL = 'rehearsal-dummy-not-a-key'


def step(title):
    print(f'\n== {title}', flush=True)


def run(command, env=None, check=True):
    print('$ ' + ' '.join(shlex.quote(str(c)) for c in command), flush=True)
    out = subprocess.run([str(c) for c in command], env=env, capture_output=True, text=True)
    if check and out.returncode:
        sys.exit(f'rehearse: step failed (exit {out.returncode}):\n{out.stdout[-2000:]}\n{out.stderr[-2000:]}')
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--out', required=True, help='new folder for everything the rehearsal writes')
    parser.add_argument('--runs', type=int, default=3, help='runs per condition (default 3, the comparison minimum)')
    parser.add_argument('--allow-dirty-pack', action='store_true', help='passed to run-cohort.py')
    parser.add_argument('--with-langfuse', action='store_true',
                        help='also upload the rehearsal to Langfuse (environment rehearsal), read it back, and '
                        'check that a second upload sends nothing')
    args = parser.parse_args(argv)
    out = Path(args.out).resolve()
    if out.exists():
        sys.exit(f'rehearse: {out} already exists; give a new folder')
    if PACK in out.parents:
        sys.exit('rehearse: put the output outside this checkout')
    out.mkdir(parents=True)

    step('1. fake claude and runner config')
    bin_dir = out / 'bin'
    bin_dir.mkdir()
    wrapper = bin_dir / 'claude'
    wrapper.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(HERE / "fake-claude.py"))} "$@"\n')
    wrapper.chmod(0o755)
    env = {**os.environ, 'PATH': f'{bin_dir}{os.pathsep}{os.environ.get("PATH", "")}',
           'ANTHROPIC_API_KEY': REHEARSAL_CREDENTIAL}
    env.pop('CLAUDE_CODE_OAUTH_TOKEN', None)
    if shutil.which('claude', path=env['PATH']) != str(wrapper):
        sys.exit('rehearse: claude on the rehearsal PATH is not the fake; stopping before anything runs')
    version = run(['claude', '--version'], env=env).stdout.strip()
    if 'fake' not in version:
        sys.exit(f'rehearse: claude --version says {version!r}, not the fake; stopping')
    print(f'claude --version: {version}')
    config = {
        'claude': 'claude', 'model': 'fake-model', 'effort': 'low', 'permission_mode': 'dontAsk',
        'allowed_tools': [], 'disallowed_tools': [], 'mcp_config': str(PACK / 'sandbox' / 'agent' / 'mcp-browser.json'),
        'max_cost_usd': 1, 'timeout_seconds': 600, 'account': 'rehearsal: no account',
        'credential_env': 'ANTHROPIC_API_KEY', 'artifacts_dir': str(out / 'artifacts'), 'pass_env': [],
        'isolation': 'host'}
    config_path = out / 'runner.json'
    config_path.write_text(json.dumps(config, indent=2) + '\n')
    adapter = f'{shlex.quote(sys.executable)} {shlex.quote(str(HERE / "claude-code.py"))} --config {shlex.quote(str(config_path))}'
    print(run([sys.executable, HERE / 'claude-code.py', '--config', config_path, '--check'], env=env).stdout)

    step('2. cohort: workspaces, interleaved runs through the real adapter, cost capture')
    cohort = out / 'cohort'
    command = [sys.executable, EXPERIMENT / 'run-cohort.py', '--rehearsal', '--runs', args.runs, '--runner', adapter,
               '--max-run-usd', 1, '--budget-usd', 2 * args.runs, '--timeout', 600, '--out', cohort]
    if args.allow_dirty_pack:
        command.append('--allow-dirty-pack')
    result = run(command, env=env, check=False)
    state = json.loads((cohort / 'cohort.json').read_text()) if (cohort / 'cohort.json').exists() else {}
    print(json.dumps({k: state.get(k) for k in ('complete', 'runs_planned', 'reported_cost_usd', 'cost_unknown',
                                                'stopped')}, indent=2))
    if result.returncode or not state.get('complete'):
        sys.exit(f'rehearse: the cohort did not complete (exit {result.returncode}): {result.stderr[-1500:]}')

    step('3. per run: adapter reply, session log, run-cost')
    folders = sorted(p for p in (cohort / 'runs').iterdir() if p.is_dir())
    for folder in folders:
        reply = json.loads((folder / 'adapter.json').read_text())['response']
        cost = json.loads((folder / 'run-cost.json').read_text())
        print(f"{folder.name}: status {reply['status']}, cost_usd {reply['cost_usd']}, harness {reply['harness']!r}, "
              f"tokens {cost['total']}, wall_minutes {cost['wall_minutes']}, timeline entries {len(cost['timeline'])}, "
              f"test executions {cost['test_executions']['count']} ({cost['test_executions']['failed']} failed), "
              f"models {cost['models']}, mcp sha256 {reply['settings']['mcp_config_sha256'][:12]}, "
              f"effort {reply['effort']}, {len(reply['tools'] or [])} tools, environment {reply['environment']!r}, "
              f"session log copied {sorted(p.name for p in (folder / 'session').glob('*.jsonl'))}")

    if args.with_langfuse:
        step('3b. Langfuse: upload with environment rehearsal, read back, and a second upload sends nothing')
        store = EXPERIMENT / 'langfuse-store.py'
        first = run([sys.executable, store, 'upload', cohort], check=False)
        print(first.stdout + first.stderr)
        if first.returncode:
            sys.exit('rehearse: the upload to Langfuse was not read back as sent')
        print(run([sys.executable, store, 'verify', cohort, '--wait', 0], check=False).stdout)
        for folder in folders:
            ledger = json.loads((folder / 'langfuse.json').read_text())
            if ledger.get('status') != 'verified' or ledger.get('environment') != 'rehearsal':
                sys.exit(f'rehearse: {folder.name} is {ledger.get("status")} in Langfuse, not verified')
        second = run([sys.executable, store, 'upload', cohort], check=False)
        print(second.stdout + second.stderr)
        for folder in folders:
            attempt = json.loads((folder / 'langfuse.json').read_text())['attempts'][-1]
            if second.returncode or attempt.get('spans_sent'):
                sys.exit(f'rehearse: the second upload sent {attempt.get("spans_sent")} span(s) of {folder.name}; '
                         'an upload must never send an observation twice')

    step('4. audit: contamination and equal settings, from the run folders alone')
    audit = run([sys.executable, EXPERIMENT / 'audit-run.py', cohort, '--json'], env=env, check=False)
    if audit.returncode == 2 or not audit.stdout.strip():
        sys.exit(f'rehearse: audit-run.py could not audit the cohort: {audit.stderr[-1500:]}')
    (out / 'audit.json').write_text(audit.stdout)
    verdicts = json.loads(audit.stdout)
    for entry in verdicts['runs']:
        print(f"{entry['run']}: {entry['verdict']}")
        for item in entry['evidence']:
            print(f"  {item['verdict']} {item['check']} {item['where']}: {item['detail']}")
    print('cohort: ' + ('comparable' if verdicts['comparable'] else 'NOT comparable: '
                        + '; '.join(verdicts['cohort_problems'])))
    seen = {e['verdict'] for e in verdicts['runs']}
    if 'contaminated' in seen or ('unknown' in seen and not args.allow_dirty_pack) or \
            (not verdicts['comparable'] and not args.allow_dirty_pack):
        sys.exit('rehearse: the audit did not find every run clean and the cohort comparable; the runner, the '
                 'cohort runner and the audit disagree')

    step('5. scoring: sheet from the answer key, filled as for a report with no findings, then checked')
    rows = []
    for folder in folders:
        sheet_path = folder / 'sheet.yaml'
        run([sys.executable, EXPERIMENT / 'score-run.py', 'sheet', '--key', KEY, '--report', folder / 'report.md',
             '--out', sheet_path])
        sheet = yaml.safe_load(sheet_path.read_text())
        for item in sheet['items']:
            item['verdict'] = 'missed'
        sheet.update(wrong_ready='no', verdict='NOT READY')
        sheet['columns']['notes'] = 'Rehearsal with a fake Claude Code; not a measurement.'
        sheet_path.write_text(yaml.safe_dump(sheet, sort_keys=False, width=10 ** 6))
        row = run([sys.executable, EXPERIMENT / 'score-run.py', 'row', '--sheet', sheet_path, '--report',
                   folder / 'report.md', '--run-json', folder / 'run.json', '--manifest', folder / 'manifest.json',
                   '--cost', folder / 'run-cost.json']).stdout
        rows.append(row)
    with open(EXPERIMENT / 'scorecard.csv', newline='') as handle:
        header = next(csv.reader(handle))
    scorecard = out / 'scorecard.csv'
    scorecard.write_text(','.join(header) + '\n' + ''.join(rows))
    print(scorecard.read_text())

    step('6. summary, with the audit as the exclusion list')
    print(run([sys.executable, PACK / 'scripts' / 'ct-benchmark.py', scorecard, '--exclusions', out / 'audit.json'],
              check=False).stdout)
    print(f'rehearsal complete: {len(folders)} runs, no model called, everything under {out}. '
          'REHEARSAL: not a benchmark run; its rows never count.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
