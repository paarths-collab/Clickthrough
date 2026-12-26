#!/usr/bin/env python3
"""Local Clickthrough runner: doctor, status, resume, recheck, run, record and export.

Commands execute only when explicitly supplied to `run -- ...`. `record` writes
a receipt for a walk an agent did with its own tools; it executes nothing.
"""
import os
import sys

if tuple(sys.version_info)[:2] < (3, 11):  # before ct_core.py is imported: an older Python cannot read its patterns
    print('Clickthrough needs Python 3.11 or newer, and this is Python %s (%s): install a newer one, then run this '
          'command with it.' % ('.'.join(str(part) for part in tuple(sys.version_info)[:3]), sys.executable), file=sys.stderr)
    sys.exit(2)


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
try:
    import yaml
except ImportError:  # doctor and --help must still run, to say that PyYAML is missing
    yaml = None
try:
    from ct_core import (atomic_json, build_declared, digest, identity, flow_digest, local_file, redact, redact_document,
                         document_unredacted, unredacted, resolve_named, runner_problem, command_dotdot_problem, ARTIFACT_TYPES,
                         EXECUTED, evidence_errors, read_registry, run_guard, assertion_problem, hash_artifacts, run_inputs, result_fields,
                         registry_lock, interrupts_held, unblock_interrupts, wait_held, stop_process_group, stop_group_gracefully, owner_env, stop_owned, save_result_in_place, support_digest, NOT_CHECKED,
                         clear_bytecode_caches, command_binding, binding_change, command_names_file, interpreter_word, content_digest, code_loading_env, test_imports, imports_text_problem, registry_shape_problem, BINDING_DOC, ENV_UNBOUND, target_url, TRACE_RULES, trace_rules_problem, run_trace_rules,
                         not_evidence_problem, video_links, adopted_wrapper,
                         runner_checks_header, runner_probes_planned, keep_runner_lines, REWRITTEN_ASSERTION,
                         trace_read_line, shareable_view, add_include_raw, RAW_LEFT_OUT)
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
    import ct_build
except ImportError:  # an install that predates build provenance copied no ct_build.py
    ct_build = None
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
# A new folder each time, so it can be run again. No double quotes: doctor prints this inside JSON.
INSTALL_FIX = ('pack=$(mktemp -d) && git clone --depth 1 https://github.com/paarths-collab/Clickthrough.git $pack '
               '&& bash $pack/install.sh both .')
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


