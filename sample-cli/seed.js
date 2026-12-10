'use strict';
// Builds the demo ledger (tally.db in this folder) from the March fixtures.
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const here = __dirname;
const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith('TALLY_')));

for (const name of ['tally.db', 'tally.db.lock']) fs.rmSync(path.join(here, name), { force: true });
if (process.argv.includes('--empty')) {
  console.log('Removed tally.db.');
  process.exit(0);
}

const imports = [['fixtures/bank-march.csv', 'Checking'], ['fixtures/card-march.csv', 'Visa']];
for (const [file, account] of imports) {
  const result = spawnSync(process.execPath, [path.join(here, 'tally.js'), 'import', file, '--account', account],
    { cwd: here, env, encoding: 'utf8' });
  if (result.status !== 0) {
    process.stderr.write(result.stderr);
    process.exit(result.status || 1);
  }
  process.stdout.write(result.stdout);
}
console.log(`Seeded: ${imports.length} accounts.`);
