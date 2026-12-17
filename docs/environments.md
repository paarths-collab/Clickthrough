# Test environments: start, seed, reset, stop

`ct-env.py` runs the commands that the `run:` block of `.clickthrough/flows.yaml`
already declares, so an audit does not re-derive how to start, seed and reset the
product. Most failed agent test runs come from setup, sign-in and session
problems rather than from reasoning; this makes setup one repeatable command.

```bash
python3 .clickthrough/bin/ct-env.py up         # install if needed, boot, wait until every service answers
python3 .clickthrough/bin/ct-env.py seed
python3 .clickthrough/bin/ct-env.py reset      # between flows
python3 .clickthrough/bin/ct-env.py status     # JSON; exit 0 only when up and healthy
python3 .clickthrough/bin/ct-env.py personas   # who can be signed in as, and which variable NAMES hold the credentials
python3 .clickthrough/bin/ct-env.py down
python3 .clickthrough/bin/ct-env.py prove      # from stopped: run the whole recipe and record which checks held
python3 .clickthrough/bin/ct-env.py accounts init    # generated test values for persona variables, into env.test
python3 .clickthrough/bin/ct-env.py accounts check   # each role signs in, and is refused with a wrong password
python3 .clickthrough/bin/ct-env.py snapshot save NAME --before-flow F001
python3 .clickthrough/bin/ct-env.py clock advance 15d    # through a test-only seam the product provides
python3 .clickthrough/bin/ct-env.py job expire-trials    # run a scheduled job once, now
```

These later commands are described in the sections from "Seed data" on.
Clickthrough does not make a copy of your application. `ct-env.py` runs the
stack your `run:` block declares; the isolation is whatever that stack uses
(containers, a local database). A managed or hosted sandbox is not part of
this pack.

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
  After `snapshot restore` the record has `step: restore` and
  `verified: "not applicable"` (`false` if the restore failed).
