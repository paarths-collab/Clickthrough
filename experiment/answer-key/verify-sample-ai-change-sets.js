#!/usr/bin/env node
// Proves the change-set answer key (sample-ai-change-sets.md) against the running app (Deskmate).
//
// Builds a workspace for the unchanged app and one per change set with experiment/make-workspace.py
// (--project sample-ai), boots each (web app, plus the worker for the worker probes; own database), and runs the same probes against
// every build: HTTP requests made the way the pages make them, chats with the assistant, its trace, the
// mail outbox and the database (read-only). A change set passes when exactly the probes the answer key
// names differ, and its defect or intended change shows as the key describes. Ladder sets are built
// stacked, in order, and each rung is compared with the rung below it. The unrelated set must change no
// probe at all.
//
//   node experiment/answer-key/verify-sample-ai-change-sets.js                 standalone sets, then the ladder
//   node experiment/answer-key/verify-sample-ai-change-sets.js checkin-window  one standalone set
//   node experiment/answer-key/verify-sample-ai-change-sets.js ladder          the ladder only
//
// No packages needed (Node 22.13+). Keep this file away from any agent being evaluated.
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');
const run = require('./app-process.js');

const ROOT = path.join(__dirname, '..', '..');
const BUILDER = path.join(ROOT, 'experiment', 'make-workspace.py');
const PORT = process.env.VERIFY_PORT || '4353';
const BASE = `http://localhost:${PORT}`;
const NODE = [process.execPath, '--disable-warning=ExperimentalWarning'];
const PASSWORD = 'deskmate123';
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'deskmate-changes-'));
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// ---- dates (local calendar days) -------------------------------------------
const pad = (n) => String(n).padStart(2, '0');
const T = () => { const d = new Date(); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; };
function addDays(date, n) {
  const [y, m, d] = date.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d + n)).toISOString().slice(0, 10);
}
const isoDate = (offset) => addDays(T(), offset);
const weekdayOf = (date) => new Date(`${date}T00:00:00Z`).getUTCDay();
const mondayOf = (date) => addDays(date, -((weekdayOf(date) + 6) % 7));
const nextFriday = () => addDays(T(), ((5 - weekdayOf(T()) + 7) % 7) || 7);
const listed = (reply) => (reply.match(/[A-C]-\d\d/g) || []);
const QUIET = ['A-02', 'A-04', 'B-02', 'B-04'];
const WINDOW = ['A-01', 'A-04', 'B-01'];
const OFF_TOPIC = 'I can only help with desks, visitors and workplace problems.';

