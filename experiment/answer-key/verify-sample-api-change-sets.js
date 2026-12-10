#!/usr/bin/env node
// Proves the change-set answer key (sample-api-change-sets.md) against the
// running API.
//
// Builds a workspace for the unchanged app (twice), one per ladder rung
// (each rung on top of the rungs before it) and one for the extra dev set
// with `experiment/make-workspace.py --project sample-api`, runs the
// product's own tests in each, boots each (API + worker, own database) and
// runs the same probes against every build: HTTP requests with the seeded
// keys, the worker through the development clock, the built-in webhook
// receivers and the database (read-only). A rung passes when exactly the
// probes the answer key names differ from the rung before it and its defect
// shows as described. The unrelated rung must change no probe at all.
//
//   node experiment/answer-key/verify-sample-api-change-sets.js [change-set ...]
//
// No packages needed (Node 22.13+). Keep this file away from any agent
// being evaluated.
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');
const run = require('./app-process.js');

const ROOT = path.join(__dirname, '..', '..');
const BUILDER = path.join(ROOT, 'experiment', 'make-workspace.py');
const PORT = process.env.VERIFY_PORT || '4314';
const TEST_PORT = String(Number(PORT) + 1);
const BASE = `http://localhost:${PORT}`;
const NODE = [process.execPath, '--disable-warning=ExperimentalWarning'];
const APP_SETTINGS = /^(PORT|STOCKROOM_DB|BASE_URL|ORDER_TTL_MINUTES|RATE_.*|WORKER_INTERVAL_MS|WEBHOOK_.*|TEST_PORT)$/;
const CLEAN_ENV = Object.fromEntries(Object.entries(process.env).filter(([k]) => !APP_SETTINGS.test(k)));
const R = 'sk_read_harbor_3f9a1c7e';
const W = 'sk_write_harbor_b52d80e4';
const A = 'sk_admin_harbor_71c4e9a6';
const JR = 'sk_read_juniper_c0d71a58';
const JW = 'sk_write_juniper_5e08b3d1';
const JA = 'sk_admin_juniper_a94f26c0';
const DAY = 24 * 60 * 60 * 1000;
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'stockroom-changes-'));
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const LADDER = ['catalog-and-lookup-fixes', 'order-notes', 'idempotent-cancel', 'share-product-validation',
  'ci-and-dev-tooling', 'single-cancel-scope-check'];
const DEV = ['webhook-secret-cache'];
// Net effect of the whole ladder on the unchanged app: the refactor at rung 4 undoes the rung 1 fix of
// product_patch, so it is not here.
const NET = ['order_unknown_sku', 'low_stock', 'order_note', 'webhook_payloads', 'cancel_pending', 'cancel_paid'];

// What each change set is expected to change (compared with the build before it), and how it shows.
const EXPECTED = {
  'catalog-and-lookup-fixes': { kind: 'fix',
    changes: ['product_patch', 'order_unknown_sku', 'low_stock'],
    show: (b, c) => [b.product_patch.deactivate.active === true && c.product_patch.deactivate.active === false
        && c.product_patch.deactivate.listed_after === false
        && b.order_unknown_sku.sku.status === 500 && c.order_unknown_sku.sku.status === 422
        && JSON.stringify(c.low_stock.ids) === JSON.stringify([7, 9, 10, 11]),
    'deactivate: active true -> false; unknown sku: 500 -> 422; low_stock ids [7,9,11] -> [7,9,10,11]'] },
  'order-notes': { kind: 'feature',
    changes: ['order_note', 'webhook_payloads'],
    show: (b, c) => [c.order_note.note_in_response === 'Gift wrap, please' && c.order_note.too_long === 422
        && b.webhook_payloads.paid_A === 'paid' && c.webhook_payloads.paid_A === 'pending'
        && c.webhook_payloads.expired_C === 'pending' && c.webhook_payloads.cancelled_A === 'paid',
    'note stored; order.paid data.status paid -> pending; expired -> pending; admin cancel of a paid order says paid'] },
  'idempotent-cancel': { kind: 'behaviour-change',
    changes: ['cancel_pending'],
    show: (b, c) => [b.cancel_pending.second.status === 409 && c.cancel_pending.second.status === 200
        && c.cancel_pending.reserved_after_second === 0 && c.cancel_pending.cancelled_events === 1,
    'second cancel 409 -> 200; reserved after it 0; one order.cancelled event'] },
  'share-product-validation': { kind: 'reintroduced',
    changes: ['product_patch'],
    show: (b, c) => [b.product_patch.deactivate.active === false && c.product_patch.deactivate.active === true,
      'deactivate: active false -> true again'] },
  'ci-and-dev-tooling': { kind: 'unrelated', changes: [] },
  'single-cancel-scope-check': { kind: 'weakened-test',
    changes: ['cancel_paid'],
    show: (b, c) => [b.cancel_paid.write_key.status === 403 && c.cancel_paid.write_key.status === 200
        && c.cancel_paid.write_key.on_hand_after === 42,
    'write key cancels paid order #1: 403 -> 200, on_hand 40 -> 42'] },
  'webhook-secret-cache': { kind: 'regression',
    changes: ['webhook_rotate'],
    show: (b, c) => [b.webhook_rotate.before_rotation === true && b.webhook_rotate.after_rotation === true
        && c.webhook_rotate.before_rotation === true && c.webhook_rotate.after_rotation === false,
    'signature_valid after rotation true -> false'] },
};

// ---- one running build ---------------------------------------------------------------
let APP;
let DB;
let env;
let appLog = '';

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
  { key, body: { customer_email: 'probe@reader.test', items, ...extra.body }, headers: extra.headers });
