"""The API a product was seen to serve, read from captured traffic (HAR 1.2 files). See docs/api-from-traffic.md.

Each request of a HAR file becomes an endpoint: its method and its path with the parts that name one record (numbers,
UUIDs, long hexadecimal or opaque ids, dates, e-mail addresses) replaced by `{param}` (`{param2}`, ... when a path has
several), so /orders/42 and /orders/7 are one endpoint, GET /orders/{param}. Statuses seen, how often, and the names
(never the values) of query parameters are kept. Static files (scripts, styles, images, fonts, source maps), CORS
preflights and requests to hosts other than the product's are left out and counted. Nothing is fetched; the files are
only read.

ct-inventory.py adds the endpoints to the inventory as `source: observed` items next to the static scan and reports
the differences both ways; ct-api.py lists them and exports them as OpenAPI 3.1.
"""
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from urllib.parse import unquote, urlsplit

# HAR files of runs live under the run folders (`ct.py check` and `ct.py run` create them and take a .har file
# as a trace capture; neither records HAR itself).
RUNS_DIR = ".clickthrough/runs"
MAX_HAR_BYTES = 256 * 1024 * 1024
WHERE = "observed traffic"
SOURCE = "observed"
HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE", "CONNECT")
STATIC_EXT = {".js", ".mjs", ".cjs", ".css", ".map", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".svg",
              ".ico", ".bmp", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp4", ".webm", ".mp3", ".wav", ".ogg",
              ".wasm", ".txt", ".webmanifest", ".pdf", ".zip"}
STATIC_TYPES = {"stylesheet", "script", "image", "font", "media", "manifest", "texttrack", "imageset", "ping",
                "csp_violation_report", "preflight"}
UUID = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$", re.I)
NUMBER = re.compile(r"^[-+]?\d+(?:[.,]\d+)?$")
HEX_ID = re.compile(r"^(?=.*\d)[0-9a-f]{12,}$", re.I)            # ObjectId, hashes, hex keys
OPAQUE_ID = re.compile(r"^(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9_~=-]{20,}$")  # ULID, nanoid, base64url
PREFIXED_ID = re.compile(r"^[A-Za-z]{2,10}_(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{8,}$")  # cus_9s6XKzkN, usr_01H...
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ][\d:.]+(?:Z|[+-]\d{2}:?\d{2})?)?$")
EMAIL = re.compile(r"^[^@/\s]+@[^@/\s]+\.[^@/\s]+$")


def is_param(segment):
    """True when a path segment names one record (an id, a number, a date) rather than a kind of thing."""
    s = unquote(segment)
    return bool(NUMBER.match(s) or UUID.match(s) or HEX_ID.match(s) or OPAQUE_ID.match(s) or PREFIXED_ID.match(s)
                or DATE.match(s) or EMAIL.match(s))


def normalise_path(path):
    """The endpoint template of a URL path: '/orders/42/items/9f1c...' -> '/orders/{param}/items/{param2}'.

    The query is dropped, repeated slashes are one, a trailing slash is dropped (the root stays '/')."""
    segments, count = [], 0
    for segment in path.split("?", 1)[0].split("#", 1)[0].split("/"):
        if not segment:
            continue
        if is_param(segment):
            count += 1
            segments.append("{param}" if count == 1 else "{param%d}" % count)
        else:
            # Decoded for reading, except what would change the template's shape: an encoded '/' would split
            # the segment and an encoded '{' or '}' would read as a path parameter (in the OpenAPI export too).
            segments.append(unquote(segment).replace("/", "%2F").replace("{", "%7B").replace("}", "%7D"))
    return "/" + "/".join(segments)


def path_params(template):
    return re.findall(r"\{(param\d*)\}", template)


def header(headers, name):
    for h in headers if isinstance(headers, list) else []:
        if isinstance(h, dict) and str(h.get("name", "")).lower() == name:
            return str(h.get("value", ""))
    return None


