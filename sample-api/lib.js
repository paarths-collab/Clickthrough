const crypto = require('node:crypto');

const DAY = 24 * 60 * 60 * 1000;

class ApiError extends Error {
  constructor(status, code, message, extra = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.extra = extra; // merged into the error body: field, details
  }
}

const iso = (ms) => (ms === null || ms === undefined ? null : new Date(ms).toISOString());

function encodeCursor(id) {
  return Buffer.from(`id:${id}`).toString('base64url');
}

function decodeCursor(text) {
  const match = /^id:(\d+)$/.exec(Buffer.from(String(text), 'base64url').toString());
  if (!match) throw new ApiError(422, 'invalid_cursor', 'cursor is not valid');
  return Number(match[1]);
}

function parseLimit(value) {
  if (value === undefined) return 20;
  const n = Number(value);
  if (!/^\d+$/.test(String(value)) || n < 1 || n > 100) {
    throw new ApiError(422, 'invalid_limit', 'limit must be a whole number from 1 to 100');
  }
  return n;
}

// One page of a list. `where` and `args` are the filters (columns are on alias t); rows come in id order.
function paginate(db, { select, from, where, args, limit, cursor, map }) {
  const conds = [...where];
  const params = [...args];
  if (cursor !== undefined) {
    conds.push('t.id > ?');
    params.push(decodeCursor(cursor));
  }
  const clause = conds.length ? `WHERE ${conds.join(' AND ')}` : '';
  const rows = db.prepare(`SELECT ${select} FROM ${from} ${clause} ORDER BY t.id LIMIT ?`).all(...params, limit + 1);
  const total = db.prepare(`SELECT COUNT(*) AS n FROM ${from} ${where.length ? `WHERE ${where.join(' AND ')}` : ''}`)
    .get(...args).n;
  const hasMore = rows.length > limit;
  const data = rows.map(map);
  return { data, has_more: hasMore, next_cursor: hasMore ? encodeCursor(rows[limit - 1].id) : null, total };
}

// Tax in cents for order lines at a rate in basis points (825 is 8.25 percent).
function taxFor(lines, bps) {
  return lines.reduce((sum, l) => sum + Math.round((l.quantity * l.unit_price_cents * bps) / 10000), 0);
}

const sha256 = (text) => crypto.createHash('sha256').update(text).digest('hex');

const isEmail = (v) => typeof v === 'string' && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v);

function sign(secret, seconds, body) {
  return `t=${seconds},v1=${crypto.createHmac('sha256', secret).update(`${seconds}.${body}`).digest('hex')}`;
}

// Checks an X-Stockroom-Signature header against the raw body.
function signatureMatches(secret, header, body) {
  const match = /^t=(\d+),v1=([0-9a-f]{64})$/.exec(String(header || ''));
  if (!match) return false;
  const expected = Buffer.from(sign(secret, match[1], body));
  const given = Buffer.from(String(header));
  return expected.length === given.length && crypto.timingSafeEqual(expected, given);
}

// 'YYYY-MM-DD' -> ms at 00:00 UTC, else ApiError 422 invalid_date
function parseDay(text, field) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(text))) {
    throw new ApiError(422, 'invalid_date', `${field} must be YYYY-MM-DD`, { field });
  }
  const ms = Date.parse(`${text}T00:00:00Z`);
  if (Number.isNaN(ms) || new Date(ms).toISOString().slice(0, 10) !== text) {
    throw new ApiError(422, 'invalid_date', `${field} is not a real date`, { field });
  }
  return ms;
}

module.exports = {
  DAY, ApiError, iso, encodeCursor, decodeCursor, parseLimit, paginate, taxFor, sha256, isEmail, sign,
  signatureMatches, parseDay,
};
