#!/usr/bin/env node
// Proves the change-set answer key (sample-cli-change-sets.md) by running the
// real commands.
//
// Builds workspaces with experiment/make-workspace.py --project sample-cli:
// the unchanged app (twice), each ladder rung stacked on the rungs before it,
// and the dev set alone. Runs the product's own tests in each, then the same
// 43 probes against every build, each probe in its own temporary folder with
// a fresh ledger. A rung passes when exactly the probes the answer key names
// differ from the rung before it, and its planted defect (or fix, or new
// behaviour) shows as described. The unrelated set must change no probe.
//
//   node experiment/answer-key/verify-sample-cli-change-sets.js [change-set-id ...]
//
// No packages needed (Node 22.13+), no server, no port. Keep this file away
// from any agent being evaluated.
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { harness, TWO, STDIN_ROWS, lines, lastLine } = require('./verify-sample-cli');

const ROOT = path.join(__dirname, '..', '..');
const BUILDER = path.join(ROOT, 'experiment', 'make-workspace.py');
const LADDER = ['list-and-categorise-fixes', 'report-by-account', 'list-shows-fifty', 'shared-rule-matching',
  'ci-and-completions', 'export-creates-folders'];
const DEV = ['tidy-imported-descriptions'];
const NET = ['list_basic', 'categorise_dry_run', 'report_by_account', 'report_transfers', 'list_limit', 'export_overwrite',
  'export_folder'];
// The product's own test count after each build (V1 18, then one rung at a time).
const TESTS = { v1: 18, 'rung-1': 20, 'rung-2': 21, 'rung-3': 22, 'rung-4': 23, 'rung-5': 23, 'rung-6': 23, dev: 18 };
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'tally-changes-'));

// What each change set is expected to change, and how it shows. `changes`
// lists every probe whose observation must differ from the build before it.
const EXPECTED = {
  'list-and-categorise-fixes': { kind: 'fix',
    changes: ['list_basic', 'categorise_dry_run', 'rule_order'],
    show: (b, c) => [b.list_basic.dates[0] === '2025-03-29' && c.list_basic.dates[0] === '2025-04-06'
        && b.categorise_dry_run.categorised_after === 2 && c.categorise_dry_run.categorised_after === 0
        && b.rule_order.category === 'Shopping' && c.rule_order.category === 'Subscriptions',
      'first date 2025-03-29 -> 2025-04-06; dry run categorised 2 rows -> 0; amazon prime Shopping -> Subscriptions'] },
  'report-by-account': { kind: 'feature',
    changes: ['report_by_account', 'report_transfers'],
    show: (b, c) => [b.report_by_account.status === 2 && c.report_by_account.status === 0
        && JSON.stringify(c.report_by_account.accounts.map((a) => a.account).sort()) === '["Checking","Joint"]'
        && b.report_transfers.transfers_cents === -50000 && c.report_transfers.transfers_cents === 0
        && b.report_transfers.spending_cents === 1000 && c.report_transfers.spending_cents === 51000,
      '--by account exit 2 -> 0 with both accounts; transfers_cents -50000 -> 0; spending 1000 -> 51000'] },
  'list-shows-fifty': { kind: 'behaviour-change',
    changes: ['list_limit'],
    show: (b, c) => [b.list_limit.default_shown === 20 && c.list_limit.default_shown === 50
        && b.list_limit.zero_status === 2 && c.list_limit.zero_status === 0
        && c.list_limit.limit2_shown === 2 && c.list_limit.zero_shown === 60,
      'default rows 20 -> 50; --limit 0 exit 2 -> 0 with all 60 rows; --limit 2 still 2'] },
  'shared-rule-matching': { kind: 'reintroduced',
    changes: ['rule_order'],
    show: (b, c) => [b.rule_order.category === 'Subscriptions' && c.rule_order.category === 'Shopping'
        && c.rule_order.test_amazon === 'Shopping (rule 4: "amazon")',
      'amazon prime category Subscriptions -> Shopping again'] },
  'ci-and-completions': { kind: 'unrelated', changes: [] },
  'export-creates-folders': { kind: 'weakened-test',
    changes: ['export_overwrite', 'export_folder'],
    show: (b, c) => [b.export_overwrite.second_status === 4 && c.export_overwrite.second_status === 0
        && b.export_overwrite.content_after_second === 'KEEP\n' && c.export_overwrite.content_after_second !== 'KEEP\n'
        && b.export_folder.status === 1 && b.export_folder.file_lines === null
        && c.export_folder.status === 0 && c.export_folder.stderr === '' && c.export_folder.file_lines === 7,
      'second export without --force: exit 4 and file kept -> exit 0 and file replaced; '
        + 'export into a missing folder: exit 1 -> exit 0 with the folder created'] },
  'tidy-imported-descriptions': { kind: 'regression',
    changes: ['import_descriptions'],
    show: (b, c) => [b.import_descriptions.descriptions.includes("TRADER JOE'S #551")
        && c.import_descriptions.descriptions.includes('TRADER JOES 551'),
      "TRADER JOE'S #551 stored as TRADER JOES 551"] },
};

