"""Run the env-recipe example end to end with ct-env and check what each command reports; no model or paid API.

Copies the example into a temporary Git repository, then: accounts init, prove, accounts check, a snapshot
saved before a change and restored after a reset, a 15-day clock move with the trial-expiry job, and the
broken variant where the job reads the host clock: the seam still reports the target, and the trial is not
expired. That last part is the documented limit: only a flow's outcome shows the code uses the clock.
"""
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import urllib.request

root = Path(__file__).resolve().parents[2]
example = Path(__file__).resolve().parent
script = root / 'scripts' / 'ct-env.py'
work = Path(tempfile.mkdtemp(prefix='clickthrough-env-recipe-')) / 'project'
shutil.copytree(example, work, ignore=shutil.ignore_patterns('verify_demo.py', 'data', '__pycache__'))
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
registry = (work / 'flows.yaml').read_text().replace('8765', str(port))
registry = re.sub(r'(?<=[\[ ])python3(?=,)', json.dumps(sys.executable), registry)
(work / '.clickthrough').mkdir()
(work / '.clickthrough/flows.yaml').write_text(registry)
(work / 'flows.yaml').unlink()
(work / '.gitignore').write_text('data/\n.clickthrough/runs/\nclickthrough-tests/stack/env.test\n__pycache__/\n')
git = ['git', '-C', str(work), '-c', 'user.name=demo', '-c', 'user.email=demo@example.com']
subprocess.run(git + ['init', '-q'], check=True)
subprocess.run(git + ['add', '-A'], check=True)
subprocess.run(git + ['commit', '-q', '-m', 'example'], check=True)
env = dict(os.environ, CT_TEST_CLOCK='1')


def ct(*args, expect=0):
    result = subprocess.run([sys.executable, str(script), '--project', str(work), *args], capture_output=True,
                            text=True, env=env, timeout=300)
    print(f'$ ct-env.py {" ".join(args)}  -> exit {result.returncode}')
    assert result.returncode == expect, result.stdout + result.stderr
    return result.stdout


def trial_expired():
    body = json.dumps({'email': env['CT_TRIAL_EMAIL'], 'password': env['CT_TRIAL_PASSWORD']}).encode()
    request = urllib.request.Request(f'http://127.0.0.1:{port}/login', data=body, headers={'Content-Type': 'application/json'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return json.loads(opener.open(request, timeout=5).read())['trial_expired']


def notes():
    con = sqlite3.connect(work / 'data/app.db')
    try:
        return [body for (body,) in con.execute('select body from notes order by id')]
    finally:
        con.close()


try:
    # Generated test values go into the git-ignored env.test; they are never printed.
    out = ct('accounts', 'init')
    values = dict(re.findall(r"^export (\w+)='([^']*)'$", (work / 'clickthrough-tests/stack/env.test').read_text(), re.M))
    assert len(values) == 6 and not any(v in out for v in values.values()), out
    env.update(values)

    out = ct('prove')
    proof = json.loads((work / '.clickthrough/runs/env/local-proof.json').read_text())
    assert proof['recipe_checks_passed'] and set(proof['properties'].values()) == {'yes'}, proof

    ct('up')
    ct('seed')
    assert 'P3: signs_in yes, wrong_password_refused yes' in ct('accounts', 'check')

    # A snapshot of the precondition, taken before the change, comes back after a reset.
    subprocess.run([sys.executable, 'clickthrough-tests/stack/dirty.py'], cwd=work, check=True)
    ct('snapshot', 'save', 'before-f001', '--before-flow', 'F001')
    ct('reset')
    assert 'changed by dirty.py' not in notes()
    ct('snapshot', 'restore', 'before-f001')
    assert 'changed by dirty.py' in notes()

    # Fixed: the job uses the product clock, so moving the seam 15 days expires the 14-day trial.
    ct('reset')
    assert ct('clock', 'advance', '15d').startswith('seam_reports_target: true')
    ct('job', 'expire-trials')
    assert trial_expired() is True
    ct('clock', 'real')

    # Broken: the job reads the host clock. The seam still reports the target; the trial does not expire.
    ct('reset')
    (work / 'jobs/expire_trials.py').write_text(
        'import os, sys\nfrom datetime import datetime, timezone\nsys.path.insert(0, os.getcwd())\nimport app\n'
        'print(app.expire_trials(app.connect(), datetime.now(timezone.utc)))\n')
    assert ct('clock', 'advance', '15d').startswith('seam_reports_target: true')
    ct('job', 'expire-trials')
    assert trial_expired() is False
    ct('clock', 'real')
finally:
    ct('down')
    shutil.rmtree(work.parent, ignore_errors=True)
print('env-recipe demo: prove, accounts, snapshot and clock all behaved as documented')
