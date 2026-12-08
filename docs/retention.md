# Retention of run evidence

Runs accumulate under `.clickthrough/runs/<run-id>/`. They hold screenshots,
video, traces and logs that can contain personal or other sensitive data, and
nothing expires them by itself. `scripts/ct-prune.py` lists and removes old runs.

## Usage

From the project root:

```bash
# Dry run (default): list runs older than 90 days and what would be removed.
python3 .clickthrough/bin/ct-prune.py --older-than 90

# Remove unreferenced runs older than 90 days.
python3 .clickthrough/bin/ct-prune.py --older-than 90 --delete
```

`--older-than` must be a positive integer. The JSON report lists each run with
its age in days (from the newest file inside it), its size in bytes, whether it
is referenced and its status (`would_remove`, `removed` or `kept`). The summary
line goes to stderr.

## What is never deleted

- **Referenced runs.** A run is kept, whatever its age, if its id or any path
  inside it appears in `flows.yaml` (`last_run`) or `bugs.yaml` (`found_in`,
  `fixed_in`, `proof`, `evidence`). Deleting such a run would invalidate current
  receipts and break the links from flows and bugs to their evidence.
- **Anything when a registry is unreadable.** If `flows.yaml` or `bugs.yaml`
  exists but cannot be parsed, the tool refuses and exits non-zero. It cannot
  tell which runs are referenced, so it deletes nothing.
- **Anything outside `runs/`.** Only direct child directories of
  `.clickthrough/runs/` are candidates. Files such as `CURRENT` or lock files are
  skipped. Symlinks are never followed: a symlink in `runs/` is skipped, and a
  symlink inside a run is removed as a link without touching its target. A
  `runs/` directory that resolves outside the project is refused.

## What deletion does not do

Deleting a run from disk does not remove anything already committed, uploaded or
shared. Copies in Git history, in exports under `.clickthrough/shared/`, in
pull requests, or in any external system stay where they are. Review those
separately.
