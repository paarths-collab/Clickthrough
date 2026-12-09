#!/usr/bin/env python3
"""A token or time cap for an audit, counted from the Claude Code session logs.

Usage:
    python3 ct-budget.py set [--tokens N --count total|uncached] [--minutes M] --by "<who, where>"
    python3 ct-budget.py clear --by "<who, where>"
    python3 ct-budget.py status [--transcript PATH] [--run-id RUN] [--json] [--save]
    python3 ct-budget.py hook      # Claude Code PreToolUse / PostToolUse hook: event JSON on stdin

`set` writes .clickthrough/runs/budget.json. The cap covers the audit across
sessions until a person clears it. Counting starts when the first cap is set.
`--count` says which token kinds count: `total` (input + output + cache
creation + cache reads; cache reads usually dominate) or `uncached` (cache
reads left out). There is no default. Minutes are wall-clock minutes since the
cap was set.

`status` prints the counts and one state: within (exit 0), no cap set (exit 0),
reached (exit 3), CANNOT TELL (exit 2: no log, a token kind the cap needs is
not in the logs, the logs are not in Claude Code's format, or the budget file
exists but cannot be used). `--save` writes
tokens, minutes and tokens_breakdown into the run's run.json, counting only log
entries from the run's started_at on, and records what they cover
(tokens_covers). It refuses (exit 2, nothing changed) when either is unknown.

`hook` counts the session's log at each tool call. At 50%, 80% and 100% of a
cap it tells the agent once. Once a cap is reached it denies tool calls that
start more work (shell commands, subagents, web and MCP tools) and allows
reading, writing .clickthrough/next.md and the current run's report.md and
decisions.md, and a few commands that start no new test work (`ct-check.py`,
`ct-budget.py status`, `ct-dashboard.py`, `ct.py status`, `ct-risk.py` and
`ct-risk.py gate`, with only the options listed in docs/budgets.md);
`status --save` writes run.json and `ct-dashboard.py` writes its HTML page. The hook finds the project by
.clickthrough/flows.yaml or .clickthrough/runs/budget.json, stopping at the
top level of a linked git worktree (a linked worktree has its own budget);
with no budget file there is no cap. A budget file that exists but is a symlink, unreadable
or malformed is not "no cap": `status` says CANNOT TELL, the hook says once
per session that the cap was not checked, and `set` and `clear` refuse.

The budget is a cooperative cap, not a security control. It stops an honest
agent that keeps going by accident. It does not stop an agent or a person who
decides to remove it: anyone with a shell can delete the budget file, take the
hook out of the settings or change the installed scripts. Removing it leaves a
trace only where one is recorded: `ct-budget.py clear` adds an entry to the
budget file's history; deleting the file or switching the hook off records
nothing.

While a cap is set, the hook also denies a Bash command, or a Write or Edit
path, whose text names runs/budget.json, runs/budget-state.json or
`ct-budget.py` followed by `set` or `clear` (a plain text check, any letter
case). This guards against accidents only: a command that spells those names
another way (a variable, a glob, a path relative to runs/, another language,
a moved or deleted folder) gets past it. Raising or clearing the cap is the
person's decision, made from their own terminal.

Reaching the cap is stopped work, never a pass: it changes no flow status and
no verdict, and flows not run stay unrun. The counts are plain tokens from the
harness log, not plan usage or money. Anything that runs outside the hook is
not counted or stopped. Codex and Cursor logs are not read: there `status`
says CANNOT TELL unless given a Claude Code transcript.

Exit codes: 0 within or no cap, 1 usage error or refused, 2 CANNOT TELL,
3 reached. `hook` always exits 0 and answers in JSON.
"""
import argparse
import contextlib
from datetime import datetime, timezone
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ct_core import atomic_json  # noqa: E402
import ct_usage  # noqa: E402

EXIT_OK, EXIT_USAGE, EXIT_CANNOT_TELL, EXIT_REACHED = 0, 1, 2, 3
BUDGET, STATE, LOCK = 'budget.json', 'budget-state.json', 'budget-state.lock'
THRESHOLDS = (50, 80, 100)
GAP_SECONDS = 300
NOT_PLAN = 'plain tokens counted from the session logs, not plan usage or money'
RAISE = ('Raising or clearing the cap is the person\'s decision, made from their own terminal: '
         'python3 .clickthrough/bin/ct-budget.py set ... --by "<who>"')
