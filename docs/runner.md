# Running an evidence-backed audit

Install with `bash install.sh both /path/to/project`. Python 3.11+ and PyYAML
are the supported runtime. Installation validates instruction markers before
changes and saves replaced files under `.clickthrough-backups/`. Those backups,
raw runs and bug recordings are private and ignored by Git.

Only one install runs in a project at a time. A second one is refused while the
first is running; a `.ct-install.lock` left behind by an install that stopped is
taken over automatically. On a file system that cannot lock files at all, the
installer says so and refuses, changing nothing.

If the install fails, or is stopped with Ctrl-C or SIGTERM, the files it manages
are restored from the backup and the error names the backup folder. If restoring
itself fails part-way, the error says so and names the backup folder, so the
files can be copied back by hand (`manifest.json` in it lists them).

If `CLAUDE.md` or `AGENTS.md` is a symlink to a file
inside the project, the installer edits (and backs up) that file and leaves the
link as it is; a link that points outside the project or at nothing is refused
before anything changes.

Any other symlink on a path the installer writes is refused before anything
changes: inside `.clickthrough/bin/`, `templates/` or `sandbox/`, inside an
installed skill folder, at `browser-requirements.txt`, `guide.md`, `runs/`,
`clickthrough-tests/`, `.clickthrough-backups/` or `.gitignore`, or at any
folder above them. Every file is copied to a temporary file and renamed into
place, so a link is replaced or refused, never written through, and the
installer cannot change a file outside the project.

`new-run.sh` and `ct-new-run.py` start the run in the nearest folder, from the
current one upward, that contains `.clickthrough/`. Pass `--project` to choose
another.

## Start, inspect and continue

From the product root:

```bash
python3 .clickthrough/bin/ct.py doctor
bash .clickthrough/bin/new-run.sh --mode discover --independent yes
python3 .clickthrough/bin/ct.py status
python3 .clickthrough/bin/ct.py resume
python3 .clickthrough/bin/ct.py recheck
```

`doctor` is the first-run check. It needs only Python, so it still answers
when PyYAML or the install is missing. It prints JSON with a `checks` list,
each entry `{id, ok, required, detail, fix}`, where `fix` is the command or
sentence that puts a failing check right:

- Required, exit 1 when one fails: `python` (3.11 or newer), `pyyaml`,
  `install` (the tools, the guide and the rules block in `CLAUDE.md` or
  `AGENTS.md`), `gitignore` (every line the installer adds to `.gitignore` is
  ignored by git: the run, proof and complaints folders, the install backups
  and lock, `clickthrough-tests/.results/` and the single file
  `clickthrough-tests/stack/env.test`; git is asked, so a later `!` rule that
  un-ignores one fails the check, and only outside a Git repository does the
  installer's line count on its own) and
  `registry` (`flows.yaml` parses).
- Audit stages, reported but never a failure: `inventory` and `coverage`. A
  fresh install has no inventory yet; `next_action` then names the command
  that generates it.
- Browser quick check, optional: `playwright` (the pinned version), `chromium`
  (a downloaded build exists; it is not launched), `docker` (the sandbox image
  is built) and `clickthrough.json` (valid, when present).

`next_action` is the `fix` of the first failing required check, otherwise the
next stage. Every other `ct.py` command exits 2 with the install command when
PyYAML is missing. `ct.py --help` also lists the quick-check commands `init`,
`check` and `verify`.

Run from the product root, or pass `--project DIR` before or after the command
(for `run`, before the `--` that starts the test command); `init`, `check` and
`verify` then work in `DIR` too. In a folder
without `.clickthrough/flows.yaml`, `status`, `resume`, `recheck`, `run` and
`record` exit 2 and name the installer and `--project`. `run` and `record`
refuse, with exit 1 and the step to take, a flow that is not registered, a
target that is not declared and a run ID that does not exist.

Keep the run ID: the last part of the folder `ct-new-run.py` (or `new-run.sh`)
prints. `.clickthrough/runs/CURRENT` holds the latest run ID. `ct-review.py` uses it
as the default run for `packet` and `status`; no other tool reads it, and
`--run-id CURRENT` names no run. `ct-new-run.py --keep-current` (used by
`ct-watch.py`) creates a run without moving it.
All seven modes are accepted: review, auto, discover, continue, update, fix,
recheck. Starting a run never executes tests or changes the product.
`status`, `resume` and `recheck` list in `next_flows` every flow that has not
passed, plus every flow marked `pass` whose receipt is stale, missing, altered
or whose declared probes did not pass. Those passes are also named in
`untrusted_passes` (flow id to reasons), `stale_flows` and `evidence_problems`.
`recheck` also prints `reused_receipts`: passes whose receipts are still valid,
which it does not rerun. A changed product makes every receipt stale, so
`recheck` then lists every flow. It does not silently narrow a full release
verdict to changed files.

Generate inventory after preparing test tooling and before starting the test run:

```bash
python3 .clickthrough/bin/ct-inventory.py --json --out .clickthrough/inventory.json
# Optional: merge a locally exported OpenAPI document or runtime route list.
python3 .clickthrough/bin/ct-inventory.py --runtime routes.json --json --out .clickthrough/inventory.json
```

The runtime JSON is either OpenAPI `paths`, or `{ "items": [{ "kind": "route",
"what": "GET /orders", "where": "runtime:1" }] }`. No URLs are fetched.
The HAR files of the runs (under `.clickthrough/runs/`) and any given with
`--har FILE` add the endpoints they show as observed entry points, with the
differences from the scan both ways; traffic that shows an entry point the saved
inventory does not list makes it out of date
([API from traffic](api-from-traffic.md)).
Review scan diagnostics, mounted routes, dynamic registrations and the product's
menus/docs. Then record the review with `ct-approve.py inventory --by WHO --notes
WHAT`: it writes `inventory_review` in flows.yaml with the reviewer, date, notes
and the reviewed entry points' `items_sha256` and `items_count`. The gate keeps
it current while the entry points stay the same and asks for a new review
("inventory review is stale") when one is added, removed or renamed. An
inventory written by another version of `ct-inventory.py` (its `scanner_sha256`
differs, or an older one has none) is out of date until it is regenerated, so
routes a newer scanner finds reach the review. This is a
recorded review assertion, not an automatically proven claim of completeness. Catch-all coverage globs are refused.

## Execute one flow

Declare a reviewed target in flows.yaml, including `name`, `data` and
`confirmed_by`. Target checks are procedural guards, not network isolation:
verify the product's database, email and storage settings before running it.
`data` must be `writable-test` (the test may write test data there) or
`read-only`. The rules follow the data, not the name: on any target with
`data: read-only` only a flow that declares `read_only: true` runs, and
production must be `data: read-only`. The target named `local` means this
machine: when its `url` (else `run.base_url`) is an http(s) URL, its host
must be `localhost`, `127.0.0.1` or `::1`. Security/attack variants are
local-only. `run` and `record` refuse all of these before anything runs, and
so does a direct caller of `ct_record.record`.

By default the test gets the whole shell environment, your files and the
network. An `isolation:` block on the target gives it only the variables you
list (any OS) and, on macOS with `sandbox-exec`, hides your home folder, limits
writes and the network, and is checked before each test. It is declared in
flows.yaml, so it is as strong as the review of that file. See
[isolation](isolation.md).

The test is told where it runs: `ct.py run` sets `CT_TARGET` to `--target`
and `CT_BASE_URL` to the target's `url` (else `run.base_url` for `local`),
with `$NAME` expanded from the environment, replacing any inherited values;
with no URL declared, an inherited `CT_BASE_URL` is removed. A URL that names
an unset or empty variable (also inside a longer URL, such as
`https://$HOST/app`), or expands to nothing, is refused. Outcome probes read
the same expanded URL, by the same rule (no `run.base_url` for a target other
than `local`). A `local` URL must be on this machine however it is written
(`HTTPS://`, leading space, `//host`); one with a backslash or a control
character anywhere, the scheme included, is refused, since a browser would read
another host there (`https://a.example\@127.0.0.1/` goes to a.example, and a
browser drops the tab in `ht<TAB>tps://a.example`). The receipt records the URL as declared
(unexpanded) in `environment.base_url`. For a staging or production run,
`run` and `record` accept `--deployed-revision REV`, the revision the
deployed target is said to run; it is recorded as
`environment.deployed_revision` exactly as stated, and the gate repeats it
without verifying it. A local run refuses it: the receipt already binds the
checkout's content.

The test must write a nonempty JSON array to `CT_ASSERTIONS_FILE`:

```json
[{"expected":"Created item survives reload","observed":"Item 42 visible after reload","passed":true,"case_ids":["S001-C01"],"check_ids":["Q01"]}]
```

Generate these observations in the test from actual assertions, never from a
prewritten success fixture. Use `CT_EVIDENCE_DIR` for screenshots, transcripts,
traces or video. The runner captures command output and hashes the artifacts.
When the command runs Playwright Test (`npx playwright test FILE` and the other
forms below), `ct.py run` also adds a hook to the test's `NODE_OPTIONS` that
records every browser context on video, with sensitive fields blurred while it
is recorded, and writes a step timeline next to it in `CT_EVIDENCE_DIR`; the
receipt hashes and links both ([video](video.md)). Whether the command is bound
is decided from your shell's environment before the hook is added.

```bash
python3 .clickthrough/bin/ct.py run --flow F001 --run-id RUN_ID \
  --target local --environment 'local stack v1, seeded tenant A' --update \
  --timeout 300 -- python3 clickthrough-tests/F001.py
```

A flow that declares `target:` gets a receipt only from that target: `run` and
`record` refuse any other `--target` before anything runs, so a flow declared
for staging cannot be marked passed by a local run. A flow declared `target:
code` is checked by reading code and gets no receipt. A flow that declares no
target runs on whichever declared target `--target` names. `ct-parallel.py`
starts each flow through `ct.py run`, so it reports such a flow as refused and
runs the others.

### Commands that count for a flow's test file

The command must run the flow's `test_file`, and the check is an allow-list:
naming the file is not running it. A command is bound only when it has one of
the shapes below and every word in it is accounted for. No shell is parsed, so
`bash -c '...'`, `cd`, `make` or a script that dispatches by flow id is never
bound.

| Runner | Shape | Accepted options |
| --- | --- | --- |
| The test file itself | `FILE [args]` | anything after the file goes to the test; the `#!` first line must name Python (`/usr/bin/env python3`, a Python in `/usr/bin` or `/bin`, or the interpreter running `ct.py`) and may give only the options the Python row accepts, no script before the test file; `env` there may take only `-S`, set only what a leading `env` may, and the line may hold no `$` or `\` |
| Python | `python3 FILE [args]` (any `python`/`pypy` name) | `-B -u -q -b -bb` before the file (not `-O` or `-OO`, which strip `assert` statements, and not `-E` or `-I`, which make Python ignore the run's own bytecode cache folder) |
| pytest | `pytest FILE`, `python3 -m pytest FILE` | `-q -v -x -l` (also clustered, `-qx`), `--quiet --verbose --exitfirst --showlocals --no-header --strict-markers`, `--tb STYLE`, `--color yes/no/auto`, `--durations N`, `--timeout N`, `-n N`, `--numprocesses N`, `--maxfail N`, `--junitxml PATH`, `-c PATH` (its configuration file), and exactly `-p no:cacheprovider` |
| unittest | `python3 -m unittest FILE` or its dotted module name (not when another file would be imported for it, or an ignored `__init__` file first: see below) | `-v -q -f -b --locals` and their long forms |
| node | `node FILE [args]`, `node --test FILE` | `--no-warnings --enable-source-maps --trace-uncaught --trace-warnings`; with `--test`: `--test-reporter` (built-in), `--test-reporter-destination PATH`, `--test-timeout N`, `--test-concurrency N` |
| Playwright | `playwright test FILE` | `--headed --quiet -x`, `--browser NAME`, `--project NAME`, `--workers N`/`-j N`, `--reporter` (built-in), `--timeout N`, `--max-failures N`, `--trace MODE`, `--output DIR`, `--config PATH`/`-c PATH` |
| Jest | `jest FILE` | `--ci --verbose --silent --colors --runInBand -i --detectOpenHandles --forceExit --no-cache --json`, `--maxWorkers N`/`-w N`, `--testTimeout N`, `--reporters` (built-in), `--outputFile PATH`, `--config PATH`/`-c PATH` |
| Vitest | `vitest run FILE` | `--silent`, `--reporter` (built-in), `--testTimeout N`, `--maxWorkers N`, `--outputFile PATH`, `--config PATH` |
| Mocha | `mocha FILE` | `--exit --colors --no-colors --bail -b --full-trace`, `--reporter`/`-R` (built-in), `--timeout N`, `--config PATH` |
| Cypress | `cypress run --spec FILE` | `--headed --headless --quiet`, `--browser NAME`, `--reporter` (built-in), `--config-file PATH` |
| Bun | `bun FILE`, `bun test FILE` | `bun test`: `--timeout N` |
| Deno | `deno run FILE`, `deno test FILE` | `-A --allow-all -q --quiet` |
| RSpec | `rspec FILE`, `bundle exec rspec FILE` | `--color --no-color --force-color -b --backtrace --fail-fast`, `--format`/`-f` (built-in), `--out PATH` |
| Go | `go test ./DIR` (the test file's folder) or `go test FILE`, for a `*_test.go` file | `-v -race -failfast`, `-count N`, `-timeout D` |
| Shell and others | `bash`/`sh`/`zsh FILE [args]`; `ruby`, `perl`, `tsx`, `ts-node FILE [args]` | `-e -u -x` (also `-eux`) for the shells; none for the others |
| Quick check | the installed `ct.py check` whose configuration (`--config`, default `clickthrough.json`) is the test file | its own options, spelled out; no `--project` |

Programs are named without a path (`python3`, `pytest`, `npx`, `env`): a
program given with a path (`./python3`, `bin/pytest`, `/usr/bin/env`, any word
with a `/`) is whatever that file does, so it does not bind. The one exception
is the interpreter running `ct.py` itself, which the receipt names as
`ct_interpreter`. `python3 -m pytest` and `python3 -m unittest` do not bind when
the project root holds a `pytest.py`, `unittest.py` or a folder of that name:
Python puts the working folder first on its path, so that file would run
instead of the runner. Run `pytest FILE` then, or rename the file.
`python3 -m unittest` imports the test by its dotted name from the project
root (`clickthrough-tests/F1.py` is `clickthrough-tests.F1`), so it does not
bind when Python would import another file in its place: a package folder of
the test's name (any folder of that name for the dotted form, one holding an
`__init__` file for FILE), an extension module of that name
(`F1.cpython-311-darwin.so`), or a module file named like a folder on the way
(`clickthrough-tests.py`). Nor does it bind, or a pytest run, when a folder
from the project root to the test holds an `__init__` file (and, for pytest, a
`conftest.py`, also at the root) that no hash covers because Git ignores it:
the runner runs it before the test. One a submodule or nested repository
tracks (or does not ignore) is covered, since the product fingerprint hashes
that repository; one its own Git ignores is not. Names are compared in any case.
When Python runs the test file itself (the Python row, or a test file whose
first line names Python), the run binds only when that file is Python source
that the Python running `ct.py` parses, under a name not taken for JavaScript or
a style sheet (`.js`, `.ts`, `.css` ...): the receipt reads the test's imports
from that source. Compiled bytecode (`F002.pyc`, also without an extension),
an archive (`.pyz`), syntax newer than the Python running `ct.py`, a test file
larger than 4 MB (the most the import reading reads), or a Python test named
`F002.js` leaves the run unbound, since what it imports would be in no
hash. Give a Python test a `.py` name and its source. Any Python file the
import reading reads for the run (the test file, run by Python or by pytest or
unittest, and every file it reaches) must be UTF-8 text (a byte order mark is
fine) with LF or CRLF line endings, in the coding Python reads it in: a CR not
followed by LF or bytes that are not UTF-8 leave the run unbound, and the
reason says to save that file as UTF-8 with LF or CRLF line endings. So does a
coding line naming another encoding than UTF-8 (`# -*- coding: latin-1 -*-`,
`# vim: set fileencoding=ascii :`) or one Python does not know, whatever the
file's bytes are, and the reason then says to change that coding line to
`utf-8` or remove it. A coding line is what Python itself takes for one: a
comment in the first line, or in the second after a blank or comment first
line (`tokenize.detect_encoding`); `coding:` in a docstring or in code is
text and changes nothing.
The gate reads those files again, so this holds for a receipt an older runner
wrote too. The gate checks the
command again with the Python running `ct-check.py`, so a test in syntax newer
than that Python (a 3.12 f-string under a 3.11 gate, while CI runs 3.12) is
CANNOT TELL there although `ct.py` bound it: the reason names that Python's
version, and the runner, the gate and its verdict say to change the Python
running Clickthrough, not the test. Run `ct.py` and `ct-check.py` with the
Python the tests use.

