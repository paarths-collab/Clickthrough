#!/usr/bin/env node
// Proves the answer key for sample-cli (Tally) by running the real commands:
// every planted problem must show up, and every "works" item must work. Each
// check runs tally.js as a child process in its own temporary folder (a copy
// of the app's tally.config.json, a fresh ledger) and reads the ledger
// read-only afterwards.
//
//   node experiment/answer-key/verify-sample-cli.js [app-dir]     # default: sample-cli
//
// No packages needed (Node 22.13+), no server, no network. The scene harness
// is shared with verify-sample-cli-change-sets.js. Keep this file away from
// any agent being evaluated.
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');

// ---- harness: one temporary folder, one sub-folder per scene -------------------
function harness(appDir, prefix = 'tally-verify-') {
  const APP = path.resolve(appDir);
  const TALLY = path.join(APP, 'tally.js');
  const FX = (name) => path.join(APP, 'fixtures', name);
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  let count = 0;
  const baseEnv = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith('TALLY_')));

  function scene() {
    count += 1;
    const dir = path.join(tmp, `w${count}`);
    fs.mkdirSync(dir);
    fs.copyFileSync(path.join(APP, 'tally.config.json'), path.join(dir, 'tally.config.json'));
    fs.writeFileSync(path.join(dir, 'no-rules.json'), '{ "currency": "USD" }\n');
    const w = { dir, real: fs.realpathSync(dir) };
    w.file = (name) => path.join(dir, name);
    w.write = (name, text) => fs.writeFileSync(w.file(name), text);
    w.read = (name) => fs.readFileSync(w.file(name), 'utf8');
    w.exists = (name) => fs.existsSync(w.file(name));
    w.run = (args, opts = {}) => {
      const res = spawnSync(process.execPath, [TALLY, ...args],
        { cwd: dir, env: { ...baseEnv, ...(opts.env || {}) }, input: opts.input, encoding: 'utf8' });
      return { status: res.status, stdout: res.stdout, stderr: res.stderr };
    };
    w.json = (args, opts) => {
      const res = w.run([...args, '--json'], opts);
      try { return JSON.parse(res.stdout); } catch { return null; }
    };
    w.q = (sql, ...params) => {
      if (!w.exists('tally.db')) return [];
      const db = new DatabaseSync(w.file('tally.db'), { readOnly: true });
      try { return db.prepare(sql).all(...params); } finally { db.close(); }
    };
    w.csv = (rows) => `Date,Description,Amount\n${rows.map(([date, description, amount]) => (
      `${date},"${description.replace(/"/g, '""')}",${amount.includes(',') ? `"${amount}"` : amount}`)).join('\n')}\n`;
    w.import = (file, account, extra = []) => w.json(['import', file, '--account', account, ...extra]);
    w.row = (description) => w.q('SELECT * FROM transactions WHERE description = ?', description)[0];
    w.byDate = (date) => w.q('SELECT * FROM transactions WHERE date = ? ORDER BY id', date)[0];
    w.count = (table) => w.q(`SELECT COUNT(*) AS n FROM ${table}`)[0]?.n ?? 0;
    return w;
  }

  const cleanup = () => fs.rmSync(tmp, { recursive: true, force: true });
  return { APP, FX, scene, cleanup, tmp };
}

