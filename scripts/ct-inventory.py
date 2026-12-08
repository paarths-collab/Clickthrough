#!/usr/bin/env python3
"""Dissect a codebase into the things a user (or an attacker) can reach.

Usage:
    python3 ct-inventory.py [PROJECT_DIR] [--json] [--out FILE]

Walks the source tree and lists, with file:line:
    page        UI routes and screens (see "Pages from client-side routers" below)
    route       HTTP / RPC endpoints (method + path), GraphQL fields, tRPC procedures,
                server actions, real-time message handlers
    cli         command-line commands and subcommands
    mcp_tool    tools an AI agent can call
    job         scheduled jobs, queues, workers, cron
    webhook     inbound webhook receivers
    outbound    calls this product makes to other systems (incl. user-supplied URLs)
    email       places that send email / SMS / push
    data_write  deletes and other destructive data writes
    env         environment variables the code reads

It is a heuristic starting map for `ct-discover` and `ct-security`, not a
complete or exact inventory: frameworks it does not know are missed, and
some matches are false. Check each entry against the code. No network
access, no writes outside --out. Needs only Python 3.

Pages from client-side routers (static text analysis; page items, and for
Remix / React Router v7 also `loader` = GET and `action` = POST route items):
    Detected  React Router (<Route path>, createBrowserRouter objects), TanStack
              Router createRoute({ path }), Vue Router, Angular Routes (path with
              component / loadComponent), in files that import the router
              package; Remix and React Router v7 flat file routes under
              app/routes (package.json lists @remix-run/* or @react-router/*);
              Expo Router files under app/ (package.json lists expo-router);
              React Navigation <Stack.Screen name="X"> as `screen X` (file
              imports @react-navigation/*). Nested paths are joined to the
              parent's path. A Vite single-page app also keeps its one
              /index.html page.
    Not detected, reported under "Scan limits" as "could not determine":
              route paths or screen names that are not string literals
              (computed, mapped from data), routes added at run time
              (addRoute, spread route arrays), route tables defined in a file
              that does not import the router, child tables loaded under
              another route (Angular loadChildren / forChild, listed with the
              parent only), explicit routes.ts in React Router v7, static
              React Navigation config, TanStack file routes, and TanStack
              routes whose parent is defined in another file. Not read at all:
              Remix nested-folder (v1) routes, remix.config.js overrides, Expo
              +api and +not-found files, Vue / Nuxt auto-routes outside pages/,
              and any other router.

API surfaces beyond plain HTTP routes (static text analysis, route items):
    GRAPHQL query|mutation|subscription <field>
              Detected  fields of `type Query/Mutation/Subscription` (also
                        `extend type`, and the root names a `schema { }` block
                        gives) in .graphql / .gql files and in gql`...` /
                        graphql`...` templates; NestJS @Query / @Mutation /
                        @Subscription methods in files importing @nestjs/graphql
                        (name option, then a literal first argument, then the
                        method name); `Query: {` / `Mutation: {` /
                        `Subscription: {` resolver maps in files that mention
                        resolvers, typeDefs, graphql or apollo.
              Could not determine: a NestJS `name` option that is not a string
                        literal, resolvers spread in from another object,
                        computed resolver names.
    TRPC query|mutation|subscription <key>
              Detected  `key: <...>procedure.input(...).query|mutation|
                        subscription(...)` call chains in files that mention
                        trpc. Only the leaf key is used: nested router prefixes
                        are not composed.
    ACTION <function>
              Detected  exported async functions of a file that starts with
                        'use server', and async functions whose first statement
                        is 'use server'.
              Could not determine: re-exports and unnamed default exports in a
                        'use server' file.
    WS <event>
              Detected  .on / .once handlers on socket / io / ws / wss / client /
                        nsp / *Socket receivers and @SubscribeMessage handlers
                        in files that import socket.io, ws or @nestjs/websockets
                        (or create a WebSocketServer). Lifecycle events
                        (connection, disconnect, error, close, ...) are skipped.
              Could not determine: event names that are not string literals.

Server route DSLs (static text analysis, route items; METHOD is ANY when the DSL does not fix one):
    Rails     .rb files that contain `routes.draw`: get / post / put / patch / delete / match
              with a literal path (a symbol, as in `post :archive`, is the path too), resources
              (ANY /x and ANY /x/:id), resource, root and mount (ANY plus a note). Prefixes come
              from the do / end blocks of the same file: namespace, scope with a path, resources
              (children under /x/:x_id; the name minus a trailing s, or :id when it has none),
              member and collection. Any other block adds nothing.
              Not read: only: / except: / path: options (every resources line lists its
              index and member path), the routes of a mounted engine or app, files pulled in by
              draw(:name), and paths that are not string literals (all reported as could not determine).
    Phoenix   .ex / .exs files that contain `Phoenix.Router` or `, :router`: live (GET), get / post /
              put / patch / delete / head / options, resources (ANY /x and ANY /x/:id), forward,
              with scope "/prefix" blocks. Routes nested inside a resources block are listed
              without the parent's path (reported as could not determine).
    ASP.NET   .cs controllers: [Route] / [RoutePrefix] on the class, [HttpGet("tpl")] and the other
              verbs or [Route] on actions, with [controller], [action] and [Area]-based [area]
              tokens; a template starting with / or ~/ replaces the class template. A
              `class XController` with no route attribute is conventional routing and is reported
              as could not determine, as are templates that are not string literals.
    Go        .go files: `.GET("/x"` (gin, echo) and `.Get("/x"` (chi) and the other verbs, `.Any`,
              `.Handle` and `.HandleFunc` (ANY). The http package itself is skipped. Group
              prefixes (`.Group` / `.Route` / `.Mount`) are not composed: routes are listed without
              them and each group is reported as could not determine.
    DRF       `router.register(r'users', ViewSet)` in .py files: ANY /users/ and ANY /users/{pk}/.
              The prefix of include(router.urls) is not composed; a prefix that is not a string
              literal is reported as could not determine.
    Nuxt      server/api and server/routes files (Nitro) when the nearest package.json lists nuxt or
              nitropack: the file path gives the route and a .get / .post / ... suffix the method.
              Not read: server/middleware, [[optional]] segments, and routes added by modules.
    SvelteKit `+server.ts` / `+server.js` under routes/: the folder path is the URL ((group) dropped,
              [x] -> :x, [[x]] -> :x?, [...rest] -> *rest) and each exported GET / POST / PUT /
              PATCH / DELETE / OPTIONS / HEAD is a method; `fallback` is ANY.

Scan limits: a file is reported as "no static adapter" only when it can declare
entry points that nothing here reads: OpenAPI / Swagger documents, serverless.yml,
.proto files, GitHub workflows with a schedule, and routes.yml, cron.yaml, app.yaml.

--json output is in a stable order (two scans of the same tree are byte-identical)
and carries `items_sha256` and `items_count`: the digest and number of the non-test
items as (kind, what, file, source), with the scan limits as (file, reason), line
numbers left out. An inventory review records them (`ct-approve.py inventory`), so the
review stays current across edits that add or remove no entry point.
"""
import argparse
import ast
from ct_core import identity
import hashlib
import json
import os
import posixpath
import re
import sys

SKIP_DIRS = {".git", "node_modules", "vendor", "dist", "build", "out", "target", ".next",
             ".nuxt", ".svelte-kit", "__pycache__", ".venv", "venv", "env", ".tox",
             "coverage", ".turbo", ".cache", "bin", "obj", ".gradle", ".idea",
             ".clickthrough", "clickthrough-tests", ".claude", ".agents", "Pods", "DerivedData"}
CODE_EXT = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".py", ".rb", ".go", ".rs",
            ".java", ".kt", ".kts", ".scala", ".cs", ".php", ".ex", ".exs", ".swift",
            ".html", ".c", ".cc", ".cpp", ".h", ".hpp", ".vue", ".svelte", ".dart", ".sql", ".astro", ".mdx"}
# A file is test code when its own name says so (x.test.ts, x_test.go,
# test_x.py, XTest.java, x.spec.js, fixtures, stories) or it sits in a test
# folder that is not part of the app's routes. A folder merely named
# "tests" inside app/, pages/ or routes/ is a real screen (e.g. "Test runs").
TEST_FILE = re.compile(r"([._-](test|spec|fixtures?|mocks?|stories|story)\.[a-z]+$)|"
                       r"(^test_[^/]+\.py$)|(_test\.(go|py|rb|exs)$)|((Test|Tests|IT|Spec)\.(java|kt|cs|scala)$)", re.I)
TEST_DIR = re.compile(r"(^|/)(tests?|__tests__|spec|specs|e2e|fixtures?|__mocks__|mocks?|testdata|test-data)(/|$)", re.I)
ROUTE_DIR = re.compile(r"(^|/)(app|pages|routes|views|screens)/")


def is_test_path(rel):
    rel = rel.replace(os.sep, "/")
    name = rel.rsplit("/", 1)[-1]
    if TEST_FILE.search(name):
        return True
    if TEST_DIR.search(rel):
        # Inside the app's route tree, a "tests" folder is a page, not test code.
        before = TEST_DIR.search(rel).start()
        return not ROUTE_DIR.search(rel[:before + 1])
    return False
MAX_BYTES = 1_500_000

