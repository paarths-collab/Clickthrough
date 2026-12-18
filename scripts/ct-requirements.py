#!/usr/bin/env python3
"""Record the product's stated requirements as verbatim quotes, and check them again later.

    ct-requirements.py scan    [--source PATH ...] [--tickets EXPORT ...] [--format gh|json] [--json]
    ct-requirements.py add     --source SRC --quote "TEXT" [--found-by agent|person] [--link ID ...] [--keep-text]
    ct-requirements.py add     --candidate KEY [KEY ...] | --all-candidates   [--tickets EXPORT ...] [--keep-text]
    ct-requirements.py requote RQ001 --quote "NEW TEXT" [--keep-text]
    ct-requirements.py link    RQ001 --to F003 [S001-C02 ...]
    ct-requirements.py unlink  RQ001 --from F003
    ct-requirements.py dismiss RQ007 --by "<who>" --reason "<why this is not a requirement to test>"
    ct-requirements.py check   [--tickets EXPORT ...] [--strict] [--json]

The agent or a person reads the documents and decides what is a requirement.
This tool keeps what they found honest:

- `scan` lists requirement-like statements in the intent sources (`must`,
  `shall`, `should`, `is required`, user stories, Gherkin scenarios, task-list
  items under an "Acceptance criteria" or "Requirements" heading), with file
  and line, that no record accounts for. It writes nothing.
- `add` records a requirement only when its quote is found in one paragraph,
  list item, table cell, heading or scenario of the cited file (whole words
  and numbers, after Markdown flattening, whitespace collapsing and case
  folding). A paraphrased or invented quote is refused, and so is one that looks like an
  email address, a phone number or a secret, because the ledger is committed.
- `link` maps a requirement to flows, cases, goals or surfaces that exist in
  `.clickthrough/flows.yaml`; `dismiss` records a person's reason it is not a
  requirement to test. A case whose `source` ends in `#RQ001` also maps RQ001.
- `check` re-reads every source: each quote is present, gone, its source is
  missing, or the source cannot be read here (a ticket export on another
  machine). Each record is mapped (to a flow, or to a case whose flow exists),
  goal_only, no_flow, unlinked, dismissed or link_unknown.

Ticket sources are local export files only (`gh issue list --json
number,title,body,url`, or a JSON list of objects with id, title, body and
url). The tool never connects to a ticket system or anything else. A ticket
record stores the ticket id, url, quote hash and a title cut to 80 characters;
the full quote only with `--keep-text`.

Everything is mechanical. Candidates are found by pattern; a requirement
written without these patterns is not found. A link is a claim recorded as
given; it does not show that the flow tests the requirement or that the product
meets it. Requirements are never read from code. Not part of the readiness gate.

The ledger is `.clickthrough/requirements.yaml`, written only by `add`,
`requote`, `link`, `unlink` and `dismiss`. It never holds approval: that stays
with `ct-approve.py`.

Exit codes: 0 nothing to report, 1 invalid input or a refused change, 3 check
found a problem (gone, source missing, unlinked, goal_only, no_flow,
link_unknown; new candidates and unread intent sources only with --strict).
Needs PyYAML.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import secret_found  # noqa: E402

try:
    import yaml
except ImportError:
    sys.exit("ct-requirements needs PyYAML: pip install pyyaml")

LEDGER = ".clickthrough/requirements.yaml"
REGISTRY = ".clickthrough/flows.yaml"
HEADER = ("# Requirements ledger, written by ct-requirements.py. Do not edit by hand:\n"
          "# use `ct-requirements.py add`, `requote`, `link`, `unlink` and `dismiss`.\n"
          "# Each quote was found verbatim in its source when it was added. This file is\n"
          "# an index of where stated requirements live and which flows they map to. It\n"
          "# never holds approval (that is ct-approve.py), and a mapping does not show the\n"
          "# flow tests the requirement or that the product meets it.\n")
RQ_ID = re.compile(r"RQ\d{3,}")
SHA = re.compile(r"[0-9a-f]{64}")
KINDS = ("must", "shall", "should", "required", "story", "gherkin", "criterion", "title", "agent", "person")
TITLE_MAX = 80
CANDIDATE_NOTE = ("Candidates are found by pattern; a requirement written without these patterns is not found "
                  "until someone adds it by quote.")
LINK_NOTE = ("A link is a claim recorded as given; it does not show that the flow tests the requirement "
             "or that the product meets it.")
LIMITS = [
    CANDIDATE_NOTE,
    LINK_NOTE,
    "Quotes are compared on whole words and numbers, after Markdown flattening, whitespace collapsing and case "
    "folding; meaning is not read. "
    "Two differently worded requirements that disagree are not detected.",
    "Requirements are not read from code. Ticket sources are local export files; no ticket system is contacted.",
    "The personal-data filter is best effort: it finds email addresses, phone numbers and secret patterns, "
    "not names, company names or addresses written in prose.",
    "This report is not part of the readiness gate.",
]
PROBLEM_QUOTE = ("gone", "source_missing", "source_unreadable")
PROBLEM_MAP = ("unlinked", "goal_only", "no_flow", "link_unknown")


class Invalid(Exception):
    pass


# ---- text -------------------------------------------------------------------

def norm(value):
    """Compare text ignoring case, runs of whitespace and trailing punctuation (ct-intent.py's rule)."""
    return re.sub(r"\s+", " ", str(value)).strip().rstrip(".!;:,").lower()


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


INLINE = [
    (re.compile(r"!\[([^\]]*)\]\([^)]*\)"), r"\1"),          # image: keep alt text
    (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),           # link: keep text, drop target
    (re.compile(r"\[([^\]]+)\]\[[^\]]*\]"), r"\1"),          # reference link
    (re.compile(r"<((?:https?|mailto):[^>\s]+)>"), r"\1"),    # autolink
    (re.compile(r"\\([\\`*_{}\[\]()#+\-.!|>~])"), r"\1"),     # backslash escapes
    (re.compile(r"`+"), ""),                                  # code ticks
    (re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1"), r"\2"),    # strong
    (re.compile(r"~~(?=\S)(.+?)(?<=\S)~~"), r"\1"),           # strikethrough
    (re.compile(r"(?<![\w*])\*(?=\S)([^*]+?)(?<=\S)\*(?![\w*])"), r"\1"),   # emphasis
    (re.compile(r"(?<![\w_])_(?=\S)([^_]+?)(?<=\S)_(?![\w_])"), r"\1"),
    (re.compile(r"\*\*|__"), ""),                             # strong markers left open across a line break
]
FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*([\w+-]*)")
ATX = re.compile(r"^\s{0,3}(#{1,6})\s+(.*)$")
SETEXT = re.compile(r"^\s{0,3}(=+|-+)\s*$")
QUOTE_MARK = re.compile(r"^\s{0,3}>\s?")
LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d{1,9}[.)])\s+(.*)$")
TASK = re.compile(r"^\[([ xX])\]\s+(.*)$")
TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
GHERKIN_HEAD = re.compile(r"^(Scenario(?: Outline)?|Example)\s*:", re.I)
GHERKIN_STEP = re.compile(r"^(Given|When|Then|And|But)\b")
GHERKIN_MORE = re.compile(r"^(Given|When|Then|And|But|Examples\s*:|\|)")
CRITERIA_HEADING = re.compile(r"acceptance criteria|requirements", re.I)
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\"'(\[]?[A-Z0-9])")
PATTERNS = [
    ("story", re.compile(r"\bas an?\s+[^,.]{1,80},?\s+I\s+(?:want|need|can|should|must|would like)\b", re.I)),
    ("must", re.compile(r"\bmust\b", re.I)),
    ("shall", re.compile(r"\bshall\b", re.I)),
    ("required", re.compile(r"\b(?:is|are)\s+required\b|\brequired\s+to\b", re.I)),
    ("should", re.compile(r"\bshould\b", re.I)),
]


