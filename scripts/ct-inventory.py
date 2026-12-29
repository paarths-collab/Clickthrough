#!/usr/bin/env python3
"""Dissect a codebase into the things a user (or an attacker) can reach.

Usage:
    python3 ct-inventory.py [PROJECT_DIR] [--json] [--out FILE] [--runtime FILE] [--har FILE ...] [--host HOST ...]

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
                        resolvers, typeDefs, graphql or apollo. Not read as
                        resolvers: a map inside a `typePolicies` object, any
                        map in a file that imports a GraphQL client (@apollo/client,
                        urql, graphql-request, relay-runtime) and no server
                        package, and keys whose value is not a function, object
                        or name (`merge: true`, `keyFields: []`).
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
                        'use server', `export const x = wrapper(... async ...)`
                        (also a chain such as `client.schema(s).action(async ...)`),
                        and async functions whose first statement is 'use server'.
              Could not determine: re-exports and unnamed default exports (also
                        `export default wrapper(async ...)`) in a 'use server' file,
                        and an anonymous async function or arrow that starts with
                        'use server' (inline `action={async (fd) => { 'use server' ...`).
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
              member and collection. Any other block adds nothing. A statement that ends in a
              comma, an opening parenthesis or a backslash goes on with the next line. A
              `concern :c do ... end` block lists nothing itself; `resources :x, concerns: :c` (or
              `concerns: [:a, :b]`) lists the concern's routes under /x/:x_id, and a concern name
              not defined in the file is reported as could not determine. `path: 'p'` on resources
              gives /p as the URL segment (children still use :x_id).
              Not read: only: and except: (a resources line lists its index and member path whatever
              they narrow down), the routes of a mounted engine or app, and files pulled in by
              draw(:name). Reported as could not determine: paths that are not string literals,
              a path: option that is not a literal (the resource itself is not listed and its
              children get <unresolved prefix>), concerns used inside another concern.
    Phoenix   .ex / .exs files that contain `Phoenix.Router` or `, :router`: live (GET), get / post /
              put / patch / delete / head / options, resources (ANY /x and ANY /x/:id), forward,
              with scope "/prefix" and scope path: "/prefix" blocks; a statement that ends in a comma
              goes on with the next line. Routes nested inside a resources block are listed
              without the parent's path (reported as could not determine).
    ASP.NET   .cs controllers: [Route] / [RoutePrefix] on the class, [HttpGet("tpl")] and the other
              verbs or [Route] on actions, with [controller], [action] and [Area]-based [area]
              tokens; a template starting with / or ~/ replaces the class template. In a class with a
              route, a public method without a verb attribute (it returns IActionResult, ActionResult,
              IResult, or the class derives from Controller / ControllerBase; not [NonAction]) is ANY at
              the class template. A controller without a route of its own takes the [Route] of its base
              class when a class of that name in the scan has one; a base class that is not in the scan
              (or has a computed route) lists the actions as `METHOD <unresolved prefix>/...` and is
              reported as could not determine. A `class XController` with no route attribute and no such
              base is conventional routing and is reported as could not determine, as are templates that
              are not string literals. Nested types and the word class in a string do not end a controller.
              Comments are skipped the C# way: a "/*" inside a verbatim (@"C:\\x\\"), interpolated or raw
              (three or more quotes) string is not a comment, and a "/*" that is never closed hides only
              the rest of its line (reported as could not determine).
    Spring    .java / .kt / .kts files: @GetMapping / @PostMapping / @PutMapping / @PatchMapping /
              @DeleteMapping and @RequestMapping (ANY unless method = RequestMethod.X, or a list of
              them, says otherwise). The path is the first argument, value = or path =, a string or an
              array of strings ({"/a", "/b"} or ["/a", "/b"]); a mapping without one is at the class
              path. A @RequestMapping on a class prefixes the mappings in its body and is not a route
              itself. Commented-out annotations are skipped. A path or method that is not a string
              literal (a constant, a concatenation) is reported as could not determine; a class
              prefix that is not one lists the class's routes under <unresolved prefix>.
    Go        .go files: `.GET("/x"` (gin, echo) and `.Get("/x"` (chi) and the other verbs, `.Any`,
              `.Handle` and `.HandleFunc` (ANY; a Go 1.22 pattern such as "GET /a/{id}" gives its method;
              gin / httprouter `.Handle("GET", "/x", h)` or `.Handle(http.MethodGet, "/x", h)` gives GET /x),
              only on a receiver that is a router (see "Which calls are routes"), or on http for the
              default mux (`http.Handle`, `http.HandleFunc`). A group assigned
              from `X.Group("/p")` or `X.PathPrefix("/p").Subrouter()` adds its prefix, so
              `v1 := r.Group("/v1"); v1.GET("/items", h)` is GET /v1/items. Not composed: chi `.Route` and
              `.Mount` closures and groups handed to other functions (reported as could not determine);
              a name assigned two different prefixes in one file is listed under <unresolved prefix>. A
              path that is not one whole string literal (`"/a/" + id`, a variable, fmt.Sprintf) on a router
              is reported as could not determine, and so is a Group / Route / Mount prefix that is not one.
    DRF       `router.register(r'users', ViewSet)` in .py files, when `router` is assigned from
              DefaultRouter() or SimpleRouter() in the same file: ANY /users/ and ANY /users/{pk}/.
              The prefix of include(router.urls) is not composed (reported as could not determine
              when it is not empty); a prefix that is not a string
              literal is reported as could not determine. A register on a NestedSimpleRouter(parent,
              r'p', lookup='l') whose parent is such a router of the file gives /p/{l_pk}/x/; on any
              other router class, `ANY <unresolved prefix>/x/`; both reported as could not determine
              unless composed. A register on a name that looks like a router and is not created from a
              router class in the file is reported as could not determine and lists nothing.
    Nuxt      server/api and server/routes files (Nitro) when the nearest package.json lists nuxt or
              nitropack: the file path gives the route and a .get / .post / ... suffix the method.
              Not read: server/middleware, [[optional]] segments, and routes added by modules.
    SvelteKit `+server.ts` / `+server.js` under routes/: the folder path is the URL ((group) dropped,
              [x] -> :x, [[x]] -> :x?, [...rest] -> *rest) and each exported GET / POST / PUT /
              PATCH / DELETE / OPTIONS / HEAD is a method; `fallback` is ANY.

Which calls are routes (Python, JavaScript / TypeScript, Go): a call is a route only when its receiver is
demonstrably an app or router object, so `row.get("count")`, `cache.get("/x")` and `client.Get("/x")` are not.
    Python    `NAME = FastAPI() | APIRouter() | Flask() | Blueprint() | Quart() | Sanic()` in the same file, or
              a name imported from a project module that defines one (re-exports are followed). Decorators
              `@NAME.get | post | ... | route | api_route | websocket` and the calls `add_url_rule` and
              `add_api_route` give METHOD path (a websocket is WS). `include_router`, `register_blueprint` and
              `mount` in non-test files compose prefixes, an app mounted twice is listed under both paths,
              and a Flask `url_prefix` given at registration replaces the blueprint's own. A name imported
              from a module that is not in the project counts only for a path that starts with "/" in a
              file importing fastapi, flask, quart, sanic or starlette. Django `path(` / `re_path(` / `url(`
              give ANY /x in files importing django.urls. `path('p/', include('app.urls'))` (also
              include(module), include((patterns, name)) and an inline include([...])) is not a route
              itself: the included URLconf's routes are listed under p/, composed up to the URLconf
              nothing includes. An included URLconf that is not a module of the project, an include
              of something else and a route that is not a string literal are reported as could not
              determine.
    JS / TS   a name assigned from express(), express.Router(), Router(), fastify(), new Hono(), new Elysia(),
              polka() or restify.createServer(), a parameter typed Express / Application / Router /
              FastifyInstance / Hono, a parameter named fastify, or a parameter named app or router in a file
              that imports a server framework. `NAME.route('/x').get(...).post(...)` gives one item per verb.
              Calls chained on an app or router are read too (`new Elysia().get('/a').post('/b')`,
              `export default new Hono().get('/x')`, `app.get('/a', h).get('/b', h)`). Fastify's
              `NAME.route({ method: 'GET', url: '/x' })` gives GET /x (a list of methods gives one item
              each; a method or url that is not a literal is reported). Elysia
              `.group('/p', (app) => app.get('/x'))` (also with an options object before the callback,
              or a function callback) lists /p/x on the router the group is called on; a group
              prefix that is not a literal lists them under <unresolved prefix>, and a callback
              handed in by name is reported as could not determine.
              `P.use('/p', NAME)` and Hono `P.route('/p', NAME)` compose the prefix when NAME is a router of
              the same file; a router that is imported or required, and Fastify `register(X, { prefix })`,
              are reported as could not determine, as is a route path that is not a string literal and a
              route registered with a computed method (`app[r.method](r.path, ...)`, a route table walked
              in a loop).
An argparse subcommand is read from a Python file's syntax tree, so a call laid out over several lines
(`sub.add_parser(\n    "name", ...)`, as black and ruff format it) gives the item `name`, as does
`add_parser(name="x")`; a call in a comment or a string is not one. A subcommand added with a name that is
not a string literal (`sub.add_parser(name)` in a loop over a registry, an f-string, `"run-" + name`) is
reported as could not determine: the command names exist only at run time. A Python file that does not
parse is read line by line, where only a literal name on the `.add_parser(` line counts.
A route whose prefix cannot be followed (a router never included or mounted, a computed prefix, a mount of an
imported router) is listed as `METHOD <unresolved prefix>/path`, never with a guessed path, and the object is
reported as could not determine.

Scan limits: a file is reported as "no static adapter" only when it can declare
entry points that nothing here reads: OpenAPI / Swagger documents, serverless.yml,
.proto files, GitHub workflows with a schedule, and routes.yml, cron.yaml, app.yaml.
An OpenAPI / Swagger document is told by a top-level `openapi` or `swagger` key wherever it
is in the file (a UTF-8 BOM is ignored; a JSON file over the size limit is searched for the key
as text, so a nested occurrence counts too). A code file over the size limit, and a JSON or
YAML file over MAX_STREAM, is reported as "file exceeds scan size limit".
Comments are skipped before routes are read. JavaScript and TypeScript (and the <script> blocks of
.vue and .svelte files) are read by a lexer that tells a regular expression literal (/^\\/a\\/\\d+$/,
/\\/\\*/) from a division by the token before it, and steps over strings, template literals with
their nested `${...}` code, JSX elements and their text (`<code>/*</code>`, `<a>http://x</a>`),
TypeScript type assertions (`<RegExp>/x/` in a .ts file), generics and decorators; line numbers
stay as they are. What it cannot read for sure is read only to the end of its line and reported as
could not determine, so it never hides the rest of the file: a comment, string or template literal
that never ends, a JSX element that never ends (its "<" is then read as an operator), a "/" where a
regular expression must start that does not close on its line, a "/*" right after a backslash, and
a "/*" followed by another "/*" at the start of a later line before any "*/". Go, Java and Kotlin
comments are blanked with their strings stepped over, C# with its verbatim and raw strings.

--json output is in a stable order (two scans of the same tree are byte-identical)
and carries `items_sha256` and `items_count`: the digest and number of the non-test
items as (kind, what, file, source), with the scan limits as (file, reason), line
numbers left out. An entry point (page, route, cli, mcp_tool, job, webhook) or a scan
limit listed at several places of one file is counted at each of them. An item a
decorator declares is named after its name argument or the function under it.
Entry points seen in captured traffic are added next to the scan (docs/api-from-traffic.md): every HAR file under
.clickthrough/runs/, and any given with --har, gives one item per method and normalised path
(/orders/42 -> GET /orders/{param}) with `source: observed` and `where: observed traffic`; a HAR file that cannot
be read is a scan limit. With any traffic, --json has a `traffic` section with the differences both ways (seen at
runtime but not found by the scan, found by the scan but never exercised). They count in `items_sha256`, and
traffic captured later that shows an entry point the saved inventory does not list makes it out of date
(ct-check.py, ct-approve.py) as a product change does.
`ct-approve.py inventory` records them, so the review pins the digest
and the count of the entries the reviewer saw; `ct-approve.py list` compares them with
the current inventory. `ct-check.py` recomputes the digest over the saved inventory: an entry point
added, removed or renamed since the review makes the review stale, and READY is refused until the
regenerated inventory is reconciled and recorded again. The JSON also carries `scanner_sha256`, the
digest of the ct-inventory.py that wrote it: an inventory written by another version of the scanner
(which may miss routes this one finds) is out of date for `ct-check.py` and `ct-approve.py` until it is
regenerated, so a route a newer scan discovers makes a recorded review stale too.
"""
import argparse
import ast
from collections import Counter
from ct_core import identity
import hashlib
import json
import os
import posixpath
import re
import stat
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
# The JVM / .NET suffixes are case-sensitive: Edit.cs, Audit.java and
# Contest.kt are product code, FooTest.java and FooIT.java are tests.
TEST_FILE = re.compile(r"(?i:[._-](test|spec|fixtures?|mocks?|stories|story)\.[a-z]+$)|"
                       r"(?i:^test_[^/]+\.py$)|(?i:_test\.(go|py|rb|exs)$)|"
                       r"((Test|Tests|Spec|(?<=[a-z0-9])IT)\.(?i:java|kt|cs|scala)$)")
# In the route tree a name is a URL: pages/ab-test.tsx is the page /ab-test, only x.test.tsx is a test there.
SLUG_NAME = re.compile(r"[_-](test|spec|fixtures?|mocks?|stories|story)\.([jt]sx?|vue|svelte|astro|mdx)$", re.I)
TEST_DIR = re.compile(r"(^|/)(tests?|__tests__|spec|specs|e2e|fixtures?|__mocks__|mocks?|testdata|test-data)(/|$)", re.I)
ROUTE_DIR = re.compile(r"(^|/)(app|pages|routes|views|screens)/")


def is_test_path(rel):
    rel = rel.replace(os.sep, "/")
    name = rel.rsplit("/", 1)[-1]
    slug = SLUG_NAME.search(name) and ROUTE_DIR.search(rel) and not re.search(r"(^|/)__(tests|mocks)__/", rel)
    if TEST_FILE.search(name) and not slug:
        return True
    if TEST_DIR.search(rel):
        # Inside the app's route tree, a "tests" folder is a page, not test code.
        before = TEST_DIR.search(rel).start()
        return not ROUTE_DIR.search(rel[:before + 1])
    return False
MAX_BYTES = 1_500_000
MAX_STREAM = 200_000_000  # a data file (JSON, YAML) is read to the end, in pieces, up to this size

M = r"(get|post|put|patch|delete|options|head|all)"
# argparse subcommands. In a Python file that parses, python_subcommands reads them from the syntax tree; this
# line pattern is kept for a file that does not parse (and for other languages).
ADD_PARSER = re.compile(r"\.add_parser\s*\(\s*['\"]([^'\"]+)")

