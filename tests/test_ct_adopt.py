"""scripts/ct-adopt.py: find existing tests, match them to flows, and turn their reports into assertions."""
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'scripts' / 'ct-adopt.py'
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import assertion_problem, evidence_errors, identity  # noqa: E402

spec = importlib.util.spec_from_file_location('ct_adopt', SCRIPT)
adopt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adopt)

GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME='Test Fixture', GIT_AUTHOR_EMAIL='fixture@example.com',
               GIT_COMMITTER_NAME='Test Fixture', GIT_COMMITTER_EMAIL='fixture@example.com')

PLAYWRIGHT_SPEC = """import { test, expect } from '@playwright/test';

test.describe('Projects', () => {
  test('owner adds a task from the project page', async ({ page }) => {
    await page.goto('/projects/demo');
    await page.getByTestId('add-task').click();
    await page.getByText('Buy milk');
  });
  test.skip('archives a project', async ({ page }) => {
    await page.goto('/archive');
  });
});

test('login rejects a wrong password (50% of cases)', async ({ page }) => {
  await page.goto('/login');
});
"""

PYTEST_FILE = """import pytest


def test_health():
    assert True


class TestCheckout:
    def test_pay_with_card(self, client):
        client.post('/api/checkout')

    async def test_empty_cart(self, client):
        client.get('/cart')


def helper():
    def test_not_collected():
        pass
"""

JEST_FILE = """describe('Cart', () => {
  describe('when empty', () => {
    it('shows the empty message', () => {
      expect(render('/cart')).toContain('Your cart is empty');
    });
  });
  it('adds an item', () => {});
});
/abc/.test("not a test");
"""

FLOWS = {
    'version': 2,
    'surfaces': [
        {'id': 'S001', 'name': 'Project page', 'location': '/projects/:id', 'covers': ['/projects/*', 'src/app/projects/*']},
        {'id': 'S002', 'name': 'Cart page', 'location': '/cart', 'covers': ['GET /api/cart*']},
        {'id': 'S003', 'name': 'Settings page', 'location': '/settings', 'covers': []},
        {'id': 'S004', 'name': 'Health check', 'location': '/health', 'excluded': 'not for users'},
    ],
    'flows': [
        {'id': 'F001', 'title': 'Owner adds a task from the project page', 'surfaces': ['S001'], 'test_file': None,
         'steps': [{'do': 'Click add task', 'see': 'Buy milk in the task list'}]},
        {'id': 'F002', 'title': 'Shopper views the empty cart', 'surfaces': ['S002'], 'test_file': ''},
        {'id': 'F003', 'title': 'Already has a test', 'surfaces': ['S001'], 'test_file': 'clickthrough-tests/F003.py'},
    ],
}


def make(root, files):
    for rel, content in files.items():
        path = Path(root) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


def tree(root):
    return sorted((str(p.relative_to(root)), p.read_bytes()) for p in Path(root).rglob('*') if p.is_file())


def cli(*args, cwd=None):
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd, text=True, capture_output=True, timeout=60)


def junit(*cases, root='testsuite'):
    body = ''.join(cases)
    return f'<?xml version="1.0"?><{root}>{body}</{root}>' if root == 'testsuites' else f'<?xml version="1.0"?><testsuite>{body}</testsuite>'


class TempProject(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()


class ScanTest(TempProject):
    def scan(self):
        result = cli('scan', '--project', str(self.root), '--json')
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def entry(self, data, path):
        return next(e for e in data['files'] if e['path'] == path)

    def test_playwright_typescript_layout(self):
        make(self.root, {'playwright.config.ts': "export default { testDir: './e2e' };\n",
                         'e2e/projects.spec.ts': PLAYWRIGHT_SPEC,
                         'package.json': json.dumps({'devDependencies': {'@playwright/test': '1.0.0'}})})
        data = self.scan()
        entry = self.entry(data, 'e2e/projects.spec.ts')
        self.assertEqual(entry['runner'], 'playwright')
        names = [c['name'] for c in entry['cases']]
        self.assertEqual(names, ['Projects owner adds a task from the project page', 'Projects archives a project',
                                 'login rejects a wrong password (50% of cases)'])
        self.assertEqual([c['skipped'] for c in entry['cases']], [False, True, False])
        self.assertEqual(entry['commands']['file'], 'npx playwright test e2e/projects.spec.ts')
        case_command = entry['cases'][2]['command']
        self.assertIn("-g 'login rejects a wrong password \\(50% of cases\\)'", case_command)

    def test_pytest_layout_with_classes_and_ignored_nested_helpers(self):
        make(self.root, {'pytest.ini': '[pytest]\ntestpaths = tests\n', 'tests/test_shop.py': PYTEST_FILE,
                         'tests/helpers.py': 'def test_looking_but_not_a_test_file(): pass\n'})
        data = self.scan()
        entry = self.entry(data, 'tests/test_shop.py')
        self.assertEqual(entry['runner'], 'pytest')
        self.assertEqual([c['name'] for c in entry['cases']],
                         ['test_health', 'TestCheckout::test_pay_with_card', 'TestCheckout::test_empty_cart'])
        self.assertEqual(entry['cases'][1]['command'], 'python3 -m pytest tests/test_shop.py::TestCheckout::test_pay_with_card')
        self.assertIn('pytest.ini', entry['evidence'])
        self.assertEqual(len(data['files']), 1)

    def test_jest_layout_nests_describe_names_and_ignores_regex_test_calls(self):
        make(self.root, {'package.json': json.dumps({'devDependencies': {'jest': '29'}}),
                         'src/cart.test.js': JEST_FILE})
        data = self.scan()
        entry = self.entry(data, 'src/cart.test.js')
        self.assertEqual(entry['runner'], 'jest')
        self.assertEqual([c['name'] for c in entry['cases']],
                         ['Cart when empty shows the empty message', 'Cart adds an item'])
        self.assertTrue(entry['commands']['file'].startswith('npx jest src/cart.test.js'))

    def test_vitest_is_chosen_by_import_or_config_and_not_confused_with_jest(self):
        make(self.root, {'package.json': json.dumps({'devDependencies': {'jest': '29', 'vitest': '1'}}),
                         'a.test.ts': "import { it } from 'vitest';\nit('a works', () => {});\n",
                         'b.test.ts': "it('b works', () => {});\n"})
        data = self.scan()
        self.assertEqual(self.entry(data, 'a.test.ts')['runner'], 'vitest')
        self.assertEqual(self.entry(data, 'b.test.ts')['runner'], 'jest')
        self.assertIn('vitest run a.test.ts', self.entry(data, 'a.test.ts')['commands']['file'])

    def test_cypress_go_and_rspec(self):
        make(self.root, {'cypress.config.ts': 'export default {};\n',
                         'cypress/e2e/login.cy.ts': "describe('Login', () => {\n  it('signs in', () => {});\n});\n",
                         'go.mod': 'module example.test/app\n',
                         'api/cart_test.go': 'package api\nfunc TestAddItem(t *testing.T) {}\nfunc TestHelperNotATest(x int) {}\n',
                         'spec/spec_helper.rb': '',
                         'spec/features/cart_spec.rb': "RSpec.describe 'Cart' do\n  context 'empty' do\n    it 'says so' do\n    end\n  end\nend\n"})
        data = self.scan()
        cy = self.entry(data, 'cypress/e2e/login.cy.ts')
        self.assertEqual((cy['runner'], cy['cases'][0]['name'], cy['cases'][0]['command']), ('cypress', 'Login signs in', None))
        self.assertEqual(cy['commands']['file'], 'npx cypress run --spec cypress/e2e/login.cy.ts')
        go = self.entry(data, 'api/cart_test.go')
        self.assertEqual([c['name'] for c in go['cases']], ['TestAddItem'])
        self.assertEqual(go['cases'][0]['command'], "go test -run '^(TestAddItem)$' ./api")
        rb = self.entry(data, 'spec/features/cart_spec.rb')
        self.assertEqual(rb['cases'][0]['name'], 'Cart empty says so')
        self.assertEqual(rb['cases'][0]['command'], 'bundle exec rspec spec/features/cart_spec.rb:3')

    def test_nested_config_is_passed_to_the_runner(self):
        make(self.root, {'apps/web/playwright.config.ts': "export default { testDir: 'e2e' };\n",
                         'apps/web/e2e/a.spec.ts': "import { test } from '@playwright/test';\ntest('a', async () => {});\n"})
        entry = self.entry(self.scan(), 'apps/web/e2e/a.spec.ts')
        self.assertEqual(entry['commands']['file'], 'npx playwright test -c apps/web/playwright.config.ts apps/web/e2e/a.spec.ts')

    def test_dependency_folders_symlinks_and_own_folders_are_not_scanned(self):
        make(self.root, {'pytest.ini': '[pytest]\n', 'node_modules/x/test_dep.py': 'def test_dep(): pass\n',
                         'clickthrough-tests/test_own.py': 'def test_own(): pass\n', 'tests/test_ok.py': 'def test_ok(): pass\n'})
        outside = Path(self.tmp.name + '-outside')
        outside.mkdir()
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / 'test_far.py').write_text('def test_far(): pass\n')
        os.symlink(outside / 'test_far.py', self.root / 'tests/test_link.py')
        self.assertEqual([e['path'] for e in self.scan()['files']], ['tests/test_ok.py'])

    def test_malformed_package_json_is_a_warning_not_a_crash(self):
        make(self.root, {'package.json': '{not json', 'tests/test_ok.py': 'def test_ok(): pass\n'})
        data = self.scan()
        self.assertTrue(any('package.json' in w for w in data['warnings']))
        self.assertEqual(len(data['files']), 1)

    def test_scan_states_it_is_static_and_writes_nothing(self):
        make(self.root, {'tests/test_ok.py': 'def test_ok(): pass\n'})
        before = tree(self.root)
        text = cli('scan', '--project', str(self.root))
        self.assertEqual(text.returncode, 0)
        self.assertIn('parsed statically', text.stdout)
        self.assertIn('can be missed', text.stdout)
        self.assertIn('parsed statically', self.scan()['note'])
        self.assertEqual(tree(self.root), before)

    def test_js_test_file_without_any_runner_is_reported_unassigned(self):
        make(self.root, {'x.test.js': "it('x', () => {});\n"})
        data = self.scan()
        self.assertEqual((data['files'], data['unassigned']), ([], ['x.test.js']))