- **`env`** is a list of variable NAMES. These are the only variables copied from
  your shell into the child, on top of `PATH HOME USER LANG LC_ALL TMPDIR TERM`
  and `CT_BASE_URL`. `up` prints which allow-listed names were passed and which
  were unset or empty, never values. An empty value counts as not set (CI gives
  a secret it cannot provide, as on a fork's pull request, as an empty string);
  it is still copied to the child as your shell has it. Put local test values in your shell or in
  `clickthrough-tests/stack/env.test`, which the installer git-ignores (commit only an `env.test.example`
  with the names); do not put them in the registry.
- **`personas`** lists the variable names each persona's `auth` hint, `env` list
  or the target's `accounts` refer to, and marks a name that is not in `run.env`
  as "not passed to seed/boot": seed would create that account without it.
  `personas --check` exits 1 when a persona names no variable, or a named
  variable is unset or empty in this shell or missing from `run.env`.

`run.env` lists the names of the environment variables `ct-env.py` may pass to
the `run:` commands; the registry template has it as `env: []`.

## What it will not do

- **Only local, confirmed test data.** The target must be named in `targets:` with
  `confirmed_by` and `data: writable-test`, and `run.base_url` (and the target's
  `url`) must be `localhost`, `127.0.0.1` or `::1`. A target whose name reads
  as production or a shared environment is refused outright. A name is split
  into word parts at anything that is not a letter and where a lower-case
  letter is followed by a capital. It is refused when a word part is `prod`,
  `production`, `prd`, `preprod`, `preproduction`, `live`, `staging`, `stage`,
  `stg` or `uat`, in any case (`prod`, `PRODUCTION`, `prod-eu`, `liveDb`,
  `my_staging`); when a word part starts or ends with `prod`, `production`,
  `preprod`, `preproduction`, `staging`, `prd`, `stg` or `uat`, whatever is run
  together with it and in any case (`proddb`, `PRODUCTIONREPLICA`,
  `acmecorpprod`, `mycompanystaging`, `uatdb`), unless it is an ordinary
  English word such as `products`, `producer` or `prodigy`; or when a word part
  is `live` or `stage` run together with `db`, `pg`, `sql`, `data`, `env`, `api`,
  `app`, `site`, `srv`, `server`, `cluster`, `eu` or `us` (`livedb`,
  `stageapi`). `live` and `stage` run together with anything else are tool
  names, not environments, and are allowed (`livekit`, `livebook`, `backstage`,
  `stagehand`). Limit: a production word inside a longer word part
  (`acmeprodmirror`) is not seen. The name is only an extra refusal: a target with any
  other name still has to pass every host check. Allow-listed variables that
  point at another host are refused too, and so is a data step whose own
  command names one (see below).
- **No data step on a `read_only` target.** A target with `read_only: true`
  gets no `seed`, `reset`, `prove`, `job`, `clock set`/`advance`/`real` or
  `snapshot restore`; `up`, `down`, `status` and `snapshot save` still run.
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
  Ctrl-C, SIGTERM or a closed terminal (SIGHUP, unless ignored as under
  `nohup`), has its process group killed. Processes a step leaves running in its
  group after it exits are killed too, and the tool says so.
- **No secrets on screen.** Step failures show the log tail through the pack's
  redaction. `personas` prints variable names and "set"/"empty"/"unset", never values.
  A free-text `auth` hint that appears to contain a credential is withheld, and
  values of the named variables are scrubbed from hints. Hints are free text:
  write "password in `CT_OWNER_PASSWORD`", not the password.

## Where allow-listed variables point

Before `up`, `seed` and `reset`, every `run.env` value that is a URL with a host
(`scheme://[user[:pw]@]host...`, stacked schemes such as `jdbc:postgresql://`,
a `?host=` parameter, host lists, and a list of URLs such as
`http://es1:9200,http://es2:9200`; a URL later in the value counts too, so
`jdbc:h2:mem:x;INIT=RUNSCRIPT FROM 'http://...'` is not local), a key/value DSN
with `host=`, `hostaddr=`, `server=`, `servername=`, `data source=`,
`datasource=`, `address=`, `addr=` or `network address=` (also inside an Oracle
descriptor, `(HOST=db.example.com)`), Go's `user:pw@tcp(host:port)/db`, Oracle's
`jdbc:oracle:thin:@host:1521:SID`, `@//host:1521/service` and
`@tcps://host:2484/service` (also `@tcp://` and `@ldap://`), a bare dotted host
name or address with an optional port, one or a list separated by commas,
semicolons or whitespace (`DB_HOST=db.example.com`, `db.example.com:5432`,
`10.0.0.5`, `es1.example.com:9200,es2.example.com:9200`,
`localhost:11211 db.example.com:11211`), a host or address followed by a path
(`db.example.com/app`, `10.0.0.5/reset`), `[user[/pw]@]host:port/path`
(`db.example.com:5432/app`, `scott/tiger@db.example.com:1521/ORCL`), a user and
password before a host without a port (Oracle EZConnect
`scott/tiger@db.example.com/ORCL`, `u:p@db.example.com/app`; a plain
`name@domain` is an e-mail address and is not read), and an IPv6 address with
or without brackets (`2001:db8::1`, `::ffff:10.0.0.5`) is checked.
An address may be written in any form the system resolver accepts: an
all-digit host (`postgres://u@167772165/app` is 10.0.0.5), hex or octal parts,
and an IPv4-mapped IPv6 address are read as the IPv4 address they stand for.
A host variable, one whose name ends in `HOST`, `HOSTNAME`, `HOSTADDR`, `SERVER`
or `_ADDR` (`PGHOST`, `REDIS_HOST`, `DB_SERVER`), is read as the value of a host
option, the same way as the inline assignment `PGHOST=... ./seed` in a data
command, so an all-digit or short dotted address in it is refused in both places
(`PGHOST=167772165` is 10.0.0.5, `PGHOST=10.1` is 10.0.0.1, `PGHOST=127.1` is
loopback and allowed). In other variables,
without a scheme, an all-digit host is read when a port follows it
(`167772165:6379`, `u@167772165:5432/app`) and it is at least 16777216, so a
port map such as `3000:3000` is not a host; a hex address is read with or
without a port (`0xa000005`). A web URL with a missing or malformed authority
(`http:///api.example.com/x`, `http:/api.example.com/x`) is read the way curl
reads it, and a JSON object is read for keys that name a host or URL
(`{"host": "db.example.com"}`, `{"db_url": "postgres://..."}`). A value that has
the shape of a connection (`://`, `tcp(`, `jdbc:`, `@//`, `host=`) but in which
no host can be read, such as a curl range glob in a host
(`http://[a-c]pi.example.com`), is refused as well, and so is a URL with a
backslash in its authority (`http://api.example.com\@localhost/`), which
browsers and Node read as a different host than curl and Python do. Embedded and
in-memory JDBC databases name no host and are allowed (`jdbc:h2:mem:testdb`,
`jdbc:sqlite:app.db`, `jdbc:hsqldb:mem:test`, `jdbc:derby:memory:demo`), unless
the value also holds a URL, an `@` or a host key such as `serverName=`. An `@` in the path, query or fragment never stands in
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
(declared): NAME`. `remote_dependencies` covers `up` only: a data step (`seed`,
`reset`, `prove`, `job`, `clock set`/`advance`/`real`, `snapshot restore`)
refuses every `run.env` value that points off the machine, declared or not. It
covers a sandbox service only: a declared value whose host reads as production
or staging by the same words as target names (`db.prod.example.com`,
`api.staging.example.com`, `uat.example.com`) is refused for every command.
Limit: a single-label name (`db`, `plain-value`) is trusted to be a local
container even if your DNS search domain resolves it elsewhere, unless the name
itself reads as production (`prod-db`, `live`, `staging`), which is refused.

## Where data commands point

> **The production guard is a safety net against mistakes, not a security
> boundary.** It reads the text of a data command before the command runs and
> refuses one that names a host off this machine, so a copied production URL,
> a wrong `-h` or a stale `DATABASE_URL` does not reach real data by accident.
> It is a heuristic over shell text: a command written to get past it (a host
> assembled at run time, a script in another language, a file the command
> reads, an obfuscated form not listed below) can still reach any host the
> machine can reach. Real protection is isolation: run the stack and its data
> steps where production is not reachable (a container or VM with no route or
> credentials to production, a network policy or firewall, `isolation:` on the
> target, see `docs/isolation.md`), and keep production credentials out of the
> shell that runs `ct-env.py`.

The commands that change data are checked too, before anything runs: `run.seed`
and `run.reset_check` for `seed`; `run.reset` and `run.reset_check` for `reset`;
`run.seed`, `run.reset`, `run.dirty`, `run.reset_check` and `run.clock.set` for
`prove`; `run.clock.set` for `clock set`, `advance` and `real`; `run.jobs.NAME`
for `job NAME`; `run.snapshot.restore` for `snapshot restore`.

A data command runs only when every host it could reach is proven to be this
machine or a local container; whatever the check cannot read is refused, not
taken for local. A string command runs through bash, so it is read the way bash
reads it: quotes and backslashes are removed (`https://api"".example.com` is
`https://api.example.com`), `$'...'` escapes are decoded, comments are skipped,
and a variable is replaced by the value it has when the step runs, when ct-env
knows that value: a name listed in `run.env` (its value in your shell, or unset),
`CT_BASE_URL`, `CT_SNAPSHOT_DIR` in `run.snapshot.restore` and `CT_CLOCK_TO` in
`run.clock.set` (the only data commands ct-env gives them to; other `CT_` names
are unset in a data command and refused), the base names ct-env passes (`HOME`,
`PATH`, `USER`, ...), and bash's own `$?`, `$$`, `$#` and counters. `$0` is
refused, as it is the first argument after the script in `bash -c SCRIPT ARG`,
and so are `$PWD` and `$OLDPWD`, which `cd` changes. `${NAME:-default}` and `${NAME:+alternate}` are worked out from that
value, and an unquoted value is split into words as bash splits it, so an empty
one is no word at all (`mysql -h $H db.example.com` with an empty `H` is
`mysql -h db.example.com`). Any other expansion is refused wherever it is in the
command, with an error that names it: a variable not listed in `run.env`, one the
command sets itself (`S=https; curl $S://...`, `read H < file`; a listed name,
or one of bash's own such as `SHLVL`, counts as set when any word of the command
names it outside an expansion, read after quotes and backslashes are removed and
braces are expanded, so `printf -v H''X ...`, `read -r H\X`, `printf -v H{X,}`
and `eval 'H''X=...'` set `HX`),
`$1`, `$@`, `$(...)`, `` `...` ``, `$((...))` and forms such as `${#NAME}` or
`${NAME/x/y}`. To allow it, write the value into the command, or list the
variable under `run.env` so ct-env passes it to the step and checks its value
(it must point at a local service, as above). Two more forms are refused, as a
program reads the value from its environment without the command expanding it:
a command that sets a `run.env` name, or a variable whose name says it holds a
destination (`PGHOST`, `DB_SERVER`, `DATABASE_URL`, `REDIS_URI`, `PGSERVICE`,
...), other than by a `NAME=value` word whose value is read as above (`read
PGHOST < file`, `printf -v PGHOST ...`, `for PGHOST in ...`, `mapfile`,
`getopts`, `unset`, `declare -n`, an array element, arithmetic such as
`(( PGHOST = 167772165 ))`, `exec {PGHOST}>file`); and a command that runs a
file in its own shell (`source FILE`, `. FILE`) or names a variable by a glob
(`read PG*`), as that may set any variable. For these, write `NAME=value` into
the command, set the value in your shell and list the name under `run.env`, or
run the file as a command of its own (`bash FILE`). `export NAME` alone keeps
the value the variable has and is not refused. A command that changes `IFS` in
any way (`IFS=Q`, `declare IFS=Q`, `read IFS`) makes bash split a variable's
unquoted value at characters the check does not know, so there every unquoted
expansion of a variable is refused as unresolved, a `run.env` name included;
quote it (`"$NAME"`) or leave `IFS` alone.

