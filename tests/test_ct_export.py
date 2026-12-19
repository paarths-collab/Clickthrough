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


def raw_args(args, raw):
    """The redaction tests below check what is done to raw text, which a shareable export holds only with
    --include-raw (the default leaves raw text out: DefaultDenyExportTest and tests/test_shareable_default_deny.py)."""
    return (*args, '--include-raw') if raw and '--private' not in args and '--include-raw' not in args else args


def export(root, *args, cwd=None, home=None, raw=True):
    env = dict(os.environ, HOME=home) if home is not None else None
    return subprocess.run([sys.executable, CT, '--project', str(root), 'export', *raw_args(args, raw)], cwd=cwd or root,
                          text=True, capture_output=True, timeout=60, env=env)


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
            # Shareable (owner decision, sweep N102): the project and home are not shown even as <project>/<home>
            # with the file names under them; the whole path goes.
            self.assertIn('see <local path>; request sent Authorization: <redacted>', text)
            self.assertNotIn('notes.txt', text)
            printed = json.loads(out.stdout)
            self.assertEqual(printed['mode'], 'shareable')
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
            # The words after a path up to the end of its clause go with it: "done" could be part of a spaced name,
            # and so could the "; " after it (a file or folder name may hold one), so the path's clause only ends
            # where its name visibly ended, at "Report.pdf; retry", before the kept URL (sweep N102 repair).
            self.assertIn('copied to <local path>; retry at http://127.0.0.1:4318/login', text)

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
            self.assertNotIn('secret/key.txt', text)  # shareable: no file names under the home either
            for kept in ('ENOENT <local path>;', 'http://localhost:5173/@fs<local path>', 'cc -isystem<local path>',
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
            self.assertNotIn('x.txt', text)  # shareable: a file in the home is a private file name too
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
            self.assertIn('- slow; in <local path>', text)
            self.assertNotIn('x.txt', text)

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
            self.assertIn('- slow; in (<local path>', text)
            self.assertNotIn('x.txt', text)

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
            self.assertEqual(set(json.loads(out.stdout)), {'export', 'sha256', 'mode', 'raw_text', 'removed', 'review_required'})


# Synthetic secrets of every class a shareable export removes (owner decision on export privacy). None is real.
SECRET_ENV = 'CT_SYNTHETIC_DEPLOY_SECRET'
SECRET_ENV_VALUE = 'envval-Q7w9Zt3K'
TYPED = 'typed-Secret-4471'
CHOSEN = 'Plan Platinum Gold'
CORPUS = {
    'env': f'deploy failed with {SECRET_ENV_VALUE} in the log',
    'env assignment': 'run with DEPLOY_TOKEN_X=envassign-81ZZq set',
    'basic auth': 'request sent Authorization: Basic dXNlcjpzeW50aGV0aWMtcGFzcw== and was refused',
    'bearer': 'proxy said Proxy-Authorization: Bearer bearer-synthetic-0011223344',
    'cookie': 'request had Cookie: sid=cookie-sid-7781; theme=cookie-theme-9; csrftoken=cookie-csrf-55',
    'set-cookie': 'response Set-Cookie: session=setcookie-abc-123; Path=/; HttpOnly',
    'api key header': 'X-Api-Key: apikeyhdr-5566 rejected',
    'api key field': 'config api_key=apikeyfield-8899 is invalid',
    'openai-like key': 'key sk-' + 'synthetic0123456789abcdef used',
    'github token': 'token ghp_' + 'SyntheticGithubToken0123456789ab leaked',
    'aws key': 'id ' + 'AKIA' + 'SYNTHETIC0000KEY used',
    'slack token': 'xoxb-' + '1111-synthetic-slack-token posted',
    'jwt': 'session eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJzeW50aGV0aWMifQ.c3ludGhldGljLXNpZw expired',
    'session token': 'session_token: sesstok-31337 is stale',
    'password': 'login with password: pw-synthetic-77 failed',
    'json password': '{"password": "pwjson-synthetic-78", "user": 1}',
    'typed value': f'locator.fill("{TYPED}") timed out',
    'chosen value': f'option "{CHOSEN}" not found',
    'url params': 'opened https://app.example.test/reset?token=urltok-4242&email=urlmail%40example.test&code=urlcode-99&page=2',
    'url user': 'fetched https://urluser:urlpass-55@api.example.test/v1/items',
    'url fragment': 'callback https://app.example.test/cb#access_token=urlfrag-66&state=urlstate-67',
    'email': 'sent to private.person@corp.example.test',
    'inline screenshot': 'screenshot data:image/png;base64,iVBORw0KGgoSYNTHETICPNGDATA== attached',
    'long token': 'nonce 9f8e7d6c5b4a39281706f5e4d3c2b1a0ffeeddcc used',
    # Last-round classes: a relative Windows path with one backslash, a one-time token in a request path, pass=,
    # an unlabeled Basic credential, a password said in words, and environment values that are a URL or short.
    'windows relative path': 'Error: wrote winout\\Winrel Report.pdf',
    'windows spaced folder': 'see ..\\Winacme Merger\\Plan.pdf',
    'request path token': 'GET /reset/rptok9Xq2Lm 200',
    'request path token joined': 'POST /api/verify-email/rpverify7Lm3 404',
    'pass field': 'login pass=passfield-hunter2x refused',
    'unlabeled basic': 'header Basic c3ludGh1c2VyOmJhc2ljbm9sYWJlbDk= refused',
    'password said': 'the password is correcthorsesynthetic',
    'env url': 'posted to https://hooks.example.test/services/T0SYNTH1/B0SYNTH2/whsecretpathabcdefghijkl ok',
    'short env': 'database refused shrt9x login',
    # Pair shapes written as text: HTML form markup, name/value words, a tuple, a Ruby or PHP hash, a => or :=
    # pair and a JSON pair logged as a line.
    'html password': '<input name="password" value="htmlpw-synth1">',
    'html type': '<input type="password" value="htmltype-synth2">',
    'text pair': 'key: password, value: textpair-synth3 sent',
    'repr tuple': "headers ['X-Session-Key', 'reprtuple-synth4']",
    'ruby hash': 'Parameters: {"user"=>{"email"=>"a@b.example.test", "password"=>"rubyhash-synth5"}}',
    'arrow pair': 'X-Api-Key => arrowkey-synth6',
    'php print_r': '[password] => phpprint-synth7',
    'colon equals': 'password := colonequals-synth8',
    'json pair line': '{"key":"Cookie","value":"jsonline-synth9"}',
    # Final round (default-deny): a one-time token of letters only or of several segments, a password said in a
    # sentence or quoted, a passphrase, passcode= and pw=, a session cookie name, an environment URL in another
    # spelling or by its path or password alone, and a Windows folder with a trailing backslash or a backslash and
    # a space.
    'letters token': 'GET /reset/lettersonlytokqq 200',
    'letters invite token': 'GET /invite/InviteLettersXyQ 302',
    'multi segment token': 'GET /verify-email/42/multisegtokzz 200',
    'password now': 'Your password is now pwnowsynth',
    'quoted password': "password is 'pwquotedsynth'",
    'password changed': 'password changed to pwchangedsynth.',
    'passphrase': 'password is correct horsesynth batterysynth',
    'passcode': 'passcode=passcodesynth1',
    'pw': 'pw=pwsynthvalue2',
    'jsessionid': 'JSESSIONID: jsessionsynth3',
    'env url port': 'posted to https://hooks.example.test:443/services/T0SYNTH1/B0SYNTH2/whsecretpathabcdefghijkl ok',
    'env url case': 'posted to HTTPS://HOOKS.EXAMPLE.TEST//services/T0SYNTH1/B0SYNTH2/whsecretpathabcdefghijkl ok',
    'env url path': 'POST /services/T0SYNTH1/B0SYNTH2/whsecretpathabcdefghijkl 200',
    'env url password': 'database said dbsynthpw9 was wrong',
    'windows trailing backslash': 'copied to Wintrail Folder\\',
    'windows backslash space': 'saved winbs\\ Winspace Report.pdf',
    # Final-round repair: a passphrase in curly or angle quotes, a password linked to its value by an arrow, a bar,
    # a dash or an ellipsis (with or without spaces), and a quoted environment URL.
    'curly passphrase': 'the password is \u201ccorrect curlyhorsesynth\u201d',
    'curly passphrase colon': 'password: \u201ccorrect curlycolonsynth curlybatterysynth\u201d',
    'single curly passphrase': 'password is \u2018correct curlysinglesynth\u2019',
    'curly passcode': 'passcode = \u201copen curlysesamesynth\u201d',
    'angle quoted passphrase': 'password is \u00abopen anglequotesynth\u00bb',
    'spaced arrow': 'password --> Arrowsynth7zz',
    'unicode arrow': 'password is \u2192 Uniarrowsynth7',
    'table row': '| password | Tablesynth7zz |',
    'ellipsis': 'password: ... Ellipsissynth7',
    'double colon': 'token :: Dblcolonsynth7',
    'joined arrow': 'password->Joinedsynth7zz',
    'joined quoted arrow': 'password->"Joinquotesynth7"',
    'joined dash': 'password\u2014Dashsynth7zz',
    'joined bar': 'token|Barsynth7zz',
    'quoted env url': 'GET https://quoted.example.test/v1/qenvpathsynthzz 200',
    # Final-round repair 2: every name of the one list said in a sentence, a name joined to another word without a
    # separator, a modal or filler word before the value, a list of values, and a credential option's value with a
    # space or a comma.
    'otp said': 'your otp is now 482193',
    'session id said': 'the session id is now Sessidsynth8f3a',
    'cookie said': 'the cookie is now Cookiesaidsynth',
    'card number said': 'the card number will be Cardsaidsynth',
    'jwt said': 'the jwt is now Jwtsaidsynth',
    'joined pwd': 'adminpwd: Joinpwdsynth2',
    'joined pass': 'dbpass=Joinpasssynth3',
    'joined option': '--dbpassword Joinoptsynth5',
    'will be': 'The new password will be Willbesynth',
    'filler': 'password is literally Fillersynth',
    'listed': 'passwords are Listonesynth and Listtwosynth',
    'reset then new': 'password was reset; new one is Resetnewsynth',
    'spaced option value': 'x --password "Spacedopt, synthzebra"',
}
SECRET_ENV_EXTRA = {'CT_SYNTHETIC_WEBHOOK_URL': 'https://hooks.example.test/services/T0SYNTH1/B0SYNTH2/whsecretpathabcdefghijkl',
                    'CT_SYNTHETIC_PGPASSWORD': 'shrt9x',
                    'CT_SYNTHETIC_DB_URL': 'postgres://dbuser:dbsynthpw9@db.example.test:5432/app',
                    'CT_SYNTHETIC_QUOTED_URL': '"https://quoted.example.test/v1/qenvpathsynthzz"'}
MARKERS = ('envval-', 'envassign-', 'dXNlcjpzeW50aGV0aWMtcGFzcw', 'bearer-synthetic', 'cookie-sid', 'cookie-theme',
           'cookie-csrf', 'setcookie-abc', 'apikeyhdr', 'apikeyfield', 'synthetic0123456789abcdef', 'SyntheticGithubToken',
           'SYNTHETIC0000KEY', 'synthetic-slack-token', 'eyJhbGciOiJIUzI1NiJ9', 'sesstok-', 'pw-synthetic', 'pwjson-synthetic',
           TYPED, CHOSEN, 'urltok-', 'urlmail', 'urlcode-', 'urluser', 'urlpass-', 'urlfrag-', 'urlstate-',
           'private.person', 'iVBORw0KGgo', '9f8e7d6c5b4a39281706f5e4d3c2b1a0ffeeddcc',
           'winout', 'Winrel', 'Winacme', 'Merger', 'rptok9Xq2Lm', 'rpverify7Lm3', 'passfield-hunter',
           'c3ludGh1c2VyOmJhc2ljbm9sYWJlbDk', 'correcthorsesynthetic', 'T0SYNTH1', 'B0SYNTH2', 'whsecretpath', 'shrt9x',
           'htmlpw-', 'htmltype-', 'textpair-', 'reprtuple-', 'rubyhash-', 'arrowkey-', 'phpprint-', 'colonequals-',
           'jsonline-', 'lettersonlytokqq', 'InviteLettersXyQ', 'multisegtokzz', 'pwnowsynth', 'pwquotedsynth',
           'pwchangedsynth', 'horsesynth', 'batterysynth', 'passcodesynth', 'pwsynthvalue', 'jsessionsynth', 'dbsynthpw9',
           'Wintrail', 'Winspace', 'winbs', 'curlyhorsesynth', 'curlycolonsynth', 'curlybatterysynth',
           'curlysinglesynth', 'curlysesamesynth', 'anglequotesynth', 'Arrowsynth7zz', 'Uniarrowsynth7', 'Tablesynth7zz',
           'Ellipsissynth7', 'Dblcolonsynth7', 'Joinedsynth7zz', 'Joinquotesynth7', 'Dashsynth7zz', 'Barsynth7zz',
           'qenvpathsynthzz', '482193', 'Sessidsynth8f3a', 'Cookiesaidsynth', 'Cardsaidsynth', 'Jwtsaidsynth',
           'Joinpwdsynth2', 'Joinpasssynth3', 'Joinoptsynth5', 'Willbesynth', 'Fillersynth', 'Listonesynth',
           'Listtwosynth', 'Resetnewsynth', 'Spacedopt', 'synthzebra')

# The same classes as JSON keys and name/value pairs (a HAR's headers and form), which a JSON export masks by key.
JSON_CORPUS = {
    'session': {'sessionid': 'jsonsess-k3j4h5', 'sid': 'jsonsid-abcd', 'private_key': 'jsonpk-1', 'auth': 'jsonauth-2'},
    'credentials': {'pass': 'jsonpass-3'},
    'request': {'headers': [{'name': 'Authorization', 'value': 'Basic jsonbasic-4'},
                            {'name': 'Cookie', 'value': 'theme=jsoncookie-5'},
                            {'name': 'X-Api-Key', 'value': 'jsonapikey-6'}],
                'postData': {'text': 'email=jsonform%40example.test&card=jsoncard-7&cvv=jsoncvv-8'}},
    'env': {'DEPLOY_HOOK': 'jsonenv-9'},
    # Other pair shapes (Postman's key/value, a form's field/value) and a card number stored as a JSON number.
    'postman': {'header': [{'key': 'Cookie', 'value': 'jsonpmcookie-1', 'type': 'text'},
                           {'key': 'X-Session-Key', 'value': 'jsonpmsess-2'},
                           {'key': 'X-Auth', 'value': 'Basic jsonpmbasic-3'}],
                'fields': [{'field': 'password', 'value': 'jsonfieldpw-4'}]},
    'billing': {'number': 6011111111111117},
    # A form control described by its type, id, selector or label, a pair stored as a two-item list, and other
    # pair names.
    'controls': [{'type': 'password', 'value': 'jsonftype-1'}, {'id': 'password', 'value': 'jsonfid-2'},
                 {'selector': '#password', 'value': 'jsonfsel-3'}, {'label': 'API key', 'value': 'jsonlabkey-4'}],
    'pairs': [['X-Session-Key', 'jsontuple-5']],
    'params': [{'param': 'password', 'value': 'jsonfparam-6'}, {'name': 'pass', 'value': 'jsonpairpass-7'}],
    # Final round: pair shapes under any key, a nested name, a session cookie name, passcode and pw keys, and a
    # command stored as a list of its arguments.
    'shapes': [{'paramName': 'token', 'paramValue': 'jsonparamval-1'}, {'attribute': 'password', 'value': 'jsonattr-2'},
               {'type': 'password', 'text': 'jsontypetext-3'}, {'name': 'Api Key', 'data': 'jsonnamedata-4'},
               {'header': {'name': 'Cookie'}, 'value': 'jsonnested-5'}, {'key': 'PHPSESSID', 'value': 'jsonphpsess-6'}],
    'names': {'passcode': 'jsonpasscode-7', 'pw': 'jsonpw-8'},
    'command': ['mysql', '-u', 'root', '--password', 'jsonargv-9'],
    'tool': {'argv': ['curl', '-u', 'user:jsonargvu-10', 'https://api.example.test/x']},
    # Final-round repair: an everyday name on the list under any key but a status, a member that only mentions a
    # credential (also in a small object) beside a value under any key, and a command list holding a number or an
    # object after a credential's option.
    'everyday': [{'kind': 'secret', 'payload': 'jsonkindsecret-1'}, {'category': 'pin', 'payload': 'jsoncatpin-2'},
                 {'role': 'cookie', 'payload': 'jsonrolecookie-3'}, {'slot': 'session', 'payload': 'jsonslotsess-4'}],
    'mentions': [{'step': 'Fill in password', 'input': 'jsonmentioninput-5'},
                 {'description': 'Type the password', 'typed': 'jsonmentiontyped-6', 'result': 'jsonmentionresult-7'},
                 {'step': {'label': 'Password', 'action': 'fill'}, 'value': 'jsonnestedmention-8'}],
    'runner': {'command': ['app', '--password', 987650123]},
    'spawn': {'argv': ['app', '--password', {'v': 'jsonargvobj-9'}]},
    # Final-round repair 2: a key joined to a credential name without a separator, a credential option's value with
    # a comma, spaces, a quote or a leading space, and a nested command list.
    'joined': {'userpw': 'jsonuserpw-1', 'adminPwd': 'jsonadminpwd-2'},
    'spaced': {'cmd': ['x', '--password', 'jsoncomma-3, zebra']},
    'quote': {'cmd': ['x', '--password', "jsonquote-4's mine"]},
    'leading': {'cmd': ['x', '--password', ' jsonlead-5']},
    'nested': {'argv': [['x', 'password', 'jsonnestargv-6']]},
}
JSON_MARKERS = ('jsonsess-', 'jsonsid-', 'jsonpk-', 'jsonauth-', 'jsonpass-', 'jsonbasic-', 'jsoncookie-', 'jsonapikey-',
                'jsonform', 'jsoncard-', 'jsoncvv-', 'jsonenv-', 'jsonpmcookie-', 'jsonpmsess-', 'jsonpmbasic-',
                'jsonfieldpw-', '6011111111111117', 'jsonftype-', 'jsonfid-', 'jsonfsel-', 'jsonlabkey-', 'jsontuple-',
                'jsonfparam-', 'jsonpairpass-', 'jsonparamval-', 'jsonattr-', 'jsontypetext-', 'jsonnamedata-',
                'jsonnested-', 'jsonphpsess-', 'jsonpasscode-', 'jsonpw-', 'jsonargv-', 'jsonargvu-', 'jsonkindsecret-',
                'jsoncatpin-', 'jsonrolecookie-', 'jsonslotsess-', 'jsonmentioninput-', 'jsonmentiontyped-',
                'jsonmentionresult-', 'jsonnestedmention-', '987650123', 'jsonargvobj-', 'jsonuserpw-', 'jsonadminpwd-',
                'jsoncomma-', 'jsonquote-', "'s mine", 'jsonlead-', 'jsonnestargv-')


def corpus_summary(root):
    """A quick-check summary whose error, warnings and title carry the whole corpus and the home's paths."""
    data = summary(root)
    flow = data['flows'][0]
    flow['steps'] = [{'action': 'goto', 'path': '/login'}, {'action': 'fill', 'selector': '#password', 'value': TYPED},
                     {'action': 'select', 'selector': '#plan', 'value': CHOSEN},
                     {'action': 'upload', 'selector': '#file', 'files': [{'path': 'fixtures/acme-contract.pdf'}]}]
    flow['step_log'] = []
    flow['title'] = 'Sign in for ' + CORPUS['email']
    flow['error'] = '; '.join(CORPUS.values())
    flow['warnings'] = list(CORPUS.values())
    return data


class ShareableExportPolicyTest(unittest.TestCase):
    """Owner decision: export is shareable by default; --private keeps the full local evidence."""

    def project(self, tmp, data):
        run = Path(tmp) / '.clickthrough/runs/browser-1'
        run.mkdir(parents=True)
        (run / 'summary.json').write_text(json.dumps(data))
        (run / 'report.html').write_text('<a href="F001/trace.zip">trace</a>')
        return '.clickthrough/runs/browser-1'

    def run_export(self, root, *args, home=None, extra_env=None, raw=True):
        env = dict(os.environ, **(extra_env or {}))
        if home is not None:
            env['HOME'] = home
        return subprocess.run([sys.executable, CT, '--project', str(root), 'export', *raw_args(args, raw)], cwd=root,
                              text=True, capture_output=True, timeout=60, env=env)

    def test_paths_under_any_home_are_removed_whole_with_their_siblings(self):
        # The reproduced leak "Error: wrote <home>/out/Final Report.pdf" and the red-team bypasses of the folder
        # boundary guess: a sibling going on with spaced words holding brackets or quotes, a home under a top folder
        # that is no usual machine root (HOME=/nonexistroot/al with /nonexistroot/alice/...), and a sibling whose name
        # ends in a space before its /.
        with tempfile.TemporaryDirectory() as users:
            homes = ['/', '/nonexistroot/al', f'{users}/al', f'{users}/al b', f'{users}/Zoë Ünïcode', f'{users}/al [1] (old)',
                     f'{users}/al\'s "q"', f'{users}/日本語 ホーム']
            for home in homes:
                with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                    base = home.rstrip('/')
                    project = Path(tmp).resolve()
                    leaks = [f'wrote {base}/out/Final Report.pdf', f'see {base}/Documents/secret-client-e.pdf',
                             f'see {project} [v2] "final"/secret-client-f/c.txt', f'see {project} /secret-client-g/c.txt',
                             'see /nonexistroot/alice/secret-client-h/c.txt', 'see out/Final Report.pdf',
                             'redirected to /settings', 'open /dashboard to retry']
                    if base:  # siblings of the home (a home of / has none)
                        leaks += [f'see {base}ice/secret-client-a/c.txt', f'see {base} (copy) "old"/secret-client-b/c.txt',
                                  f"see {base}, [Inc] 'x'/secret-client-c/c.txt", f'see {base} /secret-client-d/c.txt',
                                  f'see {base}\\secret-client-i\\c.txt']
                    data = summary(tmp)
                    data['flows'][0]['error'] = 'Error: ' + '; '.join(leaks)
                    folder = self.project(tmp, data)
                    out = self.run_export(tmp, '--from-browser-run', folder, '--out', 'a.md', home=home)
                    self.assertEqual(out.returncode, 0, out.stderr)
                    text = (project / 'a.md').read_text()
                    for private in ('Final', 'Report.pdf', 'out/', 'secret-client', 'nonexistroot', 'alice', str(project),
                                    'Zoë', 'Ünïcode', '日本語', '[1] (old)', '"q"', '[Inc]', '[v2]', 'Documents'):
                        self.assertNotIn(private, text)
                    if base:
                        self.assertNotIn(base, text)
                    for kept in ('redirected to /settings', 'open /dashboard to retry', 'Open /login', 'F001: pass → fail'):
                        self.assertIn(kept, text)

    def test_a_corpus_of_synthetic_secrets_never_reaches_a_shareable_export(self):
        # Under several homes: the file system root, one under no usual top folder, one with a space and one with
        # brackets, an accent and a quote.
        with tempfile.TemporaryDirectory() as users:
            homes = ['/', '/nonexistroot/al', '/home/al', f'{users}/al b', f"{users}/jo[s]\u00e9 'x'"]
            for home in homes:
                with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                    self.check_corpus(tmp, home)

    def check_corpus(self, tmp, home):
        data = corpus_summary(tmp)
        folder = self.project(tmp, data)
        env = {SECRET_ENV: SECRET_ENV_VALUE, **SECRET_ENV_EXTRA}
        out = self.run_export(tmp, '--from-browser-run', folder, '--out', 'a.md', home=home, extra_env=env)
        self.assertEqual(out.returncode, 0, out.stderr)
        text = (Path(tmp) / 'a.md').read_text()
        # The same corpus as a log and as JSON, through a plain file export: it knows the typed text from the
        # project's quick-check journeys.
        (Path(tmp) / 'clickthrough.json').write_text(json.dumps({'flows': data['flows'][:1]}))
        (Path(tmp) / 'run.log').write_text('\n'.join(CORPUS.values()) + '\n')
        record = {'lines': list(CORPUS.values()), 'headers': {'X-Note': CORPUS['basic auth']}, **JSON_CORPUS}
        (Path(tmp) / 'run.json').write_text(json.dumps(record))
        # The same JSON with an extension in capitals, logged as a line of text, and as a string inside JSON (a
        # HAR's response text).
        (Path(tmp) / 'upper.JSON').write_text(json.dumps(record))
        (Path(tmp) / 'upper.Jsonl').write_text(json.dumps(record) + '\n' + json.dumps(JSON_CORPUS) + '\n')
        (Path(tmp) / 'json.log').write_text('response ' + json.dumps(record) + '\n' + json.dumps(JSON_CORPUS) + '\n')
        (Path(tmp) / 'har.json').write_text(json.dumps({'response': {'content': {'text': json.dumps(record)}}}))
        outputs = {'report': text}
        for name in ('run.log', 'run.json', 'upper.JSON', 'upper.Jsonl', 'json.log', 'har.json'):
            done = self.run_export(tmp, name, '--out', f'shared-{name}', home=home, extra_env=env)
            self.assertEqual(done.returncode, 0, done.stderr)
            outputs[name] = (Path(tmp) / f'shared-{name}').read_text()
        for where, made in outputs.items():
            for marker in MARKERS + JSON_MARKERS + ('acme-contract',):
                with self.subTest(where=where, marker=marker):
                    self.assertNotIn(marker, made)
            # Paging and the product's routes and hosts stay readable.
            for kept in ('page=2', 'https://app.example.test/reset?', 'https://<redacted>@api.example.test/v1/items',
                         'https://hooks.example.test/<redacted>'):
                self.assertIn(kept, made, where)
        for kept in ('GET /reset/<redacted> 200', 'POST /api/verify-email/<redacted> 404', 'pass=<redacted>',
                     'Your password is now <redacted>', "password is '<redacted>'", 'passcode=<redacted>',
                     'JSESSIONID: <redacted>', 'GET /verify-email/<redacted> 200', 'copied to <local path>',
                     'Basic <redacted>', 'password is <redacted>', 'Error: wrote <local path>', 'see <local path>',
                     '<input name="password" value="<redacted>">', "['X-Session-Key', '<redacted>']",
                     'X-Api-Key => <redacted>', '[password] => <redacted>', '{"key":"Cookie","value":"<redacted>"}'):
            self.assertIn(kept, outputs['run.log'])
        self.assertIn('Open /login', text)
        self.assertIn('<entered text>', text)

    def test_the_shareable_report_lists_what_was_removed_and_asks_for_a_human_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.project(tmp, corpus_summary(tmp))
            out = self.run_export(tmp, '--from-browser-run', folder, '--out', 'a.md')
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            for item in ('local paths', 'local user name', 'environment variable values', 'Authorization headers',
                         'cookies', 'API keys', 'session tokens', 'passwords', 'submitted form values',
                         'URL user names, passwords and parameter values', 'email addresses',
                         'screenshots, recordings, traces'):
                self.assertIn(item, text)
            self.assertIn('A person must review this report before it is shared', text)
            printed = json.loads(out.stdout)
            self.assertEqual(printed['mode'], 'shareable')
            self.assertTrue(any('credentials' in item for item in printed['removed']))
            self.assertIn('review', printed['review_required'])

    def test_captures_never_reach_a_shareable_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = summary(tmp)
            data['flows'][0]['error'] = ('h1 not found; see failure.png and video.webm; trace.zip saved; '
                                         'inline data:image/png;base64,iVBORw0KGgoSYNTHETIC== here')
            folder = self.project(tmp, data)
            out = self.run_export(tmp, '--from-browser-run', folder, '--out', 'a.md')
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'a.md').read_text()
            for capture in ('failure.png', 'video.webm', 'trace.zip', 'axe-5.json', 'iVBORw0KGgo', 'F001/'):
                self.assertNotIn(capture, text)
            self.assertIn('Private captures withheld: 4', text)
            # A capture file itself is refused, in either mode.
            for name in ('shot.png', 'video.webm', 'trace.zip', 'network.har', 'report.html'):
                (Path(tmp) / name).write_bytes(b'synthetic')
                for mode in ([], ['--private']):
                    refused = self.run_export(tmp, name, '--out', f'copy-{name}.txt', *mode)
                    self.assertEqual(refused.returncode, 1, (name, mode))
                    self.assertFalse((Path(tmp) / f'copy-{name}.txt').exists())

    def test_export_never_overwrites_evidence_or_an_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.project(tmp, summary(tmp))
            (Path(tmp) / 'mine.md').write_text('mine')
            (Path(tmp) / 'link.md').symlink_to(Path(tmp) / folder / 'report.html')
            (Path(tmp) / 'input.log').write_text('log\n')
            before = {p: p.read_bytes() for p in Path(tmp).rglob('*') if p.is_file()}
            for mode in ([], ['--private']):
                for dest in (f'{folder}/summary.json', f'{folder}/report.html', 'mine.md', 'link.md'):
                    for source in (['--from-browser-run', folder], ['input.log']):
                        with self.subTest(mode=mode, dest=dest, source=source):
                            out = self.run_export(tmp, *source, '--out', dest, *mode)
                            self.assertEqual(out.returncode, 1, out.stdout)
            self.assertEqual({p: p.read_bytes() for p in Path(tmp).rglob('*') if p.is_file()}, before)

    def test_private_mode_keeps_the_full_local_evidence(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as users:
            home = str(Path(users).resolve() / 'al b')
            data = corpus_summary(tmp)
            data['flows'][0]['error'] = f'wrote {home}/out/Final Report.pdf; ' + CORPUS['basic auth']
            folder = self.project(tmp, data)
            out = self.run_export(tmp, '--from-browser-run', folder, '--out', 'private.md', '--private', home=home)
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / 'private.md').read_text()
            for kept in (f'wrote {home}/out/Final Report.pdf', 'Authorization: Basic dXNlcjpzeW50aGV0aWMtcGFzcw==',
                         f'Enter “{TYPED}” into #password', CHOSEN, 'F001/trace.zip', 'F001/failure.png',
                         'fixtures/acme-contract.pdf', 'Private export: full local evidence'):
                self.assertIn(kept, text)
            printed = json.loads(out.stdout)
            self.assertEqual(printed['mode'], 'private')
            self.assertNotIn('review_required', printed)
            (Path(tmp) / 'run.log').write_text(CORPUS['basic auth'] + f'\nwrote {home}/out/Final Report.pdf\n')
            out = self.run_export(tmp, 'run.log', '--out', 'private.log', '--private', home=home)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual((Path(tmp) / 'private.log').read_text(), (Path(tmp) / 'run.log').read_text())


