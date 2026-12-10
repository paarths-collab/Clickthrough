const crypto = require('node:crypto');
const config = require('./config');
const { db, now, getShop } = require('./db');
const { ApiError, iso, paginate, parseLimit, sign, signatureMatches } = require('./lib');

const DELIVERY_STATUSES = ['pending', 'delivered', 'failed'];
// Built-in development receivers and the shop whose secret each one checks.
const RECEIVERS = { harbor: 1, flaky: 2, down: null };

const secretFor = (shopId) => getShop(shopId).webhook_secret;

function emit(shopId, type, data) {
  const shop = getShop(shopId);
  if (!shop.webhook_url) return;
  const id = `evt_${crypto.randomBytes(8).toString('hex')}`;
  const t = now();
  const payload = JSON.stringify({ id, type, created_at: new Date(t).toISOString(), data });
  db.prepare("INSERT INTO webhook_deliveries (shop_id, event_id, event_type, payload, status, attempts, next_attempt_at, created_at) VALUES (?, ?, ?, ?, 'pending', 0, ?, ?)")
    .run(shopId, id, type, payload, t, t);
}

function markDelivered(d, attempts, status) {
  db.prepare("UPDATE webhook_deliveries SET status = 'delivered', attempts = ?, last_status = ?, last_error = NULL, delivered_at = ? WHERE id = ?")
    .run(attempts, status, now(), d.id);
}

function markFailed(d, attempts, status, error) {
  db.prepare("UPDATE webhook_deliveries SET status = 'failed', attempts = ?, last_status = ?, last_error = ? WHERE id = ?")
    .run(attempts, status, error, d.id);
}

function scheduleRetry(d, attempts, status, error) {
  const next = now() + config.webhookRetryBaseMs * 5 ** (attempts - 1);
  db.prepare("UPDATE webhook_deliveries SET status = 'pending', attempts = ?, last_status = ?, last_error = ?, next_attempt_at = ? WHERE id = ?")
    .run(attempts, status, error, next, d.id);
}

async function deliverDue() {
  const due = db.prepare("SELECT * FROM webhook_deliveries WHERE status = 'pending' AND next_attempt_at <= ? ORDER BY id LIMIT 20").all(now());
  for (const d of due) {
    const shop = getShop(d.shop_id);
    if (!shop || !shop.webhook_url) {
      markFailed(d, d.attempts, null, 'no webhook url');
      continue;
    }
    const seconds = Math.floor(now() / 1000);
    let status = null;
    let error = null;
    try {
      const res = await fetch(shop.webhook_url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Stockroom-Event': d.event_type,
          'X-Stockroom-Delivery': d.event_id,
          'X-Stockroom-Attempt': String(d.attempts + 1),
          'X-Stockroom-Signature': sign(secretFor(d.shop_id), seconds, d.payload),
        },
        body: d.payload,
        signal: AbortSignal.timeout(5000),
      });
      status = res.status;
    } catch (err) {
      error = err.message;
    }
    const attempts = d.attempts + 1;
    if (status !== null && status >= 200 && status < 300) markDelivered(d, attempts, status);
    else if (status !== null || attempts >= config.webhookMaxAttempts) markFailed(d, attempts, status, error);
    else scheduleRetry(d, attempts, status, error);
  }
  return due.length;
}

function deliveryView(d) {
  return {
    id: d.id,
    event_id: d.event_id,
    type: d.event_type,
    status: d.status,
    attempts: d.attempts,
    last_status: d.last_status,
    last_error: d.last_error,
    next_attempt_at: iso(d.next_attempt_at),
    created_at: iso(d.created_at),
    delivered_at: iso(d.delivered_at),
  };
}

function listDeliveries(shop, query) {
  const where = ['t.shop_id = ?'];
  const args = [shop.id];
  if (query.status !== undefined) {
    if (!DELIVERY_STATUSES.includes(query.status)) {
      throw new ApiError(422, 'invalid_field', 'status must be pending, delivered or failed', { field: 'status' });
    }
    where.push('t.status = ?');
    args.push(query.status);
  }
  return paginate(db, { select: 't.*', from: 'webhook_deliveries t', where, args, limit: parseLimit(query.limit),
    cursor: query.cursor, map: deliveryView });
}

function retryDelivery(shop, id) {
  const d = db.prepare('SELECT * FROM webhook_deliveries WHERE id = ? AND shop_id = ?').get(id, shop.id);
  if (!d) throw new ApiError(404, 'delivery_not_found', 'Delivery not found');
  if (d.status !== 'failed') throw new ApiError(409, 'invalid_state', `Delivery is ${d.status}`);
  db.prepare("UPDATE webhook_deliveries SET status = 'pending', attempts = 0, next_attempt_at = ? WHERE id = ?").run(now(), d.id);
  return deliveryView(db.prepare('SELECT * FROM webhook_deliveries WHERE id = ?').get(d.id));
}

function setWebhookUrl(shop, body) {
  const url = body.url;
  if (url !== null && (typeof url !== 'string' || !/^https?:\/\/\S+$/.test(url) || url.length > 2000)) {
    throw new ApiError(422, 'invalid_field', 'url must start with http:// or https://, or be null', { field: 'url' });
  }
  db.prepare('UPDATE shops SET webhook_url = ? WHERE id = ?').run(url, shop.id);
}

function rotateSecret(shop) {
  const secret = `whsec_${crypto.randomBytes(10).toString('hex')}`;
  db.prepare('UPDATE shops SET webhook_secret = ? WHERE id = ?').run(secret, shop.id);
  return secret;
}

// Development receivers: record every request and answer like a real endpoint would.
function receive(name, headers, raw) {
  if (!Object.hasOwn(RECEIVERS, name)) return null;
  const eventId = headers['x-stockroom-delivery'] || null;
  const shopId = RECEIVERS[name];
  let valid = null;
  if (shopId !== null) {
    const shop = getShop(shopId);
    valid = Boolean(shop) && signatureMatches(shop.webhook_secret, headers['x-stockroom-signature'], raw);
  }
  let status = 200;
  if (name === 'down') status = 503;
  if (name === 'flaky') {
    const earlier = db.prepare("SELECT COUNT(*) AS n FROM received_hooks WHERE receiver = 'flaky' AND event_id = ?").get(eventId).n;
    if (earlier < 2) status = 503;
  }
  db.prepare(`INSERT INTO received_hooks (receiver, event_id, type, attempt, signature_valid, responded, body, received_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)`)
    .run(name, eventId, headers['x-stockroom-event'] || null, Number(headers['x-stockroom-attempt']) || null,
      valid === null ? null : Number(valid), status, raw, now());
  return status;
}

function receivedHooks(receiver) {
  const rows = receiver
    ? db.prepare('SELECT * FROM received_hooks WHERE receiver = ? ORDER BY id').all(receiver)
    : db.prepare('SELECT * FROM received_hooks ORDER BY id').all();
  return rows.map((r) => {
    let body = null;
    try { body = JSON.parse(r.body); } catch { body = null; }
    return {
      id: r.id,
      receiver: r.receiver,
      event_id: r.event_id,
      type: r.type,
      attempt: r.attempt,
      signature_valid: r.signature_valid === null ? null : Boolean(r.signature_valid),
      responded: r.responded,
      body,
      received_at: iso(r.received_at),
    };
  });
}

module.exports = {
  emit, deliverDue, secretFor, listDeliveries, retryDelivery, setWebhookUrl, rotateSecret, receive, receivedHooks,
};
