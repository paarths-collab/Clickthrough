'use strict';
const { ledgerPath } = require('./config');
const { openLedger, transaction, withLock } = require('./db');
const { plural, print, printJson } = require('./format');

function categoryFor(rules, description) {
  const text = String(description).toLowerCase();
  let found = null;
  for (const rule of rules) {
    if (rule.match && text.includes(rule.match.toLowerCase())) found = rule.category;
  }
  return found;
}

function categorise(db, rules, { all, dryRun }) {
  const targets = db.prepare(`SELECT id, description, category FROM transactions ${all ? '' : 'WHERE category IS NULL'}`).all();
  const update = db.prepare('UPDATE transactions SET category = ? WHERE id = ?');
  let changed = 0;
  for (const row of targets) {
    const category = categoryFor(rules, row.description);
    if (!category || category === row.category) continue;
    update.run(category, row.id);
    changed += 1;
  }
  return changed;
}

function categoriseCommand(ctx) {
  const file = ledgerPath(ctx);
  const dryRun = Boolean(ctx.flags['dry-run']);
  const run = () => {
    const db = openLedger(file, { shown: ctx.settings.ledger.value });
    try {
      return transaction(db, () => categorise(db, ctx.rules, { all: Boolean(ctx.flags.all), dryRun }));
    } finally {
      db.close();
    }
  };
  const changed = dryRun ? run() : withLock(file, run);
  if (ctx.flags.json) printJson({ changed, dry_run: dryRun });
  else print(dryRun ? `Would categorise ${plural(changed, 'row')}.` : `Categorised ${plural(changed, 'row')}.`);
}

module.exports = { categoryFor, categorise, categoriseCommand };