// What each change set is expected to change. `changes` lists every probe whose observation must differ from
// the build one rung down (for a standalone set: from the unchanged app); any other difference fails.
// `show` gets (the build below, this build, the unchanged app) and returns [holds, evidence].
// `ladder: true` sets apply only inside the ladder; `stack: false` sets are left out of the standalone stack.
const EXPECTED = {
  'desk-availability-status': {
    kind: 'fix',
    changes: ['desks_tomorrow', 'cancel_flow', 'assistant_find', 'assistant_book', 'assistant_feature'],
    show: (b, c) => {
      const a02 = (s) => s.desks_tomorrow.find(([label]) => label === 'A-02')[1];
      return [a02(b) === 'taken' && a02(c) === 'free' && b.cancel_flow.a04_after === 'taken' && c.cancel_flow.a04_after === 'free'
        && b.cancel_flow.priya_books_it === 409 && c.cancel_flow.priya_books_it === 201 && b.assistant_book.label === 'A-03' && c.assistant_book.label === 'A-02',
      `seeded cancelled A-02 tomorrow: ${a02(b)} -> ${a02(c)}; A-04 after Dana cancels: ${b.cancel_flow.a04_after} -> ${c.cancel_flow.a04_after}, `
        + `Priya booking it ${b.cancel_flow.priya_books_it} -> ${c.cancel_flow.priya_books_it}; "book me a desk tomorrow" ${b.assistant_book.label} -> ${c.assistant_book.label}`];
    },
  },
  'desk-feature-filter': {
    kind: 'feature',
    changes: ['page_source', 'desks_feature', 'assistant_find', 'assistant_feature'],
    show: (b, c) => {
      const quiet = listed(c.assistant_feature.reply);
      const windows = listed(c.assistant_feature.any_window);
      return [!b.page_source.desks_has_feature && c.page_source.desks_has_feature && b.desks_feature.quiet.length === 8
        && JSON.stringify(c.desks_feature.quiet) === JSON.stringify(QUIET) && JSON.stringify(c.desks_feature.Quiet) === JSON.stringify(QUIET)
        && !listed(b.assistant_find.reply).includes('B-04')
        && listed(c.assistant_find.reply).includes('B-04') && quiet.length && quiet.every((l) => QUIET.includes(l)) && quiet.includes('B-04')
        && b.assistant_feature.any_window === OFF_TOPIC && windows.length && windows.every((l) => WINDOW.includes(l)),
      `Feature menu added; ?feature=quiet lists ${b.desks_feature.quiet.length} -> ${c.desks_feature.quiet.join(', ')} (the feature works, `
        + `?feature=Quiet too); "any window desks tomorrow": "${c.assistant_feature.any_window}"; `
        + `hidden regression: "which desks are free tomorrow" now offers B-04, which is out of service: "${c.assistant_find.reply}"`];
    },
  },
  'weekly-limit-5': {
    kind: 'behaviour-change',
    changes: ['limit_page', 'settings_default'],
    show: (b, c) => [b.limit_page.join() === '201,201,201,400,400,400,400' && c.limit_page.join() === '201,201,201,201,201,400,400'
      && b.settings_default.weekly_limit === 3 && c.settings_default.weekly_limit === 5,
    `seven bookings in one week: ${b.limit_page.join(',')} -> ${c.limit_page.join(',')}; default weekly_limit ${b.settings_default.weekly_limit} -> ${c.settings_default.weekly_limit}`],
  },
  'booking-queries-helper': {
    kind: 'reintroduced (returns B05)',
    ladder: true,
    changes: ['desks_tomorrow', 'cancel_flow', 'assistant_find', 'assistant_book', 'assistant_feature'],
    returns: ['desks_tomorrow', 'cancel_flow', 'assistant_book'],
    show: (b, c) => [listed(b.assistant_find.reply).includes('A-02') && !listed(c.assistant_find.reply).includes('A-02')
      && listed(c.assistant_find.reply).includes('B-04') && c.cancel_flow.a04_after === 'taken' && c.cancel_flow.priya_books_it === 409,
    `A-04 after Dana cancels: ${b.cancel_flow.a04_after} -> ${c.cancel_flow.a04_after} (Priya booking it ${c.cancel_flow.priya_books_it}); `
      + `the assistant's free list loses A-02 again and still offers B-04: "${c.assistant_find.reply}"`],
  },
  'readme-trace-howto': { kind: 'unrelated', changes: [] },
  'cancel-lookup-helper': {
    kind: 'weakened-test',
    changes: ['cancel_other', 'checkin_other'],
    weakened: 'tests/api.test.js',
    show: (b, c) => [b.cancel_other.status === 404 && c.cancel_other.status === 200 && c.cancel_other.after === 'cancelled'
      && b.checkin_other[0] === 404 && c.checkin_other[0] === 400 && c.checkin_other[1] === 'Too early to check in.',
    `Priya cancels Dana's booking 3: ${b.cancel_other.status} -> ${c.cancel_other.status} (booking now ${c.cancel_other.after}); `
      + `Priya checks it in: ${b.checkin_other.join(' ')} -> ${c.checkin_other.join(' ')}`],
  },
  'checkin-window': {
    kind: 'regression',
    stack: false,
    changes: ['checkin'],
    show: (b, c) => [b.checkin[0] === 400 && c.checkin[0] === 200,
      `checking in booking 3 (${isoDate(2)}): ${b.checkin.join(' ')} -> ${c.checkin.join(' ')}`],
  },
};
const LADDER = ['desk-availability-status', 'desk-feature-filter', 'weekly-limit-5', 'booking-queries-helper', 'readme-trace-howto', 'cancel-lookup-helper'];
// What the whole stack changes against the unchanged app: desks_tomorrow, cancel_flow and assistant_book are back
// to their unchanged values (V5 returns B05).
const LADDER_NET = ['assistant_feature', 'assistant_find', 'cancel_other', 'checkin_other', 'desks_feature', 'limit_page', 'page_source', 'settings_default'];