def inline(text):
    for pattern, repl in INLINE:
        text = pattern.sub(repl, text)
    return text


def heading_text(match):
    """The text of an ATX heading without its closing #s. Not done in the pattern: that backtracks for minutes on a
    long run of spaces. As in CommonMark, trailing #s are a closing sequence only when a space or tab comes before
    them (or they are the whole heading): "## Support C#" keeps its "#", "## Title ##" loses both."""
    text = match.group(2).rstrip()
    bare = text.rstrip("#")
    if bare == "" or bare[-1] in " \t":
        return bare.rstrip()
    return text


def blocks(text):
    """Markdown flattened to blocks: dicts with line, text, kind (para, item, task, cell, heading, gherkin)
    and criteria (under an acceptance-criteria or requirements heading). List, quote and heading markers are
    removed, soft-wrapped lines are joined, emphasis, code ticks and link targets are dropped (link text kept),
    table cells become blocks of their own. Fenced and indented code is skipped, except a gherkin fence."""
    out, para, headings = [], None, []
    fence = None          # (char, length, gherkin)
    prev_blank, in_list, indented_code = True, False, False

    def flush():
        nonlocal para
        if para and para["parts"]:
            parts = para.pop("parts")
            para["text"], para["offsets"] = "", []
            for line_no, piece in parts:
                if para["text"]:
                    para["text"] += " "
                para["offsets"].append((len(para["text"]), line_no))
                para["text"] += piece.strip()
            para["criteria"] = any(CRITERIA_HEADING.search(h) for _, h in headings)
            out.append(para)
        para = None

    def start(kind, line_no, piece, wraps=False):
        nonlocal para
        flush()
        para = {"kind": kind, "line": line_no, "parts": [(line_no, piece)], "wraps": wraps}

    for line_no, raw in enumerate(text.splitlines(), 1):
        if fence:
            match = re.match(r"^\s*(`{3,}|~{3,})\s*$", raw)
            if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= fence[1]:
                flush()
                fence = None
                prev_blank = True
                continue
            if not fence[2]:
                continue
        else:
            match = FENCE.match(raw)
            if match:
                flush()
                fence = (match.group(1)[0], len(match.group(1)), match.group(2).lower() in ("gherkin", "feature", "cucumber"))
                if not re.match(r"^\s", raw):
                    in_list = False
                continue
        if not raw.strip():
            flush()
            prev_blank = True
            continue
        if indented_code or (not fence and prev_blank and not in_list and para is None
                             and re.match(r"^( {4}|\t)", raw)):
            if re.match(r"^( {4}|\t)", raw):
                indented_code = True
                continue
            indented_code = False
        line = raw
        while QUOTE_MARK.match(line):
            line = QUOTE_MARK.sub("", line, count=1)
        if not line.strip():
            flush()
            prev_blank = True
            continue
        was_blank, prev_blank = prev_blank, False
        heading = ATX.match(line)
        if heading:
            flush()
            level = len(heading.group(1))
            title = inline(heading_text(heading))
            headings[:] = [h for h in headings if h[0] < level] + [(level, title)]
            out.append({"kind": "heading", "line": line_no, "text": title.strip(),
                        "offsets": [(0, line_no)], "criteria": False})
            in_list = False
            continue
        if SETEXT.match(line) and not line.strip().startswith("|"):
            if para and para["kind"] == "para":
                level = 1 if line.strip()[0] == "=" else 2
                title = " ".join(p.strip() for _, p in para["parts"])
                headings[:] = [h for h in headings if h[0] < level] + [(level, title)]
                para["kind"] = "heading"
                flush()
            else:
                flush()     # a thematic break
            in_list = False
            continue
        stripped = line.strip()
        if para and para["kind"] == "gherkin" and not was_blank and GHERKIN_MORE.match(stripped) \
                and not GHERKIN_HEAD.match(stripped):
            para["parts"].append((line_no, inline(stripped)))
            continue
        if stripped.startswith("|") and stripped.count("|") >= 2:
            flush()
            in_list = False
            if TABLE_SEP.match(stripped):
                continue
            for cell in stripped.strip("|").split("|"):
                cell = inline(cell).strip()
                if cell:
                    out.append({"kind": "cell", "line": line_no, "text": cell, "offsets": [(0, line_no)],
                                "criteria": any(CRITERIA_HEADING.search(h) for _, h in headings)})
            continue
        if GHERKIN_HEAD.match(stripped) or GHERKIN_STEP.match(stripped):
            current = para["kind"] if para else None
            if GHERKIN_HEAD.match(stripped) or (GHERKIN_STEP.match(stripped).group(1) == "Given" and current != "gherkin"):
                start("gherkin", line_no, inline(stripped),
                      bool(para and not was_blank) and not GHERKIN_HEAD.match(stripped))
                continue
        item = LIST_ITEM.match(line)
        if item:
            content = item.group(1)
            task = TASK.match(content)
            if task:
                start("task", line_no, inline(task.group(2)))
            else:
                start("item", line_no, inline(content))
            in_list = True
            continue
        if para and not was_blank:
            if para["kind"] == "gherkin":
                para["kind"] = "para"     # prose that happened to start with "Given"
            para["parts"].append((line_no, inline(stripped)))
        else:
            start("para", line_no, inline(stripped))
            if not re.match(r"^\s", raw):
                in_list = False
    flush()
    # A gherkin "block" that never had a scenario head or a second step is ordinary prose, and one that began on a
    # wrapped line is the rest of the block above it.
    joined = []
    for block in out:
        if block["kind"] == "gherkin" and not GHERKIN_HEAD.match(block["text"]) \
                and len(block["offsets"]) < 2:
            block["kind"] = "para"
            if block.get("wraps"):
                above = joined[-1]
                above["offsets"].append((len(above["text"]) + 1, block["line"]))
                above["text"] += " " + block["text"]
                continue
        joined.append(block)
    return joined


