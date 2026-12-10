const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const config = require('./config');
const { db, now, getSetting, setSetting, getShop } = require('./db');
const { ApiError, iso, paginate, parseLimit, sha256 } = require('./lib');
const products = require('./products');
const orders = require('./orders');
const webhooks = require('./webhooks');

const OPENAPI_FILE = path.join(__dirname, 'openapi.json');
const SCOPE_RANK = { read: 1, write: 2, admin: 3 };
const BODY_METHODS = ['POST', 'PUT', 'PATCH', 'DELETE'];

// ---- keys and rate limits ---------------------------------------------------
const keyCache = new Map(); // key hash -> { principal, until }; saves a lookup on every request
const KEY_CACHE_MS = 5 * 60 * 1000;

function authenticate(req) {
  const match = /^Bearer (\S+)$/.exec(req.headers.authorization || '');
  if (!match) return null;
  const hash = sha256(match[1]);
  const hit = keyCache.get(hash);
  if (hit && hit.until > Date.now()) return hit.principal;
  const row = db.prepare('SELECT * FROM api_keys WHERE key_hash = ? AND revoked_at IS NULL').get(hash);
  if (!row) return null;
  const principal = { key_id: row.id, shop_id: row.shop_id, scope: row.scope };
  keyCache.set(hash, { principal, until: Date.now() + KEY_CACHE_MS });
  return principal;
}

function requireScope(principal, needed) {
  if (SCOPE_RANK[principal.scope] < SCOPE_RANK[needed]) {
    throw new ApiError(403, 'insufficient_scope', `This needs a ${needed} key`);
  }
}

// Fixed window per key, kept in the database so that a reset clears it.
function countRequest(principal) {
  const t = Date.now();
  const row = db.prepare('SELECT * FROM rate_limits WHERE key_id = ?').get(principal.key_id);
  const fresh = !row || t >= row.window_start + config.rateWindowMs;
  const windowStart = fresh ? t : row.window_start;
  const count = fresh ? 1 : row.count + 1;
  db.prepare(`INSERT INTO rate_limits (key_id, window_start, count) VALUES (?, ?, ?)
    ON CONFLICT(key_id) DO UPDATE SET window_start = excluded.window_start, count = excluded.count`)
    .run(principal.key_id, windowStart, count);
  const reset = Math.ceil((windowStart + config.rateWindowMs) / 1000);
  return {
    limited: count > config.rateLimit,
    retryAfter: Math.max(1, reset - Math.floor(t / 1000)),
    headers: {
      'X-RateLimit-Limit': String(config.rateLimit),
      'X-RateLimit-Remaining': String(Math.max(0, config.rateLimit - count)),
      'X-RateLimit-Reset': String(reset),
    },
  };
}

// ---- shop and API keys -------------------------------------------------------
function shopView(shop, principal) {
  const out = { id: shop.id, name: shop.name, tax_rate_bps: shop.tax_rate_bps, webhook_url: shop.webhook_url };
  if (principal.scope === 'admin') out.webhook_secret = shop.webhook_secret;
  return out;
}

function updateShop(shop, body) {
  const name = body.name === undefined ? shop.name : body.name;
  if (typeof name !== 'string' || !name.trim() || name.trim().length > 80) {
    throw new ApiError(422, 'invalid_field', 'name must be 1 to 80 characters', { field: 'name' });
  }
  const rate = body.tax_rate_bps === undefined ? shop.tax_rate_bps : body.tax_rate_bps;
  if (!Number.isInteger(rate) || rate < 0 || rate > 3000) {
    throw new ApiError(422, 'invalid_field', 'tax_rate_bps must be a whole number from 0 to 3000', { field: 'tax_rate_bps' });
  }
  db.prepare('UPDATE shops SET name = ?, tax_rate_bps = ? WHERE id = ?').run(name.trim(), rate, shop.id);
}

const keyView = (k) => ({
  id: k.id, label: k.label, scope: k.scope, key_prefix: k.key_prefix, created_at: iso(k.created_at), revoked_at: iso(k.revoked_at),
});

