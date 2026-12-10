const config = require('./config');
const { db, now, tx } = require('./db');
const { DAY, ApiError, iso, paginate, parseLimit, taxFor, sha256, isEmail, parseDay } = require('./lib');
const { emitLowStock } = require('./products');
const { emit } = require('./webhooks');

const STATUSES = ['pending', 'paid', 'cancelled', 'expired'];

const orderItems = (orderId) => db.prepare('SELECT * FROM order_items WHERE order_id = ? ORDER BY id').all(orderId);
const findOrder = (id) => db.prepare('SELECT * FROM orders WHERE id = ?').get(id);
const productRow = (id) => db.prepare('SELECT * FROM products WHERE id = ?').get(id);

function getOrder(shopId, id) {
  const order = findOrder(id);
  if (!order || order.shop_id !== shopId) throw new ApiError(404, 'order_not_found', 'Order not found');
  return order;
}

function orderView(order) {
  return {
    id: order.id,
    status: order.status,
    customer_email: order.customer_email,
    items: orderItems(order.id).map((item) => ({
      product_id: item.product_id,
      sku: item.sku,
      name: item.name,
      quantity: item.quantity,
      unit_price_cents: item.unit_price_cents,
      line_total_cents: item.quantity * item.unit_price_cents,
    })),
    subtotal_cents: order.subtotal_cents,
    tax_cents: order.tax_cents,
    total_cents: order.total_cents,
    refunded_cents: order.refunded_cents,
    created_at: iso(order.created_at),
    expires_at: iso(order.expires_at),
    paid_at: iso(order.paid_at),
    cancelled_at: iso(order.cancelled_at),
  };
}

function parseLines(items) {
  if (!Array.isArray(items) || items.length < 1 || items.length > 50) {
    throw new ApiError(422, 'invalid_items', 'items must be a list of 1 to 50 lines');
  }
  return items.map((line) => {
    const hasSku = line && line.sku !== undefined;
    const hasId = line && line.product_id !== undefined;
    if (!line || typeof line !== 'object' || hasSku === hasId
      || (hasSku && typeof line.sku !== 'string') || (hasId && !Number.isInteger(line.product_id))) {
      throw new ApiError(422, 'invalid_items', 'each line needs exactly one of sku and product_id');
    }
    if (!line.quantity || !Number.isInteger(line.quantity) || line.quantity > 1000) {
      throw new ApiError(422, 'invalid_quantity', 'quantity must be a whole number from 1 to 1000');
    }
    return line;
  });
}

function resolveLine(shopId, line) {
  let product;
  if (line.sku !== undefined) {
    product = db.prepare('SELECT * FROM products WHERE shop_id = ? AND upper(sku) = upper(?) AND deleted_at IS NULL')
      .get(shopId, line.sku.trim());
  } else {
    product = db.prepare('SELECT * FROM products WHERE id = ? AND deleted_at IS NULL').get(line.product_id);
    if (!product) throw new ApiError(422, 'unknown_product', `No product ${line.product_id}`);
  }
  if (!product.active) throw new ApiError(409, 'product_inactive', `${product.sku} is not active`);
  return product;
}

function findIdempotent(shopId, key) {
  return db.prepare('SELECT * FROM idempotency_keys WHERE key = ?').get(key);
}