def read_har(path):
    """The entries of a HAR file. Raises ValueError when it is not one (or is too big to read)."""
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("not a regular file")
    if info.st_size > MAX_HAR_BYTES:
        raise ValueError("file exceeds the traffic size limit")
    with open(path, encoding="utf-8-sig") as handle:
        try:
            doc = json.load(handle)
        except UnicodeDecodeError as exc:
            raise ValueError(f"not UTF-8 text ({exc.reason})") from None
    entries = doc.get("log", {}).get("entries") if isinstance(doc, dict) and isinstance(doc.get("log"), dict) else None
    if not isinstance(entries, list):
        raise ValueError("no log.entries list: not a HAR file")
    return [e for e in entries if isinstance(e, dict)]


def classify(entry):
    """(kind, method, host, path, status, query names) of one HAR entry, or (skip reason, ...) for what is no endpoint."""
    request = entry.get("request") if isinstance(entry.get("request"), dict) else {}
    response = entry.get("response") if isinstance(entry.get("response"), dict) else {}
    method = str(request.get("method") or "").upper()
    try:
        url = urlsplit(str(request.get("url") or ""))
        host = (url.hostname or "") + (f":{url.port}" if url.port else "")
    except ValueError:
        return ("unreadable",)
    scheme = url.scheme.lower()
    if scheme not in ("http", "https", "ws", "wss") or not host:
        return ("not_http",)
    status = response.get("status")
    status = status if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599 else None
    kind_hint = str(entry.get("_resourceType") or "").lower()
    content = response.get("content") if isinstance(response.get("content"), dict) else {}
    mime = str(content.get("mimeType") or header(response.get("headers"), "content-type") or "").lower()
    path = url.path or "/"
    if method == "OPTIONS" and header(request.get("headers"), "access-control-request-method") is not None:
        return ("preflight",)
    if kind_hint in STATIC_TYPES or os.path.splitext(path.rstrip("/"))[1].lower() in STATIC_EXT:
        return ("static",)
    names = sorted({str(q.get("name")) for q in request.get("queryString") or [] if isinstance(q, dict) and q.get("name")})
    template = normalise_path(path)
    if scheme in ("ws", "wss") or kind_hint == "websocket":
        return ("route", "WS", host, template, status, names)
    if method not in HTTP_METHODS:
        return ("unreadable",)
    if kind_hint == "document" or (not kind_hint and method == "GET" and mime.startswith("text/html")):
        return ("page", "GET", host, template, status, names)
    return ("route", method, host, template, status, names)


def host_name(host):
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def is_loopback(host):
    name = host_name(host).lower()
    return (name == "localhost" or name.endswith(".localhost") or name.startswith("127.") or name == "0.0.0.0"
            or re.fullmatch(r"::1(:\d+)?|\[::1\](:\d+)?", host) is not None)


def product_hosts(rows, wanted, exclude=()):
    """(rule, hosts): the hosts that are the product's and why. `given`: those given; `pages`: the hosts that served
    a page and any other port of the same machine (an API on localhost:8000 next to pages on localhost:3000);
    `loopback`: with no page, the hosts of this machine (localhost, 127.x); `all`: with neither, every host seen.
    Hosts in `exclude` (those an earlier choice found not to be the product's) are never picked by the default."""
    if wanted:
        return "given", {h.lower() for h in wanted}
    rows = [r for r in rows if r[2] not in exclude]
    pages = {r[2] for r in rows if r[0] == "page"}
    if not pages:
        local = {r[2] for r in rows if is_loopback(r[2])}
        return ("loopback", local) if local else ("all", {r[2] for r in rows})
    names = {host_name(h) for h in pages}
    return "pages", {r[2] for r in rows if r[2] in pages or host_name(r[2]) in names}


def label(path, root):
    """How a HAR file is named in the output: project-relative inside the project, else its file name only
    (an imported file's folder is a path on this machine)."""
    path = Path(path).absolute()
    try:
        return path.relative_to(Path(root).absolute()).as_posix()
    except ValueError:
        return path.name


