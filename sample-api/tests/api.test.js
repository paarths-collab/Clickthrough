// API tests: start the server on a spare port with its own database.
const test = require('node:test');
const assert = require('node:assert');
const { spawn, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const root = path.join(__dirname, '..');
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'stockroom-test-'));
const PORT = process.env.TEST_PORT || String(4900 + Math.floor(Math.random() * 100));
const env = { ...process.env, PORT, STOCKROOM_DB: path.join(dir, 'test.db'), RATE_LIMIT: '100000' };
const base = `http://localhost:${PORT}`;
const node = [process.execPath, '--disable-warning=ExperimentalWarning'];
const READ = 'sk_read_harbor_3f9a1c7e';
const WRITE = 'sk_write_harbor_b52d80e4';
const ADMIN = 'sk_admin_harbor_71c4e9a6';
let server;

async function call(method, url, { key, body, headers } = {}) {
  const res = await fetch(base + url, {
    method,
    headers: {
      ...(body ? { 'Content-Type': 'application/json' } : {}),
      ...(key ? { Authorization: `Bearer ${key}` } : {}),
      ...headers,
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch { /* no body */ }
  return { status: res.status, data, headers: res.headers };
}

const order = (items, extra = {}) => call('POST', '/v1/orders', { key: WRITE, body: { customer_email: 'test@reader.test', items }, ...extra });
const product = async (id) => (await call('GET', `/v1/products/${id}`, { key: READ })).data;

test.before(async () => {
  spawnSync(node[0], [node[1], path.join(root, 'seed.js')], { env });
  server = spawn(node[0], [node[1], path.join(root, 'server.js')], { env, stdio: 'ignore' });
  for (let i = 0; i < 50; i += 1) {
    try { if ((await fetch(`${base}/health`)).ok) return; } catch { /* not up yet */ }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error('server did not start');
});

test.after(() => {
  server.kill();
  fs.rmSync(dir, { recursive: true, force: true });
});

test('health answers ok', async () => {
  const res = await call('GET', '/health');
  assert.strictEqual(res.status, 200);
  assert.strictEqual(res.data.ok, true);
});

test('missing and unknown keys are refused', async () => {
  assert.strictEqual((await call('GET', '/v1/products')).status, 401);
  assert.strictEqual((await call('GET', '/v1/products', { key: 'sk_read_nope' })).status, 401);
});

test('a read key lists products and cannot create one', async () => {
  const list = await call('GET', '/v1/products', { key: READ });
  assert.strictEqual(list.status, 200);
  assert.ok(list.data.data.length >= 5);
  const create = await call('POST', '/v1/products', { key: READ, body: { sku: 'X-1', name: 'X', price_cents: 100 } });
  assert.strictEqual(create.status, 403);
});

test('a write key creates a product with an upper-case sku', async () => {
  const res = await call('POST', '/v1/products', { key: WRITE, body: { sku: 'mug-01', name: 'Mug', price_cents: 900, on_hand: 4 } });
  assert.strictEqual(res.status, 201);
  assert.strictEqual(res.data.sku, 'MUG-01');
  assert.strictEqual(res.data.available, 4);
});

test('placing an order holds stock', async () => {
  const res = await order([{ sku: 'HB-PEN-01', quantity: 2 }]);
  assert.strictEqual(res.status, 201);
  assert.strictEqual(res.data.status, 'pending');
  const pen = await product(6);
  assert.strictEqual(pen.available, 198);
  assert.strictEqual(pen.on_hand, 200);
});

test('an order for more than is available is refused and holds nothing', async () => {
  const res = await order([{ sku: 'HB-LAMP-01', quantity: 5 }]);
  assert.strictEqual(res.status, 409);
  assert.strictEqual(res.data.error.code, 'insufficient_stock');
  assert.strictEqual((await product(9)).reserved, 0);
});

test('cancelling a pending order releases its stock', async () => {
  const before = (await product(2)).reserved;
  const created = await order([{ sku: 'HB-NOVEL-02', quantity: 3 }]);
  assert.strictEqual((await product(2)).reserved, before + 3);
  const res = await call('POST', `/v1/orders/${created.data.id}/cancel`, { key: WRITE });
  assert.strictEqual(res.status, 200);
  assert.strictEqual(res.data.status, 'cancelled');
  assert.strictEqual((await product(2)).reserved, before);
});

test('the same idempotency key and body gives the same order', async () => {
  const first = await order([{ sku: 'HB-NOVEL-01', quantity: 1 }], { headers: { 'Idempotency-Key': 'test-key-1' } });
  const second = await order([{ sku: 'HB-NOVEL-01', quantity: 1 }], { headers: { 'Idempotency-Key': 'test-key-1' } });
  assert.strictEqual(first.status, 201);
  assert.strictEqual(second.status, 200);
  assert.strictEqual(second.data.id, first.data.id);
});

test('a write key cannot cancel a paid order', async () => {
  const created = await order([{ sku: 'HB-ATLAS-01', quantity: 1 }]);
  const paid = await call('POST', `/v1/orders/${created.data.id}/pay`, { key: WRITE });
  assert.strictEqual(paid.status, 200);
  const res = await call('POST', `/v1/orders/${created.data.id}/cancel`, { key: WRITE });
  assert.strictEqual(res.status, 403);
});

test('only admin keys see the webhook secret', async () => {
  const read = await call('GET', '/v1/shop', { key: READ });
  assert.strictEqual(read.status, 200);
  assert.strictEqual(read.data.webhook_secret, undefined);
  const admin = await call('GET', '/v1/shop', { key: ADMIN });
  assert.match(admin.data.webhook_secret, /^whsec_/);
});

test('the sales report answers one row per day', async () => {
  const res = await call('GET', '/v1/reports/sales?from=2025-01-01&to=2025-01-03', { key: READ });
  assert.strictEqual(res.status, 200);
  assert.strictEqual(res.data.days.length, 3);
});

test('unknown routes are 404 json', async () => {
  const res = await call('GET', '/v1/nothing-here', { key: READ });
  assert.strictEqual(res.status, 404);
  assert.strictEqual(res.data.error.code, 'not_found');
});
