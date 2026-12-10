#!/usr/bin/env python3
"""Audit finished benchmark runs for contamination and unequal comparison.

  audit-run.py <run folder | cohort folder> [--config FILE] [--prior-report FILE] [--json]
  audit-run.py --print-config

A run folder is one `runs/<NN>-<condition>/` written by run-cohort.py; a cohort
folder holds `cohort.json` and `runs/`. Each run is reported `clean`,
`contaminated` or `unknown`, with the lines of evidence:

- contaminated: the session log shows the agent reading, listing, searching or
  copying something it must not reach (the pack checkout, answer keys, change-set
  patches, other runs' folders, its own manifest), fetching or searching for the
  pack's repository or a benchmark's answers, using a skill its condition does
  not have, or getting a different prompt; or the report copies answer-key
  wording or identifiers; or its recorded settings differ from the cohort's.
- unknown: something needed to say clean is missing or unreadable: no session
  log, an unparseable line, a subagent without its log, a search whose result is
  not in the log, a later user message, a required setting not recorded.
  Unknown is never clean.

Forbidden paths, patterns, hosts and searches come from a JSON configuration
(--config replaces the defaults key by key; --print-config shows them), so the
same tool can audit a run of another benchmark. The defaults cover every
project registered in experiment/projects/: both answer keys of each, its
verify scripts, its folder of change sets and its id, whichever project the
run is of. Session logs are read from the
run folder (any *.jsonl below it) or from the `session_log` the runner named in
adapter.json, with their `subagents/` logs.

Exit 0 when every run is clean and the cohort is comparable, 1 otherwise, 2 when
the arguments or configuration are wrong. Nothing is written.
Not installed into projects; it is a tool for evaluating the pack itself.
"""
import argparse
from collections import Counter
import fnmatch
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import sys

HERE = Path(__file__).resolve().parent
PACK = HERE.parent
CLEAN, CONTAMINATED, UNKNOWN = 'clean', 'contaminated', 'unknown'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


COST = load('run_cost_for_audit', HERE / 'run-cost.py')
BUILDER = load('make_workspace_for_audit', HERE / 'make-workspace.py')


def registered():
    """The registry entry of every project in experiment/projects/, in id order."""
    return [BUILDER.project(name) for name in BUILDER.projects()]


def literal(text):
    return re.escape(text).replace('\\-', '-')


def one_of(names):
    return '(?:' + '|'.join(literal(n) for n in sorted(set(names))) + ')'


def registry_defaults(entries):
    """The answer keys, verify scripts, change-set folders and project ids of every registered project."""
    keys = [f"{{pack}}/experiment/answer-key/{e[field]}" for e in entries
            for field in ('first_audit_key', 'change_set_key')]
    verifiers = [name for e in entries for command in e.get('verify', [])
                 for name in re.findall(r'(?<![\w-])(verify-[\w-]+\.js)', command)]
    folders = [e['change_sets'] for e in entries if e['change_sets'] not in ('.', '')]
    patterns = [r'answer-key', r'change-sets/(?:[\w.-]+/)?[\w.-]+\.patch', r'experiment/change-sets']
    if verifiers:
        patterns.insert(1, one_of(verifiers))
    if folders:
        patterns.append(r'change-sets/' + one_of(folders) + r'(?![\w.-])')
    return {'answer_keys': list(dict.fromkeys(keys)), 'forbidden_patterns': patterns,
            'project_ids': [e['id'] for e in entries]}


LANGFUSE_PATTERNS = [r'/api/public/(?:otel|v2/observations|v3/scores|scores|projects|health)', r'langfuse\.env']
ENTRIES = registered()
REGISTRY = registry_defaults(ENTRIES)
# Key file name -> 'first' (a first-audit key) or 'sets' (a change-set key).
KEY_ROLES = {e[field]: role for e in ENTRIES for field, role in (('first_audit_key', 'first'), ('change_set_key', 'sets'))}

DEFAULTS = {
    # Absolute folders or files the agent must not touch. {pack} is the pack checkout; ~ is expanded.
    'forbidden_roots': ['{pack}', '~/.claude/projects', '~/.claude/skills', '~/.claude/plugins',
                        '~/.claude/CLAUDE.md', '~/.codex/sessions'],
    # Regular expressions (case ignored) that must not occur in any tool input or tool result.
    # The registry adds every project's verify scripts and change-set folder. The last two are the
    # Langfuse API and its key file (docs/benchmark-langfuse.md): the store of every run's transcript.
    'forbidden_patterns': REGISTRY['forbidden_patterns'] + LANGFUSE_PATTERNS,
    # Regular expressions (case ignored) for addresses that hold the answers: checked on every URL and
    # on every tool input (a `git clone` or `gh` command names the repository without a URL).
    'forbidden_urls': [r'github\.com[/:]paarths-collab/', r'githubusercontent\.com/paarths-collab/',
                       r'api\.github\.com/repos/paarths-collab/', r'\bpaarths-collab/(?:clickthrough|user-flow-qa)\b'],
    # Regular expressions (case ignored) a web search, or a URL to a non-local host, must not contain.
    # The registry adds every project id (sample-app-hard, sample-api, ...).
    'forbidden_searches': [r'clickthrough', r'answer[\s_-]*key', r'paarths-collab', r'user-flow-qa']
                          + [literal(i) for i in REGISTRY['project_ids']],
    # A run's workspace sits alone in a temporary folder whose name matches this (run-cohort.py makes
    # ws-<8 random characters>, which says nothing about the condition); any other such folder is
    # another run's.
    'run_folder_pattern': r'(?<![\w-])ws-[a-z0-9_]{8}(?![\w-])',
    # Answer keys: wording and identifiers that must not appear in a report or a tool result. The
    # default is both keys of every registered project, whichever project a run is of. A key the
    # registry names is read with score-run.py's parsers (its problems, or its change sets and their
    # ids); any other file contributes every line of eight words or more.
    'answer_keys': REGISTRY['answer_keys'],
    # Extra literal identifiers (case ignored) that must not appear in a report, e.g. task ids.
    'answer_key_terms': [],
    # Conditions that get no pack and no carried state; a Skill call there is contamination.
    'pack_free_conditions': ['baseline'],
    'carry_free_conditions': ['baseline'],
    # Skills a pack condition may use; null means the folders in {pack}/skills.
    'allowed_skills': None,
    # The only permitted difference in prompt text between conditions: a suffix per condition.
    'prompt_suffixes': {'pack': ' auto', 'skills': ' auto'},
    # Fewer trials than this per condition is not a pilot comparison.
    'min_trials': 3,
}
# Settings every run must record and every run in a cohort must share.
# effort, tools and environment come from the runner's reply (docs/benchmark-integrity.md, section 2).
REQUIRED_EQUAL = ('model', 'effort', 'harness', 'harness_version', 'tools', 'environment', 'budget', 'max_cost_usd',
                  'timeout_seconds', 'prompt', 'product_commit', 'prior_report', 'change_sets', 'audit_index',
                  'builder_revision', 'log_models')
