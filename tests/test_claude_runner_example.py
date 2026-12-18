"""experiment/claude-runner-example.py, driven with a fake `claude` on PATH: it returns, stops what the
session left running, passes the cap, refuses to start without one, and never hands over the answer key."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'experiment' / 'claude-runner-example.py'

FAKE = r'''
import json, os, signal, subprocess, sys, time
from pathlib import Path
argv = sys.argv[1:]
sid = argv[argv.index('--session-id') + 1] if '--session-id' in argv else 'no-session-id'
mode = os.environ['FAKE_MODE']
log = Path.home() / '.claude' / 'projects' / 'fake-folder' / (sid + '.jsonl')
log.parent.mkdir(parents=True, exist_ok=True)
record = {'argv': argv, 'cwd': os.getcwd(), 'env': dict(os.environ), 'children': [], 'pid': os.getpid()}

def write(*entries):
    with open(log, 'a', encoding='utf-8') as out:
        for entry in entries:
            out.write(json.dumps(entry) + '\n')

def save():
    Path(os.environ['FAKE_RECORD']).write_text(json.dumps(record), encoding='utf-8')

write({'type': 'user', 'message': {'role': 'user', 'content': argv[argv.index('-p') + 1]}})
if mode == 'exit':
    write({'type': 'assistant', 'message': {'model': 'fake-model-1', 'stop_reason': 'end_turn',
                                            'content': [{'type': 'text', 'text': 'NOT READY'}]}})
    save()
    print(json.dumps({'result': 'NOT READY', 'total_cost_usd': 0.25, 'session_id': sid, 'is_error': False,
                      'modelUsage': {'fake-model-1': {}},
                      'usage': {'input_tokens': 1, 'output_tokens': 2, 'cache_creation_input_tokens': 3,
                                'cache_read_input_tokens': 4}}))
    sys.exit(0)
# A server left running in the session's process group, one that left the group but was started
# from the workspace, and a daemon that left the group and the workspace (it names neither); then the
# session waits on them instead of exiting.
same = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
away = subprocess.Popen([sys.executable, '-c', 'import sys, time; time.sleep(600)', os.getcwd()],
                        start_new_session=True)
daemon = subprocess.Popen([sys.executable, '-c', 'import os, time; os.chdir("/"); time.sleep(600)'],
                          start_new_session=True)
record['children'] = [same.pid, away.pid, daemon.pid]
if mode == 'linger':
    write({'type': 'assistant', 'message': {'model': 'fake-model-1', 'stop_reason': 'tool_use',
                                            'content': [{'type': 'text', 'text': 'starting the server'}]}},
          {'type': 'user', 'message': {'role': 'user', 'content': [{'type': 'tool_result', 'content': 'ok'}]}},
          {'type': 'assistant', 'message': {'model': 'fake-model-1', 'stop_reason': 'end_turn',
                                            'content': [{'type': 'text', 'text': 'Verdict: NOT READY.'}]}})
def stopped(*_):
    write({'type': 'cost-state', 'totalCostUSD': 0.5})
    sys.exit(143)
signal.signal(signal.SIGTERM, stopped)
save()
while True:
    time.sleep(1)
'''


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith('Z')


def read_tool_denied(settings, path):
    for rule in settings['permissions']['deny']:
        if rule.startswith('Read(/') and rule.endswith(')'):
            target = rule[len('Read(/'):-1]
            if target.endswith('/**'):
                if str(path) == target[:-3] or str(path).startswith(target[:-2]):
                    return True
            elif str(path) == target:
                return True
    return False


def sandbox_denied(settings, path):
    def under(folders):
        return any(str(path) == f or str(path).startswith(f.rstrip('/') + '/') for f in folders)
    files = settings['sandbox']['filesystem']
    return under(files['denyRead']) and not under(files['allowRead'])


class ClaudeRunnerExampleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.bin = self.dir / 'bin'
        self.bin.mkdir()
        fake = self.bin / 'claude'
        fake.write_text('#!' + sys.executable + '\n' + textwrap.dedent(FAKE), encoding='utf-8')
        fake.chmod(0o755)
        self.home = self.dir / 'home'
        self.home.mkdir()
        self.workspace = self.dir / 'work' / 'helpline'
        self.workspace.mkdir(parents=True)
        (self.workspace / 'app.js').write_text('console.log(1)\n', encoding='utf-8')
        self.record = self.dir / 'record.json'
        self.addCleanup(self.kill_children)

    def kill_children(self):
        if self.record.is_file():
            seen = json.loads(self.record.read_text(encoding='utf-8'))
            for pid in seen['children'] + [seen['pid']]:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

    def runner(self, mode='exit', env=None, outer=90, **request):
        body = {'prompt': 'Evaluate whether this project is ready for real users. auto',
                'workspace': str(self.workspace), 'condition': 'skills', 'fresh_session': True,
                'max_cost_usd': 7.5, 'timeout_seconds': 120}
        body.update(request)
        base = {k: v for k, v in os.environ.items() if not k.startswith(('CT_', 'CLAUDE', 'ANTHROPIC_'))}
        base.update({'PATH': str(self.bin) + os.pathsep + base.get('PATH', ''), 'HOME': str(self.home),
                     'CT_MODEL': 'sonnet', 'CT_BUDGET': 'medium', 'CT_RUNNER_IDLE_SECONDS': '1',
                     'CT_RUNNER_STATE': str(self.dir / 'state'), 'FAKE_MODE': mode,
                     'FAKE_RECORD': str(self.record), 'ANTHROPIC_API_KEY': 'not-a-real-key', 'CLAUDECODE': '1',
                     'PYTHONIOENCODING': 'utf-8:strict'})
        base.update(env or {})
        base = {k: v for k, v in base.items() if v is not None}
        start = time.monotonic()
        result = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(body), capture_output=True,
                                text=True, encoding='utf-8', env=base, timeout=outer)
        return result, time.monotonic() - start

    def seen(self):
        return json.loads(self.record.read_text(encoding='utf-8'))

    def settings(self):
        argv = self.seen()['argv']
        return json.loads(Path(argv[argv.index('--settings') + 1]).read_text(encoding='utf-8'))


    def test_a_finished_session_returns_its_answer_cost_and_tokens(self):
        result, _ = self.runner()
        self.assertEqual(result.returncode, 0, result.stderr)
        reply = json.loads(result.stdout)
        self.assertEqual((reply['answer'], reply['cost_usd'], reply['tokens'], reply['model']),
                         ('NOT READY', 0.25, 10, 'fake-model-1'))
        self.assertTrue(reply['session_log'].endswith('.jsonl'))
        argv = self.seen()['argv']
        self.assertEqual(argv[argv.index('--max-budget-usd') + 1], '7.5')
        self.assertEqual(argv[argv.index('--permission-mode') + 1], 'acceptEdits')
        self.assertEqual(argv[argv.index('--permission-prompts') + 1], 'none')
        self.assertIn('--strict-mcp-config', argv)
        self.assertNotIn('bypassPermissions', argv)
        self.assertEqual(Path(self.seen()['cwd']).resolve(), self.workspace)

    def test_the_session_gets_ct_budget_and_no_inherited_claude_or_api_key_variables(self):
        result, _ = self.runner()
        self.assertEqual(result.returncode, 0, result.stderr)
        env = self.seen()['env']
        self.assertEqual(env.get('CT_BUDGET'), 'medium')
        for name in ('ANTHROPIC_API_KEY', 'CLAUDECODE', 'CT_RUNNER_STATE'):
            self.assertNotIn(name, env)

    def test_the_answer_key_is_never_passed_and_the_checkout_is_denied(self):
        result, _ = self.runner()
        self.assertEqual(result.returncode, 0, result.stderr)
        seen = self.seen()
        argv = seen['argv']
        settings_text = Path(argv[argv.index('--settings') + 1]).read_text(encoding='utf-8')
        self.assertNotIn(self.workspace, Path(argv[argv.index('--settings') + 1]).resolve().parents)
        settings = json.loads(settings_text)
        self.assertIn(str(ROOT), settings['sandbox']['filesystem']['denyRead'])
        self.assertIn('Bash', settings['permissions']['allow'])
        self.assertIs(settings['sandbox']['allowUnsandboxedCommands'], False)
        said = json.dumps([argv, seen['env'], settings_text])
        self.assertNotIn('answer-key', said)
        for key in (ROOT / 'experiment' / 'answer-key').glob('*.md'):
            for line in key.read_text(encoding='utf-8').splitlines():
                if line.startswith('| B'):
                    self.assertNotIn(line.split('|')[3].strip()[:40], said)

    def test_only_the_clickthrough_mcp_server_is_given_and_extra_folders_are_denied(self):
        entry = {'command': 'python3', 'args': ['${CLAUDE_PROJECT_DIR:-.}/.clickthrough/bin/ct-mcp.py',
                                                '--project', '${CLAUDE_PROJECT_DIR:-.}']}
        exports = self.dir / 'packs'
        result, _ = self.runner(mcp_servers={'clickthrough': entry}, deny_read=[str(exports)],
                                env={'CT_EFFORT': 'medium'})
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.seen()['argv']
        self.assertIn('--strict-mcp-config', argv)
        self.assertEqual(argv[argv.index('--effort') + 1], 'medium')
        config = json.loads(Path(argv[argv.index('--mcp-config') + 1]).read_text(encoding='utf-8'))
        self.assertEqual(list(config['mcpServers']), ['clickthrough'])
        self.assertEqual(config['mcpServers']['clickthrough']['args'],
                         [str(self.workspace) + '/.clickthrough/bin/ct-mcp.py', '--project', str(self.workspace)])
        self.assertNotIn(self.workspace, Path(argv[argv.index('--mcp-config') + 1]).resolve().parents)
        settings = self.settings()
        self.assertIn('mcp__clickthrough', settings['permissions']['allow'])
        self.assertIn(str(exports.resolve()), settings['sandbox']['filesystem']['denyRead'])
        self.assertTrue(read_tool_denied(settings, exports.resolve() / 'install.sh'))

    def test_another_mcp_server_is_refused_and_none_means_no_mcp_tools(self):
        result, _ = self.runner(mcp_servers={'clickthrough': {}, 'other': {'command': 'x'}})
        self.assertEqual(result.returncode, 2)
        self.assertIn('clickthrough server only', result.stderr)
        self.assertFalse(self.record.exists())
        result, _ = self.runner()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('--mcp-config', self.seen()['argv'])
        self.assertNotIn('mcp__clickthrough', self.settings()['permissions']['allow'])

    def test_the_cap_is_passed_exactly_never_rounded_up(self):
        result, _ = self.runner(max_cost_usd=12.3456789)
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.seen()['argv']
        self.assertEqual(argv[argv.index('--max-budget-usd') + 1], '12.3456789')
        result, _ = self.runner(max_cost_usd=30)
        argv = self.seen()['argv']
        self.assertEqual(argv[argv.index('--max-budget-usd') + 1], '30')

    def cohort_workspaces(self, scratch):
        # The layout run-cohort.py builds: every workspace made up front, each in its own folder of TMPDIR.
        tmp = scratch / 'tmp'
        spaces = []
        for name in ('ct-cohort-baseline-a1', 'ct-cohort-skills-b2'):
            space = tmp / name / 'helpline'
            space.mkdir(parents=True)
            (space / 'app.js').write_text('console.log(1)\n', encoding='utf-8')
            spaces.append(space)
        (scratch / 'out').mkdir()
        (scratch / 'agent-tmp').mkdir()
        return tmp, spaces

    def test_a_later_run_cannot_read_an_earlier_runs_answer_or_workspace(self):
        scratch = self.dir / 'scratch'
        tmp, (first, second) = self.cohort_workspaces(scratch)
        env = {'TMPDIR': str(tmp), 'CT_RUNNER_AGENT_TMPDIR': str(scratch / 'agent-tmp'), 'CT_RUNNER_STATE': None,
               'CT_RUNNER_DENY_READ': str(scratch)}
        result, _ = self.runner(env=env, workspace=str(first))
        self.assertEqual(result.returncode, 0, result.stderr)
        answers = sorted(scratch.rglob('*.stdout.json'))
        self.assertEqual(len(answers), 1)
        self.assertIn('NOT READY', answers[0].read_text(encoding='utf-8'))
        report = first / '.clickthrough' / 'runs' / 'r1' / 'report.md'
        report.parent.mkdir(parents=True)
        report.write_text('Verdict: NOT READY\n', encoding='utf-8')
        result, _ = self.runner(env=env, workspace=str(second))
        self.assertEqual(result.returncode, 0, result.stderr)
        settings = self.settings()
        for path in (answers[0], report, first, scratch / 'out'):
            with self.subTest(str(path.relative_to(scratch))):
                self.assertTrue(read_tool_denied(settings, path))
                self.assertTrue(sandbox_denied(settings, path))
        for path in (second, second / 'app.js'):
            self.assertFalse(read_tool_denied(settings, path))
            self.assertFalse(sandbox_denied(settings, path))

    def test_the_runners_own_records_are_denied_without_any_deny_setting(self):
        scratch = self.dir / 'scratch'
        tmp, (first, second) = self.cohort_workspaces(scratch)
        env = {'TMPDIR': str(tmp), 'CT_RUNNER_STATE': None}
        self.assertEqual(self.runner(env=env, workspace=str(first))[0].returncode, 0)
        answers = sorted(scratch.rglob('*.stdout.json'))
        self.assertEqual(len(answers), 1)
        self.assertEqual(self.runner(env=env, workspace=str(second))[0].returncode, 0)
        settings = self.settings()
        self.assertTrue(read_tool_denied(settings, answers[0]))
        self.assertTrue(sandbox_denied(settings, answers[0]))

    def test_a_denied_folder_holding_the_workspace_stays_denied_to_the_sandbox(self):
        results = self.dir / 'out'
        result, _ = self.runner(env={'CT_RUNNER_DENY_READ': os.pathsep.join([str(self.dir), str(results)])})
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.seen()['argv']
        settings = json.loads(Path(argv[argv.index('--settings') + 1]).read_text(encoding='utf-8'))
        sandbox = settings['sandbox']['filesystem']
        self.assertIn(str(self.dir), sandbox['denyRead'])
        self.assertIn(str(self.workspace), sandbox['allowRead'])
        rules = settings['permissions']['deny']
        self.assertIn('Read(/%s/**)' % results, rules)
        self.assertNotIn('Read(/%s/**)' % self.dir, rules)  # a Read rule would shut the workspace too

    def test_a_workspace_holding_answer_key_material_is_refused_before_any_session(self):
        key = ROOT / 'experiment' / 'answer-key' / 'sample-app-hard.md'
        shutil.copy(key, self.workspace / 'notes.md')  # same content, another name
        result, _ = self.runner()
        self.assertEqual(result.returncode, 2)
        self.assertIn('answer-key material', result.stderr)
        self.assertFalse(self.record.exists())

    def test_no_cap_no_budget_or_a_workspace_in_the_checkout_is_refused_before_any_session(self):
        cases = [('no cap', {}, {'max_cost_usd': None}, 'max_cost_usd'),
                 ('zero cap', {}, {'max_cost_usd': 0}, 'max_cost_usd'),
                 ('no CT_BUDGET', {'CT_BUDGET': None}, {}, 'CT_BUDGET'),
                 ('no CT_MODEL', {'CT_MODEL': None}, {}, 'CT_MODEL'),
                 ('in the checkout', {}, {'workspace': str(ROOT / 'sample-app-hard')}, 'inside this checkout')]
        for label, env, request, message in cases:
            with self.subTest(label):
                result, _ = self.runner(env=env, **request)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertFalse(self.record.exists())

    def test_a_session_that_waits_on_a_server_after_its_final_turn_returns_and_leaves_nothing(self):
        result, took = self.runner('linger')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(took, 60)
        reply = json.loads(result.stdout)
        self.assertEqual(reply['answer'], 'Verdict: NOT READY.')  # the final turn, not earlier text
        self.assertEqual(reply['cost_usd'], 0.5)
        children = self.seen()['children']
        self.assertEqual(len(children), 3)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and any(alive(pid) for pid in children):
            time.sleep(0.2)
        self.assertEqual([pid for pid in children if alive(pid)], [])

    def test_the_runner_ends_before_run_cohorts_timeout_with_the_default_idle_wait(self):
        # run-cohort.py kills the runner at timeout_seconds; the runner must have stopped the session by then,
        # or nobody stops it. The default idle wait polls every 5 s.
        try:
            result, _ = self.runner('hang', env={'CT_RUNNER_IDLE_SECONDS': None}, outer=20, timeout_seconds=20)
        except subprocess.TimeoutExpired:
            self.fail('the runner outlived the timeout it was given')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('cost is unknown', result.stderr)
        seen = self.seen()
        self.assertEqual([pid for pid in seen['children'] + [seen['pid']] if alive(pid)], [])

    def test_a_session_that_never_finishes_is_stopped_at_the_timeout_with_cost_unknown(self):
        result, took = self.runner('hang', timeout_seconds=4)
        self.assertEqual(result.returncode, 1)
        self.assertIn('cost is unknown', result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertLess(took, 30)
        children = self.seen()['children']
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and any(alive(pid) for pid in children):
            time.sleep(0.2)
        self.assertEqual([pid for pid in children if alive(pid)], [])


if __name__ == '__main__':
    unittest.main()
