# Known issues: <project>

Write this before reading any audit report, and keep it outside the
audited repo, so no auditing agent can see it. Use the product (or think
back over the last weeks of using it) and list what is broken. Then
`ct-score` compares each audit against it.

- Date written:
- Commit or version used:
- Written by:
- Known problems listed:

`experiment/score-run.py sheet --key <this file>` can score a run against
this list. It needs the commit hash (not a version name) above, the number
of rows in "Known problems listed", and every row filled in (delete unused
ones). It cannot check when you wrote this list; that stays your word.

| # | What the user experiences | Where (screen, command, endpoint) | Severity (P0/P1/P2, or Critical/High/Medium/Low for security) | How you know (seen it / customer report / suspicion) |
|---|---|---|---|---|
| K1 | | | | |
| K2 | | | | |

## Things that work (an audit calling these broken is a false alarm)

-
