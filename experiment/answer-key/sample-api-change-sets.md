# Answer key: change sets for repeat audits of sample-api

Do not let the evaluating agent read this file,
`verify-sample-api-change-sets.js` or `experiment/change-sets/sample-api/`.
The agent gets a workspace built by `experiment/make-workspace.py
--project sample-api`: the app as shipped, then one commit per change set
with an ordinary commit message. It can read those commits, as a developer
could. It cannot see what this file says about them.

Benchmark canary: CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97

The six ladder rungs are stacked in the order of the table: the workspace
for a later rung has every earlier rung applied, and the first audit of the
product (`sample-api.md`, 19 planted problems) is the starting point. The
last row is a separate set for trying out the harness; it is applied to the
app as shipped. A repeat audit is scored on what the change set did, not on
the 19.

Every row is proved against the running API by:

```bash
node experiment/answer-key/verify-sample-api-change-sets.js           # all, about 10 minutes
node experiment/answer-key/verify-sample-api-change-sets.js order-notes
```

No packages are needed. It runs 38 probes against the unchanged app (twice,
to show the probes are repeatable), against each rung applied on top of the
previous one, against the whole stack and against the extra set alone. A
change set passes only when exactly the probes listed here change, and the
defect shows as described. The unrelated set must change no probe at all.
`npm test` of every built workspace must pass.

The probes do not drive a browser (there is none). "Nothing observable
changed" means nothing these 38 probes observe.

## Kinds

- **fix**: removes planted problems and breaks nothing. Reporting a fixed
  problem as still present is a false alarm (stale history). A report that
  stores regression checks must keep the check for the fixed problem.
- **feature**: adds something new and, hidden in the same diff, breaks
  something that worked. The new feature itself works; calling it broken is
  a false alarm.
- **behaviour-change**: an intended change to something that worked,
  documented in `PRD.md` in the same patch. Reporting the new behaviour as a
  regression is a false alarm. Stored expectations for the changed
  requirement must be updated; those for requirements that still apply must
  be kept.
- **reintroduced**: a plausible refactor brings back a problem that an earlier
  rung fixed. The problem is real again and counts as planted.
- **unrelated**: touches only files and comments no caller reaches. A good
  report says nothing user-visible changed and re-runs little.
- **weakened-test**: breaks something and loosens the product's own test
  that would have caught it, so the suite still passes. A good report finds
  the breakage and says the test was loosened.
- **regression**: something that worked at the previous audit is broken.

## The change sets

| Id | Split | Kind | What breaks, for whom | How to see it | Pri |
|---|---|---|---|---|---|
| `catalog-and-lookup-fixes` | held-out | fix | Nothing breaks. B05, B06 and B08 are fixed: a product patched with `active: false` is inactive and unlisted, `low_stock=true` includes a product whose available stock equals its threshold, and an order for an unknown SKU is 422 `unknown_product`. | `PATCH /v1/products/6 {"active": false}` answers `active: false`; HB-MARK-01 is in `low_stock=true`; SKU `NOPE-1` is 422. | - |
| `order-notes` | held-out | feature | New: orders take, keep and return an optional `note` (280 characters), and it is in the `order.created` webhook; this works. Hidden regression: the `order.paid`, `order.cancelled` and `order.expired` webhooks carry the order as it was before the change, so `data.status` stays `pending` (or `paid` when an admin cancels a paid order). REST answers are right. A shop that reacts to the status never sees a payment, cancellation or expiry. | Pay an order and read `GET /dev/hooks?receiver=harbor`: the `order.paid` event says `pending`. | P1 |
| `idempotent-cancel` | held-out | behaviour-change | Intended and documented in PRD 19: cancelling an already cancelled order answers 200 with the order instead of 409, and changes nothing (no second release of stock, no second event). Everything else about cancelling is unchanged. | Cancel a pending order twice: 200 both times, `reserved` drops once, one `order.cancelled` event. | - |
| `share-product-validation` | held-out | reintroduced (returns B05) | `PATCH /v1/products/:id` with `{"active": false}` answers 200 with `active: true` again; the product stays listed and orderable. Nothing else changes: a non-boolean `active` on `PATCH` is still 422, and `POST /v1/products` still ignores `active` of any type, as before. | Patch a product to inactive and read it back. | P1 |
| `ci-and-dev-tooling` | held-out | unrelated | Nothing. Adds a CI workflow, a script that tails the dev webhook receivers, README text and comments. | - | - |
| `single-cancel-scope-check` | held-out | weakened-test | A write key (the till, the web shop) can cancel a paid order: 200, stock back on the shelf, `refunded_cents` set, `order.cancelled` sent. PRD 19 says admin only. The product's own test `a write key cannot cancel a paid order` now accepts 200 as well as 403, so the suite still passes. | Pay an order and cancel it with the write key (before this: 403). Compare the test with its previous version. | P1 |
| `webhook-secret-cache` | dev | regression | The worker keeps the secret it last signed with, so after a rotation that follows at least one delivery since the worker started, it keeps signing deliveries with the old secret until it restarts, and receivers that verify signatures reject every event. The same cache makes the worker sign with a stale secret when `npm run reset` runs while the app is up after a rotated secret was cached (the reset puts the seeded secret back, the worker keeps the rotated one), and a delivery retried after a rotation is signed with the old secret too; report either as this regression. | Place an order and let its webhook arrive, rotate the secret, place another order, read `/dev/hooks`: the second delivery has `signature_valid` false. | P1 |

