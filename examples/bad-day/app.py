"""Synthetic loopback demo for bad-day checks. --fixed enables corrections; never use as a real service.

Seeded defects in the default (broken) mode:
  1. A save whose response is lost, then retried, creates a duplicate record.
  2. The settings dialog has an unlabelled field and an unnamed close button.
  3. A slow save shows no progress message.
  4. A double-clicked Save creates two records.
  5. A double-clicked Send invite sends two invite emails and two CRM webhooks.
  6. When the CRM webhook answers 429 once, the whole invite is retried: two invites are stored and two emails sent.
  7. After a failed invite request the page offers no Retry.
  8. The invite request has no client timeout, so a server that never answers leaves the page waiting.
  9. Invites are kept in memory only, so an app restart loses an invite whose email was already sent.

Outbound calls go to a ct-double (scripts/ct-double.py) that this app starts on 127.0.0.1:4321 with
examples/bad-day/double.json, recording every request to $CT_DATA_DIR/double-requests.jsonl. /_demo/outbound and
/_demo/restart are demo harness routes, not product: the first reads the double's /_uf/ endpoints from the server
(no Origin header, so the double answers), the second restarts this process on the same listening socket.

/order is the same in both modes (a control): the server refuses a repeated order key with 409, the page sets two
cookies and says which ones it received, and a help page is shown in an iframe.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse, parse_qs, quote

fixed = '--fixed' in sys.argv
records = []
orders, orders_lock = [], threading.Lock()
ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get('CT_DATA_DIR') or tempfile.mkdtemp(prefix='bad-day-'))
DOUBLE = 'http://127.0.0.1:4321'
LISTEN_FD = 'BAD_DAY_LISTEN_FD'
invites, invites_lock = [], threading.Lock()
INVITES_FILE = DATA / 'invites.json'

ORDER_PAGE = '''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Order</title>
<style>body{font:20px system-ui;margin:40px;max-width:700px;color:#111;background:#fff}button{font:inherit;padding:10px}
iframe{border:1px solid #111;width:100%;height:120px}</style>
<main><h1>Place an order</h1><p id="cookies">__COOKIES__</p>
<button id="place">Place order</button><p id="order-status" role="status"></p><ul id="orders"></ul>
<iframe src="/order/help" title="Ordering help"></iframe></main>
<script>
const user = new URLSearchParams(location.search).get('user') || 'alice';
const key = Date.now() + '-' + Math.random(), statusEl = document.getElementById('order-status');
async function load() {
  const data = await (await fetch('/orders?user=' + user)).json();
  document.getElementById('orders').replaceChildren(...data.map(x => {
    const li = document.createElement('li'); li.textContent = 'Order ' + x.key.slice(0, 6); return li; }));
}
document.getElementById('place').onclick = async () => {
  const res = await fetch('/orders?user=' + user, {method: 'POST', body: JSON.stringify({key})});
  if (res.ok) { statusEl.textContent = 'Order placed'; await load(); }
};
load();
</script></html>'''
HELP_PAGE = ('<!doctype html><html lang="en"><meta charset="utf-8"><title>Ordering help</title>'
             '<p>Each order is placed once, however often the button is pressed.</p></html>')

PAGE = '''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Notes</title>
<style>body{font:20px system-ui;margin:40px;max-width:700px;color:#111;background:#fff}input,button{font:inherit;padding:10px}li{margin:12px 0}
dialog{border:2px solid #111;padding:20px}</style>
<main><h1>Team notes</h1><p>Synthetic demo · no real accounts or data</p>
<label for="note">Note</label> <input id="note"> <button id="save">Save</button> <button id="retry" hidden>Retry</button>
<button id="open-settings">Settings</button>
<p id="status" role="status"></p><ul id="items"></ul></main>
<dialog id="settings" aria-labelledby="settings-title"><h2 id="settings-title">Settings</h2>
__NAME_FIELD__ __CLOSE_BUTTON__</dialog>
<script>
const user = new URLSearchParams(location.search).get('user') || 'alice';
const statusEl = document.getElementById('status'), retry = document.getElementById('retry'), items = document.getElementById('items');
let pending = null, leaving = false;
// A reload or link cancels a refresh still in flight; that is no failure of the app.
addEventListener('beforeunload', () => { leaving = true; });
async function load() {
  const data = await (await fetch('/items?user=' + user)).json();
  items.replaceChildren(...data.map(x => { const li = document.createElement('li'); li.textContent = x.text; return li; }));
}
async function send() {
  retry.hidden = true;
  __PROGRESS__
  try {
    const res = await fetch('/items?user=' + user, {method: 'POST', body: JSON.stringify(pending)});
    if (!res.ok) throw new Error('HTTP ' + res.status);
    pending = null;
    statusEl.textContent = 'Saved';
  } catch (error) {
    console.error('Save failed: ' + error.message);
    statusEl.textContent = 'Could not confirm the save. Press Retry.';
    retry.hidden = false;
    return;
  }
  try {
    await load();
  } catch (error) {
    if (!leaving) console.error('Refresh failed: ' + error.message);
  }
}
document.getElementById('save').onclick = () => {
  __GUARD__
  pending = {text: document.getElementById('note').value, key: __KEY__};
  send();
};
retry.onclick = send;
document.getElementById('open-settings').onclick = () => document.getElementById('settings').showModal();
document.getElementById('close-settings').onclick = () => document.getElementById('settings').close();
load();
</script></html>'''

INVITE_PAGE = '''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Invite</title>
<style>body{font:20px system-ui;margin:40px;max-width:700px;color:#111;background:#fff}input,button{font:inherit;padding:10px}</style>
<main><h1>Invite a teammate</h1><p>Synthetic demo · no real accounts or data</p>
<label for="email">Email</label> <input id="email" type="email"> <button id="send-invite">Send invite</button>
<button id="retry-invite" hidden>Retry</button>
<p id="invite-status" role="status"></p><ul id="invites"></ul></main>
<script>
const user = new URLSearchParams(location.search).get('user') || 'alice';
const statusEl = document.getElementById('invite-status'), retry = document.getElementById('retry-invite');
let pending = null;
async function load() {
  const data = await (await fetch('/invites?user=' + user)).json();
  document.getElementById('invites').replaceChildren(...data.map(x => {
    const li = document.createElement('li'); li.textContent = 'Invited ' + x.email; return li; }));
}
async function send() {
  retry.hidden = true;
  statusEl.textContent = 'Sending…';
  const control = new AbortController();
  __INVITE_TIMER__
  try {
    const res = await fetch('/invites?user=' + user, {method: 'POST', body: JSON.stringify(pending), signal: control.signal});
    if (!res.ok) throw new Error('HTTP ' + res.status);
    pending = null;
    statusEl.textContent = 'Invite sent';
    await load();
  } catch (error) {
    const late = error.name === 'AbortError';
    console.error('Invite failed: ' + (late ? 'no answer in time' : error.message));
    statusEl.textContent = late ? 'The server took too long to answer. Press Retry.' : 'Could not send the invite. Press Retry.';
    __INVITE_RETRY__
  } finally {
    clearTimeout(timer);
  }
}
document.getElementById('send-invite').onclick = () => {
  __INVITE_GUARD__
  pending = {email: document.getElementById('email').value, key: __KEY__};
  send();
};
retry.onclick = send;
load();
</script></html>'''
OUTBOUND_PAGE = ('<!doctype html><html lang="en"><meta charset="utf-8"><title>Outbound calls</title><main><h1>Outbound calls '
                 '(demo harness)</h1><p>Emails to __TO__: <span id="emails">__EMAILS__</span></p><p>Successful CRM calls: '
                 '<span id="crm-ok">__OK__</span> of <span id="crm-all">__ALL__</span></p></main></html>')
RESTART_PAGE = ('<!doctype html><html lang="en"><meta charset="utf-8"><title>Restart</title><main><h1>Restart</h1>'
                '<p id="restart">The app is restarting</p></main></html>')

# Broken: the field has no label and the icon-only close button has no accessible name.
NAME_FIELD = {False: '<input id="settings-name">',
              True: '<label for="settings-name">Display name</label> <input id="settings-name">'}
ICON = '<svg width="16" height="16" aria-hidden="true"><path d="M2 2l12 12M14 2L2 14" stroke="#111" stroke-width="2"/></svg>'
CLOSE_BUTTON = {False: '<button id="close-settings">' + ICON + '</button>',
                True: '<button id="close-settings" aria-label="Close settings">' + ICON + '</button>'}
PROGRESS = {False: '', True: "statusEl.textContent = 'Saving…';"}
# Fixed: a second click on Save while one is still being sent is ignored.
GUARD = {False: '', True: 'if (pending) return;'}
# Fixed: every save attempt carries a key, so a retry is recognised by the server.
KEY = {False: 'null', True: 'Date.now() + "-" + Math.random()'}
# Fixed: the invite request gives up after 1.5 s, says so and offers Retry (broken: it waits as long as the server does).
INVITE_TIMER = {False: 'const timer = null;', True: 'const timer = setTimeout(() => control.abort(), 1500);'}
# Fixed: a failed invite can be retried (broken: the message says Press Retry, but no Retry button appears).
INVITE_RETRY = {False: '', True: 'retry.hidden = false;'}
INVITE_GUARD = {False: '', True: 'if (pending) return;'}


def call(method, url, payload=None, timeout=5):
    """(status, headers, parsed JSON body) from the double; HTTP errors are answers, not exceptions."""
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.headers, json.loads(response.read() or b'null')
    except urllib.error.HTTPError as error:
        return error.code, error.headers, None


def send_invite_email(user, email):
    status = call('POST', DOUBLE + '/emails', {'from': 'team@example.test', 'to': [email], 'subject': 'You are invited',
                                               'text': f'Join the team notes of {user}: http://127.0.0.1:4319/?user={user}'})[0]
    if status >= 300:
        raise RuntimeError(f'email provider answered {status}')


def notify_crm(user, email):
    """One webhook call; (ok, seconds the provider asked us to wait)."""
    status, headers, _ = call('POST', f'{DOUBLE}/hooks/crm/{quote(user)}', {'event': 'invited', 'email': email})
    return status < 300, min(float((headers or {}).get('Retry-After') or 0.2), 2)


def save_invites():
    if fixed:
        temporary = INVITES_FILE.with_suffix('.tmp')
        temporary.write_text(json.dumps(invites))
        os.replace(temporary, INVITES_FILE)


def create_invite(user, body):
    if fixed:
        with invites_lock:
            if body.get('key') and any(i['user'] == user and i['key'] == body['key'] for i in invites):
                return 200          # the same invite again (a retry): already stored and sent
            invites.append({'user': user, 'email': body['email'], 'key': body.get('key')})
            save_invites()
        send_invite_email(user, body['email'])
        for _ in range(3):          # only the failed webhook is retried, after the wait the provider asked for
            ok, wait = notify_crm(user, body['email'])
            if ok:
                return 200
            time.sleep(wait)
        return 502
    for _ in range(3):              # broken: the whole operation is retried, so the invite is stored and sent again
        with invites_lock:
            invites.append({'user': user, 'email': body['email'], 'key': body.get('key')})
        send_invite_email(user, body['email'])
        ok, wait = notify_crm(user, body['email'])
        if ok:
            return 200
        time.sleep(wait)
    return 502


def outbound(query):
    """Demo harness, not product: what the double received, read from its /_uf/ endpoints (no Origin header)."""
    to, user = query.get('to', [''])[0], query.get('user', [''])[0]
    emails = call('GET', DOUBLE + '/_uf/inbox?to=' + quote(to))[2]
    crm = call('GET', DOUBLE + '/_uf/requests?path=' + quote(f'/hooks/crm/{user}'))[2]
    ok = sum(1 for r in crm if 200 <= r.get('status', 0) < 300)
    return OUTBOUND_PAGE.replace('__TO__', html.escape(to)).replace('__EMAILS__', str(len(emails))) \
        .replace('__OK__', str(ok)).replace('__ALL__', str(len(crm)))


class Handler(BaseHTTPRequestHandler):
    def send(self, data, kind='application/json', status=200, cookies=()):
        self.send_response(status)
        self.send_header('Content-Type', kind + '; charset=utf-8')
        for cookie in cookies:
            self.send_header('Set-Cookie', cookie + '; Path=/; SameSite=Lax')
        self.end_headers()
        self.wfile.write(data.encode())

    def do_GET(self):
        path = urlparse(self.path)
        user = parse_qs(path.query).get('user', ['alice'])[0]
        if path.path == '/health': return self.send('{}')
        if path.path == '/items': return self.send(json.dumps([r for r in records if r['user'] == user]))
        if path.path == '/orders': return self.send(json.dumps([o for o in orders if o['user'] == user]))
        if path.path == '/order/help': return self.send(HELP_PAGE, 'text/html')
        if path.path == '/invites':
            with invites_lock:
                return self.send(json.dumps([i for i in invites if i['user'] == user]))
        if path.path == '/invite':
            page = INVITE_PAGE.replace('__INVITE_TIMER__', INVITE_TIMER[fixed]).replace('__INVITE_RETRY__', INVITE_RETRY[fixed])
            return self.send(page.replace('__INVITE_GUARD__', INVITE_GUARD[fixed]).replace('__KEY__', KEY[fixed]), 'text/html')
        if path.path == '/_demo/outbound': return self.send(outbound(parse_qs(path.query)), 'text/html')
        if path.path == '/_demo/restart': return self.restart()
        if path.path == '/order':
            # First visit: set both cookies. Once theme is there, a missing cart is left missing.
            received = dict(c.strip().split('=', 1) for c in (self.headers.get('Cookie') or '').split(';') if '=' in c)
            setting = [] if 'theme' in received else ['cart=1-item', 'theme=dark']
            held = dict(received, **dict(c.split('=', 1) for c in setting))
            summary = f"Cart: {'1 item' if held.get('cart') else 'empty'} · Theme: {held.get('theme', 'none')}"
            return self.send(ORDER_PAGE.replace('__COOKIES__', summary), 'text/html', cookies=setting)
        page = PAGE.replace('__NAME_FIELD__', NAME_FIELD[fixed]).replace('__CLOSE_BUTTON__', CLOSE_BUTTON[fixed])
        self.send(page.replace('__PROGRESS__', PROGRESS[fixed]).replace('__KEY__', KEY[fixed]).replace('__GUARD__', GUARD[fixed]), 'text/html')

    def do_POST(self):
        user = parse_qs(urlparse(self.path).query).get('user', ['alice'])[0]
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if urlparse(self.path).path == '/orders':
            with orders_lock:
                repeated = any(o['user'] == user and o['key'] == body['key'] for o in orders)
                if not repeated: orders.append({'user': user, 'key': body['key']})
            return self.send('{"error": "this order was already placed"}' if repeated else '{}', status=409 if repeated else 200)
        if urlparse(self.path).path == '/invites':
            status = create_invite(user, body)
            return self.send('{}' if status == 200 else '{"error": "the invite could not be completed"}', status=status)
        duplicate = fixed and body.get('key') and any(r['user'] == user and r['key'] == body['key'] for r in records)
        if not duplicate: records.append({'text': body['text'], 'user': user, 'key': body.get('key')})
        self.send('{}')

    def restart(self):
        """Demo harness: answer, then replace this process with a fresh one on the same listening socket, so requests
        made while it starts wait in the socket's queue instead of being refused. Memory is lost; files are kept."""
        data = RESTART_PAGE.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()
        self.connection.shutdown(socket.SHUT_WR)
        listener = self.server.socket.fileno()
        os.set_inheritable(listener, True)
        os.execve(sys.executable, [sys.executable, *sys.argv], dict(os.environ, **{LISTEN_FD: str(listener)}))


