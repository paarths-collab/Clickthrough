---
name: ct-parallel
description: Split a long Clickthrough test list into isolated batches and reconcile evidence under a single run. Use for parallel execution only when test data, sessions and outputs can be separated. Clickthrough v1, skills only.
---

# Run batches without mixing results

For a planning request, give the proposed batches and conflicts in chat.
For execution use one `ct-run`. The lead opens the run, confirms the list,
checks the handoff and verifies startup in steps 1–4. This procedure
organizes step 5. Never start simultaneous runs in the same checkout.

## Plan around shared state

- Group the confirmed flow IDs by data, account, workspace, integrations
  and shared settings they touch. Include readers of data another flow
  changes. Schedule P0 work first. Keep dependent work serial.
  Readers can share an immutable fixture if every session is isolated
  and no batch can change it. Keep a required post-action read in the
  same test as its action. Never rely on a different batch finishing.
- Assign each concurrent batch separate disposable accounts, records,
  storage, test inbox or correlated delivery channel, browser contexts and
  output directories. If a global operation can affect others, run it
  alone. A different record name cannot isolate a shared reset. Include
  setup, diagnostics and independent reads in the schedule. A second
  login can invalidate an active session even in a different browser.
- Check the runner's actual output behavior, capture directories, shared
  fixtures and session files. Use one worker per test invocation. If a
  runner clears a common directory, if data isolation is uncertain or if
  helpers are unavailable, execute the same batches sequentially.

Example for a test project with isolated workspaces:

| Batch | IDs | Data | Schedule |
|---|---|---|---|
| A | F1, F2 | Team A and its inbox | May overlap B |
| B | F3 | Team B and its inbox | May overlap A |
| C | F4 | Shared organization settings | Alone after A and B |

## Keep one owner

The lead alone owns services, shared configuration, `flows.yaml`, the run
lock (`ACTIVE`), project notes, the report and teardown.
Freeze test inputs before dispatch. If tests are
missing, write and review them with `ct-test` before starting concurrent
execution. Record batch IDs, assigned flows, owners and progress in the
private report. Give every listed ID exactly one owner.

Send each available helper the relevant steps and expectations, verified
origin and source fingerprint, assigned test data and account variable
names, path to its test and a distinct private attempt folder. Never pass
secret values in a prompt. Stay within the same permissions and run.

- Each helper uses `ct-test` under the active run, including ownership
  and source checks before and after. Write only inside the assigned
  `evidence/<flow-id>/attempt-<n>/`. Return the flow ID, actual observation,
  status, command result, evidence links and any interference immediately.
- Helpers never edit shared files, reset services, repair code or update
  the report. The lead records each result as it arrives. On source or
  service drift stop dispatch, account for running attempts and apply
  `ct-run` step 4e. Preserve command output and unfinished attempts.

## Merge without losing failures

Inspect the test inputs and evidence for every result. Reconcile the
assigned IDs against the snapshot. Flag missing, duplicate or conflicting
returns. If interference is suspected, isolate the affected checks and
repeat only when safe with new data and separate attempt folders. Keep
the original observations. A clean rerun cannot erase a real failure.

Count each flow once with `ct-evaluate`. Unresolved conflicts and unfinished
checks stay `couldn't verify`. Wait for all helpers to finish or stop before
cleanup. Record remaining work and the last completed batch in the handoff.
After an interruption use `ct-run resume` with a new run and fresh evidence.
Earlier batch results guide scheduling only.