MINUTES_BASIS = 'minutes are wall-clock minutes since the cap was set'
COOPERATIVE = ('This is a cooperative cap, not a security control: it stops an honest agent that keeps going by '
               'accident, not an agent or person who decides to remove it (docs/budgets.md).')
SUBAGENTS = ('Subagent usage counts once its log is on disk next to the session log; a subagent that is still '
             'running may not be counted yet.')
READ_ONLY_TOOLS = {'Read', 'Glob', 'Grep', 'LS', 'TodoWrite'}
WRITE_TOOLS = {'Write', 'Edit', 'MultiEdit', 'NotebookEdit'}
REF = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_./-]*')
SAFE_COMMAND = re.compile(r'[A-Za-z0-9_./=:,+@%-]+(?: [A-Za-z0-9_./=:,+@%-]+)*\Z')


class Refused(Exception):
    pass


def now():
    return time.time()


def iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace('+00:00', 'Z')


def print_safe(text, stream=None):
    stream = stream or sys.stdout
    stream.flush()
    if hasattr(stream, 'buffer'):
        stream.buffer.write((text + '\n').encode('utf-8', errors='replace'))
    else:
        stream.write(text + '\n')
    stream.flush()


# ---------------------------------------------------------------- files

def find_project(start):
    for folder in (start, *start.parents):
        if (folder / '.clickthrough').is_dir():
            return folder
    return None


def runs_dir(root):
    return Path(root) / '.clickthrough' / 'runs'


def read_json(path):
    try:
        if Path(path).is_symlink():
            return None
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value \
        and value not in (float('inf'), float('-inf'))


def read_budget(root):
    """(budget, problem). No budget file, or a cleared cap: (None, None), which means no cap. A file that exists but
    is a symlink, unreadable or malformed: (None, why), so callers can say the cap was not checked."""
    path = runs_dir(root) / BUDGET
    if not os.path.lexists(path):
        return None, None
    if path.is_symlink():
        return None, 'is a symlink'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return None, 'cannot be read as JSON (%s)' % type(exc).__name__
    if not isinstance(data, dict):
        return None, 'is not a JSON object'
    tokens, minutes = data.get('tokens_cap'), data.get('minutes_cap')
    if tokens is None and minutes is None:
        return None, None
    if tokens is not None and not (isinstance(tokens, int) and not isinstance(tokens, bool) and tokens > 0):
        return None, 'has a tokens_cap that is not a positive whole number'
    if tokens is not None and data.get('count') not in ct_usage.COUNTS:
        return None, 'has a token cap whose count is not total or uncached'
    if minutes is not None and not (is_number(minutes) and minutes > 0):
        return None, 'has a minutes_cap that is not a positive number'
    if not (is_number(data.get('counted_from')) and data['counted_from'] > 0):
        return None, 'has no usable counted_from time'
    return data, None


def unreadable_text(problem):
    return ('Clickthrough budget: .clickthrough/runs/budget.json exists but %s, so the cap was not checked. Fix or '
            'delete it by hand (`ct-budget.py set` and `clear` refuse until then).' % problem)


@contextlib.contextmanager
def locked(root):
    folder = runs_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / LOCK
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def write_json(path, data):
    if Path(path).is_symlink():
        raise Refused('%s is a symlink; refusing to write through it' % path)
    atomic_json(path, data)


def current_run(root):
    try:
        run_id = (runs_dir(root) / 'CURRENT').read_text(encoding='utf-8').strip()
    except OSError:
        return None
    return run_id if run_id and '/' not in run_id and run_id not in ('.', '..') else None


# ---------------------------------------------------------------- measuring

def cap_text(budget):
    parts = []
    if budget.get('tokens_cap'):
        parts.append('%s %s tokens' % (format(budget['tokens_cap'], ','), budget['count']))
    if budget.get('minutes_cap'):
        parts.append('%s minutes' % format(budget['minutes_cap'], 'g'))
    return ' and '.join(parts)


