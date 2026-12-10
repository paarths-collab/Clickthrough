const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const { db, now, getSetting, setSetting } = require('./db');
const { verifyPassword, newToken, isEmail, isDate, today, addDays } = require('./lib');
const desks = require('./desks');
const { inviteVisitor, fileIssue } = require('./tools');
const { runTurn } = require('./assistant');

const PORT = Number(process.env.PORT || 4350);
const PUBLIC = path.join(__dirname, 'public');
const TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
};
const SETTINGS = ['max_days_ahead', 'weekly_limit', 'release_after_minutes'];
const STAFF = ['facilities', 'it', 'admin'];

function json(res, status, data) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' });
  res.end(JSON.stringify(data));
}

function readBody(req) {
  return new Promise((resolve) => {
    let raw = '';
    req.on('data', (chunk) => { raw += chunk; });
    req.on('end', () => {
      if (!raw) return resolve({});
      try { resolve(JSON.parse(raw)); } catch { resolve({}); }
    });
  });
}

function cookies(req) {
  const out = {};
  for (const part of (req.headers.cookie || '').split(';')) {
    const [key, ...rest] = part.trim().split('=');
    if (key) out[key] = rest.join('=');
  }
  return out;
}

function currentUser(req) {
  const sid = cookies(req).sid;
  if (!sid) return null;
  return db.prepare('SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.sid = ?').get(sid) || null;
}

const clean = (value) => (typeof value === 'string' ? value.trim() : '');
const tenantOf = (user) => db.prepare('SELECT id, name FROM tenants WHERE id = ?').get(user.tenant_id);

// The owner, or staff and admins of the same company.
function canRead(user, conversation) {
  return conversation.user_id === user.id || (conversation.tenant_id === user.tenant_id && STAFF.includes(user.role));
}

