# Recording a walk made with the agent's own tools

Coding agents such as Claude Code, Codex and Cursor already have browser and
computer-use tools. `ct.py record` lets an agent walk a flow with those tools
and keep what it saw as a receipt, without writing a Playwright test.

Every receipt says where its observations came from:

| `evidence_source` | Written by | Meaning |
|---|---|---|
| `executed` | `ct.py run -- <command>` | A test command ran; its assertions and exit code are in the receipt. |
| `agent_reported` | `ct.py record` | An agent says it did the steps and saw the results; nothing was executed by the runner. |

Receipts written before this label existed have no `evidence_source` and are
read as `executed`.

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
   the product fingerprint changes and the run goes stale.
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

## Observations file

```json
{
  "tool": "browser tool of the coding agent",
  "steps": [
    {"do": "Open /items and add an item named Lamp", "saw": "Lamp appears in the list"},
    {"do": "Reload the page", "saw": "Lamp is still listed"}
  ],
  "assertions": [
    {"expected": "Created item survives reload", "observed": "Lamp listed after reload",
     "passed": true, "case_ids": ["S001-C01"], "check_ids": ["Q01"]}
  ]
}
```

`steps` is a nonempty list; each step needs `do`, and `saw` is optional.
`assertions` uses the same shape as a test's `CT_ASSERTIONS_FILE`: `expected`,
`observed`, boolean `passed`, and optional `case_ids` and `check_ids`. The flow
passes only if every assertion passed.

## Captures

A recorded pass needs at least one `--artifact` that shows the product: an image
(`.png`, `.jpg`), a video (`.webm`, `.mp4`, `.mov`), a trace (`.zip`), a HAR
request/response transcript (`.har`) or a terminal recording (`.cast`). Text and
JSON notes do not count, because an agent can write them without looking. A
recorded failure is accepted without a capture, though one helps whoever fixes it.

The runner copies the observations into the run's evidence folder and writes a
version-1 receipt bound to the product fingerprint, the flow's digest, the run,
the environment and the hash of every artifact. A flow recorded this way needs
no `test_file`. A flow whose receipt says `executed` still does.

## The gate

`ct-check.py --json` lists flows by source in `evidence_sources`, per flow in
`flows[].evidence_source`, and counts them apart in `coverage.executed` and
`coverage.agent_reported`. Under `--require-ready`, agent-reported passes do not
count toward READY: the verdict is CANNOT TELL and names the flows. Add
`--accept-agent-reported` to accept them; the verdict then reads
`READY (N of M passes agent-reported, ...)` so the reader knows.

## The limit

A hash proves the files were not altered after they were recorded. It does not
prove the observation is true: the agent may have misread the screen, captured
the wrong page, or reported a result it did not see. Executed tests carry the
same limit for assertions a test writes, but they can be rerun by someone else.
Treat an agent-reported pass as one witness, and prefer an executed test for
anything a release depends on.
