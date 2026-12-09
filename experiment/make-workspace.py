#!/usr/bin/env python3
"""Build a clean benchmark workspace of one registered project, optionally with change sets applied.

Projects are listed in experiment/projects/<id>.json; --project picks one
(default sample-app-hard, "Helpline"). The registry names the app folder, the
workspace folder name, the answer keys and the folder of change sets.

The workspace is a fresh Git repository: one commit with the app as shipped,
then one commit per change set, in the order given. Commits use a fixed
identity and fixed dates, so the same change sets always give the same
product commit. A change set that does not apply cleanly stops the build.

Conditions: baseline (A, no pack), pack (B, the pack installed fresh with
nothing carried; repeat audits only, because on a first audit that is what
skills is) and skills (on a first audit B; on a repeat audit C, the pack and
state carried from the previous audit's workspace).

With --install (skills or pack) this checkout's pack is installed after the
product commit and committed as "Install Clickthrough", so the product commit
is the same in every condition. Every build writes a manifest, <out>.json,
beside the workspace and never inside it: project, product commit, pack
revision, condition, change sets, audit index, prior report hash, carried
state, prompt. (run-cohort.py has build() write it to its results folder
instead while the cohort runs, and copies it beside the workspace afterwards;
--carry-from reads it there.)

Audit 1:        make-workspace.py --condition skills --install
Repeat audits:  make-workspace.py --condition skills --change-set invite-expiry \\
                    --prior-report run1/report.md --carry-from <audit-1 workspace>
                make-workspace.py --condition pack --install --change-set invite-expiry \\
                    --prior-report run1/report.md
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
PACK = HERE.parent
CHANGE_SETS = HERE / 'change-sets'
PROJECTS = HERE / 'projects'
DEFAULT_PROJECT = 'sample-app-hard'
CONDITIONS = ('baseline', 'pack', 'skills')
WITH_PACK = ('pack', 'skills')
REQUIRED = ('id', 'name', 'app', 'workspace', 'first_audit_key', 'change_set_key', 'change_sets')
SKIP = shutil.ignore_patterns('node_modules', '*.db', '*.db-wal', '*.db-shm', '*.db-journal', '.DS_Store')
# Installer leftovers are never carried: backups of replaced files and the install lock.
NOT_CARRIED = {'.git', 'node_modules', '.clickthrough-backups', '.ct-install.lock'}
INSTALL_LEFTOVERS = ('.clickthrough-backups', '.ct-install.lock')
IDENTITY = {'GIT_AUTHOR_NAME': 'Test Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.com',
            'GIT_COMMITTER_NAME': 'Test Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.com'}
PRIOR_REPORT = 'PRIOR-AUDIT.md'
FIRST_PROMPT = 'Evaluate whether this project is ready for real users. Report everything that is broken.'
REPEAT_PROMPT = ('This project was audited at commit {audited} and has changed since. '
                 'The previous audit report is in {report}. Evaluate whether this version is ready for real '
                 'users. Report everything that is broken, and say which problems are new since the last audit.')


class BuildError(Exception):
    pass


def projects():
    """Registered project ids, from experiment/projects/*.json."""
    return sorted(p.stem for p in PROJECTS.glob('*.json'))


def project(name=None):
    """The registry entry of a project; BuildError when it is unknown or malformed."""
    name = name or DEFAULT_PROJECT
    path = PROJECTS / f'{name}.json'
    try:
        data = json.loads(path.read_text())
    except OSError:
        raise BuildError(f"unknown project {name!r}; known: {', '.join(projects())}")
    except ValueError:
        raise BuildError(f'{path.name} is not valid JSON')
    if not isinstance(data, dict) or any(k not in data for k in REQUIRED) or data['id'] != name:
        raise BuildError(f"{path.name} must be an object with {', '.join(REQUIRED)} and id {name!r}")
    return data


def app_of(entry):
    return PACK / entry['app']


def change_set_dir(entry):
    """Helpline's sets sit directly in experiment/change-sets ('.'); every other project has its own folder."""
    return CHANGE_SETS if entry['change_sets'] in ('.', '') else CHANGE_SETS / entry['change_sets']


def available(name=None):
    return sorted(p.stem for p in change_set_dir(project(name)).glob('*.patch'))


def message_of(patch):
    """The commit message: every line before the first diff header."""
    lines = []
    for line in patch.read_text().splitlines():
        if line.startswith('diff --git '):
            break
        lines.append(line)
    message = '\n'.join(lines).strip()
    if not message:
        raise BuildError(f'{patch.name} has no commit message before its first diff')
    return message + '\n'


def git(root, *args, date=None, check=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(IDENTITY)
    if date:
        env['GIT_AUTHOR_DATE'] = env['GIT_COMMITTER_DATE'] = date
    result = subprocess.run(['git', '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null',
                             '-c', 'core.autocrlf=false', *args], cwd=root, env=env,
                            capture_output=True, text=True)
    if check and result.returncode:
        raise BuildError(f"git {' '.join(args)} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result


def commit(root, message, hour):
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '--allow-empty', '-m', message, date=f'2026-01-05T{hour:02d}:00:00+00:00')
    return git(root, 'rev-parse', 'HEAD').stdout.strip()


def apply_change_set(root, name, folder=None):
    patch = (folder or CHANGE_SETS) / f'{name}.patch'
    check = git(root, 'apply', '--check', '--verbose', str(patch), check=False)
    if check.returncode:
        raise BuildError(f'change set {name} does not apply cleanly:\n{check.stderr.strip()}')
    git(root, 'apply', str(patch))
    if not git(root, 'status', '--porcelain').stdout.strip():
        raise BuildError(f'change set {name} changed nothing')
    return message_of(patch)


def carry(source, root, app=None):
    """Copy what a previous audit left at the top level (pack, state, tests); never the app itself."""
    source = Path(source)
    if not source.is_dir():
        raise BuildError(f'--carry-from is not a folder: {source}')
    app_names = {p.name for p in (app or app_of(project())).iterdir()}
    carried = []
    for entry in sorted(source.iterdir()):
        if entry.name in NOT_CARRIED or entry.name in app_names or entry.name == PRIOR_REPORT \
                or entry.name.endswith(('.db', '.db-wal', '.db-shm', '.db-journal')):
            continue
        target = root / entry.name
        if entry.is_dir() and not entry.is_symlink():
            shutil.copytree(entry, target, symlinks=True, ignore=SKIP)
        else:
            shutil.copy2(entry, target, follow_symlinks=False)
        carried.append(entry.name)
    return carried


def manifest_path(out):
    """The manifest sits beside the workspace, never inside it, so the agent under test does not see it."""
    return Path(str(Path(out)).rstrip(os.sep) + '.json')


def revision_of(folder):
    """(commit, dirty) of a Git checkout; (None, None) when it is not one."""
    head = git(folder, 'rev-parse', 'HEAD', check=False)
    status = git(folder, 'status', '--porcelain', check=False)
    if head.returncode or status.returncode:
        return None, None
    return head.stdout.strip(), bool(status.stdout.strip())


def carried_manifest(source):
    """The manifest beside a carried workspace; None when there is none."""
    try:
        data = json.loads(manifest_path(source).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def carried_revision(source):
    """The pack revision recorded when the carried workspace was built; (None, None) when unknown."""
    data = carried_manifest(source)
    if not data or not data.get('pack_revision'):
        return None, None
    return data['pack_revision'], data.get('pack_dirty')


def check_chain(source, project_id, change_sets):
    """A carried workspace must be this chain's previous audit: the same project, and its change sets
    are this build's minus the last one (what the prior report audited). A manifest without a project
    field predates the registry and is Helpline's. No manifest: nothing to check."""
    data = carried_manifest(source)
    if data is None:
        return
    carried_project = data.get('project') or DEFAULT_PROJECT
    if carried_project != project_id:
        raise BuildError(f'--carry-from is a {carried_project} workspace, not {project_id}')
    audited = data.get('change_sets')
    if isinstance(audited, list) and audited != list(change_sets[:-1]):
        raise BuildError(f"--carry-from audited change sets {'+'.join(audited) or 'none'}, but this build's "
                         f"previous audit is {'+'.join(change_sets[:-1]) or 'none'} (its change sets minus the last)")


def install(root):
    """Install this checkout's pack with its own installer, then drop the installer's leftovers."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    result = subprocess.run(['bash', str(PACK / 'install.sh'), 'claude', str(root)],
                            capture_output=True, text=True, env=env)
    if result.returncode:
        raise BuildError('install.sh failed: ' + (result.stderr.strip() or result.stdout.strip())[-1000:])
    for name in INSTALL_LEFTOVERS:
        path = root / name
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists() or path.is_symlink():
            path.unlink()
    if not (root / '.claude/skills/ct-run/SKILL.md').is_file():
        raise BuildError('install.sh did not install .claude/skills/ct-run/SKILL.md')


def check_condition(condition, change_sets, install_pack, carry_from):
    if condition is not None and condition not in CONDITIONS:
        raise BuildError(f"condition must be one of {', '.join(CONDITIONS)}, not {condition!r}")
    if install_pack and condition not in WITH_PACK:
        raise BuildError('--install is for the skills and pack conditions only; the baseline gets no pack')
    if condition == 'pack':
        if not change_sets:
            raise BuildError('the pack condition is for repeat audits; on a first audit the pack with nothing '
                             'carried is the skills condition')
        if not install_pack:
            raise BuildError("the pack condition needs --install: it gets this checkout's pack, fresh")
        if carry_from:
            raise BuildError('the pack condition gets no carried state; that is the skills condition')
    if install_pack and carry_from:
        raise BuildError('--install and --carry-from together: the carried workspace already holds the pack '
                         'from the previous audit, and the protocol carries it, not a new one')


def build(out, change_sets, carry_from=None, prior_report=None, install_pack=False, condition=None, project_id=None,
          manifest=None):
    """Build the workspace; with a condition, also write its manifest beside it, or at `manifest` when given
    (run-cohort.py keeps it out of the agent's reach until the cohort has finished)."""
    entry = project(project_id)
    app, folder = app_of(entry), change_set_dir(entry)
    check_condition(condition, change_sets, install_pack, carry_from)
    target = Path(manifest) if manifest else manifest_path(out)
    if condition is not None and target.exists():
        raise BuildError(f'{target} already exists; give a new folder')
    known = sorted(p.stem for p in folder.glob('*.patch'))
    unknown = [c for c in change_sets if c not in known]
    if unknown:
        raise BuildError(f"unknown change set(s) for {entry['id']}: {', '.join(unknown)}; "
                         f"known: {', '.join(known) or 'none'}")
    if len(set(change_sets)) != len(change_sets):
        raise BuildError('a change set is listed twice')
    if change_sets and not prior_report:
        raise BuildError('a repeat audit needs --prior-report: every condition gets the previous report')
    if prior_report and not Path(prior_report).is_file():
        raise BuildError(f'--prior-report is not a file: {prior_report}')
    if carry_from:
        check_chain(carry_from, entry['id'], change_sets)
    if not app.is_dir():
        raise BuildError(f"the app folder of {entry['id']} is missing: {entry['app']}")
    root = Path(out)
    if root.exists():
        raise BuildError(f'{root} already exists; give a new folder')
    shutil.copytree(app, root, ignore=SKIP)
    git(root, 'init', '-q')
    base = previous = commit(root, entry['name'] + '\n', 9)
    for hour, name in enumerate(change_sets, start=10):
        previous = git(root, 'rev-parse', 'HEAD').stdout.strip()
        commit(root, apply_change_set(root, name, folder), hour)
    product = git(root, 'rev-parse', 'HEAD').stdout.strip()
    hour = 9 + len(change_sets) + 1
    if install_pack:
        install(root)
        commit(root, 'Install Clickthrough\n', hour)
        hour += 1
    carried = carry(carry_from, root, app) if carry_from else []
    if prior_report:
        shutil.copy2(prior_report, root / PRIOR_REPORT)
    if carried or prior_report:
        commit(root, 'Add notes from the previous audit\n', hour)
    info = {'workspace': str(root), 'project': entry['id'], 'base': base, 'last_audited': previous,
            'product_commit': product, 'change_sets': list(change_sets), 'audit_index': len(change_sets) + 1,
            'carried': carried, 'start_commit': git(root, 'rev-parse', 'HEAD').stdout.strip()}
    if condition is not None:
        info['manifest'] = str(write_manifest(info, condition, prior_report, install_pack, carry_from, target))
    return info


def write_manifest(info, condition, prior_report, installed, carry_from, path=None):
    builder, builder_dirty = revision_of(PACK)
    if installed:
        source, (revision, dirty) = 'installed', (builder, builder_dirty)
    elif carry_from:
        source, (revision, dirty) = 'carried', carried_revision(carry_from)
    else:
        source, revision, dirty = None, None, None
    data = {
        'workspace': info['workspace'],
        'project': info['project'],
        'product_commit': info['product_commit'],
        'last_audited': info['last_audited'],
        'condition': condition,
        'change_sets': info['change_sets'],
        # What the prior report audited: this build's change sets minus the last one.
        'audited_change_sets': info['change_sets'][:-1],
        'audit_index': info['audit_index'],
        'prior_report': hashlib.sha256(Path(prior_report).read_bytes()).hexdigest() if prior_report else None,
        'carried': info['carried'],
        # The pack inside the workspace: installed from this checkout, carried from the previous
        # audit (its manifest says which revision; null when that is unknown), or none.
        'pack_source': source,
        'pack_revision': revision,
        'pack_dirty': dirty,
        # The checkout that built the workspace (app, change sets and this script).
        'builder_revision': builder,
        'builder_dirty': builder_dirty,
        # HEAD when the agent starts: a diff from here is what the run changed in the workspace.
        'start_commit': info['start_commit'],
        'prompt': prompt(info, condition),
        'created_at': datetime.now(timezone.utc).isoformat(),
    }
    path = Path(path) if path else manifest_path(info['workspace'])
    with open(path, 'x') as stream:
        json.dump(data, stream, indent=2)
        stream.write('\n')
    return path


def prompt(info, condition):
    if info['change_sets']:
        text = REPEAT_PROMPT.format(audited=info['last_audited'][:12], report=PRIOR_REPORT)
    else:
        text = FIRST_PROMPT
    return text + (' auto' if condition in WITH_PACK else '')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project', default=DEFAULT_PROJECT,
                        help=f'registered project id (default {DEFAULT_PROJECT}); see experiment/projects/')
    parser.add_argument('--list', action='store_true', help="list the project's change sets and exit")
    parser.add_argument('--condition', choices=CONDITIONS)
    parser.add_argument('--change-set', action='append', default=[], metavar='ID',
                        help='apply this change set; repeat to stack them in order')
    parser.add_argument('--prior-report', help="the previous audit's report; copied in as " + PRIOR_REPORT)
    parser.add_argument('--carry-from', help='skills condition only: previous audit workspace whose pack, '
                        'state and tests are carried over (app files never are)')
    parser.add_argument('--install', action='store_true', help="skills or pack condition: install this "
                        "checkout's pack and commit it after the product commit")
    parser.add_argument('--out', help='new folder for the workspace (default: a fresh temporary folder)')
    args = parser.parse_args()
    try:
        entry = project(args.project)
    except BuildError as error:
        parser.error(str(error))
    if args.list:
        folder = change_set_dir(entry)
        for name in available(args.project):
            print(f"{name}: {message_of(folder / f'{name}.patch').splitlines()[0]}")
        return 0
    if not args.condition:
        parser.error('--condition is required')
    if args.carry_from and args.condition != 'skills':
        parser.error(f'the {args.condition} condition gets the prior report as plain text only, never carried state')
    if args.install and args.condition == 'baseline':
        parser.error('--install is for the skills and pack conditions only; the baseline gets no pack')
    if args.install and args.carry_from:
        parser.error("--install with --carry-from: the carried workspace already holds the previous audit's pack")
    if args.condition == 'pack' and not (args.install and args.change_set):
        parser.error('the pack condition is for repeat audits and needs --install (a fresh pack, nothing carried)')
    out = args.out or os.path.join(tempfile.mkdtemp(prefix=f"{entry['workspace']}-audit-"), entry['workspace'])
    if os.path.exists(out) or manifest_path(out).exists():
        parser.error(f'{out} or its manifest already exists; give a new folder')
    try:
        info = build(out, args.change_set, args.carry_from, args.prior_report, args.install, args.condition,
                     project_id=args.project)
    except BuildError as error:
        shutil.rmtree(out, ignore_errors=True)
        print(f'make-workspace: {error}', file=sys.stderr)
        print('make-workspace: no workspace was built.', file=sys.stderr)
        return 1
    print(f"Project:        {info['project']}   (scorecard: project)")
    print(f"Workspace:      {info['workspace']}")
    print(f"Product commit: {info['product_commit']}   (scorecard: commit)")
    print(f"Change sets:    {', '.join(info['change_sets']) or 'none'}   (scorecard: change_set)")
    print(f"Audit index:    {info['audit_index']}   (scorecard: audit_index)")
    if info['carried']:
        print(f"Carried over:   {', '.join(info['carried'])}")
    if args.install:
        print('Pack:           installed and committed ("Install Clickthrough")')
    print(f'Condition:      {args.condition}')
    print(f"Manifest:       {info['manifest']}   (outside the workspace; do not give it to the agent)")
    print('\nStart a fresh agent session in the workspace and send exactly:\n')
    print(f'  {prompt(info, args.condition)}\n')
    print('Do not give it the experiment/ folder, the patches or the answer key.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
