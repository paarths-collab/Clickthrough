# The API seen in captured traffic

Status: v2.1, unreleased. Not part of the 2.0 line.

The static scan (`ct-inventory.py`) reads the code; it misses what it cannot
read (routes registered at run time, mounted apps, frameworks it does not know)
and lists routes nobody calls. Captured traffic shows the other side: the
requests the product actually served while a run used it. Clickthrough reads
HAR 1.2 files, builds the list of endpoints they show, puts it into the
inventory as observed entry points next to the static scan, and reports the
differences both ways.

Nothing is fetched. HAR files are only read; no request is replayed.

## Where the traffic comes from

- **Runs.** Every `.har` file under `.clickthrough/runs/` is read, always.
  `ct.py check` and `ct.py run` create the run folders there and take a `.har`
  file as a trace capture; neither records HAR itself, so the HAR comes from the
  browser tool or proxy the run used. Links are not followed: a linked folder is
  skipped and a linked file is reported as unreadable.
- **Imported files.** `--har FILE` (repeatable; a folder stands for the `.har`
  files in it and below) adds a HAR exported from browser developer tools, a
  proxy or another recorder. A file inside the project is named by its
  project-relative path; a file outside it by its file name only, never its
  folder.

## What an endpoint is

One endpoint per method and normalised path:

- The query string and fragment are dropped, repeated slashes count as one, and a
  trailing slash is dropped (`/` stays `/`).
- A path segment that names one record becomes `{param}` (`{param2}`, ... when a
  path has several): a number (`42`, `-3.5`), a UUID (with or without dashes),
  12 or more hexadecimal characters with a digit (Mongo ObjectId, hashes), an
  opaque id of 20 or more letters, digits, `_`, `-`, `~` or `=` with both a
  letter and a digit (ULID, nanoid, base64url), a prefixed id such as
  `cus_9s6XKzkNRiz8i3`, an ISO date or timestamp (`2026-01-31`,
  `2026-01-31T10:00:00+02:00`), or an e-mail address. So `/orders/42` and
  `/orders/7` are one endpoint, `GET /orders/{param}`; `/api/v2/health` and
  `/blog/hello-world` stay as they are. A short id made of letters only (`/u/ann`)
  is not recognised: it stays literal. Other segments are percent-decoded for
  reading, except an encoded `/`, `{` or `}` (`%2F`, `%7B`, `%7D`), which stays
  encoded so it cannot split the segment or read as a path parameter.
- A document request (`_resourceType` `document`, or, in a HAR without resource
  types, a GET answered with `text/html`) is a **page**; anything else is a
  **route** (`METHOD /path`; a WebSocket is `WS /path`).
- For each endpoint the statuses seen, the number of requests, how many got no
  response, the hosts and the **names** of the query parameters are kept.
  Query values, bodies, headers and cookies are not.

Left out, and counted under `skipped`: static files (scripts, styles, images,
fonts, media, source maps, manifests, and requests whose resource type says so),
CORS preflights (`OPTIONS` with `Access-Control-Request-Method`), URLs that are
not HTTP or WebSocket (`data:`, `blob:`, extensions), and entries that cannot be
read.

**Whose hosts.** By default the product is the hosts that served a page, and
any other port of the same machine (an API on `localhost:8000` next to pages
on `localhost:3000`); with no page at all (API-only runs), the hosts of this
machine (`localhost`, `*.localhost`, `127.x`, `0.0.0.0`, `::1`); with neither,
every host, and the output warns that third-party calls may be listed.
Requests to other hosts (analytics, CDNs, third-party APIs) are not endpoints;
they are counted per host under `other_hosts`. Give `--host NAME[:PORT]`
(repeatable) to say which hosts are the product's.

## In the inventory

`ct-inventory.py` adds one item per endpoint, with `source: observed`,
`where: observed traffic`, and the `statuses` and `count` seen:

```bash
python3 .clickthrough/bin/ct-inventory.py --json --out .clickthrough/inventory.json
python3 .clickthrough/bin/ct-inventory.py --har exported.har --json --out .clickthrough/inventory.json
```

When there is any traffic, `--json` also has a `traffic` section: the files read
(name, `run` or `imported`, entry count, SHA-256), the number of endpoints,
`skipped`, `other_hosts`, the host choice (`host_rule`: `given`, `pages`,
`loopback` or `all`, and `product_hosts`), and `differences`:

- `seen_not_scanned`: endpoints seen at runtime that no scanned page or route
  matches, such as a route registered at run time or a framework the scanner
  does not read;