def double_up():
    try:
        return call('GET', DOUBLE + '/_uf/health', timeout=1)[0] == 200
    except OSError:
        return False


def start_double():
    """The ct-double for this app's outbound calls, in this process group so the runner stops it with the app. After a
    restart it is already running and keeps what it recorded."""
    if double_up():
        return
    subprocess.Popen([sys.executable, str(ROOT / 'scripts/ct-double.py'), '--port', '4321', '--preset', 'email',
                      '--preset', 'webhook', '--config', str(ROOT / 'examples/bad-day/double.json'),
                      '--record', str(DATA / 'double-requests.jsonl')], cwd=ROOT, stdout=subprocess.DEVNULL)
    deadline = time.monotonic() + 15
    while not double_up():
        if time.monotonic() > deadline:
            sys.exit('ct-double did not start on 127.0.0.1:4321')
        time.sleep(.1)


DATA.mkdir(parents=True, exist_ok=True)
if fixed and INVITES_FILE.exists():
    invites.extend(json.loads(INVITES_FILE.read_text()))
start_double()
if os.environ.get(LISTEN_FD):
    server = ThreadingHTTPServer(('127.0.0.1', 4319), Handler, bind_and_activate=False)
    server.socket.close()
    server.socket = socket.socket(fileno=int(os.environ.pop(LISTEN_FD)))
else:
    server = ThreadingHTTPServer(('127.0.0.1', 4319), Handler)
server.serve_forever()
