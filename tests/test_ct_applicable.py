"""Tests for scripts/ct-applicable.py: which check categories apply, and why."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "ct-applicable.py")
sys.path.insert(0, os.path.join(ROOT, "tests"))
from _support import scaled  # noqa: E402

STATIC_SITE = {
    "index.html": '<!doctype html>\n<html>\n<head>\n<meta name="viewport" content="width=device-width">\n'
                  '<link rel="stylesheet" href="css/site.css">\n</head>\n<body><h1>Acme</h1></body>\n</html>\n',
    "about.html": "<!doctype html>\n<html><body><p>About us</p></body></html>\n",
    "css/site.css": "body { margin: 0 }\n\n@media (max-width: 600px) {\n  h1 { font-size: 1.2rem }\n}\n",
    # Vendored, dependency and generated folders: none of this may count.
    "node_modules/stripe/index.js": "const stripe = require('stripe');\nstripe.charges.create({});\n",
    ".venv/lib/agent.py": "import openai\nopenai.chat.completions.create(model='x')\n",
    "dist/app.js": "fetch('https://api.example.com/x');\nsetInterval(() => {}, 1000);\n",
    "build/server.py": "from flask import Flask\napp = Flask(__name__)\n@app.post('/x')\ndef x():\n    pass\n",
}

API_SERVICE = {
    "requirements.txt": "flask==3.0\nsqlalchemy>=2\nrequests\n",
    "app.py": ("from flask import Flask, request\n"
               "import requests\n"
               "from sqlalchemy import create_engine\n"
               "\n"
               "app = Flask(__name__)\n"
               "engine = create_engine('sqlite://')\n"
               "\n"
               "@app.post('/orders')\n"
               "def create_order():\n"
               "    requests.post('https://warehouse.example.com/reserve', json=request.json)\n"
               "    return {}, 201\n"),
}

TENANT_APP = {
    "package.json": json.dumps({"name": "shop", "scripts": {"cron": "node worker/jobs.js"},
                                "dependencies": {"next": "14.0.0", "react": "18.2.0", "next-auth": "4.0.0",
                                                 "@prisma/client": "5.0.0", "stripe": "14.0.0",
                                                 "bullmq": "5.0.0"}}, indent=2) + "\n",
    "app/dashboard/page.tsx": "export default function Dashboard() {\n  return <main>Orders</main>;\n}\n",
    "app/api/billing/route.ts": ("import Stripe from 'stripe';\n"
                                 "const stripe = new Stripe(process.env.STRIPE_KEY);\n"
                                 "export async function POST() {\n"
                                 "  return stripe.checkout.sessions.create({});\n"
                                 "}\n"),
    "lib/auth.ts": ("export function canManage(user, tenantId) {\n"
                    "  if (user.role === 'admin') return true;\n"
                    "  return user.tenantId === tenantId;\n"
                    "}\n"),
    "lib/session.ts": "export const session = { expiresAt: Date.now() + 3600 * 1000 };\n",
    "prisma/schema.prisma": "model Order {\n  id Int @id\n  tenantId String\n}\n",
    "worker/jobs.ts": ("import { Queue } from 'bullmq';\n"
                       "export const invoices = new Queue('invoices');\n"),
    "styles/globals.css": "@media (min-width: 768px) { .grid { display: grid } }\n",
    ".clickthrough/flows.yaml": ("version: 2\npersonas:\n  - {id: P1, name: Owner}\n"
                                 "  - {id: P2, name: Member}\n"),
}

AGENT_APP = {
    "requirements.txt": "anthropic\nfastapi\n",
    "agent.py": ("import anthropic\n"
                 "\n"
                 "client = anthropic.Anthropic()\n"
                 "TOOLS = [{'name': 'lookup_order', 'input_schema': {'type': 'object'}}]\n"
                 "\n"
                 "def answer(question):\n"
                 "    return client.messages.create(model='m', tools=TOOLS, messages=[])\n"),
    "server.py": ("from fastapi import FastAPI\n"
                  "from agent import answer\n"
                  "app = FastAPI()\n"
                  "\n"
                  "@app.post('/ask')\n"
                  "def ask(q: str):\n"
                  "    return answer(q)\n"),
}

CLI_LIBRARY = {
    "pyproject.toml": ('[project]\nname = "wordcount"\ndependencies = ["click>=8"]\n\n'
                       '[project.scripts]\nwordcount = "wordcount.cli:main"\n'),
    "wordcount/__init__.py": "",
    "wordcount/core.py": "def count(text):\n    return len(text.split())\n",
    "wordcount/cli.py": ("import click\n"
                         "from wordcount.core import count\n"
                         "\n"
                         "@click.command()\n"
                         "@click.argument('path')\n"
                         "def main(path):\n"
                         "    click.echo(count(open(path).read()))\n"),
    # Test code does not count: this would otherwise be a payments signal.
    "tests/test_cli.py": "import stripe\nstripe.Charge.create()\n",
}


# The tool never decides "does not apply". Where it once did, the row is cannot_tell with a suggestion; the tests
# compare against this marker, and verdict() checks that a suggestion never comes with another decision.
SUGGESTED = "cannot_tell, suggests: likely does not apply"


def verdict(row):
    if row.get("suggestion"):
        assert row["decision"] == "cannot_tell" and row["suggestion"] == "likely does not apply", row
        assert row["evidence"] and "person" in row["to_confirm"], row
        return SUGGESTED
    return row["decision"]


def write(root, files):
    for rel, text in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)


def run(root, *args):
    return subprocess.run([sys.executable, SCRIPT, root, *args], capture_output=True, text=True)


class Fixture(unittest.TestCase):
    FILES = {}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        write(self.root, self.FILES)

    def tearDown(self):
        self.tmp.cleanup()

    def result(self, expect_exit=0):
        out = run(self.root, "--json")
        self.assertEqual(out.returncode, expect_exit, out.stderr)
        return json.loads(out.stdout)

    def decisions(self, data):
        return {c["id"]: verdict(c) for c in data["categories"]}

    def evidence(self, data, category):
        row = next(c for c in data["categories"] if c["id"] == category)
        return {(e["path"], e["line"]) for e in row["evidence"]}


class TestStaticSite(Fixture):
    FILES = STATIC_SITE

    def test_category_table(self):
        data = self.result()
        decided = self.decisions(data)
        for category in ("browser_journeys", "accessibility", "devices"):
            self.assertEqual(decided[category], "applies", category)
        server_side = ("api_calls", "cli_commands", "network_faults", "concurrency", "background", "upgrades",
                       "external_services", "multi_user", "time_clock", "outcome_probes", "ai_agent",
                       "pairwise_config", "security")
        # A committed dist/ or build/ can hold the whole UI and was not read: no "does not apply" rests on it.
        for category in server_side:
            self.assertEqual(decided[category], "cannot_tell", category)
        self.assertFalse(data["facts"]["static_only"]["holds"])
        blocked = " ".join(data["facts"]["static_only"]["blocked_by"])
        self.assertIn("build/", blocked)
        self.assertIn("dist/", blocked)
        # The same site without them is static only.
        with tempfile.TemporaryDirectory() as root:
            write(root, {k: v for k, v in STATIC_SITE.items() if not k.startswith(("dist/", "build/"))})
            data = json.loads(run(root, "--json", "--dry-run").stdout)
        decided = self.decisions(data)
        for category in server_side:
            self.assertEqual(decided[category], SUGGESTED, category)
        # No positive reason either way: left for a person.
        self.assertEqual(decided["performance"], "cannot_tell")
        self.assertEqual(decided["localization"], "cannot_tell")
        self.assertTrue(data["facts"]["static_only"]["holds"])

    def test_evidence_lines(self):
        data = self.result()
        self.assertIn(("css/site.css", 3), self.evidence(data, "devices"))
        self.assertIn(("index.html", 4), self.evidence(data, "devices"))

    def test_vendored_and_generated_folders_give_no_signals(self):
        data = self.result()
        paths = {e["path"] for s in data["signals"].values() for e in s["evidence"]}
        for folder in ("node_modules/", ".venv/", "dist/", "build/"):
            self.assertFalse([p for p in paths if p.startswith(folder)], folder)
        for signal in ("payments", "llm", "outbound", "http_api", "jobs"):
            self.assertFalse(data["signals"][signal]["found"], signal)

    def test_writes_only_the_proposal(self):
        self.result()
        self.assertEqual(os.listdir(os.path.join(self.root, ".clickthrough")), ["applicability.yaml"])
        with open(os.path.join(self.root, ".clickthrough", "applicability.yaml"), encoding="utf-8") as handle:
            proposal = yaml.safe_load(handle)
        by_category = {e["category"]: e for e in proposal["coverage_proposal"]}
        self.assertEqual(by_category["upgrades"]["status"], "untested")   # dist/ and build/ were not read
        self.assertIn("dist/", by_category["upgrades"]["why"])
        self.assertEqual(by_category["accessibility"]["status"], "untested")
        self.assertEqual(by_category["performance"]["status"], "untested")  # cannot tell -> applies
        self.assertEqual(by_category["performance"]["proposed"], "cannot_tell")
        self.assertIn("not reviewed", proposal["status"])
        self.assertIsNone(proposal["disagreements_with_coverage"])

    def test_deterministic(self):
        self.assertEqual(run(self.root, "--json").stdout, run(self.root, "--json").stdout)


class TestApiService(Fixture):
    FILES = API_SERVICE

    def test_category_table(self):
        data = self.result()
        decided = self.decisions(data)
        # A server framework can render pages, so no UI is not established: absence of a signal is not proof.
        for category in ("browser_journeys", "accessibility", "devices"):
            self.assertEqual(decided[category], "cannot_tell", category)
        for category in ("api_calls", "network_faults", "concurrency", "upgrades", "performance",
                         "external_services", "outcome_probes", "security"):
            self.assertEqual(decided[category], "applies", category)
        for category in ("cli_commands", "background", "multi_user", "time_clock", "ai_agent", "pairwise_config",
                         "localization"):
            self.assertEqual(decided[category], "cannot_tell", category)
        self.assertFalse(data["facts"]["no_ui"]["holds"])
        self.assertIn("server framework", data["facts"]["no_ui"]["blocked_by"][0])
        row = next(c for c in data["categories"] if c["id"] == "browser_journeys")
        self.assertIn("a server can render pages", row["because"])
        self.assertFalse(data["facts"]["static_only"]["holds"])

    def test_evidence_lines(self):
        data = self.result()
        self.assertIn(("requirements.txt", 1), self.evidence(data, "api_calls"))
        self.assertIn(("app.py", 8), self.evidence(data, "api_calls"))
        self.assertIn(("requirements.txt", 2), self.evidence(data, "upgrades"))
        self.assertIn(("app.py", 2), self.evidence(data, "external_services"))

    def test_not_applicable_ui_checks_are_not_contradictions(self):
        write(self.root, {".clickthrough/coverage.yaml": (
            "version: 1\nchecks:\n"
            "  - {id: Q01, category: accessibility, status: not_applicable, reason: 'API only', flows: []}\n"
            "  - {id: Q02, category: devices, status: untested, flows: []}\n"
            "  - {id: Q05, category: background, status: not_applicable, reason: 'no jobs', flows: []}\n")})
        data = self.result(expect_exit=0)
        self.assertEqual(data["coverage"]["contradictions"], [])
        notes = "\n".join(data["coverage"]["notes"])
        self.assertIn("Q01 (accessibility) is marked not applicable; the detector found no signal", notes)
        self.assertNotIn("Q02", notes)
        self.assertIn("Q05 (background) is marked not applicable; the detector found no signal", notes)
        self.assertIn("no check for category recovery", notes)


class TestTenantWebApp(Fixture):
    FILES = TENANT_APP

    def test_category_table(self):
        data = self.result()
        decided = self.decisions(data)
        for category in ("browser_journeys", "accessibility", "devices", "api_calls", "network_faults",
                         "concurrency", "background", "upgrades", "performance", "external_services", "multi_user",
                         "time_clock", "outcome_probes", "security"):
            self.assertEqual(decided[category], "applies", category)
        for category in ("cli_commands", "ai_agent", "localization"):
            self.assertEqual(decided[category], "cannot_tell", category)

    def test_evidence_lines(self):
        data = self.result()
        multi = self.evidence(data, "multi_user")
        self.assertIn(("lib/auth.ts", 2), multi)  # user.role === 'admin'
        self.assertIn((".clickthrough/flows.yaml", 2), multi)  # two personas
        self.assertIn(("app/api/billing/route.ts", 4), self.evidence(data, "external_services"))
        self.assertIn(("worker/jobs.ts", 2), self.evidence(data, "background"))
        self.assertIn(("lib/session.ts", 1), self.evidence(data, "time_clock"))
        self.assertIn(("prisma/schema.prisma", 1), self.evidence(data, "upgrades"))
        # package.json scripts are not dependencies: "cron" there is not a jobs signal.
        jobs = data["signals"]["jobs"]["evidence"]
        self.assertFalse([e for e in jobs if e["path"] == "package.json" and "cron" in e["match"]])

    def test_contradiction_exit_code_and_nothing_edited(self):
        coverage = ("version: 1\nchecks:\n"
                    "  - {id: Q05, category: background, status: not_applicable, reason: 'no jobs here', flows: []}\n"
                    "  - {id: Q08, category: external_services, status: untested, flows: []}\n")
        write(self.root, {".clickthrough/coverage.yaml": coverage})
        data = self.result(expect_exit=3)
        [contradiction] = data["coverage"]["contradictions"]
        self.assertEqual(contradiction["check"], "Q05")
        self.assertEqual(contradiction["category"], "background")
        self.assertTrue(any(e.startswith("worker/jobs.ts:2") for e in contradiction["evidence"]))
        with open(os.path.join(self.root, ".clickthrough", "coverage.yaml"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), coverage)
        with open(os.path.join(self.root, ".clickthrough", "flows.yaml"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), TENANT_APP[".clickthrough/flows.yaml"])
        self.assertFalse(os.path.exists(os.path.join(self.root, ".clickthrough", "approvals.yaml")))
        table = run(self.root)
        self.assertEqual(table.returncode, 3)
        self.assertIn("CONTRADICTION: Q05 (background)", table.stdout)


class TestAgentApp(Fixture):
    FILES = AGENT_APP

    def test_category_table_and_evidence(self):
        data = self.result()
        decided = self.decisions(data)
        self.assertEqual(decided["ai_agent"], "applies")
        self.assertEqual(decided["security"], "applies")
        self.assertEqual(decided["api_calls"], "applies")
        self.assertEqual(decided["browser_journeys"], "cannot_tell")   # FastAPI can serve pages
        evidence = self.evidence(data, "ai_agent")
        self.assertIn(("requirements.txt", 1), evidence)
        self.assertIn(("agent.py", 1), evidence)  # import anthropic
        self.assertIn(("agent.py", 4), evidence)  # tool definition with input_schema
        self.assertIn(("agent.py", 7), evidence)  # messages.create


class TestCliLibrary(Fixture):
    FILES = CLI_LIBRARY

    def test_category_table(self):
        data = self.result()
        decided = self.decisions(data)
        self.assertEqual(decided["cli_commands"], "applies")
        for category in ("browser_journeys", "accessibility", "devices"):
            self.assertEqual(decided[category], SUGGESTED, category)
        for category in ("api_calls", "network_faults", "concurrency", "background", "upgrades", "performance",
                         "external_services", "multi_user", "time_clock", "outcome_probes", "ai_agent",
                         "pairwise_config", "security", "localization"):
            self.assertEqual(decided[category], "cannot_tell", category)

    def test_evidence_lines_and_test_code_ignored(self):
        data = self.result()
        evidence = self.evidence(data, "cli_commands")
        self.assertIn(("pyproject.toml", 3), evidence)  # click dependency
        self.assertIn(("pyproject.toml", 5), evidence)  # [project.scripts]
        self.assertIn(("wordcount/cli.py", 1), evidence)
        self.assertFalse(data["signals"]["payments"]["found"])

    def test_untested_ui_check_gets_a_note_with_the_reason(self):
        write(self.root, {".clickthrough/coverage.yaml": (
            "version: 1\nchecks:\n  - {id: Q02, category: devices, status: untested, flows: []}\n")})
        notes = "\n".join(self.result()["coverage"]["notes"])
        self.assertIn("Q02 (devices) is untested; the detector suggests it likely does not apply", notes)
        self.assertIn("A person must confirm", notes)
        self.assertIn("classified as a library or command-line tool", notes)

    def test_an_unrecognised_file_type_leaves_ui_open(self):
        for rel in ("wordcount/static/logo.png", "wordcount/page.xyz", "wordcount/run"):
            with self.subTest(rel):
                with tempfile.TemporaryDirectory() as root:
                    write(root, dict(CLI_LIBRARY, **{rel: "x\n"}))
                    data = json.loads(run(root, "--json").stdout)
                    decided = {c["id"]: verdict(c) for c in data["categories"]}
                    self.assertEqual(decided["browser_journeys"], "cannot_tell")
                    self.assertIn("does not recognise, e.g. " + rel, data["facts"]["no_ui"]["blocked_by"][0])

    def test_shebang_script_is_recognised(self):
        write(self.root, {"bin/wordcount": "#!/usr/bin/env python3\nprint(1)\n"})
        self.assertEqual(self.decisions(self.result())["browser_journeys"], SUGGESTED)

    def test_table_says_cannot_tell_means_applies(self):
        out = run(self.root)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("| CLI command flows | applies |", out.stdout)
        self.assertIn("cannot tell -> applies", out.stdout)
        self.assertIn("counts as applies until a person decides", out.stdout)


class TestServerRenderedAndNativeUi(unittest.TestCase):
    """Server-side templates, server frameworks and native UI frameworks are never read as no UI."""

    def decide(self, files):
        with tempfile.TemporaryDirectory() as root:
            write(root, files)
            out = run(root, "--json")
            self.assertEqual(out.returncode, 0, out.stderr)
            data = json.loads(out.stdout)
        return {c["id"]: verdict(c) for c in data["categories"]}, data

    def ui(self, decided):
        return {k: decided[k] for k in ("browser_journeys", "accessibility", "devices")}

    def test_laravel_blade_views(self):
        decided, data = self.decide({
            "composer.json": json.dumps({"require": {"php": "^8.2", "laravel/framework": "^11.0"}}, indent=2),
            "resources/views/welcome.blade.php": "<html><body>{{ $title }}</body></html>\n",
            "routes/web.php": "<?php\nRoute::get('/', fn () => view('welcome'));\n"})
        self.assertEqual(decided["browser_journeys"], "applies")
        self.assertEqual(decided["accessibility"], "applies")
        self.assertNotEqual(decided["devices"], SUGGESTED)
        self.assertIn("resources/views/welcome.blade.php", {e["path"] for e in data["signals"]["web_ui"]["evidence"]})

    def test_laravel_without_views_is_cannot_tell(self):
        decided, _ = self.decide({
            "composer.json": json.dumps({"require": {"laravel/framework": "^11.0"}}, indent=2),
            "app/Models/User.php": "<?php\nclass User {}\n"})
        self.assertEqual(set(self.ui(decided).values()), {"cannot_tell"})

    def test_go_server_with_html_templates(self):
        decided, _ = self.decide({
            "go.mod": "module example.com/shop\n\ngo 1.22\n",
            "main.go": ('package main\n\nimport (\n\t"html/template"\n\t"net/http"\n)\n\n'
                        'var page = template.Must(template.ParseFiles("templates/index.gohtml"))\n\n'
                        'func main() {\n\thttp.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) '
                        '{ page.Execute(w, nil) })\n\thttp.ListenAndServe(":8080", nil)\n}\n'),
            "templates/index.gohtml": "<html><body>{{ .Title }}</body></html>\n"})
        self.assertEqual(decided["browser_journeys"], "applies")
        self.assertNotIn(SUGGESTED, self.ui(decided).values())

    def test_each_server_template_family_is_ui(self):
        for rel in ("views/home.html.erb", "templates/index.tmpl", "webapp/index.jsp", "lib/web/page.html.heex",
                    "lib/web/page.html.eex", "templates/base.jinja", "templates/page.twig", "Views/Index.cshtml",
                    "views/a.hbs", "views/a.mustache", "views/a.ejs", "views/a.pug"):
            with self.subTest(rel):
                decided, _ = self.decide({"setup.cfg": "[metadata]\nname = x\n", rel: "<p>{{ x }}</p>\n"})
                self.assertEqual(decided["browser_journeys"], "applies")

    def test_php_emitting_html_is_ui(self):
        decided, data = self.decide({
            "composer.json": json.dumps({"require": {"php": "^8.2"}}, indent=2),
            "index.php": "<?php $name = 'x'; ?>\n<!doctype html>\n<div><?= $name ?></div>\n"})
        self.assertEqual(decided["browser_journeys"], "applies")
        self.assertIn(("index.php", 2), {(e["path"], e["line"]) for e in data["signals"]["web_ui"]["evidence"]})

    def test_server_frameworks_in_other_ecosystems_block_no_ui(self):
        cases = {
            "java": {"pom.xml": "<project>\n  <dependency>\n    <artifactId>spring-boot-starter-web</artifactId>\n"
                                "  </dependency>\n</project>\n",
                     "src/main/java/App.java": "class App {}\n"},
            "elixir": {"mix.exs": "defp deps do\n  [{:phoenix, \"~> 1.7\"}]\nend\n",
                       "lib/app.ex": "defmodule App do\nend\n"},
            "dotnet": {"Shop.csproj": '<Project Sdk="Microsoft.NET.Sdk.Web">\n</Project>\n',
                       "Program.cs": "class P {}\n"},
            "go": {"go.mod": "module x\n\nrequire github.com/labstack/echo/v4 v4.11.0\n", "main.go": "package main\n"},
            "kotlin": {"build.gradle.kts": 'dependencies {\n  implementation("io.ktor:ktor-server-core:2.3.0")\n}\n',
                       "src/main/kotlin/App.kt": "fun main() {}\n"},
        }
        for label, files in cases.items():
            with self.subTest(label):
                decided, data = self.decide(files)
                self.assertTrue(data["signals"]["http_api"]["found"], label)
                self.assertEqual(set(self.ui(decided).values()), {"cannot_tell"}, label)

    def test_native_ui_frameworks(self):
        cases = {
            "compose": {"build.gradle.kts": 'dependencies {\n  implementation("androidx.compose.ui:ui:1.6.0")\n}\n',
                        "src/main/kotlin/Main.kt": "fun main() {}\n"},
            "compose code": {"build.gradle.kts": "\n", "src/main/kotlin/Screen.kt": "@Composable\nfun Screen() {}\n"},
            "flutter": {"pubspec.yaml": "name: app\ndependencies:\n  flutter:\n    sdk: flutter\n"},
            "swiftui": {"Package.swift": "// swift-tools-version:5.9\n", "Sources/App/App.swift": "import SwiftUI\n"},
        }
        for label, files in cases.items():
            with self.subTest(label):
                decided, data = self.decide(files)
                self.assertTrue(data["signals"]["native_ui"]["found"], label)
                self.assertEqual(decided["accessibility"], "applies", label)
                self.assertNotEqual(decided["browser_journeys"], SUGGESTED, label)

    def test_no_manifest_is_cannot_tell(self):
        decided, data = self.decide({"tool.py": "print('hi')\n"})
        self.assertEqual(set(self.ui(decided).values()), {"cannot_tell"})
        self.assertIn("no recognised package manifest", data["facts"]["no_ui"]["blocked_by"][0])


class TestNoReasonMeansCannotTell(unittest.TestCase):
    """A wrong "does not apply" removes a check, so it needs positive evidence, listed in the proposal."""

    UI = ("browser_journeys", "accessibility", "devices")

    def decide(self, files):
        with tempfile.TemporaryDirectory() as root:
            write(root, files)
            out = run(root, "--json")
            self.assertEqual(out.returncode, 0, out.stderr)
            data = json.loads(out.stdout)
            with open(os.path.join(root, ".clickthrough", "applicability.yaml"), encoding="utf-8") as handle:
                proposal = yaml.safe_load(handle)
        for row in data["categories"]:
            self.assertIn(row["decision"], ("applies", "cannot_tell"))
            if row["suggestion"]:
                self.assertTrue(row["evidence"], row["id"])
        for entry in proposal["coverage_proposal"]:
            self.assertEqual(entry["status"], "untested")
            if entry.get("suggestion"):
                self.assertTrue(entry["evidence"], entry["category"])
        return {c["id"]: verdict(c) for c in data["categories"]}, data

    def assert_ui_open(self, decided, label):
        for category in self.UI:
            self.assertNotEqual(decided[category], SUGGESTED, "%s: %s" % (label, category))

    def test_web_apps_without_a_known_framework_keep_their_ui_checks(self):
        cases = {
            "standard-library server with a command line": {
                "pyproject.toml": ('[project]\nname = "notes"\ndependencies = []\n'
                                   '[project.scripts]\nnotes = "server:main"\n'),
                "server.py": ("import argparse\nfrom http.server import BaseHTTPRequestHandler, HTTPServer\n"
                              "ROLES = {'ann': 'admin'}\n"
                              "class Handler(BaseHTTPRequestHandler):\n"
                              "    def do_GET(self):\n"
                              "        self.wfile.write(b'<html><body><h1>Admin panel</h1><form method=post>'\n"
                              "                         b'<input name=q></form></body></html>')\n"
                              "def main():\n    argparse.ArgumentParser().parse_args()\n"
                              "    HTTPServer(('', 8000), Handler).serve_forever()\n")},
            "edge worker returning a page": {
                "package.json": json.dumps({"name": "edge", "devDependencies": {"wrangler": "^3"}}) + "\n",
                "wrangler.toml": 'name = "edge"\nmain = "src/index.js"\n',
                "src/index.js": ('export default { async fetch(request) {\n'
                                 '  return new Response("<html><body><form method=post><input name=email></form>'
                                 '</body></html>", {headers: {"content-type": "text/html"}});\n} };\n')},
            "desktop game": {
                "pyproject.toml": ('[project]\nname = "dodger"\ndependencies = ["pygame"]\n[project.scripts]\n'
                                   'dodger = "dodger.main:run"\n'),
                "dodger/main.py": "import pygame\nscreen = pygame.display.set_mode((640, 480))\n"},
            "documentation site": {
                "requirements.txt": "mkdocs\nmkdocs-material\nclick\n",
                "mkdocs.yml": "site_name: Docs\nnav:\n  - Home: index.md\n",
                "docs/index.md": "# Welcome\n"},
        }
        for label, files in cases.items():
            with self.subTest(label):
                decided, data = self.decide(files)
                self.assert_ui_open(decided, label)
                self.assertFalse(data["facts"]["no_ui"]["holds"], label)

    def test_a_library_with_no_interface_of_its_own_is_cannot_tell(self):
        decided, data = self.decide({"pyproject.toml": '[project]\nname = "lru"\ndependencies = []\n',
                                     "lru/cache.py": "class Cache:\n    pass\n"})
        self.assertEqual({decided[c] for c in self.UI}, {"cannot_tell"})
        self.assertIn("no positive sign of another interface", " ".join(data["facts"]["no_ui"]["blocked_by"]))

    def test_this_packs_demo_apps_keep_their_browser_checks(self):
        for demo in ("quickstart", "bad-day", "multi-user", "responsive"):
            with self.subTest(demo), tempfile.TemporaryDirectory() as root:
                folder = os.path.join(ROOT, "examples", demo)
                for name in os.listdir(folder):
                    if os.path.isfile(os.path.join(folder, name)):
                        with open(os.path.join(folder, name), encoding="utf-8") as handle:
                            write(root, {name: handle.read()})
                write(root, {"pyproject.toml": '[project]\nname = "demo"\ndependencies = []\n'})
                decided, _ = self.decide_in(root)
                self.assert_ui_open(decided, demo)
                self.assertEqual(decided["api_calls"], "applies", demo)   # a standard-library server

    def decide_in(self, root):
        out = run(root, "--json")
        self.assertEqual(out.returncode, 0, out.stderr)
        data = json.loads(out.stdout)
        return {c["id"]: verdict(c) for c in data["categories"]}, data

    def test_a_page_with_a_script_or_a_form_posting_elsewhere_is_not_static(self):
        sign_up = ('<!doctype html><html><body>\n<form id="f"><input name="email"><button>Sign up</button></form>\n'
                   '<script type="module">\n'
                   'import { createClient } from "https://esm.sh/@supabase/supabase-js";\n'
                   'const sb = createClient("https://x.supabase.co", "anon");\n'
                   'document.getElementById("f").onsubmit = async e => { await sb.auth.signInWithOtp({email: 1});\n'
                   '  await sb.from("signups").insert({email: 1}); };\n</script></body></html>\n')
        form = ('<html><body><form action="https://forms.example.com/f/abc" method="post">'
                '<input name="email"><button>Subscribe</button></form></body></html>\n')
        for label, page in (("inline script", sign_up), ("form posting elsewhere", form)):
            with self.subTest(label):
                decided, data = self.decide({"index.html": page})
                self.assertFalse(data["facts"]["static_only"]["holds"], label)
                for category in ("network_faults", "external_services", "multi_user", "outcome_probes", "security"):
                    self.assertNotEqual(decided[category], SUGGESTED, "%s: %s" % (label, category))
        decided, data = self.decide({"index.html": form})
        self.assertEqual(decided["external_services"], "applies")
        self.assertIn("forms.example.com", data["signals"]["outbound"]["evidence"][0]["match"])

    def test_static_and_cli_not_applicable_answers_list_their_evidence(self):
        # STATIC_SITE without its unread dist/ and build/ folders, which leave "cannot tell".
        static = {k: v for k, v in STATIC_SITE.items() if not k.startswith(("dist/", "build/"))}
        for files in (static, CLI_LIBRARY):
            decided, _ = self.decide(files)
            self.assertIn(SUGGESTED, decided.values())


class TestFilesThatAreNotTheInterface(unittest.TestCase):
    """Templates for configuration or code, general-purpose languages and generated files are not UI evidence."""

    def decide(self, files):
        with tempfile.TemporaryDirectory() as root:
            write(root, files)
            out = run(root, "--json")
            self.assertEqual(out.returncode, 0, out.stderr)
            data = json.loads(out.stdout)
        return {c["id"]: verdict(c) for c in data["categories"]}, data

    def test_configuration_templates_are_not_pages(self):
        decided, data = self.decide({
            "pyproject.toml": '[project]\nname = "deploy"\ndependencies = []\n',
            "deploy/nginx.conf.j2": "server { listen {{ port }}; }\n",
            "chart/templates/deployment.tpl": "kind: Deployment\n",
            "deploy.py": "print('deploy')\n"})
        self.assertFalse(data["signals"]["web_ui"]["found"])
        self.assertNotEqual(decided["browser_journeys"], "applies")
        self.assertNotEqual(decided["accessibility"], "applies")
        # The same engines rendering pages are still UI.
        for rel in ("templates/page.html.j2", "templates/base.jinja"):
            with self.subTest(rel):
                decided, _ = self.decide({"setup.cfg": "[metadata]\nname = x\n", rel: "<p>{{ x }}</p>\n"})
                self.assertEqual(decided["browser_journeys"], "applies")

    def test_a_swift_command_line_tool_is_not_native_ui(self):
        decided, data = self.decide({
            "Package.swift": ('// swift-tools-version:5.9\nimport PackageDescription\n'
                              'let package = Package(name: "tool", targets: [.executableTarget(name: "tool")])\n'),
            "Sources/tool/main.swift": 'print("hello")\n'})
        self.assertFalse(data["signals"]["native_ui"]["found"])
        self.assertNotEqual(decided["accessibility"], "applies")
        self.assertNotEqual(decided["devices"], "applies")

    def test_generated_client_code_templates_and_docs_are_not_signals(self):
        decided, data = self.decide({
            "pyproject.toml": '[project]\nname = "sdk"\ndependencies = ["httpx"]\n',
            "requirements-dev.txt": "typer==0.12\npytest\n",
            "templates/client.py.jinja": "class {{ name }}Client:\n    pass\n",
            "sdk/_generated/models/approval.py": "class Approval:\n    expires_at: str\n    organization_id: str\n",
            "sdk/models.py": "# Code generated by a client generator. DO NOT EDIT.\nclass Run:\n    expires_at: str\n",
            "src/schema.d.ts": "export interface Token { expires_at: string; organization_id: string }\n",
            "docs/index.html": "<html><head><meta name=\"generator\" content=\"pdoc 14\"></head><body>API</body></html>\n",
            "sdk/client.py": "import httpx\n\ndef get(url):\n    return httpx.get(url)\n"})
        for signal in ("web_ui", "cli", "expiry", "roles"):
            self.assertFalse(data["signals"][signal]["found"], signal)
        for category in ("browser_journeys", "accessibility", "cli_commands", "time_clock", "multi_user"):
            self.assertNotEqual(decided[category], "applies", category)


class TestOneWordIsNotACategory(unittest.TestCase):
    """Loose word matches, and one match raising several categories, are not evidence."""

    def decide(self, files):
        with tempfile.TemporaryDirectory() as root:
            write(root, files)
            out = run(root, "--json")
            self.assertEqual(out.returncode, 0, out.stderr)
            data = json.loads(out.stdout)
        return {c["id"]: verdict(c) for c in data["categories"]}, data

    def test_a_front_end_only_site_gets_no_server_categories(self):
        decided, data = self.decide({
            "package.json": json.dumps({"name": "portfolio", "dependencies": {"three": "0.160.0"},
                                        "devDependencies": {"vite": "5.0.0"}}) + "\n",
            "index.html": '<!doctype html><html><body><canvas id="c"></canvas><script type="module" src="/src/main.js">'
                          '</script></body></html>\n',
            "src/main.js": ("const hovered = new Set();\n"
                            "setInterval(() => spin(), 16);\n"
                            "canvas.onmouseleave = e => hovered.delete(e.target);\n"
                            "fetch(url).then(r => r.json());\n"
                            "fetch(`${BASE}/projects.json`);\n")})
        for signal in ("jobs", "persistence", "outbound"):
            self.assertFalse(data["signals"][signal]["found"], signal)
        for category in ("network_faults", "concurrency", "background", "upgrades", "time_clock", "outcome_probes",
                         "external_services"):
            self.assertNotEqual(decided[category], "applies", category)

    def test_a_worker_timer_and_a_call_to_another_site_still_count(self):
        _, data = self.decide({
            "package.json": json.dumps({"name": "desk", "dependencies": {"express": "4"}}) + "\n",
            "worker.js": "setInterval(sendDigests, 60000);\n",
            "server.js": "fetch('https://hooks.example.com/notify', {method: 'POST'});\n"})
        self.assertIn("worker.js", {e["path"] for e in data["signals"]["jobs"]["evidence"]})
        self.assertIn("server.js", {e["path"] for e in data["signals"]["outbound"]["evidence"]})

    def test_configuration_variables_are_whole_words_and_need_two(self):
        model = {"requirements.txt": "fastapi\n",
                 "config.py": ("import os\nEMBED = os.environ['HYBRID_EMBED_MODEL']\n"
                               "OTHER = os.environ['EMBEDDING_MODEL']\nPLANET = os.getenv('PLANET_NAME')\n")}
        _, data = self.decide(model)
        self.assertFalse(data["signals"]["flags"]["found"])
        _, data = self.decide({"requirements.txt": "fastapi\n", "verify.py": "import os\nos.environ.get('CT_DEMO_MODE')\n"})
        self.assertFalse(data["signals"]["flags"]["found"])   # one dimension is not a combination
        _, data = self.decide({"requirements.txt": "fastapi\n",
                               "config.py": "import os\nos.environ['PAYMENT_PROVIDER']\nos.environ['SEARCH_MODE']\n"})
        self.assertTrue(data["signals"]["flags"]["found"])

    def test_redis_as_a_job_broker_is_not_stored_data(self):
        decided, data = self.decide({
            "requirements.txt": "celery\nredis\n",
            "tasks.py": ("from celery import Celery\napp = Celery('t')\n@app.task\ndef nightly_cleanup():\n    pass\n"
                         "app.conf.beat_schedule = {'n': {'task': 'tasks.nightly_cleanup', 'schedule': 86400}}\n")})
        self.assertFalse(data["signals"]["persistence"]["found"])
        self.assertEqual(decided["background"], "applies")
        for category in ("concurrency", "upgrades", "performance", "outcome_probes"):
            self.assertNotEqual(decided[category], "applies", category)
        _, data = self.decide({"package.json": json.dumps({"name": "g", "dependencies": {"ioredis": "5"}}) + "\n",
                               "server.js": "const Redis = require('ioredis');\n"})
        self.assertTrue(data["signals"]["persistence"]["found"])   # without a queue, Redis is the data store

    def test_names_without_a_user_interface_or_server_are_cannot_tell(self):
        decided, _ = self.decide({
            "pyproject.toml": '[project]\nname = "lru"\ndependencies = []\n',
            "lru/cache.py": "class Cache:\n    def __init__(self, ttl=60):\n        self.expires_at = {}\n",
            "lru/client.py": "def list_runs(organization_id, current_user=None):\n    pass\n"})
        for category in ("time_clock", "multi_user", "security"):
            self.assertEqual(decided[category], "cannot_tell", category)

    def test_the_detector_does_not_match_its_own_pattern_tables(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "scripts"))
            for name in ("ct-applicable.py", "ct-inventory.py"):
                with open(os.path.join(ROOT, "scripts", name), encoding="utf-8") as handle:
                    write(root, {"scripts/" + name: handle.read()})
            write(root, {"pyproject.toml": '[project]\nname = "tools"\ndependencies = ["pyyaml"]\n'})
            data = json.loads(run(root, "--json").stdout)
        for signal in ("native_ui", "flags", "upload", "jobs", "payments", "messaging"):
            self.assertFalse(data["signals"][signal]["found"],
                             "%s: %s" % (signal, data["signals"][signal]["evidence"][:2]))

    def test_a_word_in_a_comment_is_not_code(self):
        decided, data = self.decide({
            "requirements.txt": "fastapi\n",
            "backend/limits.py": ("import time\nclass Limiter:\n    def check(self, key):\n"
                                  "        # LRU cap plus expiry prevent client addresses growing memory.\n"
                                  "        return time.monotonic()\n"),
            "frontend/Canvas.jsx": ("// pendingFitRef holds an expiry timestamp so a late change never re-fits.\n"
                                    "/* is_admin is not checked here */\n"
                                    "export const Canvas = () => <canvas />;\n")})
        self.assertFalse(data["signals"]["expiry"]["found"], data["signals"]["expiry"]["evidence"][:2])
        self.assertFalse(data["signals"]["roles"]["found"], data["signals"]["roles"]["evidence"][:2])
        self.assertNotEqual(decided["time_clock"], "applies")
        decided, data = self.decide({
            "requirements.txt": "fastapi\n",
            "backend/session.py": "# sessions\nsession.expires_at = now + ttl\n",
            "frontend/App.jsx": "export const App = () => <form />;\n"})
        self.assertTrue(data["signals"]["expiry"]["found"])   # the same word in code still counts
        self.assertEqual(decided["time_clock"], "applies")


class TestOnlyWhatWasReadRulesOut(unittest.TestCase):
    """A "does not apply" rests only on files that were read; anything skipped or unread leaves "cannot tell"."""

    def decide(self, files, *args):
        with tempfile.TemporaryDirectory() as root:
            write(root, files)
            out = run(root, "--json", "--dry-run", *args)
            self.assertNotIn("Traceback", out.stderr)
            data = json.loads(out.stdout)
        return {c["id"]: verdict(c) for c in data["categories"]}, data, out.returncode

    def assert_nothing_ruled_out(self, decided, data, categories=None):
        ruled_out = [c for c, d in decided.items() if d == SUGGESTED and (categories is None or c in categories)]
        self.assertEqual(ruled_out, [], {f: data["facts"][f]["blocked_by"] for f in data["facts"]})

    def test_templates_with_a_dotted_name_are_read(self):
        go = {"go.mod": "module example.com/snippets\n\ngo 1.22\n\nrequire github.com/spf13/cobra v1.8.0\n",
              "cmd/serve.go": ('package cmd\n\nimport "github.com/spf13/cobra"\n\n'
                               'var serveCmd = &cobra.Command{Use: "serve"}\n'),
              "ui/html/base.layout.tmpl": '{{define "base"}}\n<!doctype html>\n<html><body>{{template "main" .}}'
                                          '</body></html>\n{{end}}\n',
              "ui/html/home.page.tmpl": ('{{define "main"}}<form action="/snippet/create" method="POST">'
                                         '<input name="title"></form>{{end}}\n')}
        py = {"pyproject.toml": '[project]\nname = "sitegen"\n[project.scripts]\nsitegen = "sitegen:main"\n',
              "sitegen.py": "import argparse\nimport jinja2\n",
              "templates/base.layout.j2": "<html><body>{% block main %}{% endblock %}</body></html>\n"}
        for files in (go, py):
            decided, data, _ = self.decide(files)
            self.assertTrue(data["signals"]["web_ui"]["found"])
            self.assertEqual(decided["browser_journeys"], "applies")

    def test_a_generated_banner_does_not_hide_a_page_or_a_server(self):
        decided, data, _ = self.decide({
            "index.html": ("<!doctype html>\n<!-- Built from src/index.pug. Do not edit this file by hand. -->\n"
                           "<html><body><form id=signup><input name=email></form>\n<script>\n"
                           "signup.onsubmit = () => fetch('https://api.example.com/signup', {method: 'POST'});\n"
                           "</script></body></html>\n")})
        self.assertFalse(data["facts"]["static_only"]["holds"])
        self.assert_nothing_ruled_out(decided, data)
        decided, data, _ = self.decide({
            "pyproject.toml": '[project]\nname = "reportkit"\n[project.scripts]\nreportkit = "reportkit.cli:main"\n',
            "reportkit/cli.py": "import argparse\nparser = argparse.ArgumentParser()\n",
            "reportkit/dashboard.py": ('"""Web dashboard for browsing the auto-generated reports."""\n'
                                       "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
                                       'PAGE = """<!doctype html><html><body><form method="post"></form>"""\n')})
        self.assertTrue(data["signals"]["http_api"]["found"])
        self.assert_nothing_ruled_out(decided, data)

    def test_a_compiled_requirements_file_is_read(self):
        for header in ("#\n# This file is autogenerated by pip-compile with Python 3.11\n#\n",
                       "# This file was autogenerated by uv via the following command:\n#    uv pip compile\n"):
            with self.subTest(header.split()[-1]):
                _, data, _ = self.decide({"requirements.txt": header + "django==5.0\nstripe==9.0\ngoogle-genai==1.0\n",
                                          "settings.py": "INSTALLED_APPS = []\n"})
                for signal in ("http_api", "payments", "llm"):
                    self.assertTrue(data["signals"][signal]["found"], signal)

    def test_sql_placeholders_are_not_regular_expressions(self):
        _, data, code = self.decide({
            "pom.xml": "<project><artifactId>orders</artifactId></project>\n",
            "src/OrderDao.java": ('class OrderDao {\n  void add(Connection c) {\n'
                                  '    c.prepareStatement("INSERT INTO orders (sku, qty) VALUES (?, ?)");\n'
                                  '    c.prepareStatement("DELETE FROM orders WHERE id IN (?)");\n  }\n}\n'),
            ".clickthrough/coverage.yaml": ("checks:\n  - {id: Q04, category: concurrency, status: not_applicable, "
                                            "reason: nothing is stored, flows: []}\n")})
        self.assertTrue(data["signals"]["persistence"]["found"])
        self.assertEqual(code, 3)

    def test_a_long_line_or_an_oversize_page_is_not_a_static_page(self):
        script = ("<script>fetch('https://api.stripe.com/v1/charges', {method: 'POST'}); "
                  "localStorage.setItem('cart', '[]');</script>")
        one_line = "<!doctype html><html><body>" + "<p>Pay for your order today.</p>" * 30 + script + "</body></html>\n"
        self.assertGreater(len(one_line), 600)
        oversize = ("<!doctype html>\n<html><body>\n" + "<p>" + "x" * 200 + "</p>\n" * 1 + script + "\n"
                    + "<!-- %s -->\n" % ("y" * 1_700_000) + "</body></html>\n")
        for files in ({"index.html": one_line}, {"index.html": oversize}):
            decided, data, _ = self.decide(files)
            self.assertFalse(data["facts"]["static_only"]["holds"])
            self.assert_nothing_ruled_out(decided, data)

    def test_server_rendered_templates_are_not_static_pages(self):
        for files in ({"login.jsp": ('<%@ page import="java.sql.*" %>\n<% Connection c = DriverManager.getConnection('
                                     '"jdbc:mysql://db/app"); session.setAttribute("user", u); %>\n'
                                     "<html><body><form method=post><input name=pw></form></body></html>\n")},
                      {"layout/theme.liquid": ("<html><body>{{ content_for_layout }}\n<script>fetch('https://reviews."
                                               "example.com/api')</script></body></html>\n"),
                       "templates/customers/login.liquid": "<form action=\"/account/login\" method=\"post\"></form>\n"}):
            decided, data, _ = self.decide(files)
            self.assertFalse(data["facts"]["static_only"]["holds"])
            self.assert_nothing_ruled_out(decided, data)

    def test_server_code_in_other_file_types_means_not_static(self):
        page = {"index.html": '<html><body><form method="post" action="/cgi-bin/sign.pl"></form></body></html>\n'}
        for extra in ({"cgi-bin/sign.pl": "#!/usr/bin/perl\nuse DBI;\n$dbh->do('INSERT INTO guestbook VALUES (?)');\n"},
                      {"serve": ("#!/usr/bin/env python3\nfrom flask import Flask\nimport sqlite3\n"
                                 "app = Flask(__name__)\n")},
                      {"server.mts": "import http from 'node:http';\nimport Stripe from 'stripe';\n"}):
            with self.subTest(list(extra)[0]):
                decided, data, _ = self.decide(dict(page, **extra))
                self.assertFalse(data["facts"]["static_only"]["holds"])
                self.assert_nothing_ruled_out(decided, data)

    def test_a_form_tag_over_several_lines_or_with_a_protocol_relative_action_posts_elsewhere(self):
        for form in ('<form\n  method="post"\n  action="https://formspree.io/f/abcd"\n>\n',
                     '<form method="post" action="//formspree.io/f/abcd">\n'):
            with self.subTest(form):
                decided, data, _ = self.decide({"index.html": "<!doctype html>\n<html><body>\n" + form +
                                                "<input name=email></form>\n</body></html>\n"})
                self.assertTrue(data["signals"]["outbound"]["found"])
                self.assert_nothing_ruled_out(decided, data)

    def test_a_ui_in_a_shebang_script_or_an_unscanned_language_keeps_ui_open(self):
        node = {"package.json": json.dumps({"name": "notes-ui", "bin": {"notes-ui": "./notes-ui"}}) + "\n",
                "notes-ui": ("#!/usr/bin/env node\nconst http = require('http');\nhttp.createServer((req, res) => "
                             "res.end('<!doctype html><html><body><form method=post></form></body></html>'))"
                             ".listen(3000);\n")}
        shiny = {"pyproject.toml": '[project]\nname = "metrics"\n[project.scripts]\nmetrics = "tool.cli:main"\n',
                 "tool/cli.py": "import argparse\nargparse.ArgumentParser().parse_args()\n",
                 "dashboard/app.R": ('library(shiny)\nui <- fluidPage(textInput("q", "Search"))\n'
                                     "shinyApp(ui, function(input, output) {})\n")}
        for files in (node, shiny):
            decided, data, _ = self.decide(files)
            self.assert_nothing_ruled_out(decided, data, ("browser_journeys", "accessibility", "devices"))

    def test_the_written_proposal_lists_the_evidence_of_every_row(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, CLI_LIBRARY)
            self.assertEqual(run(root).returncode, 0)
            with open(os.path.join(root, ".clickthrough", "applicability.yaml"), encoding="utf-8") as handle:
                proposal = yaml.safe_load(handle)
        ruled_out = [c for c in proposal["capabilities"] if c["suggestion"]]
        self.assertTrue(ruled_out)
        for row in ruled_out:
            self.assertTrue(row.get("evidence"), row["id"])

    def test_a_dry_run_from_the_installed_location_leaves_no_bytecode(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, CLI_LIBRARY)
            bin_dir = os.path.join(root, ".clickthrough", "bin")
            os.makedirs(bin_dir)
            for name in ("ct-applicable.py", "ct-inventory.py", "ct_core.py"):
                with open(os.path.join(ROOT, "scripts", name), encoding="utf-8") as handle:
                    write(bin_dir, {name: handle.read()})
            env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
            out = subprocess.run([sys.executable, os.path.join(bin_dir, "ct-applicable.py"), root, "--dry-run"],
                                 capture_output=True, text=True, env=env)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertFalse(os.path.exists(os.path.join(bin_dir, "__pycache__")))

    def test_malformed_coverage_values_are_invalid_input_not_a_traceback(self):
        decided, data, code = None, None, None
        with tempfile.TemporaryDirectory() as root:
            write(root, {"app.py": "print('x')\n", ".clickthrough/coverage.yaml": (
                "checks:\n  - id: Q01\n    category: [accessibility, devices]\n    status: not_applicable\n")})
            out = run(root, "--dry-run")
            self.assertEqual(out.returncode, 1)
            self.assertNotIn("Traceback", out.stderr)
            self.assertIn("invalid input", out.stderr)
        decided, data, code = self.decide({
            "requirements.txt": "flask\n", "app.py": "import flask\n",
            ".clickthrough/coverage.yaml": ("checks:\n  - id: Q07\n    category: performance\n"
                                            "    status: not_applicable\n    reason: 2026-01-05\n")})
        self.assertEqual(code, 3)
        self.assertEqual(data["coverage"]["contradictions"][0]["reason"], "2026-01-05")


PLAIN_PAGE = {"index.html": "<!doctype html>\n<html><body><h1>Cafe</h1><p>Open daily.</p></body></html>\n",
              "style.css": "body { margin: 0 }\n"}
CLI_TOOL = {"pyproject.toml": '[project]\nname = "tool"\n[project.scripts]\ntool = "tool.cli:main"\n',
            "tool/__init__.py": "", "tool/cli.py": "import argparse\nargparse.ArgumentParser().parse_args()\n"}


class TestDoesNotApplyIsAnAllowList(unittest.TestCase):
    """static_only and no_ui hold only when every file and folder was walked and is on a short list of inert kinds."""

    def result(self, files, setup=None, env=None):
        with tempfile.TemporaryDirectory() as root:
            write(root, files)
            undo = setup(root) if setup else None
            try:
                out = subprocess.run([sys.executable, SCRIPT, root, "--json", "--dry-run"], capture_output=True,
                                     text=True, timeout=60, env=env)
            finally:
                if callable(undo):
                    undo()
            self.assertNotIn("Traceback", out.stderr)
            data = json.loads(out.stdout)
        return {c["id"]: verdict(c) for c in data["categories"]}, data

    def assert_open(self, files, fact, setup=None, named=None):
        decided, data = self.result(files, setup)
        self.assertFalse(data["facts"][fact]["holds"], data["facts"][fact])
        self.assertNotIn(SUGGESTED, decided.values())
        if named:
            self.assertIn(named, " ".join(data["facts"][fact]["blocked_by"]))

    def test_controls_still_hold(self):
        _, data = self.result(PLAIN_PAGE)
        self.assertTrue(data["facts"]["static_only"]["holds"])
        _, data = self.result(CLI_TOOL)
        self.assertTrue(data["facts"]["no_ui"]["holds"])

    def test_the_packs_own_folders_do_not_block_a_suggestion(self):
        # install.sh always writes .clickthrough-backups/; the legacy audit folders are the pack's own too.
        own = {".clickthrough-backups/0a1b/flows.yaml": "flows: []\n", "userflow-tests/F1.py": "print(1)\n",
               ".userflow/flows.yaml": "flows: []\n"}
        _, data = self.result(dict(CLI_TOOL, **own))
        self.assertTrue(data["facts"]["no_ui"]["holds"], data["facts"]["no_ui"])

    def test_scripts_and_server_files_with_neutral_names_are_not_inert(self):
        for rel, text in (("serve.ps1", "$l = New-Object System.Net.HttpListener\nInvoke-RestMethod https://hooks"
                                        ".slack.com/x\n"),
                          ("start.bat", "python -m http.server\ncurl -X POST https://hooks.example.com/x\n"),
                          (".htaccess", "AuthType Basic\nRequire valid-user\nRewriteRule ^api/(.*) https://api"
                                        ".example.com/$1 [P]\n"),
                          (".github/workflows/uptime.yml", "on:\n  schedule:\n    - cron: '*/5 * * * *'\n")):
            with self.subTest(rel):
                self.assert_open(dict(PLAIN_PAGE, **{rel: text}), "static_only", named=rel)
        self.assert_open(dict(CLI_TOOL, **{"windows/BackupCtl.ps1": "Add-Type -AssemblyName System.Windows.Forms\n"}),
                         "no_ui", named="windows/BackupCtl.ps1")

    def test_a_utf16_page_is_decoded_and_a_non_utf8_page_is_not_inert(self):
        page = ('<!doctype html><html><body><form action="https://formspree.io/f/x" method="post"></form>'
                '<script>fetch("https://api.example.com/hit")</script></body></html>\n')

        def utf16(root):
            with open(os.path.join(root, "index.html"), "wb") as handle:
                handle.write(("﻿" + page).encode("utf-16-le"))

        def latin1(root):
            with open(os.path.join(root, "index.html"), "wb") as handle:
                handle.write("<html><body><p>Caf\xe9</p></body></html>\n".encode("latin-1"))

        decided, data = self.result({"style.css": "p {}\n"}, utf16)
        self.assertTrue(data["signals"]["outbound"]["found"])
        self.assertNotIn(SUGGESTED, decided.values())
        self.assert_open({"style.css": "p {}\n"}, "static_only", latin1, named="index.html")

    def test_handlers_forms_and_formaction_make_a_page_not_static(self):
        for body in ('<button onclick="navigator.sendBeacon(\'https://c.example.com/s\')">Go</button>',
                     '<form name="contact" method="POST" data-netlify="true"><input name="e"></form>',
                     '<form method="post"><button formaction="https://formspree.io/f/x">Send</button></form>',
                     '<form method="post" action="/api/login"><input type="password" name="pw"></form>',
                     '<a href="javascript:save()">Save</a>'):
            with self.subTest(body[:30]):
                self.assert_open({"index.html": "<html><body>%s</body></html>\n" % body, "style.css": "a {}\n"},
                                 "static_only", named="index.html")

    def test_forms_posting_elsewhere_in_other_shapes_are_outbound(self):
        for form in ('<form method="post"><button formaction="https://formspree.io/f/x">Send</button></form>',
                     '<form method="post" action=" https://formspree.io/f/x"></form>',
                     '<form title="Name > email" method="post" action="https://formspree.io/f/x"></form>'):
            with self.subTest(form[:40]):
                _, data = self.result({"index.html": "<html><body>%s</body></html>\n" % form})
                self.assertTrue(data["signals"]["outbound"]["found"])

    def test_a_long_minified_page_with_a_handler_is_not_static(self):
        page = ("<!doctype html><html><body>" + "<p>Vote for the next topic.</p>" * 35 +
                "<button onclick=\"fetch('https://api.example.com/vote', {method:'POST'})\">Vote</button></body>"
                "</html>\n")
        self.assertGreater(len(page), 600)
        self.assert_open({"index.html": page}, "static_only")

    def test_media_archives_and_feeds_are_inert_for_a_static_site(self):
        for rel in ("video.mov", "media/intro.m4a", "media/intro.vtt", "downloads/brochure.zip", "feed.rss",
                    "feed.atom", "Thumbs.db"):
            with self.subTest(rel):
                _, data = self.result(dict(PLAIN_PAGE, **{rel: "x"}))
                self.assertTrue(data["facts"]["static_only"]["holds"], data["facts"]["static_only"]["blocked_by"])

    def test_a_named_pipe_is_never_opened(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("no named pipes here")
        self.assert_open(PLAIN_PAGE, "static_only", lambda root: os.mkfifo(os.path.join(root, "events.py")),
                         named="events.py")

    def test_an_unprintable_reason_still_reports_the_contradiction(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, {"requirements.txt": "flask\n", "app.py": "from flask import Flask\n",
                         ".clickthrough/coverage.yaml": ("checks:\n  - {id: Q07, category: performance, "
                                                         "status: not_applicable, reason: 'très petit'}\n")})
            out = subprocess.run([sys.executable, SCRIPT, root, "--dry-run"], capture_output=True, text=True,
                                 errors="replace", env=dict(os.environ, PYTHONIOENCODING="ascii"))
        self.assertNotIn("Traceback", out.stderr)
        self.assertEqual(out.returncode, 3)
        self.assertIn("CONTRADICTION", out.stdout)

    def test_skipped_linked_and_unlistable_folders_are_named(self):
        server = "#!/usr/bin/env python3\nfrom flask import Flask\napp = Flask(__name__)\n"
        self.assert_open(dict(PLAIN_PAGE, **{"bin/serve": server}), "static_only", named="bin")
        self.assert_open(dict(PLAIN_PAGE, **{"bin/server.py": server}), "static_only", named="bin")
        self.assert_open(dict(CLI_TOOL, **{"bin/queue-peek.js": "require('http').createServer().listen(3)\n"}),
                         "no_ui", named="bin")
        self.assert_open(dict(PLAIN_PAGE, **{"customer-stories.html": "<html><body><script>x()</script></body>"
                                                                      "</html>\n"}),
                         "static_only", named="customer-stories.html")

        elsewhere = tempfile.TemporaryDirectory()
        self.addCleanup(elsewhere.cleanup)
        write(elsewhere.name, {"index.html": "<html><body>UI</body></html>\n"})

        def link(root):
            os.symlink(elsewhere.name, os.path.join(root, "webui"))
        self.assert_open(CLI_TOOL, "no_ui", link, named="webui")

        if hasattr(os, "geteuid") and os.geteuid() == 0:
            return   # root can list any folder

        def locked(root):
            os.makedirs(os.path.join(root, "site", "admin"))
            write(root, {"site/admin/save.php": "<?php file_put_contents('x', $_POST['x']);\n"})
            os.chmod(os.path.join(root, "site", "admin"), 0)
            return lambda: os.chmod(os.path.join(root, "site", "admin"), 0o755)
        decided, data = self.result(PLAIN_PAGE, locked)
        self.assertFalse(data["facts"]["static_only"]["holds"])
        self.assertIn("site/admin", " ".join(data["facts"]["static_only"]["blocked_by"]))

    def test_sql_casts_are_not_regular_expressions(self):
        _, data = self.result({"pom.xml": "<project><artifactId>e</artifactId></project>\n",
                               "src/Dao.java": ('class Dao { void a(Connection c) {\n'
                                                '  c.prepareStatement("INSERT INTO events (payload) VALUES (?::jsonb)");'
                                                '\n} }\n')})
        self.assertTrue(data["signals"]["persistence"]["found"])

    def test_a_template_with_any_markup_is_a_page(self):
        decided, data = self.result({
            "go.mod": "module example.com/board\n\nrequire github.com/spf13/cobra v1.8.0\n",
            "cmd/serve.go": 'package cmd\nimport "github.com/spf13/cobra"\nvar c = &cobra.Command{Use: "serve"}\n',
            "ui/html/board.page.tmpl": ('{{define "board"}}<title>Board</title><canvas id="board"></canvas>'
                                        '<script src="/static/board.js"></script>{{end}}\n')})
        self.assertTrue(data["signals"]["web_ui"]["found"])
        self.assertNotEqual(decided["browser_journeys"], SUGGESTED)

    def test_build_output_folders_are_named_not_silent(self):
        self.assert_open(dict(PLAIN_PAGE, **{"dist/index.html": "<html><body><script>fetch('/api')</script>"
                                                                "</body></html>\n"}),
                         "static_only", named="dist/")
        self.assert_open(dict(CLI_TOOL, **{"build/server.py": ("from http.server import HTTPServer\n"
                                                               "HTTPServer(('', 80), None).serve_forever()\n")}),
                         "no_ui", named="build/")

    def test_a_dependency_the_scan_does_not_know_keeps_ui_open(self):
        self.assert_open({"Gemfile": 'source "https://rubygems.org"\ngem "thor"\ngem "glimmer-dsl-libui"\n',
                          "lib/timer_app.rb": ('require "thor"\nclass TimerApp < Thor\n  desc "start", "open"\n'
                                               '  def start\n    window("Tea", 300, 120) { button("Start") }.show\n'
                                               '  end\nend\n')},
                         "no_ui", named="glimmer-dsl-libui")

    def test_more_ui_toolkits_are_known(self):
        for rel, text in (("tool/gui.py", "import customtkinter\napp = customtkinter.CTk()\napp.mainloop()\n"),
                          ("tool/web.py", "from nicegui import ui\nui.run(port=8080)\n"),
                          ("tool/win.py", "import wx\nframe = wx.Frame(None)\n")):
            with self.subTest(rel):
                self.assert_open(dict(CLI_TOOL, **{rel: text}), "no_ui")


def run_bounded(root, *args, timeout=90):
    """Run the script with a time limit (scaled for a loaded machine): a hang is a failure, not a stuck suite."""
    limit = scaled(timeout)
    try:
        return subprocess.run([sys.executable, SCRIPT, root, *args], capture_output=True, text=True, timeout=limit)
    except subprocess.TimeoutExpired:
        raise AssertionError("ct-applicable.py did not finish within %g seconds" % limit) from None


def fifo_or_skip(test, path):
    if not hasattr(os, "mkfifo"):
        test.skipTest("no named pipes here")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.mkfifo(path)


class TestOnlyAppliesOrCannotTell(unittest.TestCase):
    """The tool never rules a category out. A reason to think one does not apply is a suggestion for a person."""

    def test_no_output_says_does_not_apply_or_marks_not_applicable(self):
        static = {k: v for k, v in STATIC_SITE.items() if not k.startswith(("dist/", "build/"))}
        for label, files in (("static site", static), ("command-line tool", CLI_LIBRARY)):
            with self.subTest(label), tempfile.TemporaryDirectory() as root:
                write(root, files)
                out = run(root, "--json")
                self.assertEqual(out.returncode, 0, out.stderr)
                table = run(root, "--dry-run").stdout
                with open(os.path.join(root, ".clickthrough", "applicability.yaml"), encoding="utf-8") as handle:
                    text = handle.read()
                proposal = yaml.safe_load(text)
                data = json.loads(out.stdout)
                for output in (out.stdout, table, text):
                    self.assertNotIn("does_not_apply", output)
                    self.assertNotIn("| does not apply |", output)
                self.assertEqual({c["decision"] for c in data["categories"]} - {"applies", "cannot_tell"}, set())
                suggested = [c for c in data["categories"] if c["suggestion"]]
                self.assertTrue(suggested)
                for row in suggested:
                    self.assertEqual(row["decision"], "cannot_tell")
                    self.assertEqual(row["suggestion"], "likely does not apply")
                    self.assertTrue(row["evidence"])
                    self.assertIn("ct-approve.py plan --by", row["to_confirm"])
                for entry in proposal["coverage_proposal"]:
                    self.assertEqual(entry["status"], "untested", entry)
                    self.assertNotIn("reason", entry)
                    self.assertIn(entry["proposed"], ("applies", "cannot_tell"))
                with_suggestion = [e for e in proposal["coverage_proposal"] if e.get("suggestion")]
                self.assertTrue(with_suggestion)
                for entry in with_suggestion:
                    self.assertTrue(entry["evidence"])
                    self.assertIn("person", entry["to_confirm"])
                self.assertIn("suggests: likely does not apply; a person must confirm", table)


class TestCheapDetectionFixes(unittest.TestCase):
    def result(self, files):
        with tempfile.TemporaryDirectory() as root:
            write(root, files)
            out = run_bounded(root, "--json", "--dry-run")
            self.assertEqual(out.returncode, 0, out.stderr)
            data = json.loads(out.stdout)
        return {c["id"]: verdict(c) for c in data["categories"]}, data

    def test_a_file_named_like_a_licence_is_read_by_its_type(self):
        php = ('<?php session_start(); $db = new PDO("mysql:host=x"); $db->exec("INSERT INTO orders (id) VALUES (1)");'
               ' ?>\n<form method="post"><input type="password" name="password"></form>\n')
        for rel, text in (("license.php", php),
                          ("licenses.html", '<html><body><form action="https://api.stripe.com/v1/charges" '
                                            'method="post"></form></body></html>\n')):
            with self.subTest(rel):
                decided, data = self.result({"index.html": PLAIN_PAGE["index.html"], rel: text})
                self.assertFalse(data["facts"]["static_only"]["holds"], data["facts"]["static_only"])
                self.assertNotIn(SUGGESTED, decided.values())
        decided, data = self.result(dict(CLI_TOOL, **{"tool/license_dialog.py": (
            "import tkinter as tk\n\ndef run():\n    root = tk.Tk()\n    root.mainloop()\n")}))
        self.assertFalse(data["facts"]["no_ui"]["holds"])
        self.assertNotEqual(decided["browser_journeys"], SUGGESTED)
        # A licence text is still inert.
        _, data = self.result(dict(PLAIN_PAGE, **{"LICENSE-MIT": "MIT License\n", "COPYING.txt": "GPL\n"}))
        self.assertTrue(data["facts"]["static_only"]["holds"], data["facts"]["static_only"]["blocked_by"])

    def test_every_name_of_a_python_import_counts(self):
        for line, signal in (("import sys, tkinter", "native_ui"), ("try: import tkinter as tk", "native_ui"),
                             ("import os, flask", "http_api"), ('ui = importlib.import_module("tkinter")', "native_ui"),
                             ('ui = __import__("tkinter")', "native_ui"), ("import os; import tkinter", "native_ui"),
                             ("    import tkinter.ttk as ttk", "native_ui")):
            with self.subTest(line):
                decided, data = self.result(dict(CLI_TOOL, **{"tool/gui.py": line + "\n"}))
                self.assertTrue(data["signals"][signal]["found"], line)
                self.assertFalse(data["facts"]["no_ui"]["holds"], line)
                self.assertNotIn(SUGGESTED, [decided[c] for c in ("browser_journeys", "accessibility", "devices")])


class TestNeverHangsOrCrashes(unittest.TestCase):
    def test_a_named_pipe_at_the_registry_paths_is_invalid_input_not_a_hang(self):
        for name in ("coverage.yaml", "flows.yaml"):
            with self.subTest(name), tempfile.TemporaryDirectory() as root:
                write(root, PLAIN_PAGE)
                fifo_or_skip(self, os.path.join(root, ".clickthrough", name))
                out = run_bounded(root, "--dry-run", timeout=30)
                self.assertEqual(out.returncode, 1, out.stderr)
                self.assertIn("not a regular file", out.stderr)

    def test_pipes_and_links_to_pipes_are_never_opened_by_the_code_map(self):
        # Each alone: a pipe the walk itself meets would hide these (it once turned the code map off).
        for rel in ("site-packages/x.py", "generated/x.py", "x.py (a link to a pipe outside)"):
            with self.subTest(rel), tempfile.TemporaryDirectory() as outside, \
                    tempfile.TemporaryDirectory() as root:
                if rel.startswith("x.py"):
                    fifo_or_skip(self, os.path.join(outside, "pipe"))
                    os.symlink(os.path.join(outside, "pipe"), os.path.join(root, "x.py"))
                else:
                    fifo_or_skip(self, os.path.join(root, rel))
                write(root, {"a.py": "print(1)\n"})
                out = run_bounded(root, "--json", "--dry-run", timeout=30)
                self.assertEqual(out.returncode, 0, out.stderr)

    def test_a_socket_or_pipe_keeps_the_code_map_and_the_contradiction(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, {"store.py": 'def purge(db, user_id):\n    db.execute("DELETE FROM users WHERE id = ?", '
                                     '(user_id,))\n',
                         ".clickthrough/coverage.yaml": "version: 1\nchecks:\n  - {id: Q04, category: concurrency, "
                                                        "status: not_applicable, reason: 'nothing is stored'}\n"})
            fifo_or_skip(self, os.path.join(root, "tmp", "sockets", "puma.sock"))
            out = run_bounded(root, "--json", "--dry-run", timeout=30)
            self.assertEqual(out.returncode, 3, out.stderr)
            data = json.loads(out.stdout)
            self.assertTrue(data["signals"]["persistence"]["found"])
            self.assertEqual(data["coverage"]["contradictions"][0]["check"], "Q04")

    def test_long_repeated_text_does_not_make_the_scan_quadratic(self):
        files = {"r1/index.html": "<html><head><meta " + 'name="generator" ' * 20000 + "></head><body><p>x</p>"
                                  "</body></html>",
                 "r2/gen.py": "# " + "code generated " * 40000,
                 "r3/index.html": "<html><body><form 'x action=\"" + " " * 300000 + "'></form></body></html>"}
        with tempfile.TemporaryDirectory() as root:
            write(root, files)
            out = run_bounded(root, "--json", "--dry-run", timeout=40)
            self.assertEqual(out.returncode, 0, out.stderr)

    def test_slow_files_in_the_code_map_are_left_out_and_named(self):
        files = {"package.json": '{"name": "x"}\n',
                 "r4/app.jsx": 'import {Route} from "react-router-dom";\n' + "<Route\n" * 15000,
                 "r5/app.js": "\n" * 150000 + "const a = 1;\n",
                 "r6/app.js": "export { a,\n" * 30000,
                 "server.js": "const express = require('express');\nconst app = express();\napp.post('/x', h);\n"}
        with tempfile.TemporaryDirectory() as root:
            write(root, files)
            out = run_bounded(root, "--json", "--dry-run", timeout=120)
            self.assertEqual(out.returncode, 0, out.stderr)
            data = json.loads(out.stdout)
            left_out = {i["path"] for i in data["scanned"]["code_map_left_out"]}
            self.assertTrue(left_out <= {"r4/app.jsx", "r5/app.js", "r6/app.js"}, left_out)
            self.assertTrue(data["signals"]["http_api"]["found"])   # the rest still counts

    def test_unexpected_shapes_and_deep_nesting_are_answers_not_tracebacks(self):
        cases = {"package.json list": {"package.json": "[1, 2]\n", "a.js": "console.log(1)\n"},
                 "pyproject project string": {"pyproject.toml": 'project = "x"\n', "a.py": "print(1)\n"},
                 "poetry string": {"pyproject.toml": '[project.optional-dependencies]\ndev = "pytest"\n[tool]\n'
                                                     'poetry = "x"\n', "a.py": "print(1)\n"},
                 "cargo dependencies number": {"Cargo.toml": "dependencies = 1\n", "src/main.rs": "fn main() {}\n"},
                 "vercel list": {"vercel.json": "[]\n", "a.js": "console.log(1)\n"},
                 "vercel crons null": {"vercel.json": '{"crons": null}\n', "a.js": "console.log(1)\n"},
                 "deep python": {"deep.py": "x = (\n" + "1+\n" * 60000 + "1)\n",
                                 "app.py": "from flask import Flask\napp = Flask(__name__)\n"}}
        for label, files in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as root:
                write(root, files)
                out = run_bounded(root, "--json", "--dry-run", timeout=60)
                self.assertNotIn("Traceback", out.stderr)
                self.assertEqual(out.returncode, 0, out.stderr)
                json.loads(out.stdout)
        with tempfile.TemporaryDirectory() as root:
            write(root, {".clickthrough/coverage.yaml": "checks: " + "[" * 5000 + "]" * 5000 + "\n"})
            out = run_bounded(root, "--dry-run", timeout=60)
            self.assertEqual(out.returncode, 1)
            self.assertNotIn("Traceback", out.stderr)
            self.assertIn("invalid input", out.stderr)

    def test_a_reason_that_does_not_hold_is_always_named(self):
        for files, fact in (({"index.html": PLAIN_PAGE["index.html"]}, "no_ui"),
                            ({"README.md": "# hi\n", "style.css": "body{color:red}\n"}, "static_only"),
                            ({}, "static_only")):
            with self.subTest(fact=fact, files=sorted(files)), tempfile.TemporaryDirectory() as root:
                write(root, files)
                data = json.loads(run_bounded(root, "--json", "--dry-run").stdout)
                self.assertFalse(data["facts"][fact]["holds"])
                self.assertTrue(data["facts"][fact]["blocked_by"])


class TestTheProposalIsWrittenOnlyInsideTheProject(unittest.TestCase):
    def test_a_linked_proposal_file_or_folder_is_refused(self):
        with tempfile.TemporaryDirectory() as outside, tempfile.TemporaryDirectory() as root:
            victim = os.path.join(outside, "victim.txt")
            with open(victim, "w", encoding="utf-8") as handle:
                handle.write("precious\n")
            write(root, PLAIN_PAGE)
            os.makedirs(os.path.join(root, ".clickthrough"))
            os.symlink(victim, os.path.join(root, ".clickthrough", "applicability.yaml"))
            out = run_bounded(root)
            self.assertEqual(out.returncode, 2, out.stderr)
            self.assertIn("symbolic link", out.stderr)
            with open(victim, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "precious\n")
        with tempfile.TemporaryDirectory() as outside, tempfile.TemporaryDirectory() as root:
            write(root, PLAIN_PAGE)
            os.symlink(outside, os.path.join(root, ".clickthrough"))
            out = run_bounded(root)
            self.assertEqual(out.returncode, 2, out.stderr)
            self.assertEqual(os.listdir(outside), [])

    def test_an_ordinary_run_replaces_the_proposal_and_leaves_no_temporary_file(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, PLAIN_PAGE)
            self.assertEqual(run_bounded(root).returncode, 0)
            self.assertEqual(run_bounded(root).returncode, 0)
            self.assertEqual(os.listdir(os.path.join(root, ".clickthrough")), ["applicability.yaml"])


class TestFourthReview(unittest.TestCase):
    def result(self, files, *args, expect=0, setup=None):
        with tempfile.TemporaryDirectory() as root:
            write(root, files)
            if setup:
                setup(root)
            out = run_bounded(root, "--json", *(args or ("--dry-run",)))
            self.assertEqual(out.returncode, expect, out.stderr)
            self.assertNotIn("Traceback", out.stderr)
            data = json.loads(out.stdout)
        return {c["id"]: verdict(c) for c in data["categories"]}, data

    def test_a_compact_package_json_still_contradicts_a_person_set_not_applicable(self):
        coverage = ("checks:\n  - {id: Q05, category: background, status: not_applicable, reason: 'no jobs', "
                    "flows: []}\n")
        _, data = self.result({"package.json": '{"name":"app","dependencies":{"bullmq":"^5"}}',
                               ".clickthrough/coverage.yaml": coverage}, expect=3)
        self.assertEqual(data["coverage"]["contradictions"][0]["check"], "Q05")
        self.assertIn("package.json:1", data["coverage"]["contradictions"][0]["evidence"][0])

    def test_a_declared_ui_dependency_blocks_the_suggestion_on_one_line_too(self):
        decided, data = self.result({
            "package.json": '{"name":"t","bin":{"t":"bin/cli.js"},"dependencies":{"commander":"^12",'
                            '"react":"^18","electron":"^30"}}',
            "bin/cli.js": '#!/usr/bin/env node\nconst { program } = require("commander");\nprogram.parse();\n'})
        self.assertFalse(data["facts"]["no_ui"]["holds"])
        for category in ("browser_journeys", "accessibility"):
            self.assertEqual(decided[category], "applies", category)
        self.assertIn(("package.json", 1), {(e["path"], e["line"]) for e in data["signals"]["cli"]["evidence"]})
        # The name of a script or another key is not a dependency.
        _, data = self.result({"package.json": '{"name":"t","scripts":{"react":"x"},"dependencies":{"chalk":"^5"}}',
                               "index.js": "console.log(1)\n"})
        self.assertFalse(data["signals"]["web_ui"]["found"])

    def test_swift_and_dart_interface_imports_still_count(self):
        for rel, text in (("Sources/Menu/main.swift", "import Cocoa\n\nlet app = NSApplication.shared\napp.run()\n"),
                          ("Sources/App/App.swift", "@testable import AppKit\n"),
                          ("Sources/Watch/Face.swift", "import WatchKit\n"),
                          ("Sources/Game/Scene.swift", "import class SpriteKit.SKView\n"),
                          ("lib/main.dart", "import 'dart:html';\n"),
                          ("lib/app.dart", "import 'package:flutter_bloc/flutter_bloc.dart';\n")):
            with self.subTest(rel):
                manifest = {"Package.swift": "// swift-tools-version:5.9\n"} if rel.endswith(".swift") else \
                    {"pubspec.yaml": "name: app\n"}
                decided, data = self.result(dict(manifest, **{rel: text}))
                self.assertTrue(data["signals"]["native_ui"]["found"], rel)
                self.assertEqual(decided["accessibility"], "applies")
        # A Swift command-line tool is still not a user interface.
        _, data = self.result({"Package.swift": "// swift-tools-version:5.9\n",
                               "Sources/Tool/main.swift": "import Foundation\nprint(CommandLine.arguments)\n"})
        self.assertFalse(data["signals"]["native_ui"]["found"])

    def test_a_form_feed_does_not_shift_line_numbers(self):
        views = ("from django.core import mail\nfrom django.http import HttpResponse\n\x0c\n\n"
                 "def contact(request):\n    # notify the owner\n"
                 "    mail.send_mail(\"New message\", request.POST[\"body\"], \"site@example.com\", [\"o@example.com\"])\n"
                 "    return HttpResponse(\"sent\")\n")
        decided, data = self.result({"requirements.txt": "django\n", "site/views.py": views})
        self.assertIn(("site/views.py", 7), {(e["path"], e["line"]) for e in data["signals"]["messaging"]["evidence"]})
        self.assertEqual(decided["external_services"], "applies")
        app = "a = 1\n\x0c\nb = ' '\n\x85\nf = request.files\n"
        _, data = self.result({"requirements.txt": "flask\n", "app.py": app})
        self.assertEqual([(e["path"], e["line"]) for e in data["signals"]["upload"]["evidence"]], [("app.py", 5)])

    def test_a_contradiction_is_reported_when_the_proposal_cannot_be_written(self):
        files = {"package.json": '{\n  "dependencies": {\n    "express": "^4"\n  }\n}\n',
                 "server.js": "const express = require('express');\nconst app = express();\napp.listen(3000);\n",
                 ".clickthrough/coverage.yaml": ("checks:\n  - {id: Q03, category: recovery, status: not_applicable, "
                                                 "reason: 'nothing stored', flows: []}\n")}

        def link(root):
            os.symlink(os.path.join(root, "elsewhere"), os.path.join(root, ".clickthrough", "applicability.yaml"))
        _, data = self.result(files, "--json", expect=3, setup=link)
        self.assertEqual(data["coverage"]["contradictions"][0]["check"], "Q03")
        self.assertIsNone(data["proposal"])
        with tempfile.TemporaryDirectory() as root:
            write(root, files)
            link(root)
            out = run_bounded(root)
            self.assertEqual(out.returncode, 3)
            self.assertIn("CONTRADICTION: Q03", out.stdout)
            self.assertIn("cannot write", out.stderr)
        # Without a contradiction a failed write is still exit 2.
        _, data = self.result({"index.html": "<p>x</p>\n"}, "--json", expect=2, setup=lambda root: (
            os.makedirs(os.path.join(root, ".clickthrough")),
            os.symlink(os.path.join(root, "x"), os.path.join(root, ".clickthrough", "applicability.yaml"))))

    def test_time_and_expiry_names_the_surface_it_needs(self):
        decided, data = self.result({"requirements.txt": "fastapi\n",
                                     "app/main.py": ("from fastapi import FastAPI\napp = FastAPI()\n"
                                                     "ACCESS_TOKEN_EXPIRE_MINUTES = 30\n"
                                                     "@app.get('/x')\ndef x():\n    return {'expires_at': 1}\n")})
        self.assertEqual(decided["api_calls"], "applies")
        row = next(c for c in data["categories"] if c["id"] == "time_clock")
        self.assertEqual(row["decision"], "cannot_tell")
        self.assertIn("no user interface was found", row["because"])
        self.assertNotIn("or server", row["because"])


ALIAS_BOMB = "a0: &a0 [x, x]\n" + "".join("a%d: &a%d [*a%d, *a%d]\n" % (n, n, n - 1, n - 1) for n in range(1, 33))


class TestFifthReview(unittest.TestCase):
    """Inputs that once made a run take minutes, hang or use unbounded memory, and a lost contradiction."""

    def run_files(self, files, *args, timeout=30, expect=0):
        with tempfile.TemporaryDirectory() as root:
            write(root, files)
            out = run_bounded(root, "--json", "--dry-run", *args, timeout=timeout)
        self.assertNotIn("Traceback", out.stderr)
        self.assertEqual(out.returncode, expect, out.stderr[-2000:])
        return json.loads(out.stdout) if out.stdout else None

    def test_an_unclosed_quote_before_backslashes_does_not_backtrack(self):
        data = self.run_files({"pay.py": 'x = stripe.Charge "' + "\\" * 60 + "\n"})
        self.assertTrue(data["signals"]["payments"]["found"])

    def test_many_script_tags_or_forms_in_one_page_are_linear(self):
        data = self.run_files({"index.html": "<html><body>" + "<script\n" * 170000 + "</body></html>",
                               "forms.html": '<form action="//x.example">\n' * 50000})   # 1.4 MB, under the size limit
        self.assertEqual(data["signals"]["ui_hint"]["evidence"][0]["line"], 1)
        self.assertEqual(data["signals"]["ui_hint"]["evidence"][1]["line"], 2)
        self.assertEqual([e["line"] for e in data["signals"]["outbound"]["evidence"][:2]], [1, 2])

    def test_many_unknown_dependencies_are_linear(self):
        data = self.run_files({"requirements.txt": "".join("zq%d\n" % n for n in range(160000))})
        self.assertIn("160000 declared dependency", " ".join(data["facts"]["no_ui"]["blocked_by"]))

    def test_many_redis_lines_with_a_queue_are_linear(self):
        data = self.run_files({"a.py": "import celery\n" + "import redis\n" * 110000})
        self.assertFalse(data["signals"]["persistence"]["found"])   # Redis as the queue's broker
        self.assertTrue(data["signals"]["jobs"]["found"])

    def test_a_long_manifest_looks_each_name_up_once(self):
        data = self.run_files({"requirements.txt": "a\n" * 725000, "b.py": "import flask\n"}, timeout=20)
        self.assertTrue(data["signals"]["http_api"]["found"])

    def test_yaml_aliases_are_never_expanded_in_a_message(self):
        flows = ALIAS_BOMB + "personas:\n  - {id: *a32}\n  - {id: b}\n"
        data = self.run_files({".clickthrough/flows.yaml": flows, "a.py": "print(1)\n"})
        self.assertIn("<a list>", data["signals"]["roles"]["evidence"][0]["match"])
        with tempfile.TemporaryDirectory() as root:
            write(root, {".clickthrough/coverage.yaml": ALIAS_BOMB + "checks:\n  - {id: *a32, category: concurrency, "
                                                                     "status: untested}\n"})
            out = run_bounded(root, "--dry-run", timeout=30)
            self.assertEqual(out.returncode, 1, out.stderr)
            self.assertIn("<a list>", out.stderr)
            self.assertLess(len(out.stderr), 2000)
        data = self.run_files({"store.py": 'db.execute("DELETE FROM users WHERE id = 1")\n',
                               ".clickthrough/coverage.yaml": ALIAS_BOMB + (
                                   "checks:\n  - {id: Q04, category: concurrency, status: not_applicable, "
                                   "reason: *a32}\n")}, expect=3)
        self.assertEqual(data["coverage"]["contradictions"][0]["reason"], "<a list>")

    def test_many_files_the_code_map_cannot_handle_keep_the_contradiction(self):
        files = {"store.py": 'def purge(db, user_id):\n    db.execute("DELETE FROM users WHERE id = ?", (user_id,))\n',
                 ".clickthrough/coverage.yaml": ("version: 1\nchecks:\n  - {id: Q04, category: concurrency, "
                                                 "status: not_applicable, reason: 'nothing is stored'}\n")}
        files.update({"apps/a%02d/vercel.json" % n: "[]\n" for n in range(30)})
        data = self.run_files(files, expect=3)
        self.assertEqual(data["coverage"]["contradictions"][0]["check"], "Q04")
        left_out = data["scanned"]["code_map_left_out"]
        self.assertEqual(len(left_out), 30)
        self.assertTrue(all(i["path"].endswith("vercel.json") for i in left_out), left_out)

    def test_a_time_out_at_any_instant_never_skips_a_file_without_naming_it(self):
        """The time-out is delivered at each line the code map's own bookkeeping runs (moving to the next file, arming
        the timer, starting a joining step, handling a failure): every file still counts, or is named as left out."""
        import importlib.util
        import signal
        if not hasattr(signal, "setitimer"):
            self.skipTest("no interval timer here: the code map has no time bound")
        spec = importlib.util.spec_from_file_location("ct_applicable_in_process", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        files = {"s%d.py" % n: 'def purge(db):\n    db.execute("DELETE FROM t%d WHERE id = 1")\n' % n for n in range(3)}
        files["web/vercel.json"] = "[]\n"   # the code map fails on it, so the failure handling runs too
        own = {"code_map", "walk", "arm", "step"}

        def trial(root, at):
            """Run the code map, delivering the time-out at its `at`-th bookkeeping line (0: never)."""
            lines, fired = [0], [False]

            def local(frame, event, arg):
                handler = signal.getsignal(signal.SIGALRM)
                if event == "line" and not fired[0] and callable(handler):   # only while the code map's timer runs
                    lines[0] += 1
                    if lines[0] == at:
                        fired[0] = True
                        handler(signal.SIGALRM, frame)
                return local

            def tracer(frame, event, arg):
                code = frame.f_code
                return local if code.co_filename == SCRIPT and code.co_name in own else None
            sys.settrace(tracer)
            try:
                items, left_out = module.code_map(root)
            finally:
                sys.settrace(None)
            return lines[0], fired[0], items, left_out

        with tempfile.TemporaryDirectory() as root:
            write(root, files)
            total, _, items, left_out = trial(root, 0)
            self.assertEqual([i["path"] for i in left_out], ["web/vercel.json"])
            self.assertGreater(total, 20)
            for at in range(1, total + 1):
                with self.subTest(at=at):
                    _, fired, items, left_out = trial(root, at)
                    self.assertTrue(fired)
                    named = {i["path"] for i in left_out}
                    for path in files:
                        found = any(i["where"].startswith(path + ":") for i in items if i["kind"] != "page")
                        self.assertTrue(found or path in named, "%s neither read nor named: %s" % (path, left_out))


class TestInvalidInput(unittest.TestCase):
    def test_not_a_folder(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(run(os.path.join(root, "missing")).returncode, 1)

    def test_malformed_coverage(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, dict(CLI_LIBRARY, **{".clickthrough/coverage.yaml": "checks: [unclosed\n"}))
            out = run(root)
            self.assertEqual(out.returncode, 1)
            self.assertIn("coverage.yaml", out.stderr)

    def test_malformed_flows_writes_nothing(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, dict(CLI_LIBRARY, **{".clickthrough/flows.yaml": "personas: {P1: x}\n"}))
            out = run(root)
            self.assertEqual(out.returncode, 1)
            self.assertIn("flows.yaml", out.stderr)
            self.assertFalse(os.path.exists(os.path.join(root, ".clickthrough", "applicability.yaml")))

    def test_coverage_checks_not_a_list(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, dict(CLI_LIBRARY, **{".clickthrough/coverage.yaml": "checks: {a: 1}\n"}))
            self.assertEqual(run(root).returncode, 1)

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, CLI_LIBRARY)
            before = sorted(os.listdir(root))
            out = run(root, "--json", "--dry-run")
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIsNone(json.loads(out.stdout)["proposal"])
            self.assertEqual(sorted(os.listdir(root)), before)
            table = run(root, "--dry-run")
            self.assertIn("Dry run: nothing was written.", table.stdout)
            self.assertFalse(os.path.exists(os.path.join(root, ".clickthrough")))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can write to a read-only folder")
    def test_a_read_only_folder_is_a_clear_error_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, CLI_LIBRARY)
            os.chmod(root, 0o555)
            try:
                out = run(root)
                dry = run(root, "--dry-run")
            finally:
                os.chmod(root, 0o755)
            self.assertEqual(out.returncode, 2)
            self.assertNotIn("Traceback", out.stderr)
            self.assertIn("--dry-run", out.stderr)
            self.assertFalse(os.path.exists(os.path.join(root, ".clickthrough")))
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertIn("| CLI command flows | applies |", dry.stdout)

    def test_empty_folder_cannot_tell_anything(self):
        with tempfile.TemporaryDirectory() as root:
            data = json.loads(run(root, "--json").stdout)
            self.assertEqual({c["decision"] for c in data["categories"]}, {"cannot_tell"})


if __name__ == "__main__":
    unittest.main()
