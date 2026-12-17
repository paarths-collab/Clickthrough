#!/usr/bin/env python3
"""Flag changes to reviewed test/policy paths relative to a trusted Git revision.

Exit codes: 0 = every checked path matches the base, 1 = a protected path
changed (independent review needed), 2 = the check could not be done (usage
error, bad base, git failure, or a path that exists nowhere).

Paths are literal and relative to the repository root, whatever the current
directory is. No pathspec magic or globs. In an installed project (a
`.clickthrough/` directory at the root, in the working tree or at the base
revision) these are protected by default:
.clickthrough/approvals.yaml, .clickthrough/flows.yaml (the flow list: a flow
deleted there is never run), .clickthrough/bugs.yaml (a bug marked fixed or
removed there is no longer open), .clickthrough/bin, .clickthrough/baselines
(the approved screenshots ct-visual.py compares with), clickthrough-tests,
userflow-tests (legacy), clickthrough.json (the quick-check journeys and their
assertions) and .github/workflows. A team that adds a flow or a journey is
flagged for review too: the guard does not guess which changes weaken a check.

.clickthrough/flows.yaml is also where runs record their results, so it is
compared by content, not by bytes. A change that only sets what a run writes
(`ct.py run --update`, `ct.py record --update`, `ct-repeat.py --record`) is not
flagged: for an existing flow, its `last_run` and `finding`, and its `status`
when the new status is `pass` or `fail`. Comments, layout and key order are not
compared either. Values are compared by type as well as content, as
Clickthrough reads them: `true` and `1`, `0` and `false`, or `2` and `2.0` are
different values, and so are a list and a `!!pairs` or `!!omap` entry, so
turning a probe's expected `true` into `1` is flagged. Anything else is a
protected change: a flow added, removed or reordered, any other flow field
(steps, expectations, priority, target, test file, failure class...), a status set to anything but pass or fail, and every
change outside `flows` (surfaces and areas marked excluded, targets, run
commands, the inventory review). A flows.yaml that does not parse as a mapping
with a `flows` list on either side, one whose base content cannot be read, or
any change when PyYAML is not installed, is listed as a change too. A
flows.yaml the guard cannot read through (a value that contains itself through
a YAML alias, aliases that expand to more than a million values, or nesting too
deep to parse) is exit 2, with the reason.

The history ledger, .clickthrough/history.jsonl, is protected as append-only:
it is the only record of a failure whose run was pruned or deleted. Lines added
at its end are not flagged; a deleted ledger, or a line removed or altered, is.
A ledger that did not exist at the base but is added (tracked, or untracked and
not ignored) is flagged too: every line in it is new, and a fabricated ledger
can claim facts no receipt ever showed. The base ledger is compared in the form
a checkout writes it (`git cat-file --filters`: eol conversion, smudge and LFS
filters applied), so an unchanged ledger under `eol=crlf` is not a change.

`--path` adds to the defaults and `--only` uses just the given paths (no
ledger rule, and flows.yaml is compared byte for byte).

A new file under a protected path counts as a change even before it is tracked
by Git: it is listed with `??`. Files that Git ignores are not listed.

Whether a path existed at the base is read from the base tree, so a blobless
clone that cannot fetch old file content still reports a deleted file; a diff
that cannot be computed is exit 2. A protected path that is, or lies inside, a
submodule cannot be compared from the superproject: that is exit 2 as well.
"""
import argparse
import hashlib
import os
import posixpath
import subprocess
import sys

CHANGED, UNVERIFIED = 1, 2
DEFAULT_PATHS = ('.clickthrough/approvals.yaml', '.clickthrough/flows.yaml', '.clickthrough/bugs.yaml', '.clickthrough/bin',
                 '.clickthrough/baselines', 'clickthrough-tests', 'userflow-tests', 'clickthrough.json', '.github/workflows')
LEDGER = '.clickthrough/history.jsonl'
FLOWS = '.clickthrough/flows.yaml'
# What a run writes into one flow (ct_core.result_fields): status, last_run and, for a failure, finding.
RUN_FIELDS = ('status', 'last_run', 'finding')
RUN_STATUSES = ('pass', 'fail')


class Unverified(Exception):
    pass


def git(top, *args, check=True):
    try:
        result = subprocess.run(['git', '--literal-pathspecs', *args], cwd=top, text=True, capture_output=True)
    except OSError as exc:
        raise Unverified('cannot run git: %s' % exc)
    if check and result.returncode != 0:
        raise Unverified('git %s failed: %s' % (args[0], result.stderr.strip() or 'exit %d' % result.returncode))
    return result