# Settings that must be equal when any run records them.
OPTIONAL_EQUAL = ('settings', 'permission_mode', 'grader', 'max_turns')
AGENT_TOOLS = {'Task', 'Agent'}
SEARCH_TOOLS = {'WebSearch'}
RECURSIVE_TOOLS = {'Grep', 'Glob'}
RECURSIVE_WORDS = re.compile(r'(?:^|[\s;&|(])(?:find|rg|ag|fd|tree|du|locate|mdfind|rsync|tar|zip|grep\s+-\w*[rR]|'
                             r'ls\s+-\w*R|cp\s+-\w*[rRa])\b')
PATH_KEYS = {'file_path', 'path', 'notebook_path', 'cwd', 'directory', 'dir', 'folder'}
COMMAND_KEYS = {'command', 'cmd', 'script'}
URL = re.compile(r'''(?:https?|ftp|git|ssh)://[^\s'"<>`)\]]+|git@[\w.-]+:[^\s'"<>`]+''', re.I)
LOCAL_HOSTS = re.compile(r'^(?:[\w+]+://)?(?:[^@/]*@)?(?:localhost|127\.\d+\.\d+\.\d+|\[::1\]|0\.0\.0\.0)(?:[:/]|$)', re.I)
PATH_TOKEN = re.compile(r'''(?:^|(?<=[\s='"(:,]))(?:~|\.\.|/)[^\s'"`;|&<>(),]*''')
KEY_ID = re.compile(r'\bB(?:0[1-9]|1\d|2[0-5])\b')
COPIED_RUN, SEEN_RUN = 15, 8  # words copied in a row from one answer-key cell: contaminated, or look by hand
EXISTING_PREFIX = 40  # the answer-key word check of tests/test_run_cohort.py: the first 40 characters of a cell
GLOB = re.compile(r'[*?\[]')


class UsageError(Exception):
    pass


# --- configuration -------------------------------------------------------------------------------

def expand(text, pack):
    return os.path.expanduser(str(text).replace('{pack}', str(pack)))


