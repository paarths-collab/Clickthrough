"""ct-env.py prove: run the recorded recipe from stopped and record which of its promises held.

From stopped: up, seed (with reset_check), run.dirty then reset_check must fail, reset then reset_check must
pass, the run.accounts checks, a clock move and back (when run.clock is declared), and down with the port
free. It stops at the first step that fails (without run.dirty it goes on, with reset_restores: cannot tell),
and always moves the clock back and stops what it started. The record, .clickthrough/runs/env/<target>-proof.json, is tied to a digest of the run: block, the
target, the persona ids and the files under clickthrough-tests/stack/; `status` shows whether that still
matches. Nothing reads it to decide a verdict.
"""
from datetime import timedelta
import argparse
import hashlib
import json
import time

import ct_env_accounts
import ct_env_clock
from ct_env_run import Refusal, argv_of, now_text, read_json, recipe_digest, refused, run_command, scrub, write_json

COMMANDS = ('prove',)
ORDER = ('starts', 'seed_verified', 'check_discriminates', 'reset_restores', 'accounts', 'clock_seam_reports_target',
         'stops_clean')
LIMITS = [
    'checked on this machine only; not on a fresh machine or in CI (run prove there for that)',
    'data that outlives down (a container volume) was not removed; this shows seed and reset reach the known state, '
    'not that the store was empty',
    'check_discriminates: yes shows only that run.reset_check notices what run.dirty changes, not that it covers the '
    'data the flows rely on',
]


class Stop(Exception):
    pass


def register(subs):
    p = subs.add_parser('prove', help='run the recipe from stopped and record which of its promises held')
    p.add_argument('--reinstall', action='store_true', help='run run.install even if it already ran')
    p.add_argument('--wait', type=float, default=60, help='seconds to wait for every service check (default 60)')


def mode(args):
    return 'lock'


def handle(env, root, stack, args):
    try:
        return prove(env, stack, args)
    except Refusal as exc:
        return refused(exc)


def failed_step(stack, keys):
    """'cannot tell' when one of the steps timed out (exit None), else 'no'."""
    return 'cannot tell' if any(k in stack.exits and stack.exits[k] is None for k in keys) else 'no'


def install_state(env, stack, args):
    if env.command_of(stack.run, 'install') is None:
        return 'not declared'
    marker = read_json(stack.dir / (stack.name + '-installed.json'))
    digest = hashlib.sha256(json.dumps(env.command_of(stack.run, 'install')).encode()).hexdigest()
    return 'cached' if isinstance(marker, dict) and marker.get('install_sha256') == digest and not args.reinstall else 'ran'


