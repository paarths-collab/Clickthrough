"""One resolver for the paths the audit names (N6 final repair): ct.py run, ct-check.py and ct-github.py read a
flow's test_file, a case card and a helper a receipt records through ct_core.resolve_named, so the file
ct-github compares with HEAD is the file the gate reads. Each tricky path below is resolved by all three, and by
the kernel, and they must agree."""
import importlib.util
import os
import posixpath
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)
import ct_core  # noqa: E402


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS, file))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CT = load("ct_cli_named", "ct.py")
CHECK = load("ct_check_named", "ct-check.py")
GH = load("ct_github_named", "ct-github.py")
NON_UTF8 = os.fsdecode(b".claude/h\xe9.js")

# path as named -> the project-relative file it leads to, or ("error", what the reason says)
TABLE = {
    ".claude/t.spec.js": ".claude/t.spec.js",
    "./.claude//t.spec.js": ".claude/t.spec.js",
    "../app/.claude/t.spec.js": ".claude/t.spec.js",            # out of the project and back in
    "../app/../app/.claude/S1.yaml": ".claude/S1.yaml",
    # A '..' after a link: the kernel follows the link first (.claude/b/t.spec.js, .claude/deep/S1.yaml), a test
    # runner reads the name as text (.claude/t.spec.js, S1.yaml): refused everywhere (N6 last round).
    ".claude/a/../t.spec.js": ("error", "a '..' after a link (.claude/a)"),
    ".clickthrough/x/../S1.yaml": ("error", "a '..' after a link (.clickthrough/x)"),
    "clickthrough-tests/a/../t.spec.js": ("error", "a '..' after a link (clickthrough-tests/a)"),
    "clickthrough-tests/a/t2.spec.js": ".claude/b/c/t2.spec.js",
    NON_UTF8: NON_UTF8,
    ".claude/nope/../t.spec.js": ("error", "'..' after a missing folder"),
    ".claude/t.spec.js/../t.spec.js": ("error", "'..' after a missing folder or a file"),
    "../linkout/.claude/t.spec.js": ("error", "link outside the project"),
    "../outside.js": ("error", "outside the project"),
    "..": ("error", "outside the project"),
    ".": ("error", "the project folder itself"),
    ".claude/loop/t.spec.js": ("error", "too many links"),
    "/etc/hostname": ("error", "project-relative"),
    # Anything after a file, a trailing '/' included, is refused by the kernel (ENOTDIR): nothing is there.
    ".claude/t.spec.js/": None,
    ".claude/t.spec.js/.": None,
    ".claude/flink/": None,
    ".claude/flink": ".claude/t.spec.js",
}
# Names whose '..' comes after a followed link: Node, pytest and Go read them as text and run another file than
# the kernel opens, so any name the registry gives so is refused everywhere (resolve_named, runner_problem).
TEXT_DIFFERS = {".claude/a/../t.spec.js", ".clickthrough/x/../S1.yaml", "clickthrough-tests/a/../t.spec.js"}


class ResolverAgreementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = os.path.join(self.tmp.name, "app")
        for rel in (".claude/t.spec.js", ".claude/S1.yaml", ".claude/deep/S1.yaml", ".claude/deep/inner/keep",
                    ".claude/b/t.spec.js", ".claude/b/c/t2.spec.js"):
            self.write(rel, "cases: []\n")
        self.link(".claude/a", "b/c")
        self.link(".clickthrough/x", "../.claude/deep/inner")
        self.link("clickthrough-tests/a", "../.claude/b/c")
        self.link(".claude/loop", "loop")
        self.link(".claude/flink", "t.spec.js")
        with open(os.path.join(self.tmp.name, "outside.js"), "w") as handle:
            handle.write("// outside\n")
        os.symlink(self.project, os.path.join(self.tmp.name, "linkout"))
        try:
            with open(os.fsencode(os.path.join(self.project, NON_UTF8)), "w") as handle:
                handle.write("// helper\n")
            self.table = dict(TABLE)
        except OSError:   # a file system that takes only UTF-8 names
            self.table = {k: v for k, v in TABLE.items() if k != NON_UTF8}
        for name in (".CLAUDE/t.spec.js", ".Claude/a/../t.spec.js"):
            # Case variants: on a case-sensitive file system nothing is there (and the '..' after it cannot be
            # taken); on one that ignores case the kernel finds the file under the name as spelled, which Git
            # does not record, so ct-github counts it as changed. Either way the three must agree.
            self.table[name] = None

    def write(self, rel, text):
        path = os.path.join(self.project, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)

    def link(self, rel, target):
        path = os.path.join(self.project, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.symlink(target, path)

    def kernel(self, name):
        """The real path the kernel opens for `name` relative to the project, or None."""
        try:
            with open(os.path.join(self.project, name), "rb"):
                return os.path.realpath(os.path.join(self.project, name))
        except OSError:
            return None

    def test_the_table(self):
        for name, expected in self.table.items():
            with self.subTest(name=name):
                try:
                    found = ct_core.resolve_named(self.project, name)
                except ValueError as exc:
                    found, reason = None, str(exc)
                if isinstance(expected, str):
                    self.assertIsNotNone(found, name)
                    self.assertEqual(found.rel, expected)
                    self.assertTrue(found.exists)
                elif isinstance(expected, tuple):
                    self.assertIsNone(found, name)
                    self.assertIn(expected[1], reason)
                # The kernel opens what the resolver names (and nothing where it refuses), except a path that
                # leaves the project for good, which the kernel can open but the audit never reads.
                kernel = self.kernel(name) if not os.path.isabs(name) else None
                if found is not None and found.exists:
                    self.assertEqual(kernel, os.path.realpath(found.path))
                elif not (isinstance(expected, tuple) and (expected[1] in ("outside the project", "link outside the project")
                                                           or name in TEXT_DIFFERS)):
                    self.assertIsNone(kernel)
                # ct.py run and ct-check read the same file (local_file, read_card), or refuse.
                for read in (CT.local_file, CHECK.local_file):
                    if found is not None and found.exists and os.path.isfile(found.path):
                        self.assertEqual(str(read(self.project, name, nonempty=False)), found.path)
                    else:
                        with self.assertRaises(ValueError):
                            read(self.project, name, nonempty=False)
                if found is not None and found.rel.endswith(".yaml") and found.exists:
                    self.assertEqual(CHECK.read_card(self.project, name), {"cases": []})
                # ct-check's existence checks (test_file, cases, goal cards) use the same answer.
                problem = CHECK.named_problem(self.project, name)
                self.assertEqual(problem is None, found is not None and found.exists)
                # ct.py run matches a command argument to the test file a registry names through it.
                if found is not None and found.exists:
                    registry = {"flows": [{"id": "F1", "test_file": "other.js"}, {"id": "F2", "test_file": name}]}
                    self.assertEqual(CT.other_test_file(Path(self.project), registry, registry["flows"][0],
                                                        ["npx", found.path]), name)
                # ct-github checks that same file against HEAD, plus every link on the way; or refuses.
                # (a name that is not UTF-8 is written as YAML writes it: "\uDCE9")
                self.write(".clickthrough/flows.yaml", yaml.safe_dump({"flows": [{"id": "F1", "test_file": name}]}))
                files, problems = GH.named_paths(self.project)
                if found is None:
                    self.assertEqual(len(problems), 1, problems)
                    self.assertTrue(problems[0].startswith(name + " ("), problems)
                    self.assertNotIn(None, files)
                    if name in TEXT_DIFFERS:
                        self.assertTrue(problems[0].startswith(name + " (a '..' after a link"), problems)
                        # As a case card too (N6 last round: every name, not only a test_file).
                        self.write(".clickthrough/flows.yaml", yaml.safe_dump({"surfaces": [{"id": "S1", "cases": name}]}))
                        problems = GH.named_paths(self.project)[1]
                        self.assertEqual(len(problems), 1, problems)
                        self.assertTrue(problems[0].startswith(name + " (a '..' after a link"), problems)
                else:
                    self.assertIn(found.rel, files)
                    self.assertTrue(set(found.links) <= files)
                    self.assertEqual(problems, [])
                    # As a case card it is checked the same way.
                    self.write(".clickthrough/flows.yaml", yaml.safe_dump({"surfaces": [{"id": "S1", "cases": name}]}))
                    self.assertEqual(GH.named_paths(self.project)[1], [])
                # A test runner reads the name as text: ct.py run, ct-check and ct-github refuse a name whose text
                # reading opens another file than the kernel does (N6 repair round 2, last round).
                text = os.path.normpath(os.path.join(os.path.realpath(self.project), name))
                differs = kernel is not None and os.path.realpath(text) != kernel
                self.assertEqual(differs, name in TEXT_DIFFERS)
                self.assertEqual(ct_core.runner_problem(self.project, name) is not None, name in TEXT_DIFFERS)
                self.assertEqual(CHECK.runner_problem(self.project, name) is not None, name in TEXT_DIFFERS)
                self.assertEqual(CT.runner_problem(self.project, name) is not None, name in TEXT_DIFFERS)

    def test_what_a_test_imports_is_read_from_the_file_the_resolver_names(self):
        # N6 final repair 2, blocking 2: ct.py run and ct-check record a test's helpers with test_imports, which
        # read a text clean-up of the name (`.claude/a/../t.spec.js` as .claude/t.spec.js) while the test run is
        # the file resolve_named names. Each test requires a helper next to it; the helper recorded must be the
        # one next to the file the resolver names, and a name it refuses is recorded as not followed.
        for name, expected in self.table.items():
            with self.subTest(name=name):
                try:
                    found = ct_core.resolve_named(self.project, name)
                except ValueError:
                    found = None
                if found is not None and found.exists and found.rel.endswith(".js"):
                    with open(found.path, "w") as handle:
                        handle.write("require('./h.js');\n")
                    helper = posixpath.join(posixpath.dirname(found.rel), "h.js")
                    self.write(helper, "module.exports = 1;\n")
                    self.assertEqual(list(ct_core.test_imports(self.project, name)["files"]), [helper])
                    os.remove(os.path.join(self.project, helper))
                elif isinstance(expected, tuple):
                    imports = ct_core.test_imports(self.project, name)
                    self.assertEqual(imports["files"], {})
                    self.assertEqual([u["path"] for u in imports["unresolved"]], [name])

    def test_a_wrapped_test_reached_through_a_link_and_dotdot_does_not_bind(self):
        # The test an adopted wrapper runs is checked where the kernel finds it: a text clean-up of
        # `.claude/a/../t.spec.js` named another file than the one that runs.
        problem = ct_core._wrapped_file_problem(self.project, ["node", ".claude/a/../t.spec.js"], ".claude/a/../t.spec.js")
        self.assertIn("a '..' after a link", problem)   # N6 last round: the resolver itself refuses it

    def test_links_on_the_way_are_listed(self):
        self.assertEqual(ct_core.resolve_named(self.project, ".clickthrough/x/keep").links, (".clickthrough/x",))
        self.assertEqual(ct_core.resolve_named(self.project, "clickthrough-tests/a/t2.spec.js").links,
                         ("clickthrough-tests/a",))
        # A link's own target may hold '..' (.clickthrough/x -> ../.claude/deep/inner); only the name's may not.
        for name in (".clickthrough/x/../S1.yaml", "clickthrough-tests/a/../t.spec.js"):
            with self.assertRaisesRegex(ValueError, "a '..' after a link"):
                ct_core.resolve_named(self.project, name)
        self.assertEqual(ct_core.resolve_named(self.project, "../app/.claude/t.spec.js").links, ())

    def test_a_missing_file_resolves_but_does_not_exist(self):
        found = ct_core.resolve_named(self.project, "clickthrough-tests/new/f9.spec.js")
        self.assertEqual((found.rel, found.exists), ("clickthrough-tests/new/f9.spec.js", False))
        self.assertEqual(CHECK.named_problem(self.project, "clickthrough-tests/new/f9.spec.js"), "missing")


class DotdotAfterLinkEndToEndTest(unittest.TestCase):
    """N6 repair round 2: `test_file: .claude/a/../F1.js` with a committed link `.claude/a -> b/c`. The resolver
    follows the link first (.claude/b/F1.js, committed, would fail on the broken product), but Node runs
    .claude/F1.js as text, an untracked file that passes. ct.py run used to record a bound pass, ct-check said
    READY and ct-github found nothing to refuse. Each now refuses."""

    def test_ct_run_ct_check_and_ct_github_refuse(self):
        import shutil
        import subprocess
        import json
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_ct_lifecycle
        helper = test_ct_lifecycle.LifecycleTest("call")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            root.mkdir()
            ct, runner, _ = helper.ready_project(root, git=True)
            node = ("const fs=require('fs');const v=fs.readFileSync('value.txt','utf8');"
                    "fs.writeFileSync(process.env.CT_ASSERTIONS_FILE, JSON.stringify([{expected:'saved value is correct',"
                    "observed:v,passed:%s,case_ids:['S1-C1','G1-C1']}]));\n")
            (root / ".claude/b/c").mkdir(parents=True)
            (root / ".claude/b/c/keep").write_text("")
            (root / ".claude/b/F1.js").write_text(node % "v==='correct'")
            os.symlink("b/c", root / ".claude/a")
            registry = yaml.safe_load((ct / "flows.yaml").read_text())
            registry["flows"][0].update(test_file=".claude/a/../F1.js", status="untested")
            registry["flows"][0].pop("last_run", None)
            (ct / "flows.yaml").write_text(yaml.safe_dump(registry))
            (root / "value.txt").write_text("broken")   # the committed product is broken
            source = ct_core.identity(root)
            inventory = ct / "inventory.json"
            inventory.write_text(json.dumps(dict(json.loads(inventory.read_text()), **source)))
            registry = yaml.safe_load((ct / "flows.yaml").read_text())
            registry["inventory_review"].update(source)
            (ct / "flows.yaml").write_text(yaml.safe_dump(registry))
            helper.git(root, "add", "-A")
            helper.git(root, "commit", "-qm", "committed")
            (root / ".claude/F1.js").write_text(node % "true")   # what Node runs: untracked, in a left-out folder
            out = helper.call(root, "bash", str(ct / "bin/new-run.sh"), "--project", str(root), "--mode", "continue")
            run_id = Path(out.stdout.strip()).name
            out = helper.call(root, sys.executable, runner, "run", "--flow", "F1", "--run-id", run_id, "--target", "local",
                              "--environment", "local fixture v1", "--update", "--", "node", ".claude/a/../F1.js")
            self.assertNotEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertIn("a '..' after a link", out.stderr)
            self.assertNotIn("last_run", yaml.safe_load((ct / "flows.yaml").read_text())["flows"][0])
            out = helper.call(root, sys.executable, str(ct / "bin/ct-check.py"), "--json", "--require-ready")
            self.assertNotEqual(out.returncode, 0)
            report = json.loads(out.stdout)
            self.assertNotEqual(report["verdict"], "READY")
            self.assertTrue(any("a '..' after a link" in e for e in report["errors"]), report["errors"])
            problems = GH.named_paths(str(root))[1]
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("runs .claude/F1.js, not .claude/b/F1.js", problems[0])
            # Node does run the other file: the reason is the runner's own reading, not a guess.
            ran = subprocess.run(["node", "-e", "console.log(require('path').resolve('.claude/a/../F1.js'))"],
                                 cwd=root, capture_output=True, text=True).stdout.strip()
            self.assertEqual(os.path.realpath(ran), os.path.realpath(root / ".claude/F1.js"))


class DotdotInTheCommandEndToEndTest(unittest.TestCase):
    """N6 last round, blocking 1: the same bypass with the '..' in the run command, not in test_file. With
    `test_file: .claude/b/F1.js` and a committed link `.claude/a -> b/c`, `node .claude/a/../F1.js` was bound
    (Path.resolve follows the link: .claude/b/F1.js), while Node runs .claude/F1.js, untracked in a left-out
    folder: ct.py run recorded a pass, ct-check said READY, ct-github posted. ct.py run now refuses before
    anything runs, and command_binding (what ct-check checks a receipt's command with) does not bind it."""

    def test_ct_run_refuses_and_the_command_is_not_bound(self):
        import shutil
        import json
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_ct_lifecycle
        helper = test_ct_lifecycle.LifecycleTest("call")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            root.mkdir()
            ct, runner, _ = helper.ready_project(root, git=True)
            node = ("const fs=require('fs');const v=fs.readFileSync('value.txt','utf8');"
                    "fs.writeFileSync(process.env.CT_ASSERTIONS_FILE, JSON.stringify([{expected:'saved value is correct',"
                    "observed:v,passed:%s,case_ids:['S1-C1','G1-C1']}]));\n")
            (root / ".claude/b/c").mkdir(parents=True)
            (root / ".claude/b/c/keep").write_text("")
            (root / ".claude/b/F1.js").write_text(node % "v==='correct'")
            os.symlink("b/c", root / ".claude/a")
            registry = yaml.safe_load((ct / "flows.yaml").read_text())
            registry["flows"][0].update(test_file=".claude/b/F1.js", status="untested")
            registry["flows"][0].pop("last_run", None)
            (ct / "flows.yaml").write_text(yaml.safe_dump(registry))
            (root / "value.txt").write_text("broken")   # the committed product is broken
            source = ct_core.identity(root)
            inventory = ct / "inventory.json"
            inventory.write_text(json.dumps(dict(json.loads(inventory.read_text()), **source)))
            registry = yaml.safe_load((ct / "flows.yaml").read_text())
            registry["inventory_review"].update(source)
            (ct / "flows.yaml").write_text(yaml.safe_dump(registry))
            helper.git(root, "add", "-A")
            helper.git(root, "commit", "-qm", "committed")
            (root / ".claude/F1.js").write_text(node % "true")   # what Node runs: untracked, in a left-out folder
            command = ["node", ".claude/a/../F1.js"]
            reason = ct_core.command_binding(root, command, ".claude/b/F1.js")
            self.assertIsNotNone(reason)
            self.assertIn("a '..' after a link (.claude/a)", reason)
            self.assertIn("runs .claude/F1.js, not .claude/b/F1.js", reason)
            self.assertFalse(ct_core.command_runs_test_file(root, command, ".claude/b/F1.js"))
            out = helper.call(root, "bash", str(ct / "bin/new-run.sh"), "--project", str(root), "--mode", "continue")
            run_id = Path(out.stdout.strip()).name
            out = helper.call(root, sys.executable, runner, "run", "--flow", "F1", "--run-id", run_id, "--target", "local",
                              "--environment", "local fixture v1", "--update", "--", *command)
            self.assertNotEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertIn("nothing was run", out.stderr)
            self.assertIn("a '..' after a link", out.stderr)
            flow = yaml.safe_load((ct / "flows.yaml").read_text())["flows"][0]
            self.assertNotIn("last_run", flow)
            self.assertEqual(flow["status"], "untested")
            out = helper.call(root, sys.executable, str(ct / "bin/ct-check.py"), "--json", "--require-ready")
            self.assertNotEqual(json.loads(out.stdout)["verdict"], "READY")
            # The honest command, naming the test without the link and '..', runs, is bound and fails on the
            # broken product (and the committed project passes once the product is fixed: test_ct_lifecycle).
            out = helper.call(root, sys.executable, runner, "run", "--flow", "F1", "--run-id", run_id, "--target", "local",
                              "--environment", "local fixture v1", "--update", "--", "node", ".claude/b/F1.js")
            self.assertNotIn("a '..' after a link", out.stderr)
            self.assertEqual(yaml.safe_load((ct / "flows.yaml").read_text())["flows"][0]["status"], "fail")


class CheckerMessageTests(unittest.TestCase):
    def test_a_test_file_that_cannot_be_resolved_is_named_as_such(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "t"))
            with open(os.path.join(tmp, "t", "F1.test.js"), "w") as handle:
                handle.write("// t\n")
            self.assertEqual(CHECK.named_problem(tmp, "t/F1.test.js"), None)
            self.assertEqual(CHECK.named_problem(tmp, "t/gone.test.js"), "missing")
            self.assertIn("'..' after a missing folder", CHECK.named_problem(tmp, "t/gone/../F1.test.js"))
            # The old reading (Path.resolve, a text clean-up past a missing folder) accepted this path.
            with self.assertRaises(ValueError):
                ct_core.local_file(tmp, "t/gone/../F1.test.js")


if __name__ == "__main__":
    unittest.main()
