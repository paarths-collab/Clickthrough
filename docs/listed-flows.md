# Listed-flows scope (`--scope listed`)

`ct-check.py --scope listed` judges only the flows listed in
`.clickthrough/flows.yaml`. It answers "do the journeys on the approved list
work on this version of the product?", not "is the application ready?".
It is the gate the v1 preview uses (`install.sh ... --v1`).

## How it is selected

Only by the `--scope listed` flag. The default is `--scope full`, the
whole-application gate, unchanged. Nothing in `flows.yaml` or any other
project file selects listed scope, and an unknown value (`--scope partial`)
is refused.

## What it skips

The checks that need automatic discovery of the whole application:

- the code map (`.clickthrough/inventory.json`) and its independent review;
- surfaces, goals and areas coverage (every surface in a flow, every goal
  with a flow, every area tested or excluded);
- workflow cards for P0 goals and the `ct-cases` depth check;
- the coverage matrix (`.clickthrough/coverage.yaml`).

A flow may omit `goal`. A flow that names a goal or surface that does not
exist is still an error.

## What it still requires

- **A person's approval of the list.** The plan approval
  (`ct-approve.py plan --by NAME`) pins the flow ids and priorities. Without
  a current one the verdict is
  `CANNOT TELL (the listed flows are not approved by a person: ...)`. Adding
  or removing a flow, or changing a priority, makes it stale.
- **Executed evidence from this version.** Each pass needs a runner receipt
  (`ct.py run`) bound to the current product fingerprint, the flow's
  definition and its test file. A changed product, flow or test makes it
  stale.
- **A verified build of this source answered each pass.** `run.build`
  declares how to build the app and how to ask what answers; `ct.py build`
  snapshots and builds the current source (uncommitted changes included) and
  `ct.py run` refuses to run unless that build is what answers. Without
  `run.build`, or for a pass whose receipt does not show such a build, the
  verdict is `CANNOT TELL` ([build provenance](build-provenance.md)).
- **Every listed flow tested.** An untested flow gives
  `CANNOT TELL (every P0 flow passed, but tested only X of Y flows)`.
- **A person's approval of a test changed after its flow failed** (or of a
  helper or product file such a test imports): `ct-approve.py test FLOW --by NAME`.
- The other evidence rules of the full gate: agent-reported passes
  (`ct.py record`) do not count unless the gate is run with
  `--accept-agent-reported`; declared probes and trace rules must pass;
  flaky flows, suite-command passes and passes against a deployed target are
  handled the same way; open critical/high bugs found by running give
  NOT READY.

## Verdicts

- `LISTED FLOWS READY (N of M listed flows passed with current evidence, every P0 among them, each answered by a verified build of this source; ...; application coverage not checked: no code map, areas or coverage checks, so flows nobody listed may be broken)`.
  It is never the plain word `READY`. With `--require-ready` it exits 0.
- `NOT READY`: a listed P0 flow failed, or a confirmed critical/high bug is
  open.
- `CANNOT TELL (<reason>)`.

The text output adds a `Scope: listed flows only` line. `--json` adds
`"scope": "listed"` and `"application_coverage": "not checked"` (in full
scope: `"full"` and `"checked"`).

## Stop hook and parallel runs

- Stop hook: add `--scope listed` to the `ct-hook.py` command in
  `.claude/settings.json` (`install.sh ... --v1 --with-hook` writes it). The
  hook then runs the listed gate. Without the flag it runs the full gate.
  It blocks at most once per state, and allows when Claude Code says a stop
  hook is already continuing the turn (see [hooks](hooks.md)).
- `ct-parallel.py --gate --scope listed` runs the listed gate after a batch;
  its change check then says "LISTED FLOWS READY", never "READY".

## Limits

- Anything not listed is unverified. A journey nobody listed may be broken
  while the verdict says LISTED FLOWS READY.
- The list is only as good as the person who approved it.
- The Stop hook is a reminder, not enforcement: it can be turned off or
  bypassed, and an agent can run the gate with other flags. Read the verdict
  the gate printed, including its scope.
- The evidence limits of the full gate apply too ([release limits](release-limits.md)):
  receipts detect drift, not forgery, and the gate does not judge whether a
  test is strong enough.
