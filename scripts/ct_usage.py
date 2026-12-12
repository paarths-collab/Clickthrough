"""Count tokens and time from Claude Code session logs (JSON lines), for ct-budget.py.

The counting rules are the ones experiment/run-cost.py uses, so both give the same
totals for the same files: each assistant message counts once per `message.id`,
its usage merged by maximum across streamed lines and across logs. Nothing is
estimated: a token kind no log reports is None. These are plain token counts
from the harness log. They are not plan usage, remaining allowance or money.

`Meter` reads the same logs incrementally: per file it keeps the byte offset of
the last complete line, so a long transcript is not read again on every call.
"""
from datetime import datetime
import json
import os
from pathlib import Path

KINDS = ('input', 'output', 'cache_creation', 'cache_read')
UNCACHED = ('input', 'output', 'cache_creation')
USAGE_FIELDS = {'input': 'input_tokens', 'output': 'output_tokens',
                'cache_creation': 'cache_creation_input_tokens', 'cache_read': 'cache_read_input_tokens'}
DEFINITION = ('tokens = message.usage of each assistant message, counted once per message.id. '
              'input = input_tokens (not read from cache), output = output_tokens, '
              'cache_creation = cache_creation_input_tokens, cache_read = cache_read_input_tokens. '
              'total = input + output + cache_creation + cache_read: a plain count with no weighting by price. '
              'Cache reads are cheap per token and usually the largest part, so compare kinds as well as the total.')
COUNTS = {
    'total': 'total = input + output + cache_creation + cache_read (cache reads usually dominate)',
    'uncached': 'uncached = input + output + cache_creation (cache reads left out)',
}


def find_logs(target):
    """A session file and its `<session>/subagents/*.jsonl`, or every `*.jsonl` below a folder."""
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


def read_line(line, where, messages, stamps, counts):
    """Fold one log line into `messages` ({key: {'usage': {kind: n}, 'first': stamp}}) and `stamps`."""
    if not line.strip():
        return
    counts['lines'] += 1
    try:
        entry = json.loads(line)
    except ValueError:
        entry = None
    if not isinstance(entry, dict):
        counts['skipped_lines'] += 1
        return
    stamp = parse_time(entry.get('timestamp')) if isinstance(entry.get('timestamp'), str) else None
    if stamp is not None:
        stamps.append(stamp)
    message = entry.get('message') if isinstance(entry.get('message'), dict) else {}
    if entry.get('type') != 'assistant' or not message:
        return
    key = message.get('id')
    if not isinstance(key, str):
        key = where
    record = messages.setdefault(key, {'usage': {}, 'first': stamp})
    if record['first'] is None or (stamp is not None and stamp < record['first']):
        record['first'] = stamp
    usage = message.get('usage') if isinstance(message.get('usage'), dict) else {}
    for kind, field in USAGE_FIELDS.items():
        value = usage.get(field)
        if isinstance(value, int) and not isinstance(value, bool):
            record['usage'][kind] = max(record['usage'].get(kind, 0), value)


def tally(messages, since=None):
    """Token kinds (None when no message reports one), total and uncached, for messages at or after `since`.

    A kind counts as reported when any message in the logs reports it, also one before `since`, so a cap set
    a moment ago reads 0 rather than unknown. A message with no timestamp is counted (it errs towards more)."""
    seen = {kind: any(kind in m['usage'] for m in messages.values()) for kind in KINDS}
    sums = dict.fromkeys(KINDS, 0)
    counted = 0
    for record in messages.values():
        if since is not None and record['first'] is not None and record['first'] < since:
            continue
        counted += 1
        for kind, value in record['usage'].items():
            sums[kind] += value
    out = {kind: sums[kind] if seen[kind] else None for kind in KINDS}
    out['total'] = sum(out[k] for k in KINDS) if all(out[k] is not None for k in KINDS) else None
    out['uncached'] = sum(out[k] for k in UNCACHED) if all(out[k] is not None for k in UNCACHED) else None
    out['assistant_messages'] = counted
    return out


def minutes(stamps, gap_seconds, since=None):
    """(wall, active) minutes between log timestamps at or after `since`; active leaves out gaps over `gap_seconds`."""
    stamps = sorted(s for s in stamps if since is None or s >= since)
    if not stamps:
        return None, None
    wall = (stamps[-1] - stamps[0]) / 60
    active = sum(b - a for a, b in zip(stamps, stamps[1:]) if b - a <= gap_seconds) / 60
    return round(wall, 2), round(active, 2)


def analyse(paths, gap_seconds=300, since=None):
    """Totals over the logs, or None when they hold no line at all."""
    counts = {'lines': 0, 'skipped_lines': 0}
    messages, stamps = {}, []
    for path in paths:
        with open(path, encoding='utf-8', errors='replace') as handle:
            for number, line in enumerate(handle, 1):
                read_line(line, '%s:%d' % (path, number), messages, stamps, counts)
    if counts['lines'] == 0:
        return None
    result = tally(messages, since)
    result['wall_minutes'], result['active_minutes'] = minutes(stamps, gap_seconds, since)
    result.update(counts, logs=len(paths), token_definition=DEFINITION)
    return result


class Meter:
    """Incremental totals over logs that grow. `state` is a plain dict, saved by the caller as JSON."""

    def __init__(self, state=None):
        state = state if isinstance(state, dict) else {}
        self.files = state.get('files') if isinstance(state.get('files'), dict) else {}
        self.messages = {}
        for key, value in (state.get('messages') or {}).items():
            if isinstance(value, list) and len(value) == 5:
                usage = {kind: n for kind, n in zip(KINDS, value[:4]) if isinstance(n, int)}
                self.messages[key] = {'usage': usage, 'first': value[4]}
        self.counts = {'lines': int(state.get('lines') or 0), 'skipped_lines': int(state.get('skipped_lines') or 0)}

    def update(self, paths):
        for path in paths:
            name = str(path)
            try:
                info = os.stat(path)
            except OSError:
                continue
            known = self.files.get(name) or {}
            offset = known.get('offset', 0)
            ident = '%d:%d' % (info.st_dev, info.st_ino)
            if known.get('id') != ident or info.st_size < offset:
                offset = 0  # replaced or cut short: read again; counting by message id keeps it at most once
            if info.st_size == offset:
                self.files[name] = {'offset': offset, 'id': ident}
                continue
            with open(path, 'rb') as handle:
                handle.seek(offset)
                data = handle.read()
            end = data.rfind(b'\n')
            if end < 0:
                self.files[name] = {'offset': offset, 'id': ident}
                continue  # only a line still being written
            stamps = []
            position = offset
            for raw in data[:end + 1].splitlines(keepends=True):
                read_line(raw.decode('utf-8', errors='replace'), '%s@%d' % (name, position), self.messages,
                          stamps, self.counts)
                position += len(raw)
            self.files[name] = {'offset': offset + end + 1, 'id': ident}

    def totals(self, since=None):
        return tally(self.messages, since) if self.counts['lines'] else None

    def state(self):
        return {'files': self.files, 'lines': self.counts['lines'], 'skipped_lines': self.counts['skipped_lines'],
                'messages': {key: [m['usage'].get(kind) for kind in KINDS] + [m['first']]
                             for key, m in self.messages.items()}}
