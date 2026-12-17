#!/usr/bin/env python3
"""Present a Clickthrough gate result on a pull request.

Reads the JSON that `ct-check.py --json` prints (from a file, or by running the
checker in the project) and writes any of:

  * GitHub-flavoured Markdown for $GITHUB_STEP_SUMMARY (default when that is set)
  * GitHub workflow annotations (::error / ::warning) on standard output
  * JUnit XML for other CI systems

Four outcomes, never blurred together: READY, NOT READY, CANNOT TELL (not a pass
and not a confirmed failure) and ERROR (no trustworthy result: the checker did
not run, its output is missing or invalid, has a field of the wrong type, or
contradicts itself). A READY summary is written only when the JSON says READY,
every flow's status is pass or fail (the checker's meaning of tested), nothing
blocking is listed, and the checker's exit status (when known) agrees. The
checker's independent-review notice is shown next to the verdict, so READY is
never presented without "no current independent review on record" when the
checker said so. `--require-review` goes further: READY then needs a current
review. Review records live under .clickthrough/runs/, which is Git-ignored, so
a fresh CI checkout has none: there the flag can only ever give CANNOT TELL,
and without it a CI verdict cannot see findings left open on a developer machine.

Exit status: 0 READY, 2 NOT READY or CANNOT TELL, 1 ERROR (or an output could not
be written). It posts nothing to any API and needs no token. Every string that
came from the registry or the checker is redacted with ct_core.redact (secret
shapes, emails and phone numbers) and then escaped before it is written, in the
Markdown, the annotations and the JUnit XML alike.
"""
import argparse
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import plain_text, redact  # noqa: E402

READY, NOT_READY, CANNOT_TELL, ERROR = "READY", "NOT READY", "CANNOT TELL", "ERROR"
EXIT = {READY: 0, NOT_READY: 2, CANNOT_TELL: 2, ERROR: 1}
SENTENCE = {
    READY: "The checker found every P0 flow passing on current evidence. This is a verdict on recorded "
           "evidence, not a promise that the product has no bugs.",
    NOT_READY: "A flow that was run, or a confirmed finding, shows the product failing. Do not treat this "
               "change as release-ready.",
    CANNOT_TELL: "The evidence is incomplete, stale or invalid, so the checker cannot say whether the "
                 "product works. This is not a pass, and it is not a confirmed failure either.",
    ERROR: "There is no trustworthy result, so nothing here may be read as a pass.",
}
# ct-check.py counts a flow as tested only when its status is pass or fail; any other
# status (untested, unverified, blocked, likely_broken, missing) keeps it from READY.
TESTED = ("pass", "fail")
NO_CURRENT_REVIEW = "no current independent review on record"  # ct-check.py's own wording
ORDER = {"fail": 0, "likely_broken": 1, "blocked": 2, "unverified": 3, "untested": 4}
SERIOUS = ("critical", "high")
MAX_TEXT = 300      # characters of any one registry string
MAX_ROWS = 100      # flows in the table (a step summary is limited to 1 MiB)
MAX_ITEMS = 20      # bullets per section
MAX_ANNOTATIONS = 10  # GitHub shows 10 error and 10 warning annotations per step
CHECK_TIMEOUT = 600


# ---- escaping ---------------------------------------------------------------

def clean(value, limit=MAX_TEXT):
    """One line of plain text: redacted, no control, bidi or zero-width characters, bounded length.

    Every string the summary writes passes through here, so this is where secrets and personal data go.
    The invisible characters go first (ct_core.plain_text) and the line is joined, then it is redacted,
    then shortened: a secret split by a zero-width character or a control character is one secret
    when the patterns read it, and a shortened secret cannot slip past its pattern. The text is also
    redacted once as it came, before the line is joined, so what redaction hides in the raw text (a
    token after a BEL or a NUL, a header value running over U+2028) is hidden here too."""
    text = "" if value is None else value if isinstance(value, str) else str(value)
    text = redact(" ".join(plain_text(redact(text, personal=True)).split()), personal=True)
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


MD_ENTITY = {"&": "&amp;", "<": "&lt;", ">": "&gt;", ":": "&#58;", "@": "&#64;"}
MD_BACKSLASH = set("\\`*_{}[]()#+-.!|~$")


