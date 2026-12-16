"""The "Flag consequential changes" step of templates/ci-github.yml, run with bash in a fixture repository.

Running the script here proves the shell and ct-risk.py work together on this machine. It does not
prove the step works on GitHub: the checkout, the event payload and the rendered summary are not
exercised here.
"""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import runner_commands  # noqa: E402
from test_ct_affected import FILES, REGISTRY  # noqa: E402

ROOT = HERE.parent
TEMPLATE = ROOT / 'templates' / 'ci-github.yml'
GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME='Test Fixture', GIT_AUTHOR_EMAIL='fixture@example.com',
               GIT_COMMITTER_NAME='Test Fixture', GIT_COMMITTER_EMAIL='fixture@example.com')


def risk_step():
    steps = [s for s in yaml.safe_load(TEMPLATE.read_text(encoding='utf-8'))['jobs']['protected-paths']['steps']
             if 'ct-risk.py' in (s.get('run') or '')]
    assert len(steps) == 1, steps
    return steps[0]


class ShapeTests(unittest.TestCase):
    def test_values_travel_through_env_and_the_step_cannot_be_skipped(self):
        step = risk_step()
        self.assertEqual(step['env']['BASE_SHA'], '${{ github.event.pull_request.base.sha }}')
        self.assertNotIn('${{', step['run'])
        # Runs even when the guard step before it failed (a flagged pull request), and cannot be
        # skipped any other way.
        self.assertEqual(step['if'], '${{ always() }}')
        self.assertNotIn('continue-on-error', step)
        self.assertIn('--rules-from-base', step['run'])
        self.assertNotIn('python3 .clickthrough/bin/ct-risk.py', step['run'])

    def test_it_says_it_approves_nothing(self):
        run = risk_step()['run']
        self.assertIn('This summary does not enforce review', run)
        self.assertIn('CODEOWNERS', run)


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.root = self.tmp / 'project'
        self.root.mkdir()
        self.git('init', '-q')
        for path, text in FILES.items():
            self.write(path, text)
        self.write('.clickthrough/flows.yaml', yaml.safe_dump(REGISTRY, sort_keys=False))
        bin_dir = self.root / '.clickthrough/bin'
        bin_dir.mkdir(parents=True)
        for script in (ROOT / 'scripts').iterdir():
            if script.is_file() and script.suffix == '.py':
                shutil.copy2(script, bin_dir)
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

    def run_step(self, base=None, pythonpath=None):
        bindir = self.tmp / 'bin'
        bindir.mkdir(exist_ok=True)
        shim = bindir / 'python3'
        shim.write_text('#!/bin/sh\nexec %s "$@"\n' % shlex.quote(sys.executable))
        shim.chmod(0o755)
        runner_temp = self.tmp / 'runner-temp'
        shutil.rmtree(runner_temp, ignore_errors=True)
        runner_temp.mkdir()
        summary = self.tmp / 'summary.md'
        summary.write_text('')
        script = self.tmp / 'step.sh'
        script.write_text(risk_step()['run'])
        env = {k: v for k, v in os.environ.items() if not k.startswith(('CT_', 'GITHUB_'))}
        env.update(PATH=str(bindir) + os.pathsep + os.environ['PATH'], RUNNER_TEMP=str(runner_temp),
                   GITHUB_STEP_SUMMARY=str(summary), BASE_SHA=self.base if base is None else base)
        if pythonpath:
            env['PYTHONPATH'] = str(pythonpath)
        done = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', str(script)], cwd=self.root,
                              env=env, text=True, capture_output=True, timeout=120)
        return done.returncode, done.stdout + done.stderr, summary.read_text()

    def test_a_consequential_change_warns_and_lists_the_file_but_passes(self):
        self.write('package-lock.json', '{}\n')
        self.commit()
        code, log, summary = self.run_step()
        self.assertEqual(code, 0, log)
        self.assertIn('Risk rules: the tools from the base revision.', log)
        self.assertEqual([name for name, _ in runner_commands.processed(log)], ['stop-commands', 'resume', 'warning'], log)
        self.assertIn('## Consequential changes', summary)
        self.assertIn('package-lock.json', summary)
        self.assertIn('does not enforce review', summary)

    def test_no_match_passes_and_says_it_is_no_judgment(self):
        self.write('src/reports/page.js', '// edited\n')
        self.commit()
        code, log, summary = self.run_step()
        self.assertEqual(code, 0, log)
        self.assertIn('not a judgment that the change is safe', summary)
        self.assertNotIn('::warning', log)

    def test_the_pull_request_cannot_quieten_the_base_copy(self):
        self.write('.clickthrough/bin/ct-risk.py', 'import sys\nsys.exit(0)\n')
        self.write('package-lock.json', '{}\n')
        self.commit()
        code, log, summary = self.run_step()
        self.assertEqual(code, 0, log)
        self.assertIn('package-lock.json', summary)
        self.assertIn('.clickthrough/bin/ct-risk.py', summary)   # audit-policy: the tools themselves changed

    def test_modules_in_the_checkout_are_never_imported(self):
        # The step runs in the pull request's checkout, so `-c` and `-m` must not look for modules there.
        # A runner without PyYAML is stood in for by a yaml on PYTHONPATH that only a stand-in pip removes.
        base = self.git('rev-parse', 'HEAD')
        for name in ('yaml.py', 'pip.py', 'pip/__main__.py'):
            with self.subTest(name=name):
                self.git('reset', '-q', '--hard', base)
                ran = self.tmp / 'pr-code-ran'
                self.write(name, 'open(%r, "w").close()\nraise SystemExit(0)\n' % str(ran))
                self.write('package-lock.json', '{}\n')
                self.commit()
                runner = self.tmp / 'runner-site'
                runner.mkdir(exist_ok=True)
                installed = self.tmp / 'installed'
                installed.unlink(missing_ok=True)
                (runner / 'yaml.py').write_text('raise ImportError("PyYAML is not installed")\n')
                (runner / 'pip.py').write_text('import os\nos.remove(%r)\nopen(%r, "w").close()\n'
                                               % (str(runner / 'yaml.py'), str(installed)))
                code, log, summary = self.run_step(pythonpath=runner)
                self.assertFalse(ran.exists(), log)
                self.assertTrue(installed.exists(), log)
                self.assertEqual(code, 0, log)
                self.assertIn('package-lock.json', summary)

    def test_names_from_the_pull_request_never_become_workflow_commands(self):
        self.write('src/billing/::error title=forged::x.py', 'x\n')
        self.write('src/billing/##[warning]forged.py', 'x\n')
        self.commit()
        code, log, summary = self.run_step()
        self.assertEqual(code, 0, log)
        self.assertEqual([name for name, _ in runner_commands.processed(log)], ['stop-commands', 'resume', 'warning'], log)

    def test_errors_fail_the_step(self):
        code, log, summary = self.run_step(base='not-a-sha')
        self.assertEqual(code, 1, log)
        self.assertIn('Consequential changes not classified', summary)
        code, log, summary = self.run_step(base='0' * 40)
        self.assertEqual(code, 1, log)
        self.write('.clickthrough/flows.yaml', 'flows: [\n')
        self.commit()
        code, log, summary = self.run_step()
        self.assertEqual(code, 1, log)
        self.assertIn('could not classify', summary)

    def test_a_crash_is_not_reported_as_a_rule_match(self):
        # A base copy that dies exits 1, the same status as a match.
        self.write('.clickthrough/bin/ct-risk.py', 'raise TypeError("broken")\n')
        self.base = self.commit('base with a ct-risk that crashes')
        self.write('package-lock.json', '{}\n')
        self.commit()
        code, log, summary = self.run_step()
        self.assertEqual(code, 1, log)
        self.assertIn('could not classify', summary)
        self.assertNotIn('matched a risk rule', log + summary)
        self.assertEqual([name for name, _ in runner_commands.processed(log)], ['stop-commands', 'resume', 'error'], log)
        self.assertIn('TypeError: broken', log)

    def test_a_wrongly_typed_risk_file_fails_the_step(self):
        self.write('.github/workflows/deploy.yml', 'on: push\n')
        self.write('.clickthrough/risk.yaml', 'version: 1\ndisable: true\n')
        self.commit()
        code, log, summary = self.run_step()
        self.assertEqual(code, 1, log)
        self.assertIn('could not classify', summary)
        self.assertNotIn('Files matched a risk rule', log)

    def test_export_ignore_at_the_base_does_not_drop_the_tools(self):
        # Sweep N54: `git archive` honours export-ignore, so the base tools went missing.
        for rule in ('/.* export-ignore\n', '.clickthrough/bin/ct-risk.py export-ignore\n',
                     '.clickthrough/bin/*.py export-ignore\n'):
            with self.subTest(rule=rule):
                self.git('reset', '-q', '--hard', self.base)
                self.write('.gitattributes', rule)
                base = self.commit('base with export-ignore')
                self.write('package-lock.json', '{}\n')
                self.commit()
                code, log, summary = self.run_step(base=base)
                self.assertEqual(code, 0, log)
                self.assertIn('Risk rules: the tools from the base revision.', log)
                self.assertIn('## Consequential changes', summary)
                self.assertIn('package-lock.json', summary)

    def test_the_base_tools_come_from_the_base_not_the_checkout(self):
        # The scratch index must not touch the checkout's index or files.
        self.write('.clickthrough/bin/ct-risk.py', 'import sys\nsys.exit(0)\n')
        self.write('package-lock.json', '{}\n')
        self.commit()
        self.write('src/reports/page.js', '// uncommitted\n')
        before = self.git('status', '--porcelain')
        code, log, summary = self.run_step()
        self.assertEqual(code, 0, log)
        self.assertIn('package-lock.json', summary)
        self.assertEqual(self.git('status', '--porcelain'), before)

    def test_no_ct_risk_anywhere_fails(self):
        os.remove(self.root / '.clickthrough/bin/ct-risk.py')
        self.base = self.commit('base without ct-risk')
        code, log, summary = self.run_step()
        self.assertEqual(code, 1, log)
        self.assertIn('Neither the base revision nor this checkout', summary)


if __name__ == '__main__':
    unittest.main()