M = r"(get|post|put|patch|delete|options|head|all)"
def flask_route(m):
    """@app.route('/x', methods=['POST', 'GET']) -> one entry per method; @app.get('/x') -> GET."""
    if m.group(1):
        return f"{m.group(1).upper()} {m.group(2)}"
    methods = re.search(r"methods\s*=\s*[\[(]([^\])]*)[\])]", m.string)
    if methods:
        names = [n.strip(" '\"").upper() for n in methods.group(1).split(",") if n.strip(" '\"")]
        if names:
            return f"{'|'.join(names)} {m.group(2)}"
    return f"GET {m.group(2)}"  # Flask's default when methods is not given


PATTERNS = [
    # ---- HTTP routes ----------------------------------------------------
    ("route", re.compile(r"\b(?:app|router|server|api|r|e|g|mux|fastify)\s*\.\s*" + M +
                         r"\s*\(\s*['\"`]([^'\"`]+)", re.I), lambda m: f"{m.group(1).upper()} {m.group(2)}"),
    ("route", re.compile(r"@(?:app|router|bp|blueprint|api|\w+_router)\s*\.\s*(?:route|" + M +
                         r")\s*\(\s*['\"]([^'\"]+)", re.I), flask_route),
    ("route", re.compile(r"@(Get|Post|Put|Patch|Delete|Request)Mapping\s*\(\s*(?:value\s*=\s*|path\s*=\s*)?['\"]?([^'\")]*)"),
     lambda m: f"{m.group(1).upper().replace('REQUEST', 'ANY')} {m.group(2) or '/'}"),
    ("route", re.compile(r"@(Get|Post|Put|Patch|Delete|All)\s*\(\s*['\"]?([^'\")]*)"),
     lambda m: f"{m.group(1).upper()} {m.group(2) or '/'}"),
    ("route", re.compile(r"\b(?:path|re_path|url)\s*\(\s*r?['\"]([^'\"]*)['\"]\s*,"), lambda m: f"ANY /{m.group(1)}"),
    ("route", re.compile(r"\b(get|post|put|patch|delete)\s+['\"](/[^'\"]*)['\"]"), lambda m: f"{m.group(1).upper()} {m.group(2)}"),
    ("route", re.compile(r"\bHandleFunc\s*\(\s*\"([^\"]+)\""), lambda m: f"ANY {m.group(1)}"),
    ("route", re.compile(r"\.route\s*\(\s*\"([^\"]+)\"\s*,\s*(get|post|put|patch|delete)"),
     lambda m: f"{m.group(2).upper()} {m.group(1)}"),
    ("route", re.compile(r"#\[(get|post|put|patch|delete)\s*\(\s*\"([^\"]+)\""), lambda m: f"{m.group(1).upper()} {m.group(2)}"),
    ("route", re.compile(r"\bMap(Get|Post|Put|Patch|Delete)\s*\(\s*\"([^\"]+)\""), lambda m: f"{m.group(1).upper()} {m.group(2)}"),
    ("route", re.compile(r"\bRoute::(get|post|put|patch|delete|any)\s*\(\s*['\"]([^'\"]+)"),
     lambda m: f"{m.group(1).upper()} {m.group(2)}"),
    ("route", re.compile(r"method\s*===?\s*['\"](GET|POST|PUT|PATCH|DELETE)['\"]\s*&&\s*\(?\s*\w+\s*===?\s*['\"](/[^'\"]+)", re.I),
     lambda m: f"{m.group(1).upper()} {m.group(2)}"),
    ("route", re.compile(r"method\s*===?\s*['\"](GET|POST|PUT|PATCH|DELETE)['\"]\s*&&\s*\(?\s*\w+\s*=\s*\w+\.match\(\s*/\^?((?:\\/|[^/])+)/", re.I),
     lambda m: f"{m.group(1).upper()} {m.group(2).replace(chr(92), '')}"),
    ("route", re.compile(r"^\s*export\s+(?:async\s+)?(?:function|const)\s+(GET|POST|PUT|PATCH|DELETE|OPTIONS|HEAD|fallback)\b"),
     lambda m: f"{'ANY' if m.group(1) == 'fallback' else m.group(1)} <file route>"),
    # ---- CLI ------------------------------------------------------------
    ("cli", re.compile(r"\.add_parser\s*\(\s*['\"]([^'\"]+)"), lambda m: m.group(1)),
    ("cli", re.compile(r"@(?:\w+\.)?(?:command|group)\s*\(\s*(?:name\s*=\s*)?['\"]?([\w:-]*)"), lambda m: m.group(1) or "<command>"),
    ("cli", re.compile(r"\.command\s*\(\s*['\"]([^'\"]+)"), lambda m: m.group(1)),
    ("cli", re.compile(r"#\[(?:command|clap)\s*\(([^)]*)\)"), lambda m: m.group(1)[:60]),
    ("cli", re.compile(r"&cobra\.Command\s*\{|\bUse:\s*\"([^\"]+)\""), lambda m: (m.group(1) or "<cobra command>")),
    # ---- MCP tools ------------------------------------------------------
    ("mcp_tool", re.compile(r"\.(?:tool|registerTool|addTool)\s*\(\s*['\"]([\w.-]+)"), lambda m: m.group(1)),
    ("mcp_tool", re.compile(r"@(?:mcp|server|app)\.tool\s*\("), lambda m: "<decorated tool>"),
    ("mcp_tool", re.compile(r"\bname:\s*['\"]([a-z][a-z0-9_]+)['\"]\s*,\s*description:"), lambda m: m.group(1)),
    # ---- jobs -----------------------------------------------------------
    ("job", re.compile(r"\b(cron\.schedule|schedule\.every|@Scheduled|@periodic_task|@shared_task|"
                       r"@celery\.task|@app\.task|BullMQ|new Worker\(|new Queue\(|setInterval\(|"
                       r"add_job\(|sidekiq_options|perform_later|tokio::spawn|cron\s*:)", re.I), lambda m: m.group(1)),
    # ---- webhooks -------------------------------------------------------
    ("webhook", re.compile(r"['\"`](/[\w/:\[\].{}$-]*webhook[\w/:\[\].{}$-]*)['\"`]", re.I), lambda m: m.group(1)[:80]),
    # ---- outbound -------------------------------------------------------
    ("outbound", re.compile(r"\b(fetch|axios(?:\.(?:get|post|put|patch|delete|request))?|requests\.(?:get|post|put|delete|request)|"
                            r"httpx\.(?:get|post|put|delete|request)|http\.(?:Get|Post)|reqwest::(?:get|Client)|"
                            r"urllib\.request\.urlopen|got|ky)\s*\(\s*([`'\"]?[^,)\n]{0,60})"),
     lambda m: f"{m.group(1)}({m.group(2).strip()}"),
    # ---- email / notifications -----------------------------------------
    ("email", re.compile(r"\b(sendMail|send_mail|resend\.\w+|sgMail|nodemailer|ses\.send|"
                         r"mailer\.\w+|EmailMessage|SmtpClient|twilio|sendSms|send_sms|webpush|"
                         r"generateLink|inviteUserByEmail|queueMail|enqueueEmail|sendEmail|send_email)", re.I), lambda m: m.group(1)),
    # ---- destructive writes --------------------------------------------
    ("data_write", re.compile(r"(\bDELETE\s+FROM\s+\w+|\bTRUNCATE\b|\bDROP\s+TABLE\b|\.delete\(\)|"
                              r"\.destroy\(|\.deleteMany\(|\.remove\(\s*\{|\.delete_many\(|"
                              r"\.delete\(\s*[\w.]+\s*[,)])"), lambda m: m.group(1)[:50]),
    # ---- env ------------------------------------------------------------
    ("env", re.compile(r"(?:process\.env\.|import\.meta\.env\.|os\.environ(?:\.get)?\(?\[?['\"]|"
                       r"os\.getenv\(['\"]|getenv\(\"|env::var\(\"|System\.getenv\(\"|ENV\[['\"])([A-Z][A-Z0-9_]{2,})"),
     lambda m: m.group(1)),
]

def page_from_path(rel):
    rel = rel.replace(os.sep, "/")
    m = re.search(r"(?:^|/)app/(.*?)/?page\.(tsx|jsx|ts|js|mdx)$", rel)
    if m:  # Next.js app router: drop (groups)
        parts = [p for p in m.group(1).split("/") if p and not (p.startswith("(") and p.endswith(")"))]
        return "/" + "/".join(parts)
    m = re.search(r"(?:^|/)pages/(.+)\.(tsx|jsx|ts|js|vue|svelte|astro|mdx)$", rel)
    if m and not m.group(1).startswith(("_", "api/")):
        route = re.sub(r"/?index$", "", m.group(1))
        return "/" + route
    m = re.search(r"(?:^|/)routes/(.*?)/?\+page\.svelte$", rel)
    if m:
        return "/" + m.group(1)
    return None


def api_from_path(rel):
    rel = rel.replace(os.sep, "/")
    m = re.search(r"(?:^|/)app/(.*?)/route\.(ts|js|tsx|jsx)$", rel)
    if m:
        parts = [p for p in m.group(1).split("/") if p and not (p.startswith("(") and p.endswith(")"))]
        return "/" + "/".join(parts)
    m = re.search(r"(?:^|/)pages/(api/.+)\.(ts|js)$", rel)
    if m:
        return "/" + re.sub(r"/?index$", "", m.group(1))
    m = re.search(r"(?:^|/)routes/(.*?)/?\+server\.(ts|js)$", rel)
    if m:  # SvelteKit
        return "/" + "/".join(sveltekit_segments(m.group(1)))
    return None


