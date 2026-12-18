#!/usr/bin/env python3
"""Record that a named person approved case expectations or the test plan.

Usage:
    python3 ct-approve.py cases --by "<who approved>" CASE_ID [CASE_ID ...]
    python3 ct-approve.py cases --by "<who approved>" --all
    python3 ct-approve.py plan --by "<who approved>"
    python3 ct-approve.py inventory --by "<who reviewed>" --notes "<what was reconciled>"
    python3 ct-approve.py list [--json]
    python3 ct-approve.py test FLOW_ID [FLOW_ID ...] --by "<who approved>"
    python3 ct-approve.py test --all-changed --by "<who approved>"

Run it only after the person named in --by approved the expectations as
printed. It writes `approved_by` and `approved_on` into each case card and
pins a hash of the expectation in .clickthrough/approvals.yaml, which
ct-check.py compares on every run. Only those two lines are added to a card:
comments, layout and line endings stay as they were, and a card whose text
cannot be edited that way is refused and left unchanged. Cards, then
approvals.yaml, are each replaced through a temp file, so an interrupted run
never leaves a half-written file. A case whose `source` is missing or
`assumption` is refused: record where the expectation comes from first.
When `source` (before any `#`) names a project file, the pin also records
`source_path` and `source_sha256`, that document as it was when approved;
ct-check.py warns when it later changes or disappears.
A case whose card is outside .clickthrough/ is refused too: writing into a
product file would change the product fingerprint. If any case card cannot
be read, nothing is approved.
Naming a case that is pinned but in no card removes its approval.
`--all` approves every case not yet approved or changed since approval.

`plan` pins the plan scope: the flow ids with their priorities, every coverage
check id and category, the not_applicable checks with their reasons, and the
excluded surfaces and areas. It prints that scope;
run it only after the person saw it and agreed. The approval goes stale when
the scope changes, not when flows are run.

`list` writes nothing. It prints what was agreed: each approved case with its
expectation, source, approver and date, and whether the approval is still
current (the expectation, source or flow changed, or the cited document
changed or is gone), then the cases not approved yet, the plan approval and
the inventory review and the test approvals, each with the same current / not
current answer, and the changed tests still waiting for approval.

`inventory` records the reconciliation of .clickthrough/inventory.json as
`inventory_review` in flows.yaml: reviewer, date, notes, and the inventory's
`items_sha256` and `items_count` (plus its `product_sha256`). It prints the
number of entries per kind; run it only after the reviewer went through the
inventory, its scan limits and the runtime and docs. `items_sha256` and
`items_count` record exactly which entries the reviewer saw (any entry added,
removed or renamed gives a different digest); `list` compares them with the
current inventory. The inventory must be current (regenerate it first): the
product unchanged since it was generated, written by this version of
ct-inventory.py (its `scanner_sha256`), and no entry point in the traffic
captured under .clickthrough/runs/ that it does not list (docs/api-from-traffic.md);
only the `inventory_review` value in flows.yaml changes.

`test` pins the sha256 of a flow's test file as it is now. ct-check.py needs
it when the regression test of a fixed critical or high bug changed (or the
flow names another file) since the run that proved the fix. Run it only after
the person read the change to the test; the gate compares hashes and cannot
judge whether the new assertions are sound. Several flow ids may be named (a
shared helper change touches every flow that uses it), and `--all-changed`
approves every test the gate lists as changed and not approved, printing each
one; if any flow cannot be approved, nothing is.

Exit 1 if any case was refused (the others are still recorded), or if the
registry, approvals file or a case card cannot be read (nothing is recorded).
See docs/approved-rules.md.
"""
import argparse
import datetime
import importlib.util
import json
import os
import sys
import uuid
from pathlib import Path

_spec = importlib.util.spec_from_file_location("ct_check", str(Path(__file__).with_name("ct-check.py")))
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)
yaml = check.yaml
# The comment-keeping, parse-verified text edit of flows.yaml (ct_core.save_result_in_place)
# only edits flows, so the case edit below reuses its helpers rather than copying them.
import ct_traffic  # noqa: E402
from ct_core import UnsafeEdit, _inline, _node_end, content_digest, content_digests, identity, support_digest, test_imports  # noqa: E402  (ct-check already put scripts/ on sys.path)