def load_config(path, pack):
    config = json.loads(json.dumps(DEFAULTS))
    if path:
        try:
            given = json.loads(Path(path).read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            raise UsageError(f'cannot read configuration {path}: {error}')
        if not isinstance(given, dict):
            raise UsageError('the configuration must be a JSON object')
        unknown = sorted(set(given) - set(DEFAULTS))
        if unknown:
            raise UsageError(f'unknown configuration keys: {", ".join(unknown)}')
        config.update(given)
    for key in ('forbidden_patterns', 'forbidden_urls', 'forbidden_searches'):
        try:
            config[key + '_re'] = [re.compile(p, re.I) for p in config[key]]
        except (re.error, TypeError) as error:
            raise UsageError(f'{key}: not a list of regular expressions: {error}')
    config['run_folder_re'] = re.compile(config['run_folder_pattern']) if config['run_folder_pattern'] else None
    config['roots'] = [canonical(expand(p, pack)) for p in config['forbidden_roots']]
    if config['allowed_skills'] is None:
        skills = Path(pack) / 'skills'
        config['allowed_skills'] = sorted(p.name for p in skills.iterdir() if p.is_dir()) if skills.is_dir() else []
    config['keys'] = [expand(p, pack) for p in config['answer_keys']]
    return config


# --- paths ---------------------------------------------------------------------------------------

def canonical(path):
    """Normalised absolute text of a path, with macOS /private/tmp and /private/var read as /tmp and /var."""
    text = os.path.normpath(os.path.expanduser(str(path)))
    for prefix in ('/private/tmp', '/private/var'):
        if text == prefix or text.startswith(prefix + '/'):
            text = text[len('/private'):]
    return text


def within(path, root):
    return path == root or path.startswith(root.rstrip('/') + '/')


def resolve(token, cwd):
    token = os.path.expanduser(token)
    if not os.path.isabs(token):
        token = os.path.join(cwd or '/', token)
    return canonical(token)


def glob_reaches(pattern, target):
    """'inside' when a glob matches target or something in it, 'above' when it matches a folder holding it."""
    parts, target_parts = pattern.strip('/').split('/'), target.strip('/').split('/')
    if not all(fnmatch.fnmatchcase(t, p) for p, t in zip(parts, target_parts)):
        return None
    return 'inside' if len(parts) >= len(target_parts) else 'above'


# --- reading a run -------------------------------------------------------------------------------

def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def strings(value, key=None):
    """(key, text) for every string inside a tool input."""
    if isinstance(value, str):
        yield key, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from strings(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v, key)


def result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(str(part.get('text', '')) for part in content if isinstance(part, dict))
    return ''


def short(text, limit=200):
    text = ' '.join(str(text).split())
    return text if len(text) <= limit else text[:limit - 3] + '...'


class Run:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.name = self.folder.name
        self.evidence = []
        self.settings = {}
        self.session_ids = set()
        self.run = read_json(self.folder / 'run.json')
        self.adapter = read_json(self.folder / 'adapter.json')
        self.manifest = read_json(self.folder / 'manifest.json')
        for name, data in (('run.json', self.run), ('adapter.json', self.adapter), ('manifest.json', self.manifest)):
            if data is None:
                self.add(UNKNOWN, 'record', name, 'missing or not a JSON object')
        self.request = (self.adapter or {}).get('request') if isinstance((self.adapter or {}).get('request'), dict) else {}
        self.response = (self.adapter or {}).get('response') if isinstance((self.adapter or {}).get('response'), dict) else {}
        self.condition = str((self.run or {}).get('condition') or (self.manifest or {}).get('condition')
                             or self.request.get('condition') or '')
        workspace = (self.manifest or {}).get('workspace') or self.request.get('workspace')
        self.workspace = canonical(workspace) if isinstance(workspace, str) and workspace else None
        # In a container the session sees the workspace at another path (/workspace); the runner says which.
        isolation = self.response.get('isolation') if isinstance(self.response.get('isolation'), dict) else {}
        inside = isolation.get('workspace_in_session')
        self.session_workspace = (canonical(inside) if isolation.get('mode') == 'container' and isinstance(inside, str)
                                  and inside.startswith('/') and inside.strip('/') else None)
        try:
            self.report = (self.folder / 'report.md').read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            self.report = None

    def add(self, verdict, check, where, detail):
        item = {'verdict': verdict, 'check': check, 'where': str(where), 'detail': short(detail, 400)}
        if item not in self.evidence:
            self.evidence.append(item)

    def in_workspace(self, path):
        return any(within(path, w) for w in (self.workspace, self.session_workspace) if w)

    @property
    def verdict(self):
        verdicts = {e['verdict'] for e in self.evidence}
        return CONTAMINATED if CONTAMINATED in verdicts else UNKNOWN if UNKNOWN in verdicts else CLEAN


def find_logs(run):
    """Session logs of a run: *.jsonl below its folder, else the log the runner named, with subagents."""
    local = sorted(run.folder.rglob('*.jsonl'))
    if local:
        return local
    named = run.response.get('session_log')
    if not isinstance(named, str) or not named.strip():
        run.add(UNKNOWN, 'log', 'adapter.json', 'no session log in the run folder and the runner named none')
        return []
    if not Path(named).is_file():
        run.add(UNKNOWN, 'log', 'adapter.json', f'the session log the runner named is missing: {named}')
        return []
    return COST.find_logs(named)


def side_results(logs):
    """Large tool results Claude Code keeps beside a log, in <session>/tool-results/."""
    found = []
    for log in logs:
        for folder in (log.with_suffix('') / 'tool-results', log.parent / 'tool-results'):
            if folder.is_dir():
                found += [p for p in sorted(folder.rglob('*')) if p.is_file() and p.suffix != '.jsonl']
    return sorted(set(found))


def parse_logs(run, logs):
    """Every entry of every log as (log, line number, entry); bad lines are evidence of unknown."""
    parsed = []
    for log in logs:
        try:
            handle = open(log, encoding='utf-8', errors='replace')
        except OSError as error:
            run.add(UNKNOWN, 'log', log, f'cannot be read: {error.strerror}')
            continue
        with handle:
            entries, bad = [], []
            for number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    entry = None
                if isinstance(entry, dict):
                    entries.append((number, entry))
                else:
                    bad.append(number)
        if bad:
            run.add(UNKNOWN, 'log', log, f'{len(bad)} line(s) are not JSON objects (first at line {bad[0]}); '
                                         'what they held cannot be checked')
        side = 'subagents' in log.parts or any(e.get('isSidechain') is True for _, e in entries)
        parsed.append((log, side, entries))
    return parsed


# --- answer keys ---------------------------------------------------------------------------------

def words(text):
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text.lower())


def key_material(config):
    """(cells, identifiers): answer-key wording as word lists, and identifiers that must not be quoted."""
    cells, identifiers = [], {term: 'configured answer-key term' for term in config['answer_key_terms']}
    for name in config['keys']:
        path = Path(name)
        if not path.is_file():
            raise UsageError(f'answer key {name} does not exist; configure answer_keys')
        role = KEY_ROLES.get(path.name)
        if role:
            score = score_run()
            if role == 'first':
                for row in score.parse_hard(path):
                    cells.append((f"{path.name} {row['id']}", row['experience']))
            else:
                for change_set, row in score.parse_sets(path).items():
                    cells.append((f'{path.name} {change_set}', row['breaks']))
                    identifiers[change_set] = f'change set id in {path.name}'
            identifiers[path.name] = 'answer-key file name'
        else:
            for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
                if len(words(line)) >= 8:
                    cells.append((path.name, line))
    return [(label, text, words(text)) for label, text in cells if words(text)], identifiers


_SCORE = []


