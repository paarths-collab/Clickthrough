#!/usr/bin/env python3
"""Report the token and time cost of a run from collected Claude Code session logs.

Usage:
  run-cost.py <session.jsonl | raw folder> [--gap-minutes N] [--run-json run.json]

A session file is read together with its `<session>/subagents/*.jsonl` logs; a
folder is searched for every `*.jsonl` below it. The output is JSON on stdout.
Nothing is estimated: a token kind that no log reports is null, and a line that
cannot be parsed is counted in `skipped_lines`.

Besides the totals it reports, each counted once per message id: the token kinds
per agent (the main session and each subagent log or sidechain), tokens excluding
cache reads, model calls per model, the cost the logs themselves record (null
with the reason when they record none), tool calls by name with MCP tools per
server and the size of their results, files the agent read (the Read tool; file
operands of cat/head/tail/sed/less/nl in Bash, labelled as detected), and
wall-clock and active minutes from the timestamps of all logs merged, so
subagents running at the same time are never added up. `complete` is false,
with reasons in `incomplete`, when a log is cut short or a subagent was started
but its log is missing; a figure that is unknown is null with its reason in
`unknown`, never 0. Only Claude Code session logs are read: other formats (Codex
rollouts included, whose format was not verified here) give every figure null.

Not installed into projects; it is a tool for evaluating the pack itself.
"""
import argparse
from datetime import datetime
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
CLAUDE_TYPES = {'assistant', 'user', 'system', 'summary', 'attachment', 'progress', 'cost-state'}
SUBAGENT_TOOLS = {'Task', 'Agent'}
READ_COMMAND = re.compile(r'(?:^|[;&|(]\s*)(cat|head|tail|less|more|nl|bat|sed)\s+([^;&|<>]*)')
FILE_WORD = re.compile(r'^[\w~.][\w./~+-]*$')
FILES_LISTED = 100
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


def finish_tally(tally, empty_is_zero=False):
    # A phase with no messages used no tokens: zero is known there, not unknown.
    out = {kind: tally['tokens'][kind] if tally['seen'][kind] or (empty_is_zero and not tally['messages'])
           else None for kind in KINDS}
    out['total'] = sum(out.values()) if all(value is not None for value in out.values()) else None
    return out


def command_files(command):
    """File operands of plain read commands in a shell command (a heuristic: options and globs are skipped)."""
    found = []
    for match in READ_COMMAND.finditer(command if isinstance(command, str) else ''):
        words = match.group(2).split()
        script_given = False
        for word in words:
            word = word.strip('\'"')
            if not word or word.startswith('-'):
                continue
            if match.group(1) == 'sed' and not script_given:
                script_given = True  # the first operand of sed is its script
                continue
            if FILE_WORD.match(word) and ('.' in word or '/' in word) and not word.replace('.', '').isdigit():
                found.append(word)
    return found


def display_path(path, cwd):
    """A file path relative to the session folder, or only its last two parts when it is outside it."""
    if not isinstance(path, str) or not path:
        return None
    if cwd and path.startswith(cwd.rstrip('/') + '/'):
        return path[len(cwd.rstrip('/')) + 1:]
    if not path.startswith('/'):
        return path
    return '(outside)/' + '/'.join(Path(path).parts[-2:])


