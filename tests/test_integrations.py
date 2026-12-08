"""Cursor and Codex integration files: example configs parse, the Cursor rule cannot drift
from the rules template, the Cursor stop-hook adapter fails open, and nothing is enabled by the installer."""
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
INTEGRATIONS = ROOT / 'integrations'


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def parse_toml_subset(text):
    """Parse the TOML subset the example uses: comments, [a.b] tables, key = "string" or ["array"].

    Python 3.9 has no tomllib. Strings and arrays of basic strings are valid JSON, so values go through json.loads.
    """
    data, table = {}, None
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        header = re.fullmatch(r'\[([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)\]', line)
        if header:
            table = data
            for part in header.group(1).split('.'):
                table = table.setdefault(part, {})
            continue
        key = re.fullmatch(r'([A-Za-z0-9_-]+)\s*=\s*(.+)', line)
        if not key or table is None:
            raise ValueError(f'line {number} is not a table header or key/value: {raw!r}')
        table[key.group(1)] = json.loads(key.group(2))
    return data


class ExampleConfigTest(unittest.TestCase):
    def test_cursor_mcp_config_points_at_the_installed_server(self):
        config = json.loads((INTEGRATIONS / 'cursor/mcp.example.json').read_text())
        server = config['mcpServers']['clickthrough']
        self.assertEqual(server['command'], 'python3')
        self.assertEqual(server['args'][0], '${workspaceFolder}/.clickthrough/bin/ct-mcp.py')
        self.assertEqual(server['args'][1:], ['--project', '${workspaceFolder}'])
        self.assertTrue((ROOT / 'scripts/ct-mcp.py').is_file())

    def test_cursor_hook_config_is_a_stop_hook_for_the_adapter(self):
        config = json.loads((INTEGRATIONS / 'cursor/hooks.example.json').read_text())
        self.assertEqual(config['version'], 1)
        self.assertEqual(list(config['hooks']), ['stop'])
        entry = config['hooks']['stop'][0]
        self.assertEqual(entry['command'], 'python3 .clickthrough/bin/ct-cursor-hook.py')
        self.assertIsInstance(entry['timeout'], int)
        self.assertEqual(entry['loop_limit'], 1)

    def test_codex_hook_config_runs_ct_hook_on_stop_only(self):
        config = json.loads((INTEGRATIONS / 'codex/hooks.example.json').read_text())
        self.assertEqual(list(config['hooks']), ['Stop'])
        handlers = [h for group in config['hooks']['Stop'] for h in group['hooks']]
        self.assertEqual(len(handlers), 1)
        self.assertEqual(handlers[0]['type'], 'command')
        self.assertIn('.clickthrough/bin/ct-hook.py', handlers[0]['command'])
        self.assertIn('git rev-parse --show-toplevel', handlers[0]['command'])
        self.assertIsInstance(handlers[0]['timeout'], int)

    def test_codex_mcp_config_parses(self):
        text = (INTEGRATIONS / 'codex/config.example.toml').read_text()
        data = parse_toml_subset(text)
        server = data['mcp_servers']['clickthrough']
        self.assertEqual(server['command'], 'python3')
        self.assertTrue(server['args'][0].endswith('/.clickthrough/bin/ct-mcp.py'))
        self.assertEqual(server['args'][1], '--project')
        try:
            import tomllib  # Python 3.11 and later: the real parser must agree with the subset parser
        except ImportError:
            return
        self.assertEqual(tomllib.loads(text), data)

    def test_toml_subset_parser_rejects_garbage(self):
        with self.assertRaises(ValueError):
            parse_toml_subset('[mcp_servers.x]\ncommand = python3 -m\nthis is not toml')

    def test_example_configs_contain_no_personal_paths(self):
        for path in INTEGRATIONS.rglob('*'):
            if path.is_file():
                text = path.read_text()
                self.assertNotRegex(text, r'/Users/|/home/\w|@\w+\.\w+', str(path))