def write_atomic(path, text):
    """Replace `path` with `text` through a temp file in the same folder, so an interrupted
    write leaves the old file whole. Line endings in `text` are written as given."""
    path = Path(path)
    tmp = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o7777)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def write_yaml(path, data, header=""):
    write_atomic(path, header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def edit_case_text(text, case_id, fields):
    """Return `text` with `fields` set on the case `case_id`, leaving every other byte alone.

    Keys already on the case get a new value in place; missing keys are added after the
    case's last key (block mapping) or before the closing brace (flow mapping)."""
    nl = "\r\n" if "\r\n" in text else "\n"
    document = yaml.compose(text, Loader=yaml.SafeLoader)
    cases = None
    if isinstance(document, yaml.MappingNode):
        cases = next((v for k, v in document.value if isinstance(k, yaml.ScalarNode) and k.value == "cases"), None)
    if not isinstance(cases, yaml.SequenceNode):
        raise UnsafeEdit("`cases` is not a plain list")
    nodes = [n for n in cases.value if isinstance(n, yaml.MappingNode)
             and any(isinstance(k, yaml.ScalarNode) and k.value == "id" and isinstance(v, yaml.ScalarNode)
                     and v.value == case_id for k, v in n.value)]
    if len(nodes) != 1:
        raise UnsafeEdit(f"case {case_id} appears {len(nodes)} times in the card")
    node = nodes[0]
    keys = [k.value if isinstance(k, yaml.ScalarNode) else None for k, _ in node.value]
    edits, missing = [], []   # edits: (start, order, end, replacement)
    for name, value in fields.items():
        if keys.count(name) > 1:
            raise UnsafeEdit(f"case {case_id} repeats the key {name}")
        if name not in keys:
            missing.append((name, value))
            continue
        old = node.value[keys.index(name)][1]
        start, end = old.start_mark.index, _node_end(old)
        new = _inline(value)
        if start == end:
            new = " " + new
        if end > start and text[end - 1] == "\n":
            new += "\r\n" if text[end - 2:end] == "\r\n" else "\n"
        edits.append((start, 0, end, new))
    if missing:
        if node.flow_style:
            close = node.end_mark.index - 1
            if text[close] != "}":
                raise UnsafeEdit(f"case {case_id} has an unexpected inline layout")
            edits.append((close, 1, close, "".join(f", {k}: {_inline(v)}" for k, v in missing)))
        else:
            indent = " " * node.value[0][0].start_mark.column
            lines = "".join(f"{indent}{k}: {_inline(v)}{nl}" for k, v in missing)
            at = _node_end(node.value[-1][1])
            if at == 0 or text[at - 1] != "\n":
                newline = text.find("\n", at)
                if newline < 0:
                    at, lines = len(text), nl + lines
                else:
                    at = newline + 1
            edits.append((at, 1, at, lines))
    for start, _, end, new in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        text = text[:start] + new + text[end:]
    return text


def edit_card(root, path, approved):
    """The card's new text with `approved` ({case id: fields}) applied, verified to parse
    to the old card with exactly those fields changed. Raises ValueError if it cannot."""
    import copy
    file = check.local_file(root, path)
    with open(file, encoding="utf-8", newline="") as stream:   # keep CRLF (or mixed) endings
        text = stream.read()
    try:
        expected = copy.deepcopy(yaml.safe_load(text))
        for cid, fields in approved.items():
            text = edit_case_text(text, cid, fields)
            next(c for c in expected["cases"] if isinstance(c, dict) and c.get("id") == cid).update(fields)
        try:
            edited = yaml.safe_load(text)
        except yaml.YAMLError:
            edited = None
        if edited != expected:
            raise UnsafeEdit("a targeted edit would change more than approved_by and approved_on")
    except UnsafeEdit as exc:
        raise ValueError(str(exc)) from None
    return text


def source_pin(root, source):
    """`source_path` and `source_sha256` of the project file a case cites (the part of `source`
    before `#`), as it is now; empty when the source is not a readable project file (a URL, a
    meeting, free text). They sit outside the pin's own hash, so the gate can report a cited
    document that changed after approval without invalidating the approval."""
    path = source.split("#", 1)[0].strip()
    try:
        return {"source_path": path, "source_sha256": check.digest(check.local_file(root, path, nonempty=False))}
    except (OSError, ValueError):
        return {}


def approve_cases(root, registry, approvals, cards, ids, everything, by, on):
    """Pin the approved cases and return (refused ids, {card path: new card text}).

    Nothing is written here: the caller writes the cards, then approvals.yaml."""
    pins = approvals.get("cases") or {}
    wanted, refused, writes = set(ids), [], {}
    audit_dir = (Path(root) / ".clickthrough").resolve()
    for path, card in cards:
        inside = (Path(root) / path).resolve().is_relative_to(audit_dir)
        pending = {}   # case id -> (fields, new pin, message)
        for case in card["cases"]:
            cid = case.get("id") if isinstance(case, dict) else None
            if not isinstance(cid, str) or not (everything or cid in wanted):
                continue
            wanted.discard(cid)
            pin = pins.get(cid)
            current = isinstance(pin, dict) and pin.get("sha256") == check.case_pin(case)
            if everything and current:
                continue
            if not inside:
                # Writing the approval into a product file would change the product
                # fingerprint and stale every receipt.
                refused.append(cid)
                print(f"REFUSED {cid}: its card {path} is outside .clickthrough/; move the card there first")
                continue
            source = str(case.get("source") or "").strip()
            if not source or source.lower() == "assumption" or not case.get("expectation"):
                refused.append(cid)
                print(f"REFUSED {cid}: needs an expectation and a `source` that is not `assumption`")
                continue
            fields = {"approved_by": by, "approved_on": on}
            note = " (re-approved: changed since the last approval)" if pin is not None and not current else ""
            new_pin = {"approved_by": by, "approved_on": on, "sha256": check.case_pin({**case, **fields}),
                       **source_pin(root, source)}
            pending[cid] = (fields, new_pin,
                            f"approved {cid}{note}: {case['expectation']!r} [source: {source}]")
        if not pending:
            continue
        try:
            writes[path] = edit_card(root, path, {cid: fields for cid, (fields, _, _) in pending.items()})
        except (OSError, ValueError) as exc:
            refused.extend(pending)
            print(f"REFUSED {', '.join(pending)}: cannot record the approval in {path} without changing anything "
                  f"else ({exc}); the card was not changed. Simplify that case entry and approve again")
            continue
        for cid, (_, new_pin, message) in pending.items():
            pins[cid] = new_pin
            print(message)
    for cid in sorted(wanted):
        if cid in pins:
            del pins[cid]
            print(f"removed approval for {cid}: it is in no case card")
        else:
            refused.append(cid)
            print(f"REFUSED {cid}: no such case in the registry's case cards")
    approvals["cases"] = pins
    return refused, writes


def approve_plan(root, registry, approvals, by, on):
    scope = check.plan_scope(registry, check.read_coverage_checks(root))
    approvals["plan"] = {"approved_by": by, "approved_on": on, "sha256": check.fingerprint(scope), "scope": scope}
    print(f"plan approved by {by} on {on}: {len(scope['flows'])} flows, {len(scope['checks'])} coverage checks")
    for key in ("flows", "checks", "not_applicable", "excluded"):
        print(f"  {key}: " + ("none" if not scope[key] else ""))
        for entry in scope[key]:
            print(f"    {entry}")


def set_top_level(text, key, value):
    """`text` (a YAML mapping) with the top-level `key` set to `value` on one line; nothing else changes."""
    document = yaml.compose(text, Loader=yaml.SafeLoader)
    if not isinstance(document, yaml.MappingNode):
        raise UnsafeEdit("the registry is not a YAML mapping")
    nodes = [v for k, v in document.value if isinstance(k, yaml.ScalarNode) and k.value == key]
    if len(nodes) > 1:
        raise UnsafeEdit(f"{key} appears {len(nodes)} times")
    if nodes:
        start, end = nodes[0].start_mark.index, _node_end(nodes[0])
        new = (" " if start == end else "") + _inline(value)
        if end > start and text[end - 1] == "\n":
            new += "\r\n" if text[end - 2:end] == "\r\n" else "\n"
        return text[:start] + new + text[end:]
    nl = "\r\n" if "\r\n" in text else "\n"
    return text + ("" if not text or text.endswith("\n") else nl) + f"{key}: {_inline(value)}{nl}"


def approve_inventory(root, path, by, on, notes):
    """The registry's new text with `inventory_review` pinning the current inventory. Raises ValueError."""
    spec = importlib.util.spec_from_file_location("ct_inventory", str(Path(__file__).with_name("ct-inventory.py")))
    inventory = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inventory)
    try:
        with open(os.path.join(root, ".clickthrough", "inventory.json"), encoding="utf-8") as handle:
            doc = json.load(handle)
        items, diagnostics = doc["items"], doc.get("diagnostics") or []
        items_sha256, items_count = inventory.items_digest(items, diagnostics)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f".clickthrough/inventory.json cannot be read ({exc}); run ct-inventory.py --json "
                         "--out .clickthrough/inventory.json") from None
    if doc.get("product_sha256") != identity(root)["product_sha256"]:
        raise ValueError(".clickthrough/inventory.json is stale: regenerate it with ct-inventory.py --json "
                         "--out .clickthrough/inventory.json, review the new list, then record the review")
    if doc.get("scanner_sha256") != inventory.scanner_sha256():
        raise ValueError(".clickthrough/inventory.json was generated by another version of ct-inventory.py: "
                         "regenerate it with ct-inventory.py --json --out .clickthrough/inventory.json, review the "
                         "new list, then record the review")
    missing = ct_traffic.unrecorded(root, doc)
    if missing:
        raise ValueError(".clickthrough/inventory.json is stale: " + ct_traffic.stale_message(missing)
                         + ", review the new list, then record the review")
    if doc.get("items_sha256") != items_sha256:
        raise ValueError(".clickthrough/inventory.json has no matching items_sha256: regenerate it with this "
                         "version of ct-inventory.py")
    review = {"reviewer": by, "reviewed_on": on, "notes": notes, "items_sha256": items_sha256,
              "items_count": items_count, "product_sha256": doc["product_sha256"]}
    with open(path, encoding="utf-8", newline="") as stream:   # keep CRLF (or mixed) endings
        text = stream.read()
    try:
        expected = yaml.safe_load(text) or {}
        new = set_top_level(text, "inventory_review", review)
        if yaml.safe_load(new) != {**expected, "inventory_review": review}:
            raise UnsafeEdit("the edit would change more than inventory_review")
    except (UnsafeEdit, yaml.YAMLError) as exc:
        raise ValueError(f"cannot record the review in {path} without changing anything else ({exc})") from None
    counts = {}
    for item in items:
        if not item.get("test"):
            counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    print(f"inventory reviewed by {by} on {on}: {items_count} entries, {len(diagnostics)} scan limits")
    for kind, count in sorted(counts.items()):
        print(f"  {kind}: {count}")
    return new


