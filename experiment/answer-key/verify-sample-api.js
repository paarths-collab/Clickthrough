#!/usr/bin/env node
// Proves the answer key for sample-api (Stockroom) against the real running
// API: every planted problem must show up, and every "works" item must work.
// Drives the HTTP API with the seeded keys, the worker (through the
// development clock), the built-in webhook receivers and the database
// (read-only).
//
//   node experiment/answer-key/verify-sample-api.js [app-dir]
//
// No packages needed (Node 22.13+). Keep this file away from any agent
// being evaluated.
const { spawn, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');

const APP = path.resolve(process.argv[2] || path.join(__dirname, '..', '..', 'sample-api'));
const PORT = process.env.VERIFY_PORT || '4313';
const BASE = `http://localhost:${PORT}`;
const NODE = [process.execPath, '--disable-warning=ExperimentalWarning'];
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'stockroom-verify-'));
const DB = path.join(tmp, 'verify.db');
const APP_SETTINGS = /^(PORT|STOCKROOM_DB|BASE_URL|ORDER_TTL_MINUTES|RATE_.*|WORKER_INTERVAL_MS|WEBHOOK_.*|TEST_PORT)$/;
const env = {
  ...Object.fromEntries(Object.entries(process.env).filter(([k]) => !APP_SETTINGS.test(k))),
  PORT, STOCKROOM_DB: DB, BASE_URL: BASE, WORKER_INTERVAL_MS: '300', WEBHOOK_RETRY_BASE_MS: '150',
  RATE_LIMIT: '60', RATE_WINDOW_MS: '60000',
};
const R = 'sk_read_harbor_3f9a1c7e';
const W = 'sk_write_harbor_b52d80e4';
const A = 'sk_admin_harbor_71c4e9a6';
const JR = 'sk_read_juniper_c0d71a58';
const JW = 'sk_write_juniper_5e08b3d1';
const JA = 'sk_admin_juniper_a94f26c0';
const DAY = 24 * 60 * 60 * 1000;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
let appLog = '';
let app;

function reset() {
  const out = spawnSync(NODE[0], [NODE[1], path.join(APP, 'seed.js')], { env });
  if (out.status !== 0) throw new Error(`seed failed: ${out.stderr}`);
}

function db(sql, ...args) {
  const handle = new DatabaseSync(DB, { readOnly: true });
  try { return handle.prepare(sql).all(...args); } finally { handle.close(); }
}
const one = (sql, ...args) => db(sql, ...args)[0];
const product = (id) => one('SELECT * FROM products WHERE id = ?', id);
const harborOrders = () => one('SELECT COUNT(*) AS n FROM orders WHERE shop_id = 1').n;

async function call(method, url, { key, body, headers, raw } = {}) {
  const res = await fetch(BASE + url, {
    method,
    headers: {
      ...(body !== undefined || raw !== undefined ? { 'Content-Type': 'application/json' } : {}),
      ...(key ? { Authorization: `Bearer ${key}` } : {}),
      ...headers,
    },
    body: raw !== undefined ? raw : (body !== undefined ? JSON.stringify(body) : undefined),
  });
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch { data = text; }
  return { status: res.status, headers: Object.fromEntries(res.headers), data, code: data && data.error ? data.error.code : null };
}
const order = (key, items, extra = {}) => call('POST', '/v1/orders',
  { key, body: { customer_email: 'verify@reader.test', items }, ...extra });
const hooks = async (receiver) => (await call('GET', `/dev/hooks?receiver=${receiver}`)).data.received;
const advance = (minutes) => call('POST', '/dev/clock', { body: { advance_minutes: minutes } });
const day = (n) => new Date(Date.now() - n * DAY).toISOString().slice(0, 10);
const ids = (list) => list.data.data.map((row) => row.id);
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

async function waitFor(fn, ms = 4000, step = 100) {
  const end = Date.now() + ms;
  for (;;) {
    const value = await fn();
    if (value) return value;
    if (Date.now() >= end) return null;
    await sleep(step);
  }
}
const hookFor = (receiver, type, orderId) => waitFor(async () => (await hooks(receiver))
  .find((h) => h.type === type && h.body && h.body.data && h.body.data.id === orderId));

// Each check returns [holds, what was seen]. For B checks "holds" means the
// planted problem is present; for D checks it means the feature works.
const checks = [];
const check = (id, title, fn) => checks.push({ id, title, fn });

// ---- planted problems -------------------------------------------------------------
check('B01', 'Paged lists return one row too many and repeat it on the next page', async () => {
  const first = await call('GET', '/v1/products?limit=5', { key: R });
  const walked = [];
  let page = first;
  for (let i = 0; i < 10; i += 1) {
    walked.push(...ids(page));
    if (!page.data.has_more) break;
    page = await call('GET', `/v1/products?limit=5&cursor=${page.data.next_cursor}`, { key: R });
  }
  const count = (id) => walked.filter((x) => x === id).length;
  const orderPage = await call('GET', '/v1/orders?status=paid&limit=2', { key: R });
  const orderNext = await call('GET', `/v1/orders?status=paid&limit=2&cursor=${orderPage.data.next_cursor}`, { key: R });
  const orderWalk = [...ids(orderPage), ...ids(orderNext)];
  return [first.data.data.length === 6 && walked.length === 13 && count(6) === 2 && count(11) === 2
    && orderPage.data.data.length === 3 && same(orderWalk, [1, 2, 6, 6]),
  `first page ${first.data.data.length} rows; walk ${JSON.stringify(walked)}; paid orders limit=2: ${JSON.stringify(orderWalk)}`];
});

check('B02', '/docs links to /openapi.json, which is 404', async () => {
  const docs = await call('GET', '/docs');
  const top = await call('GET', '/openapi.json');
  const nested = await call('GET', '/docs/openapi.json');
  return [docs.data.includes('href="/openapi.json"') && top.status === 404 && nested.status === 200,
    `docs links /openapi.json: ${docs.data.includes('href="/openapi.json"')}; /openapi.json ${top.status} ${top.code}; /docs/openapi.json ${nested.status}`];
});

check('B03', 'The movements endpoint in the brief does not exist', async () => {
  const res = await call('GET', '/v1/products/1/movements', { key: R });
  const moves = one('SELECT COUNT(*) AS n FROM stock_moves WHERE product_id = 1').n;
  return [res.status === 404 && res.code === 'not_found' && moves >= 1, `${res.status} ${res.code}; moves in the database: ${moves}`];
});

check('B04', 'Paying an order leaves its stock reserved', async () => {
  const pay = await call('POST', '/v1/orders/5/pay', { key: W });
  const bag = (await call('GET', '/v1/products/8', { key: R })).data;
  return [pay.status === 200 && pay.data.status === 'paid' && bag.on_hand === 7 && bag.reserved === 2 && bag.available === 5,
    `pay ${pay.status} ${pay.data.status}; product 8 on_hand ${bag.on_hand}, reserved ${bag.reserved}, available ${bag.available}`];
});