def md(value, limit=MAX_TEXT):
    """Text that Markdown and HTML renderers show literally.

    Colons become entities so no line can start with `::` (a workflow command if
    the summary is ever echoed) and `https:` cannot autolink; `@` cannot mention."""
    return "".join(MD_ENTITY.get(ch) or ("\\" + ch if ch in MD_BACKSLASH else ch) for ch in clean(value, limit))


def esc_data(text):
    """Annotation message, per the toolkit's escapeData."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def esc_prop(text):
    """Annotation property value, per the toolkit's escapeProperty."""
    return esc_data(text).replace(":", "%3A").replace(",", "%2C")


def annotation(level, title, message):
    return "::%s title=%s::%s" % (level, esc_prop(clean(title, 100)), esc_data(clean(message, 500)))


# ---- reading the checker's result --------------------------------------------

def classify(verdict):
    text = verdict.strip()
    if text == "READY" or text.startswith("READY ("):
        return READY
    if text.startswith("NOT READY"):
        return NOT_READY
    if text.startswith("CANNOT TELL"):
        return CANNOT_TELL
    return None


def strings(value):
    return [x for x in value if isinstance(x, str)] if isinstance(value, list) else []


def dicts(value):
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def text_or_none(value):
    return value is None or isinstance(value, str)


def shape_problems(data):
    """Fields that are present with the wrong type. The checker never writes these, so the output
    was not produced by it, or was altered, and nothing in it can be trusted."""
    problems = []

    def need(ok, message):
        if not ok:
            problems.append("The checker output has " + message + ".")
    for key in ("errors", "warnings"):
        if key in data:
            need(isinstance(data[key], list) and all(isinstance(x, str) for x in data[key]),
                 "`%s` that is not a list of strings" % key)
    for key in ("flows", "bugs"):
        if key in data:
            need(isinstance(data[key], list) and all(isinstance(x, dict) for x in data[key]),
                 "`%s` that is not a list of objects" % key)
    for f in dicts(data.get("flows")):
        need(isinstance(f.get("id"), (str, int)) and not isinstance(f.get("id"), bool), "a flow without an id")
        need(all(text_or_none(f.get(k)) for k in ("status", "evidence_source", "finding")),
             "a flow whose status, evidence_source or finding is not text")
    for b in dicts(data.get("bugs")):
        need(text_or_none(b.get("status")) and text_or_none(b.get("severity")), "a bug whose status or severity is not text")
    for key in ("coverage", "approvals"):
        if key in data:
            need(isinstance(data[key], dict), "`%s` that is not an object" % key)
    reviews = data.get("reviews")
    if reviews is not None:
        need(isinstance(reviews, dict), "`reviews` that is not an object")
        if isinstance(reviews, dict):
            need(isinstance(reviews.get("status"), str) and text_or_none(reviews.get("notice")),
                 "a `reviews` block without a text status and notice")
            for key in ("open_blocking", "open_other"):
                need(isinstance(reviews.get(key, []), list) and all(isinstance(x, dict) for x in reviews.get(key, [])),
                     "`reviews.%s` that is not a list of objects" % key)
    return problems


def review_notice(reviews):
    """The line that says whether an independent review is on record; never empty when none is current."""
    if not reviews:
        return ""
    notice = reviews.get("notice") or ""
    if reviews.get("status") != "current" and NO_CURRENT_REVIEW not in notice:
        notice = NO_CURRENT_REVIEW + (": " + notice if notice else "")
    return notice


def open_review_findings(reviews):
    found = dicts((reviews or {}).get("open_blocking")) + dicts((reviews or {}).get("open_other"))
    return ["%s (%s): %s" % (f.get("finding"), f.get("severity") or "no severity", f.get("statement") or "no statement")
            for f in found]


