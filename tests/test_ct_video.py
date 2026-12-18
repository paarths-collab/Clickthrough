"""Video of each browser test run (docs/video.md): a step timeline per journey, blur of sensitive elements while
the video is recorded, masks in screenshots, a receipt that links and hashes both, and exports that leave videos out
unless asked, and then only blurred ones.

Most tests drive the quick check with the fake browser of test_ct_quick. RealBrowserTests run Chromium through
Playwright and decode video frames with ffmpeg; they are skipped where Playwright, its Chromium, node or ffmpeg is
missing (each skip says which). PlaywrightTestRunTests run a Playwright test through `ct.py run` with Node's
Playwright (skipped where it, its Chromium, npx or ffmpeg is missing).
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

import yaml

from test_ct_quick import FakeApp, FakeBrowser, fake_expect, quick

ROOT = Path(__file__).resolve().parent.parent
CT = str(ROOT / 'scripts/ct.py')
PAGE = {'/': (200, '/', {'h1': 'Notes'})}
STEPS = [{'action': 'goto', 'path': '/'}, {'action': 'fill', 'selector': '#email', 'value': 'ada@example.test'},
         {'action': 'text', 'selector': 'h1', 'value': 'Notes'}]


def run_journey(test, flow, app=None, selectors=None, out=None):
    """Run one journey with the fake browser into out (a new folder by default). Returns (result, out, browser)."""
    if out is None:
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        out = Path(tmp.name)
    browser = FakeBrowser(app or FakeApp(dict(PAGE)))
    report = {'status': 'running', 'mode': 'local', 'flows': []}
    quick.run_flow(browser, fake_expect, flow, FakeApp.origin, out, report, None, selectors=selectors)
    report['status'] = quick.run_status(report['flows'])
    quick.save_report(out, report)
    return report['flows'][0], out, browser


def timeline_of(out, fid='F001'):
    return json.loads((out / fid / 'timeline.json').read_text())


class BlurWhileRecordingTests(unittest.TestCase):
    def test_every_context_blurs_before_its_first_document_and_each_step_is_checked_and_masked(self):
        result, out, browser = run_journey(self, {'id': 'F001', 'title': 't', 'steps': STEPS})
        self.assertEqual(result['status'], 'pass', result.get('error'))
        [context] = browser.contexts
        # Added to the context before the page exists: every document, frames included, starts blurred.
        self.assertEqual(context.init_scripts, [quick.blur_init_script(quick.SENSITIVE_DEFAULTS)])
        for selector in ('input[type="password" i]', '[autocomplete*="cc-" i]', '[autocomplete~="email" i]',
                         '[autocomplete~="one-time-code" i]', '[data-ct-sensitive]'):
            self.assertIn(selector, quick.SENSITIVE_DEFAULTS)
        # Once at setup (selectors the browser cannot read), then before and after each of the three steps, then
        # once more just before the context closes (the end of the video).
        self.assertEqual(len(context.blur_checks), 1 + 2 * len(STEPS) + 1)
        self.assertTrue(all(c['check'] and c['style'] == quick.BLUR_STYLE for c in context.blur_checks))
        # Every screenshot masks the same elements.
        self.assertEqual(context.masks, [(f'step-{n}.png', list(quick.SENSITIVE_DEFAULTS)) for n in (1, 2, 3)])

    def test_the_init_script_is_the_blur_function_applied_to_the_selectors(self):
        script = quick.blur_init_script(['#a', '.b c'])
        self.assertTrue(script.startswith('(' + quick.BLUR_SCRIPT + ')('))
        args = json.loads(script[len('(' + quick.BLUR_SCRIPT + ')('):-2])
        self.assertEqual(args, {'selectors': ['#a', '.b c'], 'style': quick.BLUR_STYLE, 'check': False,
                                'report': quick.BLUR_REPORT})
        self.assertIn('blur(', quick.BLUR_STYLE)
        self.assertIn('adoptedStyleSheets', quick.BLUR_SCRIPT)   # a style sheet a page's CSP does not block

    def test_extra_selectors_are_blurred_and_masked_after_the_defaults(self):
        result, out, browser = run_journey(self, {'id': 'F001', 'title': 't', 'steps': STEPS},
                                           selectors=['#account', 'input[type="password" i]'])
        expected = [*quick.SENSITIVE_DEFAULTS, '#account']
        [context] = browser.contexts
        self.assertEqual(context.init_scripts, [quick.blur_init_script(expected)])
        self.assertEqual({tuple(m) for _, m in context.masks}, {tuple(expected)})
        self.assertEqual(timeline_of(out)['blur']['selectors'], expected)

    def test_a_selector_the_browser_cannot_read_stops_the_journey_before_any_step(self):
        app = FakeApp(dict(PAGE))
        app.blur_answer = lambda page, arg: {'invalid': ['a[['], 'found': 0, 'unblurred': 0}
        with self.assertRaises(ValueError) as caught:
            run_journey(self, {'id': 'F001', 'title': 't', 'steps': STEPS}, app=app, selectors=['a[['])
        self.assertIn("sensitive selector 'a[['", str(caught.exception))
        self.assertEqual(app.requests, [])       # nothing was opened

    def test_an_unconfirmed_blur_is_recorded_and_warned_without_changing_the_result(self):
        app = FakeApp(dict(PAGE))
        app.blur_answer = lambda page, arg: ({'invalid': [], 'found': 2, 'unblurred': 1} if page.dom.get('h1')
                                             else {'invalid': [], 'found': 0, 'unblurred': 0})
        result, out, _ = run_journey(self, {'id': 'F001', 'title': 't', 'steps': STEPS}, app=app)
        self.assertEqual(result['status'], 'pass')
        self.assertEqual([s['blurred'] for s in timeline_of(out)['steps']], [False, False, False])
        self.assertIn('the blur of sensitive elements could not be confirmed at step 1', ' '.join(result['warnings']))
        # A page that cannot be asked is not blurred either.
        app.blur_answer = lambda page, arg: (_ for _ in ()).throw(RuntimeError('Execution context was destroyed'))
        result, out, _ = run_journey(self, {'id': 'F001', 'title': 't', 'steps': STEPS}, app=app)
        self.assertEqual({s['blurred'] for s in timeline_of(out)['steps']}, {False})


    def test_a_screenshot_during_a_navigation_waits_and_never_drops_the_mask(self):
        class Page:
            def __init__(self, failures, message='Navigation interrupted the evaluation'):
                self.failures, self.message, self.masks, self.waits = failures, message, [], 0

            def locator(self, selector):
                return selector

            def screenshot(self, path, full_page, mask):
                self.masks.append(mask)
                if self.failures:
                    self.failures -= 1
                    raise RuntimeError(self.message)

            def wait_for_load_state(self, state):
                self.waits += 1

            def wait_for_timeout(self, ms):
                pass
        page = Page(2)
        quick.masked_screenshot(page, 'x.png', ['#a'])
        self.assertEqual((page.masks, page.waits), ([['#a']] * 3, 2))
        page = Page(99)
        with self.assertRaises(RuntimeError):
            quick.masked_screenshot(page, 'x.png', ['#a'])
        self.assertEqual(page.masks, [['#a']] * quick.MASK_ATTEMPTS)     # every attempt masked, none without
        page = Page(1, 'Target closed')
        with self.assertRaises(RuntimeError):
            quick.masked_screenshot(page, 'x.png', ['#a'])
        self.assertEqual(len(page.masks), 1)


class SensitiveConfigTests(unittest.TestCase):
    def project(self, text=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        if text is not None:
            (root / '.clickthrough').mkdir()
            (root / quick.SENSITIVE_CONFIG).write_text(text)
        return root

    def test_selectors_come_from_clickthrough_config_yaml(self):
        self.assertEqual(quick.sensitive_config(self.project()), [])
        self.assertEqual(quick.sensitive_config(self.project('')), [])
        root = self.project('sensitive_selectors:\n  - "#account-number"\n  - ".ssn span"\n')
        self.assertEqual(quick.sensitive_config(root), ['#account-number', '.ssn span'])

    def test_bad_config_is_refused_with_its_name(self):
        for text, word in (('sensitive_selectors: "#a"\n', 'must be a list'),
                           ('sensitive_selector: ["#a"]\n', "unknown key 'sensitive_selector'"),
                           ('sensitive_selectors: ["a {} body { display: none }"]\n', 'not a CSS selector'),
                           ('sensitive_selectors: ["a; b"]\n', 'not a CSS selector'),
                           ('sensitive_selectors: [""]\n', 'must be a list'),
                           ('- a\n', 'must be a mapping'), ('sensitive_selectors: [\n', 'not valid YAML')):
            with self.subTest(text=text), self.assertRaises(ValueError) as caught:
                quick.sensitive_config(self.project(text))
            self.assertIn(word, str(caught.exception))
            self.assertIn('.clickthrough/config.yaml', str(caught.exception))

    def test_docker_mode_passes_the_hosts_selectors_to_the_run_in_the_container(self):
        command = quick.docker_command(Path('/stage'), Path('/stage/clickthrough.json'), Path('/out'), 'img', (), ['#a'])
        self.assertEqual(command[-2:], ['--sensitive-selectors', '["#a"]'])
        plain = quick.docker_command(Path('/stage'), Path('/stage/clickthrough.json'), Path('/out'), 'img')
        self.assertNotIn('--sensitive-selectors', plain)

    def test_check_records_the_selectors_and_binds_their_file(self):
        root = self.project('sensitive_selectors: ["#account"]\n')
        (root / 'clickthrough.json').write_text(json.dumps(
            {'version': 1, 'base_url': 'http://127.0.0.1:4319', 'start': ['true'],
             'flows': [{'id': 'F001', 'title': 't', 'steps': STEPS}]}))
        seen = {}
        original = quick.run_browser
        def fake_run_browser(config, root_, out, report):
            seen.update(report=dict(report))
            raise RuntimeError('no browser here')       # the run ends as an error once the report is seen
        quick.run_browser = fake_run_browser
        self.addCleanup(setattr, quick, 'run_browser', original)
        cwd = os.getcwd()
        os.chdir(root)
        self.addCleanup(os.chdir, cwd)
        self.assertEqual(quick.run(['check', '--mode', 'local', '--output', str(root / 'out')]), 2)
        report = seen['report']
        self.assertEqual(report['blur']['selectors'], [*quick.SENSITIVE_DEFAULTS, '#account'])
        self.assertEqual(report['source_files']['.clickthrough/config.yaml'],
                         hashlib.sha256((root / quick.SENSITIVE_CONFIG).read_bytes()).hexdigest())


class EndOfVideoTests(unittest.TestCase):
    # Repair round 3: the video goes on after the last step's check (its screenshot, the trace being saved, the
    # context closing). A blur that lapsed there was charged to no step, so the timeline said blurred: true at every
    # step and the export copied the video.
    def test_a_lapse_after_the_last_step_check_keeps_the_video_out_of_the_export(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        (root / 'run').mkdir()
        original = quick.VideoTimeline.end

        def end(timeline, step, *rest):
            original(timeline, step, *rest)
            if step == len(STEPS):      # a lapse the page reports while the last screenshot is taken
                timeline.report('user', {'kind': 'unblurred', 'count': 1})
        quick.VideoTimeline.end = end
        self.addCleanup(setattr, quick.VideoTimeline, 'end', original)
        result, out, _ = run_journey(self, {'id': 'F001', 'title': 't', 'steps': STEPS}, out=root / 'run')
        self.assertEqual(result['status'], 'pass')
        timeline = timeline_of(out)
        self.assertEqual([s['blurred'] for s in timeline['steps']], [True, True, True])
        self.assertEqual(timeline['blur']['lapses'], 1)
        self.assertIs(timeline['blur']['final_check'], False)
        self.assertIn('could not be confirmed after the last step', ' '.join(result['warnings']))
        shared = export(root, '--from-browser-run', 'run', '--out', 'shared.md', '--include-blurred-video')
        self.assertEqual(shared.returncode, 0, shared.stderr)
        self.assertEqual(json.loads(shared.stdout)['blurred_videos'], [])
        self.assertFalse((root / 'shared-videos').exists())
        self.assertIn('not confirmed up to the end of the video', (root / 'shared.md').read_text())

    def test_the_check_at_the_end_and_a_lapse_while_closing_are_part_of_the_timeline(self):
        def document(timeline):
            timeline.video_started('user')
            return timeline.document('F001', {'user': 'video.webm'},
                                     [{'step': 1, 'action': 'goto', 'actor': 'user', 'status': 'pass'}])
        for case in ('passes', 'fails', 'lapse while closing', 'never ran'):
            with self.subTest(case=case):
                timeline = quick.VideoTimeline(quick.sensitive_selectors())
                timeline.begin(1, True)
                timeline.end(1, True, 1)
                if case != 'never ran':
                    timeline.close(case != 'fails')
                if case == 'lapse while closing':
                    timeline.report('user', {'kind': 'restored', 'count': 1})
                doc = document(timeline)
                self.assertTrue(doc['steps'][0]['blurred'])
                self.assertIs(doc['blur']['final_check'], case == 'passes')

    def test_the_export_refuses_any_lapse_and_a_timeline_without_the_end_check(self):
        for edit in ('lapses', 'no final check', 'final check false'):
            with self.subTest(edit=edit):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                root = Path(tmp.name).resolve()
                (root / 'run').mkdir()
                run_journey(self, {'id': 'F001', 'title': 't', 'steps': STEPS}, out=root / 'run')
                summary = json.loads((root / 'run/summary.json').read_text())
                timeline = timeline_of(root / 'run')
                self.assertIs(timeline['blur']['final_check'], True)
                if edit == 'lapses':
                    timeline['blur']['lapses'] = 2
                elif edit == 'no final check':
                    del timeline['blur']['final_check']
                else:
                    timeline['blur']['final_check'] = False
                (root / 'run/F001/timeline.json').write_text(json.dumps(timeline))
                summary['flows'][0]['artifacts']['F001/timeline.json'] = hashlib.sha256(
                    (root / 'run/F001/timeline.json').read_bytes()).hexdigest()
                (root / 'run/summary.json').write_text(json.dumps(summary))
                shared = export(root, '--from-browser-run', 'run', '--out', 'shared.md', '--include-blurred-video')
                self.assertEqual(shared.returncode, 0, shared.stderr)
                self.assertFalse((root / 'shared-videos').exists())
                self.assertIn('not confirmed up to the end of the video', (root / 'shared.md').read_text())


class TimelineTests(unittest.TestCase):
    def assert_windows_in_order(self, steps, actor):
        windows = [s['video'][actor] for s in steps if 'video' in s]
        for window in windows:
            self.assertLessEqual(window['start_ms'], window['end_ms'])
        for before, after in zip(windows, windows[1:]):
            self.assertLessEqual(before['end_ms'], after['start_ms'])

    def test_a_shadow_root_found_late_is_a_lapse_in_the_timeline_and_the_playwright_hook(self):
        # Repair round 2: a shadow root the check before or after a step finds, which the check in each frame did
        # not, may have been painted sharp: the blur script reports it as "late", and both runners count it.
        self.assertIn("report('late'", quick.BLUR_SCRIPT)
        timeline = quick.VideoTimeline(quick.sensitive_selectors())
        timeline.begin(1, True)
        timeline.report('user', {'kind': 'ready'})
        timeline.report('user', {'kind': 'late', 'count': 1})
        timeline.end(1, True, 2)
        timeline.video_started('user')
        doc = timeline.document('F001', {'user': 'video.webm'},
                                [{'step': 1, 'action': 'goto', 'actor': 'user', 'status': 'pass'}])
        self.assertEqual(doc['blur']['lapses'], 1)
        self.assertFalse(doc['steps'][0]['blurred'])
        self.assertIn('message.kind === "late"', quick.playwright_hook(quick.sensitive_selectors()))

    def test_a_passing_journey_has_a_hashed_timeline_in_step_order(self):
        result, out, _ = run_journey(self, {'id': 'F001', 'title': 't', 'steps': STEPS})
        timeline = timeline_of(out)
        self.assertEqual(timeline['videos'], {'user': 'random-0.webm'})
        self.assertEqual([(s['step'], s['action'], s['result']) for s in timeline['steps']],
                         [(1, 'goto', 'done'), (2, 'fill', 'done'), (3, 'text', 'done')])
        self.assertEqual([s['result'] for s in timeline['steps']], [e['status'] for e in result['step_log']])
        self.assert_windows_in_order(timeline['steps'], 'user')
        self.assertTrue(all(s['blurred'] for s in timeline['steps']))
        # Hashed with the other evidence, so verify notices an edit.
        self.assertIn('F001/timeline.json', result['artifacts'])
        quick.verify(out)
        (out / 'F001/timeline.json').write_text(json.dumps(dict(timeline, steps=timeline['steps'][:1])))
        with self.assertRaises(ValueError) as caught:
            quick.verify(out)
        self.assertIn('F001/timeline.json', str(caught.exception))

    def test_a_failed_journey_keeps_its_result_in_the_timeline(self):
        steps = [STEPS[0], {'action': 'text', 'selector': 'h1', 'value': 'Wrong'}, STEPS[2]]
        result, out, _ = run_journey(self, {'id': 'F001', 'title': 't', 'steps': steps})
        self.assertEqual(result['status'], 'fail')
        timeline = timeline_of(out)
        self.assertEqual([s['result'] for s in timeline['steps']], ['done', 'failed', 'not run'])
        self.assertIn('video', timeline['steps'][1])        # the failed step is in the video
        self.assertNotIn('video', timeline['steps'][2])     # a step that never ran is not
        self.assert_windows_in_order(timeline['steps'], 'user')
        self.assertEqual(result['artifacts'].keys() >= {'F001/timeline.json', 'F001/random-0.webm'}, True)

    def test_each_actor_has_its_own_video_and_offsets(self):
        flow = {'id': 'F001', 'title': 't', 'actors': ['alice', 'bob'],
                'steps': [{'action': 'goto', 'path': '/', 'actor': 'alice'}, {'action': 'goto', 'path': '/', 'actor': 'bob'},
                          {'action': 'text', 'selector': 'h1', 'value': 'Notes', 'actor': 'bob'}]}
        result, out, _ = run_journey(self, flow)
        self.assertEqual(result['status'], 'pass', result.get('error'))
        timeline = timeline_of(out)
        self.assertEqual(timeline['videos'], {'alice': 'video-alice.webm', 'bob': 'video-bob.webm'})
        self.assertEqual([s['actor'] for s in timeline['steps']], ['alice', 'bob', 'bob'])
        for actor in ('alice', 'bob'):
            self.assertTrue(all(set(s['video']) == {'alice', 'bob'} for s in timeline['steps']))
            self.assert_windows_in_order(timeline['steps'], actor)

    def test_the_timeline_holds_no_typed_value(self):
        result, out, _ = run_journey(self, {'id': 'F001', 'title': 't', 'steps': STEPS})
        self.assertNotIn('ada@example.test', (out / 'F001/timeline.json').read_text())


def export(root, *args):
    return subprocess.run([sys.executable, CT, '--project', str(root), 'export', *args], cwd=root, text=True,
                          capture_output=True, timeout=60)


class ExportTests(unittest.TestCase):
    def run_folder(self, app=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        out = root / 'run'
        out.mkdir()
        run_journey(self, {'id': 'F001', 'title': 't', 'steps': STEPS}, app=app, out=out)
        return root

    def test_videos_are_left_out_by_default(self):
        root = self.run_folder()
        out = export(root, '--from-browser-run', 'run', '--out', 'shared.md')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertFalse((root / 'shared-videos').exists())
        text = (root / 'shared.md').read_text()
        self.assertNotIn('webm', text)
        self.assertIn('Private captures withheld', text)
        self.assertNotIn('blurred_videos', json.loads(out.stdout))

    def test_include_blurred_video_copies_a_confirmed_video_and_its_timeline(self):
        root = self.run_folder()
        out = export(root, '--from-browser-run', 'run', '--out', 'shared.md', '--include-blurred-video')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)['blurred_videos'], ['shared-videos/F001/video.webm',
                                                                     'shared-videos/F001/timeline.json'])
        self.assertEqual((root / 'shared-videos/F001/video.webm').read_bytes(), (root / 'run/F001/random-0.webm').read_bytes())
        text = (root / 'shared.md').read_text()
        self.assertIn('[F001/video.webm](shared-videos/F001/video.webm)', text)
        self.assertIn('not from the video', text)
        # Run again: the folder exists, so nothing is overwritten.
        again = export(root, '--from-browser-run', 'run', '--out', 'other.md', '--include-blurred-video')
        self.assertEqual(again.returncode, 0, again.stderr)
        clash = export(root, '--from-browser-run', 'run', '--out', 'shared.md', '--include-blurred-video')
        self.assertNotEqual(clash.returncode, 0)

    def test_a_video_without_a_confirmed_blur_is_never_copied(self):
        app = FakeApp(dict(PAGE))
        app.blur_answer = lambda page, arg: ({'invalid': [], 'found': 1, 'unblurred': 1} if page.dom.get('h1')
                                             else {'invalid': [], 'found': 0, 'unblurred': 0})
        root = self.run_folder(app)
        out = export(root, '--from-browser-run', 'run', '--out', 'shared.md', '--include-blurred-video')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)['blurred_videos'], [])
        self.assertFalse((root / 'shared-videos').exists())
        self.assertIn('Video withheld: the blur of sensitive elements was not confirmed at every step',
                      (root / 'shared.md').read_text())

    def test_an_edited_video_timeline_or_old_run_is_never_copied(self):
        for edit, word in (('video', 'does not match its hash'), ('timeline', 'no intact timeline.json'),
                           ('old', 'no intact timeline.json'), ('defaults', 'default sensitive elements')):
            with self.subTest(edit=edit):
                root = self.run_folder()
                summary = json.loads((root / 'run/summary.json').read_text())
                artifacts = summary['flows'][0]['artifacts']
                if edit == 'video':
                    (root / 'run/F001/random-0.webm').write_bytes(b'another video')
                elif edit == 'timeline':
                    (root / 'run/F001/timeline.json').write_text('{}')
                elif edit == 'old':     # a run from before timelines
                    (root / 'run/F001/timeline.json').unlink()
                    del artifacts['F001/timeline.json']
                else:                   # a timeline, re-hashed, that blurred nothing
                    timeline = timeline_of(root / 'run')
                    timeline['blur']['selectors'] = []
                    (root / 'run/F001/timeline.json').write_text(json.dumps(timeline))
                    artifacts['F001/timeline.json'] = hashlib.sha256((root / 'run/F001/timeline.json').read_bytes()).hexdigest()
                (root / 'run/summary.json').write_text(json.dumps(summary))
                out = export(root, '--from-browser-run', 'run', '--out', 'shared.md', '--include-blurred-video')
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertFalse((root / 'shared-videos').exists())
                self.assertIn(word, (root / 'shared.md').read_text())

    def test_the_flag_needs_a_browser_run(self):
        root = self.run_folder()
        (root / 'notes.txt').write_text('hello')
        out = export(root, 'notes.txt', '--out', 'n.txt', '--include-blurred-video')
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('--include-blurred-video goes with --from-browser-run', out.stderr)


# A test command that writes what the quick check writes for one journey: a video, its timeline, assertions.
VIDEO_TEST = '''
import json, os, sys
from pathlib import Path
folder = Path(os.environ['CT_EVIDENCE_DIR']) / 'browser' / 'F1'
folder.mkdir(parents=True)
(folder / 'abc.webm').write_bytes(bytes.fromhex('1a45dfa3') + b'video')
(folder / 'timeline.json').write_text(json.dumps({'version': 1, 'flow': 'F1', 'videos': {'user': 'abc.webm'},
    'steps': [{'step': 1, 'action': 'goto', 'actor': 'user', 'result': 'done', 'blurred': True,
               'video': {'user': {'start_ms': 10, 'end_ms': 50}}}]}))
passed = os.environ.get('CT_FIXTURE_FAIL') is None
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'page opens', 'observed': 'it did',
                                                               'passed': passed}]))
sys.exit(0 if passed else 1)
'''


class ReceiptTests(unittest.TestCase):
    def project(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        (root / 'value.txt').write_text('product')
        (root / 'clickthrough-tests').mkdir()
        (root / 'clickthrough-tests/F.py').write_text(VIDEO_TEST)
        (root / '.clickthrough').mkdir()
        registry = {'version': 2, 'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                    'flows': [{'id': 'F1', 'status': 'untested', 'test_file': 'clickthrough-tests/F.py'}]}
        (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))
        out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(root)],
                             cwd=root, text=True, capture_output=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return root, Path(out.stdout.strip()).name

    def run_flow(self, root, run_id, fail=False):
        env = {k: v for k, v in os.environ.items() if not k.startswith('CT_')}
        if fail:
            env['CT_FIXTURE_FAIL'] = '1'
        out = subprocess.run([sys.executable, CT, 'run', '--flow', 'F1', '--run-id', run_id, '--target', 'local',
                              '--environment', 'fixture', '--update', '--', sys.executable, 'clickthrough-tests/F.py'],
                             cwd=root, text=True, capture_output=True, env=env, timeout=120)
        [receipt] = (root / '.clickthrough/runs').glob('*/evidence/*/result.json')
        return out, receipt

    def status(self, root):
        out = subprocess.run([sys.executable, CT, 'status'], cwd=root, text=True, capture_output=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_the_receipt_links_the_hashed_video_and_timeline_and_an_edit_of_either_invalidates_it(self):
        for edit in ('timeline', 'video', 'link'):
            with self.subTest(edit=edit):
                root, run_id = self.project()
                out, receipt_path = self.run_flow(root, run_id)
                self.assertEqual(out.returncode, 0, out.stderr)
                receipt = json.loads(receipt_path.read_text())
                folder = receipt_path.parent.relative_to(root)
                video, timeline = f'{folder}/browser/F1/abc.webm', f'{folder}/browser/F1/timeline.json'
                self.assertEqual(receipt['videos'], [{'actor': 'user', 'video': video, 'timeline': timeline}])
                hashed = {a['path']: a['sha256'] for a in receipt['artifacts']}
                self.assertTrue({video, timeline} <= hashed.keys())
                self.assertEqual(self.status(root)['untrusted_passes'], {})
                if edit == 'timeline':
                    data = json.loads((root / timeline).read_text())
                    data['steps'][0]['video']['user']['end_ms'] = 5000
                    (root / timeline).write_text(json.dumps(data))
                elif edit == 'video':
                    (root / video).write_bytes(bytes.fromhex('1a45dfa3') + b'another video')
                else:   # the link pointed at a file that is not one of the hashed artifacts
                    receipt['videos'][0]['video'] = f'{folder}/browser/F1/other.webm'
                    receipt_path.write_text(json.dumps(receipt))
                untrusted = self.status(root)['untrusted_passes']
                self.assertIn('F1', untrusted)
                self.assertIn('video link' if edit == 'link' else 'artifact type or hash invalid', ' '.join(untrusted['F1']))

    def test_a_video_never_turns_a_failure_into_a_pass(self):
        root, run_id = self.project()
        out, receipt_path = self.run_flow(root, run_id, fail=True)
        self.assertEqual(out.returncode, 1, out.stderr)
        receipt = json.loads(receipt_path.read_text())
        self.assertEqual(receipt['status'], 'fail')
        self.assertEqual(len(receipt['videos']), 1)                 # the video is there, and changes nothing
        registry = yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())
        self.assertEqual(registry['flows'][0]['status'], 'fail')
        self.assertIn('F1', self.status(root)['next_flows'])


def missing_for_real_browser():
    """Why the real-browser tests cannot run here, or None."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return 'Playwright is not installed in this Python'
    try:
        with sync_playwright() as pw:
            pw.chromium.launch().close()
    except Exception as exc:
        return f'Chromium for Playwright cannot start: {str(exc).splitlines()[0]}'
    for tool in ('ffmpeg', 'ffprobe', 'node'):
        if not shutil.which(tool):
            return f'{tool} is not installed (frames are decoded with ffmpeg; the sample app runs on node)'
    return None


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


