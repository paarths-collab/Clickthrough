#!/usr/bin/env python3
"""Write one local, self-contained HTML page showing where an audit stands.

Usage:
    python3 ct-dashboard.py [--project .] [--out PATH]

The verdict and its errors come from `ct-check.py --json`, run as a child
process; this script never decides readiness itself. Everything else is read
from .clickthrough/flows.yaml, bugs.yaml, coverage.yaml, the execution
receipts the flows point to, review records and the run history
(ct-history.py). Besides the audit summary the page has three views: a flow
map (goals, flows, surfaces), an evidence viewer (per flow: assertions,
screenshots, reproduction command, review findings) and a history view
(pass/fail strip, stability, the latest two runs compared). The page has inline
CSS and inline SVG, no JavaScript and no network requests. Registry and
receipt text is untrusted: it is HTML-escaped (receipt text is also redacted
like `ct.py export`), and only existing project-relative files are linked or
shown as images. Images are referenced by relative path, never embedded. The
default output is .clickthrough/runs/dashboard.html (private, Git-ignored).
Next to it the graph view is written (graph.html, or NAME-graph.html for
another --out; ct_graph_view.py, docs/graph.md#graph-view) and linked; that
page has one hash-pinned inline script. --no-graph skips it.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import html
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import AGENT_REPORTED, EXECUTED, capture_problem, digest, identity, load_review, local_file, redact
import ct_compare
try:
    import ct_graph_view
except Exception as _graph_exc:  # the dashboard is still written without the graph view
    ct_graph_view, GRAPH_IMPORT_ERROR = None, f"{type(_graph_exc).__name__}"
else:
    GRAPH_IMPORT_ERROR = None

try:
    import yaml
except ImportError:
    sys.exit("ct-dashboard needs PyYAML: pip install pyyaml")

SEVERITIES = ("critical", "high", "medium", "low")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
# Executed = the flow ran and recorded a result. The rest never count as passes.
GROUPS = (
    ("Executed", (("pass", "Passed"), ("fail", "Failed"))),
    ("Traced in code, not run", (("likely_broken", "Likely broken"),)),
    ("Blocked, not run", (("blocked", "Blocked"),)),
    ("Not verified", (("unverified", "Unverified"), ("untested", "Untested"))),
)

CSS = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1b1f24;--muted:#57606a;--line:#d0d7de;--ok:#1a7f37;--warn:#9a6700;--bad:#cf222e}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--muted:#9198a1;--line:#30363d;--ok:#3fb950;--warn:#d29922;--bad:#f85149}}
body{font:16px/1.5 system-ui,sans-serif;max-width:56rem;margin:0 auto;padding:1rem;background:var(--bg);color:var(--fg)}
h1{font-size:1.5rem;margin:.5rem 0}h2{font-size:1.2rem;margin:2rem 0 .5rem;border-bottom:1px solid var(--line)}h3{font-size:1rem;margin:1.25rem 0 .25rem}
a{color:inherit}code,.wrap{overflow-wrap:anywhere}.muted{color:var(--muted)}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:.25rem .5rem .25rem 0;border-bottom:1px solid var(--line);vertical-align:top}
.verdict,.flow,.errors{border:1px solid var(--line);border-left-width:.4rem;padding:.5rem .75rem;margin:.75rem 0}
.verdict{font-size:1.15rem;font-weight:600}.ok{border-left-color:var(--ok)}.warn{border-left-color:var(--warn)}.bad{border-left-color:var(--bad)}
.flow dl{margin:.25rem 0;display:grid;grid-template-columns:max-content 1fr;gap:.1rem .75rem}.flow dt{color:var(--muted)}.flow dd{margin:0}
ul{padding-left:1.25rem}
nav ul{display:flex;flex-wrap:wrap;gap:.25rem 1rem;list-style:none;padding:0}
details{margin:.4rem 0}details>summary{cursor:pointer;overflow-wrap:anywhere}details details{margin-left:1rem}
.meta{display:grid;grid-template-columns:max-content 1fr;gap:.1rem .75rem;margin:.5rem 0}.meta dt{color:var(--muted)}.meta dd{margin:0}
.notice{border:1px solid var(--line);border-left:.4rem solid var(--warn);padding:.4rem .75rem;margin:.5rem 0}
.chip{display:inline-block;border:1px solid var(--line);border-left-width:.35rem;padding:0 .4rem;margin-right:.4rem;font-size:.85rem;font-weight:600;white-space:nowrap}
.s-pass{border-color:var(--ok)}.s-fail,.s-invalid{border-color:var(--bad)}.s-likely_broken{border-color:var(--warn)}
.s-blocked,.s-unverified,.s-untested,.s-invalid{border-style:dashed}
.scroll{overflow-x:auto;border:1px solid var(--line);margin:.5rem 0}.scroll svg{display:block;min-width:52rem;width:100%;height:auto}
svg text{font:12px system-ui,sans-serif;fill:var(--fg)}svg .muted{fill:var(--muted)}svg .link{fill:none;stroke:var(--muted);stroke-opacity:.5}
svg .box{fill:var(--bg);stroke:var(--line);stroke-width:1.5}
svg .s-pass .box{fill:var(--ok);fill-opacity:.15;stroke:var(--ok)}svg .s-fail .box{fill:var(--bad);fill-opacity:.15;stroke:var(--bad)}
svg .s-likely_broken .box{fill:var(--warn);fill-opacity:.15;stroke:var(--warn)}
svg .s-blocked .box,svg .s-unverified .box,svg .s-untested .box{stroke:var(--muted);stroke-dasharray:4 3}
svg .s-invalid .box{stroke:var(--bad);stroke-dasharray:4 3}svg .uncovered .box{stroke:var(--bad);stroke-dasharray:4 3}
.strip{display:flex;flex-wrap:wrap;gap:2px}.cell{display:inline-block;min-width:1.6rem;text-align:center;border:1px solid var(--line);font-size:.8rem;font-weight:600}
.cell.c-pass{border-bottom:.3rem solid var(--ok)}.cell.c-fail{border-bottom:.3rem solid var(--bad)}.cell.agent{border-style:dashed}
td.runner{border-left:.3rem solid var(--ok)}
figure{display:inline-block;margin:.25rem .5rem .25rem 0;vertical-align:top;max-width:100%}figure img{max-width:100%;max-height:22rem;border:1px solid var(--line)}
figcaption{font-size:.85rem;color:var(--muted);overflow-wrap:anywhere}
"""


def esc(value):
    return html.escape(str(value), quote=True)


def dicts(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def strings(value):
    if isinstance(value, str):
        return [value]
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def load_yaml(path):
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def run_checker(root):
    """Run ct-check.py --json. Anything unusable becomes an error, never a pass."""
    command = [sys.executable, str(Path(__file__).resolve().with_name("ct-check.py")), "--json",
               "--file", str(root / ".clickthrough" / "flows.yaml")]
    try:
        out = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=600)
        result = json.loads(out.stdout)
        if not isinstance(result, dict) or not isinstance(result.get("verdict"), str):
            raise ValueError("unexpected output")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"verdict": "CANNOT TELL", "errors": [f"ct-check.py produced no usable result: {exc}"], "warnings": []}
    result["errors"] = [str(e) for e in result.get("errors") or []]
    result["warnings"] = [str(w) for w in result.get("warnings") or []]
    result["exit_code"] = out.returncode
    return result


