#!/usr/bin/env python3
"""Runner adapter for run-cohort.py: one headless Claude Code session per request, isolated and recorded.

  claude-code.py --config runner.json            read a request on stdin, run, print the reply
  claude-code.py --config runner.json --check    validate the config, print the plan; no session starts

The request (from run-cohort.py, one JSON object on stdin):

  {prompt, workspace, condition, fresh_session, max_cost_usd, timeout_seconds}

The reply (one JSON object on stdout): the fields run-cohort.py reads,

  {answer, harness, model, tokens, cost_usd, session_log}

the three settings audit-run.py checks for equality across a cohort, each read from the run itself
and null when it could not be,

  effort        the --effort the session was started with
  tools         the sorted names of every tool the session could call, built-in, browser and MCP,
                from the CLI's init message
  environment   the container image id, or for host isolation a description of the host

plus a record of what was used (`settings`, `isolation`, `claude_version`, `status`, `artifacts`).

Nothing has a default that could differ between conditions: the model, reasoning effort, cost cap,
timeout, permission mode, tool lists, MCP file, credential variable and account label all come from
the config file, and a request whose cap or timeout differs from the config is refused. Every run
gets a new, empty Claude Code configuration folder and home folder, so the operator's own settings,
CLAUDE.md, memory, skills, plugins and MCP servers are not loaded; only the workspace's own project
configuration is. The environment is built from nothing but PATH, the variables the config names
and the credential variable. The host login is therefore not used: the credential must be an API
key (ANTHROPIC_API_KEY) or a token from `claude setup-token` (CLAUDE_CODE_OAUTH_TOKEN).

A cost the CLI does not report is null, never zero, and so is a tool list the CLI did not print. A run that times out has its whole process
group (or its container) killed and is reported with cost_usd null and status "timeout"; run-cohort
then stops the cohort with the cost unknown. The raw CLI output, stderr, the exact command and the
session log are kept under artifacts_dir.

A request with `"rehearsal": true` (run-cohort.py --rehearsal) is refused before any session unless
`claude --version` names the fake Claude Code, isolation is "host" and the credential variable holds
the published dummy value rehearse.py sets, so a rehearsal can never reach a paid model. Langfuse and
OpenTelemetry variables are never passed to a session (pass_env refuses them): the upload to Langfuse is
done by run-cohort.py on the host after the run.

Exit 0 when a reply was printed (whatever happened to the run), 2 when the config or the request is
refused before anything runs. Not installed into projects; it is a tool for evaluating the pack.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid

EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')
PERMISSION_MODES = ('acceptEdits', 'auto', 'bypassPermissions', 'manual', 'dontAsk', 'plan')
CREDENTIALS = ('ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN')
# Variables that change authentication, the endpoint, the model or Claude Code's behaviour. The
# adapter sets the ones it needs itself; passing others through would make the conditions depend
# on the operator's shell.
RESERVED = re.compile(r'^(ANTHROPIC_|CLAUDE_|CLAUDECODE|DISABLE_|LANGFUSE_|OTEL_|CT_LANGFUSE_|HOME$|TMPDIR$|PATH$|'
                      r'HTTPS?_PROXY$|NO_PROXY$)', re.I)
# A rehearsal runs only the fake `claude` with this published dummy credential (rehearse.py sets it).
REHEARSAL_CREDENTIAL = 'rehearsal-dummy-not-a-key'
FAKE_VERSION_MARK = '(fake Claude Code)'
FIXED_ENV = {
    # Documented: turns off auto-updates, telemetry, error reporting and feature-flag fetching, so a
    # run does not change version or flags half way and sends nothing but model traffic.
    'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
    'DISABLE_AUTOUPDATER': '1',
}
# Time kept back from the request's timeout so the adapter can kill the session, collect the log
# and reply before run-cohort.py stops waiting for it.
MARGIN_SECONDS = 30
KILL_GRACE_SECONDS = 10
REQUIRED = {
    'claude': str, 'model': str, 'effort': str, 'permission_mode': str, 'allowed_tools': list,
    'disallowed_tools': list, 'mcp_config': str, 'max_cost_usd': (int, float), 'timeout_seconds': (int, float),
    'account': str, 'credential_env': str, 'artifacts_dir': str, 'pass_env': list, 'isolation': str,
}
CONTAINER_REQUIRED = {'image': str, 'network': str, 'proxy_url': str, 'memory': str, 'cpus': (int, float),
                      'pids_limit': int}


class Refused(Exception):
    pass


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def positive(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def load_config(path):
    path = Path(path).resolve()
    try:
        config = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise Refused(f'cannot read the config {path}: {error}')
    if not isinstance(config, dict):
        raise Refused('the config must be a JSON object')
    for key, kind in REQUIRED.items():
        if key not in config:
            raise Refused(f'the config has no {key}; nothing is chosen by default')
        if isinstance(config[key], bool) or not isinstance(config[key], kind):
            raise Refused(f'config {key} has the wrong type')
    for key in ('claude', 'model', 'account', 'artifacts_dir', 'mcp_config'):
        if not config[key].strip():
            raise Refused(f'config {key} is empty')
    if config['effort'] not in EFFORTS:
        raise Refused(f'config effort must be one of {", ".join(EFFORTS)}')
    if config['permission_mode'] not in PERMISSION_MODES:
        raise Refused(f'config permission_mode must be one of {", ".join(PERMISSION_MODES)}')
    if not positive(config['max_cost_usd']) or not positive(config['timeout_seconds']):
        raise Refused('config max_cost_usd and timeout_seconds must be positive')
    if config['timeout_seconds'] <= 2 * MARGIN_SECONDS:
        raise Refused(f'config timeout_seconds must be over {2 * MARGIN_SECONDS}')
    if config['credential_env'] not in CREDENTIALS:
        raise Refused(f'config credential_env must be one of {", ".join(CREDENTIALS)}')
    for key in ('allowed_tools', 'disallowed_tools', 'pass_env'):
        if not all(isinstance(item, str) and item.strip() for item in config[key]):
            raise Refused(f'config {key} must be a list of non-empty strings')
    for tool in config['allowed_tools'] + config['disallowed_tools']:
        if tool.startswith('-'):
            raise Refused(f'tool {tool!r} looks like an option')
    for name in config['pass_env']:
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) or RESERVED.match(name):
            raise Refused(f'pass_env may not name {name!r}: the adapter sets it, or it would change '
                          'authentication, the endpoint or Claude Code itself')
    base = path.parent
    config['mcp_config'] = str((base / config['mcp_config']).resolve())
    config['artifacts_dir'] = str((base / config['artifacts_dir']).resolve())
    try:
        mcp = json.loads(Path(config['mcp_config']).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise Refused(f'cannot read mcp_config {config["mcp_config"]}: {error}')
    if not isinstance(mcp, dict) or not isinstance(mcp.get('mcpServers'), dict):
        raise Refused('mcp_config must be a JSON object with an mcpServers object ({"mcpServers": {}} for none)')
    if config['isolation'] == 'container':
        box = config.get('container')
        if not isinstance(box, dict):
            raise Refused('isolation "container" needs a container object')
        for key, kind in CONTAINER_REQUIRED.items():
            if key not in box or isinstance(box[key], bool) or not isinstance(box[key], kind):
                raise Refused(f'config container.{key} is missing or has the wrong type')
    elif config['isolation'] == 'host':
        if 'container' in config:
            raise Refused('a container object was given but isolation is "host"')
    else:
        raise Refused('config isolation must be "host" or "container"')
    config['config_path'] = str(path)
    config['config_sha256'] = sha256(path)
    config['mcp_config_sha256'] = sha256(config['mcp_config'])
    return config


def check_request(request, config):
    if not isinstance(request, dict):
        raise Refused('the request is not a JSON object')
    prompt = request.get('prompt')
    if not isinstance(prompt, str) or not prompt.strip():
        raise Refused('the request has no prompt')
    if prompt.lstrip().startswith('-'):
        raise Refused('the prompt starts with "-" and would be read as an option')
    workspace = request.get('workspace')
    if not isinstance(workspace, str) or not Path(workspace).is_dir():
        raise Refused('the request workspace is not a folder')
    if request.get('fresh_session') is not True:
        raise Refused('only fresh sessions are supported (fresh_session must be true)')
    condition = request.get('condition')
    if not isinstance(condition, str) or not condition.strip():
        raise Refused('the request has no condition')
    if 'rehearsal' in request and not isinstance(request['rehearsal'], bool):
        raise Refused('the request rehearsal must be true or false')
    for key, configured in (('max_cost_usd', 'max_cost_usd'), ('timeout_seconds', 'timeout_seconds')):
        value = request.get(key)
        if not positive(value) or abs(value - config[configured]) > 1e-9:
            raise Refused(f'the request {key} {value!r} differs from the config ({config[configured]:g}); '
                          'every condition must run with the configured value')
    return request


def claude_args(config, prompt, session_id, mcp_path):
    """The claude command line. The prompt comes first so the tool lists, which take several values, end it."""
    # stream-json (which needs --verbose) starts with the init message, the only place the CLI names
    # every tool the session can call; its last line is the same result object --output-format json gives.
    args = ['-p', prompt, '--output-format', 'stream-json', '--verbose', '--session-id', session_id,
            '--model', config['model'], '--effort', config['effort'],
            '--max-budget-usd', f"{config['max_cost_usd']:g}",
            '--permission-mode', config['permission_mode'], '--permission-prompts', 'none',
            '--setting-sources', 'project,local',
            '--strict-mcp-config', '--mcp-config', mcp_path]
    if config['allowed_tools']:
        args += ['--allowed-tools', *config['allowed_tools']]
    if config['disallowed_tools']:
        args += ['--disallowed-tools', *config['disallowed_tools']]
    return args


def child_env(config, home, config_dir, tmp):
    """The whole environment of the session: nothing from the operator but PATH and what the config names."""
    env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': str(home), 'CLAUDE_CONFIG_DIR': str(config_dir),
           'TMPDIR': str(tmp), **FIXED_ENV}
    for name in ('LANG', 'LC_ALL'):
        if os.environ.get(name):
            env[name] = os.environ[name]
    for name in config['pass_env']:
        if name in os.environ:
            env[name] = os.environ[name]
    env[config['credential_env']] = os.environ[config['credential_env']]
    return env


def container_command(config, run, session_id, workspace, prompt, name):
    """docker run for one session: only the workspace, the run's config folder and home are mounted."""
    box = config['container']
    names = [config['credential_env'], *[n for n in config['pass_env'] if n in os.environ]]
    fixed = {'HOME': '/agent/home', 'CLAUDE_CONFIG_DIR': '/agent/config', 'TMPDIR': '/tmp',
             'HTTPS_PROXY': box['proxy_url'], 'HTTP_PROXY': box['proxy_url'],
             'NO_PROXY': 'localhost,127.0.0.1,::1', **FIXED_ENV}
    command = ['docker', 'run', '--rm', '--init', '--name', name, '--network', box['network'],
               '--cap-drop=ALL', '--security-opt=no-new-privileges', f"--pids-limit={box['pids_limit']}",
               f"--memory={box['memory']}", f"--cpus={box['cpus']:g}", '--tmpfs=/tmp:rw,size=1g',
               f'--user={os.getuid()}:{os.getgid()}',
               '-v', f'{workspace}:/workspace:rw', '-v', f"{run['config_dir']}:/agent/config:rw",
               '-v', f"{run['home']}:/agent/home:rw", '-v', f"{run['mcp']}:/agent/mcp.json:ro", '-w', '/workspace']
    for key, value in fixed.items():
        command += ['-e', f'{key}={value}']
    for key in names:
        command += ['-e', key]  # the value is read from the docker client's environment, never the argv
    return command + [box['image'], 'claude', *claude_args(config, prompt, session_id, '/agent/mcp.json')]


