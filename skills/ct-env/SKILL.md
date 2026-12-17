---
name: ct-env
description: Build a disposable, local, test-only copy of the whole product - every service, seeded data, a test account per role, an inbox for email - saved in the flows.yaml run block and started, seeded, reset and stopped with ct-env.py, so every later audit and CI run reuses it. Use when the product cannot be started for testing, when ct-preflight is blocked, when asked to set up a test environment, or to start, seed or reset one that is already recorded.
---

# A test copy of the product, once, for every run after

Every audit needs the product running with data and accounts. If each run
rebuilds that by hand, every run is slow and different. Build it once,
save it, and reuse it. Commit only when the user authorized it.

## Rules

- **Local and disposable only.** Every database, store, queue and inbox
  runs on this machine with test data. Never point it at a remote or
  production service (guide rule 9). No real secrets in committed files.
- **Real parts where you can, stand-ins only where you must.** Run this
  product's own code and schema for real. A service that is not in the
  repo (a separate sign-in service, a payment provider, a third-party API) gets a
  stand-in at the network edge, built from what this product actually
  calls. List every stand-in: results through a stand-in are not proof the
  real service works.
- **`ct-env.py` only touches the local target.** It refuses any target whose
  name reads as production or staging (`prod`, `PRODUCTION`, `liveDb`,
  `my_staging`, `proddb`, ...), anything without `confirmed_by` and
  `data: writable-test`, any non-loopback `base_url`, data steps on a
  `read_only: true` target, and a data step (seed, reset, prove, job, clock
  move, snapshot restore) whose commands, `run.reset_check` included, or
  `run.env` values name a host off this machine (or a connection it cannot
  read), or that selects a production environment (`RAILS_ENV=production`,
  `--context prod-cluster`); neither `confirmed_by` nor
  `remote_dependencies` overrides that. The check fails closed: a data
  command that expands a variable ct-env cannot resolve, `$1`, `$(...)` or
  `$((...))` is refused with the expansion named, and so is one that sets a
  `run.env` or host variable other than by `NAME=value` (`read PGHOST`,
  `printf -v`, `for`) or sources a file (`source FILE`, `. FILE`). Write the
  value into the command, or list the variable under `run.env` so its value is
  checked. A data command that feeds text to a shell or interpreter (a
  here-document or here-string, `<(...)`, a pipe into `bash`/`python3`/`ssh`/
  `xargs`, `echo` or `printf` piped anywhere, `eval`, `sudo -s`/`-i`, `ssh`
  with a remote command) is refused: put the script in a file and run it
  (`bash seed.sh`, `psql -h localhost -f seed.sql`). This check is a safety net
  against mistakes, not a security boundary; keep production unreachable from
  the machine that runs the stack. It never adopts or stops a process it did
  not start.
  A sandbox service (step 2) can be a dependency of the local stack for `up`
  through `remote_dependencies`, never one whose host reads as staging or
  production, and no data step runs while it is in use; ct-env never starts or
  resets it.
- **Respect the project's rules.** If containers are not allowed, use
  native packages (system package manager, nix, language toolchains).
- **The test gets the whole shell by default.** `run.env` is for the stack, not
  the test. If the shell holds production or cloud credentials, propose an
  `isolation:` block on the target (`docs/isolation.md`) to the human. Never
  remove or widen it without their approval.

## What to build, in `clickthrough-tests/stack/`, and save in `run:`

The stack is saved as the `run:` block of `.clickthrough/flows.yaml`, and
`ct-env.py` is the one command that executes it. Do not leave "how to start it"
in a README or in your head: put it in the registry, then prove it with the tool.

| Where | What |
|---|---|
| `run.install`, `run.boot` | Install once; start everything in the foreground (`docker compose up`, not `up -d`). `ct-env.py up` runs it as a managed background process group, waits for each check in `run.services`, and records pid and log under `.clickthrough/runs/env/`. |
| `run.seed` | Load the test data: at least one account per role, two tenants if the product has tenants, an empty account for first-visit flows. Create accounts through the product's own sign-up or model code, so passwords are hashed the product's way. Use fixed values (fixed ids, dates relative to a fixed start) so a reset, a snapshot and a clock move give the same data every time. `run.reset_check` checks one thing per persona and per tenant the flows rely on. |
| `run.dirty` | An argument array that changes seeded data the way a flow would, so `ct-env.py prove` can show `reset_check` notices it and `reset` restores it. |
| `run.reset` | Back to the seeded state in seconds, between flows. Required: `ct-env.py reset` fails if it is missing. |
| `run.stop`, `run.services`, `run.base_url` | A stop command only if `boot` leaves daemons behind (the tool already stops the process group it started), written as an argument array such as `[docker, compose, down]`: a string is treated as a description and never run; one `{name, check: "GET /health"}` or `{name, check: "TCP localhost:PORT"}` per part; the local URL. |
| `run.env` | The NAMES of the shell variables the product needs, for example `[DATABASE_URL, CT_OWNER_PASSWORD]`. Only these reach the product, plus a minimal base. Local values go in your shell or the git-ignored `clickthrough-tests/stack/env.test`, never in the registry. |
| `personas` | Each kind of user, with an `auth` hint that names the variables holding the credentials, never the credentials. `ct-env.py personas` lists them. Run `ct-env.py accounts init` before writing the seed (it writes generated values into the git-ignored `env.test`, never on screen), declare `run.accounts` (persona id: a sign-in check), then `ct-env.py accounts check`. That check is stack-level; flow tests and configured `sessions` stay the user-flow evidence. |
| `run.snapshot`, `run.clock`, `run.jobs` | Optional. `snapshot`: save and restore commands that copy the data store through `$CT_SNAPSHOT_DIR` (SQLite file copy, `pg_dump`/`pg_restore`, a folder copy). `clock`: a test-only time seam in the product, read only when a flag passed through `run.env` is set, with `now` (read it back) and `set`. A seam or time endpoint that answers without that flag is a security finding. `jobs`: scheduled jobs to run on demand. |
| `targets` | A `local` entry with `data: writable-test` and `confirmed_by`. The tool refuses anything else, any non-loopback `base_url`, and data commands that name a remote host. |