Wrappers: `npx`, `pnpm`, `pnpm exec`, `yarn` and `bunx` in front of
Playwright, Jest, Vitest, Mocha or Cypress; `uv run`, `poetry run` and
`pipenv run` in front of pytest or Python; `bundle exec` in front of RSpec.
A wrapper takes no options of its own. A leading `env NAME=VALUE ...` may set
only `CI`, `FORCE_COLOR`, `NO_COLOR`, `TZ`, `LANG` and `LC_*`. It may not set
the `CT_*` variables: they would override what the runner tells the test, such
as its target, its URL or where its assertions go.

A runner's `--config PATH` (Cypress: `--config-file`; pytest, Jest and
Playwright: also `-c PATH`, which `ct-adopt.py wrap` writes for a configuration
outside the root) must be a file of the
project whose content a receipt binds: product content (in the product
fingerprint) or a shared test helper under `clickthrough-tests/` (in
`test_support_sha256`). A configuration outside the project, or ignored by
Git, does not bind.

Everything else leaves the command unbound, including:

- an option not in the table, or a cluster of short options not all in it;
- `-`, `-s` or `-c` (a program from standard input or from the command line);
- `-r`, `--require`, `--import` or `-p PLUGIN` (code loaded before the test);
- name, tag or line filters and collection changes: `-k`, `-m`, `-t`,
  `--grep`, `--lf`, `--sw`, `--collectonly`, `-o`, `FILE::test`, `FILE:12`;
- an `@argsfile`, a second test path, or the test file given as the value of
  an option;
- a reporter given as a path, which is code the runner loads.

`ct.py run` also does not bind a run when its own environment sets a variable
that loads other code before the test, or changes what it checks: `BASH_ENV`,
`ENV`, `ZDOTDIR`, `NODE_OPTIONS`, `NODE_PATH`, `PYTHONPATH`, `PYTHONSTARTUP`,
`PYTHONHOME`, `PYTHONUSERBASE`, `PYTHONPLATLIBDIR`, `PYTHONEXECUTABLE`,
`PYTHONOPTIMIZE` (it strips `assert` statements), `PYTHONINSPECT`,
`PYTHONWARNINGS` when a filter names a warning category by a dotted path (Python
imports that module at start), `PYTEST_ADDOPTS`, `PYTEST_PLUGINS`, `RUBYOPT`,
`RUBYLIB`, `PERL5OPT`, `PERL5LIB`, `PERLLIB`, `JAVA_TOOL_OPTIONS`,
`_JAVA_OPTIONS`, `JDK_JAVA_OPTIONS`, `GOFLAGS`, `LD_PRELOAD`, `LD_AUDIT`,
`DYLD_INSERT_LIBRARIES`, `DYLD_LIBRARY_PATH` or `DYLD_FRAMEWORK_PATH`. The
receipt records why as `binding_problem` and the variables in
`inherited_code_loading_env` (whatever else is wrong with the command), the
runner warns to unset the variable, and the gate answers `CANNOT TELL (passes run in an environment that
sets PYTHONWARNINGS, which can load other code before the test: F1; rerun them
with that variable unset)`. The test is started with no standard input. Left out on purpose: `LD_LIBRARY_PATH`, which many CI images and conda
environments set, and `PYTHONIOENCODING` and `PYTHONBREAKPOINT`, which load no
test code on their own; refusing them would unbind ordinary setups.