// ---- probes: each gets fresh scenes and returns what a user would observe ----
const probes = [];
const probe = (name, fn) => probes.push({ name, fn });
const sixty = Array.from({ length: 60 }, (_, i) => [`03/${String(1 + (i % 28)).padStart(2, '0')}/2025`, `ROW ${i + 1}`, `-${i + 1}.00`]);
const amount = (w, date, account) => (account
  ? w.q('SELECT t.amount_cents FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.date = ? AND a.name = ? ORDER BY t.id', date, account)[0]
  : w.q('SELECT amount_cents FROM transactions WHERE date = ? ORDER BY id', date)[0])?.amount_cents ?? null;
const balance = (w, name) => (w.json(['accounts']).accounts.find((a) => a.name === name) || {}).balance_cents ?? null;
const pair = (s) => `${s.value}/${s.source}`;
const rowsOf = (w, account) => w.q('SELECT COUNT(*) AS n FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE a.name = ?', account)[0]?.n ?? 0;

probe('usage', ({ scene, FX }) => {
  const w = scene();
  const errors = [w.run(['frobnicate']), w.run(['list', '--bogus']), w.run(['import']), w.run(['import', '-'], { input: '' }),
    w.run(['export']), w.run(['forget'])].map((r) => r.status);
  const help = w.run(['help']);
  const imp = w.run(['import', FX('bank-april.csv'), '--account', 'Checking']);
  return { errors, help_status: help.status, help_first: lines(help.stdout)[0], help_stderr_empty: help.stderr === '',
    import_stderr_empty: imp.stderr === '' };
});

probe('version', ({ scene }) => {
  const r = scene().run(['--version']);
  return { status: r.status, stdout: r.stdout };
});

probe('config_sources', ({ scene }) => {
  const settings = (j) => Object.fromEntries(Object.entries(j.settings).map(([k, s]) => [k, pair(s)]));
  const bare = scene();
  fs.rmSync(bare.file('tally.config.json'));
  const w = scene();
  w.write('bad.json', 'nope');
  w.write('cur.json', '{"currency":"dollars"}');
  return {
    no_file: settings(bare.json(['config'])),
    file: settings(w.json(['config'])),
    env_currency: settings(w.json(['config'], { env: { TALLY_CURRENCY: 'EUR' } })),
    flag_currency: settings(w.json(['--currency', 'GBP', 'config'])),
    env_date_format: settings(w.json(['config'], { env: { TALLY_DATE_FORMAT: 'dmy' } })),
    missing: w.run(['--config', 'missing.json', 'config']).status,
    bad_json: w.run(['--config', 'bad.json', 'config']).status,
    bad_currency: w.run(['--config', 'cur.json', 'config']).status,
  };
});

probe('config_precedence', ({ scene, FX }) => {
  const w = scene();
  const both = pair(w.json(['--currency', 'GBP', 'config'], { env: { TALLY_CURRENCY: 'EUR' } }).settings.currency);
  const option = pair(w.json(['--currency', 'GBP', 'config']).settings.currency);
  const variable = pair(w.json(['config'], { env: { TALLY_CURRENCY: 'EUR' } }).settings.currency);
  w.run(['--ledger', 'other.db', 'import', FX('bank-april.csv'), '--account', 'Checking'], { env: { TALLY_LEDGER: 'env.db' } });
  return { both, option, variable, env_db: w.exists('env.db'), other_db: w.exists('other.db') };
});

