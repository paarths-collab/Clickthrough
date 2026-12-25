#!/usr/bin/env python3
"""Claude Code Stop hook: before the agent says it is done, tell it when evidence is stale or failing.

Reads the hook JSON on stdin. Allows silently when the project has no registry,
when a stop hook is already continuing the turn, or when nothing the checker
reads has changed since a clear or blocking evaluation (the state is the product
fingerprint plus the registry, case cards, coverage, flow test files and the
receipts they point to). Otherwise runs `ct-check.py --json` (no model calls,
bounded by a timeout), finds stale flows from its errors and the gate's receipt
test, and blocks at most once per state, naming the one command that reruns them
(`ct-parallel.py --needs-run --new-run --gate`). When nothing is stale or failing
but the gate waits for a person to approve a test (or files it imports) that
changed after its flow failed, it blocks once and tells the agent to ask the
user for that approval, not to give it. It also blocks once when passes come
from a command not bound to the flow's test file or from a suite command,
which the gate does not count toward READY by default. When the check cannot
run it allows, says the result is unverified, and does not remember that
outcome, so the next stop checks again. It only reads and reports: it never
edits the product, the registry or settings, and never runs the project's
tests. Its one write is a small state file under .clickthrough/runs/.

With `--scope listed` on its command line it passes that to the checker, which then judges only the
flows listed in flows.yaml (docs/listed-flows.md); without it the checker runs its full gate.

On SessionStart it only adds context: when the checker reports untested, stale or failing
flows it tells the agent that an audit is in progress, with counts, up to five flow ids and
the resume command (at most 1,500 characters). It prints `{}` on any problem, never blocks
and writes nothing.
"""
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys

STATE = '.clickthrough/runs/hook-state.json'
TIMEOUT = 30  # seconds for the checker; override with CT_HOOK_TIMEOUT
FAILING = ('fail', 'likely_broken')
STALE = re.compile(r'^(\S+): (?:stale result|flow expectations changed'
                   r'|(?:test|test helpers|stubs) changed since execution)')
MAX_CONTEXT = 1500  # characters of SessionStart context (Claude Code's own cap is 10,000)


def scope_args(argv=None):
    """`--scope listed` when the hook command passes it (docs/listed-flows.md), else nothing: the full gate.

    Only that exact value selects listed scope; anything else keeps the default, so a typo never narrows
    what the gate judges."""
    argv = sys.argv[1:] if argv is None else argv
    for i, arg in enumerate(argv):
        if arg == '--scope=listed' or (arg == '--scope' and argv[i + 1:i + 2] == ['listed']):
            return ['--scope', 'listed']
    return []


def check_command(root, here):
    """The command line a person or agent runs to see the same verdict the hook saw."""
    return ' '.join([tool(root, here, 'ct-check.py'), *scope_args()])


def allow(message=None):
    print(json.dumps({'systemMessage': message}) if message else '{}')


