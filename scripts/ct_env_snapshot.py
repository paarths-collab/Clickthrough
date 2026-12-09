"""ct-env.py snapshot: save and restore the test data state through commands the project declares.

  snapshot save NAME [--before-flow F | --flow F --run R] [--note TEXT] [--max-mb N]
  snapshot list
  snapshot restore NAME [--allow-changed-loader]
  snapshot delete NAME

run.snapshot.save writes the data into $CT_SNAPSHOT_DIR; run.snapshot.restore loads it from there. Without
them nothing is saved: ct-env will not guess how to copy a project's data. Snapshots live in
.clickthrough/runs/env/snapshots/<target>/ on this machine only. A snapshot never shows that a failure is
reproduced; only a new run of the flow after a restore can. save, restore, delete and list refuse when a
folder on the way to a snapshot is a symbolic link, so they never read, write or delete outside the project.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from ct_env_run import (Refusal, argv_of, now_text, product_identity, read_json, recipe_digest, refused, run_command,
                        scrubbed_tail, write_json)

COMMANDS = ('snapshot',)
LOADER_KEYS = ('snapshot', 'seed', 'reset', 'boot')
SAVE_TIMEOUT = 300
TAKEN_NOTE = {'before-run': 'saved before the flow ran: the precondition, usable to reproduce',
              'after-run': 'saved after a run: the state that run left, useful to inspect, not to reproduce it',
              'not tied to a run': 'not tied to a flow or run'}


def register(subs):
    p = subs.add_parser('snapshot', help='save, list, restore or delete a test data snapshot (run.snapshot)')
    p.add_argument('verb', choices=('save', 'list', 'restore', 'delete'))
    p.add_argument('name', nargs='?')
    p.add_argument('--before-flow', metavar='FLOW', help='save: the state before this flow runs (its precondition)')
    p.add_argument('--flow', help='save, with --run: the flow whose run left this state')
    p.add_argument('--run', metavar='RUN_ID', help='save, with --flow: the run under .clickthrough/runs/ that left this state')
    p.add_argument('--note', help='save: a short note stored with the snapshot')
    p.add_argument('--max-mb', type=float, default=1024, help='save: refuse a snapshot larger than this (default 1024)')
    p.add_argument('--allow-changed-loader', action='store_true',
                   help='restore: load it even though run.snapshot, seed, reset, boot or the stack scripts changed since')


def mode(args):
    return 'no-stack' if args.verb == 'list' else 'lock'


def handle(env, root, stack, args):
    try:
        if args.verb == 'list':
            return cmd_list(env, root, args)
        if not args.name or not env.SAFE.fullmatch(args.name):
            raise Refusal(f'snapshot {args.verb} needs a NAME of letters, digits, _ or -')
        return {'save': save, 'restore': restore, 'delete': delete}[args.verb](env, stack, args)
    except Refusal as exc:
        return refused(exc)


SNAPSHOT_PARTS = ('.clickthrough', 'runs', 'env', 'snapshots')


def folder(root, target):
    return Path(root) / '.clickthrough/runs/env/snapshots' / target


def checked(root, target, name=None):
    """folder(root, target) (/ name), refused when any folder below the project root on the way is a symbolic
    link or the path resolves outside .clickthrough/runs/env/snapshots/<target>."""
    root = Path(root)
    path = root
    for part in SNAPSHOT_PARTS + (target,) + ((name,) if name else ()):
        path = path / part
        if path.is_symlink():
            raise Refusal(f'{path.relative_to(root)} is a symbolic link; ct-env does not follow it out of the project')
    inside = (root.resolve() / '.clickthrough/runs/env/snapshots' / target).resolve()
    if path.resolve() != inside and inside not in path.resolve().parents:
        raise Refusal(f'{path.relative_to(root)} is not inside the project; ct-env does not follow it')
    return path


def commands(env, run, verb):
    value = run.get('snapshot')
    if not isinstance(value, dict) or value.get(verb) is None:
        raise Refusal(f'run.snapshot.{verb} is not declared; ct-env will not guess how to copy your data')
    return argv_of(env, value[verb], f'run.snapshot.{verb}')


def manifest(data):
    """{relative path: {sha256, bytes}} for every file under data/. Symbolic links are refused."""
    out = {}
    for directory, dirs, files in os.walk(data):
        for name in dirs + files:
            path = Path(directory) / name
            if path.is_symlink():
                raise Refusal(f'the snapshot holds a symbolic link ({path.relative_to(data)}); only regular files are kept')
        for name in files:
            path = Path(directory) / name
            h = hashlib.sha256()
            with open(path, 'rb') as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    h.update(chunk)
            out[str(path.relative_to(data))] = {'sha256': h.hexdigest(), 'bytes': path.stat().st_size}
    return out


def verify_manifest(meta, data):
    """[] when every recorded file is present with its hash and no other file exists; else the problems."""
    try:
        found = manifest(data) if data.is_dir() else {}
    except Refusal as exc:
        return [str(exc)]
    recorded = meta.get('files') or {}
    problems = [f'missing: {n}' for n in sorted(set(recorded) - set(found))]
    problems += [f'added: {n}' for n in sorted(set(found) - set(recorded))]
    problems += [f'changed: {n}' for n in sorted(set(found) & set(recorded)) if found[n]['sha256'] != recorded[n]['sha256']]
    return problems


def save(env, stack, args):
    argv = commands(env, stack.run, 'save')
    if args.before_flow and (args.flow or args.run):
        raise Refusal('use --before-flow F alone, or --flow F with --run R')
    if bool(args.flow) != bool(args.run):
        raise Refusal('--flow and --run go together (the state a run left). For the state before a flow runs, '
                      'use --before-flow F')
    flow = args.before_flow or args.flow
    flows = {str(f.get('id')) for f in stack.registry.get('flows') or [] if isinstance(f, dict)}
    if flow and flow not in flows:
        raise Refusal(f'no flow {flow} in flows.yaml')
    if args.run and (not env.SAFE.fullmatch(args.run) or not (stack.root / '.clickthrough/runs' / args.run).is_dir()):
        raise Refusal(f'no run folder .clickthrough/runs/{args.run}')
    if args.max_mb <= 0:
        raise Refusal('--max-mb must be positive')
    stack.check_destinations()
    place = checked(stack.root, stack.name, args.name)
    base = place.parent
    if place.exists():
        raise Refusal(f'snapshot {args.name} already exists; snapshots are never overwritten (delete it first)')
    base.mkdir(parents=True, exist_ok=True)
    os.chmod(base.parent, 0o700)
    place.mkdir(mode=0o700)
    data = place / 'data'
    data.mkdir(mode=0o700)
    try:
        code, log = run_command(env, stack, 'snapshot-save', argv, {'CT_SNAPSHOT_DIR': str(data.resolve())}, SAVE_TIMEOUT)
        if code != 0:
            raise env.EnvError('run.snapshot.save ' + ('timed out' if code is None else f'exited {code}')
                               + f'; log: {stack.rel(log)}\n' + scrubbed_tail(env, stack, log))
        files = manifest(data)
        size = sum(f['bytes'] for f in files.values())
        if not files:
            raise env.EnvError('run.snapshot.save exited 0 but wrote nothing into $CT_SNAPSHOT_DIR')
        if size > args.max_mb * 1024 * 1024:
            raise env.EnvError(f'the snapshot is {size / 1048576:.1f} MB, over --max-mb {args.max_mb:g}')
        taken = 'after-run' if args.run else ('before-run' if args.before_flow else 'not tied to a run')
        meta = {'name': args.name, 'target': stack.name, 'at': now_text(), 'taken': taken, 'flow': flow,
                'run': args.run, 'note': args.note, 'product': product_identity(stack.root),
                'loader_sha256': recipe_digest(stack.root, stack.registry, stack.name, LOADER_KEYS),
                'files': files, 'clock': read_json(stack.dir / f'{stack.name}-clock.json'), 'data': stack.read_data()}
        write_json(place / 'meta.json', meta)
    except BaseException:
        shutil.rmtree(place, ignore_errors=True)
        raise
    env.say(f'snapshot {args.name}: {len(files)} file(s), {size} bytes, {taken} ({TAKEN_NOTE[taken]})')
    env.say('It holds test data, which can include test credentials: never commit or share it.')
    return 0


def describe(env, root, registry, target, meta, place):
    problems = verify_manifest(meta, place / 'data')
    product = product_identity(root)
    recorded = meta.get('product') or {}
    return {**{k: meta.get(k) for k in ('name', 'at', 'taken', 'flow', 'run', 'note')},
            'files': len(meta.get('files') or {}), 'files_intact': not problems, 'problems': problems,
            'product_changed_since_save': recorded.get('product_sha256') != product['product_sha256'],
            'loader_changed_since_save': meta.get('loader_sha256') != recipe_digest(root, registry, target, LOADER_KEYS)}


def cmd_list(env, root, args):
    if not env.SAFE.fullmatch(args.target):
        raise Refusal('target name must be letters, digits, _ or -')
    registry = env.read_registry(root)
    out = []
    base = checked(root, args.target)
    for place in sorted(base.iterdir()) if base.is_dir() else []:
        meta = read_json(place / 'meta.json')
        if isinstance(meta, dict):
            out.append(describe(env, root, registry, args.target, meta, place))
    env.say(json.dumps(out, indent=2))
    return 0


def restore(env, stack, args):
    argv = commands(env, stack.run, 'restore')
    place = checked(stack.root, stack.name, args.name)
    meta = read_json(place / 'meta.json')
    if not isinstance(meta, dict):
        raise Refusal(f'no snapshot {args.name}')
    info = describe(env, stack.root, stack.registry, stack.name, meta, place)
    if info['problems']:
        raise Refusal('the snapshot changed since it was saved, so it is not loaded: ' + '; '.join(info['problems']))
    if info['loader_changed_since_save']:
        if not args.allow_changed_loader:
            raise Refusal('run.snapshot, seed, reset, boot or a file under clickthrough-tests/stack/ changed since this '
                          'snapshot was saved, so the stored data may not match the loader. Use --allow-changed-loader '
                          'to load it anyway')
        env.say('note: loading with a changed loader (--allow-changed-loader)')
    stack.check_destinations()
    copy = Path(tempfile.mkdtemp(prefix='ct-snapshot-'))
    code, ok = None, False
    try:
        shutil.copytree(place / 'data', copy / 'data')
        code, log = run_command(env, stack, 'snapshot-restore', argv, {'CT_SNAPSHOT_DIR': str(copy / 'data')}, SAVE_TIMEOUT)
        if code != 0:
            raise env.EnvError('run.snapshot.restore ' + ('timed out' if code is None else f'exited {code}')
                               + f'; log: {stack.rel(log)}\n' + scrubbed_tail(env, stack, log))
        if stack.read_state():
            bad = [c for c in stack.checks() if not c['ok']]
            if bad:
                raise env.EnvError('restore ran but the stack is not healthy afterwards: ' + ', '.join(c['name'] for c in bad))
        ok = True
    finally:
        shutil.rmtree(copy, ignore_errors=True)
        write_json(stack.data_path, {'step': 'restore', 'snapshot': args.name, 'at': now_text(), 'exit': code,
                                     # Not the seeded state, so reset_check does not apply; false when the restore failed.
                                     'verified': 'not applicable' if ok else False, 'taken': meta.get('taken'),
                                     'product_changed_since_save': info['product_changed_since_save'],
                                     'loader_changed_since_save': info['loader_changed_since_save']})
    env.say(f'restored {args.name}: {meta.get("taken")} ({TAKEN_NOTE.get(meta.get("taken"), "")})')
    env.say(f'product_changed_since_save: {str(info["product_changed_since_save"]).lower()}')
    clock = meta.get('clock')
    if isinstance(clock, dict) and clock.get('moved'):
        env.say(f'the server test clock was moved when this was saved ({clock.get("target")}); it was not re-applied')
    env.say('The data is now the snapshot\'s, not the seeded state (status shows step: restore). A restore '
            'reproduces nothing by itself: run the flow again for evidence.')
    return 0


def delete(env, stack, args):
    place = checked(stack.root, stack.name, args.name)
    if not place.is_dir():
        raise Refusal(f'no snapshot {args.name}')
    shutil.rmtree(place)
    env.say(f'deleted snapshot {args.name}')
    return 0


def status(env, stack):
    try:
        base = folder(stack.root, stack.name)
        return {'snapshots': sum(1 for p in base.iterdir() if (p / 'meta.json').is_file()) if base.is_dir() else 0}
    except OSError:
        return {'snapshots': None}
