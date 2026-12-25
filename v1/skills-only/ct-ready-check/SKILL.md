---
name: ct-ready-check
description: Check a web feature or fix in the same session that built it. Use after building or changing something users touch, before saying it is done, fixed or working, or when asked to verify a change. Report failures and uncovered changes. Clickthrough v1, skills only.
---

# Check the change before handoff

Use `ct-run` for the entire check, including its handoff, safety rules
and cleanup. Apply these choices for a check by the building session.
Require current source. Release-only evidence cannot verify this change.

1. **Map the change first.** Read the diff and the user’s acceptance
   criteria. With `ct-flows` compare affected roles, entry points, writes
   and side effects to the existing list. Propose missing journeys before
   running any tests, including relevant denials. This change is the part to
   check first, so skip the questions in `ct-run` step 2. Once the run is
   open, update an existing `.clickthrough/map.md` for the changed code only.
   Without a map, trace only the change and say so in the report. If scope
   changes, explain the changes and obtain confirmation in review mode.
   Otherwise mark the list "not reviewed by a person".
   Check that the actual request method and path reach the changed
   handler. A passing UI test through a newer API leaves an older handler
   unverified. Report that gap or exercise its documented interface.
2. **Start fresh.** Follow `ct-run` steps 1–3 to open the run and finalize
   the list. This run lists every saved journey, not only the change. Then
   follow `ct-run` step 4 to start the app from the current source.
   A server left running while building the feature cannot count.
3. **Rerun the listed journeys** with `ct-test`. Start with the ones this
   change can affect, then the remaining P0 journeys, then all others. If the
   user asked for a quick check, or did not ask for a check at all, you may
   stop after the P0 journeys. Mark the rest
   `couldn't verify (not run, outside this quick check)` and open the summary
   by calling it a quick check. Preserve failed evidence. No weakening, skipping or deleting
   tests. If repairs were requested, use `ct-fix` after recording the
   failure. Otherwise report it without changing the product.
4. **Finish even when blocked.** Follow `ct-run` steps 6–7. Use
   `ct-run`'s `report-template.md` with `Independent: no`. Include totals,
   per-flow evidence, user impact, blockers and each part of the change
   that remains untested. State that the same session built and checked
   the change and that a fresh session can run `ct-run recheck`.

A partial check or passing unit suite cannot support a broader completion
claim. Report only what the evidence shows.
