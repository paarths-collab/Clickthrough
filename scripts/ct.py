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
import base64
import binascii
import contextlib
import hashlib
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
from urllib.parse import unquote
try:
    import yaml
except ImportError:  # doctor and --help must still run, to say that PyYAML is missing
    yaml = None
try:
    from ct_core import (SECRET_HEADERS, atomic_json, digest, identity, flow_digest, local_file, redact, redact_document,
                         document_unredacted, unredacted, SECRET_KEY, SECRET_TEXT, ARTIFACT_TYPES,
                         shareable_view, add_include_raw, RAW_LEFT_OUT,
                         EXECUTED, evidence_errors, read_registry, run_guard, assertion_problem, hash_artifacts, run_inputs, result_fields,
                         registry_lock, interrupts_held, unblock_interrupts, wait_held, stop_process_group, stop_group_gracefully, owner_env, stop_owned, save_result_in_place, support_digest, NOT_CHECKED,
                         clear_bytecode_caches, command_binding, binding_change, command_names_file, interpreter_word, content_digest, code_loading_env, test_imports, imports_text_problem, registry_shape_problem, BINDING_DOC, ENV_UNBOUND, target_url, TRACE_RULES, trace_rules_problem, run_trace_rules,
                         not_evidence_problem, video_links, adopted_wrapper,
                         runner_checks_header, runner_probes_planned, keep_runner_lines, REWRITTEN_ASSERTION,
                         trace_read_line)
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
    # Exploration by the MCP explore tools (docs/one-mcp.md), imported session recordings (docs/import.md) and
    # live checks (docs/live-checks.md) are never evidence, whatever file they left.
    for path in [*getattr(args, 'artifact', []), *([args.observations] if getattr(args, 'observations', None) else [])]:
        if not_evidence_problem(root, path):
            raise ValueError(not_evidence_problem(root, path) + '; nothing was run or recorded')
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
    export = subs.add_parser('export', help='a shareable copy (the default) or, with --private, a full local copy')
    export.add_argument('source', nargs='?', help='project-relative .json, .jsonl, .txt, .log or .md file; captures and report pages are refused')
    export.add_argument('--from-browser-run', metavar='DIR', help='instead of a file: the result folder of ct.py check; writes a '
                        'Markdown summary of its summary.json without capture names, entered text or local paths')
    export.add_argument('--out', required=True, help='project-relative destination; must be a new file (never overwrites)')
    export.add_argument('--private', action='store_true', help='keep the full local evidence (paths, typed text, capture '
                        'names, credentials); not for sharing. Without it the export is shareable')
    export.add_argument('--include-blurred-video', action='store_true',
                        help='with --from-browser-run: also copy each journey video whose timeline confirms the blur of '
                             'sensitive elements at every step, next to the Markdown (docs/video.md); videos are left '
                             'out by default, and one without a confirmed blur is never copied')
    export.add_argument('--size', choices=tuple(REPORT_SIZES), default='standard',
                        help='with --from-browser-run: how much of the run the report holds (full, standard, compact, '
                        'minimal); docs/capture-timeline.md')
    add_include_raw(export)
    export.add_argument('--redact-key', action='append', default=[])
    export.add_argument('--redact-pattern', action='append', default=[])
    export.add_argument('--keep-personal-data', action='store_true', help='leave email addresses and phone numbers '
                        'as they are (by default they are masked like secrets)')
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
        if args.include_blurred_video:
            raise ValueError('--include-blurred-video goes with --from-browser-run: a text file has no video')
        source = local_file(root, args.source)
        if source.suffix.lower() not in ('.json', '.jsonl', '.txt', '.log', '.md'):
            kind = source.suffix.lower() or 'a file without an extension'
            raise ValueError(f'export copies only .json, .jsonl, .txt, .log and .md files; {kind} stays private because '
                             'screenshots, recordings, traces and report pages show or link to private captures. To share a '
                             'quick-check result use ct.py export --from-browser-run DIR --out FILE.md; for the audit, ct-summary.py')
        destination = safe_output(root, args.out)
        if source == destination or destination.exists() or destination.is_symlink():
            raise ValueError('export destination must be a new file')
        original = source.read_text(encoding='utf-8')
        keys, personal = tuple(k.lower() for k in args.redact_key), not args.keep_personal_data
        share = None if args.private else Shareable(root, project_typed_values(root), keys, args.redact_pattern)

        def shared(value):
            """A JSON value with raw text (--include-raw or --private): shareable, credential, environment and form
            values masked and every string and key cleaned (Shareable.value), then ct_core.redact_document, as
            every shareable value; private, only the caller's own --redact-key and --redact-pattern applied."""
            if share is None:
                return redact(value, keys, args.redact_pattern) if keys or args.redact_pattern else value
            return redact_document(share.value(value), keys, args.redact_pattern, personal)
        # Shareable is default-deny for raw text (ct_core.shareable_view): only structured safe facts go in.
        view = shareable_view(args.private or args.include_raw, lambda value, **_: shared(value), root)
        suffix = source.suffix.lower()
        if suffix == '.json':
            output = json.dumps(view.document(json.loads(original)), indent=2)
        elif suffix == '.jsonl':
            output = '\n'.join(json.dumps(view.document(json.loads(line))) for line in original.splitlines() if line.strip())
        elif share is None:
            output = redact(original, keys, args.redact_pattern) if keys or args.redact_pattern else original
        elif args.include_raw:
            output = redact(share.text(original, collapse=False), keys, args.redact_pattern, personal)
        else:
            # A text file is raw text as a whole: what is known about it, not what it says.
            name = view(str(source.relative_to(root)), 'path')
            output = '\n'.join([f'# Clickthrough shareable export of {name}', '',
                                 f'- sha256 of the source: {digest(source)}',
                                 f'- Lines: {len(original.splitlines())}; characters: {len(original)}', '',
                                 RAW_LEFT_OUT])
        # The marker stands where a value was left out, as <redacted> does where one was masked.
        if share is not None and unredacted(output.replace(RAW_LEFT_OUT, '<redacted>'), personal):
            raise ValueError('secret signature remains after redaction')
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open('x', encoding='utf-8') as stream:
            stream.write(output if output.endswith('\n') else output + '\n')
        printed = {'export': args.out, 'sha256': digest(destination), 'mode': 'private' if share is None else 'shareable'}
        if share is None:
            printed['private'] = 'Full local evidence, as recorded: do not share this file.'
        elif args.include_raw:
            printed['raw_text'] = 'included (--include-raw), redacted'
            printed['removed'] = share.summary()
            printed['review_required'] = ('A person must review it before sharing: it holds raw text, and pattern-based '
                                          'removal can miss personal data and unrecognized secrets. Binary originals '
                                          'remain private.')
        else:
            printed['raw_text'] = f'left out ({view.left_out} value(s)); --include-raw puts it in, redacted'
            printed['review_required'] = ('Only structured safe facts are in it: statuses, counts, timings, hashes, '
                                          'names and file names. Check them before sharing. Binary originals remain '
                                          'private.')
        print(json.dumps(printed))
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
    # Read before the attempt exists, so a bad .clickthrough/config.yaml stops the run before anything runs.
    video_hook = playwright_video_hook(root, command, flow.get('test_file'))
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
    if video_hook is not None:
        # A Playwright test records each browser context on video with sensitive elements blurred, and a timeline
        # (docs/video.md): the hook is loaded into its Node processes. Added after isolation chose the variables,
        # so an isolated test gets it too; the shell's own NODE_OPTIONS still decides the binding, as recorded above.
        hook = attempt / VIDEO_HOOK
        hook.write_text(video_hook, encoding='utf-8')
        env = {**env, 'NODE_OPTIONS': (env.get('NODE_OPTIONS', '') + ' --require '
                                       + json.dumps(str(hook), ensure_ascii=False)).strip()}
    try:
        # Before the test: each probe's expected state must be absent, or it proves nothing.
        before = ct_probe.run_phase(root, probes, 'before') if probes else {}
        output = attempt / 'output.txt'
        # Appending: the test's writes to its stdout land after the runner's lines even if it seeks back to the
        # start (keep_runner_lines checks the file afterwards, for a test that opens it by path).
        stream = output.open('a')
    except BaseException:
        if isolation:
            isolation.close()  # the private TMPDIR is removed on every path
        raise
    timed_out = False
    command_line = 'Command: ' + json.dumps(command) + '\n'
    runner_lines = command_line + runner_checks_header(trace_spec, rules_hash, probes)
    with stream:
        process = None
        try:
            # What the runner itself checks after the test, in the hashed transcript before the test writes to it,
            # so a receipt whose runner results were dropped or edited shows (ct_core.runner_checks_declared).
            stream.write(runner_lines)
            stream.flush()
            # Held while starting, so a stop cannot land after the test started but
            # before `process` names it; the test itself starts with signals unblocked.
            with interrupts_held():
                process = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=stream,
                                           stderr=subprocess.STDOUT,
                                           start_new_session=True, preexec_fn=unblock_interrupts)
            # Not process.wait: a stop that lands inside Popen's bookkeeping would hang the stop below (wait_held).
            code = wait_held(process, args.timeout)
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
    # The runner's lines must still open output.txt: a test that rewrote them (to claim checks the runner did not
    # run, or to hide ones it did) gets them written again, and its run is a recorded failure.
    rewritten, kept_lines = keep_runner_lines(
        output, runner_lines, command_line + runner_checks_header(trace_spec, rules_hash, probes, rewritten=True))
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
        # The hash of the very bytes the rules were checked against (None: no regular file to read), and whether
        # the rules were checked at all, recorded last in the hashed output.txt as in trace_checks: a trace written,
        # removed or changed after the run no longer matches it, and a check the runner could not run cannot be
        # replaced by recomputed results (ct_core.runner_assertions_problem).
        trace_line = trace_read_line(trace_spec['file'], trace_checks['trace_sha256'],
                                     trace_checks['checked']).encode('utf-8')
        with output.open('ab') as stream:
            stream.write(trace_line)
    else:
        trace_line = b''
    outcome = None
    if runner_probes_planned(probes):
        # Runner-observed: a failing or proved-nothing probe fails the flow even if the test passed.
        checked, outcome = ct_probe.conclude(probes, before, after)
        assertions = assertions + checked
        atomic_json(attempt / 'probes.json', outcome)
    if rewritten:
        print('Clickthrough: the test rewrote the runner lines at the start of output.txt (its stdout); they were '
              'written again and the run is recorded as a failure. A test must only append to its output',
              file=sys.stderr)
        assertions = assertions + [dict(REWRITTEN_ASSERTION)]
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
    # What was hashed must be what was checked: a process the test left outside its group could rewrite output.txt
    # between the check above and the hashing.
    kept = output.read_bytes()
    if not kept.startswith(kept_lines) or not kept.endswith(trace_line) or not any(
            a['path'] == str(output.relative_to(root)) and a['sha256'] == hashlib.sha256(kept).hexdigest()
            for a in artifacts):
        raise ValueError('output.txt changed while ct.py run hashed it; evidence retained, result not accepted')
    # Each video with the timeline that places the steps in it (docs/video.md), both hashed above. Evidence only:
    # the status is decided by the exit code and the assertions before this, and nothing reads it from a video.
    videos = video_links(root, attempt, {a['path'] for a in artifacts})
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
    if videos:
        receipt['videos'] = videos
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


# The path rules of shareable_cleaner (clickthrough issue --include-raw).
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

# Shareable exports. Rather than guess where a folder name ends (a name may hold spaces, brackets, quotes, commas,
# semicolons or any letter, and the home may sit under any top folder), a shareable export shows only text it can
# recognise as safe: words without a /, http(s) URLs with their parameter values, local names and local paths
# removed, the routes a journey's steps open, and single /route words such as /dashboard. Anything else holding a /
# (an absolute or relative path, a file: URL, a percent-encoded or Windows path) is replaced, together with the rest
# of its clause, by <local path>: every word after a path may still be part of its name, and so may every word in
# front of it back to a word that says what happened to it (wrote, see, saved to; Shareable._said). A clause ends at a kept URL
# or the end of the text, and at "; " or " | " only where the path visibly ended there: its last word has a file
# extension and what follows is not the rest of a file name (see Shareable._ended).
CAPTURE_KINDS = (('screenshot', ('.png', '.jpg', '.jpeg')), ('recording', ('.webm', '.mp4')), ('trace', ('.zip', '.har')))
_OPENERS = '([{<"\'`'
_CLOSERS = ')]}>"\'`.,;:!?'
# A web address with a host. Its path is a page of the product; its user, password and parameter values are not shown.
_WEB_URL = re.compile(r'''(?i)\b(?:https?|wss?)://[^\s/?#'"`<>]+[^\s'"`<>]*''')
_DATA_URL = re.compile(r'''(?i)\bdata:[\w.+-]+/[\w.+-]+(?:;[\w=.+-]+)*,[^\s'"`<>)]*''')
# One-segment route (/dashboard, /settings?tab=2): shown, unless the clause also holds a path.
_ROUTE_WORD = re.compile(r'/[\w.~%@+-]*(?:\?\S*)?')
# The path of a request, after its method: GET /api/users/42.
_REQUEST_PATH = re.compile(r'(?:/[\w.~%@+-]+)+/?(?:\?\S*)?|/')
_HTTP_METHOD = re.compile(r'GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS')
# Words with a / that are not paths.
_PLAIN_SLASH = re.compile(r'(?i)(?:text|application|image|audio|video|multipart|font|model|message)/[\w.+-]+|'
                          r'https?/\d(?:\.\d)?|\d+(?:/\d+)+|and/or|n/a|w/o|i/o|tcp/ip|yes/no|on/off|true/false|read/write')