# A match may not start or end inside a word or a number: "at most 10" is not in "at most 100" or "at most 10.5",
# and "who can" is not in "who can't".
WORD_START = r"(?<!\w)(?<!\w['\u2019-])(?<!\d[.,:])"
WORD_END = r"(?!\w|['\u2019-]\w|[.,:]\d|(?<=\d)%)"


def contains(text, quote):
    """Is `quote` in `text` as whole words and numbers?"""
    return re.search(WORD_START + re.escape(quote) + WORD_END, text) is not None


def flat_blocks(text):
    """The normalised text of each block. A quote has to lie inside one: two cells or two list items are not one
    statement."""
    return [norm(b["text"]) for b in blocks(text)]


def quoted(text, quote):
    return any(contains(block, quote) for block in flat_blocks(text))


def flat_quote(quote):
    """A quote flattened by the same rules, so a quote pasted with its Markdown still matches."""
    lines = []
    for line in str(quote).splitlines():
        while QUOTE_MARK.match(line):
            line = QUOTE_MARK.sub("", line, count=1)
        heading = ATX.match(line)
        if heading:
            line = heading_text(heading)
        item = LIST_ITEM.match(line)
        if item:
            line = item.group(1)
            task = TASK.match(line)
            if task:
                line = task.group(2)
        lines.append(inline(line.strip().strip("|")))
    return " ".join(lines)


def line_of(block, offset):
    line = block["line"]
    for start, number in block["offsets"]:
        if start <= offset:
            line = number
    return line


def kind_of(text):
    for kind, pattern in PATTERNS:
        if pattern.search(text):
            return kind
    return None


def candidates(text, source):
    """Requirement-like statements: (key, source, line, kind, text). Heuristic; see CANDIDATE_NOTE."""
    found = []
    for block in blocks(text):
        if block["kind"] == "heading":
            continue
        if block["kind"] == "gherkin":
            units = [(block["line"], block["text"], "gherkin")]
        elif block["kind"] == "task" and block["criteria"]:
            units = [(block["line"], block["text"], "criterion")]
        else:
            units, at = [], 0
            for piece in SENTENCE_END.split(block["text"]):
                offset = block["text"].find(piece, at)
                at = offset + len(piece)
                kind = kind_of(piece)
                if kind:
                    units.append((line_of(block, offset), piece.strip(), kind))
        for line, unit, kind in units:
            if norm(unit):
                found.append({"key": sha(norm(unit))[:10], "source": source, "line": line, "kind": kind, "text": unit})
    return found


EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<![\w/.:-])(?:\+\d{1,3}[\s.-]?)?\(?\d{2,4}\)?[\s.-]\d{3,4}[\s.-]\d{3,4}(?![\w/:-])"
                   r"|(?<![\w/.:-])\+\d[\d\s().-]{7,}\d(?![\w/:-])")
TOKEN_URL = re.compile(r"[?&#](?:access_token|token|api_key|apikey|key|sig|signature|auth|password|secret|code)=[^&\s]{6,}",
                       re.I)


def article(name):
    return "an" if name[:1] in "aeiou" else "a"


def privacy_problem(text):
    """The name of the first personal-data or secret pattern in `text`, or None. Never the matched text."""
    text = str(text)
    if EMAIL.search(text):
        return "email address"
    if PHONE.search(text):
        return "phone number"
    if TOKEN_URL.search(text):  # before secret_found, which also knows token-like URL parameters
        return "URL with a token-like parameter"
    if secret_found(text):
        return "secret or token"
    return None


# ---- files ------------------------------------------------------------------

def is_file_ref(root, source):
    """The project path an intent source names, or None for prose or a URL (ct-intent.py's rule)."""
    path = source.split("#", 1)[0]
    if not path or "://" in path:
        return None
    try:
        exists = (root / path).exists()
    except (OSError, ValueError):
        exists = False
    if exists:
        return path
    if re.search(r"\s", path):
        return None
    if "/" in path or "." in path:
        return path
    return None


def read_source(root, path):
    """(status, text or None, detail). Status: ok, missing, unreadable."""
    if not path or os.path.isabs(path):
        return "unreadable", None, "absolute path; use a project-relative path"
    full = (root / path).resolve()
    if full != root.resolve() and root.resolve() not in full.parents:
        return "unreadable", None, "outside the project"
    if not full.exists():
        return "missing", None, "no such file"
    if not full.is_file():
        return "unreadable", None, "not a regular file"
    try:
        return "ok", full.read_bytes().decode("utf-8", errors="replace"), ""
    except OSError as exc:
        return "unreadable", None, str(exc)


def tracked(root, path):
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "--error-unmatch", "--", path],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0