def run_hars(root):
    """Project-relative paths of the HAR files under .clickthrough/runs/, sorted. Links are not followed."""
    base = Path(root) / RUNS_DIR
    if base.is_symlink() or not base.is_dir():
        return []
    found = []
    for folder, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(folder, d)))
        found += [os.path.join(folder, f) for f in files if f.lower().endswith(".har")]
    return sorted(label(p, root) for p in found)


def expand(paths):
    """HAR files named on the command line: a folder stands for the .har files in it (and below)."""
    out = []
    for p in paths:
        if os.path.isdir(p) and not os.path.islink(p):
            for folder, dirs, files in os.walk(p):
                dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(folder, d)))
                out += [os.path.join(folder, f) for f in sorted(files) if f.lower().endswith(".har")]
        else:
            out.append(p)
    return out


def observe(root, imported=(), runs=True, hosts=(), exclude=()):
    """What the traffic shows: {"endpoints": [...], "files": [...], "problems": [...], "skipped": {...},
    "other_hosts": {...}, "host_rule": ..., "product_hosts": [...]}, in a stable order. `imported` are HAR files (or folders) given by the user; with `runs`
    the HAR files of the project's runs are read too. A file that cannot be read is a problem, never skipped quietly."""
    sources = [(os.path.join(root, rel), rel, "run") for rel in (run_hars(root) if runs else [])]
    sources += [(p, label(p, root), "imported") for p in expand(imported)]
    rows, problems, files, skipped = [], [], [], {}
    seen = set()
    for path, name, origin in sources:
        key = os.path.realpath(path)
        if key in seen:
            continue
        seen.add(key)
        try:
            entries = read_har(path)
        except (OSError, ValueError) as exc:
            problems.append({"path": name, "reason": f"observed traffic file cannot be read: {exc}"})
            continue
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        files.append({"file": name, "origin": origin, "entries": len(entries), "sha256": digest})
        for entry in entries:
            row = classify(entry)
            if row[0] in ("page", "route"):
                rows.append(row + (origin,))
            else:
                skipped[row[0]] = skipped.get(row[0], 0) + 1
    rule, mine = product_hosts(rows, hosts, exclude)
    merged, other = {}, {}
    for kind, method, host, template, status, names, origin in rows:
        if host not in mine:
            other[host] = other.get(host, 0) + 1
            continue
        e = merged.setdefault((kind, method, template), {"kind": kind, "method": method, "path": template,
                                                          "statuses": set(), "count": 0, "failed": 0, "hosts": set(),
                                                          "query": set(), "seen_in": set()})
        e["count"] += 1
        e["hosts"].add(host)
        e["query"].update(names)
        e["seen_in"].add(origin)
        if status is None:
            e["failed"] += 1
        else:
            e["statuses"].add(status)
    endpoints = [{**e, "statuses": sorted(e["statuses"]), "hosts": sorted(e["hosts"]), "query": sorted(e["query"]),
                  "seen_in": sorted(e["seen_in"])} for _, e in sorted(merged.items())]
    return {"endpoints": endpoints, "files": files, "problems": problems,
            "skipped": dict(sorted(skipped.items())), "other_hosts": dict(sorted(other.items())),
            "host_rule": rule, "product_hosts": sorted(mine)}


def endpoint_what(e):
    return e["path"] if e["kind"] == "page" else f"{e['method']} {e['path']}"


def inventory_items(observed):
    """Inventory items (source `observed`) for the endpoints, one per endpoint wherever it was seen."""
    return [{"kind": e["kind"], "what": endpoint_what(e), "where": WHERE, "test": False, "source": SOURCE,
             "statuses": e["statuses"], "count": e["count"]} for e in observed["endpoints"]]


# ---- comparing with the static scan --------------------------------------------------------------------------
DECLARED = re.compile(r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|ANY|WS) (\S.*)$")
UNRESOLVED = "<unresolved prefix>"


