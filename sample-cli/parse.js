'use strict';

const HEADERS = {
  bank: ['date', 'description', 'amount'],
  card: ['transaction date', 'post date', 'description', 'debit', 'credit'],
  eu: ['datum', 'beschreibung', 'betrag'],
};
const FORMATS = Object.keys(HEADERS);

function isoDate(year, month, day) {
  const date = new Date(Date.UTC(year, month - 1, day));
  if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1 || date.getUTCDate() !== day) return null;
  return date.toISOString().slice(0, 10);
}

function parseDate(text, dateFormat = 'mdy') {
  const s = String(text ?? '').trim();
  let match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
  if (match) return isoDate(Number(match[1]), Number(match[2]), Number(match[3]));
  match = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(s);
  if (match) {
    const [first, second, year] = match.slice(1).map(Number);
    return dateFormat === 'dmy' ? isoDate(year, second, first) : isoDate(year, first, second);
  }
  match = /^(\d{1,2})\.(\d{1,2})\.(\d{4})$/.exec(s);
  if (match) return isoDate(Number(match[3]), Number(match[2]), Number(match[1]));
  return null;
}

function parseAmount(text, locale) {
  let s = String(text ?? '').replace(/[\s$€£]/g, '');
  if (s === '') return null;
  let negative = false;
  if (/^\(.*\)$/.test(s)) { negative = true; s = s.slice(1, -1); }
  if (s.startsWith('-')) { negative = true; s = s.slice(1); }
  else if (s.endsWith('-')) { negative = true; s = s.slice(0, -1); }
  s = locale === 'de-DE' ? s.replace(',', '.') : s.replace(/,/g, '');
  if (!/^[\d.]+$/.test(s)) return null;
  const cents = Math.round(Number.parseFloat(s) * 100);
  if (Number.isNaN(cents)) return null;
  return negative ? -cents : cents;
}

function detectFormat(headerCells) {
  const cells = headerCells.map((cell) => String(cell).trim().toLowerCase());
  if (HEADERS.bank.every((name, i) => cells[i] === name)) return 'bank';
  if (cells.length === HEADERS.card.length && HEADERS.card.every((name, i) => cells[i] === name)) return 'card';
  if (HEADERS.eu.every((name, i) => cells[i] === name)) return 'eu';
  return null;
}

function mapBankRow(record, opts) {
  const date = parseDate(record[0], opts.dateFormat);
  const description = String(record[1] ?? '').trim();
  const amount = parseAmount(record[2], opts.locale);
  if (!date || !description || amount === null) return null;
  return { date, description, amount_cents: amount };
}

function mapCardRow(record, opts) {
  const date = parseDate(record[0], opts.dateFormat);
  const description = String(record[2] ?? '').trim();
  const out = parseAmount(record[3], opts.locale);
  const inn = parseAmount(record[4], opts.locale);
  if (!date || !description || (out === null && inn === null)) return null;
  return { date, description, amount_cents: out !== null ? -out : -inn };
}

function mapEuRow(record, opts) {
  const date = parseDate(record[0], opts.dateFormat);
  const description = String(record[1] ?? '').trim();
  const amount = parseAmount(record[2], opts.locale);
  if (!date || !description || amount === null) return null;
  return { date, description, amount_cents: amount };
}

const MAPPERS = { bank: mapBankRow, card: mapCardRow, eu: mapEuRow };

function mapRows(records, format, opts) {
  const rows = [];
  const errors = [];
  for (const [index, record] of records.slice(1).entries()) {
    if (record.every((cell) => cell.trim() === '')) continue;
    const row = MAPPERS[format](record, opts);
    if (!row) continue;
    rows.push({ ...row, line: index + 2 });
  }
  return { rows, errors };
}

module.exports = { FORMATS, parseDate, parseAmount, detectFormat, mapRows };