function createKey(shop, body) {
  if (typeof body.label !== 'string' || !body.label.trim() || body.label.trim().length > 60) {
    throw new ApiError(422, 'invalid_field', 'label must be 1 to 60 characters', { field: 'label' });
  }
  if (!Object.hasOwn(SCOPE_RANK, body.scope)) {
    throw new ApiError(422, 'invalid_field', 'scope must be read, write or admin', { field: 'scope' });
  }
  const key = `sk_${body.scope}_${crypto.randomBytes(12).toString('hex')}`;
  const result = db.prepare('INSERT INTO api_keys (shop_id, label, scope, key_hash, key_prefix, created_at) VALUES (?, ?, ?, ?, ?, ?)')
    .run(shop.id, body.label.trim(), body.scope, sha256(key), key.slice(0, 12), now());
  return { ...keyView(db.prepare('SELECT * FROM api_keys WHERE id = ?').get(result.lastInsertRowid)), key };
}

function revokeKey(shop, principal, id) {
  const row = db.prepare('SELECT * FROM api_keys WHERE id = ? AND shop_id = ?').get(id, shop.id);
  if (!row) throw new ApiError(404, 'key_not_found', 'API key not found');
  if (row.id === principal.key_id) throw new ApiError(409, 'cannot_revoke_self', 'A key cannot revoke itself');
  if (row.revoked_at !== null) throw new ApiError(409, 'invalid_state', 'This key is already revoked');
  const t = now();
  db.prepare('UPDATE api_keys SET revoked_at = ? WHERE id = ?').run(t, row.id);
  return { id: row.id, revoked_at: iso(t) };
}

