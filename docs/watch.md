# Watch while you edit: `ct-watch.py`

`ct-watch.py` is one command you leave running while you (or an agent) edit
code. Each time the tree settles after a change, it says which flows the change
affects and, if you give it a test command, reruns them on the local stack and
copies the gate's verdict word for word. When the code changes again while a
batch runs, that batch stops and the new state is tested instead.

It orders affected flows first; the release gate still reruns all: flows it
does not select keep their stale receipts until something reruns them.
It is a convenience for faster feedback. It is not evidence and not a release
gate: receipts still come from `ct.py run`, and only
`ct-check.py --require-ready` gives the release verdict.

## Report mode: runs nothing

```bash
python3 .clickthrough/bin/ct-watch.py
```

Each cycle runs `ct-affected.py --since-receipts --json` and `ct-check.py
--json` and prints what they said. Nothing from the project runs and no run
folder is created.

## Run mode: reruns what the change affects

```bash
python3 .clickthrough/bin/ct-env.py up          # the watcher never starts the stack itself
python3 .clickthrough/bin/ct-watch.py --update --environment 'local stack, seeded' \
  -- python3 '{test_file}'
```

Each cycle:

1. Waits until nothing has changed for `--quiet` seconds (default 5).
2. Selects flows (`--select affected`, the default: what
   `ct-affected.py --since-receipts` selects, every flow when it says
   `CANNOT NARROW`; `needs-run`: what `ct.py resume` lists; `all`).
3. Creates a new run for the cycle (`ct-new-run.py --keep-current`, so
   `runs/CURRENT`, which `ct-review.py` reads, does not move).
4. Runs `ct-parallel.py --target local --gate --stop-on-change --update` with
   your command, one flow at a time unless you pass `--jobs`.

One run per cycle is what lets the next cycle narrow: `--since-receipts`
compares each flow with the run its receipt was recorded in. A day of editing
can leave many run folders; `ct-prune.py` lists and removes old ones
([retention](retention.md)).

Run mode needs `--update`, so that results go into flows.yaml as an explicit
choice. Without it, every cycle would select the same flows again and the
copied gate verdict would never reflect what the watcher ran.

## Output

One JSON object per cycle on standard output (JSON Lines), and the last one in
`.clickthrough/runs/watch/status.json`. Human lines go to standard error.
The watcher writes only in that folder (`status.json`, `watch.lock`,
`batch.out`, `batch.err`). It refuses to start, and a cycle to start a batch,
when the folder, `.clickthrough/runs` or `.clickthrough` is a symlink, or
`watch.lock`, `batch.out` or `batch.err` is one or has another hard link: it
never writes through a link. Each write opens the folder again one level at a
time without following links, so a folder swapped for a link while the watcher
runs is not written through either: `status.json` is then not written, the
cycle's line is still printed, and the watcher stops with exit 2.

```json
{"version": 1, "cycle": 3, "started_at": "...", "ended_at": "...",
 "trigger": {"product_changed": true, "audit_changed": false, "fingerprint_seconds": 0.41,
             "paths": ["src/billing/page.js"]},
 "mode": "run", "outcome": "completed", "run_id": "...",
 "selection": {"by": "stdin", "verdict": "SELECTED"},
 "batch": {"...": "the ct-parallel summary, verbatim"},
 "gate": {"verdict": "<copied from ct-check.py>", "errors": [], "exit_code": 0},
 "note": "Watch log, not evidence. ..."}
```

| outcome | meaning |
|---|---|
| `reported` | report mode: the selection and the gate were printed |
| `completed` | the batch finished. Not that anything passed: see `batch` and `gate` |
| `superseded` | files changed while the batch ran, so it was stopped; the next cycle tests the new state |
| `no_flows` | no flow is linked to this change |
| `changed_by_batch` | only files that changed while the last batch ran changed again; no batch was started, `gate` is copied, exit 2 (below) |
| `waiting_git_operation` | a merge, rebase, cherry-pick, revert or bisect is in progress; the cycle runs when it ends |
| `stack_busy` | `ct-env` is changing the local stack; retried every interval |
| `error` | a tool failed, flows.yaml is not valid YAML (`--select all`), or the project could not be read; `error` says how, exit 2 |
| `running` | in `status.json` only, while a batch runs: `batch` holds its `pid`, `run_id`, `flows` and `started_at` |
| `stopped` | the watcher was stopped (Ctrl-C, SIGTERM, a closed terminal); exit 130 |

