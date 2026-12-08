# Check before "done": the Claude Code Stop hook

The `ct-ready-check` skill and the rules block ask the agent to verify its work
before it says "done". That is an instruction, and agents skip instructions.
`ct-hook.py` makes the reminder automatic in Claude Code: when the agent is
about to finish its turn, the hook looks at the evidence and, if it no longer
supports "done", sends the agent back with the exact next command.

It is opt-in. Installing Clickthrough does not enable it.

Based on the Claude Code hooks reference, <https://code.claude.com/docs/en/hooks>
(the `Stop` event, its `stop_hook_active` input field and its `decision`/`reason`
output).

## Enable it

1. The hook script must be in the project: `.clickthrough/bin/ct-hook.py`.
   `install.sh` copies it there with the other scripts; for a project installed
   before that, copy `scripts/ct-hook.py` from this pack next to `ct-check.py`.
2. Merge the contents of `hooks/claude-code-stop-hook.example.json` into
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

`args` makes this the documented "exec form" (no shell, no quoting problems
with the project path). `timeout` is in seconds.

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
| State changed; `ct-check.py --json` finds stale or failing flows | block once: the agent gets the flow IDs and `python3 .clickthrough/bin/ct.py recheck` |
| Checker timed out, crashed, printed non-JSON, or the audit data itself is invalid | allow, and a message says the changes are **unverified**; not remembered, so the next stop checks again |
| State changed; nothing stale or failing | allow |

The state is the product fingerprint (`product_sha256` from
`ct_core.identity`, the same value receipts use) plus a digest of the audit
files the checker reads that the fingerprint leaves out: the files directly in
`.clickthrough/` (registry, coverage, inventory, bugs), the case cards, each
flow's `test_file` and the receipt each `last_run.result` points to. So editing
a flow's test in `clickthrough-tests/` is checked (the checker calls it "test
changed since execution", which the hook reports as stale), and a flow that
is re-run and recorded `fail` is a new state that blocks once. The last state
and its outcome are kept in `.clickthrough/runs/hook-state.json` (private, not
part of the product fingerprint). A block is returned as
`{"decision": "block", "reason": ...}` on stdout with exit code 0, the form the
hooks reference documents for `Stop`.

Guarantees:

- It never blocks twice for the same state, and never blocks when
  `stop_hook_active` is true. Claude Code also caps consecutive stop-hook
  continuations on its own.
- "Could not check" is reported as unverified, never as a pass, and never
  blocks. The unverified message is returned as `systemMessage`, which Claude
  Code shows to the user only; the agent does not see it. Only a block
  (`reason`) reaches the agent. Untested flows and an incomplete registry do not block either; only
  stale or failing flows do.
- It makes no model calls, never runs the project's tests, and never edits the
  product, the registry or settings. Its only write is the state file.
- Not a release verdict. It does not run `--require-ready`.

## Cost

- Turns where nothing changed: one fingerprint pass over tracked and
  un-ignored files (about 0.15 s for this repository's 156 files; it grows with
  product size) plus hashing the audit files above.
- Turns where it changed, and every turn while the check cannot run or the
  audit data is invalid: the fingerprint plus one `ct-check.py --json` run,
  normally under a second for a small registry. The checker is cut off after
  30 s (`CT_HOOK_TIMEOUT` environment variable, in seconds); the settings
  `timeout` (60) is the outer limit.
- A block costs the agent one extra turn, at most once per change.

## Turn it off

- Delete the `Stop` entry from your settings file, or
- set `"disableAllHooks": true` in a settings file (this turns off every hook,
  not only this one), or
- for one run: `claude --settings '{"disableAllHooks": true}'`.

Deleting `.clickthrough/runs/hook-state.json` is safe; the next turn simply
evaluates again.

## Other agents

This is a Claude Code mechanism only. Codex, Cursor and other harnesses have
their own (or no) hook systems; Clickthrough does not provide one for them. For
those, the rules block and `ct-ready-check` remain the instruction, and
`python3 .clickthrough/bin/ct-check.py --json --require-ready` in CI or a
pre-commit step is the enforcement.

## Shipping it as an option (maintainers)

- `install.sh` already copies `ct-hook.py` into `.clickthrough/bin/` and keeps
  installation away from `.claude/settings.json`: enabling stays a manual step
  (or a separate explicit flag such as `--with-hook` that merges the snippet while
  preserving existing settings, as `enable_plugin` does).
- Plugin install: a plugin may ship `hooks/hooks.json`, but that enables the hook
  for everyone who enables the plugin, so do not put this hook there. The plugin
  manifest needs no change for the opt-in example. If a plugin-level opt-in is
  wanted later, the command would use `${CLAUDE_PLUGIN_ROOT}/scripts/ct-hook.py`.
