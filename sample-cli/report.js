'use strict';
const { ledgerPath } = require('./config');
const { openLedger } = require('./db');
const { TallyError, formatMoney, table, print, printJson } = require('./format');

const MONTH_NAMES = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
  'October', 'November', 'December'];

// TALLY_TODAY=YYYY-MM-DD replaces the system date; null when it is not set or not a date.
function todayOverride() {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(process.env.TALLY_TODAY || '');
  if (!match) return null;
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  return date.getMonth() === Number(match[2]) - 1 ? date : null;
}

function today() {
  return todayOverride() || new Date();
}

function parseMonth(text) {
  const match = /^(\d{4})-(\d{2})$/.exec(text || '');
  if (!match || Number(match[2]) < 1 || Number(match[2]) > 12) {
    process.stderr.write(`tally: Invalid month "${text}", use YYYY-MM\n`);
    return null;
  }
  return text;
}

function monthRange(month) {
  const year = Number(month.slice(0, 4));
  const number = Number(month.slice(5));
  const last = new Date(Date.UTC(year, number, 0)).getUTCDate();
  return { from: `${month}-01`, to: `${month}-${String(last).padStart(2, '0')}` };
}

function currentMonth(now = today()) {
  return `${now.getFullYear()}-${String(now.getMonth()).padStart(2, '0')}`;
}

function monthTitle(month) {
  return `${MONTH_NAMES[Number(month.slice(5)) - 1]} ${month.slice(0, 4)}`;
}

const MONTH_ROWS = `SELECT t.amount_cents, t.category, a.name AS account FROM transactions t
  JOIN accounts a ON a.id = t.account_id WHERE t.date >= ? AND t.date < ?`;

function summarise(rows) {
  let income = 0; let transfers = 0; let spending = 0;
  const totals = new Map();
  for (const row of rows) {
    const category = row.category || 'Uncategorised';
    if (category === 'Transfers') { transfers += row.amount_cents; continue; }
    if (row.amount_cents > 0) { income += row.amount_cents; continue; }
    const spent = -row.amount_cents;
    spending += spent;
    const entry = totals.get(category) || { spent_cents: 0, count: 0 };
    entry.spent_cents += spent; entry.count += 1;
    totals.set(category, entry);
  }
  return { income, transfers, spending, totals };
}

function buildReport(month, currency, rows, leftOut) {
  const { income, transfers, spending, totals } = summarise(rows);
  const categories = [...totals.entries()]
    .map(([category, entry]) => ({
      category,
      spent_cents: entry.spent_cents,
      count: entry.count,
      share_pct: spending === 0 ? 0 : Math.round((entry.spent_cents / spending) * 1000) / 10,
    }))
    .sort((a, b) => b.spent_cents - a.spent_cents || a.category.localeCompare(b.category));
  return {
    month,
    currency,
    income_cents: income,
    spending_cents: spending,
    net_cents: income - spending,
    transfers_cents: transfers,
    transactions: rows.length,
    categories,
    left_out: leftOut,
  };
}

function renderReport(report) {
  const money = (cents) => formatMoney(cents, report.currency);
  const lines = [`Report for ${monthTitle(report.month)} (${report.currency})`, ''];
  if (!report.transactions) {
    lines.push(`No transactions in ${monthTitle(report.month)}.`);
  } else {
    lines.push(`${'Income'.padEnd(12)}${money(report.income_cents)}`);
    lines.push(`${'Spending'.padEnd(12)}${money(report.spending_cents)}`);
    lines.push(`${'Net'.padEnd(12)}${money(report.net_cents)}`);
    if (report.transfers_cents) lines.push(`${'Transfers'.padEnd(12)}${money(report.transfers_cents)} (not counted)`);
    if (report.categories.length) {
      lines.push('');
      lines.push(table(['Category', 'Spent', 'Share', 'Count'],
        report.categories.map((c) => [c.category, money(c.spent_cents), `${c.share_pct.toFixed(1)}%`, c.count]),
        [1, 2, 3]));
    }
  }
  if (report.left_out.length) {
    lines.push('');
    lines.push(`Left out: ${report.left_out.map((a) => `${a.account} (${a.currency})`).join(', ')}`);
  }
  return lines.join('\n');
}

function reportCommand(ctx) {
  const { flags } = ctx;
  const month = flags.month === undefined ? currentMonth() : parseMonth(flags.month);
  if (!month) return;
  const db = openLedger(ledgerPath(ctx), { shown: ctx.settings.ledger.value });
  try {
    const accounts = db.prepare('SELECT name, currency FROM accounts ORDER BY id').all();
    let currency = ctx.settings.currency.value;
    let included;
    if (flags.account !== undefined) {
      const account = accounts.find((a) => a.name === flags.account);
      if (!account) throw new TallyError(4, `no such account "${flags.account}"`);
      currency = account.currency;
      included = [account];
    } else {
      included = accounts.filter((a) => a.currency === currency);
    }
    const names = new Set(included.map((a) => a.name));
    const leftOut = accounts.filter((a) => !names.has(a.name)).map((a) => ({ account: a.name, currency: a.currency }));
    const { from, to } = monthRange(month);
    const rows = db.prepare(MONTH_ROWS).all(from, to).filter((row) => names.has(row.account));
    const report = buildReport(month, currency, rows, flags.account !== undefined ? [] : leftOut);
    if (flags.json) printJson(report);
    else print(renderReport(report));
  } finally {
    db.close();
  }
}

module.exports = { MONTH_NAMES, todayOverride, today, parseMonth, monthRange, currentMonth, summarise, buildReport,
  renderReport, reportCommand };