def clean_path(raw):
    if not raw or raw.startswith((':', '/', '-')) or '\0' in raw or '..' in raw.split('/'):
        raise Unverified('protected path %r must be a literal repository-relative path (no pathspec magic, no leading "/" or "-", no "..")' % raw)
    path = posixpath.normpath(raw)
    if path == '.':
        raise Unverified('protected path %r names the whole repository; name specific paths' % raw)
    return path


def in_base_tree(top, base, path):
    """Whether `path` is in the base revision's tree. Read from the tree, not the object
    store: a blobless clone has every tree entry but may be unable to fetch the content."""
    return bool(git(top, 'ls-tree', base, '--', path).stdout.strip())


def submodule_holding(top, base, path):
    """The prefix of `path` (itself included) that is a submodule at the base or in the index, or None.

    git compares a submodule only by the commit it points to, never by the files inside it,
    so a protected path at or under one cannot be compared here."""
    parts = path.split('/')
    for end in range(1, len(parts) + 1):
        prefix = '/'.join(parts[:end])
        for line in (git(top, 'ls-tree', base, '--', prefix).stdout.splitlines()
                     + git(top, 'ls-files', '--stage', '--', prefix).stdout.splitlines()):
            mode, _, rest = line.partition(' ')
            if mode == '160000' and rest.split('\t', 1)[-1] == prefix:
                return prefix
    return None


def ledger_change(top, base):
    """(status line or None, label) for the append-only ledger against the base revision."""
    # The working-tree file went through checkout conversion (eol, smudge and LFS filters), so
    # the base blob is read through the same conversion: raw blob bytes would differ from an
    # unchanged ledger under `eol=crlf` or a filter.
    try:
        old = subprocess.run(['git', '--literal-pathspecs', 'cat-file', '--filters', '%s:%s' % (base, LEDGER)],
                             cwd=top, capture_output=True)
    except OSError as exc:
        raise Unverified('cannot run git: %s' % exc)
    path = os.path.join(top, LEDGER)
    if old.returncode != 0:
        # Presence comes from the base tree. A blobless clone has the tree entry but may be
        # unable to fetch the content: that is "cannot tell", never "not there".
        if in_base_tree(top, base, LEDGER):
            raise Unverified('%s is in %s but its content cannot be read (a partial clone without access to '
                             'the remote, or a filter that failed?), so the append-only rule cannot be checked'
                             % (LEDGER, base))
        label = '%s (not present at the base)' % LEDGER
        # Added here: tracked, or untracked and not ignored (an ignored file is not part of the change).
        if git(top, 'ls-files', '--cached', '--others', '--exclude-standard', '--', LEDGER).stdout.strip():
            return 'A\t%s (the ledger was added; the base has none, so every line is new)\n' % LEDGER, label
        return None, label
    if not os.path.lexists(path):
        return 'D\t%s (the ledger was deleted)\n' % LEDGER, LEDGER + ' (append-only)'
    if os.path.islink(path) or not os.path.isfile(path):
        return 'M\t%s (no longer a regular file)\n' % LEDGER, LEDGER + ' (append-only)'
    with open(path, 'rb') as handle:
        new = handle.read()
    base_text = old.stdout
    # Appending means the base bytes are an exact prefix that ends a line.
    appended = new == base_text or (new.startswith(base_text) and (not base_text or base_text.endswith(b'\n')))
    if appended:
        return None, LEDGER + ' (append-only)'
    return ('M\t%s (lines removed or altered; the ledger may only gain lines at its end)\n' % LEDGER,
            LEDGER + ' (append-only)')


# A flows.yaml that expands to more values than this (YAML aliases repeat a value without copying it,
# so a few lines can stand for billions) is not compared: the readers would expand it too.
MAX_VALUES = 1000000