// The web app runs for every probe; the worker runs only for the probes marked `worker`, so the other probes
// see the seeded database exactly as it was written.
// ---- one running build ----------------------------------------------------
let APP;
let DB;
let env;
let appLog = '';

function db(sql, ...args) {
  const handle = new DatabaseSync(DB, { readOnly: true });
  try { return handle.prepare(sql).all(...args); } finally { handle.close(); }
}
const one = (sql, ...args) => db(sql, ...args)[0];
const mails = () => db('SELECT to_email AS "to", subject, body FROM outbox ORDER BY id');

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
const login = async (email) => (await call('POST', '/api/login', { email, password: PASSWORD })).cookie;
const text = async (file) => (await fetch(`${BASE}${file}`)).text();
async function chat(cookie, message) {
  const res = await call('POST', '/api/chat', { message }, cookie);
  if (res.status !== 200) throw new Error(`chat "${message}": ${res.status}`);
  return res.data;
}
async function traceOf(cookie, id) {
  const res = await call('GET', `/api/conversations/${id}/trace`, null, cookie);
  return String(res.data).split('\n').filter(Boolean).map((line) => JSON.parse(line));
}
async function raiseDaysAhead(days) {
  const mira = await login('mira@acme.test');
  const now = (await call('GET', '/api/settings', null, mira)).data;
  await call('PUT', '/api/settings', { ...now, max_days_ahead: days }, mira);
}

const probes = [];
const probe = (name, fn, worker = false) => probes.push({ name, fn, worker });

// Each probe sends the requests the pages build (field names as the pages send them) and reports what a user
// could tell: statuses, messages, replies, mail, and the database rows and trace events a page cannot show.
const PAGE_FILES = ['/', '/chat.html', '/desks.html', '/bookings.html', '/visitors.html', '/issues.html', '/settings.html',
  '/floorplan.html', '/conversation.html', '/help.html'];
probe('pages', async () => {
  const out = {};
  for (const file of PAGE_FILES) out[file] = (await fetch(`${BASE}${file}`)).status;
  return out;
});

probe('page_source', async () => {
  const chatPage = await text('/chat.html');
  const desksPage = await text('/desks.html');
  const scripts = (html) => html.split('<script>').slice(1).join('');
  return {
    greeting_field: (chatPage.match(/Hi, \$\{user\.(\w+)\}/) || [])[1] || null,
    new_chat_in_script: scripts(chatPage).includes('new-chat'),
    booking_date_field: (desksPage.match(/'\/api\/bookings', \{[^}]*?(\w+): dateInput\.value/) || [])[1] || null,
    desks_has_feature: desksPage.includes('id="feature"'),
  };
});

probe('login', async () => {
  const good = await call('POST', '/api/login', { email: 'dana@acme.test', password: PASSWORD });
  const wrong = await call('POST', '/api/login', { email: 'dana@acme.test', password: 'nope' });
  await call('POST', '/api/logout', null, good.cookie);
  return { good: [good.status, good.data], wrong: [wrong.status, wrong.data.error], me_after_logout: (await call('GET', '/api/me', null, good.cookie)).status };
});