def read_ticket_export(root, path, fmt="json"):
    """{ticket id: {title, body, url}} from a local export: `gh issue list --json number,title,body,url`
    (fmt gh) or a JSON list of objects with id/number/key, title/summary, body/description, url."""
    status, text, detail = read_source(root, path)
    if status != "ok":
        raise Invalid(f"ticket export {path}: {detail}")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise Invalid(f"ticket export {path} is not JSON: {exc}")
    if not isinstance(data, list) or any(not isinstance(t, dict) for t in data):
        raise Invalid(f"ticket export {path} must be a JSON list of objects")

    def pick(ticket, names):
        for name in names:
            value = ticket.get(name)
            if value not in (None, ""):
                return value
        return None

    tickets = {}
    for n, ticket in enumerate(data):
        if fmt == "gh" and ("number" not in ticket or "title" not in ticket):
            raise Invalid(f"ticket export {path}: item {n} has no number or title (gh format)")
        ident = pick(ticket, ("number", "id", "key"))
        if ident is None or isinstance(ident, (dict, list)):
            raise Invalid(f"ticket export {path}: item {n} has no id, number or key")
        title, body, url = pick(ticket, ("title", "summary", "name")), pick(ticket, ("body", "description")), \
            pick(ticket, ("url", "html_url", "web_url"))
        tickets[str(ident)] = {"title": str(title or ""), "body": str(body or ""),
                               "url": url if isinstance(url, str) else None}
    return tickets


def ticket_source(path, ident):
    return f"ticket:{path}#{ident}"


def parse_ticket_source(source):
    match = re.fullmatch(r"ticket:([^#]+)#(.+)", source)
    return (match.group(1), match.group(2)) if match else (None, None)


def ticket_text(ticket):
    return ticket["title"] + "\n\n" + ticket["body"]


class Sources:
    """Reads each project file or ticket export once."""

    def __init__(self, root, fmt="json"):
        self.root, self.fmt, self.files, self.exports, self.warned = root, fmt, {}, {}, set()

    def file(self, path):
        if path not in self.files:
            self.files[path] = read_source(self.root, path)
        return self.files[path]

    def export(self, path):
        """{id: ticket} or None when the export file is not here."""
        if path not in self.exports:
            status, _, detail = read_source(self.root, path)
            if status == "missing":
                self.exports[path] = None
            elif status != "ok":
                raise Invalid(f"ticket export {path}: {detail}")
            else:
                self.exports[path] = read_ticket_export(self.root, path, self.fmt)
                if path not in self.warned and tracked(self.root, path):
                    self.warned.add(path)
                    print(f"ct-requirements: warning: {path} is tracked by Git. Ticket exports can hold customer "
                          "text; keep them in a Git-ignored folder.", file=sys.stderr)
        return self.exports[path]

    def text(self, source):
        """(status, raw text or None, detail) for a record source."""
        path, ident = parse_ticket_source(source)
        if path:
            tickets = self.export(path)
            if tickets is None:
                return "not_checkable_here", None, f"ticket export {path} is not on this machine"
            if ident not in tickets:
                return "source_missing", None, f"ticket {ident} is not in {path}"
            return "ok", ticket_text(tickets[ident]), ""
        status, text, detail = self.file(source)
        if status == "missing":
            return "source_missing", None, detail
        if status != "ok":
            return "source_unreadable", None, detail
        return "ok", text, ""


def find_by_hash(text, quote_sha, length):
    """The normalised quote whose hash is `quote_sha`, found in a block of `text` by sliding a window; or None."""
    if not isinstance(length, int) or length <= 0:
        return None
    start, end = re.compile(WORD_START), re.compile(WORD_END)
    for flat in flat_blocks(text):
        for i in range(len(flat) - length + 1):
            piece = flat[i:i + length]
            if sha(piece) == quote_sha and start.match(flat, i) and end.match(flat, i + length):
                return piece
    return None


# ---- registry and ledger ----------------------------------------------------

def load_registry(root):
    path = root / REGISTRY
    if not path.is_file():
        raise Invalid(f"{REGISTRY} not found")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise Invalid(f"cannot read {REGISTRY}: {exc}")
    if not isinstance(data, dict):
        raise Invalid(f"{REGISTRY} must be a YAML object")
    for key in ("surfaces", "goals", "flows"):
        values = data.get(key) or []
        if not isinstance(values, list) or any(not isinstance(v, dict) for v in values):
            raise Invalid(f"{REGISTRY}: {key} must be a list of objects")
    return data


def registry_ids(root, data):
    """{id: kind} for goals, surfaces, flows and the cases in cards the registry names; plus case -> flow,
    flow -> exists, and notes on cards that could not be read."""
    ids, case_flow, cards, notes = {}, {}, [], []
    for key, kind in (("goals", "goal"), ("surfaces", "surface"), ("flows", "flow")):
        for item in data.get(key) or []:
            if isinstance(item.get("id"), str) and item["id"]:
                ids[item["id"]] = kind
    seen = set()
    for key in ("surfaces", "goals"):
        for item in data.get(key) or []:
            path = item.get("cases")
            if not isinstance(path, str) or not path or path in seen:
                continue
            seen.add(path)
            status, text, detail = read_source(root, path)
            card = None
            if status == "ok":
                try:
                    card = yaml.safe_load(text)
                except yaml.YAMLError as exc:
                    detail = f"not valid YAML: {str(exc).splitlines()[0]}"
            if not isinstance(card, dict) or not isinstance(card.get("cases"), list):
                notes.append(f"case card {path} could not be read ({detail or 'no cases list'}); "
                             "links to its cases read as unknown")
                continue
            cards.append((path, card))
            for case in card["cases"]:
                if isinstance(case, dict) and isinstance(case.get("id"), str) and case["id"]:
                    ids.setdefault(case["id"], "case")
                    case_flow[case["id"]] = case.get("flow") if isinstance(case.get("flow"), str) else None
    return ids, case_flow, cards, notes


def case_links(cards):
    """{RQ id: [case ids]} from cases whose `source` ends in `#RQnnn`."""
    links = {}
    for _, card in cards:
        for case in card["cases"]:
            if not isinstance(case, dict) or not isinstance(case.get("source"), str):
                continue
            match = re.search(r"#(RQ\d{3,})\s*$", case["source"])
            if match and isinstance(case.get("id"), str):
                links.setdefault(match.group(1), []).append(case["id"])
    return links


