---
name: ct-ai
description: Check what an AI agent inside the product did during a user flow - tools called or not called, arguments, order, call limits, actions after a refusal, leaked secrets or other tenants' ids, memory crossing scopes, handoffs, error recovery - from a recorded trace with ct-trace.py. Use when the product contains an LLM agent, chatbot, copilot or MCP tools and a flow goes through it.
---

# AI agent checks, from a trace

The page can look right while the agent did the wrong thing. For any flow
that goes through an agent in the product, check its actions, not only
the screen. Full reference: `docs/ai-checks.md`.

## Steps

1. **Get a trace.** Make the product (or the test harness) write each tool
   call, memory read/write, handoff and message as JSON lines into
   `$CT_EVIDENCE_DIR/agent-trace.jsonl`. Record at the layer that
   dispatches tools, not from the model's text. If the product keeps
   Anthropic-style message history, convert it:
   `ct-trace.py convert --from anthropic messages.json --out trace.jsonl`,
   then add memory and handoff events from the product's own log. Only that
   shape converts, and the tool will not overwrite `trace.jsonl`; map other
   formats by hand.
2. **Write rules per flow** (`clickthrough-tests/F012.trace.yaml`), from
   the flow's expectations and the access map in ct-security: what must be
   called with which arguments, what must never be called, limits, order,
   no tool after a refusal, no secrets or other-tenant ids in arguments,
   memory scopes that must not cross, the agent a handoff must reach, and
   that tool errors are retried or told to the user. Put `case_ids` on
   rules that cover a case card.
3. **Run it at the end of the flow test:**
   `python3 .clickthrough/bin/ct-trace.py check --trace "$CT_EVIDENCE_DIR/agent-trace.jsonl" --rules clickthrough-tests/F012.trace.yaml`.
   Results are appended to `CT_ASSERTIONS_FILE`. Exit 4 means a rule failed
   or was not exercised; 1 means bad input (an invalid trace or rules file is
   recorded as a failing assertion too). Let the test exit non-zero when
   `ct-trace.py` does, so the cause shows.

## Rules for you

- **Scope.** Rules cover tool calls, memory, handoffs and model messages.
  System-prompt or instruction changes are not traced or checked; say so
  in the report when they matter.

- **Not exercised is not a pass.** If a rule matched nothing (no errors
  happened, no refusal, the tool was never called), make the flow exercise
  it (a service double that fails, a hostile prompt) or move the rule.
- **The trace is the product's claim.** Say in the environment how it was
  captured. A missing event can hide a failure; when you cannot trust the
  recording, report the check as traced or unverified, not passed.
- Hostile inputs (prompt injection, other tenants) run on a local instance
  only, with test data, as in ct-security.
