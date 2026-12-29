#!/usr/bin/env python3
"""Drive scripts/ct-mcp.py with the official MCP Python SDK as a real client.

NOT part of the unit suite: it needs the published `mcp` package (downloaded by uv into
an isolated environment that does not touch this project) and the network on first use.

    uv run --no-project --with mcp==2.3.0 python experiment/mcp-client/check.py

The server runs under a separate interpreter that has PyYAML (the same `python3` a
client config would name); it is found on PATH outside uv's environment, or pass
--python /path/to/python3. Exit status is 0 only when every check passed.
"""
import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import warnings
from pathlib import Path

warnings.filterwarnings('ignore')  # the SDK warns that `ping` is removed in 2026-07-28; checked on purpose below

from importlib import metadata  # noqa: E402

from mcp import Client, StdioServerParameters  # noqa: E402
from mcp.shared.exceptions import MCPError  # noqa: E402
from mcp_types import version as sdk_version  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
SERVER = REPO / 'scripts' / 'ct-mcp.py'
TOOLS = ['ct_affected', 'ct_check', 'ct_doctor', 'ct_flow', 'ct_history', 'ct_resume', 'ct_reviews', 'ct_status', 'graph']
SPEC_URL = 'https://modelcontextprotocol.io/specification/versioning.md'
RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append((name, bool(ok), detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f'  [{detail}]' if detail and (not ok or len(detail) < 160) else ''))
    return bool(ok)


def say(text):
    print(text, flush=True)


def find_python(requested):
    """A python3 with PyYAML that is not uv's isolated environment."""
    venv = os.environ.get('VIRTUAL_ENV')
    path = os.pathsep.join(p for p in os.environ.get('PATH', '').split(os.pathsep) if not (venv and p.startswith(venv)))
    candidates = [requested] if requested else [shutil.which('python3', path=path), '/usr/bin/python3']
    for candidate in filter(None, candidates):
        if subprocess.run([candidate, '-c', 'import yaml'], capture_output=True).returncode == 0:
            return candidate
    sys.exit('no python3 with PyYAML found; pass --python')


def build_fixtures(python, base):
    """Fixture projects, built by the pack's own scripts through the unit-suite helper."""
    code = ('import sys; sys.path.insert(0, "tests"); from pathlib import Path; import test_ct_mcp as t\n'
            'root = Path(sys.argv[1]); t.build_project(root)\n'
            'if sys.argv[2] == "review": t.add_review_finding(root, "high")\n')
    env = {**os.environ, 'GIT_AUTHOR_NAME': 'Test Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.com',
           'GIT_COMMITTER_NAME': 'Test Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.com'}
    projects = {}
    for name in ('ready', 'review'):
        root = base / name
        root.mkdir()
        done = subprocess.run([python, '-c', code, str(root), name], cwd=REPO, capture_output=True, text=True)
        if done.returncode:
            sys.exit(f'fixture {name} failed: {done.stderr or done.stdout}')
        for step in (['init', '-q'], ['add', '-A'], ['-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture']):
            subprocess.run(['git', *step], cwd=root, env=env, check=True, capture_output=True)
        projects[name] = root
    (base / 'plain').mkdir()  # no .clickthrough at all, not a Git repository
    projects['plain'] = base / 'plain'
    return projects


def snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob('*')) if p.is_file() and '.git' not in p.parts}


def params(python, project, *extra, script=SERVER):
    return StdioServerParameters(command=python, args=[str(script), '--project', str(project), *extra])


def text_of(result):
    return ''.join(getattr(c, 'text', '') for c in result.content)


async def call(client, name, arguments=None, expect_error=False, label=None):
    """One tools/call; returns the result, or the MCPError for a protocol error."""
    try:
        result = await client.call_tool(name, arguments)
    except MCPError as exc:
        say(f'    {name}({json.dumps(arguments)}) -> protocol error {exc.code}: {exc.message}')
        return exc
    data = result.structured_content
    brief = (text_of(result)[:90].replace('\n', ' ') if result.is_error else
             ', '.join(f'{k}={json.dumps(data[k])[:40]}' for k in list(data)[:3]) if isinstance(data, dict) else '')
    say(f'    {name}({json.dumps(arguments)}) -> isError={result.is_error} {brief}')
    return result