def kill_group(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run_process(command, env, cwd, stdout, stderr, deadline, on_timeout=None):
    """Run in a new process group; past the deadline stop it, and always kill what it left behind."""
    started = time.monotonic()
    with open(stdout, 'wb') as out, open(stderr, 'wb') as err:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                   start_new_session=True)
        timed_out = False
        try:
            process.wait(timeout=deadline)
        except subprocess.TimeoutExpired:
            timed_out = True
            if on_timeout:
                on_timeout()
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=KILL_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                kill_group(process)
                process.wait()
        # Servers or browsers the agent started stay in this group; none may outlive the run.
        kill_group(process)
    return process.returncode, timed_out, round(time.monotonic() - started, 3)


def version_of(config, env):
    if config['isolation'] == 'container':
        command = ['docker', 'run', '--rm', '--network=none', config['container']['image'], 'claude', '--version']
        env = os.environ.copy()
    else:
        command = [config['claude'], '--version']
    try:
        out = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Refused(f'cannot read the Claude Code version: {error}')
    if out.returncode or not out.stdout.strip():
        raise Refused(f'cannot read the Claude Code version: {out.stderr.strip()[-300:]}')
    return out.stdout.strip()


def image_id(config):
    out = subprocess.run(['docker', 'image', 'inspect', '--format', '{{.Id}}', config['container']['image']],
                         capture_output=True, text=True)
    if out.returncode or not out.stdout.strip():
        raise Refused(f"the image {config['container']['image']} is not available; build it first")
    return out.stdout.strip()


