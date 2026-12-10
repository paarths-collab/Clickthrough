// Puts the database back to a known state. Safe to run while the app is up.
const config = require('./config');
const { db, tx, TABLES } = require('./db');
const { sha256 } = require('./lib');

const MINUTE = 60 * 1000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

const shops = [
  ['harbor', 'Harbor Books', 825, '/dev/hooks/harbor', 'whsec_harbor_9d2f41c7e0'],
  ['juniper', 'Juniper Coffee', 0, '/dev/hooks/flaky', 'whsec_juniper_4b7a10c3e5'],
];

// shop, label, scope, key
const keys = [
  [1, 'storefront', 'read', 'sk_read_harbor_3f9a1c7e'],
  [1, 'till', 'write', 'sk_write_harbor_b52d80e4'],
  [1, 'owner', 'admin', 'sk_admin_harbor_71c4e9a6'],
  [2, 'dashboard', 'read', 'sk_read_juniper_c0d71a58'],
  [2, 'till', 'write', 'sk_write_juniper_5e08b3d1'],
  [2, 'owner', 'admin', 'sk_admin_juniper_a94f26c0'],
];

// shop, sku, name, price, on hand, reserved, low-stock threshold, active
const products = [
  [1, 'HB-NOVEL-01', 'Paperback: The Salt Road', 1299, 40, 0, 5, 1],
  [1, 'HB-NOVEL-02', 'Paperback: Quiet Harbour', 1199, 25, 0, 5, 1],
  [1, 'HB-ATLAS-01', 'World Atlas (hardcover)', 3450, 12, 0, 3, 1],
  [1, 'HB-NOTE-01', 'Pocket notebook', 1000, 60, 0, 10, 1],
  [1, 'HB-NOTE-02', 'Ruled notebook A5', 1000, 45, 0, 10, 1],
  [1, 'HB-PEN-01', 'Gel pen, black', 250, 200, 0, 20, 1],
  [1, 'HB-PEN-02', 'Gel pen, blue', 250, 18, 0, 20, 1],
  [1, 'HB-BAG-01', 'Canvas tote bag', 1800, 9, 2, 5, 1],
  [1, 'HB-LAMP-01', 'Reading lamp', 4200, 4, 0, 5, 1],
  [1, 'HB-MARK-01', 'Leather bookmark', 700, 10, 0, 10, 1],
  [1, 'HB-CARD-01', 'Gift card holder', 500, 0, 0, 5, 1],
  [1, 'HB-OLD-01', 'Calendar 2025', 900, 15, 0, 5, 0],
  [2, 'JC-BEAN-01', 'House blend 250g', 1450, 30, 0, 5, 1],
  [2, 'JC-BEAN-02', 'Dark roast 1kg', 4800, 10, 0, 3, 1],
  [2, 'JC-MUG-01', 'Enamel mug', 1600, 3, 0, 5, 1],
  [2, 'JC-FILTER-01', 'Paper filters x100', 550, 50, 0, 10, 1],
];

// shop, customer, status, age, lines [product id, quantity], subtotal, tax, total
const orders = [
  [1, 'ada@reader.test', 'paid', 5 * DAY, [[1, 2]], 2598, 214, 2812],
  [1, 'ben@reader.test', 'paid', 3 * DAY, [[3, 1], [6, 4]], 4450, 367, 4817],
  [1, 'cleo@reader.test', 'cancelled', 3 * DAY, [[2, 1]], 1199, 99, 1298],
  [1, 'ben@reader.test', 'expired', 2 * DAY, [[9, 1]], 4200, 347, 4547],
  [1, 'dina@reader.test', 'pending', 10 * MINUTE, [[8, 2]], 3600, 297, 3897],
  [1, 'ada@reader.test', 'paid', 1 * DAY, [[4, 3]], 3000, 248, 3248],
  [2, 'fay@beans.test', 'paid', 2 * DAY, [[13, 2]], 2900, 0, 2900],
];

const base = Date.now();
tx(() => {
  for (const table of TABLES) db.exec(`DELETE FROM ${table}`);
  db.exec('DELETE FROM sqlite_sequence');

  for (const [slug, name, rate, hook, secret] of shops) {
    db.prepare('INSERT INTO shops (slug, name, tax_rate_bps, webhook_url, webhook_secret, created_at) VALUES (?, ?, ?, ?, ?, ?)')
      .run(slug, name, rate, `${config.baseUrl}${hook}`, secret, base);
  }
  for (const [shop, label, scope, key] of keys) {
    db.prepare('INSERT INTO api_keys (shop_id, label, scope, key_hash, key_prefix, created_at) VALUES (?, ?, ?, ?, ?, ?)')
      .run(shop, label, scope, sha256(key), key.slice(0, 12), base);
  }
  // Stock sold by the paid orders below, so each product's movements add up to on_hand.
  const sold = new Map();
  for (const [, , status, , lines] of orders) {
    if (status !== 'paid') continue;
    for (const [productId, quantity] of lines) sold.set(productId, (sold.get(productId) || 0) + quantity);
  }
  const opened = base - Math.max(...orders.map((order) => order[3])) - DAY;
  for (const [shop, sku, name, price, onHand, reserved, threshold, active] of products) {
    const id = db.prepare(`INSERT INTO products (shop_id, sku, name, price_cents, on_hand, reserved, low_stock_threshold, active, created_at, updated_at)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`)
      .run(shop, sku, name, price, onHand, reserved, threshold, active, base, base).lastInsertRowid;
    const initial = onHand + (sold.get(Number(id)) || 0);
    if (initial > 0) {
      db.prepare("INSERT INTO stock_moves (product_id, delta, reason, order_id, created_at) VALUES (?, ?, 'initial', NULL, ?)")
        .run(id, initial, opened);
    }
  }
  for (const [shop, email, status, age, lines, subtotal, tax, total] of orders) {
    const created = base - age;
    const id = db.prepare(`INSERT INTO orders (shop_id, customer_email, status, subtotal_cents, tax_cents, total_cents, created_at, expires_at, paid_at, cancelled_at)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`)
      .run(shop, email, status, subtotal, tax, total, created, created + 30 * MINUTE,
        status === 'paid' ? created : null, status === 'cancelled' ? created + HOUR : null).lastInsertRowid;
    for (const [productId, quantity] of lines) {
      const product = products[productId - 1];
      db.prepare('INSERT INTO order_items (order_id, product_id, sku, name, quantity, unit_price_cents) VALUES (?, ?, ?, ?, ?, ?)')
        .run(id, productId, product[1], product[2], quantity, product[3]);
      if (status === 'paid') {
        db.prepare("INSERT INTO stock_moves (product_id, delta, reason, order_id, created_at) VALUES (?, ?, 'sale', ?, ?)")
          .run(productId, -quantity, id, created);
      }
    }
  }
});

console.log(`Seeded: ${shops.length} shops, ${keys.length} keys, ${products.length} products, ${orders.length} orders.`);
console.log('The API keys are listed in README.md.');
