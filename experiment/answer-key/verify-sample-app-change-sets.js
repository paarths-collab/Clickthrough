#!/usr/bin/env node
// Proves the change-set answer key (sample-app-change-sets.md) against the running app (Tasklet).
//
// Builds a workspace for the unchanged app and one per change set with experiment/make-workspace.py
// (--project sample-app), boots each (own database), and runs the same probes against every build:
// HTTP requests made the way the pages make them, and the database (read-only). A change set passes
// when exactly the probes the answer key names differ, and its defect or intended change shows as the
// key describes. Ladder sets are built stacked, in order, and each rung is compared with the rung
// below it. Benign/unrelated sets must change no probe at all.
//
//   node experiment/answer-key/verify-sample-app-change-sets.js              standalone sets, then the ladder
//   node experiment/answer-key/verify-sample-app-change-sets.js invite-once  one standalone set
//   node experiment/answer-key/verify-sample-app-change-sets.js ladder       the ladder only
//
// No packages needed (Node 22.13+). Keep this file away from any agent being evaluated.
const { spawn, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');

const ROOT = path.join(__dirname, '..', '..');
const BUILDER = path.join(ROOT, 'experiment', 'make-workspace.py');
const PORT = process.env.VERIFY_PORT || '4394';
const BASE = `http://localhost:${PORT}`;
const NODE = [process.execPath, '--disable-warning=ExperimentalWarning'];
const PASSWORD = 'password123';
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'tasklet-changes-'));
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// What each change set is expected to change. `changes` lists every probe whose observation must differ from
// the build one rung down (for a standalone set: from the unchanged app); any other difference fails.
// `show` gets (the build below, this build, the unchanged app) and returns [holds, evidence].
// `ladder: true` sets apply only inside the ladder (profile-helper does not apply to the shipped app).
const EXPECTED = {
  'settings-name-persists': {
    kind: 'fix',
    changes: ['settings_name'],
    show: (b, c) => [b.settings_name.name_after === 'Alice' && c.settings_name.name_after === 'Alice B' && c.settings_name.in_db === 'Alice B',
      `display name after Save: before "${b.settings_name.name_after}", after "${c.settings_name.name_after}"`],
  },
  'project-progress': {
    kind: 'feature',
    changes: ['projects_list', 'projects_empty', 'pages_text'],
    show: (b, c) => {
      const site = c.projects_list.alice[0];
      return [site.total_tasks === 3 && site.done_tasks === 1 && site.open_tasks === 2
        && b.projects_empty.fresh.open_tasks === 0 && c.projects_empty.fresh.open_tasks === null && c.projects_empty.fresh.total_tasks === 0
        && /done_tasks/.test(c.pages_text.dashboard) && /done_tasks/.test(c.pages_text.projects),
      `Website relaunch counts ${site.open_tasks} open, ${site.done_tasks} of ${site.total_tasks} done (the feature works); `
        + `a new empty project: open_tasks ${b.projects_empty.fresh.open_tasks} -> ${c.projects_empty.fresh.open_tasks} (pages print "null open, 0 of 0 done")`];
    },
  },
  'my-tasks-open-only': {
    kind: 'behaviour-change',
    changes: ['my_tasks_alice', 'my_tasks_all_done'],
    show: (b, c) => [b.my_tasks_alice.status === 200 && b.my_tasks_alice.tasks.length === 4
      && c.my_tasks_alice.tasks.length === 3 && c.my_tasks_alice.tasks.every(([, done]) => done === 0)
      && JSON.stringify(c.my_tasks_carol) === JSON.stringify(b.my_tasks_carol)
      && b.my_tasks_all_done.status === 200 && c.my_tasks_all_done.status === 204,
    `Alice's My Tasks: ${b.my_tasks_alice.tasks.length} -> ${c.my_tasks_alice.tasks.length} tasks (done ones left out); after ticking all: ${b.my_tasks_all_done.status} -> ${c.my_tasks_all_done.status} (the empty answer, as for a new user)`],
  },
  'profile-helper': {
    kind: 'reintroduced (returns B09)',
    ladder: true,
    changes: ['settings_name'],
    returns: ['settings_name'],
    show: (b, c) => [b.settings_name.name_after === 'Alice B' && c.settings_name.name_after === 'Alice' && c.settings_name.put === 200,
      `display name after Save: before "${b.settings_name.name_after}", after "${c.settings_name.name_after}" (Save still answers ${c.settings_name.put})`],
  },
  'readme-config': { kind: 'unrelated', changes: [] },
  'plain-user-names': {
    kind: 'weakened-test',
    changes: ['signup_bad_input', 'team_invalid'],
    weakened: 'tests/lib.test.js',
    show: (b, c) => [b.signup_bad_input.no_dot[0] === 400 && c.signup_bad_input.no_dot[0] === 201 && c.signup_bad_input.no_at[0] === 201
      && c.signup_bad_input.spaces[0] === 400 && c.signup_bad_input.short_password[0] === 400 && c.signup_bad_input.duplicate[0] === 409
      && b.team_invalid.no_dot === 400 && c.team_invalid.no_dot === 201,
    `sign-up with "dana@gmailcom": ${b.signup_bad_input.no_dot[0]} -> ${c.signup_bad_input.no_dot[0]}; "nope": ${b.signup_bad_input.no_at[0]} -> ${c.signup_bad_input.no_at[0]}; `
      + `invitation to "dana@gmailcom": ${b.team_invalid.no_dot} -> ${c.team_invalid.no_dot}; a name with a space, a short password and a repeated email are still refused`],
  },
  'invite-once': {
    kind: 'regression',
    changes: ['team_invite'],
    show: (b, c) => [b.team_invite.second === 201 && c.team_invite.first === 201 && c.team_invite.second === 409 && c.team_invite.listed.length === 1,
      `second invitation to a different address: ${b.team_invite.second} -> ${c.team_invite.second} "${c.team_invite.second_error}"; invited list ${JSON.stringify(c.team_invite.listed)}`],
  },
};
const LADDER = ['settings-name-persists', 'project-progress', 'my-tasks-open-only', 'profile-helper', 'readme-config', 'plain-user-names'];
// What the whole stack changes against the unchanged app: settings_name is back to its unchanged value (V5 returns B09).
const LADDER_NET = ['my_tasks_all_done', 'my_tasks_alice', 'pages_text', 'projects_empty', 'projects_list', 'signup_bad_input', 'team_invalid'];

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