class ShareableExportRepairTest(unittest.TestCase):
    """Bypasses of the shareable export found in review (sweep N102 repair round 1)."""

    project = ShareableExportPolicyTest.project
    run_export = ShareableExportPolicyTest.run_export

    def file_export(self, tmp, name, content, **kw):
        (Path(tmp) / name).write_text(content)
        out = self.run_export(tmp, name, '--out', f'shared-{name}', **kw)
        self.assertEqual(out.returncode, 0, out.stderr)
        return (Path(tmp) / f'shared-{name}').read_text(), json.loads(out.stdout)

    def browser_export(self, tmp, error, steps=None, **kw):
        data = summary(tmp)
        data['flows'][0]['error'] = error
        if steps is not None:
            data['flows'][0]['steps'], data['flows'][0]['step_log'] = steps, []
        folder = self.project(tmp, data)
        out = self.run_export(tmp, '--from-browser-run', folder, '--out', 'a.md', **kw)
        self.assertEqual(out.returncode, 0, out.stderr)
        return (Path(tmp) / 'a.md').read_text()

    def test_json_credential_and_form_fields_are_masked_by_their_key(self):
        # The text path masked "sessionid: ..." but a JSON export cleaned each key and value apart, so a session token,
        # private key or card number stored under its own key went out unchanged.
        record = {'sessionid': 'k3j4h5g6f7d8s9a0', 'sid': 'abcdEFGH1234', 'private_key': 'pk-short-1', 'auth': 'dXNlcjpw',
                  'credentials': {'pass': 'b0bpass'}, 'X-CSRF-Token': 'csrfval-77', 'card_number': '4111111111111111',
                  'cvv': '123', 'otp': '918273', 'pin': '4321', 'pass': 'plainpass-9', 'author': 'kept-author',
                  'env': {'STRIPE': 'plainvalue-env'}, 'DATABASE_URL': 'pg-plain-value', 'page': 2}
        secrets = ('k3j4h5g6f7d8s9a0', 'abcdEFGH1234', 'pk-short-1', 'dXNlcjpw', 'b0bpass', 'csrfval-77',
                   '4111111111111111', '"123"', '918273', '4321', 'plainpass-9', 'plainvalue-env', 'pg-plain-value')
        with tempfile.TemporaryDirectory() as tmp:
            for name, content in (('s.json', json.dumps(record)), ('s.jsonl', json.dumps(record) + '\n' + json.dumps([record]))):
                made, _ = self.file_export(tmp, name, content)
                for secret in secrets:
                    self.assertNotIn(secret, made, (name, secret))
                self.assertIn('kept-author', made)
                self.assertIn('"page": 2', made)

    def test_json_header_and_form_pairs_are_masked(self):
        # A HAR or network log stores headers and form fields as {"name": ..., "value": ...} and a form body as text.
        har = {'log': {'entries': [{'request': {
            'method': 'POST', 'url': 'https://app.example.test/login',
            'headers': [{'name': 'Authorization', 'value': 'Basic Ym9iOmh1bnRlcjI='},
                        {'name': 'Cookie', 'value': 'theme=dark; uid=bob42'},
                        {'name': 'X-CSRF-Token', 'value': 'csrf-pair-99'},
                        {'name': 'Accept', 'value': 'text/html'}],
            'postData': {'mimeType': 'application/x-www-form-urlencoded',
                         'text': 'email=a%40corp.test&password=hunter2&card=4111111111111111&cvv=123',
                         'params': [{'name': 'nickname', 'value': 'formnick-5'}]}}}]},
               'note': 'body was email=x%40corp.test&card=4222222222222222&cvv=456&page=3'}
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'n.json', json.dumps(har))
            for secret in ('Ym9iOmh1bnRlcjI', 'uid=bob42', 'theme=dark', 'csrf-pair-99', 'hunter2', '4111111111111111',
                           'cvv=123', 'formnick-5', '4222222222222222', 'cvv=456', 'corp.test'):
                self.assertNotIn(secret, made)
            for kept in ('text/html', 'https://app.example.test/login', 'page=3', '"Accept"'):
                self.assertIn(kept, made)

    def test_the_removed_summary_counts_what_json_keys_masked(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, printed = self.file_export(tmp, 'h.json', json.dumps({
                'Authorization': 'Basic abc', 'Cookie': 'a=b', 'X-Api-Key': 'k-1', 'Proxy-Authorization': 'Basic def'}))
            credential = next(item for item in printed['removed'] if item.startswith('Authorization headers'))
            self.assertTrue(credential.endswith(': 4 found'), credential)

    def test_a_file_directly_in_a_home_at_the_root_is_not_a_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = self.browser_export(tmp, 'Error: wrote /Final Report.pdf; read /secrets.env; redirected to /settings; '
                                            'open /dashboard to retry', home='/')
            for private in ('Final', 'Report.pdf', 'secrets.env'):
                self.assertNotIn(private, text)
            for kept in ('redirected to /settings', 'open /dashboard to retry', 'Open /login'):
                self.assertIn(kept, text)

    def test_a_url_never_shows_the_home_user_or_machine_name(self):
        import socket
        host = socket.gethostname().split('.')[0]
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as users:
            home = Path(users).resolve() / 'home' / 'bob'
            home.mkdir(parents=True)
            env = {'USER': 'bob', 'LOGNAME': 'bob', 'USERNAME': 'bob'}
            error = (f'Failed to load http://localhost:8000{home}/out/Final%20Report.pdf; '
                     f'dev server http://bob-laptop.local:3000/dashboard; Network: http://{host}:3000/dashboard')
            text = self.browser_export(tmp, error, home=str(home), extra_env=env)
            for private in (str(home), 'Final', 'Report.pdf', 'bob'):
                self.assertNotIn(private, text)
            if len(host) >= 2 and host.lower() not in ('localhost', 'local', 'runner', 'build', 'docker'):
                self.assertNotIn(f'//{host}:', text)
            self.assertIn('http://<user>-laptop.local:3000/dashboard', text)
            self.assertIn('http://localhost:8000/<local path>', text)

    def test_a_journey_route_inside_a_path_does_not_end_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = str(Path(tmp).resolve() / 'al')
            steps = [{'action': 'goto', 'path': '/login'}, {'action': 'goto', 'path': '/settings'}]
            text = self.browser_export(tmp, f'Could not read {home}/Projects (2024)/settings backup.json; '
                                            f'see {home}/My Projects /settings old.json; redirected to /settings',
                                       steps=steps, home=home)
            for private in ('backup.json', 'old.json', 'Projects', '(2024)'):
                self.assertNotIn(private, text)
            self.assertIn('redirected to /settings', text)
            self.assertIn('Open /settings', text)

    def test_a_configured_steps_text_never_shows_the_home_or_its_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / 'home' / 'bob'
            steps = [{'action': 'goto', 'path': '/home/dashboard'},
                     {'action': 'text', 'selector': '.toast', 'value': f'Saved to {home}/out/Final Report.pdf'},
                     {'action': 'text', 'selector': '.toast', 'value': 'Saved to ~/out/Other Report.pdf'},
                     {'action': 'click', 'selector': 'a[href="/settings/profile"]'}]
            text = self.browser_export(tmp, 'h1 not found', steps=steps, home=str(home))
            for private in (str(home), 'Final Report', 'Other Report', 'out/'):
                self.assertNotIn(private, text)
            for kept in ('Open /home/dashboard', 'a[href="/settings/profile"]', 'Saved to <local path>'):
                self.assertIn(kept, text)

    def test_a_semicolon_or_bar_inside_a_file_or_folder_name_does_not_end_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = str(Path(tmp).resolve() / 'al')
            lines = [f'wrote {home}/out/Budget; Q3 merger plan.pdf', f'wrote {home}/My; Secret Client Folder/x.pdf',
                     f'wrote {home}/out/a.pdf; Q4 merger plan.pdf', f'wrote {home}/A | Hidden Deal/x.pdf']
            text = self.browser_export(tmp, '; '.join(lines), home=home)
            made, _ = self.file_export(tmp, 'w.log', '\n'.join(lines) + '\n', home=home)
            for where, out in (('report', text), ('log', made)):
                for private in ('merger', 'Secret Client', 'Hidden Deal', 'x.pdf', 'Q3', 'Q4'):
                    self.assertNotIn(private, out, where)
            # A name that visibly ended still ends its clause.
            made, _ = self.file_export(tmp, 'e.log', f'see {home}/notes.txt; request sent ok\n', home=home)
            self.assertEqual(made, 'see <local path>; request sent ok\n')

    def test_other_spellings_of_paths_and_credentials_are_removed(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as users:
            home = Path(users).resolve() / 'al'
            home.mkdir()
            sibling = Path(users).resolve() / 'alice'
            lines = ['open failed: file%3A%2F%2F%2Fhome%2Fbob%2Fout%2FFinal%20Report.pdf',
                     'sent Authorization Basic Ym9iOnNlY3JldA== and failed',
                     f'POST {sibling}/Documents/a.pdf answered 500', 'GET /api/users/42 answered 200']
            made, _ = self.file_export(tmp, 'o.log', '\n'.join(lines) + '\n', home=str(home))
            for private in ('Final%20Report', 'Ym9iOnNlY3JldA', 'alice', 'Documents'):
                self.assertNotIn(private, made)
            self.assertIn('GET /api/users/42 answered 200', made)



class ShareableExportRepair2Test(unittest.TestCase):
    """Bypasses of the shareable export found in review (sweep N102 repair round 2)."""

    project = ShareableExportPolicyTest.project
    run_export = ShareableExportPolicyTest.run_export
    file_export = ShareableExportRepairTest.file_export
    browser_export = ShareableExportRepairTest.browser_export

    def test_a_relative_folder_name_with_spaces_brackets_or_quotes_goes_whole(self):
        # The path check replaced from the word holding the / and kept the spaced words in front of it:
        # "wrote Acme Merger Plan/Final Report.pdf" came out as "wrote Acme Merger <local path>".
        lines = ['Error: wrote Acme Merger Plan/Final Report.pdf', 'could not read Client (Jane Doe)/notes.txt',
                 'saved to Q3 Budget [draft]/x.xlsx', 'see Client Files\\Acme\\x.pdf', 'wrote  [x] "y"/Final Report.pdf',
                 "copied to Ann's \"Tax\" Box/a.pdf", 'GET /home/a lice/Final Report.pdf']
        with tempfile.TemporaryDirectory() as users:
            for home in ('/', str(Path(users).resolve() / 'home' / 'bob')):
                with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                    text = self.browser_export(tmp, '; '.join(lines), home=home)
                    made, _ = self.file_export(tmp, 'r.log', '\n'.join(lines) + '\n', home=home)
                    for where, out in (('report', text), ('log', made)):
                        for private in ('Acme', 'Merger', 'Jane', 'Client', 'Q3', 'Budget', 'draft', '[x]', '"y"',
                                        'Tax', "Ann's", 'Final', 'Report', 'a lice', '/home/a', 'notes.txt'):
                            self.assertNotIn(private, out, (where, private))
                    for kept in ('Error: wrote <local path>', 'could not read <local path>', 'saved to <local path>',
                                 'see <local path>', 'wrote <local path>', 'copied to <local path>', 'GET <local path>'):
                        self.assertIn(kept, made)

    def test_a_url_fragment_or_twice_encoded_path_never_shows_a_local_path(self):
        # A fragment was only checked for secret shapes, and %252F (a / encoded twice) hid the home from the check.
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as users:
            home = Path(users).resolve() / 'home' / 'alfred'
            home.mkdir(parents=True)
            env = {'USER': 'alfred', 'LOGNAME': 'alfred', 'USERNAME': 'alfred'}
            lines = [f'open http://localhost:3000/#{home}/out/Final Report.pdf',
                     'open http://localhost:3000/#/home/carol/out/Final Report.pdf',
                     'open http://localhost:3000/view#/Users/carol/Secret Plans/x.pdf',
                     'open http://localhost:3000/%252Fhome%252Fcarol%252FFinal%2520Report.pdf',
                     f'open http://localhost:3000/{str(home).replace("/", "%252F")}%252Fx.pdf',
                     'open http://localhost:3000/#/settings/profile']
            made, printed = self.file_export(tmp, 'u.log', '\n'.join(lines) + '\n', home=str(home), extra_env=env)
            for private in ('alfred', 'carol', 'Final', 'Report', 'Secret', 'Plans', 'x.pdf', '%252F', users):
                self.assertNotIn(private, made)
            self.assertEqual(made.count('open http://localhost:3000/<local path>\n'), 5, made)
            self.assertIn('open http://localhost:3000/#/settings/profile', made)

    def test_url_path_parameters_one_time_tokens_and_har_query_strings_are_removed(self):
        har = {'log': {'entries': [{'request': {
            'url': 'https://app.example.test/cb?code=<redacted>&page=2',
            'queryString': [{'name': 'code', 'value': 'oauthcode123'}, {'name': 'state', 'value': 'harstate-77'},
                            {'name': 'page', 'value': '2'}],
            'params': {'invite': 'harinvite-31', 'sort': 'name'}}}]}}
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'q.json', json.dumps(har))
            for secret in ('oauthcode123', 'harstate-77', 'harinvite-31'):
                self.assertNotIn(secret, made)
            for kept in ('"page"', '"2"', '"sort": "name"', '"code"'):
                self.assertIn(kept, made)
            made, _ = self.file_export(tmp, 'm.log', 'open http://localhost:3000/view;jsessionid=ABCDEF123456 failed\n'
                                                     'open https://app.example.test/reset/k9Xq2Lm7Pz expired\n')
            for secret in ('ABCDEF123456', 'k9Xq2Lm7Pz'):
                self.assertNotIn(secret, made)
            self.assertIn('http://localhost:3000/view;jsessionid=<redacted>', made)
            self.assertIn('https://app.example.test/reset/<redacted>', made)

    def test_submitted_form_values_and_card_numbers_are_removed(self):
        # Under a form key only "text" and "value" were masked, and a card number in digits matched no pattern.
        record = {'form': {'full_name': 'Jane Q Customer', 'card': '4111111111111111', 'address': {'city': 'Formtown'},
                           'ids': [5555555555554444]},
                  'formData': [{'name': 'nickname', 'value': 'formnick-9'}],
                  'payment': {'card': 4012888888881881}, 'note': 'paid with 4000 0566 5566 5556 today'}
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'f.json', json.dumps(record))
            for secret in ('Jane', 'Customer', '4111111111111111', 'Formtown', '5555555555554444', 'formnick-9',
                           '4012888888881881', '4000 0566'):
                self.assertNotIn(secret, made)
            for kept in ('"full_name"', '"nickname"', 'paid with'):
                self.assertIn(kept, made)
            made, _ = self.file_export(tmp, 'f.log', 'submitted name=Jane Doe&card=4111111111111111\n'
                                                     'body {"card":"4111 1111 1111 1111"} sent\n')
            for secret in ('Jane', 'Doe', '4111'):
                self.assertNotIn(secret, made)

    def test_credentials_after_a_space_or_in_a_command_option_are_removed(self):
        lines = ['mysql --password hunter2xyz failed', 'login --token abcdef1234 refused', 'api_key abc123def rejected',
                 'X-Api-Key abc123ghi rejected', 'curl -u alfred2:hunter2pw https://api.example.test/v1',
                 'token abc123def456ghi expired', 'password is hunter2qrs', 'mysql -phunter2tuv']
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'c.log', '\n'.join(lines) + '\n')
            for secret in ('hunter2', 'abcdef1234', 'abc123', 'alfred2'):
                self.assertNotIn(secret, made)
            for kept in ('mysql --password <redacted> failed', 'X-Api-Key <redacted> rejected',
                         'curl -u <redacted> https://api.example.test/v1'):
                self.assertIn(kept, made)

    def test_a_request_path_in_a_home_at_the_root_is_not_a_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'g.log', 'GET /Final Report.pdf answered 404\nGET /Documents/taxes.pdf\n'
                                                     'GET /api/users/42 answered 200\nsee /secrets.env\n', home='/')
            for private in ('Final', 'Report', 'Documents', 'taxes', 'secrets.env'):
                self.assertNotIn(private, made)
            self.assertIn('GET /api/users/42 answered 200', made)
            # A file at the root is no page whatever the home: "/Final Report.pdf" ends like a file name.
            made, _ = self.file_export(tmp, 'h.log', 'wrote /Final Report.pdf\nsee /secrets.env\nopen /dashboard\n')
            for private in ('Final', 'Report', 'secrets.env'):
                self.assertNotIn(private, made)
            self.assertIn('open /dashboard', made)

    def test_the_user_name_joined_to_another_word_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as users:
            home = Path(users).resolve() / 'bob'
            home.mkdir()
            env = {'USER': 'bob', 'LOGNAME': 'bob', 'USERNAME': 'bob'}
            made, _ = self.file_export(tmp, 'n.log', 'built on bob-laptop from bob_backup\n', home=str(home),
                                       extra_env=env)
            self.assertEqual(made, 'built on <user>-laptop from <user>_backup\n')


