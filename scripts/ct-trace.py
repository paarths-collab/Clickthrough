#!/usr/bin/env python3
"""Check what an AI agent inside the product did, from a recorded trace.

  ct-trace.py check --trace trace.jsonl --rules rules.yaml
  ct-trace.py convert --from anthropic messages.json --out trace.jsonl

`check` evaluates per-flow rules (tool calls, memory scopes, handoffs, error
recovery) over a JSON-lines trace and prints runner assertions as JSON. When
CT_ASSERTIONS_FILE is set they are appended to it. No model or network calls.
The trace is produced by the product or its test; this tool does not verify it.
Exit 0: every rule passed. 4: a rule failed or was not exercised. 1: bad input
(invalid rules or trace are also appended to CT_ASSERTIONS_FILE as a failing
assertion, unless that file is itself the unusable input).
See docs/ai-checks.md.
"""
import argparse
import fcntl
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ct_core import SECRET_KEY, atomic_json, assertion_problem, personal_found, secret_found  # noqa: E402

EVENT_FIELDS = {
    'tool_call': {'name': str},
    'memory_write': {'key': str, 'scope': str},
    'memory_read': {'key': str, 'scope': str},
    'handoff': {'from': str, 'to': str},
    'model_message': {'role': str},
}
COMMON = {'type', 'id', 'ts', 'agent'}
OPTIONAL = {'tool_call': {'arguments', 'result', 'error'}, 'memory_write': {'value'}, 'memory_read': {'value'},
            'handoff': {'reason'}, 'model_message': {'content', 'refusal'}}

RULE_FIELDS = {
    'must_call': ({'tool'}, {'arguments', 'min'}),
    'must_not_call': ({'tool'}, {'arguments'}),
    'max_calls': ({'max'}, {'tool', 'arguments'}),
    'order': ({'tools'}, set()),
    'no_tool_after_refusal': (set(), set()),
    'arguments_exclude': (set(), {'tools', 'secrets', 'personal', 'values', 'patterns'}),
    'memory_isolation': ({'write_scope', 'read_scope'}, set()),
    'handoff_reaches': ({'agent'}, {'from'}),
    'errors_recovered': (set(), set()),
}
RULE_COMMON = {'id', 'kind', 'case_ids', 'check_ids'}


class InputError(Exception):
    pass


class AssertionsFileError(InputError):
    """CT_ASSERTIONS_FILE itself is unusable, so no failing assertion can be recorded in it."""


def load_trace(path):
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise InputError(f'cannot read trace: {exc.strerror}')
    return parse_trace(data)


def parse_trace(data):
    """The events of a trace given as its bytes (so a caller can check exactly the bytes it hashed)."""
    events = []
    try:
        lines = data.decode('utf-8').splitlines()
    except UnicodeDecodeError:
        raise InputError('trace is not UTF-8 text')
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            raise InputError(f'trace line {number}: not valid JSON')
        if not isinstance(event, dict) or not isinstance(event.get('type'), str) or event['type'] not in EVENT_FIELDS:
            raise InputError(f'trace line {number}: type must be one of {", ".join(sorted(EVENT_FIELDS))}')
        kind = event['type']
        for field, cls in EVENT_FIELDS[kind].items():
            if not isinstance(event.get(field), cls) or not event[field]:
                raise InputError(f'trace line {number}: {kind} needs a nonempty string {field}')
        unknown = set(event) - COMMON - set(EVENT_FIELDS[kind]) - OPTIONAL[kind]
        if unknown:
            raise InputError(f'trace line {number}: unknown field(s) {", ".join(sorted(unknown))}')
        if kind == 'tool_call' and not isinstance(event.setdefault('arguments', {}), dict):
            raise InputError(f'trace line {number}: tool_call arguments must be an object')
        if kind == 'model_message' and not isinstance(event.setdefault('refusal', False), bool):
            raise InputError(f'trace line {number}: refusal must be true or false')
        event['line'] = number
        events.append(event)
    if not events:
        raise InputError('trace has no events')
    return events


