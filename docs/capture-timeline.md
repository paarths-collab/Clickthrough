# Network and console capture, the run timeline, notes and report sizes

Status: v2.1, unreleased. Not part of the 2.0 line.

Every browser check (`ct.py check`, also when it runs under `ct.py run`)
records, for each step of each journey, the network traffic the page sent as a
standard HAR 1.2 file and the console messages and page exceptions it
reported. Each journey also gets a timeline: when each step started and ended,
where it failed, and the notes a person or an agent added. The timeline is shown
in `report.html`, in the dashboard's evidence viewer and in the shareable
Markdown report, which now comes in four sizes.

## What is written

In the journey's folder of the result (next to `trace.zip`, `events.json` and
`steps.json`):

| File | What it holds |
|---|---|
| `step-N.har` | HAR 1.2: one `pages` entry (`id` `step-N`, the step's description) and one entry for every request the page sent while step N ran (`pageref` `step-N`): method, URL, query, headers, cookies, request body, status, response headers, cookies and body, and timings. A multi-user journey has one file per step, with each entry's actor in `_actor`. |
| `step-N.console.json` | Every console message (`log`, `warning`, `error`, ...) and page exception (`exception`, with its stack) reported during step N, with its time, type, text and source URL. |
| `capture-timeline.json` | The journey's markers in order: `journey_start`, `step_start` and `step_end` for each step that ran (with its status), `failure` where it failed (with the error), `journey_end`. Each has `at` (UTC) and `t_ms` (milliseconds since the journey started). |

- **Every request is counted.** A request that failed has `_error` (for
  example `net::ERR_ABORTED`) and, when an answer had started, its status and
  headers; one that was still open when the journey ended has
  `_error: "no response before the journey ended"`; one whose details could not
  be read is still an entry. The `entries` count in `summary.json` (under the
  journey's `captures`) is the number of entries in the file.
- **Bodies.** Text bodies (HTML, JSON, JavaScript, CSS, XML, forms) are stored
  up to 1 MiB each, longer ones cut with a comment that says so; binary bodies
  (images, fonts) are not stored, only their size. A body the browser no longer
  holds (a redirect, or a request the page abandoned) has a comment instead.
- **Not captured:** requests of other pages or popups the journey opens, the
  API calls a `denied` step makes itself (they are in `events.json`), and
  `httpVersion` (recorded as `unknown`; the browser API used does not report it).
- **Steps that did not run have no files.** A journey that stopped at step 3
  has files for steps 1 to 3.
- **Hashed like the rest.** The files are listed with their SHA-256 among the
  journey's `artifacts` in `summary.json`, so `ct.py verify` checks them. A
  result whose `summary.json` declares `capture` (every result written from
  this version on) must have the HAR, the console log and the timeline of every
  step, or `verify` reports the missing file; older results are verified as
  before. Under `ct.py run` every `.har` and `.json` file of the attempt is
  hashed into the receipt, so the receipt binds them too.

The files are **private evidence**, like the trace: they hold what the app
sent, including session cookies and anything a page prints. Only values read
with `value_env` are replaced (by `<value of NAME>`) before anything is
written, as in `events.json`: as typed, and also percent-encoded (as a form
POST sends them, a space as `+` or `%20`), JSON-escaped and HTML-escaped.

## Notes

A note is a line of text on a run's timeline. It is an annotation, never
evidence: it changes no receipt, no result and no hash.

```bash
python3 .clickthrough/bin/ct.py note --run .clickthrough/runs/check-2 --flow F001 --step 3 "The spinner stays for 4 s here"
python3 .clickthrough/bin/ct.py note --run .clickthrough/runs/check-2 --author agent "Rerun after the fix to the save button"
```

`clickthrough note ...` (the [package](package.md) command) is the same.

- `--run` is a result folder of `ct.py check` under `.clickthrough/runs/` (the
  folder that holds `report.html` and `summary.json`; under `ct.py run` that is
  `.clickthrough/runs/RUN/evidence/ATTEMPT/browser`), or a run (a run ID, or
  its folder, which holds `run.json`). Anything else, a folder outside
  `.clickthrough/runs/` or a path through a symlink is refused, so a note never
  changes the product's files.
- `--flow` names the journey (for a finished check result it must be one of
  its journeys; a note on a journey with viewports applies to each viewport's
  result); `--step` the step, which needs `--flow`. With neither, the note is
  about the whole run.
- `--author` is `user` (the default) or `agent`. The text is 1 to 2000
  characters; credentials in it are redacted (the redaction `ct.py export`
  uses) before it is stored.
- Notes are appended to `notes.jsonl` in that folder (mode 600, never through a
  symlink). `report.html` is written again with the note in it;
  `summary.json` is not touched.

Where a note is shown: in a journey's timeline right after the step it is about,
otherwise at the time it was written (after the end, for a note added later);
a note on the whole run is listed under "Notes on this run". The dashboard
shows a receipt's timeline with the notes of its check result and the notes on
its run for that flow.

**MCP tool.** With `notes: {enabled: true}` in `.clickthrough/mcp.yaml`, the
MCP server has `add_note` (arguments `run`, `text`, optional `flow_id` and
`step`), which runs `ct.py note --author agent`; see
[one-mcp.md](one-mcp.md). Without that file the server stays read-only.

## Report sizes

`ct.py export --from-browser-run DIR --out FILE.md --size SIZE` writes the
shareable Markdown report at one of four sizes (default `standard`):

| Size | Journeys | Steps | Timeline | Network, per step | Console, per step | Other |
|---|---|---|---|---|---|---|
| `full` | status, error | every journey | every marker and note | every request: method, URL, status, time; request and response headers and cookies (redacted); request and response bodies cut to 16384 characters | every message, cut to 4000 characters | warnings, accessibility, captures withheld, changes, notes on the run |
| `standard` | status, error | every journey | every marker and note | every request: method, URL, status, time; no headers or cookies; bodies cut to 1024 characters | every message, cut to 500 characters | warnings, accessibility, captures withheld, changes, notes on the run |
| `compact` | status, error | journeys that did not pass | failures and notes only | failed requests only (an error such as `net::ERR_ABORTED`, no response, or status 400 and above): method, URL, status, error; no bodies | errors and exceptions only, cut to 300 characters | warnings, changes, notes on the run |
| `minimal` | status, error | none | none | none | none | none |

**Raw text is left out by default** ([shareable output](shareable-output.md)),
at every size. Without `--include-raw` the report shows:

- a request as its method, path template (`/api/login?{query}`), status code
  and time;
- headers and cookies by name only;
- a body by its type and character count;
- a console message by its type;
- each timeline marker by its kind, step, status and time;
- a note by its author.

Error text, console text, bodies, header and cookie values, notes and URL
queries become `[raw text left out; rerun with --include-raw]`. With
`--include-raw` the table above applies as written, and everything passes
through the redaction described below.

A result folder written before this version has no captures or timeline; its
`standard` report has the same content as the report `export` wrote before
(the closing line now also names the size and the network and console text).

**What is removed before anything is shared**, at every size, through the
redaction in `ct_core` (`redact_har`, `redact_console`, `redact`):

- the values of credential and session headers (`Authorization`, `Cookie`,
  `Set-Cookie`, anything with auth, token, secret, password, API key, session,
  CSRF or XSRF in its name, such as `X-Auth-Key`) and every cookie value;
- query, form, multipart and JSON fields with secret names (`password`,
  `passwd`, `token`, `api_key`, names with session, CSRF, XSRF, auth or JWT in
  them, `sid`, `pin`, `pwd`, `pass`, `passcode`), in request and response
  bodies, also in body text that does not parse as a whole (a JSON body stored
  cut at 1 MiB, an XSSI-prefixed JSON response, an inline script in a page:
  `"name": value`, `name: "value"`, `name=value`); the value of an HTML
  `<input>` with such a name (a hidden `csrf_token`) and the content of a
  `<meta>` with such a name (`csrf-token`); user names and passwords in URLs,
  and secret-named query fields also in URL-valued headers (`Location`,
  `Referer`, `Content-Location`, `Origin`, `Link`); and known secret
  signatures (`Bearer ...`,
  `sk-...`, `ghp_...`, `AKIA...`, private keys) and `password=...`-style text
  in any text;
- every value found that way (of 8 characters or more) wherever else it
  appears: a session ID a page echoes in its body, or a token a login API
  returned that the page prints to the console, is removed there too, as
  written and also percent-encoded (in another request's query string or a
  form body), JSON-escaped or HTML-escaped; a cookie value counts also without
  its quotes and URL-decoded;
- text typed into the page (`fill` values of 3 characters or more), also where
  a request or a page echoes it, as typed or percent-encoded (a form POST sends
  `Typed+Person+Name`), shown as `<entered text>`;
- the project and home folders and other local paths, as before;
- names from `--redact-key` and patterns from `--redact-pattern`.

Bodies and console messages are cut after redaction and after entered text is
masked, so no part of a removed value is left at the cut. Binary bodies are
never included. A capture
file that is missing, unreadable or no longer has the hash the run recorded
is not shown ("not shown (missing, unreadable or changed since the run)").
The export still refuses to write a report in which a known secret signature
remains.

This is pattern-based. A secret in a field with an ordinary name, in a body
the app sent, with no known signature and not seen as a cookie or header
value, can be missed. Review the report before sharing it, more so at `full`.

## What was tested

`tests/test_ct_capture_timeline.py`:

- HAR structure and counts, failed, open and unreadable requests, binary and
  oversized bodies, and `value_env` replacement, with stand-ins for
  Playwright's request objects; the files, index and markers `ct.py check`
  writes for passing and failing journeys (the fake browser of
  `test_ct_quick.py`); the `verify` rule; `report.html`.
- Synthetic secrets in headers, cookies, query strings, JSON and form bodies,
  URL credentials, an echoed session ID, console messages and an exception:
  none appears in any report size, and each size holds what the table says.
  Also: a login API's token printed to the console, multipart fields (also in
  a body stored cut), `X-Auth` headers, a quoted cookie echoed in a page, a
  JSON `sessionId`, a hidden `csrf_token` input, `passwd=` text, `value_env`
  values with special characters in an ordinarily named form field and a JSON
  body (stored files and every report size), and entered text sent
  percent-encoded or falling at the cut of a body or a console message. And:
  a cookie and login tokens with `+`, `/` and `=` echoed percent-encoded in
  other requests' queries, a form body and the console; session fields in a
  JSON body stored cut, an XSSI-prefixed response and inline scripts; a
  `<meta name="csrf-token">`; `sid` in `Location`, `Referer` and `Link`.
- `ct.py note` (accepted and refused targets, symlinks, redaction, the
  unchanged `summary.json`), the `add_note` MCP tool over stdio, and the
  dashboard's timeline.
- **The real sample app** (`sample-app/`, Node.js) in a real Chromium: a
  journey that logs in, one on a page added for the test that leaks synthetic
  secrets, and one on the sign-up page. Each step's HAR parses, its entry count
  matches `summary.json`, the session cookie the login set is on the dashboard's
  API calls, the console log holds the page's messages and exception, the
  typed password is in no stored file, no report size holds a secret, and a
  `ct.py run` receipt hashes every HAR, console log and timeline (and
  `ct.py verify` passes). These tests need Playwright 1.58.0 with its Chromium
  and Node.js 22, and are skipped, with the reason, without them. Docker mode
  was not run.
