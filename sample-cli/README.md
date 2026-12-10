# Tally

A small command-line ledger. Import the CSV files your bank and card
company give you, sort transactions into categories with your own rules, and
print a monthly report. Needs Node 22.13 or newer and nothing else.

`PRD.md` is the product brief and the source of truth for how Tally should
behave.

## Try it

```bash
npm run demo          # builds a demo ledger from fixtures/ and prints a report
node tally.js help    # the commands
```

The demo imports `fixtures/bank-march.csv` into an account called
`Checking` and `fixtures/card-march.csv` into `Visa`, then prints
`tally accounts` and the report for March 2025. Everything is written to
`tally.db` in this folder.

## Commands

| Command | What it does |
|---|---|
| `import FILE\|- [--account NAME] [--format bank\|card\|eu] [--dry-run] [--json]` | Read a CSV export into the ledger. |
| `list [--month YYYY-MM] [--account NAME] [--category NAME] [--uncategorised] [--limit N] [--json]` | Show transactions, newest first. |
| `accounts [--json]` | Accounts, transaction counts, balances. |
| `categorise [--all] [--dry-run] [--json]` | Apply the rules from the config file. |
| `rules [test TEXT] [--json]` | Show the rules, or the category a text would get. |
| `report [--month YYYY-MM] [--account NAME] [--json]` | Income, spending and categories for one month. |
| `export --out FILE\|- [--format csv\|json] [--month YYYY-MM] [--account NAME] [--force]` | Write transactions out. |
| `batches [--json]` | List imports. |
| `forget BATCH [--dry-run] [--json]` | Remove one import. |
| `config [--json]` | Show the settings in effect and where each came from. |

Global options for every command: `--config FILE`, `--ledger FILE`,
`--currency CODE`, `--locale en-US|de-DE`, `--date-format mdy|dmy`.

`tally --version` prints `tally 1.0.0`.

## Settings and the config file

Order of priority: option, then environment variable, then config file, then
default.

| Setting | Option | Environment variable | Config file key | Default |
|---|---|---|---|---|
| ledger file | `--ledger` | `TALLY_LEDGER` | `ledger` | `./tally.db` |
| currency | `--currency` | `TALLY_CURRENCY` | `currency` | `USD` |
| number style | `--locale` | `TALLY_LOCALE` | `locale` | `en-US` |
| slash dates | `--date-format` | `TALLY_DATE_FORMAT` | `date_format` | `mdy` |

The config file is `--config FILE`, else `TALLY_CONFIG`, else
`./tally.config.json`. This folder has an example with rules. A rule is
`{ "match": "netflix", "category": "Subscriptions" }`: it matches when the
description contains the text (any case), and the first rule that matches
wins.

Other environment variables: `TALLY_CONFIG` (the config file) and
`TALLY_TODAY=YYYY-MM-DD` (pretend today is that date).

## Exit codes

0 done, 1 outside problem (file or ledger missing), 2 wrong command line,
3 unreadable data, 4 refused, 5 ledger in use.

## Fixtures

| File | Account in the demo | What it is |
|---|---|---|
| `fixtures/bank-march.csv` | Checking | US bank export, March 2025, `MM/DD/YYYY` dates. |
| `fixtures/bank-april.csv` | Checking | Next export; its first two rows repeat the end of March. |
| `fixtures/card-march.csv` | Visa | Card export with Debit and Credit columns, a byte-order mark and Windows line endings. |
| `fixtures/joint-march.csv` | Joint | A joint account that shares two bills with the checking account. |
| `fixtures/eu-march.csv` | Girokonto | German export: semicolons, `DD.MM.YYYY`, `1.234,56`. Import with `--locale de-DE --currency EUR`. |
| `fixtures/bad-row.csv` | - | A file with bad rows, for trying the error messages. |

## Tests

`npm test` runs the tests in `tests/` with Node's built-in runner. They use
temporary ledgers and never touch `tally.db`.

## Scripts

| Script | What it does |
|---|---|
| `npm run seed` | Rebuild `tally.db` from the March fixtures. |
| `npm run demo` | Seed, then print accounts and the March report. |
| `npm run reset` | Delete `tally.db` and its lock file. |
| `npm start` | Print the command list. |
| `npm test` | Run the tests. |

## Files

| File | What |
|---|---|
| `tally.js` | Entry point: option parsing, command dispatch, exit codes. |
| `config.js` | Settings and the config file. |
| `db.js` | Ledger file, schema, lock file. |
| `csv.js` | CSV reading and writing. |
| `parse.js` | Dates, amounts, formats, rows. |
| `importer.js` | Import, duplicates, batches, forget. |
| `rules.js` | Rules and categorise. |
| `report.js` | Month ranges and the report. |
| `format.js` | Money and table formatting. |
| `commands.js` | The command bodies for list, accounts, export, rules, config. |
| `seed.js` | Builds the demo ledger. |
| `fixtures/` | Sample exports. |
| `tests/` | The test suite. |