A data command that feeds text to a shell or interpreter at run time is
refused in every form, whatever the text says, honest or not, as the check
cannot read what the shell or interpreter will run. The refusal names the
form:

- a here-document (`<<EOF`, `<<-EOF`) or a here-string (`<<< '...'`) to any
  command, a database client included (`psql <<SQL`, `psql <<< 'select 1'`);
- a process substitution, `<(...)` or `>(...)`, anywhere (`bash <(./gen)`,
  `bash < <(./gen)`, `cat <(./gen) | bash`, `exec 3< <(./gen)`);
- a pipe into a shell or interpreter: a command after `|` that has, as any of
  its words, `sh`, `bash`, `zsh`, `dash`, `ksh`, `mksh`, `ash`, `fish`, `csh`,
  `tcsh`, `rbash`, `yash`, `posh`, `pwsh`, `powershell`, `su`, `runuser`,
  `flock`, `python`, `pypy`, `perl`, `ruby`, `php`, `lua`, `tclsh`, `node`,
  `deno`, `bun`, `Rscript`, `R`, `irb`, `osascript`, `busybox` and similar
  (with a version suffix too: `python3.12`, `bash5.2`, or `.exe`:
  `bash.exe`, `powershell.exe`, `cmd.exe`), `ssh`, `xargs` or `parallel`
  (`./gen | bash`, `cat seed.sh | bash`, `./gen | sudo -u app sh`,
  `./gen | python3`, `cat hosts | xargs psql -h`);
- `echo` or `printf` piped into any command (`echo 'select 1' | psql`,
  `printf ... | tee x.log | bash`), as both can decode escapes (`\x2e`,
  `\056`) that hide a host. This includes `echo` or `printf` anywhere inside
  a piped brace group, subshell, `if`, `case`, `for`, `while`, `until` or
  `select` (`{ echo a; echo b; } | psql`, `( printf ...; true ) | psql`,
  `for ...; do echo ...; done | psql`), run by a wrapper (`sudo -u app echo`,
  `timeout 5 printf`, `nice`, `env`, `nohup`, `doas`, ...), or in a script
  whose piped command is one of its own functions (`f() { printf ...; }; f |
  psql`);
- `eval`, and `source FILE` or `. FILE` (refused with their own message, see
  above);
- `sudo -s`, `sudo -i`, `sudo --shell`, `sudo --login` (also in a cluster such
  as `-Ei`);
- `ssh` with a remote command (`ssh localhost ./seed.sh`,
  `-o RemoteCommand=...`) or with its stdin redirected (`ssh localhost <
  seed.sh`).