class CursorRuleTest(unittest.TestCase):
    def setUp(self):
        self.render = load_module('render_cursor_rule', INTEGRATIONS / 'render-cursor-rule.py')

    def test_rule_file_is_generated_from_the_template(self):
        template = (ROOT / 'templates/rules-snippet.md').read_text()
        committed = (INTEGRATIONS / 'cursor/clickthrough.mdc').read_text()
        self.assertEqual(committed, self.render.render(template),
                         'run: python3 integrations/render-cursor-rule.py --write')

    def test_rule_follows_a_template_change(self):
        changed = (ROOT / 'templates/rules-snippet.md').read_text() + '\n- A new rule.\n'
        self.assertNotEqual((INTEGRATIONS / 'cursor/clickthrough.mdc').read_text(), self.render.render(changed))

    def test_rule_has_mdc_frontmatter_and_the_marked_block(self):
        text = (INTEGRATIONS / 'cursor/clickthrough.mdc').read_text()
        match = re.match(r'---\n(.*?)\n---\n', text, re.S)
        self.assertIsNotNone(match)
        fields = dict(line.split(': ', 1) for line in match.group(1).splitlines())
        self.assertEqual(set(fields), {'description', 'alwaysApply'})
        self.assertEqual(fields['alwaysApply'], 'true')
        self.assertIn('<!-- clickthrough:start -->', text)
        self.assertIn('<!-- clickthrough:end -->', text)
        self.assertIn('ct-check.py --require-ready', text)

    def test_write_flag_regenerates_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'rule.mdc'
            with mock.patch.object(self.render, 'OUTPUT', out), mock.patch.object(self.render, 'ROOT', Path(tmp)):
                self.render.OUTPUT.parent.mkdir(exist_ok=True)
                stdout = io.StringIO()
                with mock.patch('sys.stdout', stdout):
                    self.assertEqual(self.render.main(['x', '--write']), 0)
            self.assertEqual(out.read_text(), (INTEGRATIONS / 'cursor/clickthrough.mdc').read_text())


