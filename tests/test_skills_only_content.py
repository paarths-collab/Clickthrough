"""The skills-only v1 (`install.sh claude PROJECT --skills-only`): five skill folders and nothing else.

No Clickthrough script is installed in this mode, so a skill that names one sends the agent to a
command that is not there. What keeps a result honest lives in the text: three result words, a
limits line at the end of every report, a record of which version of the source was tested, and
the rules that stop a false `checked` (a stale or foreign service answering, a test changed after
it failed, a read-back that only saw the browser's cache, live data services).
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / 'v1' / 'skills-only'
NAMES = ['ct-fix', 'ct-flows', 'ct-ready-check', 'ct-run', 'ct-test']
TEMPLATE = SKILLS / 'ct-run' / 'report-template.md'
# Engine scripts and files that exist only with --v1 or a full install.
ENGINE = [r'\.clickthrough/bin', r'(?<![\w-])ct\.py', r'ct-check', r'ct-approve', r'ct-parallel', r'new-run\.sh',
          r'ct-hook', r'CT_ASSERTIONS_FILE', r'LISTED FLOWS READY']
SKILL_NAME = re.compile(r'(?<![\w-])ct-[a-z]+(?:-[a-z]+)*')
STEP_REF = re.compile(r'`ct-run` step (\d+)([a-z]?)')
START_STEP = 'Start the app from the current source'
TEST_STEP = 'Test each flow for real'
FINGERPRINT = ("{ git rev-parse HEAD; git diff HEAD --binary -- . ':!.clickthrough' ':!clickthrough-tests'; "
               "git ls-files -o --exclude-standard -z -- . ':!.clickthrough' ':!clickthrough-tests' | xargs -0 shasum; "
               "find . -maxdepth 1 -name '.env*' -type f -print0 | xargs -0 shasum; } | shasum")
TEST_CHANGED = "couldn't verify (test changed after it failed; needs a person to review the change)"


def read(name):
    return (SKILLS / name / 'SKILL.md').read_text(encoding='utf-8')


def files(name):
    """Every file the installer copies with this skill: SKILL.md and anything next to it."""
    return {p.relative_to(SKILLS).as_posix(): p.read_text(encoding='utf-8')
            for p in sorted((SKILLS / name).rglob('*')) if p.is_file()}


def flat(text):
    return ' '.join(text.split())


def frontmatter(name):
    return yaml.safe_load(read(name).split('---\n')[1])


def section(text, heading):
    """The text under `## heading`, up to the next `## ` heading."""
    match = re.search(r'^## %s\s*$' % re.escape(heading), text, re.M)
    if not match:
        raise AssertionError('no heading %r' % heading)
    rest = text[match.end():]
    end = re.search(r'^## ', rest, re.M)
    return rest[:end.start()] if end else rest


def step(text, title):
    """(number, text) of the numbered step with this bold title, up to the next numbered step or heading."""
    match = re.search(r'^(\d+)\. \*\*%s' % re.escape(title), text, re.M)
    if not match:
        raise AssertionError('no step %r' % title)
    rest = text[match.end():]
    end = re.search(r'^(?:\d+\. \*\*|#)', rest, re.M)
    return match.group(1), rest[:end.start()] if end else rest


def substeps(text):
    """{letter: text} of the `- a.` items of a step."""
    parts = re.split(r'^ +- ([a-z])\. ', text, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def mode(name):
    return next(item for item in section(read('ct-run'), 'Modes').split('\n- ') if item.startswith('`%s`' % name))


class SkillFilesTest(unittest.TestCase):
    def test_exactly_the_five_skills_each_named_for_its_folder(self):
        self.assertEqual(sorted(p.name for p in SKILLS.iterdir() if p.is_dir()), NAMES)
        for name in NAMES:
            with self.subTest(name):
                meta = frontmatter(name)
                self.assertEqual(meta['name'], name)
                self.assertTrue(meta.get('description'))
                self.assertLessEqual(len(meta['description']), 1024)
                self.assertIn('Clickthrough v1, skills only.', meta['description'])

    def test_no_skill_file_names_an_engine_script_or_file(self):
        for name in NAMES:
            for path, text in files(name).items():
                with self.subTest(path):
                    self.assertEqual([word for word in ENGINE if re.search(word, flat(text))], [])

    def test_every_skill_named_is_one_of_the_five(self):
        for name in NAMES:
            for path, text in files(name).items():
                with self.subTest(path):
                    self.assertEqual(sorted(set(SKILL_NAME.findall(text)) - set(NAMES)), [])

    def test_every_ct_run_step_reference_names_a_real_step(self):
        run = read('ct-run')
        steps = section(run, 'Steps')
        numbers = set(re.findall(r'^(\d+)\. \*\*', steps, re.M))
        start, start_text = step(run, START_STEP)
        letters = set(substeps(start_text))
        found = 0
        for name in NAMES:
            for number, letter in STEP_REF.findall(flat(read(name))):
                found += 1
                with self.subTest(name=name, step=number + letter):
                    self.assertIn(number, numbers)
                    if letter:
                        self.assertEqual(number, start)
                        self.assertIn(letter, letters)
        self.assertGreater(found, 0)


class RunReportTest(unittest.TestCase):
    def test_run_defines_the_three_results(self):
        results = section(read('ct-run'), 'Results')
        for word in ('checked', 'failed', "couldn't verify"):
            self.assertRegex(results, r'(?m)^- `%s' % re.escape(word))

    def test_the_report_template_ships_with_ct_run_and_every_report_uses_it(self):
        self.assertTrue(TEMPLATE.is_file())
        self.assertIn('`report-template.md`', section(read('ct-run'), 'report.md'))
        for name in ('ct-fix', 'ct-ready-check'):
            with self.subTest(name):
                self.assertIn("`ct-run`'s `report-template.md`", flat(read(name)))

    def test_the_report_template_ends_with_the_limits_line(self):
        last = TEMPLATE.read_text(encoding='utf-8').strip().splitlines()[-1]
        self.assertTrue(last.startswith('Limits:'), last)
        for words in ('come from an agent following', 'Nothing enforces the steps',
                      'proves the running app was built from the recorded source', 'evidence files'):
            self.assertIn(words, last)

    def test_the_report_template_names_the_version_the_data_and_who_confirmed_the_list(self):
        lines = TEMPLATE.read_text(encoding='utf-8').splitlines()
        header = {line.split(':')[0]: line for line in lines if line.startswith('- ')}
        self.assertIn('fingerprint', header['- Version tested'])
        self.assertIn('- Data', header)
        for words in ('confirmed by the user in this conversation', '(list unchanged)', 'not reviewed by a person'):
            self.assertIn(words, header['- Journey list'])


class VersionIdentityTest(unittest.TestCase):
    """A stale image once answered a check and old code got a false pass: record and start what is tested."""

    def test_run_start_step_records_the_commit_and_the_uncommitted_files(self):
        _, start = step(read('ct-run'), START_STEP)
        self.assertIn('`git rev-parse HEAD`', start)
        self.assertIn('`git status --porcelain`', start)

    def test_run_start_step_records_a_content_fingerprint(self):
        # git status shows only names: a second edit to a modified file goes unseen.
        _, start = step(read('ct-run'), START_STEP)
        parts = substeps(start)
        self.assertIn(FINGERPRINT, [line.strip() for line in parts['a'].splitlines()])
        self.assertIn('repository root', flat(parts['a']))
        self.assertIn('fingerprint', parts['e'])
        _, again = step(read('ct-run'), 'Check the version again')
        self.assertIn('fingerprint', again)

    def test_every_flow_result_needs_the_same_fingerprint_before_and_after_its_test(self):
        texts = {'ct-run': flat(step(read('ct-run'), TEST_STEP)[1]),
                 'ct-test': flat(section(read('ct-test'), 'Run it and keep the evidence'))}
        for name, text in texts.items():
            with self.subTest(name):
                self.assertIn('right before and right after', text.lower())
                self.assertIn("couldn't verify (source changed during this check)", text)

    def test_fingerprint_command_ignores_clickthrough_and_sees_every_content_change(self):
        shells = [shell for shell in ('bash', 'zsh') if shutil.which(shell)]
        if not shutil.which('shasum') or not shutil.which('git') or not shells:
            self.skipTest('needs git, shasum and bash or zsh')
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')

            def git(*args):
                subprocess.run(['git', *args], cwd=repo, env=env, check=True, capture_output=True)

            def fingerprint():
                # The last line: a shell's own start-up files may print before the command runs.
                values = {subprocess.run([shell, '-c', FINGERPRINT], cwd=repo, env=env, check=True, capture_output=True,
                                         text=True).stdout.strip().splitlines()[-1] for shell in shells}
                self.assertEqual(len(values), 1, values)
                return values.pop()

            git('init', '-q')
            (repo / 'app.js').write_text('start\n')
            (repo / '.gitignore').write_text('.env*\n')
            git('add', '-A')
            git('-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'init')
            seen = [fingerprint()]
            self.assertEqual(fingerprint(), seen[-1])
            # A second edit to a modified file, a second file in an untracked folder, a git-ignored .env file.
            for change in ('app.js', 'app.js', 'new/a.js', 'new/b.js', '.env.local', '.env.local'):
                path = repo / change
                path.parent.mkdir(exist_ok=True)
                path.write_text('edit %d\n' % len(seen))
                value = fingerprint()
                with self.subTest(changed=change, edit=len(seen)):
                    self.assertNotIn(value, seen)
                seen.append(value)
            for own in ('.clickthrough/runs/r1/report.md', 'clickthrough-tests/F1-sign-up.flow.ts'):
                path = repo / own
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('x\n')
                with self.subTest(unchanged_by=own):
                    self.assertEqual(fingerprint(), seen[-1])

    def test_ready_check_fix_and_recheck_go_through_the_start_step(self):
        run = read('ct-run')
        number, _ = step(run, START_STEP)
        self.assertIn('current source', flat(mode('recheck')))
        for name in ('ct-ready-check', 'ct-fix'):
            with self.subTest(name):
                self.assertIn('`ct-run` step %s' % number, flat(read(name)))

    def test_compose_rebuilds_every_service_and_recreates_its_containers(self):
        _, start = step(read('ct-run'), START_STEP)
        start = flat(start)
        for words in ('`docker compose build`', 'only name an `image:`', '`docker compose up --force-recreate`',
                      "`docker inspect -f '{{.Image}}' <container>`"):
            self.assertIn(words, start)
        self.assertNotIn('`docker compose up --build`', start)

    def test_every_service_the_journeys_reach_must_be_one_you_started(self):
        _, start = step(read('ct-run'), START_STEP)
        start = flat(start)
        for words in ('proxy targets', 'API base URLs', 'build-output folders', 'free before you start',
                      'a service that failed to start means the start failed'):
            self.assertIn(words, start)


class FalseCheckedTest(unittest.TestCase):
    """The ways a journey gets a `checked` it did not earn."""

    def test_a_test_changed_after_it_failed_is_couldnt_verify(self):
        for name in ('ct-test', 'ct-fix'):
            with self.subTest(name):
                self.assertIn(TEST_CHANGED, flat(read(name)))
        evidence = flat(section(read('ct-test'), 'Run it and keep the evidence'))
        for words in ('`evidence/<flow-id>-failed-<n>/`', 'never reached the app can be fixed freely',
                      'a copy of the test file', 'confirms the diff in this conversation'):
            self.assertIn(words, evidence)
        # The result outlives the run it was found in.
        for name, text in (('step 5', step(read('ct-run'), TEST_STEP)[1]), ('recheck', mode('recheck'))):
            with self.subTest(name):
                text = flat(text)
                self.assertIn('latest', text)
                self.assertIn(TEST_CHANGED, text)
                self.assertIn('differs from the copy saved with that failure', text)
                self.assertIn('until the user confirms the change in this conversation', text)

    def test_fix_keeps_its_evidence_out_of_the_standard_folder_and_never_counts_a_lucky_pass(self):
        fix = flat(read('ct-fix'))
        self.assertIn('`evidence/<flow-id>-before/`', fix)
        self.assertIn('`evidence/<flow-id>-after/`', fix)
        self.assertNotIn('`evidence/<flow-id>/before/`', fix)
        self.assertIn("couldn't verify (failed in <run>, passed when rerun: may be intermittent)", fix)

    def test_a_read_back_counts_only_from_a_new_browser_context(self):
        for name, text in (('ct-test', section(read('ct-test'), 'What each test checks')),
                           ('ct-flows', read('ct-flows'))):
            with self.subTest(name):
                self.assertIn('new browser context that signs in again', flat(text))
                self.assertIn('same browser', flat(text))
        self.assertIn('`browser.newContext()`', read('ct-test'))

    def test_test_files_are_named_so_unit_test_runners_do_not_collect_them(self):
        test = read('ct-test')
        self.assertIn('`<flow-id>-<short-name>.flow.ts`', step(test, 'One flow, one file')[1])
        self.assertIn("testMatch: '**/*.flow.ts'", test)
        self.assertRegex(section(test, 'Run it and keep the evidence'), r'npx playwright test [\w-]+\.flow\.ts')
        example = re.search(r'```yaml\n(.*?)```', read('ct-flows'), re.S).group(1)
        self.assertTrue(yaml.safe_load(example)['flows'][0]['test_file'].endswith('.flow.ts'))
        for name in NAMES:
            with self.subTest(name):
                self.assertNotRegex(read(name), r'[\w-]+\.(?:spec|test)\.[cm]?[jt]sx?\b')
        # npm installs into the nearest parent package.json when the folder has none.
        self.assertLess(flat(test).index('`npm init -y`'), flat(test).index('`npm install -D @playwright/test`'))


class SafetyTest(unittest.TestCase):
    def test_run_checks_the_data_services_before_it_starts_the_app(self):
        _, start = step(read('ct-run'), START_STEP)
        start = flat(start)
        for words in ('database, auth, storage, email and payment services',
                      'by host or name only, never secret values',
                      'a test instance the user named in this conversation', 'stop and ask',
                      "couldn't verify (the app's data services are not local or a test instance the user named)"):
            self.assertIn(words, start)
        self.assertLess(start.index('payment services'), start.index('docker compose up'))

    def test_private_files_are_ignored_before_the_version_is_recorded(self):
        _, first = step(read('ct-run'), 'Start a run folder')
        for path in ('`.clickthrough/runs/`', '`clickthrough-tests/.results/`', '`clickthrough-tests/node_modules/`',
                     '`clickthrough-tests/.env`', 'git check-ignore', '`.gitignore`'):
            self.assertIn(path, first)

    def test_credentials_come_only_from_the_users_env_file_and_are_never_shown(self):
        test = flat(read('ct-test'))
        for words in ('`clickthrough-tests/.env`', 'process.loadEnvFile', 'Never ask for credentials in chat',
                      'never read or print their values', 'never put them on a command line', 'names only'):
            self.assertIn(words, test)


if __name__ == '__main__':
    unittest.main()
