"""Synthetic loopback demo for screen sizes. --fixed enables corrections; never use as a real service.

Seeded defects in the default (broken) mode, both on narrow screens only:
  1. The toolbar has a fixed minimum width, so on a phone the page scrolls sideways.
  2. A media query hides the Save button below 600 pixels (it was meant to move into a menu that was never built).

/legacy is the same in both modes (a control): an old page with no width=device-width meta viewport. A phone lays
it out about 980 pixels wide and scales it down, so `fits` passes although the text is unreadable on a phone.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
from urllib.parse import urlparse

fixed = '--fixed' in sys.argv
notes = []

TOOLBAR_CSS = ('.toolbar{display:flex;flex-wrap:wrap;gap:8px}' if fixed else
               '.toolbar{display:flex;gap:8px;min-width:720px}@media(max-width:600px){#save{display:none}}')
PAGE = '''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Notes</title>
<style>body{font:18px system-ui;margin:16px;color:#111;background:#fff}input,button{font:inherit;padding:10px}
.toolbar button{white-space:nowrap}__TOOLBAR_CSS__</style>
<main><h1>Team notes</h1><p>Synthetic demo · no real accounts or data</p>
<div class="toolbar"><button>Bold</button><button>Italic</button><button>Link</button><button>List</button>
<button>Undo</button><button>Redo</button><button>Help</button></div>
<p><label for="note">Note</label> <input id="note"> <button id="save">Save</button></p>
<p id="status" role="status"></p></main>
<script>
document.getElementById('save').onclick = async () => {
  const note = document.getElementById('note').value;
  const res = await fetch('/notes', {method: 'POST', body: JSON.stringify({text: note})});
  if (res.ok) document.getElementById('status').textContent = 'Saved: ' + note;
};
</script></html>'''.replace('__TOOLBAR_CSS__', TOOLBAR_CSS)
LEGACY = ('<!doctype html><html lang="en"><meta charset="utf-8"><title>Old notes page</title>'
          '<style>body{font:14px serif;margin:8px}main{width:900px}</style>'
          '<main><h1>Team notes (old page)</h1><p>Laid out for a 900 pixel wide desktop window.</p></main></html>')


class Handler(BaseHTTPRequestHandler):
    def send(self, data, kind='application/json'):
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.end_headers()
        self.wfile.write(data.encode())

    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urlparse(self.path).path
        if path == '/health': return self.send('{}')
        if path == '/legacy': return self.send(LEGACY, 'text/html')
        self.send(PAGE, 'text/html')

    def do_POST(self):
        notes.append(json.loads(self.rfile.read(int(self.headers['Content-Length'])))['text'])
        self.send('{}')


ThreadingHTTPServer(('127.0.0.1', 4325), Handler).serve_forever()
