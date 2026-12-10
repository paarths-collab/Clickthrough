const crypto = require('node:crypto');

function hashPassword(password) {
  const salt = crypto.randomBytes(16).toString('hex');
  const hash = crypto.scryptSync(password, salt, 32).toString('hex');
  return `${salt}:${hash}`;
}

function verifyPassword(password, stored) {
  if (!stored || !stored.includes(':')) return false;
  const [salt, hash] = stored.split(':');
  const candidate = crypto.scryptSync(password, salt, 32);
  return crypto.timingSafeEqual(Buffer.from(hash, 'hex'), candidate);
}

function isEmail(value) {
  return typeof value === 'string' && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value);
}

function newToken(bytes = 24) {
  return crypto.randomBytes(bytes).toString('hex');
}

// Dates are local calendar days written YYYY-MM-DD.
const DAYS = ['sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday'];
const pad = (n) => String(n).padStart(2, '0');

function localDate(ms) {
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function today() {
  return localDate(Date.now());
}

function isDate(value) {
  return typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value) && !Number.isNaN(Date.parse(`${value}T00:00:00Z`));
}

function addDays(date, n) {
  const [y, m, d] = date.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d + n)).toISOString().slice(0, 10);
}

function weekday(date) {
  const [y, m, d] = date.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d)).getUTCDay();
}

// Monday to Sunday around the given day.
function isoWeek(date) {
  const start = addDays(date, -((weekday(date) + 6) % 7));
  return { start, end: addDays(start, 6) };
}

// The next such weekday strictly after base: "friday" said on a Friday is a week later.
function nextWeekday(base, name) {
  const target = DAYS.indexOf(name);
  if (target < 0) return null;
  return addDays(base, ((target - weekday(base) + 7) % 7) || 7);
}

function resolveDate(text, base) {
  const iso = text.match(/\b(\d{4}-\d{2}-\d{2})\b/);
  if (iso) return iso[1];
  if (/\btomorrow\b/.test(text)) return addDays(base, 1);
  return base;
}

// A booking for today starts when it is made (or at 09:00 if that is later); any other day at 09:00.
function startsAt(date, madeAt) {
  const nine = new Date(`${date}T09:00:00`).getTime();
  return date === localDate(madeAt) ? Math.max(madeAt, nine) : nine;
}

const IT_WORDS = /^(monitors?|screens?|keyboards?|mouse|wifi|network|laptops?|docks?)\b/i;
function queueFor(text) {
  return IT_WORDS.test(text.trim()) ? 'it' : 'facilities';
}

const firstName = (name) => String(name).split(' ')[0];

module.exports = {
  hashPassword, verifyPassword, isEmail, newToken, DAYS, localDate, today, isDate, addDays, weekday, isoWeek,
  nextWeekday, resolveDate, startsAt, queueFor, firstName,
};
