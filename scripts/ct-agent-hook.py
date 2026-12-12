#!/usr/bin/env python3
"""Finish check for Cursor and Codex: the Clickthrough Stop hook behind each harness's own hook format.

    python3 .clickthrough/bin/ct-agent-hook.py --harness cursor   (a Cursor `stop` hook)
    python3 .clickthrough/bin/ct-agent-hook.py --harness codex    (a Codex `Stop` hook)

It reads the harness's stop event on stdin, turns it into the Claude Code Stop
event that `ct-hook.py` reads, runs `ct-hook.py` (next to this file) as a child
process, and writes the answer in the harness's format. All the checking, the
"block at most once per product state" memory and the state file stay in
`ct-hook.py`; this file adds no check of its own (docs/integrations.md).

What it answers:
- `ct-hook.py` blocks (stale or failing flows): Cursor gets `followup_message`,
  Codex gets `{"decision": "block", "reason": ...}`. The reason names the flows
  and the command that reruns them.
- `ct-hook.py` allows: `{}`.
- The check could not run (no `ct-hook.py`, no checker, a crash, a timeout,
  unreadable output, audit data with errors) or the stop event is malformed:
  CANNOT TELL. It never blocks for that. Codex gets the note as
  `systemMessage` (shown to the user); Cursor's `stop` has no field for the
  user, so the note goes to standard error.
- Cursor: `status` other than `completed`, or `loop_count` above 0 (a follow-up
  was already sent): `{}` without running anything. Codex: `stop_hook_active`
  true: `{}` without running anything.

It never says READY: the release verdict is `ct-check.py --require-ready`, run
in a fresh session or CI. It does not run the gate, change its options or
write anything itself. It always exits 0, because both harnesses treat exit
code 2 from a stop hook as "continue the turn".
"""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

HARNESSES = ('cursor', 'codex')
GATE = 'python3 .clickthrough/bin/ct-check.py --json --require-ready'


def timeout_seconds():
    """Outer limit for ct-hook.py: CT_AGENT_HOOK_TIMEOUT, else ct-hook's own checker limit plus 15 s."""
    for name, extra in (('CT_AGENT_HOOK_TIMEOUT', 0), ('CT_HOOK_TIMEOUT', 15)):
        try:
            value = float(os.environ[name]) + extra
        except (KeyError, ValueError):
            continue
        if value > 0:
            return value
    return 45.0


def cannot_tell(why):
    return ('Clickthrough: CANNOT TELL whether the evidence still holds (' + why.strip().rstrip('.') + '). '
            'Treat the changes as unverified. The release verdict comes only from `' + GATE + '`.')


def emit(harness, block=None, note=None):
    """Print the answer in the harness's format. A note is never a block."""
    if block:
        answer = {'followup_message': block} if harness == 'cursor' else {'decision': 'block', 'reason': block}
    elif note and harness == 'codex':
        answer = {'systemMessage': note}
    else:
        answer = {}
    if note and harness == 'cursor':
        print(note, file=sys.stderr)
    print(json.dumps(answer))


def cursor_event(event):
    """(Claude Code Stop event, None), (None, None) to stay silent, or (None, why) for CANNOT TELL."""
    status = event.get('status', 'completed')
    loops = event.get('loop_count', 0)
    if isinstance(loops, bool) or not isinstance(loops, int):
        return None, 'the stop event has no usable loop_count'
    if loops > 0 or status != 'completed':
        return None, None
    roots = event.get('workspace_roots')
    roots = [r for r in roots if isinstance(r, str) and r] if isinstance(roots, list) else []
    roots += [r for r in (os.environ.get('CURSOR_PROJECT_DIR'),) if r]
    if not roots:
        return None, 'the stop event names no workspace root'
    # In a multi-root workspace each project's hook runs its own copy of this file: that project goes first.
    own = Path(__file__).resolve().parents[2]
    root = next((r for r in sorted(roots, key=lambda r: Path(r).resolve() != own)
                 if (Path(r) / '.clickthrough/flows.yaml').is_file()), roots[0])
    return {'hook_event_name': 'Stop', 'cwd': root, 'stop_hook_active': False}, None


