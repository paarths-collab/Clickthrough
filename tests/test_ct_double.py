"""Tests for scripts/ct-double.py: the stand-in for outside services."""
import json
import http.client
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import scaled, wait_for  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "ct-double.py")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class DoubleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        config = os.path.join(cls.tmp.name, "double.json")
        with open(config, "w") as handle:
            json.dump({"routes": [{"method": "GET", "path": "/v1/accounts*", "status": 200, "json": {"items": [1]}},
                {"method": "POST", "path": "/hooks/sequence", "required": ["event"], "responses": [
                    {"status": 429, "headers": {"Retry-After": "1"}, "json": {"error": "rate limited"}},
                    {"status": 200, "delay_ms": 20, "json": {"ok": True}}]},
                {"method": "POST", "path": "/hooks/disconnect", "responses": [
                    {"disconnect": True}, {"status": 200, "json": {"ok": True}}]}],
                       "llm": {"replies": [{"match": "delete", "tool_call": {"name": "delete_record", "arguments": {"id": 7}}}],
                               "default": "hello"}}, handle)
        cls.port = free_port()
        log = os.path.join(cls.tmp.name, "double.log")
        with open(log, "w") as stream:
            cls.proc = subprocess.Popen([sys.executable, SCRIPT, "--port", str(cls.port), "--preset", "email",
                                         "--preset", "llm", "--preset", "webhook", "--config", config],
                                        stdout=stream, stderr=subprocess.STDOUT)
        cls.base = f"http://127.0.0.1:{cls.port}"
        # A double that is slow to start, or never starts, fails here with its own
        # output, not later in every test as "connection refused".
        limit = scaled(5)
        deadline = time.monotonic() + limit
        while True:
            try:
                urllib.request.urlopen(cls.base + "/_uf/health", timeout=1)
                break
            except OSError as exc:
                ended = cls.proc.poll() is not None
                if not ended and time.monotonic() < deadline:
                    time.sleep(0.05)
                    continue
                if not ended:
                    cls.proc.kill()
                cls.proc.wait()
                with open(log, errors="replace") as stream:
                    output = stream.read()
                cls.tmp.cleanup()
                why = f"exited {cls.proc.returncode}" if ended else f"did not answer /_uf/health within {limit:g}s ({exc})"
                raise AssertionError(f"ct-double {why}. Its output:\n{output or '(none)'}") from None

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=scaled(5))
        cls.tmp.cleanup()

    def call(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_email_is_caught_with_links(self):
        self.call("POST", "/emails", {"from": "app@x.test", "to": ["ann@inbox.test"], "subject": "Invite",
                                      "html": '<a href="https://app.test/accept?token=t1">Join</a>'},
                  {"Authorization": "Bearer secret"})
        status, inbox = self.call("GET", "/_uf/inbox?to=ann@inbox.test")
        self.assertEqual(status, 200)
        self.assertEqual(inbox[0]["subject"], "Invite")
        self.assertEqual(inbox[0]["links"], ["https://app.test/accept?token=t1"])
        status, requests = self.call("GET", "/_uf/requests?path=/emails")
        self.assertEqual(requests[0]["headers"].get("Authorization"), "<redacted>")

    def test_llm_reply_and_tool_call(self):
        status, body = self.call("POST", "/v1/chat/completions", {"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(body["choices"][0]["message"]["content"], "hello")
        status, body = self.call("POST", "/v1/chat/completions", {"model": "m", "messages": [{"role": "user", "content": "delete it"}]})
        self.assertEqual(body["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(body["choices"][0]["message"]["tool_calls"][0]["function"]["name"], "delete_record")
        status, body = self.call("POST", "/v1/messages", {"model": "m", "messages": [{"role": "user", "content": "delete"}]},
                                 {"anthropic-version": "2023-06-01"})
        self.assertEqual(body["stop_reason"], "tool_use")

    def test_webhook_custom_route_and_unmatched(self):
        self.call("POST", "/hooks/crm", {"event": "person.created", "email": "erased@x.test"})
        status, requests = self.call("GET", "/_uf/requests?path=/hooks/*")
        self.assertEqual(requests[-1]["body"]["email"], "erased@x.test")
        status, body = self.call("GET", "/v1/accounts?x=1")
        self.assertEqual((status, body), (200, {"items": [1]}))
        status, body = self.call("GET", "/v2/unknown")
        self.assertEqual(status, 404)
        status, requests = self.call("GET", "/_uf/requests?path=/v2/unknown")
        self.assertEqual(len(requests), 1)

    def test_empty_email_is_refused(self):
        status, body = self.call('POST', '/emails', {})
        self.assertEqual(status, 400)
        self.assertIn('required', body)

    def test_sequence_overrides_preset_and_can_reset(self):
        self.call('DELETE', '/_uf/requests')
        status, _ = self.call('POST', '/hooks/sequence', {'event': 'created'})
        self.assertEqual(status, 429)
        started = time.monotonic()
        status, _ = self.call('POST', '/hooks/sequence', {'event': 'created'})
        self.assertEqual(status, 200)
        self.assertGreaterEqual(time.monotonic() - started, .015)
        self.call('DELETE', '/_uf/requests')
        self.assertEqual(self.call('POST', '/hooks/sequence', {'event': 'created'})[0], 429)
        self.assertEqual(self.call('POST', '/hooks/sequence', {})[0], 400)

    def test_disconnect_then_success(self):
        with self.assertRaises((http.client.RemoteDisconnected, urllib.error.URLError)):
            self.call('POST', '/hooks/disconnect', {})
        self.assertEqual(self.call('POST', '/hooks/disconnect', {})[0], 200)

    def test_nested_and_query_credentials_are_redacted(self):
        self.call('POST', '/hooks/private?access_token=fake-token', {'nested': {'password': 'fake-password'}, 'url': 'https://example.test/?token=fake-link'})
        status, requests = self.call('GET', '/_uf/requests?path=/hooks/private')
        text = json.dumps(requests[-1])
        self.assertNotIn('fake-', text)
        self.assertIn('<redacted>', text)

    def raw(self, method, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
        finally:
            conn.close()

    def mail(self, address):
        # leave the shared double as found, so other tests see only their own requests
        self.addCleanup(self.call, "DELETE", "/_uf/requests?to=" + address)
        self.call("POST", "/emails", {"from": "app@x.test", "to": [address], "subject": "Reset",
                                      "html": '<a href="https://app.test/reset?token=t-' + address + '">Reset</a>'})

    def test_control_endpoints_refuse_a_browser_origin(self):
        self.mail("origin@inbox.test")
        evil = {"Origin": "https://evil.example"}
        for method, path in (("GET", "/_uf/inbox"), ("GET", "/_uf/requests"), ("DELETE", "/_uf/requests"),
                             ("OPTIONS", "/_uf/requests"), ("GET", "/_uf/health")):
            status, headers, body = self.raw(method, path, evil)
            self.assertEqual(status, 403, (method, path))
            self.assertNotIn("origin@inbox.test", body.decode())
            self.assertFalse([k for k in headers if k.startswith("access-control-")], (method, path, headers))
        # the refused DELETE cleared nothing
        status, inbox = self.call("GET", "/_uf/inbox?to=origin@inbox.test")
        self.assertEqual(len(inbox), 1)

    def test_control_endpoints_send_no_cors_headers_to_test_clients(self):
        for method in ("GET", "OPTIONS"):
            status, headers, _ = self.raw(method, "/_uf/requests")
            self.assertIn(status, (200, 204))
            self.assertFalse([k for k in headers if k.startswith("access-control-")], headers)
        self.assertEqual(self.call("GET", "/_uf/health")[0], 200)

    def test_stub_routes_still_answer_cors(self):
        status, headers, _ = self.raw("GET", "/v1/accounts", {"Origin": "https://app.example"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("access-control-allow-origin"), "https://app.example")
        status, headers, _ = self.raw("OPTIONS", "/v1/accounts", {"Origin": "https://app.example"})
        self.assertEqual(status, 204)
        self.assertIn("DELETE", headers.get("access-control-allow-methods", ""))

    def test_scoped_delete_clears_only_that_recipient(self):
        self.mail("keep@inbox.test")
        self.mail("drop@inbox.test")
        self.addCleanup(self.call, "DELETE", "/_uf/requests?path=/hooks/scoped-keep")
        self.call("POST", "/hooks/scoped-keep", {"event": "kept"})
        status, body = self.call("DELETE", "/_uf/requests?to=drop@inbox.test")
        self.assertEqual((status, body["scoped"]), (200, True))
        self.assertEqual(self.call("GET", "/_uf/inbox?to=drop@inbox.test")[1], [])
        self.assertEqual(len(self.call("GET", "/_uf/inbox?to=keep@inbox.test")[1]), 1)
        text = json.dumps(self.call("GET", "/_uf/requests")[1])
        self.assertNotIn("drop@inbox.test", text)
        self.assertIn("keep@inbox.test", text)
        self.assertEqual(len(self.call("GET", "/_uf/requests?path=/hooks/scoped-keep")[1]), 1)

    def test_scoped_delete_by_path_leaves_other_paths_and_mail(self):
        self.mail("pathkeep@inbox.test")
        self.addCleanup(self.call, "DELETE", "/_uf/requests?path=/hooks/path-b")
        self.call("POST", "/hooks/path-a", {"event": "a"})
        self.call("POST", "/hooks/path-b", {"event": "b"})
        self.call("DELETE", "/_uf/requests?path=/hooks/path-a")
        self.assertEqual(self.call("GET", "/_uf/requests?path=/hooks/path-a")[1], [])
        self.assertEqual(len(self.call("GET", "/_uf/requests?path=/hooks/path-b")[1]), 1)
        self.assertEqual(len(self.call("GET", "/_uf/inbox?to=pathkeep@inbox.test")[1]), 1)

    def inbox_count(self, address):
        return len(self.call("GET", "/_uf/inbox?to=" + address)[1])

    def requests_naming(self, address):
        return [r for r in self.call("GET", "/_uf/requests")[1] if address in json.dumps(r)]

    def test_scoped_delete_matches_whole_addresses_only(self):
        self.mail("aa@exact.test")
        self.mail("a@exact.test")
        self.call("DELETE", "/_uf/requests?to=a@exact.test")
        self.assertEqual(self.inbox_count("a@exact.test"), 0)
        self.assertEqual(self.inbox_count("aa@exact.test"), 1)
        self.assertEqual(len(self.requests_naming('"aa@exact.test"')), 1)

    def test_named_recipients_are_found_and_cleared_by_their_address(self):
        for address in ("alice@named.test", "jane@named.test", "bo@named.test"):
            self.addCleanup(self.call, "DELETE", "/_uf/requests?to=" + address)
        for to in ("Alice <alice@named.test>", '"Doe, Jane" <Jane@Named.test>'):
            self.call("POST", "/emails", {"from": "app@x.test", "to": [to], "subject": "One"})
        self.call("POST", "/email", {"From": "app@x.test", "To": "Bo <bo@named.test>, other@named.test",
                                     "Subject": "Two"})
        for address in ("alice@named.test", "jane@named.test", "bo@named.test", "other@named.test"):
            with self.subTest(address=address):
                self.assertEqual(self.inbox_count(address), 1)
        for address in ("alice@named.test", "jane@named.test", "bo@named.test"):
            with self.subTest(address=address):
                self.call("DELETE", "/_uf/requests?to=" + address)
                self.assertEqual(self.inbox_count(address), 0)
        self.assertEqual(self.inbox_count("alice@named.te"), 0)

    def test_empty_scope_values_are_refused_and_clear_nothing(self):
        self.mail("empty@inbox.test")
        for query in ("to=", "path=", "to=&path=/emails", "to=%20"):
            with self.subTest(query=query):
                status, body = self.call("DELETE", "/_uf/requests?" + query)
                self.assertEqual(status, 400, body)
                self.assertEqual(self.inbox_count("empty@inbox.test"), 1)
                self.assertEqual(len(self.requests_naming("empty@inbox.test")), 1)

    def test_to_and_path_together_clear_the_matching_mail_and_requests_only(self):
        address = "both@inbox.test"
        self.mail(address)  # POST /emails
        self.call("POST", "/email", {"From": "app@x.test", "To": address, "Subject": "Other"})  # POST /email
        self.call("DELETE", "/_uf/requests?to=" + address + "&path=/emails")
        inbox = self.call("GET", "/_uf/inbox?to=" + address)[1]
        self.assertEqual([m["path"] for m in inbox], ["/email"])
        self.assertEqual([r["path"] for r in self.requests_naming(address)], ["/email"])

    def test_control_endpoints_answer_only_a_loopback_host_name(self):
        self.mail("host@inbox.test")
        for host in ("evil.example", "evil.example:%d" % self.port, "127.0.0.1.evil.example", ""):
            for method, path in (("GET", "/_uf/inbox"), ("GET", "/_uf/requests"), ("DELETE", "/_uf/requests")):
                with self.subTest(host=host, method=method):
                    status, _, body = self.raw(method, path, {"Host": host})
                    self.assertEqual(status, 403)
                    self.assertNotIn("host@inbox.test", body.decode())
        self.assertEqual(self.inbox_count("host@inbox.test"), 1)
        for host in ("localhost:%d" % self.port, "127.0.0.1:%d" % self.port, "[::1]:%d" % self.port, "localhost"):
            with self.subTest(host=host):
                self.assertEqual(self.raw("GET", "/_uf/health", {"Host": host})[0], 200)
        # stub routes are not control endpoints and still answer any host
        self.assertEqual(self.raw("GET", "/v1/accounts", {"Host": "api.example"})[0], 200)


class StartupTest(unittest.TestCase):
    def start(self, *extra):
        port = free_port()
        proc = subprocess.Popen([sys.executable, SCRIPT, "--port", str(port), *extra],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, proc)
        return port, proc

    @staticmethod
    def stop(proc):
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=scaled(5))
        proc.stdout.close()
        proc.stderr.close()

    def wait_up(self, port):
        def answers():
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/_uf/health", timeout=1)
                return True
            except OSError:
                return False
        wait_for(answers, "ct-double to answer /_uf/health", 5)

    def test_record_file_is_owner_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = os.path.join(tmp, "requests.jsonl")
            port, _ = self.start("--record", record)
            self.wait_up(port)
            self.assertEqual(os.stat(record).st_mode & 0o777, 0o600)
            with self.assertRaises(urllib.error.HTTPError):  # unmatched route: 404, still recorded
                urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/x", data=b"{}", method="POST"))
            with open(record, encoding="utf-8") as handle:
                self.assertEqual(len(handle.readlines()), 1)
            self.assertEqual(os.stat(record).st_mode & 0o777, 0o600)

    def test_existing_record_file_is_tightened(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = os.path.join(tmp, "requests.jsonl")
            with open(record, "w"):
                pass
            os.chmod(record, 0o644)
            port, _ = self.start("--record", record)
            self.wait_up(port)
            self.assertEqual(os.stat(record).st_mode & 0o777, 0o600)

    def test_non_loopback_host_prints_a_warning(self):
        port, proc = self.start("--host", "0.0.0.0")
        self.wait_up(port)
        proc.terminate()
        _, err = proc.communicate(timeout=scaled(5))
        self.assertIn("warning", err.lower())
        self.assertIn("0.0.0.0", err)

    def test_startup_does_not_look_up_the_machine_name(self):
        # A name lookup that hangs must not delay startup: the lookup is replaced by one that never returns in time.
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "sitecustomize.py"), "w") as handle:
                handle.write("import socket, time\n"
                             "def _slow(*args, **kwargs):\n"
                             "    time.sleep(60)\n"
                             "    return 'localhost'\n"
                             "socket.getfqdn = _slow\n")
            port = free_port()
            env = dict(os.environ, PYTHONPATH=tmp + os.pathsep + os.environ.get("PYTHONPATH", ""))
            proc = subprocess.Popen([sys.executable, SCRIPT, "--port", str(port), "--host", "0.0.0.0"],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
            self.addCleanup(self.stop, proc)
            self.wait_up(port)

    def test_loopback_host_prints_no_warning(self):
        port, proc = self.start("--host", "127.0.0.1")
        self.wait_up(port)
        proc.terminate()
        _, err = proc.communicate(timeout=scaled(5))
        self.assertNotIn("warning", err.lower())


if __name__ == "__main__":
    unittest.main()
