"""One resolver for the paths the audit names (N6 final repair): ct.py run, ct-check.py and ct-github.py read a
flow's test_file, a case card and a helper a receipt records through ct_core.resolve_named, so the file
ct-github compares with HEAD is the file the gate reads. Each tricky path below is resolved by all three, and by
the kernel, and they must agree."""
import importlib.util
import os
import posixpath
import subprocess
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
        self.text_differs = set(TEXT_DIFFERS)
        # Case variants: on a case-sensitive file system nothing is there, and the '..' after it cannot be taken. On
        # one that ignores case the kernel finds the file under the name as spelled, which Git does not record, so
        # ct-github counts it as changed; and .Claude/a is the link, so the '..' after it is refused like any other,
        # though the kernel opens the file there. Either way the three must agree.
        if os.path.exists(os.path.join(self.project, ".CLAUDE")):
            self.table[".CLAUDE/t.spec.js"] = ".CLAUDE/t.spec.js"
            self.table[".Claude/a/../t.spec.js"] = ("error", "a '..' after a link (.Claude/a)")
            self.text_differs.add(".Claude/a/../t.spec.js")
        else:
            self.table[".CLAUDE/t.spec.js"] = None
            self.table[".Claude/a/../t.spec.js"] = ("error", "'..' after a missing folder")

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
                                                           or name in self.text_differs)):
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
                    if name in self.text_differs:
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
                self.assertEqual(differs, name in self.text_differs)
                self.assertEqual(ct_core.runner_problem(self.project, name) is not None, name in self.text_differs)
                self.assertEqual(CHECK.runner_problem(self.project, name) is not None, name in self.text_differs)
                self.assertEqual(CT.runner_problem(self.project, name) is not None, name in self.text_differs)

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


