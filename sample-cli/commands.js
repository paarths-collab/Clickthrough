'use strict';
const fs = require('node:fs');
const { KEYS, ledgerPath } = require('./config');
const { toCsv } = require('./csv');
const { openLedger } = require('./db');
const { TallyError, formatMoney, plainAmount, plural, table, print, printJson } = require('./format');
const { listBatches } = require('./importer');
const { parseMonth } = require('./report');

const DEFAULT_LIMIT = 20;

function open(ctx) {
  return openLedger(ledgerPath(ctx), { shown: ctx.settings.ledger.value });
}

function checkAccount(db, name) {
  if (name !== undefined && !db.prepare('SELECT id FROM accounts WHERE name = ?').get(name)) {
    throw new TallyError(4, `no such account "${name}"`);
  }
}

function filters(flags, month) {
  const where = [];
  const params = [];
  if (month) { where.push('t.date LIKE ?'); params.push(`${month}-%`); }
  if (flags.account !== undefined) { where.push('a.name = ?'); params.push(flags.account); }
  if (flags.category !== undefined) { where.push('lower(t.category) = lower(?)'); params.push(flags.category); }
  if (flags.uncategorised) where.push('t.category IS NULL');
  return { where, params };
}

function list(ctx) {
  const { flags } = ctx;
  let month = null;
  if (flags.month !== undefined) {
    month = parseMonth(flags.month);
    if (!month) return;
  }
  let limit = DEFAULT_LIMIT;
  if (flags.limit !== undefined) {
    if (!/^\d+$/.test(flags.limit) || Number(flags.limit) < 1) {
      throw new TallyError(2, '--limit must be a whole number of 1 or more');
    }
    limit = Number(flags.limit);
  }
  const db = open(ctx);
  try {
    checkAccount(db, flags.account);
    const { where, params } = filters(flags, month);
    const total = db.prepare(`SELECT COUNT(*) AS n FROM transactions t JOIN accounts a ON a.id = t.account_id
      WHERE ${where.join(' AND ') || '1'}`).get(...params).n;
    const LIST_SQL = `SELECT t.id, t.date, a.name AS account, a.currency, t.amount_cents, t.category, t.description
      FROM transactions t JOIN accounts a ON a.id = t.account_id
      WHERE ${where.join(' AND ') || '1'} ORDER BY t.date ASC, t.id ASC LIMIT ?`;
    const rows = db.prepare(LIST_SQL).all(...params, limit);
    const transactions = rows.map((r) => ({
      id: r.id, date: r.date, account: r.account, amount_cents: r.amount_cents, currency: r.currency,
      category: r.category, description: r.description,
    }));
    if (flags.json) {
      printJson({ total, shown: transactions.length, transactions });
      return;
    }
    if (!transactions.length) {
      print('No transactions match.');
      return;
    }
    print(table(['ID', 'Date', 'Account', 'Amount', 'Category', 'Description'],
      transactions.map((t) => [t.id, t.date, t.account, formatMoney(t.amount_cents, t.currency), t.category || '-', t.description]),
      [3]));
    print(`Showing ${transactions.length} of ${total} transactions.`);
  } finally {
    db.close();
  }
}

function accounts(ctx) {
  const db = open(ctx);
  try {
    const rows = db.prepare(`SELECT a.name, a.currency, COUNT(t.id) AS transactions,
      COALESCE(SUM(t.amount_cents), 0) AS balance_cents
      FROM accounts a LEFT JOIN transactions t ON t.account_id = a.id GROUP BY a.id ORDER BY a.id`).all()
      .map((r) => ({ name: r.name, currency: r.currency, transactions: r.transactions, balance_cents: r.balance_cents }));
    if (ctx.flags.json) printJson({ accounts: rows });
    else if (!rows.length) print('No accounts yet.');
    else {
      print(table(['Name', 'Currency', 'Transactions', 'Balance'],
        rows.map((r) => [r.name, r.currency, r.transactions, formatMoney(r.balance_cents, r.currency)]), [2, 3]));
    }
  } finally {
    db.close();
  }
}