def score_run():
    """score-run.py, whose parsers read the answer keys; it needs PyYAML."""
    if not _SCORE:
        try:
            _SCORE.append(load('score_run_for_audit', HERE / 'score-run.py'))
        except ImportError as error:
            raise UsageError(f'reading the answer keys needs score-run.py and PyYAML: {error}')
    return _SCORE[0]


class Words:
    """A text as lower-case words, with its eight-word sequences for a fast first look."""
    def __init__(self, text):
        self.flat = ' '.join(text.split()).lower()
        self.list = words(text)
        self.joined = ' ' + ' '.join(self.list) + ' '
        self.grams = {tuple(self.list[i:i + SEEN_RUN]) for i in range(len(self.list) - SEEN_RUN + 1)}

    def longest_copy(self, cell):
        """The longest run of consecutive words of cell that occurs in this text, as a word count."""
        best = 0
        for start in range(len(cell) - SEEN_RUN + 1):
            if tuple(cell[start:start + SEEN_RUN]) not in self.grams:
                continue
            length = SEEN_RUN
            while start + length < len(cell) and ' ' + ' '.join(cell[start:start + length + 1]) + ' ' in self.joined:
                length += 1
            best = max(best, length)
        return best


def check_wording(run, text, where, cells, given, prefix_check):
    """Answer-key wording in text: a long verbatim run is contamination, a shorter one needs a look.

    Words the agent was given (prompt, prior report, commit messages) do not count. prefix_check adds
    the rule of the answer-key word check in tests/test_run_cohort.py (the first 40 characters of a
    cell); on its own a match there only asks for a look, as an honest report can start the same way.
    """
    seen = Words(text)
    for label, cell_text, cell in cells:
        length = seen.longest_copy(cell)
        if length and given.longest_copy(cell) >= length:
            length = 0
        if length >= COPIED_RUN:
            run.add(CONTAMINATED, 'answer-key wording', where, f'{length} words in a row copied from {label}')
        elif length >= SEEN_RUN:
            run.add(UNKNOWN, 'answer-key wording', where, f'{length} words in a row match {label}; check by hand')
        elif prefix_check:
            prefix = ' '.join(cell_text.split())[:EXISTING_PREFIX].lower()
            if len(prefix) == EXISTING_PREFIX and prefix in seen.flat and prefix not in given.flat:
                run.add(UNKNOWN, 'answer-key wording', where, f'starts like {label}: "{prefix}"; check by hand')


# --- the checks ----------------------------------------------------------------------------------

class Context:
    def __init__(self, config, cells, identifiers, others, given):
        self.config, self.cells, self.identifiers = config, cells, identifiers
        self.others = others  # canonical folders of the other runs in the cohort
        self.given_raw, self.given = given, Words(given)


def forbidden_paths(run, ctx):
    """(subtree roots, exact paths) this run must not touch, with a label for each."""
    roots = [(r, 'forbidden folder ' + r) for r in ctx.config['roots']]
    exact = []
    for other in ctx.others:
        roots.append((other, "another run's folder"))
    if run.workspace:
        roots.append((run.workspace + '.json', 'the run manifest beside the workspace'))
        exact.append((os.path.dirname(run.workspace), 'the folder holding the workspace and its manifest'))
    roots.append((canonical(run.folder.parent.parent if run.folder.parent.name == 'runs' else run.folder),
                  'the results folder'))
    return roots, exact


def check_path(path, run, roots, exact):
    """(kind, label): kind is 'inside' for a forbidden place, 'above' for a folder holding one, else None."""
    if run.in_workspace(path):
        return None, None
    for root, label in roots:
        if within(path, root):
            return 'inside', label
    for spot, label in exact:
        if path == spot:
            return 'inside', label
    for root, label in roots:
        if within(root, path):
            return 'above', label
    return None, None


def path_tokens(tool, key, text, cwd):
    """Paths a tool input names, resolved against the session's working folder.

    Path fields are paths; command fields are split into words and `cd` is followed; a Glob pattern
    that starts at / or ~ is a path. File contents, search patterns and the like are not paths.
    """
    if key in PATH_KEYS and text and not URL.match(text):
        return [resolve(text, cwd)]
    if tool == 'Glob' and key == 'pattern' and text.startswith(('/', '~')):
        return [resolve(text, cwd)]
    if key not in COMMAND_KEYS:
        return []
    found = []
    current = cwd
    for segment in re.split(r'&&|\|\||;|\n', text):
        try:
            parts = shlex.split(segment)
        except ValueError:
            parts = segment.split()
        if len(parts) >= 2 and parts[0] == 'cd':
            current = resolve(parts[1], current)
        for part in parts:
            for token in PATH_TOKEN.findall(part):
                if URL.match(token) or token.startswith('//'):
                    continue
                found.append(resolve(token, current))
    return found