class HelperUnderAnotherNameTests(unittest.TestCase):
    """What a test imports is looked up under the name the import gives, not only in the list of project files: a
    helper reached under another spelling (a letter case the disk ignores, a link) was in no list, so it was neither
    recorded nor listed as not followed, and a weakened one went unnoticed."""

    def project(self, files, links=(), git=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        for name, target in links:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, root / name)
        if git:
            subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
        return root

    def imports(self, root, test):
        found = ct_core.test_imports(root, test)
        self.assertEqual(found["unresolved"], [])
        return sorted(found["files"])

    def test_the_helper_of_a_test_named_in_another_letter_case(self):
        files = {".claude/t.spec.js": "require('./lib/h.js');\nrequire('./pages');\n", ".claude/lib/h.js": "require('./i');\n",
                 ".claude/lib/i.js": "", ".claude/pages/index.js": "", "e2e/t.spec.js": "import './h.js'\n", "e2e/h.js": "",
                 "e2e/g.spec.js": "const all = import.meta.glob('./parts/*.js')\n", "e2e/parts/p.js": ""}
        for git in (False, True):
            root = self.project(files, git=git)
            folds = (root / ".CLAUDE").exists()   # a disk that ignores letter case
            for test, helpers in ((".CLAUDE/t.spec.js", [".CLAUDE/lib/h.js", ".CLAUDE/lib/i.js", ".CLAUDE/pages/index.js"]),
                                  ("E2E/t.spec.js", ["E2E/h.js"]), ("E2E/g.spec.js", ["E2E/parts/p.js"])):
                with self.subTest(git=git, test=test):
                    self.assertEqual(self.imports(root, test), helpers if folds else [])
                    exact = test.replace("CLAUDE", "claude").replace("E2E", "e2e")
                    self.assertEqual(self.imports(root, exact),
                                     [h.replace("CLAUDE", "claude").replace("E2E", "e2e") for h in helpers])

    def test_a_helper_beside_the_test_in_a_folder_a_link_also_leads_to(self):
        # One of the two links is walked before the folder and the other after it, whatever the order of the walk.
        for top in (".claude", "clickthrough-tests"):
            for git in (False, True):
                root = self.project({f"{top}/m/c/t.spec.js": "require('./h.js');\n", f"{top}/m/c/h.js": "",
                                     f"{top}/m/c/t.py": "from . import p\n", f"{top}/m/c/p.py": ""},
                                    [(f"{top}/a", "m/c"), (f"{top}/z", "m/c")], git=git)
                for test, helper in (("t.spec.js", "h.js"), ("t.py", "p.py")):
                    with self.subTest(top=top, git=git, test=test):
                        found = self.imports(root, f"{top}/m/c/{test}")
                        # The helper hash covers a file in the tests folder.
                        self.assertEqual(found, [f"{top}/m/c/{helper}"] if top == ".claude" else [])
                        names = ct_core._files_below(root, top)
                        self.assertLessEqual({f"{top}/{at}/{helper}" for at in ("a", "m/c", "z")}, names)

    def test_a_helper_named_through_a_link(self):
        links = [(".claude/a", "m/c"), (".claude/z", "m/c"), (".claude/lib/pkg", "../m/c")]
        files = {".claude/m/c/h.js": "require('./i.js');\n", ".claude/m/c/i.js": "", ".claude/m/c/index.js": "",
                 ".claude/m/c/p.py": "", ".claude/m/c/__init__.py": ""}
        for at in ("a", "z", "m/c"):
            files[f".claude/{at.replace('/', '')}.spec.js"] = f"require('./{at}/h.js');\nrequire('./{at}');\n"
        files[".claude/t.py"] = "import sys\nsys.path.insert(0, '.claude/lib')\nfrom pkg.p import good\n"
        for git in (False, True):
            root = self.project(files, links, git=git)
            for at in ("a", "z", "m/c"):
                with self.subTest(git=git, at=at):
                    self.assertEqual(self.imports(root, f".claude/{at.replace('/', '')}.spec.js"),
                                     [f".claude/{at}/{name}" for name in ("h.js", "i.js", "index.js")])
            with self.subTest(git=git, at="lib/pkg"):
                self.assertIn(".claude/lib/pkg/p.py", self.imports(root, ".claude/t.py"))

    def test_links_that_go_round_end_and_the_helper_behind_them_is_recorded(self):
        links = [(".claude/self", "."), (".claude/up", ".."), (".claude/b/back", "../c"), (".claude/c/back", "../b"),
                 (".claude/loop", "loop")]
        files = {".claude/t.spec.js": "require('./self/self/h.js');\nrequire('./b/back/back/i.js');\n"
                                      "require('./loop/h.js');\n",
                 ".claude/h.js": "", ".claude/b/i.js": "", ".claude/c/j.js": ""}
        for git in (False, True):
            with self.subTest(git=git):
                root = self.project(files, links, git=git)
                self.assertEqual(self.imports(root, ".claude/t.spec.js"),
                                 [".claude/b/back/back/i.js", ".claude/self/self/h.js"])
                names = ct_core._files_below(root, ".claude")
                self.assertLessEqual({".claude/b/back/j.js", ".claude/c/back/i.js"}, names)
                self.assertFalse({n for n in names if "self/" in n or "back/back" in n})

    def test_helpers_that_import_each_other_through_links_that_go_round_are_read_once(self):
        # Every file imports every other one through three links to its own folder: names without end.
        each = [f"h{i}.js" for i in range(6)]
        text = "".join(f"require('./{link}/{name}');\n" for link in ("one", "two", "three") for name in each)
        root = self.project({f".claude/{name}": text for name in ("t.spec.js", *each)},
                            [(f".claude/{link}", ".") for link in ("one", "two", "three")])
        found = self.imports(root, ".claude/t.spec.js")
        self.assertEqual({os.path.basename(name) for name in found}, set(each))
        self.assertLessEqual(len(found), 2 * len(each))

    def test_folders_that_all_link_to_each_other_are_listed_without_trying_every_name(self):
        many = [f"d{i:02}" for i in range(12)]
        root = self.project({**{f".claude/{d}/{d}.js": "" for d in many}, ".claude/t.spec.js": "require('./d00/d11/d05/d05.js')\n"},
                            [(f".claude/{d}/{e}", f"../{e}") for d in many for e in many if d != e])
        limit = ct_core.MAX_LINKED_FOLDERS
        self.addCleanup(setattr, ct_core, "MAX_LINKED_FOLDERS", limit)
        ct_core.MAX_LINKED_FOLDERS = 200
        cut = set()
        names = ct_core._files_below(root, ".claude", cut)
        self.assertEqual(cut, {".claude"})
        self.assertLessEqual({f".claude/{d}/{d}.js" for d in many} | {".claude/d00/d11/d11.js", ".claude/d11/d00/d00.js"}, names)
        self.assertLess(len(names), 300)
        found = ct_core.test_imports(root, ".claude/t.spec.js")
        self.assertEqual(list(found["files"]), [".claude/d00/d11/d05/d05.js"])
        self.assertEqual([u["path"] for u in found["unresolved"]], [".claude"])   # said, not dropped
        self.assertIn("another name", found["unresolved"][0]["reason"])

    def test_a_script_helper_git_ignores_is_recorded_and_installed_or_built_folders_are_not_read(self):
        root = self.project({"e2e/t.spec.js": "require('./made.js');\nrequire('../dist/app.js');\nrequire('./gone.js');\n",
                             "e2e/made.js": "", "dist/app.js": "", ".gitignore": "made.js\ndist/\n"}, git=True)
        self.assertEqual(self.imports(root, "e2e/t.spec.js"), ["e2e/made.js"])

    def test_a_script_helper_git_ignores_is_recorded_beside_a_listed_file_the_import_may_mean_too(self):
        # Node loads the ignored file in each case: a compiled .js before the .ts, a file before a folder's index,
        # and the index of a folder in which Git lists other files only.
        for spec, listed, ignored in (("./made", "made.ts", "made.js"), ("./made.js", "made.ts", "made.js"),
                                      ("./made", "made/index.js", "made.js"), ("./lib", "lib/util.js", "lib/index.js")):
            with self.subTest(spec=spec, listed=listed):
                root = self.project({"e2e/t.spec.js": f"require('{spec}');\n", f"e2e/{listed}": "", f"e2e/{ignored}": "",
                                     ".gitignore": f"/e2e/{ignored}\n"}, git=True)
                found = self.imports(root, "e2e/t.spec.js")
                self.assertIn(f"e2e/{ignored}", found)
                if not listed.startswith("lib/"):
                    self.assertIn(f"e2e/{listed}", found)

    def test_an_ignored_folder_is_not_recorded_when_a_listed_file_has_the_name(self):
        # Node loads report.js for './report', never the folder report/ beside it.
        root = self.project({"e2e/t.spec.js": "require('./report');\n", "e2e/report.js": "", "e2e/report/package.json": "{}",
                             "e2e/report/z.js": "", "e2e/report/out.txt": "", ".gitignore": "/e2e/report/\n"}, git=True)
        self.assertEqual(self.imports(root, "e2e/t.spec.js"), ["e2e/report.js"])

    def test_what_a_linked_helper_imports_is_recorded_beside_the_link_and_beside_the_real_file(self):
        # Node looks a relative import up beside the real file: that is the last file named in each case.
        cases = (
            (".claude/t.spec.js", "require('./a/x.js');\n", (".claude/a", "m/c"),
             {".claude/m/c/x.js": "require('../h.js');\n", ".claude/m/h.js": ""}, [".claude/a/x.js", ".claude/m/h.js"]),
            ("clickthrough-tests/t.spec.js", "require('./helpers/login.js');\n", ("clickthrough-tests/helpers", "../shared/helpers"),
             {"shared/helpers/login.js": "require('../config.js');\n", "shared/config.js": ""}, ["shared/config.js"]),
            ("e2e/t.spec.js", "require('./x.js');\n", ("e2e/x.js", "../shared/x.js"),
             {"shared/x.js": "require('./h.js');\n", "shared/h.js": "", "e2e/h.js": ""}, ["e2e/h.js", "e2e/x.js", "shared/h.js"]),
            ("e2e/t.spec.js", "require('./x.js');\n", ("e2e/x.js", "../shared/x.js"),
             {"shared/x.js": "const all = import.meta.glob('./parts/*.js');\n", "shared/parts/p.js": ""},
             ["e2e/x.js", "shared/parts/p.js"]),
            ("e2e/t.spec.js", "import './x.css';\n", ("e2e/x.css", "../shared/x.css"),
             {"shared/x.css": "@import 'h.css';\n", "shared/h.css": ""}, ["e2e/x.css", "shared/h.css"]),
            ("e2e/t.spec.js", "require('./x.js');\n", ("e2e/x.js", "../shared/x.js"),
             {"shared/x.js": "require('./made.js');\n", "shared/made.js": "", ".gitignore": "made.js\n"},
             ["e2e/x.js", "shared/made.js"]),
        )
        for test, text, link, files, expected in cases:
            for git in (False, True):
                with self.subTest(files=list(files), git=git):
                    root = self.project({test: text, **files}, [link], git=git)
                    self.assertEqual(self.imports(root, test), expected)

    def test_a_linked_helper_that_imports_a_file_outside_the_project_is_listed_as_not_followed(self):
        for text in ("require('./h.js');\n", "const all = import.meta.glob('./parts/*.js');\n"):
            for git in (False, True):
                with self.subTest(text=text, git=git):
                    root = self.project({"app/e2e/t.spec.js": "require('./x.js');\nrequire('./lib/y.js');\n", "shared/x.js": text,
                                         "shared/h.js": "", "shared/lib/y.js": "require('./z.js');\n", "shared/lib/z.js": ""},
                                        [("app/e2e/x.js", "../../shared/x.js"), ("app/e2e/lib", "../../shared/lib")]) / "app"
                    if git:
                        subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
                        subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
                    found = ct_core.test_imports(root, "e2e/t.spec.js")
                    # What the linked folder itself holds is reached through the link, so it is recorded.
                    self.assertEqual(list(found["files"]), ["e2e/lib/y.js", "e2e/lib/z.js", "e2e/x.js"])
                    self.assertEqual([u["path"] for u in found["unresolved"]], ["e2e/x.js"])
                    self.assertIn("outside the project", found["unresolved"][0]["reason"])

    def test_a_few_folders_that_all_link_to_each_other_are_not_listed_under_every_name(self):
        # Seven folders of five files gave 50,036 names, and more than ten seconds for each flow.
        many = range(7)
        root = self.project({**{f".claude/d{i}/f{n}.js": "" for i in many for n in range(5)},
                             ".claude/t.spec.js": "require('./d0/l1/l2/l3/l4/l5/l6/f0.js');\n"},
                            [(f".claude/d{i}/l{j}", f"../d{j}") for i in many for j in many if i != j])
        self.assertLess(len(ct_core._files_below(root, ".claude")), 10_000)
        found = ct_core.test_imports(root, ".claude/t.spec.js")
        self.assertEqual(list(found["files"]), [".claude/d0/l1/l2/l3/l4/l5/l6/f0.js"])
        self.assertEqual([u["path"] for u in found["unresolved"]], [".claude"])


class DotdotAfterLinkEndToEndTest(unittest.TestCase):
    """N6 repair round 2: `test_file: .claude/a/../F1.js` with a committed link `.claude/a -> b/c`. The resolver
    follows the link first (.claude/b/F1.js, committed, would fail on the broken product), but Node runs
    .claude/F1.js as text, an untracked file that passes. ct.py run used to record a bound pass, ct-check said
    READY and ct-github found nothing to refuse. Each now refuses."""

    def test_ct_run_ct_check_and_ct_github_refuse(self):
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