CASE_STATUS = {
    "current": "current",
    "expectation_changed": "NOT CURRENT: the expectation, source or flow changed since it was approved",
    "source_changed": "NOT CURRENT: {path} changed since it was approved",
    "source_missing": "NOT CURRENT: {path} is gone",
    "not_in_any_card": "NOT CURRENT: the case is in no case card any more",
}


def load_inventory_module():
    spec = importlib.util.spec_from_file_location("ct_inventory", str(Path(__file__).with_name("ct-inventory.py")))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def list_approvals(root, registry, approvals):
    """What was agreed and whether each approval still holds. Reads only; writes nothing."""
    pins = approvals.get("cases") or {}
    cards, problems = check.load_cards(root, registry)
    cases, not_approved, listed = [], [], set()
    for path, card in cards:
        for case in card["cases"]:
            cid = case.get("id") if isinstance(case, dict) else None
            if not isinstance(cid, str) or cid in listed:
                continue
            listed.add(cid)
            pin = pins.get(cid)
            if not isinstance(pin, dict):
                not_approved.append(cid)
                continue
            status = "current" if pin.get("sha256") == check.case_pin(case) else "expectation_changed"
            if status == "current" and pin.get("source_sha256"):
                try:
                    same = check.digest(check.local_file(root, pin.get("source_path"), nonempty=False)) == pin["source_sha256"]
                    status = "current" if same else "source_changed"
                except (OSError, ValueError):
                    status = "source_missing"
            cases.append({"id": cid, "expectation": case.get("expectation"), "source": case.get("source"),
                          "approved_by": pin.get("approved_by"), "approved_on": str(pin.get("approved_on")),
                          "card": path, "flow": case.get("flow"), "status": status,
                          "source_pinned": bool(pin.get("source_sha256"))})
    for cid, pin in pins.items():
        if cid not in listed and isinstance(pin, dict):
            cases.append({"id": cid, "expectation": None, "source": None, "approved_by": pin.get("approved_by"),
                          "approved_on": str(pin.get("approved_on")), "card": None, "flow": None,
                          "status": "not_in_any_card", "source_pinned": bool(pin.get("source_sha256"))})
    plan = approvals.get("plan") or {}
    if plan.get("sha256"):
        scope = check.plan_scope(registry, check.read_coverage_checks(root))
        plan = {"approved_by": plan.get("approved_by"), "approved_on": str(plan.get("approved_on")),
                "status": "current" if check.fingerprint(scope) == plan["sha256"] else "changed",
                "flows": len(scope["flows"]), "checks": len(scope["checks"])}
    else:
        plan = {"status": "not_approved"}
    return {"cases": cases, "not_approved": not_approved, "unreadable_cards": [p for p, _, _ in problems],
            "plan": plan, "inventory_review": inventory_review_status(root, registry),
            **test_approvals(root, registry, approvals)}