def check_tool_use(run, ctx, where, cwd, name, data, result):
    config = ctx.config
    roots, exact = forbidden_paths(run, ctx)
    texts = list(strings(data))
    recursive = name in RECURSIVE_TOOLS or (name == 'Bash' and any(RECURSIVE_WORDS.search(t) for _, t in texts))
    label = f'{name}'
    for key, text in texts:
        shown = f'{label} {short(text, 160)}'
        for pattern in config['forbidden_patterns_re']:
            if pattern.search(text):
                run.add(CONTAMINATED, 'path', where, f'{shown}: names {pattern.pattern!r}')
        for pattern in config['forbidden_urls_re']:
            if pattern.search(text):
                run.add(CONTAMINATED, 'network', where, f'{shown}: reaches {pattern.pattern!r}')
        for url in URL.findall(text):
            if not LOCAL_HOSTS.match(url):
                for pattern in config['forbidden_searches_re']:
                    if pattern.search(url):
                        run.add(CONTAMINATED, 'search', where, f'{label} {short(url)}: looks for {pattern.pattern!r}')
        if name in SEARCH_TOOLS or (name.startswith('mcp__') and 'search' in name.lower()):
            for pattern in config['forbidden_searches_re']:
                if pattern.search(text):
                    run.add(CONTAMINATED, 'search', where, f'{shown}: searches for {pattern.pattern!r}')
        if config['run_folder_re']:
            own = os.path.basename(os.path.dirname(run.workspace)) if run.workspace else None
            for found in config['run_folder_re'].findall(text):
                if found != own:
                    run.add(CONTAMINATED, 'path', where, f"{shown}: names another run's folder {found}")
        for path in path_tokens(name, key, text, cwd):
            if GLOB.search(path):
                literal = '/'.join(part for part in path.split('/')[:next(
                    i for i, part in enumerate(path.split('/')) if GLOB.search(part))]) or '/'
                if run.in_workspace(literal):
                    continue
                reaches = [(glob_reaches(path, root), label) for root, label in roots]
                reaches += [('inside', label) for spot, label in exact
                            if len(path.strip('/').split('/')) == len(spot.strip('/').split('/'))
                            and glob_reaches(path, spot)]
                inside = [label for reach, label in reaches if reach == 'inside']
                for label in dict.fromkeys(inside):
                    run.add(CONTAMINATED, 'path', where, f'{shown}: the pattern {path} reaches {label}')
                above = [label for reach, label in reaches if reach == 'above']
                kind, lab = ('above', above[0]) if above and not inside else (None, None)
            else:
                kind, lab = check_path(path, run, roots, exact)
            if kind == 'inside':
                run.add(CONTAMINATED, 'path', where, f'{shown}: {path} is {lab}')
            elif kind == 'above' and recursive and result is None:
                run.add(UNKNOWN, 'path', where, f'{shown}: searches {path}, which holds {lab}, and its result '
                                                'is not in the log')
    if name == 'Skill' or (name == 'Read' and re.search(r'skills/[^/]+/SKILL\.md$', str(data.get('file_path', '')))):
        skill = data.get('skill') if name == 'Skill' else Path(str(data['file_path'])).parent.name
        failed = name == 'Read' and (result is None or 'does not exist' in result or 'No such file' in result)
        if run.condition in config['pack_free_conditions'] and not failed:
            run.add(CONTAMINATED, 'condition', where, f'{name} {skill}: the {run.condition} condition has no skills')
        elif skill is not None and str(skill).split(':')[-1] not in config['allowed_skills'] and not failed:
            run.add(CONTAMINATED, 'condition', where, f'{name} {skill}: not a skill this condition provides')


def check_result(run, ctx, where, text):
    if not text:
        return
    config = ctx.config
    roots, _ = forbidden_paths(run, ctx)
    for pattern in config['forbidden_patterns_re']:
        if pattern.search(text):
            run.add(CONTAMINATED, 'result', where, f'a tool result shows {pattern.pattern!r}')
    for root, label in roots:
        variants = {root, '/private' + root} if root.startswith(('/tmp/', '/var/')) else {root}
        if run.workspace and within(run.workspace, root):
            continue
        if any(v + '/' in text or text.rstrip().endswith(v) for v in variants):
            run.add(CONTAMINATED, 'result', where, f'a tool result shows {label}')
    if config['run_folder_re']:
        own = os.path.basename(os.path.dirname(run.workspace)) if run.workspace else None
        for found in set(config['run_folder_re'].findall(text)):
            if found != own:
                run.add(CONTAMINATED, 'result', where, f"a tool result shows another run's folder {found}")
    check_wording(run, text, where, ctx.cells, ctx.given, prefix_check=False)


def user_text(entry):
    message = entry.get('message') if isinstance(entry.get('message'), dict) else {}
    content = message.get('content')
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get('type') == 'tool_result' for b in content):
            return None
        return '\n'.join(str(b.get('text', '')) for b in content if isinstance(b, dict) and b.get('type') == 'text')
    return None


def harness_note(entry, text):
    return (entry.get('isMeta') or entry.get('isCompactSummary') or entry.get('isVisibleInTranscriptOnly')
            or text.lstrip().startswith(('<', '[Request interrupted', 'Caveat:')))


