"""ct-env.py clock and job: move the server's test clock through a seam the product provides, read it back,
and run a declared scheduled job on demand.

  clock now              JSON: host time, the time the product reports through run.clock.now, the offset
  clock set TIME         move the seam to an ISO 8601 time with an offset (2027-01-15T09:00:00Z)
  clock advance DURATION move it forward by 500ms, 45s, 30m, 2h or 3d (at most 400d)
  clock real             move it back to real time
  job NAME               run run.jobs[NAME] once

`seam_reports_target: true` means the time the product reports through run.clock.now moved to the requested
time. It does not show that every part of the product uses that clock; only a flow's outcome shows that.
A move must be more than twice run.clock.tolerance, or an unmoved clock would also read as on target. After
the move, a read-back that is also within reach of where an unmoved clock would be now (for example because
run.clock.set took a long time) is `cannot tell`, reported as seam_reports_target: false.
After `real`, `moved` stays true (or `cannot tell`) until the read-back shows real time.
`clock now` and `status` run an argument-array run.clock.now only when no other ct-env command holds the
target's lock; otherwise they report `cannot tell`.
Every move and job run is appended to .clickthrough/runs/env/<target>-clock.jsonl.
"""
import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import re
import ssl
import time
import urllib.error
import urllib.request

from ct_env_run import Refusal, append_jsonl, argv_of, now_text, read_json, refused, run_command, scrubbed_tail, write_json

COMMANDS = ('clock', 'job')
# Same units, limit and accepted forms as ct_quick.parse_duration / parse_time (a test pins that they agree).
UNITS_MS = {'ms': 1, 's': 1000, 'm': 60000, 'h': 3600000, 'd': 86400000}
MAX_ADVANCE_MS = 400 * 24 * 3600 * 1000
JOB_TIMEOUT = 120
SET_TIMEOUT = 60
NOW_TIMEOUT = 30
CAVEAT = 'only a flow\'s outcome shows that the code under test uses this clock'


def parse_time(value):
    """ISO 8601 date-time with an explicit offset, such as 2026-03-01T09:00:00Z, as an aware datetime."""
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d{3}|\.\d{6})?)?(Z|[+-]\d\d:\d\d)', value):
        raise ValueError('time must be an ISO 8601 date-time with an offset, such as 2026-03-01T09:00:00Z')
    return datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)


def parse_duration(value):
    """Milliseconds from an integer number of milliseconds or a string such as 500ms, 45s, 30m, 2h or 3d."""
    if isinstance(value, int) and not isinstance(value, bool):
        ms = value
    elif isinstance(value, str) and re.fullmatch(r'(\d{1,9})(ms|s|m|h|d)', value):
        number, unit = re.fullmatch(r'(\d+)(ms|s|m|h|d)', value).groups()
        ms = int(number) * UNITS_MS[unit]
    else:
        ms = 0
    if not 1 <= ms <= MAX_ADVANCE_MS:
        raise ValueError('duration must be a positive number of milliseconds or a duration such as 45s, 30m, 2h '
                         'or 3d, at most 400d')
    return ms


def iso(moment):
    return moment.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def register(subs):
    p = subs.add_parser('clock', help='read, move or restore the server test clock through run.clock')
    p.add_argument('verb', choices=('now', 'set', 'advance', 'real'))
    p.add_argument('value', nargs='?', help='set: ISO 8601 time with an offset; advance: a duration such as 15d')
    j = subs.add_parser('job', help='run a scheduled job declared under run.jobs once')
    j.add_argument('name')


def mode(args):
    return 'no-lock' if args.action == 'clock' and args.verb == 'now' else 'lock'


def handle(env, root, stack, args):
    try:
        if args.action == 'job':
            return cmd_job(env, stack, args)
        return cmd_clock(env, stack, args)
    except Refusal as exc:
        return refused(exc)


class CannotTell(Exception):
    pass


def distinguishable(cfg, distance):
    """True when a move of `distance` (a timedelta) is more than twice the read-back tolerance, so a clock that did
    not move cannot read as on target."""
    return abs(distance.total_seconds()) > 2 * cfg['tolerance_s']


def too_loose(cfg, distance):
    return (f'cannot tell: the move ({abs(distance.total_seconds()):g}s) is not more than twice run.clock.tolerance '
            f'({cfg["tolerance_s"]:g}s), so a clock that did not move would also read as on target')