class Page:
    def __init__(self, root, out_dir):
        self.root, self.base = root, out_dir

    def resolve(self, rel):
        """The resolved path of an existing file inside the project named by a relative path, else None."""
        try:
            if (not isinstance(rel, str) or not rel or Path(rel).is_absolute() or SCHEME.match(rel)
                    or ".." in Path(rel).parts):
                return None
            path = (self.root / rel).resolve()
            return path if path.is_relative_to(self.root) and path.is_file() else None
        except (ValueError, OSError):
            return None

    def href(self, path):
        return quote(os.path.relpath(path, self.base).replace(os.sep, "/"), safe="/")

    def link(self, rel):
        """A link only for an existing, non-empty-path file inside the project; otherwise plain text."""
        path = self.resolve(rel)
        label = esc(rel)
        if path is None:
            return f'<span class="wrap">{label}</span> <span class="muted">(not a project file, not linked)</span>'
        return f'<a href="{self.href(path)}" class="wrap">{label}</a>'

    def links(self, paths):
        paths = strings(paths)
        return "<ul>" + "".join(f"<li>{self.link(p)}</li>" for p in paths) + "</ul>" if paths else "none recorded"


def section(title, body):
    anchor = re.sub(r"[^a-z]+", "-", title.lower()).strip("-")
    return f'<section id="{anchor}"><h2>{esc(title)}</h2>{body}</section>'



def verdict_section(check, current, stamp):
    verdict = check["verdict"]
    # A READY may carry a note in parentheses ("READY (1 lower-priority flow failing: F2)"); it is still READY.
    said_ready = verdict == "READY" or verdict.startswith("READY (")
    ready = said_ready and not check["errors"] and check.get("exit_code") == 0
    level = "ok" if ready else ("bad" if verdict.startswith("NOT READY") or check["errors"] else "warn")
    body = f'<p class="verdict {level}">{safe(verdict)}</p>'
    body += ('<p class="muted">This is the verdict ct-check.py reports; its reasons are in the text above and in the '
             'checker errors.</p>' if not said_ready or check["errors"] else
             '<p class="muted">Reported by ct-check.py with no errors.</p>')
    reviews = check.get("reviews") if isinstance(check.get("reviews"), dict) else {}
    notice = reviews.get("notice")
    if notice:
        body += f'<p class="notice wrap">Independent review (reported by ct-check.py): {safe(notice)}</p>'
    else:
        body += ('<p class="notice">Independent review: the checker reported no review status. Do not read this '
                 'page as independently reviewed.</p>')
    body += ('<dl class="meta"><dt>Generated at</dt><dd>' + esc(stamp) + '</dd><dt>Product commit</dt><dd class="wrap"><code>'
             + esc(current["commit"]) + '</code></dd><dt>Product fingerprint</dt><dd class="wrap"><code>'
             + esc(current["product_sha256"]) + '</code></dd></dl>'
             '<p class="muted">This page describes the product as it was at that time and does not update itself. '
             'If the product fingerprint now differs, or the time is old, the page is stale: generate it again.</p>')
    return section("Verdict", body)


def errors_html(errors):
    return "<ul>" + "".join(f"<li class=\"wrap\">{safe(e)}</li>" for e in errors) + "</ul>"


def counts_section(flows):
    seen = Counter(str(f.get("status")) for f in flows)
    known = {k for _, rows in GROUPS for k, _ in rows}
    rows = ""
    for group, entries in GROUPS:
        for key, label in entries:
            rows += f'<tr><th scope="row">{esc(group)}: {esc(label)}</th><td data-count="{key}">{seen[key]}</td></tr>'
    other = sum(n for k, n in seen.items() if k not in known)
    if other:
        rows += f'<tr><th scope="row">Invalid status</th><td data-count="invalid">{other}</td></tr>'
    rows += f'<tr><th scope="row">Total flows</th><td data-count="total">{len(flows)}</td></tr>'
    note = ('<p class="muted">Only flows that ran and recorded a result count as executed. Blocked, traced, '
            'unverified and untested flows are never counted as passes.</p>')
    return section("Flows by status", f"<table>{rows}</table>{note}")


def flow_card(page, flow, personas):
    persona = flow.get("persona")
    name = personas.get(str(persona))
    last = flow.get("last_run") if isinstance(flow.get("last_run"), dict) else {}
    evidence = strings(last.get("evidence"))
    rows = [("Persona", f"{esc(persona)}" + (f" ({esc(name)})" if name else "")),
            ("Priority", esc(flow.get("priority"))), ("Status", f"<strong>{esc(flow.get('status'))}</strong>"),
            ("Finding", safe(flow.get("finding")) if flow.get("finding") else "none recorded")]
    for key, label in (("failure_class", "Failure class"), ("bug", "Bug"), ("confidence", "Confidence")):
        if flow.get(key):
            rows.append((label, esc(flow[key])))
    rows.append(("Evidence", page.links(evidence)))
    if last.get("result"):
        rows.append(("Result receipt", page.link(last["result"])))
    items = "".join(f"<dt>{label}</dt><dd>{value}</dd>" for label, value in rows)
    title = flow.get("title") or flow.get("route") or "(no title)"
    return f'<article class="flow"><h4>{esc(flow.get("id"))}: {safe(title)}</h4><dl>{items}</dl></article>'


def goals_section(page, data, flows, personas):
    by_goal = defaultdict(list)
    for f in flows:
        by_goal[str(f.get("goal"))].append(f)  # str: a hand edit can put a list where an id belongs
    body, seen = "", set()
    for goal in dicts(data.get("goals")):
        gid = str(goal.get("id"))
        seen.add(gid)
        mine = by_goal.get(gid, [])
        passed = sum(f.get("status") == "pass" for f in mine)
        summary = f"{passed} of {len(mine)} flows passed" + (f"; {len(mine) - passed} not passed or not run" if passed != len(mine) else "")
        body += (f"<h3>{esc(gid)}: {safe(goal.get('title') or '(no title)')}</h3>"
                 f'<p class="muted">{esc(summary)}</p>' + "".join(flow_card(page, f, personas) for f in mine))
    orphans = [f for f in flows if str(f.get("goal")) not in seen]
    if orphans:
        body += "<h3>Flows whose goal is not registered</h3>" + "".join(flow_card(page, f, personas) for f in orphans)
    return section("Goals and flows", body or "<p>No goals or flows registered.</p>")