def find_log(config_dir, session_id):
    found = sorted(Path(config_dir).glob(f'projects/*/{session_id}.jsonl'))
    return str(found[0]) if len(found) == 1 else None


def read_stream(path):
    """(init, result): the CLI's init message and its result object from stream-json output, each None
    when absent. Field names are the ones the Agent SDK documents for these messages."""
    init = result = None
    try:
        lines = Path(path).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return None, None
    for line in lines:
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        if data.get('type') == 'system' and data.get('subtype') == 'init' and init is None:
            init = data
        elif data.get('type') == 'result':
            result = data
    return init, result


def tools_of(init):
    """The sorted tool names the init message lists; None when it lists none or is missing."""
    tools = (init or {}).get('tools')
    if not isinstance(tools, list) or not tools or not all(isinstance(t, str) and t for t in tools):
        return None
    return sorted(set(tools))


def host_environment():
    """What can be said about a host run's machine without naming it: OS, release and architecture."""
    return f'host {platform.system()} {platform.release()} {platform.machine()}'


def cost_of(result):
    value = (result or {}).get('total_cost_usd')
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return value


def settings_record(config):
    keys = ('model', 'effort', 'permission_mode', 'allowed_tools', 'disallowed_tools', 'max_cost_usd',
            'timeout_seconds', 'account', 'credential_env', 'pass_env', 'isolation')
    record = {key: config[key] for key in keys}
    record.update(mcp_config_sha256=config['mcp_config_sha256'], config_sha256=config['config_sha256'],
                  agent_deadline_seconds=config['timeout_seconds'] - MARGIN_SECONDS,
                  setting_sources='project,local', fixed_env=FIXED_ENV)
    if config['isolation'] == 'container':
        record['container'] = config['container']
    return record


