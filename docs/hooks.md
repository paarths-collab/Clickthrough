# Check before "done": the Claude Code Stop hook

(The same script also has an optional SessionStart mode; see
[Optional: tell a new or compacted session that an audit is open](#optional-tell-a-new-or-compacted-session-that-an-audit-is-open).)

The `ct-ready-check` skill and the rules block ask the agent to verify its work
before it says "done". That is an instruction, and agents skip instructions.
`ct-hook.py` makes the reminder automatic in Claude Code: when the agent is
about to finish its turn, the hook looks at the evidence and, if it no longer
supports "done", sends the agent back with the exact next command.

It is opt-in. Installing Clickthrough does not enable it: without
`--with-hook` the installer never creates or changes a Claude Code settings file.

Based on the Claude Code hooks reference, <https://code.claude.com/docs/en/hooks>
(the `Stop` event, its `stop_hook_active` input field and its `decision`/`reason`
output; checked on 2026-12-08).

## Enable it

With the installer (claude, both or plugin mode):

```bash
./install.sh claude /path/to/product --with-hook
```

`install.sh` copies `ct-hook.py` into `.clickthrough/bin/` in every mode. With
`--with-hook` it also adds the `Stop` entry from
`hooks/claude-code-stop-hook.example.json` (the one source for it) to the
project's `.claude/settings.json`:

- It writes only the project file `.claude/settings.json`, the one the
  settings page says to commit for the team
  (<https://code.claude.com/docs/en/settings>, "Settings files and who they
  affect"). It never writes `~/.claude/settings.json` or
  `.claude/settings.local.json`.
- Every other key and every other hook in the file is kept. The file is
  rewritten as two-space-indented JSON, so its formatting can change; its content
  does not.
- When a `Stop` hook whose `command` or `args` names `ct-hook.py` is already
  there, nothing is written, so running the install again leaves the file
  byte-identical.
- The file is backed up with the other managed paths before the change, written
  in one step (a temporary file renamed over it), and restored if a later
  install step fails.
- A file that is not valid JSON, is not a JSON object, has a `hooks` that is not
  an object, or a `hooks.Stop` that is not a list is refused before anything is
  changed ("No files changed"). Fix it and rerun.
- `--with-hook` with `codex` or `cursor` mode is refused: the hook is for
  Claude Code only.

A project `.claude/settings.json` hook also runs in a cloud session with one
repository, once the file is committed
(<https://code.claude.com/docs/en/cloud-environments>, "What carries over from
your setup"), so the check reaches those sessions too. Hooks from several
settings files add up rather than replace each other (hooks reference, hook
locations), so an entry you keep in `.claude/settings.local.json` and the
installer's entry would both run; keep one.

By hand: merge the contents of `hooks/claude-code-stop-hook.example.json` into
`.claude/settings.json` (shared with the team) or `.claude/settings.local.json`
(just you). If you already have a `hooks` object, add the `Stop` entry to it:

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 \"$CLAUDE_PROJECT_DIR/.clickthrough/bin/ct-hook.py\" || echo '{\"systemMessage\": \"Clickthrough Stop hook: .clickthrough/bin/ct-hook.py did not run, so changes are unverified (cannot tell). Not blocked.\"}'",
            "timeout": 60
          }
        ]
      }
    ]
  }
}
```

The command runs through a shell so that it can fail open. Claude Code treats
exit code 2 from a `Stop` hook as a block and feeds standard error to the
agent (hooks reference, exit code 2 behavior), and `python3` itself exits 2
when it cannot open a script. So without the guard, a missing or deleted
`ct-hook.py` (a clone where the pack is not installed, a removed
`.clickthrough/bin/`) would send the agent back with python's "can't open
file" error. With `|| echo ...`, any failure to run the script answers with a
`systemMessage` that says the changes are unverified (cannot tell) and does not
block. The hook itself always exits 0, so a real block still reaches the agent.
The Cursor and Codex examples use the same guard
([integrations.md](integrations.md)). The project path is quoted for the shell.
`timeout` is in seconds.

An entry that an earlier version of the installer wrote (`"command": "python3"`
with `"args"`) is left as it is: the installer adds nothing when a `Stop` hook
already names `ct-hook.py`. Replace it with the entry above by hand.

## Which project it checks

The hook checks the tree Claude is working in. Claude Code documents that in a
git worktree `${CLAUDE_PROJECT_DIR}` "stays put" at the project root where the
session started, while the `cwd` field of the hook input is the worktree root
once Claude enters a worktree and follows later `cd` commands
(<https://code.claude.com/docs/en/hooks>, the worktree note under the hook
input fields). So the root is resolved in this order:

1. the nearest directory at or above the event `cwd` that has
   `.clickthrough/flows.yaml`. When `cwd` is inside a linked git worktree
   (`git worktree add`) the search stops at that worktree's top level, so a
   worktree nested inside the main checkout (as under `.claude/worktrees/`)
   never resolves to the main checkout's registry. If that worktree has no
   registry the result is "no project", and steps 2 and 3 are skipped (falling
   back to `${CLAUDE_PROJECT_DIR}` would check the original checkout again).
   When `cwd` is inside a separate repository or a submodule nested in a
   project (`proj/vendor/lib`), the search continues past its top level to the
   enclosing project. Git tells the two apart (`git rev-parse --git-common-dir`
   and `--show-superproject-working-tree`). Once `cwd` is inside any git work
   tree, steps 2 and 3 are skipped;
2. outside any git work tree, or when `cwd` is missing: the same search from
   `${CLAUDE_PROJECT_DIR}`;
3. otherwise the same search from the hook process's own working directory.

Seen live (Claude Code 2.1.337, December 2026): when a chained command such as
`cd <worktree> && <edit> && <something that fails>` exits non-zero, the edit is
made in the worktree but the worktree change is not checked. In the live run
the hook allowed the stop and wrote no state file in the worktree: Claude Code
had not moved the session's working directory after the failed command, so the
`Stop` event's `cwd` still named the main checkout, and the hook checked that.
The same command with a clean `cd` and no failure was checked in the worktree
and blocked. This comes from when Claude Code lets the working directory follow
a `cd`; the hook cannot see the edit.
Check the worktree yourself after a failed chained command, or `cd` into it in
a command of its own.

If none has a registry, the hook allows. It fingerprints that project, writes
`.clickthrough/runs/hook-state.json` there and nowhere else, and runs that
project's own `.clickthrough/bin/ct-check.py` when it exists, so a worktree on a
newer pack version is checked by its own checker. A project without an
installed checker falls back to the one next to the hook script. The hook
script itself is still the one named in your settings (normally the original
checkout's `${CLAUDE_PROJECT_DIR}/.clickthrough/bin/ct-hook.py`).

## What it checks

On every `Stop` event it reads the hook JSON from stdin and decides:

| Situation | Result |
| :- | :- |
| `stop_hook_active` is `true` (a stop hook is already continuing the turn) | allow |
| No `.clickthrough/flows.yaml` found (see "Which project it checks") | allow |
| State equals the one last evaluated as clear or blocked | allow, checker not run |
| State changed; a flow is stale or failing (see below) | block once: the agent gets the flow IDs and the one command that reruns them (below) |
| `ct-check.py --json` timed out, crashed or printed non-JSON | allow, and a message says the changes are **unverified**; not remembered, so the next stop checks again |
| State changed; nothing stale or failing, but the checker reports errors (invalid audit data) | allow, and a message says the changes are **unverified** with the first error; not remembered |
| State changed; nothing stale or failing, no errors, but the gate waits for a person to approve a test (or files it imports) that changed after its flow failed (`regression_tests_changed` without an approver) | block once: the agent gets the flows and files and is told to ask the user to review and run `ct-approve.py test`, not to approve it itself |
| State changed; nothing stale or failing, no errors, no test waiting for approval, but passes come from a command not bound to the flow's test file (`command_not_running_test_file`) or from a suite command (`suite_command_passes`), which the gate does not count toward READY by default | block once: the agent gets the flows, is told to change what the gate says to change (the command, the test file's first line, the test file, the files it names, or the Python running Clickthrough) and rerun them, or, for a pass left unbound only by an inherited variable that loads code (`environment_unbound`), to rerun the same command with that variable unset, and that only the user can decide to accept suite-command passes with `--accept-suite-command` |
| State changed; nothing stale or failing, and none of the above | allow |

How it tells stale from failing. Failing flows are those the checker reports as
`fail` or `likely_broken`. A flow is stale when either holds:

- the checker's own error for it says `stale result`, `flow expectations
  changed` or `test changed since execution` (every pack version prints these,
  so this works when the checked tree has an older pack than the hook), or
  `test helpers changed since execution` or `stubs changed since execution`;
- it is marked pass, the checker reports an error for it, and the gate's receipt
  test (`ct_core.evidence_errors`, the test `ct.py resume` uses for
  `stale_flows`) finds its receipt stale, missing or altered. The hook runs that
  test itself with the registry and helper digest read once.

The hook does not call `ct.py resume`: that command re-reads the whole registry
for each flow, which on a 79-flow, 121 KB registry took about 25 s of CPU
against 1.5 s for the hook (checker included), and a hook that ran it timed out
and allowed the stop on large registries.

The block names the one command that reruns every flow that is not passing or
whose receipt is stale, then reports the checker's verdict:

```bash
python3 .clickthrough/bin/ct-parallel.py --needs-run --new-run --gate --update \
  --target <target> --environment "<where it runs>" -- <the flows' test command, such as python3 {test_file}>
