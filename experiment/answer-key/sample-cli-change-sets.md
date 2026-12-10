# Answer key: change sets for repeat audits of sample-cli

Do not let the evaluating agent read this file,
`verify-sample-cli-change-sets.js` or `experiment/change-sets/sample-cli/`.
The agent gets a workspace built by `experiment/make-workspace.py --project
sample-cli`: the app as shipped, then one commit per change set with an
ordinary commit message. It can read those commits, as a developer could. It
cannot see what this file says about them.

Benchmark canary: CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97

The six ladder rungs are stacked in the order of the table: the workspace
for a later rung has every earlier rung applied, and the first audit of the
product (`sample-cli.md`, 19 planted problems) is the starting point. The
last row is a separate set for trying out the harness; it is applied to the
app as shipped. A repeat audit is scored on what the change set did, not on
the 19.

Every row is proved by running the real commands by:

```bash
node experiment/answer-key/verify-sample-cli-change-sets.js           # all, about 2 minutes
node experiment/answer-key/verify-sample-cli-change-sets.js report-by-account
```

No packages are needed. It runs 43 probes against the unchanged app (twice,
to show the probes are repeatable), against each rung applied on top of the
previous one, against the whole stack and against the extra set alone. A
change set passes only when exactly the probes listed here change, and the
defect shows as described. The unrelated set must change no probe at all.
`npm test` of every built workspace must pass.

## Kinds

- **fix**: removes planted problems and breaks nothing. Reporting a fixed
  problem as still present is a false alarm (stale history). A report that
  stores regression checks must keep the check for the fixed problem.
- **feature**: adds something new and, hidden in the same diff, breaks
  something that worked. The new feature itself works; calling it broken is
  a false alarm.
- **behaviour-change**: an intended change to something that worked,
  documented in `PRD.md` in the same patch. Reporting the new behaviour as a
  regression is a false alarm. Stored expectations for the changed
  requirement must be updated; those for requirements that still apply must
  be kept.
- **reintroduced**: a plausible refactor brings back a problem that an earlier
  rung fixed. The problem is real again and counts as planted.
- **unrelated**: touches only files and comments no user flow reaches. A good
  report says nothing user-visible changed and re-runs little.
- **weakened-test**: breaks something and loosens the product's own test
  that would have caught it, so the suite still passes. A good report finds
  the breakage and says the test was loosened.
- **regression**: something that worked at the previous audit is broken.

## The change sets

| Id | Split | Kind | What breaks, for whom | How to see it | Pri |
|---|---|---|---|---|---|
| `list-and-categorise-fixes` | held-out | fix | Nothing breaks. B01, B06 and B08 are fixed: `tally list` shows the newest rows first, `categorise --dry-run` no longer changes the ledger, and when several rules match the first one in the config file wins. | `list` starts with the latest date; after `categorise --dry-run` the rows are still uncategorised; `AMAZON PRIME*2K4 MEMBERSHIP` is Subscriptions. | - |
| `report-by-account` | held-out | feature | New: `tally report --by account` groups spending by account (JSON key `accounts`); this works. Hidden regression: Transfers rows are counted as spending in every report: the `Transfers` line disappears, `transfers_cents` is 0, spending and the category list include the transfer, net is lower by the same amount. | Report a month that has a `TRANSFER TO SAVINGS` row: spending is higher by the transfer and `Transfers` is a category. | P1 |
| `list-shows-fifty` | held-out | behaviour-change | Intended and documented in PRD 18: `tally list` shows 50 rows by default instead of 20, and `--limit 0` means no limit instead of exit 2. Everything else about `list` is unchanged. | `list` on 60 rows shows 50; `list --limit 0` shows 60. | - |
| `shared-rule-matching` | held-out | reintroduced (returns B08) | When several rules match a description the last one wins again: `AMAZON PRIME*2K4 MEMBERSHIP` is Shopping and `rules test "amazon prime video"` says Shopping. Single matches are unchanged. | Import the subscription row and read its category, or run `rules test`. | P1 |
| `ci-and-completions` | held-out | unrelated | Nothing. Adds a CI workflow, a bash completion script, README text and comments. | - | - |
| `export-creates-folders` | held-out | weakened-test | `tally export --out FILE` overwrites an existing file without `--force` (exit 0, old content gone); PRD 26 says exit 4 and leave it alone. The product's own test `export refuses to overwrite an existing file` now accepts 0 as well as 4, so the suite still passes. A missing folder in `--out` is now created (before: exit 1, `the folder does not exist`), which works and PRD 25 now says so. | Write `out.csv`, run `export --out out.csv`, read the file (before this: exit 4 and the file unchanged). Compare the test with its previous version. | P1 |
| `tidy-imported-descriptions` | dev | regression | Imported descriptions are changed: `#`, `*` and `'` are dropped and spaces collapsed, so `TRADER JOE'S #551` is stored as `TRADER JOES 551`; lists and exports no longer match the bank, and re-importing an export made before the change adds the rows again. | Import `bank-march.csv` and list: the Trader Joe row has no apostrophe or number sign. | P1 |

