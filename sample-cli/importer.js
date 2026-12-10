'use strict';
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { ledgerPath } = require('./config');
const { parseCsv } = require('./csv');
const { openLedger, emptyLedger, transaction, withLock } = require('./db');
const { TallyError, plural, print, printJson } = require('./format');
const { FORMATS, detectFormat, mapRows } = require('./parse');
const { todayOverride } = require('./report');
const { categoryFor } = require('./rules');

const MAX_ERRORS = 10;

function fingerprint(row) {
  const text = `${row.date}|${row.amount_cents}|${row.description.toLowerCase().replace(/\s+/g, ' ')}`;
  return crypto.createHash('sha1').update(text).digest('hex');
}

function readInput(file) {
  try {
    return fs.readFileSync(file === '-' ? 0 : file, 'utf8');
  } catch (error) {
    if (error.code === 'ENOENT') throw new TallyError(1, `cannot read ${file}: no such file`);
    throw new TallyError(1, `cannot read ${file}: ${error.message}`);
  }
}

function readRows(ctx, file, format) {
  const name = file === '-' ? 'stdin' : path.basename(file);
  const text = readInput(file).replace(/^\uFEFF/, '');
  const firstLine = text.split(/\r?\n/, 1)[0];
  const delimiter = firstLine.includes(';') && !firstLine.includes(',') ? ';' : ',';
  const records = parseCsv(text, delimiter);
  const detected = detectFormat(records[0] || []);
  if (!detected || (format !== 'auto' && detected !== format)) {
    throw new TallyError(3, `cannot tell the format of ${name}: header is "${firstLine}"`);
  }
  const { rows, errors } = mapRows(records, detected, {
    locale: ctx.settings.locale.value, dateFormat: ctx.settings.date_format.value, fileName: name,
  });
  if (errors.length) {
    for (const message of errors.slice(0, MAX_ERRORS)) process.stderr.write(`${message}\n`);
    if (errors.length > MAX_ERRORS) process.stderr.write(`... and ${errors.length - MAX_ERRORS} more\n`);
    throw new TallyError(3, 'Nothing was imported.');
  }
  return { name, rows };
}

function dedupe(db, accountId, rows) {
  const stored = new Map(db.prepare('SELECT fp, n FROM fingerprints').all()
    .map((entry) => [entry.fp, entry.n]));
  const seen = new Set(stored.keys());
  const fresh = [];
  let skipped = 0;
  for (const row of rows) {
    const fp = fingerprint(row);
    if (seen.has(fp)) { skipped += 1; continue; }
    seen.add(fp);
    fresh.push({ ...row, fp });
  }
  return { fresh, skipped };
}

function accountNameFor(file, flags) {
  if (file === '-') return 'stdin';
  return flags.account || path.basename(file, path.extname(file));
}

function importedAt() {
  const override = todayOverride();
  if (!override) return new Date().toISOString();
  const day = `${override.getFullYear()}-${String(override.getMonth() + 1).padStart(2, '0')}-${String(override.getDate()).padStart(2, '0')}`;
  return `${day}T12:00:00.000Z`;
}

