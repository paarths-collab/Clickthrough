#!/usr/bin/env node
'use strict';
const emitWarning = process.emitWarning;
process.emitWarning = (warning, ...rest) => {
  if (String(warning).includes('SQLite')) return undefined;
  return emitWarning.call(process, warning, ...rest);
};
const { parseArgs } = require('node:util');
const { TallyError } = require('./format');
const { resolveSettings } = require('./config');
const { importCommand, forgetCommand } = require('./importer');
const { categoriseCommand } = require('./rules');
const { reportCommand } = require('./report');
const { list, accounts, exportCommand, rulesCommand, configCommand, batches } = require('./commands');

const VERSION = '0.9.0';

const OPTIONS = {
  config: { type: 'string' },
  ledger: { type: 'string' },
  currency: { type: 'string' },
  locale: { type: 'string' },
  'date-format': { type: 'string' },
  account: { type: 'string' },
  format: { type: 'string' },
  month: { type: 'string' },
  category: { type: 'string' },
  limit: { type: 'string' },
  out: { type: 'string' },
  json: { type: 'boolean' },
  'dry-run': { type: 'boolean' },
  uncategorised: { type: 'boolean' },
  all: { type: 'boolean' },
  force: { type: 'boolean' },
  help: { type: 'boolean' },
  version: { type: 'boolean' },
};

const USAGE = `Tally - a small ledger for bank and card CSV exports

Usage: tally <command> [options]

Commands:
  import FILE|-       Read a CSV export into the ledger
  list                Show transactions, newest first
  accounts            Show accounts and balances
  categorise          Apply the rules to transactions
  rules [test TEXT]   Show the rules, or the category a text would get
  report              Income and spending for one month
  export              Write transactions to CSV or JSON
  batches             List imports
  forget BATCH        Remove one import
  config              Show the settings in effect
  help                Show this text

Global options:
  --config FILE  --ledger FILE  --currency CODE  --locale en-US|de-DE
  --date-format mdy|dmy  --json  --dry-run

Export formats: csv|json
`;

const COMMANDS = {
  import: importCommand,
  list,
  accounts,
  categorise: categoriseCommand,
  rules: rulesCommand,
  report: reportCommand,
  export: exportCommand,
  batches,
  forget: forgetCommand,
  config: configCommand,
};

function main(argv, env, cwd) {
  let parsed;
  try { parsed = parseArgs({ args: argv, allowPositionals: true, strict: true, options: OPTIONS }); }
  catch (error) { throw new TallyError(2, `unknown option "${(/'(--?[\w-]+)/.exec(error.message) || [])[1] || error.message}"`, true); }
  const { values: flags, positionals } = parsed;
  if (flags.version) { process.stdout.write(`tally ${VERSION}\n`); return; }
  const [command, ...args] = positionals;
  if (!command || command === 'help' || flags.help) { process.stdout.write(USAGE); return; }
  const ctx = { flags, args, env, cwd, ...resolveSettings(flags, env, cwd) };
  const run = Object.hasOwn(COMMANDS, command) ? COMMANDS[command] : undefined;
  if (!run) throw new TallyError(2, `unknown command "${command}"`, true);
  run(ctx);
}

try { main(process.argv.slice(2), process.env, process.cwd()); }
catch (error) {
  const known = error instanceof TallyError;
  process.stderr.write(`tally: ${known ? error.message : `unexpected error: ${error.message}`}\n`);
  if (known && error.hint) process.stderr.write('Try "tally help".\n');
  process.exitCode = known ? error.code : 1;
}
