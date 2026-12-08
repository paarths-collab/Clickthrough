#!/usr/bin/env python3
"""Record that a named person approved case expectations or the test plan.

Usage:
    python3 ct-approve.py cases --by "<who approved>" CASE_ID [CASE_ID ...]
    python3 ct-approve.py cases --by "<who approved>" --all
    python3 ct-approve.py plan --by "<who approved>"

Run it only after the person named in --by approved the expectations as
printed. It writes `approved_by` and `approved_on` into each case card and
pins a hash of the expectation in .clickthrough/approvals.yaml, which
ct-check.py compares on every run. A case whose `source` is missing or
`assumption` is refused: record where the expectation comes from first.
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

Exit 1 if any case was refused (the others are still recorded), or if the
registry, approvals file or a case card cannot be read (nothing is recorded).
See docs/approved-rules.md.
"""
import argparse
import datetime
import importlib.util
import os
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location("ct_check", str(Path(__file__).with_name("ct-check.py")))
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)
yaml = check.yaml


def write_yaml(path, data, header=""):
    Path(path).write_text(header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")


def approve_cases(root, registry, approvals, cards, ids, everything, by, on):
    pins = approvals.get("cases") or {}
    wanted, refused, changed = set(ids), [], set()
    audit_dir = (Path(root) / ".clickthrough").resolve()
    for path, card in cards:
        inside = (Path(root) / path).resolve().is_relative_to(audit_dir)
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
            case["approved_by"], case["approved_on"] = by, on
            pins[cid] = {"approved_by": by, "approved_on": on, "sha256": check.case_pin(case)}
            changed.add(path)
            note = " (re-approved: changed since the last approval)" if pin is not None and not current else ""
            print(f"approved {cid}{note}: {case['expectation']!r} [source: {source}]")
        if path in changed:
            write_yaml(os.path.join(root, path), card)
    for cid in sorted(wanted):
        if cid in pins:
            del pins[cid]
            print(f"removed approval for {cid}: it is in no case card")
        else:
            refused.append(cid)
            print(f"REFUSED {cid}: no such case in the registry's case cards")
    approvals["cases"] = pins
    return refused


def approve_plan(root, registry, approvals, by, on):
    scope = check.plan_scope(registry, check.read_coverage_checks(root))
    approvals["plan"] = {"approved_by": by, "approved_on": on, "sha256": check.fingerprint(scope), "scope": scope}
    print(f"plan approved by {by} on {on}: {len(scope['flows'])} flows, {len(scope['checks'])} coverage checks")
    for key in ("flows", "checks", "not_applicable", "excluded"):
        print(f"  {key}: " + ("none" if not scope[key] else ""))
        for entry in scope[key]:
            print(f"    {entry}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=["cases", "plan"])
    parser.add_argument("ids", nargs="*", help="case ids to approve")
    parser.add_argument("--by", required=True, help="who approved, e.g. 'product owner, in chat'")
    parser.add_argument("--on", default=datetime.date.today().isoformat(), help="approval date, YYYY-MM-DD")
    parser.add_argument("--all", action="store_true", help="every case not yet approved or changed since approval")
    parser.add_argument("--file", default=".clickthrough/flows.yaml")
    args = parser.parse_args()
    by = args.by.strip()
    if not by:
        parser.error("--by must name who approved")
    try:
        datetime.date.fromisoformat(args.on)
    except ValueError:
        parser.error("--on must be a date, YYYY-MM-DD")
    if args.what == "plan" and (args.ids or args.all):
        parser.error("plan takes no case ids")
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
    try:
        approvals = check.load_approvals(root)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"ERROR {check.APPROVALS} cannot be read: {exc}. Restore it from version control; "
              "nothing was approved", file=sys.stderr)
        return 1
    approvals.setdefault("version", 1)
    refused = []
    if args.what == "plan":
        approve_plan(root, registry, approvals, by, args.on)
    else:
        cards, problems = check.load_cards(root, registry)
        for path, _, reason in problems:
            print(f"ERROR case card {path} cannot be read: {reason}", file=sys.stderr)
        if problems:
            print("nothing was approved: fix the case cards first", file=sys.stderr)
            return 1
        refused = approve_cases(root, registry, approvals, cards, args.ids, args.all, by, args.on)
    write_yaml(os.path.join(root, check.APPROVALS), approvals,
               "# Human approvals, written by ct-approve.py. Protect this file with ct-guard.py\n"
               "# against a trusted base revision; see docs/approved-rules.md.\n")
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