def read_log(path, messages, results, counts, extra=None):
    """Fill `messages` (by id, usage merged by maximum) and `results` (by tool_use_id).

    Returns the entries of this file as (timestamp, message_key or None) in file order.
    `extra` collects what the rest of the report needs: costs, Claude Code line types, the session folder and
    whether the last line was cut short.
    """
    extra = extra if extra is not None else {}
    entries = []
    last_bad = False
    with open(path, encoding='utf-8', errors='replace') as handle:
        for line in handle:
            if not line.strip():
                continue
            counts['lines'] += 1
            try:
                entry = json.loads(line)
            except ValueError:
                entry = None
            last_bad = not isinstance(entry, dict)
            if not isinstance(entry, dict):
                counts['skipped_lines'] += 1
                continue
            kind = entry.get('type')
            if isinstance(kind, str):
                extra.setdefault('types', set()).add(kind)
            if isinstance(entry.get('cwd'), str) and not extra.get('cwd'):
                extra['cwd'] = entry['cwd']
            if kind == 'cost-state' and isinstance(entry.get('totalCostUSD'), (int, float)) \
                    and not isinstance(entry.get('totalCostUSD'), bool):
                extra['cost_state'] = max(extra.get('cost_state', 0.0), float(entry['totalCostUSD']))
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
                                              'starts': [], 'model': None, 'sidechain': False, 'cost': None,
                                              'inputs': {}}
                if isinstance(message.get('model'), str):
                    record['model'] = message['model']
                if entry.get('isSidechain') is True:
                    record['sidechain'] = True
                    if isinstance(entry.get('agentId'), str):
                        record['agent'] = entry['agentId']
                if isinstance(entry.get('costUSD'), (int, float)) and not isinstance(entry.get('costUSD'), bool):
                    record['cost'] = max(record['cost'] or 0.0, float(entry['costUSD']))
                usage = message.get('usage') if isinstance(message.get('usage'), dict) else {}
                for kind, field in USAGE_FIELDS.items():
                    value = usage.get(field)
                    if isinstance(value, int) and not isinstance(value, bool):
                        record['usage'][kind] = max(record['usage'].get(kind, 0), value)
                for block in message.get('content') if isinstance(message.get('content'), list) else []:
                    if isinstance(block, dict) and block.get('type') == 'tool_use' \
                            and block.get('id') not in record['tool_ids']:
                        record['tool_ids'].add(block.get('id'))
                        record['tools'].append((block.get('id'), str(block.get('name'))))
                        if isinstance(block.get('input'), dict):
                            record['inputs'][block.get('id')] = block['input']
                        started = phase_start(block)
                        if started:
                            record['starts'].append(started)
            elif entry.get('type') == 'user' and isinstance(message.get('content'), list):
                for block in message['content']:
                    if isinstance(block, dict) and block.get('type') == 'tool_result':
                        results.setdefault(block.get('tool_use_id'), result_bytes(block.get('content')))
            entries.append((stamp, key))
    if last_bad:
        extra.setdefault('cut_short', []).append(str(path))
    return entries


def agent_of(path, record):
    """'main' for the session's own turns; 'subagent:<log or agent id>' for a subagent's."""
    path = Path(path)
    if path.parent.name == 'subagents':
        return 'subagent:' + path.stem
    if record.get('sidechain'):
        return 'subagent:' + str(record.get('agent') or 'sidechain')
    return 'main'


def merged_minutes(stamps, gap_seconds):
    """(wall, active) seconds over timestamps of any number of logs merged: a moment counts once."""
    stamps = sorted(stamps)
    if not stamps:
        return None, None
    return stamps[-1] - stamps[0], sum(b - a for a, b in zip(stamps, stamps[1:]) if b - a <= gap_seconds)


def max_parallel(spans):
    """The most logs whose [first, last] timestamps overlap at one moment."""
    events = sorted([(a, 1) for a, _ in spans] + [(b, -1) for _, b in spans], key=lambda e: (e[0], -e[1]))
    best = current = 0
    for _, step in events:
        current += step
        best = max(best, current)
    return best


def unknown_report(reason):
    """Every figure null, with the reason: for logs that are missing or not Claude Code's."""
    out = dict.fromkeys(KINDS)
    out.update({'total': None, 'combined_raw': None, 'excluding_cache_reads': None, 'complete': False,
                'incomplete': [reason], 'unknown': {'all': reason}, 'token_definition': DEFINITION,
                'model_calls': None, 'tool_calls': None, 'files_read': None, 'cost': None,
                'wall_minutes': None, 'active_minutes': None, 'by_agent': None})
    return out


