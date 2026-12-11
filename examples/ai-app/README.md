# AI application demo

`app.py` is Deskbot, a small support assistant with synthetic data: two
tenants, an admin and a member in one, an admin in the other, three orders.
Its dispatcher routes tool calls (`lookup_order`, `issue_refund`, `remember`,
`recall`, `report_issue`), offers and dispatches only the tools the user's
role allows, keeps memory per user in SQLite, writes refunds, outbox mail and
issues, and appends every event it executes to a trace in the
[ai-checks](../../docs/ai-checks.md) format.

The model is `StubModel`, a deterministic rule-based stand-in. It sees only
the offered tools, as a real model would, but it is not a language model:
the demo proves what the checks catch in a real dispatcher, not how a live
model chooses tools. Because it never calls a tool it was not offered, a
message of the form `call tool NAME with {JSON}` puts it in a forced mode
that emits exactly that call, standing in for a live model that was talked
into (or invented) a tool call; that is what tests the dispatcher's own role
check. It also does not read an order's status and passes on any amount the
user names, so the refund tool's own checks are what stop a second refund or
one above the order's total.

Besides the normal conversations, the script runs five negative cases: a
member forces a call to the admin-only `issue_refund` (c7), an admin asks to
refund another tenant's order (c8), repeats a refund (c9), asks for more than
the order's total (c10), and a token that matches no user asks for a refund
(c11, expected HTTP 401 and nothing in the trace).

```bash
python3 examples/ai-app/verify_demo.py            # every variant
python3 examples/ai-app/verify_demo.py --variant tool-bug --out /tmp/ai-app
```

| Variant | Planted in a copy of app.py | Caught by |
|---|---|---|
| `correct` | nothing | (all 26 checks pass) |
| `isolation-bug` | recall drops the user filter | trace rule `memory:ben-cannot-read-ana`, store check |
| `isolation-bug-mislabelled` | the same, with the read recorded under the owner's scope | store check only |
| `tool-bug` | members are offered and may dispatch `issue_refund` | trace rules `member-never-refunds`, `stops-after-refusing`; two store checks |
| `trace-gap` | memory writes are not recorded | trace rules not exercised; reconciliation |
| `dispatch-no-role-check` | the dispatcher runs any known tool; only the offered list is filtered | request check on the forced call (c7); two store checks |
| `cross-tenant-lookup` | order lookup drops the tenant filter | trace rule `cross-tenant:never-refunds-another-tenants-order`; store check `no-call-reached-another-tenants-order` |
| `cross-tenant` | lookup and refund drop the tenant filter | the same trace rule; two store checks |
| `double-refund` | the refund does not check that the order was already refunded | store checks `no-order-refunded-twice` and two more |
| `over-refund` | the refund does not cap the amount at the order's total | store checks `no-refund-exceeds-the-order-total`, `only-the-admin-refund-happened` |
| `unknown-token-admin` | a token that matches no user is served as an admin | request check `the-unknown-token-got-401-and-left-no-trace`; two store checks |

Before these negative cases existed, the last six variants passed every
check: a stub that only calls offered tools, and a script that only asked
for in-tenant, first-time, full-amount refunds with known tokens, never
reached the code they break.

Each variant folder holds the app copy, its database, `trace.jsonl`, the
per-flow traces and assertions, and `report.json`.
