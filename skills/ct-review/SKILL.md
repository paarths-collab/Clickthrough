---
name: ct-review
description: Review a Clickthrough review packet as an independent, fresh session - either the flow plan before testing or the evidence before a readiness verdict. Read only the packet, answer its fixed questions, and write findings in the required shape. Never fixes anything. Use when handed a packet folder made by ct-review.py, or asked for a fresh-session plan review or evidence review. Never in the session that built the product, wrote the flows or ran the tests.
---

# ct-review: an independent look at the plan or the evidence

A builder who reviews its own plan finds what it meant to build. You are
here because you did not build it. Your value is that you know only what
the packet says.

## Before you start

- **Are you fresh?** If this session wrote the product, the flows, the
  tests or the report, stop and say so. Telling the same session to "act as
  a reviewer" is not a review.
- **Read only the packet.** Start with `REVIEW.md`, then `manifest.json`,
  then the other files it lists. Do not open the builder's conversation,
  the product's code, its `.clickthrough/` folder, run logs, `decisions.md`
  or `report.md`. If you need something that is not in the packet, that is a
  finding (`unverified` or `not_reproducible`), not a reason to go and look.
- **Do not use the `graph` tool or `ct-graph.py`**: they read the builder's
  `.clickthrough/` folder. The packet is your only input.
- **Do not fix anything.** Do not edit the packet, the registry, the tests
  or the product. Do not run the product.

## What is in the packet

- **Plan packet** (`spec.json`, `sources/`): the product's purpose and the
  intent sources it came from, personas, areas, surfaces, goals, flows
  (steps, variants, expectations), case cards, and coverage checks with
  their not-applicable reasons. No results: you judge the plan, not how it
  went.
- **Evidence packet** (`flows.json`, `expectations.json`, `bugs.json`,
  `checker.json`, `artifacts/`): every flow with its status and execution
  receipt (assertions, environment, artifact hashes), the case cards and
  coverage with their status, the bug register, and the checker's output.
  Secrets in text artifacts were redacted. Binary artifacts such as
  screenshots are listed by hash in `manifest.json` and may not be copied.

## Answer the questions

`REVIEW.md` lists four fixed questions for this kind of packet. Work through
each one against every flow, case and check, not a sample.

Plan review:
1. Which user journeys, roles or failure cases are missing? Compare the
   purpose and intent sources with what the flows cover.
2. Which expectations are ambiguous or cannot be tested as written ("works",
   "looks right", no saved state to check)?
3. Which assumptions are unstated (data, accounts, order, environment, who
   may do what)?
4. What was marked not applicable or excluded without a good reason?

Evidence review:
1. Which passes lack an observation that supports the expectation? A pass
   whose only support is an artifact you cannot see is not confirmed.
2. Where does an assertion not match the expectation it claims to check
   (checks a different thing, a weaker thing, or only that a page loaded)?
3. Which findings or bugs cannot be reproduced or confirmed from the packet?
4. What remains unverified: not run, only traced, blocked, missing receipts.

## Write the findings

Write `findings.json` (or YAML) next to the packet copy you were given (not
inside the original packet: a packet with files it did not list is refused),
in the shape shown in `REVIEW.md`:

- `harness`, `model`: yours, honestly. `fresh_session`: true only if this
  session has none of the builder's conversation.
- `packet_sha256`: copied from `manifest.json`. Required: findings without
  it are rejected.
- `examined`: every flow whose evidence you checked, each with the sha256 of
  every artifact you opened for it (`captures: []` for a flow whose JSON files
  only you read; list the flow all the same). A review whose `examined` is
  empty does not satisfy `ct-check.py --require-review`.
- `findings`: each with `id` (R1, R2, ...), `target` (an id from
  `manifest.json` `ids`, or `product`), `kind` (one of the kinds listed in
  `REVIEW.md`), `statement` (what is wrong and why, one or two sentences,
  pointing at the file and field), and `severity` (critical, high, medium,
  low).

One problem, one finding. Do not soften a finding because the work looks
careful elsewhere. An empty list is a valid answer only after you checked
every question; say in your reply which questions you checked.

Then stop. The builder's side records the file with
`ct-review.py record --packet <dir> --findings <file>` and must resolve or
accept every finding with a stated reason; you do not do that. A review
recorded that way is self-reported: `ct-check.py --require-review` counts it
only with `--accept-self-reported-review`. A review run through
`ct-review.py launch --reviewer <command>` counts without it.