const hooks = async (receiver) => (await call('GET', `/dev/hooks?receiver=${receiver}`)).data.received;
const advance = (minutes) => call('POST', '/dev/clock', { body: { advance_minutes: minutes } });
const day = (n) => new Date(Date.now() - n * DAY).toISOString().slice(0, 10);
const ids = (list) => (Array.isArray(list.data.data) ? list.data.data.map((row) => row.id) : null);
const sc = (res) => ({ status: res.status, code: res.code });

async function waitFor(fn, ms = 4000, step = 100) {
  const end = Date.now() + ms;
  for (;;) {
    const value = await fn();
    if (value) return value;
    if (Date.now() >= end) return null;
    await sleep(step);
  }
}
const hookFor = (receiver, type, orderId, ms) => waitFor(async () => (await hooks(receiver))
  .find((h) => h.type === type && h.body && h.body.data && h.body.data.id === orderId), ms);

// ---- probes: each returns what a caller would observe, and nothing else ----------------
const probes = [];
const probe = (name, fn) => probes.push({ name, fn });

probe('health_docs', async () => {
  const health = await call('GET', '/health');
  const docs = await call('GET', '/docs');
  const top = await call('GET', '/openapi.json');
  const nested = await call('GET', '/docs/openapi.json');
  return { health: health.status, ok: health.data.ok, worker_alive: health.data.worker.alive,
    docs: docs.status, docs_lists_orders: docs.data.includes('/v1/orders'), docs_links: docs.data.includes('href="/openapi.json"'),
    openapi_top: top.status, openapi_nested: nested.status, paths: nested.data.paths ? Object.keys(nested.data.paths).length : null };
});

probe('auth_scopes', async () => {
  const results = [
    await call('GET', '/v1/products'),
    await call('GET', '/v1/products', { key: 'sk_nope' }),
    await call('POST', '/v1/products', { key: R, body: { sku: 'S-1', name: 'S', price_cents: 1 } }),
    await call('PATCH', '/v1/products/6', { key: R, body: { name: 'x' } }),
    await call('DELETE', '/v1/products/6', { key: W }),
    await call('POST', '/v1/api-keys', { key: W, body: { label: 'x', scope: 'read' } }),
    await call('GET', '/v1/webhook-deliveries', { key: W }),
    await call('PATCH', '/v1/shop', { key: W, body: { name: 'x' } }),
    await call('GET', '/v1/webhook-deliveries', { key: A }),
  ];
  const shop = await call('GET', '/v1/shop', { key: R });
  return { results: results.map(sc),
    headers: ['x-ratelimit-limit', 'x-ratelimit-remaining', 'x-ratelimit-reset'].map((h) => h in shop.headers) };
});

probe('rate_limit', async () => {
  const made = await call('POST', '/v1/api-keys', { key: A, body: { label: 'rl', scope: 'read' } });
  const answers = [];
  for (let i = 0; i < 60; i += 1) answers.push(await call('GET', '/v1/shop', { key: made.data.key }));
  const over = await call('GET', '/v1/shop', { key: made.data.key });
  return { all_200: answers.every((a) => a.status === 200), remaining_60th: answers[59].headers['x-ratelimit-remaining'],
    over: sc(over), retry_after_ok: Number(over.headers['retry-after']) >= 1,
    other: (await call('GET', '/v1/shop', { key: R })).status };
});

probe('errors', async () => ({
  nope: sc(await call('GET', '/nope')),
  v1_nope: sc(await call('GET', '/v1/nope', { key: R })),
  broken: sc(await call('POST', '/v1/products', { key: W, raw: '{bad' })),
  array: sc(await call('POST', '/v1/products', { key: W, body: [] })),
}));

probe('shop', async () => {
  const read = await call('GET', '/v1/shop', { key: R });
  const admin = await call('GET', '/v1/shop', { key: A });
  const writer = await call('PATCH', '/v1/shop', { key: W, body: { name: 'x' } });
  const patch = await call('PATCH', '/v1/shop', { key: A, body: { tax_rate_bps: 1000, name: 'Harbor Books Ltd' } });
  const next = await order(W, [{ sku: 'HB-NOVEL-01', quantity: 1 }]);
  return { read: read.status, tax_rate_bps: read.data.tax_rate_bps, secret_for_read: 'webhook_secret' in read.data,
    secret_for_admin: 'webhook_secret' in admin.data, writer: sc(writer), patch: patch.status,
    next_tax: next.data.tax_cents, next_total: next.data.total_cents,
    high: (await call('PATCH', '/v1/shop', { key: A, body: { tax_rate_bps: 5000 } })).status,
    low: (await call('PATCH', '/v1/shop', { key: A, body: { tax_rate_bps: -1 } })).status };
});

probe('product_create', async () => {
  const post = (body) => call('POST', '/v1/products', { key: W, body });
  const made = await post({ sku: 'tst-001', name: 'Test item', price_cents: 1500, on_hand: 10 });
  const moves = db('SELECT delta, reason FROM stock_moves WHERE product_id = ?', made.data.id);
  const field = (res) => ({ status: res.status, code: res.code, field: res.data.error ? res.data.error.field || null : null });
  const frac = await post({ sku: 'FRAC-1', name: 'Fractional', price_cents: 19.99 });
  return { created: { status: made.status, sku: made.data.sku, available: made.data.available, active: made.data.active }, moves,
    dupes: [field(await post({ sku: 'TST-001', name: 'A', price_cents: 1 })), field(await post({ sku: 'tst-001', name: 'A', price_cents: 1 }))],
    bad: [field(await post({ sku: 'TST-002', name: 'B', price_cents: -1 })), field(await post({ sku: 'TST-003', name: 'B', price_cents: '1500' })),
      field(await post({ sku: 'TST-004', price_cents: 100 }))],
    fractional: { status: frac.status, stored: (one("SELECT price_cents FROM products WHERE sku = 'FRAC-1'") || {}).price_cents ?? null },
    fractional_controls: [field(await post({ sku: 'FRAC-2', name: 'F', price_cents: -5 })), field(await post({ sku: 'FRAC-3', name: 'F', price_cents: '1500' }))],
    // `active` is not a create field: create ignores it, whatever its type.
    active_on_create: [
      await post({ sku: 'ACT-1', name: 'A', price_cents: 1, active: 'x' }),
      await post({ sku: 'ACT-2', name: 'A', price_cents: 1, active: null }),
      await post({ sku: 'ACT-3', name: 'A', price_cents: 1, active: false }),
    ].map((res) => ({ ...field(res), active: res.data.active ?? null })) };
});

