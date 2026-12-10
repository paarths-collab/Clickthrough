// Command tests: run tally.js in a fresh temporary folder with its own ledger.
const test = require('node:test');
const assert = require('node:assert');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const root = path.join(__dirname, '..');
const fixture = (name) => path.join(root, 'fixtures', name);
const baseEnv = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith('TALLY_')));
const folders = [];

function folder() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'tally-test-'));
  fs.copyFileSync(path.join(root, 'tally.config.json'), path.join(dir, 'tally.config.json'));
  folders.push(dir);
  return dir;
}

function tally(dir, args, env = {}) {
  return spawnSync(process.execPath, [path.join(root, 'tally.js'), ...args],
    { cwd: dir, env: { ...baseEnv, ...env }, encoding: 'utf8' });
}

function json(dir, args, env) {
  const res = tally(dir, [...args, '--json'], env);
  assert.strictEqual(res.status, 0, res.stderr);
  return JSON.parse(res.stdout);
}

test.after(() => {
  for (const dir of folders) fs.rmSync(dir, { recursive: true, force: true });
});

test('help lists the commands', () => {
  const res = tally(folder(), ['help']);
  assert.strictEqual(res.status, 0);
  for (const word of ['import', 'report', 'forget']) assert.ok(res.stdout.includes(word));
  assert.strictEqual(res.stderr, '');
});

test('an unknown command exits 2', () => {
  const res = tally(folder(), ['frobnicate']);
  assert.strictEqual(res.status, 2);
  assert.match(res.stderr, /unknown command "frobnicate"/);
});

test('import adds rows and creates the account', () => {
  const res = tally(folder(), ['import', fixture('bank-april.csv'), '--account', 'Checking']);
  assert.strictEqual(res.status, 0, res.stderr);
  assert.strictEqual(res.stdout, 'Imported 6 rows, skipped 0 duplicates into Checking (batch 1).\n');
});

test('importing the same file again adds nothing', () => {
  const dir = folder();
  tally(dir, ['import', fixture('bank-april.csv'), '--account', 'Checking']);
  const res = tally(dir, ['import', fixture('bank-april.csv'), '--account', 'Checking']);
  assert.strictEqual(res.stdout, 'Imported 0 rows, skipped 6 duplicates into Checking (batch 2).\n');
});

test('a file with an unknown header exits 3', () => {
  const dir = folder();
  fs.writeFileSync(path.join(dir, 'odd.csv'), 'When,What,How much\n2025-03-01,Thing,1.00\n');
  const res = tally(dir, ['import', 'odd.csv', '--account', 'Checking']);
  assert.strictEqual(res.status, 3);
  assert.match(res.stderr, /cannot tell the format/);
});

test('import --dry-run writes nothing', () => {
  const dir = folder();
  const res = tally(dir, ['import', fixture('bank-april.csv'), '--account', 'Checking', '--dry-run']);
  assert.strictEqual(res.status, 0);
  assert.match(res.stdout, /^Would import 6 rows/);
  assert.ok(!fs.existsSync(path.join(dir, 'tally.db')));
});

test('list narrows by account and counts rows', () => {
  const dir = folder();
  tally(dir, ['import', fixture('bank-april.csv'), '--account', 'Checking']);
  assert.strictEqual(json(dir, ['list', '--account', 'Checking']).total, 6);
  assert.strictEqual(json(dir, ['list', '--limit', '2']).shown, 2);
});

test('accounts shows the balance', () => {
  const dir = folder();
  tally(dir, ['import', fixture('bank-april.csv'), '--account', 'Checking']);
  const res = tally(dir, ['accounts']);
  assert.strictEqual(res.status, 0);
  assert.ok(res.stdout.includes('-$945.99'));
});

test('rules test finds the category', () => {
  const res = tally(folder(), ['rules', 'test', 'NETFLIX.COM']);
  assert.strictEqual(res.stdout, 'Subscriptions (rule 2: "netflix")\n');
});

test('report prints income and spending for a month', () => {
  const dir = folder();
  tally(dir, ['import', fixture('bank-april.csv'), '--account', 'Checking']);
  const res = tally(dir, ['report', '--month', '2025-04']);
  assert.strictEqual(res.status, 0);
  assert.ok(res.stdout.includes('Spending    $1,584.14'));
});

test('export refuses to overwrite an existing file', () => {
  const dir = folder();
  tally(dir, ['import', fixture('bank-april.csv'), '--account', 'Checking']);
  assert.strictEqual(tally(dir, ['export', '--out', 'out.csv']).status, 0);
  const res = tally(dir, ['export', '--out', 'out.csv']);
  assert.strictEqual(res.status, 4);
});

test('export writes a header and one line per row', () => {
  const dir = folder();
  tally(dir, ['import', fixture('bank-april.csv'), '--account', 'Checking']);
  tally(dir, ['export', '--out', 'out.csv']);
  const lines = fs.readFileSync(path.join(dir, 'out.csv'), 'utf8').trimEnd().split('\n');
  assert.strictEqual(lines.length, 7);
  assert.strictEqual(lines[0], 'Date,Description,Amount,Category,Account');
});

test('config shows where a setting came from', () => {
  const res = tally(folder(), ['config'], { TALLY_CURRENCY: 'EUR' });
  assert.strictEqual(res.status, 0);
  assert.ok(res.stdout.includes('currency: EUR (env)'));
});