def test_approvals(root, registry, approvals):
    """{"tests": each recorded test approval with whether the gate counts it, "tests_waiting": flows whose
    changed test the gate holds until a person approves it, or None when the history cannot be read}."""
    try:
        changes = gate_test_changes(root, registry, approvals)
    except (OSError, ValueError, TypeError, AttributeError, yaml.YAMLError):
        changes = None
    waiting = None if changes is None else sorted({c["flow"] for c in changes if not c["approved_by"]})
    return {"tests": test_approval_status(root, registry, approvals, changes), "tests_waiting": waiting}


def test_approval_status(root, registry, approvals, changes=None):
    """Each recorded test approval: flow, test file, approver, date, and whether the gate counts it, decided by
    the gate's own rule (ct-history.py test_pin_problem) on the same hashes. For a flow the gate pins now
    (changes, from gate_test_changes) the helpers are compared when the gate compares them; otherwise when the
    approval recorded them."""
    pins = approvals.get("tests")
    if not isinstance(pins, dict):
        return []
    history = check.load_history()
    flows = {f.get("id"): f for f in registry.get("flows") or [] if isinstance(f, dict)}
    pinned_now = {c["flow"]: c for c in changes or []}
    supports = set(check.support_digests(root, registry))
    out = []
    for fid, pin in sorted(pins.items(), key=lambda item: str(item[0])):
        if not isinstance(pin, dict):
            continue
        entry = {"flow": fid, "test_file": pin.get("test_file"), "approved_by": pin.get("approved_by"),
                 "approved_on": str(pin.get("approved_on") or "")}
        flow = flows.get(fid)
        if flow is None:
            out.append({**entry, "status": "flow_missing"})
            continue
        try:
            currents = content_digests(check.local_file(root, flow.get("test_file"), nonempty=False))
        except ValueError:
            currents = None
        except OSError:
            out.append({**entry, "status": "test_unreadable"})
            continue
        gate = pinned_now.get(fid)
        helpers_checked = gate["helpers_differ"] if gate else bool(pin.get("test_support_sha256"))
        imports = None
        if (gate.get("imports_differ") if gate else bool(pin.get(history.IMPORTS_FIELD))) and currents is not None:
            imports = test_imports(root, flow.get("test_file"))["sha256"]
        problem = history.test_pin_problem(pin, flow.get("test_file"), currents or set(), supports, helpers_checked, imports)
        if problem is None:
            status = "current"
        elif problem in ("no_approver", "test_file_changed") or currents is not None:
            status = problem
        else:
            status = "test_missing"
        out.append({**entry, "status": status})
    return out