def analyse(paths, gap_seconds):
    counts = {'lines': 0, 'skipped_lines': 0, 'bad_timestamps': 0, 'assistant_without_id': 0}
    messages, results, owners, per_file = {}, {}, {}, []
    extra = {}
    for path in paths:
        before = set(messages)
        entries = read_log(path, messages, results, counts, extra)
        for key in messages:
            if key not in before:
                owners[key] = str(path)
        per_file.append((str(path), entries))
    if counts['lines'] == 0:
        return None
    if not extra.get('types', set()) & CLAUDE_TYPES:
        report = unknown_report('these logs are not Claude Code session logs (no assistant or user lines); '
                                'only Claude Code logs are read. Codex and other harness logs are not: their '
                                'format was not verified here, so their usage is unknown, never estimated')
        report.update(counts, logs=len(paths))
        return report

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
                # The first message may itself start a phase (a Skill call as the
                # first action), so the time before it can be the only part of
                # its phase.
                phases.setdefault(current, {'tally': empty_tally(), 'seconds': 0.0})['seconds'] += stamp - previous
            previous = stamp

    def minutes(value):
        return None if value is None else round(value, 2)

    result = dict(finish_tally(total))
    result.update({
        'token_definition': DEFINITION,
        'assistant_messages': total['messages'],
        'wall_minutes': minutes(wall),
        'active_minutes': minutes(active),
        'active_gap_minutes': gap_seconds / 60,
        'logs': len(paths),
        'by_phase': {name: dict(finish_tally(data['tally'], empty_is_zero=True), messages=data['tally']['messages'],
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
    })
    result.update(more_figures(messages, results, owners, per_file, extra, tool_ids, gap_seconds, total))
    result.update(counts)
    return result


def more_figures(messages, results, owners, per_file, extra, tool_ids, gap_seconds, total):
    """Per agent tokens, model calls, cost, tool calls with MCP, files read, concurrency, completeness."""
    agents, models = {}, {}
    for key, record in messages.items():
        name = agent_of(owners.get(key, ''), record)
        tally = agents.setdefault(name, {'tally': empty_tally(), 'stamps': []})
        add_usage(tally['tally'], record['usage'])
        model = record.get('model') or 'unknown'
        models[model] = models.get(model, 0) + 1
    stamps_of = {}
    for path, entries in per_file:
        for stamp, key in entries:
            if stamp is None:
                continue
            name = agent_of(path, messages[key]) if key in messages else agent_of(path, {})
            stamps_of.setdefault(name, []).append(stamp)
    by_agent = {}
    for name in sorted(set(agents) | set(stamps_of)):
        tally = agents.get(name, {'tally': empty_tally()})['tally']
        wall, active = merged_minutes(stamps_of.get(name, []), gap_seconds)
        entry = dict(finish_tally(tally, empty_is_zero=True))
        entry['excluding_cache_reads'] = (None if any(entry[k] is None for k in ('input', 'output', 'cache_creation'))
                                          else entry['input'] + entry['output'] + entry['cache_creation'])
        entry.update(model_calls=tally['messages'], wall_minutes=None if wall is None else round(wall / 60, 2),
                     active_minutes=None if active is None else round(active / 60, 2))
        by_agent[name] = entry
    spans = [(min(v), max(v)) for v in stamps_of.values() if v]

    calls = {}
    mcp = {}
    task_calls = 0
    read_files, read_bytes, read_calls = set(), 0, 0
    bash_files, bash_commands = set(), 0
    cwd = extra.get('cwd')
    for record in messages.values():
        for tool_id, name in record['tools']:
            calls[name] = calls.get(name, 0) + 1
            data = record['inputs'].get(tool_id) or {}
            size = results.get(tool_id)
            if name in SUBAGENT_TOOLS:
                task_calls += 1
            if name.startswith('mcp__'):
                _, _, rest = name.partition('mcp__')
                server, _, tool = rest.partition('__')
                group = mcp.setdefault(server, {'calls': 0, 'result_bytes': 0, 'results_missing': 0, 'tools': {}})
                group['calls'] += 1
                group['tools'][tool] = group['tools'].get(tool, 0) + 1
                if size is None:
                    group['results_missing'] += 1
                else:
                    group['result_bytes'] += size
            if name == 'Read':
                read_calls += 1
                shown = display_path(data.get('file_path'), cwd)
                if shown:
                    read_files.add(shown)
                read_bytes += size or 0
            elif name == 'Bash':
                found = [display_path(f if f.startswith('/') or not cwd else cwd.rstrip('/') + '/' + f, cwd)
                         for f in command_files(data.get('command'))]
                if found:
                    bash_commands += 1
                    bash_files.update(f for f in found if f)

    incomplete = ['the last line of %s is cut short' % Path(p).name for p in extra.get('cut_short', [])]
    subagents = sum(1 for name in by_agent if name.startswith('subagent:'))
    if task_calls > subagents:
        incomplete.append('%d subagent call(s) (Task/Agent tool) but %d subagent log(s): the missing subagents\' '
                          'tokens are not in these totals' % (task_calls, subagents))
    unknown = {}
    for kind in KINDS:
        if not total['seen'][kind]:
            unknown[kind] = 'no assistant message in these logs reports %s' % USAGE_FIELDS[kind]
    if 'cost_state' in extra:
        cost = {'usd': round(extra['cost_state'], 6), 'source': 'cost-state line (totalCostUSD, the highest seen)'}
    elif any(r.get('cost') is not None for r in messages.values()):
        cost = {'usd': round(sum(r['cost'] or 0.0 for r in messages.values()), 6),
                'source': 'costUSD of each assistant message, counted once per message id'}
        if any(r.get('cost') is None for r in messages.values()):
            cost = None
            unknown['cost'] = 'some assistant messages record costUSD and others do not'
    else:
        cost = None
    if cost is None:
        unknown.setdefault('cost', 'these logs record no cost; use the cost the harness reported for the run '
                                   '(claude -p total_cost_usd). Cost is never computed from tokens here')
    uncached = None if any(not total['seen'][k] for k in ('input', 'output', 'cache_creation')) else \
        sum(total['tokens'][k] for k in ('input', 'output', 'cache_creation'))
    combined = None if any(not total['seen'][k] for k in KINDS) else sum(total['tokens'].values())
    return {
        'combined_raw': combined,
        'excluding_cache_reads': uncached,
        'complete': not incomplete,
        'incomplete': incomplete,
        'unknown': unknown,
        'cost': cost,
        'model_calls': {'total': len(messages), 'by_model': dict(sorted(models.items())),
                        'note': 'one call per distinct assistant message id (streamed lines of one response '
                                'share it)'},
        'by_agent': by_agent,
        'by_agent_note': 'Each message counts for the agent whose log has it first. Per-agent minutes overlap when '
                         'agents ran at the same time: do not add them up; wall_minutes and active_minutes at the '
                         'top merge every log, so a moment counts once.',
        'max_parallel_logs': max_parallel(spans) if spans else 0,
        'tool_calls': {'total': sum(calls.values()), 'by_name': dict(sorted(calls.items())),
                       'subagent_calls': task_calls,
                       'mcp': {server: dict(data, tools=dict(sorted(data['tools'].items())))
                               for server, data in sorted(mcp.items())}},
        'files_read': {
            'read_tool': {'calls': read_calls, 'unique_files': len(read_files), 'result_bytes': read_bytes},
            'bash_detected': {'commands': bash_commands, 'unique_files': len(bash_files),
                              'label': 'heuristic: file operands of cat, head, tail, less, more, nl, bat and sed '
                                       'in Bash commands; other ways of reading are not detected'},
            'unique_files': len(read_files | bash_files),
            'files': sorted(read_files | bash_files)[:FILES_LISTED],
            'files_truncated': max(0, len(read_files | bash_files) - FILES_LISTED),
            'search_calls': {name: calls[name] for name in ('Grep', 'Glob') if name in calls},
        },
    }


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
        json.dump(unknown_report('no session log lines found'), sys.stdout, indent=2)
        sys.stdout.write('\n')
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
