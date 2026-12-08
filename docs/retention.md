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
is referenced and its status (`would_remove`, `removed`, `kept` or `error`). The summary
line goes to stderr.

## What is never deleted

- **Referenced runs.** A run is kept, whatever its age, if its id or any path
  inside it appears in `flows.yaml` (`last_run`) or `bugs.yaml` (`found_in`,
  `fixed_in`, `proof`, `evidence`). Deleting such a run would invalidate current
  receipts and break the links from flows and bugs to their evidence.
- **Anything when a registry cannot be trusted.** `flows.yaml` must exist and
  hold a `flows` list. If it is missing, empty, unparseable or has no `flows`
  list (for example a `flow:` typo), the tool refuses, exits non-zero and deletes
  nothing: it cannot tell which runs are referenced. `bugs.yaml` is optional, but
  if it exists it must parse and hold a `bugs` list.
- **Anything when a run cannot be scanned.** Every run is scanned (age and size)
  before the first deletion. If any scan fails, for example an unreadable
  directory inside a run, the tool refuses, names the run, and deletes nothing.
- **Anything outside `runs/`.** Only direct child directories of
  `.clickthrough/runs/` are candidates. Files such as `CURRENT` or lock files are
  skipped. Symlinks are never followed: a symlink in `runs/` is skipped, and a
  symlink inside a run is removed as a link without touching its target. If
  `.clickthrough` or `.clickthrough/runs` is itself a symlink, or `runs/`
  resolves outside the project, the tool refuses.

## When deletion fails part way

With `--delete`, runs are removed one at a time after all scans succeed. If one
removal fails, the tool records the error on that run (`status` `error`), keeps
going, still prints the full JSON report showing which runs were actually
removed, and exits 1. `summary.errors` counts the failures. A run that failed
may be partly deleted.

## What deletion does not do

Deleting a run from disk does not remove anything already committed, uploaded or
shared. Copies in Git history, in exports under `.clickthrough/shared/`, in
pull requests, or in any external system stay where they are. Review those
separately.
