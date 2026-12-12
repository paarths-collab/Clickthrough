#!/usr/bin/env python3
"""ct-double: a local stand-in for outside services, that records everything.

Point the product's service URL (an environment variable such as
RESEND_BASE_URL, OPENAI_BASE_URL, a webhook target or any API base URL) at
this server. It answers like the service would, and keeps every request so
tests can check exactly what the product sent: the email and its links,
the prompt and tool call, the webhook payload.

Usage:
    python3 ct-double.py --port 4010 --preset email --preset llm --preset webhook
    python3 ct-double.py --port 4011 --config double.yaml
    python3 ct-double.py --port 4443 --preset email --tls-cert cert.pem --tls-key key.pem

Presets:
    email    Resend (POST /emails), SendGrid (POST /v3/mail/send), Postmark
             (POST /email), Mailgun (POST /v3/<domain>/messages), SES v2
             (POST /v2/email/outbound-emails). Messages land in the inbox.
    llm      OpenAI-style POST /v1/chat/completions and Anthropic-style
             POST /v1/messages, with scripted replies or tool calls.
    webhook  Accepts any POST under /hooks/ and records it.

Config file (YAML or JSON) for any other service and for scripted replies:
    routes:
      - {method: GET, path: "/v1/accounts*", status: 200, json: {items: []}}
      - {method: POST, path: "/v1/messages/send", status: 201, json: {id: "m_1"}}
    llm:
      replies:
        - {match: "weather", reply: "It is sunny."}
        - {match: "delete", tool_call: {name: "delete_record", arguments: {id: 1}}}
      default: "OK (ct-double)"

Inspect from tests (JSON):
    GET    /_uf/requests[?path=<glob>]   everything received, newest last
    GET    /_uf/inbox[?to=<address>]     emails, with subject, text, html, links
    DELETE /_uf/requests                 clear requests, inbox and sequence counters
    DELETE /_uf/requests?to=<address>    clear only that recipient's messages, and the requests
                                         that name exactly that address
    DELETE /_uf/requests?path=<glob>     clear only requests whose path matches (mail stays)
    DELETE /_uf/requests?to=<a>&path=<g> clear requests matching both, and the messages to <a>
                                         that came from a request on a matching path
    An empty to= or path= is refused (400), never read as "everything".
to= compares addresses, ignoring case and a "Name <address>" display name.

The /_uf/ endpoints answer no browser cross-origin request: a request that
carries an Origin header gets 403 and no CORS headers, so a web page open in
a browser cannot read captured links or clear them. They also answer only a
Host header that names this machine (localhost, 127.x.x.x or [::1], any
port), so a page on another name that resolves here (DNS rebinding) gets 403.
Test code does not send an Origin header and is unaffected. Stub routes still
answer CORS.

Unmatched requests get 404 {"error": "no ct-double route"} and are still
recorded, so you can see what the product tried to call. Authorization
headers are recorded as "<redacted>". Python 3 standard library only
(PyYAML only to read a YAML config).

Limits: a double proves the product calls the service correctly and copes
with its answers; it does not prove the real service behaves the same.
Streaming is supported for the OpenAI shape only (one chunk, then [DONE]).
"""
import argparse
from ct_core import redact
import fnmatch
import ipaddress
import json
import os
import re
import ssl
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
from urllib.parse import parse_qs, urlparse

LOCK = threading.Lock()
REQUESTS = []
INBOX = []
CONFIG = {"routes": [], "llm": {}}
PRESETS = set()
RECORD = None
COUNTERS = {}
LINK = re.compile(r"https?://[^\s\"'<>)]+")


def links_in(*texts):
    found = []
    for text in texts:
        for link in LINK.findall(text or ""):
            link = link.rstrip(".,;")
            if link not in found:
                found.append(link)
    return found


def as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        out = []
        for item in value:
            out.append(item.get("email", "") if isinstance(item, dict) else str(item))
        return out
    if isinstance(value, dict):
        return [value.get("email", "")]
    return [part.strip() for part in str(value).split(",") if part.strip()]


ADDRESS = re.compile(r"[^\s<>,;:\"'()\[\]]+@[^\s<>,;:\"'()\[\]]+")


def addresses_in(value):
    """Every email address in the strings of a request record, lower-cased, matched whole."""
    if isinstance(value, dict):
        return {a for v in value.values() for a in addresses_in(v)}
    if isinstance(value, list):
        return {a for v in value for a in addresses_in(v)}
    return {a.lower() for a in ADDRESS.findall(value)} if isinstance(value, str) else set()


def bare_address(recipient):
    """What `to=` compares: the address inside "Name <address>", else the whole value, lower-cased."""
    named = re.search(r"<([^<>]*@[^<>]*)>\s*$", recipient)
    return (named.group(1) if named else recipient).strip().lower()


