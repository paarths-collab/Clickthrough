const { db, now, tx } = require('./db');
const { ApiError, iso, paginate, parseLimit } = require('./lib');
const { emit } = require('./webhooks');

const SKU_PATTERN = /^[A-Za-z0-9_-]{1,40}$/;

function productView(row) {
  return {
    id: row.id,
    sku: row.sku,
    name: row.name,
    price_cents: row.price_cents,
    on_hand: row.on_hand,
    reserved: row.reserved,
    available: row.on_hand - row.reserved,
    low_stock_threshold: row.low_stock_threshold,
    active: Boolean(row.active),
    created_at: iso(row.created_at),
    updated_at: iso(row.updated_at),
  };
}

function getProduct(shopId, id) {
  const row = db.prepare('SELECT * FROM products WHERE id = ? AND shop_id = ? AND deleted_at IS NULL').get(id, shopId);
  if (!row) throw new ApiError(404, 'product_not_found', 'Product not found');
  return row;
}

function validateProduct(body, { partial }) {
  const out = {};
  if (!partial || body.name !== undefined) {
    if (typeof body.name !== 'string' || !body.name.trim() || body.name.trim().length > 120) {
      throw new ApiError(422, 'invalid_field', 'name must be 1 to 120 characters', { field: 'name' });
    }
    out.name = body.name.trim();
  }
  if (!partial || body.price_cents !== undefined) {
    if (typeof body.price_cents !== 'number' || body.price_cents < 0 || body.price_cents > 10000000) {
      throw new ApiError(422, 'invalid_field', 'price_cents must be a whole number of cents', { field: 'price_cents' });
    }
    out.price_cents = body.price_cents;
  }
  if (body.low_stock_threshold !== undefined) {
    if (!Number.isInteger(body.low_stock_threshold) || body.low_stock_threshold < 0 || body.low_stock_threshold > 1000000) {
      throw new ApiError(422, 'invalid_field', 'low_stock_threshold must be a whole number', { field: 'low_stock_threshold' });
    }
    out.low_stock_threshold = body.low_stock_threshold;
  }
  return out;
}

function createProduct(shop, body) {
  if (typeof body.sku !== 'string' || !SKU_PATTERN.test(body.sku.trim())) {
    throw new ApiError(422, 'invalid_field', 'sku must be 1 to 40 letters, digits, - or _', { field: 'sku' });
  }
  const sku = body.sku.trim().toUpperCase();
  const fields = validateProduct(body, { partial: false });
  const onHand = body.on_hand === undefined ? 0 : body.on_hand;
  if (!Number.isInteger(onHand) || onHand < 0 || onHand > 1000000) {
    throw new ApiError(422, 'invalid_field', 'on_hand must be a whole number from 0 to 1000000', { field: 'on_hand' });
  }
  if (db.prepare('SELECT 1 FROM products WHERE shop_id = ? AND sku = ? AND deleted_at IS NULL').get(shop.id, sku)) {
    throw new ApiError(409, 'sku_taken', `${sku} is already used by another product`, { field: 'sku' });
  }
  const t = now();
  const id = tx(() => {
    const result = db.prepare(`INSERT INTO products (shop_id, sku, name, price_cents, on_hand, reserved, low_stock_threshold, active, created_at, updated_at)
      VALUES (?, ?, ?, ?, ?, 0, ?, 1, ?, ?)`)
      .run(shop.id, sku, fields.name, fields.price_cents, onHand, fields.low_stock_threshold ?? 5, t, t);
    const productId = Number(result.lastInsertRowid);
    if (onHand > 0) {
      db.prepare("INSERT INTO stock_moves (product_id, delta, reason, order_id, created_at) VALUES (?, ?, 'initial', NULL, ?)")
        .run(productId, onHand, t);
    }
    return productId;
  });
  return productView(getProduct(shop.id, id));
}

function listProducts(shop, query) {
  const where = ['t.shop_id = ?', 't.deleted_at IS NULL'];
  const args = [shop.id];
  if (query.include_inactive !== 'true') where.push('t.active = 1');
  if (query.q) {
    where.push('(t.name LIKE ? OR t.sku LIKE ?)');
    args.push(`%${query.q}%`, `%${query.q}%`);
  }
  if (query.low_stock === 'true') where.push('(t.on_hand - t.reserved) < t.low_stock_threshold');
  return paginate(db, { select: 't.*', from: 'products t', where, args, limit: parseLimit(query.limit),
    cursor: query.cursor, map: productView });
}

function updateProduct(shop, id, body) {
  const row = getProduct(shop.id, id);
  const next = validateProduct(body, { partial: true });
  if (body.active !== undefined && typeof body.active !== 'boolean') {
    throw new ApiError(422, 'invalid_field', 'active must be true or false', { field: 'active' });
  }
  const active = body.active ? 1 : row.active;
  db.prepare('UPDATE products SET name = ?, price_cents = ?, low_stock_threshold = ?, active = ?, updated_at = ? WHERE id = ?')
    .run(next.name ?? row.name, next.price_cents ?? row.price_cents,
      next.low_stock_threshold ?? row.low_stock_threshold, active, now(), row.id);
  return productView(getProduct(shop.id, id));
}

function emitLowStock(shopId, before, after) {
  const was = before.on_hand - before.reserved;
  const is = after.on_hand - after.reserved;
  if (was > after.low_stock_threshold && is <= after.low_stock_threshold) {
    emit(shopId, 'stock.low', {
      product_id: after.id, sku: after.sku, name: after.name, available: is, low_stock_threshold: after.low_stock_threshold,
    });
  }
}

function adjustStock(shop, id, body) {
  const before = getProduct(shop.id, id);
  const { delta } = body;
  if (!Number.isInteger(delta) || delta === 0 || Math.abs(delta) > 1000000) {
    throw new ApiError(422, 'invalid_field', 'delta must be a whole number other than 0', { field: 'delta' });
  }
  if (typeof body.reason !== 'string' || !body.reason.trim() || body.reason.trim().length > 200) {
    throw new ApiError(422, 'invalid_field', 'reason must be 1 to 200 characters', { field: 'reason' });
  }
  if (before.on_hand + delta < before.reserved) {
    throw new ApiError(409, 'below_reserved', `Stock cannot drop below the ${before.reserved} held by orders`);
  }
  const t = now();
  tx(() => {
    db.prepare('UPDATE products SET on_hand = on_hand + ?, updated_at = ? WHERE id = ?').run(delta, t, before.id);
    db.prepare('INSERT INTO stock_moves (product_id, delta, reason, order_id, created_at) VALUES (?, ?, ?, NULL, ?)')
      .run(before.id, delta, body.reason.trim(), t);
  });
  const after = getProduct(shop.id, id);
  emitLowStock(shop.id, before, after);
  return productView(after);
}

function removeProduct(shop, id) {
  const product = getProduct(shop.id, id);
  db.prepare('UPDATE products SET deleted_at = ?, updated_at = ? WHERE id = ?').run(now(), now(), product.id);
}

module.exports = {
  productView, getProduct, validateProduct, createProduct, listProducts, updateProduct, adjustStock, removeProduct,
  emitLowStock,
};