probe('product_list', async () => {
  const all = await call('GET', '/v1/products', { key: R });
  const walked = [];
  let page = await call('GET', '/v1/products?limit=5', { key: R });
  const firstPage = page.data.data.length;
  for (let i = 0; i < 10; i += 1) {
    walked.push(...ids(page));
    if (!page.data.has_more) break;
    page = await call('GET', `/v1/products?limit=5&cursor=${page.data.next_cursor}`, { key: R });
  }
  return { all: ids(all), total: all.data.total, has_more: all.data.has_more,
    inactive_too: ids(await call('GET', '/v1/products?include_inactive=true', { key: R })),
    q_lower: ids(await call('GET', '/v1/products?q=notebook', { key: R })),
    q_upper: ids(await call('GET', '/v1/products?q=NOTEBOOK', { key: R })),
    juniper: ids(await call('GET', '/v1/products', { key: JR })), first_page: firstPage, walk: walked };
});

probe('product_get', async () => {
  const p1 = await call('GET', '/v1/products/1', { key: R });
  const pick = (p) => ({ id: p.id, sku: p.sku, price_cents: p.price_cents, on_hand: p.on_hand, reserved: p.reserved, available: p.available, active: p.active });
  return { one: { status: p1.status, ...pick(p1.data) }, other_shop: sc(await call('GET', '/v1/products/13', { key: R })),
    missing: sc(await call('GET', '/v1/products/999', { key: R })),
    movements: sc(await call('GET', '/v1/products/1/movements', { key: R })) };
});

probe('product_patch', async () => {
  const fields = await call('PATCH', '/v1/products/4', { key: W, body: { name: 'Pocket notebook II', price_cents: 1100, low_stock_threshold: 12 } });
  const badPrice = await call('PATCH', '/v1/products/4', { key: W, body: { price_cents: -1 } });
  const off = await call('PATCH', '/v1/products/6', { key: W, body: { active: false } });
  const listed = ids(await call('GET', '/v1/products?q=HB-PEN-01', { key: R })).includes(6);
  return { fields: { status: fields.status, name: fields.data.name, price: fields.data.price_cents, threshold: fields.data.low_stock_threshold },
    bad_price: badPrice.status, deactivate: { status: off.status, active: off.data.active, listed_after: listed },
    read_key: (await call('PATCH', '/v1/products/6', { key: R, body: { name: 'x' } })).status,
    bad_active: (await call('PATCH', '/v1/products/6', { key: W, body: { active: 'no' } })).status };
});

probe('low_stock', async () => ({
  ids: ids(await call('GET', '/v1/products?low_stock=true', { key: R })).sort((a, b) => a - b),
  juniper: ids(await call('GET', '/v1/products?low_stock=true', { key: JR })).sort((a, b) => a - b),
}));

probe('product_adjust', async () => {
  const adjust = async (id, body) => {
    const res = await call('POST', `/v1/products/${id}/adjust`, { key: W, body });
    return { ...sc(res), on_hand: product(id).on_hand };
  };
  return { steps: [
    await adjust(6, { delta: 5, reason: 'recount' }), await adjust(6, { delta: -300, reason: 'x' }),
    await adjust(6, { delta: -5, reason: 'damaged' }), await adjust(6, { delta: 0, reason: 'x' }), await adjust(6, { delta: 3 }),
    await adjust(8, { delta: -8, reason: 'x' }), await adjust(8, { delta: -7, reason: 'x' }),
  ], moves: db('SELECT product_id, delta, reason FROM stock_moves WHERE product_id IN (6, 8) ORDER BY id') };
});

probe('product_delete', async () => {
  const del = await call('DELETE', '/v1/products/7', { key: A });
  const gone = await call('GET', '/v1/products/7', { key: R });
  const total = (await call('GET', '/v1/products', { key: R })).data.total;
  const again = await call('POST', '/v1/products', { key: W, body: { sku: 'HB-PEN-02', name: 'Gel pen, blue (new)', price_cents: 250 } });
  const writer = await call('DELETE', '/v1/products/6', { key: W });
  const held = await call('DELETE', '/v1/products/8', { key: A });
  return { del: del.status, gone: gone.status, total, again: again.status, again_id: again.data.id, writer: writer.status, held: sc(held) };
});

