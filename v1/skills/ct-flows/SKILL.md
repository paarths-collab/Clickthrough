---
name: ct-flows
description: Write the user journeys that matter as flows in .clickthrough/flows.yaml - what the user does, step by step, and what they should see - with a priority for each. Use inside ct-run, or when asked to list user journeys, user flows or acceptance scenarios for a web app. Clickthrough v1 preview.
---

# ct-flows: write the journeys down

A flow is one user getting one thing done, from where they start to a result
they can see and that is still there later. In v1 the list is the journeys
the user cares about, not every possible journey: the gate judges only what
is listed, and the report says so.

## 1. Which journeys

Ask the user (review mode) or take from the README and product docs (auto
mode): what do people come to this product to do? Write each in the user's
words ("add a task to a project", not "POST /api/tasks"). Include:

- the main thing the product is for, and signing up and signing in if it has
  accounts;
- every route to the same goal the user mentions (a button and a quick-add
  box are two flows: one can work while the other is broken);
- one wrong-input or not-allowed flow for each P0 goal where it applies (the
  user must be stopped and told why, and nothing wrong saved or shown).

Never copy personal data into the registry.

## 2. Write each flow

In `.clickthrough/flows.yaml`, under `flows:`. The registry also needs
`product.purpose` (what the product is for) and at least one persona under
`personas:` (for example `{id: P1, name: Member}`).

```yaml
flows:
  - id: F1
    persona: P1
    priority: P0            # P0: pointless or unsafe without it; P1: important; P2: nice to have
    variant: normal         # or alternate, wrong_input, not_allowed, interrupted, empty, return_visit, handoff
    start: "logged out, on the home page"
    steps:
      - do: "click Sign up, fill email and password, submit"
        see: "the dashboard with a welcome message"
    persisted: "an account with this email"   # what must be saved, stated so it can be checked
    test_file: clickthrough-tests/F1-sign-up.spec.ts
    status: untested
```

- `start`: where the user really begins, usually logged out at the entry
  page, not a deep link.
- `steps`: each a `do` (a user action, with the labels on the screen) and a
  `see` (what the user should then see). No endpoint or function names.
- `priority`: set it now, before any result is known. Changing it later
  changes the approved list and needs the user's approval again.
- Expected results come from the README, docs or the user. Where they are
  silent, use what a reasonable user would expect and say so in the report.

## 3. Check and show

Run `python3 .clickthrough/bin/ct-check.py --scope listed --stage flows` and
fix every error. Then show the user the list: ids, priorities, steps. Ask
which journeys are missing and whether the priorities are right. The list is
approved with `ct-approve.py plan` (see `ct-run` step 4); never approve it
yourself.