# A page whose sensitive fields sit at fixed places, next to a plain field with the same kind of text as a control.
FIELDS = {'plain': ('input', 'type="text"', 'PLAIN 4111 1111 1111'),
          'password': ('input', 'type="password"', 'hunter2hunter2'),
          'email': ('input', 'type="text" autocomplete="email"', 'ada@example.test'),
          'card': ('input', 'type="text" autocomplete="cc-number"', '4111 1111 1111 1111'),
          'marked': ('div', 'data-ct-sensitive', 'SSN 123-45-6789'),
          'configured': ('div', 'class="account"', 'ACCOUNT 99887766')}
APP = '''
import http.server, os, sys
FIELDS = %r
def tag(top, name, kind, attrs, value):
    style = f'position:absolute;left:40px;top:{top}px;width:520px;height:48px;font:32px monospace;border:0;margin:0;padding:0'
    if kind == 'input':
        return f'<input id="{name}" {attrs} value="{value}" style="{style}">'
    return f'<div id="{name}" {attrs} style="{style}">{value}</div>'
BODY = '<!doctype html><html><body style="margin:0;background:#fff"><h1 style="position:absolute;left:40px;top:0;margin:0;font:24px sans-serif">Fields</h1>' + ''.join(
    tag(60 + 80 * n, name, *spec) for n, (name, spec) in enumerate(FIELDS.items())) + '</body></html>'
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'ok' if self.path == '/health' else BODY.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain' if self.path == '/health' else 'text/html')
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
http.server.HTTPServer(('127.0.0.1', int(sys.argv[1])), Handler).serve_forever()
''' % (FIELDS,)