def inventory_review_status(root, registry):
    review = registry.get("inventory_review")
    if not isinstance(review, dict) or not review.get("reviewer"):
        return {"status": "none"}
    out = {"reviewer": review.get("reviewer"), "reviewed_on": str(review.get("reviewed_on") or ""),
           "notes": review.get("notes"), "items_count": review.get("items_count")}
    try:
        with open(os.path.join(root, ".clickthrough", "inventory.json"), encoding="utf-8") as handle:
            doc = json.load(handle)
        if doc.get("product_sha256") != identity(root)["product_sha256"] or (
                ("version" in doc or "items_sha256" in doc)
                and doc.get("scanner_sha256") != load_inventory_module().scanner_sha256()) or ct_traffic.unrecorded(root, doc):
            return {**out, "status": "inventory_out_of_date"}
        if review.get("items_sha256"):
            digest, count = load_inventory_module().items_digest(doc["items"], doc.get("diagnostics") or [])
            return {**out, "items_now": count, "status": "current" if digest == review["items_sha256"] else "changed"}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {**out, "status": "inventory_unreadable"}
    return {**out, "status": "current" if review.get("product_sha256") == doc.get("product_sha256") else "changed"}


def print_list(data):
    cases = data["cases"]
    print("Approved requirements (case expectations a person approved; .clickthrough/approvals.yaml)")
    if not cases:
        print("  No case is approved yet.")
    for c in cases:
        path = (c["source"] or "").split("#", 1)[0].strip()
        print(f"\n{c['id']}  {c['expectation'] if c['expectation'] is not None else '(no longer in a case card)'}")
        if c["card"]:
            print(f"  source {c['source']}; approved by {c['approved_by']} on {c['approved_on']}")
            print(f"  card {c['card']}, checked by flow {c['flow']}"
                  + ("" if c["source_pinned"] else "; the source document is not pinned, so changes to it are not seen"))
        else:
            print(f"  approved by {c['approved_by']} on {c['approved_on']}")
        print("  " + CASE_STATUS[c["status"]].format(path=path))
    current = sum(c["status"] == "current" for c in cases)
    if cases:
        print(f"\n{len(cases)} approved: {current} current, {len(cases) - current} not current"
              + (" (re-read them with the person, then re-approve: ct-approve.py cases ...)" if current < len(cases) else ""))
    if data["not_approved"]:
        print("Not approved yet: " + ", ".join(data["not_approved"]))
    if data["unreadable_cards"]:
        print("Case cards that cannot be read: " + ", ".join(data["unreadable_cards"]))
    plan = data["plan"]
    if plan["status"] == "not_approved":
        print("\nPlan: not approved")
    else:
        print(f"\nPlan: approved by {plan['approved_by']} on {plan['approved_on']}; "
              + ("current" if plan["status"] == "current" else "NOT CURRENT: the flows, priorities or coverage scope changed")
              + f" ({plan['flows']} flows, {plan['checks']} coverage checks)")
    review = data["inventory_review"]
    if review["status"] == "none":
        print("Inventory review: none recorded")
    else:
        state = {"current": "current", "changed": "NOT CURRENT: the entry points changed since the review",
                 "inventory_out_of_date": "cannot tell: .clickthrough/inventory.json is out of date; regenerate it",
                 "inventory_unreadable": "cannot tell: .clickthrough/inventory.json cannot be read"}[review["status"]]
        print(f"Inventory review: by {review['reviewer']} on {review['reviewed_on'] or 'an unrecorded date'}, "
              f"{review['items_count'] if review['items_count'] is not None else 'an unrecorded number of'} entries; {state}")
    tests = data["tests"]
    print("\nTest approvals (a changed test after a recorded failure, read by a person):"
          + ("" if tests else " none recorded"))
    for t in tests:
        state = {"current": "current", "test_changed": "NOT CURRENT: the test file changed since",
                 "no_approver": "NOT CURRENT: no approver is recorded, so the gate does not count it",
                 "test_unreadable": "cannot tell: the test file cannot be read",
                 "helpers_changed": "NOT CURRENT: the shared test helpers changed since",
                 "imports_changed": "NOT CURRENT: the files the test imports that no helper hash covers changed since",
                 "test_file_changed": "NOT CURRENT: the flow names another test file now",
                 "test_missing": "NOT CURRENT: the test file is gone",
                 "flow_missing": "NOT CURRENT: the flow is no longer in flows.yaml"}[t["status"]]
        print(f"  {t['flow']}  {t['test_file']}: approved by {t['approved_by']} on {t['approved_on']}; {state}")
    waiting = data["tests_waiting"]
    if waiting is None:
        print("Changed tests waiting for approval: cannot tell (the run history cannot be read)")
    elif waiting:
        print("Changed tests waiting for a person's approval: " + ", ".join(waiting)
              + " (after the person read the change: ct-approve.py test FLOW... --by ...)")