// Rows used by several checks.
const TWO = [['03/02/2025', 'NETFLIX.COM', '-15.49'], ['03/03/2025', 'WHOLE FOODS X', '-9.00']];
const STDIN_ROWS = [['03/02/2025', 'SHELL X', '-5.00'], ['03/03/2025', 'SHELL Y', '-6.00'], ['03/04/2025', 'SHELL Z', '-7.00']];
const lines = (text) => text.split('\n').filter((line) => line !== '');
const lastLine = (text) => lines(text).slice(-1)[0];
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function checks(FX) {
  const list = [];
  const check = (id, title, fn) => list.push({ id, title, fn });
  const april = FX('bank-april.csv');
  const march = FX('bank-march.csv');

  // ---- planted problems: holds means the problem is present ----
  check('B01', 'list shows the oldest transaction first', (w) => {
    w.import(april, 'Checking');
    const dates = w.json(['list']).transactions.map((t) => t.date);
    const ascending = dates.every((d, i) => i === 0 || dates[i - 1] <= d);
    return [dates[0] === '2025-03-29' && ascending, `dates in order shown: ${dates.join(' ')}`];
  });

  check('B02', '--version disagrees with package.json, README and PRD', (w, scene, APP) => {
    const r = w.run(['--version']);
    const version = JSON.parse(fs.readFileSync(path.join(APP, 'package.json'), 'utf8')).version;
    return [r.stdout === 'tally 0.9.0\n' && version === '1.0.0', `--version prints ${JSON.stringify(r.stdout.trim())}; package.json ${version}`];
  });

  check('B03', 'export --format json is refused though help offers it', (w) => {
    w.import(april, 'Checking');
    const json = w.run(['export', '--format', 'json', '--out', '-']);
    const csv = w.run(['export', '--format', 'csv', '--out', '-']);
    const help = w.run(['help']);
    return [json.status === 2 && json.stderr.includes('json') && csv.status === 0 && help.stdout.includes('csv|json'),
      `json export: exit ${json.status} ${JSON.stringify(json.stderr.trim())}; csv export exit ${csv.status}; help offers csv|json: ${help.stdout.includes('csv|json')}`];
  });

  check('B04', 'card credits (refund, payment) are stored as money out', (w) => {
    w.import(FX('card-march.csv'), 'Visa');
    const rows = w.json(['list', '--account', 'Visa']).transactions;
    const refund = rows.find((t) => t.date === '2025-03-19');
    const spotify = rows.find((t) => t.date === '2025-03-02');
    const visa = w.json(['accounts']).accounts.find((a) => a.name === 'Visa');
    return [refund.amount_cents === -4210 && visa.balance_cents === -29054 && spotify.amount_cents === -1099,
      `refund row ${refund.amount_cents}, Visa balance ${visa.balance_cents}, Spotify debit ${spotify.amount_cents}`];
  });

  check('B05', 'two identical purchases on one day import as one', (w) => {
    const r = w.import(march, 'Checking');
    const coffees = w.q("SELECT COUNT(*) AS n FROM transactions WHERE description = 'COFFEE HOUSE DOWNTOWN'")[0].n;
    return [r.added === 19 && r.skipped === 1 && coffees === 1, `added ${r.added}, skipped ${r.skipped} into an empty ledger; coffee rows ${coffees}`];
  });

  check('B06', 'categorise --dry-run changes the rows', (w) => {
    w.write('two.csv', w.csv(TWO));
    w.import('two.csv', 'Checking', ['--config', 'no-rules.json']);
    const categorised = () => w.q('SELECT COUNT(*) AS n FROM transactions WHERE category IS NOT NULL')[0].n;
    const before = categorised();
    const r = w.run(['categorise', '--dry-run']);
    const after = categorised();
    return [r.stdout.includes('Would categorise 2 rows.') && before === 0 && after === 2,
      `${JSON.stringify(r.stdout.trim())}; categorised rows before ${before}, after the dry run ${after}`];
  });

  check('B07', 'import - --account Checking puts the rows in an account named stdin', (w) => {
    const r = w.run(['import', '-', '--account', 'Checking'], { input: w.csv(STDIN_ROWS) });
    const names = w.q('SELECT name FROM accounts ORDER BY id').map((a) => a.name);
    return [r.status === 0 && r.stdout.includes('into stdin') && same(names, ['stdin']),
      `${JSON.stringify(r.stdout.trim())}; accounts ${JSON.stringify(names)}`];
  });

  check('B08', 'the last matching rule wins, not the first', (w) => {
    w.write('p.csv', w.csv([['03/08/2025', 'AMAZON PRIME*2K4 MEMBERSHIP', '-14.99']]));
    w.import('p.csv', 'Checking');
    const category = w.row('AMAZON PRIME*2K4 MEMBERSHIP').category;
    const test = w.run(['rules', 'test', 'amazon prime video']).stdout.trim();
    const control = w.run(['rules', 'test', 'netflix.com']).stdout.trim();
    return [category === 'Shopping' && test === 'Shopping (rule 4: "amazon")' && control === 'Subscriptions (rule 2: "netflix")',
      `stored category ${category}; rules test: ${test}; single match: ${control}`];
  });

  check('B09', 'the report leaves out the last day of the month', (w) => {
    w.write('edge.csv', w.csv([['03/30/2025', 'A ROW', '-10.00'], ['03/31/2025', 'B ROW', '-20.00'],
      ['04/01/2025', 'C ROW', '-30.00'], ['04/30/2025', 'D ROW', '-5.00']]));
    w.import('edge.csv', 'Checking');
    const m = w.json(['report', '--month', '2025-03']);
    const a = w.json(['report', '--month', '2025-04']);
    const listed = w.json(['list', '--month', '2025-03']).total;
    return [m.transactions === 1 && m.spending_cents === 1000 && a.transactions === 1 && listed === 2,
      `March report ${m.transactions} transaction(s), spending ${m.spending_cents}; April report ${a.transactions}; list --month 2025-03 total ${listed}`];
  });

  check('B10', 'a bad --month prints an error but exits 0', (w) => {
    w.write('one.csv', w.csv([['03/05/2025', 'SHELL X', '-20.00']]));
    w.import('one.csv', 'Checking');
    const runs = [['report', '--month', '2025-13'], ['report', '--month', 'march'], ['list', '--month', '2025-3'],
      ['export', '--month', 'bad', '--out', '-']].map((args) => w.run(args));
    const control = w.run(['report', '--bogus']);
    return [runs.every((r) => r.status === 0 && r.stderr.includes('Invalid month')) && control.status === 2,
      `statuses ${runs.map((r) => r.status).join(', ')}; messages ${runs.map((r) => r.stderr.includes('Invalid month')).join(', ')}; --bogus exit ${control.status}`];
  });

  check('B11', 'an environment variable beats the command-line option', (w) => {
    const pair = (j) => `${j.settings.currency.value}/${j.settings.currency.source}`;
    const both = pair(w.json(['--currency', 'GBP', 'config'], { env: { TALLY_CURRENCY: 'EUR' } }));
    const option = pair(w.json(['--currency', 'GBP', 'config']));
    const variable = pair(w.json(['config'], { env: { TALLY_CURRENCY: 'EUR' } }));
    w.run(['--ledger', 'other.db', 'import', april, '--account', 'Checking'], { env: { TALLY_LEDGER: 'env.db' } });
    return [both === 'EUR/env' && option === 'GBP/flag' && variable === 'EUR/env' && w.exists('env.db') && !w.exists('other.db'),
      `option and variable: ${both}; option alone ${option}; variable alone ${variable}; env.db written ${w.exists('env.db')}, other.db ${w.exists('other.db')}`];
  });

  check('B12', 'German amounts with thousands separators are stored wrong', (w) => {
    w.import(FX('eu-march.csv'), 'Girokonto', ['--locale', 'de-DE', '--currency', 'EUR']);
    const rent = w.row('MIETE MAERZ').amount_cents;
    const salary = w.row('GEHALT ACME GMBH').amount_cents;
    const rewe = w.row('REWE MARKT BERLIN').amount_cents;
    const balance = w.json(['accounts']).accounts[0].balance_cents;
    return [rent === -125 && salary === 280 && rewe === -4520 && balance === -12600,
      `rent ${rent}, salary ${salary}, REWE ${rewe}, balance ${balance}`];
  });

  check('B13', 'a file with bad rows imports the good ones silently', (w) => {
    const r = w.run(['import', FX('bad-row.csv'), '--account', 'Checking']);
    const rows = w.count('transactions');
    return [r.status === 0 && r.stderr === '' && rows === 2, `exit ${r.status}, stderr ${JSON.stringify(r.stderr)}, rows stored ${rows}`];
  });

  check('B14', 'exported CSV does not quote a description with a comma', (w) => {
    w.import(march, 'Checking');
    w.run(['export', '--out', 'out.csv']);
    const out = lines(w.read('out.csv'));
    const blue = out.find((l) => l.startsWith('2025-03-20,'));
    const transit = out.find((l) => l.startsWith('2025-03-25,'));
    // Importing the export into a second ledger keeps every row but the Blue Bottle one, with no message.
    const back = w.run(['import', 'out.csv', '--account', 'Re', '--ledger', 're.db', '--json']);
    const re = back.status === 0 ? JSON.parse(back.stdout) : {};
    return [blue === '2025-03-20,BLUE BOTTLE COFFEE, OAKLAND,-6.75,Eating out,Checking'
      && transit === '2025-03-25,"CITY TRANSIT PASS ""MONTHLY""",-78.00,Transport,Checking'
      && out.length - 1 === 19 && back.status === 0 && back.stderr === '' && re.added === 18 && re.skipped === 0,
    `${blue} | ${transit}; ${out.length - 1} exported, re-import exit ${back.status}, added ${re.added}, skipped ${re.skipped}`];
  });

  check('B15', 'duplicates are matched across accounts', (w) => {
    w.import(march, 'Checking');
    const j = w.import(FX('joint-march.csv'), 'Joint');
    const joint = w.q("SELECT COUNT(*) AS n FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE a.name = 'Joint'")[0].n;
    return [j.added === 2 && j.skipped === 2 && joint === 2, `Joint import added ${j.added}, skipped ${j.skipped}; Joint holds ${joint}`];
  });

  check('B16', 'a refund counts as income', (w) => {
    w.write('refund.csv', w.csv([['03/02/2025', 'WHOLE FOODS MARKET', '-100.00'], ['03/10/2025', 'WHOLE FOODS REFUND', '30.00'],
      ['03/15/2025', 'ACME CORP PAYROLL', '1000.00']]));
    w.import('refund.csv', 'Checking');
    const r = w.json(['report', '--month', '2025-03']);
    const groceries = r.categories.find((c) => c.category === 'Groceries');
    return [r.income_cents === 103000 && groceries.spent_cents === 10000, `income ${r.income_cents}, Groceries spent ${groceries.spent_cents}`];
  });

  check('B17', 'a failed import leaves the lock behind and blocks the next write', (w) => {
    w.import(april, 'Checking');
    const before = w.exists('tally.db.lock');
    const r1 = w.run(['import', 'nope.csv', '--account', 'Checking']);
    const after = w.exists('tally.db.lock');
    const r2 = w.run(['import', march, '--account', 'Checking']);
    const r3 = w.run(['list']);
    return [!before && r1.status === 1 && after && r2.status === 5 && r2.stderr.includes('the ledger is in use') && r3.status === 0,
      `lock before ${before}; failed import exit ${r1.status}; lock after ${after}; next import exit ${r2.status} ${JSON.stringify(r2.stderr.trim())}; list exit ${r3.status}`];
  });

  check('B18', 'after forget the same file cannot be imported again', (w) => {
    const a = w.import(april, 'Checking');
    w.run(['forget', '1']);
    const b = w.import(april, 'Checking');
    const rows = w.count('transactions');
    const fps = w.count('fingerprints');
    return [a.added === 6 && b.added === 0 && b.skipped === 6 && rows === 0 && fps === 6,
      `first import added ${a.added}; after forget: added ${b.added}, skipped ${b.skipped}; rows ${rows}; fingerprints ${fps}`];
  });

  check('B19', 'report without --month shows the previous month', (w) => {
    w.import(april, 'Checking');
    const apr = w.json(['report'], { env: { TALLY_TODAY: '2025-04-15' } });
    const janText = w.run(['report'], { env: { TALLY_TODAY: '2025-01-15' } });
    const jan = w.json(['report'], { env: { TALLY_TODAY: '2025-01-15' } });
    return [apr.month === '2025-03' && jan.month === '2025-00' && jan.transactions === 0 && janText.stdout.includes('undefined'),
      `today 2025-04-15 reports ${apr.month}; today 2025-01-15 reports ${jan.month} with ${jan.transactions} transactions, title ${JSON.stringify(lines(janText.stdout)[0])}`];
  });

  // ---- things that work: holds means it works ----
  check('D01', 'help, --help and no arguments print the usage; no SQLite warning', (w) => {
    const runs = [w.run([]), w.run(['help']), w.run(['--help'])];
    const imp = w.run(['import', april, '--account', 'Checking']);
    const first = runs[0].stdout;
    return [runs.every((r) => r.status === 0 && r.stdout === first && r.stderr === '')
      && first.startsWith('Tally - a small ledger for bank and card CSV exports') && first.includes('forget BATCH') && imp.stderr === '',
    `statuses ${runs.map((r) => r.status).join(', ')}; same text ${runs.every((r) => r.stdout === first)}; import stderr ${JSON.stringify(imp.stderr)}`];
  });

  check('D02', 'usage errors exit 2 with the documented message', (w) => {
    const runs = [w.run(['frobnicate']), w.run(['list', '--bogus']), w.run(['import']), w.run(['import', '-'], { input: '' }),
      w.run(['export']), w.run(['forget'])];
    const want = ['unknown command "frobnicate"', 'unknown option "--bogus"', 'import needs a file', 'reading from standard input needs --account',
      'export needs --out', 'forget needs a batch number'];
    const ok = runs.every((r, i) => r.status === 2 && r.stderr.includes(want[i]))
      && runs[0].stdout === '' && runs[0].stderr.includes('Try "tally help".');
    return [ok, `statuses ${runs.map((r) => r.status).join(', ')}; messages ${runs.map((r, i) => r.stderr.includes(want[i])).join(', ')}`];
  });

  check('D03', 'a bank export imports with ISO dates, cents and descriptions as written', (w) => {
    const r = w.run(['import', april, '--account', 'Savings']);
    w.import(march, 'Checking');
    const transit = w.row('CITY TRANSIT PASS "MONTHLY"');
    const blue = w.row('BLUE BOTTLE COFFEE, OAKLAND');
    const currencies = w.q('SELECT currency FROM accounts').map((a) => a.currency);
    return [r.stdout === 'Imported 6 rows, skipped 0 duplicates into Savings (batch 1).\n'
      && transit.date === '2025-03-25' && transit.amount_cents === -7800 && blue.amount_cents === -675 && same(currencies, ['USD', 'USD']),
    `${JSON.stringify(r.stdout.trim())}; transit ${transit.date} ${transit.amount_cents}; blue bottle ${blue.amount_cents}; currencies ${currencies}`];
  });

  check('D04', 'a card export with a BOM and CRLF imports its debits', (w) => {
    w.import(FX('card-march.csv'), 'Visa');
    const spotify = w.row('SPOTIFY USA');
    const wf = w.row('WHOLE FOODS MARKET #112');
    const uber = w.q("SELECT amount_cents FROM transactions WHERE description = 'UBER TRIP HELP.UBER.COM' ORDER BY id").map((r) => r.amount_cents);
    const n = w.count('transactions');
    return [n === 8 && spotify && spotify.date === '2025-03-02' && spotify.amount_cents === -1099 && wf.amount_cents === -5430 && same(uber, [-1840, -1290]),
      `${n} rows; Spotify ${spotify && spotify.date} ${spotify && spotify.amount_cents}; Whole Foods ${wf.amount_cents}; Uber ${uber}`];
  });

  check('D05', 'a German export: semicolons, dotted dates, small amounts, EUR', (w) => {
    w.import(FX('eu-march.csv'), 'Girokonto', ['--locale', 'de-DE', '--currency', 'EUR']);
    const rewe = w.row('REWE MARKT BERLIN');
    const strom = w.row('STADTWERKE STROM');
    const currency = w.q('SELECT currency FROM accounts')[0].currency;
    const n = w.count('transactions');
    return [n === 4 && rewe.date === '2025-03-03' && rewe.amount_cents === -4520 && strom.date === '2025-03-14' && strom.amount_cents === -8235 && currency === 'EUR',
      `${n} rows; REWE ${rewe.date} ${rewe.amount_cents}; Stadtwerke ${strom.date} ${strom.amount_cents}; currency ${currency}`];
  });

  check('D06', 'an unknown header exits 3 and creates no ledger', (w) => {
    w.write('weird.csv', 'a,b\n1,2\n');
    const r = w.run(['import', 'weird.csv']);
    return [r.status === 3 && r.stderr.includes('cannot tell the format of weird.csv') && !w.exists('tally.db'),
      `exit ${r.status} ${JSON.stringify(r.stderr.trim())}; ledger created ${w.exists('tally.db')}`];
  });

  check('D07', 'a missing file exits 1 and creates no ledger', (w) => {
    const r = w.run(['import', 'missing.csv']);
    return [r.status === 1 && r.stderr.includes('missing.csv') && !w.exists('tally.db'),
      `exit ${r.status} ${JSON.stringify(r.stderr.trim())}; ledger created ${w.exists('tally.db')}`];
  });

  check('D08', 'slash dates follow date_format; dotted and ISO dates', (w) => {
    w.write('d.csv', 'Date,Description,Amount\n04/03/2025,"A",-1.00\n');
    w.write('e.csv', 'Date,Description,Amount\n04.03.2025,"E",-1.00\n');
    w.write('f.csv', 'Date,Description,Amount\n2025-03-04,"F",-1.00\n');
    w.import('d.csv', 'M');
    w.import('d.csv', 'D', ['--date-format', 'dmy']);
    w.import('e.csv', 'E');
    w.import('f.csv', 'F');
    const dates = w.q('SELECT a.name, t.date FROM transactions t JOIN accounts a ON a.id = t.account_id ORDER BY t.id')
      .map((r) => `${r.name}=${r.date}`);
    return [same(dates, ['M=2025-04-03', 'D=2025-03-04', 'E=2025-03-04', 'F=2025-03-04']), dates.join(', ')];
  });

  check('D09', 'amount styles in an en-US file', (w) => {
    w.write('amounts.csv', w.csv([['03/01/2025', 'R1', '$1,234.56'], ['03/01/2025', 'R2', '(45.20)'],
      ['03/01/2025', 'R3', '-45.20'], ['03/01/2025', 'R4', '45.20-']]));
    w.import('amounts.csv', 'Checking');
    const amounts = w.q('SELECT amount_cents FROM transactions ORDER BY description').map((r) => r.amount_cents);
    return [same(amounts, [123456, -4520, -4520, -4520]), `R1 to R4: ${amounts.join(', ')}`];
  });

  check('D10', 'importing the same file again adds nothing', (w) => {
    w.import(april, 'Checking');
    const r = w.run(['import', april, '--account', 'Checking']);
    const rows = w.count('transactions');
    const batches = w.count('batches');
    return [r.stdout === 'Imported 0 rows, skipped 6 duplicates into Checking (batch 2).\n' && rows === 6 && batches === 2,
      `${JSON.stringify(r.stdout.trim())}; rows ${rows}; batches ${batches}`];
  });

  check('D11', 'overlapping exports skip only the overlap', (w) => {
    w.import(march, 'Checking');
    const j = w.import(april, 'Checking');
    return [j.added === 4 && j.skipped === 2, `April after March: added ${j.added}, skipped ${j.skipped}`];
  });

  check('D12', 'import --dry-run writes nothing and ignores the lock', (w) => {
    const r = w.run(['import', april, '--account', 'Checking', '--dry-run']);
    const ledger = w.exists('tally.db');
    w.import(april, 'Checking');
    w.write('tally.db.lock', `${process.pid} ${Date.now()}`);
    const second = w.run(['import', march, '--account', 'Other', '--dry-run']);
    const accounts = w.count('accounts');
    const batches = w.count('batches');
    return [r.stdout === 'Would import 6 rows, skip 0 duplicates into Checking.\n' && !ledger && second.status === 0 && accounts === 1 && batches === 1,
      `${JSON.stringify(r.stdout.trim())}; ledger created ${ledger}; dry run under a lock exit ${second.status}; accounts ${accounts}, batches ${batches}`];
  });

  check('D13', 'rules are applied at import', (w) => {
    w.import(march, 'Checking');
    const names = ['WHOLE FOODS MARKET #112', 'LANDLORD PROPERTIES RENT', 'NETFLIX.COM', 'SHELL OIL 5741', "TRADER JOE'S #551",
      'COFFEE HOUSE DOWNTOWN', 'UNKNOWN MERCHANT 8841'];
    const got = names.map((n) => w.row(n).category);
    return [same(got, ['Groceries', 'Rent', 'Subscriptions', 'Transport', 'Groceries', 'Eating out', null]), JSON.stringify(got)];
  });

  check('D14', 'rules and rules test', (w) => {
    const listed = lines(w.run(['rules']).stdout);
    const t1 = w.run(['rules', 'test', 'netflix.com']).stdout.trim();
    const t2 = w.run(['rules', 'test', "TRADER joe's"]).stdout.trim();
    const t3 = w.run(['rules', 'test', 'nothing here']).stdout.trim();
    const t4 = w.json(['rules', 'test', 'uber trip']);
    return [listed.length === 19 && listed[0] === '1. amazon prime -> Subscriptions' && t1 === 'Subscriptions (rule 2: "netflix")'
      && t2 === 'Groceries (rule 6: "trader joe")' && t3 === 'No rule matches.' && same(t4, { text: 'uber trip', category: 'Transport', rule: 8 }),
    `${listed.length} rules, first ${JSON.stringify(listed[0])}; ${t1}; ${t2}; ${t3}; ${JSON.stringify(t4)}`];
  });

  check('D15', 'categorise fills uncategorised rows and --all recomputes', (w) => {
    w.write('two.csv', w.csv(TWO));
    w.import('two.csv', 'Checking', ['--config', 'no-rules.json']);
    const first = w.run(['categorise']).stdout.trim();
    const config = JSON.parse(w.read('tally.config.json'));
    config.rules[1].category = 'Streaming';
    w.write('cfg2.json', JSON.stringify(config));
    const second = w.run(['--config', 'cfg2.json', 'categorise']).stdout.trim();
    const after2 = w.row('NETFLIX.COM').category;
    const third = w.run(['--config', 'cfg2.json', 'categorise', '--all']).stdout.trim();
    const after3 = w.row('NETFLIX.COM').category;
    return [first === 'Categorised 2 rows.' && second === 'Categorised 0 rows.' && after2 === 'Subscriptions'
      && third === 'Categorised 1 row.' && after3 === 'Streaming', `${first} / ${second} (${after2}) / ${third} (${after3})`];
  });

  check('D16', 'categorise --dry-run reports the right count', (w, scene) => {
    w.write('two.csv', w.csv(TWO));
    w.import('two.csv', 'Checking', ['--config', 'no-rules.json']);
    const res = w.run(['categorise', '--dry-run', '--json']);
    const j = JSON.parse(res.stdout);
    const v = scene();
    v.write('two.csv', v.csv(TWO));
    v.import('two.csv', 'Checking', ['--config', 'no-rules.json']);
    const t = v.run(['categorise', '--dry-run']);
    return [same(j, { changed: 2, dry_run: true }) && res.status === 0 && t.stdout === 'Would categorise 2 rows.\n' && t.status === 0,
      `${JSON.stringify(j)} exit ${res.status}; ${JSON.stringify(t.stdout.trim())} exit ${t.status}`];
  });

  const listData = (w) => {
    w.import(april, 'Checking');
    w.write('joint.csv', w.csv([['03/04/2025', 'GROCERY OUTLET', '-45.20'], ['03/12/2025', 'CITY POWER & LIGHT', '-91.30'],
      ['03/18/2025', 'MYSTERY', '-5.00']]));
    w.import('joint.csv', 'Joint');
  };

  check('D17', 'list filters narrow and combine; footer; errors', (w) => {
    listData(w);
    const j = (args) => w.json(['list', ...args]);
    const joint = j(['--account', 'Joint']).total;
    const rent = j(['--category', 'rent']).total;
    const unc = j(['--uncategorised']);
    const month = j(['--month', '2025-04']).total;
    const lim = j(['--limit', '2']);
    const combo1 = j(['--account', 'Checking', '--month', '2025-03']).total;
    const combo2 = j(['--account', 'Joint', '--category', 'utilities']).total;
    const text = w.run(['list', '--limit', '2']).stdout;
    const nope = w.run(['list', '--account', 'Nope']);
    const zero = w.run(['list', '--limit', '0']);
    const frac = w.run(['list', '--limit', '1.5']);
    const limitMsg = '--limit must be a whole number of 1 or more';
    const ok = joint === 3 && rent === 1 && unc.total === 2 && same(unc.transactions.map((t) => t.description).sort(), ['GROCERY OUTLET', 'MYSTERY'])
      && month === 4 && lim.total === 9 && lim.shown === 2 && combo1 === 2 && combo2 === 1
      && lastLine(text) === 'Showing 2 of 9 transactions.' && nope.status === 4 && nope.stderr.includes('no such account "Nope"')
      && zero.status === 2 && zero.stderr.includes(limitMsg) && frac.status === 2 && frac.stderr.includes(limitMsg);
    return [ok, `Joint ${joint}, rent ${rent}, uncategorised ${unc.total}, April ${month}, limit 2: ${lim.shown} of ${lim.total}, `
      + `Checking+March ${combo1}, Joint+utilities ${combo2}; footer ${JSON.stringify(lastLine(text))}; Nope exit ${nope.status}; --limit 0 exit ${zero.status}; --limit 1.5 exit ${frac.status}`];
  });

  check('D18', 'list --json shape', (w) => {
    listData(w);
    const unc = w.json(['list', '--uncategorised']).transactions;
    const one = w.json(['list', '--limit', '1']).transactions[0];
    const mystery = unc.find((t) => t.description === 'MYSTERY');
    const keys = Object.keys(one).join(',');
    return [keys === 'id,date,account,amount_cents,currency,category,description' && Number.isInteger(one.amount_cents)
      && /^\d{4}-\d{2}-\d{2}$/.test(one.date) && one.currency === 'USD' && mystery && mystery.category === null,
    `keys ${keys}; amount ${one.amount_cents}; date ${one.date}; currency ${one.currency}; MYSTERY category ${mystery && mystery.category}`];
  });

  check('D19', 'accounts text and JSON; no ledger is exit 1', (w, scene) => {
    w.import(april, 'Checking');
    const text = w.run(['accounts']).stdout;
    const j = w.json(['accounts']).accounts;
    const empty = scene().run(['accounts']);
    return [lines(text).some((l) => /^Checking\s+USD\s+6\s+-\$945\.99$/.test(l))
      && same(j, [{ name: 'Checking', currency: 'USD', transactions: 6, balance_cents: -94599 }])
      && empty.status === 1 && empty.stderr.includes('no ledger at'),
    `${JSON.stringify(lines(text)[1])}; ${JSON.stringify(j)}; empty folder exit ${empty.status}`];
  });

  check('D20', 'the April report', (w) => {
    w.import(april, 'Checking');
    const j = w.json(['report', '--month', '2025-04']);
    const text = lines(w.run(['report', '--month', '2025-04']).stdout);
    const may = w.run(['report', '--month', '2025-05']);
    const cats = j.categories.map((c) => [c.category, c.spent_cents, c.count, c.share_pct]);
    const fields = j.categories.every((c) => Object.keys(c).join(',') === 'category,spent_cents,count,share_pct');
    const ok = j.income_cents === 0 && j.spending_cents === 158414 && j.net_cents === -158414 && j.transfers_cents === 0
      && j.transactions === 4 && fields && same(cats, [['Rent', 145000, 1, 91.5], ['Groceries', 7105, 1, 4.5], ['Transport', 4760, 1, 3], ['Subscriptions', 1549, 1, 1]])
      && text[0] === 'Report for April 2025 (USD)' && text.some((l) => /^Income\s+\$0\.00$/.test(l))
      && text.some((l) => /^Spending\s+\$1,584\.14$/.test(l)) && text.some((l) => /^Net\s+-\$1,584\.14$/.test(l))
      && may.status === 0 && may.stdout.includes('No transactions in May 2025.');
    return [ok, `income ${j.income_cents}, spending ${j.spending_cents}, net ${j.net_cents}, ${j.transactions} rows, ${JSON.stringify(cats)}; May exit ${may.status}`];
  });

  check('D21', 'transfers are neither income nor spending', (w) => {
    w.write('t.csv', w.csv([['03/10/2025', 'TRANSFER TO SAVINGS', '-500.00'], ['03/11/2025', 'WHOLE FOODS X', '-10.00']]));
    w.import('t.csv', 'Checking');
    const j = w.json(['report', '--month', '2025-03']);
    const text = lines(w.run(['report', '--month', '2025-03']).stdout);
    return [j.transfers_cents === -50000 && j.spending_cents === 1000 && j.income_cents === 0 && j.transactions === 2
      && same(j.categories.map((c) => c.category), ['Groceries']) && text.some((l) => /^Transfers\s+-\$500\.00 \(not counted\)$/.test(l)),
    `transfers ${j.transfers_cents}, spending ${j.spending_cents}, income ${j.income_cents}, ${j.transactions} rows, categories ${j.categories.map((c) => c.category)}`];
  });

  check('D22', 'other currencies are left out and named; --account', (w) => {
    w.write('s.csv', w.csv([['03/05/2025', 'SHELL X', '-20.00']]));
    w.import('s.csv', 'Checking');
    w.import(FX('eu-march.csv'), 'Girokonto', ['--locale', 'de-DE', '--currency', 'EUR']);
    const j = w.json(['report', '--month', '2025-03']);
    const text = w.run(['report', '--month', '2025-03']).stdout;
    const g = w.json(['report', '--month', '2025-03', '--account', 'Girokonto']);
    return [j.currency === 'USD' && j.transactions === 1 && same(j.left_out, [{ account: 'Girokonto', currency: 'EUR' }])
      && lastLine(text) === 'Left out: Girokonto (EUR)' && g.currency === 'EUR' && g.transactions === 4 && same(g.left_out, []),
    `USD report: ${j.transactions} rows, left out ${JSON.stringify(j.left_out)}, last line ${JSON.stringify(lastLine(text))}; Girokonto: ${g.currency} ${g.transactions} rows`];
  });

  check('D23', 'settings: defaults, file, environment, option; config file errors', (w, scene) => {
    const bare = scene();
    fs.rmSync(bare.file('tally.config.json'));
    const text = bare.run(['config']).stdout;
    const bareJson = bare.json(['config']);
    const file = w.json(['config']);
    const env = w.json(['config'], { env: { TALLY_CURRENCY: 'EUR' } }).settings.currency;
    const flag = w.json(['--currency', 'GBP', 'config']).settings.currency;
    const dmy = w.json(['config'], { env: { TALLY_DATE_FORMAT: 'dmy' } }).settings.date_format;
    const missing = w.run(['--config', 'missing.json', 'config']);
    w.write('bad.json', 'nope');
    const bad = w.run(['--config', 'bad.json', 'config']);
    w.write('cur.json', '{"currency":"dollars"}');
    const cur = w.run(['--config', 'cur.json', 'config']);
    const ok = text === 'ledger: ./tally.db (default)\ncurrency: USD (default)\nlocale: en-US (default)\ndate_format: mdy (default)\nconfig file: none\n'
      && bareJson.config_file === null
      && Object.values(file.settings).every((s) => s.source === 'file') && file.config_file.endsWith('tally.config.json')
      && env.value === 'EUR' && env.source === 'env' && flag.value === 'GBP' && flag.source === 'flag'
      && dmy.value === 'dmy' && dmy.source === 'env' && missing.status === 1
      && bad.status === 3 && bad.stderr.includes('not valid JSON') && cur.status === 3 && cur.stderr.includes('bad currency');
    return [ok, `no file: ${JSON.stringify(text)}; file sources ${Object.values(file.settings).map((s) => s.source)}; `
      + `env ${env.value}/${env.source}; flag ${flag.value}/${flag.source}; dmy ${dmy.value}/${dmy.source}; missing ${missing.status}, bad JSON ${bad.status}, bad currency ${cur.status}`];
  });

  check('D24', 'export: header, order, amounts, filters, standard output', (w) => {
    w.import(april, 'Checking');
    const r = w.run(['export', '--out', 'out.csv']);
    const file = w.read('out.csv');
    const out = lines(file);
    w.run(['export', '--month', '2025-04', '--out', 'm.csv']);
    const m = lines(w.read('m.csv')).length;
    const nope = w.run(['export', '--account', 'Nope', '--out', 'n.csv']);
    const std = w.run(['export', '--out', '-']);
    w.write('q.csv', w.csv([['03/25/2025', 'CITY TRANSIT PASS "MONTHLY"', '-78.00']]));
    w.import('q.csv', 'Q');
    const q = w.run(['export', '--account', 'Q', '--out', '-']).stdout;
    const ok = r.stdout === 'Exported 6 rows to out.csv.\n' && out.length === 7 && out[0] === 'Date,Description,Amount,Category,Account'
      && out[1] === '2025-03-29,FREELANCE INVOICE 2031,650.00,Income,Checking' && out[6] === '2025-04-06,SHELL OIL 5741,-47.60,Transport,Checking'
      && m === 5 && nope.status === 4 && std.stdout === file && std.stderr === 'Exported 6 rows.\n' && q.includes('"CITY TRANSIT PASS ""MONTHLY"""');
    return [ok, `${JSON.stringify(r.stdout.trim())}; ${out.length} lines; first row ${JSON.stringify(out[1])}; last ${JSON.stringify(out[6])}; `
      + `April export ${m} lines; Nope exit ${nope.status}; stdout equals file ${std.stdout === file}, stderr ${JSON.stringify(std.stderr.trim())}; quote doubled ${q.includes('""MONTHLY""')}`];
  });

  check('D25', 'export refuses to overwrite; --force replaces', (w) => {
    w.import(april, 'Checking');
    w.write('out.csv', 'KEEP\n');
    const first = w.run(['export', '--out', 'out.csv']);
    const kept = w.read('out.csv');
    const forced = w.run(['export', '--out', 'out.csv', '--force']);
    const replaced = w.read('out.csv');
    return [first.status === 4 && first.stderr.includes('already exists') && kept === 'KEEP\n' && forced.status === 0
      && replaced.startsWith('Date,Description,Amount,Category,Account'),
    `without --force exit ${first.status}, file ${JSON.stringify(kept)}; with --force exit ${forced.status}, file starts ${JSON.stringify(replaced.slice(0, 20))}`];
  });

  check('D26', 'batches and forget', (w) => {
    w.import(april, 'Checking');
    w.write('two.csv', w.csv(TWO));
    w.import('two.csv', 'Joint');
    const b = w.json(['batches']).batches;
    const dry = w.run(['forget', '2', '--dry-run']).stdout.trim();
    const afterDry = w.count('transactions');
    const real = w.run(['forget', '2']).stdout.trim();
    const afterReal = w.count('transactions');
    const joint = w.q("SELECT name FROM accounts WHERE name = 'Joint'").length;
    const left = w.json(['batches']).batches.map((x) => x.batch);
    const missing = w.run(['forget', '99']);
    const abc = w.run(['forget', 'abc']);
    const ok = same(b.map((x) => x.batch), [1, 2]) && same(b.map((x) => x.added), [6, 2]) && dry === 'Would remove 2 rows from batch 2.'
      && afterDry === 8 && real === 'Removed 2 rows from batch 2.' && afterReal === 6 && joint === 1 && same(left, [1])
      && missing.status === 4 && missing.stderr.includes('no such batch 99') && abc.status === 2;
    return [ok, `batches ${b.map((x) => `${x.batch}:${x.added}`)}; ${dry} (${afterDry} rows); ${real} (${afterReal} rows); Joint kept ${joint === 1}; `
      + `left ${left}; forget 99 exit ${missing.status}; forget abc exit ${abc.status}`];
  });

  check('D27', 'a live lock refuses, a stale lock is taken over, success leaves none', (w) => {
    w.import(april, 'Checking');
    w.write('two.csv', w.csv(TWO));
    w.write('tally.db.lock', `${process.pid} ${Date.now()}`);
    const locked = w.run(['import', 'two.csv', '--account', 'Checking']);
    const rows = w.count('transactions');
    const dry = w.run(['import', 'two.csv', '--account', 'Checking', '--dry-run']);
    w.write('tally.db.lock', `1 ${Date.now() - 120000}`);
    const stale = w.run(['import', 'two.csv', '--account', 'Checking']);
    const gone = !w.exists('tally.db.lock');
    w.write('one.csv', w.csv([['03/05/2025', 'SHELL X', '-20.00']]));
    const normal = w.run(['import', 'one.csv', '--account', 'Checking']);
    const gone2 = !w.exists('tally.db.lock');
    return [locked.status === 5 && locked.stderr.includes('the ledger is in use (tally.db.lock)') && rows === 6 && dry.status === 0
      && stale.status === 0 && gone && normal.status === 0 && gone2,
    `live lock: exit ${locked.status}, rows ${rows}; dry run exit ${dry.status}; stale lock: exit ${stale.status}, lock gone ${gone}; normal import leaves no lock ${gone2}`];
  });

  check('D28', 'a new ledger file has mode 600', (w) => {
    w.import(april, 'Checking');
    const mode = fs.statSync(w.file('tally.db')).mode & 0o777;
    return [process.platform === 'win32' || mode === 0o600, `mode ${mode.toString(8)}`];
  });

  check('D29', 'import - reads standard input', (w) => {
    const r = w.run(['import', '-', '--account', 'Checking', '--json'], { input: w.csv(STDIN_ROWS) });
    const j = JSON.parse(r.stdout);
    const none = w.run(['import', '-'], { input: '' });
    return [j.added === 3 && r.status === 0 && none.status === 2, `added ${j.added}, exit ${r.status}; without --account exit ${none.status}`];
  });

  check('D30', 'export into a folder that does not exist exits 1 with a message', (w) => {
    w.import(april, 'Checking');
    const r = w.run(['export', '--out', 'reports/march.csv']);
    return [r.status === 1 && r.stderr === 'tally: cannot write reports/march.csv: the folder does not exist\n' && !w.exists('reports'),
      `exit ${r.status}, ${JSON.stringify(r.stderr)}, folder created ${w.exists('reports')}`];
  });

  return list;
}

function main() {
  const h = harness(process.argv[2] || path.join(__dirname, '..', '..', 'sample-cli'));
  let bad = 0;
  try {
    const list = checks(h.FX);
    for (const item of list) {
      let holds = false;
      let seen;
      try {
        [holds, seen] = item.fn(h.scene(), h.scene, h.APP);
      } catch (err) {
        seen = `check crashed: ${err.message.split('\n')[0]}`;
      }
      const expected = item.id.startsWith('B') ? 'problem present' : 'works';
      if (!holds) bad += 1;
      console.log(`${holds ? 'ok  ' : 'FAIL'} ${item.id} ${item.title}\n       ${holds ? expected : `expected: ${expected}`} | ${seen}`);
    }
    const planted = list.filter((c) => c.id.startsWith('B')).length;
    console.log(`\n${planted} planted problems, ${list.length - planted} working features checked; ${bad} did not match the answer key.`);
  } finally {
    h.cleanup();
  }
  process.exit(bad ? 1 : 0);
}

module.exports = { harness, TWO, STDIN_ROWS, lines, lastLine };

if (require.main === module) main();