To allow such a step, put the script or input in a file in the project and run
that file as a command of its own (`bash seed.sh`, `psql -h localhost -f
seed.sql`, `python3 seed.py`), or write the commands into the step. A plain
input redirection from a file (`psql -h localhost < seed.sql`, `bash <
seed.sh`) runs, as does a pipe between other programs (`pg_dump -h localhost
app | gzip > dump.gz`, `./seed 2>&1 | tee seed.log`). A backslash escape inside
a host value is refused too: `host=` or `hostaddr=` in a libpq connection
string, quoted or not (`psql "host='db\.example.com'"`, `psql
host=db\.example.com`), as libpq removes the backslash and connects to a host
the check did not read, and the value of `-h` for a database client, of a
`--host` option or of a `*HOST` variable. SQL Server forms keep their
backslash (`Server=(localdb)\MSSQLLocalDB`, `sqlcmd -S localhost\SQLEXPRESS`).
A redirection's file is not an operand, except bash's `/dev/tcp/HOST/PORT` and
`/dev/udp/HOST/PORT`, whose host is read (`> /dev/tcp/10.0.0.5/6379`,
`exec 3<>/dev/tcp/...`; an empty host counts as not local). The script inside a
`$(...)`, `` `...` `` or `<(...)` is read as a command of its own as well; a brace
list or a glob in a host counts as not local. An argument array runs without a
shell, so nothing in it is expanded: each element is read as written
(`http://localhost:$PORT/seed` names `localhost`), and again with known
variables replaced and other ones empty, and a script in it given to a shell
(`[sh, -c, '...']`) is read as a string command, refusals included. In each
simple command these hosts are read:

- a URL in a word (`postgres://...`, `--url=https://...`); a URL inside a
  quoted text with spaces, such as an SQL statement that stores a link, is
  data and is not read, and neither is the request body or header of a network
  client (`curl -d '{"url":"https://..."}'`, `--json`, `-F`, `-H`, an httpie
  request item `url=https://...`, with or without httpie's `--form`, `-f` or
  `--json` flags);
- in any word of any program, and in the value of any option: an IP address,
  alone or before a path (`./seed --target 10.0.0.5`, `10.0.0.5/reset`,
  `2001:db8::1/reset`, `[2001:db8::1]`), an address or dotted name with a port
  (`--url=db.example.com:5432`, `db.example.com:5432/app`), a user and password
  before a dotted host (`scott/tiger@db.example.com/ORCL`), Go's
  `tcp(host:port)` and Oracle's `@host`, `@//host` and `@tcps://host` forms,
  each entry of a comma-separated list included; a URL with a backslash in its
  authority is refused;
- the value of an option whose name says it is a destination (`--db`,
  `--database`, `--url`, `--uri`, `--target`, `--endpoint`, `--addr`,
  `--address`, `--dsn`, `--broker`, `--hosts`, `--servers`, `--cluster`,
  `--connection` and similar), when it is a URL or DSN or looks like a host
  (`npm run seed -- --db db.example.com`), an integer or hex address included
  (`--db 167772165`, `--db 0x0a000005`, `--url 167772165:5432`, `--target=10.1`;
  a number below 16777216, such as a database index `--db 3`, is not an
  address);
- an inline assignment `NAME=value` or `NAME+=value`
  (`REDIS_URL=10.0.0.5:6379 ./seed`, `export PGHOST+=10.0.0.5`), with or without
  whitespace in a quoted value (`DSN="host=db.example.com dbname=app"`,
  `URL=" postgres://..."`, a JSON value), is read the same way as a `run.env`
  value, so the two checks agree, except that a dotted word ending in a file
  extension is a file (`FIXTURES=seed.json`, `ARGS="--file seed.sql"`), unless the extension is also a top-level domain
  (`.pl`, `.sh`, `.py`, `.md`, `.zip`) and the value has three parts or more
  (`DB=db.acme.pl` is a host, `SEED=seed.py` a file), and
  a variable named `LANG`, `LC_*`, `TZ` or ending in `_MODULE`, `_FILE`,
  `_PATH`, `_DIR` or `PATH` is read only for the address forms of the item
  above (`DJANGO_SETTINGS_MODULE=app.settings.local` is a module, not a host);
- a key/value connection string (`host=`, `hostaddr=`, `server=`,
  `servername=`, `data source=`, `datasource=`, `address=`, `addr=`,
  `network address=`), also as an option value (`psql --dbname=host=...`,
  `--dbname='host=10.0.0.5 port=5432'`), with a quoted value as libpq and
  ADO.NET read it (`psql "host='db.example.com' dbname=app"`,
  `sqlcmd -C 'Server="db.example.com";Database=x'`), including SQL Server forms such as
  `Server=tcp:db.example.com,1433` and `db\INSTANCE`;
- the value of `--host`, `--db-host` or any `--...host`/`--...server` option, and
  of a `NAME_HOST=`, `NAME_SERVER=` or `NAME_ADDR=` assignment, including a
  comma-separated list, an IPv6 address without brackets and a replica set
  (`--host=rs0/db1.example.com:27017`). A value of a host option that reads as
  none of these is refused, not taken for local;
- the short host option of database clients, spaced or attached: `-h` for
  `mysql`, `mariadb`, `psql`, `pg_dump`, `pg_restore`, `redis-cli`,
  `mongorestore`, `clickhouse-client` and similar (`mysql -hdb.example.com`),
  also at the end of a cluster of short options (`psql -Xh db.example.com`,
  `mysql -Bhdb.example.com`, read when the value looks like a host) and as an
  abbreviated long option (`--ho=`, `--hos`), and `-S` for `sqlcmd` and `bcp`. For any other program, `-h VALUE` counts only when
  the value looks like an address or a dotted name that does not end in a file
  extension, so `sort -h sizes.txt` and `du -h data.json` read no host;
