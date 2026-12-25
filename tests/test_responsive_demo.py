"""The screen-size demo (examples/responsive/, item 34) is wired into the browser-demo workflow, its configurations
give each journey desktop, tablet and phone results, and docs/demos.md states what verify_demo.py enforces.
The real-browser run itself is examples/responsive/verify_demo.py, run by .github/workflows/browser-demo.yml."""
import ast
import importlib.util
import json
import re
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / 'examples/responsive'
spec = importlib.util.spec_from_file_location('quick_for_responsive', ROOT / 'scripts/ct_quick.py')
quick = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quick)


def expected_statuses():
    tree = ast.parse((DEMO / 'verify_demo.py').read_text(encoding='utf-8'))
    node = next(n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', None) == 'expected')
    return eval(compile(ast.Expression(node.value), 'verify_demo.py', 'eval'), {})


def section_row(label):
    """A row of the table under the 'Screen sizes' heading of docs/demos.md."""
    text = (ROOT / 'docs/demos.md').read_text(encoding='utf-8')
    section = text.split('## Screen sizes: `examples/responsive/`', 1)[1].split('\n## ', 1)[0]
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if cells and cells[0] == label:
            return cells[1]
    raise AssertionError(f'no "{label}" row in the screen-size section of docs/demos.md')


class ResponsiveDemoTests(unittest.TestCase):
    def test_each_journey_runs_at_desktop_tablet_and_phone_and_asserts_fit_or_usability(self):
        for variant in ('broken', 'fixed'):
            with self.subTest(variant):
                config = quick.read_config(DEMO / f'{variant}.json')
                journeys = {f['id']: f for f in config['flows']}
                for journey in ('F001', 'F002'):
                    sizes = {v['name']: (v['width'], v.get('mobile', False)) for v in journeys[journey]['viewports']}
                    self.assertEqual(sizes, {'desktop': (1280, False), 'tablet': (820, True), 'phone': (390, True)})
                self.assertIn('fits', [s['action'] for s in journeys['F001']['steps']])
                self.assertIn({'action': 'usable', 'selector': '#save'}, journeys['F002']['steps'])
                results = [f['id'] for f in quick.expand_viewports(config['flows'])]
                self.assertEqual(sorted(results), sorted(expected_statuses()[variant]))
                self.assertEqual(config['start'][-1] == '--fixed', variant == 'fixed')

    def test_the_broken_variant_must_fail_on_the_phone_only(self):
        expected = expected_statuses()
        self.assertEqual({k for k, v in expected['broken'].items() if v == 'fail'}, {'F001@phone', 'F002@phone'})
        self.assertEqual(set(expected['fixed'].values()), {'pass'})

    def test_the_browser_demo_workflow_runs_it_locally_and_in_docker(self):
        workflow = (ROOT / '.github/workflows/browser-demo.yml').read_text(encoding='utf-8')
        steps = workflow.split('      - ')
        runs = [s for s in steps if 'run: python examples/responsive/verify_demo.py' in s]
        self.assertEqual(len(runs), 2, 'expected a local and a Docker run of the responsive demo')
        self.assertEqual(sorted('CT_DEMO_MODE: docker' in s for s in runs), [False, True])
        build = next(i for i, s in enumerate(steps) if 'docker build' in s)
        docker_run = next(i for i, s in enumerate(steps) if s in runs and 'CT_DEMO_MODE: docker' in s)
        self.assertLess(build, docker_run)

    def test_docs_state_what_verify_demo_enforces(self):
        expected = expected_statuses()
        ids = lambda status: ', '.join(sorted(k for k, v in expected['broken'].items() if v == status))
        self.assertIn(f'{ids("fail")} fail', section_row('Broken run'))
        self.assertIn(f'{ids("pass")} pass', section_row('Broken run'))
        self.assertTrue(section_row('Fixed run').startswith(f'{len(expected["fixed"])} results pass'))
        for result in ids('fail').split(', '):
            self.assertIn(result + ' ', section_row('Plants'))
        port = json.loads((DEMO / 'broken.json').read_text())['base_url'].rsplit(':', 1)[1]
        self.assertIn(f'port {port}', (ROOT / 'docs/demos.md').read_text(encoding='utf-8'))


    def test_every_place_that_counts_the_demos_agrees(self):
        workflow = (ROOT / '.github/workflows/browser-demo.yml').read_text(encoding='utf-8')
        demos = sorted(set(re.findall(r'run: python examples/([\w-]+)/verify_demo\.py', workflow)))
        self.assertIn('responsive', demos)
        word = {3: 'Three', 4: 'Four', 5: 'Five', 6: 'Six'}[len(demos)]
        self.assertIn(f'| {word} runnable browser demos |', (ROOT / 'docs/full-pack.md').read_text(encoding='utf-8'))
        doc = (ROOT / 'docs/demos.md').read_text(encoding='utf-8')
        self.assertIn(f'{word} synthetic apps', doc)
        self.assertIn(f'runs all {word.lower()} demos', doc)
        for demo in demos:
            self.assertIn(f'examples/{demo}/verify_demo.py', doc)
            self.assertEqual(workflow.count(f'run: python examples/{demo}/verify_demo.py'), 2, demo)

    def test_quickstart_gives_the_command_and_expected_result(self):
        text = (ROOT / 'docs/quickstart.md').read_text(encoding='utf-8')
        self.assertIn('.venv/bin/python examples/responsive/verify_demo.py', text)
        expected = expected_statuses()
        fails = sum(v == 'fail' for v in expected['broken'].values())
        passes = len(expected['broken']) - fails
        numbers = {2: 'two', 5: 'five', 7: 'seven'}
        self.assertIn(f'the {numbers[fails]} phone defects fail and the {numbers[passes]} other results pass', text)
        self.assertIn(f'then all {numbers[len(expected["fixed"])]} pass in the corrected variant', text)

    def test_docs_say_hiding_overflow_on_both_html_and_body_defeats_fits(self):
        # Observed with the pinned Chromium at 390x844 mobile: overflow-x hidden on html alone or body alone still
        # measures the content width, but on both the document measures as wide as the screen and fits passes.
        for path in ('docs/demos.md', 'docs/quickstart.md', 'skills/ct-test/SKILL.md'):
            text = ' '.join((ROOT / path).read_text(encoding='utf-8').split())
            with self.subTest(path):
                self.assertTrue('`html, body { overflow-x: hidden }`' in text
                                or 'on both `html` and `body`' in text, path)


if __name__ == '__main__':
    unittest.main()