async def era_checks(python, projects, mode, expected_version):
    say(f'\n== client mode {mode!r} ==')
    ready, review, plain = projects['ready'], projects['review'], projects['plain']
    async with Client(params(python, ready), mode=mode, client_info=None) as c:
        check(f'{mode}: negotiated protocol version', c.protocol_version == expected_version, str(c.protocol_version))
        check(f'{mode}: serverInfo name and version', c.server_info is not None and c.server_info.name == 'clickthrough',
              str(c.server_info))
        check(f'{mode}: tools capability declared', c.server_capabilities is not None and c.server_capabilities.tools is not None)
        check(f'{mode}: instructions delivered', bool(c.instructions), str(c.instructions)[:60])
        tools = (await c.list_tools()).tools
        check(f'{mode}: tool list', sorted(t.name for t in tools) == TOOLS, str([t.name for t in tools]))
        check(f'{mode}: every tool annotated read-only', all(t.annotations and t.annotations.read_only_hint for t in tools))
        check(f'{mode}: input schemas are objects', all(t.input_schema.get('type') == 'object' for t in tools))

        before = snapshot(ready)
        r = await call(c, 'ct_status')
        check(f'{mode}: ct_status', not r.is_error and r.structured_content['verdict'] == 'READY'
              and r.structured_content['flows'][0]['evidence_source'] == 'executed')
        r = await call(c, 'ct_resume')
        check(f'{mode}: ct_resume', not r.is_error and r.structured_content['next_flows'] == [])
        r = await call(c, 'ct_doctor')
        check(f'{mode}: ct_doctor', not r.is_error and r.structured_content['missing'] == [])
        r = await call(c, 'ct_check', {'require_ready': True})
        d = r.structured_content
        check(f'{mode}: ct_check READY with approvals and reviews blocks', not r.is_error and d['ready'] and d['approvals']['plan'] == 'approved'
              and d['reviews']['status'] == 'none' and d['blocking_reasons'] == [])
        check(f'{mode}: structuredContent equals the text block', json.loads(text_of(r)) == d)
        r = await call(c, 'ct_flow', {'flow_id': 'F1'})
        d = r.structured_content
        check(f'{mode}: ct_flow entry, receipt and checker view', d['flow']['id'] == 'F1' and d['last_receipt']['status'] == 'pass'
              and d['checker_view']['evidence_source'] == 'executed')
        r = await call(c, 'ct_affected', {'base': 'HEAD'})
        check(f'{mode}: ct_affected on an unchanged tree', not r.is_error and r.structured_content['run_all'] is False
              and r.structured_content['exit_code'] == 0)
        r = await call(c, 'ct_history')
        check(f'{mode}: ct_history', not r.is_error and r.structured_content['flows'][0]['stability']['label'])
        r = await call(c, 'ct_history', {'flow_id': 'F1'})
        check(f'{mode}: ct_history for one flow', not r.is_error and [f['flow_id'] for f in r.structured_content['flows']] == ['F1'])
        r = await call(c, 'ct_reviews')
        check(f'{mode}: ct_reviews on a run with none', not r.is_error and r.structured_content['reviews'] == [])
        check(f'{mode}: read-only tools left the project byte-identical', snapshot(ready) == before)

        say('  -- invalid arguments (tool execution errors, isError true) --')
        for name, arguments in [('ct_check', {'require_ready': 'yes'}), ('ct_check', {'project': '/tmp'}), ('ct_status', {'x': 1}),
                                ('ct_flow', {}), ('ct_flow', {'flow_id': 7}), ('ct_flow', {'flow_id': 'F9'}),
                                ('ct_flow', {'flow_id': '../../etc/passwd'}), ('ct_affected', {}),
                                ('ct_affected', {'base': '--output=/tmp/ct-mcp-injected'}), ('ct_affected', {'base': 'a b'}),
                                ('ct_affected', {'base': 'no-such-ref'}), ('ct_history', {'flow_id': 'F9'}),
                                ('ct_history', {'flow_id': 5}), ('ct_reviews', {'run_id': '../x'}), ('ct_reviews', {'run_id': 'nope'})]:
            r = await call(c, name, arguments)
            check(f'{mode}: {name} {json.dumps(arguments)} is an isError result', not isinstance(r, MCPError) and r.is_error and text_of(r))
        check(f'{mode}: no file written by an option-shaped base', not Path('/tmp/ct-mcp-injected').exists())

        say('  -- protocol errors --')
        r = await call(c, 'ct_run', {})
        check(f'{mode}: unknown tool is a JSON-RPC error -32602', isinstance(r, MCPError) and r.code == -32602)
        # (Arguments that are not an object never leave the SDK: it validates them client-side; the unit suite covers the server.)

    async with Client(params(python, review), mode=mode) as c:
        r = await call(c, 'ct_check', {'require_ready': True})
        d = r.structured_content
        check(f'{mode}: open review finding blocks READY and is named', not d['ready'] and d['exit_code'] == 2 and d['reviews']['open_blocking']
              and any('open review finding' in x for x in d['blocking_reasons']), json.dumps(d['blocking_reasons'])[:200])
        r = await call(c, 'ct_reviews')
        findings = [f for rec in r.structured_content['reviews'] for f in rec.get('findings', [])]
        check(f'{mode}: ct_reviews lists the open finding', [f['state'] for f in findings] == ['open'], str(findings)[:120])

    async with Client(params(python, plain), mode=mode) as c:
        r = await call(c, 'ct_doctor')
        check(f'{mode}: missing audit files are a result, not an error', not r.is_error and '.clickthrough/flows.yaml' in r.structured_content['missing'])
        for name, arguments in [('ct_flow', {'flow_id': 'F1'}), ('ct_affected', {'base': 'HEAD'}), ('ct_history', {}), ('ct_reviews', {})]:
            r = await call(c, name, arguments)
            check(f'{mode}: {name} without a project is an isError result, server survives', r.is_error and bool(text_of(r)))
        r = await call(c, 'ct_doctor')
        check(f'{mode}: still serving afterwards', not r.is_error)