# Where a path begins inside a word: a drive (C:\, C:/) at its start, a share (\\server), a home (~/), or a /.
_PATH_START = re.compile(r'''(?:^|(?<=[(\[{<"'`=]))(?:[A-Za-z]:[\\/]|\\\\|~[\\/])|/''')
# What may stay in front of a path in the same word: an option (-I, -isystem, --out=), a label (to:, webpack:,
# file:) or a joined word (path-).
_PATH_PREFIX = re.compile(r'''[(\[{<"'`]*(?:-{1,2}[A-Za-z][\w-]*=?|[\w.+-]*[:=-])?''')
_CLAUSE_END = re.compile(r';(?=\s|$)|\s\|\s|\x01\d+\x01')
# A word that ends like a file name: name.pdf, "report.tar.gz", x.txt).
_FILE_END = re.compile(r'''\.[A-Za-z][A-Za-z0-9]{0,7}[)\]}>"'`.,;:!?]*$''')
# A whole word that is a submitted form body: email=a&password=b&card=4111.
_FORM_BODY = re.compile(r'(?<!\S)[\w.%\[\]+-]+=[^\s&]*(?:&[\w.%\[\]+-]+=[^\s&]*)+(?!\S)')
# URL parameters whose values are paging and sorting, shown as they are.
_PLAIN_PARAMS = {'page', 'per_page', 'page_size', 'pagesize', 'limit', 'offset', 'sort', 'order', 'dir', 'tab', 'view',
                 'lang', 'locale', 'step', 'mode', 'format'}
# A header whose whole value is a credential: Authorization (any scheme) up to the end of its clause, and every
# name=value pair of a cookie, across "; ".
_HEADER = re.compile(r'(?i)(?<![\w-])((?:proxy-)?authorization)(["\'`]?\s*[:=]\s*|\s+(?=(?:basic|bearer|digest|negotiate|ntlm|token)\s))'
                     r'(?:(?!;\s|\s\|\s).)+|'
                     r'(?<![\w-])((?:set-)?cookie)(["\'`]?\s*[:=]\s*|\s+(?=[^\s=;|]+=))[^;\s|]+'
                     r'(?:;\s*(?:[^;\s=|]+=[^;\s|]*|(?i:httponly|secure|partitioned)(?![^;\s])))*')
# The one list of credential names every shareable rule uses: text fields (password=x), JSON keys, the names in a
# pair shape ({"name": "Cookie", "value": ...}, ['X-Session-Key', ...]), command options (--password x), a secret
# said in a sentence (the otp is now X) and environment variable names. A name may be joined to other words with a
# separator (X-Session-Key, reset_password, db_pass), and the names of _SECRET_JOINED also without one (adminpwd,
# dbpass, userpw, authtoken, PGPASSWORD); bypass, compass and the like are no "pass".
_SECRET_WORDS = (r'password|passwd|passwort|pwd|pw|passphrase|passcode|(?<!by)(?<!com)(?<!sur)(?<!over)(?<!under)'
                 r'(?<!tres)pass|secret|token|api[-_]?key|apikey|'
                 r'access[-_]?key|private[-_]?key|auth|authorization|bearer|(?:set-)?cookie|session(?:[-_]?id)?|sessid|'
                 r'phpsessid|jsessionid|aspsessionid|sid|csrf|xsrf|jwt|credentials?|cvv|cvc|card(?:[-_]?number)?|'
                 r'cc[-_]?number|otp|pin|ssn')
_SECRET_JOINED = r'password|passwd|passwort|pwd|pw|passphrase|passcode|pass|secret|token|api[-_]?key|apikey|auth|credential|jwt'


def _secret_name(plural=''):
    """A name of _SECRET_WORDS as a pattern, joined to other words; plural 's?' also takes passwords, tokens."""
    return rf'(?:[\w-]*[-_.])?(?:[A-Za-z0-9]+(?=(?:{_SECRET_JOINED})))?(?:{_SECRET_WORDS}){plural}(?:[-_][\w-]*)?'


_SECRET_NAME = _secret_name()
_SECRET_NAME_ONLY = re.compile(rf'(?i){_SECRET_NAME}')
# Names on the list that are also everyday words in data (a status "pass"): as a JSON value they name a credential
# under any key but a status key ({"status": "pass"} is a result; {"kind": "secret", "payload": ...} is a secret).
_SECRET_AMBIGUOUS = {'pass', 'pin', 'card', 'auth', 'session', 'sid', 'secret', 'cookie', 'bearer'}
_STATUS_KEY = re.compile(r'(?i)[\w-]*?(?:status|result|outcome|state|verdict|conclusion)')
# The values a status key holds that are kept beside a member that mentions a credential.
_STATUS_WORDS = set('''pass passed passing fail failed failing ok error errored skip skipped pending running done success
succeeded failure blocked flaky timeout timedout cancelled canceled unknown warning warn info true false yes no none null
open closed queued started finished complete completed stale removed added changed new'''.split()) | {'not run', 'timed out'}
# Words that, said in a sentence, are followed by their value (Your password is now X, the otp is now X, the token
# X, PIN 1234): every name of the one list (_SECRET_WORDS), and "key" (the key is X). The next word that is not a
# common word of a message is masked (Shareable._said_value). The names of _SAID_AT_ONCE give it straight after them
# (the token X); every other name only after a link that says what it is (the session id is now X, the card number
# will be X), since most of them are everyday words too (the session ended, pass the value).
_SAID_WORDS = re.compile(rf'(?i){_secret_name("s?")}|(?:[\w-]*[-_])?keys?(?:[-_][\w-]*)?')
_SAID_AT_ONCE = re.compile(r'(?i)(?:[\w-]*[-_])?(?:password|passwd|pwd|passphrase|passcode|pw|pin|secret|token|key)s?'
                           r'(?:[-_][\w-]*)?')
# The links that say what a secret word's value is (is, was, now, will be, set, :).
_SAID_IS = set('''is was are were be been being now set equals became become becomes changed updated reset will would
should must can could may might shall -> => = := : - \u2014 \u2013'''.split())
# Between a said secret word and its value: Your password is now X, password changed to X, password -> X.
_SAID_LINKS = set('''is was are were be been being has had have now set to changed change changes became become
becomes updated reset new your my our their his her its the a an this that temporary temp current old initial default
generated still as follows here of for one-time given entered typed provided -> => = := : - — – equals reads read
will would should must can could may might shall going gonna one ones already literally just simply actually really
also probably basically definitely currently temporarily exactly'''.split())
# Words of a message about a secret that are no value of it (press the Enter key to continue, the key icon).
_SAID_PLAIN = set('''continue proceed unlock sign log login logout signin in out up on off submit cancel retry back
next press click tap copy paste reveal hide create rotate regenerate verify use access account accounts user users
admin page form app site screen dialog modal again please then and or but so if you we they it i me us them who what
where how why which with without below above icon body header headers query string env environment variable file
manager vault store stored storage keychain bar window menu setting settings option options code close api
closed keep stay remain remains work works worked sync synced expire'''.split())
# Words after a said secret word that describe it, not give it (Password is required, the token expired, the password
# reset email, token usage, the key point, a missing key prop): nothing in that sentence is masked.
_SAID_DESCRIBED = set('''required incorrect invalid wrong missing empty blank expired expires expiring needed mandatory
optional hidden visible shown valid weak strong too not no never cannot can't won't shouldn't mustn't did does do
doesn't don't didn't isn't wasn't mismatch mismatched rejected refused accepted denied revoked stale unknown null none
undefined ok sent saved field fields input box length policy rules rule requirements requirement strength manager
matches match matched protected entry hint icon button link label placeholder prompt validation check checks error
errors failed failure fails reuse reused rotation rotated refresh refreshed renewal renewed request requested requests
format type types limit limits count must-have usage budget budgets point points prop props violation
violations email emails tab tabs handler handlers shell terminal console least most contain contains
include includes characters chars long longer shorter different unique active inactive ended started enabled
disabled successful succeeded declined approved locked unlocked cleared deleted created expire about'''.split())
# A value is quoted (straight, curly or angle quotes: password: "correct horse", “open sesame”) or a word that holds a
# letter or digit: punctuation after the name (password :: X, password: ... X) links it to its value and is no value.
_QUOTED = r'''"[^"]*"|'[^']*'|\u201c[^\u201d\n]*\u201d|\u2018[^\u2019\n]*\u2019|\u00ab[^\u00bb\n]*\u00bb'''
_WORD_VALUE = r'''(?=[^\s,;&'"`)\]}]*[^\W_])[^\s,;&'"`)\]}\u201c\u2018\u00ab]+'''
_SECRET_FIELD = re.compile(rf'''(?i)(?<![\w-])({_SECRET_NAME})'''
                           rf'''(["'`\]]?\s*(?:=>|:=|::|==|[:=])\s*)(?:{_QUOTED}|{_WORD_VALUE})''')
# A credential linked to its name by an arrow, a bar or a dash, with or without spaces (password->X, token --> X,
# password→X, password—X, password|X). The everyday "pass" (F001: pass → fail) and "key" (key → value) alone are
# no names here; said in a sentence, a "key" is still followed by its value (_said_value).
_SECRET_LINKED = re.compile(rf'''(?i)(?<![\w-])(?!(?:pass|key)(?![\w-]))({_SECRET_NAME})'''
                            r'''(["'`\]]?\s*(?:-+>|=+>|~+>|[\u2192\u21d2\u279c\u2794\u00bb\u2014\u2013|])\s*)'''
                            rf'''(?:{_QUOTED}|{_WORD_VALUE})''')
# A JSON key (or the name of a name/value pair, as a HAR or network log stores headers and form fields) whose value is
# a credential or a submitted secret: masked whole in a shareable export.
# Credential signatures recognised whole (a Bearer value, sk-, gh*_ and AKIA keys, a private key block): what
# ct_core.SECRET_TEXT matched when Shareable was written. ct_core's own SECRET_TEXT now also matches name: value
# pairs, which Shareable masks with its own rules (_SECRET_FIELD, _SECRET_SAID...) that need the name left in place.
_PLACEHOLDER = re.compile(r'<(?:redacted|entered text|value of [A-Za-z_][A-Za-z0-9_]*)>')
_TOKEN_SIGNATURES = re.compile(r'(?i)(Bearer\s+)[\w.\-/+=]+|\b(?:sk-[\w-]{16,}|gh[pousr]_[\w]{20,}|AKIA[A-Z0-9]{16})\b'
                               r'|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----')
_SECRET_KEY_NAME = re.compile(rf'(?i){_SECRET_NAME}|(?:proxy-)?authorization|.*api[-_]?key.*')
# A credential written with a space instead of ':' or '=': an option (--password hunter2, --token abc, -u user:pass),
# a name followed by a value that holds a digit (api_key abc123, X-Api-Key abc123, password is hunter2x) and a
# password joined to -p (mysql -phunter2x).
# A command option that names a credential, or gives a user and password (-u user:pass): its value is a secret.
_SECRET_OPTION_NAME = re.compile(rf'''(?i)--?(?:{_SECRET_NAME})|-u|--user|-p''')
_SECRET_OPTION = re.compile(rf'''(?i)(?<![\w-])(--?(?:{_SECRET_NAME})|-u|--user)(\s+|=)(?!-)(?:{_QUOTED}|[^\s\x00-\x02]+)''')
_SECRET_SPACED = re.compile(rf'''(?i)(?<![\w-])({_SECRET_NAME})(\s+(?:(?:is|was|of|for)\s+)?)'''
                            r'''(?![\u201c\u2018\u00ab])(?=[^\s,;\x00-\x02]*\d)[^\s,;'"`)\]}\x00-\x02]{4,}''')
# "pass=VALUE" and a quoted "pass": VALUE (pass alone is too common a word to take "pass: 3" for a password).
_PASS_FIELD = re.compile(r'''(?i)(?<![\w-])((?:[\w-]*[-_])?pass)(\s*(?:=>|=)\s*|["'`\]]\s*(?:=>|:)\s*)'''
                         rf'''(?:{_QUOTED}|[^\s,;&'"`)\]}}]+)''')
# A secret said in words with "is" or "was" (password is correcthorsebattery, the otp is 482193), whatever its
# letters, after any name of the one list, unless the word after it describes the field or links to the value (password
# is required, invalid, too short; password is now X, which Shareable._said_value takes).
_SECRET_SAID = re.compile(rf'''(?i)(?<![\w-])({_SECRET_NAME})(\s+(?:is|was)\s+)(?!(?:%s)(?![\w-]))'''
                          r'''(?![\u201c\u2018\u00ab])[^\s,;'"`)\]}\x00-\x02]{4,}''' % '|'.join(
                              re.escape(w) for w in sorted(_SAID_DESCRIBED | _SAID_LINKS | {'being', 'correct'}, key=len,
                                                           reverse=True) if w[:1].isalpha()))
