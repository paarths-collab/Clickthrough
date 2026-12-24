# Approved rules

An audit is only as strong as its definition of "correct". If an agent can
quietly rewrite an expectation so a broken product passes, or mark checks
not applicable to skip them, a green gate means nothing. Clickthrough records
where each expectation came from and who agreed to it and to the plan, and
the release gate notices when an agreed expectation or plan changes.

## Case expectations

Each case in a case card (`.clickthrough/cases/<id>.yaml`, template
`.clickthrough/templates/case-card.yaml`) can carry:

| Field | Meaning |
|---|---|
| `source` | Where the expectation comes from: a document path, a ticket id, `described by <role>`, or `assumption`. |
| `approved_by` | Who approved it, and where: `product owner, in chat`. Written by `ct-approve.py`. |
| `approved_on` | The approval date. Written by `ct-approve.py`. |

A person approves expectations; the agent records it:

```bash
python3 .clickthrough/bin/ct-approve.py cases --by "product owner, in chat" S001-C01 S001-C02
python3 .clickthrough/bin/ct-approve.py cases --by "product owner, in chat" --all
```

The script prints every expectation it records, adds (or updates) only the
`approved_by` and `approved_on` lines of that case in the card, and pins a SHA-256 of the expectation, source,
the flow the case names, approver and date in `.clickthrough/approvals.yaml`.
It refuses a case with no `source` or with `source: assumption`: an
assumption has to be confirmed and given a real source first. It refuses a
case whose card lives outside `.clickthrough/`, because writing the approval
into a product file would change the product fingerprint and stale every
receipt. If any case card cannot be read, or `approvals.yaml` is malformed,
it stops with an error and records nothing. Comments, layout and line
endings in the card are left as they were; if a case entry cannot be edited
that way (the edited card would not parse to the same data), that case is
refused and its card is not changed. Cards, then `approvals.yaml`, are each
written through a temp file and renamed into place, so an interrupted run
never leaves a half-written file. `--all` approves every case that
is not yet approved or changed since its approval. Naming a case that is
pinned but no longer in any card removes its approval. `ct-check.py` never
writes approvals.

Both scripts read every card a surface or goal names with the same loader,
whatever the file name: `.clickthrough/cases/S1.md` holding YAML is checked
exactly like `S1.yaml`. A card that cannot be read is an error when it
belongs to an entity on a P0 flow, and a warning otherwise; it is never
skipped silently.

### What ct-check.py reports

| Situation | Result |
|---|---|
| Pin matches the card | Approved. |
| Approved expectation, source, flow, approver or date edited without re-approval | **Error** naming the case. Restore the approved text, or have a person re-approve it. |
| Card names `approved_by` but there is no pin | **Error**: approvals are recorded with `ct-approve.py`, not written by hand. |
| Pinned case missing from every readable card | **Error**: restore it, or remove the approval explicitly. |
| Case card of a P0 surface or goal cannot be read | **Error** naming the card. |
| No approval | Warning listing the unapproved cases, and how many of them have no `source` or `source: assumption`. Not invalid data. |
| Unapproved case whose `flow` is P0 | Warning, and the verdict cannot be READY: `CANNOT TELL (P0 expectations not approved by a person: ...)`. |
| Unapproved case on a P1 or P2 flow, plan not currently approved | The verdict cannot be READY: priorities are not settled until a person approves the plan. |

A case is P0 when the flow it names is P0. Because the priority decides
whether an unapproved case blocks, priorities are part of the approved plan
(below): an unapproved P1 or P2 case is only excused while the plan approval
is current. Demoting a flow in `flows.yaml` stales the plan and blocks READY
instead of quietly unblocking the case. `--json` output carries
`approvals.unapproved_cases` and `approvals.unapproved_p0_cases` (the cases
that block READY).

### Existing audits

Audits written before these fields load unchanged: no new errors, one warning
listing the unapproved cases, and a verdict of CANNOT TELL instead of READY
until a person approves the P0 expectations. A CI job that runs
`ct-check.py --require-ready` on such an audit exits 2 (valid data, not
READY) until then. Case ids must be unique across all cards, because a pin is
keyed by case id, as receipt `case_ids` already are.

