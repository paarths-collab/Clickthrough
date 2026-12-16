"""`ct.py export --from-browser-run`: a quick-check report that can be shared without its captures."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
CT = str(ROOT / 'scripts/ct.py')
TOKEN = 'Bearer abcdef0123456789abcdef'


def export(root, *args, cwd=None, home=None):
    env = dict(os.environ, HOME=home) if home is not None else None
    return subprocess.run([sys.executable, CT, '--project', str(root), 'export', *args], cwd=cwd or root, text=True,
                          capture_output=True, timeout=60, env=env)


def summary(root):
    """What ct.py check writes, with every kind of private detail a real one can hold."""
    root = Path(root).resolve()
    return {
        'run_id': 'a' * 32, 'recorded_at': '2026-01-02T03:04:05+00:00', 'version': 1, 'status': 'fail', 'mode': 'local',
        'source_files': {'clickthrough.json': 'b' * 64}, 'config_sha256': 'b' * 64, 'configured_flows': 3, 'selected_flows': 2,
        'duration_seconds': 4.2,
        'flows': [
            {'id': 'F001', 'title': 'Sign in', 'status': 'fail',
             'steps': [{'action': 'goto', 'path': '/login'},
                       {'action': 'fill', 'selector': '#password', 'value': 'hunter2-secret'},
                       {'action': 'click', 'selector': 'button[type=submit]'},
                       {'action': 'text', 'selector': 'h1', 'value': 'Welcome back'},
                       {'action': 'accessibility', 'impact': 'serious'}],
             'step_log': [{'description': 'Open /login', 'status': 'passed'},
                          {'description': 'Enter “hunter2-secret” into #password', 'status': 'passed'},
                          {'description': 'Click button[type=submit]', 'status': 'passed'},
                          {'description': 'Confirm h1 displays “Welcome back”', 'status': 'failed', 'flag': 'failed here'},
                          {'description': 'Run axe-core', 'status': 'not run'}],
             'error': f'Step 4: h1 not found; see {root}/.clickthrough/runs/browser-1/F001/trace.zip and '
                      f'{Path.home()}/notes.txt; request sent Authorization: {TOKEN}',
             'warnings': ['console error: token=abc123def456 was rejected'],
             'accessibility': [{'step': 5, 'violations': 2, 'failing': 1, 'impact_threshold': 'serious', 'axe_version': '4.10.2',
                                'artifact': 'F001/axe-5.json'}],
             'artifacts': {'F001/trace.zip': 'c' * 64, 'F001/failure.png': 'd' * 64, 'F001/video.webm': 'e' * 64,
                           'F001/axe-5.json': 'f' * 64}},
            {'id': 'F002', 'title': 'Homepage loads', 'status': 'pass',
             'steps': [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': 'h1', 'value': 'Hello'}],
             'artifacts': {'F002/step-2.png': '1' * 64}},
        ],
        'changes': [{'id': 'F001', 'before': 'pass', 'after': 'fail'}, {'id': 'F009', 'before': 'pass', 'after': 'removed'}],
        'comparison_note': 'Statuses only; changed requirements or environments can explain differences.',
    }


class FileExportTest(unittest.TestCase):
    def test_redact_key_applies_to_text_files_and_strings_inside_json(self):
        lines = ['email: person0@example.com', 'GET /x?email=person1@example.com&page=2',
                 '{"email": "person2@example.com", "id": 7}', "{'email': 'person3@example.com'}",
                 '**Email** : Person Four <person4@example.com>', 'email=Person Five <person5@example.com> status=200',
                 'email: "Person" person6@example.com', 'log {\\"email\\": \\"person7@example.com\\"}',
                 'user_email_count: 3']
        with tempfile.TemporaryDirectory() as tmp:
            for suffix in ('.log', '.txt', '.md', '.json', '.jsonl'):
                text = '\n'.join(lines)
                if suffix.startswith('.json'):
                    text = json.dumps({'note': text, 'email': 'person8@example.com'})
                (Path(tmp) / f'in{suffix}').write_text(text + '\n')
                out = export(tmp, f'in{suffix}', '--out', f'out{suffix}{suffix}', '--redact-key', 'Email')
                self.assertEqual(out.returncode, 0, out.stderr)
                made = (Path(tmp) / f'out{suffix}{suffix}').read_text()
                self.assertNotRegex(made, r'person\d@|Person F', suffix)
                for kept in ('&page=2', 'status=200', 'user_email_count: 3'):
                    self.assertIn(kept, made, suffix)
                if suffix in ('.log', '.txt', '.md'):
                    self.assertIn('"id": 7', made)


class BrowserRunExportTest(unittest.TestCase):
    def project(self, tmp, data=None):
        run = Path(tmp) / '.clickthrough/runs/browser-1'
        run.mkdir(parents=True)
        (run / 'summary.json').write_text(json.dumps(data or summary(tmp)))
        (run / 'report.html').write_text('<a href="F001/trace.zip">trace</a>')
        return '.clickthrough/runs/browser-1'

    def test_report_has_the_results_and_none_of_the_private_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.project(tmp)
            out = export(tmp, '--from-browser-run', folder, '--out', 'shared/check.md')
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'shared/check.md').read_text()
            for wanted in ('F001', 'F002', 'Sign in', 'fail', 'pass', 'Mode: local', 'not a whole-product readiness verdict',
                           '2 checked of 3 configured', 'Open /login', '<entered text>', '#password', 'Welcome back',
                           'failed here', '2 violation(s), 1 at or above serious', 'h1 not found',
                           'Private captures withheld: 4', 'Private captures withheld: 1', 'F001: pass → fail', 'F009: pass → removed',
                           'Statuses only'):
                self.assertIn(wanted, text)
            for private in ('hunter2-secret', 'trace.zip', 'failure.png', 'video.webm', 'axe-5.json', 'step-2.png',
                            str(Path(tmp).resolve()), tmp, str(Path.home()), TOKEN, 'abcdef0123456789abcdef', 'abc123def456'):
                self.assertNotIn(private, text)
            self.assertIn('<project>', text)
            self.assertIn('<home>', text)
            printed = json.loads(out.stdout)
            self.assertEqual(printed['export'], 'shared/check.md')
            self.assertEqual(printed['withheld_captures'], 5)
            self.assertIn('review_required', printed)
            # The source is untouched.
            self.assertEqual(json.loads((Path(tmp) / folder / 'summary.json').read_text()), summary(tmp))

    def test_existing_destination_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.project(tmp)
            (Path(tmp) / 'check.md').write_text('mine')
            out = export(tmp, '--from-browser-run', folder, '--out', 'check.md')
            self.assertEqual(out.returncode, 1)
            self.assertIn('new file', out.stderr)
            self.assertEqual((Path(tmp) / 'check.md').read_text(), 'mine')

    def test_bad_sources_and_destinations_are_refused_with_the_reason(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            folder = self.project(tmp)
            (Path(outside) / 'summary.json').write_text(json.dumps(summary(tmp)))
            (Path(tmp) / 'input.json').write_text('{}')
            for args, word in ((['--from-browser-run', 'no-such-folder', '--out', 'a.md'], 'summary.json'),
                               (['--from-browser-run', outside, '--out', 'a.md'], 'inside the project'),
                               (['--from-browser-run', folder, '--out', 'a.html'], '.md'),
                               (['--from-browser-run', folder, '--out', '../a.md'], 'inside the project'),
                               (['input.json', '--from-browser-run', folder, '--out', 'a.md'], 'one source'),
                               (['--out', 'a.md'], 'one source')):
                with self.subTest(args=args):
                    out = export(tmp, *args)
                    self.assertEqual(out.returncode, 1, out.stdout)
                    self.assertIn(word, out.stderr)
                    self.assertNotIn('Traceback', out.stderr)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ['.clickthrough', 'input.json'])

    def test_known_secret_signatures_and_extra_patterns_are_masked(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = summary(tmp)
            data['flows'][1]['title'] = 'Key ' + 'AKIA' + 'ABCDEFGHIJKLMNOP' + ' pasted in a title for customer-4711'
            folder = self.project(tmp, data)
            out = export(tmp, '--from-browser-run', folder, '--out', 'a.md', '--redact-pattern', r'customer-\d+')
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            self.assertNotIn('AKIAABCDEFGHIJKLMNOP', text)
            self.assertNotIn('customer-4711', text)
            self.assertIn('Key <redacted> pasted in a title for <redacted>', text)

    def test_the_folder_can_be_named_by_its_report_and_from_another_folder(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as elsewhere:
            folder = self.project(tmp)
            absolute = str(Path(tmp).resolve() / folder / 'report.html')
            out = export(tmp, '--from-browser-run', absolute, '--out', 'a.md', cwd=elsewhere)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('F001', (Path(tmp) / 'a.md').read_text())
            self.assertEqual(os.listdir(elsewhere), [])

    def test_a_real_step_description_never_carries_the_typed_text(self):
        # Every action ct_quick can describe, each with a fill beside it.
        sys.path.insert(0, str(ROOT / 'scripts'))
        from ct_quick import ASSERTIONS, FAULT_FIELDS
        with tempfile.TemporaryDirectory() as tmp:
            data = summary(tmp)
            steps = [{'action': 'fill', 'selector': '#a', 'value': 'hunter2-secret'}]
            steps += [{'action': name, 'selector': '#b', 'value': 'shown text', 'path': '/p', 'method': 'GET'}
                      for name in sorted({*ASSERTIONS, *FAULT_FIELDS, 'goto', 'click', 'reload'})]
            steps.append({'action': 'together', 'steps': [{'actor': 'ann', 'action': 'fill', 'selector': '#c', 'value': 'hunter2-secret'}]})
            data['flows'] = [{'id': 'F001', 'title': 't', 'status': 'pass', 'steps': steps}]
            folder = self.project(tmp, data)
            out = export(tmp, '--from-browser-run', folder, '--out', 'a.md')
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            self.assertNotIn('hunter2-secret', text)
            self.assertIn(f'{len(steps)}. ', text)

    def test_an_absolute_path_outside_the_project_and_home_is_not_shared(self):
        # A quick check run with --output in a temporary folder names that folder in its errors.
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as other:
            data = summary(tmp)
            data['flows'][0]['error'] = (f'h1 not found; see {other}/F001/trace.png, {Path(other).resolve()}/F001/log.txt '
                                         'and /usr/local/share/ci-runner/run.log, /work/out/F001/x.png at http://127.0.0.1:4318/login')
            folder = self.project(tmp, data)
            out = export(tmp, '--from-browser-run', folder, '--out', 'a.md')
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            for private in (other, str(Path(other).resolve()), '/usr/local/share', 'ci-runner', '/work/out'):
                self.assertNotIn(private, text)
            for kept in ('h1 not found', 'Open /login', 'http://127.0.0.1:4318/login', '<local path>'):
                self.assertIn(kept, text)

    def test_paths_after_a_colon_in_a_file_url_or_with_spaces_are_not_shared(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = summary(tmp)
            data['flows'][0]['error'] = ('page.goto: net::ERR_FILE_NOT_FOUND at file:///opt/acme-internal/site/index.html; '
                                         'log written to:/srv/ci-agent-7/build/log.txt; trace in /Volumes/Jane Doe Backup/proj/'
                                         'run.log; retry at http://127.0.0.1:4318/login')
            folder = self.project(tmp, data)
            out = export(tmp, '--from-browser-run', folder, '--out', 'a.md')
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            for private in ('acme-internal', 'ci-agent-7', '/srv', 'Jane', 'Doe', 'Backup', 'run.log'):
                self.assertNotIn(private, text)
            for kept in ('net::ERR_FILE_NOT_FOUND', 'log written to:', 'http://127.0.0.1:4318/login'):
                self.assertIn(kept, text)

    def test_the_routes_a_journey_opened_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = summary(tmp)
            data['flows'] = [{'id': 'F001', 'title': 't', 'status': 'pass',
                              'steps': [{'action': 'goto', 'path': '/home/dashboard'},
                                        {'action': 'goto', 'path': '/users/42/orders'},
                                        {'action': 'goto', 'path': '/private/messages/1'}]}]
            folder = self.project(tmp, data)
            out = export(tmp, '--from-browser-run', folder, '--out', 'a.md')
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            for kept in ('/home/dashboard', '/users/42/orders', '/private/messages/1'):
                self.assertIn(kept, text)
            self.assertNotIn('<local path>', text)

    def test_long_spaced_names_spaced_file_names_and_paths_after_an_option_are_not_shared(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = summary(tmp)
            data['flows'][0]['error'] = ('copied to /Volumes/My Very Big Backup Disk/proj/x.txt done; copied to '
                                         '/Volumes/Jane Doe Backup/My Notes.txt done; cc -I/opt/acme-internal/include '
                                         'failed; wrote /home/ci/out/Final Report.pdf; retry at http://127.0.0.1:4318/login')
            folder = self.project(tmp, data)
            out = export(tmp, '--from-browser-run', folder, '--out', 'a.md')
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            for private in ('Big Backup', 'Disk', 'x.txt', 'Jane', 'Notes.txt', 'acme-internal', 'Final', 'Report.pdf'):
                self.assertNotIn(private, text)
            for kept in ('copied to <local path> done', 'cc -I<local path> failed', 'http://127.0.0.1:4318/login'):
                self.assertIn(kept, text)

    def test_paths_behind_a_prefix_in_another_case_or_with_a_bracketed_tail_are_not_shared(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = summary(tmp)
            home = str(Path.home())
            data['flows'][0]['error'] = (
                f'ENOENT {home.swapcase()}/secret/key.txt; Failed to load http://localhost:5173/@fs/opt/acme-internal/a.ts; '
                'webpack:///opt/acme-internal/src/a.js and //opt/acme-internal/x.js; cc -isystem/opt/acme-internal/include; '
                'path-/opt/acme-internal/s.js; /opt/work/Projects (acme-merger)/client/app.js; '
                '/opt/work/app/[tenant-acme]/page.tsx; /opt/work/a,b/secret-client/x.js; '
                'retry at http://127.0.0.1:4318/home/dashboard done')
            folder = self.project(tmp, data)
            out = export(tmp, '--from-browser-run', folder, '--out', 'a.md')
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            for private in ('acme-internal', 'acme-merger', 'client/app.js', 'tenant-acme', 'page.tsx',
                            Path(home).name.swapcase()):
                self.assertNotIn(private, text)
            for kept in ('ENOENT <home>/secret/key.txt', 'http://localhost:5173/@fs<local path>', 'cc -isystem<local path>',
                         'http://127.0.0.1:4318/home/dashboard done'):
                self.assertIn(kept, text)

    def test_a_journeys_own_route_stays_in_its_title_and_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = summary(tmp)
            data['flows'] = [{'id': 'F001', 'title': 'A signed-out visitor cannot read /private/messages/1', 'status': 'fail',
                              'steps': [{'action': 'goto', 'path': '/home/dashboard'},
                                        {'action': 'denied', 'method': 'GET', 'path': '/private/messages/1',
                                         'status': [403, 404]}],
                              'error': 'Step 2: denied: GET /private/messages/1 answered 200, expected 403 or 404; '
                                       'log in /private/var/ci/log.txt',
                              'warnings': ['navigation to /home/dashboard was slow']}]
            folder = self.project(tmp, data)
            out = export(tmp, '--from-browser-run', folder, '--out', 'a.md')
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            self.assertIn('## F001 · A signed-out visitor cannot read /private/messages/1: fail', text)
            self.assertIn('Error: Step 2: denied: GET /private/messages/1 answered 200, expected 403 or 404; log in '
                          '<local path>', text)
            self.assertIn('- navigation to /home/dashboard was slow', text)
            self.assertNotIn('/private/var', text)

    def test_a_home_at_the_file_system_root_does_not_rewrite_every_slash(self):
        # Sweep N102: HOME=/ (a container user) made every / in the report <home>.
        with tempfile.TemporaryDirectory() as tmp:
            data = summary(tmp)
            data['flows'][0]['error'] = 'h1 not found; log in /srv/ci-agent-7/log.txt; retry at http://127.0.0.1:4318/login'
            folder = self.project(tmp, data)
            out = export(tmp, '--from-browser-run', folder, '--out', 'a.md', home='/')
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            self.assertNotIn('<home>', text)
            for kept in ('Open /login', 'retry at http://127.0.0.1:4318/login', 'log in <local path>', 'F001: pass → fail'):
                self.assertIn(kept, text)
            for private in ('ci-agent-7', str(Path(tmp).resolve())):
                self.assertNotIn(private, text)

    def test_a_sibling_folder_that_shares_the_homes_prefix_is_not_shared_in_part(self):
        # Sweep N102: with HOME=/x/al, /x/alice/... became <home>ice/... in every spelling of the home.
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as users:
            home, sibling = Path(users).resolve() / 'al', Path(users).resolve() / 'alice'
            home.mkdir(), sibling.mkdir()
            data = summary(tmp)
            data['flows'][0]['error'] = f'h1 not found; see {sibling}/secret-client/notes.txt and {home}/x.txt'
            data['flows'][0]['warnings'] = [f'slow; profile in {sibling}']
            folder = self.project(tmp, data)
            out = export(tmp, '--from-browser-run', folder, '--out', 'a.md', home=str(home))
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            for private in ('<home>ice', 'secret-client', 'alice', users):
                self.assertNotIn(private, text)
            self.assertIn('<home>/x.txt', text)
            self.assertIn('- slow; profile in <local path>', text)

    def test_a_sibling_whose_name_goes_on_with_any_character_is_not_shared_as_the_home_or_project(self):
        # Sweep N102: the whole-folder guard stopped only at letters, digits, . and -, so a sibling named
        # "<project> copy", "<project> (1)", "al+work" or "al@corp" was shared as <project> copy/secret-client/... and
        # the absolute path scrub no longer saw the private folders under it; so was "<project>, Inc" or "al. copy",
        # whose closing punctuation was taken for the end of the folder.
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as users:
            home = Path(users).resolve() / 'al'
            home.mkdir()
            project = Path(tmp).resolve()
            siblings = [f'{project} copy', f'{project} (1)', f'{project}+old', f'{home}+work', f'{home}@corp',
                        f'{home}~old', f'{home}=x', f'{home},bak', f'{home}(1)', f"{home}'s", f'{home} my old copy',
                        # Closing punctuation, then spaced words that go on with a / (sweep N102 repair).
                        f'{project}, Inc', f'{project}. copy', f'{project}) bak', f'{home}, old', f'{home}. copy',
                        f'{home}! copy', f'{home}: old', f'{home}.. x', f'{home}? x', f'{home}. my old copy']
            data = summary(tmp)
            data['flows'][0]['error'] = 'h1 not found; ' + '; '.join(
                f'see {s}/secret-client-{n}/contract.txt' for n, s in enumerate(siblings))
            data['flows'][0]['warnings'] = [f'slow; in {home}/x.txt, ({project}), "{home}" and {project}.']
            folder = self.project(tmp, data)
            out = export(tmp, '--from-browser-run', folder, '--out', 'a.md', home=str(home))
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            self.assertNotIn('secret-client', text)
            self.assertNotIn(users, text)
            self.assertNotIn(str(project), text)
            self.assertNotIn('contract', text)
            self.assertIn('- slow; in <home>/x.txt, (<project>), "<home>" and <project>.', text)

    def test_a_project_in_the_home_followed_by_a_quoted_path_is_still_the_project(self):
        # Sweep N102 repair: closing punctuation ends the project only when no spaced words go on with a /; a quoted
        # path that follows is a path of its own, not more of the project's name.
        with tempfile.TemporaryDirectory() as users:
            home = Path(users).resolve() / 'al'
            project = home / 'proj'
            project.mkdir(parents=True)
            data = summary(project)
            data['flows'][0]['error'] = f'h1 not found; see {project}, Inc/secret-client/contract.pdf'
            data['flows'][0]['warnings'] = [f'slow; in ({project}), "{home}/x.txt" and {project}.']
            folder = self.project(project, data)
            out = export(project, '--from-browser-run', folder, '--out', 'a.md', home=str(home))
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (project / 'a.md').read_text()
            self.assertNotIn('<project>, Inc', text)
            self.assertNotIn(users, text)
            self.assertIn('- slow; in (<project>), "<home>/x.txt" and <project>.', text)

    @unittest.skipUnless(os.path.isdir(str(Path(tempfile.gettempdir()).resolve()).swapcase()),
                         'needs a case-insensitive disk (macOS, Windows)')
    def test_a_sibling_of_the_home_in_another_letter_case_is_not_shared(self):
        # Sweep N102 on a case-insensitive disk: a tool may report /users/alice for /Users/alice, which matched the home
        # /Users/al case-insensitively (<home>ice) and, once whole folders only are replaced, must not slip through
        # as a path under an unknown root folder.
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as users:
            home, sibling = Path(users).resolve() / 'al', Path(users).resolve() / 'alice'
            home.mkdir(), sibling.mkdir()
            data = summary(tmp)
            data['flows'][0]['error'] = f'h1 not found; see {str(sibling).swapcase()}/secret-client/b.txt'
            folder = self.project(tmp, data)
            out = export(tmp, '--from-browser-run', folder, '--out', 'a.md', home=str(home))
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            for private in ('<home>ice', 'secret-client', 'ALICE'):
                self.assertNotIn(private, text)
            self.assertIn('see <local path>', text)

    def test_plain_json_export_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = {'password': 'fake-password', 'note': 'kept', 'list': [{'api_key': 'fake-key'}]}
            (Path(tmp) / 'input.json').write_text(json.dumps(original))
            out = export(tmp, 'input.json', '--out', 'out.json')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(json.loads((Path(tmp) / 'out.json').read_text()),
                             {'password': '<redacted>', 'note': 'kept', 'list': [{'api_key': '<redacted>'}]})
            self.assertEqual(set(json.loads(out.stdout)), {'export', 'sha256', 'review_required'})


if __name__ == '__main__':
    unittest.main()