function exportCommand(ctx) {
  const { flags } = ctx;
  const out = flags.out;
  if (out === undefined || out === '') throw new TallyError(2, 'export needs --out FILE (or - for standard output)');
  const format = flags.format === undefined ? 'csv' : flags.format;
  if (format !== 'csv') throw new TallyError(2, `unknown export format "${format}" (use csv or json)`);
  let month = null;
  if (flags.month !== undefined) {
    month = parseMonth(flags.month);
    if (!month) return;
  }
  const db = open(ctx);
  let rows;
  try {
    checkAccount(db, flags.account);
    const { where, params } = filters({ account: flags.account }, month);
    rows = db.prepare(`SELECT t.date, t.description, t.amount_cents, a.currency, t.category, a.name AS account
      FROM transactions t JOIN accounts a ON a.id = t.account_id
      WHERE ${where.join(' AND ') || '1'} ORDER BY t.date ASC, t.id ASC`).all(...params);
  } finally {
    db.close();
  }
  const text = toCsv(['Date', 'Description', 'Amount', 'Category', 'Account'],
    rows.map((r) => [r.date, r.description, plainAmount(r.amount_cents), r.category || '', r.account]));
  if (out === '-') {
    process.stdout.write(text);
    process.stderr.write(`Exported ${plural(rows.length, 'row')}.\n`);
    return;
  }
  if (fs.existsSync(out) && !flags.force) throw new TallyError(4, `${out} already exists (use --force to overwrite it)`);
  try { fs.writeFileSync(out, text); }
  catch (error) { throw new TallyError(1, `cannot write ${out}: ${error.code === 'ENOENT' ? 'the folder does not exist' : error.message}`); }
  print(`Exported ${plural(rows.length, 'row')} to ${out}.`);
}

function rulesCommand(ctx) {
  const { args, flags, rules } = ctx;
  if (args[0] === 'test') {
    const text = args.slice(1).join(' ');
    if (!text) throw new TallyError(2, 'rules test needs some text');
    const lower = text.toLowerCase();
    let hit = null;
    rules.forEach((rule, index) => {
      if (rule.match && lower.includes(rule.match.toLowerCase())) hit = { rule, index };
    });
    if (flags.json) {
      printJson({ text, category: hit ? hit.rule.category : null, rule: hit ? hit.index + 1 : null });
    } else {
      print(hit ? `${hit.rule.category} (rule ${hit.index + 1}: "${hit.rule.match}")` : 'No rule matches.');
    }
    return;
  }
  if (args.length) throw new TallyError(2, `unknown rules command "${args[0]}"`, true);
  if (flags.json) printJson({ rules: rules.map((rule, i) => ({ n: i + 1, match: rule.match, category: rule.category })) });
  else if (!rules.length) print('No rules. Add them to the config file.');
  else print(rules.map((rule, i) => `${i + 1}. ${rule.match} -> ${rule.category}`).join('\n'));
}

function configCommand(ctx) {
  if (ctx.flags.json) {
    printJson({ settings: ctx.settings, config_file: ctx.configFile });
    return;
  }
  const lines = KEYS.map((key) => `${key}: ${ctx.settings[key].value} (${ctx.settings[key].source})`);
  lines.push(`config file: ${ctx.configFile || 'none'}`);
  print(lines.join('\n'));
}

function batches(ctx) {
  const db = open(ctx);
  try {
    const rows = listBatches(db);
    if (ctx.flags.json) printJson({ batches: rows });
    else if (!rows.length) print('No imports yet.');
    else {
      print(table(['Batch', 'Account', 'File', 'Added', 'Skipped', 'Date'],
        rows.map((b) => [b.batch, b.account, b.file, b.added, b.skipped, b.imported_at.slice(0, 10)]), [0, 3, 4]));
    }
  } finally {
    db.close();
  }
}

module.exports = { list, accounts, exportCommand, rulesCommand, configCommand, batches };
