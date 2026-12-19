---
name: ct-test
description: Write one end-to-end test per listed flow that drives the real running web app the way a user would (browser or API) and checks what the user sees and what was saved, then run it through the Clickthrough runner so the result is recorded with evidence. Use inside ct-run, or when asked to write journey or end-to-end tests for flows in .clickthrough/flows.yaml. Clickthrough v1 preview.
---

# ct-test: turn a flow into a real check

Each flow gets one test that does what the user does and checks what the
user would notice. It goes through the whole running product, so it fails
when the pieces do not fit together.

## Rules for every test

1. **One flow, one file**, in `clickthrough-tests/`, named
   `<flow-id>-<short-name>`. Put the flow id in a comment at the top and the
   path in the flow's `test_file`.
2. **Use the project's end-to-end framework if it has one**; otherwise a
   browser automation tool (such as Playwright) or an HTTP client. Keep its
   config and scratch output inside `clickthrough-tests/` (scratch in
   `clickthrough-tests/.results/`).
3. **Real product, real door.** Talk to the running app through the browser
   or its API. Do not import application code or fake any part of the
   product.
4. **Start where the user starts and click through.** Reach each screen with
   the links and buttons named in the steps; do not jump to a deep URL to
   skip navigation, and do not call the API to do a step the user does in
   the UI.
5. **Find things the way a user does**: visible text, label, role.
6. **Own your data.** Create fresh data inside the test; it must pass run
   alone and after any other test.
7. **Wait for what the user waits for**: the text that appears, the row that
   goes; not a fixed pause or "network idle".
8. **Never weaken a test to get a pass**: no loosened assertions, blind
   retries, skips or long sleeps.
9. **Do not touch application code.** If a flow cannot be tested without a
   product change, mark it `blocked` with a `failure_class` (`TOOL_GAP` or
   `ENV_BLOCKED`) and a `finding`.

## What each test checks

Every step's `see`, then: the result on screen (after "Task added!", the task
is in the list); what was saved (`persisted`), by reading the test database
or by leaving and coming back; that it lasts after a reload. For a
wrong-input or not-allowed flow: the user is stopped and told why in words,
and nothing wrong was shown or saved. Fail on uncaught page errors and on
4xx/5xx responses the flow does not expect.

## Where the test finds things

- The address: the `CT_BASE_URL` environment variable, which `ct.py run` sets
  from the target. Fail when it is unset; never hard-code a host.
- Credentials: environment variables named for the persona. Never write a
  credential into a test or `flows.yaml`, and never print it.
- Evidence: save a screenshot of the final state (and of a failure) under
  `CT_EVIDENCE_DIR/<flow-id>/` when it is set.
- Results: write each check as `{"expected": ..., "observed": ..., "passed": true|false}`
  into the JSON list at `CT_ASSERTIONS_FILE`. A command that exits 0 without
  recorded assertions is not a verified flow. Never copy a prewritten
  passing list.

## Run it through the runner

```bash
python3 .clickthrough/bin/ct.py run --flow <id> --run-id <run> --target local \
  --environment "<non-secret stack description>" --update -- <test command>
```

The command after `--` runs as an argument list, without a shell. The runner
hashes the product, the test and the evidence, and writes the flow's
`status` and `last_run`. Several flows at once:

```bash
python3 .clickthrough/bin/ct-parallel.py --needs-run --new-run --gate --scope listed --update \
  --target local --environment "<stack, data>" -- python3 '{test_file}'
```

A test that fails because the product is broken is a finished test. A test
that fails because of its own mistake (wrong selector, bad setup) is not: fix
the test and run it again. A failing flow then needs `failure_class` (for
example `SOFTWARE_BUG`), a one-line `finding` and `bug: <id>`, with that bug
in `.clickthrough/bugs.yaml` (`id`, `title`, `severity`, `status: open`,
`how_known: ran`, `where`, `confidence`, `proof` (a path to the run's
evidence) and `flows`).

When every flow has a test file or is `blocked`, run
`python3 .clickthrough/bin/ct-check.py --scope listed --stage test` and fix
every error.