- the operands of network clients, with or without a scheme and with or
  without a user and password (`curl admin:secret@api.example.com/reset`, an
  empty user too: `curl @api.example.com/reset`), and a URL whose scheme is
  missing (`curl ://api.example.com/x`, `curl :/api.example.com/x`, in any word:
  `./seed ://db.example.com/x`; `:3000/x` means localhost to httpie and `xh`
  only):
  `curl`, `wget`, `aria2c`, `websocat` (every operand), `httpie`/`xh` (the URL;
  the method in any case: `xh post ...`; a later word that is no request item
  and is written as a host, so an option missing from the table, as in
  `http --pretty all POST api.example.com/reset`, cannot hide it), `nc` (a number after `nc -l` is a
  port), `telnet`, `mongosh`, `cqlsh`, `grpcurl`, `ftp` (the first operand, and
  for all but `grpcurl` any later operand written as an address or a dotted
  name, so a value option missing from the tool's table, as in
  `nc -P user db.example.com 6379`, cannot hide the host), their proxy
  options, and `socat` addresses (`TCP:db.example.com:5432`);
- where `ssh`, `scp`, `sftp`, `rsync` and `mosh` connect: the host operand,
  `-o HostName=`, `-o ProxyJump=`, `-J`, and `-o ProxyCommand=` and `rsync -e`
  read as commands. These must be loopback (`localhost`, `127.0.0.1`, `::1`):
  a single-label name may be an alias in ssh's config, and `-F` is refused;
- the script given to `bash -c` (and `sh`, `su -c`, `flock -c`), `env -S`,
  `trap` and `alias`, and a quoted command handed to another program as one
  word (`watch 'curl ...'`); psql's `\c dbname user host` in `psql -c`. (The
  forms that feed text at run time, listed above, are refused before their
  text matters; their text is still read, so a refusal may name a host
  instead.)

A data command that picks an environment by a production-like name is refused
too, with its own message: an assignment named `*_ENV`, `ENV`, `*_ENVIRONMENT`,
`*_STAGE`, `*_PROFILE`, `*_CONTEXT`, `*_MODE`, `*_TIER`, `*_NAMESPACE`,
`*_SETTINGS` or `*_SETTINGS_MODULE`, or an option `--env`, `--environment`,
`--stage`, `--profile`, `--context`, `--kube-context`, `--settings`,
`--configuration`, `--mode`, `--tier` or `--namespace`, whose value reads as
production or staging by the rules for target names (`RAILS_ENV=production`,
`NODE_ENV=production`, `--env=production`,
`--settings=app.settings.production`, `--context prod-cluster`).

The same hosts count as local as for `run.env`, except where ssh connects.
Anything else refuses the step, naming the command but never the host or value,
and nothing on the target overrides it: not `confirmed_by`, not
`remote_dependencies`. A seed that downloads fixtures from a web address is
refused too; fetch them in `run.install` or commit them. Limits, as the guard is a safety net and not a security boundary: a host the
command reaches through a script in another language given as an argument
(`python3 -c`, `node -e`, an SQL statement, `mongosh --eval`), a file it reads
or runs (`bash seed.sh` runs whatever `seed.sh` says), or a config file is not
seen. A wrapper the check does not know can hide a program's name from the
`echo`/`printf` rule, and an interpreter under a name not listed above (a
copy or a symlink, `./py`) is not seen as one when text is piped into it.
Programs that run what they read on stdin but are not shells or interpreters
by name are not refused when text is piped into them: `at`, `batch`,
`script`, `expect`, `awk '{system($0)}'`, `sed e`, `ed`, `vim -es`, `make -f
-`, `gdb`, `socat - EXEC:bash`, `crontab -`. Remote shells other than `ssh`
(and its names `slogin` and `autossh`), such as `rsh`, `dbclient` or `pssh`,
and any program the check does not know, are not read as connecting to their
host operand (`rsh db.example.com psql`). `ssh localhost` with no command,
`sudo bash` and `sudo -u app -- bash` run as local: they would read the step's
stdin, which ct-env does not connect to anything. A deliberately obfuscated form not listed in
this section is in the same class: it is not refused unless a rule above
catches it. A `run.env` value is checked as above and stands for the
variable when the command expands it; a command that sets it from a file
(`source .env`, `. ./vars.sh`) is refused, and other variables are not passed to
the step, and expanding one is refused.
`run.install` and `run.boot` are not scanned. The scan is a heuristic over the
command text. In a positional operand or in the value of an option that does
not say it is a destination, a dotted name without a port
(`./seed db.example.com`, `./seed --pg db.example.com`,
`kcat -b db.example.com`) and an all-digit address (`./seed 167772165`) are not
read. A network client the scan cannot see by name is not read as one (a
program name from a command substitution, `$(printf curl) api.example.com/x`,
is refused as unresolved): a shell function, `xargs` fed other than through a
pipe in the command (`xargs curl < hosts.txt`; a pipe into `xargs` is refused),
or a script written to a file and then run. Server-side and client
shell escapes (redis `MIGRATE`, psql `\!`, mysql `system`),
`openssl s_client -connect host` without a port, and YAML or JS objects
(`{host: db.example.com}`) are not read either. An all-digit address without a port is not read in a `run.env` value or
an inline assignment either, except in a host variable (`REDIS_HOST=167772165`
is refused in both), as it reads the same as a count or a size, and neither is
a short dotted form (`10.1`) outside a destination option or a host variable, as
it reads the same as a version. In a
JSON value only a string under a key that names a host or URL is read, not an
array (`{"hosts": ["db.example.com"]}`). A pipe into a command that has an
interpreter's name anywhere among its words (`./gen | grep bash`,
`./export | python3 -m json.tool`) is refused, even when the interpreter only
reads data. A name only a resolver or tool config knows (a TNS alias such as
`scott/tiger@orcl`, an ssh alias, a `pg_service.conf` service), cloud CLIs
(`heroku pg:reset`, `supabase db reset --linked`) and an environment picked by
a setting not listed above (`rails runner -e production`) are not seen either.
The address forms are refused even when they are data, so a seed that passes a
literal address or `host:port` to its own program as data is refused
(`./seed --note 10.0.0.5`); a URL in an option value that is data
(`--avatar-url=https://...`) is refused too.

