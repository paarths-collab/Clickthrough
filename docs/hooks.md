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

1. The hook script must be in the project: `.clickthrough/bin/ct-hook.py`
   (see "Shipping" below if your installed copy does not have it yet; copy
   `scripts/ct-hook.py` from this pack next to `ct-check.py`).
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

## What it checks

On every `Stop` event it reads the hook JSON from stdin and decides:

| Situation | Result |
| :- | :- |
| `stop_hook_active` is `true` (a stop hook is already continuing the turn) | allow |
| No `.clickthrough/flows.yaml` in the project | allow |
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

- `install.sh` copies a fixed list of scripts into `.clickthrough/bin/`
  (line with `ct-check.py ct-inventory.py ct-double.py ...`). Add
  `scripts/ct-hook.py` to that list so the script is installed, and keep
  installation from touching `.claude/settings.json` hooks: enabling stays a
  manual step (or a separate explicit flag such as `--with-hook` that merges the
  snippet while preserving existing settings, as `enable_plugin` does).
- Plugin install: a plugin may ship `hooks/hooks.json`, but that enables the hook
  for everyone who enables the plugin, so do not put this hook there. The plugin
  manifest needs no change for the opt-in example. If a plugin-level opt-in is
  wanted later, the command would use `${CLAUDE_PLUGIN_ROOT}/scripts/ct-hook.py`.
