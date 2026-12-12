"""Synthetic loopback demo for bad-day checks. --fixed enables corrections; never use as a real service.

Seeded defects in the default (broken) mode:
  1. A save whose response is lost, then retried, creates a duplicate record.
  2. The settings dialog has an unlabelled field and an unnamed close button.
  3. A slow save shows no progress message.
  4. A double-clicked Save creates two records.

/order is the same in both modes (a control): the server refuses a repeated order key with 409, the page sets two
cookies and says which ones it received, and a help page is shown in an iframe.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
import threading
from urllib.parse import urlparse, parse_qs

fixed = '--fixed' in sys.argv
records = []
orders, orders_lock = [], threading.Lock()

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
        duplicate = fixed and body.get('key') and any(r['user'] == user and r['key'] == body['key'] for r in records)
        if not duplicate: records.append({'text': body['text'], 'user': user, 'key': body.get('key')})
        self.send('{}')


ThreadingHTTPServer(('127.0.0.1', 4319), Handler).serve_forever()
