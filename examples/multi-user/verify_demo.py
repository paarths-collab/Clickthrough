"""Execute both multi-user demo modes and verify observed outcomes; no model or paid API."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[2]
output = Path(tempfile.mkdtemp(prefix='clickthrough-multi-user-'))
mode = os.environ.get('CT_DEMO_MODE', 'local')
image = os.environ.get('CT_DEMO_IMAGE')
# F002 is a control: it passes in both variants.
expected = {'broken': {'F001': 'fail', 'F002': 'pass', 'F003': 'fail', 'F004': 'fail', 'F005': 'fail'},
            'fixed': {'F001': 'pass', 'F002': 'pass', 'F003': 'pass', 'F004': 'pass', 'F005': 'pass'}}
for variant, statuses in expected.items():
    command = [sys.executable, str(root / 'scripts/ct.py'), 'check', '--mode', mode,
               '--config', f'examples/multi-user/{variant}.json', '--output', str(output / variant)]
    if image: command += ['--image', image]
    result = subprocess.run(command, cwd=root, timeout=300)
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
    if variant == 'broken':
        assert '[bob]' in flows['F001']['error'] and 'answered 200' in flows['F001']['error'], flows['F001']['error']
        assert 'Actual value: 3' in flows['F003']['error'], flows['F003']['error']   # both saves were accepted
        assert 'Save your work' in flows['F004']['error'], flows['F004']['error']
        # Signed out, then the saved cookie is put back: the server still serves the note.
        assert 'Step 12' in flows['F005']['error'] and 'expected a redirect to /login' in flows['F005']['error'], flows['F005']['error']
    else:
        # The last assertion of F004 follows a request made after the browser clock moved; the server's clock never did.
        assert any('browser clock only' in w for w in flows['F004'].get('warnings', [])), flows['F004']
        assert flows['F003']['together'][0]['order'] == ['alice', 'carol'], flows['F003']['together']
print('Verified: 4/4 seeded multi-user and time defects detected; the control flow passes; all 5 pass after corrections;')
print('the session-expiry journey is flagged "browser clock only".')
print('Reports: ' + str(output))