class Canonical:
    """A type-strict, comparable form of parsed YAML: a digest per value.

    Python's == treats 1, 1.0 and True as equal (and 0 as False), a list as unlike a tuple only sometimes, and
    NaN as unequal to itself. Clickthrough's readers do not: ct_probe.same_json and `read_only is not True` tell
    true from 1, and ct_core.flow_digest changes. So two values are the same only when their types and contents
    are: a mapping, a list, a tuple (!!pairs, !!omap) and a set each have their own form, and a scalar is its
    type and repr. Digests are cached per object, so a value shared through YAML aliases is read once. A
    recursive alias, a value that expands beyond MAX_VALUES, or nesting too deep to walk is Unverified: the
    guard cannot say what such a file holds, and neither can the readers."""

    def __init__(self):
        self.memo, self.active = {}, set()

    def __call__(self, value):
        try:
            return self.digest(value)[0]
        except RecursionError:
            raise Unverified('%s is nested too deeply to compare' % FLOWS)

    def digest(self, value):
        if isinstance(value, dict):
            tag = 'map'
        elif isinstance(value, list):
            tag = 'seq'
        elif isinstance(value, tuple):
            tag = 'tuple'
        elif isinstance(value, (set, frozenset)):
            tag = 'set'
        else:
            return hashlib.sha256(('%s:%r' % (type(value).__name__, value)).encode('utf-8', 'surrogatepass')).hexdigest(), 1
        key = id(value)
        if key in self.memo:
            return self.memo[key]
        if key in self.active:
            raise Unverified('%s holds a value that contains itself (a recursive YAML alias)' % FLOWS)
        self.active.add(key)
        if tag == 'map':
            pairs = [(self.digest(k), self.digest(v)) for k, v in value.items()]
            parts = sorted(k[0] + '=' + v[0] for k, v in pairs)
            size = 1 + sum(k[1] + v[1] for k, v in pairs)
        else:
            items = [self.digest(v) for v in value]
            parts = [d for d, _ in items]
            if tag == 'set':
                parts.sort()
            size = 1 + sum(n for _, n in items)
        self.active.discard(key)
        if size > MAX_VALUES:
            raise Unverified('%s expands to more than %d values (YAML aliases repeating a value?)' % (FLOWS, MAX_VALUES))
        # The cached object stays referenced by the parsed data, so its id is not reused while we compare.
        self.memo[key] = result = (hashlib.sha256((tag + '(' + ','.join(parts) + ')').encode()).hexdigest(), size)
        return result


def differing_keys(old, new, canonical):
    """Keys present on one side only, or with different values (compared type-strictly)."""
    olds = {canonical(k): (k, v) for k, v in old.items()}
    news = {canonical(k): (k, v) for k, v in new.items()}
    order = list(olds) + [c for c in news if c not in olds]
    return [(olds.get(c) or news[c])[0] for c in order
            if (c in olds) != (c in news) or canonical(olds[c][1]) != canonical(news[c][1])]


def flows_results_rule(top, base, changed):
    """(changed, results_only): drop flows.yaml's "M" line when only run results changed, else explain the change."""
    lines = changed.splitlines(keepends=True)
    at = [i for i, line in enumerate(lines) if line.rstrip('\n') == 'M\t' + FLOWS]
    if not at:
        return changed, False
    why = flows_policy_change(top, base)
    if why is None:
        del lines[at[0]]
        return ''.join(lines), True
    lines[at[0]] = 'M\t%s (%s)\n' % (FLOWS, why)
    return ''.join(lines), False


def flows_policy_change(top, base):
    """None when flows.yaml differs from the base only in what runs write; otherwise why it is a protected change."""
    try:
        import yaml
    except ImportError:
        return 'PyYAML is not installed, so run results cannot be told from policy changes'
    try:
        old = subprocess.run(['git', '--literal-pathspecs', 'show', '%s:%s' % (base, FLOWS)], cwd=top,
                             capture_output=True)
    except OSError as exc:
        raise Unverified('cannot run git: %s' % exc)
    if old.returncode != 0:
        return 'its content at the base cannot be read'
    path = os.path.join(top, FLOWS)
    if os.path.islink(path) or not os.path.isfile(path):
        return 'no longer a regular file'
    with open(path, 'rb') as handle:
        new = handle.read()
    sides = []
    for label, raw in (('base', old.stdout), ('new', new)):
        try:
            data = yaml.safe_load(raw)
        except RecursionError:
            raise Unverified('the %s version of %s is nested too deeply to parse' % (label, FLOWS))
        except (yaml.YAMLError, ValueError):
            return 'the %s version does not parse as YAML' % label
        if not isinstance(data, dict) or not isinstance(data.get('flows'), list):
            return 'the %s version is not a mapping with a flows list' % label
        sides.append(data)
    before, after = sides
    canonical = Canonical()
    # Walk both sides whole first: a recursive or oversized value anywhere is "cannot check", never "unchanged".
    canonical(before), canonical(after)
    outside = sorted(str(k) for k in differing_keys(before, after, canonical) if k != 'flows')
    if outside:
        return 'changed outside the flow results: %s' % ', '.join(outside)

    def flow_id(flow):
        return str(flow.get('id')) if isinstance(flow, dict) else repr(flow)

    old_ids, new_ids = [flow_id(f) for f in before['flows']], [flow_id(f) for f in after['flows']]
    if old_ids != new_ids:
        removed = [i for i in old_ids if i not in new_ids]
        added = [i for i in new_ids if i not in old_ids]
        parts = (['removed: ' + ', '.join(removed)] if removed else []) + (['added: ' + ', '.join(added)] if added else [])
        return 'flows %s' % ('; '.join(parts) if parts else 'reordered or repeated')
    changed = []
    for was, now in zip(before['flows'], after['flows']):
        if canonical(was) == canonical(now):
            continue
        if not isinstance(was, dict) or not isinstance(now, dict):
            changed.append('%s (not a mapping)' % flow_id(now))
            continue
        fields = sorted(str(k) for k in differing_keys(was, now, canonical) if k not in RUN_FIELDS)
        if canonical(was.get('status')) != canonical(now.get('status')) and now.get('status') not in RUN_STATUSES:
            fields.append('status set to %r (a run writes only pass or fail)' % now.get('status'))
        if fields:
            changed.append('%s: %s' % (flow_id(now), ', '.join(fields)))
    if changed:
        return 'flow fields a run does not write changed: %s' % '; '.join(changed)
    return None


