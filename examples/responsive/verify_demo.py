"""Execute both responsive demo modes and verify observed outcomes; no model or paid API."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[2]
output = Path(tempfile.mkdtemp(prefix='clickthrough-responsive-'))
mode = os.environ.get('CT_DEMO_MODE', 'local')
image = os.environ.get('CT_DEMO_IMAGE')
SIZES = {'desktop': 1280, 'tablet': 820, 'phone': 390}
# F001 and F002 each run at three viewports; the planted defects only show on the phone, so the desktop and tablet runs
# pass in both variants. F003 is a control that documents a limit of `fits`: an old page with no width=device-width
# meta viewport is laid out 980 pixels wide on a phone and passes, although it is unreadable there.
expected = {'broken': {'F001@desktop': 'pass', 'F001@tablet': 'pass', 'F001@phone': 'fail',
                       'F002@desktop': 'pass', 'F002@tablet': 'pass', 'F002@phone': 'fail', 'F003@phone': 'pass'},
            'fixed': {'F001@desktop': 'pass', 'F001@tablet': 'pass', 'F001@phone': 'pass',
                      'F002@desktop': 'pass', 'F002@tablet': 'pass', 'F002@phone': 'pass', 'F003@phone': 'pass'}}


def fits_events(variant, flow_id):
    events = json.loads((output / variant / flow_id / 'events.json').read_text())
    return [(e['content_width'], e['viewport_width']) for e in events if e['kind'] == 'fits']


for variant, statuses in expected.items():
    command = [sys.executable, str(root / 'scripts/ct.py'), 'check', '--mode', mode,
               '--config', f'examples/responsive/{variant}.json', '--output', str(output / variant)]
    if image: command += ['--image', image]
    result = subprocess.run(command, cwd=root, timeout=300)
    summary = json.loads((output / variant / 'summary.json').read_text())
    assert result.returncode == (1 if 'fail' in statuses.values() else 0), summary
    flows = {f['id']: f for f in summary['flows']}
    assert {k: f['status'] for k, f in flows.items()} == statuses, summary
    for flow_id, flow in flows.items():   # each viewport is its own result, labelled with its journey and size
        journey, name = flow_id.split('@')
        assert (flow['journey'], flow['viewport']['name'], flow['viewport']['width']) == (journey, name, SIZES[name]), flow
        assert flow['viewport']['mobile'] == (name != 'desktop'), flow
    for name, width in SIZES.items():     # fits measured the document at the viewport's own width
        [(content, viewport)] = fits_events(variant, f'F001@{name}')
        assert viewport == width, (name, content, viewport)
        assert content <= viewport or (variant, name) == ('broken', 'phone'), (variant, name, content, viewport)
    [(content, viewport)] = fits_events(variant, 'F003@phone')
    assert viewport == 980 and content <= viewport, (content, viewport)   # laid out wide, then scaled down
    if variant == 'broken':
        error = flows['F001@phone']['error']
        assert 'fits: the page is' in error and 'the viewport is 390px wide' in error, error
        [(content, _)] = fits_events(variant, 'F001@phone')
        assert content > 720, content     # the toolbar's fixed minimum width
        error = flows['F002@phone']['error']
        assert '#save' in error and 'Step 3' in error, error   # the hidden Save button, before any click
print('Verified: the 2 seeded phone-only defects are detected (F001@phone scrolls sideways, F002@phone hides Save);')
print('desktop and tablet runs of the same journeys pass; the F003 limit control passes at a 980px layout width;')
print('all 7 results pass after corrections.')
print('Reports: ' + str(output))