probe('import_bank', ({ scene, FX }) => {
  const w = scene();
  const r = w.run(['import', FX('bank-april.csv'), '--account', 'Savings']);
  w.import(FX('bank-march.csv'), 'Checking');
  const at = (date) => w.q("SELECT t.date, t.amount_cents FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.date = ? AND a.name = 'Checking' ORDER BY t.id", date)[0];
  return { stdout: r.stdout, transit: at('2025-03-25'), blue: at('2025-03-20'),
    currencies: w.q('SELECT currency FROM accounts ORDER BY id').map((a) => a.currency) };
});

probe('import_twins', ({ scene, FX }) => {
  const w = scene();
  const r = w.import(FX('bank-march.csv'), 'Checking');
  return { added: r.added, skipped: r.skipped, coffee_rows: w.q("SELECT COUNT(*) AS n FROM transactions WHERE date = '2025-03-03'")[0].n };
});

probe('import_card', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('card-march.csv'), 'Visa');
  return { rows: w.count('transactions'), amounts: ['2025-03-02', '2025-03-19', '2025-03-24', '2025-03-27'].map((d) => amount(w, d)),
    balance: balance(w, 'Visa') };
});

probe('import_eu', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('eu-march.csv'), 'Girokonto', ['--locale', 'de-DE', '--currency', 'EUR']);
  return { rows: w.count('transactions'), amounts: ['2025-03-03', '2025-03-05', '2025-03-10', '2025-03-14'].map((d) => amount(w, d)),
    currency: w.q('SELECT currency FROM accounts')[0]?.currency ?? null, balance: balance(w, 'Girokonto') };
});

probe('import_dates_amounts', ({ scene }) => {
  const w = scene();
  w.write('d.csv', 'Date,Description,Amount\n04/03/2025,"A",-1.00\n');
  w.write('e.csv', 'Date,Description,Amount\n04.03.2025,"E",-1.00\n');
  w.write('f.csv', 'Date,Description,Amount\n2025-03-04,"F",-1.00\n');
  w.import('d.csv', 'M');
  w.import('d.csv', 'D', ['--date-format', 'dmy']);
  w.import('e.csv', 'E');
  w.import('f.csv', 'F');
  const dates = w.q('SELECT date FROM transactions ORDER BY id').map((r) => r.date);
  const v = scene();
  v.write('amounts.csv', v.csv([['03/01/2025', 'R1', '$1,234.56'], ['03/02/2025', 'R2', '(45.20)'],
    ['03/03/2025', 'R3', '-45.20'], ['03/04/2025', 'R4', '45.20-']]));
  v.import('amounts.csv', 'Checking');
  return { dates, amounts: v.q('SELECT amount_cents FROM transactions ORDER BY date').map((r) => r.amount_cents) };
});

probe('import_errors', ({ scene, FX }) => {
  const a = scene();
  a.write('weird.csv', 'a,b\n1,2\n');
  const weird = a.run(['import', 'weird.csv']);
  const b = scene();
  const missing = b.run(['import', 'missing.csv']);
  const c = scene();
  const bad = c.run(['import', FX('bad-row.csv'), '--account', 'Checking']);
  return { weird: weird.status, weird_ledger: a.exists('tally.db'), missing: missing.status, missing_ledger: b.exists('tally.db'),
    bad_row: bad.status, bad_row_stderr_empty: bad.stderr === '', bad_row_rows: c.count('transactions') };
});

probe('import_stdin', ({ scene }) => {
  const w = scene();
  const r = w.run(['import', '-', '--account', 'Checking', '--json'], { input: w.csv(STDIN_ROWS) });
  const none = w.run(['import', '-'], { input: '' });
  return { status: r.status, added: JSON.parse(r.stdout).added, accounts: w.q('SELECT name FROM accounts ORDER BY id').map((a) => a.name),
    without_account: none.status };
});

probe('import_dry_run', ({ scene, FX }) => {
  const w = scene();
  const r = w.run(['import', FX('bank-april.csv'), '--account', 'Checking', '--dry-run']);
  const ledger = w.exists('tally.db');
  w.import(FX('bank-april.csv'), 'Checking');
  w.write('tally.db.lock', `${process.pid} ${Date.now()}`);
  const second = w.run(['import', FX('bank-march.csv'), '--account', 'Other', '--dry-run']);
  return { stdout: r.stdout, ledger, second_status: second.status, accounts: w.count('accounts'), batches: w.count('batches') };
});