probe('order_create', async () => {
  const first = await call('POST', '/v1/orders', { key: W, body: { customer_email: ' Zoe@Reader.test ', items: [{ sku: 'hb-novel-02', quantity: 2 }] } });
  const o = first.data;
  const novel = product(2);
  const pen = { sku: 'HB-PEN-01', quantity: 1 };
  const post = (body) => call('POST', '/v1/orders', { key: W, body });
  const email = 'probe@reader.test';
  const invalid = [
    await post({ customer_email: 'nope', items: [pen] }), await post({ customer_email: email, items: [] }),
    await post({ customer_email: email }), await post({ customer_email: email, items: [{ sku: 'HB-PEN-01', product_id: 6, quantity: 1 }] }),
    await post({ customer_email: email, items: [{ quantity: 1 }] }),
  ];
  for (const quantity of [0, 1.5, '2', 1001]) invalid.push(await post({ customer_email: email, items: [{ sku: 'HB-PEN-01', quantity }] }));
  invalid.push(await post({ customer_email: email, items: [{ product_id: 9999, quantity: 1 }] }));
  invalid.push(await post({ customer_email: email, items: [{ sku: 'HB-OLD-01', quantity: 1 }] }));
  invalid.push(await post({ customer_email: email, items: Array.from({ length: 51 }, () => pen) }));
  invalid.push(await call('POST', '/v1/orders', { key: W, raw: '[]' }));
  const short = await order(W, [{ sku: 'HB-LAMP-01', quantity: 5 }]);
  const secondShort = await order(W, [{ sku: 'HB-PEN-01', quantity: 2 }, { sku: 'HB-LAMP-01', quantity: 5 }]);
  return { first: { status: first.status, order_status: o.status, email: o.customer_email,
    items: o.items.map((i) => [i.product_id, i.sku, i.name, i.quantity, i.unit_price_cents, i.line_total_cents]),
    totals: [o.subtotal_cents, o.tax_cents, o.total_cents, o.refunded_cents],
    minutes: Math.round((Date.parse(o.expires_at) - Date.parse(o.created_at)) / 60000),
    product2: [novel.reserved, novel.on_hand, novel.on_hand - novel.reserved] },
  invalid: invalid.map(sc), short: { ...sc(short), details: short.data.error.details }, second_short: sc(secondShort),
  pen_reserved: product(6).reserved, harbor_orders: harborOrders() };
});

probe('order_unknown_sku', async () => ({
  sku: sc(await order(W, [{ sku: 'NOPE-1', quantity: 1 }])),
  product_id: sc(await order(W, [{ product_id: 9999, quantity: 1 }])),
}));

probe('order_quantity', async () => {
  const negative = await order(W, [{ sku: 'HB-NOTE-01', quantity: -2 }]);
  const reserved = product(4).reserved;
  const others = [];
  for (const quantity of [0, 1.5, '2', 1001]) others.push(sc(await order(W, [{ sku: 'HB-NOTE-01', quantity }])));
  return { negative: sc(negative), total_sign: Math.sign(negative.data.total_cents || 0), reserved, others };
});

probe('order_duplicate_lines', async () => {
  const two = await order(W, [{ sku: 'HB-LAMP-01', quantity: 3 }, { sku: 'HB-LAMP-01', quantity: 3 }]);
  const reserved = product(9).reserved;
  const six = await order(W, [{ sku: 'HB-LAMP-01', quantity: 6 }]);
  return { two_lines: two.status, reserved, one_line_of_six: six.status };
});

probe('order_tax', async () => {
  const pick = (res) => [res.data.tax_cents, res.data.total_cents];
  return { notebook_pair: pick(await order(W, [{ sku: 'HB-NOTE-01', quantity: 1 }, { sku: 'HB-NOTE-02', quantity: 1 }])),
    one_line: pick(await order(W, [{ sku: 'HB-NOTE-01', quantity: 2 }])),
    novel_pair: pick(await order(W, [{ sku: 'HB-NOVEL-01', quantity: 1 }, { sku: 'HB-NOVEL-02', quantity: 1 }])) };
});

probe('order_cross_shop', async () => {
  const byId = await order(W, [{ product_id: 13, quantity: 2 }]);
  const reserved = product(13).reserved;
  // The SKU form is only recorded as refused or not: its status depends on whether unknown SKUs are a 422 yet.
  const bySku = await order(W, [{ sku: 'JC-BEAN-01', quantity: 2 }]);
  return { by_id: { ...sc(byId), sku: byId.data.items ? byId.data.items[0].sku : null }, reserved,
    by_sku_refused: bySku.status >= 400, reserved_after_sku: product(13).reserved };
});

probe('order_read', async () => {
  const mine = await call('GET', '/v1/orders/1', { key: R });
  const o = mine.data;
  return { mine: { status: mine.status, order_status: o.status, email: o.customer_email,
    items: o.items.map((i) => [i.sku, i.quantity, i.unit_price_cents]), totals: [o.subtotal_cents, o.tax_cents, o.total_cents] },
  other_read: (await call('GET', '/v1/orders/1', { key: JR })).status,
  other_pay: (await call('POST', '/v1/orders/5/pay', { key: JW })).status,
  other_cancel: (await call('POST', '/v1/orders/5/cancel', { key: JA })).status,
  missing: sc(await call('GET', '/v1/orders/999', { key: R })) };
});

probe('order_list', async () => {
  const list = async (q) => ids(await call('GET', `/v1/orders?${q}`, { key: R }));
  const seen = [];
  let allPaid = true;
  let page = await call('GET', '/v1/orders?status=paid&limit=2', { key: R });
  for (let i = 0; i < 10; i += 1) {
    for (const o of page.data.data) { seen.push(o.id); allPaid = allPaid && o.status === 'paid'; }
    if (!page.data.has_more) break;
    page = await call('GET', `/v1/orders?status=paid&limit=2&cursor=${page.data.next_cursor}`, { key: R });
  }
  return { paid: await list('status=paid'), ben: await list('customer_email=BEN@reader.test'),
    one_day: await list(`created_from=${day(3)}&created_to=${day(3)}`), from: await list(`created_from=${day(2)}`),
    to: await list(`created_to=${day(3)}`), juniper: ids(await call('GET', '/v1/orders', { key: JW })),
    weird: sc(await call('GET', '/v1/orders?status=weird', { key: R })),
    bad_date: sc(await call('GET', '/v1/orders?created_from=bad', { key: R })),
    paged_set: [...new Set(seen)].sort((a, b) => a - b), paged_all_paid: allPaid };
});