class ShareableExportLastRoundTest(unittest.TestCase):
    """The last review round's open leaks of the shareable export (sweep N102, export-privacy last round)."""

    project = ShareableExportPolicyTest.project
    run_export = ShareableExportPolicyTest.run_export
    file_export = ShareableExportRepairTest.file_export
    browser_export = ShareableExportRepairTest.browser_export
    HOMES = ('/', '/nonexistroot/al', '/home/al', '/home/al b', "/tmp/jo[s]\u00e9 'x'")

    def test_a_relative_windows_path_with_one_backslash_goes_whole(self):
        lines = ['Error: wrote out\\Final Report.pdf', 'saved Acme Merger\\Plan.docx', 'see ..\\Acme Merger\\Plan.pdf']
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, _ = self.file_export(tmp, 'w.log', '\n'.join(lines) + '\n', home=home)
                text = self.browser_export(tmp, '; '.join(lines), home=home)
                for out in (made, text):
                    for private in ('Final', 'Report', 'Acme', 'Merger', 'Plan', 'out\\'):
                        self.assertNotIn(private, out)
                self.assertEqual(made, 'Error: wrote <local path>\nsaved <local path>\nsee <local path>\n')
                # An escaped quote or a selector's escaped colon is no path.
                made, _ = self.file_export(tmp, 'e.log', 'locator(\'.md\\:flex\') not found\n{"m":"say \\"hi\\""}\n',
                                           home=home)
                self.assertEqual(made, 'locator(\'.md\\:flex\') not found\n{"m":"say \\"hi\\""}\n')

    def test_a_credential_in_any_key_value_pair_shape_is_masked(self):
        record = {'header': [{'key': 'Cookie', 'value': 'a=b1c2d3'}, {'key': 'X-Session-Key', 'value': 's9k2l3m4n5'},
                             {'key': 'X-Auth', 'value': 'Basic dXNlcjpodW50ZXIy'},
                             {'key': 'Accept', 'value': 'text/html'}],
                  'form': [{'field': 'password', 'value': 'hunter2x'}],
                  'vars': [{'variable': 'api_key', 'current': {'raw': 'varkey-55'}, 'enabled': True},
                           {'name': 'Reset password link', 'value': 'resetlink-66', 'note': 'kept-note'}]}
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'p.json', json.dumps(record))
            # (Default-deny: beside a member that mentions a credential, a note goes too; see the final-round repair.)
            for secret in ('b1c2d3', 's9k2l3m4n5', 'dXNlcjpodW50ZXIy', 'hunter2x', 'varkey-55', 'resetlink-66',
                           'kept-note'):
                self.assertNotIn(secret, made)
            for kept in ('"Cookie"', '"X-Session-Key"', '"text/html"', '"enabled": true', '"Reset password link"'):
                self.assertIn(kept, made)

    def test_an_environment_value_that_is_a_url_or_short_is_masked(self):
        webhook = 'https://hooks.slack.com/services/' + 'T0ABCDEF1/B0ABCDEF2/abcdefghijklmnopqrstuvwx'
        env = {'SLACK_WEBHOOK_URL': webhook, 'PGPASSWORD': 'hunt3r', 'CT_PLAIN_HOST_URL': 'https://plain.example.test'}
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, printed = self.file_export(tmp, 'e.log', f'posted to {webhook} ok\npsql said hunt3r rejected\n'
                                                               'open https://plain.example.test/dashboard\n',
                                                 home=home, extra_env=env)
                for secret in ('T0ABCDEF1', 'B0ABCDEF2', 'abcdefghijklmnopqrstuvwx', 'hunt3r'):
                    self.assertNotIn(secret, made)
                self.assertIn('posted to https://hooks.slack.com/<redacted> ok', made)
                self.assertIn('open https://plain.example.test/dashboard', made)
                env_line = next(item for item in printed['removed'] if item.startswith('environment variable values'))
                self.assertTrue(env_line.endswith(': 2 found'), env_line)

    def test_a_one_time_token_in_a_request_path_is_removed(self):
        lines = ['GET /reset/k9Xq2Lm7Pz 200', 'POST /api/verify-email/k9Xq2Lm7Pz3 404', 'GET /api/users/42 200',
                 'open /dashboard', 'GET /verify-email/success 200']
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, _ = self.file_export(tmp, 't.log', '\n'.join(lines) + '\n', home=home)
                self.assertNotIn('k9Xq2Lm7Pz', made)
                self.assertEqual(made, 'GET /reset/<redacted> 200\nPOST /api/verify-email/<redacted> 404\n'
                                       'GET /api/users/42 200\nopen /dashboard\nGET /verify-email/success 200\n')
                text = self.browser_export(tmp, 'GET /reset/k9Xq2Lm7Pz 200; open /dashboard to retry', home=home)
                self.assertNotIn('k9Xq2Lm7Pz', text)
                self.assertIn('open /dashboard to retry', text)

    def test_pass_an_unlabeled_basic_credential_and_a_password_in_words_are_removed(self):
        lines = ['pass=hunter2x', 'login --pass hunter3y', '{"pass": "hunter4z"}', 'sent Basic dXNlcjpodW50ZXIy',
                 'password is correcthorsebattery', 'Password is required', 'Basic plan selected', 'F001: pass → fail']
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'c.log', '\n'.join(lines) + '\n')
            for secret in ('hunter2x', 'hunter3y', 'hunter4z', 'dXNlcjpodW50ZXIy', 'correcthorsebattery'):
                self.assertNotIn(secret, made)
            for kept in ('Password is required', 'Basic plan selected', 'F001: pass → fail', 'pass=<redacted>',
                         'sent Basic <redacted>', 'password is <redacted>'):
                self.assertIn(kept, made)
            made, _ = self.file_export(tmp, 'c.json', json.dumps({'note': 'Basic dXNlcjpodW50ZXIy',
                                                                  'msg': 'password is correcthorsebattery'}))
            for secret in ('dXNlcjpodW50ZXIy', 'correcthorsebattery'):
                self.assertNotIn(secret, made)

    def test_a_card_number_stored_as_a_json_number_is_removed(self):
        record = {'billing': {'number': 4111111111111111, 'amount': 4200, 'float': 5555555555554444.0},
                  'created_ms': 1700000000001}
        with tempfile.TemporaryDirectory() as tmp:
            made, printed = self.file_export(tmp, 'n.json', json.dumps(record))
            for secret in ('4111111111111111', '5555555555554444'):
                self.assertNotIn(secret, made)
            for kept in ('"amount": 4200', '"created_ms": 1700000000001'):
                self.assertIn(kept, made)
            entered = next(item for item in printed['removed'] if item.startswith('text typed'))
            self.assertTrue(entered.endswith(': 2 found'), entered)