class ProposeTest(TempProject):
    def setUp(self):
        super().setUp()
        make(self.root, {'playwright.config.ts': "export default { testDir: './e2e' };\n",
                         'e2e/projects.spec.ts': PLAYWRIGHT_SPEC,
                         'package.json': json.dumps({'devDependencies': {'jest': '29'}}),
                         'src/cart.test.js': JEST_FILE,
                         'tests/test_unrelated.py': "def test_math():\n    assert 1 + 1 == 2\n",
                         '.clickthrough/flows.yaml': yaml.safe_dump(FLOWS, sort_keys=False)})

    def propose(self, *extra):
        result = cli('propose', '--project', str(self.root), '--json', *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_route_text_and_word_evidence_is_shown_with_a_confidence(self):
        proposals = self.propose()
        mine = next(p for p in proposals if p['target']['id'] == 'F001')
        self.assertEqual(mine['test']['file'], 'e2e/projects.spec.ts')
        self.assertEqual(mine['confidence'], 'high')
        evidence = ' '.join(mine['evidence'])
        self.assertIn("route '/projects/demo' which matches S001", evidence)
        self.assertIn('add task', evidence)
        self.assertIn('share words', evidence)
        self.assertEqual(mine['test']['cases'], ['Projects owner adds a task from the project page'])
        self.assertEqual(mine['status'], 'proposed')

    def test_covers_glob_matches_the_test_file_path(self):
        make(self.root, {'src/app/projects/page.test.js': "it('renders a page', () => {});\n"})
        proposals = self.propose()
        hit = next(p for p in proposals if p['test']['file'] == 'src/app/projects/page.test.js')
        self.assertTrue(any("matches covers glob 'src/app/projects/*'" in e for e in hit['evidence']))

    def test_flows_with_a_test_file_and_excluded_surfaces_are_not_targets_and_unrelated_tests_do_not_match(self):
        proposals = self.propose()
        ids = {p['target']['id'] for p in proposals}
        self.assertNotIn('F003', ids)
        self.assertNotIn('S004', ids)
        self.assertNotIn('tests/test_unrelated.py', {p['test']['file'] for p in proposals})

    def test_uncovered_surface_is_proposed_as_a_surface_target_and_covered_one_is_not(self):
        make(self.root, {'e2e/settings.spec.ts': "import { test } from '@playwright/test';\ntest('opens', async ({ page }) => { await page.goto('/settings'); });\n"})
        proposals = self.propose()
        surface = [p for p in proposals if p['target']['kind'] == 'surface']
        self.assertEqual([(p['target']['id'], p['test']['file']) for p in surface], [('S003', 'e2e/settings.spec.ts')])
        self.assertNotIn('S001', {p['target']['id'] for p in proposals})

    def test_cart_test_matches_the_cart_flow_by_route_and_title_words(self):
        proposals = self.propose()
        cart = next(p for p in proposals if p['target']['id'] == 'F002')
        self.assertEqual(cart['test']['file'], 'src/cart.test.js')
        self.assertIn('Cart when empty shows the empty message', cart['test']['cases'])

    def test_writes_only_the_proposal_file_and_never_edits_flows_or_marks_passed(self):
        flows = (self.root / '.clickthrough/flows.yaml').read_bytes()
        before = {k: v for k, v in tree(self.root) if k != '.clickthrough/adopt-proposals.yaml'}
        result = cli('propose', '--project', str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Nothing was marked passed', result.stdout)
        self.assertEqual((self.root / '.clickthrough/flows.yaml').read_bytes(), flows)
        after = {k: v for k, v in tree(self.root) if k != '.clickthrough/adopt-proposals.yaml'}
        self.assertEqual(before, after)
        written = yaml.safe_load((self.root / adopt.PROPOSALS).read_text())
        self.assertTrue(written['proposals'])
        self.assertTrue(all(p['status'] == 'proposed' for p in written['proposals']))
        self.assertNotIn('pass', json.dumps(written['proposals']).replace('password', ''))

    def test_no_write_leaves_the_project_untouched(self):
        before = tree(self.root)
        self.propose('--no-write')
        self.assertEqual(tree(self.root), before)

    def test_rerun_keeps_ids_and_decisions(self):
        cli('propose', '--project', str(self.root))
        path = self.root / adopt.PROPOSALS
        data = yaml.safe_load(path.read_text())
        first = data['proposals'][0]
        first['status'] = 'accepted'
        path.write_text(yaml.safe_dump(data))
        cli('propose', '--project', str(self.root))
        again = {p['id']: p for p in yaml.safe_load(path.read_text())['proposals']}
        self.assertEqual(again[first['id']]['status'], 'accepted')
        self.assertEqual(len(again), len(data['proposals']))

    def test_decided_proposal_that_no_longer_matches_is_kept_and_marked_stale(self):
        cli('propose', '--project', str(self.root))
        path = self.root / adopt.PROPOSALS
        data = yaml.safe_load(path.read_text())
        data['proposals'][0]['status'] = 'accepted'
        gone = data['proposals'][0]['test']['file']
        path.write_text(yaml.safe_dump(data))
        (self.root / gone).unlink()
        cli('propose', '--project', str(self.root))
        kept = next(p for p in yaml.safe_load(path.read_text())['proposals'] if p['id'] == data['proposals'][0]['id'])
        self.assertIn('stale', kept)

    def test_malformed_inputs_give_clean_errors_and_do_not_overwrite(self):
        (self.root / '.clickthrough/flows.yaml').write_text('flows: [unclosed')
        result = cli('propose', '--project', str(self.root))
        self.assertEqual(result.returncode, 1)
        self.assertIn('ct-adopt: error:', result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(FLOWS))
        (self.root / adopt.PROPOSALS).write_text('proposals: 5\n')
        result = cli('propose', '--project', str(self.root))
        self.assertEqual((result.returncode, (self.root / adopt.PROPOSALS).read_text()), (1, 'proposals: 5\n'))
        self.assertNotIn('Traceback', result.stderr)

    def test_planted_temp_name_link_is_not_followed(self):
        """Sweep N02: a repository-planted .clickthrough/adopt-proposals.yaml.tmp link overwrote a file outside."""
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        victim = outside / 'victim.txt'
        victim.write_text('ORIGINAL\n')
        planted = self.root / '.clickthrough/adopt-proposals.yaml.tmp'
        planted.symlink_to(victim)
        result = cli('propose', '--project', str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(victim.read_text(), 'ORIGINAL\n')
        self.assertTrue(planted.is_symlink())
        self.assertFalse((self.root / adopt.PROPOSALS).is_symlink())
        self.assertTrue(yaml.safe_load((self.root / adopt.PROPOSALS).read_text())['proposals'])
        self.assertEqual(sorted(p.name for p in (self.root / '.clickthrough').iterdir()),
                         ['adopt-proposals.yaml', 'adopt-proposals.yaml.tmp', 'flows.yaml'])

    def test_proposals_file_or_folder_that_is_a_link_is_refused(self):
        """Sweep N02: never write through .clickthrough/ or adopt-proposals.yaml when either is a link."""
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        (outside / 'elsewhere.yaml').write_text('KEEP\n')
        (self.root / adopt.PROPOSALS).symlink_to(outside / 'elsewhere.yaml')
        result = cli('propose', '--project', str(self.root))
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('symbolic link', result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        self.assertTrue((self.root / adopt.PROPOSALS).is_symlink())
        self.assertEqual((outside / 'elsewhere.yaml').read_text(), 'KEEP\n')
        (self.root / adopt.PROPOSALS).unlink()
        real = self.root / '.clickthrough'
        shutil.move(str(real), str(outside / 'ct'))
        real.symlink_to(outside / 'ct', target_is_directory=True)
        before = sorted(p.name for p in (outside / 'ct').iterdir())
        result = cli('propose', '--project', str(self.root))
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('.clickthrough is a symbolic link', result.stderr)
        self.assertEqual(sorted(p.name for p in (outside / 'ct').iterdir()), before)

    def test_missing_registry_is_a_clean_error(self):
        (self.root / '.clickthrough/flows.yaml').unlink()
        result = cli('propose', '--project', str(self.root))
        self.assertEqual(result.returncode, 1)
        self.assertIn('flows.yaml', result.stderr)


class WrapTest(TempProject):
    def setUp(self):
        super().setUp()
        make(self.root, {'playwright.config.ts': "export default { testDir: './e2e' };\n",
                         'e2e/projects.spec.ts': PLAYWRIGHT_SPEC,
                         'cypress.config.ts': 'export default {};\n',
                         'cypress/e2e/cart.cy.ts': "describe('Cart', () => {\n  it('is empty', () => {\n    cy.visit('/cart');\n  });\n});\n",
                         '.clickthrough/flows.yaml': yaml.safe_dump(FLOWS, sort_keys=False)})
        cli('propose', '--project', str(self.root))
        self.path = self.root / adopt.PROPOSALS
        self.data = yaml.safe_load(self.path.read_text())

    def accept(self, test_file, status='accepted'):
        for p in self.data['proposals']:
            if p['test']['file'] == test_file:
                p['status'] = status
                found = p
        self.path.write_text(yaml.safe_dump(self.data))
        return found

    def test_proposal_must_be_accepted_first(self):
        pid = next(p['id'] for p in self.data['proposals'] if p['test']['runner'] == 'playwright')
        result = cli('wrap', '--project', str(self.root), '--proposal', pid)
        self.assertEqual(result.returncode, 1)
        self.assertIn('accepted', result.stderr)
        self.assertEqual(result.stdout, '')

    def test_script_runs_the_test_with_a_reporter_and_converts_with_a_start_time(self):
        proposal = self.accept('e2e/projects.spec.ts')
        result = cli('wrap', '--project', str(self.root), '--proposal', proposal['id'], '--script')
        self.assertEqual(result.returncode, 0, result.stderr)
        script = result.stdout
        self.assertIn('npx playwright test e2e/projects.spec.ts --reporter=junit', script)
        self.assertIn('PLAYWRIGHT_JUNIT_OUTPUT_FILE="$REPORT"', script)
        self.assertIn('STARTED=$(date +%s)', script)
        self.assertIn('from-junit "$REPORT" --since "$STARTED" --out "$CT_ASSERTIONS_FILE"', script)
        self.assertIn('exit "$CODE"', script)
        self.assertIn('persisted/side_effects', script)
        self.assertNotIn('ct.py run --flow F001 --run-id', script)  # the steps come only without --script
        syntax = subprocess.run(['bash', '-n'], input=script, text=True, capture_output=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

    def test_guide_gives_the_ct_run_command_and_the_limits(self):
        proposal = self.accept('e2e/projects.spec.ts')
        result = cli('wrap', '--project', str(self.root), '--proposal', proposal['id'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('ct.py run --flow F001', result.stdout)
        self.assertIn('-- bash clickthrough-tests/F001-adopted.sh', result.stdout)
        self.assertIn('does not prove', result.stdout)
        self.assertIn('probes', result.stdout)

    def test_case_selection_and_unknown_case(self):
        proposal = self.accept('e2e/projects.spec.ts')
        name = 'Projects owner adds a task from the project page'
        ok = cli('wrap', '--project', str(self.root), '--proposal', proposal['id'], '--case', name, '--script')
        self.assertIn("-g 'Projects owner adds a task from the project page'", ok.stdout)
        bad = cli('wrap', '--project', str(self.root), '--proposal', proposal['id'], '--case', 'no such case')
        self.assertEqual(bad.returncode, 1)

    def test_cypress_single_case_is_refused(self):
        proposal = self.accept('cypress/e2e/cart.cy.ts')
        result = cli('wrap', '--project', str(self.root), '--proposal', proposal['id'], '--case', 'Cart is empty')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Cypress', result.stderr)
        whole = cli('wrap', '--project', str(self.root), '--proposal', proposal['id'], '--script')
        self.assertIn('--reporter junit --reporter-options', whole.stdout)
        self.assertIn('mochaFile="$REPORT",toConsole=false', whole.stdout)

    def test_surface_proposal_needs_a_flow(self):
        surface = {'id': 'P900', 'target': {'kind': 'surface', 'id': 'S003', 'title': 'Settings page'},
                   'test': {'file': 'e2e/projects.spec.ts', 'runner': 'playwright', 'cases': []},
                   'status': 'accepted', 'confidence': 'low', 'score': 2, 'evidence': []}
        self.data['proposals'].append(surface)
        self.path.write_text(yaml.safe_dump(self.data))
        result = cli('wrap', '--project', str(self.root), '--proposal', 'P900', '--script')
        self.assertEqual(result.returncode, 1)
        self.assertIn('--flow', result.stderr)
        ok = cli('wrap', '--project', str(self.root), '--proposal', 'P900', '--flow', 'F001', '--script')
        self.assertEqual(ok.returncode, 0, ok.stderr)
        missing = cli('wrap', '--project', str(self.root), '--proposal', 'P900', '--flow', 'F404', '--script')
        self.assertEqual(missing.returncode, 1)

    def test_wrapper_removes_an_old_report_before_running(self):
        proposal = self.accept('e2e/projects.spec.ts')
        script = cli('wrap', '--project', str(self.root), '--proposal', proposal['id'], '--script').stdout
        lines = script.splitlines()
        run_line = next(i for i, line in enumerate(lines) if line.startswith('PLAYWRIGHT_JUNIT_OUTPUT_FILE'))
        remove = [i for i, line in enumerate(lines) if line.startswith('rm -f "$REPORT"')]
        # A test command that writes no report, with a passing report from an earlier run (written this
        # second, so neither the file time nor a whole-second start time can tell them apart).
        lines[run_line] = 'true'
        script = '\n'.join(lines).replace('python3 .clickthrough', f'{shlex.quote(sys.executable)} .clickthrough') + '\n'
        bin_dir = self.root / '.clickthrough/bin'
        bin_dir.mkdir(parents=True, exist_ok=True)
        for name in ('ct-adopt.py', 'ct_core.py'):
            shutil.copy2(ROOT / 'scripts' / name, bin_dir / name)
        evidence = self.root / 'evidence'
        evidence.mkdir()
        (evidence / 'adopt-report.xml').write_text(junit('<testcase name="from an earlier run"/>'))
        out = self.root / 'assertions.json'
        result = subprocess.run(['bash', '-c', script], cwd=self.root, text=True, capture_output=True, timeout=60,
                                env=dict(os.environ, CT_ASSERTIONS_FILE=str(out), CT_EVIDENCE_DIR=str(evidence)))
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn('report not found', result.stderr)
        self.assertFalse(out.exists())
        self.assertTrue(remove and remove[0] < run_line)

    def test_go_wrapper_redirects_json_to_the_report(self):
        make(self.root, {'go.mod': 'module example.test/app\n', 'api/cart_test.go': 'package api\nfunc TestAddItem(t *testing.T) {}\n'})
        cli('propose', '--project', str(self.root))
        entry = {'e': next(e for e in adopt.scan(self.root)['files'] if e['runner'] == 'go')}['e']
        script = adopt.wrapper_script(entry, None, 'F002', [], [])
        self.assertIn('go test -count=1 -json -run \'^(TestAddItem)$\' ./api > "$REPORT"', script)
        self.assertIn('from-json "$REPORT"', script)


class ConvertTest(TempProject):
    def report(self, text, name='report.xml', age=0):
        path = self.root / name
        path.write_text(text)
        if age:
            stamp = time.time() - age
            os.utime(path, (stamp, stamp))
        return path

    def convert(self, path, kind='from-junit', since=None, *extra):
        out = self.root / 'assertions.json'
        since = since if since is not None else str(time.time() - 60)
        result = cli(kind, str(path), '--since', since, '--out', str(out), *extra)
        data = json.loads(out.read_text()) if out.exists() else None
        return result, data

    def test_passes_failures_and_errors_become_honest_assertions(self):
        xml = junit('<testcase classname="a" name="adds a task" time="0.1"/>',
                    '<testcase classname="a" name="saves"><failure message="expected 1 got 2">trace</failure></testcase>',
                    '<testcase classname="a" name="loads"><error message="TimeoutError: page.goto">trace</error></testcase>')
        result, data = self.convert(self.report(xml))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(data, [
            {'expected': 'adds a task', 'observed': 'passed', 'passed': True},
            {'expected': 'saves', 'observed': 'failed: expected 1 got 2: trace', 'passed': False},
            {'expected': 'loads', 'observed': 'error: TimeoutError: page.goto: trace', 'passed': False}])
        self.assertIsNone(assertion_problem(data))

    def test_a_short_message_attribute_keeps_the_cause_from_the_body(self):
        body = ("ImportError while importing test module 'tests/test_cart.py'.\n"
                'Hint: make sure your test modules/packages have valid Python names.\nTraceback:\n'
                + '    frame line\n' * 40 + "E   ModuleNotFoundError: No module named 'payments'\n")
        xml = junit(f'<testcase classname="" name="test_cart"><error message="collection failure">{body}</error></testcase>',
                    '<testcase name="b"><failure message="test failed">[Error: test failed] {\n  code: 1\n}</failure></testcase>',
                    '<testcase name="c"><failure message="expected 1 got 2">expected 1 got 2</failure></testcase>')
        _, data = self.convert(self.report(xml))
        self.assertTrue(data[0]['observed'].startswith('error: collection failure: ImportError while importing'))
        self.assertIn("ModuleNotFoundError: No module named 'payments'", data[0]['observed'])
        self.assertEqual(data[1]['observed'], 'failed: test failed: [Error: test failed] { ... code: 1')
        self.assertEqual(data[2]['observed'], 'failed: expected 1 got 2')  # nothing repeated

    def test_testsuites_root_and_case_ids(self):
        xml = junit('<testsuite><testcase name="t1"/></testsuite><testsuite><testcase name="t2"/></testsuite>', root='testsuites')
        result, data = self.convert(self.report(xml), 'from-junit', None, '--case-id', 'S001-C01', '--check-id', 'Q01')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([a['expected'] for a in data], ['t1', 't2'])
        self.assertEqual(data[0]['case_ids'], ['S001-C01'])
        self.assertEqual(data[0]['check_ids'], ['Q01'])
        self.assertIsNone(assertion_problem(data))

    def test_zero_tests_is_refused_and_nothing_is_written(self):
        for xml in (junit(), '<testsuites tests="0"/>'):
            result, data = self.convert(self.report(xml))
            self.assertEqual(result.returncode, 3)
            self.assertIn('zero tests', result.stderr)
            self.assertIsNone(data)

    def test_skipped_only_is_refused_even_with_allow_skips(self):
        xml = junit('<testcase name="a"><skipped/></testcase>', '<testcase name="b"><skipped message="later"/></testcase>')
        for extra in ((), ('--allow-skips',)):
            result, data = self.convert(self.report(xml), 'from-junit', None, *extra)
            self.assertEqual(result.returncode, 3)
            self.assertIn('skipped', result.stderr)
            self.assertIsNone(data)

    def test_skipped_tests_are_not_passes_unless_left_out_on_request(self):
        xml = junit('<testcase name="a"/>', '<testcase name="b"><skipped/></testcase>')
        _, data = self.convert(self.report(xml))
        self.assertEqual([(a['expected'], a['passed']) for a in data], [('a', True), ('b', False)])
        self.assertIn('did not run', data[1]['observed'])
        result, data = self.convert(self.report(xml), 'from-junit', None, '--allow-skips')
        self.assertEqual([a['expected'] for a in data], ['a'])
        self.assertIn('1 skipped', result.stderr)

    def test_pytest_xfail_is_an_expected_failure_never_a_pass_or_a_skip(self):
        # As pytest --junitxml writes them: xfail, non-strict xpass (a plain pass), strict xpass (a failure).
        xml = junit('<testcase classname="t" name="test_ok"/>',
                    '<testcase classname="t" name="test_known_bug"><skipped type="pytest.xfail" message="bug 12" /></testcase>',
                    '<testcase classname="t" name="test_xpass"/>',
                    '<testcase classname="t" name="test_xpass_strict"><failure message="[XPASS(strict)] fixed now" /></testcase>',
                    '<testcase classname="t" name="test_later"><skipped type="pytest.skip" message="not today">t.py:3: not today</skipped></testcase>')
        for extra in ((), ('--allow-skips',)):
            with self.subTest(extra):
                result, data = self.convert(self.report(xml), 'from-junit', None, *extra)
                self.assertEqual(result.returncode, 0, result.stderr)
                by = {a['expected']: a for a in data}
                self.assertFalse(by['test_known_bug']['passed'])
                self.assertEqual(by['test_known_bug']['observed'],
                                 'expected failure (xfail): pytest reports it as expected to fail, not as passed: bug 12')
                self.assertTrue(by['test_xpass']['passed'])
                self.assertFalse(by['test_xpass_strict']['passed'])
                self.assertIn('XPASS(strict)', by['test_xpass_strict']['observed'])
                self.assertEqual('test_later' in by, not extra)
                self.assertIn('1 skipped', result.stderr)
                self.assertIn('1 expected failure(s) (xfail), counted as not passed', result.stderr)
        # A report of only expected failures ran, so it is converted (all not passed), not refused as skipped.
        result, data = self.convert(self.report(junit('<testcase name="a"><skipped type="pytest.xfail"/></testcase>')))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([a['passed'] for a in data], [False])

    def test_pytest_xfail_marked_notrun_is_never_dropped_and_claims_neither_way(self):
        # pytest writes xfail(run=False) as message="[NOTRUN] <reason>", but an xfail that ran and failed with
        # a reason the author began with "[NOTRUN]" is written byte for byte the same. Unsure whether it ran,
        # so it stays not passed, says it may not have run, and --allow-skips never drops it.
        xml = junit('<testcase classname="t" name="test_ok"/>',
                    '<testcase classname="t" name="test_never_run"><skipped type="pytest.xfail" '
                    'message="[NOTRUN] crashes the interpreter, bug 12" /></testcase>',
                    '<testcase classname="t" name="test_ran_with_that_reason"><skipped type="pytest.xfail" '
                    'message="[NOTRUN] on CI only, see bug 14" /></testcase>',
                    '<testcase classname="t" name="test_imperative"><skipped type="pytest.xfail" '
                    'message="backend not deployed" /></testcase>')
        for extra in ((), ('--allow-skips',)):
            with self.subTest(extra):
                result, data = self.convert(self.report(xml), 'from-junit', None, *extra)
                self.assertEqual(result.returncode, 0, result.stderr)
                by = {a['expected']: a for a in data}
                self.assertEqual(sorted(by), ['test_imperative', 'test_never_run', 'test_ok', 'test_ran_with_that_reason'])
                for name in ('test_never_run', 'test_ran_with_that_reason'):
                    observed = by[name]['observed']
                    self.assertFalse(by[name]['passed'])
                    self.assertNotIn('did not run', observed)
                    self.assertNotIn('ran and failed', observed)
                    self.assertIn('may not have run', observed)
                self.assertFalse(by['test_imperative']['passed'])
                self.assertNotIn('ran and failed', by['test_imperative']['observed'])
                self.assertIn('expected failure (xfail)', by['test_imperative']['observed'])
        # A report of only such tests is converted, all not passed, rather than refused as all skipped.
        result, data = self.convert(self.report(junit('<testcase name="a"><skipped type="pytest.xfail" message="[NOTRUN] x"/></testcase>')))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([a['passed'] for a in data], [False])

    def test_stale_report_is_refused(self):
        xml = junit('<testcase name="a"/>')
        path = self.report(xml, age=3600)
        result, data = self.convert(path, 'from-junit', str(time.time() - 60))
        self.assertEqual(result.returncode, 3)
        self.assertIn('older than the run start', result.stderr)
        self.assertIsNone(data)
        iso = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 7200))
        result, data = self.convert(path, 'from-junit', iso)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_junit_timestamp_older_than_the_run_is_refused(self):
        old_aware = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(time.time() - 3600))
        old_naive = time.strftime('%Y-%m-%dT%H:%M:%S.123456', time.gmtime(time.time() - 3 * 86400))
        for stamp in (old_aware, old_naive):
            with self.subTest(stamp):
                xml = f'<?xml version="1.0"?><testsuite timestamp="{stamp}"><testcase name="a"/></testsuite>'
                result, data = self.convert(self.report(xml))   # file written now: only the in-report time is old
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertIn('testsuite timestamp', result.stderr)
                self.assertIsNone(data)
        # A zone-less time from this run is accepted whatever local zone wrote it.
        fresh = time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime())
        xml = f'<?xml version="1.0"?><testsuite timestamp="{fresh}"><testcase name="a"/></testsuite>'
        result, data = self.convert(self.report(xml))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_suite_that_failed_to_load_with_an_epoch_timestamp_is_an_error_not_a_stale_report(self):
        # The shape jest-junit writes with reportTestSuiteErrors=true: the suite that could not load gets
        # timestamp 1970-01-01T00:00:00 and one test case holding the load error.
        fresh = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime())
        broken = ('<testsuite name="broken.test.js" errors="1" failures="0" skipped="0" timestamp="1970-01-01T00:00:00" '
                  'time="0" tests="0"><testcase classname="Test suite failed to run" name="broken.test.js" time="0">'
                  "<error>  Test suite failed to run\n\n    Cannot find module './missing' from 'broken.test.js'</error>"
                  '</testcase></testsuite>')
        main = (f'<testsuite name="cart" errors="0" failures="0" skipped="0" timestamp="{fresh}" time="0.1" tests="1">'
                '<testcase classname="cart adds" name="cart adds" time="0.002"></testcase></testsuite>')
        xml = f'<?xml version="1.0" encoding="UTF-8"?><testsuites name="jest tests" tests="1" failures="0" errors="1">{main}{broken}</testsuites>'
        result, data = self.convert(self.report(xml))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([(a['expected'], a['passed']) for a in data], [('cart adds', True), ('broken.test.js', False)])
        self.assertTrue(data[1]['observed'].startswith('error:'))
        self.assertIn('Cannot find module', data[1]['observed'])
        # A really old time next to the placeholder still makes the report stale.
        old = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(time.time() - 3600))
        result, data = self.convert(self.report(xml.replace(f'timestamp="{fresh}"', f'timestamp="{old}"')))
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn('testsuite timestamp', result.stderr)
        # And a placeholder in an old file does not rescue it: the file time is still checked.
        result, data = self.convert(self.report(xml, age=3600))
        self.assertEqual(result.returncode, 3)
        self.assertIn('older than the run start', result.stderr)
        self.assertFalse(adopt.epoch_placeholder('1970-01-01T00:00:01'))
        self.assertTrue(adopt.epoch_placeholder('1970-01-01T00:00:00.000Z'))

    def test_go_event_time_older_than_the_run_is_refused(self):
        def events(stamp):
            return '\n'.join(json.dumps(e) for e in [
                {'Time': stamp, 'Action': 'run', 'Package': 'p', 'Test': 'TestA'},
                {'Time': stamp, 'Action': 'pass', 'Package': 'p', 'Test': 'TestA'}])
        old = time.strftime('%Y-%m-%dT%H:%M:%S.123456789Z', time.gmtime(time.time() - 3600))
        result, data = self.convert(self.report(events(old), 'go.json'), 'from-json')
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn('go test event Time', result.stderr)
        self.assertIsNone(data)
        fresh = time.strftime('%Y-%m-%dT%H:%M:%S.5Z', time.gmtime())
        result, data = self.convert(self.report(events(fresh), 'go.json'), 'from-json')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data[0]['passed'])

    def test_hostile_strings_are_redacted_capped_and_cleaned(self):
        secret = 'Authorization: Bearer abcdefghijklmnop1234567890 and password=hunter2hunter2'
        long_message = 'x' * 100000
        nasty_name = 'name\x00with\x1b[31mcontrol\x07 chars‮ and\nnewline ' + 'N' * 5000
        xml = junit(f'<testcase name="{nasty_name.replace(chr(0), "").replace(chr(7), "")}"><failure message="{secret}">{long_message}</failure></testcase>',
                    f'<testcase name="long"><failure>{long_message}</failure></testcase>')
        path = self.report(xml.replace('\x1b', ''))
        result, data = self.convert(path)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = json.dumps(data)
        self.assertNotIn('abcdefghijklmnop1234567890', text)
        self.assertNotIn('hunter2hunter2', text)
        for a in data:
            self.assertLessEqual(len(a['expected']), adopt.NAME_CAP)
            self.assertLessEqual(len(a['observed']), adopt.MESSAGE_CAP + len('failed: '))
            self.assertFalse(any(ord(c) < 32 or ord(c) == 0x202e for c in a['expected'] + a['observed']))
        self.assertIsNone(assertion_problem(data))

    def test_sanitize_strips_control_and_escape_codes_directly(self):
        cleaned = adopt.sanitize('a\x00b\x1b[31mred\x1b[0m‮evil\r\n\ttab', 100)
        self.assertEqual(cleaned, 'abredevil tab')
        self.assertEqual(len(adopt.sanitize('y' * 1000, 50)), 50)
        self.assertTrue(adopt.sanitize('y' * 1000, 50).endswith('...'))

    def test_duplicate_names_are_told_apart_by_classname(self):
        xml = junit('<testcase classname="a.Login" name="works"/>', '<testcase classname="b.Cart" name="works"/>')
        _, data = self.convert(self.report(xml))
        self.assertEqual([a['expected'] for a in data], ['a.Login works', 'b.Cart works'])

    def test_malformed_and_hostile_reports_give_clean_errors(self):
        cases = {'not xml': 'this is not xml', 'truncated': '<testsuite><testcase name="a">',
                 'wrong root': '<html><body/></html>', 'empty': '',
                 'entity bomb': '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><testsuite><testcase name="&b;"/></testsuite>'}
        for label, text in cases.items():
            with self.subTest(label):
                result, data = self.convert(self.report(text))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('ct-adopt: error:', result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                self.assertIsNone(data)

    def test_raw_colour_codes_and_control_characters_are_removed_and_said(self):
        # Node's JUnit reporter and jest-junit copy a coloured assertion message into the XML as is.
        xml = ('<?xml version="1.0" encoding="utf-8"?>\n<testsuites><testsuite name="cart">'
               '<testcase name="adds \x1b[32mgreen\x1b[0m"/>'
               '<testcase name="pays" failure="\x1b[31mred\x1b[0m and bell \x07 end">'
               '<failure type="testCodeFailure" message="\x1b[31mexpected 2\x1b[0m &#27;[1mgot 3&#x1B;[22m">x</failure>'
               '</testcase></testsuite></testsuites>')
        path = self.root / 'report.xml'
        path.write_bytes(xml.encode('utf-8'))
        result, data = self.convert(path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([(a['expected'], a['passed']) for a in data], [('adds green', True), ('pays', False)])
        self.assertIn('expected 2 got 3', data[1]['observed'])
        self.assertNotIn('[31m', json.dumps(data))
        self.assertIn('note: removed', result.stderr)
        self.assertIn('XML does not allow', result.stderr)
        # A clean report gets no note.
        result, _ = self.convert(self.report(junit('<testcase name="a"/>')))
        self.assertNotIn('note:', result.stderr)
        # Declarations are refused exactly as before, with or without such characters around them.
        hostile = '<?xml version="1.0"?>\x1b[0m<!DOCTYPE x [<!ENTITY ok "passed">]><testsuite><testcase name="&ok;\x07"/></testsuite>'
        path.write_bytes(hostile.encode('utf-8'))
        (self.root / 'assertions.json').unlink(missing_ok=True)
        result, data = self.convert(path)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('DOCTYPE or ENTITY', result.stderr)
        self.assertIsNone(data)
        # Not touched in an encoding where those bytes mean something else.
        self.assertEqual(adopt.clean_xml(b'\xff\xfe<\x00\x1b\x00')[1], 0)
        self.assertEqual(adopt.clean_xml(b'<?xml version="1.0" encoding="UTF-16"?>\x1b')[1], 0)
        self.assertEqual(adopt.clean_xml(b'<a>&#9;&#10;&#13;&#x9;&#xA;&#xD;&#32;</a>'), (b'<a>&#9;&#10;&#13;&#x9;&#xA;&#xD;&#32;</a>', 0))

    def test_removed_characters_never_join_into_markup_that_hides_a_failure(self):
        # Test-controlled text in comments or CDATA: deleting the character between "-" and "->", or between
        # "]]" and ">", would close the section early and swallow the failing test case after it.
        failing = '<testcase name="pays"><failure message="expected 1 got 2">AssertionError</failure></testcase>'
        reports = {
            'comment, bell': f'<testcase name="logs"/><!-- note -\x07-><![CDATA[ -->{failing}<!-- ]]\x07> --><testcase name="ends"/>',
            'comment, colour': f'<testcase name="logs"/><!-- -\x1b[0m-><![CDATA[ -->{failing}<!-- ]]\x1b[0m> --><testcase name="ends"/>',
            'cdata, colour': (f'<testcase name="logs"><system-out><![CDATA[grid [[1]]\x1b[0m><!--]]></system-out></testcase>'
                              f'{failing}<testcase name="ends"><system-out><![CDATA[-->]]></system-out></testcase>'),
            'cdata, reference': (f'<testcase name="logs"><system-out><![CDATA[x ]]&#27;><!--]]></system-out></testcase>'
                                 f'{failing}<testcase name="ends"><system-out><![CDATA[-->]]></system-out></testcase>'),
        }
        for label, body in reports.items():
            with self.subTest(label):
                path = self.root / 'report.xml'
                path.write_bytes(('<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="s">'
                                  + body + '</testsuite></testsuites>').encode('utf-8'))
                (self.root / 'assertions.json').unlink(missing_ok=True)
                result, data = self.convert(path)
                if result.returncode == 0:
                    by = {a['expected']: a for a in data}
                    self.assertIn('pays', by, data)
                    self.assertFalse(by['pays']['passed'])
                else:
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIsNone(data)

    def test_a_cut_off_colour_code_never_eats_a_delimiter(self):
        # A colour code cut off at the end of captured output: ESC[ (or ESC[0;, or &#27;[) right before the
        # "]]>" that closes the CDATA section must not take its first "]" as the code's last byte.
        for cut in ('\x1b[', '\x1b[0;', '&#27;[', '\x1b[?', '\x1b[ '):
            for label, body in (
                    ('system-out', f'<testcase name="TestA"><system-out><![CDATA[progress 50% {cut}]]></system-out></testcase>'
                                   '<testcase name="TestB pays"><failure message="expected 200 got 500">trace</failure>'
                                   '<system-out><![CDATA[POST /pay -> 500]]></system-out></testcase><testcase name="TestC"/>'),
                    ('failure body', f'<testcase name="A"><failure message="m"><![CDATA[stack {cut}]]></failure></testcase>'
                                     '<testcase name="B"><failure message="second"><![CDATA[boom]]></failure></testcase>')):
                with self.subTest(cut=repr(cut), where=label):
                    path = self.root / 'report.xml'
                    path.write_bytes(('<?xml version="1.0" encoding="UTF-8"?><testsuites><testsuite name="pkg">'
                                      + body + '</testsuite></testsuites>').encode('utf-8'))
                    (self.root / 'assertions.json').unlink(missing_ok=True)
                    result, data = self.convert(path)
                    if result.returncode != 0:
                        self.assertEqual(result.returncode, 1, result.stderr)
                        self.assertIsNone(data)
                        continue
                    failed = [a['expected'] for a in data if not a['passed']]
                    self.assertEqual(failed, ['TestB pays'] if label == 'system-out' else ['A', 'B'], data)
        # Defence in depth: cleaning that would change the markup is refused, whatever the pattern.
        with self.assertRaises(adopt.BadInput):
            with unittest.mock.patch.object(adopt, 'ANSI_BYTES', re.compile(rb'\x1b\[[^>]*>')):
                adopt.clean_xml(b'<a><![CDATA[x \x1b[]]></a>')

    def test_entity_declarations_are_refused_in_every_encoding(self):
        hostile = ('<!DOCTYPE x [<!ENTITY ok "passed">]><testsuite><testcase name="&ok;"/></testsuite>')
        cases = {'utf-16-le': b'\xff\xfe' + ('<?xml version="1.0" encoding="UTF-16"?>' + hostile).encode('utf-16-le'),
                 'utf-16-be': b'\xfe\xff' + ('<?xml version="1.0" encoding="UTF-16"?>' + hostile).encode('utf-16-be'),
                 'utf-8 bom': b'\xef\xbb\xbf' + ('<?xml version="1.0"?>' + hostile).encode('utf-8')}
        for label, data in cases.items():
            with self.subTest(label):
                path = self.root / 'report.xml'
                path.write_bytes(data)
                (self.root / 'assertions.json').unlink(missing_ok=True)
                result, out = self.convert(path)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('DOCTYPE or ENTITY', result.stderr)
                self.assertIsNone(out)
                with self.assertRaises(adopt.BadInput):
                    adopt.junit_results(data)
        # The same encodings without a declaration are still read.
        plain = '<testsuite><testcase name="a"/></testsuite>'
        for data in (b'\xff\xfe' + ('<?xml version="1.0" encoding="UTF-16"?>' + plain).encode('utf-16-le'),
                     b'\xef\xbb\xbf' + plain.encode('utf-8')):
            self.assertEqual([r['name'] for r in adopt.junit_results(data)], ['a'])

    def test_missing_report_and_bad_since(self):
        result, _ = self.convert(self.root / 'nope.xml')
        self.assertEqual(result.returncode, 1)
        self.assertIn('not found', result.stderr)
        result, _ = self.convert(self.report(junit('<testcase name="a"/>')), 'from-junit', 'yesterday-ish')
        self.assertEqual(result.returncode, 1)
        self.assertIn('--since', result.stderr)

    def test_since_is_required(self):
        result = cli('from-junit', str(self.report(junit('<testcase name="a"/>'))))
        self.assertEqual(result.returncode, 2)

    def test_too_many_tests_is_refused_rather_than_truncated(self):
        xml = junit(*[f'<testcase name="t{i}"/>' for i in range(adopt.MAX_TESTS_IN_REPORT + 1)])
        result, data = self.convert(self.report(xml))
        self.assertEqual(result.returncode, 3)
        self.assertIsNone(data)

    def test_default_output_is_the_assertions_file_variable_else_stdout(self):
        path = self.report(junit('<testcase name="a"/>'))
        target = self.root / 'sub/out.json'
        result = subprocess.run([sys.executable, str(SCRIPT), 'from-junit', str(path), '--since', '0'], text=True, capture_output=True,
                                env=dict(os.environ, CT_ASSERTIONS_FILE=str(target)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(target.read_text())[0]['expected'], 'a')
        bare = cli('from-junit', str(path), '--since', '0')
        self.assertEqual(json.loads(bare.stdout)[0]['passed'], True)

    # ---- JSON reports -------------------------------------------------------------

    def test_jest_json(self):
        doc = {'startTime': time.time() * 1000, 'testResults': [
            {'name': 'a.test.js', 'status': 'failed', 'assertionResults': [
                {'fullName': 'Cart adds', 'status': 'passed', 'failureMessages': []},
                {'fullName': 'Cart removes', 'status': 'failed', 'failureMessages': ['Error: expected 0\n  at x']},
                {'fullName': 'Cart todo', 'status': 'todo', 'failureMessages': []}]},
            {'name': 'broken.test.js', 'status': 'failed', 'assertionResults': [], 'message': 'SyntaxError: Unexpected token'}]}
        result, data = self.convert(self.report(json.dumps(doc), 'r.json'), 'from-json')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([(a['expected'], a['passed']) for a in data],
                         [('Cart adds', True), ('Cart removes', False), ('Cart todo', False), ('test file runs: broken.test.js', False)])
        self.assertIn('expected 0', data[1]['observed'])
        self.assertIsNone(assertion_problem(data))

    def test_jest_json_that_says_it_started_before_the_run_is_stale(self):
        doc = {'startTime': (time.time() - 5000) * 1000, 'testResults': [{'assertionResults': [{'fullName': 'a', 'status': 'passed'}]}]}
        result, data = self.convert(self.report(json.dumps(doc), 'r.json'), 'from-json')
        self.assertEqual(result.returncode, 3)
        self.assertIsNone(data)

    def test_playwright_json_flaky_is_not_a_clean_pass(self):
        def spec(title, status, error=None):
            return {'title': title, 'tests': [{'projectName': 'chromium', 'status': status,
                                               'results': [{'status': 'x', **({'error': {'message': error}} if error else {})}]}]}
        doc = {'stats': {'startTime': time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime())},
               'suites': [{'title': 'p.spec.ts', 'file': 'p.spec.ts', 'specs': [spec('top', 'expected')],
                           'suites': [{'title': 'Projects', 'specs': [spec('adds', 'unexpected', 'locator timed out'),
                                                                      spec('retries', 'flaky'), spec('later', 'skipped')]}]}]}
        result, data = self.convert(self.report(json.dumps(doc), 'pw.json'), 'from-json')
        self.assertEqual(result.returncode, 0, result.stderr)
        by = {a['expected']: a for a in data}
        self.assertTrue(by['top [chromium]']['passed'])
        self.assertIn('locator timed out', by['Projects adds [chromium]']['observed'])
        self.assertFalse(by['Projects retries [chromium]']['passed'])
        self.assertIn('flaky', by['Projects retries [chromium]']['observed'])
        self.assertFalse(by['Projects later [chromium]']['passed'])

    def test_rspec_json(self):
        doc = {'examples': [{'full_description': 'Cart is empty', 'status': 'passed'},
                            {'full_description': 'Cart pays', 'status': 'failed', 'exception': {'message': 'expected true'}},
                            {'full_description': 'Cart later', 'status': 'pending'}]}
        _, data = self.convert(self.report(json.dumps(doc), 'r.json'), 'from-json')
        self.assertEqual([a['passed'] for a in data], [True, False, False])
        self.assertIn('expected true', data[1]['observed'])

    def test_go_test_json_lines(self):
        events = [{'Action': 'run', 'Package': 'p', 'Test': 'TestA'},
                  {'Action': 'output', 'Package': 'p', 'Test': 'TestA', 'Output': '=== RUN   TestA\n'},
                  {'Action': 'pass', 'Package': 'p', 'Test': 'TestA'},
                  {'Action': 'run', 'Package': 'p', 'Test': 'TestB'},
                  {'Action': 'output', 'Package': 'p', 'Test': 'TestB', 'Output': '    b_test.go:9: got 2 want 3\n'},
                  {'Action': 'output', 'Package': 'p', 'Test': 'TestB', 'Output': '--- FAIL: TestB (0.00s)\n'},
                  {'Action': 'fail', 'Package': 'p', 'Test': 'TestB'}, {'Action': 'fail', 'Package': 'p'}]
        text = 'go: downloading something\n' + '\n'.join(json.dumps(e) for e in events) + '\n'
        _, data = self.convert(self.report(text, 'go.json'), 'from-json')
        self.assertEqual([(a['expected'], a['passed']) for a in data], [('TestA', True), ('TestB', False)])
        self.assertIn('got 2 want 3', data[1]['observed'])
        self.assertNotIn('--- FAIL', data[1]['observed'])

    def test_go_build_failure_is_recorded_not_dropped(self):
        events = [{'Action': 'output', 'Package': 'p', 'Output': 'p/x.go:3: undefined: nope\n'}, {'Action': 'fail', 'Package': 'p'}]
        _, data = self.convert(self.report('\n'.join(json.dumps(e) for e in events), 'go.json'), 'from-json')
        self.assertEqual(len(data), 1)
        self.assertFalse(data[0]['passed'])
        self.assertIn('undefined: nope', data[0]['observed'])

    def test_go_package_that_fails_while_its_tests_pass_is_recorded(self):
        # TestMain calling os.Exit(1) after m.Run(): every test passes, the package fails.
        events = [{'Action': 'run', 'Package': 'p', 'Test': 'TestA'},
                  {'Action': 'pass', 'Package': 'p', 'Test': 'TestA'},
                  {'Action': 'output', 'Package': 'p', 'Output': 'FAIL\tp\t0.01s\n'},
                  {'Action': 'fail', 'Package': 'p'}]
        _, data = self.convert(self.report('\n'.join(json.dumps(e) for e in events), 'go.json'), 'from-json')
        self.assertEqual([(a['expected'], a['passed']) for a in data],
                         [('TestA', True), ('package p passes as a whole', False)])
        self.assertIn('none of its tests did', data[1]['observed'])

    def test_rspec_errors_outside_of_examples_are_recorded(self):
        doc = {'messages': ['An error occurred in a `before(:suite)` hook.'],
               'examples': [{'full_description': 'Cart is empty', 'status': 'passed'}],
               'summary': {'example_count': 1, 'failure_count': 0, 'errors_outside_of_examples_count': 1}}
        _, data = self.convert(self.report(json.dumps(doc), 'r.json'), 'from-json')
        self.assertEqual([a['passed'] for a in data], [True, False])
        self.assertIn('before(:suite)', data[1]['observed'])

    def test_jest_failures_outside_tests_are_recorded(self):
        doc = {'startTime': time.time() * 1000, 'numRuntimeErrorTestSuites': 2, 'testResults': [
            {'name': 'a.test.js', 'status': 'failed', 'message': 'afterAll hook: connection refused',
             'assertionResults': [{'fullName': 'Cart adds', 'status': 'passed'}]}]}
        _, data = self.convert(self.report(json.dumps(doc), 'r.json'), 'from-json')
        self.assertEqual([a['passed'] for a in data], [True, False, False])
        self.assertIn('afterAll hook', data[1]['observed'])
        self.assertIn('numRuntimeErrorTestSuites is 2', data[2]['observed'])

    def test_playwright_global_errors_are_recorded(self):
        doc = {'suites': [{'title': 'p.spec.ts', 'file': 'p.spec.ts',
                           'specs': [{'title': 'top', 'tests': [{'status': 'expected', 'results': []}]}]}],
               'errors': [{'message': 'Error: globalSetup failed'}]}
        _, data = self.convert(self.report(json.dumps(doc), 'pw.json'), 'from-json')
        self.assertEqual([a['passed'] for a in data], [True, False])
        self.assertIn('globalSetup failed', data[1]['observed'])

    def test_junit_suite_level_errors_are_recorded(self):
        element = '<testsuite name="api"><testcase name="a"/><error message="fixture setup failed"/></testsuite>'
        counted = '<testsuite name="db" errors="1" failures="0" tests="1"><testcase name="b"/></testsuite>'
        for label, xml, needle in (('element', '<?xml version="1.0"?>' + element, 'fixture setup failed'),
                                   ('attribute', '<?xml version="1.0"?><testsuites>' + counted + '</testsuites>',
                                    'reports 1 errors and failures but only 0')):
            with self.subTest(label):
                _, data = self.convert(self.report(xml))
                self.assertEqual([a['passed'] for a in data], [True, False])
                self.assertIn(needle, data[1]['observed'])

    def test_junit_root_counts_more_failures_than_it_records(self):
        xml = ('<?xml version="1.0"?><testsuites tests="1" failures="0" errors="1">'
               '<testsuite name="cart"><testcase name="adds"/></testsuite></testsuites>')
        result, data = self.convert(self.report(xml))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([a['passed'] for a in data], [True, False])
        self.assertIn('counts 1 errors and failures but only 0', data[1]['observed'])
        # Consistent counts add nothing, and a test count that differs from the cases listed is not used
        # (reporters disagree on whether skipped and todo tests count).
        xml = ('<?xml version="1.0"?><testsuites tests="3" failures="1" errors="0">'
               '<testsuite name="cart"><testcase name="adds"/><testcase name="pays"><failure>no</failure></testcase>'
               '</testsuite></testsuites>')
        _, data = self.convert(self.report(xml))
        self.assertEqual([a['passed'] for a in data], [True, False])

    def test_unknown_encoding_and_deep_nesting_are_clean_refusals(self):
        cases = (('enc.xml', 'from-junit', '<?xml version="1.0" encoding="x-no-such-encoding"?><testsuite><testcase name="a"/></testsuite>',
                  'encoding'),
                 ('deep.json', 'from-json', '[' * 100000 + ']' * 100000, 'nested too deeply'),
                 ('deep-obj.json', 'from-json', '{"testResults": ' + '[' * 100000 + ']' * 100000 + '}', 'nested too deeply'))
        for name, kind, text, needle in cases:
            with self.subTest(name):
                result, data = self.convert(self.report(text, name), kind)
                self.assertNotIn('Traceback', result.stderr)
                self.assertIsNone(data)
                if kind == 'from-json' and self.parses(text):
                    # this Python reads that depth, so the report is refused for what it holds instead
                    self.assertIn(result.returncode, (1, 3), result.stderr)
                    self.assertRegex(result.stderr, r'ct-adopt: (error|refused):')
                    continue
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('ct-adopt: error:', result.stderr)
                self.assertIn(needle, result.stderr)

    @staticmethod
    def parses(text):
        try:
            json.loads(text)
        except (RecursionError, MemoryError, ValueError):
            return False
        return True

    def test_json_that_is_not_a_known_report_or_has_no_tests(self):
        for label, text, code in (('unknown shape', '{"hello": 1}', 1), ('garbage', 'not json at all', 1),
                                  ('jest none', '{"testResults": []}', 3), ('rspec none', '{"examples": []}', 3),
                                  ('wrong type', '{"testResults": 7}', 1), ('xml given', junit('<testcase name="a"/>'), 1)):
            with self.subTest(label):
                result, data = self.convert(self.report(text, 'x.json'), 'from-json')
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                self.assertIsNone(data)


class RunnerAcceptanceTest(TempProject):
    """The converted assertions are accepted by `ct.py run` and the receipt validates."""

    def test_generated_wrapper_passes_through_the_runner(self):
        subprocess.run(['git', 'init', '-q'], cwd=self.root, check=True, env=GIT_ENV)
        (self.root / '.gitignore').write_text('.clickthrough/runs/\n')
        make(self.root, {'pytest.ini': '[pytest]\n', 'tests/test_cart.py': "def test_cart_page(client):\n    client.get('/cart')\n",
                         'fake_runner.py': FAKE_RUNNER})
        bin_dir = self.root / '.clickthrough/bin'
        bin_dir.mkdir(parents=True)
        for name in ('ct-adopt.py', 'ct_core.py'):
            shutil.copy2(ROOT / 'scripts' / name, bin_dir / name)
        flows = {'version': 2, 'run': {}, 'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                 'surfaces': [{'id': 'S1', 'name': 'Cart page', 'location': '/cart'}],
                 'flows': [{'id': 'F1', 'goal': 'G1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal', 'status': 'untested',
                            'title': 'Shopper views the cart page', 'surfaces': ['S1'], 'start': 'home',
                            'steps': [{'do': 'open the cart', 'see': 'cart'}], 'test_file': None}]}
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(flows, sort_keys=False))
        self.assertEqual(cli('propose', '--project', str(self.root)).returncode, 0)
        proposals = yaml.safe_load((self.root / adopt.PROPOSALS).read_text())
        self.assertEqual(proposals['proposals'][0]['test']['file'], 'tests/test_cart.py')
        proposals['proposals'][0]['status'] = 'accepted'
        (self.root / adopt.PROPOSALS).write_text(yaml.safe_dump(proposals))
        script = cli('wrap', '--project', str(self.root), '--proposal', proposals['proposals'][0]['id'], '--script').stdout
        # No pytest needed: swap only the runner line for a stand-in that writes a JUnit report.
        lines = script.splitlines()
        index = next(i for i, line in enumerate(lines) if line.startswith('python3 -m pytest'))
        self.assertIn('--junitxml "$REPORT"', lines[index])
        lines[index] = f'{shlex.quote(sys.executable)} fake_runner.py "$REPORT"'
        script = '\n'.join(lines).replace('python3 .clickthrough', f'{shlex.quote(sys.executable)} .clickthrough') + '\n'
        make(self.root, {'clickthrough-tests/F1-adopted.sh': script})
        flows['flows'][0]['test_file'] = 'clickthrough-tests/F1-adopted.sh'
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(flows, sort_keys=False))
        run = self.root / '.clickthrough/runs/R1'
        (run / 'evidence').mkdir(parents=True)
        (run / 'run.json').write_text(json.dumps({'run_id': 'R1', **identity(self.root)}))
        out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct.py'), '--project', str(self.root), 'run', '--flow', 'F1',
                              '--run-id', 'R1', '--target', 'local', '--environment', 'fixture', '--update', '--',
                              'bash', 'clickthrough-tests/F1-adopted.sh'], cwd=self.root, text=True, capture_output=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr + out.stdout)
        flow = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())['flows'][0]
        self.assertEqual(flow['status'], 'pass')
        receipt = json.loads((self.root / flow['last_run']['result']).read_text())
        self.assertEqual([(a['expected'], a['passed']) for a in receipt['assertions']], [('test_cart_page', True)])
        self.assertTrue(any(a['path'].endswith('adopt-report.xml.txt') for a in receipt['artifacts']))
        self.assertEqual(evidence_errors(self.root, flow, identity(self.root)), [])


