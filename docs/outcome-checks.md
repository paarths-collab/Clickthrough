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
| could not run | any | `error` | **fails**: stale data is not ruled out |
| any | could not run | `error` | **fails** |

A failing, erroring or proved-nothing probe fails the flow even when the test
passed and exited 0.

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
| `http` | `GET` a `path` on the local target's own base URL (the target's `url`, else `run.base_url`) | `status`, `body_contains`, `body_excludes`, `json` (JSON pointer to expected value) |
| `command` | runs an argument array from the project root | `exit_code` (default 0), `stdout_contains`, `stdout_excludes` |
| `file` | looks at a file, or every file under a folder, inside the project | `exists` (default true), `contains` |

Use a value the test creates fresh (a unique title, a new email address), so the
before-check can see it is absent. A probe for a deletion asserts absence
(`body_excludes`, `exists: false`): it then holds after the test and not before.

`before: false` turns the before-check off for a probe whose state cannot be made
absent first. Its pass is recorded with "before-check turned off: stale data not
ruled out". Prefer fresh data.

## Results

The runner writes `probes.json` into the attempt's evidence folder (hashed like
every other artifact) and adds to the receipt:

- one assertion per probe with `"source": "runner"` and `probe_id`, so the
  receipt's pass/fail rules cover probes like any other observation;
- `outcome_checks`: `checked_by: runner`, `probes_sha256` (the declared probes),
  each probe's verdict with the before and after observations, and
  `claimed_by_test_only`.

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

Probes are validated before anything runs. One bad probe refuses the whole run:
no before-check, no test, no receipt.

- **Local only.** Probes run only when the run's `--target` is `local`. On another
  target they are validated, not run, and the receipt says why
  (`outcome_checks.skipped`); every claim is then claimed by the test only.
- **http**: `path` must be a path (`/...`), never a URL or `//host`. The base URL
  must be on this machine (`localhost`, `127.0.0.1`, `::1`). Redirects are
  followed only to the same scheme, host and port; a redirect elsewhere is not
  followed and the probe is an `error`. No proxy is used. Only `GET`.
- **command**: an argument array, never a shell string. The target must have
  `data: writable-test` and `confirmed_by`. The command gets the same minimal
  environment as `ct-env.py`: `PATH`, `HOME`, `USER`, `LANG`, `LC_ALL`, `TMPDIR`,
  `TERM`, the names listed in `run.env`, and `CT_BASE_URL`. It runs in its own
  process group, which is killed at its timeout and after it exits.
- **file**: a project-relative path that stays inside the project after links
  are resolved, and not inside `.clickthrough/`, `clickthrough-tests/` or `.git/`.
  At most 500 files are read under a folder.
- Unknown keys are refused, so a misspelled assertion cannot silently check
  nothing.
- Output is redacted with the same helper as `ct.py export` and capped: 1 MB read
  per response, command output or file; 2,000 characters kept in the evidence;
  300 in an assertion.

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
- **Anything about a non-local target.** Staging and production probes are not
  run.
- **Effects outside what is probed**: a second email sent, a wrong row also saved.
  Add `body_excludes` / `stdout_excludes` checks, or more probes, for those.

## Gate follow-up

`flow_digest` in `ct_core.py` does not include `probes`, so the release gate does
not yet notice when probes change after a run; the receipt records
`outcome_checks.probes_sha256` for that check. A change to probes during a run is
caught by `ct.py` (the result is not saved to the registry).