A stack that runs through service doubles proves the product calls the service
correctly, not that the real service behaves the same (see
`docs/service-doubles.md`).

## Where the target rules are enforced

Not every tool reads `targets:`, and the ones that do check different things.
This table is what each tool that runs commands or sends requests checks
before it does.

| Tool | What it checks | What it does not check |
|---|---|---|
| `ct-env.py` `up`, `seed`, `reset`, `down`, `status` | The target is listed in `targets:` with `confirmed_by` and `data: writable-test`; a target whose name reads as production or staging (any case, as a word part) is refused; `run.base_url` and the target's `url` are on this machine and use the same port. `up` also refuses a `run.env` value that points at another host, unless the target lists it under `remote_dependencies` and the host does not read as production or staging; `seed` and `reset` refuse every such value, declared or not. `seed` and `reset` refuse a `read_only: true` target and a command that names a host off this machine, whatever the target declares. `up`, `seed`, `reset` and `down` take the target's lock exclusively. | `personas` only lists names and reads no target rule. Single-label host names are trusted to be local containers. |
| `ct-env.py` `prove`, `accounts check`, `snapshot save`/`restore`/`delete`, `clock set`/`advance`/`real`, `job` | The same target rules as `up`, and each takes the target's lock exclusively. All but `snapshot delete` (which runs no command and only removes the local snapshot folder) also refuse `run.env` values that point at another host; `prove`, `snapshot restore`, `clock set`/`advance`/`real` and `job` refuse them even when listed under `remote_dependencies`. `prove`, `snapshot restore`, `clock set`/`advance`/`real` and `job` refuse a `read_only: true` target and a data command that names a host off this machine (see [Where data commands point](#where-data-commands-point)). Their commands run only as argument arrays. | `accounts init` and `snapshot list` read no target rule (`init` writes only a git-ignored file); `clock now` and `status` read the clock without holding the lock; an argument-array `run.clock.now` runs only when the lock is free, and only after the same `run.env` host check. Hosts a job or `run.clock.set` reaches through a script or file are not seen; a variable the command itself expands is resolved from `run.env` or refused. |
| `ct.py run`, `ct.py record` (and so every `ct-parallel.py`, `ct-repeat.py` and `ct-run-all.py` attempt) | The target is listed with `confirmed_by` and a `data` of `writable-test` or `read-only`; a flow declared for another `target:` is refused; a `read-only` target, and any target named `production`, needs `read_only: true` on the flow (and `production` needs `data: read-only`); the target named `local` must have a loopback URL; `abuse` and `not_allowed` flows run on `local` only. `ct.py run` also refuses a target URL that names an unset variable, and gives the test that URL as `CT_BASE_URL`. | The URL of a target not named `local` is not checked against this machine. Without `isolation:` on the target, the test gets the whole shell environment; with it, only `ct-env`'s base names, the listed names, the runner's `CT_*` variables and the run's own `PYTHONPYCACHEPREFIX` ([isolation](isolation.md)). |
| `isolation:` on a target (`ct_isolate.py`, inside `ct.py run`) | The test command only: `env` limits its variables on any OS; `sandbox-exec` (macOS) also hides HOME, limits writes and the network, denies the keychain, clipboard and app-launch services, and is checked before each test. | The app, seed and reset steps and outcome probes. With `env-only`, files and network. With `network: unrestricted`, Unix sockets such as SSH agents. |
| `ct-parallel.py` | The above for each flow, plus a shared lock on the target for the whole batch, so `ct-env` cannot boot, seed, reset or stop it mid-batch. | Data isolation between flows that run together: that rests on `serial_group` and each flow's own data. |
| `ct-repeat.py --reset-between` | Only the target `local`; the reset between attempts is `ct-env.py reset`, so it gets every `ct-env` check above. | |
| `ct-run-all.py` | Only the target `local`; stack steps go through `ct-env.py` and flows through `ct.py run`. | |
| `ct-mutate.py` | A `local` target with `confirmed_by` and `data`; `run.reset` only with `data: writable-test`; every flow it runs must declare `target: local`. The test and the reset run in a throwaway copy with a minimal environment. | The target's URL. |
| Outcome probes (`ct_probe.py`, inside `ct.py run`) | When the target's URL (for `local`, `run.base_url` if it has none) is a web address that is not on this machine, every probe is skipped and the flow is not verified. A URL that names an unset variable never reaches the probes: `ct.py run` refuses the run first. `http` probes need a loopback URL and stay on its origin. `command` probes need `data: writable-test` and `confirmed_by`, and get `ct-env`'s minimal environment. | Where a `command` probe's own script connects. |
| `ct.py check` (`ct_quick.py`) | Its own configuration, not `targets:`: `base_url` must be `http://127.0.0.1:PORT`, a port that already answers is refused, the app starts with a minimal environment, and the browser aborts requests that leave that origin. Docker mode adds `--network=none`. | `targets:`, `confirmed_by` and `data`. In local mode the app's own outbound calls are not blocked. |
| `ct-double.py` | Binds `127.0.0.1` by default and warns on any other address. The `/_uf/` endpoints refuse a request that carries an `Origin` header or a `Host` that is not this machine. | Stub routes answer any origin. |
| `ct-dashboard.py`, `ct-hook.py`, `ct-summary.py`, `ct-mcp.py` | Nothing: they run Clickthrough's own checker and scripts and do not contact the product. | |
| `ct-review.py launch`, `ct-evals.py` | Nothing: they run the reviewer or adapter command you give them, not the product. | |

