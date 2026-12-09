#!/usr/bin/env python3
"""An allow-list HTTPS proxy: the only way out of the agent's container network.

  egress-proxy.py --listen 0.0.0.0:3128 --allow api.anthropic.com --log /log/egress.jsonl

It accepts only `CONNECT host:port` for a host named exactly by an --allow (port 443 unless the
--allow says `host:port`), then relays bytes without reading them. Plain HTTP requests, other
hosts, other ports, and IP addresses that are not listed get 403. Every request, allowed or not,
is one JSON line in --log: time, client, host, port, allowed. The log is how the confirmation run
finds out which hosts Claude Code really needs, and how an audit shows that an agent tried to
reach anything else.

Standard library only, so it runs in any Python 3.11+ image. Not installed into projects; it is a
tool for evaluating the pack itself.
"""
import argparse
from datetime import datetime, timezone
import json
import selectors
import socket
import socketserver
import sys
import threading

HEADER_LIMIT = 8192
CONNECT_TIMEOUT = 15


def parse_allow(values):
    allowed = set()
    for value in values:
        text = value.strip().lower()
        host, port = text.split(':') if text.count(':') == 1 else (text, '')
        if not host or (port and not port.isdigit()):
            raise ValueError(f'bad --allow {value!r}')
        allowed.add((host, int(port) if port else 443))
    return allowed


class Handler(socketserver.StreamRequestHandler):
    def log(self, **fields):
        record = {'at': datetime.now(timezone.utc).isoformat(), 'client': self.client_address[0], **fields}
        with self.server.log_lock, open(self.server.log_path, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(record) + '\n')

    def refuse(self, code=403, reason='Forbidden'):
        self.wfile.write(f'HTTP/1.1 {code} {reason}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n'.encode())

    def handle(self):
        head = b''
        while b'\r\n\r\n' not in head and len(head) < HEADER_LIMIT:
            chunk = self.connection.recv(1024)
            if not chunk:
                return
            head += chunk
        line = head.split(b'\r\n', 1)[0].decode('latin-1')
        parts = line.split()
        if len(parts) != 3 or parts[0].upper() != 'CONNECT':
            self.log(method=parts[0] if parts else '', target=parts[1][:200] if len(parts) > 1 else '', allowed=False)
            return self.refuse()
        host, _, port = parts[1].rpartition(':')
        host = host.strip('[]').lower()
        port = int(port) if port.isdigit() else -1
        allowed = (host, port) in self.server.allowed
        self.log(method='CONNECT', host=host, port=port, allowed=allowed)
        if not allowed:
            return self.refuse()
        try:
            upstream = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT)
        except OSError:
            return self.refuse(502, 'Bad Gateway')
        upstream.settimeout(None)
        self.connection.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')
        rest = head.split(b'\r\n\r\n', 1)[1]
        if rest:
            upstream.sendall(rest)
        relay(self.connection, upstream)


def relay(client, upstream):
    selector = selectors.DefaultSelector()
    selector.register(client, selectors.EVENT_READ, upstream)
    selector.register(upstream, selectors.EVENT_READ, client)
    try:
        while True:
            for key, _ in selector.select():
                data = key.fileobj.recv(65536)
                if not data:
                    return
                key.data.sendall(data)
    except OSError:
        return
    finally:
        selector.close()
        upstream.close()


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(listen, allowed, log_path):
    host, _, port = listen.rpartition(':')
    server = Server((host or '0.0.0.0', int(port)), Handler)
    server.allowed, server.log_path, server.log_lock = allowed, log_path, threading.Lock()
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--listen', required=True, help='address:port to listen on')
    parser.add_argument('--allow', action='append', required=True, help='host or host:port (default port 443)')
    parser.add_argument('--log', required=True, help='JSON lines file of every request')
    args = parser.parse_args(argv)
    try:
        allowed = parse_allow(args.allow)
    except ValueError as error:
        parser.error(str(error))
    server = serve(args.listen, allowed, args.log)
    print(f'egress-proxy: listening on {args.listen}; allowed: '
          + ', '.join(f'{h}:{p}' for h, p in sorted(allowed)), file=sys.stderr, flush=True)
    server.serve_forever()


if __name__ == '__main__':
    sys.exit(main())