## Plan approval

`coverage.yaml` lets a check be `not_applicable` with a reason, and a surface
or area can be excluded. That keeps audits proportionate, and it is also a
quiet way to skip checks. So the plan is approved by a person:

```bash
python3 .clickthrough/bin/ct-approve.py plan --by "product owner, in chat"
```

The script prints and pins the plan scope in `.clickthrough/approvals.yaml`
under `plan`: approver, date, the scope itself and its SHA-256. The scope is:

- the flow ids in `flows.yaml`, each with its priority;
- every coverage check id with its category, whatever its status, so
  deleting an open check stales the approval;
- every `not_applicable` coverage check, with category and reason;
- every surface with `excluded:` and every area with `status: excluded`,
  with the reason.

Statuses, results and receipts are not part of it, so running flows never
stales the approval. Adding or removing a flow, changing a flow's priority,
adding or removing a coverage check, or adding, removing or re-wording a
not-applicable or excluded entry, does.

The approval is kept in `approvals.yaml`, not in `flows.yaml`, because
`flows.yaml` changes on every run: a file written only by `ct-approve.py` can be
protected byte for byte. `flows.yaml` is protected too, by content:
`ct-guard.py` lets a change through only when it sets what a run writes (for an
existing flow, its `last_run` and `finding`, and its `status` when the new
status is `pass` or `fail`), so a pull request that commits rerun results
passes the guard. Values are compared by type as well as content (`true` is
not `1`, `0` is not `false`, a list is not a `!!pairs` or `!!omap` entry). Any other change is a protected change: a flow added,
removed or reordered, a step, expectation, priority, target or any other flow
field, a status set by hand to anything but `pass` or `fail`, an excluded
surface or area, and everything else outside `flows`. A `flows.yaml` the guard
cannot parse is a protected change as well, and one it cannot read through
(a recursive YAML alias, aliases that expand to more than a million values,
nesting too deep to parse) is "cannot verify", exit 2. See "Protected paths" in
[pull requests](pull-requests.md).

| Situation | Result |
|---|---|
| Pin matches the current scope | Plan approved. |
| No plan approval | Warning `plan not human-approved`. |
| Scope changed since approval | Warning naming the approver and what changed (`flows added: F12 (P0)`, `checks removed: Q04 (recovery)`, `not_applicable added: Q09 ...`), and the verdict cannot be READY: `CANNOT TELL (plan stale: ...)`. |
| No current approval, and something is not applicable or excluded | Warning listing those entries, and the verdict cannot be READY: `CANNOT TELL (plan not human-approved: ...)` or `CANNOT TELL (plan stale: ...)`. |
| Never approved, nothing skipped, every case approved | Reported only; READY is still possible, since every flow and coverage check must run anyway. |

`--json` output carries `approvals.plan` (`approved`, `stale` or
`not human-approved`) and `approvals.plan_gaps`. `auto` mode runs never
approve, so their reports stay visibly "plan not human-approved". The
`ct-run` skill asks for the sign-off once at first setup and again only on a
significant scope change, never per routine run.

Existing audits get the warning and, when they have not-applicable or
excluded entries (the installed coverage template has none until the agent
fills it), a CANNOT TELL verdict until the plan is approved. No new errors.

## Regression test changes

A flow that failed on record, and every flow of a bug marked fixed, has its
test pinned by what ran. Every executed run of it on record, failures and
passes alike, ran with a particular test file, test content and set of shared
test helpers. A later failure never removes an earlier pass, and adding a
record to the history ledger only adds runs to compare with. Whether the rule
applies does not depend on `bugs.yaml` either: deleting the bug, marking it
open or wont_fix, or emptying its flows does not switch it off once a failure
is on record. When the flow's test file now has different content than any of
those runs, `flows.yaml` names a different file, or the shared helpers a run
recorded (`test_support_sha256`, kept in the ledger too) have changed, the gate
cannot tell whether the test still checks what failed: an assertion replaced by
`True`, directly or in a helper, passes as well as a sound rewrite. The gate
compares hashes; it cannot judge whether the new assertions are sound. So a
person reads the change and approves it. A symbolic link in the tests folder
counts by what it points at: the content of a linked file, or of every file
in a linked folder, wherever that lies, so a helper reached through a link is
bound like one kept in the folder.