## Seed data

Clickthrough does not generate sample data. The agent writes the seed with the
product's own code (its migrations, model layer, sign-up code or API), so the
data is data the product could have made and passwords are hashed the product's
way. `ct-env.py seed` runs it, `reset_check` checks it, and `ct-env.py prove`
shows that reset restores it. Data written around the product's validation could
pass flows that real users fail. Use fixed values (fixed ids, dates relative to a
fixed start), so a reset, a snapshot and a clock move give the same data every
time.

## Test accounts per role

```yaml
run:
  accounts:                       # persona id -> argument array; exit 0 = signed in with that role
    P1: [python3, clickthrough-tests/stack/check_login.py, admin]
    P2: [python3, clickthrough-tests/stack/check_login.py, member]
```

- `accounts init` fills `clickthrough-tests/stack/env.test` with generated values
  for every persona variable that has none: names ending `_PASSWORD` or
  `_PASSPHRASE` get a random value, names ending `_EMAIL` or `_USERNAME` get
  `<persona>-<random>@example.com` (`--email-domain` to change it). Other names
  (API keys, tokens the product issues) are listed as not generated. A line
  such as `export NAME=` (as in a copied `env.test.example`) counts as no value
  and is replaced. It never overwrites a non-empty value in the file or one set
  in your shell, and prints names only. It refuses outside Git, when the file is not git-ignored, and when it is
  a symbolic link; it writes the file with mode 0600. Load it before `seed`:
  `. clickthrough-tests/stack/env.test`. Addresses at example.com have no real
  mailbox; the stack should still send mail to a local catcher.
- `accounts check` (stack up and seeded) runs each persona's command with
  `CT_PERSONA` set, then again with each of its password variables replaced by a
  random value. Per persona: `signs_in` and `wrong_password_refused`, each
  `yes`, `no`, `cannot tell` or `not run`; results go to
  `.clickthrough/runs/env/<target>-accounts.json`. A variable unset in this
  shell gives `cannot tell`, not `no`. A check that passes with the wrong
  password fails: it does not sign in, or it reads the password from somewhere
  else. A persona with no password variable gets `not run`; `signs_in: yes`
  alone is the weaker result. Exit 1 on any failure; `--require-all` also fails a
  persona with no command. Failure output has `run.env` values scrubbed.
- What it does not do: create accounts (the seed does), check permissions
  (permission flows do), or manage staging or production accounts. It is the
  stack-level check: the account exists after seed or reset and its password
  works. Configured browser `sessions` and flow tests remain the user-flow
  evidence.

## Snapshots

```yaml
run:
  snapshot:
    save: [python3, clickthrough-tests/stack/snapshot_save.py]       # write the data into $CT_SNAPSHOT_DIR
    restore: [python3, clickthrough-tests/stack/snapshot_restore.py] # load it from $CT_SNAPSHOT_DIR
```

- `snapshot save NAME --before-flow F` keeps the state before flow F runs: build
  the precondition, save, then run the flow, and keep the snapshot if it fails.
  `--flow F --run R` keeps the state run R left. A snapshot saved after a run
  holds the state the run left, which is useful for inspecting it, not for
  reproducing it. Without either flag the snapshot is `not tied to a run`.
  `meta.json` records `taken` (`before-run`, `after-run` or `not tied to a run`), the
  product fingerprint, a digest of `run.snapshot`, `seed`, `reset`, `boot` and
  the files under `clickthrough-tests/stack/`, and the sha256 of every file.
  A name is never overwritten; a failed or empty save leaves nothing.
- `snapshot restore NAME` refuses when a stored file changed, is missing or was
  added, and when the loader (the digest above) changed since the save, unless
  `--allow-changed-loader`. A changed product is allowed (after a fix it always
  has changed) and is printed and recorded as `product_changed_since_save`. The
  restore script gets a private copy, so it cannot alter the stored snapshot.
  The data record then says `step: restore, verified: "not applicable"`.
- `snapshot list` (JSON) and `snapshot delete NAME`. Without `run.snapshot`,
  save and restore fail: ct-env will not guess how to copy your data. list and
  delete work on snapshots already saved. All four refuse when a folder on the
  way to a snapshot is a symbolic link.
- Snapshots stay in `.clickthrough/runs/env/snapshots/<target>/` on this
  machine. They hold test data, which can include test credentials: do not
  commit or share them. `ct-prune.py` does not remove them.
- To repeat from a snapshot, restore before each attempt; `ct-repeat.py
  --reset-between` returns to the seed.
- What it does not do: processes, memory, queues in flight, browser storage,
  service doubles, external services or the server clock (the clock record at
  save time is stored as information only). A restore reproduces nothing by
  itself; a new run of the flow is the evidence.

## Server time and scheduled jobs

