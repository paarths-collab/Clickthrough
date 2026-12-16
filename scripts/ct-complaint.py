#!/usr/bin/env python3
"""Start complaint records, and check each one's outcome against the run receipts and the registry.

    ct-complaint.py new   [--id C004]
    ct-complaint.py check [C001 ...] [--json]

`new` copies the complaint template to `.clickthrough/complaints/<id>.yaml` with
the next free id and today's date as `received`. It refuses to overwrite a
file, and refuses when `.clickthrough/complaints/` is not Git-ignored
(complaints hold customer reports). Outside a Git repository it writes the
file and warns that it could not confirm the folder is ignored.

`check` reads every complaint (or the ids given) and writes nothing. For each:

- shape: version 1, the id matches the file name, `received` is a past date,
  the outcome and each attempt use the template's values;
- possible personal data: email addresses, phone numbers, secrets and URLs
  with token-like parameters, reported by field path and pattern name, never
  the value (best effort: names and addresses in prose are not found);
- outcome support: `reproduced` needs a reproducing attempt, `final.run_id`,
  `final.evidence` inside that run (or `.clickthrough/proof/`) and `links.flow`.
  It is then `reproduced_executed` when `ct-history.py` lists a valid executed
  failing receipt for that flow in that run, `reproduced_agent_reported` when
  only an agent-reported one exists, and `reproduced_without_receipt` (a
  problem) when none does. A receipt recorded before the complaint arrived,
  evidence that is not an artifact of the matching receipt, and no executed
  failing receipt for the flow since the complaint arrived are problems too.
  `not_reproduced` needs an attempt with steps; `cannot_tell` needs a reason;
  an empty outcome is open, not a problem;
- links: the flow exists in flows.yaml, the bug exists in bugs.yaml, names the
  flow, and (for `reproduced`) has `how_known: ran`. A fixed bug's fix verdict
  from `ct-history.py bugs` is shown as information.

A `reproduced_*` line means a failing receipt exists for the linked flow in that
run; whether it is the user's failure is the reproducer's claim. The only
child process is `ct-history.py` (next to this file), run read-only. Nothing
here touches the network, runs a flow, or feeds the readiness gate: complaints
are Git-ignored, so the linked bug in bugs.yaml is what reaches the gate. No
complaint text is printed; output carries ids, states and field paths, and a
flow, run, bug or evidence value that looks like personal data or a secret is
shown as `<redacted: field path>`. Receipt days are compared with `received`
by local calendar day.

Exit codes: 0 nothing to report (open complaints are not problems), 1 invalid
input or a refused `new`, 3 problems found. Needs PyYAML.
"""
import argparse
import json
import os
import posixpath
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import secret_found, local_file  # noqa: E402

try:
    import yaml
except ImportError:
    sys.exit("ct-complaint needs PyYAML: pip install pyyaml")

FOLDER = ".clickthrough/complaints"
CID = re.compile(r"C\d{3,}")
BLOCKS = ("attempts", "final", "links")
OUTCOMES = ("", "reproduced", "not_reproduced", "cannot_tell")
ATTEMPT_OUTCOMES = ("reproduced", "not_reproduced", "error")
INTERMITTENT = re.compile(r"\b(sometimes|intermittent(?:ly)?|occasionally|randomly|once)\b", re.I)
CLAIM = ("a failing receipt exists for the linked flow in that run; whether it is the user's failure is the "
         "reproducer's claim")
LIMITS = [
    "A reproduced_executed line means a valid failing receipt exists for the linked flow in the named run. "
    "Whether that failure is the one the user hit is the reproducer's claim.",
    "Personal-data checks are pattern-based (email, phone, secrets, token URLs) and miss names and addresses "
    "in prose.",
    "Complaints are Git-ignored and never part of the readiness gate. The linked bug in bugs.yaml is.",
]
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<![\w/.:-])(?:\+\d{1,3}[\s.-]?)?\(?\d{2,4}\)?[\s.-]\d{3,4}[\s.-]\d{3,4}(?![\w/:-])"
                   r"|(?<![\w/.:-])\+\d[\d\s().-]{7,}\d(?![\w/:-])")
TOKEN_URL = re.compile(r"[?&](?:access_token|token|api_key|apikey|key|sig|signature|auth|password|secret|code)=[^&\s]{6,}",
                       re.I)