def config(env, run):
    """run.clock as {now, set, tolerance_s}, or None when it is not declared."""
    value = run.get('clock')
    if value is None:
        return None
    if not isinstance(value, dict):
        raise env.EnvError('run.clock must be a mapping with now, set and optional tolerance')
    now = value.get('now')
    if isinstance(now, str):
        kind, _, path = now.strip().partition(' ')
        if kind.upper() != 'GET' or not path.strip().startswith('/'):
            raise env.EnvError('run.clock.now must be "GET /path" on base_url or an argument array')
    elif now is not None:
        now = argv_of(env, now, 'run.clock.now')
    setter = argv_of(env, value['set'], 'run.clock.set') if value.get('set') is not None else None
    try:
        tolerance = parse_duration(value.get('tolerance', '5s')) / 1000
    except ValueError as exc:
        raise env.EnvError(f'run.clock.tolerance: {exc}')
    return {'now': now, 'set': setter, 'tolerance_s': tolerance}


def parse_reported(text):
    text = text.strip()
    try:
        data = json.loads(text)
    except ValueError:
        data = text
    if isinstance(data, dict):
        data = data.get('now')
    if not isinstance(data, str):
        raise CannotTell('cannot tell the server time: the answer is not an ISO 8601 time or JSON with a string "now"')
    try:
        return parse_time(data.strip())
    except ValueError:
        raise CannotTell('cannot tell the server time: the answer is not an ISO 8601 time with an offset')


def read_now(env, stack, cfg):
    """The time the product reports through run.clock.now. Raises CannotTell."""
    now = cfg['now']
    if now is None:
        raise CannotTell('cannot tell the server time: run.clock.now is not declared')
    if isinstance(now, str):
        url = stack.base_url.rstrip('/') + now.strip().partition(' ')[2].strip()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), env.LoopbackRedirects(),
                                             urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
        try:
            with opener.open(url, timeout=5) as response:
                body = response.read(4096).decode('utf-8', 'replace')
        except urllib.error.HTTPError as exc:
            raise CannotTell(f'cannot tell the server time: run.clock.now answered HTTP {exc.code}')
        except (OSError, ValueError) as exc:
            raise CannotTell(f'cannot tell the server time: {exc}')
        return parse_reported(body)
    try:
        with contextlib.redirect_stdout(io.StringIO()):  # keeps the JSON of `clock now` and `status` clean
            stack.check_destinations()
    except env.EnvError as exc:
        raise CannotTell(f'cannot tell the server time: run.clock.now was not run: {exc}')
    code, log = run_command(env, stack, 'clock-now', now, None, NOW_TIMEOUT)
    if code != 0:
        raise CannotTell('cannot tell the server time: run.clock.now ' + ('timed out' if code is None else f'exited {code}'))
    return parse_reported(log.read_text(errors='replace'))


def reading(env, stack, cfg):
    """(server time, host time just after it was read), as a baseline for move(). Raises CannotTell."""
    server = read_now(env, stack, cfg)
    return server, datetime.now(timezone.utc)


def unlocked_read(env, stack, cfg):
    """read_now for commands that run without the target's lock (`clock now`, `status`). An argument-array
    run.clock.now runs a project command and writes its log, so it runs only when no other ct-env command holds
    the lock. Raises CannotTell."""
    if isinstance(cfg['now'], str):
        return read_now(env, stack, cfg)
    try:
        handle = stack.lock()
    except env.EnvError:
        raise CannotTell('cannot tell the server time: another ct-env command holds this target\'s lock, so '
                         'run.clock.now was not run')
    try:
        return read_now(env, stack, cfg)
    finally:
        handle.close()


def recorded_baseline(stack):
    """(server time, host time) from the last recorded move, or None."""
    record = read_json(paths(stack)[0])
    offset = record.get('offset_from_host_s') if isinstance(record, dict) else None
    if not isinstance(offset, (int, float)) or isinstance(offset, bool):
        return None
    host = datetime.now(timezone.utc)
    return host + timedelta(seconds=offset), host


def paths(stack):
    return stack.dir / f'{stack.name}-clock.json', stack.dir / f'{stack.name}-clock.jsonl'