def prove(env, stack, args):
    run = stack.run
    if args.wait <= 0:
        raise Refusal('--wait must be positive')
    for key in ('boot', 'seed', 'reset'):
        if env.command_of(run, key) is None:
            raise Refusal(f'prove needs run.{key}')
    check = env.reset_check_of(run)
    if check is None:
        raise Refusal('prove needs run.reset_check: without it nothing can tell seeded data from changed data')
    dirty = argv_of(env, run['dirty'], 'run.dirty') if run.get('dirty') is not None else None
    accounts = bool(ct_env_accounts.declared_accounts(env, stack))
    clock = ct_env_clock.config(env, run)
    if clock is not None and (clock['now'] is None or clock['set'] is None):
        raise Refusal('run.clock needs both now and set for prove to move it and read it back')
    stack.check_destinations()
    if stack.read_state():
        raise Refusal('prove starts from stopped: ct-env already has a stack up for this target; run down first')
    if env.port_open(stack.port):
        raise Refusal(f'port {stack.port} is already in use by a process ct-env did not start; it will not adopt or '
                      'stop it. Stop it yourself or change run.base_url')
    props = dict.fromkeys(ORDER, 'cannot tell')
    props['accounts'] = 'cannot tell' if accounts else 'not declared'
    props['clock_seam_reports_target'] = 'cannot tell' if clock else 'not declared'
    notes, limits = [], list(LIMITS)
    digest = recipe_digest(stack.root, stack.registry, stack.name)
    install = install_state(env, stack, args)
    step_args = argparse.Namespace(timeout=args.timeout, reinstall=args.reinstall, wait=args.wait)
    timeout = args.timeout or 120
    moved = False
    started = time.time()
    try:
        try:
            env.cmd_up(stack, step_args)
            props['starts'] = 'yes'
        except env.EnvError as exc:
            props['starts'] = 'no'
            notes.append(f'up: {exc}')
            raise Stop()
        stack.exits.clear()
        try:
            env.cmd_step('seed')(stack, step_args)
            props['seed_verified'] = 'yes'
        except env.EnvError as exc:
            props['seed_verified'] = failed_step(stack, ('seed', 'reset_check'))
            notes.append(f'seed: {exc}')
            raise Stop()
        if dirty:
            code, log = run_command(env, stack, 'dirty', dirty, None, timeout)
            if code != 0:
                notes.append('run.dirty ' + ('timed out' if code is None else f'exited {code}') + f'; log: {stack.rel(log)}')
                raise Stop()
            code, log = run_command(env, stack, 'reset_check-after-dirty', check, None, timeout)
            props['check_discriminates'] = 'cannot tell' if code is None else ('yes' if code else 'no')
            if code == 0:
                notes.append('run.reset_check passed after run.dirty changed the data: it cannot tell seeded data from '
                             'changed data')
            if props['check_discriminates'] != 'yes':
                raise Stop()
        else:
            notes.append('run.dirty is not declared: reset ran from an already seeded state, so whether it restores '
                         'changed data cannot be told')
        stack.exits.clear()
        try:
            env.cmd_step('reset')(stack, step_args)
            props['reset_restores'] = 'yes' if dirty else 'cannot tell'
        except env.EnvError as exc:
            props['reset_restores'] = failed_step(stack, ('reset', 'reset_check'))
            notes.append(f'reset: {exc}')
            raise Stop()
        if accounts:
            results = ct_env_accounts.check_accounts(env, stack)
            declared = {k: r for k, r in results.items() if r['signs_in'] != 'not declared'}
            bad = {k: r for k, r in declared.items() if ct_env_accounts.failed(r)}
            props['accounts'] = ('no' if any('no' in (r['signs_in'], r['wrong_password_refused']) for r in bad.values())
                                 else 'cannot tell') if bad else 'yes'
            for k, r in bad.items():
                notes.append(f'accounts {k}: signs_in {r["signs_in"]}, wrong_password_refused {r["wrong_password_refused"]}'
                             + (f' ({r["reason"]})' if r.get('reason') else ''))
            weak = sorted(k for k, r in declared.items() if r['wrong_password_refused'] == 'not run')
            if weak:
                limits.append('accounts: no wrong-password check for ' + ', '.join(weak) + '; signs_in: yes alone is weaker')
            missing = sorted(k for k, r in results.items() if r['signs_in'] == 'not declared')
            if missing:
                limits.append('accounts: no run.accounts command for ' + ', '.join(missing))
            if bad:
                raise Stop()
        if clock:
            try:
                before, host_before = ct_env_clock.reading(env, stack, clock)
            except ct_env_clock.CannotTell as exc:
                notes.append(f'clock: {exc}')
                raise Stop()
            distance = timedelta(days=1)
            if not ct_env_clock.distinguishable(clock, distance):
                notes.append('clock: ' + ct_env_clock.too_loose(clock, distance) + '; the clock was not moved')
                raise Stop()
            moved = True
            forward = ct_env_clock.move(env, stack, clock, before + distance, 'advance 1d (prove)',
                                       (before, host_before))
            back = ct_env_clock.move(env, stack, clock, None, 'real (prove)')
            moved = not back['seam_reports_target']
            props['clock_seam_reports_target'] = 'yes' if forward['seam_reports_target'] and back['seam_reports_target'] else 'no'
            for record in (forward, back):
                if record.get('reason'):
                    notes.append(f'clock {record["requested"]}: {record["reason"]}')
            limits.append('clock: ' + ct_env_clock.CAVEAT)
    except Stop:
        pass
    finally:
        if moved:
            try:
                if not ct_env_clock.move(env, stack, clock, None, 'real (prove cleanup)')['seam_reports_target']:
                    notes.append('clock: could not confirm the clock is back to real time; run ct-env.py clock real')
            except env.EnvError as exc:
                notes.append(f'clock: moving it back failed: {exc}')
        if stack.read_state():
            try:
                env.cmd_down(stack, step_args)
                props['stops_clean'] = 'yes'
            except env.EnvError as exc:
                props['stops_clean'] = 'no'
                notes.append(f'down: {exc}')
        result = {'target': stack.name, 'at': now_text(), 'run_sha256': digest, 'install': install, 'properties': props,
                  'recipe_checks_passed': all(props[k] in ('yes', 'not declared') for k in ORDER),
                  'notes': [scrub(stack, n) for n in notes], 'limits': limits,
                  'logs': {p.name.removeprefix(stack.name + '-').removesuffix('.log'): stack.rel(p)
                           for p in sorted(stack.dir.glob(stack.name + '-*.log')) if p.stat().st_mtime >= started - 1}}
        write_json(stack.dir / f'{stack.name}-proof.json', result)
    env.say(json.dumps(result, indent=2))
    for key in ORDER:
        env.say(f'{key}: {props[key]}')
    env.say('recipe_checks_passed: ' + str(result['recipe_checks_passed']).lower())
    for line in limits:
        env.say('limit: ' + line)
    return 0 if result['recipe_checks_passed'] else 1


def status(env, stack):
    record = read_json(stack.dir / f'{stack.name}-proof.json')
    if not isinstance(record, dict):
        return {'proof': None}
    try:
        current = record.get('run_sha256') == recipe_digest(stack.root, stack.registry, stack.name)
    except Exception:  # status never fails because of the proof record
        current = 'cannot tell'
    return {'proof': {'at': record.get('at'), 'recipe_checks_passed': record.get('recipe_checks_passed'),
                      'current': current}}
