#!/usr/bin/env python3
"""Cursor `stop` hook adapter for Clickthrough.

Cursor's stop hook receives JSON on stdin (`status`, `loop_count`,
`workspace_roots`, ...) and can only answer with `{"followup_message": "..."}`,
which Cursor submits as the next user message. This adapter turns that event
into the Claude Code Stop event that `ct-hook.py` reads, runs `ct-hook.py` as a
child process, and turns a block into a follow-up message. All the checking,
the once-per-state memory and the "could not check means unverified, never
blocks" behaviour stay in `ct-hook.py`.

It allows (prints `{}`) when: the input is not a JSON object; the run did not
end normally (`status` is `aborted` or `error`); a follow-up has already been
sent (`loop_count` above 0); no workspace root has `.clickthrough/flows.yaml`;
`ct-hook.py` is missing, times out, fails or prints something unreadable. The
reason for an unverified allow goes to standard error. It always exits 0 and
never edits anything itself.

Install: copy this file and `scripts/ct-hook.py` into `.clickthrough/bin/`.
Opt-in: nothing runs until the entry from `hooks.example.json` is added to
`.cursor/hooks.json`.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

DEFAULT_TIMEOUT = 45  # seconds; the checker inside ct-hook.py has its own 30 s limit


def allow(note=None):
    if note:
        print('clickthrough: ' + note, file=sys.stderr)
    print('{}')


def find_hook(here):
    for candidate in (here / 'ct-hook.py', here.parent.parent / 'scripts/ct-hook.py'):
        if candidate.is_file():
            return candidate
    return None


def project_root(event):
    roots = event.get('workspace_roots')
    candidates = [r for r in roots if isinstance(r, str) and r] if isinstance(roots, list) else []
    candidates += [v for v in (os.environ.get('CURSOR_PROJECT_DIR'), os.environ.get('CLAUDE_PROJECT_DIR')) if v]
    for root in candidates:
        if (Path(root) / '.clickthrough/flows.yaml').is_file():
            return root
    return None


def timeout_seconds():
    try:
        return float(os.environ['CT_HOOK_TIMEOUT']) + 15
    except (KeyError, ValueError):
        return DEFAULT_TIMEOUT


def main():
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return allow('stop event was not valid JSON; changes are unverified.')
    if not isinstance(event, dict):
        return allow('stop event was not a JSON object; changes are unverified.')
    loops = event.get('loop_count')
    if isinstance(loops, bool) or not isinstance(loops, (int, float)):
        loops = 0
    if loops > 0 or event.get('status') in ('aborted', 'error'):
        return allow()
    root = project_root(event)
    if root is None:
        return allow()
    hook = find_hook(Path(__file__).resolve().parent)
    if hook is None:
        return allow('ct-hook.py was not found next to this adapter; changes are unverified.')
    claude_event = {'hook_event_name': 'Stop', 'cwd': root, 'stop_hook_active': False,
                    'session_id': str(event.get('conversation_id') or '')}
    try:
        run = subprocess.run([sys.executable, str(hook)], input=json.dumps(claude_event), capture_output=True,
                             text=True, timeout=timeout_seconds(), cwd=root,
                             env={**os.environ, 'CLAUDE_PROJECT_DIR': root})
        answer = json.loads(run.stdout)
        if run.returncode != 0 or not isinstance(answer, dict):
            raise ValueError(f'ct-hook.py exited {run.returncode}')
    except subprocess.TimeoutExpired:
        return allow('ct-hook.py timed out; changes are unverified.')
    except (OSError, ValueError) as exc:
        return allow(f'ct-hook.py did not give a usable answer ({exc}); changes are unverified.')
    reason = answer.get('reason')
    if answer.get('decision') == 'block' and isinstance(reason, str) and reason:
        print(json.dumps({'followup_message': reason}))
        return
    note = answer.get('systemMessage')
    allow(note if isinstance(note, str) else None)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:  # a broken adapter must never trap the agent
        allow(f'adapter failed ({exc}); changes are unverified.')
    sys.exit(0)