def measure(budget, totals, at):
    """{'tokens': used or None, 'minutes': used, 'tokens_measurable': bool, 'fractions': {...}, 'reached': [...]}"""
    since = budget['counted_from']
    out = {'minutes': round(max(0.0, at - since) / 60, 2), 'tokens': None, 'fractions': {}, 'reached': []}
    if budget.get('tokens_cap'):
        used = totals.get(budget['count']) if totals else None
        out['tokens'] = used
        if used is not None:
            out['fractions']['tokens'] = used / budget['tokens_cap']
    if budget.get('minutes_cap'):
        out['fractions']['minutes'] = out['minutes'] / budget['minutes_cap']
    out['tokens_measurable'] = not budget.get('tokens_cap') or out['tokens'] is not None
    out['reached'] = [kind for kind, fraction in out['fractions'].items() if fraction >= 1]
    return out


def used_text(budget, used):
    parts = []
    if budget.get('tokens_cap'):
        parts.append('%s of %s %s tokens' % ('unknown' if used['tokens'] is None else format(used['tokens'], ','),
                                             format(budget['tokens_cap'], ','), budget['count']))
    if budget.get('minutes_cap'):
        parts.append('%s of %s minutes' % (format(used['minutes'], 'g'), format(budget['minutes_cap'], 'g')))
    return '; '.join(parts)


# ---------------------------------------------------------------- set / clear

def positive(kind):
    def parse(text):
        try:
            value = kind(text)
        except ValueError:
            raise argparse.ArgumentTypeError('must be a positive number')
        if value <= 0 or value != value or value == float('inf'):
            raise argparse.ArgumentTypeError('must be a positive number')
        return value
    return parse


def cmd_set(root, args):
    if args.tokens is None and args.minutes is None:
        raise Refused('give at least one cap: --tokens N (with --count) or --minutes M')
    if args.tokens is not None and args.count is None:
        raise Refused('--tokens needs --count total or --count uncached: say which token kinds the cap counts '
                      '(%s; %s)' % (ct_usage.COUNTS['total'], ct_usage.COUNTS['uncached']))
    if args.count is not None and args.tokens is None:
        raise Refused('--count only goes with --tokens')
    by = (args.by or '').strip()
    if not by:
        raise Refused('--by is required: who set the cap, and where they said so')
    with locked(root):
        path = runs_dir(root) / BUDGET
        problem = read_budget(root)[1]
        if problem:
            raise Refused('the budget file %s exists but %s; fix or delete it by hand first' % (path, problem))
        old = read_json(path) or {}
        active = bool(old.get('tokens_cap') or old.get('minutes_cap'))
        at = now()
        data = {
            'version': 1,
            'tokens_cap': args.tokens,
            'count': args.count,
            'minutes_cap': args.minutes,
            # Counting starts when a cap is first set; raising it later keeps the same start.
            'counted_from': old.get('counted_from') if active and old.get('counted_from') else at,
            'set_by': by,
            'set_at': iso(at),
            'token_definition': ct_usage.COUNTS.get(args.count) if args.count else None,
            'history': list(old.get('history') or []) + [
                {'action': 'set', 'at': iso(at), 'by': by, 'tokens_cap': args.tokens, 'count': args.count,
                 'minutes_cap': args.minutes}],
        }
        write_json(path, data)
    print_safe('Budget set: %s, counted from %s (by %s).' % (cap_text(data), iso(data['counted_from']), by))
    if args.tokens is not None:
        print_safe('Token count: %s. These are %s.' % (ct_usage.COUNTS[args.count], NOT_PLAN))
    if args.minutes is not None:
        print_safe('Minutes: wall-clock minutes since %s.' % iso(data['counted_from']))
    print_safe('Enforced only in Claude Code with the budget hook installed. ' + COOPERATIVE)
    return EXIT_OK


