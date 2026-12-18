"""Tests for scripts/ct-inventory.py: the code map."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "ct-inventory.py")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
spec = importlib.util.spec_from_file_location("ct_inventory", SCRIPT)
inventory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inventory)


def run(path):
    out = subprocess.run([sys.executable, SCRIPT, path, "--json"], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)["items"]


class TestPaths(unittest.TestCase):
    def test_test_detection(self):
        cases = {
            "src/app/(main)/engineering/tests/page.tsx": False,
            "src/app/api/v1/tests/route.ts": False,
            "tests/lib.test.js": True,
            "tests/helpers.js": True,
            "src/foo/__tests__/x.ts": True,
            "src/foo/bar.spec.tsx": True,
            "pkg/server/handler_test.go": True,
            "app/tests/test_views.py": True,
            "src/main/java/FooTest.java": True,
            "src/ui/x.fixtures.ts": True,
            "e2e/login.spec.ts": True,
            "src/features/x/x.service.ts": False,
            "src/pages/settings/index.tsx": False,
            "Api/Edit.cs": False,
            "Api/Deposit.cs": False,
            "src/main/java/Audit.java": False,
            "src/main/kotlin/Submit.kt": False,
            "src/main/java/Contest.java": False,
            "src/main/scala/Inspec.scala": False,
            "Api/EditTests.CS": True,
            "src/main/java/FooIT.java": True,
            "src/main/java/V2IT.java": True,
            "src/main/kotlin/FooSpec.kt": True,
            "src/main/kotlin/foo_test.kt": True,
            "pages/ab-test.tsx": False,
            "pages/api/user-story.ts": False,
            "src/app/lab/api_spec.tsx": False,
            "app/routes/ab-test.tsx": False,
            "app/models/user_test.rb": True,
            "app/api/x.test.ts": True,
            "pages/__tests__/ab-test.tsx": True,
            "src/lib/button-test.js": True,
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(inventory.is_test_path(path), expected)


class TestSampleApps(unittest.TestCase):
    def test_hard_sample_app(self):
        items = run(os.path.join(ROOT, "sample-app-hard"))
        kinds = lambda k: [i["what"] for i in items if i["kind"] == k]
        # 29 plus PUT and DELETE /api/canned/:id, whose method is checked inside the path's block
        self.assertEqual(len(kinds("route")), 31)
        self.assertIn("DELETE /api/canned/(d+)$", kinds("route"))
        self.assertEqual(sorted(kinds("mcp_tool")),
                         sorted(["list_tickets", "get_ticket", "create_ticket", "add_reply", "set_status", "assign_ticket"]))
        self.assertEqual(len(kinds("page")), 16)
        self.assertGreater(len(kinds("email")), 5)


class TestFrameworks(unittest.TestCase):
    FILES = {
        "src/app/(group)/projects/page.tsx": "export default function P() {}\n",
        "src/app/(main)/engineering/tests/page.tsx": "export default function T() {}\n",
        "src/app/api/v1/items/route.ts": "export async function GET() {}\nexport async function POST() {}\n",
        "server/express.js": "const app = express();\nconst router = express.Router();\napp.get('/health', h)\nrouter.post('/api/orders', h)\napp.use(router)\n",
        "py/app.py": ("from flask import Flask\napp = Flask(__name__)\n"
                      "@app.route('/login', methods=['POST'])\ndef login(): pass\n@app.get('/items')\ndef items(): pass\n"),
        "go/main.go": 'http.HandleFunc("/ping", ping)\n',
        "cli/cli.py": "sub.add_parser('export')\n",
        "jobs/worker.ts": "cron.schedule('0 * * * *', run)\n",
        "mail/send.ts": "await resend.emails.send({to})\n",
        "src/app/x/x.test.ts": "const app = express();\napp.get('/should-not-count', h)\n",
    }

    def test_detects_common_frameworks(self):
        with tempfile.TemporaryDirectory() as tmp:
            for rel, text in self.FILES.items():
                path = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as handle:
                    handle.write(text)
            items = run(tmp)
            what = {(i["kind"], i["what"]) for i in items}
            for expected in [("page", "/projects"), ("page", "/engineering/tests"),
                             ("route", "GET /api/v1/items"), ("route", "POST /api/v1/items"),
                             ("route", "GET /health"), ("route", "POST /api/orders"),
                             ("route", "POST /login"), ("route", "GET /items"), ("route", "ANY /ping"),
                             ("cli", "export")]:
                with self.subTest(expected=expected):
                    self.assertIn(expected, what)
            self.assertTrue(any(i["kind"] == "job" for i in items))
            self.assertTrue(any(i["kind"] == "email" for i in items))
            self.assertNotIn(("route", "GET /should-not-count"), what)


class TestDiscoveryGaps(unittest.TestCase):
    def test_previously_missed_entry_points(self):
        fixtures = {'src/pages/index.astro': '<h1>Home</h1>',
                    'src/routes/+page.svelte': '<h1>Home</h1>',
                    'src/pages/api/orders.ts': 'export default function handler(req, res) {}',
                    'server/api.py': 'from fastapi import FastAPI\napp = FastAPI()\n@app.post(\n    "/orders"\n)\ndef orders(): pass\n',
                    'crontab': '* * * * * /app/report\n'}
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in fixtures.items():
                path = os.path.join(tmp, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'w') as stream:
                    stream.write(text)
            items = run(tmp)
            for name in fixtures:
                self.assertTrue(any(i['where'].split(':')[0] == name for i in items), name)

    def test_runtime_schema_and_limits_are_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, 'api.json'), 'w') as stream:
                json.dump({'openapi': '3.0.0', 'paths': {'/mounted/orders': {'post': {}}}}, stream)
            out = subprocess.run([sys.executable, SCRIPT, tmp, '--json', '--runtime', os.path.join(tmp, 'api.json')], capture_output=True, text=True, check=True)
            data = json.loads(out.stdout)
            self.assertTrue(any(i['what'] == 'POST /mounted/orders' and i['source'] == 'runtime' for i in data['items']))
            self.assertTrue(data['diagnostics'])
            self.assertIn('product_sha256', data)
            self.assertNotIn('root', data)


def build(tmp, files):
    for rel, text in files.items():
        path = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)


def scan_project(files):
    """(set of (kind, what), diagnostics) for a small fixture project."""
    with tempfile.TemporaryDirectory() as tmp:
        build(tmp, files)
        out = subprocess.run([sys.executable, SCRIPT, tmp, "--json"], capture_output=True, text=True, check=True)
        data = json.loads(out.stdout)
        notes = [d for d in data["diagnostics"] if "could not determine" in d["reason"]]
        return {(i["kind"], i["what"]) for i in data["items"]}, notes


def pages(items):
    return {what for kind, what in items if kind == "page" and what != "/index.html"}


def package(*deps):
    return json.dumps({"dependencies": {d: "1.0.0" for d in deps}})


class TestDecoratorJobs(unittest.TestCase):
    def test_a_job_declared_by_a_decorator_is_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "tasks.py"), "w") as handle:
                handle.write("@shared_task\ndef a():\n    pass\n\n@app.task(bind=True)\ndef b(self):\n    pass\n"
                             "@celery.task\ndef c():\n    pass\n@periodic_task(run_every=60)\ndef d():\n    pass\n")
            with open(os.path.join(tmp, "Jobs.java"), "w") as handle:
                handle.write("class Jobs {\n  @Scheduled(fixedRate = 1)\n  public void purge() {}\n}\n")
            jobs = [i["where"] for i in run(tmp) if i["kind"] == "job"]
        self.assertEqual(sorted(jobs), ["Jobs.java:2", "tasks.py:1", "tasks.py:11", "tasks.py:5", "tasks.py:8"])


class TestNamesThatOnlyLookLikeTests(unittest.TestCase):
    def test_their_entry_points_are_listed(self):
        controller = ("[ApiController]\npublic class DController : ControllerBase {\n  [HttpPost(\"/%s\")]\n"
                      "  public IActionResult Send() => Ok();\n}\n")
        with tempfile.TemporaryDirectory() as tmp:
            for rel, text in (("Api/Edit.cs", controller % "edit"), ("Api/Deposit.cs", controller % "deposit"),
                              ("pages/ab-test.tsx", "export default function P() {}\n")):
                path = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as handle:
                    handle.write(text)
            what = sorted(i["what"] for i in run(tmp))
        self.assertEqual(what, ["/ab-test", "POST /deposit", "POST /edit"])


class TestRegexLiterals(unittest.TestCase):
    ROUTES = "app.get('/hello', h)\napp.delete('/users/:id', h)\n"

    def test_a_regex_that_looks_like_a_comment_hides_no_later_route(self):
        for line in (r"const trim = s => s.replace(/\/*$/, '')", r"url = path.replace(/^\/*/, '/')",
                     r"if (!/[/*]/.test(p)) { }", r"const t = s => /`/.test(s)", "function f(s) { return /\\/*x/.test(s) }",
                     "const never = 'closed' /* unterminated", "if (ok) /\\/*$/.test(s)"):
            with self.subTest(line=line):
                text = inventory.blank_comments(line + "\n" + self.ROUTES + "/* last */\n", regex=True)
                self.assertEqual([what for what, _ in inventory.js_items("const app = express()\n" + text)[0]],
                                 ["GET /hello", "DELETE /users/:id"])

    def test_comments_after_a_division_or_a_jsx_tag_are_still_blanked(self):
        for line in ("a = b / 2 // gone", "i++ / 2 // gone", "n = (a) / 2 /* gone */", "x! / 2 // gone",
                     "<A {...p} /> {/* gone */} </A>", "<A n={1}\n/> {/* gone */}", "<p>{a} / {b}</p> {/* gone */}",
                     r"const u = /https?:\/\//; keep() // gone", "return n / 2 // gone"):
            with self.subTest(line=line):
                text = inventory.blank_comments(line, regex=True)
                self.assertNotIn("gone", text)
                self.assertEqual(text.count("keep()"), line.count("keep()"))

    def test_the_scan_lists_the_routes_after_the_regex(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "server.js"), "w") as handle:
                handle.write("const app = express()\nconst trim = s => s.replace(/\\/*$/, '')\n" + self.ROUTES)
            self.assertEqual([i["what"] for i in run(tmp) if i["kind"] == "route"], ["DELETE /users/:id", "GET /hello"])

    def test_an_undecided_comment_is_a_scan_limit_and_hides_no_later_route(self):
        # Audit items 4, 55: when it cannot tell where a "/*" comment ends, the scan says so and reads on.
        for first in ("const never = 'closed' /* unterminated\n", "const never = 'closed' /* never closed at all\n",
                      "f(ok) /\\/*$/.test(s)\n"):
            last = "" if "at all" in first else "/* last */\n"
            with self.subTest(first=first):
                items, notes = scan_project({"server.js": "const app = express()\n" + first + self.ROUTES + last})
                self.assertEqual({what for kind, what in items if kind == "route"}, {"GET /hello", "DELETE /users/:id"})
                self.assertEqual([n["path"] for n in notes], ["server.js:2"], notes)
                self.assertIn("only the rest of this line", notes[0]["reason"])

    def test_an_ordinary_block_comment_is_blanked_without_a_scan_limit(self):
        text = ("const app = express()\n/**\n * Serves /static/* files.\n * app.get('/old', h)\n */\n"
                "/* app.post('/gone', h)\n */\n" + self.ROUTES + "x = 1 /* a */ /* b */\n")
        notes = []
        masked = inventory.blank_comments(text, regex=True, notes=notes)
        self.assertEqual(notes, [])
        self.assertEqual([what for what, _ in inventory.js_items(masked)[0]], ["GET /hello", "DELETE /users/:id"])
        self.assertEqual(masked.count("\n"), text.count("\n"))


def scan_routes(files):
    """([(route, file:line)], [(file:line, reason)]) of a small fixture project, diagnostics of every kind."""
    with tempfile.TemporaryDirectory() as tmp:
        build(tmp, files)
        out = subprocess.run([sys.executable, SCRIPT, tmp, "--json"], capture_output=True, text=True, check=True)
        data = json.loads(out.stdout)
    routes = sorted((i["what"], i["where"]) for i in data["items"] if i["kind"] == "route")
    return routes, [(d["path"], d["reason"]) for d in data["diagnostics"]]


class TestJsLexer(unittest.TestCase):
    """Owner report: JavaScript comments are found by a lexer, not by a pattern that a regular expression,
    a template literal, JSX text or a TypeScript type assertion can fool."""
    EXPRESS = "const express = require('express');\nconst app = express();\n"
    HONO = "import { Hono } from 'hono'\nconst app = new Hono()\n"

    def test_the_reported_express_app_lists_both_routes(self):
        routes, notes = scan_routes({"server.js": self.EXPRESS + "app.get(/^\\/a\\/\\d+$/, h);\nconst re = /\\/\\*/;\n"
                                     "app.get('/users', list);\napp.post('/orders', create);\n"})
        self.assertEqual(routes, [("GET /users", "server.js:5"), ("POST /orders", "server.js:6")])
        self.assertEqual(notes, [("server.js:3", "could not determine: route path is computed")])

    def test_jsx_text_opens_no_comment(self):
        # A Hono app that renders JSX: "/*" and "//" in element text are text.
        routes, notes = scan_routes({"src/index.tsx": self.HONO +
                                     "app.get('/', (c) => c.html(<p>Match all with /*</p>))\n"
                                     "app.get('/health', (c) => c.text('ok'))\n"
                                     "app.get('/docs', (c) => c.html(<a href=\"/d\">https://example.com/docs</a>)); app.get('/v', h)\n"
                                     "app.get('/end', (c) => c.html(<p>*/ and {/* app.get('/dead', h) */}</p>))\n"})
        self.assertEqual(routes, [("GET /", "src/index.tsx:3"), ("GET /docs", "src/index.tsx:5"),
                                  ("GET /end", "src/index.tsx:6"), ("GET /health", "src/index.tsx:4"),
                                  ("GET /v", "src/index.tsx:5")])
        self.assertEqual(notes, [])

    def test_template_literals_with_nested_code_and_regex_after_a_condition(self):
        routes, notes = scan_routes({"server.js": self.EXPRESS +
                                     "const s = `x ${ '}' + `/*` } ${a ? `${b}` : '`'} y`;\n"
                                     "app.get('/a', h);\n"
                                     "if (ok) /\\/*$/.test(s);\n"
                                     "while (m) /[/*]/g.exec(s); const half = total / 2; /* note */\n"
                                     "app.get('/b', h);\n"})
        self.assertEqual(routes, [("GET /a", "server.js:4"), ("GET /b", "server.js:7")])
        self.assertEqual(notes, [])

    def test_typescript_assertions_generics_and_decorators(self):
        routes, notes = scan_routes({
            "server.ts": "import express from 'express';\nconst app = express();\n"
                         "const r = <RegExp>/\\/*/;\nconst m = new Map<string, RegExp>([['k', /\\/*/]]);\n"
                         "@Validate(/\\/*/)\nclass A { f = (x: number) => x! / 2 /* half */ }\n"
                         "app.get('/a', h);\nconst v = f<number>(a) / g<number>(b) /* r */;\napp.get('/b', h);\n",
            "client.tsx": "import express from 'express';\nconst app = express();\n"
                          "const id = <T,>(x: T) => /\\/*/.test(String(x));\napp.get('/c', h);\n"})
        self.assertEqual(routes, [("GET /a", "server.ts:7"), ("GET /b", "server.ts:9"), ("GET /c", "client.tsx:4")])
        self.assertEqual(notes, [])

    # A regular expression whose "/*", quote or backtick would open a comment, string or template literal if the
    # "/" before it were read as a division, followed by a live route and a later inline comment.
    TAIL = "/[/*]/.test(s)\napp.get('/a', h);\nconst n = 1; /* note */\napp.get('/b', h);\n"

    def test_a_function_body_after_a_return_type_is_a_block(self):
        # Review of the lexer: `{` after `: void` or `: Promise<T>` was read as an object literal, so the
        # regular expression after the body was read as a division and /a vanished without a diagnostic.
        for name, head in {"void": "function f(): void {}\n",
                           "generic": "async function f(): Promise<Map<string, T[]>> { return m }\n",
                           "predicate": "class A { m(x: unknown): x is Foo { return true } }\n",
                           "type literal": "function f(): { a: number } { return { a: 1 } }\n",
                           "class heritage": "class B<T> extends C<T> implements D<T> {\n}\n"}.items():
            with self.subTest(head=name):
                routes, notes = scan_routes({"server.ts": "import express from 'express';\nconst app = express();\n"
                                             + head + self.TAIL})
                self.assertEqual([r for r, _ in routes], ["GET /a", "GET /b"])
                self.assertEqual(notes, [])
        # An arrow function's return type is no body, and a ternary's `(a) : {...}` stays an object literal.
        masked = inventory.blank_js_comments("const f = (a): number => a / 2 /* c */\n"
                                             "const o = k ? (a) : { b: 1 } / 2 /* d */\n", [], "ts")
        self.assertNotIn("/* c */", masked)
        self.assertNotIn("/* d */", masked)

    def test_a_block_after_a_label_is_a_block(self):
        # Review of the lexer: `{` after `case 1:`, `default:` or `outer:` was read as an object literal.
        for name, head in {"case": "switch (k) { case 1: { x() }\n", "ternary case": "switch (k) { case a ? 1 : 2: { x() }\n",
                           "default": "switch (k) { default: { x() }\n", "label": "a = b\nouter: { x() }\n"}.items():
            with self.subTest(head=name):
                tail = self.TAIL.replace("\n", " }\n", 1) if "switch" in head else self.TAIL
                routes, notes = scan_routes({"server.js": self.EXPRESS + head + tail})
                self.assertEqual([r for r, _ in routes], ["GET /a", "GET /b"])
                self.assertEqual(notes, [])
        # A backtick in the regular expression opened a template literal that ran over /b.
        routes, notes = scan_routes({"server.js": self.EXPRESS + "switch (k) { case 1: { x() }\n/`/.test(s) }\n"
                                     "const t = `/*`;\napp.get('/b', h)\nconst u = `*/`;\nx // `\n"})
        self.assertEqual(routes, [("GET /b", "server.js:6")])
        self.assertEqual(notes, [])
        # Still an object literal: a property's value, a ternary's branch.
        masked = inventory.blank_js_comments("o = { a: { b: 1 } / 2 /* c */ }\nq = x ? y : { z: 1 } / 2 /* d */\n", [], "js")
        self.assertNotIn("/* c */", masked)
        self.assertNotIn("/* d */", masked)

    def test_a_body_after_a_conditional_return_type_or_a_type_alias_ends_no_value(self):
        # Review round 2 of the lexer: a conditional return type (`T extends U ? X : Y`) hid the body's "{",
        # and a type alias's `{ a: T }` was read as an object literal, so the regular expression on the next
        # line was read as a division and its "/*" blanked both routes with no diagnostic.
        tail = "/[/*]/.test(s);\napp.get('/a', h);\napp.post('/b', h); /* note */\n"
        for name, head in {
                "conditional return type": "function f<T>(x: T): T extends string ? Array<T> : Set<T> {\n"
                                           "  return x as any;\n}\n",
                "nested conditional": "function g<T>(x: T): T extends A ? (T extends B ? 1 : 2) : 3 {\n  return 1\n}\n",
                "type alias": "type X<T> = { a: T }\n",
                "union type alias": "type Y = { a: 1 } | { b: 2 }\n",
                "exported type alias": "export type Z = { a: string };\n"}.items():
            with self.subTest(head=name):
                routes, notes = scan_routes({"app.ts": "import express from 'express';\nconst app = express();\n"
                                             + head + tail})
                self.assertEqual([r for r, _ in routes], ["GET /a", "POST /b"])
                self.assertEqual(notes, [])
        # `type` as a plain name is still a value, and a ternary is still no return type.
        masked = inventory.blank_js_comments("type = { a: 1 } / 2 /* c */\n"
                                             "const o = k ? (a) : { b: 1 } / 2 /* d */\n", [], "ts")
        self.assertNotIn("/* c */", masked)
        self.assertNotIn("/* d */", masked)

    def test_break_and_continue_end_a_statement(self):
        # Review round 2: after `break` or `continue` (and ASI) a "/" starts a regular expression.
        for word in ("break", "continue", "break outer", "continue outer"):
            with self.subTest(word=word):
                routes, notes = scan_routes({"server.js": self.EXPRESS + "outer: for (;;) { " + word +
                                             "\n/[/*]/.test(s) }\napp.get('/a', h);\napp.post('/b', h); /* note */\n"})
                self.assertEqual([r for r, _ in routes], ["GET /a", "POST /b"])
                self.assertEqual(notes, [])
        masked = inventory.blank_js_comments("x.break / 2 /* c */\n", [], "js")
        self.assertNotIn("/* c */", masked)

    def test_for_await_and_export_default_start_a_regular_expression(self):
        for name, body in {"for await": "async function g() { for await (const x of y) /[/*]/.test(x) }\n",
                           "export default": "export default /[/*]/\n"}.items():
            with self.subTest(body=name):
                routes, notes = scan_routes({"server.js": self.EXPRESS + body + self.TAIL[15:]})
                self.assertEqual([r for r, _ in routes], ["GET /a", "GET /b"])
                self.assertEqual(notes, [])

    def test_commented_out_routes_stay_out(self):
        routes, notes = scan_routes({"server.js": self.EXPRESS +
                                     "// app.get('/dead1', h);\n/* app.get('/dead2', h); */\n"
                                     "/**\n * Example:\n *   /* a nested opener\n *   app.get('/dead3', h)\n */\n"
                                     "/*\n Serves /static/*\n app.get('/dead4', h)\n */\n"
                                     "app.get('/live', h); // app.get('/dead5', h)\n"})
        self.assertEqual(routes, [("GET /live", "server.js:14")])
        self.assertEqual(notes, [])

    def test_what_cannot_be_read_is_reported_and_the_rest_is_read(self):
        cases = {
            "server.js": ("app.get('/a', h);\nconst s = `never closed;\napp.get('/b', h);\n",
                          "server.js:4", 'where the template literal that this "`" opens ends'),
            "view.jsx": ("app.get('/a', h);\nconst el = <div>\napp.get('/b', h);\n",
                         "view.jsx:4", 'whether this "<" starts a JSX element: it never ends'),
            "x.js": ("app.get('/a', h);\nx = f(ok) /\\/*$/.test(s)\napp.get('/b', h);\n",
                     "x.js:4", 'whether this "/" starts a regular expression or a comment'),
            "y.js": ("app.get('/a', h);\n/* never closed\napp.get('/b', h);\n",
                     "y.js:4", 'where the comment that this "/*" opens ends: it is never closed'),
        }
        for name, (body, where, why) in cases.items():
            with self.subTest(file=name):
                routes, notes = scan_routes({name: self.EXPRESS + body})
                self.assertEqual(routes, [("GET /a", f"{name}:3"), ("GET /b", f"{name}:5")])
                self.assertEqual([path for path, _ in notes], [where], notes)
                self.assertIn(why, notes[0][1])
                self.assertTrue(notes[0][1].startswith("could not determine: "))

    def test_offsets_and_lines_are_kept(self):
        text = ("const a = /\\/*'(/g; // c\nconst t = `${`x /* y`}` /* z\n */\n"
                "const el = <p>Don't /* </p>; s = 'q' /* w */\n#x\n")
        masked = inventory.blank_js_comments(text, [], "js")
        self.assertEqual(len(masked), len(text))
        self.assertEqual(masked.count("\n"), text.count("\n"))
        self.assertNotIn("// c", masked)
        self.assertNotIn("/* z", masked)
        self.assertNotIn("/* w", masked)
        self.assertIn("`${`x /* y`}`", masked)  # template text is kept
        self.assertIn("<p>Don_t /* </p>", masked)  # JSX text is kept, its quote masked

    def test_line_separators_end_a_line_comment(self):
        # Last-round review of the lexer: U+2028 and U+2029 end a line in JavaScript, so a "//" comment stops at
        # them; reading the comment to "\n" hid the route after one with no diagnostic. Line numbers count "\n"
        # only (docs/applicability.md), so the route keeps the number of its physical line.
        for sep in ("\u2028", "\u2029"):
            for name in ("server.js", "server.ts"):
                with self.subTest(sep=hex(ord(sep)), file=name), tempfile.TemporaryDirectory() as tmp:
                    with open(os.path.join(tmp, name), "w", encoding="utf-8", newline="") as handle:
                        handle.write(self.EXPRESS + "app.get('/one', h)\n// app.get('/dead', h) note" + sep
                                     + 'app.get("/ls", h)\nconst r = /a' + sep + "app.get('/r', h)\n"
                                     "const s = 'x" + sep + "y'; app.get('/s', h) // " + sep + "\napp.get('/two', h)\n")
                    data = json.loads(subprocess.run([sys.executable, SCRIPT, tmp, "--json"], capture_output=True,
                                                     text=True, check=True).stdout)
                    routes = sorted((i["what"], i["where"]) for i in data["items"] if i["kind"] == "route")
                    self.assertEqual(routes, [("GET /ls", f"{name}:4"), ("GET /one", f"{name}:3"),
                                              ("GET /r", f"{name}:5"), ("GET /s", f"{name}:6"),
                                              ("GET /two", f"{name}:7")])
                    # The regular expression ends at the separator without closing: said, and read as a division.
                    self.assertEqual([(d["path"], d["reason"]) for d in data["diagnostics"]],
                                     [(f"{name}:5", "could not determine: whether this \"/\" starts a regular "
                                       "expression: it does not close on its line; it is read as a division")])

    def test_carriage_returns_end_a_line_comment(self):
        # A file is read with "\r\n" and "\r" as "\n"; text given to the lexer as it is ends a comment there too.
        for sep in ("\r", "\r\n", "\u2028", "\u2029"):
            with self.subTest(sep=repr(sep)):
                text = "// note" + sep + "app.get('/x', h) /* c */" + sep + "s = 'a\u2028b' // d\n"
                masked = inventory.blank_js_comments(text, [], "js")
                self.assertEqual(len(masked), len(text))
                self.assertIn("app.get('/x', h)", masked)
                self.assertNotIn("note", masked)
                self.assertNotIn("/* c */", masked)
                self.assertNotIn("// d", masked)
                self.assertIn("s = 'a\u2028b'", masked)  # a string may hold U+2028
        routes, notes = scan_routes({"server.js": self.EXPRESS.replace("\n", "\r\n") + "// note\rapp.get('/a', h)\r\n"
                                     "// x\r\napp.get('/b', h)\n"})
        self.assertEqual(routes, [("GET /a", "server.js:4"), ("GET /b", "server.js:6")])
        self.assertEqual(notes, [])

    def test_vue_and_svelte_scripts_are_read_and_their_markup_is_left_alone(self):
        routes, notes = scan_routes({
            "src/router.vue": "<template>\n  <p>Don't use // here</p>\n</template>\n<script lang=\"ts\">\n"
                              "import express from 'express';\nconst app = express();\n"
                              "const r = <RegExp>/\\/*/;\n// app.get('/dead', h)\napp.get('/v', h);\n</script>\n"})
        self.assertEqual(notes, [])
        self.assertEqual(blank := inventory.blank_sfc_comments("<p>a // b</p><script>x // c\n</script>"),
                         "<p>a // b</p><script>x     \n</script>", blank)

    def test_go_and_csharp_comments_are_read_as_before(self):
        routes, notes = scan_routes({
            "main.go": "package main\nimport \"net/http\"\nfunc main() {\n  s := `/*`\n  r := '/'\n"
                       "  // http.HandleFunc(\"/dead\", h)\n  http.HandleFunc(\"/a\", h)\n  /* c */ http.HandleFunc(\"/b\", h)\n}\n",
            "Api/Paths.cs": "[ApiController]\npublic class PathsController : ControllerBase {\n  string d = @\"C:\\data\\\";\n"
                            "  // [HttpGet(\"/dead\")]\n  [HttpGet(\"/c\")]\n  public IActionResult C() => Ok();\n}\n"})
        self.assertEqual([r for r, _ in routes], ["ANY /a", "ANY /b", "GET /c"])
        self.assertEqual(notes, [])


class TestClientRouters(unittest.TestCase):
    def test_react_router_jsx_nested_routes(self):
        items, notes = scan_project({
            "package.json": package("react-router-dom"),
            "index.html": "<div id=root></div>",
            "src/App.tsx": (
                "import { Routes, Route } from 'react-router-dom';\n"
                "export const App = () => (\n"
                "  <Routes>\n"
                "    <Route path=\"/\" element={<Home />} />\n"
                "    {/* <Route path=\"/old\" element={<Old />} /> */}\n"
                "    <Route path=\"/projects\" element={<Layout title=\"Don't\" />}>\n"
                "      <Route index element={<List />} />\n"
                "      <Route path=\":id\" element={<Detail />} />\n"
                "    </Route>\n"
                "    <Route element={<Shell />}>\n"
                "      <Route path=\"/login\" element={<Login />} />\n"
                "    </Route>\n"
                "    <Route path=\"*\" element={<NotFound />} />\n"
                "  </Routes>\n"
                ");\n")})
        self.assertEqual(pages(items), {"/", "/projects", "/projects/:id", "/login", "/*"})
        self.assertIn(("page", "/index.html"), items)  # the Vite entry page is still listed
        self.assertEqual(notes, [])

    def test_react_router_object_routes(self):
        items, _ = scan_project({"src/router.tsx": (
            "import { createBrowserRouter } from 'react-router-dom';\n"
            "export const router = createBrowserRouter([\n"
            "  { path: '/', element: <Root />, children: [\n"
            "    { index: true, element: <Home /> },\n"
            "    { path: 'settings', element: <Settings />, children: [{ path: 'billing', element: <Billing /> }] },\n"
            "  ] },\n"
            "  { path: '/about', Component: About },\n"
            "  { path: '/old', redirectTo: '/about' },\n"
            "]);\n")})
        self.assertEqual(pages(items), {"/", "/settings", "/settings/billing", "/about"})

    def test_tanstack_code_routes(self):
        items, notes = scan_project({"src/routes.tsx": (
            "import { createRootRoute, createRoute } from '@tanstack/react-router';\n"
            "const rootRoute = createRootRoute({ component: Root });\n"
            "const indexRoute = createRoute({ getParentRoute: () => rootRoute, path: '/', component: Home });\n"
            "const postsRoute = createRoute({ getParentRoute: () => rootRoute, path: 'posts', component: Posts });\n"
            "const postRoute = createRoute({ getParentRoute: () => postsRoute, path: '$postId', component: Post });\n"
            "const lostRoute = createRoute({ getParentRoute: () => elsewhere, path: 'lost', component: Lost });\n")})
        self.assertEqual(pages(items), {"/", "/posts", "/posts/:postId"})
        self.assertTrue(any("could not determine" in n["reason"] and n["path"].endswith(":6") for n in notes), notes)

    def test_vue_router(self):
        items, _ = scan_project({"src/router/index.js": (
            "import { createRouter, createWebHistory } from 'vue-router'\n"
            "const routes = [\n"
            "  { path: '/', name: 'home', component: Home },\n"
            "  { path: '/users/:id', component: () => import('./User.vue'), children: [\n"
            "    { path: 'posts', component: UserPosts },\n"
            "    { path: '/standalone', component: Standalone },\n"
            "  ] },\n"
            "  { path: '/go', redirect: '/' },\n"
            "]\n"
            "export default createRouter({ history: createWebHistory(), routes })\n")})
        self.assertEqual(pages(items), {"/", "/users/:id", "/users/:id/posts", "/standalone"})

    def test_angular_routes_and_lazy_children(self):
        items, notes = scan_project({
            "src/app/app.routes.ts": (
                "import { Routes } from '@angular/router';\n"
                "export const routes: Routes = [\n"
                "  { path: '', component: HomeComponent },\n"
                "  { path: 'about', loadComponent: () => import('./about').then(m => m.About) },\n"
                "  { path: 'admin', loadChildren: () => import('./admin/admin.routes').then(m => m.ROUTES) },\n"
                "  { path: 'legacy', redirectTo: 'about', pathMatch: 'full' },\n"
                "];\n"),
            "src/app/admin/admin.routes.ts": (
                "import { Routes } from '@angular/router';\n"
                "export const ROUTES: Routes = [{ path: 'users', component: UsersComponent }];\n"),
        })
        self.assertEqual(pages(items), {"/", "/about"})  # /users would be wrong without the /admin prefix
        reasons = " ".join(n["path"] + n["reason"] for n in notes)
        self.assertIn("admin.routes.ts", reasons)
        self.assertIn("could not determine", reasons)

    def test_angular_module_routes_mounted_elsewhere_are_not_listed(self):
        items, notes = scan_project({
            "src/app/shop/shop-routing.module.ts": (
                "import { RouterModule, Routes } from '@angular/router';\n"
                "const routes: Routes = [{ path: 'cart', component: CartComponent }];\n"
                "export class ShopRoutingModule { static x = RouterModule.forChild(routes); }\n"),
            "src/app/app.routes.spec.ts": (
                "import { Routes } from '@angular/router';\n"
                "export const r: Routes = [{ path: 'only-in-tests', component: T }];\n"),
        })
        self.assertEqual(pages(items), set())
        self.assertTrue(any(n["path"].endswith("shop-routing.module.ts") for n in notes), notes)

    def test_remix_flat_file_routes(self):
        items, _ = scan_project({
            "package.json": package("@remix-run/react"),
            "app/root.tsx": "export default function Root() {}\n",
            "app/routes/_index.tsx": "export default function Home() {}\n",
            "app/routes/projects.$id.tsx": ("export async function loader() {}\nexport async function action() {}\n"
                                            "export default function P() {}\n"),
            "app/routes/projects._index.tsx": "export default function L() {}\n",
            "app/routes/_auth.login.tsx": "export default function Login() {}\n",
            "app/routes/_layout.tsx": "export default function Layout() {}\nexport async function loader() {}\n",
            "app/routes/api.ping.ts": "export async function loader() {}\n",
            "app/routes/files.$.tsx": "export default function F() {}\n",
            "app/routes/settings_.profile.tsx": "export default function S() {}\n",
            "app/routes/($lang).about.tsx": "export default function A() {}\n",
            "app/routes/sitemap[.]xml.ts": "export async function loader() {}\n",
            "app/routes/account/route.tsx": "export default function Acc() {}\n",
            "app/routes/account/helpers.ts": "export const helper = 1\n",
        })
        self.assertEqual(pages(items), {"/", "/projects/:id", "/projects", "/login", "/files/*", "/settings/profile",
                                        "/:lang?/about", "/account"})
        routes = {w for k, w in items if k == "route"}
        self.assertEqual(routes, {"GET /projects/:id", "POST /projects/:id", "GET /api/ping", "GET /sitemap.xml"})

    def test_react_router_v7_explicit_routes_are_not_guessed(self):
        items, notes = scan_project({
            "package.json": package("@react-router/dev"),
            "app/routes.ts": "export default [index('./home.tsx'), route('about', './about.tsx')];\n",
            "app/routes/about.tsx": "export default function A() {}\n",
        })
        self.assertEqual(pages(items), set())
        self.assertTrue(any(n["path"] == "app/routes.ts" and "could not determine" in n["reason"] for n in notes), notes)

    def test_react_router_v7_flat_routes_helper(self):
        items, notes = scan_project({
            "package.json": package("@react-router/dev"),
            "app/routes.ts": "import { flatRoutes } from '@react-router/fs-routes';\nexport default flatRoutes();\n",
            "app/routes/about.tsx": "export default function A() {}\n",
        })
        self.assertEqual(pages(items), {"/about"})
        self.assertEqual(notes, [])

    def test_expo_router_files(self):
        items, _ = scan_project({
            "package.json": package("expo-router"),
            "app/_layout.tsx": "export default function Layout() {}\n",
            "app/(tabs)/index.tsx": "export default function Home() {}\n",
            "app/(tabs)/explore.tsx": "export default function Explore() {}\n",
            "app/projects/[id].tsx": "export default function P() {}\n",
            "app/docs/[...slug].tsx": "export default function D() {}\n",
            "app/+not-found.tsx": "export default function NF() {}\n",
            "app/hello+api.ts": "export function GET() {}\n",
            "app/util.ts": "export const helper = 1\n",
        })
        self.assertEqual(pages(items), {"/", "/explore", "/projects/:id", "/docs/*slug"})

    def test_react_navigation_screens(self):
        items, notes = scan_project({"src/Nav.tsx": (
            "import { createNativeStackNavigator } from '@react-navigation/native-stack';\n"
            "const Stack = createNativeStackNavigator();\n"
            "export const Nav = () => (\n"
            "  <Stack.Navigator>\n"
            "    <Stack.Screen name=\"Home\" component={Home} />\n"
            "    <Stack.Screen name={'Profile'} component={Profile} options={{ title: 'x' }} />\n"
            "    {screens.map((s) => <Stack.Screen name={s.name} component={s.component} />)}\n"
            "  </Stack.Navigator>\n"
            ");\n")})
        self.assertEqual(pages(items), {"screen Home", "screen Profile"})
        self.assertTrue(any(n["path"].endswith(":7") and "could not determine" in n["reason"] for n in notes), notes)

    def test_computed_routes_are_reported_not_guessed(self):
        items, notes = scan_project({"src/routes.tsx": (
            "import { Route, Routes } from 'react-router-dom';\n"
            "const base = '/app';\n"
            "export const A = () => <Routes>{pages.map((p) => <Route path={p.path} element={p.el} />)}</Routes>;\n"
            "export const table = [{ path: base + '/x', element: <X /> }, { path: '/ok', element: <Ok /> }];\n")})
        self.assertEqual(pages(items), {"/ok"})
        lines = {n["path"] for n in notes}
        self.assertEqual(lines, {"src/routes.tsx:3", "src/routes.tsx:4"})

    def test_router_without_a_static_table_is_reported(self):
        items, notes = scan_project({"src/router.ts": (
            "import { createRouter } from 'vue-router'\nimport { routes } from './routes'\n"
            "export default createRouter({ routes })\n")})
        self.assertEqual(pages(items), set())
        self.assertEqual([n["path"] for n in notes], ["src/router.ts:3"])

    def test_no_router_import_no_pages(self):
        items, notes = scan_project({
            "src/config.ts": "export const menu = [{ path: '/x', component: X }, { path: '/y', element: Y }];\n",
            "package.json": package("react"),
            "app/routes/projects.$id.tsx": "export default function P() {}\n",   # not a Remix project
            "src/Nav.tsx": "export const N = () => <Stack.Screen name=\"Home\" component={Home} />;\n",
        })
        self.assertEqual(pages(items), set())
        self.assertEqual(notes, [])


class TestRouteDecoratorsScale(unittest.TestCase):
    def test_route_decorators_replace_only_their_own_files_routes(self):
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        from _support import scaled
        files = 8000
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(files):
                folder = os.path.join(tmp, "api", "m%03d" % (i // 100))
                os.makedirs(folder, exist_ok=True)
                with open(os.path.join(folder, "h%05d.py" % i), "w", encoding="utf-8") as handle:
                    handle.write('from flask import Blueprint\nbp = Blueprint("b", __name__)\n' + "".join(
                        '@bp.get("/x%d/%d")\ndef h%d():\n    pass\n' % (i, k, k) for k in range(3)))
            try:
                out = subprocess.run([sys.executable, SCRIPT, tmp, "--json"], capture_output=True, text=True,
                                     check=True, timeout=scaled(15))
            except subprocess.TimeoutExpired:
                self.fail("the code map took over %g seconds on %d small files" % (scaled(15), files))
        routes = [i for i in json.loads(out.stdout)["items"] if i["kind"] == "route"]
        self.assertEqual(len(routes), files * 3)   # each decorator once: the regex finding it replaced is gone
        # A blueprint nothing registers has an unresolved prefix; the path itself is kept.
        self.assertTrue(any(r["what"].startswith("GET ") and r["what"].endswith("/x7/2") for r in routes))

    def test_a_state_keeps_what_an_earlier_call_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, {"a.py": "import requests\nrequests.get('https://x.example')\n"})
            state = {}
            first = inventory.scan(tmp, [], state)
            self.assertIs(state["found"], first)
            self.assertTrue(first)

    def test_a_joining_step_that_stops_can_be_skipped_and_the_rest_runs_once(self):
        files = {"app.py": "from flask import Flask\napp = Flask(__name__)\n@app.get('/a')\ndef a():\n    pass\n",
                 "web/main.jsx": ("import { Route } from 'react-router-dom';\n"
                                  "export const r = <Route path=\"/home\" element={<Home />} />;\n"),
                 # Item kinds found per file without a joining step: a second call reads these files again.
                 "package.json": package("next", "react", "react-router-dom"),
                 "app/dash/page.tsx": "export default function D() {}\n",
                 "pages/about.tsx": "export default function A() {}\n",
                 "pages/api/hello.ts": "export default function handler(req, res) {}\n",
                 "public/index.html": "<div id=root></div>\n",
                 "crontab": "# nightly\n0 3 * * * /usr/bin/backup\n@daily /usr/bin/rotate\n",
                 "vercel.json": json.dumps({"crons": [{"path": "/api/a", "schedule": "0 1 * * *"},
                                                      {"path": "/api/b", "schedule": "0 2 * * *"}]})}
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, files)
            whole = inventory.scan(tmp, [])
            state, calls = {}, []

            def step(phase):
                calls.append(phase)
                if phase == "client routes" and calls.count(phase) == 1:
                    raise TimeoutError(phase)
            with self.assertRaises(TimeoutError):
                inventory.scan(tmp, [], state, step)
            state["skip"].add("client routes")   # what ct-applicable does after a step times out
            items = inventory.scan(tmp, [], state, step)
        self.assertEqual(calls.count("python routes"), 1)   # a finished step is not run again
        self.assertEqual(calls.count("client routes"), 1)   # skipped once it had stopped
        self.assertIn("aspnet routes", calls)
        routes = [(i["kind"], i["what"]) for i in items]
        self.assertEqual(len(routes), len(set(routes)), routes)   # nothing counted twice
        self.assertIn(("route", "GET /a"), routes)
        self.assertIn(("page", "/home"), {(i["kind"], i["what"]) for i in whole})
        self.assertNotIn(("page", "/home"), routes)
        kinds = {("page", "/dash"), ("page", "/about"), ("page", "/index.html"), ("route", "ANY /api/hello"),
                 ("job", "0 3 * * * /usr/bin/backup"), ("job", "@daily /usr/bin/rotate"),
                 ("job", "cron 0 1 * * * /api/a"), ("job", "cron 0 2 * * * /api/b")}
        self.assertLessEqual(kinds, {(i["kind"], i["what"]) for i in whole})
        self.assertLessEqual(kinds, set(routes))
        # Apart from the skipped step's page, the resumed call found exactly what one plain call finds.
        key = lambda i: (i["kind"], i["what"], i["where"])   # noqa: E731
        self.assertEqual(sorted(map(key, items)), sorted(key(i) for i in whole if i["what"] != "/home"))


class TestOtherProjectsUnchanged(unittest.TestCase):
    def test_project_without_these_frameworks_is_pinned(self):
        """Pins the inventory a project with none of the client-router frameworks had before they were supported."""
        files = {
            "package.json": package("express", "next"),
            "server/express.js": ("const app = express();\nconst router = express.Router();\n"
                                  "app.get('/health', h)\nrouter.post('/api/orders', h)\nconst base = { path: '/z', component: Z }\napp.use(router)\n"),
            "src/app/projects/page.tsx": "export default function P() {}\n",
            "src/pages/about.tsx": "export default function A() {}\n",
            "src/routes/+page.svelte": "<h1>Home</h1>",
            "public/index.html": "<div id=root></div>",
            "app/routes/x.tsx": "export default function X() {}\n",
            "py/app.py": "from flask import Flask\napp = Flask(__name__)\n@app.route('/login', methods=['POST'])\ndef login(): pass\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, files)
            data = json.loads(subprocess.run([sys.executable, SCRIPT, tmp, "--json"], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(sorted((i["kind"], i["what"], i["where"]) for i in data["items"]), [
            ("page", "/", "src/routes/+page.svelte:1"),
            ("page", "/about", "src/pages/about.tsx:1"),
            ("page", "/index.html", "public/index.html:1"),
            ("page", "/projects", "src/app/projects/page.tsx:1"),
            ("route", "GET /health", "server/express.js:3"),
            ("route", "POST /api/orders", "server/express.js:4"),
            ("route", "POST /login", "py/app.py:3"),
        ])
        self.assertEqual(data["diagnostics"], [])


class TestApiSurfaces(unittest.TestCase):
    def test_graphql_sdl_file(self):
        items, _ = scan_project({"schema.graphql": (
            '# the schema\ntype Query {\n  "one user"\n  user(id: ID!, role: Role = ADMIN): User\n  users: [User!]!\n}\n'
            'type Mutation {\n  createUser(name: String!): User @deprecated(reason: "x")\n}\n'
            'extend type Subscription {\n  userAdded: User\n}\ntype User {\n  id: ID!\n}\n')})
        self.assertEqual({w for k, w in items if k == "route"}, {
            "GRAPHQL query user", "GRAPHQL query users", "GRAPHQL mutation createUser", "GRAPHQL subscription userAdded"})

    def test_graphql_gql_file_and_schema_block(self):
        items, _ = scan_project({"api/root.gql": "schema { query: RootQ mutation: RootM }\n"
                                 "type RootQ { me: User }\ntype RootM { logout: Boolean }\ntype Query { ignored: Int }\n"})
        self.assertEqual({w for k, w in items if k == "route"}, {"GRAPHQL query me", "GRAPHQL mutation logout"})

    def test_graphql_tagged_template_and_client_document(self):
        items, _ = scan_project({"src/typedefs.ts": (
            "export const typeDefs = gql`\n  type Mutation {\n    createUser(name: String): User\n  }\n`;\n"
            "export const doc = gql`mutation { createUser { id } }`;\n"
            "export const q = gql`query GetUser { user { id } }`;\n")})
        self.assertEqual({w for k, w in items if k == "route"}, {"GRAPHQL mutation createUser"})

    def test_graphql_nestjs_resolver(self):
        items, notes = scan_project({"src/user.resolver.ts": (
            "import { Resolver, Mutation, Query } from '@nestjs/graphql';\n@Resolver()\nexport class R {\n"
            "  @Mutation(() => User)\n  async createUser(@Args('name') name: string) {}\n\n"
            "  @Query(() => Author, { name: 'author' })\n  findOne() {}\n\n"
            "  @Query('posts')\n  getPosts() {}\n\n"
            "  @Query(() => [User], { name: NAME })\n  computed() {}\n}\n"),
            "src/rest.controller.ts": "import { Controller, Query } from '@nestjs/common';\nclass C {\n  list(\n    @Query() q: Dto) {}\n}\n"})
        self.assertEqual({w for k, w in items if k == "route"}, {
            "GRAPHQL mutation createUser", "GRAPHQL query author", "GRAPHQL query posts"})
        self.assertEqual([n["path"] for n in notes], ["src/user.resolver.ts:13"])
        self.assertIn("GraphQL field name is computed", notes[0]["reason"])

    def test_graphql_resolver_map(self):
        items, notes = scan_project({
            "src/resolvers.js": ("const resolvers = {\n  Query: { users: () => [], async me(_, a) { return { a: 1 } }, 'posts': p },\n"
                                 "  Mutation: { createUser(_, args) {}, remove, ...extra },\n};\n"),
            "src/other.js": "const x = { Query: { notAResolver: 1 } };\n"})
        self.assertEqual({w for k, w in items if k == "route"}, {
            "GRAPHQL query users", "GRAPHQL query me", "GRAPHQL query posts",
            "GRAPHQL mutation createUser", "GRAPHQL mutation remove"})
        self.assertEqual([n["path"] for n in notes], ["src/resolvers.js:3"])
        self.assertIn("spread", notes[0]["reason"])

    def test_graphql_commented_out_resolvers_are_ignored(self):
        items, _ = scan_project({"src/r.js": "// const resolvers = { Query: { users() {} } }\n/* gql`type Query { a: Int }` */\n"})
        self.assertEqual({w for k, w in items if k == "route"}, set())

    def test_trpc_procedures(self):
        items, _ = scan_project({"src/router.ts": (
            "import { router, publicProcedure, protectedProcedure } from './trpc';\nexport const appRouter = router({\n"
            "  greeting: publicProcedure.query(() => 'hi'),\n"
            "  create: protectedProcedure\n    .input(z.object({ title: z.string() }))\n    .mutation(async ({ input }) => {}),\n"
            "  onAdd: t.procedure.subscription(() => observable()),\n"
            "  nested: { list: publicProcedure.query(() => []) },\n"
            "  helper: someProcedure,\n  other: { create: someProcedure },\n});\n")})
        self.assertEqual({w for k, w in items if k == "route"}, {
            "TRPC query greeting", "TRPC mutation create", "TRPC subscription onAdd", "TRPC query list"})

    def test_trpc_needs_the_word_trpc(self):
        items, _ = scan_project({"src/x.ts": "const o = { create: publicProcedure.mutation(() => 1) };\n"})
        self.assertEqual({w for k, w in items if k == "route"}, set())

    def test_server_actions(self):
        items, notes = scan_project({
            "src/actions.ts": ("'use server'\n\nexport async function createPost(data: FormData) {}\n"
                               "export const removePost = async (id: string) => {};\nexport function notAsync() {}\n"
                               "export { other } from './other';\n"),
            "src/Page.tsx": ("export default function Page() {\n  async function save(data: FormData): Promise<{ ok: boolean }> {\n"
                             "    'use server';\n    await db.save(data);\n  }\n  const rename = async (x) => {\n    \"use server\"\n  };\n"
                             "  async function plain() { return 1; }\n  return null;\n}\n"),
            "src/lib.ts": "export async function notAnAction() {}\n"})
        self.assertEqual({w for k, w in items if k == "route"}, {
            "ACTION createPost", "ACTION removePost", "ACTION save", "ACTION rename"})
        self.assertEqual([n["path"] for n in notes], ["src/actions.ts:6"])

    def test_socket_io_handlers(self):
        items, notes = scan_project({
            "server/io.ts": ("import { Server } from 'socket.io';\nconst io = new Server();\n"
                             "io.on('connection', (socket) => {\n  socket.on('send', (m) => {});\n"
                             "  socket.on('disconnect', () => {});\n  socket.once(`join`, () => {});\n  socket.on(name, () => {});\n});\n"
                             "io.of('/admin').on('kick', () => {});\n"),
            "server/gateway.ts": ("import { SubscribeMessage } from '@nestjs/websockets';\nclass G {\n"
                                  "  @SubscribeMessage('events')\n  handle() {}\n}\n"),
            "server/ws.js": "const WebSocket = require('ws');\nwss.on('connection', (ws) => { ws.on('message', () => {}); ws.on('close', () => {}); });\n",
            "web/client.ts": "import { io } from 'socket.io-client';\nconst socket = io();\nsocket.on('data', () => {});\n",
            "server/net.js": "const net = require('net');\nnet.createServer((socket) => { socket.on('data', () => {}); });\n"})
        self.assertEqual({w for k, w in items if k == "route"}, {
            "WS send", "WS join", "WS kick", "WS events", "WS message"})
        self.assertEqual([n["path"] for n in notes], ["server/io.ts:7"])

    def test_scan_limits_only_for_files_that_can_declare_entry_points(self):
        files = {f"locales/{i}.json": json.dumps({"hello": "world"}) for i in range(100)}
        files.update({"package.json": package("react"), "tsconfig.json": "{}", "openapi.yaml": "openapi: 3.0.0\npaths: {}\n"})
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, files)
            data = json.loads(subprocess.run([sys.executable, SCRIPT, tmp, "--json"], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(data["diagnostics"], [{"path": "openapi.yaml", "reason": "no static adapter for this file; reconcile with runtime/docs"}])

    def test_scan_limit_candidates(self):
        files = {"swagger.json": '{\n  "swagger": "2.0"\n}', "other.json": '{"info": 1}',
                 "min.json": '{"info":{"title":"x"},"openapi":"3.1.0","paths":{}}', "nested.json": '{"x": {"openapi": 1}}',"serverless.yml": "service: x\n",
                 "schema/a.proto": "syntax = 'proto3';", ".github/workflows/cron.yml": "on:\n  schedule:\n    - cron: '0 0 * * *'\n",
                 ".github/workflows/ci.yml": "on: push\n", "app.yaml": "runtime: x\n", "config.toml": "a = 1\n", "run.sh": "echo\n"}
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, files)
            data = json.loads(subprocess.run([sys.executable, SCRIPT, tmp, "--json"], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(sorted(d["path"] for d in data["diagnostics"]), sorted(
            ["swagger.json", "min.json", "serverless.yml", "schema/a.proto", ".github/workflows/cron.yml", "app.yaml"]))

    def test_markdown_lists_at_most_fifty_scan_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, {f"proto/{i:02d}.proto": "syntax = 'proto3';" for i in range(60)})
            out = subprocess.run([sys.executable, SCRIPT, tmp], capture_output=True, text=True, check=True).stdout
        section = out.split("## Scan limits requiring review (60)\n", 1)[1].strip().splitlines()
        self.assertEqual(len(section), 51)
        self.assertEqual(section[-1], "- ... 10 more (use --json for all)")


class TestServerRouteDsls(unittest.TestCase):
    def routes(self, files):
        items, notes = scan_project(files)
        return {what for kind, what in items if kind == "route"}, notes

    def test_rails_routes(self):
        routes, notes = self.routes({"config/routes.rb": (
            "Rails.application.routes.draw do\n"
            "  # get 'commented', to: 'x#y'\n"
            "  root to: 'pages#home'\n"
            "  get 'about', to: 'pages#about'\n"
            "  post \"/contact\", to: 'pages#contact'\n"
            "  match 'legacy', to: 'pages#legacy', via: [:get, :post]\n"
            "  resource :profile\n"
            "  resources :users, :teams, only: [:index]\n"
            "  namespace :admin do\n"
            "    resources :reports\n"
            "    scope 'v2' do\n      get 'status', to: 'admin#status'\n    end\n"
            "  end\n"
            "  scope module: 'api' do\n    get 'plain', to: 'api#plain'\n  end\n"
            "  scope path: 'shop' do\n    get 'cart', to: 'carts#show'\n  end\n"
            "  resources :projects do\n"
            "    member do\n      post :archive\n    end\n"
            "    collection do\n      get :search\n    end\n"
            "    resources :tasks\n"
            "  end\n"
            "  if Rails.env.development?\n    get 'dev', to: 'dev#index'\n  end\n"
            "  constraints(subdomain: 'api') do\n    get 'ping', to: 'api#ping'\n  end\n"
            "  mount Sidekiq::Web => '/sidekiq'\n"
            "  get path_variable, to: 'x#y'\n"
            "  draw(:more)\n"
            "end\n")})
        self.assertEqual(routes, {
            "GET /", "GET /about", "POST /contact", "ANY /legacy", "ANY /profile",
            "ANY /users", "ANY /users/:id", "ANY /teams", "ANY /teams/:id",
            "ANY /admin/reports", "ANY /admin/reports/:id", "GET /admin/v2/status",
            "GET /plain", "GET /shop/cart",
            "ANY /projects", "ANY /projects/:id", "POST /projects/:id/archive", "GET /projects/search",
            "ANY /projects/:project_id/tasks", "ANY /projects/:project_id/tasks/:id",
            "GET /dev", "GET /ping", "ANY /sidekiq"})
        self.assertEqual([(n["path"], n["reason"].split(": ", 1)[1]) for n in notes], [
            ("config/routes.rb:36", "routes of the mounted engine or app are not listed"),
            ("config/routes.rb:37", "route path is not a string literal"),
            ("config/routes.rb:38", "routes drawn from another file are not listed")])

    def test_rails_prefix_applies_to_root_and_nested_names_without_s(self):
        routes, _ = self.routes({"config/routes.rb": (
            "Rails.application.routes.draw do\n  namespace :admin do\n    root 'dash#index'\n  end\n"
            "  resources :people do\n    resources :notes\n  end\n  resources :news do\n    get :latest\n  end\nend\n")})
        self.assertEqual(routes, {
            "GET /admin", "ANY /people", "ANY /people/:id", "ANY /people/:id/notes", "ANY /people/:id/notes/:id",
            "ANY /news", "ANY /news/:id", "GET /news/:new_id/latest"})

    def test_aspnet_attribute_routing(self):
        routes, notes = self.routes({
            "Controllers/OrdersController.cs": (
                "using Microsoft.AspNetCore.Mvc;\n\n[ApiController]\n[Route(\"api/[controller]\")]\n"
                "public class OrdersController : ControllerBase\n{\n"
                "    [HttpGet]\n    public IActionResult List() => Ok();\n\n"
                "    [HttpGet(\"{id}\")]\n    public IActionResult Get(int id) => Ok();\n\n"
                "    [HttpPost, Route(\"new\")]\n    public IActionResult Create([FromBody] Order o) => Ok();\n\n"
                "    [HttpGet(\"/health\")]\n    public IActionResult Health() => Ok();\n\n"
                "    [HttpDelete(\"~/orders/{id}\", Name = \"drop\")]\n    public IActionResult Drop(int id) => Ok();\n\n"
                "    [HttpGet(\"[action]\")]\n    public IActionResult Stats() => Ok();\n\n"
                "    [Route(\"any\")]\n    public IActionResult Whatever() => Ok();\n\n"
                "    [HttpGet(Routes.Computed)]\n    public IActionResult Computed() => Ok();\n\n"
                "    // [HttpGet(\"commented\")]\n    public IActionResult Helper() => Ok();\n}\n\n"
                "[Route(\"v2/[controller]\")]\npublic class ItemsController : ControllerBase\n{\n"
                "    [HttpPut(\"{id}\")]\n    public IActionResult Put(int id) => Ok();\n}\n"),
            "Controllers/PagesController.cs": (
                "public class PagesController : Controller\n{\n    public IActionResult Index() => View();\n}\n"),
            "Controllers/AreaController.cs": (
                "[Area(\"billing\")]\n[Route(\"[area]/[controller]\")]\npublic class InvoicesController : Controller\n{\n"
                "    [HttpGet]\n    public IActionResult Index() => View();\n}\n")})
        self.assertEqual(routes, {
            "GET /api/Orders", "GET /api/Orders/{id}", "POST /api/Orders/new", "GET /health", "DELETE /orders/{id}",
            "GET /api/Orders/Stats", "ANY /api/Orders/any", "PUT /v2/Items/{id}", "GET /billing/Invoices",
            "ANY /api/Orders"})  # Helper(): a public action with no verb attribute answers every method at the class route
        self.assertEqual(sorted((n["path"].split(":")[0], n["reason"].split(": ", 1)[1]) for n in notes), [
            ("Controllers/OrdersController.cs", "route template is not a string literal"),
            ("Controllers/PagesController.cs", "controller uses conventional routing (MapControllerRoute)")])

    def test_go_routers(self):
        routes, notes = self.routes({
            "main.go": ("package main\n\nfunc main() {\n\tr := gin.Default()\n\tv1 := r.Group(\"/v1\")\n"
                        "\tv1.GET(\"/items\", h)\n\tv1.POST(\"/items\", h)\n\tr.Any(\"/any\", h)\n"
                        "\tcr := chi.NewRouter()\n\tcr.Get(\"/x\", h)\n\tcr.Handle(\"/raw\", h)\n"
                        "\tcr.Mount(\"/admin\", sub)\n\tr.Group(\"/\")\n"
                        "\thttp.Get(\"/x\")\n\thttp.Post(\"/y\", \"text/plain\", nil)\n}\n"),
            "client.js": "client.get('/x')\nclient.Get('/y')\nhttp.get('/z')\n"})
        self.assertEqual(routes, {"GET /v1/items", "POST /v1/items", "ANY /any", "GET /x", "ANY /raw"})
        self.assertEqual([(n["path"], n["reason"].split(": ", 1)[1]) for n in notes], [
            ("main.go:12", "routes registered on this group are listed without its prefix /admin")])

    def test_phoenix_router(self):
        routes, notes = self.routes({
            "lib/app_web/router.ex": (
                "defmodule AppWeb.Router do\n  use AppWeb, :router\n\n"
                "  pipeline :api do\n    plug :accepts, [\"json\"]\n  end\n\n"
                "  scope \"/\", AppWeb do\n    pipe_through :browser\n    live \"/thermostat\", ThermostatLive\n"
                "    live \"/things/:id/edit\", ThingLive, :edit\n"
                "    live_session :admin do\n      live \"/dash\", DashLive\n    end\n  end\n\n"
                "  scope \"/api\", AppWeb do\n    pipe_through :api\n    get \"/status\", S, :index\n"
                "    post \"/jobs\", J, :create\n    resources \"/users\", UserController\n"
                "    forward \"/hooks\", HookPlug\n    get path, S, :dynamic\n  end\n\n"
                "  scope AppWeb do\n    get \"/bare\", S, :index\n  end\nend\n"),
            "lib/app/other.ex": "defmodule App.Other do\n  def get(\"/not-a-route\"), do: 1\nend\n"})
        self.assertEqual(routes, {
            "GET /thermostat", "GET /things/:id/edit", "GET /dash", "GET /api/status", "POST /api/jobs",
            "ANY /api/users", "ANY /api/users/:id", "ANY /api/hooks", "GET /bare"})
        self.assertEqual([(n["path"], n["reason"].split(": ", 1)[1]) for n in notes],
                         [("lib/app_web/router.ex:23", "route path is not a string literal")])

    def test_drf_router_register(self):
        routes, notes = self.routes({"api/urls.py": (
            "from rest_framework import routers\nrouter = routers.DefaultRouter()\n"
            "router.register(r'users', UserViewSet)\nrouter.register('teams', TeamViewSet, basename='team')\n"
            "router.register(prefix='/orders/', viewset=OrderViewSet)\nrouter.register(PREFIX, X)\n"
            "# router.register(r'old', Old)\ncelery.register('task', f)\n")})
        self.assertEqual(routes, {"ANY /users/", "ANY /users/{pk}/", "ANY /teams/", "ANY /teams/{pk}/",
                                  "ANY /orders/", "ANY /orders/{pk}/"})
        self.assertEqual([(n["path"], n["reason"].split(": ", 1)[1]) for n in notes],
                         [("api/urls.py:6", "router prefix is not a string literal")])

    def test_nuxt_server_routes_need_nuxt(self):
        handler = "export default defineEventHandler(() => 'ok')\n"
        files = {"server/api/users.get.ts": handler, "server/api/users/[id].ts": handler,
                 "server/api/users/index.post.ts": handler, "server/api/[...slug].ts": handler,
                 "server/routes/sitemap.xml.ts": handler, "server/routes/index.js": handler,
                 "server/middleware/log.ts": handler, "server/utils/db.ts": handler}
        routes, _ = self.routes({"package.json": package("nuxt"), **files})
        self.assertEqual(routes, {"GET /api/users", "ANY /api/users/:id", "POST /api/users", "ANY /api/*",
                                  "ANY /sitemap.xml", "ANY /"})
        routes, _ = self.routes({"package.json": package("express"), **files})
        self.assertEqual(routes, set())

    def test_sveltekit_server_files(self):
        routes, _ = self.routes({
            "src/routes/api/orders/+server.ts": ("export async function GET() {}\nexport const POST = async () => {};\n"
                                                 "export const OPTIONS = () => {};\n"),
            "src/routes/(app)/items/[id]/+server.ts": "export const GET = () => {};\n",
            "src/routes/files/[...rest]/+server.js": "export function fallback() {}\nexport function HEAD() {}\n",
            "src/routes/blog/[[page=integer]]/[slug=word]/+server.ts": "export const DELETE = () => {};\n",
            "src/routes/pages/x/+server.ts": "export const GET = () => {};\n",
            "src/lib/settings.ts": "export const fallback = 1;\n"})
        self.assertEqual(routes, {
            "GET /api/orders", "POST /api/orders", "OPTIONS /api/orders", "GET /items/:id",
            "ANY /files/*rest", "HEAD /files/*rest", "DELETE /blog/:page?/:slug", "GET /pages/x"})


class TestRouteReceivers(unittest.TestCase):
    """A call is a route only when its receiver is demonstrably an app or router; static prefixes are composed."""
    BACKEND = {
        "backend/main.py": (
            "from fastapi import FastAPI\nfrom fastapi.staticfiles import StaticFiles\n"
            "# retired:\n# old_app = FastAPI()\n# @old_app.get(\"/old\")\n# def old(): pass\n"
            "try:\n    reports_app = FastAPI(title=\"reports\")\n\n    @reports_app.get(\"/topics\")\n    def topics(): pass\n"
            "except Exception:\n    reports_app = FastAPI()\n"
            "from feeds.routers import catalog, spike\n"
            "feed_app = FastAPI()\nfeed_app.include_router(catalog.router, prefix=\"/api\")\n\n"
            "@feed_app.get(\"/health\")\ndef feed_health(): pass\n"
            "from maps.app.api.routes import events as _m_events\n"
            "maps_app = FastAPI()\nmaps_app.include_router(_m_events.router)\n"
            "try:\n    from assistant.api import app as chat_app\nexcept ImportError:\n    chat_app = FastAPI()\n"
            "app = FastAPI()\n\n@app.get(\"/diag\")\ndef diag(): pass\n\n"
            "app.mount(\"/api/reports\", reports_app)\napp.mount(\"/api/feed\", feed_app)\n"
            "app.mount(\"/api/maps\", maps_app)\napp.mount(\"/api/assistant\", chat_app)\napp.mount(\"/api\", reports_app)\n"
            "app.mount(\"/static\", StaticFiles(directory=\"s\"))\n\n"
            "@app.api_route(\"/health\", methods=[\"GET\", \"HEAD\"])\ndef health(): pass\n"),
        "backend/feeds/routers/catalog.py": (
            "from fastapi import APIRouter\nrouter = APIRouter(tags=[\"x\"])\n\n"
            "@router.get(\"/catalog/{name}\")\ndef catalog(name): pass\n"),
        "backend/maps/app/api/routes/events.py": (
            "from fastapi import APIRouter\nrouter = APIRouter(prefix=\"/events\")\n\n"
            "@router.get(\"/map\")\ndef events_map(): pass\n\n@router.get(\"/{event_id}\")\ndef one(event_id): pass\n\n"
            "def score(rows):\n    for r in rows:\n        score = r.get(\"impact_score\")\n"),
        "backend/assistant/api.py": "from fastapi import FastAPI\napp = FastAPI()\n\n@app.post(\"/chat\")\ndef chat(): pass\n",
        "backend/assistant/dataset_context.py": "def f(r, row):\n    return r.get(\"author\"), row.get(\"count\")\n",
        "scripts/verify_pipeline.py": "import requests\nr = requests.get(url)\nx = r.get(\"link\")\n",
        "backend/tests/test_api.py": (
            "from fastapi import FastAPI\nfrom feeds.routers import catalog\n"
            "app = FastAPI()\napp.include_router(catalog.router, prefix=\"/zzz\")\n"),
    }

    def routes(self, files):
        items, notes = scan_project(files)
        return {what for kind, what in items if kind == "route"}, notes

    def test_only_apps_and_routers_give_routes_with_their_mount_prefixes(self):
        routes, notes = self.routes(self.BACKEND)
        # One item per method: @app.api_route("/health", methods=["GET", "HEAD"]) gives GET /health and HEAD /health.
        self.assertEqual(routes, {
            "GET /api/reports/topics", "GET /api/topics", "GET /api/feed/health",
            "GET /api/feed/api/catalog/{name}", "GET /api/maps/events/map", "GET /api/maps/events/{event_id}",
            "POST /api/assistant/chat", "GET /diag", "GET /health", "HEAD /health"})
        self.assertEqual(notes, [])

    def test_a_router_that_is_never_included_is_listed_without_a_guessed_prefix(self):
        routes, notes = self.routes({"orphan.py": (
            "from fastapi import APIRouter\nrouter = APIRouter(prefix=\"/orphan\")\n\n@router.get(\"/x\")\ndef x(): pass\n")})
        self.assertEqual(routes, {"GET <unresolved prefix>/orphan/x"})
        self.assertEqual([(n["path"], n["reason"]) for n in notes], [
            ("orphan.py:2", "could not determine: router is not included or mounted anywhere this scan can follow; "
                            "its routes are listed without their prefix")])

    def test_computed_prefixes_are_reported_not_guessed(self):
        routes, notes = self.routes({"api.py": (
            "from fastapi import APIRouter, FastAPI\nPREFIX = '/x'\napp = FastAPI()\nr1 = APIRouter(prefix=PREFIX)\n"
            "r2 = APIRouter(prefix='/two')\n\n@r1.get('/a')\ndef a(): pass\n\n@r2.get('/b')\ndef b(): pass\n\n"
            "app.include_router(r1)\napp.include_router(r2, prefix=PREFIX)\napp.mount('/m', make_app())\n"
            "@app.get(PREFIX)\ndef dyn(): pass\n")})
        self.assertEqual(routes, {"GET <unresolved prefix>/a", "GET <unresolved prefix>/two/b"})
        self.assertEqual(sorted((n["path"], n["reason"].split(": ", 1)[1]) for n in notes), sorted([
            ("api.py:4", "router prefix is computed"),
            ("api.py:4", "r1 has a computed prefix; its routes are listed without their prefix"),
            ("api.py:5", "r2 has a computed prefix; its routes are listed without their prefix"),
            ("api.py:14", "the prefix of what is mounted here is computed"),
            ("api.py:15", "what is mounted here is not an app or router defined in this project")]))

    def test_flask_blueprint_registered_with_and_without_a_prefix(self):
        routes, _ = self.routes({"app.py": (
            "from flask import Flask, Blueprint\napp = Flask(__name__)\n"
            "bp = Blueprint('b', __name__, url_prefix='/b')\nplain = Blueprint('p', __name__, url_prefix='/p')\n\n"
            "@bp.route('/x', methods=['POST'])\ndef x(): pass\n\n@plain.route('/y')\ndef y(): pass\n\n"
            "app.register_blueprint(bp, url_prefix='/v2')\napp.register_blueprint(plain)\n")})
        self.assertEqual(routes, {"POST /v2/x", "GET /p/y"})

    def test_imports_are_followed_through_packages_and_re_exports(self):
        routes, _ = self.routes({
            "app/__init__.py": "",
            "app/main.py": ("from fastapi import FastAPI\nfrom .api import router\nfrom . import admin\n"
                            "app = FastAPI()\napp.include_router(router, prefix='/v1')\napp.include_router(admin.router)\n"),
            "app/api/__init__.py": "from .items import router\n",
            "app/api/items.py": "from fastapi import APIRouter\nrouter = APIRouter()\n\n@router.get('/items')\ndef items(): pass\n",
            "app/admin.py": "from fastapi import APIRouter\nrouter = APIRouter(prefix='/admin')\n\n@router.delete('/{id}')\ndef drop(id): pass\n"})
        self.assertEqual(routes, {"GET /v1/items", "DELETE /admin/{id}"})

    def test_a_receiver_imported_from_outside_the_project_needs_a_path_and_a_web_framework(self):
        routes, _ = self.routes({"views.py": (
            "from fastapi import Depends\nfrom somepkg import app\n\n@app.get(\"/ok\")\ndef ok(): pass\n\n"
            "@app.get(\"not-a-path\")\ndef bad(): pass\n"),
            "other.py": "from somepkg import app\n\n@app.get(\"/no-framework\")\ndef f(): pass\n",
            "locals.py": "def f(app):\n    @app.get(\"/param\")\n    def g(): pass\n"})
        self.assertEqual(routes, {"GET <unresolved prefix>/ok"})

    def test_django_paths_need_django(self):
        routes, _ = self.routes({"shop/urls.py": "from django.urls import path\nurlpatterns = [path('cart/', v), path(name, v)]\n",
                                 "other.py": "def path(a, b): return a\nx = path('not-a-url/', 1)\n"})
        self.assertEqual(routes, {"ANY /cart/"})

    def test_drf_register_needs_a_router_assigned_in_the_file(self):
        routes, _ = self.routes({"a.py": "router.register(r'users', V)\n",
                                 "b.py": "from rest_framework.routers import SimpleRouter\nr = SimpleRouter()\nr.register('teams', V)\n"})
        self.assertEqual(routes, {"ANY /teams/", "ANY /teams/{pk}/"})

    def test_javascript_receivers(self):
        routes, notes = self.routes({
            "server/app.js": (
                "const express = require('express');\nconst axios = require('axios');\nconst v1 = require('./v1');\n"
                "const app = express();\nconst r = express.Router();\nconst api = axios.create();\nconst m = new Map();\n"
                "r.get('/items', h);\napp.use('/api', r);\napp.post('/login', h);\napi.get('/users');\nm.get('x');\ncache.get('/y');\n"
                "app.use('/v1', require('./v1'));\napp.use('/v2', v1);\nr.route('/things').get(h).post(h);\n"
                "app.get(computed, h);\napp.get('port');\n"),
            "server/plugin.ts": "export default async function routes(fastify) {\n  fastify.get('/ping', h);\n}\n",
            "server/hono.ts": ("import { Hono } from 'hono';\nconst sub = new Hono();\nsub.get('/a', c => c.text('a'));\n"
                               "const app = new Hono().basePath('/base');\napp.route('/sub', sub);\napp.get('/b', h);\n"),
            "server/fastify.js": ("const Fastify = require('fastify');\nconst app = Fastify();\napp.get('/f', h);\n"
                                  "app.register(require('./plugin'), { prefix: '/p' });\n"),
            "server/other.js": "const cache = {};\ncache.get('/x');\nfunction f(app) { app.get('/no-import', h); }\n",
            "server/v1.js": ("const express = require('express');\nconst router = express.Router();\n"
                             "router.get('/users', h);\nmodule.exports = router;\n")})
        self.assertEqual(routes, {"GET /api/items", "POST /login", "GET /api/things", "POST /api/things", "GET /ping",
                                  "GET /base/sub/a", "GET /base/b", "GET /f", "GET <unresolved prefix>/users"})
        self.assertEqual(sorted((n["path"], n["reason"].split(": ", 1)[1]) for n in notes), [
            ("server/app.js:14", "routes of the router mounted here are listed without the prefix /v1"),
            ("server/app.js:15", "routes of the router mounted here are listed without the prefix /v2"),
            ("server/app.js:17", "route path is computed"),
            ("server/fastify.js:4", "routes of the router mounted here are listed without the prefix /p"),
            ("server/v1.js:2", "router is a router that is not mounted in this file; its routes are listed without their prefix")])

    def test_a_router_used_under_two_prefixes_is_listed_under_both(self):
        routes, _ = self.routes({"s.js": ("const express = require('express');\nconst app = express();\nconst r = express.Router();\n"
                                          "r.get('/x', h);\napp.use('/a', r);\napp.use('/b', r);\n")})
        self.assertEqual(routes, {"GET /a/x", "GET /b/x"})

    def test_go_receivers(self):
        routes, notes = self.routes({
            "main.go": ("package main\n\nfunc main() {\n\tr := gin.Default()\n\tv1 := r.Group(\"/v1\")\n\tv1.GET(\"/items\", h)\n"
                        "\tadmin := v1.Group(\"/admin\")\n\tadmin.DELETE(\"/{id}\", h)\n\tclient := http.DefaultClient\n"
                        "\tclient.Get(\"/x\")\n\tresp.Header.Get(\"X\")\n\tmux := http.NewServeMux()\n"
                        "\tmux.HandleFunc(\"GET /a/{id}\", h)\n\tmux.HandleFunc(\"/b\", h)\n\thttp.HandleFunc(\"/c\", h)\n}\n\n"
                        "func reg(e *echo.Echo) {\n\te.POST(\"/x\", h)\n}\n\n"
                        "type S struct{ router *gin.Engine }\n\nfunc (s *S) routes() {\n\ts.router.PUT(\"/p\", h)\n}\n"),
            "twice.go": ("package main\n\nfunc a(r *gin.Engine) {\n\tg := r.Group(\"/one\")\n\tg.GET(\"/x\", h)\n}\n\n"
                         "func b(r *gin.Engine) {\n\tg := r.Group(\"/two\")\n\tg.GET(\"/y\", h)\n}\n"),
            "gorilla.go": "package main\n\nfunc g() {\n\tr := mux.NewRouter()\n\ts := r.PathPrefix(\"/api\").Subrouter()\n\ts.HandleFunc(\"/z\", h)\n}\n",
            "users.go": "package api\n\nfunc RegisterUsers(g *gin.RouterGroup) {\n\tg.GET(\"/users\", h)\n}\n"})
        self.assertEqual(routes, {"GET /v1/items", "DELETE /v1/admin/{id}", "GET /a/{id}", "ANY /b", "ANY /c", "POST /x",
                                  "PUT /p", "GET <unresolved prefix>/x", "GET <unresolved prefix>/y", "ANY /api/z",
                                  "GET <unresolved prefix>/users"})
        self.assertEqual([(n["path"], n["reason"].split(": ", 1)[1]) for n in notes], [
            ("twice.go:4", "g is assigned more than one prefix here; its routes are listed without their prefix"),
            ("users.go:3", "g is a router group passed in from elsewhere; its routes are listed without their prefix")])


class TestReviewFindings(unittest.TestCase):
    """Defects found in review: each was an invented route, or a route that vanished without a diagnostic."""

    def scan(self, files):
        """(route names, the could-not-determine diagnostics as (path, reason), all items) of a fixture project."""
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, files)
            diagnostics = []
            items = [i for i in inventory.scan(tmp, diagnostics) if not i["test"]]
        notes = sorted((d["path"], d["reason"].split(": ", 1)[1]) for d in diagnostics if d["reason"].startswith("could not determine"))
        return {i["what"] for i in items if i["kind"] == "route"}, notes, items

    # ---- ASP.NET -----------------------------------------------------------
    BASE = ("[ApiController]\n[Route(\"api/[controller]\")]\npublic abstract class ApiControllerBase : ControllerBase\n{\n}\n")
    TODO = ("public class TodoItemsController : ApiControllerBase\n{\n    [HttpGet]\n    public IActionResult GetAll() => Ok();\n\n"
            "    [HttpPut(\"{id}\")]\n    public IActionResult Update(int id) => Ok();\n}\n")

    def test_aspnet_controller_takes_the_route_of_its_base_class(self):
        routes, notes, _ = self.scan({"Controllers/ApiControllerBase.cs": self.BASE, "Controllers/TodoItemsController.cs": self.TODO})
        self.assertEqual((routes, notes), ({"GET /api/TodoItems", "PUT /api/TodoItems/{id}"}, []))
        chained = ("[Route(\"v1/[controller]\")]\npublic class MiddleBase : ControllerBase { }\n"
                   "public class LeafBase : MiddleBase { }\n")
        routes, notes, _ = self.scan({"a/Chain.cs": chained, "a/Todo.cs": self.TODO.replace("ApiControllerBase", "LeafBase")})
        self.assertEqual((routes, notes), ({"GET /v1/TodoItems", "PUT /v1/TodoItems/{id}"}, []))

    def test_aspnet_base_class_that_cannot_be_followed_is_not_guessed(self):
        routes, notes, _ = self.scan({"Controllers/TodoItemsController.cs": self.TODO})
        self.assertEqual(routes, {"GET <unresolved prefix>", "PUT <unresolved prefix>/{id}"})
        self.assertEqual(notes, [("Controllers/TodoItemsController.cs:1", "route template may come from base class ApiControllerBase")])
        # a base whose [Route] is computed, or a controller with a route of its own, is not the same case
        computed = "[Route(Routes.Api)]\npublic abstract class ApiControllerBase : ControllerBase { }\n"
        routes, notes, _ = self.scan({"a/Base.cs": computed, "a/Todo.cs": self.TODO})
        self.assertEqual(routes, {"GET <unresolved prefix>", "PUT <unresolved prefix>/{id}"})
        own = "[Route(\"own\")]\n" + self.TODO
        routes, notes, _ = self.scan({"a/Todo.cs": own})
        self.assertEqual((routes, notes), ({"GET /own", "PUT /own/{id}"}, []))
        rooted = self.TODO.replace("[HttpPut(\"{id}\")]", "[HttpPut(\"/root/{id}\")]")
        routes, _, _ = self.scan({"a/Todo.cs": rooted})
        self.assertEqual(routes, {"GET <unresolved prefix>", "PUT /root/{id}"})

    def test_aspnet_nested_types_and_string_literals_do_not_end_the_controller(self):
        source = ("[Route(\"api/y\")]\npublic class YController : ControllerBase\n{\n"
                  "    private string Note = \"first class service\";\n"
                  "    public class Req { public int A { get; set; } }\n\n"
                  "    [HttpGet(\"a\")]\n    public IActionResult A()\n    {\n        return BadRequest(\"unknown class name\");\n    }\n\n"
                  "    public class Res\n    {\n        public string Text => \"a class { with braces\";\n    }\n\n"
                  "    [HttpPost(\"b\")]\n    public IActionResult B([FromBody] Req r) => Ok('\"');\n}\n")
        routes, notes, _ = self.scan({"Controllers/YController.cs": source})
        self.assertEqual((routes, notes), ({"GET /api/y/a", "POST /api/y/b"}, []))

    def test_aspnet_actions_without_a_verb_attribute(self):
        account = ("[Route(\"[controller]/[action]\")]\npublic class AccountController : Controller\n{\n"
                   "    public IActionResult Login() => View();\n\n"
                   "    [HttpPost]\n    public IActionResult Login(LoginModel m) => View();\n\n"
                   "    [Authorize]\n    public IActionResult Profile() => View();\n\n"
                   "    [NonAction]\n    public IActionResult Hidden() => View();\n\n"
                   "    private IActionResult Helper() => View();\n\n"
                   "    public static IActionResult Shared() => null;\n}\n")
        routes, notes, _ = self.scan({"Controllers/AccountController.cs": account})
        self.assertEqual((routes, notes), ({"ANY /Account/Login", "POST /Account/Login", "ANY /Account/Profile"}, []))
        plain = ("[Route(\"api/[controller]\")]\npublic class ThingsController : ControllerBase\n{\n"
                 "    public async Task<ActionResult<Thing>> Find() => await Load();\n    public int Count() => 1;\n"
                 "    public void Dispose() { }\n}\n"
                 "[Route(\"api/svc\")]\npublic class ServiceController\n{\n    public string Name() => \"x\";\n}\n")
        routes, _, _ = self.scan({"Controllers/ThingsController.cs": plain})
        self.assertEqual(routes, {"ANY /api/Things"})  # Count() is public in a controller class too
        # without a class route the actions are conventional: reported once, not listed
        routes, notes, _ = self.scan({"Controllers/HomeController.cs": "public class HomeController : Controller\n{\n    public IActionResult Index() => View();\n}\n"})
        self.assertEqual((routes, notes), (set(), [("Controllers/HomeController.cs:1", "controller uses conventional routing (MapControllerRoute)")]))
        mixed = ("public class MixedController : Controller\n{\n    [HttpGet(\"a\")]\n    public IActionResult A() => View();\n\n"
                 "    public IActionResult B() => View();\n}\n")
        routes, notes, _ = self.scan({"Controllers/MixedController.cs": mixed})  # one verb attribute does not route the whole class
        self.assertEqual((routes, notes), ({"GET /a"}, []))

    # ---- GraphQL -----------------------------------------------------------
    def test_graphql_client_cache_config_is_not_a_resolver_map(self):
        policies = ("import { InMemoryCache } from '@apollo/client';\n\nexport const cache = new InMemoryCache({\n  typePolicies: {\n"
                    "    Query: {\n      fields: {\n        launches: {\n          merge(existing, incoming) { return incoming; },\n        },\n      },\n    },\n  },\n});\n")
        options = ("import { InMemoryCache } from '@apollo/client';\nconst cache = new InMemoryCache({ typePolicies: {\n"
                   "  Query: { keyFields: [], merge: true },\n  Mutation: { merge: false },\n} });\n")
        variable = "// graphql cache setup\nexport const typePolicies = {\n  Query: {\n    fields: { launches: { merge: true } },\n  },\n};\n"
        urql = "import { createClient } from 'urql';\nconst mocks = { Query: { user: () => ({ id: 1 }) } };\n"
        routes, notes, items = self.scan({"src/apollo.ts": policies, "src/cache.ts": options, "src/policies.ts": variable, "src/urql.ts": urql})
        self.assertEqual([i["what"] for i in items if i["what"].startswith("GRAPHQL")], [])

    def test_graphql_resolver_map_is_still_read(self):
        server = ("import { ApolloServer } from '@apollo/server';\nconst resolvers = {\n  Query: { users: () => [], posts(_, args) {}, me, merge: true, keyFields: [] },\n"
                  "  Mutation: { addUser: async (_, a) => {}, nested: { deep: 1 } },\n};\n")
        both = "import { gql } from '@apollo/client';\nimport { ApolloServer } from '@apollo/server';\nconst resolvers = { Query: { ping: () => 1 } };\n"
        _, _, items = self.scan({"src/server.ts": server, "src/both.ts": both})
        self.assertEqual(sorted(i["what"] for i in items if i["what"].startswith("GRAPHQL")),
                         ["GRAPHQL mutation addUser", "GRAPHQL mutation nested", "GRAPHQL query me", "GRAPHQL query ping",
                          "GRAPHQL query posts", "GRAPHQL query users"])

    # ---- Rails and Phoenix -------------------------------------------------
    def test_rails_statements_wrapped_over_lines_and_concerns(self):
        routes, notes, items = self.scan({"config/routes.rb": (
            "Rails.application.routes.draw do\n"
            "  concern :commentable do\n    resources :comments\n  end\n"
            "  concern :unused do\n    get 'ping', to: 'x#y'\n  end\n"
            "  resources :orders,\n    only: [:index, :show] do\n    resources :items\n  end\n"
            "  resources :posts, concerns: :commentable\n"
            "  resources :photos, concerns: [:commentable, :ghost]\n"
            "  resources :albums, path: 'pics'\n"
            "  resources :videos, path: custom do\n    get 'x', to: 'v#x'\n  end\n"
            "  get 'wrapped',\n      to: 'pages#wrapped'\n"
            "end\n")})
        self.assertEqual(routes, {
            "ANY /orders", "ANY /orders/:id", "ANY /orders/:order_id/items", "ANY /orders/:order_id/items/:id",
            "ANY /posts", "ANY /posts/:id", "ANY /posts/:post_id/comments", "ANY /posts/:post_id/comments/:id",
            "ANY /photos", "ANY /photos/:id", "ANY /photos/:photo_id/comments", "ANY /photos/:photo_id/comments/:id",
            "ANY /pics", "ANY /pics/:id", "GET <unresolved prefix>/x", "GET /wrapped"})
        self.assertEqual(notes, [
            ("config/routes.rb:13", "concern ghost is not defined in this file"),
            ("config/routes.rb:15", "resource path option is not a string literal, or is given for several resources")])

    def test_phoenix_scope_wrapped_over_lines_and_with_a_path_keyword(self):
        routes, notes, _ = self.scan({"lib/app_web/router.ex": (
            "defmodule AppWeb.Router do\n  use AppWeb, :router\n\n"
            "  scope \"/admin\",\n    AppWeb.Admin,\n    as: :admin do\n    get \"/users\", UserController, :index\n  end\n\n"
            "  scope path: \"/v2\", alias: AppWeb.V2 do\n    get \"/things\", ThingController, :index\n  end\n\n"
            "  get \"/wrapped\",\n    PageController,\n    :index\nend\n")})
        self.assertEqual((routes, notes), ({"GET /admin/users", "GET /v2/things", "GET /wrapped"}, []))

    # ---- Go ------------------------------------------------------------------
    def test_go_computed_paths_and_prefixes_are_reported_not_cut(self):
        main = ("package main\n\nfunc routes(r *gin.Engine, usersPath string, id string, v int, prefix string) {\n"
                "\tapi := r.Group(\"/api\")\n\tapi.GET(usersPath, h)\n\tapi.GET(\"/users/\" + id, h)\n"
                "\tr.GET(fmt.Sprintf(\"/v%d/x\", v), h)\n\tg := r.Group(prefix)\n\tg.GET(\"/inner\", h)\n"
                "\tr.Group(\"/a\" + id)\n\tapi.GET(\"/ok\", h)\n"
                "\thttp.Handle(\"/metrics\", promhttp.Handler())\n\thttp.HandleFunc(\"GET /healthz\", h)\n\thttp.Handle(metricsPath, h)\n}\n\n"
                "func fiberApp() {\n\tapp := fiber.New()\n\tapp.Get(fmt.Sprintf(\"/v%d/y\", 2), h)\n}\n")
        client = ("package client\n\nfunc (c *Client) users(id string) {\n"
                  "\tc.http.R().SetResult(&User{}).Get(\"/users/\" + id)\n\tc.resty.R().Post(\"/v1/charges\")\n"
                  "\tc.cache.Delete(\"/tmp/key\")\n\tc.http.Get(\"/direct\")\n}\n")
        routes, notes, _ = self.scan({"main.go": main, "internal/client/users.go": client})
        self.assertEqual(routes, {"GET /api/ok", "GET <unresolved prefix>/inner", "ANY /metrics", "GET /healthz"})
        self.assertEqual(notes, [
            ("main.go:10", "group prefix is not a string literal"), ("main.go:14", "route path is computed"),
            ("main.go:19", "route path is computed"), ("main.go:5", "route path is computed"),
            ("main.go:6", "route path is computed"), ("main.go:7", "route path is computed"),
            ("main.go:8", "group prefix is not a string literal")])

    # ---- DRF -----------------------------------------------------------------
    def test_drf_nested_routers(self):
        nested = ("from rest_framework import routers\nfrom rest_framework_nested import routers as nested\n\n"
                  "router = routers.SimpleRouter()\nrouter.register(r'domains', DomainViewSet)\n"
                  "domains_router = nested.NestedSimpleRouter(router, r'domains', lookup='domain')\n"
                  "domains_router.register(r'nameservers', NameserverViewSet)\n")
        routes, notes, _ = self.scan({"api/urls.py": nested})
        self.assertEqual((routes, notes), ({"ANY /domains/", "ANY /domains/{pk}/", "ANY /domains/{domain_pk}/nameservers/",
                                            "ANY /domains/{domain_pk}/nameservers/{pk}/"}, []))
        others = ("from rest_framework_nested import routers as nested\nfrom .base import router, PARENT\n\n"
                  "deep = nested.NestedSimpleRouter(PARENT, r'domains', lookup='domain')\ndeep.register(r'nameservers', N)\n"
                  "custom = CustomRouter()\ncustom.register(r'things', T)\nrouter.register(r'z', Z)\ncelery.register('task', f)\n")
        routes, notes, _ = self.scan({"api/other.py": others})
        self.assertEqual(routes, {"ANY <unresolved prefix>/nameservers/", "ANY <unresolved prefix>/nameservers/{pk}/",
                                  "ANY <unresolved prefix>/things/", "ANY <unresolved prefix>/things/{pk}/"})
        self.assertEqual(notes, [
            ("api/other.py:5", "registrations on a nested router are listed without the parent prefix"),
            ("api/other.py:7", "registrations on a nested router are listed without the parent prefix"),
            ("api/other.py:8", "router is not created from a router class in this file; its registrations are not listed")])

    # ---- server actions ------------------------------------------------------
    def test_server_actions_through_wrappers_and_inline(self):
        actions = ("'use server'\nexport const createPost = action(schema, async (data) => { return 1 })\n"
                   "export const removePost = withAuth(async function (id) { return id })\n"
                   "export const safe = actionClient.schema(s).action(async ({ parsedInput }) => { return 1 })\n"
                   "export default withAuth(async () => {})\nexport async function plain() {}\n"
                   "export const config = { runtime: 'edge' }\nexport const schemaOnly = defineSchema(strict)\n")
        page = ("export default function Page() {\n  return <form action={async (formData) => {\n    'use server'\n"
                "    await save(formData)\n  }}><button formAction={async function () { \"use server\"; await other() }}>x</button></form>\n}\n")
        named = "export async function handler() { 'use server' }\nconst f = async () => { 'use server' }\n"
        _, notes, items = self.scan({"app/actions.ts": actions, "app/page.tsx": page, "app/named.ts": named})
        self.assertEqual(sorted(i["what"] for i in items if i["what"].startswith("ACTION")),
                         ["ACTION createPost", "ACTION f", "ACTION handler", "ACTION plain", "ACTION removePost", "ACTION safe"])
        self.assertEqual(notes, [("app/actions.ts:5", "server action exported without a name here"),
                                 ("app/page.tsx:2", "inline server action without a name"),
                                 ("app/page.tsx:5", "inline server action without a name")])

    # ---- OpenAPI size limit ----------------------------------------------------
    def flagged(self, files, **raw):
        """Paths reported as "no static adapter"; raw maps a path to bytes written as they are."""
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, files)
            for rel, data in raw.items():
                os.makedirs(os.path.dirname(os.path.join(tmp, rel)), exist_ok=True)
                with open(os.path.join(tmp, rel), "wb") as handle:
                    handle.write(data)
            diagnostics = []
            inventory.scan(tmp, diagnostics)
        return sorted((d["path"], d["reason"]) for d in diagnostics)

    def test_openapi_document_is_found_wherever_its_key_is(self):
        filler = "x" * 100_000
        sorted_json = json.dumps({"components": {"schemas": {"X": {"description": filler}}}, "openapi": "3.0.0", "paths": {}})
        sorted_yaml = "components:\n" + "".join(f"  s{i}: {{type: string}}\n" for i in range(6000)) + "openapi: 3.0.0\npaths: {}\n"
        huge = json.dumps({"components": {"description": "y" * 1_700_000}, "swagger": "2.0"})
        plain_big = json.dumps({"description": "z" * 1_700_000, "name": "not a document"})
        flagged = self.flagged({"api/openapi.json": sorted_json, "api/openapi.yaml": sorted_yaml, "api/huge.json": huge,
                                "api/other.json": json.dumps({"description": filler}), "api/plain-big.json": plain_big,
                                "package.json": json.dumps({"name": "x"})},
                               **{"api/bom.json": b"\xef\xbb\xbf{\"swagger\": \"2.0\"}", "api/bom.yaml": b"\xef\xbb\xbfopenapi: 3.0.0\n"})
        reason = "no static adapter for this file; reconcile with runtime/docs"
        self.assertEqual(flagged, [(f"api/{name}", reason) for name in ("bom.json", "bom.yaml", "huge.json", "openapi.json", "openapi.yaml")])

    def test_data_file_too_large_to_read_has_a_size_diagnostic(self):
        saved, inventory.MAX_STREAM = inventory.MAX_STREAM, 100
        try:
            flagged = self.flagged({"api/openapi.json": json.dumps({"openapi": "3.0.0", "paths": {}, "pad": "p" * 200})})
        finally:
            inventory.MAX_STREAM = saved
        self.assertEqual(flagged, [("api/openapi.json", "file exceeds scan size limit")])

    # ---- lone surrogates -------------------------------------------------------
    def test_lone_surrogate_in_an_item_does_not_crash_either_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            export = os.path.join(tmp, "runtime.json")
            with open(export, "w") as handle:
                json.dump({"items": [{"kind": "route", "what": "GET /caf\udce9", "where": "runtime:1"}]}, handle)
            project = os.path.join(tmp, "empty")
            os.makedirs(project)
            for extra in (["--json"], []):
                with self.subTest(extra=extra):
                    # a strict UTF-8 stdout, as under a UTF-8 locale: the lenient C-locale handler would hide a crash
                    out = subprocess.run([sys.executable, SCRIPT, project, "--runtime", export, *extra], capture_output=True,
                                         env={**os.environ, "PYTHONIOENCODING": "utf-8:strict"})
                    self.assertEqual(out.returncode, 0, out.stderr[-400:].decode("utf-8", "replace"))
        digest, count = inventory.items_digest([{"kind": "route", "what": "GET /caf\udce9", "where": "runtime:1", "source": "runtime"}], [])
        self.assertEqual((len(digest), count), (64, 1))

    def test_docstring_does_not_promise_what_the_gate_does_not_do(self):
        self.assertNotIn("stays current", inventory.__doc__)



class TestUnusualFiles(unittest.TestCase):
    """Only regular files are opened, and a parser that gives up is a diagnostic, not a crash."""

    def test_a_symlink_to_a_fifo_is_not_opened(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "src"))
            with open(os.path.join(tmp, "src", "app.py"), "w") as handle:
                handle.write("from flask import Flask\napp = Flask(__name__)\n@app.get('/home')\ndef home():\n    pass\n")
            os.mkfifo(os.path.join(tmp, "src", "pipe"))
            for name in ("routes.js", "openapi.yaml", "schema.graphql", "vercel.json", "package.json"):
                os.symlink("pipe", os.path.join(tmp, "src", name))
            os.mkfifo(os.path.join(tmp, "package.json"))
            out = subprocess.run([sys.executable, SCRIPT, tmp, "--json"], capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            data = json.loads(out.stdout)
            self.assertIn("GET /home", [i["what"] for i in data["items"]])
            skipped = {d["path"] for d in data["diagnostics"] if "not a regular file" in d["reason"]}
            self.assertTrue({os.path.join("src", n) for n in ("routes.js", "openapi.yaml", "schema.graphql",
                                                               "vercel.json")} <= skipped, data["diagnostics"])

    def test_a_python_file_the_parser_runs_out_of_memory_on_is_a_diagnostic(self):
        from unittest import mock
        diagnostics = []
        with mock.patch.object(inventory.ast, "parse", side_effect=MemoryError):
            inventory.add_python_routes({"app.py": (False, "x = 1\n")}, [], set(), diagnostics)
        self.assertEqual([d["path"] for d in diagnostics], ["app.py"])
        diagnostics = []
        with mock.patch.object(inventory.ast, "parse", side_effect=RecursionError):
            inventory.add_python_routes({"app.py": (False, "x = 1\n")}, [], set(), diagnostics)
        self.assertEqual([d["path"] for d in diagnostics], ["app.py"])


class TestDynamicEntryPoints(unittest.TestCase):
    """Entry points registered in a loop are not listed, but they must not be missed silently."""

    def test_route_table_walked_with_a_computed_method_is_a_scan_limit(self):
        items, notes = scan_project({"web/routes.js": (
            "const express = require('express');\n"
            "const app = express();\n"
            "const table = [{ method: 'get', path: '/widgets' }];\n"
            "for (const r of table) {\n"
            "  app[r.method](r.path, (req, res) => res.send('ok'));\n"
            "}\n"
            "app.get('/status', (req, res) => res.send('ok'));\n")})
        self.assertIn(("route", "GET /status"), items)
        self.assertTrue(any(n["path"] == "web/routes.js:5" and "route method is computed" in n["reason"]
                            for n in notes), notes)

    def test_subcommands_added_from_a_registry_are_a_scan_limit(self):
        items, notes = scan_project({"cli.py": (
            "import argparse\n"
            "COMMANDS = {'sync': print, 'purge': print}\n"
            "sub = argparse.ArgumentParser().add_subparsers()\n"
            "for name in COMMANDS:\n"
            "    sub.add_parser(name)\n"
            "sub.add_parser(f'run-{name}')\n"
            "sub.add_parser('show')\n"
            "# sub.add_parser(name) in a comment is not one\n")})
        self.assertIn(("cli", "show"), items)
        flagged = sorted(n["path"] for n in notes if "command name is computed" in n["reason"])
        self.assertEqual(flagged, ["cli.py:5", "cli.py:6"])

    def test_multi_line_subcommand_with_a_literal_name_is_an_item_not_a_scan_limit(self):
        # black / ruff put a long add_parser call's arguments on their own lines: the name is still a literal.
        items, notes = scan_project({"cli.py": (
            "import argparse\n"
            "sub = argparse.ArgumentParser().add_subparsers()\n"
            "sub.add_parser(\n"
            "    \"sync\",\n"
            "    help=\"Copy the remote state\",\n"
            ")\n"
            "sub.add_parser(\n"
            "    r'purge', help='Delete old rows')\n"
            "sub.add_parser(name='show')\n"
            "sub.add_parser(\n"
            "    \"multi\"\n"
            "    \"part\",\n"
            ")\n")})
        self.assertTrue({("cli", "sync"), ("cli", "purge"), ("cli", "show"), ("cli", "multipart")} <= items, items)
        self.assertEqual([n for n in notes if "command name is computed" in n["reason"]], [])

    def test_subcommand_name_built_at_run_time_is_a_scan_limit_not_an_item(self):
        items, notes = scan_project({"cli.py": (
            "import argparse\n"
            "sub = argparse.ArgumentParser().add_subparsers()\n"
            "sub.add_parser(\n"
            "    name,\n"
            ")\n"
            "sub.add_parser(\n"
            "    f'run-{name}', help='x')\n"
            "sub.add_parser('pre-' + name)\n"
            "sub.add_parser(**spec)\n"
            "text = 'sub.add_parser(name)'\n")})
        self.assertEqual({what for kind, what in items if kind == "cli"}, set())
        flagged = sorted(n["path"] for n in notes if "command name is computed" in n["reason"])
        self.assertEqual(flagged, ["cli.py:3", "cli.py:6", "cli.py:8", "cli.py:9"])

    def test_subcommand_in_a_python_file_that_does_not_parse_is_read_line_by_line(self):
        items, notes = scan_project({"cli.py": "sub.add_parser('export')\ndef broken(:\n"})
        self.assertIn(("cli", "export"), items)
        self.assertEqual([n for n in notes if "command name is computed" in n["reason"]], [])

    def test_computed_subcommand_in_a_test_file_is_not_a_scan_limit(self):
        _, notes = scan_project({"tests/test_cli.py": "sub.add_parser(name)\n"})
        self.assertEqual([n for n in notes if "command name is computed" in n["reason"]], [])


class TestMissedRoutes(unittest.TestCase):
    """Routes that were listed under a guessed path or vanished without a diagnostic (sweep N10, N11, N12, N66, N67,
    N68): each is now listed under its real path or reported as could not determine."""

    def scan(self, files):
        """(route names, the could-not-determine diagnostics as (path, reason)) of a fixture project."""
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, files)
            diagnostics = []
            items = [i for i in inventory.scan(tmp, diagnostics) if not i["test"]]
        notes = sorted((d["path"], d["reason"].split(": ", 1)[1]) for d in diagnostics if d["reason"].startswith("could not determine"))
        return {i["what"] for i in items if i["kind"] == "route"}, notes

    # ---- the method checked inside the path's block (v2.2) ---------------------
    def test_method_checked_inside_a_path_block_is_a_route_on_its_own_line(self):
        server = ("const http = require('http');\nasync function handle(req, res) {\n  const p = req.url;\n  let m;\n"
                  "  if (req.method === 'POST' && p === '/api/notes') { return created(res); }\n"
                  "  if ((m = p.match(/^\\/api\\/notes\\/(\\d+)$/))) {\n"
                  "    if (!find(m[1])) return missing(res);\n"
                  "    if (req.method === 'PUT') { return update(res); }\n"
                  "    if (req.method === 'DELETE') {\n      db.prepare('DELETE FROM notes WHERE id = ?').run(m[1]);\n    }\n  }\n"
                  "  if (p === '/api/ping') {\n    if (req.method === 'GET') return pong(res);\n  }\n"
                  "  // if (p === '/api/old') { if (req.method === 'DELETE') gone(); }\n"
                  "}\nhttp.createServer(handle).listen(3000);\n")
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, {"server.js": server})
            items = inventory.scan(tmp, [])
        routes = sorted((i["what"], i["where"]) for i in items if i["kind"] == "route")
        self.assertEqual(routes, [("DELETE /api/notes/(d+)$", "server.js:9"), ("GET /api/ping", "server.js:14"),
                                  ("POST /api/notes", "server.js:5"), ("PUT /api/notes/(d+)$", "server.js:8")])
        writes = [i["where"] for i in items if i["kind"] == "data_write"]
        self.assertEqual(writes, ["server.js:10"])  # below the DELETE check, so it belongs to that route

    # ---- C# strings (N11) ----------------------------------------------------
    def test_csharp_verbatim_string_with_a_comment_opener_hides_no_action(self):
        routes, notes = self.scan({"FilesController.cs": (
            "using Microsoft.AspNetCore.Mvc;\n[ApiController]\n[Route(\"api/files\")]\n"
            "public class FilesController : ControllerBase\n{\n"
            "    [HttpGet(\"list\")]\n"
            "    public IActionResult List() { var p = Path.Combine(@\"C:\\data\\\", \"x/*.json\"); return Ok(p); }\n\n"
            "    [HttpPost(\"upload\")]\n    public IActionResult Upload() => Ok();\n\n"
            "    /* a real block comment */\n"
            "    [HttpDelete(\"{id}\")]\n    public IActionResult Remove(int id) => Ok();\n}\n")})
        self.assertEqual(routes, {"GET /api/files/list", "POST /api/files/upload", "DELETE /api/files/{id}"})
        self.assertEqual(notes, [])

    def test_csharp_raw_string_with_a_comment_opener_hides_no_action(self):
        routes, notes = self.scan({"ReportsController.cs": (
            "using Microsoft.AspNetCore.Mvc;\n[Route(\"api/reports\")]\n"
            "public class ReportsController : ControllerBase\n{\n"
            "    private const string Glob = \"\"\"\n        reports/*.csv\n        \"\"\";\n"
            "    [HttpGet(\"daily\")]\n    public IActionResult Daily() => Ok();\n"
            "    /* retired: [HttpGet(\"monthly\")] */\n"
            "    [HttpGet(\"weekly\")]\n    public IActionResult Weekly() => Ok();\n}\n")})
        self.assertEqual(routes, {"GET /api/reports/daily", "GET /api/reports/weekly"})
        self.assertEqual(notes, [])

    def test_csharp_comment_that_is_never_closed_is_reported(self):
        routes, notes = self.scan({"AController.cs": (
            "[Route(\"a\")]\npublic class AController : ControllerBase\n{\n"
            "    [HttpGet(\"x\")]\n    public IActionResult X() => Ok(); /* unterminated\n"
            "    [HttpGet(\"y\")]\n    public IActionResult Y() => Ok();\n}\n")})
        self.assertEqual(routes, {"GET /a/x", "GET /a/y"})
        self.assertEqual([path for path, _ in notes], ["AController.cs:5"])

    # ---- Spring (N66) --------------------------------------------------------
    def test_spring_mappings_are_read_from_their_arguments(self):
        routes, notes = self.scan({
            "src/main/java/x/UserController.java": (
                "package x;\n@RestController\n@RequestMapping(\"/api/users\")\npublic class UserController {\n"
                "    @GetMapping(\"/{id}\")\n    public User get(@PathVariable long id) { return null; }\n"
                "    @PostMapping(consumes = \"application/json\")\n    public User create() { return null; }\n"
                "    @GetMapping({\"/a\", \"/b\"})\n    public User multi() { return null; }\n"
                "    // @DeleteMapping(\"/legacy\")\n"
                "    /* @PutMapping(\"/old\") */\n"
                "    @RequestMapping(value = \"/m\", method = {RequestMethod.GET, RequestMethod.POST})\n    public void m() {}\n"
                "    @RequestMapping(path = \"/any\")\n    public void any() {}\n"
                "    @GetMapping(Paths.X)\n    public void computed() {}\n"
                "    @GetMapping\n    public List<User> list() { return null; }\n}\n"),
            "src/main/kotlin/x/K.kt": (
                "package x\n@RestController\n@RequestMapping(value = [\"/k\"], produces = [\"application/json\"])\n"
                "class K(private val s: S) {\n"
                "    @GetMapping(path = [\"/one\", \"/two\"])\n    fun one() = 1\n"
                "    @RequestMapping(method = [RequestMethod.DELETE])\n    fun del() {}\n}\n"),
            "src/main/java/x/C.java": (
                "@RestController\n@RequestMapping(Base.PATH)\npublic class C {\n    @PostMapping(\"/x\") public void x() {}\n}\n")})
        self.assertEqual(routes, {
            "GET /api/users/{id}", "POST /api/users", "GET /api/users/a", "GET /api/users/b",
            "GET /api/users/m", "POST /api/users/m", "ANY /api/users/any", "GET /api/users",
            "GET /k/one", "GET /k/two", "DELETE /k", "POST <unresolved prefix>/x"})
        self.assertEqual([path for path, _ in notes], ["src/main/java/x/C.java:2", "src/main/java/x/UserController.java:17"])

    # ---- Go (N67) ------------------------------------------------------------
    def test_gin_handle_takes_method_and_path_from_its_arguments(self):
        routes, notes = self.scan({"main.go": (
            "package main\nimport (\n\t\"net/http\"\n\t\"github.com/gin-gonic/gin\"\n)\nfunc main() {\n"
            "\tr := gin.Default()\n\tr.Handle(\"GET\", \"/health\", h)\n\tr.Handle(http.MethodPost, \"/items\", h)\n"
            "\tr.Handle(\"PUT\", path, h)\n\tr.GET(\"/ok\", h)\n}\n")})
        self.assertEqual(routes, {"GET /health", "POST /items", "GET /ok"})
        self.assertEqual(notes, [("main.go:10", "route path is computed")])

    # ---- JavaScript / TypeScript (N12, N68) -----------------------------------
    def test_fastify_full_route_declaration_is_read(self):
        routes, notes = self.scan({"src/index.js": (
            "import Fastify from 'fastify'\nconst fastify = Fastify()\n"
            "fastify.route({ method: 'GET', url: '/users', handler: async () => [] })\n"
            "fastify.route({ method: ['POST', 'PUT'], url: '/items', handler })\n"
            "fastify.route({ method: m, url: '/z', handler })\n")})
        self.assertEqual(routes, {"GET /users", "POST /items", "PUT /items"})
        self.assertEqual(notes, [("src/index.js:5", "route method or url is computed")])

    def test_elysia_group_prefix_is_composed(self):
        routes, notes = self.scan({"src/index.ts": (
            "import { Elysia } from 'elysia'\nconst app = new Elysia()\n"
            "  .group('/v1', (app) => app.get('/users', () => 'x').group('/admin', a => a.post('/wipe', () => 1)))\n"
            "  .group('/v2', { beforeHandle() {} }, function (g) { return g.get('/items', () => []) })\n"
            "  .group(PREFIX, (g) => g.get('/c', () => 1))\n"
            "  .group('/named', register)\n"
            "app.get('/health', () => 'ok')\n")})
        self.assertEqual(routes, {"GET /v1/users", "POST /v1/admin/wipe", "GET /v2/items",
                                  "GET <unresolved prefix>/c", "GET /health"})
        self.assertEqual(notes, [("src/index.ts:5", "group prefix is computed; its routes are listed without it"),
                                 ("src/index.ts:6", "routes of this group are listed without its prefix /named")])

    def test_routes_chained_on_an_app_are_read(self):
        routes, notes = self.scan({
            "src/a.ts": ("import { Elysia } from 'elysia'\nconst app = new Elysia()\n  .get('/a', () => 'x')\n"
                         "  .post('/b', () => 'x')\n  .listen(3000)\n"),
            "src/b.ts": "import { Elysia } from 'elysia'\nexport default new Elysia({ prefix: '/p' }).get('/c', () => 'x')\n",
            "src/c.ts": ("import { Hono } from 'hono'\nconst api = new Hono().basePath('/api').get('/d', (c) => c.text('x'))"
                         ".post('/e', h)\n"),
            "src/d.js": ("const express = require('express')\nconst app = express()\napp.route('/book').get(h).post(h)\n"
                         "app.get('/f', h).get('/g', h)\n"),
            "src/e.js": "const express = require('express')\nmodule.exports = express.Router()\n  .get('/x', h)\n"})
        self.assertEqual(routes, {"GET /a", "POST /b", "GET /p/c", "GET /api/d", "POST /api/e",
                                  "GET /book", "POST /book", "GET /f", "GET /g", "GET <unresolved prefix>/x"})
        self.assertEqual(notes, [("src/e.js:2", "router that is not mounted in this file; its routes are listed "
                                  "without their prefix")])

    # ---- Django (N10) --------------------------------------------------------
    def test_django_include_prefixes_are_composed(self):
        routes, notes = self.scan({
            "proj/urls.py": (
                "from django.urls import include, path\nfrom django.contrib import admin\n"
                "from blog import urls as blog_urls\nurlpatterns = [\n"
                "    path('admin/', admin.site.urls),\n"
                "    path('api/v1/', include('shop.urls')),\n"
                "    path('blog/', include(blog_urls)),\n"
                "    path('auth/', include('django.contrib.auth.urls')),\n"
                "    path('inline/', include([path('a/', v), path('b/', include('shop.urls'))])),\n"
                "    path('ns/', include(('shop.urls', 'shop'), namespace='s')),\n"
                "    path(NAME, v),\n"
                "    path('api/', include(router.urls)),\n"
                "]\n"),
            "shop/urls.py": "from django.urls import path\nfrom . import views\nurlpatterns = [path('orders/<int:pk>/refund/', views.refund)]\n",
            "blog/urls.py": "from django.urls import path\nurlpatterns = [path('', v), path('post/<slug>/', v)]\n"})
        self.assertEqual(routes, {
            "ANY /admin/", "ANY /api/v1/orders/<int:pk>/refund/", "ANY /blog/", "ANY /blog/post/<slug>/",
            "ANY /inline/a/", "ANY /inline/b/orders/<int:pk>/refund/", "ANY /ns/orders/<int:pk>/refund/"})
        self.assertEqual([path for path, _ in notes], ["proj/urls.py:11", "proj/urls.py:12", "proj/urls.py:8"])
        self.assertNotIn("ANY /api/v1/", routes)  # an include is not a leaf route


if __name__ == "__main__":
    unittest.main()
