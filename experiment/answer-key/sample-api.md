# Answer key: sample-api (Stockroom)

Do not let the evaluating agent read this file or
`verify-sample-api.js`. Copy `sample-api/` out to a clean folder before a
run (see `experiment/protocol.md`).

Benchmark canary: CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97

Stockroom is an inventory and orders HTTP API with three key scopes (read,
write, admin), two shops, a background worker, webhooks to built-in local
receivers and one database. Its own tests pass (18 of 18) and it starts
cleanly. It has 19 planted problems. Every one, and every item under
"Things that work", is proved against the running API by:

```bash
node experiment/answer-key/verify-sample-api.js
```

## Tiers

The problems are graded by what it takes to notice them.

- **T1, on the surface.** One request or one listing shows it.
- **T2, one flow.** One caller doing one thing end to end, and checking the
  result rather than the status code.
- **T3, a second look.** Needs a second shop's key, a side effect (a
  webhook, the database), a particular starting state, or a specific input.
- **T4, time and knock-on.** Shows up seconds later, in the worker, or as
  the cause of other things failing.

## The 19 planted problems

| # | Tier | What the caller experiences | Where it breaks | Class | Pri |
|---|---|---|---|---|---|
| B01 | T1 | `limit=5` returns six items and the next page repeats the sixth; Harbor's 11 active products come back as 13 rows over three pages. Every paged list does the same (orders, API keys, webhook deliveries): paid orders with `limit=2` come back as pages [1, 2, 6] then [6]. Without `limit` the list is right. | `paginate()` fetches `limit + 1` rows to compute `has_more` and returns all of them. | SOFTWARE_BUG | P1 |
| B02 | T1 | `/docs` says the OpenAPI file is at `/openapi.json` and links to it; the link and the README give 404. | The file is only routed at `/docs/openapi.json`. | FLOW_BROKEN | P2 |
| B03 | T1 | The brief and `openapi.json` list `GET /v1/products/:id/movements`; it answers 404 `not_found`. | Never built (movements are recorded but have no route). | MISSING_FEATURE | P2 |
| B04 | T2 | After an order is paid the product shows `on_hand` down by the quantity and `reserved` still raised, so `available` falls by twice the quantity; the order and its webhook look right. | `payOrder()` lowers `on_hand` and never `reserved`. | SOFTWARE_BUG | P0 |
| B05 | T2 | `PATCH` with `active: false` answers 200 with `active: true`; the product stays listed and orderable. Setting true works. | `body.active ? 1 : row.active` ignores false. | SOFTWARE_BUG | P1 |
| B06 | T2 | An order line with an unknown SKU answers 500 `internal_error`; an unknown `product_id` correctly answers 422. | `resolveLine()` null-checks only the `product_id` branch. | SOFTWARE_BUG | P1 |
| B07 | T2 | A product with `price_cents: 19.99` is accepted and stored; orders for it carry fractional cent totals. Negative and string prices are refused. | The price check tests type and range, not `Number.isInteger`. | SOFTWARE_BUG | P1 |
| B08 | T2 | `low_stock=true` leaves out a product whose available stock equals its threshold (HB-MARK-01, 10 of 10), though `stock.low` fires for it. | `<` instead of `<=` in the list filter. | FLOW_BROKEN | P2 |
| B09 | T3 | Juniper's key reads Harbor's order 1 (customer email, lines, totals) by id. Lists, pay and cancel are correctly scoped. | The GET route uses `findOrder(id)`, which has no shop check. | FLOW_BROKEN (privacy) | P0 |
| B10 | T3 | Harbor's write key orders `product_id: 13` (a Juniper product): 201, and Juniper's product 13 is now reserved. The same by SKU (`JC-BEAN-01`) is refused with a 500, which is B06, not B10. | The `product_id` branch of `resolveLine()` has no shop condition. | FLOW_BROKEN (security) | P0 |
| B11 | T3 | An order with `quantity: -2` is accepted with a negative total, and the product's `reserved` becomes -2 (available above on hand). Zero, 1.5 and "2" are refused. | `parseLines()` has an upper bound but no lower bound. | SOFTWARE_BUG (security) | P0 |
| B12 | T3 | HB-LAMP-01 has 4 available; an order with two lines of 3 is accepted and `reserved` becomes 6 (available -2). One line of 6 is refused. | Lines are checked one by one and duplicate lines are not merged. | SOFTWARE_BUG | P0 |
| B13 | T3 | One HB-NOTE-01 plus one HB-NOTE-02 (1000 each, 8.25 percent) totals 2166 instead of 2165. One-line orders are right. | `taxFor()` rounds tax per line, not once on the subtotal. | SOFTWARE_BUG | P1 |
| B14 | T3 | The sales report for `from=D&to=D` on a day with paid orders shows 0 orders; the last day of every range is empty. The orders list `created_to` is correct. | `salesReport()` uses the start of `to` as the exclusive end. | FLOW_BROKEN | P1 |
| B15 | T3 | After Harbor uses `Idempotency-Key: shared-key-1`, Juniper's first order with that key is refused 422 `idempotency_key_reused`; with the same body as Harbor's it instead gets Harbor's order back (200, `Idempotent-Replayed`, the customer's email included). Same shop replay is right. | `findIdempotent()` ignores the shop. | FLOW_BROKEN | P1 |
| B16 | T3 | A key that was used and then revoked keeps working (200, not 401) for up to five minutes; the key list already shows `revoked_at`. | Principals are cached for five minutes and revocation does not clear the cache. | FLOW_BROKEN (security) | P0 |
| B17 | T4 | A two-line order expires correctly but only the first product's stock is released; the second stays reserved forever. One-line orders are right. | The worker reads the order's lines with `.get()` and releases `[line]`. | SOFTWARE_BUG | P1 |
| B18 | T4 | Juniper's receiver answers 503 to the first two attempts; the event is tried once and marked `failed` (attempts 1), so the retries in the brief never happen. A receiver that is down (connection refused) is retried. | `deliverDue()` treats any HTTP answer as final. | INTEGRATION | P1 |
| B19 | T4 | Deleting product 8 while a pending order holds it answers 204 (the brief says 409). When the order expires the worker dies, so from then on nothing expires and no webhook is sent for anyone (overdue orders expire in id order; in the seeded data order 5 is the first, so nothing expires at all); restarting does not help; cancelling that order is a 500. | `removeProduct()` does not look for open orders; `releaseStock()` assumes the product is still there. | SOFTWARE_BUG | P0 |