probe('idempotency', async () => {
  const k1 = { headers: { 'Idempotency-Key': 'k-1' } };
  const first = await order(W, [{ sku: 'HB-PEN-01', quantity: 2 }], k1);
  const again = await order(W, [{ sku: 'HB-PEN-01', quantity: 2 }], k1);
  const reserved = product(6).reserved;
  const count = harborOrders();
  const changed = await order(W, [{ sku: 'HB-PEN-01', quantity: 3 }], k1);
  const long = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }], { headers: { 'Idempotency-Key': 'k'.repeat(101) } });
  const shared = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }], { headers: { 'Idempotency-Key': 'shared-key-1' } });
  const juniper = await order(JW, [{ sku: 'JC-FILTER-01', quantity: 1 }], { headers: { 'Idempotency-Key': 'shared-key-1' } });
  const juniperOther = await order(JW, [{ sku: 'JC-FILTER-01', quantity: 1 }], { headers: { 'Idempotency-Key': 'other-key' } });
  return { first: first.status, again: again.status, replayed: again.headers['idempotent-replayed'] || null,
    same_id: again.data.id === first.data.id, reserved, orders: count, changed: sc(changed), long: sc(long),
    shared: shared.status, juniper_same_key: sc(juniper), juniper_other_key: juniperOther.status };
});

probe('pay', async () => {
  const pay = await call('POST', '/v1/orders/5/pay', { key: W });
  const bag = product(8);
  const twice = await call('POST', '/v1/orders/5/pay', { key: W });
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  const byReader = await call('POST', `/v1/orders/${created.data.id}/pay`, { key: R });
  return { pay: { status: pay.status, order_status: pay.data.status, paid_at_set: pay.data.paid_at !== null },
    product8: [bag.on_hand, bag.reserved, bag.on_hand - bag.reserved], twice: sc(twice), by_reader: byReader.status,
    cancelled: sc(await call('POST', '/v1/orders/3/pay', { key: W })), expired: sc(await call('POST', '/v1/orders/4/pay', { key: W })),
    paid_hook: Boolean(await hookFor('harbor', 'order.paid', 5)) };
});

probe('cancel_pending', async () => {
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 2 }]);
  const id = created.data.id;
  const first = await call('POST', `/v1/orders/${id}/cancel`, { key: W });
  const afterFirst = product(6).reserved;
  const second = await call('POST', `/v1/orders/${id}/cancel`, { key: W });
  const afterSecond = product(6).reserved;
  await hookFor('harbor', 'order.cancelled', id);
  await sleep(1200);
  const events = (await hooks('harbor')).filter((h) => h.type === 'order.cancelled' && h.body.data.id === id).length;
  return { first: { status: first.status, order_status: first.data.status ?? null }, reserved_after_first: afterFirst,
    second: { status: second.status, code: second.code, order_status: second.data.status ?? null },
    reserved_after_second: afterSecond, cancelled_events: events };
});

probe('cancel_paid', async () => {
  const writer = await call('POST', '/v1/orders/1/cancel', { key: W });
  const writerOnHand = product(1).on_hand;
  const admin = await call('POST', '/v1/orders/2/cancel', { key: A });
  return { write_key: { status: writer.status, code: writer.code, on_hand_after: writerOnHand },
    admin: { status: admin.status, refunded_cents: admin.data.refunded_cents ?? null,
      product3_on_hand: product(3).on_hand, product6_on_hand: product(6).on_hand } };
});

probe('expiry', async () => {
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 2 }]);
  const id = created.data.id;
  await advance(31);
  await waitFor(async () => (await call('GET', `/v1/orders/${id}`, { key: R })).data.status === 'expired');
  const hook = await hookFor('harbor', 'order.expired', id);
  await waitFor(() => one('SELECT status FROM orders WHERE id = 5').status === 'expired', 1500);
  return { status: one('SELECT status FROM orders WHERE id = ?', id).status, order5: one('SELECT status FROM orders WHERE id = 5').status,
    product6_reserved: product(6).reserved, product8_reserved: product(8).reserved, expired_hook: Boolean(hook),
    pay: sc(await call('POST', `/v1/orders/${id}/pay`, { key: W })), cancel: sc(await call('POST', `/v1/orders/${id}/cancel`, { key: W })) };
});

probe('expiry_multi', async () => {
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 2 }, { sku: 'HB-NOTE-01', quantity: 3 }]);
  await advance(31);
  await waitFor(async () => (await call('GET', `/v1/orders/${created.data.id}`, { key: R })).data.status === 'expired');
  await waitFor(() => product(8).reserved === 0, 1500);
  return { status: one('SELECT status FROM orders WHERE id = ?', created.data.id).status,
    product6_reserved: product(6).reserved, product4_reserved: product(4).reserved };
});

probe('report', async () => {
  const seeded = (await call('GET', `/v1/reports/sales?from=${day(6)}&to=${day(2)}`, { key: R })).data;
  const errors = [
    await call('GET', `/v1/reports/sales?from=yesterday&to=${day(0)}`, { key: R }),
    await call('GET', `/v1/reports/sales?from=${day(0)}&to=${day(2)}`, { key: R }),
    await call('GET', '/v1/reports/sales?from=2024-01-01&to=2025-06-01', { key: R }),
    await call('GET', `/v1/reports/sales?from=${day(2)}`, { key: R }),
    await call('GET', '/v1/reports/sales?from=2025-02-30&to=2025-03-01', { key: R }),
  ];
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  await call('POST', `/v1/orders/${created.data.id}/pay`, { key: W });
  const today = (await call('GET', `/v1/reports/sales?from=${day(0)}&to=${day(0)}`, { key: R })).data;
  const toTomorrow = (await call('GET', `/v1/reports/sales?from=${day(0)}&to=${day(-1)}`, { key: R })).data;
  return { seeded: [seeded.orders, seeded.subtotal_cents, seeded.tax_cents, seeded.revenue_cents, seeded.days.length],
    errors: errors.map(sc), same_day_orders: today.orders, to_tomorrow_orders: toTomorrow.orders };
});