FAKE_RUNNER = """import sys
open(sys.argv[1], 'w').write('<testsuite><testcase classname="tests.test_cart" name="test_cart_page"/></testsuite>')
"""


if __name__ == '__main__':
    unittest.main()


class ProjectWriteTest(TempProject):
    """ct_core.project_write_text, the write ct-adopt propose uses (sweep N02)."""

    def both(self):
        yield 'at'
        with unittest.mock.patch('ct_core.os.supports_dir_fd', set()):
            yield 'portable'

    def test_writes_creates_folders_and_replaces(self):
        from ct_core import project_write_text
        for way in self.both():
            with self.subTest(way):
                project_write_text(self.root, f'{way}/sub/x.yaml', 'one\n')
                project_write_text(self.root, f'{way}/sub/x.yaml', 'two\n')
                self.assertEqual((self.root / way / 'sub/x.yaml').read_text(), 'two\n')
                self.assertEqual(os.listdir(self.root / way / 'sub'), ['x.yaml'])

    def test_links_and_escapes_are_refused_and_nothing_outside_changes(self):
        from ct_core import UnsafeWrite, project_write_text
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        (outside / 'x.yaml').write_text('KEEP\n')
        (self.root / 'linkdir').symlink_to(outside, target_is_directory=True)
        (self.root / 'real').mkdir()
        (self.root / 'real/x.yaml').symlink_to(outside / 'x.yaml')
        (self.root / 'real/dangling').symlink_to(outside / 'missing')
        (self.root / 'afile').write_text('')
        for way in self.both():
            for rel in ('linkdir/x.yaml', 'linkdir/deeper/x.yaml', 'real/x.yaml', 'real/dangling/x.yaml',
                        'real/dangling', 'afile/x.yaml', '../x.yaml', str(outside / 'x.yaml'), 'real/../x.yaml'):
                with self.subTest(way=way, rel=rel), self.assertRaises(UnsafeWrite):
                    project_write_text(self.root, rel, 'BAD\n')
        self.assertEqual(sorted(os.listdir(outside)), ['x.yaml'])
        self.assertEqual((outside / 'x.yaml').read_text(), 'KEEP\n')
        self.assertEqual(sorted(os.listdir(self.root / 'real')), ['dangling', 'x.yaml'])