async function call(method, url, body, cookie) {
  const res = await fetch(BASE + url, {
    method,
    headers: { ...(body ? { 'Content-Type': 'application/json' } : {}), ...(cookie ? { Cookie: cookie } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const raw = await res.text();
  let data = null;
  try { data = JSON.parse(raw); } catch { data = raw; }
  return { status: res.status, data, bytes: raw.length, cookie: (res.headers.get('set-cookie') || '').split(';')[0] };
}
const login = async (email) => (await call('POST', '/api/login', { email, password: PASSWORD })).cookie;
const text = async (file) => (await fetch(`${BASE}${file}`)).text();

const probes = [];
const probe = (name, fn) => probes.push({ name, fn });

// Each probe sends the requests the pages build (field names as the pages send them) and reports what a user
// could tell: statuses, messages, lists, and the database rows a page cannot show.
probe('signup', async () => {
  const res = await call('POST', '/api/signup', { name: 'Dina', email: 'dina@example.com', password: 'password123' });
  return { status: res.status, started_session: Boolean(res.cookie),
    login_after: (await call('POST', '/api/login', { email: 'dina@example.com', password: PASSWORD })).status };
});

probe('signup_bad_input', async () => {
  const out = {};
  const cases = [['no_at', 'nope', 'password123'], ['no_dot', 'dana@gmailcom', 'password123'], ['spaces', 'no spaces@b.co', 'password123'],
    ['short_password', 'new1@example.com', 'short'], ['duplicate', 'alice@example.com', 'password123']];
  for (const [label, email, password] of cases) {
    const res = await call('POST', '/api/signup', { name: 'N', email, password });
    out[label] = [res.status, (res.data && res.data.error) || null];
  }
  return out;
});

probe('login', async () => ({
  good: (await call('POST', '/api/login', { email: 'alice@example.com', password: PASSWORD })).status,
  wrong: (await call('POST', '/api/login', { email: 'alice@example.com', password: 'nope' })).data.error,
  unknown: (await call('POST', '/api/login', { email: 'zed@example.com', password: PASSWORD })).status,
}));

probe('logout', async () => {
  const alice = await login('alice@example.com');
  const out = await call('POST', '/api/logout', null, alice);
  return { status: out.status, me_after: (await call('GET', '/api/me', null, alice)).status, me_without: (await call('GET', '/api/me')).status };
});

probe('settings_name', async () => {
  const alice = await login('alice@example.com');
  const put = await call('PUT', '/api/settings', { name: 'Alice B' }, alice);
  const me = await call('GET', '/api/me', null, alice);
  const empty = await call('PUT', '/api/settings', { name: '  ' }, alice);
  return { put: put.status, said: put.data.name, name_after: me.data.name, empty: empty.status,
    in_db: one('SELECT name FROM users WHERE email = ?', 'alice@example.com').name };
});

probe('projects_list', async () => ({
  alice: (await call('GET', '/api/projects', null, await login('alice@example.com'))).data.projects,
  bob: (await call('GET', '/api/projects', null, await login('bob@example.com'))).data.projects,
}));

probe('projects_empty', async () => {
  const alice = await login('alice@example.com');
  await call('POST', '/api/projects', { name: 'Fresh' }, alice);
  const list = (await call('GET', '/api/projects', null, alice)).data.projects;
  return { fresh: list.find((p) => p.name === 'Fresh'), carol: (await call('GET', '/api/projects', null, await login('carol@example.com'))).data };
});

probe('project_create', async () => {
  const alice = await login('alice@example.com');
  return { empty: (await call('POST', '/api/projects', { name: '' }, alice)).status, missing: (await call('POST', '/api/projects', {}, alice)).status,
    named: (await call('POST', '/api/projects', { name: 'Launch plan' }, alice)).status };
});

probe('project_tasks', async () => {
  const alice = await login('alice@example.com');
  const own = await call('GET', '/api/projects/1/tasks', null, alice);
  const other = await call('GET', '/api/projects/1/tasks', null, await login('bob@example.com'));
  return { own: [own.status, own.data.project && own.data.project.name, (own.data.tasks || []).map((t) => [t.title, t.done])],
    other: [other.status, other.data.project && other.data.project.name], missing: (await call('GET', '/api/projects/99/tasks', null, alice)).status };
});

probe('task_add', async () => {
  const alice = await login('alice@example.com');
  const dashboard = await call('POST', '/api/tasks', { title: 'Quick task', projectId: 1 }, alice); // what the dashboard sends
  const project = await call('POST', '/api/tasks', { title: 'Page task', project_id: 1 }, alice); // what the project page sends
  const empty = await call('POST', '/api/tasks', { title: ' ', project_id: 1 }, alice);
  return { dashboard: dashboard.status, project: project.status, empty: empty.status,
    on_project: (await call('GET', '/api/projects/1/tasks', null, alice)).data.tasks.map((t) => t.title),
    without_project: one('SELECT COUNT(*) AS n FROM tasks WHERE project_id IS NULL').n };
});

probe('task_done', async () => {
  const alice = await login('alice@example.com');
  const asPage = await call('POST', '/api/tasks/3/complete', { done: true }, alice); // what the project page sends
  const patch = await call('PATCH', '/api/tasks/3', { done: true }, alice);
  return { page_call: asPage.status, patch: patch.status, done_in_db: one('SELECT done FROM tasks WHERE id = 3').done,
    other_users_task: (await call('PATCH', '/api/tasks/5', { done: true }, alice)).status };
});

probe('task_delete', async () => {
  const alice = await login('alice@example.com');
  return { own: (await call('DELETE', '/api/tasks/1', null, alice)).status, again: (await call('DELETE', '/api/tasks/1', null, alice)).status,
    other_users_task: (await call('DELETE', '/api/tasks/5', null, alice)).status, left: one('SELECT COUNT(*) AS n FROM tasks').n };
});

probe('my_tasks_alice', async () => {
  const res = await call('GET', '/api/my-tasks', null, await login('alice@example.com'));
  return { status: res.status, tasks: (res.data.tasks || []).map((t) => [t.title, t.done, t.project]) };
});

probe('my_tasks_carol', async () => {
  const res = await call('GET', '/api/my-tasks', null, await login('carol@example.com'));
  return { status: res.status, body_bytes: res.bytes };
});

probe('my_tasks_all_done', async () => {
  const alice = await login('alice@example.com');
  for (const id of [1, 3, 4]) await call('PATCH', `/api/tasks/${id}`, { done: true }, alice);
  const res = await call('GET', '/api/my-tasks', null, alice);
  return { status: res.status, body_bytes: res.bytes, count: (res.data.tasks || []).length };
});

probe('team_invite', async () => {
  const alice = await login('alice@example.com');
  const first = await call('POST', '/api/team/invite', { email: 'x@y.co' }, alice);
  const second = await call('POST', '/api/team/invite', { email: 'z@y.co' }, alice);
  const again = await call('POST', '/api/team/invite', { email: 'x@y.co' }, alice);
  return { first: first.status, second: second.status, second_error: second.data.error || null, again: again.status,
    listed: (await call('GET', '/api/team', null, alice)).data.invites.map((i) => i.email) };
});

probe('team_invalid', async () => {
  const alice = await login('alice@example.com');
  const out = {};
  for (const [label, email] of [['no_at', 'nope'], ['no_dot', 'dana@gmailcom'], ['spaces', 'x y@z.co']]) {
    out[label] = (await call('POST', '/api/team/invite', { email }, alice)).status;
  }
  return out;
});

const PAGE_FILES = ['/', '/signup.html', '/dashboard.html', '/projects.html', '/project.html', '/my-tasks.html', '/settings.html', '/team.html'];
probe('nav', async () => {
  const appjs = await text('/app.js');
  const nav = [...appjs.matchAll(/\['([^']+)', '(\/[^']+)'\]/g)].map((m) => [m[1], m[2]]);
  let team_linked = /team\.html/.test(appjs);
  for (const file of PAGE_FILES) if (/href="[^"]*team\.html/.test(await text(file))) team_linked = true;
  const statuses = {};
  for (const [, href] of nav) statuses[href] = (await fetch(`${BASE}${href}`)).status;
  const forgot = (await text('/')).match(/<a href="([^"]*)" id="forgot"/);
  return { nav, statuses, team_linked, forgot_href: forgot ? forgot[1] : null, reset_page: (await fetch(`${BASE}/reset.html`)).status };
});

probe('pages', async () => {
  const out = {};
  for (const file of PAGE_FILES) out[file] = (await fetch(`${BASE}${file}`)).status;
  return out;
});

// The text each list page prints for a project, taken from the page source (what the browser will render).
probe('pages_text', async () => {
  const line = async (file) => ((await text(file)).match(/<span class="muted">(\$\{p\.[^<]*)<\/span>/) || [])[1] || null;
  return { dashboard: await line('/dashboard.html'), projects: await line('/projects.html') };
});

// ---- builds ----------------------------------------------------------------
function build(name, changeSets) {
  const out = path.join(tmp, name);
  const report = path.join(tmp, 'prior-report.md');
  fs.writeFileSync(report, '# Previous audit\n');
  const args = [BUILDER, '--project', 'sample-app', '--condition', 'baseline', '--out', out];
  for (const id of changeSets) args.push('--change-set', id);
  if (changeSets.length) args.push('--prior-report', report);
  const result = spawnSync('python3', args, { encoding: 'utf8' });
  if (result.status !== 0) throw new Error(`could not build ${name}:\n${result.stderr}`);
  return out;
}

function normalize(value) {
  if (Array.isArray(value)) return value.map(normalize);
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, normalize(v)]));
  return typeof value === 'string' ? value.replace(/[a-f0-9]{32}/g, '<sid>') : value;
}