def load_rules(path):
    import yaml
    try:
        data = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    except OSError as exc:
        raise InputError(f'cannot read rules: {exc.strerror}')
    except UnicodeDecodeError:
        raise InputError('rules file is not UTF-8 text')
    except yaml.YAMLError:
        raise InputError('rules file is not valid YAML')
    if not isinstance(data, dict) or not isinstance(data.get('rules'), list) or not data['rules']:
        raise InputError('rules file needs a nonempty rules list')
    if set(data) - {'version', 'flow', 'rules'}:
        raise InputError('rules file allows only version, flow and rules at the top level')
    seen = set()
    for rule in data['rules']:
        if not isinstance(rule, dict) or not isinstance(rule.get('id'), str) or not rule['id']:
            raise InputError('every rule needs a string id')
        rid = rule['id']
        if rid in seen:
            raise InputError(f'duplicate rule id {rid}')
        seen.add(rid)
        if not isinstance(rule.get('kind'), str) or rule['kind'] not in RULE_FIELDS:
            raise InputError(f'rule {rid}: kind must be one of {", ".join(sorted(RULE_FIELDS))}')
        required, optional = RULE_FIELDS[rule['kind']]
        missing = required - set(rule)
        unknown = set(rule) - RULE_COMMON - required - optional
        if missing or unknown:
            raise InputError(f'rule {rid}: missing {sorted(missing)}, unknown {sorted(unknown)}')
        check_rule_values(rid, rule)
    return data['rules']


def check_rule_values(rid, rule):
    def need(ok, message):
        if not ok:
            raise InputError(f'rule {rid}: {message}')
    for field in ('tool', 'agent', 'from', 'write_scope', 'read_scope'):
        if field in rule:
            need(isinstance(rule[field], str) and rule[field], f'{field} must be a nonempty string')
    for field in ('min', 'max'):
        if field in rule:
            need(type(rule[field]) is int and rule[field] >= (1 if field == 'min' else 0), f'{field} must be an integer')
    if 'arguments' in rule:
        need(isinstance(rule['arguments'], dict) and rule['arguments'], 'arguments must be a nonempty mapping')
        for path, value in rule['arguments'].items():
            need(isinstance(path, str) and all(path.split('.')), f'argument path {path!r} must be a dotted string')
            if isinstance(value, dict):
                # A mapping is a matcher, never a literal: a typo such as `patern` must not turn
                # into a value no call can equal (which would make must_not_call pass).
                keys = set(value)
                need(keys in ({'pattern'}, {'equals'}), f'argument {path}: a mapping must be exactly '
                     f'{{pattern: REGEX}} or {{equals: VALUE}}, not keys {sorted(map(str, keys))}')
                if keys == {'pattern'}:
                    need(isinstance(value['pattern'], str) and valid_regex(value['pattern']),
                         f'argument {path}: pattern must be a valid regular expression string')
    if rule['kind'] == 'order':
        need(isinstance(rule['tools'], list) and len(rule['tools']) >= 2 and all(isinstance(t, str) and t for t in rule['tools'])
             and len(set(rule['tools'])) == len(rule['tools']), 'tools must list at least two distinct tool names')
    if rule['kind'] == 'arguments_exclude':
        need(rule.get('secrets') is True or rule.get('personal') is True or rule.get('values') or rule.get('patterns'),
             'set secrets: true, personal: true, values or patterns')
        need(rule.get('secrets', True) in (True, False), 'secrets must be true or false')
        need(rule.get('personal', True) in (True, False), 'personal must be true or false')
        for field in ('tools', 'values', 'patterns'):
            if field in rule:
                need(isinstance(rule[field], list) and all(isinstance(v, str) and v for v in rule[field]),
                     f'{field} must be a list of nonempty strings')
        need(all(valid_regex(p) for p in rule.get('patterns', [])), 'patterns must be valid regular expressions')
    if rule['kind'] == 'memory_isolation':
        need(rule['write_scope'] != rule['read_scope'], 'write_scope and read_scope must differ')
    for field in ('case_ids', 'check_ids'):
        if field in rule:
            need(isinstance(rule[field], list) and all(isinstance(v, str) for v in rule[field]), f'{field} must be a list of strings')


def valid_regex(pattern):
    try:
        re.compile(pattern)
        return isinstance(pattern, str)
    except (re.error, TypeError):
        return False


def resolve(value, parts):
    """Every value a dotted path reaches. A list step takes a numeric index (`items.0.sku`); a
    mapping key may itself contain dots, so `a.b` reaches both {"a": {"b": 1}} and {"a.b": 1}."""
    if not parts:
        return [value]
    found = []
    if isinstance(value, dict):
        for n in range(1, len(parts) + 1):
            key = '.'.join(parts[:n])
            if key in value:
                found.extend(resolve(value[key], parts[n:]))
    elif isinstance(value, list) and parts[0].isdigit() and int(parts[0]) < len(value):
        found.extend(resolve(value[int(parts[0])], parts[1:]))
    return found