# A Basic credential with or without an Authorization label: the base64 of user:password.
_BASIC = re.compile(r'(?i)(?<![\w-])(basic\s+)([A-Za-z0-9+/]{4,}={0,2})(?![\w+/=-])')
_JOINED_PASSWORD = re.compile(r'(?<![\w-])-p(?=[^\s]*[A-Za-z])(?=[^\s]*\d)[^\s\x00-\x02]{4,}')
# A payment card number (13 to 19 digits, spaces or dashes allowed between them) that passes the Luhn check.
_CARD = re.compile(r'(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])')
# A submitted form body whose first value has spaces: name=Jane Doe&card=4111.
_SPACED_FORM = re.compile(r'(?<![\w%])[\w.%\[\]+-]+=[^\s&=]*(?: [^\s&=]+){1,3}(?:&[\w.%\[\]+-]+=[^\s&]*)+(?!\S)')
# Every path segment after a sensitive step (reset, verify, invite, token, auth, magic, confirm, unsubscribe, share,
# download, /s/, /t/), in a URL or any other path (GET /reset/k9Xq2Lm7Pz, POST /api/verify-email/42/abcdef): a
# one-time token, whatever its letters and however many segments it takes. The step's name may be joined to other
# words (verify-email, reset_password, password_resets, magic-link). Only a single segment that is one of the
# product's own landing words (/verify-email/success, /invite/accept, /tokens/new) stays: no token is spelt so.
_TOKEN_SEGMENT = re.compile(r'''(?i)(/(?:(?:[\w-]*[-_])?(?:reset|verify|verification|confirm|confirmation|invite|'''
                            r'''invitation|activate|activation|magic|token|auth|unsubscribe|share|download)s?(?:[-_][\w-]*)?|'''
                            r'''[st])/)([^?#;\s\'"`<>)\]}\\\x00-\x02]+)''')
_TOKEN_KEPT = {'success', 'done', 'complete', 'completed', 'accept', 'accepted', 'decline', 'declined', 'sent', 'new',
               'request', 'requested', 'password', 'email', 'confirm', 'confirmed', 'expired', 'invalid', 'error',
               'failed', 'start', 'callback', 'login', 'logout', 'signin', 'signout'}
# The start of a URL path or fragment that is a machine's folder, not a page: a home (/home/bob/..., /Users/bob/...),
# /root, a temporary or mounted folder or a drive.
_MACHINE_PATH = re.compile(r'^/*(?:home/[^/]+/.|Users/[^/]+/.|root/.|tmp/.|private/(?:var|tmp)/|var/folders/|'
                           r'Volumes/[^/]+/.|mnt/[^/]+/.|media/[^/]+/.|[A-Za-z]:[\\/])')
# Folders a home holds: with the home at the file system root, /Documents/... is the home's, not a page.
_HOME_FOLDERS = {'documents', 'desktop', 'downloads', 'pictures', 'music', 'movies', 'videos', 'library', 'dropbox',
                 'onedrive', 'public', 'templates', '.ssh', '.aws', '.config', '.gnupg', '.kube', '.local', '.cache'}
# Words that may stay in front of a path in its clause: they say what happened to the path, and are no part of a
# private name. Any other word between them and the path (Acme, (Jane, [draft]) may be the start of a folder name
# with spaces, and goes with the path.
_CLAUSE_WORDS = set('''a an the to from in into at on of for with by via as is was were be been being are not no and or
but then while when after before during could couldn't cannot can't can did didn't does doesn't do don't will would
should unable failed fail fails failure error errors warning warn info debug note fatal exception traceback wrote
write writes writing written read reads reading save saved saves saving load loaded loads loading open opened opens
opening see seen check checked checking file files folder directory dir path paths copy copied copying move moved
delete deleted remove removed create created creating found missing exists exist output input upload uploaded
uploading download downloaded downloading sent send sending request response got returned import imported export
exported run running ran step line flow attempt here there it this that its which source destination target log
logs logged stored storing kept skipped ignored such enoent eacces eperm eisdir enotdir eexist lstat stat mkdir
rm cp mv cat cd ls cc gcc clang node python python3 npm npx yarn pnpm git curl wget tar zip unzip mysql psql
compile compiling compiled build building built test tests testing access denied permission permissions retry
retried redirected redirect answered requested fetch fetched get post put patch head options delete
module cannot couldn't resolve resolved resolving require required import imports confirm confirms display displays
displayed show shows shown contains contain enter entered click clicked choose chose select selected expect expected
page profile slow url link title text value trace screenshot recording video report cache config settings data
project dev server local temp browser using used use timeout timed out also only now still again'''.split())
# A JSON key whose values are environment variables, and an environment variable's own name (NAME_WITH_UNDERSCORE).
_ENV_PARENT = re.compile(r'(?i)env|environ(?:ment)?(?:[-_]?var(?:iable)?s)?|env[-_]?vars')
_ENV_NAME = re.compile(r'[A-Z][A-Z0-9]*_[A-Z0-9_]+')
# A JSON key holding a submitted form (a HAR's postData): every value under it is entered text, except a field's
# name and the form's media type.
_FORM_PARENT = re.compile(r'(?i)post[-_]?data|forms?|form[-_]?(?:data|values|fields|body)|submitted|submission')
_FORM_KEPT = {'name', 'mimetype', 'mime_type', 'mime-type', 'content-type', 'content_type', 'contenttype', 'encoding'}
# A JSON key holding URL parameters (a HAR's queryString): their values go, except paging and sorting.
_QUERY_PARENT = re.compile(r'(?i)query[-_]?string|query[-_]?params|query|params|parameters|search[-_]?params')
_SECRET_SHAPES = re.compile(
    r'\beyJ[\w-]{6,}\.[\w-]{6,}\.[\w-]*|'                                  # JSON web token
    r'\b(?:sk|pk|rk)_(?:live|test)_[\w]{8,}|\bsk-[\w-]{16,}|\bgithub_pat_\w{20,}|\bglpat-[\w-]{16,}|'
    r'\bxox[abposr]-[\w-]{10,}|\bAIza[\w-]{30,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bnpm_\w{30,}|'
    r'\b(?=[A-Za-z0-9+=_-]*\d)(?=[A-Za-z0-9+=_-]*[A-Za-z])[A-Za-z0-9+=_-]{32,}')  # any other long key or token
_ENV_ASSIGNMENT = re.compile(r'(?<![\w$-])(\$?\{?[A-Z][A-Z0-9_]{1,}\}?=)(?![\x00-\x02])(?:"[^"]*"|\'[^\']*\'|[^\s;,&]+)')
# A value a browser call echoes in its error: fill("..."), page.fill("#a", "..."), type(...), select_option(...).
_TYPED_CALL = re.compile(r'''(?i)(\b(?:fill|type|press_?sequentially|select_?option|set_?input_?files)\(\s*'''
                         r'''(?:(["'`])(?:(?!\2).)*\2\s*,\s*)?)(["'`])(?:(?!\3).)*\3''')
_EMAIL = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
# Account names too common to identify anyone; replacing them would only blur the text.
_COMMON_ACCOUNTS = {'root', 'user', 'users', 'runner', 'admin', 'ubuntu', 'node', 'app', 'work', 'home', 'test', 'ci',
                    'build', 'builder', 'docker', 'vagrant', 'localhost', 'local'}
_ENV_KEPT = {'TERM', 'COLORTERM', 'LANG', 'LANGUAGE', 'SHELL', 'SHLVL', 'TZ', '_', 'TERM_PROGRAM', 'TERM_PROGRAM_VERSION'}
# An environment variable named like a credential (PGPASSWORD, DB_PASS, STRIPE_SECRET_KEY, PIN): its value is
# removed however short it is. Every name of the one list counts (_SECRET_NAME_ONLY, also USERPW); this pattern only
# adds wider matches for a variable's name (any PASS, PWD, SECRET, TOKEN, AUTH, CREDENTIAL or PRIVATE, a KEY part).
_ENV_SECRET_NAME = re.compile(r'(?i)pass|pwd|secret|token|api_?key|auth|credential|private|(?:^|_)(?:key|pin|otp|cvv|sid)(?:_|$)')
# An environment variable whose value is a URL (a webhook, a database URL): scheme, user, host, path and parameters.
# A loopback host serves several local apps: an environment URL on it masks only URLs on its own port.
_LOOPBACK = re.compile(r'localhost|127(?:\.\d+){3}|\[::1\]|0\.0\.0\.0')
_DEFAULT_PORTS = {'http': '80', 'https': '443', 'ws': '80', 'wss': '443', 'ftp': '21', 'postgres': '5432',
                  'postgresql': '5432', 'mysql': '3306', 'redis': '6379', 'amqp': '5672', 'amqps': '5671',
                  'mongodb': '27017', 'smtp': '25'}
_ENV_URL = re.compile(r'(?i)([a-z][a-z0-9+.-]*://)(?:([^/?#\s@]*)@)?([^/?#\s]*)(.*)')
# The keys that name the other values of their object, in any pair shape: {"name": "Cookie", "value": ...} (HAR),
# {"key": "X-Session-Key", "value": ...} (Postman), {"field": "password", "value": ...}.
_PAIR_NAMES = {'name', 'key', 'field', 'fieldname', 'field_name', 'header', 'header_name', 'headername', 'param',
               'parameter', 'variable', 'var', 'label', 'k'}
# Keys that name their object's other values, in any spelling (paramName, header_name, attribute, data-testid).
_PAIR_NAMER_KEY = re.compile(r'(?i)[\w-]*?(?:name|key|field|header|param|parameter|variable|var|label|attribute|attr|'
                             r'type|id|selector|property|prop|for|input|title|placeholder|testid)|k')
# Keys that hold the value of a pair (value, paramValue, data, text, content).
_PAIR_VALUE_KEY = re.compile(r'(?i)[\w-]*?value|val|v|data|text|content|current|raw|default')
# A JSON key holding a command's arguments as a list.
_ARGV_PARENT = re.compile(r'(?i)(?:[\w-]*[-_])?(?:command|cmd|argv|args|arguments|command[-_]?line|exec)')
# Keys that only describe a "value" next to them: a form control's type, id, selector or property ({"type":
# "password", "value": ...}, {"selector": "#password", "value": ...}). Naming a credential, they mask that value.
_PAIR_MENTIONS = {'type', 'id', 'selector', 'property', 'prop', 'for', 'input', 'title', 'placeholder', 'aria-label',
                  'data-testid', 'testid'}
# The same pair shapes written as text (HTML form markup, a DOM dump, a log of a struct): a value=... with a
# name=..., key: ..., type="..." beside it in the same tag, object or line (<input name="password" value="x">,
# name=password value=x, key: password, value: x), and a two-item tuple or list (['X-Session-Key', 'x']).
_TEXT_PAIR_NAMER = re.compile(r'''(?i)(?<![\w-])["']?(?:%s)["']?\s*(?:=>|[:=])\s*(["']?)([^\s"'<>,;=)\]}]+)\1''' % '|'.join(
    re.escape(n) for n in sorted(_PAIR_NAMES | _PAIR_MENTIONS, key=len, reverse=True)))
_TEXT_PAIR_VALUE = re.compile(r'''(?i)(?<![\w-])(["']?value["']?\s*(?:=>|[:=])\s*)("[^"]*"|'[^']*'|[^\s,;&'"`<>)\]}]+)''')
_TEXT_PAIR_TUPLE = re.compile(r'''([(\[]\s*(["'])([^"'\n]{1,64})\2\s*,\s*)("[^"]*"|'[^']*')(?=\s*[)\]])''')
SHAREABLE_CLASSES = (
    ('path', 'local paths: home, project and other folders and file names, with spaces, brackets, quotes or any letters'),
    ('name', 'the local user name, machine name and project folder name'),
    ('env', 'environment variable values'),
    ('credential', 'Authorization headers, cookies, API keys, session tokens, passwords and other credentials'),
    ('entered', 'text typed into the page and other submitted form values'),
    ('parameter', 'URL user names, passwords and parameter values (other than paging and sorting)'),
    ('email', 'email addresses'),
    ('capture', 'screenshots, recordings, traces and inline images (counted, never named, linked or included)'))


def _decoded(text):
    """Text with its percent-encoding undone as often as it was applied (%252F is a / encoded twice)."""
    for _ in range(8):
        plain = unquote(text)
        if plain == text:
            break
        text = plain
    return text


def _luhn(digits):
    total = 0
    for n, d in enumerate(reversed(digits)):
        d = int(d) * (2 if n % 2 else 1)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