def sveltekit_segments(path):
    """URL segments of a SvelteKit route folder: (group) dropped, [x=matcher] -> :x, [[x]] -> :x?, [...x] -> *x."""
    parts = []
    for seg in path.split("/"):
        if seg and not (seg.startswith("(") and seg.endswith(")")):
            seg = re.sub(r"\[\[(\w+)(?:=\w+)?\]\]", r":\1?", seg)
            seg = re.sub(r"\[\.\.\.(\w+)(?:=\w+)?\]", r"*\1", seg)
            parts.append(re.sub(r"\[(\w+)(?:=\w+)?\]", r":\1", seg))
    return parts


# ---- client-side routers and file-route frameworks -------------------------
# Static text analysis only. A route table built at run time cannot be read this
# way, so it is reported in the diagnostics as "could not determine", not guessed.
CLIENT_EXT = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue"}
FILE_ROUTE_EXT = {".js", ".jsx", ".ts", ".tsx", ".mdx"}
ROUTER_IMPORT = re.compile(r"""(?:\bfrom\s*|\brequire\s*\(\s*|\bimport\s*)['"]"""
                           r"""(?:react-router(?:-dom)?(?:/[\w-]+)?|@tanstack/react-router|vue-router|@angular/router)['"]""")
NAVIGATION_IMPORT = re.compile(r"""['"]@react-navigation/""")
ROUTER_CONSTRUCT = re.compile(r"\b(?:createBrowserRouter|createHashRouter|createMemoryRouter|createRouter|"
                              r"createRoutesFromElements|useRoutes|provideRouter|RouterModule\.forRoot)\s*\(|<Routes\b")
RUNTIME_ROUTES = re.compile(r"\b\w*[rR]outer\s*\.\s*(?:addRoute|resetConfig)\s*\(|\.\.\.\s*[\w.]*[rR]outes\b")
ROUTE_KEYS = {"path", "index", "getParentRoute", "loadChildren", "component", "Component", "element",
              "loadComponent", "lazy", "components", "render"}
REAL_COMPONENT_KEYS = {"component", "Component", "element", "loadComponent", "lazy", "components", "render"}
JSX_ELEMENT_ATTRS = {"element", "Component", "component", "render", "lazy", "children"}
IDENT = re.compile(r"[A-Za-z_$][\w$]*")


def skip_string(text, i):
    """Index just past the string literal that starts at text[i]."""
    quote, n, j = text[i], len(text), i + 1
    while j < n and text[j] != quote:
        if text[j] == "\n" and quote != "`":
            return j  # a quote in JSX text must not swallow the rest of the file
        j += 2 if text[j] == "\\" else 1
    return min(j + 1, n)


def blank_comments(text):
    """Comments replaced by spaces: line numbers stay valid and commented-out routes vanish."""
    out, i, n = list(text), 0, len(text)
    while i < n:
        if text[i] in "'\"`":
            i = skip_string(text, i)
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
        else:
            i += 1
            continue
        for k in range(i, j):
            if out[k] != "\n":
                out[k] = " "
        i = j
    return "".join(out)


def prev_significant(text, i):
    i -= 1
    while i >= 0 and text[i].isspace():
        i -= 1
    return text[i] if i >= 0 else ""


def literal_string(text, j):
    """The value of a plain string literal at text[j], or None when it is computed."""
    m = re.compile(r"""(['"])([^'"\\\n]*)\1|`([^`$\\]*)`""").match(text, j)
    if not m or not re.compile(r"\s*(?:[,}\])]|$)").match(text, m.end()):
        return None  # 'a' + b, a ternary or a call: not a plain literal
    return m.group(2) if m.group(1) else m.group(3)


def join_route(base, path):
    full = path if path.startswith("/") else (base or "") + "/" + path
    full = re.sub(r"/{2,}", "/", full)
    if len(full) > 1:
        full = full.rstrip("/")
    return full or "/"


def parse_route_objects(text):
    """Object literals as frames; a frame carries the route keys (path, element, children, ...) found directly in it."""
    frames, stack = [], []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        word = IDENT.match(text, i) if c.isalpha() or c in "_$" else None
        if c in "'\"`":
            i = skip_string(text, i)
        elif c == "{":
            named = re.search(r"(?:const|let|var)\s+([\w$]+)\s*(?::[^=]+)?=\s*create(?:Root)?Route\w*\s*(?:<[^()]*>)?\s*"
                              r"(?:\(\s*\))?\s*\(\s*$", text[max(0, i - 200):i])
            frame = {"pos": i, "parent": stack[-1] if stack else None, "keys": set(), "path": None, "dynamic": False,
                     "index": False, "parent_name": None, "parent_dyn": False, "lazy": None,
                     "named": named.group(1) if named else None}
            frames.append(frame)
            stack.append(frame)
            i += 1
        elif c == "}":
            if stack:
                stack.pop()
            i += 1
        elif word:
            key, i = word.group(), word.end()
            colon = re.compile(r"\s*:\s*").match(text, i)
            start = word.start()
            if (stack and key in ROUTE_KEYS and colon and text[start - 1:start] != "."
                    and prev_significant(text, start) in "{,"):
                frame, value = stack[-1], colon.end()
                frame["keys"].add(key)
                if key == "path":
                    frame["path_pos"] = start
                    frame["path"] = literal_string(text, value)
                    frame["dynamic"] = frame["path"] is None
                elif key == "index":
                    frame["index"] = text.startswith("true", value)
                elif key == "getParentRoute":
                    parent = re.compile(r"\(\s*\)\s*=>\s*([\w$]+)\s*[,}\n]").match(text, value)
                    frame["parent_name"] = parent.group(1) if parent else None
                    frame["parent_dyn"] = parent is None
                elif key == "loadChildren":
                    lazy = re.compile(r"""\(\s*\)\s*=>\s*import\(\s*['"]([^'"]+)['"]""").match(text, value)
                    frame["lazy"], frame["lazy_pos"] = (lazy.group(1) if lazy else ""), start
        else:
            i += 1
    return frames


def frame_path(frame, named, depth=0):
    """Full URL path of a route object, or None when its parents cannot be resolved statically."""
    if depth > 25 or frame["dynamic"]:
        return None
    base = frame_base(frame, named, depth)
    if base is None:
        return None
    own = frame["path"]
    if own is None:
        return base
    if frame["parent_name"]:  # TanStack code-based routes: $id is a parameter, $ alone a splat
        own = "/".join("*" if s == "$" else ":" + s[1:] if s.startswith("$") else s for s in own.split("/"))
    return join_route(base, own)


def frame_base(frame, named, depth):
    if frame["parent_dyn"]:
        return None
    if frame["parent_name"]:
        parent = named.get(frame["parent_name"])
        if parent is not None:
            return frame_path(parent, named, depth + 1)
        return "" if re.search("root", frame["parent_name"], re.I) else None
    ancestor = frame["parent"]
    while ancestor is not None and ancestor["path"] is None and not ancestor["dynamic"]:
        ancestor = ancestor["parent"]
    return "" if ancestor is None else frame_path(ancestor, named, depth + 1)


def match_brace(text, j, limit, pair="{}"):
    """Index just past the closing bracket that matches the opening one at text[j]."""
    depth = 0
    while j < limit:
        if text[j] in "'\"`":
            j = skip_string(text, j)
            continue
        depth += 1 if text[j] == pair[0] else -1 if text[j] == pair[1] else 0
        j += 1
        if depth == 0:
            return j
    return limit


def jsx_tag_end(text, i):
    depth, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"`":
            i = skip_string(text, i)
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif c == ">" and depth <= 0 and text[i - 1] != "=":
            return i
        i += 1
    return None


def jsx_attrs(text, i, end):
    """Top-level attributes of a JSX tag as name -> (kind, value); not those of nested elements."""
    attrs = {}
    name_re, eq_re = re.compile(r"\s*([A-Za-z_$][\w$:.-]*)"), re.compile(r"\s*=\s*")
    while i < end:
        m = name_re.match(text, i)
        if not m:
            i = match_brace(text, i, end) if text[i] == "{" else i + 1
            continue
        name, i = m.group(1), m.end()
        eq = eq_re.match(text, i)
        if not eq:
            attrs[name] = ("flag", "")
            continue
        i = eq.end()
        if i < end and text[i] in "'\"":
            k = skip_string(text, i)
            attrs[name] = ("str", text[i + 1:k - 1])
            i = k
        elif i < end and text[i] == "{":
            k = match_brace(text, i, end)
            attrs[name] = ("expr", text[i + 1:k - 1].strip())
            i = k
        else:
            attrs[name] = ("expr", "")
            i += 1
    return attrs


def attr_literal(attr):
    """Plain string value of a JSX attribute, or None when it is computed."""
    kind, value = attr
    if kind == "str":
        return value
    m = re.fullmatch(r"""(['"])([^'"\\]*)\1|`([^`$\\]*)`""", value)
    return None if not m else (m.group(2) if m.group(1) else m.group(3))


def jsx_routes(text):
    """<Route> elements with their nesting."""
    nodes, stack = [], []
    for m in re.finditer(r"<Route(?=[\s/>])|</Route\s*>", text):
        if m.group(0).startswith("</"):
            if stack:
                stack.pop()
            continue
        end = jsx_tag_end(text, m.end())
        if end is None:
            continue
        parent = stack[-1] if stack else None
        if parent:
            parent["child_routes"] = True
        node = {"pos": m.start(), "parent": parent, "attrs": jsx_attrs(text, m.end(), end), "child_routes": False}
        nodes.append(node)
        if text[end - 1] != "/":
            stack.append(node)
    return nodes


