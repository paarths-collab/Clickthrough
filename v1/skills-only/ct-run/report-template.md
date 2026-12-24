# Clickthrough check, <UTC date and time>

- State: <in progress | complete> · <guided | auto | review | recheck | resume | repair> · previous run <relative link or no local history>
- Target: <current source | release only · checkout unverified> · <build or immutable image IDs, service and proxy checks>
- Version tested: <commit>, <uncommitted count and up to 20 names>, fingerprint <value or why unavailable>
- Build evidence: <required submodule revisions and fingerprints, UI, API and worker inputs, output IDs and serving locations, or why inapplicable>
- Data: <service names and local or approved test destination, no secrets>
- App: <sanitized setup and start commands, URL, ownership checks, cleanup or blocker>
- Journey list: [snapshot](flows.yaml) · confirmed by the user in this conversation on <date> | confirmed by the user on <date>, run <folder> (list unchanged) | not reviewed by a person
- Part checked: <part> · picked by <the user on <date> | the agent, and why> · [map](../../map.md) of <N> entry points and <M> journeys in <P> parts, or no map and why
- Parts not checked: <each other part with its journey count and any open issue, or none>
- Asked for: <what the user asked to test, or nothing named>
- Questions and answers: <what was asked, the answer and date, or in auto mode what you would have asked and assumed, or none>
- Skills used in order: <name and trigger for each>
- Scope changes and assumptions: <added, changed, removed, or none>
- Coverage gaps: <untested routes, roles, downstream effects or other promises outside the list>
- Independent: <yes | no, same session built or changed the product>
- Installed for this check: <tools or nothing>

**Worst impact:** <what a user loses or sees, worst first, with the flow ID of every failed flow, or none observed>

**Problems seen, not proven:** <flow ID, what the user saw and what is missing to prove it, or none>

**<current source | release only · checkout unverified>** · **<N> listed · <a> checked · <b> failed · <c> couldn't verify.** The map holds <M> journeys. Journeys not on the list were not checked.

**Practice runs:** <flow ID, how many ran and failed, cause of each failure, what was edited and the diff link, or none>

### Results for <current source | release only · checkout unverified>

| Flow and role | Priority | Result | Expected and observed, or blocker | Evidence |
|---|---|---|---|---|
| <ID, goal, role> | <P0–P2> | couldn't verify (not run) | <observation> | <relative link or why absent> |

- Files changed: <journey list, tests, project notes, .gitignore, or none>

## Coverage inventory

Inspected <sources and limits>. Include missing and deferred checks.

| Priority | Entry point, role and promised outcome | Basis | Flow ID or gap | Current evidence or reason and next check |
|---|---|---|---|---|
| <P0–P2> | <route, role, result> | <doc or assumption> | <ID or gap> | <link or missing observation> |

## Handoff

- Checkpoint: <last step and blocker, or finished and cleanup status>
- Reuse: <validated setup and test paths, changed inputs and invalidated assumptions>
- Highest priority gap: <outcome and next check, or none identified in scope>
- Open: <flow ID, original run and evidence link, failure or outstanding review, next action per issue>
- Awaiting your review: <flow ID, diff path, what changed in the test and why, or none>
- Resolved or regressed: <flow ID, cause, change, any user review and before/after evidence links>
- Next: <what to do first, including any unfinished work or cleanup>

Limits: these results come from an agent following the Clickthrough skills. Nothing enforces the steps or proves the running app was built from the recorded source; the evidence files are what support each result.
