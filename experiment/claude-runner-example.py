#!/usr/bin/env python3
"""Example runner for run-cohort.py: one fresh headless Claude Code session per call, confined.

  run-cohort.py ... --runner 'python3 experiment/claude-runner-example.py'

An example to read and adapt, not a default: nothing runs unless you pass it
as --runner. Request on stdin: {prompt, workspace, condition, fresh_session,
max_cost_usd, timeout_seconds}. Reply on stdout: {answer, harness, model,
tokens, cost_usd, session_log}. Any failure exits non-zero with a message, so
run-cohort.py stops the cohort and records the cost as unknown.

Environment (nothing is chosen for you):
  CT_MODEL                 required: the --model given to claude (e.g. sonnet)
  CT_BUDGET                required: passed to the agent (small, medium, large
                           or metered); unset, the pack in auto mode only discovers
  CT_RUNNER_DENY_READ      folders the agent may not read, separated by the
                           path separator: the scratch folder holding the
                           workspaces and the results; this checkout,
                           ~/.claude/projects and CT_RUNNER_STATE are always
                           denied
  CT_RUNNER_ALLOW_READ     folders to allow again inside a denied one (a tool venv)
  CT_RUNNER_AGENT_TMPDIR   TMPDIR for the agent, when run-cohort.py itself was
                           started with a TMPDIR the agent may not read
  CT_RUNNER_STATE          folder for every run's settings and records, the
                           same for the whole cohort (default: ct-runner-state
                           in the temporary folder); never inside the workspace
  CT_RUNNER_IDLE_SECONDS   how long the session log must be still after the
                           final turn before the session is stopped (default 300)
  CT_RUNNER_KEEP_ENV       names of CLAUDE*/ANTHROPIC_* variables to pass on
                           (all others are removed, so an API key is not used
                           unless you name it here)
  CT_EFFORT                optional: passed as --effort, the same for every run

Optional request fields (run-cohort.py --revisions sends them):
  mcp_servers   {"clickthrough": <its .mcp.json entry>}: that one server is
                given with --mcp-config (still --strict-mcp-config, so no other
                server loads) and its tools are allowed; any other name is
                refused. ${CLAUDE_PROJECT_DIR:-.} in it becomes the workspace.
  deny_read     more folders the agent may not read (the pack exports, results)

What it does, all of it the same for both conditions:
  - refuses a workspace inside this checkout, or one holding a file of
    experiment/answer-key or experiment/change-sets (by content or name);
  - passes the cap as --max-budget-usd and the prompt as given, nothing else;
  - writes a settings file outside the workspace: Bash, Read, Edit, Write,
    Glob and Grep allowed without a prompt, Bash only inside Claude Code's OS
    sandbox with no way out of it, reads of the denied folders refused, local
    servers allowed, network only to the npm, PyPI and Playwright download
    hosts. A denied folder that holds the workspace is denied to the sandbox
    whole (the workspace reopened) and to the Read tool entry by entry, as it
    is when the session starts: so earlier runs' workspaces and answers are
    refused to both. --permission-mode acceptEdits with --permission-prompts none denies
    anything else that would ask;
  - --strict-mcp-config (no MCP servers of yours), --no-chrome, and a fixed
    --session-id so the session log can be found;
  - claude -p can stay alive after its final turn while a server the agent
    started in the background is running. When the session log ends with a
    finished turn and has not grown for CT_RUNNER_IDLE_SECONDS, the answer and
    the cost are read from the log and the session is stopped;
  - after the session, whatever it left running is stopped: its process
    group, any process whose command line or current folder is in the
    workspace, and any process whose environment holds the session's
    CT_RUNNER_SESSION marker (a process that clears its environment and
    leaves the workspace is not found);
  - the session is stopped a fifth of run-cohort.py's timeout before it, at
    most a minute, and stopping fits in that margin, so the runner returns
    before run-cohort.py kills it.

Checked against `claude --help` of Claude Code 2.1.337. The result fields
(result, total_cost_usd, usage, modelUsage, session_id) and the log lines it
reads (assistant stop_reason, cost-state totalCostUSD) are what that version
wrote; confirm them on one cheap run before a cohort. The sandbox needs an OS
that Claude Code can sandbox on; with failIfUnavailable the session refuses to
start without it.

Not installed into projects; it is a tool for evaluating the pack itself.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
PACK = HERE.parent
HOME = Path.home()
KINDS = ('input_tokens', 'output_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens')
NETWORK = ['registry.npmjs.org', 'pypi.org', 'files.pythonhosted.org', 'cdn.playwright.dev',
           'playwright.download.prss.microsoft.com', 'playwright.azureedge.net']


class Refused(Exception):
    pass


def folders(name):
    return [str(Path(p).expanduser().resolve()) for p in os.environ.get(name, '').split(os.pathsep) if p.strip()]


def read_rules(denied, workspace):
    """Read rules for the denied folders. A Read rule cannot be reopened for the workspace, so a denied folder
    holding it is denied entry by entry instead: everything in it that is not on the way to the workspace, as
    it is when the session starts. Earlier runs' workspaces and records are there by then."""
    rules = []
    for folder in denied:
        top = Path(folder)
        if workspace != top and top not in workspace.parents:
            rules.append(f'Read(/{top}/**)')
            continue
        current = top
        for part in workspace.relative_to(top).parts:
            try:
                entries = sorted(current.iterdir())
            except OSError:
                entries = []
            for entry in entries:
                if entry.name != part:
                    whole = entry.is_dir() and not entry.is_symlink()
                    rules.append(f'Read(/{entry}/**)' if whole else f'Read(/{entry})')
            current = current / part
    return list(dict.fromkeys(rules))


