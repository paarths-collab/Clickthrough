#!/usr/bin/env python3
"""Run every local flow once, from a clean start: boot, seed, run each flow, stop.

Usage:
    python3 ct-run-all.py [--harness NAME] [--environment TEXT] [--timeout SECONDS]
        -- COMMAND ... {test_file} ...
    python3 ct-run-all.py --runner "COMMAND ..."        (for a value held in a variable)

One command for CI, a self-hosted machine and a pre-push hook. It does, in order:

  1. `ct-env.py up`, then `ct-env.py seed` when `run.seed` is declared;
  2. `ct-new-run.py --mode recheck` for a fresh run;
  3. for each flow in flows.yaml that has a `test_file` and whose `target` is the
     one being run (default `local`): `ct-env.py reset` when `run.reset` is
     declared, then `ct.py run --update` with your command;
  4. `ct-env.py down`, always, also after an error, Ctrl-C, SIGTERM or a closed
     terminal (SIGHUP, unless ignored as under nohup). A stack that was already
     up before this command started is left running.

A project that declares no stack (neither `run.boot` nor `run.base_url`, for
example a command-line tool) has steps 1 and 4 skipped, and says so; `stack` is
null in the schedule. `run.install` and `run.services` run only as part of
starting a stack, so with no stack they are refused, and no flow runs. When a
step of `ct-env.py` fails, its own last message (not the product's log) is part
of the error.

`{test_file}` and `{flow_id}` in the command are replaced for each flow. A command
with neither gets the test file appended (`-- node` runs `node <test_file>`).
`--runner` takes the same command as one string, split like a shell would split
it but never run by a shell. Nothing from flows.yaml is parsed as a command.

Credentials: before anything starts, the environment variable names the run
needs are collected from `run.env`, the target's `accounts` and `inbox`, and
each persona's `env` list. If any is unset or empty (GitHub Actions gives a
pull request from a fork an empty string for `${{ secrets.NAME }}`), nothing is booted and no flow is run: a test that
fails for want of a key would be recorded as the product failing. The missing
NAMES are reported, never values, the exit code is 2, and under GitHub Actions
one warning annotation says so. The gate then has no receipts and answers
CANNOT TELL. `--allow-missing-env` runs the flows anyway, for projects whose
tests stub those services; the schedule still lists the missing names.

It never gates and never posts: run `ct-check.py --require-ready` (or
`ct-summary.py --run`) afterwards. A failing flow is a result, not an error here.

Standard output is one JSON schedule: the run id, each flow that ran with its
outcome and exit code, and each flow that did not run with the reason. It is a
schedule log, not evidence; the receipts are. Everything else goes to standard error.

Exit codes:
    0    every selected flow ran (pass or fail; the gate decides)
    1    usage error
    2    named credentials are missing, the stack could not start or seed, or a
         selected flow could not be run
    130  interrupted; the running flow was stopped and the stack taken down

Needs PyYAML.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import shlex
import signal
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import read_registry, write_or_drop  # noqa: E402

HERE = Path(__file__).resolve().parent
NOTE = ('Schedule log, not evidence: each flow that ran has its own receipt from ct.py run. '
        'This command does not gate; run ct-check.py --require-ready for the verdict.')
STOP_GRACE = 15
VAR = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
UPPER_VAR = re.compile(r'[A-Z_][A-Z0-9_]*')   # accounts/inbox may hold other text; only NAMES_LIKE_THIS count


class Parser(argparse.ArgumentParser):
    def error(self, message):  # exit 1; 2 means "could not run"
        sys.stderr.write('ct-run-all: %s\n' % message)
        sys.exit(1)


class Interrupted(Exception):
    pass


# SIGHUP is a closed terminal. The children run in their own sessions, so it reaches only this process.
STOP_SIGNALS = [getattr(signal, name) for name in ('SIGINT', 'SIGTERM', 'SIGHUP') if hasattr(signal, name)]


def ignore_stop_signals():
    for number in STOP_SIGNALS:
        signal.signal(number, signal.SIG_IGN)


def on_signal(signum, frame):
    ignore_stop_signals()   # one interrupt is enough; nothing may stop the cleanup
    raise Interrupted()


def say(text):
    write_or_drop(sys.stderr, 'ct-run-all: ' + text + '\n')


class Children:
    """Runs one child at a time in its own process group, so an interrupt can stop it."""

    def __init__(self):
        self.current = None

    def run(self, argv, cwd, capture=False, both=False):
        """(exit code, captured stdout or ''). The child's other output goes to standard error.

        With `both`, (exit code, stdout, stderr): each captured on its own, kept apart."""
        self.current = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE if capture or both else sys.stderr,
                                        stderr=subprocess.PIPE if both else sys.stderr,
                                        text=True, start_new_session=True)
        try:
            out, err = self.current.communicate()
            if both:
                return self.current.returncode, out or '', err or ''
            return self.current.returncode, out or ''
        finally:
            self.stop()

    def stop(self):
        proc, self.current = self.current, None
        if proc is None or proc.poll() is not None:
            return
        for sig, wait in ((signal.SIGTERM, STOP_GRACE), (signal.SIGKILL, 5)):
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                return
            try:
                proc.wait(timeout=wait)
                return
            except subprocess.TimeoutExpired:
                continue


def needed_env(registry, target):
    """Environment variable NAMES the run declares it needs, in a stable order."""
    names = []
    run = registry.get('run') if isinstance(registry.get('run'), dict) else {}
    if isinstance(run.get('env'), list):
        names += [n for n in run['env'] if isinstance(n, str) and VAR.fullmatch(n)]
    entry = next((t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == target), {})
    accounts = entry.get('accounts') if isinstance(entry.get('accounts'), dict) else {}
    for value in list(accounts.values()) + [entry.get('inbox')]:
        if isinstance(value, str) and UPPER_VAR.fullmatch(value):
            names.append(value)
    for persona in registry.get('personas') or []:
        if isinstance(persona, dict) and isinstance(persona.get('env'), list):
            names += [n for n in persona['env'] if isinstance(n, str) and VAR.fullmatch(n)]
    return list(dict.fromkeys(names))


ENV_PREFIX = 'Clickthrough ct-env: '


def env_step(children, env_tool, step, root):
    """Run one ct-env.py step; (exit code, ct-env's own message, for the error).

    The product cannot write into the reason: ct-env sends what boot, install, seed and
    reset print to a log file, and reports a failure on its standard error as one message,
    its own words on the first line and the log's tail after it. So the reason is the first
    line of that message, read from ct-env's standard error kept apart from its standard
    output. Everything is still copied to standard error."""
    code, out, err = children.run(env_tool + [step], root, both=True)
    for text in (out, err):
        if text:
            write_or_drop(sys.stderr, text if text.endswith('\n') else text + '\n')
    own = [line[len(ENV_PREFIX):].strip() for line in err.splitlines() if line.startswith(ENV_PREFIX)]
    return code, (own[0] if own else '')


def failed(what, step, code, reason):
    return '%s (ct-env.py %s exited %s%s)' % (what, step, code, ': ' + reason if reason else '')


def tool(name):
    return [sys.executable, str(HERE / name)]


def flow_command(command, flow_id, test_file):
    if any('{test_file}' in a or '{flow_id}' in a for a in command):
        return [a.replace('{flow_id}', flow_id).replace('{test_file}', test_file) for a in command]
    return command + [test_file]


def select(registry, target):
    """(flows to run, [{id, reason}] for the rest), in registry order."""
    chosen, skipped = [], []
    for flow in registry['flows']:
        if not isinstance(flow, dict):
            skipped.append({'id': None, 'reason': 'not a mapping in flows.yaml'})
            continue
        fid, test_file = flow.get('id'), flow.get('test_file')
        declared = flow.get('target') or 'local'
        if not isinstance(fid, str) or not fid.strip():
            skipped.append({'id': fid, 'reason': 'flow id must be a nonempty string; quote it in flows.yaml'})
        elif declared != target:
            skipped.append({'id': fid, 'reason': 'target is %s, not %s' % (declared, target)})
        elif not isinstance(test_file, str) or not test_file:
            skipped.append({'id': fid, 'reason': 'no test_file (blocked or not written yet)'})
        else:
            chosen.append(flow)
    return chosen, skipped


def run_flow(children, root, args, run_id, flow, command):
    fid = flow['id']
    argv = tool('ct.py') + ['--project', str(root), 'run', '--flow', fid, '--run-id', run_id,
                            '--target', args.target, '--environment', args.environment, '--update',
                            *(['--suite-command'] if args.suite_command else []),
                            '--timeout', str(args.timeout), '--', *flow_command(command, fid, flow['test_file'])]
    code, out = children.run(argv, root, capture=True)
    try:
        printed = json.loads(out)
    except ValueError:
        printed = None
    if isinstance(printed, dict) and printed.get('status') in ('pass', 'fail'):
        return {'id': fid, 'outcome': printed['status'], 'exit_code': code,
                'result': (printed.get('last_run') or {}).get('result')}
    return {'id': fid, 'outcome': 'error', 'exit_code': code,
            'reason': 'the runner exited %s without a receipt; see standard error' % code}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    command = []
    if '--' in argv:
        at = argv.index('--')
        argv, command = argv[:at], argv[at + 1:]
    parser = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project', default='.', help='project root (default: current directory)')
    parser.add_argument('--target', default='local', choices=('local',),
                        help='which flows to run; only the local test stack is ever operated on')
    parser.add_argument('--harness', default='local', help='recorded on the run (default: local)')
    parser.add_argument('--environment', default='%s %s, ct-run-all' % (platform.system(), platform.machine()),
                        help='non-secret environment/version description recorded on each receipt')
    parser.add_argument('--timeout', type=float, default=300, help='per-flow timeout in seconds, passed to ct.py run')
    parser.add_argument('--allow-missing-env', action='store_true',
                        help='run the flows even when named credentials are unset (the tests stub those services)')
    parser.add_argument('--runner', help='the test command as one string, instead of giving it after --')
    parser.add_argument('--suite-command', action='store_true',
                        help='the command runs each flow\'s test without naming its test_file (one suite command for all flows); '
                             'passed to every ct.py run, which records it on the receipt and in the READY verdict')
    args = parser.parse_args(argv)
    if args.runner is not None and command:
        parser.error('give the test command after -- or with --runner, not both')
    if args.runner is not None:
        try:
            command = shlex.split(args.runner)
        except ValueError as exc:
            parser.error('--runner cannot be split into a command: %s' % exc)
    if not command:
        parser.error("give the command that runs one test file after --, for example: -- node '{test_file}'")
    if args.timeout <= 0:
        parser.error('--timeout must be positive')
    root = Path(args.project).resolve()
    try:
        registry = read_registry(root)
    except Exception as exc:
        parser.error('cannot read .clickthrough/flows.yaml in %s: %s' % (root, exc))
    run_block = registry.get('run') if isinstance(registry.get('run'), dict) else {}
    has_stack = bool(run_block.get('boot') or run_block.get('base_url'))
    chosen, skipped = select(registry, args.target)

    schedule = {'version': 1, 'run_id': None, 'target': args.target, 'harness': args.harness,
                'flows': [], 'not_run': skipped, 'missing_env': [],
                'stack': {'started_here': False, 'stopped': None} if has_stack else None,
                'error': None, 'interrupted': False, 'exit_code': None, 'note': NOTE}
    # Empty counts as missing: `${{ secrets.NAME }}` is '' in a fork's pull request, not unset.
    missing = [n for n in needed_env(registry, args.target) if not os.environ.get(n)] if chosen else []
    schedule['missing_env'] = missing
    if missing and not args.allow_missing_env:
        names = ', '.join(missing)   # names only; each matched VAR, so nothing here can forge an annotation
        schedule['error'] = 'credentials not available: ' + names
        schedule['not_run'] += [{'id': f['id'], 'reason': 'credentials not available: ' + names} for f in chosen]
        schedule['exit_code'] = 2
        say('not run: %s %s not set (or empty) in this environment. Nothing was booted and no flow was run, so this is not '
            'a product failure. Set the names, or pass --allow-missing-env if the tests stub those services.'
            % (names, 'is' if len(missing) == 1 else 'are'))
        if os.environ.get('GITHUB_ACTIONS') == 'true':
            print('::warning title=Clickthrough flows not run::Not run: credentials %s are not available to this job '
                  '(for example a pull request from a fork). This is not a product failure.' % names,
                  file=sys.stderr, flush=True)
        print(json.dumps(schedule, indent=2))
        return 2
    if missing:
        say('running with credentials unset (--allow-missing-env): ' + ', '.join(missing))
    children = Children()
    env_tool = tool('ct-env.py') + ['--project', str(root), '--target', args.target]
    state_file = root / '.clickthrough/runs/env' / (args.target + '.json')
    for number in STOP_SIGNALS:
        # A hang-up ignored on entry (nohup) stays ignored.
        if number != getattr(signal, 'SIGHUP', None) or signal.getsignal(number) != signal.SIG_IGN:
            signal.signal(number, on_signal)
    pending = list(chosen)
    try:
        if has_stack:
            # A stack that is already up was started by someone else: use it, and leave it up.
            schedule['stack']['started_here'] = not state_file.exists()
            code, reason = env_step(children, env_tool, 'up', root)
            if code != 0:
                raise RuntimeError(failed('the test stack did not start', 'up', code, reason))
        else:
            unrun = [key for key in ('install', 'services') if run_block.get(key)]
            if unrun:
                # ct-env.py does these only while it starts a stack. Skipping them would make the
                # tests fail for want of their setup, and that would read as the product failing.
                raise RuntimeError('%s declared, but no stack is (no run.boot or run.base_url), and ct-env.py does '
                                   'them only when it starts one. No flow was run, so this is not a product '
                                   'failure. Prepare them before ct-run-all.py and remove them from flows.yaml, '
                                   'or declare the stack' % ' and '.join('run.' + k for k in unrun))
            say('no stack is declared (no run.boot or run.base_url in flows.yaml): running the flows without '
                'starting one')
        if run_block.get('seed'):
            code, reason = env_step(children, env_tool, 'seed', root)
            if code != 0:
                raise RuntimeError(failed('seeding failed', 'seed', code, reason))
        code, out = children.run(tool('ct-new-run.py') + ['--project', str(root), '--mode', 'recheck',
                                                          '--harness', args.harness], root, capture=True)
        run_dir = out.strip().splitlines()[-1] if out.strip() else ''
        if code != 0 or not run_dir:
            raise RuntimeError('a run could not be started (ct-new-run.py exited %s)' % code)
        schedule['run_id'] = os.path.basename(run_dir)
        while pending:
            flow = pending[0]
            if run_block.get('reset'):  # known data before each flow
                code, reason = env_step(children, env_tool, 'reset', root)
                if code != 0:
                    pending.pop(0)
                    schedule['flows'].append({'id': flow['id'], 'outcome': 'error', 'exit_code': None,
                                              'reason': 'not run: ' + failed('reset failed', 'reset', code, reason)})
                    continue
            result = run_flow(children, root, args, schedule['run_id'], flow, command)
            pending.pop(0)
            schedule['flows'].append(result)
    except Interrupted:
        schedule['interrupted'] = True
        say('interrupted; stopping the running step and the stack')
    except (RuntimeError, OSError) as exc:
        schedule['error'] = str(exc)
        say(str(exc))
    finally:
        ignore_stop_signals()   # nothing may stop the cleanup
        children.stop()
        why = 'interrupted before it ran' if schedule['interrupted'] else 'not reached: ' + str(schedule['error'])
        schedule['not_run'] += [{'id': f['id'], 'reason': why} for f in pending]
        if schedule['stack'] and schedule['stack']['started_here']:
            try:
                code, _ = children.run(env_tool + ['down'], root)
                schedule['stack']['stopped'] = code == 0
            except OSError as exc:
                schedule['stack']['stopped'] = False
                say('could not run ct-env.py down: %s' % exc)
            if not schedule['stack']['stopped']:
                say('the stack may still be running; run ct-env.py down')
    could_not_run = bool(schedule['error']) or bool(pending) or any(f['outcome'] == 'error' for f in schedule['flows'])
    schedule['exit_code'] = 130 if schedule['interrupted'] else (2 if could_not_run else 0)
    write_or_drop(sys.stdout, json.dumps(schedule, indent=2) + '\n')
    return schedule['exit_code']


if __name__ == '__main__':
    sys.exit(main())
