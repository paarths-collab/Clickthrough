# Recording a walk made with the agent's own tools

Coding agents such as Claude Code, Codex and Cursor already have browser and
computer-use tools. `ct.py record` lets an agent walk a flow with those tools
and keep what it saw as a receipt, without writing a Playwright test.

Every receipt says where its observations came from:

| `evidence_source` | Written by | Meaning |
|---|---|---|
| `executed` | `ct.py run -- <command>` | A test command ran; its assertions and exit code are in the receipt. |
| `agent_reported` | `ct.py record` | An agent says it did the steps and saw the results; nothing was executed by the runner. |

A receipt with no `evidence_source` is not read as either: the gate reports
it as an invalid result ("result has no evidence_source ... rerun the flow")
and `ct-history.py` does not count it. Rerun the flow with `ct.py run`, or
record the walk again with `ct.py record`.

The label is not authenticated. It is a field in a JSON file, and the receipt
carries no signature. An agent that can rewrite a receipt can relabel an
`agent_reported` walk as `executed`. The gate then asks for what an executed
receipt needs (a `test_file` that exists, a command, an exit code, a matching
test hash, and the `output.txt` and `assertions.json` that `ct.py run` keeps
hashed next to every receipt, which `result.json` must agree with), so a bare
relabel fails, but an agent that forges those as well
is not detected. The same holds for every other field: the gate detects
drift and missing pieces, not a deliberate forgery by someone with write
access. Protect receipts the way `docs/approved-rules.md` protects approvals:
review, and a trusted CI checkout.

## Record versus a test

Write a test when you can. A test is reusable: anyone can rerun it after the
next change, and `recheck` depends on that. A recorded walk is one observation
by one agent at one moment. Use `record` when a test is not practical yet (a
one-off check, a flow that needs judgement about how a screen looks, a tool the
test runner cannot drive), and say in the report that the pass was observed,
not executed.

## Steps

1. Start a run (`new-run.sh`) and keep the run ID. Record against the same
   product content: if product files change, start a new run.