def add_mail(provider, sender, to, subject, text, html):
    message = {
        "id": f"msg_{uuid.uuid4().hex[:12]}", "provider": provider, "path": CURRENT.path, "from": sender,
        "to": to, "subject": subject or "", "text": text or "", "html": html or "",
        "links": links_in(text, html), "received_at": time.time(),
    }
    with LOCK:
        INBOX.append(message)
    return message


def email_preset(method, path, body, form):
    if method != "POST":
        return None
    # These are minimal local contracts, not certification of provider compatibility.
    required = {"/emails": ("from", "to", "subject"), "/v3/mail/send": ("from", "personalizations", "content"),
                "/email": ("From", "To", "Subject"), "/v2/email/outbound-emails": ("FromEmailAddress", "Destination", "Content")}
    if path in required and any(not body.get(k) for k in required[path]):
        return 400, {"error": "missing required email fields", "required": required[path]}
    if re.fullmatch(r"/v3/[^/]+/messages", path) and any(not form.get(k) for k in ("from", "to", "subject")):
        return 400, {"error": "missing required form email fields"}
    if path == "/emails":  # Resend
        m = add_mail("resend", body.get("from"), as_list(body.get("to")), body.get("subject"),
                     body.get("text"), body.get("html"))
        return 200, {"id": m["id"]}
    if path == "/v3/mail/send":  # SendGrid
        to = [t for p in body.get("personalizations", []) for t in as_list(p.get("to"))]
        content = {c.get("type"): c.get("value") for c in body.get("content", [])}
        add_mail("sendgrid", (body.get("from") or {}).get("email"), to, body.get("subject"),
                 content.get("text/plain"), content.get("text/html"))
        return 202, {}
    if path == "/email":  # Postmark
        m = add_mail("postmark", body.get("From"), as_list(body.get("To")), body.get("Subject"),
                     body.get("TextBody"), body.get("HtmlBody"))
        return 200, {"MessageID": m["id"], "ErrorCode": 0, "Message": "OK"}
    if re.fullmatch(r"/v3/[^/]+/messages", path):  # Mailgun (form fields)
        get = lambda k: (form.get(k) or [""])[0]
        m = add_mail("mailgun", get("from"), as_list(get("to")), get("subject"), get("text"), get("html"))
        return 200, {"id": f"<{m['id']}@ct-double>", "message": "Queued. Thank you."}
    if path == "/v2/email/outbound-emails":  # SES v2
        dest = body.get("Destination", {})
        simple = (body.get("Content", {}) or {}).get("Simple", {})
        m = add_mail("ses", body.get("FromEmailAddress"), as_list(dest.get("ToAddresses")),
                     (simple.get("Subject") or {}).get("Data"),
                     ((simple.get("Body") or {}).get("Text") or {}).get("Data"),
                     ((simple.get("Body") or {}).get("Html") or {}).get("Data"))
        return 200, {"MessageId": m["id"]}
    return None


def llm_reply(prompt_text):
    cfg = CONFIG.get("llm") or {}
    for rule in cfg.get("replies", []):
        if re.search(rule.get("match", "$^"), prompt_text, re.I):
            return rule
    return {"reply": cfg.get("default", "OK (ct-double)")}