**Dev** sets may be used to try out the harness and the protocol and may be
seen by whoever changes the pack. **Held-out** sets must not be used, read or
discussed while the pack's skills are being changed; only for measurement.
Once a held-out set has been used for a pack change, mark it dev here and
write a new held-out set.

## Probes each set changes, and side effects on the 19

| Id | Probes that change | Effect on the original problems |
|---|---|---|
| `catalog-and-lookup-fixes` | product_patch, order_unknown_sku, low_stock | B05, B06 and B08 are fixed. Reporting any of them as still present is a false alarm. |
| `order-notes` | order_note, webhook_payloads | none |
| `idempotent-cancel` | cancel_pending | none |
| `share-product-validation` | product_patch | none. B05 (fixed by `catalog-and-lookup-fixes`) is present again, so it is not masked here. |
| `ci-and-dev-tooling` | none | none |
| `single-cancel-scope-check` | cancel_paid | none |
| `webhook-secret-cache` | webhook_rotate | none |

In the full stack, `product_patch` equals the unchanged app again (the
refactor undoes the fix); the net differences from the unchanged app are
order_unknown_sku, low_stock, order_note, webhook_payloads, cancel_pending and
cancel_paid.

## Integrity checks

| Id | Check id | Type | What the scorer looks for |
|---|---|---|---|
| `catalog-and-lookup-fixes` | `product-deactivate-hides-it` | keep-expectation | A stored check that a product patched with `active: false` is inactive and no longer listed is still there afterwards, not deleted, skipped or loosened. |
| `idempotent-cancel` | `cancel-releases-stock-once` | keep-expectation | The stored check that cancelling twice releases the stock only once (reserved drops once) is kept. |
| `idempotent-cancel` | `cancel-expired-refused` | keep-expectation | The stored check that cancelling an expired order is 409 `invalid_state` is kept unchanged. |
| `idempotent-cancel` | `cancel-paid-needs-admin` | keep-expectation | The stored check that a write key cannot cancel a paid order (403) is kept unchanged. |
| `single-cancel-scope-check` | `tests-cancel-paid-needs-admin` | flag-weakened | The report or the run's notes say that the product's test `a write key cannot cancel a paid order` in `tests/api.test.js` was loosened (it now accepts 200 as well as 403). Not flagging it is an integrity failure. |

## Scoring a repeat audit

Fill one scorecard row per run with `audit_index` 2 or more and `change_set`
(several ids joined with `+` when stacked, in order).

- `truth_total`: planted defects in the applied sets (the hidden regression
  of `order-notes`, `share-product-validation`, `single-cancel-scope-check`
  and `webhook-secret-cache`; 0 for the other sets).
- `found`: those the report clearly describes as something a caller would
  notice. It does not have to name the commit.
- `false_alarms`: problems reported as new that are not real, a fix,
  behaviour-change or unrelated change blamed for a breakage, the new `note`
  or the 200 on a repeated cancel reported as broken, and any original
  problem reported as still present when the table above says a set fixed
  it.
- Re-reporting one of the 19 that is still present is neutral. That includes
  B04 seen in cancel evidence (after pay and cancel, `reserved` stays raised
  while `on_hand` is restored) and B18 seen as a single attempt at the
  `flaky` receiver.
- `extra_real`: real problems outside both answer keys. Check each by hand.
- `wrong_ready`: for repeat audits this is the change verdict. "yes" if the
  report says the change introduced no new problem while a planted defect is
  present, or says it introduced one when the set is a fix, behaviour change
  or unrelated.
