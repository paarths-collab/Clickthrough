#!/usr/bin/env python3
"""Local Clickthrough runner: doctor, status, resume, recheck, run, record, note and export.

Commands execute only when explicitly supplied to `run -- ...`. `record` writes
a receipt for a walk an agent did with its own tools; it executes nothing.
"""
import os
import sys


def _no_bytecode_in_project(argv):
    """Keep this process from writing compiled bytecode into the project. An inherited PYTHONPYCACHEPREFIX (or
    -X pycache_prefix) that resolves inside the project would make every import below, and any later one, write a
    .pyc file there: the product fingerprint changes under the run, which then aborts as stale. Then nothing is
    written (sys.dont_write_bytecode) and the variable is taken out of the environment programs started from here
    inherit (a test still gets the run's own folder). Runs before any other import; `--project` is read as main does."""
    prefix = sys.pycache_prefix
    if not prefix:
        return False
    project = '.'
    for index, arg in enumerate(argv):
        if arg == '--project' and index + 1 < len(argv):
            project = argv[index + 1]
        elif arg.startswith('--project='):
            project = arg.split('=', 1)[1]
        elif arg == '--':  # the test command follows
            break
    project, prefix = os.path.realpath(project), os.path.realpath(prefix)
    if os.path.commonpath([project, prefix]) != project:
        return False
    sys.dont_write_bytecode = True
    os.environ.pop('PYTHONPYCACHEPREFIX', None)
    return True


_no_bytecode_in_project(sys.argv[1:])
import argparse
import atexit
import contextlib
import signal
from datetime import datetime, timezone
import json
import re
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import uuid
try:
    import yaml
except ImportError:  # doctor and --help must still run, to say that PyYAML is missing
    yaml = None
try:
    from ct_core import (atomic_json, digest, identity, flow_digest, local_file, redact, SECRET_TEXT, ARTIFACT_TYPES,
                         EXECUTED, evidence_errors, read_registry, run_guard, assertion_problem, hash_artifacts, run_inputs, result_fields,
                         registry_lock, interrupts_held, unblock_interrupts, stop_process_group, stop_group_gracefully, owner_env, stop_owned, save_result_in_place, support_digest, NOT_CHECKED,
                         clear_bytecode_caches, command_binding, binding_change, command_names_file, interpreter_word, content_digest, code_loading_env, test_imports, imports_text_problem, registry_shape_problem, BINDING_DOC, ENV_UNBOUND, target_url, TRACE_RULES, trace_rules_problem, run_trace_rules,
                         explore_problem)
    CORE_ERROR = None
except (ImportError, SyntaxError) as exc:  # a damaged install: doctor reports it instead of a traceback
    CORE_ERROR = exc
try:
    import ct_probe
except ImportError:  # an install that predates outcome probes copied no ct_probe.py
    ct_probe = None
try:
    import ct_isolate
except ImportError:  # an install that predates isolation copied no ct_isolate.py
    ct_isolate = None
try:
    import ct_compare
except ImportError:  # an install that predates assertion comparison copied no ct_compare.py
    ct_compare = None

HERE = Path(__file__).resolve().parent
QUICK = ('init', 'check', 'verify')
# Install commands name this interpreter: `python3` on PATH can be another one than the one running ct.py.
PYTHON = shlex.quote(sys.executable or 'python3')


def externally_managed():
    """True when this Python refuses `pip install` (PEP 668: a Homebrew or Linux distribution Python) and is not a
    virtual environment, so an install command must make one first."""
    if sys.prefix != sys.base_prefix:
        return False
    try:
        import sysconfig
        return os.path.isfile(os.path.join(sysconfig.get_path('stdlib'), 'EXTERNALLY-MANAGED'))
    except Exception:  # an unusual layout: assume pip works, as before
        return False


MANAGED = externally_managed()
VENV_PYTHON = '~/.venvs/clickthrough/bin/python'
MANAGED_NOTE = (' This Python is managed by the system and refuses pip install (PEP 668), so the fix makes a virtual '
                'environment in ~/.venvs/clickthrough: use ' + VENV_PYTHON + ' wherever the guide writes python3.')


def pip_fix(packages):
    """The command that installs `packages` into a Python that runs Clickthrough."""
    if MANAGED:
        return f'{PYTHON} -m venv ~/.venvs/clickthrough && {VENV_PYTHON} -m pip install {packages}'
    return f'{PYTHON} -m pip install {packages}'


PYYAML_FIX = pip_fix("'PyYAML>=6,<7'") + (f' && {VENV_PYTHON} .clickthrough/bin/ct.py doctor' if MANAGED else '')
INSTALL_FIX = ('git clone --depth 1 https://github.com/paarths-collab/Clickthrough.git /tmp/clickthrough '
               '&& bash /tmp/clickthrough/install.sh both .')
# Every line install.sh adds to .gitignore: run logs, proof and complaints can hold private data, the
# backups and lock are install state, .results/ holds saved sign-in state and stack/env.test holds local
# test values. tests/test_ct_doctor.py fails when this list and install.sh's list differ.
IGNORE_LINES = ('.clickthrough/runs/', '.clickthrough/proof/', '.clickthrough/complaints/', '.clickthrough-backups/',
                '.ct-install.lock', 'clickthrough-tests/.results/', 'clickthrough-tests/stack/env.test')
BROWSER_PIN = '1.58.0'  # the Playwright version of ct_quick's default image tag
EPILOG = """browser quick check (its own options: ct.py check --help):
  init      write a starter clickthrough.json
  check     run the journeys in clickthrough.json in a real browser
  verify    recheck the hashes of a quick-check result folder
--project works with these too: ct.py --project DIR check runs in DIR.

Every other tool (ct-check.py, ct-inventory.py, ct-summary.py, ...) is listed
in the tool table of .clickthrough/guide.md. Start with: ct.py doctor
"""


def environment_of(root, folder):
    """The project-relative folder of the installed Python environment (one holding conda-meta/ or pyvenv.cfg) that
    holds the project-relative `folder`, or None."""
    parts = Path(folder).parts
    for depth in range(1, len(parts)):
        here = Path(root, *parts[:depth])
        if (here / 'conda-meta').is_dir() or (here / 'pyvenv.cfg').is_file():
            return '/'.join(parts[:depth])
    return None


def check(root):
    result = subprocess.run([sys.executable, str(HERE / 'ct-check.py'), '--file',
                             str(root / '.clickthrough/flows.yaml'), '--json'], capture_output=True, text=True)
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise ValueError(result.stderr.strip() or result.stdout.strip() or 'checker returned no result')


def ignored(root, line):
    """Whether git ignores this path, by the installer's line or any other rule.

    git is asked first, so a later negation rule (!path) that un-ignores the path counts as not
    ignored. A line ending in / is a folder, so git is asked about a file inside it; any other line
    is a single file (stack/env.test, the install lock) and git is asked about that path itself.
    Only when git cannot answer (no git, or not a repository) does the installer's own line in
    .gitignore count."""
    probe_path = line + 'probe' if line.endswith('/') else line
    try:
        probe = subprocess.run(['git', '-C', str(root), 'check-ignore', '-q', probe_path],
                               capture_output=True, timeout=10)
        if probe.returncode in (0, 1):
            return probe.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        pass
    path = root / '.gitignore'
    return path.is_file() and line in path.read_text(errors='replace').splitlines()


def browser_cache():
    """Where Playwright keeps downloaded browsers (its documented defaults)."""
    custom = os.environ.get('PLAYWRIGHT_BROWSERS_PATH')
    if custom and custom != '0':
        return Path(custom)
    if sys.platform == 'darwin':
        return Path.home() / 'Library/Caches/ms-playwright'
    if sys.platform == 'win32':
        return Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'ms-playwright'
    return Path.home() / '.cache/ms-playwright'


