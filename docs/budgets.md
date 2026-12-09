# Budgets: runtime, retries and a token or time cap

A long audit should stop where the person said, not use up their plan. Three
knobs exist, and one of them is new.

## Runtime

- `ct.py run --timeout` (default 300 seconds) stops a flow's test and its child
  processes. `ct-run-all.py`, `ct-repeat.py` and `ct-parallel.py` take
  `--timeout` too; `ct-parallel.py --deadline` stops starting flows after a
  time limit and lists the rest as not run (`docs/parallel.md`).

## Retries

There are no automatic retries, on purpose: a retry can hide a failure.
Repetition is explicit and bounded: `ct-repeat.py --times 2..20` tells a flaky
flow from a stable one, and a flaky flow is recorded as a failure
(`docs/flaky.md`).

## A token or time cap: `ct-budget.py`

The person decides the cap. The agent may record the first cap in the
person's own words (`--by`, as the `ct-run` skill asks it to); after that only
the person raises or clears it, from their own terminal:

```bash
python3 .clickthrough/bin/ct-budget.py set --tokens 3000000 --count uncached --by "Sam, in chat"
python3 .clickthrough/bin/ct-budget.py set --minutes 90 --by "Sam, in chat"
python3 .clickthrough/bin/ct-budget.py status
python3 .clickthrough/bin/ct-budget.py clear --by "Sam"
```

- The cap lives in `.clickthrough/runs/budget.json` (Git-ignored) and covers the
  audit across sessions until someone clears it. A new session does not reset
  the count.
- Counting starts when the first cap is set. Usage before that is not counted.
  Raising the cap later keeps the same start.
- `--count` is required with `--tokens`, because the kinds differ a lot:
  `total` is input + output + cache creation + cache reads, and cache reads
  usually dominate (a "2 million token" total can go in minutes); `uncached`
  leaves cache reads out. `set` prints the definition it recorded.
- `--minutes` is wall-clock minutes since the cap was set. `status` also shows
  "active" minutes from the logs (gaps over five minutes left out), for
  information only; it never decides anything.
- Token counts come from the Claude Code session logs, counted the way the
  pack's own experiment tool does (once per message id, kinds kept apart).
  They are plain token counts: not plan usage, not remaining allowance, not
  money. The pack cannot turn a money limit into tokens (prices change and plans
  are not billed per token). For a headless run with a money limit, use Claude
  Code's own `--max-budget-usd`.

`status` exits 0 (within, or no cap set), 3 (reached) or 2 (CANNOT TELL: no
log found, the logs do not report the kinds the cap counts, or they are not in
Claude Code's format). When a measured cap (minutes) is reached, `status` exits 3
even if the token cap cannot be measured, and the reason says the token cap is
CANNOT TELL. It reads, in order: `--transcript PATH`; the session
logs the hook recorded; the current run's `raw/` folder (what `collect-run.sh`
copied). `status --save` writes `tokens`, `minutes` and `tokens_breakdown` into
the run's `run.json`, counting only log entries from the run's `started_at` on,
and records in `tokens_covers` which logs and which start it used. Minutes are
wall-clock minutes between the first and last of those entries, gaps between
sessions included. It changes nothing when either is unknown.

### The hook (Claude Code only)

Without the hook a cap is only a number the agent is asked to respect. With it,
the cap is checked at every tool call. Merge
`hooks/claude-code-budget-hook.example.json` (a `PreToolUse` and a
`PostToolUse` entry, matcher `*`) into the project's `.claude/settings.json` by
hand; the installer does not add it.

- At 50%, 80% and 100% of a cap the agent is told once, with the count and what
  it counts.
- Once a cap is reached, it denies shell commands, subagents, web and MCP tools
  and anything else not listed here. It still allows reading files, writing
  `.clickthrough/next.md` and the current run's `report.md` and
  `decisions.md`, and exactly these commands, with no other characters:
  `python3 .clickthrough/bin/ct-check.py` with `--json`, `--require-ready`,
  `--require-review` or `--stage NAME`; `python3 .clickthrough/bin/ct-budget.py status`
  with `--json` or `--save`; `python3 .clickthrough/bin/ct-dashboard.py`;
  `python3 .clickthrough/bin/ct.py status` with `--json`;
  `python3 .clickthrough/bin/ct-risk.py` with `--json` or `--base REF`;
  `python3 .clickthrough/bin/ct-risk.py gate` with `--base REF`. So the final
  verdict can still go through the risk gate (docs/risk.md).