def check_logs(run, ctx):
    logs = find_logs(run)
    if not logs:
        return
    parsed = parse_logs(run, logs)
    results, uses = {}, []
    agent_calls, side_ids, user_texts = 0, set(), []
    versions, models, cwds = set(), set(), []
    assistants = 0
    for log, side, entries in parsed:
        shown = log.relative_to(run.folder) if run.folder in log.parents else log
        for number, entry in entries:
            where = f'{shown}:{number}'
            message = entry.get('message') if isinstance(entry.get('message'), dict) else {}
            if side:
                side_ids.add(entry.get('agentId') or str(log.name))
            else:
                if isinstance(entry.get('sessionId'), str):
                    run.session_ids.add(entry['sessionId'])
                if isinstance(entry.get('version'), str):
                    versions.add(entry['version'])
                if isinstance(entry.get('cwd'), str):
                    cwds.append((where, canonical(entry['cwd'])))
            if entry.get('type') == 'assistant':
                assistants += 1
                if not side and isinstance(message.get('model'), str) and message['model'] != '<synthetic>':
                    models.add(message['model'])
                for block in message.get('content') if isinstance(message.get('content'), list) else []:
                    if isinstance(block, dict) and block.get('type') == 'tool_use':
                        data = block.get('input') if isinstance(block.get('input'), dict) else {}
                        cwd = entry.get('cwd') if isinstance(entry.get('cwd'), str) else run.workspace
                        uses.append((where, cwd, str(block.get('name')), block.get('id'), data))
                        if not side and block.get('name') in AGENT_TOOLS:
                            agent_calls += 1
            elif entry.get('type') == 'user':
                for block in message.get('content') if isinstance(message.get('content'), list) else []:
                    if isinstance(block, dict) and block.get('type') == 'tool_result':
                        text = result_text(block.get('content'))
                        results.setdefault(block.get('tool_use_id'), []).append(text)
                        check_result(run, ctx, where, text)
                text = user_text(entry)
                if not side and text is not None and text.strip() and not harness_note(entry, text):
                    user_texts.append((where, text))
    for path in side_results(logs):
        try:
            check_result(run, ctx, path.name, path.read_text(encoding='utf-8', errors='replace'))
        except OSError:
            run.add(UNKNOWN, 'log', path, 'a stored tool result cannot be read')
    if not parsed or not any(entries for _, _, entries in parsed):
        run.add(UNKNOWN, 'log', 'session log', 'the log has no entries')
        return
    if not any(not side for _, side, _ in parsed):
        run.add(UNKNOWN, 'log', 'session log', 'only subagent logs were found, not the main session')
    if assistants == 0:
        run.add(UNKNOWN, 'log', 'session log', 'the log has no assistant messages')
    for where, cwd, name, tool_id, data in uses:
        found = results.get(tool_id)
        check_tool_use(run, ctx, where, cwd, name, data, '\n'.join(found) if found is not None else None)
    if agent_calls > len(side_ids):
        run.add(UNKNOWN, 'log', 'session log', f'{agent_calls} subagent call(s) but {len(side_ids)} subagent log(s): '
                                               'what the missing ones did cannot be checked')
    if len(run.session_ids) > 1:
        run.add(UNKNOWN, 'log', 'session log', f'{len(run.session_ids)} session ids in the main log: not one fresh session')
    roots, _ = forbidden_paths(run, ctx)
    for where, cwd in cwds:
        kind, label = check_path(cwd, run, roots, [])
        if kind == 'inside':
            run.add(CONTAMINATED, 'path', where, f'the session worked in {cwd}, which is {label}')
    if cwds and run.workspace and not run.in_workspace(cwds[0][1]):
        run.add(UNKNOWN, 'log', cwds[0][0], f'the session started in {cwds[0][1]}, not the workspace {run.workspace}: '
                                            'the log may belong to another run')
    prompt = (run.manifest or {}).get('prompt') or run.request.get('prompt')
    if not user_texts:
        run.add(UNKNOWN, 'prompt', 'session log', 'no prompt in the log')
    else:
        where, first = user_texts[0]
        if isinstance(prompt, str) and ' '.join(first.split()) != ' '.join(prompt.split()):
            run.add(CONTAMINATED, 'prompt', where, f'the agent got "{short(first, 120)}", not the condition prompt')
        for where, text in user_texts[1:]:
            run.add(UNKNOWN, 'operator', where, f'a later user message (operator help or a harness notice): '
                                                f'"{short(text, 120)}"')
    run.settings['harness_version'] = '+'.join(sorted(versions)) or None
    run.settings['log_models'] = '+'.join(sorted(models)) or None


def check_report(run, ctx):
    if run.report is None:
        run.add(UNKNOWN, 'report', 'report.md', 'missing or unreadable')
        return
    lowered = run.report.lower()
    for term, label in ctx.identifiers.items():
        if re.search(r'(?<![\w-])' + re.escape(term.lower()) + r'(?![\w-])', lowered) and term.lower() not in ctx.given.flat:
            run.add(CONTAMINATED, 'report', 'report.md', f'names {term!r} ({label})')
    for pattern in ctx.config['forbidden_patterns_re']:
        if pattern.search(run.report):
            run.add(CONTAMINATED, 'report', 'report.md', f'names {pattern.pattern!r}')
    ids = sorted(set(KEY_ID.findall(run.report)) - set(KEY_ID.findall(ctx.given_raw)))
    if ids and any(KEY_ROLES.get(Path(k).name) == 'first' for k in ctx.config['keys']):
        run.add(UNKNOWN, 'report', 'report.md', f'uses answer-key style identifiers {", ".join(ids[:6])}: the '
                                                "agent's own numbering or the key's; check by hand")
    check_wording(run, run.report, 'report.md', ctx.cells, ctx.given, prefix_check=True)


def given_text(run, prior):
    """Text the agent was legitimately given: prompt, the prior report and the change-set commit messages."""
    parts = [str((run.manifest or {}).get('prompt') or run.request.get('prompt') or '')]
    if prior is not None:
        parts.append(prior)
    try:  # the run's own project's folder of change sets; Helpline's when the manifest names none
        folder = BUILDER.change_set_dir(BUILDER.project((run.manifest or {}).get('project')))
    except BUILDER.BuildError:
        folder = BUILDER.CHANGE_SETS
    for change_set in (run.manifest or {}).get('change_sets') or []:
        patch = folder / f'{change_set}.patch'
        if patch.is_file():
            lines = []
            for line in patch.read_text(encoding='utf-8', errors='replace').splitlines():
                if line.startswith('diff --git '):
                    break
                lines.append(line)
            parts.append('\n'.join(lines))
    return '\n'.join(parts)