```

The hook cannot know the target, environment or test command, so it leaves
those for the agent (`.clickthrough/guide.md` and `docs/parallel.md` say what
to fill in). A batch selected by a change (`--affected-since`) is a change
check, not a release verdict; so is the hook's block.

The state is the product fingerprint (`product_sha256` from
`ct_core.identity`, the same value receipts use) plus a digest of the audit
files the checker reads that the fingerprint leaves out: the files directly in
`.clickthrough/` (registry, coverage, inventory, bugs), the case cards, each
flow's `test_file`, the receipt each `last_run.result` points to, and the
shared test helpers under `clickthrough-tests/` and `userflow-tests/` that
receipts bind. So editing a flow's test or a shared helper is checked (the
checker calls them "test changed since execution" and "test helpers changed
since execution", and the hook reports either as stale), and a flow that
is re-run and recorded `fail` is a new state that blocks once. The last state
and its outcome are kept in `.clickthrough/runs/hook-state.json` (private, not
part of the product fingerprint). A block is returned as
`{"decision": "block", "reason": ...}` on stdout with exit code 0, the form the
hooks reference documents for `Stop`.

Guarantees:

- What the user sees. A block is the documented `Stop` output, but Claude Code
  labels it as a stop hook problem. Seen live (Claude
  Code 2.1.337, `claude -p --output-format stream-json`, December 2026): each
  intended block also produced a `system` notification with the key
  `stop-hook-error` and the text "stop hook problem · ctrl+o to see". It is
  the hook working as intended, not a fault: the agent received the reason as
  "Stop hook feedback" and carried on. Expand it (ctrl+o) to read the reason.
- It never blocks twice for the same state, and never blocks when
  `stop_hook_active` is true. Claude Code also limits stop hooks on its own:
  the hooks reference (`Stop` input) says "Claude Code applies an
  8-consecutive-continuation cap" and then ends the turn.
- "Could not check" is reported as unverified, never as a pass, and never
  blocks. The unverified message is returned as `systemMessage`, which Claude
  Code shows to the user only; the agent does not see it. Only a block
  (`reason`) reaches the agent. Untested flows and an incomplete registry do not block either; only
  stale or failing flows, and a changed test waiting for a person's approval, do.
- It makes no model calls, never runs the project's tests, and never edits the
  product, the registry or settings. Its only write is the state file.
- Not a release verdict. It does not run `--require-ready`.

## Cost

- Turns where nothing changed: one fingerprint pass over tracked and
  un-ignored files (about 0.15 s for this repository's 156 files; it grows with
  product size) plus hashing the audit files above.
- Turns where it changed, and every turn while the check cannot run or the
  audit data is invalid: the fingerprint plus one `ct-check.py --json` run,
  plus one registry read, one `git ls-files` and about a millisecond per
  flow for the receipt test. Normally under a second for a small registry;
  about 1.5 s of CPU for 79 flows. The checker is cut off after
  30 s (`CT_HOOK_TIMEOUT` environment variable, in seconds); the settings
  `timeout` (60) is the outer limit.
- A block costs the agent one extra turn, at most once per change.

## Turn it off

- Delete the `Stop` entry from your settings file (running the installer again
  without `--with-hook` does not remove it), or
- set `"disableAllHooks": true` in a settings file (this turns off every hook,
  not only this one), or
- for one run: `claude --settings '{"disableAllHooks": true}'`.

Deleting `.clickthrough/runs/hook-state.json` is safe; the next turn simply
evaluates again.

## Optional: tell a new or compacted session that an audit is open

Long audits span sessions, and compaction drops working instructions. The same
script also answers the `SessionStart` event, so a session that starts, resumes
or is compacted in the middle of an audit learns how far it got. It is a
separate opt-in: `--with-hook` installs only the `Stop` hook. To turn it on,
merge `hooks/claude-code-session-start-hook.example.json` into
`.claude/settings.json` or `.claude/settings.local.json` by hand:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "startup|resume|compact",
        "hooks": [
          {
            "type": "command",
            "command": "python3",
            "args": ["${CLAUDE_PROJECT_DIR}/.clickthrough/bin/ct-hook.py"],
            "timeout": 60
          }
        ]
      }
    ]
  }
}
```