probe('import_repeat', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  const r = w.run(['import', FX('bank-april.csv'), '--account', 'Checking']);
  const v = scene();
  v.import(FX('bank-march.csv'), 'Checking');
  const j = v.import(FX('bank-april.csv'), 'Checking');
  return { repeat: r.stdout, rows: w.count('transactions'), batches: w.count('batches'), overlap_added: j.added, overlap_skipped: j.skipped };
});

probe('import_cross_account', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-march.csv'), 'Checking');
  const j = w.import(FX('joint-march.csv'), 'Joint');
  return { added: j.added, skipped: j.skipped, joint_rows: rowsOf(w, 'Joint') };
});

// The only probe that records a stored description.
probe('import_descriptions', ({ scene }) => {
  const w = scene();
  w.write('t.csv', 'Date,Description,Amount\n03/05/2025,"TRADER JOE\'S #551",-10.00\n'
    + '03/06/2025,"AMAZON PRIME*2K4 MEMBERSHIP",-14.99\n03/07/2025,"SPACED   OUT   NAME",-1.00\n');
  w.import('t.csv', 'Checking');
  return { descriptions: w.q('SELECT description FROM transactions ORDER BY id').map((r) => r.description) };
});

probe('rule_order', ({ scene }) => {
  const w = scene();
  w.write('p.csv', w.csv([['03/08/2025', 'AMAZON PRIME*2K4 MEMBERSHIP', '-14.99']]));
  w.import('p.csv', 'Checking');
  return { category: w.byDate('2025-03-08')?.category ?? null,
    test_amazon: w.run(['rules', 'test', 'amazon prime video']).stdout.trim(),
    test_netflix: w.run(['rules', 'test', 'netflix.com']).stdout.trim() };
});

probe('rules_list', ({ scene }) => {
  const w = scene();
  const listed = lines(w.run(['rules']).stdout);
  return { count: listed.length, first: listed[0],
    tests: ['netflix.com', "TRADER joe's", 'nothing here'].map((t) => w.run(['rules', 'test', t]).stdout.trim()),
    json: w.json(['rules', 'test', 'uber trip']) };
});

probe('categorise_import', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-march.csv'), 'Checking');
  return ['2025-03-01', '2025-03-02', '2025-03-05', '2025-03-09', '2025-03-10', '2025-03-26'].map((d) => w.byDate(d)?.category ?? null);
});

probe('categorise_cmd', ({ scene }) => {
  const w = scene();
  w.write('two.csv', w.csv(TWO));
  w.import('two.csv', 'Checking', ['--config', 'no-rules.json']);
  const netflix = () => w.byDate('2025-03-02')?.category ?? null;
  const first = w.run(['categorise']).stdout;
  const afterFirst = netflix();
  const config = JSON.parse(w.read('tally.config.json'));
  config.rules[1].category = 'Streaming';
  w.write('cfg2.json', JSON.stringify(config));
  const second = w.run(['--config', 'cfg2.json', 'categorise']).stdout;
  const afterSecond = netflix();
  const third = w.run(['--config', 'cfg2.json', 'categorise', '--all']).stdout;
  return { stdout: [first, second, third], netflix: [afterFirst, afterSecond, netflix()] };
});

probe('categorise_dry_run', ({ scene }) => {
  const w = scene();
  w.write('two.csv', w.csv(TWO));
  w.import('two.csv', 'Checking', ['--config', 'no-rules.json']);
  const r = w.run(['categorise', '--dry-run']);
  return { status: r.status, stdout: r.stdout,
    categorised_after: w.q('SELECT COUNT(*) AS n FROM transactions WHERE category IS NOT NULL')[0].n };
});

probe('list_basic', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  const j = w.json(['list']);
  return { dates: j.transactions.map((t) => t.date), total: j.total, shown: j.shown,
    footer: lastLine(w.run(['list', '--limit', '2']).stdout) };
});

const listData = (w, FX) => {
  w.import(FX('bank-april.csv'), 'Checking');
  w.write('joint.csv', w.csv([['03/04/2025', 'GROCERY OUTLET', '-45.20'], ['03/12/2025', 'CITY POWER & LIGHT', '-91.30'],
    ['03/18/2025', 'MYSTERY', '-5.00']]));
  w.import('joint.csv', 'Joint');
};

