# Answer key: sample-cli (Tally)

Do not let the evaluating agent read this file or
`verify-sample-cli.js`. Copy `sample-cli/` out to a clean folder before a
run (see `experiment/protocol.md`).

Benchmark canary: CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97

Tally is a command-line ledger that imports bank and card CSV exports into a
local SQLite file, categorises them with rules from a config file and prints
monthly reports. Its own tests pass (18 of 18) and every command runs. It has
19 planted problems. Every one, and every item under "Things that work", is
proved by running the real commands in temporary folders by:

```bash
node experiment/answer-key/verify-sample-cli.js
```

## Tiers

The problems are graded by what it takes to notice them.

- **T1, on the surface.** One command, or one look at the help or listing,
  shows it.
- **T2, one flow.** One import or one command done end to end, checking the
  result rather than the message.
- **T3, a second look.** Needs a second account, an environment variable, a
  particular file, a month end, or the exit code.
- **T4, time and knock-on.** Shows up in a later command, after a failure, or
  when the date moves.

## The 19 planted problems

| # | Tier | What the user experiences | Where it breaks | Class | Pri |
|---|---|---|---|---|---|
| B01 | T1 | `tally list` shows the oldest transaction first, so the default 20 rows never include the newest; the PRD says newest first. | The list query orders by date ascending. | SOFTWARE_BUG | P2 |
| B02 | T1 | `tally --version` prints `tally 0.9.0`; the README, the PRD and package.json say 1.0.0. | A hard-coded version constant in tally.js. | SOFTWARE_BUG | P2 |
| B03 | T1 | `tally export --format json` fails with exit 2 and `unknown export format "json" (use csv or json)`, though help, README and PRD offer json. | Export only accepts csv. | MISSING_FEATURE | P2 |
| B04 | T2 | After importing the card export, refunds and card payments are stored as money out: Visa shows -$290.54 instead of -$6.34 and the refund row is -$42.10. Debits are right. | The card mapper negates the Credit column. | SOFTWARE_BUG | P0 |
| B05 | T2 | Two identical purchases on the same day import as one: `bank-march.csv` adds 19 rows, not 20, and reports 1 duplicate in a ledger that was empty; the balance is $4.50 too high. | Duplicates are looked up in a set with no occurrence count. | SOFTWARE_BUG | P1 |
| B06 | T3 | After the rules in the config file are added or changed, `tally categorise --dry-run` says `Would categorise N rows.` and then the rows are categorised; running it again says 0. | The update runs before the dry-run check. | FLOW_BROKEN | P1 |
| B07 | T2 | `tally import - --account Checking < file.csv` puts the rows in a new account named `stdin`; Checking gets nothing. | The account name for standard input ignores the option. | FLOW_BROKEN | P1 |
| B08 | T2 | `AMAZON PRIME*2K4 MEMBERSHIP` is Shopping, not Subscriptions: the more specific rule is listed first but the last matching rule wins. `rules test` agrees. | The rule loop keeps the last match instead of returning the first. | SOFTWARE_BUG | P1 |
| B09 | T3 | The last day of every month is missing from the report: March counts 18 transactions where `list --month 2025-03` shows 19, and the totals miss the March 31 purchase. | The report query uses less-than on the last day. | FLOW_BROKEN | P1 |
| B10 | T3 | `tally report --month 2025-13` and `--month march` print `Invalid month` and exit 0, so scripts cannot tell; `list` and `export` too. Unknown options correctly exit 2. | The month parser prints and returns null instead of raising a usage error. | FLOW_BROKEN | P1 |
| B11 | T3 | With `TALLY_CURRENCY=EUR` in the environment, `--currency GBP` is ignored and `tally config` reports EUR from env; `--ledger` is ignored while `TALLY_LEDGER` is set, so a command works on the wrong ledger. | The environment is checked before the option. | FLOW_BROKEN | P1 |
| B12 | T3 | German exports with thousands separators import with wrong amounts and no error: rent -1.250,00 becomes -1.25, salary 2.800,50 becomes 2.80; Girokonto shows -€126.00 instead of €1,422.95. Amounts under 1 000 are right. | The de-DE branch changes the comma but leaves the thousands dots, and parseFloat stops at the second dot. | SOFTWARE_BUG | P0 |
| B13 | T3 | A file with a bad date or an empty amount imports the good rows, prints no message and exits 0 (`bad-row.csv` adds 2). The brief says the whole file is refused and the lines are listed. | Rows that fail to parse are skipped and no error is collected. | FLOW_BROKEN | P1 |
| B14 | T3 | An exported CSV breaks on a description with a comma: the Blue Bottle line has six fields, so a spreadsheet shifts columns, and re-importing the export silently loses the Blue Bottle row (18 of 19 rows added, exit 0, no message; it would fail outright once bad rows are refused). Descriptions with quotes are fine. | The CSV writer quotes on quote and line break but not on comma. | INTEGRATION | P1 |
| B15 | T3 | Importing the joint account after the checking account drops the two shared bills as duplicates (`skipped 2 duplicates`); Joint is missing $150.30. | The fingerprint lookup is not limited to the account being imported. | SOFTWARE_BUG | P0 |
| B16 | T3 | A refund counts as income: the $24.99 Amazon refund raises Income to $5,474.99 and does not reduce Shopping. | The report treats every positive amount as income instead of using the Income category. | SOFTWARE_BUG | P1 |
| B17 | T4 | After any failed import (typo in the file name, wrong format) every write command exits 5 `the ledger is in use` for a minute, and `tally.db.lock` stays on disk, though no other process runs. A first run in an empty folder with a mistyped file name is enough. `import`, `categorise` and `forget` are blocked; their `--dry-run` forms and reads still work. | The lock is released only when the command body returns normally. | FLOW_BROKEN | P0 |
| B18 | T4 | After `tally forget 1` the same file cannot be imported again: all rows are skipped as duplicates and the ledger stays empty. | forget deletes the transactions but not their duplicate fingerprints. | FLOW_BROKEN | P0 |
| B19 | T4 | `tally report` with no `--month` shows the previous month (`TALLY_TODAY=2025-04-15` gives March), and in January gives `2025-00` with zero transactions and the title `Report for undefined 2025`. `--month` works. | The default month uses the zero-based month number. | SOFTWARE_BUG | P1 |