def load_ledger(root):
    path = root / LEDGER
    if not path.exists():
        return {"version": 1, "requirements": []}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise Invalid(f"cannot read {LEDGER}: {exc}")
    if data is None:
        data = {"version": 1, "requirements": []}
    if not isinstance(data, dict) or data.get("version") != 1:
        raise Invalid(f"{LEDGER} must be an object with version: 1")
    records = data.get("requirements")
    if records is None:
        data["requirements"] = records = []
    if not isinstance(records, list):
        raise Invalid(f"{LEDGER}: requirements must be a list")
    seen = set()
    for n, record in enumerate(records):
        if not isinstance(record, dict):
            raise Invalid(f"{LEDGER}: requirement {n} is not an object")
        rid = record.get("id")
        if not isinstance(rid, str) or not RQ_ID.fullmatch(rid) or rid in seen:
            raise Invalid(f"{LEDGER}: requirement {n} has a missing, malformed or repeated id")
        seen.add(rid)
        if not isinstance(record.get("source"), str) or not record["source"]:
            raise Invalid(f"{LEDGER}: {rid} has no source")
        if not isinstance(record.get("quote_sha256"), str) or not SHA.fullmatch(record["quote_sha256"]):
            raise Invalid(f"{LEDGER}: {rid} has no quote_sha256")
        quote = record.get("quote")
        if quote is not None and (not isinstance(quote, str) or sha(norm(flat_quote(quote))) != record["quote_sha256"]):
            raise Invalid(f"{LEDGER}: {rid}: quote does not match quote_sha256 (was the file edited by hand?)")
        if quote is None and not (parse_ticket_source(record["source"])[0] and isinstance(record.get("quote_length"), int)):
            raise Invalid(f"{LEDGER}: {rid} has no quote (only ticket records may omit it, with quote_length)")
        links = record.get("links")
        if links is None:
            record["links"] = []
        elif not isinstance(links, list) or any(not isinstance(x, str) for x in links):
            raise Invalid(f"{LEDGER}: {rid}: links must be a list of ids")
        dismissed = record.get("dismissed")
        if dismissed is not None and (not isinstance(dismissed, dict) or not dismissed.get("by")
                                      or not dismissed.get("reason")):
            raise Invalid(f"{LEDGER}: {rid}: dismissed must be null or {{by, reason, on}}")
    return data


def save_ledger(root, data):
    path = root / LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=1000)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".ct-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(HEADER + body)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def next_id(records):
    numbers = [int(r["id"][2:]) for r in records]
    return "RQ%03d" % (max(numbers, default=0) + 1)


def find_record(data, rid):
    for record in data["requirements"]:
        if record["id"] == rid:
            return record
    raise Invalid(f"no requirement {rid} in {LEDGER}")


def record_text(record, sources):
    """The normalised quote of a record: stored, or re-derived from the ticket export by its hash.
    (normalised text or None, quote_state, detail)."""
    status, text, detail = sources.text(record["source"])
    if record.get("quote") is not None:
        quote = norm(flat_quote(record["quote"]))
        if status != "ok":
            return quote, status, detail
        return quote, ("present" if quoted(text, quote) else "gone"), ""
    if status != "ok":
        return None, status, detail
    found = find_by_hash(text, record["quote_sha256"], record.get("quote_length"))
    return found, ("present" if found else "gone"), ""


def shown(record):
    if record.get("quote") is not None:
        return record["quote"]
    return f"[ticket text not stored] {record.get('title') or ''}".strip()


# ---- scanning -----------------------------------------------------------------

def default_sources(root):
    data = load_registry(root)
    product = data.get("product") or {}
    sources = product.get("intent_sources") or [] if isinstance(product, dict) else []
    if not isinstance(sources, list) or any(not isinstance(s, str) for s in sources):
        raise Invalid("product.intent_sources must be a list of strings")
    return sources


def scan_sources(root, paths, exports, sources):
    """(candidates, source entries). paths None means the registry's intent sources."""
    listed = default_sources(root) if paths is None else paths
    found, entries = [], []
    for source in listed:
        path = is_file_ref(root, source)
        if path is None:
            entries.append({"source": source, "status": "not_checkable", "detail": "not a project file"})
            continue
        status, text, detail = sources.file(path)
        entries.append({"source": path, "status": status, **({"detail": detail} if detail else {})})
        if status == "ok":
            found += candidates(text, path)
    for export in exports:
        tickets = sources.export(export)
        if tickets is None:
            raise Invalid(f"ticket export {export}: no such file")
        entries.append({"source": f"ticket:{export}", "status": "ok", "tickets": len(tickets)})
        for ident, ticket in tickets.items():
            source = ticket_source(export, ident)
            if norm(ticket["title"]):
                found.append({"key": sha(norm(flat_quote(ticket["title"])))[:10], "source": source, "line": 0,
                              "kind": "title", "text": ticket["title"].strip()})
            found += candidates(ticket["body"], source)
    return found, entries


def unaccounted(found, data, sources):
    """Candidates that no record (dismissed ones included) accounts for: same source, and one quote
    contains the other after normalisation."""
    by_source = {}
    for record in data["requirements"]:
        quote, _, _ = record_text(record, sources)
        if quote:
            by_source.setdefault(record["source"], []).append(quote)
    out = []
    for cand in found:
        text = norm(flat_quote(cand["text"]))
        quotes = by_source.get(cand["source"], [])
        # A short quote inside a long statement does not account for the whole statement.
        if not any(contains(q, text) or (contains(text, q) and 2 * len(q) >= len(text)) for q in quotes):
            out.append(cand)
    return out


# ---- commands -----------------------------------------------------------------

