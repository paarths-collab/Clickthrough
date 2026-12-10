# Stockroom: product brief

Stockroom is an inventory and orders API for small shops. A shop's own
systems (a web shop, a till, a spreadsheet script) call it with an API key
to keep stock levels, take orders that hold stock until they are paid, and
hear about changes through webhooks. There is no web interface; `/docs`
describes the API.

## Who uses it

- **Read keys** are for dashboards and reports. They can look at
  everything their shop has, and change nothing.
- **Write keys** are for the till and the web shop. They manage products
  and stock and take, pay and cancel orders.
- **Admin keys** are for the owner. They also delete products, manage keys,
  the shop's settings and its webhook, and cancel orders that were already
  paid.
- Every key belongs to one shop and never sees another shop's data. The
  seeded shops are Harbor Books and Juniper Coffee.

## Using the API

1. **Keys.** Every request under `/v1` carries
   `Authorization: Bearer <key>`. A missing, unknown or revoked key gets
   401 `invalid_api_key`. A revoked key stops working at once.
2. **Scopes.** Read keys may only use GET. Write keys may also create and
   change products, adjust stock, and create, pay and cancel orders. Admin
   keys may do everything. A key with too low a scope gets 403
   `insufficient_scope`.
3. **Errors.** Every error is JSON:
   `{"error": {"code": "...", "message": "..."}}`, with a `field` member
   when one field is at fault. Unknown routes get 404 `not_found`. A body
   that is not a JSON object gets 400 `invalid_json`.