# A server for one page written by the test (page.html in its working folder).
PAGE_APP = """
import http.server, sys
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'ok' if self.path == '/health' else open('page.html', 'rb').read()
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain' if self.path == '/health' else 'text/html')
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
http.server.HTTPServer(('127.0.0.1', int(sys.argv[1])), Handler).serve_forever()
"""
ROW = 'width:520px;height:48px;font:32px monospace;border:0;margin:0;padding:0'
# What pages do that a document style sheet alone does not survive (repair round 1 of v21/x-video): the page replaces
# its own style sheets 300 ms after load and after the click, as Lit's adoptStyles(document) or theme code does; web components hold an email
# field in an open and a password field in a closed shadow root (one replaces the shadow root's sheets too); a
# show-password button makes the password field a text field; a marked element has no box (display: contents).
# Rows sit at 60 + 80 n; the plain field is the sharp control. #late appears 1.8 s after the click, so the last step
# waits, and the page replaces its sheets again inside that step (700 ms after the click).
TRICKS = {'plain': 60, 'email': 140, 'open': 220, 'closed': 300, 'pw': 380, 'contents': 460}
TRICKS_PAGE = f"""<!doctype html><html><head><style>.row{{position:absolute;left:40px;{ROW}}}</style></head>
<body style="margin:0;background:#fff">
<h1 style="position:absolute;left:40px;top:0;margin:0;font:24px sans-serif">Tricks</h1>
<input id="plain" class="row" style="top:60px" value="PLAIN 4111 1111 1111">
<input id="email" class="row" type="email" style="top:140px" value="ada@example.test">
<x-open class="row" style="top:220px;display:block"></x-open>
<x-closed class="row" style="top:300px;display:block"></x-closed>
<input id="pw" class="row" type="password" style="top:380px" value="hunter2hunter2">
<div data-ct-sensitive style="display:contents"><div class="row" style="top:460px">SSN 123-45-6789</div></div>
<button id="show" style="position:absolute;left:700px;top:380px">show</button>
<script>
customElements.define('x-open', class extends HTMLElement {{
  connectedCallback() {{
    const root = this.attachShadow({{mode: 'open'}});
    const own = new CSSStyleSheet();
    own.replaceSync('input {{ color: #000 }}');
    root.adoptedStyleSheets = [own];
    root.innerHTML = '<input type="email" style="{ROW}" value="shadow@example.test">';
  }}
}});
customElements.define('x-closed', class extends HTMLElement {{
  connectedCallback() {{
    const root = this.attachShadow({{mode: 'closed'}});
    root.innerHTML = '<input type="password" style="{ROW}" value="closedsecret99">';
  }}
}});
const replace = () => {{
  const own = new CSSStyleSheet();
  own.replaceSync('h1 {{ color: #000 }}');
  document.adoptedStyleSheets = [own];
}};
const late = () => {{
  const element = document.createElement('p');
  element.id = 'late';
  element.textContent = 'Late';
  element.style = 'position:absolute;left:700px;top:60px';
  document.body.appendChild(element);
}};
setTimeout(replace, 300);
document.getElementById('show').onclick = () => {{
  document.getElementById('pw').type = 'text';
  setTimeout(replace, 700);
  setTimeout(late, 1800);
}};
</script></body></html>"""


