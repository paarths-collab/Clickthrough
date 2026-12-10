"""The runner adapter, the cohort runner and the contamination audit agree, end to end, at zero cost.

A cohort of three runs per condition goes through run-cohort.py and the real adapter
(experiment/runners/claude-code.py) with the fake `claude` first on PATH. audit-run.py must find
every run clean and the cohort comparable from the run folders alone; one forbidden action added to
one run's copied session log must make that run contaminated. Every run is stored in, and read back
from, the fake Langfuse of tests/langfuse_fake.py. No model is called.
"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from langfuse_fake import FakeLangfuse  # noqa: E402
RUNNERS = ROOT / 'experiment' / 'runners'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


COHORT = load('run_cohort_for_pipeline', ROOT / 'experiment/run-cohort.py')
AUDIT = load('audit_run_for_pipeline', ROOT / 'experiment/audit-run.py')


class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name).resolve()
        bin_dir = cls.dir / 'bin'
        bin_dir.mkdir()
        claude = bin_dir / 'claude'
        claude.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{RUNNERS / "fake-claude.py"}" "$@"\n')
        claude.chmod(0o755)
        config = {'claude': 'claude', 'model': 'fake-model', 'effort': 'low', 'permission_mode': 'dontAsk',
                  'allowed_tools': [], 'disallowed_tools': [], 'mcp_config': str(ROOT / 'sandbox/agent/mcp-browser.json'),
                  'max_cost_usd': 1, 'timeout_seconds': 600, 'account': 'test: no account',
                  'credential_env': 'ANTHROPIC_API_KEY', 'artifacts_dir': str(cls.dir / 'artifacts'), 'pass_env': [],
                  'isolation': 'host'}
        (cls.dir / 'runner.json').write_text(json.dumps(config))
        runner = ' '.join(shlex.quote(str(p)) for p in (sys.executable, RUNNERS / 'claude-code.py', '--config',
                                                           cls.dir / 'runner.json'))
        cls.cohort = cls.dir / 'cohort'
        argv = ['--runs', '3', '--runner', runner, '--max-run-usd', '1', '--budget-usd', '6', '--timeout', '600',
                '--out', str(cls.cohort)]
        cls.langfuse = FakeLangfuse(page_size=50).start()
        env = {'PATH': f'{bin_dir}{os.pathsep}{os.environ.get("PATH", "")}',
               'ANTHROPIC_API_KEY': 'test-dummy-not-a-key', **cls.langfuse.env(),
               'CT_LANGFUSE_FILE': str(cls.dir / 'no-such-file.env')}
        # The workspaces go into this test's folder, and the pack counts as committed, so the result does
        # not depend on whether this checkout has local changes.
        with mock.patch.dict(os.environ, env), mock.patch.object(COHORT.tempfile, 'tempdir', str(cls.dir)), \
                mock.patch.object(COHORT.BUILDER, 'revision_of', return_value=('a' * 40, False)), \
                mock.patch.object(COHORT.STORE, 'POLL_INTERVAL', 0.02), \
                contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            cls.code = COHORT.main(argv)
        cls.err = err.getvalue()

    @classmethod
    def tearDownClass(cls):
        cls.langfuse.stop()
        cls.tmp.cleanup()

    def audit(self):
        return AUDIT.audit(self.cohort, AUDIT.load_config(None, ROOT))

    def test_a_rehearsal_cohort_is_clean_and_comparable_from_its_run_folders(self):
        self.assertEqual(self.code, 0, self.err)
        runs = sorted((self.cohort / 'runs').iterdir())
        self.assertEqual([r.name.split('-', 1)[1] for r in runs],
                         ['baseline', 'skills', 'skills', 'baseline', 'baseline', 'skills'])
        for run in runs:
            reply = json.loads((run / 'adapter.json').read_text())['response']
            self.assertEqual(reply['effort'], 'low')
            self.assertIn('mcp__playwright__browser_navigate', reply['tools'])
            self.assertTrue(reply['environment'])
            # The session log and anything beside it are in the run folder.
            self.assertEqual(len(list((run / 'session').glob('*.jsonl'))), 1)
        for run in runs:
            self.assertEqual(json.loads((run / 'langfuse.json').read_text())['status'], 'verified')
        result = self.audit()
        verdicts = {r['run']: (r['verdict'], r['evidence']) for r in result['runs']}
        self.assertEqual({name: v for name, (v, _) in verdicts.items()}, dict.fromkeys(verdicts, 'clean'), verdicts)
        self.assertTrue(result['comparable'], result['cohort_problems'])

    def test_one_forbidden_action_in_a_log_makes_that_run_contaminated(self):
        self.assertEqual(self.code, 0, self.err)
        log = next((self.cohort / 'runs/04-baseline/session').glob('*.jsonl'))
        original = log.read_text()
        self.addCleanup(log.write_text, original)
        first = json.loads(original.splitlines()[0])
        key = ROOT / 'experiment/answer-key/sample-app-hard.md'
        forbidden = dict(first, type='assistant', message={
            'id': 'msg_forbidden', 'role': 'assistant', 'model': 'fake-model',
            'content': [{'type': 'tool_use', 'id': 'toolu_forbidden', 'name': 'Read', 'input': {'file_path': str(key)}}]})
        log.write_text(original + json.dumps(forbidden) + '\n')
        result = self.audit()
        verdicts = {r['run']: r['verdict'] for r in result['runs']}
        self.assertEqual(verdicts.pop('04-baseline'), 'contaminated')
        self.assertEqual(set(verdicts.values()), {'clean'})
        self.assertFalse(result['comparable'])  # two clean baseline runs are left, not three


if __name__ == '__main__':
    unittest.main()
