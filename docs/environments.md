# Test environments: start, seed, reset, stop

`ct-env.py` runs the commands that the `run:` block of `.clickthrough/flows.yaml`
already declares, so an audit does not re-derive how to start, seed and reset the
product. Most failed agent test runs come from setup, sign-in and session
problems rather than from reasoning; this makes setup one repeatable command.

```bash
python .clickthrough/bin/ct-env.py up         # install if needed, boot, wait until every service answers
python .clickthrough/bin/ct-env.py seed
python .clickthrough/bin/ct-env.py reset      # between flows
python .clickthrough/bin/ct-env.py status     # JSON; exit 0 only when up and healthy
python .clickthrough/bin/ct-env.py personas   # who can be signed in as, and which variable NAMES hold the credentials
python .clickthrough/bin/ct-env.py down
```

Global options go before the subcommand: `--project DIR`, `--target NAME`
(default `local`), `--timeout SECONDS` for one step. `up` also takes `--wait
SECONDS` (default 60) and `--reinstall`.

## The recipe

```yaml
run:
  install: npm ci                      # runs once; skipped while this exact command is unchanged
  boot: [npm, run, dev]                # must stay in the foreground
  seed: [node, clickthrough-tests/stack/seed.js]
  reset: [node, clickthrough-tests/stack/reset.js]
  reset_check: [node, clickthrough-tests/stack/check-seeded.js]   # optional; exits 0 only when data is seeded
  stop: stop the process started by boot
  base_url: http://127.0.0.1:3000
  services:
    - {name: web, check: "GET /health"}
    - {name: db,  check: "TCP localhost:5432"}
  env: [DATABASE_URL, CT_OWNER_EMAIL, CT_OWNER_PASSWORD]   # names only
targets:
  - {name: local, url: "http://127.0.0.1:3000", data: writable-test, confirmed_by: "evaluator checked local test services"}
personas:
  - {id: P1, name: Owner, goal: "Run projects", auth: "seeded; sign in with CT_OWNER_EMAIL and CT_OWNER_PASSWORD"}
```

- **Commands.** Each of `install`, `boot`, `seed`, `reset` is an argument
  array (run directly, no shell) or a plain string. A string runs through
  `bash -c`, and the tool prints that it does. A string `seed` or `reset` runs
  through `bash -e -o pipefail -c`, so `drop_db; seed_db` fails when `drop_db`
  fails instead of carrying on (bash still ignores a failure inside `if`, `||`
  or the left side of `&&`). Prefer arrays: no quoting surprises.
  `stop` runs only as an array (see below). `ct-mutate.py` also accepts `reset` as an array or a string.
- **`boot`** runs as a background process group (`up` returns once it is healthy).
  Use the foreground form of the command (`docker compose up`, not `up -d`). If
  `boot` starts detached daemons and exits 0, `up` keeps waiting for the
  checks, and `run.stop` must be a real command that stops them. `up` records
  `boot_detached: true` in that case, and `status` then reports `process:
  detached (ownership cannot be proven)`: ct-env cannot tell its daemons from
  anything else answering on the port.
- **`services`** are checked until all pass or `--wait` expires. `GET /path` is
  relative to `base_url` and must answer 200 to 399; `TCP localhost:PORT` must
  accept a connection. Hosts are loopback only, and a redirect to another host is
not followed: the check fails instead. With no `services`, `GET /` on
  `base_url` must answer with anything below 500. A failure prints each failing
  check and the tail of the boot log, and stops what `up` started.