```yaml
run:
  clock:
    now: "GET /__ct/now"     # or an argument array that prints the time
    set: [python3, clickthrough-tests/stack/set_time.py]   # moves the seam to $CT_CLOCK_TO, or back when it is "real"
    tolerance: 5s
  jobs:
    expire-trials: [python3, jobs/expire_trials.py]
```

The server clock moves only through a seam your product provides: one place its
code asks for the time, with a test-only way to move it that is read only when a
flag passed through `run.env` is set (in the example, `CT_TEST_CLOCK=1`).
Production must never set that flag.

- `clock now` prints host time, the time `run.clock.now` reports (an ISO 8601
  time with an offset, or JSON with a string `now`) and the offset. `GET` is
  loopback only and does not follow a redirect off the machine. `clock now`
  and `status` run without the target's lock, so an argument-array
  `run.clock.now` runs only when no other ct-env command holds the lock;
  otherwise they say `cannot tell`. `status` may run `run.clock.now`.
- `clock set TIME`, `clock advance DURATION` and `clock real` refuse unless both
  `now` and `set` are declared, run `set` with `CT_CLOCK_TO`, then read `now`
  again. `set` and `advance` also refuse a move that is not more than twice
  `run.clock.tolerance` (default 5s), since a clock that did not move would
  then still read as on target. After the move, if the read-back is also close
  enough to where a clock that did not move would be now (for example because
  `set` took a long time, which widens the allowed error), the result is
  `cannot tell` and `seam_reports_target: false`; after `clock real` the record
  then says `moved: cannot tell`. `seam_reports_target: true` means the time the product reports through
  `run.clock.now` moved to the requested time. It does not show that every part
  of the product uses that clock: database defaults such as `NOW()`, libraries
  that read the system time, token expiry checks and the operating system's cron
  may still use real time. Only a flow's outcome shows that. `advance` prints
  the server time in the form `clock_install` takes; install the browser clock
  at that time too, or the page and the server disagree.
- Every move and job run is appended to
  `.clickthrough/runs/env/<target>-clock.jsonl`. `status` shows the recorded
  move and, when the stack is up, `live_offset_s` read from the product now (a
  seam can reset when the stack restarts). After `clock real`, the record says
  `moved: false` only when the read-back shows real time; otherwise it says
  `true` or `cannot tell`, and `down` prints a note. A job's line also holds
  `server_time_before`, the time `run.clock.now` reported just before it ran.
- `job NAME` runs `run.jobs[NAME]` like a seed step (default timeout 120 s; set
  another with `--timeout` before the subcommand). It reports that the job ran
  and its exit code, not what it did.
- What it does not do: move the operating system clock, container clocks or
  remote services; set the server's time zone; or change a configured journey's
  "browser clock only" flag.

## Prove the recipe

`ct-env.py prove` starts from stopped (it refuses when ct-env already has the
stack up, or the port answers) and runs: `up`; `seed` with `reset_check`;
`run.dirty` (an argument array that changes seeded data), after which
`reset_check` must fail; `reset`, after which it must pass; `accounts check`
when `run.accounts` is declared; `clock advance 1d` and `clock real` when
`run.clock` is declared; and `down`, with the port free. It stops at the first
step that fails; without `run.dirty` it goes on, with `reset_restores: cannot
tell`. It always moves the clock back and stops what it started.

Each property in `.clickthrough/runs/env/<target>-proof.json` is `yes`, `no`,
`cannot tell` (a step timed out, or nothing could show it) or `not declared`.
`recipe_checks_passed` is true, and the exit code 0, only when every property is
`yes` or `not declared`. Without `run.dirty`, `reset_restores` is `cannot tell`.
The record holds a digest of the `run:` block, the target, the persona ids and
every file under `clickthrough-tests/stack/` (not `env.test`); `status` shows
`proof.current: false` once any of them changes.

What it does not show: that the recipe works on a fresh machine or in CI (run
`prove` there); that data outliving `down` (a volume) was removed; that
`reset_check` covers the data the flows rely on (`check_discriminates: yes` only
shows that it notices what `run.dirty` changes). Nothing reads the proof to
decide a verdict.

`examples/env-recipe/` is a tested recipe: a standard-library app with roles, a
trial that expires and a test clock seam, whose `run:` block uses every key
above except `run.install` (it installs nothing). `python3 examples/env-recipe/verify_demo.py` runs it end to end, including
a broken job that reads the host clock: the seam still reports the target, and
the trial does not expire.

## Patterns. This pack's tests do not run these

`prove` is how you check yours.

```yaml
# Postgres in a container, seeded through the product's migrations.
run:
  boot: [docker, compose, up, db, web]
  stop: [docker, compose, down]
  seed: [npm, run, db:seed:test]
  snapshot:
    save: [sh, -c, 'pg_dump -Fc "$DATABASE_URL" > "$CT_SNAPSHOT_DIR/db.dump"']
    restore: [sh, -c, 'pg_restore --clean -d "$DATABASE_URL" "$CT_SNAPSHOT_DIR/db.dump"']
```

- libfaketime: wrap `boot` with a timestamp file that `run.clock.set` rewrites.
  It works for dynamically linked processes on Linux; on macOS,
  system-protected and statically linked binaries (Go) ignore it.
- Billing test clocks (for example Stripe's): reuse them rather than rebuild
  them. Your `run.clock.set` or the test advances the provider's test clock with
  a test key named under `remote_dependencies`; ct-env does not call the
  provider and does not check where `set` connects.
- Backdating data in a seed or reset still works, declared with `server_time`
  in configured journeys (`docs/multi-user.md`).