class ShareableExportLastRound2Test(unittest.TestCase):
    """The last round's second review of the shareable export (sweep N102, export-privacy last round 2)."""

    project = ShareableExportPolicyTest.project
    run_export = ShareableExportPolicyTest.run_export
    file_export = ShareableExportRepairTest.file_export
    browser_export = ShareableExportRepairTest.browser_export
    HOMES = ShareableExportLastRoundTest.HOMES

    def test_a_json_file_with_its_extension_in_capitals_is_cleaned_as_json(self):
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                for name, content in (('x.JSON', json.dumps(JSON_CORPUS)), ('x.Jsonl', json.dumps(JSON_CORPUS) + '\n'),
                                      ('y.JsOn', json.dumps(JSON_CORPUS))):
                    made, _ = self.file_export(tmp, name, content, home=home)
                    for marker in JSON_MARKERS:
                        self.assertNotIn(marker, made, name)
                    self.assertIn('"Cookie"', made, name)

    def test_pair_shaped_credentials_written_as_json_text_are_masked(self):
        lines = ['{"key":"Cookie","value":"a=b1c2d3"}', '{"field":"password","value":"hunter2x"}',
                 'got {"key": "X-Session-Key", "value": "s9k2l3m4n5"} back', '{"key":"Accept","value":"text/html"}',
                 '{"m":"say \\"hi\\""}', '[INFO] ok {"a": 1}']
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, _ = self.file_export(tmp, 'j.log', '\n'.join(lines) + '\n', home=home)
                self.assertEqual(made, '{"key":"Cookie","value":"<redacted>"}\n{"field":"password","value":"<redacted>"}\n'
                                       'got {"key": "X-Session-Key", "value": "<redacted>"} back\n'
                                       '{"key":"Accept","value":"text/html"}\n{"m":"say \\"hi\\""}\n[INFO] ok {"a": 1}\n')
                har = {'log': {'entries': [{'response': {'content': {'text': json.dumps({'variables': [
                    {'key': 'X-Session-Key', 'value': 'QQQs9k2l3m4n5'}, {'field': 'password', 'value': 'QQQhunter'},
                    {'key': 'card', 'value': '4111 1111 1111 1111'}]})}}}]}}
                made, _ = self.file_export(tmp, 'h.json', json.dumps(har), home=home)
                for secret in ('QQQ', '4111'):
                    self.assertNotIn(secret, made)
                self.assertIn('X-Session-Key', made)
                text = self.browser_export(tmp, 'request {"key":"Cookie","value":"a=b1c2d3"} failed; open /dashboard',
                                           home=home)
                self.assertNotIn('b1c2d3', text)
                self.assertIn('open /dashboard', text)

    def test_a_fat_arrow_or_colon_equals_pair_keeps_no_credential(self):
        lines = ['Parameters: {"user"=>{"email"=>"a@b.example.test", "password"=>"hunter2x"}}', 'password => hunter2x',
                 '{:password=>"hunter2x"}', "array('password' => 'correcthorse')", '"api_key" => "k9Xq2Lm7Pz"',
                 'X-Api-Key => k9Xq2Lm7Pz', 'password := hunter2x', '[password] => hunter2x', 'pass => hunter2x',
                 '"theme" => "dark"']
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'a.log', '\n'.join(lines) + '\n')
            for secret in ('hunter2x', 'correcthorse', 'k9Xq2Lm7Pz'):
                self.assertNotIn(secret, made)
            self.assertEqual(made.splitlines(), [
                'Parameters: {"user"=>{"email"=>"<email>", "password"=><redacted>}}', 'password => <redacted>',
                '{:password=><redacted>}', "array('password' => <redacted>)", '"api_key" => <redacted>',
                'X-Api-Key => <redacted>', 'password :"<redacted>" <redacted>', '[password] => <redacted>', 'pass => <redacted>',
                '"theme" => "dark"'])

    def test_credentials_in_html_form_markup_and_other_text_pairs_are_masked(self):
        lines = ['<input name="password" value="correcthorse">', '<input type="password" value="correcthorse">',
                 '<input value="correcthorse" type="hidden" name="csrf_token">', 'name=password value=correcthorse',
                 'key: password, value: correcthorse', "['X-Session-Key', 'k9Xq2Lm7Pz']", "('api_key', 'k9Xq2Lm7Pz')",
                 '<input name="email" value="kept"> name=theme value=dark', "['a', 'b']"]
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, printed = self.file_export(tmp, 'f.log', '\n'.join(lines) + '\n', home=home)
                self.assertEqual(made.splitlines(), [
                    '<input name="password" value="<redacted>">', '<input type="password" value="<redacted>">',
                    '<input value="<redacted>" type="hidden" name="csrf_token">', 'name=password value=<redacted>',
                    'key: password, value: <redacted>', "['X-Session-Key', '<redacted>']", "('api_key', '<redacted>')",
                    '<input name="email" value="kept"> name=theme value=dark', "['a', 'b']"])
                credential = next(item for item in printed['removed'] if item.startswith('Authorization headers'))
                self.assertTrue(credential.endswith(': 7 found'), credential)