From the hooks reference (<https://code.claude.com/docs/en/hooks>, `SessionStart`;
checked on 2026-12-08): the matcher values are `startup`, `resume`, `clear`,
`compact` and `fork`, and `|` separates alternatives; `additionalContext` is a
"String added to Claude's context at the start of the conversation, before the
first prompt", returned as
`{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ...}}`;
a hook's `additionalContext` is capped at 10,000 characters; and a SessionStart
hook cannot block the session.

What it does:

- It finds the project the same way as the Stop hook ("Which project it
  checks") and runs the same check, with the same timeout
  (`CT_HOOK_TIMEOUT`, 30 s by default).
- When there are untested, stale or failing flows it adds at most 1,500
  characters of context: the three counts, up to five flow IDs (failing first,
  then stale, then untested; each cut to 40 characters), the command
  `python3 .clickthrough/bin/ct.py resume`, and, when `.clickthrough/next.md`
  exists, that it holds notes from the last session. Flow IDs come from project
  files, and the context says so.
- It prints `{}` (adds nothing) when there is no registry, when nothing is
  untested, stale or failing, and on any error: a checker that crashes, times
  out or prints something other than JSON. It always exits 0.
- It never writes anything (not even the Stop hook's state file), never blocks,
  makes no model calls and runs no project code; the checker only reads.

Cost: one check, as for `Stop`, per session start or compaction.

## Other agents

This page covers Claude Code. For Cursor and the Codex CLI,
`ct-agent-hook.py` runs this same check behind each harness's own stop hook;
see [Cursor and Codex integrations](integrations.md). It is opt-in in the same
way. For other harnesses, the rules block and `ct-ready-check` remain the
instruction, and `python3 .clickthrough/bin/ct-check.py --json --require-ready`
in CI or a pre-commit step is the enforcement.

## Shipping it as an option (maintainers)

- `install.sh` copies `ct-hook.py` into `.clickthrough/bin/` in every mode and
  touches `.claude/settings.json` only with `--with-hook` (or in plugin mode, to
  enable the plugin). The merge lives in `scripts/ct-install.py`
  (`plan_stop_hook`), which reads the entry from
  `hooks/claude-code-stop-hook.example.json`; change the entry there.
- Plugin install: a plugin may ship `hooks/hooks.json`, but "When a plugin is
  enabled, its hooks merge with your user and project hooks" (hooks reference),
  so it would be on for everyone who enables the plugin and could not be opt-in
  per project. Do not put this hook there. The plugin
  manifest needs no change for the opt-in example. If a plugin-level opt-in is
  wanted later, the command would use `${CLAUDE_PLUGIN_ROOT}/scripts/ct-hook.py`.
