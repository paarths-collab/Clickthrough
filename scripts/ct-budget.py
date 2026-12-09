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
not in the logs, or the logs are not in Claude Code's format). `--save` writes
tokens, minutes and tokens_breakdown into the run's run.json, counting only log
entries from the run's started_at on, and records what they cover
(tokens_covers). It refuses (exit 2, nothing changed) when either is unknown.

`hook` counts the session's log at each tool call. At 50%, 80% and 100% of a
cap it tells the agent once. Once a cap is reached it denies tool calls that
start more work (shell commands, subagents, web and MCP tools) and allows
reading, writing .clickthrough/next.md and the current run's report.md and
decisions.md, and a few read-only commands (`ct-check.py`, `ct-budget.py
status`, `ct-dashboard.py`, `ct.py status`, `ct-risk.py` and `ct-risk.py
gate`, each with `--base REF` at most). While a cap is set it also denies
Write and Edit tools on the budget files, everything in .clickthrough/bin/ and
the Claude Code settings (in any letter case, or by another name for the same
file), and shell commands that plainly name them, run
`ct-budget.py` other than `status`, run `git clean` or `git stash -a/-u`, name
.clickthrough/bin/ other than in a read-only command or by running a script
there with python, or remove, move or chmod .clickthrough,
.clickthrough/runs, .clickthrough/bin or .claude (or a glob that matches them
or is directly in them). The shell check reads the command text only: before
the cap, a command that hides the names (variables, string building, `cd`
first, `xargs`, another language) or reaches them through a wider path (`rm -rf
.` or `..`) can still change or delete them, and deleting the budget file
removes the cap. The agent may record the first cap in the person's
words; only the person raises or clears it, from their own terminal.

This is a stop at tool boundaries for a cooperating agent in Claude Code. It is
not a security boundary: a person can switch the hook off, and anything that
runs outside the hook is not counted or stopped. The counts are plain tokens
from the harness log, not plan usage or money. Codex and Cursor logs are not
read: there `status` says CANNOT TELL unless given a Claude Code transcript.