def plan(config):
    """What a run would do, for --check: no session is started and no credential is read."""
    sample = claude_args(config, '<prompt>', '<new uuid>', '<run>/mcp.json')
    return {'settings': settings_record(config),
            'command': ([config['claude']] if config['isolation'] == 'host' else ['docker', 'run', '...', 'claude'])
            + sample,
            'credential_set': bool(os.environ.get(config['credential_env'])),
            'managed_settings_present': [p for p in MANAGED if Path(p).exists()]}


# Managed (policy) settings apply whatever the flags; their presence is recorded so a reader can see
# that the operator's machine may have changed the run.
MANAGED = ('/Library/Application Support/ClaudeCode/managed-settings.json',
           '/Library/Application Support/ClaudeCode/managed-mcp.json',
           '/etc/claude-code/managed-settings.json', '/etc/claude-code/managed-mcp.json')


def check_rehearsal(config, version):
    """A rehearsal must be unable to bill: the fake claude, on the host, with the dummy credential.
    The credential is compared in memory and never printed."""
    if config['isolation'] != 'host':
        raise Refused('a rehearsal runs only with isolation "host"')
    if FAKE_VERSION_MARK not in version:
        raise Refused('a rehearsal runs only the fake Claude Code, and claude --version does not name it')
    if os.environ.get(config['credential_env']) != REHEARSAL_CREDENTIAL:
        raise Refused(f"a rehearsal needs {config['credential_env']} set to the published dummy value "
                      f'{REHEARSAL_CREDENTIAL!r}; a real credential never travels with a rehearsal')


