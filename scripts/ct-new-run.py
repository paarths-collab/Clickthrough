#!/usr/bin/env python3
"""Create a collision-free, private run with product identity."""
import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import MODES, atomic_json, digest, identity, left_out_of_product  # noqa: E402


def file_state(path):
    """What a path holds now: its sha256, `symlink:<target>`, `directory` or `deleted`."""
    path = Path(path)
    if path.is_symlink():
        return 'symlink:' + os.readlink(path)
    if path.is_file():
        return digest(path)
    return 'directory' if path.exists() else 'deleted'


def dirty_files(root):
    """{path: state} for product files that differ from HEAD or are untracked and not ignored.

    None outside Git or before the first commit: then nothing says which files the
    commit does not describe. Paths are relative to `root`; what the product fingerprint
    leaves out (the audit's own folders, .mcp.json at the root, untracked tool caches) is
    left out here too.
    """
    def git(*args):
        return subprocess.run(['git', '-C', str(root), *args], capture_output=True)
    if git('rev-parse', '--verify', '--quiet', 'HEAD^{commit}').returncode != 0:
        return None
    changed = git('diff', '--name-only', '--relative', '--no-renames', '-z', 'HEAD', '--')
    untracked = git('ls-files', '--others', '--exclude-standard', '-z')
    if changed.returncode != 0 or untracked.returncode != 0:
        return None
    names = set(os.fsdecode(changed.stdout + b'\0' + untracked.stdout).split('\0')) - {''}
    left_out = left_out_of_product(root)
    return {name: file_state(Path(root) / name) for name in sorted(names)
            if not left_out(name)}


DECISIONS_HEADER = ('# Decision log\n\n'
                    'This is the run\'s work log: Git-ignored, pruned with the run, and not project\n'
                    'memory. Durable "why" lives elsewhere (`.clickthrough/guide.md`, "Recording a run").\n')


def decisions_template(root):
    """The text a new run's decisions.md starts with: the project's installed template, else the pack's own.

    The template holds the fixed entry format the guide asks for ("Recording a run"); without
    either, a short header that says the file is a per-run work log."""
    for path in (root / '.clickthrough/templates/decisions.md',
                 Path(__file__).resolve().parent.parent / 'templates/decisions.md'):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            continue
        if text.strip():
            return text
    return DECISIONS_HEADER


def find_project(start):
    """The nearest folder, from start upward, that contains .clickthrough/."""
    for folder in [start, *start.parents]:
        if (folder / '.clickthrough').is_dir():
            return folder
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', help='project root (default: the nearest folder, from the current one upward, that contains .clickthrough/)')
    parser.add_argument('--harness', default='unknown')
    parser.add_argument('--model', default='unknown')
    parser.add_argument('--mode', choices=MODES, default='review')
    parser.add_argument('--condition', choices=('skills', 'baseline'), default='skills')
    parser.add_argument('--independent', choices=('yes', 'no', 'true', 'false'))
    parser.add_argument('--keep-current', action='store_true',
                        help='leave .clickthrough/runs/CURRENT pointing at the run it names now (for tools that start '
                             'runs in the background, so a person\'s current run does not change under them)')
    args = parser.parse_args()
    if args.project is None:
        root = find_project(Path.cwd().resolve())
        if root is None:
            parser.error('no .clickthrough/ folder in the current folder or any folder above it; '
                         'run from inside an installed project or pass --project')
    else:
        root = Path(args.project).resolve()
    if not root.is_dir():
        parser.error('project folder does not exist')
    now = datetime.now(timezone.utc)
    source = identity(root)
    dirty = dirty_files(root)
    run_id = now.strftime('%Y%m%dT%H%M%S%fZ') + '-' + uuid.uuid4().hex[:12]
    directory = root / '.clickthrough/runs' / run_id
    directory.mkdir(parents=True, mode=0o700)
    for name in ('raw', 'evidence'):
        (directory / name).mkdir(mode=0o700)
    atomic_json(directory / 'run.json', {'version': 1, 'run_id': run_id, **source, 'dirty': dirty,
        'harness': args.harness, 'model': args.model, 'mode': args.mode,
        'condition': args.condition, 'evaluator_independent': None if args.independent is None else args.independent in ('yes', 'true'),
        'started_at': now.isoformat(), 'ended_at': None, 'tokens': None, 'notes': ''})
    (directory / 'decisions.md').write_text(decisions_template(root), encoding='utf-8')
    if not args.keep_current:
        temporary = directory.parent / ('.current-' + uuid.uuid4().hex)
        temporary.write_text(run_id + '\n')
        temporary.replace(directory.parent / 'CURRENT')
    print(directory)


if __name__ == '__main__':
    main()