async def modern_ping_and_unknown(python, projects):
    say('\n== modern-era details ==')
    async with Client(params(python, projects['ready']), mode='auto') as c:
        try:
            await c.send_ping()
            check('modern: ping (removed in 2026-07-28) is still answered, harmlessly', True)
        except MCPError as exc:
            check('modern: ping (removed in 2026-07-28) is still answered, harmlessly', False, str(exc))


def slow_server(base):
    """A copy of the server beside a stub checker that sleeps, to test a call that takes a while."""
    folder = base / 'slow'
    folder.mkdir()
    shutil.copy(SERVER, folder / 'ct-mcp.py')
    (folder / 'ct-check.py').write_text(
        "import json, os, time\nopen(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pid'), 'w').write(str(os.getpid()))\n"
        "time.sleep(6)\nprint(json.dumps({'version': 1, 'verdict': 'READY', 'errors': [], 'flows': []}))\n")
    return folder


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


async def concurrency_checks(python, projects, base):
    say('\n== a long ct_check, ping and cancellation (legacy handshake, where ping is defined) ==')
    folder = slow_server(base)
    async with Client(params(python, projects['ready'], script=folder / 'ct-mcp.py'), mode='legacy') as c:
        started = time.monotonic()
        running = asyncio.ensure_future(c.call_tool('ct_check'))
        await asyncio.sleep(1)
        ping_at = time.monotonic()
        await c.send_ping()
        latency = time.monotonic() - ping_at
        check('ping is answered while ct_check is still running', not running.done() and latency < 2, f'{latency:.2f}s, check still running={not running.done()}')
        result = await running
        check('the slow ct_check still completes', not result.is_error, f'{time.monotonic() - started:.1f}s')
    pid_file = folder / 'pid'
    pid_file.unlink()
    async with Client(params(python, projects['ready'], script=folder / 'ct-mcp.py'), mode='legacy') as c:
        try:
            await c.call_tool('ct_check', read_timeout_seconds=1.5)
            timed_out = False
        except Exception as exc:  # the SDK's own timeout error
            timed_out = True
            say(f'    client gave up: {type(exc).__name__}: {str(exc)[:80]}')
        check('the SDK times the slow call out', timed_out)
        pid = int(pid_file.read_text())
        for _ in range(30):
            if not alive(pid):
                break
            await asyncio.sleep(0.1)
        check('the SDK sent notifications/cancelled and the server stopped the child command', not alive(pid), f'child pid {pid}')
        await c.send_ping()  # ct_doctor needs ct.py, which this stub folder does not have
        check('server keeps serving after a cancellation', True)


def spec_current_version():
    try:
        with urllib.request.urlopen(SPEC_URL, timeout=20) as page:
            html = page.read().decode('utf-8', 'replace')
    except OSError as exc:
        return None, str(exc)
    found = re.search(r'current\W+protocol version is\W+(\d{4}-\d{2}-\d{2})', re.sub(r'<[^>]+>', '', html), re.I)
    return (found.group(1) if found else None), 'no match in page'


