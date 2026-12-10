const test = require('node:test');
const assert = require('node:assert');
const { parseAmount, parseDate } = require('../parse');
const { parseCsv, csvField } = require('../csv');
const { formatMoney } = require('../format');

test('parseAmount reads en-US numbers', () => {
  assert.strictEqual(parseAmount('1,234.56', 'en-US'), 123456);
  assert.strictEqual(parseAmount('(45.20)', 'en-US'), -4520);
  assert.strictEqual(parseAmount('$12', 'en-US'), 1200);
  assert.strictEqual(parseAmount('45,20', 'de-DE'), 4520);
});

test('parseDate reads iso and slash dates', () => {
  assert.strictEqual(parseDate('2025-03-04', 'mdy'), '2025-03-04');
  assert.strictEqual(parseDate('03/04/2025', 'mdy'), '2025-03-04');
  assert.strictEqual(parseDate('03/04/2025', 'dmy'), '2025-04-03');
  assert.strictEqual(parseDate('02/30/2025', 'mdy'), null);
});

test('parseCsv handles quotes and a BOM', () => {
  const records = parseCsv('Date,Description,Amount\r\n03/01/2025,"A, ""B""",-1.00\r\n', ',');
  assert.deepStrictEqual(records, [['Date', 'Description', 'Amount'], ['03/01/2025', 'A, "B"', '-1.00']]);
  const withBom = '\uFEFFDatum;Beschreibung;Betrag\n';
  assert.deepStrictEqual(parseCsv(withBom, ';')[0], ['Datum', 'Beschreibung', 'Betrag']);
});

test('formatMoney groups thousands', () => {
  assert.strictEqual(formatMoney(123456, 'USD'), '$1,234.56');
  assert.strictEqual(formatMoney(-4520, 'USD'), '-$45.20');
  assert.strictEqual(formatMoney(4520, 'EUR'), '€45.20');
});

test('csvField doubles a quote', () => {
  assert.strictEqual(csvField('a"b'), '"a""b"');
});
