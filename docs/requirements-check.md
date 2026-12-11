# Requirements check: gaps and conflicts against the stated intent

`.clickthrough/flows.yaml` records where the product's intent came from
(`product.intent_sources`), and each surface says whether it was promised,
found in the code, or both (`source: intent | code | both`). `ct-intent.py`
checks those records against each other and against the intent files. It does
not call a model and does not edit `flows.yaml`.

The unstated-requirement review is mechanical: it turns code-only surfaces into
questions, promised surfaces with no flow into gaps, and matching cases with
different expectations into conflicts; `ct-approve.py` separately refuses to
approve a case with no expectation or whose `source` is missing or
`assumption`. It does not infer a requirement the
intent leaves unsaid. That is for a person or a reviewer session
(`ct-review.py`, [fresh review](fresh-review.md)). See also
[release limits](release-limits.md).

```bash
python3 .clickthrough/bin/ct-intent.py            # report
python3 .clickthrough/bin/ct-intent.py --record   # record intent-source hashes, then report
python3 .clickthrough/bin/ct-intent.py --file path/to/.clickthrough/flows.yaml
python3 .clickthrough/bin/ct-intent.py --context  # list ADRs and agent instruction files only
```

The full report goes to stdout as JSON. A short summary goes to stderr.

## What it reports

| Section | Kind | Meaning |
|---|---|---|
| `intent_sources` | `missing`, `unreadable`, `empty` | A listed source file does not exist, is not a readable project file (a folder, an absolute path, a path outside the project), or has no content. |
| | `unrecorded` | The file has never had its hash recorded, so the tool cannot tell whether it changed. |
| | `changed` | The file's content differs from the hash recorded last time. Re-read it and update the registry. |
| | `none_listed` | `intent_sources` is empty, so there is nothing to check against. |
| | `not_checkable` | Not a file: a URL, or prose such as "described by the owner". Listed and counted in the summary (`summary.not_checkable`, and on stderr), not counted as a problem. When every listed source is not checkable, `summary.intent_checked` is false and stderr says that nothing was checked against stated intent: the zero counts then say nothing about the intent. |
| `gaps` | `promised_untested` | A `source: intent` surface that no flow covers: promised and untested. |
| | `goal_without_flow` | A goal with no flow. |
| | `flow_unknown_goal`, `flow_unknown_surface` | A flow names a goal or surface that does not exist. |
| `questions` | `built_not_promised` | A `source: code` surface that is not excluded: built, and in no stated requirement. For a person to answer (intended, unfinished, or leftover?). Not a failure. |
| `conflicts` | `duplicate_id` | The same id twice in one registry list, a case id in more than one card, or two cards with the same card id. |
| | `case_expectation` | Two cases with the same card id and the same `when` condition expect different things. |
| | `flow_expectation` | Two flows share a surface, persona, `start` and `preconditions`, do the same steps, and expect a different `see` at the same step. |
| | `excluded_but_named` | An excluded surface that a readable intent source still names, by its id (exact) or its name (any case, whole words). |
| `unchecked` | `case_card` | A case card named by a surface or goal could not be read or parsed, so its cases were not compared. Cards are read whatever their file name or extension, as the readiness gate reads them. |

Text is compared after collapsing whitespace, ignoring case and dropping
trailing punctuation. Nothing more: "Shows the list" and "Lists the items"
count as different expectations, and a conflict report may be two wordings of
one rule. A person decides.

## Decision context: ADRs, CLAUDE.md and AGENTS.md

Every report has a `decision_context` section, and `--context` prints only that
section (it needs no registry, so discovery can run it first and always exits 0).
It lists:

- architecture decision records found under the common layouts: `docs/adr/`,
  `docs/adrs/`, `doc/adr/`, `adr/`, `adrs/`, `docs/decisions/`, `decisions/`,
  `docs/architecture/decisions/`, `docs/decision-records/` and the like, plus
  the folder an adr-tools `.adr-dir` file names (Markdown, reStructuredText,
  AsciiDoc and text files, at most 500);
- `CLAUDE.md`, `AGENTS.md` and `.claude/CLAUDE.md` at the project root.

Each entry has its path, kind (`adr` or `agent_instructions`), its first heading
as `title`, an ADR's `status` when the file states one (`Status: Accepted`, or a
`## Status` heading and the line under it), and `cited`: whether
`product.intent_sources` or a case `source` names the file. `ct-discover` and
`ct-run` read these files as intent and decision context and cite the ones they
rely on; citing one in `intent_sources` makes the hash check above track it.

This section is a listing. It is never counted as a problem, does not change the
exit code, and is not read for meaning: an uncited or superseded ADR is for a
person or agent to read, and nothing here shows the product follows a decision.

## Conditions on case cards

Case cards (`.clickthrough/templates/case-card.yaml`) have no condition field of their own.
To let this tool compare cases, give a case an optional `when`, either a
string or a mapping of dimension values:

```yaml
cases:
  - id: S001-C01
    flow: F001
    when: {role: member, state: empty}
    expectation: "Shows an empty list with a Create button"
    source: "docs/prd.md#projects"
```

Cases without `when` are never compared with each other. `when` is not part
of the approval pin, so adding it does not invalidate an approval.

## Recording intent-source hashes

Hashes live in `.clickthrough/intent-sources.json`, not in `flows.yaml`:

```json
{"version": 1, "sources": {"docs/prd.md": {"sha256": "...", "recorded_on": "2026-01-31"}}}
```

Run `--record` after the registry has been reconciled with the current intent
(for example after `ct-discover` in update mode). It records every readable,
nonempty file source; missing and empty sources are not recorded. The report
then reflects the new hashes; the JSON field `recorded` lists what was written
and each previous hash. Commit the file with the registry. A source without
`://` is treated as a file when its hash has been recorded, when it names an
existing file (spaces allowed, for example `Product spec.md`), or when it has
no spaces and contains a `/` or `.`; `#anchor` suffixes are ignored. Once a
source's hash is recorded it stays a file: if it is deleted or renamed it is
reported `missing`, even a name such as `README` with no `/` or `.`. Write a
ticket or a person as prose ("ticket ABC-12", "described by the owner") so it
is not read as a path.

## Exit codes

- `0`: nothing to report. Questions alone do not change the exit code.
- `1`: invalid input (unreadable or malformed `flows.yaml`, wrong shapes, a
  corrupt `intent-sources.json`). The JSON is `{"error": "..."}`.
- `3`: intent-source problems, gaps, conflicts or unchecked cards found.

## Limits

This is a mechanical check. It cannot read a PRD, ticket or README for
meaning, so it cannot tell that a promise is missing from the registry, that
two differently worded expectations disagree, or that the product does what
the intent says. When it finds no conflicts it says "no mechanical conflicts
found", never "no conflicts". Mapping the intent into surfaces, goals and
flows stays the job of `ct-discover` and `ct-catalog` and of the person who
reviews the map; this tool tells them where the records are inconsistent or
out of date.