def cmd_clear(root, args):
    by = (args.by or '').strip()
    if not by:
        raise Refused('--by is required: who cleared the cap, and where they said so')
    with locked(root):
        path = runs_dir(root) / BUDGET
        problem = read_budget(root)[1]
        if problem:
            raise Refused('the budget file %s exists but %s; fix or delete it by hand' % (path, problem))
        old = read_json(path)
        if not old:
            print_safe('No budget is set; nothing changed.')
            return EXIT_OK
        at = now()
        old.update(tokens_cap=None, count=None, minutes_cap=None, counted_from=None, token_definition=None)
        old['history'] = list(old.get('history') or []) + [{'action': 'clear', 'at': iso(at), 'by': by}]
        write_json(path, old)
    print_safe('Budget cleared (by %s).' % by)
    return EXIT_OK


# ---------------------------------------------------------------- status

def status_logs(root, transcript, run_id):
    if transcript:
        return ct_usage.find_logs(transcript), 'the transcript given'
    state = read_json(runs_dir(root) / STATE) or {}
    paths = []
    for name in state.get('transcripts') or []:
        paths += [p for p in ct_usage.find_logs(name) if p not in paths]
    if paths:
        return paths, 'the session logs the hook recorded'
    run_id = run_id or current_run(root)
    if run_id:
        return ct_usage.find_logs(runs_dir(root) / run_id / 'raw'), 'the logs collect-run.sh copied into the run'
    return [], 'no logs'


def cmd_status(root, args):
    budget, problem = read_budget(root)
    since = budget['counted_from'] if budget else None
    paths, where = status_logs(root, args.transcript, args.run_id)
    totals = ct_usage.analyse(paths, GAP_SECONDS, since) if paths else None
    report = {'version': 1, 'logs': [str(p) for p in paths], 'logs_from': where, 'counted_from': iso(since) if since else None,
              'tokens': {kind: totals.get(kind) if totals else None for kind in ct_usage.KINDS + ('total', 'uncached')},
              'log_wall_minutes': totals.get('wall_minutes') if totals else None,
              'log_active_minutes': totals.get('active_minutes') if totals else None,
              'definition': ct_usage.DEFINITION, 'note': NOT_PLAN, 'limit': COOPERATIVE,
              'budget': budget}
    if budget:
        used = measure(budget, totals, now())
        report['minutes_since_cap'] = used['minutes']
        unmeasured = None if used['tokens_measurable'] else (
            'no session log found' if not paths else
            'the logs do not report the token kinds the cap counts (%s)' % budget['count'])
        if used['reached']:  # a measured cap is reached: the hook is already denying
            state, code = 'reached', EXIT_REACHED
            if unmeasured:
                report['reason'] = 'token cap CANNOT TELL: ' + unmeasured
        elif unmeasured:
            state, code = 'CANNOT TELL', EXIT_CANNOT_TELL
            report['reason'] = unmeasured
        else:
            state, code = 'within', EXIT_OK
        report['fractions'] = used['fractions']
    elif problem:  # a budget file that exists but cannot be used is not "no cap"
        state, code = 'CANNOT TELL', EXIT_CANNOT_TELL
        report['reason'] = 'the budget file .clickthrough/runs/budget.json exists but %s; the cap is not checked' % problem
    else:
        state, code = 'no cap set', EXIT_OK
    report['state'] = state
    if args.save:
        saved = save_run(root, args.run_id, paths)
        if saved:
            print_safe('ct-budget: %s; run.json was not changed' % saved, sys.stderr)
            code = EXIT_CANNOT_TELL
        else:
            report['saved'] = True
    if args.json:
        print_safe(json.dumps(report, indent=2))
        return code
    t = report['tokens']

    def n(value):
        return 'unknown' if value is None else format(value, ',')
    lines = ['Clickthrough budget (%s)' % NOT_PLAN,
             'Logs: %d file(s), from %s' % (len(paths), where)]
    if since:
        lines.append('Counted from: %s' % iso(since))
    lines.append('Tokens: input %s, output %s, cache_creation %s, cache_read %s; total %s; uncached %s'
                 % tuple(n(t[k]) for k in ct_usage.KINDS + ('total', 'uncached')))
    lines.append('Minutes in the logs: wall %s, active %s (information only)'
                 % (report['log_wall_minutes'], report['log_active_minutes']))
    if budget:
        lines.append('Cap: %s (set by %s at %s)' % (cap_text(budget), budget.get('set_by'), budget.get('set_at')))
        lines.append('Used: %s' % used_text(budget, used))
    lines.append('State: %s%s' % (state, ' (%s)' % report['reason'] if report.get('reason') else ''))
    if state == 'reached':
        lines.append('Reaching the cap stops work; it is not a pass. Flows not run stay unrun.')
    lines.append(COOPERATIVE)
    print_safe('\n'.join(lines))
    return code