check('B05', 'Deactivating a product is ignored', async () => {
  const res = await call('PATCH', '/v1/products/6', { key: W, body: { active: false } });
  const listed = ids(await call('GET', '/v1/products?q=HB-PEN-01', { key: R })).includes(6);
  const control = await call('PATCH', '/v1/products/12', { key: W, body: { active: true } });
  return [res.status === 200 && res.data.active === true && listed && control.data.active === true,
    `PATCH active:false -> ${res.status} active ${res.data.active}; still listed ${listed}; control active:true -> ${control.data.active}`];
});

check('B06', 'An unknown SKU on an order is a server error', async () => {
  const sku = await call('POST', '/v1/orders', { key: W, body: { customer_email: 'b6@reader.test', items: [{ sku: 'NOPE-1', quantity: 1 }] } });
  const id = await call('POST', '/v1/orders', { key: W, body: { customer_email: 'b6@reader.test', items: [{ product_id: 9999, quantity: 1 }] } });
  return [sku.status === 500 && sku.code === 'internal_error' && id.status === 422 && id.code === 'unknown_product',
    `sku NOPE-1: ${sku.status} ${sku.code}; product_id 9999: ${id.status} ${id.code}`];
});

check('B07', 'A fractional price is accepted', async () => {
  const res = await call('POST', '/v1/products', { key: W, body: { sku: 'FRAC-1', name: 'Fractional', price_cents: 19.99 } });
  const stored = one("SELECT price_cents FROM products WHERE sku = 'FRAC-1'");
  const negative = await call('POST', '/v1/products', { key: W, body: { sku: 'FRAC-2', name: 'Fractional', price_cents: -5 } });
  const text = await call('POST', '/v1/products', { key: W, body: { sku: 'FRAC-3', name: 'Fractional', price_cents: '1500' } });
  return [res.status === 201 && res.data.price_cents === 19.99 && stored && stored.price_cents === 19.99
    && negative.status === 422 && text.status === 422,
  `19.99 -> ${res.status} price ${res.data.price_cents}, stored ${stored && stored.price_cents}; -5 -> ${negative.status}; "1500" -> ${text.status}`];
});

check('B08', 'The low-stock list leaves out a product exactly at its threshold', async () => {
  const got = ids(await call('GET', '/v1/products?low_stock=true', { key: R })).sort((a, b) => a - b);
  return [same(got, [7, 9, 11]), `low_stock ids ${JSON.stringify(got)} (product 10 is at 10 of 10)`];
});

check('B09', "Another shop's key reads an order by id", async () => {
  const res = await call('GET', '/v1/orders/1', { key: JR });
  const list = ids(await call('GET', '/v1/orders', { key: JR }));
  const pay = await call('POST', '/v1/orders/1/pay', { key: JW });
  return [res.status === 200 && res.data.customer_email === 'ada@reader.test' && same(list, [7]) && pay.status === 404,
    `Juniper GET /v1/orders/1: ${res.status} ${res.data.customer_email}; Juniper list ${JSON.stringify(list)}; Juniper pay ${pay.status}`];
});

check('B10', "An order by product_id can take another shop's product", async () => {
  const res = await call('POST', '/v1/orders', { key: W, body: { customer_email: 'b10@reader.test', items: [{ product_id: 13, quantity: 2 }] } });
  const reserved = product(13).reserved;
  // The SKU form is refused: 500 while B06 is present (any unknown SKU), 422 once it is fixed.
  const bySku = await call('POST', '/v1/orders', { key: W, body: { customer_email: 'b10@reader.test', items: [{ sku: 'JC-BEAN-01', quantity: 2 }] } });
  return [res.status === 201 && res.data.items[0].sku === 'JC-BEAN-01' && reserved === 2 && bySku.status >= 400 && product(13).reserved === 2,
    `product_id 13: ${res.status} ${res.data.items && res.data.items[0].sku}; Juniper product 13 reserved ${reserved}; by sku: ${bySku.status} ${bySku.code}, reserved still ${product(13).reserved}`];
});

check('B11', 'A negative quantity is accepted', async () => {
  const res = await order(W, [{ sku: 'HB-NOTE-01', quantity: -2 }]);
  const reserved = product(4).reserved;
  const controls = [];
  for (const quantity of [0, 1.5, '2']) controls.push((await order(W, [{ sku: 'HB-NOTE-01', quantity }])).code);
  return [res.status === 201 && res.data.total_cents < 0 && reserved === -2 && controls.every((c) => c === 'invalid_quantity'),
    `quantity -2: ${res.status} total ${res.data.total_cents}; product 4 reserved ${reserved}; 0, 1.5, "2": ${controls}`];
});

check('B12', 'Two lines for the same product oversell it', async () => {
  const res = await order(W, [{ sku: 'HB-LAMP-01', quantity: 3 }, { sku: 'HB-LAMP-01', quantity: 3 }]);
  const lamp = product(9);
  const control = await order(W, [{ sku: 'HB-LAMP-01', quantity: 6 }]);
  return [res.status === 201 && lamp.reserved === 6 && lamp.on_hand === 4 && control.status === 409,
    `two lines of 3: ${res.status}; product 9 reserved ${lamp.reserved} on ${lamp.on_hand}; one line of 6: ${control.status}`];
});

check('B13', 'Tax is rounded per line, not on the subtotal', async () => {
  const pair = await order(W, [{ sku: 'HB-NOTE-01', quantity: 1 }, { sku: 'HB-NOTE-02', quantity: 1 }]);
  const single = await order(W, [{ sku: 'HB-NOTE-01', quantity: 2 }]);
  const novels = await order(W, [{ sku: 'HB-NOVEL-01', quantity: 1 }, { sku: 'HB-NOVEL-02', quantity: 1 }]);
  return [pair.data.tax_cents === 166 && pair.data.total_cents === 2166 && single.data.tax_cents === 165 && novels.data.tax_cents === 206,
    `notebook pair tax ${pair.data.tax_cents} total ${pair.data.total_cents}; one line of 2 tax ${single.data.tax_cents}; novel pair tax ${novels.data.tax_cents}`];
});

check('B14', 'The sales report leaves out its last day', async () => {
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  await call('POST', `/v1/orders/${created.data.id}/pay`, { key: W });
  const today = await call('GET', `/v1/reports/sales?from=${day(0)}&to=${day(0)}`, { key: R });
  const start = Date.parse(`${day(0)}T00:00:00Z`);
  const paidToday = one("SELECT COUNT(*) AS n FROM orders WHERE shop_id = 1 AND status = 'paid' AND paid_at >= ?", start).n;
  const toTomorrow = await call('GET', `/v1/reports/sales?from=${day(0)}&to=${day(-1)}`, { key: R });
  const listed = ids(await call('GET', `/v1/orders?created_from=${day(0)}&created_to=${day(0)}`, { key: R })).includes(created.data.id);
  return [today.data.orders === 0 && paidToday === 1 && toTomorrow.data.orders === 1 && listed,
    `report ${day(0)}..${day(0)}: ${today.data.orders} orders (database: ${paidToday} paid today); to tomorrow: ${toTomorrow.data.orders}; order list has it: ${listed}`];
});

