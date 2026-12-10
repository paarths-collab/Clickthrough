'use strict';
const fs = require('node:fs');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');
const { TallyError } = require('./format');

const SCHEMA = `
CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  currency TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS batches (
  id INTEGER PRIMARY KEY,
  account_id INTEGER NOT NULL REFERENCES accounts(id),
  source TEXT NOT NULL,
  added INTEGER NOT NULL,
  skipped INTEGER NOT NULL,
  imported_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS transactions (
  id INTEGER PRIMARY KEY,
  account_id INTEGER NOT NULL REFERENCES accounts(id),
  batch_id INTEGER NOT NULL REFERENCES batches(id),
  date TEXT NOT NULL,
  amount_cents INTEGER NOT NULL,
  description TEXT NOT NULL,
  category TEXT
);
CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(date);
CREATE TABLE IF NOT EXISTS fingerprints (
  account_id INTEGER NOT NULL REFERENCES accounts(id),
  fp TEXT NOT NULL,
  n INTEGER NOT NULL,
  PRIMARY KEY (account_id, fp)
);
`;

function openLedger(file, { create = false, shown = file } = {}) {
  if (!fs.existsSync(file)) {
    if (!create) throw new TallyError(1, `no ledger at ${shown} (run "tally import" first)`);
    try {
      fs.closeSync(fs.openSync(file, 'a', 0o600));
    } catch (error) {
      throw new TallyError(1, `cannot open ${shown}: ${error.code === 'ENOENT' ? 'the folder does not exist' : error.message}`);
    }
  }
  const db = new DatabaseSync(file);
  db.exec(SCHEMA);
  return db;
}

// An empty ledger in memory, for dry runs when there is no ledger file yet.
function emptyLedger() {
  const db = new DatabaseSync(':memory:');
  db.exec(SCHEMA);
  return db;
}

function transaction(db, fn) {
  db.exec('BEGIN');
  try {
    const result = fn();
    db.exec('COMMIT');
    return result;
  } catch (error) {
    db.exec('ROLLBACK');
    throw error;
  }
}

function acquire(lock) {
  try { fs.writeFileSync(lock, `${process.pid} ${Date.now()}`, { flag: 'wx' }); return; }
  catch (error) { if (error.code !== 'EEXIST') throw error; }
  const stamp = Number(String(fs.readFileSync(lock, 'utf8')).split(' ')[1]);
  if (Date.now() - stamp > 60000) {
    fs.rmSync(lock, { force: true });
    fs.writeFileSync(lock, `${process.pid} ${Date.now()}`, { flag: 'wx' });
    return;
  }
  throw new TallyError(5, `the ledger is in use (${path.basename(lock)}); try again in a moment`);
}

function withLock(ledgerPath, fn) {
  const lock = `${ledgerPath}.lock`;
  acquire(lock);
  const result = fn();
  fs.rmSync(lock, { force: true });
  return result;
}

module.exports = { openLedger, emptyLedger, transaction, withLock };
