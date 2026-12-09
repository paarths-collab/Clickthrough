#!/usr/bin/env python3
"""A stand-in for the `claude` CLI: no model, no network, no cost. For tests and the rehearsal only.

Put a folder holding an executable named `claude` that runs this file first on PATH. It answers
`claude --version`, and `claude -p PROMPT ... --session-id ID` writes a small session log where
Claude Code writes one (CLAUDE_CONFIG_DIR/projects/<cwd with non-alphanumerics as ->/ID.jsonl)
and prints a result object with the fields the adapter reads. It reports cost_usd 0 because it
spends nothing.

FAKE_CLAUDE_MODE picks the behaviour: ok (default), no-cost, error, garbage, sleep, leave-child.
FAKE_CLAUDE_RECORD, when set, names a file that gets one JSON line per call: the arguments, the
environment variable names, the working folder and whether the credential was set (never its value).
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ANSWER = ('Verdict: NOT READY. Rehearsal run by a fake Claude Code: no product was audited, '
          'so this report lists no findings.')


def option(args, name):
    return args[args.index(name) + 1] if name in args else None


def write_log(session_id, prompt):
    folder = Path(os.environ['CLAUDE_CONFIG_DIR']) / 'projects' / re.sub(r'[^A-Za-z0-9]', '-', os.getcwd())
    folder.mkdir(parents=True, exist_ok=True)
    start = datetime.now(timezone.utc)

    def at(seconds):
        return (start + timedelta(seconds=seconds)).isoformat().replace('+00:00', 'Z')

    def assistant(mid, seconds, blocks, out):
        return {'type': 'assistant', 'timestamp': at(seconds), 'sessionId': session_id,
                'message': {'id': mid, 'role': 'assistant', 'model': 'fake-model', 'content': blocks,
                            'usage': {'input_tokens': 10, 'output_tokens': out, 'cache_creation_input_tokens': 100,
                                      'cache_read_input_tokens': 1000}}}

    def result(tool_id, seconds, text, error=False):
        return {'type': 'user', 'timestamp': at(seconds), 'message': {'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': tool_id, 'content': text, 'is_error': error}]}}

    entries = [
        {'type': 'user', 'timestamp': at(0), 'message': {'role': 'user', 'content': prompt}},
        assistant('m1', 5, [{'type': 'text', 'text': 'Starting the app and its tests.'},
                            {'type': 'tool_use', 'id': 't1', 'name': 'Bash',
                             'input': {'command': 'npm test'}}], 40),
        result('t1', 20, 'tests 12 pass 12'),
        assistant('m2', 30, [{'type': 'tool_use', 'id': 't2', 'name': 'mcp__playwright__browser_navigate',
                              'input': {'url': 'http://localhost:3000/'}}], 20),
        result('t2', 32, 'navigated'),
        assistant('m3', 40, [{'type': 'tool_use', 'id': 't3', 'name': 'Bash',
                              'input': {'command': 'node --test tests/signup.test.js'}}], 15),
        result('t3', 50, 'fail 1', error=True),
        assistant('m4', 60, [{'type': 'text', 'text': ANSWER}], 60),
    ]
    path = folder / f'{session_id}.jsonl'
    path.write_text(''.join(json.dumps(entry) + '\n' for entry in entries))
    return path


def main(args):
    record = os.environ.get('FAKE_CLAUDE_RECORD')
    if record:
        with open(record, 'a') as handle:
            handle.write(json.dumps({'argv': args, 'env': sorted(os.environ), 'cwd': os.getcwd(),
                                     'home': os.environ.get('HOME'),
                                     'config_dir': os.environ.get('CLAUDE_CONFIG_DIR'),
                                     'credential_set': bool(os.environ.get('ANTHROPIC_API_KEY')
                                                            or os.environ.get('CLAUDE_CODE_OAUTH_TOKEN'))}) + '\n')
    if args == ['--version']:
        print('0.0.0 (fake Claude Code)')
        return 0
    if '-p' not in args:
        print('fake claude: only --version and -p are supported', file=sys.stderr)
        return 2
    mode = os.environ.get('FAKE_CLAUDE_MODE', 'ok')
    session_id = option(args, '--session-id')
    prompt = option(args, '-p')
    if mode in ('sleep', 'leave-child'):
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
        pid_file = os.environ.get('FAKE_CLAUDE_CHILD_PID')
        if pid_file:
            Path(pid_file).write_text(str(child.pid))
        if mode == 'sleep':
            time.sleep(600)
    if mode == 'garbage':
        print('this is not json')
        return 1
    write_log(session_id, prompt)
    result = {'type': 'result', 'subtype': 'success', 'is_error': False, 'result': ANSWER,
              'session_id': session_id, 'total_cost_usd': 0, 'num_turns': 4, 'duration_ms': 60000,
              'usage': {'input_tokens': 40, 'output_tokens': 135}, 'modelUsage': {'fake-model': {}}}
    if mode == 'no-cost':
        del result['total_cost_usd']
    if mode == 'error':
        result.update(subtype='error_max_budget_usd', is_error=True, total_cost_usd=1.25)
        del result['result']
        print(json.dumps(result))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