Exit codes: 0 within or no cap, 1 usage error or refused, 2 CANNOT TELL,
3 reached. `hook` always exits 0 and answers in JSON.
"""
import argparse
import contextlib
from datetime import datetime, timezone
import fcntl
import fnmatch
import importlib.util
import json
import os
from pathlib import Path
import posixpath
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
RAISE = ('Only the person can raise or clear the cap, from their own terminal: '
         'python3 .clickthrough/bin/ct-budget.py set ... --by "<who>"')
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


def load_budget(root):
    data = read_json(runs_dir(root) / BUDGET)
    if not data or not (data.get('tokens_cap') or data.get('minutes_cap')):
        return None
    return data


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
        if path.is_symlink():
            raise Refused('%s is a symlink; refusing to write through it' % path)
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
    print_safe('Enforced only in Claude Code with the budget hook installed (docs/budgets.md).')
    return EXIT_OK


def cmd_clear(root, args):
    by = (args.by or '').strip()
    if not by:
        raise Refused('--by is required: who cleared the cap, and where they said so')
    with locked(root):
        path = runs_dir(root) / BUDGET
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
    budget = load_budget(root)
    since = budget['counted_from'] if budget else None
    paths, where = status_logs(root, args.transcript, args.run_id)
    totals = ct_usage.analyse(paths, GAP_SECONDS, since) if paths else None
    report = {'version': 1, 'logs': [str(p) for p in paths], 'logs_from': where, 'counted_from': iso(since) if since else None,
              'tokens': {kind: totals.get(kind) if totals else None for kind in ct_usage.KINDS + ('total', 'uncached')},
              'log_wall_minutes': totals.get('wall_minutes') if totals else None,
              'log_active_minutes': totals.get('active_minutes') if totals else None,
              'definition': ct_usage.DEFINITION, 'note': NOT_PLAN, 'budget': budget}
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
    try:
        spec = importlib.util.spec_from_file_location('ct_hook_for_budget', HERE / 'ct-hook.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.find_root(cwd)
    except Exception:  # noqa: BLE001 - no ct-hook.py: look for the registry upward
        for folder in (Path(cwd or os.getcwd()).resolve(), *Path(cwd or os.getcwd()).resolve().parents):
            if (folder / '.clickthrough/flows.yaml').is_file():
                return folder
    return None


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


def protected(rel):
    """The budget files, every installed script (the hook imports some and allows others at the cap) and the
    Claude Code settings. Letter case is ignored: on a case-insensitive file system (the macOS default)
    `.Clickthrough/BIN/x` is the same file."""
    rel = rel.casefold()
    return (rel.startswith('.clickthrough/bin/') or rel.startswith('.clickthrough/runs/budget')
            or rel in ('.claude/settings.json', '.claude/settings.local.json'))


def same_as_protected(root, raw, cwd):
    """True when `raw` is, by file identity, a budget file or a file in .clickthrough/bin/: catches another
    spelling, a symlink or a hard link to them. Only for files and folders that exist."""
    if not isinstance(raw, str) or not raw or '\0' in raw:
        return False
    path = Path(raw) if os.path.isabs(raw) else Path(cwd or root) / raw
    ct = Path(root) / '.clickthrough'
    try:
        if path.exists() and any(other.exists() and os.path.samefile(path, other)
                                 for other in (ct / 'runs' / BUDGET, ct / 'runs' / STATE)):
            return True
        parent = path.parent
        return parent.exists() and (ct / 'bin').is_dir() and os.path.samefile(parent, ct / 'bin')
    except OSError:
        return False


BUDGET_WORDS = ('runs/budget', BUDGET, 'budget-state', 'ct_usage.py', 'ct_core.py', 'ct-hook.py', '.claude/settings')
# A verb anywhere in a segment (read after quotes and backslashes are removed and the segment is split at
# backticks, parentheses and redirects), after a space, `{` or `/` (an absolute path): so `/bin/rm`, `(rm`,
# `env rm`, `sudo -u x rm`, `then rm`, `\rm`, `"rm"` and `` `rm`` count too.
VERB = r'(?:^|[\s/{])(?:%s)\b'
REMOVE_VERB = re.compile(VERB % r'rm|rmdir|mv|unlink|rsync|chmod|chown|trash|tar\b.*\s--remove-files|'
                         r'find\b.*\s-(?:delete|exec\w*|ok\w*)')
# `git clean` (and `git stash -a/-u`) remove or move ignored or untracked files, runs/ among them; options such as
# `-C DIR`, `-c KEY=VALUE` or `--work-tree DIR` may come between git and the subcommand. Git accepts any
# unique prefix of a long option, so `--al` is `--all` and `--inc` is `--include-untracked`.
GIT_CLEAN = re.compile(r'\bgit\b(?:\s+(?:-[Cc]\s+\S+|--(?:git-dir|work-tree|namespace|exec-path|config-env|'
                       r'super-prefix)\s+\S+|-\S+))*\s+(?:clean\b|stash\b.*\s(?:-[a-z]*[au][a-z]*|--a(?:l|ll)?|'
                       r'--i(?:n(?:c[\w-]*)?)?)(?=\s|$))')
# Folders that hold the budget, the hook's scripts or the settings: removing or moving one removes the cap.
GUARDED_FOLDERS = ('.clickthrough', '.clickthrough/runs', '.clickthrough/bin', '.claude')
# The only commands that may name .clickthrough/bin/ while a cap is set, besides running a script there with
# python (`python3 .clickthrough/bin/<script> ...`): they read and do not write. A redirect into bin/ is denied.
BIN_READERS = frozenset(('cat', 'ls', 'head', 'tail', 'wc', 'stat', 'file', 'grep', 'rg', 'diff', 'cmp', 'test',
                         '[', 'echo', 'printf', 'shasum', 'sha256sum', 'md5sum', 'md5'))


def squeeze(text):
    """`a//b` and `a/./b` are `a/b`: other spellings of the same path."""
    return re.sub(r'/(?:\./)+', '/', re.sub(r'/+', '/', text))


def braces(word):
    """The words a simple brace expansion such as `.clickthrough/{runs,x}` makes."""
    match = re.match(r'(.*?)\{([^{}]*)\}(.*)', word)
    if not match:
        return [word]
    return [w for alt in match.group(2).split(',') for w in braces(match.group(1) + alt + match.group(3))]


def words(part):
    """The words of one command segment: quotes and backslashes removed anywhere in a word (`.click""through`
    is `.clickthrough`), split at white space, backticks, parentheses and `<`; each `>` is a word of its own."""
    return re.findall(r'>|[^\s<>`()]+', re.sub(r'[\'"\\]', '', part))


def paths(word):
    """The paths a word may name: after brace expansion, with `.`, `..` and doubled slashes resolved, and also
    the value after `=` (`--output=PATH`)."""
    out = []
    for w in braces(word):
        for value in (w, w.split('=', 1)[1] if '=' in w else ''):
            if value:
                out.append(posixpath.normpath(value))
    return out


def same_parts(folder, parts):
    """True when the path parts match the folder's parts, each part as a shell glob (a glob part matches a
    leading dot only when it starts with one, as in the shell)."""
    return len(parts) == len(folder) and all(
        fnmatch.fnmatchcase(f, p) and (p[:1] == '.' or f[:1] != '.') for f, p in zip(folder, parts))


def names_guarded_folder(normalised):
    """True when one of the normalised paths is one of GUARDED_FOLDERS or a path ending in one, or a glob that
    matches one (`.click*`, `.cl*/runs`), or a glob directly in one (`.clickthrough/runs/*.json`)."""
    for path in normalised:
        parts = path.split('/')
        for folder in (f.split('/') for f in GUARDED_FOLDERS):
            if same_parts(folder, parts[-len(folder):]):
                return True
            if (len(parts) > len(folder) and any(c in parts[-1] for c in '*?[')
                    and same_parts(folder, parts[-len(folder) - 1:-1])):
                return True
    return False


def names_bin(word):
    """True when the word names .clickthrough/bin or a path in it, also through `..` or a glob (`b?n`)."""
    for path in paths(word):
        parts = path.split('/')
        if any(same_parts(('.clickthrough', 'bin'), parts[i:i + 2]) for i in range(len(parts) - 1)):
            return True
    return False


def touches_budget(command):
    """True for a shell command that names the budget files, the hook's own scripts or the settings, runs
    ct-budget.py other than `status`, runs `git clean` or `git stash -a/-u`, names .clickthrough/bin/ other
    than in a read-only command or by running a script there with python, or plainly removes, moves or chmods
    .clickthrough, .clickthrough/runs, .clickthrough/bin or .claude (or a glob that matches them or is
    directly in them). A heuristic on the text: a command that hides the names (variables, string building,
    `cd` first, `xargs`, another language) or reaches them through a wider path (`rm -rf .` or `..`) is not
    caught."""
    text = squeeze(command.casefold()) if isinstance(command, str) else ''  # case-insensitive file systems
    if any(word in text for word in BUDGET_WORDS):
        return True
    if any(not re.match(r'\s+status\b', text[m.end():]) for m in re.finditer(r'ct-budget\.py', text)):
        return True
    for part in re.split(r'[|;&\n]', text):
        toks = words(part)
        if not toks:
            continue
        flat = ' '.join(toks)
        normalised = [p for t in toks for p in paths(t)]
        if any(word in path for path in normalised for word in BUDGET_WORDS):
            return True
        if GIT_CLEAN.search(flat):
            return True
        if REMOVE_VERB.search(flat) and names_guarded_folder(normalised):
            return True
        bins = [i for i, t in enumerate(toks) if names_bin(t)]
        if not bins:
            continue
        if any(i and toks[i - 1] == '>' for i in bins):
            return True
        if re.fullmatch(r'python[\d.]*', toks[0]):
            if bins[0] != 1:
                return True
        elif toks[0] not in BIN_READERS:
            return True
    return False


def bin_script(root, raw, cwd):
    rel = inside(root, raw, cwd)
    if rel is None or not rel.startswith('.clickthrough/bin/') or rel.count('/') != 2:
        return None
    return rel.rsplit('/', 1)[1]


def allowed_command(root, command, cwd):
    """True only for the exact read-only commands allowed at the cap; anything unclear is False."""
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
    if script == 'ct-risk.py':  # read-only: runs Git, ct-affected.py and ct-check.py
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
    target = file_arg(data) if tool in WRITE_TOOLS else None
    settings = r'(^|/)\.claude/settings(\.local)?\.json$'
    if isinstance(target, str) and re.search(settings, os.path.normpath(target), re.I):  # `./`, `//`, `..`
        return 'Clickthrough budget: the agent may not edit Claude Code settings while a cap is set. ' + RAISE
    if not reached:
        if tool in WRITE_TOOLS:
            rel = inside(root, target, cwd)
            if (rel is not None and protected(rel)) or same_as_protected(root, target, cwd):
                return ('Clickthrough budget: %s is part of the budget the person set. The agent may not change it; '
                        % (rel or target)) + RAISE
        if tool == 'Bash' and touches_budget(data.get('command')):
            return ('Clickthrough budget: the agent may not set, clear or edit the budget, the installed scripts or '
                    'the hook settings while a cap is set. ' + RAISE)
        return None
    if tool in READ_ONLY_TOOLS:
        return None
    if tool in WRITE_TOOLS:
        rel = inside(root, file_arg(data), cwd)
        if rel is not None and rel in writable_at_cap(root):
            return None
    if tool == 'Bash' and allowed_command(root, data.get('command'), cwd):
        return None
    return ('Clickthrough budget reached: %s (%s, counted since %s). Tool %s is blocked: no more test runs, '
            'shell commands, subagents or web tools. Write .clickthrough/next.md (what is left) and the run\'s '
            'report.md, then stop. If the Stop hook asks you to rerun flows, those runs are blocked by the budget: '
            'write next.md and end the session; do not retry. %s'
            % (used_text(budget, used), NOT_PLAN, iso(budget['counted_from']), tool or '(unknown)', RAISE))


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
                       'the budget: write next.md and end the session; do not retry. %s %s' % (what, RAISE, SUBAGENTS))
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
    budget = load_budget(root)
    if budget is None or not budget.get('counted_from'):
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
        if name == 'PostToolUse' and not used['tokens_measurable'] and not state.get('noted_unmeasurable'):
            messages.append('Clickthrough budget: the token cap cannot be measured from this session\'s log '
                            '(CANNOT TELL); the token cap is not enforced in this session.'
                            + (' The minute cap still is.' if budget.get('minutes_cap') else ''))
            state['noted_unmeasurable'] = True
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
