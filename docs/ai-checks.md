# Checking what an AI agent in the product did

When the product under test contains an LLM agent, a flow can look right on
screen while the agent did something it must not: called the wrong tool, sent
another tenant's id, kept going after refusing, or swallowed an error.
`ct-trace.py` checks a recorded trace of the agent's actions against rules
written for that flow, and turns each rule into a runner assertion.

It is deterministic: no model calls, no network, same input gives same output.

It covers tool calls, memory, handoffs and model messages: the five event types
below. It does not cover system-prompt or instruction changes: there is no
event for them and no rule compares the instructions an agent ran with
([release limits](release-limits.md)).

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
exercised, `1` invalid trace, rules or assertions file.

What the runner records in each case:

- `0` and `4`: one assertion per rule is appended; any failed or not-exercised
  rule is a `passed: false` assertion, so the run fails even if the test
  ignores the exit code.
- `1` because the rules or the trace are invalid (or unreadable, or not
  UTF-8): nothing is printed on stdout, the error goes to stderr, and one
  `passed: false` assertion with `outcome: invalid_input` and an `observed`
  starting `INVALID INPUT` is appended, so this run fails too.
- `1` because `CT_ASSERTIONS_FILE` itself is unusable (not JSON, or not a list
  of assertions): it is left untouched and nothing is appended. Under
  `ct.py run` that unusable file already makes the run a recorded failure,
  but the reason is the file, not the trace check.
- In every case, letting the test exit nonzero whenever `ct-trace.py` does is
  the simplest way to make the cause visible.
- `CT_ASSERTIONS_FILE` not set: nothing is recorded; only the exit code counts.

Try it on the example: `examples/ai-trace/` has `rules.yaml`, a passing
`pass.jsonl` and a failing `fail.jsonl`.

`examples/ai-app/` runs the whole loop on a small running application:

```bash
python3 examples/ai-app/verify_demo.py
```

Its dispatcher (tool routing, a per-role tool list, a memory store and
side effects in SQLite) writes the trace itself while three users of two
tenants talk to it over HTTP. The model is a deterministic local stub, so no
model account or paid call is involved; the demo therefore shows what the
checks do with a real dispatcher, not how a live model behaves. The script
checks the captured trace with `ct-trace.py`, then opens the database
read-only to check refunds, memory ownership and what each user was told, and
reconciles every traced side effect with a stored row and back. It plants
ten defects in copies of the app (a memory leak between users, the same leak
recorded under the owner's scope, members offered the admin-only refund tool,
memory writes missing from the trace, a dispatcher that runs tools the role
was not offered, order queries without the tenant filter, a refund that can
repeat or exceed the order's total, and an unknown token served as an admin)
and requires each to be caught. The leak recorded under the owner's scope
passes the trace rule and is caught only by the store check: trace rules see
only what the product records. Defects on paths the conversations never
reach pass every check, so the script also runs negative cases: a forced
call to a tool the stub was not offered, another tenant's order, a repeated
refund, an amount above the total and an unknown token.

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
object with a `messages` list. `text` blocks become `model_message` events.
`tool_use`, `mcp_tool_use` and `server_tool_use` each become `tool_call`
(`input` becomes `arguments`, and the name is the block's `name`; an MCP
`server_name` is not kept). The matching `tool_result`, `mcp_tool_result` or
server `*_tool_result` is folded into the call as `result`, or `error` when
`is_error` is true or, for a server tool, its content is an error object.
`thinking`, `redacted_thinking`, `image`, `document`, `search_result`,
`container_upload`, `compaction` and `fallback` blocks produce no event. Any
other block type stops the conversion (exit 1, no output file), so a call in a
shape the converter does not know is not dropped. An assistant message with `stop_reason: "refusal"` is marked as a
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
| `must_not_call` | `tool`, `arguments`? | no matching call | the trace has no tool calls at all, or `tool` was called but an `arguments` path reaches nothing in any of those calls |
| `max_calls` | `max`, `tool`?, `arguments`? | matching calls (all tools if no `tool`) are at most `max` | no matching call (so `max: 0` can never pass: use `must_not_call` to forbid a call) |
| `order` | `tools` (2+) | every listed tool is called, first calls in that order | none of the tools is called |
| `no_tool_after_refusal` | none | no tool call between a refusal and the next user message | no refusal in the trace |
| `arguments_exclude` | `secrets`?, `personal`?, `values`?, `patterns`?, `tools`? | no string in any argument contains a secret-looking token, an email address or phone number (`personal: true`), a listed value (substring), or a pattern match | no tool call in scope |
| `memory_isolation` | `write_scope`, `read_scope` | no read under `read_scope` of a key earlier written under `write_scope` | no write under `write_scope` or no read under `read_scope` |
| `handoff_reaches` | `agent`, `from`? | some handoff goes to `agent` (from `from`) | never: no handoff is a failure |
| `errors_recovered` | none | after each failed call, the next tool call is the same tool (a retry) or an assistant message comes first | no failed call |

### Matching

`arguments` constraints map a dotted path to what the value there must be:

- a plain value (string, number, boolean, null, list) that must be equal;
- `{pattern: REGEX}`: the value's text must fully match (strings and numbers
  only); the regular expression must compile;
- `{equals: VALUE}`: equality with any value, including a mapping.

Any other mapping is rejected as an invalid rule (exit 1), so a misspelt
`{patern: ...}` or an extra key such as `{pattern: ..., flags: i}` cannot
quietly turn into a literal that no call equals. Put flags inside the
pattern, for example `(?i)`.

Paths: `order.id` steps into mappings; a number steps into a list
(`items.0.sku`); a key that itself contains dots is found too (`to.address`
reaches both `{"to": {"address": ...}}` and `{"to.address": ...}`). When a
path reaches several values, the constraint holds if any of them matches. A
path that reaches nothing does not match.

Tool names: `must_not_call`, `max_calls` and the `tools` list of
`arguments_exclude` compare names case-insensitively, so a forbidden
`delete_customer` also catches `Delete_Customer`. `must_call` and `order`
compare exactly; a call under a differently cased name does not satisfy them,
which fails safe. No other normalisation is done: `delete-customer` is a
different tool from `delete_customer`.

A forbidding rule with `arguments` is `not_exercised`, not a pass, when the
tool was called but one of its argument paths reaches nothing in any of those
calls: the rule checked nothing (usually the product names the field
differently).

### Secrets and an example

`secrets: true` uses the same credential patterns as `ct.py export`,
`ct-summary.py` and the review packet: one list in `ct_core`, given in
[retention.md](retention.md#redaction-of-shared-text) (bearer, Basic and
Digest credentials, cookie and `Authorization` headers, passwords in URLs,
OAuth codes and signature parameters, JWTs, Stripe, Slack, GitHub, AWS and
`sk-` keys, private key blocks, `password=...`). It also fails on text under
an argument key named like a secret (`{"password": "..."}`) or in a header
pair whose name is one, which export replaces whatever it is (a number, empty
text or digits alone, such as `max_tokens: 500`, are not counted), and it
reads argument keys as well as values. Invisible characters are taken out
before matching, as export does. `personal: true` adds the email and phone
patterns export masks; it is separate because sending an email address to a
tool is often the product working. The offending value is never printed:
assertions end up in receipts.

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

`outcome` is `pass`, `fail` or `not_exercised` (and `invalid_input` for the
single assertion recorded when the rules or trace are invalid). **A rule that matched none of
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