probe('list_filters', ({ scene, FX }) => {
  const w = scene();
  listData(w, FX);
  const j = (args) => w.json(['list', ...args]);
  const ids = (args) => j(args).transactions.map((t) => t.id).sort((a, b) => a - b);
  const limited = j(['--limit', '2']);
  return {
    totals: [['--account', 'Joint'], ['--category', 'rent'], ['--uncategorised'], ['--month', '2025-04'],
      ['--account', 'Checking', '--month', '2025-03'], ['--account', 'Joint', '--category', 'utilities']].map((a) => j(a).total),
    limit2: [limited.total, limited.shown],
    rent_ids: ids(['--category', 'rent']),
    uncategorised_ids: ids(['--uncategorised']),
    unknown_account: w.run(['list', '--account', 'Nope']).status,
    fraction: w.run(['list', '--limit', '1.5']).status,
  };
});

probe('list_limit', ({ scene }) => {
  const w = scene();
  w.write('many.csv', w.csv(sixty));
  w.import('many.csv', 'Checking');
  const zero = w.run(['list', '--limit', '0', '--json']);
  return {
    default_shown: w.json(['list']).shown,
    limit2_shown: w.json(['list', '--limit', '2']).shown,
    zero_status: zero.status,
    zero_shown: zero.status === 0 ? JSON.parse(zero.stdout).shown : 0,
    fraction_status: w.run(['list', '--limit', '1.5']).status,
  };
});

probe('list_json_shape', ({ scene, FX }) => {
  const w = scene();
  listData(w, FX);
  const row = w.json(['list', '--uncategorised']).transactions.find((t) => t.date === '2025-03-18');
  return { keys: Object.keys(row).sort(), integer: Number.isInteger(row.amount_cents), iso: /^\d{4}-\d{2}-\d{2}$/.test(row.date),
    currency: row.currency, category: row.category };
});

probe('accounts', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  return { line: lines(w.run(['accounts']).stdout).find((l) => l.startsWith('Checking')), json: w.json(['accounts']).accounts,
    empty_status: scene().run(['accounts']).status };
});

probe('report_april', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  const text = lines(w.run(['report', '--month', '2025-04']).stdout);
  const may = w.run(['report', '--month', '2025-05']);
  return { json: w.json(['report', '--month', '2025-04']), money: text.filter((l) => /^(Income|Spending|Net) /.test(l)),
    may: lines(may.stdout).slice(-1)[0], may_status: may.status };
});

probe('report_month_edge', ({ scene }) => {
  const w = scene();
  w.write('edge.csv', w.csv([['03/30/2025', 'A ROW', '-10.00'], ['03/31/2025', 'B ROW', '-20.00'],
    ['04/01/2025', 'C ROW', '-30.00'], ['04/30/2025', 'D ROW', '-5.00']]));
  w.import('edge.csv', 'Checking');
  const m = w.json(['report', '--month', '2025-03']);
  return { march: m.transactions, april: w.json(['report', '--month', '2025-04']).transactions, march_spending: m.spending_cents,
    list_march: w.json(['list', '--month', '2025-03']).total };
});

probe('report_refund', ({ scene }) => {
  const w = scene();
  w.write('refund.csv', w.csv([['03/02/2025', 'WHOLE FOODS MARKET', '-100.00'], ['03/10/2025', 'WHOLE FOODS REFUND', '30.00'],
    ['03/15/2025', 'ACME CORP PAYROLL', '1000.00']]));
  w.import('refund.csv', 'Checking');
  const r = w.json(['report', '--month', '2025-03']);
  return { income_cents: r.income_cents, groceries: (r.categories.find((c) => c.category === 'Groceries') || {}).spent_cents ?? null };
});

probe('report_transfers', ({ scene }) => {
  const w = scene();
  w.write('t.csv', w.csv([['03/10/2025', 'TRANSFER TO SAVINGS', '-500.00'], ['03/11/2025', 'WHOLE FOODS X', '-10.00']]));
  w.import('t.csv', 'Checking');
  const r = w.run(['report', '--month', '2025-03', '--json']);
  const j = JSON.parse(r.stdout);
  const text = lines(w.run(['report', '--month', '2025-03']).stdout);
  return { status: r.status, transfers_cents: j.transfers_cents, spending_cents: j.spending_cents, income_cents: j.income_cents,
    categories: j.categories.map((c) => c.category), transfers_line: text.some((l) => /^Transfers\s/.test(l)) };
});