def bugs_section(page, bugs):
    if not bugs:
        return section("Bugs", "<p>No bugs registered in .clickthrough/bugs.yaml.</p>")

    def card(b):
        flows = ", ".join(esc(f) for f in strings(b.get("flows"))) or "none listed"
        known = esc(b.get("how_known")) + (f", confidence {esc(b.get('confidence'))}" if b.get("confidence") else "")
        where = f"<br>Where: {safe(b['where'])}" if b.get("where") else ""
        return (f'<li class="wrap"><strong>{esc(b.get("id"))}</strong>: {safe(b.get("title"))}<br>'
                f'Affects flows: {flows}<br>How known: {known}{where}<br>Proof: {page.links(b.get("proof"))}</li>')

    body = ""
    open_bugs = [b for b in bugs if b.get("status") == "open"]
    for sev in SEVERITIES + ("other",):
        mine = [b for b in open_bugs if (b.get("severity") == sev if sev != "other" else b.get("severity") not in SEVERITIES)]
        if mine:
            body += f"<h3>Open, {esc(sev)} ({len(mine)})</h3><ul>{''.join(card(b) for b in mine)}</ul>"
    if not open_bugs:
        body += "<p>No open bugs registered.</p>"
    wont = [b for b in bugs if b.get("status") == "wont_fix"]
    if wont:
        body += f"<h3>Accepted, will not fix ({len(wont)})</h3><ul>{''.join(card(b) for b in wont)}</ul>"
    rest = Counter(str(b.get("status")) for b in bugs if b.get("status") not in ("open", "wont_fix"))
    if rest:
        body += '<p class="muted">Not open: ' + ", ".join(f"{esc(k)} {n}" for k, n in sorted(rest.items())) + ".</p>"
    return section("Bugs", body)


def coverage_section(checks):
    if not checks:
        return section("Coverage checks", "<p>No coverage checks found in .clickthrough/coverage.yaml.</p>")
    rows = ""
    for c in checks:
        status = c.get("status")
        detail = safe(c.get("reason")) if c.get("reason") else (safe(c.get("expected")) if c.get("expected") else "")
        label = "Reason" if c.get("reason") else "Expected"
        rows += (f'<tr><td>{esc(c.get("id"))}</td><td>{esc(c.get("category"))}</td><td><strong>{esc(status)}</strong></td>'
                 f'<td class="wrap">{label + ": " + detail if detail else ""}</td></tr>')
    note = ('<p class="muted">"not_applicable" is a claim written in the registry with a reason; it is not '
            'verified here and is not a pass.</p>')
    return section("Coverage checks", f"<table><tr><th>Check</th><th>Category</th><th>Status</th><th>Notes</th></tr>{rows}</table>{note}")


def receipts(root, flows):
    """Group execution receipts by the product content and commit they were recorded against."""
    groups, unreadable, none = defaultdict(list), [], []
    for f in flows:
        last = f.get("last_run") if isinstance(f.get("last_run"), dict) else {}
        if not last.get("result"):
            none.append(str(f.get("id")))
            continue
        try:
            receipt = json.loads(local_file(root, last["result"]).read_text())
            groups[(str(receipt.get("commit")), str(receipt.get("product_sha256")))].append(
                (str(f.get("id")), str(receipt.get("recorded_at"))))
        except (OSError, ValueError, AttributeError):
            unreadable.append(str(f.get("id")))
    return groups, unreadable, none


def current_identity(root):
    try:
        return identity(root)
    except OSError:
        return {"commit": "unknown", "product_sha256": "unknown"}


def fingerprint_section(root, flows, current):
    groups, unreadable, none = receipts(root, flows)
    rows = ""
    for (commit, sha), items in sorted(groups.items()):
        stamps = sorted(t for _, t in items)
        match = "yes" if sha == current["product_sha256"] else "NO: product content has changed since"
        rows += (f'<tr><td class="wrap">{esc(commit)}</td><td class="wrap"><code>{esc(sha)}</code></td><td>{esc(match)}</td>'
                 f'<td>{esc(stamps[0])}' + (f" to {esc(stamps[-1])}" if stamps[-1] != stamps[0] else "") + "</td>"
                 f'<td class="wrap">{esc(", ".join(i for i, _ in items))}</td></tr>')
    body = (f'<p>Current product: commit <code class="wrap">{esc(current["commit"])}</code>, fingerprint '
            f'<code>{esc(current["product_sha256"])}</code>.</p>')
    if rows:
        body += ("<table><tr><th>Evidence commit</th><th>Evidence product fingerprint</th><th>Matches current product</th>"
                 f"<th>Recorded at</th><th>Flows</th></tr>{rows}</table>")
    else:
        body += "<p>No execution receipts could be read.</p>"
    if unreadable:
        body += f'<p>Receipt missing or unreadable for: <span class="wrap">{esc(", ".join(unreadable))}</span>.</p>'
    if none:
        body += f'<p class="muted">No recorded execution for: <span class="wrap">{esc(", ".join(none))}</span>.</p>'
    body += '<p class="muted">Whether a receipt is still valid is decided by ct-check.py; see its verdict and errors.</p>'
    return section("Evidence fingerprint", body)


# ---- the three views: flow map, evidence viewer, history ------------------------------------------

OPEN_LIMIT = 30      # up to this many flows every group starts expanded; above it, collapsed
STRIP_LIMIT = 30     # runs shown in a history strip or table; older ones are counted
TEXT_LIMIT = 2000
STATUS_TEXT = {"pass": "PASS", "fail": "FAIL", "likely_broken": "LIKELY BROKEN", "blocked": "BLOCKED",
               "unverified": "UNVERIFIED", "untested": "UNTESTED"}
IMAGE_TYPES, VIDEO_TYPES = {".png", ".jpg", ".jpeg"}, {".webm", ".mp4", ".mov"}
RUN_ID = re.compile(r"[\w.\-]+")


def safe(value, limit=TEXT_LIMIT):
    """Untrusted text from a receipt, review or the registry: redacted the way `ct.py export` does (secret
    shapes, emails and phone numbers), then escaped."""
    text = redact(str(value), personal=True)
    return esc(text if len(text) <= limit else text[:limit] + " ...(shortened)")


def clip(value, width):
    """`value` redacted (as safe() does), then shortened to `width`: shortened first, a secret cut below its
    pattern's length would show its start."""
    text = redact(str(value), personal=True)
    return text if len(text) <= width else text[:width - 1] + "…"


def status_key(flow):
    status = flow.get("status")
    return status if isinstance(status, str) and status in STATUS_TEXT else "invalid"


def chip(flow):
    key = status_key(flow)
    return f'<span class="chip s-{key}">{STATUS_TEXT.get(key, "INVALID STATUS")}</span>'


def source_word(source):
    return "executed" if source == EXECUTED else ("agent-reported" if source == AGENT_REPORTED else "not run")


def node_label(flow, source):
    """Text on a flow node: the status, and for a recorded pass or fail who produced the evidence."""
    key = status_key(flow)
    label = STATUS_TEXT.get(key, "INVALID STATUS")
    if key in ("pass", "fail"):
        label += " · " + (source_word(source) if source in (EXECUTED, AGENT_REPORTED) else "no readable receipt")
    return label


