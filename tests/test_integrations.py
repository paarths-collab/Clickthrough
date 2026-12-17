"""Cursor and Codex integrations (docs/integrations.md).

The example files parse and point at installed scripts, the Cursor rule cannot drift from the
rules template, the examples hold no absolute or personal paths, the finish check
(`ct-agent-hook.py`) answers in each harness's format and fails safe, and the installer enables
nothing. The checker is a stub here so each gate verdict can be set directly; the real
checker and `ct-hook.py` are covered by test_ct_hook.
"""
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import remove_tree  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
INTEGRATIONS = ROOT / 'integrations'
CURSOR_HOOKS = INTEGRATIONS / 'cursor/hooks.example.json'
CODEX_HOOKS = INTEGRATIONS / 'codex/hooks.example.json'
# READY on its own, not as part of NOT READY: the finish check must never say it.
READY_CLAIM = re.compile(r'(?<!NOT )\bREADY\b')


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no __pycache__ in integrations/
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    return module


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def installed_scripts():
    return set(re.findall(r'"\$pack/scripts/([\w.-]+)"', (ROOT / 'install.sh').read_text(encoding='utf-8')))


def hook_command(path):
    config = json.loads(path.read_text(encoding='utf-8'))
    if 'version' in config:  # Cursor: event -> list of entries
        return config['hooks']['stop'][0]['command']
    return config['hooks']['Stop'][0]['hooks'][0]['command']


class ExampleConfigTest(unittest.TestCase):
    def test_cursor_mcp_config_starts_the_installed_server_for_the_workspace(self):
        server = json.loads((INTEGRATIONS / 'cursor/mcp.example.json').read_text())['mcpServers']['clickthrough']
        self.assertEqual(server['type'], 'stdio')
        self.assertEqual(server['command'], 'python3')
        self.assertEqual(server['args'], ['${workspaceFolder}/.clickthrough/bin/ct-mcp.py', '--project',
                                          '${workspaceFolder}'])
        self.assertIn('ct-mcp.py', installed_scripts())
        self.assertIn("add_argument('--project'", (ROOT / 'scripts/ct-mcp.py').read_text())

    def test_codex_mcp_config_parses_as_toml(self):
        data = tomllib.loads((INTEGRATIONS / 'codex/config.example.toml').read_text())
        self.assertEqual(list(data), ['mcp_servers'])
        server = data['mcp_servers']['clickthrough']
        self.assertEqual(server, {'command': 'python3',
                                  'args': ['<project>/.clickthrough/bin/ct-mcp.py', '--project', '<project>']})

    def test_cursor_hook_config_is_one_bounded_stop_hook(self):
        config = json.loads(CURSOR_HOOKS.read_text())
        self.assertEqual(config['version'], 1)
        self.assertEqual(list(config['hooks']), ['stop'])
        [entry] = config['hooks']['stop']
        self.assertEqual(entry['command'], "python3 .clickthrough/bin/ct-agent-hook.py --harness cursor || echo '{}'")
        self.assertEqual(entry['loop_limit'], 1)
        self.assertIsInstance(entry['timeout'], int)
        self.assertNotIn('failClosed', entry)  # a stop check that cannot run must not hold the agent

    def test_codex_hook_config_is_one_stop_hook_found_from_the_git_root(self):
        config = json.loads(CODEX_HOOKS.read_text())
        self.assertEqual(list(config), ['hooks'])
        self.assertEqual(list(config['hooks']), ['Stop'])
        [group] = config['hooks']['Stop']
        [handler] = group['hooks']
        self.assertEqual(handler['type'], 'command')
        # What the command does is run in ExampleCommandTest.
        self.assertIn('git rev-parse --show-toplevel', handler['command'])
        self.assertIn('python3 "$t/$p.clickthrough/bin/ct-agent-hook.py" --harness codex || echo', handler['command'])
        self.assertIsInstance(handler['timeout'], int)

    def test_hook_script_is_installed_but_no_hook_is_enabled(self):
        self.assertIn('ct-agent-hook.py', installed_scripts())
        self.assertIn('ct-hook.py', installed_scripts())

    def test_examples_hold_no_absolute_or_personal_paths(self):
        absolute = re.compile(r'(?:^|[\s"\'=:])(?:/|~|[A-Za-z]:\\)')
        for path in sorted(INTEGRATIONS.rglob('*')):
            if not path.is_file():
                continue
            text = path.read_text(encoding='utf-8')
            self.assertNotRegex(text, r'/Users/|/home/|/private/|/tmp/|\\Users\\|@[\w-]+\.[a-z]', str(path))
            if path.suffix == '.json':
                values = list(strings(json.loads(text)))
            elif path.suffix == '.toml':
                values = list(strings(tomllib.loads(text)))
            else:
                continue
            for value in values:
                self.assertNotRegex(value, absolute, f'{path.name}: {value!r}')