def raw_wire_checks(python, project):
    """Messages the SDK will not send: batches, a client response, malformed lines."""
    say('\n== raw JSON-RPC lines (outside the SDK) ==')
    proc = subprocess.Popen([python, str(SERVER), '--project', str(project)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True)

    def send(message):
        proc.stdin.write((message if isinstance(message, str) else json.dumps(message)) + '\n')
        proc.stdin.flush()

    def read():
        return json.loads(proc.stdout.readline())

    def init(version):
        send({'jsonrpc': '2.0', 'id': 'i', 'method': 'initialize',
              'params': {'protocolVersion': version, 'capabilities': {}, 'clientInfo': {'name': 'raw', 'version': '1'}}})
        return read()

    try:
        check('raw: initialize at 2025-03-26 is answered with 2025-03-26', init('2025-03-26')['result']['protocolVersion'] == '2025-03-26')
        send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        send([{'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}, {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
              {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}])
        batch = read()
        check('raw: a 2025-03-26 batch gets an array reply, none for the notification',
              isinstance(batch, list) and [m['id'] for m in batch] == [1, 2], str(batch)[:100])
        send({'jsonrpc': '2.0', 'id': 'x', 'result': {}})
        send({'jsonrpc': '2.0', 'id': 3, 'method': 'ping'})
        check('raw: a response object from the client gets no reply', read().get('id') == 3)
        send({'jsonrpc': '2.0', 'id': 4, 'method': 'resources/list'})
        check('raw: unknown method is -32601', read()['error']['code'] == -32601)
        send('{not json')
        check('raw: malformed JSON is -32700', read()['error']['code'] == -32700)
        init('2025-11-25')
        send([{'jsonrpc': '2.0', 'id': 5, 'method': 'ping'}])
        check('raw: a batch on a 2025-11-25 connection is -32600', read()['error']['code'] == -32600)
        send({'jsonrpc': '2.0', 'id': 6, 'method': 'tools/list', 'params': {'cursor': 'x'}})
        check('raw: a cursor the server never issued is -32602', read()['error']['code'] == -32602)
        meta = {'io.modelcontextprotocol/protocolVersion': '2026-07-28', 'io.modelcontextprotocol/clientCapabilities': {}}
        send({'jsonrpc': '2.0', 'id': 7, 'method': 'tools/list', 'params': {'_meta': meta}})
        listing = read()['result']
        check('raw: modern tools/list carries resultType, ttlMs and cacheScope',
              listing.get('resultType') == 'complete' and isinstance(listing.get('ttlMs'), int) and listing.get('cacheScope') == 'public', str({k: v for k, v in listing.items() if k != 'tools'}))
        send({'jsonrpc': '2.0', 'id': 8, 'method': 'tools/list', 'params': {'_meta': {**meta, 'io.modelcontextprotocol/protocolVersion': '1900-01-01'}}})
        error = read()['error']
        check('raw: unsupported version is -32022 listing only versions a request may name', error['code'] == -32022 and error['data']['supported'] == ['2026-07-28'])
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)
        proc.stdout.close()


async def main_async(args):
    python = find_python(args.python)
    sdk = metadata.version('mcp')
    say(f'mcp SDK {sdk}; server interpreter {python} ({subprocess.run([python, "-V"], capture_output=True, text=True).stdout.strip()})')
    say(f'SDK protocol versions: latest {sdk_version.LATEST_PROTOCOL_VERSION}, handshake {list(sdk_version.HANDSHAKE_PROTOCOL_VERSIONS)}')
    spec, why = spec_current_version()
    say(f'specification currently published as {spec or "UNKNOWN (" + why + ")"} at {SPEC_URL}')
    check('SDK latest version equals the published current specification', spec is not None and spec == sdk_version.LATEST_PROTOCOL_VERSION,
          f'sdk={sdk_version.LATEST_PROTOCOL_VERSION} spec={spec}')
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        projects = build_fixtures(python, base)
        await era_checks(python, projects, 'auto', sdk_version.LATEST_MODERN_VERSION)
        await era_checks(python, projects, 'legacy', sdk_version.LATEST_HANDSHAKE_VERSION)
        await modern_ping_and_unknown(python, projects)
        await concurrency_checks(python, projects, base)
        raw_wire_checks(python, projects['ready'])
    failed = [name for name, ok, _ in RESULTS if not ok]
    say(f'\nSUMMARY: mcp {sdk}, {len(RESULTS)} checks, {len(RESULTS) - len(failed)} passed, {len(failed)} failed')
    for name in failed:
        say(f'  FAILED: {name}')
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--python', help='python3 with PyYAML to run the server and build fixtures')
    sys.exit(asyncio.run(main_async(parser.parse_args())))


if __name__ == '__main__':
    main()