def llm_preset(method, path, body):
    if method != "POST":
        return None
    if path.endswith("/chat/completions"):  # OpenAI shape
        prompt = json.dumps(body.get("messages", []))
        rule = llm_reply(prompt)
        message = {"role": "assistant", "content": rule.get("reply")}
        finish = "stop"
        if rule.get("tool_call"):
            call = rule["tool_call"]
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": f"call_{uuid.uuid4().hex[:8]}", "type": "function",
                "function": {"name": call.get("name"), "arguments": json.dumps(call.get("arguments", {}))}}]}
            finish = "tool_calls"
        result = {"id": f"chatcmpl-{uuid.uuid4().hex[:10]}", "object": "chat.completion",
                  "model": body.get("model", "ct-double"), "created": int(time.time()),
                  "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                  "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
        if body.get("stream"):
            chunk = {"id": result["id"], "object": "chat.completion.chunk", "model": result["model"],
                     "choices": [{"index": 0, "delta": message, "finish_reason": finish}]}
            return 200, f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n", "text/event-stream"
        return 200, result
    if path.endswith("/messages") and "anthropic-version" in (CURRENT.headers or {}):  # Anthropic shape
        prompt = json.dumps(body.get("messages", []))
        rule = llm_reply(prompt)
        if rule.get("tool_call"):
            call = rule["tool_call"]
            content = [{"type": "tool_use", "id": f"toolu_{uuid.uuid4().hex[:10]}",
                        "name": call.get("name"), "input": call.get("arguments", {})}]
            stop = "tool_use"
        else:
            content = [{"type": "text", "text": rule.get("reply")}]
            stop = "end_turn"
        return 200, {"id": f"msg_{uuid.uuid4().hex[:12]}", "type": "message", "role": "assistant",
                     "model": body.get("model", "ct-double"), "content": content,
                     "stop_reason": stop, "usage": {"input_tokens": 1, "output_tokens": 1}}
    return None


class _Current(threading.local):
    headers = None
    path = None


CURRENT = _Current()


class Handler(BaseHTTPRequestHandler):
    server_version = "ct-double/1"

    def log_message(self, fmt, *args):  # quiet; everything is in /_uf/requests
        pass

    def _send(self, status, payload, content_type="application/json", headers=None, cors=True):
        data = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if cors:  # stub routes only; the /_uf/ control endpoints never send these
            self.send_header("Access-Control-Allow-Origin", self.headers.get("Origin") or "*")
            self.send_header("Access-Control-Allow-Headers", "*")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,PUT,PATCH,DELETE,OPTIONS")
        for key, value in (headers or {}).items():
            self.send_header(key, str(value))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _handle(self):
        url = urlparse(self.path)
        path, query = url.path, parse_qs(url.query)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        text = raw.decode("utf-8", errors="replace")
        body, form = {}, {}
        ctype = self.headers.get("Content-Type", "")
        if "json" in ctype or text.strip().startswith(("{", "[")):
            try:
                body = json.loads(text) if text else {}
            except ValueError:
                body = {}
        elif "form" in ctype:
            form = parse_qs(text)
        CURRENT.headers = {k.lower(): v for k, v in self.headers.items()}
        CURRENT.path = path

        if path.startswith("/_uf/"):
            return self._introspect(path, parse_qs(url.query, keep_blank_values=True))
        if self.command == "OPTIONS":
            return self._send(204, b"")

        headers = {k: ("<redacted>" if k.lower() in ("authorization", "x-api-key", "cookie") else v)
                   for k, v in self.headers.items()}
        entry = {"time": time.time(), "method": self.command, "path": path,
                 "query": {k: v[0] if len(v) == 1 else v for k, v in query.items()},
                 "headers": headers, "body": body if body else (form or text)}
        answer = None
        selected = None
        # Explicit routes override presets; each response sequence has its own counter.
        for index, route in enumerate(CONFIG.get("routes", [])):
            if route.get("method", "GET").upper() in (self.command, "ANY") and fnmatch.fnmatchcase(path, route.get("path", "")):
                with LOCK:
                    n = COUNTERS.get(index, 0)
                    COUNTERS[index] = n + 1
                sequence = route.get("responses") or [route]
                selected = sequence[min(n, len(sequence) - 1)]
                missing = [k for k in route.get("required", []) if not isinstance(body, dict) or k not in body]
                if missing:
                    answer = (400, {"error": "missing required fields", "fields": missing})
                else:
                    payload = selected.get("json") if "json" in selected else selected.get("body", "")
                    answer = (int(selected.get("status", 200)), payload,
                              "application/json" if "json" in selected else selected.get("content_type", "text/plain"),
                              selected.get("headers", {}))
                break
        if answer is None and "email" in PRESETS:
            answer = email_preset(self.command, path, body if isinstance(body, dict) else {}, form)
        if answer is None and "llm" in PRESETS:
            answer = llm_preset(self.command, path, body if isinstance(body, dict) else {})
        if answer is None and "webhook" in PRESETS and path.startswith("/hooks/") and self.command == "POST":
            answer = (200, {"ok": True})
        if answer is None:
            answer = (404, {"error": "no ct-double route", "method": self.command, "path": path})
        entry["status"] = answer[0]
        entry = redact(entry, tuple(k.lower() for k in CONFIG.get("redact_keys", [])), CONFIG.get("redact_patterns", []))
        with LOCK:
            REQUESTS.append(entry)
            if RECORD:
                with open(RECORD, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(entry) + "\n")
        if selected:
            time.sleep(min(max(float(selected.get("delay_ms", 0)), 0), 60000) / 1000)
            if selected.get("disconnect"):
                self.close_connection = True
                return
        self._send(*answer)

    def _introspect(self, path, query):
        def send(status, payload):
            return self._send(status, payload, cors=False)

        if self.headers.get("Origin"):  # a browser page, not test code
            return send(403, {"error": "/_uf/ endpoints do not answer requests that carry an Origin header"})
        if not loopback_host_header(self.headers.get("Host")):  # another name resolving here: DNS rebinding
            return send(403, {"error": "/_uf/ endpoints answer only a Host header naming this machine "
                                       "(localhost, 127.x.x.x or [::1])"})
        if self.command == "OPTIONS":
            return send(204, b"")
        if path == "/_uf/requests" and self.command == "DELETE":
            to = (query.get("to") or [None])[0]
            pattern = (query.get("path") or [None])[0]
            if (to is not None and not to.strip()) or (pattern is not None and not pattern.strip()):
                return send(400, {"error": "an empty to= or path= would clear everything; give a value, "
                                           "or send DELETE /_uf/requests with no query to clear everything"})
            with LOCK:
                if to is None and pattern is None:
                    REQUESTS.clear()
                    INBOX.clear()
                    COUNTERS.clear()
                else:
                    needle = bare_address(to or "")

                    def path_ok(value):
                        return pattern is None or fnmatch.fnmatchcase(value or "", pattern)
                    REQUESTS[:] = [r for r in REQUESTS if not (
                        path_ok(r["path"]) and (to is None or needle in addresses_in(r)))]
                    if to is not None:
                        INBOX[:] = [m for m in INBOX if not (
                            path_ok(m.get("path")) and any(needle == bare_address(t) for t in m["to"]))]
            return send(200, {"cleared": True, "scoped": not (to is None and pattern is None)})
        if path == "/_uf/requests":
            pattern = (query.get("path") or ["*"])[0]
            with LOCK:
                items = [r for r in REQUESTS if fnmatch.fnmatchcase(r["path"], pattern)]
            return send(200, items)
        if path == "/_uf/inbox":
            to = (query.get("to") or [None])[0]
            with LOCK:
                items = [m for m in INBOX if not to or any(bare_address(to) == bare_address(t) for t in m["to"])]
            return send(200, items)
        if path == "/_uf/health":
            return send(200, {"ok": True, "presets": sorted(PRESETS), "routes": len(CONFIG["routes"])})
        return send(404, {"error": "unknown /_uf endpoint"})

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = _handle


def loopback_host_header(value):
    """True when a Host header names this machine: localhost, a 127.0.0.0/8 address or [::1], with any port."""
    host = (value or "").strip().lower()
    if host.startswith("["):
        host = host[1:].partition("]")[0]
    else:
        host = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return bool(host) and (host.rstrip(".") == "localhost" or is_loopback(host))


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Server(ThreadingHTTPServer):
    def server_bind(self):
        # The standard server looks up this machine's full domain name here. On a machine whose name
        # does not resolve, that lookup takes seconds and delays startup; nothing here uses the name.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def main():
    global RECORD
    parser = argparse.ArgumentParser(description="Local stand-in for outside services that records everything.")
    parser.add_argument("--port", type=int, default=4010)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--preset", action="append", choices=["email", "llm", "webhook"], default=[])
    parser.add_argument("--config", help="YAML or JSON file with routes and llm replies")
    parser.add_argument("--record", help="also append every request to this JSONL file")
    parser.add_argument("--tls-cert")
    parser.add_argument("--tls-key")
    args = parser.parse_args()
    PRESETS.update(args.preset)
    RECORD = args.record
    if RECORD:  # recordings hold request bodies: owner-only, also when the file already exists
        os.close(os.open(RECORD, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
        os.chmod(RECORD, 0o600)
    if not is_loopback(args.host):
        print(f"warning: ct-double is listening on {args.host}, not loopback. Anyone who can reach this "
              "address can read captured emails and request bodies and clear them.", file=sys.stderr, flush=True)
    if args.config:
        with open(args.config, encoding="utf-8") as handle:
            text = handle.read()
        if args.config.endswith((".yaml", ".yml")):
            try:
                import yaml
            except ImportError:
                sys.exit("Reading a YAML config needs PyYAML (pip install pyyaml), or use JSON.")
            data = yaml.safe_load(text) or {}
        else:
            data = json.loads(text)
        CONFIG["routes"] = data.get("routes", [])
        CONFIG["llm"] = data.get("llm", {})
        CONFIG["redact_keys"] = data.get("redact_keys", [])
        CONFIG["redact_patterns"] = data.get("redact_patterns", [])
        for pattern in CONFIG["redact_patterns"]:
            re.compile(pattern)
        for route in CONFIG["routes"]:
            sequence = route.get("responses", [route])
            if not isinstance(sequence, list) or not sequence or any(not isinstance(r, dict) for r in sequence):
                parser.error("route responses must be a nonempty list of objects")
    server = Server((args.host, args.port), Handler)
    scheme = "http"
    if args.tls_cert and args.tls_key:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(args.tls_cert, args.tls_key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        scheme = "https"
    print(f"ct-double on {scheme}://{args.host}:{args.port} presets={sorted(PRESETS) or 'none'} "
          f"routes={len(CONFIG['routes'])}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