```bash
python3 .clickthrough/bin/ct-approve.py test F002 --by "product owner, after reading the diff"
```

A test can also import code from outside the tests folder (a `testutils/`
package, or product code). `ct.py run` records in the receipt the project files
the test imports, directly or through other files, that lie outside the tests
folders (a helper kept in `.clickthrough/`, `.claude/` or `.agents/` included;
the run records in `.clickthrough/runs/` are not read), and the compiled
files Python may load for them instead of the source (docs/runner.md), each
with its hash (`test_imports`), their combined hash
(`test_imports_sha256`, kept in the ledger too) and the files whose imports
cannot be followed (`test_imports_unresolved`). It reads them statically, with
the same import reading `ct-affected.py` uses; nothing is executed. A relative
JavaScript or style import is also looked up on disk under each name it may
mean, so a helper reached through a link, in another letter case on a disk that
ignores case, or one Git ignores is recorded too. When several of those files
exist (`made.ts` and a compiled `made.js` that Git ignores), each is recorded.
Two kinds of ignored files are not: those in an installed or built folder
(`node_modules/`, `dist/`), and, outside the tests folders, those in a folder an
import covers as a whole (a glob, a path computed at run time, a folder with a
`package.json` or without an index file) when Git lists other files there. In a
file reached through a link, a relative import is looked up beside the link and
beside the real file, where Node looks, and what is found in either place is
recorded; when it leads outside the project, the linked file is listed in
`test_imports_unresolved`. Only for a
flow with a failure on record: when those files now differ from what any run of
it on record imported, the change is held like a changed shared helper:
`CANNOT TELL (test changed since its flow failed, not approved by a person:
...)`, or `CANNOT TELL (files a test imports changed since its flow failed,
not approved by a person: F002 clickthrough-tests/F002.py imports
testutils/checks.py; a person who reviewed the change approves it with
ct-approve.py test FLOW --by NAME)` when only those files changed, until a
person approves the test. The imported files are compared with those of the
failing run, so the verdict dates the change from the failure, also for a
regression test: in an honest fix of a module the test loads in process, the
files changed before the fix was proven. The warning, the verdict and `--json`
(`regression_tests_changed[].imports_changed_files`) name the files that
changed, so the person knows which diff to read. For a flow whose test file is a
wrapper `ct-adopt.py wrap` writes, the test hash covers only the wrapper, so
the adopted test it runs (for Go, the package's `*_test.go` files) is recorded
in `test_imports` too, with what that test imports: an adopted test weakened
after its flow failed is held the same way, rather than read as a product fix.
A failure recorded before receipts
kept that hash cannot show what the test imported then: when the test now
imports anything from outside the tests folder, the gate holds it and says it
cannot tell (`CANNOT TELL (files a test imports cannot be compared with those
of its failure, which was recorded before receipts kept them, not approved by
a person: F002 clickthrough-tests/F002.py imports testutils/checks.py; ...)`,
naming the files it imports now; `--json` lists the runs of that failure in
`regression_tests_changed[].imports_unrecorded_in`), so a person reviews them
and approves it once. A flow with no failure on record is
not held for it. Product code the test imports counts too, so a fix in a module
the test imports needs the same approval.

This pins the test file, its SHA-256, the hash of the shared helpers and the
hash of the files it imports from outside the tests folder, with approver and
date, in `.clickthrough/approvals.yaml` under `tests`. A pin of
other content does not count, so editing the test or a helper again needs a
new approval. A shared helper change touches every flow that uses it: one
person approves them in one command, naming each flow
(`ct-approve.py test F002 F003 --by ...`) or with `--all-changed`, which
approves every flow the gate lists as changed and not approved and prints each
one. If any named flow cannot be approved, nothing is.

| Situation | What ct-check.py reports |
|-----------|--------------------------|
| Regression test of a fixed bug changed, moved or its helpers changed since a run on record, no matching approval | Warning naming the bug, flow and file, and the verdict cannot be READY: `CANNOT TELL (regression test changed since the fix was proven, not approved by a person: B001 F002 clickthrough-tests/F002.py; a person who reviewed the change approves it with ct-approve.py test FLOW --by NAME)`. |
| Same for a flow that failed on record, no bug marked fixed names it | `CANNOT TELL (test changed since its flow failed, not approved by a person: F002 clickthrough-tests/F002.py; a person who reviewed the change approves it with ct-approve.py test FLOW --by NAME)`. |
| Only the files the test imports that no helper hash covers (outside the tests folder, or ignored or compiled files in it) changed | The same, naming them: `CANNOT TELL (files a regression test imports changed since its flow failed, not approved by a person: B001 F002 clickthrough-tests/F002.py imports app/store.py; a person who reviewed the change approves it with ct-approve.py test FLOW --by NAME)`. |
| Same, with an approval of the current content | Warning naming who approved it and when; READY is possible, and the READY verdict names the approval: `READY (regression test of B001 (F002 clickthrough-tests/F002.py) approved by Dana Lee on 2026-01-03)`, or `test of F002 (...) changed after its flow failed approved by ...`. |

`--json` lists them in `regression_tests_changed` (bug, flow, test file, the
file that proved the fix, the proving run, `changed`, `moved` or
`helpers_changed` or `imports_changed`, and
`approved_by`/`approved_on` or null). Once a run with the edited content is on
record, restoring the old content no longer matches every run either, so only
an approval clears it; the warning says which applies. `ct-history.py bugs
--fail-on test_changed` reports the same findings, from the same function.

### What a READY verdict names

The gate does not judge who may approve: an approval is a name and a date, and
the session that built a change can type any name. So a READY that rests on an
approval or an edit that unlocked it says so in the verdict line itself:

- each changed test of a flow with a failure on record (or of a fixed bug)
  that was approved, with approver and date, as above;
- each critical or high bug found by running (`how_known: ran`, or a bug
  relabelled `traced` or `read` that `found_in.run`, `proof` or a ledger
  snapshot marks as run) closed with
  no failing run of its flow on record before the fix, with who accepted that
  under `fix_without_failing_run` and why (`docs/runner.md`). `--json` lists
  these under `fixed_without_failing_run`; and each such bug closed with
  only an agent-reported failure before the fix under
  `--accept-agent-reported` (`fixed_against_agent_reported_failure`);
- failing flows below P0, with who approved the plan that set those
  priorities and when: `READY (1 lower-priority flow failing: F002, under the
  plan approved by product owner on 2026-01-03)`;
- each bug with a severity below `high`, whatever its status, while an
  earlier `ct-history.py snapshot` recorded it as `critical` or `high` (a bug
  marked `fixed` or `duplicate` is also judged at that recorded severity, so
  lowering it in the same edit does not skip its fix proof):
  `bug B007 lowered from high to low since the ledger snapshot of
  2026-01-02`. `--json` lists these under `severity_lowered`. A snapshot
  records every bug's severity and status in the ledger whenever they changed
  since the last one, so a severity lowered before any snapshot recorded it
  is not seen;
- each bug a snapshot recorded as `critical` or `high` that `bugs.yaml` no
  longer lists, deleted or re-filed under another id:
  `not in bugs.yaml, recorded as blocking in the ledger: B007 (high, open,
  snapshot of 2026-01-02)`;
- each flow with an executed failure on record that `flows.yaml` no longer
  lists, removed or renamed: `not in flows.yaml, failed on record: F002 (run
  ...)`. `--json` lists both under `vanished_from_registry`. They stay named for
  as long as the history holds them; the gate cannot tell a duplicate removed
  on purpose from a failure hidden by renaming.

The history these rules read is the live receipts plus the ledger
(`.clickthrough/history.jsonl`). A ledger record stays when the receipt at its
key is emptied, replaced or loses its `run.json`, and relabelling a recorded
failure as not checked afterwards does not remove it. A failing receipt in which
no step could run observed nothing: it is no failure for the flaky rule, a bug
coming back or the fix proof, before and after pruning. A bug that came back is
fixed again once the flow passes on the current product, which is not the one
that failed, with an unchanged or approved test; a failure a person excused
under `flaky` does not count. The gate's way out follows the latest pass after
the failure: a pass on the product that failed is a flaky result (fix it, or
have a person excuse the failure under `flaky`); a pass on another product that
is no longer the current one is no flaky result, only out of date, so the flow
must be rerun on the current product. `ct.py run` lists each attempt in its run's
`run.json`, with the flow it ran for (`attempt_flows`); a listed receipt that is
not in the ledger and is gone, no longer reads as a valid receipt (emptied,
broken) or names another flow makes the verdict CANNOT TELL (snapshot before
pruning).

A bug found by running needs its proof files under `.clickthrough/proof/`,
which the installer keeps out of Git (it may hold personal data). A clone or a
CI checkout does not have them, so commit the ledger: run `ct-history.py
snapshot` and commit `.clickthrough/history.jsonl`. When the proof files are
missing and the ledger file records an executed failure of one of the bug's
flows, that record stands in for them and the gate only warns. When
the last commit holds the ledger, the ledger on disk must be that file plus new
lines, compared line by line (so a CRLF checkout reads the same), whatever the
Git index says. Inside a Git repository git must answer: when it refuses (a
checkout owned by another user that git does not trust, a damaged repository
such as a branch ref holding garbage or a lost object store), or when HEAD is a
branch with no commit while other refs have commits (an orphan branch), the
ledger cannot be compared, which is an error and CANNOT TELL, not a pass;
outside a repository, or before the first commit (no ref names any commit),
nothing is compared. A
rewrite that was itself committed is
caught only by `ct-guard.py` against a trusted base. The guard keeps
`.clickthrough/history.jsonl` append-only by default (new lines at its end pass,
a removed or altered line is a change), so run it against a trusted base, as the
CI template's protected-paths job does. Do not also pass the ledger with
`--path`: that compares it as an ordinary file, so every normal append is
reported as a change.

## Seeing what was agreed, and the inventory review

`ct-approve.py list` writes nothing. It prints each approved case with its
expectation, source, approver and date and whether the approval is still
current, then the cases not approved yet, the plan approval, the inventory
review, each test approval (current when the gate counts it, by the gate's own
rule; otherwise what changed since, a missing approver, or cannot tell when the
test file cannot be read) and the changed
tests still waiting for a person's approval (`--json` for the same as data:
`tests` and `tests_waiting`).