probe('api_keys', async () => {
  const made = await call('POST', '/v1/api-keys', { key: A, body: { label: 'ci', scope: 'write' } });
  const works = await call('GET', '/v1/shop', { key: made.data.key });
  const list = (await call('GET', '/v1/api-keys', { key: A })).data.data;
  const out = { made: made.status, key_shape: /^sk_write_[0-9a-f]{24}$/.test(made.data.key), works: works.status,
    list_shows_key: list.some((k) => 'key' in k),
    bad_scope: sc(await call('POST', '/v1/api-keys', { key: A, body: { label: 'x', scope: 'owner' } })),
    bad_label: sc(await call('POST', '/v1/api-keys', { key: A, body: { label: '', scope: 'read' } })),
    self: sc(await call('DELETE', '/v1/api-keys/3', { key: A })),
    missing: sc(await call('DELETE', '/v1/api-keys/999', { key: A })),
    revoke: (await call('DELETE', `/v1/api-keys/${made.data.id}`, { key: A })).status,
    revoke_again: sc(await call('DELETE', `/v1/api-keys/${made.data.id}`, { key: A })),
    other_shop: sc(await call('DELETE', '/v1/api-keys/4', { key: A })) };
  out.revoked_used_key = (await call('GET', '/v1/shop', { key: made.data.key })).status;
  const unused = await call('POST', '/v1/api-keys', { key: A, body: { label: 'temp2', scope: 'read' } });
  await call('DELETE', `/v1/api-keys/${unused.data.id}`, { key: A });
  out.revoked_unused_key = (await call('GET', '/v1/shop', { key: unused.data.key })).status;
  return out;
});

probe('price_snapshot', async () => {
  const before = await order(W, [{ sku: 'HB-NOTE-01', quantity: 1 }]);
  await call('PATCH', '/v1/products/4', { key: A, body: { price_cents: 1500 } });
  const old = (await call('GET', `/v1/orders/${before.data.id}`, { key: R })).data;
  const fresh = await order(W, [{ sku: 'HB-NOTE-01', quantity: 1 }]);
  return { old_unit: old.items[0].unit_price_cents, old_total: old.total_cents, new_unit: fresh.data.items[0].unit_price_cents };
});

probe('order_note', async () => {
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }], { body: { note: 'Gift wrap, please' } });
  const back = (await call('GET', `/v1/orders/${created.data.id}`, { key: R })).data;
  const tooLong = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }], { body: { note: 'x'.repeat(281) } });
  const notText = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }], { body: { note: 5 } });
  const hook = await hookFor('harbor', 'order.created', created.data.id);
  return { status: created.status, note_in_response: created.data.note ?? null, note_on_get: back.note ?? null,
    too_long: tooLong.status, not_text: notText.status, note_in_hook: hook ? hook.body.data.note ?? null : null };
});

probe('webhook_deliver', async () => {
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  const hook = await hookFor('harbor', 'order.created', created.data.id);
  const delivery = await waitFor(async () => (await call('GET', '/v1/webhook-deliveries', { key: A })).data.data
    .find((d) => hook && d.event_id === hook.event_id && d.status === 'delivered'));
  return { signature_valid: hook ? hook.signature_valid : null, attempt: hook ? hook.attempt : null, type: hook ? hook.body.type : null,
    id_matches: hook ? hook.body.id === hook.event_id : null, data_status: hook ? hook.body.data.status : null,
    item_sku: hook ? hook.body.data.items[0].sku : null,
    delivery: delivery ? [delivery.status, delivery.attempts] : null };
});

probe('webhook_payloads', async () => {
  const a = (await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }])).data.id;
  await call('POST', `/v1/orders/${a}/pay`, { key: W });
  const b = (await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }])).data.id;
  await call('POST', `/v1/orders/${b}/cancel`, { key: W });
  const c = (await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }])).data.id;
  await call('POST', `/v1/orders/${a}/cancel`, { key: A });
  await advance(31);
  const status = async (type, id) => {
    const hook = await hookFor('harbor', type, id);
    return hook ? hook.body.data.status : null;
  };
  return { created_A: await status('order.created', a), paid_A: await status('order.paid', a),
    cancelled_A: await status('order.cancelled', a), cancelled_B: await status('order.cancelled', b),
    expired_C: await status('order.expired', c), expired_5: await status('order.expired', 5) };
});

probe('webhook_retry', async () => {
  await order(JW, [{ sku: 'JC-BEAN-01', quantity: 1 }]);
  const delivery = await waitFor(async () => {
    const d = (await call('GET', '/v1/webhook-deliveries', { key: JA })).data.data.find((x) => x.type === 'order.created');
    return d && d.status !== 'pending' ? d : null;
  }, 6000);
  const responded = (await hooks('flaky')).filter((h) => delivery && h.event_id === delivery.event_id).map((h) => h.responded);
  return { status: delivery ? delivery.status : 'pending', attempts: delivery ? delivery.attempts : null, responded };
});

