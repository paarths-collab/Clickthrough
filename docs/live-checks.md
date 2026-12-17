# Live checks: read-only checks of a live site, with recorded consent

`clickthrough live` checks a deployed website from the outside: do its pages
load, are its same-origin links broken, does it log console errors or fail
requests, and what does a basic accessibility scan find. It runs only after a
person has recorded consent for that exact site, and it is read-only in the
browser: it never submits a form, and every request that could change data is
blocked and recorded.

A live check is not journey evidence. It never counts toward READY (see
[Results never make READY](#results-never-make-ready)). To prove a journey, run
its test with `ct.py run` ([runner](runner.md)).

The command is `clickthrough live` from the package ([package](package.md)), or
`python3 .clickthrough/bin/ct-live.py` in a project installed with `install.sh`.
`check` needs Playwright with Chromium: install the package with its `browser`
extra, then `python3 -m playwright install chromium`.

## 1. Record consent

```bash
clickthrough live consent --origin https://example.com --by "Dana Ortiz" --scope read-only --expires 2027-03-31
```

This writes a record to `.clickthrough/live/consent.yaml`:

| Field | Holds |
|---|---|
| `origin` | the one origin the consent covers: scheme, host and port, normalised (`HTTPS://Example.com:443/` is `https://example.com`) |
| `by` | the person who records the consent and answers for it |
| `scope` | `read-only`, the only scope there is |
| `created` | when the record was written (UTC) |
| `expires` | when it stops allowing checks: a date means the end of that day, UTC; at most 366 days ahead |
| `statement` | what the person states by recording it (below) |
| `hash` | `sha256:` of the fields above |

An origin with a path, a query, a user name or password, or a scheme other
than `http` or `https` is refused, and so is an expiry in the past or more than
a year ahead. Recording consent again for the same origin replaces its record.
`clickthrough live consents` lists the records and whether each allows a check
now; `clickthrough live revoke --origin https://example.com` removes one.

The hash detects accidental edits; it is not a seal. It is a plain SHA-256 of
the fields with no key, so anyone who can write the file, an AI agent
included, can recompute it or simply run `clickthrough live consent`. What
stands behind a record is the person named in `by`, not the hash. The
366-day limit is checked again whenever a record is read.

The file is meant to be kept: commit it if your team reviews such records. It
holds the name given with `--by`.

## 2. Run a check

```bash
clickthrough live check --origin https://example.com --path / --path /pricing
```

Before any request is sent, the check reads `.clickthrough/live/consent.yaml`
and refuses (exit 2, nothing requested) when:

- no record names this exact origin. Consent for `https://example.com` does not
  cover `http://example.com`, `https://www.example.com` or
  `https://example.com:8443`;
- the record has expired, or was created in the future;
- the record was edited after it was written (its hash no longer matches, for
  example an `expires` moved by hand): record consent again instead;
- the record lasts more than 366 days from `created` to `expires`;
- the file or a folder on its way is a symbolic link, or the file is not a
  consent file.

Then it:

1. reads `robots.txt` of the origin;
2. loads each `--path` (default `/`) in Chromium, one after another, and
   records its status, load time and title, console errors, uncaught page
   errors, failed requests and HTTP errors of the page's own requests;
3. runs axe-core (the same pinned copy as the quick check) on each page:
   violations at or above `--impact` (default `serious`) are problems. As in
   the quick check, automated checks cover only part of accessibility;
4. collects the page's links and checks each same-origin one once (the
   fragment is ignored) with HEAD, or GET when HEAD is not allowed (405 or 501).
   Redirects are reported, not followed. Links to other origins are counted,
   never requested. At most `--max-links` (default 100) are checked;
5. with `--screenshots`, saves a screenshot of each page with sensitive
   elements masked (below).

A page counts as checked only when it ends on the consented origin. A page
that ends elsewhere (redirected to another origin, or left on the browser's
error page because a navigation it started at once, by a script or a meta
refresh, was blocked) is reported as `not checked: the page ended away from
the origin`, with the URL it ended on, and is a problem.

The result goes to `.clickthrough/live/checks/<time>-<id>/report.json`, with
the accessibility details next to it (`page-N-axe.json`; like the report, each
carries `"label": "live check"`). Add `--json` to print the report.
`.clickthrough/live/.gitignore` keeps the `checks/` folder out of Git: a live
site's pages can show its data.

| Option | Default | |
|---|---|---|
| `--path PATH` | `/` | a page to load, starting with one `/` (repeatable) |
| `--interval SECONDS` | 1.0 | at least this long between the check's own requests; the floor is 0.25 |
| `--max-links N` | 100 | same-origin links to check at most |
| `--max-requests N` | 300 | browser requests in all; more are blocked and counted |
| `--settle-ms MS` | 1000 | wait after each page loads, so its scripts run and their errors are seen |
| `--impact LEVEL` | `serious` | `minor`, `moderate`, `serious` or `critical` |
| `--screenshots` | off | save a masked screenshot of each page |
| `--sensitive-selector CSS` | | another selector to mask (repeatable) |

Exit codes: 0 when no problem was found on the pages and links checked, 1 when
problems were found (a page failed to load or answered 400 or more, a broken
link, console or page errors, failed requests or HTTP errors, accessibility
violations, a page that ended away from the origin, a write that got past
request routing) or nothing was checked:
robots.txt could not be read (no answer, 429 or a server error: the site may
be down), or no page was loaded (each one was refused by robots.txt, failed or
ended away from the origin), 2 when the check was refused or could not run (no valid consent,
invalid options, Playwright or Chromium missing). `consent`, `revoke` and
`consents` exit 0, or 2 when they refuse. "No problems found" is about what
was checked; it is not a verdict on the site.

## Read-only in the browser

The check never clicks, types or submits anything. A page's own scripts still
run, so the browser enforces read-only, and records each attempt it stops in
the report's `blocked` list (kind, method, URL and the page it came from;
never a request body):

