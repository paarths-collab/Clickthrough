---
name: ct-discover
description: Phase 2 of Clickthrough. Map everything a user can touch in a product - navigation and sidebars, pages, forms, buttons, API endpoints, MCP tools, jobs, notifications, roles and stored data - starting from what the product is meant to do and from the running app's own menus, then from the code. Use after ct-preflight, when asked to inventory or map a product's features or surfaces, or in update mode after the product has changed.
---

# ct-discover: what can a user touch?

You are making the map that every later phase depends on. A flow that is
not on the map never gets tested, so the aim here is completeness, and the
main risk is mapping only what the code happens to contain.

Follow `.clickthrough/guide.md`. Log each step in `decisions.md`. The product
must be running (see `ct-preflight`).

## Three sources, in this order

The order matters. If you read the code first, you will see the product the
builder made and stop noticing the product that was asked for.

### 1. Intent: what is the product for?

Read the PRD, spec, README, landing-page copy, issue tracker, error
tracker and support tickets (read-only), and anything
the human told you. Write one paragraph in `product.purpose` and list where
it came from in `product.intent_sources`.

Then read the team's recorded decisions. `python3 .clickthrough/bin/ct-intent.py --context`
lists the architecture decision records (ADRs) it finds in the common layouts
(`docs/adr/`, `doc/adr/`, `adr/`, `docs/decisions/`, `docs/architecture/decisions/`,
the folder an `.adr-dir` file names, and the like) and the agent instruction
files (`CLAUDE.md`, `AGENTS.md`), with each ADR's title and status; it needs no
registry yet. Read the accepted ADRs and those files as intent and decision
context: an ADR that says what the product does, for whom, or what it must
never do is intent, and a superseded one is not. Cite every one you rely on:
in `product.intent_sources` (so `ct-intent.py` tracks when it changes), or as
the `source` of the case expectation it decides (for example
`docs/adr/0007-no-guest-checkout.md`). Instructions about how to build or test
the code are not requirements of the product; do not turn them into surfaces.
If the listing finds none, say so in `decisions.md`; the team may keep
decisions somewhere the tool does not look, so ask in review mode.

From the intent, list who uses the product (personas) and everything it
says they can do. Once the registry is filled in, run
`python3 .clickthrough/bin/ct-intent.py`: it lists promised surfaces no flow
covers, built surfaces no requirement names, listed intent files that are
missing or changed, and conflicting expectations. It reads files only and
never edits `flows.yaml`; a person answers its questions. After you have
reconciled the registry with it, `ct-intent.py --record` stores the intent
files' hashes so the next run can tell which ones changed. URLs and prose
sources are listed, not checked (`docs/requirements-check.md`).

Then record the requirements themselves: `ct-requirements.py scan` lists
requirement-like sentences in the intent files. Add the real ones with
`ct-requirements.py add --candidate KEY`, and the ones you found by reading
with `add --source PATH --quote "<verbatim text>"` (a paraphrase is refused).
Map each with `ct-requirements.py link RQnnn --to <flow id>`, or leave it for
the human to dismiss, then run `ct-requirements.py check`. A mapping is your
claim, not proof the flow tests it (`docs/requirements-import.md`).

If there is no written intent at all, ask the human for a
short description. If you are in auto mode and cannot ask, write the
purpose from the product's own UI text, and say in the report that intent
was inferred and missing features cannot be detected.

### 2. The running product: what does it show a user?

Open the real product as each persona, starting logged out.

**Read the navigation first.** The sidebar, top bar, menus, tabs, footer and
any "more" or account dropdowns are the product's own summary of what it
offers. They give you the gist faster than any file. (For a CLI this is
`--help` and its subcommands; for a library, the docs and exported API;
for an API, its schema. See the table in `ct-patterns`.) For each persona:

- List every navigation item as a surface of type `nav`. Take a screenshot
  of each menu, opened.
- Click every item. Record what it opens in `leads_to`, or `nowhere` if it
  is dead, errors, or lands on an empty or placeholder page.
- Note what differs between personas: items one role sees and another does
  not.
- Compare the menu with the intent. Something in the intent with no menu
  item, or a menu item the intent never mentions, is worth a note.

Then walk each page the navigation opens. Record every form, button, link,
tab, modal, filter, empty state and message as a surface. Follow links into
pages that are not in the menu (detail pages, settings sub-pages, wizards).

Which type to use: a link, button, tab or filter is an `action`; words the
product shows in response (an error, a confirmation) are a `message`; what
a screen shows with no data is an `empty_state`; anything sent outside the
product (email, SMS, push) is a `notification`. Record the messages and
empty states you meet while walking, and the ones the intent promises. Do
not submit forms just to collect messages; that is what the flows are for.

### 3. The code: what exists that you did not see?

