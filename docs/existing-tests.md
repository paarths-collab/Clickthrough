# Reusing the tests a project already has

Most projects already have end-to-end or integration tests. `ct-adopt.py` helps
a team point Clickthrough flows at those tests instead of rewriting them. It is
deterministic: no network, no model calls, and it never marks a flow passed.

```bash
python3 .clickthrough/bin/ct-adopt.py scan                 # what tests exist, per runner
python3 .clickthrough/bin/ct-adopt.py propose              # which flows/surfaces they might cover
# a person or agent reviews .clickthrough/adopt-proposals.yaml and sets status: accepted
python3 .clickthrough/bin/ct-adopt.py wrap --proposal P001 --script > clickthrough-tests/F001-adopted.sh
python3 .clickthrough/bin/ct.py run --flow F001 --run-id RUN_ID --target local \
  --environment 'local stack v1' --update -- bash clickthrough-tests/F001-adopted.sh
```

## What an adopted test proves, and what it does not

An adopted test proves **what that test asserts**: each reported test becomes one
observation whose `expected` is the test's name, `observed` is the reporter's
outcome and failure message, and `passed` is the reporter's own result.

It does **not** prove the flow's `persisted` or `side_effects` claims (a saved row,
a sent email). A test that clicks Save and sees "Saved!" says nothing about the
database. For those claims declare **probes**, which the runner checks itself
before and after the test: see [outcome-checks.md](outcome-checks.md). The same
goes for any step of the flow that the adopted test does not cover. Treat a
proposed match as a hypothesis about coverage, not as coverage.

Other limits worth knowing:

