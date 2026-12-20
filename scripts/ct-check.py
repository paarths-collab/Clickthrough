#!/usr/bin/env python3
"""Check .clickthrough/flows.yaml for gaps an agent tends to leave.

Usage:
    python3 ct-check.py [--stage discover|flows|test|evaluate] [--file PATH]

Stages add checks as the work moves on:
    discover  ids, types, every page has a way in or is flagged, nav leads somewhere
    flows     + every surface is in a flow, every goal has a flow, routes are listed
    test      + every flow has a test file that exists
    evaluate  + pass needs evidence files that exist, fail needs a class and
              finding; prints the verdict

With no --stage it runs every check (evaluate). Evidence and test paths are
relative to the project root (the folder that holds .clickthrough/).

Exit code 1 if there are errors. Warnings do not fail the check. Needs PyYAML
(`pip install pyyaml`). If you cannot run this, do the same checks by hand
and log a tool gap.
"""
import argparse
import builtins
import ct_traffic
from ct_core import (AGENT_REPORTED, BROWSER_CLOCK_ONLY, visual_flag_options, CAPTURE_TYPES, CATEGORIES, TRACE_RULES, trace_rules_outcome,
                     trace_rules_problem, EXECUTED, command_binding, binding_change, command_names_file, BINDING_DOC, ENV_UNBOUND, content_digests, digest, redact, identity, evidence_errors,
                     executed_failures, item_pattern, load_review, local_file, match_pattern, named_problem, runner_problem, unchecked_reasons,
                     observation, product_files, read_receipt, receipt_source, support_digests, surface_patterns,
                     imports_text_problem, test_imports, build_declared, build_receipt_problem, build_spec_problem, CURRENT_BUILD)
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("ct-check needs PyYAML: pip install pyyaml")
try:
    import ct_probe  # the runner's own probe validator, so the gate and ct.py run agree
except ImportError:  # an install that predates outcome probes
    ct_probe = None

STAGES = ["discover", "flows", "test", "evaluate"]
# What a verdict judges. `full` is the whole application (code map, areas, coverage checks); `listed` is only
# the flows in flows.yaml, chosen by --scope listed and never by default or from the registry (docs/listed-flows.md).
SCOPES = ["full", "listed"]
LISTED_READY = "LISTED FLOWS READY"
LISTED_NOT_CHECKED = ("application coverage not checked: no code map, areas or coverage checks, so flows nobody "
                      "listed may be broken")
SURFACE_TYPES = {"nav", "page", "form", "action", "message", "empty_state",
                 "endpoint", "mcp_tool", "cli", "job", "notification", "data"}
SOURCES = {"intent", "code", "both"}
PRIORITIES = {"P0", "P1", "P2"}
SEVERITIES = ("critical", "high", "medium", "low")  # most severe first
VARIANTS = {"normal", "alternate", "wrong_input", "not_allowed", "abuse", "interrupted",
            "empty", "return_visit", "handoff"}
STATUSES = {"untested", "pass", "fail", "unverified", "blocked", "likely_broken"}
CONFIDENCE = {"high", "medium", "low"}
CLASSES = {"FLOW_BROKEN", "SOFTWARE_BUG", "INTEGRATION", "MISSING_FEATURE",
           "ENV_BLOCKED", "TEST_DEFECT", "TOOL_GAP"}
# Surfaces a user reaches by clicking, so they need a stated way in.
NEEDS_REACH = {"page", "form", "action"}
# Where ct.py run and record accept a flow being run. Only `local` is this checkout.
RUN_TARGETS = ("local", "staging", "production")
# Human approvals pinned by ct-approve.py (docs/approved-rules.md). Protect it with ct-guard.py.
APPROVALS = ".clickthrough/approvals.yaml"


# What binding_change may name, in the order the verdict lists them.
CHANGE_ORDER = ("the command", "the test file's first line", "the test file", "the files it names",
                "the Python running Clickthrough")


def refused_change(reasons):
    """What the verdict tells a person to change for passes left unbound for these reasons: every distinct thing
    binding_change names for them ("the command or the test file's first line" counts as both), none dropped."""
    kinds = set()
    for reason in reasons:
        kind = binding_change(reason)
        kinds.update(kind.split(" or ") if kind == "the command or the test file's first line" else [kind])
    named = [kind for kind in CHANGE_ORDER if kind in kinds] + sorted(kinds - set(CHANGE_ORDER))
    return named[0] if len(named) == 1 else ", ".join(named[:-1]) + " or " + named[-1]


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def case_pin(case):
    """Hash of what a person approved: the expectation, its source, the flow it is checked by
    (whose priority decides whether it blocks READY), the approver and the date."""
    return fingerprint({k: None if case.get(k) is None else str(case.get(k))
                        for k in ("expectation", "source", "flow", "approved_by", "approved_on")})