# Shadow roots the page gets without calling attachShadow (repair round 2 of v21/x-video): a declarative shadow root
# (<template shadowrootmode="open">, as Lit SSR and other streaming SSR emit) put in by setHTMLUnsafe after a click, or
# parsed while the page is still streaming in. Before this repair they were painted sharp until the check about
# five times a second found them, which was never reported, so the timeline said blurred: true and the export copied
# the video. Rows sit at 60 + 80 n; the plain field is the sharp control.
LATE = {'plain': 60, 'email': 140, 'marked': 220}
LATE_SHADOW = (f'<x-acct><template shadowrootmode="open">'
               f'<input type="email" style="position:absolute;left:40px;top:140px;{ROW}" value="ada@example.test">'
               f'<span data-ct-sensitive style="position:absolute;left:40px;top:220px;{ROW}">SSN 123-45-6789</span>'
               f'</template></x-acct>')
LATE_HEAD = ('<!doctype html><html><body style="margin:0;background:#fff">'
             '<h1 style="position:absolute;left:40px;top:0;margin:0;font:24px sans-serif">Late</h1>'
             f'<input id="plain" style="position:absolute;left:40px;top:60px;{ROW}" value="PLAIN 4111 1111 1111">')
SET_HTML_PAGE = LATE_HEAD + f"""<div id="box"></div><button id="go" style="position:absolute;left:700px;top:60px">go</button>
<script>
document.getElementById('go').onclick = () => {{
  setTimeout(() => document.getElementById('box').setHTMLUnsafe({json.dumps(LATE_SHADOW)}), 500);
  setTimeout(() => {{
    const element = document.createElement('p');
    element.id = 'done';
    element.textContent = 'Done';
    element.style = 'position:absolute;left:700px;top:140px';
    document.body.appendChild(element);
  }}, 1500);
}};
</script></body></html>"""
# The same shadow root streamed in: the server sends the head, waits 0.8 s, sends the shadow root, waits 1.5 s and
# ends the page (so goto, which waits for the load event, spans frames that show it).
STREAM_APP = """
import http.server, sys, time
HEAD, SHADOW = %r, %r
class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'
    def do_GET(self):
        if self.path == '/health':
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'ok')
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write((HEAD + '<!--' + ' ' * 4096 + '-->').encode())
        self.wfile.flush()
        time.sleep(0.8)
        self.wfile.write(SHADOW.encode())
        self.wfile.flush()
        time.sleep(1.5)
        self.wfile.write(b'<p id="done" style="position:absolute;left:700px;top:140px">Done</p></body></html>')
    def log_message(self, *a):
        pass
http.server.ThreadingHTTPServer(('127.0.0.1', int(sys.argv[1])), Handler).serve_forever()
""" % (LATE_HEAD, LATE_SHADOW)


# Repair round 3 of v21/x-video. Text directly inside a sensitive element that has no box (display: contents) is
# painted in its parent's box, which no filter on the element reaches: it was sharp in the video while the timeline
# said blurred: true. Rows sit at 60 + 80 n; the plain field is the sharp control. Row 140: text right in a marked
# span; 220: text two display: contents elements down; 300: an element in a project selector's display: contents
# element; 380: a marked element the page gives display: contents 0.3 s after the click (a class change).
BOXLESS = {'plain': 60, 'text': 140, 'nested': 220, 'project': 300, 'later': 380}
BOXLESS_PAGE = f"""<!doctype html><html><head><style>.row{{position:absolute;left:40px;{ROW}}}
.gone{{display:contents}}</style></head><body style="margin:0;background:#fff">
<h1 style="position:absolute;left:40px;top:0;margin:0;font:24px sans-serif">Boxless</h1>
<input id="plain" class="row" style="top:60px" value="PLAIN 4111 1111 1111">
<div class="row" style="top:140px"><span data-ct-sensitive style="display:contents">SSN 123-45-6789</span></div>
<div class="row" style="top:220px"><span data-ct-sensitive style="display:contents"><span style="display:contents">TAX 98-7654321</span></span></div>
<div class="row" style="top:300px"><span class="acct" style="display:contents"><b>ACCT 5550 1234</b></span></div>
<div class="row" style="top:380px"><span id="later" data-ct-sensitive style="display:inline-block">PIN 4242 4242</span></div>
<button id="go" style="position:absolute;left:700px;top:60px">go</button>
<script>
document.getElementById('go').onclick = () => {{
  setTimeout(() => document.getElementById('later').className = 'gone', 300);
  setTimeout(() => document.getElementById('later').style.removeProperty('display'), 350);
  setTimeout(() => {{
    const element = document.createElement('p');
    element.id = 'done';
    element.textContent = 'Done';
    element.style = 'position:absolute;left:700px;top:140px';
    document.body.appendChild(element);
  }}, 1500);
}};
</script></body></html>"""
# Repair round 4 of v21/x-video. A sensitive element with no box paints what its shadow root or a slot shows, and
# CSS-generated text: the blur script and its check walked only the element's own children, so each of these was
# sharp in the video while the timeline said blurred: true and the export copied it. Rows sit at 60 + 80 n; the plain
# field is the sharp control. 140: a custom element marked sensitive whose shadow root says :host{display:contents}
# and holds a span; 220: the same with bare text; 300: a marked slot (display: contents by default) showing light
# text; 380: a marked display: contents span holding a slot; 460: ::before text of a marked display: contents span;
# 540: a closed declarative shadow root (no script can see into it) on a marked display: contents custom element;
# 620: a closed shadow root a script attaches.
SHADOWED = {'plain': 60, 'host': 140, 'bare': 220, 'slot': 300, 'wrap': 380, 'pseudo': 460, 'closed': 540,
            'attached': 620}