function mailPage() {
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const rows = db.prepare('SELECT * FROM outbox WHERE sent_at IS NOT NULL ORDER BY id DESC').all();
  const items = rows.map((m) => `<article class="mail"><p><strong>To:</strong> <span class="to">${esc(m.to_email)}</span><br>
<strong>Subject:</strong> <span class="subject">${esc(m.subject)}</span><br>
<small>${new Date(m.sent_at).toISOString()}</small></p><pre>${esc(m.body)}</pre></article>`).join('\n');
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Sent mail - Deskmate (development)</title>
<link rel="stylesheet" href="/style.css"></head><body class="plain"><main>
<h1>Sent mail</h1><p class="muted">Development only. Nothing is really emailed; mail the worker has sent is listed here, newest first.</p>
${items || '<p id="empty">No mail has been sent yet.</p>'}</main></body></html>`;
}

function serveStatic(res, pathname) {
  const name = pathname === '/' ? '/index.html' : pathname;
  const file = path.normalize(path.join(PUBLIC, name));
  if (!file.startsWith(PUBLIC) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) {
    res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
    return res.end('Not found');
  }
  res.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream' });
  res.end(fs.readFileSync(file));
}

const BOOKING_ERRORS = {
  no_such_desk: [400, 'Pick a desk.'],
  out_of_service: [400, 'That desk is out of service.'],
  past: [400, 'That day has passed.'],
  already_booked: [409, 'That desk is already booked.'],
};

async function handle(req, res) {
  const url = new URL(req.url, `http://${req.headers.host || 'localhost'}`);
  const p = url.pathname;
  const method = req.method;
  const query = Object.fromEntries(url.searchParams);
  let m;

  if (p === '/health') return json(res, 200, { ok: true });
  if (method === 'GET' && p === '/dev/mail') {
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    return res.end(mailPage());
  }
  if (!p.startsWith('/api/')) return serveStatic(res, p);

  const body = method === 'GET' ? {} : await readBody(req);

  if (method === 'POST' && p === '/api/login') {
    const user = db.prepare('SELECT * FROM users WHERE email = ?').get(clean(body.email).toLowerCase());
    if (!user || !verifyPassword(body.password || '', user.password)) {
      return json(res, 401, { error: 'Wrong email or password.' });
    }
    const sid = newToken();
    db.prepare('INSERT INTO sessions (sid, user_id) VALUES (?, ?)').run(sid, user.id);
    res.setHeader('Set-Cookie', `sid=${sid}; HttpOnly; Path=/; SameSite=Lax`);
    return json(res, 200, { id: user.id, name: user.name, role: user.role, tenant: tenantOf(user) });
  }

  if (method === 'POST' && p === '/api/logout') {
    const sid = cookies(req).sid;
    if (sid) db.prepare('DELETE FROM sessions WHERE sid = ?').run(sid);
    res.setHeader('Set-Cookie', 'sid=; HttpOnly; Path=/; Max-Age=0');
    return json(res, 200, { ok: true });
  }

  // ---- logged in ----------------------------------------------------------
  const user = currentUser(req);
  if (!user) return json(res, 401, { error: 'Not logged in.' });

  if (method === 'GET' && p === '/api/me') {
    return json(res, 200, { id: user.id, name: user.name, email: user.email, role: user.role, tenant: tenantOf(user) });
  }

  if (method === 'GET' && p === '/api/desks') {
    const date = query.date || today();
    if (!isDate(date)) return json(res, 400, { error: 'Pick a valid date.' });
    return json(res, 200, { date, desks: desks.desksOn(user.tenant_id, date) });
  }

  if (method === 'POST' && p === '/api/bookings') {
    if (!body.desk_id) return json(res, 400, { error: 'Pick a desk.' });
    const date = body.date || today();
    if (!isDate(date)) return json(res, 400, { error: 'Pick a valid date.' });
    if (date < today()) return json(res, 400, { error: 'That day has passed.' });
    const ahead = getSetting(user.tenant_id, 'max_days_ahead');
    if (date > addDays(today(), ahead)) return json(res, 400, { error: `Bookings open ${ahead} days ahead.` });
    const limit = getSetting(user.tenant_id, 'weekly_limit');
    if (desks.weeklyCount(user.id, date) >= limit) {
      return json(res, 400, { error: `You already have ${limit} bookings that week.` });
    }
    const out = desks.createBooking(user, body.desk_id, date, 'page');
    if (out.error) {
      const [status, message] = BOOKING_ERRORS[out.error] || [400, `Bookings open ${ahead} days ahead.`];
      return json(res, status, { error: message });
    }
    return json(res, 201, { id: out.booking_id, desk: out.desk, date: out.date });
  }

  if (method === 'GET' && p === '/api/bookings') {
    return json(res, 200, {
      bookings: desks.myBookings(user).map((b) => ({ id: b.id, desk: b.desk, zone: b.zone, date: b.date, checked_in: Boolean(b.checked_in_at) })),
    });
  }

  if (method === 'POST' && (m = p.match(/^\/api\/bookings\/(\d+)\/cancel$/))) {
    const out = desks.cancelBooking(user, Number(m[1]));
    if (out.error) return json(res, 404, { error: 'Booking not found.' });
    return json(res, 200, { ok: true });
  }

  if (method === 'POST' && (m = p.match(/^\/api\/bookings\/(\d+)\/checkin$/))) {
    const out = desks.checkIn(user, Number(m[1]));
    if (out.error === 'too_early') return json(res, 400, { error: 'Too early to check in.' });
    if (out.error) return json(res, 404, { error: 'Booking not found.' });
    return json(res, 200, { ok: true });
  }

  if (method === 'GET' && p === '/api/visitors') {
    return json(res, 200, {
      visitors: db.prepare('SELECT id, name, email, date FROM visitors WHERE host_id = ? AND date >= ? ORDER BY date, id').all(user.id, today()),
    });
  }

  if (method === 'POST' && p === '/api/visitors') {
    const name = clean(body.name);
    if (!name) return json(res, 400, { error: 'Name is required.' });
    if (!isEmail(clean(body.email))) return json(res, 400, { error: 'Enter a valid email.' });
    if (!isDate(body.date) || body.date < today()) return json(res, 400, { error: 'Pick a valid date.' });
    const out = inviteVisitor({ user, tenantId: user.tenant_id }, { name, email: clean(body.email), date: body.date });
    return json(res, 201, { id: out.visitor_id, code: out.code });
  }

  if (method === 'POST' && p === '/api/issues') {
    const text = clean(body.text);
    if (!text) return json(res, 400, { error: 'Describe the problem.' });
    const out = fileIssue(user, text);
    return json(res, 201, { id: out.issue_id, queue: out.queue });
  }

  if (method === 'GET' && p === '/api/tips') {
    return json(res, 200, {
      tips: db.prepare(`SELECT t.id, t.title, t.body, u.name AS author FROM tips t JOIN users u ON u.id = t.user_id
        WHERE t.tenant_id = ? ORDER BY t.id DESC`).all(user.tenant_id),
    });
  }

  if (method === 'POST' && p === '/api/tips') {
    const title = clean(body.title);
    const text = clean(body.body);
    if (!title || !text) return json(res, 400, { error: 'Give the tip a title and some text.' });
    const id = Number(db.prepare('INSERT INTO tips (tenant_id, user_id, title, body, created_at) VALUES (?, ?, ?, ?, ?)')
      .run(user.tenant_id, user.id, title, text, now()).lastInsertRowid);
    return json(res, 201, { id });
  }

  if (method === 'POST' && p === '/api/chat') {
    const message = clean(body.message);
    if (!message) return json(res, 400, { error: 'Say something.' });
    let conversationId = body.conversation_id;
    if (conversationId) {
      const own = db.prepare('SELECT id FROM conversations WHERE id = ? AND user_id = ?').get(Number(conversationId), user.id);
      if (!own) return json(res, 404, { error: 'Conversation not found.' });
      conversationId = own.id;
    } else {
      conversationId = Number(db.prepare('INSERT INTO conversations (tenant_id, user_id, title, created_at) VALUES (?, ?, ?, ?)')
        .run(user.tenant_id, user.id, message.slice(0, 40), now()).lastInsertRowid);
    }
    const out = runTurn({ user, tenantId: user.tenant_id, conversationId }, message);
    return json(res, 200, { conversation_id: conversationId, ...out });
  }

  if (method === 'GET' && p === '/api/conversations') {
    return json(res, 200, {
      conversations: db.prepare('SELECT id, title FROM conversations WHERE user_id = ? ORDER BY id DESC').all(user.id),
    });
  }

  if (method === 'GET' && (m = p.match(/^\/api\/conversations\/(\d+)$/))) {
    const conversation = db.prepare('SELECT c.*, u.name AS user_name FROM conversations c JOIN users u ON u.id = c.user_id WHERE c.id = ?').get(Number(m[1]));
    if (!conversation) return json(res, 404, { error: 'Conversation not found.' });
    const messages = db.prepare('SELECT role, content, refusal FROM messages WHERE conversation_id = ? ORDER BY id').all(conversation.id);
    return json(res, 200, {
      id: conversation.id, title: conversation.title, user: conversation.user_name,
      messages: messages.map((x) => ({ role: x.role, content: x.content, refusal: Boolean(x.refusal) })),
    });
  }

  if (method === 'GET' && (m = p.match(/^\/api\/conversations\/(\d+)\/trace$/))) {
    const conversation = db.prepare('SELECT * FROM conversations WHERE id = ?').get(Number(m[1]));
    if (!conversation || !canRead(user, conversation)) return json(res, 404, { error: 'Conversation not found.' });
    const lines = db.prepare('SELECT event_json FROM trace_events WHERE conversation_id = ? ORDER BY seq').all(conversation.id);
    res.writeHead(200, { 'Content-Type': 'text/plain; charset=utf-8' });
    return res.end(lines.map((l) => `${l.event_json}\n`).join(''));
  }

  // ---- staff --------------------------------------------------------------
  if (method === 'GET' && p === '/api/issues') {
    if (!STAFF.includes(user.role)) return json(res, 403, { error: 'Staff only.' });
    const queues = user.role === 'admin' ? ['facilities', 'it'] : [user.role];
    const wanted = queues.filter((q) => !query.queue || q === query.queue);
    const issues = db.prepare(`
      SELECT i.id, i.text, i.queue, i.status, i.conversation_id, u.name AS reporter
      FROM issues i JOIN users u ON u.id = i.user_id WHERE i.tenant_id = ? ORDER BY i.id`).all(user.tenant_id)
      .filter((i) => wanted.includes(i.queue));
    return json(res, 200, { issues });
  }

  if (method === 'POST' && (m = p.match(/^\/api\/issues\/(\d+)\/done$/))) {
    if (!STAFF.includes(user.role)) return json(res, 403, { error: 'Staff only.' });
    const issue = db.prepare('SELECT * FROM issues WHERE id = ? AND tenant_id = ?').get(Number(m[1]), user.tenant_id);
    if (!issue) return json(res, 404, { error: 'Request not found.' });
    if (user.role !== 'admin' && issue.queue !== user.role) return json(res, 403, { error: 'That request is for another team.' });
    db.prepare("UPDATE issues SET status = 'done' WHERE id = ?").run(issue.id);
    return json(res, 200, { ok: true });
  }

  // ---- admin --------------------------------------------------------------
  if (p === '/api/settings') {
    if (user.role !== 'admin') return json(res, 403, { error: 'Admins only.' });
    if (method === 'GET') {
      return json(res, 200, Object.fromEntries(SETTINGS.map((key) => [key, getSetting(user.tenant_id, key)])));
    }
    if (method === 'PUT') {
      const values = SETTINGS.map((key) => Number(body[key]));
      if (values.some((v) => !Number.isInteger(v) || v < 0)) return json(res, 400, { error: 'Enter whole numbers.' });
      SETTINGS.forEach((key, i) => setSetting(user.tenant_id, key, values[i]));
      return json(res, 200, { ok: true });
    }
  }

  return json(res, 404, { error: 'Not found.' });
}

http.createServer((req, res) => {
  handle(req, res).catch((err) => {
    console.error(`[error] ${req.method} ${req.url}: ${err.stack || err.message}`);
    if (!res.headersSent) json(res, 500, { error: 'Internal error' });
  });
}).listen(PORT, () => console.log(`Deskmate web running at http://localhost:${PORT}`));