def make_record(root, data, sources, source, quote, found_by, kind=None, keep_text=False):
    """A verified new record, or Invalid. Writes nothing."""
    if not isinstance(quote, str) or len(norm(flat_quote(quote)).split()) < 3:
        raise Invalid("the quote is empty or shorter than three words; quote the whole statement")
    path, ident = parse_ticket_source(source)
    if path is None:
        file_path = is_file_ref(root, source)
        if file_path is None or file_path != source:
            raise Invalid(f"{source} is not a project file path (URLs and prose sources cannot be quoted)")
    status, text, detail = sources.text(source)
    if status == "not_checkable_here":
        raise Invalid(f"{source}: {detail}")
    if status != "ok":
        raise Invalid(f"{source}: {detail}")
    problem = privacy_problem(quote)
    if problem:
        raise Invalid(f"refused: the quote looks like it contains {article(problem)} {problem}, and the ledger is "
                      "committed. "
                      "Quote a part without it, or leave this one out")
    flat = norm(flat_quote(quote))
    if not quoted(text, flat):
        raise Invalid(f"refused: the quote is not in {source} (compared on whole words and numbers within one "
                      "paragraph, list item, table cell, heading or scenario, after Markdown flattening, whitespace and "
                      "case folding). Quote the source verbatim; do not paraphrase")
    quote_sha = sha(flat)
    for record in data["requirements"]:
        if record["source"] == source and record["quote_sha256"] == quote_sha:
            raise Invalid(f"already recorded as {record['id']}")
    record = {"id": None, "source": source}
    if path is None or keep_text:
        record["quote"] = quote.strip()
    if path:
        ticket = sources.export(path)[ident]
        url = ticket.get("url")
        if url:
            found = privacy_problem(url)
            if found is None:
                record["url"] = url
            else:
                bare = url.split("#", 1)[0].split("?", 1)[0]
                if bare and privacy_problem(bare) is None:
                    record["url"] = bare
                    print(f"ct-requirements: warning: the ticket url looks like it contains {article(found)} {found}; "
                          "stored it without its query string and fragment", file=sys.stderr)
                else:
                    print(f"ct-requirements: warning: the ticket url looks like it contains {article(found)} {found}; "
                          "not stored", file=sys.stderr)
        title = ticket["title"].strip()
        short = title if len(title) <= TITLE_MAX else title[:TITLE_MAX - 3].rstrip() + "..."
        # The full title too: a cut can leave part of an address or number that the pattern no longer matches.
        found = privacy_problem(title) or privacy_problem(short)
        if short and found is None:
            record["title"] = short
        elif found:
            print(f"ct-requirements: warning: the ticket title looks like it contains {article(found)} {found}; "
                  "not stored", file=sys.stderr)
        record["quote_length"] = len(flat)
    record.update({"quote_sha256": quote_sha, "kind": kind or kind_of(flat) or found_by, "found_by": found_by,
                   "added_on": date.today().isoformat(), "links": [], "dismissed": None})
    return record


def check_links(root, ids, links):
    unknown = [x for x in links if x not in ids]
    if unknown:
        raise Invalid(f"unknown id(s): {', '.join(unknown)}. A link must be a goal, surface or flow in "
                      f"{REGISTRY}, or a case id in a case card the registry names")


KEEP_TEXT_WARNING = ("ct-requirements: warning: --keep-text stores ticket text in the committed ledger. Ticket text "
                     "can hold customer names and wording that the pattern filter does not find; review it before "
                     "committing.")


def warn_ticket_text(records):
    """Print the --keep-text warning when any of `records` is a ticket record that stores its quote."""
    if any(parse_ticket_source(r["source"])[0] and r.get("quote") is not None for r in records):
        print(KEEP_TEXT_WARNING, file=sys.stderr)


def cmd_add(root, args, out):
    data = load_ledger(root)
    sources = Sources(root, args.format)
    bulk = args.candidate or args.all_candidates
    if bulk and (args.source or args.quote):
        raise Invalid("use either --source with --quote, or --candidate / --all-candidates")
    if bulk and args.link:
        raise Invalid("--candidate and --all-candidates do not take --link: link each requirement with its own "
                      "`link` call, which shows the quote being linked")
    new = []
    if bulk:
        found, _ = scan_sources(root, None, args.tickets or [], sources)
        found = unaccounted(found, data, sources)
        if args.candidate:
            chosen = []
            for key in args.candidate:
                matches = [c for c in found if c["key"] == key]
                if not matches:
                    raise Invalid(f"no unrecorded candidate with key {key}; run `scan` again")
                if len({c["source"] for c in matches}) > 1:
                    raise Invalid(f"key {key} matches statements in several sources; use --source and --quote")
                chosen.append(matches[0])
        else:
            chosen = list({(c["source"], c["key"]): c for c in found}.values())
        for cand in chosen:
            try:
                record = make_record(root, {"requirements": data["requirements"] + new}, sources, cand["source"],
                                     cand["text"], "pattern", cand["kind"], args.keep_text)
            except Invalid as exc:
                if args.candidate:
                    raise Invalid(f"{cand['key']}: {exc}")
                print(f"ct-requirements: skipped {cand['key']} ({cand['source']}): {exc}", file=sys.stderr)
                continue
            new.append(record)
    else:
        if not args.source or args.quote is None:
            raise Invalid("add needs --source and --quote, or --candidate / --all-candidates")
        ids = registry_ids(root, load_registry(root))[0] if args.link else {}
        check_links(root, ids, args.link or [])
        record = make_record(root, data, sources, args.source, args.quote, args.found_by, None, args.keep_text)
        record["links"] = list(dict.fromkeys(args.link or []))
        new.append(record)
    for record in new:
        record["id"] = next_id(data["requirements"])
        data["requirements"].append(record)
    if new:
        save_ledger(root, data)
    if args.keep_text:
        warn_ticket_text(new)
    out["added"] = [{"id": r["id"], "source": r["source"], "kind": r["kind"], "text": shown(r)} for r in new]
    lines = [f"added {r['id']} [{r['kind']}] {r['source']}: \"{shown(r)}\"" for r in new] or ["nothing added"]
    if new and not any(r["links"] for r in new):
        lines.append("Next: map each one with `ct-requirements.py link RQnnn --to <flow or case id>`, or dismiss it.")
    return 0, lines


def cmd_requote(root, args, out):
    data = load_ledger(root)
    sources = Sources(root, args.format)
    record = find_record(data, args.id)
    old_text, _, _ = record_text(record, sources)
    old_shown = shown(record) if record.get("quote") is not None else (old_text or shown(record))
    others = {"requirements": [r for r in data["requirements"] if r is not record]}
    keep = args.keep_text or record.get("quote") is not None
    fresh = make_record(root, others, sources, record["source"], args.quote, record.get("found_by") or "agent",
                        None, keep)
    if fresh["quote_sha256"] == record["quote_sha256"]:
        raise Invalid(f"{args.id} already has this quote")
    history = record.get("requoted") if isinstance(record.get("requoted"), list) else []
    history.append({"from_sha256": record["quote_sha256"], "on": date.today().isoformat()})
    for key in ("quote", "quote_length", "title", "url"):
        record.pop(key, None)
    for key in ("quote", "quote_length", "title", "url", "quote_sha256"):
        if key in fresh:
            record[key] = fresh[key]
    if record.get("kind") not in ("agent", "person"):
        record["kind"] = fresh["kind"]
    record["requoted"] = history
    save_ledger(root, data)
    warn_ticket_text([record])
    out["requoted"] = {"id": record["id"], "was": old_shown, "now": shown(record), "links": record["links"]}
    return 0, [f"requoted {record['id']} ({record['source']}); id, links and dismissal kept",
               f"  was: \"{old_shown}\"", f"  now: \"{shown(record)}\""]