class ShareableExportFinalRoundTest(unittest.TestCase):
    """The final round of the shareable export: default-deny rules for the seven classes the last review still found
    (sweep N102, export-privacy final round)."""

    project = ShareableExportPolicyTest.project
    run_export = ShareableExportPolicyTest.run_export
    file_export = ShareableExportRepairTest.file_export
    browser_export = ShareableExportRepairTest.browser_export
    HOMES = ShareableExportLastRoundTest.HOMES
    HOOK = 'https://hooks.example.com/services/T0ABCDEF1/B0ABCDEF2/abcdefghijklmnopqrstuvwx'

    def test_every_segment_after_a_sensitive_step_is_removed_whatever_its_letters(self):
        lines = ['GET /reset/kXqLmPzAbCdE 200', 'GET /invite/AbCdEfGhIjKl 302', 'GET /reset/abcdefghijklmnop 200',
                 'GET /verify-email/42/abcdefghijxy 200', 'GET /api/password_resets/qwertyuiop 200',
                 'GET /magic-link/QWERTYUIOPAS 200', 'GET /auth/zxcvbnmasdfg 200', 'GET /download/plmoknijbuhv 200',
                 'GET /t/uhbygvtfcrdx 200', 'opened http://localhost:3000/confirm/edcrfvtgbyhn',
                 'GET /api/users/42 200', 'open /dashboard', 'GET /verify-email/success 200', 'GET /tokens/new 200']
        secrets = ('kXqLmPzAbCdE', 'AbCdEfGhIjKl', 'abcdefghijklmnop', 'abcdefghijxy', 'qwertyuiop', 'QWERTYUIOPAS',
                   'zxcvbnmasdfg', 'plmoknijbuhv', 'uhbygvtfcrdx', 'edcrfvtgbyhn')
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, _ = self.file_export(tmp, 't.log', '\n'.join(lines) + '\n', home=home)
                self.assertEqual(made.splitlines(), [
                    'GET /reset/<redacted> 200', 'GET /invite/<redacted> 302', 'GET /reset/<redacted> 200',
                    'GET /verify-email/<redacted> 200', 'GET /api/password_resets/<redacted> 200',
                    'GET /magic-link/<redacted> 200', 'GET /auth/<redacted> 200', 'GET /download/<redacted> 200',
                    'GET /t/<redacted> 200', 'opened http://localhost:3000/confirm/<redacted>',
                    'GET /api/users/42 200', 'open /dashboard', 'GET /verify-email/success 200', 'GET /tokens/new 200'])
                made, _ = self.file_export(tmp, 't.json', json.dumps({'url': 'https://app.example.test/reset/kXqLmPzAbCdE',
                                                                      'lines': lines}), home=home)
                text = self.browser_export(tmp, '; '.join(lines[:3]) + '; open /dashboard to retry', home=home)
                for out in (made, text):
                    for secret in secrets:
                        self.assertNotIn(secret, out)
                self.assertIn('open /dashboard to retry', text)

    def test_a_password_said_in_a_sentence_or_quoted_is_removed(self):
        lines = ['Your password is now hunterxyz', "password is 'correcthorse'", 'the password is "correct horse"',
                 'password is: hunterxyz', 'password changed to hunterxyz', 'Your password was set to hunterxyz.',
                 'password -> hunterxyz', 'password is correct horse battery staple', 'Password: correct horse battery',
                 'PIN is 4821', 'passcode is qwertyui', 'the secret is qwertyui', 'token qwertyuiopasdf in body',
                 'the password is \u201ccorrect horse\u201d', 'password: \u201ccorrect horse battery\u201d',
                 'password is \u2018correct horse\u2019', 'passcode = \u201copen sesame\u201d',
                 'Password is required', 'the token expired, sign in again', 'press the Enter key to continue',
                 'Click Save to keep your changes.', 'F001: pass → fail', 'pass rate 99%', 'Basic plan selected']
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, _ = self.file_export(tmp, 's.log', '\n'.join(lines) + '\n', home=home)
                self.assertEqual(made.splitlines(), [
                    'Your password is now <redacted>', "password is '<redacted>'", 'the password is "<redacted>"',
                    'password is: <redacted>', 'password changed to <redacted>', 'Your password was set to <redacted>.',
                    'password -> <redacted>', 'password is <redacted> <redacted> <redacted> <redacted>',
                    'Password: <redacted> <redacted> <redacted>', 'PIN is <redacted>', 'passcode is <redacted>',
                    'the secret is <redacted>', 'token <redacted> in body',
                    'the password is \u201c<redacted>\u201d', 'password: <redacted>', 'password is \u2018<redacted>\u2019',
                    'passcode = <redacted>', 'Password is required',
                    'the token expired, sign in again', 'press the Enter key to continue',
                    'Click Save to keep your changes.', 'F001: pass → fail', 'pass rate 99%', 'Basic plan selected'])
                made, _ = self.file_export(tmp, 's.json', json.dumps({'msg': lines[:17]}), home=home)
                text = self.browser_export(tmp, '; '.join(lines[:17]), home=home)
                for out in (made, text):
                    for secret in ('hunterxyz', 'correcthorse', 'correct horse', 'horse', 'battery', '4821', 'qwertyui',
                                   'sesame'):
                        self.assertNotIn(secret, out)

    def test_a_credential_named_by_any_member_of_its_object_is_masked(self):
        record = {'shapes': [{'paramName': 'token', 'paramValue': 'tk12345678'}, {'attribute': 'password', 'value': 'hunter2a'},
                             {'type': 'password', 'text': 'hunter2b'}, {'name': 'Api Key', 'data': 'akv12345'},
                             {'header': {'name': 'Cookie'}, 'value': 'b1c2d3e4'}, {'key': 'PHPSESSID', 'value': 'phpS3ss10n'},
                             {'JSESSIONID': 'jS3ss10nid'}, {'label': 'Password', 'input': 'hunter2c'},
                             {'headerName': 'X-Api-Key', 'headerValue': 12345678901}, {'name': 'sid', 'value': 'session_abcdefgh'}],
                  'kept': [{'id': 'F001', 'status': 'pass', 'title': 'Sign in'}, {'name': 'theme', 'value': 'dark'},
                           {'name': 'Reset password link', 'value': 'resetlink-66', 'note': 'kept-note'}]}
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, _ = self.file_export(tmp, 'p.json', json.dumps(record), home=home)
                logged, _ = self.file_export(tmp, 'p.log', 'got ' + json.dumps(record) + '\n', home=home)
                for out in (made, logged):
                    for secret in ('tk12345678', 'hunter2', 'akv12345', 'b1c2d3e4', 'phpS3ss10n', 'jS3ss10nid',
                                   '12345678901', 'abcdefgh', 'resetlink-66'):
                        self.assertNotIn(secret, out)
                self.assertEqual(json.loads(made)['kept'], [
                    {'id': 'F001', 'status': 'pass', 'title': 'Sign in'}, {'name': 'theme', 'value': 'dark'},
                    {'name': 'Reset password link', 'value': '<redacted>', 'note': '<redacted>'}])
                self.assertEqual(json.loads(made)['shapes'][4], {'header': {'name': 'Cookie'}, 'value': '<redacted>'})

    def test_an_environment_url_in_any_spelling_or_by_its_parts_is_masked(self):
        env = {'SLACK_WEBHOOK_URL': self.HOOK + '/', 'DATABASE_URL': 'postgres://app:s3cretpwd@db.internal:5432/app'}
        lines = [self.HOOK.replace('.com/', '.com:443/') + ' ok', self.HOOK.replace('.com/', '.com//') + ' ok',
                 self.HOOK.upper() + ' ok', self.HOOK + ' ok', self.HOOK.replace('https:', 'http:') + ' ok',
                 'POST /services/T0ABCDEF1/B0ABCDEF2/abcdefghijklmnopqrstuvwx 200',
                 'POST //services/T0ABCDEF1//B0ABCDEF2/abcdefghijklmnopqrstuvwx/ 200', self.HOOK + '?retry=1 ok',
                 'psql said s3cretpwd is wrong', 'open https://plain.example.test/dashboard']
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, _ = self.file_export(tmp, 'e.log', '\n'.join(lines) + '\n', home=home, extra_env=env)
                logged, _ = self.file_export(tmp, 'e.json', json.dumps({'calls': lines}), home=home, extra_env=env)
                for out in (made, logged):
                    for secret in ('T0ABCDEF1', 'B0ABCDEF2', 'abcdefghijklmnopqrstuvwx', 's3cretpwd'):
                        self.assertNotIn(secret.lower(), out.lower())
                self.assertEqual(made.splitlines()[:6], [
                    'https://hooks.example.com:443/<redacted> ok', 'https://hooks.example.com/<redacted> ok',
                    'HTTPS://HOOKS.EXAMPLE.COM/<redacted> ok', 'https://hooks.example.com/<redacted> ok',
                    'http://hooks.example.com/<redacted> ok', 'POST /<redacted> 200'])
                self.assertIn('open https://plain.example.test/dashboard', made)

    def test_every_rule_uses_one_list_of_credential_names(self):
        lines = ['passcode=hunter2a', 'PASSCODE: hunter2b', 'pw=hunter2c', 'db_pw=hunter2d', '--pw hunter2e',
                 '--passcode hunter2f', '"pw": "hunter2g"', "['pw', 'hunter2h']", 'JSESSIONID: hunter2i',
                 'phpsessid=hunter2j', 'cookie a=hunter2k']
        record = {'passcode': 'hunter2l', 'pw': 'hunter2m', 'pair': {'name': 'passcode', 'value': 'hunter2n'},
                  'list': ['pw', 'hunter2o'], 'command': ['app', '--pw', 'hunter2p']}
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'n.log', '\n'.join(lines) + '\n')
            self.assertEqual(made.splitlines(), [
                'passcode=<redacted>', 'PASSCODE: <redacted>', 'pw=<redacted>', 'db_pw=<redacted>', '--pw <redacted>',
                '--passcode <redacted>', '"pw": <redacted>', "['pw', '<redacted>']", 'JSESSIONID: <redacted>',
                'phpsessid=<redacted>', 'cookie <redacted>'])
            made, _ = self.file_export(tmp, 'n.json', json.dumps(record))
            self.assertNotIn('hunter2', made)
            self.assertEqual(json.loads(made)['command'], ['app', '--pw', '<redacted>'])

    def test_a_command_stored_as_a_list_is_cleaned_as_one_command_line(self):
        record = {'command': ['mysql', '-u', 'root', '--password', 'hunter2a'],
                  'curl': {'argv': ['curl', '-u', 'user:hunter2b', 'https://api.example.test/x']},
                  'cmd': ['psql', '--password=hunter2c'], 'deploy': ['deploy', '--token', 'hunter2d'],
                  'copy': {'command': ['cp', '/home/bob/Secret Plans.pdf', 'out']},
                  'test': {'command': ['npm', 'test', '--', '--grep', 'login']}}
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'c.json', json.dumps(record), home='/home/al')
            logged, _ = self.file_export(tmp, 'c.log', 'ran ' + json.dumps(record) + '\n', home='/home/al')
            for out in (made, logged):
                for secret in ('hunter2', 'bob', 'Secret', 'Plans'):
                    self.assertNotIn(secret, out)
            shown = json.loads(made)
            self.assertEqual(shown['command'], ['mysql', '-u', '<redacted>', '--password', '<redacted>'])
            self.assertEqual(shown['curl']['argv'], ['curl', '-u', '<redacted>', 'https://api.example.test/x'])
            self.assertEqual(shown['test']['command'], ['npm', 'test', '--', '--grep', 'login'])

    def test_a_backslash_anywhere_in_a_word_makes_it_a_path(self):
        lines = ['copied to Acme Merger\\', 'saved out\\ Final Report.pdf', 'wrote "Acme Merger\\"', 'in out\\',
                 'opened C:\\Users\\bob\\ Docs', 'locator(\'.md\\:flex\') not found']
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, _ = self.file_export(tmp, 'w.log', '\n'.join(lines) + '\n', home=home)
                self.assertEqual(made.splitlines(), ['copied to <local path>', 'saved <local path>', 'wrote <local path>',
                                                     'in <local path>', 'opened <local path>',
                                                     'locator(\'.md\\:flex\') not found'])
                logged, _ = self.file_export(tmp, 'w.json', json.dumps({'lines': lines[:5]}), home=home)
                text = self.browser_export(tmp, '; '.join(lines[:5]), home=home)
                for out in (logged, text):
                    for private in ('Acme', 'Merger', 'Final', 'Report', 'bob', 'Docs', 'out\\'):
                        self.assertNotIn(private, out)