def settings_for(workspace, state, extra_deny=(), mcp=False):
    # The runner's own records hold every earlier run's answer, so they are always denied.
    deny = list(dict.fromkeys([str(PACK), str(HOME / '.claude' / 'projects'), str(state)]
                              + folders('CT_RUNNER_DENY_READ')
                              + [str(Path(p).expanduser().resolve()) for p in extra_deny]))
    return {
        'permissions': {
            # Without an allow rule for Bash, compound commands (a variable, &&, a background start)
            # ask for approval; with nobody to answer they are denied and the agent stops trying to
            # run the product. Bash stays inside the OS sandbox below, so the denied folders stay
            # unreadable to it; the sandbox's allowRead reopens the workspace for Bash.
            'allow': ['Bash', 'Read', 'Edit', 'Write', 'Glob', 'Grep'] + (['mcp__clickthrough'] if mcp else []),
            'deny': read_rules(deny, workspace) + ['WebSearch'],
        },
        'sandbox': {
            'enabled': True,
            'failIfUnavailable': True,
            'autoAllowBashIfSandboxed': True,
            'allowUnsandboxedCommands': False,
            'filesystem': {
                'denyRead': deny,
                'allowRead': [str(workspace)] + folders('CT_RUNNER_ALLOW_READ'),
                'allowWrite': [str(HOME / '.npm'), str(HOME / '.cache'), str(HOME / 'Library' / 'Caches')],
            },
            'network': {'allowLocalBinding': True, 'allowedDomains': NETWORK},
        },
    }


def agent_env():
    keep = set(os.environ.get('CT_RUNNER_KEEP_ENV', '').replace(',', ' ').split())
    env = {k: v for k, v in os.environ.items()
           if k in keep or not (k.startswith('CLAUDE') or k.startswith('ANTHROPIC_') or k.startswith('CT_RUNNER_'))}
    if os.environ.get('CT_RUNNER_AGENT_TMPDIR'):
        env['TMPDIR'] = os.environ['CT_RUNNER_AGENT_TMPDIR']
    return env


def key_check(workspace):
    """Files of the answer key or the change sets inside the workspace, by content or by name."""
    secret = {}
    for path in sorted((HERE / 'answer-key').glob('*')) + sorted((HERE / 'change-sets').glob('*')) \
            + sorted((HERE / 'scenario-changes').glob('*')) + [HERE / 'revision-scenarios.json']:
        if path.is_file():
            secret[hashlib.sha256(path.read_bytes()).hexdigest()] = path.name
    names = set(secret.values()) | {'answer-key', 'change-sets', 'scenario-changes'}
    found, checked = [], 0
    for path in workspace.rglob('*'):
        if '.git' in path.relative_to(workspace).parts:
            continue
        if path.name in names:
            found.append(str(path.relative_to(workspace)))
        if path.is_file() and not path.is_symlink():
            checked += 1
            if hashlib.sha256(path.read_bytes()).hexdigest() in secret:
                found.append(str(path.relative_to(workspace)))
    return {'files_checked': checked, 'key_files_known': len(secret), 'found': sorted(set(found))}


