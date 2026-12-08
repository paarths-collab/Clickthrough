#!/usr/bin/env python3
"""Read-only Model Context Protocol server for Clickthrough (stdio, standard library only).

Exposes audit state to a coding agent as tools. Each tool runs an existing
Clickthrough script as a child process (an argument vector, never a shell) in
the project fixed at start-up, or reads the registry. Nothing here executes a
project command or writes the registry; that stays with `ct.py run`.

Protocol: newline-delimited JSON-RPC 2.0 on stdin/stdout, logs on stderr.
Two eras of the specification are served: the stateless 2026-07-28 revision
(per-request `_meta`, `server/discover`) and the earlier `initialize`
handshake (2025-11-25 and older).
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import traceback
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
SERVER_INFO = {'name': 'clickthrough', 'version': '2.0.0'}
MODERN_VERSIONS = ['2026-07-28']
LEGACY_VERSIONS = ['2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05']
VERSION_KEY = 'io.modelcontextprotocol/protocolVersion'
CAPS_KEY = 'io.modelcontextprotocol/clientCapabilities'
INFO_KEY = 'io.modelcontextprotocol/serverInfo'
INSTRUCTIONS = ('Read-only view of a Clickthrough audit. ct_check gives the readiness verdict and what blocks it; '
                'ct_resume lists flows still to run; ct_flow shows one flow and its last receipt. '
                'Running flows stays with the ct.py CLI.')
MAX_TEXT = 4000
MAX_RECEIPT_BYTES = 5 * 1024 * 1024

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603
UNSUPPORTED_PROTOCOL_VERSION = -32022


class RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


class ToolError(Exception):
    """A failure reported to the model as a tool result with isError."""


def log(message):
    print('ct-mcp: ' + message, file=sys.stderr, flush=True)


# --- argument validation (the small JSON Schema subset the tools declare) -------------------

def validate(value, schema, where='arguments'):
    kind = schema.get('type')
    if kind == 'object':
        if not isinstance(value, dict):
            return f'{where} must be an object'
        props = schema.get('properties', {})
        for name in schema.get('required', []):
            if name not in value:
                return f'{where}.{name} is required'
        for name, item in value.items():
            if name not in props:
                if schema.get('additionalProperties') is False:
                    return f'{where}.{name} is not an accepted argument'
                continue
            problem = validate(item, props[name], f'{where}.{name}')
            if problem:
                return problem
    elif kind == 'string':
        if not isinstance(value, str):
            return f'{where} must be a string'
        if len(value) < schema.get('minLength', 0):
            return f'{where} is too short'
        if len(value) > schema.get('maxLength', len(value)):
            return f'{where} is too long'
    elif kind == 'boolean':
        if not isinstance(value, bool):
            return f'{where} must be a boolean'
    return None


# --- running the existing scripts ----------------------------------------------------------

class Project:
    def __init__(self, root, timeout):
        self.root, self.timeout = root, timeout

    def run(self, script, args, accept=(0,)):
        """Run a Clickthrough script; return (exit code, parsed JSON from stdout)."""
        command = [sys.executable, str(HERE / script), *args]
        try:
            process = subprocess.Popen(command, cwd=self.root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True, start_new_session=True)
        except OSError as exc:
            raise ToolError(f'could not start {script}: {exc}')
        try:
            out, err = process.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise ToolError(f'{script} exceeded the {self.timeout:g}s limit and was stopped')
        try:
            data = json.loads(out)
        except ValueError:
            data = None
        if process.returncode not in accept or not isinstance(data, dict):
            message = (err.strip() or out.strip() or 'no output').replace('\n', ' ')[:MAX_TEXT]
            raise ToolError(f'{script} exited {process.returncode}: {message}')
        return process.returncode, data

    def ct(self, action):
        return self.run('ct.py', ['--project', str(self.root), action], accept=(0, 1) if action == 'doctor' else (0,))[1]

    def registry(self):
        path = self.root / '.clickthrough/flows.yaml'
        try:
            data = yaml.safe_load(path.read_text(encoding='utf-8'))
        except (OSError, yaml.YAMLError) as exc:
            raise ToolError(f'cannot read .clickthrough/flows.yaml: {exc}')
        if not isinstance(data, dict) or not isinstance(data.get('flows'), list):
            raise ToolError('flows.yaml must be an object containing flows')
        return data


def blocking_reasons(report):
    if report.get('verdict') == 'READY' and not report.get('errors'):
        return []
    reasons = ['verdict: ' + str(report.get('verdict'))]
    reasons += [str(e) for e in report.get('errors') or []]
    reasons += [f"flow {f.get('id')} is {f.get('status')}" for f in report.get('flows') or [] if f.get('status') != 'pass']
    reasons += [f"bug {b.get('id')} is {b.get('status')} ({b.get('severity')})" for b in report.get('bugs') or []
                if b.get('status') in ('open', 'wont_fix') and b.get('severity') in ('critical', 'high')]
    return reasons


def receipt_summary(root, flow):
    """Summarize the flow's last receipt without trusting the recorded path to stay inside the project."""
    last = flow.get('last_run')
    relative = last.get('result') if isinstance(last, dict) else None
    if not relative:
        return None, None
    try:
        runs = (root / '.clickthrough/runs').resolve()
        path = (root / relative).resolve() if isinstance(relative, str) and not os.path.isabs(relative) else None
        if path is None or not path.is_relative_to(runs) or not path.is_file() or path.stat().st_size > MAX_RECEIPT_BYTES:
            return None, 'recorded receipt path is missing or outside .clickthrough/runs'
        receipt = json.loads(path.read_text(encoding='utf-8'))
        assertions = receipt['assertions']
        failed = [str(a.get('expected')) for a in assertions if a.get('passed') is not True]
        return {'path': relative, 'status': receipt.get('status'), 'run_id': receipt.get('run_id'),
                'recorded_at': receipt.get('recorded_at'), 'exit_code': receipt.get('exit_code'),
                'target': (receipt.get('environment') or {}).get('target'),
                'assertions': {'total': len(assertions), 'passed': len(assertions) - len(failed), 'failed': failed},
                'artifact_count': len(receipt.get('artifacts') or []),
                'note': 'As recorded; run ct_check to learn whether this receipt is still current.'}, None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return None, f'receipt unreadable: {exc.__class__.__name__}'