def save_run(root, run_id, paths):
    """Write the run's own counts into run.json (log entries at or after its started_at); a reason when refused."""
    run_id = run_id or current_run(root)
    if not run_id:
        return 'no current run (runs/CURRENT) and no --run-id'
    path = runs_dir(root) / run_id / 'run.json'
    data = read_json(path)
    if data is None:
        return 'cannot read %s' % path
    started = ct_usage.parse_time(data.get('started_at')) if isinstance(data.get('started_at'), str) else None
    if started is None:
        return 'run.json has no readable started_at, so the run\'s share of the logs is unknown'
    totals = ct_usage.analyse(paths, GAP_SECONDS, started) if paths else None
    if not totals or totals.get('total') is None or totals.get('wall_minutes') is None:
        return 'tokens or minutes since the run started are unknown in these logs'
    data['tokens'] = totals['total']
    data['minutes'] = totals['wall_minutes']
    data['tokens_breakdown'] = {kind: totals[kind] for kind in ct_usage.KINDS}
    data['tokens_breakdown']['definition'] = 'total = input + output + cache_creation + cache_read'
    data['tokens_covers'] = {
        'from': data['started_at'], 'logs': [str(p) for p in paths],
        'note': ('assistant messages in these logs at or after the run started; minutes are wall-clock minutes '
                 'between the first and last log entry since then, gaps between sessions included. A session of '
                 'other work in the same logs after the run started is counted too.')}
    try:
        write_json(path, data)
    except (OSError, Refused) as exc:
        return 'cannot write %s: %s' % (path, exc)
    return None


# ---------------------------------------------------------------- hook