Python loads compiled bytecode from `__pycache__` folders, which are not
product content, so a `.pyc` there could change what runs without changing any
hash. `ct.py run` gives the test (and its command probes) a fresh, empty
`PYTHONPYCACHEPREFIX` folder of the run's own, replacing any inherited one, and
removes it afterwards. When the inherited `PYTHONPYCACHEPREFIX` (or `-X
pycache_prefix`) is a folder inside the project, `ct.py` itself writes no
bytecode (its own imports would otherwise write `.pyc` files there, changing the
product fingerprint under the run, which then aborted as stale) and takes the
variable out of the environment of the programs it starts. Python writes the
bytecode of its own start-up modules there before `ct.py` starts, so start the
run (`new-run.sh`) with the same environment as `ct.py run`. A program the test starts with an environment of its
own (a product started with only `PATH` set) does not get that folder, so
before the test `ct.py run` also deletes the compiled files in the project's
`__pycache__` folders: every `.pyc` Git ignores or does not track, except, in a
product folder, an untracked one Git does not ignore in a `__pycache__` folder
Git tracks files in (the folder name compared in any case), which the product
fingerprint covers. An untracked `__PYCACHE__` folder Git does not ignore is
tool output like `__pycache__`, not product, so it is cleared. In the tests folder
and Clickthrough's own folders only the compiled files Git tracks are kept. Names
are matched in any case (`__PYCACHE__`, `.PYC`), since a filesystem that ignores
case (the macOS default) opens one for the other; a file Git tracks stays even
when its folder or name on disk is in another case than Git's index holds. A `__pycache__` that is a link,
or a linked compiled file in one, is removed (the link only, not what it points
at), since the files behind it are in no hash; a link Git tracks or the product
fingerprint covers refuses the run, so make it a plain folder. Python writes them
again from the source. Either way Python compiles the source the receipt hashed. A
file it cannot delete refuses the run, and the message names its folder: delete
the files or the `__pycache__` folder (Python writes it again), with the rights
of the user who owns it when that is another one, such as a folder a container
wrote through a bind mount (`sudo rm -r app/__pycache__`), or make them
writable by you, then run again. When the file is in a Python environment
installed inside the project (a folder holding `conda-meta/` or `pyvenv.cfg`,
such as `conda create -p ./env`), the message says to move that environment
out of the project, or make its `__pycache__` folders writable, instead. Only
`.git`, `node_modules`, `.venv`, `venv`, `site-packages` and `__pypackages__`
(PDM) folders are skipped, by name: a `pyvenv.cfg` file does not keep a folder
out. A submodule or nested repository counts with its
own Git, so nothing it tracks is deleted. A compiled file that is left (one
Git tracks, or one the product fingerprint covers) is read before the test, and
Python run with `-E` or `-I` (or a program the test starts) loads it in place
of its source, so the receipt records in
`test_imports`, with its hash, each one for a module the test imports (in the
tests folder or outside it), and for a flow with a failure on record a new or
changed one is held like a changed helper. `python3 -E` and `python3 -I` ignore every
`PYTHON*` variable, that one included, and would read an in-tree `__pycache__`
written while the test runs, so a command with either does not bind, and
neither does a test file run as its own program whose first line (`#!/usr/bin/env
-S python3 -I`) gives an option the `python3 FILE` shape does not accept (drop
the option, or use `-B`, which only stops Python writing bytecode). An `env` on
that first line may take only `-S` and set only the variables a leading `env`
on the command line may: `#!/usr/bin/env -S PYTHONPYCACHEPREFIX=.cache/py
python3` would replace the run's own folder, and `env -u` or `env -i` would drop
it, so those do not bind either. A test file run as its own program whose
first line does not name Python (`#!/bin/sh`, or no `#!` line) does not bind,
and neither does a Python test file run by a shell (`sh F1.py`, or a file of any
name that reads as a Python program): such a file may start Python again with any option or variable
(`exec python3 -E "$0"`), which the gate cannot check, so its pass counts as
CANNOT TELL. "Reads as a Python program" is judged with the grammar of the
Python running `ct.py`, and a file of bare words only (`true`, `ls`) does not
count. A shell test (`bash`/`sh`/`zsh FILE`) that holds `python`, `pypy` or
`pytest` anywhere, in any case and in any word (`python3`, `/usr/bin/pypy3`,
`python3.13t`, `python.exe`, `ipython`, a `PYTHON*` variable, a folder such as
`python/tests/`, a test id such as `test_login[python]`, a case name, a
comment or an `echo` alike), the `py` launcher or `py.test` as a word of its
own, or `pycache`, does not bind: Python started from it may be given options or
variables (`-E`, `-I`, `-X pycache_prefix=DIR`, `PYTHONPYCACHEPREFIX`) that
make it read code no hash covers, and no reading of shell lines tells soundly
whether it is (text can become a command in many ways: `printf -v`, a function
named `echo`, a block piped to `bash`). The reason says to take those words
out of the test file, or to run a Python test with `python3`. The one
exception is a wrapper `ct-adopt.py wrap` writes, kept exactly as it writes it:
the gate reads the test, case and ids back from its runner and report lines,
writes the wrapper again, and binds the file only when the two are the same
text (the comment line naming the test may differ, since the shell never runs
it). Line endings count: a wrapper checked out with CRLF, or one without a
line break at its end, is not that text, and the reason says to fix its line
endings. The installer writes `clickthrough-tests/.gitattributes`
(`*.sh text eol=lf`, unless the folder already has a `.gitattributes`), so
Git keeps the wrappers at LF in a checkout with `core.autocrlf`. A comment that says the file was generated does not count by itself. A
wrapper written by hand for a runner `wrap` does not handle (Mocha, Node's
built-in runner) binds when it is that same text with only its comment line
and its runner line changed, the runner line names no Python (none of the
words above), and the program it runs (its first word after `NAME=VALUE`
words) is one of `npx`, `node`, `bun`, `deno`, `mocha`, `jest`, `vitest`,
`playwright`, `cypress`, `go`, `bundle`, `rspec`, `ruby`, `tsx` or `ts-node`
by name, none of them a Python program ([existing tests](existing-tests.md)); a
runner line that runs `pytest`, `behave` or a program given with a path does
not bind, since a Python program loads code no hash covers (a Git-ignored
`conftest.py`) that the gate does not check behind a hand-written line. Any
other edit makes it a shell test like any other. A wrapper `wrap` writes binds only as
the command it wraps would bind run on its own, with no case and no report
(`python3 -m pytest FILE`, `npx playwright test FILE`, `npx jest FILE` ...),
and what that command's test file loads as Python is read as for that command.
So an adopted pytest wrapper does not bind when `python3 -m pytest FILE` would
not: a `pytest.py` in the project root, a Git-ignored `conftest.py` or
`__init__` file in the folders from the root to the test, a path that is an
option (`-pevil`), a folder or `.` as the path (pytest then loads every
`conftest.py` below it, which is not read), or a test file that is not UTF-8
text each leave it unbound. The receipt's test hash covers only the wrapper, so
the test it runs must also be one regular file the receipt hashes: a file inside the project, reached
through no link, that the product fingerprint or the helper hash covers (for
Go, every Go file in the package folder). A wrapped test that Git ignores, or
one outside the project, leaves the run unbound, since it could be weakened
and put back without a trace. An adopted Playwright or Jest test whose path or case name holds
"python" binds through its wrapper. For Jest, Vitest, Playwright, Cypress,
RSpec and Go, neither the wrapper nor the plain command reads the files the
runner loads on its own (its setup files, plugins and configuration beyond the
one named); see "What binding does not prove". A
polyglot in newer syntax holds its own `python` word and is refused the same
way. Limit: a Python started without such a word in the file (`PY=pyth""on3;
$PY ...`, `uv run x.py`, a helper whose first line names Python, a script the
test runs with `.` or `source` that names Python, since only the test file
itself is read), and a test
in any language that starts Python with options of its own from code
(`subprocess.run([sys.executable, '-X', ...])`), are not seen; see "What binding
does not prove". Run a Python test with `python3 FILE` or give it a Python first line.
A test in another language whose first line names its runner (`#!/usr/bin/env
bash`) binds as `bash FILE`, which the warning names. The runner's warning and
the gate say what to change as the reason does: the test file's first line when
the reason says to change that line (to `#!/usr/bin/env python3`, or to run the
file as `python3 FILE`), the command when a first line naming bash, node or
another runner says to run the file with it, either when the first line names
no runner the gate knows, the test file when it is not something the gate can
check (not Python source, or a shell test that names Python as above), the
files it names when a file the test loads as Python is to be saved as UTF-8
with LF or CRLF line endings or when a file `python3 -m unittest` or pytest
would import in place of the test, or run before it, is to be renamed, removed
or tracked, and the Python running Clickthrough when that
Python cannot parse the test file. The
verdict names every one its flows' reasons say, none dropped. The Stop hook
says to change what the gate says to change (the command, the test file's
first line, the test file, the files it names, or the Python running
Clickthrough).
The kernel runs the program that line names with its words and then the test
file, so a word there that is not an option (`#!/usr/bin/env -S python3
.cache/run.py`) is the script Python runs, and the test file only its
argument: that does not bind. Nor does an interpreter or `env` given with a
path outside `/usr/bin` and `/bin` (or with no path, which the kernel looks
for in the working folder), unless it is the interpreter running `ct.py`; after
`env`, a Python name without a path is looked up on `PATH` as on the command
line. `env -S` expands `${NAME}` and reads `\` escapes into words the gate does
not see, so a first line with `$` or `\` after `env` does not bind.
`ct-repeat.py`, `ct-parallel.py` and
`ct-run-all.py` run through `ct.py run`; `ct-mutate.py` does the same in its
copy. A compiled file outside `__pycache__` is still importable, and Python
may load it instead of a hashed source: a folder that holds only
`__init__.pyc` is a package found before a `.py` module of the same name, an
extension module (`.so`, `.pyd`) is found before the `.py`, and a sourceless
`.pyc` needs no source at all. Git often ignores these (`*.py[cod]`), so they
can be in no product hash. The same holds for a source file Git ignores: a
package folder holding a plain `__init__.py` is found before a hashed `.py`
module of the same name, in `clickthrough-tests/` (the shared-helper hash
leaves ignored files out) or outside it. The receipt records each such file Python may load
for a module the test imports, compiled or an ignored source (and follows what
an ignored source imports), in the folders the import reading looks in (the
test's folder, the project root and the folder of each file it reaches), in
`test_imports` with its hash; for a flow with a failure on record a new or
changed one is held like a changed helper (docs/approved-rules.md). Limit: one
in a folder the test adds to `sys.path` that the reading does not see is not
recorded.

### What binding does not prove

Binding is an aid to honesty, not a security boundary: it keeps a pass from
standing for a file that did not run by mistake or by an easy shortcut. It
does not prove any of the following, and the gate accepts them as limits:

- a fully consistent forged receipt: one written by hand so that every field,
  hash and file agrees;
- which executable a program name resolves to: a `python3` or `pytest` earlier
  on `PATH`, in the project, in `node_modules/.bin` or in `.venv/bin` is
  trusted by name and is not hashed (`npx` may also download a runner);
- files a runner loads on its own that Git ignores, such as a
  `sitecustomize.py`, a `conftest.py` pytest finds elsewhere than in the
  folders from the project root to the test (an ignored one there, or an
  ignored `__init__` file, leaves the run unbound, above, also behind an
  adopted pytest wrapper), or the setup files and plugins of Jest, Vitest,
  Playwright, Cypress or RSpec, run directly or through an adopted wrapper:
  they are in no receipt hash, so they can change what
  ran and change again afterwards. The same holds for what a program the
  test starts (the product itself) loads: a Git-ignored module or package, or
  a compiled file outside `__pycache__`, is recorded in `test_imports` only
  when the test itself imports it;
- a runner configuration that is hashed but narrows which tests run, and
  variables a test sets for itself, or options it gives a program it starts
  (`-X pycache_prefix=DIR` makes a Python the test starts read compiled files
  from a folder no hash covers); a shell test that names Python anywhere does
  not bind (above), nothing else is checked. Only the shell test file itself is
  read for that word: a script it runs with `.` or `source` (a shared
  `clickthrough-tests/lib.sh` that runs `python3 -X pycache_prefix=DIR`) is
  not, so a run through it binds. Keep Python out of sourced shell helpers.

The enforcement for all of these is review: the CI guard (`ct-guard.py`
against a trusted base, the `protected-paths` job of `templates/ci-github.yml`)
plus required reviewers on the pull request, as described in
[approved rules](approved-rules.md#what-this-does-not-protect-against).

An unbound command is not an error. `run` still runs it and records the
result, and a failure still counts. It warns, naming the word that kept the
command from binding, and records `test_file_in_command: false`. Such a pass
does not count, since it would be another file's outcome under this flow's
test. If one suite command runs every flow's test without naming the file,
pass `--suite-command`: the receipt records `suite_command: true` (only for a
command that does not name the test file; never for an inherited variable,
which the gate checks first, so `--accept-suite-command` never covers it). Such a pass
still does not show that the flow's own test ran, so by default the gate
answers `CANNOT TELL (N of M passes ran a suite command that does not name the
flow's test file, ...)`. `ct-check.py --accept-suite-command` lets them count
toward a READY that names them, except for a flow with an executed failure on
record (on any product) or one that proves a bug marked fixed: there a test
that stopped running would hide a failure, so the verdict stays
`CANNOT TELL (suite-command passes of flows with a failure on record or a fixed
bug, which --accept-suite-command does not cover: ...)` until the flow passes
from a command that names its test file. The gate reads the recorded command
itself, so a pass whose command is not bound and is not a declared suite
command gives `CANNOT TELL (passes from a command that does not run the flow's
test file: ...)`. When the command does name the test file but in a form the
gate does not bind (an option such as `python3 -I`, a shape not in the table),
the runner warning and the verdict give the reason and say to change the
command as it says, not to name the file or pass `--suite-command`:
`CANNOT TELL (passes from a command that names the flow's test file in a form
the gate does not bind: F1 ('-I' is not an accepted option of python3 before
the script: ... drop it, or use -B); change the command as that says and rerun
them)`. `--json` lists them in `command_not_running_test_file`, those left
unbound only by an inherited variable also in `environment_unbound`, and
declared suite-command passes in `suite_command_passes`. `ct-summary.py --run`
and `ct-github.py` pass `--accept-suite-command` on to the checker.

The runner sets `CT_FLOW_ID` to the `--flow` value for the command, replacing
any inherited value, so a test that covers several journeys can check that it
is recording the one the receipt names.

Arguments after `--` are executed as an argument vector, without a shell. For a
shell pipeline, explicitly invoke `bash -c`. `--artifact PATH` attaches another
project-relative file. Without `--update`, the command prints the registry patch
for the lead to review. With it, the flow is updated; a failure still needs
triage, classification and a bug-register entry. A failed test is not automatically
proof of a product defect. Independent verification remains required.

Receipts bind the result to product content, test hash, run metadata,
environment, command, observations and artifact hashes. Product/test changes
or altered artifacts invalidate the receipt. The Git revision is recorded for
reference; committing unchanged files does not invalidate a receipt. In a Git
repository every tracked or un-ignored file outside the audit folders is product
content. The audit folders (`.clickthrough/`, `clickthrough-tests/`, `.agents/`,
`.claude/` and the older `.userflow/`, `userflow-tests/`) are left out only at
the project root: a folder of the same name deeper in the tree, such as
`src/.agents/`, is product. So is `.mcp.json` anywhere but the project root
(agent configuration written when an MCP server is registered for the project;
one deeper in the tree, including at the root of a nested repository or
submodule, counts). Tool caches a test run writes are not product either,
unless Git tracks them: `.pytest_cache`, `__pycache__` (in any case, such as
`__PYCACHE__`, which a filesystem that ignores case opens for it), `.ruff_cache` and
`.mypy_cache` anywhere, `node_modules/.cache`, and Playwright's `test-results/`
and `playwright-report/` at the project root only (a folder of that name deeper
in the product counts). Once Git tracks a file in such a folder, the folder is
product, and a new untracked file in it counts too. Without Git they are
skipped the same way. Every file is hashed byte for byte, line endings
included (test files, shared helpers and the product alike): a change that
only converts line endings is a change, since it can change what runs (a shell
reads a CR as part of a word, so `unset ok` followed by CRLF unsets nothing).
A checkout whose line endings differ from the one that ran (`core.autocrlf`
on another machine, which Git for Windows turns on by default) reads as
changed since the run, even when `git status` is clean, and the committed
`inventory.json` pins the product fingerprint, so one inventory matches only
one kind of line endings: regenerating it in each checkout does not help once
both kinds are in use (the gate's "inventory is stale" error says so). Keep
every checkout's line endings the same:

```bash
printf '* text=auto eol=lf\n' >> .gitattributes
git add .gitattributes && git add --renormalize . && git commit -m "Keep LF line endings"
git rm --cached -r -q . && git reset --hard   # with no uncommitted changes: checks every file out again
```

The last line matters: adding the rule does not rewrite files already checked
out with CRLF. The rule is itself a product change, so then regenerate and
reconcile the inventory once, commit it, and rerun the flows; the same
inventory and a rerun then hold in a checkout with `core.autocrlf` and one
without. Git-ignored runtime data is not part of the product fingerprint;
describe the dataset, services and stubs in the environment. A run that times
out, crashes or writes no valid assertions is recorded as a failure, and with
`--update` it replaces any earlier pass.
The assertions the test wrote stay next to the receipt in `assertions.json`,
hashed among its artifacts, and `output.txt` ends with the command's exit
code. The gate and `ct-history.py` compare `result.json` with both: the runner
only copies the test's assertions (dropping a `not_checked` outcome the quick
check did not report), replaces an unusable file with one failed assertion
that has only `expected`, `observed` and `passed`, and appends assertions with
`source: "runner"` and, when every assertion passed but the command did not
exit 0, the failed exit-code assertion (again with only those three fields).
Every field of the test's own assertions is compared, so `case_ids`,
`check_ids`, `flag` and `outcome` edited in `result.json` show as well. The
runner's own assertions are compared with what the runner recorded: probe
results with the hashed `probes.json`, which `outcome_checks` must equal
(`docs/outcome-checks.md`), and trace-rule results with the rules recomputed
against the trace file in the receipt folder, which `trace_checks` must sum up.
The status must be the one the exit code and assertions make. Any other
difference, or an exit code other than the one `output.txt` records, makes the
receipt invalid evidence: an error for the flow's current receipt, and never a
pass in the history. A failing receipt edited this way still counts as a
failure, because its `assertions.json` says so. Deleting a file does not skip
the comparison: `ct.py run` always hashes `output.txt`, always keeps
`assertions.json` unless the test wrote none (which it records as exactly one
failed assertion, with no `outcome`), and keeps `probes.json` with every
receipt that has probe results, so a receipt whose folder lacks one of them,
or whose artifacts do not list it, is invalid evidence too. Dropping the probe
assertions together with `outcome_checks` does not skip the probe comparison
either: a `probes.json` the runner wrote (`checked_by: runner`) in the receipt
folder is compared whatever `result.json` says, so a test should not write a
file of that name and shape itself. `ct.py run` also writes what it checks
itself into `output.txt`, right after the `Command:` line and before the test
writes anything: one line with the trace rules file, trace file and rules hash
when the flow declares `trace_rules`, one line when probes run, and always a
last line, `Clickthrough: the test output follows`, after which the test's own
output starts. Runner lines count only when that last line follows them, so a
test that prints a runner line itself (its output comes after the end line)
does not make its run look checked. The test's output is appended to
`output.txt`, so seeking its stdout back to the start writes after the runner's
lines too; and after the test exits `ct.py run` checks that the file still
starts with exactly the lines it wrote. A test that rewrote them (by opening
`output.txt` by path, for instance) gets them written again, with
`Clickthrough: the test rewrote the runner lines above; ct.py run wrote them
again` before the end line and everything the file held kept after it, and its
run is recorded as a failure (`the runner lines in output.txt stay as ct.py run
wrote them`), which `result.json` must keep: dropping it, or adding it to a run
whose `output.txt` does not say so, makes the receipt invalid evidence. A file
the runner sees changed again while it hashes it is not accepted as a result.
When the flow declares `trace_rules`, the last line `ct.py run` writes to
`output.txt`, after the trace-rule check, records the sha256 of the trace
bytes it checked the rules against (the trace is read once, so the bytes
checked are the bytes hashed), or `null` when there was no regular file to
read (none written, a folder, a link), and whether it checked the rules at
all: `Clickthrough: the runner checked the trace file {"checked": ...,
"file": ..., "sha256": ...}`. `trace_checks.trace_sha256` and
`trace_checks.checked` must say the same, and the trace file in the receipt
folder must still have that hash (or still be no regular file). Where the
rules were not checked (no trace, a rules file that changed, went missing or
was refused during the run), the one failed "no trace rule was checked" result
is the only trace-rule result the receipt may hold, even if the rules file is
put back afterwards. A trace written after a run whose test
wrote none, or one removed, changed or swapped for another file, a folder or a
link after the run, makes the receipt invalid evidence, whatever its extension;
so does a receipt with trace rules whose `output.txt` lacks that last line
(recorded before it was written): rerun the flow. A run whose `output.txt` no
longer ends with that line when `ct.py run` hashes it is not accepted as a
result.
Those results must then be in
`result.json`: a receipt whose `trace_checks` were
dropped or name another rules hash, or whose probe results were dropped with
`probes.json` deleted and unlisted too, is invalid evidence. Runner results
need those lines as well: runner trace-rule results or `trace_checks` in a
receipt whose `output.txt` names no trace rules, or runner probe results,
`outcome_checks` or a runner `probes.json` in one whose `output.txt` names no
probes, are invalid evidence, whatever rules, trace or `probes.json` sit in
the receipt folder (listed among the artifacts or not). So a flow without
`trace_rules` or probes cannot gain runner results, or the `case_ids` they
carry, after the run. The gate also checks them against the flow the receipt is
bound to (`flow_sha256` pins `trace_rules`, `probes`, `persisted` and
`side_effects`): runner trace-rule results or `trace_checks` for a flow without
`trace_rules`, or for other rules or trace files than it declares, and runner
probe results or `outcome_checks` for a flow with no probes or claims, are
invalid evidence even with `output.txt` rewritten and rehashed to match. Trace-rule results
are recomputed from the copy of the rules file `ct.py run` keeps in the receipt
folder (`runner-trace-rules.txt`, hashed among the artifacts) when it has the
recorded rules hash, so editing or deleting the project's rules file after the
run does not skip the comparison. A receipt without such a copy (recorded before
it was kept, or with the copy removed) is recomputed from the project's rules
file while that still has the recorded hash; otherwise passing trace-rule
results cannot be recomputed and the receipt is invalid evidence (failing ones
stay as recorded). The exit code is compared before anything
else, and must be the whole number `ct.py run` records: `0.0` or `false` is an
edited receipt, not exit 0. A receipt with no `evidence_source` is invalid
rather than read as executed: rerun the flow. Agent-reported walks are compared
with their `observations.json` instead (`docs/native-evidence.md`).
What is not detected: a consistent forgery, where `result.json` and the files
it is compared with (`assertions.json`, `output.txt`, `probes.json`, the trace)
are rewritten together with recomputed hashes, which only the ledger, review
and the guard catch (the gate still refuses runner results of a kind the flow
does not declare, as above, but `ct-history.py` and the run comparison (`ct.py status --compare`)
read receipts without the flow they ran against and do not); a genuine
`output.txt` from another run of the same flow put in place of the receipt's
own, with its rules copy and trace, and rehashed (nothing compares its
`Command:` line with the receipt's `command`); a process the test left running
outside its process group that rewrites `output.txt` after `ct.py run` has
hashed it (the receipt is then invalid, not a forged pass, so a failure can
drop out of the history that way); and, in receipts
recorded before `output.txt` named the runner's own checks (and ended them
with the end line), trace-rule results
dropped together with `trace_checks`, and probe results dropped together with
`probes.json` and its listing, which only the gate's `trace_rules` and
`probes` checks of the flow's current receipt refuse. Such a receipt whose
runner results are still there is invalid evidence (nothing the run hashed
says the runner checked them): rerun the flow.
Ctrl-C, SIGTERM or a closed terminal (SIGHUP) stops the test, exits 130 and
records no result. The runner sends SIGTERM to the test's whole process group
first, so a test can stop what it started (the quick check stops its app),
and SIGKILL to whatever is left after 10 seconds. `--timeout` stops the test
the same way; the receipt then records exit 124 and a failing assertion "test
command completes within --timeout" with `source: "runner"`, first among the
runner's own assertions; the comparison accepts it only with exit code 124. Every process
the test starts carries this run's token in `CT_OWNER_TOKENS`, also one in a session of its own (the
quick check's app, a daemon): when the test ends or is stopped, whatever still
carries the token gets SIGTERM, then SIGKILL after 3 seconds, and `output.txt`
says how many were stopped. A process that does not carry the token, such as
one another run or the user started, is never signalled. The attempt folder
keeps what the test wrote so far; empty files in it are not listed as
artifacts, except an empty `assertions.json`: the runner writes into it a
line saying the test left it empty, records that as a failure, and lists it. Once the receipt is being written,
all three are held until the registry is updated and the result printed, so
a run that wrote a receipt always reports it.
These records detect drift and missing evidence; they cannot certify the truth
of assertions written by an agent. Secrets and binary recordings remain private.

A flow may also declare `probes`: checks of what its `persisted` and
`side_effects` entries claim (an HTTP `GET`, a project query script, a file),
run by `ct.py run` itself before and after the test, outside the test process.
A probe that fails, errors or already held before the test fails the flow. A
probe runs only when the target is on this machine (its base URL is loopback;
command probes also need `data: writable-test`); otherwise it is recorded as
`skipped`. See `docs/outcome-checks.md`.

A flow whose product contains an AI agent may declare `trace_rules: {rules:
FILE, file: NAME}`: a `ct-trace.py` rules file in the project, and the name of
the trace file the test writes to `CT_EVIDENCE_DIR`. After the test, `ct.py run`
checks the rules against that trace itself and adds one assertion per rule with
`source: "runner"`, so a test that stops calling `ct-trace.py check` cannot drop
them. A missing or invalid trace, a trace written as a link (only a regular
file is read), a rules file that changed while the test ran, or a rule not
exercised is a failed assertion. The receipt records `trace_checks` with the
hash of the rules file and of the trace file checked (`trace_sha256`) and
whether the rules were checked (`checked`), both also on the last line of
`output.txt` (see above), the rules checked are kept as
`runner-trace-rules.txt` in the receipt folder (so the trace file may not have
that name), and `trace_rules` is part of the
flow digest (only when declared). (`trace` is a different field: the note on a
flow traced in code.)

## Coverage and release policy

P0 surface and goal `cases` fields now point to structured YAML cards, using
`.clickthrough/templates/case-card.yaml`. Each case needs an ID, expectation,
and a registered flow covering that surface or goal, with an observation naming
that case in `case_ids`. Passed coverage checks similarly require `check_ids`
in their flow observations. Keep narrative Markdown as
supporting notes. Enumerate chosen/skipped combinations in the card.

Fill `.clickthrough/coverage.yaml`: accessibility, devices, recovery, concurrency,
background jobs, upgrades, performance and external services. Split a category
into multiple concrete checks when needed. Passed checks must reference passing
flows. `not_applicable` needs a reason. Specify performance thresholds, dataset
size, supported browser/device versions and provider sandbox versus double in
`expected` before execution. A double-only check cannot establish provider readiness. Passed external-service
checks require `verification: sandbox` or `real`; keep double contract observations
as supporting evidence. The declaration must match the recorded environment.

```bash
python3 .clickthrough/bin/ct-check.py --json --require-ready
```

One policy applies to reports and CI:

- Invalid/missing/stale evidence, inventory, cards or coverage prevents READY.
- Confirmed open critical/high bugs block readiness regardless of flow priority.
  `wont_fix` does not waive a critical/high finding. Unconfirmed serious findings
  produce CANNOT TELL, likely NOT READY, unless a run observed a failure: a
  failing P0 flow is NOT READY whatever else is open, and the unconfirmed bugs
  are named next to it (`Also open, not confirmed by a run: ...`, in `--json`
  `unconfirmed_serious_bugs`). A critical/high bug marked `fixed` is
  invalid data unless it lists at least one flow and `fixed_in.run` holds a
  valid executed pass of one of those flows (a live receipt `ct-history.py`
  accepts, or that receipt in its ledger once the folder is pruned). A
  `run.json` alone, the run that found the bug, or a pass on a product
  fingerprint where an executed test of the flow failed does not prove the
  fix, and `ct-history.py bugs` must not read the flow as regressed, unstable
  or unproven. When the only failure before the fix is agent-reported (no
  executed test failed before it), the fix counts only with
  `--accept-agent-reported`, and the gate warns that it did; for a bug found
  by running (below) READY also names it (`1 bug(s) found by running closed
  with only an agent-reported failure before the fix, ...`, in `--json`
  `fixed_against_agent_reported_failure`). A bug only
  traced or read (`how_known: traced` or `read`) is closed by adding the flow
  that proves the fix and running it: nothing needs to have failed before. A
  bug found by running was seen failing, so its flow's test must be too. A bug
  counts as found by running when `how_known` is `ran`, and also when
  `bugs.yaml` now says `traced` or `read` but `found_in.run` names a run (a
  `found_in` that is not a mapping is read as naming one), it has `proof`
  files, a ledger snapshot (`ct-history.py snapshot`) recorded it as
  `how_known: ran`, or the last commit's `bugs.yaml` says `how_known: ran`:
  relabelling it when marking it fixed does not avoid the rule. For such a bug, with no failing receipt of the flow on record before
  `fixed_in.run`, the bug's `fixed` is invalid data. Record an executed
  failing run of the flow before the fix (run the new test on the unfixed
  product), or have a person accept the fix without one in
  `.clickthrough/approvals.yaml`:

  ```yaml
  fix_without_failing_run:
    B001:
      accepted_by: Dana Lee
      accepted_on: 2026-12-08
      reason: the failure was seen in a walk before the flow had a test
      run: RUN_ID           # the bug's fixed_in.run; another run is not covered
  ```

  The acceptance must name who, why and the bug's `fixed_in.run`. The gate
  then warns, READY names the bug, the person and the reason (`READY (1
  bug(s) found by running closed with no failing run on record before the
  fix, accepted: B001 by Dana Lee (...))`), and `--json` lists it under
  `fixed_without_failing_run`. The gate cannot prove a person wrote it, so
  guard `approvals.yaml` with `ct-guard.py`.
- A bug marked `duplicate` leaves the verdict, so its `duplicate_of` must
  name a bug that is not itself a duplicate (two bugs that point at each
  other are invalid data) and that is at least as severe: a critical bug
  cannot be a duplicate of a low one. A bug whose severity was lowered below
  `high` since a ledger snapshot recorded it as `critical` or `high` is
  judged at the recorded severity, as a duplicate and as `fixed` (its fix
  proof), also when the same edit lowers it and marks it fixed or duplicate. An open bug whose listed flows all pass
  is a warning: record the fix, or list a flow that reproduces it.
- A `fixed` bug keeps its `flows` and their tests as its regression check. A
  fixed bug found by running (`how_known: ran`) that lists no flow, or whose
  flow has no `test_file` on disk, is invalid data; for a bug only traced or
  read the same gap is a warning. A fixed bug whose flow does not pass is a
  warning.
- P0 failures mean NOT READY. Every catalogued flow must actually run; blocked
  and traced flows are reported separately, never counted as executed.
  Without a current plan approval, which is what settles flow priorities, a
  failing flow of any priority gives `CANNOT TELL (N flows fail and flow
  priorities are not settled by a current plan approval: ...)`, so demoting a
  failing P0 flow does not reach READY.
- All required coverage checks must pass (or be explicitly not applicable).
  Lower-priority failures remain visible even if they do not block the gate.
- An observation `ct_quick.py` flagged `browser clock only` (the browser clock
  was moved, the server clock was not) does not cover a case or a coverage
  check. When it is the only passing observation of one, the verdict is
  `CANNOT TELL (observed with the browser clock only, so the server-enforced
  outcome was not tested: ...)`; `--json` lists them in `browser_clock_only`.
  Flagged observations that cover nothing are a warning.
- A flow whose receipt failed only because steps could not run (every
  assertion that did not pass carries `outcome: not_checked`) is reported as
  not checked, not as a failure: it needs no bug, failure class or finding,
  a P0 one gives `CANNOT TELL (P0 flows not checked: ...)` and any other
  counts as not tested. One observed failure in the same receipt keeps the
  flow a failure, and so does an earlier executed failure of the same flow on
  the same product and test that observed something: a later run whose steps
  could not run does not take its place, so its bug and failure class stay
  required. `--json` lists them in `not_checked`. `ct.py run` keeps
  `outcome: not_checked` only when the command is the installed browser quick
  check bound as the flow's test (`ct.py check` from the pack's own scripts or
  `.clickthrough/bin/`, with the flow's `test_file` as its configuration) and
  it reported a step that could not run (exit 2 and status `not_checked` in
  `CT_EVIDENCE_DIR/browser/summary.json`). From any other command, such as the
  flow's own test or a helper it imports writing that summary, it removes the
  label, warns, and records a failure. The gate and `ct-history.py` apply the
  same rule to the command a receipt records, so a receipt whose command is
  not the bound quick check is a failure whatever its assertions say. Limit:
  the quick check is recognised by its installed path, so a project that
  replaces `.clickthrough/bin/ct.py` itself changes what may say
  "not checked"; that file is under the guard's protected paths.
- A receipt is bound to the fingerprint of the local checkout, but a pass
  recorded with `--target staging` or `production` says what the deployed
  build did, and nothing ties that build to this checkout. Such a pass does
  not count toward READY: `CANNOT TELL (N of M passes ran against a deployed
  target whose build was not checked against this checkout: ...)`. With
  `--accept-deployed-target` it counts and READY carries that sentence. A
  receipt whose target differs from the flow's declared `target`, or from
  `last_run.target`, is invalid data, and so is a target value that is not
  one of `local`, `staging` and `production` (`code` too, for a flow's
  `target`); only `local` counts as this checkout. `--json` reports `evidence_targets`,
  and `deployed_revisions_stated_by_caller` for receipts that carry
  `environment.deployed_revision`: the gate repeats that value and never
  verifies it.
- A `covers` pattern of a code-backed surface (`source: code` or `both`, not
  excluded) that matches no code-map item and no product file is a warning,
  listed in `--json` as `unmatched_covers`: the code moved or was deleted, so
  update `covers` or retire the surface. It does not make any receipt wrong.
- `ct.py run` records the project files outside the tests folders that the
  test imports, read statically (`test_imports`, `test_imports_sha256`,
  `test_imports_unresolved`); a test file Python may run is read as Python
  whatever its name, one without an extension included, and a run in which
  Python runs a test file that is not Python source it parses is not bound. They do not make a receipt stale: the product
  fingerprint covers them. For a flow with a failure on record a change in
  them needs a person's approval ([approved rules](approved-rules.md)).
- A receipt is stale when the shared test support changed: `ct.py run`
  records `test_support_sha256`, the hash of every file under
  `clickthrough-tests/` and `userflow-tests/` that Git does not ignore,
  leaving out generated output (`.results/`, `node_modules/`, ...), except a
  compiled file Git tracks in a `__pycache__` folder there (which `ct.py run`
  leaves in place and Python run with `-E` loads instead of the helper), and
  every flow's own `test_file` (bound separately, so editing one flow's test does
  not stale the others). It must match those files now: `F: test helpers
  changed since execution`. A test that writes under those folders changes
  them, so its own receipt reads as stale (the runner warns): write test
  output to `CT_EVIDENCE_DIR`. An executed receipt that does not record the field is invalid
  (rerun the flow); `--json` also lists those flows in
  `test_support_unbound`. Agent-reported receipts have no test and do not
  record it. A receipt whose
  `environment.stubs` differs from `run.stubs` is stale too: `F: stubs
  changed since execution`.