CONTENTS_HOST = '<style>:host{display:contents}</style>'
SHADOWED_PAGE = f"""<!doctype html><html><head><style>.row{{position:absolute;left:40px;{ROW}}}
.ps::before{{content:"SSN 123-45-6789"}}</style></head><body style="margin:0;background:#fff">
<h1 style="position:absolute;left:40px;top:0;margin:0;font:24px sans-serif">Shadowed</h1>
<input id="plain" class="row" style="top:60px" value="PLAIN 4111 1111 1111">
<div class="row" style="top:140px"><x-card data-ct-sensitive><template shadowrootmode="open">{CONTENTS_HOST}<span>4111 1111 1111 1111</span></template></x-card></div>
<div class="row" style="top:220px"><x-card data-ct-sensitive><template shadowrootmode="open">{CONTENTS_HOST}5500 0000 0000 0004</template></x-card></div>
<div class="row" style="top:300px"><x-slot><template shadowrootmode="open"><slot data-ct-sensitive></slot></template>CARD 5555 4444</x-slot></div>
<div class="row" style="top:380px"><x-wrap><template shadowrootmode="open"><span data-ct-sensitive style="display:contents"><slot></slot></span></template>IBAN DE89 3704</x-wrap></div>
<div class="row" style="top:460px"><span data-ct-sensitive class="ps" style="display:contents"></span></div>
<div class="row" style="top:540px"><x-shut data-ct-sensitive><template shadowrootmode="closed">{CONTENTS_HOST}PIN 9876 5432</template></x-shut></div>
<div class="row" style="top:620px"><x-lock data-ct-sensitive></x-lock></div>
<p id="x" style="position:absolute;left:700px;top:60px">x</p>
<script>
customElements.define('x-lock', class extends HTMLElement {{
  connectedCallback() {{
    const root = this.attachShadow({{mode: 'closed'}});
    root.innerHTML = '{CONTENTS_HOST}<span>CVV 7531 8642</span>';
  }}
}});
</script></body></html>"""
# A page that turns the blur of its email field off with an inline !important filter after the last step's check:
# when the screenshot of the last step is taken. Playwright paints the screenshot mask with an element it adds to
# <html>; the page counts those and acts at the second (step 1's screenshot, then step 2's), so the timing does not
# depend on the machine's speed. The video goes on while the trace is saved and the context closes. Before this
# repair no check looked at that part of the video, so the export copied it.
END_PAGE = (LATE_HEAD + f"""<input id="email" type="email" style="position:absolute;left:40px;top:140px;{ROW}" value="ada@example.test">
<p id="x" style="position:absolute;left:700px;top:60px">x</p>
<script>
let added = 0;
new MutationObserver((records) => {{
  for (const record of records) added += record.addedNodes.length;
  if (added >= 2) document.getElementById('email').style.setProperty('filter', 'none', 'important');
}}).observe(document.documentElement, {{childList: true}});
</script></body></html>""")

REAL_BROWSER_MISSING = missing_for_real_browser()


