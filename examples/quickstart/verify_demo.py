"""Execute both demo modes and verify observed outcomes; no model or paid API."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[2]
output = Path(tempfile.mkdtemp(prefix='clickthrough-demo-'))
mode = os.environ.get('CT_DEMO_MODE', 'local')
for variant, expected in [('broken', 'fail'), ('fixed', 'pass')]:
    command = [sys.executable, str(root / 'scripts/ct.py'), 'check', '--mode', mode,
               '--config', f'examples/quickstart/{variant}.json', '--output', str(output / variant)]
    if variant == 'fixed': command += ['--compare', str(output / 'broken/summary.json')]
    result = subprocess.run(command, cwd=root, timeout=180)
    summary = json.loads((output / variant / 'summary.json').read_text())
    assert result.returncode == (1 if expected == 'fail' else 0), summary
    assert len(summary['flows']) == 3, summary
    assert all(f['status'] == expected for f in summary['flows']), summary
print('Verified: 3/3 seeded failures detected; same 3/3 checks pass after corrections.')
print('Reports: ' + str(output))