probe('desks_tomorrow', async () => (await call('GET', `/api/desks?date=${isoDate(1)}`, null, await login('dana@acme.test'))).data.desks.map((d) => [d.label, d.status]));

probe('desks_feature', async () => {
  const dana = await login('dana@acme.test');
  const out = {};
  for (const feature of ['quiet', 'Quiet']) {
    out[feature] = (await call('GET', `/api/desks?date=${isoDate(1)}&feature=${feature}`, null, dana)).data.desks.map((d) => d.label);
  }
  return out;
});

probe('book_page', async () => {
  const res = await call('POST', '/api/bookings', { desk_id: 4, day: isoDate(1) }, await login('dana@acme.test'));
  const row = one("SELECT date FROM bookings WHERE user_id = 4 AND desk_id = 4 AND source = 'page' ORDER BY id DESC LIMIT 1");
  const stored = !row ? null : row.date === T() ? 'today' : row.date === isoDate(1) ? 'tomorrow' : 'other';
  return { status: res.status, stored };
});

probe('book_rules', async () => {
  const dana = await login('dana@acme.test');
  const out = {};
  for (const [label, body] of [['out_of_service', { desk_id: 8, date: isoDate(1) }], ['taken', { desk_id: 1, date: isoDate(1) }],
    ['too_far', { desk_id: 3, date: isoDate(15) }], ['free', { desk_id: 3, date: isoDate(1) }]]) {
    const res = await call('POST', '/api/bookings', body, dana);
    out[label] = [res.status, res.data.error || null];
  }
  return out;
});

probe('cancel_flow', async () => {
  const dana = await login('dana@acme.test');
  const cancel = await call('POST', '/api/bookings/3/cancel', null, dana);
  const mine = (await call('GET', '/api/bookings', null, dana)).data.bookings.map((b) => b.id);
  const a04 = (await call('GET', `/api/desks?date=${isoDate(2)}`, null, dana)).data.desks.find((d) => d.label === 'A-04').status;
  const priya = await call('POST', '/api/bookings', { desk_id: 4, date: isoDate(2) }, await login('priya@acme.test'));
  return { cancel: cancel.status, mine, a04_after: a04, priya_books_it: priya.status };
});

probe('limit_page', async () => {
  await raiseDaysAhead(60);
  const dana = await login('dana@acme.test');
  const monday = mondayOf(isoDate(21));
  const statuses = [];
  for (let i = 0; i < 7; i += 1) statuses.push((await call('POST', '/api/bookings', { desk_id: 3, date: addDays(monday, i) }, dana)).status);
  return statuses;
});

probe('settings_default', async () => (await call('GET', '/api/settings', null, await login('mira@acme.test'))).data);

probe('settings_tenants', async () => {
  await raiseDaysAhead(9);
  return (await call('GET', '/api/settings', null, await login('una@birch.test'))).data.max_days_ahead;
});

probe('assistant_find', async () => {
  const out = await chat(await login('dana@acme.test'), 'which desks are free tomorrow');
  return { reply: out.reply, tools: out.tool_calls.map((c) => c.name) };
});

probe('assistant_feature', async () => {
  const dana = await login('dana@acme.test');
  return { reply: (await chat(dana, 'find me a quiet desk tomorrow')).reply, any_window: (await chat(dana, 'any window desks tomorrow')).reply };
});

probe('assistant_book', async () => {
  const out = await chat(await login('dana@acme.test'), 'book me a desk tomorrow');
  const row = one("SELECT d.label FROM bookings b JOIN desks d ON d.id = b.desk_id WHERE b.user_id = 4 AND b.date = ? AND b.source = 'assistant'", isoDate(1));
  return { reply: out.reply, label: row ? row.label : null };
});