Commands are argument arrays (preferred) or strings; a string runs through
`bash -c`, except `run.stop`, which runs only as an array: a string there is
a description and `down` skips it. Put the real work in scripts under `clickthrough-tests/stack/`
(`seed`, `reset`, optional `up`/`down` wrappers for CI) and point `run:` at them.
Keep beside them: `env.test.example` (committed: one `export NAME=` line per
variable in `run.env` and per persona variable, names only, no values),
`accounts.md` (each test account: role, tenant, how to sign in) and
`README.md` (what runs, every stand-in and what it does not cover, what a fresh
machine needs). Local values go in `clickthrough-tests/stack/env.test`, a copy
of the example with the values filled in, which people load with
`. clickthrough-tests/stack/env.test`. The installer adds that path to
`.gitignore` (on an older install, check that `git check-ignore` reports it
before you create the file): never commit it, and never print its values.
Global options (`--project`, `--target`, `--timeout`) go before the
subcommand; `up` also takes `--wait SECONDS` and `--reinstall`. `status` prints
JSON and exits 0 only when everything is up and healthy. Full reference:
`docs/environments.md`.

Plus, when the product sends email or messages: a way for tests to read
every message (a mail catcher for SMTP, the `ct-double` email preset for
provider APIs). When the product insists on https or a real domain
(security policy, secure cookies, production-only checks): a local https
front with a throwaway self-signed certificate that the product and the
test browser are told to trust (for Node, `NODE_EXTRA_CA_CERTS`; for the
browser, the test tool's own setting). Keep the product's security
settings on rather than bypassing them; if you must bypass one, list it.

Pin what you download: write each tool's name, version and download URL
in `clickthrough-tests/stack/versions.txt`, and ask for permission to
download them by that list (tester kit item 9), so approvals and later
runs are predictable.

## Steps

1. **List what the product needs to run** from the README, config, env
   files, `ct-inventory.py` output (env vars, outbound calls, jobs) and
   the code that connects to each service.
2. **For each part, choose, in this order,** and write the choice and the
   reason in `decisions.md`:
   1. **Run it for real locally**: databases, auth servers, file storage,
      queues, realtime and search all usually have a local version. Try it
      before calling a part missing.
   2. **Use the staging target or a sandbox key** the human provided
      (tester kit) for services that cannot run locally.
   3. **A service double** (`.clickthrough/bin/ct-double.py`) at the network
      edge: point the product's base URL for that service at it. Presets
      cover email APIs (Resend, SendGrid, Postmark, Mailgun, SES), AI
      models (OpenAI and Anthropic shapes, scripted replies and tool calls)
      and webhook receivers; any other API gets routes in a config file.
      Every request is recorded, so tests can read the email and click its
      links, see the prompt and tool call, and check what a webhook carried.
   A flow is `blocked` only when none of the three works. Results through
   a double prove the product calls the service correctly, not that the
   real service behaves the same; say so in the report.
   **Email:** a product that sends through a provider's API never reaches
   an SMTP mail catcher. Find how it sends (SDK, API URL, SMTP) and catch
   it at that point.
3. **Build the commands** for `boot`, `seed` and `reset` (and `install`).
   Apply the product's real migrations or schema; never hand-write a schema
   the repo already has.
4. **Save it** in the `run:` block (`install`, `boot`, `seed`, `reset`,
   `stop`, `base_url`, `services`, `env`, `stubs`), the `local` target and the
   `personas`, and add to `.clickthrough/tool-gaps.md` anything the stack still
   cannot do.
5. **Prove it from scratch with the tool, not by hand:**
   `python3 .clickthrough/bin/ct-env.py down`, then `ct-env.py prove`. It runs
   up, seed, `run.dirty` (the check must then fail), reset (it must pass again),
   `accounts check`, a clock move and back, and down, and records each result in
   `.clickthrough/runs/env/<target>-proof.json`. If `recipe_checks_passed` is not
   true, fix the recipe and run it again. It does not show that `reset_check`
   covers the data the flows rely on, or that the recipe works on another
   machine; do not call the data "verified" because of it. Then, by hand: send
   one email and read it from the inbox. If `prove` refuses because the port is
   in use, something else owns it: find out what, do not kill it.
6. **Offer CI.** The template `.clickthrough/templates/ci-github.yml` runs the
   stack and the flow tests on every pull request (it calls
   `clickthrough-tests/stack/up`, `seed` and `down`: make those thin wrappers
   around `ct-env.py up`, `seed` and `down`). Adding a CI workflow
   changes the project: ask the human first.

If a part cannot run locally at all, say exactly what is missing (a
binary, a licence, a service only the human can grant) and carry on with
the parts that do; flows that depend on it are traced in code.