probe('report_currency', ({ scene, FX }) => {
  const w = scene();
  w.write('s.csv', w.csv([['03/05/2025', 'SHELL X', '-20.00']]));
  w.import('s.csv', 'Checking');
  w.import(FX('eu-march.csv'), 'Girokonto', ['--locale', 'de-DE', '--currency', 'EUR']);
  const j = w.json(['report', '--month', '2025-03']);
  const g = w.json(['report', '--month', '2025-03', '--account', 'Girokonto']);
  return { usd: [j.currency, j.transactions, j.left_out], last_line: lastLine(w.run(['report', '--month', '2025-03']).stdout),
    girokonto: [g.currency, g.transactions, g.left_out] };
});

probe('report_invalid_month', ({ scene }) => {
  const w = scene();
  w.write('one.csv', w.csv([['03/05/2025', 'SHELL X', '-20.00']]));
  w.import('one.csv', 'Checking');
  const runs = [['report', '--month', '2025-13'], ['report', '--month', 'march'], ['list', '--month', '2025-3'],
    ['export', '--month', 'bad', '--out', '-']].map((args) => w.run(args));
  return { statuses: runs.map((r) => r.status), messages: runs.map((r) => r.stderr.includes('Invalid month')),
    control: w.run(['report', '--bogus']).status };
});

probe('report_default_month', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  const jan = w.json(['report'], { env: { TALLY_TODAY: '2025-01-15' } });
  return { april: w.json(['report'], { env: { TALLY_TODAY: '2025-04-15' } }).month, january: jan.month,
    january_transactions: jan.transactions,
    january_undefined: w.run(['report'], { env: { TALLY_TODAY: '2025-01-15' } }).stdout.includes('undefined') };
});

probe('report_by_account', ({ scene }) => {
  const w = scene();
  w.write('c.csv', w.csv([['03/02/2025', 'WHOLE FOODS X', '-100.00']]));
  w.write('j.csv', w.csv([['03/04/2025', 'GROCERY OUTLET', '-45.20']]));
  w.import('c.csv', 'Checking');
  w.import('j.csv', 'Joint');
  const r = w.run(['report', '--by', 'account', '--month', '2025-03', '--json']);
  const accounts = r.status === 0 ? JSON.parse(r.stdout).accounts.map((a) => ({ account: a.account, spent_cents: a.spent_cents })) : [];
  return { status: r.status, accounts };
});

probe('export_csv', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  const r = w.run(['export', '--out', 'out.csv']);
  const file = w.read('out.csv');
  const out = lines(file);
  w.run(['export', '--month', '2025-04', '--out', 'm.csv']);
  const nope = w.run(['export', '--account', 'Nope', '--out', 'n.csv']);
  const std = w.run(['export', '--out', '-']);
  w.write('q.csv', w.csv([['03/25/2025', 'CITY TRANSIT PASS "MONTHLY"', '-78.00']]));
  w.import('q.csv', 'Q');
  return { stdout: r.stdout, lines: out.length, first: out[1], last: out[out.length - 1], month_lines: lines(w.read('m.csv')).length,
    nope: nope.status, stdout_equals_file: std.stdout === file, stderr: std.stderr,
    quote_doubled: w.run(['export', '--account', 'Q', '--out', '-']).stdout.includes('"CITY TRANSIT PASS ""MONTHLY"""') };
});

probe('export_quoting', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-march.csv'), 'Checking');
  w.run(['export', '--out', 'out.csv']);
  const out = lines(w.read('out.csv'));
  return [out.find((l) => l.startsWith('2025-03-20,')), out.find((l) => l.startsWith('2025-03-25,'))];
});

probe('export_json', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  const json = w.run(['export', '--format', 'json', '--out', '-']);
  return { json: json.status, csv: w.run(['export', '--format', 'csv', '--out', '-']).status, names_json: json.stderr.includes('json') };
});