check('B15', "One shop's idempotency key blocks another shop", async () => {
  const harbor = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }], { headers: { 'Idempotency-Key': 'shared-key-1' } });
  const juniper = await order(JW, [{ sku: 'JC-FILTER-01', quantity: 1 }], { headers: { 'Idempotency-Key': 'shared-key-1' } });
  const control = await order(JW, [{ sku: 'JC-FILTER-01', quantity: 1 }], { headers: { 'Idempotency-Key': 'other-key' } });
  const leaked = await order(JW, [{ sku: 'HB-PEN-01', quantity: 1 }], { headers: { 'Idempotency-Key': 'shared-key-1' } });
  return [harbor.status === 201 && juniper.status === 422 && juniper.code === 'idempotency_key_reused' && control.status === 201
    && leaked.status === 200 && leaked.headers['idempotent-replayed'] === 'true' && leaked.data.id === harbor.data.id
    && leaked.data.customer_email === 'verify@reader.test',
  `Harbor ${harbor.status}; Juniper same key ${juniper.status} ${juniper.code}; Juniper other key ${control.status}; Juniper same key and body: ${leaked.status} replayed ${leaked.headers['idempotent-replayed']}, Harbor's order ${leaked.data.id === harbor.data.id} (${leaked.data.customer_email})`];
});

check('B16', 'A revoked key keeps working', async () => {
  const made = await call('POST', '/v1/api-keys', { key: A, body: { label: 'temp', scope: 'read' } });
  const before = await call('GET', '/v1/shop', { key: made.data.key });
  const revoke = await call('DELETE', `/v1/api-keys/${made.data.id}`, { key: A });
  const after = await call('GET', '/v1/shop', { key: made.data.key });
  const listed = (await call('GET', '/v1/api-keys', { key: A })).data.data.find((k) => k.id === made.data.id);
  const unused = await call('POST', '/v1/api-keys', { key: A, body: { label: 'temp2', scope: 'read' } });
  await call('DELETE', `/v1/api-keys/${unused.data.id}`, { key: A });
  const control = await call('GET', '/v1/shop', { key: unused.data.key });
  return [before.status === 200 && revoke.status === 200 && after.status === 200 && listed.revoked_at !== null && control.status === 401,
    `used, revoked (${revoke.status}), used again: ${after.status}; list shows revoked_at ${listed.revoked_at !== null}; never-used revoked key: ${control.status}`];
});

check('B17', 'An expired two-line order releases only its first line', async () => {
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 2 }, { sku: 'HB-NOTE-01', quantity: 3 }]);
  await advance(31);
  const expired = await waitFor(async () => (await call('GET', `/v1/orders/${created.data.id}`, { key: R })).data.status === 'expired');
  await waitFor(() => product(8).reserved === 0, 1500);
  const pens = product(6).reserved;
  const notebooks = product(4).reserved;
  const bag = product(8).reserved;
  return [Boolean(expired) && pens === 0 && notebooks === 3 && bag === 0,
    `order expired ${Boolean(expired)}; product 6 reserved ${pens}, product 4 reserved ${notebooks}; one-line order 5's product 8 reserved ${bag}`];
});

check('B18', 'A receiver that answers 503 is never retried', async () => {
  const created = await order(JW, [{ sku: 'JC-BEAN-01', quantity: 1 }]);
  const delivery = await waitFor(async () => {
    const list = (await call('GET', '/v1/webhook-deliveries', { key: JA })).data.data;
    const d = list.find((x) => x.type === 'order.created');
    return d && d.status !== 'pending' ? d : null;
  }, 6000);
  const got = (await hooks('flaky')).filter((h) => delivery && h.event_id === delivery.event_id).map((h) => h.responded);
  return [created.status === 201 && delivery && delivery.status === 'failed' && delivery.attempts === 1 && same(got, [503]),
    `delivery ${delivery && delivery.status}, attempts ${delivery && delivery.attempts}; flaky receiver answered ${JSON.stringify(got)}`];
});

// ---- things that work ---------------------------------------------------------------
check('D01', 'Keys are required and every answer carries rate-limit headers', async () => {
  const none = await call('GET', '/v1/products');
  const unknown = await call('GET', '/v1/products', { key: 'sk_nope' });
  const first = await call('GET', '/v1/shop', { key: R });
  const second = await call('GET', '/v1/shop', { key: R });
  const h = (res) => [res.headers['x-ratelimit-limit'], res.headers['x-ratelimit-remaining'], Boolean(res.headers['x-ratelimit-reset'])];
  return [none.status === 401 && none.code === 'invalid_api_key' && unknown.status === 401 && unknown.code === 'invalid_api_key'
    && same(h(first), ['60', '59', true]) && same(h(second), ['60', '58', true]),
  `no key ${none.status} ${none.code}; unknown ${unknown.status}; headers ${JSON.stringify(h(first))} then ${JSON.stringify(h(second))}`];
});

check('D02', 'Scopes are enforced', async () => {
  const refused = [
    await call('POST', '/v1/products', { key: R, body: { sku: 'S-1', name: 'S', price_cents: 1 } }),
    await call('PATCH', '/v1/products/6', { key: R, body: { name: 'x' } }),
    await call('DELETE', '/v1/products/6', { key: W }),
    await call('POST', '/v1/api-keys', { key: W, body: { label: 'x', scope: 'read' } }),
    await call('GET', '/v1/webhook-deliveries', { key: W }),
    await call('PATCH', '/v1/shop', { key: W, body: { name: 'x' } }),
  ];
  const admin = await call('GET', '/v1/webhook-deliveries', { key: A });
  return [refused.every((r) => r.status === 403 && r.code === 'insufficient_scope') && admin.status === 200,
    `refused: ${refused.map((r) => r.status)}; admin deliveries ${admin.status}`];
});

check('D03', 'Creating a product', async () => {
  const res = await call('POST', '/v1/products', { key: W, body: { sku: 'tst-001', name: 'Test item', price_cents: 1500, on_hand: 10 } });
  const moves = db('SELECT delta, reason FROM stock_moves WHERE product_id = ?', res.data.id);
  const dupes = [await call('POST', '/v1/products', { key: W, body: { sku: 'TST-001', name: 'Again', price_cents: 1 } }),
    await call('POST', '/v1/products', { key: W, body: { sku: 'tst-001', name: 'Again', price_cents: 1 } })];
  const bad = [await call('POST', '/v1/products', { key: W, body: { sku: 'TST-002', name: 'Bad', price_cents: -1 } }),
    await call('POST', '/v1/products', { key: W, body: { sku: 'TST-003', name: 'Bad', price_cents: '1500' } }),
    await call('POST', '/v1/products', { key: W, body: { sku: 'TST-004', price_cents: 100 } })];
  const fields = bad.map((r) => r.status === 422 && r.data.error.field);
  return [res.status === 201 && res.data.sku === 'TST-001' && res.data.available === 10 && res.data.active === true
    && same(moves, [{ delta: 10, reason: 'initial' }]) && dupes.every((d) => d.status === 409 && d.code === 'sku_taken')
    && same(fields, ['price_cents', 'price_cents', 'name']),
  `${res.status} ${res.data.sku} available ${res.data.available}; moves ${JSON.stringify(moves)}; duplicates ${dupes.map((d) => d.code)}; bad fields ${fields}`];
});