def run(config, request):
    if not os.environ.get(config['credential_env']):
        raise Refused(f"{config['credential_env']} is not set; the host login is not used (see the docs)")
    if request.get('rehearsal') is True and config['isolation'] != 'host':
        raise Refused('a rehearsal runs only with isolation "host"')
    session_id = str(uuid.uuid4())
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    # The folder holds the session's HOME and config folder, so its name must not say the condition.
    folder = Path(config['artifacts_dir']) / f'{stamp}-{session_id[:8]}'
    paths = {'folder': folder, 'config_dir': folder / 'claude-config', 'home': folder / 'home', 'tmp': folder / 'tmp',
             'mcp': folder / 'mcp.json'}
    for key in ('config_dir', 'home', 'tmp'):
        paths[key].mkdir(parents=True)
    shutil.copyfile(config['mcp_config'], paths['mcp'])
    if sha256(paths['mcp']) != config['mcp_config_sha256']:
        raise Refused('mcp_config changed while the cohort was running')
    workspace = str(Path(request['workspace']).resolve())
    env = child_env(config, paths['home'], paths['config_dir'], paths['tmp'])
    version = version_of(config, env)
    if request.get('rehearsal') is True:
        check_rehearsal(config, version)
    on_timeout, cwd = None, workspace
    if config['isolation'] == 'container':
        name = f'ct-agent-{session_id[:12]}'
        image = image_id(config)
        command = container_command(config, paths, session_id, workspace, request['prompt'], name)
        docker_env = os.environ.copy()
        env = docker_env  # docker itself needs the operator's environment; the container gets only -e names

        def on_timeout():
            subprocess.run(['docker', 'kill', name], capture_output=True)
    else:
        image = None
        command = [config['claude'], *claude_args(config, request['prompt'], session_id, str(paths['mcp']))]
    (folder / 'command.json').write_text(json.dumps(
        {'argv': command, 'cwd': cwd, 'env_names': sorted(env if config['isolation'] == 'host' else []),
         'started_at': datetime.now(timezone.utc).isoformat()}, indent=2) + '\n')
    deadline = config['timeout_seconds'] - MARGIN_SECONDS
    code, timed_out, seconds = run_process(command, env, cwd, folder / 'output.jsonl', folder / 'stderr.txt',
                                           deadline, on_timeout)
    init, result = read_stream(folder / 'output.jsonl')
    if result is not None:
        (folder / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
    log = find_log(paths['config_dir'], session_id)
    cost = None if timed_out else cost_of(result)
    if timed_out:
        status, error = 'timeout', f'killed after {deadline:g} seconds; cost unknown'
    elif result is None:
        status, error = 'error', f'claude exited {code} without a JSON result; cost unknown'
    elif result.get('is_error') or code:
        status, error = 'error', f"claude exited {code}, subtype {result.get('subtype')!r}"
    else:
        status, error = 'ok', None
    answer = result.get('result') if result and isinstance(result.get('result'), str) else ''
    model_usage = result.get('modelUsage') if result and isinstance(result.get('modelUsage'), dict) else {}
    reply = {
        'answer': answer, 'harness': f'claude-code-headless {version}', 'model': config['model'],
        # The settings audit-run.py compares across a cohort: the effort on the command line, the tools
        # the session itself listed, and the image or host it ran on.
        'effort': config['effort'], 'tools': tools_of(init),
        'environment': image if config['isolation'] == 'container' else host_environment(),
        # Tokens come from the session log through run-cost.py; the result's usage covers the main loop only.
        'tokens': None, 'cost_usd': cost, 'session_log': log,
        'status': status, 'error': error, 'exit_code': code, 'timed_out': timed_out, 'wall_seconds': seconds,
        'subtype': (result or {}).get('subtype'), 'session_id': session_id,
        'session_id_reported': (result or {}).get('session_id'), 'models_reported': sorted(model_usage),
        'claude_version': version, 'condition': request['condition'], 'settings': settings_record(config),
        'isolation': {'mode': config['isolation'], 'fresh_config_dir': True, 'fresh_home': True,
                      'setting_sources': 'project,local', 'strict_mcp_config': True, 'image_id': image,
                      'workspace_in_session': '/workspace' if config['isolation'] == 'container' else workspace,
                      'mcp_servers': (init or {}).get('mcp_servers'), 'init_model': (init or {}).get('model'),
                      'workspace_mcp_json_present': (Path(workspace) / '.mcp.json').exists(),
                      'managed_settings_present': [p for p in MANAGED if Path(p).exists()]},
        'artifacts': {'folder': str(folder), 'output': str(folder / 'output.jsonl'),
                      'result_json': str(folder / 'result.json') if result is not None else None,
                      'stderr': str(folder / 'stderr.txt'), 'command': str(folder / 'command.json')},
    }
    (folder / 'reply.json').write_text(json.dumps(reply, indent=2) + '\n')
    return reply


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--config', required=True, help='runner config JSON (see docs/benchmark-runner.md)')
    parser.add_argument('--check', action='store_true', help='validate the config and print the plan; run nothing')
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        if args.check:
            print(json.dumps(plan(config), indent=2))
            return 0
        try:
            request = json.loads(sys.stdin.read())
        except ValueError:
            raise Refused('the request on stdin is not JSON')
        reply = run(config, check_request(request, config))
    except Refused as error:
        print(f'claude-code runner: {error}', file=sys.stderr)
        return 2
    print(json.dumps(reply))
    return 0


if __name__ == '__main__':
    sys.exit(main())
