"""experiment/runners/claude-code.py: the headless Claude Code adapter, driven against a fake `claude` on PATH.

No real Claude Code, Docker or network is used: `claude` and `docker` are small scripts in a temporary
folder put first on PATH.
"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
RUNNERS = ROOT / 'experiment' / 'runners'
FAKE = RUNNERS / 'fake-claude.py'
KEY = 'test-value-not-a-real-key'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ADAPTER = load('claude_code_runner', RUNNERS / 'claude-code.py')

# A docker stand-in: `image inspect` names an image id, `run --network=none IMAGE claude --version`
# answers, and a session run starts the fake claude with the host folders the -v options mount.
FAKE_DOCKER = r'''
import json, os, subprocess, sys
args = sys.argv[1:]
with open(os.environ['FAKE_DOCKER_RECORD'], 'a') as handle:
    handle.write(json.dumps({'argv': args, 'key_in_env': os.environ.get('ANTHROPIC_API_KEY')}) + '\n')
if args[:2] == ['image', 'inspect']:
    print('sha256:' + 'f' * 64)
    sys.exit(0)
if args[0] == 'kill':
    sys.exit(0)
image_at = args.index(os.environ['FAKE_DOCKER_IMAGE'])
inner = args[image_at + 2:]
if inner == ['--version']:
    print('0.0.0 (fake Claude Code in a container)')
    sys.exit(0)
mounts = dict(reversed(args[i + 1].split(':')[:2]) for i, a in enumerate(args[:image_at]) if a == '-v')
env = {'PATH': os.environ['PATH'], 'CLAUDE_CONFIG_DIR': mounts['/agent/config']}
sys.exit(subprocess.run([sys.executable, os.environ['FAKE_CLAUDE'], *inner], cwd=mounts['/workspace'],
                        env=env).returncode)
'''


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A killed child of an exited parent may linger as a zombie until init reaps it.
    state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith('Z')


class AdapterTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        bin_dir = self.dir / 'bin'
        bin_dir.mkdir()
        for name, target in (('claude', FAKE), ('docker', self.dir / 'docker.py')):
            script = bin_dir / name
            script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{target}" "$@"\n')
            script.chmod(0o755)
        (self.dir / 'docker.py').write_text(FAKE_DOCKER)
        self.workspace = self.dir / 'workspace'
        self.workspace.mkdir()
        (self.dir / 'mcp.json').write_text('{"mcpServers": {"playwright": {"command": "mcp-server-playwright"}}}\n')
        self.record = self.dir / 'calls.jsonl'
        self.env = {'PATH': f'{bin_dir}{os.pathsep}{os.environ["PATH"]}', 'ANTHROPIC_API_KEY': KEY,
                    'ANTHROPIC_BASE_URL': 'https://operator.example', 'OPERATOR_PRIVATE': 'x',
                    'FAKE_CLAUDE_RECORD': str(self.record), 'FAKE_DOCKER_RECORD': str(self.dir / 'docker.jsonl'),
                    'FAKE_DOCKER_IMAGE': 'ct-agent:test', 'FAKE_CLAUDE': str(FAKE),
                    'FAKE_CLAUDE_CHILD_PID': str(self.dir / 'child.pid'), 'HOME': str(self.dir / 'operator-home')}
        self.config = {
            'claude': 'claude', 'model': 'test-model', 'effort': 'high', 'permission_mode': 'bypassPermissions',
            'allowed_tools': ['Bash(git *)', 'Read'], 'disallowed_tools': ['WebFetch'], 'mcp_config': 'mcp.json',
            'max_cost_usd': 5, 'timeout_seconds': 3600, 'account': 'test account', 'credential_env': 'ANTHROPIC_API_KEY',
            'artifacts_dir': 'artifacts', 'pass_env': ['FAKE_CLAUDE_RECORD', 'FAKE_CLAUDE_MODE', 'FAKE_CLAUDE_CHILD_PID'],
            'isolation': 'host'}

    def request(self, **change):
        return {'prompt': 'Evaluate whether this project is ready for real users.', 'workspace': str(self.workspace),
                'condition': 'baseline', 'fresh_session': True, 'max_cost_usd': 5, 'timeout_seconds': 3600, **change}

    def adapter(self, request=None, config=None, mode=None, extra=()):
        path = self.dir / 'runner.json'
        path.write_text(json.dumps(config or self.config))
        env = dict(self.env, **({'FAKE_CLAUDE_MODE': mode} if mode else {}))
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err), mock.patch('sys.stdin', io.StringIO(json.dumps(request or self.request()))):
            code = ADAPTER.main(['--config', str(path), *extra])
        reply = json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None
        return code, reply, err.getvalue()

    def calls(self):
        return [json.loads(line) for line in self.record.read_text().splitlines()] if self.record.exists() else []

    def test_a_run_records_settings_and_finds_the_session_log(self):
        code, reply, err = self.adapter()
        self.assertEqual(code, 0, err)
        self.assertEqual((reply['status'], reply['cost_usd'], reply['model']), ('ok', 0, 'test-model'))
        self.assertIn('NOT READY', reply['answer'])
        self.assertEqual(reply['harness'], 'claude-code-headless 0.0.0 (fake Claude Code)')
        self.assertIsNone(reply['tokens'])
        folder = Path(reply['artifacts']['folder'])
        self.assertTrue(Path(reply['session_log']).is_file())
        self.assertIn(str(folder / 'claude-config' / 'projects'), reply['session_log'])
        self.assertEqual(json.loads((folder / 'result.json').read_text())['subtype'], 'success')
        self.assertEqual(json.loads((folder / 'reply.json').read_text()), reply)
        settings = reply['settings']
        self.assertEqual((settings['effort'], settings['account'], settings['max_cost_usd']), ('high', 'test account', 5))
        # What audit-run.py compares across a cohort, read from the run: the effort it was started with, the
        # tools the session's init message listed (the browser MCP tool included) and the machine.
        self.assertEqual(reply['effort'], 'high')
        self.assertEqual(reply['tools'], sorted(['Bash', 'Edit', 'Glob', 'Grep', 'Read', 'Task', 'TodoWrite', 'Write',
                                                 'mcp__playwright__browser_navigate']))
        self.assertTrue(reply['environment'].startswith('host '))
        self.assertEqual(reply['isolation']['mcp_servers'], [{'name': 'playwright', 'status': 'connected'}])
        self.assertEqual(reply['isolation']['workspace_in_session'], str(self.workspace))
        # The run folder holds the session's HOME; its name must not say the condition.
        self.assertNotIn('baseline', folder.name)
        self.assertEqual(settings['mcp_config_sha256'], ADAPTER.sha256(self.dir / 'mcp.json'))
        cost = subprocess.run([sys.executable, str(ROOT / 'experiment' / 'run-cost.py'), reply['session_log']],
                              capture_output=True, text=True)
        self.assertEqual(cost.returncode, 0, cost.stderr)
        self.assertEqual(json.loads(cost.stdout)['assistant_messages'], 4)

    def test_the_command_line_carries_every_setting(self):
        self.adapter()
        argv = self.calls()[-1]['argv']
        joined = ' '.join(argv)
        for part in ('--output-format stream-json --verbose', '--model test-model', '--effort high', '--max-budget-usd 5',
                     '--permission-mode bypassPermissions', '--permission-prompts none',
                     '--setting-sources project,local', '--strict-mcp-config'):
            self.assertIn(part, joined)
        self.assertEqual(argv[:2], ['-p', 'Evaluate whether this project is ready for real users.'])
        self.assertEqual(argv[-5:], ['--allowed-tools', 'Bash(git *)', 'Read', '--disallowed-tools', 'WebFetch'])
        mcp = argv[argv.index('--mcp-config') + 1]
        self.assertEqual(Path(mcp).read_bytes(), (self.dir / 'mcp.json').read_bytes())

    def test_the_session_sees_none_of_the_operator_setup(self):
        _, reply, _ = self.adapter()
        call = self.calls()[-1]
        folder = Path(reply['artifacts']['folder'])
        self.assertEqual(call['home'], str(folder / 'home'))
        self.assertEqual(call['config_dir'], str(folder / 'claude-config'))
        self.assertEqual(call['cwd'], str(self.workspace))
        self.assertTrue(call['credential_set'])
        allowed = {'PATH', 'HOME', 'CLAUDE_CONFIG_DIR', 'TMPDIR', 'LANG', 'LC_ALL', 'ANTHROPIC_API_KEY',
                   'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC', 'DISABLE_AUTOUPDATER', *self.config['pass_env']}
        # The shell wrapper and Python may add a few of their own (PWD, SHLVL, LC_CTYPE on macOS).
        leaked = {n for n in call['env'] if n not in allowed and n not in ('PWD', 'SHLVL', '_', 'LC_CTYPE', '__CF_USER_TEXT_ENCODING')}
        self.assertEqual(leaked, set())
        self.assertNotIn(KEY, json.dumps(reply))
        self.assertNotIn(KEY, (folder / 'command.json').read_text())

    def test_two_conditions_get_identical_settings(self):
        _, first, _ = self.adapter()
        _, second, _ = self.adapter(self.request(condition='skills'))
        self.assertEqual(first['settings'], second['settings'])
        a, b = (c['argv'] for c in self.calls() if c['argv'] != ['--version'])
        strip = {'--session-id', '--mcp-config'}

        def norm(argv):
            return [x for i, x in enumerate(argv) if x not in strip and argv[i - 1] not in strip]
        self.assertEqual(norm(a), norm(b))
        self.assertNotEqual(first['session_id'], second['session_id'])

    def test_missing_settings_are_refused_before_anything_runs(self):
        for key in ('model', 'effort', 'account', 'max_cost_usd', 'mcp_config', 'credential_env', 'pass_env'):
            config = dict(self.config)
            del config[key]
            code, _, err = self.adapter(config=config)
            self.assertEqual(code, 2)
            self.assertIn(key, err)
        self.assertEqual(self.calls(), [])

    def test_requests_that_would_make_conditions_differ_are_refused(self):
        for change, words in (({'max_cost_usd': 4}, 'max_cost_usd'), ({'timeout_seconds': 60}, 'timeout_seconds'),
                              ({'fresh_session': False}, 'fresh'), ({'workspace': str(self.dir / 'nope')}, 'folder')):
            code, _, err = self.adapter(self.request(**change))
            self.assertEqual(code, 2, change)
            self.assertIn(words, err)
        self.assertEqual(self.calls(), [])

    def test_pass_env_cannot_carry_auth_or_endpoint_settings(self):
        for name in ('ANTHROPIC_BASE_URL', 'CLAUDE_CODE_USE_BEDROCK', 'HOME', 'HTTPS_PROXY'):
            code, _, err = self.adapter(config=dict(self.config, pass_env=[name]))
            self.assertEqual(code, 2, name)
            self.assertIn(name, err)

    def test_no_credential_means_no_run(self):
        self.env.pop('ANTHROPIC_API_KEY')
        code, _, err = self.adapter()
        self.assertEqual(code, 2)
        self.assertIn('ANTHROPIC_API_KEY is not set', err)
        self.assertEqual(self.calls(), [])

    def test_an_unreported_cost_is_null_not_zero(self):
        code, reply, _ = self.adapter(mode='no-cost')
        self.assertEqual(code, 0)
        self.assertIsNone(reply['cost_usd'])

    def test_an_error_result_keeps_its_cost_and_gives_no_answer(self):
        _, reply, _ = self.adapter(mode='error')
        self.assertEqual((reply['status'], reply['subtype'], reply['cost_usd'], reply['answer']),
                         ('error', 'error_max_budget_usd', 1.25, ''))

    def test_output_that_is_not_json_leaves_cost_unknown(self):
        _, reply, _ = self.adapter(mode='garbage')
        self.assertEqual((reply['status'], reply['cost_usd'], reply['tools']), ('error', None, None))
        self.assertIsNone(reply['artifacts']['result_json'])
        self.assertIn('this is not json', Path(reply['artifacts']['output']).read_text())

    def test_a_timeout_kills_the_whole_process_group(self):
        config = dict(self.config, timeout_seconds=3)
        with mock.patch.object(ADAPTER, 'MARGIN_SECONDS', 1), mock.patch.object(ADAPTER, 'KILL_GRACE_SECONDS', 1):
            start = time.monotonic()
            code, reply, err = self.adapter(self.request(timeout_seconds=3), config=config, mode='sleep')
        self.assertEqual(code, 0, err)
        self.assertLess(time.monotonic() - start, 30)
        self.assertEqual((reply['status'], reply['timed_out'], reply['cost_usd']), ('timeout', True, None))
        pid = int((self.dir / 'child.pid').read_text())
        for _ in range(50):
            if not alive(pid):
                break
            time.sleep(0.1)
        self.assertFalse(alive(pid))

    def test_processes_left_behind_by_a_finished_run_are_killed(self):
        _, reply, _ = self.adapter(mode='leave-child')
        self.assertEqual(reply['status'], 'ok')
        pid = int((self.dir / 'child.pid').read_text())
        for _ in range(50):
            if not alive(pid):
                break
            time.sleep(0.1)
        self.assertFalse(alive(pid))

    def test_check_prints_the_plan_and_runs_nothing(self):
        code, _, _ = self.adapter(extra=['--check'])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls(), [])

    def test_container_mode_mounts_only_the_run_folders_and_passes_the_key_by_name(self):
        config = dict(self.config, isolation='container', container={
            'image': 'ct-agent:test', 'network': 'ct-agent-internal', 'proxy_url': 'http://ct-egress:3128',
            'memory': '4g', 'cpus': 2, 'pids_limit': 512})
        code, reply, err = self.adapter(config=config)
        self.assertEqual(code, 0, err)
        self.assertEqual(reply['status'], 'ok')
        self.assertEqual(reply['isolation']['image_id'], 'sha256:' + 'f' * 64)
        self.assertEqual(reply['environment'], 'sha256:' + 'f' * 64)
        self.assertEqual(reply['isolation']['workspace_in_session'], '/workspace')
        self.assertTrue(Path(reply['session_log']).is_file())
        runs = [json.loads(line) for line in (self.dir / 'docker.jsonl').read_text().splitlines()]
        session = next(r for r in runs if r['argv'][0] == 'run' and '--name' in r['argv'])
        argv = session['argv']
        self.assertEqual(session['key_in_env'], KEY)  # docker reads the value from its own environment
        self.assertNotIn(KEY, ' '.join(argv))
        self.assertIn('ANTHROPIC_API_KEY', argv)
        self.assertEqual(argv[argv.index('--network') + 1], 'ct-agent-internal')
        self.assertIn('HTTPS_PROXY=http://ct-egress:3128', argv)
        self.assertIn('--cap-drop=ALL', argv)
        mounts = [argv[i + 1].split(':')[1] for i, a in enumerate(argv) if a == '-v']
        self.assertEqual(sorted(mounts), ['/agent/config', '/agent/home', '/agent/mcp.json', '/workspace'])
        version = next(r for r in runs if r['argv'][-1] == '--version')
        self.assertIn('--network=none', version['argv'])

    def test_container_config_must_be_complete(self):
        code, _, err = self.adapter(config=dict(self.config, isolation='container', container={'image': 'x'}))
        self.assertEqual(code, 2)
        self.assertIn('container.network', err)


if __name__ == '__main__':
    unittest.main()