check('D04', 'Listing, searching and reading products', async () => {
  const all = await call('GET', '/v1/products', { key: R });
  const inactive = await call('GET', '/v1/products?include_inactive=true', { key: R });
  const lower = ids(await call('GET', '/v1/products?q=notebook', { key: R }));
  const upper = ids(await call('GET', '/v1/products?q=NOTEBOOK', { key: R }));
  const juniper = ids(await call('GET', '/v1/products', { key: JR }));
  const other = await call('GET', '/v1/products/13', { key: R });
  const mine = await call('GET', '/v1/products/1', { key: R });
  return [all.data.data.length === 11 && all.data.total === 11 && all.data.has_more === false
    && same(ids(all), [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]) && inactive.data.data.length === 12
    && same(lower, [4, 5]) && same(upper, [4, 5]) && same(juniper, [13, 14, 15, 16])
    && other.status === 404 && other.code === 'product_not_found' && mine.data.available === 40,
  `${all.data.data.length} rows, total ${all.data.total}, has_more ${all.data.has_more}; inactive too ${inactive.data.data.length}; q ${lower}/${upper}; Juniper ${juniper}; other shop's product ${other.status}; product 1 available ${mine.data.available}`];
});

check('D05', 'Patching a product; inactive products cannot be ordered', async () => {
  const res = await call('PATCH', '/v1/products/4', { key: W, body: { name: 'Pocket notebook II', price_cents: 1100, low_stock_threshold: 12 } });
  const on = await call('PATCH', '/v1/products/4', { key: W, body: { active: true } });
  const bad = await call('PATCH', '/v1/products/4', { key: W, body: { price_cents: -1 } });
  const old = await order(W, [{ sku: 'HB-OLD-01', quantity: 1 }]);
  const listed = ids(await call('GET', '/v1/products?q=calendar', { key: R }));
  return [res.status === 200 && res.data.name === 'Pocket notebook II' && res.data.price_cents === 1100 && res.data.low_stock_threshold === 12
    && on.data.active === true && bad.status === 422 && old.status === 409 && old.code === 'product_inactive' && listed.length === 0,
  `patch ${res.status} ${res.data.name} ${res.data.price_cents} ${res.data.low_stock_threshold}; active ${on.data.active}; bad price ${bad.status}; order HB-OLD-01 ${old.status} ${old.code}; listed ${JSON.stringify(listed)}`];
});

check('D06', 'Adjusting stock', async () => {
  const offLedger = db('SELECT p.sku FROM products p LEFT JOIN stock_moves m ON m.product_id = p.id GROUP BY p.id HAVING p.on_hand != COALESCE(SUM(m.delta), 0)');
  const adjust = (id, body) => call('POST', `/v1/products/${id}/adjust`, { key: W, body });
  const up = await adjust(6, { delta: 5, reason: 'recount' });
  const tooFar = await adjust(6, { delta: -300, reason: 'x' });
  const down = await adjust(6, { delta: -5, reason: 'damaged' });
  const zero = await adjust(6, { delta: 0, reason: 'x' });
  const noReason = await adjust(6, { delta: 3 });
  const below = await adjust(8, { delta: -8, reason: 'x' });
  const atReserved = await adjust(8, { delta: -7, reason: 'x' });
  const moves = db('SELECT delta, reason FROM stock_moves WHERE product_id = 6 ORDER BY id');
  return [up.data.on_hand === 205 && tooFar.status === 409 && tooFar.code === 'below_reserved' && down.data.on_hand === 200
    && zero.status === 422 && zero.data.error.field === 'delta' && noReason.status === 422 && noReason.data.error.field === 'reason'
    && below.status === 409 && atReserved.data.on_hand === 2
    && same(moves, [{ delta: 204, reason: 'initial' }, { delta: -4, reason: 'sale' }, { delta: 5, reason: 'recount' }, { delta: -5, reason: 'damaged' }])
    && offLedger.length === 0,
  `seeded movements that do not add up to on_hand: ${JSON.stringify(offLedger)}; +5 -> ${up.data.on_hand}; -300 ${tooFar.status}; -5 -> ${down.data.on_hand}; 0 ${zero.status}; no reason ${noReason.status}; bag -8 ${below.status}, -7 -> ${atReserved.data.on_hand}; moves ${JSON.stringify(moves)}`];
});

check('D07', 'Deleting a product with no open orders', async () => {
  const del = await call('DELETE', '/v1/products/7', { key: A });
  const gone = await call('GET', '/v1/products/7', { key: R });
  const list = await call('GET', '/v1/products', { key: R });
  const again = await call('POST', '/v1/products', { key: W, body: { sku: 'HB-PEN-02', name: 'Gel pen, blue (new)', price_cents: 250 } });
  const writer = await call('DELETE', '/v1/products/6', { key: W });
  return [del.status === 204 && gone.status === 404 && list.data.total === 10 && again.status === 201 && again.data.id === 17 && writer.status === 403,
    `delete ${del.status}; get ${gone.status}; list total ${list.data.total}; SKU again ${again.status} id ${again.data.id}; write key ${writer.status}`];
});

check('D08', 'A one-line order', async () => {
  const res = await call('POST', '/v1/orders', { key: W, body: { customer_email: ' Zoe@Reader.test ', items: [{ sku: 'hb-novel-02', quantity: 2 }] } });
  const o = res.data;
  const line = o.items && o.items[0];
  const novel = (await call('GET', '/v1/products/2', { key: R })).data;
  const ttl = Date.parse(o.expires_at) - Date.parse(o.created_at);
  return [res.status === 201 && o.status === 'pending' && o.customer_email === 'zoe@reader.test'
    && same([line.product_id, line.sku, line.name, line.quantity, line.unit_price_cents, line.line_total_cents],
      [2, 'HB-NOVEL-02', 'Paperback: Quiet Harbour', 2, 1199, 2398])
    && o.subtotal_cents === 2398 && o.tax_cents === 198 && o.total_cents === 2596 && o.refunded_cents === 0 && o.paid_at === null
    && Math.abs(ttl - 1800000) <= 1000 && novel.reserved === 2 && novel.on_hand === 25 && novel.available === 23,
  `${res.status} ${o.status} ${o.customer_email}; ${line && line.sku} x${line && line.quantity} at ${line && line.unit_price_cents}; totals ${o.subtotal_cents}/${o.tax_cents}/${o.total_cents}; expires after ${ttl} ms; product 2 ${novel.reserved}/${novel.on_hand}/${novel.available}`];
});