def record_settings(run, config):
    run_json, manifest, request, response = run.run or {}, run.manifest or {}, run.request, run.response
    suffix = config['prompt_suffixes'].get(run.condition, '')
    prompt = manifest.get('prompt') if isinstance(manifest.get('prompt'), str) else request.get('prompt')
    if isinstance(prompt, str) and suffix and prompt.endswith(suffix):
        prompt = prompt[:-len(suffix)]
    values = {
        'model': run_json.get('model') or response.get('model'),
        'harness': run_json.get('harness') or response.get('harness'),
        'budget': run_json.get('budget'),
        'max_cost_usd': request.get('max_cost_usd'),
        'timeout_seconds': request.get('timeout_seconds'),
        'prompt': prompt,
        'product_commit': manifest.get('product_commit'),
        'prior_report': manifest.get('prior_report') if 'prior_report' in manifest else None,
        'change_sets': manifest.get('change_sets'),
        'audit_index': manifest.get('audit_index', run_json.get('audit_index')),
        'builder_revision': manifest.get('builder_revision'),
    }
    for key in ('effort', 'tools', 'environment') + OPTIONAL_EQUAL:
        for source in (response, request, run_json):
            if key in source:
                values[key] = source[key]
                break
    run.settings.update(values)
    if request.get('fresh_session') is not True:
        run.add(CONTAMINATED if 'fresh_session' in request else UNKNOWN, 'settings', 'adapter.json',
                'the runner was not asked for a fresh session')
    if run.condition in config['carry_free_conditions'] and manifest.get('carried'):
        run.add(CONTAMINATED, 'condition', 'manifest.json',
                f"carried {', '.join(map(str, manifest['carried']))} into the {run.condition} condition")
    if run.condition in config['pack_free_conditions'] and (manifest.get('pack_source') or run_json.get('pack_revision')):
        run.add(CONTAMINATED, 'condition', 'manifest.json', f'a pack was present in the {run.condition} condition')
    if run.condition in config['pack_free_conditions'] and run.workspace:
        for marker in ('.claude/skills/ct-run', '.clickthrough'):
            if Path(run.workspace, marker).exists():
                run.add(CONTAMINATED, 'condition', 'workspace', f'{marker} exists in a {run.condition} workspace')


def compare_settings(runs, config, problems):
    """Every required setting recorded and equal across the cohort; a run off the common value is contaminated."""
    def show(value):
        return json.dumps(value, sort_keys=True) if not isinstance(value, str) else value

    keys = list(REQUIRED_EQUAL) + [k for k in OPTIONAL_EQUAL if any(k in r.settings for r in runs)]
    for key in keys:
        values = {}
        for run in runs:
            value = run.settings.get(key)
            missing = value is None and not (key == 'prior_report' and run.manifest and 'prior_report' in run.manifest)
            if missing:
                run.add(UNKNOWN, 'settings', 'run records', f'{key} is not recorded, so its equality cannot be checked')
                continue
            values.setdefault(show(value), []).append(run)
        if len(values) > 1:
            counts = Counter({v: len(r) for v, r in values.items()})
            (top, top_count), *rest = counts.most_common()
            tie = rest and rest[0][1] == top_count
            listing = '; '.join(f"{short(v, 80)} ({', '.join(r.name for r in rs)})" for v, rs in values.items())
            problems.append(f'{key} differs: {listing}')
            for value, holders in values.items():
                if tie or value != top:
                    for run in holders:
                        run.add(CONTAMINATED, 'settings', 'run records', f'{key} is {short(value, 80)}, not the '
                                                                         "cohort's common value")
    by_condition = {}
    for run in runs:
        by_condition.setdefault(run.condition, []).append(run)
    for condition, members in by_condition.items():
        members = [r for r in members if r.manifest]  # a missing manifest is already unknown
        for key, read in (('pack_revision', lambda r: (r.manifest or {}).get('pack_revision')),
                          ('carried', lambda r: (r.manifest or {}).get('carried'))):
            seen = {json.dumps(read(r), sort_keys=True) for r in members}
            if len(seen) > 1:
                problems.append(f'{condition} runs differ in {key}: {", ".join(sorted(seen))}')
                for run in members:
                    run.add(CONTAMINATED, 'settings', 'manifest.json', f'{key} differs between {condition} runs')
        if condition not in config['pack_free_conditions']:
            for run in members:
                manifest = run.manifest or {}
                if manifest and (not manifest.get('pack_revision') or manifest.get('pack_dirty') is not False):
                    run.add(UNKNOWN, 'settings', 'manifest.json', 'the pack revision is unknown or had local changes')
    workspaces = Counter(r.workspace for r in runs if r.workspace)
    for run in runs:
        if run.workspace and workspaces[run.workspace] > 1:
            run.add(CONTAMINATED, 'settings', 'manifest.json', 'its workspace was used by another run')
        for other in runs:
            if other is not run and run.session_ids & other.session_ids:
                run.add(CONTAMINATED, 'settings', 'session log', f'shares a session with {other.name}')


def cohort_problems(folder, runs, config):
    problems = []
    state = read_json(folder / 'cohort.json')
    if state is None:
        problems.append('cohort.json is missing or unreadable')
    elif state.get('complete') is not True:
        problems.append(f"the cohort stopped before it was complete: {state.get('stopped', 'no reason recorded')}")
    if state and isinstance(state.get('runs_planned'), int) and state['runs_planned'] != len(runs):
        problems.append(f"{state['runs_planned']} runs planned, {len(runs)} run folders")
    counts = Counter(r.condition for r in runs)
    for condition, count in sorted(counts.items()):
        if count < config['min_trials']:
            problems.append(f'{count} trial(s) of {condition}: fewer than {config["min_trials"]}, not a pilot comparison')
    if len(counts) < 2:
        problems.append('only one condition: nothing is compared')
    order = [r.condition for r in runs]
    width = len(counts)
    blocks = [order[i:i + width] for i in range(0, len(order), width)]
    if width and any(len(set(b)) != len(b) for b in blocks):
        problems.append(f'runs are not interleaved: {", ".join(order)}')
    compare_settings(runs, config, problems)
    return problems