class HookFixture(unittest.TestCase):
    """A project whose .clickthrough/bin has the real ct-hook.py and a stub checker."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.bin = self.root / '.clickthrough/bin'
        self.bin.mkdir(parents=True)
        (self.root / '.clickthrough/flows.yaml').write_text('version: 2\n')
        (self.root / 'app.py').write_text('print(1)\n')
        for name in ('ct-hook.py', 'ct_core.py'):
            shutil.copy2(ROOT / 'scripts' / name, self.bin / name)
        shutil.copy2(INTEGRATIONS / 'cursor/ct-cursor-hook.py', self.bin / 'ct-cursor-hook.py')
        self.marker = Path(tempfile.mkdtemp()) / 'checker-ran'  # outside the project: it must not change the fingerprint
        self.addCleanup(shutil.rmtree, self.marker.parent, True)
        self.set_checker({'errors': [], 'flows': [{'id': 'F1', 'status': 'pass'}]})

    def set_checker(self, report, code=0, sleep=0, raw=None):
        body = (f"import pathlib, sys, time\npathlib.Path({str(self.marker)!r}).write_text('x')\n"
                f"time.sleep({sleep})\nsys.stdout.write({(raw if raw is not None else json.dumps(report))!r})\nsys.exit({code})\n")
        (self.bin / 'ct-check.py').write_text(body)

    def failing(self):
        self.set_checker({'errors': [], 'flows': [{'id': 'F1', 'status': 'fail'}]}, code=1)

    def run_script(self, script, payload, **env):
        full = {k: v for k, v in os.environ.items() if k not in ('CLAUDE_PROJECT_DIR', 'CURSOR_PROJECT_DIR', 'CT_HOOK_TIMEOUT')}
        full.update(env)
        data = payload if isinstance(payload, str) else json.dumps(payload)
        out = subprocess.run([sys.executable, str(script)], input=data, cwd=self.root, text=True,
                             capture_output=True, env=full)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout), out.stderr

    def cursor(self, payload=None, raw=None, **env):
        event = {'conversation_id': 'c1', 'generation_id': 'g1', 'hook_event_name': 'stop', 'status': 'completed',
                 'loop_count': 0, 'workspace_roots': [str(self.root)]}
        event.update(payload or {})
        return self.run_script(self.bin / 'ct-cursor-hook.py', raw if raw is not None else event, **env)


class CursorAdapterTest(HookFixture):
    def test_failing_flow_becomes_a_followup_message_once(self):
        self.failing()
        answer, _ = self.cursor()
        self.assertEqual(list(answer), ['followup_message'])
        self.assertIn('F1', answer['followup_message'])
        self.assertIn('ct.py recheck', answer['followup_message'])
        self.marker.unlink()
        again, _ = self.cursor()  # same state: ct-hook.py has already said it
        self.assertEqual(again, {})
        self.assertFalse(self.marker.exists())

    def test_clear_state_allows(self):
        self.assertEqual(self.cursor()[0], {})
        self.assertTrue(self.marker.exists())

    def test_already_continuing_is_allowed_without_running_the_checker(self):
        self.failing()
        for loops in (1, 2, 5):
            self.assertEqual(self.cursor({'loop_count': loops})[0], {})
        self.assertFalse(self.marker.exists())

    def test_aborted_or_errored_runs_are_not_continued(self):
        self.failing()
        for status in ('aborted', 'error'):
            self.assertEqual(self.cursor({'status': status})[0], {})
        self.assertFalse(self.marker.exists())

    def test_missing_status_and_odd_loop_count_still_check(self):
        self.failing()
        event = {'conversation_id': 'c1', 'workspace_roots': [str(self.root)], 'loop_count': True}
        answer, _ = self.run_script(self.bin / 'ct-cursor-hook.py', event)
        self.assertIn('followup_message', answer)

    def test_malformed_input_allows(self):
        self.failing()
        for raw in ('', 'not json', '[1, 2]', '"text"', 'null', '{"workspace_roots": '):
            answer, stderr = self.cursor(raw=raw)
            self.assertEqual(answer, {}, raw)
            self.assertIn('unverified', stderr)
        self.assertFalse(self.marker.exists())

    def test_wrong_typed_fields_allow_or_check_without_crashing(self):
        self.failing()
        for roots in ('not a list', [None, 7], [], [str(self.root / 'nowhere')]):
            self.assertEqual(self.cursor({'workspace_roots': roots})[0], {}, roots)
        self.assertFalse(self.marker.exists())

    def test_project_dir_environment_is_used_when_roots_are_missing(self):
        self.failing()
        answer, _ = self.cursor({'workspace_roots': None}, CURSOR_PROJECT_DIR=str(self.root))
        self.assertIn('followup_message', answer)

    def test_second_workspace_root_with_a_registry_is_found(self):
        self.failing()
        other = self.root / 'other'
        other.mkdir()
        answer, _ = self.cursor({'workspace_roots': [str(other), str(self.root)]})
        self.assertIn('followup_message', answer)

    def test_no_registry_allows_and_writes_nothing(self):
        (self.root / '.clickthrough/flows.yaml').unlink()
        self.failing()
        self.assertEqual(self.cursor()[0], {})
        self.assertFalse(self.marker.exists())
        self.assertFalse((self.root / '.clickthrough/runs').exists())

    def test_checker_timeout_is_unverified_never_a_block_and_not_remembered(self):
        self.set_checker({}, sleep=5)
        answer, stderr = self.cursor(CT_HOOK_TIMEOUT='1')
        self.assertEqual(answer, {})
        self.assertIn('timed out', stderr)
        self.assertIn('unverified', stderr)
        self.assertFalse((self.root / '.clickthrough/runs/hook-state.json').exists())
        self.failing()  # the next stop checks again and now reports
        self.assertIn('followup_message', self.cursor()[0])

    def test_checker_garbage_is_unverified_never_a_block(self):
        self.set_checker(None, raw='not json at all')
        answer, stderr = self.cursor()
        self.assertEqual(answer, {})
        self.assertIn('unverified', stderr)

    def test_adapter_timeout_allows(self):
        adapter = load_module('ct_cursor_hook', INTEGRATIONS / 'cursor/ct-cursor-hook.py')
        stub = self.bin / 'ct-hook.py'
        stub.write_text('import time\ntime.sleep(10)\n')
        event = json.dumps({'workspace_roots': [str(self.root)], 'loop_count': 0, 'status': 'completed'})
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(adapter, 'timeout_seconds', return_value=0.5), \
                mock.patch.object(adapter, 'find_hook', return_value=stub), \
                mock.patch('sys.stdin', io.StringIO(event)), mock.patch('sys.stdout', stdout), mock.patch('sys.stderr', stderr):
            adapter.main()
        self.assertEqual(json.loads(stdout.getvalue()), {})
        self.assertIn('timed out', stderr.getvalue())

    def test_broken_or_missing_ct_hook_allows(self):
        (self.bin / 'ct-hook.py').write_text('import sys\nprint("<<<>>>")\nsys.exit(3)\n')
        answer, stderr = self.cursor()
        self.assertEqual(answer, {})
        self.assertIn('unverified', stderr)
        (self.bin / 'ct-hook.py').unlink()
        # fallback to scripts/ct-hook.py next to a pack checkout does not exist from a project's bin folder
        answer, stderr = self.cursor()
        self.assertEqual(answer, {})
        self.assertIn('not found', stderr)

    def test_ct_hook_that_blocks_without_a_reason_does_not_block(self):
        (self.bin / 'ct-hook.py').write_text('print(\'{"decision": "block"}\')\n')
        self.assertEqual(self.cursor()[0], {})

    def test_works_from_the_pack_checkout(self):
        """Run in place from integrations/cursor/: ct-hook.py is found under scripts/."""
        env = {k: v for k, v in os.environ.items() if k != 'CLAUDE_PROJECT_DIR'}
        event = {'workspace_roots': [str(self.root / 'nowhere')], 'loop_count': 0}
        out = subprocess.run([sys.executable, str(INTEGRATIONS / 'cursor/ct-cursor-hook.py')], input=json.dumps(event),
                             text=True, capture_output=True, env=env)
        self.assertEqual((out.returncode, json.loads(out.stdout)), (0, {}))


class CodexContractTest(HookFixture):
    """Codex's Stop hook uses the same contract as Claude Code's, so ct-hook.py runs unchanged."""

    def codex(self, **overrides):
        event = {'session_id': 's1', 'transcript_path': None, 'cwd': str(self.root), 'hook_event_name': 'Stop',
                 'model': 'a-model', 'turn_id': 't1', 'permission_mode': 'default',
                 'stop_hook_active': False, 'last_assistant_message': None}
        event.update(overrides)
        return self.run_script(self.bin / 'ct-hook.py', event)

    def test_failing_flow_blocks_with_a_reason_once(self):
        self.failing()
        answer, _ = self.codex()
        self.assertEqual(answer['decision'], 'block')
        self.assertIn('F1', answer['reason'])
        self.assertEqual(self.codex()[0], {})

    def test_already_continued_turn_is_allowed(self):
        self.failing()
        self.assertEqual(self.codex(stop_hook_active=True)[0], {})
        self.assertFalse(self.marker.exists())

    def test_unverified_check_gives_a_system_message_not_a_block(self):
        self.set_checker({}, sleep=5)
        full = {k: v for k, v in os.environ.items() if k != 'CLAUDE_PROJECT_DIR'}
        full['CT_HOOK_TIMEOUT'] = '1'
        event = {'cwd': str(self.root), 'hook_event_name': 'Stop', 'stop_hook_active': False}
        out = subprocess.run([sys.executable, str(self.bin / 'ct-hook.py')], input=json.dumps(event), cwd=self.root,
                             text=True, capture_output=True, env=full)
        answer = json.loads(out.stdout)
        self.assertEqual(list(answer), ['systemMessage'])
        self.assertIn('unverified', answer['systemMessage'])

    def test_registry_is_found_from_cwd_without_claude_variables(self):
        self.failing()
        sub = self.root / 'src'
        sub.mkdir()
        self.assertEqual(self.codex(cwd=str(sub))[0]['decision'], 'block')


class OptInTest(unittest.TestCase):
    def test_installer_does_not_enable_any_integration(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = subprocess.run(['bash', str(ROOT / 'install.sh'), 'both', tmp], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            names = {str(p.relative_to(tmp)) for p in Path(tmp).rglob('*')}
            self.assertFalse([n for n in names if n.startswith(('.cursor', '.codex'))], names)
            self.assertFalse([n for n in names if 'ct-cursor-hook' in n or n.endswith('.mdc')], names)
            self.assertFalse((Path(tmp) / '.claude/settings.json').exists())


if __name__ == '__main__':
    unittest.main()