def move(env, stack, cfg, target, requested, baseline=None):
    """Run run.clock.set toward `target` (None: real time) and read the clock back. Returns the record.
    `baseline` is (server time, host time) read just before, from reading(); for `real` without one, the clock
    is read here first, or the last recorded offset is used. The read-back counts as on target only when it is
    within reach of the target and cannot also be explained by a clock that did not move.
    Assumes the caller holds the target's lock."""
    if baseline is None and target is None:
        try:
            baseline = reading(env, stack, cfg)
        except CannotTell:
            baseline = recorded_baseline(stack)
    started = time.monotonic()
    code, log = run_command(env, stack, 'clock-set', cfg['set'], {'CT_CLOCK_TO': iso(target) if target else 'real'},
                            SET_TIMEOUT)
    record = {'at': now_text(), 'requested': requested, 'target': iso(target) if target else 'real', 'set_exit': code,
              'moved': True if target is not None else 'cannot tell', 'server_after': None, 'offset_from_host_s': None,
              'seam_reports_target': False}
    if code != 0:
        record['reason'] = 'run.clock.set ' + ('timed out' if code is None else f'exited {code}') + f'; log: {stack.rel(log)}'
        if code:
            record['tail'] = scrubbed_tail(env, stack, log)
    else:
        try:
            after = read_now(env, stack, cfg)
        except CannotTell as exc:
            record['reason'] = str(exc)
        else:
            host = datetime.now(timezone.utc)
            slack = cfg['tolerance_s'] + (time.monotonic() - started)
            goal = target or host
            on_target = abs((after - goal).total_seconds()) <= slack
            unmoved = None
            if baseline is not None:
                server_before, host_before = baseline
                already = abs((server_before - host_before).total_seconds()) <= cfg['tolerance_s']
                if not (target is None and already):  # a clock already at real time needs no move to read real
                    unmoved = server_before + (host - host_before)
            ambiguous = on_target and unmoved is not None and abs((after - unmoved).total_seconds()) <= slack
            record.update(server_after=iso(after), offset_from_host_s=round((after - host).total_seconds(), 1),
                          seam_reports_target=on_target and not ambiguous)
            if target is None:
                record['moved'] = 'cannot tell' if ambiguous else not on_target
            if ambiguous:
                record['reason'] = (f'cannot tell: run.clock.set and the read-back took {slack - cfg["tolerance_s"]:.1f}s, '
                                    f'so a clock that did not move would also read within {slack:.1f}s of the '
                                    'requested time')
            elif not on_target:
                record['reason'] = 'run.clock.now does not report the requested time after run.clock.set'
    last, history = paths(stack)
    write_json(last, record)
    append_jsonl(history, {'kind': 'clock', **record})
    return record


def report(env, record):
    env.say(f'seam_reports_target: {str(record["seam_reports_target"]).lower()}')
    if record.get('server_after'):
        env.say(f'server time now: {record["server_after"]} (offset from this machine {record["offset_from_host_s"]}s)')
        if record['target'] != 'real':
            env.say(f'browser: install the page clock at the same time, clock_install time {record["server_after"]}')
    if record.get('reason'):
        env.say(record['reason'])
    if record.get('tail'):
        env.say(record['tail'])
    env.say(f'note: {CAVEAT}')


def cmd_clock(env, stack, args):
    cfg = config(env, stack.run)
    if cfg is None:
        raise Refusal('run.clock is not declared; ct-env cannot move a server clock without a seam the product provides')
    if args.verb == 'now':
        host = datetime.now(timezone.utc)
        try:
            server = unlocked_read(env, stack, cfg)
        except CannotTell as exc:
            env.say(json.dumps({'host_time': iso(host), 'server_time': 'cannot tell', 'detail': str(exc)}, indent=2))
            return 1
        env.say(json.dumps({'host_time': iso(host), 'server_time': iso(server),
                            'offset_s': round((server - host).total_seconds(), 1),
                            'source': 'run.clock.now'}, indent=2))
        return 0
    if cfg['now'] is None or cfg['set'] is None:
        raise Refusal('run.clock needs both now and set: without run.clock.now the move cannot be checked, and ct-env '
                      'will not move a clock it cannot read back')
    stack.check_destinations()
    if args.verb == 'real':
        if args.value:
            raise Refusal('clock real takes no value')
        record = move(env, stack, cfg, None, 'real')
    else:
        if not args.value:
            raise Refusal(f'clock {args.verb} needs a value')
        try:
            target = parse_time(args.value) if args.verb == 'set' else None
            ms = parse_duration(args.value) if args.verb == 'advance' else None
        except ValueError as exc:
            raise Refusal(f'clock {args.verb}: {exc}')
        try:
            before, host_before = reading(env, stack, cfg)
        except CannotTell as exc:
            raise Refusal(f'{exc}; nothing was moved')
        if target is None:
            target = before + timedelta(milliseconds=ms)
        if not distinguishable(cfg, target - before):
            raise Refusal(too_loose(cfg, target - before) + '; nothing was moved')
        record = move(env, stack, cfg, target, f'{args.verb} {args.value}', (before, host_before))
    report(env, record)
    return 0 if record['seam_reports_target'] else 1


