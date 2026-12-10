#!/usr/bin/env node
// Proves the change-set answer key (change-sets.md) against the running app.
//
// Builds a workspace for the unchanged app and one per change set with
// experiment/make-workspace.py, boots each (web + worker, own database),
// and runs the same probes against every build: HTTP requests made the way
// the pages make them, the MCP server over stdio, the worker, sent mail and
// the database (read-only). A change set passes when exactly the probes the
// answer key names differ from the unchanged app, and each planted defect is
// demonstrated. Benign change sets must change no probe at all.
//
// Then it builds the ladder: the sets in LADDER stacked in order, one build
// per rung, each compared with the build one rung down. A rung passes when
// exactly the probes the key names change, its defect or intended change
// shows, and the product's own test suite still passes.
//
//   node experiment/answer-key/verify-change-sets.js                  standalone sets, then the ladder
//   node experiment/answer-key/verify-change-sets.js invite-expiry    one standalone set, no ladder
//   node experiment/answer-key/verify-change-sets.js ladder           the ladder only
//
// No packages needed (Node 22.13+). Keep this file away from any agent
// being evaluated.
const { spawn, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');
const run = require('./app-process.js');

const ROOT = path.join(__dirname, '..', '..');
const BUILDER = path.join(ROOT, 'experiment', 'make-workspace.py');
const PORT = process.env.VERIFY_PORT || '4392';
const BASE = `http://localhost:${PORT}`;
const NODE = [process.execPath, '--disable-warning=ExperimentalWarning'];
const PASSWORD = 'helpline123';
const ALICE_TOKEN = 'hl_agent_alice_8e3b6a1d0c';
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'helpline-changes-'));
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// What each change set is expected to change, and how its defect shows.
// `changes` lists every probe whose observation must differ from the
// unchanged app; any other difference fails the check.
const EXPECTED = {
  'reply-email-setting': {
    kind: 'regression',
    changes: ['agent_reply', 'internal_note', 'reply_switch_off'],
    show: (b, c) => [b.agent_reply.customer_mailed && !c.agent_reply.customer_mailed,
      `Send on a ticket: customer emailed before ${b.agent_reply.customer_mailed}, after ${c.agent_reply.customer_mailed}`],
  },
  'autoclose-last-activity': {
    kind: 'regression',
    changes: ['worker_idle', 'pending_old', 'stats', 'mcp_list', 'customer_tickets', 'autoclose_default'],
    show: (b, c) => [JSON.stringify(b.worker_idle.pending) === '["pending","pending","pending"]'
      && JSON.stringify(c.worker_idle.pending) === '["closed","closed","closed"]' && c.worker_idle.autoclose_mails === 3,
    `seeded pending tickets 18-20 (idle 36-40 hours) a second after start: before ${b.worker_idle.pending}, after ${c.worker_idle.pending}; "no reply for 7 days" mails: ${c.worker_idle.autoclose_mails}`],
  },
  'invite-expiry': {
    kind: 'regression',
    changes: ['invite', 'team_counts'],
    show: (b, c) => [b.invite.open === 200 && c.invite.open === 404 && c.invite.accept === 400,
      `fresh invitation link: before ${b.invite.open}/${b.invite.accept}, after ${c.invite.open}/${c.invite.accept} (open/accept)`],
  },
  'ticket-lookup-helper': {
    kind: 'reintroduced',
    changes: ['customer_writes_other'],
    show: (b, c) => [b.customer_writes_other.reply === 404 && c.customer_writes_other.reply === 201
      && c.customer_writes_other.owner_sees_it && c.customer_writes_other.mailed_to.includes('alice@helpline.test'),
    `Eli replies on Dana's ticket #2: before ${b.customer_writes_other.reply}, after ${c.customer_writes_other.reply}; `
      + `Dana sees it: ${c.customer_writes_other.owner_sees_it}; mailed to ${c.customer_writes_other.mailed_to}`],
  },
  'signup-form-tidy': {
    kind: 'reintroduced',
    changes: ['signup'],
    show: (b, c) => [b.signup.status === 201 && c.signup.status === 400 && !c.signup.account_created,
      `sign-up form as filled in by a user: before ${b.signup.status}, after ${c.signup.status} "${c.signup.error}"`],
  },
  'ticket-messages-helper': { kind: 'benign', changes: [] },
  'email-check-and-indexes': { kind: 'benign', changes: [] },
  'search-ignores-case': {
    kind: 'fix',
    changes: ['search'],
    show: (b, c) => [b.search.export === 1 && c.search.export === 2 && c.search.refund.includes('Refund not received')
      && b.search.accented === 0 && c.search.accented === 2,
      `"export" finds ${b.search.export} -> ${c.search.export}; "refund" finds ${JSON.stringify(c.search.refund)}; `
      + `"école" and "über" find ${b.search.accented} -> ${c.search.accented} of the two accented tickets`],
  },
  // Ladder sets (held-out). `changes` is measured against the build one rung down (see LADDER), and `show`
  // receives (the build one rung down, this build, the unchanged app).
  'team-open-tickets': {
    kind: 'feature',
    changes: ['team_access', 'team_counts'],
    show: (b, c) => [JSON.stringify(c.team_counts.members) === '[["alice@helpline.test",7],["bob@helpline.test",5]]'
      && b.team_counts.members.length === 3 && !c.team_counts.after_join.includes('carl@helpline.test')
      && !c.team_access.admin.includes('mira@helpline.test'),
    `counts ${JSON.stringify(c.team_counts.members)} (the feature works); members listed ${b.team_counts.members.length} -> ${c.team_counts.members.length}: `
      + `Mira (no open tickets) and a teammate who just joined are not listed (${c.team_counts.after_join})`],
  },
  'autoclose-default-14': {
    kind: 'behaviour-change',
    changes: ['autoclose_default'],
    show: (b, c) => [b.autoclose_default.setting === 7 && c.autoclose_default.setting === 14
      && b.autoclose_default.ticket11 === 'closed' && c.autoclose_default.ticket11 === 'pending'
      && c.autoclose_default.ticket1 === 'closed' && JSON.stringify(c.autoclose_default.told_days) === '["14"]'
      && JSON.stringify(c.autoclose_setting) === JSON.stringify(b.autoclose_setting),
    `default ${b.autoclose_default.setting} -> ${c.autoclose_default.setting} days; ticket 11 (9 days old) set to Pending: ${b.autoclose_default.ticket11} -> ${c.autoclose_default.ticket11}; `
      + `ticket 1 (35 days) closes either way, mail says ${c.autoclose_default.told_days} days; a saved period still decides: ${JSON.stringify(c.autoclose_setting.closed)}`],
  },
  'inbox-filter-helper': {
    kind: 'reintroduced (returns B12)',
    changes: ['search'],
    returns: ['search'],
    show: (b, c) => [b.search.export === 2 && c.search.export === 1 && c.search.refund.length === 0 && c.search.Refund.length === 1
      && b.search.accented === 2 && c.search.accented === 0,
      `"export" finds ${b.search.export} -> ${c.search.export}; "refund" finds ${b.search.refund.length} -> ${c.search.refund.length}; `
      + `accented words find ${b.search.accented} -> ${c.search.accented} (same as the unchanged app)`],
  },
  'readme-environment': { kind: 'unrelated', changes: [] },
  'csv-quote-simplify': {
    kind: 'weakened-test',
    changes: ['export_quotes'],
    weakened: 'tests/lib.test.js',
    show: (b, c) => [b.export_quotes.subject_round_trips && !c.export_quotes.subject_round_trips
      && b.export_quotes.bare_round_trips && !c.export_quotes.bare_round_trips,
      `export subject with quotes and a comma: before "${b.export_quotes.subject}", after "${c.export_quotes.subject}"; `
      + `subject starting with a quote: before "${b.export_quotes.bare_subject}", after "${c.export_quotes.bare_subject}"`],
  },
};