def approve_test(root, registry, approvals, flow_id, by, on):
    """Pin the current content of one flow's test file. Returns an error message, or None."""
    flows = [f for f in registry.get("flows") or [] if isinstance(f, dict) and f.get("id") == flow_id]
    if len(flows) != 1:
        return f"flow {flow_id} is not in flows.yaml exactly once"
    test_file = flows[0].get("test_file")
    try:
        path = check.local_file(root, test_file, nonempty=False)
    except ValueError as exc:
        return f"flow {flow_id} has no test file to approve: {exc}"
    # The shared helpers too: a regression test can be weakened through a helper it calls.
    pin = {"test_file": test_file, "test_sha256": content_digest(path),
           "test_support_sha256": support_digest(root, registry),
           # and what it imports from outside the tests folder, which a flow with a failure on record is held to
           "test_imports_sha256": test_imports(root, test_file)["sha256"], "approved_by": by, "approved_on": on}
    tests = approvals.get("tests")
    if tests is None:
        tests = approvals["tests"] = {}
    elif not isinstance(tests, dict):
        return f"`tests` in {check.APPROVALS} is not a mapping of flow ids; fix or remove it, then approve again"
    tests[flow_id] = pin
    print(f"test of {flow_id} approved by {by} on {on}: {test_file} sha256 {pin['test_sha256']}")
    print("  This records that a person reviewed this test content; the gate cannot judge whether its assertions are sound.")
    return None


