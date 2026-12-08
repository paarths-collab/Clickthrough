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
control). If any control does not pass, it stops: fault results would be
meaningless. Then, for each fault and each selected flow, it:

1. copies the project into a fresh temporary directory: in a Git repository the
   files `git ls-files --cached --others --exclude-standard` lists, otherwise all
   files. `.git`, `node_modules`, virtualenvs, `__pycache__` and
   `.clickthrough/runs` are never copied. A top-level `node_modules`, `.venv` or
   `venv` is linked into the copy so tests can find their dependencies;
2. applies the fault there;
3. runs `run.reset` from `flows.yaml` in the copy, if set (a failing reset stops
   the run);
4. runs the test command in the copy, in its own process group, with
   `--timeout` seconds. The whole process group is stopped afterwards.

The child gets a minimal environment: `PATH`, `TMPDIR`, a fresh `HOME`, and
`CT_FLOW_ID`, `CT_TEST_FILE`, `CT_ASSERTIONS_FILE`, `CT_EVIDENCE_DIR`,
`CT_DATA_DIR` pointing into the temporary folder. Your shell's tokens and
settings are not passed on. The test cannot tell a control run from a fault run.

Only flows with `target: local` run, and `flows.yaml` must declare a reviewed
`local` target (`data`, `confirmed_by`).

Results per fault and flow:

| result | meaning |
| --- | --- |
| `caught` | the test command exited non-zero with the fault planted |
| `missed` | the test command exited 0 with the fault planted |
| `not_applied` | the fault could not be planted; the test was not run |
| `timed_out` | the test did not finish in time; neither caught nor missed |

JSON goes to stdout and a short summary to stderr. Every result lists the
control result, the exit code and whether the flow was expected to catch the
fault. Exit codes: 0 when every expected flow caught every fault; 1 when an
expected flow missed, timed out or a fault did not apply; 2 when there are no
usable results (invalid input, a failed control, or the original changed).

The original project's fingerprint (`ct_core.identity`) and `flows.yaml` are
compared before and after; if either changed, the run is reported as an error.
Temporary copies are deleted unless `--keep` is given, in which case the report
names the folder, and each run's `output.txt` is kept there.

## Limits

- Results cover only the listed faults. They are not a general test-quality
  score: a test that catches every listed fault can still miss others.
- Caught means "exited non-zero". A test that fails for an unrelated reason
  (for example a crash caused by the fault breaking imports) still counts.
- The fault only exists in the copy. If the test talks to a server started from
  the original project, a shared database or a remote service, it does not see
  the fault and will report `missed`. The test command must start the product
  from its working directory, or `run.reset`/the test must boot it there.
- Linked dependency folders are shared with the original. A test that installs
  or writes into `node_modules` or a virtualenv changes the original's copy of
  it. Nested dependency folders (for example in a monorepo) are not linked.
- Git submodules and files outside the project are not copied.
- Each fault and flow pair costs a full project copy and test run; select the
  flows a fault concerns.