# --- tools ----------------------------------------------------------------------------------

NO_ARGS = {'type': 'object', 'properties': {}, 'additionalProperties': False}


def tool_status(project, args):
    return project.ct('status')


def tool_resume(project, args):
    return project.ct('resume')


def tool_doctor(project, args):
    return project.ct('doctor')


def tool_check(project, args):
    flags = ['--require-ready'] if args.get('require_ready') else []
    code, report = project.run('ct-check.py', ['--file', str(project.root / '.clickthrough/flows.yaml'), '--json', *flags],
                               accept=(0, 1, 2))
    report.setdefault('blocking_reasons', blocking_reasons(report))
    report['exit_code'] = code
    report['ready'] = report.get('verdict') == 'READY' and not report.get('errors') and code == 0
    return report


def tool_flow(project, args):
    registry = project.registry()
    wanted = args['flow_id']
    flow = next((f for f in registry['flows'] if isinstance(f, dict) and f.get('id') == wanted), None)
    if flow is None:
        known = [str(f.get('id')) for f in registry['flows'] if isinstance(f, dict)]
        raise ToolError(f'no flow with id {wanted!r}; registered ids: {", ".join(known[:50]) or "none"}')
    receipt, problem = receipt_summary(project.root, flow)
    result = {'flow': flow, 'last_receipt': receipt}
    if problem:
        result['last_receipt_problem'] = problem
    return result


def schema(properties=None, required=None):
    result = {'type': 'object', 'properties': properties or {}, 'additionalProperties': False}
    if required:
        result['required'] = required
    return result


TOOLS = {
    'ct_status': (tool_status, 'Audit status',
                  'Validation errors and warnings, verdict, per-flow status and the next flows to run.', NO_ARGS),
    'ct_resume': (tool_resume, 'What is left to run',
                  'Flows that have not passed yet (next_flows), the next action, and any errors that make prior passes untrustworthy.', NO_ARGS),
    'ct_doctor': (tool_doctor, 'Environment and setup check',
                  'Python and PyYAML versions and which required audit files are missing.', NO_ARGS),
    'ct_check': (tool_check, 'Readiness check',
                 'Run the Clickthrough checker. Returns verdict, errors, warnings, blocking_reasons, coverage and flow/bug summaries. '
                 'Set require_ready to apply the release gate (exit_code 2 means valid data that is not READY). '
                 'Only verdict READY with no errors counts as ready.',
                 schema({'require_ready': {'type': 'boolean', 'description': 'Apply the release gate.'}})),
    'ct_flow': (tool_flow, 'One flow and its last receipt',
                'Read-only registry entry for one flow id plus a summary of its last recorded receipt. The id is looked up in the registry, never used as a path.',
                schema({'flow_id': {'type': 'string', 'minLength': 1, 'maxLength': 128,
                                    'description': 'A flow id from the registry, for example F1.'}}, ['flow_id'])),
}