An agent reads `status.json` or the JSON lines (for example through its
harness's background task output). There is no message into the agent's chat.

## What counts as a change

A change is anything that alters the product fingerprint receipts record, or
the inputs that make a receipt stale: a flow's definition, a test file, a case
card or a shared test helper. A touch, a Git-ignored file, anything under
`.clickthrough/runs/` and a flow's `status`, `last_run` or `finding` are not.
So the watcher's own registry writes never start a cycle.

Scanning is standard-library polling: one `git status` every `--interval`
seconds (default 2), plus a full fingerprint each time the tree settles. Each
cycle reports `fingerprint_seconds`, so a slow repository is visible. Nested
repositories and submodules are scanned with their own `git status`, up to three
levels deep. An edit inside a repository nested deeper than that starts no cycle
until something else changes. Outside Git there is no cheap scan: the full
fingerprint is compared every 10 seconds by default (`--interval` changes it),
and the changed paths are named from each file's size and modification time.

## Tests that write into the project

A test that writes into the project (a database file, a screenshot in the repo
root) changes the product it tests. `ct.py run` already refuses such a result
("product or test changed during execution"). When the next change is made only
of files that changed while the batch ran, the watcher reports
`changed_by_batch` with the paths and starts no batch, so it does not loop.
Have the test write to `CT_EVIDENCE_DIR` instead.

- If the batch finished and the runner refused a result because the product
  changed, the next such change is `changed_by_batch`: one batch.
- If the batch was stopped (`superseded`, which happens when the test runs
  longer than `--change-interval`), the change might be your own edit, which
  must be tested. So one more batch runs. When the same files change while
  that one runs too, the next change is `changed_by_batch`: two batches.

The watcher cannot tell who changed a file. If you edited one of those files
yourself while a batch ran, it may be counted as the batch's: save it again
(even unchanged) and it is tested. `changed_by_batch` exits 2, because nothing was tested for that
change. The same goes for `superseded`: the reason names the paths, never who
changed them.

## The Stop hook, and batches you start yourself

The Stop hook is unchanged and stays the per-turn check. It may tell an agent to
run `ct-parallel.py --needs-run`. While a run-mode watcher runs, that batch and
the watcher's would run the same flows on one stack at once. So:

- read `.clickthrough/runs/watch/status.json` first, and do not start a batch
  while its `outcome` is `running`;
- a `ct-parallel.py` you start while a watcher runs prints a warning and adds
  `watch_running: {pid}` to its summary (it does not refuse);
- a failure seen while two batches overlapped is rerun alone before it counts.

`--update` writes go through the registry lock, but an editor saving
flows.yaml at the same moment does not take that lock. That is not new (a
background `ct-parallel.py` has the same gap); avoid editing flows.yaml by hand
while a batch runs.

## Options

| option | meaning |
|---|---|
| `--interval S` | seconds between scans (default 2; 10 outside Git) |
| `--quiet S` | seconds without a further change before a cycle (default 5) |
| `--select affected\|needs-run\|all` | run mode: which flows each cycle runs |
| `--now` | run the first cycle at once |
| `--once`, `--max-cycles N` | exit after one or N cycles, with the last cycle's exit code |
| `--jobs`, `--timeout`, `--deadline` | passed to `ct-parallel.py` (`--jobs` defaults to 1 here) |
| `--change-interval S` | how often a batch checks for a newer change (default 2) |
| `--update`, `--environment TEXT` | required in run mode |

Only one watcher runs per project: a second exits 2 and names the first's pid.
The test command needs `{test_file}` or `{flow_id}`, checked at start.

## What it does not do

- It is an ordinary process, not a daemon. It does not detach itself, write a
  pidfile daemon, install a launchd, systemd or Task Scheduler unit, start at
  login, or start from `install.sh` or any hook. It runs only while someone
  keeps it running, and stops on Ctrl-C, SIGTERM or a closed terminal. Stopping
  it stops its batch, and a superseded batch is stopped the same way: no
  runner, test, or process a test started (an app server in a session of its
  own) is left behind (`docs/parallel.md`, "Ctrl-C"). A batch still running
  33 seconds after SIGTERM is killed, and the watcher then stops whatever
  still carries its `CT_OWNER_TOKENS` token; nothing else is signalled.
- The target is always `local`. Run `ct-parallel.py` by hand for staging or
  production.
- It never starts, seeds or resets the stack. If the stack is down, flows fail
  as they would by hand.
- It does not post to GitHub, needs no token, and makes no network calls
  beyond what your own tests do.
- It never writes a verdict. The gate's words are copied; the watcher never
  says the product is ready.
- It says nothing about speed or savings.
- `affected` narrowing is a best-effort ordering, as in
  [change-aware](change-aware.md). The gate still requires every flow rerun on
  the changed product.
- It runs your test command automatically on every settled change. That is what
  giving it a command asks for; it is local-only and every batch is named on
  standard error.

In CI, the template's `concurrency` block already cancels an older run when a
newer push arrives ([GitHub checks](github-checks.md)).