class Context:
    """What the three views share: the project, the page, the current product and caches of what was read."""

    def __init__(self, root, page, current, data, flows):
        self.root, self.page, self.current, self.data, self.flows = root, page, current, data, flows
        self.runs = (root / ".clickthrough" / "runs").resolve()
        self._receipts, self._reviews = {}, {}
        self.surfaces = {str(s.get("id")): s for s in dicts(data.get("surfaces"))}

    def receipt(self, flow):
        """(receipt, problem) for the receipt the registry points to. A missing or damaged one is never a pass."""
        key = id(flow)
        if key not in self._receipts:
            last = flow.get("last_run") if isinstance(flow.get("last_run"), dict) else {}
            if not last.get("result"):
                self._receipts[key] = (None, "no receipt recorded")
            else:
                try:
                    data = json.loads(local_file(self.root, last["result"]).read_text(encoding="utf-8"))
                    if not isinstance(data, dict):
                        raise ValueError("receipt is not a JSON object")
                    self._receipts[key] = (data, None)
                except (OSError, ValueError, TypeError) as exc:
                    self._receipts[key] = (None, f"receipt missing or unreadable: {exc}")
        return self._receipts[key]

    def source(self, flow):
        """executed or agent_reported as the receipt says; None when there is no readable receipt. A receipt with
        no evidence_source is not read as executed: the gate rejects it."""
        receipt = self.receipt(flow)[0]
        return receipt.get("evidence_source") if receipt else None

    def reviews(self, run_id):
        """(records, problems) of the fresh-session review records stored for one run."""
        run_id = run_id if isinstance(run_id, str) else None  # receipt text: it can be any JSON value
        if run_id not in self._reviews:
            records, problems = [], []
            folder = None
            if isinstance(run_id, str) and RUN_ID.fullmatch(run_id) and run_id not in (".", ".."):
                folder = self.runs / run_id / "reviews"
            try:
                names = sorted(n for n in os.listdir(folder) if n.endswith(".json")) if folder and folder.is_dir() \
                    and folder.resolve().is_relative_to(self.runs) else []
            except OSError:
                names = []
            for name in names:
                record, problem = load_review(folder / name)
                if problem:
                    problems.append((name, problem))
                else:
                    records.append(record)
            self._reviews[run_id] = (records, problems)
        return self._reviews[run_id]


def goal_groups(data, flows):
    """(heading, flows) per registered goal, then the flows whose goal is not registered."""
    by_goal = defaultdict(list)
    for f in flows:
        by_goal[str(f.get("goal"))].append(f)
    groups, seen = [], set()
    for goal in dicts(data.get("goals")):
        seen.add(str(goal.get("id")))
        groups.append((f"{goal.get('id')}: {goal.get('title') or '(no title)'}", by_goal.get(str(goal.get("id")), [])))
    orphans = [f for f in flows if str(f.get("goal")) not in seen]
    if orphans:
        groups.append(("Flows whose goal is not registered", orphans))
    return groups


def group_summary(ctx, flows):
    counts = Counter(status_key(f) for f in flows)
    parts = [f"{counts[k]} {STATUS_TEXT.get(k, 'invalid status').lower()}" for k in (*STATUS_TEXT, "invalid") if counts[k]]
    text = f"{len(flows)} flow{'s' if len(flows) != 1 else ''}" + (": " + ", ".join(parts) if parts else "")
    reported = sum(1 for f in flows if status_key(f) == "pass" and ctx.source(f) == AGENT_REPORTED)
    if reported:
        text += f"; {reported} of the passes agent-reported, not executed"
    return text


def groups_html(ctx, render):
    """One collapsible <details> per goal. Everything starts open while the audit is small."""
    opened = " open" if len(ctx.flows) <= OPEN_LIMIT else ""
    body = ""
    for heading, mine in goal_groups(ctx.data, ctx.flows):
        body += (f"<details{opened}><summary><strong>{safe(heading)}</strong> "
                 f'<span class="muted">({esc(group_summary(ctx, mine))})</span></summary>{render(heading, mine)}</details>')
    return body or "<p>No goals or flows registered.</p>"


# -- 1. flow map ----------------------------------------------------------------------------------

ROW, PAD = 24, 8
FLOW_X, FLOW_W, SURF_X, SURF_W = 170, 440, 650, 190


def goal_svg(ctx, heading, flows):
    if not flows:
        return "<p>No flows for this goal.</p>"
    surfaces = []
    for f in flows:
        for sid in strings(f.get("surfaces")):
            if sid not in surfaces:
                surfaces.append(sid)
    index = {sid: n for n, sid in enumerate(surfaces)}
    height = max(len(flows), len(surfaces)) * ROW + 2 * PAD
    parts, bracket = [], ""
    for n, f in enumerate(flows):
        y = PAD + n * ROW
        label = node_label(f, ctx.source(f))
        title = f"{f.get('id')}: {f.get('title') or f.get('route') or '(no title)'}"
        parts.append(
            f'<g class="s-{status_key(f)}"><title>{safe(title)} [{esc(label)}]</title>'
            f'<rect class="box" x="{FLOW_X}" y="{y}" width="{FLOW_W}" height="{ROW - 4}" rx="3"/>'
            f'<text x="{FLOW_X + 6}" y="{y + 14}">{safe(clip(title, 38))}</text>'
            f'<text x="{FLOW_X + FLOW_W - 6}" y="{y + 14}" text-anchor="end">{esc(label)}</text></g>')
        bracket += f"M165 {y + 10}H{FLOW_X}"
        for sid in strings(f.get("surfaces")):
            parts.append(f'<path class="link" d="M{FLOW_X + FLOW_W} {y + 10}L{SURF_X} {PAD + index[sid] * ROW + 10}"/>')
    for sid, n in index.items():
        y = PAD + n * ROW
        known = ctx.surfaces.get(sid)
        label = f"{sid} {(known.get('name') if known else None) or ''}".strip() + ("" if known else " (not registered)")
        parts.append(f'<g><title>{safe(label)}</title><rect class="box" x="{SURF_X}" y="{y}" width="{SURF_W}" '
                     f'height="{ROW - 4}" rx="3"/><text x="{SURF_X + 6}" y="{y + 14}">{safe(clip(label, 28))}</text></g>')
    top = (f'<path class="link" d="M150 {PAD + 10}H165V{PAD + (len(flows) - 1) * ROW + 10}{bracket}"/>'
           f'<text x="0" y="{PAD + 14}" class="muted">Goal</text>'
           f'<text x="0" y="{PAD + 30}">{safe(clip(heading, 24))}</text>'
           f'<text x="{FLOW_X}" y="{height + 14}" class="muted">Flows: status, and who produced the evidence</text>'
           f'<text x="{SURF_X}" y="{height + 14}" class="muted">Surfaces the flows cover</text>')
    return (f'<div class="scroll"><svg viewBox="0 0 {SURF_X + SURF_W + 10} {height + 24}" role="img" '
            f'aria-label="Flows of one goal and the surfaces they cover">{top}{"".join(parts)}</svg></div>')


def uncovered_surfaces(ctx):
    used = {sid for f in ctx.flows for sid in strings(f.get("surfaces"))}
    missing = [s for s in dicts(ctx.data.get("surfaces")) if str(s.get("id")) not in used]
    if not missing:
        return "<p>Every registered surface is used by at least one flow.</p>"
    rows = ""
    for s in missing:
        why = (f"excluded from testing: {safe(s.get('excluded'))}" if s.get("excluded")
               else "<strong>no flow covers this surface and it is not excluded</strong>")
        rows += (f"<tr><td>{safe(s.get('id'))}</td><td>{safe(s.get('name') or s.get('location') or '')}</td>"
                 f'<td class="wrap">{why}</td></tr>')
    return (f"<table><tr><th>Surface</th><th>Name</th><th>State</th></tr>{rows}</table>"
            '<p class="muted">The checker treats an unexcluded surface in no flow as an error. An exclusion is a '
            'claim in the registry with a reason; it is not verified here.</p>')


