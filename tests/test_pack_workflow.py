"""This repository's own CI (.github/workflows/pack-tests.yml): what it protects, which guard
it runs and which Python versions it tests. The protected-paths script is executed with bash
in a fixture repository; that it works on GitHub itself is not proven here.
"""
import os
import re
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

WORKFLOW = ROOT / '.github' / 'workflows' / 'pack-tests.yml'
GUARD = ROOT / 'scripts' / 'ct-guard.py'
GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME='Test Fixture', GIT_AUTHOR_EMAIL='fixture@example.com',
               GIT_COMMITTER_NAME='Test Fixture', GIT_COMMITTER_EMAIL='fixture@example.com')
# The newest stable CPython that actions/setup-python offers, from
# https://raw.githubusercontent.com/actions/python-versions/main/versions-manifest.json
NEWEST_STABLE = '3.15'


def workflow():
    return yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))


def guard_step():
    steps = [s for s in workflow()['jobs']['protected-paths']['steps'] if 'ct-guard.py' in (s.get('run') or '')]
    assert len(steps) == 1, steps
    return steps[0]


class PolicyTests(unittest.TestCase):
    def test_protects_everything_that_decides_whether_the_checks_run(self):
        protected = guard_step()['env']['PROTECTED'].split()
        for path in ('tests', '.github/workflows', 'scripts/ct-guard.py', 'scripts/verify', 'ruff.toml',
                     'requirements-dev.txt', 'evals'):
            self.assertIn(path, protected)
        for path in protected:      # a protected path that exists nowhere makes the guard exit 2
            self.assertTrue((ROOT / path).exists(), path)

    def test_guard_comes_from_the_base_revision(self):
        step = guard_step()
        self.assertIn('git show "$BASE_SHA:scripts/ct-guard.py"', step['run'])
        self.assertNotIn('python scripts/ct-guard.py', step['run'])
        self.assertNotIn('${{', step['run'])
        checkout = [s for s in workflow()['jobs']['protected-paths']['steps'] if 'actions/checkout' in s.get('uses', '')][0]
        self.assertEqual(checkout['with']['fetch-depth'], 0)

    def test_matrix_has_the_claimed_minimum_python_and_the_newest_stable(self):
        claims = set()
        for name in ('README.md', 'docs/full-pack.md', 'docs/quickstart.md', 'docs/runner.md'):
            claims.update(re.findall(r'Python (3\.\d+)\+', (ROOT / name).read_text(encoding='utf-8')))
        self.assertEqual(len(claims), 1, 'the docs must agree on one minimum Python: %s' % sorted(claims))
        matrix = workflow()['jobs']['test']['strategy']['matrix']['python']
        self.assertTrue(all(isinstance(v, str) for v in matrix), 'quote versions: YAML reads 3.10 as 3.1')
        self.assertIn(claims.pop(), matrix)
        self.assertIn(NEWEST_STABLE, matrix)

    def test_matrix_has_every_python_from_the_claimed_minimum_to_the_newest_stable(self):
        # Python 3.12 changed what unittest does when it finds no test (exit 5), which only a leg on a version
        # between the two ends showed; each minor version in the supported range gets a leg (audit item 59).
        claims = set(re.findall(r'Python (3\.\d+)\+', (ROOT / 'README.md').read_text(encoding='utf-8')))
        self.assertEqual(len(claims), 1, sorted(claims))
        low, high = int(claims.pop().split('.')[1]), int(NEWEST_STABLE.split('.')[1])
        matrix = workflow()['jobs']['test']['strategy']['matrix']['python']
        self.assertEqual(sorted(matrix, key=lambda v: int(v.split('.')[1])),
                         ['3.%d' % minor for minor in range(low, high + 1)])

    def test_changelog_names_the_same_ci_pythons_as_the_matrix(self):
        # The CHANGELOG once said "CI tests 3.11 and 3.15" after the matrix had gained 3.12-3.14 (audit item 59):
        # every "CI tests ..." sentence must name exactly the matrix, as a list or as a "3.a through 3.b" range.
        text = ' '.join((ROOT / 'CHANGELOG.md').read_text(encoding='utf-8').split())
        sentences = re.findall(r'CI tests ([^;.]*(?:\.\d+[^;.]*)*)', text)
        self.assertTrue(sentences, 'CHANGELOG.md no longer says which Pythons CI tests')
        matrix = sorted(workflow()['jobs']['test']['strategy']['matrix']['python'], key=lambda v: int(v.split('.')[1]))
        for sentence in sentences:
            span = re.fullmatch(r'\s*(3\.\d+) through (3\.\d+)\s*', sentence)
            if span:
                low, high = (int(v.split('.')[1]) for v in span.groups())
                named = ['3.%d' % minor for minor in range(low, high + 1)]
            else:
                named = sorted(re.findall(r'3\.\d+', sentence), key=lambda v: int(v.split('.')[1]))
            self.assertEqual(named, matrix, 'CHANGELOG.md: CI tests ' + sentence)


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.root = self.tmp / 'pack'
        self.root.mkdir()
        self.git('init', '-q')
        for name in guard_step()['env']['PROTECTED'].split():
            self.write(name if '.' in Path(name).name or name == 'scripts/verify' else name + '/keep.txt', 'original\n')
        shutil.copy(GUARD, self.root / 'scripts/ct-guard.py')
        self.write('scripts/ct-check.py', '# product code\n')
        self.base = self.commit('base')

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

    def run_job(self, base=None):
        bindir = self.tmp / 'bin'
        bindir.mkdir(exist_ok=True)
        shim = bindir / 'python'
        shim.write_text('#!/bin/sh\nexec %s "$@"\n' % shlex.quote(sys.executable))
        shim.chmod(0o755)
        runner_temp = self.tmp / 'runner-temp'
        shutil.rmtree(runner_temp, ignore_errors=True)
        runner_temp.mkdir()
        summary = self.tmp / 'summary.md'
        summary.write_text('')
        script = self.tmp / 'step.sh'
        step = guard_step()
        script.write_text(step['run'])
        env = {k: v for k, v in os.environ.items() if not k.startswith(('CT_', 'GITHUB_'))}
        env.update(PATH=str(bindir) + os.pathsep + os.environ['PATH'], RUNNER_TEMP=str(runner_temp),
                   GITHUB_STEP_SUMMARY=str(summary), BASE_SHA=self.base if base is None else base,
                   PROTECTED=step['env']['PROTECTED'])
        done = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', str(script)], cwd=self.root,
                              env=env, text=True, capture_output=True, timeout=60)
        return done.returncode, done.stdout + done.stderr, summary.read_text()

    def test_product_change_alone_passes_quietly(self):
        self.write('scripts/ct-check.py', '# changed product code\n')
        self.commit()
        code, log, summary = self.run_job()
        self.assertEqual(code, 0, log)
        self.assertNotIn('::warning', log)
        self.assertIn('Protected paths match the base revision.', summary)

    def test_names_from_the_pull_request_never_become_workflow_commands(self):
        # On a real runner "##[warning]" anywhere in a line, and "::warning::" after spaces or a
        # tab, are commands. The guard's output is printed with commands stopped, and broken up.
        self.write('tests/##[warning]forged-w', 'x\n')
        self.write('tests/##[error]forged-e', 'x\n')
        self.write('tests/::error title=forged::x', 'x\n')
        self.commit()
        code, log, _ = self.run_job()
        self.assertEqual(code, 0, log)
        commands = runner_commands.processed(log)
        self.assertEqual([name for name, _ in commands], ['stop-commands', 'resume', 'warning'], log)
        self.assertRegex(commands[0][1], r'^ct-[0-9a-f]{32}$')
        self.assertIn('#\\#[warning]forged-w', log)

    def test_a_name_holding_the_resume_line_does_not_resume_commands(self):
        token = 'ct-' + '0' * 32
        names = ['::%s::\n' % token, '\t::%s::\n' % token, '    ::warning::x\n', 'A\tx/##[%s]\n' % token]
        log = '::stop-commands::%s\n%s::warning::after\n' % (token, runner_commands.neutralise(guard_step()['run'], names))
        self.assertEqual(runner_commands.processed(log), [('stop-commands', token)], log)

    def test_editing_scripts_verify_or_the_lint_rules_is_flagged(self):
        for name in ('scripts/verify', 'ruff.toml', 'requirements-dev.txt', 'evals/keep.txt'):
            with self.subTest(name=name):
                self.write(name, 'weakened\n')
                self.commit()
                code, log, summary = self.run_job()
                self.assertEqual(code, 0, log)      # a warning, not a failure: new tests are legitimate changes too
                self.assertIn('::warning title=Protected tests or policy changed::', log)
                self.assertIn(name, summary)

    def test_pull_request_that_rewrote_the_guard_is_still_flagged_by_the_base_copy(self):
        self.write('scripts/ct-guard.py', "print('Protected paths match the trusted base revision.')\n")
        self.write('tests/keep.txt', 'weakened\n')
        self.commit()
        code, log, summary = self.run_job()
        self.assertEqual(code, 0, log)
        self.assertIn('Guard: the copy from the base revision.', log)
        self.assertIn('scripts/ct-guard.py', summary)
        self.assertIn('tests/keep.txt', summary)

    def test_unknown_base_or_a_guard_that_cannot_compare_fails(self):
        for base in ('0' * 40, '', 'main'):
            with self.subTest(base=base):
                code, log, summary = self.run_job(base=base)
                self.assertNotEqual(code, 0, log)
                self.assertIn('::error title=Protected paths not verified::', log)
                self.assertNotIn('match the base revision', summary)
        self.git('rm', '-rq', 'evals')
        self.base = self.commit('a base without one of the protected paths')
        code, log, summary = self.run_job()       # exit 2 from the guard: the path exists nowhere
        self.assertNotEqual(code, 0, log)
        self.assertIn('::error title=Protected paths not verified::', log)

    def test_base_without_the_guard_falls_back_with_a_warning(self):
        guard = (self.root / 'scripts/ct-guard.py').read_text()
        self.git('rm', '-q', 'scripts/ct-guard.py')
        self.base = self.commit('base without the guard')
        self.write('scripts/ct-guard.py', guard)
        self.commit('add the guard')
        code, log, summary = self.run_job()
        self.assertEqual(code, 0, log)
        self.assertIn('::warning title=Guard taken from the pull request::', log)
        self.assertIn('scripts/ct-guard.py', summary)


if __name__ == '__main__':
    unittest.main()