- A passing flow that declares `probes` counts toward READY only when its
  receipt was executed by `ct.py run` and records a `pass` for every declared
  probe. Skipped, missing, failed or erroring probes, or an agent-reported pass
  (even with `--accept-agent-reported`), give `CANNOT TELL (runner probes did
  not run or did not pass: ...)`. A probe that passed with its before-check
  turned off is a warning. P0 claims no probe backs are warned about.
- A passing flow that declares `trace_rules` counts toward READY only when its
  receipt was executed by `ct.py run`, its runner trace checks passed and the
  rules file still has the hash they were checked with. Otherwise, or for an
  agent-reported pass, the verdict is `CANNOT TELL (runner-checked trace rules
  did not run, did not pass or changed since: ...)`, and the JSON lists the
  flow under `trace_rules_not_verified`.
- An agent-reported pass (`ct.py record`) does not count, even with
  `--accept-agent-reported`, when an executed test of the same flow failed on
  the same product fingerprint: `CANNOT TELL
  (agent-reported pass after an executed failure on the same product: ...)`.
  The match is on flow id and product only, not the flow definition, so
  editing a flow's preconditions or steps after the failure does not free it.
  Live receipts and the `ct-history.py` ledger are both read. A pruned
  failure counts only if the ledger has it: `ct-prune.py` refuses to delete
  a run whose receipts are not in the ledger, but `ct-prune.py --no-history`
  (or deleting the folder or editing the ledger by hand) removes it from what
  the gate can see. A failing receipt that no longer validates (a
  changed artifact, a deleted `run.json`) still counts, as does a ledger record
  whatever the receipt on disk now says; the gate warns that it was changed.
  An executed pass after such a failure, once the test file changed, is a
  warning: rerun with ct-repeat. A failing run whose steps could not run
  observed nothing, so it does not block a walk (the same rule as for flaky
  flows below).