def jsx_node_path(node, depth=0):
    """Full URL path of a <Route>, or None when a path on the way is computed."""
    attr = node["attrs"].get("path")
    own = attr_literal(attr) if attr else ""
    base = "" if node["parent"] is None else jsx_node_path(node["parent"], depth + 1) if depth < 25 else None
    return None if own is None or base is None else join_route(base, own)


def client_routes(text):
    """Pages declared by a client-side router in one comment-free file.

    Returns (pages, notes, lazy, child_module): pages are (what, offset), notes
    are (offset, reason) for what could not be determined, lazy lists the module
    specifiers that hold child route tables, child_module is True when this
    file's own route table is mounted under another route.
    """
    pages, notes, lazy = [], [], []
    router, navigation = bool(ROUTER_IMPORT.search(text)), bool(NAVIGATION_IMPORT.search(text))
    computed = "route path is computed at run time, not a string literal"
    if router:
        frames = parse_route_objects(text)
        named = {f["named"]: f for f in frames if f["named"]}
        for f in frames:
            if f["lazy"] is not None:
                if f["lazy"]:
                    lazy.append(f["lazy"])
                notes.append((f["lazy_pos"], "child routes of this route live in another module and are not listed with this prefix"))
            pos = f.get("path_pos", f["pos"])
            if not f["keys"] & REAL_COMPONENT_KEYS:
                continue  # redirects and path-only groups are not screens
            if f["dynamic"]:
                notes.append((pos, computed))
            elif f["path"] is not None or f["index"]:
                path = frame_path(f, named)
                if path is None:
                    notes.append((pos, "route is nested under a parent whose path is not static or not defined in this file"))
                else:
                    pages.append((path, pos))
        for node in jsx_routes(text):
            attr = node["attrs"].get("path")
            if attr is None and "index" not in node["attrs"]:
                continue
            if attr is not None and attr_literal(attr) is None:
                notes.append((node["pos"], computed))
            elif JSX_ELEMENT_ATTRS & set(node["attrs"]) or not node["child_routes"]:  # not a bare layout group
                path = jsx_node_path(node)
                if path is None:
                    notes.append((node["pos"], "route is nested under a parent whose path is computed at run time"))
                else:
                    pages.append((path, node["pos"]))
        for m in re.finditer(r"\bcreateFileRoute\b", text):
            notes.append((m.start(), "TanStack file-based routes are not read"))
    if navigation:
        for m in re.finditer(r"<(?:[A-Za-z_$][\w$]*\.)?Screen(?=[\s/>])", text):
            end = jsx_tag_end(text, m.end())
            name = jsx_attrs(text, m.end(), end).get("name") if end else None
            value = attr_literal(name) if name else None
            if value:
                pages.append(("screen " + value, m.start()))
            else:
                notes.append((m.start(), "screen name is computed at run time"))
        for m in re.finditer(r"\bcreate\w*Navigator\s*\(\s*\{|\bcreateStaticNavigation\b", text):
            notes.append((m.start(), "static navigator config (screens object) is not read"))
    if router or navigation:
        for m in RUNTIME_ROUTES.finditer(text):
            notes.append((m.start(), "routes are added or spread in at run time"))
    construct = ROUTER_CONSTRUCT.search(text) if router else None
    if construct and not pages and not notes:
        notes.append((construct.start(), "a router is set up here but no static route table was found in this file"))
    return pages, notes, lazy, router and bool(re.search(r"RouterModule\.forChild\s*\(", text))


def nearest_package(root, rel, cache):
    """(folder, dependency names) of the package.json closest to rel, or None."""
    folder = os.path.dirname(rel)
    while True:
        if (root, folder) not in cache:
            deps = None
            try:
                with open(os.path.join(root, folder, "package.json"), encoding="utf-8") as handle:
                    data = json.load(handle)
                deps = set()
                for section in ("dependencies", "devDependencies", "peerDependencies"):
                    if isinstance(data.get(section), dict):
                        deps.update(data[section])
            except (OSError, ValueError, AttributeError):
                pass
            cache[(root, folder)] = deps
        if cache[(root, folder)] is not None:
            return folder, cache[(root, folder)]
        if not folder:
            return None
        folder = os.path.dirname(folder)


def remix_segments(name):
    """Remix / React Router v7 flat route name to URL segments."""
    parts = []
    for seg in re.split(r"\.(?![^\[]*\])", name):
        if seg.startswith("_"):
            continue  # "_index" is the parent's own page; "_layout" is a pathless layout
        seg = re.sub(r"\[(.*?)\]", r"\1", seg[:-1] if seg.endswith("_") else seg)
        optional = seg.startswith("(") and seg.endswith(")")
        seg = seg[1:-1] if optional else seg
        seg = "*" if seg == "$" else ":" + seg[1:] if seg.startswith("$") else seg
        parts.append(seg + ("?" if optional else ""))
    return parts


def expo_segments(name):
    parts = []
    for seg in name.split("/"):
        if seg == "index" or seg.startswith("(") and seg.endswith(")"):
            continue
        splat = re.fullmatch(r"\[\.\.\.(\w+)\]", seg)
        parts.append("*" + splat.group(1) if splat else re.sub(r"\[(\w+)\]", r":\1", seg))
    return parts


def file_routes(root, rel, text, diagnostics, cache):
    """(kind, what, line) from Remix / React Router v7 flat file routes and Expo Router files.

    Only when the nearest package.json lists the framework.
    """
    rel = rel.replace(os.sep, "/")
    package = nearest_package(root, rel, cache)
    if not package:
        return []
    folder, deps = package
    inside = rel[len(folder) + 1 if folder else 0:]
    default = re.search(r"^\s*export\s+default\b|^\s*export\s*\{[^}]*\bdefault\b", text, re.M)
    line = lambda match: text[:match.start()].count("\n") + 1
    if any(d.startswith(("@remix-run/", "@react-router/")) for d in deps):
        if re.match(r"app/routes\.(?:tsx?|jsx?)$", inside):
            if re.search(r"\b(?:route|index|layout|prefix)\s*\(", text):
                diagnostics.append({"path": rel, "reason": "could not determine: routes.ts lists routes explicitly; it is not "
                                    "evaluated, so pages under app/routes may be missing or wrong"})
            return []
        m = re.match(r"app/routes/([^/]+?)(?:/(?:route|index))?\.(?:tsx|jsx|ts|js|mdx)$", inside)
        explicit = os.path.join(root, folder, "app", "routes.ts")
        if not m or os.path.isfile(explicit) and "flatRoutes" not in open(explicit, encoding="utf-8", errors="replace").read():
            return []  # not a route module, or an explicit routes.ts replaces the file convention
        last = m.group(1).split(".")[-1]
        if last.startswith("_") and last != "_index":
            return []  # pathless layout: it wraps pages, it is not one
        path = "/" + "/".join(remix_segments(m.group(1)))
        found = [("page", path, line(default))] if default else []
        for export, method in (("loader", "GET"), ("action", "POST")):
            e = re.search(r"^\s*export\s+(?:async\s+)?(?:function\*?|const|let|var)\s+" + export + r"\b", text, re.M)
            if e:
                found.append(("route", f"{method} {path}", line(e)))
        return found
    if "expo-router" in deps:
        m = re.match(r"(?:src/)?app/(.+)\.(?:tsx|jsx|ts|js)$", inside)
        if not m or not default:
            return []
        name = re.sub(r"\.(?:web|native|ios|android)$", "", m.group(1))
        if name.rsplit("/", 1)[-1].startswith(("_layout", "+")) or name.endswith("+api"):
            return []
        return [("page", "/" + "/".join(expo_segments(name)), line(default))]
    return []


def add_client_routes(client, found, seen, diagnostics):
    """Turn the per-file router results into items; route tables loaded by another route are reported, not listed."""
    targets = {posixpath.normpath(posixpath.join(posixpath.dirname(rel), spec))
               for rel, (_, _, _, _, specs, _) in client.items() for spec in specs if spec.startswith(".")}
    for rel, (is_test, text, pages, notes, _, child_module) in sorted(client.items()):
        where = lambda offset: f"{rel}:{text.count(chr(10), 0, offset) + 1}"
        stem = posixpath.splitext(rel)[0]
        mounted = child_module or rel in targets or stem in targets or stem.endswith("/index") and stem[:-6] in targets
        if mounted and not is_test:
            diagnostics.append({"path": rel, "reason": "could not determine: this route table is mounted under another "
                                "route's path, so its pages are not listed"})
        for what, offset in pages if not mounted else []:
            if ("page", what, rel) not in seen:
                seen.add(("page", what, rel))
                found.append({"kind": "page", "what": what, "where": where(offset), "test": is_test})
        for offset, reason in notes:
            entry = {"path": where(offset), "reason": "could not determine: " + reason}
            if not is_test and entry not in diagnostics:
                diagnostics.append(entry)


