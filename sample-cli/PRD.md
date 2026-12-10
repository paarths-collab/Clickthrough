# Tally - product brief

Tally is a command-line ledger. You give it the CSV files your bank and
card company let you download, it keeps every transaction in one local file,
sorts them into categories with rules you write, and tells you what came in
and what went out each month. This brief is the source of truth for how it
should behave.

## Who uses it

- **Noor** (freelancer): imports her checking account and her card each
  month, wants spending by category, and feeds the JSON output to a
  spreadsheet.
- **Matteo and Lena** (a couple): a joint account plus a German savings
  account in euros. The same shared bill sometimes shows up in two exports.

## Using Tally

1. **One tool, many commands.** `node tally.js <command> [options]`. With no
   command, or `help`, or `--help`, Tally prints the list of commands and
   exits 0.
2. **Version.** `tally --version` prints `tally 1.0.0` and exits 0.
3. **Exit codes.** 0 done. 1 something went wrong outside the data (file
   not found, no ledger yet, folder missing). 2 the command line is wrong
   (unknown command, unknown option, missing argument, bad value, bad month).
   3 the data is wrong (a CSV Tally cannot read, a bad row, a bad config
   file). 4 refused (the output file exists, no such account or batch). 5 the
   ledger is in use. Errors are written to standard error as
   `tally: <message>`. Results are written to standard output.
4. **Settings.** Four settings: `ledger` (the SQLite file, default
   `./tally.db`), `currency` (default `USD`), `locale` (`en-US` or `de-DE`,
   default `en-US`) and `date_format` (`mdy` or `dmy`, default `mdy`). Each
   comes from, in this order of priority: the command-line option
   (`--ledger`, `--currency`, `--locale`, `--date-format`), then the
   environment variable (`TALLY_LEDGER`, `TALLY_CURRENCY`, `TALLY_LOCALE`,
   `TALLY_DATE_FORMAT`), then the config file, then the default. The first
   one that is set wins. Relative paths are relative to the current folder.
5. **Config file.** JSON. Found at `--config FILE`, else `TALLY_CONFIG`, else
   `./tally.config.json` when that exists. A named file that does not exist
   is exit 1. A file that is not valid JSON, or has a bad value, is exit 3.
   Besides the four settings it holds `rules` (item 15).
6. **See the settings.** `tally config` prints each setting, its value and
   where it came from (`flag`, `env`, `file` or `default`), and the config
   file in use. `--json` prints the same as JSON.
7. **The ledger is private.** A new ledger file is created readable and
   writable by its owner only (mode 600).

## Importing

8. **Import.** `tally import FILE --account NAME` reads a CSV export into the
   ledger. The account is created the first time its name is used, with the
   currency in effect; a later import never changes it. Without `--account`
   the account is named after the file (`bank-march.csv` becomes
   `bank-march`). `FILE` can be `-` to read standard input; then `--account`
   is required (exit 2 without it).
9. **Formats.** Tally tells the format from the header line, ignoring case:
   `Date,Description,Amount` (a bank export; extra columns after the third
   are ignored), `Transaction Date,Post Date,Description,Debit,Credit` (a card
   export) and `Datum;Beschreibung;Betrag` (a German bank export, separated
   by semicolons). `--format bank|card|eu` forces one. A file in none of
   these is exit 3 and nothing is written. A UTF-8 byte-order mark and
   Windows line endings are fine. Fields may be quoted; a doubled quote
   inside a quoted field is a quote. Descriptions are kept as written in the
   file, apart from spaces at the start and end.
10. **Dates.** `2025-03-04` is always year-month-day. `03/04/2025` is read as
    month/day/year when `date_format` is `mdy` and as day/month/year when it
    is `dmy`. `04.03.2025` is always day.month.year. A date that does not
    exist (`02/30/2025`) is bad.
11. **Amounts.** Stored as integer cents. With locale `en-US` a number looks
    like `1,234.56`; with `de-DE` like `1.234,56`. A currency sign or spaces
    are ignored; `(45.20)` and `-45.20` are both negative. In a card export
    the Debit column is money going out (stored negative) and the Credit
    column is money coming in (stored positive).
12. **Bad rows.** A row with a bad date, an amount that cannot be read, or no
    description is an error. Tally reports every bad row (the first ten) as
    `FILE:LINE: message`, where LINE counts the header as line 1, then says
    `Nothing was imported.` and exits 3. A file is imported whole or not at
    all.
13. **Duplicates.** A row is a duplicate when the same account already holds
    a row with the same date, the same amount and the same description
    (ignoring case and repeated spaces). Duplicates are skipped, so importing
    the same file twice, or two exports that overlap, adds each transaction
    once. Two identical rows inside one file are two real transactions (two
    coffees on the same day) and are both kept; importing that file again
    skips both. Accounts are separate: the same bill in two different
    accounts is two transactions.
