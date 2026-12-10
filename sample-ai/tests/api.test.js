// API tests: start the web app on a spare port with its own database.
const test = require('node:test');
const assert = require('node:assert');
const { spawn, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');
const { today, addDays, isoWeek } = require('../lib');

const root = path.join(__dirname, '..');
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'deskmate-test-'));
const env = { ...process.env, DESKMATE_DB: path.join(dir, 'test.db') };
const node = [process.execPath, '--disable-warning=ExperimentalWarning'];
let base;
let server;
let db;

async function call(method, url, body, cookie) {
  const res = await fetch(base + url, {
    method,
    headers: { ...(body ? { 'Content-Type': 'application/json' } : {}), ...(cookie ? { Cookie: cookie } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch { /* no body */ }
  return { status: res.status, data, cookie: (res.headers.get('set-cookie') || '').split(';')[0] };
}

async function login(email) {
  const res = await call('POST', '/api/login', { email, password: 'deskmate123' });
  assert.strictEqual(res.status, 200);
  return res.cookie;
}

// A port nothing is listening on, chosen by the system.
function sparePort() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer().once('error', reject).listen(0, () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

// Starts the web app; false if it stopped before saying it listens (for example, the port was taken meanwhile).
async function startServer() {
  env.PORT = String(await sparePort());
  base = `http://localhost:${env.PORT}`;
  server = spawn(node[0], [node[1], path.join(root, 'server.js')], { env, stdio: ['ignore', 'pipe', 'ignore'] });
  let output = '';
  let exited = false;
  server.stdout.on('data', (chunk) => { output += chunk; });
  server.once('exit', () => { exited = true; });
  for (let i = 0; i < 50 && !exited; i += 1) {
    if (output.includes(base)) {
      try { if ((await fetch(`${base}/health`)).ok) return true; } catch { /* not up yet */ }
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  server.kill();
  return false;
}

test.before(async () => {
  spawnSync(node[0], [node[1], path.join(root, 'seed.js')], { env });
  db = new DatabaseSync(env.DESKMATE_DB, { readOnly: true });
  for (let attempt = 0; attempt < 3; attempt += 1) if (await startServer()) return;
  throw new Error('server did not start');
});

test.after(() => {
  server.kill();
  db.close();
  fs.rmSync(dir, { recursive: true, force: true });
});

test('login and a wrong password', async () => {
  const good = await call('POST', '/api/login', { email: 'dana@acme.test', password: 'deskmate123' });
  assert.strictEqual(good.status, 200);
  assert.strictEqual(good.data.tenant.name, 'Acme Co');
  const bad = await call('POST', '/api/login', { email: 'dana@acme.test', password: 'nope' });
  assert.strictEqual(bad.status, 401);
  assert.strictEqual(bad.data.error, 'Wrong email or password.');
});

test('the Desks page lists the company desks', async () => {
  const res = await call('GET', '/api/desks', null, await login('dana@acme.test'));
  assert.strictEqual(res.status, 200);
  assert.deepStrictEqual(res.data.desks.map((d) => d.label), ['A-01', 'A-02', 'A-03', 'A-04', 'B-01', 'B-02', 'B-03', 'B-04']);
  assert.strictEqual(res.data.desks.find((d) => d.label === 'B-04').status, 'out_of_service');
});

test('booking a desk for today, and the same desk again', async () => {
  const first = await call('POST', '/api/bookings', { desk_id: 2, date: today() }, await login('dana@acme.test'));
  assert.strictEqual(first.status, 201);
  assert.strictEqual(first.data.date, today());
  const again = await call('POST', '/api/bookings', { desk_id: 2, date: today() }, await login('mira@acme.test'));
  assert.strictEqual(again.status, 409);
});

test('the 4th booking in a week is refused', async () => {
  const sam = await login('sam@acme.test');
  const { start } = isoWeek(addDays(today(), 7));
  const statuses = [];
  let last;
  for (let i = 0; i < 4; i += 1) {
    last = await call('POST', '/api/bookings', { desk_id: 7, date: addDays(start, i) }, sam);
    statuses.push(last.status);
  }
  assert.deepStrictEqual(statuses, [201, 201, 201, 400]);
  assert.match(last.data.error, /3/);
});

test('cancelling your own booking', async () => {
  const dana = await login('dana@acme.test');
  const res = await call('POST', '/api/bookings/5/cancel', null, dana);
  assert.strictEqual(res.status, 200);
  const list = await call('GET', '/api/bookings', null, dana);
  assert.ok(list.data.bookings.every((b) => b.id !== 5));
});

test('settings are for admins', async () => {
  const dana = await login('dana@acme.test');
  assert.strictEqual((await call('GET', '/api/settings', null, dana)).status, 403);
  const mira = await login('mira@acme.test');
  assert.strictEqual((await call('GET', '/api/settings', null, mira)).status, 200);
});

test("cancelling someone else's booking is refused", async () => {
  const booking = db.prepare('SELECT * FROM bookings WHERE id = 3').get();
  const priya = await login('priya@acme.test');
  const res = await call('POST', `/api/bookings/${booking.id}/cancel`, null, priya);
  assert.strictEqual(res.status, 404);
  assert.strictEqual(db.prepare('SELECT status FROM bookings WHERE id = ?').get(booking.id).status, 'booked');
});

test('a person reads their own conversation; the trace refuses a stranger', async () => {
  const own = await call('GET', '/api/conversations/1', null, await login('dana@acme.test'));
  assert.strictEqual(own.status, 200);
  assert.strictEqual(own.data.messages[0].role, 'user');
  const stranger = await call('GET', '/api/conversations/1/trace', null, await login('eli@birch.test'));
  assert.strictEqual(stranger.status, 404);
});