def flow_map_section(ctx):
    legend = "".join(f'<span class="chip s-{k}">{label}</span>' for k, label in STATUS_TEXT.items())
    body = ('<p class="muted">Each flow is labelled with its status in words; colour and outline only repeat it. A recorded '
            f'pass or fail also says whether a test executed it or an agent reported it. {legend}</p>')
    body += groups_html(ctx, lambda heading, mine: goal_svg(ctx, heading, mine))
    body += "<h3>Surfaces no flow covers</h3>" + uncovered_surfaces(ctx)
    return section("Flow map", body)


# -- 2. evidence viewer ---------------------------------------------------------------------------

def artifact_kind(path):
    suffix, name = Path(path).suffix.lower(), Path(path).name.lower()
    if suffix in IMAGE_TYPES:
        return "screenshot"
    if suffix in VIDEO_TYPES:
        return "video"
    return "trace" if suffix == ".zip" and "trace" in name else "file"


def step_order(art):
    found = re.search(r"step-(\d+)", Path(art["path"]).name)
    return (0, int(found.group(1)), art["path"]) if found else (1, 0, art["path"])


def figure(ctx, receipt, art):
    """An <img> that points at the file by relative path, and only when it is really a capture of this run."""
    rel = art["path"]
    caption = safe(rel)
    found = re.search(r"step-(\d+)", Path(rel).name)
    label = (f"step {found.group(1)}: " if found else ("failure: " if "failure" in Path(rel).name.lower() else "")) + caption
    problem = capture_problem(ctx.root, receipt.get("run_id"), rel)
    path = ctx.page.resolve(rel)
    if problem is None and path is not None:
        try:
            if digest(path) != art.get("sha256"):
                problem = "changed since it was recorded (hash differs)"
        except OSError as exc:
            problem = str(exc)
    if problem is not None or path is None:
        return (f'<figure><figcaption>{label}<br><span class="muted">not shown as an image: '
                f'{safe(problem or "not a project file")}</span></figcaption></figure>')
    href = ctx.page.href(path)
    return (f'<figure><a href="{href}"><img src="{href}" alt="Screenshot {caption}" loading="lazy"></a>'
            f"<figcaption>{label}</figcaption></figure>")


def captures_html(ctx, receipt):
    arts = [a for a in dicts(receipt.get("artifacts")) if isinstance(a.get("path"), str)]
    kinds = defaultdict(list)
    for a in sorted(arts, key=step_order):
        kinds[artifact_kind(a["path"])].append(a)
    body = ""
    if kinds["screenshot"]:
        body += "<h5>Screenshots</h5>" + "".join(figure(ctx, receipt, a) for a in kinds["screenshot"])
    for key, title in (("video", "Video"), ("trace", "Trace (open with Playwright's trace viewer)"), ("file", "Other files")):
        if kinds[key]:
            body += f"<h5>{title}</h5><ul>" + "".join(f"<li>{ctx.page.link(a['path'])}</li>" for a in kinds[key]) + "</ul>"
    return body or '<p class="muted">The receipt lists no files.</p>'


def probe_ids(receipt):
    checks = receipt.get("outcome_checks")
    return {str(p.get("id")) for p in dicts(checks.get("probes"))} if isinstance(checks, dict) else set()


def assertions_html(receipt, source):
    ids, rows = probe_ids(receipt), ""
    for a in dicts(receipt.get("assertions")):
        passed = a.get("passed")
        word = "PASS" if passed is True else ("FAIL" if passed is False else "INVALID")
        cls = ""
        if a.get("source") == "runner":
            pid = a.get("probe_id")
            # The runner writes the label, but nothing signs it: it counts only if the receipt also records that probe.
            if source == EXECUTED and str(pid) in ids:
                origin, cls = f"checked by the runner: probe {safe(pid)}", ' class="runner"'
            else:
                origin = "claims to be a runner probe, but the receipt has no matching probe record"
        else:
            origin = "reported by the agent" if source == AGENT_REPORTED else "written by the test itself"
        cases = strings(a.get("case_ids"))
        rows += (f'<tr><td class="wrap">{safe(a.get("expected"))}</td><td class="wrap">{safe(a.get("observed"))}</td>'
                 f'<td><strong>{word}</strong></td><td{cls}>{origin}'
                 + (f'<br><span class="muted">cases {safe(", ".join(cases))}</span>' if cases else "") + "</td></tr>")
    if not rows:
        return "<p>The receipt has no assertions.</p>"
    return "<table><tr><th>Expected</th><th>Observed</th><th>Result</th><th>Where it came from</th></tr>" + rows + "</table>"


def outcome_html(receipt):
    checks = receipt.get("outcome_checks")
    if not isinstance(checks, dict):
        return ""
    body = "<h5>Outcome checks (runner probes)</h5>"
    if checks.get("skipped"):
        body += f'<p>Probes were not run: <span class="wrap">{safe(checks["skipped"])}</span></p>'
    rows = ""
    for p in dicts(checks.get("probes")):
        def seen(phase):
            value = p.get(phase)
            return safe(value.get("observed") if isinstance(value, dict) else value, 300)
        rows += (f'<tr><td>{safe(p.get("id"))} ({safe(p.get("kind"))})</td><td><strong>{safe(str(p.get("verdict")).upper())}</strong></td>'
                 f'<td class="wrap">{safe(p.get("backs"))}</td><td class="wrap">{seen("before")}</td><td class="wrap">{seen("after")}</td></tr>')
    if rows:
        body += ("<table><tr><th>Probe</th><th>Verdict</th><th>Backs this claim</th><th>Before the test</th>"
                 f"<th>After the test</th></tr>{rows}</table>")
    test_only = strings(checks.get("claimed_by_test_only"))
    if test_only:
        body += ('<p>Claimed by the test only (no runner probe backs them): <span class="wrap">'
                 + safe("; ".join(test_only)) + "</span></p>")
    return body


def finding_item(record, f, with_target=False):
    last = f["history"][-1] if f.get("history") else {}
    ended = ""
    if f.get("state") == "resolved":
        ended = f" (change: {safe(last.get('change'))})"
    elif f.get("state") == "accepted":
        ended = f" (accepted by {safe(last.get('by'))}: {safe(last.get('reason'))})"
    reviewer = record.get("reviewer") if isinstance(record.get("reviewer"), dict) else {}
    return (f'<li class="wrap"><strong>{safe(record.get("review_id"))}:{safe(f.get("id"))}</strong>'
            + (f" on {safe(f.get('target'))}" if with_target else "")
            + f' {safe(f.get("severity"))} {safe(f.get("kind"))}, <strong>{safe(f.get("state"))}</strong>{ended}<br>'
            f'{safe(f.get("statement"))}<br><span class="muted">review kind {safe(record.get("kind"))}; reviewer '
            f'{safe(reviewer.get("harness"))} / {safe(reviewer.get("model"))} (self-reported)</span></li>')


def findings_html(ctx, flow_id, run_id):
    records, problems = ctx.reviews(run_id)
    body = "".join(f'<li class="wrap">review record {safe(name)} is unusable ({safe(problem)}); its findings are not shown</li>'
                   for name, problem in problems)
    for record in records:
        body += "".join(finding_item(record, f) for f in dicts(record.get("findings")) if str(f.get("target")) == flow_id)
    return (f"<h5>Review findings for this run</h5><ul>{body}</ul>" if body else
            '<p class="muted">No review findings for this flow in this run.</p>')