def build_command(root, args):
    """ct.py build: snapshot, build and record the artifact (ct_build.build); prints the record's summary."""
    if ct_build is None:
        raise ValueError('ct_build.py is not installed; reinstall Clickthrough')
    if args.timeout <= 0:
        raise ValueError('--timeout must be a positive number of seconds')
    registry = read_registry(root)
    if registry_shape_problem(registry):
        raise ValueError(registry_shape_problem(registry))
    local = next((t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == 'local'),
                 {'name': 'local'})
    base_url = target_url(registry, local)[1]
    record = ct_build.build(root, registry, base_url, args.timeout)
    summary = {k: record[k] for k in ('build_id', 'source_sha256', 'commit', 'files', 'artifact', 'log')}
    summary['record'] = (root / ct_build.CURRENT_BUILD).relative_to(root).as_posix()
    try:
        answer = ct_build.served(registry['run']['build'], base_url, root)
        summary['serving_now'] = answer['identity']
        summary['next'] = ('the built artifact is answering; run the flows' if answer['identity'] == record['artifact']
                           else 'start what was built, then run the flows: ct.py run checks what answers first')
    except ct_build.BuildProblem as exc:
        summary['serving_now'] = None
        summary['next'] = f'start what was built, then run the flows ({exc})'
    print(json.dumps(summary, indent=2))
    return 0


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
    build = subs.add_parser('build', help='snapshot the current source (uncommitted changes included), build it with '
                            'run.build.command and record which artifact was built (docs/build-provenance.md)')
    build.add_argument('--timeout', type=float, default=3600, help='seconds the build command may take (default 3600)')
    record = subs.add_parser('record', help='receipt for a walk an agent did with its own browser or computer tools')
    record.add_argument('--flow', required=True)
    record.add_argument('--run-id', required=True)
    record.add_argument('--target', required=True, choices=('local', 'staging', 'production'))
    record.add_argument('--environment', required=True, help='non-secret environment/version description')
    record.add_argument('--deployed-revision', help=DEPLOYED_HELP)
    record.add_argument('--observations', required=True, help='project-relative JSON: tool, steps and assertions')
    record.add_argument('--artifact', action='append', default=[], help='project-relative capture (screenshot, video, trace, HAR)')
    record.add_argument('--update', action='store_true', help='update the flow; failures still require triage and a bug')
    export = subs.add_parser('export', help='write a copy that can be shared: structured facts only, unless --include-raw')
    export.add_argument('source', nargs='?', help='project-relative .json, .jsonl, .txt, .log or .md file; captures and report pages are refused')
    export.add_argument('--from-browser-run', metavar='DIR', help='instead of a file: the result folder of ct.py check; writes a '
                        'Markdown summary of its summary.json: statuses, steps and counts, without capture names')
    export.add_argument('--out', required=True, help='project-relative destination; never overwrites input')
    export.add_argument('--include-blurred-video', action='store_true',
                        help='with --from-browser-run: also copy each journey video whose timeline confirms the blur of '
                             'sensitive elements at every step, next to the Markdown (docs/video.md); videos are left '
                             'out by default, and one without a confirmed blur is never copied')
    if CORE_ERROR is None:  # else every command but doctor stops below
        add_include_raw(export)
    export.add_argument('--redact-key', action='append', default=[])
    export.add_argument('--redact-pattern', action='append', default=[])
    export.add_argument('--keep-personal-data', action='store_true', help='with --include-raw: leave email addresses and '
                        'phone numbers as they are (by default they are masked like secrets)')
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
    if args.action == 'build':
        return build_command(root, args)
    if args.action == 'record':
        from ct_record import record
        registry = read_registry(root)
        if registry_shape_problem(registry):
            raise ValueError(registry_shape_problem(registry))
        preflight(root, registry, args)
        return record(root, args)
    if args.action == 'export':
        for pattern in args.redact_pattern:
            try:
                re.compile(pattern)
            except (re.error, OverflowError, RecursionError) as exc:
                print(f'Clickthrough: --redact-pattern is not a valid regular expression: {exc}', file=sys.stderr)
                return 2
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
        if source == destination or destination.exists():
            raise ValueError('export destination must be a new file')
        original = source.read_text(encoding='utf-8')
        keys, personal = tuple(k.lower() for k in args.redact_key), not args.keep_personal_data
        suffix = source.suffix.lower()
        view = shareable_view(root=root, keys=keys, patterns=args.redact_pattern)
        if not args.include_raw:
            if suffix == '.json':
                output = json.dumps(view.document(json.loads(original)), indent=2)
            elif suffix == '.jsonl':
                output = '\n'.join(json.dumps(view.document(json.loads(line))) for line in original.split('\n') if line.strip())
            else:  # a text file is raw text as a whole: what is known about it, not what it says
                output = '\n'.join([f'# Shared copy of {view(str(source.relative_to(root)), "file")}', '',
                                    f'- sha256 of the original: {digest(source)}',
                                    f'- Lines: {len(original.splitlines())}; characters: {len(original)}', '', view(original)])
        elif suffix == '.json':
            data = redact_document(json.loads(original), keys, args.redact_pattern, personal)
            output = json.dumps(data, indent=2)
        elif suffix == '.jsonl':
            data = redact_document([json.loads(line) for line in original.split('\n') if line.strip()],
                                   keys, args.redact_pattern, personal)
            output = '\n'.join(json.dumps(record) for record in data)
        else:
            data, output = None, redact(original, keys, args.redact_pattern, personal)
        # Searched again as written and, for JSON, with its strings read together (a key split across values,
        # a token cut between records, a private key whose lines are dict keys). Without raw text there is nothing to
        # search: every value was checked on its own (ShareableView.fact).
        if args.include_raw and (unredacted(output, personal, joined=data is not None)
                                 or (data is not None and document_unredacted(data, personal))):
            raise ValueError('secret signature remains after redaction')
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open('x', encoding='utf-8') as stream:
            stream.write(output + '\n')
        print(json.dumps({'export': args.out, 'sha256': digest(destination), **(
            {'review_required': RAW_REVIEW + ' Binary originals remain private.'}
            if args.include_raw else {'raw_text': raw_text_note(view), 'review_required': FACTS_REVIEW})}))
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
    if command_dotdot_problem(root, command):
        # The runner would read the word as text, the gate through the link: refused before anything runs.
        raise ValueError(f'{args.flow}: nothing was run: {command_dotdot_problem(root, command)}')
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
    build_block = None
    if build_declared(registry):
        # Asked before anything runs: a test of an app that is not a build of this exact source proves nothing
        # about this source (docs/build-provenance.md).
        if ct_build is None:
            raise ValueError('run.build is declared but ct_build.py is not installed; reinstall Clickthrough')
        build_block = ct_build.verify_before(root, registry, base_url, source['product_sha256'])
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
    if runner_problem(root, flow.get('test_file')):
        raise ValueError(f"{flow.get('id')}: test_file {flow.get('test_file')}: {runner_problem(root, flow.get('test_file'))}")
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
    if build_block is not None:
        build_block = ct_build.verify_after(root, registry, base_url, build_block)
        if not build_block['verified']:
            print(f'Clickthrough: warning: {build_block["problem"]}; this result does not count as a pass',
                  file=sys.stderr)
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
    if build_block is not None:
        receipt['build'] = build_block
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

    def named(value):   # a registry name: read as every other part of the audit reads it (resolve_named)
        try:
            return Path(resolve_named(root, value).path)
        except ValueError:
            return None
    own = named(flow.get('test_file'))
    others = {}
    for item in registry.get('flows') or []:
        path = named(item.get('test_file')) if isinstance(item, dict) else None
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
        return [], None, 'no intact timeline.json, so the blur cannot be confirmed (a run from before 1.0.0, or edited)'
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
            return [], None, 'a video its timeline names is missing or does not match its hash'
        if not name.lower().endswith(('.webm', '.mp4')):    # a log or a trace is never copied as a video
            return [], None, 'its timeline names a file that is not a video'
        chosen.append((str(actor), relative))
    if not chosen:
        return [], None, 'its timeline names no video'
    return chosen, timeline_name, None