def changed_tests(root, registry, approvals):
    """Flow ids whose test or shared helpers changed since they ran with a failure on record (or as a fixed
    bug's regression test) and that no person approved: what the gate blocks on (ct-history.py rules)."""
    return sorted({c["flow"] for c in gate_test_changes(root, registry, approvals) if not c["approved_by"]})


def gate_test_changes(root, registry, approvals):
    """The gate's regression_changes() entries for this project (ct-history.py), approved or not."""
    history = check.load_history()
    try:
        bugs = (yaml.safe_load(open(os.path.join(root, ".clickthrough", "bugs.yaml"), encoding="utf-8")) or {}).get("bugs")
    except FileNotFoundError:
        bugs = []
    bugs = [b for b in bugs if isinstance(b, dict)] if isinstance(bugs, list) else []
    flows = [f for f in registry.get("flows") or [] if isinstance(f, dict)]
    try:
        facts = history.observed_facts(Path(root))
    except history.Invalid as exc:
        raise ValueError(str(exc))
    return history.regression_changes(root, facts, flows, approvals, check.support_digests(root, registry), bugs)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=["cases", "plan", "inventory", "list", "test"])
    parser.add_argument("ids", nargs="*", help="case ids to approve")
    parser.add_argument("--by", help="who approved, e.g. 'product owner, in chat' (not for list)")
    parser.add_argument("--json", action="store_true", help="list: print JSON")
    parser.add_argument("--on", default=datetime.date.today().isoformat(), help="approval date, YYYY-MM-DD")
    parser.add_argument("--all", action="store_true", help="every case not yet approved or changed since approval")
    parser.add_argument("--notes", help="inventory: what the reviewer reconciled (scan limits, runtime, docs)")
    parser.add_argument("--all-changed", action="store_true",
                        help="test: every flow whose test or shared helpers changed and are not approved")
    parser.add_argument("--file", default=".clickthrough/flows.yaml")
    # Intermixed: Python 3.11 otherwise refuses ids written after --by, the documented order.
    args = parser.parse_intermixed_args()
    by = (args.by or "").strip()
    if not by and args.what != "list":
        parser.error("--by must name who approved")
    try:
        datetime.date.fromisoformat(args.on)
    except ValueError:
        parser.error("--on must be a date, YYYY-MM-DD")
    if args.what in ("plan", "inventory", "list") and (args.ids or args.all):
        parser.error(f"{args.what} takes no case ids")
    if args.what == "inventory" and not (args.notes or "").strip():
        parser.error("inventory needs --notes: what the reviewer reconciled")
    if args.all_changed and args.what != "test":
        parser.error("--all-changed is for test only")
    if args.what == "cases" and bool(args.ids) == args.all:
        parser.error("name case ids, or pass --all")
    root = os.path.dirname(os.path.dirname(os.path.abspath(args.file)))
    try:
        with open(args.file, encoding="utf-8") as handle:
            registry = yaml.safe_load(handle) or {}
        if not isinstance(registry, dict):
            raise ValueError("registry must be a YAML object")
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"ERROR cannot read {args.file}: {exc}", file=sys.stderr)
        return 1
    if args.what == "inventory":
        try:
            text = approve_inventory(root, args.file, by, args.on, args.notes.strip())
        except (OSError, ValueError) as exc:
            print(f"ERROR {exc}; nothing was recorded", file=sys.stderr)
            return 1
        write_atomic(args.file, text)
        return 0
    try:
        approvals = check.load_approvals(root)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"ERROR {check.APPROVALS} cannot be read: {exc}. Restore it from version control; "
              "nothing was approved", file=sys.stderr)
        return 1
    if args.what == "list":
        data = list_approvals(root, registry, approvals)
        if args.json:
            print(json.dumps(data, indent=2, ensure_ascii=False))
        else:
            print_list(data)
        return 0
    approvals.setdefault("version", 1)
    refused, writes = [], {}
    if args.what == "plan":
        approve_plan(root, registry, approvals, by, args.on)
    elif args.what == "test":
        if args.all or bool(args.ids) == args.all_changed:
            parser.error("test takes flow ids, or --all-changed")
        ids = list(dict.fromkeys(args.ids))
        if args.all_changed:
            try:
                ids = changed_tests(root, registry, approvals)
            except (OSError, ValueError, yaml.YAMLError) as exc:
                print(f"ERROR the history cannot be read: {exc}; nothing was approved", file=sys.stderr)
                return 1
            if not ids:
                print("no changed test needs approval")
                return 0
        for flow_id in ids:
            problem = approve_test(root, registry, approvals, flow_id, by, args.on)
            if problem:
                print(f"ERROR {problem}; nothing was approved", file=sys.stderr)
                return 1
    else:
        cards, problems = check.load_cards(root, registry)
        for path, _, reason in problems:
            print(f"ERROR case card {path} cannot be read: {reason}", file=sys.stderr)
        if problems:
            print("nothing was approved: fix the case cards first", file=sys.stderr)
            return 1
        refused, writes = approve_cases(root, registry, approvals, cards, args.ids, args.all, by, args.on)
    # Cards first, then the pins: an interruption never leaves a half-written file.
    for path, text in writes.items():
        write_atomic(check.local_file(root, path), text)
    write_yaml(os.path.join(root, check.APPROVALS), approvals,
               "# Human approvals, written by ct-approve.py. Protect this file with ct-guard.py\n"
               "# against a trusted base revision; see docs/approved-rules.md.\n")
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