PATTERNS = [
    # ---- HTTP routes ----------------------------------------------------
    ("route", re.compile(r"\b(?:app|router|server|api|r|e|g|mux|fastify)\s*\.\s*" + M +
                         r"\s*\(\s*['\"`]([^'\"`]+)", re.I), lambda m: f"{m.group(1).upper()} {m.group(2)}"),
    ("route", re.compile(r"@(Get|Post|Put|Patch|Delete|Request)Mapping\s*\(\s*(?:value\s*=\s*|path\s*=\s*)?['\"]?([^'\")]*)"),
     lambda m: f"{m.group(1).upper().replace('REQUEST', 'ANY')} {m.group(2) or '/'}"),
    ("route", re.compile(r"@(Get|Post|Put|Patch|Delete|All)\s*\(\s*['\"]?([^'\")]*)"),
     lambda m: f"{m.group(1).upper()} {m.group(2) or '/'}"),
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
    ("cli", ADD_PARSER, lambda m: m.group(1)),
    ("cli", re.compile(r"@(?:\w+\.)?(?:command|group)\s*\(\s*(?:name\s*=\s*)?['\"]?([\w:-]*)"), lambda m: m.group(1) or "<command>"),
    ("cli", re.compile(r"@\w+\.(?:command|group)(?=\s*(?:#|$))"), lambda m: "<command>"),
    ("cli", re.compile(r"\.command\s*\(\s*['\"]([^'\"]+)"), lambda m: m.group(1)),
    ("cli", re.compile(r"#\[(?:command|clap)\s*\(([^)]*)\)"), lambda m: m.group(1)[:60]),
    ("cli", re.compile(r"&cobra\.Command\s*\{|\bUse:\s*\"([^\"]+)\""), lambda m: (m.group(1) or "<cobra command>")),
    # ---- MCP tools ------------------------------------------------------
    ("mcp_tool", re.compile(r"\.(?:tool|registerTool|addTool)\s*\(\s*['\"]([\w.-]+)"), lambda m: m.group(1)),
    ("mcp_tool", re.compile(r"@(\w+)\.tool\s*(?:\(|(?=\s*(?:#|$)))"), lambda m: "<decorated tool>"),
    ("mcp_tool", re.compile(r"\bname:\s*['\"]([a-z][a-z0-9_]+)['\"]\s*,\s*description:"), lambda m: m.group(1)),
    # ---- jobs -----------------------------------------------------------
    # No \b before the decorators: there is none between a space (or the line start) and "@".
    ("job", re.compile(r"(@Scheduled|@periodic_task|@shared_task|@celery\.task|@app\.task|"
                       r"\b(?:cron\.schedule|schedule\.every|BullMQ|new Worker\(|new Queue\(|setInterval\(|"
                       r"add_job\(|sidekiq_options|perform_later|tokio::spawn|cron\s*:))", re.I), lambda m: m.group(1)),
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

GENERIC_ROUTE = PATTERNS[0][1]  # any receiver named app / router / r / ...: kept for languages without a receiver reader
SPRING_ROUTE = PATTERNS[1][1]  # read by spring_items in Java and Kotlin files
JS_ROUTE_EXT = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
ENTRY_KINDS = {"page", "route", "cli", "mcp_tool", "job", "webhook"}
DECLARATION = re.compile(r"\b(?:def|fun|func|function|void)\s+([A-Za-z_$][\w$]*)\s*[(<]")


def python_declarations(text):
    """{decorator line: (the name the decorator gives or None, the name of the function or class under it)},
    or None when the file does not parse."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    out = {}
    for node in ast.walk(tree):
        for decorator in getattr(node, "decorator_list", []):
            call = decorator if isinstance(decorator, ast.Call) else None
            args = [k.value for k in call.keywords if k.arg == "name"] + call.args[:1] if call else []
            given = next((a.value for a in args if isinstance(a, ast.Constant) and isinstance(a.value, str)), None)
            out[decorator.lineno] = (given, node.name)
    return out


def declared_label(kind, what, lines, number, declarations):
    """`what` for an item a decorator declares: a placeholder says nothing about which function it is, so a
    renamed or swapped one would keep the reviewed digest."""
    given, name = (declarations or {}).get(number, (None, None))
    if declarations is None:  # not parsed Python: the first declaration at or just under the decorator
        found = (DECLARATION.search(line) for line in lines[number - 1:number + 9])
        name = next((m.group(1) for m in found if m), None)
        name = name if kind == "job" or what.startswith("<") else None
    if kind == "job":
        return f"{what} {given or name}" if given or name else what
    return given or name or what


def reader_owns(ext, kind, pattern):
    """True when a route reader (Python, JavaScript, Go, Spring), not this line pattern, finds the routes of a file of this type."""
    return kind == "route" and (ext == ".go" or ext in JS_ROUTE_EXT | {".py"} and pattern is GENERIC_ROUTE
                                or ext in SPRING_EXT and pattern is SPRING_ROUTE)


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


# Words after which a "/" starts a JavaScript regular expression instead of dividing.
REGEX_AFTER = {"return", "typeof", "case", "default", "do", "else", "in", "of", "new", "delete", "void",
               "instanceof", "throw", "yield", "await"}
# `break` and `continue` (with or without a label on their line) end a statement: after them a "/" starts a
# regular expression on the next line. Kept out of REGEX_AFTER so a label after them is no statement start.
JUMP_WORDS = {"break", "continue"}
# `type Name<T> =` in TypeScript: the "{" of the aliased type literal (`{ a: T }`) ends no value.
TYPE_ALIAS = re.compile(r"[ \t]+[A-Za-z_$][\w$]*\s*(?:<|=(?!=))")
# A ")" that closes the condition of one of these ends no value: `if (ok) /re/.test(s)` is a regular expression.
CONDITION_WORDS = {"if", "while", "for", "with"}
# After one of these a "{" opens a block, not an object literal, even where an expression could start.
BLOCK_AFTER = {None, ";", "{", "}", ")", "=>", "do", "else"}
JSX_NAME = re.compile(r"[A-Za-z_$][\w$.:-]*")
JSX_CLOSE = re.compile(r"</\s*([A-Za-z_$][\w$.:-]*)?\s*>")
# An operator read as one token, so the second "<" of `a << 1` is not taken for a JSX element.
JS_PUNCTUATOR = re.compile(r">>>=|\.\.\.|===|!==|\*\*=|<<=|>>=|>>>|&&=|\|\|=|\?\?=|=>|==|!=|<=|>=|&&|\|\||\?\?|"
                           r"\*\*|<<|>>|[-+*/%&|^]=|.", re.S)
TS_TYPE_PARAMS = re.compile(r"<\s*[A-Za-z_$][\w$]*\s*(?:,|extends\b)")
MAX_JS_RETRIES = 8  # one at a time, then all open ones together
# The "{" of a class, interface or enum body follows one of these words: `class A<T> extends B<T> {` is a block.
DECLARATION_WORDS = {"class", "interface", "enum"}
TYPE_WORD = re.compile(r"[A-Za-z_$][\w$]*|\d[\w.]*|'[^'\n]*'|\"[^\"\n]*\"")


def return_type_body(text, k):
    """Offset of the "{" that opens a function body after the return type annotation that starts at text[k]
    (`): void {`, `): Promise<T> {`, `): x is Foo {`, `): { a: number } {`, `): T extends U ? X : Y {`), or
    None when no type annotation and body follow. A ternary's `(a) : b` is never followed by a "{" that it
    could be taken for."""
    m = re.compile(r"[ \t]*:").match(text, k)
    if not m:
        return None
    j, n, depth, typed, questions = m.end(), min(len(text), m.end() + 1000), 0, False, 0
    while j < n:
        c = text[j]
        if c.isspace():
            j += 1
        elif c == "{" and not depth and typed:
            return j
        elif c == "?" and not depth:  # a conditional type: `T extends U ? X : Y`
            questions, typed, j = questions + 1, False, j + 1
        elif c == ":" and not depth and questions:
            questions, typed, j = questions - 1, False, j + 1
        elif c in "<([{":
            depth, typed, j = depth + 1, False, j + 1
        elif c in ">)]}" and not text.startswith("=>", j - 1):
            if not depth:
                return None
            depth, typed, j = depth - 1, depth == 1 or typed, j + 1
        elif TYPE_WORD.match(text, j):
            typed, j = True, TYPE_WORD.match(text, j).end()
        elif text.startswith("=>", j) or c in "|&.?" or depth and c in ",:;=":
            typed, j = False, j + 1 + text.startswith("=>", j)
        else:
            return None
    return None


# What ends a line in JavaScript: a "//" comment, a regular expression literal and a "/*" read only to the end of
# its line stop at any of these. Line numbers still count "\n" only (a file is read with "\r\n" and "\r" as one).
JS_LINE_END = re.compile("[\n\r\u2028\u2029]")


def js_line_end(text, k):
    """Offset of the first JavaScript line terminator at or after text[k], or len(text)."""
    m = JS_LINE_END.search(text, k)
    return m.start() if m else len(text)


def comment_opener_undecided(text, i, j):
    """Why the "/*" at text[i], whose first "*/" is at text[j], may not open a comment in JavaScript, or None.

    Backslash before it: it sits inside a regular expression literal that could not be delimited.
    Another "/*" at the start of a later line (only blanks before it) before the first "*/": the first "/*"
    is more likely stray than spanning those lines. One inside a doc comment line (` *   /* example */`)
    or in its text (`a glob such as /*`) is comment text and does not count."""
    if i and text[i - 1] == "\\":
        return 'whether this "/" starts a regular expression or a comment'
    eol = js_line_end(text, i)
    if eol == len(text) or j >= 0 and j < eol:
        return None
    k = text.find("/*", eol, j if j >= 0 else len(text))
    while k >= 0:
        if not text[text.rfind("\n", 0, k) + 1:k].strip():
            return f'whether this "/*" opens a comment: another "/*" opens on line {text.count(chr(10), 0, k) + 1} before it closes'
        k = text.find("/*", k + 2, j if j >= 0 else len(text))
    return None


def js_dialect(ext):
    """'ts' (TypeScript, where `<T>x` is a type assertion), 'tsx' or 'js' (JSX allowed) for a file extension."""
    return {".ts": "ts", ".mts": "ts", ".cts": "ts", ".tsx": "tsx"}.get(ext, "js")


def blank_js_comments(text, notes=None, dialect="js"):
    """JavaScript / TypeScript text with its comments replaced by spaces, read by a lexer: offsets and line
    numbers stay valid and commented-out routes vanish.

    A "/" starts a regular expression or divides by the token before it (a value, `)` and `]` divide; an
    operator, `(`, a keyword such as `return`, the `)` of an `if (...)` condition and a block's `}` start a
    regular expression), so the "/*" in /^\\/a\\/\\d+$/ or /\\/\\*/ opens no comment. A "{" opens a block,
    whose "}" is followed by a statement, after a statement, a `case x:`, `default:` or `outer:` label, a
    return type (`): Promise<T> {`) or a class, interface or enum heading; else, where an expression can
    start, it opens an object literal, whose "}" ends a value. Strings, template
    literals (a `${...}` in one is read as code, nested templates included), JSX elements and their text
    (`<code>/*</code>`, `<a>http://x</a>`) and TypeScript type assertions (`<RegExp>/x/` in a .ts file) are
    stepped over. Inside a regular expression literal the quotes and brackets are masked, and in JSX text
    the quotes, for the readers that count them.

    A line ends, as in JavaScript, at "\n", "\r", U+2028 or U+2029, so a "//" comment stops at any of them;
    a string literal may hold U+2028 and U+2029. Offsets are kept, so line numbers still count "\n" only.

    What cannot be read for sure is added to `notes` as (offset, reason) and read only to the end of its
    line, so it never hides the rest of the file: a comment, string or template literal that never ends, a
    "/" where a regular expression must start that does not close on its line, a "/*" right after a
    backslash and a "<" whose JSX element never ends."""
    out, n = list(text), len(text)
    log = []  # (offset, previous character) of every change, so a pass from a failed guess can be undone
    pending = []  # notes, undone with the pass that made them
    refused = set()  # offsets of a "`" or "<" that a failed pass showed opens nothing that ends
    stack = []  # [kind, offset, tag name, saved state]; kinds: {b {o {t ${ {j ( (c [ tpl tag kids
    state = {"i": 0, "regex": True, "member": False, "prev": None}

    def put(k, ch):
        if out[k] != ch and out[k] != "\n":
            log.append((k, out[k]))
            out[k] = ch

    def eol(k):  # a line ends at "\n", "\r", U+2028 or U+2029, as in JavaScript
        return js_line_end(text, k)

    def open_checkpoint(kind, start, name=None):
        stack.append([kind, start, name, (dict(state, i=start), len(log), len(pending), len(stack))])

    def on_new_line(k):  # only blanks, blanked comments and a line break between the token before and text[k]
        k -= 1
        while k >= 0 and out[k].isspace():
            if out[k] in "\n\r\u2028\u2029":
                return True
            k -= 1
        return False

    def value_ends(at):  # a string, regular expression, template literal or JSX element ended just before `at`
        state.update(i=at, regex=False, member=False, prev="v")

    retries, label = 0, False
    if text.startswith("#!"):
        state["i"] = eol(0)
    while True:
        i = state["i"]
        if i >= n:
            open_frames = [f for f in stack if f[0] in ("tpl", "tag", "kids")]
            if not open_frames:
                break
            # A template literal or JSX element never ends: undo the pass from where the innermost one opened
            # and read its "`" or "<" as something else. After a few such retries every open one is refused
            # at once, from the outermost, so a file full of them costs a few passes, not one per construct.
            retries += 1
            refuse = open_frames[-1:] if retries <= MAX_JS_RETRIES else open_frames
            saved, logged, noted, depth = refuse[0][3]
            for k, ch in reversed(log[logged:]):
                out[k] = ch
            del log[logged:], pending[noted:], stack[depth:]
            refused.update(f[1] for f in refuse)
            state.update(saved)
            continue
        top = stack[-1][0] if stack else None
        c = text[i]
        if top == "tpl":
            if c == "\\":
                state["i"] = i + 2
            elif c == "`":
                stack.pop()
                value_ends(i + 1)
            elif text.startswith("${", i):
                stack.append(["${", i, None, None])
                state.update(i=i + 2, regex=True, member=False, prev="(")
            else:
                state["i"] = i + 1
            continue
        if top == "kids":
            if c == "{":
                stack.append(["{j", i, None, None])
                state.update(i=i + 1, regex=True, member=False, prev="(")
            elif text.startswith("</", i):
                m = JSX_CLOSE.match(text, i)
                if not m or (m.group(1) or "") != stack[-1][2]:
                    state["i"] = n  # the closing tag of another element: this one never ends
                    continue
                stack.pop()
                if stack and stack[-1][0] == "kids":
                    state["i"] = m.end()
                else:
                    value_ends(m.end())
            elif c == "<" and i not in refused and (JSX_NAME.match(text, i + 1) or text.startswith("<>", i)):
                m = JSX_NAME.match(text, i + 1)
                open_checkpoint("tag", i, m.group() if m else "")
                state["i"] = m.end() if m else i + 1
            else:
                if c in "'\"`<":
                    put(i, "_")
                state["i"] = i + 1
            continue
        if top == "tag":
            if c.isspace() or c == "=":
                state["i"] = i + 1
            elif text.startswith("/>", i):
                stack.pop()
                if stack and stack[-1][0] == "kids":
                    state["i"] = i + 2
                else:
                    value_ends(i + 2)
            elif c == ">":
                stack[-1][0] = "kids"
                state["i"] = i + 1
            elif c == "{":
                stack.append(["{j", i, None, None])
                state.update(i=i + 1, regex=True, member=False, prev="(")
            elif c in "'\"":
                j = text.find(c, i + 1)
                state["i"] = n if j < 0 else j + 1
            elif text.startswith("//", i) or text.startswith("/*", i):
                j = eol(i) if text[i + 1] == "/" else text.find("*/", i + 2)
                j = n if j < 0 else j if text[i + 1] == "/" else j + 2
                for k in range(i, j):
                    put(k, " ")
                state["i"] = j
            elif JSX_NAME.match(text, i):
                state["i"] = JSX_NAME.match(text, i).end()
            else:
                state["i"] = n  # not an attribute: this "<" opened no JSX element
            continue
        # ---- code ----------------------------------------------------------------------------------------
        regex, member, prev = state["regex"], state["member"], state["prev"]
        if not c.isspace() and not text.startswith(("//", "/*"), i):
            # Set by the token just before this one: an identifier that starts a statement (`outer` of
            # `outer: {`, `default` of `default:`), so a ":" now ends a label and a "{" after it opens a block.
            label = state.pop("label", False)
        if c.isspace():
            state["i"] = i + 1
        elif text.startswith("//", i):
            for k in range(i, eol(i)):
                put(k, " ")
            state["i"] = eol(i)
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            why = comment_opener_undecided(text, i, j)
            if j < 0 and not why:
                why = 'where the comment that this "/*" opens ends: it is never closed'
            if why:
                pending.append((i, why + "; only the rest of this line is read as a comment"))
                j = eol(i)
            else:
                j += 2
            for k in range(i, j):
                put(k, " ")
            state["i"] = j
        elif c == "/" and regex:
            j, line_end, in_class, end = i + 1, eol(i), False, None
            while j < line_end:
                if text[j] == "\\":
                    j += 2
                    continue
                if in_class:
                    in_class = text[j] != "]"
                elif text[j] == "[":
                    in_class = True
                elif text[j] == "/":
                    end = j + 1
                    break
                j += 1
            if end is None:
                pending.append((i, 'whether this "/" starts a regular expression: it does not close on its line; '
                                   "it is read as a division"))
                state.update(i=i + 1, regex=True, member=False, prev="/")
            else:
                for k in range(i + 1, end - 1):
                    if out[k] in "'\"`(){}[]":
                        put(k, "_")
                value_ends(end)
        elif c in "'\"":
            j = i + 1
            while j < n and text[j] != c and text[j] not in "\n\r":  # U+2028 and U+2029 may sit in a string
                j += 2 if text[j] == "\\" else 1
            if j >= n or text[j] != c:
                pending.append((i, "where the string that this quote opens ends: it does not close on its line"))
            value_ends(min(j + 1, n))
        elif c == "`":
            if i in refused:
                pending.append((i, 'where the template literal that this "`" opens ends: it is never closed; '
                                   "only the rest of this line is read as a string"))
                value_ends(eol(i))
            else:
                open_checkpoint("tpl", i)
                state["i"] = i + 1
        elif c.isalnum() or c in "_$" or ord(c) > 127:
            j = i
            while j < n and (text[j].isalnum() or text[j] in "_$" or ord(text[j]) > 127):
                j += 1
            word = text[i:j]
            starts = not member and (not stack or stack[-1][0] == "{b") and (
                prev in (None, ";", "{", "}") or prev not in REGEX_AFTER and (prev == "v" or IDENT.fullmatch(prev))
                and on_new_line(i))
            if not member and word == "case":
                state["case"] = (len(stack), 0)  # its ":" (past any `a ? b : c`) ends the label
            if not member and word in DECLARATION_WORDS and re.match(r"\s*[A-Za-z_${]", text[j:j + 200]):
                state["decl"] = len(stack)  # the next "{" opened at this depth is the body
            if starts:
                state["alias"] = None  # a new statement: a type alias before it has ended
            if not member and word == "type" and dialect != "js" and TYPE_ALIAS.match(text, j) and (
                    prev in (None, ";", "{", "}", "export", "declare") or on_new_line(i)):
                state["alias"] = len(stack)  # every "{" opened at this depth is part of the aliased type
            jump = not member and (word in JUMP_WORDS or prev in JUMP_WORDS and not on_new_line(i))
            state.update(i=j, regex=not member and word in REGEX_AFTER or jump, member=False, label=starts,
                         prev="v" if member else "for" if word == "await" and prev == "for" else word)
        elif c == "<" and regex and i in refused:
            pending.append((i, 'whether this "<" starts a JSX element: it never ends; it is read as an operator'))
            state.update(i=i + 1, regex=True, member=False, prev="<")
        elif c == "<" and regex and (dialect == "ts" or dialect == "tsx" and TS_TYPE_PARAMS.match(text, i)):
            # A type assertion (<RegExp>x) or type parameters (<T,>(x: T) => x), which may span a few lines.
            depth, j, line_end = 0, i, min(n, i + 2000)
            while j < line_end:
                if text[j] == "<":
                    depth += 1
                elif text[j] == ">" and text[j - 1] != "=":
                    depth -= 1
                    if not depth:
                        break
                j += 1
            if depth:
                pending.append((i, 'whether this "<" starts a type assertion: it does not close; it is read as an operator'))
                j = i
            state.update(i=j + 1, regex=True, member=False, prev="<")
        elif c == "<" and regex and dialect != "ts" and (JSX_NAME.match(text, i + 1) or text.startswith("<>", i)):
            m = JSX_NAME.match(text, i + 1)
            open_checkpoint("tag", i, m.group() if m else "")
            state["i"] = m.end() if m else i + 1
        elif c in "{([":
            if c == "{":
                body = i == state.get("body") or state.get("decl") == len(stack)
                kind = "{o" if regex and prev not in BLOCK_AFTER and not body else "{b"
                if kind == "{o" and state.get("alias") == len(stack):
                    kind = "{t"  # a type literal: its "}" ends no value
                if state.get("decl") == len(stack):
                    state["decl"] = None
            else:
                kind = "(c" if c == "(" and prev in CONDITION_WORDS else c
            stack.append([kind, i, None, None])
            state.update(i=i + 1, regex=True, member=False, prev=c)
        elif c in "})]":
            opener, past = {"}": (("{b", "{o", "{t", "${", "{j"), ("(", "(c", "[")), ")": (("(", "(c"), ("[",)),
                            "]": (("[",), ())}[c]
            depth = len(stack)
            while depth and stack[depth - 1][0] in past:
                depth -= 1
            kind = stack[depth - 1][0] if depth and stack[depth - 1][0] in opener else None
            if kind:
                del stack[depth - 1:]
            if kind == "(":
                state["body"] = return_type_body(text, i + 1)  # `function f(): void {` opens a block
            # A block or an if (...) condition ends no value; `${` and `{j` hand back to the template or the JSX.
            state.update(i=i + 1, regex=kind in ("{b", "{t", "(c"), member=False, prev=")" if kind == "(c" else
                         "}" if kind in ("{b", "{t") else "v")
        elif c in "+-" and text.startswith(c * 2, i):
            state["i"] = i + 2  # ++ / --: after a value it ends one (i++ / 2), before one it starts one
        elif c == "!" and not regex and not text.startswith("!=", i):
            state["i"] = i + 1  # TypeScript's non-null assertion: total! / 2
        elif c == "." and not text.startswith("...", i) or text.startswith("?.", i) and not text[i + 2:i + 3].isdigit():
            state.update(i=i + (1 if c == "." else 2), regex=False, member=True, prev=".")
        else:
            j = JS_PUNCTUATOR.match(text, i).end()
            token, case = text[i:j], state.get("case")
            if token == ";" and state.get("alias") == len(stack):
                state["alias"] = None
            if case and case[0] == len(stack) and token in ("?", ":"):
                questions = case[1] + (1 if token == "?" else -1)
                state["case"] = (case[0], questions) if questions >= 0 else None
                label = label or questions < 0
            # The ":" that ends a `case x:`, `default:` or `outer:` label is followed by a statement.
            state.update(i=j, regex=True, member=False, prev=";" if token == ":" and label else token)
    if notes is not None:
        notes.extend(pending)
    return "".join(out)


SFC_SCRIPT = re.compile(r"(<script\b[^>]*>)(.*?)</script\s*>", re.S | re.I)
SFC_LANG = re.compile(r"""\blang\s*=\s*['"]?(\w+)""")


def blank_sfc_comments(text, notes=None):
    """A .vue or .svelte file with the comments of its <script> blocks blanked; the markup is left as it is,
    so an apostrophe or a "//" in a template reads as neither a string nor a comment."""
    out = list(text)
    for m in SFC_SCRIPT.finditer(text):
        lang = SFC_LANG.search(m.group(1))
        dialect = js_dialect("." + lang.group(1).lower()) if lang else "js"
        block_notes = []
        out[m.start(2):m.end(2)] = blank_js_comments(m.group(2), block_notes, dialect)
        if notes is not None:
            notes.extend((m.start(2) + offset, why) for offset, why in block_notes)
    return "".join(out)


def blank_comments(text, regex=False, notes=None, dialect="js"):
    """Comments replaced by spaces: line numbers stay valid and commented-out routes vanish.

    With regex=True the text is JavaScript or TypeScript and is read by blank_js_comments. Otherwise (Go, Java,
    Kotlin) strings are stepped over as skip_string reads them and a "/*" that is never closed is blanked only
    to the end of its line, never to the end of the file, and (offset, reason) is added to `notes`.
    """
    if regex:
        return blank_js_comments(text, notes, dialect)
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
            if j < 0:
                if notes is not None:
                    notes.append((i, 'where the comment that this "/*" opens ends: it is never closed; '
                                     "only the rest of this line is read as a comment"))
                j = text.find("\n", i)
                j = n if j < 0 else j
            else:
                j += 2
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
                manifest = os.path.join(root, folder, "package.json")
                if not regular_file(manifest):
                    raise OSError("not a regular file")
                with open(manifest, encoding="utf-8") as handle:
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
        if not m or regular_file(explicit) and "flatRoutes" not in open(explicit, encoding="utf-8", errors="replace").read():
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
        # `text` is the comment-free file, or (from a FileCache entry) a map of the offsets used here to line numbers
        where = lambda offset: f"{rel}:{text[offset] if isinstance(text, dict) else text.count(chr(10), 0, offset) + 1}"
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
RESOLVER_VALUE = re.compile(r"\s*:\s*(?:async\b|function\b|\(|\{|(?!(?:true|false|null|undefined)\b)[A-Za-z_$])")  # a function, object or name
GQL_IMPORT = r"""(?:\bfrom\s*|\brequire\s*\(\s*|\bimport\s*)['"](?:%s)(?:/[\w./-]*)?['"]"""
GQL_CLIENT = re.compile(GQL_IMPORT % r"@apollo/client|urql|@urql/[\w.-]+|graphql-request|relay-runtime")
GQL_SERVER = re.compile(GQL_IMPORT % r"@apollo/server|apollo-server[\w-]*|graphql-yoga|@graphql-tools/[\w.-]+|mercurius|"
                        r"graphql-http|express-graphql|type-graphql|@nestjs/graphql")
TYPE_POLICIES = re.compile(r"\btypePolicies\b\s*(?:(?::[^=\n{]*)?=|:)\s*\{")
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
                option = text.startswith(":", key.end()) and not RESOLVER_VALUE.match(text, key.end())  # `merge: true`, `keyFields: []`
                if not option:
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
    # A file that only imports a GraphQL client (Apollo Client's typePolicies, urql, relay) holds cache config, not resolvers.
    server = GQL_SERVER.search(text) or js_imports(text, "graphql") and re.search(r"\b(?:makeExecutableSchema|buildSchema)\b", text)
    policies = [(m.end(), match_brace(text, m.end() - 1, n)) for m in TYPE_POLICIES.finditer(text)]
    if re.search(r"resolvers|typedefs|graphql|apollo", text, re.I) and not (GQL_CLIENT.search(text) and not server):
        for m in re.finditer(r"\b(Query|Mutation|Subscription)\s*:\s*\{", text):
            if prev_significant(text, m.start()) in ("{", ",") and not any(a <= m.start() < b for a, b in policies):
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


CALL = re.compile(r"\s*[A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)*\s*(?:<[^()]*>)?\s*\(")
CHAINED_CALL = re.compile(r"\s*\.\s*[A-Za-z_$][\w$]*\s*(?:<[^()]*>)?\s*\(")


def wraps_async(text, i):
    """True when the expression at text[i] is a call, or a chain of calls (a.b(x).c(y)), with an async function among its arguments."""
    found, call = False, CALL.match(text, i)
    while call:
        i = match_brace(text, call.end() - 1, len(text), "()")
        found = found or bool(re.search(r"\basync\b", text[call.end():i]))
        call = CHAINED_CALL.match(text, i)
    return found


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
        for m in re.finditer(r"^[ \t]*export\s+(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*", text, re.M):
            if re.compile(r"async\b").match(text, m.end()) or wraps_async(text, m.end()):  # = async () => {} or = wrapper(schema, async () => {})
                add(m.group(1), m.start())
        for m in re.finditer(r"^[ \t]*export\s+default\s+async\b(?!\s*function\b)|^[ \t]*export\s*[{*]", text, re.M):
            notes.append((m.start(), unnamed))
        for m in re.finditer(r"^[ \t]*export\s+default\s+(?!async\b)", text, re.M):
            if wraps_async(text, m.end()):
                notes.append((m.start(), unnamed))
    named = set()  # where the `async` of each action named above starts
    for m in re.finditer(r"\basync\s+function\s*\*?\s*([A-Za-z_$][\w$]*)\s*(?:<[^()]*>)?\s*\(", text):
        if has_use_server_body(text, match_brace(text, m.end() - 1, n, "()")):
            add(m.group(1), m.start())
            named.add(m.start())
    for m in re.finditer(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(async)\s*(?:(\()|[A-Za-z_$][\w$]*(?=\s*=>))", text):
        if has_use_server_body(text, match_brace(text, m.end() - 1, n, "()") if m.group(3) else m.end()):
            add(m.group(1), m.start())
            named.add(m.start(2))
    for m in re.finditer(r"\basync\s*(?:function\s*\*?\s*(?=\()|(?=\()|[A-Za-z_$][\w$]*(?=\s*=>))", text):  # no name to list
        params = match_brace(text, m.end(), n, "()") if text.startswith("(", m.end()) else m.end()
        if m.start() not in named and has_use_server_body(text, params):
            notes.append((m.start(), "inline server action without a name"))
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


# ---- JavaScript / TypeScript servers: routes only on an app or router object -
JS_NAME = r"[A-Za-z_$][\w$]*"
JS_VERBS = r"get|post|put|patch|delete|options|head|all"
JS_SERVERS = ("express", "fastify", "koa", "koa-router", "@koa/router", "hono", "elysia", "polka", "restify")
JS_ASSIGN = r"(?<![\w$.])(" + JS_NAME + r")\s*(?::[^=;()]+?)?\s*=(?!=)\s*(?:await\s+)?"


def js_imports(text, *modules):
    """True when the file imports or requires one of the modules (or a path inside it)."""
    names = "|".join(re.escape(m) for m in modules)
    return bool(re.search(r"""(?:\bfrom\s*|\brequire\s*\(\s*|\bimport\s*)['"](?:""" + names + r""")(?:/[\w./-]*)?['"]""", text))


def js_imported_names(text):
    """Names the file brings in with import or require."""
    names = set()
    for m in re.finditer(r"""\bimport\s+([^'";]+?)\s+from\s*['"]|\b(?:const|let|var)\s+(\{[^}]*\}|""" + JS_NAME + r""")\s*=\s*require\s*\(""", text):
        names.update(set(re.findall(JS_NAME, m.group(1) or m.group(2))) - {"as", "type"})
    return names


def split_args(text):
    """The top-level comma-separated arguments of a call, given the text between its parentheses."""
    parts, depth, start, i = [], 0, 0, 0
    while i < len(text):
        if text[i] in "'\"`":
            i = skip_string(text, i)
            continue
        depth += 1 if text[i] in "([{" else -1 if text[i] in ")]}" else 0
        if text[i] == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    return [p.strip() for p in parts + [text[start:]] if p.strip()]


def join_prefix(*parts):
    """'/a/b' from path parts; '' when they are all empty."""
    return "".join("/" + p.strip("/") for p in parts if p.strip("/"))


def js_constructors(text):
    """Patterns of the calls that create an app or router object in this file."""
    constructors = [r"express\s*(?:\.\s*Router\s*)?\(", r"polka\s*\(", r"restify\s*\.\s*createServer\s*\(",
                    r"new\s+Hono\b[^(]*\(", r"new\s+Elysia\s*\("]
    if js_imports(text, "express", "koa-router", "@koa/router"):
        constructors.append(r"(?:new\s+)?Router\s*\(")
    if js_imports(text, "fastify"):
        constructors.append(r"[Ff]astify\s*\(")
    return constructors


def js_own_prefix(text, made, start, end):
    """The prefix an app object gives itself where it is made (`made` is the constructor text, text[start:end] its
    arguments): Hono `.basePath('/p')` right after it, Elysia `{ prefix: '/p' }`; '' when none."""
    own = (re.compile(r"""\s*\.\s*basePath\s*\(\s*(['"])([^'"]*)\1""").match(text, end) if "Hono" in made
           else re.search(r"""\bprefix\s*:\s*(['"])([^'"]*)\1""", text[start:end]) if "Elysia" in made else None)
    return own.group(2) if own else ""


def js_routers(text):
    """name -> own prefix, for each variable or parameter of the file that holds an app or router object."""
    routers = {}
    for m in re.finditer(JS_ASSIGN + "(?:" + "|".join(js_constructors(text)) + ")", text):
        end = match_brace(text, m.end() - 1, len(text), "()")
        routers.setdefault(m.group(1), js_own_prefix(text, m.group(0), m.end(), end))
    for m in re.finditer(r"(?<![\w$.])(" + JS_NAME + r")\??\s*:\s*(?:\w+\s*\.\s*)?(?:Express|Application|Router|FastifyInstance|Hono)\b", text):
        routers.setdefault(m.group(1), "")
    names = ["fastify"] + (["app", "router"] if js_imports(text, *JS_SERVERS) else [])  # parameters named by convention
    for m in re.finditer(r"[(,]\s*(" + "|".join(names) + r")\s*(?::[^,)=]+)?(?=[,)=])", text):
        routers.setdefault(m.group(1), "")
    return routers


CHAIN_STEP = re.compile(r"\s*\.\s*(" + JS_NAME + r")\s*(?:<[^()]*>)?\s*\(")
GROUP_CALLBACK = re.compile(r"(?:async\s+)?(?:\(\s*(" + JS_NAME + r")\s*(?::[^()]*)?\)\s*(?::[^=()]*)?=>|(" + JS_NAME + r")\s*=>|"
                            r"function\b\s*(?:" + JS_NAME + r")?\s*\(\s*(" + JS_NAME + r")\s*(?:[:,][^()]*)?\))")


def js_groups(text):
    """Elysia `.group('/p', (app) => app.get(...))` calls (sweep N12): {offset of the call's ".": group}, where a group
    holds its prefix (None when computed), the callback parameter (None when the callback is not one this reader
    follows) and the span of the callback, in which routes on that parameter sit under the prefix."""
    groups = {}
    if not js_imports(text, "elysia"):
        return groups
    n = len(text)
    for m in re.finditer(r"\.\s*group\s*\(", text):
        close = match_brace(text, m.end() - 1, n, "()")
        inner = text[m.end():close - 1]
        args = split_args(inner)
        if len(args) < 2:
            continue
        first = SPACE.match(inner).end()
        prefix = literal_string(inner, first)
        callback = GROUP_CALLBACK.match(args[-1])
        groups[m.start()] = {"prefix": prefix, "param": next((g for g in callback.groups() if g), None) if callback else None,
                             "start": m.end() + inner.rfind(args[-1]), "end": close, "root": None}
    return groups


def js_chains(text, routers, groups):
    """Routes and groups called on the result of another call: `new Elysia().get('/a').post('/b')`,
    `app.get('/a').get('/b')`, `export default new Hono().get('/x')`. Each chain starts at a router name or at a
    constructor; the first call on a router name is read by js_items. Returns (found, anonymous routers), where an
    app made without a name is entered as `<app@offset>` (a Router so made has an unresolved prefix). The root
    router of each group in the chains is set in `groups`."""
    n, found, anonymous = len(text), [], {}
    starts = []
    for m in re.finditer(r"(?<![\w$.])(?:" + "|".join(js_constructors(text)) + ")", text):
        end = match_brace(text, m.end() - 1, n, "()")
        named = re.search(JS_ASSIGN + r"$", text[max(0, m.start() - 200):m.start()])
        if named and named.group(1) in routers:
            starts.append((named.group(1), end, False))
        elif not named:  # a Router made without a name is mounted somewhere else: its prefix is unknown here
            name = f"<app@{m.start()}>"
            anonymous[name] = UNRESOLVED if "Router" in m.group(0) else js_own_prefix(text, m.group(0), m.end(), end)
            starts.append((name, end, False))
    if routers:
        names = "|".join(map(re.escape, routers))
        starts += [(m.group(1), m.end(), True) for m in re.finditer(r"(?<![\w$.])(" + names + r")(?=\s*\.)", text)]
    for root, i, named in starts:
        k = 0
        while True:
            step = CHAIN_STEP.match(text, i)
            if not step:
                break
            method, close = step.group(1), match_brace(text, step.end() - 1, n, "()")
            if method == "route":
                break  # NAME.route('/x').get(...) and Hono's route('/p', NAME): read by js_items
            dot = text.find(".", step.start())
            if method == "group" and dot in groups:
                groups[dot]["root"] = root
            elif re.fullmatch(JS_VERBS, method) and not (named and k == 0):
                start = SPACE.match(text, step.end()).end()
                path = literal_string(text, start)
                if path is None and text[start:start + 1] != ")":
                    found.append((root, method, None, step.start(1)))
                elif path is not None and path.startswith(("/", "*")):
                    found.append((root, method, path, step.start(1)))
            k, i = k + 1, close
    return found, anonymous


def route_options(body):
    """[(verb, url)] of a Fastify `route({ method, url })` object (body is the text between its braces), or None
    when the method or the url is not a string literal (or an array of them) or a url does not start with /."""
    props = {}
    for part in split_args(body):
        prop = re.match(r"""(?:(\w+)|(['"])(\w+)\2)\s*:\s*""", part)
        if prop:
            props[prop.group(1) or prop.group(3)] = part[prop.end():].strip()
    method, url = props.get("method"), props.get("url", props.get("path"))
    url = literal_string(url, 0) if url else None
    if method is None or url is None or not url.startswith("/"):
        return None
    listed = split_args(method[1:-1]) if method.startswith("[") and method.endswith("]") else [method]
    verbs = [literal_string(v, 0) for v in listed]
    if not verbs or any(v is None or not re.fullmatch(JS_VERBS, v.lower()) for v in verbs):
        return None
    return [(v.lower(), url) for v in verbs]


def js_items(text):
    """(items, notes) of the routes registered on app and router objects of one comment-free file."""
    routers, groups = js_routers(text), js_groups(text)
    params = {g["param"] for g in groups.values() if g["param"]} - set(routers)  # names that are routers only in a group
    routers.update(dict.fromkeys(params, ""))
    chained, anonymous = js_chains(text, routers, groups)
    if not routers and not anonymous:
        return [], []
    n, names, imported = len(text), "|".join(map(re.escape, routers)) or r"(?!)", js_imported_names(text)
    found, notes, edges = [], [], {}  # edges: router -> [(parent, prefix)]
    for name, verb, path, offset in chained:
        if path is None:
            notes.append((offset, "route path is computed"))
        else:
            found.append((name, verb, path, offset))
    routers.update(anonymous)
    notes += [(int(name[5:-1]), "router that is not mounted in this file; its routes are listed without their prefix")
              for name, prefix in anonymous.items() if prefix == UNRESOLVED and any(f[0] == name for f in found)]
    call = lambda m: split_args(text[m.end():match_brace(text, m.end() - 1, n, "()") - 1])
    for m in re.finditer(r"(?<![\w$.])(" + names + r")\s*\.\s*(?:(" + JS_VERBS + r")|route)\s*\(", text):
        start = SPACE.match(text, m.end()).end()
        path = literal_string(text, start)
        if m.group(2) is None and len(call(m)) != 1:
            continue  # Hono's P.route('/p', NAME) mounts a router: read below
        if m.group(2) is None and text[start:start + 1] == "{":  # Fastify's full declaration (sweep N68)
            declared = route_options(text[start + 1:match_brace(text, start, n) - 1])
            if declared is None:
                notes.append((m.start(), "route method or url is computed"))
            for verb, url in declared or []:
                found.append((m.group(1), verb, url, m.start()))
            continue
        if path is None and text[start:start + 1] != ")":
            notes.append((m.start(), "route path is computed"))
        elif path is not None and path.startswith(("/", "*")):
            if m.group(2):
                found.append((m.group(1), m.group(2), path, m.start()))
                continue
            i = match_brace(text, m.end() - 1, n, "()")  # NAME.route('/x').get(...).post(...)
            chain = re.compile(r"\s*\.\s*(" + JS_VERBS + r")\s*\(")
            while chain.match(text, i):
                verb = chain.match(text, i)
                found.append((m.group(1), verb.group(1), path, verb.start(1)))
                i = match_brace(text, verb.end() - 1, n, "()")
    for m in re.finditer(r"(?<![\w$.])(" + names + r")\s*\[[^\]\n]+\]\s*\(", text):
        notes.append((m.start(), "route method is computed"))   # app[r.method](r.path, ...): a table walked in a loop
    for m in re.finditer(r"(?<![\w$.])(" + names + r")\s*\.\s*(use|route)\s*\(", text):
        args = call(m)
        if not args or m.group(2) == "route" and len(args) < 2:
            continue
        first, mounted = args[0], args[-1]
        prefix = literal_string(first, 0) if first[:1] in "'\"`" else None if m.group(2) == "route" else ""
        if mounted not in routers and not (mounted.startswith("require(") or mounted in imported):
            continue
        if prefix is None:
            notes.append((m.start(), "routes of the router mounted here are listed without its prefix, which is computed"))
        elif mounted in routers:
            edges.setdefault(mounted, []).append((m.group(1), prefix))
        elif prefix.strip("/"):
            notes.append((m.start(), f"routes of the router mounted here are listed without the prefix {prefix}"))
    for m in re.finditer(r"(?<![\w$.])(" + names + r")\s*\.\s*register\s*\(", text):  # Fastify plugin with a prefix
        args = call(m)
        option = re.search(r"\bprefix\s*:\s*", args[1]) if len(args) > 1 else None
        if option:
            prefix = literal_string(args[1], option.end())
            notes.append((m.start(), "routes of the router mounted here are listed without " +
                          (f"the prefix {prefix}" if prefix is not None else "its prefix, which is computed")))

    # A Router object (not an app) only serves under the path something mounts it at. Not mounted in this
    # file, that path is unknown: its routes carry the marker rather than a guessed path.
    router_ctor = r"(?:express\s*\.\s*Router|(?:new\s+)?Router)\s*\(" if js_imports(text, "express", "koa-router", "@koa/router") \
        else r"express\s*\.\s*Router\s*\("
    subs = {m.group(1): m.start() for m in re.finditer(JS_ASSIGN + router_ctor, text)}
    subs.update({m.group(1): m.start() for m in re.finditer(r"(?<![\w$.])(" + JS_NAME + r")\??\s*:\s*(?:\w+\s*\.\s*)?Router\b", text)
                 if m.group(1) not in subs})
    for name, offset in subs.items():
        if name not in edges and any(f[0] == name for f in found):
            notes.append((offset, f"{name} is a router that is not mounted in this file; its routes are listed without their prefix"))

    def prefixes(name, seen=()):
        if name not in edges or name in seen:
            return [UNRESOLVED + routers[name] if name in subs and name not in edges else routers[name]]
        return list(dict.fromkeys(join_prefix(base, prefix, routers[name]) for parent, prefix in edges[name]
                                  for base in prefixes(parent, seen + (name,))))

    def grouped(name, path, offset):
        """(router, path) of a route, with the prefixes of the Elysia groups whose callback parameter it is called on
        composed, so `.group('/v1', (app) => app.get('/users'))` is /v1/users on the router the group is called on.
        None for a route on a name that is a router only inside a group's callback, outside any such callback."""
        parts, start = [], name
        while True:
            inside = [(g["end"] - g["start"], at, g) for at, g in groups.items()
                      if g["param"] == name and g["start"] <= offset < g["end"]]
            if not inside:
                break
            _, at, scope = min(inside)
            if scope["prefix"] is None or scope["root"] is None:
                notes.append((at, "group prefix is computed; its routes are listed without it" if scope["prefix"] is None
                              else "group is not called on an app or router this reader follows; its routes are listed "
                              "without their prefix"))
                return name, path_under(UNRESOLVED, path)
            parts.insert(0, scope["prefix"])
            name, offset = scope["root"], at
        if start in params and not parts:
            return None
        return name, route_under(join_prefix(*parts), path) if parts else path

    for at, g in groups.items():  # a callback handed in by name: its routes cannot be followed here
        if g["root"] is not None and g["param"] is None and (g["prefix"] is None or g["prefix"].strip("/")):
            notes.append((at, "routes of this group are listed without " +
                          (f"its prefix {g['prefix']}" if g["prefix"] is not None else "its prefix, which is computed")))
    found = [(router, verb, path, offset) for name, verb, path, offset in found
             for router, path in [grouped(name, path, offset) or (None, None)] if router is not None]
    items = [(f"{verb.upper()} {route_under(prefix, path)}", offset)
             for name, verb, path, offset in found for prefix in prefixes(name)]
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
GO_ROOTS = (r"gin\.(?:Default|New)|echo\.New|chi\.(?:NewRouter|NewMux)|mux\.NewRouter|http\.NewServeMux|"
            r"fiber\.New|httprouter\.New")
GO_TYPES = (r"gin\.(?:Engine|RouterGroup|IRouter|IRoutes)|echo\.(?:Echo|Group)|chi\.(?:Router|Mux)|mux\.Router|"
            r"http\.ServeMux|fiber\.(?:Router|App)|httprouter\.Router")
GO_ROUTE = re.compile(r"""\b(\w+)\s*\.\s*(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|Get|Post|Put|Patch|Delete|Head|"""
                      r"""Options|Any|HandleFunc|Handle)\s*\(\s*""")
GO_METHODS = r"GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|CONNECT|TRACE"
GO_HANDLE_METHOD = re.compile(r"""(?:"(""" + GO_METHODS + r""")"|http\.Method(Get|Post|Put|Patch|Delete|Head|Options|"""
                              r"""Connect|Trace))\s*,\s*""")  # the method argument of gin / httprouter Handle
GO_PATH = re.compile(r"""(?:"([^"\\\n]*)"|`([^`]*)`)\s*(?=[,)])""")  # a whole literal argument, not "/a/" + id
GO_ROUTER = re.compile(r"""\b(\w+)\s*:?=(?!=)\s*(?:(""" + GO_ROOTS + r""")\s*\(|(\w+)\s*\.\s*(?:Group\s*\(([^)]*)|"""
                       r"""PathPrefix\s*\(\s*"([^"]*)"\s*\)\s*\.\s*Subrouter\s*\())""")
GO_DECLARED = re.compile(r"\b(\w+)\s+\*?(" + GO_TYPES + r")\b")
GO_ROOT_TYPES = r"gin\.Engine|echo\.Echo|chi\.Mux|http\.ServeMux|fiber\.App|httprouter\.Router"
GO_GROUP_CALL = re.compile(r"\b(\w+)\s*\.\s*(?:Group|Route|Mount)\s*\(\s*")
GO_GROUP = re.compile(r"""\.\s*(?:Group|Route|Mount)\s*\(\s*"([^"]*)"\s*(?=[,)])""")
DRF_REGISTER = re.compile(r"^[ \t]*(\w+)\s*\.\s*register\s*\(", re.M)
DRF_ASSIGN = re.compile(r"^[ \t]*(\w+)\s*=\s*(?:\w+\s*\.\s*)*(\w+)\s*\(", re.M)  # NAME = module.Constructor(
DRF_LITERAL = re.compile(r"""[rRuU]?(['"])([^'"\\\n]*)\1\s*(?:,|$)""")
NITRO_FILE = re.compile(r"server/(api|routes)/(.+?)(?:\.(get|post|put|patch|delete|head|options))?\.(?:ts|js|mjs)")


UNRESOLVED = "<unresolved prefix>"  # stands in for a route prefix that cannot be followed statically
CONCERN = "<concern:"  # starts the path of a route declared inside a Rails `concern :x do` block


def path_under(prefix, path):
    return join_route(prefix, path.lstrip("/"))


def route_literal(args):
    """The quoted string at the start of args, or None when it is interpolated or not a string."""
    m = re.match(r"""(['"])([^'"\\]*)\1""", args)
    return None if not m or "#{" in m.group(2) else m.group(2)


def logical_lines(text):
    """(offset, statement) of a Ruby or Elixir file; a line that ends in a comma, ( or a backslash goes on with the next one."""
    out, joined, begin, offset = [], "", 0, 0
    for raw in text.splitlines(keepends=True):
        part = re.sub(r"(?:^|\s)#(?!\{).*$", "", raw.strip())
        if part:
            begin = begin if joined else offset
            joined = (joined + " " + part.removesuffix("\\")).strip()
            if not part.endswith((",", "(", "\\")):
                out.append((begin, joined))
                joined = ""
        offset += len(raw)
    return out + ([(begin, joined)] if joined else [])


def dsl_routes(text, statement, keyword_blocks=None):
    """(items, notes) of a Rails or Phoenix route file; `statement` reads one statement given the current prefix.

    A statement that ends in `do` opens a block and a line that is just `end` closes one, so a prefix
    holds for the statements inside its block. Ruby also opens blocks with keywords (if, def, ...).
    """
    items, notes, stack = [], [], []
    for offset, line in logical_lines(text):
        if line == "end":
            if stack:
                stack.pop()
        else:
            prefix = stack[-1]["path"] if stack else ""
            whats, reasons, frame = statement(line, prefix, stack)
            items += [(what, offset) for what in whats]
            notes += [(offset, reason) for reason in reasons]
            if BLOCK_OPEN.search(line) or keyword_blocks and keyword_blocks.match(line):
                stack.append(frame)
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
        options = rest[names.end():] if names else ""
        symbols = re.findall(r":(\w+)", names.group()) if names else []
        path_option = re.search(r"""(?::path\s*=>|\bpath:)\s*(?:(['"])([^'"#]*)\1)?""", options)
        concerns = re.search(r"""(?::concerns\s*=>|\bconcerns:)\s*(?::(\w+)|%i\[([^\]]*)\]|\[([^\]]*)\])?""", options)
        if not names:
            reasons.append("resource name is not a symbol literal")
        if path_option and (not path_option.group(1) or len(symbols) > 1):
            reasons.append("resource path option is not a string literal, or is given for several resources")
            symbols, frame = [], {"path": UNRESOLVED}
        if concerns and not any(concerns.groups()):
            reasons.append("concerns option is not a list of symbols")
        for name in symbols:
            base = path_under(prefix, path_option.group(2) if path_option else name)
            whats += ["ANY " + base] + (["ANY " + path_under(base, ":id")] if word == "resources" else [])
            param = ":" + name[:-1] + "_id" if name.endswith("s") else ":id"
            frame = {"path": path_under(base, param), "res": base} if word == "resources" else {"path": base}
            for used in re.findall(r"\w+", next((g for g in concerns.groups() if g), "")) if concerns else []:
                whats.append(f"CONCERN {used} {frame['path']}")  # expanded by rails_items
        if len(symbols) > 1 and BLOCK_OPEN.search(line):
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
    elif word == "concern" and BLOCK_OPEN.search(line):  # routes inside are recorded under a marker, listed where the concern is used
        name = re.match(r":(\w+)", rest)
        frame = {"path": f"{CONCERN}{name.group(1)}>"} if name else {"path": UNRESOLVED}
        if not name:
            reasons.append("concern name is not a symbol literal")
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
        keyword = re.search(r'''\bpath:\s*"([^"]*)"''', rest)  # scope path: "/v2", alias: AppWeb.V2 do
        path = path or (keyword.group(1) if keyword else None)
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
    """Rails routes; a `concern :x do` block lists nothing itself, its routes appear under each resources line that uses it."""
    items, notes = dsl_routes(text, rails_statement, RUBY_BLOCK_KEYWORD)
    concerns = {}  # name -> [(method, path under the concern)]
    for what, _ in items:
        method, _, path = what.partition(" ")
        if path.startswith(CONCERN):
            name, _, rest = path[len(CONCERN):].partition(">")
            concerns.setdefault(name, []).append((method, rest or "/"))
    out = []
    for what, offset in items:
        method, _, path = what.partition(" ")
        if path.startswith(CONCERN):
            continue
        if method != "CONCERN":
            out.append((what, offset))
            continue
        name, _, parent = path.partition(" ")
        if parent.startswith(CONCERN):
            notes.append((offset, f"concern {name} is used inside another concern; its routes are not listed"))
        elif name not in concerns and f"concern :{name}" not in text:
            notes.append((offset, f"concern {name} is not defined in this file"))
        out += [(f"{m} {path_under(parent, rest)}", offset) for m, rest in concerns.get(name, [])]
    return out, notes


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


def cs_action(controller, offset, name, attrs, plain=False):
    """(items, notes) of one controller action from its attributes.

    plain: the method has no verb or [Route] attribute; in a controller with a class route it answers every method.
    """
    items, notes = [], []
    verbs = [(CS_VERBS[a], args) for a, args in attrs if a in CS_VERBS]
    route = next((args for a, args in attrs if a == "Route"), None)
    controller["routed"] = controller["routed"] or bool(verbs) or route is not None
    for verb, args in verbs or ([("ANY", route)] if route is not None else [("ANY", "")] if plain else []):
        template, ok = cs_template(args)
        if template is None and ok and route is not None:
            template, ok = cs_template(route)  # [HttpGet, Route("x")]: the template sits on the Route attribute
        if not ok:
            notes.append((offset, "route template is not a string literal"))
            continue
        rooted = template is not None and template.startswith(("/", "~/"))
        if rooted:
            path = template.lstrip("~")  # a rooted template replaces the class template
        elif controller["unresolved"]:
            path = path_under(UNRESOLVED, template or "")  # the class template may come from a base class
        else:
            path = (controller["template"] or "") + ("/" + template if template is not None else "")
        path = path.replace("[controller]", controller["name"].removesuffix("Controller")).replace("[action]", name)
        if "[area]" in path and controller["area"] is None:
            notes.append((offset, "route uses [area] but the controller has no [Area] attribute with a string literal"))
            continue
        path = path.replace("[area]", controller["area"] or "")
        items.append((f"{verb} {path if controller['unresolved'] and not rooted else join_route('', path)}", offset))
    return items, notes


CS_CLASS = re.compile(r"\bclass\s+(?!where\b)(\w+)")
CS_METHOD = re.compile(r"([^(=]*?)(\w+)\s*(?:<[^<>()]*>)?\s*\(")
CS_CHAR = re.compile(r"'(?:\\(?:u[0-9a-fA-F]{4}|x[0-9a-fA-F]{1,4}|.)|[^'\\\n])'")


def cs_literal_end(text, i):
    """Index just past the C# string or character literal that starts at text[i], or None when none starts there.

    Raw strings (three or more quotes) end at a run of as many quotes, verbatim strings (@"..." and $@"...") at a
    quote that is not doubled (a backslash is plain text in them), regular strings at an unescaped quote or the
    line end."""
    n = len(text)
    if text[i] == '"':
        raw = re.compile(r'"{3,}').match(text, i)
        if raw:  # a raw string ends at a run of as many quotes
            j = text.find(raw.group(), raw.end())
            return n if j < 0 else j + len(raw.group())
        if "@" in text[max(0, i - 2):i]:  # verbatim: a doubled quote is a quote
            j = i + 1
            while j < n and not (text[j] == '"' and text[j + 1:j + 2] != '"'):
                j += 2 if text[j] == '"' else 1
            return min(j + 1, n)
        j = i + 1
        while j < n and text[j] not in '"\n':
            j += 2 if text[j] == "\\" else 1
        return j + 1 if text[j:j + 1] == '"' else min(j, n)
    if text[i] == "'" and CS_CHAR.match(text, i):
        return CS_CHAR.match(text, i).end()
    return None


def blank_cs_strings(text):
    """C# text with string and character literals replaced by spaces: offsets and line numbers stay valid."""
    out, i, n = list(text), 0, len(text)
    while i < n:
        j = cs_literal_end(text, i)
        if j is None:
            i += 1
            continue
        for k in range(i, j):
            if out[k] != "\n":
                out[k] = " "
        i = j
    return "".join(out)


def blank_cs_comments(text, notes=None):
    """C# text with comments replaced by spaces, strings stepped over as C# reads them (sweep N11).

    blank_comments reads strings the JavaScript way, so a "/*" inside a verbatim string that ends in a backslash
    (@"C:\\data\\") or inside a raw string would open a comment there and hide the actions after it. A "/*" that
    is never closed is blanked to the end of its line only and reported in `notes`."""
    out, i, n = list(text), 0, len(text)
    while i < n:
        end = cs_literal_end(text, i) if text[i] in "'\"" else None
        if end is not None:
            i = end
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                if notes is not None:
                    notes.append((i, 'where the comment that this "/*" opens ends: it is never closed; '
                                     "only the rest of this line is read as a comment"))
                j = text.find("\n", i)
                j = n if j < 0 else j
            else:
                j += 2
        else:
            i += 1
            continue
        for k in range(i, j):
            if out[k] != "\n":
                out[k] = " "
        i = j
    return "".join(out)


def cs_attribute_lists(text, i, limit):
    """(attributes, index after the lists) of the C# attribute lists that start at text[i]."""
    attrs = []
    while text.startswith("[", i):
        close = match_brace(text, i, limit, "[]")
        attrs += cs_attributes(text[i + 1:close - 1])
        i = SPACE.match(text, close).end()
    return attrs, i


def cs_base(rest):
    """The base class a class declaration lists (rest is the text after the class name), or None.

    The first name of the list is the base class unless it looks like an interface (IName).
    """
    while re.search(r"<[^<>]*>", rest):
        rest = re.sub(r"<[^<>]*>", "", rest)  # generic arguments
    listed = re.match(r"\s*:([^{]*)", rest)
    names = [n.strip().rsplit(".", 1)[-1] for n in re.split(r"\bwhere\b", listed.group(1))[0].split(",")] if listed else []
    return next((n for n in names if n and not re.fullmatch(r"I[A-Z]\w*", n)), None)


def cs_parse(text):
    """The classes of one comment-free C# file, each with its attributes, base class and the methods declared in it.

    Braces are followed on a copy of the text with string and character literals blanked, so a nested type
    ends at its own closing brace and the word "class" inside a string is not a class. A method is a
    member header (attributes, modifiers, return type, name and parameters) directly inside a class body.
    """
    text = re.sub(r"^[ \t]*#[^\n]*", lambda m: " " * len(m.group()), text, flags=re.M)  # #region, #if
    code, n = blank_cs_strings(text), len(text)
    classes, stack, start, skip, parens = [], [], 0, None, 0  # skip: stack depth of an expression body that ends at its ;
    for m in re.finditer(r"=>|[()\[\]{};]", code):
        token, i = m.group(), m.start()
        if token in ("(", "["):
            parens += 1
        elif token in (")", "]"):
            parens = max(0, parens - 1)
        elif parens:
            continue
        elif token == "}":
            stack = stack[:-1]
            start = i + 1 if skip is None else start
        elif token == ";":
            skip = None if skip == len(stack) else skip
            start = i + 1 if skip is None else start
        else:  # "{" opens a body, "=>" starts an expression body
            top = stack[-1] if stack else None
            plain = skip is None and (top is None or top["kind"] != "code")  # not inside a method body
            attrs, at = cs_attribute_lists(text, SPACE.match(text, start).end(), n) if plain else ([], start)
            header = code[at:i] if plain else ""
            declared = CS_CLASS.search(header) if token == "{" else None
            if declared:
                route = next((a for a in attrs if a[0] in ("Route", "RoutePrefix")), None)
                area = next((a for a in attrs if a[0] == "Area"), None)
                template, ok = cs_template(route[1]) if route else (None, True)
                frame = {"kind": "class", "name": declared.group(1), "base": cs_base(header[declared.end():]),
                         "route": route is not None, "routed": route is not None, "template": template, "ok": ok,
                         "area": cs_template(area[1])[0] if area else None, "offset": at + declared.start(), "methods": []}
                classes.append(frame)
            else:
                frame = {"kind": "ns" if re.search(r"\bnamespace\b", header) else "code"}
                method = CS_METHOD.match(header) if plain and top and top["kind"] == "class" else None
                if method and method.group(2) != top["name"] and "delegate" not in method.group(1).split():
                    top["methods"].append((SPACE.match(text, start).end(), method.group(2), attrs, method.group(1)))
            if token == "{":
                stack.append(frame)
                start = i + 1 if skip is None else start
            elif plain and top and top["kind"] == "class":
                skip = len(stack)
    return classes


def cs_inherit(controller, bases):
    """Fill in what a controller takes from its base classes.

    The class route when it has none of its own, whether it derives from Controller / ControllerBase, and the
    name of the base class that cannot be followed ("unresolved": not in this scan, or its route is computed).
    """
    controller.update(derives=False, unresolved=None)
    name, seen = controller["base"], set()
    while name and name not in seen:
        seen.add(name)
        if name in ("Controller", "ControllerBase"):
            controller["derives"] = True
            return
        base = bases.get(name)
        if base is None:
            controller["unresolved"] = None if controller["routed"] else name
            return
        if base["route"] and not controller["routed"]:
            if not base["ok"]:
                controller["unresolved"] = name
                return
            controller["template"], controller["routed"] = base["template"], True
        name = base["base"]


def cs_is_action(controller, prefix, attrs):
    """True for a public method a class route makes an action: it returns an action result, or the class is a controller."""
    words = set(re.findall(r"\w+", prefix))
    return ("public" in words and not words & {"static", "abstract"} and "NonAction" not in {a for a, _ in attrs}
            and (controller["derives"] or bool(words & {"IActionResult", "ActionResult", "IResult"})))


def aspnet_items(classes, bases):
    """(items, notes) of the attribute-routed MVC / Web API controllers among the classes of one file (see cs_parse).

    bases maps a class name to its class (cs_parse) for the whole scan: a controller without a route of its
    own takes the [Route] of its base class.
    """
    items, notes = [], []
    for c in classes:
        if c["route"] and not c["ok"]:
            notes.append((c["offset"], "route template is not a string literal"))
        if not (c["name"].endswith("Controller") and c["ok"]):
            continue
        cs_inherit(c, bases)
        if c["unresolved"]:
            notes.append((c["offset"], f"route template may come from base class {c['unresolved']}"))
        class_route = c["routed"]  # an action with a verb attribute does not make the class attribute-routed for the others
        for offset, name, attrs, prefix in c["methods"]:
            plain = not {a for a, _ in attrs} & (set(CS_VERBS) | {"Route"})
            if not plain or class_route and name != "Dispose" and cs_is_action(c, prefix, attrs):
                found, found_notes = cs_action(c, offset, name, attrs, plain)
                items += found
                notes += found_notes
        if not c["routed"] and not c["unresolved"]:
            notes.append((c["offset"], "controller uses conventional routing (MapControllerRoute)"))
    return items, notes


def route_under(prefix, path):
    return path if not prefix else path_under(prefix, path)


SPRING_EXT = {".java", ".kt", ".kts"}
SPRING_MAPPING = re.compile(r"@(?:org\.springframework\.web\.bind\.annotation\.)?(Get|Post|Put|Patch|Delete|Request)Mapping\b")
SPRING_METHOD = re.compile(r"(?:(?:org\.springframework\.web\.bind\.annotation\.)?RequestMethod\s*\.\s*)?"
                           r"(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|TRACE)")
JVM_MODIFIERS = {"public", "protected", "private", "internal", "abstract", "final", "open", "static", "data", "sealed"}


def spring_values(value):
    """The string values of an annotation argument: "x", {"a", "b"} (Java), ["a", "b"] or arrayOf("a") (Kotlin).
    None when one of them is not a string literal."""
    value = value.strip()
    listed = re.fullmatch(r"(?:\{(.*)\}|\[(.*)\]|arrayOf\s*\((.*)\))", value, re.S)
    if listed:
        return [literal_string(v, 0) for v in split_args(next(g for g in listed.groups() if g is not None))]
    return [literal_string(value, 0)]


def spring_mapping(args):
    """(paths, methods) of a Spring mapping annotation, given the text between its parentheses (None when it has
    none). paths is [""] when the annotation names no path; methods is None for @RequestMapping without method =.
    Either is None in a list when that element is not a literal (a constant, a concatenation)."""
    paths, methods = None, None
    for i, arg in enumerate(split_args(args or "")):
        named = re.match(r"(\w+)\s*=(?!=)\s*", arg)
        key, value = (named.group(1), arg[named.end():]) if named else ("value" if i == 0 else None, arg)
        if key in ("value", "path"):
            paths = spring_values(value)
        elif key == "method":
            listed = re.fullmatch(r"\s*(?:\{(.*)\}|\[(.*)\]|arrayOf\s*\((.*)\))\s*", value, re.S)
            parts = split_args(next(g for g in listed.groups() if g is not None)) if listed else [value]
            methods = [m.group(1) if m else None for m in (SPRING_METHOD.fullmatch(p.strip()) for p in parts)]
    return paths or [""], methods


def spring_declares_type(text, i):
    """True when the annotation that ends at text[i] sits on a class, interface or object (not a method)."""
    n = len(text)
    while i < n:
        i = SPACE.match(text, i).end()
        if text.startswith("@", i):
            m = re.compile(r"@[\w.]+\s*").match(text, i)
            i = match_brace(text, m.end(), n, "()") if text.startswith("(", m.end()) else m.end()
            continue
        word = IDENT.match(text, i)
        if not word or word.group() not in JVM_MODIFIERS:
            return bool(word) and word.group() in ("class", "interface", "object", "enum")
        i = word.end()
    return False


def spring_items(text):
    """Routes of the Spring MVC / WebFlux controllers of one comment-free Java or Kotlin file (sweep N66).

    The class-level @RequestMapping is the prefix of the mappings declared in that class's body; a mapping
    without a path is at the prefix itself. A path or method that is not a literal is reported, never guessed."""
    n, items, notes, classes = len(text), [], [], []  # classes: (body start, body end, prefixes)
    mappings = []
    for m in SPRING_MAPPING.finditer(text):
        after = SPACE.match(text, m.end()).end()
        close = match_brace(text, after, n, "()") if text.startswith("(", after) else None
        paths, methods = spring_mapping(text[after + 1:close - 1] if close else None)
        end = close or m.end()
        if spring_declares_type(text, end):
            j = end
            while j < n and text[j] not in "{;":
                j = match_brace(text, j, n, "()") if text[j] == "(" else j + 1
            if text.startswith("{", j):
                if None in paths:
                    notes.append((m.start(), "class mapping path is computed; the routes of this class are listed "
                                  "without their prefix"))
                classes.append((j, match_brace(text, j, n), [UNRESOLVED if p is None else p for p in paths]))
            continue
        mappings.append((m, paths, methods))
    for m, paths, methods in mappings:
        verb = m.group(1).upper()
        if verb != "REQUEST":
            methods = [verb]
        if methods is not None and None in methods:
            notes.append((m.start(), "mapping method is computed"))
            continue
        if None in paths:
            notes.append((m.start(), "mapping path is computed"))
            paths = [p for p in paths if p is not None]
        owner = min(((end - start, prefixes) for start, end, prefixes in classes if start < m.start() < end),
                    default=(0, [""]))[1]
        for method in methods or ["ANY"]:
            for prefix in owner:
                for path in paths:
                    items.append((f"{method} {path_under(prefix, path)}", m.start()))
    return items, notes


def go_items(text):
    """Routes registered on a gin / echo / chi / gorilla / fiber / net/http router, group prefixes composed."""
    prefixes, first, notes, composed = {}, {}, [], set()  # router name -> its prefixes; where it was first assigned
    assigned = {m.group(1) for m in GO_ROUTER.finditer(text)}
    for m in GO_DECLARED.finditer(text):
        # A parameter or field of a top-level router type is a root; a group or router interface handed in from
        # elsewhere may sit under any prefix, so its routes get the unresolved marker (unless assigned here).
        if m.group(1) not in assigned:
            root = re.fullmatch(GO_ROOT_TYPES, m.group(2))
            prefixes.setdefault(m.group(1), set()).add("" if root else UNRESOLVED)
            if not root:
                first.setdefault(m.group(1), m.start())
                notes.append((m.start(), f"{m.group(1)} is a router group passed in from elsewhere; its routes are "
                              "listed without their prefix"))
    prefix_of = lambda name: next(iter(prefixes[name])) if len(prefixes[name]) == 1 else UNRESOLVED
    for m in GO_ROUTER.finditer(text):
        name, root, parent, args, subrouter = m.groups()
        if root:
            prefix = ""
        elif parent not in prefixes:
            continue
        elif subrouter is not None:
            prefix = path_under(prefix_of(parent), subrouter)
        else:
            group = re.match(r'\s*"([^"]*)"\s*(?:,|$)', args)  # not "/a" + x
            composed.add(text.find(".", m.end(3)))  # this .Group( is read here, not reported below
            if not group:
                notes.append((m.start(), "group prefix is not a string literal"))
            prefix = path_under(prefix_of(parent), group.group(1)) if group else UNRESOLVED
        prefixes.setdefault(name, set()).add(prefix)
        first.setdefault(name, m.start())
    notes += [(first[name], f"{name} is assigned more than one prefix here; its routes are listed without their prefix")
              for name, found in prefixes.items() if len(found) > 1 and name in first]
    items = []
    for m in GO_ROUTE.finditer(text):
        receiver, verb = m.groups()
        if not (receiver in prefixes or receiver == "http" and verb in ("Handle", "HandleFunc")):
            continue  # client.Get("/x"), cache.Delete(key): not a router
        start, method = m.end(), "ANY" if verb in ("Any", "Handle", "HandleFunc") else verb.upper()
        if verb == "Handle":  # gin / httprouter Handle("GET", "/path", h) or Handle(http.MethodGet, ...) (sweep N67)
            given = GO_HANDLE_METHOD.match(text, start)
            if given:
                method, start = (given.group(1) or given.group(2)).upper(), given.end()
        literal = GO_PATH.match(text, start)
        if not literal:
            notes.append((m.start(), "route path is computed"))
            continue
        path = literal.group(1) if literal.group(1) is not None else literal.group(2)
        pattern = re.fullmatch(r"(" + GO_METHODS + r") (/.*)", path)  # Go 1.22: "GET /a/{id}"
        method, path = pattern.groups() if pattern else (method, path)
        if path.startswith("/"):
            prefix = prefix_of(receiver) if receiver in prefixes else ""
            items.append((f"{method} {route_under(prefix, path)}", m.start()))
        else:
            notes.append((m.start(), "route path does not start with /"))
    for m in GO_GROUP_CALL.finditer(text):  # Group(prefix), Route(prefix, ...): a prefix this reader cannot follow
        if m.group(1) in prefixes and not GO_PATH.match(text, m.end()) and text.find(".", m.end(1)) not in composed:
            notes.append((m.start(), "group prefix is not a string literal"))
    notes += [(m.start(), f"routes registered on this group are listed without its prefix {m.group(1)}")
              for m in GO_GROUP.finditer(text) if m.group(1) not in ("", "/") and m.start() not in composed]
    return items, notes


def drf_items(text):
    """`NAME.register(...)` calls of DRF routers.

    A name assigned from DefaultRouter() or SimpleRouter() gives ANY /x/ and ANY /x/{pk}/. A router of any other
    kind (NestedSimpleRouter, ...) is listed under <unresolved prefix>, or, for a nested router whose parent is
    a plain router of this file, under the parent's prefix and {lookup}_pk.
    """
    items, notes, assigned = [], [], {}
    for m in DRF_ASSIGN.finditer(text):
        assigned.setdefault(m.group(1), m)
    for m in DRF_REGISTER.finditer(text):
        made = assigned.get(m.group(1))
        kind = made.group(2) if made else ""
        plain = kind in ("DefaultRouter", "SimpleRouter")
        if not (plain or kind.endswith("Router") or re.search("router", m.group(1), re.I)):
            continue  # celery.register(...), not a router
        if not (plain or kind.endswith("Router")):
            notes.append((m.start(), f"{m.group(1)} is not created from a router class in this file; its registrations are not listed"))
            continue
        args = text[m.end():match_brace(text, m.end() - 1, len(text), "()") - 1]
        keyword = re.search(r"\bprefix\s*=\s*", args)
        prefix = DRF_LITERAL.match(args[keyword.end() if keyword else 0:].lstrip())
        if prefix is None:
            notes.append((m.start(), "router prefix is not a string literal"))
            continue
        base = "/" + prefix.group(2).strip("/")
        if not plain:
            parent = drf_parent_path(text, assigned, made)
            if parent is None:
                notes.append((m.start(), "registrations on a nested router are listed without the parent prefix"))
            base = UNRESOLVED + base if parent is None else parent + base
        base = base.rstrip("/")
        items += [(f"ANY {base}/", m.start()), (f"ANY {base}/{{pk}}/", m.start())]
    return items, notes


def drf_parent_path(text, assigned, made):
    """`/domains/{domain_pk}` for `NestedSimpleRouter(router, r'domains', lookup='domain')` whose parent is a plain router here, else None."""
    args = split_args(text[made.end():match_brace(text, made.end() - 1, len(text), "()") - 1])
    keywords = {a.split("=", 1)[0].strip(): a.split("=", 1)[1] for a in args if re.match(r"\w+\s*=(?!=)", a)}
    positional = [a for a in args if not re.match(r"\w+\s*=(?!=)", a)]
    parent = assigned.get(positional[0]) if positional else None
    prefix = DRF_LITERAL.match((positional[1] if len(positional) > 1 else keywords.get("parent_prefix", "")).strip() + ",")
    lookup = DRF_LITERAL.match(keywords.get("lookup", "").strip() + ",")
    if not (parent and parent.group(2) in ("DefaultRouter", "SimpleRouter") and prefix and lookup):
        return None
    return "/" + prefix.group(2).strip("/") + "/{" + lookup.group(2) + "_pk}"


# ---- Python apps and routers: routes read from the syntax tree ----------------
PY_OBJECTS = {"FastAPI": ("app", None), "Flask": ("app", None), "Quart": ("app", None), "Sanic": ("app", None),
              "APIRouter": ("router", "prefix"), "Blueprint": ("router", "url_prefix")}  # kind, keyword of its own prefix
PY_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
PY_DECORATORS = PY_VERBS | {"route", "api_route", "websocket"}
PY_CALLS = {"add_url_rule", "add_api_route"}
PY_FRAMEWORKS = {"fastapi", "flask", "quart", "sanic", "starlette"}
DJANGO_URLS = {"django.urls", "django.conf.urls"}


def find_module(files, rel, dotted, level=0):
    """Project path of module `dotted` as file `rel` imports it (level = leading dots), or None.

    An absolute name is looked for in the folder of the importing file, then in each folder above it.
    """
    parts, folder = [p for p in dotted.split(".") if p], posixpath.dirname(rel)
    folders = [folder]
    for _ in range(level - 1):
        folders = [posixpath.dirname(folders[0])]
    while not level and folder:
        folder = posixpath.dirname(folder)
        folders.append(folder)
    for base in folders:
        stem = posixpath.join(base, *parts)
        for path in ([stem + ".py"] if parts else []) + [posixpath.join(stem, "__init__.py")]:
            if path in files:
                return path
    return None


def literal(node):
    """The value of a string literal node, else None."""
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def prefix_of(node):
    """'' when a prefix argument is absent, else its string value (None when computed)."""
    return "" if node is None or isinstance(node, ast.Constant) and node.value is None else literal(node)


def argument(call, index, *names):
    """The positional argument at `index`, else the keyword argument named one of `names`, else None."""
    if index is not None and len(call.args) > index:
        return call.args[index]
    return next((k.value for k in call.keywords if k.arg in names), None)


def call_name(call):
    func = call.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None


def ref_of(node):
    """("n", NAME) or ("a", module, NAME) for the names this reader can follow, else None."""
    if isinstance(node, ast.Name):
        return ("n", node.id)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return ("a", node.value.id, node.attr)
    return None


def route_call(call, allowed):
    """(receiver, methods, path, line) of a route-registering call, or None. methods and path are None when computed."""
    attr, path = call.func.attr, argument(call, 0, "path", "rule")
    if attr not in allowed or path is None:
        return None
    if attr in PY_VERBS or attr == "websocket":
        methods = ["WS" if attr == "websocket" else attr.upper()]
    else:
        node = argument(call, None, "methods")
        elements = node.elts if isinstance(node, (ast.List, ast.Tuple, ast.Set)) else None
        methods = ["GET"] if node is None else [literal(e).upper() for e in elements] if elements is not None and all(
            literal(e) for e in elements) else None
    return ref_of(call.func.value), methods, literal(path), call.lineno


def link_call(call):
    """(parent, child, static files?, prefix, prefix replaces the child's own, line) of an include / register / mount call."""
    attr = call.func.attr
    if attr == "mount":
        where, child = argument(call, 0, "path"), argument(call, 1, "app")
    elif attr in ("include_router", "register_blueprint"):
        where, child = argument(call, None, "prefix" if attr == "include_router" else "url_prefix"), argument(call, 0, "router", "blueprint")
    else:
        return None
    if child is None or attr == "mount" and where is None:
        return None
    given = where is not None and not (isinstance(where, ast.Constant) and where.value is None)
    static = isinstance(child, ast.Call) and call_name(child) == "StaticFiles"
    return ref_of(call.func.value), ref_of(child), static, prefix_of(where), attr == "register_blueprint" and given, call.lineno


DJANGO_PATHS = ("path", "re_path", "url")


def django_include(call):
    """The argument of the include(...) a Django path() call routes to, or None when its view is not an include."""
    view = argument(call, 1, "view")
    if not (isinstance(view, ast.Call) and call_name(view) == "include"):
        return None
    target = argument(view, 0, "arg")
    if isinstance(target, ast.Tuple) and target.elts and not all(isinstance(e, ast.Call) for e in target.elts):
        target = target.elts[0]  # include((patterns, app_name))
    return target


def django_included(call):
    """The path() calls of an inline include([path(...), ...]), or None."""
    target = django_include(call)
    if isinstance(target, (ast.List, ast.Tuple)):
        return [e for e in target.elts if isinstance(e, ast.Call) and call_name(e) in DJANGO_PATHS and e.args]
    return None


def django_entries(call, prefix, rel, files, imports, out):
    """What a Django path() / re_path() / url() call declares (sweep N10), its route joined to `prefix` the way Django
    joins them (plain concatenation): ("route", route, line) for a view, ("include", route, URLconf file or None,
    what is included, line) for an include of another URLconf, ("note", reason, line) for what cannot be read.
    An inline include([...]) is read in place. A route that is not a string literal is a note, never a guess."""
    route = literal(call.args[0])
    if route is None:
        out.append(("note", "route path is computed", call.lineno))
        return
    route = prefix + route
    target = django_include(call)
    inline = django_included(call)
    if target is None:
        out.append(("route", route, call.lineno))
    elif inline is not None:
        for inner in inline:
            django_entries(inner, route, rel, files, imports, out)
    elif literal(target) is not None:
        out.append(("include", route, find_module(files, rel, literal(target)), literal(target), call.lineno))
    elif isinstance(target, ast.Name) and imports.get(target.id, ("",))[0] == "mod":
        out.append(("include", route, imports[target.id][1], target.id, call.lineno))
    elif isinstance(target, ast.Attribute) and target.attr == "urls":  # include(router.urls): DRF, read by drf_items
        if route.strip("/"):
            out.append(("note", f"routes of the router included here are listed without the prefix /{route}", call.lineno))
    else:
        label = ast.unparse(target) if hasattr(ast, "unparse") else "a computed URLconf"
        out.append(("include", route, None, label, call.lineno))


def python_facts(rel, tree, files):
    """What one parsed Python file declares: imports, apps and routers, route calls, include / mount calls."""
    facts = {"imports": {}, "objects": {}, "routes": [], "links": [], "django": [], "framework": False, "django_urls": False}
    imports, defined, django = facts["imports"], [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                facts["framework"] |= alias.name.split(".")[0] in PY_FRAMEWORKS
                module = find_module(files, rel, alias.name)
                if alias.asname and module:
                    imports[alias.asname] = ("mod", module)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            facts["framework"] |= not node.level and module.split(".")[0] in PY_FRAMEWORKS
            facts["django_urls"] |= module in DJANGO_URLS
            for alias in node.names:
                sub = find_module(files, rel, f"{module}.{alias.name}", node.level)
                imports[alias.asname or alias.name] = (
                    ("mod", sub) if sub else ("attr", find_module(files, rel, module, node.level), alias.name))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                tupled = (isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple)
                          and len(target.elts) == len(node.value.elts))
                for name, value in zip(target.elts, node.value.elts) if tupled else [(target, node.value)]:
                    kind = PY_OBJECTS.get(call_name(value)) if isinstance(name, ast.Name) and isinstance(value, ast.Call) else None
                    if kind:
                        defined.append((value.lineno, name.id, kind[0], prefix_of(argument(value, None, kind[1])) if kind[1] else ""))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                route = route_call(decorator, PY_DECORATORS) if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute) else None
                if route:
                    facts["routes"].append(route)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            for found, key in ((route_call(node, PY_CALLS), "routes"), (link_call(node), "links")):
                if found:
                    facts[key].append(found)
        elif isinstance(node, ast.Call) and call_name(node) in DJANGO_PATHS and node.args:
            django.append(node)
    nested = {id(e) for call in django for e in django_included(call) or []}
    for call in django:
        if id(call) not in nested:
            django_entries(call, "", rel, files, imports, facts["django"])
    for line, name, kind, prefix in sorted(defined):  # one object per name, even when a try and an except both assign it
        facts["objects"].setdefault(name, (kind, prefix, line))
    return facts


def find_object(facts, path, name, hops):
    """(file, name) of the app or router `name` of module `path`, following re-exports; "ext" when the module is not in the project."""
    if path is None:
        return "ext"
    module = facts.get(path)
    if module is None or hops > 5:
        return None
    if name in module["objects"]:
        return (path, name)
    link = module["imports"].get(name)
    return find_object(facts, link[1], link[2], hops + 1) if link and link[0] == "attr" else None


def resolve_object(facts, rel, ref):
    """(file, name) of the app or router a reference names, "ext" for a name imported from outside the project, else None."""
    if ref is None:
        return None
    link = facts[rel]["imports"].get(ref[1])
    if ref[0] == "a":  # module.NAME
        return find_object(facts, link[1], ref[2], 0) if link and link[0] == "mod" else None
    if ref[1] in facts[rel]["objects"]:
        return (rel, ref[1])
    return find_object(facts, link[1], link[2], 0) if link and link[0] == "attr" else None


def resolve_all(facts, rel, ref):
    """Every project app or router a reference can name. A name that is both imported and assigned here
    (`from x import app as a` in a try, `a = FastAPI()` as the fallback) names both."""
    first = resolve_object(facts, rel, ref)
    link = facts[rel]["imports"].get(ref[1]) if ref and ref[0] == "n" else None
    imported = find_object(facts, link[1], link[2], 0) if link and link[0] == "attr" and first == (rel, ref[1]) else None
    return [t for t in (first, imported) if isinstance(t, tuple)]


def python_subcommands(text):
    """([(name, line)], [(line, reason)]) for the argparse `X.add_parser(...)` calls of a Python file, else None
    when the file does not parse (the line pattern then reads it).

    The syntax tree sees a call however it is laid out, so `sub.add_parser(\n    "name", ...)` (black / ruff
    style) gives the item `name`. A name that is not a string literal (`add_parser(name)` in a loop over a
    registry, an f-string, `"run-" + name`, `*names`, `**spec`) exists only at run time: no item, a note.
    Comments and strings that mention add_parser are not calls. The line is the one `.add_parser` is on.
    """
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    items, notes = [], []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_parser"):
            continue
        line = node.func.end_lineno or node.lineno
        name = argument(node, 0, "name")
        if name is None and not any(k.arg is None for k in node.keywords):
            continue  # add_parser() names nothing: argparse refuses it
        value = literal(name)
        if value is None:
            notes.append((line, "command name is computed"))
        elif value.strip():
            items.append((value.strip(), line))
    return sorted(items, key=lambda item: item[1]), sorted(set(notes))


def add_python_routes(pyfiles, found, seen, diagnostics, facts_cache=None):
    """Route items for the apps and routers of Python files, with include / mount prefixes composed.

    pyfiles maps a project path to (is_test, text). A router that nothing includes or mounts has an unknown
    prefix: its routes are listed under <unresolved prefix> and the router is reported.

    `facts_cache` (a dict kept by FileCache) reuses a file's parsed facts while its text and the set of Python
    files (which its imports resolve against) are the same.
    """
    files, facts = set(pyfiles), {}
    names = hashlib.sha256("\n".join(sorted(files)).encode("utf-8", "surrogatepass")).hexdigest()
    cached = facts_cache.get("facts") if facts_cache is not None and facts_cache.get("files") == names else None
    kept = {}
    for rel, (_, text) in sorted(pyfiles.items()):
        key = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
        entry = (cached or {}).get(rel)
        if isinstance(entry, list) and len(entry) == 2 and entry[0] == key:
            kept[rel] = entry
            if entry[1] is None:
                diagnostics.append({"path": rel, "reason": "Python AST or dynamic methods need runtime reconciliation"})
            else:
                facts[rel] = {k: (_tuples(v) if isinstance(v, list) else
                                  {n: _tuples(x) for n, x in v.items()} if isinstance(v, dict) else v)
                              for k, v in entry[1].items()}
            continue
        try:
            facts[rel] = python_facts(rel, ast.parse(text), files)
            kept[rel] = [key, facts[rel]]
        except (SyntaxError, ValueError, RecursionError, MemoryError):  # too deep or too large for the parser
            diagnostics.append({"path": rel, "reason": "Python AST or dynamic methods need runtime reconciliation"})
            kept[rel] = [key, None]
    if facts_cache is not None:
        facts_cache.clear()
        facts_cache.update({"files": names, "facts": json.loads(json.dumps(kept))})

    def note(rel, line, reason):
        entry = {"path": f"{rel}:{line}", "reason": reason}
        if not pyfiles[rel][0] and entry not in diagnostics:
            diagnostics.append(entry)

    objects = {(rel, name): spec for rel, f in facts.items() for name, spec in f["objects"].items()}
    for (rel, name), (_, prefix, line) in sorted(objects.items()):
        if prefix is None:
            note(rel, line, "could not determine: router prefix is computed")
    incoming = {}  # (file, name) -> [(parent or None when unknown, prefix, prefix replaces the object's own)]
    for rel, f in sorted(facts.items()):
        for parent_ref, child_ref, static, prefix, replace, line in [] if pyfiles[rel][0] else f["links"]:
            parent = resolve_object(facts, rel, parent_ref)
            if static or parent is None or parent == "ext" and not f["framework"]:
                continue
            children = resolve_all(facts, rel, child_ref)
            if not children:
                note(rel, line, "could not determine: what is mounted here is not an app or router defined in this project")
                continue
            if prefix is None:
                note(rel, line, "could not determine: the prefix of what is mounted here is computed")
            for child in children:
                incoming.setdefault(child, []).append((None if parent == "ext" else parent, prefix, replace))

    def under(prefix, segment):
        return UNRESOLVED if segment is None else path_under(prefix, segment)

    def prefixes(key, seen_keys=()):
        kind, own, _ = objects[key]
        if key in seen_keys:
            return [UNRESOLVED]
        out = []
        for parent, prefix, replace in incoming.get(key) or [("root" if kind == "app" else None, "", False)]:
            for base in [""] if parent == "root" else [UNRESOLVED] if parent is None else prefixes(parent, seen_keys + (key,)):
                base = under(base, prefix)
                out.append(base if replace else under(base, own))
        return list(dict.fromkeys(out))

    def add(rel, what, line):
        if ("route", what, rel, line) not in seen:
            seen.add(("route", what, rel, line))
            found.append({"kind": "route", "what": what, "where": f"{rel}:{line}", "test": pyfiles[rel][0]})

    included = {}  # Django URLconf file -> [(the file that includes it, route of the include)]
    for rel, f in sorted(facts.items()):
        for entry in [] if pyfiles[rel][0] or not f["django_urls"] else f["django"]:
            if entry[0] == "include" and entry[2] in facts:
                included.setdefault(entry[2], []).append((rel, entry[1]))

    def django_bases(rel, seen_files=()):
        """The URL prefixes the routes of a Django URLconf sit under: "/" for one nothing includes (a root URLconf),
        else the prefix of each include of it, composed up to the root."""
        if rel in seen_files:
            return [UNRESOLVED + "/"]
        if rel not in included:
            return ["/"]
        return list(dict.fromkeys(base + route for parent, route in included[rel]
                                  for base in django_bases(parent, seen_files + (rel,))))

    unknown = set()  # apps and routers whose routes are listed without their full prefix
    for rel, f in sorted(facts.items()):
        for ref, methods, path, line in f["routes"]:
            target = resolve_object(facts, rel, ref)
            if target is None:
                continue
            if target == "ext":  # imported from outside the project: a path that looks like one, in a web framework file
                if not (methods and path and path.startswith("/") and f["framework"]):
                    continue
                bases = [UNRESOLVED]
            elif path is None or methods is None:
                note(rel, line, "dynamic route needs runtime reconciliation")
                continue
            else:
                bases = prefixes(target)
                if any(UNRESOLVED in base for base in bases) and not pyfiles[rel][0]:
                    unknown.add(target)
            for base in bases:
                for method in methods:
                    add(rel, f"{method} {path_under(base, path)}", line)
        for entry in f["django"] if f["django_urls"] else []:
            if entry[0] == "route":
                for base in django_bases(rel):
                    add(rel, f"ANY {base}{entry[1]}", entry[2])
            elif entry[0] == "note":
                note(rel, entry[2], "could not determine: " + entry[1])
            elif entry[2] is None or entry[2] not in facts:
                note(rel, entry[4], f"could not determine: the URLconf included here ({entry[3]}) is not a module of this "
                     "project this scan can read; its routes are not listed")
    for key in sorted(unknown):
        kind, own, line = objects[key]
        computed = own is None or any(prefix is None for _, prefix, _ in incoming.get(key, []))
        note(key[0], line, f"could not determine: {key[1]} " + ("has a computed prefix" if computed else
             "is not included or mounted anywhere this scan can follow") + "; its routes are listed without their prefix")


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


# A plain Node handler that tests the path first and the method inside the block:
#   if ((m = p.match(/^\/api\/canned\/(\d+)$/))) { ... if (method === 'PUT') {...} if (req.method === 'DELETE') {...} }
#   if (p === '/api/x') { if (req.method === 'POST') ... }
# Each method checked inside is one route, placed on the line of its check (so what follows it belongs to it).
PATH_ONLY_IF = re.compile(r"\bif\s*\(\s*\(?\s*(?:[\w$.]+\s*===?\s*(['\"])(/[^'\"\n]+)\1|[\w$]+\s*=\s*[\w$.]+\.match\(\s*"
                          r"/\^?((?:\\/|[^/\n])+)/[a-z]*\s*\))\s*\)?\s*\)\s*\{")
INNER_METHOD = re.compile(r"\b(?:[\w$]+\.)?method\s*===?\s*(['\"])(GET|POST|PUT|PATCH|DELETE)\1(?!\s*&&\s*\(?\s*[\w$]+\s*(?:===?|=\s*[\w$.]+\.match))")


def method_branch_items(text, raw=None):
    """(items, notes) of routes whose path is tested by an `if` and whose method is tested inside its block.
    `text` is the comment-free file; `raw` the file as written (the same offsets), which keeps a regex literal's
    groups that the comment blanking hides."""
    items, n = [], len(text)
    raw = raw if raw is not None and len(raw) == n else text
    for m in PATH_ONLY_IF.finditer(text):
        path = m.group(2) or raw[m.start(3):m.end(3)].replace(chr(92), "")
        end = match_brace(text, m.end() - 1, n)
        for inner in INNER_METHOD.finditer(text, m.end(), end):
            items.append((f"{inner.group(2)} {path}", inner.start()))
    return items, []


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


# ---- Calls a client file makes to the product's own API, and links between pages -----------------------
# Not inventory items (they are not entry points): ct_graph.py reads them through scan()'s file_hook to connect
# screens to the routes they call. Only literal same-origin paths are read; a path built at run time is missed.
CLIENT_METHODS = r"GET|POST|PUT|PATCH|DELETE"
CLIENT_CALL = re.compile(r"""\b[\w$.]*\(\s*['"](""" + CLIENT_METHODS + r""")['"]\s*,\s*(['"`])(/[^'"`\n]*)\2""", re.I)
FETCH_CALL = re.compile(r"""\bfetch\s*\(\s*(['"`])(/[^'"`\n]*)\1(?:\s*,\s*\{[^{}]{0,400}?\bmethod\s*:\s*['"](\w+)['"])?""")
LIBRARY_CALL = re.compile(r"""\b(?:axios|http|\$http|api|client|request|ky|ofetch|\$fetch)\s*\.\s*(get|post|put|patch|delete)\s*"""
                          r"""(?:<[^()]*>)?\(\s*(['"`])(/[^'"`\n]*)\2""", re.I)
PAGE_LINK = re.compile(r"""(?:\bhref\s*=\s*|\blocation(?:\.href)?\s*=\s*|\blocation\.(?:assign|replace)\s*\(\s*|"""
                       r"""\bnavigate\s*\(\s*|\brouter\.(?:push|replace)\s*\(\s*)(['"`])([^'"`\s#?]*)""")


def client_path(raw):
    """A literal call path with template parts as `:id`; None when the path is mostly computed."""
    path = re.sub(r"\$\{[^}]*\}", ":id", raw).split("?", 1)[0].split("#", 1)[0]
    return path if path.startswith("/") and not path.startswith("//") and "${" not in path else None


def client_calls(text):
    """(calls, links) of one file: calls are (METHOD, path, line, how) for literal same-origin API calls
    (`how` is `method` when the method is written next to the path, `default` for a fetch with no method),
    links are (path, line) for literal links and navigations to a page of this product."""
    line = lambda offset: text.count("\n", 0, offset) + 1
    calls = []
    for m in CLIENT_CALL.finditer(text):
        path = client_path(m.group(3))
        if path:
            calls.append((m.group(1).upper(), path, line(m.start()), "method"))
    for m in LIBRARY_CALL.finditer(text):
        path = client_path(m.group(3))
        if path:
            calls.append((m.group(1).upper(), path, line(m.start()), "method"))
    for m in FETCH_CALL.finditer(text):
        path = client_path(m.group(2))
        if path:
            calls.append(((m.group(3) or "GET").upper(), path, line(m.start()), "method" if m.group(3) else "default"))
    links = []
    for m in PAGE_LINK.finditer(text):
        target = m.group(2)
        if not target or re.match(r"[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("//") or "${" in target:
            continue
        links.append((target, line(m.start())))
    return sorted(set(calls)), sorted(set(links))


JSON_OPENAPI = re.compile(r'''"(?:openapi|swagger)"\s*:\s*"''')


def needs_adapter(path, rel, ext):
    """True for a file that can declare entry points but has no reader here.

    An OpenAPI / Swagger document is told by a top-level openapi or swagger key, wherever in the file it
    is (sorted keys put it last), so a large file is read to the end, in pieces; a BOM is ignored.
    """
    if ext == ".proto" or os.path.basename(rel).lower() in ADAPTER_FILES:
        return True
    with open(path, encoding="utf-8-sig", errors="replace") as handle:
        if ext == ".json":
            if os.path.getsize(path) > MAX_BYTES:  # too big to parse: any such key counts
                tail, chunk = "", handle.read(1 << 20)
                while chunk:
                    if JSON_OPENAPI.search(tail + chunk):
                        return True
                    tail, chunk = chunk[-64:], handle.read(1 << 20)
                return False
            text = handle.read()
            try:  # only a top-level key counts
                data = json.loads(text) if '"openapi"' in text or '"swagger"' in text else None
            except ValueError:
                return False
            return isinstance(data, dict) and bool({"openapi", "swagger"} & set(data))
        head = handle.read(65536)
        if re.search(r"(?:^|/)\.github/workflows/[^/]+$", rel.replace(os.sep, "/")):
            return "schedule:" in head
        handle.readline()  # the rest of the line the head ends in
        return bool(OPENAPI_YAML.search(head)) or any(OPENAPI_YAML.match(line) for line in handle)


def regular_file(path):
    """Whether path (after symlinks) is a regular file. Only those are opened: a FIFO, a device or a socket
    named like source code would block the scan or never end."""
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except (OSError, ValueError):
        return False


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


class _LoggedSet(set):
    """The `seen` keys of a cached scan: each key added is also logged, so the keys one file adds can be kept."""
    log = None

    def add(self, key):
        if self.log is not None and key not in self:
            self.log.append(key)
        set.add(self, key)


def _tuples(value):
    return tuple(_tuples(v) for v in value) if isinstance(value, list) else value


CACHE_VERSION = 1
CONTEXT_FILE = re.compile(r"(?:^|/)(?:package\.json|app/routes\.(?:ts|tsx|js|jsx|mts))$")


class FileCache:
    """Per-file reuse for scan(): what a file gave (items, scan limits, dedupe keys, its entries in the tables the
    joining steps read, and what the caller's file_hook returned) keyed by the SHA-256 of its bytes (or, above
    MAX_BYTES, its size and modification time, since such a file only gives a scan limit).

    The whole cache is dropped, and every file read again, when it was written by another version of this scanner
    or of the hook, or when a file that other files' results depend on changed: any package.json (Nitro and
    Remix / Expo routes read the nearest one) or app/routes.* (React Router v7). C# files are always read again
    (their controllers are joined across files from the comment-free text). `data["stats"]` says what happened.
    """

    def __init__(self, root, data, hook_version=""):
        self.root, self.data = root, data
        engine = scanner_sha256() + ":" + str(hook_version) + ":%d" % CACHE_VERSION
        context = self.context_digest()
        reasons = []
        old = data.get("files") if isinstance(data.get("files"), dict) else None
        if old is None:
            reasons.append("no file cache")
        elif data.get("engine") != engine:
            reasons.append("the scanner or graph engine changed")
        elif data.get("context") != context:
            reasons.append("a package.json or app/routes file changed")
        self.old = {} if reasons else old
        self.python = {} if reasons or not isinstance(data.get("python"), dict) else data["python"]
        self.new = {}
        self.engine, self.context = engine, context
        self.stats = {"considered": 0, "analyzed": 0, "reused": 0, "always_read": 0, "full_rescan_reasons": reasons}
        self.pending = None

    def context_digest(self):
        found = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".") or d in (".github",))
            for name in filenames:
                rel = os.path.relpath(os.path.join(dirpath, name), self.root).replace(os.sep, "/")
                if CONTEXT_FILE.search(rel):
                    try:
                        with open(os.path.join(dirpath, name), "rb") as handle:
                            found.append(rel + "\0" + hashlib.sha256(handle.read()).hexdigest())
                    except OSError:
                        found.append(rel + "\0unreadable")
        return hashlib.sha256("\n".join(sorted(found)).encode("utf-8", "surrogatepass")).hexdigest()

    @staticmethod
    def kept(name, ext):
        return ext in CODE_EXT or ext in SDL_EXT or ext in (".yaml", ".yml", ".json", ".proto") or name in ("vercel.json", "crontab")

    def wants(self, path, rel, name, ext):
        if not self.kept(name, ext) or not regular_file(path):
            return False
        self.stats["considered"] += 1
        if ext == ".cs":
            self.stats["always_read"] += 1
            return False
        try:
            size = os.path.getsize(path)
            if size > MAX_BYTES:
                self.key, self.bytes = "large:%d:%d" % (size, os.stat(path).st_mtime_ns), None
            else:
                with open(path, "rb") as handle:
                    self.bytes = handle.read()
                self.key = hashlib.sha256(self.bytes).hexdigest()
        except OSError:
            return False
        return True

    def text(self):
        import io
        return io.TextIOWrapper(io.BytesIO(self.bytes), encoding="utf-8", errors="replace").read()

    def replay(self, rel, found, diagnostics, seen, pyfiles, client, extra):
        entry = self.old.get(rel)
        if not isinstance(entry, dict) or entry.get("key") != self.key:
            return False
        found.extend(dict(i) for i in entry["found"])
        diagnostics.extend(dict(d) for d in entry["diagnostics"])
        for key in entry["seen"]:
            set.add(seen, _tuples(key))
        posix = rel.replace(os.sep, "/")
        if entry.get("py") is not None:
            pyfiles[posix] = (entry["py"], self.text())
        if entry.get("client") is not None:
            is_test, lines, pages, notes, specs, child = entry["client"]
            client[posix] = (is_test, {int(k): v for k, v in lines.items()}, [tuple(p) for p in pages],
                             [tuple(n) for n in notes], list(specs), child)
        if "extra" in entry:
            extra[posix] = entry["extra"]
        self.new[rel] = entry
        self.stats["reused"] += 1
        return True

    def start(self, rel, found, diagnostics, seen):
        self.pending = (rel, len(found), len(diagnostics))
        seen.log = []
        self.stats["analyzed"] += 1

    def finish(self, rel, found, diagnostics, seen, pyfiles, client, extra):
        _, n_found, n_diag = self.pending
        posix = rel.replace(os.sep, "/")
        entry = {"key": self.key, "found": found[n_found:], "diagnostics": diagnostics[n_diag:],
                 "seen": list(seen.log or [])}
        seen.log = None
        if posix in pyfiles:
            entry["py"] = pyfiles[posix][0]
        if posix in client:
            is_test, masked, pages, notes, specs, child = client[posix]
            offsets = [p[1] for p in pages] + [n[0] for n in notes]
            lines = {str(o): masked.count("\n", 0, o) + 1 for o in offsets}
            entry["client"] = [is_test, lines, [list(p) for p in pages], [list(n) for n in notes], list(specs), child]
        if posix in extra:
            entry["extra"] = extra[posix]
        self.new[rel] = entry

    def close(self):
        old_keys = {rel: e.get("key") for rel, e in self.old.items() if isinstance(e, dict)}
        new_keys = {rel: e.get("key") for rel, e in self.new.items()}
        removed = sorted(set(old_keys) - set(new_keys))
        added = sorted(set(new_keys) - set(old_keys))
        moved = {old_keys[r] for r in removed} & {new_keys[a] for a in added}
        self.stats.update({
            "added": len(added), "removed": len(removed),
            "changed": sum(1 for r in set(old_keys) & set(new_keys) if old_keys[r] != new_keys[r]),
            "renamed": sorted([r, a] for r in removed for a in added if old_keys[r] == new_keys[a] and old_keys[r] in moved),
            "changed_files": sorted(added + removed + [r for r in set(old_keys) & set(new_keys) if old_keys[r] != new_keys[r]]),
        })
        self.data.clear()
        self.data.update({"version": CACHE_VERSION, "engine": self.engine, "context": self.context,
                          "files": self.new, "python": self.python, "stats": self.stats})


def scan(root, diagnostics=None, state=None, step=None, file_cache=None, file_hook=None):
    """The code map of root.

    A caller may pass `state` (a dict) to keep what was found across calls, so a scan that stopped part-way
    (ct-applicable.py bounds each file in time) can go on without losing earlier files. Per file it holds the items
    (`found`), the per-file tables the joining steps read (`client`, `pyfiles`, `csfiles`) and the dedupe keys
    (`seen`); `phases` names the joining steps that finished and `skip` the ones the caller gave up on. `step`, when
    given, is called with a step's name before each joining step runs.

    `file_cache` (a dict, kept by the caller between scans; ct_graph.py stores it in .clickthrough/graph/)
    makes a scan reuse what an earlier scan found in a file whose bytes have not changed (see FileCache). The
    joining steps (Python prefixes, client route tables, ASP.NET controllers) always run again over every file,
    so the result is the same as a scan without the cache. `file_hook(rel, ext, text, is_test)`, when given, is
    called for each code file read; what it returns is kept in `state["extra"][rel]` (and in the cache).
    """
    diagnostics = diagnostics if diagnostics is not None else []
    state = state if state is not None else {}
    found = state.setdefault("found", [])
    seen = state.setdefault("seen", _LoggedSet() if file_cache is not None else set())
    extra = state.setdefault("extra", {})
    cache = FileCache(root, file_cache, getattr(file_hook, "version", "")) if file_cache is not None else None

    def once(key):
        # Items one file gives without its own `seen` check: a call that resumes with `state` reads the file again.
        if key in seen:
            return False
        seen.add(key)
        return True
    client = state.setdefault("client", {})
    package_cache = state.setdefault("package_cache", {})
    pyfiles = state.setdefault("pyfiles", {})
    csfiles = state.setdefault("csfiles", {})
    phases, skip = state.setdefault("phases", set()), state.setdefault("skip", set())
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".") or d in (".github",))
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root)
            ext = os.path.splitext(name)[1].lower()
            recording = cache is not None and cache.wants(path, rel, name, ext)
            if recording and cache.replay(rel, found, diagnostics, seen, pyfiles, client, extra):
                continue
            if recording:
                cache.start(rel, found, diagnostics, seen)
            try:
                if not regular_file(path):
                    if ext in CODE_EXT or ext in SDL_EXT or ext in (".yaml", ".yml", ".json", ".proto") \
                            or name in ("vercel.json", "crontab"):
                        diagnostics.append({"path": rel, "reason": "not a regular file (a FIFO, device, socket or broken "
                                            "link), so it was not read"})
                    continue
                if ext not in CODE_EXT and name not in ("vercel.json", "crontab"):
                    if ext in SDL_EXT:
                        lines = read_lines(path, rel, diagnostics)
                        if lines is not None:
                            add_api_items(found, seen, diagnostics, rel, is_test_path(rel), "".join(lines),
                                          [lambda t: (sdl_fields(t), [])])
                    elif ext in (".yaml", ".yml", ".json", ".proto"):
                        if ext != ".proto" and os.path.getsize(path) > MAX_STREAM:
                            diagnostics.append({"path": rel, "reason": "file exceeds scan size limit"})
                            continue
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
                if page and not is_test and once(("path page", rel)):
                    found.append({"kind": "page", "what": page or "/", "where": f"{rel}:1", "test": False})
                api_path = api_from_path(rel)
                lines = read_lines(path, rel, diagnostics)
                if lines is None:
                    continue
                text = "".join(lines)
                if file_hook is not None:
                    extra[rel.replace(os.sep, "/")] = file_hook(rel.replace(os.sep, "/"), ext, text, is_test)
                subcommands = None  # (items, notes) of python_subcommands; None when the line pattern reads add_parser
                dsl = None  # reader of a server route DSL that owns this file's routes; the generic route patterns skip it
                if ext == ".rb" and "routes.draw" in text:
                    dsl = rails_items
                elif ext in (".ex", ".exs") and ("Phoenix.Router" in text or ", :router" in text):
                    dsl = phoenix_items
                if dsl:
                    add_api_items(found, seen, diagnostics, rel, is_test, text, [dsl])
                elif ext == ".go":
                    add_api_items(found, seen, diagnostics, rel, is_test, blank_comments(text), [go_items])
                elif ext in SPRING_EXT:
                    add_api_items(found, seen, diagnostics, rel, is_test, blank_comments(text), [spring_items])
                elif ext == ".cs":
                    undecided = []
                    masked = blank_cs_comments(text, undecided)
                    add_api_items(found, seen, diagnostics, rel, is_test, masked, [lambda t: ([], undecided)])
                    csfiles[rel] = (is_test, masked, cs_parse(masked))
                elif ext == ".py":
                    pyfiles[rel.replace(os.sep, "/")] = (is_test, text)
                    add_api_items(found, seen, diagnostics, rel, is_test, text, [drf_items])
                    subcommands = python_subcommands(text) if ".add_parser" in text else None
                    for what, number in (subcommands or ([], []))[0]:
                        if once(("cli", what, rel, number)):
                            found.append({"kind": "cli", "what": what, "where": f"{rel}:{number}", "test": is_test})
                    for number, reason in [] if is_test else (subcommands or ([], []))[1]:
                        entry = {"path": f"{rel}:{number}", "reason": "could not determine: " + reason}
                        if entry not in diagnostics:
                            diagnostics.append(entry)
                elif ext in (".ts", ".js", ".mjs"):
                    what = nitro_route(root, rel, package_cache)
                    default = re.search(r"^[ \t]*export\s+default\b", text, re.M)
                    if what:
                        add_api_items(found, seen, diagnostics, rel, is_test, text,
                                      [lambda t: ([(what, default.start() if default else 0)], [])])
                if ext in JS_EXT:
                    undecided = []
                    masked = (blank_sfc_comments(text, undecided) if ext in (".vue", ".svelte")
                              else blank_js_comments(text, undecided, js_dialect(ext)))
                    readers = [lambda t: ([], undecided), graphql_items, trpc_items, action_items, ws_items] + (
                        [js_items, lambda t: method_branch_items(t, text)] if ext in JS_ROUTE_EXT else [])
                    add_api_items(found, seen, diagnostics, rel, is_test, masked, readers)
                    if ext in CLIENT_EXT and (ROUTER_IMPORT.search(masked) or NAVIGATION_IMPORT.search(masked)):
                        client[rel.replace(os.sep, "/")] = (is_test, masked) + client_routes(masked)
                if ext in FILE_ROUTE_EXT and not is_test:
                    for kind, what, number in file_routes(root, rel, text, diagnostics, package_cache):
                        if (kind, what, rel) not in seen:
                            seen.add((kind, what, rel))
                            found.append({"kind": kind, "what": what, "where": f"{rel}:{number}", "test": False})
                mcp_file = ("tools/list" in text or "McpServer" in text or "modelcontextprotocol" in text
                            or "FastMCP" in text) and not is_test
                if name.endswith(".html") and not is_test and once(("html page", rel)):
                    found.append({"kind": "page", "what": "/" + name, "where": f"{rel}:1", "test": False})
                declarations = False  # parsed only for a file that has a decorated item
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
                        if ext == ".sql" and kind not in ("data_write", "job") or dsl and kind == "route" or reader_owns(ext, kind, pattern) \
                                or pattern is ADD_PARSER and subcommands is not None:
                            continue
                        for match in pattern.finditer(line):
                            try:
                                what = label(match).strip()
                            except (IndexError, AttributeError):
                                what = match.group(0)[:60]
                            if kind in ("mcp_tool", "cli", "job") and match.group(0).startswith("@"):
                                if declarations is False:
                                    declarations = python_declarations(text) if ext == ".py" else None
                                what = declared_label(kind, what, lines, number, declarations)
                            if kind == "outbound" and re.search(r"\([`'\"]/", what):
                                continue  # relative URL: the product calling itself
                            if kind == "route" and what.endswith("<file route>"):
                                if api_path:
                                    what = what.replace("<file route>", api_path)
                                elif what.startswith("ANY "):
                                    continue  # a plain `fallback` export is a route only in a SvelteKit +server file
                            if (kind == "mcp_tool" and match.group(0).startswith("@") and not mcp_file
                                    and match.group(1) not in ("mcp", "server", "app")):
                                continue  # `.tool` on another name is a tool only in an MCP server file
                            key = (kind, what, rel) if kind == "env" else (kind, what, rel, number)
                            if key in seen:
                                continue
                            seen.add(key)
                            found.append({"kind": kind, "what": what, "where": f"{rel}:{number}", "test": is_test})
                if (api_path and "/pages/" in "/" + rel and not name.startswith("+server") and not is_test
                        and once(("pages api route", rel))):
                    found.append({"kind": "route", "what": "ANY " + api_path, "where": f"{rel}:1", "test": False})
                if name == "crontab":
                    for number, line in enumerate(lines, 1):
                        if (line.strip() and not line.lstrip().startswith("#")
                                and (line.lstrip().startswith("@") or len(line.split()) >= 6) and once(("crontab job", rel, number))):
                            found.append({"kind": "job", "what": line.strip(), "where": f"{rel}:{number}", "test": is_test})
                if name == "vercel.json":
                    try:
                        with open(path, encoding="utf-8") as handle:
                            data = json.load(handle)
                        for number, cron in enumerate(data.get("crons", [])):
                            if once(("vercel cron", rel, number)):
                                found.append({"kind": "job", "what": f"cron {cron.get('schedule')} {cron.get('path')}",
                                              "where": f"{rel}:1", "test": False})
                    except (ValueError, OSError):
                        pass
            finally:
                if recording:
                    cache.finish(rel, found, diagnostics, seen, pyfiles, client, extra)
    def aspnet_routes():
        bases = {}  # a controller without a route of its own may take the one of its base class, in any file
        for _, _, classes in csfiles.values():
            bases.update({c["name"]: c for c in classes if c["name"] not in bases or c["route"]})
        for rel, (is_test, masked, classes) in sorted(csfiles.items()):
            add_api_items(found, seen, diagnostics, rel, is_test, masked, [lambda _: aspnet_items(classes, bases)])

    # The joining steps read every file's results, so they run after the walk, each once.
    python_cache = cache.python if cache is not None else None
    for phase, run in (("python routes", lambda: add_python_routes(pyfiles, found, seen, diagnostics, python_cache)),
                       ("client routes", lambda: add_client_routes(client, found, seen, diagnostics)),
                       ("aspnet routes", aspnet_routes)):
        if phase in phases or phase in skip:
            continue
        if step:
            step(phase)
        run()
        phases.add(phase)
    if cache is not None:
        cache.close()
    return found