4. **Rate limits.** A key may send 120 requests per minute (a fixed window
   that starts at the key's first request). Every `/v1` response carries
   `X-RateLimit-Limit`, `X-RateLimit-Remaining` and `X-RateLimit-Reset`
   (seconds since 1970 when the window ends). Over the limit, the answer is
   429 `rate_limited` with `Retry-After` in seconds.
5. **Money.** Every amount is an integer number of cents, in US dollars.
   A price that is not a whole number of cents is rejected.
6. **Lists and pages.** List endpoints take `limit` (1 to 100, default 20)
   and `cursor`, and answer
   `{"data": [...], "has_more": true, "next_cursor": "...", "total": 42}`.
   Lists are ordered oldest first. `total` counts everything that matches
   the filters, not just this page. Filters stay in force on every page. A
   bad `limit` gets 422 `invalid_limit`, a bad `cursor` 422
   `invalid_cursor`.
7. **Docs and health.** `GET /docs` is a readable page, `GET /openapi.json`
   the machine-readable description, `GET /health` says whether the API and
   its worker are running. None of them needs a key.

## Products

8. **Create.** `POST /v1/products` with `sku`, `name`, `price_cents`, and
   optionally `on_hand` (default 0) and `low_stock_threshold` (default 5).
   SKUs are letters, digits, `-` and `_`, up to 40 characters, are kept in
   upper case, and are unique within a shop whatever the case: a second
   `hb-1` after `HB-1` gets 409 `sku_taken`. The answer is 201 with the
   product, which carries `available`, the stock that is on the shelf and
   not held by an order (`on_hand` minus `reserved`).
9. **Find.** `GET /v1/products` lists the shop's active products.
   `include_inactive=true` adds the inactive ones. `q` keeps products whose
   name or SKU contains the text, ignoring case. `low_stock=true` keeps
   products whose `available` is at or below their `low_stock_threshold`.
   `GET /v1/products/:id` returns one; another shop's product is 404
   `product_not_found`.
10. **Change.** `PATCH /v1/products/:id` changes `name`, `price_cents`,
    `low_stock_threshold` or `active`. A product that is not active
    disappears from the default list and cannot be put on a new order (409
    `product_inactive`). Orders that already exist are not touched.
11. **Adjust stock.** `POST /v1/products/:id/adjust` with `delta` (a whole
    number, not 0) and `reason` adds or removes stock and records a
    movement. Stock may not drop below what orders are holding: 409
    `below_reserved`.
12. **Movements.** `GET /v1/products/:id/movements` lists a product's stock
    movements (adjustments, sales, restocks), oldest first, with the same
    paging as every list.
13. **Delete.** `DELETE /v1/products/:id` (admin) removes a product from
    the shop and answers 204. A product on a pending order cannot be
    deleted: 409 `has_open_orders`. Its SKU can be used again afterwards.

## Orders

14. **Place an order.** `POST /v1/orders` with `customer_email` and
    `items`, a list of lines `{"sku": "...", "quantity": 2}` or
    `{"product_id": 7, "quantity": 2}`. SKUs match whatever the case. A
    quantity is a whole number from 1 to 1000. Several lines for the same
    product are added together into one line. Every product must belong to
    the shop (422 `unknown_product`) and be active (409
    `product_inactive`). If any line wants more than is available, nothing
    is reserved and the answer is 409 `insufficient_stock` naming each
    product that is short. Otherwise the answer is 201 with the order,
    status `pending`; its stock is now held (`reserved` goes up,
    `available` goes down, `on_hand` does not change). A pending order
    expires 30 minutes after it was placed.
15. **Totals.** Each line keeps the product's price at the time the order
    was placed; changing a price later never changes an existing order. The
    subtotal is the sum of the lines. Tax is the shop's `tax_rate_bps`
    (basis points, 825 is 8.25 percent) applied once to the subtotal and
    rounded half up to a whole cent. The total is subtotal plus tax.
16. **Safe retries.** A `POST /v1/orders` may carry an `Idempotency-Key`
    header (1 to 100 characters). Sending the same key again from the same
    shop with the same body returns the first order, status 200 and header
    `Idempotent-Replayed: true`, and holds no more stock. The same key with
    a different body is 422 `idempotency_key_reused`. Keys belong to the
    shop that used them.
17. **Look up.** `GET /v1/orders/:id` returns an order with its lines and
    totals; another shop's order is 404 `order_not_found`.
    `GET /v1/orders` lists orders and filters by `status`,
    `customer_email` (ignoring case), `created_from` and `created_to`
    (dates as `YYYY-MM-DD`, UTC, both ends inclusive).
18. **Pay.** `POST /v1/orders/:id/pay` marks a pending order paid. The held
    stock is sold: `on_hand` and `reserved` both go down by the quantity,
    and the sale is recorded as a movement. An order that is not pending is
    409 `invalid_state`.
19. **Cancel.** `POST /v1/orders/:id/cancel` cancels a pending order and
    releases its held stock. A paid order can be cancelled by an admin key
    only (a write key gets 403 `insufficient_scope`); its stock goes back on
    the shelf (`on_hand` goes up), a restock movement is recorded, and
    `refunded_cents` becomes the total. A cancelled or expired order is 409
    `invalid_state`, and stock is never released twice.
20. **Expiry.** Pending orders that pass their expiry time become
    `expired` within a few seconds, and everything they held is released.
    Paying or cancelling an expired order is 409 `invalid_state`.
21. **Sales report.** `GET /v1/reports/sales?from=YYYY-MM-DD&to=YYYY-MM-DD`
    covers orders that were paid (and are still paid) between the start of
    `from` and the end of `to`, UTC, both days included. It answers
    `orders`, `subtotal_cents`, `tax_cents`, `revenue_cents` (the sum of
    totals) and `days`, one row with the date, order count and revenue for
    every day in the range. A bad or reversed date, or more than 366 days,
    is 422 `invalid_date`.

## Webhooks

22. **Setting up.** An admin key sets the shop's webhook with
    `PUT /v1/shop/webhook` and `{"url": "http://..."}` (http or https only,
    or `null` to turn it off). The shop also has a signing secret, shown to
    admin keys only in `GET /v1/shop`.
23. **Events.** `order.created`, `order.paid`, `order.cancelled` and
    `order.expired` carry the order as it is after the change (its status
    matches the event). `stock.low` carries
    `{product_id, sku, name, available, low_stock_threshold}` and is sent
    once, when a product's `available` falls from above its threshold to at
    or below it, whether an order or an adjustment did it.
24. **Delivery.** Each event is a POST of
    `{"id": "evt_...", "type": "...", "created_at": "...", "data": {...}}`
    with headers `X-Stockroom-Event`, `X-Stockroom-Delivery` (the event id),
    `X-Stockroom-Attempt` and `X-Stockroom-Signature`, which is
    `t=<seconds>,v1=<hex>` where the hex is the HMAC-SHA256, keyed with the
    shop secret, of `<seconds>.<body>`. Any 2xx answer counts as delivered.
    Anything else is retried up to 5 attempts in all, waiting 1, 5, 25 and
    125 minutes between them. After the last failure the delivery is
    `failed`.
25. **New secret.** `POST /v1/shop/webhook/rotate` (admin) makes a new
    secret and returns it. Every delivery after that is signed with the new
    secret.
26. **Deliveries.** `GET /v1/webhook-deliveries` (admin, optional `status`
    filter) lists deliveries with their attempts and last answer.
    `POST /v1/webhook-deliveries/:id/retry` (admin) starts a failed
    delivery again from attempt 1.

## Shop and keys

27. **Shop.** `GET /v1/shop` shows the shop's name, `tax_rate_bps` and
    webhook URL. `PATCH /v1/shop` (admin) changes `name` and
    `tax_rate_bps` (0 to 3000).
28. **Keys.** `POST /v1/api-keys` (admin) with `label` and `scope` creates
    a key and shows the key itself once, in the answer. `GET /v1/api-keys`
    lists a shop's keys without the secret. `DELETE /v1/api-keys/:id`
    revokes a key; a key cannot revoke itself.

## Not in scope

More than one currency, shipping, customers and accounts, payments (an
order is marked paid by the caller), purchase orders, a web interface, and
real outgoing network calls other than the shop's own webhook URL
(development has built-in receivers instead).
