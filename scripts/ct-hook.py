#!/usr/bin/env python3
"""Claude Code Stop hook: before the agent says it is done, tell it when evidence is stale or failing.

Reads the hook JSON on stdin. Allows silently when the project has no registry,
when a stop hook is already continuing the turn, or when nothing the checker
reads has changed since a clear or blocking evaluation (the state is the product
fingerprint plus the registry, case cards, coverage, flow test files and the
receipts they point to). Otherwise runs `ct.py resume` (the checker's report plus
`stale_flows`; no model calls, bounded by a timeout) and blocks at most once per
state, naming the one command that reruns those flows
(`ct-parallel.py --needs-run --new-run --gate`). When the check cannot
run it allows, says the result is unverified, and does not remember that
outcome, so the next stop checks again. It only reads and reports: it never
edits the product, the registry or settings, and never runs the project's
tests. Its one write is a small state file under .clickthrough/runs/.

On SessionStart it only adds context: when the checker reports untested, stale or failing
flows it tells the agent that an audit is in progress, with counts, up to five flow ids and
the resume command (at most 1,500 characters). It prints `{}` on any problem, never blocks
and writes nothing.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

STATE = '.clickthrough/runs/hook-state.json'
TIMEOUT = 30  # seconds for the checker; override with CT_HOOK_TIMEOUT
FAILING = ('fail', 'likely_broken')
MAX_CONTEXT = 1500  # characters of SessionStart context (Claude Code's own cap is 10,000)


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
    """Digest of the audit files the checker reads, which the product fingerprint leaves out."""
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
    """Run `ct.py resume`: (report, None), or (None, why it could not run).

    The report is the checker's (`errors`, per-flow `status`) plus `stale_flows`: the flows marked
    pass whose receipt no longer matches the product, from the gate's own receipt test."""
    timeout = TIMEOUT
    installed = root / '.clickthrough/bin/ct.py'  # the checked tree's own pack version
    runner = installed if installed.is_file() else here / 'ct.py'
    try:
        timeout = float(os.environ.get('CT_HOOK_TIMEOUT', TIMEOUT))
        run = subprocess.run([sys.executable, str(runner), '--project', str(root), 'resume'], cwd=root,
                             capture_output=True, text=True, timeout=timeout)
        report = json.loads(run.stdout)
        if run.returncode != 0 or not isinstance(report, dict):
            raise ValueError(f'ct.py resume exited {run.returncode}')
        if not isinstance(report.get('stale_flows'), list):
            raise ValueError('ct.py resume did not list stale_flows; reinstall Clickthrough to update .clickthrough/bin')
    except subprocess.TimeoutExpired:
        return None, f'Clickthrough check timed out after {timeout:g}s: product changes are unverified.'
    except (OSError, ValueError) as exc:
        return None, f'Clickthrough check could not run ({exc}): product changes are unverified.'
    return report, None


def stale_ids(report):
    return sorted({i for i in report['stale_flows'] if isinstance(i, str)})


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
        stale = stale_ids(report)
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
    stale = stale_ids(report)
    failing = flow_ids(report, FAILING)
    if not stale and not failing:
        if errors:
            return 'unverified', (f'Clickthrough audit data has {len(errors)} error(s), so changes are unverified. '
                                  f'First: {errors[0][:200]}')
        return 'clear', ''
    command = (tool(root, here, 'ct-parallel.py') + ' --needs-run --new-run --gate --update --target <target> '
               '--environment "<where it runs>" -- <the flows\' test command, such as python3 {test_file}>')
    parts = []
    if stale:
        parts.append('stale evidence (product changed since they last ran): ' + short(stale))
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
        state = identity(root)['product_sha256'] + ':' + audit_inputs(root)
    except Exception as exc:
        return allow(f'Clickthrough hook could not fingerprint the product ({exc}): changes are unverified.')
    try:
        previous = json.loads((root / STATE).read_text())
    except (OSError, ValueError):
        previous = None
    if isinstance(previous, dict) and previous.get('state') == state and previous.get('outcome') in ('clear', 'blocked'):
        return allow()  # already said what there is to say about this exact state
    outcome, text = evaluate(root, here)
    if outcome != 'unverified':  # a check that could not run proves nothing; try again next stop
        try:
            atomic_json(root / STATE, {'version': 2, 'state': state, 'outcome': outcome})
        except OSError:
            pass
    if outcome == 'blocked':
        print(json.dumps({'decision': 'block', 'reason': text}))
    else:
        allow(text or None)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:  # a broken hook must never trap the agent
        allow(f'Clickthrough hook failed ({exc}): changes are unverified.')
    sys.exit(0)