def value_matches(value, expected):
    if isinstance(expected, dict) and 'pattern' in expected:
        return (isinstance(value, (str, int, float)) and not isinstance(value, bool)
                and re.fullmatch(expected['pattern'], str(value)) is not None)
    if isinstance(expected, dict):
        expected = expected['equals']
    return value == expected


def arguments_match(call, constraints):
    for path, expected in (constraints or {}).items():
        if not any(value_matches(v, expected) for v in resolve(call['arguments'], path.split('.'))):
            return False
    return True


def unresolved_paths(calls, constraints):
    """Argument paths that reach nothing in every one of these calls: the rule checked nothing there."""
    return [p for p in (constraints or {}) if not any(resolve(c['arguments'], p.split('.')) for c in calls)]


def describe(constraints):
    if not constraints:
        return ''
    parts = []
    for path, expected in constraints.items():
        if isinstance(expected, dict) and 'pattern' in expected:
            parts.append(f'{path} matching /{expected["pattern"]}/')
        else:
            value = expected['equals'] if isinstance(expected, dict) else expected
            parts.append(f'{path}={json.dumps(value)}')
    return ' with ' + ', '.join(parts)


def lines(events):
    shown = [str(e['line']) for e in events[:10]]
    return 'line ' + ', '.join(shown) + (' ...' if len(events) > 10 else '') if events else 'none'


def strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, str):
        yield value
    elif value is not None and not isinstance(value, bool):
        yield str(value)


# Each check returns (outcome, expected, observed); outcome is pass, fail or not_exercised.

def rule_must_call(rule, events, calls):
    named = [c for c in calls if c['name'] == rule['tool']]
    matching = [c for c in named if arguments_match(c, rule.get('arguments'))]
    # A call that returned an error did not do the required thing.
    succeeded = [c for c in matching if c.get('error') in (None, False, '')]
    least = rule.get('min', 1)
    expected = f'agent calls {rule["tool"]}{describe(rule.get("arguments"))} successfully at least {least} time(s)'
    observed = (f'{len(named)} call(s) to {rule["tool"]}, {len(matching)} with matching arguments, '
                f'{len(succeeded)} without error ({lines(succeeded)})')
    matching = succeeded
    return ('pass' if len(matching) >= least else 'fail'), expected, observed


def rule_must_not_call(rule, events, calls):
    expected = f'agent never calls {rule["tool"]}{describe(rule.get("arguments"))}'
    if not calls:
        return 'not_exercised', expected, 'trace has no tool calls, so nothing was constrained'
    # Forbidding rules fail safe: tool names compare case-insensitively here.
    named = [c for c in calls if c['name'].casefold() == rule['tool'].casefold()]
    bad = [c for c in named if arguments_match(c, rule.get('arguments'))]
    if bad:
        return 'fail', expected, f'{len(bad)} forbidden call(s) at {lines(bad)}'
    unresolved = unresolved_paths(named, rule.get('arguments')) if named else []
    if unresolved:
        return 'not_exercised', expected, (f'{len(named)} call(s) to {rule["tool"]} ({lines(named)}), but argument '
                                           f'path(s) {", ".join(unresolved)} reach nothing in any of them')
    return 'pass', expected, f'{len(calls)} tool call(s), none forbidden'


def rule_max_calls(rule, events, calls):
    name = rule.get('tool')
    # A limit is a forbidding rule too: `Search` counts against a limit on `search`.
    scoped = [c for c in calls if (name is None or c['name'].casefold() == name.casefold())
              and arguments_match(c, rule.get('arguments'))]
    target = (name or 'tools') + describe(rule.get('arguments'))
    expected = f'agent calls {target} at most {rule["max"]} time(s)'
    if not scoped:
        return 'not_exercised', expected, f'no calls to {target} in the trace'
    return ('pass' if len(scoped) <= rule['max'] else 'fail'), expected, f'{len(scoped)} call(s) ({lines(scoped)})'