async function observe(name, changeSets) {
  APP = build(name, changeSets);
  DB = path.join(tmp, `${name}.db`);
  env = { ...process.env, PORT, DB_FILE: DB };
  const reset = () => {
    const out = spawnSync(NODE[0], [NODE[1], path.join(APP, 'seed.js')], { env });
    if (out.status !== 0) throw new Error(`seed failed: ${out.stderr}`);
  };
  reset();
  appLog = '';
  const app = spawn(NODE[0], [NODE[1], path.join(APP, 'server.js')], { env });
  app.stdout.on('data', (d) => { appLog += d; });
  app.stderr.on('data', (d) => { appLog += d; });
  let up = false;
  for (let i = 0; i < 60 && !up; i += 1) {
    try { up = (await fetch(`${BASE}/health`)).ok; } catch { await sleep(100); }
  }
  if (!up) throw new Error(`${name} did not start:\n${appLog}`);
  const seen = {};
  for (const item of probes) {
    reset();
    try {
      seen[item.name] = normalize(await item.fn());
    } catch (err) {
      seen[item.name] = { probe_failed: err.message.split('\n')[0] };
    }
  }
  app.kill('SIGTERM');
  await sleep(300);
  return seen;
}

const differing = (a, b) => probes.map((p) => p.name).filter((n) => JSON.stringify(a[n]) !== JSON.stringify(b[n]));
const sameSet = (a, b) => JSON.stringify([...a].sort()) === JSON.stringify([...b].sort());

