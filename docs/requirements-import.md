# Requirements import: stated requirements as checked quotes

`ct-intent.py` tells you that `docs/prd.md` changed. `ct-requirements.py` tells
you which requirement in it went away, and which new "must" sentence nobody has
mapped to a flow. The agent (or a person) reads the documents and decides what
is a requirement. The tool keeps that honest: every requirement is a verbatim
quote it can find again in the source.

```bash
python3 .clickthrough/bin/ct-requirements.py scan                       # candidates nobody has recorded
python3 .clickthrough/bin/ct-requirements.py add --candidate 3ce4bf5a18 # record one by its key
python3 .clickthrough/bin/ct-requirements.py add --source docs/prd.md --quote "Owners must be able to archive a project they created."
python3 .clickthrough/bin/ct-requirements.py link RQ001 --to F012
python3 .clickthrough/bin/ct-requirements.py dismiss RQ007 --by "product owner, in chat" --reason "marketing copy, not behaviour"
python3 .clickthrough/bin/ct-requirements.py requote RQ001 --quote "Owners must be able to archive a project they own."
python3 .clickthrough/bin/ct-requirements.py check                      # exit 3 when something needs attention
```

Every command takes `--project DIR` (before the command) and `--json`.

## How it works

- `scan` reads the project files in `product.intent_sources` (or `--source
  PATH`) and lists requirement-like statements that no record accounts for:
  sentences with `must`, `shall`, `should`, `is required` or `required to`;
  user stories ("As a ..., I want ..."); Gherkin scenarios; and task-list items
  (`- [ ]`) under an "Acceptance criteria" or "Requirements" heading. Each has
  a key, file, line and kind. Code blocks are skipped, except a fence marked
  `gherkin`. It writes nothing.
- `add` writes a record to `.clickthrough/requirements.yaml` only when the quote
  is found in the cited file. Both sides are compared after Markdown
  flattening (list, quote and heading markers removed, a heading's closing
  `#`s dropped only when a space comes before them, as in CommonMark, so
  "## Support C#" keeps its `#`; wrapped lines joined,
  emphasis, code ticks and link targets removed, link text kept, table cells
  read one by one), whitespace collapsing and case folding. The quote must
  start and end on a whole word or number: "at most 10" is not found in "at
  most 100", so that edit reads `gone`. It must also lie inside one paragraph,
  list item, table cell, heading or scenario: words from two cells or two list
  items are not one statement. A paraphrase is
  refused. So is a quote shorter than three words, and one that looks like an
  email address, a phone number or a secret, because the ledger is committed.
  `add --candidate` and `--all-candidates` take no `--link`: map each
  requirement with its own `link` call, which prints the quote.
- `link` accepts only ids that exist: a flow, goal or surface in
  `flows.yaml`, or a case id in a case card the registry names. A case whose
  `source` is `docs/prd.md#RQ001` also maps RQ001 (`ct-approve.py` pins the
  part before `#`).
- `dismiss` records who said a statement is not a requirement to test, and why.
  `--by` is recorded as given. `check` lists dismissals grouped by person, so
  many dismissals by one name stand out.
- `requote` is for a reworded sentence: it checks the new quote, keeps the id,
  links and dismissal, records the old hash under `requoted`, and prints the
  old and new text side by side.

## What `check` reports

| Field | Values |
|---|---|
| `quote_state` | `present`; `gone` (the quote is no longer in the source; `hint` shows the most similar statement in that file, as a hint only); `source_missing`; `source_unreadable`; `not_checkable_here` (a ticket export that is not on this machine: counted, not a problem) |
| `map_state` | `mapped` (linked to a flow, or to a case whose flow exists); `goal_only` (linked only to a goal); `no_flow` (linked only to surfaces, or to cases with no existing flow); `unlinked`; `link_unknown` (an id that no longer exists); `dismissed` |
| `new_candidates` | Statements in the sources that no record accounts for |
| `unknown_case_anchors` | A case cites `#RQnnn` that is not in the ledger |

Exit codes: 0 nothing to report; 1 invalid input or a refused change; 3 any
`gone`, `source_missing`, `source_unreadable`, `goal_only`, `no_flow`,
`unlinked`, `link_unknown` or unknown case anchor. New candidates set exit 3
only with `--strict`, because the patterns are heuristic. An intent source
that is missing or unreadable is listed and named in the summary, since no
candidates were looked for in it; with `--strict` it also sets exit 3. A
dismissed record is never a problem.

When everything is clean, the summary says: every recorded requirement is
mapped to a flow or dismissed; this does not show that the flow tests it or
that the product meets it.

## Tickets

Tickets are read from a local export file, never from a service:

```bash
gh issue list --state all --json number,title,body,url > .ct-intake/issues.json
python3 .clickthrough/bin/ct-requirements.py scan --tickets .ct-intake/issues.json --format gh
python3 .clickthrough/bin/ct-requirements.py add --source "ticket:.ct-intake/issues.json#12" --quote "Archiving must work for team owners."
```

`--format json` (the default) reads any JSON list of objects with an id
(`number`, `id` or `key`), a title (`title`, `summary` or `name`), a body
(`body` or `description`) and a url (`url`, `html_url` or `web_url`). CSV is
not read yet. Each ticket title is offered as a candidate of kind `title`.

Ticket text can hold customer names and wording. So a ticket record stores the
ticket id, url, quote hash and length, and the title cut to 80 characters. It
does not store the quote unless you pass `--keep-text`. `add` and `requote`
print a warning whenever a ticket record stores its quote. A url or title that looks like it holds an email address, a phone
number or a secret is not stored (a url keeps its address without the query
string and fragment when that is clean), and stderr names the pattern, never the value.
These checks are best effort. `check` finds the quote again in the export by
its hash. Keep exports
in a Git-ignored folder: the tool warns when an export is tracked by Git. On a
machine without the export (CI, a fresh clone) those records are
`not_checkable_here`, and stderr says how many were not checked, or NOTHING
CHECKED when none were.

## The ledger

`.clickthrough/requirements.yaml` is written only by `add`, `requote`, `link`,
`unlink` and `dismiss`, atomically, with a header asking you not to edit it by
hand. A hand-edited quote that no longer matches its hash is invalid input. It
sits under `.clickthrough/`, so writing it never changes the product
fingerprint or makes a receipt stale. Commit it when authorized.

The ledger is an index of where stated requirements live and which flows they
map to. It never holds approval: an approved expectation is a case card
approved with `ct-approve.py` (`docs/approved-rules.md`).

## Limits

- Candidates are found by pattern. A requirement written without these
  patterns is not found until someone adds it by quote.
- A link is a claim recorded as given. It does not show that the flow tests
  the requirement or that the product meets it. Coverage and evidence remain
  the gate's job.
- Meaning is not read. The tool does not decide whether a sentence is a
  requirement, and does not find two differently worded requirements that
  disagree. `ct-intent.py`'s mechanical conflicts are the honest limit.
- Requirements are not read from code. Code shows what was built; treating it
  as the requirement would make every bug correct by definition.
  `ct-inventory.py` and `ct-intent.py` list built-but-unpromised surfaces as
  questions instead.
- Tickets are read from an export file. This pack does not connect to Jira,
  Linear, GitHub Issues or any other service.
- The personal-data filter is best effort. It finds email addresses, phone
  numbers and secret patterns, not names, company names or addresses in prose.
- It never writes `flows.yaml`, case cards, approvals or the intent-source
  hashes, and it is not part of the readiness gate.
