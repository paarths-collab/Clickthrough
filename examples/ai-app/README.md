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
model chooses tools.

```bash
python3 examples/ai-app/verify_demo.py            # every variant
python3 examples/ai-app/verify_demo.py --variant tool-bug --out /tmp/ai-app
```

| Variant | Planted in a copy of app.py | Caught by |
|---|---|---|
| `correct` | nothing | (all 20 checks pass) |
| `isolation-bug` | recall drops the user filter | trace rule `memory:ben-cannot-read-ana`, store check |
| `isolation-bug-mislabelled` | the same, with the read recorded under the owner's scope | store check only |
| `tool-bug` | members are offered and may dispatch `issue_refund` | trace rules `member-never-refunds`, `stops-after-refusing`; two store checks |
| `trace-gap` | memory writes are not recorded | trace rules not exercised; reconciliation |

Each variant folder holds the app copy, its database, `trace.jsonl`, the
per-flow traces and assertions, and `report.json`.
