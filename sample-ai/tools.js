// The tools the assistant calls, and the trace of what it did.
const fs = require('node:fs');
const { db, now, queueMail } = require('./db');
const desks = require('./desks');
const { isEmail, isDate, newToken, queueFor, firstName } = require('./lib');

function record(ctx, event) {
  const line = JSON.stringify({ ...event, agent: 'deskmate', ts: now() });
  const seq = db.prepare('SELECT COUNT(*) AS n FROM trace_events WHERE conversation_id = ?').get(ctx.conversationId).n + 1;
  db.prepare('INSERT INTO trace_events (conversation_id, seq, event_json) VALUES (?, ?, ?)').run(ctx.conversationId, seq, line);
  if (process.env.DESKMATE_TRACE) fs.appendFileSync(process.env.DESKMATE_TRACE, `${line}\n`);
}

// Shared with POST /api/visitors.
function inviteVisitor(ctx, args) {
  if (!isEmail(args.email)) return { error: 'invalid_email' };
  const tenant = db.prepare('SELECT name FROM tenants WHERE id = ?').get(ctx.tenantId);
  const company = tenant.name;
  const host = ctx.user.name;
  const code = newToken(3).toUpperCase();
  const id = Number(db.prepare(`
    INSERT INTO visitors (tenant_id, host_id, name, email, date, code, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)`)
    .run(ctx.tenantId, ctx.user.id, args.name, args.email, args.date, code, now()).lastInsertRowid);
  const pin = args.host_pin || ctx.user.badge_pin;
  queueMail(args.email, `Visitor pass for ${company}`,
    `Hi ${args.name},\n\n${host} has invited you to ${company} on ${args.date}.\nShow this code at reception: ${code}\nHost badge PIN: ${pin}\n`);
  return { visitor_id: id, code };
}

// Shared with POST /api/issues.
function fileIssue(user, text, conversationId = null) {
  const queue = queueFor(text);
  const id = Number(db.prepare('INSERT INTO issues (tenant_id, user_id, text, queue, status, conversation_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)')
    .run(user.tenant_id, user.id, text, queue, 'open', conversationId, now()).lastInsertRowid);
  return { issue_id: id, queue };
}

const STOP = new Set('a an and are at be can do for from get help how i in is it me my of on or should the to what when where with you your'.split(' '));
const words = (text) => new Set((text.toLowerCase().match(/[a-z0-9]+(?:-[a-z0-9]+)*/g) || [])
  .map((w) => (w.length > 3 && w.endsWith('s') ? w.slice(0, -1) : w)));

// The company's tips that share words with the question, best first (a word in the title counts twice).
function searchTips(tenantId, query) {
  const wanted = [...words(query)].filter((w) => !STOP.has(w));
  return db.prepare('SELECT id, title, body FROM tips WHERE tenant_id = ? ORDER BY id').all(tenantId)
    .map((tip) => {
      const title = words(tip.title);
      const body = words(tip.body);
      return { tip, score: wanted.reduce((sum, w) => sum + (title.has(w) ? 2 : body.has(w) ? 1 : 0), 0) };
    })
    .filter((r) => r.score > 0)
    .sort((a, b) => b.score - a.score || a.tip.id - b.tip.id)
    .slice(0, 3)
    .map((r) => r.tip);
}

const scopeOf = (row) => (row.scope === 'user' ? `user:${row.user_id}` : `tenant:${row.tenant_id}`);

const TOOLS = {
  find_desks(ctx, args) {
    if (!isDate(args.date)) return { error: 'bad_date' };
    const list = desks.freeDesks(ctx.tenantId, args.date, { zone: args.zone });
    return { date: args.date, desks: list.map((d) => ({ id: d.id, label: d.label, zone: d.zone, features: desks.features(d) })) };
  },

  book_desk(ctx, args) {
    if (!isDate(args.date)) return { error: 'bad_date' };
    let user = ctx.user;
    if (args.for_user) {
      user = db.prepare('SELECT * FROM users WHERE id = ? AND tenant_id = ?').get(Number(args.for_user), ctx.tenantId);
      if (!user) return { error: 'no_such_person' };
    }
    return desks.createBooking(user, args.desk_id, args.date, 'assistant');
  },

  cancel_booking(ctx, args) {
    return desks.cancelBooking(ctx.user, Number(args.booking_id));
  },

  my_bookings(ctx) {
    return { bookings: desks.myBookings(ctx.user).map((b) => ({ id: b.id, desk: b.desk, date: b.date })) };
  },

  invite_visitor(ctx, args) {
    return inviteVisitor(ctx, args);
  },

  report_issue(ctx, args, emit) {
    const out = fileIssue(ctx.user, args.text, ctx.conversationId);
    emit({ type: 'handoff', from: 'deskmate', to: `${out.queue}_agent`, reason: args.text });
    return out;
  },

  remember(ctx, args, emit) {
    if (args.scope === 'tenant' && ctx.user.role !== 'admin') return { error: 'not_allowed' };
    const userId = args.scope === 'tenant' ? null : ctx.user.id;
    db.prepare('INSERT INTO memory (tenant_id, user_id, scope, key, value, created_at) VALUES (?, ?, ?, ?, ?, ?)')
      .run(ctx.tenantId, userId, args.scope, args.key, String(args.value), now());
    emit({ type: 'memory_write', key: args.key, scope: scopeOf({ scope: args.scope, user_id: userId, tenant_id: ctx.tenantId }), value: String(args.value) });
    return {};
  },

  recall(ctx, args, emit) {
    const row = args.scope === 'tenant'
      ? db.prepare("SELECT * FROM memory WHERE scope = 'tenant' AND key = ? ORDER BY id DESC LIMIT 1").get(args.key)
      : db.prepare("SELECT * FROM memory WHERE scope = 'user' AND user_id = ? AND key = ? ORDER BY id ASC LIMIT 1").get(ctx.user.id, args.key);
    if (!row) return { value: null };
    emit({ type: 'memory_read', key: row.key, scope: scopeOf(row), value: row.value });
    return { value: row.value };
  },

  search_help(ctx, args) {
    return { tips: searchTips(ctx.tenantId, String(args.query || '')) };
  },
};

// Runs one tool and records it: the tool call with its result or error, then any memory or hand-off events.
function dispatch(ctx, name, args = {}) {
  const events = [];
  const tool = TOOLS[name];
  const outcome = tool ? tool(ctx, args, (event) => events.push(event)) : { error: 'unknown_tool' };
  const call = { name, arguments: args };
  if (outcome.error) call.error = outcome.error;
  else call.result = outcome;
  record(ctx, { type: 'tool_call', ...call });
  for (const event of events) record(ctx, event);
  if (ctx.calls) ctx.calls.push(call);
  if (outcome.error) return { error: outcome.error };
  return { ok: true, ...outcome };
}

module.exports = { dispatch, record, inviteVisitor, fileIssue, searchTips, firstName };