def read_card(root, path):
    """Parse one case card, whatever its file name. Raises ValueError when it is unusable."""
    try:
        card = yaml.safe_load(local_file(root, path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(str(exc))
    if not isinstance(card, dict) or not isinstance(card.get("cases"), list):
        raise ValueError("expected a YAML object with a `cases` list")
    return card


def load_cards(root, registry):
    """Every case card named by a surface or goal, read with read_card.

    Returns (cards, problems): cards is [(path, card)], problems is
    [(path, entity ids, reason)] for cards that cannot be read. Nothing is
    skipped silently; the caller decides how serious a problem is."""
    owners = defaultdict(list)
    for key in ("surfaces", "goals"):
        entities = registry.get(key) if isinstance(registry.get(key), list) else []
        for entity in entities:
            path = entity.get("cases") if isinstance(entity, dict) else None
            if isinstance(path, str) and path:
                owners[path].append(entity.get("id"))
    cards, problems = [], []
    for path, who in owners.items():
        try:
            cards.append((path, read_card(root, path)))
        except ValueError as exc:
            problems.append((path, who, str(exc)))
    return cards, problems


def inventory_module():
    """ct-inventory.py, next to this script."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("ct_inventory", str(Path(__file__).with_name("ct-inventory.py")))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def inventory_digest(items, diagnostics):
    """(items_sha256, items_count) of a saved inventory, computed as ct-inventory.py --json does."""
    return inventory_module().items_digest(items, diagnostics)


def inventory_scanner_differs(doc):
    """True when `doc`, an inventory ct-inventory.py --json wrote (it carries `version`), was written by
    another version of the scanner than the one next to this script: a newer scan may find routes it missed."""
    return ("version" in doc or "items_sha256" in doc) and doc.get("scanner_sha256") != inventory_module().scanner_sha256()


def load_approvals(root):
    path = os.path.join(root, APPROVALS)
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict) or any(not isinstance(data.get(k) or {}, dict)
                                         for k in ("cases", "plan", "flaky", "fix_without_failing_run")):
        raise ValueError("expected an object with `cases` and `plan` mappings (and optional `flaky` and "
                         "`fix_without_failing_run` mappings)")
    return data


def flaky_excuse(entry, failed_in):
    """The excuse a person recorded in APPROVALS under `flaky: {flow id: ...}` if it covers these failing
    receipts, else None. It must name who (`excused_by`), why (`reason`) and every failing receipt
    (`receipts`): a failure recorded later is not covered, so the finding comes back. More passes never
    clear a flaky finding; only this, or changed product or test content, does."""
    if not isinstance(entry, dict):
        return None
    by, reason, receipts = entry.get("excused_by"), entry.get("reason"), entry.get("receipts")
    if not isinstance(by, str) or not by.strip() or not isinstance(reason, str) or not reason.strip():
        return None
    if not isinstance(receipts, list) or not set(failed_in) <= {str(x) for x in receipts}:
        return None
    return {"excused_by": by.strip(), "reason": reason.strip(), "excused_on": str(entry.get("excused_on") or "")}


def read_coverage_checks(root):
    """Coverage checks for the plan scope; [] if the file is absent or unreadable (evaluate reports why)."""
    try:
        with open(os.path.join(root, ".clickthrough", "coverage.yaml"), encoding="utf-8") as handle:
            checks = (yaml.safe_load(handle) or {}).get("checks")
    except (OSError, yaml.YAMLError, AttributeError):
        return []
    return [c for c in checks if isinstance(c, dict)] if isinstance(checks, list) else []


def plan_scope(registry, checks):
    """What a plan approval covers: which flows run at which priority, which coverage
    checks exist, and what is skipped and why.

    Statuses and results are left out, so routine runs do not stale the approval."""
    def listed(key):
        value = registry.get(key)
        return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []
    return {
        "flows": sorted(f"{f.get('id')} ({f.get('priority')})" for f in listed("flows")),
        "checks": sorted(f"{c.get('id')} ({c.get('category')})" for c in checks),
        "not_applicable": sorted(f"{c.get('id')} ({c.get('category')}): {c.get('reason')}"
                                 for c in checks if c.get("status") == "not_applicable"),
        "excluded": sorted([f"surface {s.get('id')}: {s.get('excluded')}" for s in listed("surfaces") if s.get("excluded")]
                           + [f"area {a.get('id')}: {a.get('note') or a.get('name')}" for a in listed("areas")
                              if a.get("status") == "excluded"]),
    }


REVIEW_MINOR = ("medium", "low")  # open review findings of any other severity block READY
NO_CURRENT_REVIEW = "no current independent review on record"
REVIEW_LIMIT = ("This gate cannot prove a reviewer ran in a separate session: harness, model and fresh_session "
                "are self-reported. The record seal is keyless: it catches an edit made without ct-review, not "
                "one by someone who recomputes the hash, and it cannot detect a deleted review file.")


# Review records are files inside run folders, which the installer keeps out of Git. A verdict computed in
# a fresh checkout (CI) therefore reads none of them, open blocking findings included.
REVIEWS_NOT_HERE = ("No review record is present in this checkout. Records are local files under "
                    ".clickthrough/runs/, which the installer keeps out of Git, so findings recorded on another "
                    "machine, open ones included, cannot be seen here (docs/fresh-review.md)")


def review_runs(root, flows=None):
    """Runs whose review records count: every run folder under .clickthrough/runs/.

    A finding is closed only by `ct-review.py resolve` or `accept`, so an open one in
    an older run still blocks after a new run starts and every flow is rerun. Only
    deleting the run folder (ct-prune.py) removes it, and the gate cannot see that.

    Returns (run ids, problems). A folder whose name is not a run id but that holds a reviews
    folder is a problem, not skipped: its records would otherwise never be read."""
    folder = os.path.join(root, ".clickthrough", "runs")
    if not os.path.lexists(folder):
        return [], []
    try:
        names = os.listdir(folder)
    except OSError as exc:
        return [], [f"cannot read .clickthrough/runs to find review records: {exc}"]
    runs, problems = [], []
    for name in sorted(names):
        if not os.path.isdir(os.path.join(folder, name)):
            continue
        if re.fullmatch(r"[\w.\-]+", name) and not name.startswith("."):
            runs.append(name)
        elif os.path.lexists(os.path.join(folder, name, "reviews")):
            problems.append(f"run folder {name!r} holds a reviews folder but its name is not a run id, so its "
                            "review records cannot be read; move them into the run they belong to")
    return runs, problems


def read_reviews(root, run_ids, product_sha256, registry_sha256, walked=None):
    """Fresh-session review records (ct-review.py) for these runs, as the gate sees them.

    Returns (block, problems). problems are records that are unreadable, malformed or
    edited since ct-review sealed them; their findings are not used. An evidence review
    is current when its packet was built from this product fingerprint and this flows.yaml,
    and, if it records no findings, it lists in `examined` every capture of the agent-reported
    passes in `walked` ({flow id: capture sha256s}). An agent-reported pass is seen by a current
    review whose packet held a copy of each of its captures; the others are unseen."""
    walked = walked or {}
    block = {"status": "none", "current_evidence_reviews": [], "records": [], "open_blocking": [],
             "open_other": [], "accepted": [], "invalid": [], "runs": run_ids, "limit": REVIEW_LIMIT,
             "agent_reported_seen": [], "agent_reported_unseen": []}
    problems, seen = [], set()
    for run_id in run_ids:
        folder = os.path.join(root, ".clickthrough", "runs", run_id, "reviews")
        try:
            names = sorted(n for n in os.listdir(folder) if n.endswith(".json")) if os.path.lexists(folder) else []
        except OSError as exc:
            # Unreadable is not "no reviews": an open blocking finding may be in there.
            block["invalid"].append({"run_id": run_id, "file": None, "problem": str(exc)})
            problems.append(f"review records of run {run_id} cannot be read ({exc}); an open finding there "
                            "would block READY. Fix the folder's permissions")
            continue
        for name in names:
            record, problem = load_review(os.path.join(folder, name))
            if problem:
                block["invalid"].append({"run_id": run_id, "file": name, "problem": problem})
                problems.append(f"review record {run_id}/reviews/{name} is invalid or tampered ({problem}); "
                                "its findings cannot be trusted. Restore it, or record the review again")
                continue
            packet, reviewer = record["packet"], record["reviewer"]
            product_current = packet["product"].get("product_sha256") == product_sha256
            registry_current = packet.get("registry_sha256") == registry_sha256
            current = record.get("kind") == "evidence" and product_current and registry_current
            rid = record["review_id"]
            not_current = None
            if current:
                shown, examined = {}, {}
                for key, into in (("agent_reported_passes", shown), ("examined", examined)):
                    for entry in record.get(key) if isinstance(record.get(key), list) else []:
                        # Entries of any other shape count for nothing (a sealed record is not proof of shape).
                        if isinstance(entry, dict) and isinstance(entry.get("flow"), str) \
                                and (key == "examined" or entry.get("copied") is True) \
                                and isinstance(entry.get("captures"), list):
                            into.setdefault(entry["flow"], set()).update(
                                c for c in entry["captures"] if isinstance(c, str))
                shown_flows = {fid for fid, hashes in walked.items() if hashes and hashes <= shown.get(fid, set())}
                # Whatever it found, a review says which captures it opened of the walks its packet showed;
                # one with no findings must list every walk. Otherwise it does not count as current.
                required = set(walked) if not record["findings"] else shown_flows
                missed = sorted(fid for fid in required if not walked[fid] <= examined.get(fid, set()))
                if missed:
                    current = False
                    not_current = (("records no findings and " if not record["findings"] else "")
                                   + "does not list in `examined` the captures it opened of the agent-reported passes "
                                   + ", ".join(missed[:10]))
                else:
                    seen.update(shown_flows)
            adapter = record.get("adapter")
            listed = [e for e in record.get("examined") if isinstance(e, dict) and isinstance(e.get("flow"), str)] \
                if isinstance(record.get("examined"), list) else []
            block["records"].append({
                "review_id": rid, "run_id": run_id, "kind": record.get("kind"),
                "reviewer": {k: reviewer.get(k) for k in ("harness", "model", "fresh_session")},
                # Recorded by `ct-review.py launch` running a reviewer command, or written by hand (`record`).
                "launched": isinstance(adapter, dict) and isinstance(adapter.get("command"), str)
                and bool(adapter["command"].strip()),
                "examined": len(listed),
                "self_reported": True, "product_current": product_current, "registry_current": registry_current,
                "current_evidence_review": current,
                **({"not_current": not_current} if not_current else {}),
                "findings": dict(Counter(f["state"] for f in record["findings"]))})
            if current:
                block["current_evidence_reviews"].append(rid)
            for f in record["findings"]:
                entry = {"finding": f"{rid}:{f['id']}", "run_id": run_id, "severity": f.get("severity"), "kind": f.get("kind"),
                         "target": f.get("target"), "statement": f.get("statement")}
                if f["state"] == "open":
                    # Only a stated medium or low does not block: a missing or unknown severity does.
                    block["open_other" if f.get("severity") in REVIEW_MINOR else "open_blocking"].append(entry)
                elif f["state"] == "accepted":
                    last = f["history"][-1]
                    block["accepted"].append({**entry, "accepted_by": last["by"], "reason": last["reason"],
                                              "at": last.get("at")})
    if block["current_evidence_reviews"]:
        block["status"] = "current"
        block["agent_reported_seen"] = sorted(seen)
        block["agent_reported_unseen"] = sorted(set(walked) - seen)
    elif any(r.get("not_current") for r in block["records"]):
        block["status"] = "unexamined"
    elif any(r["kind"] == "evidence" for r in block["records"]):
        block["status"] = "stale"
    return block, problems


def probe_outcome(root, flow):
    """Whether the runner's probes back a flow's pass. Returns (reason it is not verified or None, warnings).

    Only for a flow that declares probes. Its latest receipt must be executed by ct.py run
    and record, in `outcome_checks`, a `pass` for every declared probe. Skipped, missing,
    failed or erroring probes, or a pass the agent recorded itself, are not verified."""
    probes = flow.get("probes")
    try:
        receipt = json.loads(local_file(root, (flow.get("last_run") or {}).get("result")).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, AttributeError):
        return "its receipt cannot be read", []
    if not isinstance(receipt, dict):
        return "its receipt cannot be read", []
    if "evidence_source" not in receipt:
        return "its receipt has no evidence_source; rerun the flow with ct.py run", []
    if receipt.get("evidence_source") != EXECUTED:
        return "agent-reported pass: no runner probe ran", []
    checks = receipt.get("outcome_checks")
    if not isinstance(checks, dict) or checks.get("checked_by") != "runner" or not isinstance(checks.get("probes"), list):
        return "the receipt has no runner probe results", []
    if ct_probe is not None and checks.get("probes_sha256") != ct_probe.probes_sha256(probes):
        return "the probes changed since the receipt was recorded", []
    results = {r.get("id"): r for r in checks["probes"] if isinstance(r, dict)}
    problems, warnings = [], []
    ids = ct_probe.declared_ids(probes) if ct_probe is not None else [p.get("id") for p in probes if isinstance(p, dict)]
    for pid in ids:
        result = results.get(pid)
        if result is None:
            problems.append(f"{pid} not run")
        elif result.get("verdict") == "skipped":
            problems.append(f"{pid} skipped ({result.get('reason') or 'no reason recorded'})")
        elif result.get("verdict") != "pass":
            problems.append(f"{pid} {result.get('verdict')}")
        elif result.get("before") == "not checked":
            warnings.append(f"{flow.get('id')}: probe {pid} passed with its before-check turned off: "
                            "stale data not ruled out")
    return ("probe " + ", ".join(problems)) if problems else None, warnings


NOT_ON_RECORD = ("is not a run on record (no .clickthrough/runs/<run>/run.json and no ct-history ledger entry); "
                 "name the run that proved the fix")
# ct-history.py bugs verdicts under which an executed pass in fixed_in.run closes a serious bug: verified,
# or nothing failed before the fix. no_failing_run_before_fix is accepted only for a bug traced or read
# (how_known): a bug found by running had a failing run, so its flow's test must have been seen failing,
# unless a person accepts the fix without one (UNSEEN_FAILURE in APPROVALS, reported in READY).
# fix_agent_reported_only is accepted only with --accept-agent-reported and when no executed test failed
# before the fix (only a walk did).
FIX_ACCEPTED = ("fix_verified", "no_failing_run_before_fix", "fix_agent_reported_only")
UNSEEN_FAILURE = "fix_without_failing_run"
UNSEEN_NOTE = "with no failing run on record before the fix"
AGENT_ONLY_NOTE = "only against an agent-reported failure"


def unseen_failure_acceptance(entry, run_id):
    """The acceptance a person recorded in APPROVALS under `fix_without_failing_run: {bug id: ...}` if it covers
    the bug's fixed_in.run, else None. It must name who (`accepted_by`), why (`reason`) and the run (`run`): a
    fix repointed at another run is not covered. `accepted_on` is optional."""
    if not isinstance(entry, dict):
        return None
    by, reason, run = entry.get("accepted_by"), entry.get("reason"), entry.get("run")
    if not isinstance(by, str) or not by.strip() or not isinstance(reason, str) or not reason.strip():
        return None
    if not isinstance(run, str) or run != run_id:
        return None
    return {"accepted_by": by.strip(), "reason": reason.strip(), "accepted_on": str(entry.get("accepted_on") or "")}


def found_by_running(root, bug):
    """Why the bug counts as found by running, or None for a bug only traced or read. how_known is what bugs.yaml
    says now, so a bug relabelled traced or read still counts as run when found_in.run names a run, when it has
    proof files (a recording of running it), or when a ledger snapshot recorded it as how_known: ran."""
    how_known = bug.get("how_known")
    if how_known not in ("traced", "read"):
        return "how_known: ran"
    found = bug.get("found_in")
    if isinstance(found, dict):
        run = found.get("run")
        if run is not None and str(run).strip():
            return f"how_known says {how_known}, but found_in.run names run {str(run)!r}"
    elif found is not None and found not in ("", [], {}):
        # Any other shape (a run id alone, a list) may name a run: read it as one rather than skip it.
        return f"how_known says {how_known}, but found_in is not a mapping ({found!r}), so it is read as naming a run"
    if isinstance(bug.get("proof"), list) and bug["proof"]:
        return f"how_known says {how_known}, but it has proof files (a recording of running it)"
    if isinstance(bug.get("id"), str):
        at = load_history().recorded_as_ran(Path(root), bug["id"])
        if at:
            return f"how_known says {how_known}, but the ledger snapshot of {at[:10]} recorded how_known: ran"
        if committed_how_known(root, bug["id"]) == "ran":
            # The ledger may not be committed (or a line of it was dropped); the committed bugs.yaml is a record too.
            return f"how_known says {how_known}, but the last commit's bugs.yaml records how_known: ran"
    return None


_COMMITTED_BUGS = {}


def committed_how_known(root, bug_id):
    """The how_known the last commit's .clickthrough/bugs.yaml gives the bug, or None (no Git, no commit, no such
    bug, or a file that cannot be read: a git refusal is reported by ledger_rewritten)."""
    import subprocess
    if root not in _COMMITTED_BUGS:
        states = {}
        try:
            shown = subprocess.run(["git", "show", "HEAD:./.clickthrough/bugs.yaml"], cwd=root, capture_output=True)
            listed = (yaml.safe_load(shown.stdout) or {}).get("bugs") if shown.returncode == 0 else None
        except (OSError, yaml.YAMLError, AttributeError):
            listed = None
        for b in listed if isinstance(listed, list) else []:
            if isinstance(b, dict) and isinstance(b.get("id"), str):
                states[b["id"]] = b.get("how_known")
        _COMMITTED_BUGS[root] = states
    return _COMMITTED_BUGS[root].get(bug_id)


def fix_proof_problem(root, bug_flows, run_id, accept_agent_reported=False, excused=None, fixed_again=False,
                      found_in_run=None, ran_because="how_known: ran", unseen_accepted=None):
    """(why fixed_in.run does not prove a serious bug's fix or None, a warning or None).

    The run must hold, for one of the bug's flows, a receipt that ct-history.py accepts (live and valid, or in
    its ledger) of an executed pass; no executed failure of that flow may share that pass's product fingerprint
    (the run that found the bug, a flaky rerun); and ct-history.py bugs, anchored on that run, must not read the
    flow as regressed, unstable or unproven. When the only failure before the fix is agent-reported, the fix
    counts only with accept_agent_reported, and then with a warning. A run.json alone is not proof.
    The history is ct-history.py observed_facts: a run whose steps could not run is no failure, and a ledger
    record of a spoiled receipt still counts. Failures a person excused under `flaky` (excused: {flow: keys})
    do not count, and a regression is accepted for a bug that came back and was fixed again (fixed_again).
    The run that found the bug (found_in_run) never proves its fix. When no failure of the flow is on record
    before the fix, that counts only for a bug traced or read (ran_because None, see found_by_running); for a
    bug found by running it counts only with unseen_accepted (unseen_failure_acceptance), and then with a
    warning. Every warning is kept: a bug closed under both acceptances names both."""
    if not isinstance(run_id, str) or not run_id or "/" in run_id or "\\" in run_id or run_id in (".", ".."):
        return NOT_ON_RECORD, None
    if run_id == found_in_run:
        return ("is the run that found the bug (found_in.run), which cannot prove its fix; run a flow that shows the "
                "fix and name that run"), None
    import importlib.util
    spec = importlib.util.spec_from_file_location("ct_history", os.path.join(os.path.dirname(os.path.abspath(__file__)), "ct-history.py"))
    history = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(history)
    try:
        excused = excused or {}
        facts = [f for f in history.observed_facts(Path(root))
                 if not (f["status"] == "fail" and f["key"].split("#")[0] in excused.get(f["flow_id"], ()))]
    except history.Invalid as exc:
        return f"cannot be checked: {exc}", None
    if not any(f["run_id"] == run_id for f in facts) and not os.path.isfile(
            os.path.join(root, ".clickthrough", "runs", run_id, "run.json")):
        return NOT_ON_RECORD, None
    reasons, warnings = ([] if bug_flows else ["the bug lists no flow"]), []
    for fid in bug_flows:
        seq = sorted((f for f in facts if f["flow_id"] == fid), key=history.order)
        passes = [f for f in seq if f["run_id"] == run_id and f["status"] == "pass" and f["evidence_source"] == EXECUTED]
        failed_on = {f["product_sha256"] for f in seq if f["status"] == "fail" and f["evidence_source"] == EXECUTED}
        if not passes:
            reasons.append(f"{fid}: the run holds no valid executed pass of this flow")
            continue
        if all(p["product_sha256"] in failed_on for p in passes):
            reasons.append(f"{fid}: an executed test of this flow also failed on the product that passed")
            continue
        verdict = history.assess_flow_fix(seq, run_id, None)["verdict"]
        if verdict == "fix_agent_reported_only":
            fix_at = min(history.order(f) for f in seq if f["run_id"] == run_id)
            if any(f["status"] == "fail" and f["evidence_source"] == EXECUTED and f["run_id"] != run_id
                   and history.order(f) < fix_at for f in seq):
                reasons.append(f"{fid}: {history.BUG_TEXT[verdict]}")
                continue
            if not accept_agent_reported:
                reasons.append(f"{fid}: the only failure before the fix is agent-reported; it counts only "
                               "with --accept-agent-reported")
                continue
            warnings.append(f"fixed_in.run {run_id!r} proves the fix of {fid} {AGENT_ONLY_NOTE}, accepted with "
                            "--accept-agent-reported")
            continue
        if verdict == "no_failing_run_before_fix" and ran_because:
            if not unseen_accepted:
                reasons.append(f"{fid}: {history.BUG_TEXT[verdict]}, but the bug was found by running "
                               f"({ran_because}), so its test must be seen failing before the fix: record an "
                               "executed failing run of this flow before fixed_in.run, or have a person accept the "
                               f"fix without one under `{UNSEEN_FAILURE}` in {APPROVALS}")
                continue
            warnings.append(f"fixed_in.run {run_id!r} proves the fix of {fid} {UNSEEN_NOTE}, accepted by "
                            f"{unseen_accepted['accepted_by']} ({unseen_accepted['reason']}); the bug was found by "
                            f"running ({ran_because})")
            continue
        if verdict in FIX_ACCEPTED or (verdict == "regressed" and fixed_again):
            return None, None
        reasons.append(f"{fid}: {history.BUG_TEXT[verdict]}")
    if warnings:
        return None, "; ".join(warnings)
    return ("does not prove the fix (" + "; ".join(reasons) + "); run a flow that shows the fix and name that run"), None


# ---- the protected gate: what an edit to tests, ledger, registry or bugs.yaml must not hide -----------
# The history rules live in ct-history.py (observed_facts, came_back, regression_changes), so
# `ct-history.py bugs --fail-on regressed,test_changed` and this gate cannot disagree.

LEDGER = ".clickthrough/history.jsonl"


_HISTORY = []


def load_history():
    if _HISTORY:
        return _HISTORY[0]
    import importlib.util
    spec = importlib.util.spec_from_file_location("ct_history", os.path.join(os.path.dirname(os.path.abspath(__file__)), "ct-history.py"))
    history = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(history)
    _HISTORY.append(history)
    return history


def read_json_object(root, relative):
    try:
        value = json.loads(local_file(root, relative).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def canonical_key(root, value):
    """A receipt path as the history keys it (project-relative, POSIX), however it is spelled."""
    try:
        return (Path(root) / str(value)).resolve().relative_to(Path(root).resolve()).as_posix()
    except (OSError, RuntimeError, ValueError):
        return str(value)


def ledger_damage(root):
    """Lines of the history ledger that cannot be read: what they recorded is unknown, never clean."""
    history = load_history()
    try:
        return [f"line {p['line']}: {p['problem']}" for p in history.read_ledger(Path(root))[1]]
    except history.Invalid as exc:
        return [str(exc)]


def history_facts(history, root):
    """Every observed fact on record (ct-history.py observed_facts), or None when the history cannot be read."""
    try:
        return history.observed_facts(Path(root))
    except history.Invalid:
        return None


def fixed_bugs(bug_list):
    return [b for b in bug_list if isinstance(b, dict) and b.get("status") == "fixed" and isinstance(b.get("id"), str)
            and isinstance(b.get("flows"), list)]


def fixed_bugs_back(root, bug_list, approvals=None):
    """({bug id: one sentence}, {bug id: the way out}, {bug ids fixed again}) for bugs marked fixed whose flow
    failed after the run that proved the fix (ct-history.py came_back)."""
    if not fixed_bugs(bug_list):
        return {}, {}, set()
    history = load_history()
    facts = history_facts(history, root)
    if facts is None:
        return {}, {}, set()
    return history.came_back(facts, bug_list, identity(root)["product_sha256"],
                             history.excused_receipts(approvals or {}))


def reverted_notes(root, flaky, bug_list):
    """Warnings for passing flows whose executed failures on the current product (same test) all predate the fix
    of a bug they prove: the product may be back in a state that failed before (a fix undone). `flaky` lists
    {flow, failed_in}. Only a warning: a flaky finding on the same product is decided on its own, and bugs.yaml
    is not pinned, so an entry there must never clear one."""
    bugs = [b for b in fixed_bugs(bug_list) if any(i["flow"] in b["flows"] for i in flaky)]
    if not bugs:
        return []
    history = load_history()
    facts = history_facts(history, root)
    if facts is None:
        return []
    by_key = {f["key"]: f for f in facts}
    notes = []
    for item in flaky:
        failed = [by_key.get(k) for k in item["failed_in"]]
        for b in bugs:
            if item["flow"] not in b["flows"] or not all(failed):
                continue
            run, commit = history.fixed_in_of(b)
            seq = [f for f in facts if f["flow_id"] == item["flow"]]
            point = (history.assess_flow_fix(seq, run, commit) if run or commit else {}).get("fix_point")
            fixed_at = history.parse_time(point["recorded_at"]) if point else None
            if fixed_at and all(f["_when"] < fixed_at for f in failed):
                notes.append(f"{item['flow']}: this product matches one on which the flow failed before bug {b['id']} "
                             f"was fixed ({', '.join(item['failed_in'][:3])}), so the fix may have been undone; rerun "
                             f"{item['flow']} before trusting its pass")
                break
    return notes


def regression_tests_changed(root, bug_list, flows, approvals, support):
    """([{bug, flow, test_file, proving_test_file, run, status, approved_by, approved_on, imports_changed_files}],
    warnings) from
    ct-history.py regression_changes: every flow with an observed executed failure on record whose test file,
    content or shared helpers differ from any executed run of it on record, whatever bugs.yaml says. The gate
    compares hashes; it cannot judge whether new assertions are sound."""
    history = load_history()
    facts = history_facts(history, root)
    if facts is None:
        return [], []
    changes = history.regression_changes(root, facts, [f for f in flows if isinstance(f, dict)], approvals, support,
                                         [b for b in bug_list if isinstance(b, dict)])
    notes = [history.regression_note(c) for c in changes]
    return [{k: c[k] for k in ("bug", "flow", "test_file", "proving_test_file", "run", "status", "approved_by",
                               "approved_on", "imports_changed_files", "imports_unrecorded_in")} for c in changes], notes


def ledger_failures(root, history):
    """{flow id: key of the first executed failure the ledger file records}, or {} when it cannot be read."""
    try:
        ledger = history.read_ledger(Path(root))[0]
    except history.Invalid:
        return {}
    out = {}
    for key, fact in sorted(ledger.items(), key=lambda kv: kv[1]["recorded_at"]):
        if fact["status"] == "fail" and fact["evidence_source"] == EXECUTED:
            out.setdefault(fact["flow_id"], key)
    return out


def missing_attempts(root, history):
    """Receipts a run.json lists in `attempts` (ct.py run records each one it writes) that are not in the
    ledger and are gone from disk, no longer read as a receipt (emptied, broken), or now name another flow
    than the one run.json lists them for (`attempt_flows`): a deleted or spoiled failing attempt would
    otherwise leave no trace. Each entry is the receipt's path, followed by what is wrong when it is there."""
    try:
        ledger = history.read_ledger(Path(root))[0]
    except history.Invalid:
        ledger = {}
    live = history.live_facts(Path(root))[0]
    try:
        # A spoiled receipt that still reads as an executed failure is counted as one: nothing is lost.
        counted = {x["key"] for x in executed_failures(root)}
    except ValueError:
        counted = set()
    runs = Path(root) / ".clickthrough" / "runs"
    missing = []
    for run in sorted(runs.iterdir()) if runs.is_dir() and not runs.is_symlink() else []:
        try:
            meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        attempts = meta.get("attempts") if isinstance(meta, dict) else None
        flows = meta.get("attempt_flows") if isinstance(meta, dict) and isinstance(meta.get("attempt_flows"), dict) else {}
        for attempt in attempts if isinstance(attempts, list) else []:
            if not isinstance(attempt, str) or not attempt or "/" in attempt or attempt in (".", ".."):
                continue
            key = f".clickthrough/runs/{run.name}/evidence/{attempt}/result.json"
            if key in ledger:
                continue
            if not (Path(root) / key).is_file():
                missing.append(key)
            elif key not in live and key not in counted:
                missing.append(f"{key} (no longer a valid receipt)")
            elif key in live and isinstance(flows.get(attempt), str) and live[key]["flow_id"] != flows[attempt]:
                missing.append(f"{key} (names flow {live[key]['flow_id']}, run.json lists it for {flows[attempt]})")
    return missing


def ledger_rewritten(root):
    """Why the history ledger is not the ledger of the last commit plus new lines, or None. Compared with HEAD
    whatever the index says, so `git rm --cached` does not skip it, and line by line, so a checkout that
    converts line endings (core.autocrlf) reads the same. A rewrite that was itself committed is not seen here;
    ct-guard.py against a trusted base is what protects committed history."""
    import subprocess
    # Outside a repository there is no committed ledger to compare with. Inside one, git must answer: a refusal
    # (an owner git does not trust, a damaged repository) would otherwise read as "no ledger in the last commit".
    in_repo = bool(os.environ.get("GIT_DIR")) or any(
        os.path.lexists(os.path.join(folder, ".git")) for folder in (root, *Path(root).resolve().parents))

    def git(*args):
        try:
            return subprocess.run(["git", *args], cwd=root, capture_output=True)
        except OSError as exc:
            return subprocess.CompletedProcess(args, 127, b"", str(exc).encode())

    def refused(result):
        why = (result.stderr.decode("utf-8", "replace").strip().splitlines() or [f"exit {result.returncode}"])[0]
        return (f"{LEDGER} cannot be compared with the last commit: git refused ({why}), so a removed or changed "
                "committed line would not be seen. Make git work in this checkout (for an owner it does not trust: "
                "git config --global --add safe.directory PATH) and check again")
    head = git("rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if head.returncode:
        if not in_repo:
            return None  # not a repository
        if head.returncode != 1 or head.stderr.strip():
            return refused(head)
        # git answers a silent "no" both for a repository with no commit yet and for a damaged one (a branch ref
        # holding garbage or zeros, a lost object store). Only a HEAD naming a branch in a repository where no ref
        # names any commit is "no commit yet".
        branch = git("symbolic-ref", "-q", "HEAD")
        if branch.returncode:
            return refused(branch)
        commits = git("rev-list", "-n1", "--all")
        if commits.returncode or commits.stderr.strip():
            return refused(commits)
        if commits.stdout.strip():
            return (f"{LEDGER} cannot be compared with the last commit: HEAD names "
                    f"{branch.stdout.decode('utf-8', 'replace').strip()}, which has no commit, while the repository "
                    "has commits, so a removed or changed committed line would not be seen. Check out the branch "
                    "whose ledger this is and check again")
        return None  # no commit yet
    listed = git("ls-tree", "--name-only", "HEAD", "--", LEDGER)
    if listed.returncode:
        return refused(listed)
    if not listed.stdout.strip():
        return None  # the last commit has no ledger
    committed = git("show", "HEAD:./" + LEDGER)
    if committed.returncode:
        return refused(committed)
    try:
        with open(os.path.join(root, LEDGER), "rb") as handle:
            now = handle.read()
    except FileNotFoundError:
        return (f"{LEDGER} is tracked by Git but was deleted: it is the only record of failures whose receipts were "
                f"pruned. Restore it (git checkout HEAD -- {LEDGER})")
    except OSError as exc:
        return f"{LEDGER} is tracked by Git but cannot be read: {exc}"
    old, new = committed.stdout.splitlines(), now.splitlines()
    if new[:len(old)] == old:
        return None
    kept = set(new)
    lost = sum(1 for line in old if line not in kept)
    return (f"{LEDGER} lost entries: it is not the committed ledger plus new lines ({lost} committed line(s) removed "
            f"or changed{'' if lost else ', or their order changed'}). It is the only record of failures whose "
            f"receipts were pruned; restore it (git checkout HEAD -- {LEDGER}) and add new facts only with "
            "ct-history.py snapshot")


def protected_verdict(verdict, came_back, changed, missing=(), damaged=()):
    """The verdict once a fixed bug that came back, an unapproved changed test of a flow that failed, or a
    receipt gone from a run that listed it, is counted."""
    if came_back:
        return "NOT READY (a bug marked fixed has come back: " + ", ".join(sorted(came_back)) + ")"
    if verdict != "READY":
        return verdict
    blocking = [c for c in changed if not c["approved_by"]]
    if blocking:
        test = "regression test" if all(c["bug"] for c in blocking) else "test"
        # Imported files are compared with those of the failing run, so in an honest fix they changed before the
        # fix was proven: dated from the failure.
        imports_only = all(c["status"] == "imports_changed" for c in blocking)

        def unknown(c):
            # A failure recorded before receipts kept what the test imports: the gate cannot tell what changed.
            return c["status"] == "imports_changed" and bool(c.get("imports_unrecorded_in"))
        all_unknown = all(unknown(c) for c in blocking)
        if all_unknown:
            label = (f"files a {test} imports cannot be compared with those of its failure, which was recorded "
                     "before receipts kept them")
        else:
            label = ((f"files a {test} imports changed" if imports_only else f"{test} changed")
                     + (" since the fix was proven" if test == "regression test" and not imports_only
                        else " since its flow failed"))

        def named(c):
            files = c.get("imports_changed_files") or []
            imported = (" imports " + ", ".join(files[:3]) + (" ..." if len(files) > 3 else "")
                        if c["status"] == "imports_changed" and files else "")
            note = (" (cannot be compared: its failure was recorded before receipts kept what it imports)"
                    if unknown(c) and not all_unknown else "")
            return f"{c['bug'] + ' ' if c['bug'] else ''}{c['flow']} {c['test_file']}{imported}{note}"
        return (f"CANNOT TELL ({label}, not approved by a person: "
                + "; ".join(named(c) for c in blocking[:5]) + (" ..." if len(blocking) > 5 else "")
                + ("; a person who reviewed those files approves the test" if all_unknown
                   else "; a person who reviewed the change approves it")
                + " with ct-approve.py test FLOW --by NAME)")
    if missing:
        return ("CANNOT TELL (receipts that run.json lists are gone and not in the ledger: " + ", ".join(missing[:5])
                + (" ..." if len(missing) > 5 else "") + "; restore them, or run ct-history.py snapshot before "
                "pruning so the ledger keeps them)")
    if damaged:
        return (f"CANNOT TELL ({LEDGER} has lines that cannot be read: " + "; ".join(damaged[:3])
                + (" ..." if len(damaged) > 3 else "") + f"; restore them (git checkout HEAD -- {LEDGER}), since "
                "a failure they recorded would be lost)")
    return verdict


def failing_flows(flows, not_checked):
    return [str(f.get("id")) for f in flows if f.get("status") in ("fail", "likely_broken") and f.get("id") not in not_checked]


def failing_qualifier(flows, not_checked, plan_approver=None):
    """What a READY must say about flows that fail below P0 (a READY never hides one), and whose plan approval
    set the priorities that let them fail."""
    ids = failing_flows(flows, not_checked)
    if not ids:
        return []
    return [f"{len(ids)} lower-priority flow{'' if len(ids) == 1 else 's'} failing: "
            + ", ".join(ids[:10]) + (" ..." if len(ids) > 10 else "")
            + (f", under the plan approved by {plan_approver}" if plan_approver else "")]


def vanished_qualifiers(vanished):
    """What a READY must say about records the history keeps that bugs.yaml and flows.yaml no longer hold."""
    out = []
    if vanished["bugs"]:
        out.append("not in bugs.yaml, recorded as blocking in the ledger: " + ", ".join(
            f"{v['bug']} ({v['severity']}, {v['status']}, snapshot of {v['recorded_at'][:10]})" for v in vanished["bugs"][:5])
            + (" ..." if len(vanished["bugs"]) > 5 else ""))
    if vanished["flows"]:
        out.append("not in flows.yaml, failed on record: " + ", ".join(
            f"{v['flow']} (run {v['run']})" for v in vanished["flows"][:5]) + (" ..." if len(vanished["flows"]) > 5 else ""))
    return out


def approval_qualifiers(changed, downgrades):
    """The approvals and edits a READY rests on, by name: each changed test of a flow with a failure on record
    that a person approved (approver and date), and each bug whose severity was lowered below blocking since a
    ledger snapshot recorded it as blocking. The gate does not judge who may approve; it says who did."""
    out = []
    for c in changed:
        if c["approved_by"]:
            what = (f"regression test of {c['bug']} ({c['flow']} {c['test_file']})" if c["bug"]
                    else f"test of {c['flow']} ({c['test_file']}) changed after its flow failed")
            out.append(f"{what} approved by {c['approved_by']} on {c['approved_on'] or 'an unknown date'}")
    for d in downgrades:
        out.append(f"bug {d['bug']} lowered from {d['from']} to {d['to']} since the ledger snapshot of "
                   f"{d['recorded_at'][:10]}")
    return out


def not_ready_reasons(bug_list, flows, came_back, not_checked):
    """Why the verdict is NOT READY, by id."""
    reasons = [came_back[k] for k in sorted(came_back)]
    reasons += [f"open {b.get('severity')} bug {b.get('id')}" for b in bug_list if isinstance(b, dict)
                and b.get("status") in ("open", "wont_fix") and b.get("severity") in ("critical", "high")
                and b.get("how_known") == "ran"]
    reasons += [f"failing P0 flow {f.get('id')}" for f in flows
                if f.get("priority") == "P0" and f.get("status") == "fail" and f.get("id") not in not_checked]
    return reasons


def unconfirmed_serious(bug_list):
    """Open or wont_fix critical/high bugs that no run confirmed (traced or read): they keep a verdict from READY
    but do not decide it when a run observed a failure."""
    return [f"open {b.get('severity')} bug {b.get('id')} (how_known: {b.get('how_known')})" for b in bug_list
            if isinstance(b, dict) and b.get("status") in ("open", "wont_fix") and b.get("severity") in ("critical", "high")
            and b.get("how_known") != "ran"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", choices=STAGES, default="evaluate")
    parser.add_argument("--scope", choices=SCOPES, default="full",
                        help="full (the default): judge the whole application, which needs the code map, areas and "
                             "coverage checks. listed: judge only the flows listed in flows.yaml; the verdict then says "
                             "LISTED FLOWS READY, never READY, and that application coverage was not checked "
                             "(docs/listed-flows.md). Only this flag selects it")
    parser.add_argument("--file", default=".clickthrough/flows.yaml")
    parser.add_argument("--json", action="store_true", help="emit machine-readable validation and verdict")
    parser.add_argument("--require-ready", action="store_true", help="exit 2 unless the release verdict is READY")
    parser.add_argument("--accept-agent-reported", action="store_true",
                        help="let passes an agent recorded with its own tools (ct.py record) count toward READY")
    parser.add_argument("--accept-suite-command", action="store_true",
                        help="let passes recorded with ct.py run --suite-command (a command that does not name the "
                             "flow's test file) count toward READY, except for flows with a failure on record and flows "
                             "of a bug marked fixed")
    parser.add_argument("--accept-deployed-target", action="store_true",
                        help="let passes that ran against staging or production count toward READY; the gate does not "
                             "check which build answered there")
    parser.add_argument("--require-review", action="store_true",
                        help="READY also needs a current evidence review (ct-review.py) of this product and flows.yaml, "
                             "recorded by ct-review.py launch running a reviewer command, that lists what it examined")
    parser.add_argument("--accept-self-reported-review", action="store_true",
                        help="with --require-review, also count a review recorded by hand (ct-review.py record); it "
                             "must still list what it examined")
    args = parser.parse_args()
    if args.require_ready and args.stage != "evaluate":
        parser.error("--require-ready requires --stage evaluate")
    if args.require_review and args.stage != "evaluate":
        parser.error("--require-review requires --stage evaluate")
    def print(*values):
        if not args.json:
            builtins.print(*values)
    stage = STAGES.index(args.stage)
    listed_scope = args.scope == "listed"
    root = os.path.dirname(os.path.dirname(os.path.abspath(args.file)))

    try:
        with open(args.file, encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
    except (OSError, yaml.YAMLError) as exc:
        message = f"cannot read {args.file}: {exc}"
        builtins.print(json.dumps({"verdict": "CANNOT TELL", "errors": [message]}) if args.json else "ERROR " + message)
        sys.exit(1)

    if not isinstance(data, dict):
        message = "registry must be a YAML object"
        builtins.print(json.dumps({"verdict": "CANNOT TELL", "errors": [message]}) if args.json else "ERROR " + message)
        sys.exit(1)
    errors, warnings = [], []
    err, warn = errors.append, warnings.append

    # Reject malformed nested shapes before semantic validation; never silently drop entries.
    for key in ("product", "run"):
        if key in data and not isinstance(data[key], dict):
            err(f"{key} must be an object")
    for key in ("personas", "areas", "surfaces", "goals", "flows"):
        values = data.get(key, [])
        if not isinstance(values, list) or any(not isinstance(v, dict) for v in values):
            err(f"{key} must be a list of objects")
            continue
        for value in values:
            if not isinstance(value.get("id"), str):
                err(f"{key}: each id must be a string")
            for field in ("surfaces", "personas", "covers", "evidence"):
                if field in value and (not isinstance(value[field], list) or any(not isinstance(x, str) for x in value[field])):
                    err(f"{key}: {field} must be a list of strings")
            for field in ("goal", "persona", "priority", "variant", "status", "type", "source", "leads_to", "bug", "area", "test_file", "cases"):
                if field in value and value[field] is not None and not isinstance(value[field], str):
                    err(f"{key}: {field} must be a string")
            if "steps" in value and not isinstance(value["steps"], list):
                err(f"{key}: steps must be a list")
            if key == "flows" and value.get("target") is not None and value["target"] not in (*RUN_TARGETS, "code"):
                err(f"{key}: target must be one of code, {', '.join(RUN_TARGETS)}")
            if value.get("last_run") is not None:
                last = value["last_run"]
                if not isinstance(last, dict) or not isinstance(last.get("evidence", []), list) or any(not isinstance(x, str) for x in last.get("evidence", [])):
                    err(f"{key}: last_run must be an object with an evidence list")
                elif last.get("target") is not None and last["target"] not in RUN_TARGETS:
                    err(f"{key}: last_run.target must be one of {', '.join(RUN_TARGETS)}")
    if errors:
        builtins.print(json.dumps({"verdict": "CANNOT TELL", "errors": errors}) if args.json else "\n".join("ERROR " + e for e in errors))
        sys.exit(1)

    def items(key):
        value = data.get(key) or []
        if not isinstance(value, list):
            err(f"`{key}` must be a list")
            return []
        return [v for v in value if isinstance(v, dict)]

    def ids(key):
        seen = Counter(i.get("id") for i in items(key))
        for ident, count in seen.items():
            if ident is None:
                err(f"an entry in `{key}` has no id")
            elif count > 1:
                err(f"duplicate id {ident} in `{key}`")
        return {i for i in seen if i is not None}

    product = data.get("product") or {}
    if not product.get("purpose"):
        err("product.purpose is empty: write what the product is for before mapping it")
    if not product.get("intent_sources"):
        warn("product.intent_sources is empty: flows built from code alone miss features that were never built")
    run = data.get("run") or {}
    build_problem = build_spec_problem(data) if (listed_scope or build_declared(data)) else None
    if build_problem:
        # Without it no pass can show that a build of this source answered it (docs/build-provenance.md).
        err(build_problem)
    for field in ("boot", "base_url"):
        if not run.get(field):
            warn(f"run.{field} is empty (ct-preflight fills this in)")

    persona_ids, surface_ids = ids("personas"), ids("surfaces")
    goal_ids, flow_ids = ids("goals"), ids("flows")
    if not persona_ids:
        err("no personas")
    if not surface_ids and not listed_scope:  # listed scope judges flows only: surfaces come from discovery
        err("no surfaces")

    surfaces, flows = items("surfaces"), items("flows")

    # ---- surfaces ---------------------------------------------------------
    for s in surfaces:
        sid = s.get("id")
        if s.get("type") not in SURFACE_TYPES:
            err(f"{sid}: type `{s.get('type')}` is not one of {sorted(SURFACE_TYPES)}")
        if s.get("source") not in SOURCES:
            err(f"{sid}: source must be intent, code or both")
        for p in s.get("personas") or []:
            if p not in persona_ids:
                err(f"{sid}: unknown persona {p}")
        if s.get("type") in NEEDS_REACH and s.get("source") != "intent":
            reach = s.get("reach")
            if reach in (None, ""):
                err(f"{sid} ({s.get('name')}): `reach` is empty. Say how a user gets here by clicking, or `none`")
            elif str(reach).strip().lower() == "none":
                warn(f"{sid} ({s.get('name')}): no way in from the UI. Report it as a finding")
        # A nav item that was promised and is absent has nothing to lead to;
        # the "promised, not found" warning below covers it.
        if s.get("type") == "nav" and s.get("source") != "intent":
            target = s.get("leads_to")
            if target in (None, ""):
                err(f"{sid} ({s.get('name')}): nav item needs `leads_to` (a surface id, or `nowhere`)")
            elif target == "nowhere":
                warn(f"{sid} ({s.get('name')}): nav item leads nowhere. Report it as a finding")
            elif target not in surface_ids:
                err(f"{sid}: leads_to {target} is not a surface id")
        if s.get("source") == "intent":
            warn(f"{sid} ({s.get('name')}): promised in the intent, not found in the product")

    for area in ([] if listed_scope else items("areas")):
        if area.get("status") not in ("mapped", "tested", "excluded"):
            warn(f"area {area.get('id')} ({area.get('name')}) is not covered yet "
                 "(status pending); the verdict cannot be READY until it is")

    # ---- flows ------------------------------------------------------------
    if stage >= 1:
        if not flows:
            err("no flows")
        used = set()
        routes = defaultdict(list)
        variants = Counter()
        for f in flows:
            fid = f.get("id")
            if f.get("persona") not in persona_ids:
                err(f"{fid}: unknown persona {f.get('persona')}")
            if f.get("goal") not in goal_ids and not (listed_scope and f.get("goal") is None):
                err(f"{fid}: goal `{f.get('goal')}` is not in `goals`")
            if f.get("priority") not in PRIORITIES:
                err(f"{fid}: priority must be P0, P1 or P2")
            if f.get("variant") not in VARIANTS:
                err(f"{fid}: variant `{f.get('variant')}` is not one of {sorted(VARIANTS)}")
            if f.get("status") not in STATUSES:
                err(f"{fid}: status `{f.get('status')}` is not one of {sorted(STATUSES)}")
            if "draft" in f:
                err(f"{fid}: is a draft journey from an imported session (reported, not proven; docs/import.md). "
                    "Write its test, remove `draft:` and run it with ct.py run; a draft never counts")
            if not f.get("start"):
                err(f"{fid}: `start` is empty. Say where the user begins")
            steps = f.get("steps") or []
            if not steps:
                err(f"{fid}: no steps")
            for n, step in enumerate(steps, 1):
                if not isinstance(step, dict) or not step.get("do") or not step.get("see"):
                    err(f"{fid}: step {n} needs both `do` and `see`")
            for sid in f.get("surfaces") or []:
                if sid not in surface_ids:
                    err(f"{fid}: unknown surface {sid}")
                used.add(sid)
            routes[f.get("goal")].append(f)
            variants[f.get("variant")] += 1
            # Outcome probes (docs/outcome-checks.md): the runner's own validator, so a probe
            # ct.py run would refuse is an error here too.
            if f.get("probes") is not None:
                if ct_probe is None:
                    err(f"{fid}: declares probes but ct_probe.py is not installed next to ct-check.py; reinstall Clickthrough")
                else:
                    try:
                        ct_probe.validate(root, f)
                    except ct_probe.ProbeError as exc:
                        err(f"{fid}: {exc}")
            if f.get("priority") == "P0" and ct_probe is not None:
                probes = f.get("probes") if isinstance(f.get("probes"), list) else []
                backed = [p.get("backs") for p in probes if isinstance(p, dict)]
                unbacked = [c for c in ct_probe.claims(f) if not any(c == b for b in backed)]
                if unbacked:
                    warn(f"{fid}: P0 claims with no runner probe, so only the test says they happened: "
                         + "; ".join(str(c) for c in unbacked[:5]) + (" ..." if len(unbacked) > 5 else ""))

        for s in ([] if listed_scope else surfaces):  # whole-application coverage: not judged in listed scope
            if s.get("id") not in used and not s.get("excluded"):
                err(f"{s.get('id')} ({s.get('name')}) is in no flow. Add a flow, or set `excluded: <reason>`")
        for g in ([] if listed_scope else items("goals")):
            mine = routes.get(g.get("id"), [])
            if not mine:
                err(f"goal {g.get('id')} ({g.get('title')}) has no flow")
            elif not any(f.get("variant") in ("normal", "alternate", "empty") for f in mine):
                warn(f"goal {g.get('id')} ({g.get('title')}) has no flow where the user "
                     "simply succeeds (`normal`, `alternate` or `empty`)")
        missing = VARIANTS - set(variants) - {"alternate", "handoff"}
        if missing and not listed_scope:
            warn(f"no flow at all for variant(s): {', '.join(sorted(missing))}")

    # ---- tests ------------------------------------------------------------
    shallow = []  # P0 components / workflows with no ct-cases coverage
    if stage >= 2 and not listed_scope:
        deep_types = {"page", "form", "action", "endpoint", "mcp_tool", "cli"}
        p0_surfaces = {sid for f in flows if f.get("priority") == "P0" for sid in (f.get("surfaces") or [])}
        for s in surfaces:
            sid = s.get("id")
            if sid not in p0_surfaces or s.get("type") not in deep_types or s.get("excluded"):
                continue
            path = s.get("cases")
            unreadable = named_problem(root, path) if path else None
            if not path:
                shallow.append(sid)
            elif unreadable:
                shallow.append(sid)
                warn(f"{sid}: cases file does not exist: {path}" if unreadable == "missing"
                     else f"{sid}: cases file cannot be read inside the project: {unreadable}")
        if shallow:
            listing = ", ".join(str(x) for x in shallow[:20]) + (" ..." if len(shallow) > 20 else "")
            warn(f"{len(shallow)} P0 components have no `cases` file yet (ct-cases): {listing}")
    if stage >= 2:
        for f in flows:
            if f.get("status") in ("blocked", "likely_broken"):
                continue
            test_file = f.get("test_file")
            if not test_file and f.get("status") == "untested" and stage == 3:
                continue  # partial audits may be reported but cannot pass the release gate
            if not test_file and f.get("status") in ("pass", "fail") and receipt_source(root, f) == AGENT_REPORTED:
                continue  # a recorded walk has no test; its receipt is checked below
            unreadable = (named_problem(root, test_file) or runner_problem(root, test_file)) if test_file else None
            if not test_file:
                err(f"{f.get('id')}: {f.get('status')} but no test_file")
            elif unreadable:
                err(f"{f.get('id')}: test file does not exist: {test_file}" if unreadable == "missing"
                    else f"{f.get('id')}: test file cannot be read inside the project: {unreadable}")

    # ---- results ----------------------------------------------------------
    sources = {}  # flow id -> executed | agent_reported, for flows with a receipt
    unprobed = {}  # flow id -> why its declared probes do not back its pass
    untraced = {}  # flow id -> why its declared trace_rules do not back its pass (runner-run, like probes)
    overridden = {}  # flow id -> executed failing receipts on this product behind its agent-reported pass
    not_checked = {}  # flow id -> what its unchecked steps recorded: status fail, but nothing was observed to fail
    clock_only = {}  # case or coverage check id -> the flow that observed it with the browser clock only
    visual_flagged = {}  # passing flow -> the ct-visual.py options a passing comparison in it rests on
    targets = {}  # flow id -> environment.target of its receipt, for flows with a result
    stated_revisions = {}  # flow id -> environment.deployed_revision, as the caller of ct.py stated it; never verified
    build_unproven = {}  # passing flow id -> why its receipt does not show a build of this source answered it
    unbound = []  # flows whose executed receipt does not record the test helpers it ran with (an error, from evidence_errors)
    flaky = []  # executed passes of a flow that also failed on the same product and test (docs/flaky.md)
    command_unbound = {}  # flow id -> the command of its executed pass, which does not name the flow's test file
    refused_form = {}  # flow id -> why a command that names the flow's test file is not bound (an option, a shape)
    env_unbound = {}  # flow id -> why: its pass ran in an environment that can load other code before the test
    command_problem = set()  # flow ids whose recorded command itself (not a declared suite command) is not bound
    suite_commands = []  # executed passes run with --suite-command: the command names no test file, by declaration
    failed_on_record = set()  # flows with an executed failure on record that observed something (any product)
    walk_captures = {}  # sha256 of a capture -> agent-reported passes that list it (one picture, two walks: warned)
    revert_items = []  # executed flows whose current product matches executed failures of the same test (reverted_notes)
    ledger_cache = []
    support_now = support_digests(root, data) if stage >= 3 else ()

    def ledgered_failures():
        """Executed failures on record (live receipts plus the ct-history ledger), by project-relative path."""
        if not ledger_cache:
            try:
                ledger_cache.append({canonical_key(root, x["key"]): x for x in executed_failures(root)})
            except ValueError:
                ledger_cache.append({})  # reported where the history is compared with passes
        return ledger_cache[0]

    def ledgered_failure(flow):
        """The executed-failure record of a flow's current receipt, or {}, however last_run.result spells the
        path. A receipt relabelled not checked after the ledger recorded an observed failure stays a failure."""
        return ledgered_failures().get(canonical_key(root, (flow.get("last_run") or {}).get("result"))) or {}

    def same_test(receipt, failure):
        """Whether a failure on record ran the same test as a receipt: the same test file and the same shared
        helpers. A hash that is unknown on either side counts as the same, and so do two hashes of the content
        on disk (byte for byte, line endings included)."""
        receipt = receipt if isinstance(receipt, dict) else {}
        test_hash, support = receipt.get("test_sha256"), receipt.get("test_support_sha256")
        try:
            on_disk = content_digests(local_file(root, receipt.get("test_file"), nonempty=False))
        except (OSError, ValueError):
            on_disk = set()
        tests = {test_hash} | (on_disk if test_hash in on_disk else set())
        supports = {support} | (set(support_now) if support in support_now else set())
        return ((tests & set(failure["test_sha256s"]) or None in failure["test_sha256s"])
                and (not isinstance(support, str) or supports & set(failure["support_sha256s"])
                     or None in failure["support_sha256s"]))

    def observed_before(flow, receipt):
        """Other executed failures of the same flow, product and test that observed something: a later run
        whose steps could not run does not take their place."""
        own = canonical_key(root, (flow.get("last_run") or {}).get("result"))
        return sorted(key for key, x in ledgered_failures().items()
                      if key != own and x["flow_id"] == flow.get("id") and not x["unchecked"]
                      and x["product_sha256"] == receipt.get("product_sha256") and same_test(receipt, x))

    latest_build_current = None  # whether the latest ct.py build was made from this source (None: not asked)
    if stage >= 3:
        current = identity(root)
        support = support_digests(root, data)  # byte for byte, line endings included
        if listed_scope or build_declared(data):
            try:
                pointer = json.loads(local_file(root, CURRENT_BUILD).read_text())
                record = json.loads(local_file(root, pointer["record"]).read_text())
                latest_build_current = record.get("source_sha256") == current["product_sha256"]
            except (OSError, ValueError, KeyError, TypeError):
                latest_build_current = False  # no usable build recorded
        for f in flows:
            fid, status = f.get("id"), f.get("status")
            receipt = read_receipt(root, f) if status in ("pass", "fail") else None
            if status == "fail" and unchecked_reasons(root, receipt) is not None \
                    and ledgered_failure(f).get("ledger_not_checked") is not False:
                earlier = observed_before(f, receipt)
                if earlier:
                    # A rerun that observed nothing does not erase a failure it did not contradict.
                    warn(f"{fid}: the latest run could not run a step, but the same test observed a failure on the "
                         f"same product ({', '.join(earlier[:3])}); the flow stays failed until a run observes it")
                else:
                    # A step that could not run is not an observed failure (docs/quickstart.md): the flow is
                    # reported as not checked, needs no bug, and can never count as a pass.
                    not_checked[fid] = unchecked_reasons(root, receipt)
                    warn(f"{fid}: not checked, not failed: {'; '.join(not_checked[fid][:3])}. Nothing about the "
                         "product was observed; rerun it once the step can run")
            environment = receipt.get("environment") if receipt else None
            if isinstance(environment, dict) and environment.get("target"):
                # The receipt is bound to the fingerprint of this checkout, but only a local run is known to
                # have exercised it: a deployed target answers with whatever build is deployed there. Anything
                # but the string "local" counts as deployed (evidence_errors rejects values that are no target).
                ran_on = targets[fid] = environment["target"] if isinstance(environment["target"], str) else str(environment["target"])
                if environment.get("deployed_revision"):
                    stated_revisions[fid] = str(environment["deployed_revision"])
                if f.get("target") in RUN_TARGETS and f["target"] != ran_on:
                    err(f"{fid}: ran against {ran_on}, but the flow declares target: {f['target']}")
                if (f.get("last_run") or {}).get("target") not in (None, ran_on):
                    err(f"{fid}: result target does not match registry")
                if status == "pass" and ran_on != "local":
                    warn(f"{fid}: pass ran against {ran_on}, not this checkout"
                         + (f" (deployed revision {stated_revisions[fid]!r} as stated by whoever ran it; not verified)"
                            if fid in stated_revisions else "")
                         + ": the gate does not check which build answered there")
            if status == "pass" and receipt:
                listed = receipt.get("assertions")  # a malformed list is reported by evidence_errors
                flagged = [a for a in (listed if isinstance(listed, list) else []) if isinstance(a, dict)
                           and a.get("passed") is True and a.get("flag") == BROWSER_CLOCK_ONLY]
                if flagged:
                    warn(f"{fid}: {len(flagged)} passing observation(s) are flagged \"{BROWSER_CLOCK_ONLY}\": the server "
                         "clock was not moved, so a server-enforced outcome was not tested; they do not cover a case "
                         "or coverage check")
                options = [o for a in (listed if isinstance(listed, list) else []) for o in visual_flag_options(a) or ()]
                if options:
                    visual_flagged[fid] = list(dict.fromkeys(options))
            if status == "pass" and build_declared(data):
                why = build_receipt_problem(root, receipt)  # reported by evidence_errors below
                if why:
                    build_unproven[fid] = why
            if status in ("pass", "fail"):
                errors.extend(evidence_errors(root, f, current, data, support))
                sources[fid] = receipt_source(root, f)
                if sources[fid] == EXECUTED and (receipt or {}).get("test_support_sha256") is None:
                    unbound.append(fid)
                binding = None
                if status == "pass" and sources[fid] == EXECUTED and receipt:
                    # Computed from the recorded command, so receipts written before the runner checked it are
                    # judged the same way; a runner-recorded problem (such as an inherited variable that loads
                    # code) is kept. Only ct.py run --suite-command records the exception.
                    binding = command_binding(root, receipt.get("command"), receipt.get("test_file"),
                                              (receipt.get("ct_interpreter"),))
                    if binding is None and receipt.get("test_file_in_command") is False:
                        binding = receipt.get("binding_problem") if isinstance(receipt.get("binding_problem"), str) \
                            else "the runner recorded that the command does not run the test file"
                    if binding is None:
                        # Read again from the files as they are (the receipt binds their hashes): a Python file the
                        # import reading cannot read leaves the run unbound, also in a receipt an older runner wrote.
                        try:
                            binding = imports_text_problem(test_imports(root, receipt.get("test_file")))
                        except Exception as exc:  # a reading failure must not let the pass count
                            binding = f"the imports of {receipt.get('test_file')} could not be read ({exc})"
                    # What ct.py run inherited is checked on its own and first: --suite-command covers a command
                    # that names no test file, never an environment that loads other code before the test.
                    inherited = receipt.get("inherited_code_loading_env")
                    recorded = receipt.get("binding_problem")
                    if isinstance(recorded, str) and recorded.startswith(ENV_UNBOUND):
                        env_problem = recorded
                    elif inherited:
                        env_problem = (ENV_UNBOUND + (", ".join(str(v) for v in inherited) if isinstance(inherited, list)
                                                      else str(inherited)) + ", which can load other code before the test")
                    else:
                        env_problem = None
                    if env_problem is not None:
                        env_unbound[fid] = redact(env_problem)
                        command_unbound[fid] = redact(receipt.get("command"))
                        warn(f"{fid}: pass is not bound to its test: {env_unbound[fid]}; it does not show that test "
                             f"passed. Rerun it with those variables unset ({BINDING_DOC})")
                if binding is not None and not str(binding).startswith(ENV_UNBOUND):
                    if receipt.get("suite_command") is True:
                        suite_commands.append(fid)
                    else:
                        command_unbound[fid] = redact(receipt.get("command"))
                        command_problem.add(fid)
                        if command_names_file(root, receipt.get("command"), receipt.get("test_file")):
                            refused_form[fid] = redact(binding)
                            warn(f"{fid}: pass ran {command_unbound[fid]!r}, which names the flow's test file "
                                 f"{receipt.get('test_file')} in a form the gate does not bind ({redact(binding)}); it "
                                 f"does not show that test passed. Change "
                                 + binding_change(binding)
                                 + f" as that says ({BINDING_DOC})")
                        else:
                            warn(f"{fid}: pass ran {command_unbound[fid]!r}, which does not name the flow's test file "
                                 f"{receipt.get('test_file')} in a form the gate binds ({redact(binding)}); it does not "
                                 f"show that test passed. The accepted command shapes are in {BINDING_DOC}")
            if status == "pass" and sources.get(fid) == AGENT_REPORTED and receipt:
                if receipt.get("walk_binding") is None:
                    warn(f"{fid}: walk not bound to the flow's steps: it was recorded before ct.py record asked for "
                         "flow_step on each observation step and a capture on each passing assertion, so a reviewer "
                         "cannot match what it observed to a picture; record the walk again (docs/native-evidence.md)")
                for artifact in receipt.get("artifacts") if isinstance(receipt.get("artifacts"), list) else []:
                    if isinstance(artifact, dict) and isinstance(artifact.get("sha256"), str) \
                            and os.path.splitext(str(artifact.get("path")))[1].lower() in CAPTURE_TYPES:
                        walk_captures.setdefault(artifact["sha256"], []).append(fid)
            if trace_rules_problem(f):
                err(trace_rules_problem(f))
            elif status == "pass" and f.get(TRACE_RULES):
                reason = trace_rules_outcome(root, f, receipt)
                if reason:
                    untraced[fid] = reason
                    warn(f"{fid}: pass not verified by its runner-checked trace rules: {reason}")
            if status == "pass" and isinstance(f.get("probes"), list) and f["probes"]:
                reason, notes = probe_outcome(root, f)
                warnings.extend(notes)
                if reason:
                    unprobed[fid] = reason
                    warn(f"{fid}: pass not verified by its runner probes: {reason}")
            last = f.get("last_run") or {}
            evidence = last.get("evidence") or []
            if isinstance(evidence, str):
                evidence = [evidence]
            if status == "pass" and not evidence:
                err(f"{fid}: status is pass with no evidence. Use `unverified`")
            gone = [str(p) for p in evidence if not os.path.exists(os.path.join(root, str(p)))]
            if gone and status == "pass":
                err(f"{fid}: pass, but evidence not found (paths are relative to the "
                    f"project root): {', '.join(gone)}")
            elif gone:
                warn(f"{fid}: evidence not found (paths are relative to the project "
                     f"root): {', '.join(gone)}")
            if status in ("pass", "fail") and not last.get("commit"):
                err(f"{fid}: {status} without last_run.commit")
            if status == "likely_broken" and f.get("confidence") not in CONFIDENCE:
                err(f"{fid}: likely_broken needs `confidence: high | medium | low`")
            if status in ("fail", "blocked", "likely_broken") and fid not in not_checked:
                if not isinstance(f.get("failure_class"), str) or f["failure_class"] not in CLASSES:
                    err(f"{fid}: {status} needs a failure_class from {sorted(CLASSES)}")
                if not f.get("finding"):
                    err(f"{fid}: {status} needs a one-line `finding`")
        # An agent's walk must not paper over an executed failure: a pass recorded with ct.py record
        # does not count when a test of the same flow failed on this same product, even if that run
        # was since pruned (the ct-history ledger keeps it). Matched by flow id and product content,
        # not time and not the flow definition: no approval pins preconditions or steps, so editing
        # them must not free the pass.
        for content, walked in walk_captures.items():
            if len(set(walked)) > 1:
                warn(f"the agent-reported passes of {', '.join(sorted(set(walked)))} rest on the same capture "
                     f"(sha256 {content[:12]}): one picture cannot show two different walks")
        passing = [f for f in flows if f.get("status") == "pass" and sources.get(f.get("id")) in (EXECUTED, AGENT_REPORTED)]
        if passing:
            try:
                failures = executed_failures(root)
            except ValueError as exc:
                err(f"cannot read the run history to compare passes with executed failures: {exc}")
                failures = []
            failed_on_record = {x["flow_id"] for x in failures if not x["unchecked"]}
            for f in passing:
                fid = f.get("id")
                own = canonical_key(root, (f.get("last_run") or {}).get("result"))
                if sources[fid] == EXECUTED and any(x["flow_id"] == fid and canonical_key(root, x["key"]) == own
                                                    for x in failures):
                    # One receipt cannot be both outcomes: the history (or its own assertions.json) says it failed.
                    err(f"{fid}: its receipt {own} reads as a pass, but the run history or the assertions its test "
                        "wrote record it as a failure; rerun the flow")
                    continue
                matched = [x for x in failures if x["flow_id"] == fid and x["product_sha256"] == current["product_sha256"]]
                if sources[fid] == EXECUTED:
                    # The product this flow is back on failed before: said once a fixed bug's flow is involved
                    # (reverted_notes), whether or not the pass on record is still current.
                    passing_receipt = read_receipt(root, f) or {}
                    back_on = [x["key"] for x in matched if not x["unchecked"] and same_test(passing_receipt, x)]
                    if back_on:
                        revert_items.append({"flow": fid, "failed_in": back_on})
                if not matched:
                    continue
                for x in matched:
                    # A failing receipt that stopped validating still counts: say so, since it was changed.
                    if x["problems"]:
                        warn(f"{fid}: executed failing receipt {x['key']} no longer validates "
                             f"({'; '.join(x['problems'][:3])}); it still counts as a failure on this product")
                if sources[fid] == AGENT_REPORTED:
                    # A run whose steps could not run observed nothing, so it does not outweigh a walk.
                    seen = [x["key"] for x in matched if not x["unchecked"]]
                    if seen:
                        overridden[fid] = seen
                        warn(f"{fid}: agent-reported pass, but an executed test of this flow failed on the same "
                             f"product ({', '.join(seen[:3])}); the pass does not count. Fix the product or the test "
                             "and rerun it")
                    continue
                # Same product and same test, two outcomes: flaky. The same test is the same test file and
                # the same shared helpers: a test bug fixed in a helper is a changed test, which a person
                # approves (ct-approve.py test), not a flaky one. A failing receipt that only says a step
                # could not run observed nothing, so it is not one of the outcomes; one whose test or helper
                # hash is unknown is treated as the same test. Once the ledger holds the failure, its record
                # decides whether steps could not run, so editing the receipt afterwards does not remove it.
                passing = read_receipt(root, f) or {}
                # Flaky means two outcomes on one product: the product the pass ran on, never a pass on another one.
                if passing.get("product_sha256") != current["product_sha256"]:
                    continue
                failed_in, observed = [], []
                for x in matched:
                    # executed_failures decides "observed nothing" by ct-history.py unchecked, the rule every
                    # history reader of the gate uses.
                    if x["unchecked"]:
                        continue
                    observed.append(x["key"])
                    if same_test(passing, x):
                        failed_in.append(x["key"])
                if failed_in:
                    flaky.append({"flow": fid, "priority": f.get("priority"), "failed_in": failed_in,
                                  "passed_in": (f.get("last_run") or {}).get("result")})
                elif observed:
                    warn(f"{fid}: passed after failing on the same product ({', '.join(observed[:3])}): "
                         "rerun with ct-repeat to tell a flaky test from a fix")

    # ---- priority discipline --------------------------------------------
    if stage >= 1 and len(flows) >= 20:
        p0_share = sum(1 for f in flows if f.get("priority") == "P0") / len(flows)
        if p0_share > 0.30:
            warn(f"{p0_share:.0%} of flows are P0: P0 is for the core job, sign-in, money, other tenants' "
                 "data, permissions and data loss; re-rank (ct-catalog section 4) so the worst bugs are found first")

    # ---- bug register -----------------------------------------------------
    bugs_path = os.path.join(root, ".clickthrough", "bugs.yaml")
    bug_list = []
    came_back = {}  # bug id -> sentence: marked fixed, failed again after the run that proved the fix
    way_out, fixed_again, excused = {}, set(), {}
    unseen_fixes = []  # serious bugs found by running, fixed with no failing run on record, accepted by a person
    walked_fixes = []  # serious bugs found by running whose fix is proven only against an agent-reported failure
    downgrades = []  # ct-history.py severity_downgrades: severities lowered below blocking since a ledger snapshot
    if stage >= 3:
        failing = [f for f in flows if f.get("status") in ("fail", "likely_broken") and f.get("id") not in not_checked]
        if os.path.exists(bugs_path):
            try:
                bug_list = (yaml.safe_load(open(bugs_path, encoding="utf-8")) or {}).get("bugs") or []
                if not isinstance(bug_list, list) or any(not isinstance(b, dict) for b in bug_list):
                    raise ValueError("bugs must be a list of objects")
            except (yaml.YAMLError, ValueError, AttributeError, OSError) as exc:
                bug_list = []
                err(f".clickthrough/bugs.yaml is not valid YAML: {exc}")
            bug_ids = set()
            for b in bug_list:
                if not isinstance(b.get("flows", []), list) or any(not isinstance(f, str) for f in b.get("flows", [])):
                    err("bug flows must be a list of ids")
                    b["flows"] = []
                if not isinstance(b.get("proof", []), list) or any(not isinstance(f, str) for f in b.get("proof", [])):
                    err("bug proof must be a list of relative paths")
                    b["proof"] = []
                if not isinstance(b.get("id"), str) or b["id"] in bug_ids:
                    err("bug ids must be unique strings")
                    if not isinstance(b.get("id"), str):
                        b["id"] = repr(b.get("id"))  # reported above; a list or mapping is no key for the checks below
                else:
                    bug_ids.add(b["id"])
            ledger_fails = ledger_failures(root, load_history())

            def ledger_failure_of(bug):
                return next((ledger_fails[f] for f in bug.get("flows") or [] if f in ledger_fails), None)
            # A severity lowered below blocking since a ledger snapshot recorded it as blocking: the bug is judged at
            # the recorded severity (fix proof, duplicates), also when the same edit marks it fixed or duplicate.
            downgrades = load_history().severity_downgrades(Path(root), bug_list)
            recorded_severity = {d["bug"]: d["from"] for d in downgrades}

            def severity_of(bug):
                return recorded_severity.get(bug.get("id"), bug.get("severity"))
            approvals_now = load_history().read_approvals(root)
            excused = load_history().excused_receipts(approvals_now)
            came_back, way_out, fixed_again = fixed_bugs_back(root, bug_list, approvals_now)
            for b in bug_list:
                if not isinstance(b, dict):
                    continue
                if b.get("severity") not in ("critical", "high", "medium", "low"):
                    err(f"bug {b.get('id')}: severity must be critical, high, medium or low")
                if b.get("status") not in ("open", "fixed", "wont_fix", "duplicate"):
                    err(f"bug {b.get('id')}: status must be open, fixed, wont_fix or duplicate")
                if "draft" in b:
                    err(f"bug {b.get('id')}: is a draft bug from an imported session (reported, not proven; "
                        "docs/import.md). Reproduce it with a run, then record it with how_known: ran and no `draft:`")
                if not b.get("title"):
                    err(f"bug {b.get('id')}: needs a title (what a user or attacker experiences)")
                if b.get("status") == "fixed":
                    fixed = b.get("fixed_in")
                    if not isinstance(fixed, dict) or not fixed.get("commit") or not fixed.get("run"):
                        err(f"bug {b.get('id')}: fixed needs fixed_in (commit and the run that proved it)")
                    elif severity_of(b) in ("critical", "high"):
                        # A serious bug is closed by an executed pass of a flow that shows the fix, in the
                        # named run, not by declaration (D2-6). The run may be pruned if the ledger kept it.
                        if not (b.get("flows") or []):
                            err(f"bug {b.get('id')}: a {severity_of(b)} bug marked fixed lists no flow; add the "
                                "flow that proves the fix to flows.yaml and to the bug's `flows`, run it, and "
                                "name that run in fixed_in.run")
                        found = b.get("found_in") if isinstance(b.get("found_in"), dict) else {}
                        unseen = approvals_now.get(UNSEEN_FAILURE)
                        unseen = unseen_failure_acceptance(unseen.get(b.get("id")) if isinstance(unseen, dict)
                                                           else None, fixed.get("run"))
                        ran_because = found_by_running(root, b)
                        problem, note = fix_proof_problem(root, b.get("flows") or [], fixed.get("run"),
                                                          args.accept_agent_reported, excused,
                                                          b.get("id") in fixed_again, found.get("run"),
                                                          ran_because, unseen)
                        if note:
                            warn(f"bug {b.get('id')}: {note}")
                            if unseen and not problem and UNSEEN_NOTE in note:
                                unseen_fixes.append(dict(unseen, bug=b.get("id"), run=fixed.get("run")))
                            if ran_because and not problem and AGENT_ONLY_NOTE in note:
                                # Found by running, but no executed test was seen failing: READY says so.
                                walked_fixes.append({"bug": b.get("id"), "run": fixed.get("run"),
                                                     "found_by_running": ran_because})
                        if problem and b.get("id") not in came_back:
                            err(f"bug {b.get('id')}: fixed_in.run {fixed.get('run')!r} {problem}")
                if b.get("status") == "fixed":
                    # The flows of a fixed bug and their tests are its regression check (docs/history.md):
                    # dropping them must not go unnoticed. A serious bug with no flow is reported above.
                    by_flow = {f.get("id"): f for f in flows}
                    kept = [by_flow[fid] for fid in b.get("flows") or [] if fid in by_flow]
                    gaps = [] if b.get("flows") else ["it lists no flow"]
                    for f in kept:
                        # A fixed bug's test must be a file (a folder is a gap), read as the gate reads it.
                        unreadable = named_problem(root, f["test_file"], need_file=True) if f.get("test_file") else None
                        if not f.get("test_file"):
                            gaps.append(f"{f.get('id')} has no test_file")
                        elif unreadable:
                            gaps.append(f"{f.get('id')} test file does not exist: {f['test_file']}" if unreadable == "missing"
                                        else f"{f.get('id')} test file cannot be read inside the project: {unreadable}")
                    if gaps and not (severity_of(b) in ("critical", "high") and not b.get("flows")):
                        # A bug only read or traced had no test before the fix, so there it is a warning.
                        (err if b.get("how_known") == "ran" else warn)(
                            f"bug {b.get('id')}: fixed, but has no regression test ({'; '.join(gaps)}): keep its flow and test")
                    for f in kept:
                        if f.get("status") != "pass":
                            warn(f"bug {b.get('id')}: fixed, but its flow {f.get('id')} is {f.get('status')}, not pass")
                if b.get("status") == "duplicate" and (not isinstance(b.get("duplicate_of"), str)
                                                       or b.get("duplicate_of") not in bug_ids
                                                       or b.get("duplicate_of") == b.get("id")):
                    err(f"bug {b.get('id')}: duplicate needs a different registered duplicate_of")
                elif b.get("status") == "duplicate":
                    # A duplicate leaves the verdict, so it must point at a bug that stays in it and is
                    # at least as severe: otherwise marking bugs duplicate removes them with no run behind it.
                    other = next(x for x in bug_list if x.get("id") == b["duplicate_of"])
                    if other.get("status") == "duplicate":
                        end, seen = other, {b.get("id")}
                        while end is not None and end.get("status") == "duplicate" and end.get("id") not in seen:
                            seen.add(end.get("id"))
                            end = next((x for x in bug_list if x.get("id") == end.get("duplicate_of")), None)
                        loop = end is None or end.get("status") == "duplicate"
                        err(f"bug {b.get('id')}: duplicate_of {other.get('id')} is itself marked duplicate; "
                            + ("the duplicates point at each other, so none of them is left open"
                               if loop else f"name the bug it duplicates ({end.get('id')})"))
                    elif other.get("status") not in ("open", "wont_fix"):
                        # A fixed bug has left the verdict already, so a duplicate of it would leave with no run
                        # behind it. If it came back, reopen the bug (or mark this one open) instead.
                        err(f"bug {b.get('id')}: duplicate_of {other.get('id')} is {other.get('status')}, so this bug "
                            "would leave the verdict with nothing open; a duplicate must point at an open or wont_fix bug "
                            f"(reopen {other.get('id')}, or keep {b.get('id')} open)")
                    elif (severity_of(b) in SEVERITIES and other.get("severity") in SEVERITIES
                          and SEVERITIES.index(severity_of(b)) < SEVERITIES.index(other["severity"])):
                        err(f"bug {b.get('id')}: a {severity_of(b)} bug cannot be a duplicate of {other['severity']} bug "
                            f"{other.get('id')}; raise the severity of {other.get('id')} instead"
                            + (f" (a ledger snapshot recorded {b.get('id')} as {severity_of(b)}; it is "
                               f"{b.get('severity')} in bugs.yaml)" if severity_of(b) != b.get("severity") else ""))
                listed = [f for f in flows if f.get("id") in (b.get("flows") or [])]
                if b.get("status") == "open" and listed and len(listed) == len(set(b["flows"])) \
                        and all(f.get("status") == "pass" for f in listed):
                    warn(f"bug {b.get('id')}: open, but every flow it lists passes ({', '.join(sorted(set(b['flows'])))}): "
                         "record the fix (fixed_in) or list a flow that reproduces it")
                for fid in b.get("flows") or []:
                    if fid not in flow_ids:
                        err(f"bug {b.get('id')}: flow {fid} is not in flows.yaml")
                if b.get("how_known") not in ("ran", "traced", "read"):
                    err(f"bug {b.get('id')}: how_known must be ran, traced or read")
                elif b.get("how_known") in ("traced", "read") and b.get("status") == "open":
                    if not b.get("where"):
                        err(f"bug {b.get('id')}: {b.get('how_known')} needs `where` (file and line)")
                    if b.get("confidence") not in ("high", "medium", "low"):
                        err(f"bug {b.get('id')}: {b.get('how_known')} needs confidence: high, medium or low")
                if b.get("how_known") == "ran" and b.get("status") in ("open", "fixed"):
                    proof = [str(x) for x in (b.get("proof") or [])]
                    present, empty = [], []
                    for x in proof:
                        try:
                            local_file(root, x)
                            present.append(x)
                        except ValueError as exc:
                            if str(exc).startswith("empty file"):
                                empty.append(x)
                    if empty:
                        err(f"bug {b.get('id')}: proof file is empty: {', '.join(empty)}; record the video, trace or "
                            "transcript again")
                    missing = [x for x in proof if x not in present and x not in empty]
                    # .clickthrough/proof/ is Git-ignored (it may hold personal data), so a clone has none of it.
                    # The committed ledger's record of an executed failure of the bug's flow stands in for it.
                    ledgered = missing and ledger_failure_of(b)
                    if ledgered:
                        warn(f"bug {b.get('id')}: its proof files are not in this checkout ({', '.join(missing)}); "
                             f"the failing run recorded in {LEDGER} ({ledgered}) stands in for them")
                    elif empty and not missing:
                        pass  # reported above
                    elif not present and not empty:
                        err(f"bug {b.get('id')}: found by running but has no proof file; the verifier records "
                            "a video and trace (screens) or a transcript (API, CLI) in .clickthrough/proof/. That folder "
                            "is not committed, so a clone needs the ledger instead: run ct-history.py snapshot and "
                            f"commit {LEDGER}, whose record of the failing run then stands in for the proof")
                    elif missing:
                        err(f"bug {b.get('id')}: proof file missing: " + ", ".join(missing))
                    recording = (".webm", ".mp4", ".mov", ".gif", ".cast", ".zip", ".txt", ".har", ".log", ".json")
                    if present and not any(x.lower().endswith(recording) for x in present):
                        warn(f"bug {b.get('id')}: proof has no recording (video, trace or transcript), "
                             "only images")
            for f in failing:
                if not f.get("bug"):
                    err(f"{f.get('id')}: {f.get('status')} but names no bug; add it to .clickthrough/bugs.yaml")
                elif f.get("bug") not in bug_ids:
                    err(f"{f.get('id')}: bug {f.get('bug')} is not in .clickthrough/bugs.yaml")
                else:
                    bug = next(b for b in bug_list if b.get("id") == f["bug"])
                    if bug.get("id") not in came_back and (bug.get("status") not in ("open", "wont_fix")
                                                            or f["id"] not in bug.get("flows", [])):
                        err(f"{f['id']}: failing flow must reference an unresolved bug that lists this flow")
        elif failing:
            err(f"{len(failing)} failing flows but no .clickthrough/bugs.yaml: list every bug once there")

    # ---- protected gate: a fixed bug back, a changed regression test, a rewritten ledger ----
    tests_changed, gone, damaged = [], [], []
    vanished = {"bugs": [], "flows": []}
    if stage >= 3:
        for line in ([came_back[k] for k in sorted(came_back)] + [way_out[k] for k in sorted(way_out)]
                     + reverted_notes(root, revert_items, bug_list)):
            warn(line)
        gone = missing_attempts(root, load_history())
        damaged = ledger_damage(root)
        for line in damaged:
            warn(f"{LEDGER} {line}: what it recorded cannot be read, so a failure it held may be hidden")
        for key in gone:
            warn(f"{key} is listed in its run.json but is gone or spoiled, and the ledger has no record of it: a "
                 "receipt deleted or changed before ct-history.py snapshot leaves no trace of what it showed")
        try:
            pinned = load_approvals(root)
        except (OSError, ValueError, yaml.YAMLError):
            pinned = {}  # reported with the other approvals below
        tests_changed, notes = regression_tests_changed(root, bug_list, flows, pinned, support)
        for line in notes:
            warn(line)
        for d in downgrades:
            warn(f"bug {d['bug']} is {d['to']} in bugs.yaml, but the ledger snapshot of {d['recorded_at']} recorded it "
                 f"as {d['from']}: lowering it below blocking lets READY through, so the verdict names it"
                 + (f"; marked {d['status']}, it is judged as {d['from']}" if d["status"] in ("fixed", "duplicate")
                    else ""))
        vanished = load_history().vanished_records(Path(root), [b for b in bug_list if isinstance(b, dict)],
                                                   {f.get("id") for f in flows}, history_facts(load_history(), root))
        for v in vanished["bugs"]:
            warn(f"bug {v['bug']} is not in bugs.yaml, but the ledger snapshot of {v['recorded_at']} recorded it as "
                 f"{v['severity']} ({v['status']}): deleting or re-filing a blocking bug lets READY through, so the "
                 "verdict names it")
        for v in vanished["flows"]:
            warn(f"flow {v['flow']} is not in flows.yaml, but its test failed in run {v['run']}: removing or renaming "
                 "a flow with a failure on record drops what held it, so the verdict names it")
        problem = ledger_rewritten(root)
        if problem:
            err(problem)

    # ---- workflows must be mapped before testing -------------------------
    if stage >= 1 and flows and not listed_scope:
        p0_goal_ids = {f.get("goal") for f in flows if f.get("priority") == "P0"}
        for g in items("goals"):
            gid = g.get("id")
            if gid not in p0_goal_ids:
                continue
            card = g.get("cases")
            unreadable = named_problem(root, card) if card else None
            if not card:
                err(f"goal {gid} ({g.get('title')}): P0 workflow has no workflow card; map it "
                    "(ct-catalog section 3) before testing")
            elif unreadable:
                err(f"goal {gid}: workflow card does not exist: {card}" if unreadable == "missing"
                    else f"goal {gid}: workflow card cannot be read inside the project: {unreadable}")

    # ---- coverage against the code map ----------------------------------
    uncovered = []
    stale_covers = []  # covers patterns of code-backed surfaces that match nothing any more
    inv_path = os.path.join(root, ".clickthrough", "inventory.json")
    if stage >= 1 and not listed_scope and os.path.exists(inv_path):
        inventory_read = False
        try:
            inventory_doc = json.load(open(inv_path, encoding="utf-8"))
            inventory = inventory_doc["items"]
            if not isinstance(inventory, list) or any(not isinstance(i, dict) for i in inventory):
                raise ValueError("items must be a list of objects")
            if stage >= 3:
                if inventory_doc.get("product_sha256") != current["product_sha256"]:
                    # The fingerprint is byte for byte, so a checkout that differs only in line endings (Git's
                    # core.autocrlf) is another product: a rerun alone does not clear this.
                    err("inventory is stale or has no product fingerprint; regenerate it (a checkout whose line "
                        "endings differ from the one it was generated in, such as one Git converts with "
                        "core.autocrlf, reads as a changed product too, and one committed inventory matches only one "
                        "kind of line endings: add a .gitattributes rule such as `* text=auto eol=lf`, run "
                        "`git add --renormalize .` and commit, check every file out again with no uncommitted "
                        "changes (`git rm --cached -r -q . && git reset --hard`), then regenerate and reconcile the "
                        "inventory once and rerun the flows)")
                elif inventory_scanner_differs(inventory_doc):
                    err("inventory was generated by another version of ct-inventory.py, which may miss entry points "
                        "this one finds; regenerate it with ct-inventory.py --json --out .clickthrough/inventory.json, "
                        "then reconcile any changed entry points and record the review again")
                missing = ct_traffic.unrecorded(root, inventory_doc)
                if missing:
                    # Captured traffic is a source of entry points like the code (docs/api-from-traffic.md).
                    err("inventory is stale: " + ct_traffic.stale_message(missing))
                # The review pins the entry points it reviewed (items_sha256 over the saved items, recomputed
                # here), so an edit that adds or removes none keeps it current. A legacy review pins the product.
                review = data.get("inventory_review") or {}
                record = ("record it with ct-approve.py inventory --by <reviewer> --notes <what was reconciled>")
                if not isinstance(review, dict) or not review.get("reviewer") or not review.get("notes"):
                    err(f"inventory needs an independent reconciliation: {record}")
                elif review.get("items_sha256"):
                    reviewed, count = inventory_digest(inventory, inventory_doc.get("diagnostics") or [])
                    if review["items_sha256"] != reviewed:
                        err(f"inventory review is stale: entry points changed since the review ({count} now, "
                            f"{review.get('items_count', '?')} reviewed); reconcile the regenerated inventory and "
                            "record it with ct-approve.py inventory")
                elif review.get("product_sha256") != current["product_sha256"]:
                    err(f"inventory needs an independent reconciliation: {record}")
            inventory_read = True
        except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
            inventory = []
            err(f".clickthrough/inventory.json could not be read: {exc}")
        patterns = []
        for s in surfaces:
            blanket = []
            patterns += surface_patterns(s, blanket)
            for value in blanket:
                err(f"{s.get('id')}: blanket covers pattern is not coverage: {value}")

        # The reverse question: a `covers` entry that matches no code-map item and no product file is left
        # over from code that moved or was deleted. `location` is free text for nav and messages: not checked.
        if inventory_read:
            files = product_files(root)
            for s in surfaces:
                if s.get("excluded") or s.get("source") not in ("code", "both"):
                    continue
                for pat in surface_patterns({"covers": s.get("covers")}):
                    if any(item_pattern(item, [pat]) for item in inventory) \
                            or any(match_pattern(name, [pat]) or name.startswith(pat + "/") for name in files):
                        continue
                    stale_covers.append({"surface": s.get("id"), "pattern": pat})
                    warn(f'{s.get("id")}: covers "{pat}" matches nothing in the code map or the product files; '
                         "update covers or retire the surface")

        kinds = {"page", "route", "cli", "mcp_tool", "job", "webhook"}
        for item in inventory:
            if not isinstance(item.get("kind"), str):
                err(f"inventory.json: an item's kind is not text ({item.get('kind')!r}); regenerate the code map")
            elif item["kind"] in kinds and not item.get("test") and not item_pattern(item, patterns):
                uncovered.append(item)
        if uncovered:
            by_kind = Counter(i["kind"] for i in uncovered)
            summary = ", ".join(f"{k} {v}" for k, v in sorted(by_kind.items()))
            listing = "; ".join(f"{i['kind']} {i['what']} ({i['where']})" for i in uncovered[:15])
            more = f" ... and {len(uncovered) - 15} more" if len(uncovered) > 15 else ""
            err(f"{len(uncovered)} entry points in the code map belong to no surface ({summary}). "
                f"Add surfaces (use `covers:` globs to group), or a surface with `excluded:` and a "
                f"reason: {listing}{more}")
    elif stage >= 1 and not listed_scope:
        err("no .clickthrough/inventory.json: run ct-inventory.py --json --out .clickthrough/inventory.json "
             "so coverage can be checked against the code")

    matrix_open = []
    if stage >= 3:
        if not listed_scope:  # the coverage matrix is whole-application coverage: not judged in listed scope
            try:
                matrix = yaml.safe_load(local_file(root, ".clickthrough/coverage.yaml").read_text())
                checks = matrix["checks"]
                if not isinstance(checks, list) or any(not isinstance(c, dict) for c in checks):
                    raise ValueError("checks must be a list of objects")
                categories = {c.get("category") for c in checks}
                if set(CATEGORIES) - categories:
                    err("coverage categories missing: " + ", ".join(sorted(set(CATEGORIES) - categories)))
                seen_checks = set()
                by_id = {f["id"]: f for f in flows}
                for c in checks:
                    cid = c.get("id")
                    if not isinstance(cid, str) or cid in seen_checks:
                        raise ValueError("coverage check ids must be unique strings")
                    seen_checks.add(cid)
                    if c.get("category") not in CATEGORIES:
                        err(f"{cid}: unknown coverage category")
                    status = c.get("status")
                    if status not in ("pass", "fail", "blocked", "untested", "not_applicable"):
                        err(f"{cid}: invalid coverage status")
                    if status in ("blocked", "not_applicable") and not c.get("reason"):
                        err(f"{cid}: {status} needs a reason")
                    refs = c.get("flows") or []
                    if not isinstance(refs, list) or any(not isinstance(f, str) or f not in by_id for f in refs):
                        err(f"{cid}: coverage names unknown flows")
                        continue
                    if c.get("category") == "external_services" and status == "pass":
                        if c.get("verification") not in ("sandbox", "real"):
                            err(f"{cid}: external service readiness needs verification: sandbox or real; a double is contract evidence only")
                    if status in ("pass", "fail"):
                        if not refs or not c.get("expected"):
                            err(f"{cid}: executed coverage needs flows and expected outcome")
                        elif status == "pass" and any(by_id[f].get("status") != "pass" for f in refs):
                            err(f"{cid}: coverage pass refers to an unpassed flow")
                        elif status == "pass":
                            for fid in refs:
                                # An unreadable receipt is reported by evidence_errors; here it observed nothing.
                                seen = observation((read_receipt(root, by_id[fid]) or {}).get("assertions"), "check_ids", cid)
                                if seen == "clock":
                                    clock_only[cid] = fid
                                elif not seen:
                                    err(f"{cid}: {fid} has no passing observation for this coverage check")
                        elif status == "fail" and not any(by_id[f].get("status") == "fail" for f in refs):
                            err(f"{cid}: coverage failure has no failed flow")
                    if status != "not_applicable" and status != "pass":
                        matrix_open.append(cid)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as exc:
                err(f"invalid coverage.yaml: {exc}")
        p0_sids = {sid for f in flows if f.get("priority") == "P0" for sid in f.get("surfaces", [])}
        p0_gids = {f.get("goal") for f in flows if f.get("priority") == "P0" and isinstance(f.get("goal"), str)}
        for entity in surfaces + items("goals"):
            if entity["id"] not in p0_sids | p0_gids or entity.get("excluded"):
                continue
            try:
                card = read_card(root, entity.get("cases"))
                if card.get("id") != entity["id"] or not card["cases"]:
                    raise ValueError("use a structured YAML card with id and nonempty cases")
                case_ids = set()
                for case in card["cases"]:
                    if not isinstance(case, dict) or not isinstance(case.get("id"), str) or case["id"] in case_ids:
                        raise ValueError("case ids must be unique strings")
                    case_ids.add(case["id"])
                    if not isinstance(case, dict) or not case.get("id") or not case.get("expectation") or case.get("flow") not in flow_ids:
                        raise ValueError("each case needs id, expectation and a registered flow")
                    f = next(f for f in flows if f["id"] == case["flow"])
                    if entity["id"] not in f.get("surfaces", []) and entity["id"] != f.get("goal"):
                        raise ValueError("case flow does not cover this component/workflow")
                    if f.get("status") != "pass":
                        matrix_open.append(case["id"])
                    else:
                        seen = observation((read_receipt(root, f) or {}).get("assertions"), "case_ids", case["id"])
                        if seen == "clock":
                            clock_only[case["id"]] = f["id"]
                        elif not seen:
                            err(f"{entity['id']}: case {case['id']} has no passing observation in its flow receipt")
            except (OSError, ValueError, TypeError, AttributeError, yaml.YAMLError) as exc:
                err(f"{entity['id']}: invalid case card: {exc}")

    # ---- approved expectations (docs/approved-rules.md) ------------------
    # An expectation counts as approved only when its pin in APPROVALS matches.
    # This check never writes: approving is ct-approve.py, run for a named person.
    unapproved, unapproved_p0, assumed = [], [], []
    source_changed, source_unpinned = [], 0  # approved cases whose cited document changed; pins that record none
    approvals = {}
    if stage >= 1:
        try:
            approvals = load_approvals(root)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            err(f"{APPROVALS} cannot be read: {exc}")
        pins = approvals.get("cases") or {}
        flow_priority = {f.get("id"): f.get("priority") for f in flows}
        p0_entities = {x for f in flows if f.get("priority") == "P0" for x in list(f.get("surfaces") or []) + [f.get("goal")]}
        found = set()
        cards, problems = load_cards(root, data)
        for path, who, reason in problems:
            p0_owners = [str(x) for x in who if x is not None and x in p0_entities]
            if p0_owners:
                err(f"case card {path} of P0 {', '.join(p0_owners)} cannot be read, so its expectations cannot be "
                    f"checked for approval: {reason}")
            else:
                warn(f"case card {path} cannot be read; its expectations are not checked for approval: {reason}")
        unapproved_flows = {}
        for path, card in cards:
            for case in card["cases"]:
                if not isinstance(case, dict) or not isinstance(case.get("id"), str):
                    continue  # the card check reports malformed cases
                cid = case["id"]
                found.add(cid)
                pin = pins.get(cid)
                if isinstance(pin, dict) and pin.get("sha256") == case_pin(case):
                    # The pin may also record the document the expectation cites, as it was when approved
                    # (source_path, source_sha256; outside the pin's own hash). A rewritten requirement is
                    # reported as a warning: it does not block READY. Pins without it cannot be compared.
                    if not pin.get("source_sha256"):
                        source_unpinned += 1
                    else:
                        try:
                            same = digest(local_file(root, pin.get("source_path"), nonempty=False)) == pin["source_sha256"]
                        except (OSError, ValueError):
                            same = False
                        if not same:
                            source_changed.append(cid)
                            warn(f"case {cid} was approved against {pin.get('source_path')} as it was on "
                                 f"{pin.get('approved_on')}; it has changed or is gone: re-read it, then re-approve "
                                 "the case or restore the document")
                if pin is not None:
                    if not isinstance(pin, dict) or pin.get("sha256") != case_pin(case):
                        who = pin.get("approved_by") if isinstance(pin, dict) else None
                        when = pin.get("approved_on") if isinstance(pin, dict) else None
                        err(f"case {cid} ({path}): expectation, source, flow or approval changed since {who} approved it "
                            f"on {when}; restore the approved text, or have a person re-approve it (ct-approve.py)")
                    continue
                if case.get("approved_by"):
                    err(f"case {cid} ({path}): names approver `{case.get('approved_by')}` but has no pin in "
                        f"{APPROVALS}; record approvals with ct-approve.py")
                unapproved.append(cid)
                unapproved_flows[cid] = case.get("flow")
                if str(case.get("source") or "").strip().lower() in ("", "assumption"):
                    assumed.append(cid)
        for cid in sorted(str(c) for c in set(pins) - found):
            err(f"approved case {cid} is in no readable case card; restore it, or remove its approval "
                f"(ct-approve.py cases --by WHO {cid})")
        if unapproved:
            warn(f"{len(unapproved)} case expectation(s) not approved by a person"
                 + (f" ({len(assumed)} with no source or `source: assumption`)" if assumed else "") + ": "
                 + ", ".join(unapproved[:15]) + (" ..." if len(unapproved) > 15 else ""))

    # ---- plan approval: what runs and what is skipped ---------------------
    plan_state, plan_gaps, plan_approver = None, [], None
    if stage >= 1:
        scope = plan_scope(data, read_coverage_checks(root))
        plan = approvals.get("plan") or {}
        if plan.get("sha256") == fingerprint(scope):
            plan_state = "approved"
            plan_approver = f"{plan.get('approved_by') or 'unknown approver'} on {plan.get('approved_on') or 'an unknown date'}"
        else:
            plan_state = "stale" if plan else "not human-approved"
            if plan:
                old = plan.get("scope") if isinstance(plan.get("scope"), dict) else {}
                changes = []
                for key in sorted(scope):
                    before = {str(x) for x in old.get(key) or []} if isinstance(old.get(key) or [], list) else set()
                    after = set(scope[key])
                    for label, diff in (("added", after - before), ("removed", before - after)):
                        if diff:
                            changes.append(f"{key} {label}: " + ", ".join(sorted(diff)[:10]))
                warn(f"plan approval by {plan.get('approved_by')} on {plan.get('approved_on')} is stale; the scope "
                     f"changed ({'; '.join(changes) or 'approved scope not recorded'}). Ask the human once to re-approve")
            else:
                warn("plan not human-approved: no plan approval in " + APPROVALS)
            plan_gaps = scope["not_applicable"] + scope["excluded"]
            if plan_gaps:
                warn(f"{len(plan_gaps)} not-applicable or excluded entries have no current human approval: "
                     + "; ".join(plan_gaps[:10]) + (" ..." if len(plan_gaps) > 10 else ""))
        # A case blocks READY when its flow is P0. Priorities are only settled by a
        # current plan approval (the plan pins them), so without one every
        # unapproved case blocks: demoting a flow in flows.yaml must not unblock it.
        unapproved_p0 = [cid for cid in unapproved
                         if flow_priority.get(unapproved_flows[cid]) == "P0" or plan_state != "approved"]

    # ---- flaky flows: failed and passed on the same product and test -------
    # Blocks READY for a P0 flow, and for any flow while no current plan approval settles priorities.
    flaky_blocking, flaky_excused = [], []
    for item in flaky:
        excuse = flaky_excuse((approvals.get("flaky") or {}).get(item["flow"]), item["failed_in"])
        where = f"failed in {', '.join(item['failed_in'][:3])}, passed in {item['passed_in']}"
        if excuse:
            item.update(excuse)
            flaky_excused.append(item)
            warn(f"{item['flow']}: flaky on this product and test ({where}); excused by {excuse['excused_by']}"
                 + (f" on {excuse['excused_on']}" if excuse["excused_on"] else "") + f": {excuse['reason']}")
            continue
        item["blocks_ready"] = item["priority"] == "P0" or plan_state != "approved"
        if item["blocks_ready"]:
            flaky_blocking.append(item)
        warn(f"{item['flow']}: flaky on this product and test: {where}. A flow that passes sometimes is a failing "
             "flow (docs/flaky.md); more passes do not clear this, only a changed product or test, or an excuse a "
             f"person records in {APPROVALS}")

    # ---- fresh-session reviews (ct-review.py, docs/fresh-review.md) ------
    # Open critical/high findings block READY. A missing or stale evidence review
    # blocks only with --require-review; otherwise the output says it is missing.
    reviews = None
    if stage >= 3:
        run_ids, run_problems = review_runs(root, flows)
        walked = {fid: {h for h, fl in walk_captures.items() if fid in fl} for fl in walk_captures.values() for fid in fl}
        reviews, problems = read_reviews(root, run_ids, current["product_sha256"], digest(args.file), walked)
        reviews["required"] = args.require_review
        reviews["records_visible"] = len(reviews["records"]) + len(reviews["invalid"])
        # What --require-review accepts: a current evidence review that lists what it examined, recorded by
        # `ct-review.py launch` running a reviewer command, or by hand only with --accept-self-reported-review.
        reviews["accept_self_reported"] = args.accept_self_reported_review
        reviews["required_review_ids"] = [r["review_id"] for r in reviews["records"] if r["current_evidence_review"]
                                          and r["examined"] and (r["launched"] or args.accept_self_reported_review)]
        errors.extend(run_problems + problems)
        if reviews["status"] != "current":
            reviews["notice"] = (NO_CURRENT_REVIEW + ": " + (
                "the evidence reviews on record were made for an older product or flows.yaml" if reviews["status"] == "stale"
                else "the evidence review on record " + "; ".join(r["not_current"] for r in reviews["records"]
                                                                   if r.get("not_current"))
                if reviews["status"] == "unexamined"
                else "no evidence review was recorded") + " (ct-review.py packet --kind evidence)")
            if not reviews["records_visible"]:
                reviews["notice"] += ". " + REVIEWS_NOT_HERE
            warn(reviews["notice"])
        else:
            reviews["notice"] = ("current evidence review on record: " + ", ".join(reviews["current_evidence_reviews"])
                                 + " (reviewer self-reported; see limit)")
            if reviews["agent_reported_unseen"]:
                warn("the current evidence review did not see the captures of the agent-reported passes "
                     + ", ".join(reviews["agent_reported_unseen"][:10]) + ": its packet held no copy of them; "
                     "build a new evidence packet and review it")
        for f in reviews["accepted"]:
            warn(f"review finding {f['finding']} ({f['severity']}) accepted by {f['accepted_by']}: {f['reason']}")

    # ---- summary ----------------------------------------------------------
    print(f"{args.file}: {len(persona_ids)} personas, {len(surface_ids)} surfaces, "
          f"{len(goal_ids)} goals, {len(flow_ids)} flows  (stage: {args.stage})")
    if listed_scope:
        print(f"  Scope: listed flows only (--scope listed). The verdict covers the {len(flow_ids)} flows in "
              f"{args.file}, not the application: {LISTED_NOT_CHECKED}.")
    if stage >= 1 and flows:
        multi = {g: fl for g, fl in routes.items()
                 if len({f.get('route') for f in fl if f.get('variant') in ('normal', 'alternate')}) > 1}
        for goal, fl in sorted(multi.items(), key=lambda kv: str(kv[0])):
            listing = "; ".join(f"{f.get('id')} {f.get('route')} [{f.get('status')}]"
                                for f in fl if f.get("variant") in ("normal", "alternate"))
            print(f"  goal {goal} has more than one route: {listing}")
        for priority in sorted(PRIORITIES):
            counts = Counter("not checked" if f.get("id") in not_checked else f.get("status")
                             for f in flows if f.get("priority") == priority)
            total = sum(counts.values())
            if total:
                detail = ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
                print(f"  {priority}: {total} flows ({detail})")
    tested_statuses = {"pass", "fail"}
    # A flow whose steps could not run was not tested, whatever status the runner had to write.
    untested = [f for f in flows if f.get("status") not in tested_statuses or f.get("id") in not_checked]
    if stage >= 3 and untested:
        by_priority = Counter(f.get("priority") for f in untested)
        warn(f"{len(untested)} flows not tested yet ("
             + ", ".join(f"{k} {v}" for k, v in sorted(by_priority.items(), key=lambda kv: str(kv[0])))
             + "): the verdict cannot be READY; carry on with ct-parallel or write .clickthrough/next.md")
    if stage >= 1 and flows:
        done = len(flows) - len(untested)
        print(f"  Coverage: tested {done} of {len(flows)} flows"
              + (f"; {len(untested)} still to test" if untested else ""))
    if stage >= 3 and flows:
        by_goal = defaultdict(list)
        for f in flows:
            by_goal[f.get("goal")].append(f)
        for goal, fl in sorted(by_goal.items(), key=lambda kv: str(kv[0])):
            passed = [f for f in fl if f.get("status") == "pass"]
            open_routes = [f for f in fl if f.get("status") in ("untested", "unverified", "blocked", "likely_broken", None)]
            if passed and open_routes:
                warn(f"goal {goal}: only partly verified - do not report it as working; "
                     "routes not run: " + ", ".join(f"{f.get('id')} {f.get('route') or ''} [{f.get('status')}]"
                                                   for f in open_routes[:6]))
    if bug_list:
        open_bugs = [b for b in bug_list if isinstance(b, dict) and b.get("status") == "open"]
        sev = Counter(b.get("severity") if isinstance(b.get("severity"), str) else "invalid" for b in open_bugs)
        order = ["critical", "high", "medium", "low"]
        print(f"  Bugs: {len(open_bugs)} open ("
              + ", ".join(f"{k} {sev[k]}" for k in order if sev[k]) + "), "
              + f"{sum(1 for b in bug_list if isinstance(b, dict) and b.get('status') == 'fixed')} fixed")
    if reviews:
        for f in reviews["open_blocking"]:
            print(f"  Open review finding {f['finding']} [{f['severity']}] {f['kind']} {f['target']}: {f['statement']}")
    for line in warnings:
        print(f"WARN  {line}")
    for line in errors:
        print(f"ERROR {line}")

    verdict = "CANNOT TELL (evaluation not complete)"
    ready = False
    if stage >= 3 and flows:
        serious = [b for b in bug_list if b.get("status") in ("open", "wont_fix") and b.get("severity") in ("critical", "high")]
        p0 = [f for f in flows if f.get("priority") == "P0"]
        if errors:
            verdict = "CANNOT TELL (fix the errors above first)"
        elif any(b.get("how_known") == "ran" for b in serious):
            verdict = "NOT READY"
        elif any(f.get("status") == "fail" and f.get("id") not in not_checked for f in p0):
            # An observed failure decides before findings no run confirmed (those are named next to it).
            verdict = "NOT READY"
        elif serious:
            verdict = "CANNOT TELL, likely NOT READY (unresolved critical/high findings)"
        elif not p0:
            verdict = "CANNOT TELL (no P0 flows defined)"
        elif any(f.get("id") in not_checked for f in p0):
            listing = [str(f.get("id")) for f in p0 if f.get("id") in not_checked]
            verdict = ("CANNOT TELL (P0 flows not checked: " + ", ".join(listing[:10]) + (" ..." if len(listing) > 10 else "")
                       + "; a step could not run, so they neither passed nor failed)")
        elif any(f.get("status") == "likely_broken" for f in p0):
            n = sum(1 for f in p0 if f.get("status") == "likely_broken")
            verdict = (f"CANNOT TELL, likely NOT READY ({n} P0 flow(s) look broken "
                       "in code; not run)")
        elif all(f.get("status") == "pass" for f in p0):
            open_areas = [a.get("id") for a in ([] if listed_scope else items("areas"))
                          if a.get("status") not in ("mapped", "tested", "excluded")]
            if reviews["open_blocking"]:
                listing = [f["finding"] for f in reviews["open_blocking"]]
                verdict = ("CANNOT TELL (independent review findings open: " + ", ".join(listing[:10])
                           + (" ..." if len(listing) > 10 else "") + ")")
            elif unprobed:
                listing = sorted(str(k) for k in unprobed)
                verdict = ("CANNOT TELL (runner probes did not run or did not pass: " + ", ".join(listing[:10])
                           + (" ..." if len(listing) > 10 else "") + "; a pass whose declared probes did not all "
                           "pass is not verified)")
            elif untraced:
                listing = sorted(str(k) for k in untraced)
                verdict = ("CANNOT TELL (runner-checked trace rules did not run, did not pass or changed since: "
                           + ", ".join(listing[:10]) + (" ..." if len(listing) > 10 else "") + "; rerun them with ct.py run)")
            elif clock_only:
                listing = [f"{k} ({v})" for k, v in sorted(clock_only.items())]
                verdict = (f"CANNOT TELL (observed with the {BROWSER_CLOCK_ONLY}, so the server-enforced outcome was not "
                           "tested: " + ", ".join(listing[:10]) + (" ..." if len(listing) > 10 else "") + ")")
            elif visual_flagged:
                listing = [f"{k} ({', '.join(v)})" for k, v in sorted(visual_flagged.items())]
                verdict = ("CANNOT TELL (a visual comparison passed only with loosened settings or a supplied "
                           "screenshot: " + ", ".join(listing[:10]) + (" ..." if len(listing) > 10 else "")
                           + "; compare at the defaults on the run's own screenshot)")
            elif untested:
                verdict = (f"CANNOT TELL (every P0 flow passed, but tested only "
                           f"{len(flows) - len(untested)} of {len(flows)} flows)")
            elif matrix_open:
                verdict = "CANNOT TELL (coverage checks not passed: " + ", ".join(matrix_open) + ")"
            elif not open_areas and shallow:
                verdict = ("CANNOT TELL (every P0 flow written passed, but these P0 components "
                           "were not tested in depth with ct-cases: "
                           + ", ".join(str(x) for x in shallow[:10])
                           + (" ..." if len(shallow) > 10 else "") + ")")
            elif open_areas:
                verdict = ("CANNOT TELL (every P0 flow written passed, but areas not covered: "
                           + ", ".join(str(a) for a in open_areas) + ")")
            elif unapproved_p0:
                listing = ", ".join(unapproved_p0[:10]) + (" ..." if len(unapproved_p0) > 10 else "")
                if all(flow_priority.get(unapproved_flows[c]) == "P0" for c in unapproved_p0):
                    verdict = f"CANNOT TELL (P0 expectations not approved by a person: {listing})"
                else:
                    verdict = (f"CANNOT TELL (expectations not approved by a person, and flow priorities are not "
                               f"settled because the plan is {plan_state}: {listing})")
            elif listed_scope and plan_state != "approved":
                # In full scope approved case cards carry the person's say; listed scope may have none, so the
                # list of flows itself (ids and priorities, pinned by the plan approval) must be approved.
                verdict = (f"CANNOT TELL (the listed flows are not approved by a person: the plan is {plan_state}; "
                           "a person who read the list approves it with ct-approve.py plan --by NAME)")
            elif plan_state != "approved" and any(f.get("status") == "fail" and f.get("id") not in not_checked for f in flows):
                # Only a current plan approval settles priorities, so without one a failing
                # flow may be a P0 flow relabelled to get past the gate.
                listing = [str(f.get("id")) for f in flows if f.get("status") == "fail" and f.get("id") not in not_checked]
                verdict = (f"CANNOT TELL ({len(listing)} flows fail and flow priorities are not settled by a "
                           "current plan approval: " + ", ".join(listing[:10]) + (" ..." if len(listing) > 10 else "")
                           + ")")
            elif plan_gaps:
                verdict = (f"CANNOT TELL (plan {plan_state}: {len(plan_gaps)} not-applicable or excluded "
                           "entries need a person's approval)")
            elif plan_state == "stale":
                verdict = ("CANNOT TELL (plan stale: flows, priorities or coverage checks changed since a person "
                           "approved the plan; re-approve it)")
            elif args.require_review and reviews["status"] != "current":
                verdict = (f"CANNOT TELL ({NO_CURRENT_REVIEW}; --require-review needs an evidence review of this product "
                           "and flows.yaml" + ("" if reviews["records_visible"] else "; no review record is present in this "
                                               "checkout, so run the gate where the review records are stored")
                           + "".join("; " + r["review_id"] + " " + r["not_current"] for r in reviews["records"]
                                     if r.get("not_current"))[:600] + ")")
            elif args.require_review and not reviews["required_review_ids"]:
                why = []
                for r in reviews["records"]:
                    if not r["current_evidence_review"]:
                        continue
                    if not r["launched"] and not args.accept_self_reported_review:
                        why.append(r["review_id"] + " was recorded by hand (ct-review.py record), not by ct-review.py "
                                   "launch running a reviewer command; accept it with --accept-self-reported-review")
                    if not r["examined"]:
                        why.append(r["review_id"] + " lists nothing in `examined`; review again and list each flow "
                                   "checked in `examined` (with `captures: []` when only its JSON files were read)")
                verdict = ("CANNOT TELL (no current evidence review that --require-review accepts: "
                           + "; ".join(why[:5]) + ")")
            elif args.require_review and reviews["agent_reported_unseen"]:
                listing = reviews["agent_reported_unseen"]
                verdict = ("CANNOT TELL (agent-reported passes whose captures no current evidence review saw: "
                           + ", ".join(listing[:10]) + (" ..." if len(listing) > 10 else "")
                           + "; build a new evidence packet and review it)")
            else:
                verdict = "READY"
        else:
            verdict = "CANNOT TELL (P0 flows not verified)"
        verdict = protected_verdict(verdict, came_back, tests_changed, gone, damaged)
        ready = verdict == "READY"
        reported = [f["id"] for f in flows if f.get("status") == "pass" and sources.get(f["id"]) == AGENT_REPORTED]
        qualifiers = []  # what a READY rests on that the gate did not check itself
        if ready and overridden:
            ready = False
            listing = sorted(str(k) for k in overridden)
            verdict = ("CANNOT TELL (agent-reported pass after an executed failure on the same product: "
                       + ", ".join(listing[:10]) + (" ..." if len(listing) > 10 else "") + ")")
        elif ready and reported:
            passes = sum(1 for f in flows if f.get("status") == "pass")
            if args.accept_agent_reported:
                qualifiers.append(f"{len(reported)} of {passes} passes agent-reported, not executed by a test; "
                                  "accepted with --accept-agent-reported")
                if reviews["agent_reported_unseen"]:
                    qualifiers.append("the current evidence review did not see the captures of "
                                      + ", ".join(reviews["agent_reported_unseen"][:10]))
            else:
                ready = False
                verdict = (f"CANNOT TELL ({len(reported)} of {passes} passes are agent-reported, not executed by a test: "
                           + ", ".join(reported[:10]) + (" ..." if len(reported) > 10 else "")
                           + "; rerun them as tests, or accept them with --accept-agent-reported)")
        # A pass against staging or production says what the deployed build did. Nothing ties that build to
        # this checkout, so such a pass counts only when a person accepts that, and READY then says so.
        if ready and flaky_blocking:
            ready = False
            verdict = ("CANNOT TELL (flaky on this product and test: "
                       + "; ".join(f"{i['flow']} failed in {i['failed_in'][0]}, passed in {i['passed_in']}"
                                   for i in flaky_blocking[:5])
                       + (" ..." if len(flaky_blocking) > 5 else "") + "; see docs/flaky.md)")
        elif ready and flaky_excused:
            qualifiers.append(f"{len(flaky_excused)} flow(s) failed and passed on the same product and test, excused: "
                              + ", ".join(f"{i['flow']} by {i['excused_by']} ({i['reason']})" for i in flaky_excused[:5])
                              + (" ..." if len(flaky_excused) > 5 else ""))
        deployed = [f["id"] for f in flows if f.get("status") == "pass" and targets.get(f["id"], "local") != "local"]
        if ready and deployed:
            passes = sum(1 for f in flows if f.get("status") == "pass")
            if args.accept_deployed_target:
                qualifiers.append(f"{len(deployed)} of {passes} passes ran against a deployed target whose build was not "
                                  "checked against this checkout; accepted with --accept-deployed-target")
            else:
                ready = False
                verdict = (f"CANNOT TELL ({len(deployed)} of {passes} passes ran against a deployed target whose build "
                           "was not checked against this checkout: "
                           + ", ".join(f"{fid} ({targets[fid]})" for fid in deployed[:10]) + (" ..." if len(deployed) > 10 else "")
                           + "; rerun them with --target local, or accept them with --accept-deployed-target)")
        if ready and command_unbound:
            ready = False
            listing = sorted(str(k) for k in command_unbound if k in command_problem and k not in refused_form)
            parts = []
            if listing:
                parts.append("passes from a command that does not run the flow's test file: "
                             + ", ".join(listing[:10]) + (" ..." if len(listing) > 10 else "")
                             + "; rerun them with the test file in the command")
            if refused_form:
                ids = sorted(refused_form)
                parts.append("passes from a command that names the flow's test file in a form the gate does not bind: "
                             + "; ".join(f"{fid} ({refused_form[fid]})" for fid in ids[:5])
                             + (" ..." if len(ids) > 5 else "") + "; change "
                             + refused_change(refused_form[i] for i in ids)
                             + " as that says and rerun them")
            if env_unbound:
                names = sorted({v for why in env_unbound.values() for v in re.findall(r"\b[A-Z_][A-Z0-9_]+\b", why.split(
                    " sets ", 1)[-1].split(", which", 1)[0])})
                ids = sorted(env_unbound)
                parts.append("passes run in an environment that sets " + ", ".join(names) + ", which can load other code "
                             "before the test: " + ", ".join(ids[:10]) + (" ..." if len(ids) > 10 else "")
                             + "; rerun them with " + ("that variable" if len(names) == 1 else "those variables") + " unset")
            verdict = "CANNOT TELL (" + "; ".join(parts) + ")"
        elif ready and suite_commands:
            # A suite command does not show that the flow's own test ran. It counts only when a person accepts
            # that, and never for a flow that failed before (or proves a fixed bug): that is where a test that
            # stopped running would hide a failure.
            passes = sum(1 for f in flows if f.get("status") == "pass")
            fixed_flows = {fid for b in fixed_bugs(bug_list) for fid in b["flows"] if isinstance(fid, str)}
            history_keyed = [fid for fid in suite_commands if fid in failed_on_record or fid in fixed_flows]
            listing = ", ".join(suite_commands[:10]) + (" ..." if len(suite_commands) > 10 else "")
            if not args.accept_suite_command:
                ready = False
                verdict = (f"CANNOT TELL ({len(suite_commands)} of {passes} passes ran a suite command that does not "
                           f"name the flow's test file, so the gate did not check that the test ran: {listing}; rerun "
                           "them with the test file in the command, or accept them with --accept-suite-command)")
            elif history_keyed:
                ready = False
                verdict = ("CANNOT TELL (suite-command passes of flows with a failure on record or a fixed bug, which "
                           "--accept-suite-command does not cover: " + ", ".join(history_keyed[:10])
                           + (" ..." if len(history_keyed) > 10 else "") + "; rerun them with the test file in the command)")
            else:
                qualifiers.append(f"{len(suite_commands)} of {passes} passes ran a suite command that does not name the "
                                  "flow's test file (ct.py run --suite-command), so the gate did not check that the test "
                                  f"ran: {listing}; accepted with --accept-suite-command")
        if ready and args.require_review:
            # Who reviewed is part of what READY rests on; the gate cannot check it.
            counted = [r for r in reviews["records"] if r["review_id"] in reviews["required_review_ids"]]
            qualifiers.append("reviewed by " + ", ".join(dict.fromkeys(
                f"{r['reviewer'].get('harness') or 'unknown harness'} / {r['reviewer'].get('model') or 'unknown model'}"
                for r in counted)) + " (self-reported)"
                + ("; a review recorded by hand, accepted with --accept-self-reported-review"
                   if any(not r["launched"] for r in counted) else ""))
        if ready and unseen_fixes:
            qualifiers.append(f"{len(unseen_fixes)} bug(s) found by running closed with no failing run on record "
                              "before the fix, accepted: " + ", ".join(
                                  f"{u['bug']} by {u['accepted_by']} ({u['reason']})" for u in unseen_fixes[:5])
                              + (" ..." if len(unseen_fixes) > 5 else ""))
        if ready and walked_fixes:
            qualifiers.append(f"{len(walked_fixes)} bug(s) found by running closed with only an agent-reported "
                              "failure before the fix, no executed test seen failing, accepted with "
                              "--accept-agent-reported: " + ", ".join(w["bug"] for w in walked_fixes[:5])
                              + (" ..." if len(walked_fixes) > 5 else ""))
        if ready:
            qualifiers += approval_qualifiers(tests_changed, downgrades) + vanished_qualifiers(vanished)
            qualifiers += failing_qualifier(flows, not_checked, plan_approver)
        if ready and listed_scope:
            # Never plain READY: a listed-scope pass says what it covers and what it did not check.
            passed = sum(1 for f in flows if f.get("status") == "pass")
            verdict = (f"{LISTED_READY} (" + "; ".join([f"{passed} of {len(flows)} listed flows passed with "
                                                         "current evidence, every P0 among them, each answered by a "
                                                         "verified build of this source"]
                                                        + qualifiers + [LISTED_NOT_CHECKED]) + ")")
        elif ready and qualifiers:
            verdict = "READY (" + "; ".join(qualifiers) + ")"
        print(f"Verdict from the registry: {verdict}")
        if verdict.startswith("NOT READY"):
            print("Not ready because: " + "; ".join(not_ready_reasons(bug_list, flows, came_back, not_checked)))
            if unconfirmed_serious(bug_list):
                print("Also open, not confirmed by a run: " + "; ".join(unconfirmed_serious(bug_list)))
        # Said next to the verdict, so nobody reads READY as independently reviewed.
        print(f"Independent review: {reviews['notice']}")

    print(f"{len(errors)} error(s), {len(warnings)} warning(s)")
    if args.json:
        builtins.print(json.dumps({"version": 1, "verdict": verdict, "scope": args.scope,
            "application_coverage": "not checked" if listed_scope else "checked",
            "errors": errors, "warnings": warnings,
            "build": {"required": bool(listed_scope or build_declared(data)), "problem": build_problem,
                      "unproven": build_unproven, "latest_build_source_current": latest_build_current},
            "coverage": {"total": len(flows),
                         "executed": sum(f.get("status") in tested_statuses and sources.get(f["id"]) != AGENT_REPORTED for f in flows),
                         "agent_reported": sum(sources.get(f["id"]) == AGENT_REPORTED for f in flows),
                         **dict(Counter(f.get("status") for f in flows))},
            "flows": [{"id": f["id"], "status": f.get("status"), "finding": f.get("finding", ""),
                       "evidence_source": sources.get(f["id"]),
                       **({"outcome": "not_checked"} if f["id"] in not_checked else {})} for f in flows],
            "not_checked": not_checked,
            "unmatched_covers": stale_covers,
            "flaky": flaky,
            "test_support_sha256": support[0] if stage >= 3 else None,
            "test_support_unbound": unbound,
            "command_not_running_test_file": command_unbound,
            # The subset of those whose command is bound but ran with a variable that loads code: unset it.
            "environment_unbound": {k: env_unbound[k] for k in sorted(env_unbound)},
            "suite_command_passes": suite_commands,
            "evidence_targets": {t: [fid for fid, ran_on in targets.items() if ran_on == t] for t in sorted(set(targets.values()))},
            "deployed_revisions_stated_by_caller": stated_revisions,
            "browser_clock_only": clock_only,
            "visual_flagged": visual_flagged,
            "probes_not_verified": unprobed,
            "trace_rules_not_verified": untraced,
            "agent_reported_over_executed_failure": overridden,
            "evidence_sources": {src: [fid for fid, s in sources.items() if s == src] for src in ("executed", AGENT_REPORTED)},
            "approvals": {"unapproved_cases": unapproved, "unapproved_p0_cases": unapproved_p0,
                          "source_changed": source_changed, "source_unpinned": source_unpinned,
                          "plan": plan_state, "plan_gaps": plan_gaps},
            "bugs": [{"id": b.get("id"), "status": b.get("status"), "severity": b.get("severity")} for b in bug_list],
            "failing_flows": failing_flows(flows, not_checked),
            "fixed_bugs_back": came_back,
            "fixed_without_failing_run": unseen_fixes,
            "fixed_against_agent_reported_failure": walked_fixes,
            "regression_tests_changed": tests_changed,
            "severity_lowered": downgrades,
            "vanished_from_registry": vanished,
            "not_ready_reasons": not_ready_reasons(bug_list, flows, came_back, not_checked) if verdict.startswith("NOT READY") else [],
            "unconfirmed_serious_bugs": unconfirmed_serious(bug_list),
            "reviews": reviews,
            **identity(root)}))  # product_sha256 and commit: the tree this verdict describes
    # The exit code agrees with the verdict line (docs/runner.md, Exit codes): with --require-ready a NOT READY
    # verdict exits 2 even when the data also has errors (a fixed bug that came back is NOT READY whatever else
    # is wrong); otherwise errors exit 1.
    if args.require_ready and verdict.startswith("NOT READY"):
        sys.exit(2)
    sys.exit(1 if errors else (2 if args.require_ready and not ready else 0))


if __name__ == "__main__":
    main()
