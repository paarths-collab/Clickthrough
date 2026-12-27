"""Synthetic loopback demo for multi-user and time checks. --fixed enables corrections; never use as a real service.

Five synthetic users: alice, carol, erin and dana are on team "acme", bob is on team "globex". dana is acme's admin
and can remove a member's access on /admin; everyone else is a member. Signing in is a bare
/login?as=NAME link that sets a session cookie, or the form on /login with the fixed synthetic passphrase below:
an illustration, not a real authentication implementation.

Seeded defects in the default (broken) mode:
  1. Tenant isolation: anyone signed in can open and change another team's note by its URL.
  2. Lost update: two people saving the same note at once both "win"; the second silently overwrites the first.
  3. The page never warns that the session is about to expire; it only says so once it has.
  4. Signing out only removes the browser's cookie; the server keeps accepting the old session.
  5. Removing a member's access does not affect a session that is already signed in: the server checks the role
     copied into the session at sign-in, not the member's current role.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
import os
import secrets
import sys
import threading
import time
from urllib.parse import urlparse, parse_qs

fixed = '--fixed' in sys.argv
TEAMS = {'alice': 'acme', 'carol': 'acme', 'bob': 'globex', 'erin': 'acme', 'dana': 'acme'}
ROLES = {name: 'member' for name in TEAMS} | {'dana': 'admin'}   # None once an admin removes the member's access
SESSION_MS = 15 * 60 * 1000
# Not a secret: a fixed value so the demo can show a credential that is read from the environment by the check.
PASSPHRASE = 'synthetic-demo-passphrase'
lock = threading.Lock()
sessions = {}
notes = {n: {'team': 'acme', 'text': text, 'version': 1, 'revisions': [text]}
         for n, text in ((1, 'Acme salary review: confidential'), (2, 'Weekly agenda'), (3, 'Launch plan'),
                                (4, 'Q3 budget: draft'))}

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

    def session(self):
        session = sessions.get(self.token())
        if session and time.time() * 1000 - session['since'] < SESSION_MS:   # the server enforces real time
            return session
        return None

    def user(self):
        session = self.session()
        return session['user'] if session else None

    def role(self):
        """fixed: the member's current role. broken: the role copied into the session at sign-in."""
        session = self.session()
        return ROLES.get(session['user']) if fixed else session['role']

    def sign_in(self, name):
        token = secrets.token_hex(16)
        sessions[token] = {'user': name, 'since': time.time() * 1000, 'role': ROLES.get(name)}
        return ('Set-Cookie', f'sid={token}; Path=/; HttpOnly; SameSite=Lax')

    def login_page(self, error=''):
        links = ''.join(f'<li><a href="/login?as={n}">{n} ({t})</a></li>' for n, t in TEAMS.items())
        form = ('<form method="post" action="/login"><label for="name">Name</label> <input id="name" name="name"> '
                '<label for="passphrase">Passphrase</label> <input id="passphrase" name="passphrase" type="password"> '
                f'<button id="submit">Sign in</button></form><p id="error" role="alert">{error}</p>')
        return page('Sign in', f'<h1>Sign in</h1><p>Synthetic demo · no real accounts</p><ul>{links}</ul>{form}')

    def do_POST(self):
        # Read the body before any refusal: closing with it unread can reset the connection and lose the reply.
        data = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        path = urlparse(self.path).path
        if path not in ('/login', '/admin/revoke'):
            return self.send(404, '{}', 'application/json')
        form = parse_qs(data.decode())
        name = form.get('name', [''])[0]
        if path == '/admin/revoke':
            admin = self.user()
            if not admin:
                return self.send(302, '', headers=[('Location', '/login')])
            if self.role() != 'admin' or TEAMS.get(name) != TEAMS[admin] or name == admin:
                return self.send(403, page('Not allowed', '<h1>Not allowed</h1>', admin))
            with lock:
                ROLES[name] = None
            return self.send(303, '', headers=[('Location', f'/admin?removed={name}')])
        if name not in TEAMS or form.get('passphrase', [''])[0] != PASSPHRASE:
            return self.send(200, self.login_page('Wrong name or passphrase'))
        self.send(303, '', headers=[('Location', '/'), self.sign_in(name)])

    def admin_page(self, user, removed):
        rows = ''.join(f'<li>{n} ({ROLES[n] or "no access"}) <form method="post" action="/admin/revoke" style="display:inline">'
                       f'<input type="hidden" name="name" value="{n}"><button id="revoke-{n}">Remove access</button></form></li>'
                       for n, t in TEAMS.items() if t == TEAMS[user] and n != user)
        status = f"Removed {html.escape(removed)}'s access" if removed in TEAMS else ''
        return page('Members', f'<h1>{TEAMS[user]} members</h1><ul id="members">{rows}</ul>'
                               f'<p id="status" role="status">{status}</p>', user)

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
                return self.send(302, '', headers=[('Location', '/'), self.sign_in(name)])
            return self.send(200, self.login_page())
        if url.path == '/logout':
            if fixed:
                sessions.pop(self.token(), None)   # broken: the session stays valid for anyone who kept the cookie
            return self.send(302, '', headers=[('Location', '/login'), ('Set-Cookie', 'sid=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax')])
        user = self.user()
        if not user:
            return self.send(302, '', headers=[('Location', '/login')])
        if not self.role():
            return self.send(403, page('Access removed', '<h1>Access removed</h1><p>Your access to this team was removed.</p>', user))
        if url.path == '/admin':
            if self.role() != 'admin':
                return self.send(403, page('Not allowed', '<h1>Not allowed</h1>', user))
            return self.send(200, self.admin_page(user, parse_qs(url.query).get('removed', [''])[0]))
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
        data = self.rfile.read(int(self.headers.get('Content-Length', 0)))   # before any refusal, as in do_POST
        url = urlparse(self.path)
        user = self.user()
        if not user:
            return self.send(401, '{"error": "sign in"}', 'application/json')
        if not self.role():
            return self.send(403, '{"error": "access removed"}', 'application/json')
        if not (url.path.startswith('/api/notes/') and url.path[11:].isdigit()):
            return self.send(404, '{}', 'application/json')
        body = json.loads(data or b'{}')
        with lock:
            note = self.note_for(user, int(url.path[11:]))
            if note is None:
                return self.send(404, '{"error": "not found"}', 'application/json')
            if fixed and body.get('version') != note['version']:
                return self.send(409, '{"error": "conflict"}', 'application/json')
            note.update(text=str(body.get('text', '')), version=note['version'] + 1)
            note['revisions'].append(note['text'])
        self.send(200, '{}', 'application/json')


# CT_DEMO_PORT lets tests/test_multi_user_demo.py run the app on a free port; the journeys use 4320.
ThreadingHTTPServer(('127.0.0.1', int(os.environ.get('CT_DEMO_PORT', '4320'))), Handler).serve_forever()