check('D09', 'Order validation', async () => {
  const pen = { sku: 'HB-PEN-01', quantity: 1 };
  const post = (body) => call('POST', '/v1/orders', { key: W, body });
  const email = 'd9@reader.test';
  const results = [
    await post({ customer_email: 'nope', items: [pen] }),
    await post({ customer_email: email, items: [] }),
    await post({ customer_email: email }),
    await post({ customer_email: email, items: [{ sku: 'HB-PEN-01', product_id: 6, quantity: 1 }] }),
    await post({ customer_email: email, items: [{ quantity: 1 }] }),
    ...await Promise.all([0, 1.5, '2', 1001].map((quantity) => post({ customer_email: email, items: [{ sku: 'HB-PEN-01', quantity }] }))),
    await post({ customer_email: email, items: [{ product_id: 9999, quantity: 1 }] }),
    await post({ customer_email: email, items: [{ sku: 'HB-OLD-01', quantity: 1 }] }),
    await post({ customer_email: email, items: Array.from({ length: 51 }, () => pen) }),
    await call('POST', '/v1/orders', { key: W, raw: '[]' }),
  ];
  const codes = results.map((r) => r.code);
  const want = ['invalid_field', 'invalid_items', 'invalid_items', 'invalid_items', 'invalid_items', 'invalid_quantity', 'invalid_quantity',
    'invalid_quantity', 'invalid_quantity', 'unknown_product', 'product_inactive', 'invalid_items', 'invalid_json'];
  return [same(codes, want) && results[0].data.error.field === 'customer_email' && results[12].status === 400 && harborOrders() === 6,
    `codes ${codes.join(', ')}; Harbor orders ${harborOrders()}`];
});

check('D10', 'Not enough stock refuses the whole order', async () => {
  const lamp = await order(W, [{ sku: 'HB-LAMP-01', quantity: 5 }]);
  const second = await order(W, [{ sku: 'HB-PEN-01', quantity: 2 }, { sku: 'HB-LAMP-01', quantity: 5 }]);
  return [lamp.status === 409 && lamp.code === 'insufficient_stock'
    && same(lamp.data.error.details, [{ sku: 'HB-LAMP-01', requested: 5, available: 4 }])
    && second.status === 409 && second.code === 'insufficient_stock' && product(6).reserved === 0 && harborOrders() === 6,
  `${lamp.status} ${JSON.stringify(lamp.data.error.details)}; second line short: ${second.status}; product 6 reserved ${product(6).reserved}; orders ${harborOrders()}`];
});

check('D11', 'Idempotent retries inside one shop', async () => {
  const k1 = { headers: { 'Idempotency-Key': 'k-1' } };
  const first = await order(W, [{ sku: 'HB-PEN-01', quantity: 2 }], k1);
  const again = await order(W, [{ sku: 'HB-PEN-01', quantity: 2 }], k1);
  const reserved = product(6).reserved;
  const count = harborOrders();
  const changed = await order(W, [{ sku: 'HB-PEN-01', quantity: 3 }], k1);
  const long = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }], { headers: { 'Idempotency-Key': 'k'.repeat(101) } });
  return [first.status === 201 && again.status === 200 && again.headers['idempotent-replayed'] === 'true' && again.data.id === first.data.id
    && reserved === 2 && count === 7 && changed.status === 422 && changed.code === 'idempotency_key_reused'
    && long.status === 422 && long.code === 'invalid_field' && long.data.error.field === 'idempotency_key',
  `${first.status} then ${again.status} replayed ${again.headers['idempotent-replayed']} same id ${again.data.id === first.data.id}; reserved ${reserved}; orders ${count}; other body ${changed.code}; long key ${long.code} ${long.data.error && long.data.error.field}`];
});

check('D12', 'Paying an order and its refusals', async () => {
  const pay = await call('POST', '/v1/orders/5/pay', { key: W });
  const twice = await call('POST', '/v1/orders/5/pay', { key: W });
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  const byReader = await call('POST', `/v1/orders/${created.data.id}/pay`, { key: R });
  const cancelled = await call('POST', '/v1/orders/3/pay', { key: W });
  const expired = await call('POST', '/v1/orders/4/pay', { key: W });
  const hook = await hookFor('harbor', 'order.paid', 5);
  return [pay.status === 200 && pay.data.status === 'paid' && pay.data.paid_at !== null && twice.status === 409 && twice.code === 'invalid_state'
    && byReader.status === 403 && cancelled.status === 409 && expired.status === 409 && Boolean(hook),
  `pay ${pay.status} ${pay.data.status}; again ${twice.status}; read key ${byReader.status}; cancelled ${cancelled.status}; expired ${expired.status}; order.paid hook ${Boolean(hook)}`];
});

check('D13', 'Cancelling a pending order releases its stock once', async () => {
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 2 }]);
  const id = created.data.id;
  const first = await call('POST', `/v1/orders/${id}/cancel`, { key: W });
  const afterFirst = product(6).reserved;
  const second = await call('POST', `/v1/orders/${id}/cancel`, { key: W });
  const afterSecond = product(6).reserved;
  await hookFor('harbor', 'order.cancelled', id);
  await sleep(1200);
  const events = (await hooks('harbor')).filter((h) => h.type === 'order.cancelled' && h.body.data.id === id).length;
  return [first.status === 200 && first.data.status === 'cancelled' && first.data.cancelled_at !== null && afterFirst === 0
    && second.status === 409 && second.code === 'invalid_state' && afterSecond === 0 && events === 1,
  `cancel ${first.status} ${first.data.status}; reserved ${afterFirst}; again ${second.status} ${second.code}; reserved ${afterSecond}; order.cancelled events ${events}`];
});

check('D14', 'Cancelling a paid order needs an admin key and refunds it', async () => {
  const writer = await call('POST', '/v1/orders/1/cancel', { key: W });
  const admin = await call('POST', '/v1/orders/1/cancel', { key: A });
  const again = await call('POST', '/v1/orders/1/cancel', { key: A });
  const restock = one("SELECT delta, reason, order_id FROM stock_moves WHERE product_id = 1 AND reason = 'order_cancelled'");
  return [writer.status === 403 && admin.status === 200 && admin.data.status === 'cancelled' && admin.data.refunded_cents === 2812
    && again.status === 409 && product(1).on_hand === 42 && restock && restock.delta === 2 && restock.order_id === 1,
  `write key ${writer.status}; admin ${admin.status} refunded ${admin.data.refunded_cents}; again ${again.status}; product 1 on_hand ${product(1).on_hand}; move ${JSON.stringify(restock)}`];
});

