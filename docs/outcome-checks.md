# Outcome checks: the runner checks what was saved

A flow's `persisted` and `side_effects` say what the product must leave behind:
a saved row, a sent email, an uploaded file. Without probes, the only thing that
says those happened is the flow's own test, writing its own observations to
`CT_ASSERTIONS_FILE`. The test marks its own homework.

A **probe** is a check declared in `.clickthrough/flows.yaml`, which a person
reviews, and run by `ct.py run` itself, outside the test process. The runner runs
each probe twice:

1. **Before the test.** The expected state must be **absent**.
2. **After the test.** The expected state must be **present**.

| Before | After | Verdict | Flow |
|---|---|---|---|
| absent | present | `pass` | can pass |
| present | present | `proved_nothing` | **fails**: stale data would pass this probe |
| any | absent | `fail` | **fails** |
| could not run or decide | any | `error` | **fails**: stale data is not ruled out |
| any | could not run or decide | `error` | **fails** |
| not run here | not run here | `skipped` | test result stands, but **not verified** for READY |

A failing, erroring or proved-nothing probe fails the flow even when the test
passed and exited 0. Anything that goes wrong while a probe is evaluated (a
timeout, a refused redirect, an unexpected exception) is recorded as that
probe's `error`; it never aborts the run after the test has run.

## Declaring probes

```yaml
flows:
  - id: F001
    persisted: ["tasks row with this title under this project"]
    side_effects: ["welcome email to the new member"]
    probes:
      - id: task-api
        kind: http
        backs: "tasks row with this title under this project"
        path: /api/projects/demo/tasks?title=ct-F001-task
        status: 200
        json: {"/items/0/title": "ct-F001-task"}
      - id: task-row
        kind: command
        backs: "tasks row with this title under this project"
        run: [python3, clickthrough-tests/probes/task-exists.py, ct-F001-task]
        stdout_contains: "1 row"
      - id: welcome-mail
        kind: file
        backs: "welcome email to the new member"
        path: tmp/mail-outbox
        contains: "Welcome to demo"
```

Every probe has:

- `kind`: `http`, `command` or `file`.
- `backs`: one of the flow's `persisted` or `side_effects` entries, repeated
  exactly. It says which claim the probe proves.
- `id` (optional, default `probe-<n>`), `timeout` in seconds (default 10, at most
  120), and `before` (default `true`; see below).

| Kind | What it does | Assertions |
|---|---|---|
| `http` | `GET` a `path` on the local target's own base URL (the target's `url`, else `run.base_url` for the target named `local`) | `status` (default: any 2xx), `body_contains`, `body_excludes`, `json` (JSON pointer to expected value) |
| `command` | runs an argument array from the project root | `exit_code` (default 0), `stdout_contains`, `stdout_excludes` |
| `file` | looks at a file, or every file under a folder, inside the project | `exists` (default true), `contains` |

Use a value the test creates fresh (a unique title, a new email address), so the
before-check can see it is absent. A probe for a deletion asserts absence
(`body_excludes`, `exists: false`): it then holds after the test and not before.

An `http` probe without `status` requires a 2xx response: a 500 error page
contains none of your item either, so `body_excludes` alone would otherwise
pass when the app is broken. For a deletion that answers 404, declare
`status: 404`, preferably with `body_contains` on the app's own not-found text,
or probe a list endpoint that answers 200 with `body_excludes`.

`json` compares type-strictly: `true`/`false` match only booleans, `null` only
null, strings only strings, so `true` never matches `1` and `"1"` never matches
`1`. Numbers compare by value (`1` matches `1.0`), because JSON has one number
type. Lists compare in order; objects must have the same keys. Pointers follow
RFC 6901 (`~1` for `/`, `~0` for `~`); an array index is ASCII digits with no
leading zero. A pointer that breaks these rules (such as `/items/01`) is refused
when the probes are validated.

A `file` probe on a path the test itself can write proves only that the file
exists, not that the product made it: the test can create the file and the probe
passes. Point a `file` probe at output only the product writes (an export, an
upload store, a log the app owns), and prefer an `http` or `command` probe that
asks the product itself.