def interpret(text, exit_code=None, stderr="", require_review=False):
    """Turn the checker's stdout (and exit status, if known) into a result dict.

    With `require_review`, a READY without a current independent review is not trusted: the
    checker run with --require-review never says READY then, so such output was made without
    the flag, or altered."""
    result = {"kind": ERROR, "verdict": "", "problems": [], "errors": [], "warnings": [], "flows": [],
              "coverage": {}, "bugs": [], "approvals": {}, "reviews": None, "exit_code": exit_code, "stderr": stderr}
    problems = result["problems"]
    data = None
    if not text or not text.strip():
        problems.append("The checker produced no output.")
    else:
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            problems.append("The checker output is not valid JSON.")
    if data is not None and not isinstance(data, dict):
        problems.append("The checker output is not a JSON object.")
        data = None
    if exit_code is not None and exit_code not in (0, 1, 2):
        problems.append("The checker exited with status %s, which it never uses (a crash or a signal)." % exit_code)
    if data is None:
        return result
    verdict = data.get("verdict")
    kind = classify(verdict) if isinstance(verdict, str) else None
    if kind is None:
        problems.append("The checker output has no recognised verdict.")
        return result
    shape = shape_problems(data)
    if shape:
        problems.extend(shape)
        return result
    result.update(verdict=verdict, errors=strings(data.get("errors")), warnings=strings(data.get("warnings")),
                  flows=dicts(data.get("flows")), bugs=dicts(data.get("bugs")),
                  coverage=data.get("coverage") if isinstance(data.get("coverage"), dict) else {},
                  approvals=data.get("approvals") if isinstance(data.get("approvals"), dict) else {},
                  reviews=data.get("reviews"))
    if kind == READY:
        serious = [b for b in result["bugs"] if b.get("status") in ("open", "wont_fix") and b.get("severity") in SERIOUS]
        if result["errors"]:
            problems.append("The JSON says READY but also lists errors.")
        if exit_code not in (None, 0):
            problems.append("The JSON says READY but the checker exited with status %s." % exit_code)
        if not result["flows"]:
            problems.append("The JSON says READY but lists no flows.")
        if any(f.get("status") not in TESTED for f in result["flows"]):
            problems.append("The JSON says READY but lists flows that were never verified (status not pass or fail).")
        if serious:
            problems.append("The JSON says READY but lists open critical or high bugs.")
        if result["reviews"] and dicts(result["reviews"].get("open_blocking")):
            problems.append("The JSON says READY but lists open blocking review findings.")
        if require_review and (not isinstance(result["reviews"], dict) or result["reviews"].get("status") != "current"):
            problems.append("The JSON says READY but a current independent review was required (--require-review) "
                            "and none is on record.")
        elif require_review and not (isinstance(result["reviews"].get("required_review_ids"), list)
                                     and result["reviews"]["required_review_ids"]):
            problems.append("The JSON says READY but --require-review needs a current evidence review recorded by "
                            "ct-review.py launch that lists what it examined, and none is on record.")
    if problems:
        return result
    result["kind"] = kind
    return result