@unittest.skipIf(REAL_BROWSER_MISSING, REAL_BROWSER_MISSING)
class RealBrowserTests(unittest.TestCase):
    """Chromium through Playwright, as ct.py check runs it in local mode."""

    def check(self, root, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith('CT_')}
        return subprocess.run([sys.executable, CT, 'check', '--mode', 'local', *args], cwd=root, text=True,
                              capture_output=True, env=env, timeout=300)

    def frame(self, video, seconds, width=1280, height=800):
        """One decoded frame as grey bytes, scaled to the viewport, so page coordinates apply."""
        raw = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{seconds:.3f}', '-i', str(video), '-frames:v', '1',
                              '-vf', f'scale={width}:{height}', '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
                             capture_output=True, check=True, timeout=60).stdout
        self.assertEqual(len(raw), width * height)
        return raw

    @staticmethod
    def detail(raw, top, width=1280):
        """Mean difference of neighbouring pixels across a field's text: high for sharp text, low when blurred."""
        total = count = 0
        for y in range(top + 8, top + 40):
            row = raw[y * width:(y + 1) * width]
            for x in range(48, 500):
                total, count = total + abs(row[x] - row[x + 1]), count + 1
        return total / count

    def test_sensitive_fields_are_blurred_in_sampled_frames_and_masked_in_screenshots(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        port = free_port()
        (root / 'app.py').write_text(APP)
        (root / '.clickthrough').mkdir()
        (root / '.clickthrough/config.yaml').write_text('sensitive_selectors: [".account"]\n')
        steps = [{'action': 'goto', 'path': '/'}, {'action': 'click', 'selector': '#plain'},
                 {'action': 'text', 'selector': 'h1', 'value': 'Fields'}]
        (root / 'clickthrough.json').write_text(json.dumps(
            {'version': 1, 'base_url': f'http://127.0.0.1:{port}', 'start': [sys.executable, 'app.py', str(port)],
             'flows': [{'id': 'F001', 'title': 'fields', 'steps': steps}]}))
        out = self.check(root, '--output', 'out')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        folder = root / 'out/F001'
        timeline = json.loads((folder / 'timeline.json').read_text())
        self.assertEqual([s['blurred'] for s in timeline['steps']], [True, True, True])
        self.assertEqual(timeline['steps'][-1]['sensitive_elements'], 5)     # password, email, card, marked, account
        video = folder / timeline['videos']['user']
        # Two frames inside the last step's window and one after it: each shows the fields blurred, the control sharp.
        last = timeline['steps'][-1]['video']['user']
        for seconds in (last['start_ms'] / 1000 + 0.05, last['end_ms'] / 1000 + 0.3):
            raw = self.frame(video, seconds)
            sharp = self.detail(raw, 60)
            self.assertGreater(sharp, 5, f'the plain field should be readable at {seconds:.2f}s')
            for number, name in enumerate(FIELDS):
                if name != 'plain':
                    with self.subTest(field=name, seconds=seconds):
                        self.assertLess(self.detail(raw, 60 + 80 * number), sharp / 4)
        # The screenshot masks the same fields: Playwright paints them over (magenta by default).
        shot = root / 'shot.raw'
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(folder / 'step-3.png'), '-vf', 'crop=1280:800:0:0',
                        '-f', 'rawvideo', '-pix_fmt', 'rgb24', str(shot)], check=True, timeout=60)
        pixels = shot.read_bytes()
        for number, name in enumerate(FIELDS):
            y, x = 60 + 80 * number + 24, 300
            rgb = tuple(pixels[(y * 1280 + x) * 3:(y * 1280 + x) * 3 + 3])
            with self.subTest(mask=name):
                if name == 'plain':
                    self.assertNotEqual(rgb, (255, 0, 255))
                else:
                    self.assertEqual(rgb, (255, 0, 255))

    def page_project(self, page, steps):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        port = free_port()
        (root / 'app.py').write_text(PAGE_APP)
        (root / 'page.html').write_text(page)
        (root / 'clickthrough.json').write_text(json.dumps(
            {'version': 1, 'base_url': f'http://127.0.0.1:{port}', 'start': [sys.executable, 'app.py', str(port)],
             'flows': [{'id': 'F001', 'title': 'tricks', 'steps': steps}]}))
        return root

    def test_replaced_sheets_shadow_roots_a_shown_password_and_a_boxless_mark_stay_blurred(self):
        # Before this repair each of these was sharp in the video while the timeline said blurred: true.
        steps = [{'action': 'goto', 'path': '/'}, {'action': 'click', 'selector': '#show'},
                 {'action': 'text', 'selector': '#late', 'value': 'Late'}]
        root = self.page_project(TRICKS_PAGE, steps)
        out = self.check(root, '--output', 'out')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        folder = root / 'out/F001'
        timeline = json.loads((folder / 'timeline.json').read_text())
        self.assertEqual([s['blurred'] for s in timeline['steps']], [True, True, True])
        self.assertEqual(timeline['blur']['lapses'], 0)
        video = folder / timeline['videos']['user']
        # Inside the last step's window, which holds the page's second replacement of its sheets (700 ms after the
        # click that showed the password).
        last = timeline['steps'][-1]['video']['user']
        self.assertGreater(last['end_ms'] - last['start_ms'], 1000)
        for seconds in (last['start_ms'] / 1000 + 0.1, last['end_ms'] / 1000 - 0.6, last['end_ms'] / 1000 - 0.1):
            raw = self.frame(video, seconds)
            sharp = self.detail(raw, TRICKS['plain'])
            self.assertGreater(sharp, 5, f'the plain field should be readable at {seconds:.2f}s')
            for name, top in TRICKS.items():
                if name != 'plain':
                    with self.subTest(field=name, seconds=seconds):
                        self.assertLess(self.detail(raw, top), sharp / 4)
        # The screenshots mask what a locator reaches: the open shadow root, the shown password, the boxless mark.
        shot = root / 'shot.raw'
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(folder / 'step-3.png'), '-vf', 'crop=1280:800:0:0',
                        '-f', 'rawvideo', '-pix_fmt', 'rgb24', str(shot)], check=True, timeout=60)
        pixels = shot.read_bytes()
        for name in ('email', 'open', 'pw', 'contents'):
            y, x = TRICKS[name] + 24, 300
            with self.subTest(mask=name):
                self.assertEqual(tuple(pixels[(y * 1280 + x) * 3:(y * 1280 + x) * 3 + 3]), (255, 0, 255))

    def test_a_sheet_the_page_removes_is_put_back_and_the_step_is_not_confirmed(self):
        # Emptying the list in place does not go through the setter the blur script keeps the sheet with: the
        # sheet is put back before the next frame, and the lapse is reported, so the video is never exported.
        page = TRICKS_PAGE.replace('document.adoptedStyleSheets = [own];', 'document.adoptedStyleSheets.length = 0;')
        self.assertNotEqual(page, TRICKS_PAGE)
        steps = [{'action': 'goto', 'path': '/'}, {'action': 'click', 'selector': '#show'},
                 {'action': 'text', 'selector': '#late', 'value': 'Late'}]
        root = self.page_project(page, steps)
        out = self.check(root, '--output', 'out')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)      # the video never changes a result
        timeline = json.loads((root / 'out/F001/timeline.json').read_text())
        self.assertGreaterEqual(timeline['blur']['lapses'], 1)
        self.assertFalse(timeline['steps'][-1]['blurred'])
        summary = json.loads((root / 'out/summary.json').read_text())
        self.assertIn('could not be confirmed', ' '.join(summary['flows'][0].get('warnings', [])))
        shared = subprocess.run([sys.executable, CT, 'export', '--from-browser-run', 'out', '--out', 'shared.md',
                                 '--include-blurred-video'], cwd=root, text=True, capture_output=True, timeout=60)
        self.assertEqual(shared.returncode, 0, shared.stderr)
        self.assertFalse((root / 'shared-videos').exists())
        self.assertIn('Video withheld', (root / 'shared.md').read_text())

    def frames_between(self, video, start, end, width=1280, height=800):
        """Every decoded frame from start to end (seconds) as grey bytes, scaled to the viewport."""
        raw = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{start:.3f}', '-i', str(video), '-t', f'{end - start:.3f}',
                              '-vf', f'scale={width}:{height}', '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
                             capture_output=True, check=True, timeout=120).stdout
        size = width * height
        return [raw[n:n + size] for n in range(0, len(raw) - size + 1, size)]

    @staticmethod
    def ink(raw, top, width=1280):
        """Mean grey level across a row's text area: 255 when blank, lower when anything (sharp or blurred) is there."""
        total = count = 0
        for y in range(top + 8, top + 40):
            row = raw[y * width:(y + 1) * width]
            for x in range(48, 500):
                total, count = total + row[x], count + 1
        return total / count

    def assert_late_shadow_root_blurred(self, root, window):
        """The run passes, every step is blurred without a lapse, and every frame of the window (seconds) that shows
        the shadow root's email field and marked text shows them blurred; then the export copies the video."""
        out = self.check(root, '--output', 'out')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        folder = root / 'out/F001'
        timeline = json.loads((folder / 'timeline.json').read_text())
        self.assertTrue(all(s['blurred'] for s in timeline['steps']), timeline)
        self.assertEqual(timeline['blur']['lapses'], 0)
        self.assertGreaterEqual(timeline['steps'][-1]['sensitive_elements'], 2)
        video = folder / timeline['videos']['user']
        start, end = window(timeline['steps'])
        frames = self.frames_between(video, start, end)
        self.assertGreater(len(frames), 20)
        shown = 0
        for number, raw in enumerate(frames):
            sharp = self.detail(raw, LATE['plain'])
            self.assertGreater(sharp, 5, f'the plain field should be readable in frame {number}')
            for name, top in LATE.items():
                if name != 'plain' and self.ink(raw, top) < 254:
                    shown += 1
                    with self.subTest(field=name, frame=number, at=start + number * (end - start) / len(frames)):
                        self.assertLess(self.detail(raw, top), sharp / 4)
        self.assertGreater(shown, 10, 'the shadow root should be on screen in the window')
        shared = subprocess.run([sys.executable, CT, 'export', '--from-browser-run', 'out', '--out', 'shared.md',
                                 '--include-blurred-video'], cwd=root, text=True, capture_output=True, timeout=60)
        self.assertEqual(shared.returncode, 0, shared.stderr)
        self.assertTrue((root / 'shared-videos/F001/video.webm').is_file())

    def test_a_declarative_shadow_root_put_in_by_set_html_unsafe_is_blurred_in_every_frame(self):
        # setHTMLUnsafe runs 0.5 s after the click, inside the last step's wait for #done (1.5 s after the click).
        steps = [{'action': 'goto', 'path': '/'}, {'action': 'click', 'selector': '#go'},
                 {'action': 'text', 'selector': '#done', 'value': 'Done'}]
        root = self.page_project(SET_HTML_PAGE, steps)

        def window(steps):
            last = steps[-1]['video']['user']
            self.assertGreater(last['end_ms'] - last['start_ms'], 1000)
            return last['start_ms'] / 1000, last['end_ms'] / 1000
        self.assert_late_shadow_root_blurred(root, window)

    def test_a_declarative_shadow_root_that_streams_in_late_is_blurred_in_every_frame(self):
        steps = [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': '#done', 'value': 'Done'}]
        root = self.page_project('', steps)
        (root / 'app.py').write_text(STREAM_APP)

        def window(steps):
            # The shadow root arrives 0.8 s into the response and the page ends 1.5 s later, inside goto.
            first = steps[0]['video']['user']
            self.assertGreater(first['end_ms'] - first['start_ms'], 2000)
            return first['start_ms'] / 1000, first['end_ms'] / 1000
        self.assert_late_shadow_root_blurred(root, window)

    def test_text_in_a_sensitive_element_without_a_box_is_blurred_in_every_frame(self):
        steps = [{'action': 'goto', 'path': '/'}, {'action': 'click', 'selector': '#go'},
                 {'action': 'text', 'selector': '#done', 'value': 'Done'}]
        root = self.page_project(BOXLESS_PAGE, steps)
        (root / '.clickthrough').mkdir()
        (root / '.clickthrough/config.yaml').write_text('sensitive_selectors: [".acct"]\n')
        out = self.check(root, '--output', 'out')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        folder = root / 'out/F001'
        timeline = json.loads((folder / 'timeline.json').read_text())
        self.assertEqual([s['blurred'] for s in timeline['steps']], [True, True, True], timeline)
        self.assertEqual(timeline['blur']['lapses'], 0)
        video = folder / timeline['videos']['user']
        # From the start of the first step to the end of the video (the class change, and after it), every frame
        # that shows the page.
        start = timeline['steps'][0]['video']['user']['start_ms'] / 1000
        end = timeline['steps'][-1]['video']['user']['end_ms'] / 1000 + 0.2
        frames = [raw for raw in self.frames_between(video, start, end) if self.ink(raw, BOXLESS['plain']) < 254]
        self.assertGreater(len(frames), 20)
        for number, raw in enumerate(frames):
            sharp = self.detail(raw, BOXLESS['plain'])
            self.assertGreater(sharp, 5, f'the plain field should be readable in frame {number}')
            for name, top in BOXLESS.items():
                if name != 'plain':
                    with self.subTest(field=name, frame=number):
                        self.assertLess(self.ink(raw, top), 254, f'{name} should be on screen')
                        self.assertLess(self.detail(raw, top), sharp / 4)
        self.assertIs(timeline['blur']['final_check'], True)
        shared = subprocess.run([sys.executable, CT, 'export', '--from-browser-run', 'out', '--out', 'shared.md',
                                 '--include-blurred-video'], cwd=root, text=True, capture_output=True, timeout=60)
        self.assertEqual(shared.returncode, 0, shared.stderr)
        self.assertTrue((root / 'shared-videos/F001/video.webm').is_file())

    def test_a_boxless_element_showing_a_shadow_root_slot_or_generated_text_is_blurred_in_every_frame(self):
        root = self.page_project(SHADOWED_PAGE, [{'action': 'goto', 'path': '/'},
                                                 {'action': 'text', 'selector': '#x', 'value': 'x'}])
        out = self.check(root, '--output', 'out')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        folder = root / 'out/F001'
        timeline = json.loads((folder / 'timeline.json').read_text())
        self.assertEqual([s['blurred'] for s in timeline['steps']], [True, True], timeline)
        self.assertEqual(timeline['blur']['lapses'], 0)
        self.assertIs(timeline['blur']['final_check'], True)
        video = folder / timeline['videos']['user']
        # Every frame from the start of the first step to the end of the video that shows the page.
        start = timeline['steps'][0]['video']['user']['start_ms'] / 1000
        end = timeline['steps'][-1]['video']['user']['end_ms'] / 1000 + 0.5
        frames = [raw for raw in self.frames_between(video, start, end) if self.ink(raw, SHADOWED['plain']) < 254]
        self.assertGreater(len(frames), 10)
        for number, raw in enumerate(frames):
            sharp = self.detail(raw, SHADOWED['plain'])
            self.assertGreater(sharp, 5, f'the plain field should be readable in frame {number}')
            for name, top in SHADOWED.items():
                if name != 'plain':
                    with self.subTest(field=name, frame=number):
                        self.assertLess(self.ink(raw, top), 254, f'{name} should be on screen')
                        self.assertLess(self.detail(raw, top), sharp / 4)
        shared = subprocess.run([sys.executable, CT, 'export', '--from-browser-run', 'out', '--out', 'shared.md',
                                 '--include-blurred-video'], cwd=root, text=True, capture_output=True, timeout=60)
        self.assertEqual(shared.returncode, 0, shared.stderr)
        self.assertTrue((root / 'shared-videos/F001/video.webm').is_file())

    def test_a_boxless_element_whose_shadow_root_or_slot_turns_the_blur_off_is_not_confirmed(self):
        # The check must look where the content is painted: an inline !important filter: none in the shadow root
        # (or on the slotted element) leaves it sharp, and the step is not confirmed, the video never exported.
        off = 'style="filter:none !important"'
        for name, row in (('shadow', f'<div class="row" style="top:140px"><x-card data-ct-sensitive><template '
                                     f'shadowrootmode="open">{CONTENTS_HOST}<span {off}>4111 1111 1111 1111</span>'
                                     '</template></x-card></div>'),
                          ('slot', '<div class="row" style="top:140px"><x-slot><template shadowrootmode="open">'
                                   f'<slot data-ct-sensitive></slot></template><b {off}>CARD 5555 4444</b></x-slot></div>')):
            with self.subTest(case=name):
                page = (LATE_HEAD + f'<style>.row{{position:absolute;left:40px;{ROW}}}</style>{row}'
                        '<p id="x" style="position:absolute;left:700px;top:60px">x</p></body></html>')
                root = self.page_project(page, [{'action': 'goto', 'path': '/'},
                                                {'action': 'text', 'selector': '#x', 'value': 'x'}])
                out = self.check(root, '--output', 'out')
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                timeline = json.loads((root / 'out/F001/timeline.json').read_text())
                self.assertEqual([s['blurred'] for s in timeline['steps']], [False, False], timeline)
                shared = subprocess.run([sys.executable, CT, 'export', '--from-browser-run', 'out', '--out',
                                         'shared.md', '--include-blurred-video'], cwd=root, text=True,
                                        capture_output=True, timeout=60)
                self.assertEqual(shared.returncode, 0, shared.stderr)
                self.assertFalse((root / 'shared-videos').exists())

    def test_a_blur_that_lapses_after_the_last_step_check_keeps_the_video_out_of_the_export(self):
        steps = [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': '#x', 'value': 'x'}]
        root = self.page_project(END_PAGE, steps)
        out = self.check(root, '--output', 'out')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)      # the video never changes a result
        folder = root / 'out/F001'
        timeline = json.loads((folder / 'timeline.json').read_text())
        # The setup: the filter goes after the last step's check, so every step is confirmed blurred ...
        self.assertEqual([s['blurred'] for s in timeline['steps']], [True, True], timeline)
        # ... and the video shows the email field sharp after that.
        video = folder / timeline['videos']['user']
        last = timeline['steps'][-1]['video']['user']
        frames = self.frames_between(video, last['end_ms'] / 1000, last['end_ms'] / 1000 + 3)
        self.assertTrue(any(self.detail(raw, 140) > self.detail(raw, 60) / 2 for raw in frames),
                        'the email field should be sharp in a frame after the last step')
        # The check just before the context closed found it: not confirmed to the end, never exported.
        self.assertIs(timeline['blur']['final_check'], False)
        summary = json.loads((root / 'out/summary.json').read_text())
        self.assertIn('after the last step', ' '.join(summary['flows'][0].get('warnings', [])))
        shared = subprocess.run([sys.executable, CT, 'export', '--from-browser-run', 'out', '--out', 'shared.md',
                                 '--include-blurred-video'], cwd=root, text=True, capture_output=True, timeout=60)
        self.assertEqual(shared.returncode, 0, shared.stderr)
        self.assertFalse((root / 'shared-videos').exists())
        self.assertIn('Video withheld', (root / 'shared.md').read_text())

    def test_a_page_rule_of_blur_0px_is_not_a_blur(self):
        page = LATE_HEAD + f"""<style>#email#email {{ filter: blur(0px) !important }}</style>
<input id="email" type="email" style="position:absolute;left:40px;top:140px;{ROW}" value="ada@example.test">
<p id="x" style="position:absolute;left:700px;top:60px">x</p></body></html>"""
        root = self.page_project(page, [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': '#x', 'value': 'x'}])
        out = self.check(root, '--output', 'out')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        timeline = json.loads((root / 'out/F001/timeline.json').read_text())
        self.assertEqual([s['blurred'] for s in timeline['steps']], [False, False])
        shared = subprocess.run([sys.executable, CT, 'export', '--from-browser-run', 'out', '--out', 'shared.md',
                                 '--include-blurred-video'], cwd=root, text=True, capture_output=True, timeout=60)
        self.assertEqual(shared.returncode, 0, shared.stderr)
        self.assertFalse((root / 'shared-videos').exists())

    def test_a_run_on_sample_app_under_ct_py_run_has_a_video_and_a_timeline_in_step_order(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve() / 'sample-app'
        shutil.copytree(ROOT / 'sample-app', root, ignore=shutil.ignore_patterns('tasklet.db*', 'node_modules'))
        port = free_port()
        steps = [{'action': 'goto', 'path': '/signup.html'},
                 {'action': 'fill', 'selector': 'input[name=name]', 'value': 'Ada'},
                 {'action': 'fill', 'selector': 'input[name=email]', 'value': 'ada@example.test'},
                 {'action': 'fill', 'selector': 'input[name=password]', 'value': 'correct horse battery'},
                 {'action': 'text', 'selector': 'h2', 'value': 'Create your account'},
                 {'action': 'goto', 'path': '/'},
                 {'action': 'text', 'selector': 'h2', 'value': 'Log in to Tasklet'}]
        (root / 'clickthrough.json').write_text(json.dumps(
            {'version': 1, 'base_url': f'http://127.0.0.1:{port}',
             # The database goes in the run's data folder: a file written into the product would change it.
             'start': ['sh', '-c', f'mkdir -p "$CT_DATA_DIR" && PORT={port} DB_FILE="$CT_DATA_DIR/tasklet.db" exec node '
                       '--disable-warning=ExperimentalWarning server.js'],
             'flows': [{'id': 'F001', 'title': 'Sign up', 'steps': steps}]}))
        (root / '.clickthrough').mkdir()
        registry = {'version': 2, 'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                    'flows': [{'id': 'F001', 'status': 'untested', 'test_file': 'clickthrough.json'}]}
        (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))
        new = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(root)],
                             cwd=root, text=True, capture_output=True, timeout=60)
        self.assertEqual(new.returncode, 0, new.stderr)
        env = {k: v for k, v in os.environ.items() if not k.startswith('CT_')}
        out = subprocess.run([sys.executable, CT, 'run', '--flow', 'F001', '--run-id', Path(new.stdout.strip()).name,
                              '--target', 'local', '--environment', 'sample-app', '--', sys.executable, CT, 'check',
                              '--mode', 'local', '--flow', 'F001'],
                             cwd=root, text=True, capture_output=True, env=env, timeout=300)
        [summary] = (root / '.clickthrough/runs').glob('*/evidence/*/browser/summary.json')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr + summary.read_text())
        [receipt_path] = (root / '.clickthrough/runs').glob('*/evidence/*/result.json')
        receipt = json.loads(receipt_path.read_text())
        self.assertEqual(receipt['status'], 'pass')
        [link] = receipt['videos']
        hashed = {a['path']: a['sha256'] for a in receipt['artifacts']}
        self.assertTrue({link['video'], link['timeline']} <= hashed.keys())
        timeline = json.loads((root / link['timeline']).read_text())
        self.assertEqual([(s['step'], s['action'], s['result']) for s in timeline['steps']],
                         [(n, s['action'], 'done') for n, s in enumerate(steps, 1)])
        windows = [s['video']['user'] for s in timeline['steps']]
        starts = [w['start_ms'] for w in windows]
        self.assertEqual(starts, sorted(starts))
        for before, after in zip(windows, windows[1:]):
            self.assertLessEqual(before['start_ms'], before['end_ms'])
            self.assertLessEqual(before['end_ms'], after['start_ms'])
        self.assertTrue(all(s['blurred'] for s in timeline['steps']))
        self.assertGreaterEqual(timeline['steps'][3]['sensitive_elements'], 2)    # the email and password fields
        # The video is at least as long as the timeline says: the last step ends inside it.
        probe = subprocess.run(['ffprobe', '-v', 'error', '-count_frames', '-select_streams', 'v:0', '-show_entries',
                                'stream=nb_read_frames,r_frame_rate', '-of', 'json', str(root / link['video'])],
                               capture_output=True, text=True, check=True, timeout=60)
        stream = json.loads(probe.stdout)['streams'][0]
        numerator, denominator = (int(n) for n in stream['r_frame_rate'].split('/'))
        seconds = int(stream['nb_read_frames']) * denominator / numerator
        self.assertGreaterEqual(seconds + 0.5, windows[-1]['end_ms'] / 1000)



def playwright_modules():
    """(the node_modules folder that holds Node's Playwright, None) or (None, why it cannot run here)."""
    cli = shutil.which('playwright')
    for tool in ('node', 'npx', 'ffmpeg'):
        if not shutil.which(tool):
            return None, f'{tool} is not installed'
    if not cli or Path(cli).resolve().name != 'cli.js':
        return None, 'Playwright for Node is not installed (no playwright command)'
    modules = Path(cli).resolve().parent.parent
    probe = subprocess.run(['node', '-e', 'require(process.argv[1]).chromium.launch().then(b => b.close())',
                            str(modules / 'playwright')], capture_output=True, text=True, timeout=120)
    if probe.returncode:
        return None, 'Chromium for Node Playwright cannot start: ' + (probe.stderr.strip().splitlines() or ['?'])[-1]
    return modules, None


PLAYWRIGHT_TEST = r"""const { test, expect } = require('playwright/test');
const fs = require('fs');
const ROW = 'position:absolute;left:40px;width:520px;height:48px;font:32px monospace;border:0;margin:0;padding:0';
test('fields', async ({ page }) => {
  await page.setContent(`<body style="margin:0;background:#fff">
    <input id="plain" style="top:60px;${ROW}" value="PLAIN 4111 1111 1111">
    <input id="email" type="email" style="top:140px;${ROW}">
    <input id="pw" type="password" style="top:220px;${ROW}" value="hunter2hunter2">
    <div data-ct-sensitive style="top:300px;${ROW}">SSN 123-45-6789</div>
    <button id="show" style="position:absolute;left:700px;top:220px"
            onclick="document.getElementById('pw').type = 'text'">show</button></body>`);
  await page.locator('#email').fill('ada@example.test');
  await page.locator('#show').click();
  await page.waitForTimeout(800);
  await expect(page.locator('#pw')).toHaveValue('hunter2hunter2');
  fs.writeFileSync(process.env.CT_ASSERTIONS_FILE,
                   JSON.stringify([{expected: 'fields kept', observed: 'fields kept', passed: true}]));
});
"""
NODE_MODULES, NODE_PLAYWRIGHT_MISSING = playwright_modules()


class PlaywrightTestDetectionTests(unittest.TestCase):
    def test_the_hook_is_loaded_for_playwright_test_runs_only(self):
        import importlib.util
        if str(ROOT / 'scripts') not in sys.path:     # ct.py finds ct_core and ct_quick next to itself
            sys.path.insert(0, str(ROOT / 'scripts'))
            self.addCleanup(sys.path.remove, str(ROOT / 'scripts'))
        spec = importlib.util.spec_from_file_location('ct_under_video_test', ROOT / 'scripts/ct.py')
        ct = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ct)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for command in (['npx', 'playwright', 'test', 'a.spec.js'], ['pnpm', 'exec', 'playwright', 'test', 'a.spec.js'],
                        ['node_modules/.bin/playwright', 'test', 'a.spec.js', '--project', 'x']):
            self.assertTrue(ct.runs_playwright_test(root, command, 'a.spec.js'), command)
        for command in (['python3', 'a.py'], ['npx', 'jest', 'a.spec.js'], ['npx', 'playwright', 'show-report']):
            self.assertFalse(ct.runs_playwright_test(root, command, 'a.py'), command)
            self.assertIsNone(ct.playwright_video_hook(root, command, 'a.py'))
        # An adopted Playwright test: the wrapper ct-adopt.py wrap writes runs `npx playwright test FILE`.
        spec = importlib.util.spec_from_file_location('ct_adopt_for_video', ROOT / 'scripts/ct-adopt.py')
        adopt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adopt)
        (root / 'tests').mkdir()
        (root / 'tests/a.spec.js').write_text('// test\n')
        (root / 'F1.sh').write_text(adopt.wrapper_script({'runner': 'playwright', 'path': 'tests/a.spec.js'}, None,
                                                         'F1', [], []))
        self.assertTrue(ct.runs_playwright_test(root, ['bash', 'F1.sh'], 'F1.sh'))
        (root / 'F2.sh').write_text(adopt.wrapper_script({'runner': 'jest', 'path': 'tests/a.spec.js'}, None,
                                                         'F2', [], []))
        self.assertFalse(ct.runs_playwright_test(root, ['bash', 'F2.sh'], 'F2.sh'))
        hook = ct.playwright_video_hook(root, ['npx', 'playwright', 'test', 'a.spec.js'], 'a.spec.js')
        self.assertIn(json.dumps(quick.blur_init_script(quick.SENSITIVE_DEFAULTS)), hook)
        self.assertIn('runBeforeCreateBrowserContext', hook)
        # The project's own selectors, and a bad config.yaml stops the run before anything runs.
        (root / '.clickthrough').mkdir()
        (root / '.clickthrough/config.yaml').write_text('sensitive_selectors: ["#account"]\n')
        hook = ct.playwright_video_hook(root, ['npx', 'playwright', 'test', 'a.spec.js'], 'a.spec.js')
        self.assertIn(json.dumps(quick.blur_init_script([*quick.SENSITIVE_DEFAULTS, '#account'])), hook)
        (root / '.clickthrough/config.yaml').write_text('sensitive_selectors: ["a{b}"]\n')
        with self.assertRaises(ValueError):
            ct.playwright_video_hook(root, ['npx', 'playwright', 'test', 'a.spec.js'], 'a.spec.js')