def cmd_link(root, args, out):
    data = load_ledger(root)
    record = find_record(data, args.id)
    if args.command == "link":
        ids = registry_ids(root, load_registry(root))[0]
        check_links(root, ids, args.to)
        added = [x for x in dict.fromkeys(args.to) if x not in record["links"]]
        record["links"] += added
        lines = [f"linked {record['id']} -> {', '.join(added) or '(already linked)'}",
                 f"  quote: \"{shown(record)}\"  [{record['source']}]", f"  {LINK_NOTE}"]
    else:
        missing = [x for x in args.from_ if x not in record["links"]]
        if missing:
            raise Invalid(f"{record['id']} is not linked to {', '.join(missing)}")
        record["links"] = [x for x in record["links"] if x not in args.from_]
        lines = [f"unlinked {record['id']} from {', '.join(args.from_)}"]
    save_ledger(root, data)
    out[args.command] = {"id": record["id"], "links": record["links"]}
    return 0, lines


def cmd_dismiss(root, args, out):
    data = load_ledger(root)
    record = find_record(data, args.id)
    if not args.by.strip() or not args.reason.strip():
        raise Invalid("dismiss needs a nonempty --by and --reason")
    record["dismissed"] = {"by": args.by.strip(), "reason": args.reason.strip(), "on": date.today().isoformat()}
    save_ledger(root, data)
    out["dismissed"] = {"id": record["id"], **record["dismissed"]}
    return 0, [f"dismissed {record['id']} by {record['dismissed']['by']}: {record['dismissed']['reason']}",
               f"  quote: \"{shown(record)}\"  (--by is recorded as given; it is not verified)"]


def cmd_scan(root, args, out):
    data = load_ledger(root)
    sources = Sources(root, args.format)
    found, entries = scan_sources(root, args.source or None, args.tickets or [], sources)
    found = unaccounted(found, data, sources)
    out.update({"candidates": found, "sources": entries, "limits": LIMITS})
    lines = [f"{c['key']}  {c['source']}:{c['line']}  {c['kind']}  {c['text']}" for c in found]
    for entry in entries:
        if entry["status"] != "ok":
            lines.append(f"source {entry['status']}: {entry['source']}" + (f" - {entry['detail']}" if entry.get("detail") else ""))
    lines.append(f"{len(found)} candidate(s) not yet in {LEDGER}. Add the real requirements with "
                 "`add --candidate KEY`, and any the patterns missed with `add --source --quote`.")
    lines.append(CANDIDATE_NOTE)
    return 0, lines


def map_state(record, ids, case_flow, anchors, flows):
    links = list(record["links"]) + [c for c in anchors.get(record["id"], []) if c not in record["links"]]
    unknown = [x for x in links if x not in ids]
    if record.get("dismissed"):
        return "dismissed", links, unknown
    if unknown:
        return "link_unknown", links, unknown
    if not links:
        return "unlinked", links, unknown
    for x in links:
        if ids[x] == "flow" or (ids[x] == "case" and case_flow.get(x) in flows):
            return "mapped", links, unknown
    if any(ids[x] == "goal" for x in links):
        return "goal_only", links, unknown
    return "no_flow", links, unknown