FACTS_REVIEW = ('Only structured facts are in it (docs/shareable-output.md). Read it before sharing, the file names it shows '
                'too. Captures and binary originals remain private.')
RAW_REVIEW = ('A person must read the whole file before it is shared: it holds raw text, and masking by pattern is not '
              'complete. A secret, a name or an address of a shape no pattern knows is still in it (docs/retention.md).')


def raw_text_note(view):
    """What a default export says about the raw text it left out."""
    return (f'left out ({view.left_out} value{"" if view.left_out == 1 else "s"}); --include-raw puts it in, masked by '
            'pattern only')


def shared_timeline(timeline, view, who, journey, videos):
    """The timeline copied next to blurred videos, with the facts that place each step in them. `who` names an actor
    and `videos` is {actor: file name in the shared folder}."""
    from ct_quick import TIMELINE_NOTE
    steps = [{**view.document({k: v for k, v in step.items() if k not in ('actor', 'video')}),
              'actor': who(step.get('actor')),
              **({'video': {who(a): view.document(window) for a, window in step['video'].items()}}
                 if isinstance(step.get('video'), dict) else {})}
             for step in timeline['steps'] if isinstance(step, dict)]
    shown = {'version': view(timeline.get('version'), 'number'), 'flow': journey, 'note': TIMELINE_NOTE,
             'videos': {who(actor): name for actor, name in videos.items()},
             'blur': view.document(timeline['blur']),
             'steps': [{k: v if k == 'actor' or k not in view.keys else RAW_LEFT_OUT for k, v in s.items()} for s in steps]}
    return {k: RAW_LEFT_OUT if k in view.keys else v for k, v in shown.items()}


