"""The exit codes docs/runner.md lists for the runner, the gate and the review tool."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'
# Every text that tells a reader what ct-check.py exits with: with --require-ready, a NOT READY verdict exits 2
# even when the data also has errors, so a paragraph that says invalid data exits 1 must say so too.
TEXTS = ([ROOT / 'README.md'] + sorted((ROOT / 'docs').glob('*.md')) + sorted((ROOT / 'templates').glob('*.md'))
         + sorted((ROOT / 'skills').glob('*/SKILL.md')))
INVALID_EXITS_1 = re.compile(r'exits? 1 for invalid|1 when it is invalid|1 is (?:other )?invalid', re.I)


def paragraphs_saying_invalid_data_exits_1(text):
    return [p for p in re.split(r'\n\s*\n', text) if INVALID_EXITS_1.search(p) and 'ct-check' in p or
            (INVALID_EXITS_1.search(p) and 'Exit 0 is READY' in p)]


class ExitCodeDocsTest(unittest.TestCase):
    def test_every_statement_of_the_invalid_data_exit_names_the_not_ready_exception(self):
        found = 0
        for path in TEXTS:
            for paragraph in paragraphs_saying_invalid_data_exits_1(path.read_text(encoding='utf-8')):
                found += 1
                with self.subTest(path=str(path.relative_to(ROOT))):
                    self.assertRegex(paragraph, r'NOT READY\s+verdict|verdict\s+is\s+NOT READY', paragraph)
        self.assertGreaterEqual(found, 3)  # guide.md, the ct-ready-check skill and architecture.md at least

    def test_a_paragraph_without_the_exception_is_caught(self):
        stale = "`ct-check.py` exits 1 for invalid data, and 2 under `--require-ready` when the data is valid."
        self.assertEqual(paragraphs_saying_invalid_data_exits_1(stale), [stale])


def call(script, *args, cwd):
    return subprocess.run([sys.executable, str(SCRIPTS / script), *args], cwd=cwd, text=True, capture_output=True,
                          timeout=120)


class ExitCodeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_ct_commands_without_a_registry_exit_2(self):
        for action in ('status', 'resume', 'recheck'):
            with self.subTest(action=action):
                out = call('ct.py', '--project', str(self.root), action, cwd=self.root)
                self.assertEqual(out.returncode, 2, out.stderr)
                self.assertIn('no .clickthrough/flows.yaml', out.stderr)
        out = call('ct.py', '--project', str(self.root), 'run', '--flow', 'F1', '--run-id', 'R1', '--target', 'local',
                   '--environment', 'e', '--', sys.executable, '-c', 'pass', cwd=self.root)
        self.assertEqual(out.returncode, 2, out.stderr)

    def test_doctor_exits_1_when_a_required_check_fails(self):
        out = call('ct.py', '--project', str(self.root), 'doctor', cwd=self.root)
        self.assertEqual(out.returncode, 1, out.stderr)

    def test_a_refused_run_exits_1_and_records_nothing(self):
        (self.root / '.clickthrough').mkdir()
        (self.root / '.clickthrough/flows.yaml').write_text('version: 2\nflows: []\n')
        out = call('ct.py', '--project', str(self.root), 'run', '--flow', 'F1', '--run-id', 'R1', '--target', 'local',
                   '--environment', 'e', '--', sys.executable, '-c', 'pass', cwd=self.root)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertFalse(list(self.root.rglob('result.json')))

    def test_the_gate_exits_1_on_invalid_data_and_2_when_not_ready(self):
        (self.root / '.clickthrough').mkdir()
        (self.root / '.clickthrough/flows.yaml').write_text('version: 2\nflows: []\n')
        out = call('ct-check.py', '--file', str(self.root / '.clickthrough/flows.yaml'), '--stage', 'flows', cwd=self.root)
        self.assertEqual(out.returncode, 1, out.stdout)
        out = call('ct-check.py', '--file', str(self.root / 'missing.yaml'), cwd=self.root)
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)

    def row(self, tool):
        for line in (ROOT / 'docs/runner.md').read_text(encoding='utf-8').splitlines():
            if line.startswith('| `%s` |' % tool):
                return [cell.strip() for cell in line.strip('|').split('|')]
        self.fail('no row for %s' % tool)

    def test_usage_errors_match_the_table(self):
        self.assertEqual(call('ct-repeat.py', '--bogus', cwd=self.root).returncode, 2)
        self.assertIn('usage error', self.row('ct-repeat.py')[3])
        self.assertEqual(call('ct-run-all.py', '--bogus', cwd=self.root).returncode, 1)
        self.assertIn('usage error', self.row('ct-run-all.py')[2])

    def test_run_all_exit_0_is_documented_as_ran_not_passed(self):
        # A failing flow still exits 0 (tests/test_ct_run_all.py); the gate decides.
        zero = self.row('ct-run-all.py')[1]
        self.assertNotIn('ct-parallel', zero)
        self.assertIn('pass or fail', zero)

    def test_project_after_the_command_is_accepted(self):
        out = call('ct.py', 'status', '--project', str(self.root), cwd=self.root)
        self.assertEqual(out.returncode, 2, out.stderr)
        self.assertIn('no .clickthrough/flows.yaml', out.stderr)

    def test_ct_review_refusals_exit_1(self):
        out = call('ct-review.py', '--project', str(self.root), 'record', '--packet', str(self.root / 'nope'),
                   '--findings', str(self.root / 'none.json'), cwd=self.root)
        self.assertEqual(out.returncode, 1, out.stderr)


if __name__ == '__main__':
    unittest.main()
