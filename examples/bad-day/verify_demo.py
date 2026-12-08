"""Execute both bad-day demo modes and verify observed outcomes; no model or paid API."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[2]
output = Path(tempfile.mkdtemp(prefix='clickthrough-bad-day-'))
mode = os.environ.get('CT_DEMO_MODE', 'local')
image = os.environ.get('CT_DEMO_IMAGE')
# F004 and F006 are controls: they pass in both variants. F004 shows that an expected fault error does not fail a
# flow; F006 operates the settings dialog from the keyboard alone.
expected = {'broken': {'F001': 'fail', 'F002': 'fail', 'F003': 'fail', 'F004': 'pass', 'F005': 'fail', 'F006': 'pass'},
            'fixed': {'F001': 'pass', 'F002': 'pass', 'F003': 'pass', 'F004': 'pass', 'F005': 'pass', 'F006': 'pass'}}
for variant, statuses in expected.items():
    command = [sys.executable, str(root / 'scripts/ct.py'), 'check', '--mode', mode,
               '--config', f'examples/bad-day/{variant}.json', '--output', str(output / variant)]
    if image: command += ['--image', image]
    result = subprocess.run(command, cwd=root, timeout=300)
    summary = json.loads((output / variant / 'summary.json').read_text())
    assert result.returncode == (1 if 'fail' in statuses.values() else 0), summary
    assert {f['id']: f['status'] for f in summary['flows']} == statuses, summary
    if variant == 'broken':
        errors = {f['id']: f.get('error', '') for f in summary['flows']}
        assert 'Actual value: 2' in errors['F001'], errors['F001']  # the duplicate record
        assert 'button-name' in errors['F002'] and 'label' in errors['F002'], errors['F002']
        assert 'Saving' in errors['F003'], errors['F003']
        assert 'Actual value: 2' in errors['F005'], errors['F005']  # both clicks of the double click were saved
print('Verified: 4/4 seeded bad-day defects detected; both control flows pass; all 6 pass after corrections.')
print('Reports: ' + str(output))