@unittest.skipIf(NODE_PLAYWRIGHT_MISSING, NODE_PLAYWRIGHT_MISSING)
class PlaywrightTestRunTests(unittest.TestCase):
    """A Playwright test that ct.py run starts (`npx playwright test FILE`) is recorded on video with sensitive
    elements blurred, and gets a timeline the receipt links."""

    def test_a_playwright_test_run_has_a_blurred_video_and_a_linked_timeline(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        (root / 'node_modules').symlink_to(NODE_MODULES)
        (root / 'clickthrough-tests').mkdir()
        (root / 'clickthrough-tests/fields.spec.js').write_text(PLAYWRIGHT_TEST)
        (root / '.clickthrough').mkdir()
        registry = {'version': 2, 'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                    'flows': [{'id': 'F1', 'status': 'untested', 'test_file': 'clickthrough-tests/fields.spec.js'}]}
        (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))
        new = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(root)],
                             cwd=root, text=True, capture_output=True, timeout=60)
        self.assertEqual(new.returncode, 0, new.stderr)
        env = {k: v for k, v in os.environ.items() if not k.startswith('CT_') and k not in ('NODE_OPTIONS', 'NODE_PATH')}
        out = subprocess.run([sys.executable, CT, 'run', '--flow', 'F1', '--run-id', Path(new.stdout.strip()).name,
                              '--target', 'local', '--environment', 'fixture', '--', 'npx', 'playwright', 'test',
                              'clickthrough-tests/fields.spec.js'],
                             cwd=root, text=True, capture_output=True, env=env, timeout=300)
        receipts = list((root / '.clickthrough/runs').glob('*/evidence/*/result.json'))
        self.assertEqual(len(receipts), 1, out.stdout + out.stderr)
        receipt = json.loads(receipts[0].read_text())
        self.assertEqual(receipt['status'], 'pass', out.stdout + out.stderr)
        [link] = receipt['videos']
        hashed = {a['path'] for a in receipt['artifacts']}
        self.assertTrue({link['video'], link['timeline']} <= hashed)
        timeline = json.loads((root / link['timeline']).read_text())
        self.assertEqual(timeline['runner'], 'playwright-test')
        self.assertEqual([s['action'] for s in timeline['steps']],
                         ['page.setContent', 'locator.fill', 'locator.click', 'page.waitForTimeout',
                          'Expect "toHaveValue"'])
        self.assertEqual({(s['result'], s['blurred']) for s in timeline['steps']}, {('done', True)})
        windows = [s['video']['page-1'] for s in timeline['steps']]
        for before, after in zip(windows, windows[1:]):
            self.assertLessEqual(before['start_ms'], before['end_ms'])
            self.assertLessEqual(before['end_ms'], after['start_ms'])
        self.assertNotIn('ada@example.test', (root / link['timeline']).read_text())
        # Frames inside the wait, after the email was typed and the password shown: blurred, the control sharp.
        wait = windows[3]
        video = root / link['video']
        for seconds in (wait['start_ms'] / 1000 + 0.2, wait['end_ms'] / 1000 - 0.2):
            raw = RealBrowserTests.frame(self, video, seconds, 1280, 720)
            sharp = RealBrowserTests.detail(raw, 60)
            self.assertGreater(sharp, 5, f'the plain field should be readable at {seconds:.2f}s')
            for top in (140, 220, 300):
                with self.subTest(top=top, seconds=seconds):
                    self.assertLess(RealBrowserTests.detail(raw, top), sharp / 4)


if __name__ == '__main__':
    unittest.main()
