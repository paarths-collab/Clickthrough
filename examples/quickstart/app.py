"""Synthetic loopback demo. --fixed enables corrections; never use as a real service."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
from urllib.parse import urlparse, parse_qs

fixed = '--fixed' in sys.argv
records = []


class Handler(BaseHTTPRequestHandler):
    def send(self, data, kind='application/json'):
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.end_headers()
        self.wfile.write(data.encode())

    def do_GET(self):
        path = urlparse(self.path)
        user = parse_qs(path.query).get('user', ['alice'])[0]
        if path.path == '/health': return self.send('{}')
        if path.path == '/items':
            return self.send(json.dumps([r for r in records if not fixed or r['user'] == user]))
        self.send('''<!doctype html><html><meta name="viewport" content="width=device-width"><title>Clickthrough demo</title>
<style>body{font:20px system-ui;margin:40px;max-width:700px}input,button{font:inherit;padding:12px}li{margin:14px 0}.overlay{display:none}@media(max-width:500px){.overlay{display:block;position:fixed;inset:0;background:#ddd9;z-index:5}}</style>
<h1>Team notes</h1><p>Synthetic demo · no real accounts or data</p><label>Note <input id="note"></label><button id="save">Save</button><ul id="items"></ul>'''
        + ('' if fixed else '<div class="overlay">Mobile toolbar blocks the page</div>') + '''<script>
const user = new URLSearchParams(location.search).get('user') || 'alice';
async function load(){const data=await (await fetch('/items?user='+user)).json();items.replaceChildren(...data.map(x=>{const li=document.createElement('li');li.textContent=x.text;return li}));}
save.onclick=async()=>{await fetch('/items?user='+user,{method:'POST',body:JSON.stringify({text:note.value})});''' + ('await load();' if fixed else "const li=document.createElement('li');li.textContent=note.value;items.append(li);") + '''};load();</script></html>''', 'text/html')

    def do_POST(self):
        user = parse_qs(urlparse(self.path).query).get('user', ['alice'])[0]
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        # Seeded cross-user record persists; the normal note is lost in broken mode.
        if fixed or body['text'] == 'Private Alice note': records.append({'text': body['text'], 'user': user})
        self.send('{}')


ThreadingHTTPServer(('127.0.0.1', 4318), Handler).serve_forever()