| Attempt | What happens | `kind` |
|---|---|---|
| any request whose method is not GET or HEAD: `fetch`, XMLHttpRequest, a form posted by the browser, an `<a ping>`, to any origin, from the page, a frame or a dedicated worker | aborted by Playwright request routing before it leaves the browser | `write request` |
| `navigator.sendBeacon()`, and a `fetch()` with `keepalive` whose method is not GET or HEAD | refused in the page (`sendBeacon` answers false, the `fetch()` is rejected), because Chromium can send these past request routing while a page is being left (from `pagehide` or `unload`, after a navigation the page started was blocked). A GET or HEAD with `keepalive` is sent without it, as an ordinary routed request | `write request` (`via` says which) |
| any HTTP write that still gets past request routing (for example through a frame's own functions taken before the page is left) | stopped at the network level by a second, browser-wide layer (DevTools `Fetch` interception for the whole browser), recorded, and the check **fails**: it exits 1 with `a write request went past request routing`, listed under `writes_past_routing`. A write seen in the page's network events that routing did not stop counts the same way | `write request` (`via`: `stopped by the browser-wide block`) |
| a CORS preflight (`OPTIONS` the browser sends before a cross-origin request with a non-simple header, such as `Content-Type: application/json`) | not a write and not recorded: it is part of the request it precedes. It is answered in the browser, by request routing or the browser-wide layer, with the headers Playwright's routing gives it, and never reaches the site; the request itself is then routed like any other | none |
| `fetchLater()` (a request the browser sends later, even after the page is left) | refused in the page; the browser runs with `fetchLater` turned off, because Chromium sends these requests past request routing | `deferred request` |
| a form submission, by a submit event (a click, Enter, `requestSubmit()`) or by `form.submit()` | stopped in the page before the browser builds the request, whatever its method | `form submission` |
| a top-level navigation the check did not start (a script setting `location`, a meta refresh, a popup from `window.open`) | aborted | `navigation started by the page` |
| a WebSocket opened by the page or a frame | never connected to the server (Playwright WebSocket routing) | `websocket` |
| a WebSocket (or other non-http connection) opened by a dedicated worker, at any depth | refused by the browser before it connects: every document and script the check receives gets a content security policy added (`connect-src http: https: blob: data:`), which blob: and data: workers and frames inherit; Chromium passes neither a worker's WebSocket through Playwright's WebSocket routing nor init scripts into workers. The browser reports each refusal to an address under `.invalid` that the routing answers itself | `websocket` (`connection` for another scheme) |
| a SharedWorker (`new SharedWorker(...)`) | refused in the page before the worker script is requested; the browser runs with SharedWorker turned off, because Chromium does not pass a SharedWorker's requests through request routing | `shared worker` |

Service workers are blocked, so no request goes around the routing, and
downloads are refused. To add the policy, the documents and scripts the
browser loads are requested by Playwright for the browser and handed to it
with the policy added; the site's own policies stay in force next to the
added one. The browser does not pass the next request of a redirect through
routing, so redirects of frames and scripts are followed by Playwright, and
the result is handed to the browser under the URL first requested (a frame
that redirects shows its final page under its first URL). A blocked attempt is recorded, not counted as a
problem: many sites send analytics with POST. The browser's console message for
each blocked request is left out of the console errors.

Not covered: GET requests can change data on a badly built site (a "delete"
link that works with GET). The check never requests a link it finds with the
browser, and checks links only with HEAD (or GET when HEAD is refused), but it
cannot tell what a site does on a GET. Requests to other origins that a page
makes itself with GET (fonts, images, scripts from a CDN) go out as they would
for any visitor; they are not paced. Requests are judged by their method
only: their URLs and the GET requests a page's scripts make are not inspected.

Redirects of the check's own page loads are followed by the check itself, as
paced requests, only on the origin, where robots.txt allows the next URL, and
at most 5 times; the page's entry lists them under `redirects`. A redirect to
another origin is not followed (nothing is requested from that origin): the
page is reported as `not checked: the page ended away from the origin`, a
problem. A redirect to a URL robots.txt disallows, or more than 5, is a
failed load. So is a redirect whose `Location` has a backslash, a space or a
control character, or a user name or password, whatever origin it seems to
name: the browser reads such a URL by its own rules (a backslash is a slash),
which can name another host than Python reads. Before the browser requests a
page the check loads, the routing also compares the URL as the browser
resolved it with the origin, and blocks it if they differ (`page load off the
origin`). (Links found on a page are checked with HEAD and their redirects
are not followed.)

## robots.txt and pacing

robots.txt is read based on [RFC 9309](https://www.rfc-editor.org/rfc/rfc9309),
stricter in some cases, with the user agent `ClickthroughLiveCheck` (rules for
`*` apply when there are none for it):

- a page or link it disallows is not requested, and is reported as
  `not loaded: robots.txt disallows it` or `not checked: robots.txt disallows it`;
- no robots.txt (404 or another 4xx) allows everything;
- 401, 403, 429 (too many requests), a server error, a redirect or an
  unreachable file disallow everything. The RFC allows everything on any 4xx,
  401, 403 and 429 included, and
  asks crawlers to follow up to five redirects; the check does neither;
- at most the first 64 KiB of the file is read (the RFC asks for at least
  500 KiB);
- a `Crawl-delay` longer than `--interval` is used instead.

A robots.txt that cannot be read (no answer, 429 or a server error) is a problem
of the check (exit 1), not a pass: the site may be down.

Every request the check makes itself (robots.txt, each page load, each link
check) waits until at least `--interval` seconds have passed since the last
one. Requests a loaded page makes for its own resources are not spaced, but
their number is capped by `--max-requests`. The browser's user agent ends with
`ClickthroughLiveCheck/1.0 (read-only; consent recorded)`, and link checks use
that text as their user agent, so the site's owner can find the checks in their
logs.

## Screenshots

With `--screenshots`, each page's screenshot masks the same sensitive elements
as the browser run: password, email, card (`autocomplete` `cc-*`) and
one-time-code fields and anything marked `data-ct-sensitive`, plus the CSS
selectors listed under `sensitive_selectors` in `.clickthrough/config.yaml` and
those given with `--sensitive-selector` (at most 50; `{`, `}`, `;`, `/*` and `<`
are refused, and a selector the browser cannot read stops the check before any
page loads). Masking paints over the element in the saved image; text outside
those elements, such as an address in a paragraph, is not masked. Review a
screenshot before sharing it.

## Results never make READY

The report is labelled `"label": "live check"` with
`"counts_as_journey_evidence": false`, and nothing reads it as a pass:

- it is written under `.clickthrough/live/`, never under `.clickthrough/runs/`,
  so it is not a receipt and the run history does not see it;
- the gate (`ct-check.py`) refuses a receipt under `.clickthrough/live/`, and a
  receipt that lists an artifact there, so naming one in `flows.yaml` cannot
  make READY;
- `ct.py run` and `ct.py record` refuse an artifact or observations under
  `.clickthrough/live/`, and write nothing;
- each live check screenshot carries a PNG text chunk
  (`clickthrough: live check`). A copy of it put in a run folder is refused as a
  capture by `ct.py record` and the gate. Re-encoding the image removes the
  chunk; it is a marker against mistakes, not a seal.

This is the same rule as the production target: a run with
`--target production` needs a target with `data: read-only` that a person
confirmed (`confirmed_by`) and a flow marked `read_only: true`, and even then a
pass against a deployed build counts only with `--accept-deployed-target`
([runner](runner.md)). A live check has a person's consent where the target has
`confirmed_by`, the `read-only` scope where the target has `data: read-only`,
and enforces read-only in the browser instead of trusting the flow; it is never
accepted toward READY.

## Your responsibilities

Clickthrough records consent; it cannot check it. By running
`clickthrough live consent` you state that the owner of the origin (or someone
who may decide for them) allows read-only automated checks of it by you until
the expiry you give. In particular:

- Check only sites you own or have written permission to test. Automated
  requests to a site without permission can break its terms of service or the
  law where you or the site are, even when they only read.
- Consent covers one origin. Sites on other origins that a page loads from
  (CDNs, analytics, payment or login providers) are not covered by it; the
  check never requests their links, but the browser loads what the page asks
  for, as for any visitor.
- Keep the expiry short and revoke consent when the permission ends.
- Results can hold personal data shown on public pages (names, addresses in
  page text, URLs). They stay in `.clickthrough/live/checks/`, outside Git; treat
  them as the site owner's data.
- The pacing and robots.txt rules lower the load; they do not make a check
  harmless for every site. Agree on a time and an interval with the site's
  operator for anything beyond a few pages.

The page records an attempt it refused through Playwright and, so that the record survives a page being left,
as a beacon to `https://clickthrough-live-check.invalid/blocked`, which the check answers itself (https, so that
an https page does not block it as mixed content). That address and the connection policy's report address are
never shown as console errors or failed requests.

## Limits of the read-only guard

- A beacon or keepalive write is recorded through the page as it is refused.
  One refused through another frame's functions while the page is being left
  can be stopped without a record (nothing is sent either way).
- The browser-wide layer stops writes; it does not pace or count the reads
  that get past request routing (a keepalive GET is sent without keepalive, so
  it is routed; others are rare).
- A dedicated worker's `fetch()` with `keepalive` is not refused in the worker
  (init scripts do not run in workers); its writes are aborted by request
  routing, or by the browser-wide layer, which fails the check.
- WebTransport (`new WebTransport('https://...')`, HTTP/3 over QUIC) is not
  stopped: the connection policy allows `https:`, Chromium cannot turn the
  feature off from the command line, and neither request routing nor the
  browser-wide layer sees a QUIC session, so data a page sends on one reaches
  the server unrecorded. Do not run a check against a site whose pages use
  WebTransport to change data.

## What it does not do

- It does not crawl: it loads the pages given with `--path` and checks the
  links on them, one level deep.
- It does not sign in, fill forms or follow journeys. Journeys are proved
  locally (or on a staging target) with `ct.py run`.
- It does not prove the site is healthy: it reports what it saw on the pages
  and links it checked, at that time.
- It is not tested here against a real site: its tests run against a local
  server started by the test.