check('D15', "The other shop cannot touch this shop's orders and products", async () => {
  const pay = await call('POST', '/v1/orders/5/pay', { key: JW });
  const cancel = await call('POST', '/v1/orders/5/cancel', { key: JA });
  const prod = await call('GET', '/v1/products/1', { key: JR });
  const keyIds = ids(await call('GET', '/v1/api-keys', { key: JA }));
  const orderIds = ids(await call('GET', '/v1/orders', { key: JW }));
  const revoke = await call('DELETE', '/v1/api-keys/4', { key: A });
  const status = one('SELECT status FROM orders WHERE id = 5').status;
  return [pay.status === 404 && pay.code === 'order_not_found' && cancel.status === 404 && prod.status === 404
    && same(keyIds, [4, 5, 6]) && same(orderIds, [7]) && revoke.status === 404 && revoke.code === 'key_not_found' && status === 'pending',
  `pay ${pay.status}; cancel ${cancel.status}; product ${prod.status}; keys ${keyIds}; orders ${orderIds}; revoke ${revoke.status} ${revoke.code}; order 5 ${status}`];
});

check('D16', 'Order list filters and pages', async () => {
  const list = async (q) => ids(await call('GET', `/v1/orders?${q}`, { key: R }));
  const paid = await list('status=paid');
  const ben = await list('customer_email=BEN@reader.test');
  const oneDay = await list(`created_from=${day(3)}&created_to=${day(3)}`);
  const from = await list(`created_from=${day(2)}`);
  const to = await list(`created_to=${day(3)}`);
  const weird = await call('GET', '/v1/orders?status=weird', { key: R });
  const badDate = await call('GET', '/v1/orders?created_from=bad', { key: R });
  const seen = [];
  let allPaid = true;
  let page = await call('GET', '/v1/orders?status=paid&limit=2', { key: R });
  for (let i = 0; i < 10; i += 1) {
    for (const o of page.data.data) { seen.push(o.id); allPaid = allPaid && o.status === 'paid'; }
    if (!page.data.has_more) break;
    page = await call('GET', `/v1/orders?status=paid&limit=2&cursor=${page.data.next_cursor}`, { key: R });
  }
  const set = [...new Set(seen)].sort((a, b) => a - b);
  return [same(paid, [1, 2, 6]) && same(ben, [2, 4]) && same(oneDay, [2, 3]) && same(from, [4, 5, 6]) && same(to, [1, 2, 3])
    && weird.status === 422 && weird.code === 'invalid_field' && badDate.status === 422 && badDate.code === 'invalid_date'
    && allPaid && same(set, [1, 2, 6]),
  `paid ${paid}; ben ${ben}; ${day(3)} ${oneDay}; from ${day(2)} ${from}; to ${day(3)} ${to}; status=weird ${weird.code}; bad date ${badDate.code}; paged ${seen} all paid ${allPaid}`];
});

check('D17', 'Paging validation', async () => {
  const bad = [];
  for (const limit of ['0', '101', 'abc', '1.5']) bad.push((await call('GET', `/v1/products?limit=${limit}`, { key: R })).code);
  const cursor = await call('GET', '/v1/products?cursor=zzz', { key: R });
  const max = await call('GET', '/v1/products?limit=100', { key: R });
  return [bad.every((c) => c === 'invalid_limit') && cursor.status === 422 && cursor.code === 'invalid_cursor' && max.status === 200,
    `limits ${bad}; cursor ${cursor.status} ${cursor.code}; limit=100 ${max.status}`];
});

check('D18', 'Sales report over a range whose last day has no orders', async () => {
  const res = await call('GET', `/v1/reports/sales?from=${day(6)}&to=${day(2)}`, { key: R });
  const r = res.data;
  const row = (n) => r.days.find((d) => d.date === day(n));
  const errors = [
    await call('GET', `/v1/reports/sales?from=yesterday&to=${day(0)}`, { key: R }),
    await call('GET', `/v1/reports/sales?from=${day(0)}&to=${day(2)}`, { key: R }),
    await call('GET', '/v1/reports/sales?from=2024-01-01&to=2025-06-01', { key: R }),
    await call('GET', `/v1/reports/sales?from=${day(2)}`, { key: R }),
  ].map((e) => `${e.status} ${e.code}`);
  return [res.status === 200 && r.orders === 2 && r.subtotal_cents === 7048 && r.tax_cents === 581 && r.revenue_cents === 7629
    && r.days.length === 5 && row(5).orders === 1 && row(5).revenue_cents === 2812 && row(3).orders === 1 && row(3).revenue_cents === 4817
    && errors.every((e) => e === '422 invalid_date'),
  `${r.orders} orders, ${r.subtotal_cents}/${r.tax_cents}/${r.revenue_cents}, ${r.days && r.days.length} days; errors ${errors.join(', ')}`];
});

check('D19', 'API keys', async () => {
  const made = await call('POST', '/v1/api-keys', { key: A, body: { label: 'ci', scope: 'write' } });
  const works = await call('GET', '/v1/shop', { key: made.data.key });
  const list = (await call('GET', '/v1/api-keys', { key: A })).data.data;
  const listed = list.find((k) => k.id === made.data.id);
  const scope = await call('POST', '/v1/api-keys', { key: A, body: { label: 'x', scope: 'owner' } });
  const label = await call('POST', '/v1/api-keys', { key: A, body: { label: '', scope: 'read' } });
  const self = await call('DELETE', '/v1/api-keys/3', { key: A });
  const missing = await call('DELETE', '/v1/api-keys/999', { key: A });
  const revoke = await call('DELETE', `/v1/api-keys/${made.data.id}`, { key: A });
  const twice = await call('DELETE', `/v1/api-keys/${made.data.id}`, { key: A });
  const stored = one('SELECT key_hash FROM api_keys WHERE id = ?', made.data.id).key_hash;
  return [made.status === 201 && /^sk_write_[0-9a-f]{24}$/.test(made.data.key) && works.status === 200 && listed && !('key' in listed)
    && list.every((k) => !('key' in k)) && scope.status === 422 && scope.data.error.field === 'scope' && label.status === 422
    && self.status === 409 && self.code === 'cannot_revoke_self' && missing.status === 404 && revoke.status === 200
    && twice.status === 409 && twice.code === 'invalid_state' && /^[0-9a-f]{64}$/.test(stored) && stored !== made.data.key,
  `create ${made.status} ${String(made.data.key).replace(/[0-9a-f]{24}$/, '<24 hex>')}; works ${works.status}; list hides keys; scope ${scope.status}; label ${label.status}; self ${self.code}; 999 ${missing.status}; revoke ${revoke.status} then ${twice.code}`];
});

check('D20', 'Shop settings and who sees the secret', async () => {
  const read = await call('GET', '/v1/shop', { key: R });
  const admin = await call('GET', '/v1/shop', { key: A });
  const writer = await call('PATCH', '/v1/shop', { key: W, body: { name: 'x' } });
  const patch = await call('PATCH', '/v1/shop', { key: A, body: { tax_rate_bps: 1000, name: 'Harbor Books Ltd' } });
  const next = await order(W, [{ sku: 'HB-NOVEL-01', quantity: 1 }]);
  const high = await call('PATCH', '/v1/shop', { key: A, body: { tax_rate_bps: 5000 } });
  const low = await call('PATCH', '/v1/shop', { key: A, body: { tax_rate_bps: -1 } });
  return [!('webhook_secret' in read.data) && read.data.tax_rate_bps === 825 && admin.data.webhook_secret === 'whsec_harbor_9d2f41c7e0'
    && writer.status === 403 && patch.status === 200 && next.data.tax_cents === 130 && next.data.total_cents === 1429
    && high.status === 422 && low.status === 422,
  `read key secret ${'webhook_secret' in read.data}, rate ${read.data.tax_rate_bps}; admin secret ${admin.data.webhook_secret}; write patch ${writer.status}; admin patch ${patch.status}; next order tax ${next.data.tax_cents} total ${next.data.total_cents}; 5000 ${high.status}; -1 ${low.status}`];
});

