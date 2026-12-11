"""Exercise the Stop hook against a temporary project: it must report, not trap."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import CATEGORIES, identity


class HookTest(unittest.TestCase):
    def call(self, root, *args, env=None):
        return subprocess.run(list(args), cwd=root, text=True, capture_output=True, env=env)

    def install(self, root):
        return self.call(root, 'bash', str(ROOT / 'install.sh'), 'both', str(root))

    def ready_project(self, root):
        """Install, register one flow, run it and reach READY (same pattern as test_ct_lifecycle)."""
        tmp = str(root)
        self.assertEqual(self.install(root).returncode, 0)
        ct = root / '.clickthrough'
        tests = root / 'clickthrough-tests'
        (tests / 'F1.py').write_text("import json, os\nfrom pathlib import Path\nvalue=Path('value.txt').read_text()\nPath(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected':'saved value is correct','observed':value,'passed':value=='correct','case_ids':['S1-C1','G1-C1']}]))\n")
        (root / 'value.txt').write_text('correct')
        registry = {'version': 2, 'product': {'purpose': 'Read a saved value', 'intent_sources': ['value.txt']},
            'run': {'boot': 'none', 'base_url': 'local-files'}, 'personas': [{'id': 'P1'}],
            'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
            'surfaces': [{'id': 'S1', 'type': 'cli', 'source': 'both', 'location': 'read-value', 'cases': '.clickthrough/cases/S1.yaml'}],
            'goals': [{'id': 'G1', 'cases': '.clickthrough/cases/G1.yaml'}],
            'flows': [{'id': 'F1', 'goal': 'G1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal', 'status': 'untested', 'start': 'shell', 'surfaces': ['S1'], 'steps': [{'do': 'read saved value', 'see': 'correct'}], 'test_file': 'clickthrough-tests/F1.py'}]}
        (ct / 'cases').mkdir()
        for eid in ('S1', 'G1'):
            (ct / 'cases' / (eid + '.yaml')).write_text(yaml.safe_dump({'id': eid, 'cases': [{'id': eid + '-C1', 'flow': 'F1', 'expectation': 'saved value is correct', 'source': 'value.txt'}]}))
        (ct / 'coverage.yaml').write_text(yaml.safe_dump({'checks': [{'id': c, 'category': c, 'status': 'not_applicable', 'reason': 'fixture only tests a local read'} for c in CATEGORIES]}))
        source = identity(root)
        registry['inventory_review'] = {**source, 'reviewer': 'fixture reviewer', 'notes': 'one CLI command, all inputs reviewed'}
        (ct / 'inventory.json').write_text(json.dumps({**source, 'items': [{'kind': 'cli', 'what': 'read-value', 'where': 'clickthrough-tests/F1.py:1'}]}))
        (ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
        # READY needs a person's approval of P0 expectations and the plan (docs/approved-rules.md).
        for what in (['cases', '--all'], ['plan']):
            out = self.call(root, sys.executable, str(ROOT / 'scripts/ct-approve.py'), *what, '--by', 'fixture approver')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        out = self.call(root, 'bash', str(ct / 'bin/new-run.sh'), '--project', tmp, '--mode', 'continue')
        self.assertEqual(out.returncode, 0, out.stderr)
        run_id = Path(out.stdout.strip()).name
        out = self.call(root, sys.executable, str(ct / 'bin/ct.py'), 'run', '--flow', 'F1', '--run-id', run_id, '--target', 'local', '--environment', 'local fixture v1', '--update', '--', sys.executable, 'clickthrough-tests/F1.py')
        self.assertEqual(out.returncode, 0, out.stderr)
        out = self.call(root, sys.executable, str(ct / 'bin/ct-check.py'), '--json', '--require-ready')
        self.assertEqual(json.loads(out.stdout)['verdict'], 'READY', out.stdout)
        # Use the pack's current script, whatever the installer copied.
        shutil.copy2(ROOT / 'scripts/ct-hook.py', ct / 'bin/ct-hook.py')
        return ct

    def hook(self, root, event=None, **env):
        payload = {'session_id': 's1', 'cwd': str(root), 'hook_event_name': 'Stop', 'stop_hook_active': False}
        payload.update(event or {})
        full = {k: v for k, v in os.environ.items() if k != 'CLAUDE_PROJECT_DIR'}
        full.update(env)
        out = subprocess.run([sys.executable, str(root / '.clickthrough/bin/ct-hook.py')], cwd=root, text=True,
                             capture_output=True, env=full, input=json.dumps(payload))
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_no_registry_allows_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'app.py').write_text('print(1)\n')
            (root / '.clickthrough/bin').mkdir(parents=True)
            shutil.copy2(ROOT / 'scripts/ct-hook.py', root / '.clickthrough/bin/ct-hook.py')
            shutil.copy2(ROOT / 'scripts/ct_core.py', root / '.clickthrough/bin/ct_core.py')
            self.assertEqual(self.hook(root), {})
            self.assertFalse((root / '.clickthrough/runs').exists())

    def test_unchanged_product_is_allowed_without_running_the_checker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct = self.ready_project(root)
            self.assertEqual(self.hook(root), {})  # first call records READY as the baseline
            # Break the checker: were it run, the answer would say "unverified".
            (ct / 'bin/ct-check.py').write_text('raise SystemExit(5)\n')
            self.assertEqual(self.hook(root), {})

    def test_changed_product_with_stale_evidence_blocks_once_naming_the_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct = self.ready_project(root)
            self.assertEqual(self.hook(root), {})
            registry = (ct / 'flows.yaml').read_text()
            (root / 'value.txt').write_text('broken')
            result = self.hook(root)
            self.assertEqual(result['decision'], 'block')
            self.assertIn('F1', result['reason'])
            self.assertIn('stale', result['reason'])
            self.assertIn('python3 .clickthrough/bin/ct-parallel.py --needs-run --new-run --gate', result['reason'])
            self.assertNotIn('re-run each listed flow', result['reason'])
            self.assertEqual(self.hook(root), {})  # same fingerprint: never block twice
            self.assertEqual((ct / 'flows.yaml').read_text(), registry)  # the hook only reads
            (root / 'value.txt').write_text('broken again')
            self.assertEqual(self.hook(root)['decision'], 'block')  # a new change is checked again

    def test_a_changed_shared_helper_is_checked_again(self):
        # Receipts bind the shared helpers (test_support_sha256); the state key must change with them.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.ready_project(root)
            self.assertEqual(self.hook(root), {})
            (root / 'clickthrough-tests' / 'helper.py').write_text('X = 2\n')
            result = self.hook(root)
            self.assertEqual(result.get('decision'), 'block', result)
            self.assertIn('F1', result['reason'])

    def test_stop_hook_active_allows_even_when_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.ready_project(root)
            self.assertEqual(self.hook(root), {})
            (root / 'value.txt').write_text('broken')
            self.assertEqual(self.hook(root, {'stop_hook_active': True}), {})
            self.assertEqual(self.hook(root)['decision'], 'block')  # the flag did not consume the block

    def test_a_test_waiting_for_a_persons_approval_blocks_once_and_asks_for_it(self):
        # The gate holds a changed test (or a file it imports) of a flow that failed; nothing is stale or failing.
        held = {'version': 1, 'verdict': 'CANNOT TELL (files a test imports changed since its flow failed, not approved '
                'by a person: F1 clickthrough-tests/F1.py imports testutils/checks.py)', 'errors': [], 'flows': [
                    {'id': 'F1', 'status': 'pass'}], 'regression_tests_changed': [
                    {'bug': None, 'flow': 'F1', 'test_file': 'clickthrough-tests/F1.py', 'status': 'imports_changed',
                     'approved_by': None, 'approved_on': None, 'imports_changed_files': ['testutils/checks.py']}]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct = self.ready_project(root)
            (ct / 'bin/ct-check.py').write_text(f'import json, sys\nprint(json.dumps({held!r}))\nsys.exit(2)\n')
            (root / 'value.txt').write_text('correct\n')  # a new state, so the hook checks again
            result = self.hook(root)
            self.assertEqual(result.get('decision'), 'block', result)
            self.assertIn('F1 clickthrough-tests/F1.py imports testutils/checks.py', result['reason'])
            self.assertIn('ct-approve.py test FLOW --by', result['reason'])
            self.assertIn('do not approve it yourself', result['reason'])
            self.assertEqual(self.hook(root), {})  # once per state
            held['regression_tests_changed'][0].update(approved_by='Dana Lee', approved_on='2026-01-03')
            (ct / 'bin/ct-check.py').write_text(f'import json, sys\nprint(json.dumps({held!r}))\n')
            (root / 'value.txt').write_text('correct')
            self.assertNotIn('decision', self.hook(root))

    def test_passes_the_gate_does_not_count_block_once_and_say_why(self):
        # Nothing stale or failing, but the gate answers CANNOT TELL: a suite-command pass, and a pass from a
        # command that is not bound to its test file (python3 -I here).
        report = {'version': 1, 'verdict': 'CANNOT TELL (...)', 'errors': [], 'flows': [
            {'id': 'F1', 'status': 'pass'}, {'id': 'F2', 'status': 'pass'}], 'regression_tests_changed': [],
            'suite_command_passes': ['F1'], 'command_not_running_test_file': {'F2': ['python3', '-I', 'clickthrough-tests/F2.py']}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct = self.ready_project(root)
            (ct / 'bin/ct-check.py').write_text(f'import json, sys\nprint(json.dumps({report!r}))\n')
            (root / 'value.txt').write_text('correct\n')  # a new state, so the hook checks again
            result = self.hook(root)
            self.assertEqual(result.get('decision'), 'block', result)
            self.assertIn('suite command: F1', result['reason'])
            self.assertIn('not bound to the flow\'s test file: F2', result['reason'])
            # The reason may be the test file's first line, the test file, the files it names or the Python running
            # Clickthrough rather than the command: the hook points to what the gate says and names every one of them.
            self.assertIn("change what it says to change (the command, the test file's first line, the test file, "
                          "the files it names, or the Python running Clickthrough) and rerun them", result['reason'])
            self.assertIn('--accept-suite-command', result['reason'])
            self.assertEqual(self.hook(root), {})  # once per state
            # A pass left unbound by an inherited variable: the command is fine, the variable is to be unset.
            report['command_not_running_test_file']['F3'] = ['python3', 'clickthrough-tests/F3.py']
            report['environment_unbound'] = {'F3': 'the environment ct.py run was started in sets PYTHONSTARTUP, '
                                                   'which can load other code before the test'}
            (ct / 'bin/ct-check.py').write_text(f'import json, sys\nprint(json.dumps({report!r}))\n')
            (root / 'value.txt').write_text('correct\n\n')
            result = self.hook(root)
            self.assertEqual(result.get('decision'), 'block', result)
            self.assertIn('not bound to the flow\'s test file: F2 (', result['reason'])
            self.assertIn('passes run in an environment that sets a variable that can load other code before the '
                          'test: F3 (run `', result['reason'])
            self.assertIn('rerun them with the variables it names unset', result['reason'])
            for key, value in (('suite_command_passes', []), ('command_not_running_test_file', {})):
                report[key] = value
            (ct / 'bin/ct-check.py').write_text(f'import json, sys\nprint(json.dumps({report!r}))\n')
            (root / 'value.txt').write_text('correct')
            self.assertNotIn('decision', self.hook(root))

    def test_checker_timeout_allows_and_says_unverified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct = self.ready_project(root)
            (ct / 'bin/ct-check.py').write_text('import time\ntime.sleep(60)\n')
            (root / 'value.txt').write_text('changed')
            result = self.hook(root, CT_HOOK_TIMEOUT='1')
            self.assertNotIn('decision', result)
            self.assertIn('unverified', result['systemMessage'])
            self.assertIn('timed out', result['systemMessage'])

    def test_checker_crash_or_garbage_allows_and_says_unverified(self):
        for body in ('raise SystemExit(5)\n', 'print("not json")\n'):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ct = self.ready_project(root)
                (ct / 'bin/ct-check.py').write_text(body)
                (root / 'value.txt').write_text('changed')
                result = self.hook(root)
                self.assertNotIn('decision', result)
                self.assertIn('unverified', result['systemMessage'])

    def test_a_slow_runner_does_not_turn_a_stale_flow_into_an_allow(self):
        # ct.py resume can take longer than the hook's limit on a large registry; the hook
        # must not depend on it (it once timed out and allowed the stop).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct = self.ready_project(root)
            self.assertEqual(self.hook(root), {})
            (ct / 'bin/ct.py').write_text('import time\ntime.sleep(60)\n')
            (root / 'value.txt').write_text('broken')
            result = self.hook(root, CT_HOOK_TIMEOUT='20')
            self.assertEqual(result.get('decision'), 'block', result)
            self.assertIn('F1', result['reason'])

    def test_an_installed_runner_without_stale_flows_still_blocks(self):
        # A tree on an older pack: its ct.py resume prints no stale_flows. The hook still sees
        # the stale flow (the checker's own report) and, once recorded fail, the failing one.
        old_resume = "import json\nprint(json.dumps({'errors': [], 'flows': [], 'next_flows': []}))\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct = self.ready_project(root)
            self.assertEqual(self.hook(root), {})
            (ct / 'bin/ct.py').write_text(old_resume)
            (root / 'value.txt').write_text('broken')
            result = self.hook(root)
            self.assertEqual(result.get('decision'), 'block', result)
            self.assertIn('stale evidence', result['reason'])
            self.assertIn('F1', result['reason'])
            registry = yaml.safe_load((ct / 'flows.yaml').read_text())
            registry['flows'][0].update(status='fail', failure_class='PRODUCT_BUG', finding='value is wrong')
            (ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
            result = self.hook(root)
            self.assertEqual(result.get('decision'), 'block', result)
            self.assertIn('failing: F1', result['reason'])

    def test_a_pass_whose_receipt_is_gone_blocks_as_stale(self):
        # Not one of the three error phrases: found by the gate's receipt test, as ct.py resume does.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct = self.ready_project(root)
            self.assertEqual(self.hook(root), {})
            receipt = yaml.safe_load((ct / 'flows.yaml').read_text())['flows'][0]['last_run']['result']
            (root / receipt).unlink()
            result = self.hook(root)
            self.assertEqual(result.get('decision'), 'block', result)
            self.assertIn('stale evidence', result['reason'])
            self.assertIn('F1', result['reason'])

    def test_failing_flow_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct = self.ready_project(root)
            self.assertEqual(self.hook(root), {})
            (ct / 'bin/ct-check.py').write_text("import json\nprint(json.dumps({'version': 1, 'verdict': 'NOT READY', 'errors': [], 'flows': [{'id': 'F9', 'status': 'fail'}]}))\n")
            (root / 'value.txt').write_text('changed')
            result = self.hook(root)
            self.assertEqual(result['decision'], 'block')
            self.assertIn('failing: F9', result['reason'])

    def test_invalid_stdin_and_nested_cwd_are_handled(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.ready_project(root)
            (root / 'sub').mkdir()
            self.assertEqual(self.hook(root, {'cwd': str(root / 'sub')}), {})
            out = subprocess.run([sys.executable, str(root / '.clickthrough/bin/ct-hook.py')], cwd=root, text=True,
                                 capture_output=True, input='not json', env={k: v for k, v in os.environ.items() if k != 'CLAUDE_PROJECT_DIR'})
            self.assertEqual((out.returncode, json.loads(out.stdout)), (0, {}))

    def test_example_configuration_is_valid_stop_hook_json(self):
        config = json.loads((ROOT / 'hooks/claude-code-stop-hook.example.json').read_text())
        hook = config['hooks']['Stop'][0]['hooks'][0]
        self.assertEqual(hook['type'], 'command')
        self.assertIn('.clickthrough/bin/ct-hook.py', hook['command'])

    def run_example(self, project_dir, cwd, payload, example='claude-code-stop-hook.example.json', event='Stop'):
        """Run an example hook entry the way Claude Code does: exec form with args, else through a shell.

        Exec form: `command` is spawned directly with `args`, ${CLAUDE_PROJECT_DIR} substituted as plain text
        (hooks reference, command hook fields). `python3` on PATH is this test's interpreter, which has PyYAML."""
        hook = json.loads((ROOT / 'hooks' / example).read_text())['hooks'][event][0]['hooks'][0]
        bindir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, bindir)
        (bindir / 'python3').write_text('#!/bin/sh\nexec %s "$@"\n' % shlex.quote(sys.executable))
        (bindir / 'python3').chmod(0o755)
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(project_dir), PATH=str(bindir) + os.pathsep + os.environ['PATH'])
        if 'args' in hook:
            command = [hook['command']] + [a.replace('${CLAUDE_PROJECT_DIR}', str(project_dir)) for a in hook['args']]
        else:
            command = ['sh', '-c', hook['command']]
        return subprocess.run(command, cwd=cwd, text=True, capture_output=True, env=env, input=json.dumps(payload))

    def test_example_fails_open_when_the_script_is_missing(self):
        # Exit 2 from a Stop hook means "block" to Claude Code, which feeds stderr to the agent; a
        # missing script must say "cannot tell" and let the agent stop instead.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = self.run_example(root, root, {'cwd': tmp, 'hook_event_name': 'Stop', 'stop_hook_active': False})
            self.assertEqual(out.returncode, 0, out.stderr)
            result = json.loads(out.stdout)
            self.assertNotIn('decision', result)
            self.assertIn('cannot tell', result['systemMessage'])
            self.assertIn('Not blocked', result['systemMessage'])

    def test_example_passes_a_real_block_through(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.ready_project(root)
            (root / 'value.txt').write_text('changed')
            out = self.run_example(root, root, {'cwd': tmp, 'hook_event_name': 'Stop', 'stop_hook_active': False})
            self.assertEqual(out.returncode, 0, out.stderr)
            result = json.loads(out.stdout)
            self.assertEqual(result.get('decision'), 'block', out.stdout + out.stderr)
            self.assertIn('F1', result['reason'])

    def test_session_start_example_names_stale_flows_and_the_resume_command(self):
        # Item 1: run the SessionStart entry exactly as configured, after a source change in a READY project.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct = self.ready_project(root)
            registry = (ct / 'flows.yaml').read_text()
            (root / 'value.txt').write_text('changed')
            group = json.loads((ROOT / 'hooks/claude-code-session-start-hook.example.json').read_text())['hooks']['SessionStart'][0]
            for source in ('startup', 'resume', 'compact'):
                with self.subTest(source=source):
                    self.assertRegex(source, '^(?:%s)$' % group['matcher'])
                    out = self.run_example(root, root, {'session_id': 's1', 'cwd': tmp, 'hook_event_name': 'SessionStart',
                                                        'source': source},
                                           example='claude-code-session-start-hook.example.json', event='SessionStart')
                    self.assertEqual(out.returncode, 0, out.stderr)
                    output = json.loads(out.stdout)['hookSpecificOutput']
                    self.assertEqual(output['hookEventName'], 'SessionStart')
                    text = output['additionalContext']
                    for needle in ('audit is in progress', '1 stale', 'F1', '`python3 .clickthrough/bin/ct.py resume`'):
                        self.assertIn(needle, text)
            self.assertEqual((ct / 'flows.yaml').read_text(), registry)  # SessionStart only reads
            self.assertFalse((ct / 'runs/hook-state.json').exists())
            # The named command agrees: resume lists the same flow as stale and next.
            out = self.call(root, sys.executable, str(ct / 'bin/ct.py'), 'resume')
            self.assertEqual(out.returncode, 0, out.stderr)
            summary = json.loads(out.stdout)
            self.assertEqual((summary['stale_flows'], summary['next_flows']), (['F1'], ['F1']))

    def test_session_start_example_is_silent_when_the_script_is_missing(self):
        # SessionStart cannot block; a missing script must not add context or fail the session.
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_example(Path(tmp), Path(tmp), {'cwd': tmp, 'hook_event_name': 'SessionStart', 'source': 'startup'},
                                   example='claude-code-session-start-hook.example.json', event='SessionStart')
            self.assertEqual(out.stdout, '')

    def test_example_configuration_is_valid_session_start_hook_json(self):
        config = json.loads((ROOT / 'hooks/claude-code-session-start-hook.example.json').read_text())
        group = config['hooks']['SessionStart'][0]
        self.assertEqual(group['matcher'], 'startup|resume|compact')
        hook = group['hooks'][0]
        self.assertEqual(hook['type'], 'command')
        self.assertTrue(hook['args'][0].endswith('.clickthrough/bin/ct-hook.py'))


def stub_checker(errors=(), flows=()):
    """A checker script that prints a fixed report, so the test can tell which copy ran."""
    report = {'version': 1, 'verdict': 'NOT READY', 'errors': list(errors), 'flows': list(flows)}
    return 'import json\nprint(json.dumps(%r))\nraise SystemExit(1)\n' % report


class HookWorktreeTest(unittest.TestCase):
    """CLAUDE_PROJECT_DIR keeps naming the original checkout in a worktree; the event cwd follows Claude."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def project(self, name, checker=None):
        root = self.base / name
        (root / '.clickthrough/bin').mkdir(parents=True)
        (root / 'app.py').write_text('print(1)\n')
        flow = {'id': 'F' + name, 'status': 'pass'}
        (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump({'version': 2, 'flows': [flow]}))
        shutil.copy2(ROOT / 'scripts/ct_core.py', root / '.clickthrough/bin/ct_core.py')
        if checker is not None:
            (root / '.clickthrough/bin/ct-check.py').write_text(checker)
        return root

    def hook(self, script_root, cwd, project_dir=None):
        """Run script_root's installed hook, as settings.json does with ${CLAUDE_PROJECT_DIR}."""
        shutil.copy2(ROOT / 'scripts/ct-hook.py', script_root / '.clickthrough/bin/ct-hook.py')
        payload = {'session_id': 's1', 'cwd': str(cwd), 'hook_event_name': 'Stop', 'stop_hook_active': False}
        env = {k: v for k, v in os.environ.items() if k != 'CLAUDE_PROJECT_DIR'}
        if project_dir is not None:
            env['CLAUDE_PROJECT_DIR'] = str(project_dir)
        out = subprocess.run([sys.executable, str(script_root / '.clickthrough/bin/ct-hook.py')], cwd=script_root,
                             text=True, capture_output=True, env=env, input=json.dumps(payload))
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_event_cwd_beats_claude_project_dir(self):
        a = self.project('A', stub_checker())  # the original checkout: clean
        b = self.project('B', stub_checker(errors=['FB: stale result; product content changed']))  # the worktree
        result = self.hook(a, cwd=b, project_dir=a)
        self.assertEqual(result.get('decision'), 'block', result)
        self.assertIn('FB', result['reason'])
        self.assertNotIn('FA', result['reason'])
        self.assertTrue((b / '.clickthrough/runs/hook-state.json').is_file())
        self.assertFalse((a / '.clickthrough/runs').exists())  # nothing written in the other tree

    def test_cwd_inside_the_worktree_finds_its_registry(self):
        a = self.project('A', stub_checker())
        b = self.project('B', stub_checker(errors=['FB: stale result; product content changed']))
        (b / 'src').mkdir()
        self.assertEqual(self.hook(a, cwd=b / 'src', project_dir=a).get('decision'), 'block')
        self.assertFalse((a / '.clickthrough/runs').exists())

    def test_cwd_outside_any_project_falls_back_to_claude_project_dir(self):
        a = self.project('A', stub_checker(errors=['FA: stale result; product content changed']))
        elsewhere = self.base / 'elsewhere'
        elsewhere.mkdir()
        result = self.hook(a, cwd=elsewhere, project_dir=a)
        self.assertEqual(result.get('decision'), 'block', result)
        self.assertIn('FA', result['reason'])
        self.assertTrue((a / '.clickthrough/runs/hook-state.json').is_file())

    def test_resolved_projects_installed_checker_is_the_one_that_runs(self):
        a = self.project('A', stub_checker())  # holds the hook script and says "clean"
        b = self.project('B', stub_checker(flows=[{'id': 'FB', 'status': 'fail'}]))
        result = self.hook(a, cwd=b)
        self.assertEqual(result.get('decision'), 'block', result)
        self.assertIn('failing: FB', result['reason'])

    def test_project_without_an_installed_checker_uses_the_one_next_to_the_hook(self):
        a = self.project('A', stub_checker(flows=[{'id': 'FX', 'status': 'fail'}]))
        b = self.project('B')  # no .clickthrough/bin/ct-check.py
        result = self.hook(a, cwd=b)
        self.assertEqual(result.get('decision'), 'block', result)
        self.assertIn('failing: FX', result['reason'])

    def git(self, cwd, *args):
        env = {**os.environ, 'GIT_AUTHOR_NAME': 'Test Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.com',
               'GIT_COMMITTER_NAME': 'Test Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.com'}
        out = subprocess.run(['git', '-c', 'commit.gpgsign=false', *args], cwd=cwd, text=True, capture_output=True, env=env)
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_nested_worktree_without_a_registry_does_not_resolve_to_the_main_checkout(self):
        a = self.project('A', stub_checker(errors=['FA: stale result; product content changed']))
        self.git(a, 'init', '-q')
        self.git(a, 'add', 'app.py')
        self.git(a, 'commit', '-q', '-m', 'init')  # the registry stays untracked, so a worktree lacks it
        worktree = a / '.claude/worktrees/w1'
        self.git(a, 'worktree', 'add', '-q', str(worktree))
        self.assertFalse((worktree / '.clickthrough/flows.yaml').exists())
        self.assertEqual(self.hook(a, cwd=worktree, project_dir=a), {})  # not the main checkout's stale FA
        self.assertEqual(self.hook(a, cwd=worktree / 'sub-that-does-not-exist', project_dir=a), {})
        self.assertFalse((a / '.clickthrough/runs').exists())
        self.assertFalse((worktree / '.clickthrough/runs').exists())
        self.assertEqual(self.hook(a, cwd=a, project_dir=a).get('decision'), 'block')  # the main checkout itself is checked

    def commit_all(self, repo):
        self.git(repo, 'init', '-q')
        self.git(repo, 'add', '-A')
        self.git(repo, 'commit', '-q', '-m', 'init')

    def test_nested_separate_repository_resolves_to_the_enclosing_project(self):
        for project_is_git in (True, False):
            with self.subTest(project_is_git=project_is_git):
                a = self.project('A' if project_is_git else 'N', stub_checker(errors=['FA: stale result; product content changed']))
                if project_is_git:
                    self.commit_all(a)
                lib = a / 'vendor/lib'
                (lib / 'src').mkdir(parents=True)
                (lib / 'src/lib.py').write_text('x = 1\n')
                self.commit_all(lib)
                result = self.hook(a, cwd=lib / 'src', project_dir=self.base)
                self.assertEqual(result.get('decision'), 'block', result)
                self.assertTrue((a / '.clickthrough/runs/hook-state.json').is_file())

    def test_submodule_resolves_to_the_enclosing_project(self):
        upstream = self.base / 'upstream'
        upstream.mkdir()
        (upstream / 'lib.py').write_text('x = 1\n')
        self.commit_all(upstream)
        a = self.project('A', stub_checker(errors=['FA: stale result; product content changed']))
        self.commit_all(a)
        self.git(a, '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', str(upstream), 'vendor/lib')
        self.assertTrue((a / 'vendor/lib/.git').is_file())  # a gitfile, like a linked worktree's
        result = self.hook(a, cwd=a / 'vendor/lib', project_dir=self.base)
        self.assertEqual(result.get('decision'), 'block', result)
        self.assertIn('FA', result['reason'])


class HookSessionStartTest(unittest.TestCase):
    """SessionStart adds a short resume note, or `{}`; it never blocks, fails or writes."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def project(self, checker, registry=True):
        root = self.root
        (root / '.clickthrough/bin').mkdir(parents=True)
        (root / 'app.py').write_text('print(1)\n')
        if registry:
            (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump({'version': 2, 'flows': [{'id': 'F1', 'status': 'untested'}]}))
        shutil.copy2(ROOT / 'scripts/ct-hook.py', root / '.clickthrough/bin/ct-hook.py')
        shutil.copy2(ROOT / 'scripts/ct_core.py', root / '.clickthrough/bin/ct_core.py')
        (root / '.clickthrough/bin/ct-check.py').write_text(checker)
        (root / '.clickthrough/bin/ct.py').write_text('print("stub")\n')
        return root

    def hook(self, **env):
        payload = {'session_id': 's1', 'cwd': str(self.root), 'hook_event_name': 'SessionStart', 'source': 'startup'}
        full = {k: v for k, v in os.environ.items() if k != 'CLAUDE_PROJECT_DIR'}
        full.update(env)
        out = subprocess.run([sys.executable, str(self.root / '.clickthrough/bin/ct-hook.py')], cwd=self.root, text=True,
                             capture_output=True, env=full, input=json.dumps(payload))
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def audit(self):
        return stub_checker(errors=['F3: stale result; product content changed'],
                            flows=[{'id': 'F1', 'status': 'untested'}, {'id': 'F2', 'status': 'untested'},
                                   {'id': 'F3', 'status': 'pass'}])

    def test_reports_counts_ids_and_resume_command(self):
        self.project(self.audit())
        result = self.hook()
        output = result['hookSpecificOutput']
        self.assertEqual(output['hookEventName'], 'SessionStart')
        text = output['additionalContext']
        for needle in ('audit is in progress', 'F1', 'F2', 'F3', '2 untested', '1 stale', '0 failing',
                       'python3 .clickthrough/bin/ct.py resume'):
            self.assertIn(needle, text)
        self.assertLessEqual(len(text), 1500)

    def test_without_an_installed_runner_the_command_points_next_to_the_hook(self):
        root = self.project(self.audit())
        (root / '.clickthrough/bin/ct.py').unlink()
        text = self.hook()['hookSpecificOutput']['additionalContext']
        self.assertIn(str(Path(self.root / '.clickthrough/bin').resolve() / 'ct.py') + ' resume', text)

    def test_next_notes_are_mentioned_only_when_the_file_exists(self):
        root = self.project(self.audit())
        self.assertNotIn('next.md', self.hook()['hookSpecificOutput']['additionalContext'])
        (root / '.clickthrough/next.md').write_text('pick up at F2\n')
        text = self.hook()['hookSpecificOutput']['additionalContext']
        self.assertIn('.clickthrough/next.md', text)
        self.assertIn('last session', text)

    def test_no_registry_or_nothing_to_do_prints_empty_object(self):
        self.project(self.audit(), registry=False)
        self.assertEqual(self.hook(), {})
        (self.root / '.clickthrough/bin/ct-check.py').write_text(stub_checker(flows=[{'id': 'F1', 'status': 'pass'}]))
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump({'version': 2, 'flows': [{'id': 'F1', 'status': 'pass'}]}))
        self.assertEqual(self.hook(), {})

    def test_checker_crash_garbage_and_timeout_print_empty_object(self):
        root = self.project('raise SystemExit(5)\n')
        checker = root / '.clickthrough/bin/ct-check.py'
        for body, env in (('raise SystemExit(5)\n', {}), ('print("not json")\n', {}),
                          ('import time\ntime.sleep(60)\n', {'CT_HOOK_TIMEOUT': '1'})):
            with self.subTest(body=body):
                checker.write_text(body)
                self.assertEqual(self.hook(**env), {})

    def test_writes_nothing(self):
        self.project(self.audit())
        self.assertIn('hookSpecificOutput', self.hook())
        self.assertFalse((self.root / '.clickthrough/runs').exists())

    def test_many_flows_stay_within_the_cap_and_list_five_ids(self):
        flows = [{'id': f'FLOW-{n:03d}-' + 'x' * 80, 'status': 'untested'} for n in range(300)]
        self.project(stub_checker(flows=flows))
        text = self.hook()['hookSpecificOutput']['additionalContext']
        self.assertLessEqual(len(text), 1500)
        self.assertIn('300 untested', text)
        self.assertEqual(text.count('FLOW-'), 5)
        self.assertNotIn('x' * 41, text)  # each id is cut to 40 characters


FAKE_CHECKER = '''import json, os
from pathlib import Path
here = Path(__file__).resolve().parent
with open(here / 'calls.log', 'a') as log:
    log.write('call\\n')
report = here / 'report.json'
if not report.is_file():
    raise SystemExit(5)
print(report.read_text())
raise SystemExit(1)
'''


class HookStateTest(unittest.TestCase):
    """The hook's cache, with a scripted checker so no READY fixture is needed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name)
        self.bin = root / '.clickthrough/bin'
        self.bin.mkdir(parents=True)
        (root / 'clickthrough-tests').mkdir()
        (root / 'clickthrough-tests/F1.py').write_text('print("test v1")\n')
        (root / 'app.py').write_text('print(1)\n')
        self.registry({'status': 'pass'})
        shutil.copy2(ROOT / 'scripts/ct-hook.py', self.bin / 'ct-hook.py')
        shutil.copy2(ROOT / 'scripts/ct_core.py', self.bin / 'ct_core.py')
        (self.bin / 'ct-check.py').write_text(FAKE_CHECKER)

    def registry(self, flow):
        flow = {'id': 'F1', 'test_file': 'clickthrough-tests/F1.py', **flow}
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump({'version': 2, 'flows': [flow]}))

    def report(self, errors=(), flows=()):
        (self.bin / 'report.json').write_text(json.dumps({'version': 1, 'verdict': 'NOT READY',
                                                          'errors': list(errors), 'flows': list(flows)}))

    def calls(self):
        log = self.bin / 'calls.log'
        return len(log.read_text().splitlines()) if log.is_file() else 0

    def hook(self, **event):
        payload = {'session_id': 's1', 'cwd': str(self.root), 'hook_event_name': 'Stop', 'stop_hook_active': False, **event}
        env = {k: v for k, v in os.environ.items() if k != 'CLAUDE_PROJECT_DIR'}
        out = subprocess.run([sys.executable, str(self.bin / 'ct-hook.py')], cwd=self.root, text=True,
                             capture_output=True, env=env, input=json.dumps(payload))
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_editing_a_flow_test_file_is_checked_and_reported_stale(self):
        self.report()
        self.assertEqual(self.hook(), {})
        self.assertEqual(self.calls(), 1)
        # clickthrough-tests/ is outside the product fingerprint, but the checker reads it.
        (self.root / 'clickthrough-tests/F1.py').write_text('print("test v2")\n')
        self.report(errors=['F1: test changed since execution'])
        result = self.hook()
        self.assertEqual(self.calls(), 2)
        self.assertEqual(result.get('decision'), 'block', result)
        self.assertIn('F1', result['reason'])
        self.assertIn('stale', result['reason'])

    def test_flow_that_fails_on_rerun_blocks_once(self):
        self.report()
        self.assertEqual(self.hook(), {})
        (self.root / 'app.py').write_text('print(2)\n')
        self.report(errors=['F1: stale result; product content changed'])
        self.assertEqual(self.hook()['decision'], 'block')
        # The agent re-runs F1 inside the continuation; it fails and the registry records it.
        self.registry({'status': 'fail'})
        self.report(flows=[{'id': 'F1', 'status': 'fail'}])
        self.assertEqual(self.hook(stop_hook_active=True), {})  # loop guard
        result = self.hook()  # next turn: a new state, so it is checked
        self.assertEqual(result.get('decision'), 'block', result)
        self.assertIn('failing: F1', result['reason'])
        self.assertEqual(self.hook(), {})  # same state: never twice

    def test_unverified_outcome_is_not_cached(self):
        self.report()
        self.assertEqual(self.hook(), {})
        (self.root / 'app.py').write_text('print(2)\n')
        (self.bin / 'report.json').unlink()  # the checker now crashes
        for expected_calls in (2, 3):
            result = self.hook()
            self.assertNotIn('decision', result)
            self.assertIn('unverified', result['systemMessage'])
            self.assertEqual(self.calls(), expected_calls)
        self.report(flows=[{'id': 'F1', 'status': 'fail'}])  # checker works again: the failure surfaces
        self.assertEqual(self.hook().get('decision'), 'block')



class StaleTextTest(unittest.TestCase):
    """The checker's error text alone marks a flow stale, for every message a changed test or helper prints."""

    def test_each_changed_since_execution_message_is_stale(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('ct_hook', ROOT / 'scripts' / 'ct-hook.py')
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        report = {'errors': ['F1: stale result', 'F2: flow expectations changed since execution',
                             'F3: test changed since execution', 'F4: test helpers changed since execution',
                             'F5: stubs changed since execution', 'F6: something else']}
        with tempfile.TemporaryDirectory() as tmp:   # no registry: only the error text decides
            self.assertEqual(hook.stale_ids(Path(tmp), ROOT / 'scripts', report), ['F1', 'F2', 'F3', 'F4', 'F5'])


if __name__ == '__main__':
    unittest.main()