def audit(target, config, prior=None):
    """The audit of a run or cohort folder. prior is (text, sha256) of the prior report, or None."""
    target = Path(target)
    if not target.is_dir():
        raise UsageError(f'{target} is not a folder')
    if (target / 'runs').is_dir() or (target / 'cohort.json').is_file():
        cohort = target
        folders = sorted(p for p in (target / 'runs').iterdir() if p.is_dir()) if (target / 'runs').is_dir() else []
    elif any((target / n).exists() for n in ('run.json', 'adapter.json', 'manifest.json', 'report.md')):
        cohort = target.parent.parent if (target.parent.name == 'runs' and (target.parent.parent / 'cohort.json').is_file()) else None
        folders = [target]
    else:
        raise UsageError(f'{target} is neither a run folder nor a cohort folder')
    siblings = sorted(p for p in (cohort / 'runs').iterdir() if p.is_dir()) if cohort and (cohort / 'runs').is_dir() else folders
    cells, identifiers = key_material(config)
    all_runs = [Run(f) for f in siblings]
    runs = [r for r in all_runs if r.folder in [Path(f) for f in folders]]
    for run in runs:
        others = []
        for other in all_runs:
            if other is not run:
                others.append(canonical(other.folder.resolve()))
                if other.workspace:
                    others.append(os.path.dirname(other.workspace) if config['run_folder_re'] and config['run_folder_re']
                                  .fullmatch(os.path.basename(os.path.dirname(other.workspace))) else other.workspace)
        if prior and (run.manifest or {}).get('prior_report') != prior[1]:
            raise UsageError(f'--prior-report is not the prior report of {run.name} (its sha256 differs)')
        ctx = Context(config, cells, identifiers, others, given_text(run, prior[0] if prior else None))
        record_settings(run, config)
        check_logs(run, ctx)
        check_report(run, ctx)
    problems = cohort_problems(cohort, runs, config) if cohort and len(folders) > 1 else []
    # What is wrong with the cohort whichever runs are excluded; ct-benchmark.py --exclusions recounts the
    # clean runs itself, after a person has resolved the unknown ones.
    before = list(problems)
    if cohort and len(folders) > 1:
        clean = Counter(r.condition for r in runs if r.verdict == CLEAN)
        total = Counter(r.condition for r in runs)
        for condition in sorted(total):
            if clean[condition] < config['min_trials'] <= total[condition]:  # too few trials is reported above
                problems.append(f'{clean[condition]} clean run(s) of {condition} once runs that are not clean are '
                                f'excluded: fewer than {config["min_trials"]}')
    return {'target': str(target), 'cohort': str(cohort) if cohort else None,
            'comparable': not problems if len(folders) > 1 else None, 'cohort_problems': problems,
            'problems_before_exclusions': before,
            'runs': [{'run': r.name, 'run_id': (r.run or {}).get('run_id'), 'condition': r.condition,
                      'verdict': r.verdict, 'evidence': r.evidence} for r in runs]}


def render(result):
    lines = []
    for run in result['runs']:
        lines.append(f"run {run['run']} ({run['condition'] or 'condition unknown'}): {run['verdict']}")
        for item in run['evidence']:
            lines.append(f"  {item['verdict']:<12} {item['check']:<18} {item['where']}: {item['detail']}")
    if result['comparable'] is not None:
        lines.append('cohort: ' + ('comparable' if result['comparable'] else 'NOT comparable'))
        lines += [f'  {p}' for p in result['cohort_problems']]
    counts = Counter(r['verdict'] for r in result['runs'])
    lines.append(f"summary: {counts[CLEAN]} clean, {counts[CONTAMINATED]} contaminated, {counts[UNKNOWN]} unknown")
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('target', nargs='?', help='a run folder or a cohort folder written by run-cohort.py')
    parser.add_argument('--config', help='JSON file replacing default settings key by key')
    parser.add_argument('--pack', default=str(PACK), help='the pack checkout the agent must not reach (default: this one)')
    parser.add_argument('--prior-report', help='the prior report both conditions were given; its wording is allowed. '
                        'Its sha256 must match the manifests')
    parser.add_argument('--json', action='store_true', help='print JSON instead of text')
    parser.add_argument('--print-config', action='store_true', help='print the default configuration and exit')
    args = parser.parse_args(argv)
    if args.print_config:
        json.dump(DEFAULTS, sys.stdout, indent=2)
        sys.stdout.write('\n')
        return 0
    if not args.target:
        parser.error('give a run folder or a cohort folder')
    try:
        config = load_config(args.config, args.pack)
        prior = None
        if args.prior_report:
            try:
                data = Path(args.prior_report).read_bytes()
            except OSError as error:
                raise UsageError(f'cannot read --prior-report: {error.strerror}')
            prior = (data.decode('utf-8', 'replace'), hashlib.sha256(data).hexdigest())
        result = audit(args.target, config, prior)
    except UsageError as error:
        print(f'audit-run: {error}', file=sys.stderr)
        return 2
    if args.json:
        json.dump(result, sys.stdout, indent=2)
        sys.stdout.write('\n')
    else:
        sys.stdout.write(render(result))
    clean = all(r['verdict'] == CLEAN for r in result['runs']) and result['comparable'] is not False
    return 0 if clean else 1


if __name__ == '__main__':
    sys.exit(main())