class ShareableExportFinalRepairTest(unittest.TestCase):
    """The final round's review findings (sweep N102, export-privacy final round, repair 1): curly-quoted passphrases,
    an arrow, bar or mark between a secret word and its value, pair shapes under any key, and command lists holding
    numbers or objects."""

    project = ShareableExportPolicyTest.project
    run_export = ShareableExportPolicyTest.run_export
    file_export = ShareableExportRepairTest.file_export
    browser_export = ShareableExportRepairTest.browser_export
    HOMES = ('/', '/home/al', "/tmp/jo[s]\u00e9 'x'")

    def test_a_passphrase_in_curly_or_angle_quotes_is_removed_whole(self):
        lines = ['the password is \u201ccorrect horse\u201d', 'password: \u201ccorrect horse battery\u201d',
                 'password is \u2018correct horse\u2019', 'passcode = \u201copen sesame\u201d',
                 'Password: \u201cCorrect Horse\u201d', 'token \u00abopen sesame\u00bb in body',
                 'the password is \u201chunterxyz\u201d']
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, _ = self.file_export(tmp, 'q.log', '\n'.join(lines) + '\n', home=home)
                self.assertEqual(made.splitlines(), [
                    'the password is \u201c<redacted>\u201d', 'password: <redacted>', 'password is \u2018<redacted>\u2019',
                    'passcode = <redacted>', 'Password: <redacted>', 'token \u00ab<redacted>\u00bb in body',
                    'the password is \u201c<redacted>\u201d'])
                logged, _ = self.file_export(tmp, 'q.json', json.dumps({'msg': lines}), home=home)
                text = self.browser_export(tmp, '; '.join(lines), home=home)
                for out in (logged, text):
                    for secret in ('correct', 'horse', 'Horse', 'battery', 'sesame', 'hunterxyz'):
                        self.assertNotIn(secret, out)

    def test_an_arrow_bar_or_mark_between_a_secret_word_and_its_value_is_no_value(self):
        lines = ['password --> Hqx7zzv', 'password \u2192 Hqx7zzv', 'password \u21d2 Hqx7zzv', 'password \u279c Hqx7zzv',
                 'password \u00bb Hqx7zzv', 'password ~> Hqx7zzv', 'password == Hqx7zzv', 'password :: Hqx7zzv',
                 '| password | Hqx7zzv |', 'password: ... Hqx7zzv', 'password is \u2192 Hqx7zzv', 'token --> Hqx7zzv',
                 'password->Hqx7zzv', 'password->"Hqx7zzv"', 'password\u2192Hqx7zzv', 'password\u2014Hqx7zzv',
                 'password|Hqx7zzv', 'pin => 4821', 'pwd is now Hqx7zzv', 'F001: pass \u2192 fail']
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, _ = self.file_export(tmp, 'a.log', '\n'.join(lines) + '\n', home=home)
                shown = made.splitlines()
                for line, out in zip(lines[:-1], shown):
                    self.assertNotIn('Hqx7zzv', out, line)
                    self.assertNotIn('4821', out, line)
                    self.assertIn('<redacted>', out, line)
                self.assertEqual(shown[0], 'password --> <redacted>')
                self.assertEqual(shown[8], '| password | <redacted> |')
                self.assertEqual(shown[12], 'password-><redacted>')
                self.assertEqual(shown[-1], 'F001: pass \u2192 fail')
                logged, _ = self.file_export(tmp, 'a.json', json.dumps({'msg': lines}), home=home)
                text = self.browser_export(tmp, '; '.join(lines[:-1]), home=home)
                for out in (logged, text):
                    self.assertNotIn('Hqx7zzv', out)
                    self.assertNotIn('4821', out)

    def test_a_credential_named_or_mentioned_under_any_key_masks_its_object(self):
        record = {'everyday': [{'kind': 'secret', 'payload': 'hunter2a'}, {'category': 'pin', 'payload': '4821'},
                               {'role': 'cookie', 'payload': 'hunter2b'}, {'slot': 'session', 'payload': 'hunter2c'}],
                  'mentions': [{'step': 'Fill in password', 'input': 'hunter2d'},
                               {'description': 'Type the password', 'typed': 'hunter2e', 'entered': 'hunter2f',
                                'payload': 'hunter2g', 'answer': 'hunter2h', 'fill': 'hunter2i', 'keys': 'hunter2j',
                                'response': 'hunter2k', 'string': 'hunter2l', 'result': 'hunter2m'},
                               {'step': {'label': 'Password', 'action': 'fill'}, 'value': 'hunter2n'}],
                  'kept': [{'id': 'F001', 'status': 'pass', 'title': 'Sign in'}, {'status': 'pass', 'duration': 3},
                           {'outcome': 'pass', 'note': 'ok'}, {'name': 'theme', 'value': 'dark'},
                           {'description': 'Enter the password', 'id': 'F002', 'status': 'passed'},
                           {'url': 'https://app.example.test/reset-password', 'method': 'GET'}]}
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, _ = self.file_export(tmp, 'p.json', json.dumps(record), home=home)
                logged, _ = self.file_export(tmp, 'p.log', 'got ' + json.dumps(record) + '\n', home=home)
                for out in (made, logged):
                    self.assertNotIn('hunter2', out)
                    self.assertNotIn('4821', out)
                self.assertEqual(json.loads(made)['kept'], record['kept'])
                self.assertEqual(json.loads(made)['mentions'][2], {'step': {'label': 'Password', 'action': '<redacted>'},
                                                                   'value': '<redacted>'})

    def test_a_command_list_holding_a_number_or_an_object_loses_its_secret(self):
        record = {'command': ['app', '--password', 123456789, '--retries', 3],
                  'argv': ['app', '--password', {'v': 'hunter2x'}], 'args': ['app', '--token', ['hunter2y']],
                  'build': {'command': ['node', 'build.js', '--workers', 4]}}
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'c.json', json.dumps(record), home='/home/al')
            logged, _ = self.file_export(tmp, 'c.log', 'ran ' + json.dumps(record) + '\n', home='/home/al')
            for out in (made, logged):
                for secret in ('123456789', 'hunter2'):
                    self.assertNotIn(secret, out)
            shown = json.loads(made)
            self.assertEqual(shown['command'], ['app', '--password', '<redacted>', '--retries', 3])
            self.assertEqual(shown['argv'], ['app', '--password', '<redacted>'])
            self.assertEqual(shown['build']['command'], ['node', 'build.js', '--workers', 4])

    def test_ordinary_prose_after_a_secret_word_stays_readable(self):
        lines = ['The key point is speed.', 'The password reset email arrived.', 'Token usage dropped by half.',
                 'Primary key violation on users table', 'Missing key prop in list', 'Pin the tab to the left',
                 'Pass the token to the API handler.', 'open /dashboard', 'GET /api/users/42',
                 'Click Save to keep your changes.', 'ran pwd in the shell']
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'o.log', '\n'.join(lines) + '\n', home='/home/al')
            self.assertEqual(made.splitlines(), lines)

    def test_a_quoted_environment_url_is_masked_with_its_path(self):
        env = {'B_URL': '"https://api.zed.test/v1/zzqqyyxxwwvv"', 'C_URL': "'https://c.zed.test/hook/abcdefghijkl'"}
        lines = ['GET https://api.zed.test/v1/zzqqyyxxwwvv 200', 'GET /v1/zzqqyyxxwwvv 200',
                 'POST https://c.zed.test/hook/abcdefghijkl ok']
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'u.log', '\n'.join(lines) + '\n', home='/home/al', extra_env=env)
            for secret in ('zzqqyyxxwwvv', 'abcdefghijkl'):
                self.assertNotIn(secret, made)
            self.assertIn('https://api.zed.test/<redacted>', made)