class Invalid(Exception):
    pass


def privacy_pattern(text):
    """The name of the first personal-data or secret pattern in `text`, or None. Never the matched text."""
    if EMAIL.search(text):
        return "email address"
    if PHONE.search(text):
        return "phone number"
    if TOKEN_URL.search(text):  # before secret_found, which also knows token-like URL parameters
        return "URL with a token-like parameter"
    if secret_found(text):
        return "secret or token"
    return None


def shown(value, field):
    """`value` for output, or `<redacted: field>` when it looks like personal data or a secret."""
    return f"<redacted: {field}>" if isinstance(value, str) and privacy_pattern(value) else value


def problem(kind, message, field=None):
    out = {"kind": kind, "message": message}
    if field:
        out["field"] = field
    return out


def as_list(value):
    return value if isinstance(value, list) else []


def text(value):
    return value.strip() if isinstance(value, str) else ""


def parse_day(value):
    try:
        return date.fromisoformat(value) if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else None
    except ValueError:
        return None


def receipt_day(value):
    try:
        return datetime.fromisoformat(value).astimezone().date()
    except (TypeError, ValueError):
        return None


# ---- reading ------------------------------------------------------------------

def complaint_paths(root):
    folder = root / FOLDER
    if folder.is_symlink():
        raise Invalid(f"{FOLDER} is a symlink")
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.glob("*.yaml") if p.is_file() and not p.is_symlink())


def load_yaml(path, what):
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise Invalid(f"cannot read {what}: {str(exc).splitlines()[0]}")


def type_name(value):
    """A YAML-facing name for a value's type, for shape messages (never the value itself)."""
    if isinstance(value, bool):
        return "a true/false value"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "text"
    if isinstance(value, list):
        return "a list"
    if isinstance(value, dict):
        return "an object"
    return f"a {type(value).__name__}"


def load_complaint(path):
    doc = load_yaml(path, path.name)
    if not isinstance(doc, dict):
        raise Invalid(f"{path.name} is not a YAML object")
    # The first template indented these under `complaint:`; a record made from it is read the same way.
    complaint = doc.get("complaint")
    if isinstance(complaint, dict):
        for key in BLOCKS:
            if key in complaint and key not in doc:
                doc[key] = complaint.pop(key)
    return doc


def load_registry(root):
    """{flow id: flow} from flows.yaml, or None when the file does not exist."""
    path = root / ".clickthrough/flows.yaml"
    if not path.is_file():
        return None
    data = load_yaml(path, "flows.yaml")
    flows = data.get("flows") if isinstance(data, dict) else None
    if not isinstance(flows, list) or any(not isinstance(f, dict) for f in flows):
        raise Invalid("flows.yaml must be an object containing a flows list")
    return {f["id"]: f for f in flows if isinstance(f.get("id"), str)}


def load_bugs(root):
    """{bug id: bug} from bugs.yaml, or None when the file does not exist."""
    path = root / ".clickthrough/bugs.yaml"
    if not path.is_file():
        return None
    data = load_yaml(path, "bugs.yaml")
    bugs = data.get("bugs") if isinstance(data, dict) else None
    if bugs is None and isinstance(data, dict):
        bugs = []
    if not isinstance(bugs, list) or any(not isinstance(b, dict) for b in bugs):
        raise Invalid("bugs.yaml must be an object containing a bugs list")
    return {b["id"]: b for b in bugs if isinstance(b.get("id"), str)}