- The receipt hashes the wrapper script (the flow's `test_file`) and the product
  content, which includes the adopted test file. Editing the adopted test
  therefore invalidates the receipt, as it should. The receipt also records the
  adopted test in `test_imports`, so for a flow that failed on record an adopted
  test changed afterwards is held until a person approves it
  ([approved rules](approved-rules.md)). An adopted test that Git
  ignores, or one outside the project, is in no hash, so its wrapper does not
  bind: keep the test in the project and let Git track it.
- The wrapper binds only as the exact text `wrap` writes, LF line endings and
  the line break at its end included. The installer writes
  `clickthrough-tests/.gitattributes` (`*.sh text eol=lf`) so a checkout with
  `core.autocrlf` keeps it at LF; a project that already keeps a
  `.gitattributes` there adds that line itself.
- The raw reporter output is kept as run evidence (`adopt-report.xml.txt` or
  `adopt-report.json`). It is not redacted: it stays in the private run folder.
- A passing adopted test says nothing about the tests it shares a file with, unless
  you wrap the whole file. `--case` narrows the run to one case.

## scan

`scan` walks the project (skipping `node_modules`, virtualenvs, build output,
symlinks and Clickthrough's own folders) and lists, per file, the runner, why that
runner was chosen, the test case names and the command that runs the file or one
case. Add `--json` for everything.

| Runner | Found from | Case names from |
|---|---|---|
| Playwright | `playwright.config.*` (reads a simple `testDir`), `@playwright/test` imports | `test(`, `test.describe(` |
| Cypress | `cypress.config.*` (reads a simple `specPattern`), `*.cy.*` files | `it(`, `describe(` |
| Jest | `jest.config.*`, `jest` in `package.json` | `test(`, `it(`, `describe(` |
| Vitest | `vitest.config.*`, `vitest` in `package.json`, `from 'vitest'` imports | same |
| pytest | `pytest.ini`, `pyproject.toml`, `tox.ini`, `setup.cfg`, `conftest.py`, or `test_*.py` / `*_test.py` | `def test_*`, `Test*` classes |
| Go | `*_test.go`, `go.mod` | `func TestXxx(t *testing.T)` |
| RSpec | `*_spec.rb`, `.rspec`, `spec/spec_helper.rb` | `it`, `specify`, `scenario`, with `describe`/`context` |

When both Jest and Vitest are present, a file that imports `vitest` is Vitest and
the rest are Jest; a file under a Playwright `testDir` or importing
`@playwright/test` is Playwright. Test-like JS/TS files that fit no configured
runner are listed as unassigned instead of guessed.

**Names are parsed statically with regular expressions and may miss dynamically
generated tests** (loops, tables, `it.each`, computed titles, helpers). Nesting
(`describe` > `it`) is inferred from indentation. Treat the list as a map, and
check the test file when a name matters. A runner command for a case uses the
runner's own name filter (`-g`, `-t`, `::name`, `-run`, `file:line`); Cypress has
no built-in case filter, so it is only run per spec file.

## propose

`propose` compares each test file with the registry and prints, for every match,
the evidence and a confidence label. It looks at flows with no `test_file`, and at
surfaces that no flow lists and that are not `excluded`. The signals, all visible:

| Signal | Meaning |
|---|---|
| route | A path or URL string in the test (`'/projects/demo'`, `goto(...)`) equals or glob-matches a surface `location` or `covers` entry. `:id`, `{id}` and `[id]` segments are wildcards. |
| path | The test file's own path matches a surface `covers` glob such as `src/app/projects/*`. |
| text | A quoted string or test id in the test also appears in the flow's steps or the surface name. |
| words | The file name and case names share words with the flow title (or surface name). |

Confidence: **high** = a route match plus at least one other kind of signal;
**medium** = a route match alone, or a path match plus another signal, or a total
score of 4 or more; **low** = anything else that scored at least 2. Weak single-word
matches are dropped. Each flow or surface gets its best three files.

The result is written to `.clickthrough/adopt-proposals.yaml`, the only file
`propose` writes (`--no-write` prints only). It goes through a new randomly named
file in the same folder and is never written through a symbolic link: if
`.clickthrough/` or `adopt-proposals.yaml` is a link, `propose` stops with exit 1
and writes nothing.

```yaml
proposals:
- id: P001
  target: {kind: flow, id: F001, title: Owner adds a task from the project page}
  test: {file: e2e/projects.spec.ts, runner: playwright, cases: [Projects owner adds a task ...]}
  confidence: high
  evidence: ["test contains route '/projects/demo' which matches S001 location/covers '/projects/*'", ...]
  status: proposed        # a person or agent changes this to accepted (or rejected)
```

It never edits `flows.yaml` and never marks anything passed. Running it again keeps
ids and accepted/rejected decisions; a decided proposal that no longer matches is
kept and marked `stale`.

## wrap

`wrap --proposal P001` refuses a proposal whose status is not `accepted`. Then it
prints the `ct.py run` command and the wrapper script (`--script` prints only the
script so it can be redirected into `clickthrough-tests/`). Set the flow's
`test_file` to that script. For a proposal that targets a surface, add a flow for
it first and pass `--flow F###`. The wrapper:

1. removes any report left from an earlier run, then records the start time
   (whole seconds, because some filesystems keep file times to the second),
2. runs the existing test with a JUnit or JSON reporter writing into
   `CT_EVIDENCE_DIR`,
3. runs `ct-adopt.py from-junit|from-json` with `--since <start>` to write
   `CT_ASSERTIONS_FILE`,
4. exits with the test command's exit code (or the converter's, if the test command
   succeeded), so a failing test run fails the flow even if conversion succeeded.

| Runner | Reporter used |
|---|---|
| Playwright | `--reporter=junit`, `PLAYWRIGHT_JUNIT_OUTPUT_FILE` |
| Cypress | `--reporter junit --reporter-options mochaFile=...` |
| pytest | `--junitxml` |
| Jest | `--json --outputFile` |
| Vitest | `--reporter=json --outputFile` |
| RSpec | `--format json --out` |
| Go | `go test -count=1 -json` redirected to the report |

`scan` does not detect the next three, so `wrap` does not write a wrapper for
them; write one by hand in the same shape (delete the old report, record the
start, run, convert with `from-junit --since`, keep the test's exit code). The
gate binds a shell test that names Python only when it can check it, so a
wrapper written by hand binds only when it is the text `wrap` writes with two
lines changed: the comment on its second line and the line that runs the test.
That runner line must not name Python (`python`, `pypy`, `pytest`, `pycache`,
any case, or `py.test`), and the program it runs must be one of `npx`, `node`,
`bun`, `deno`, `mocha`, `jest`, `vitest`, `playwright`, `cypress`, `go`,
`bundle`, `rspec`, `ruby`, `tsx` or `ts-node`, given without a path (the gate
checks it by name only). So a Python runner such as `python3 -m xmlrunner`,
`pytest` or `behave` cannot be wrapped this way:
run unittest tests with `pytest --junitxml` through a pytest wrapper `wrap`
writes, or as `python3 -m unittest FILE` with a test that writes its own
assertions. Copy this one for Mocha and change only those two lines (for a JSON
report, start from a wrapper `wrap` writes for Jest instead):

```bash
#!/usr/bin/env bash
# Written by hand for flow F1: runs the existing Mocha test test/cart.spec.js
# and turns its reported results into Clickthrough assertions. It proves what that test asserts.
# It does not prove the flow's persisted/side_effects claims; declare probes for those (docs/outcome-checks.md).
set -u
: "${CT_ASSERTIONS_FILE:?run this through ct.py run --flow ... -- bash <this file>}"
EVIDENCE="${CT_EVIDENCE_DIR:-$(dirname "$CT_ASSERTIONS_FILE")}"
REPORT="$EVIDENCE/adopt-report.xml"
rm -f "$REPORT" "$REPORT.txt"  # a report left from an earlier run must not be read as this one
STARTED=$(date +%s)
npx mocha test/cart.spec.js --reporter mocha-junit-reporter --reporter-options mochaFile="$REPORT"
CODE=$?
python3 .clickthrough/bin/ct-adopt.py from-junit "$REPORT" --since "$STARTED" --out "$CT_ASSERTIONS_FILE" --case-id S1-C1
CONVERT=$?
cp "$REPORT" "$REPORT.txt" 2>/dev/null  # the runner hashes .txt/.json artifacts, not .xml
if [ "$CODE" -ne 0 ]; then exit "$CODE"; fi
exit "$CONVERT"
```

The `--case-id` and `--check-id` options at the end of the converter line may
be changed too; any other change (another line, an option of `python3`, CRLF
line endings) makes it a shell test like any other, which does not bind
because it names Python. Only the runner line is read for Python: what it
runs, and a script it sources, are not (docs/runner.md lists that limit).

| Runner | Reporter to use | Watch out for |
|---|---|---|
| Mocha | `mocha-junit-reporter` (`--reporter mocha-junit-reporter --reporter-options mochaFile=...`) | Pending tests are left out unless `includePending=true`. A spec file that cannot load writes no report, so the converter fails with "report not found". mocha-junit-reporter 2.2.1 crashes under Mocha 12; Mocha 11 works. |
| Node's built-in runner | `node --test --test-reporter=junit --test-reporter-destination=...` | Names show `&quot;` where the test has `"` (the reporter escapes twice). A file that cannot load is recorded as a failed test named after the file. |
| unittest | `unittest-xml-reporting` (`python3 -m xmlrunner`) | It writes **one XML file per test class** and `from-junit` reads one file: convert one class per flow, or run the same tests with `pytest --junitxml` (pytest runs `unittest.TestCase` classes and writes one file). A runner line naming Python does not bind (above): use a pytest wrapper `wrap` writes. |

`ct-adopt.py` does not run any of these tools itself. The converters were checked
against reports written by real installs: pytest 9.2 (`--junitxml`), Jest 30.5
(`--json`, and jest-junit 17.0), Vitest 5.1 (`--reporter=json` and `junit`),
RSpec 3.13 (`--format json`, and rspec_junit_formatter 0.4.1), Mocha 11.8 with
mocha-junit-reporter 2.2.1, Node 26's built-in runner (`junit`) and unittest with
unittest-xml-reporting 4.0. Each suite had nested groups, skipped, failing and
erroring tests, parametrized cases, unusual names, a file that cannot load and a
500-test file, and every count matched the framework's own summary line, except
where the reporter itself leaves an item out (above). **Not run: Go, Playwright
and Cypress**, and the wrappers as `wrap` writes them were not run end to end
(for example `bundle exec rspec`, which needs a Gemfile; plain `rspec` was used).
For those, the flags follow each tool's documented options: run the generated
command once by hand before relying on it. A runner that is not installed fails
the test command, the report never appears, and the flow fails with "test wrote
no observed assertions".

## from-junit and from-json

```bash
ct-adopt.py from-junit report.xml  --since 1730000000 --out "$CT_ASSERTIONS_FILE"
ct-adopt.py from-json  report.json --since 2026-01-05T10:00:00Z
```

`from-json` recognises Jest/Vitest JSON, Playwright JSON, RSpec JSON and
`go test -json` lines. Rules:

- A report with **zero tests** is refused.
- A report where **every test was skipped** is refused.
- A report **older than `--since`** is refused as stale. The file modification time
  is always compared. Times recorded inside the report are compared too, with
  2 seconds of slack: Jest/Vitest `startTime`, Playwright `stats.startTime`, every
  JUnit `<testsuite timestamp>` and every `go test -json` event `Time`. A JUnit
  timestamp without a time zone is only called stale when it is older than
  `--since` in every zone. A timestamp of exactly `1970-01-01T00:00:00` is a
  placeholder, not a time: jest-junit writes it for a test file that failed to
  load (with `reportTestSuiteErrors`), so it is ignored, and that file's load
  error is recorded as a failed observation. RSpec JSON records no start time, so only the file time
  is checked for it. Because the wrapper deletes the old report before the run, a
  report that is present afterwards was written by this run even when it is
  within the same second as the start.
- Skipped tests in an otherwise executed report are recorded as `passed: false`
  ("skipped: the test did not run"), because a skipped test is not evidence. Pass
  `--allow-skips` to leave them out; the count is printed on stderr, which the
  runner keeps in `output.txt`.
- A pytest expected failure (`xfail`, written as `<skipped type="pytest.xfail">`)
  is recorded as "expected failure (xfail)" with `passed: false`: it is not
  evidence that the flow works, and `--allow-skips` does not leave it out. pytest
  writes `xfail(run=False)` with a message starting `[NOTRUN]`, but an xfail that
  ran and whose reason starts with that text is written identically, so the report
  cannot say whether it ran: such a test is recorded the same way (not passed,
  never left out) with "it may not have run". An unexpected pass keeps pytest's own result: a
  non-strict `xpass` is written as a plain pass and counts as passed; with
  `xfail_strict` it is a failure.
- JUnit `failure` and `error` and the other runners' failed states are `passed:
  false`, with the failure message. When a JUnit element has both a `message`
  attribute and a body, both are kept: the attribute, then the first and last
  line of the body (a pytest collection error's attribute is only "collection
  failure"; the missing module is at the end of the body). A Playwright test that passed only after a
  retry (`flaky`) is `passed: false`.
- Duplicate test names are prefixed with their class or package.
- A suite that cannot run (a Jest syntax error, a Go build failure, a Playwright
  global error) becomes a failed observation rather than disappearing.
- So does a failure outside any test case, even when every test passed: a Go
  package that fails while its tests pass (for example `TestMain` exiting 1), RSpec
  `summary.errors_outside_of_examples_count` above zero, a Jest/Vitest test file
  whose `status` is `failed` with no failed test, or a `numRuntimeErrorTestSuites`
  larger than the suite errors already recorded, Playwright top-level `errors`, and
  a JUnit `<error>` or `<failure>` directly under a `<testsuite>` or `errors` plus
  `failures` attributes that count more than the failing test cases in it.
- A JUnit `<testsuites>` root whose `errors` plus `failures` count more than the
  failures recorded in the report gets one failed observation too. A differing
  `tests` count is not used: reporters disagree on whether skipped and todo tests
  count.
- `--case-id` and `--check-id` attach those ids to every assertion.

**ct-adopt cannot see a test that is not in the report.** Some reporters leave
out a test file that failed to load, and leave no count or attribute that shows
it; the rest of the report then converts as if that file did not exist:

- **jest-junit** by default writes nothing for a file that fails to load (a
  syntax error, a missing module), and its totals do not count it. Set
  `reportTestSuiteErrors: true` in its options (or
  `JEST_JUNIT_REPORT_TEST_SUITE_ERRORS=true`): the file then appears as a suite
  with an error, which is recorded as a failed observation. Better, use Jest's
  own `--json --outputFile`, as the wrapper does: it lists the file and the
  failure. jest-junit also leaves out `test.todo` tests.
- **mocha-junit-reporter** leaves out pending tests unless `includePending` is
  set, and writes no report at all when a spec file cannot load (the converter
  then fails with "report not found").

The wrapper also exits with the test command's own exit code, so a run in which
a file failed to load still fails the flow; the converted assertions are just
missing that file.

Text from reports is untrusted. Control characters, ANSI codes and bidirectional
overrides are removed, whitespace is collapsed, secrets are redacted with the same
`redact` the runner uses, names are capped at 200 characters and messages at 400,
reports over 20 MB or with more than 2000 tests are refused, and XML with a
`DOCTYPE` or `ENTITY` declaration is rejected in any encoding (UTF-8, UTF-8 with a
byte-order mark, UTF-16): the XML parser refuses the declaration before any entity
could be expanded. Characters XML forbids (control characters other than tab and
line breaks), raw or as `&#27;`-style references, are replaced by a space in a
UTF-8, ASCII or 8-bit Latin JUnit report before it is read, together with the
terminal colour code they start (`ESC[`, digits and semicolons, a letter): Node's
JUnit reporter and jest-junit copy a coloured assertion message into the XML as
is, and one such character would make the whole report unreadable. stderr then
says how many were removed. Text from a test must never change the markup around
it, or a failing test case could become comment or CDATA text and vanish: so each
is replaced by a space rather than deleted (deleting could join `-` and `->` into
`-->`), a colour code ends only at a letter (a code cut off before it cannot take
the `]` of a `]]>`), and if the counts of `<`, `>`, `]]>`, `-->`, `<!--` or
`<![CDATA[` would differ after cleaning, the report is refused. Declarations are refused
after that exactly as before. The result must pass the runner's own
`assertion_problem` check before it is written.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Done. For `from-*`, assertions were written; failing tests are recorded as `passed: false`, not as an error. |
| 1 | Missing or malformed input: unreadable or invalid `flows.yaml`, proposals file, report, `--since`; a proposal that is not accepted or not found. Nothing is written. |
| 2 | Command line usage error (for example `--since` missing). |
| 3 | The report is refused as evidence: zero tests, only skipped tests, stale, or too many tests. |

A malformed `package.json` during `scan` is a warning, not an error.