- `scanned_not_seen`: scanned pages and HTTP routes (also those from
  `--runtime`) that no request exercised: dead code, or a part of the product
  no run reached;
- `matched`: the number of endpoints a scanned item matches;
- `not_compared`: scanned page and route items that traffic cannot show as
  such, by kind (GraphQL fields, tRPC procedures, server actions, socket events,
  React Navigation screens). A GraphQL API shows up in traffic as
  `POST /graphql`, so it is in `seen_not_scanned`.

A scanned route matches an endpoint when the methods agree (`ANY` matches every
method, `GET` also `HEAD`) and the path does segment by segment. The scanner's
parameter forms each match one segment: `:id`, `{id}`, `{id:int}`, `<int:id>`,
`[id]`, a regular-expression group; `:id?` matches one or none; `*rest`,
`[...slug]`, `[[...slug]]` and `<unresolved prefix>` match any number. An
observed `{param}` also matches a literal segment of the scanned route. The
Markdown output lists both directions under "Seen at runtime, not found by the
scanner" and "Found by the scanner, never exercised".

Observed items are entry points like scanned ones: `ct-check.py` asks for a
surface that covers each of them (a `covers` pattern on its path), and they
are part of `items_sha256`. An endpoint seen both by the scanner and in the
traffic is listed twice, once per source (`GET /orders/:id` from the code,
`GET /orders/{param}` observed), so a surface needs a pattern for each form.

A HAR file under `.clickthrough/runs/` that cannot be read (not JSON, not
UTF-8, no `log.entries` list, over 256 MiB, a link) is a scan limit
(`observed traffic file cannot be read: ...`), never skipped quietly.

## The inventory review goes stale on new traffic

The recorded inventory review (`ct-approve.py inventory`) pins the entry points
the reviewer saw (`items_sha256`). New traffic stales it the way a code change
does:

1. After a run whose traffic shows an endpoint (or an unreadable HAR file) that
   `.clickthrough/inventory.json` does not list, the inventory is out of date:
   `ct-check.py` reports `inventory is stale: traffic captured since it was
   generated shows N entry point(s) it does not list (...)`, `ct-approve.py
   list` says `cannot tell: .clickthrough/inventory.json is out of date`, and
   `ct-approve.py inventory` refuses to record a review.
2. Regenerated, the inventory lists the new endpoint, its `items_sha256`
   changes, and the recorded review is `NOT CURRENT` (the gate: `inventory review
   is stale`) until a person reconciles it again.

More runs of endpoints the inventory already lists change nothing. Traffic that
goes away (a run folder pruned) does not make the inventory out of date; the
next regeneration drops those observed items and the review asks to be redone.
Imported files are not read again by these checks: they count when the
inventory is generated with `--har`. The checks make the host choice the
inventory was generated with, as recorded in its `traffic` section: the
`--host` values when it was given, otherwise the default rule above applied to
the runs' traffic, minus every host generation put under `other_hosts` (so
hosts picked from the pages of an imported HAR stay the product's, and the
analytics host it left out stays out). A host never seen before follows the
default rule.

## The API list and OpenAPI export

```bash
python3 .clickthrough/bin/ct-api.py                       # Markdown table: method, path, statuses, requests, query names
python3 .clickthrough/bin/ct-api.py --json
python3 .clickthrough/bin/ct-api.py --har exported.har --no-runs
python3 .clickthrough/bin/ct-api.py --openapi observed-api.json
```

(`clickthrough api ...` with the package.) It reads the same traffic as the
inventory and exits 1 when a HAR file cannot be read. `--openapi FILE` writes
the observed HTTP routes (not pages or WebSockets) as an OpenAPI 3.1 JSON
document: one path per normalised path, one operation per method, each
`{param}` as a required string path parameter, the query parameter names as
optional string parameters, one response per status seen (`default` when none
was recorded), and `x-observed` with the request counts. It describes only what
the runs exercised, with no schemas for bodies: a starting point to compare with
the product's own API description, not a contract.

## Limits

- Coverage of the traffic is coverage of the runs: an endpoint no run called is
  not observed. `scanned_not_seen` is where that shows.
- Normalisation is by shape. An id made only of letters, or a short word-like
  token, stays literal (`/u/ann` and `/u/bob` are two endpoints); a literal
  segment that looks like an id (`/v2024`) does not, but `/2024` does.
- The HAR's own content is trusted as written. A HAR edited by hand can add or
  hide endpoints, like an edited `--runtime` export.
