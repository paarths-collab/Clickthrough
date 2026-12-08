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
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(inventory.is_test_path(path), expected)


class TestSampleApps(unittest.TestCase):
    def test_hard_sample_app(self):
        items = run(os.path.join(ROOT, "sample-app-hard"))
        kinds = lambda k: [i["what"] for i in items if i["kind"] == k]
        self.assertEqual(len(kinds("route")), 29)
        self.assertEqual(sorted(kinds("mcp_tool")),
                         sorted(["list_tickets", "get_ticket", "create_ticket", "add_reply", "set_status", "assign_ticket"]))
        self.assertEqual(len(kinds("page")), 16)
        self.assertGreater(len(kinds("email")), 5)


class TestFrameworks(unittest.TestCase):
    FILES = {
        "src/app/(group)/projects/page.tsx": "export default function P() {}\n",
        "src/app/(main)/engineering/tests/page.tsx": "export default function T() {}\n",
        "src/app/api/v1/items/route.ts": "export async function GET() {}\nexport async function POST() {}\n",
        "server/express.js": "app.get('/health', h)\nrouter.post('/api/orders', h)\n",
        "py/app.py": "@app.route('/login', methods=['POST'])\ndef login(): pass\n@router.get('/items')\ndef items(): pass\n",
        "go/main.go": 'http.HandleFunc("/ping", ping)\n',
        "cli/cli.py": "sub.add_parser('export')\n",
        "jobs/worker.ts": "cron.schedule('0 * * * *', run)\n",
        "mail/send.ts": "await resend.emails.send({to})\n",
        "src/app/x/x.test.ts": "app.get('/should-not-count', h)\n",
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
                    'server/api.py': '@app.post(\n    "/orders"\n)\ndef orders(): pass\n',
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
                json.dump({'paths': {'/mounted/orders': {'post': {}}}}, stream)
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
        self.assertIn("GET /x7/2", {r["what"] for r in routes})

    def test_a_state_keeps_what_an_earlier_call_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, {"a.py": "import requests\nrequests.get('https://x.example')\n"})
            state = {}
            first = inventory.scan(tmp, [], state)
            self.assertIs(state["found"], first)
            self.assertTrue(first)


class TestOtherProjectsUnchanged(unittest.TestCase):
    def test_project_without_these_frameworks_is_pinned(self):
        """Pins the inventory a project with none of the client-router frameworks had before they were supported."""
        files = {
            "package.json": package("express", "next"),
            "server/express.js": "app.get('/health', h)\nrouter.post('/api/orders', h)\nconst base = { path: '/z', component: Z }\n",
            "src/app/projects/page.tsx": "export default function P() {}\n",
            "src/pages/about.tsx": "export default function A() {}\n",
            "src/routes/+page.svelte": "<h1>Home</h1>",
            "public/index.html": "<div id=root></div>",
            "app/routes/x.tsx": "export default function X() {}\n",
            "py/app.py": "@app.route('/login', methods=['POST'])\ndef login(): pass\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, files)
            data = json.loads(subprocess.run([sys.executable, SCRIPT, tmp, "--json"], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(sorted((i["kind"], i["what"], i["where"]) for i in data["items"]), [
            ("page", "/", "src/routes/+page.svelte:1"),
            ("page", "/about", "src/pages/about.tsx:1"),
            ("page", "/index.html", "public/index.html:1"),
            ("page", "/projects", "src/app/projects/page.tsx:1"),
            ("route", "GET /health", "server/express.js:1"),
            ("route", "POST /api/orders", "server/express.js:2"),
            ("route", "POST /login", "py/app.py:1"),
        ])
        self.assertEqual(data["diagnostics"], [{"path": "package.json", "reason": "no static adapter for this file; reconcile with runtime/docs"}])


if __name__ == "__main__":
    unittest.main()