def run_checker(project, accept_agent_reported, require_review=False, accept_deployed_target=False,
                accept_suite_command=False, accept_self_reported_review=False):
    checker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ct-check.py")
    command = [sys.executable, checker, "--json", "--require-ready"]
    if accept_agent_reported:
        command.append("--accept-agent-reported")
    if accept_suite_command:
        command.append("--accept-suite-command")
    if accept_deployed_target:
        command.append("--accept-deployed-target")
    if require_review:
        command.append("--require-review")
    if accept_self_reported_review:
        command.append("--accept-self-reported-review")
    try:
        done = subprocess.run(command, cwd=project, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=CHECK_TIMEOUT, universal_newlines=True,
                              encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return interpret("", None, "The checker did not finish within %d seconds." % CHECK_TIMEOUT)
    except OSError as exc:
        return interpret("", None, "The checker could not be started: %s" % exc)
    return interpret(done.stdout, done.returncode, done.stderr, require_review)


def load_file(path, exit_code, require_review=False):
    try:
        if path == "-":
            text = sys.stdin.read()
        else:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
    except OSError as exc:
        return interpret("", exit_code, "Cannot read the checker output: %s" % exc.strerror)
    return interpret(text, exit_code, require_review=require_review)


# ---- derived facts -------------------------------------------------------------

def not_checked(flow):
    """A step could not run: the status says `fail`, but nothing was observed to fail (ct-check.py)."""
    return flow.get("outcome") == "not_checked"


def flow_evidence(flow):
    if not_checked(flow):
        return "not executed"
    source = flow.get("evidence_source")
    if source == "executed":
        return "executed"
    if source == "agent_reported":
        return "agent-reported"
    return "unknown" if flow.get("status") == "pass" else "not executed"


def flow_order(flow):
    """Problems first, then agent-reported passes, then executed passes."""
    status = flow.get("status")
    if not_checked(flow):
        return ORDER["unverified"]
    if status == "pass":
        return 6 if flow_evidence(flow) == "executed" else 5
    return ORDER.get(status, 4) if isinstance(status, str) else 4


def serious_bugs(result):
    return [b for b in result["bugs"] if b.get("status") in ("open", "wont_fix") and b.get("severity") in SERIOUS]


def blocking_reasons(result):
    reasons = []
    verdict = result["verdict"].strip()
    if result["kind"] != READY and verdict:
        reasons.append(verdict)
    reasons.extend(result["errors"])
    return reasons


def problem_flows(result):
    return [f for f in result["flows"] if f.get("status") == "fail" and not not_checked(f)]


# ---- Markdown ---------------------------------------------------------------------

def bullets(items, total=None):
    lines = ["- " + md(x) for x in items[:MAX_ITEMS]]
    extra = (total if total is not None else len(items)) - MAX_ITEMS
    if extra > 0:
        lines.append("- and %d more" % extra)
    return lines


def render_markdown(result):
    kind = result["kind"]
    out = ["## Clickthrough: " + kind, "", SENTENCE[kind], ""]
    if kind == ERROR:
        out.append("### Why there is no result")
        out.append("")
        out.extend(bullets(result["problems"]))
        if result["exit_code"] is not None:
            out.append("- Checker exit status: %s" % md(result["exit_code"]))
        # Redacted whole first: a private key spread over lines is one match, not five innocent-looking ones.
        for line in [x for x in redact(result["stderr"], personal=True).splitlines() if x.strip()][-5:]:
            out.append("- Checker said: " + md(line, 200))
        out.append("")
        out.append("Run the checker locally to see the cause: `python3 .clickthrough/bin/ct-check.py --require-ready`.")
        return "\n".join(out) + "\n"

    out.append("Checker verdict: **%s**" % md(result["verdict"]))
    out.append("")
    notice = review_notice(result["reviews"])
    if notice:
        # Next to the verdict, so nobody reads READY as independently reviewed.
        out.append("Independent review: " + md(notice, 400))
        out.append("")
    if kind == READY and any(flow_evidence(f) == "agent-reported" for f in result["flows"]):
        out.append("Some passes were reported by an agent with its own tools and were not executed by a test. "
                   "They are marked below and were accepted explicitly.")
        out.append("")
    reasons = blocking_reasons(result)
    if reasons:
        out.append("### What is blocking")
        out.append("")
        out.extend(bullets(reasons))
        out.append("")

    flows = sorted(result["flows"], key=flow_order)
    out.append("### Flows")
    out.append("")
    if flows:
        out.append("| Flow | Status | Evidence | Finding |")
        out.append("| --- | --- | --- | --- |")
        for f in flows[:MAX_ROWS]:
            status = md("not checked" if not_checked(f) else f.get("status") if f.get("status") is not None else "untested")
            out.append("| %s | %s | %s | %s |" % (md(f.get("id"), 80), status, flow_evidence(f), md(f.get("finding"), 160)))
        if len(flows) > MAX_ROWS:
            out.append("")
            out.append("%d more flows not shown." % (len(flows) - MAX_ROWS))
    else:
        out.append("No flows were reported.")
    out.append("")

    findings = open_review_findings(result["reviews"])
    if findings:
        out.append("### Open review findings")
        out.append("")
        out.extend(bullets(findings))
        out.append("")

    serious = serious_bugs(result)
    if serious:
        out.append("### Open critical and high bugs")
        out.append("")
        out.append("| Bug | Severity | Status |")
        out.append("| --- | --- | --- |")
        for b in serious[:MAX_ROWS]:
            out.append("| %s | %s | %s |" % (md(b.get("id"), 80), md(b.get("severity")), md(b.get("status"))))
        out.append("")

    cov = result["coverage"]
    if cov:
        counts = {str(k): v for k, v in cov.items() if k not in ("total", "executed", "agent_reported") and isinstance(v, int)}
        gaps = {k: v for k, v in counts.items() if k not in ("pass", "fail") and v}
        executed = cov.get("executed", "?")
        unchecked = sum(not_checked(f) for f in result["flows"])
        if unchecked:  # the checker's count includes them
            gaps["not checked"] = unchecked
            if isinstance(executed, int):
                executed = min(executed, sum(f.get("status") in TESTED and flow_evidence(f) == "executed"
                                             for f in result["flows"]))
        out.append("### Coverage")
        out.append("")
        out.append("- Executed by a test: %s of %s flows" % (md(executed), md(cov.get("total", "?"))))
        if cov.get("agent_reported"):
            out.append("- Agent-reported, not executed: %s" % md(cov.get("agent_reported")))
        if gaps:
            out.append("- Not verified: " + ", ".join("%s %s" % (md(k), md(v)) for k, v in sorted(gaps.items())))
        out.append("")

    ap = result["approvals"]
    pending = []
    if ap.get("plan") not in (None, "approved"):
        pending.append("Plan approval: %s" % ap.get("plan"))
    pending.extend("Entry without current approval: %s" % x for x in strings(ap.get("plan_gaps")))
    pending.extend("P0 case not approved: %s" % x for x in strings(ap.get("unapproved_p0_cases")))
    pending.extend("Case not approved: %s" % x for x in strings(ap.get("unapproved_cases")))
    if pending:
        out.append("### Approvals outstanding")
        out.append("")
        out.extend(bullets(pending))
        out.append("")

    if result["warnings"]:
        out.append("### Warnings")
        out.append("")
        out.extend(bullets(result["warnings"]))
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n"


# ---- annotations --------------------------------------------------------------------

def render_annotations(result):
    kind = result["kind"]
    errors, warnings = [], []
    if kind == ERROR:
        errors.extend(result["problems"])
    elif kind != READY:
        errors.append(result["verdict"])
        errors.extend(result["errors"])
        errors.extend("Flow %s failed: %s" % (f.get("id"), f.get("finding") or "no finding recorded") for f in problem_flows(result))
        errors.extend("Bug %s (%s, %s) blocks release" % (b.get("id"), b.get("severity"), b.get("status")) for b in serious_bugs(result))
    warnings.extend(result["warnings"])
    if kind == READY and any(flow_evidence(f) == "agent-reported" for f in result["flows"]):
        warnings.insert(0, "Some passes were agent-reported, not executed by a test")
    notice = review_notice(result["reviews"])
    if kind != ERROR and notice and result["reviews"].get("status") != "current" and notice not in warnings:
        warnings.insert(0, notice)
    if kind != ERROR:
        warnings.extend("Open review finding " + f for f in open_review_findings(result["reviews"]))
    lines = []
    shown = errors[:MAX_ANNOTATIONS]
    for i, message in enumerate(shown):
        if i == len(shown) - 1 and len(errors) > len(shown):
            message = "%s (and %d more; see the job summary)" % (message, len(errors) - len(shown))
        lines.append(annotation("error", "Clickthrough: " + kind, message))
    for message in warnings[:MAX_ANNOTATIONS]:
        lines.append(annotation("warning", "Clickthrough warning", message))
    return lines


# ---- JUnit ----------------------------------------------------------------------------

def render_junit(result):
    kind = result["kind"]
    cases = []  # (classname, name, outcome, type, message)
    for f in result["flows"] if kind != ERROR else []:
        status, evidence = "not checked" if not_checked(f) else f.get("status"), flow_evidence(f)
        name = clean(f.get("id"), 120) or "unnamed flow"
        if status == "pass" and evidence == "executed":
            cases.append(("clickthrough.flows", name, "pass", "", ""))
        elif status == "pass":
            cases.append(("clickthrough.flows", name, "skipped", "",
                          "Passed, but %s: not executed by a test" % evidence))
        elif status == "fail":
            cases.append(("clickthrough.flows", name, "failure", "FLOW_FAILED", clean(f.get("finding"), 300) or "flow failed"))
        else:
            cases.append(("clickthrough.flows", name, "skipped", "",
                          "Not verified (%s): neither passed nor failed" % clean(status if status is not None else "untested", 40)))
    if kind == READY:
        gate = ("pass", "", "")
    elif kind == ERROR:
        gate = ("error", "NO_RESULT", "; ".join(clean(p, 200) for p in result["problems"]))
    elif kind == NOT_READY:
        gate = ("failure", "NOT_READY", clean(result["verdict"], 300))
    else:
        gate = ("failure", "CANNOT_TELL", clean(result["verdict"], 300))
    cases.append(("clickthrough.gate", "release verdict: " + kind, gate[0], gate[1], gate[2]))
    suite = ET.Element("testsuite", name="clickthrough", tests=str(len(cases)),
                       failures=str(sum(c[2] == "failure" for c in cases)),
                       errors=str(sum(c[2] == "error" for c in cases)),
                       skipped=str(sum(c[2] == "skipped" for c in cases)), time="0")
    for classname, name, outcome, ctype, message in cases:
        case = ET.SubElement(suite, "testcase", classname=classname, name=name, time="0")
        if outcome == "skipped":
            ET.SubElement(case, "skipped", message=message)
        elif outcome in ("failure", "error"):
            ET.SubElement(case, outcome, message=message, type=ctype)
    root = ET.Element("testsuites")
    root.append(suite)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True).decode("utf-8") + "\n"


