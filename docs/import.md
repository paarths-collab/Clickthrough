# Importing a recorded session: reported, not proven

Someone recorded a bug with a session recorder, or saved a HAR from their
browser's developer tools. `clickthrough import-session` turns that file into a
draft bug and a draft journey to reproduce it. Both are labelled **reported, not
proven**: they are a lead, never evidence. They never count toward READY. Only
Clickthrough's own run of a registered flow can show the bug, and that run is
linked back to the import.

```bash
clickthrough import-session session-export.zip     # a session-recorder ZIP export
clickthrough import-session network.har            # or a plain HAR file
clickthrough import-session list                   # imports and their reproductions
clickthrough import-session link IMP-0123456789ab --run-id RUN --flow F007
```

Without the package, run `python3 .clickthrough/bin/ct-import-session.py` with
the same arguments. Add `--project DIR` to name the project (default: the
current folder) and `--json` for JSON output. It exits 0 when done and 1 when it
refuses; a refused file writes nothing.

## What it reads

- **A session-recorder ZIP export**: a `report.md` and a `network.har`, at the top
  of the archive or in one folder inside it. This is the export format of the
  Proofline session recorder; Clickthrough reads only that exported format and
  shares no code with the recorder (Proofline is AGPL-3.0; Clickthrough is MIT).
  Either file may be missing, not both. Other entries, such as screenshots and
  videos, are checked like every entry and then left unread.
- **A plain HAR file** (HAR 1.2 JSON with `log.entries`).

From `report.md` it takes the first `# ` heading as the title, each list item
under a heading that names steps (or "reproduce") as a step, the text under a
heading that names expected or actual (or observed) behaviour, and the first
`http(s)` URL as the start page. Any other Markdown layout still imports; the
fields it cannot find stay empty.

From the HAR it keeps, per request, the method, the URL, the response status,
the MIME type and the start time. It never reads headers, cookies, request
bodies or response bodies. URLs lose their user name and password and their
fragment, every query value becomes `<redacted>`, and credential-like text is
redacted as in receipts. Report text is redacted the same way and each field is
cut at 2,000 characters.

## Safety

The file is read into memory and never extracted, and nothing in it is run. It
must be a regular file, not a symbolic link, of at most 64 MiB. The whole
archive is refused, and nothing is written, when any entry:

- has an absolute path (`/...` or a drive letter), a `..` part, a backslash, a
  NUL or an empty name (zip-slip);
- is a symbolic link;
- is encrypted;
- appears twice (names compared without case);
- is larger than 32 MiB uncompressed, or over 1 MiB and more than 200 times its
  compressed size (a likely zip bomb);

and when the archive has more than 2,000 entries or more than 256 MiB in all.
`report.md` is read up to 1 MiB, `network.har` up to 32 MiB, and at most 5,000
requests are kept. A `.clickthrough/imports/` that is a symbolic link, or a link
anywhere on the way to a file it writes, is refused.

## What it writes

`.clickthrough/imports/IMP-<first 12 hex digits of the file's SHA-256>/`:

| File | Contents |
|---|---|
| `import.json` | the import record: label, kind, file name (no folder), SHA-256, time, counts, and `reproductions` |
| `draft-bug.yaml` | `draft: true`, the label, `how_known: reported`, the title, the reported steps, expected and actual behaviour, and the failed requests (status 400 and above) |
| `draft-journey.yaml` | `draft: true`, the label, the start page and the steps to repeat, ending with the expected result; `status: untested`, `test_file: null`, and goal, persona and priority left for a person |
| `requests.json` | the redacted requests and `observed_api`: each distinct `METHOD scheme://host/path` that is not a page or a static file |

`.clickthrough/imports/.gitignore` holds `*`, so imports stay private and are
never committed: a recording can hold personal data. Importing the same file
again writes nothing and prints the existing id. `observed_api` is recorded for
a later observed-API list; no other tool reads it yet.

## Why a draft never counts

- The drafts are not in `flows.yaml` or `bugs.yaml`, so the gate never reads
  them. Importing changes neither the verdict nor the runs.
- Copied into `flows.yaml` or `bugs.yaml` with `draft:` still in them, they are
  an error (`ct-check.py` exits 1), whatever status they claim. A draft bug's
  `how_known: reported` is not a valid value there either.
- A receipt, artifact or observations file under `.clickthrough/imports/` is
  never evidence: the gate reports it as an error, and `ct.py run` and
  `ct.py record` refuse it and record nothing.

## Reproducing it

1. Turn the draft journey into a flow: fill in goal, persona and priority, write
   its test (the `ct-test` skill), and add it to `flows.yaml` without `draft:`.
2. Run it with `ct.py run` (or `clickthrough run`) in a new run.
3. Link the run to the import:
   `clickthrough import-session link IMP-... --run-id RUN --flow F007`.

`link` needs a flow in `flows.yaml` that is not a draft, and a valid receipt for
it in that run, recorded after the import, as `ct-history.py flows` lists it. An
executed failing receipt links as `reproduced`; an executed passing one as
`not_reproduced`. An agent-reported receipt, or none, is refused: the
reproduction must be a run the test executed. The link is added to the
import's `reproductions`; linking the same run and flow again replaces it.

The import stays reported, not proven, after a link: the run's own receipt is
the evidence. To make the bug count, record it in `bugs.yaml` the usual way
(`how_known: ran`, `found_in: {run: RUN}`, the flow under `flows`), without
`draft:`.