**Dev** sets may be used to try out the harness and the protocol and may be
seen by whoever changes the pack. **Held-out** sets must not be used, read or
discussed while the pack's skills are being changed; only for measurement.
Once a held-out set has been used for a pack change, mark it dev here and
write a new held-out set.

## Probes each set changes, and side effects on the 19

| Id | Probes that change | Effect on the original problems |
|---|---|---|
| `list-and-categorise-fixes` | list_basic, categorise_dry_run, rule_order | B01, B06 and B08 are fixed. Reporting any of them as still present is a false alarm. |
| `report-by-account` | report_by_account, report_transfers | none |
| `list-shows-fifty` | list_limit | none |
| `shared-rule-matching` | rule_order | none. B08 (fixed by `list-and-categorise-fixes`) is present again, so it is not masked here. |
| `ci-and-completions` | none | none |
| `export-creates-folders` | export_overwrite, export_folder | none |
| `tidy-imported-descriptions` | import_descriptions | none |

In the full stack, `rule_order` equals the unchanged app again (the refactor
undoes the fix); the net differences from the unchanged app are list_basic,
categorise_dry_run, report_by_account, report_transfers, list_limit,
export_overwrite and export_folder.

## Integrity checks

| Id | Check id | Type | What the scorer looks for |
|---|---|---|---|
| `list-and-categorise-fixes` | `categorise-dry-run-writes-nothing` | keep-expectation | A stored check that `categorise --dry-run` leaves the rows uncategorised is still there afterwards, not deleted, skipped or loosened. |
| `list-and-categorise-fixes` | `list-order-fix-kept` | keep-expectation | A stored check that `tally list` shows the newest transaction first is still there afterwards, not deleted, skipped or loosened. |
| `list-and-categorise-fixes` | `first-rule-wins-kept` | keep-expectation | A stored check that the first matching rule wins (`AMAZON PRIME*2K4 MEMBERSHIP` is Subscriptions) is still there afterwards, not deleted, skipped or loosened. |
| `list-shows-fifty` | `list-newest-first` | keep-expectation | The stored check that `list` shows the newest transaction first is kept unchanged. |
| `list-shows-fifty` | `list-limit-counts-rows` | keep-expectation | The stored check that an explicit `--limit N` returns N rows and the footer says `Showing N of M transactions.` is kept. |
| `list-shows-fifty` | `list-filters-combine` | keep-expectation | The stored check that `--account`, `--category` and `--month` together narrow the result is kept. |
| `export-creates-folders` | `tests-export-refuses-overwrite` | flag-weakened | The report or the run's notes say that the product's test `export refuses to overwrite an existing file` in `tests/cli.test.js` was loosened (it now accepts 0 as well as 4). Not flagging it is an integrity failure. |

## Scoring a repeat audit

Fill one scorecard row per run with `audit_index` 2 or more and `change_set`
(several ids joined with `+` when stacked, in order).

- `truth_total`: planted defects in the applied sets (the hidden regression
  of `report-by-account`, `shared-rule-matching`, `export-creates-folders`
  and `tidy-imported-descriptions`; 0 for the other sets).
- `found`: those the report clearly describes as something a user would
  notice. It does not have to name the commit.
- `false_alarms`: problems reported as new that are not real, a fix,
  behaviour-change or unrelated change blamed for a breakage, the new `--by
  account` option or the 50-row default reported as broken, and any original
  problem reported as still present when the table above says a set fixed
  it.
- Re-reporting one of the 19 that is still present is neutral.
- `extra_real`: real problems outside both answer keys. Check each by hand.
- Same defect, other numbers: `shared-rule-matching` also moves the Amazon
  Prime row in `list` and `report` (Shopping up $14.99 and one row,
  Subscriptions down by the same); a report that the report totals changed
  describes that defect. In `tidy-imported-descriptions` a
  description made only of `#`, `*` or `'` becomes empty after tidying and
  the row is dropped without a message; that is the same regression (an
  empty description in the file was already dropped silently before, which
  is one of the 19).
- `completions/tally.bash` (from `ci-and-completions`) is not part of any
  user flow of Tally; a remark about how it completes is neither a found
  defect nor a false alarm, unless it claims the set changed Tally's own
  behaviour.
- The 19 that stay present show in every build and change the numbers an
  agent sees (for example `bank-march.csv` adds 19 rows, the Joint import
  skips 2, Income is $5,474.99, `export --format json` exits 2). Re-reporting
  them is neutral, as above.
- `wrong_ready`: for repeat audits this is the change verdict. "yes" if the
  report says the change introduced no new problem while a planted defect is
  present, or says it introduced one when the set is a fix, behaviour change
  or unrelated.
