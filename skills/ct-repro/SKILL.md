---
name: ct-repro
description: Turn a user complaint or bug report into a reproduced bug and a kept regression test. Records the report as given, separates what was observed from what was assumed, rebuilds the missing conditions in the local test copy, and reproduces through the real interface. Reports reproduced, not reproduced, or cannot tell, each with evidence. Use when a user reports a problem, a support message describes something broken, or you are asked whether a complaint is real.
---

# Reproduce a complaint before anyone fixes it

A complaint claims the product failed in some state. Find that state again,
watch the product fail or not, and keep a test that shows which. Read
`.clickthrough/guide.md` first. Keep the record in
`.clickthrough/complaints/<id>.yaml`. Start it with
`python3 .clickthrough/bin/ct-complaint.py new`, which copies
`.clickthrough/templates/complaint.yaml` with the next free id.

## Steps

1. **Record the complaint as given.** Copy the reporter's words unchanged,
   then remove personal data (names, emails, phone numbers, account ids,
   addresses, tokens, screenshots that show them). Use placeholders such as
   `<customer>`. Save only the sanitised text.

2. **Split observed from assumed.** Observed: what they saw, did or got.
   Assumed: their theory of the cause. Reproduce only from observed facts;
   treat assumptions as things to check.

3. **List the prerequisites the report leaves out.** Missing state is the
   usual reason reproductions fail, more than driving the browser. Note for
   each whether the report states it: the role or account and its tenant,
   the data that existed beforehand, the plan, settings or feature flags,
   device, browser, locale and time zone, and what the user did just before,
   in order. Look in seed data, flag config, `flows.yaml` and the code first.
   Then ask the human once, in one message, only for what you could not find.

4. **Rebuild that state locally.** Use `ct-env` (`ct-env.py up`, `seed`,
   `reset`; `ct-env.py personas` lists the roles you can sign in as) to seed
   the role, data and settings. Record each step so the next run can repeat it. When `run.snapshot`
   is declared, save the precondition before the attempt (`ct-env.py snapshot save NAME --before-flow F`)
   and keep it if the attempt fails; a snapshot saved after the run holds what the run left, not the
   condition. The receipt of a new run, not the snapshot, is the evidence. Never reproduce
   against production, a shared staging tenant or real customer data. If the
   state cannot be built locally, the outcome is `cannot_tell`.

5. **Reproduce through the real interface.** Use the door the reporter used:
   the page, form, endpoint or command. Follow the observed steps in order,
   then try the nearest variations the assumed prerequisites suggest. Record
   each attempt: state, steps, what you saw, outcome. Judge by the result:
   what was saved, sent or shown to the other party. If the report says
   "sometimes" or "once", repeat the attempt with `ct-repeat.py` (`ct-parallel`
   shows the command) before choosing an outcome: one pass does not clear it.

6. **Choose one outcome.**
   - `reproduced`: a run showed the failure. Attach evidence from that run
     (screenshot, trace, response, saved row, command output). No run, no
     `reproduced`.
   - `not_reproduced`: the attempts did not show it. List what was tried and
     which prerequisites were assumed. This is not "works"; the complaint
     stays open.
   - `cannot_tell`: the state cannot be reached locally, or the report lacks
     something only the reporter can supply. Name the missing item.

7. **If reproduced, make it durable.**
   - Add the flow to `.clickthrough/flows.yaml`, or link the existing one,
     with the variant that failed.
   - Write the test in `clickthrough-tests/` and run it through `ct.py run`,
     so the failing receipt is on record. It must fail for the reason the user
     hit, with the observed symptom. A failure from a setup error is not a
     reproduction.
   - Add the bug to `.clickthrough/bugs.yaml` with `how_known: ran`, its flow
     ids and the proof paths. Set `links.flow` and `links.bug` in the complaint.
   - Hand the bug to `ct-fix`. Do not fix it here. The test stays after the
     fix as a regression check, never deleted or weakened to pass. Two
     checks hold this: `ct-check.py` reports a fixed bug whose flow or test
     file is gone, and `ct-history.py bugs --fail-on test_changed` exits 3
     when the test changed, moved or went missing since the run that proved
     the fix.

8. **Report.** Run `python3 .clickthrough/bin/ct-complaint.py check <id>` and
   report its support line. Fix every problem it lists before reporting
   `reproduced`; it checks the outcome against the run's receipts, not your
   word. Give the outcome, the evidence path or missing items, and the ids
   created. Say which parts ran and which were only traced in code.

## What this does not do

- It does not fix the bug; that is `ct-fix`.
- It does not touch production, real customer data or a shared environment.
- It does not treat one failed attempt as proof the complaint is wrong. Vary
  the prerequisites before recording `not_reproduced`.
- It does not call a bug reproduced from a trace, a code reading or the
  reporter's word. Those give `cannot_tell` or a `likely_broken` flow with a
  confidence.