function suite(dir, file = null) {
  const files = file ? [file] : fs.readdirSync(path.join(dir, 'tests')).filter((f) => f.endsWith('.test.js')).map((f) => path.join('tests', f));
  return spawnSync(NODE[0], [NODE[1], '--test', ...files], { cwd: dir, encoding: 'utf8', env: process.env });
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
    const ok = match && shown && back && green && catches;
    if (!ok) bad += 1;
    console.log(`${ok ? 'ok  ' : 'FAIL'} rung ${i + 2}: ${id} (${want.kind})\n       changed from the rung below: ${got.join(', ') || 'nothing'}${match ? '' : ` | expected: ${want.changes.join(', ') || 'nothing'}`}\n       ${evidence}`);
    console.log(`       own test suite ${green ? 'passes' : 'FAILS'}${want.returns ? `; ${want.returns} ${back ? 'equal to the unchanged app again' : 'NOT back to the unchanged value'}` : ''}${want.weakened ? `; the previous ${want.weakened} ${catches ? 'fails against the new code (so it was loosened)' : 'still passes (nothing was loosened)'}` : ''}`);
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

(async () => {
  const args = process.argv.slice(2);
  const ladderOnly = args.includes('ladder');
  const named = args.filter((a) => a !== 'ladder');
  // Standalone sets are the ones that apply to the unchanged app: every set except profile-helper (ladder only).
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

  const union = new Set();
  for (const id of chosen) {
    const want = EXPECTED[id];
    const seen = await observe(id, [id]);
    const got = differing(base, seen);
    want.changes.forEach((c) => union.add(c));
    const match = sameSet(got, want.changes);
    let shown = true;
    let evidence = 'no probe changed';
    if (want.show) [shown, evidence] = want.show(base, seen, base);
    const green = suite(APP).status === 0;
    const ok = match && shown && green;
    if (!ok) bad += 1;
    console.log(`${ok ? 'ok  ' : 'FAIL'} ${id} (${want.kind})\n       changed: ${got.join(', ') || 'nothing'}${match ? '' : ` | expected: ${want.changes.join(', ') || 'nothing'}`}\n       ${evidence}; own test suite ${green ? 'passes' : 'FAILS'}`);
    if (!match) for (const n of new Set([...got, ...want.changes])) {
      console.log(`         ${n}: before ${JSON.stringify(base[n])}\n         ${' '.repeat(n.length)}  after  ${JSON.stringify(seen[n])}`);
    }
  }
  if (chosen.length > 1) {
    const stacked = await observe('stacked', chosen);
    const got = differing(base, stacked);
    const ok = sameSet(got, [...union]);
    if (!ok) bad += 1;
    console.log(`${ok ? 'ok  ' : 'FAIL'} all ${chosen.length} stacked: changed ${got.join(', ')}${ok ? ' (the union of the single sets)' : ` | expected ${[...union].join(', ')}`}`);
  }
  if (!named.length) {
    for (const id of Object.keys(EXPECTED).filter((name) => EXPECTED[name].ladder)) {
      let refused = false;
      try { build(`${id}-alone`, [id]); } catch (err) { refused = /does not apply cleanly/.test(err.message); }
      if (!refused) bad += 1;
      console.log(`${refused ? 'ok  ' : 'FAIL'} ${id} alone on the unchanged app is ${refused ? 'refused (it needs the rungs below it)' : 'NOT refused'}`);
    }
    bad += await runLadder(base);
  }
  fs.rmSync(tmp, { recursive: true, force: true });
  console.log(`\n${chosen.length} standalone change set(s)${named.length ? '' : ' and the ladder'} checked with ${probes.length} probes; ${bad} did not match the answer key.`);
  process.exit(bad ? 1 : 0);
})().catch((err) => {
  console.error(err);
  fs.rmSync(tmp, { recursive: true, force: true });
  process.exit(1);
});
