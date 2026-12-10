"""Execute both multi-user demo modes and verify observed outcomes; no model or paid API."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

root = Path(__file__).resolve().parents[2]
output = Path(tempfile.mkdtemp(prefix='clickthrough-multi-user-'))
mode = os.environ.get('CT_DEMO_MODE', 'local')
image = os.environ.get('CT_DEMO_IMAGE')
# carol signs in through the form with a passphrase the check reads from the environment (value_env), as a real
# test credential would be. The value is the demo app's fixed synthetic passphrase, not a secret.
PASSPHRASE = 'synthetic-demo-passphrase'
env = dict(os.environ, CT_DEMO_PASSPHRASE=PASSPHRASE)


def files_containing(folder, text):
    """Run-folder files that contain text, looking inside trace archives too. Videos and screenshots are binary
    captures and are not searched: a password field is masked in them by the browser, a text field is not."""
    needle, found = text.encode(), []
    for file in sorted(folder.rglob('*')):
        if not file.is_file() or file.suffix in ('.webm', '.png'):
            continue
        if file.suffix == '.zip':
            with zipfile.ZipFile(file) as archive:
                found += [f'{file.name}:{name}' for name in archive.namelist() if needle in archive.read(name)]
        elif needle in file.read_bytes():
            found.append(str(file.relative_to(folder)))
    return found


# F002 is a control: it passes in both variants.
expected = {'broken': {'F001': 'fail', 'F002': 'pass', 'F003': 'fail', 'F004': 'fail', 'F005': 'fail', 'F006': 'fail'},
            'fixed': {'F001': 'pass', 'F002': 'pass', 'F003': 'pass', 'F004': 'pass', 'F005': 'pass', 'F006': 'pass'}}
for variant, statuses in expected.items():
    command = [sys.executable, str(root / 'scripts/ct.py'), 'check', '--mode', mode,
               '--config', f'examples/multi-user/{variant}.json', '--output', str(output / variant)]
    if image: command += ['--image', image]
    result = subprocess.run(command, cwd=root, timeout=300, env=env)
    summary = json.loads((output / variant / 'summary.json').read_text())
    assert result.returncode == (1 if 'fail' in statuses.values() else 0), summary
    flows = {f['id']: f for f in summary['flows']}
    assert {k: f['status'] for k, f in flows.items()} == statuses, summary
    for flow in flows.values():   # every step is labelled with its actor, and evidence is per actor
        assert all(e['actor'] in flow['actors'] or e['action'] == 'together' for e in flow['step_log']), flow['step_log']
        assert any(Path(p).name.startswith('trace-') for p in flow['artifacts']), flow['artifacts']
    # alice and carol are signed in once and reused by F002 and F003; F001 and F004 sign in inside the journey.
    sessions = {s['name']: s for s in summary['sessions']}
    assert {n: (s['status'], s['used_by']) for n, s in sessions.items()} == {
        'alice': ('pass', ['F002', 'F003']), 'carol': ('pass', ['F002', 'F003'])}, summary['sessions']
    assert flows['F002']['signed_in'] == {'alice': 'alice', 'carol': 'carol'}, flows['F002']
    assert not any('/login' in str(s.get('path')) for s in flows['F002']['steps']), flows['F002']['steps']
    # The passphrase was typed (carol is signed in) and is nowhere in the run folder, traces included.
    assert sessions['carol']['trace_gaps'] == [{'actor': 'user', 'from_step': 3, 'reason': 'value_env CT_DEMO_PASSPHRASE'}], sessions['carol']
    assert files_containing(output / variant, PASSPHRASE) == [], files_containing(output / variant, PASSPHRASE)
    assert files_containing(output / variant, 'Signed in as carol'), 'the search itself finds text that is there'
    if variant == 'broken':
        assert '[bob]' in flows['F001']['error'] and 'answered 200' in flows['F001']['error'], flows['F001']['error']
        assert 'Actual value: 3' in flows['F003']['error'], flows['F003']['error']   # both saves were accepted
        assert 'Save your work' in flows['F004']['error'], flows['F004']['error']
        # Signed out, then the saved cookie is put back: the server still serves the note.
        assert 'Step 12' in flows['F005']['error'] and 'expected a redirect to /login' in flows['F005']['error'], flows['F005']['error']
        # dana removed erin's access (step 7 passed); erin's still-open session is served the note anyway.
        assert [s['status'] for s in flows['F006']['step_log'][:8]] == ['done'] * 7 + ['failed'], flows['F006']['step_log']
        assert 'Step 8' in flows['F006']['error'] and '[erin]' in flows['F006']['error'], flows['F006']['error']
        assert 'answered 200' in flows['F006']['error'], flows['F006']['error']
    else:
        # The last assertion of F004 follows a request made after the browser clock moved; the server's clock never did.
        assert any('browser clock only' in w for w in flows['F004'].get('warnings', [])), flows['F004']
        assert flows['F003']['together'][0]['order'] == ['alice', 'carol'], flows['F003']['together']
print('Verified: 5/5 seeded multi-user, permission and time defects detected; the control flow passes; all 6 pass after')
print('corrections, including access removed mid-journey being refused on the next request;')
print('the session-expiry journey is flagged "browser clock only"; the passphrase read from the environment is in no')
print('file of the run folder, traces included.')
print('Reports: ' + str(output))