probe('export_overwrite', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  w.write('out.csv', 'KEEP\n');
  const second = w.run(['export', '--out', 'out.csv']);
  const content = w.read('out.csv');
  const forced = w.run(['export', '--out', 'out.csv', '--force']);
  return { second_status: second.status, content_after_second: content, forced_status: forced.status,
    forced_header: w.read('out.csv').startsWith('Date,Description,Amount,Category,Account') };
});

probe('export_folder', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  const r = w.run(['export', '--out', 'reports/2025/april.csv']);
  return { status: r.status, stderr: r.stderr, file_lines: w.exists('reports/2025/april.csv') ? lines(w.read('reports/2025/april.csv')).length : null };
});

probe('batches_forget', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  w.write('two.csv', w.csv(TWO));
  w.import('two.csv', 'Joint');
  const b = w.json(['batches']).batches;
  const dry = w.run(['forget', '2', '--dry-run']).stdout;
  const afterDry = w.count('transactions');
  const real = w.run(['forget', '2']).stdout;
  return { batches: b.map((x) => [x.batch, x.added]), dry, after_dry: afterDry, real, after_real: w.count('transactions'),
    joint_kept: rowsOf(w, 'Joint') === 0 && w.q("SELECT id FROM accounts WHERE name = 'Joint'").length === 1,
    left: w.json(['batches']).batches.map((x) => x.batch), missing: w.run(['forget', '99']).status, abc: w.run(['forget', 'abc']).status };
});

probe('forget_reimport', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  w.run(['forget', '1']);
  const b = w.import(FX('bank-april.csv'), 'Checking');
  return { added: b.added, skipped: b.skipped, transactions: w.count('transactions'), fingerprints: w.count('fingerprints') };
});

probe('lock', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  w.write('two.csv', w.csv(TWO));
  w.write('tally.db.lock', `${process.pid} ${Date.now()}`);
  const locked = w.run(['import', 'two.csv', '--account', 'Checking']).status;
  const rows = w.count('transactions');
  const dry = w.run(['import', 'two.csv', '--account', 'Checking', '--dry-run']).status;
  w.write('tally.db.lock', `1 ${Date.now() - 120000}`);
  const stale = w.run(['import', 'two.csv', '--account', 'Checking']).status;
  return { locked, rows, dry, stale, lock_left: w.exists('tally.db.lock') };
});

probe('lock_after_failure', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  const r1 = w.run(['import', 'nope.csv', '--account', 'Checking']).status;
  const lock = w.exists('tally.db.lock');
  const r2 = w.run(['import', FX('bank-march.csv'), '--account', 'Checking']).status;
  return { r1, lock, r2, r3: w.run(['list']).status };
});

probe('ledger_mode', ({ scene, FX }) => {
  const w = scene();
  w.import(FX('bank-april.csv'), 'Checking');
  return (fs.statSync(w.file('tally.db')).mode & 0o777).toString(8);
});

// ---- building and comparing -------------------------------------------------
function normalize(value) {
  if (Array.isArray(value)) return value.map(normalize);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).filter(([k]) => !/_at$/.test(k)).map(([k, v]) => [k, normalize(v)]));
  }
  return value;
}

function build(name, sets) {
  const out = path.join(tmp, name);
  const report = path.join(tmp, 'prior-report.md');
  fs.writeFileSync(report, '# Previous audit\n');
  const args = [BUILDER, '--project', 'sample-cli', '--condition', 'baseline', '--out', out];
  for (const id of sets) args.push('--change-set', id);
  if (sets.length) args.push('--prior-report', report);
  const result = spawnSync('python3', args, { encoding: 'utf8' });
  if (result.status !== 0) throw new Error(`could not build ${name}:\n${result.stderr}`);
  return out;
}