- A flow whose registry entry is an executed pass, but for which an executed
  failure with the same product fingerprint and the same test hash is on
  record (live receipts and the `ct-history.py` ledger), is flaky. For a P0
  flow, and for any flow while no current plan approval settles priorities,
  the verdict is `CANNOT TELL (flaky on this product and test: F001 failed in
  <receipt>, passed in <receipt>; see docs/flaky.md)`; otherwise it is a
  warning. `--json` lists them in `flaky`. More passes never clear it. It
  clears when the product or the test file changes, or when a person records
  an excuse in `.clickthrough/approvals.yaml` (guard it with `ct-guard.py`):

  ```yaml
  flaky:
    F001:
      excused_by: Dana Lee
      excused_on: 2026-12-08
      reason: the CI runner lost its network during that run
      receipts:
        - .clickthrough/runs/RUN_ID/evidence/ATTEMPT/result.json
  ```

  The excuse must name who, why and every failing receipt, so a failure
  recorded later brings the finding back. READY then names the person and the
  reason. The gate cannot prove a person wrote it. A failing receipt whose
  unpassed assertions are all `outcome: not_checked` observed nothing and is
  not counted; a failing receipt with no known test hash is counted. Once
  `ct-history.py snapshot` has put a failure in the ledger, the ledger's
  `not_checked` value decides this, so marking an old failure not checked
  afterwards does not remove it; a ledger record written before that field
  existed counts as an observed failure. The ledger record is found however
  `last_run.result` spells the path (`./`, `//`). A ledger line that cannot
  be read gives `CANNOT TELL (.clickthrough/history.jsonl has lines that
  cannot be read: ...)`: what it recorded is unknown, never clean.
