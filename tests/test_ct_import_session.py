"""`clickthrough import-session` (scripts/ct-import-session.py, docs/import.md): a session-recorder ZIP or a HAR
becomes a draft bug and a draft journey, reported, not proven; unsafe archives are refused; drafts never count."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'
TOOL = SCRIPTS / 'ct-import-session.py'
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ct_mcp import build_project  # noqa: E402

SECRETS = ('SECRETCOOKIE', 'hunter2pass', 'tok123value', 'abc123session', 'pwuser', 'abcdefghijklmnopqrst')
HAR = {'log': {'version': '1.2', 'pages': [{'title': 'Invoices'}], 'entries': [
    {'startedDateTime': '2026-01-01T00:00:00Z',
     'request': {'method': 'GET', 'url': 'https://app.example.test/invoices?session=abc123session',
                 'headers': [{'name': 'Cookie', 'value': 'sid=SECRETCOOKIE'}]},
     'response': {'status': 200, 'content': {'mimeType': 'text/html'}}},
    {'startedDateTime': '2026-01-01T00:00:01Z',
     'request': {'method': 'POST', 'url': 'https://pwuser:pw@app.example.test/api/invoices?token=tok123value#frag',
                 'postData': {'text': 'password=hunter2pass'}},
     'response': {'status': 500, 'content': {'mimeType': 'application/json', 'text': 'stack trace hunter2pass'}}},
    {'request': {'method': 'GET', 'url': 'https://app.example.test/app.js'},
     'response': {'status': 200, 'content': {'mimeType': 'application/javascript'}}}]}}
REPORT = ('# Saving an invoice with a discount shows a total of 0\n\nRecorded at https://app.example.test/invoices\n\n'
          '## Steps to reproduce\n1. Open invoices\n2. Add a 10% discount\n3. Press Save\n\n'
          '## Expected\nThe total is 90.\n\n## Actual\nThe total is 0. Authorization: Bearer abcdefghijklmnopqrst\n')


def session_zip(path, extra=(), report=REPORT, har=HAR, folder='session-1/'):
    """A session-recorder export as its docs describe it: report.md and network.har (plus a screenshot)."""
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        if report is not None:
            z.writestr(folder + 'report.md', report)
        if har is not None:
            z.writestr(folder + 'network.har', json.dumps(har))
        z.writestr(folder + 'screenshot.png', b'\x89PNG fixture')
        for info, data in extra:
            z.writestr(info, data)
    return path


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob('*')) if p.is_file() and '.git' not in p.parts}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / 'project'
        (self.root / '.clickthrough').mkdir(parents=True)
        self.inbox = self.base / 'inbox'
        self.inbox.mkdir()

    def run_tool(self, *args, root=None):
        return subprocess.run([sys.executable, str(TOOL), '--project', str(root or self.root), *args],
                              capture_output=True, text=True, timeout=300)

    def imported(self, *args):
        out = self.run_tool(*args, '--json')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        result = json.loads(out.stdout)
        folder = self.root / result['folder']
        return result, folder

    def drafts(self, folder):
        return (yaml.safe_load((folder / 'draft-bug.yaml').read_text()),
                yaml.safe_load((folder / 'draft-journey.yaml').read_text()))


class ImportTest(Base):
    def test_a_session_zip_becomes_a_draft_bug_and_a_draft_journey(self):
        result, folder = self.imported(str(session_zip(self.inbox / 'session.zip')))
        self.assertEqual((result['kind'], result['label'], result['has_report'], result['has_har']),
                         ('session-recorder-zip', 'reported, not proven', True, True))
        bug, journey = self.drafts(folder)
        for draft in (bug, journey):
            self.assertIs(draft['draft'], True)
            self.assertEqual(draft['label'], 'reported, not proven')
            self.assertEqual(draft['imported_from'], result['id'])
            self.assertIsNone(draft['id'])
        self.assertEqual(bug['title'], 'Saving an invoice with a discount shows a total of 0')
        self.assertEqual(bug['how_known'], 'reported')
        self.assertEqual(bug['reported']['steps'], ['Open invoices', 'Add a 10% discount', 'Press Save'])
        self.assertEqual(bug['reported']['expected'], 'The total is 90.')
        self.assertEqual(bug['failed_requests'], [{'method': 'POST', 'url': 'https://app.example.test/api/invoices?token=<redacted>',
                                                   'status': 500}])
        self.assertEqual(journey['status'], 'untested')
        self.assertIsNone(journey['test_file'])
        self.assertEqual([s['do'] for s in journey['steps']][:3], ['Open invoices', 'Add a 10% discount', 'Press Save'])
        self.assertEqual(journey['steps'][-1]['see'], 'The total is 90.')
        self.assertEqual(journey['start'], 'https://app.example.test/invoices')
        requests = json.loads((folder / 'requests.json').read_text())
        self.assertEqual(requests['observed_api'], ['POST https://app.example.test/api/invoices'])
        record = json.loads((folder / 'import.json').read_text())
        self.assertEqual((record['reproductions'], record['source_name']), ([], 'session.zip'))
        # Private and Git-ignored; no header, cookie, body, query value, user info or bearer token is kept.
        self.assertEqual((self.root / '.clickthrough/imports/.gitignore').read_text().splitlines()[-1], '*')
        written = b''.join(tree(self.root / '.clickthrough').values()).decode()
        for secret in SECRETS:
            self.assertNotIn(secret, written)
        self.assertNotIn(str(self.inbox), written)  # no local path of the file given
        # Only the import folder was written: the screenshot was never extracted.
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         ['draft-bug.yaml', 'draft-journey.yaml', 'import.json', 'requests.json'])

    def test_a_plain_har_imports_and_the_same_file_twice_writes_nothing(self):
        har = self.inbox / 'network.har'
        har.write_text(json.dumps(HAR))
        result, folder = self.imported(str(har))
        bug, journey = self.drafts(folder)
        self.assertEqual((result['kind'], result['has_report']), ('har', False))
        self.assertEqual(bug['title'], 'POST /api/invoices returned 500')
        self.assertEqual([s['do'] for s in journey['steps']], ['open Invoices'])
        before = tree(self.root)
        again, _ = self.imported(str(har))
        self.assertTrue(again['already_imported'])
        self.assertEqual(tree(self.root), before)

    def test_through_the_clickthrough_command(self):
        env = {k: v for k, v in os.environ.items() if k not in ('PYTHONPATH', 'PYTHONHOME')}
        out = subprocess.run([sys.executable, '-m', 'clickthrough', 'import-session', str(session_zip(self.inbox / 's.zip'))],
                             cwd=self.root, capture_output=True, text=True, timeout=300,
                             env={**env, 'PYTHONPATH': str(ROOT / 'src')})
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn('reported, not proven', out.stdout)
        self.assertEqual(len(list((self.root / '.clickthrough/imports').glob('IMP-*/import.json'))), 1)


def entry(name, mode=None):
    info = zipfile.ZipInfo(name)
    if mode is not None:
        info.create_system = 3
        info.external_attr = mode << 16
    return info


def mark_encrypted(path, name):
    """Set the encrypted bit of one entry in its local header and central directory (zipfile cannot write one)."""
    data = bytearray(path.read_bytes())
    with zipfile.ZipFile(path) as z:
        offset = z.getinfo(name).header_offset
    data[offset + 6] |= 0x1
    at = data.find(b'PK\x01\x02')
    while at != -1:
        length = int.from_bytes(data[at + 28:at + 30], 'little')
        if bytes(data[at + 46:at + 46 + length]) == name.encode():
            data[at + 8] |= 0x1
        at = data.find(b'PK\x01\x02', at + 4)
    path.write_bytes(bytes(data))
    return path


class RefusalTest(Base):
    def refused(self, path, words):
        out = self.run_tool(str(path))
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn(words, out.stderr)
        self.assertFalse((self.root / '.clickthrough/imports').exists(), 'nothing is written for a refused file')

    def test_zip_slip_absolute_paths_and_odd_names_are_refused(self):
        for n, name in enumerate(('../evil.sh', 'session/../../evil.sh', '/etc/evil', 'C:/evil', 'a\\..\\evil')):
            with self.subTest(name=name):
                path = session_zip(self.inbox / f'bad{n}.zip', extra=[(entry(name), b'echo pwned')])
                self.refused(path, 'nothing was imported')

    def test_a_symlink_entry_is_refused(self):
        path = session_zip(self.inbox / 'link.zip', extra=[(entry('session-1/link', mode=0o120777), '/etc/passwd')])
        self.refused(path, 'is a symbolic link')

    def test_an_oversize_entry_and_a_zip_bomb_are_refused(self):
        big = self.inbox / 'big.zip'
        with zipfile.ZipFile(big, 'w', zipfile.ZIP_STORED) as z:
            z.writestr('report.md', REPORT)
            z.writestr('video.webm', b'\0' * (32 * 1024 * 1024 + 1))
        self.refused(big, 'over the 33554432-byte limit')
        bomb = self.inbox / 'bomb.zip'
        with zipfile.ZipFile(bomb, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('report.md', REPORT)
            z.writestr('network.har', b' ' * (8 * 1024 * 1024))
        self.refused(bomb, 'zip bomb')

    def test_encrypted_duplicate_and_too_many_entries_are_refused(self):
        self.refused(mark_encrypted(session_zip(self.inbox / 'enc.zip', extra=[('secret.bin', b'x')]), 'secret.bin'), 'is encrypted')
        self.refused(session_zip(self.inbox / 'dup.zip', extra=[('session-1/REPORT.md', 'again')]), 'twice')
        many = self.inbox / 'many.zip'
        with zipfile.ZipFile(many, 'w') as z:
            for i in range(2001):
                z.writestr(f'f{i}.txt', b'')
        self.refused(many, 'over the 2000-entry limit')

    def test_a_symlinked_file_and_files_that_are_not_sessions_are_refused(self):
        real = session_zip(self.inbox / 'real.zip')
        (self.inbox / 'link.zip').symlink_to(real)
        self.refused(self.inbox / 'link.zip', 'is a symbolic link')
        (self.inbox / 'notes.json').write_text('{"hello": 1}')
        self.refused(self.inbox / 'notes.json', 'not a HAR file')
        self.refused(session_zip(self.inbox / 'empty.zip', report=None, har=None), 'neither report.md nor network.har')

    def test_a_symlinked_imports_folder_is_refused(self):
        elsewhere = self.base / 'elsewhere'
        elsewhere.mkdir()
        (self.root / '.clickthrough/imports').symlink_to(elsewhere)
        out = self.run_tool(str(session_zip(self.inbox / 's.zip')))
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn('symbolic link', out.stderr)
        self.assertEqual(list(elsewhere.iterdir()), [])


class GateTest(Base):
    """Imported items never make READY or a pass; only Clickthrough's own run counts, and links to the import."""

    def setUp(self):
        super().setUp()
        shutil.rmtree(self.root)
        self.root.mkdir()
        build_project(self.root)   # one P0 flow, run through the real runner: READY

    def check(self):
        out = subprocess.run([sys.executable, str(SCRIPTS / 'ct-check.py'), '--file', str(self.root / '.clickthrough/flows.yaml'),
                              '--json', '--require-ready'], capture_output=True, text=True, timeout=300)
        return out.returncode, json.loads(out.stdout)

    def registry(self):
        return yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())

    def save(self, registry):
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))

    def rerun(self, value):
        """A new run of F1 against the product with `value` saved: fails unless value is 'correct'."""
        (self.root / 'value.txt').write_text(value)
        out = subprocess.run(['bash', str(SCRIPTS / 'new-run.sh'), '--project', str(self.root), '--mode', 'continue'],
                             text=True, capture_output=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        run_id = Path(out.stdout.strip()).name
        subprocess.run([sys.executable, str(SCRIPTS / 'ct.py'), '--project', str(self.root), 'run', '--flow', 'F1',
                        '--run-id', run_id, '--target', 'local', '--environment', 'local fixture v1', '--',
                        sys.executable, 'clickthrough-tests/F1.py'], cwd=self.root, text=True, capture_output=True)
        return run_id

    def test_an_import_changes_neither_the_verdict_nor_the_runs(self):
        (self.root / 'value.txt').write_text('wrong')   # the product is now broken: not READY
        code, before = self.check()
        self.assertNotEqual(before['verdict'], 'READY')
        runs = tree(self.root / '.clickthrough/runs')
        registry = (self.root / '.clickthrough/flows.yaml').read_bytes()
        self.imported(str(session_zip(self.inbox / 's.zip')))
        code_after, after = self.check()
        self.assertEqual((code_after, after['verdict']), (code, before['verdict']))
        self.assertEqual(tree(self.root / '.clickthrough/runs'), runs)
        self.assertEqual((self.root / '.clickthrough/flows.yaml').read_bytes(), registry)

    def test_drafts_copied_into_the_registers_are_errors(self):
        _, folder = self.imported(str(session_zip(self.inbox / 's.zip')))
        bug, journey = self.drafts(folder)
        registry = self.registry()
        flow = dict(registry['flows'][0], **{k: v for k, v in journey.items() if k not in ('version', 'id', 'next', 'status')})
        flow.update(id='F2', status='pass')   # dressed as a passing flow, with F1's receipt
        self.save(dict(registry, flows=[*registry['flows'], flow]))
        code, report = self.check()
        self.assertEqual(code, 1, report)
        self.assertNotEqual(report['verdict'], 'READY')
        self.assertTrue(any('F2: is a draft journey from an imported session' in e for e in report['errors']), report['errors'])
        self.save(registry)
        for how_known in ('reported', 'ran'):
            with self.subTest(how_known=how_known):
                draft = {k: v for k, v in bug.items() if k not in ('version', 'next')}
                draft.update(id='B9', severity='low', how_known=how_known, flows=['F1'])
                (self.root / '.clickthrough/bugs.yaml').write_text(yaml.safe_dump({'version': 1, 'bugs': [draft]}))
                code, report = self.check()
                self.assertEqual(code, 1, report)
                self.assertNotEqual(report['verdict'], 'READY')
                self.assertTrue(any('bug B9: is a draft bug from an imported session' in e for e in report['errors']),
                                report['errors'])

    def test_a_receipt_or_artifact_under_imports_is_never_evidence(self):
        registry = self.registry()
        last = registry['flows'][0]['last_run']
        folder = self.root / '.clickthrough/imports/IMP-000000000000'
        folder.mkdir(parents=True)
        (folder / 'result.json').write_bytes((self.root / last['result']).read_bytes())
        moved = dict(registry, flows=[dict(registry['flows'][0], last_run=dict(last, result='.clickthrough/imports/IMP-000000000000/result.json'))])
        self.save(moved)
        code, report = self.check()
        self.assertIn(code, (1, 2))
        self.assertNotEqual(report['verdict'], 'READY')
        self.assertTrue(any('.clickthrough/imports/' in e for e in report['errors']), report['errors'])
        self.save(registry)
        receipt_path = self.root / last['result']
        receipt = json.loads(receipt_path.read_text())
        shot = folder / 'screenshot.png'
        shot.write_bytes(b'\x89PNG imported')
        receipt['artifacts'].append({'path': '.clickthrough/imports/IMP-000000000000/screenshot.png',
                                     'sha256': hashlib.sha256(shot.read_bytes()).hexdigest()})
        receipt_path.write_text(json.dumps(receipt))
        code, report = self.check()
        self.assertNotEqual(report['verdict'], 'READY')
        self.assertTrue(any('.clickthrough/imports/' in e for e in report['errors']), report['errors'])

    def test_ct_py_refuses_imported_files_as_artifacts_or_observations(self):
        folder = self.root / '.clickthrough/imports/IMP-000000000000'
        folder.mkdir(parents=True)
        (folder / 'shot.png').write_bytes(b'\x89PNG imported')
        (folder / 'observations.json').write_text(json.dumps({'tool': 'recorder', 'steps': [{'do': 'look', 'saw': 'page'}],
                                                              'assertions': [{'expected': 'x', 'observed': 'x', 'passed': True}]}))
        run_id = (self.root / '.clickthrough/runs/CURRENT').read_text().strip()
        common = ['--flow', 'F1', '--run-id', run_id, '--target', 'local', '--environment', 'local']
        before = tree(self.root / '.clickthrough/runs')
        for argv in (['record', *common, '--observations', '.clickthrough/imports/IMP-000000000000/observations.json'],
                     ['run', *common, '--artifact', '.clickthrough/imports/IMP-000000000000/shot.png', '--',
                      sys.executable, 'clickthrough-tests/F1.py']):
            with self.subTest(argv=argv[0]):
                out = subprocess.run([sys.executable, str(SCRIPTS / 'ct.py'), '--project', str(self.root), *argv],
                                     cwd=self.root, capture_output=True, text=True)
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('reported, not proven, and never evidence', out.stderr + out.stdout)
        self.assertEqual(tree(self.root / '.clickthrough/runs'), before)

    def test_a_reproduction_run_links_to_the_import(self):
        earlier = (self.root / '.clickthrough/runs/CURRENT').read_text().strip()
        result, folder = self.imported(str(session_zip(self.inbox / 's.zip')))
        iid = result['id']
        # The fixture's own run predates the import: it cannot be the reproduction.
        out = self.run_tool('link', iid, '--run-id', earlier, '--flow', 'F1')
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn('no valid receipt recorded after the import', out.stderr)
        for argv, words in ((['link', iid, '--run-id', earlier, '--flow', 'F404'], 'is not in .clickthrough/flows.yaml'),
                            (['link', 'IMP-zzz', '--run-id', earlier, '--flow', 'F1'], 'is not an import id')):
            out = self.run_tool(*argv)
            self.assertEqual(out.returncode, 1)
            self.assertIn(words, out.stderr)
        registry = self.registry()
        self.save(dict(registry, flows=[dict(registry['flows'][0], draft=True)]))
        out = self.run_tool('link', iid, '--run-id', earlier, '--flow', 'F1')
        self.assertIn('still a draft', out.stderr)
        self.save(registry)
        self.assertEqual(json.loads((folder / 'import.json').read_text())['reproductions'], [])
        # Clickthrough's own run reproduces it.
        failing = self.rerun('wrong')
        out = self.run_tool('link', iid, '--run-id', failing, '--flow', 'F1', '--json')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual((json.loads(out.stdout)['outcome'], json.loads(out.stdout)['label']), ('reproduced', 'reported, not proven'))
        passing = self.rerun('correct')
        out = self.run_tool('link', iid, '--run-id', passing, '--flow', 'F1', '--json')
        self.assertEqual(json.loads(out.stdout)['outcome'], 'not_reproduced')
        record = json.loads((folder / 'import.json').read_text())
        self.assertEqual([(r['run_id'], r['flow'], r['outcome']) for r in record['reproductions']],
                         [(failing, 'F1', 'reproduced'), (passing, 'F1', 'not_reproduced')])
        self.assertEqual(record['label'], 'reported, not proven')
        listed = self.run_tool('list')
        self.assertIn(f'reproduced in run {failing} (F1)', listed.stdout)
        # The drafts themselves are unchanged: a reproduction never turns them into evidence.
        bug, journey = self.drafts(folder)
        self.assertTrue(bug['draft'] and journey['draft'])


if __name__ == '__main__':
    unittest.main()