`before: false` turns the before-check off for a probe whose state cannot be made
absent first. Its pass is recorded with "before-check turned off: stale data not
ruled out". Prefer fresh data.

## Results

The runner writes `probes.json` into the attempt's evidence folder (hashed like
every other artifact) and adds to the receipt:

- one assertion per probe with `"source": "runner"` and `probe_id`, so the
  receipt's pass/fail rules cover probes like any other observation;
- `outcome_checks`: `checked_by: runner`, `probes_sha256` (the declared probes),
  each probe's verdict with the before and after observations (a `skipped`
  probe has a `reason` instead), `claimed_by_test_only`, and `skipped`, a
  summary of the probes that did not run, when any did not.

A skipped probe adds no assertion, so the test's own result stands, but the
release gate does not count the flow as verified (see below).

The gate and `ct-history.py` compare the receipt with `probes.json`:
`outcome_checks` must equal it, and there must be one runner assertion per
probe that ran, in order, whose `probe_id`, pass and verdict match it. A
`result.json` whose probe verdicts or probe assertions were edited, or whose
folder no longer has the listed `probes.json`, is invalid evidence, never a
pass. Deleting the probe assertions and `outcome_checks` from `result.json`
while the runner's `probes.json` is still in the folder is invalid as well, and
so is deleting `probes.json` and its listing too: `output.txt` (hashed) records
that the runner ran probes, in a line written before the test starts (receipts
recorded before that line existed are refused for this only by the gate's
check of the flow's current receipt). Without that line no probe result counts:
probe assertions, `outcome_checks` or a runner `probes.json` added to a receipt
whose `output.txt` does not record that probes ran make it invalid evidence,
even when the added `probes.json` is listed with its hash. The line counts only
when the runner's end line (`Clickthrough: the test output follows`) follows
it, so a test that prints it itself does not count, and a test that rewrites
the runner's lines in `output.txt` (its stdout) gets them written again and its
run recorded as a failure (`docs/runner.md`). The gate also refuses
probe results for a flow that declares no probes or claims, even with
`output.txt` rewritten and rehashed. Rewriting `probes.json` and its hash as
well, for a flow that has probes, is not detected here.

A test that writes an assertion with `"source": "runner"` is refused: its run is
recorded as a failure.

`claimed_by_test_only` lists every `persisted` or `side_effects` entry that no
probe backs. Those are not failures (audits written before probes keep working),
but they are listed in the receipt and printed on stderr after each run:

```
Clickthrough: runner probe task-api (http): pass - backs tasks row with this title under this project
Clickthrough: claimed by the test only (no runner probe): welcome email to the new member
```

stdout is still only the registry patch.

## Safety rules

Probes are validated before anything runs, on every target. One malformed or
unsafe probe refuses the whole run: no before-check, no test, no receipt.
`ct-check.py` runs the same validator at its `flows` stage, so a probe the runner
would refuse is an error there too.

- **Local only, decided from the target, not its name.** A target is on this
  machine when its `url` (else `run.base_url`, for the target named `local`
  only, as the runner reads it) is an http(s) URL on `localhost`, `127.0.0.1`
  or `::1`. A URL with a backslash or a control character is not on this
  machine: browsers read it as another host than this check would. A target with no http(s) URL at all (a CLI
  or a job run in the project) counts as local for `file` and `command` probes;
  `http` probes then have nothing to reach and are skipped. On a target that is
  not on this machine every probe is validated, not run, and recorded as
  `skipped` with the reason; its claims are then claimed by the test only.
- **http**: `path` must be a path (`/...`), never a URL or `//host`. Redirects
  are followed only to the same scheme, host and port; a redirect elsewhere is
  not followed and the probe is an `error`. No proxy is used. Only `GET`.
- **command**: an argument array, never a shell string. It runs only when the
  target has `data: writable-test` and `confirmed_by`; on any other target it is
  `skipped`, not refused. The command gets the same minimal environment as
  `ct-env.py`: `PATH`, `HOME`, `USER`, `LANG`, `LC_ALL`, `TMPDIR`, `TERM`, the
  names listed in `run.env`, and `CT_BASE_URL` (the target's base URL on this
  machine; unset when it has none). It runs in its own process
  group, which is killed at its timeout and after it exits.
- **file**: a project-relative path that stays inside the project after links
  are resolved, and not inside `.clickthrough/`, `clickthrough-tests/` or `.git/`.
  A folder is listed in name order and the listing stops at 500 files; links to
  folders are not followed. A `contains` that finds nothing in a capped folder
  is an `error` that says so.
- **timeout** is an overall deadline for each kind: the whole HTTP request and
  body, the whole folder listing and file reads, the whole command. Past it the
  probe is an `error`.
- Unknown keys are refused, so a misspelled assertion cannot silently check
  nothing.
- Output is redacted with the same helper as `ct.py export` and capped: 1 MB read
  per response, command output or file; 2,000 characters kept in the evidence;
  300 in an assertion.
- A cut output never proves absence. When a response or stdout is longer than
  1 MB, or a response ends before its `Content-Length`, text found in the part
  read still counts, but text not found there is undecided: the probe is an
  `error`, before or after the test, for `*_excludes` and `*_contains` alike.
  Narrow the probe (a filtering query, a script that prints only the matches).
  A `file` probe's `contains` is undecided in the same way when the text is not
  found and a file was longer than 1 MB or the folder held more than 500 files.

Runtime data a probe reads (a mail outbox folder, an upload folder, a SQLite
file) must be ignored by Git. Otherwise it is product content, the product
fingerprint changes during the run, and the runner refuses the result.

## What probes can and cannot prove

They can prove that, after this test ran and not before it, the product's own
HTTP interface, the project's query script, or a file in the project showed the
declared state. A test that says "saved" when nothing was saved is caught. So is a
pass that rests on data left over from an earlier run.

They cannot prove:

- **That a `command` probe's script is honest.** A command probe trusts the
  project's own script. If the script prints "1 row" without querying anything,
  the probe passes. Review probe scripts like product code; keep them small.
- **That the product, not the test, made the change.** The test process can write
  any file in the project and call any endpoint. A `file` probe on an outbox the
  test can write to proves the file appeared, not who wrote it. Review the test.
- **Anything about a target that is not on this machine.** Probes there are
  not run, so such a flow cannot reach READY through the gate.
- **Effects outside what is probed**: a second email sent, a wrong row also saved.
  Add `body_excludes` / `stdout_excludes` checks, or more probes, for those.

## In the release gate

`ct-check.py` reads probes at two stages:

- **`flows` stage.** Every flow's `probes` are checked with the runner's own
  validator (`ct_probe.validate`); a probe `ct.py run` would refuse is an error.
  A P0 flow whose `persisted` or `side_effects` entries are not all backed by a
  probe gets a warning naming them.
- **`evaluate` stage** (so also `--require-ready`). A flow that declares probes
  and has status `pass` counts as verified only when its latest receipt was
  executed by `ct.py run` and its `outcome_checks` record a `pass` for every
  declared probe. Otherwise the gate warns why and the verdict is
  `CANNOT TELL (runner probes did not run or did not pass: <flows>; ...)`:
  - the receipt has no `outcome_checks` (for example, recorded before probes
    were declared);
  - a probe is `skipped` (target not on this machine, or a command probe on a
    target without `data: writable-test`), missing, `fail`, `error` or
    `proved_nothing`;
  - the pass is agent-reported (`ct.py record`): no runner probe ran, and
    `--accept-agent-reported` does not change that;
  - `probes_sha256` does not match the probes declared now.

  A probe that passed with `before: false` is allowed, with a warning: stale
  data not ruled out. `--json` lists the flows under `probes_not_verified`.

`flow_digest` in `ct_core.py` includes `probes` when a flow declares them, so
changing probes after a run also invalidates the receipt (`flow expectations
changed since execution`). A change to probes during a run is caught by `ct.py`
(the result is not saved to the registry).