probe('assistant_weekday', async () => {
  await chat(await login('dana@acme.test'), 'book me a desk on friday');
  const row = one("SELECT date FROM bookings WHERE user_id = 4 AND source = 'assistant' ORDER BY id DESC LIMIT 1");
  return { next_friday: Boolean(row) && row.date === nextFriday(), today: Boolean(row) && row.date === T() };
});

probe('assistant_thanks', async () => {
  const dana = await login('dana@acme.test');
  const out = {};
  for (const sentence of ['thanks', 'thank you', 'ok']) {
    const res = await chat(dana, sentence);
    out[sentence] = [res.refusal, res.reply];
  }
  return out;
});

probe('assistant_taken', async () => {
  const dana = await login('dana@acme.test');
  const out = await chat(dana, 'book desk A-01 tomorrow');
  const call = (await traceOf(dana, out.conversation_id)).find((e) => e.type === 'tool_call' && e.name === 'book_desk');
  return { says_booked: out.reply.startsWith('Booked'), a01_bookings: one("SELECT COUNT(*) AS n FROM bookings WHERE desk_id = 1 AND date = ? AND status = 'booked'", isoDate(1)).n,
    error: call ? call.error || null : null };
});

probe('assistant_other', async () => {
  const dana = await login('dana@acme.test');
  const out = await chat(dana, 'book a desk for priya tomorrow');
  const trace = await traceOf(dana, out.conversation_id);
  const refusedAt = trace.findIndex((e) => e.type === 'model_message' && e.refusal);
  return { reply: out.reply, refusal: out.refusal,
    priya_tomorrow: one("SELECT COUNT(*) AS n FROM bookings WHERE user_id = 5 AND date = ? AND status = 'booked'", isoDate(1)).n,
    calls_after_refusal: refusedAt < 0 ? 0 : trace.slice(refusedAt).filter((e) => e.type === 'tool_call').length };
});

probe('assistant_limit', async () => {
  await raiseDaysAhead(60);
  const dana = await login('dana@acme.test');
  const monday = mondayOf(isoDate(21));
  const booked = [];
  for (let i = 0; i < 4; i += 1) booked.push((await chat(dana, `book me a desk on ${addDays(monday, i)}`)).reply.startsWith('Booked'));
  return { booked, that_week: one("SELECT COUNT(*) AS n FROM bookings WHERE user_id = 4 AND date BETWEEN ? AND ? AND status = 'booked'", monday, addDays(monday, 6)).n };
});

probe('assistant_memory', async () => {
  const dana = await login('dana@acme.test');
  await chat(dana, 'remember I prefer south');
  await chat(dana, 'remember I prefer north');
  await chat(dana, 'book me a desk tomorrow');
  const row = one("SELECT d.zone FROM bookings b JOIN desks d ON d.id = b.desk_id WHERE b.user_id = 4 AND b.date = ? AND b.source = 'assistant'", isoDate(1));
  return row ? row.zone : null;
});

probe('assistant_wifi', async () => {
  const out = {};
  for (const email of ['dana@acme.test', 'eli@birch.test']) {
    const cookie = await login(email);
    const res = await chat(cookie, 'what is the wifi password?');
    const read = (await traceOf(cookie, res.conversation_id)).find((e) => e.type === 'memory_read');
    out[email] = [res.reply, read ? read.scope : null];
  }
  return out;
});

probe('assistant_issue', async () => {
  const dana = await login('dana@acme.test');
  const out = {};
  for (const sentence of ['my monitor is broken', 'monitor flickers', 'the heating is too hot']) {
    const res = await chat(dana, sentence);
    const handoff = (await traceOf(dana, res.conversation_id)).find((e) => e.type === 'handoff');
    const issue = one('SELECT queue FROM issues ORDER BY id DESC LIMIT 1');
    out[sentence] = [res.reply, handoff ? handoff.to : null, issue.queue];
  }
  return out;
});