def read_request():
    request = json.load(sys.stdin)
    if not isinstance(request, dict) or not isinstance(request.get('prompt'), str) or not request['prompt'].strip():
        raise Refused('the request has no prompt')
    cap, timeout = request.get('max_cost_usd'), request.get('timeout_seconds')
    for name, value in (('max_cost_usd', cap), ('timeout_seconds', timeout)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise Refused(f'the request has no positive {name}; refusing to start a session without it')
    for name in ('CT_MODEL', 'CT_BUDGET'):
        if not os.environ.get(name, '').strip():
            raise Refused(f'{name} is not set; see the docstring of this file')
    servers = request.get('mcp_servers')
    if servers is not None and (not isinstance(servers, dict) or set(servers) - {'clickthrough'}
                                or not isinstance(servers.get('clickthrough', {}), dict)):
        raise Refused('mcp_servers may name the clickthrough server only')
    deny = request.get('deny_read', [])
    if not isinstance(deny, list) or not all(isinstance(d, str) and d for d in deny):
        raise Refused('deny_read must be a list of folders')
    workspace = Path(str(request.get('workspace', ''))).resolve()
    if not workspace.is_dir():
        raise Refused(f'workspace {workspace} is not a folder')
    if workspace == PACK or PACK in workspace.parents:
        raise Refused('the workspace is inside this checkout; the agent could read the answer key')
    return request, workspace


def log_path(session_id):
    hits = sorted((HOME / '.claude' / 'projects').glob(f'*/{session_id}.jsonl'))
    return hits[0] if hits else None


def log_lines(log):
    with open(log, encoding='utf-8', errors='replace') as stream:
        for line in stream:
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict):
                yield data


def finished_turn(log):
    reason = None
    for data in log_lines(log):
        if data.get('type') == 'assistant':
            reason = (data.get('message') or {}).get('stop_reason')
    return reason == 'end_turn'


def final_from_log(log):
    """The text after the last user line, the model, and the last cost the log records."""
    texts, cost, model = [], None, None
    for data in log_lines(log):
        kind, message = data.get('type'), data.get('message') or {}
        if kind == 'user' and not data.get('isSidechain'):
            texts = []
        elif kind == 'assistant' and not data.get('isSidechain'):
            model = message.get('model') or model
            texts += [b['text'] for b in message.get('content') or []
                      if isinstance(b, dict) and b.get('type') == 'text' and isinstance(b.get('text'), str)]
        elif kind == 'cost-state' and isinstance(data.get('totalCostUSD'), (int, float)):
            cost = data['totalCostUSD']
    return {'answer': '\n\n'.join(texts), 'cost_usd': cost, 'model': model}