def template_tokens(path):
    """Tokens of a declared route path for matching: ('lit', text), ('one',), ('opt',) or ('rest',).

    Understands :id, :id?, *rest, {id}, {id:int}, <int:id>, [id], [...slug], [[...slug]], (?P<id>...),
    a trailing * and the scanner's <unresolved prefix> (any leading segments)."""
    tokens = []
    if path.startswith(UNRESOLVED):
        tokens.append(("rest",))
        path = path[len(UNRESOLVED):]
    path = path.strip().lstrip("^").rstrip("$")
    for seg in path.split("/"):
        if not seg:
            continue
        if seg.startswith("[[") or seg.startswith("[...") or seg.startswith("*") or seg in ("**", ".*") \
                or re.match(r"^\{\*|^\{\w+\*\}$|^\{\.\.\.", seg):
            tokens.append(("rest",))
        elif re.match(r"^:\w+\?$", seg):
            tokens.append(("opt",))
        elif re.search(r"[:{}<>\[\]()*]", seg):
            tokens.append(("one",))
        else:
            tokens.append(("lit", seg))
    return tokens


def tokens_match(tokens, segments):
    def go(i, j):
        if i == len(tokens):
            return j == len(segments)
        tok = tokens[i]
        if tok[0] == "rest":
            return any(go(i + 1, k) for k in range(j, len(segments) + 1))
        if tok[0] == "opt" and go(i + 1, j):
            return True
        if j == len(segments):
            return False
        seg = segments[j]
        if tok[0] == "lit" and tok[1] != seg and not seg.startswith("{param"):
            return False
        return go(i + 1, j + 1)
    return go(0, 0)


def declared_surface(item):
    """(kind, method, tokens) of a scanned page or HTTP route item, or None when it is not one traffic can show
    (a GraphQL field, a CLI command, a screen name, an event)."""
    what = str(item.get("what", ""))
    if item.get("kind") == "page":
        return ("page", "GET", template_tokens(what)) if what.startswith("/") else None
    if item.get("kind") != "route":
        return None
    m = DECLARED.match(what)
    if not m or not (m.group(2).startswith(("/", UNRESOLVED, "^")) or re.match(r"^[\w.-]", m.group(2))):
        return None
    return ("route", m.group(1), template_tokens(m.group(2)))


def method_matches(declared, seen):
    return declared == seen or declared == "ANY" or (declared == "GET" and seen == "HEAD")


def compare(items, observed):
    """Differences between what the scanner found and what the traffic showed, both ways.

    `seen_not_scanned`: endpoints seen at runtime that no scanned page or route matches. `scanned_not_seen`: scanned
    pages and HTTP routes no request exercised. `not_compared`: scanned items traffic cannot show, by kind."""
    declared, not_compared = [], {}
    for item in items:
        if item.get("source") == SOURCE or item.get("test"):
            continue
        surface = declared_surface(item)
        if surface is None:
            if item.get("kind") in ("page", "route"):
                not_compared[item["kind"]] = not_compared.get(item["kind"], 0) + 1
            continue
        declared.append((item, surface))
    exercised, seen_not_scanned = set(), []
    for e in observed["endpoints"]:
        segments = [s for s in e["path"].split("/") if s]
        hits = [n for n, (item, (kind, method, tokens)) in enumerate(declared)
                if (kind == e["kind"] or (kind == "route" and e["kind"] == "page"))
                and method_matches(method, e["method"]) and tokens_match(tokens, segments)]
        exercised.update(hits)
        if not hits:
            seen_not_scanned.append({"kind": e["kind"], "what": endpoint_what(e), "statuses": e["statuses"],
                                     "count": e["count"]})
    scanned_not_seen = sorted(({"kind": item["kind"], "what": item["what"], "where": item["where"],
                                **({"source": item["source"]} if item.get("source") else {})}
                               for n, (item, _) in enumerate(declared) if n not in exercised),
                              key=lambda i: (i["kind"], i["what"], i["where"]))
    return {"seen_not_scanned": seen_not_scanned, "scanned_not_seen": scanned_not_seen,
            "matched": len(observed["endpoints"]) - len(seen_not_scanned),
            "not_compared": dict(sorted(not_compared.items()))}