def codex_event(event):
    active = event.get('stop_hook_active', False)
    if not isinstance(active, bool):
        return None, 'the stop event has no usable stop_hook_active'
    if active:
        return None, None
    cwd = event.get('cwd')
    if not isinstance(cwd, str) or not cwd:
        return None, 'the stop event has no cwd'
    return {'hook_event_name': 'Stop', 'cwd': cwd, 'stop_hook_active': False}, None


def stop(run, group):
    """Kill ct-hook.py and, on POSIX, everything it started (its process group)."""
    try:
        if group:
            os.killpg(run.pid, signal.SIGKILL)
        else:
            run.kill()
    except OSError:
        pass
    try:
        run.communicate(timeout=5)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass


def run_hook(harness, claude_event):
    """Return (block reason, note) from ct-hook.py."""
    hook = Path(__file__).resolve().parent / 'ct-hook.py'
    if not hook.is_file():
        return None, cannot_tell('ct-hook.py is not next to ct-agent-hook.py; reinstall Clickthrough')
    env = dict(os.environ)
    env['PYTHONDONTWRITEBYTECODE'] = '1'  # ct-hook.py imports ct_core: leave no __pycache__ in .clickthrough/bin
    if harness == 'codex':
        env.pop('CLAUDE_PROJECT_DIR', None)  # only the event cwd decides which project is checked
    else:
        env['CLAUDE_PROJECT_DIR'] = claude_event['cwd']
    limit = timeout_seconds()
    group = os.name == 'posix'  # its own process group, so a timeout also stops the checker it started
    try:
        run = subprocess.Popen([sys.executable, str(hook)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, cwd=claude_event['cwd'], env=env,
                               start_new_session=group)
    except OSError as exc:
        return None, cannot_tell(f'ct-hook.py could not start: {exc}')
    try:
        stdout, _ = run.communicate(json.dumps(claude_event), timeout=limit)
    except subprocess.TimeoutExpired:
        stop(run, group)
        return None, cannot_tell(f'ct-hook.py did not answer within {limit:g}s')
    try:
        answer = json.loads(stdout)
    except ValueError:
        answer = None
    if run.returncode != 0 or not isinstance(answer, dict):
        return None, cannot_tell(f'ct-hook.py exited {run.returncode} without a usable answer')
    reason = answer.get('reason')
    if answer.get('decision') == 'block':
        if isinstance(reason, str) and reason.strip():
            return reason, None
        return None, cannot_tell('ct-hook.py blocked without a reason')
    message = answer.get('systemMessage')
    if isinstance(message, str) and message.strip():
        return None, cannot_tell(message)  # ct-hook.py only sends a message when it could not check
    return None, None


def main(argv):
    harness = argv[2] if len(argv) == 3 and argv[1] == '--harness' else None
    if harness not in HARNESSES:
        print('usage: ct-agent-hook.py --harness cursor|codex', file=sys.stderr)
        print('{}')
        return
    try:
        event = json.loads(sys.stdin.read())
    except ValueError:
        event = None
    if not isinstance(event, dict):
        return emit(harness, note=cannot_tell('the stop event on standard input was not a JSON object'))
    claude_event, why = (cursor_event if harness == 'cursor' else codex_event)(event)
    if claude_event is None:
        return emit(harness, note=cannot_tell(why) if why else None)
    block, note = run_hook(harness, claude_event)
    emit(harness, block=block, note=note)


if __name__ == '__main__':
    try:
        main(sys.argv)
    except Exception as exc:  # a broken hook must never trap the agent
        print(f'Clickthrough: CANNOT TELL (ct-agent-hook.py failed: {exc}).', file=sys.stderr)
        print('{}')
    sys.exit(0)