def run(args):
    top = git(os.getcwd(), 'rev-parse', '--show-toplevel').stdout.strip()
    if not top:
        raise Unverified('not inside a Git working tree')
    base = git(top, 'rev-parse', '--verify', args.base + '^{commit}').stdout.strip()
    given = [clean_path(p) for p in args.path]
    # Installed at the base revision counts too: a change that deletes .clickthrough/ must not drop the defaults.
    installed = os.path.isdir(os.path.join(top, '.clickthrough')) or in_base_tree(top, base, '.clickthrough')
    if args.only:
        if not given:
            raise Unverified('--only needs at least one --path')
        defaults = []
    elif installed:
        defaults = list(DEFAULT_PATHS)
    elif given:
        defaults = []
    else:
        raise Unverified('no --path given and the repository has no .clickthrough/ directory (here or at %s), so there is no default set' % args.base)
    explicit = set(given)
    checked, absent = [], []
    # Every protected path ends as compared, absent from the base tree and the working tree,
    # or "cannot verify" (exit 2): never as a match it could not check.
    for path in list(dict.fromkeys(defaults + given + ([LEDGER] if defaults else []))):
        holder = submodule_holding(top, base, path)
        if holder:
            raise Unverified('protected path %r is %s the submodule %r, whose files git does not compare from '
                             'here; run the guard inside the submodule against its own base commit'
                             % (path, 'itself' if holder == path else 'inside', holder))
    for path in list(dict.fromkeys(defaults + given)):
        at_base = in_base_tree(top, base, path)
        if at_base or os.path.lexists(os.path.join(top, path)):
            checked.append(path)
        elif path in explicit:
            raise Unverified('protected path %r exists neither at %s nor in the working tree (typo?)' % (path, args.base))
        else:
            absent.append(path)
    ledger, ledger_label = ledger_change(top, base) if defaults else (None, None)
    print('Protected paths checked against %s:' % args.base)
    for path in checked:
        print('  ' + path)
    if ledger_label:
        print('  ' + ledger_label)
    for path in absent:
        print('  %s (not present)' % path)
    if not checked:
        raise Unverified('none of the default protected paths exist, so nothing was checked')
    # --no-renames: a deletion stays a deletion, and no blob content is needed to list it.
    # --ignore-submodules=none: the pull request's .gitmodules (or local config) must not hide a moved submodule.
    changed = git(top, 'diff', '--no-renames', '--ignore-submodules=none', '--name-status', base, '--', *checked).stdout
    # git diff compares tracked files only. A new test or policy file that was never
    # `git add`ed is still in the tree the candidate runs, so it is reported too.
    untracked = git(top, 'ls-files', '--others', '--exclude-standard', '--', *checked).stdout
    changed += ''.join('??\t%s\n' % line for line in untracked.splitlines())
    changed += ledger or ''
    if defaults:
        changed, results_only = flows_results_rule(top, base, changed)
        if results_only:
            print('  %s: only run results changed (status pass or fail, last_run, finding); not a protected change'
                  % FLOWS)
    if changed:
        print('Protected tests or policy changed. Independent review required; do not waive automatically.\n' + changed)
        return CHANGED
    print('Protected paths match the trusted base revision.')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--base', required=True, help='trusted commit, typically the PR base SHA')
    parser.add_argument('--path', action='append', default=[], help='extra protected path, literal and relative to the repository root (repeatable)')
    parser.add_argument('--only', action='store_true', help='protect only the --path values, not the default set')
    args = parser.parse_args()
    try:
        return run(args)
    except Unverified as exc:
        print('Cannot verify protected paths: %s' % exc, file=sys.stderr)
        return UNVERIFIED


if __name__ == '__main__':
    sys.exit(main())