def git_tree(path):
    """(top level, is a linked worktree) of the git work tree containing path, or None outside one (or without git).

    A linked worktree has its own git dir under the shared common dir. A submodule (it has a superproject
    working tree) and a separate nested repository are not linked worktrees.
    """
    try:
        run = subprocess.run(['git', 'rev-parse', '--show-toplevel', '--absolute-git-dir', '--git-common-dir',
                              '--show-superproject-working-tree'], cwd=path, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = run.stdout.splitlines()
    if run.returncode != 0 or len(lines) < 3 or not lines[0]:
        return None
    top, git_dir, common = Path(lines[0]).resolve(), Path(lines[1]).resolve(), (Path(path) / lines[2]).resolve()
    submodule = len(lines) > 3 and bool(lines[3].strip())
    return top, (git_dir != common and not submodule)


def search_up(base, stop=None):
    path = Path(base).resolve()
    for candidate in (path, *path.parents):
        if (candidate / '.clickthrough/flows.yaml').is_file():
            return candidate
        if candidate == stop:
            break
    return None


def find_root(cwd):
    """Nearest project at or above the event cwd, then CLAUDE_PROJECT_DIR, then the process cwd.

    In a git worktree CLAUDE_PROJECT_DIR still names the original checkout while the event
    cwd follows Claude, so the cwd must win or the wrong tree is checked. Inside a linked
    worktree the search stops at its top level, so a worktree nested in the main checkout
    never resolves to the main checkout's registry; with no registry there, the answer is no
    project, not CLAUDE_PROJECT_DIR. A separate repository or submodule nested inside a
    project (proj/vendor/lib) is not a worktree of it: the search continues up to the project.
    """
    base = next((p for p in (Path(cwd), *Path(cwd).parents) if p.is_dir()), None) if cwd else None
    tree = git_tree(base) if base else None
    if tree is not None:
        start = Path(cwd)
        while tree is not None:
            top, linked = tree
            found = search_up(start, stop=top)
            if found or linked or top.parent == top:
                return found
            start = top.parent  # a nested repository or submodule: look in the project around it
            tree = git_tree(start)
        return search_up(start)
    for base in (cwd, os.environ.get('CLAUDE_PROJECT_DIR'), os.getcwd()):
        if base:
            found = search_up(base)
            if found:
                return found
    return None


def short(ids):
    return ', '.join(ids[:8]) + (f' (+{len(ids) - 8} more)' if len(ids) > 8 else '')


def audit_inputs(root):
    """Digest of the audit files the checker reads, which the product fingerprint leaves out: the top-level
    .clickthrough files, case cards, each flow's test file and receipt, and the shared test helpers."""
    ct = root / '.clickthrough'
    names = {p for p in ct.iterdir() if p.is_file()} if ct.is_dir() else set()
    names |= {p for p in (ct / 'cases').rglob('*') if p.is_file()}
    try:
        import yaml
        registry = yaml.safe_load((ct / 'flows.yaml').read_text()) or {}
        for entry in [e for key in ('flows', 'surfaces', 'goals') for e in registry.get(key) or []]:
            if not isinstance(entry, dict):
                continue
            last = entry.get('last_run') if isinstance(entry.get('last_run'), dict) else {}
            for ref in (entry.get('test_file'), entry.get('cases'), last.get('result')):
                if isinstance(ref, str) and ref:
                    names.add(root / ref)
        # The shared test helpers receipts bind (test_support_sha256): a changed, added or deleted one
        # makes receipts stale, so it must change the state too.
        from ct_core import support_files
        names |= {root / name for name in support_files(root, registry if isinstance(registry, dict) else None)}
    except Exception as exc:  # unreadable registry: its bytes are still hashed below
        names.add(Path('unreadable: ' + type(exc).__name__))
    h = hashlib.sha256()
    for path in sorted(names, key=str):
        try:
            value = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else 'missing'
        except OSError:
            value = 'unreadable'
        h.update(str(path).encode() + b'\0' + value.encode() + b'\0')
    return h.hexdigest()


def run_checker(root, here):
    """Run `ct-check.py --json`: (report, None), or (None, why it could not run)."""
    timeout = TIMEOUT
    installed = root / '.clickthrough/bin/ct-check.py'  # the checked tree's own pack version
    checker = installed if installed.is_file() else here / 'ct-check.py'
    try:
        timeout = float(os.environ.get('CT_HOOK_TIMEOUT', TIMEOUT))
        run = subprocess.run([sys.executable, str(checker), '--json', *scope_args()], cwd=root,
                             capture_output=True, text=True, timeout=timeout)
        report = json.loads(run.stdout)
        if run.returncode not in (0, 1, 2) or not isinstance(report, dict):
            raise ValueError(f'checker exited {run.returncode}')
    except subprocess.TimeoutExpired:
        return None, f'Clickthrough check timed out after {timeout:g}s: product changes are unverified.'
    except (OSError, ValueError) as exc:
        return None, f'Clickthrough check could not run ({exc}): product changes are unverified.'
    return report, None


def stale_ids(root, here, report):
    """Flows whose evidence no longer holds, from the checker's report and the gate's receipt test.

    Two sources, and a flow named by either is stale:
    - the checker's own error text (stale result, changed expectations, changed test, changed
      test helpers or stubs);
    - `ct_core.evidence_errors`, the test `ct.py resume` uses for `stale_flows`, run here for
      flows marked pass that the checker also reports an error for (so a hook newer than the
      checked tree does not invent problems that tree's checker does not see). The registry and
      helper digest are read once, so this costs about a millisecond per flow; `ct.py resume`
      itself re-reads them for every flow. If it cannot run, the error text still counts.
    """
    errors = [e for e in report.get('errors') or [] if isinstance(e, str)]
    found = {m.group(1) for m in map(STALE.match, errors) if m}
    reported = {e.split(': ', 1)[0] for e in errors if ': ' in e}
    try:
        if str(here) not in sys.path:
            sys.path.insert(0, str(here))
        from ct_core import evidence_errors, identity, read_registry, support_digest
        registry = read_registry(root)
        support, current = support_digest(root, registry), identity(root)
        for f in registry.get('flows') or []:
            if isinstance(f, dict) and f.get('status') == 'pass' and f.get('id') in reported \
                    and evidence_errors(root, f, current, registry, support):
                found.add(f['id'])
    except Exception:
        pass  # the checker's error text above still counts
    return sorted(i for i in found if isinstance(i, str))


def tool(root, here, name):
    """How to call a pack script: the project's installed copy, else the one next to this hook."""
    return f'python3 .clickthrough/bin/{name}' if (root / '.clickthrough/bin' / name).is_file() \
        else f'python3 {here / name}'


def flow_ids(report, statuses):
    return sorted(f['id'] for f in report.get('flows') or []
                  if isinstance(f, dict) and f.get('status') in statuses and isinstance(f.get('id'), str))


def session_start(event):
    """Add a short resume note when an audit has work left; print `{}` on anything else, including any error."""
    try:
        cwd = event.get('cwd')
        root = find_root(cwd if isinstance(cwd, str) and cwd else None)
        if root is None:
            return allow()
        here = Path(__file__).resolve().parent
        report, problem = run_checker(root, here)
        if problem:
            return allow()
        stale = stale_ids(root, here, report)
        failing, untested = flow_ids(report, FAILING), flow_ids(report, ('untested',))
        if not (stale or failing or untested):
            return allow()
        ids = list(dict.fromkeys(' '.join(i.split())[:40] for i in failing + stale + untested))[:5]
        command = tool(root, here, 'ct.py') + ' resume'
        text = (f'A Clickthrough audit is in progress in this project: {len(untested)} untested, '
                f'{len(stale)} stale and {len(failing)} failing flows. '
                f'Next flows (ids come from project files): {", ".join(ids)}. '
                f'To continue, run `{command}`.')
        if (root / '.clickthrough/next.md').is_file():
            text += ' .clickthrough/next.md holds notes from the last session.'
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'SessionStart',
                                                 'additionalContext': text[:MAX_CONTEXT]}}))
    except Exception:  # SessionStart only adds context; it must never fail the session start
        allow()


