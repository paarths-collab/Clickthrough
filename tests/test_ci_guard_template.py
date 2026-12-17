"""The protected-paths job of templates/ci-github.yml: its shape, and its run script executed
with bash in a fixture repository.

Executing the script here proves the shell and the guard work together on this machine. It
does not prove the job works on GitHub: the checkout, the event payload's base commit id and
the rendered annotations and summary are never exercised here.
"""
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tests'))
import runner_commands  # noqa: E402

TEMPLATE = ROOT / 'templates' / 'ci-github.yml'
GUARD = ROOT / 'scripts' / 'ct-guard.py'
GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME='Test Fixture', GIT_AUTHOR_EMAIL='fixture@example.com',
               GIT_COMMITTER_NAME='Test Fixture', GIT_COMMITTER_EMAIL='fixture@example.com')
ALWAYS_PASSES = "import sys\nprint('Protected paths match the trusted base revision.')  # '--only'\nsys.exit(0)\n"


def job():
    return yaml.safe_load(TEMPLATE.read_text(encoding='utf-8'))['jobs']['protected-paths']


def guard_step():
    steps = [s for s in job()['steps'] if 'ct-guard.py' in (s.get('run') or '')]
    assert len(steps) == 1, steps
    return steps[0]


class ShapeTests(unittest.TestCase):
    def test_job_runs_only_on_pull_requests_with_full_history(self):
        self.assertEqual(job()['if'], "${{ github.event_name == 'pull_request' }}")
        checkout = [s for s in job()['steps'] if 'actions/checkout' in s.get('uses', '')]
        self.assertEqual(len(checkout), 1)
        self.assertEqual(checkout[0]['with']['fetch-depth'], 0)
        self.assertIs(checkout[0]['with']['persist-credentials'], False)
        self.assertNotIn('permissions', job())      # inherits the workflow's contents: read

    def test_guard_comes_from_the_base_revision_and_values_travel_through_env(self):
        step = guard_step()
        self.assertIn('git show "$BASE_SHA:.clickthrough/bin/ct-guard.py"', step['run'])
        self.assertNotIn('${{', step['run'])
        self.assertEqual(step['env']['BASE_SHA'], '${{ github.event.pull_request.base.sha }}')
        self.assertEqual(step['env']['CT_GUARD_MODE'], 'fail')
        # The pull request's own copy is only ever the announced fallback, never run in place.
        self.assertNotIn('python3 .clickthrough/bin/ct-guard.py', step['run'])

    def test_no_step_can_be_skipped_or_allowed_to_fail(self):
        for step in job()['steps']:
            # The only condition allowed is one that runs the step even after an earlier failure.
            self.assertIn(step.get('if', '${{ always() }}'), ('${{ always() }}',), step.get('name'))
            self.assertNotIn('continue-on-error', step)
        # The risk step comes after the guard, and a flagged pull request (guard exit 1) must not skip it.
        names = [step.get('name') for step in job()['steps']]
        risk = names.index('Flag consequential changes')
        self.assertGreater(risk, names.index('Flag changes to protected tests and policy'))
        self.assertEqual(job()['steps'][risk]['if'], '${{ always() }}')


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.root = self.tmp / 'project'
        self.root.mkdir()
        self.git('init', '-q')
        self.write('.clickthrough/approvals.yaml', 'approved: original\n')
        self.write('.clickthrough/bin/ct-check.py', '# gate\n')
        self.write('clickthrough-tests/F1.py', 'assert 1 == 1\n')
        self.write('src/app.py', 'print(1)\n')
        self.base = None

    def git(self, *args):
        return subprocess.run(['git', '-c', 'commit.gpgsign=false', *args], cwd=self.root, env=GIT_ENV,
                              check=True, capture_output=True, text=True).stdout.strip()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message='change'):
        self.git('add', '-A')
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')

    def install_guard_and_commit_base(self, guard_text=None):
        if guard_text is None:
            shutil.copy(GUARD, self.root / '.clickthrough/bin/ct-guard.py')
        else:
            self.write('.clickthrough/bin/ct-guard.py', guard_text)
        self.base = self.commit('base')

    def run_job(self, mode='warn', base=None, extra_paths=''):
        """Run the guard step the way GitHub runs a `run:` script. Returns (exit code, log, summary)."""
        bindir = self.tmp / 'bin'
        bindir.mkdir(exist_ok=True)
        shim = bindir / 'python3'
        shim.write_text('#!/bin/sh\nexec %s "$@"\n' % shlex.quote(sys.executable))
        shim.chmod(0o755)
        runner_temp = self.tmp / 'runner-temp'
        shutil.rmtree(runner_temp, ignore_errors=True)   # emptied at the start of each job
        runner_temp.mkdir()
        summary = self.tmp / 'summary.md'
        summary.write_text('')
        script = self.tmp / 'step.sh'
        script.write_text(guard_step()['run'])
        env = {k: v for k, v in os.environ.items() if not k.startswith(('CT_', 'GITHUB_'))}
        env.update(PATH=str(bindir) + os.pathsep + os.environ['PATH'], RUNNER_TEMP=str(runner_temp),
                   GITHUB_STEP_SUMMARY=str(summary), BASE_SHA=self.base if base is None else base,
                   CT_GUARD_MODE=mode, CT_GUARD_PATHS=extra_paths)
        done = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', str(script)], cwd=self.root,
                              env=env, text=True, capture_output=True, timeout=60)
        return done.returncode, done.stdout + done.stderr, summary.read_text()

    def test_no_change_passes(self):
        self.install_guard_and_commit_base()
        self.write('src/app.py', 'print(2)\n')
        self.commit()
        code, log, summary = self.run_job()
        self.assertEqual(code, 0, log)
        self.assertIn('Guard: the copy from the base revision.', log)
        self.assertNotIn('::warning', log)
        self.assertIn('Protected paths match the base revision.', summary)

    def test_names_from_the_pull_request_never_become_workflow_commands(self):
        # On a real runner "##[warning]" anywhere in a line, and "::warning::" after spaces or a
        # tab, are commands. The guard's output is printed with commands stopped, and broken up.
        self.install_guard_and_commit_base()
        self.write('clickthrough-tests/##[warning]forged-w', 'x\n')
        self.write('clickthrough-tests/::error title=forged::committed', 'x\n')
        self.commit()
        self.write('clickthrough-tests/##[error]forged-e', 'x\n')       # untracked
        # Extra protected paths are printed at the start of a line, after two spaces.
        self.write('    ::warning::forged-indented', 'x\n')
        self.write('\t::warning::forged-tab', 'x\n')
        extra = '    ::warning::forged-indented\n\t::warning::forged-tab\n'
        code, log, summary = self.run_job('warn', extra_paths=extra)
        self.assertEqual(code, 0, log)
        commands = runner_commands.processed(log)
        self.assertEqual([name for name, _ in commands], ['stop-commands', 'resume', 'warning'], log)
        self.assertRegex(commands[0][1], r'^ct-[0-9a-f]{32}$')
        self.assertEqual(commands[2][1], 'Independent review is required. The job summary lists the changed paths.')
        for shown in ('#\\#[warning]forged-w', '#\\#[error]forged-e', '\\::warning::forged-indented',
                      '\\::warning::forged-tab', 'clickthrough-tests/::error title=forged::committed'):
            self.assertIn(shown, log)                     # still readable
        # The job summary is Markdown, never read for commands: the names stay as they are, in a code block.
        self.assertIn('    A\tclickthrough-tests/##[warning]forged-w', summary)

    def test_the_stop_token_is_new_for_each_run(self):
        self.install_guard_and_commit_base()
        tokens = {runner_commands.processed(self.run_job()[1])[0][1] for _ in range(2)}
        self.assertEqual(len(tokens), 2)

    def test_a_name_holding_the_resume_line_does_not_resume_commands(self):
        # Whatever the token, a printed line cannot be "::TOKEN::" or carry "##[TOKEN]".
        token = 'ct-' + '0' * 32
        names = ['::%s::\n' % token, '  ::%s::\n' % token, 'A\tx/##[%s]\n' % token, '##[%s]\n' % token]
        log = '::stop-commands::%s\n%s::warning::after\n' % (token, runner_commands.neutralise(guard_step()['run'], names))
        self.assertEqual(runner_commands.processed(log), [('stop-commands', token)], log)

    def test_edited_approvals_warn_and_name_the_file(self):
        self.install_guard_and_commit_base()
        self.write('.clickthrough/approvals.yaml', 'approved: rewritten\n')
        self.commit()
        code, log, summary = self.run_job('warn')
        self.assertEqual(code, 0, log)
        self.assertIn('::warning title=Protected tests or policy changed::', log)
        self.assertIn('## Independent review required', summary)
        self.assertIn('.clickthrough/approvals.yaml', summary)

    def test_a_ledger_added_by_the_pull_request_fails_in_fail_mode(self):
        ledger = '.clickthrough/history.jsonl'
        self.install_guard_and_commit_base()
        self.write(ledger, '{"key": "a", "status": "pass"}\n')
        self.commit('add a ledger')
        code, log, summary = self.run_job('fail')
        self.assertEqual(code, 1, log)
        self.assertIn('## Independent review required', summary)
        self.assertIn('A\t' + ledger, summary)

    def test_ledger_may_grow_but_a_rewrite_or_deletion_fails_in_fail_mode(self):
        ledger = '.clickthrough/history.jsonl'
        self.write(ledger, '{"key": "a", "status": "fail"}\n')
        self.write('.clickthrough/bugs.yaml', 'bugs: []\n')
        self.install_guard_and_commit_base()
        self.write(ledger, '{"key": "a", "status": "fail"}\n{"key": "b", "status": "pass"}\n')
        self.commit('snapshot')
        code, log, summary = self.run_job('fail')
        self.assertEqual(code, 0, log)
        self.assertIn('Protected paths match the base revision.', summary)
        for change in ('rewrite', 'delete', 'bugs'):
            with self.subTest(change):
                if change == 'rewrite':
                    self.write(ledger, '{"key": "b", "status": "pass"}\n')
                elif change == 'delete':
                    (self.root / ledger).unlink()
                else:
                    self.write('.clickthrough/bugs.yaml', 'bugs: [{id: B001, status: fixed}]\n')
                self.commit(change)
                code, log, summary = self.run_job('fail')
                self.assertNotEqual(code, 0, log)
                self.assertIn('## Independent review required', summary)
                self.assertIn('.clickthrough/bugs.yaml' if change == 'bugs' else ledger, summary)
                self.git('reset', '-q', '--hard', 'HEAD~1')

    def test_edited_approvals_fail_in_fail_mode_and_in_any_unknown_mode(self):
        self.install_guard_and_commit_base()
        self.write('.clickthrough/approvals.yaml', 'approved: rewritten\n')
        self.commit()
        for mode in ('fail', 'Warn', ''):
            with self.subTest(mode=mode):
                code, log, summary = self.run_job(mode)
                self.assertNotEqual(code, 0, log)
                self.assertIn('::error title=Protected tests or policy changed::', log)
                self.assertIn('.clickthrough/approvals.yaml', summary)

    def test_candidate_that_rewrote_its_own_guard_is_still_flagged(self):
        self.install_guard_and_commit_base()
        self.write('.clickthrough/bin/ct-guard.py', ALWAYS_PASSES)
        self.write('clickthrough-tests/F1.py', 'assert True  # weakened\n')
        self.commit()
        code, log, summary = self.run_job('fail')
        self.assertNotEqual(code, 0, log)
        self.assertIn('Guard: the copy from the base revision.', log)
        self.assertIn('.clickthrough/bin/ct-guard.py', summary)
        self.assertIn('clickthrough-tests/F1.py', summary)

    def test_deleted_and_added_tests_are_flagged(self):
        self.install_guard_and_commit_base()
        self.git('rm', '-q', 'clickthrough-tests/F1.py')
        self.write('clickthrough-tests/F2.py', 'assert True\n')
        self.commit()
        code, log, summary = self.run_job('warn')
        self.assertEqual(code, 0, log)
        self.assertIn('clickthrough-tests/F1.py', summary)
        self.assertIn('clickthrough-tests/F2.py', summary)

    def test_unknown_or_malformed_base_is_not_verified_in_both_modes(self):
        self.install_guard_and_commit_base()
        for base in ('0' * 40, '', 'main', '--help', 'HEAD~0'):
            for mode in ('warn', 'fail'):
                with self.subTest(base=base, mode=mode):
                    code, log, summary = self.run_job(mode, base=base)
                    self.assertNotEqual(code, 0, log)
                    self.assertIn('::error title=Protected paths not verified::', log)
                    self.assertIn('Protected paths not verified', summary)
                    self.assertNotIn('match the base revision', summary)

    def test_base_without_a_guard_falls_back_with_a_warning(self):
        self.base = self.commit('base without the guard')
        shutil.copy(GUARD, self.root / '.clickthrough/bin/ct-guard.py')
        self.commit('first install')
        code, log, summary = self.run_job('warn')
        self.assertEqual(code, 0, log)
        self.assertIn('::warning title=Guard taken from the pull request::', log)
        # The fallback still compares: the newly added guard is itself a change under .clickthrough/bin.
        self.assertIn('.clickthrough/bin/ct-guard.py', summary)

    def test_base_guard_from_before_the_default_set_falls_back_with_a_warning(self):
        self.install_guard_and_commit_base("import sys\nsys.exit('usage: --base BASE --path PATH')\n")
        shutil.copy(GUARD, self.root / '.clickthrough/bin/ct-guard.py')
        self.write('.clickthrough/approvals.yaml', 'approved: rewritten\n')
        self.commit('update the pack')
        code, log, summary = self.run_job('fail')
        self.assertNotEqual(code, 0, log)
        self.assertIn('::warning title=Guard taken from the pull request::', log)
        self.assertIn('.clickthrough/approvals.yaml', summary)

    def test_no_guard_anywhere_is_not_verified(self):
        self.base = self.commit('base without the guard')
        code, log, _ = self.run_job('warn')
        self.assertNotEqual(code, 0, log)
        self.assertIn('::error title=Protected paths not verified::', log)

    def test_guard_that_cannot_compare_fails_in_warn_mode(self):
        # A base guard that exits 1 without the guard's own "changed" line is a crash, not a finding.
        self.install_guard_and_commit_base("import sys  # '--only'\nprint('Traceback')\nsys.exit(1)\n")
        code, log, summary = self.run_job('warn')
        self.assertNotEqual(code, 0, log)
        self.assertIn('::error title=Protected paths not verified::', log)
        self.assertNotIn('match the base revision', summary)

    def test_extra_paths_are_protected_and_a_typo_is_not_verified(self):
        self.write('docs/requirements/home.md', 'approved requirement\n')
        self.install_guard_and_commit_base()
        self.write('docs/requirements/home.md', 'rewritten requirement\n')
        self.commit()
        self.assertEqual(self.run_job('fail')[0], 0)     # not in the default set
        code, log, summary = self.run_job('fail', extra_paths='docs/requirements\n')
        self.assertNotEqual(code, 0, log)
        self.assertIn('docs/requirements/home.md', summary)
        code, log, _ = self.run_job('warn', extra_paths='docs/requirement\n')
        self.assertNotEqual(code, 0, log)
        self.assertIn('::error title=Protected paths not verified::', log)

    def test_baselines_are_protected_by_default(self):
        self.write('.clickthrough/baselines/F1/home.png', 'approved image\n')
        self.install_guard_and_commit_base()
        self.write('.clickthrough/baselines/F1/home.png', 'swapped image\n')
        self.commit()
        code, log, summary = self.run_job('fail')
        self.assertNotEqual(code, 0, log)
        self.assertIn('.clickthrough/baselines/F1/home.png', summary)

    def test_hostile_file_name_cannot_forge_an_annotation_or_leave_the_code_block(self):
        self.install_guard_and_commit_base()
        self.write('clickthrough-tests/::error::forged', 'x\n')
        self.write('clickthrough-tests/```', 'x\n')
        self.commit()
        code, log, summary = self.run_job('warn')
        self.assertEqual(code, 0, log)
        self.assertFalse([line for line in log.splitlines() if line.startswith('::error')], log)
        listed = [line for line in summary.splitlines() if 'clickthrough-tests/' in line]
        self.assertEqual(len(listed), 2, summary)
        self.assertTrue(all(line.startswith('    ') for line in listed), summary)


if __name__ == '__main__':
    unittest.main()