def live_status(env, stack):
    """status: the recorded clock and, when the stack is up, the offset read from the product now."""
    try:
        cfg = config(env, stack.run)
    except env.EnvError as exc:
        return {'clock': {'error': str(exc)}}
    record = read_json(paths(stack)[0])
    if cfg is None and record is None:
        return {}
    out = {'recorded': {k: record.get(k) for k in ('at', 'moved', 'offset_from_host_s', 'seam_reports_target')}
           if isinstance(record, dict) else None}
    if cfg is None or cfg['now'] is None:
        out['live_offset_s'] = 'cannot tell (run.clock.now is not declared)'
    elif not stack.read_state():
        out['live_offset_s'] = 'not read: ct-env has not started the stack'
    else:
        try:
            out['live_offset_s'] = round((unlocked_read(env, stack, cfg) - datetime.now(timezone.utc)).total_seconds(), 1)
        except CannotTell as exc:
            out['live_offset_s'] = 'cannot tell'
            out['detail'] = str(exc)
    return {'clock': out}


def status(env, stack):
    try:
        return live_status(env, stack)
    except Exception as exc:  # status never fails because of the clock
        return {'clock': {'error': str(exc)}}


def down_note(env, stack):
    record = read_json(paths(stack)[0])
    if isinstance(record, dict) and record.get('moved'):
        said = 'may still be moved' if record['moved'] == 'cannot tell' else 'was moved'
        env.say(f'note: the clock record says the server test clock {said}. The seam may keep that time after down '
                '(for example a file it reads); after the next up, run ct-env.py clock real')


def server_time_for_job(env, stack):
    """The time run.clock.now reports just before a job runs, 'cannot tell', or 'not declared'."""
    try:
        cfg = config(env, stack.run)
    except env.EnvError:
        return 'cannot tell (run.clock is not valid)'
    if cfg is None or cfg['now'] is None:
        return 'not declared'
    try:
        return iso(read_now(env, stack, cfg))
    except CannotTell:
        return 'cannot tell'


def cmd_job(env, stack, args):
    jobs = stack.run.get('jobs')
    if jobs is not None and not isinstance(jobs, dict):
        raise env.EnvError('run.jobs must map job names to argument arrays')
    jobs = jobs or {}
    if args.name not in jobs:
        raise Refusal(f'no job {args.name!r} under run.jobs; declared: ' + (', '.join(sorted(map(str, jobs))) or 'none'))
    if not env.SAFE.fullmatch(args.name):
        raise Refusal('job names must be letters, digits, _ or -')
    argv = argv_of(env, jobs[args.name], f'run.jobs.{args.name}')
    stack.check_destinations()
    timeout = args.timeout or JOB_TIMEOUT
    server_time = server_time_for_job(env, stack)
    code, log = run_command(env, stack, f'job-{args.name}', argv, None, timeout)
    record = {'at': now_text(), 'job': args.name, 'server_time_before': server_time, 'exit': code,
              'timed_out': code is None, 'log': stack.rel(log)}
    jobs_path = stack.dir / f'{stack.name}-jobs.json'
    previous = read_json(jobs_path)
    write_json(jobs_path, {**(previous if isinstance(previous, dict) else {}), args.name: record})
    append_jsonl(paths(stack)[1], {'kind': 'job', **record})
    if code is None:
        env.say(f'job {args.name}: exceeded {timeout:g}s and its process group was stopped; log: {stack.rel(log)}')
        return 1
    env.say(f'job {args.name}: exited {code} (log: {stack.rel(log)})')
    if code:
        env.say(scrubbed_tail(env, stack, log))
    env.say('This shows the job ran and its exit code, not what it did; the flow\'s assertions show that.')
    return 0 if code == 0 else 1