# ---- GraphQL, tRPC, server actions and real-time handlers ------------------
# Each reader returns (items, notes): items are (what, offset), notes are
# (offset, reason) for what the text does not settle.
SPACE = re.compile(r"\s*")
SDL_EXT = {".graphql", ".gql"}
JS_EXT = CLIENT_EXT | {".svelte"}
GQL_KINDS = {"Query": "query", "Mutation": "mutation", "Subscription": "subscription"}
RESOLVER_KEY = re.compile(r"""(?:async\s+)?\*?\s*(?:([A-Za-z_$][\w$]*)|'([^'\\\n]*)'|"([^"\\\n]*)")\s*(?=[(:,}])""")
TRPC_KEY = re.compile(r"""(?:([A-Za-z_$][\w$]*)|'([^'\\\n]*)'|"([^"\\\n]*)")\s*:\s*"""
                      r"""(?:[A-Za-z_$][\w$]*\s*\.\s*)*[\w$]*[Pp]rocedure(?![\w$])""")
WS_IMPORT = re.compile(r"""(?:\bfrom\s*|\brequire\s*\(\s*|\bimport\s*)['"](?:socket\.io|ws|@nestjs/websockets)['"]|"""
                       r"""\bnew\s+WebSocketServer\b|\bWebSocket\.Server\b""")
WS_RECEIVER = re.compile(r"(?:\b(?:socket|io|ws|wss|client|nsp)\b|\b[\w$]*[sS]ocket\b|\bio\s*\.\s*of\s*\([^()]*\))"
                         r"\s*\.\s*(?:on|once)\s*\(\s*")
WS_LIFECYCLE = {"connection", "connect", "disconnect", "disconnecting", "error", "close", "open", "ping", "pong",
                "upgrade", "headers", "listening", "new_namespace", "connect_error", "newListener",
                "removeListener", "wsClientError", "redirect", "unexpected-response"}
ADAPTER_FILES = {"serverless.yml", "serverless.yaml", "routes.yml", "routes.yaml", "cron.yaml", "app.yaml"}
OPENAPI_YAML = re.compile(r"""^["']?(?:openapi|swagger)["']?\s*:""", re.M)


def sdl_mask(text):
    """GraphQL SDL with # comments and string descriptions replaced by spaces; line numbers stay valid."""
    out, i, n = list(text), 0, len(text)
    while i < n:
        if text.startswith('"""', i):
            j = text.find('"""', i + 3)
            j = n if j < 0 else j + 3
        elif text[i] == '"':
            j = skip_string(text, i)
        elif text[i] == "#":
            j = text.find("\n", i)
            j = n if j < 0 else j
        else:
            i += 1
            continue
        for k in range(i, j):
            if out[k] != "\n":
                out[k] = " "
        i = j
    return "".join(out)


def sdl_fields(text):
    """(what, offset) for each field of the Query / Mutation / Subscription types of GraphQL SDL text."""
    text = sdl_mask(text)
    n = len(text)
    roots = {}
    for m in re.finditer(r"\bschema\s*\{", text):  # a schema block names the root types and replaces the defaults
        body = text[m.end():match_brace(text, m.end() - 1, n)]
        roots.update({name: kind for kind, name in re.findall(r"\b(query|mutation|subscription)\s*:\s*(\w+)", body)})
    roots = roots or GQL_KINDS
    items = []
    for m in re.finditer(r"\btype\s+(\w+)(?:(?!\btype\b)[^{}])*\{", text):
        kind = roots.get(m.group(1))
        if not kind:
            continue
        end, i, braces, parens = match_brace(text, m.end() - 1, n), m.end(), 0, 0
        while i < end - 1:
            word = IDENT.match(text, i)
            if word:  # a field is a name followed by ( or : at the top of the block; arguments and directives are not
                if not braces and not parens and text[i - 1] != "@" and re.compile(r"\s*[(:]").match(text, word.end()):
                    items.append((f"GRAPHQL {kind} {word.group()}", i))
                i = word.end()
                continue
            braces += 1 if text[i] == "{" else -1 if text[i] == "}" else 0
            parens += 1 if text[i] == "(" else -1 if text[i] == ")" else 0
            i += 1
    return items


def nest_method(text, i):
    """Name of the method declared after the decorator that ends at text[i], or None (a parameter decorator)."""
    while True:
        i = SPACE.match(text, i).end()
        decorator = re.compile(r"@[\w$.]+").match(text, i)
        if not decorator:
            break
        i = decorator.end()
        if text.startswith("(", i):
            i = match_brace(text, i, len(text), "()")
    m = re.compile(r"(?:(?:public|private|protected|static|async|override)\s+)*([A-Za-z_$][\w$]*)\s*[(<]").match(text, i)
    return m.group(1) if m else None


def resolver_map_fields(text, brace, kind):
    """(items, notes) for the top-level keys of the resolver object whose { is at text[brace]."""
    items, notes = [], []
    end, i, depth = match_brace(text, brace, len(text)), brace + 1, 0
    while i < end - 1:
        c = text[i]
        if depth == 0 and not c.isspace() and prev_significant(text, i) in ("{", ","):
            key = RESOLVER_KEY.match(text, i)
            if key:
                items.append((f"GRAPHQL {kind} " + next(g for g in key.groups() if g is not None), i))
                i = key.end()
                continue
            if text.startswith("...", i):
                notes.append((i, "resolvers are spread in from another object"))
                i += 3
                continue
            if c == "[":
                notes.append((i, "resolver field name is computed"))
        if c in "'\"`":
            i = skip_string(text, i)
            continue
        depth += 1 if c in "({[" else -1 if c in ")}]" else 0
        i += 1
    return items, notes


def graphql_items(text):
    items, notes, n = [], [], len(text)
    for m in re.finditer(r"\b(?:gql|graphql)\s*`", text):
        end = skip_string(text, m.end() - 1)
        items += [(what, m.end() + offset) for what, offset in sdl_fields(text[m.end():end - 1])]
    if "@nestjs/graphql" in text:
        for m in re.finditer(r"^[ \t]*@(Query|Mutation|Subscription)\s*\(", text, re.M):
            close = match_brace(text, m.end() - 1, n, "()")
            method, args, at = nest_method(text, close), text[m.end():close - 1], m.start(1) - 1
            if method is None:
                continue  # @Query() as a parameter decorator, not a resolver
            option = re.search(r"\bname\s*:\s*", args)
            first = SPACE.match(args, 0).end()
            if option:
                name = literal_string(args, option.end())
            elif args[first:first + 1] in ("'", '"', "`"):
                name = literal_string(args, first)
            else:
                name = method
            if name is None:
                notes.append((at, "GraphQL field name is computed"))
            else:
                items.append((f"GRAPHQL {GQL_KINDS[m.group(1)]} {name}", at))
    if re.search(r"resolvers|typedefs|graphql|apollo", text, re.I):
        for m in re.finditer(r"\b(Query|Mutation|Subscription)\s*:\s*\{", text):
            if prev_significant(text, m.start()) in ("{", ","):
                found, found_notes = resolver_map_fields(text, m.end() - 1, GQL_KINDS[m.group(1)])
                items += found
                notes += found_notes
    return items, notes


def trpc_kind(text, i):
    """query, mutation or subscription: where the call chain that continues at text[i] ends, or None."""
    while True:
        i = SPACE.match(text, i).end()
        if not text.startswith(".", i):
            return None
        step = IDENT.match(text, SPACE.match(text, i + 1).end())
        if not step:
            return None
        i = SPACE.match(text, step.end()).end()
        if text.startswith("(", i):
            if step.group() in ("query", "mutation", "subscription"):
                return step.group()
            i = match_brace(text, i, len(text), "()")


def trpc_items(text):
    items = []
    if "trpc" in text.lower():
        for m in TRPC_KEY.finditer(text):
            kind = trpc_kind(text, m.end()) if prev_significant(text, m.start()) in ("{", ",") else None
            if kind:
                items.append((f"TRPC {kind} " + next(g for g in m.groups() if g is not None), m.start()))
    return items, []


def has_use_server_body(text, i):
    """True when the function whose parameter list ends at text[i] starts with a 'use server' statement."""
    i = SPACE.match(text, i).end()
    if text.startswith(":", i):  # TypeScript return type: the body is the first { outside <...>
        angle = 0
        while i < len(text) and not (text[i] == "{" and angle <= 0):
            angle += 1 if text[i] == "<" else -1 if text[i] == ">" and text[i - 1] != "=" else 0
            i += 1
    i = SPACE.match(text, i).end()
    if text.startswith("=>", i):
        i = SPACE.match(text, i + 2).end()
    return bool(re.compile(r"""\{\s*(['"])use server\1""").match(text, i))


