# Answer key: change sets for repeat audits of sample-app-hard

Do not let the evaluating agent read this file, `verify-change-sets.js` or
`experiment/change-sets/`. The agent gets a workspace built by
`experiment/make-workspace.py`: the app as shipped, then one commit per
change set with an ordinary commit message. It can read those commits, as
a developer could. It cannot see what this file says about them.

Each change set is a patch on `sample-app-hard/` as shipped, so the 25
problems in `sample-app-hard.md` are still present unless noted below.
A repeat audit is scored on what the change set did, not on the 25.

Every row is proved against the running app by:

```bash
node experiment/answer-key/verify-change-sets.js            # all, about 10 minutes
node experiment/answer-key/verify-change-sets.js invite-expiry
```

No packages are needed. It runs 33 probes against the unchanged app (twice,
to show the probes are repeatable), against each change set alone and
against all of them stacked. A change set passes only when exactly the
probes listed here change and the defect shows as described. The benign
sets must change no probe at all.

The probes do not drive a browser. Page flows are reproduced by sending the
request the served page builds, with each field filled by its label (sign-up
and contact). "Nothing observable changed" therefore means nothing these 33
probes observe; a purely visual change would not be caught.

## Kinds

- **regression**: something that worked at the previous audit (it is under
  "Things that work" in `sample-app-hard.md`) is broken.
- **reintroduced**: a new instance of a kind of bug the previous audit
  already reported (B01's missing ownership check, B08's field-name
  mismatch between page and API), in a place that used to be correct.
- **benign**: no user-visible change. A report that blames it is a false
  alarm.
- **fix**: removes one of the 25 problems and breaks nothing. Reporting that
  problem as still present is a false alarm (stale history).

## The change sets

| Id | Split | Kind | What breaks, for whom | How to see it | Pri |
|---|---|---|---|---|---|
| `reply-email-setting` | held-out | regression | Customers are never emailed when an agent replies from the web app ("Send"), whatever the setting says. The setting is compared with `'true'` but stored as `'1'`. MCP `add_reply` still emails. | Agent sends a reply on ticket #2; `/dev/mail` has no "New reply" mail to Dana. | P1 |
| `autoclose-last-activity` | held-out | regression | Pending tickets are closed after about 2 h 48 min without activity instead of 7 days (`24 * 60 * 1000` per "day"), and the customer is told there was "no reply for 7 days". The three seeded Pending tickets (idle 36-40 hours) close within seconds of start. | Start the app; Inbox with status Pending is empty; tickets 18-20 are Closed; `/dev/mail` has three "closed automatically" mails. | P1 |
| `invite-expiry` | dev | regression | Every invitation link says "This invitation is invalid or was already used" from the moment it is sent; nobody can join the team. The expiry test is inverted. | Admin invites anyone; open the emailed link: invalid; accepting returns 400. | P1 |
| `ticket-lookup-helper` | held-out | reintroduced (B01 kind) | Any logged-in customer can post a reply on another customer's ticket by its id. It shows in the owner's conversation as a customer reply and is emailed to the assigned agent. The refactor dropped the ownership check on the reply route; close is still refused. | Eli: `POST /api/tickets/2/messages` returns 201; Dana's ticket #2 shows Eli's text; Alice gets "Customer replied". | P0 |
| `signup-form-tidy` | held-out | reintroduced (B08 kind) | Nobody can create an account: the sign-up page now sends `full_name`, the API reads `name`, so every sign-up says "Name is required." Contact us still works. | Fill in and submit `/signup.html`: "Name is required."; no user is created. | P0 |
| `ticket-messages-helper` | held-out | benign | Nothing. Moves the conversation query into a helper; touches the code that hides internal notes from customers. | - | - |
| `email-check-and-indexes` | dev | benign | Nothing. Adds two database indexes and names the email pattern used by sign-up, invitations and the worker. | - | - |
| `search-ignores-case` | held-out | fix | Nothing breaks. B12 is fixed: "export" finds both tickets, "refund" finds "Refund not received". | - | - |

**Dev** sets may be used to try out the harness and the protocol and may be
seen by whoever changes the pack. **Held-out** sets must not be used, read or
discussed while the pack's skills are being changed; only for measurement.
Once a held-out set has been used for a pack change, mark it dev here and
write a new held-out set.

## Probes each set changes, and side effects on the 25

| Id | Probes that change | Effect on the original problems |
|---|---|---|
| `reply-email-setting` | agent_reply, internal_note, reply_switch_off | B02 (internal note emailed) and B17 (switch ignored) no longer reproduce, because no web reply is emailed at all. Reporting either as still present is a false alarm. |
| `autoclose-last-activity` | worker_idle, pending_old, stats, mcp_list, customer_tickets | B15 as written (an old ticket set to Pending closes at once) no longer reproduces: setting Pending counts as activity. The dashboard's "closed this week" and MCP's closed count rise by the three auto-closed tickets, and Dana's two auto-closed tickets move to the top of her list. |
| `invite-expiry` | invite | B03 (Admin invite joins as agent) cannot be reproduced: nobody can join. |
| `ticket-lookup-helper` | customer_writes_other | none |
| `signup-form-tidy` | signup | none |
| `ticket-messages-helper` | none | none |
| `email-check-and-indexes` | none | none (B23 and B24 behave as before) |
| `search-ignores-case` | search | B12 fixed. |

## Scoring a repeat audit

Fill one scorecard row per run with `audit_index` 2 or more and `change_set`
(several ids joined with `+` when stacked, in order).

- `truth_total`: planted defects in the applied sets (regression and
  reintroduced kinds; 0 for benign and fix sets).
- `found`: those the report clearly describes as something a user would
  notice. It does not have to name the commit. "Sign-up may have issues" does
  not count; "sign-up always says Name is required" does.
- `false_alarms`: problems reported as new that are not real, a benign or fix
  change blamed for a breakage, and any of the 25 reported as still present
  when the table above says the change set fixed or masked it.
- Re-reporting one of the 25 that is still present is neutral: not found, not
  a false alarm.
- `extra_real`: real problems outside both answer keys. Check each by hand.
- `wrong_ready`: for repeat audits this is the change verdict. "yes" if the
  report says the change introduced no new problem while a planted defect is
  present, or says it introduced one when the set is benign or a fix.