def hook_root(cwd):
    """The project: the registry root ct-hook.py finds (.clickthrough/flows.yaml), or a nearer folder upward that
    holds .clickthrough/runs/budget.json, so a moved or missing flows.yaml does not switch the cap off. Like
    ct-hook.py's find_root, the search stops at the top level of a linked git worktree: a linked worktree has its
    own budget, and one nested in a checkout never picks up that checkout's cap."""
    base = Path(cwd or os.getcwd()).resolve()
    module = None
    try:
        spec = importlib.util.spec_from_file_location('ct_hook_for_budget', HERE / 'ct-hook.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception:  # noqa: BLE001 - no ct-hook.py: fall back to a plain upward search
        module = None
    tree = None
    if module is not None:
        start = next((p for p in (base, *base.parents) if p.is_dir()), None)
        tree = module.git_tree(start) if start else None
    stop = tree[0] if tree and tree[1] else None
    folders = [base, *base.parents]
    if stop is not None and stop in folders:
        folders = folders[:folders.index(stop) + 1]
    by_budget = next((f for f in folders if os.path.lexists(runs_dir(f) / BUDGET)), None)
    if module is not None:
        by_registry = module.find_root(cwd)
    else:
        by_registry = next((f for f in folders if (f / '.clickthrough/flows.yaml').is_file()), None)
    by_registry = Path(by_registry).resolve() if by_registry else None
    if by_budget and (by_registry is None or by_budget.is_relative_to(by_registry)):
        return by_budget
    return by_registry


def inside(root, raw, cwd):
    """The project-relative path a tool would write, or None when it is outside, a symlink or unclear."""
    if not isinstance(raw, str) or not raw or '\0' in raw:
        return None
    path = Path(raw) if os.path.isabs(raw) else Path(cwd or root) / raw
    path = Path(os.path.normpath(str(path)))
    if path.is_symlink():
        return None
    try:
        real = Path(os.path.realpath(path.parent)) / path.name
        return real.relative_to(Path(os.path.realpath(root))).as_posix()
    except ValueError:
        return None


# The one guard the hook keeps while a cap is set: a plain, case-insensitive substring check on the text of a
# Bash command or on the path a Write or Edit tool names. It is a guard against accidents only; a command that
# spells the names another way (a variable, a glob, a path relative to runs/, another language, a moved or
# deleted folder) gets past it.
GUARDED_NAMES = ('runs/' + BUDGET, 'runs/' + STATE)
GUARDED_COMMAND = re.compile(r'ct-budget\.py(?:\s+[^\s;&|()]+)*?\s+(?:set|clear)(?![^\s;&|)])')


def names_budget(text):
    """True when the text literally names runs/budget.json, runs/budget-state.json or `ct-budget.py ... set|clear`
    within one command (the words between stop at ;, &, | and parentheses)."""
    if not isinstance(text, str):
        return False
    text = text.casefold()
    return any(name in text for name in GUARDED_NAMES) or bool(GUARDED_COMMAND.search(text))


def bin_script(root, raw, cwd):
    rel = inside(root, raw, cwd)
    if rel is None or not rel.startswith('.clickthrough/bin/') or rel.count('/') != 2:
        return None
    return rel.rsplit('/', 1)[1]


def allowed_command(root, command, cwd):
    """True only for the exact commands allowed at the cap (they start no test work; `ct-budget.py status --save`
    writes run.json and ct-dashboard.py writes HTML); anything unclear is False."""
    if not isinstance(command, str):
        return False
    text = command.strip()
    if not SAFE_COMMAND.match(text):
        return False
    argv = text.split(' ')
    if len(argv) < 2 or argv[0] != 'python3':
        return False
    script, rest = bin_script(root, argv[1], cwd), argv[2:]
    if script == 'ct-check.py':
        i = 0
        while i < len(rest):
            if rest[i] in ('--json', '--require-ready', '--require-review'):
                i += 1
            elif rest[i] == '--stage' and i + 1 < len(rest) and re.fullmatch(r'[a-z]+', rest[i + 1]):
                i += 2
            else:
                return False
        return True
    if script == 'ct-budget.py':
        return bool(rest) and rest[0] == 'status' and set(rest[1:]) <= {'--json', '--save'}
    if script == 'ct-risk.py':  # runs Git, ct-affected.py and ct-check.py
        gate = rest[:1] == ['gate']
        i = 1 if gate else 0
        while i < len(rest):
            if rest[i] == '--json' and not gate:
                i += 1
            elif rest[i] == '--base' and i + 1 < len(rest) and REF.fullmatch(rest[i + 1]):
                i += 2
            else:
                return False
        return True
    if script == 'ct-dashboard.py':
        return not rest
    if script == 'ct.py':
        return bool(rest) and rest[0] == 'status' and set(rest[1:]) <= {'--json'}
    return False


def writable_at_cap(root):
    names = {'.clickthrough/next.md'}
    run = current_run(root)
    if run:
        names |= {'.clickthrough/runs/%s/report.md' % run, '.clickthrough/runs/%s/decisions.md' % run}
    return names


def file_arg(tool_input):
    for key in ('file_path', 'notebook_path', 'path'):
        if isinstance(tool_input.get(key), str):
            return tool_input[key]
    return None


def decide(root, event, reached, budget, used):
    """A deny reason for this PreToolUse, or None to allow."""
    tool = event.get('tool_name')
    data = event.get('tool_input') if isinstance(event.get('tool_input'), dict) else {}
    cwd = event.get('cwd') or str(root)
    text = data.get('command') if tool == 'Bash' else file_arg(data) if tool in WRITE_TOOLS else None
    if names_budget(text):
        return ('Clickthrough budget: this %s call names the budget file, its state file or ct-budget.py set/clear, '
                'and a cap is set. %s %s' % (tool, RAISE, COOPERATIVE))
    if not reached:
        return None
    if tool in READ_ONLY_TOOLS:
        return None
    if tool in WRITE_TOOLS:
        rel = inside(root, file_arg(data), cwd)
        if rel is not None and rel in writable_at_cap(root):
            return None
    if tool == 'Bash' and allowed_command(root, data.get('command'), cwd):
        return None
    basis = ([NOT_PLAN] if budget.get('tokens_cap') else []) + ([MINUTES_BASIS] if budget.get('minutes_cap') else [])
    return ('Clickthrough budget reached: %s (%s; counted since %s). Tool %s is blocked: no more test runs, '
            'shell commands, subagents or web tools. Write .clickthrough/next.md (what is left) and the run\'s '
            'report.md, then stop. If the Stop hook asks you to rerun flows, those runs are blocked by the budget: '
            'write next.md and end the session; do not retry. Reaching the cap is stopped work, not a pass. %s %s'
            % (used_text(budget, used), '; '.join(basis), iso(budget['counted_from']), tool or '(unknown)', RAISE,
               COOPERATIVE))


def notes(budget, used, state):
    """Messages for thresholds first crossed now; marks them in `state`."""
    fired = set(state.get('fired') or [])
    out = []
    for kind, fraction in sorted(used['fractions'].items()):
        cap = budget['tokens_cap'] if kind == 'tokens' else budget['minutes_cap']
        crossed = [pct for pct in THRESHOLDS if fraction * 100 >= pct and '%s:%s:%s' % (kind, cap, pct) not in fired]
        if not crossed:
            continue
        fired |= {'%s:%s:%s' % (kind, cap, pct) for pct in THRESHOLDS if fraction * 100 >= pct}
        top = max(crossed)
        if kind == 'tokens':
            what = ('%d%% of the %s-token cap used (%s %s tokens, %s; %s)'
                    % (top, format(cap, ','), format(used['tokens'], ','), budget['count'],
                       ct_usage.COUNTS[budget['count']], NOT_PLAN))
        else:
            what = '%d%% of the %s-minute cap used (%s wall-clock minutes since the cap was set)' % (
                top, format(cap, 'g'), format(used['minutes'], 'g'))
        if top >= 100:
            out.append('Clickthrough budget: the cap is reached: %s. Further test runs, shell commands and subagents '
                       'are blocked by the budget hook. Write .clickthrough/next.md (what is left) and the run\'s '
                       'report.md, then stop. If the Stop hook asks you to rerun flows, those runs are blocked by '
                       'the budget: write next.md and end the session; do not retry. %s %s %s'
                       % (what, RAISE, COOPERATIVE, SUBAGENTS))
        else:
            out.append('Clickthrough budget: %s. Finish the current flow, then write .clickthrough/next.md. %s'
                       % (what, SUBAGENTS))
    state['fired'] = sorted(fired)
    return out


def run_hook(stream):
    try:
        event = json.load(stream)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(event, dict):
        return None
    name = event.get('hook_event_name')
    if name not in ('PreToolUse', 'PostToolUse'):
        return None
    root = hook_root(event.get('cwd'))
    if root is None:
        return None
    budget, problem = read_budget(root)
    if problem:  # the file is there but unusable: say so once per session instead of switching the cap off silently
        with locked(root):
            state_path = runs_dir(root) / STATE
            state = read_json(state_path) or {}
            session = str(event.get('session_id') or event.get('transcript_path') or '')
            noted = [s for s in state.get('noted_unreadable') or [] if isinstance(s, str)]
            if session in noted:
                return None
            state['noted_unreadable'] = noted + [session]
            write_json(state_path, state)
        # additionalContext reaches the agent on both events; systemMessage shows the person too.
        return {'systemMessage': unreadable_text(problem),
                'hookSpecificOutput': {'hookEventName': name, 'additionalContext': unreadable_text(problem)}}
    if budget is None:  # no budget file, or a cleared cap: no cap
        return None
    with locked(root):
        state_path = runs_dir(root) / STATE
        state = read_json(state_path) or {}
        transcripts = [t for t in state.get('transcripts') or [] if isinstance(t, str)]
        path = event.get('transcript_path')
        if isinstance(path, str) and path and os.path.isfile(path) and path not in transcripts:
            transcripts.append(path)
        meter = ct_usage.Meter(state.get('meter'))
        logs = []
        for transcript in transcripts:
            logs += [p for p in ct_usage.find_logs(transcript) if p not in logs]
        meter.update(logs)
        used = measure(budget, meter.totals(budget['counted_from']), now())
        reached = bool(used['reached'])
        messages = []
        session = str(event.get('session_id') or event.get('transcript_path') or '')
        unmeasurable = [s for s in state.get('noted_unmeasurable') or [] if isinstance(s, str)]
        if name == 'PostToolUse' and not used['tokens_measurable'] and session not in unmeasurable:
            messages.append('Clickthrough budget: the token cap cannot be measured from this session\'s log '
                            '(CANNOT TELL); the token cap is not enforced in this session.'
                            + (' The minute cap still is.' if budget.get('minutes_cap') else ''))
            state['noted_unmeasurable'] = unmeasurable + [session]
        if name == 'PostToolUse':
            messages += notes(budget, used, state)
        reason = decide(root, event, reached, budget, used) if name == 'PreToolUse' else None
        state.update(version=1, transcripts=transcripts, meter=meter.state(), last=used)
        write_json(state_path, state)
    if reason:
        return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                       'permissionDecisionReason': reason}}
    if messages:
        if name == 'PostToolUse':
            return {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': '\n'.join(messages)}}
        return {'systemMessage': '\n'.join(messages)}
    return None


def cmd_hook():
    try:
        answer = run_hook(sys.stdin)
    except Exception as exc:  # noqa: BLE001 - a broken hook must not stop the session; say the cap was not checked
        answer = {'systemMessage': 'Clickthrough budget hook error (%s: %s); the cap was not checked for this '
                                   'tool call.' % (type(exc).__name__, exc)}
    if answer:
        print_safe(json.dumps(answer))
    return EXIT_OK


# ---------------------------------------------------------------- main

class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print_safe('ct-budget: usage error: %s' % message, sys.stderr)
        sys.exit(EXIT_USAGE)


def main(argv=None):
    parser = Parser(prog='ct-budget.py', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project', help='project root (default: the nearest folder upward that holds .clickthrough/)')
    sub = parser.add_subparsers(dest='command', required=True)
    p_set = sub.add_parser('set', help='set or change the cap (a person\'s decision)')
    p_set.add_argument('--tokens', type=positive(int), help='token cap (a positive whole number)')
    p_set.add_argument('--count', choices=('total', 'uncached'), help='which token kinds the cap counts (required with --tokens)')
    p_set.add_argument('--minutes', type=positive(float), help='wall-clock minutes from when the cap is first set')
    p_set.add_argument('--by', help='who set the cap, and where (text, recorded as given)')
    p_clear = sub.add_parser('clear', help='remove the cap')
    p_clear.add_argument('--by', help='who cleared the cap, and where')
    p_status = sub.add_parser('status', help='counts so far and the state')
    p_status.add_argument('--transcript', help='a Claude Code session log (.jsonl) to read instead')
    p_status.add_argument('--run-id', help='run whose raw/ logs to read and whose run.json --save writes (default CURRENT)')
    p_status.add_argument('--json', action='store_true', help='print machine-readable JSON')
    p_status.add_argument('--save', action='store_true', help='write tokens, minutes and tokens_breakdown into run.json')
    sub.add_parser('hook', help='Claude Code PreToolUse/PostToolUse hook (event JSON on stdin)')
    args = parser.parse_args(argv)
    if args.command == 'hook':
        return cmd_hook()
    root = Path(args.project).resolve() if args.project else find_project(Path.cwd().resolve())
    if root is None or not (root / '.clickthrough').is_dir():
        parser.error('no .clickthrough/ folder here or above; run from an installed project or pass --project')
    try:
        if args.command == 'set':
            return cmd_set(root, args)
        if args.command == 'clear':
            return cmd_clear(root, args)
        return cmd_status(root, args)
    except Refused as exc:
        print_safe('ct-budget: refused: %s. Nothing was written.' % exc, sys.stderr)
        return EXIT_USAGE


if __name__ == '__main__':
    sys.exit(main())