`ct-approve.py inventory --by WHO --notes WHAT` records that a person
reconciled `.clickthrough/inventory.json` (its scan limits, the runtime and the
docs) as `inventory_review` in flows.yaml. It pins the entry points the reviewer
saw (`items_sha256`, `items_count`), so the review stays current across product
edits that change no entry point, and the gate asks for a new one when an entry
point is added, removed or renamed. Entry points observed in captured traffic
count too: a run that shows one the inventory does not list makes the inventory
out of date, and once regenerated the review is stale
([API from traffic](api-from-traffic.md)). The inventory also records the version
of `ct-inventory.py` that wrote it (`scanner_sha256`): after an upgrade the gate and
`ct-approve.py` read an inventory from the older scanner as out of date, so routes
the new scanner discovers make the review stale once the inventory is regenerated.

## What this does not protect against

The pin detects an edit made without re-running the approval. It does not
prove a person approved anything: an agent with write access can run
`ct-approve.py` itself or rewrite `.clickthrough/approvals.yaml`. The boundary
is review of that file. Commit it and keep it among the protected paths that
`ct-guard.py` compares against a trusted base revision. In an installed project
the guard is `.clickthrough/bin/ct-guard.py`, and this file and
`clickthrough-tests` are in its default set:

```bash
python3 .clickthrough/bin/ct-guard.py --base BASE_COMMIT
```

