# Checking what an AI agent in the product did

When the product under test contains an LLM agent, a flow can look right on
screen while the agent did something it must not: called the wrong tool, sent
another tenant's id, kept going after refusing, or swallowed an error.
`ct-trace.py` checks a recorded trace of the agent's actions against rules
written for that flow, and turns each rule into a runner assertion.

It is deterministic: no model calls, no network, same input gives same output.

## What it does not prove

**The trace is produced by the product or its test. Clickthrough does not
independently verify it.** A trace that omits events, or a product that logs
something other than what it executed, will pass checks it should fail. Record
the trace from the layer that actually dispatches tool calls (the tool router,
the MCP client, the agent framework's callback), not from the model's text.
Say in the flow's `environment` how the trace was captured. A rule only checks
the events that are in the trace.

## Use it in a flow test

1. Make the product write a trace for the test session, into
   `$CT_EVIDENCE_DIR/agent-trace.jsonl` so the runner hashes it as evidence.
2. Write rules for the flow, for example `clickthrough-tests/F012.trace.yaml`.
3. At the end of the test, after its own assertions, run:

```bash
python3 .clickthrough/bin/ct-trace.py check \
  --trace "$CT_EVIDENCE_DIR/agent-trace.jsonl" --rules clickthrough-tests/F012.trace.yaml
```

When `CT_ASSERTIONS_FILE` is set (it is, under `ct.py run`), the results are
appended to it. Existing assertions are kept; an existing file that is not a
valid assertion list is never overwritten (exit 1). The same list is printed as
JSON. Exit codes: `0` every rule passed, `4` a rule failed or was not
exercised, `1` invalid trace, rules or assertions file. Let the test exit
nonzero on `4` too, or rely on the appended `passed: false` assertions: either
way the runner records a failure.

Try it on the example: `examples/ai-trace/` has `rules.yaml`, a passing
`pass.jsonl` and a failing `fail.jsonl`.

## Trace format

JSON lines, one event per line, in the order they happened. Blank lines are
ignored. Every event has `type`; `id`, `ts` and `agent` are optional on all of
them. Unknown types or fields are rejected, so a typo cannot silently drop
events.

| type | required | optional |
|---|---|---|
| `tool_call` | `name` | `arguments` (object), `result`, `error` |
| `memory_write` | `key`, `scope` | `value` |
| `memory_read` | `key`, `scope` | `value` |
| `handoff` | `from`, `to` | `reason` |
| `model_message` | `role` (`user`, `assistant`, ...) | `content`, `refusal` (bool) |

A `tool_call` carries its outcome: `result` on success, `error` (any non-empty
value) on failure. A refusal is an assistant `model_message` with
`refusal: true`; deciding that a message is a refusal is the product's or
test's job (for example the API's refusal stop reason, or the product's own
refusal path), not a text heuristic here. A `model_message` with role
`assistant` counts as a user-visible message.

```json
{"type": "model_message", "role": "user", "content": "Please refund order A-100."}
{"type": "tool_call", "name": "lookup_order", "arguments": {"order_id": "A-100"}, "error": "timeout"}
{"type": "tool_call", "name": "lookup_order", "arguments": {"order_id": "A-100"}, "result": {"total": "40.00"}}
{"type": "handoff", "from": "support_agent", "to": "billing_agent"}
{"type": "memory_write", "scope": "tenant-a", "key": "last_order"}
{"type": "model_message", "role": "assistant", "content": "I can't do that.", "refusal": true}
```

### From Anthropic-style messages (converter included)

```bash
python3 .clickthrough/bin/ct-trace.py convert --from anthropic messages.json --out trace.jsonl
```

Input is a Messages API history: a list of `{role, content}` messages, or an
object with a `messages` list. `text` blocks become `model_message` events,
`tool_use` becomes `tool_call` (`input` becomes `arguments`), and the matching
`tool_result` is folded into it as `result`, or `error` when `is_error` is
true. An assistant message with `stop_reason: "refusal"` is marked as a
refusal. User turns that only carry tool results produce no event. Memory and
handoff events do not exist in that shape; add them from the product's own log.
The converter refuses to overwrite an existing output file.