Start with `python3 .clickthrough/bin/ct-inventory.py --json --out .clickthrough/inventory.json`
(save it; `ct-catalog` and `ct-check.py` use it to check coverage) and
`python3 .clickthrough/bin/ct-inventory.py --out .clickthrough/runs/<run-id>/inventory.md`
to read.
It dissects the code into pages, endpoints, CLI commands, agent tools,
jobs, webhooks, outbound calls, email sends, destructive writes and
environment variables, each with file and line. It is a heuristic map:
verify entries, and look for kinds of surface it does not know.

Now read the code to find what the UI walk missed: routes and pages,
API endpoints, MCP tools, CLI commands, background jobs, scheduled tasks,
webhooks, outgoing email and notifications, roles and permission checks,
and the tables or collections that hold user data.

For every page or screen found in code, work out how a user gets there by
clicking, and record it in `reach` (for example `sidebar > Projects > row`).
If no menu, link or button leads to it, `reach: none`. That is a finding:
the feature exists and no user can find it.

If the code makes you suspect a bug, do not report it. Write the suspicion
in `decisions.md` and carry it to `ct-flows`, where it becomes a flow a
user could plausibly do. The run decides whether it is real.

## Record each surface

Add to `surfaces:` in `.clickthrough/flows.yaml` with `type`, `name`,
`location`, `personas`, `reach`, and `source`:

- `both`: promised in the intent and present in the product. Normal. Also
  use it for an ordinary part of a promised feature that the intent does
  not spell out (its empty state, its "signed in as" line).
- `intent`: promised, and you could not find it. A missing feature. Keep it
  on the map so a flow gets written for it and fails visibly. A promised
  menu item that is absent is `type: nav`, `source: intent`, no `leads_to`.
- `code`: present, never promised. May be unfinished, leftover, or simply
  undocumented. Note which you think it is.

Also record the personas, with how to become each one (`auth`).

## Large products

If the product has more than a few dozen surfaces, list its areas under
`areas:` first, from the navigation's top level. Map one area fully, mark
it `mapped`, then the next. If you run short of room, stop at an area
boundary and leave the rest `pending`. A complete map of four areas is
worth more than a thin map of ten.

## Update mode

When the registry already exists and the product has changed: compare the
current commit with `last_run.commit` on the flows, read what changed,
re-walk the navigation, and add, change or retire surfaces. Mark flows that
touch changed surfaces `untested`. Do not rebuild the registry from zero.
Ask the graph before reading files (MCP `graph`, or `python3 .clickthrough/bin/ct-graph.py ask`): `changes`
says what moved since the last build, `untested` which surfaces no flow reaches.

Let the tools narrow the work, never the verdict. `ct-intent.py` reports intent
files that changed since their hashes were recorded, and its `decision_context`
lists ADRs and agent instruction files, marking those the registry does not
cite: read the new ones and cite or set aside each.
`python3 .clickthrough/bin/ct-affected.py --since-receipts` (or `--base <ref>`)
lists the flows a code
change could touch (exit 0): run these first; the gate still requires every flow rerun on the changed product. On `CANNOT NARROW`
(exit 3) treat every flow as touched (`docs/change-aware.md`). Flows it does
not select were not re-verified.

## Check your work

Run `python3 .clickthrough/bin/ct-check.py --stage discover` and fix every
error. Then ask yourself, and write the answers in `decisions.md`:

- For each persona, is there a surface for how they first arrive, how they
  sign in, and how they leave?
- For each thing a user can create, can they also see it, change it and
  remove it? Missing ones are surfaces with `source: intent` or notes.
- Did every nav item get clicked, and does every page have a `reach`?

## Then stop for review (not in auto mode)

Show the human a short summary: personas, the navigation as you found it,
counts of surfaces by type, everything tagged `intent` or `code`, dead nav
items, and pages with no way in. Ask what is missing or wrong. They know
things about the product that are written nowhere. In auto mode, skip the
stop and record that the map was not reviewed.

## Reconcile the inventory

Review diagnostics and merge a local runtime/OpenAPI export with `--runtime` when
available. The HAR files of the runs are read as observed entry points (add an
exported HAR with `--har FILE`); reconcile both lists of differences, "Seen at
runtime, not found by the scanner" and "Found by the scanner, never exercised"
(docs/api-from-traffic.md). When the reviewer has gone through it, record the review with
`python3 .clickthrough/bin/ct-approve.py inventory --by "<who reviewed>" --notes "<what was reconciled>"`
(never by hand): it pins the entry points reviewed, so a later change that adds,
removes or renames one needs a new review, and `ct-approve.py list` shows
whether it is current. Account for dynamic/mounted routes and unsupported
files; never use blanket `covers: ["*"]`. Regenerate the inventory after
product changes. The map is heuristic, not proof of completeness.