# ---- command line -------------------------------------------------------------------------

class Parser(argparse.ArgumentParser):
    def error(self, message):  # exit 1 (ERROR), never 2, which means NOT READY or CANNOT TELL
        sys.stderr.write("ct-summary: %s\n" % message)
        sys.exit(1)


def write(path, text, append, make_parents=False):
    if path == "-":
        sys.stdout.write(text)
        sys.stdout.flush()
        return
    if make_parents:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a" if append else "w", encoding="utf-8", errors="replace") as handle:
        handle.write(text)


def main(argv=None):
    parser = Parser(description="Summarise `ct-check.py --json` for a pull request.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", metavar="FILE", help="ct-check.py --json output ('-' reads standard input)")
    source.add_argument("--run", action="store_true", help="run ct-check.py --json --require-ready in --project")
    parser.add_argument("--project", default=".", help="project root for --run (default: current directory)")
    parser.add_argument("--exit-code", type=int, help="the checker's exit status, when you used --input")
    parser.add_argument("--accept-agent-reported", action="store_true", help="--run only: passed on to the checker")
    parser.add_argument("--accept-suite-command", action="store_true",
                        help="--run only: passed on to the checker, so passes recorded with ct.py run --suite-command "
                             "can count toward a qualified READY (never for a flow with a failure on record or of a bug marked "
                             "fixed)")
    parser.add_argument("--accept-deployed-target", action="store_true",
                        help="--run only: passed on to the checker, so passes against staging or production can count "
                             "toward a qualified READY (the checker does not check which build answered there)")
    parser.add_argument("--require-review", action="store_true",
                        help="a READY needs a current independent review: passed on to the checker with --run; with "
                             "--input, a READY without one is an ERROR. Review records live in the Git-ignored runs "
                             "folder, so use this on the machine that holds them, not in a fresh CI checkout")
    parser.add_argument("--accept-self-reported-review", action="store_true",
                        help="--run only: passed on to the checker, so with --require-review a review recorded by hand "
                             "(ct-review.py record) counts too")
    parser.add_argument("--markdown", metavar="FILE",
                        help="write Markdown here ('-' for standard output); default $GITHUB_STEP_SUMMARY, else standard output")
    parser.add_argument("--annotations", action="store_true", help="print ::error and ::warning annotations to standard output")
    parser.add_argument("--junit", metavar="FILE", help="write JUnit XML here")
    args = parser.parse_args(argv)
    if args.run and args.exit_code is not None:
        parser.error("--exit-code goes with --input")

    if args.run:
        result = run_checker(args.project, args.accept_agent_reported, args.require_review, args.accept_deployed_target,
                             args.accept_suite_command, args.accept_self_reported_review)
    else:
        result = load_file(args.input, args.exit_code, args.require_review)
    code = EXIT[result["kind"]]
    summary_env = os.environ.get("GITHUB_STEP_SUMMARY")
    md_path = args.markdown or summary_env or "-"
    failed = False
    try:
        write(md_path, render_markdown(result), append=(md_path == summary_env))
        if args.junit:
            # The runs folder is Git-ignored, so a fresh checkout has none when an early step failed.
            write(args.junit, render_junit(result), append=False, make_parents=True)
    except OSError as exc:
        sys.stderr.write("ct-summary: cannot write output: %s\n" % exc)
        failed = True
    if args.annotations:
        for line in render_annotations(result):
            print(line)
    sys.stderr.write("Clickthrough: %s\n" % result["kind"])
    return code or (1 if failed else 0)


if __name__ == "__main__":
    sys.exit(main())