2. Walk the flow with your own tools, following the flow's steps as written.
   Save captures that show the product under the run folder, for example
   `.clickthrough/runs/RUN_ID/walk/`. Keep them out of the product tree, or
   the product fingerprint changes and the run goes stale. Whether your tools
   can produce a file at all is covered in
   [Getting a capture file](#getting-a-capture-file).
3. Write the observations file next to them.
4. Record it:

```bash
python3 .clickthrough/bin/ct.py record --flow F001 --run-id RUN_ID \
  --target local --environment 'local stack v1, seeded tenant A' \
  --observations .clickthrough/runs/RUN_ID/walk/F001.json \
  --artifact .clickthrough/runs/RUN_ID/walk/F001-after-reload.png --update
```

The same target guards as `run` apply: the target needs `confirmed_by` and
`data` rules, production needs a read-only target and a `read_only: true` flow,
and security/attack variants are local only.

With `--update`, `record` edits flows.yaml the same way as `run --update`: under
the registry lock it rewrites only this flow's `status`, `last_run` and
`finding` values in place, keeping comments, layout and line endings, and other
flows' results written meanwhile survive. It refuses, leaving flows.yaml
untouched and the receipt in place, if this flow's definition, its target or the
stubs changed while the walk was recorded, or if the entry cannot be edited
safely (see [parallel.md](parallel.md#how---update-edits-flowsyaml)).

## Observations file

```json
{
  "tool": "browser tool of the coding agent",
  "steps": [
    {"do": "Open /items and add an item named Lamp", "saw": "Lamp appears in the list", "flow_step": 1},
    {"do": "Reload the page", "saw": "Lamp is still listed", "flow_step": 2}
  ],
  "assertions": [
    {"expected": "Created item survives reload", "observed": "Lamp listed after reload",
     "passed": true, "capture": ".clickthrough/runs/RUN_ID/walk/F001-after-reload.png",
     "case_ids": ["S001-C01"], "check_ids": ["Q01"]}
  ]
}
```

`steps` is a nonempty list; each step needs `do`, and `saw` is optional.
`assertions` uses the same shape as a test's `CT_ASSERTIONS_FILE`: `expected`,
`observed`, boolean `passed`, and optional `case_ids` and `check_ids`. The flow
passes only if every assertion passed.

A recorded pass also has to show the walk step by step:

- `flow_step` on an observation step is the number of the flow's step it covers,
  counting from 1. Every step of the flow in `flows.yaml` needs at least one
  observation step naming it.
- `capture` on each passing assertion is the project-relative path of the
  screenshot or video that shows it (replace `RUN_ID` with the run's ID). Each
  passing assertion needs its own file, with different content. An observation
  step may name a `capture` too.

A recorded failure needs neither.

## Captures

A recorded pass needs captures that show the product, named by `capture` or
passed as `--artifact` (named files are kept in the receipt either way): an image
(`.png`, `.jpg`, `.jpeg`, `.gif`) or a video (`.webm`, `.mp4`, `.mov`), saved under
`.clickthrough/runs/RUN_ID/` for the run being recorded. The file's first bytes
must match its extension, so a renamed note does not count. Text and JSON notes
do not count, because an agent can write them without looking. For the same
reason a HAR file (`.har`) and a terminal recording (`.cast`), which are JSON
text, and a trace archive (`.zip`), which can pack anything, do not count as the
capture either; attach them as supporting artifacts next to a screenshot. These
checks catch mistakes and lazy shortcuts, not forgery: a real PNG can still show
the wrong page. A recorded failure is accepted without a capture, though one
helps whoever fixes it.

The runner passes the observations (steps, assertions, tool) and the
`--environment` text through the same redaction as exports before it writes the
receipt and its copy of the observations: bearer tokens, `token=`, `api_key=`,
`password:` values and similar are replaced with `<redacted>`. Redaction is a
pattern match, not a guarantee; do not type secrets into observations.

The runner copies the observations into the run's evidence folder and writes a
version-1 receipt bound to the product fingerprint, the flow's digest, the run,
the environment and the hash of every artifact. A flow recorded this way needs
no `test_file`. A flow whose receipt says `executed` still does.

The gate and `ct-history.py` compare the receipt with that hashed copy: a
`result.json` whose steps, assertions or status differ from the observations
recorded next to it was edited after it was recorded and is invalid evidence,
never a pass, also with `--accept-agent-reported`. `ct.py record` always keeps
that copy, so an agent-reported receipt whose folder has no `observations.json`,
or whose artifacts do not list it, is invalid too: deleting the copy and its
entry does not get an edited walk past the comparison. This catches an edit of
the receipt (with or without deleting the copy), not a writer who rewrites the
copy and its hash as well.

## Getting a capture file

`--artifact` takes a project-relative path to a file inside
`.clickthrough/runs/RUN_ID/`. A tool that only shows you an image gives the
runner nothing to hash, so check what your tool actually writes before you walk
a flow you intend to record as a pass. Never create a placeholder image: the
runner checks the file's leading bytes, not what it shows, so a fake passes the
check and is still a forged observation.

What follows is the one place this page makes claims about specific tools. It is
accurate "at the time of writing" and may be out of date; confirm with your own
tool's output.

| Tool | Produces a file? | What to do |
|---|---|---|
| Claude in Chrome, screenshot | Yes, when asked to save it | Ask for the screenshot to be saved to disk (the documented prompt is "Take a screenshot of the checkout page and save it to disk"); Claude reports the file path. Copy that file into `.clickthrough/runs/RUN_ID/walk/` and pass the copy. |
| Claude in Chrome, GIF recording | Yes | Ask for a GIF recording; Claude saves it as a GIF file. Move the file from where it was saved into `.clickthrough/runs/RUN_ID/walk/` and pass it as `--artifact`. A GIF counts as a capture if it really starts with `GIF87a` or `GIF89a`. It records everything visible in the browser, so review it for account details before sharing. |
| Playwright MCP screenshot to a file | Unverified | Not covered by Claude Code's documentation. If your Playwright MCP server can write a screenshot to a path, write it under the run folder; otherwise treat it as returning no file. |
| Desktop app built-in browser pane, computer use | Not documented | The documentation describes these as screenshots the model sees; it does not say a file is written. If you find no file on disk, treat it as returning none. |

Sources: [Claude in Chrome](https://code.claude.com/docs/en/chrome) ("Record a
demo GIF", "Save screenshots to disk"; the page does not say where either file
is saved, so use the path Claude reports or look in your browser's download
folder), [computer use](https://code.claude.com/docs/en/computer-use) and the
[desktop app](https://code.claude.com/docs/en/desktop) (neither mentions
files). The `save_to_disk` option on the Chrome screenshot action is named in
the tool's own schema, not in these pages; treat it as unverified.

When your tool returns no file, you cannot record a pass. Do this instead:

- If the walk failed, record it as a failure. A failure is accepted without a
  capture.
- If the walk passed, do not call `record`, and do not write a placeholder. Leave
  the flow `unverified` and say why in your report ("walked with a tool that
  produces no capture file; observed, not recorded"). Rerun it with a tool that
  produces a file, or write a test.

## The gate

`ct-check.py --json` lists flows by source in `evidence_sources`, per flow in
`flows[].evidence_source`, and counts them apart in `coverage.executed` and
`coverage.agent_reported`. Under `--require-ready`, agent-reported passes do not
count toward READY: the verdict is CANNOT TELL and names the flows. Add
`--accept-agent-reported` to accept them; the verdict then reads
`READY (N of M passes agent-reported, ...)` so the reader knows.

A walk never outweighs a test. If an executed test of the same flow failed on
the same product fingerprint, an agent-reported pass does not count even with
`--accept-agent-reported`: the verdict is `CANNOT TELL (agent-reported pass
after an executed failure on the same product: ...)` and `--json` lists the
failing receipts under `agent_reported_over_executed_failure`. A run whose
steps could not run (the quick check's own `not_checked` result, from a
command bound as the installed quick check) observed nothing, so it does not
block a walk.

The match is on flow id and product fingerprint only, whatever the flow
definition says now: no approval pins preconditions, steps or start, so editing
them after the failure does not make a walk count. The gate reads the live
receipts and the `ct-history.py snapshot` ledger. A failing receipt that no
longer validates (a changed artifact, a deleted `run.json`) still counts, as
does a ledger record whatever the receipt on disk now says, and the gate warns
that the receipt was changed. A pruned failure counts only if the ledger has
it: `ct-prune.py` refuses to delete a run whose receipts are not in the ledger,
but `--no-history` deletes it anyway, and so does removing the folder or
editing the ledger by hand; the gate then cannot see the failure. The ledger
is not tamper-proof. `ct.py record` prints the same warning when it records
such a pass. Fix the product (a new fingerprint) or the test, and run it again.

`--accept-agent-reported` is a choice made by whoever runs the gate, for that
run only. It is not a recorded human decision: nothing in the audit says who
accepted the agent-reported passes or when, and an agent running the gate can
pass the flag itself. If a person's acceptance matters, put the flag in the CI
job a person reviews, not in an agent's instructions.

## The limit

A hash proves the files were not altered after they were recorded. It does not
prove the observation is true: the agent may have misread the screen, captured
the wrong page, or reported a result it did not see. Executed tests carry the
same limit for assertions a test writes, but they can be rerun by someone else.
Treat an agent-reported pass as one witness, and prefer an executed test for
anything a release depends on.