- When an approval pin records the document its case cites (`source_path`
  and `source_sha256` in `.clickthrough/approvals.yaml`), a document that
  changed or is gone since the approval is a warning and is listed in
  `--json` as `approvals.source_changed`. It does not block READY. Pins that
  record no document cannot be compared and are counted in
  `approvals.source_unpinned`.
- Fresh-session review records (`ct-review.py`, see `docs/fresh-review.md`)
  are read from every run folder, not only the current run. An edited or
  malformed record, an unreadable `reviews` folder, and a `reviews` folder
  inside a folder whose name is not a run id are invalid data. An open critical/high review finding
  blocks READY until it is resolved or a person accepts it, whichever run it
  is stored in (pruning that run deletes it); accepted findings
  are reported with who accepted them and why. Without an evidence review of
  the current product and `flows.yaml` the output says "no current
  independent review on record"; add `--require-review` to make that block
  READY. `--require-review` counts only a review `ct-review.py launch
  --reviewer` recorded that lists what it examined; a review recorded by hand
  counts only with `--accept-self-reported-review` (docs/fresh-review.md). The
  gate cannot prove the reviewer was a separate session, and the
  record seal is keyless.
  Review records are local files inside run folders, which the installer
  keeps out of Git. In a checkout that holds none (a CI job), the notice adds
  that findings recorded on another machine, open ones included, cannot be
  seen there, `--json` reports `reviews.records_visible: 0`, and
  `--require-review` says to run the gate where the records are stored.
- Exit 1: invalid audit data. Exit 2 with `--require-ready`: valid data but not
  READY, and any NOT READY verdict even when the data also has errors (the
  verdict line and the exit code always agree). Exit 0 without the flag means
  validation succeeded, not release approval.

### Exit codes

Across the tools, 0 is success and 130 is an interrupt. The other codes are not
one scale: 2 means "not READY" from the gate but "could not run" from the
runners, so read each tool's row.

