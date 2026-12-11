# Test the tests

A passing flow test only matters if it would fail when the product breaks.
`ct-mutate.py` plants a fault you wrote in a throwaway copy of the project,
runs the flow's test there, and reports whether the test noticed.

## When to use it

- After writing or changing a flow test, to check that it fails for the
  breakage it is meant to guard ("saving stops persisting", "the wrong user
  can see the invoice").
- When a P0 flow has passed for a long time and you want to know whether its
  test still looks at the outcome rather than only clicking through.
- When reviewing a test written by an agent: a test that misses an obvious
  planted fault is not evidence for the flow.

It is a report. It never writes to `flows.yaml`, receipts or the run folders,
and a result here does not change any flow status.

## Write a fault

Faults live in a YAML file you review like code, for example
`.clickthrough/faults.yaml`. Each fault is one deliberate, named breakage:

```yaml
faults:
  - id: M001
    description: "saving a task stops persisting it"   # what the user would experience
    expect_caught_by: [F001, F004]                      # flows whose tests should fail
    file: src/tasks/store.py                            # project-relative
    find: "    db.commit()"                             # must occur exactly once
    replace: "    pass"
  - id: M002
    description: "members can open the owner's billing page"
    expect_caught_by: [F012]
    patch: faults/M002.patch                            # unified diff, relative to this YAML file
```

- `find` must match exactly once in `file`. Zero or several matches mean the
  fault is reported as **not applied**, never as caught. Include enough
  surrounding text to make it unique.
- A `patch` is applied with `git apply` (paths like `a/src/x.py`). A rejected
  patch is **not applied**.
- A fault that changes no product file is **not applied**.
- Break behaviour, not syntax. A fault that stops the code from loading is
  caught by almost any test and says little about the test.
- Write the description in user terms; it is what the report prints.

There are no automatic mutation operators: every fault is one you chose and
can review.

## Run it

```bash
python3 .clickthrough/bin/ct-mutate.py --faults .clickthrough/faults.yaml \
  --flow F001 --flow F004 --timeout 120 -- python3 {test_file}
```

The command after `--` is run as an argument vector without a shell (use
`bash -c` explicitly if you need one). `{test_file}` is replaced by each flow's
`test_file` from `flows.yaml`, which is also available as `CT_TEST_FILE`.

For each selected flow the tool first runs the test on an unmodified copy (the
control). A control passes only when it exits 0 and records no failed
assertion, as `ct.py run` would judge it. If any control does not pass, it
stops: fault results would be meaningless. Then, for each fault and each selected flow, it:

1. copies the project into a fresh temporary directory: in a Git repository the
   files `git ls-files --cached --others --exclude-standard` lists, otherwise all
   files. `.git`, `node_modules`, virtualenvs, `__pycache__` and
   `.clickthrough/runs` are never copied. With `--link-deps`, a top-level
   `node_modules`, `.venv` or `venv` is linked (not copied) into the copy so tests
   can find their dependencies; see "Linked dependency folders" below;
2. applies the fault there;
3. runs `run.reset` from `flows.yaml` in the copy, if set (a failing reset stops
   the run). Like `ct-env.py`, it accepts an argument array (run directly) or a
   string (run with `bash -e -o pipefail -c`, so it stops at the first command
   that fails: `drop_db; seed_db` does not pass when `drop_db` fails), and it
   runs only when the `local` target says `data: writable-test`;
4. runs the test command in the copy, in its own process group, with
   `--timeout` seconds. The whole process group is stopped afterwards, also when
   you press Ctrl-C (the tool then exits 130 without a report).
5. if the test failed, plants the fault in another fresh copy and runs it again,
   so a single flaky failure is not reported as `caught`.

The child gets a minimal environment: `PATH`, `TMPDIR`, a fresh `HOME`, and
`CT_FLOW_ID`, `CT_TEST_FILE`, `CT_ASSERTIONS_FILE`, `CT_EVIDENCE_DIR`,
`CT_DATA_DIR` pointing into the temporary folder, `PYTHONDONTWRITEBYTECODE=1`
and an empty `PYTHONPYCACHEPREFIX` there, so Python never loads compiled
bytecode it did not compile from the copy's source. Your shell's tokens and
settings are not passed on. The test cannot tell a control run from a fault run.

Only flows with `target: local` run, and `flows.yaml` must declare a reviewed
`local` target (`data`, `confirmed_by`; `data: writable-test` when `run.reset`
is set).

Results per fault and flow:

| result | meaning |
| --- | --- |
| `caught` | in two fresh runs with the fault planted, the test recorded a failed assertion in `CT_ASSERTIONS_FILE` whose `expected` the control also recorded, whatever the exit code. Like `ct.py run`, which passes a run only when it exits 0 and every assertion passed, a recorded failed assertion fails the run even after an exit of 0 |
| `caught_without_assertion` | the runs failed, but at least one recorded no such assertion: a non-zero exit only, or only failed assertions the control never recorded (such as a "did not finish" placeholder written before the test crashed; `failed_assertions_not_in_control` counts them). The fault stopped the code loading or building, the app did not start, or the test crashed. Not counted as caught |
| `not_checked` | the test said it could not check: a quick-check run (`ct.py check`, also with `--project DIR` before `check` or inside a shell wrapper such as `bash -c`) that exited 2, or every failed assertion marked `outcome: not_checked`, whether or not the control recorded it. Neither caught nor missed |
| `unrepeatable` | it failed once, then passed or timed out on the repeat; neither caught nor missed |
| `missed` | with the fault planted, the test exited 0 and recorded no failed assertion |
| `cannot_tell` | the test exited 0 and recorded no failed assertion, but it may never have run the planted fault. Either ct-mutate found the test's Python interpreter but could not ask it where it imports from (always `cannot_tell`; the `python3` and `python` on `PATH` are not asked instead), or the command names no Python interpreter ct-mutate can follow and the `python3` or `python` on `PATH` loads code from the original project. Neither caught nor missed; `warnings` says why (see "Code loaded from the original project") |
| `not_applied` | the fault could not be planted; the test was not run |
| `timed_out` | the test did not finish in time; neither caught nor missed |

A test that only crashes under a fault has not shown that it saw the wrong
outcome, so `caught` needs a failed assertion (an entry with
`"passed": false`) in the file `ct.py run` also reads. With that assertion the
exit code does not decide the result, because `ct.py run` fails the run either
way: it passes a run only when the command exits 0 and every assertion passed.
Entries `ct.py run` would reject (no non-empty `expected`, no `observed`, or a
`passed` that is not `true` or `false`) are not assertions and are never
counted. Each result
lists `failed_assertions` (and `repeat_failed_assertions`); `null` means the
test left no readable list. It is still not proof that the assertion failed
for the planted reason: read `output.txt` (with `--keep`) when it matters. The
JSON repeats this in `caught_means`.

For tests that record no assertions, `--exit-code-only` judges by the exit
code alone, as earlier versions did: recorded assertions are not read, a
non-zero exit is `caught` and an exit of 0 is `missed`, even when a failed
assertion was recorded. A crash and a failed assertion are then not told apart,
and the report says so (`exit_code_only: true`).

JSON goes to stdout and a short summary to stderr. Every result lists the
control result, the exit code (and `repeat_exit_code` when the test was run
again) and whether the flow was expected to catch the fault. `warnings` lists
anything that weakens the results, such as linked dependency folders. Exit
codes: 0 when every expected flow caught every fault; 1 when an expected flow
missed, was caught without assertion, not checked, could not tell, unrepeatable,
timed out or a fault did not apply; 2 when there are
no usable results (invalid input, a failed control, the original changed, or the
test would load code from the original project).

## Linked dependency folders

By default the copies contain no `node_modules` or virtualenv. If the test needs
them, the control fails and the error points at `--link-deps`, which links the
top-level `node_modules`, `.venv` and `venv` of the original into every copy.
Linked folders are shared, not isolated: anything the test or `run.reset`
writes inside them changes the original. The report lists them under
`linked_dependencies`, adds a warning, and warns again if any file in them
changed during the run.

A linked folder can also make the test load the original product instead of the
copy, and then a planted fault would be reported as `missed` although the test
never ran against it. Before running anything, the tool looks in every
dependency folder the test can reach (linked ones, and any project virtualenv or
`node_modules/.bin` on `PATH` or in the test command) for:

- `.pth` and `.egg-link` files and `__editable__` finders of editable installs
  (`pip install -e`) that point into the project outside that folder;
- links, such as pnpm, Yarn and npm workspace packages, that resolve into the
  project outside that folder.

It also refuses a `PATH` entry or an absolute test command inside the project
that is not a dependency folder. See the next section for the test interpreter
itself.

## Code loaded from the original project

The test interpreter can also be a virtualenv outside the project in which the
product was installed with `pip install -e`. Its `.pth` file or `__editable__`
finder points into the original project, so the test imports the original
product, never the copy with the fault, and every fault would be `missed`.
Before running anything, ct-mutate finds the Python interpreter the test
command runs: a `python…` executable (looked up on `PATH` as the test run
looks it up), the same after `env NAME=VALUE`, or a script whose `#!` line runs
Python, such as a virtualenv's `pytest`. It asks that interpreter, in the
environment the test gets, for its site folders and import path, and looks
there for `.pth` and `.egg-link` files, `__editable__` finders and links that
resolve into the project, and for import-path entries inside the project
(dependency folders inside the project are checked as described above).

Any of these, and any of the cases in the previous section, stops the run with
exit 2 and names the file. What works:

- remove the product from that environment (`python3 -m pip uninstall
  <package>`), or use a virtualenv that does not have it installed, and have the
  test import the product from its working directory, which is the copy: for
  example `python3 -m pytest` run from the project root (which puts the working
  directory on the import path), or `env PYTHONPATH=src` before the test
  command for a `src` layout;
- for a `PATH` entry or test command inside the project, take project folders
  off `PATH` and name the command by a relative path, so it runs from the copy.

A regular, non-editable install (`pip install .`) does not help: the test then
loads the installed copy from site-packages, which has no planted fault either.

When ct-mutate finds the test interpreter but cannot ask it (running it with
`-c` in the test's environment does not print its site folders), it cannot rule
out an editable install there. The run goes ahead, a warning says so, and every
result that would be `missed` is reported as `cannot_tell`, whatever the
`python3` and `python` on `PATH` load: the test does not use them, so they are
not asked instead. Name an interpreter that can be asked, or remove the
product from that interpreter's environment as described above.

When the command names no interpreter ct-mutate can follow (`uv run`, `npm
test`, a shell script), ct-mutate asks the `python3` and `python` on `PATH`
instead. If one of them loads code from the original project, the run goes
ahead, a warning says so, and a result that would be `missed` is reported as
`cannot_tell`. If neither does, results are reported as usual.

`caught_means` in the JSON explains `cannot_tell` as well.

The original project's fingerprint (`ct_core.identity`) and `flows.yaml` are
compared before and after; if either changed, the run is reported as an error.
Temporary copies are deleted unless `--keep` is given, in which case the report
names the folder, and each run's `output.txt` is kept there.

## Limits

- Results cover only the listed faults. They are not a general test-quality
  score: a test that catches every listed fault can still miss others.
- Caught means the test recorded a failed assertion the control also
  recorded, twice, whatever its exit code. ct-mutate matches assertions on
  `expected` only, so it cannot tell a real check from a placeholder that
  reuses the finished check's `expected` (a test that writes "did not finish"
  under that name and then gives up). Write placeholders under an `expected`
  the finished test never records, so a test that gives up is
  `caught_without_assertion`, not caught. A wrong check can still fail for an unrelated
  reason; a crash with no such assertion (for example the fault breaking
  imports) is `caught_without_assertion`, not caught.
- The fault only exists in the copy. If the test talks to a server started from
  the original project, a shared database or a remote service, it does not see
  the fault and will report `missed`. The test command must start the product
  from its working directory, or `run.reset`/the test must boot it there. The
  check for code loaded from the original covers only the cases listed above:
  a test that changes directory, a `PYTHONPATH` or `NODE_PATH` set inside the
  test, a loader configured elsewhere, a dependency folder that is not at the
  top level, an interpreter started by a wrapper other than the `python3` or
  `python` on `PATH`, and a regular (non-editable) install of the product in
  the test interpreter are not detected.
- With `--link-deps`, writes into linked folders reach the original. They are
  reported as a warning (by size and modification time), not undone and not
  treated as an error. Nested dependency folders (for example in a monorepo)
  are not linked.
- Git submodules and files outside the project are not copied.
- Each fault and flow pair costs a full project copy and test run; select the
  flows a fault concerns.
