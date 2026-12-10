const test = require('node:test');
const assert = require('node:assert');
const { ApiError, encodeCursor, decodeCursor, parseLimit, taxFor, sign, isEmail } = require('../lib');

test('cursors round trip', () => {
  assert.strictEqual(decodeCursor(encodeCursor(42)), 42);
});

test('a bad cursor is refused', () => {
  assert.throws(() => decodeCursor('zzz'), (err) => err instanceof ApiError && err.code === 'invalid_cursor');
});

test('limit defaults to 20 and stays within 1 to 100', () => {
  assert.strictEqual(parseLimit(undefined), 20);
  assert.strictEqual(parseLimit('100'), 100);
  assert.throws(() => parseLimit('0'), (err) => err.code === 'invalid_limit');
});

test('tax rounds half up', () => {
  assert.strictEqual(taxFor([{ quantity: 1, unit_price_cents: 1000 }], 825), 83);
});

test('signatures carry the time and an HMAC', () => {
  assert.match(sign('whsec_test', 1700000000, '{}'), /^t=1700000000,v1=[0-9a-f]{64}$/);
});

test('email validation', () => {
  assert.ok(isEmail('ada@reader.test'));
  assert.ok(!isEmail('ada at reader'));
  assert.ok(!isEmail(''));
});