class CursorRuleTest(unittest.TestCase):
    def setUp(self):
        self.render = load_module('render_cursor_rule', INTEGRATIONS / 'render-cursor-rule.py')
        self.text = (INTEGRATIONS / 'cursor/clickthrough.mdc').read_text(encoding='utf-8')

    def test_rule_is_the_rules_template_with_front_matter(self):
        template = (ROOT / 'templates/rules-snippet.md').read_text(encoding='utf-8')
        self.assertEqual(self.text, self.render.render(template),
                         'run python3 integrations/render-cursor-rule.py --write')
        match = re.fullmatch(r'---\n(.*?)\n---\n(.*)', self.text, re.S)
        self.assertIsNotNone(match)
        front = yaml.safe_load(match.group(1))
        self.assertEqual(set(front), {'description', 'alwaysApply'})
        self.assertIs(front['alwaysApply'], True)
        self.assertIsInstance(front['description'], str)
        self.assertEqual(match.group(2), template)
        self.assertIn('ct-check.py --require-ready', self.text)

    def test_write_flag_regenerates_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'cursor/clickthrough.mdc'
            out.parent.mkdir()
            with mock.patch.object(self.render, 'OUTPUT', out), mock.patch.object(self.render, 'ROOT', Path(tmp)), \
                    mock.patch('sys.stdout', io.StringIO()):
                self.assertEqual(self.render.main(['x', '--write']), 0)
            self.assertEqual(out.read_text(encoding='utf-8'), self.text)