def evidence_flow(ctx, number, flow):
    fid = str(flow.get("id"))
    title = flow.get("title") or flow.get("route") or "(no title)"
    receipt, problem = ctx.receipt(flow)
    head = f"{chip(flow)}<strong>{safe(fid)}</strong>: {safe(title)}"
    if receipt is None:
        what = ("No receipt is recorded for this flow: nothing was executed or observed, so there is no evidence to show."
                if problem == "no receipt recorded" else f"{problem}. Treat the flow as unverified.")
        return (f'<details><summary>{head} <span class="muted">(no evidence)</span></summary>'
                f'<span id="ev-{number}"></span><p class="wrap">{safe(what)}</p></details>')
    source = receipt.get("evidence_source")
    current = receipt.get("product_sha256") == ctx.current["product_sha256"]
    run_id = receipt.get("run_id")
    environment = receipt.get("environment") if isinstance(receipt.get("environment"), dict) else {}
    if source == AGENT_REPORTED:
        origin = (f"agent-reported: an agent says it walked the flow with {safe(receipt.get('tool') or 'its own tools')}; "
                  "no test was executed by the runner")
        command = "none. This walk cannot be rerun as is; write the flow as a test to get a reproduction command."
    else:
        origin = ("executed: the runner ran the flow's test command" if source == EXECUTED else
                  "no evidence_source: nothing says who produced this receipt, so the gate rejects it; rerun the flow"
                  if source is None else f"unknown source {safe(source)}")
        cmd = receipt.get("command")
        command = (f'<code class="wrap">{safe(shlex.join(str(c) for c in cmd))}</code> (run from the project root; test file '
                   f'{safe(receipt.get("test_file"))}, exit code {safe(receipt.get("exit_code"))})'
                   if isinstance(cmd, list) and cmd else "not recorded in the receipt")
    target = safe(environment.get("target")) + (f" ({safe(environment.get('description'))})" if environment.get("description") else "")
    rows = [("Evidence", origin), ("Receipt status", f"<strong>{safe(receipt.get('status'))}</strong>"),
            ("Recorded at", safe(receipt.get("recorded_at"))), ("Run", safe(run_id)), ("Target", target),
            ("Product", "matches the current product" if current else
             "<strong>NOT the current product: this receipt is stale</strong> (the checker decides what that means for the verdict)"),
            ("Reproduce", command)]
    body = '<dl class="meta">' + "".join(f'<dt>{k}</dt><dd class="wrap">{v}</dd>' for k, v in rows) + "</dl>"
    body += "<h5>Assertions</h5>" + assertions_html(receipt, source) + outcome_html(receipt)
    steps = dicts(receipt.get("steps"))
    if steps:
        body += ("<h5>Steps the agent reports taking</h5><ol>" + "".join(
            f'<li class="wrap">{safe(s.get("do"))}'
            + (f'<br><span class="muted">saw: {safe(s.get("saw"))}</span>' if s.get("saw") else "") + "</li>" for s in steps) + "</ol>")
    body += captures_html(ctx, receipt) + findings_html(ctx, fid, run_id)
    return (f'<details><summary>{head} <span class="muted">({esc(source_word(source))}, receipt '
            f'{safe(receipt.get("status"))}, {safe(receipt.get("recorded_at"))})</span></summary>'
            f'<span id="ev-{number}"></span>{body}</details>')


def other_findings(ctx):
    """Review findings, for the runs shown, whose target is not a flow of the registry."""
    flow_ids, runs, items = {str(f.get("id")) for f in ctx.flows}, [], ""
    for f in ctx.flows:
        receipt = ctx.receipt(f)[0]
        if receipt and receipt.get("run_id") not in runs:
            runs.append(receipt.get("run_id"))
    for run_id in runs:
        for record in ctx.reviews(run_id)[0]:
            items += "".join(finding_item(record, f, True) for f in dicts(record.get("findings"))
                             if str(f.get("target")) not in flow_ids)
    return f"<h3>Review findings not tied to a flow</h3><ul>{items}</ul>" if items else ""


def evidence_section(ctx):
    numbers = {id(f): n for n, f in enumerate(ctx.flows)}
    body = ('<p class="muted">Per flow: the receipt that flows.yaml points to. Text from receipts is redacted with the '
            'same helper as ct.py export, which is pattern-based and can miss a secret. Screenshots are shown from their '
            'files by relative path, never embedded; videos, traces and other files are links. A screenshot is shown '
            'only if its file is still an image saved under that run and its hash still matches the receipt.</p>')
    body += groups_html(ctx, lambda heading, mine: "".join(evidence_flow(ctx, numbers[id(f)], f) for f in mine))
    return section("Evidence viewer", body + other_findings(ctx))


# -- 3. history -----------------------------------------------------------------------------------

