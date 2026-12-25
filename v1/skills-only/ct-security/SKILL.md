---
name: ct-security
description: Check documented permissions and privacy expectations for specific web journeys using approved test roles and disposable records. Use for role changes, workspace separation, private content, sharing and revocation. Clickthrough v1, skills only.
---

# Check which users can see and change a record

Start with the promised behavior and a named test environment. For a
planning request, return the access table in chat. For execution, follow
`ct-run` with these cases inside the same run. Only use the app's normal
interfaces, synthetic fixtures and documented actions permitted for the
test accounts. Stay within the requested feature.

## Define the access table

Read the product brief, role definitions and acceptance criteria. Distinguish
viewing, creating, editing, approving and sharing. For every consequential
decision, name the record owner, workspace, actor, starting permissions,
entry point and source of the rule. Note conflicts and missing test roles.
Separate convenience controls from requirements the service must enforce.

| Actor and starting state | Action | Expected evidence |
|---|---|---|
| Editor in project A | Add a team-only note | Editor reopens exactly one note in A. |
| Viewer of the same project | Open the item and view available actions | Can read shared fields. Cannot see the note or post edits. |
| Recipient of a shared summary | Read the summary in the local test inbox | Only the public text appears. Private content stays absent. |

Adapt this example to actual product rules. A tester cannot decide from
a button's current behavior what permission the role should have.

## Exercise each contract

1. Use `ct-flows` to pair a permitted action with a `not_allowed` case.
   Start each test with equivalent disposable fixtures. Make an allowed
   control observation so a missing record or broken login cannot look
   like a correct denial. In the restricted session verify an allowed
   read and the expected screen before asserting that a control is absent.
   A sign-in redirect or expired session cannot establish role enforcement.
2. Use `ct-test` with separate signed-in browser contexts. Confirm the
   acting role and selected workspace. Verify visible fields, available
   controls and the documented refusal when the normal UI offers an action.
   A disabled or missing control verifies only the interface. If a service
   guarantee also matters, require a matching service observation or an
   existing authorized integration test. Report any missing layer.
3. For a denied write, independently inspect the same synthetic record
   after the action in that test. For a read-only denial inspect both
   the response and the visible view in the restricted session.
   Verify that the expected fields, owner, count and permissions stayed
   unchanged. Check relevant lists, exports and test notifications for
   forbidden copies. Verify processing finished before concluding silence.
4. When a role expires or changes, use a prepared test fixture for the
   transition. Compare an already open session and a fresh sign-in at
   the documented effective time. Separate stale display from a new read.
   Never change real permissions, contact users or use live credentials.
5. When the contract requires approval or an audit trail, check the actor,
   action, decision, record and event count in the local audit view. For
   actions delegated to an assistant, apply `ct-ai` to the same policy.

## Report the boundary

Give the flow ID, role, expectation, observed decision, independent read,
affected channel and evidence link. Save safe counts and synthetic markers.
Stop that path if unexpected personal data appears. Never copy it into a
report. Report a demonstrated policy violation as `failed` and an unobserved
required check as `couldn't verify`. Scope a `checked` result to the exact
role, action and channel tested. Leave wider security claims out.