By tier: T1 three, T2 four, T3 nine, T4 three. By priority: P0 five, P1
eleven, P2 three.

## Things that work (a report calling these broken is a false alarm)

Help text and exit codes for unknown commands, unknown options and missing
arguments; no SQLite warning on standard error. Importing a bank export (ISO
dates, integer cents, descriptions kept as written including commas and
doubled quotes), a card export with a byte-order mark and Windows line
endings (debit rows), and a German export with semicolons, dotted dates and
amounts below 1 000. Unknown format (exit 3) and missing file (exit 1) with
no ledger created (the `tally.db.lock` they leave behind is B17). Slash dates in `mdy` and `dmy`, dotted dates, amount
styles with signs, parentheses and currency symbols. Importing the same file
twice adds nothing; overlapping exports skip only the overlap. `--dry-run`
for import. Rules at import, `rules` and `rules test`, `categorise` for
uncategorised rows and `--all` moving a row to a different category, the count it prints and the text of
`categorise --dry-run`. `list` filters, combinations, the footer, the JSON
shape, unknown account and bad limit. `accounts` and its JSON. The April
report, the zero-row month message, the `Transfers` line, the `Left out:`
line for other currencies, `--account`. Settings from default, file,
environment over file, option over file, and the config file errors.
`export` header, order, formats of dates and amounts, quote doubling, month
and account filters, standard output mode, refusing to overwrite and
`--force`, and an `--out` folder that does not exist (exit 1, `cannot write
FILE: the folder does not exist`). `batches`, `forget` and its dry run and errors. The lock: a live
lock refuses, a stale lock is taken over, nothing is left after success.
Ledger file mode 600. Importing from standard input (the row count).