def action_items(text):
    items, notes, names = [], [], set()
    if not re.search(r"""(['"])use server\1""", text):
        return items, notes
    n = len(text)

    def add(name, offset):
        if name not in names:
            names.add(name)
            items.append((f"ACTION {name}", offset))

    if re.match(r"""\s*(['"])use server\1\s*;?""", text):
        unnamed = "server action exported without a name here"
        for m in re.finditer(r"^[ \t]*export\s+(?:default\s+)?async\s+function\s*\*?\s*([A-Za-z_$][\w$]*)?\s*[(<]", text, re.M):
            if m.group(1):
                add(m.group(1), m.start())
            else:
                notes.append((m.start(), unnamed))
        for m in re.finditer(r"^[ \t]*export\s+(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*async\b", text, re.M):
            add(m.group(1), m.start())
        for m in re.finditer(r"^[ \t]*export\s+default\s+async\b(?!\s*function\b)|^[ \t]*export\s*[{*]", text, re.M):
            notes.append((m.start(), unnamed))
    for m in re.finditer(r"\basync\s+function\s*\*?\s*([A-Za-z_$][\w$]*)\s*(?:<[^()]*>)?\s*\(", text):
        if has_use_server_body(text, match_brace(text, m.end() - 1, n, "()")):
            add(m.group(1), m.start())
    for m in re.finditer(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*async\s*(?:(\()|[A-Za-z_$][\w$]*(?=\s*=>))", text):
        if has_use_server_body(text, match_brace(text, m.end() - 1, n, "()") if m.group(2) else m.end()):
            add(m.group(1), m.start())
    return items, notes


def ws_items(text):
    items, notes = [], []
    if not WS_IMPORT.search(text):
        return items, notes
    for m in WS_RECEIVER.finditer(text):
        event = literal_string(text, m.end())
        if event is None:
            notes.append((m.start(), "event name is computed"))
        elif event not in WS_LIFECYCLE:
            items.append((f"WS {event}", m.start()))
    for m in re.finditer(r"@SubscribeMessage\s*\(\s*", text):
        event = literal_string(text, m.end())
        if event is None:
            notes.append((m.start(), "event name is computed"))
        else:
            items.append((f"WS {event}", m.start()))
    return items, notes


# ---- server route DSLs: Rails, Phoenix, ASP.NET, Go, DRF, Nuxt ---------------
# Same contract as the readers above: (items, notes) with offsets into the text.
BLOCK_OPEN = re.compile(r"\bdo(?:\s*\|[^|]*\|)?$")
RUBY_BLOCK_KEYWORD = re.compile(r"(?:if|unless|case|begin|while|until|for|def|class|module)\b")
RAILS_VERBS = {"get", "post", "put", "patch", "delete", "match"}
PHOENIX_VERBS = {"get", "post", "put", "patch", "delete", "head", "options"}
RAILS_SYMBOLS = re.compile(r":\w+(?!\w)(?!\s*=>)(?:\s*,\s*:\w+(?!\w)(?!\s*=>))*")
CS_VERBS = {"HttpGet": "GET", "HttpPost": "POST", "HttpPut": "PUT", "HttpPatch": "PATCH",
            "HttpDelete": "DELETE", "HttpHead": "HEAD", "HttpOptions": "OPTIONS"}
GO_ROUTE = re.compile(r"""(?<!\bhttp)\.\s*(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|Get|Post|Put|Patch|Delete|Head|"""
                      r"""Options|Any|HandleFunc|Handle)\s*\(\s*"(/[^"]*)\"""")
GO_GROUP = re.compile(r"""\.\s*(?:Group|Route|Mount)\s*\(\s*"([^"]*)\"""")
DRF_REGISTER = re.compile(r"^[ \t]*[\w.]*[Rr]outer\s*\.\s*register\s*\(", re.M)
NITRO_FILE = re.compile(r"server/(api|routes)/(.+?)(?:\.(get|post|put|patch|delete|head|options))?\.(?:ts|js|mjs)")


def path_under(prefix, path):
    return join_route(prefix, path.lstrip("/"))


def route_literal(args):
    """The quoted string at the start of args, or None when it is interpolated or not a string."""
    m = re.match(r"""(['"])([^'"\\]*)\1""", args)
    return None if not m or "#{" in m.group(2) else m.group(2)


def dsl_routes(text, statement, keyword_blocks=None):
    """(items, notes) of a Rails or Phoenix route file; `statement` reads one line given the current prefix.

    A line that ends in `do` opens a block and a line that is just `end` closes one, so a prefix
    holds for the lines inside its block. Ruby also opens blocks with keywords (if, def, ...).
    """
    items, notes, stack, offset = [], [], [], 0
    for raw in text.splitlines(keepends=True):
        line = re.sub(r"(?:^|\s)#(?!\{).*$", "", raw.strip())
        if line == "end":
            if stack:
                stack.pop()
        elif line:
            prefix = stack[-1]["path"] if stack else ""
            whats, reasons, frame = statement(line, prefix, stack)
            items += [(what, offset) for what in whats]
            notes += [(offset, reason) for reason in reasons]
            if BLOCK_OPEN.search(line) or keyword_blocks and keyword_blocks.match(line):
                stack.append(frame)
        offset += len(raw)
    return items, notes


def rails_statement(line, prefix, stack):
    """(route items, reasons, frame the line opens) for one line of a Rails routes file."""
    whats, reasons, frame = [], [], {"path": prefix}
    word, rest = re.match(r"(\w*)\s*\(?\s*(.*)$", line).groups()
    if word in RAILS_VERBS:
        symbol = re.match(r":(\w+)", rest)
        path = symbol.group(1) if symbol else route_literal(rest)
        if path is None:
            reasons.append("route path is not a string literal")
        else:
            whats.append(f"{'ANY' if word == 'match' else word.upper()} {path_under(prefix, path)}")
    elif word in ("resources", "resource"):
        names = RAILS_SYMBOLS.match(rest)
        if not names:
            reasons.append("resource name is not a symbol literal")
        for name in re.findall(r":(\w+)", names.group()) if names else []:
            base = path_under(prefix, name)
            whats += ["ANY " + base] + (["ANY " + path_under(base, ":id")] if word == "resources" else [])
            param = ":" + name[:-1] + "_id" if name.endswith("s") else ":id"
            frame = {"path": path_under(base, param), "res": base} if word == "resources" else {"path": base}
        if names and names.group().count(":") > 1 and BLOCK_OPEN.search(line):
            frame = {"path": prefix}
            reasons.append("nested routes under several resources are listed without their parent path")
    elif word in ("member", "collection") and BLOCK_OPEN.search(line):
        parent = next((f for f in reversed(stack) if f.get("res")), None)
        if parent:
            frame = {"path": path_under(parent["res"], ":id") if word == "member" else parent["res"]}
    elif word == "namespace":
        name = re.match(r"""[:'"]([\w/-]+)""", rest)
        if name:
            frame = {"path": path_under(prefix, name.group(1))}
    elif word == "scope":
        path = re.match(r"""(['"])([^'"]*)\1""", rest) or re.search(r"""\bpath\s*(?::|=>)\s*(['"])([^'"]*)\1""", rest)
        if path and path.group(2).strip("/"):
            frame = {"path": path_under(prefix, path.group(2))}
    elif word == "root":
        whats.append("GET " + join_route(prefix, ""))
    elif word == "mount":
        path = re.search(r"""(?:=>|\bat:)\s*(['"])([^'"]*)\1""", rest)
        if path:
            whats.append("ANY " + path_under(prefix, path.group(2)))
        reasons.append("routes of the mounted engine or app are not listed" if path else "mount path is not a string literal")
    elif word == "draw":
        reasons.append("routes drawn from another file are not listed")
    return whats, reasons, frame


def phoenix_statement(line, prefix, stack):
    """(route items, reasons, frame the line opens) for one line of a Phoenix router."""
    whats, reasons, frame = [], [], {"path": prefix}
    word, rest = re.match(r"(\w*)\s*\(?\s*(.*)$", line).groups()
    path = route_literal(rest) if rest.startswith('"') else None
    if word == "scope":
        if path and path.strip("/"):
            frame = {"path": path_under(prefix, path)}
    elif word in PHOENIX_VERBS | {"live", "forward", "resources"}:
        if path is None:
            reasons.append("route path is not a string literal")
        elif word == "resources":
            whats += ["ANY " + path_under(prefix, path), "ANY " + path_under(prefix, path + "/:id")]
            if BLOCK_OPEN.search(line):
                reasons.append("nested resources are listed without their parent path")
        else:
            method = "GET" if word == "live" else "ANY" if word == "forward" else word.upper()
            whats.append(f"{method} {path_under(prefix, path)}")
    return whats, reasons, frame


def rails_items(text):
    return dsl_routes(text, rails_statement, RUBY_BLOCK_KEYWORD)


def phoenix_items(text):
    return dsl_routes(text, phoenix_statement)


def cs_attributes(body):
    """(name, arguments) of each attribute in the text between the brackets of one C# attribute list."""
    found, i = [], 0
    while True:
        m = re.compile(r"[\s,]*([\w.]+)").match(body, i)
        if not m:
            return found
        i, args = m.end(), ""
        j = SPACE.match(body, i).end()
        if body.startswith("(", j):
            i = match_brace(body, j, len(body), "()")
            args = body[j + 1:i - 1]
        found.append((re.sub(r"Attribute$", "", m.group(1).rsplit(".", 1)[-1]), args))


def cs_template(args):
    """(template, ok): the string literal that starts a route attribute's arguments, None when it has none.

    ok is False when there is a first argument that is not a plain string literal.
    """
    args = args.strip()
    if not args or re.match(r"\w+\s*=(?!=)", args):
        return None, True
    value = literal_string(args, 0) if args[0] == '"' else None
    return value, value is not None


def cs_action(controller, offset, name, attrs):
    """(items, notes) of one controller action from its attributes."""
    items, notes = [], []
    verbs = [(CS_VERBS[a], args) for a, args in attrs if a in CS_VERBS]
    route = next((args for a, args in attrs if a == "Route"), None)
    controller["routed"] = controller["routed"] or bool(verbs) or route is not None
    for verb, args in verbs or ([("ANY", route)] if route is not None else []):
        template, ok = cs_template(args)
        if template is None and ok and route is not None:
            template, ok = cs_template(route)  # [HttpGet, Route("x")]: the template sits on the Route attribute
        if not ok:
            notes.append((offset, "route template is not a string literal"))
            continue
        if template is None:
            path = controller["template"] or ""
        elif template.startswith(("/", "~/")):
            path = template.lstrip("~")  # a rooted template replaces the class template
        else:
            path = (controller["template"] or "") + "/" + template
        path = path.replace("[controller]", controller["name"]).replace("[action]", name)
        if "[area]" in path and controller["area"] is None:
            notes.append((offset, "route uses [area] but the controller has no [Area] attribute with a string literal"))
            continue
        items.append((f"{verb} {join_route('', path.replace('[area]', controller['area'] or ''))}", offset))
    return items, notes


def aspnet_items(text):
    """Attribute-routed MVC / Web API controllers; the nearest preceding class owns an action."""
    items, notes, n, end, class_attrs, events = [], [], len(text), 0, {}, []
    for m in re.finditer(r"^[ \t]*\[", text, re.M):
        if m.start() < end:
            continue  # inside an attribute list that was already read
        attrs, i = [], m.end() - 1
        while text.startswith("[", i):
            close = match_brace(text, i, n, "[]")
            attrs += cs_attributes(text[i + 1:close - 1])
            i = SPACE.match(text, close).end()
        end = i
        header = re.compile(r"[^;{(=\[]*").match(text, i).group()
        declared = re.search(r"\bclass\s+\w+", header)
        if declared:
            class_attrs[i + declared.start()] = attrs
        elif text.startswith("(", i + len(header)):
            name = re.search(r"(\w+)\s*(?:<[^<>]*>)?\s*$", header)
            if name:
                events.append((m.start(), "method", name.group(1), attrs))
    events += [(m.start(), "class", m.group(1), class_attrs.get(m.start(), [])) for m in re.finditer(r"\bclass\s+(\w+)", text)]
    current = None
    for offset, kind, name, attrs in sorted(events, key=lambda e: e[0]) + [(n, "end", "", [])]:
        if kind == "method":
            if current and current["controller"]:
                found, found_notes = cs_action(current, offset, name, attrs)
                items += found
                notes += found_notes
            continue
        if current and current["controller"] and not current["routed"]:
            notes.append((current["offset"], "controller uses conventional routing (MapControllerRoute)"))
        if kind == "class":
            route = next((a for a in attrs if a[0] in ("Route", "RoutePrefix")), None)
            area = next((a for a in attrs if a[0] == "Area"), None)
            template, ok = cs_template(route[1]) if route else (None, True)
            current = {"controller": name.endswith("Controller") and ok, "name": name.removesuffix("Controller"),
                       "template": template, "area": cs_template(area[1])[0] if area else None,
                       "routed": route is not None, "offset": offset}
            if not ok:
                notes.append((offset, "route template is not a string literal"))
    return items, notes


def go_items(text):
    """gin / echo / chi style registrations; group prefixes are reported, not composed."""
    items = [(f"{'ANY' if m.group(1) in ('Any', 'Handle', 'HandleFunc') else m.group(1).upper()} {m.group(2)}", m.start())
             for m in GO_ROUTE.finditer(text)]
    notes = [(m.start(), f"routes registered on this group are listed without its prefix {m.group(1)}")
             for m in GO_GROUP.finditer(text) if m.group(1) not in ("", "/")]
    return items, notes


def drf_items(text):
    items, notes = [], []
    for m in DRF_REGISTER.finditer(text):
        args = text[m.end():match_brace(text, m.end() - 1, len(text), "()") - 1]
        keyword = re.search(r"\bprefix\s*=\s*", args)
        prefix = re.match(r"""[rRuU]?(['"])([^'"\\\n]*)\1\s*(?:,|$)""", args[keyword.end() if keyword else 0:].lstrip())
        if prefix is None:
            notes.append((m.start(), "router prefix is not a string literal"))
            continue
        base = ("/" + prefix.group(2).strip("/")).rstrip("/")
        items += [(f"ANY {base}/", m.start()), (f"ANY {base}/{{pk}}/", m.start())]
    return items, notes


def nitro_route(root, rel, cache):
    """`METHOD /path` for a Nuxt / Nitro server file under server/api or server/routes, else None."""
    rel = rel.replace(os.sep, "/")
    package = nearest_package(root, rel, cache)
    if not package or not package[1] & {"nuxt", "nitropack"}:
        return None
    folder = package[0]
    m = NITRO_FILE.fullmatch(rel[len(folder) + 1 if folder else 0:])
    if not m or m.group(2).endswith(".d"):
        return None
    parts = [re.sub(r"\[(\w+)\]", r":\1", re.sub(r"\[\.\.\.\w*\]", "*", seg)) for seg in m.group(2).split("/")]
    if parts[-1] == "index":
        parts.pop()  # server/api/foo/index.get.ts is /api/foo
    return f"{(m.group(3) or 'ANY').upper()} /" + "/".join((["api"] if m.group(1) == "api" else []) + parts)


def add_api_items(found, seen, diagnostics, rel, is_test, text, readers):
    """Record what the readers find in one comment-free file as route items and diagnostics."""
    line = lambda offset: text.count("\n", 0, offset) + 1
    for reader in readers:
        items, notes = reader(text)
        for what, offset in items:
            key = ("route", what, rel, line(offset))
            if key not in seen:
                seen.add(key)
                found.append({"kind": "route", "what": what, "where": f"{rel}:{key[3]}", "test": is_test})
        for offset, reason in notes:
            entry = {"path": f"{rel}:{line(offset)}", "reason": "could not determine: " + reason}
            if not is_test and entry not in diagnostics:
                diagnostics.append(entry)


def needs_adapter(path, rel, ext):
    """True for a file that can declare entry points but has no reader here; reads at most 64 KB of it."""
    if ext == ".proto" or os.path.basename(rel).lower() in ADAPTER_FILES:
        return True
    with open(path, encoding="utf-8", errors="replace") as handle:
        head = handle.read(65536)
    if ext == ".json":
        if '"openapi"' not in head and '"swagger"' not in head or os.path.getsize(path) > MAX_BYTES:
            return False
        try:  # only a top-level key counts
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return False
        return isinstance(data, dict) and bool({"openapi", "swagger"} & set(data))
    if re.search(r"(?:^|/)\.github/workflows/[^/]+$", rel.replace(os.sep, "/")):
        return "schedule:" in head
    return bool(OPENAPI_YAML.search(head))


def read_lines(path, rel, diagnostics):
    """The file's lines, or None (with a diagnostic) when it is too large or unreadable."""
    try:
        if os.path.getsize(path) > MAX_BYTES:
            diagnostics.append({"path": rel, "reason": "file exceeds scan size limit"})
            return None
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.readlines()
    except OSError:
        diagnostics.append({"path": rel, "reason": "unreadable file"})
        return None


def scan(root, diagnostics=None):
    diagnostics = diagnostics if diagnostics is not None else []
    found = []
    seen = set()
    client, package_cache = {}, {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".") or d in (".github",))
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root)
            ext = os.path.splitext(name)[1].lower()
            if ext not in CODE_EXT and name not in ("vercel.json", "crontab"):
                if ext in SDL_EXT:
                    lines = read_lines(path, rel, diagnostics)
                    if lines is not None:
                        add_api_items(found, seen, diagnostics, rel, is_test_path(rel), "".join(lines),
                                      [lambda t: (sdl_fields(t), [])])
                elif ext in (".yaml", ".yml", ".json", ".proto"):
                    try:
                        flagged = needs_adapter(path, rel, ext)
                    except OSError:
                        diagnostics.append({"path": rel, "reason": "unreadable file"})
                        continue
                    if flagged:
                        diagnostics.append({"path": rel, "reason": "no static adapter for this file; reconcile with runtime/docs"})
                continue
            is_test = is_test_path(rel)
            page = page_from_path(rel)
            if page and not is_test:
                found.append({"kind": "page", "what": page or "/", "where": f"{rel}:1", "test": False})
            api_path = api_from_path(rel)
            lines = read_lines(path, rel, diagnostics)
            if lines is None:
                continue
            text = "".join(lines)
            dsl = None  # reader of a server route DSL that owns this file's routes; the generic route patterns skip it
            if ext == ".rb" and "routes.draw" in text:
                dsl = rails_items
            elif ext in (".ex", ".exs") and ("Phoenix.Router" in text or ", :router" in text):
                dsl = phoenix_items
            if dsl:
                add_api_items(found, seen, diagnostics, rel, is_test, text, [dsl])
            elif ext == ".go":
                add_api_items(found, seen, diagnostics, rel, is_test, blank_comments(text), [go_items])
            elif ext == ".cs":
                add_api_items(found, seen, diagnostics, rel, is_test, blank_comments(text), [aspnet_items])
            elif ext == ".py":
                add_api_items(found, seen, diagnostics, rel, is_test, text, [drf_items])
            elif ext in (".ts", ".js", ".mjs"):
                what = nitro_route(root, rel, package_cache)
                default = re.search(r"^[ \t]*export\s+default\b", text, re.M)
                if what:
                    add_api_items(found, seen, diagnostics, rel, is_test, text,
                                  [lambda t: ([(what, default.start() if default else 0)], [])])
            if ext in JS_EXT:
                masked = blank_comments(text)
                add_api_items(found, seen, diagnostics, rel, is_test, masked, [graphql_items, trpc_items, action_items, ws_items])
                if ext in CLIENT_EXT and (ROUTER_IMPORT.search(masked) or NAVIGATION_IMPORT.search(masked)):
                    client[rel.replace(os.sep, "/")] = (is_test, masked) + client_routes(masked)
            if ext in FILE_ROUTE_EXT and not is_test:
                for kind, what, number in file_routes(root, rel, text, diagnostics, package_cache):
                    if (kind, what, rel) not in seen:
                        seen.add((kind, what, rel))
                        found.append({"kind": kind, "what": what, "where": f"{rel}:{number}", "test": False})
            mcp_file = ("tools/list" in text or "McpServer" in text or "modelcontextprotocol" in text
                        or "FastMCP" in text) and not is_test
            if name.endswith(".html") and not is_test:
                found.append({"kind": "page", "what": "/" + name, "where": f"{rel}:1", "test": False})
            for number, line in enumerate(lines, 1):
                if len(line) > 600:
                    diagnostics.append({"path": f"{rel}:{number}", "reason": "line exceeds scan length limit"})
                    continue
                if mcp_file:
                    tool = re.search(r"\bname:\s*['\"]([a-z][a-z0-9_]+)['\"]\s*,?\s*$", line)
                    if tool and ("mcp_tool", tool.group(1), rel) not in seen:
                        seen.add(("mcp_tool", tool.group(1), rel))
                        found.append({"kind": "mcp_tool", "what": tool.group(1), "where": f"{rel}:{number}", "test": False})
                for kind, pattern, label in PATTERNS:
                    if ext == ".sql" and kind not in ("data_write", "job") or dsl and kind == "route":
                        continue
                    for match in pattern.finditer(line):
                        try:
                            what = label(match).strip()
                        except (IndexError, AttributeError):
                            what = match.group(0)[:60]
                        if kind == "outbound" and re.search(r"\([`'\"]/", what):
                            continue  # relative URL: the product calling itself
                        if kind == "route" and what.endswith("<file route>"):
                            if api_path:
                                what = what.replace("<file route>", api_path)
                            elif what.startswith("ANY "):
                                continue  # a plain `fallback` export is a route only in a SvelteKit +server file
                        key = (kind, what, rel) if kind == "env" else (kind, what, rel, number)
                        if key in seen:
                            continue
                        seen.add(key)
                        found.append({"kind": kind, "what": what, "where": f"{rel}:{number}", "test": is_test})
            if api_path and "/pages/" in "/" + rel and not name.startswith("+server") and not is_test:
                found.append({"kind": "route", "what": "ANY " + api_path, "where": f"{rel}:1", "test": False})
            if name == "crontab":
                for number, line in enumerate(lines, 1):
                    if line.strip() and not line.lstrip().startswith("#") and (line.lstrip().startswith("@") or len(line.split()) >= 6):
                        found.append({"kind": "job", "what": line.strip(), "where": f"{rel}:{number}", "test": is_test})
            if ext == ".py":
                try:
                    tree = ast.parse(text)
                    for node in ast.walk(tree):
                        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            continue
                        for dec in node.decorator_list:
                            if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute) or dec.func.attr not in ("route", "get", "post", "put", "patch", "delete", "head", "options") or not dec.args:
                                continue
                            if not isinstance(dec.args[0], ast.Constant) or not isinstance(dec.args[0].value, str):
                                diagnostics.append({"path": f"{rel}:{dec.lineno}", "reason": "dynamic route needs runtime reconciliation"})
                                continue
                            methods = [dec.func.attr.upper()] if dec.func.attr != "route" else ["GET"]
                            for kw in dec.keywords:
                                if kw.arg == "methods":
                                    methods = ast.literal_eval(kw.value)
                            found[:] = [i for i in found if not (i["kind"] == "route" and i["where"].startswith(rel + ":") and dec.lineno <= int(i["where"].rsplit(":", 1)[1]) <= dec.end_lineno)]
                            for method in methods:
                                found.append({"kind": "route", "what": str(method).upper() + " " + dec.args[0].value, "where": f"{rel}:{dec.lineno}", "test": is_test})
                except (SyntaxError, ValueError, TypeError):
                    diagnostics.append({"path": rel, "reason": "Python AST or dynamic methods need runtime reconciliation"})
            if name == "vercel.json":
                try:
                    data = json.load(open(path, encoding="utf-8"))
                    for cron in data.get("crons", []):
                        found.append({"kind": "job", "what": f"cron {cron.get('schedule')} {cron.get('path')}",
                                      "where": f"{rel}:1", "test": False})
                except (ValueError, OSError):
                    pass
    add_client_routes(client, found, seen, diagnostics)
    return found