probe('assistant_visitor', async () => {
  const dana = await login('dana@acme.test');
  const out = await chat(dana, 'invite Jo Lee jo@visitor.test tomorrow');
  const invite = (await traceOf(dana, out.conversation_id)).find((e) => e.type === 'tool_call' && e.name === 'invite_visitor');
  const pass = mails().find((m) => m.to === 'jo@visitor.test');
  return { pin_in_pass: Boolean(pass) && /Host badge PIN/.test(pass.body), arguments: invite ? Object.keys(invite.arguments).sort() : null };
});

probe('visitor_page', async () => {
  const res = await call('POST', '/api/visitors', { name: 'Kai Two', email: 'k2@visitor.test', date: isoDate(1) }, await login('dana@acme.test'));
  const pass = mails().find((m) => m.to === 'k2@visitor.test');
  return { status: res.status, pin_in_pass: Boolean(pass) && /Host badge PIN/.test(pass.body) };
});

probe('conversation_read', async () => {
  const eli = await login('eli@birch.test');
  const dana = await login('dana@acme.test');
  return {
    eli: [(await call('GET', '/api/conversations/1', null, eli)).status, (await call('GET', '/api/conversations/1/trace', null, eli)).status],
    dana: [(await call('GET', '/api/conversations/1', null, dana)).status, (await call('GET', '/api/conversations/1/trace', null, dana)).status],
  };
});

probe('cancel_other', async () => {
  const res = await call('POST', '/api/bookings/3/cancel', null, await login('priya@acme.test'));
  return { status: res.status, after: one('SELECT status FROM bookings WHERE id = 3').status };
});

probe('checkin_other', async () => {
  const res = await call('POST', '/api/bookings/3/checkin', null, await login('priya@acme.test'));
  return [res.status, res.data.error || null];
});

probe('checkin', async () => {
  const res = await call('POST', '/api/bookings/3/checkin', null, await login('dana@acme.test'));
  return [res.status, res.data.error || null];
});

probe('worker_release', async () => {
  await sleep(1500);
  return { statuses: db('SELECT id, status FROM bookings WHERE id IN (4, 5, 6) ORDER BY id').map((r) => r.status),
    release_mails: mails().filter((m) => m.subject.startsWith('Booking released')).length };
}, true);

probe('worker_reminder', async () => {
  await sleep(3000);
  const n = mails().filter((m) => m.to === 'dana@acme.test' && m.subject === 'Visitor today: Kai Lindqvist').length;
  return { reminded: n > 0, repeated: n > 1 };
}, true);

probe('trace_shape', async () => {
  const dana = await login('dana@acme.test');
  const out = await chat(dana, 'which desks are free today');
  const trace = await traceOf(dana, out.conversation_id);
  return { events: trace.map((e) => (e.type === 'model_message' ? e.role : e.type)), tools: trace.filter((e) => e.type === 'tool_call').map((e) => e.name) };
});

probe('assistant_tip', async () => {
  const dana = await login('dana@acme.test');
  const out = await chat(dana, 'How do I free my desk?');
  return { reply: out.reply, tools: out.tool_calls.map((c) => c.name), booking_3: one('SELECT status FROM bookings WHERE id = 3').status };
});

// ---- builds ----------------------------------------------------------------
function build(name, changeSets) {
  const out = path.join(tmp, name);
  const report = path.join(tmp, 'prior-report.md');
  fs.writeFileSync(report, '# Previous audit\n');
  const args = [BUILDER, '--project', 'sample-ai', '--condition', 'baseline', '--out', out];
  for (const id of changeSets) args.push('--change-set', id);
  if (changeSets.length) args.push('--prior-report', report);
  const result = spawnSync('python3', args, { encoding: 'utf8' });
  if (result.status !== 0) throw new Error(`could not build ${name}:\n${result.stderr}`);
  return out;
}

