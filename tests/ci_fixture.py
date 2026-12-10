"""A small installed project for tests that run the CI template or ct-run-all.py for real.

One stdlib-only flow (F1) whose test passes only when value.txt holds `correct`, a static
HTTP server as the stack, and seed and reset commands that leave marks in the Git-ignored
runs folder. Everything the gate needs for READY is in place except the receipt.
"""
import json
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import CATEGORIES, identity  # noqa: E402

MARK = "open('.clickthrough/runs/{}', 'a').write('x\\n')"


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def call(root, *args):
    return subprocess.run(list(args), cwd=root, text=True, capture_output=True)


def make_project(root, value, known_bug=False, registry_edit=None):
    """The installed pack plus a stdlib-only flow whose test passes only when value.txt is `correct`."""
    done = call(root, 'bash', str(ROOT / 'install.sh'), 'both', str(root))
    assert done.returncode == 0, done.stdout + done.stderr
    ct = root / '.clickthrough'
    # The template runs the installed copy; the installer must have placed it.
    assert (ct / 'bin/ct-run-all.py').is_file(), 'install.sh did not install ct-run-all.py'
    (root / 'clickthrough-tests').mkdir(exist_ok=True)
    (root / 'clickthrough-tests/F1.py').write_text(
        "import json, os\nfrom pathlib import Path\nvalue = Path('value.txt').read_text()\n"
        "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'saved value is correct', "
        "'observed': value, 'passed': value == 'correct', 'case_ids': ['S1-C1', 'G1-C1']}]))\n")
    (root / 'value.txt').write_text(value)
    port = free_port()
    registry ={'version': 2, 'product': {'purpose': 'Read a saved value', 'intent_sources': ['value.txt']},
                # A stdlib static server on a free loopback port. seed and reset leave marks in the
                # Git-ignored runs folder, so they prove the template's seed and reset branches ran.
                'run': {'boot': [sys.executable, '-m', 'http.server', str(port), '--bind', '127.0.0.1'],
                        'base_url': 'http://127.0.0.1:%d' % port,
                        'seed': [sys.executable, '-c', MARK.format('seeded')],
                        'reset': [sys.executable, '-c', MARK.format('resets')]},
                'personas': [{'id': 'P1'}],
                'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                'surfaces': [{'id': 'S1', 'type': 'cli', 'source': 'both', 'location': 'read-value',
                              'cases': '.clickthrough/cases/S1.yaml'}],
                'goals': [{'id': 'G1', 'cases': '.clickthrough/cases/G1.yaml'}],
                'flows': [{'id': 'F1', 'goal': 'G1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal',
                           'status': 'untested', 'start': 'shell', 'surfaces': ['S1'],
                           'steps': [{'do': 'read saved value', 'see': 'correct'}],
                           'test_file': 'clickthrough-tests/F1.py'}]}
    (ct / 'cases').mkdir()
    for eid in ('S1', 'G1'):
        (ct / 'cases' / (eid + '.yaml')).write_text(yaml.safe_dump({'id': eid, 'cases': [
            {'id': eid + '-C1', 'flow': 'F1', 'expectation': 'saved value is correct', 'source': 'value.txt'}]}))
    (ct / 'coverage.yaml').write_text(yaml.safe_dump({'checks': [
        {'id': c, 'category': c, 'status': 'not_applicable', 'reason': 'fixture only tests a local read'}
        for c in CATEGORIES]}))
    source = identity(root)
    registry['inventory_review'] = {**source, 'reviewer': 'fixture reviewer', 'notes': 'one CLI command, all inputs reviewed'}
    (ct / 'inventory.json').write_text(json.dumps({**source, 'items': [
        {'kind': 'cli', 'what': 'read-value', 'where': 'clickthrough-tests/F1.py:1'}]}))
    if known_bug:
        # The checker calls a failing flow NOT READY only when it is classified and names a registered bug.
        registry['flows'][0].update({'failure_class': 'SOFTWARE_BUG', 'bug': 'B001', 'finding': 'saved value is wrong'})
        (root / '.clickthrough/proof/B001').mkdir(parents=True)
        (root / '.clickthrough/proof/B001/F1.txt').write_text('value.txt held "broken"\n')
        (ct / 'bugs.yaml').write_text(yaml.safe_dump({'version': 1, 'bugs': [{
            'id': 'B001', 'title': 'The saved value is wrong', 'severity': 'high', 'kind': 'software',
            'how_known': 'ran', 'status': 'open', 'flows': ['F1'], 'proof': ['.clickthrough/proof/B001/F1.txt']}]}))
    if registry_edit:
        registry_edit(registry)   # before the approvals, which pin the plan
    (ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
    for what in (['cases', '--all'], ['plan']):
        out = call(root, sys.executable, str(ROOT / 'scripts/ct-approve.py'), *what, '--by', 'fixture approver')
        assert out.returncode == 0, out.stdout + out.stderr
    # A fresh checkout has no receipts and no runs folder: it is Git-ignored, and
    # Git never stores an empty folder. The installer and the approvals create it here.
    shutil.rmtree(ct / 'runs')


def record_deployed_pass(root, target='staging'):
    """Declare `target` and record a passing receipt for F1 against it with ct.py run.

    The checker then says CANNOT TELL, or a qualified READY with --accept-deployed-target."""
    registry = yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())
    registry['targets'].append({'name': target, 'data': 'writable-test', 'confirmed_by': 'fixture'})
    (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
    out = call(root, sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(root), '--mode', 'recheck',
               '--harness', 'fixture')
    assert out.returncode == 0, out.stdout + out.stderr
    run_id = Path(out.stdout.strip().splitlines()[-1]).name
    out = call(root, sys.executable, str(ROOT / 'scripts/ct.py'), '--project', str(root), 'run', '--flow', 'F1',
               '--run-id', run_id, '--target', target, '--environment', 'fixture ' + target, '--update', '--',
               sys.executable, 'clickthrough-tests/F1.py')
    assert out.returncode == 0, out.stdout + out.stderr


def record_local_pass(root):
    """Record a passing receipt for F1 with ct.py run on the local target; return the run id."""
    out = call(root, sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(root), '--mode', 'recheck',
               '--harness', 'fixture')
    assert out.returncode == 0, out.stdout + out.stderr
    run_id = Path(out.stdout.strip().splitlines()[-1]).name
    out = call(root, sys.executable, str(ROOT / 'scripts/ct.py'), '--project', str(root), 'run', '--flow', 'F1',
               '--run-id', run_id, '--target', 'local', '--environment', 'fixture local', '--update',
               '--', sys.executable, 'clickthrough-tests/F1.py')
    assert out.returncode == 0, out.stdout + out.stderr
    return run_id


def record_suite_command_pass(root):
    """Record a passing receipt for F1 with ct.py run --suite-command: the command runs the test through a
    suite file that does not name it. The checker then says CANNOT TELL, or a qualified READY with
    --accept-suite-command."""
    (root / 'clickthrough-tests/suite.py').write_text(
        "import runpy\nrunpy.run_path('clickthrough-tests/F1.py', run_name='__main__')\n")
    out = call(root, sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(root), '--mode', 'recheck',
               '--harness', 'fixture')
    assert out.returncode == 0, out.stdout + out.stderr
    run_id = Path(out.stdout.strip().splitlines()[-1]).name
    out = call(root, sys.executable, str(ROOT / 'scripts/ct.py'), '--project', str(root), 'run', '--flow', 'F1',
               '--run-id', run_id, '--target', 'local', '--environment', 'fixture local', '--suite-command', '--update',
               '--', sys.executable, 'clickthrough-tests/suite.py')
    assert out.returncode == 0, out.stdout + out.stderr