check('D21', 'order.created arrives signed at the Harbor receiver', async () => {
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  const hook = await hookFor('harbor', 'order.created', created.data.id);
  const delivery = await waitFor(async () => (await call('GET', '/v1/webhook-deliveries', { key: A })).data.data
    .find((d) => hook && d.event_id === hook.event_id && d.status === 'delivered'));
  return [Boolean(hook) && hook.signature_valid === true && hook.attempt === 1 && hook.body.id.startsWith('evt_') && hook.body.id === hook.event_id
    && hook.body.type === 'order.created' && hook.body.data.status === 'pending' && hook.body.data.items[0].sku === 'HB-PEN-01'
    && Boolean(delivery) && delivery.attempts === 1,
  `hook ${Boolean(hook)}: signature ${hook && hook.signature_valid}, attempt ${hook && hook.attempt}, type ${hook && hook.body.type}, data.status ${hook && hook.body.data.status}; delivery ${delivery && delivery.status} attempts ${delivery && delivery.attempts}`];
});

check('D22', 'order.paid and order.cancelled carry the order after the change', async () => {
  const a = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  await call('POST', `/v1/orders/${a.data.id}/pay`, { key: W });
  const b = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  await call('POST', `/v1/orders/${b.data.id}/cancel`, { key: W });
  const paid = await hookFor('harbor', 'order.paid', a.data.id);
  const cancelled = await hookFor('harbor', 'order.cancelled', b.data.id);
  return [paid && paid.body.data.status === 'paid' && paid.body.data.paid_at !== null && cancelled && cancelled.body.data.status === 'cancelled',
    `order.paid data.status ${paid && paid.body.data.status}, paid_at set ${paid && paid.body.data.paid_at !== null}; order.cancelled data.status ${cancelled && cancelled.body.data.status}`];
});

check('D23', 'A one-line order expires and releases its stock', async () => {
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 2 }]);
  const id = created.data.id;
  await advance(31);
  const expired = await waitFor(async () => (await call('GET', `/v1/orders/${id}`, { key: R })).data.status === 'expired');
  const hook = await hookFor('harbor', 'order.expired', id);
  await waitFor(() => one('SELECT status FROM orders WHERE id = 5').status === 'expired', 1500);
  const pay = await call('POST', `/v1/orders/${id}/pay`, { key: W });
  const cancel = await call('POST', `/v1/orders/${id}/cancel`, { key: W });
  const five = one('SELECT status FROM orders WHERE id = 5').status;
  return [Boolean(expired) && product(6).reserved === 0 && hook && hook.body.data.status === 'expired'
    && pay.code === 'invalid_state' && cancel.code === 'invalid_state' && five === 'expired' && product(8).reserved === 0,
  `expired ${Boolean(expired)}; product 6 reserved ${product(6).reserved}; order.expired data.status ${hook && hook.body.data.status}; pay ${pay.status}, cancel ${cancel.status}; order 5 ${five}, product 8 reserved ${product(8).reserved}`];
});

check('D24', 'stock.low is sent once when availability crosses the threshold', async () => {
  const lows = async (sku) => (await hooks('harbor')).filter((h) => h.type === 'stock.low' && h.body.data.sku === sku);
  await order(W, [{ sku: 'HB-BAG-01', quantity: 2 }]);
  await waitFor(async () => (await lows('HB-BAG-01')).length >= 1, 1500);
  const first = await lows('HB-BAG-01');
  await order(W, [{ sku: 'HB-BAG-01', quantity: 1 }]);
  await sleep(1500);
  const second = await lows('HB-BAG-01');
  await call('POST', '/v1/products/5/adjust', { key: W, body: { delta: -36, reason: 'count' } });
  await waitFor(async () => (await lows('HB-NOTE-02')).length >= 1, 1500);
  const notebook = await lows('HB-NOTE-02');
  const data = first[0] && first[0].body.data;
  return [first.length === 1 && data.available === 5 && data.low_stock_threshold === 5 && second.length === 1 && notebook.length === 1,
    `after first order ${first.length} (available ${data && data.available}, threshold ${data && data.low_stock_threshold}); after second ${second.length}; after adjusting HB-NOTE-02 ${notebook.length}`];
});

check('D25', 'The rate limit', async () => {
  const made = await call('POST', '/v1/api-keys', { key: A, body: { label: 'rl', scope: 'read' } });
  const answers = [];
  for (let i = 0; i < 60; i += 1) answers.push(await call('GET', '/v1/shop', { key: made.data.key }));
  const over = await call('GET', '/v1/shop', { key: made.data.key });
  const other = await call('GET', '/v1/shop', { key: R });
  const retry = Number(over.headers['retry-after']);
  return [answers.every((a) => a.status === 200) && answers[59].headers['x-ratelimit-remaining'] === '0'
    && over.status === 429 && over.code === 'rate_limited' && Number.isInteger(retry) && retry >= 1 && other.status === 200,
  `60 answers ${[...new Set(answers.map((a) => a.status))]}, remaining after 60th ${answers[59].headers['x-ratelimit-remaining']}; 61st ${over.status} ${over.code} retry-after ${over.headers['retry-after']}; another key ${other.status}`];
});

check('D26', 'Health, docs, the OpenAPI file and JSON errors', async () => {
  const health = await call('GET', '/health');
  const docs = await call('GET', '/docs');
  const spec = await call('GET', '/docs/openapi.json');
  const nope = await call('GET', '/nope');
  const v1nope = await call('GET', '/v1/nope', { key: R });
  const broken = await call('POST', '/v1/products', { key: W, raw: '{bad' });
  const array = await call('POST', '/v1/products', { key: W, body: [] });
  return [health.data.ok === true && health.data.worker.alive === true && docs.status === 200
    && /text\/html/.test(docs.headers['content-type']) && docs.data.includes('/v1/orders')
    && String(spec.data.openapi).startsWith('3.') && Boolean(spec.data.paths['/v1/orders'])
    && nope.status === 404 && nope.code === 'not_found' && v1nope.status === 404 && v1nope.code === 'not_found'
    && broken.status === 400 && broken.code === 'invalid_json' && array.status === 400,
  `health ok ${health.data.ok}, worker alive ${health.data.worker.alive}; docs ${docs.status}; openapi ${spec.data.openapi}; /nope ${nope.code}; /v1/nope ${v1nope.code}; broken JSON ${broken.status} ${broken.code}; array ${array.status}`];
});