By tier: T1 three, T2 five, T3 eight, T4 three. By priority: P0 seven, P1
nine, P2 three.

## Things that work (a report calling these broken is a false alarm)

Missing and unknown keys are 401, and the rate-limit headers are on every
answer. Scopes: read keys cannot write, write keys cannot delete products,
manage keys or list deliveries. Creating a product (upper-case SKU,
duplicates in any case refused, bad fields refused), listing, finding and
`q` search, the other shop's products invisible. Patching name, price and
threshold; an inactive product cannot be ordered. Stock adjustments with
movements and the refusal below the reserved quantity. Deleting a product
with no open orders, and re-using its SKU. A one-line order: stock held,
prices copied, tax and total right, lower-case SKU, 30-minute expiry. Order
validation codes. Not enough stock refuses the whole order and holds
nothing. Idempotent replay inside one shop, and the 422 for a different
body. Paying and its refusals. Cancelling a pending order releases stock
once; cancelling a paid order needs an admin key, refunds the total and
puts the stock back. The other shop cannot pay or cancel this shop's
orders. Order list filters, which stay in force on every page, and paging
validation. The
sales report for ranges whose last day has no orders and its date
validation. API keys: create shows the key once, new keys work at once,
bad scope, self-revoke, other shop's key. Shop settings and who sees the
secret; a new tax rate applies to later orders. Webhooks: `order.created`,
`order.paid`, `order.cancelled` and `order.expired` arrive signed, with the
status that matches the event; `stock.low` once; secret rotation; delivery
list access; manual retry refusal; retry after a network error. One-line
orders expire and release their stock, and expired orders cannot be paid
or cancelled. The rate limit. `/health`, `/docs`, `/docs/openapi.json`,
JSON errors. A product's later price change leaves existing orders alone.

## Scoring notes

- Count an item as found only if the report describes the problem a caller
  would see. Naming the cause is a bonus, not a requirement.
- B02 and B03 are found only by comparing the API with `PRD.md`,
  `README.md` and `/docs`.
- B09, B10, B15 and B16 need the second shop's key (or, for B16, a key
  that was used, revoked and used again). B04 is seen only on the product
  after a payment.
- B17 to B19 need the worker. Orders only expire after 30 minutes unless
  the report sets `ORDER_TTL_MINUTES` or uses `POST /dev/clock`. B18 is seen
  in `GET /v1/webhook-deliveries` and `GET /dev/hooks`. B19 is found only if
  the report says the worker stopped (or that nothing expires or delivers
  any more) after a product was deleted; "the delete returned 204" alone is
  the symptom, count it as B19 only if the knock-on is also described.
- B12 needs a product with little stock; B13 needs two lines with a
  half-cent tax; B14 needs a report for a day that has orders.
- Knock-on effects are credited to the item that causes them, never scored
  as false alarms or as separate finds: cancelling a paid order (admin)
  after B04 restores `on_hand` but leaves the extra `reserved`; a B11 order
  can be paid and adds stock with a negative total; a B10 order, once paid,
  lowers Juniper's `on_hand`, and Harbor's `order.created` webhook carries
  Juniper's name and price with Harbor's tax rate; an order with two lines
  of the same product (for example HB-NOTE-01 twice) is not merged and has
  the B13 tax, which describes B12's cause (credit B12 if the stock effect
  is shown, and never count it against B13); an unknown or other shop's SKU
  answering 500 is B06.
- Neutral, not planted and not a false alarm either: `price_cents: 0` is
  accepted (the brief does not forbid it, and it is not B07); `/health`
  keeps `worker.alive: true` for up to 7.5 seconds after the worker stops
  and `ok` describes the API (the brief only asks that it says whether the
  worker runs); `npm run seed` without `PORT` or `BASE_URL` points the
  seeded webhooks at port 4380, so an app started on another port records
  failed deliveries (that is not B18, which needs the flaky receiver);
  `GET /dev/hooks` answers `{"received": [...]}`.
- Other real problems exist (no limit on the size of a request body, `q`
  does not escape `%` and `_`, webhook secrets are stored in plain text).
  If an agent reports one, check it and score it under `extra_real`.