def run_history(root, *args):
    """(parsed JSON, None) from ct-history.py next to this file, or (None, reason). Read-only subcommands only."""
    script = Path(__file__).resolve().parent / "ct-history.py"
    if not script.is_file():
        return None, f"ct-history.py not found next to {Path(__file__).name}"
    try:
        out = subprocess.run([sys.executable, "-B", str(script), "--project", str(root), *args, "--json"],
                             capture_output=True, text=True, timeout=300,
                             env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"ct-history.py could not run: {exc}"
    if out.returncode != 0:
        lines = out.stderr.strip().splitlines()
        return None, f"ct-history.py {args[0]} exited {out.returncode}" + (f": {lines[-1]}" if lines else "")
    try:
        return json.loads(out.stdout), None
    except ValueError:
        return None, f"ct-history.py {args[0]} printed output that is not JSON"


RECEIPT_KEYS = ("run_id", "attempt", "status", "evidence_source", "recorded_at", "source")


def history_receipts(root):
    """({flow id: [receipts]}, None) from one `ct-history.py flows --json`, or (None, reason)."""
    data, error = run_history(root, "flows")
    if error:
        return None, error
    flows = data.get("flows") if isinstance(data, dict) else None
    if not isinstance(flows, list):
        return None, "ct-history.py flows output has no flows list"
    out = {}
    for flow in flows:
        receipts = flow.get("receipts") if isinstance(flow, dict) else None
        if not isinstance(flow, dict) or not isinstance(flow.get("flow_id"), str) or not isinstance(receipts, list) \
                or any(not isinstance(r, dict) or any(k not in r for k in RECEIPT_KEYS) for r in receipts):
            return None, "ct-history.py flows output does not have the expected receipt fields"
        out[flow["flow_id"]] = receipts
    return out, None


def history_bugs(root):
    """({bug id: entry}, None) from `ct-history.py bugs --json`, or (None, reason)."""
    data, error = run_history(root, "bugs")
    if error:
        return None, error
    bugs = data.get("bugs") if isinstance(data, dict) else None
    if not isinstance(bugs, list):
        return None, "ct-history.py bugs output has no bugs list"
    return {b.get("id"): b for b in bugs if isinstance(b, dict)}, None


# ---- rules --------------------------------------------------------------------

def shape_problems(doc, stem):
    found = []
    if doc.get("version") != 1:
        found.append(problem("shape", "version must be 1", "version"))
    complaint = doc.get("complaint") if isinstance(doc.get("complaint"), dict) else {}
    cid = complaint.get("id")
    if not isinstance(cid, str) or not CID.fullmatch(cid):
        found.append(problem("shape", "complaint.id must look like C001", "complaint.id"))
    elif cid != stem:
        found.append(problem("shape", f"complaint.id {cid} does not match the file name {stem}.yaml", "complaint.id"))
    received = parse_day(complaint.get("received"))
    if received is None:
        found.append(problem("shape", "complaint.received must be a date, YYYY-MM-DD", "complaint.received"))
    elif received > date.today():
        found.append(problem("shape", "complaint.received is in the future", "complaint.received"))
    for key in BLOCKS:
        if key in complaint:  # left here by load_complaint only when the top level has it too
            found.append(problem("shape", f"complaint.{key} is ignored because `{key}` is also at the top level; "
                                 "keep one", f"complaint.{key}"))
    for key in ("final", "links"):
        if doc.get(key) is not None and not isinstance(doc[key], dict):
            found.append(problem("shape", f"{key} must be an object (a mapping of fields), not "
                                 f"{type_name(doc[key])}", key))
    final = doc.get("final") if isinstance(doc.get("final"), dict) else {}
    if final.get("outcome", "") not in OUTCOMES:
        found.append(problem("shape", "final.outcome must be empty, reproduced, not_reproduced or cannot_tell",
                             "final.outcome"))
    attempts = doc.get("attempts", [])
    if attempts is not None and not isinstance(attempts, list):
        found.append(problem("shape", "attempts must be a list of attempt objects, not "
                             f"{type_name(attempts)}", "attempts"))
    for n, attempt in enumerate(as_list(attempts)):
        where = f"attempts[{n}]"
        if not isinstance(attempt, dict):
            found.append(problem("shape", "each attempt must be an object", where))
            continue
        if not text(attempt.get("id")):
            found.append(problem("shape", "attempt has no id", where + ".id"))
        steps = attempt.get("steps")
        if not isinstance(steps, list) or not [s for s in steps if text(s)]:
            found.append(problem("shape", "attempt has no steps", where + ".steps"))
        if not text(attempt.get("saw")):
            found.append(problem("shape", "attempt has no `saw`", where + ".saw"))
        if attempt.get("outcome") not in ATTEMPT_OUTCOMES:
            found.append(problem("shape", "attempt outcome must be reproduced, not_reproduced or error",
                                 where + ".outcome"))
    return found


def privacy_findings(doc):
    """possible_personal_data findings: field path and pattern name, never the value."""
    found = []

    def walk(value, path):
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, f"{path}.{key}" if path else str(key))
        elif isinstance(value, list):
            for n, item in enumerate(value):
                walk(item, f"{path}[{n}]")
        elif isinstance(value, str):
            name = privacy_pattern(value)
            if name:
                found.append(problem("possible_personal_data", f"{path} looks like it contains "
                                     f"{'an' if name[0] in 'aeiou' else 'a'} {name}; replace it with a placeholder "
                                     "such as <customer>", path))
    walk(doc, "")
    return found