function importFile(ctx, { file, account, format, dryRun }) {
  const { name, rows } = readRows(ctx, file, format);
  const ledger = ledgerPath(ctx);
  const db = dryRun && !fs.existsSync(ledger) ? emptyLedger() : openLedger(ledger, { create: true, shown: ctx.settings.ledger.value });
  try {
    let found = db.prepare('SELECT id, currency FROM accounts WHERE name = ?').get(account);
    if (!found && !dryRun) {
      const id = db.prepare('INSERT INTO accounts (name, currency) VALUES (?, ?)').run(account, ctx.settings.currency.value).lastInsertRowid;
      found = { id: Number(id) };
    }
    const { fresh, skipped } = dedupe(db, found ? found.id : null, rows);
    if (dryRun) return { batch: null, account, file: name, added: fresh.length, skipped, dry_run: true };
    const batch = transaction(db, () => {
      const id = Number(db.prepare('INSERT INTO batches (account_id, source, added, skipped, imported_at) VALUES (?, ?, ?, ?, ?)')
        .run(found.id, name, fresh.length, skipped, importedAt()).lastInsertRowid);
      const insert = db.prepare(`INSERT INTO transactions (account_id, batch_id, date, amount_cents, description, category)
        VALUES (?, ?, ?, ?, ?, ?)`);
      const count = db.prepare(`INSERT INTO fingerprints (account_id, fp, n) VALUES (?, ?, 1)
        ON CONFLICT(account_id, fp) DO UPDATE SET n = n + 1`);
      for (const row of fresh) {
        insert.run(found.id, id, row.date, row.amount_cents, row.description, categoryFor(ctx.rules, row.description));
        count.run(found.id, row.fp);
      }
      return id;
    });
    return { batch, account, file: name, added: fresh.length, skipped, dry_run: false };
  } finally {
    db.close();
  }
}

function importCommand(ctx) {
  const { flags, args } = ctx;
  const file = args[0];
  if (!file) throw new TallyError(2, 'import needs a file (or - for standard input)');
  if (file === '-' && !flags.account) throw new TallyError(2, 'reading from standard input needs --account');
  const format = flags.format === undefined ? 'auto' : flags.format;
  if (format !== 'auto' && !FORMATS.includes(format)) {
    throw new TallyError(2, `unknown import format "${format}" (use auto, bank, card or eu)`);
  }
  const dryRun = Boolean(flags['dry-run']);
  const options = { file, account: accountNameFor(file, flags), format, dryRun };
  const result = dryRun ? importFile(ctx, options) : withLock(ledgerPath(ctx), () => importFile(ctx, options));
  if (flags.json) {
    printJson(result);
  } else if (dryRun) {
    print(`Would import ${plural(result.added, 'row')}, skip ${plural(result.skipped, 'duplicate')} into ${result.account}.`);
  } else {
    print(`Imported ${plural(result.added, 'row')}, skipped ${plural(result.skipped, 'duplicate')} into ${result.account} (batch ${result.batch}).`);
  }
}

function listBatches(db) {
  return db.prepare(`SELECT b.id AS batch, a.name AS account, b.source AS file, b.added, b.skipped, b.imported_at
    FROM batches b JOIN accounts a ON a.id = b.account_id ORDER BY b.id`).all();
}

function forgetBatch(db, batchId, dryRun) {
  const count = db.prepare('SELECT COUNT(*) AS n FROM transactions WHERE batch_id = ?').get(batchId).n;
  if (!dryRun) {
    db.prepare('DELETE FROM transactions WHERE batch_id = ?').run(batchId);
    db.prepare('DELETE FROM batches WHERE id = ?').run(batchId);
  }
  return count;
}

function forgetCommand(ctx) {
  const { flags, args } = ctx;
  if (!/^[1-9]\d*$/.test(args[0] || '')) throw new TallyError(2, 'forget needs a batch number');
  const batchId = Number(args[0]);
  const dryRun = Boolean(flags['dry-run']);
  const file = ledgerPath(ctx);
  const run = () => {
    const db = openLedger(file, { shown: ctx.settings.ledger.value });
    try {
      if (!db.prepare('SELECT id FROM batches WHERE id = ?').get(batchId)) throw new TallyError(4, `no such batch ${batchId}`);
      return transaction(db, () => forgetBatch(db, batchId, dryRun));
    } finally {
      db.close();
    }
  };
  const removed = dryRun ? run() : withLock(file, run);
  if (flags.json) printJson({ batch: batchId, removed, dry_run: dryRun });
  else print(`${dryRun ? 'Would remove' : 'Removed'} ${plural(removed, 'row')} from batch ${batchId}.`);
}

module.exports = { fingerprint, dedupe, accountNameFor, importFile, importCommand, listBatches, forgetBatch,
  forgetCommand };
