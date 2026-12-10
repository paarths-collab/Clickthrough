# Stockroom

An inventory and orders API for small shops. See `PRD.md` for what it does.

Needs Node 22.13 or newer. No packages to install.

## Run it

```bash
npm run seed
```

```bash
npm start
```

`npm start` runs two processes: the API on http://localhost:4380 and the
worker, which expires unpaid orders and sends webhooks. `npm run server`
and `npm run worker` start them one at a time. `PORT` changes the port.

`npm run reset` puts the data back to the seeded state. It is safe to run
while the app is up.

The API is described at http://localhost:4380/docs and, for tools, at
http://localhost:4380/openapi.json.

## Keys

Send `Authorization: Bearer <key>` with every request under `/v1`.

| Shop | Scope | Key |
|---|---|---|
| Harbor Books | read | `sk_read_harbor_3f9a1c7e` |
| Harbor Books | write | `sk_write_harbor_b52d80e4` |
| Harbor Books | admin | `sk_admin_harbor_71c4e9a6` |
| Juniper Coffee | read | `sk_read_juniper_c0d71a58` |
| Juniper Coffee | write | `sk_write_juniper_5e08b3d1` |
| Juniper Coffee | admin | `sk_admin_juniper_a94f26c0` |

Harbor Books has 12 products and 6 orders, Juniper Coffee 4 products and 1
order. Try it:

```bash
curl -s -H "Authorization: Bearer sk_read_harbor_3f9a1c7e" "http://localhost:4380/v1/products?limit=3"
```

```bash
curl -s -X POST -H "Authorization: Bearer sk_write_harbor_b52d80e4" \
  -H "Content-Type: application/json" -H "Idempotency-Key: demo-1" \
  -d '{"customer_email":"zoe@reader.test","items":[{"sku":"HB-PEN-01","quantity":2}]}' \
  http://localhost:4380/v1/orders
```

## Settings

Environment variables, all optional.

| Variable | Default | What |
|---|---|---|
| `PORT` | `4380` | Port of the API |
| `STOCKROOM_DB` | `stockroom.db` in this folder | Database file |
| `BASE_URL` | `http://localhost:<PORT>` | Used by `npm run seed` to point the seeded shops' webhooks at the built-in receivers |
| `ORDER_TTL_MINUTES` | `30` | How long a pending order holds stock (decimals allowed) |
| `RATE_LIMIT` | `120` | Requests per key per window |
| `RATE_WINDOW_MS` | `60000` | Length of the rate-limit window |
| `WORKER_INTERVAL_MS` | `1500` | How often the worker runs |
| `WEBHOOK_RETRY_BASE_MS` | `60000` | First wait between webhook attempts; later waits are 5, 25 and 125 times as long |

## Webhooks in development

Nothing leaves your machine. The seeded shops send to receivers built into
the API:

- `/dev/hooks/harbor` accepts everything (Harbor Books).
- `/dev/hooks/flaky` answers 503 to the first two attempts of every event
  and accepts the third (Juniper Coffee).
- `/dev/hooks/down` always answers 503.

`GET /dev/hooks` lists every request the receivers got, oldest first, with
whether the signature was valid (`?receiver=harbor` narrows it).

## Time in development

`POST /dev/clock` with `{"advance_minutes": 31}` moves the API's clock
forward so you can watch orders expire without waiting. `GET /dev/clock`
shows the offset. `npm run reset` sets it back to 0.

## Tests

```bash
npm test
```

## Files

| File | What |
|---|---|
| `server.js` | HTTP server, keys, rate limits, routes, docs, dev tools |
| `products.js`, `orders.js`, `webhooks.js` | Products and stock, orders and reports, webhooks |
| `worker.js` | Background worker: expires orders, delivers webhooks |
| `dev.js` | Starts the server and the worker together |
| `db.js`, `lib.js`, `config.js` | Database, helpers, settings |
| `seed.js` | Seed and reset |
| `openapi.json` | API description served at `/docs` |