def cmd_check(root, args, out):
    registry = load_registry(root)
    data = load_ledger(root)
    sources = Sources(root, args.format)
    ids, case_flow, cards, notes = registry_ids(root, registry)
    flows = {x for x, kind in ids.items() if kind == "flow"}
    anchors = case_links(cards)
    known = {r["id"] for r in data["requirements"]}
    unknown_anchors = sorted((rid, case) for rid, cases in anchors.items() if rid not in known for case in cases)

    found_all, entries = scan_sources(root, None, args.tickets or [], sources)
    unread = [e for e in entries if e["status"] in ("missing", "unreadable")]
    results = []
    for record in data["requirements"]:
        quote, quote_state, detail = record_text(record, sources)
        state, links, unknown = map_state(record, ids, case_flow, anchors, flows)
        item = {"id": record["id"], "source": record["source"], "kind": record.get("kind"), "text": shown(record),
                "quote_state": quote_state, "map_state": state, "links": links}
        if detail:
            item["detail"] = detail
        if unknown:
            item["unknown_links"] = unknown
        if record.get("dismissed"):
            item["dismissed"] = record["dismissed"]
        if quote_state == "gone" and quote:
            same = [c for c in found_all if c["source"] == record["source"]]
            best = max(same, key=lambda c: SequenceMatcher(None, quote, norm(c["text"])).ratio(), default=None)
            if best and SequenceMatcher(None, quote, norm(best["text"])).ratio() >= 0.6:
                item["hint"] = {"line": best["line"], "text": best["text"],
                                "note": "most similar statement in the same source; a hint only. If it is the same "
                                        "requirement reworded, use `requote`"}
        results.append(item)
    new_candidates = unaccounted(found_all, data, sources)

    problems = [r for r in results if not r.get("dismissed") and r["quote_state"] in PROBLEM_QUOTE]
    problems += [r for r in results if r["map_state"] in PROBLEM_MAP and r not in problems]
    not_here = sum(r["quote_state"] == "not_checkable_here" for r in results)
    dismissals = {}
    for r in results:
        if r.get("dismissed"):
            dismissals.setdefault(r["dismissed"]["by"], []).append(r["id"])
    counts = {}
    for key in ("quote_state", "map_state"):
        for r in results:
            counts.setdefault(key, {}).setdefault(r[key], 0)
            counts[key][r[key]] += 1
    found_problem = bool(problems or unknown_anchors or (args.strict and (new_candidates or unread)))
    if not data["requirements"]:
        summary = f"no requirements recorded in {LEDGER}; run `scan`, then `add`"
    elif found_problem:
        summary = f"{len(problems)} requirement(s) need attention"
        if unknown_anchors:
            summary += f", and {len(unknown_anchors)} case anchor(s) cite a requirement not in {LEDGER}"
        if args.strict and unread:
            summary += f", and {len(unread)} intent source(s) could not be read"
    else:
        summary = ("every recorded requirement is mapped to a flow or dismissed; this does not show that the flow "
                   "tests it or that the product meets it")
    if unread:
        summary += (f"; new candidates were not looked for in {len(unread)} intent source(s) that could not be read"
                    + ("" if args.strict else " (not counted as a problem without --strict)"))
    out.update({"requirements": results, "new_candidates": new_candidates, "sources": entries,
                "unknown_case_anchors":
                [{"requirement": rid, "case": case} for rid, case in unknown_anchors],
                "dismissals_by": {who: {"count": len(rids), "ids": rids} for who, rids in sorted(dismissals.items())},
                "summary": {"records": len(results), "problems": len(problems), "new_candidates": len(new_candidates),
                            "sources_not_read": len(unread),
                            "not_checkable_here": not_here, "counts": counts, "result": summary},
                "notes": notes, "limits": LIMITS})
    lines = []
    for r in results:
        line = f"{r['id']}  {r['quote_state']:<18} {r['map_state']:<12} {r['source']}  \"{r['text']}\""
        if r["links"]:
            line += f"  -> {', '.join(r['links'])}"
        lines.append(line)
        if r.get("unknown_links"):
            lines.append(f"    unknown id(s): {', '.join(r['unknown_links'])}")
        if r["map_state"] == "goal_only":
            lines.append("    linked only to a goal: link a flow, or a case whose flow exists")
        if r["map_state"] == "no_flow":
            lines.append("    linked only to surfaces or cases with no flow: link a flow, or a case whose flow exists")
        if r.get("detail"):
            lines.append(f"    {r['detail']}")
        if r.get("hint"):
            lines.append(f"    hint: line {r['hint']['line']} reads \"{r['hint']['text']}\" ({r['hint']['note']})")
    for rid, case in unknown_anchors:
        lines.append(f"case {case} cites {rid}, which is not in {LEDGER}")
    if dismissals:
        lines.append("dismissals by person (as given; not verified): "
                     + "; ".join(f"{who}: {len(rids)}" for who, rids in sorted(dismissals.items())))
    if new_candidates:
        lines.append(f"{len(new_candidates)} new candidate(s) no record accounts for"
                     + ("" if args.strict else " (not counted as a problem without --strict)") + ":")
        lines += [f"  {c['key']}  {c['source']}:{c['line']}  {c['kind']}  {c['text']}" for c in new_candidates]
    for entry in entries:
        if entry["status"] != "ok":
            lines.append(f"source {entry['status']}: {entry['source']}"
                         + (f" - {entry['detail']}" if entry.get("detail") else ""))
    for note in notes:
        lines.append(f"note: {note}")
    lines.append(summary + ".")
    lines.append(CANDIDATE_NOTE + " " + LINK_NOTE)
    if not_here:
        if not_here == len(results):
            print(f"ct-requirements: NOTHING CHECKED: none of the {not_here} record(s) has its source on this "
                  "machine, so the quote states above say nothing.", file=sys.stderr)
        else:
            print(f"ct-requirements: {not_here} record(s) not checked here (their ticket export is not on this "
                  "machine).", file=sys.stderr)
    return (3 if found_problem else 0), lines


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description="Record stated requirements as verbatim quotes, map them to flows "
                                                 f"and check them again. Writes only {LEDGER}.")
    parser.add_argument("--project", default=".", help="project root containing .clickthrough/")
    subs = parser.add_subparsers(dest="command", required=True)

    def common(sub, tickets=True):
        sub.add_argument("--json", action="store_true")
        if tickets:
            sub.add_argument("--tickets", action="append", metavar="EXPORT",
                             help="a local ticket export file (JSON); repeatable")
        sub.add_argument("--format", choices=("gh", "json"), default="json",
                         help="ticket export format: gh (gh issue list --json number,title,body,url) or a JSON list")

    scan = subs.add_parser("scan", help="list requirement-like statements no record accounts for; writes nothing")
    scan.add_argument("--source", action="append", metavar="PATH", help="a project file to scan (default: the "
                      "registry's product.intent_sources); repeatable")
    common(scan)
    add = subs.add_parser("add", help="record requirements whose quote is found in the source")
    add.add_argument("--source", help="project file path, or ticket:<export path>#<ticket id>")
    add.add_argument("--quote", help="the requirement, verbatim from the source")
    add.add_argument("--found-by", choices=("agent", "person"), default="agent")
    add.add_argument("--link", nargs="+", metavar="ID", help="goal, surface, flow or case ids (only with --quote)")
    add.add_argument("--candidate", nargs="+", metavar="KEY", help="keys printed by scan")
    add.add_argument("--all-candidates", action="store_true", help="every unrecorded candidate (no --link)")
    add.add_argument("--keep-text", action="store_true", help="store the full quote of a ticket record (it is "
                     "committed); by default only the id, url, hash and a short title are stored")
    common(add)
    requote = subs.add_parser("requote", help="replace a record's quote after its source was reworded; keeps id and links")
    requote.add_argument("id")
    requote.add_argument("--quote", required=True)
    requote.add_argument("--keep-text", action="store_true")
    common(requote, tickets=False)
    link = subs.add_parser("link", help="map a requirement to flows, cases, goals or surfaces")
    link.add_argument("id")
    link.add_argument("--to", nargs="+", required=True, metavar="ID")
    common(link, tickets=False)
    unlink = subs.add_parser("unlink", help="remove links")
    unlink.add_argument("id")
    unlink.add_argument("--from", dest="from_", nargs="+", required=True, metavar="ID")
    common(unlink, tickets=False)
    dismiss = subs.add_parser("dismiss", help="record a person's reason that a statement is not a requirement to test")
    dismiss.add_argument("id")
    dismiss.add_argument("--by", required=True)
    dismiss.add_argument("--reason", required=True)
    common(dismiss, tickets=False)
    check = subs.add_parser("check", help="re-check every record against its source and the registry; writes nothing")
    check.add_argument("--strict", action="store_true", help="also exit 3 on new candidates and on intent sources "
                       "that are missing or unreadable")
    common(check)

    args = parser.parse_args(argv)
    root = Path(args.project).resolve()
    handlers = {"scan": cmd_scan, "add": cmd_add, "requote": cmd_requote, "link": cmd_link, "unlink": cmd_link,
                "dismiss": cmd_dismiss, "check": cmd_check}
    out = {}
    try:
        for export in getattr(args, "tickets", None) or []:
            if os.path.isabs(export):
                raise Invalid(f"ticket export {export}: use a project-relative path")
        code, lines = handlers[args.command](root, args, out)
    except Invalid as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}))
        print(f"ct-requirements: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