function createOrder(shop, body, idempotencyKey) {
  const email = typeof body.customer_email === 'string' ? body.customer_email.trim().toLowerCase() : '';
  if (!isEmail(email)) {
    throw new ApiError(422, 'invalid_field', 'customer_email must be an email address', { field: 'customer_email' });
  }
  const lines = parseLines(body.items);
  let requestHash = null;
  if (idempotencyKey !== undefined) {
    if (idempotencyKey.length < 1 || idempotencyKey.length > 100) {
      throw new ApiError(422, 'invalid_field', 'Idempotency-Key must be 1 to 100 characters', { field: 'idempotency_key' });
    }
    requestHash = sha256(JSON.stringify(body));
    const stored = findIdempotent(shop.id, idempotencyKey);
    if (stored) {
      if (stored.request_hash !== requestHash) {
        throw new ApiError(422, 'idempotency_key_reused', 'This Idempotency-Key was used with a different request');
      }
      return { order: orderView(findOrder(stored.order_id)), replayed: true };
    }
  }
  const resolved = lines.map((line) => ({ product: resolveLine(shop.id, line), quantity: line.quantity }));
  const short = [];
  for (const line of resolved) {
    const available = line.product.on_hand - line.product.reserved;
    if (line.quantity > available) short.push({ sku: line.product.sku, requested: line.quantity, available });
  }
  if (short.length) {
    throw new ApiError(409, 'insufficient_stock', 'Not enough stock for every line', { details: short });
  }
  const items = resolved.map(({ product, quantity }) => ({
    product_id: product.id, sku: product.sku, name: product.name, quantity, unit_price_cents: product.price_cents,
  }));
  const subtotal = items.reduce((sum, item) => sum + item.quantity * item.unit_price_cents, 0);
  const tax = taxFor(items, shop.tax_rate_bps);
  const before = new Map(resolved.map(({ product }) => [product.id, product]));
  const t = now();
  const orderId = tx(() => {
    const result = db.prepare(`INSERT INTO orders (shop_id, customer_email, status, subtotal_cents, tax_cents, total_cents, created_at, expires_at)
      VALUES (?, ?, 'pending', ?, ?, ?, ?, ?)`)
      .run(shop.id, email, subtotal, tax, subtotal + tax, t, t + Math.round(config.orderTtlMinutes * 60 * 1000));
    const id = Number(result.lastInsertRowid);
    for (const item of items) {
      db.prepare('INSERT INTO order_items (order_id, product_id, sku, name, quantity, unit_price_cents) VALUES (?, ?, ?, ?, ?, ?)')
        .run(id, item.product_id, item.sku, item.name, item.quantity, item.unit_price_cents);
      db.prepare('UPDATE products SET reserved = reserved + ?, updated_at = ? WHERE id = ?').run(item.quantity, t, item.product_id);
    }
    if (requestHash) {
      db.prepare('INSERT INTO idempotency_keys (shop_id, key, request_hash, order_id, created_at) VALUES (?, ?, ?, ?, ?)')
        .run(shop.id, idempotencyKey, requestHash, id, t);
    }
    return id;
  });
  emitOrderEvent(shop.id, 'order.created', orderId);
  for (const product of before.values()) emitLowStock(shop.id, product, productRow(product.id));
  return { order: orderView(findOrder(orderId)), replayed: false };
}

function payOrder(shop, id) {
  const order = getOrder(shop.id, id);
  if (order.status !== 'pending') throw new ApiError(409, 'invalid_state', `Order is ${order.status}`);
  const t = now();
  tx(() => {
    db.prepare("UPDATE orders SET status = 'paid', paid_at = ? WHERE id = ?").run(t, order.id);
    for (const item of orderItems(order.id)) {
      db.prepare('UPDATE products SET on_hand = on_hand - ?, updated_at = ? WHERE id = ?')
        .run(item.quantity, t, item.product_id);
      db.prepare("INSERT INTO stock_moves (product_id, delta, reason, order_id, created_at) VALUES (?, ?, 'sale', ?, ?)")
        .run(item.product_id, -item.quantity, order.id, t);
    }
  });
  emitOrderEvent(shop.id, 'order.paid', order.id);
  return orderView(findOrder(order.id));
}

function cancelOrder(shop, principal, id) {
  const order = getOrder(shop.id, id);
  if (order.status === 'paid' && principal.scope !== 'admin') {
    throw new ApiError(403, 'insufficient_scope', 'Cancelling a paid order needs an admin key');
  }
  if (order.status !== 'pending' && order.status !== 'paid') {
    throw new ApiError(409, 'invalid_state', `Order is ${order.status}`);
  }
  const t = now();
  tx(() => {
    const items = orderItems(order.id);
    if (order.status === 'pending') releaseStock(items);
    else restockItems(items, order.id, t);
    db.prepare("UPDATE orders SET status = 'cancelled', cancelled_at = ?, refunded_cents = ? WHERE id = ?")
      .run(t, order.status === 'paid' ? order.total_cents : 0, order.id);
  });
  emitOrderEvent(shop.id, 'order.cancelled', order.id);
  return orderView(findOrder(order.id));
}