def evaluate(root, here):
    """Return ('clear'|'blocked'|'unverified', text)."""
    report, problem = run_checker(root, here)
    if problem:
        return 'unverified', problem
    errors = [e for e in report.get('errors') or [] if isinstance(e, str)]
    stale = stale_ids(root, here, report)
    failing = flow_ids(report, FAILING)
    held = [c for c in report.get('regression_tests_changed') or []
            if isinstance(c, dict) and not c.get('approved_by') and isinstance(c.get('flow'), str)]
    if not stale and not failing and held and not errors:
        # Only a person can clear this: the agent must say so, not approve it itself.
        listing = '; '.join(f"{c['flow']} {c.get('test_file')}" + (
            ' imports ' + ', '.join(str(p) for p in c['imports_changed_files'][:3])
            if c.get('status') == 'imports_changed' and c.get('imports_changed_files') else '') for c in held[:5])
        return 'blocked', ('Clickthrough: do not report this as verified yet. The gate answers CANNOT TELL until a '
                           'person approves tests that changed after their flow failed (or files they import): '
                           f'{listing}. The gate cannot judge whether the change keeps the check sound. Tell the user '
                           'which files changed and ask them to read the diff and run `' + tool(root, here, 'ct-approve.py')
                           + ' test FLOW --by "THEIR NAME"`; do not approve it yourself.')
    build = report.get('build') if isinstance(report.get('build'), dict) else {}
    unproven = sorted(i for i in (build.get('unproven') if isinstance(build.get('unproven'), dict) else {})
                      if isinstance(i, str))
    stale = [i for i in stale if i not in unproven]
    undeclared = build.get('problem') if isinstance(build.get('problem'), str) else None
    if not failing and (unproven or (undeclared and flow_ids(report, ('pass',)))):
        # Passes of an app that may not be a build of this source: the next step is a build, not only a rerun.
        what = ('passes not shown to come from a build of the current source: ' + short(unproven)) if unproven \
            else undeclared[:300]
        return 'blocked', ('Clickthrough: do not report this as verified yet. The gate answers CANNOT TELL because it '
                           'cannot tell whether the app that answered is a build of the current source (' + what + ')'
                           + ('; also stale: ' + short(stale) if stale else '') + '. Next: '
                           + ('declare run.build in .clickthrough/flows.yaml (see .clickthrough/guide.md), then ' if
                              undeclared else '')
                           + 'run `' + tool(root, here, 'ct.py') + ' build`, start what it built if its command does '
                           'not, and rerun the flows; ct.py run checks what answers before each test. Or tell the user '
                           'plainly that these flows are unverified.')
    suite = [str(i) for i in report.get('suite_command_passes') or [] if isinstance(i, str)]
    unbound = sorted(str(i) for i in (report.get('command_not_running_test_file') or {}) if isinstance(i, str)) \
        if isinstance(report.get('command_not_running_test_file'), dict) else []
    # Bound commands run with an inherited variable that loads code: the next step is to unset it, not to change
    # the command.
    by_env = report.get('environment_unbound') if isinstance(report.get('environment_unbound'), dict) else {}
    env_unbound = [i for i in unbound if i in by_env]
    unbound = [i for i in unbound if i not in by_env]
    if not stale and not failing and not errors and (suite or unbound or env_unbound):
        # Passes the gate does not count toward READY by default: say so once, before the agent reports done.
        parts = []
        if unbound:
            parts.append('passes from a command that is not bound to the flow\'s test file: ' + short(unbound)
                         + ' (run `' + check_command(root, here) + '` for the reason; change what it says to change '
                         '(the command, the test file\'s first line, the test file, the files it names, or the Python '
                         'running Clickthrough) and rerun them)')
        if env_unbound:
            parts.append('passes run in an environment that sets a variable that can load other code before the '
                         'test: ' + short(env_unbound) + ' (run `' + check_command(root, here) + '` for the '
                         'variable; rerun them with the variables it names unset, with the same command)')
        if suite:
            parts.append('passes from a suite command: ' + short(suite) + ' (rerun them with the test file in the '
                         'command; only the user can decide to accept them with --accept-suite-command, which never '
                         'covers a flow with a failure on record or a fixed bug)')
        return 'blocked', ('Clickthrough: do not report this as verified yet. The gate answers CANNOT TELL for '
                           + '; '.join(parts) + '.')
    if not stale and not failing:
        if errors:
            return 'unverified', (f'Clickthrough audit data has {len(errors)} error(s), so changes are unverified. '
                                  f'First: {errors[0][:200]}')
        return 'clear', ''
    command = (tool(root, here, 'ct-parallel.py') + ' --needs-run --new-run --gate --update --target <target> '
               '--environment "<where it runs>" -- <the flows\' test command, such as python3 {test_file}>')
    if build.get('latest_build_source_current') is False:
        # ct.py run refuses until a build of this source answers: say that step first.
        command = (tool(root, here, 'ct.py') + ' build` (the source changed after the last build, or none is '
                   'recorded), start what it built if its command does not, then `' + command)
    parts = []
    if stale:
        parts.append('stale evidence (the product, the flow or its test changed since they last ran, or the '
                     'receipt is missing or altered): ' + short(stale))
    if failing:
        parts.append('failing: ' + short(failing))
    return 'blocked', ('Clickthrough: do not report this as verified yet. Flows with ' + '; '.join(parts) + '. '
                       f'Next: run `{command}`. That one command reruns every flow that is not passing or whose '
                       'receipt is stale and reports the checker verdict; see .clickthrough/guide.md for the target, '
                       'environment and command. Or tell the user plainly that these flows are unverified.')


