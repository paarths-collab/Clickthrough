"""Tests for scripts/ct-affected.py: change-aware flow selection."""
import importlib.util
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "ct-affected.py")


def load_script():
    """ct-affected.py as a module, for checks that need its internals."""
    spec = importlib.util.spec_from_file_location("ct_affected_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

REGISTRY = {
    "version": 2,
    "product": {"name": "Fixture", "purpose": "Fixture product"},
    "personas": [{"id": "P1", "name": "Owner"}],
    "surfaces": [
        {"id": "S001", "type": "page", "name": "Projects", "location": "/projects",
         "source": "code", "reach": "sidebar", "covers": ["src/projects/*", "src/core/*"]},
        {"id": "S002", "type": "endpoint", "name": "Billing API", "location": "/api/billing",
         "source": "code", "covers": ["GET /api/billing*", "src/core/*"]},
        {"id": "S003", "type": "page", "name": "Settings", "location": "/settings",
         "source": "code", "reach": "menu", "covers": ["src/settings/*", "src/core/*"]},
        {"id": "S004", "type": "page", "name": "Reports", "location": "/reports",
         "source": "code", "reach": "menu", "covers": ["src/reports/*", "src/core/*"]},
        {"id": "S009", "type": "data", "name": "Docs", "source": "code",
         "excluded": "documentation, not used by the product", "covers": ["docs/**"]},
    ],
    "goals": [{"id": "G01", "title": "Work"}],
    "flows": [
        {"id": "F001", "goal": "G01", "title": "Open projects", "priority": "P0", "surfaces": ["S001"],
         "steps": [{"do": "open", "see": "list"}], "test_file": "clickthrough-tests/F001.test.js"},
        {"id": "F002", "goal": "G01", "title": "See billing", "priority": "P1", "surfaces": ["S002"],
         "steps": [{"do": "call", "see": "bill"}], "test_file": "clickthrough-tests/F002.test.js"},
        {"id": "F003", "goal": "G01", "title": "Change settings", "priority": "P1", "surfaces": ["S003"],
         "steps": [{"do": "edit", "see": "saved"}], "test_file": "clickthrough-tests/F003.test.js"},
        {"id": "F004", "goal": "G01", "title": "Read reports", "priority": "P2", "surfaces": ["S004"],
         "steps": [{"do": "open", "see": "report"}], "test_file": "clickthrough-tests/F004.test.js"},
    ],
}

FILES = {
    "src/projects/page.js": "export default function Projects() {}\n",
    "src/billing/api.py": "from flask import Flask\napp = Flask(__name__)\n\n@app.get('/api/billing')\ndef bill():\n    return 'ok'\n",
    "src/settings/page.js": "export default function Settings() {}\n",
    "src/reports/page.js": "export default function Reports() {}\n",
    "src/core/format.js": "export const f = 1;\n",
    "src/lib/util.js": "export const u = 1;\n",
    "docs/guide.md": "# Guide\n",
    "package.json": "{\"name\": \"fixture\"}\n",
    "clickthrough-tests/F001.test.js": "// F001\n",
    "clickthrough-tests/F002.test.js": "// F002\n",
    "clickthrough-tests/F003.test.js": "// F003\n",
    "clickthrough-tests/F004.test.js": "// F004\n",
    "clickthrough-tests/helpers.js": "// shared\n",
    ".gitignore": "ignored/\n",
}


class Fixture(unittest.TestCase):
    """A Git repository with four flows over four surfaces, committed and tagged `base`."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        for path, text in FILES.items():
            self.write(path, text)
        self.write(".clickthrough/flows.yaml", yaml.safe_dump(REGISTRY, sort_keys=False))
        env = dict(os.environ, GIT_AUTHOR_NAME="Test Fixture", GIT_AUTHOR_EMAIL="fixture@example.com",
                   GIT_COMMITTER_NAME="Test Fixture", GIT_COMMITTER_EMAIL="fixture@example.com")
        self.env = env
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "base")
        self.git("tag", "base")

    def write(self, path, text, mode="w"):
        full = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, mode, encoding="utf-8") as handle:
            handle.write(text)

    def git(self, *args):
        subprocess.run(["git", "-C", self.dir, *args], check=True, capture_output=True, env=self.env)

    def run_tool(self, base="base", json_out=True, project=None, extra=(), env=None):
        args = [sys.executable, SCRIPT, "--base", base, "--project", project or self.dir] + list(extra)
        args += ["--json"] if json_out else []
        result = subprocess.run(args, capture_output=True, text=True, env=env)
        return result.returncode, (json.loads(result.stdout) if json_out and result.stdout else result)

    def write_registry(self, change):
        registry = json.loads(json.dumps(REGISTRY))
        change(registry)
        self.write(".clickthrough/flows.yaml", yaml.safe_dump(registry, sort_keys=False))

    def commit_base(self):
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "new base")
        self.git("tag", "-f", "base")


class AffectedTest(Fixture):
    # Findings from review: each of these selected too little before the fix.

    def test_flow_without_surfaces_is_selected_by_any_product_change(self):
        self.write_registry(lambda r: r["flows"].append(
            {"id": "F005", "goal": "G01", "title": "Whole journey", "priority": "P1",
             "steps": [{"do": "go", "see": "done"}]}))
        self.commit_base()
        self.write("src/projects/page.js", "// edited\n", "a")
        code, report = self.run_tool()
        self.assertEqual(code, 0)
        self.assertEqual(report["flows_to_run"], ["F001", "F005"])
        self.assertNotIn("F005", report["not_affected"])
        self.assertEqual(report["unmapped_flows"], ["F005"])
        self.assertIn("lists no surfaces", report["affected"][1]["because"][0]["via"])

    def test_flow_without_surfaces_is_not_selected_by_audit_only_change(self):
        self.write_registry(lambda r: r["flows"].append({"id": "F005", "goal": "G01"}))
        self.commit_base()
        self.write(".clickthrough/runs/r1/run.json", "{}\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["verdict"]), (0, "NONE SELECTED"))

    def test_run_block_change_in_registry_cannot_narrow(self):
        self.write_registry(lambda r: r.update(run={"boot": "npm start", "base_url": "http://127.0.0.1:3000"}))
        code, report = self.run_tool()
        self.assertEqual((code, report["verdict"]), (3, "CANNOT NARROW"))
        self.assertIn("run", report["whole_product_files"][0]["reason"])

    def test_targets_change_in_registry_cannot_narrow(self):
        self.write_registry(lambda r: r.update(targets=[{"name": "staging", "base_url": "http://staging.test"}]))
        code, report = self.run_tool()
        self.assertEqual(code, 3)
        self.assertIn("targets", report["whole_product_files"][0]["reason"])

    def test_surface_covers_change_in_registry_cannot_narrow(self):
        self.write_registry(lambda r: r["surfaces"][0]["covers"].append("src/lib/*"))
        code, report = self.run_tool()
        self.assertEqual(code, 3)
        self.assertIn("surfaces", report["whole_product_files"][0]["reason"])

    def test_flow_field_outside_digest_selects_that_flow(self):
        self.write_registry(lambda r: r["flows"][2].update(priority="P0"))
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F003"]))

    def test_recorded_run_result_selects_nothing(self):
        self.write_registry(lambda r: r["flows"][0].update(
            status="pass", last_run={"commit": "abc", "evidence": []}))
        code, report = self.run_tool()
        self.assertEqual((code, report["verdict"]), (0, "NONE SELECTED"))

    def test_legacy_test_folder_file_selects_its_flow(self):
        self.write("userflow-tests/F004.test.js", "// F004\n")
        self.write_registry(lambda r: r["flows"][3].update(test_file="userflow-tests/F004.test.js"))
        self.commit_base()
        self.write("userflow-tests/F004.test.js", "// edited\n", "a")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F004"]))

    def test_test_file_outside_test_folders_selects_its_flow(self):
        self.write("e2e/F003.spec.js", "// F003\n")
        self.write_registry(lambda r: r["flows"][2].update(test_file="e2e/F003.spec.js"))
        self.commit_base()
        self.write("e2e/F003.spec.js", "// edited\n", "a")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F003"]))

    def test_legacy_test_helper_cannot_narrow(self):
        self.write("userflow-tests/helpers.js", "// shared\n")
        code, report = self.run_tool()
        self.assertEqual(code, 3)
        self.assertEqual(report["whole_product_files"][0]["file"], "userflow-tests/helpers.js")

    def test_tooling_folder_change_is_reported(self):
        self.write(".claude/settings.json", "{}\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["verdict"]), (0, "NONE SELECTED"))
        self.assertEqual(report["audit_files"][0]["file"], ".claude/settings.json")

    def test_new_uncovered_route_in_covered_file_cannot_narrow(self):
        self.write("src/billing/api.py", "\n@app.post('/api/admin/delete-all')\ndef wipe():\n    return 'gone'\n", "a")
        code, report = self.run_tool()
        self.assertEqual((code, report["verdict"]), (3, "CANNOT NARROW"))
        self.assertEqual(report["unmatched_files"][0]["file"], "src/billing/api.py")
        self.assertIn("/api/admin/delete-all", report["unmatched_files"][0]["reason"])

    def test_excluded_surface_listed_by_a_flow_selects_it(self):
        self.write_registry(lambda r: r["flows"][3]["surfaces"].append("S009"))
        self.commit_base()
        self.write("docs/guide.md", "more\n", "a")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F004"]))
        self.assertEqual(report["affected"][0]["because"][0]["surface"], "S009")

    # Git edge cases.

    def test_renamed_file_counts_both_paths(self):
        self.git("mv", "src/projects/page.js", "src/settings/projects.js")
        code, report = self.run_tool()
        self.assertEqual(code, 0)
        self.assertEqual(report["changed_files"], ["src/projects/page.js", "src/settings/projects.js"])
        self.assertEqual(report["flows_to_run"], ["F001", "F003"])

    def test_deleted_file_matched_by_path_selects_its_flow(self):
        os.remove(os.path.join(self.dir, "src/reports/page.js"))
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F004"]))

    def test_deleted_file_known_only_by_its_routes_needs_saved_inventory(self):
        os.remove(os.path.join(self.dir, "src/billing/api.py"))
        code, report = self.run_tool()
        self.assertEqual(code, 3)
        self.assertEqual(report["unmatched_files"][0]["file"], "src/billing/api.py")
        # With the saved code map from before the change, the route is still known.
        self.git("checkout", "base", "--", "src/billing/api.py")
        self.write(".clickthrough/inventory.json", json.dumps({"items": [
            {"kind": "route", "what": "GET /api/billing", "where": "src/billing/api.py:4", "test": False}]}))
        self.commit_base()
        os.remove(os.path.join(self.dir, "src/billing/api.py"))
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F002"]))

    def test_not_a_git_repository_errors(self):
        plain = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, plain)
        os.makedirs(os.path.join(plain, ".clickthrough"))
        with open(os.path.join(plain, ".clickthrough", "flows.yaml"), "w", encoding="utf-8") as handle:
            handle.write(yaml.safe_dump(REGISTRY))
        env = dict(os.environ, GIT_CEILING_DIRECTORIES=os.path.dirname(os.path.realpath(plain)))
        code, report = self.run_tool(project=plain, env=env)
        # An error is not "run every flow": no selection was made.
        self.assertEqual((code, report["verdict"], report["run_all"], report["flows_to_run"]),
                         (2, "ERROR", None, None))
        self.assertIn("not a Git repository", report["error"])

    def test_error_json_is_not_a_selection(self):
        code, report = self.run_tool(base="no-such-ref")
        self.assertEqual(code, 2)
        self.assertEqual(set(report), {"version", "verdict", "run_all", "flows_to_run", "guarantee", "error"})
        self.assertEqual((report["version"], report["verdict"], report["run_all"], report["flows_to_run"]),
                         (1, "ERROR", None, None))
        self.assertIn("base ref `no-such-ref`", report["error"])

    def test_change_outside_project_folder_cannot_narrow(self):
        # The project is src/; the registry is passed explicitly; docs/ is outside it.
        self.write("docs/guide.md", "more\n", "a")
        registry = os.path.join(self.dir, ".clickthrough", "flows.yaml")
        code, report = self.run_tool(project=os.path.join(self.dir, "src"), extra=["--file", registry])
        self.assertEqual((code, report["verdict"]), (3, "CANNOT NARROW"))
        self.assertEqual(report["unmatched_files"],
                         [{"file": "docs/guide.md", "reason": "outside the project folder"}])

    def test_change_inside_one_surface_selects_only_its_flows(self):
        self.write("src/projects/page.js", "// edited\n", "a")
        code, report = self.run_tool()
        self.assertEqual(code, 0)
        self.assertEqual(report["verdict"], "SELECTED")
        self.assertEqual(report["flows_to_run"], ["F001"])
        self.assertEqual(report["not_affected"], ["F002", "F003", "F004"])
        self.assertEqual(report["affected"][0]["because"][0]["surface"], "S001")
        self.assertIn("NOT re-verified", report["notice"])
        self.assertIn("requires every flow to be rerun", report["notice"])

    def test_route_pattern_maps_through_the_code_map(self):
        self.write("src/billing/api.py", "# edited\n", "a")
        code, report = self.run_tool()
        self.assertEqual(code, 0)
        self.assertEqual(report["flows_to_run"], ["F002"])
        self.assertIn("GET /api/billing", report["affected"][0]["because"][0]["via"])

    def test_staged_and_committed_changes_count(self):
        self.write("src/settings/page.js", "// staged\n", "a")
        self.git("add", "src/settings/page.js")
        self.write("src/projects/page.js", "// committed\n", "a")
        self.git("add", "src/projects/page.js")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "change")
        code, report = self.run_tool()
        self.assertEqual(code, 0)
        self.assertEqual(report["flows_to_run"], ["F001", "F003"])

    def test_unmatched_file_means_run_everything(self):
        self.write("src/lib/new_helper.js", "export const x = 1;\n")  # untracked, not ignored
        code, report = self.run_tool()
        self.assertEqual(code, 3)
        self.assertEqual(report["verdict"], "CANNOT NARROW")
        self.assertTrue(report["run_all"])
        self.assertEqual(report["flows_to_run"], ["F001", "F002", "F003", "F004"])
        self.assertEqual(report["unmatched_files"][0]["file"], "src/lib/new_helper.js")

    def test_ignored_files_are_not_changes(self):
        self.write("ignored/cache.js", "x\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["changed_files"]), (0, []))

    def test_manifest_change_means_run_everything(self):
        self.write("package.json", "{\"name\": \"fixture\", \"version\": \"2\"}\n")
        self.write("src/projects/page.js", "// edited\n", "a")
        code, report = self.run_tool()
        self.assertEqual(code, 3)
        self.assertEqual(report["whole_product_files"][0]["file"], "package.json")
        self.assertIn("manifest", report["whole_product_files"][0]["reason"])

    def test_migration_change_means_run_everything(self):
        self.write("db/migrations/002_add.sql", "ALTER TABLE t ADD c int;\n")
        code, report = self.run_tool()
        self.assertEqual(code, 3)
        self.assertIn("migration", report["whole_product_files"][0]["reason"])

    def test_file_shared_by_many_surfaces_means_run_everything(self):
        self.write("src/core/format.js", "// edited\n", "a")
        code, report = self.run_tool()
        self.assertEqual(code, 3)
        self.assertIn("shared", report["whole_product_files"][0]["reason"])

    def test_test_file_only_change_selects_that_flow(self):
        self.write("clickthrough-tests/F003.test.js", "// edited\n", "a")
        code, report = self.run_tool()
        self.assertEqual(code, 0)
        self.assertEqual(report["flows_to_run"], ["F003"])
        self.assertEqual(report["audit_files"][0]["flows"], ["F003"])

    def test_shared_test_helper_means_run_everything(self):
        self.write("clickthrough-tests/helpers.js", "// edited\n", "a")
        code, report = self.run_tool()
        self.assertEqual(code, 3)

    def test_changed_flow_definition_selects_that_flow(self):
        registry = json.loads(json.dumps(REGISTRY))
        registry["flows"][1]["steps"].append({"do": "pay", "see": "receipt"})
        self.write(".clickthrough/flows.yaml", yaml.safe_dump(registry, sort_keys=False))
        code, report = self.run_tool()
        self.assertEqual(code, 0)
        self.assertEqual(report["flows_to_run"], ["F002"])

    def test_audit_records_select_nothing(self):
        self.write(".clickthrough/runs/r1/run.json", "{}\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["verdict"], report["flows_to_run"]), (0, "NONE SELECTED", []))

    def test_an_untracked_tool_cache_selects_nothing(self):
        self.write(".pytest_cache/README.md", "cache\n")
        self.write("src/__pycache__/x.pyc", "x\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["verdict"], report["flows_to_run"]), (0, "NONE SELECTED", []), report)

    def test_a_root_file_the_fingerprint_leaves_out_selects_nothing(self):
        # .mcp.json at the project root is the pack's own (ct_core.OWN_ROOT_FILES): not product.
        self.write(".mcp.json", '{"mcpServers": {}}\n')
        code, report = self.run_tool()
        self.assertEqual((code, report["verdict"], report["flows_to_run"]), (0, "NONE SELECTED", []), report)

    def test_excluded_surface_explains_change_without_selecting(self):
        self.write("docs/guide.md", "more\n", "a")
        code, report = self.run_tool()
        self.assertEqual((code, report["verdict"]), (0, "NONE SELECTED"))
        self.assertEqual(report["explained_without_flows"][0]["surfaces"], ["S009"])

    def test_no_changes_selects_nothing(self):
        code, report = self.run_tool()
        self.assertEqual(code, 0)
        self.assertEqual(report["verdict"], "NONE SELECTED")
        self.assertEqual(report["flows_to_run"], [])
        self.assertEqual(report["not_affected"], ["F001", "F002", "F003", "F004"])

    def test_bad_base_ref_errors_clearly(self):
        code, result = self.run_tool(base="no-such-ref", json_out=False)
        self.assertEqual(code, 2)
        self.assertIn("base ref `no-such-ref`", result.stderr)

    # Imports: a file narrowed to its own surface is followed to its importers.

    def imported_helper(self, importer, text, helper="src/projects/format.js"):
        self.write(helper, "export const fmt = 1;\n")
        self.write(importer, text)
        self.commit_base()
        self.write(helper, "// edited\n", "a")

    def test_helper_required_by_another_surface_selects_both(self):
        self.imported_helper("src/settings/page.js", "const { fmt } = require('../projects/format');\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]))
        because = report["affected"][1]["because"][0]
        self.assertEqual(because["surface"], "S003")
        self.assertIn("imported by src/settings/page.js", because["via"])
        self.assertEqual(because["import_chain"], ["src/projects/format.js", "src/settings/page.js"])

    def test_helper_imported_by_unmapped_file_cannot_narrow(self):
        self.imported_helper("src/lib/util.js", "import { fmt } from '../projects/format.js';\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["verdict"]), (3, "CANNOT NARROW"))
        self.assertEqual(report["unmatched_files"], [{"file": "src/projects/format.js", "reason":
                         "imported by src/lib/util.js, which matches no surface's location or covers"}])

    def test_python_module_imported_by_another_surface_selects_both(self):
        self.write_registry(lambda r: r["surfaces"][0]["covers"].append("app/util.py"))
        self.imported_helper("src/settings/views.py", "from app.util import x\n", helper="app/util.py")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]))
        self.assertIn("imported by src/settings/views.py", report["affected"][1]["because"][0]["via"])

    def test_python_relative_import_selects_importer(self):
        self.imported_helper("src/settings/views.py", "from ..projects.util import x\n", helper="src/projects/util.py")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]))

    def test_python_package_init_selects_importers_of_its_modules(self):
        self.write("src/projects/util.py", "x = 1\n")
        self.imported_helper("src/settings/views.py", "import src.projects.util\n", helper="src/projects/__init__.py")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]))

    def test_path_alias_cannot_narrow(self):
        self.write("tsconfig.json", '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}\n')
        self.imported_helper("src/settings/page.js", "import { fmt } from '@/projects/format';\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["verdict"]), (3, "CANNOT NARROW"))
        reason = report["whole_product_files"][0]["reason"]
        self.assertIn("may be imported through a path alias", reason)
        self.assertIn("tsconfig.json", reason)

    def test_imports_are_followed_transitively(self):
        self.write("src/reports/page.js", "import { s } from '../settings/shared';\n")
        self.imported_helper("src/settings/shared.ts", "export * from '../projects/format.js';\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003", "F004"]))
        via = report["affected"][2]["because"][0]["via"]
        self.assertIn("imported by src/reports/page.js through src/settings/shared.ts", via)

    def test_computed_dynamic_import_cannot_narrow(self):
        self.imported_helper("src/settings/page.js", "const load = (name) => import(name);\n")
        code, report = self.run_tool()
        self.assertEqual(code, 3)
        self.assertIn("computed import() or require()", report["whole_product_files"][0]["reason"])

    def test_template_import_of_a_folder_selects_importer(self):
        self.imported_helper("src/settings/page.js", "const load = (n) => import(`../projects/${n}.js`);\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]))

    def test_concatenated_require_is_not_read_as_a_literal(self):
        self.imported_helper("src/settings/page.js", "const load = (n) => require('../projects/' + n);\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]))
        # A computed path inside the importer's own folder cannot reach src/projects/.
        self.imported_helper("src/settings/page.js", "const load = (n) => require('./x-' + n);\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001"]))

    # Found on real code: words that look like imports but are not.

    def test_import_flag_in_a_string_is_not_a_specifier(self):
        # `"--import", "tsx"` once read as importing the module ", " and, with an alias
        # declared, widened every change in the project.
        self.write("tsconfig.json", '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}\n')
        self.write("scripts/smoke.ts", 'const NODE_TEST = ["node", "--import", "tsx", "--test"];\n')
        self.imported_helper("src/settings/page.js", "import { fmt } from '../projects/format';\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]), report["whole_product_files"])

    def test_import_in_a_comment_line_is_not_a_computed_import(self):
        self.imported_helper("src/settings/page.js", "// Dynamic import (SSR-safe)\n/* require (x) */\n"
                             "/* Loads lazily with import (below)\nimport { fmt } from '../projects/format';\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]), report["whole_product_files"])

    def test_code_after_a_closed_block_comment_still_counts(self):
        # `/* istanbul ignore next */ require(x)` is code: the computed load must widen.
        self.imported_helper("src/settings/page.js", "/* istanbul ignore next */ const p = require(process.env.P);\n")
        code, report = self.run_tool()
        self.assertEqual(code, 3, report["flows_to_run"])
        # A folder import after a closed comment still selects its importer.
        self.imported_helper("src/settings/page.js", "/* c8 ignore next */ const l = (n) => import(`../projects/${n}.js`);\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]))

    def test_star_line_and_minified_banner_still_count(self):
        for text in ("  * require(name).k\n", "/*! lib v1 | MIT */!function(e){var t=require(e)}(n);\n"):
            self.imported_helper("src/settings/page.js", text)
            code, report = self.run_tool()
            self.assertEqual(code, 3, (text, report["flows_to_run"]))

    def test_dynamic_import_right_after_a_quote_or_dash_counts(self):
        self.imported_helper("src/settings/Panel.vue",
                             "<button @click=\"import('../projects/format').then(m => m.fmt)\">go</button>\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]))
        self.imported_helper("src/settings/page.js", "const x = -require('../projects/format');\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]))

    def test_flow_test_file_under_a_tooling_folder_is_still_read(self):
        self.write_registry(lambda r: r["flows"][2].update(test_file=".clickthrough/tests/F003.test.js"))
        self.imported_helper(".clickthrough/tests/F003.test.js",
                             "const { fmt } = require('../../src/projects/format');\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]))

    def test_python_import_module_in_a_comment_is_not_computed(self):
        self.write_registry(lambda r: r["surfaces"][0]["covers"].append("app/util.py"))
        self.imported_helper("src/settings/views.py", "# avoid importlib.import_module(name) here\n"
                             "from app.util import x\n", helper="app/util.py")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]), report["whole_product_files"])

    def test_computed_import_after_code_on_the_same_line_still_widens(self):
        self.imported_helper("src/settings/page.js", "const a = 'http://x'; const m = import(name);\n")
        code, report = self.run_tool()
        self.assertEqual(code, 3)

    def test_imports_nested_in_blocks_are_found(self):
        self.write_registry(lambda r: r["surfaces"][0]["covers"].append("app/util.py"))
        self.imported_helper("src/settings/views.py", "import os\ntry:\n    pass\nexcept ImportError:\n    pass\n"
                             "class A:\n    def f(self):\n        if os:\n            with open('x') as h:\n"
                             "                for _ in h:\n                    from app.util import x\n",
                             helper="app/util.py")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]))

    def test_tooling_folders_are_not_read_for_imports(self):
        # The pack's own scripts (.clickthrough/bin, .claude) are large and never import product code;
        # flow test folders are still read.
        self.write(".clickthrough/bin/tool.py", "import app.util\n")
        self.write(".claude/hooks/hook.js", "require('../../src/projects/format');\n")
        self.write("clickthrough-tests/helpers.py", "import app.util\n")
        module = load_script()
        graph = module.ImportGraph(Path(self.dir), [], lambda path: False)
        readers = set().union(*graph.by_name.values(), *graph.by_path.values(), *graph.by_stem.values())
        self.assertNotIn(".clickthrough/bin/tool.py", readers)
        self.assertNotIn(".claude/hooks/hook.js", readers)
        self.assertIn("clickthrough-tests/helpers.py", readers)

    def test_unit_test_importer_does_not_widen(self):
        self.imported_helper("src/projects/format.test.js", "import { fmt } from './format';\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001"]))

    def test_flow_test_file_importing_helper_selects_that_flow(self):
        self.imported_helper("clickthrough-tests/F004.test.js", "const f = require('../src/projects/format');\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F004"]))
        self.assertIn("test file", report["affected"][1]["because"][0]["via"])

    def test_excluded_helper_imported_by_a_surface_selects_its_flows(self):
        self.imported_helper("src/settings/page.js", "import '../../docs/widget.js';\n", helper="docs/widget.js")
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F003"]))
        self.assertEqual(report["explained_without_flows"], [])

    def test_importers_of_many_surfaces_count_as_shared(self):
        self.write("src/reports/page.js", "import '../projects/format';\n")
        self.write("src/billing/client.js", "import '../projects/format';\n")
        self.write_registry(lambda r: r["surfaces"][1]["covers"].append("src/billing/*"))
        self.imported_helper("src/settings/page.js", "import '../projects/format';\n")
        code, report = self.run_tool()
        self.assertEqual(code, 3)
        self.assertIn("match 4 surfaces", report["whole_product_files"][0]["reason"])

    def test_imports_of_a_deleted_helper_still_select_importers(self):
        self.imported_helper("src/settings/page.js", "import { fmt } from '../projects/format';\n")
        os.remove(os.path.join(self.dir, "src/projects/format.js"))
        code, report = self.run_tool()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001", "F003"]))

    # Every construct that can load a module is either read or widens the selection.

    def selects_importer(self, importer, text, helper="src/projects/format.js", extra=None):
        """(exit code, flows) when `helper` changes and `importer` loads it with `text`."""
        for path, body in (extra or {}).items():
            self.write(path, body)
        self.imported_helper(importer, text, helper)
        code, report = self.run_tool()
        return code, report["flows_to_run"]

    def test_helper_beside_a_flow_test_in_a_tooling_folder_is_followed(self):
        self.write_registry(lambda r: r["flows"][2].update(test_file=".clickthrough/tests/F003.test.js"))
        result = self.selects_importer(".clickthrough/tests/F003.test.js", "const h = require('./helpers');\n",
                                       extra={".clickthrough/tests/helpers.js":
                                              "module.exports = require('../../src/projects/format');\n"})
        self.assertEqual(result, (0, ["F001", "F003"]))

    def test_changed_helper_beside_a_flow_test_in_a_tooling_folder_cannot_narrow(self):
        self.write_registry(lambda r: r["flows"][2].update(test_file=".clickthrough/tests/F003.test.js"))
        self.write(".clickthrough/tests/F003.test.js", "const h = require('./helpers');\n")
        self.write(".clickthrough/tests/helpers.js", "module.exports = 1;\n")
        self.commit_base()
        self.write(".clickthrough/tests/helpers.js", "// edited\n", "a")
        code, report = self.run_tool()
        self.assertEqual((code, report["verdict"]), (3, "CANNOT NARROW"))
        self.assertEqual(report["whole_product_files"][0]["file"], ".clickthrough/tests/helpers.js")
        self.assertIn("test helper", report["whole_product_files"][0]["reason"])

    def test_import_clause_holding_a_comment_is_read(self):
        for text in ("import {\n  fmt, // don't remove\n} from '../projects/format';\n",
                     "import {\n  fmt, // used below; keep\n} from '../projects/format';\n",
                     "export {\n  fmt, /* it's public */\n} from '../projects/format';\n"):
            self.assertEqual(self.selects_importer("src/settings/page.js", text), (0, ["F001", "F003"]), text)

    def test_require_after_a_spread_or_a_dot_is_read(self):
        result = self.selects_importer("src/settings/page.js",
                                       "module.exports = {...require('../projects/format'), a: 1};\n")
        self.assertEqual(result, (0, ["F001", "F003"]))
        for text in ("const p = module.require(process.env.P);\n", "const all = [...require(name)];\n",
                     "const all = [...import(name)];\n"):
            self.assertEqual(self.selects_importer("src/settings/page.js", text)[0], 3, text)

    def test_every_file_a_specifier_may_name_keeps_the_importer(self):
        # A declaration file, or a folder with an index, beside the module must not capture the import.
        extra = {"src/projects/format.d.ts": "export declare const fmt: number;\n"}
        result = self.selects_importer("src/settings/page.js", "import { fmt } from '../projects/format';\n",
                                       extra=extra)
        self.assertEqual(result, (0, ["F001", "F003"]))
        extra = {"src/projects/format/index.js": "export const fmt = 2;\n"}
        result = self.selects_importer("src/settings/page.js", "import { fmt } from '../projects/format';\n",
                                       extra=extra)
        self.assertEqual(result, (0, ["F001", "F003"]))

    def test_folder_with_a_package_main_counts_as_imported(self):
        result = self.selects_importer("src/settings/page.js", "const m = require('../projects/fmt');\n",
                                       helper="src/projects/fmt/main.js",
                                       extra={"src/projects/fmt/package.json": '{"main": "main.js"}\n'})
        self.assertEqual(result, (0, ["F001", "F003"]))

    def test_bundler_and_runtime_loaders_are_read(self):
        for text in ("const mods = import.meta.glob('../projects/*.js', { eager: true });\n",
                     "const mods = import.meta.glob(['../projects/*.js', '!**/x.js']);\n",
                     "const ctx = require.context('../projects', true, /\\.js$/);\n",
                     "const w = new Worker(new URL('../projects/format.js', import.meta.url));\n",
                     "const p = require.resolve('../projects/format');\n",
                     "const p = import.meta.resolve('../projects/format.js');\n"):
            self.assertEqual(self.selects_importer("src/settings/page.js", text), (0, ["F001", "F003"]), text)

    def test_loaders_that_cannot_be_read_cannot_narrow(self):
        for text in ("import { createRequire } from 'node:module';\nconst load = createRequire(import.meta.url);\n"
                     "const m = load(process.env.P);\n",
                     "const mods = import.meta.glob(PATTERNS);\n",
                     "const ctx = require.context(dir, true);\n",
                     "const w = new Worker(new URL(name, import.meta.url));\n",
                     "const r = require;\nconst m = r('../projects/format');\n",
                     "const m = __non_webpack_require__(name);\n",
                     "const m = await import.meta.load('../projects/format.js');\n"):
            code, flows = self.selects_importer("src/settings/page.js", text)
            self.assertEqual(code, 3, (text, flows))

    def test_markup_and_style_loads_are_read(self):
        result = self.selects_importer("src/settings/Panel.vue",
                                       '<template><p/></template>\n<script src="../projects/format.js"></script>\n')
        self.assertEqual(result, (0, ["F001", "F003"]))
        result = self.selects_importer("src/settings/page.js", "import './style.css';\n",
                                       helper="src/projects/shared.css",
                                       extra={"src/settings/style.css":
                                              "@import url('https://fonts.example/css2?f=A:wght@4;7&d=swap');\n"
                                              "@import '../projects/shared.css';\n"})
        self.assertEqual(result, (0, ["F001", "F003"]))
        result = self.selects_importer("src/settings/page.js", "import './theme.scss';\n",
                                       helper="src/projects/shared.css",
                                       extra={"src/settings/theme.scss": "@import $theme;\n"})
        self.assertEqual(result[0], 3, result)

    def test_slashes_inside_a_template_literal_are_not_a_comment(self):
        result = self.selects_importer("src/settings/page.js", "const banner = `\n// ${require(process.env.P).name}\n`;\n")
        self.assertEqual(result[0], 3, result)

    def test_words_that_only_look_like_loaders_do_not_widen(self):
        text = ("import { fmt } from '../projects/format';\n"
                "if (require.main === module && typeof require === 'function') {}\n"
                "const here = fileURLToPath(import.meta.url); const mode = import.meta.env.MODE;\n"
                "const help = 'Please import your data; require(x) is not code here';\n"
                "const msg = `Fields ${name} require a value, see import(x) docs`;\n"
                "/* Loads lazily with import (below) */\n"
                "export const Panel = () => <p>These fields require attention. Don't import it twice.</p>;\n"
                "const re = /import\\(|require\\(/;\n"
                "const require = createRequire(import.meta.url); const pkg = require('../../package.json');\n")
        result = self.selects_importer("src/settings/page.jsx", text)
        self.assertEqual(result, (0, ["F001", "F003"]))

    def test_python_loads_by_path_or_alias_cannot_narrow(self):
        for text in ("import importlib.util, os\nspec = importlib.util.spec_from_file_location('f', "
                     "os.path.join(os.path.dirname(__file__), '..', 'projects', 'format.py'))\n"
                     "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n",
                     "import runpy\nm = runpy.run_path('src/projects/format.py')\n",
                     "from importlib import import_module as load\nm = load(name)\n",
                     "import importlib as il\nm = il.import_module(name)\n",
                     # Not Python 3 at all: what it loads cannot be read.
                     "print 'old'\ntry: from ..projects import format\nexcept ImportError: format = None\n"):
            code, flows = self.selects_importer("src/settings/views.py", text, helper="src/projects/format.py")
            self.assertEqual(code, 3, (text, flows))

    def test_python_loader_calls_that_are_understood_still_narrow(self):
        text = ("import importlib\nfrom importlib import metadata\n"
                "m = importlib.import_module('src.projects.format')\nv = metadata.version('x')\n"
                "importlib.reload(m)\n")
        result = self.selects_importer("src/settings/views.py", text, helper="src/projects/format.py")
        self.assertEqual(result, (0, ["F001", "F003"]))

    def test_computed_load_in_a_flow_test_selects_that_flow(self):
        # A flow test that may load anything is affected by any change, but it is not product code:
        # its flow is selected rather than every flow.
        result = self.selects_importer("clickthrough-tests/F004.test.js", "const m = require(process.env.X);\n")
        self.assertEqual(result, (0, ["F001", "F004"]))

    def test_product_file_in_a_fixtures_folder_is_attributed(self):
        result = self.selects_importer("src/settings/fixtures/page.js", "import { fmt } from '../../projects/format';\n")
        self.assertEqual(result, (0, ["F001", "F003"]))

    # The selection orders the work; the readiness gate is the guarantee.

    def test_report_says_the_selection_only_orders_the_work(self):
        self.write("src/projects/page.js", "// edited\n", "a")
        code, report = self.run_tool()
        self.assertEqual(report["guarantee"],
                         "ordering only; the readiness gate requires every flow to be rerun on the changed product")
        code, result = self.run_tool(json_out=False)
        self.assertIn("to run first", result.stdout)
        self.assertIn("no link found", result.stdout)
        code, report = self.run_tool(base="no-such-ref")
        self.assertEqual((code, report["verdict"], report["guarantee"]), (2, "ERROR", None))

    # Robustness: every run reads the whole project, so no file may hang or crash it.

    def test_byte_order_mark_does_not_hide_the_first_import(self):
        for text in ("﻿import { fmt } from '../projects/format';\n", "﻿export * from '../projects/format';\n"):
            self.assertEqual(self.selects_importer("src/settings/page.js", text), (0, ["F001", "F003"]), text)
        result = self.selects_importer("src/settings/views.py", "﻿from ..projects import format\n",
                                       helper="src/projects/format.py")
        self.assertEqual(result, (0, ["F001", "F003"]))

    def test_hostile_files_are_read_in_bounded_time(self):
        import time
        module = load_script()
        bundle = ('function(e,t,n){"use strict";var r=n(1),o=n(2);e.exports=function(a){return '
                  '__webpack_require__.d(t,"x",function(){return r(a)+o(a)})}}') * 14000
        cases = [("js", "src/b/odd.js", "export const re = 1;\n" + "(/[" * 20000),
                 ("js", "src/b/gen.js", "import a\n" * 30000),
                 ("js", "src/b/req.js", ";".join(f'var a{i}=require("./m{i}")' for i in range(8000))),
                 ("js", "src/b/vendor.min.js", bundle),
                 ("js", "src/b/glob.js", "import.meta.glob(['a' " * 8000),
                 ("js", "src/b/Odd.vue", "<script " * 20000),
                 ("css", "src/b/odd.css", "composes:" * 20000),
                 ("css", "src/b/url.css", "url('" * 80000),
                 ("css", "src/b/at.css", "@import " * 20000)]
        for kind, path, text in cases:
            start = time.monotonic()
            (module.js_loads if kind == "js" else module.css_loads)(text, path)
            self.assertLess(time.monotonic() - start, 10, path)

    def test_symlink_to_a_fifo_does_not_hang(self):
        os.mkfifo(os.path.join(self.dir, "src/reports/pipe"))
        os.symlink("pipe", os.path.join(self.dir, "src/reports/stream.js"))
        code = ("import importlib.util, sys\nfrom pathlib import Path\n"
                f"spec = importlib.util.spec_from_file_location('m', {SCRIPT!r})\n"
                "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
                f"m.ImportGraph(Path({self.dir!r}), [], lambda p: False)\n")
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_python_too_deep_to_parse_is_opaque_not_a_crash(self):
        deep = "x = " + "+".join(["a"] * 5000) + "\n"
        found, problem = load_script().python_loads(deep)
        try:   # newer Pythons parse this depth; where the parser gives up, the file must be reported
            ast.parse(deep)
        except (RecursionError, MemoryError, SyntaxError):
            self.assertIsNotNone(problem)
        self.write("src/reports/gen.py", "TOTAL = " + " + ".join(["1"] * 5000) + "\n")
        self.commit_base()
        self.write("src/projects/page.js", "// edited\n", "a")
        code, report = self.run_tool()
        self.assertIn(code, (0, 3), report)
        self.assertIn(report["verdict"], ("SELECTED", "CANNOT NARROW"))

    def test_malformed_registry_values_give_error_json(self):
        def covers(r):
            r["surfaces"][0]["covers"] = 5

        def nested(r):
            r["flows"][0]["surfaces"] = [["S001"]]

        def twice(r):
            r["flows"].append(dict(r["flows"][0]))

        self.write("src/projects/page.js", "// edited\n", "a")
        for change in (covers, nested, twice):
            self.write_registry(change)
            code, report = self.run_tool()
            self.assertEqual((code, report["verdict"], report["flows_to_run"]), (2, "ERROR", None), change.__name__)
        with open(os.path.join(self.dir, ".clickthrough/flows.yaml"), "wb") as handle:
            handle.write(b"version: 2\n# caf\xe9\nsurfaces: []\nflows: []\n")
        code, report = self.run_tool()
        self.assertEqual((code, report["verdict"]), (2, "ERROR"))

    # Ordinary code must not make the whole project unnarrowable.

    def test_ordinary_code_named_like_a_loader_does_not_widen(self):
        files = {
            "src/reports/db.js": "module.exports = {\n  dialectOptions: {\n    ssl: {\n      require: true,\n    },\n  },\n};\n",
            "src/reports/types.ts": "export interface Rule {\n  require?: boolean;\n  message: string;\n}\n",
            "src/reports/en.ts": "export default {\n  password: 'Passwords require {min} characters',\n};\n",
            "src/reports/CsvService.ts": "export class CsvService {\n  async import(file: File): Promise<number> {\n"
                                         "    return 1;\n  }\n}\n",
            "src/reports/api.ts": "export interface ContactsApi {\n  import(file: File): Promise<void>;\n}\n",
            "src/reports/a.js": "export const actions = {\n  import(file) { return 1 },\n};\n"
                                "class A { require(a) { return a } }\n",
            "src/reports/Empty.tsx": "export function Empty() {\n  return (\n    <p>\n      Click the button to\n"
                                     "      import your contacts from a CSV file.\n      export * of your data.\n"
                                     "    </p>\n  );\n}\n",
            "src/reports/Empty.vue": "<template>\n  <p>\n    Click the button to\n    import your contacts.\n"
                                     "  </p>\n</template>\n",
            "src/reports/paths.mjs": "export const self = new URL(import.meta.url).pathname;\n",
            "src/reports/ns/__init__.py": "from pkgutil import extend_path\n__path__ = extend_path(__path__, __name__)\n",
            "src/reports/schema.py": "import pkgutil\nSCHEMA = pkgutil.get_data(__name__, 'schema.json')\n",
        }
        result = self.selects_importer("src/settings/page.js", "import { fmt } from '../projects/format';\n", extra=files)
        self.assertEqual(result, (0, ["F001", "F003"]))
        result = self.selects_importer("src/settings/views.py", "from ..projects import format\n",
                                       helper="src/projects/format.py", extra=files)
        self.assertEqual(result, (0, ["F001", "F003"]))

    # Cheap under-selection fixes.

    def test_slash_after_markup_or_an_operand_is_division(self):
        for importer, text in (
                ("src/settings/page.tsx", "const routes = [{ el: <Home user={u} />, lazy: () => import('../projects/format') },"
                                          " { el: <B /> }];\n"),
                ("src/settings/Panel.svelte", "<Nav {items}/>{#await import('../projects/format')}x{/await}\n"),
                ("src/settings/page.js", "const pct = done++ / total; const m = require('../projects/format'); "
                                         "const half = total / 2;\n"),
                ("src/settings/page.jsx", 'export const U = () => <td>{used} / {lazy(() => import("../projects/format"))}</td>;\n'),
                ("src/settings/page.js", "const z = a.return / 2 + require('../projects/format') / 2;\n")):
            self.assertEqual(self.selects_importer(importer, text), (0, ["F001", "F003"]), text)
        # A regular expression where one is certain is still read as one.
        result = self.selects_importer("src/settings/page.js", "const re = /require\\(x\\)/;\n"
                                       "import { fmt } from '../projects/format';\n")
        self.assertEqual(result, (0, ["F001", "F003"]))

    def test_style_blocks_in_single_file_components_are_read(self):
        for importer, text, helper in (
                ("src/settings/Panel.vue", "<template><p/></template>\n<style lang=\"scss\" scoped>\n"
                                           "@import '../projects/vars';\n</style>\n", "src/projects/_vars.scss"),
                ("src/settings/Panel.svelte", "<p>x</p>\n<style>@import '../projects/shared.css';</style>\n",
                 "src/projects/shared.css"),
                ("src/settings/Panel.astro", "---\n---\n<p>x</p>\n<style>\n  .a { background: url('../projects/bg.svg'); }\n"
                                             "</style>\n", "src/projects/bg.svg")):
            self.assertEqual(self.selects_importer(importer, text, helper=helper), (0, ["F001", "F003"]), importer)

    def test_export_default_from_is_read(self):
        result = self.selects_importer("src/settings/page.js", "export fmt from '../projects/format';\n")
        self.assertEqual(result, (0, ["F001", "F003"]))

    def test_python_import_module_package_and_fromlist_are_read(self):
        for text in ("import importlib\nm = importlib.import_module('.format', package='src.projects')\n",
                     "from importlib import import_module\nm = import_module('.projects.format', 'src')\n",
                     "m = __import__('src.projects', fromlist=['format']).format\n",
                     "m = __import__('src.projects', globals(), locals(), ['format'])\n"):
            result = self.selects_importer("src/settings/views.py", text, helper="src/projects/format.py")
            self.assertEqual(result, (0, ["F001", "F003"]), text)
        for text in ("import importlib\nm = importlib.import_module('.format', package=__name__.rpartition('.')[0])\n",
                     "m = __import__('src.projects', fromlist=names)\n",
                     "import builtins\nm = builtins.__import__(name)\n"):
            code, flows = self.selects_importer("src/settings/views.py", text, helper="src/projects/format.py")
            self.assertEqual(code, 3, (text, flows))

    def test_text_output_states_the_limits(self):
        self.write("src/projects/page.js", "// edited\n", "a")
        code, result = self.run_tool(json_out=False)
        self.assertEqual(code, 0)
        self.assertIn("Verdict: SELECTED 1 of 4 flows", result.stdout)
        self.assertIn("NOT re-verified", result.stdout)
        self.assertIn("Changed files that match no surface:\n  (none)", result.stdout)


if __name__ == "__main__":
    unittest.main()
