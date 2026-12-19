# Shareable output: raw text is left out by default

Every output of Clickthrough that is meant to leave the machine is
default-deny for raw text. That covers three features:

- `ct.py export FILE` ([runner](runner.md#compare-reports-and-share-evidence));
- `ct.py export --from-browser-run`, with its network and console capture,
  timeline and notes, at every `--size` ([capture timeline](capture-timeline.md));
- `clickthrough issue` and the MCP issue tool ([GitHub issue](github-issue.md)).

## What goes in

Only structured facts that Clickthrough knows are safe go in:

- step names, built from the step's action, its route as a path template, and
  a plain selector;
- statuses and verdicts, from a closed list of words;
- the HTTP method, the path template and the status code of a request;
- timings and counts;
- ids as Clickthrough writes them (`F001`, `P1`, `journey-2`), run ids,
  timestamps, versions and hashes;
- names of files that exist inside the project;
- header and cookie names, but never their values;
- Clickthrough's own fixed messages.

A path template keeps only common route words (`/api/login`, `/users`). Any
other segment shows as `{param}`. A segment after a token step (`/reset/`,
`/verify/`, `/invite/`, ...) is always `{param}`. A query string shows as
`?{query}`.

## What is left out

Anything else is free text from the product or from a person. It is replaced
by:

    [raw text left out; rerun with --include-raw]

That covers:

- logs and console text;
- page text, HTML and attributes;
- request and response bodies;
- header and cookie values;
- argv and commands;
- environment values and observed values;
- scripts;
- URLs with their query strings;
- strings inside JSON;
- error messages, titles, warnings and notes.

Nothing has to be recognised as a secret to be removed. A value of a shape no
pattern knows cannot leak, because it never goes in.

For each feature this means:

- **A text file** (log, Markdown, transcript) is raw text as a whole. The
  shared copy names the file and gives its sha256, its line count, its
  character count and the marker.
- **A JSON or JSONL file** keeps its structure:
  - a number stays only under a count, timing or status key;
  - a string stays only when its key says what kind of fact it is (`status`,
    `flow_id`, `recorded_at`, `sha256`, `method`, `url` as a path template,
    `artifact` as a project file);
  - every other value becomes the marker;
  - a key that looks like a token becomes `[name N left out]`.
- **The browser run report** keeps statuses, steps, request lines, counts,
  timings, the timeline's kinds and steps, note authors and accessibility
  counts. Bodies are given by type and character count only.
- **The issue draft** keeps the flow, persona and run ids, statuses, the
  failed-assertion counts, the exit code, timestamps, the commit, receipt
  paths and hashes. Its default title is `F7 fails at step 3 in Clickthrough
  run RUN: N failed assertion(s)`.

The command's JSON output says how many values were left out (`raw_text`).

## --include-raw

`--include-raw` puts the raw text back. It still passes through each
feature's existing redaction:

- the export's shareable rules and then `ct_core.redact`;
- for the issue, its shareable cleaner and the transcript credential shapes.

Pattern-based redaction can miss shapes it does not know, so a person must
review the output before posting it. `ct.py export --private` stays the full
local copy and is not for sharing.

In code, the helper is in `scripts/ct_core.py`:

- `shareable_view(include_raw, raw, root, routes)` gives the safe view: call
  it with a value and its kind, use `.step(step)` for a step name, and
  `.document(value)` for a JSON document;
- `add_include_raw(parser)` adds the flag;
- `RAW_LEFT_OUT` is the marker.

All three features use the same helper.
