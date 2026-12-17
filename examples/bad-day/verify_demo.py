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
# F004, F006, F007 and F008 are controls: they pass in both variants. F004 shows that an expected fault error does not
# fail a flow; F006 operates the settings dialog from the keyboard alone; F007 injects one 503 and retries; F008 has
# the server refuse a double submit with an expected 409, removes one named cookie, and checks a page with an iframe.
# F009-F013 send invites whose email and CRM webhook go to a ct-double the app starts; the double records every request
# it receives in data/double-requests.jsonl, which is counted below independently of the browser assertions.
expected = {'broken': {'F001': 'fail', 'F002': 'fail', 'F003': 'fail', 'F004': 'pass', 'F005': 'fail', 'F006': 'pass',
                       'F007': 'pass', 'F008': 'pass', 'F009': 'fail', 'F010': 'fail', 'F011': 'fail', 'F012': 'fail',
                       'F013': 'fail'},
            'fixed': {f'F{n:03}': 'pass' for n in range(1, 14)}}


def outbound(variant):
    """{user: (emails sent to user@example.test, statuses of the CRM webhook calls for user)} as the double recorded them."""
    calls = {}
    for line in (output / variant / 'data/double-requests.jsonl').read_text().splitlines():
        request = json.loads(line)
        if request['path'] == '/emails':
            [address] = request['body']['to']
            user = address.split('@')[0]
            calls.setdefault(user, [0, []])[0] += 1
        elif request['path'].startswith('/hooks/crm/'):
            calls.setdefault(request['path'].rsplit('/', 1)[1], [0, []])[1].append(request['status'])
    return {user: (emails, statuses) for user, (emails, statuses) in calls.items()}


for variant, statuses in expected.items():
    command = [sys.executable, str(root / 'scripts/ct.py'), 'check', '--mode', mode,
               '--config', f'examples/bad-day/{variant}.json', '--output', str(output / variant)]
    if image: command += ['--image', image]
    result = subprocess.run(command, cwd=root, timeout=300)
    summary = json.loads((output / variant / 'summary.json').read_text())
    assert result.returncode == (1 if 'fail' in statuses.values() else 0), summary
    assert {f['id']: f['status'] for f in summary['flows']} == statuses, summary
    injected = next(f for f in summary['flows'] if f['id'] == 'F007')['faults'][0]
    assert (injected['action'], injected['status'], injected['hits']) == ('error_response', 503, 1), injected
    order = next(f for f in summary['flows'] if f['id'] == 'F008')
    events = json.loads((output / variant / 'F008/events.json').read_text())
    refused = [e for e in events if e['kind'] == 'http' and e.get('status') == 409]
    assert [e.get('expected_by') for e in refused] == ['submit_twice step 4'], refused   # one refusal, and expected
    [axe] = order['accessibility']
    assert (axe['failing'], axe['frames_not_checked']) == (0, 1), axe     # the help iframe is counted, not checked
    assert any('1 frame(s) on it were not checked' in w for w in order.get('warnings', [])), order
    if variant == 'broken':
        errors = {f['id']: f.get('error', '') for f in summary['flows']}
        assert 'Actual value: 2' in errors['F001'], errors['F001']  # the duplicate record
        assert 'button-name' in errors['F002'] and 'label' in errors['F002'], errors['F002']
        assert 'Saving' in errors['F003'], errors['F003']
        assert 'Actual value: 2' in errors['F005'], errors['F005']  # both clicks of the double click were saved
        assert 'Step 6:' in errors['F009'] and 'Actual value: 2' in errors['F009'], errors['F009']   # two invite emails
        assert 'Step 6:' in errors['F010'] and 'Actual value: 2' in errors['F010'], errors['F010']   # stored twice
        assert 'Step 6:' in errors['F011'] and '#retry-invite' in errors['F011'], errors['F011']   # no Retry offered
        assert 'Step 5:' in errors['F012'] and 'took too long' in errors['F012'], errors['F012']   # no client timeout
        assert 'Step 10:' in errors['F013'] and 'Actual value: 0' in errors['F013'], errors['F013']  # lost on restart
        sent = outbound(variant)
        assert sent['f9'] == (2, [200, 200]), sent        # the double click sent two emails and two webhooks
        assert sent['f10'] == (2, [429, 200]), sent       # the whole invite was retried after the 429
        assert sent['f13'] == (1, [200]), sent            # sent once, then lost from the app by the restart
    else:
        sent = outbound(variant)
        # Each invite: exactly one email and exactly one successful webhook; F010 also shows the refused first call.
        assert sent == {'f9': (1, [200]), 'f10': (1, [429, 200]), 'f11': (1, [200]), 'f12': (1, [200]),
                        'f13': (1, [200])}, sent
        timed_out = next(f for f in summary['flows'] if f['id'] == 'F012')['faults'][0]
        assert (timed_out['action'], timed_out['ms'], timed_out['hits']) == ('delay_request', 4000, 1), timed_out
print('Verified: 9/9 seeded bad-day defects detected; the 4 control flows pass; all 13 pass after corrections; '
      'the service double received one invite email and one successful webhook per invite.')
print('Reports: ' + str(output))