In CI, run the base revision's copy of the guard, not the pull request's: the
`protected-paths` job of the CI template (`.clickthrough/templates/ci-github.yml`) does that. See "Protected
paths" in [pull requests](pull-requests.md), which also covers CODEOWNERS.

Any change to the file then needs independent review. An edit to an
approved case (its expectation, source or flow) or to the approved scope
(flow ids and priorities, coverage checks, skips and exclusions) shows up as
a pin mismatch or a stale plan. That does not make the other files safe to
leave unreviewed. `flows.yaml` changes on every run, so the guard protects it
by content, not byte for byte (run results pass, every other change is
flagged), and not everything in it is pinned: which surfaces a flow
touches, which card a surface or goal points to, and which goal a flow
serves all change which cases count as P0, and none of them is in a pin.
Review changes to `flows.yaml` in the pull request like code. Nothing here
checks that the approver named in `--by` is real or entitled to approve.

The imports a test reaches outside the tests folder are read, not observed.
An import by a computed name (`importlib.import_module(name)`, `__import__`
of a variable, `runpy`), code run from text with `exec`, `eval` or `compile`
(`exec(open('testutils/checks.py').read())`), a subprocess, `sys.path` changes
the reading cannot see, and imports in languages the reading does not know
(JavaScript and style sheets outside the tests folder are read; others are
not) are not followed. A Python file that imports by a computed name or runs
code from text is listed in the receipt's `test_imports_unresolved` with the
reason. A Python file is read only when it is UTF-8 text (a byte order mark
is fine) with LF or CRLF line endings: one with a CR not followed by LF (Python
ends a line there, which can move a coding line) or bytes that are not UTF-8
is not read at all, nor is one with a coding line naming another encoding
than UTF-8 or one Python does not know (`# coding: utf-7`, where `+AAo-` is a
line break; `# vim: set fileencoding=ascii :` too). A coding line is what
Python takes for one: a comment in the first line, or in the second after a
blank or comment first line; `coding:` in a docstring or in code is not one.
Such a file is listed in `test_imports_unresolved`, and the run does not
bind: the runner warns, and the gate (which reads the files again) answers
CANNOT TELL with a reason that says to save the file as UTF-8 with LF or CRLF
line endings, or, for a coding line, to change that line to `utf-8` or
remove it. The test file is read as Python whatever its name when Python may run
it: one named `.py`, one without an extension (`python3 clickthrough-tests/F002`),
one whose first line names Python, or one that reads as Python (a name for
JavaScript or a style sheet is read as that). A run in which Python runs the
test file (`python3 FILE`, `uv run python FILE`, or a Python first line) binds
only when that file is Python source the Python running `ct.py` (and, when
the gate checks it again, the Python running `ct-check.py`) parses and its
name is not one for JavaScript or a style sheet: compiled bytecode
(`F002.pyc`), an archive, newer syntax, a test file larger than 4 MB or a Python
test named `F002.js` leaves the run unbound (docs/runner.md), since what it imports would be in no hash. Any
other file Python reads that this Python cannot parse (a helper in newer
syntax, or a shell script without an extension), or that is larger than 4 MB, is listed in
`test_imports_unresolved`. A subprocess is not listed: it is how a test drives the product from
outside. A shell test is not read for imports: one that names Python does not
bind (docs/runner.md), but only the test file itself is read for that word,
not a script it runs with `.` or `source`, so a sourced helper that starts
Python with options of its own is not seen. Either way what such a file loads is not hashed, so a change there is
not held. A module name that could
mean several project files counts as all of them, except a standard-library
name (`json`, `logging`, `http`): a project file of that name counts only at
the project root or beside the test, where Python finds it ahead of the
standard library, so a test that drives the product through `subprocess` is
not tied to an `app/subprocess.py`. One put ahead of the standard library from
another folder with `sys.path.insert` is not seen.

Files a test reads as data are not recorded at all: a file it opens
(`open('testdata/expected.json')`, `Path(...).read_text()`, `json.load`)
outside the tests folder is in no test hash, only in the product fingerprint.
So expected values kept in such a file can be changed together with the
product (the original bug put back, and the expected value changed to the
broken output), and the gate gives READY: the test and its imports are
unchanged, and the product changed anyway. This is not closed because the gate
cannot tell an expected value from the product state a test checks: a test
that reads the product's own output or data file (`value.txt`, a database, a
report the product writes) reads it the same way, and holding every such
file after a failure would hold every honest fix. Keep expected values in the
test file or under `clickthrough-tests/`, where the test hash or the shared
helper hash binds them and a change after a failure needs a person's
approval; review a change to a file a regression test reads in the pull
request.