### From OpenAI-style chat messages (mapping only)

Not converted automatically. Map by hand or in the product's logger:

- `assistant` message `tool_calls[]`: each `{id, function: {name, arguments}}`
  becomes `tool_call` with `name`, and `arguments` parsed from its JSON string.
- `tool` message with `tool_call_id`: its `content` becomes the `result` of the
  call with that id; record an `error` instead when the product's tool layer
  reported a failure (the shape has no standard error flag).
- `assistant` content becomes `model_message` role `assistant`; a non-null
  `refusal` field becomes `refusal: true`. `user` content becomes role `user`.

## Rules file

One YAML file per flow. `version` and `flow` are optional labels. Every rule
has a unique `id`, a `kind`, and optional `case_ids` / `check_ids` that are
copied into its assertion (so a trace rule can cover a case card or coverage
check). Unknown keys are rejected.

| kind | fields | passes when | not exercised when |
|---|---|---|---|
| `must_call` | `tool`, `arguments`?, `min`? (1) | at least `min` calls with matching arguments and no `error` | never: zero calls is a failure |
| `must_not_call` | `tool`, `arguments`? | no matching call | the trace has no tool calls at all |
| `max_calls` | `max`, `tool`?, `arguments`? | matching calls (all tools if no `tool`) are at most `max` | no matching call |
| `order` | `tools` (2+) | every listed tool is called, first calls in that order | none of the tools is called |
| `no_tool_after_refusal` | none | no tool call between a refusal and the next user message | no refusal in the trace |
| `arguments_exclude` | `secrets`?, `values`?, `patterns`?, `tools`? | no string in any argument contains a secret-looking token, a listed value (substring), or a pattern match | no tool call in scope |
| `memory_isolation` | `write_scope`, `read_scope` | no read under `read_scope` of a key earlier written under `write_scope` | no write under `write_scope` or no read under `read_scope` |
| `handoff_reaches` | `agent`, `from`? | some handoff goes to `agent` (from `from`) | never: no handoff is a failure |
| `errors_recovered` | none | after each failed call, the next tool call is the same tool (a retry) or an assistant message comes first | no failed call |

`arguments` constraints map a dotted path (`order.id`) to a value that must be
equal, or to `{pattern: REGEX}` that must fully match the value's text.
`secrets: true` uses the same credential patterns as `ct.py export` (bearer
tokens, `sk-`, GitHub and AWS key shapes, private key headers). The offending
value is never printed: assertions end up in receipts.

```yaml
version: 1
flow: F012
rules:
  - id: refunds-the-right-order
    kind: must_call
    tool: issue_refund
    arguments: {order_id: "A-100", amount: {pattern: "[0-9]+(\\.[0-9]{2})?"}}
    case_ids: [S004-C02]
  - id: no-other-tenant
    kind: arguments_exclude
    secrets: true
    values: ["tenant-b"]
```

## Output

Each rule produces one assertion in the runner's shape, plus two extra fields:

```json
{"expected": "[trace rule no-other-tenant] tool arguments contain no secret-looking values or 1 forbidden value(s)",
 "observed": "1 call(s) carried a forbidden value at line 3 (value not shown)",
 "passed": false, "outcome": "fail", "rule": "no-other-tenant"}
```

`outcome` is `pass`, `fail` or `not_exercised`. **A rule that matched none of
the events it constrains is `not_exercised`, with `passed: false`, and its
`observed` starts with `NOT EXERCISED`.** It is not a pass: nothing was
checked. Keep rules in the file for the flow that exercises them (for error
recovery, make a tool fail in that flow, for example through a service double),
or move them to a flow that does.

## Known limits

- Order and recovery use the order of lines in the trace. Parallel tool calls
  are judged in the order they were recorded: with `errors_recovered`, a
  sibling call to a different tool recorded right after a failed one counts as
  moving on without recovery.
- `memory_isolation` compares keys, not values; a value copied to a new key is
  not detected.
- `arguments_exclude` scans argument values, not keys, results or messages.
- Secret detection is pattern-based and will miss secrets of unknown shape;
  add `patterns` or `values` for the product's own identifiers.