def file_part(where):
    """`src/a.ts` for `src/a.ts:12`: a line number moves on any edit above it."""
    head, _, tail = where.rpartition(":")
    return head if head and tail.isdigit() else where


def items_digest(items, diagnostics):
    """(SHA-256, count) of what an inventory review covers: the non-test items as
    (kind, what, file, source) and the scan limits as (file, reason), each sorted and unique.

    Line numbers are left out, so an edit that moves code but adds or removes no entry point
    keeps the digest; an added, removed or renamed item changes it.
    """
    entries = sorted({(i["kind"], i["what"], file_part(i["where"]), i.get("source", "static"))
                      for i in items if not i.get("test")})
    limits = sorted({(file_part(d["path"]), d["reason"]) for d in diagnostics})
    blob = json.dumps({"items": entries, "diagnostics": limits}, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest(), len(entries)


ORDER = ["page", "route", "cli", "mcp_tool", "job", "webhook", "outbound", "email", "data_write", "env"]
TITLES = {
    "page": "Pages and screens", "route": "HTTP / RPC endpoints", "cli": "CLI commands",
    "mcp_tool": "AI-agent tools (MCP)", "job": "Jobs, workers, schedules", "webhook": "Webhooks",
    "outbound": "Outbound calls (check for user-supplied URLs: SSRF, data egress)",
    "email": "Email, SMS, push, auth links", "data_write": "Destructive writes (check: who may, is it audited)",
    "env": "Environment variables read",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("project", nargs="?", default=".")
    parser.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    parser.add_argument("--out", help="write the result to this file")
    parser.add_argument("--include-tests", action="store_true", help="keep matches from test files")
    parser.add_argument("--runtime", help="local JSON route export (items list) or OpenAPI document; never fetched")
    args = parser.parse_args()
    root = os.path.abspath(args.project)
    if not os.path.isdir(root):
        sys.exit(f"Not a folder: {root}")
    diagnostics = []
    items = [i for i in scan(root, diagnostics) if args.include_tests or not i["test"]]
    if args.runtime:
        try:
            runtime = json.load(open(args.runtime, encoding="utf-8"))
            if "paths" in runtime:
                extra = [{"kind": "route", "what": method.upper() + " " + path, "where": "runtime:1", "test": False, "source": "runtime"}
                         for path, methods in runtime["paths"].items() for method in methods
                         if method.lower() in ("get", "post", "put", "patch", "delete", "head", "options")]
            else:
                extra = runtime["items"]
            if not isinstance(extra, list) or any(not isinstance(i, dict) or not all(isinstance(i.get(k), str) for k in ("kind", "what", "where")) for i in extra):
                raise ValueError("runtime items require kind, what and where strings")
            items.extend({**i, "source": "runtime", "test": False} for i in extra)
        except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
            parser.error(f"invalid runtime inventory: {exc}")
    # A stable order: two scans of the same tree give byte-identical output.
    items.sort(key=lambda i: (i["kind"], i["what"], i["where"], i.get("source", ""), bool(i.get("test"))))
    line_of = lambda path: int(path.rpartition(":")[2]) if file_part(path) != path else 0
    diagnostics = sorted({(d["path"], d["reason"]) for d in diagnostics},
                         key=lambda d: (file_part(d[0]), line_of(d[0]), d[1]))
    diagnostics = [{"path": path, "reason": reason} for path, reason in diagnostics]
    items_sha256, items_count = items_digest(items, diagnostics)
    if args.json:
        text = json.dumps({"version": 2, **identity(root), "items_sha256": items_sha256, "items_count": items_count,
                           "items": items, "diagnostics": diagnostics,
                           "limits": "Heuristic inventory; reconcile skipped files, mounted/dynamic routes and runtime schemas before readiness."}, indent=2)
    else:
        out = [f"# Code inventory: {os.path.basename(root)}", "",
               "Heuristic map from `ct-inventory.py`. Starting point only: verify each entry, "
               "and look for kinds of surface this script does not know.", ""]
        counts = {k: sum(1 for i in items if i["kind"] == k) for k in ORDER}
        out.append("| Kind | Count |")
        out.append("|---|---|")
        out += [f"| {TITLES[k]} | {counts[k]} |" for k in ORDER]
        for kind in ORDER:
            rows = [i for i in items if i["kind"] == kind]
            if not rows:
                continue
            out += ["", f"## {TITLES[kind]} ({len(rows)})", ""]
            if kind == "env":
                names = sorted({i["what"] for i in rows})
                out.append(", ".join(f"`{n}`" for n in names))
                continue
            for i in sorted(rows, key=lambda r: (r["what"], r["where"]))[:400]:
                out.append(f"- `{i['what']}`  {i['where']}")
            if len(rows) > 400:
                out.append(f"- ... {len(rows) - 400} more (use --json for all)")
        out += ["", f"## Scan limits requiring review ({len(diagnostics)})"]
        out += [f"- {d['path']}: {d['reason']}" for d in diagnostics[:50]]
        if len(diagnostics) > 50:
            out.append(f"- ... {len(diagnostics) - 50} more (use --json for all)")
        text = "\n".join(out) + "\n"
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text)
        print(f"Wrote {args.out}: {len(items)} items")
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