function releaseStock(items) {
  const t = now();
  for (const item of items) {
    const product = db.prepare('SELECT id FROM products WHERE id = ? AND deleted_at IS NULL').get(item.product_id);
    db.prepare('UPDATE products SET reserved = reserved - ?, updated_at = ? WHERE id = ?').run(item.quantity, t, product.id);
  }
}

function restockItems(items, orderId, t) {
  for (const item of items) {
    db.prepare('UPDATE products SET on_hand = on_hand + ?, updated_at = ? WHERE id = ?').run(item.quantity, t, item.product_id);
    db.prepare("INSERT INTO stock_moves (product_id, delta, reason, order_id, created_at) VALUES (?, ?, 'order_cancelled', ?, ?)")
      .run(item.product_id, item.quantity, orderId, t);
  }
}

function expireOverdue() {
  const overdue = db.prepare("SELECT * FROM orders WHERE status = 'pending' AND expires_at <= ? ORDER BY id").all(now());
  for (const order of overdue) {
    const line = db.prepare('SELECT product_id, quantity FROM order_items WHERE order_id = ?').get(order.id);
    tx(() => {
      db.prepare("UPDATE orders SET status = 'expired' WHERE id = ?").run(order.id);
      releaseStock([line]);
    });
    emitOrderEvent(order.shop_id, 'order.expired', order.id);
  }
  return overdue.length;
}

function emitOrderEvent(shopId, type, orderId) {
  emit(shopId, type, orderView(findOrder(orderId)));
}

function listOrders(shop, query) {
  const where = ['t.shop_id = ?'];
  const args = [shop.id];
  if (query.status !== undefined) {
    if (!STATUSES.includes(query.status)) {
      throw new ApiError(422, 'invalid_field', `status must be one of ${STATUSES.join(', ')}`, { field: 'status' });
    }
    where.push('t.status = ?');
    args.push(query.status);
  }
  if (query.customer_email) {
    where.push('lower(t.customer_email) = lower(?)');
    args.push(query.customer_email.trim());
  }
  if (query.created_from !== undefined) {
    where.push('t.created_at >= ?');
    args.push(parseDay(query.created_from, 'created_from'));
  }
  if (query.created_to !== undefined) {
    where.push('t.created_at < ?');
    args.push(parseDay(query.created_to, 'created_to') + DAY);
  }
  return paginate(db, { select: 't.*', from: 'orders t', where, args, limit: parseLimit(query.limit),
    cursor: query.cursor, map: orderView });
}

function salesReport(shop, query) {
  const from = parseDay(query.from, 'from');
  const to = parseDay(query.to, 'to');
  if (to < from || (to - from) / DAY > 365) {
    throw new ApiError(422, 'invalid_date', 'from must not be after to, and the range is at most 366 days');
  }
  const orders = db.prepare("SELECT * FROM orders WHERE shop_id = ? AND status = 'paid' AND paid_at >= ? AND paid_at < ? ORDER BY id")
    .all(shop.id, from, to);
  const days = [];
  for (let day = from; day <= to; day += DAY) {
    const paid = orders.filter((o) => o.paid_at >= day && o.paid_at < day + DAY);
    days.push({
      date: new Date(day).toISOString().slice(0, 10),
      orders: paid.length,
      revenue_cents: paid.reduce((sum, o) => sum + o.total_cents, 0),
    });
  }
  return {
    from: query.from,
    to: query.to,
    orders: orders.length,
    subtotal_cents: orders.reduce((sum, o) => sum + o.subtotal_cents, 0),
    tax_cents: orders.reduce((sum, o) => sum + o.tax_cents, 0),
    revenue_cents: orders.reduce((sum, o) => sum + o.total_cents, 0),
    days,
  };
}

module.exports = {
  STATUSES, orderItems, findOrder, getOrder, orderView, createOrder, payOrder, cancelOrder, expireOverdue,
  listOrders, salesReport,
};