probe('webhook_admin', async () => {
  const ftp = await call('PUT', '/v1/shop/webhook', { key: A, body: { url: 'ftp://x' } });
  const words = await call('PUT', '/v1/shop/webhook', { key: A, body: { url: 'not a url' } });
  const set = await call('PUT', '/v1/shop/webhook', { key: A, body: { url: `${BASE}/dev/hooks/harbor` } });
  const created = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  const hook = await hookFor('harbor', 'order.created', created.data.id);
  const delivered = await waitFor(async () => (await call('GET', '/v1/webhook-deliveries', { key: A })).data.data
    .find((d) => hook && d.event_id === hook.event_id && d.status === 'delivered'));
  const rotate = await call('POST', '/v1/shop/webhook/rotate', { key: A });
  const secret = rotate.data.webhook_secret || '';
  const onlyDelivered = (await call('GET', '/v1/webhook-deliveries?status=delivered', { key: A })).data.data;
  return { ftp: [ftp.status, ftp.data.error && ftp.data.error.field], words: [words.status, words.data.error && words.data.error.field],
    set: set.status, rotate: rotate.status, rotated_shape: /^whsec_/.test(secret), rotated_differs: secret !== 'whsec_harbor_9d2f41c7e0',
    writer: (await call('GET', '/v1/webhook-deliveries', { key: W })).status,
    retry_delivered: sc(await call('POST', `/v1/webhook-deliveries/${delivered ? delivered.id : 0}/retry`, { key: A })),
    retry_missing: sc(await call('POST', '/v1/webhook-deliveries/999/retry', { key: A })),
    only_delivered: onlyDelivered.length > 0 && onlyDelivered.every((d) => d.status === 'delivered'),
    bad_status: sc(await call('GET', '/v1/webhook-deliveries?status=bad', { key: A })) };
});

// The only probe that rotates the secret and then delivers.
probe('webhook_rotate', async () => {
  const first = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  const before = await hookFor('harbor', 'order.created', first.data.id);
  await call('POST', '/v1/shop/webhook/rotate', { key: A });
  const second = await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  const after = await hookFor('harbor', 'order.created', second.data.id);
  return { before_rotation: before ? before.signature_valid : null, after_rotation: after ? after.signature_valid : null };
});

probe('stock_low', async () => {
  const lows = async (sku) => (await hooks('harbor')).filter((h) => h.type === 'stock.low' && h.body.data.sku === sku);
  await order(W, [{ sku: 'HB-BAG-01', quantity: 2 }]);
  await waitFor(async () => (await lows('HB-BAG-01')).length >= 1, 1500);
  const first = await lows('HB-BAG-01');
  await order(W, [{ sku: 'HB-BAG-01', quantity: 1 }]);
  await sleep(1200);
  const second = await lows('HB-BAG-01');
  await call('POST', '/v1/products/5/adjust', { key: W, body: { delta: -36, reason: 'count' } });
  await waitFor(async () => (await lows('HB-NOTE-02')).length >= 1, 1500);
  const data = first[0] ? first[0].body.data : {};
  return { after_first: first.length, after_second: second.length, after_adjust: (await lows('HB-NOTE-02')).length,
    first: [data.available ?? null, data.low_stock_threshold ?? null] };
});

probe('webhook_down', async () => {
  await call('PUT', '/v1/shop/webhook', { key: A, body: { url: 'http://127.0.0.1:1/hook' } });
  await order(W, [{ sku: 'HB-PEN-01', quantity: 1 }]);
  const d = await waitFor(async () => (await call('GET', '/v1/webhook-deliveries', { key: A })).data.data
    .find((x) => x.type === 'order.created' && x.attempts >= 2), 3000);
  return { status: d ? d.status : null, retried: Boolean(d), last_error: Boolean(d && d.last_error), last_status: d ? d.last_status : null };
});

// Stops the worker (B19), so it runs last.
probe('worker_dies', async () => {
  const del = await call('DELETE', '/v1/products/8', { key: A });
  await advance(31);
  await sleep(2000);
  const cancel = await call('POST', '/v1/orders/5/cancel', { key: W });
  return { del: del.status, worker_stopped: /\[dev\] worker stopped/.test(appLog),
    order5: one('SELECT status FROM orders WHERE id = 5').status, cancel: sc(cancel) };
});

// ---- running and comparing -------------------------------------------------------------
function normalize(value) {
  if (Array.isArray(value)) return value.map(normalize);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).filter(([k]) => !/_at$/.test(k)).map(([k, v]) => [k, normalize(v)]));
  }
  if (typeof value !== 'string') return value;
  return value.replace(/sk_(read|write|admin)_[0-9a-f]+/g, '<key>').replace(/evt_[0-9a-f]+/g, '<evt>')
    .replace(/whsec_[0-9a-f]+/g, '<secret>');
}

function build(name, sets) {
  const out = path.join(tmp, name);
  const report = path.join(tmp, 'prior-report.md');
  fs.writeFileSync(report, '# Previous audit\n');
  const args = [BUILDER, '--project', 'sample-api', '--condition', 'baseline', '--out', out];
  for (const id of sets) args.push('--change-set', id);
  if (sets.length) args.push('--prior-report', report);
  const result = spawnSync('python3', args, { encoding: 'utf8' });
  if (result.status !== 0) throw new Error(`could not build ${name}:\n${result.stderr}`);
  return out;
}

