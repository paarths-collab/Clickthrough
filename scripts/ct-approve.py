#!/usr/bin/env python3
"""Record that a named person approved case expectations or the test plan.

Usage:
    python3 ct-approve.py cases --by "<who approved>" CASE_ID [CASE_ID ...]
    python3 ct-approve.py cases --by "<who approved>" --all
    python3 ct-approve.py plan --by "<who approved>"
    python3 ct-approve.py inventory --by "<who reviewed>" --notes "<what was reconciled>"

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

`inventory` records the reconciliation of .clickthrough/inventory.json as
`inventory_review` in flows.yaml: reviewer, date, notes, and the inventory's
`items_sha256` and `items_count` (plus its `product_sha256`). It prints the
entries per kind; run it only after the reviewer went through that list, the
scan limits and the runtime and docs. The review stays current while the
entries stay the same, and goes stale when one is added, removed or renamed.
The inventory must be current (regenerate it first); only the
`inventory_review` value in flows.yaml changes.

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
from ct_core import UnsafeEdit, _inline, _node_end, identity  # noqa: E402  (ct-check already put scripts/ on sys.path)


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


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=["cases", "plan", "inventory"])
    parser.add_argument("ids", nargs="*", help="case ids to approve")
    parser.add_argument("--by", required=True, help="who approved, e.g. 'product owner, in chat'")
    parser.add_argument("--on", default=datetime.date.today().isoformat(), help="approval date, YYYY-MM-DD")
    parser.add_argument("--all", action="store_true", help="every case not yet approved or changed since approval")
    parser.add_argument("--notes", help="inventory: what the reviewer reconciled (scan limits, runtime, docs)")
    parser.add_argument("--file", default=".clickthrough/flows.yaml")
    args = parser.parse_args()
    by = args.by.strip()
    if not by:
        parser.error("--by must name who approved")
    try:
        datetime.date.fromisoformat(args.on)
    except ValueError:
        parser.error("--on must be a date, YYYY-MM-DD")
    if args.what in ("plan", "inventory") and (args.ids or args.all):
        parser.error(f"{args.what} takes no case ids")
    if args.what == "inventory" and not (args.notes or "").strip():
        parser.error("inventory needs --notes: what the reviewer reconciled")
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
    approvals.setdefault("version", 1)
    refused, writes = [], {}
    if args.what == "plan":
        approve_plan(root, registry, approvals, by, args.on)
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