def load_history_module():
    spec = importlib.util.spec_from_file_location("ct_history", Path(__file__).resolve().with_name("ct-history.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def strip_html(receipts):
    shown = receipts[-STRIP_LIMIT:]
    cells = "".join(
        f'<span class="cell c-{r["status"]}{" agent" if r["evidence_source"] == AGENT_REPORTED else ""}" '
        f'title="{esc(r["run_id"])} {esc(r["recorded_at"])} {esc(source_word(r["evidence_source"]))}">'
        f'{"P" if r["status"] == "pass" else "F"}{"*" if r["evidence_source"] == AGENT_REPORTED else ""}</span>' for r in shown)
    more = f' <span class="muted">(+{len(receipts) - len(shown)} earlier)</span>' if len(receipts) > len(shown) else ""
    return f'<div class="strip">{cells}</div>{more}'


def receipt_table(receipts):
    rows = "".join(
        f'<tr><td class="wrap">{esc(r["run_id"])}</td><td>{esc(r["recorded_at"])}</td><td><strong>{esc(r["status"].upper())}</strong></td>'
        f'<td>{esc(source_word(r["evidence_source"]))}{" (ledger only)" if r.get("source") == "ledger" else ""}</td>'
        f'<td><code>{esc(str(r["product_sha256"])[:12])}</code></td><td><code>{esc(str(r.get("test_sha256") or "none")[:12])}</code></td></tr>'
        for r in reversed(receipts[-STRIP_LIMIT:]))
    return ("<table><tr><th>Run</th><th>Recorded</th><th>Result</th><th>Evidence</th><th>Product</th><th>Test</th></tr>"
            + rows + "</table>")


def history_rows(ctx, report):
    by_id = {item["flow_id"]: item for item in report["flows"]}

    def render(heading, mine):
        rows = ""
        for f in mine:
            item = by_id.get(f.get("id")) if isinstance(f.get("id"), str) else None
            head = f"<td>{safe(f.get('id'))}: {safe(f.get('title') or f.get('route') or '(no title)')}</td>"
            stability = item["stability"] if item else {"label": "no_valid_receipts", "detail": "no valid receipt on record"}
            extra = ""
            if item and item["ledger_only_receipts"]:
                extra += f'<br><span class="muted">{item["ledger_only_receipts"]} from the ledger only (receipt gone)</span>'
            if item and item["invalid_receipts"]:
                extra += f'<br><span class="muted">{len(item["invalid_receipts"])} invalid receipt(s), not counted</span>'
            if item is None or not item["receipts"]:
                rows += (f'<tr>{head}<td><strong>{esc(stability["label"])}</strong><br><span class="muted wrap">'
                         f'{esc(stability["detail"])}</span>{extra}</td><td class="muted">no valid receipts</td></tr>')
                continue
            rows += (f'<tr>{head}<td><strong>{esc(item["stability"]["label"])}</strong><br>'
                     f'<span class="muted wrap">{esc(item["stability"]["detail"])}</span>{extra}</td>'
                     f'<td>{strip_html(item["receipts"])}<details><summary>{item["valid_receipts"]} valid receipts</summary>'
                     f'{receipt_table(item["receipts"])}</details></td></tr>')
        return f"<table><tr><th>Flow</th><th>Stability</th><th>Runs, oldest to newest</th></tr>{rows}</table>"
    return groups_html(ctx, render)


def observed_word(entry):
    """One assertion's observed value and result, redacted and escaped."""
    word = "passed" if entry.get("passed") is True else "failed"
    if entry.get("outcome"):
        word += f', {entry["outcome"]}'
    return f'“{safe(entry.get("observed"), 300)}” ({esc(word)})'


def step_word(step):
    return f'do “{safe(step.get("do"), 300)}”, saw “{safe(step.get("saw"), 300)}”'


def observed_changes(root, pairs):
    """Assertion- and step-level differences (ct_compare) for each flow with a valid receipt in both runs."""
    if not pairs:
        return ""
    changed, same, unknown = [], 0, []
    for fid, a, b in pairs:
        records, why = [], None
        for side, r in (("previous", a), ("latest", b)):
            if r.get("source") == "ledger":
                why = f"the {side} receipt is gone (known from the ledger only)"
                break
            found, problem = ct_compare.recorded(root, f'.clickthrough/runs/{r["run_id"]}/evidence/{r["attempt"]}/result.json')
            if problem:
                why = f"the {side} run: {problem}"
                break
            records.append(found)
        if why:
            unknown.append((fid, why))
            continue
        found = ct_compare.diff(*records)
        if ct_compare.unchanged(found):
            same += 1
        else:
            changed.append((fid, found))
    body = (f"<h4>Observed assertions and steps</h4><p>Of the {len(pairs)} flows with a valid receipt in both runs, "
            f"{len(changed)} recorded different assertions or steps, {same} recorded the same, and {len(unknown)} could "
            "not be compared. Assertions are matched by their expected text; steps by position. Text is redacted "
            "with the same helper as the rest of this page.</p>")
    rows = ""
    for fid, found in changed:
        items = [f'<li>“{safe(c["expected"], 300)}”: {observed_word(c["before"])} → {observed_word(c["after"])}</li>'
                 for c in found["changed"]]
        items += [f'<li>added: “{safe(c["expected"], 300)}”: {observed_word(c)}</li>' for c in found["added"]]
        items += [f'<li>removed: “{safe(c["expected"], 300)}”, was {observed_word(c)}</li>' for c in found["removed"]]
        for s in found["steps"]:
            if s["before"] is None:
                items.append(f'<li>step {s["step"]} added: {step_word(s["after"])}</li>')
            elif s["after"] is None:
                items.append(f'<li>step {s["step"]} removed: {step_word(s["before"])}</li>')
            else:
                items.append(f'<li>step {s["step"]}: {step_word(s["before"])} → {step_word(s["after"])}</li>')
        rows += f'<tr><td>{safe(fid)}</td><td class="wrap"><ul>{"".join(items)}</ul></td></tr>'
    if rows:
        body += f"<table><tr><th>Flow</th><th>What the latest run observed differently</th></tr>{rows}</table>"
    if unknown:
        body += ("<p>Not compared: " + "; ".join(f"{safe(fid)} ({safe(why)})" for fid, why in unknown) + ".</p>")
    return body


def compare_latest_two(hist, report, root):
    """Flows whose status differs between the latest two runs on record, using ct-history's own transition logic,
    and what each flow in both runs observed differently (ct_compare)."""
    stamps = {}
    for item in report["flows"]:
        for r in item["receipts"]:
            when = hist.parse_time(r["recorded_at"])
            stamps[r["run_id"]] = max(stamps.get(r["run_id"], when), when)
    runs = sorted(stamps, key=lambda k: (stamps[k], k))
    if len(runs) < 2:
        return ("<p>Fewer than two runs with valid receipts are on record, so there is nothing to compare.</p>"
                if runs else "<p>No run with a valid receipt is on record.</p>")
    before, after = runs[-2], runs[-1]

    def latest(item, run):
        found = [r for r in item["receipts"] if r["run_id"] == run]
        return found[-1] if found else None
    changed, same, one_side, product_moved, both, pairs = [], 0, 0, 0, 0, []
    for item in report["flows"]:
        a, b = latest(item, before), latest(item, after)
        if a is None or b is None:
            one_side += 1 if (a or b) else 0
            continue
        both += 1
        pairs.append((item["flow_id"], a, b))
        product_moved += a["product_sha256"] != b["product_sha256"]
        if a["status"] == b["status"]:
            same += 1
            continue
        step = hist.analyse_flow(item["flow_id"], [dict(r, _when=hist.parse_time(r["recorded_at"])) for r in (a, b)])["transitions"][0]
        changed.append((item["flow_id"], a, b, step))
    body = (f'<p>Previous run <code class="wrap">{esc(before)}</code> ({esc(stamps[before].isoformat())}), latest run '
            f'<code class="wrap">{esc(after)}</code> ({esc(stamps[after].isoformat())}). {both} flows have a valid receipt in both: '
            f'{len(changed)} changed status, {same} did not. The product fingerprint differs between the two runs for '
            f'{product_moved} of those {both}. {one_side} flows have a valid receipt in only one of the two runs.</p>')
    if not changed:
        return body + "<p>No flow changed status between these two runs.</p>" + observed_changes(root, pairs)
    rows = ""
    for fid, a, b, step in changed:
        test_text = ("not applicable (an agent-reported receipt has no test)" if a["test_sha256"] is None and b["test_sha256"] is None
                     else ("yes" if "test" in step["changed"] else "no"))
        reading = ("same product, same test, same evidence source, different result: flaky" if step["verdict"] == "flaky"
                   else "changed: " + ", ".join(step["changed"]))
        rows += (f'<tr><td>{safe(fid)}</td><td><strong>{esc(a["status"].upper())}</strong> ({esc(source_word(a["evidence_source"]))})</td>'
                 f'<td><strong>{esc(b["status"].upper())}</strong> ({esc(source_word(b["evidence_source"]))})</td>'
                 f'<td>{"yes" if "product" in step["changed"] else "no"}</td><td>{esc(test_text)}</td><td class="wrap">{esc(reading)}</td></tr>')
    return body + ("<table><tr><th>Flow</th><th>Previous</th><th>Latest</th><th>Product changed</th><th>Test changed</th>"
                   f"<th>Reading</th></tr>{rows}</table>" + observed_changes(root, pairs))


def history_section(ctx):
    try:
        hist = load_history_module()
        report = hist.flows_report(ctx.root)
        compared = compare_latest_two(hist, report, ctx.root)
        rows = history_rows(ctx, report)
    except (Exception, SystemExit) as exc:  # missing or broken history never reads as a pass
        return section("History", f'<p>History is unavailable: <span class="wrap">{safe(exc)}</span>. '
                       "Nothing here should be read as stable.</p>")
    body = ('<p class="muted">From ct-history.py: valid receipts only, in time order. P is a pass, F a fail, * an agent-reported '
            'receipt (nothing was executed). A flow is stable only after three executed receipts in a row. A receipt '
            'that failed validation is counted separately and never as a pass or a fail.</p>')
    body += "<h3>Latest two runs compared</h3>" + compared + "<h3>Run history per flow</h3>" + rows
    bad = len(report["unattributed_invalid_receipts"])
    if bad or report["ledger_problems"] or report["ledger_conflicts"]:
        body += (f'<p class="muted">{bad} unreadable receipts could not be tied to a flow; {len(report["ledger_problems"])} '
                 f'ledger lines were skipped; {len(report["ledger_conflicts"])} ledger entries disagree with their receipt.</p>')
    return section("History", body)


def graph_section(page, graph):
    """The product graph, as text: what the graph page draws, and a link to it. The page itself has script (a hashed
    inline one); this page keeps none."""
    if graph is None:
        return section("Product graph", '<p class="muted">Not generated (--no-graph).</p>')
    rel, data = graph
    lines = ct_graph_view.summary_lines(data) if ct_graph_view and data else [f"graph view unavailable: {GRAPH_IMPORT_ERROR}"]
    body = "<ul>" + "".join(f'<li class="wrap">{safe(line)}</li>' for line in lines) + "</ul>"
    if rel and page.resolve(rel):
        body += (f'<p>Open {page.link(rel)} to see it drawn: screens, actions and navigation by default, with '
                 'requirements, journeys, API calls, effects, data, evidence, failures and changes on request. It is '
                 'one local file with an inline script and no network requests.</p>')
    body += ('<p class="muted">The graph is a derived index: discovery is not proof, and it never decides readiness. '
             'The verdict above comes from ct-check.py alone.</p>')
    return section("Product graph", body)


def graph_page_path(out):
    return out.with_name("graph.html" if out.name == "dashboard.html" else out.stem + "-graph.html")


def write_graph_page(root, out):
    """Write the graph view next to the dashboard; (project-relative path or None, data). Never raises."""
    if ct_graph_view is None:
        return None, None
    try:
        path = graph_page_path(out)
        text, data = ct_graph_view.build_page(root)
        ct_graph_view.write_page(path, text)
        return os.path.relpath(path, root).replace(os.sep, "/"), data
    except Exception as exc:  # the dashboard comes first
        return None, ct_graph_view.unavailable(f"the graph page could not be written ({type(exc).__name__})")


def build(root, out_dir, graph=None):
    page = Page(root, out_dir)
    ct = root / ".clickthrough"
    check = run_checker(root)
    data = load_yaml(ct / "flows.yaml")
    flows = dicts(data.get("flows"))
    personas = {str(p.get("id")): p.get("name") for p in dicts(data.get("personas"))}
    bugs = dicts(load_yaml(ct / "bugs.yaml").get("bugs"))
    checks = dicts(load_yaml(ct / "coverage.yaml").get("checks"))
    current = current_identity(root)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    ctx = Context(root, page, current, data, flows)

    parts = []
    if check["errors"]:
        parts.append(section("Audit invalid or stale: the checker reported errors",
                             '<div class="errors bad"><p>Do not rely on anything below until these are fixed.</p>'
                             + errors_html(check["errors"]) + "</div>"))
    parts += [verdict_section(check, current, stamp), counts_section(flows), flow_map_section(ctx),
              graph_section(page, graph), goals_section(page, data, flows, personas), evidence_section(ctx), history_section(ctx),
              bugs_section(page, bugs), coverage_section(checks)]
    validation = ("<p>No errors reported.</p>" if not check["errors"] else '<p>Errors are listed at the top of this page.</p>')
    if check["warnings"]:
        validation += "<h3>Warnings (do not fail the check)</h3>" + errors_html(check["warnings"])
    parts += [section("Checker errors and warnings", validation), fingerprint_section(root, flows, current)]
    name = (data.get("product") or {}).get("name") if isinstance(data.get("product"), dict) else None
    nav = ('<nav aria-label="Sections"><ul><li><a href="#flow-map">Flow map</a></li>'
           '<li><a href="#product-graph">Product graph</a></li><li><a href="#evidence-viewer">Evidence viewer</a></li><li><a href="#history">History</a></li></ul></nav>')
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">'
            '<meta name="referrer" content="no-referrer">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src \'self\'">'
            f"<title>Clickthrough audit dashboard</title><style>{CSS}</style></head><body>"
            f"<h1>Clickthrough audit{': ' + esc(name) if name else ''}</h1>"
            f'<p class="muted">A local view of private audit data. Generated {esc(stamp)}; it does not update itself. '
            'Do not share or publish it without reviewing it.</p>' + nav
            + "".join(parts) + "</body></html>")


def unbuilt_page(exc):
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Clickthrough audit dashboard</title>'
            '</head><body><h1>The dashboard could not be built</h1>'
            f'<p>{safe(f"{type(exc).__name__}: {exc}")}</p>'
            '<p>This page says nothing about readiness. Run ct-check.py for the verdict.</p></body></html>')


