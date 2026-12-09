"""Tests for scripts/ct-budget.py and scripts/ct_usage.py: a token or time cap counted from session logs."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
BUDGET = ROOT / 'scripts' / 'ct-budget.py'
RUN_COST = ROOT / 'experiment' / 'run-cost.py'
sys.path.insert(0, str(ROOT / 'scripts'))
import ct_usage  # noqa: E402


def stamp(seconds=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat().replace('+00:00', 'Z')


def assistant(mid, at, inp=0, out=0, create=0, read=0, usage=True):
    message = {'id': mid, 'role': 'assistant', 'content': []}
    if usage:
        message['usage'] = {'input_tokens': inp, 'output_tokens': out, 'cache_creation_input_tokens': create,
                            'cache_read_input_tokens': read}
    return {'type': 'assistant', 'timestamp': at, 'message': message}


def user(at):
    return {'type': 'user', 'timestamp': at, 'message': {'role': 'user', 'content': 'go'}}


class Project(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / '.clickthrough/runs/r1').mkdir(parents=True)
        (self.root / '.clickthrough/flows.yaml').write_text('version: 2\nflows: []\n')
        (self.root / '.clickthrough/runs/CURRENT').write_text('r1\n')
        (self.root / '.clickthrough/runs/r1/run.json').write_text(json.dumps(
            {'run_id': 'r1', 'started_at': stamp(-60), 'tokens': None}) + '\n')
        self.logs = self.root / 'logs'
        self.logs.mkdir()

    def log(self, name, entries, append=False):
        path = self.logs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a' if append else 'w') as handle:
            for entry in entries:
                handle.write(json.dumps(entry) + '\n')
        return path

    def budget(self, *args, stdin=None):
        return subprocess.run([sys.executable, str(BUDGET), *args], cwd=self.root, capture_output=True, text=True,
                              input=stdin)

    def hook(self, event, tool=None, transcript=None, **tool_input):
        data = {'hook_event_name': event, 'cwd': str(self.root), 'session_id': 's1',
                'transcript_path': str(transcript or self.transcript), 'tool_name': tool, 'tool_input': tool_input}
        result = self.budget('hook', stdin=json.dumps(data))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout) if result.stdout.strip() else None

    def denied(self, tool, **tool_input):
        answer = self.hook('PreToolUse', tool, **tool_input)
        if answer is None:
            return False
        self.assertEqual(answer['hookSpecificOutput']['permissionDecision'], 'deny')
        return True

    def set_tokens(self, cap=1000, count='total'):
        result = self.budget('set', '--tokens', str(cap), '--count', count, '--by', 'Sam in chat')
        self.assertEqual(result.returncode, 0, result.stderr)
        return result


class UsageTest(Project):
    def sample(self):
        session = self.log('s.jsonl', [
            assistant('m1', '2026-01-01T00:00:00Z', 10, 1, 100, 1000),
            assistant('m1', '2026-01-01T00:00:01Z', 10, 7, 100, 1000),
            user('2026-01-01T00:00:30Z'),
            assistant('m2', '2026-01-01T00:20:00Z', 1, 2, 3, 4)])
        self.log('s/subagents/a.jsonl', [assistant('m3', '2026-01-01T00:01:00Z', 5, 5, 5, 5),
                                         assistant('m2', '2026-01-01T00:20:00Z', 1, 2, 3, 4)])
        return session

    def test_totals_match_run_cost(self):
        session = self.sample()
        ours = ct_usage.analyse(ct_usage.find_logs(session))
        theirs = json.loads(subprocess.run([sys.executable, str(RUN_COST), str(session)], capture_output=True,
                                           text=True, check=True).stdout)
        for key in ('input', 'output', 'cache_creation', 'cache_read', 'total', 'wall_minutes', 'active_minutes'):
            self.assertEqual(ours[key], theirs[key], key)
        self.assertEqual(ours['uncached'], ours['input'] + ours['output'] + ours['cache_creation'])
        status = json.loads(self.budget('status', '--transcript', str(session), '--json').stdout)
        self.assertEqual(status['tokens']['total'], theirs['total'])

    def test_meter_after_appends_equals_a_full_read(self):
        session = self.sample()
        meter = ct_usage.Meter()
        meter.update(ct_usage.find_logs(session))
        with open(session, 'a') as handle:
            handle.write(json.dumps(assistant('m4', '2026-01-01T00:30:00Z', 2, 2, 2, 2)) + '\n')
            handle.write(json.dumps(assistant('m5', '2026-01-01T00:31:00Z', 9, 9, 9, 9))[:20])  # still being written
        meter = ct_usage.Meter(json.loads(json.dumps(meter.state())))  # saved and loaded, as the hook does
        meter.update(ct_usage.find_logs(session))
        full = ct_usage.analyse(ct_usage.find_logs(session))
        self.assertEqual(meter.totals()['total'], full['total'])
        with open(session, 'a') as handle:
            handle.write(json.dumps(assistant('m5', '2026-01-01T00:31:00Z', 9, 9, 9, 9))[20:] + '\n')
        meter.update(ct_usage.find_logs(session))
        self.assertEqual(meter.totals()['total'], ct_usage.analyse(ct_usage.find_logs(session))['total'])
        self.assertEqual(meter.totals()['total'], full['total'] + 36)


class SetTest(Project):
    def test_refusals_write_nothing(self):
        for args in (['--tokens', '0', '--count', 'total', '--by', 'x'], ['--by', 'x'],
                     ['--tokens', '10', '--count', 'total'], ['--tokens', '10', '--by', 'x'],
                     ['--minutes', '-1', '--by', 'x'], ['--tokens', '10', '--count', 'total', '--by', '  ']):
            with self.subTest(args=args):
                self.assertEqual(self.budget('set', *args).returncode, 1)
                self.assertFalse((self.root / '.clickthrough/runs/budget.json').exists())

    def test_set_states_the_definition_and_raising_keeps_the_start(self):
        out = self.set_tokens(1000, 'uncached').stdout
        self.assertIn('uncached = input + output + cache_creation', out)
        self.assertIn('not plan usage or money', out)
        first = json.loads((self.root / '.clickthrough/runs/budget.json').read_text())
        self.budget('set', '--tokens', '5000', '--count', 'uncached', '--by', 'Sam again')
        second = json.loads((self.root / '.clickthrough/runs/budget.json').read_text())
        self.assertEqual(second['counted_from'], first['counted_from'])
        self.assertEqual(second['tokens_cap'], 5000)
        self.assertEqual([h['by'] for h in second['history']], ['Sam in chat', 'Sam again'])
        self.assertEqual(self.budget('clear', '--by', 'Sam').returncode, 0)
        cleared = json.loads((self.root / '.clickthrough/runs/budget.json').read_text())
        self.assertIsNone(cleared['tokens_cap'])
        self.assertEqual(len(cleared['history']), 3)
        self.assertEqual(self.budget('clear').returncode, 1)

    def test_usage_errors_exit_1(self):
        self.assertEqual(self.budget('--bogus').returncode, 1)


class HookTest(Project):
    def setUp(self):
        super().setUp()
        self.transcript = self.log('session.jsonl', [assistant('old', stamp(-3600), 5000, 0, 0, 0)])

    def spend(self, mid, tokens, transcript=None):
        path = transcript or self.transcript
        with open(path, 'a') as handle:
            handle.write(json.dumps(assistant(mid, stamp(1), tokens, 0, 0, 0)) + '\n')

    def test_no_project_or_no_budget_is_silent(self):
        self.assertIsNone(self.hook('PreToolUse', 'Bash', command='npm test'))
        with tempfile.TemporaryDirectory() as tmp:
            data = {'hook_event_name': 'PreToolUse', 'cwd': tmp, 'tool_name': 'Bash', 'tool_input': {'command': 'x'}}
            result = subprocess.run([sys.executable, str(BUDGET), 'hook'], cwd=tmp, input=json.dumps(data),
                                    capture_output=True, text=True)
            self.assertEqual((result.returncode, result.stdout), (0, ''))
        result = self.budget('hook', stdin='not json')
        self.assertEqual((result.returncode, result.stdout), (0, ''))

    def test_thresholds_are_noted_once_and_usage_before_the_cap_does_not_count(self):
        self.set_tokens(1000)
        self.spend('a', 850)
        note = self.hook('PostToolUse', 'Bash', command='npm test')
        context = note['hookSpecificOutput']['additionalContext']
        self.assertIn('80% of the 1,000-token cap used (850 total tokens', context)  # the 5000 before the cap: left out
        self.assertIn('not plan usage or money', context)
        self.assertIn('next.md', context)
        self.spend('b', 10)
        self.assertIsNone(self.hook('PostToolUse', 'Bash', command='npm test'))
        self.assertIsNone(self.hook('PreToolUse', 'Bash', command='npm test'))

    def test_at_the_cap_only_the_handover_is_allowed(self):
        self.set_tokens(1000)
        self.spend('a', 1200)
        final = self.hook('PostToolUse', 'Bash', command='npm test')['hookSpecificOutput']['additionalContext']
        self.assertIn('cap is reached', final)
        self.assertIn('Stop hook', final)
        bin_ = '.clickthrough/bin/'
        denied = [('Bash', {'command': 'npm test'}), ('Agent', {'prompt': 'x'}), ('Task', {'prompt': 'x'}),
                  ('WebFetch', {'url': 'https://example.com'}), ('mcp__browser__click', {}), ('Skill', {}),
                  ('Bash', {'command': 'python3 %sct-check.py; rm -rf x' % bin_}),
                  ('Bash', {'command': 'python3 %sct-check.py --json && npm test' % bin_}),
                  ('Bash', {'command': 'python3 %sct-check.py --file /etc/x' % bin_}),
                  ('Bash', {'command': 'python3 %sct-budget.py set --tokens 99999 --count total --by human' % bin_}),
                  ('Bash', {'command': 'python3 %sct-budget.py clear --by human' % bin_}),
                  ('Bash', {'command': 'python3 %sct.py run --flow F1' % bin_}),
                  ('Bash', {'command': 'python3 %sct-risk.py gate -- --accept-agent-reported' % bin_}),
                  ('Bash', {'command': 'python3 %sct-risk.py gate --json' % bin_}),
                  ('Bash', {'command': 'python3 %sct-risk.py --base --output=x' % bin_}),
                  ('Bash', {'command': 'python3 %sct-risk.py rules' % bin_}),
                  ('Write', {'file_path': '.clickthrough/runs/BUDGET.json', 'content': '{}'}),
                  ('Bash', {'command': 'python3 /elsewhere/.clickthrough/bin/ct-check.py'}),
                  ('Bash', {'command': 'python3 "%sct-check.py"' % bin_}),
                  ('Bash', {'command': 'bash -c ct-check.py'}), ('Bash', {}), ('Bash', {'command': ['x']}),
                  ('Write', {'file_path': 'src/app.js', 'content': 'x'}),
                  ('Write', {'file_path': '.clickthrough/runs/budget.json', 'content': '{}'}),
                  ('Edit', {'file_path': '.clickthrough/bin/ct-budget.py'}),
                  ('Write', {'file_path': '.claude/settings.json', 'content': '{}'}),
                  ('Write', {'file_path': '.clickthrough/runs/other/report.md', 'content': 'x'}),
                  (None, {})]
        for tool, data in denied:
            with self.subTest(tool=tool, data=data):
                self.assertTrue(self.denied(tool, **data))
        reason = self.hook('PreToolUse', 'Bash', command='npm test')['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn('1,200 of 1,000 total tokens', reason)
        self.assertIn('own terminal', reason)
        allowed = [('Read', {'file_path': 'src/app.js'}), ('Grep', {'pattern': 'x'}),
                   ('Write', {'file_path': '.clickthrough/next.md', 'content': 'left: F2'}),
                   ('Write', {'file_path': str(self.root / '.clickthrough/runs/r1/report.md'), 'content': 'x'}),
                   ('Edit', {'file_path': '.clickthrough/runs/r1/decisions.md'}),
                   ('Bash', {'command': 'python3 %sct-check.py --json' % bin_}),
                   ('Bash', {'command': 'python3 %s/%sct-check.py --stage evaluate --require-ready --json'
                             % (self.root, bin_)}),
                   ('Bash', {'command': 'python3 %sct-budget.py status --save' % bin_}),
                   ('Bash', {'command': 'python3 %sct-dashboard.py' % bin_}),
                   ('Bash', {'command': 'python3 %sct.py status --json' % bin_}),
                   ('Bash', {'command': 'python3 %sct-risk.py gate' % bin_}),
                   ('Bash', {'command': 'python3 %sct-risk.py gate --base origin/main' % bin_}),
                   ('Bash', {'command': 'python3 %sct-risk.py --json' % bin_}),
                   ('Bash', {'command': 'python3 %sct-risk.py --base main --json' % bin_})]
        for tool, data in allowed:
            with self.subTest(tool=tool, data=data):
                self.assertFalse(self.denied(tool, **data))

    def test_a_symlinked_handover_file_is_not_writable_at_the_cap(self):
        self.set_tokens(1000)
        self.spend('a', 1200)
        (self.root / '.clickthrough/next.md').symlink_to(self.root / '.clickthrough/runs/budget.json')
        self.assertTrue(self.denied('Write', file_path='.clickthrough/next.md', content='x'))

    def test_before_the_cap_the_agent_cannot_touch_the_budget(self):
        self.set_tokens(1000)
        self.assertFalse(self.denied('Bash', command='npm test'))
        self.assertTrue(self.denied('Bash', command='python3 .clickthrough/bin/ct-budget.py clear --by me'))
        self.assertTrue(self.denied('Bash', command='rm .clickthrough/runs/budget.json'))
        self.assertTrue(self.denied('Write', file_path='.clickthrough/runs/budget-state.json', content='{}'))
        self.assertTrue(self.denied('Edit', file_path=str(Path.home() / '.claude/settings.json')))
        self.assertFalse(self.denied('Write', file_path='src/app.js', content='x'))

    def test_before_the_cap_letter_case_and_other_names_do_not_get_past_the_protection(self):
        self.set_tokens(1000)
        for tool, data in (('Write', {'file_path': '.clickthrough/runs/BUDGET.json', 'content': '{}'}),
                           ('Edit', {'file_path': '.clickthrough/runs/Budget-State.json'}),
                           ('Write', {'file_path': '.Clickthrough/bin/ct-budget.py', 'content': 'x'}),
                           ('Write', {'file_path': '.clickthrough/BIN/ct-check.py', 'content': 'x'}),
                           ('Write', {'file_path': '.claude/Settings.json', 'content': '{}'}),
                           ('Edit', {'file_path': str(self.root / '.CLAUDE/settings.LOCAL.json')}),
                           ('Bash', {'command': 'rm .clickthrough/runs/BUDGET.json'}),
                           ('Bash', {'command': 'cp x .clickthrough/BIN/ct-check.py'}),
                           ('Bash', {'command': 'echo x > .Clickthrough/bin/ct.py'}),
                           ('Bash', {'command': 'python3 .clickthrough/bin/CT-BUDGET.PY clear --by me'}),
                           ('Bash', {'command': 'cat x > .claude/SETTINGS.json'})):
            with self.subTest(tool=tool, data=data):
                self.assertTrue(self.denied(tool, **data))
        (self.root / '.clickthrough/bin').mkdir()
        (self.root / 'tools').symlink_to(self.root / '.clickthrough/bin')
        os.link(self.root / '.clickthrough/runs/budget.json', self.root / 'copy.json')
        self.assertTrue(self.denied('Write', file_path='tools/ct-check.py', content='x'))
        self.assertTrue(self.denied('Write', file_path='copy.json', content='{}'))
        self.assertFalse(self.denied('Write', file_path='tools2/ct-check.py', content='x'))

    def test_before_the_cap_every_installed_script_is_read_only(self):
        self.set_tokens(1000)
        scripts = ('ct_core.py', 'ct_usage.py', 'ct-budget.py', 'ct-hook.py', 'ct-check.py', 'ct.py',
                   'ct-dashboard.py', 'ct-new-run.py')
        for name in scripts:
            for tool in ('Write', 'Edit', 'MultiEdit'):
                with self.subTest(tool=tool, name=name):
                    self.assertTrue(self.denied(tool, file_path='.clickthrough/bin/' + name, content='x'))
        self.assertTrue(self.denied('NotebookEdit', notebook_path='.clickthrough/bin/x.ipynb'))
        self.assertTrue(self.denied('Write', file_path=str(self.root / '.clickthrough/bin/ct_core.py'), content='x'))

    def test_before_the_cap_shell_commands_that_name_the_budget_or_write_into_bin_are_denied(self):
        self.set_tokens(1000)
        bin_ = '.clickthrough/bin/'
        for command in ("sed -i '' s/x/y/ %sct-budget.py" % bin_, 'echo > %sct-hook.py' % bin_,
                        'cat x > %sct_core.py' % bin_, 'cp evil.py %sct-check.py' % bin_,
                        'echo x | tee %sct.py' % bin_, "sed -i 's/a/b/' %sct-dashboard.py" % bin_,
                        'rm .clickthrough/runs/budget*', 'python3 %sct-budget.py' % bin_,
                        'python3 %sct-budget.py set --tokens 9 --count total --by me' % bin_,
                        'cat %sct-budget.py' % bin_):
            with self.subTest(command=command):
                self.assertTrue(self.denied('Bash', command=command))
        for command in ('python3 %sct.py run --flow F1 > .clickthrough/runs/r1/out.log 2>&1' % bin_,
                        'python3 %sct-budget.py status --json' % bin_, 'python3 %sct-check.py --json' % bin_,
                        'npm test'):
            with self.subTest(command=command):
                self.assertFalse(self.denied('Bash', command=command))

    def test_before_the_cap_plainly_removing_or_moving_the_budget_folders_is_denied(self):
        self.set_tokens(1000)
        home = str(Path.home())
        for command in ('rm -rf .clickthrough/runs', 'rm -rf .clickthrough/runs/', 'rm -rf ./.clickthrough//runs',
                        'mv .clickthrough/runs .r', 'rm .clickthrough/runs/*.json', 'rm -rf .clickthrough/bin',
                        'mv .clickthrough/bin /tmp/x', 'mv .clickthrough .ct-old', 'rm -rf .clickthrough',
                        'rm -rf %s/.clickthrough/runs' % self.root, 'find .clickthrough/bin -delete',
                        'git rm .clickthrough/bin/ct-check.py', 'git clean -fdX', 'git clean -fdx',
                        'chmod 000 .clickthrough/runs', 'rm -rf .claude', 'mv %s/.claude /tmp/c' % home,
                        'npm test && rm -rf ".clickthrough/runs"', 'git -C . clean -fdx', 'git stash --all',
                        'git stash -a', 'git stash push -u', '/bin/rm -rf .clickthrough/runs',
                        'command rm -rf .clickthrough', 'env rm -rf .clickthrough/runs', 'time rm -rf .clickthrough/runs',
                        '(rm -rf .clickthrough/runs)', 'if true; then rm -rf .clickthrough/runs; fi',
                        '\\rm -rf .clickthrough', 'sudo -u x rm -rf .clickthrough', '$(rm -rf .clickthrough)',
                        'echo ok; /bin/rm -f .clickthrough/runs/*.json', 'rm -rf .clickthrough/{runs,x}',
                        'chmod -R 000 .clickthrough/runs/.', 'find .clickthrough/runs/. -delete',
                        'rm -rf .clickthrough/runs/..', 'rm -rf .click*', 'rm -rf .cl*/runs'):
            with self.subTest(command=command):
                self.assertTrue(self.denied('Bash', command=command))
        for command in ('ls .clickthrough/runs', 'rm -rf .clickthrough/runs/r1', 'cat .clickthrough/runs/r1/report.md',
                        'find .clickthrough -name report.md', 'rm -rf node_modules', 'git commit -m "clean up"',
                        'git stash list', 'git stash push -m update', 'rm -f *.log'):
            with self.subTest(command=command):
                self.assertFalse(self.denied('Bash', command=command))

    def test_before_the_cap_other_spellings_of_the_user_settings_path_are_denied(self):
        self.set_tokens(1000)
        home = str(Path.home())
        for path in ('%s/.claude/./settings.json' % home, '%s/.claude//settings.local.json' % home,
                     '%s/.claude/x/../settings.json' % home):
            with self.subTest(path=path):
                self.assertTrue(self.denied('Write', file_path=path, content='{}'))
        for command in ('echo {} > %s/.claude//settings.json' % home, 'echo {} > ~/.claude/./settings.json',
                        'echo {} > .claude/./settings.local.json', 'echo {} > .claude//settings.json',
                        'cp evil.py .clickthrough//bin/ct-check.py', 'cp evil.py .clickthrough/./bin/ct-check.py',
                        'echo x > .clickthrough//bin/ct-check.py'):
            with self.subTest(command=command):
                self.assertTrue(self.denied('Bash', command=command))

    def test_before_the_cap_dot_dot_globs_quotes_and_other_writers_do_not_get_past_the_shell_check(self):
        self.set_tokens(1000)
        for command in ('echo x > .clickthrough/runs/../bin/ct-check.py', 'cp /tmp/x .clickthrough/runs/../bin/ct-check.py',
                        'echo {} > .claude/skills/../settings.json', 'echo {} > .claude/skills/../settings.local.json',
                        'cp /tmp/x .clickthrough/b?n/ct-check.py', 'ln -sfn /tmp/x .clickthrough/bin',
                        'echo x >.clickthrough/bin/ct.py', 'curl --output=.clickthrough/bin/ct.py u',
                        'git --work-tree . clean -fdx', 'git stash push --al', 'git stash push --include-u',
                        'git stash -uk', 'echo `rm -rf .clickthrough`', 'x=`rm -rf .clickthrough/runs`',
                        'rm -rf .clickthrough>/dev/null', 'curl -o .clickthrough/bin/ct-check.py URL',
                        'git checkout other -- .clickthrough/bin/ct-check.py', 'tar xf a.tar -C .clickthrough/bin',
                        'unzip -o a.zip -d .clickthrough/bin', 'patch .clickthrough/bin/ct-check.py < p',
                        'ed -s .clickthrough/bin/ct-check.py', 'python3 /tmp/e.py .clickthrough/bin/ct.py',
                        '"rm" -rf .clickthrough', "'rm' -rf .clickthrough/runs", 'trash .clickthrough',
                        'tar --remove-files -cf /tmp/x.tar .clickthrough', 'rm -rf .click""through',
                        'rm -rf .click\\through'):
            with self.subTest(command=command):
                self.assertTrue(self.denied('Bash', command=command))
        for command in ('python3.13 .clickthrough/bin/ct.py doctor', 'ls .clickthrough/bin', 'cat .clickthrough/bin/ct.py',
                        'git stash pop --index', 'git status'):
            with self.subTest(command=command):
                self.assertFalse(self.denied('Bash', command=command))

    def test_status_says_reached_when_the_minute_cap_is_reached_and_tokens_cannot_be_measured(self):
        self.transcript = self.log('bare.jsonl', [assistant('a', stamp(1), usage=False)])
        result = self.budget('set', '--tokens', '1000', '--count', 'total', '--minutes', '30', '--by', 'Sam')
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.root / '.clickthrough/runs/budget.json'
        data = json.loads(path.read_text())
        data['counted_from'] -= 31 * 60
        path.write_text(json.dumps(data))
        self.assertTrue(self.denied('Bash', command='npm test'))
        status = self.budget('status', '--transcript', str(self.transcript))
        self.assertEqual(status.returncode, 3, status.stdout + status.stderr)
        self.assertIn('State: reached (token cap CANNOT TELL', status.stdout)

    def test_a_log_without_usage_is_cannot_tell_and_never_denies(self):
        self.transcript = self.log('bare.jsonl', [assistant('a', stamp(1), usage=False)])
        self.set_tokens(10)
        note = self.hook('PostToolUse', 'Bash', command='npm test')
        self.assertIn('CANNOT TELL', note['hookSpecificOutput']['additionalContext'])
        self.assertIsNone(self.hook('PostToolUse', 'Bash', command='npm test'))
        self.assertFalse(self.denied('Bash', command='npm test'))
        status = self.budget('status')
        self.assertEqual(status.returncode, 2, status.stdout)
        self.assertIn('CANNOT TELL', status.stdout)

    def test_a_minute_cap_uses_the_wall_clock(self):
        result = self.budget('set', '--minutes', '30', '--by', 'Sam')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.denied('Bash', command='npm test'))
        path = self.root / '.clickthrough/runs/budget.json'
        data = json.loads(path.read_text())
        data['counted_from'] -= 31 * 60
        path.write_text(json.dumps(data))
        self.assertTrue(self.denied('Bash', command='npm test'))
        self.assertEqual(self.budget('status').returncode, 3)

    def test_two_sessions_add_up(self):
        self.set_tokens(1000)
        second = self.log('second.jsonl', [])
        self.spend('a', 600)
        self.assertIsNotNone(self.hook('PostToolUse', 'Bash', command='x'))       # 50% note
        self.spend('b', 500, transcript=second)
        self.assertTrue(self.denied('Bash', transcript=second, command='npm test'))  # 1,100 across both sessions
        status = json.loads(self.budget('status', '--json').stdout)
        self.assertEqual((status['state'], status['tokens']['total']), ('reached', 1100))
        self.assertEqual(len(status['logs']), 2)

    def test_save_refuses_unknown_tokens_and_writes_known_ones(self):
        run_json = self.root / '.clickthrough/runs/r1/run.json'
        before = run_json.read_bytes()
        bare = self.log('bare.jsonl', [assistant('a', stamp(1), usage=False)])
        result = self.budget('status', '--transcript', str(bare), '--save')
        self.assertEqual(result.returncode, 2)
        self.assertEqual(run_json.read_bytes(), before)
        self.log('full.jsonl', [assistant('a', stamp(1), 1, 2, 3, 4), assistant('b', stamp(61), 1, 1, 1, 1)])
        result = self.budget('status', '--transcript', str(self.logs / 'full.jsonl'), '--save')
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = json.loads(run_json.read_text())
        self.assertEqual((saved['tokens'], saved['tokens_breakdown']['cache_read']), (14, 5))
        self.assertEqual(saved['minutes'], 1.0)
        self.assertEqual(saved['tokens_covers']['from'], saved['started_at'])
        self.assertEqual(saved['tokens_covers']['logs'], [str(self.logs / 'full.jsonl')])

    def test_save_counts_only_what_came_after_the_run_started(self):
        self.set_tokens(100000)
        earlier = self.log('earlier.jsonl', [assistant('e', stamp(-7200), 500, 0, 0, 0),
                                             assistant('f', stamp(-3700), 500, 0, 0, 0)])
        self.hook('PostToolUse', 'Bash', transcript=earlier, command='x')  # a session from before this run
        self.spend('a', 7)
        self.hook('PostToolUse', 'Bash', command='x')
        budget = json.loads((self.root / '.clickthrough/runs/budget.json').read_text())
        budget['counted_from'] -= 3 * 3600  # the cap was set hours before this run
        (self.root / '.clickthrough/runs/budget.json').write_text(json.dumps(budget))
        status = json.loads(self.budget('status', '--json').stdout)
        self.assertEqual(status['tokens']['total'], 6007)  # every session since the cap
        result = self.budget('status', '--save')
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = json.loads((self.root / '.clickthrough/runs/r1/run.json').read_text())
        self.assertEqual(saved['tokens'], 7)  # only this run
        self.assertLess(saved['minutes'], 5)

    def test_save_refuses_a_run_without_a_start_time(self):
        run_json = self.root / '.clickthrough/runs/r1/run.json'
        run_json.write_text('{"run_id": "r1"}\n')
        full = self.log('full.jsonl', [assistant('a', stamp(1), 1, 2, 3, 4)])
        result = self.budget('status', '--transcript', str(full), '--save')
        self.assertEqual(result.returncode, 2)
        self.assertIn('started_at', result.stderr)
        self.assertEqual(run_json.read_text(), '{"run_id": "r1"}\n')

    def test_status_reads_the_run_raw_folder_when_nothing_else_is_known(self):
        raw = self.root / '.clickthrough/runs/r1/raw'
        raw.mkdir()
        (raw / 'x.jsonl').write_text(json.dumps(assistant('a', stamp(), 1, 1, 1, 1)) + '\n')
        status = json.loads(self.budget('status', '--json').stdout)
        self.assertEqual((status['state'], status['tokens']['total']), ('no cap set', 4))


class ExampleTest(unittest.TestCase):
    def test_the_hook_example_runs_the_hook_before_and_after_every_tool(self):
        hooks = json.loads((ROOT / 'hooks/claude-code-budget-hook.example.json').read_text())['hooks']
        self.assertEqual(set(hooks), {'PreToolUse', 'PostToolUse'})
        for entries in hooks.values():
            self.assertEqual(entries[0]['matcher'], '*')
            command = entries[0]['hooks'][0]
            self.assertEqual(command['args'], ['${CLAUDE_PROJECT_DIR}/.clickthrough/bin/ct-budget.py', 'hook'])


if __name__ == '__main__':
    unittest.main()