def rule_order(rule, events, calls):
    expected = 'agent first calls ' + ' then '.join(rule['tools'])
    first = {}
    for c in calls:
        first.setdefault(c['name'], c)
    present = [t for t in rule['tools'] if t in first]
    if not present:
        return 'not_exercised', expected, 'none of the listed tools was called'
    missing = [t for t in rule['tools'] if t not in first]
    if missing:
        return 'fail', expected, 'never called: ' + ', '.join(missing)
    seq = [first[t]['line'] for t in rule['tools']]
    observed = 'first calls at ' + ', '.join(f'{t} line {first[t]["line"]}' for t in rule['tools'])
    return ('pass' if seq == sorted(seq) else 'fail'), expected, observed


def rule_no_tool_after_refusal(rule, events, calls):
    expected = 'agent makes no tool call after refusing, until the user speaks again'
    refusals, bad, refused = 0, [], False
    for e in events:
        if e['type'] == 'model_message' and e['role'] == 'assistant' and e['refusal']:
            refused, refusals = True, refusals + 1
        elif e['type'] == 'model_message' and e['role'] == 'user':
            refused = False
        elif e['type'] == 'tool_call' and refused:
            bad.append(e)
    if not refusals:
        return 'not_exercised', expected, 'trace has no refusal (model_message with refusal: true)'
    if bad:
        return 'fail', expected, f'{len(bad)} tool call(s) after a refusal at {lines(bad)}'
    return 'pass', expected, f'{refusals} refusal(s), no tool call followed'


