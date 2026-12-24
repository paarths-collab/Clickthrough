# Service double contracts and failure scenarios

The email presets reject missing required fields. They are minimal local
contracts, not full vendor validators. Check real SDK/provider behavior against
a sandbox before claiming integration readiness.

Explicit configured routes override presets, so a test can induce failure on a
normally successful preset route:

```yaml
redact_keys: [email, customer_name]
redact_patterns: ['synthetic-private-[A-Za-z0-9]+']
routes:
  - method: POST
    path: /emails
    required: [from, to, subject]
    responses:
      - status: 429
        headers: {Retry-After: '1'}
        json: {error: rate_limited}
      - status: 200
        delay_ms: 100
        json: {id: mail_1}
  - method: POST
    path: /hooks/*
    responses:
      - disconnect: true
      - status: 200
        json: {ok: true}
```

A sequence advances atomically per matching route; its last response repeats.
`examples/bad-day/` starts a double with such a route (one 429 with `Retry-After`,
then 200) and its browser flows check that the product stores one record and makes
exactly one successful call, and that a double submit sends one email.
`DELETE /_uf/requests` resets requests, inbox and sequence counters. Delays are
bounded to 60 seconds. Required fields are checked for presence. The product's
retry/backoff, idempotency and visible error handling are what the test asserts.
Custom email routes return scripted answers; they do not deliver to the preset
inbox. Inspect recorded requests to check their recipients and contents.

Recorded requests redact common credential fields recursively, query tokens,
known credential patterns and configured private fields/patterns. The in-memory
inbox retains original test message links so tests can follow them. Use synthetic
data, bind to loopback, and keep recordings private. Export only reviewed,
sanitized derivatives with `ct.py export`, which leaves raw text out unless you
pass `--include-raw`.

## Who can reach the control endpoints

The `/_uf/` endpoints (`requests`, `inbox`, `health`) hold captured reset links
and request bodies, so they never send cross-origin (CORS) headers, and a
request that carries an `Origin` header is refused with 403. A web page open in
the same browser cannot read or clear them. Test code and `curl` send no
`Origin` header and work as before. The endpoints also answer only a `Host`
header that names this machine (`localhost`, a `127.x.x.x` address or `[::1]`,
any port); any other host name gets 403, so a page on a name that resolves to
this machine (DNS rebinding) cannot reach them either. Call the double as
`http://127.0.0.1:<port>` or `http://localhost:<port>` from tests. Configured
stub routes still answer CORS and any host name, because the product under
test may call them from a page or a container.

The double listens on `127.0.0.1` by default. `--host` with any other address
prints a warning to stderr: anyone who can reach that address can read and clear
what the double captured. The `--record` file is created with mode `0600`
(an existing file is tightened to `0600`) because it holds request bodies.

## Parallel flows share one inbox

There is one inbox and one request log for the whole double. Give each flow its
own recipient address (for example `reset-<flow>@inbox.test`) and read it with
`GET /_uf/inbox?to=<address>`. `to=` compares addresses and ignores case and
display names, so mail sent to `Reset <reset-a@inbox.test>` is found by
`?to=reset-a@inbox.test`. To clean up after a flow, scope the delete:

- `DELETE /_uf/requests?to=<address>` removes that recipient's messages and the
  recorded requests that contain exactly that address (`to=a@b.test` does not
  touch `aa@b.test`). A field redacted by `redact_keys` no longer contains the
  address and cannot be matched.
- `DELETE /_uf/requests?path=<glob>` removes the recorded requests whose path
  matches; the inbox is left alone.
- `DELETE /_uf/requests?to=<address>&path=<glob>` removes the recorded requests
  that match both, and that recipient's messages that came from a request on a
  matching path (each inbox message records its request `path`).
- An empty `to=` or `path=` is refused with 400 and clears nothing.

Scoped deletes leave other flows' data and the sequence counters alone. An
unscoped `DELETE /_uf/requests` clears everything, including every flow's mail
and counters, so never use it while flows run in parallel.
