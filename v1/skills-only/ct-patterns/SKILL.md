---
name: ct-patterns
description: Look up common ways a web app can appear to work while losing data, filtering the wrong records, missing a handoff or sending the wrong message. Use to choose an observable check for a suspected failure. Clickthrough v1, skills only.
---

# Find the observation that would reveal a failure

As a standalone reference, return the relevant risk and a concrete check
in chat. In a scoped `ct-run`, consult the relevant section when planning
a flow or deciding what its test should observe. Skip unrelated sections.
This reference runs no tests, edits no files and assigns no results.

Trace the named action from the control through the request, saved record,
next reader and final user-visible effect. Find the first point where an
incorrect outcome could still look successful. Choose a check beyond it.
Use synthetic records that make the right and wrong outcomes distinguishable.

## Navigation, forms and saves

| What can go wrong | Observation to include in the test |
|---|---|
| A page exists but its menu link leads nowhere | Start at the named menu as the intended role. Check the destination and first usable control. |
| A label appears in the wrong field | Read back the exact title and body separately. Check the selected editor before typing. |
| The old endpoint was changed but the UI now uses another | Compare the request method and route to the changed handler. Test each promised interface separately. |
| The page loads but live updates fail | Check the event connection and verify a change becomes visible to a second session without a reload when promised. |
| A new account stays on Loading | Open the page with no records. Expect the empty state and a usable next action. |
| A refusal looks like success | Enter a known invalid value. Check the specific error, unchanged record and any unexpected page or request failures. |
| A choice silently reverts to the default | Select a distinct non-default value. Check both the saved choice and the behavior it controls. |
| A success toast hides a lost write | Read the unique record after signing in from a new browser context. A same-tab reload may use cached data. |
| Quick-add skips part of the full form | Compare the saved fields and promised effects of each listed route using separate records. |
| A repeated action creates duplicates | In a deliberate repeat case, compare the change in record and message counts against the expected count. |

For data meant to stay on one device, reopen with the same storage and
state that limit. For a read-only screen, compare against a known fixture.

## Lists, filters and bulk actions

| What can go wrong | Observation to include in the test |
|---|---|
| A dashboard count and its linked list disagree | Follow the count and compare the distinct records across all pages with the expected set. |
| A page boundary loses or repeats a row | Use one more record than the page size. Compare IDs on both sides of the boundary. |
| A filter works only on the first page | Put a match on the next page and a near miss on the first. Check the filtered set and clear the filter. |
| Search ignores a promised field | Put the only matching word in that field and use the documented case rules. |
| A bulk action changes rows by position | Select nonadjacent rows after sorting. Reopen and check selected and unselected IDs. |
| An export contains the wrong rows | Read the downloaded file and compare the actual columns and records with the promised scope. |

## Roles, transitions and return visits

| What can go wrong | Observation to include in the test |
|---|---|
| An invitation assigns the default role | Follow the test invitation as the recipient in a separate session. Check the workspace, role and next permitted action. |
| A hidden control masks a privacy gap | Check the restricted role's listed views and outputs for a unique private marker. A hidden button proves only visibility. |
| A reply leaves a closed ticket stranded | Reply as the customer. Check that the agent sees the same ticket in the expected queue. |
| Deactivation strands work | Use a disposable fixture. Check reassignment and the former user's expected session behavior. |
| An interrupted edit loses work | Leave at the documented save point, return and check the last saved version and record count. |
| A change breaks existing records | Open a synthetic older record using the supported path. Compare fields before and after editing. |
| Layout blocks the last step | Follow the requested path at phone width or by keyboard. Check focus, visible errors and access to the final action. |

## Background work and notifications

| What can go wrong | Observation to include in the test |
|---|---|
| A queued message never arrives | Compare the recipient's test inbox before and after processing. Check the marker, count, content and destination of promised links. |
| Internal content appears in mail | Look for the private marker in recipient-visible messages after processing finishes. |
| A switch saves but has no effect | Perform the governed action under each listed setting and compare actual deliveries. |
| A deadline uses the wrong timestamp | Use records with the same creation date but different last activity on opposite sides of the cutoff. |
| One bad record stalls later work | Check a separate valid record processed later and verify the worker stayed alive. |

Use only approved test destinations. For delayed work, wait for a
correlated completion signal or the documented window with a verified
worker. An empty inbox while the worker is down cannot establish silence.

## State the check

Give the flow ID or goal, risk, distinguishing input, expected observation
and any limit. For example, “F4 may ignore reply mail preferences. With
reply mail off, send a uniquely marked reply. The customer should see it
in the portal and receive no matching email after the worker finishes.”
Name missing observations. A suspicion remains a hypothesis until tested.
Use `ct-test` evidence rules for listed expectations. Keep newly suggested
paths outside a confirmed plan as gaps.
