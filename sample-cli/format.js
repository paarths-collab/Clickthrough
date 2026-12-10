'use strict';

class TallyError extends Error {
  constructor(code, message, hint = false) {
    super(message);
    this.code = code;
    this.hint = hint;
  }
}

const SYMBOLS = { USD: '$', EUR: '€', GBP: '£' };

function groupThousands(digits) {
  return digits.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

function formatMoney(cents, currency = 'USD') {
  const abs = Math.abs(cents);
  const text = `${groupThousands(String(Math.floor(abs / 100)))}.${String(abs % 100).padStart(2, '0')}`;
  const symbol = SYMBOLS[currency];
  const money = symbol ? `${symbol}${text}` : `${currency} ${text}`;
  return cents < 0 ? `-${money}` : money;
}

function plainAmount(cents) {
  const abs = Math.abs(cents);
  return `${cents < 0 ? '-' : ''}${Math.floor(abs / 100)}.${String(abs % 100).padStart(2, '0')}`;
}

function plural(n, word, many = `${word}s`) {
  return `${n} ${n === 1 ? word : many}`;
}

// Columns separated by two spaces, each padded to its widest cell.
function table(header, rows, right = []) {
  const all = [header, ...rows].map((row) => row.map((cell) => String(cell)));
  const widths = header.map((_, i) => Math.max(...all.map((row) => row[i].length)));
  return all.map((row) => row
    .map((cell, i) => (right.includes(i) ? cell.padStart(widths[i]) : cell.padEnd(widths[i])))
    .join('  ')
    .trimEnd()).join('\n');
}

function print(text) {
  process.stdout.write(`${text}\n`);
}

function printJson(value) {
  process.stdout.write(`${JSON.stringify(value, null, 2)}\n`);
}

module.exports = { TallyError, formatMoney, plainAmount, plural, table, print, printJson };