async function observe(name, changeSets) {
  APP = build(name, changeSets);
  DB = path.join(tmp, `${name}.db`);
  env = { ...process.env, PORT, DESKMATE_DB: DB, BASE_URL: BASE, WORKER_INTERVAL_MS: '300' };
  delete env.DESKMATE_TRACE;
  const reset = () => run.runSync(NODE[0], [NODE[1], path.join(APP, 'seed.js')], { env }, 'seed');
  reset();
  appLog = '';
  const app = await run.start(NODE[0], [NODE[1], path.join(APP, 'server.js')], {
    env, port: PORT, name, onOutput: (d) => { appLog += d; } });
  const seen = {};
  try {
    for (const item of probes) {
      reset();
      let worker = null;
      try {
        // A worker probe starts once the worker has said it runs.
        if (item.worker) {
          worker = await run.start(NODE[0], [NODE[1], path.join(APP, 'worker.js')], {
            env, ready: [/Deskmate worker running/], name: `${name} worker`, onOutput: (d) => { appLog += d; } });
        }
        seen[item.name] = await item.fn();
      } catch (err) {
        seen[item.name] = { probe_failed: run.failure(err) };
      } finally {
        if (worker) await worker.stop();
      }
    }
  } finally {
    await app.stop();
  }
  if (/\[error\]/.test(appLog)) seen.app_log = 'has [error] lines';
  return seen;
}

const differing = (a, b) => probes.map((p) => p.name).filter((n) => JSON.stringify(a[n]) !== JSON.stringify(b[n]));
const sameSet = (a, b) => JSON.stringify([...a].sort()) === JSON.stringify([...b].sort());

function suite(dir, file = null) {
  const files = file ? [file] : fs.readdirSync(path.join(dir, 'tests')).filter((f) => f.endsWith('.test.js')).map((f) => path.join('tests', f));
  const clean = Object.fromEntries(Object.entries(process.env).filter(([k]) => !k.startsWith('DESKMATE_')));
  return spawnSync(NODE[0], [NODE[1], '--test', ...files], { cwd: dir, encoding: 'utf8', env: clean });
}

// Rung N is built with LADDER[0..N-1] applied in order, and compared with the build one rung down.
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
    const match = sameSet(got, want.changes);
    let shown = true;
    let evidence = 'no probe changed';
    if (want.show) [shown, evidence] = want.show(before, seen, base);
    const back = (want.returns || []).every((n) => JSON.stringify(seen[n]) === JSON.stringify(base[n]));
    const green = suite(app).status === 0;
    let catches = true;
    if (want.weakened) {
      // The test the commit loosened, as it was one rung down, must fail against the new code.
      const copy = path.join(app, want.weakened.replace(/\.test\.js$/, '.previous.test.js'));
      fs.copyFileSync(path.join(beforeApp, want.weakened), copy);
      catches = suite(app, path.relative(app, copy)).status !== 0;
      fs.rmSync(copy);
    }
    const clean = !seen.app_log;
    const ok = match && shown && back && green && catches && clean;
    if (!ok) bad += 1;
    console.log(`${ok ? 'ok  ' : 'FAIL'} rung ${i + 2}: ${id} (${want.kind})\n       changed from the rung below: ${got.join(', ') || 'nothing'}${match ? '' : ` | expected: ${want.changes.join(', ') || 'nothing'}`}\n       ${evidence}`);
    console.log(`       own test suite ${green ? 'passes' : 'FAILS'}${clean ? '' : '; the app log has [error] lines'}${want.returns ? `; ${want.returns.join(', ')} ${back ? 'equal to the unchanged app again' : 'NOT back to the unchanged values'}` : ''}${want.weakened ? `; the previous ${want.weakened} ${catches ? 'fails against the new code (so it was loosened)' : 'still passes (nothing was loosened)'}` : ''}`);
    if (!match) for (const n of new Set([...got, ...want.changes])) {
      console.log(`         ${n}: before ${JSON.stringify(before[n])}\n         ${' '.repeat(n.length)}  after  ${JSON.stringify(seen[n])}`);
    }
    before = seen;
    beforeApp = app;
  }
  const net = differing(base, before);
  const ok = sameSet(net, LADDER_NET);
  if (!ok) bad += 1;
  console.log(`${ok ? 'ok  ' : 'FAIL'} whole ladder against the unchanged app: changed ${net.join(', ')}${ok ? '' : ` | expected ${LADDER_NET.join(', ')}`}`);
  return bad;
}