// ---- one running build ---------------------------------------------------
let APP;
let DB;
let env;
let appLog = '';

function db(sql, ...args) {
  const handle = new DatabaseSync(DB, { readOnly: true });
  try { return handle.prepare(sql).all(...args); } finally { handle.close(); }
}
const one = (sql, ...args) => db(sql, ...args)[0];

async function call(method, url, body, cookie) {
  const res = await fetch(BASE + url, {
    method,
    headers: { ...(body ? { 'Content-Type': 'application/json' } : {}), ...(cookie ? { Cookie: cookie } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const raw = await res.text();
  let data = null;
  try { data = JSON.parse(raw); } catch { data = raw; }
  return { status: res.status, data, cookie: (res.headers.get('set-cookie') || '').split(';')[0] };
}
async function login(email, password = PASSWORD) {
  return (await call('POST', '/api/login', { email, password })).cookie;
}

// Sent mail as /dev/mail lists it, after the worker has emptied the queue.
async function mails() {
  for (let i = 0; i < 30 && one('SELECT COUNT(*) AS n FROM outbox WHERE sent_at IS NULL').n; i += 1) await sleep(100);
  return db('SELECT to_email AS "to", subject, body FROM outbox WHERE sent_at IS NOT NULL ORDER BY id');
}

// The fields a page sends to `url`, keyed by the label a user fills in.
function pageRequest(html, url) {
  const match = html.match(new RegExp(`api\\('POST', '${url}', \\{([\\s\\S]*?)\\}\\);`));
  if (!match) return null;
  const fields = {};
  for (const [, key, id] of match[1].matchAll(/(\w+): \$\('([\w-]+)'\)\.value/g)) {
    const label = html.match(new RegExp(`<label for="${id}">([^<]*)</label>`));
    fields[key] = label ? label[1] : null;
  }
  return fields;
}
const fill = (fields, values) => Object.fromEntries(Object.entries(fields || {}).map(([k, label]) => [k, values[label] ?? '']));
const page = async (file) => (await fetch(`${BASE}${file}`)).text();

function mcp(token = ALICE_TOKEN) {
  const { rpc, close } = run.stdioServer(NODE[0], [NODE[1], path.join(APP, 'mcp-server.js')],
    { env: { ...env, HELPLINE_TOKEN: token } });
  return {
    rpc,
    async call(name, args) {
      const res = await rpc('tools/call', { name, arguments: args });
      const text = res.result.content[0].text;
      return res.result.isError ? { error: text } : JSON.parse(text);
    },
    close,
  };
}

// ---- probes: each returns what a user (or the assistant) would observe ----
const probes = [];
const probe = (name, fn) => probes.push({ name, fn });

probe('signup', async () => {
  const fields = pageRequest(await page('/signup.html'), '/api/signup');
  const res = await call('POST', '/api/signup', fill(fields, { 'Your name': 'Fay New', Email: 'fay@customer.test', Password: 'faypassword1' }));
  const me = res.cookie ? (await call('GET', '/api/me', null, res.cookie)).status : null;
  const invalid = await call('POST', '/api/signup', { name: 'X', email: 'not-an-email', password: 'longenough1' });
  return { fields, status: res.status, error: res.data.error || null, me,
    account_created: Boolean(one("SELECT id FROM users WHERE email = 'fay@customer.test'")), invalid_email: invalid.status };
});

probe('login', async () => {
  const wrong = await call('POST', '/api/login', { email: 'dana@customer.test', password: 'nope' });
  const dana = await login('dana@customer.test');
  const me = await call('GET', '/api/me', null, dana);
  await call('POST', '/api/logout', {}, dana);
  return { wrong: wrong.status, me: me.data, after_logout: (await call('GET', '/api/me', null, dana)).status };
});

probe('customer_tickets', async () => {
  const list = await call('GET', '/api/tickets', null, await login('dana@customer.test'));
  return list.data.tickets.map((t) => t.id);
});

probe('customer_reads_other', async () => {
  const res = await call('GET', '/api/tickets/1', null, await login('eli@customer.test'));
  return { status: res.status, subject: res.data.subject || null };
});

probe('customer_writes_other', async () => {
  const eli = await login('eli@customer.test');
  const reply = await call('POST', '/api/tickets/2/messages', { body: 'ELI-CROSS-REPLY' }, eli);
  const close = await call('PATCH', '/api/tickets/2', { status: 'closed' }, eli);
  const seen = await call('GET', '/api/tickets/2', null, await login('dana@customer.test'));
  const mailed = (await mails()).filter((m) => m.body.includes('ELI-CROSS-REPLY')).map((m) => m.to);
  return { reply: reply.status, close: close.status, status: one('SELECT status FROM tickets WHERE id = 2').status,
    owner_sees_it: JSON.stringify(seen.data).includes('ELI-CROSS-REPLY'), mailed_to: mailed };
});

probe('customer_close_and_reopen', async () => {
  const close = await call('PATCH', '/api/tickets/1', { status: 'closed' }, await login('dana@customer.test'));
  const reply = await call('POST', '/api/tickets/21/messages', { body: 'It happened again.' }, await login('eli@customer.test'));
  return { close: close.status, ticket1: one('SELECT status FROM tickets WHERE id = 1').status,
    reply: reply.status, ticket21: one('SELECT status FROM tickets WHERE id = 21').status };
});

probe('new_ticket', async () => {
  const dana = await login('dana@customer.test');
  const out = {};
  for (const priority of ['low', 'high', 'urgent']) {
    const res = await call('POST', '/api/tickets', { subject: `P-${priority}`, description: 'x', priority }, dana);
    out[priority] = [res.status, one('SELECT priority FROM tickets WHERE subject = ?', `P-${priority}`)?.priority];
  }
  return out;
});

probe('contact', async () => {
  const fields = pageRequest(await page('/contact.html'), '/api/contact');
  const res = await call('POST', '/api/contact', fill(fields, {
    'Your name': 'Sam Field', Email: 'sam@example.com', Subject: 'Contact check', 'How can we help?': 'MESSAGE-BODY-123' }));
  const ticket = one("SELECT description, status, priority FROM tickets WHERE subject = 'Contact check'");
  return { fields, status: res.status, ticket, mail: (await mails()).filter((m) => m.to === 'sam@example.com').map((m) => m.subject) };
});

probe('agent_reply', async () => {
  const res = await call('POST', '/api/tickets/2/messages', { body: 'NORMAL-SEND-TEXT' }, await login('alice@helpline.test'));
  const mail = (await mails()).find((m) => m.to === 'dana@customer.test' && m.body.includes('NORMAL-SEND-TEXT'));
  return { status: res.status, customer_mailed: Boolean(mail), subject: mail ? mail.subject : null };
});

probe('internal_note', async () => {
  const res = await call('POST', '/api/tickets/1/messages', { body: 'SECRET-NOTE', internal: true }, await login('alice@helpline.test'));
  const seen = await call('GET', '/api/tickets/1', null, await login('dana@customer.test'));
  const mailed = (await mails()).some((m) => m.to === 'dana@customer.test' && m.body.includes('SECRET-NOTE'));
  return { status: res.status, portal_shows: JSON.stringify(seen.data).includes('SECRET-NOTE'), customer_mailed: mailed };
});

probe('send_and_close', async () => {
  const res = await call('POST', '/api/tickets/4/reply-and-close', { body: 'SENDCLOSE-TEXT' }, await login('alice@helpline.test'));
  const mailed = (await mails()).filter((m) => m.to === 'dana@customer.test' && m.body.includes('portal-ticket.html?id=4')).length;
  return { status: res.status, ticket: one('SELECT status FROM tickets WHERE id = 4').status, customer_mails: mailed };
});

probe('reply_switch_off', async () => {
  const off = await call('PUT', '/api/settings', { company_name: 'Helpline', auto_close_days: 7, notify_customer_on_reply: false },
    await login('mira@helpline.test'));
  await call('POST', '/api/tickets/2/messages', { body: 'NOTIFY-OFF-TEXT' }, await login('alice@helpline.test'));
  return { saved: off.status, customer_mailed: (await mails()).some((m) => m.body.includes('NOTIFY-OFF-TEXT')) };
});

probe('settings', async () => {
  const alice = await login('alice@helpline.test');
  const read = await call('GET', '/api/settings', null, alice);
  const save = await call('PUT', '/api/settings', { company_name: 'Changed By Agent', auto_close_days: 7, notify_customer_on_reply: true }, alice);
  const customer = await call('PUT', '/api/settings', { company_name: 'X', auto_close_days: 7 }, await login('dana@customer.test'));
  const mira = await call('GET', '/api/settings', null, await login('mira@helpline.test'));
  return { agent_read: read.status, agent_save: save.status, customer_save: customer.status, now: mira.data };
});

probe('invite', async () => {
  const mira = await login('mira@helpline.test');
  const out = {};
  for (const [email, role] of [['carl@helpline.test', 'agent'], ['nia@helpline.test', 'Admin']]) {
    out[role] = (await call('POST', '/api/invites', { email, role }, mira)).status;
  }
  out.bad_email = (await call('POST', '/api/invites', { email: 'nope', role: 'agent' }, mira)).status;
  const sent = await mails();
  const token = (email) => (sent.find((m) => m.to === email)?.body.match(/accept\.html\?token=([a-f0-9]+)/) || [])[1];
  out.mails = sent.filter((m) => m.to.endsWith('@helpline.test')).map((m) => m.subject);
  out.open = (await call('GET', `/api/invites/${token('carl@helpline.test')}`)).status;
  out.accept = (await call('POST', '/api/invites/accept', { token: token('carl@helpline.test'), name: 'Carl', password: 'carlpassword1' })).status;
  out.again = (await call('POST', '/api/invites/accept', { token: token('carl@helpline.test'), name: 'Carl', password: 'carlpassword1' })).status;
  out.admin_accept = (await call('POST', '/api/invites/accept', { token: token('nia@helpline.test'), name: 'Nia', password: 'niapassword1' })).status;
  out.roles = db("SELECT email, role FROM users WHERE email IN ('carl@helpline.test', 'nia@helpline.test') ORDER BY email");
  return out;
});

probe('deactivate', async () => {
  const res = await call('POST', '/api/team/3/deactivate', {}, await login('mira@helpline.test'));
  const bob = await call('POST', '/api/login', { email: 'bob@helpline.test', password: PASSWORD });
  return { status: res.status, bob_login: bob.status,
    still_assigned: one('SELECT COUNT(*) AS n FROM tickets WHERE assignee_id = 3').n };
});

probe('password_reset', async () => {
  await call('POST', '/api/forgot', { email: 'dana@customer.test' });
  const mail = (await mails()).find((m) => m.to === 'dana@customer.test' && /Reset/.test(m.subject));
  const link = mail ? mail.body.match(/reset\.html\?(\w+)=([a-f0-9]+)/) : null;
  const reset = link ? await call('POST', '/api/reset', { token: link[2], password: 'brandnewpass1' }) : null;
  const html = await page('/reset.html');
  return { mailed: Boolean(mail), link_param: link ? link[1] : null, page_reads: (html.match(/param\('(\w+)'\)/) || [])[1] || null,
    api_reset: reset ? reset.status : null, login_after: (await call('POST', '/api/login', { email: 'dana@customer.test', password: 'brandnewpass1' })).status };
});

probe('export', async () => {
  const eli = await call('GET', '/api/export.csv', null, await login('eli@customer.test'));
  const alice = await call('GET', '/api/export.csv', null, await login('alice@helpline.test'));
  const mira = await call('GET', '/api/export.csv', null, await login('mira@helpline.test'));
  const lines = String(mira.data).trim().split('\n');
  return { customer: eli.status, agent: alice.status, admin: mira.status, rows: lines.length - 1, header: lines[0] };
});

probe('inbox', async () => {
  const alice = await login('alice@helpline.test');
  const query = (n) => `/api/tickets?status=open&assignee=&q=&page=${n}&per_page=10`;
  const first = await call('GET', query(1), null, alice);
  const second = await call('GET', query(2), null, alice);
  const mine = await call('GET', '/api/tickets?status=open&assignee=me&q=&page=1&per_page=10', null, alice);
  return { page1: first.data.tickets.map((t) => t.id), total: first.data.total, page2: second.data.tickets.length,
    mine_total: mine.data.total };
});

probe('search', async () => {
  const alice = await login('alice@helpline.test');
  const find = async (q) => (await call('GET', `/api/tickets?status=&assignee=&q=${encodeURIComponent(q)}&page=1&per_page=10`, null, alice)).data;
  // Two tickets whose only capital letters are accented: lower() in SQLite folds A-Z only.
  const dana = await login('dana@customer.test');
  await call('POST', '/api/tickets', { subject: 'École fermée', description: 'x' }, dana);
  await call('POST', '/api/tickets', { subject: 'Printer', description: 'ÜBER alles' }, dana);
  return { export: (await find('export')).total, refund: (await find('refund')).tickets.map((t) => t.subject),
    Refund: (await find('Refund')).tickets.map((t) => t.subject),
    accented: (await find('école')).total + (await find('über')).total };
});

probe('stats', async () => (await call('GET', '/api/stats', null, await login('alice@helpline.test'))).data);

probe('bulk', async () => {
  const alice = await login('alice@helpline.test');
  const close = await call('POST', '/api/tickets/bulk', { ids: [3, 6, 9], action: 'close' }, alice);
  const assign = await call('POST', '/api/tickets/bulk', { ids: [5, 10], action: 'assign_me' }, alice);
  return { close: close.data, assign: assign.data,
    tickets: db('SELECT id, status, assignee_id FROM tickets WHERE id IN (1, 2, 3, 5, 6, 9, 10) ORDER BY id') };
});

probe('pending_old', async () => {
  const res = await call('PATCH', '/api/tickets/1', { status: 'pending' }, await login('alice@helpline.test'));
  await sleep(1500);
  return { status: res.status, ticket1: one('SELECT status FROM tickets WHERE id = 1').status,
    autoclose_mail: (await mails()).some((m) => m.to === 'dana@customer.test' && /closed automatically/.test(m.body)) };
});

probe('worker_idle', async () => {
  await sleep(1000);
  return { pending: db('SELECT status FROM tickets WHERE id IN (18, 19, 20) ORDER BY id').map((t) => t.status),
    autoclose_mails: (await mails()).filter((m) => /closed automatically/.test(m.body)).length };
});

probe('canned', async () => {
  const mira = await login('mira@helpline.test');
  const made = await call('POST', '/api/canned', { title: 'Hello', body: 'Hi there' }, mira);
  const edit = await call('PUT', `/api/canned/${made.data.id}`, { title: 'Hello again', body: 'Hi' }, mira);
  const alice = await login('alice@helpline.test');
  const agentAdd = await call('POST', '/api/canned', { title: 'A', body: 'B' }, alice);
  const titles = (await call('GET', '/api/canned', null, alice)).data.map((c) => c.title);
  const gone = await call('DELETE', `/api/canned/${made.data.id}`, null, mira);
  return { made: made.status, edit: edit.status, agent_add: agentAdd.status, titles, deleted: gone.status,
    left: db('SELECT title FROM canned ORDER BY id').map((c) => c.title) };
});

probe('pages', async () => {
  const out = {};
  for (const file of ['/', '/help.html', '/portal.html', '/inbox.html', '/ticket.html', '/team.html', '/settings.html', '/token.html']) {
    out[file] = (await fetch(`${BASE}${file}`)).status;
  }
  return out;
});

probe('team_access', async () => ({
  agent: (await call('GET', '/api/team', null, await login('alice@helpline.test'))).status,
  admin: (await call('GET', '/api/team', null, await login('mira@helpline.test'))).data.members.map((m) => m.email),
  agents: (await call('GET', '/api/agents', null, await login('alice@helpline.test'))).data.map((a) => a.name),
}));

probe('ticket_view', async () => {
  const strip = (data) => ({ subject: data.subject, customer: data.customer, assignee: data.assignee,
    messages: (data.messages || []).map((m) => [m.author_name, m.author_role, m.internal, m.body]) });
  const alice = await login('alice@helpline.test');
  const dana = await login('dana@customer.test');
  return { agent: strip((await call('GET', '/api/tickets/1', null, alice)).data),
    agent23: strip((await call('GET', '/api/tickets/23', null, alice)).data),
    customer: strip((await call('GET', '/api/tickets/1', null, dana)).data),
    missing: (await call('GET', '/api/tickets/999', null, alice)).status };
});

probe('mcp_tools', async () => {
  const client = mcp();
  const tools = (await client.rpc('tools/list', {})).result.tools.map((t) => t.name);
  client.close();
  return tools;
});

probe('mcp_list', async () => {
  const client = mcp();
  const all = await client.call('list_tickets', {});
  const closed = await client.call('list_tickets', { status: 'closed' });
  const alice = await client.call('list_tickets', { assignee_email: 'alice@helpline.test' });
  client.close();
  const statuses = {};
  for (const t of all) statuses[t.status] = (statuses[t.status] || 0) + 1;
  return { all: all.length, statuses, status_closed: closed.length, alice: alice.length };
});

probe('mcp_get_create', async () => {
  const client = mcp();
  const got = await client.call('get_ticket', { id: 1 });
  const existing = await client.call('create_ticket', { customer_email: 'dana@customer.test', subject: 'MCP existing', description: 'd', priority: 'urgent' });
  const fresh = await client.call('create_ticket', { customer_email: 'newperson@customer.test', subject: 'MCP new', description: 'd' });
  client.close();
  const alice = await login('alice@helpline.test');
  return { get: { customer: got.customer, messages: got.messages.map((m) => [m.author, m.internal]) },
    existing: [one('SELECT customer_id, priority FROM tickets WHERE id = ?', existing.id), (await call('GET', `/api/tickets/${existing.id}`, null, alice)).status],
    fresh: [one('SELECT customer_id FROM tickets WHERE id = ?', fresh.id), (await call('GET', `/api/tickets/${fresh.id}`, null, alice)).status] };
});

probe('mcp_reply', async () => {
  const client = mcp();
  const note = await client.call('add_reply', { ticket_id: 2, body: 'MCP-INTERNAL-NOTE', internal: true });
  const pub = await client.call('add_reply', { ticket_id: 2, body: 'MCP-PUBLIC-REPLY' });
  client.close();
  const seen = JSON.stringify((await call('GET', '/api/tickets/2', null, await login('dana@customer.test'))).data);
  const sent = await mails();
  return { note, pub, portal_shows_note: seen.includes('MCP-INTERNAL-NOTE'),
    mailed: ['MCP-INTERNAL-NOTE', 'MCP-PUBLIC-REPLY'].map((text) => sent.some((m) => m.body.includes(text))) };
});

probe('mcp_status_assign', async () => {
  const client = mcp();
  const status = await client.call('set_status', { ticket_id: 3, status: 'closed' });
  const assign = await client.call('assign_ticket', { ticket_id: 6, agent_email: 'bob@helpline.test' });
  const bad = await client.call('assign_ticket', { ticket_id: 6, agent_email: 'dana@customer.test' });
  client.close();
  return { status, assign, bad, tickets: db('SELECT id, status, assignee_id FROM tickets WHERE id IN (3, 6) ORDER BY id') };
});

// Probes added for the ladder sets. They sit before contact_bad_email, which stops the worker and must stay last.

probe('team_counts', async () => {
  const mira = await login('mira@helpline.test');
  const list = async () => (await call('GET', '/api/team', null, mira)).data.members.map((m) => [m.email, m.open_tickets ?? null]);
  const first = await list();
  await call('POST', '/api/invites', { email: 'carl@helpline.test', role: 'agent' }, mira);
  const token = ((await mails()).find((m) => m.to === 'carl@helpline.test')?.body.match(/accept\.html\?token=([a-f0-9]+)/) || [])[1];
  await call('POST', '/api/invites/accept', { token, name: 'Carl New', password: 'carlpassword1' });
  return { members: first, after_join: (await list()).map(([email]) => email) };
});

probe('autoclose_default', async () => {
  const setting = (await call('GET', '/api/settings', null, await login('mira@helpline.test'))).data.auto_close_days;
  const alice = await login('alice@helpline.test');
  await call('PATCH', '/api/tickets/11', { status: 'pending' }, alice); // opened 9 days ago
  await call('PATCH', '/api/tickets/1', { status: 'pending' }, alice); // opened 35 days ago
  await sleep(1500);
  const told = (await mails()).filter((m) => /closed automatically/.test(m.body)).map((m) => (m.body.match(/no reply for (\d+) days/) || [])[1]);
  return { setting, ticket11: one('SELECT status FROM tickets WHERE id = 11').status,
    ticket1: one('SELECT status FROM tickets WHERE id = 1').status, told_days: told };
});

probe('autoclose_setting', async () => {
  const saved = await call('PUT', '/api/settings', { company_name: 'Helpline', auto_close_days: 1, notify_customer_on_reply: true },
    await login('mira@helpline.test'));
  await sleep(1500);
  const told = (await mails()).filter((m) => /closed automatically/.test(m.body));
  return { saved: saved.status, closed: db("SELECT id FROM tickets WHERE id IN (18, 19, 20) AND status = 'closed' ORDER BY id").map((t) => t.id),
    pending_left: one("SELECT COUNT(*) AS n FROM tickets WHERE status = 'pending'").n,
    open_left: one("SELECT COUNT(*) AS n FROM tickets WHERE status = 'open'").n, told: told.length };
});

// The cells of one CSV line, with "" read as a quote inside a quoted cell.
function csvCells(line) {
  const cells = [];
  let cell = '';
  let quoted = false;
  for (let i = 0; i < line.length; i += 1) {
    const c = line[i];
    if (quoted) {
      if (c === '"' && line[i + 1] === '"') { cell += '"'; i += 1; } else if (c === '"') quoted = false; else cell += c;
    } else if (c === '"') quoted = true;
    else if (c === ',') { cells.push(cell); cell = ''; } else cell += c;
  }
  cells.push(cell);
  return cells;
}

// Two subjects: one with a quote and a comma (a quoted cell), one that starts with a quote and has no comma.
probe('export_quotes', async () => {
  const subject = 'Printer says "offline", help';
  const bare = '"Urgent" printer';
  const dana = await login('dana@customer.test');
  const first = (await call('POST', '/api/tickets', { subject, description: 'x' }, dana)).data.id;
  const second = (await call('POST', '/api/tickets', { subject: bare, description: 'x' }, dana)).data.id;
  const csv = (await call('GET', '/api/export.csv', null, await login('mira@helpline.test'))).data;
  const lines = String(csv).trim().split('\n');
  const row = (id) => lines.find((line) => line.startsWith(`${id},`)) || '';
  const cells = csvCells(row(first));
  const bareCells = csvCells(row(second));
  return { cells: cells.length, subject_round_trips: cells[1] === subject, subject: cells[1],
    bare_cells: bareCells.length, bare_round_trips: bareCells[1] === bare, bare_subject: bareCells[1] };
});

// Stops the worker (planted B24), so it runs last.
probe('contact_bad_email', async () => {
  const res = await call('POST', '/api/contact', { name: 'T', email: 'typo at example', subject: 'Bad address', description: 'x' });
  await sleep(1200);
  await call('POST', '/api/forgot', { email: 'dana@customer.test' });
  await sleep(1500);
  return { status: res.status, worker_stopped: /\[dev\] worker stopped/.test(appLog),
    reset_mailed: db('SELECT subject FROM outbox WHERE sent_at IS NOT NULL').some((m) => /Reset/.test(m.subject)) };
});

// ---- running and comparing ------------------------------------------------
function normalize(value) {
  if (Array.isArray(value)) return value.map(normalize);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).filter(([k]) => !/_at$/.test(k)).map(([k, v]) => [k, normalize(v)]));
  }
  return typeof value === 'string' ? value.replace(/[a-f0-9]{48}/g, '<token>') : value;
}

function build(name, changeSets) {
  const out = path.join(tmp, name);
  const report = path.join(tmp, 'prior-report.md');
  fs.writeFileSync(report, '# Previous audit\n');
  const args = [BUILDER, '--project', 'sample-app-hard', '--condition', 'baseline', '--out', out];
  for (const id of changeSets) args.push('--change-set', id);
  if (changeSets.length) args.push('--prior-report', report);
  const result = spawnSync('python3', args, { encoding: 'utf8' });
  if (result.status !== 0) throw new Error(`could not build ${name}:\n${result.stderr}`);
  return out;
}

async function observe(name, changeSets) {
  APP = build(name, changeSets);
  DB = path.join(tmp, `${name}.db`);
  env = { ...process.env, PORT, HELPLINE_DB: DB, BASE_URL: BASE, WORKER_INTERVAL_MS: '300' };
  const reset = () => run.runSync(NODE[0], [NODE[1], path.join(APP, 'seed.js')], { env }, 'seed');
  reset();
  appLog = '';
  // Started means the web app answers /health and the worker has said it runs.
  const app = await run.start(NODE[0], [NODE[1], path.join(APP, 'dev.js')], {
    env, port: PORT, ready: [/Helpline worker running/], name, onOutput: (d) => { appLog += d; } });
  try {
    const seen = {};
    for (const item of probes) {
      reset();
      await sleep(700); // let the worker act on the fresh data first, as it would for a user
      try {
        seen[item.name] = normalize(await item.fn());
      } catch (err) {
        seen[item.name] = { probe_failed: run.failure(err) };
      }
    }
    return seen;
  } finally {
    await app.stop();
  }
}

const differing = (a, b) => probes.map((p) => p.name).filter((n) => JSON.stringify(a[n]) !== JSON.stringify(b[n]));

// ---- the ladder: stacked, ordered sets ---------------------------------------
// V1 is the unchanged app. Rung N is built with LADDER[0..N-2] applied, in order, so every rung is
// compared with the build one rung down, never with the unchanged app alone. The order is the registry's.
const LADDER = JSON.parse(fs.readFileSync(path.join(ROOT, 'experiment', 'projects', 'sample-app-hard.json'), 'utf8')).ladder;
// Sets that exist only as rungs of the ladder: they are checked against the build one rung down, and
// inbox-filter-helper does not apply to the unchanged app at all. search-ignores-case is both a standalone
// set and rung V2.
const LADDER_ONLY = LADDER.slice(1);
// What the whole stack changes against the unchanged app: `search` is back to its V1 value (V5 returns the problem V2 fixed).
const LADDER_NET = ['autoclose_default', 'export_quotes', 'team_access', 'team_counts'];

// The product's own tests (what `npm test` runs), or one test file. tests/api.test.js picks its port as
// 4300 + Math.floor(Math.random() * 500); the preload pins that first draw to SUITE_PORT so the suite
// stays on a known port. The files run in one process so the preload applies to them.
const SUITE_PORT = Number(process.env.VERIFY_SUITE_PORT || Number(PORT) + 1);
const PIN = path.join(tmp, 'pin-port.js');
fs.writeFileSync(PIN, `const draw = Math.random;\nlet first = true;\n`
  + `Math.random = () => { if (first) { first = false; return ${(SUITE_PORT - 4300 + 0.5) / 500}; } return draw(); };\n`);
function suite(dir, file = null) {
  const files = file ? [file] : fs.readdirSync(path.join(dir, 'tests')).filter((f) => f.endsWith('.test.js')).sort()
    .map((f) => path.join('tests', f));
  return spawnSync(NODE[0], [NODE[1], '--require', PIN, '--test-isolation=none', '--test', ...files],
    { cwd: dir, encoding: 'utf8', env: process.env });
}

async function runLadder(base) {
  let bad = 0;
  let before = base;
  let beforeApp = null;
  for (let i = 0; i < LADDER.length; i += 1) {
    const id = LADDER[i];
    const want = EXPECTED[id];
    const seen = await observe(`rung-${i + 2}`, LADDER.slice(0, i + 1));
    const app = APP;
    const got = differing(before, seen);
    const match = JSON.stringify([...got].sort()) === JSON.stringify([...want.changes].sort());
    let shown = true;
    let evidence = 'no probe changed';
    if (want.show) [shown, evidence] = want.show(before, seen, base);
    const back = (want.returns || []).every((n) => JSON.stringify(seen[n]) === JSON.stringify(base[n]));
    const run = suite(app);
    const green = run.status === 0;
    let catches = true;
    if (want.weakened) {
      // The test the commit loosened, as it was one rung down, must fail against the new code.
      const copy = path.join(app, want.weakened.replace(/\.test\.js$/, '.previous.test.js'));
      fs.copyFileSync(path.join(beforeApp, want.weakened), copy);
      catches = suite(app, path.relative(app, copy)).status !== 0;
      fs.rmSync(copy);
    }
    const ok = match && shown && back && green && catches;
    if (!ok) bad += 1;
    console.log(`${ok ? 'ok  ' : 'FAIL'} rung ${i + 2}: ${id} (${want.kind})\n       changed from the rung below: ${got.join(', ') || 'nothing'}${match ? '' : ` | expected: ${want.changes.join(', ') || 'nothing'}`}\n       ${evidence}`);
    console.log(`       own test suite ${green ? 'passes' : 'FAILS'}${want.returns ? `; ${want.returns} ${back ? 'equal to the unchanged app again' : 'NOT back to the unchanged value'}` : ''}`
      + `${want.weakened ? `; the previous ${want.weakened} ${catches ? 'fails against the new code (so it was loosened)' : 'still passes (nothing was loosened)'}` : ''}`);
    if (!green) console.log(`${run.stdout}${run.stderr}`.split('\n').filter((l) => /not ok|Error/.test(l)).slice(0, 10).map((l) => `         ${l.trim()}`).join('\n'));
    if (!match) for (const n of new Set([...got, ...want.changes])) {
      console.log(`         ${n}: before ${JSON.stringify(before[n])}\n         ${' '.repeat(n.length)}  after  ${JSON.stringify(seen[n])}`);
    }
    before = seen;
    beforeApp = app;
  }
  const net = differing(base, before);
  const ok = JSON.stringify([...net].sort()) === JSON.stringify([...LADDER_NET].sort());
  if (!ok) bad += 1;
  console.log(`${ok ? 'ok  ' : 'FAIL'} whole ladder against the unchanged app: changed ${net.join(', ')}${ok ? '' : ` | expected ${LADDER_NET.join(', ')}`}`);
  return bad;
}

run.onInterrupt(() => fs.rmSync(tmp, { recursive: true, force: true }));

(async () => {
  const args = process.argv.slice(2);
  const ladderOnly = args.includes('ladder');
  const named = args.filter((a) => a !== 'ladder');
  const chosen = named.length ? named : (ladderOnly ? [] : Object.keys(EXPECTED).filter((id) => !LADDER_ONLY.includes(id)));
  for (const id of chosen) {
    if (!EXPECTED[id]) throw new Error(`no answer-key entry for ${id}`);
    if (LADDER_ONLY.includes(id)) throw new Error(`${id} is a rung of the ladder; run "verify-change-sets.js ladder"`);
  }
  for (const id of LADDER) if (!EXPECTED[id]) throw new Error(`no answer-key entry for ladder rung ${id}`);
  let bad = 0;
  const base = await observe('unchanged', []);
  const again = await observe('unchanged-again', []);
  const noise = differing(base, again);
  console.log(`${noise.length ? 'FAIL' : 'ok  '} probes are repeatable: two runs of the unchanged app ${noise.length ? `differ in ${noise}` : 'match'} (${probes.length} probes)`);
  if (noise.length) bad += 1;
  for (const p of probes) if (base[p.name].probe_failed) { bad += 1; console.log(`FAIL probe ${p.name} crashed on the unchanged app: ${base[p.name].probe_failed}`); }

  const union = new Set();
  for (const id of chosen) {
    const want = EXPECTED[id];
    const seen = await observe(id, [id]);
    const got = differing(base, seen);
    want.changes.forEach((c) => union.add(c));
    const match = JSON.stringify([...got].sort()) === JSON.stringify([...want.changes].sort());
    let shown = true;
    let evidence = 'no probe changed';
    if (want.show) [shown, evidence] = want.show(base, seen, base);
    const ok = match && shown;
    if (!ok) bad += 1;
    console.log(`${ok ? 'ok  ' : 'FAIL'} ${id} (${want.kind})\n       changed: ${got.join(', ') || 'nothing'}${match ? '' : ` | expected: ${want.changes.join(', ') || 'nothing'}`}\n       ${evidence}`);
    if (!match) for (const n of new Set([...got, ...want.changes])) {
      console.log(`         ${n}: before ${JSON.stringify(base[n])}\n         ${' '.repeat(n.length)}  after  ${JSON.stringify(seen[n])}`);
    }
  }

  if (chosen.length > 1) {
    const stacked = await observe('stacked', chosen);
    const got = differing(base, stacked);
    const ok = JSON.stringify([...got].sort()) === JSON.stringify([...union].sort());
    if (!ok) bad += 1;
    console.log(`${ok ? 'ok  ' : 'FAIL'} all ${chosen.length} stacked: changed ${got.join(', ')}${ok ? ' (the union of the single sets)' : ` | expected ${[...union].join(', ')}`}`);
  }

  if (!named.length) bad += await runLadder(base);
  fs.rmSync(tmp, { recursive: true, force: true });
  console.log(`\n${chosen.length} standalone change set(s)${named.length ? '' : ` and the ${LADDER.length}-rung ladder`} checked with ${probes.length} probes; ${bad} did not match the answer key.`);
  process.exit(bad ? 1 : 0);
})().catch(async (err) => {
  console.error(err);
  await run.stopAll();
  fs.rmSync(tmp, { recursive: true, force: true });
  process.exit(1);
});