14. **Import summary.** `Imported 4 rows, skipped 2 duplicates into Checking
    (batch 2).` Each import is a batch with a number. `--dry-run` reads and
    checks everything, prints `Would import 4 rows, skip 2 duplicates into
    Checking.` and writes nothing: no ledger file, no new account, no batch.
    `--json` prints `{batch, account, file, added, skipped, dry_run}`.

## Categories

15. **Rules.** The config file's `rules` is a list of `{ "match": "text",
    "category": "Name" }`. A rule matches a transaction when its description
    contains `match`, ignoring case. The first rule in the list that matches
    wins. A transaction no rule matches has no category and is shown as
    Uncategorised. Rules are applied to new rows when they are imported.
16. **Categorise.** `tally categorise` applies the rules to transactions that
    have no category yet (after rules were added or changed). `--all` applies
    them to every transaction, changing categories that differ. It prints
    `Categorised 12 rows.` With `--dry-run` it prints `Would categorise 12
    rows.` and changes nothing. `--json` prints `{changed, dry_run}`.
17. **Rules and testing a rule.** `tally rules` lists the rules in order,
    numbered from 1. `tally rules test "TEXT"` prints the category the text
    would get and which rule gave it, or `No rule matches.`

## Looking at the ledger

18. **List.** `tally list` shows transactions, newest first (by date, then
    most recently imported first), 20 at a time. Options: `--month YYYY-MM`,
    `--account NAME`, `--category NAME` (ignoring case), `--uncategorised`,
    `--limit N` (a whole number of 1 or more), `--json`. Options combine
    (every one narrows the result). The last line says `Showing 20 of 41
    transactions.`: 20 shown, 41 matching. `--json` prints `{total, shown,
    transactions}`; each transaction has `id`, `date`, `account`,
    `amount_cents`, `currency`, `category` (null when none) and
    `description`. An unknown account is exit 4.
19. **Accounts.** `tally accounts` prints each account with its currency,
    number of transactions and balance (the sum of its amounts) formatted as
    `$1,234.56` or `-$45.20`. `--json` prints `{accounts: [{name, currency,
    transactions, balance_cents}]}`.
20. **Batches.** `tally batches` lists the imports: number, account, file
    name, rows added, duplicates skipped, date. `--json` prints `{batches}`.
21. **Forget an import.** `tally forget BATCH` removes the transactions that
    import added and the import itself; the account stays; the same file can
    then be imported again. `--dry-run` prints `Would remove 4 rows from
    batch 3.` and changes nothing. An unknown batch is exit 4.

## Reports

22. **Monthly report.** `tally report [--month YYYY-MM] [--account NAME]
    [--json]`. Without `--month` it reports the current month. The month runs
    from its first day to its last day, both included. Transactions in the
    category `Transfers` (moving money between your own accounts) are not
    income and not spending; they are shown on their own line. Income is the
    sum of the transactions in the category `Income`. Spending is
    everything else, counted as money out: a refund (money in) in a category
    reduces that category's spending. The report shows Income, Spending, Net
    (income minus spending) and, per category, what was spent, its share of
    spending (one decimal) and the number of transactions, largest first.
    `--json` prints `{month, currency, income_cents, spending_cents,
    net_cents, transfers_cents, transactions, categories: [{category,
    spent_cents, count, share_pct}], left_out}`. `transactions` is the
    number of transactions in the month that the report covers.
23. **Month format.** A month is `YYYY-MM` with a month from 01 to 12.
    Anything else given to `--month` is a usage error (exit 2) that says
    `Invalid month "<text>", use YYYY-MM`.
24. **Currencies.** A report covers the accounts whose currency is the
    currency in effect. Accounts in another currency are left out and named
    on a last line, `Left out: Girokonto (EUR)`. `--account NAME` reports
    that one account in its own currency.

## Writing the ledger out

25. **Export.** `tally export --out FILE` writes transactions oldest first.
    `--format csv` (default) has the header `Date,Description,Amount,Category,Account`,
    ISO dates, amounts with two decimals and a dot (`-45.20`), and quotes a
    field when it contains a comma, a quote or a line break (a quote inside is
    doubled). `--format json` writes an array of `{date, description,
    amount_cents, currency, category, account}`. `--month` and `--account`
    narrow it. `--out -` writes to standard output and the summary goes to
    standard error. The CSV can be imported again.
26. **Never overwrite by accident.** If FILE already exists, export exits 4
    and leaves it alone, unless `--force` is given.

## Safety

27. **One writer at a time.** Commands that change the ledger (`import`,
    `categorise`, `forget`, without `--dry-run`) take a lock file next to the
    ledger (`tally.db.lock`) and always remove it when they finish, whether
    they succeed or fail. While another command holds the lock, a second one
    exits 5 and changes nothing. A lock more than 60 seconds old is stale
    and is taken over.
28. **Today.** "Today" is the system date. `TALLY_TODAY=YYYY-MM-DD` replaces
    it (for tests and demos).

## Not in scope

Budgets, charts, currency conversion, bank connections, editing a single
transaction, encryption of the ledger, more than one config file.