| Tool | 0 | 1 | 2 | Other |
| --- | --- | --- | --- | --- |
| `ct-check.py` | data valid (with `--require-ready`: READY) | invalid audit data (never with `--require-ready` and a NOT READY verdict) | not READY (only with `--require-ready`): valid data that is not READY, or a NOT READY verdict, such as a fixed bug that came back, even when the data also has errors | |
| `ct.py run` | the flow passed | the flow failed, or the run was refused before anything ran (the message says which) | no `flows.yaml` or PyYAML (also the test's own exit 2, which it passes through) | the test's own nonzero exit code; 130 interrupted, no result |
| `ct.py record` | the walk passed | the walk failed, or it was refused | no `flows.yaml` or PyYAML | 130 interrupted |
| `ct.py status`, `resume`, `recheck` | done | bad input | no `flows.yaml` or PyYAML | |
| `ct.py export` | done | bad input or refused | PyYAML missing | |
| `ct.py doctor` | every required check passed | a required check failed | | |
| `ct.py check` (quick check) | every journey passed | a journey failed (observed) | a step could not run (not checked), or a setup error | |
| `ct-review.py` | done | refused (bad packet, findings or arguments) | | |
| `ct-summary.py` | READY | error | NOT READY or CANNOT TELL | |
| `ct-parallel.py` | every selected flow passed | a flow failed | a flow was not run, or a refusal or error | 130 interrupted |
| `ct-repeat.py` | stable pass | infrastructure error, or a refused `--record` | usage error (bad arguments, no test command, or `--update`) | 3 flaky, 4 stable fail; 130 interrupted (the report lists the attempts so far) |
| `ct-watch.py` | report mode: ct-check exit 0; run mode: every selected flow passed, or none was linked to the change | run mode: a flow failed | usage error, another watcher runs, a flow was not run, the batch was superseded, nothing was tested for the last change (`changed_by_batch`), a Git operation is in progress, the stack is busy, or a tool failed | 130 stopped |
| `ct-run-all.py` | every selected flow ran, pass or fail (it never gates: run `ct-check.py` for the verdict) | usage error | a flow was not run (for example credentials missing), or the stack could not start or seed | 130 interrupted |
| `ct-trace.py check` | every rule passed | invalid trace or rules | | 4 a rule failed |
| `ct-guard.py` | protected paths unchanged | changed | could not verify | |
| `ct-budget.py` | within the cap, or no cap set | usage error, or refused (nothing written) | CANNOT TELL | 3 the cap is reached; `hook` always exits 0 |
| `ct-risk.py` | no risk rule matched (not a judgment of safety) | consequential change | CANNOT TELL, or a usage error | `gate` exits with the checker's code |

## Compare reports and share evidence

```bash
python3 .clickthrough/bin/ct.py status --save .clickthrough/runs/RUN_ID/summary.json
python3 .clickthrough/bin/ct.py status --compare .clickthrough/runs/PREVIOUS/summary.json
python3 .clickthrough/bin/ct.py export .clickthrough/runs/RUN_ID/evidence/request.json \
  --out .clickthrough/shared/request.json --redact-key email
```

Comparisons include changed statuses, removed flows and the next action.

**Raw text is left out by default** ([shareable output](shareable-output.md)).
The shareable export holds only structured safe facts. A text file (a log, a
transcript, Markdown) is shared as its name, sha256, line and character counts
and `[raw text left out; rerun with --include-raw]`. A JSON or JSONL file keeps
its keys, statuses, ids, timestamps, hashes, counts, timings, project file
names and URL path templates; every other string or number becomes that
marker. `--include-raw` puts the raw text back, cleaned by the rules below and
then by `ct_core.redact`. Without it, the rules below never see raw text.

Export has two modes. **Shareable** is the default: the copy is meant to leave
the machine, so it removes, wherever it recognises them, local paths (the home
and project folders, any other folder and file names under them, including
names with spaces, brackets, quotes or any letters, and `file:`, `~/` and
Windows paths), the local user name, machine name and project folder name,
environment variable values (`NAME=value`, and the values set in the
environment export runs in: a value of a variable named like a credential,
such as `PGPASSWORD`, however short, and of a variable holding a URL, such as
a webhook, everything after its scheme and host, shown as
`https://hooks.example.com/<redacted>`, in any spelling: every URL on the same
host, whatever its letter case, port, slashes or trailing `/`, loses its path
and parameters (on a loopback host such as `localhost`, only on the same
port), and the URL's path alone (`POST /<redacted>`), its password and its
long path segments go wherever they stand), `Authorization` headers, cookies,
API keys, session tokens, passwords and other credential fields (also
`pass=VALUE`, a `Basic` credential with or without its `Authorization` label,
and values written with a space, as in `--password VALUE`, `api_key VALUE` or
`X-Api-Key VALUE` when the value holds a digit, `curl -u user:pass` and
`-pVALUE`), a secret said in a sentence (after any name of the one list below,
or `key`: straight after `password`, `passcode`, `pw`, `pwd`, `pin`, `secret`,
`token` or `key`, and after any other name once a link says what it is, as in
`the otp is now <redacted>`, `the session id is now <redacted>` or `the card
number will be <redacted>`; the next word that is not a common word of
a message, quoted or not (straight, curly or angle quotes, so a whole
`“correct horse”` goes) and whatever its letters, with the plain lowercase
words straight after it as a passphrase: `Your password is now <redacted>`,
`password changed to <redacted>`, `password is '<redacted>'`; a modal or filler
word is a link too (`password will be <redacted>`, `password is literally
<redacted>`); after a plural name every value of a list goes (`passwords are
<redacted> and <redacted>`); and the sentence goes on past `; ` (`password was
reset; new one is <redacted>`); an arrow, bar,
dash or other mark between the word and its value is a link, never the value,
with or without spaces: `password --> <redacted>`, `| password | <redacted> |`,
`password-><redacted>`, `password|<redacted>`; unless a word describing it
comes first, as in `password is required`, `the token expired`, `the password
reset email` or `token usage`), every path segment after a sensitive step (`reset`, `verify`,
`invite`, `token`, `auth`, `magic`, `confirm`, `unsubscribe`, `share`,
`download`, also joined as in `verify-email` or `password_resets`, and `/s/`,
`/t/`) in any path, not only in a URL, whatever its letters and however many
segments it takes (`GET /reset/<redacted>`, `GET /verify-email/<redacted>`
for `/verify-email/42/abcdef`), except a single landing word of the product
(`/verify-email/success`, `/invite/accept`, `/tokens/new`), payment card numbers (digits that pass
the card checksum, also a JSON number), text the
project's quick
check journeys type or choose (from `clickthrough.json`) and values echoed by
`fill(...)` and similar calls, URL user names and passwords and every URL
parameter value except paging and sorting (`page`, `limit`, `sort`, ...), email
addresses, and inline `data:` images. It prints what it removed, by class, with
`review_required`: a person must review the copy before sharing it.
One list of credential names is used by every rule, in text fields
(`password=...`), JSON keys, pair shapes, command options, sentences and
environment variable names: `password`,
`passwd`, `pwd`, `pw`, `passphrase`, `passcode`, `pass`, `secret`, `token`,
`api_key`, `access_key`, `private_key`, `auth`, `authorization`, `bearer`,
`cookie`, `session`, `sessionid`, `PHPSESSID`, `JSESSIONID`, `sid`, `csrf`,
`xsrf`, `jwt`, `credentials`, `card`, `card_number`, `cc_number`, `cvv`, `cvc`,
`otp`, `pin` and `ssn`, also joined to other words (`X-Session-Key`,
`db_pass`), and `password`, `passwd`, `pwd`, `pw`, `passphrase`, `passcode`,
`pass`, `secret`, `token`, `api_key`, `auth`, `credential` and `jwt` also
without a separator (`adminpwd`, `dbpass`, `userpw`, `authtoken`,
`--dbpassword`, `PGPASSWORD`; `bypass`, `compass` and the like are no `pass`).
An environment variable name also counts as a credential's when it holds
`PASS`, `PWD`, `SECRET`, `TOKEN`, `AUTH`, `CREDENTIAL` or `PRIVATE` anywhere,
or a `KEY` part. In a JSON or JSONL file the value of every key that is such a name,
or an environment variable (`NAME_WITH_UNDERSCORE`, or any value under `env`
or `environment`), is masked whole. Shareable JSON is default-deny for pair
shapes: in any object where a member's value, under any key, names a
credential, every other value of that object is masked whole, whatever the
pair shape (`{"name": "Cookie", "value": ...}` as a HAR stores headers,
`{"key": "X-Session-Key", "value": ...}` as Postman does,
`{"paramName": "token", "paramValue": ...}`, `{"attribute": "password",
...}`, `{"type": "password", "text": ...}`, `{"name": "Api Key", "data":
...}`, `{"selector": "#password", ...}`, and a name held in a small object of
its own, `{"header": {"name": "Cookie"}, "value": ...}`), under any key
(`{"kind": "secret", "payload": ...}`). The everyday words on the list
(`pass`, `pin`, `card`, `auth`, `session`, `sid`, `secret`, `cookie`,
`bearer`) name nothing only under a status key (`status`, `result`,
`outcome`, `state`, ...), so a result such as `{"status": "pass"}` stays. A
member that only mentions one (`"Reset password link"`, `"Type the
password"`, or a small object such as `{"label": "Password", "action":
"fill"}`) masks every other plain value of its object under any key
(`{"step": "Fill in password", "input": ...}`), except a name, id, title or
other naming key beside it and a status word under a status key
(`{"status": "passed"}`); a URL or path that holds such a word
(`/reset-password`) mentions nothing. A two-item list whose first item names
one loses its second (`["X-Session-Key", ...]`). A command stored as a list of
its arguments (under `command`, `cmd`, `argv` or `args`, or any list that
holds an option such as `--password`) is cleaned as one command line, so
`["mysql", "--password", "..."]` loses its password as the same text would,
then split back; the argument after a credential's option (`--password`,
`-u`) or a bare credential name (`password`, `/password`) is one argument and
goes whole, whatever it holds (spaces, commas, quotes); a number in it is
cleaned like the same word in text (`["app", "--password", 123456789]`), and
an object or list after a credential's option goes whole; a list of such lists
(`{"argv": [[...]]}`) is cleaned list by list; if the cleaned line no longer
splits into as many arguments (a header or a path took the rest of its
clause), each argument is cleaned on its own. The same pair shapes written as
text are masked too: JSON inside a line of text or inside a JSON string (a
logged `{"key": "Cookie", "value": ...}`, a HAR's response text) is cleaned as
JSON; a `value=...` beside a `name`, `key`, `field` or `type` that names a
credential in the same tag or line (`<input name="password" value="...">`,
`name=password value=...`, `key: password, value: ...`); a two-item tuple
(`['X-Session-Key', '...']`); and a credential written with `=>` or `:=`
(`"password"=>"..."`, `[password] => ...`, `password := ...`). The file's
extension is read in any letter case (`run.JSON` is cleaned as JSON).
Every value of a submitted form (under `form`, `formData`, `postData`,
`submitted` and similar keys) is masked, at any depth, except its fields'
names and its media type; a form body in text (`email=...&card=...`, also
`name=Jane Doe&card=...`) keeps only its paging and sorting values. URL
parameters stored apart from their URL (a HAR's `queryString`, `params` or
`query`) keep only paging and sorting values, like the URL itself. Every masked
value is counted in the list of what was removed. Keys and values are
otherwise cleaned as text, so a personal detail under an ordinary key (a
`name` in a response body) is not recognised: that is what the human review is
for.
**`--private`** keeps the full local evidence as recorded (only your own
`--redact-key` and `--redact-pattern` are applied); it is for the owner, not for
sharing. In either mode export never overwrites a file: the destination must
be new (not an existing file, evidence or link).

Export redacts credential keys recursively and known credential patterns; add
`--redact-key` or `--redact-pattern` for project-specific fields. In text
(`.txt`, `.log`, `.md` and strings inside JSON), `--redact-key email` replaces
the value in `email: value` and `email=value`, with or without quotes: a quoted
value alone, otherwise the rest of the line (after `=`, up to `&` or the next
`name=`). The line ends at a line break (`\n` or `\r`) only: a line or
paragraph separator (U+2028, U+2029) or a no-break space inside the value does
not end it, also when the same text holds another secret. It does not recognise
other layouts, such as a table, XML or a value spread over several lines; use
`--redact-pattern` for those. It copies only `.json`, `.jsonl`, `.txt`, `.log`
and `.md` files, in both modes: screenshots, recordings, traces and report pages
stay private. It never overwrites an existing file.

The patterns are the ones listed in
[retention.md](retention.md#redaction-of-shared-text) (bearer, Basic and
Digest credentials, `Authorization` and cookie headers, passwords in URLs,
OAuth and signature parameters, JWTs, vendor keys and private key blocks).
Export also masks email addresses and phone numbers as `<redacted email>` and
`<redacted phone>`; `--keep-personal-data` leaves them. After redaction the
output is searched again with the same patterns, and the export is refused
(nothing is written) if one still matches.

Each flow in a summary names the receipt its registry entry points to (`receipt`),
so `--compare` also lists, under `assertion_changes`, every flow in both
summaries whose receipt changed and whose run observed something different:
assertions whose observed value, `passed` or `outcome` changed (`changed`, with
`before` and `after`), assertions `added` or `removed` (matched by their
`expected` text and, when several share it, by occurrence), and changed `steps`
when both receipts are agent-reported walks. The text is redacted with
`ct_core.redact`, as `export` does. A flow that cannot be compared is under
`assertions_not_compared` with the reason: the previous summary names no
receipt (it was saved by an older version), the flow has no receipt now, a
receipt is gone (pruned) or unreadable, or its result.json no longer matches the
assertions.json its run wrote. A flow that points to the same receipt in both
summaries was not run again and is not listed.

The browser quick check's `report.html` links its screenshots, recordings and
traces, so it is not shareable as it is. For a version that is:

```bash
python3 .clickthrough/bin/ct.py export --from-browser-run .clickthrough/runs/browser-RUN \
  --out .clickthrough/shared/browser-check.md
```

By default this report also leaves raw text out ([shareable
output](shareable-output.md)):

- a step is shown by its action, route template and plain selector;
- a request by its method, path template, status code and time;
- headers and cookies by name only;
- bodies by type and character count;
- console messages by type.

Errors, warnings, titles, notes and console text become
`[raw text left out; rerun with --include-raw]`. The paragraphs below
describe the text that `--include-raw` puts back.

It writes Markdown from that folder's `summary.json`: the status and mode, the
note that only configured checks ran, and for each journey its status, error,
warnings, steps and accessibility counts, plus the comparison when there is
one. In the default shareable mode captures are counted as withheld and never
named, linked or included, and text typed or chosen in the page (`fill`,
`select`) is shown as `<entered text>` and attached files as `<local file>`.
Videos are withheld like every capture. `--include-blurred-video` copies each
journey's video and step timeline into a new `FILE-videos/` folder next to the
Markdown and links them, but only a video whose hashed timeline confirms that
sensitive fields were blurred at every step; any other is withheld with the
reason ([video](video.md)).

Paths are removed by showing only what is recognisably safe, not by guessing
where a folder name ends (a name may hold spaces, brackets, quotes, commas or
any letter, and a home may sit under any top folder, such as
`/nonexistroot/al`). In a title, error or warning the report keeps words
without a `/`, `http(s)` and `ws(s)` URLs (the product's pages, without their
user, password or parameter values; a dev server's `/@fs/` file path is
removed), the routes the run's journeys open (such as `/home/dashboard` or
`/private/messages/1`), one-segment routes such as `/dashboard` and `/settings`,
a request path right after an HTTP method (`GET /api/users/42`), and plain
words such as `text/html` or `2/3`. Any other word with a `/` (an absolute or
relative path, a `file:` URL, `-I/opt/...`), a percent-encoded path
(`%2F`), or a Windows path (any word with a `\` anywhere, even one, as in
`out\Final Report.pdf`, a folder with a trailing backslash such as
`Acme Merger\` or `"Acme Merger\"`, or a backslash before a space as in
`out\ Final Report.pdf`; only a backslash before a colon or an escaped quote,
which no Windows file name holds, as in `.md\:flex` or `\"hi\"`, is not), is replaced together with the rest of its clause
by `<local path>`, and so are the words in front of it back to the last word
that says what happened to it (`wrote`, `see`, `saved to`, `Error:`, an HTTP
method): a relative folder name may hold spaces, brackets or quotes, so
`Error: wrote Acme Merger Plan/Final Report.pdf` and
`could not read Client (Jane Doe)/notes.txt` become `Error: wrote <local path>`
and `could not read <local path>`. Only a short list of such common words,
labels ending in `:`, error codes and `.class` or `#id` selectors stay in front
of a path; any other word there goes with it. A word without a `/` or `\`
anywhere else is shown as it is, so a bare file name with no folder
(`wrote Final Report.pdf`) is not recognised as private. A clause ends at a
kept URL or at the end of the text, and
at `; ` or ` | ` only where the path's name visibly ended: its last word looks
like a file name (`x.txt`) and the words after it are not the rest of one. So
`wrote /home/al/out/Final Report.pdf; retry at http://127.0.0.1:4318/login`
becomes `wrote <local path>; retry at http://127.0.0.1:4318/login`, but in
`wrote /home/al/out/Budget; Q3 merger plan.pdf` the whole name goes. The words
after a path go with it, because they may still be part of its name, so an
error can lose more than the private detail; the home and project are not
shown as `<home>` or `<project>` either, since the file names under them are
private too. A journey's route is kept only as a word of its own, never inside
or after a path (`Projects (2024)/settings backup.json` goes whole). A path or
route that matches the home or project folder is never kept; a one-segment
word that ends like a file name, or is followed by one (`/Final Report.pdf`,
`/secrets.env`), is not taken for a route; a path or request path that starts
like a machine folder (`/home/NAME/...`, `/Users/NAME/...`, `/root/`, `/tmp/`,
`/Volumes/`, `/mnt/`, a drive) or under the folder that holds the home (`POST
/Users/alice/...` when the home is `/Users/al`) is not kept; and with the home
at the root (`HOME=/`) a request path that ends like a file or starts with a
home folder (`GET /Documents/taxes.pdf`) is not kept either. A kept URL is
shown without the user or machine name, even inside a word
(`http://<user>-laptop.local:3000`), without matrix parameter values
(`;jsessionid=<redacted>`) and without the segments after a sensitive step
(`/reset/<redacted>`), as in any other path. When its path or `#` fragment is the home
or project, starts like a machine folder (`/#/home/NAME/...`) or is a path
encoded twice (`%252F`), the URL is shown as `http://localhost:8000/<local path>`
and the rest of its clause goes with it. The user name is also replaced where
it is joined to another word (`bob-laptop`, `bob_backup`). A configured step's text keeps its
routes (`/home/dashboard`) but not the home or project, nor a `~/`, drive or
`file:` path. The
report ends with what it removed, by class, and a reminder that a person must
review it before it is shared: selectors and page text are copied as recorded,
and no pattern-based scanner removes everything sensitive. Never commit raw
traces or session logs.