def resolve_output(root, out):
    """Only inside .clickthrough/runs/: anywhere else the page would count as product
    content and make the audit it shows stale. Relative paths are read from the project."""
    runs = (root / ".clickthrough" / "runs").resolve()
    path = (root / out).resolve() if out else runs / "dashboard.html"
    if path == runs or not path.is_relative_to(runs):
        raise ValueError(f"refusing to write outside .clickthrough/runs/: {out}")
    if path.suffix.lower() != ".html" or path.is_dir():
        raise ValueError("output must be a .html file path")
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", default=".")
    parser.add_argument("--out", help="a .html path inside .clickthrough/runs/, relative to --project "
                        "(default: .clickthrough/runs/dashboard.html)")
    parser.add_argument("--no-graph", action="store_true",
                        help="do not write the product graph page (graph.html, or NAME-graph.html, next to --out)")
    args = parser.parse_args(argv)
    root = Path(args.project).resolve()
    try:
        if not root.is_dir():
            raise ValueError(f"project is not a directory: {args.project}")
        out = resolve_output(root, args.out)
    except ValueError as exc:
        print(f"ct-dashboard: {exc}", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        graph = None if args.no_graph else write_graph_page(root, out)
        text, status = build(root, out.parent.resolve(), graph), 0
    except Exception as exc:  # the earlier page may say READY: replace it rather than leave it standing
        print(f"ct-dashboard: the page could not be built: {type(exc).__name__}: {exc}", file=sys.stderr)
        text, status = unbuilt_page(exc), 1
    fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=".ct-")
    try:
        # replace: test-written text can hold half an emoji (a lone surrogate), which is not encodable.
        with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as stream:
            stream.write(text)
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print(out)
    return status


if __name__ == "__main__":
    sys.exit(main())