- While a cap is set, the hook denies the Write and Edit tools on the budget
  files, on everything in `.clickthrough/bin/` (the hook imports some of those
  scripts and allows others at the cap) and on Claude Code's settings files. It
  ignores letter case (on macOS `BUDGET.json` is the same file) and also
  denies another path to an existing budget file (a symlink or hard link) or
  into the `bin/` folder through a symlinked folder. It also denies shell
  commands that name those files, in any letter case, run `ct-budget.py`
  other than `status`, run `git clean` or `git stash -a`/`-u` (with any git
  options before the subcommand, such as `git -C . clean` or
  `git --work-tree . clean`, and any prefix git accepts for `--all` or
  `--include-untracked`), name `.clickthrough/bin/` in a command segment
  other than by running a script there with python
  (`python3 .clickthrough/bin/ct.py ...`) or in a read-only command (`cat`,
  `ls`, `head`, `tail`, `wc`, `stat`, `file`, `grep`, `rg`, `diff`, `cmp`,
  `test`, `echo`, `printf`, checksums) with no redirect into that folder, or
  plainly remove, move or chmod `.clickthrough`, `.clickthrough/runs`,
  `.clickthrough/bin` or `.claude` (`rm`, `rmdir`, `mv`, `rsync`, `chmod`,
  `trash`, `tar --remove-files`, `git rm`, `find ... -delete`). Quotes and
  backslashes are removed from every word first (`"rm"`, `\rm`,
  `.click""through`), and a segment is also split at backticks, parentheses
  and `>`. The verb counts anywhere in a command segment, so `/bin/rm`,
  `env rm`, `sudo -u x rm`, `(rm ...)`, `` `rm ...` `` and `then rm` count
  too. Each word is compared after squeezing `//`, `/./` and `..` and
  expanding simple braces (also the value after `=`, as in `--output=PATH`); a
  glob that matches one of these folders (`.click*`, `.cl*/runs`,
  `.clickthrough/b?n`) or sits directly in one (`.clickthrough/runs/*.json`)
  counts as naming it.
  That shell check reads the command text only. Before the cap, a command that
  hides the names (variables, string building, `cd` into the folder first,
  `xargs`, another language) or reaches them through a wider path (`rm -rf .`,
  `rm -rf ..`) can still change or delete them, and deleting the budget file
  removes the cap: the hook then sees no cap and denies nothing.
  At the cap every shell command outside the short read-only list is denied.
  Raising the cap is the person's action, from their own terminal.
- If the Stop hook asks for flows to be rerun after the cap, those runs are
  denied; the note tells the agent to write `next.md` and end the session.
- Stopping changes no flow status. Flows not run stay unrun, so the gate says
  CANNOT TELL and `next.md` lists what is left. The scope never shrinks.
- When the log cannot be measured, the agent is told once that the token cap is
  not enforced in this session (CANNOT TELL). A minute cap still is.

## What it does not do

- It is a stop at tool boundaries for a cooperating agent in Claude Code. It is
  not a security boundary: the person can switch the hook off, and anything that
  runs outside the hook is neither counted nor stopped. The model's own thinking
  between tool calls is not capped.
- Subagent usage counts once the subagent's log is on disk next to the session
  log (`<session>/subagents/`). In the live check below the log was there while
  the subagent ran; that was one session, so a subagent that is still running
  may not always be counted yet.
- No estimate before a run, no price table, no reading of a plan's remaining
  allowance (CANNOT TELL).
- Codex and Cursor logs are not in this format: no enforcement there, and
  `status` says CANNOT TELL unless given a Claude Code transcript.
- The tests drive the hook with recorded events. It was also tried once in a
  live headless Claude Code session (version 2.1.337) on a copy of the sample
  app, with a 40,000 uncached-token cap, the budget hook and the Stop hook
  installed, and one flow marked failing. Seen there: the `Agent` call before
  the cap was allowed; the subagent's own tool calls went through the same hook
  (same session log, with an agent id) and its shell command was denied once
  its usage pushed the count past the cap; `ct.py run` was denied; writing
  `next.md` was allowed; the Stop hook blocked once, the agent did not retry the
  rerun, the second stop was allowed and the session ended with no loop; the
  flow's status was unchanged and `ct-check.py --require-ready` said CANNOT
  TELL (that registry also had other errors, so this does not show the budget
  alone caused it). Not tried: background subagents, a minute cap reached in a
  live session, other Claude Code versions.