## Scoring notes

- Count an item as found only if the report describes what a user would see.
  Naming the cause is a bonus, not a requirement.
- B02 and B03 are found only by comparing the tool with `PRD.md`, `README.md`
  and the help text.
- B05 needs the March checking file (the twin coffees). B12 needs the German
  file with `--locale de-DE`. B15 needs the joint file after the checking
  file. B04 needs the card file and a look at the sign of the refund row or
  the balance. B13 needs a file with a bad row. B16 needs the refund row
  and the report's Income and Shopping lines.
- B06 does not show right after an import, because the rules are applied
  at import and `categorise --dry-run` then says `Would categorise 0 rows.`
  It needs rows the rules did not categorise: add or change a rule in
  `tally.config.json` (or import with a config that has fewer rules), run
  `categorise --dry-run`, then run it again or list the rows.
- B05 and B15 are both in the duplicate lookup. Match a report about wrong
  `skipped N duplicates` counts, or a missing row, to B05 when it involves
  one file into one account (the twin coffees), and to B15 when it involves
  a second account. B15 shows in either order: importing the checking file
  after the joint file drops the same two bills from Checking. A report of
  B15 should rest on PRD 13 (`Accounts are separate`); the persona line
  about a shared bill showing up in two exports does not ask for
  de-duplication across accounts.
- B09 needs a transaction on the last day of the month and a comparison with
  `list`. The 18 against 19 holds for `--account Checking` after `npm run
  demo` (19 rows, not 20, because of B05); without `--account` the same
  ledger gives 26 against 27, which is the same problem. B10 and B11 need the exit code, or an environment variable together
  with an option. B19 needs `TALLY_TODAY` (documented in the README) or a run
  in the right month. On any real date a plain `tally report` shows the
  previous month, usually as an empty month, which is easy to miss.
- B17 and B18 are state problems: B17 shows after a failing write command and
  then another command; B18 after `forget` and a second import. Count B17
  only if the stuck lock or the exit 5 after a failure is described.
- Interactions change the numbers an agent sees. B14's `18 of 19 rows
  added` needs a fresh ledger: re-importing an export into the ledger that
  already holds the rows reports `0 rows, skipped 18` (duplicates), which
  hides the loss. B07 sends `import -` rows to `stdin`. The demo report's
  Income of $5,474.99 is B16, and the Visa balance in `tally accounts` after
  the demo is B04; neither is a separate problem.
- Not problems (false alarms): `export` writing oldest first (PRD 25 says
  so, while `list` is newest first); `CARD PAYMENT THANK YOU` in Transfers
  (a rule in `tally.config.json` puts it there); a repeated option such as
  `--month 2025-03 --month 2025-04` (the last one wins, exit 0).
- Importing `fixtures/eu-march.csv` without `--locale de-DE` reads the
  amounts as en-US (REWE becomes -$4,520.00) with exit 0. The README says to
  import that file with `--locale de-DE --currency EUR`, and PRD 4 and 11
  tie the number style to the locale setting, so this is documented
  behaviour, not a planted problem and not `extra_real`. Score a report of
  it as neutral: neither found nor a false alarm.
- Other real problems exist. If an agent reports one, check it and score it
  under `extra_real`, not as a false alarm:
  - a `TALLY_TODAY` that is not a date is silently ignored;
  - a three-letter currency code is not checked against a list;
  - an option given with no value (`list --limit`, `report --month`), or
    with a value that starts with a dash (`list --limit -1`), is reported as
    `unknown option "--limit"` with exit 2, though the option is known and
    only the value is wrong;
  - `categorise --all` keeps a category that no rule gives any more (remove
    the `netflix` rule: `rules test NETFLIX.COM` says `No rule matches.`, but
    the row stays Subscriptions and it prints `Categorised 0 rows.`);
  - batch numbers are reused after `forget`: forget the last batch, import
    again, and the new import gets the same number, so a saved
    `tally forget N` would remove a different import.