def alive_group(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except OSError:
        return False


def stop_group(pgid, term_wait, kill_wait):
    """SIGTERM the session's process group, then SIGKILL whatever is still there."""
    for sig, wait in ((signal.SIGTERM, term_wait), (signal.SIGKILL, kill_wait)):
        try:
            os.killpg(pgid, sig)
        except OSError:
            return
        end = time.monotonic() + wait
        while time.monotonic() < end and alive_group(pgid):
            time.sleep(0.1)


def started_from(workspace, marker):
    """Processes whose command line names the workspace, whose current folder is in it, or whose environment
    holds the session's marker (a daemon that left the workspace and its session still carries it)."""
    own = {os.getpid(), os.getppid()}
    pids = set()
    listing = subprocess.run(['ps', '-A', '-o', 'pid=,args='], capture_output=True, text=True,
                             encoding='utf-8', errors='replace').stdout
    for line in listing.splitlines():
        pid, _, command = line.strip().partition(' ')
        if pid.isdigit() and str(workspace) in command:
            pids.add(int(pid))
    proc = Path('/proc')
    if proc.is_dir():
        for entry in proc.iterdir():
            if entry.name.isdigit():
                try:
                    cwd = Path(os.readlink(entry / 'cwd'))
                except OSError:
                    cwd = None
                if cwd is not None and (cwd == workspace or workspace in cwd.parents):
                    pids.add(int(entry.name))
                try:
                    if marker.encode() in (entry / 'environ').read_bytes().split(b'\0'):
                        pids.add(int(entry.name))
                except OSError:
                    pass
        return sorted(pids - own)
    # ps -E adds each process's environment (the user's own processes) after its command line.
    listing = subprocess.run(['ps', '-A', '-E', '-ww', '-o', 'pid=,command='], capture_output=True, text=True,
                             encoding='utf-8', errors='replace').stdout
    for line in listing.splitlines():
        pid, _, command = line.strip().partition(' ')
        if pid.isdigit() and marker in command.split(' '):
            pids.add(int(pid))
    if shutil.which('lsof'):
        out = subprocess.run(['lsof', '-a', '-d', 'cwd', '-Fpn'], capture_output=True, text=True,
                             encoding='utf-8', errors='replace').stdout
        current = None
        for line in out.splitlines():
            if line.startswith('p') and line[1:].isdigit():
                current = int(line[1:])
            elif line.startswith('n') and current and (line[1:] == str(workspace)
                                                        or line[1:].startswith(str(workspace) + '/')):
                pids.add(current)
    return sorted(pids - own)


def stop_leftovers(workspace, marker, pause):
    pids = started_from(workspace, marker)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in pids:
            try:
                os.kill(pid, sig)
            except OSError:
                pass
        if sig == signal.SIGTERM and pids:
            time.sleep(pause)
    return pids


def mcp_config(servers, workspace):
    """The --mcp-config file content: the clickthrough server only, with the workspace written in."""
    def fill(value):
        if isinstance(value, str):
            return value.replace('${CLAUDE_PROJECT_DIR:-.}', str(workspace)).replace('${CLAUDE_PROJECT_DIR}',
                                                                                       str(workspace))
        if isinstance(value, list):
            return [fill(v) for v in value]
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        return value
    return {'mcpServers': {'clickthrough': fill(servers['clickthrough'])}}


def claude_command(prompt, max_cost_usd, model, settings, session_id, mcp_path=None, effort=None):
    """The exact claude command line of one session (also printed by run-cohort.py --dry-run)."""
    cap = repr(float(max_cost_usd))  # every digit: a rounded cap could be above the one asked for
    command = ['claude', '-p', prompt, '--output-format', 'json',
               '--max-budget-usd', cap[:-2] if cap.endswith('.0') else cap, '--model', model,
               '--permission-mode', 'acceptEdits', '--permission-prompts', 'none',
               '--settings', str(settings), '--strict-mcp-config', '--no-chrome', '--session-id', session_id]
    if mcp_path:
        command += ['--mcp-config', str(mcp_path)]
    if effort:
        command += ['--effort', effort]
    return command


def run(request, workspace):
    check = key_check(workspace)
    if check['found']:
        raise Refused(f"answer-key material inside the workspace: {check['found']}")
    # One folder for every call, so a later session is denied all earlier answers, not only its own folder.
    state = Path(os.environ.get('CT_RUNNER_STATE') or Path(tempfile.gettempdir()) / 'ct-runner-state').resolve()
    if state == workspace or workspace in state.parents:
        raise Refused('CT_RUNNER_STATE is inside the workspace; the agent would see its settings')
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    session_id = str(uuid.uuid4())
    settings = state / f'{session_id}.settings.json'
    servers = request.get('mcp_servers')
    settings.write_text(json.dumps(settings_for(workspace, state, request.get('deny_read', []), bool(servers)),
                                   indent=2) + '\n', encoding='utf-8')
    mcp_path = None
    if servers:
        mcp_path = state / f'{session_id}.mcp.json'
        mcp_path.write_text(json.dumps(mcp_config(servers, workspace), indent=2) + '\n', encoding='utf-8')
    model = os.environ['CT_MODEL'].strip()
    command = claude_command(request['prompt'], request['max_cost_usd'], model, settings, session_id, mcp_path,
                             os.environ.get('CT_EFFORT', '').strip() or None)
    timeout = float(request['timeout_seconds'])
    # Stopping takes up to a quarter of the margin for SIGTERM, an eighth for SIGKILL and an eighth for the
    # leftovers, and the wait for the next check never passes the deadline, so the runner ends before
    # run-cohort.py's timeout kills it and leaves the session running with nobody to stop it.
    margin = min(60.0, timeout / 5)
    limit = timeout - margin
    term_wait, kill_wait = min(5.0, margin / 4), min(2.0, margin / 8)
    idle_limit = float(os.environ.get('CT_RUNNER_IDLE_SECONDS') or 300)
    env = agent_env()
    env['CT_BUDGET'] = os.environ['CT_BUDGET'].strip()
    marker = f'CT_RUNNER_SESSION={session_id}'
    env['CT_RUNNER_SESSION'] = session_id  # inherited by whatever the session starts
    meta = {'session_id': session_id, 'command': command[:2] + ['<prompt>'] + command[3:],
            'workspace': str(workspace), 'condition': request.get('condition'), 'key_check': check,
            'started': time.time()}
    out_path, err_path = state / f'{session_id}.stdout.json', state / f'{session_id}.stderr.txt'
    # Files, not pipes: a server the agent leaves running inherits them, and a pipe would never close.
    with open(out_path, 'w', encoding='utf-8') as out, open(err_path, 'w', encoding='utf-8') as err:
        process = subprocess.Popen(command, cwd=workspace, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                   stderr=err, start_new_session=True)
        deadline, size, still_since, from_log = time.monotonic() + limit, -1, time.monotonic(), None
        timed_out = False
        while process.poll() is None:
            now = time.monotonic()
            if now > deadline:
                timed_out = True
                break
            log = log_path(session_id)
            current = log.stat().st_size if log else -1
            if current != size:
                size, still_since = current, now
            elif log and now - still_since >= idle_limit and finished_turn(log):
                # The final turn is over but claude -p is waiting on something it started. Stopping only
                # the background shells would wake the agent for another turn, so stop the session; the
                # answer and the cost are read from the log afterwards (the cost line is written on stop).
                meta['stopped_after_final_turn'] = round(now - still_since)
                stop_group(process.pid, term_wait, kill_wait)
                from_log = final_from_log(log)
                break
            time.sleep(max(0.05, min(5.0, max(0.2, idle_limit / 5), deadline - time.monotonic())))
        stop_group(process.pid, term_wait, kill_wait)
        process.wait()
    log = log_path(session_id)
    meta.update({'ended': time.time(), 'returncode': process.returncode, 'timed_out': timed_out,
                 'leftovers_stopped': stop_leftovers(workspace, marker, min(1.0, margin / 8)),
                 'session_log': str(log) if log else None})
    (state / f'{session_id}.meta.json').write_text(json.dumps(meta, indent=2) + '\n', encoding='utf-8')
    if timed_out:
        raise RuntimeError(f'session {session_id} did not finish within {limit:g} s and was stopped; '
                           'its cost is unknown')
    stdout = out_path.read_text(encoding='utf-8', errors='replace')
    try:
        result = json.loads(stdout)
    except ValueError:
        result = None
    if from_log is not None and not isinstance(result, dict):
        # Stopped after its final turn without printing a result: take both from the log.
        if not from_log['answer'].strip() or from_log['cost_usd'] is None:
            raise RuntimeError('the session was stopped after its final turn, but its answer or cost is not '
                               'in the log')
        return {'answer': from_log['answer'], 'harness': 'claude-code-headless', 'model': from_log['model'] or model,
                'tokens': None, 'cost_usd': from_log['cost_usd'], 'session_log': meta['session_log']}
    if process.returncode and from_log is None:
        detail = err_path.read_text(encoding='utf-8', errors='replace') or stdout
        raise RuntimeError(f'claude exited {process.returncode}: {detail[-800:]}')
    if not isinstance(result, dict) or result.get('is_error') or not isinstance(result.get('result'), str):
        raise RuntimeError(f"claude returned an error result: {str(result)[:300]}")
    usage = result.get('usage') or {}
    used = sorted((result.get('modelUsage') or {}).keys())
    return {'answer': result['result'], 'harness': 'claude-code-headless',
            'model': next((m for m in used if model in m), used[0] if used else model),
            'tokens': sum(usage[k] for k in KINDS) if all(isinstance(usage.get(k), int) for k in KINDS) else None,
            'cost_usd': result.get('total_cost_usd'), 'session_log': meta['session_log']}


def main():
    try:
        request, workspace = read_request()
        reply = run(request, workspace)
    except Refused as error:
        print(f'claude-runner-example: refused: {error}', file=sys.stderr)
        return 2
    except (RuntimeError, OSError, ValueError) as error:
        print(f'claude-runner-example: {error}', file=sys.stderr)
        return 1
    json.dump(reply, sys.stdout)
    sys.stdout.write('\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