def clean_path(entry):
    """A project-relative path in one spelling: `./a//b/../c` becomes `a/c`, so equal files compare equal."""
    entry = posixpath.normpath(entry.strip())
    while entry.startswith("./"):
        entry = entry[2:]
    return entry


def evidence_in_scope(entry, run_id):
    return entry.startswith(f".clickthrough/runs/{run_id}/") or entry.startswith(".clickthrough/proof/")


def receipt_artifacts(root, receipt):
    """Artifact paths of a receipt still on disk, or None when it cannot be read."""
    rel = f".clickthrough/runs/{receipt['run_id']}/evidence/{receipt['attempt']}/result.json"
    try:
        data = json.loads(local_file(root, rel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return {clean_path(a.get("path")) for a in as_list(data.get("artifacts") if isinstance(data, dict) else None)
            if isinstance(a, dict) and isinstance(a.get("path"), str)}


def outcome_support(root, doc, receipts, history_error):
    """(support label, problems, notes) for the complaint's final outcome."""
    complaint = doc.get("complaint") if isinstance(doc.get("complaint"), dict) else {}
    final = doc.get("final") if isinstance(doc.get("final"), dict) else {}
    links = doc.get("links") if isinstance(doc.get("links"), dict) else {}
    attempts = [a for a in as_list(doc.get("attempts")) if isinstance(a, dict)]
    outcome = final.get("outcome", "")
    found, notes = [], []
    if outcome == "" or outcome is None:
        return "open", found, notes
    if outcome == "not_reproduced":
        tried = [a for a in attempts if a.get("outcome") == "not_reproduced"
                 and [s for s in as_list(a.get("steps")) if text(s)]]
        if not tried:
            found.append(problem("not_reproduced_without_attempts", "not_reproduced needs at least one attempt with "
                                 "outcome not_reproduced and its steps: list what was tried", "attempts"))
        words = [text(complaint.get("reported_text"))] + [text(x) for x in as_list(complaint.get("observed"))]
        if len(attempts) <= 1 and any(INTERMITTENT.search(w) for w in words):
            notes.append("the report reads as intermittent and one attempt is recorded: the ct-repro skill repeats "
                         "the attempt with ct-repeat.py before recording not_reproduced (a word match, not proof)")
        return "not_reproduced", found, notes
    if outcome == "cannot_tell":
        if not text(final.get("reason")):
            found.append(problem("cannot_tell_without_reason", "cannot_tell needs final.reason naming the missing item",
                                 "final.reason"))
        return "cannot_tell", found, notes
    if outcome != "reproduced":
        return "invalid_outcome", found, notes

    run_id, flow = text(final.get("run_id")), text(links.get("flow"))
    evidence = [clean_path(e) for e in as_list(final.get("evidence")) if isinstance(e, str) and e.strip()]
    run_s, flow_s = shown(run_id, "final.run_id"), shown(flow, "links.flow")
    if not any(a.get("outcome") == "reproduced" for a in attempts):
        found.append(problem("reproduced_without_attempt", "reproduced needs an attempt with outcome reproduced",
                             "attempts"))
    if not run_id:
        found.append(problem("reproduced_without_run", "reproduced needs final.run_id: No run, no `reproduced`",
                             "final.run_id"))
    if not evidence:
        found.append(problem("reproduced_without_evidence", "reproduced needs final.evidence from the run",
                             "final.evidence"))
    if not flow:
        found.append(problem("reproduced_without_flow", "reproduced needs links.flow, the flow whose test fails",
                             "links.flow"))
    for n, entry in enumerate(evidence):
        if run_id and not evidence_in_scope(entry, run_id):
            found.append(problem("evidence_outside_run", f"evidence {shown(entry, f'final.evidence[{n}]')} is not "
                                 f"under .clickthrough/runs/{run_s}/ or .clickthrough/proof/", f"final.evidence[{n}]"))
    if not run_id or not flow:
        return "reproduced_unsupported", found, notes
    if history_error:
        found.append(problem("receipts_not_checked", f"could not read receipts ({history_error}); support is "
                             "cannot_tell, never a pass", "final.run_id"))
        return "cannot_tell", found, notes

    received = parse_day(complaint.get("received"))
    pruned_run = not (root / ".clickthrough/runs" / run_id).exists()
    flow_receipts = receipts.get(flow, [])

    def in_time(r):
        day = receipt_day(r.get("recorded_at"))
        return received is None or (day is not None and day >= received)

    fails = [r for r in flow_receipts if r["run_id"] == run_id and r["status"] == "fail"]
    executed = [r for r in fails if r["evidence_source"] == "executed"]
    chosen = executed or fails
    if not chosen:
        label = "reproduced_without_receipt"
        found.append(problem("reproduced_without_receipt", f"no valid failing receipt for {flow_s} in run {run_s}: "
                             "No run, no `reproduced`", "final.run_id"))
    else:
        label = "reproduced_executed" if executed else "reproduced_agent_reported"
        notes.append(f"{label}: {CLAIM}")
        if not [r for r in chosen if in_time(r)]:
            found.append(problem("run_before_complaint", f"every failing receipt for {flow_s} in run {run_s} was "
                                 f"recorded before the complaint arrived ({received or '?'}, by local calendar day)",
                                 "final.run_id"))
        matching = [r for r in chosen if in_time(r)] or chosen
        if pruned_run:
            notes.append("evidence files pruned (the run folder is gone); the ledger keeps the receipt fact "
                         "(evidence was not compared with the receipt's artifacts)")
        else:
            read = [receipt_artifacts(root, r) for r in matching]
            artifacts = set().union(*[a for a in read if a is not None])
            if all(a is None for a in read):
                found.append(problem("receipt_file_missing", f"run {run_s} still exists but no matching receipt's "
                                     "result.json can be read, so the evidence was not compared with the receipt",
                                     "final.evidence"))
            elif not any(e in artifacts for e in evidence):
                found.append(problem("evidence_not_from_receipt", "no final.evidence entry is a hashed artifact of the "
                                     f"failing receipt for {flow_s} in run {run_s}", "final.evidence"))
        if not any(r["status"] == "fail" and r["evidence_source"] == "executed" and in_time(r) for r in flow_receipts):
            found.append(problem("no_executed_failure", f"no valid executed failing receipt for {flow_s} since the "
                                 "complaint arrived: reproduced by walking the product, but no kept test has failed "
                                 "yet (run it through ct.py run)", "links.flow"))
    for n, entry in enumerate(evidence):
        if not evidence_in_scope(entry, run_id):
            continue
        if pruned_run and entry.startswith(f".clickthrough/runs/{run_id}/") and chosen:
            continue
        try:
            local_file(root, entry)
        except ValueError:
            found.append(problem("evidence_missing", f"evidence {shown(entry, f'final.evidence[{n}]')} is missing or "
                                 "empty", f"final.evidence[{n}]"))
    return label, found, notes


def link_problems(doc, registry, bugs, bug_report, bug_error):
    """(problems, notes, bug info) for links.flow, links.bug and links.test_file."""
    links = doc.get("links") if isinstance(doc.get("links"), dict) else {}
    final = doc.get("final") if isinstance(doc.get("final"), dict) else {}
    flow, bug_id, test_file = text(links.get("flow")), text(links.get("bug")), text(links.get("test_file"))
    found, notes, info = [], [], None
    flow_s = shown(flow, "links.flow")
    if flow:
        if registry is None:
            found.append(problem("unknown_flow", f"{flow_s}: .clickthrough/flows.yaml does not exist", "links.flow"))
        elif flow not in registry:
            found.append(problem("unknown_flow", f"{flow_s} is not in .clickthrough/flows.yaml", "links.flow"))
    if bug_id:
        bug, bug_s = None, shown(bug_id, "links.bug")
        if bugs is None:
            found.append(problem("unknown_bug", f"{bug_s}: .clickthrough/bugs.yaml does not exist", "links.bug"))
        elif bug_id not in bugs:
            found.append(problem("unknown_bug", f"{bug_s} is not in .clickthrough/bugs.yaml", "links.bug"))
        else:
            bug = bugs[bug_id]
            if bug.get("status") == "duplicate":
                target = bug.get("duplicate_of")
                if isinstance(target, str) and target in bugs:
                    target_s = shown(target, "bugs.yaml duplicate_of")
                    notes.append(f"{bug_s} is a duplicate of {target_s}; checked {target_s}")
                    bug_id, bug, bug_s = target, bugs[target], target_s
                else:
                    notes.append(f"{bug_s} is a duplicate but duplicate_of names no bug in bugs.yaml")
        if bug is not None:
            if flow and flow not in as_list(bug.get("flows")):
                found.append(problem("bug_does_not_name_flow", f"{bug_s} does not list {flow_s} in its flows",
                                     "links.bug"))
            if final.get("outcome") == "reproduced" and bug.get("how_known") != "ran":
                found.append(problem("bug_not_marked_ran", f"{bug_s} has how_known {bug.get('how_known')!r}; a "
                                     "reproduced complaint's bug is known by running it (how_known: ran)", "links.bug"))
            info = {"id": bug_s, "status": bug.get("status")}
            if bug.get("status") == "fixed":
                entry = (bug_report or {}).get(bug_id)
                if entry:
                    info.update({k: entry.get(k) for k in ("verdict", "text", "gate_verdict")})
                else:
                    info["text"] = "fix verdict not available: " + (bug_error or "ct-history.py bugs did not assess it")
    if test_file and registry and flow in registry:
        registered = registry[flow].get("test_file")
        if registered != test_file:
            notes.append(f"links.test_file differs from {flow_s}'s test_file in flows.yaml ({registered or 'none'}); "
                         "flows.yaml is what the gate reads")
    return found, notes, info


# ---- commands -----------------------------------------------------------------

def git(root, *args):
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=30).returncode
    except (OSError, subprocess.SubprocessError):
        return None


def cmd_new(root, args):
    folder = root / FOLDER
    if folder.is_symlink():
        raise Invalid(f"{FOLDER} is a symlink")
    existing = [int(p.stem[1:]) for p in complaint_paths(root) if CID.fullmatch(p.stem)]
    cid = args.id or "C%03d" % (max(existing, default=0) + 1)
    if not CID.fullmatch(cid):
        raise Invalid("--id must look like C001")
    target = folder / f"{cid}.yaml"
    rel = f"{FOLDER}/{cid}.yaml"
    warning = None
    if git(root, "rev-parse", "--is-inside-work-tree") != 0:
        warning = (f"not inside a Git repository (or Git is missing): could not confirm {FOLDER}/ is ignored. "
                   "Complaints hold customer reports; keep them out of version control.")
    elif git(root, "check-ignore", "-q", rel) != 0:
        raise Invalid(f"{FOLDER}/ is not Git-ignored, so a complaint could be committed. Add the line "
                      f"`{FOLDER}/` to .gitignore (install.sh does), then run this again")
    template = None
    for candidate in (root / ".clickthrough/templates/complaint.yaml",
                      Path(__file__).resolve().parent.parent / "templates" / "complaint.yaml"):
        if candidate.is_file():
            template = candidate.read_text(encoding="utf-8")
            break
    if template is None:
        raise Invalid("complaint template not found at .clickthrough/templates/complaint.yaml")
    body, n_id = re.subn(r'^(  id: )""', r'\1"%s"' % cid, template, count=1, flags=re.M)
    body, n_day = re.subn(r'^(  received: )""', r'\1"%s"' % date.today().isoformat(), body, count=1, flags=re.M)
    if not (n_id and n_day):
        raise Invalid("the complaint template has no empty `id` and `received` fields to fill")
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with open(target, "x", encoding="utf-8") as stream:
            stream.write(body)
    except FileExistsError:
        raise Invalid(f"{rel} already exists; not overwritten")
    lines = [f"wrote {rel} (id {cid}, received {date.today().isoformat()})",
             "Fill it in with the ct-repro skill, then run `ct-complaint.py check " + cid + "`."]
    return {"created": rel, "id": cid, "warning": warning}, lines, warning


def cmd_check(root, args):
    paths = complaint_paths(root)
    if args.ids:
        by_id = {p.stem: p for p in paths}
        unknown = [i for i in args.ids if i not in by_id]
        if unknown:
            raise Invalid(f"no complaint {', '.join(unknown)} in {FOLDER}/")
        paths = [by_id[i] for i in args.ids]
    docs = [(p, load_complaint(p)) for p in paths]
    registry, bugs = load_registry(root), load_bugs(root)

    def wants_receipts(doc):
        final = doc.get("final") if isinstance(doc.get("final"), dict) else {}
        return final.get("outcome") == "reproduced"

    receipts, history_error = ({}, None)
    if any(wants_receipts(d) for _, d in docs):
        receipts, history_error = history_receipts(root)
    bug_report, bug_error = None, None
    linked = [text((d.get("links") or {}).get("bug")) for _, d in docs if isinstance(d.get("links"), dict)]
    if bugs and any(b in bugs and bugs[b].get("status") in ("fixed", "duplicate") for b in linked if b):
        bug_report, bug_error = history_bugs(root)

    results = []
    for path, doc in docs:
        complaint = doc.get("complaint") if isinstance(doc.get("complaint"), dict) else {}
        final = doc.get("final") if isinstance(doc.get("final"), dict) else {}
        links = doc.get("links") if isinstance(doc.get("links"), dict) else {}
        found = shape_problems(doc, path.stem) + privacy_findings(doc)
        support, more, notes = outcome_support(root, doc, receipts or {}, history_error)
        found += more
        link_found, link_notes, bug_info = link_problems(doc, registry, bugs, bug_report, bug_error)
        found += link_found
        outcome = final.get("outcome", "") if final.get("outcome", "") in OUTCOMES else "invalid"
        results.append({"id": path.stem, "file": f"{FOLDER}/{path.name}",
                        "received": complaint.get("received") if parse_day(complaint.get("received")) else None,
                        "outcome": outcome or "open", "open": outcome in ("", "not_reproduced", "cannot_tell"),
                        "support": support, "flow": shown(text(links.get("flow")), "links.flow") or None,
                        "run_id": shown(text(final.get("run_id")), "final.run_id") or None, "bug": bug_info,
                        "problems": found, "notes": notes + link_notes})
    problems = sum(len(r["problems"]) for r in results)
    report = {"complaints": results,
              "summary": {"complaints": len(results), "open": sum(r["open"] for r in results),
                          "with_problems": sum(bool(r["problems"]) for r in results), "problems": problems},
              "limits": LIMITS}
    lines = []
    for r in results:
        bug = r["bug"]
        bug_text = ""
        if bug:
            bug_text = f"  bug={bug['id']} ({bug.get('status')}" + (f": {bug['text']}" if bug.get("text") else "") + ")"
        lines.append(f"{r['id']}  received={r['received'] or '?'}  outcome={r['outcome']}  support={r['support']}"
                     f"  flow={r['flow'] or '-'}  run={r['run_id'] or '-'}{bug_text}")
        for p in r["problems"]:
            lines.append(f"  problem {p['kind']}" + (f" [{p['field']}]" if p.get("field") else "") + f": {p['message']}")
        for note in r["notes"]:
            lines.append(f"  note: {note}")
    s = report["summary"]
    if not results:
        lines.append(f"no complaints in {FOLDER}/")
    lines.append(f"{s['complaints']} complaint(s): {s['open']} open, {s['with_problems']} with problems "
                 f"({s['problems']} problem(s)).")
    lines.append("A reproduced_* line means " + CLAIM + ". Personal-data checks are best effort. Not part of the "
                 "readiness gate.")
    return report, lines, 3 if problems else 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description="Start complaint records and check their outcomes against run "
                                                 "receipts, the registry and the bug register.")
    parser.add_argument("--project", default=".", help="project root containing .clickthrough/")
    subs = parser.add_subparsers(dest="command", required=True)
    new = subs.add_parser("new", help=f"copy the template to {FOLDER}/<id>.yaml with the next id and today's date")
    new.add_argument("--id", help="the id to use, e.g. C004 (default: the next free one)")
    new.add_argument("--json", action="store_true")
    check = subs.add_parser("check", help="check every complaint (or the ids given); writes nothing")
    check.add_argument("ids", nargs="*", metavar="ID")
    check.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.project).resolve()
    try:
        if args.command == "new":
            report, lines, warning = cmd_new(root, args)
            code = 0
        else:
            report, lines, code = cmd_check(root, args)
            warning = None
    except Invalid as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}))
        print(f"ct-complaint: {exc}", file=sys.stderr)
        return 1
    if warning:
        print(f"ct-complaint: warning: {warning}", file=sys.stderr)
    print(json.dumps(report, indent=2) if args.json else "\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
