"""The API observed in captured traffic (HAR): normalised endpoints, the inventory's observed items and the
differences with the static scan both ways, the inventory review going stale on new traffic, the OpenAPI 3.1
export (scripts/ct_traffic.py, ct-api.py, ct-inventory.py --har; docs/api-from-traffic.md)."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ct_traffic  # noqa: E402

INVENTORY = SCRIPTS / "ct-inventory.py"
APPROVE = SCRIPTS / "ct-approve.py"
API = SCRIPTS / "ct-api.py"
REGISTRY = "surfaces: []\nflows: []\ninventory_review: {}\nversion: 1\n"
UID = "3f2b8c1e-9a4d-4e7b-8c2a-1d5e6f7a8b9c"


def entry(method, url, status=200, kind=None, mime="application/json", headers=(), query=(), error=None):
    """One HAR 1.2 entry, as browser developer tools and ct.py check write them."""
    out = {"startedDateTime": "2026-01-01T00:00:00.000Z", "time": 1,
           "request": {"method": method, "url": url, "httpVersion": "HTTP/1.1", "cookies": [],
                       "headers": [{"name": n, "value": v} for n, v in headers],
                       "queryString": [{"name": n, "value": v} for n, v in query], "headersSize": -1, "bodySize": 0},
           "response": {"status": status, "statusText": "", "httpVersion": "HTTP/1.1", "cookies": [], "headers": [],
                        "content": {"size": 0, "mimeType": mime}, "redirectURL": "", "headersSize": -1, "bodySize": 0},
           "cache": {}, "timings": {"send": 0, "wait": 1, "receive": 0}}
    if kind:
        out["_resourceType"] = kind
    if error:
        out["_error"] = error
    return out


def har(*entries):
    return {"log": {"version": "1.2", "creator": {"name": "fixture", "version": "1"}, "pages": [],
                    "entries": list(entries)}}


# A browser run of a shop: pages on :3000, its API on :8000, a CDN and an analytics host besides.
SHOP = har(
    entry("GET", "http://localhost:3000/", kind="document", mime="text/html"),
    entry("GET", "http://localhost:3000/orders/42", kind="document", mime="text/html"),
    entry("GET", "http://localhost:3000/assets/app.3f9a.js", kind="script", mime="text/javascript"),
    entry("GET", "http://localhost:3000/logo.svg", mime="image/svg+xml"),
    entry("GET", "http://localhost:8000/api/orders?page=2&sort=date", kind="fetch", query=[("page", "2"), ("sort", "date")]),
    entry("GET", "http://localhost:8000/api/orders/42", kind="xhr"),
    entry("GET", "http://localhost:8000/api/orders/7", kind="xhr", status=404),
    entry("GET", f"http://localhost:8000/api/users/{UID}/orders/507f1f77bcf86cd799439011", kind="fetch"),
    entry("POST", "http://localhost:8000/api/orders", kind="fetch", status=201),
    entry("OPTIONS", "http://localhost:8000/api/orders", headers=[("Access-Control-Request-Method", "POST")], status=204),
    entry("DELETE", "http://localhost:8000/api/orders/42/", kind="fetch", status=0, error="net::ERR_ABORTED"),
    entry("POST", "https://analytics.example.net/collect", kind="ping"),
    entry("GET", "https://cdn.example.org/lib/v2/widget", kind="fetch"),
    entry("GET", "data:image/png;base64,AAAA"),
)
EXPECTED = [
    ("page", "GET", "/", [200], 1),
    ("page", "GET", "/orders/{param}", [200], 1),
    ("route", "DELETE", "/api/orders/{param}", [], 1),
    ("route", "GET", "/api/orders", [200], 1),
    ("route", "GET", "/api/orders/{param}", [200, 404], 2),
    ("route", "GET", "/api/users/{param}/orders/{param2}", [200], 1),
    ("route", "POST", "/api/orders", [201], 1),
]
# The shop's code: an Express API, one route nobody called and one the runs exercised that the scanner cannot see.
SERVER = ("const express = require('express');\nconst app = express();\n"
          "app.get('/api/orders', list)\napp.post('/api/orders', create)\napp.get('/api/orders/:id', show)\n"
          "app.delete('/api/orders/:id', remove)\napp.get('/api/reports/export', exportAll)\n")


class NormaliseTest(unittest.TestCase):
    def test_ids_uuids_numbers_and_dates_become_params(self):
        cases = {
            "/": "/",
            "/orders/42": "/orders/{param}",
            "/orders/42/": "/orders/{param}",
            "//orders//42?x=1#top": "/orders/{param}",
            f"/users/{UID}": "/users/{param}",
            "/users/3F2B8C1E9A4D4E7B8C2A1D5E6F7A8B9C/avatar": "/users/{param}/avatar",
            "/items/507f1f77bcf86cd799439011/tags/7": "/items/{param}/tags/{param2}",
            "/customers/cus_9s6XKzkNRiz8i3": "/customers/{param}",
            "/runs/01HZX3K9Q8M2N4P6R7S8T9V0WX": "/runs/{param}",
            "/reports/2026-01-31": "/reports/{param}",
            "/invite/ann%40example.com": "/invite/{param}",
            "/prices/-3.5": "/prices/{param}",
            "/api/v2/health": "/api/v2/health",
            "/blog/hello-world": "/blog/hello-world",
            "/files/deadbeefcafe": "/files/deadbeefcafe",
        }
        for path, template in cases.items():
            self.assertEqual(ct_traffic.normalise_path(path), template, path)

    def test_encoded_slash_and_braces_do_not_change_the_template_shape(self):
        cases = {
            "/files/a%2Fb": "/files/a%2Fb",
            "/files/%7Bid%7D": "/files/%7Bid%7D",
            "/files/%7Bparam%7D/7": "/files/%7Bparam%7D/{param}",
            "/docs/hello%20world": "/docs/hello world",
            "/events/2026-01-31T10:00:00+02:00": "/events/{param}",
            "/events/2026-01-31T10:00:00-0500": "/events/{param}",
            "/events/2026-01-31T10:00:00.123Z": "/events/{param}",
        }
        for path, template in cases.items():
            self.assertEqual(ct_traffic.normalise_path(path), template, path)
        self.assertEqual(ct_traffic.path_params(ct_traffic.normalise_path("/files/%7Bx%7D/a%2Fb")), [])


class ObserveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "shop"
        (self.root / "server").mkdir(parents=True)
        (self.root / ".clickthrough").mkdir()
        (self.root / ".clickthrough" / "flows.yaml").write_text(REGISTRY)
        (self.root / "server" / "app.js").write_text(SERVER)
        self.outside = Path(tmp.name) / "imports"
        self.outside.mkdir()

    def write_run_har(self, data, name="browser-1/checkout/step-1.har"):
        path = self.root / ".clickthrough" / "runs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data) if not isinstance(data, str) else data)
        return path

    def run_tool(self, script, *args):
        return subprocess.run([sys.executable, str(script), str(self.root), *map(str, args)],
                              capture_output=True, text=True)

    def inventory(self, *args):
        result = self.run_tool(INVENTORY, "--json", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def save_inventory(self, *args):
        result = self.run_tool(INVENTORY, "--json", "--out", self.root / ".clickthrough" / "inventory.json", *args)
        self.assertEqual(result.returncode, 0, result.stderr)

    def approve(self, *args):
        return subprocess.run([sys.executable, str(APPROVE), *args, "--file", str(self.root / ".clickthrough" / "flows.yaml")],
                              capture_output=True, text=True)

    def review_status(self):
        result = self.approve("list", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["inventory_review"]["status"]

    # ---- the endpoint list -----------------------------------------------------------------------------------
    def test_har_fixture_gives_the_normalised_endpoint_list(self):
        self.write_run_har(SHOP)
        observed = ct_traffic.observe(str(self.root))
        got = [(e["kind"], e["method"], e["path"], e["statuses"], e["count"]) for e in observed["endpoints"]]
        self.assertEqual(got, EXPECTED)
        by = {(e["method"], e["path"]): e for e in observed["endpoints"]}
        self.assertEqual(by[("GET", "/api/orders")]["query"], ["page", "sort"])
        self.assertEqual(by[("DELETE", "/api/orders/{param}")]["failed"], 1)
        self.assertEqual(by[("GET", "/api/orders/{param}")]["hosts"], ["localhost:8000"])
        self.assertEqual(observed["skipped"], {"not_http": 1, "preflight": 1, "static": 3})
        self.assertEqual(observed["other_hosts"], {"cdn.example.org": 1})
        self.assertEqual([f["file"] for f in observed["files"]], [".clickthrough/runs/browser-1/checkout/step-1.har"])
        # No query value, id or host of another machine is kept: only templates, names and counts.
        dumped = json.dumps(observed)
        for secret in ("date", "507f1f77bcf86cd799439011", UID, "analytics"):
            self.assertNotIn(secret, dumped)

    def test_a_har_without_resource_types_is_read_by_mime_type_and_host_option_narrows(self):
        plain = har(entry("GET", "https://app.test/home", mime="text/html; charset=utf-8"),
                    entry("GET", "https://app.test/api/me"),
                    entry("PATCH", "https://api.other.test/v1/me/123"))
        imported = self.outside / "exported.har"
        imported.write_text(json.dumps(plain))
        observed = ct_traffic.observe(str(self.root), [str(imported)])
        self.assertEqual([(e["kind"], e["method"], e["path"]) for e in observed["endpoints"]],
                         [("page", "GET", "/home"), ("route", "GET", "/api/me")])
        self.assertEqual(observed["other_hosts"], {"api.other.test": 1})
        observed = ct_traffic.observe(str(self.root), [str(imported)], hosts=["api.other.test"])
        self.assertEqual([(e["method"], e["path"]) for e in observed["endpoints"]], [("PATCH", "/v1/me/{param}")])
        # An imported file is named by its file name only: its folder is a path on this machine.
        self.assertEqual(observed["files"][0]["file"], "exported.har")
        self.assertEqual(observed["files"][0]["origin"], "imported")

    def test_a_file_that_is_not_a_har_is_reported_not_skipped(self):
        self.write_run_har("{not json", name="browser-2/j/step-1.har")
        self.write_run_har({"log": {}}, name="browser-2/j/step-2.har")
        observed = ct_traffic.observe(str(self.root))
        self.assertEqual([p["path"] for p in observed["problems"]],
                         [".clickthrough/runs/browser-2/j/step-1.har", ".clickthrough/runs/browser-2/j/step-2.har"])
        self.assertTrue(all(p["reason"].startswith("observed traffic file cannot be read") for p in observed["problems"]))
        data = self.inventory()
        self.assertEqual([d["path"] for d in data["diagnostics"] if "traffic" in d["reason"]],
                         [p["path"] for p in observed["problems"]])

    @unittest.skipIf(os.name == "nt", "symbolic links need privileges on Windows")
    def test_links_under_runs_are_not_followed(self):
        target = self.outside / "elsewhere"
        target.mkdir()
        (target / "x.har").write_text(json.dumps(SHOP))
        (self.root / ".clickthrough" / "runs").mkdir()
        os.symlink(target, self.root / ".clickthrough" / "runs" / "linked")
        os.symlink(target / "x.har", self.root / ".clickthrough" / "runs" / "file.har")
        observed = ct_traffic.observe(str(self.root))
        self.assertEqual(observed["endpoints"], [])
        self.assertEqual([p["path"] for p in observed["problems"]], [".clickthrough/runs/file.har"])

    # ---- the inventory and the differences both ways ---------------------------------------------------------
    def test_inventory_lists_observed_items_next_to_the_scan_and_the_differences_both_ways(self):
        before = self.inventory()
        self.assertNotIn("traffic", before)
        self.write_run_har(SHOP)
        data = self.inventory()
        observed = [(i["kind"], i["what"]) for i in data["items"] if i.get("source") == "observed"]
        self.assertEqual(sorted(observed), sorted((k, p if k == "page" else f"{m} {p}") for k, m, p, _, _ in EXPECTED))
        self.assertTrue(all(i["where"] == "observed traffic" and not i["test"]
                            for i in data["items"] if i.get("source") == "observed"))
        static = [i for i in data["items"] if i.get("source") != "observed"]
        self.assertEqual(static, before["items"])
        diff = data["traffic"]["differences"]
        self.assertEqual([e["what"] for e in diff["seen_not_scanned"]],
                         ["/", "/orders/{param}", "GET /api/users/{param}/orders/{param2}"])
        self.assertEqual([i["what"] for i in diff["scanned_not_seen"]], ["GET /api/reports/export"])
        self.assertEqual(diff["matched"], 4)
        self.assertNotEqual(data["items_sha256"], before["items_sha256"])
        markdown = self.run_tool(INVENTORY).stdout
        self.assertIn("## Seen at runtime, not found by the scanner (3)", markdown)
        self.assertIn("- `GET /api/users/{param}/orders/{param2}`  statuses 200; 1 request(s)", markdown)
        self.assertIn("## Found by the scanner, never exercised (1)", markdown)
        self.assertIn("- `GET /api/reports/export`  server/app.js:7", markdown)
        self.assertIn("Requests to other hosts, not listed: cdn.example.org (1)", markdown)

    def test_two_inventories_of_the_same_traffic_are_byte_identical(self):
        self.write_run_har(SHOP)
        self.write_run_har(SHOP, name="browser-2/checkout/step-1.har")
        first = self.run_tool(INVENTORY, "--json").stdout
        self.assertEqual(first, self.run_tool(INVENTORY, "--json").stdout)

    def test_declared_templates_of_each_framework_match_observed_paths(self):
        items = [{"kind": "route", "what": w, "where": "a:1"} for w in (
            "GET /a/:id", "GET /b/{id}", "ANY /c/<int:pk>/", "GET /d/[id]", "GET /e/:id?", "GET /f/*rest",
            "ANY ^g/(?P<pk>\\d+)/$", "GET <unresolved prefix>/h/:id", "GET /i/[...slug]", "GRAPHQL query me")]
        items.append({"kind": "page", "what": "/p/[slug]", "where": "pages/p/[slug].tsx:1"})
        seen = {"endpoints": [{"kind": k, "method": m, "path": p, "statuses": [200], "count": 1} for k, m, p in (
            ("route", "GET", "/a/{param}"), ("route", "GET", "/b/{param}"), ("route", "POST", "/c/{param}"),
            ("route", "GET", "/d/{param}"), ("route", "GET", "/e"), ("route", "GET", "/f/x/y/z"),
            ("route", "DELETE", "/g/{param}"), ("route", "GET", "/v1/h/{param}"), ("route", "GET", "/i/a/b"),
            ("page", "GET", "/p/hello"), ("route", "HEAD", "/a/{param}"), ("route", "POST", "/a/{param}"))]}
        diff = ct_traffic.compare(items, seen)
        self.assertEqual([e["what"] for e in diff["seen_not_scanned"]], ["POST /a/{param}"])
        self.assertEqual(diff["scanned_not_seen"], [])
        self.assertEqual(diff["not_compared"], {"route": 1})

    # ---- the review goes stale on newly observed entry points -------------------------------------------------
    def test_a_newly_observed_endpoint_makes_the_recorded_review_stale(self):
        self.write_run_har(har(*SHOP["log"]["entries"][:7]))
        self.save_inventory()
        result = self.approve("inventory", "--by", "reviewer", "--on", "2026-01-02", "--notes", "reconciled")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.review_status(), "current")
        # The same endpoints in another run keep it current.
        self.write_run_har(har(*SHOP["log"]["entries"][5:7]), name="browser-2/checkout/step-1.har")
        self.assertEqual(self.review_status(), "current")
        # A run that calls an endpoint the inventory does not list: the inventory is out of date, as after a code edit.
        self.write_run_har(har(entry("GET", "http://localhost:3000/", kind="document", mime="text/html"),
                               entry("POST", "http://localhost:3000/api/refunds", kind="fetch", status=202)),
                           name="browser-3/refund/step-1.har")
        self.assertEqual(self.review_status(), "inventory_out_of_date")
        refused = self.approve("inventory", "--by", "reviewer", "--notes", "again")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("is stale: traffic captured since it was generated shows 1 entry point(s) it does not list "
                      "(POST /api/refunds)", refused.stderr)
        listing = self.approve("list").stdout
        self.assertIn("cannot tell: .clickthrough/inventory.json is out of date; regenerate it", listing)
        # Regenerated, the new entry point is in it and the recorded review no longer covers what it lists.
        self.save_inventory()
        self.assertEqual(self.review_status(), "changed")
        self.assertIn("NOT CURRENT: the entry points changed since the review", self.approve("list").stdout)
        result = self.approve("inventory", "--by", "reviewer", "--on", "2026-01-03", "--notes", "refunds reconciled")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.review_status(), "current")

    # Run traffic with no page: an API on this machine and a third-party analytics call.
    API_ONLY = har(entry("GET", "http://localhost:8000/api/orders", kind="fetch"),
                   entry("POST", "https://analytics.example.net/collect", kind="fetch"))
    # The same on a staging host (not this machine), where the default rule counts every host.
    STAGING = har(entry("GET", "https://shop.test:8000/api/orders", kind="fetch"),
                  entry("POST", "https://analytics.example.net/collect", kind="fetch"))

    def assert_review_can_be_recorded(self):
        self.assertEqual(self.review_status(), "none")
        result = self.approve("inventory", "--by", "reviewer", "--on", "2026-01-02", "--notes", "reconciled")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.review_status(), "current")
        self.assertEqual(ct_traffic.unrecorded(str(self.root), json.loads(
            (self.root / ".clickthrough" / "inventory.json").read_text())), [])

    def test_host_option_is_reused_by_the_staleness_check(self):
        self.write_run_har(self.STAGING)
        self.save_inventory("--host", "shop.test:8000")
        data = json.loads((self.root / ".clickthrough" / "inventory.json").read_text())
        self.assertEqual(data["traffic"]["host_rule"], "given")
        self.assertEqual(data["traffic"]["product_hosts"], ["shop.test:8000"])
        self.assertEqual(data["traffic"]["other_hosts"], {"analytics.example.net": 1})
        self.assert_review_can_be_recorded()
        # A new endpoint on the product's host still makes it out of date; more third-party calls do not.
        self.write_run_har(har(entry("POST", "https://analytics.example.net/v2/collect", kind="fetch")), name="b-2/j/s.har")
        self.assertEqual(self.review_status(), "current")
        self.write_run_har(har(entry("DELETE", "https://shop.test:8000/api/orders/9", kind="fetch")), name="b-3/j/s.har")
        self.assertEqual(self.review_status(), "inventory_out_of_date")

    def test_imported_har_pages_choose_the_hosts_for_api_only_runs(self):
        self.write_run_har(har(*self.STAGING["log"]["entries"], entry("GET", "https://cdn.example.org/x", kind="fetch")))
        imported = self.outside / "browser.har"
        imported.write_text(json.dumps(har(entry("GET", "https://shop.test:3000/", kind="document", mime="text/html"))))
        self.save_inventory("--har", imported)
        data = json.loads((self.root / ".clickthrough" / "inventory.json").read_text())
        self.assertEqual(data["traffic"]["host_rule"], "pages")
        self.assertEqual(data["traffic"]["other_hosts"], {"analytics.example.net": 1, "cdn.example.org": 1})
        self.assertEqual(sorted(i["what"] for i in data["items"] if i.get("source") == "observed"),
                         ["/", "GET /api/orders"])
        self.assert_review_can_be_recorded()
        # A host generation never saw follows the default rule: it is listed until a regeneration places it.
        self.write_run_har(har(entry("GET", "https://new.example.com/thing", kind="fetch")), name="b-2/j/s.har")
        self.assertEqual(self.review_status(), "inventory_out_of_date")

    def test_api_only_runs_default_to_this_machine_and_warn_otherwise(self):
        self.write_run_har(self.API_ONLY)
        observed = ct_traffic.observe(str(self.root))
        self.assertEqual(observed["host_rule"], "loopback")
        self.assertEqual([(e["method"], e["path"]) for e in observed["endpoints"]], [("GET", "/api/orders")])
        self.assertEqual(observed["other_hosts"], {"analytics.example.net": 1})
        self.assertIsNone(ct_traffic.host_note(observed))
        self.write_run_har(har(entry("GET", "https://api.shop.test/orders", kind="fetch"),
                               entry("POST", "https://analytics.example.net/collect", kind="fetch")))
        observed = ct_traffic.observe(str(self.root))
        self.assertEqual(observed["host_rule"], "all")
        self.assertIn("No page and no --host: every host is counted as the product's", ct_traffic.host_note(observed))
        self.assertIn("No page and no --host", self.run_tool(INVENTORY).stdout)
        self.assertIn("No page and no --host", self.run_tool(API).stdout)
        self.save_inventory()
        self.assert_review_can_be_recorded()

    def test_an_unreadable_new_har_makes_the_inventory_out_of_date(self):
        self.save_inventory()
        self.assertEqual(self.approve("inventory", "--by", "r", "--notes", "n").returncode, 0)
        self.write_run_har("[]")
        self.assertEqual(self.review_status(), "inventory_out_of_date")
        self.save_inventory()
        self.assertEqual(self.review_status(), "changed")

    def test_the_gate_names_traffic_the_inventory_does_not_list(self):
        import test_ct_check

        def capture(root):
            path = root / ".clickthrough" / "runs" / "browser-9" / "j" / "step-1.har"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(har(entry("GET", "http://localhost:3000/", kind="document", mime="text/html"))))
        case = test_ct_check.CheckTest()
        _, out = case.run_check(test_ct_check.BASE)
        self.assertNotIn("traffic captured since", out)
        _, out = case.run_check(test_ct_check.BASE, mutate=capture)
        self.assertIn("ERROR inventory is stale: traffic captured since it was generated shows 1 entry point(s) "
                      "it does not list (/); regenerate it", out)
        listed = [{"kind": "page", "what": "/", "where": "observed traffic", "source": "observed"}]
        _, out = case.run_check(test_ct_check.BASE, inventory=listed, mutate=capture)
        self.assertNotIn("traffic captured since", out)

    def test_the_gate_reuses_the_recorded_host_choice(self):
        import test_ct_check

        def capture(given):
            def mutate(root):
                path = root / ".clickthrough" / "runs" / "browser-9" / "j" / "step-1.har"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps(self.STAGING))
                doc = json.loads((root / ".clickthrough" / "inventory.json").read_text())
                if given:
                    doc["traffic"] = {"host_rule": "given", "product_hosts": ["shop.test:8000"],
                                      "other_hosts": {"analytics.example.net": 1}}
                (root / ".clickthrough" / "inventory.json").write_text(json.dumps(doc))
            return mutate
        listed = [{"kind": "route", "what": "GET /api/orders", "where": "observed traffic", "source": "observed"}]
        case = test_ct_check.CheckTest()
        _, out = case.run_check(test_ct_check.BASE, inventory=listed, mutate=capture(False))
        self.assertIn("ERROR inventory is stale: traffic captured since it was generated shows 1 entry point(s) "
                      "it does not list (POST /collect)", out)
        _, out = case.run_check(test_ct_check.BASE, inventory=listed, mutate=capture(True))
        self.assertNotIn("traffic captured since", out)

    # ---- ct-api.py and the OpenAPI export --------------------------------------------------------------------
    def test_openapi_export_is_json_with_the_observed_paths(self):
        self.write_run_har(SHOP)
        target = self.outside / "observed.openapi.json"
        result = self.run_tool(API, "--openapi", target)
        self.assertEqual(result.returncode, 0, result.stderr)
        doc = json.loads(target.read_text())
        self.assertEqual(doc["openapi"], "3.1.0")
        self.assertEqual(set(doc["info"]), {"title", "version", "description"})
        self.assertEqual(sorted(doc["paths"]), ["/api/orders", "/api/orders/{param}", "/api/users/{param}/orders/{param2}"])
        self.assertEqual(sorted(doc["paths"]["/api/orders"]), ["get", "post"])
        self.assertEqual(sorted(doc["paths"]["/api/orders/{param}"]), ["delete", "get"])
        self.assertEqual(sorted(doc["paths"]["/api/orders/{param}"]["get"]["responses"]), ["200", "404"])
        self.assertEqual(doc["paths"]["/api/orders/{param}"]["delete"]["responses"], {"default": {"description": "No response was recorded"}})
        self.assertEqual([(p["name"], p["in"]) for p in doc["paths"]["/api/orders"]["get"]["parameters"]],
                         [("page", "query"), ("sort", "query")])
        for path, operations in doc["paths"].items():  # the structural rules of OpenAPI 3.1 that apply here
            self.assertTrue(path.startswith("/"))
            for method, op in operations.items():
                self.assertIn(method, {"get", "put", "post", "delete", "options", "head", "patch", "trace"})
                declared = sorted(p["name"] for p in op.get("parameters", []) if p["in"] == "path")
                self.assertEqual(declared, sorted(re.findall(r"\{(\w+)\}", path)))
                self.assertTrue(all(p["required"] for p in op.get("parameters", []) if p["in"] == "path"))
                self.assertTrue(all(re.fullmatch(r"[1-5]\d\d|default", code) for code in op["responses"]))
                self.assertTrue(all("description" in r for r in op["responses"].values()))
        listing = result.stdout
        self.assertIn("| GET | `/api/orders/{param}` | 200, 404 | 2 | - |", listing)
        self.assertIn("| PAGE | `/orders/{param}` | 200 | 1 | - |", listing)
        self.assertIn("| DELETE | `/api/orders/{param}` | none (1 without a response) | 1 | - |", listing)

    def test_ct_api_json_imported_only_and_errors(self):
        imported = self.outside / "x.har"
        imported.write_text(json.dumps(SHOP))
        self.write_run_har(har(entry("GET", "http://localhost:3000/only-in-runs", kind="document", mime="text/html")))
        data = json.loads(self.run_tool(API, "--json", "--no-runs", "--har", imported).stdout)
        self.assertEqual([(e["kind"], e["method"], e["path"], e["statuses"], e["count"]) for e in data["endpoints"]], EXPECTED)
        self.assertNotIn(str(self.outside), json.dumps(data))
        self.assertNotEqual(self.run_tool(API, "--no-runs").returncode, 0)
        self.assertNotEqual(self.run_tool(API, "--har", self.outside / "missing.har").returncode, 0)
        self.write_run_har("nope", name="bad.har")
        bad = self.run_tool(API)
        self.assertEqual(bad.returncode, 1)
        self.assertIn(".clickthrough/runs/bad.har: observed traffic file cannot be read", bad.stdout)

    def test_inventory_har_option_reads_an_imported_file_by_name_only(self):
        imported = self.outside / "proxy-export.har"
        imported.write_text(json.dumps(SHOP))
        data = self.inventory("--har", imported)
        self.assertEqual([f["file"] for f in data["traffic"]["files"]], ["proxy-export.har"])
        self.assertNotIn(str(self.outside), json.dumps(data))
        self.assertEqual(sum(i.get("source") == "observed" for i in data["items"]), len(EXPECTED))
        self.assertNotEqual(self.run_tool(INVENTORY, "--har", self.outside / "none.har").returncode, 0)

    def test_the_package_command_reaches_ct_api(self):
        sys.path.insert(0, str(ROOT / "src"))
        from clickthrough import cli
        self.assertEqual(cli.tools(SCRIPTS)["api"], "ct-api.py")


if __name__ == "__main__":
    unittest.main()