class Shareable:
    """Removes private details from text for a shareable export (see SHAREABLE_CLASSES), counting what it removed."""

    def __init__(self, root, typed=(), keys=(), patterns=(), captures=()):
        self.keys, self.patterns, self.words_held = keys, patterns, set()
        self.removed = {kind: 0 for kind, _ in SHAREABLE_CLASSES}
        # Capture names (F001/trace.zip) and their file names (trace.zip); typed text (a short value only as a whole
        # word); the values of this environment's variables (not its paths, which go as paths).
        captures = {n for name in captures for n in (name, Path(name).name)}
        typed = {v for v in typed if isinstance(v, str) and len(v.strip()) >= 2}
        # A value whose variable is named like a credential goes however short (PGPASSWORD=hunt3r), as a whole word
        # when it is short. A URL value keeps only its scheme and host: its user, path and parameters may be the
        # secret (a webhook such as https://hooks.example/services/T0/B0/abc...).
        # Such a URL is also matched in any other spelling (Shareable._env_host): every URL on its host (on a
        # loopback host, on its port) has its path and parameters masked, its path alone (POST /services/T0/B0/abc...) goes, and so do its
        # password and its long path segments wherever they stand.
        env, env_urls, env_paths, self.env_hosts = set(), {}, set(), set()
        for k, v in os.environ.items():
            if k in _ENV_KEPT or k.startswith('LC_') or v.lower() in _COMMON_ACCOUNTS:
                continue
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in '"\'':  # as an --env-file keeps it: "https://..."
                v = v[1:-1].strip()
            url = _ENV_URL.fullmatch(v)
            if url:
                if url.group(2) is not None or url.group(4).strip('/'):
                    env_urls[v] = f'{url.group(1)}{url.group(3)}/<redacted>'
                    self.env_hosts.add(self._env_host(url.group(1), url.group(3)))
                    userinfo = url.group(2) or ''
                    if ':' in userinfo and len(userinfo.split(':', 1)[1]) >= 4:
                        env.add(unquote(userinfo.split(':', 1)[1]))
                    path = re.sub(r'/{2,}', '/', re.split(r'[?#]', url.group(4))[0]).strip('/')
                    if len(path) >= 8:
                        env_paths.add(path)
                    env |= {part for part in re.split(r'[/?#&=]+', url.group(4)) if len(part) >= 12}
                continue
            if re.match(r'[/~.\\]|[A-Za-z]:[\\/]', v) or ':/' in v:
                continue
            if (len(v) >= 8 and re.search(r'[A-Za-z]', v)) or (len(v.strip()) >= 4 and (
                    _ENV_SECRET_NAME.search(k) or _SECRET_NAME_ONLY.fullmatch(k))):
                env.add(v)

        def any_of(values, word=lambda v: False):
            alternatives = [rf'(?<!\w){re.escape(v)}(?!\w)' if word(v) else re.escape(v)
                            for v in sorted(values, key=len, reverse=True)]
            return re.compile('|'.join(alternatives)) if alternatives else None
        self.known = [(kind, pattern, shown) for kind, pattern, shown in (
            ('path', any_of(captures), '<private capture>'),
            ('entered', any_of(typed, lambda v: len(v) < 6), '<entered text>'),
            ('env', any_of(env_urls), lambda m: env_urls[m.group(0)]),
            ('env', re.compile('(?i)' + '|'.join(r'(?<![\w.:/%-])/+' + '/+'.join(map(re.escape, p.split('/'))) + r'/*(?![\w.-])'
                                        for p in sorted(env_paths, key=len, reverse=True))) if env_paths else None,
             '/<redacted>'),
            ('env', any_of(env, lambda v: len(v) < 8), '<redacted>')) if pattern]
        home = Path.home()
        names = {('<user>', n) for n in (home.name, os.environ.get('USER'), os.environ.get('LOGNAME'),
                                          os.environ.get('USERNAME')) if n}
        with contextlib.suppress(Exception):
            import getpass
            names.add(('<user>', getpass.getuser()))
        with contextlib.suppress(Exception):
            import socket
            host = socket.gethostname()
            names |= {('<host>', host), ('<host>', host.split('.')[0])}
        names.add(('<project>', Path(root).resolve().name))
        kept = sorted({(label, n) for label, n in names if len(n) >= 2 and n.lower() not in _COMMON_ACCOUNTS},
                      key=lambda item: len(item[1]), reverse=True)
        # A name ends at any letter or digit: bob-laptop and bob_backup hold the user name bob.
        self.names = [(label, re.compile(rf'(?i)(?<![A-Za-z0-9]){re.escape(n)}(?![A-Za-z0-9])')) for label, n in kept]
        # In a URL a name ends at any letter or digit: bob-laptop.local, /users/bob/, %2Fbob.
        self.url_names = [(label, re.compile(rf'(?i)(?:(?<=%2[Ff])|(?<![A-Za-z0-9])){re.escape(n)}(?![A-Za-z0-9])'))
                          for label, n in kept]
        # The home and project themselves: a one-segment one (HOME=/al) is no route.
        self.places = {str(p) for base in (home, Path(root)) for p in (base, base.resolve()) if p != p.parent}
        # A home at the file system root (HOME=/): a file directly in it (/Final Report.pdf) is no route.
        self.home_root = any(p == p.parent for p in (home, home.resolve()))
        # The folder the home sits in (/Users for /Users/al), when it is not the root: a request path under it
        # (POST /Users/alice/...) is a sibling home's file, not a page.
        self.homes = {str(p.parent) for p in (home, home.resolve()) if p != p.parent and p.parent != p.parent.parent}

    @staticmethod
    def _env_host(scheme, host):
        """A URL's host and port as an environment URL is compared: letter case, a user and a default port ignored."""
        scheme = scheme.lower().rstrip(':/')
        host = host.rsplit('@', 1)[-1].lower().rstrip('.')
        name, _, port = host.rpartition(':') if re.search(r':\d+$', host) else (host, '', '')
        return name, port or _DEFAULT_PORTS.get(scheme)

    def _hold(self, held, shown, mark='\x00'):
        """A placeholder for text already decided; mark \\x01 also ends a clause (a kept URL)."""
        held.append(shown)
        return f'{mark}{len(held) - 1}{mark}'

    def _count(self, kind, n=1):
        self.removed[kind] += n

    def _sub(self, pattern, held, kind, replace, text):
        def one(m):
            self._count(kind)
            return self._hold(held, replace(m) if callable(replace) else replace)
        return pattern.sub(one, text)

    def _named(self, pattern, held, text):
        """A credential written after its name (password: x, --token x): the value goes. The name is held with it,
        and _said_value still sees it, so a passphrase going on after it goes too."""
        def one(m):
            self._count('credential')
            if re.fullmatch(r'[a-z]+', m.group(0)[m.end(2) - m.start():].strip('\'"\u201c\u201d\u2018\u2019\u00ab\u00bb')):
                self.words_held.add(len(held))  # a lowercase word: maybe the first of a passphrase
            return self._hold(held, m.group(1) + m.group(2) + '<redacted>')
        return pattern.sub(one, text)

    def _query(self, query, held, kind='parameter'):
        """A URL's parameters (or a form body) with every value but paging and sorting removed."""
        parts = []
        for pair in re.split(r'([&;])', query):
            if pair in ('&', ';') or '=' not in pair:
                parts.append(pair)
                continue
            name, value = pair.split('=', 1)
            if name.lower() in _PLAIN_PARAMS and re.fullmatch(r'[\w.,:+-]*', value):
                parts.append(pair)
            else:
                self._count(kind)
                parts.append(f'{name}=<redacted>')
        return ''.join(parts)

    def _in_place(self, text):
        """Whether text holds the home or project folder (or a folder whose name goes on from one), in any case."""
        folded = _decoded(text).lower()
        return any(place.lower() in folded for place in self.places)

    def _url(self, m, held):
        """A web address: its host and the page path stay; user, password, parameter values, one-time tokens and
        the user or machine name go. A path or fragment that is a local folder (a dev server showing a file, a
        percent-encoded path) becomes <local path>, held with mark \\x02 so the rest of its clause goes with it."""
        url = m.group(0)
        trail = ''
        while url and url[-1] in _CLOSERS:
            url, trail = url[:-1], url[-1] + trail
        scheme, rest = url.split('://', 1)
        host, sep, tail = re.match(r'([^/?#]*)(.?)(.*)', rest).groups()
        if '@' in host:
            self._count('parameter')
            host = '<redacted>@' + host.rsplit('@', 1)[1]
        tail = sep + tail
        name, port = self._env_host(scheme, host)
        if any(name == known and (port == known_port or None in (port, known_port) or not _LOOPBACK.fullmatch(name))
               for known, known_port in self.env_hosts) and tail.strip('/'):
            # The host of an environment URL (a webhook, a database): its path and parameters may be the secret.
            self._count('env')
            return self._hold(held, f'{scheme}://{host}/<redacted>', '\x01') + trail
        path, _, fragment = tail.partition('#')
        path, has_query, query = path.partition('?')
        for label, pattern in self.url_names:  # the user or machine name in a host (bob-laptop.local)
            host = self._sub(pattern, held, 'name', label, host)
        if '/@fs/' in path:  # a dev server serving a file from the disk: the path after /@fs is local
            self._count('path')
            return self._hold(held, f'{scheme}://{host}{path[:path.index("/@fs/") + 4]}<local path>', '\x02') + trail
        if any(self._local_part(part) for part in (path, fragment)):  # a local server showing a local file
            self._count('path')
            return self._hold(held, f'{scheme}://{host}/<local path>', '\x02') + trail
        path = self._page(path, held)
        shown = f'{scheme}://{host}{path}' + (f'?{self._query(query, held)}' if has_query else '')
        if fragment:
            route, has_query, query = fragment.partition('?')
            if '=' in route:
                route, has_query, query = '', '', fragment
            shown += '#' + self._page(route, held) + (f'?{self._query(query, held)}' if has_query or query else '')
        return self._hold(held, shown, '\x01') + trail

    def _token(self, m):
        """The path after a sensitive step (see _TOKEN_SEGMENT): every segment masked, whatever its characters."""
        if m.group(2).rstrip('/').lower() in _TOKEN_KEPT:
            return m.group(0)
        self._count('credential')
        return m.group(1) + '<redacted>'

    def _local_part(self, part):
        """Whether a URL path or fragment is a local folder: the home or project, a machine folder (/home/bob/...,
        /Users/bob/..., C:/...) or a path encoded twice (%252F), in any spelling."""
        if re.search(r'(?i)%25', part):
            return True
        plain = _decoded(part)
        return self._in_place(plain) or bool(_MACHINE_PATH.match(plain.replace('\\', '/')))

    def _page(self, path, held):
        """A page path of a URL (or a fragment route): matrix parameters (;jsessionid=...), one-time tokens after a
        reset or verify step, the user or machine name, secrets and email addresses removed."""
        path = re.sub(r';([^/]*)', lambda p: ';' + self._query(p.group(1), held), path)
        path = _TOKEN_SEGMENT.sub(self._token, path)
        for label, pattern in self.url_names:
            path = self._sub(pattern, held, 'name', label, path)
        path = _SECRET_SHAPES.sub(lambda t: (self._count('credential'), '<redacted>')[1], path)
        return _EMAIL.sub(lambda t: (self._count('email'), '<email>')[1], path)

    def _words(self, text, held, steps=False):
        """Words with a /: kept routes and plain words stay; from the first word of a clause that holds a path, the
        rest of that clause is one <local path>. A path's clause goes on across "; " and " | " until its name visibly
        ended (_ended), since a file or folder name may hold them too."""
        spans = self._clauses(text)
        out, last, i = [], 0, 0
        while i < len(spans):
            start, end = spans[i]
            if self._paths(text[start:end], steps):
                while (i + 1 < len(spans) and not text[spans[i][1]:spans[i + 1][0]].startswith('\x01')
                       and not self._ended(text[spans[i][0]:spans[i][1]], text[spans[i + 1][0]:spans[i + 1][1]], steps)):
                    i += 1
                end = spans[i][1]
            out.append(text[last:start])
            out.append(self._clause(text[start:end], held, steps))
            last = end
            i += 1
        out.append(text[last:])
        return ''.join(out)

    def _ended(self, before, after, steps):
        """Whether a path's name ended at the "; " or " | " between before and after: the words before it end like a
        file name (x.txt), and the words after it are not the rest of one (Budget.xlsx; Q3 plan.pdf could be one
        name) unless they hold a path of their own."""
        if not _FILE_END.search(before.rstrip()):
            return False
        return bool(self._paths(after, steps)) or not _FILE_END.search(after.rstrip())

    @staticmethod
    def _clauses(text):
        spans, start = [], 0
        for m in _CLAUSE_END.finditer(text):
            spans.append((start, m.start()))
            start = m.end()
        spans.append((start, len(text)))
        return spans

    @staticmethod
    def _slashy(word):
        """Whether a word may be a path: it holds a / or a \\ anywhere (either slash, out\\Final, ..\\Acme, a folder
        written with a trailing backslash, Merger\\, or one before a space, out\\ Final), or one encoded. Only a
        backslash before a colon or a double quote, which no Windows file name holds (.md\\:flex, say \\"hi\\"), is not,
        unless it ends a quoted folder name ("Acme Merger\\")."""
        return ('/' in word or '\x02' in word or bool(re.search(r'\\(?![":])', word))
                or bool(re.search(r'[^\W_]\\"[^\w"\\]*$', word) and not re.match(r'[(\[{<]*\\"', word))
                or bool(re.match(r'''[(\[{<"'`=]*(?:[A-Za-z]:\\|\\\\|~\\)''', word))
                or bool(re.search(r'(?i)%(?:25)*(?:2f|5c)', word)))

    def _paths(self, clause, steps=False):
        """The words of a clause that are not safe to show, with whether each follows an HTTP method."""
        words = list(re.finditer(r'\S+', clause))
        after_method = {w.start() for before, w in zip(words, words[1:]) if _HTTP_METHOD.fullmatch(before.group(0))}
        found = []
        for n, w in enumerate(words):
            if self._slashy(w.group(0)) and not self._plain(w.group(0), w.start() in after_method, steps,
                                                             [x.group(0) for x in words[n + 1:]]):
                found.append(w)
        return found

    def _plain(self, word, request=False, steps=False, rest=()):
        """Whether a word with a / is safe to show: a mime type, a ratio, a one-segment /route or, right after an HTTP
        method (GET /api/users/42), a request path; never the home or project folder itself. In a configured step
        (steps) every /route is a page of the product, but the home or project, a ~/ or drive path or a file: URL
        is not."""
        # A one-time token already removed from a request path (GET /reset/<redacted>) leaves it a request path.
        core = word.replace('<redacted>', 'redacted').lstrip(_OPENERS)
        while core and core[-1] in _CLOSERS:
            core = core[:-1]
        if '\x02' in core or re.search(r'(?i)%25', core):  # a URL showing a local file; a path encoded twice
            return False
        core = _decoded(core)
        if _PLAIN_SLASH.fullmatch(core):
            return True
        if steps:
            begin = _PATH_START.search(core)
            tail = core[begin.start():] if begin else core
            return not (self._in_place(core) or re.match(r'(?:~|[A-Za-z]:|\\\\)', tail) or 'file:' in core.lower())
        path = core.split('?')[0]
        if any(path == place or path.startswith(place.rstrip('/') + '/') for place in self.places):
            return False
        if _MACHINE_PATH.match(path) or any(path.startswith(folder + '/') for folder in self.homes):
            return False  # a home (this one's sibling or any /home/x/...), /root, /tmp or a drive
        # With the home at the root, /Final Report.pdf, /secrets.env and /Documents/... are the home's files.
        in_home = self.home_root and path != '/' and (
            any(_FILE_END.search(w) for w in (path, *rest)) or path.strip('/').split('/')[0].lower() in _HOME_FOLDERS)
        if request:  # a request path, unless a spaced file name goes on after it (GET /Final Report.pdf)
            return bool(_REQUEST_PATH.fullmatch(core)) and not in_home and not (rest and _FILE_END.search(rest[0]))
        if not _ROUTE_WORD.fullmatch(core):
            return False
        # /secrets.env and "/Final Report.pdf" end like a file name: a file at the root, not a page.
        return not (in_home or (path != '/' and _FILE_END.search(path)) or (rest and _FILE_END.search(rest[0])))

    def _clause(self, clause, held, steps=False):
        found = self._paths(clause, steps)
        if not found:
            # Routes only: show them, without their parameter values.
            for w in reversed([w for w in re.finditer(r'\S+', clause) if self._slashy(w.group(0))]):
                head, mark, query = w.group(0).partition('?')
                if mark:
                    trail = len(query) - len(query.rstrip(_CLOSERS))
                    query, trail = (query[:-trail], query[-trail:]) if trail else (query, '')
                    clause = clause[:w.start()] + head + mark + self._query(query, held) + trail + clause[w.end():]
            return clause
        first = found[0]
        word = first.group(0)
        stop = len(clause.rstrip())
        if '\x02' in word:  # a URL showing a local file: shown as host/<local path>; the rest of the clause goes
            return clause[:first.start()] + word[:word.rindex('\x02') + 1] + clause[stop:]
        # The words in front of a path back to the last word that says what happened to it (wrote, see, saved to)
        # may be the start of a folder name with spaces (Acme Merger Plan/..., Client (Jane Doe)/...): they go too.
        cut = None
        words = list(re.finditer(r'\S+', clause[:first.start()]))
        for n, w in enumerate(words):
            if not self._said(w.group(0), words[n - 1].group(0) if n else ''):
                cut = w.start()
                break
        if cut is not None:
            self._count('path')
            return clause[:cut] + self._hold(held, '<local path>') + clause[stop:]
        begin = _PATH_START.search(word)
        prefix = _PATH_PREFIX.match(word[:begin.start()] if begin else '').group(0) if begin else ''
        if begin is None or len(prefix) != begin.start():
            prefix = word[:len(word) - len(word.lstrip(_OPENERS))]
        self._count('path')
        return clause[:first.start() + len(prefix)] + self._hold(held, '<local path>') + clause[stop:]

    @staticmethod
    def _said(word, before):
        """Whether a word in front of a path is safe to show: a common word of a message (see _CLAUSE_WORDS), an
        HTTP method, a text already decided (a kept URL, <redacted>), a label such as Error: or F001:, or the number
        of a step or line."""
        if re.fullmatch(r'[\x00\x01]\d+[\x00\x01][,:;]?', word):
            return True
        if re.fullmatch(r'[\w.:-]*[A-Za-z][\w.-]*:', word):  # a label: Error:, page.goto:, denied:, to:
            return True
        if re.fullmatch(r'(?:\w+::)?[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+:?|[.#][A-Za-z][\w-]*', word):
            return True  # an error code (net::ERR_FILE_NOT_FOUND) or a configured selector (.toast, #password)
        core = word.lstrip('"\'`\u201c\u2018').rstrip(':,')
        if core.lower() in _CLAUSE_WORDS or _HTTP_METHOD.fullmatch(core) or re.fullmatch(r'F\d{3,}', core):
            return True
        return bool(re.fullmatch(r'\d+', core)) and before.rstrip(':,').lower() in ('step', 'line', 'attempt', 'flow')

    def text(self, value, paths=True, keep=(), collapse=True):
        """Shareable text. paths=False is for a configured step, whose /route is a page of the product
        (/home/dashboard, /users/42), not a file: only the home, project, ~/, drive and file: paths go. keep lists
        the journey's own routes, which stay as they are where they stand as a word of their own."""
        lines = [' '.join(str(value).split())] if collapse else str(value).split('\n')
        return '\n'.join(self._line(line, paths, keep) for line in lines)

    def _line(self, text, paths, keep):
        held, self.words_held = [], set()
        # What an earlier step already masked (a HAR or console value, a typed value) stays as it is.
        text = self._json_in_text(text, held)
        text = _PLACEHOLDER.sub(lambda m: self._hold(held, m.group(0)), text)
        for kind, pattern, shown in self.known:
            text = self._sub(pattern, held, kind, shown, text)
        text = self._sub(_DATA_URL, held, 'capture', '<inline file>', text)
        text = self._sub(_TYPED_CALL, held, 'entered', lambda m: f'{m.group(1)}{m.group(3)}<entered text>{m.group(3)}', text)
        text = self._sub(_HEADER, held, 'credential', lambda m: (m.group(1) or m.group(3)) + (m.group(2) or m.group(4))
                         + '<redacted>', text)
        text = _TEXT_PAIR_VALUE.sub(lambda m: self._text_pair(m, held), text)
        text = _TEXT_PAIR_TUPLE.sub(lambda m: self._text_pair(m, held, m.group(3)), text)
        text = _FORM_BODY.sub(lambda m: self._hold(held, self._query(m.group(0), held, 'entered')), text)
        text = _SPACED_FORM.sub(lambda m: self._hold(held, self._query(m.group(0), held, 'entered')), text)
        text = self._named(_SECRET_FIELD, held, text)
        text = self._named(_SECRET_LINKED, held, text)
        text = self._named(_PASS_FIELD, held, text)
        text = _BASIC.sub(lambda m: self._basic(m, held), text)
        text = self._sub(_TOKEN_SIGNATURES, held, 'credential', '<redacted>', text)
        text = self._sub(_SECRET_SHAPES, held, 'credential', '<redacted>', text)
        text = self._named(_SECRET_OPTION, held, text)
        text = self._named(_SECRET_SPACED, held, text)
        text = self._named(_SECRET_SAID, held, text)
        text = self._sub(_JOINED_PASSWORD, held, 'credential', '-p<redacted>', text)
        text = _CARD.sub(lambda m: (self._count('entered'), self._hold(held, '<entered text>'))[1]
                         if _luhn(re.sub(r'\D', '', m.group(0))) else m.group(0), text)
        text = self._sub(_ENV_ASSIGNMENT, held, 'env', lambda m: m.group(1) + '<redacted>', text)
        text = _WEB_URL.sub(lambda m: self._url(m, held), text)
        text = self._sub(_EMAIL, held, 'email', '<email>', text)
        # A one-time token in any other path (GET /reset/k9Xq2Lm7Pz): shown as /reset/<redacted>.
        text = _TOKEN_SEGMENT.sub(self._token, text)
        text = self._said_value(text, held)
        # A journey's own route, standing as a word of its own (not inside a path such as "Projects (2024)/settings
        # backup.json"). It does not end a clause: after a path, it may be the rest of that path's name.
        for route in sorted(keep, key=len, reverse=True):
            text = re.sub(rf'''(?:(?<!\S)|(?<=[(\[{{<"'`])(?<!\S[(\[{{<"'`])){re.escape(route)}(?![\w/.-])''',
                          lambda m: self._hold(held, m.group(0)), text)
        text = self._words(text, held, steps=not paths)
        for label, pattern in self.names:
            text = self._sub(pattern, held, 'name', label, text)
        text = redact(text, self.keys, self.patterns)
        for _ in range(3):  # a held text may itself hold another
            text = re.sub(r'([\x00-\x02])(\d+)\1', lambda m: held[int(m.group(2))], text)
        return re.sub(r'[\x00-\x02]', '', text)

    def _said_value(self, text, held):
        """A secret said in a sentence (Your password is now X, password changed to X, the password is "correct
        horse", token X in body): after a word of _SAID_WORDS, the next word in the same sentence that is not a link
        (_SAID_LINKS) or a common word of a message is masked, quoted or not, whatever its letters, and so are the
        plain lowercase words straight after it (a passphrase: correct horse battery). After a link such as "is" or
        "to", the next value is masked again. A sentence where a describing word (_SAID_DESCRIBED: required, expired)
        comes first keeps its words. A name not in _SAID_AT_ONCE (session id, card number, otp) is
        followed by its value only after a link of _SAID_IS (the session id is now X). After a plural name (passwords
        are A and B), every value of a list (, and, or) goes. The sentence ends at . ! ? or a bar, not at "; ", since
        "password was reset; new one is X" goes on about the same secret."""
        words = list(re.finditer(r'''(?<!\S)(?:"[^"\n]*"|'[^'\n]*'|\u201c[^\u201d\n]*\u201d|\u2018[^\u2019\n]*\u2019|'''
                                 r'''\u00ab[^\u00bb\n]*\u00bb)(?=[^\w]|$)|\S+''', text))
        masked, n = {}, 0
        while n < len(words):
            core = words[n].group(0).strip('''"'`\u201c\u201d\u2018\u2019()[]{}<>.,;:!?*''')
            n += 1
            # A name and value already removed together (password: <redacted>): what follows may be more of it.
            given = self._given(core, held)
            if given:
                state = 'after' if int(re.search(r'\d+', core).group(0)) in self.words_held else 'idle'
                trigger = given.group(1)
            elif _SAID_WORDS.fullmatch(core) and not (core.lower() == 'key' and words[n - 1].group(0).endswith(':')
                                                      and re.search(r'(?i)(?<![\w-])value\s*[:=]', text)):
                # (a "key:" beside a "value:" names a pair, key: theme, value: dark; _text_pair)
                state = self._said_state(core, words[n - 1].group(0))
                trigger = core
            else:
                continue
            listing = bool(re.search(r'(?i)[^s]s$', trigger))
            found = False
            seen = 0
            while n < len(words) and seen < 16:
                word = words[n].group(0)
                seen += 1
                if re.search(r'[\x00\x02]|<(?:redacted|entered text|local path)>', word):  # a value already removed
                    if self._given(word.strip('''"'`\u201c\u201d\u2018\u2019()[]{}<>.,;:!?*'''), held):
                        break  # a name and value removed together: the sentence about it starts here
                    state = 'idle'
                    n += 1
                    if re.search(r'''[.!?;|]["'\u201d\u2019)]*$''', word):
                        break
                    continue
                bare = word.strip('''"'`\u201c\u201d\u2018\u2019\u00ab\u00bb()[]{}<>.,;!?*''')
                low = bare.lower().rstrip(':')
                quoted = word[:1] in '''"'\u201c\u2018\u00ab''' and len(word) > 1
                if not quoted and state in ('seek', 'link') and not re.search(r'[^\W_]', word):
                    n += 1  # an arrow, bar, ellipsis or other mark (password -> X, | password | X |): a link
                    continue
                if _SAID_WORDS.fullmatch(low):
                    state = self._said_state(low, word)  # another secret word: its own value follows
                    listing = listing or bool(re.search(r'[^s]s$', low))
                    seen = 0
                elif '\x01' in word:
                    pass
                elif not quoted and low in _SAID_DESCRIBED:
                    break  # the rest of the sentence describes the secret
                elif state == 'link':
                    # An everyday name (session, card, pass) gives its value only after a link that says what it is.
                    if not quoted and (low in _SAID_IS or word.endswith((':', '='))):
                        state = 'seek'
                    elif quoted or not (low in _SAID_LINKS or low in _CLAUSE_WORDS or low in _SAID_PLAIN
                                        or low in ('id', 'ids', 'number', 'numbers', 'no', 'value', 'values')):
                        break
                elif listing and found and not quoted and low in ('and', 'or', '&', 'plus'):
                    state = 'seek'  # passwords are A and B
                elif not quoted and (low in _SAID_LINKS or not low):
                    state = 'seek'
                elif not quoted and (low in _CLAUSE_WORDS or low in _SAID_PLAIN):
                    state = 'idle' if state == 'after' else state
                elif state == 'seek' or (state == 'after' and re.fullmatch(r'[a-z]+', bare)):
                    # After a lowercase word, the plain lowercase words straight after it may be more of a passphrase.
                    masked[n] = bare
                    found = True
                    state = 'after' if re.fullmatch(r'[a-z]+', bare) else 'idle'
                    if listing and word.endswith(','):
                        state = 'seek'  # passwords are A, B and C
                else:
                    state = 'idle'
                n += 1
                if re.search(r'''[.!?|]["'\u201d\u2019)]*$''', word) and not quoted or word == '|':
                    break  # the end of the sentence
        if not masked:
            return text
        out, last = [], 0
        for n, bare in sorted(masked.items()):
            w = words[n]
            start = w.start() + w.group(0).index(bare) if bare else w.start()
            self._count('credential')
            out += [text[last:start], self._hold(held, '<redacted>')]
            last = start + len(bare)
        return ''.join(out) + text[last:]

    @staticmethod
    def _given(core, held):
        """The name of a secret word held with its value (password: <redacted>), for _said_value."""
        given = re.fullmatch(r'\x00(\d+)\x00', core)
        given = given and re.match(r'''["'`]?([\w.-]+)''', held[int(given.group(1))])
        return given if given and _SAID_WORDS.fullmatch(given.group(1)) else None

    @staticmethod
    def _said_state(name, word):
        """Where a sentence stands after a secret word: a name of _SAID_AT_ONCE, or one written with a colon or an
        equals sign (Session: X), is followed by its value at once; any other name first needs a link (_SAID_IS)."""
        return 'seek' if _SAID_AT_ONCE.fullmatch(name.rstrip(':=')) or word.endswith((':', '=')) else 'link'

    def _json_in_text(self, text, held):
        """Each JSON object or array written inside text (a log line, a string in a .json file such as a HAR's
        response text) cleaned as JSON (value), so a credential under any key or in any pair shape goes as it would
        in a .json file. One that value leaves unchanged is shown as written."""
        decoder = json.JSONDecoder(strict=False)
        out, last, tries = [], 0, 0
        for m in re.finditer(r'[{\[](?=\s*["{\[\]}\d-])', text):
            if m.start() < last or tries >= 200:  # at most 200 failed tries a line, however long it is
                continue
            try:
                found, end = decoder.raw_decode(text, m.start())
            except ValueError:
                tries += 1
                continue
            if not isinstance(found, (dict, list)) or not found:
                continue
            cleaned, span = self.value(found), text[m.start():end]
            if cleaned != found:
                separators = (', ' if re.search(r',\s', span) else ',', ': ' if re.search(r':\s', span) else ':')
                span = json.dumps(cleaned, ensure_ascii=False, separators=separators)
            out += [text[last:m.start()], self._hold(held, span)]
            last = end
        return ''.join(out) + text[last:]

    def _names_secret(self, name):
        """Whether a pair's name, label or selector names a credential, written any way: #password, API key,
        input[name="password"], X-Session-Key."""
        plain = re.sub(r'[^A-Za-z0-9]+', '_', name).strip('_')
        return bool(plain) and (self._secret_key(plain) or self._secret_key(name.strip()))

    def _text_pair(self, m, held, name=None):
        """A value written as text in a pair shape whose name is a credential's: the value goes. Without a name (a
        value=...), the names beside it in the same tag, object or line are looked at."""
        if name is None:
            line, start, end = m.string, m.start(), m.end()
            low = max(line.rfind(c, 0, start) for c in '<{\n') + 1
            high = min([i for i in (line.find(c, end) for c in '>}\n') if i >= 0] or [len(line)])
            near = line[max(low, start - 200):start] + ' ' + line[end:min(high, end + 200)]
            if not any(self._names_secret(n.group(2)) for n in _TEXT_PAIR_NAMER.finditer(near)):
                return m.group(0)
        elif not self._names_secret(name):
            return m.group(0)
        self._count('credential')
        value = m.group(m.lastindex)
        quote = value[0] if value[:1] in ('"', "'") else ''
        return m.group(1) + quote + self._hold(held, '<redacted>') + quote

    def _basic(self, m, held):
        """A Basic credential (Basic dXNlcjpodW50ZXIy) masked when its base64 holds user:password."""
        token = m.group(2)
        try:
            plain = base64.b64decode(token + '=' * (-len(token) % 4), validate=True)
        except (ValueError, binascii.Error):
            return m.group(0)
        if b':' not in plain:
            return m.group(0)
        self._count('credential')
        return m.group(1) + self._hold(held, '<redacted>')

    def _secret_key(self, name):
        return bool(SECRET_KEY.search(name) or _SECRET_KEY_NAME.fullmatch(name) or name.lower() in self.keys)

    def value(self, value, env=False, form=False, query=False, argv=False):
        """A JSON value for a shareable export: the value of a credential key (or of a name/value pair naming one, as
        a HAR stores headers and form fields), of an environment variable, every value of a submitted form (but its
        fields' names) and of URL parameters (but paging and sorting) masked whole, and every other string and key
        cleaned as text. What it masks is counted like the text it removes."""
        scalar = not isinstance(value, (dict, list, bool, type(None)))
        if isinstance(value, dict):
            lowered = {str(k).lower(): k for k in value}
            # The keys that name the "value" of a name/value pair (name, key, field, ...), for URL parameters.
            namers = {k for k in value if str(k).lower() in _PAIR_NAMES and isinstance(value[k], str)}
            name = next((value[k] for k in value if k in namers), None)
            pair = lowered.get('value') if isinstance(name, str) else None
            # Default-deny: a member whose value names a credential, under any key ({"paramName": "token"},
            # {"attribute": "password"}, {"name": "Api Key"}, {"header": {"name": "Cookie"}}), makes every other
            # value of its object masked whole, whatever the pair shape. One that only mentions a credential
            # ("Type the password", or a small object naming one, {"label": "Password", "action": "fill"}) masks
            # every other plain value of its object, under any key ({"step": "Fill in password", "input": ...}),
            # except a name, id or title beside it and a status ({"status": "passed"}).
            strong, mentions = self._pair_names(value)
            mention = bool(mentions)
            # A URL parameter given as a name/value pair: its value goes unless it pages or sorts.
            query_pair = pair if query and pair is not None and not (
                name.lower() in _PLAIN_PARAMS and re.fullmatch(r'[\w.,:+-]*', str(value.get(pair)))) else None
            out = {}
            for k, v in value.items():
                key = k if isinstance(k, str) else str(k)
                leaf = not isinstance(v, (dict, list, bool, type(None)))
                if ((strong and k not in strong and not isinstance(v, (bool, type(None))))
                        or (mention and _PAIR_VALUE_KEY.fullmatch(key) and not isinstance(v, (bool, type(None))))
                        or (mention and leaf and k not in mentions and not self._beside_mention(key, v))
                        or self._secret_key(key)):
                    self._count('credential')
                    shown = '<redacted>'
                elif form and leaf and key.lower() not in _FORM_KEPT:
                    self._count('entered')
                    shown = '<entered text>'
                elif (env or _ENV_NAME.fullmatch(key)) and leaf:
                    self._count('env')
                    shown = '<redacted>'
                elif query and leaf and (k == query_pair or (pair is None and not (
                        key.lower() in _PLAIN_PARAMS and re.fullmatch(r'[\w.,:+-]*', str(v))))):
                    self._count('parameter')
                    shown = '<redacted>'
                else:
                    shown = self.value(v, env or bool(_ENV_PARENT.fullmatch(key)),
                                       (form and key.lower() not in _FORM_KEPT) or bool(_FORM_PARENT.fullmatch(key)),
                                       not form and bool(_QUERY_PARENT.fullmatch(key)), bool(_ARGV_PARENT.fullmatch(key)))
                name_shown = self.text(k, collapse=False) if isinstance(k, str) else k
                while name_shown in out:
                    name_shown = f'{name_shown} (again)'
                out[name_shown] = shown
            return out
        if isinstance(value, list):
            # A two-item pair stored as a list (["X-Session-Key", "..."], a tuple): the second item of a credential.
            if (len(value) == 2 and all(isinstance(v, str) for v in value) and not re.search(r'\s', value[0].strip())
                    and self._names_secret(value[0])):
                self._count('credential')
                return [self.text(value[0], collapse=False), '<redacted>']
            # A command stored as a list of its arguments (["mysql", "--password", "x"], also with a number or
            # another value among them): cleaned as one command line, so an option and its value are seen together,
            # then split back. An item that is no plain value (an object, a list) after a credential's option goes
            # whole.
            if (len(value) >= 2 and not env and not form and isinstance(value[0], str) and (argv or (
                    not re.search(r'\s', value[0]) and any(isinstance(v, str) and re.match(r'-{1,2}[A-Za-z]', v)
                                                           for v in value)))):
                if all(not isinstance(v, (dict, list)) and '\n' not in str(v) for v in value):
                    return self._argv(value)
                out = []
                for n, v in enumerate(value):
                    if n and isinstance(v, (dict, list)) and _SECRET_OPTION_NAME.fullmatch(str(value[n - 1])):
                        self._count('credential')
                        out.append('<redacted>')
                    else:
                        out.append(self.value(v, env, form, query, isinstance(v, list)))
                return out
            out = [self.value(v, env, form, query, argv and isinstance(v, list)) for v in value]
            # Node's rawHeaders, a flat list of header names each followed by its value, however long it is.
            if len(value) >= 2 and len(value) % 2 == 0 and all(
                    isinstance(v, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9-]{0,60}', v) for v in value[::2]):
                for n in range(0, len(value), 2):
                    if SECRET_HEADERS.search(value[n]) and out[n + 1] != '<redacted>':
                        self._count('credential')
                        out[n + 1] = '<redacted>'
            return out
        if env and scalar:
            self._count('env')
            return '<redacted>'
        if form and scalar:
            self._count('entered')
            return '<entered text>'
        # A card number stored as a JSON number ({"number": 4111111111111111}) is checked like one in text.
        if isinstance(value, (int, float)) and not isinstance(value, bool) and (
                isinstance(value, int) or value.is_integer()):
            digits = str(abs(int(value)))
            if 13 <= len(digits) <= 19 and _luhn(digits):
                self._count('entered')
                return '<entered text>'
        return self.text(value, collapse=False) if isinstance(value, str) else value

    def _pair_names(self, value):
        """The keys of an object whose value names a credential (strong: Cookie, X-Session-Key, Api Key, PHPSESSID,
        secret, or a small object that only names one, {"name": "Cookie"}), and the keys whose value only mentions
        one (Reset password link, Type the password, or a small object that names one among other members). An
        everyday word on the list (pass, card, session) is no name under a status key: {"status": "pass"} is a
        result. A URL or path that holds a name (/reset-password) names no credential."""
        strong, mentions = set(), set()
        for k, v in value.items():
            namer = bool(_PAIR_NAMER_KEY.fullmatch(str(k)))
            if isinstance(v, dict) and 0 < len(v) <= 3 and all(isinstance(x, str) for x in v.values()):
                # A small object that only names the pair ({"header": {"name": "Cookie"}, "value": ...}), or names
                # it among other members ({"step": {"label": "Password", "action": "fill"}, "value": ...}).
                inner, inner_mentions = self._pair_names(v)
                if len(inner) == len(v):
                    strong.add(k)
                elif inner or inner_mentions:
                    mentions.add(k)
                continue
            if not isinstance(v, str) or not v.strip() or self._secret_key(str(k)) or not self._names_secret(v):
                continue  # (the value of a credential's key is the secret itself, masked by its key)
            words = v.split()
            plain = re.sub(r'[^A-Za-z0-9]+', '_', v).strip('_')
            if plain.lower() in _SECRET_AMBIGUOUS and _STATUS_KEY.fullmatch(str(k)):
                continue
            if not namer and (len(v) > 64 or len(words) > 6 or re.fullmatch(r'\S*/\S*', v.strip())):
                continue
            # A name is the list's own spelling, without digits, and never what a value-like key holds: a value
            # that happens to hold a credential's name (session_8f7a, jsonpmcookie-1) is the secret, not its name.
            if (len(words) == 1 or (len(words) == 2 and len(v) <= 40)) and not re.search(r'\d', v) and (
                    _SECRET_KEY_NAME.fullmatch(plain) or plain.lower() in self.keys) and not _PAIR_VALUE_KEY.fullmatch(str(k)):
                strong.add(k)
            else:
                mentions.add(k)
        return strong, mentions

    @staticmethod
    def _beside_mention(key, value):
        """Whether a plain value beside a member that mentions a credential stays: a name, id, title or other key
        that names the object (not an input), and a status word under a status key ({"status": "passed"})."""
        if _STATUS_KEY.fullmatch(key):
            return isinstance(value, str) and value.strip().lower() in _STATUS_WORDS
        return bool(_PAIR_NAMER_KEY.fullmatch(key)) and not re.fullmatch(r'(?i)[\w-]*input', key)

    def _argv(self, items):
        """A command's arguments cleaned as one command line, then split back. The argument after a credential's
        option (--password, -u) or a bare credential name (password, /password) is one argument, and goes whole
        whatever it holds (spaces, commas, quotes). When the cleaned line no longer splits into as many arguments (a
        header or a path took the rest of its clause), each argument is cleaned on its own instead."""
        items = list(items)
        for n in range(1, len(items)):
            before, item = items[n - 1], items[n]
            if (isinstance(before, str) and isinstance(item, str) and not re.match(r'-{1,2}[A-Za-z]', item)
                    and (_SECRET_OPTION.match(before + ' x') or _SECRET_NAME_ONLY.fullmatch(before.lstrip('/')))):
                self._count('credential')
                items[n] = '<redacted>'
        words = [v if isinstance(v, str) else json.dumps(v) for v in items]  # 123456789, true, null as written
        line = self.text(shlex.join(words), collapse=False)
        protected = re.sub(r'<[a-z]+(?: [a-z]+)+>', lambda m: m.group(0).replace(' ', '\x03'), line)
        try:
            parts = [p.replace('\x03', ' ') for p in shlex.split(protected)]
        except ValueError:
            parts = []
        if len(parts) != len(items):
            return [self.text(item, collapse=False) if isinstance(item, str) else item for item in items]
        # A number or other value left as it was is shown as it was stored.
        return [item if not isinstance(item, str) and part == word else part
                for item, word, part in zip(items, words, parts)]

    def summary(self):
        """What a shareable export removed, by class, for its report."""
        return [f'{text}: {self.removed[kind]} found' for kind, text in SHAREABLE_CLASSES]


def typed_values(steps):
    """The text a journey's steps type or choose in the page (fill, select, and a fill's value_env when it is set)."""
    found = []
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        if step.get('action') in ('fill', 'select'):
            value = step.get('value')
            found += [str(v) for v in (value if isinstance(value, list) else [value]) if v is not None]
            if isinstance(step.get('value_env'), str) and os.environ.get(step['value_env']):
                found.append(os.environ[step['value_env']])
        found += typed_values(step.get('steps'))
    return found


def project_typed_values(root):
    """The text the project's quick-check journeys (clickthrough.json) type or choose, for a plain file export."""
    try:
        config = json.loads((Path(root) / 'clickthrough.json').read_text(encoding='utf-8'))
        return [v for flow in config.get('flows') or [] if isinstance(flow, dict) for v in typed_values(flow.get('steps'))]
    except (OSError, ValueError, AttributeError):
        return []


VIDEO_HOOK = 'playwright-video-hook.cjs'


def runs_playwright_test(root, command, test_file):
    """Whether the command runs Playwright Test (`playwright test`, also through npx and the like, or a wrapper
    ct-adopt.py wrote that runs it)."""
    def runs(words):
        names = [Path(str(w)).name for w in words]
        return any(a == 'playwright' and b == 'test' for a, b in zip(names, names[1:]))
    if runs(command):
        return True
    if test_file and any(Path(str(w)).name == Path(test_file).name for w in command):
        wrapped = adopted_wrapper(root / test_file)
        return bool(wrapped) and runs(wrapped[0])
    return False


def playwright_video_hook(root, command, test_file):
    """The text of the hook that records a Playwright test run on video with sensitive elements blurred
    (docs/video.md), or None when the command does not run Playwright Test."""
    if not runs_playwright_test(root, command, test_file):
        return None
    from ct_quick import playwright_hook, sensitive_config, sensitive_selectors
    return playwright_hook(sensitive_selectors(sensitive_config(root)))


def blurred_videos(folder, flow):
    """(videos, reason): the journey's videos that may be shared, as [(actor, artifact name)], with the timeline's
    artifact name, or ([], why not). A video is shareable only when its timeline is hashed in the summary, still
    matches, blurred the default sensitive elements, confirms the blur before and after every step that ran and up to
    the end of the videos, and counts no lapse at all (one that no step was charged with included)."""
    from ct_quick import SENSITIVE_DEFAULTS, TIMELINE
    artifacts = flow.get('artifacts') or {}
    fid = str(flow.get('id', ''))
    timeline_name = f'{fid}/{TIMELINE}'

    def intact(name):
        file = (folder / name).resolve()
        return (name in artifacts and file.is_relative_to(folder.resolve()) and file.is_file()
                and digest(file) == artifacts[name])
    if not any(name.lower().endswith(('.webm', '.mp4')) for name in artifacts):
        return [], None, None
    if not intact(timeline_name):
        return [], None, 'no intact timeline.json, so the blur cannot be confirmed (a run from before v2.1, or edited)'
    try:
        timeline = json.loads((folder / timeline_name).read_text(encoding='utf-8'))
        selectors, steps, videos = timeline['blur']['selectors'], timeline['steps'], timeline['videos']
        lapses, to_end = timeline['blur'].get('lapses'), timeline['blur'].get('final_check')
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [], None, 'its timeline.json cannot be read'
    if not isinstance(selectors, list) or not set(SENSITIVE_DEFAULTS) <= set(selectors):
        return [], None, 'its timeline does not show the default sensitive elements blurred'
    ran = [s for s in steps if isinstance(s, dict) and 'video' in s] if isinstance(steps, list) else []
    if not ran or any(s.get('blurred') is not True for s in ran):
        return [], None, 'the blur of sensitive elements was not confirmed at every step'
    if lapses != 0 or isinstance(lapses, bool) or to_end is not True:
        return [], None, ('the blur of sensitive elements was not confirmed up to the end of the video (a lapse after '
                          'the last step, or a timeline from before this check)')
    chosen = []
    for actor, name in sorted(videos.items()) if isinstance(videos, dict) else []:
        relative = f'{fid}/{name}'
        if not isinstance(name, str) or Path(name).name != name or not intact(relative):
            return [], None, f'video {name!r} is missing or does not match its hash'
        chosen.append((str(actor), relative))
    if not chosen:
        return [], None, 'its timeline names no video'
    return chosen, timeline_name, None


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


def shareable_cleaner(root, captures=(), keys=(), patterns=()):
    """The text cleaner of `clickthrough issue --include-raw` (ct-issue.py), as the export of a browser run
    cleaned its text before the export's Shareable rules: returns clean(value, paths=True, keep=()), which replaces the named capture files, the
    project and home folders, file URLs and other machine paths, then masks credentials with ct_core.redact
    (keys and patterns are its extra keys and patterns)."""
    places = sorted({(str(p), label) for base, label in ((root, '<project>'), (Path.home(), '<home>'))
                     for p in (base, base.resolve(), Path(os.path.abspath(base)))}, key=lambda item: len(item[0]), reverse=True)

    root_entries = set(os.listdir('/')) if os.path.isdir('/') else set()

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

    return clean


def export_browser_run(root, args):
    """A Markdown summary of a quick-check result: statuses, steps and counts. Shareable (the default): captures
    withheld and only structured safe facts written, raw text left out (ct_core.shareable_view); with
    --include-raw the raw text goes in with everything in SHAREABLE_CLASSES removed. --private: the full local
    evidence, for the owner only."""
    folder = (root / args.from_browser_run).resolve()
    if folder.name in ('summary.json', 'report.html'):
        folder = folder.parent
    if not folder.is_relative_to(root) or not (folder / 'summary.json').is_file():
        raise ValueError(f'no summary.json in {args.from_browser_run}: give the result folder of ct.py check, inside the project '
                         '(check prints the path of its report.html; the folder is the one that holds it)')
    destination = safe_output(root, args.out)
    if destination.suffix.lower() != '.md':
        raise ValueError('--out must be a .md file: the exported report is Markdown')
    if destination.exists() or destination.is_symlink():
        raise ValueError('export destination must be a new file')
    # Blurred videos go in a folder of their own next to the Markdown, named after it; never over anything.
    video_dir = destination.with_name(destination.stem + '-videos') if args.include_blurred_video else None
    if video_dir is not None and (video_dir.exists() or video_dir.is_symlink()):
        raise ValueError(f'{video_dir.name} already exists next to --out: blurred videos are copied into a new folder')
    report = json.loads((folder / 'summary.json').read_text(encoding='utf-8'))
    flows = report.get('flows') if isinstance(report, dict) else None
    if not isinstance(flows, list) or not all(isinstance(f, dict) for f in flows):
        raise ValueError('summary.json is not a quick-check summary (no flows list)')
    from ct_quick import describe_step, merge_timeline, describe_marker, read_notes, capture_line, encoded_forms
    from ct_core import redact_har, redact_console, har_secret_values
    size = REPORT_SIZES[args.size]
    keys, personal = tuple(k.lower() for k in args.redact_key), not args.keep_personal_data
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
    share = None if args.private else Shareable(root, [v for f in flows for v in typed_values(f.get('steps'))],
                                                keys, patterns, captures)
    # Default-deny for raw text (ct_core.shareable_view): without --include-raw (or --private) only structured safe
    # facts are written, and every piece of free text the product or the person wrote is left out.
    include_raw = share is None or args.include_raw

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
        """Raw text for the report (--include-raw: shareable, paths=False for a configured step, keep for the
        journey's own routes, then ct_core.redact as every shareable text), or in a private export as recorded, with only the caller's
        --redact-key and --redact-pattern applied."""
        if share is None:
            text = ' '.join(str(value).split())
            return redact(text, keys, patterns) if keys or patterns else text
        return redact(share.text(value, paths=paths, keep=keep), keys, patterns, personal)

    journey_routes = set().union(*(routes(f.get('steps')) for f in flows))  # every journey's routes: product pages
    view = shareable_view(include_raw, clean, root, journey_routes)

    def masked(step):
        """The step as configured, without the text that was typed or chosen in the page or the files attached."""
        step = dict(step) if isinstance(step, dict) else {'action': str(step)}
        if share is not None:
            if step.get('action') in ('fill', 'select') and 'value' in step:
                step['value'] = '<entered text>'
                share.removed['entered'] += 1
            if step.get('action') == 'upload' and isinstance(step.get('files'), list):
                step['files'] = [{'path': '<local file>'} for _ in step['files']]
        if isinstance(step.get('steps'), list):
            step['steps'] = [masked(s) for s in step['steps']]
        return step

    def step_name(step):
        """A configured step: as described (--include-raw), or its name built from its action, route and selector."""
        return clean(describe_step(step), paths=False) if include_raw else view.step(step)

    def label(status):
        return 'not checked' if status == 'not_checked' else str(status)

    def number(value):
        return view(value, 'number', paths=False)

    counts = {}
    for flow in flows:
        state = view(label(flow.get('status')), 'status')
        counts[state] = counts.get(state, 0) + 1
    status = view(label(report.get('status')), 'status')
    lines = [f'# Clickthrough browser check: {status}', '']
    if share is None:
        lines += ['**Private export: full local evidence.** It holds local paths, the text typed into the page and the '
                  'names of the captures, and is not for sharing; run export without --private for a shareable report.', '']
    lines += ['Configured browser checks only. This is not a whole-product readiness verdict.', '',
              f'- Status: {status}', f'- Mode: {view(report.get("mode", "unknown"), "status")}',
              f'- Recorded: {view(report.get("recorded_at", "unknown"), "timestamp")}',
              f'- Journeys: {len(flows)} checked of {number(report.get("configured_flows", len(flows)))} configured ('
              + ', '.join(f'{count} {state}' for state, count in sorted(counts.items())) + ')']
    if report.get('error'):
        lines.append(f'- Run error: {view(report["error"])}')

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
        """Text the app sent or logged: with --include-raw redacted, and what was typed into the page is <entered
        text> there too; else left out."""
        if not include_raw:
            return view(value)
        text = ' '.join(str(value).split())
        for pattern, replacement in entered_masks:
            text = pattern.sub(replacement, text)
        return clean(text, paths=paths)

    def code(text):
        """Inline code that the text cannot end early."""
        fence = '`' * (max((len(run) for run in re.findall('`+', text)), default=0) + 1)
        return f'{fence} {text} {fence}'

    def summary_line(entry):
        """The requests and console messages of one step, counted."""
        if include_raw:
            return clean(capture_line(entry))
        text = f'{number(entry.get("entries", 0))} request(s)'
        if entry.get('failed_requests'):
            text += f' ({number(entry["failed_requests"])} failed or 4xx/5xx)'
        text += f', {number(entry.get("messages", 0))} console message(s)'
        if entry.get('errors'):
            text += f' ({number(entry["errors"])} error(s) or exception(s))'
        return text

    def network_lines(flow, step_number):
        entry, har, console = captured.get((flow.get('id'), step_number), (None, None, None))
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
                url = captured_text(request.get('url'), paths=False) if include_raw else view(request.get('url'), 'route')
                line = (f'   - {view(request.get("method"), "method")} {url} → '
                        f'{view(status, "status") if status else "no response"}')
                if item.get('_error'):
                    line += f' ({captured_text(item["_error"])})'
                if size['network'] == 'all':
                    line += f', {number(round(item.get("time") or 0) if isinstance(item.get("time"), (int, float)) else 0)} ms'
                lines.append(line)
                if size['headers']:
                    for part_label, part in (('Request', request), ('Response', response)):
                        if include_raw:
                            heads = '; '.join(f'{captured_text(h["name"])}: <redacted>' if h['value'] == '<redacted>' else
                                              captured_text(f'{h["name"]}: {h["value"]}') for h in part.get('headers', []))
                            jar = ', '.join(captured_text(f'{c["name"]}={c["value"]}') for c in part.get('cookies', []))
                        else:
                            # Header and cookie names only: their values are raw text.
                            heads = ', '.join(view(h.get('name'), 'name') for h in part.get('headers', []))
                            jar = ', '.join(view(c.get('name'), 'name') for c in part.get('cookies', []))
                            heads = heads and f'{heads} (values: {RAW_LEFT_OUT})'
                            jar = jar and f'{jar} (values: {RAW_LEFT_OUT})'
                        if heads:
                            lines.append(f'     - {part_label} headers: {code(heads)}')
                        if jar:
                            lines.append(f'     - {part_label} cookies: {code(jar)}')
                if size['body']:
                    for part_label, holder in (('Request body', request.get('postData') or {}),
                                               ('Response body', response.get('content') or {})):
                        if isinstance(holder.get('text'), str) and holder['text']:
                            cut = (f' ({clean(holder["comment"])})' if include_raw else ' (truncated by Clickthrough)') \
                                if 'truncated' in str(holder.get('comment', '')) else ''
                            kind = view(holder.get('mimeType') or 'unknown type', 'mime') if not include_raw else \
                                clean(holder.get('mimeType') or 'unknown type')
                            if include_raw:
                                # A body is the product's own data: its </tag> and /route are not machine paths
                                # (the home, the project, ~/ and file: paths still go).
                                lines.append(f'     - {part_label} ({kind}){cut}: '
                                             f'{code(captured_text(holder["text"], paths=False))}')
                            else:
                                lines.append(f'     - {part_label} ({kind}, {len(holder["text"])} characters){cut}: '
                                             f'{RAW_LEFT_OUT}')
        if console is not None and size['console'] != 'none':
            messages = redact_console(console, keys, patterns, size['text'], entered_masks)
            if size['console'] == 'errors':
                messages = [m for m in messages if m.get('type') in ('error', 'exception')]
            for message in messages:
                lines.append(f'   - Console {view(message.get("type"), "status")}: {captured_text(message.get("text", ""))}'
                             + (' (cut)' if message.get('truncated') and include_raw else ''))
        if lines and size['network'] == 'all':
            lines.insert(0, f'   - {summary_line(entry)}:')
        return lines

    def marker_line(marker, steps, own):
        """One timeline marker or note: as described (--include-raw), or built from its kind, step, status and
        times, with its label or note text left out (a step's label is the step's name)."""
        kind, step = marker.get('kind'), marker.get('step')
        if kind == 'step_start' and isinstance(step, int) and 0 < step <= len(steps):
            marker = dict(marker, label=describe_step(steps[step - 1]))      # entered text stays out
        when = f'+{number(marker.get("t_ms"))} ms ' if kind != 'note' else ''
        at = f' ({view(marker.get("at"), "timestamp")})' if kind == 'note' else ''
        if include_raw:
            return f'- {when}{clean(describe_marker(marker), paths=kind != "step_start", keep=own)}{at}'
        where = f'step {number(step)}' if step else ''
        if kind == 'note':
            text = (f'Note by {view(marker.get("author") or "someone", "status")}' + (f' on {where}' if where else '')
                    + f': {view(marker.get("text"))}')
        elif kind == 'step_start':
            name = view.step(steps[step - 1]) if isinstance(step, int) and 0 < step <= len(steps) else view(None)
            text = f'Step {number(step)} started' + (f' [{view(marker["actor"], "id")}]' if marker.get('actor') else '') \
                + f': {name}'
        elif kind == 'step_end':
            text = f'Step {number(step)} {view(marker.get("status", "ended"), "status")}'
        elif kind == 'failure':
            text = f'Failure ({view(marker.get("status", "fail"), "status")})' + (f' at {where}' if where else '') \
                + f': {view(marker.get("label"))}'
        elif kind in ('journey_start', 'journey_end'):
            text = f'{view(flow.get("id", "?"), "id")} ' + ('started' if kind == 'journey_start' else
                                                           f'ended: {view(marker.get("status"), "status")}')
        else:   # another kind Clickthrough writes (fault_hit, trace_stopped): lowercase words joined by _
            text = kind if isinstance(kind, str) and re.fullmatch(r'[a-z]{1,12}(?:_[a-z]{1,12}){0,3}', kind) \
                else view(kind)
        return f'- {when}{text}{at}'

    notes = read_notes(folder) if size['notes'] else []
    withheld, copies = 0, []
    for flow in flows:
        own = routes(flow.get('steps')) | journey_routes
        title = f' · {view(flow.get("title", ""), keep=own)}' if include_raw or flow.get('title') else ''
        lines += ['', f'## {view(flow.get("id", "?"), "id")}{title}: {view(label(flow.get("status")), "status")}', '']
        lines.append(f'Error: {view(flow["error"], keep=own)}' if flow.get('error') else
                     ('All configured assertions passed.' if flow.get('status') == 'pass' else 'No error text was recorded.'))
        withheld += len(flow.get('artifacts') or {})
        if size['steps'] == 'none':
            continue
        if flow.get('warnings') and (size['details'] or size.get('warnings')):
            warnings = flow['warnings'] if isinstance(flow['warnings'], list) else [flow['warnings']]
            lines += ['', 'Warnings:'] + ([f'- {clean(w, keep=own)}' for w in warnings] if include_raw else
                                          [f'- {len(warnings)} warning(s): {view(warnings)}'])
        steps = [masked(s) for s in flow.get('steps') or []]
        log = flow.get('step_log') if isinstance(flow.get('step_log'), list) and len(flow.get('step_log')) == len(steps) else []
        if steps and (size['steps'] == 'all' or flow.get('status') != 'pass'):
            lines += ['', 'Steps:']
            for step_number, step in enumerate(steps, 1):
                entry = log[step_number - 1] if log and isinstance(log[step_number - 1], dict) else {}
                who = f'[{view(entry["actor"], "id")}] ' if entry.get('actor') else ''
                tail = (f' ({view(entry["status"], "status")})' if entry.get('status') else '') \
                    + (f' **{view(entry["flag"], "status")}**' if entry.get('flag') else '')
                lines.append(f'{step_number}. {who}{step_name(step)}{tail}')
                lines += network_lines(flow, step_number)
        timeline = merge_timeline(flow.get('timeline'), notes, flow.get('id')) if size['timeline'] != 'none' else []
        if size['timeline'] == 'failures and notes':
            timeline = [m for m in timeline if m.get('kind') in ('failure', 'note')]
        if timeline:
            lines += ['', 'Timeline:']
            lines += [marker_line(marker, steps, own) for marker in timeline if isinstance(marker, dict)]
        if not size['details']:
            continue
        checks = [a for a in flow.get('accessibility') or [] if isinstance(a, dict)]
        if checks:
            lines += ['', 'Accessibility (axe-core covers only part of accessibility):']
            lines += [f'- Step {number(a.get("step"))}: {number(a.get("violations"))} violation(s), '
                      f'{number(a.get("failing"))} at or above {view(a.get("impact_threshold"), "status")} '
                      f'(axe-core {view(a.get("axe_version"), "version")})' for a in checks]
        names = list(flow.get('artifacts') or {})
        if video_dir is not None:
            videos, timeline_name, reason = blurred_videos(folder, flow)
            if videos:
                lines += ['', 'Blurred video (sensitive elements blurred while it was recorded; the step results above '
                              'come from the run, not from the video):']
                # File names from the journey and actor ids only when they are plain ids, else numbered.
                fid = view.fact(flow.get('id'), 'id') or f'journey-{flows.index(flow) + 1}'
                for count, (actor, name) in enumerate(videos, 1):
                    who = view.fact(actor, 'id') or f'actor-{count}'
                    target = f'{fid}/{"video" if len(videos) == 1 else "video-" + who}' + Path(name).suffix.lower()
                    copies.append((folder / name, video_dir / target))
                    lines.append(f'- {view(actor, "id")}: [{target}]({video_dir.name}/{target})')
                target = f'{fid}/timeline.json'
                copies.append((folder / timeline_name, video_dir / target))
                lines.append(f'- Step timeline: [{target}]({video_dir.name}/{target})')
                shared_names = {name for _, name in videos} | {timeline_name}
                withheld -= len([n for n in names if n in shared_names])
                names = [n for n in names if n not in shared_names]
            elif reason:
                lines += ['', f'Video withheld: {reason}.']
        if names:
            kinds = {}
            for name in names:
                kind = next((k for k, endings in CAPTURE_KINDS if name.lower().endswith(endings)), 'other file')
                kinds[kind] = kinds.get(kind, 0) + 1
            described = ', '.join(f'{n} {k}{"s" if n != 1 else ""}' for k, n in sorted(kinds.items()))
            if share is None:
                lines += ['', f'Private captures ({described}), in the result folder, not copied:']
                lines += [f'- `{name}`' for name in names]
            else:
                lines += ['', f'Private captures withheld: {len(names)} ({described})']
    ids = [f.get('id') for f in flows]
    loose = [n for n in notes if not any(n.get('flow') == i or str(i).startswith(f'{n.get("flow")}@') for i in ids)]
    if loose:
        lines += ['', '## Notes on this run', '']
        for n in loose:
            text = clean(describe_marker(dict(n, kind='note'))) if include_raw else \
                f'Note by {view(n.get("author") or "someone", "status")}: {view(n.get("text"))}'
            lines.append(f'- {text}' + (f' (journey {view(n["flow"], "id")})' if n.get('flow') else '')
                         + f' ({view(n.get("at"), "timestamp")})')
    changes = [c for c in report.get('changes') or [] if isinstance(c, dict)] if size['changes'] else []
    if changes:
        lines += ['', '## Changes since the compared run', '']
        lines += [f'- {view(c.get("id"), "id")}: {view(c.get("before"), "status")} → {view(c.get("after"), "status")}'
                  for c in changes]
        if report.get('comparison_note'):
            lines += ['', view(report['comparison_note'])]
    if share is None:
        lines += ['', '---', f'Written by `ct.py export --from-browser-run --private --size {args.size}`: the full local evidence. Do not share it.']
    elif args.include_raw:
        share.removed['capture'] += withheld
        lines += ['', '---', f'Shareable export written by `ct.py export --from-browser-run --include-raw --size {args.size}`. '
                  'Screenshots, recordings and traces are never included. Raw text is included, redacted. Removed from '
                  'this report, wherever it was recognised:', '']
        lines += [f'- {item}' for item in share.summary()]
        lines += ['', '**A person must review this report before it is shared.** Removal is pattern-based: it can miss a '
                  'secret or personal detail it does not recognise (such as a name or customer data in page text or '
                  'selectors), and it may remove more of an error message than the private detail itself.']
    else:
        lines += ['', '---', f'Shareable export written by `ct.py export --from-browser-run --size {args.size}`. It holds '
                  'only structured facts: statuses, step names, HTTP methods with path templates and status codes, '
                  'timings and counts. Raw text (error and console text, page text, titles, warnings, notes, bodies, '
                  'header and cookie values, URL queries) is left out: '
                  f'{view.left_out} value(s). `--include-raw` puts it in, redacted. Screenshots, recordings and traces '
                  'are never included.']
    output = '\n'.join(lines)
    # Each line is checked alone: every value was cleaned onto one line, and read together a word ending one
    # line and the heading of the next ('... token_type=bearer', '', 'Warnings:') look like a Bearer token.
    if share is not None and any(unredacted(line.replace(RAW_LEFT_OUT, '<redacted>'), personal)
                                 for line in output.splitlines()):
        raise ValueError('secret signature remains after redaction')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('x', encoding='utf-8') as stream:
        stream.write(output + '\n')
    for source, target in copies:
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open('rb') as reader, target.open('xb') as writer:
            shutil.copyfileobj(reader, writer)
    printed = {'export': args.out, 'sha256': digest(destination), 'mode': 'private' if share is None else 'shareable', 'size': args.size,
               'withheld_captures': withheld,
               **({'blurred_videos': [str(t.relative_to(root)) for _, t in copies]} if video_dir is not None else {})}
    if share is None:
        printed['private'] = 'Full local evidence (paths, typed text, capture names): do not share this file.'
    elif args.include_raw:
        printed['raw_text'] = 'included (--include-raw), redacted'
        printed['removed'] = share.summary()
        printed['review_required'] = ('A person must review it before sharing: selectors, page text and error messages are '
                                      'copied as recorded and pattern-based removal can miss private details. '
                                      'Captures remain private.')
    else:
        printed['raw_text'] = f'left out ({view.left_out} value(s)); --include-raw puts it in, redacted'
        printed['review_required'] = ('Only structured safe facts are in it: statuses, step names, methods with path '
                                      'templates, status codes, timings and counts. Check them before sharing. Captures '
                                      'remain private.')
    print(json.dumps(printed))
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