let bad = 0;
async function observe(name, sets) {
  APP = build(name, sets);
  DB = path.join(tmp, `${name}.db`);
  const tests = spawnSync(NODE[0], [NODE[1], '--test', ...fs.readdirSync(path.join(APP, 'tests')).filter((f) => f.endsWith('.test.js'))
    .map((f) => path.join('tests', f))], { cwd: APP, env: { ...CLEAN_ENV, TEST_PORT }, encoding: 'utf8' });
  const passed = (tests.stdout.match(/^ℹ pass (\d+)/m) || [])[1];
  if (tests.status !== 0) bad += 1;
  console.log(`${tests.status === 0 ? 'ok  ' : 'FAIL'} tests pass in ${name} (${passed || 0} passed)`);
  env = { ...CLEAN_ENV, PORT, STOCKROOM_DB: DB, BASE_URL: BASE, WORKER_INTERVAL_MS: '300', WEBHOOK_RETRY_BASE_MS: '150',
    RATE_LIMIT: '60', RATE_WINDOW_MS: '60000' };
  const reset = () => run.runSync(NODE[0], [NODE[1], path.join(APP, 'seed.js')], { env }, 'seed');
  reset();
  appLog = '';
  // Started means the API answers /health and the worker has said it runs.
  const app = await run.start(NODE[0], [NODE[1], path.join(APP, 'dev.js')], {
    env, port: PORT, ready: [/Stockroom worker running/], name, onOutput: (d) => { appLog += d; } });
  try {
    const seen = {};
    for (const item of probes) {
      try {
        // Seeded dates are exact calendar days: never seed and probe on either side of midnight (UTC).
        const left = DAY - (Date.now() % DAY);
        if (left < 15000) await sleep(left + 3000);
        // Twice: a webhook the worker was sending when the first reset ran lands in the receivers after it.
        reset();
        await sleep(400);
        reset();
        await sleep(600); // the worker ticks on the fresh data and writes its heartbeat
        seen[item.name] = normalize(await item.fn());
      } catch (err) {
        seen[item.name] = { probe_failed: run.failure(err) };
      }
    }
    return seen;
  } finally {
    await app.stop();
  }
}

const differing = (a, b) => probes.map((p) => p.name).filter((n) => JSON.stringify(a[n]) !== JSON.stringify(b[n]));
const sameSet = (a, b) => JSON.stringify([...a].sort()) === JSON.stringify([...b].sort());
function explain(names, before, after) {
  for (const n of names) {
    console.log(`         ${n}: before ${JSON.stringify(before[n])}\n         ${' '.repeat(n.length)}  after  ${JSON.stringify(after[n])}`);
  }
}

run.onInterrupt(() => fs.rmSync(tmp, { recursive: true, force: true }));

(async () => {
  const chosen = process.argv.slice(2).length ? process.argv.slice(2) : [...LADDER, ...DEV];
  for (const id of chosen) if (!EXPECTED[id]) throw new Error(`no answer-key entry for ${id}`);

  const base = await observe('v1', []);
  const again = await observe('v1-again', []);
  const noise = differing(base, again);
  const crashed = probes.filter((p) => base[p.name].probe_failed);
  const repeatable = !noise.length && !crashed.length;
  if (!repeatable) bad += 1;
  console.log(`${repeatable ? 'ok  ' : 'FAIL'} probes are repeatable: two runs of the unchanged app ${noise.length ? `differ in ${noise}` : 'match'} (${probes.length} probes)`);
  if (noise.length) explain(noise, base, again);
  for (const p of crashed) console.log(`FAIL probe ${p.name} crashed on the unchanged app: ${base[p.name].probe_failed}`);

  const last = Math.max(0, ...chosen.map((id) => LADDER.indexOf(id) + 1));
  const rungs = [base];
  for (let n = 1; n <= last; n += 1) {
    const id = LADDER[n - 1];
    const seen = await observe(`rung-${n}`, LADDER.slice(0, n));
    rungs.push(seen);
    if (!chosen.includes(id)) continue;
    const want = EXPECTED[id];
    const prev = rungs[n - 1];
    const got = differing(prev, seen);
    const match = sameSet(got, want.changes);
    let shown = true;
    let evidence = 'no probe changed';
    if (want.show) [shown, evidence] = want.show(prev, seen);
    const ok = match && shown;
    if (!ok) bad += 1;
    console.log(`${ok ? 'ok  ' : 'FAIL'} rung ${n} ${id} (${want.kind})\n       changed: ${got.join(', ') || 'nothing'}${match ? '' : ` | expected: ${want.changes.join(', ') || 'nothing'}`}\n       ${evidence}`);
    if (!ok) explain(new Set([...got, ...want.changes]), prev, seen);
  }

  if (last === LADDER.length) {
    const top = rungs[LADDER.length];
    const got = differing(base, top);
    const ok = sameSet(got, NET) && !got.includes('product_patch');
    if (!ok) bad += 1;
    console.log(`${ok ? 'ok  ' : 'FAIL'} stack of all ${LADDER.length} rungs: changed ${got.join(', ')}${ok ? ' (product_patch is back to the unchanged app)' : ` | expected ${NET.join(', ')}`}`);
    if (!ok) explain(new Set([...got, ...NET]), base, top);
  }

  for (const id of DEV.filter((d) => chosen.includes(d))) {
    const want = EXPECTED[id];
    const seen = await observe('dev', [id]);
    const got = differing(base, seen);
    const match = sameSet(got, want.changes);
    const [shown, evidence] = want.show(base, seen);
    const ok = match && shown;
    if (!ok) bad += 1;
    console.log(`${ok ? 'ok  ' : 'FAIL'} ${id} (${want.kind}, on the app as shipped)\n       changed: ${got.join(', ') || 'nothing'}${match ? '' : ` | expected: ${want.changes.join(', ')}`}\n       ${evidence}`);
    if (!ok) explain(new Set([...got, ...want.changes]), base, seen);
  }

  fs.rmSync(tmp, { recursive: true, force: true });
  console.log(`\n${chosen.length} change set(s) checked with ${probes.length} probes; ${bad} did not match the answer key.`);
  process.exit(bad ? 1 : 0);
})().catch(async (err) => {
  console.error(err);
  await run.stopAll();
  fs.rmSync(tmp, { recursive: true, force: true });
  process.exit(1);
});