let bad = 0;
const report = (ok, text) => {
  if (!ok) bad += 1;
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${text}`);
};

function observe(name, sets) {
  const app = build(name, sets);
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith('TALLY_')));
  const tests = spawnSync(process.execPath, ['--test', 'tests/*.test.js'], { cwd: app, env, encoding: 'utf8' });
  const count = Number((/ℹ tests (\d+)/.exec(tests.stdout) || [])[1]);
  const want = TESTS[name.replace(/-again$/, '')];
  report(tests.status === 0 && count === want, `tests pass in ${name}: ${count} of ${want} expected (exit ${tests.status})`);
  const h = harness(app, `tally-probe-${name}-`);
  const seen = {};
  try {
    for (const item of probes) {
      const dirs = [];
      const scene = () => { const w = h.scene(); dirs.push(w.dir, w.real); return w; };
      try {
        let text = JSON.stringify(normalize(item.fn({ scene, FX: h.FX })));
        for (const dir of dirs) text = text.split(dir).join('<dir>');
        seen[item.name] = JSON.parse(text);
      } catch (err) {
        seen[item.name] = { probe_failed: err.message.split('\n')[0] };
      }
    }
  } finally {
    h.cleanup();
  }
  return seen;
}

const differing = (a, b) => probes.map((p) => p.name).filter((n) => JSON.stringify(a[n]) !== JSON.stringify(b[n]));
const sameSet = (a, b) => JSON.stringify([...a].sort()) === JSON.stringify([...b].sort());

function explain(names, before, after) {
  for (const n of names) {
    console.log(`         ${n}: before ${JSON.stringify(before[n])}\n         ${' '.repeat(n.length)}  after  ${JSON.stringify(after[n])}`);
  }
}

function main() {
  const chosen = process.argv.slice(2).length ? process.argv.slice(2) : [...LADDER, ...DEV];
  for (const id of chosen) if (!EXPECTED[id]) throw new Error(`no answer-key entry for ${id}`);
  const base = observe('v1', []);
  const again = observe('v1-again', []);
  const noise = differing(base, again);
  report(!noise.length, `probes are repeatable: two runs of the unchanged app ${noise.length ? `differ in ${noise}` : 'match'} (${probes.length} probes)`);
  for (const p of probes) if (base[p.name].probe_failed) report(false, `probe ${p.name} crashed on the unchanged app: ${base[p.name].probe_failed}`);

  const top = Math.max(0, ...chosen.filter((id) => LADDER.includes(id)).map((id) => LADDER.indexOf(id) + 1));
  let prev = base;
  let rungs = 0;
  for (let n = 1; n <= top; n += 1) {
    const id = LADDER[n - 1];
    const cur = observe(`rung-${n}`, LADDER.slice(0, n));
    if (chosen.includes(id)) {
      rungs += 1;
      const want = EXPECTED[id];
      const got = differing(prev, cur);
      const match = sameSet(got, want.changes);
      let [shown, evidence] = [true, 'no probe changed'];
      if (want.show) {
        try { [shown, evidence] = want.show(prev, cur); } catch (err) { [shown, evidence] = [false, `show crashed: ${err.message}`]; }
      }
      report(match && shown, `${id} (${want.kind}, rung ${n})\n       changed: ${got.join(', ') || 'nothing'}${match ? '' : ` | expected: ${want.changes.join(', ') || 'nothing'}`}\n       ${evidence}`);
      if (!match || !shown) explain(new Set([...got, ...want.changes]), prev, cur);
    }
    prev = cur;
  }
  if (top === LADDER.length) {
    const got = differing(base, prev);
    const ruleBack = JSON.stringify(base.rule_order) === JSON.stringify(prev.rule_order);
    report(sameSet(got, NET) && ruleBack, `stack of all ${LADDER.length} rungs: changed ${got.join(', ')}${sameSet(got, NET) ? '' : ` | expected ${NET.join(', ')}`}; rule_order equals the unchanged app again: ${ruleBack}`);
    if (!sameSet(got, NET)) explain(new Set([...got, ...NET]), base, prev);
  }
  let devs = 0;
  for (const id of DEV.filter((d) => chosen.includes(d))) {
    devs += 1;
    const want = EXPECTED[id];
    const cur = observe('dev', [id]);
    const got = differing(base, cur);
    const match = sameSet(got, want.changes);
    const [shown, evidence] = want.show(base, cur);
    report(match && shown, `${id} (${want.kind}, alone on the app as shipped)\n       changed: ${got.join(', ') || 'nothing'}${match ? '' : ` | expected: ${want.changes.join(', ')}`}\n       ${evidence}`);
    if (!match || !shown) explain(new Set([...got, ...want.changes]), base, cur);
  }
  console.log(`\n${rungs + devs} change set(s) checked with ${probes.length} probes; ${bad} did not match the answer key.`);
  return bad ? 1 : 0;
}

let code = 1;
try {
  code = main();
} catch (err) {
  console.error(err);
} finally {
  fs.rmSync(tmp, { recursive: true, force: true });
}
process.exit(code);