Known limits of the shareable export. Its rules are default-deny for the
classes above, so it can remove more than the secret (a value beside any
credential name in the same object, or beside a member that mentions one, ordinary words after `token` or `key` in a
sentence, several words of a passphrase, the path of every URL on an
environment URL's host). It can still miss rarer shapes outside those classes,
among them: a secret after a word that is not on the list of credential names
above (`temporary code 4821`, `verification code: 482193`, `mfa`, `2fa code`,
`security answer`, `refresh` are kept; `pin 4821` is not); after a name of
that list other than `password`, `passcode`, `pw`, `pwd`, `pin`, `secret`,
`token` or `key` with no link word between them (`the otp 482193`); after a
bracketed word between the name and its value (`password (temporary): ...`,
`password [temp]: ...`); a later value of a list after a singular name
(`password is A and B`); a secret before its word (`type "..." into password`), in the next
sentence, after a user name (`password for bob: ...`) or joined by words
(`password-is-now-...`); an unquoted passphrase whose later words are
capitalised or hold digits (only plain lowercase words after the first are
taken: quote it and it goes whole); a credential pair that is
percent-encoded (`password%3D...` in a redirect parameter); the `-p` option of
`docker login`, `sshpass` and similar tools; a list of arguments outside a
command key that holds a bare credential name rather than an option
(`["set", "password", "..."]`); a token after a step whose name is
joined, in camelCase or spelt otherwise (`/passwordreset/`, `/verifyEmail/`,
`/magiclink/`, `/shared/`, `/unsub/`) or kept in a list of segments (`["reset", "..."]`); an environment
value that holds several URLs or a percent-encoded path (its full URL goes,
its bare path may stay); an environment URL with no path or user
(`APP_URL=https://app.example.com`) masks nothing on its host, since it holds
no secret; a token path written with an encoded slash (`/reset%2F...`) or a step
name that is not listed (`/otp/...`, `/login/...`); a card number written with
dots, underscores or non-breaking spaces, or joined to a word; base64
credentials without a `Basic` label; and personal details in page text,
selectors or ordinary keys. A shareable export must still be reviewed by a
person before it is posted.

With `--private` the report is the full local evidence: errors as recorded,
typed text, and the capture names (not the files). It says at the top that it
is not for sharing.

## Upgrading older audits

Reinstalling preserves existing flows, bugs and coverage. A project set up before
the rename to Clickthrough has `.userflow/` and `userflow-tests/` moved to
`.clickthrough/` and `clickthrough-tests/`. Path values in `flows.yaml` that start
with an old folder (such as `test_file` and evidence paths) are rewritten to the
new folder, and each change is printed; prose is left alone. Inside a command
(`test_command` and other keys ending in `command`) only arguments that name the
old folder itself or something that exists in it are rewritten, so an argument
such as `-k userflow-tests/login` that names no file stays as it is. A value
shared through a YAML anchor is rewritten once, at the anchor. The edit keeps
comments, layout and line endings, is made under the registry lock runners use,
and is checked before it is written: if the edited file would not read back as
the old registry with exactly those paths changed, nothing is written, the
install fails and everything is restored. When nothing is left to rewrite, a
reinstall leaves `flows.yaml` alone and prints nothing about it. Other files that mention the old folders, such as case cards and
your own test code, are not changed. If both the old and the new folder already
exist, the installer stops without changing anything: keep what you need in the
new folder, move the old one out of the project, and rerun. Version-1 records can
still be inspected, but an old filename/commit string is insufficient for readiness.
Convert case cards to YAML, fill the coverage matrix, regenerate/reconcile inventory,
and rerun flows through the runner. Do not manufacture receipts for historical runs.
Existing tracked proof files are not automatically untracked or removed: review
and relocate them yourself; adding an ignore rule cannot erase published history.

Receipts written before the runner recorded `test_support_sha256` carry no
hash of the shared helpers under `clickthrough-tests/`. After upgrading, rerun
the flows once (the gate says so for each receipt). For a flow with a failure
on record, its older runs are then compared with the helpers Git holds at the
commit each one names: when the helpers on disk differ from that commit, or
Git cannot show them (no repository, a run made before the first commit), a
person approves the current test and helpers once (`ct-approve.py test`).
Receipts, approvals and history written by an earlier version hashed text files
with CRLF read as LF. Where a test file, helper or product file has CRLF line
endings, those hashes no longer match: the gate reads the receipts as stale or
changed, so rerun the flows, regenerate the inventory, and have a person
approve a pinned test again where the gate asks.