def file_part(where):
    """`src/a.ts` for `src/a.ts:12`: a line number moves on any edit above it."""
    head, _, tail = where.rpartition(":")
    return head if head and tail.isdigit() else where


def items_digest(items, diagnostics):
    """(SHA-256, count) of what an inventory review covers: the non-test items as
    (kind, what, file, source) and the scan limits as (file, reason), each sorted.

    Line numbers are left out, so an edit that moves code but adds or removes no entry point
    keeps the digest; an added, removed or renamed item changes it. An entry point or scan limit
    that one file lists at several places carries the number of them (only above one), so one more
    with the same name changes the digest too. Other items count once per file.
    """
    entries = counted(((i["kind"], i["what"], file_part(i["where"]), i.get("source", "static")),
                       i["where"] if i["kind"] in ENTRY_KINDS else None) for i in items if not i.get("test"))
    limits = counted(((file_part(d["path"]), d["reason"]), d["path"]) for d in diagnostics)
    blob = json.dumps({"items": [key + (n,) if n > 1 else key for key, n in entries],
                       "diagnostics": [key + (n,) if n > 1 else key for key, n in limits]},
                      separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8", errors="surrogatepass")).hexdigest(), sum(n for _, n in entries)


def scanner_sha256():
    """SHA-256 of this scanner's source (line endings made LF), saved in inventory.json as `scanner_sha256`. An
    inventory saved by another version of the scanner may lack entry points this one finds (or list ones it no
    longer does), so ct-check.py and ct-approve.py treat it as out of date until it is regenerated."""
    with open(os.path.abspath(__file__), "rb") as handle:
        return hashlib.sha256(handle.read().replace(b"\r\n", b"\n")).hexdigest()


def counted(rows):
    """Sorted (key, number of distinct places) of (key, place) rows."""
    return sorted(Counter(key for key, _ in set(rows)).items())


ORDER = ["page", "route", "cli", "mcp_tool", "job", "webhook", "outbound", "email", "data_write", "env"]
TITLES = {
    "page": "Pages and screens", "route": "HTTP / RPC endpoints", "cli": "CLI commands",
    "mcp_tool": "AI-agent tools (MCP)", "job": "Jobs, workers, schedules", "webhook": "Webhooks",
    "outbound": "Outbound calls (check for user-supplied URLs: SSRF, data egress)",
    "email": "Email, SMS, push, auth links", "data_write": "Destructive writes (check: who may, is it audited)",
    "env": "Environment variables read",
}


def traffic_markdown(traffic):
    """The Markdown sections on captured traffic: what was read and the differences with the scan, both ways."""
    import ct_traffic
    diff = traffic["differences"]
    left_out = ", ".join(f"{n} {why}" for why, n in traffic["skipped"].items()) or "nothing"
    out = ["", "## Observed at runtime", "",
           f"{traffic['endpoints']} entry points (`observed traffic` items above) from {len(traffic['files'])} HAR "
           f"file(s); {diff['matched']} of them match a scanned page or route. Left out: {left_out}."]
    if traffic["other_hosts"]:
        out.append("Requests to other hosts, not listed: " + ", ".join(f"{h} ({n})" for h, n in traffic["other_hosts"].items())
                   + " (give --host for each host that is the product's).")
    note = ct_traffic.host_note(traffic)
    if note:
        out.append(note)
    out += ["", f"## Seen at runtime, not found by the scanner ({len(diff['seen_not_scanned'])})", ""]
    out += [f"- `{e['what']}`  statuses {', '.join(map(str, e['statuses'])) or 'none'}; {e['count']} request(s)"
            for e in diff["seen_not_scanned"][:400]]
    out += ["", f"## Found by the scanner, never exercised ({len(diff['scanned_not_seen'])})", ""]
    out += [f"- `{i['what']}`  {i['where']}" for i in diff["scanned_not_seen"][:400]]
    if diff["not_compared"]:
        out += ["", "Not compared (traffic cannot show them as such): "
                + ", ".join(f"{n} {kind} items" for kind, n in diff["not_compared"].items())
                + " such as GraphQL fields, tRPC procedures, server actions and socket events."]
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("project", nargs="?", default=".")
    parser.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    parser.add_argument("--out", help="write the result to this file")
    parser.add_argument("--include-tests", action="store_true", help="keep matches from test files")
    parser.add_argument("--runtime", help="local JSON route export (items list) or OpenAPI document; never fetched")
    parser.add_argument("--har", action="append", default=[], metavar="FILE",
                        help="captured traffic (HAR file, or a folder of them) to add as observed entry points; "
                             "the HAR files of the project's runs (.clickthrough/runs/) are always read")
    parser.add_argument("--host", action="append", default=[],
                        help="a host (name[:port]) of the product in the traffic; default: the hosts that served pages, else those of "
                             "this machine; recorded in the traffic section so the staleness check makes the same choice")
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
    for path in args.har:
        if not os.path.exists(path):
            parser.error(f"no such HAR file or folder: {path}")
    # Entry points seen in captured traffic, next to the static scan (docs/api-from-traffic.md). Imported here:
    # the tools that load this file for scan() alone (ct-applicable.py, ct-approve.py) do not need it.
    import ct_traffic
    observed = ct_traffic.observe(root, args.har, hosts=args.host)
    traffic = None
    if observed["files"] or observed["problems"]:
        traffic = ct_traffic.summary(observed, items)
        items.extend(ct_traffic.inventory_items(observed))
        diagnostics.extend(observed["problems"])
    # A stable order: two scans of the same tree give byte-identical output.
    items.sort(key=lambda i: (i["kind"], i["what"], i["where"], i.get("source", ""), bool(i.get("test"))))
    line_of = lambda path: int(path.rpartition(":")[2]) if file_part(path) != path else 0
    diagnostics = sorted({(d["path"], d["reason"]) for d in diagnostics},
                         key=lambda d: (file_part(d[0]), line_of(d[0]), d[1]))
    diagnostics = [{"path": path, "reason": reason} for path, reason in diagnostics]
    items_sha256, items_count = items_digest(items, diagnostics)
    if args.json:
        text = json.dumps({"version": 2, **identity(root), "scanner_sha256": scanner_sha256(),
                           "items_sha256": items_sha256, "items_count": items_count,
                           "items": items, "diagnostics": diagnostics, **({"traffic": traffic} if traffic else {}),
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
        if traffic:
            out += traffic_markdown(traffic)
        out += ["", f"## Scan limits requiring review ({len(diagnostics)})"]
        out += [f"- {d['path']}: {d['reason']}" for d in diagnostics[:50]]
        if len(diagnostics) > 50:
            out.append(f"- ... {len(diagnostics) - 50} more (use --json for all)")
        text = "\n".join(out) + "\n"
    # a name that is not valid text (a lone surrogate from a file name or a runtime export) is shown escaped
    text = text.encode("utf-8", "backslashreplace").decode("utf-8")
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text)
        print(f"Wrote {args.out}: {len(items)} items")
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
