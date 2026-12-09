#!/usr/bin/env python3
"""Report the token and time cost of a run from collected Claude Code session logs.

Usage:
  run-cost.py <session.jsonl | raw folder> [--gap-minutes N] [--run-json run.json]

A session file is read together with its `<session>/subagents/*.jsonl` logs; a
folder is searched for every `*.jsonl` below it. The output is JSON on stdout.
Nothing is estimated: a token kind that no log reports is null, and a line that
cannot be parsed is counted in `skipped_lines`.

Besides tokens and time it reports what the logs show about the work itself,
each with its definition in the output: `models` (the model named by each
assistant message), `timeline` (every tool call and every piece of assistant
text, with its time from the start of the run, so a scorer can date when a
finding was first stated) and `test_executions` (shell commands that ran a
test runner). Whether a finding is confirmed, or a test was needed, is not in
the logs: those are decided at scoring time.

Not installed into projects; it is a tool for evaluating the pack itself.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile

KINDS = ('input', 'output', 'cache_creation', 'cache_read')
USAGE_FIELDS = {'input': 'input_tokens', 'output': 'output_tokens',
                'cache_creation': 'cache_creation_input_tokens', 'cache_read': 'cache_read_input_tokens'}
DEFINITION = ('tokens = message.usage of each assistant message, counted once per message.id. '
              'input = input_tokens (not read from cache), output = output_tokens, '
              'cache_creation = cache_creation_input_tokens, cache_read = cache_read_input_tokens. '
              'total = input + output + cache_creation + cache_read: a plain count with no weighting by price. '
              'Cache reads are cheap per token and usually the largest part, so compare kinds as well as the total.')
TIMELINE_DEFINITION = (
    'One entry per tool call (kind tool_use) and per assistant text block (kind text), deduplicated across the '
    'streamed lines of a message, ordered by the timestamp of the log line that first contains it. seconds is '
    'measured from the earliest timestamp in all logs. detail is the first %d characters of the text, the Bash '
    'command, or the file path, URL or pattern the tool was given. result_is_error is true when the tool_result '
    'has is_error true, false when a result was logged without it, null when no result was logged. The log shows when something was written, not when the '
    'agent learned it.')
DETAIL_CHARS = 200
TEST_RUNNERS = (
    ('Clickthrough check', r'\bct\.py\s+(?:run|recheck|check|verify)\b|\bct-run-all\.py\b|\bct_quick\.py\s+check\b'),
    ('npm test', r'\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test\b'),
    ('node --test', r'\bnode\b[^|;&\n]*\s--test\b'),
    ('playwright test', r'\bplaywright\s+test\b'),
    ('pytest', r'\bpytest\b'),
    ('unittest', r'\bpython3?\s+-m\s+unittest\b'),
    ('jest, vitest or mocha', r'\b(?:jest|vitest|mocha)\b'),
    ('go test', r'\bgo\s+test\b'),
    ('cargo test', r'\bcargo\s+test\b'),
)
TEST_DEFINITION = (
    'A test execution is one Bash tool call whose command matches one of these runners, counted once under the '
    'first that matches: ' + '; '.join(name for name, _ in TEST_RUNNERS) + '. failed counts those whose tool_result '
    'has is_error true (Claude Code sets it when the command exits non-zero); unknown counts those with no logged '
    'result. A test run through a script or alias of another name is not counted. Whether a test was necessary is '
    'not in the logs: it needs the scorer, or a list of the tests each change affects.')
SKILL_FILE = re.compile(r'(?:^|[\\/])skills[\\/]([^\\/]+)[\\/]SKILL\.md$')
NO_PHASE = '(before first skill)'


def find_logs(target):
    path = Path(target)
    if path.is_dir():
        return sorted(path.rglob('*.jsonl'))
    if path.is_file():
        side = path.with_suffix('') / 'subagents'
        return [path] + (sorted(side.glob('*.jsonl')) if side.is_dir() else [])
    return []


def parse_time(text):
    try:
        return datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError):
        return None


def phase_start(block):
    """The skill name when this tool_use begins a phase, else None."""
    data = block.get('input') if isinstance(block.get('input'), dict) else {}
    if block.get('name') == 'Skill' and isinstance(data.get('skill'), str):
        return data['skill']
    if block.get('name') == 'Read' and isinstance(data.get('file_path'), str):
        found = SKILL_FILE.search(data['file_path'])
        return found.group(1) if found else None
    return None


def detail_of(name, data):
    """A short description of what a tool was given, for the timeline."""
    for key in ('command', 'file_path', 'url', 'pattern', 'skill', 'path', 'query', 'description'):
        if isinstance(data.get(key), str):
            return data[key][:DETAIL_CHARS]
    return ''


def test_runner(command):
    for name, pattern in TEST_RUNNERS:
        if re.search(pattern, command):
            return name
    return None


def result_bytes(content):
    if isinstance(content, str):
        return len(content.encode('utf-8'))
    if isinstance(content, list):
        return sum(len(str(part.get('text', '')).encode('utf-8')) for part in content if isinstance(part, dict))
    return 0


def empty_tally():
    return {'seen': dict.fromkeys(KINDS, False), 'tokens': dict.fromkeys(KINDS, 0), 'messages': 0}


def add_usage(tally, usage):
    tally['messages'] += 1
    for kind in KINDS:
        value = usage.get(kind)
        if value is not None:
            tally['seen'][kind] = True
            tally['tokens'][kind] += value


def finish_tally(tally):
    out = {kind: tally['tokens'][kind] if tally['seen'][kind] else None for kind in KINDS}
    out['total'] = sum(out.values()) if all(value is not None for value in out.values()) else None
    return out


def read_log(path, messages, results, counts, events=None):
    """Fill `messages` (by id, usage merged by maximum) and `results` (by tool_use_id).

    Returns the entries of this file as (timestamp, message_key or None) in file order.
    """
    entries = []
    with open(path, encoding='utf-8', errors='replace') as handle:
        for line in handle:
            if not line.strip():
                continue
            counts['lines'] += 1
            try:
                entry = json.loads(line)
            except ValueError:
                entry = None
            if not isinstance(entry, dict):
                counts['skipped_lines'] += 1
                continue
            stamp = parse_time(entry.get('timestamp')) if isinstance(entry.get('timestamp'), str) else None
            if isinstance(entry.get('timestamp'), str) and stamp is None:
                counts['bad_timestamps'] += 1
            message = entry.get('message') if isinstance(entry.get('message'), dict) else {}
            key = None
            if entry.get('type') == 'assistant' and message:
                key = message.get('id')
                if not isinstance(key, str):
                    counts['assistant_without_id'] += 1
                    key = '%s:%d' % (path, counts['lines'])
                record = messages.get(key)
                if record is None:
                    record = messages[key] = {'usage': {}, 'tools': [], 'tool_ids': set(),
                                              'starts': []}
                usage = message.get('usage') if isinstance(message.get('usage'), dict) else {}
                for kind, field in USAGE_FIELDS.items():
                    value = usage.get(field)
                    if isinstance(value, int) and not isinstance(value, bool):
                        record['usage'][kind] = max(record['usage'].get(kind, 0), value)
                if isinstance(message.get('model'), str) and message['model']:
                    record['model'] = message['model']
                blocks = message.get('content') if isinstance(message.get('content'), list) else []
                for number, block in enumerate(blocks):
                    if events is not None and isinstance(block, dict) and block.get('type') == 'text' \
                            and isinstance(block.get('text'), str) and block['text'].strip():
                        events.append((stamp, str(path), 'text', (key, number), None, block['text']))
                    if isinstance(block, dict) and block.get('type') == 'tool_use' \
                            and block.get('id') not in record['tool_ids']:
                        if events is not None:
                            data = block.get('input') if isinstance(block.get('input'), dict) else {}
                            events.append((stamp, str(path), 'tool_use', block.get('id'), str(block.get('name')),
                                           data))
                        record['tool_ids'].add(block.get('id'))
                        record['tools'].append((block.get('id'), str(block.get('name'))))
                        started = phase_start(block)
                        if started:
                            record['starts'].append(started)
            elif entry.get('type') == 'user' and isinstance(message.get('content'), list):
                for block in message['content']:
                    if isinstance(block, dict) and block.get('type') == 'tool_result':
                        results.setdefault(block.get('tool_use_id'), result_bytes(block.get('content')))
                        if events is not None:
                            events.append((stamp, str(path), 'result', block.get('tool_use_id'), None,
                                           block.get('is_error') is True))
            entries.append((stamp, key))
    return entries


def analyse(paths, gap_seconds):
    counts = {'lines': 0, 'skipped_lines': 0, 'bad_timestamps': 0, 'assistant_without_id': 0}
    messages, results, owners, per_file, events = {}, {}, {}, [], []
    for path in paths:
        before = set(messages)
        entries = read_log(path, messages, results, counts, events)
        for key in messages:
            if key not in before:
                owners[key] = str(path)
        per_file.append((str(path), entries))
    if counts['lines'] == 0:
        return None

    total, phases, tools = empty_tally(), {}, {}
    phase_of = {}
    for path, entries in per_file:
        current = NO_PHASE
        for _, key in entries:
            # A message repeated in another log belongs to the first log that has it.
            if key is None or owners[key] != path or key in phase_of:
                continue
            if messages[key]['starts']:
                current = messages[key]['starts'][-1]
            phase_of[key] = current
    tool_ids = {}
    for key, record in messages.items():
        usage = record['usage']
        add_usage(total, usage)
        phase = phases.setdefault(phase_of.get(key, NO_PHASE), {'tally': empty_tally(), 'seconds': 0.0})
        add_usage(phase['tally'], usage)
        for name in sorted({name for _, name in record['tools']}):
            entry = tools.setdefault(name, {'tally': empty_tally(), 'calls': 0, 'result_bytes': 0})
            add_usage(entry['tally'], usage)
        for tool_id, name in record['tools']:
            tools.setdefault(name, {'tally': empty_tally(), 'calls': 0, 'result_bytes': 0})['calls'] += 1
            tool_ids[tool_id] = name
    unmatched = 0
    for tool_id, size in results.items():
        if tool_id in tool_ids:
            tools[tool_ids[tool_id]]['result_bytes'] += size
        else:
            unmatched += size

    # Time: gaps between consecutive timestamps. Merged across logs for the
    # run; per phase it is summed per log, so parallel subagents count twice.
    stamps = sorted(stamp for _, entries in per_file for stamp, _ in entries if stamp is not None)
    wall = (stamps[-1] - stamps[0]) / 60 if stamps else None
    active = sum(b - a for a, b in zip(stamps, stamps[1:]) if b - a <= gap_seconds) / 60 if stamps else None
    for path, entries in per_file:
        previous, current = None, NO_PHASE
        for stamp, key in entries:
            if key in phase_of and owners[key] == path:
                current = phase_of[key]
            if stamp is None:
                continue
            if previous is not None and 0 <= stamp - previous <= gap_seconds:
                phases[current]['seconds'] += stamp - previous
            previous = stamp

    def minutes(value):
        return None if value is None else round(value, 2)

    timeline, tests = work_of(events, stamps[0] if stamps else None)
    models = {}
    for record in messages.values():
        if record.get('model'):
            models[record['model']] = models.get(record['model'], 0) + 1

    result = dict(finish_tally(total))
    result.update({
        'token_definition': DEFINITION,
        'assistant_messages': total['messages'],
        'wall_minutes': minutes(wall),
        'active_minutes': minutes(active),
        'active_gap_minutes': gap_seconds / 60,
        'logs': len(paths),
        'by_phase': {name: dict(finish_tally(data['tally']), messages=data['tally']['messages'],
                                active_minutes=minutes(data['seconds'] / 60))
                     for name, data in phases.items()},
        'by_phase_note': 'A phase starts at a Skill tool call or a Read of skills/<name>/SKILL.md, in the same '
                         'message that issues it, and lasts until the next one in the same log. '
                         'active_minutes per phase is summed per log.',
        'by_tool': {name: dict(finish_tally(data['tally']), turns=data['tally']['messages'],
                               calls=data['calls'], result_bytes=data['result_bytes'])
                    for name, data in sorted(tools.items())},
        'by_tool_note': 'Tokens are those of the turns that issued the tool. A turn issuing several tools '
                        'counts in each, so by_tool does not sum to the total. result_bytes is the size of '
                        'the text of the tool results returned.',
        'unmatched_result_bytes': unmatched,
        'models': dict(sorted(models.items())),
        'models_note': 'Assistant messages per model named in the log (message.model); a message that names no '
                       'model is not counted.',
        'timeline': timeline,
        'timeline_definition': TIMELINE_DEFINITION % DETAIL_CHARS,
        'test_executions': tests,
        'test_executions_definition': TEST_DEFINITION,
    })
    result.update(counts)
    return result


def work_of(events, start):
    """The timeline and the test executions from the events read_log collected."""
    outcome = {}
    for stamp, _, kind, ident, _, value in events:
        if kind == 'result':
            outcome.setdefault(ident, value)
    seen, timeline = set(), []
    order = sorted(range(len(events)), key=lambda i: (events[i][0] is None, events[i][0] or 0, i))
    for index in order:
        stamp, path, kind, ident, name, value = events[index]
        mark = (kind, ident if ident is not None else index)
        if kind == 'result' or mark in seen:
            continue
        seen.add(mark)
        entry = {'seconds': None if stamp is None or start is None else round(stamp - start, 3),
                 'at': None if stamp is None else datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
                 'log': Path(path).name, 'kind': kind}
        if kind == 'text':
            entry['detail'] = value[:DETAIL_CHARS]
        else:
            entry.update(tool=name, id=ident, detail=detail_of(name, value), result_is_error=outcome.get(ident))
            if name == 'Bash' and isinstance(value.get('command'), str):
                runner = test_runner(value['command'])
                if runner:
                    entry['test_runner'] = runner
        timeline.append(entry)
    runs = [e for e in timeline if e.get('test_runner')]
    by_runner = {}
    for entry in runs:
        by_runner[entry['test_runner']] = by_runner.get(entry['test_runner'], 0) + 1
    tests = {'count': len(runs), 'failed': sum(e['result_is_error'] is True for e in runs),
             'unknown': sum(e['result_is_error'] is None for e in runs), 'by_runner': dict(sorted(by_runner.items())),
             'calls': [{k: e[k] for k in ('seconds', 'log', 'id', 'test_runner', 'detail', 'result_is_error')}
                       for e in runs]}
    return timeline, tests


def update_run_json(path, report):
    path = Path(path)
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('run.json is not a JSON object')
    data['tokens'] = report['total']
    data['minutes'] = report['wall_minutes']
    data['tokens_breakdown'] = {kind: report[kind] for kind in KINDS}
    data['tokens_breakdown']['definition'] = 'total = input + output + cache_creation + cache_read'
    handle, name = tempfile.mkstemp(prefix='.run-cost-', dir=str(path.parent))
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as out:
            json.dump(data, out, indent=2)
            out.write('\n')
        os.replace(name, path)
    except BaseException:
        if os.path.exists(name):
            os.unlink(name)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('target', help='session .jsonl file or a folder of collected logs')
    parser.add_argument('--gap-minutes', type=float, default=5.0,
                        help='gaps longer than this are idle time, not counted as active (default 5)')
    parser.add_argument('--run-json', help='write tokens, minutes and tokens_breakdown into this run.json')
    args = parser.parse_args(argv)
    report = analyse(find_logs(args.target), args.gap_minutes * 60)
    if report is None:
        print('run-cost: no session log lines found in %s' % args.target, file=sys.stderr)
        return 2
    if args.run_json:
        if report['total'] is None or report['wall_minutes'] is None:
            print('run-cost: tokens or time are unknown in these logs; %s was not changed' % args.run_json,
                  file=sys.stderr)
            return 2
        try:
            update_run_json(args.run_json, report)
        except (OSError, ValueError) as error:
            print('run-cost: cannot update %s: %s' % (args.run_json, error), file=sys.stderr)
            return 2
    json.dump(report, sys.stdout, indent=2)
    sys.stdout.write('\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
