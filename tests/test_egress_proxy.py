"""sandbox/agent/egress-proxy.py lets through CONNECT to listed hosts only, and logs every request. Local sockets only."""
import importlib.util
import json
from pathlib import Path
import socket
import socketserver
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parent.parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PROXY = load('egress_proxy', ROOT / 'sandbox' / 'agent' / 'egress-proxy.py')


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        while True:
            data = self.request.recv(1024)
            if not data:
                return
            self.request.sendall(data.upper())


class ProxyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / 'egress.jsonl'
        self.echo = socketserver.ThreadingTCPServer(('127.0.0.1', 0), Echo)
        self.echo.daemon_threads = True
        self.port = self.echo.server_address[1]
        allowed = PROXY.parse_allow([f'127.0.0.1:{self.port}', 'api.anthropic.com'])
        self.proxy = PROXY.serve('127.0.0.1:0', allowed, str(self.log))
        for server in (self.echo, self.proxy):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

    def ask(self, request):
        client = socket.create_connection(self.proxy.server_address, timeout=5)
        self.addCleanup(client.close)
        client.sendall(request.encode())
        return client, client.recv(1024).decode()

    def records(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_a_listed_host_is_relayed(self):
        client, answer = self.ask(f'CONNECT 127.0.0.1:{self.port} HTTP/1.1\r\nHost: x\r\n\r\n')
        self.assertTrue(answer.startswith('HTTP/1.1 200'))
        client.sendall(b'hello')
        self.assertEqual(client.recv(1024), b'HELLO')
        self.assertEqual(self.records()[-1]['allowed'], True)

    def test_other_hosts_ports_and_plain_http_are_refused_and_logged(self):
        for request in ('CONNECT example.com:443 HTTP/1.1\r\n\r\n',
                        'CONNECT api.anthropic.com:80 HTTP/1.1\r\n\r\n',
                        f'CONNECT localhost:{self.port} HTTP/1.1\r\n\r\n',
                        'CONNECT api.anthropic.com.evil.test:443 HTTP/1.1\r\n\r\n',
                        'GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n'):
            _, answer = self.ask(request)
            self.assertTrue(answer.startswith('HTTP/1.1 403'), request)
        records = self.records()
        self.assertEqual(len(records), 5)
        self.assertFalse(any(r['allowed'] for r in records))
        self.assertEqual([r.get('host') for r in records[:4]],
                         ['example.com', 'api.anthropic.com', 'localhost', 'api.anthropic.com.evil.test'])
        self.assertEqual(records[4]['method'], 'GET')

    def test_allow_defaults_to_port_443_and_rejects_bad_ports(self):
        self.assertEqual(PROXY.parse_allow(['API.anthropic.com']), {('api.anthropic.com', 443)})
        with self.assertRaises(ValueError):
            PROXY.parse_allow(['host:https'])


if __name__ == '__main__':
    unittest.main()