- **`stop`**: `down` always stops the process group `up` started. Only an
  argument array such as `[docker, compose, down]` is also run after that. A
  string is treated as a description (the template allows "stop the process
  started by boot") and is never run or passed to a shell, whatever its first
  word; `down` prints that it was skipped. If the array fails, `down` has still
  stopped the process group and clears its record, so a later `down` or `up`
  is not blocked, then reports the failure and exits non-zero.
- **`reset`** must be declared. If it is not, `ct-env.py reset` fails with an
  error instead of skipping; if the product truly has no reset, say so in the
  report and make every flow create its own data. After a reset, if the stack is
  up, the service checks run again and a failure is an error.
- **`reset_check`** (optional) is an argument array run with the same child
  environment after every `seed` and `reset`. Exit 0 means the data is in the
  seeded state; anything else fails the step and prints the check's log tail. A
  reset that exits 0 proves only that the command finished, so without
  `reset_check`, `seed` and `reset` print "data state not verified". Each seed or
  reset writes `.clickthrough/runs/env/<target>-data.json` with `step`, `at`,
  `exit` and `verified` (`true` when the check passed, `false` when the step or
  check failed, `null` when no check is declared); `status` shows it as `data`.
- **`env`** is a list of variable NAMES. These are the only variables copied from
  your shell into the child, on top of `PATH HOME USER LANG LC_ALL TMPDIR TERM`
  and `CT_BASE_URL`. `up` prints which allow-listed names were passed and which
  were unset or empty, never values. An empty value counts as not set (CI gives
  a secret it cannot provide, as on a fork's pull request, as an empty string);
  it is still copied to the child as your shell has it. Put local test values in your shell or a git-ignored
  file you export from; do not put them in the registry.
- **`personas`** lists the variable names each persona's `auth` hint, `env` list
  or the target's `accounts` refer to, and marks a name that is not in `run.env`
  as "not passed to seed/boot": seed would create that account without it.
  `personas --check` exits 1 when a persona names no variable, or a named
  variable is unset or empty in this shell or missing from `run.env`.

`env` is not part of the current `templates/flows.yaml` `run:` block. The tool
reads it when present, so adding it to the template is the only change needed.

## What it will not do

- **Only local, confirmed test data.** The target must be named in `targets:` with
  `confirmed_by` and `data: writable-test`, and `run.base_url` (and the target's
  `url`) must be `localhost`, `127.0.0.1` or `::1`. Targets named `staging` or
  `production` are refused outright. Allow-listed variables that point at
  another host are refused too (see below).
- **Never adopt or kill a process it did not start.** `up` refuses when the
  `base_url` port already answers or cannot be bound. State lives in
  `.clickthrough/runs/env/<target>.json` (pid, start time, log path), with logs
  beside it, in a private folder that the installer git-ignores. `down` signals the
  group only after checking that the pid still has the recorded start time; a
  reused pid is left alone. It sends SIGTERM, then SIGKILL, and reports if the
  port still answers afterwards. When a foreground `boot` has exited, `status`
  reports `healthy: false` even if something now answers on the port, and `up`
  refuses instead of printing "already up".
- **No reset under a running batch.** `up`, `seed`, `reset` and `down` lock
  `.clickthrough/runs/env/<target>.lock` exclusively and do not wait for it:
  while a `ct-parallel.py` batch (which holds it shared) or another of these
  commands runs, they exit non-zero with "a ct-parallel batch or another ct-env
  command is using this target". Run them again when the batch has finished.
- **No unbounded waits.** Defaults: install 600 s, seed 120 s, reset 120 s,
  stop 30 s, health wait 60 s. A step that overruns, or is interrupted with
  Ctrl-C, has its process group killed. Processes a step leaves running in its
  group after it exits are killed too, and the tool says so.
- **No secrets on screen.** Step failures show the log tail through the pack's
  redaction. `personas` prints variable names and "set"/"empty"/"unset", never values.
  A free-text `auth` hint that appears to contain a credential is withheld, and
  values of the named variables are scrubbed from hints. Hints are free text:
  write "password in `CT_OWNER_PASSWORD`", not the password.

## Where allow-listed variables point

Before `up`, `seed` and `reset`, every `run.env` value that is a URL with a host
(`scheme://[user[:pw]@]host...`, stacked schemes such as `jdbc:postgresql://`,
a `?host=` parameter and comma-separated host lists), a key/value DSN with
`host=`, `hostaddr=`, `server=` or `data source=`, or a bare dotted host name or
address with an optional port (`DB_HOST=db.example.com`, `db.example.com:5432`,
`10.0.0.5`) is checked. An `@` in the path, query or fragment never stands in
for the host. A bare dotted value is treated as a host even when it is a file
name such as `app.db`; write a file path with a slash (`./app.db`). These are allowed: `localhost`,
`127.0.0.0/8`, `::1`, Unix socket paths, single-label names (compose services
such as `db`), `host.docker.internal`, and names ending in `.localhost` or
`.test`. Anything else is refused, and the error names the variable only, never
its value, user, password or host. `status`, `down` and `personas` do not check.

If a human approved a remote sandbox for this test target (see the ct-env skill),
list the variable on the target:

```yaml
targets:
  - {name: local, url: "http://127.0.0.1:3000", data: writable-test, confirmed_by: "...",
     remote_dependencies: [PAYMENTS_SANDBOX_URL]}
```

Each declared name that points off the machine is printed as `remote dependency
(declared): NAME`. Limit: a single-label name (`db`, `plain-value`) is trusted
to be a local container even if your DNS search domain resolves it elsewhere.

A stack that runs through service doubles proves the product calls the service
correctly, not that the real service behaves the same (see
`docs/service-doubles.md`).
