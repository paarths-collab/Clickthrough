#!/usr/bin/env python3
"""Check the registry against its stated intent: gaps, questions and conflicts.

Usage:
    python3 ct-intent.py [--file .clickthrough/flows.yaml] [--record]

Reads `.clickthrough/flows.yaml` (never writes it) and the case cards its
surfaces and goals name, and reports as JSON on stdout, with a short summary
on stderr:

    intent     intent sources listed but missing, unreadable or empty; changed
               since their hashes were last recorded, or never recorded
    gaps       promised surfaces (`source: intent`) in no flow; goals with no
               flow; flows whose goal or surfaces do not exist
    questions  surfaces only found in code (`source: code`): built but in no
               stated requirement. For a person to answer; not failures
    conflicts  duplicate ids; two case cards or flows expecting different
               things under the same surface and condition; an excluded
               surface that an intent source still names by id or name
    unchecked  case cards that could not be read, so were not compared

Every check is mechanical: no model is called and requirement prose is not
read for meaning. "No mechanical conflicts found" never means the
requirements agree with the product.

Intent-source hashes live in `.clickthrough/intent-sources.json`. `--record`
writes the current hashes there, after a person or agent has reconciled the
registry with the current intent.

Exit codes: 0 nothing to report (questions alone do not count), 1 invalid
input, 3 gaps, conflicts, intent-source problems or unchecked cards found.
Needs PyYAML.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import atomic_json  # noqa: E402

try:
    import yaml
except ImportError:
    sys.exit("ct-intent needs PyYAML: pip install pyyaml")

SIDECAR = ".clickthrough/intent-sources.json"
LISTS = ("personas", "areas", "surfaces", "goals", "flows")
LIMITS = [
    "Mechanical checks only: ids, references, file hashes and exact text after "
    "whitespace and case normalisation. Requirement prose is not read for meaning.",
    "Case expectations are compared only when cases share a card id and a `when` "
    "condition; flows only when they share a surface, persona, start, "
    "preconditions and the same `do` steps up to the differing `see`.",
    "Intent sources that are not project files (URLs, \"described by ...\") "
    "cannot be read or hashed; they are listed and counted as not checkable. A source "
    "is a project file when its hash was recorded, when it exists, or when it looks "
    "like a path (a / or . and no spaces); a recorded one that disappears is missing.",
]


class Invalid(Exception):
    pass


def norm(value):
    """Compare text ignoring case, runs of whitespace and trailing punctuation."""
    if isinstance(value, dict):
        return json.dumps({str(k): norm(v) for k, v in value.items()}, sort_keys=True)
    return re.sub(r"\s+", " ", str(value)).strip().rstrip(".!;:,").lower()


def load_registry(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise Invalid(f"cannot read {path}: {exc}")
    if not isinstance(data, dict):
        raise Invalid("registry must be a YAML object")
    product = data.get("product") or {}
    if not isinstance(product, dict):
        raise Invalid("product must be an object")
    sources = product.get("intent_sources") or []
    if not isinstance(sources, list) or any(not isinstance(s, str) for s in sources):
        raise Invalid("product.intent_sources must be a list of strings")
    for key in LISTS:
        values = data.get(key) or []
        if not isinstance(values, list) or any(not isinstance(v, dict) for v in values):
            raise Invalid(f"{key} must be a list of objects")
        for value in values:
            if not isinstance(value.get("id"), str) or not value["id"]:
                raise Invalid(f"{key}: each id must be a nonempty string")
            for field in ("goal", "source", "excluded", "cases", "name", "title"):
                if value.get(field) is not None and not isinstance(value[field], str):
                    raise Invalid(f"{key} {value['id']}: {field} must be a string")
            if "surfaces" in value and (not isinstance(value["surfaces"], list)
                                        or any(not isinstance(x, str) for x in value["surfaces"])):
                raise Invalid(f"{key} {value['id']}: surfaces must be a list of strings")
            if "steps" in value and value["steps"] is not None and not isinstance(value["steps"], list):
                raise Invalid(f"{key} {value['id']}: steps must be a list")
    return data


def load_record(root):
    path = root / SIDECAR
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Invalid(f"cannot read {SIDECAR}: {exc}")
    sources = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(sources, dict) or any(not isinstance(v, dict) or not isinstance(v.get("sha256"), str)
                                            for v in sources.values()):
        raise Invalid(f"{SIDECAR} must be an object with `sources` mapping each path to {{sha256}}")
    return sources


def is_file_ref(root, source, record):
    """The project path a source names, or None for prose or a URL.

    A source with a recorded hash is always a file, so deleting it reads as
    missing, never as not checkable. So is one that exists, spaces or not."""
    path = source.split("#", 1)[0]
    if not path or "://" in path:
        return None
    try:
        exists = (root / path).exists()
    except (OSError, ValueError):
        exists = False
    if path in record or exists:
        return path
    if re.search(r"\s", path):
        return None
    if "/" in path or "." in path:
        return path
    return None


def read_source(root, path):
    """(status, bytes or None, detail)."""
    if os.path.isabs(path):
        return "unreadable", None, "absolute path; use a project-relative path"
    full = (root / path).resolve()
    if full != root.resolve() and root.resolve() not in full.parents:
        return "unreadable", None, "outside the project"
    if not full.exists():
        return "missing", None, "listed but no such file"
    if not full.is_file():
        return "unreadable", None, "not a regular file"
    try:
        content = full.read_bytes()
    except OSError as exc:
        return "unreadable", None, str(exc)
    if not content.strip():
        return "empty", content, "file is empty"
    return "ok", content, ""


def check_intent(root, sources, record):
    entries, texts = [], {}
    for source in sources:
        path = is_file_ref(root, source, record)
        if path is None:
            entries.append({"source": source, "status": "not_checkable",
                            "detail": "not a project file; cannot be read or hashed"})
            continue
        status, content, detail = read_source(root, path)
        entry = {"source": source, "path": path, "status": status}
        if content is not None and status == "ok":
            sha = hashlib.sha256(content).hexdigest()
            entry["sha256"] = sha
            texts[source] = content.decode("utf-8", errors="replace")
            previous = (record.get(path) or {}).get("sha256")
            if previous is None:
                entry["status"], detail = "unrecorded", "hash never recorded; reconcile the registry, then run with --record"
            elif previous != sha:
                entry["status"] = "changed"
                entry["recorded_sha256"] = previous
                detail = f"changed since recorded on {record[path].get('recorded_on', 'an unknown date')}; re-read it and update the registry"
        if detail:
            entry["detail"] = detail
        entries.append(entry)
    return entries, texts


def finding(kind, ids, message):
    return {"kind": kind, "ids": ids, "message": message}


def duplicate_ids(data, cards):
    found = []
    for key in LISTS:
        counts = defaultdict(int)
        for value in data.get(key) or []:
            counts[value["id"]] += 1
        for ident, count in sorted(counts.items()):
            if count > 1:
                found.append(finding("duplicate_id", [ident], f"id {ident} appears {count} times in `{key}`"))
    where = defaultdict(list)
    for path, card in cards:
        for case in card.get("cases"):
            if isinstance(case, dict) and isinstance(case.get("id"), str):
                where[case["id"]].append(path)
    for ident, paths in sorted(where.items()):
        if len(paths) > 1:
            found.append(finding("duplicate_id", [ident], f"case id {ident} appears {len(paths)} times: {', '.join(paths)}"))
    owners = defaultdict(list)
    for path, card in cards:
        if isinstance(card.get("id"), str):
            owners[card["id"]].append(path)
    for ident, paths in sorted(owners.items()):
        if len(paths) > 1:
            found.append(finding("duplicate_id", [ident], f"case card id {ident} is used by {', '.join(paths)}"))
    return found


def load_cards(root, data):
    cards, unchecked, seen = [], [], set()
    for key in ("surfaces", "goals"):
        for entity in data.get(key) or []:
            path = entity.get("cases")
            # Read whatever file name the card has, as the readiness gate does.
            if not path or path in seen:
                continue
            seen.add(path)
            status, content, detail = read_source(root, path)
            card = None
            if status == "ok":
                try:
                    card = yaml.safe_load(content.decode("utf-8"))
                except (UnicodeDecodeError, yaml.YAMLError) as exc:
                    detail = f"not valid YAML: {str(exc).splitlines()[0]}"
            if isinstance(card, dict) and isinstance(card.get("cases"), list):
                cards.append((path, card))
            else:
                unchecked.append(finding("case_card", [entity["id"]],
                                         f"{path} (named by {entity['id']}) not compared: "
                                         f"{detail or 'not a card with a `cases` list'}"))
    return cards, unchecked


def case_conflicts(cards):
    groups = defaultdict(list)
    for path, card in cards:
        owner = card.get("id") if isinstance(card.get("id"), str) else path
        for case in card["cases"]:
            if not isinstance(case, dict) or case.get("when") in (None, "", {}) or not case.get("expectation"):
                continue
            groups[(owner, norm(case["when"]))].append((case.get("id"), path, case["expectation"]))
    found = []
    for (owner, _), cases in sorted(groups.items()):
        if len({norm(c[2]) for c in cases}) > 1:
            found.append(finding("case_expectation", [str(c[0]) for c in cases],
                                 f"{owner}: cases with the same `when` expect different things: "
                                 + "; ".join(f"{c[0]} ({c[1]}): \"{c[2]}\"" for c in cases)))
    return found


def flow_conflicts(flows):
    def steps(flow):
        out = []
        for step in flow.get("steps") or []:
            if not isinstance(step, dict) or not step.get("do") or not step.get("see"):
                break
            out.append((norm(step["do"]), norm(step["see"]), str(step["see"])))
        return out

    found, reported = [], set()
    for i, a in enumerate(flows):
        for b in flows[i + 1:]:
            shared = sorted(set(a.get("surfaces") or []) & set(b.get("surfaces") or []))
            if not shared or any(norm(a.get(k) or "") != norm(b.get(k) or "") for k in ("persona", "start", "preconditions")):
                continue
            for n, (sa, sb) in enumerate(zip(steps(a), steps(b)), 1):
                if sa[0] != sb[0]:
                    break
                if sa[1] != sb[1]:
                    pair = (a["id"], b["id"])
                    if pair not in reported:
                        reported.add(pair)
                        found.append(finding("flow_expectation", list(pair),
                                             f"{a['id']} and {b['id']} share surface(s) {', '.join(shared)}, persona, "
                                             f"start and preconditions, and do the same first {n} step(s), but expect "
                                             f"different results at step {n}: \"{sa[2]}\" vs \"{sb[2]}\""))
                    break
    return found


def excluded_named(surfaces, texts):
    found = []
    for s in surfaces:
        if not s.get("excluded"):
            continue
        terms = [("id", s["id"])] + ([("name", s["name"])] if (s.get("name") or "").strip() else [])
        for source, text in texts.items():
            for label, term in terms:
                pattern = r"(?<!\w)" + re.escape(term.strip()) + r"(?!\w)"
                if re.search(pattern, text, re.I if label == "name" else 0):
                    found.append(finding("excluded_but_named", [s["id"]],
                                         f"{s['id']} is excluded ({s['excluded']}) but {source} names it by {label} "
                                         f"(\"{term.strip()}\")"))
                    break
    return found


def check(root, data, record):
    surfaces, goals, flows = (data.get(k) or [] for k in ("surfaces", "goals", "flows"))
    sources = (data.get("product") or {}).get("intent_sources") or []
    intent, texts = check_intent(root, sources, record)
    cards, unchecked = load_cards(root, data)

    surface_ids, goal_ids = {s["id"] for s in surfaces}, {g["id"] for g in goals}
    in_flow = {sid for f in flows for sid in f.get("surfaces") or []}
    goals_with_flow = {f.get("goal") for f in flows}
    gaps = []
    for s in surfaces:
        if s.get("source") == "intent" and s["id"] not in in_flow:
            why = f" (excluded: {s['excluded']})" if s.get("excluded") else ""
            gaps.append(finding("promised_untested", [s["id"]],
                                f"{s['id']} ({s.get('name') or 'unnamed'}) is promised in the intent and no flow covers it{why}"))
    for g in goals:
        if g["id"] not in goals_with_flow:
            gaps.append(finding("goal_without_flow", [g["id"]], f"goal {g['id']} ({g.get('title') or 'untitled'}) has no flow"))
    for f in flows:
        if f.get("goal") not in goal_ids:
            gaps.append(finding("flow_unknown_goal", [f["id"]], f"flow {f['id']}: goal `{f.get('goal')}` does not exist"))
        for sid in f.get("surfaces") or []:
            if sid not in surface_ids:
                gaps.append(finding("flow_unknown_surface", [f["id"], sid], f"flow {f['id']}: surface {sid} does not exist"))

    questions = [finding("built_not_promised", [s["id"]],
                         f"{s['id']} ({s.get('name') or 'unnamed'}) exists in the code but no stated requirement "
                         "mentions it. Is it intended, unfinished or leftover?")
                 for s in surfaces if s.get("source") == "code" and not s.get("excluded")]

    conflicts = duplicate_ids(data, cards) + case_conflicts(cards) + flow_conflicts(flows) + excluded_named(surfaces, texts)
    problems = [e for e in intent if e["status"] in ("missing", "unreadable", "empty", "changed", "unrecorded")]
    if not sources:
        problems.append({"source": None, "status": "none_listed",
                         "detail": "product.intent_sources is empty: there is no stated intent to check against"})
        intent.append(problems[-1])
    return {
        "intent_sources": intent,
        "gaps": gaps,
        "questions": questions,
        "conflicts": conflicts,
        "unchecked": unchecked,
        "summary": {
            "intent_problems": len(problems), "gaps": len(gaps), "questions": len(questions),
            "not_checkable": sum(e["status"] == "not_checkable" for e in intent),
            "intent_checked": bool(sources) and any(e["status"] != "not_checkable" for e in intent),
            "conflicts": len(conflicts), "unchecked": len(unchecked),
            "conflict_result": ("mechanical conflicts found" if conflicts else "no mechanical conflicts found"),
        },
        "limits": LIMITS,
    }


def main():
    parser = argparse.ArgumentParser(description="Report gaps, questions and mechanical conflicts between "
                                                 "the registry and its intent sources. Never edits flows.yaml.")
    parser.add_argument("--file", default=".clickthrough/flows.yaml")
    parser.add_argument("--record", action="store_true",
                        help=f"record current intent-source hashes in {SIDECAR} (after reconciling the registry)")
    args = parser.parse_args()
    root = Path(os.path.dirname(os.path.dirname(os.path.abspath(args.file))))
    try:
        data = load_registry(args.file)
        record = load_record(root)
    except Invalid as exc:
        print(json.dumps({"error": str(exc)}))
        print(f"ct-intent: invalid input: {exc}", file=sys.stderr)
        return 1

    recorded = []
    if args.record:
        entries, _ = check_intent(root, (data.get("product") or {}).get("intent_sources") or [], record)
        for entry in entries:
            if "sha256" in entry:
                recorded.append({"path": entry["path"], "sha256": entry["sha256"],
                                 "previous_sha256": (record.get(entry["path"]) or {}).get("sha256")})
                record[entry["path"]] = {"sha256": entry["sha256"], "recorded_on": date.today().isoformat()}
        atomic_json(root / SIDECAR, {"version": 1, "sources": record})

    report = check(root, data, record)
    if args.record:
        report["recorded"] = recorded
    print(json.dumps(report, indent=2))

    s = report["summary"]
    lines = [f"ct-intent: {s['intent_problems']} intent-source problem(s), {s['gaps']} gap(s), "
             f"{s['conflicts']} conflict(s), {s['questions']} question(s) for a person, {s['unchecked']} unchecked card(s), "
             f"{s['not_checkable']} intent source(s) not checkable."]
    if s["not_checkable"] and not s["intent_checked"]:
        lines.append(f"  NOTHING CHECKED AGAINST STATED INTENT: none of the {s['not_checkable']} intent source(s) is a "
                     "project file that can be read or hashed, so the counts above say nothing about it.")
    for entry in report["intent_sources"]:
        if entry["status"] != "ok":
            lines.append(f"  intent {entry['status']}: {entry['source']} - {entry.get('detail', '')}")
    for key in ("gaps", "conflicts", "unchecked", "questions"):
        lines += [f"  {key[:-1] if key != 'unchecked' else 'unchecked'}: {f['message']}" for f in report[key]]
    if args.record:
        lines.append(f"  recorded {len(recorded)} intent-source hash(es) in {SIDECAR}")
    lines.append(f"  {s['conflict_result']}. Requirement prose was not read for meaning; "
                 "this does not show the requirements and the product agree.")
    print("\n".join(lines), file=sys.stderr)
    found = s["intent_problems"] or s["gaps"] or s["conflicts"] or s["unchecked"]
    return 3 if found else 0


if __name__ == "__main__":
    sys.exit(main())