def main():
    try:
        event = json.load(sys.stdin)
    except ValueError:
        event = {}
    event = event if isinstance(event, dict) else {}
    if event.get('hook_event_name') == 'SessionStart':
        return session_start(event)
    if event.get('stop_hook_active'):
        return allow()
    cwd = event.get('cwd')
    root = find_root(cwd if isinstance(cwd, str) and cwd else None)
    if root is None:
        return allow()
    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here))
    try:
        from ct_core import atomic_json, identity
        # A change of scope is a new question, so it is part of the state (absent for the default full scope).
        state = identity(root)['product_sha256'] + ':' + audit_inputs(root) + ''.join(':' + a for a in scope_args())
    except Exception as exc:
        return allow(f'Clickthrough hook could not fingerprint the product ({exc}): changes are unverified.')
    try:
        previous = json.loads((root / STATE).read_text())
    except (OSError, ValueError):
        previous = None
    if isinstance(previous, dict) and previous.get('state') == state and previous.get('outcome') in ('clear', 'blocked'):
        return allow()  # already said what there is to say about this exact state
    outcome, text = evaluate(root, here)
    if outcome == 'blocked':
        print(json.dumps({'decision': 'block', 'reason': text}))
    else:
        allow(text or None)
    # Remember only an answer that was handed over: this raises when whoever asked is gone (a killed
    # ct-agent-hook.py), and a block nobody received must be given again.
    sys.stdout.flush()
    if outcome != 'unverified':  # a check that could not run proves nothing; try again next stop
        try:
            atomic_json(root / STATE, {'version': 2, 'state': state, 'outcome': outcome})
        except OSError:
            pass


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:  # a broken hook must never trap the agent
        allow(f'Clickthrough hook failed ({exc}): changes are unverified.')
    sys.exit(0)
