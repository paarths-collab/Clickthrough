#!/usr/bin/env python3
"""Write one local, self-contained HTML page showing where an audit stands.

Usage:
    python3 ct-dashboard.py [--project .] [--out PATH]

The verdict and its errors come from `ct-check.py --json`, run as a child
process; this script never decides readiness itself. Everything else is read
from .clickthrough/flows.yaml, bugs.yaml, coverage.yaml and the execution
receipts the flows point to. The page has inline CSS, no JavaScript and no
network requests. Registry text is untrusted: it is HTML-escaped, and only
existing project-relative files are linked. The default output is
.clickthrough/runs/dashboard.html (private, Git-ignored).
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import identity, local_file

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

    def link(self, rel):
        """A link only for an existing, non-empty-path file inside the project; otherwise plain text."""
        label = esc(rel)
        try:
            if (not isinstance(rel, str) or not rel or Path(rel).is_absolute() or SCHEME.match(rel)
                    or ".." in Path(rel).parts):
                raise ValueError(rel)
            path = (self.root / rel).resolve()
            if not path.is_relative_to(self.root) or not path.is_file():
                raise ValueError(rel)
        except (ValueError, OSError):
            return f'<span class="wrap">{label}</span> <span class="muted">(not a project file, not linked)</span>'
        href = quote(os.path.relpath(path, self.base).replace(os.sep, "/"), safe="/")
        return f'<a href="{href}" class="wrap">{label}</a>'

    def links(self, paths):
        paths = strings(paths)
        return "<ul>" + "".join(f"<li>{self.link(p)}</li>" for p in paths) + "</ul>" if paths else "none recorded"


def section(title, body):
    return f"<section><h2>{esc(title)}</h2>{body}</section>"


def verdict_section(check):
    verdict = check["verdict"]
    ready = verdict == "READY" and not check["errors"] and check.get("exit_code") == 0
    level = "ok" if ready else ("bad" if verdict.startswith("NOT READY") or check["errors"] else "warn")
    body = f'<p class="verdict {level}">{esc(verdict)}</p>'
    body += ('<p class="muted">This is the verdict ct-check.py reports; its reasons are in the text above and in the '
             'checker errors.</p>' if verdict != "READY" or check["errors"] else
             '<p class="muted">Reported by ct-check.py with no errors.</p>')
    return section("Verdict", body)


def errors_html(errors):
    return "<ul>" + "".join(f"<li class=\"wrap\">{esc(e)}</li>" for e in errors) + "</ul>"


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
    name = personas.get(persona)
    last = flow.get("last_run") if isinstance(flow.get("last_run"), dict) else {}
    evidence = strings(last.get("evidence"))
    rows = [("Persona", f"{esc(persona)}" + (f" ({esc(name)})" if name else "")),
            ("Priority", esc(flow.get("priority"))), ("Status", f"<strong>{esc(flow.get('status'))}</strong>"),
            ("Finding", esc(flow.get("finding")) if flow.get("finding") else "none recorded")]
    for key, label in (("failure_class", "Failure class"), ("bug", "Bug"), ("confidence", "Confidence")):
        if flow.get(key):
            rows.append((label, esc(flow[key])))
    rows.append(("Evidence", page.links(evidence)))
    if last.get("result"):
        rows.append(("Result receipt", page.link(last["result"])))
    items = "".join(f"<dt>{label}</dt><dd>{value}</dd>" for label, value in rows)
    title = flow.get("title") or flow.get("route") or "(no title)"
    return f'<article class="flow"><h4>{esc(flow.get("id"))}: {esc(title)}</h4><dl>{items}</dl></article>'


def goals_section(page, data, flows, personas):
    by_goal = defaultdict(list)
    for f in flows:
        by_goal[f.get("goal")].append(f)
    body, seen = "", set()
    for goal in dicts(data.get("goals")):
        gid = goal.get("id")
        seen.add(gid)
        mine = by_goal.get(gid, [])
        passed = sum(f.get("status") == "pass" for f in mine)
        summary = f"{passed} of {len(mine)} flows passed" + (f"; {len(mine) - passed} not passed or not run" if passed != len(mine) else "")
        body += (f"<h3>{esc(gid)}: {esc(goal.get('title') or '(no title)')}</h3>"
                 f'<p class="muted">{esc(summary)}</p>' + "".join(flow_card(page, f, personas) for f in mine))
    orphans = [f for f in flows if f.get("goal") not in seen]
    if orphans:
        body += "<h3>Flows whose goal is not registered</h3>" + "".join(flow_card(page, f, personas) for f in orphans)
    return section("Goals and flows", body or "<p>No goals or flows registered.</p>")


def bugs_section(page, bugs):
    if not bugs:
        return section("Bugs", "<p>No bugs registered in .clickthrough/bugs.yaml.</p>")

    def card(b):
        flows = ", ".join(esc(f) for f in strings(b.get("flows"))) or "none listed"
        known = esc(b.get("how_known")) + (f", confidence {esc(b.get('confidence'))}" if b.get("confidence") else "")
        where = f"<br>Where: {esc(b['where'])}" if b.get("where") else ""
        return (f'<li class="wrap"><strong>{esc(b.get("id"))}</strong>: {esc(b.get("title"))}<br>'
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
        detail = esc(c.get("reason")) if c.get("reason") else (esc(c.get("expected")) if c.get("expected") else "")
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


def fingerprint_section(root, flows):
    try:
        current = identity(root)
    except OSError:
        current = {"commit": "unknown", "product_sha256": "unknown"}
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


def build(root, out_dir):
    page = Page(root, out_dir)
    ct = root / ".clickthrough"
    check = run_checker(root)
    data = load_yaml(ct / "flows.yaml")
    flows = dicts(data.get("flows"))
    personas = {p.get("id"): p.get("name") for p in dicts(data.get("personas"))}
    bugs = dicts(load_yaml(ct / "bugs.yaml").get("bugs"))
    checks = dicts(load_yaml(ct / "coverage.yaml").get("checks"))

    parts = []
    if check["errors"]:
        parts.append(section("Audit invalid or stale: the checker reported errors",
                             '<div class="errors bad"><p>Do not rely on anything below until these are fixed.</p>'
                             + errors_html(check["errors"]) + "</div>"))
    parts += [verdict_section(check), counts_section(flows), goals_section(page, data, flows, personas),
              bugs_section(page, bugs), coverage_section(checks)]
    validation = ("<p>No errors reported.</p>" if not check["errors"] else '<p>Errors are listed at the top of this page.</p>')
    if check["warnings"]:
        validation += "<h3>Warnings (do not fail the check)</h3>" + errors_html(check["warnings"])
    parts += [section("Checker errors and warnings", validation), fingerprint_section(root, flows)]
    name = (data.get("product") or {}).get("name") if isinstance(data.get("product"), dict) else None
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">'
            '<meta name="referrer" content="no-referrer">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
            f"<title>Clickthrough audit dashboard</title><style>{CSS}</style></head><body>"
            f"<h1>Clickthrough audit{': ' + esc(name) if name else ''}</h1>"
            f'<p class="muted">A local view of private audit data. Generated {esc(stamp)}; it does not update itself. '
            'Do not share or publish it without reviewing it.</p>'
            + "".join(parts) + "</body></html>")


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
    text = build(root, out.parent.resolve())
    fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=".ct-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
