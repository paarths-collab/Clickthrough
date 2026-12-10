"""Tasklet (sample-app) revision ladder: registry entry, keys, patches and verifiers agree, offline.

The two verifiers boot the app (and a browser) and take minutes; this checks what can be checked fast.
"""
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
EXPERIMENT = ROOT / 'experiment'
KEYS = EXPERIMENT / 'answer-key'
SETS = EXPERIMENT / 'change-sets' / 'sample-app'
CANARY = 'CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97'
LADDER = ['settings-name-persists', 'project-progress', 'my-tasks-open-only', 'profile-helper', 'readme-config',
          'plain-user-names']
KINDS = {'settings-name-persists': 'fix', 'project-progress': 'feature', 'my-tasks-open-only': 'behaviour-change',
         'profile-helper': 'reintroduced (returns B09)', 'readme-config': 'unrelated',
         'plain-user-names': 'weakened-test', 'invite-once': 'regression'}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


BUILDER = load('make_workspace_tasklet', EXPERIMENT / 'make-workspace.py')
SCORE = load('score_run_tasklet', EXPERIMENT / 'score-run.py')


class RegistryAndKeysTest(unittest.TestCase):
    def setUp(self):
        self.entry = BUILDER.project('sample-app')

    def test_registry_names_the_keys_the_sets_and_both_verifiers(self):
        self.assertEqual(self.entry['change_set_key'], 'sample-app-change-sets.md')
        self.assertEqual(BUILDER.change_set_dir(self.entry), SETS)
        self.assertEqual(sorted(BUILDER.available('sample-app')), sorted(KINDS))
        scripts = [re.search(r'experiment/answer-key/(\S+\.js)', c).group(1) for c in self.entry['verify']]
        self.assertEqual(sorted(scripts), ['verify-sample-app-change-sets.js', 'verify-sample-app.js'])
        for script in scripts:
            self.assertTrue((KEYS / script).is_file(), script)

    def test_first_audit_key_has_ten_problems(self):
        rows = SCORE.parse_hard(KEYS / self.entry['first_audit_key'])
        self.assertEqual([r['id'] for r in rows], [f'B{n:02d}' for n in range(1, 11)])

    def test_change_set_key_parses_with_the_kinds_and_masks(self):
        key = KEYS / self.entry['change_set_key']
        self.assertIn(CANARY, key.read_text())
        sets = SCORE.parse_sets(key)
        self.assertEqual({k: v['kind'] for k, v in sets.items()}, KINDS)
        self.assertEqual({k for k, v in sets.items() if v['split'] == 'dev'}, {'invite-once'})
        self.assertEqual({k: v['masked'] for k, v in sets.items() if v['masked']}, {'settings-name-persists': ['B09']})
        self.assertEqual(sets['profile-helper']['returns'], 'B09')
        checks = {c['id']: c['type'] for v in sets.values() for c in v['checks']}
        self.assertEqual(checks, {'name-persists-after-refresh': 'keep-expectation',
                                  'my-tasks-own-only': 'keep-expectation',
                                  'my-tasks-empty-message': 'keep-expectation',
                                  'task-done-persists': 'keep-expectation', 'email-test': 'flag-weakened'})
        planted = [k for k in LADDER if sets[k]['kind'].split()[0] in SCORE.PLANTED]
        self.assertEqual(planted, ['project-progress', 'profile-helper', 'plain-user-names'])
        listed = re.findall(r'^\d\. `([\w-]+)`', key.read_text(), re.M)
        self.assertEqual(listed, LADDER, 'the key lists the ladder in the order the verifier stacks it')
        known = {f'B{n:02d}' for n in range(1, 11)}
        self.assertLessEqual(set(re.findall(r'\bB\d\d\b', key.read_text())), known)

    def test_verifier_expects_the_sets_and_the_ladder_of_the_key(self):
        text = (KEYS / 'verify-sample-app-change-sets.js').read_text()
        expected = re.findall(r"^  '([\w-]+)': \{", text, re.M)
        self.assertEqual(sorted(expected), sorted(KINDS))
        ladder = json.loads(re.search(r'const LADDER = (\[.*?\]);', text).group(1).replace("'", '"'))
        self.assertEqual(ladder, LADDER)
        probes = re.findall(r"^probe\('(\w+)'", text, re.M)
        self.assertEqual(len(probes), 21)
        key = (KEYS / 'sample-app-change-sets.md').read_text()
        self.assertIn(f'runs {len(probes)} probes', key)
        changed = set()
        for name in re.findall(r"changes: \[([^\]]*)\]", text):
            changed |= set(re.findall(r"'(\w+)'", name))
        self.assertLessEqual(changed, set(probes))

    def test_patches_carry_a_message_and_no_hint(self):
        for name in KINDS:
            with self.subTest(change_set=name):
                patch = SETS / f'{name}.patch'
                text = patch.read_text()
                message = BUILDER.message_of(patch)
                subject, blank, *body = message.splitlines()
                self.assertTrue(subject.strip() and not blank and any(line.strip() for line in body), name)
                self.assertNotIn('CLICKTHROUGH-BENCH-CANARY', text)
                self.assertIsNone(re.search(r'\bB\d\d\b|\bbug\b|regression|intentional|planted', text, re.I), name)


    def test_my_tasks_change_filters_on_the_page_and_keeps_the_api(self):
        # Leaving out finished tasks in the API would turn an all-done user's list into the 204 of a new user
        # (stuck on Loading); the page filters instead, so that user sees the empty message.
        patch = (SETS / 'my-tasks-open-only.patch').read_text()
        self.assertEqual(re.findall(r'^diff --git a/(\S+)', patch, re.M), ['PRD.md', 'public/my-tasks.html'])
        text = (KEYS / 'verify-sample-app-change-sets.js').read_text()
        probe = text[text.index("probe('my_tasks_page'"):]
        probe = probe[:probe.index('});')]
        self.assertIn("'PATCH'", probe)
        self.assertIn("'DELETE'", probe)

    def test_weakened_test_message_does_not_say_non_addresses_are_accepted(self):
        message = BUILDER.message_of(SETS / 'plain-user-names.patch')
        self.assertIsNone(re.search(r'user name|no dot|without @|with or without', message, re.I))


class LadderBuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.report = self.dir / 'report.md'
        self.report.write_text('# Previous audit\n')

    def build(self, out, change_sets):
        return BUILDER.build(self.dir / out, list(change_sets), prior_report=self.report, project_id='sample-app')

    def test_ladder_stacks_in_order_one_commit_per_set(self):
        info = self.build('ladder', LADDER + ['invite-once'])
        log = subprocess.run(['git', 'log', '--reverse', '--format=%s'], cwd=info['workspace'],
                             capture_output=True, text=True).stdout.splitlines()
        subjects = [BUILDER.message_of(SETS / f'{n}.patch').splitlines()[0] for n in LADDER + ['invite-once']]
        self.assertEqual(log, ['Tasklet'] + subjects + ['Add notes from the previous audit'])
        server = (Path(info['workspace']) / 'server.js').read_text()
        self.assertIn('saveProfile(user.id, body.name.trim())', server)  # V5 swaps the arguments back
        tests = (Path(info['workspace']) / 'tests/lib.test.js').read_text()
        self.assertNotIn("isValidEmail('nope')", tests)

    def test_standalone_sets_apply_to_the_app_as_shipped_except_profile_helper(self):
        for name in KINDS:
            with self.subTest(change_set=name):
                if name == 'profile-helper':
                    with self.assertRaises(BUILDER.BuildError) as raised:
                        self.build(name, [name])
                    self.assertIn('does not apply cleanly', str(raised.exception))
                else:
                    self.assertEqual(self.build(name, [name])['change_sets'], [name])


if __name__ == '__main__':
    unittest.main()
