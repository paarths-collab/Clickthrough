"""Synthetic loopback demo for multi-user and time checks. --fixed enables corrections; never use as a real service.

Three synthetic users: alice and carol are on team "acme", bob is on team "globex". Signing in is a bare
/login?as=NAME link that sets a session cookie, or the form on /login with the fixed synthetic passphrase below:
an illustration, not a real authentication implementation.

Seeded defects in the default (broken) mode:
  1. Tenant isolation: anyone signed in can open and change another team's note by its URL.
  2. Lost update: two people saving the same note at once both "win"; the second silently overwrites the first.
  3. The page never warns that the session is about to expire; it only says so once it has.
  4. Signing out only removes the browser's cookie; the server keeps accepting the old session.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
import secrets
import sys
import threading
import time
from urllib.parse import urlparse, parse_qs

fixed = '--fixed' in sys.argv
TEAMS = {'alice': 'acme', 'carol': 'acme', 'bob': 'globex'}
SESSION_MS = 15 * 60 * 1000
# Not a secret: a fixed value so the demo can show a credential that is read from the environment by the check.
PASSPHRASE = 'synthetic-demo-passphrase'
lock = threading.Lock()
sessions = {}
notes = {n: {'team': 'acme', 'text': text, 'version': 1, 'revisions': [text]}
         for n, text in ((1, 'Acme salary review: confidential'), (2, 'Weekly agenda'), (3, 'Launch plan'))}

STYLE = '<style>body{font:20px system-ui;margin:40px;max-width:700px;color:#111;background:#fff}textarea,button{font:inherit;padding:10px}li{margin:10px 0}</style>'
# Session timer. The expiry is counted from page load in the page's own clock, so a test can move it with clock steps.
SESSION_SCRIPT = '''<script>
const expiresAt = Date.now() + %d, warn = %s, session = document.getElementById('session'), again = document.getElementById('signin');
setInterval(() => {
  const left = expiresAt - Date.now();
  if (left <= 0) { session.textContent = 'Your session has expired. Sign in again.'; again.hidden = false; }
  else if (warn && left <= 120000) session.textContent = 'Your session expires in 2 minutes or less. Save your work.';
}, 1000);
</script>''' % (SESSION_MS, 'true' if fixed else 'false')

NOTE_SCRIPT = '''<script>
const save = document.getElementById('save'), statusEl = document.getElementById('status');
save.onclick = async () => {
  statusEl.className = ''; statusEl.textContent = 'Saving…';
  const text = document.getElementById('text').value;
  const res = await fetch('/api/notes/%d', {method: 'PUT', headers: {'Content-Type': 'application/json'},
                                             body: JSON.stringify({text, version: %d})});
  if (res.status === 409) statusEl.textContent = 'Someone else saved first. Reload to see their version.';
  else if (res.ok) { statusEl.textContent = 'Saved'; document.getElementById('body').textContent = text; }
  else statusEl.textContent = 'Could not save';
  statusEl.className = 'done';
};
</script>'''


def page(title, body, user=None):
    banner = ''
    if user:
        banner = (f'<p id="session" role="status">Signed in as {user}</p><a id="signout" href="/logout">Sign out</a> '
                  '<a id="signin" href="/login" hidden>Sign in again</a>' + SESSION_SCRIPT)
    return (f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f'<title>{html.escape(title)}</title>{STYLE}<main>{body}</main>{banner}</html>')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status, data, kind='text/html', headers=()):
        self.send_response(status)
        self.send_header('Content-Type', kind + '; charset=utf-8')
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data.encode())

    def token(self):
        for part in self.headers.get('Cookie', '').split(';'):
            name, _, value = part.strip().partition('=')
            if name == 'sid':
                return value
        return None

    def user(self):
        session = sessions.get(self.token())
        if session and time.time() * 1000 - session['since'] < SESSION_MS:   # the server enforces real time
            return session['user']
        return None

    def login_page(self, error=''):
        links = ''.join(f'<li><a href="/login?as={n}">{n} ({t})</a></li>' for n, t in TEAMS.items())
        form = ('<form method="post" action="/login"><label for="name">Name</label> <input id="name" name="name"> '
                '<label for="passphrase">Passphrase</label> <input id="passphrase" name="passphrase" type="password"> '
                f'<button id="submit">Sign in</button></form><p id="error" role="alert">{error}</p>')
        return page('Sign in', f'<h1>Sign in</h1><p>Synthetic demo · no real accounts</p><ul>{links}</ul>{form}')

    def do_POST(self):
        if urlparse(self.path).path != '/login':
            return self.send(404, '{}', 'application/json')
        form = parse_qs(self.rfile.read(int(self.headers.get('Content-Length', 0))).decode())
        name = form.get('name', [''])[0]
        if name not in TEAMS or form.get('passphrase', [''])[0] != PASSPHRASE:
            return self.send(200, self.login_page('Wrong name or passphrase'))
        token = secrets.token_hex(16)
        sessions[token] = {'user': name, 'since': time.time() * 1000}
        self.send(303, '', headers=[('Location', '/'), ('Set-Cookie', f'sid={token}; Path=/; HttpOnly; SameSite=Lax')])

    def note_for(self, user, number):
        note = notes.get(number)
        if note is None or (fixed and note['team'] != TEAMS[user]):
            return None   # fixed: another team's note does not exist for you
        return note

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == '/health':
            return self.send(200, '{}', 'application/json')
        if url.path == '/login':
            name = parse_qs(url.query).get('as', [''])[0]
            if name in TEAMS:
                token = secrets.token_hex(16)
                sessions[token] = {'user': name, 'since': time.time() * 1000}
                return self.send(302, '', headers=[('Location', '/'), ('Set-Cookie', f'sid={token}; Path=/; HttpOnly; SameSite=Lax')])
            return self.send(200, self.login_page())
        if url.path == '/logout':
            if fixed:
                sessions.pop(self.token(), None)   # broken: the session stays valid for anyone who kept the cookie
            return self.send(302, '', headers=[('Location', '/login'), ('Set-Cookie', 'sid=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax')])
        user = self.user()
        if not user:
            return self.send(302, '', headers=[('Location', '/login')])
        if url.path == '/':
            mine = ''.join(f'<li><a href="/notes/{n}">{html.escape(x["text"])}</a></li>' for n, x in notes.items()
                           if x['team'] == TEAMS[user])
            return self.send(200, page('Notes', f'<h1>{TEAMS[user]} notes</h1><ul id="notes">{mine}</ul>', user))
        if url.path.startswith('/notes/') and url.path[7:].isdigit():
            number = int(url.path[7:])
            with lock:
                note = self.note_for(user, number)
                if note is None:
                    return self.send(404, page('Not found', '<h1>Not found</h1><p>There is no such note.</p>', user))
                revisions = ''.join(f'<li>{html.escape(r)}</li>' for r in note['revisions'])
                body = (f'<h1>Note {number}</h1><p id="body">{html.escape(note["text"])}</p>'
                        f'<label for="text">Edit note</label><br><textarea id="text">{html.escape(note["text"])}</textarea><br>'
                        f'<button id="save">Save</button><p id="status" role="status"></p>'
                        f'<h2>Revisions</h2><ul id="revisions">{revisions}</ul>' + NOTE_SCRIPT % (number, note['version']))
            return self.send(200, page(f'Note {number}', body, user))
        self.send(404, page('Not found', '<h1>Not found</h1>', user))

    def do_PUT(self):
        url = urlparse(self.path)
        user = self.user()
        if not user:
            return self.send(401, '{"error": "sign in"}', 'application/json')
        if not (url.path.startswith('/api/notes/') and url.path[11:].isdigit()):
            return self.send(404, '{}', 'application/json')
        body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
        with lock:
            note = self.note_for(user, int(url.path[11:]))
            if note is None:
                return self.send(404, '{"error": "not found"}', 'application/json')
            if fixed and body.get('version') != note['version']:
                return self.send(409, '{"error": "conflict"}', 'application/json')
            note.update(text=str(body.get('text', '')), version=note['version'] + 1)
            note['revisions'].append(note['text'])
        self.send(200, '{}', 'application/json')


ThreadingHTTPServer(('127.0.0.1', 4320), Handler).serve_forever()