def export_browser_run(root, args):
    """A Markdown summary of a quick-check result that can be shared: statuses, steps and counts, with captures
    withheld. Raw text (titles, errors, warnings, page text) is left out; with --include-raw it goes in with entered
    text, local paths and credentials removed."""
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
    # Blurred videos go in a folder of their own next to the Markdown, named after it; never over anything.
    video_dir = destination.with_name(destination.stem + '-videos') if args.include_blurred_video else None
    if video_dir is not None and (video_dir.exists() or video_dir.is_symlink()):
        raise ValueError(f'{video_dir.name} already exists next to --out: blurred videos are copied into a new folder')
    report = json.loads((folder / 'summary.json').read_text(encoding='utf-8'))
    flows = report.get('flows') if isinstance(report, dict) else None
    if not isinstance(flows, list) or not all(isinstance(f, dict) for f in flows):
        raise ValueError('summary.json is not a quick-check summary (no flows list)')
    from ct_quick import DEFAULT_ACTOR, describe_step
    keys, personal = tuple(k.lower() for k in args.redact_key), not args.keep_personal_data
    captures = sorted({name for f in flows for name in (f.get('artifacts') or {})}, key=len, reverse=True)
    flows = [{k: v for k, v in f.items() if k.lower() not in keys or not isinstance(v, (dict, list)) or k == 'warnings'}
             for f in flows]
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
        # curl called by its path keeps its name, or redact() could not tell whose user option (-u name:password) follows.
        text = re.sub(r'(?<![\w./-])(?:/[\w.+-]{1,64}){1,16}/(curl(?:\.exe)?)(?=["\'\s])', r'\1', text)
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
        return redact(text, keys, args.redact_pattern, personal)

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

    view = shareable_view(args.include_raw, clean, root, keys, args.redact_pattern)
    facts = shareable_view(False, clean, root, keys, args.redact_pattern)
    name_actors = args.include_raw and not {'actor', 'actors'} & set(keys)

    def names_field(step):
        """Whether a step holds a field the caller named: its sentence would show the value, so its facts go in."""
        return any(k.lower() in keys for k in step) or any(names_field(s) for s in step.get('steps') or [] if isinstance(s, dict))

    named = {}

    def journey(flow):
        """A journey by its id, or by its place in the run when the id has another shape (it may be a name)."""
        shown = None if 'id' in keys else clean(flow.get('id', '?')) if args.include_raw else view.fact(flow.get('id'), 'id')
        return shown or f'journey-{flows.index(flow) + 1}'

    def actors(flow, names):
        """The actors of a step: as named with --include-raw, else by their place in the journey (actor-1)."""
        if name_actors or names == DEFAULT_ACTOR:
            return clean(names)
        known = named.setdefault(id(flow), [str(a) for a in flow.get('actors') or []])
        known += [name for name in str(names).split(', ') if name not in known]
        return ', '.join(f'actor-{known.index(name) + 1}' for name in str(names).split(', '))

    counts = {}
    for flow in flows:
        status = view.field(flow, 'status', 'status', show=label)
        counts[status] = counts.get(status, 0) + 1
    status = view.field(report, 'status', 'status', show=label)
    lines = [f'# Clickthrough browser check: {status}', '',
             'Configured browser checks only. This is not a whole-product readiness verdict.', '',
             f'- Status: {status}', f'- Mode: {view.field(report, "mode", "status", "unknown")}',
             f'- Recorded: {view.field(report, "recorded_at", "timestamp", "unknown")}',
             f'- Journeys: {len(flows)} checked of {view.field(report, "configured_flows", "number", len(flows))} configured ('
             + ', '.join(f'{count} {status}' for status, count in sorted(counts.items())) + ')']
    if report.get('error'):
        lines.append(f'- Run error: {view.field(report, "error")}')
    withheld, copies = 0, []
    for flow in flows:
        own = routes(flow.get('steps'))
        lines += ['', f'## {journey(flow)} · {view.field(flow, "title", default="", keep=own)}: '
                      f'{view.field(flow, "status", "status", show=label)}', '']
        lines.append(f'Error: {view.field(flow, "error", keep=own)}' if flow.get('error') else
                     'All configured assertions passed.' if flow.get('status') == 'pass' and 'status' not in keys else
                     'No error text was recorded.')
        if flow.get('warnings'):
            lines += ['', 'Warnings:'] + [f'- {view.field({"warnings": w}, "warnings", keep=own)}' for w in flow['warnings']]
        steps = [masked(s) for s in flow.get('steps') or []]
        log = flow.get('step_log') if isinstance(flow.get('step_log'), list) and len(flow.get('step_log')) == len(steps) else []
        if steps:
            lines += ['', 'Steps:']
        for number, step in enumerate(steps, 1):
            entry = log[number - 1] if log and isinstance(log[number - 1], dict) else {}
            who = f'[{actors(flow, entry["actor"])}] ' if entry.get('actor') and 'actor' not in keys else ''
            tail = (f' ({view.field(entry, "status", "status")})' if entry.get('status') else '') \
                + (f' **{view.field(entry, "flag", "status")}**' if entry.get('flag') else '')
            name = clean(describe_step(step), paths=False) if args.include_raw and not names_field(step) else facts.step(step)
            lines.append(f'{number}. {who}{name}{tail}')
        checks = [a for a in flow.get('accessibility') or [] if isinstance(a, dict)]
        if checks:
            lines += ['', 'Accessibility (axe-core covers only part of accessibility):']
            lines += [f'- Step {view.field(a, "step", "number")}: {view.field(a, "violations", "number")} violation(s), '
                      f'{view.field(a, "failing", "number")} at or above {view.field(a, "impact_threshold", "status")} '
                      f'(axe-core {view.field(a, "axe_version", "version")})' for a in checks]
        names = list(flow.get('artifacts') or {})
        if video_dir is not None:
            videos, timeline_name, reason = blurred_videos(folder, flow)
            if videos:
                lines += ['', 'Blurred video (sensitive elements blurred while it was recorded; the step results above '
                              'come from the run, not from the video):']
                shared, used = {}, {target.parent.name for _, target in copies}
                place = next(name for name in (journey(flow), *(f'{journey(flow)}-{n}' for n in range(2, len(flows) + 2)))
                             if name not in used)     # two ids may read the same once masked, and so may two actors
                for number, (actor, name) in enumerate(videos, 1):
                    target = f'{place}/{"video" if len(videos) == 1 else "video-" + actors(flow, actor)}'
                    suffix = Path(name).suffix.lower()
                    if video_dir / (target + suffix) in [t for _, t in copies]:
                        target += f'-{number}'
                    target += suffix
                    copies.append((folder / name, video_dir / target))
                    shared[actor] = Path(target).name
                    lines.append(f'- {actors(flow, actor)}: [{target}]({video_dir.name}/{target})')
                target = f'{place}/timeline.json'
                timeline = json.loads((folder / timeline_name).read_text(encoding='utf-8'))
                timeline['videos'] = {actor: shared.get(str(actor), name) for actor, name in timeline['videos'].items()}
                timeline = redact_document(timeline, keys, args.redact_pattern, personal) if name_actors and 'id' not in keys else \
                    shared_timeline(timeline, facts, lambda actor: actors(flow, actor), journey(flow), shared)
                copies.append((timeline, video_dir / target))
                lines.append(f'- Step timeline: [{target}]({video_dir.name}/{target})')
                names = [n for n in names if n not in {name for _, name in videos} | {timeline_name}]
            elif reason:
                lines += ['', f'Video withheld: {reason}.']
        withheld += len(names)
        if names:
            kinds = {}
            for name in names:
                kind = next((k for k, endings in CAPTURE_KINDS if name.lower().endswith(endings)), 'other file')
                kinds[kind] = kinds.get(kind, 0) + 1
            lines += ['', f'Private captures withheld: {len(names)} (' + ', '.join(f'{n} {k}{"s" if n != 1 else ""}' for k, n in sorted(kinds.items())) + ')']
    changes = [c for c in report.get('changes') or [] if isinstance(c, dict) and 'changes' not in keys]
    if changes:
        lines += ['', '## Changes since the compared run', '']
        by_id = {str(flow.get('id')): journey(flow) for flow in flows}
        lines += [f'- {by_id.get(str(c.get("id"))) or view.field(c, "id", "id")}: {view.field(c, "before", "status")} → '
                  f'{view.field(c, "after", "status")}' for c in changes]
        if report.get('comparison_note'):
            lines += ['', view.field(report, 'comparison_note')]
    lines += ['', '---', 'Written by `ct.py export --from-browser-run`. Screenshots, recordings and traces stay private; '
              + ('text typed into the page is shown as <entered text>. This copy holds raw text, masked by pattern '
                 'only: masking is not complete, so a person must read all of it before it is shared.' if args.include_raw else
                 'only structured facts are shown. Text from the page or from a person is left out: '
                 '`--include-raw` puts it in, masked by pattern only.')]
    output = '\n'.join(lines)
    # Each line is checked alone: every value was cleaned onto one line, and read together a word ending one
    # line and the heading of the next ('... token_type=bearer', '', 'Warnings:') look like a Bearer token. A line holds
    # several values too ('Rotate DB_PASS: not checked'), hence `joined`.
    if args.include_raw and any(unredacted(line, personal, joined=True) for line in output.splitlines()):
        raise ValueError('secret signature remains after redaction')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('x', encoding='utf-8') as stream:
        stream.write(output + '\n')
    for source, target in copies:
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(source, Path):
            with source.open('rb') as reader, target.open('xb') as writer:
                shutil.copyfileobj(reader, writer)
        else:  # a timeline, rewritten for sharing
            with target.open('x', encoding='utf-8') as stream:
                stream.write(json.dumps(source, indent=2) + '\n')
    print(json.dumps({'export': args.out, 'sha256': digest(destination), 'withheld_captures': withheld,
                      **({'blurred_videos': [str(t.relative_to(root)) for _, t in copies]} if video_dir is not None else {}),
                      **({'review_required': RAW_REVIEW + ' Selectors, page text and error messages are copied as '
                                             'recorded. Captures remain private.'}
                         if args.include_raw else {'raw_text': raw_text_note(view), 'review_required': FACTS_REVIEW})}))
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