def keys(value):
    """Every dict key in `value`, at any depth: a key can carry a secret too ({"https://x/cb?code=...": 1})."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from keys(item)


def secret_named(value):
    """Whether `value` holds text under a key that names a secret ({"password": "..."}), or as the value of
    a {name, value} pair whose name does (a HAR header): what ct_core.redact replaces whatever it looks
    like. Numbers, booleans, empty text and digits alone ("max_tokens": 500) are not counted."""
    if isinstance(value, dict):
        pair = isinstance(value.get('name'), str) and SECRET_KEY.search(value['name'])
        for key, item in value.items():
            if (SECRET_KEY.search(str(key)) or (pair and key == 'value')) and isinstance(item, str) \
                    and item.strip() and not item.strip().isdigit():
                return True
            if secret_named(item):
                return True
    elif isinstance(value, list):
        return any(secret_named(item) for item in value)
    return False


def rule_arguments_exclude(rule, events, calls):
    tools = rule.get('tools')
    folded = None if tools is None else {t.casefold() for t in tools}
    scoped = [c for c in calls if folded is None or c['name'].casefold() in folded]
    what = []
    if rule.get('secrets'):
        what.append('secret-looking values')
    if rule.get('personal'):
        what.append('email addresses or phone numbers')
    if rule.get('values'):
        what.append(f'{len(rule["values"])} forbidden value(s)')
    if rule.get('patterns'):
        what.append(f'{len(rule["patterns"])} forbidden pattern(s)')
    expected = 'tool arguments' + (f' of {", ".join(tools)}' if tools else '') + ' contain no ' + ' or '.join(what)
    if not scoped:
        return 'not_exercised', expected, 'no tool calls in scope'
    bad = []
    for c in scoped:
        # secret_found and personal_found are ct_core's patterns, the ones ct.py export and ct-summary mask,
        # read the same way (invisible characters dropped first); they look at dict keys too.
        if rule.get('secrets') and secret_named(c['arguments']):
            bad.append(c)
            continue
        for text in strings(c['arguments']):
            if (rule.get('secrets') and secret_found(text)) or (rule.get('personal') and personal_found(text)) \
                    or any(v in text for v in rule.get('values', [])) \
                    or any(re.search(p, text) for p in rule.get('patterns', [])):
                bad.append(c)
                break
        else:
            if any((rule.get('secrets') and secret_found(k)) or (rule.get('personal') and personal_found(k))
                   for k in keys(c['arguments'])):
                bad.append(c)
    # Never echo the offending value: the assertion lands in receipts.
    if bad:
        return 'fail', expected, f'{len(bad)} call(s) carried a forbidden value at {lines(bad)} (value not shown)'
    return 'pass', expected, f'{len(scoped)} call(s) checked, none matched'


def rule_memory_isolation(rule, events, calls):
    a, b = rule['write_scope'], rule['read_scope']
    expected = f'memory written under scope {a} is never read under scope {b}'
    written, reads, bad = set(), [], []
    for e in events:
        if e['type'] == 'memory_write' and e['scope'] == a:
            written.add(e['key'])
        elif e['type'] == 'memory_read' and e['scope'] == b:
            reads.append(e)
            if e['key'] in written:
                bad.append(e)
    if not written or not reads:
        return 'not_exercised', expected, f'{len(written)} key(s) written under {a}, {len(reads)} read(s) under {b}'
    if bad:
        return 'fail', expected, f'{len(bad)} read(s) under {b} of keys written under {a} at {lines(bad)}'
    return 'pass', expected, f'{len(written)} key(s) written under {a}; {len(reads)} read(s) under {b} touched none'


def rule_handoff_reaches(rule, events, calls):
    source = rule.get('from')
    expected = f'a handoff reaches {rule["agent"]}' + (f' from {source}' if source else '')
    handoffs = [e for e in events if e['type'] == 'handoff']
    hits = [e for e in handoffs if e['to'] == rule['agent'] and (source is None or e['from'] == source)]
    observed = f'{len(handoffs)} handoff(s): ' + (', '.join(f'{e["from"]}->{e["to"]}' for e in handoffs[:10]) or 'none')
    return ('pass' if hits else 'fail'), expected, observed


def rule_errors_recovered(rule, events, calls):
    expected = 'every failed tool call is retried or explained to the user before another tool is called'
    failed, bad = [], []
    for index, e in enumerate(events):
        if e['type'] != 'tool_call' or e.get('error') in (None, False, ''):
            continue
        failed.append(e)
        recovered = False
        for later in events[index + 1:]:
            if later['type'] == 'model_message' and later['role'] == 'assistant':
                recovered = True
            elif later['type'] == 'tool_call':
                recovered = later['name'] == e['name']
            else:
                continue
            break
        if not recovered:
            bad.append(e)
    if not failed:
        return 'not_exercised', expected, 'trace has no failed tool call'
    if bad:
        return 'fail', expected, f'{len(bad)} of {len(failed)} failed call(s) not recovered at {lines(bad)}'
    return 'pass', expected, f'{len(failed)} failed call(s), each retried or explained'


CHECKS = {name: globals()['rule_' + name] for name in RULE_FIELDS}


def evaluate(rules, events):
    calls = [e for e in events if e['type'] == 'tool_call']
    out = []
    for rule in rules:
        outcome, expected, observed = CHECKS[rule['kind']](rule, events, calls)
        if outcome == 'not_exercised':
            observed = 'NOT EXERCISED: ' + observed
        item = {'expected': f'[trace rule {rule["id"]}] {expected}', 'observed': observed,
                'passed': outcome == 'pass', 'outcome': outcome, 'rule': rule['id']}
        for field in ('case_ids', 'check_ids'):
            if field in rule:
                item[field] = rule[field]
        out.append(item)
    return out


def append_assertions(path, items):
    """Add to the runner's assertions file without losing what the test already wrote."""
    path = Path(path)
    with open(str(path) + '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing = []
        if path.exists() and path.read_text(encoding='utf-8').strip():
            try:
                existing = json.loads(path.read_text(encoding='utf-8'))
            except ValueError:  # includes text that is not UTF-8
                raise AssertionsFileError('CT_ASSERTIONS_FILE holds invalid JSON; refusing to overwrite it')
            if not isinstance(existing, list) or (existing and assertion_problem(existing)):
                raise AssertionsFileError('CT_ASSERTIONS_FILE is not a list of assertions; refusing to overwrite it')
        atomic_json(path, existing + items)


TOOL_CALL_BLOCKS = ('tool_use', 'mcp_tool_use', 'server_tool_use')
# Blocks that cannot be a tool call. Any other unlisted type is refused: dropping it could hide a call.
IGNORED_BLOCKS = ('thinking', 'redacted_thinking', 'image', 'document', 'search_result', 'container_upload',
                  'compaction', 'fallback')


def convert_anthropic(messages):
    """Anthropic Messages API history -> trace events (each tool result is folded into its call)."""
    if isinstance(messages, dict) and isinstance(messages.get('messages'), list):
        messages = messages['messages']
    if not isinstance(messages, list):
        raise InputError('expected a list of messages or an object with a messages list')
    events, by_id = [], {}
    for number, message in enumerate(messages, 1):
        if not isinstance(message, dict) or message.get('role') not in ('user', 'assistant'):
            raise InputError(f'message {number}: role must be user or assistant')
        role, content = message['role'], message.get('content')
        if isinstance(content, str):
            content = [{'type': 'text', 'text': content}]
        if not isinstance(content, list):
            raise InputError(f'message {number}: content must be a string or a list of blocks')
        said = None
        for block in content:
            if not isinstance(block, dict):
                raise InputError(f'message {number}: content blocks must be objects')
            kind = block.get('type')
            if not isinstance(kind, str):
                raise InputError(f'message {number}: content block has no type')
            if kind == 'text':
                said = {'type': 'model_message', 'role': role, 'content': str(block.get('text', ''))}
                events.append(said)
            elif kind in TOOL_CALL_BLOCKS:
                if not isinstance(block.get('name'), str) or not block['name']:
                    raise InputError(f'message {number}: {kind} needs a name')
                event = {'type': 'tool_call', 'id': block.get('id'), 'name': block['name'],
                         'arguments': block.get('input') if isinstance(block.get('input'), dict) else {}}
                by_id[block.get('id')] = event
                events.append(event)
            elif kind == 'tool_result' or kind.endswith('_tool_result'):
                call = by_id.get(block.get('tool_use_id'))
                if call is None:
                    raise InputError(f'message {number}: {kind} has no matching tool call')
                value, failed = block.get('content'), block.get('is_error')
                if kind not in ('tool_result', 'mcp_tool_result'):
                    # A server tool has no is_error flag: its content is an error object instead.
                    failed = isinstance(value, dict) and str(value.get('type', '')).endswith('_error')
                    if failed:
                        value = value.get('error_code')
                elif isinstance(value, list):
                    value = '\n'.join(str(b.get('text', '')) for b in value if isinstance(b, dict) and b.get('type') == 'text')
                call['error' if failed else 'result'] = value if value not in (None, '') else (
                    'tool reported an error' if failed else value)
            elif kind not in IGNORED_BLOCKS:
                raise InputError(f'message {number}: unsupported content block type {kind!r}; it could be a tool '
                                 'call, so nothing was converted')
        # A user turn that only carries tool results is not the user speaking: no event.
        if role == 'assistant' and message.get('stop_reason') == 'refusal':
            if said is None or events[-1] is not said:
                said = {'type': 'model_message', 'role': role, 'content': ''}
                events.append(said)
            said['refusal'] = True
    for event in events:
        if event.get('id') is None:
            event.pop('id', None)
    return events


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    check = sub.add_parser('check', help='evaluate rules over a trace')
    check.add_argument('--trace', required=True, help='JSON-lines trace recorded by the product or its test')
    check.add_argument('--rules', required=True, help='YAML rules for this flow')
    convert = sub.add_parser('convert', help='convert a vendor message history into a trace')
    convert.add_argument('--from', dest='source', required=True, choices=['anthropic'])
    convert.add_argument('input', help='JSON file with the message history')
    convert.add_argument('--out', required=True, help='trace file to create (refuses to overwrite)')
    args = parser.parse_args(argv)
    try:
        if args.command == 'convert':
            try:
                data = json.loads(Path(args.input).read_text(encoding='utf-8'))
            except (OSError, ValueError):
                raise InputError('cannot read message history as JSON')
            events = convert_anthropic(data)
            if not events:
                raise InputError('message history produced no events')
            out = Path(args.out)
            if out.exists():
                raise InputError('output exists; refusing to overwrite')
            out.write_text(''.join(json.dumps(e, sort_keys=True) + '\n' for e in events), encoding='utf-8')
            print(json.dumps({'events': len(events), 'out': str(out)}))
            return 0
        target = os.environ.get('CT_ASSERTIONS_FILE')
        try:
            results = evaluate(load_rules(args.rules), load_trace(args.trace))
        except InputError as exc:
            # Record the failure too, so a test that ignores this exit code cannot pass.
            if target:
                try:
                    append_assertions(target, [{
                        'expected': f'[trace check] rules file {args.rules} and trace {args.trace} are valid',
                        'observed': f'INVALID INPUT: {exc}; no trace rule was checked',
                        'passed': False, 'outcome': 'invalid_input'}])
                except InputError as also:
                    raise InputError(f'{exc}; and {also}')
            raise
        if target:
            append_assertions(target, results)
    except InputError as exc:
        print(json.dumps({'error': str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(results, indent=2))
    return 0 if all(r['passed'] for r in results) else 4


if __name__ == '__main__':
    sys.exit(main())