class Fixture(unittest.TestCase):
    """A git project whose .clickthrough/bin has the real ct-agent-hook.py and ct-hook.py and a stub checker."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / 'product'
        self.bin = self.root / '.clickthrough/bin'
        self.bin.mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        (self.root / '.clickthrough/flows.yaml').write_text('version: 2\nflows: []\n')
        (self.root / 'app.py').write_text('print(1)\n')
        for name in ('ct-agent-hook.py', 'ct-hook.py', 'ct_core.py'):
            shutil.copy2(ROOT / 'scripts' / name, self.bin / name)
        # Outside the project, so it cannot change the product fingerprint.
        self.calls = Path(tmp.name).resolve() / 'checker-calls'
        self.verdict('READY', [{'id': 'F1', 'status': 'pass'}])

    def verdict(self, verdict, flows, errors=(), code=None, sleep=0):
        report = {'verdict': verdict, 'errors': list(errors), 'flows': flows}
        code = (0 if verdict == 'READY' else 2) if code is None else code
        (self.bin / 'ct-check.py').write_text(
            'import json, sys, time\n'
            f'with open({str(self.calls)!r}, "a") as f:\n    f.write(json.dumps(sys.argv[1:]) + "\\n")\n'
            f'time.sleep({sleep})\nprint({json.dumps(report)!r})\nsys.exit({code})\n')

    def checker_runs(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def event(self, harness, **overrides):
        if harness == 'cursor':
            event = {'conversation_id': 'c1', 'generation_id': 'g1', 'hook_event_name': 'stop',
                     'cursor_version': '0', 'workspace_roots': [str(self.root)], 'status': 'completed',
                     'loop_count': 0}
        else:
            event = {'session_id': 's1', 'transcript_path': None, 'cwd': str(self.root), 'hook_event_name': 'Stop',
                     'model': 'm', 'turn_id': 't1', 'stop_hook_active': False, 'last_assistant_message': 'done'}
        event.update(overrides)
        return event

    def run_hook(self, harness, event=None, raw=None, script=None, **env):
        full = {k: v for k, v in os.environ.items()
                if k not in ('CLAUDE_PROJECT_DIR', 'CURSOR_PROJECT_DIR', 'CT_HOOK_TIMEOUT', 'CT_AGENT_HOOK_TIMEOUT',
                             'PYTHONDONTWRITEBYTECODE')}  # the harnesses do not set it either
        full.update(env, PYTHONIOENCODING='utf-8:strict')
        data = raw if raw is not None else json.dumps(event if event is not None else self.event(harness))
        out = subprocess.run([sys.executable, str(script or self.bin / 'ct-agent-hook.py'), '--harness', harness],
                             input=data, cwd=self.root, text=True, capture_output=True, env=full, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)  # exit 2 would mean "continue the turn" in both harnesses
        answer = json.loads(out.stdout)
        self.assertNotRegex(out.stdout + out.stderr, READY_CLAIM)
        return answer, out.stderr

    def assert_cannot_tell(self, harness, answer, stderr, why=None):
        if harness == 'codex':
            self.assertEqual(list(answer), ['systemMessage'])
            note = answer['systemMessage']
        else:
            self.assertEqual(answer, {})
            note = stderr
        self.assertIn('CANNOT TELL', note)
        self.assertIn('ct-check.py --json --require-ready', note)
        if why:
            self.assertIn(why, note)

    def assert_block(self, harness, answer, *ids):
        if harness == 'cursor':
            self.assertEqual(list(answer), ['followup_message'])
            text = answer['followup_message']
        else:
            self.assertEqual(sorted(answer), ['decision', 'reason'])
            self.assertEqual(answer['decision'], 'block')
            text = answer['reason']
        for flow in ids:
            self.assertIn(flow, text)
        self.assertIn('ct-parallel.py --needs-run --new-run --gate', text)


class FinishCheckTest(Fixture):
    def each(self):
        for harness in ('cursor', 'codex'):
            with self.subTest(harness=harness):
                state = self.root / '.clickthrough/runs/hook-state.json'
                if state.exists():
                    state.unlink()
                self.calls.unlink(missing_ok=True)
                yield harness

    def test_ready_allows_silently_and_never_says_ready(self):
        for harness in self.each():
            answer, stderr = self.run_hook(harness)
            self.assertEqual((answer, stderr), ({}, ''))
            self.assertEqual(self.checker_runs(), [['--json']])  # the gate's options are not changed

    def test_not_ready_with_a_failing_flow_continues_once_per_state(self):
        self.verdict('NOT READY', [{'id': 'F1', 'status': 'fail'}])
        for harness in self.each():
            answer, _ = self.run_hook(harness)
            self.assert_block(harness, answer, 'F1')
            self.assertEqual(self.run_hook(harness)[0], {})  # same state: never twice
            self.assertEqual(len(self.checker_runs()), 1)

    def test_stale_evidence_continues(self):
        self.verdict('CANNOT TELL (fix the errors above first)', [{'id': 'F2', 'status': 'pass'}],
                     errors=['F2: stale result (product changed since execution)'])
        for harness in self.each():
            self.assert_block(harness, self.run_hook(harness)[0], 'F2')

    def test_cannot_tell_with_untested_flows_allows_without_a_claim(self):
        self.verdict('CANNOT TELL (P0 flows not checked: F3)', [{'id': 'F3', 'status': 'untested'}])
        for harness in self.each():
            self.assertEqual(self.run_hook(harness), ({}, ''))

    def test_cannot_tell_with_invalid_audit_data_says_so_and_is_not_remembered(self):
        self.verdict('CANNOT TELL (fix the errors above first)', [], errors=['coverage.yaml: not a mapping'])
        for harness in self.each():
            answer, stderr = self.run_hook(harness)
            self.assert_cannot_tell(harness, answer, stderr, 'coverage.yaml')
            self.run_hook(harness)
            self.assertEqual(len(self.checker_runs()), 2)  # unverified is never remembered

    def test_gate_missing_is_cannot_tell(self):
        (self.bin / 'ct-check.py').unlink()
        for harness in self.each():
            answer, stderr = self.run_hook(harness)
            self.assert_cannot_tell(harness, answer, stderr, 'could not run')

    def test_gate_that_hangs_is_cannot_tell(self):
        self.verdict('NOT READY', [{'id': 'F1', 'status': 'fail'}], sleep=30)
        for harness in self.each():
            started = time.monotonic()
            answer, stderr = self.run_hook(harness, CT_HOOK_TIMEOUT='1')
            self.assertLess(time.monotonic() - started, 20)
            self.assert_cannot_tell(harness, answer, stderr, 'timed out')

    @unittest.skipUnless(os.name == 'posix', 'process groups are POSIX')
    def test_outer_timeout_leaves_no_checker_running(self):
        # ct-hook.py's own limit is longer than the adapter's: the adapter cuts it off, and must take the
        # checker it started with it rather than leave it running with no limit.
        pids = self.root.parent / 'checker-pids'
        (self.bin / 'ct-check.py').write_text(
            'import os, time\n'
            f'with open({str(pids)!r}, "a") as f:\n    f.write(f"{{os.getpid()}}\\n")\n'
            'time.sleep(60)\n')
        survivors = []
        for harness in self.each():
            pids.unlink(missing_ok=True)
            started = time.monotonic()
            answer, stderr = self.run_hook(harness, CT_HOOK_TIMEOUT='100', CT_AGENT_HOOK_TIMEOUT='2')
            self.assertLess(time.monotonic() - started, 20)
            self.assert_cannot_tell(harness, answer, stderr, 'did not answer within 2s')
            started = [int(p) for p in pids.read_text().split()]
            self.assertEqual(len(started), 1)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and self.alive(started[0]):
                time.sleep(0.1)
            if self.alive(started[0]):
                os.kill(started[0], 9)
                survivors.append((harness, started[0]))
        self.assertEqual(survivors, [], 'the checker kept running after the adapter timed out')

    @unittest.skipUnless(os.name == 'posix', 'process groups are POSIX')
    def test_a_block_the_adapter_never_delivered_is_given_again(self):
        # ct-hook.py runs in its own session, so it outlives an adapter the harness kills: it must not remember
        # a block that nobody received.
        pids = self.root.parent / 'checker-pids'
        report = {'verdict': 'NOT READY', 'errors': [], 'flows': [{'id': 'F1', 'status': 'fail'}]}
        (self.bin / 'ct-check.py').write_text(
            'import os, sys, time\n'
            f'with open({str(pids)!r}, "a") as f:\n    f.write(f"{{os.getppid()}}\\n")\n'
            f'time.sleep(3)\nprint({json.dumps(report)!r})\nsys.exit(2)\n')
        for harness in self.each():
            for sent in (signal.SIGTERM, signal.SIGKILL):
                with self.subTest(signal=sent.name):
                    pids.unlink(missing_ok=True)
                    (self.root / '.clickthrough/runs/hook-state.json').unlink(missing_ok=True)
                    run = subprocess.Popen([sys.executable, str(self.bin / 'ct-agent-hook.py'), '--harness', harness],
                                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           text=True, cwd=self.root, start_new_session=True)
                    run.stdin.write(json.dumps(self.event(harness)))
                    run.stdin.close()
                    self.wait_until(lambda: pids.is_file() and pids.read_text().endswith('\n'))
                    os.killpg(run.pid, sent)
                    run.wait(timeout=30)
                    run.stdout.close()
                    run.stderr.close()
                    hook = int(pids.read_text().split()[0])
                    self.wait_until(lambda: not self.alive(hook))
                    self.assert_block(harness, self.run_hook(harness)[0], 'F1')

    def wait_until(self, done):
        deadline = time.monotonic() + 30
        while not done():
            self.assertLess(time.monotonic(), deadline, 'timed out waiting')
            time.sleep(0.05)

    @staticmethod
    def alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        # A killed child of an exited parent is reaped by init; a zombie counts as gone.
        state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout
        return bool(state.strip()) and not state.strip().startswith('Z')

    def test_gate_printing_garbage_is_cannot_tell(self):
        (self.bin / 'ct-check.py').write_text('print("<html>")\n')
        for harness in self.each():
            answer, stderr = self.run_hook(harness)
            self.assert_cannot_tell(harness, answer, stderr)

    def test_missing_or_broken_ct_hook_is_cannot_tell(self):
        (self.bin / 'ct-hook.py').write_text('import sys\nprint("<<<")\nsys.exit(2)\n')
        for harness in self.each():
            answer, stderr = self.run_hook(harness)
            self.assert_cannot_tell(harness, answer, stderr, 'exited 2')
        (self.bin / 'ct-hook.py').write_text('print(\'{"decision": "block"}\')\n')
        for harness in self.each():
            answer, stderr = self.run_hook(harness)
            self.assert_cannot_tell(harness, answer, stderr, 'without a reason')
        (self.bin / 'ct-hook.py').unlink()
        for harness in self.each():
            answer, stderr = self.run_hook(harness)
            self.assert_cannot_tell(harness, answer, stderr, 'not next to')

    def test_ct_hook_that_hangs_is_cannot_tell(self):
        (self.bin / 'ct-hook.py').write_text('import time\ntime.sleep(30)\n')
        for harness in self.each():
            started = time.monotonic()
            answer, stderr = self.run_hook(harness, CT_AGENT_HOOK_TIMEOUT='1')
            self.assertLess(time.monotonic() - started, 20)
            self.assert_cannot_tell(harness, answer, stderr, 'within 1s')

    def test_malformed_input_is_cannot_tell_and_runs_nothing(self):
        self.verdict('NOT READY', [{'id': 'F1', 'status': 'fail'}])
        for harness in self.each():
            for raw in ('', 'not json', '[1, 2]', '"text"', 'null', '{"cwd": '):
                answer, stderr = self.run_hook(harness, raw=raw)
                self.assert_cannot_tell(harness, answer, stderr, 'not a JSON object')
        bad = {'cursor': [{'loop_count': 'zero'}, {'loop_count': True}, {'loop_count': None},
                          {'workspace_roots': 'not a list'}, {'workspace_roots': [None, 7]}],
               'codex': [{'stop_hook_active': 'no'}, {'cwd': None}, {'cwd': 7}]}
        for harness in self.each():
            for overrides in bad[harness]:
                answer, stderr = self.run_hook(harness, self.event(harness, **overrides))
                self.assert_cannot_tell(harness, answer, stderr)
        self.assertEqual(self.checker_runs(), [])

    def test_a_turn_already_continued_is_never_continued_again(self):
        self.verdict('NOT READY', [{'id': 'F1', 'status': 'fail'}])
        for harness in self.each():
            overrides = [{'loop_count': 1}, {'loop_count': 5}, {'status': 'aborted'}, {'status': 'error'}] \
                if harness == 'cursor' else [{'stop_hook_active': True}]
            for each in overrides:
                self.assertEqual(self.run_hook(harness, self.event(harness, **each)), ({}, ''))
        self.assertEqual(self.checker_runs(), [])

    def test_wrong_arguments_allow(self):
        for args in ([], ['--harness'], ['--harness', 'vscode'], ['--harness', 'cursor', 'extra']):
            out = subprocess.run([sys.executable, str(self.bin / 'ct-agent-hook.py'), *args], input='{}',
                                 text=True, capture_output=True)
            self.assertEqual((out.returncode, json.loads(out.stdout)), (0, {}), args)

    def test_project_is_found_from_a_subdirectory_or_another_root(self):
        self.verdict('NOT READY', [{'id': 'F1', 'status': 'fail'}])
        sub = self.root / 'src'
        sub.mkdir()
        other = self.root.parent / 'other'
        other.mkdir()
        for harness in self.each():
            event = self.event('cursor', workspace_roots=[str(other), str(self.root)]) if harness == 'cursor' \
                else self.event('codex', cwd=str(sub))
            self.assert_block(harness, self.run_hook(harness, event)[0], 'F1')
        self.calls.unlink()
        answer = self.run_hook('cursor', self.event('cursor', workspace_roots=None),
                               CURSOR_PROJECT_DIR=str(self.root))[0]
        self.assertEqual(answer, {})  # same state as the block above: not repeated
        self.assertEqual(len(self.checker_runs()), 0)

    def test_a_multi_root_workspace_checks_the_project_whose_hook_is_running(self):
        self.verdict('NOT READY', [{'id': 'F1', 'status': 'fail'}])
        other = self.root.parent / 'other'
        (other / '.clickthrough').mkdir(parents=True)
        (other / '.clickthrough/flows.yaml').write_text('version: 2\nflows: []\n')
        event = self.event('cursor', workspace_roots=[str(other), str(self.root)])
        self.assert_block('cursor', self.run_hook('cursor', event)[0], 'F1')
        self.assertFalse((other / '.clickthrough/runs').exists())

    def test_no_registry_allows_and_writes_nothing(self):
        (self.root / '.clickthrough/flows.yaml').unlink()
        for harness in self.each():
            self.assertEqual(self.run_hook(harness), ({}, ''))
        self.assertFalse((self.root / '.clickthrough/runs').exists())
        self.assertEqual(self.checker_runs(), [])

    def test_only_write_is_the_state_file(self):
        self.verdict('NOT READY', [{'id': 'F1', 'status': 'fail'}])
        before = sorted(p.relative_to(self.root) for p in self.root.rglob('*') if '.git' not in p.parts)
        for harness in self.each():
            self.run_hook(harness)
        after = sorted(p.relative_to(self.root) for p in self.root.rglob('*') if '.git' not in p.parts)
        self.assertEqual(sorted(set(after) - set(before)),
                         [Path('.clickthrough/runs'), Path('.clickthrough/runs/hook-state.json')])


class ExampleCommandTest(Fixture):
    """The example hook commands run through a shell, as both harnesses document their examples."""

    def monorepo(self):
        """Move the product to mono/app: the Git root is above the folder Clickthrough is installed in."""
        mono = self.root.parent / 'mono'
        remove_tree(self.root / '.git')
        mono.mkdir()
        subprocess.run(['git', 'init', '-q', str(mono)], check=True)
        self.root = self.root.rename(mono / 'app')
        self.bin = self.root / '.clickthrough/bin'
        return mono

    def shell(self, command, cwd, event):
        env = {k: v for k, v in os.environ.items() if k not in ('CLAUDE_PROJECT_DIR', 'CURSOR_PROJECT_DIR')}
        out = subprocess.run(['sh', '-c', command], cwd=cwd, input=json.dumps(event), text=True,
                             capture_output=True, env=env, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_commands_reach_the_check(self):
        self.verdict('NOT READY', [{'id': 'F1', 'status': 'fail'}])
        answer = self.shell(hook_command(CURSOR_HOOKS), self.root, self.event('cursor'))
        self.assert_block('cursor', answer, 'F1')
        (self.root / '.clickthrough/runs/hook-state.json').unlink()
        sub = self.root / 'src'
        sub.mkdir()
        answer = self.shell(hook_command(CODEX_HOOKS), sub, self.event('codex', cwd=str(sub)))
        self.assert_block('codex', answer, 'F1')

    def assert_did_not_run(self, answer):
        self.assertEqual(list(answer), ['systemMessage'])
        self.assertIn('CANNOT TELL', answer['systemMessage'])
        self.assertIn('did not run', answer['systemMessage'])

    def test_codex_command_finds_an_install_in_a_subfolder_of_the_git_root(self):
        self.verdict('NOT READY', [{'id': 'F1', 'status': 'fail'}])
        mono = self.monorepo()
        deep = self.root / 'src dir/inner'
        deep.mkdir(parents=True)
        for cwd in (self.root, deep):
            with self.subTest(cwd=cwd.name):
                (self.root / '.clickthrough/runs/hook-state.json').unlink(missing_ok=True)
                answer = self.shell(hook_command(CODEX_HOOKS), cwd, self.event('codex', cwd=str(cwd)))
                self.assert_block('codex', answer, 'F1')
        # Above the install nothing says which project is meant: the user is told, not left with silence.
        self.assert_did_not_run(self.shell(hook_command(CODEX_HOOKS), mono, self.event('codex', cwd=str(mono))))

    def test_codex_command_runs_nothing_from_above_the_git_root(self):
        marker = self.root.parent / 'ran'
        outside = self.root.parent / '.clickthrough/bin'
        outside.mkdir(parents=True)
        (outside / 'ct-agent-hook.py').write_text(f'open({str(marker)!r}, "w").close()\nprint("{{}}")\n')
        shutil.rmtree(self.bin)
        self.assert_did_not_run(self.shell(hook_command(CODEX_HOOKS), self.root, self.event('codex')))
        self.assertFalse(marker.exists())

    def test_commands_answer_json_and_exit_0_when_the_script_is_missing(self):
        # python3 exits 2 when it cannot open a script, and exit 2 means "continue" to both harnesses.
        shutil.rmtree(self.bin)
        outside = self.root.parent / 'not-a-repository'
        outside.mkdir()
        for path, harness in ((CURSOR_HOOKS, 'cursor'), (CODEX_HOOKS, 'codex')):
            for cwd in (self.root, outside):
                with self.subTest(harness=harness, cwd=cwd.name):
                    answer = self.shell(hook_command(path), cwd, self.event(harness))
                    if harness == 'cursor':
                        self.assertEqual(answer, {})  # Cursor's stop hook has no field for the user
                    else:
                        self.assert_did_not_run(answer)


class OptInTest(unittest.TestCase):
    def test_installer_enables_no_integration(self):
        with tempfile.TemporaryDirectory() as tmp:
            for mode in ('cursor', 'codex', 'claude'):
                with self.subTest(mode=mode):
                    project = Path(tmp) / mode
                    project.mkdir()
                    out = subprocess.run(['bash', str(ROOT / 'install.sh'), mode, str(project)],
                                         capture_output=True, text=True)
                    self.assertEqual(out.returncode, 0, out.stderr)
                    names = {str(p.relative_to(project)) for p in project.rglob('*')}
                    self.assertFalse([n for n in names if n.split('/')[0] in ('.cursor', '.codex')], names)
                    self.assertFalse([n for n in names if n.endswith('.mdc')], names)
                    self.assertFalse((project / '.claude/settings.json').exists())
                    self.assertFalse((project / '.mcp.json').exists())
                    self.assertTrue((project / '.clickthrough/bin/ct-agent-hook.py').is_file())


if __name__ == '__main__':
    unittest.main()
