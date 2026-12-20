---
name: ct-flows
description: Write the user journeys that matter as flows in .clickthrough/flows.yaml - what the user does, step by step, what they should see and what must be saved - with a priority for each, and show the list to the user to confirm. Use inside ct-run, or when asked to list user journeys, user flows or acceptance scenarios for a web app. Clickthrough v1, skills only.
---

# ct-flows: write the journeys down

A flow is one user getting one thing done, from where they start to a result
they can see and that is still there later. The list is the journeys the
user cares about, not every possible journey: only listed journeys are
checked, and the report says so.

## 1. Which journeys

Ask the user (review mode) or take from the README and product docs (auto
mode): what do people come to this product to do? Look at the running app
too (Claude Code's browser tools are fine for exploring), so the steps use
the labels on the screen. Write each journey in the user's words ("add a
task to a project", not "POST /api/tasks"). Include:

- the main thing the product is for, and signing up and signing in if it has
  accounts;
- every route to the same goal the user mentions (a button and a quick-add
  box are two flows: one can work while the other is broken);
- one wrong-input or not-allowed flow for each P0 goal where it applies (the
  user must be stopped and told why, and nothing wrong saved or shown).

Never copy personal data or credentials into the list: a seeded persona
names the variables that hold its test account, which the user writes in
`clickthrough-tests/.env` (`ct-test`).

## 2. Write each flow

In `.clickthrough/flows.yaml`, under `flows:`, with `product.purpose` (what
the product is for) and at least one persona under `personas:`. This is the
format the stricter Clickthrough mode reads (`install.sh --v1`), so it can
start from the same list and add its own result fields.

```yaml
product:
  purpose: "Small teams plan projects and track their tasks"
personas:
  - {id: P1, name: Member, auth: "signs up in the test"}   # or: "seeded; CT_P1_EMAIL, CT_P1_PASSWORD"
flows:
  - id: F1
    persona: P1
    priority: P0            # P0: pointless or unsafe without it; P1: important; P2: nice to have
    variant: normal         # or alternate, wrong_input, not_allowed, interrupted, empty, return_visit, handoff
    start: "logged out, on the home page"
    steps:
      - do: "click Sign up, fill email and password, submit"
        see: "the dashboard with a welcome message"
    persisted: "an account with this email"   # what must be saved, stated so it can be read back
    test_file: clickthrough-tests/F1-sign-up.flow.ts
```

- `start`: where the user really begins, usually logged out at the entry
  page, not a deep link.
- `steps`: each a `do` (a user action, with the labels on the screen) and a
  `see` (what the user should then see). No endpoint or function names.
- `persisted`: what must be saved, so a second path can read it back: a
  reload in a new browser context that signs in again, the app's API from a
  new context, or a read-only query on the local test database. A reload in
  the same browser can show what the page cached, not what the server
  stored.
- `priority`: set it now, before any result is known. Changing it later
  changes the confirmed list and needs the user's confirmation again.
- Expected results come from the README, docs or the user. Where they are
  silent, use what a reasonable user would expect and say so in the report.
- No results here (`status`, `last_run`): results live in the run report.

## 3. Check and show

Read the file back: it parses, ids are unique, and every flow has a persona,
priority, variant, start, steps with `do` and `see`, `persisted` and
`test_file`. Then show the user the list (id, priority, what the user does,
what they should see) and ask which journeys are missing and whether the
priorities are right. Only the user confirms the list, in the conversation;
never treat your own agreement as theirs. Adding, removing or
reprioritising a flow later needs their confirmation again.