// ---- docs and health ----------------------------------------------------------
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function docsPage(ctx) {
  const spec = JSON.parse(fs.readFileSync(OPENAPI_FILE, 'utf8'));
  const rows = [];
  for (const [route, operations] of Object.entries(spec.paths)) {
    for (const [method, op] of Object.entries(operations)) {
      rows.push(`<tr><td>${method.toUpperCase()}</td><td><code>${esc(route)}</code></td><td>${esc(op.summary || '')}</td></tr>`);
    }
  }
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>${esc(spec.info.title)} API</title>
<style>body{font-family:system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}td{padding:.2rem .6rem;border-bottom:1px solid #ddd}</style>
</head><body><h1>${esc(spec.info.title)} API</h1><p>${esc(spec.info.description)}</p>
<p>Send <code>Authorization: Bearer &lt;key&gt;</code> with every request under <code>/v1</code>.</p>
<p>Machine-readable description: <a href="/openapi.json">/openapi.json</a></p>
<table><thead><tr><th>Method</th><th>Path</th><th>What it does</th></tr></thead><tbody>
${rows.join('\n')}
</tbody></table></body></html>`;
  ctx.res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
  ctx.res.end(html);
}

function openapiFile(ctx) {
  ctx.res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
  ctx.res.end(fs.readFileSync(OPENAPI_FILE));
}

function health(ctx) {
  const beat = getSetting('worker_heartbeat');
  const ago = beat === null ? null : Date.now() - Number(beat);
  const alive = ago !== null && ago <= Math.max(5000, 5 * config.workerIntervalMs);
  ctx.send(200, { ok: true, worker: { alive, last_tick_ms_ago: ago } });
}

function clock(ctx) {
  if (ctx.req.method === 'POST') {
    const { body } = ctx;
    if (body.reset === true) setSetting('clock_offset_ms', 0);
    else if (typeof body.advance_minutes === 'number' && Number.isFinite(body.advance_minutes) && body.advance_minutes > 0) {
      setSetting('clock_offset_ms', Number(getSetting('clock_offset_ms') || 0) + Math.round(body.advance_minutes * 60000));
    } else {
      throw new ApiError(422, 'invalid_field', 'send {"advance_minutes": n} with n above 0, or {"reset": true}', { field: 'advance_minutes' });
    }
  }
  ctx.send(200, { offset_ms: Number(getSetting('clock_offset_ms') || 0), now: iso(now()) });
}

// ---- routes -------------------------------------------------------------------
const routes = [];
function route(method, pattern, scope, handler, options = {}) {
  const source = pattern.replace(/:(\w+)/g, (_, name) => (name === 'id' ? '(?<id>\\d+)' : `(?<${name}>[^/]+)`));
  routes.push({ method, regex: new RegExp(`^${source}$`), scope, handler, raw: Boolean(options.raw) });
}

route('GET', '/health', null, health);
route('GET', '/docs', null, docsPage);
route('GET', '/docs/openapi.json', null, openapiFile);

route('GET', '/v1/shop', 'read', (ctx) => ctx.send(200, shopView(ctx.shop, ctx.principal)));
route('PATCH', '/v1/shop', 'admin', (ctx) => {
  updateShop(ctx.shop, ctx.body);
  ctx.send(200, shopView(getShop(ctx.shop.id), ctx.principal));
});
route('PUT', '/v1/shop/webhook', 'admin', (ctx) => {
  webhooks.setWebhookUrl(ctx.shop, ctx.body);
  ctx.send(200, shopView(getShop(ctx.shop.id), ctx.principal));
});
route('POST', '/v1/shop/webhook/rotate', 'admin', (ctx) => ctx.send(200, { webhook_secret: webhooks.rotateSecret(ctx.shop) }));
route('GET', '/v1/webhook-deliveries', 'admin', (ctx) => ctx.send(200, webhooks.listDeliveries(ctx.shop, ctx.query)));
route('POST', '/v1/webhook-deliveries/:id/retry', 'admin', (ctx) => ctx.send(200, webhooks.retryDelivery(ctx.shop, ctx.params.id)));

route('GET', '/v1/api-keys', 'admin', (ctx) => ctx.send(200, paginate(db, {
  select: 't.*', from: 'api_keys t', where: ['t.shop_id = ?'], args: [ctx.shop.id],
  limit: parseLimit(ctx.query.limit), cursor: ctx.query.cursor, map: keyView,
})));
route('POST', '/v1/api-keys', 'admin', (ctx) => ctx.send(201, createKey(ctx.shop, ctx.body)));
route('DELETE', '/v1/api-keys/:id', 'admin', (ctx) => ctx.send(200, revokeKey(ctx.shop, ctx.principal, ctx.params.id)));

route('GET', '/v1/products', 'read', (ctx) => ctx.send(200, products.listProducts(ctx.shop, ctx.query)));
route('POST', '/v1/products', 'write', (ctx) => ctx.send(201, products.createProduct(ctx.shop, ctx.body)));
route('GET', '/v1/products/:id', 'read', (ctx) => ctx.send(200, products.productView(products.getProduct(ctx.shop.id, ctx.params.id))));
route('PATCH', '/v1/products/:id', 'write', (ctx) => ctx.send(200, products.updateProduct(ctx.shop, ctx.params.id, ctx.body)));
route('POST', '/v1/products/:id/adjust', 'write', (ctx) => ctx.send(200, products.adjustStock(ctx.shop, ctx.params.id, ctx.body)));
route('DELETE', '/v1/products/:id', 'admin', (ctx) => {
  products.removeProduct(ctx.shop, ctx.params.id);
  ctx.send(204);
});

route('GET', '/v1/orders', 'read', (ctx) => ctx.send(200, orders.listOrders(ctx.shop, ctx.query)));
route('POST', '/v1/orders', 'write', (ctx) => {
  const { order, replayed } = orders.createOrder(ctx.shop, ctx.body, ctx.req.headers['idempotency-key']);
  ctx.send(replayed ? 200 : 201, order, replayed ? { 'Idempotent-Replayed': 'true' } : {});
});
route('GET', '/v1/orders/:id', 'read', (ctx) => {
  const order = orders.findOrder(ctx.params.id);
  if (!order) throw new ApiError(404, 'order_not_found', 'Order not found');
  ctx.send(200, orders.orderView(order));
});
route('POST', '/v1/orders/:id/pay', 'write', (ctx) => ctx.send(200, orders.payOrder(ctx.shop, ctx.params.id)));
route('POST', '/v1/orders/:id/cancel', 'write', (ctx) => ctx.send(200, orders.cancelOrder(ctx.shop, ctx.principal, ctx.params.id)));
route('GET', '/v1/reports/sales', 'read', (ctx) => ctx.send(200, orders.salesReport(ctx.shop, ctx.query)));

// Development tools: built-in webhook receivers and the clock.
route('GET', '/dev/hooks', null, (ctx) => ctx.send(200, { received: webhooks.receivedHooks(ctx.query.receiver) }));
route('POST', '/dev/hooks/:name', null, (ctx) => {
  const status = webhooks.receive(ctx.params.name, ctx.req.headers, ctx.raw);
  if (status === null) throw new ApiError(404, 'not_found', 'No such receiver');
  ctx.send(status, status === 200 ? { ok: true } : { error: { code: 'unavailable', message: 'Receiver unavailable' } });
});
route('GET', '/dev/clock', null, clock);
route('POST', '/dev/clock', null, clock);

// ---- request handling ---------------------------------------------------------
function readRaw(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on('data', (chunk) => chunks.push(chunk));
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

function parseBody(raw) {
  if (!raw.trim()) return {};
  let body;
  try { body = JSON.parse(raw); } catch { body = undefined; }
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    throw new ApiError(400, 'invalid_json', 'The body must be a JSON object');
  }
  return body;
}

function sendJson(res, status, data, headers = {}) {
  if (data === undefined) {
    res.writeHead(status, headers);
    return res.end();
  }
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', ...headers });
  return res.end(JSON.stringify(data));
}

async function handle(req, res) {
  const url = new URL(req.url, 'http://localhost');
  const raw = await readRaw(req);
  const ctx = {
    req, res, raw, principal: null, shop: null, params: {}, body: {},
    query: Object.fromEntries(url.searchParams),
    send: (status, data, headers) => sendJson(res, status, data, headers),
  };
  if (url.pathname === '/v1' || url.pathname.startsWith('/v1/')) {
    ctx.principal = authenticate(req);
    if (!ctx.principal) throw new ApiError(401, 'invalid_api_key', 'Send a valid key as Authorization: Bearer <key>');
    const limit = countRequest(ctx.principal);
    for (const [name, value] of Object.entries(limit.headers)) res.setHeader(name, value);
    if (limit.limited) {
      res.setHeader('Retry-After', String(limit.retryAfter));
      throw new ApiError(429, 'rate_limited', 'Too many requests; try again later');
    }
    ctx.shop = getShop(ctx.principal.shop_id);
  }
  let found = null;
  for (const r of routes) {
    const match = r.method === req.method ? r.regex.exec(url.pathname) : null;
    if (match) {
      found = r;
      for (const [name, value] of Object.entries(match.groups || {})) ctx.params[name] = name === 'id' ? Number(value) : value;
      break;
    }
  }
  if (!found) throw new ApiError(404, 'not_found', 'No such endpoint');
  if (found.scope) requireScope(ctx.principal, found.scope);
  if (!found.raw && BODY_METHODS.includes(req.method)) ctx.body = parseBody(raw);
  await found.handler(ctx);
}

const server = http.createServer((req, res) => {
  handle(req, res).catch((err) => {
    if (err instanceof ApiError) {
      return sendJson(res, err.status, { error: { code: err.code, message: err.message, ...err.extra } });
    }
    console.error(`[error] ${req.method} ${req.url}: ${err.stack}`);
    return sendJson(res, 500, { error: { code: 'internal_error', message: 'Internal error' } });
  });
});

server.listen(config.port, () => console.log(`Stockroom API on http://localhost:${config.port}`));