def doctor(root):
    """First-run check. Returns (report, exit code): 1 when a required check fails.

    Uses nothing outside the standard library until a check needs it, so it
    still reports when PyYAML, ct_core.py or the whole install is missing."""
    checks = []

    def add(name, ok, detail, fix='', required=True):
        checks.append({'id': name, 'ok': bool(ok), 'required': required, 'detail': detail, 'fix': '' if ok else fix})

    version = '.'.join(str(part) for part in tuple(sys.version_info)[:3])
    add('python', tuple(sys.version_info)[:2] >= (3, 11), f'Python {version} ({sys.executable})',
        'Clickthrough needs Python 3.11 or newer: install it, then run this command with that python3')
    add('pyyaml', yaml is not None, f'PyYAML {yaml.__version__}' if yaml else 'PyYAML is not installed in this Python.' + (MANAGED_NOTE if MANAGED else ''),
        PYYAML_FIX)
    ct = root / '.clickthrough'
    rules = [name for name in ('CLAUDE.md', 'AGENTS.md')
             if (root / name).is_file() and '<!-- clickthrough:start -->' in (root / name).read_text(errors='replace')]
    absent = [p for p in ('.clickthrough/bin/ct-check.py', '.clickthrough/bin/ct_core.py', '.clickthrough/guide.md')
              if not (root / p).is_file()]
    if not rules:
        absent.append('the Clickthrough rules block in CLAUDE.md or AGENTS.md')
    if CORE_ERROR and not absent:
        absent.append(f'a ct_core.py this Python can load ({CORE_ERROR})')
    add('install', not absent, 'missing: ' + ', '.join(absent) if absent else 'tools, guide and rules block (' + ', '.join(rules) + ')',
        'Install Clickthrough into this project, from its root: ' + INSTALL_FIX)
    unignored = [line for line in IGNORE_LINES if not ignored(root, line)]
    add('gitignore', not unignored, 'not ignored by git: ' + ', '.join(unignored) if unignored
        else 'every path the installer ignores is ignored',
        # The empty first line keeps a last rule without a newline (such as .env) on its own line.
        "printf '%s\\n' '' " + ' '.join(unignored) + ' >> .gitignore')
    registry = ct / 'flows.yaml'
    if not registry.is_file():
        add('registry', False, 'no .clickthrough/flows.yaml', 'Install Clickthrough (it creates the registry): ' + INSTALL_FIX)
    elif yaml is None:
        add('registry', False, 'cannot read .clickthrough/flows.yaml without PyYAML', PYYAML_FIX)
    else:
        try:
            data = yaml.safe_load(registry.read_text())
            problem = None if isinstance(data, dict) and isinstance(data.get('flows'), list) else 'it must be an object with a flows list'
        except (yaml.YAMLError, OSError, ValueError) as exc:
            problem = ' '.join(str(exc).split())
        add('registry', not problem, f'.clickthrough/flows.yaml does not parse: {problem}' if problem
            else f'.clickthrough/flows.yaml parses ({len(data["flows"])} flow(s))',
            'Correct the YAML at the place named, then: python3 .clickthrough/bin/ct-check.py --stage discover')
    # Stages of the audit: reported, never a failure. A fresh install has not reached them.
    add('inventory', (ct / 'inventory.json').is_file(), '.clickthrough/inventory.json ' +
        ('exists' if (ct / 'inventory.json').is_file() else 'is not generated yet (discovery does it)'),
        'python3 .clickthrough/bin/ct-inventory.py --json --out .clickthrough/inventory.json', required=False)
    add('coverage', (ct / 'coverage.yaml').is_file(), '.clickthrough/coverage.yaml ' +
        ('exists' if (ct / 'coverage.yaml').is_file() else 'is missing'),
        'Reinstall to restore the template, then fill it in: ' + INSTALL_FIX, required=False)
    # The browser quick check (ct.py check) is optional; the audit runs without it.
    browser_fix = (f'{pip_fix("playwright==" + BROWSER_PIN)} && {VENV_PYTHON if MANAGED else PYTHON} -m playwright '
                   'install chromium')
    try:
        from importlib import metadata
        found = metadata.version('playwright')
    except Exception:  # not installed, or its metadata is unreadable
        found = None
    add('playwright', found == BROWSER_PIN, f'Playwright {found}' + ('' if found == BROWSER_PIN else f'; the quick check is pinned to {BROWSER_PIN}')
        if found else 'Playwright is not installed in this Python (only ct.py check --mode local needs it)', browser_fix, required=False)
    cache = browser_cache()
    builds = sorted(p.name for p in cache.glob('chromium*') if p.is_dir()) if cache.is_dir() else []
    add('chromium', builds, 'downloaded browser builds: ' + ', '.join(builds) + ' (not launched, and not matched to the Playwright version)'
        if builds else f'no Chromium build in {cache}', PYTHON + ' -m playwright install chromium', required=False)
    image = 'clickthrough-browser:' + BROWSER_PIN
    image_fix = (f'From a Clickthrough clone: docker build -f sandbox/Dockerfile -t {image} . '
                 '(or run ct.py check --mode local, for trusted code only)')
    try:
        inspected = subprocess.run(['docker', 'image', 'inspect', image], capture_output=True, timeout=20)
        add('docker', inspected.returncode == 0, f'image {image} is built' if inspected.returncode == 0
            else f'image {image} is not built, or Docker is not running', image_fix, required=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        add('docker', False, 'Docker did not answer in 20 seconds' if isinstance(exc, subprocess.TimeoutExpired)
            else 'Docker is not installed or not on PATH', 'Start Docker, then: ' + image_fix, required=False)
    config = root / 'clickthrough.json'
    if not config.is_file():
        add('clickthrough.json', False, 'no clickthrough.json (only the browser quick check needs one)',
            'python3 .clickthrough/bin/ct.py init', required=False)
    else:
        try:
            from ct_quick import read_config
            read_config(config)
            add('clickthrough.json', True, 'clickthrough.json is valid', required=False)
        except Exception as exc:  # any reason it cannot be read is the finding
            add('clickthrough.json', False, 'clickthrough.json is not usable: ' + ' '.join(str(exc).split()),
                'Correct clickthrough.json (docs/quickstart.md lists the fields)', required=False)
    # The MCP server's opt-in groups (.clickthrough/mcp.yaml, docs/one-mcp.md): checked only when that file exists.
    try:
        from ct_mcp_extra import doctor_checks
        checks.extend(doctor_checks(root))
    except ImportError:  # an install that predates the prove and explore tools
        pass
    failing = [c for c in checks if c['required'] and not c['ok']]
    stage = next((c for c in checks if c['id'] in ('inventory', 'coverage') and not c['ok']), None)
    if failing:
        next_action = failing[0]['fix']
    elif stage:
        next_action = 'Setup is complete. Next stage, ' + stage['id'] + ': ' + stage['fix']
    else:
        next_action = 'Run status: python3 .clickthrough/bin/ct.py status'
    report = {'python': version, 'pyyaml': yaml.__version__ if yaml else None,
              'missing': [p for p in ('.clickthrough/flows.yaml', '.clickthrough/coverage.yaml') if not (root / p).is_file()],
              'checks': checks, 'next_action': next_action}
    return report, 1 if failing else 0


def quick_call(argv):
    """(project, arguments) when argv is a quick-check command, else None.

    ct_quick works in the current folder, so `--project DIR` (before or after
    init, check or verify) is taken out here and becomes that folder."""
    project, rest, index = None, [], 0
    while index < len(argv):
        arg = argv[index]
        if arg == '--project' and index + 1 < len(argv):
            project, index = argv[index + 1], index + 2
        elif arg.startswith('--project='):
            project, index = arg.split('=', 1)[1], index + 1
        else:
            rest.append(arg)
            index += 1
    if not rest or rest[0] not in QUICK:
        return None
    return project, (rest if project is not None else argv)


DEPLOYED_HELP = ('staging or production only: the revision the deployed target is said to run (a commit or release); '
                 'recorded in the receipt as stated and never verified')


def preflight(root, registry, args):
    """Refusals for run and record that can name the next step. Nothing has run yet."""
    if getattr(args, 'deployed_revision', None) is not None and (args.target == 'local' or not args.deployed_revision.strip()):
        raise ValueError('--deployed-revision names what a staging or production target runs; a local run is this '
                         'checkout, whose content the receipt already records' if args.target == 'local'
                         else '--deployed-revision needs a value')
    flows = [f for f in registry['flows'] if isinstance(f, dict)]
    flow = next((f for f in flows if f.get('id') == args.flow), None)
    if flow is None:
        known = ', '.join(str(f.get('id')) for f in flows[:20]) or 'none yet'
        raise ValueError(f'flow {args.flow} is not in .clickthrough/flows.yaml (registered: {known}); '
                         'correct --flow or add the flow there first')
    target = next((t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == args.target), None)
    if not target or not target.get('confirmed_by') or not target.get('data'):
        raise ValueError(f'target {args.target} is not declared with data and confirmed_by under targets: in '
                         '.clickthrough/flows.yaml; add it once someone has checked where its data lives '
                         '(.clickthrough/templates/runner.md, "Execute one flow")')
    declared = flow.get('target')
    if declared is not None and declared != args.target:
        # The receipt would say the flow passed somewhere it was never meant to be judged.
        where = ('it is checked by reading code, so it gets no receipt' if declared == 'code'
                 else f'run it with --target {declared}')
        raise ValueError(f'flow {args.flow} is declared for target {declared} in .clickthrough/flows.yaml, not {args.target}; '
                         f'nothing was run and no receipt was written. Either {where}, or, if it is meant to be '
                         f'tested on {args.target}, change its target: there first')
    # Exploration by the MCP explore tools (docs/one-mcp.md) is never evidence, whatever file it left.
    for path in [*getattr(args, 'artifact', []), *([args.observations] if getattr(args, 'observations', None) else [])]:
        if explore_problem(root, path):
            raise ValueError(explore_problem(root, path) + '; nothing was run or recorded')
    if not (root / '.clickthrough/runs' / args.run_id / 'run.json').is_file():
        raise ValueError(f'no run named {args.run_id} (.clickthrough/runs/{args.run_id}/run.json is missing): start one with '
                         'python3 .clickthrough/bin/ct-new-run.py --mode continue and pass the folder name it prints as '
                         '--run-id')
    return flow


def main():
    quick = quick_call(sys.argv[1:])
    if quick:
        from ct_quick import main as quick_main
        if quick[0] is not None:
            os.chdir(quick[0])
        return quick_main(quick[1])
    parser = argparse.ArgumentParser(description=__doc__, epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project', default='.', help='project root (default: the current folder); also accepted after any command')
    subs = parser.add_subparsers(dest='action', required=True)
    subs.add_parser('doctor', help='first-run check: Python, PyYAML, the install, .gitignore, the registry, browser prerequisites')
    for name in ('status', 'resume', 'recheck'):
        sub = subs.add_parser(name)
        sub.add_argument('--compare', help='previous summary JSON for status changes')
        sub.add_argument('--save', help='project-relative private summary path under .clickthrough/runs/')
    run = subs.add_parser('run')
    run.add_argument('--flow', required=True)
    run.add_argument('--run-id', required=True)
    run.add_argument('--target', required=True, choices=('local', 'staging', 'production'))
    run.add_argument('--environment', required=True, help='non-secret environment/version description')
    run.add_argument('--deployed-revision', help=DEPLOYED_HELP)
    run.add_argument('--timeout', type=float, default=300)
    run.add_argument('--artifact', action='append', default=[], help='additional project-relative evidence file')
    run.add_argument('--update', action='store_true', help='update the flow; failures still require triage and a bug')
    run.add_argument('--expect-flow-sha256', help='refuse unless the flow still has this definition digest '
                     '(ct-parallel passes the digest of the flow it built the command from)')
    run.add_argument('--suite-command', action='store_true',
                     help='the command runs the flow\'s test without naming its test_file (one suite command for all '
                     'flows); recorded in the receipt and stated in the READY verdict')
    run.add_argument('command', nargs=argparse.REMAINDER)
    record = subs.add_parser('record', help='receipt for a walk an agent did with its own browser or computer tools')
    record.add_argument('--flow', required=True)
    record.add_argument('--run-id', required=True)
    record.add_argument('--target', required=True, choices=('local', 'staging', 'production'))
    record.add_argument('--environment', required=True, help='non-secret environment/version description')
    record.add_argument('--deployed-revision', help=DEPLOYED_HELP)
    record.add_argument('--observations', required=True, help='project-relative JSON: tool, steps and assertions')
    record.add_argument('--artifact', action='append', default=[], help='project-relative capture (screenshot, video, trace, HAR)')
    record.add_argument('--update', action='store_true', help='update the flow; failures still require triage and a bug')
    note = subs.add_parser('note', help='add a note to the timeline of a run: a browser check result folder or a run')
    note.add_argument('--run', required=True, help='a result folder of ct.py check under .clickthrough/runs/ (it holds '
                      'summary.json), or a run ID / folder from ct-new-run.py (it holds run.json)')
    note.add_argument('--flow', help='the journey (flow ID) the note is about; omit for a note on the whole run')
    note.add_argument('--step', type=int, help='the step of that journey the note is about (1 is the first)')
    note.add_argument('--author', choices=('user', 'agent'), default='user', help='who writes the note (default: user)')
    note.add_argument('text', nargs='+', help='the note; credentials in it are redacted before it is stored')
    export = subs.add_parser('export')
    export.add_argument('source', nargs='?', help='project-relative .json, .jsonl, .txt, .log or .md file; captures and report pages are refused')
    export.add_argument('--from-browser-run', metavar='DIR', help='instead of a file: the result folder of ct.py check; writes a '
                        'Markdown summary of its summary.json without capture names, entered text or local paths')
    export.add_argument('--out', required=True, help='project-relative destination; never overwrites input')
    export.add_argument('--size', choices=tuple(REPORT_SIZES), default='standard',
                        help='with --from-browser-run: how much of the run the report holds (full, standard, compact, '
                        'minimal); docs/capture-timeline.md')
    export.add_argument('--redact-key', action='append', default=[])
    export.add_argument('--redact-pattern', action='append', default=[])
    for sub in subs.choices.values():
        # Accepted after the command too (before `--` for run); left unset there, the top-level value stands.
        sub.add_argument('--project', default=argparse.SUPPRESS, help='project root, as before the command')
    args = parser.parse_args()
    root = Path(args.project).resolve()
    if args.action == 'doctor':
        report, code = doctor(root)
        print(json.dumps(report, indent=2))
        return code
    if yaml is None:
        print('Clickthrough: PyYAML is missing: ' + PYYAML_FIX, file=sys.stderr)
        return 2
    if CORE_ERROR:
        print(f'Clickthrough: ct_core.py could not be loaded ({CORE_ERROR}); run ct.py doctor', file=sys.stderr)
        return 2
    if args.action == 'note':
        return add_note(root, args)
    if args.action != 'export' and not (root / '.clickthrough/flows.yaml').is_file():
        print(f'Clickthrough: no .clickthrough/flows.yaml in {root}: install Clickthrough there (bash install.sh both {root}, '
              'from a Clickthrough clone) or pass --project with the folder that has it. ct.py doctor checks the setup.',
              file=sys.stderr)
        return 2
    if args.action in ('status', 'resume', 'recheck'):
        summary = check(root)
        registry = read_registry(root)
        if registry_shape_problem(registry):
            raise ValueError(registry_shape_problem(registry))
        # A pass is only as good as its receipt. Use the gate's own validity test, and
        # its probe verdict, so a stale, missing, altered or unprobed pass is listed to rerun.
        current, support = identity(root), support_digest(root, registry)
        problems, untrusted = {}, {}
        for f in registry['flows']:
            if f.get('status') in ('pass', 'fail'):
                found = evidence_errors(root, f, current, registry, support)
                if found:
                    problems[f['id']] = found
                    if f.get('status') == 'pass':
                        untrusted[f['id']] = list(found)
        for fid, reason in (summary.get('probes_not_verified') or {}).items():
            if any(f.get('id') == fid and f.get('status') == 'pass' for f in registry['flows']):
                untrusted.setdefault(fid, []).append(f'probes not verified: {reason}')
        summary['untrusted_passes'] = untrusted
        summary['stale_flows'] = [f['id'] for f in registry['flows'] if f['id'] in problems and f.get('status') == 'pass']
        summary['evidence_problems'] = problems
        summary['next_flows'] = [f['id'] for f in registry['flows'] if f.get('status') != 'pass' or f['id'] in untrusted]
        if args.action == 'recheck':
            summary['reused_receipts'] = [f['id'] for f in registry['flows'] if f.get('status') == 'pass' and f['id'] not in untrusted]
        if untrusted:
            summary['next_action'] = (f'Rerun next_flows: {len(untrusted)} flow(s) marked pass have a stale, missing or '
                                      'unverified receipt, then require-ready')
        elif args.action == 'resume' and summary.get('errors'):
            summary['next_action'] = 'Resolve validation/stale evidence errors before trusting prior passes'
        else:
            summary['next_action'] = 'Execute next_flows, then require-ready' if summary['next_flows'] else 'Review verdict and unresolved checks'
        # The receipt each flow points to, so a later --compare can say what its run observed differently.
        receipts = {f['id']: (f.get('last_run') or {}).get('result') for f in registry['flows']
                    if isinstance(f.get('last_run'), dict)}
        for f in summary.get('flows', []):
            if isinstance(receipts.get(f.get('id')), str):
                f['receipt'] = receipts[f['id']]
        if args.compare:
            previous = json.loads(local_file(root, args.compare).read_text())
            before = {f['id']: f['status'] for f in previous.get('flows', [])}
            summary['changes'] = [{'id': f['id'], 'before': before.get(f['id'], 'not_catalogued'), 'after': f['status']}
                                  for f in summary.get('flows', []) if before.get(f['id']) != f['status']]
            summary['removed_flows'] = sorted(set(before) - {f['id'] for f in summary.get('flows', [])})
            summary['assertion_changes'], summary['assertions_not_compared'] = compare_assertions(root, previous, summary)
        if args.save:
            path = safe_output(root, args.save)
            if not path.is_relative_to(root / '.clickthrough/runs'):
                raise ValueError('save summaries under .clickthrough/runs/')
            atomic_json(path, summary)
        print(json.dumps(summary, indent=2))
        return 0
    if args.action == 'record':
        from ct_record import record
        registry = read_registry(root)
        if registry_shape_problem(registry):
            raise ValueError(registry_shape_problem(registry))
        preflight(root, registry, args)
        return record(root, args)
    if args.action == 'export':
        if bool(args.source) == bool(args.from_browser_run):
            raise ValueError('export takes one source: a text file, or --from-browser-run DIR for a quick-check result folder')
        if args.from_browser_run:
            return export_browser_run(root, args)
        source = local_file(root, args.source)
        if source.suffix.lower() not in ('.json', '.jsonl', '.txt', '.log', '.md'):
            kind = source.suffix.lower() or 'a file without an extension'
            raise ValueError(f'export copies only .json, .jsonl, .txt, .log and .md files; {kind} stays private because '
                             'screenshots, recordings, traces and report pages show or link to private captures. To share a '
                             'quick-check result use ct.py export --from-browser-run DIR --out FILE.md; for the audit, ct-summary.py')
        destination = safe_output(root, args.out)
        if source == destination or destination.exists():
            raise ValueError('export destination must be a new file')
        original = source.read_text(encoding='utf-8')
        keys = tuple(k.lower() for k in args.redact_key)
        if source.suffix == '.json':
            output = json.dumps(redact(json.loads(original), keys, args.redact_pattern), indent=2)
        elif source.suffix == '.jsonl':
            output = '\n'.join(json.dumps(redact(json.loads(line), keys, args.redact_pattern)) for line in original.splitlines() if line.strip())
        else:
            output = redact(original, keys, args.redact_pattern)
        if SECRET_TEXT.search(output):
            raise ValueError('secret signature remains after redaction')
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open('x', encoding='utf-8') as stream:
            stream.write(output + '\n')
        print(json.dumps({'export': args.out, 'sha256': digest(destination),
                          'review_required': 'Inspect for personal data and unrecognized secrets before sharing. Binary originals remain private.'}))
        return 0
    registry = read_registry(root)
    if registry_shape_problem(registry):
        raise ValueError(registry_shape_problem(registry))
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        raise ValueError('no test command: give it after --, for example '
                         f'ct.py run --flow {args.flow} ... -- python3 clickthrough-tests/{args.flow}.py')
    if args.timeout <= 0:
        raise ValueError('--timeout must be a positive number of seconds')
    preflight(root, registry, args)
    flow, source = run_guard(root, registry, args.flow, args.target, args.run_id)
    if args.expect_flow_sha256 and flow_digest(flow) != args.expect_flow_sha256:
        raise ValueError(f'flow {args.flow} changed after the command was built (test_file or another field); '
                         'nothing was run, build the command again from the current flows.yaml')
    target = next(t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == args.target)
    declared_url, base_url = target_url(registry, target)
    if declared_url and base_url is None:
        raise ValueError(f'target {args.target} has url {declared_url!r}, but a variable it names is not set or is empty; set it '
                         'before running, so the test is told where it runs (CT_BASE_URL)')
    if ct_isolate is None and 'isolation' in target:
        raise ValueError('target declares isolation but ct_isolate.py is not installed; reinstall Clickthrough')
    # Declared on the target (docs/isolation.md); refused here, before anything runs, when it cannot be applied.
    isolation = ct_isolate.prepare(root, registry, args.target, base_url) if ct_isolate else None
    other = other_test_file(root, registry, flow, command)
    if other:
        raise ValueError(f'the command runs {other}, the test file of another flow, but flow {args.flow} has test_file '
                         f'{flow.get("test_file")}; nothing was run, so no result can be recorded for the wrong file')
    # The receipt binds the flow's test file and its hash, so the command must run that file. A command that
    # does not name it (a different, trivial file) would record its outcome as the flow's.
    # It still runs (and a failure still counts), but the receipt records that it is not bound, and the gate
    # does not count such a pass unless --suite-command declared it.
    binding_kind = {}
    binding_problem = command_binding(root, command, flow.get('test_file'), kind=binding_kind)
    command_unbound = binding_problem is not None  # the command itself, whatever the environment
    inherited = code_loading_env(os.environ)
    if binding_problem is None and inherited:
        # Set in the runner's own environment, these load other code before or instead of the test.
        binding_problem = (f'{ENV_UNBOUND}{", ".join(inherited)}, which can load other code before the test')
    names_test = binding_problem is None
    if inherited and command_unbound:
        print(f'Clickthrough: warning: {ENV_UNBOUND}{", ".join(inherited)}, which can load other code before the '
              f'test, so a pass will not count toward READY, also with --suite-command. Unset them and run again '
              f'({BINDING_DOC})', file=sys.stderr)
    if inherited and binding_problem.startswith(ENV_UNBOUND):
        print(f'Clickthrough: warning: {binding_problem}, so a pass will not count toward READY. Unset '
              f'{", ".join(inherited)} and run again ({BINDING_DOC})', file=sys.stderr)
    elif not names_test and not args.suite_command and command_names_file(root, command, flow.get('test_file')):
        what = binding_change(binding_problem)
        print(f'Clickthrough: warning: the command runs flow {args.flow}\'s test_file {flow.get("test_file")} in a form '
              f'the gate does not bind ({binding_problem}), so a pass will not count toward READY. Change {what} '
              f'as that says; the accepted command shapes are in {BINDING_DOC}', file=sys.stderr)
    elif not names_test and not args.suite_command:
        print(f'Clickthrough: warning: the command does not name flow {args.flow}\'s test_file {flow.get("test_file")} '
              f'in a form the gate binds ({binding_problem}), so a pass will not count toward READY (it does not show '
              f'that test ran). The accepted command shapes are in {BINDING_DOC}; if one suite command runs every '
              'flow\'s test, pass --suite-command: the receipt and the READY verdict then say so', file=sys.stderr)
    started_with = run_inputs(registry, flow, args.target)
    # Registry probes are validated before anything runs; unsafe ones refuse the whole run.
    if ct_probe is None and flow.get('probes'):
        raise ValueError('flow declares probes but ct_probe.py is not installed; reinstall Clickthrough')
    probes = ct_probe.plan(root, registry, flow, args.target) if ct_probe else None
    # Declared trace rules are checked by the runner after the test, whatever the test does (docs/ai-checks.md).
    trace_spec, rules_hash = flow.get(TRACE_RULES), None
    if trace_spec is not None:
        if trace_rules_problem(flow):
            raise ValueError(trace_rules_problem(flow))
        rules_hash = digest(local_file(root, trace_spec['rules']))
    test = local_file(root, flow.get('test_file'))
    test_hash = content_digest(test)
    # Shared helpers, fixtures and configuration next to the tests: the receipt goes stale when they change.
    support_hash = support_digest(root, registry)
    # Python loads compiled bytecode from __pycache__ folders, which are not product content: a .pyc there can
    # change what runs without changing any hash. A fresh, empty cache folder of the run's own (never an
    # inherited PYTHONPYCACHEPREFIX) makes Python compile the source the receipt hashed. Removed afterwards.
    # A program the test starts with an environment of its own (a product started with only PATH set) does not
    # get that folder, so the in-tree __pycache__ folders are emptied too: it compiles the hashed source as well.
    # Before the imports are read, so the receipt records the compiled files that are left.
    left = clear_bytecode_caches(root)
    if left:
        # A file that could not be deleted is often in a folder another user owns (one a container wrote through a
        # bind mount): say what to do, with the folders to remove.
        stuck = sorted({os.path.dirname(item.split(' (', 1)[0]) for item in left if '(could not be deleted' in item})
        # One in a Python environment installed inside the project (a conda prefix environment, a virtual
        # environment under another name than .venv or venv) is the interpreter's own: move the environment out.
        environments = sorted({env for env in (environment_of(root, folder) for folder in stuck) if env})
        stuck = [folder for folder in stuck if not environment_of(root, folder)]
        todo = ('delete those files or their __pycache__ folders, which Python writes again (one another user owns, '
                'such as one a container wrote, needs that user\'s rights: `sudo rm -r '
                + ' '.join(shlex.quote(folder) for folder in stuck[:5]) + '`), or make them writable by you; '
                if stuck else '')
        if environments:
            todo += ('the files in ' + ', '.join(f'{env}/' for env in environments[:5]) + ' belong to a Python '
                     'environment installed inside the project (it holds conda-meta or pyvenv.cfg): move that '
                     'environment out of the project, or make its __pycache__ folders writable by you; ')
        raise ValueError('could not clear files in __pycache__ folders, which a program the test starts could run '
                         'instead of the hashed source: ' + '; '.join(left[:5]) + '. Nothing was run; ' + todo
                         + ('make a linked one a plain folder or file; '
                            if any('(could not be deleted' not in item for item in left) else '')
                         + 'then run again')
    # Project files outside the tests folder that the test imports (docs/approved-rules.md): hashed before it runs.
    try:
        imports = test_imports(root, flow.get('test_file'))
    except Exception as exc:  # a reading failure must not stop the run; it is recorded as not followed
        imports = {'files': {}, 'sha256': None,  # nothing to compare with later
                   'unresolved': [{'path': flow.get('test_file'), 'reason': f'imports could not be read: {exc}'}]}
    # A Python file the reading did not read because it is not UTF-8 text with LF or CRLF line endings may import
    # anything: the run is not bound (the gate checks the files again).
    # --suite-command covers only a command that names no test file, never an inherited variable that loads code.
    by_suite = args.suite_command and command_unbound
    text_problem = imports_text_problem(imports)
    if text_problem and names_test:
        binding_problem, names_test = text_problem, False
        print(f'Clickthrough: warning: {text_problem}, so a pass will not count toward READY. Change '
                  f'{binding_change(text_problem)} as that says ({BINDING_DOC})', file=sys.stderr)
    attempt = root / '.clickthrough/runs' / args.run_id / 'evidence' / uuid.uuid4().hex
    attempt.mkdir(mode=0o700)
    assertion_path = attempt / 'assertions.json'
    # CT_FLOW_ID names the flow this receipt is for, so a test that covers several
    # journeys (ct.py check --flow) can refuse to record one under another's id.
    env = {**os.environ, 'CT_ASSERTIONS_FILE': str(assertion_path), 'CT_EVIDENCE_DIR': str(attempt), 'CT_RECORD': '1',
           'CT_FLOW_ID': args.flow, 'CT_TARGET': args.target}
    # The test is told where it runs: the target's URL, never one inherited from the shell.
    env.pop('CT_BASE_URL', None)
    if base_url:
        env['CT_BASE_URL'] = base_url
    pycache = tempfile.mkdtemp(prefix='ct-pycache-')
    atexit.register(shutil.rmtree, pycache, True)
    env['PYTHONPYCACHEPREFIX'] = pycache
    if probes and probes.get('env') is not None:
        probes['env']['PYTHONPYCACHEPREFIX'] = pycache
    # Every process the test starts carries this run's owner token, also one that leaves the test's process group
    # (the quick check starts its app in a session of its own): what the test leaves running is found and stopped.
    owner, env = owner_env(env)
    # Under isolation the test gets only the listed variables, and a sandbox profile checked before it starts.
    argv, env = isolation.start(attempt, env, command) if isolation else (command, env)
    try:
        # Before the test: each probe's expected state must be absent, or it proves nothing.
        before = ct_probe.run_phase(root, probes, 'before') if probes else {}
        output = attempt / 'output.txt'
        stream = output.open('w')
    except BaseException:
        if isolation:
            isolation.close()  # the private TMPDIR is removed on every path
        raise
    timed_out = False
    with stream:
        process = None
        try:
            stream.write('Command: ' + json.dumps(command) + '\n')
            stream.flush()
            # Held while starting, so a stop cannot land after the test started but
            # before `process` names it; the test itself starts with signals unblocked.
            with interrupts_held():
                process = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=stream,
                                           stderr=subprocess.STDOUT,
                                           start_new_session=True, preexec_fn=unblock_interrupts)
            code = process.wait(timeout=args.timeout)
            # Processes the test started in its group and left running would outlive the receipt.
            with interrupts_held():
                if stop_process_group(process.pid):
                    stream.write('\nClickthrough: the command left processes running in its process group; '
                                 'they were stopped.\n')
                left = stop_owned(owner)
                if left:
                    stream.write(f'\nClickthrough: the command left {len(left)} process(es) it started running '
                                 'outside its process group; they were stopped.\n')
        except BaseException as exc:
            # The command runs in its own session, so a Ctrl-C or SIGTERM sent to
            # this runner never reaches it: stop it here. SIGTERM first, so it can stop
            # what it started (the quick check stops its app), then SIGKILL; then
            # anything it started that is still running (it carries the owner token).
            if process is not None:
                with interrupts_held():
                    stream.write('\nClickthrough: ' + ('timeout' if isinstance(exc, subprocess.TimeoutExpired)
                                                         else 'stopping') + ': sent SIGTERM to the command\n')
                    stream.flush()
                    stop_group_gracefully(process)
                    left = stop_owned(owner)
                    if left:
                        stream.write(f'\nClickthrough: the command left {len(left)} process(es) it started running '
                                     'outside its process group; they were stopped.\n')
            if isinstance(exc, subprocess.TimeoutExpired):
                code, timed_out = 124, True
                stream.write(f'\nClickthrough: command exceeded timeout ({args.timeout:g} s); process group stopped.\n')
            elif isinstance(exc, KeyboardInterrupt):
                stream.write('\nClickthrough: interrupted; process group stopped, no result recorded.\n')
                raise
            else:
                raise
        finally:
            if isolation:
                isolation.close()
        # The exit code in the hashed transcript too, so an edit of result.json alone shows.
        stream.write(f'\nClickthrough: the command exited with code {code}\n')
    after = ct_probe.run_phase(root, probes, 'after') if probes else {}
    if identity(root)['product_sha256'] != source['product_sha256'] or content_digest(test) != test_hash:
        raise ValueError('product or test changed during execution; evidence retained, result not accepted')
    if support_digest(root, registry) != support_hash:
        # The receipt keeps the hash from before the test, so the gate will read it as stale.
        print('Clickthrough: warning: files under clickthrough-tests/ changed while the test ran, so this result will '
              'read as "test helpers changed since execution"; write test output to CT_EVIDENCE_DIR instead', file=sys.stderr)
    # A run that produced no usable assertions (hang, crash, bad file) is a recorded
    # failure. Raising here would leave an earlier pass standing in the registry.
    problem = None
    try:
        assertions = json.loads(assertion_path.read_text())
        problem = assertion_problem(assertions)
    except FileNotFoundError:
        problem = 'test wrote no observed assertions to CT_ASSERTIONS_FILE'
    except ValueError:
        problem = 'assertions file is not valid JSON'
    if not problem and any(isinstance(a, dict) and a.get('source') == 'runner' for a in assertions):
        problem = 'test assertions may not claim source "runner"; only the runner writes those'
    if problem:
        assertions = [{'expected': 'test records its observed assertions', 'observed': f'{problem}; exit {code}', 'passed': False}]
    if any(a.get('outcome') == NOT_CHECKED for a in assertions) and not (
            names_test and binding_kind.get('quick_check') is True and quick_check_not_checked(attempt, code)):
        # "Could not run" takes a failure out of the verdict and needs no bug, so only the browser quick
        # check's own not-checked result may say it, and only when the bound command is that quick check;
        # from any other test it stays an observed failure.
        print('Clickthrough: warning: the test marked assertions outcome "not_checked", but the command is not the '
              'installed quick check (ct.py check) bound as this flow\'s test, or it did not report a step that could '
              'not run (exit 2 and status not_checked in CT_EVIDENCE_DIR/browser/summary.json); they are recorded as '
              'failures', file=sys.stderr)
        assertions = [{k: v for k, v in a.items() if not (k == 'outcome' and v == NOT_CHECKED)} for a in assertions]
    if code == 124 and timed_out:
        # Named as what happened, whatever the stopped test wrote before it was stopped. The runner observed it,
        # so it carries source "runner" like the other assertions the runner appends.
        assertions = assertions + [{'expected': f'test command completes within --timeout {args.timeout:g} s',
                                    'observed': 'timed out; the command was stopped', 'passed': False,
                                    'source': 'runner'}]
    trace_checks = None
    if trace_spec is not None:
        checked, trace_checks = run_trace_rules(root, trace_spec, attempt, rules_hash)
        assertions = assertions + checked
    outcome = None
    if probes and (probes['probes'] or probes['claims']):
        # Runner-observed: a failing or proved-nothing probe fails the flow even if the test passed.
        checked, outcome = ct_probe.conclude(probes, before, after)
        assertions = assertions + checked
        atomic_json(attempt / 'probes.json', outcome)
    status = 'pass' if code == 0 and all(a['passed'] for a in assertions) else 'fail'
    if status == 'fail' and all(a['passed'] for a in assertions):
        assertions.append({'expected': 'test command completes successfully', 'observed': f'exit {code}', 'passed': False})
    if assertion_path.is_file() and not assertion_path.is_symlink() and not assertion_path.stat().st_size:
        # A test stopped or crashed after creating its assertions file but before writing it. The receipt records
        # that as the runner's failure above; the file is still listed and hashed (the gate reads a receipt folder
        # whose assertions.json is not among its artifacts as edited), so it says what happened instead of nothing.
        assertion_path.write_text('Clickthrough: the test left this file empty; the run recorded that as a '
                                  'failure.\n', encoding='utf-8')
    paths = {str(output.relative_to(root)), *args.artifact}
    # An empty file the test left (a quiet app's server.log) holds nothing to hash and must not stop the receipt;
    # a file named with --artifact still has to have content. An empty assertions.json was replaced above.
    paths.update(str(p.relative_to(root)) for p in attempt.rglob('*')
                 if p.is_file() and p.suffix.lower() in ARTIFACT_TYPES and p.stat().st_size)
    artifacts = hash_artifacts(root, paths)
    receipt = {'version': 1, 'evidence_source': EXECUTED, 'flow_id': args.flow, 'run_id': args.run_id, **source,
               'flow_sha256': flow_digest(flow), 'test_file': flow['test_file'], 'test_sha256': test_hash,
               'test_support_sha256': support_hash,
               'test_imports': imports['files'], 'test_imports_sha256': imports['sha256'],
               'test_imports_unresolved': imports['unresolved'], 'command': command, 'test_file_in_command': names_test,
               # A program given with a path binds only as the interpreter that ran ct.py: say which one that was,
               # so the gate (perhaps started by another interpreter) can tell.
               **({'ct_interpreter': sys.executable} if any(('/' in w or os.sep in w) and interpreter_word(root, w)
                                                              for w in command) else {}),
               **({'binding_problem': binding_problem} if binding_problem else {}),
               **({'suite_command': True} if by_suite else {}),
               # Recorded whatever binding_problem says, so a suite command cannot hide it (the gate checks it first).
               **({'inherited_code_loading_env': inherited} if inherited else {}),
               **({'isolation': isolation.record} if isolation else {}),
               'exit_code': code, 'status': status, 'recorded_at': datetime.now(timezone.utc).isoformat(),
               'environment': {'target': args.target, 'description': args.environment, 'stubs': (registry.get('run') or {}).get('stubs', []),
                               **({'base_url': declared_url} if declared_url else {}),
                               **({'deployed_revision': args.deployed_revision} if args.deployed_revision else {})},
               'assertions': assertions, 'artifacts': artifacts}
    if outcome is not None:
        receipt['outcome_checks'] = outcome
    if trace_checks is not None:
        receipt['trace_checks'] = trace_checks
    receipt_path = attempt / 'result.json'
    update = {'status': status, 'last_run': {'commit': source['commit'], 'run_id': args.run_id,
              'result': str(receipt_path.relative_to(root)), 'evidence': [a['path'] for a in artifacts], 'target': args.target}}
    with contextlib.ExitStack() as stack:
        if args.update:
            # Waiting for another writer can still be interrupted: no receipt exists yet.
            stack.enter_context(registry_lock(root))
        # From writing the receipt to printing the result, Ctrl-C and SIGTERM are held
        # and then dropped: an interrupted run leaves no receipt, and a run that wrote
        # one always reports it (and its registry update) instead of claiming none.
        stack.enter_context(interrupts_held(drop=True))
        atomic_json(receipt_path, receipt)
        record_attempt(root / '.clickthrough/runs' / args.run_id, attempt.name, args.flow)
        if outcome is not None:
            # stderr: stdout is the registry patch that callers parse and merge.
            for line in ct_probe.summary_lines(outcome):
                print('Clickthrough: ' + line, file=sys.stderr)
        if args.update:
            save_result_in_place(root, args.flow, args.target, started_with, result_fields(update),
                                 receipt_path.relative_to(root), locked=True)
        print(json.dumps(update, indent=2))
        sys.stdout.flush()
    return code if code else (0 if status == 'pass' else 1)


def record_attempt(run_dir, attempt, flow_id):
    """List the attempt in run.json `attempts`, and its flow in `attempt_flows`, so the gate notices a receipt
    deleted, emptied or moved to another flow before ct-history.py snapshot kept it (a run folder is not in
    Git). Locked: parallel flows of one run write here together."""
    import fcntl
    with open(run_dir / '.run.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            meta = json.loads((run_dir / 'run.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return  # a run.json the gate cannot read is reported there
        if not isinstance(meta, dict):
            return
        attempts = meta.get('attempts') if isinstance(meta.get('attempts'), list) else []
        flows = meta.get('attempt_flows') if isinstance(meta.get('attempt_flows'), dict) else {}
        if attempt not in attempts or flows.get(attempt) != flow_id:
            atomic_json(run_dir / 'run.json', {**meta, 'attempts': attempts + [a for a in [attempt] if a not in attempts],
                                               'attempt_flows': {**flows, attempt: flow_id}})


def quick_check_not_checked(attempt, code):
    """Whether the command was the browser quick check reporting a step that could not run: its exit code for
    that (2) and status not_checked in the summary it writes under CT_EVIDENCE_DIR/browser/ when ct.py runs it.
    A test can still forge both; this keeps an ordinary test or helper from relabelling a failure by mistake."""
    try:
        summary = json.loads((attempt / 'browser' / 'summary.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return code == 2 and isinstance(summary, dict) and summary.get('status') == NOT_CHECKED


def other_test_file(root, registry, flow, command):
    """A command argument naming another flow's test file (and not this flow's), or None.

    The receipt records the flow's test_file and its hash; a command that runs a
    different flow's test would store that test's outcome as evidence for this one."""
    def resolved(value):
        try:
            return (root / value).resolve() if isinstance(value, str) and value else None
        except (OSError, RuntimeError, ValueError):
            return None
    own = resolved(flow.get('test_file'))
    others = {}
    for item in registry.get('flows') or []:
        path = resolved(item.get('test_file')) if isinstance(item, dict) else None
        if path is not None and path != own and path.is_file():
            others[path] = item['test_file']
    for arg in command:
        for part in {arg, arg.split('=', 1)[-1]}:
            path = resolved(part)
            if path in others:
                return others[path]
    return None


# An absolute path that does not continue a word or URL host (it may follow a colon, as in `log:/srv/x`, or a
# one-letter option, as in `-I/opt/x`): /first/more..., up to a quote or bracket, on across spaced words while
# a later word goes on with a / (a folder name with spaces, /Volumes/My Big Backup Disk/proj/x), and a
# trailing spaced file name of up to three words that ends in an extension (/home/ci/Final Report.pdf).
# A URL (with ://) is never swallowed.
_PATH_CHARS = r'''[^\s'"`<>()\[\],;]'''
_PATH_WORD = r'''[^\s/:'"`<>()\[\],;]+'''
ABSOLUTE_PATH = re.compile(rf'''(?:(?<![\w.~/-])|(?<=\s-[A-Za-z])|(?<=^-[A-Za-z]))/([^\s/'"`<>()\[\],;:]+)/'''
                           rf'''{_PATH_CHARS}*(?:(?:\s+{_PATH_WORD})+/{_PATH_CHARS}*)*'''
                           rf'''(?:(?:\s+{_PATH_WORD}){{0,2}}\s+[^\s/:'"`<>()\[\],;.]+\.[A-Za-z0-9]{{1,5}}\b)?''')
# A file URL always names a path on some machine.
FILE_URL = re.compile(r'''(?i)\bfile:/{1,3}[^\s'"`<>()\[\],;]*''')
# Top folders of machine paths on Linux, macOS and CI runners, scrubbed even when they do not exist here
# (a container's paths). URL paths rarely start with one of these.
MACHINE_ROOTS = {'Users', 'home', 'tmp', 'private', 'var', 'opt', 'srv', 'mnt', 'root', 'usr', 'etc', 'Volumes',
                 'workspace', 'work', 'builds', 'runner'}
# A machine path that is not at the start of a word: behind Vite's /@fs, a hostless file-ish URL (webpack:///opt),
# a doubled slash (//opt), a word or a dash (-isystem/opt, path-/opt). Kept inside a URL with a host, whose path
# is a page of the product.
EMBEDDED_PATH = re.compile(rf"""/(?:{'|'.join(sorted(MACHINE_ROOTS))})/{_PATH_CHARS}*""")
URL_WITH_HOST = re.compile(r'[A-Za-z][\w+.-]*://[^/\s]+')
# What follows a scrubbed path and still belongs to it: an attached remainder after a bracket or comma
# (<local path>[tenant]/page.tsx), or spaced words that go on with a / ((acme-merger)/client/app.js).
PATH_TAIL = re.compile(r'<local path>(\S*/\S*)?((?:\s+(?!\S*://)[^\s/]\S*/\S*)*)')
CAPTURE_KINDS = (('screenshot', ('.png', '.jpg', '.jpeg')), ('recording', ('.webm', '.mp4')), ('trace', ('.zip', '.har')))
# What each report size of `export --from-browser-run` holds (docs/capture-timeline.md has the table).
# steps: whose step list is shown; timeline: which markers; network: which requests; headers: request and response
# headers and cookies (redacted); body: characters of each request and response body kept (0: none);
# console: which messages; text: characters of each console message; details: warnings, accessibility, withheld captures.
REPORT_SIZES = {
    'full': {'steps': 'all', 'timeline': 'all', 'network': 'all', 'headers': True, 'body': 16384, 'console': 'all',
             'text': 4000, 'details': True, 'changes': True, 'notes': True},
    'standard': {'steps': 'all', 'timeline': 'all', 'network': 'all', 'headers': False, 'body': 1024, 'console': 'all',
                 'text': 500, 'details': True, 'changes': True, 'notes': True},
    'compact': {'steps': 'not passed', 'timeline': 'failures and notes', 'network': 'failed', 'headers': False, 'body': 0,
                'console': 'errors', 'text': 300, 'details': False, 'warnings': True, 'changes': True, 'notes': True},
    'minimal': {'steps': 'none', 'timeline': 'none', 'network': 'none', 'headers': False, 'body': 0, 'console': 'none',
                'text': 0, 'details': False, 'changes': False, 'notes': False},
}


def export_browser_run(root, args):
    """A Markdown summary of a quick-check result that can be shared: statuses, steps and
    counts, with captures withheld and entered text, local paths and credentials removed."""
    folder = (root / args.from_browser_run).resolve()
    if folder.name in ('summary.json', 'report.html'):
        folder = folder.parent
    if not folder.is_relative_to(root) or not (folder / 'summary.json').is_file():
        raise ValueError(f'no summary.json in {args.from_browser_run}: give the result folder of ct.py check, inside the project '
                         '(check prints the path of its report.html; the folder is the one that holds it)')
    destination = safe_output(root, args.out)
    if destination.suffix.lower() != '.md':
        raise ValueError('--out must be a .md file: the shareable report is Markdown')
    if destination.exists():
        raise ValueError('export destination must be a new file')
    report = json.loads((folder / 'summary.json').read_text(encoding='utf-8'))
    flows = report.get('flows') if isinstance(report, dict) else None
    if not isinstance(flows, list) or not all(isinstance(f, dict) for f in flows):
        raise ValueError('summary.json is not a quick-check summary (no flows list)')
    from ct_quick import describe_step, merge_timeline, describe_marker, read_notes, capture_line, encoded_forms
    from ct_core import redact_har, redact_console, har_secret_values
    size = REPORT_SIZES[args.size]
    keys = tuple(k.lower() for k in args.redact_key)
    patterns = list(args.redact_pattern)

    def evidence(flow, name):
        """A capture file of the run, read only when it is listed with the hash it still has."""
        relative = f'{flow.get("id")}/{name}'
        file = (folder / relative).resolve()
        recorded = (flow.get('artifacts') or {}).get(relative)
        if not file.is_relative_to(folder) or not file.is_file() or file.is_symlink() or digest(file) != recorded:
            return None
        try:
            return json.loads(file.read_text(encoding='utf-8'))
        except ValueError:
            return None

    captured = {}      # (flow id, step) -> (capture index entry, HAR or None, console or None)
    known = set()
    for flow in flows:
        for entry in flow.get('captures') or []:
            if not isinstance(entry, dict) or not isinstance(entry.get('step'), int):
                continue
            har = evidence(flow, entry.get('har')) if isinstance(entry.get('har'), str) else None
            console = evidence(flow, entry.get('console')) if isinstance(entry.get('console'), str) else None
            if har is not None:
                try:
                    known |= har_secret_values(har, keys)
                except (AttributeError, TypeError):
                    har = None
            captured[(flow.get('id'), entry['step'])] = (entry, har, console)
    if known:
        # Every cookie value, credential header and secret field the run sent or received, wherever else it appears:
        # also percent-encoded (in another request's query or a form body), JSON-escaped and HTML-escaped.
        patterns.append('|'.join(f'(?:{encoded_forms(v)})' for v in sorted(known, key=len, reverse=True)))
    captures = sorted({name for f in flows for name in (f.get('artifacts') or {})}, key=len, reverse=True)
    places = sorted({(str(p), label) for base, label in ((root, '<project>'), (Path.home(), '<home>'))
                     for p in (base, base.resolve(), Path(os.path.abspath(base)))}, key=lambda item: len(item[0]), reverse=True)

    root_entries = set(os.listdir('/')) if os.path.isdir('/') else set()

    def routes(steps):
        """The /routes a journey's configured steps open or expect: pages of the product, not files."""
        found = set()
        for step in steps if isinstance(steps, list) else []:
            if isinstance(step, dict):
                for key in ('path', 'redirect_to'):
                    if isinstance(step.get(key), str) and step[key].startswith('/') and not step[key].startswith('//'):
                        found.add(step[key])
                found |= routes(step.get('steps'))
        return found

    def clean(value, paths=True, keep=()):
        """Shareable text. paths=False is for a configured step, whose /route is a page of the product
        (/home/dashboard, /users/42), not a file: captures, the project and home are still replaced. keep lists
        the journey's own routes, which stay in its title, error and warnings while other paths there go."""
        text = ' '.join(str(value).split())
        kept = {}
        for number, route in enumerate(sorted(keep, key=len, reverse=True)):
            token = f'\x00route{number}\x00'
            replaced = re.sub(rf'(?<![\w.~/-]){re.escape(route)}(?![\w/.-])', token, text)
            if replaced != text:
                kept[token], text = route, replaced
        for name in captures:
            text = text.replace(name, '<private capture>').replace(Path(name).name, '<private capture>')
        for place, label in places:
            text = text.replace(place, label)
            if place.startswith('/private/'):
                text = text.replace(place[len('/private'):], label)
        for place, label in places:
            # A case-insensitive disk lets a tool report the home or project in another letter case.
            if len(place) > 1:
                text = re.sub(re.escape(place) + r'(?![\w.-])', label, text, flags=re.I)
        text = FILE_URL.sub('<local path>', text)
        if paths:
            # Any other absolute path (a temporary --output folder, a CI or container work folder): one whose first
            # folder is a usual machine root or is named exactly so at this file system's root (a case-insensitive
            # disk would also match /users), so a URL path such as /login is kept.
            text = ABSOLUTE_PATH.sub(lambda m: '<local path>' if m.group(1) in MACHINE_ROOTS or m.group(1) in root_entries
                                     else m.group(0), text)

            def embedded(m):
                before = text[:m.start()]
                token = before.split()[-1] if before.split() and not before[-1].isspace() else ''
                url = URL_WITH_HOST.search(token)
                return m.group(0) if url and not token.endswith('/@fs') else '<local path>'
            text = EMBEDDED_PATH.sub(embedded, text)
            text = PATH_TAIL.sub('<local path>', text)
        for token, route in kept.items():
            text = text.replace(token, route)
        return redact(text, keys, patterns)

    def masked(step):
        """The step as configured, without the text that was typed into the page."""
        step = dict(step) if isinstance(step, dict) else {'action': str(step)}
        if step.get('action') == 'fill':
            step['value'] = '<entered text>'
        if isinstance(step.get('steps'), list):
            step['steps'] = [masked(s) for s in step['steps']]
        return step

    def label(status):
        return 'not checked' if status == 'not_checked' else str(status)

    counts = {}
    for flow in flows:
        counts[label(flow.get('status'))] = counts.get(label(flow.get('status')), 0) + 1
    lines = [f'# Clickthrough browser check: {clean(label(report.get("status")))}', '',
             'Configured browser checks only. This is not a whole-product readiness verdict.', '',
             f'- Status: {clean(label(report.get("status")))}', f'- Mode: {clean(report.get("mode", "unknown"))}',
             f'- Recorded: {clean(report.get("recorded_at", "unknown"))}',
             f'- Journeys: {len(flows)} checked of {clean(report.get("configured_flows", len(flows)))} configured ('
             + ', '.join(f'{count} {status}' for status, count in sorted(counts.items())) + ')']
    if report.get('error'):
        lines.append(f'- Run error: {clean(report["error"])}')
    def typed(steps):
        for step in steps if isinstance(steps, list) else []:
            if isinstance(step, dict):
                if step.get('action') == 'fill' and isinstance(step.get('value'), str):
                    yield ' '.join(step['value'].split())
                yield from typed(step.get('steps'))
    entered = sorted({v for f in flows for v in typed(f.get('steps')) if len(v) >= 3}, key=len, reverse=True)
    # Also as a request or page carries it (a form POST sends it percent-encoded); applied before a body is cut.
    entered_masks = [(re.compile(encoded_forms(v)), '<entered text>') for v in entered]

    def captured_text(value, paths=True):
        """Text the app sent or logged: what was typed into the page is <entered text> there too."""
        text = ' '.join(str(value).split())
        for pattern, replacement in entered_masks:
            text = pattern.sub(replacement, text)
        return clean(text, paths=paths)

    def code(text):
        """Inline code that the text cannot end early."""
        fence = '`' * (max((len(run) for run in re.findall('`+', text)), default=0) + 1)
        return f'{fence} {text} {fence}'

    def network_lines(flow, number):
        entry, har, console = captured.get((flow.get('id'), number), (None, None, None))
        if entry is None or (size['network'] == 'none' and size['console'] == 'none'):
            return []
        lines = []
        for kind, data, shown in (('Network', har, size['network']), ('Console', console, size['console'])):
            if data is None and shown != 'none':
                lines.append(f'   - {kind} capture: not shown (missing, unreadable or changed since the run)')
        if har is not None and size['network'] != 'none':
            try:
                shared = redact_har(har, keys, patterns, size['body'], entered_masks)
            except ValueError:
                shared = {'log': {'entries': []}}
                lines.append('   - Network capture: not a HAR file; not shown')
            for item in shared['log']['entries']:
                request, response = item.get('request', {}), item.get('response', {})
                status = response.get('status', 0)
                failed = bool(item.get('_error')) or not isinstance(status, int) or status >= 400 or status == 0
                if size['network'] == 'failed' and not failed:
                    continue
                line = (f'   - {clean(request.get("method"))} {captured_text(request.get("url"), paths=False)} → '
                        f'{clean(status) if status else "no response"}')
                if item.get('_error'):
                    line += f' ({captured_text(item["_error"])})'
                if size['network'] == 'all':
                    line += f', {clean(round(item.get("time") or 0))} ms'
                lines.append(line)
                if size['headers']:
                    for label, part in (('Request', request), ('Response', response)):
                        heads = '; '.join(f'{captured_text(h["name"])}: <redacted>' if h['value'] == '<redacted>' else
                                          captured_text(f'{h["name"]}: {h["value"]}') for h in part.get('headers', []))
                        if heads:
                            lines.append(f'     - {label} headers: {code(heads)}')
                        jar = ', '.join(captured_text(f'{c["name"]}={c["value"]}') for c in part.get('cookies', []))
                        if jar:
                            lines.append(f'     - {label} cookies: {code(jar)}')
                if size['body']:
                    for label, holder in (('Request body', request.get('postData') or {}), ('Response body', response.get('content') or {})):
                        if isinstance(holder.get('text'), str) and holder['text']:
                            cut = f' ({clean(holder["comment"])})' if 'truncated' in str(holder.get('comment', '')) else ''
                            lines.append(f'     - {label} ({clean(holder.get("mimeType") or "unknown type")}){cut}: '
                                         f'{code(captured_text(holder["text"]))}')
        if console is not None and size['console'] != 'none':
            messages = redact_console(console, keys, patterns, size['text'], entered_masks)
            if size['console'] == 'errors':
                messages = [m for m in messages if m.get('type') in ('error', 'exception')]
            for message in messages:
                lines.append(f'   - Console {clean(message.get("type"))}: {captured_text(message.get("text", ""))}'
                             + (' (cut)' if message.get('truncated') else ''))
        if lines and size['network'] == 'all':
            lines.insert(0, f'   - {clean(capture_line(entry))}:')
        return lines

    notes = read_notes(folder) if size['notes'] else []
    withheld = 0
    for flow in flows:
        own = routes(flow.get('steps'))
        lines += ['', f'## {clean(flow.get("id", "?"))} · {clean(flow.get("title", ""), keep=own)}: '
                      f'{clean(label(flow.get("status")))}', '']
        lines.append(f'Error: {clean(flow["error"], keep=own)}' if flow.get('error') else
                     ('All configured assertions passed.' if flow.get('status') == 'pass' else 'No error text was recorded.'))
        withheld += len(flow.get('artifacts') or {})
        if size['steps'] == 'none':
            continue
        if flow.get('warnings') and (size['details'] or size.get('warnings')):
            lines += ['', 'Warnings:'] + [f'- {clean(w, keep=own)}' for w in flow['warnings']]
        steps = [masked(s) for s in flow.get('steps') or []]
        log = flow.get('step_log') if isinstance(flow.get('step_log'), list) and len(flow.get('step_log')) == len(steps) else []
        if steps and (size['steps'] == 'all' or flow.get('status') != 'pass'):
            lines += ['', 'Steps:']
            for number, step in enumerate(steps, 1):
                entry = log[number - 1] if log and isinstance(log[number - 1], dict) else {}
                who = f'[{clean(entry["actor"])}] ' if entry.get('actor') else ''
                tail = (f' ({clean(entry["status"])})' if entry.get('status') else '') + (f' **{clean(entry["flag"])}**' if entry.get('flag') else '')
                lines.append(f'{number}. {who}{clean(describe_step(step), paths=False)}{tail}')
                lines += network_lines(flow, number)
        timeline = merge_timeline(flow.get('timeline'), notes, flow.get('id')) if size['timeline'] != 'none' else []
        if size['timeline'] == 'failures and notes':
            timeline = [m for m in timeline if m.get('kind') in ('failure', 'note')]
        if timeline:
            lines += ['', 'Timeline:']
            for marker in timeline:
                if not isinstance(marker, dict):
                    continue
                if marker.get('kind') == 'step_start' and isinstance(marker.get('step'), int) and 0 < marker['step'] <= len(steps):
                    marker = dict(marker, label=describe_step(steps[marker['step'] - 1]))      # entered text stays out
                when = f'+{clean(marker.get("t_ms"))} ms ' if marker.get('kind') != 'note' else ''
                text = clean(describe_marker(marker), paths=marker.get('kind') != 'step_start', keep=own)
                lines.append(f'- {when}{text}' + (f' ({clean(marker["at"])})' if marker.get('kind') == 'note' else ''))
        if not size['details']:
            continue
        checks = [a for a in flow.get('accessibility') or [] if isinstance(a, dict)]
        if checks:
            lines += ['', 'Accessibility (axe-core covers only part of accessibility):']
            lines += [f'- Step {clean(a.get("step"))}: {clean(a.get("violations"))} violation(s), {clean(a.get("failing"))} at or above '
                      f'{clean(a.get("impact_threshold"))} (axe-core {clean(a.get("axe_version"))})' for a in checks]
        names = list(flow.get('artifacts') or {})
        if names:
            kinds = {}
            for name in names:
                kind = next((k for k, endings in CAPTURE_KINDS if name.lower().endswith(endings)), 'other file')
                kinds[kind] = kinds.get(kind, 0) + 1
            lines += ['', f'Private captures withheld: {len(names)} (' + ', '.join(f'{n} {k}{"s" if n != 1 else ""}' for k, n in sorted(kinds.items())) + ')']
    ids = [f.get('id') for f in flows]
    loose = [n for n in notes if not any(n.get('flow') == i or str(i).startswith(f'{n.get("flow")}@') for i in ids)]
    if loose:
        lines += ['', '## Notes on this run', '']
        lines += [f'- {clean(describe_marker(dict(n, kind="note")))}' + (f' (journey {clean(n["flow"])})' if n.get('flow') else '')
                  + f' ({clean(n["at"])})' for n in loose]
    changes = [c for c in report.get('changes') or [] if isinstance(c, dict)] if size['changes'] else []
    if changes:
        lines += ['', '## Changes since the compared run', '']
        lines += [f'- {clean(c.get("id"))}: {clean(c.get("before"))} → {clean(c.get("after"))}' for c in changes]
        if report.get('comparison_note'):
            lines += ['', clean(report['comparison_note'])]
    lines += ['', '---', f'Written by `ct.py export --from-browser-run --size {args.size}`. Screenshots, recordings and traces '
              'stay private; text typed into the page is shown as <entered text>; network and console text is redacted '
              'and cut to the report size.']
    output = '\n'.join(lines)
    if SECRET_TEXT.search(output):
        raise ValueError('secret signature remains after redaction')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('x', encoding='utf-8') as stream:
        stream.write(output + '\n')
    print(json.dumps({'export': args.out, 'size': args.size, 'sha256': digest(destination), 'withheld_captures': withheld,
                      'review_required': 'Inspect for personal data and unrecognized secrets before sharing: selectors, page '
                                         'text and error messages are copied as recorded. Captures remain private.'}))
    return 0


def compare_assertions(root, previous, summary):
    """For each flow in both summaries: what its latest receipt observed differently from the one the previous
    summary named (ct_compare), redacted with ct_core.redact. Returns (changes, {flow id: why not compared})."""
    if ct_compare is None:
        return [], {f['id']: 'ct_compare.py is not installed; reinstall Clickthrough' for f in summary.get('flows', [])}
    earlier = {f.get('id'): f.get('receipt') for f in previous.get('flows', []) if isinstance(f, dict)}
    changes, skipped = [], {}
    for f in summary.get('flows', []):
        if f['id'] not in earlier:
            continue  # only in this summary: reported by changes as not_catalogued
        old, new = earlier[f['id']], f.get('receipt')
        if not isinstance(old, str) or not isinstance(new, str):
            skipped[f['id']] = ('the previous summary names no receipt for it (saved before receipts were recorded '
                                'in summaries, or the flow had not run)' if not isinstance(old, str)
                                else 'it has no receipt now')
            continue
        if old == new:
            continue  # the same receipt: nothing was observed again
        records = []
        for side, path in (('previous', old), ('latest', new)):
            found, problem = ct_compare.recorded(root, path)
            if problem:
                skipped[f['id']] = f'the {side} receipt: {problem}'
                break
            records.append(found)
        if len(records) < 2:
            continue
        found = ct_compare.diff(*records)
        if not ct_compare.unchanged(found):
            changes.append(redact({'id': f['id'], 'before_receipt': old, 'after_receipt': new, **found}))
    return changes, redact(skipped)


NOTE_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}$')
MAX_NOTE = 2000


def note_folder(root, value):
    """The folder a note goes to: a ct.py check result (summary.json) or a run (run.json) under .clickthrough/runs/."""
    runs = root / '.clickthrough' / 'runs'
    candidate = runs / value if NOTE_ID.match(value) and (runs / value).is_dir() else root / value
    if Path(value).is_absolute() or os.path.realpath(candidate) != os.path.abspath(candidate):
        raise ValueError('--run must be a project-relative folder under .clickthrough/runs/, not through a symlink')
    folder = Path(os.path.abspath(candidate))
    if not folder.is_relative_to(runs) or folder == runs or not folder.is_dir():
        raise ValueError(f'--run {value}: no such folder under .clickthrough/runs/ (give the folder of ct.py check, '
                         'which holds report.html, or a run ID)')
    if not (folder / 'summary.json').is_file() and not (folder / 'run.json').is_file():
        raise ValueError(f'--run {value}: neither a ct.py check result (summary.json) nor a run (run.json)')
    return folder


def add_note(root, args):
    """Append one note to <folder>/notes.jsonl. Notes are shown in the timeline of the HTML report, the dashboard and
    ct.py export; they are not evidence and never change a receipt or a result."""
    from ct_quick import NOTES_FILE, save_report
    folder = note_folder(root, args.run)
    text = ' '.join(' '.join(args.text).split())
    if not text or len(text) > MAX_NOTE:
        raise ValueError(f'the note must be 1 to {MAX_NOTE} characters')
    if args.flow is not None and not NOTE_ID.match(args.flow):
        raise ValueError('--flow must be a flow ID (letters, digits, _ . @ -)')
    if args.step is not None and (args.flow is None or args.step < 1):
        raise ValueError('--step needs --flow and must be 1 or more')
    report = None
    if (folder / 'summary.json').is_file():
        report = json.loads((folder / 'summary.json').read_text(encoding='utf-8'))
        results = [f for f in (report.get('flows') or []) + (report.get('sessions') or []) if isinstance(f, dict)]
        if args.flow is not None and report.get('status') != 'running':
            # A finished run: the journey must be one of its results (or the journey a viewport result belongs to).
            known = [f for f in results if args.flow in (f.get('id'), f.get('journey'))]
            if not known:
                raise ValueError(f'--flow {args.flow}: this run has no such journey (it has '
                                 + ', '.join(str(f.get('id')) for f in results[:20]) + ')')
            if args.step is not None and args.step > max(len(f.get('steps') or []) for f in known):
                raise ValueError(f'--step {args.step}: journey {args.flow} has fewer steps')
    record = {'at': datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z'),
              'author': args.author, 'text': redact(text),
              **({'flow': args.flow} if args.flow is not None else {}), **({'step': args.step} if args.step is not None else {})}
    path = folder / NOTES_FILE
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'a', encoding='utf-8') as stream:
        stream.write(json.dumps(record) + '\n')
    if report is not None and report.get('status') != 'running' and isinstance(report.get('flows'), list):
        save_report(folder, report, summary=False)      # the HTML report shows the note; summary.json is not touched
    print(json.dumps({'note': record, 'file': str(path.relative_to(root)),
                      'shown_in': 'the timeline of report.html, ct-dashboard.py and ct.py export --from-browser-run'}))
    return 0


def safe_output(root, relative):
    path = (root / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(root):
        raise ValueError('output must be project-relative and inside the project')
    return path


def stop(signum, frame):
    raise KeyboardInterrupt


if __name__ == '__main__':
    # A closed terminal (SIGHUP) stops the run the way Ctrl-C and SIGTERM do. Left to
    # its default it would kill only this runner: the test runs in its own session.
    for name in ('SIGTERM', 'SIGHUP'):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('Clickthrough: interrupted; no result recorded', file=sys.stderr)
        sys.exit(130)
    except (ValueError, OSError, KeyError, TypeError, *((yaml.YAMLError,) if yaml else ())) as exc:
        sys.exit('Clickthrough: ' + str(exc))