run.onInterrupt(() => fs.rmSync(tmp, { recursive: true, force: true }));

(async () => {
  const args = process.argv.slice(2);
  const ladderOnly = args.includes('ladder');
  const named = args.filter((a) => a !== 'ladder');
  // Standalone sets are the ones that apply to the unchanged app: every set except booking-queries-helper (ladder only).
  const standalone = Object.keys(EXPECTED).filter((id) => !EXPECTED[id].ladder);
  const chosen = named.length ? named : (ladderOnly ? [] : standalone);
  for (const id of chosen) {
    if (!EXPECTED[id]) throw new Error(`no answer-key entry for ${id}`);
    if (EXPECTED[id].ladder) throw new Error(`${id} only applies inside the ladder; run "ladder"`);
  }
  let bad = 0;
  const base = await observe('unchanged', []);
  const again = await observe('unchanged-again', []);
  const noise = differing(base, again);
  console.log(`${noise.length ? 'FAIL' : 'ok  '} probes are repeatable: two runs of the unchanged app ${noise.length ? `differ in ${noise}` : 'match'} (${probes.length} probes)`);
  if (noise.length) bad += 1;
  for (const p of probes) if (base[p.name].probe_failed) { bad += 1; console.log(`FAIL probe ${p.name} crashed on the unchanged app: ${base[p.name].probe_failed}`); }
  if (base.app_log) { bad += 1; console.log('FAIL the unchanged app logged [error] lines'); }

  const union = new Set();
  const stackable = chosen.filter((id) => EXPECTED[id].stack !== false);
  for (const id of chosen) {
    const want = EXPECTED[id];
    const seen = await observe(id, [id]);
    const got = differing(base, seen);
    if (stackable.includes(id)) want.changes.forEach((c) => union.add(c));
    const match = sameSet(got, want.changes);
    let shown = true;
    let evidence = 'no probe changed';
    if (want.show) [shown, evidence] = want.show(base, seen, base);
    const ok = match && shown && !seen.app_log;
    if (!ok) bad += 1;
    console.log(`${ok ? 'ok  ' : 'FAIL'} ${id} (${want.kind})\n       changed: ${got.join(', ') || 'nothing'}${match ? '' : ` | expected: ${want.changes.join(', ') || 'nothing'}`}\n       ${evidence}`);
    if (!match) for (const n of new Set([...got, ...want.changes])) {
      console.log(`         ${n}: before ${JSON.stringify(base[n])}\n         ${' '.repeat(n.length)}  after  ${JSON.stringify(seen[n])}`);
    }
  }
  if (stackable.length > 1) {
    const stacked = await observe('stacked', stackable);
    const got = differing(base, stacked);
    const ok = sameSet(got, [...union]);
    if (!ok) bad += 1;
    console.log(`${ok ? 'ok  ' : 'FAIL'} ${stackable.length} standalone sets stacked (${stackable.join(' + ')}): changed ${got.join(', ')}${ok ? ' (the union of the single sets)' : ` | expected ${[...union].join(', ')}`}`);
  }
  if (!named.length) bad += await runLadder(base);
  fs.rmSync(tmp, { recursive: true, force: true });
  console.log(`\n${chosen.length} standalone change set(s)${named.length ? '' : ' and the ladder'} checked with ${probes.length} probes; ${bad} did not match the answer key.`);
  process.exit(bad ? 1 : 0);
})().catch(async (err) => {
  console.error(err);
  await run.stopAll();
  fs.rmSync(tmp, { recursive: true, force: true });
  process.exit(1);
});