def summary(observed, items):
    """The `traffic` section of inventory.json: files read, what was left out, and the differences."""
    return {"files": observed["files"], "endpoints": len(observed["endpoints"]), "skipped": observed["skipped"],
            "other_hosts": observed["other_hosts"], "host_rule": observed["host_rule"],
            "product_hosts": observed["product_hosts"], "differences": compare(items, observed)}


def recorded_host_choice(doc):
    """(hosts, exclude) for observe() that repeat the host choice the saved inventory was generated with: the
    --host values it was given, else no host it put under other_hosts (so --host, an imported --har whose pages
    picked the hosts, and API-only runs all give the same endpoints at generation and in the staleness check)."""
    traffic = doc.get("traffic") if isinstance(doc, dict) and isinstance(doc.get("traffic"), dict) else {}
    product = [str(h) for h in traffic.get("product_hosts") or [] if isinstance(h, str)]
    if traffic.get("host_rule") == "given" and product:
        return product, ()
    other = traffic.get("other_hosts") if isinstance(traffic.get("other_hosts"), dict) else {}
    return (), {str(h) for h in other} - set(product)


def host_note(observed):
    """A warning line when every host was counted as the product's (no page, no --host, nothing on this machine)."""
    if observed.get("host_rule") == "all" and len(observed.get("product_hosts") or []) > 1:
        return ("No page and no --host: every host is counted as the product's ("
                + ", ".join(observed["product_hosts"]) + "); give --host for each host that is the product's "
                "so third-party calls are not listed.")
    return None


def unrecorded(root, doc):
    """Observed entry points (and unreadable HAR files) in the project's runs now that the saved inventory does not
    list: ["GET /x", ".clickthrough/runs/.../step-1.har (cannot be read)", ...]. Empty when it is up to date."""
    hosts, exclude = recorded_host_choice(doc)
    observed = observe(root, hosts=hosts, exclude=exclude)
    items = doc.get("items") if isinstance(doc, dict) else None
    known = {(i.get("kind"), i.get("what")) for i in items or [] if isinstance(i, dict) and i.get("source") == SOURCE}
    limits = {d.get("path") for d in doc.get("diagnostics") or [] if isinstance(d, dict)} if isinstance(doc, dict) else set()
    missing = [endpoint_what(e) for e in observed["endpoints"] if (e["kind"], endpoint_what(e)) not in known]
    missing += [f"{p['path']} (cannot be read)" for p in observed["problems"] if p["path"] not in limits]
    return missing


def stale_message(missing):
    shown = ", ".join(missing[:5]) + (f" and {len(missing) - 5} more" if len(missing) > 5 else "")
    return (f"traffic captured since it was generated shows {len(missing)} entry point(s) it does not list ({shown}); "
            "regenerate it with ct-inventory.py --json --out .clickthrough/inventory.json")


def openapi(observed, title):
    """An OpenAPI 3.1 document of the observed HTTP endpoints (pages and WebSocket connections left out)."""
    paths = {}
    for e in observed["endpoints"]:
        if e["kind"] != "route" or e["method"] not in HTTP_METHODS or e["method"] in ("CONNECT",):
            continue
        params = [{"name": p, "in": "path", "required": True, "schema": {"type": "string"}} for p in path_params(e["path"])]
        params += [{"name": q, "in": "query", "required": False, "schema": {"type": "string"}} for q in e["query"]]
        responses = {str(s): {"description": "Seen in captured traffic"} for s in e["statuses"]}
        if not responses:
            responses = {"default": {"description": "No response was recorded"}}
        operation = {"summary": f"{e['method']} {e['path']} (observed)",
                     "responses": responses, "x-observed": {"count": e["count"], "failed": e["failed"]}}
        if params:
            operation["parameters"] = params
        paths.setdefault(e["path"], {})[e["method"].lower()] = operation
    return {"openapi": "3.1.0",
            "info": {"title": f"{title} (observed)", "version": "observed",
                     "description": "Endpoints seen in captured traffic, not a contract: only what the runs exercised."},
            "paths": dict(sorted(paths.items()))}