def tool_descriptors():
    return [{'name': name, 'title': title, 'description': text, 'inputSchema': input_schema,
             'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}}
            for name, (_, title, text, input_schema) in TOOLS.items()]


def call_tool(project, params):
    if not isinstance(params, dict) or not isinstance(params.get('name'), str):
        raise RpcError(INVALID_PARAMS, 'tools/call needs a string "name"')
    arguments = params.get('arguments', {})
    if not isinstance(arguments, dict):
        raise RpcError(INVALID_PARAMS, '"arguments" must be an object')
    if params['name'] not in TOOLS:
        raise RpcError(INVALID_PARAMS, 'Unknown tool: ' + params['name'][:100])
    function, _, _, input_schema = TOOLS[params['name']]
    try:
        problem = validate(arguments, input_schema)
        if problem:
            raise ToolError('Invalid arguments: ' + problem)
        data = function(project, arguments)
    except ToolError as exc:
        return {'content': [{'type': 'text', 'text': str(exc)}], 'isError': True}
    return {'content': [{'type': 'text', 'text': json.dumps(data, indent=2, default=str)}],
            'structuredContent': json.loads(json.dumps(data, default=str)), 'isError': False}


# --- protocol -------------------------------------------------------------------------------

class Server:
    def __init__(self, project):
        self.project = project
        self.initialized = False

    def era(self, params):
        """'modern' when the request carries per-request metadata, else 'legacy'."""
        meta = params.get('_meta') if isinstance(params, dict) else None
        if not isinstance(meta, dict) or VERSION_KEY not in meta:
            return 'legacy'
        if meta[VERSION_KEY] not in MODERN_VERSIONS:
            raise RpcError(UNSUPPORTED_PROTOCOL_VERSION, 'Unsupported protocol version',
                           {'supported': MODERN_VERSIONS + LEGACY_VERSIONS, 'requested': meta[VERSION_KEY]})
        if not isinstance(meta.get(CAPS_KEY), dict):
            raise RpcError(INVALID_PARAMS, '_meta needs ' + CAPS_KEY)
        return 'modern'

    def handle(self, method, params):
        if method == 'initialize':
            if not isinstance(params, dict) or not isinstance(params.get('protocolVersion'), str) \
                    or not isinstance(params.get('capabilities'), dict) or not isinstance(params.get('clientInfo'), dict):
                raise RpcError(INVALID_PARAMS, 'initialize needs protocolVersion, capabilities and clientInfo')
            self.initialized = True
            requested = params['protocolVersion']
            return {'protocolVersion': requested if requested in LEGACY_VERSIONS else LEGACY_VERSIONS[0],
                    'capabilities': {'tools': {'listChanged': False}}, 'serverInfo': SERVER_INFO, 'instructions': INSTRUCTIONS}
        if method not in ('ping', 'server/discover', 'tools/list', 'tools/call'):
            raise RpcError(METHOD_NOT_FOUND, 'Method not found: ' + method[:100])
        era = self.era(params)
        if era == 'legacy' and method not in ('ping', 'server/discover') and not self.initialized:
            raise RpcError(INVALID_REQUEST, 'Server not initialized: send initialize first, or put protocol metadata in _meta')
        if method == 'ping':
            result = {}
        elif method == 'server/discover':
            result = {'supportedVersions': MODERN_VERSIONS, 'capabilities': {'tools': {'listChanged': False}},
                      'instructions': INSTRUCTIONS}
        elif method == 'tools/list':
            if isinstance(params, dict) and params.get('cursor') is not None and not isinstance(params['cursor'], str):
                raise RpcError(INVALID_PARAMS, 'cursor must be a string')
            result = {'tools': tool_descriptors()}
        else:
            result = call_tool(self.project, params)
        if era == 'modern':
            result = {'resultType': 'complete', **result, '_meta': {INFO_KEY: SERVER_INFO}}
        return result

    def message(self, line):
        """Process one input line; return the response message or None."""
        try:
            request = json.loads(line)
        except ValueError:
            return error_response(None, PARSE_ERROR, 'Parse error')
        if not isinstance(request, dict) or request.get('jsonrpc') != '2.0' or not isinstance(request.get('method'), str):
            return error_response(None, INVALID_REQUEST, 'Expected a single JSON-RPC 2.0 request or notification object')
        if 'id' not in request:
            return None  # notifications (initialized, cancelled, ...) need no response
        ident = request['id']
        if isinstance(ident, bool) or not isinstance(ident, (str, int)):
            return error_response(None, INVALID_REQUEST, 'id must be a string or integer')
        params = request.get('params')
        if params is not None and not isinstance(params, dict):
            return error_response(ident, INVALID_PARAMS, 'params must be an object')
        try:
            return {'jsonrpc': '2.0', 'id': ident, 'result': self.handle(request['method'], params)}
        except RpcError as exc:
            return error_response(ident, exc.code, exc.message, exc.data)
        except Exception:
            log(traceback.format_exc())
            return error_response(ident, INTERNAL_ERROR, 'Internal error')


def error_response(ident, code, message, data=None):
    error = {'code': code, 'message': message}
    if data is not None:
        error['data'] = data
    return {'jsonrpc': '2.0', 'id': ident, 'error': error}


def serve(server):
    for raw in sys.stdin.buffer:
        line = raw.strip()
        if not line:
            continue
        try:
            text = line.decode('utf-8')
        except UnicodeDecodeError:
            response = error_response(None, PARSE_ERROR, 'Parse error')
        else:
            response = server.message(text)
        if response is not None:
            # ensure_ascii keeps each message on one line with no raw control characters.
            sys.stdout.write(json.dumps(response) + '\n')
            sys.stdout.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--project', default='.', help='project directory; fixed for the life of the server')
    parser.add_argument('--timeout', type=float, default=60, help='seconds allowed to each child command')
    args = parser.parse_args()
    root = Path(args.project).resolve()
    if not root.is_dir() or args.timeout <= 0:
        parser.error('--project must be an existing directory and --timeout positive')
    log(f'serving {root.name or root} (read-only)')
    serve(Server(Project(root, args.timeout)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