class ShareableExportFinalRepair2Test(unittest.TestCase):
    """The final round's second review (sweep N102, export-privacy final round, repair 2): every rule uses the one
    list of credential names, also joined to another word without a separator; a modal, filler or list does not hide
    a said value; the argument after a credential option goes whole."""

    project = ShareableExportPolicyTest.project
    run_export = ShareableExportPolicyTest.run_export
    file_export = ShareableExportRepairTest.file_export
    browser_export = ShareableExportRepairTest.browser_export
    HOMES = ('/', '/home/al', "/tmp/jo[s]\u00e9 'x'")

    def outputs(self, tmp, lines, home):
        """The lines as a .log, as JSON strings and as a browser run's error."""
        made, _ = self.file_export(tmp, 'x.log', '\n'.join(lines) + '\n', home=home)
        logged, _ = self.file_export(tmp, 'x.json', json.dumps({'msg': lines}), home=home)
        text = self.browser_export(tmp, '. '.join(lines), home=home)
        return made, (made, logged, text)

    def test_every_name_on_the_one_list_is_followed_by_its_value_in_a_sentence(self):
        names = ('otp', 'session id', 'cookie', 'cvv', 'apikey', 'api key', 'credential', 'passwort', 'jwt', 'auth', 'ssn',
                 'card number', 'sid', 'pass', 'passcode', 'pw', 'pwd', 'token', 'csrf', 'credentials')
        lines = [f'the {name} is now Leakzebra{n}x' for n, name in enumerate(names)]
        lines += ['your otp is now 482193', 'the session id is now 8f3a9c2d', 'the cookie is now 8f3a9c2dxx',
                  'Your credential is now zebra9colt', 'ssn is now 123-45-6789', 'the cvv is 123',
                  'Session: Leakzebra98']
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, outs = self.outputs(tmp, lines, home)
                for out in outs:
                    for secret in ('Leakzebra', '482193', '8f3a9c2d', 'zebra9colt', '123-45-6789', 'cvv is 123'):
                        self.assertNotIn(secret, out)
                self.assertEqual(made.splitlines()[1], 'the session id is now <redacted>')
                self.assertEqual(made.splitlines()[11], 'the card number is now <redacted>')

    def test_a_name_joined_to_another_word_without_a_separator_is_a_credential_name(self):
        lines = ['adminpwd: Leakzebra2', 'dbpass=Leakzebra3', 'userpw=Leakzebra4', 'authtoken Leakzebra13',
                 '--dbpassword Leakzebra5', 'mypassword=Leakzebra6', 'compass: north', 'bypass=skipcache']
        record = {'userpw': 'Leak8', 'adminPwd': 'Leak9', 'dbpassword': 'Leak10', 'authtoken': 'Leak11',
                  'bypass': 'yes', 'compass': 'north'}
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'j.log', '\n'.join(lines) + '\n', home='/home/al')
            self.assertEqual(made.splitlines(), [
                'adminpwd: <redacted>', 'dbpass=<redacted>', 'userpw=<redacted>', 'authtoken <redacted>',
                '--dbpassword <redacted>', 'mypassword=<redacted>', 'compass: north', 'bypass=skipcache'])
            made, _ = self.file_export(tmp, 'j.json', json.dumps(record), home='/home/al')
            shown = json.loads(made)
            self.assertNotIn('Leak', made)
            self.assertEqual((shown['bypass'], shown['compass']), ('yes', 'north'))
            # An environment variable named like a credential without a separator: its short value goes too.
            made, _ = self.file_export(tmp, 'e.log', 'login refused for Lk9z\n', home='/home/al',
                                       extra_env={'CT_SYNTHETIC_USERPW': 'Lk9z'})
            self.assertNotIn('Lk9z', made)

    def test_a_modal_filler_or_list_does_not_hide_a_said_value(self):
        lines = ['The new password will be Hunterzebra', 'The new password will be Hunter2zebra', 'Your PIN will be 4821',
                 'password should be Hunterzebra', 'password is literally Hunterzebra', 'password is just Hunterzebra',
                 'password is simply Hunterzebra', 'password is actually Hunterzebra', 'password must be Hunterzebra',
                 'the token can be Hunterzebra', 'passwords are Aqqqzebra and Kettlefox',
                 'passwords are Aqqqzebra, Bqqqzebra and Kettlefox', 'password was reset; new one is Kettlefox']
        for home in self.HOMES:
            with self.subTest(home=home), tempfile.TemporaryDirectory() as tmp:
                made, outs = self.outputs(tmp, lines, home)
                for out in outs:
                    for secret in ('Hunter', 'zebra', '4821', 'Kettlefox'):
                        self.assertNotIn(secret, out)
                self.assertEqual(made.splitlines()[0], 'The new password will be <redacted>')
                self.assertEqual(made.splitlines()[-1], 'password was reset; new one is <redacted>')

    def test_the_argument_after_a_credential_option_goes_whole(self):
        record = {'cmd': ['x', '--password', 'Leak, zebra'], 'list': ['x', '--password', 'meet me at the castle'],
                  'quote': ['x', '--password', "it's mine"], 'lead': {'cmd': ['x', '--password', ' Leakzebra18']},
                  'nested': {'argv': [['x', 'password', 'zebracoltf']]}, 'win': {'cmd': ['x', '/password', 'zebracoltg']},
                  'curl': {'cmd': ['curl', '-H', 'Authorization: Bearer abcdefgh', 'https://api.example.test/x']}}
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'a.json', json.dumps(record), home='/home/al')
            logged, _ = self.file_export(tmp, 'a.log', 'ran ' + json.dumps(record) + '\n'
                                         + 'x --password "Leak, zebra"\n', home='/home/al')
            for out in (made, logged):
                for secret in ('Leak', 'zebra', 'castle', 'mine', 'abcdefgh'):
                    self.assertNotIn(secret, out)
            shown = json.loads(made)
            self.assertEqual(shown['cmd'], ['x', '--password', '<redacted>'])
            self.assertEqual(shown['list'], ['x', '--password', '<redacted>'])
            self.assertEqual(shown['quote'], ['x', '--password', '<redacted>'])
            self.assertEqual(shown['nested']['argv'], [['x', 'password', '<redacted>']])
            self.assertEqual(shown['curl']['cmd'], ['curl', '-H', 'Authorization: <redacted>',
                                                    'https://api.example.test/x'])
            self.assertIn('x --password <redacted>', logged)

    def test_ordinary_prose_and_commands_around_the_one_list_stay_readable(self):
        lines = ['The session ended at noon.', 'Click the Session tab.', 'The auth service is down',
                 'Pass the value to the function.', 'tests pass in CI', 'The cookie banner was dismissed.',
                 'The OTP field is empty', 'Enter the card number', 'Your password must be at least 8 characters long.',
                 'The PIN can be changed in settings.', 'The password will expire in 3 days.',
                 'Your session is about to expire.', 'open /dashboard', 'compass: north']
        with tempfile.TemporaryDirectory() as tmp:
            made, _ = self.file_export(tmp, 'r.log', '\n'.join(lines) + '\n', home='/home/al')
            self.assertEqual(made.splitlines(), lines)
            record = {'cmd': ['npm', 'run', 'build'], 'ssh': {'argv': ['ssh', '-p', '2222', 'host']},
                      'fields': ['password', 'email', 'name']}
            made, _ = self.file_export(tmp, 'r.json', json.dumps(record), home='/home/al')
            self.assertEqual(json.loads(made), record)


if __name__ == '__main__':
    unittest.main()