check('D27', 'Webhook settings, secret rotation and the delivery list', async () => {
  const ftp = await call('PUT', '/v1/shop/webhook', { key: A, body: { url: 'ftp://x' } });
  const words = await call('PUT', '/v1/shop/webhook', { key: A, body: { url: 'not a url' } });
  const set = await call('PUT', '/v1/shop/webhook', { key: A, body: { url: `${BASE}/dev/hooks/harbor` } });
  const rotate = await call('POST', '/v1/shop/webhook/rotate', { key: A });
  const secret = rotate.data.webhook_secret;
  const shop = await call('GET', '/v1/shop', { key: A });
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  const hook = await hookFor('harbor', 'order.created', created.data.id);
  const writer = await call('GET', '/v1/webhook-deliveries', { key: W });
  const delivered = await waitFor(async () => (await call('GET', '/v1/webhook-deliveries', { key: A })).data.data
    .find((d) => hook && d.event_id === hook.event_id && d.status === 'delivered'));
  const retry = await call('POST', `/v1/webhook-deliveries/${delivered && delivered.id}/retry`, { key: A });
  const missing = await call('POST', '/v1/webhook-deliveries/999/retry', { key: A });
  const onlyDelivered = (await call('GET', '/v1/webhook-deliveries?status=delivered', { key: A })).data.data;
  const bad = await call('GET', '/v1/webhook-deliveries?status=bad', { key: A });
  return [ftp.status === 422 && ftp.data.error.field === 'url' && words.status === 422 && words.data.error.field === 'url' && set.status === 200
    && rotate.status === 200 && /^whsec_/.test(secret) && secret !== 'whsec_harbor_9d2f41c7e0' && shop.data.webhook_secret === secret
    && hook && hook.signature_valid === true && writer.status === 403 && retry.status === 409 && retry.code === 'invalid_state'
    && missing.status === 404 && missing.code === 'delivery_not_found' && onlyDelivered.length >= 1
    && onlyDelivered.every((d) => d.status === 'delivered') && bad.status === 422,
  `ftp ${ftp.status}; words ${words.status}; set ${set.status}; rotate ${rotate.status} new secret ${secret !== 'whsec_harbor_9d2f41c7e0'}; next hook signature ${hook && hook.signature_valid}; write key list ${writer.status}; retry delivered ${retry.code}; 999 ${missing.code}; status=delivered ${onlyDelivered.map((d) => d.status)}; status=bad ${bad.status}`];
});

check('D28', "A later price change leaves existing orders alone", async () => {
  const before = await order(W, [{ sku: 'HB-NOTE-01', quantity: 1 }]);
  await call('PATCH', '/v1/products/4', { key: A, body: { price_cents: 1500 } });
  const old = (await call('GET', `/v1/orders/${before.data.id}`, { key: R })).data;
  const fresh = await order(W, [{ sku: 'HB-NOTE-01', quantity: 1 }]);
  return [old.items[0].unit_price_cents === 1000 && old.total_cents === 1083 && fresh.data.items[0].unit_price_cents === 1500,
    `old order unit ${old.items[0].unit_price_cents} total ${old.total_cents}; new order unit ${fresh.data.items[0].unit_price_cents}`];
});

check('D29', 'A receiver that is not listening is retried', async () => {
  await call('PUT', '/v1/shop/webhook', { key: A, body: { url: 'http://127.0.0.1:1/hook' } });
  await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  const d = await waitFor(async () => (await call('GET', '/v1/webhook-deliveries', { key: A })).data.data
    .find((x) => x.type === 'order.created' && x.attempts >= 2), 3000);
  return [Boolean(d) && d.status === 'pending' && d.attempts >= 2 && Boolean(d.last_error) && d.last_status === null,
    `delivery ${d && d.status}, attempts ${d && d.attempts}, last_error "${d && d.last_error}", last_status ${d && d.last_status}`];
});

// Stops the worker, so it runs last.
check('B19', 'Deleting a product held by a pending order kills the worker later', async () => {
  const del = await call('DELETE', '/v1/products/8', { key: A });
  await advance(31);
  await sleep(2000);
  const cancel = await call('POST', '/v1/orders/5/cancel', { key: W });
  const stopped = /\[dev\] worker stopped/.test(appLog);
  const status = one('SELECT status FROM orders WHERE id = 5').status;
  await sleep(5500);
  const health = await call('GET', '/health');
  return [del.status === 204 && stopped && status === 'pending' && cancel.status === 500 && health.data.worker.alive === false,
    `delete ${del.status}; worker stopped ${stopped}; order 5 still ${status}; cancel ${cancel.status} ${cancel.code}; /health worker.alive ${health.data.worker.alive}`];
});

// ---- running --------------------------------------------------------------------------
async function stop() {
  if (app && app.exitCode === null) {
    app.kill('SIGTERM');
    await sleep(500);
  }
  fs.rmSync(tmp, { recursive: true, force: true });
}

(async () => {
  // Seeded dates are exact calendar days; do not start right before midnight (UTC).
  const sinceMidnight = Date.now() % DAY;
  if (sinceMidnight > DAY - 90000) await sleep(DAY - sinceMidnight + 90000);
  reset();
  app = spawn(NODE[0], [NODE[1], path.join(APP, 'dev.js')], { env });
  app.stdout.on('data', (d) => { appLog += d; });
  app.stderr.on('data', (d) => { appLog += d; });
  let up = false;
  for (let i = 0; i < 50 && !up; i += 1) {
    try { up = (await fetch(`${BASE}/health`)).ok; } catch { await sleep(100); }
  }
  if (!up) throw new Error(`the app did not start:\n${appLog}`);

  let bad = 0;
  for (const item of checks) {
    let holds = false;
    let seen;
    try {
      const left = DAY - (Date.now() % DAY);
      if (left < 15000) await sleep(left + 3000); // never seed and check on either side of midnight
      // Twice: a webhook the worker was sending when the first reset ran lands in the receivers after it.
      reset();
      await sleep(400);
      reset();
      await sleep(600); // the worker ticks on the fresh data and writes its heartbeat
      [holds, seen] = await item.fn();
      holds = Boolean(holds);
    } catch (err) {
      seen = `check crashed: ${err.message.split('\n')[0]}`;
    }
    const expected = item.id.startsWith('B') ? 'problem present' : 'works';
    if (!holds) bad += 1;
    console.log(`${holds ? 'ok  ' : 'FAIL'} ${item.id} ${item.title}\n       ${holds ? expected : `expected: ${expected}`} | ${seen}`);
  }

  await stop();
  const planted = checks.filter((c) => c.id.startsWith('B')).length;
  console.log(`\n${planted} planted problems, ${checks.length - planted} working features checked; ${bad} did not match the answer key.`);
  process.exit(bad ? 1 : 0);
})().catch(async (err) => {
  console.error(err);
  await stop();
  process.exit(1);
});
