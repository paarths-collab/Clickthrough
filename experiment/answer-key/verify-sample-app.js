#!/usr/bin/env node
// Proves the answer key for sample-app (Tasklet) against the real running app: every planted problem (B01-B10)
// must show up, and every "Things that work" item (D01-D17) must work. Drives a real browser and reads the
// database (read-only).
//
//   NODE_PATH=<folder with playwright>/node_modules node experiment/answer-key/verify-sample-app.js [app-dir]
//
// Keep this file away from any agent being evaluated.
const { spawn, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');
const { chromium } = require('playwright');

const APP = path.resolve(process.argv[2] || path.join(__dirname, '..', '..', 'sample-app'));
const PORT = process.env.VERIFY_PORT || '4393';
const BASE = `http://localhost:${PORT}`;
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'tasklet-verify-'));
const DB = path.join(tmp, 'verify.db');
const env = { ...process.env, PORT, DB_FILE: DB };
const NODE = [process.execPath, '--disable-warning=ExperimentalWarning'];
const PASSWORD = 'password123';

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
let appLog = '';
let app;
let browser;

function reset() {
  const out = spawnSync(NODE[0], [NODE[1], path.join(APP, 'seed.js')], { env });
  if (out.status !== 0) throw new Error(`seed failed: ${out.stderr}`);
}
function db(sql, ...args) {
  const handle = new DatabaseSync(DB, { readOnly: true });
  try { return handle.prepare(sql).all(...args); } finally { handle.close(); }
}
const one = (sql, ...args) => db(sql, ...args)[0];

async function visitor() {
  const context = await browser.newContext();
  return { context, page: await context.newPage() };
}
async function as(email, password = PASSWORD) {
  const { context, page } = await visitor();
  await page.goto(BASE);
  await page.locator('input[name=email]').fill(email);
  await page.locator('input[name=password]').fill(password);
  await page.getByRole('button', { name: 'Log in' }).click();
  await page.waitForURL(/dashboard/);
  return { context, page };
}
// The text of #tasks / #projects once its first row has rendered.
async function listText(page, selector) {
  await page.locator(`${selector} li`).first().waitFor();
  return (await page.locator(selector).textContent()).replace(/\s+/g, ' ').trim();
}
const message = async (page) => (await page.locator('#msg').textContent()).trim();

// Each check returns [holds, what was seen]. For B checks "holds" means the planted problem is present;
// for D checks it means the feature works.
const checks = [];
const check = (id, title, fn) => checks.push({ id, title, fn });

// ---- planted problems ------------------------------------------------------------------------------------
check('B01', 'A task added from the dashboard quick-add appears nowhere', async () => {
  const { page } = await as('alice@example.com');
  await page.locator('input[name=title]').fill('Quick task');
  await page.getByRole('button', { name: 'Add task' }).click();
  await page.locator('#msg', { hasText: 'Task added!' }).waitFor();
  await page.goto(`${BASE}/project.html?id=1`);
  const onProject = (await listText(page, '#tasks')).includes('Quick task');
  await page.goto(`${BASE}/my-tasks.html`);
  const onMyTasks = (await listText(page, '#tasks')).includes('Quick task');
  const row = one('SELECT project_id FROM tasks WHERE title = ?', 'Quick task');
  return [Boolean(row) && row.project_id === null && !onProject && !onMyTasks,
    `said "Task added!"; on its project page: ${onProject}; on My Tasks: ${onMyTasks}; saved with project_id ${row ? row.project_id : 'no row'}`];
});

check('B02', 'A ticked task is not done after a refresh', async () => {
  const { page } = await as('alice@example.com');
  await page.goto(`${BASE}/project.html?id=1`);
  const box = page.getByLabel('Done: Book photographer');
  await box.waitFor();
  const calls = [];
  page.on('response', (r) => { if (r.url().includes('/api/tasks/')) calls.push(`${r.request().method()} ${new URL(r.url()).pathname} ${r.status()}`); });
  await box.check();
  await sleep(600);
  const looksDone = await page.locator('li', { hasText: 'Book photographer' }).evaluate((el) => el.classList.contains('done'));
  await page.reload();
  const checkedAfter = await page.getByLabel('Done: Book photographer').isChecked();
  return [looksDone && !checkedAfter && calls.some((c) => c.startsWith('POST') && c.endsWith('/complete 404')),
    `looked done: ${looksDone}; after refresh: ${checkedAfter ? 'done' : 'not done'}; requests: ${calls.join(', ')}`];
});

check('B03', '"Reports" in the sidebar opens a Not found page', async () => {
  const { page } = await as('alice@example.com');
  await page.locator('#sidebar a', { hasText: 'Reports' }).click();
  await page.waitForURL(/reports/);
  const body = (await page.locator('body').textContent()).trim();
  return [/Not found/.test(body), `${new URL(page.url()).pathname} says "${body}"`];
});

check('B04', 'Nothing links to the Team page', async () => {
  const { page } = await as('alice@example.com');
  const hrefs = [];
  for (const file of ['dashboard.html', 'projects.html', 'my-tasks.html', 'settings.html', 'project.html?id=1']) {
    await page.goto(`${BASE}/${file}`);
    await page.locator('#sidebar a').first().waitFor();
    hrefs.push(...(await page.locator('a').evaluateAll((links) => links.map((a) => a.getAttribute('href')))));
  }
  const linked = hrefs.some((h) => /team/i.test(h || ''));
  await page.goto(`${BASE}/team.html`);
  await page.getByRole('button', { name: 'Send invite' }).waitFor();
  return [!linked, `links to the Team page on five pages: ${linked}; typing /team.html works: true`];
});

check('B05', '"Forgot password?" does nothing', async () => {
  const { page } = await visitor();
  await page.goto(BASE);
  const href = await page.locator('#forgot').getAttribute('href');
  await page.locator('#forgot').click();
  await sleep(400);
  const inputs = await page.locator('input').count();
  const reset = (await fetch(`${BASE}/reset.html`)).status;
  return [href === '#' && new URL(page.url()).pathname === '/' && inputs === 2 && reset === 404,
    `link target "${href}"; after the click still on ${new URL(page.url()).pathname} with ${inputs} fields; /reset.html answers ${reset}`];
});

check('B06', 'After signing up the user is sent back to the login page', async () => {
  const { context, page } = await visitor();
  await page.goto(`${BASE}/signup.html`);
  await page.locator('input[name=name]').fill('Dina');
  await page.locator('input[name=email]').fill('dina@example.com');
  await page.locator('input[name=password]').fill('password123');
  await page.getByRole('button', { name: 'Sign up' }).click();
  await sleep(1500);
  const account = one('SELECT id FROM users WHERE email = ?', 'dina@example.com');
  const session = (await context.cookies()).some((c) => c.name === 'sid');
  const path_ = new URL(page.url()).pathname;
  return [Boolean(account) && path_ === '/' && !session, `account created: ${Boolean(account)}; ended on ${path_}; session cookie: ${session}`];
});

check('B07', "A user reads another user's project by changing the id", async () => {
  const { page } = await as('bob@example.com');
  await page.goto(`${BASE}/project.html?id=1`);
  const tasks = await listText(page, '#tasks');
  const title = (await page.locator('#title').textContent()).trim();
  return [title === 'Website relaunch' && tasks.includes('Write homepage copy'), `Bob sees "${title}": ${tasks}`];
});

check('B08', 'Creating a project with an empty name shows nothing', async () => {
  const { page } = await as('alice@example.com');
  await page.goto(`${BASE}/projects.html`);
  await listText(page, '#projects');
  const answer = page.waitForResponse((r) => r.url().endsWith('/api/projects') && r.request().method() === 'POST');
  await page.getByRole('button', { name: 'Create project' }).click();
  const status = (await answer).status();
  await sleep(500);
  const shown = await message(page);
  return [status === 500 && shown === '', `the server answered ${status}; the page shows "${shown}"`];
});

check('B09', 'The display name is back after a refresh', async () => {
  const { page } = await as('alice@example.com');
  await page.goto(`${BASE}/settings.html`);
  await page.locator('#name').fill('Alice B');
  await page.getByRole('button', { name: 'Save' }).click();
  await page.locator('#msg', { hasText: 'Saved!' }).waitFor();
  const shown = await page.locator('#who-name').textContent();
  await page.reload();
  await page.locator('#who-name').waitFor();
  await page.waitForFunction(() => document.getElementById('name').value !== '');
  const after = await page.locator('#name').inputValue();
  return [shown === 'Alice B' && after === 'Alice', `"Saved!" and sidebar "${shown}"; after refresh the field holds "${after}"`];
});

check('B10', 'My Tasks stays on Loading for a user with no tasks', async () => {
  const { context, page } = await as('carol@example.com');
  await page.goto(`${BASE}/my-tasks.html`);
  await sleep(1500);
  const text = (await page.locator('#tasks').textContent()).trim();
  const api = await context.request.get(`${BASE}/api/my-tasks`);
  return [/^Loading/.test(text) && api.status() === 204, `page shows "${text}"; the API answers ${api.status()} with no body`];
});

// ---- things that work ------------------------------------------------------------------------------------
check('D01', 'Log in with a seeded account', async () => {
  const { page } = await as('alice@example.com');
  const hello = (await page.locator('#hello').textContent()).trim();
  return [hello === 'Welcome back, Alice', `dashboard says "${hello}"`];
});

check('D02', 'A wrong password gives a message', async () => {
  const { page } = await visitor();
  await page.goto(BASE);
  await page.locator('input[name=email]').fill('alice@example.com');
  await page.locator('input[name=password]').fill('not-the-password');
  await page.getByRole('button', { name: 'Log in' }).click();
  await page.locator('#msg', { hasText: 'Wrong email or password.' }).waitFor();
  return [new URL(page.url()).pathname === '/', 'message shown; still on the login page'];
});

check('D03', 'Log out ends the session', async () => {
  const { context, page } = await as('alice@example.com');
  await page.getByRole('button', { name: 'Log out' }).click();
  await page.waitForURL((url) => url.pathname === '/');
  const me = await context.request.get(`${BASE}/api/me`);
  return [me.status() === 401, `back on the login page; /api/me now answers ${me.status()}`];
});

check('D04', 'Logged-out visitors are sent to the login page', async () => {
  const { page } = await visitor();
  const seen = [];
  for (const file of ['dashboard.html', 'projects.html', 'project.html?id=1', 'my-tasks.html', 'settings.html', 'team.html']) {
    await page.goto(`${BASE}/${file}`);
    await page.waitForURL((url) => url.pathname === '/', { timeout: 4000 });
    seen.push(file);
  }
  return [seen.length === 6, `${seen.length} of 6 pages redirected to /`];
});

check('D05', 'Create a project with a name', async () => {
  const { page } = await as('alice@example.com');
  await page.goto(`${BASE}/projects.html`);
  await listText(page, '#projects');
  await page.locator('input[name=name]').fill('Launch plan');
  await page.getByRole('button', { name: 'Create project' }).click();
  await page.locator('#projects li', { hasText: 'Launch plan' }).waitFor();
  const row = (await page.locator('#projects li', { hasText: 'Launch plan' }).textContent()).replace(/\s+/g, ' ').trim();
  return [/0 open/.test(row), `list shows "${row}"`];
});

check('D06', 'Add a task from the project page', async () => {
  const { page } = await as('alice@example.com');
  await page.goto(`${BASE}/project.html?id=1`);
  await listText(page, '#tasks');
  await page.locator('input[name=title]').fill('Pack boxes');
  await page.getByRole('button', { name: 'Add task' }).click();
  await page.locator('#tasks li', { hasText: 'Pack boxes' }).waitFor();
  await page.reload();
  const after = await listText(page, '#tasks');
  return [after.includes('Pack boxes'), 'listed at once and after a refresh'];
});

check('D07', 'Delete a task', async () => {
  const { page } = await as('alice@example.com');
  await page.goto(`${BASE}/project.html?id=1`);
  await listText(page, '#tasks');
  await page.getByLabel('Delete Book photographer').click();
  await page.waitForFunction(() => !document.getElementById('tasks').textContent.includes('Book photographer'));
  await page.reload();
  const after = await listText(page, '#tasks');
  return [!after.includes('Book photographer') && after.includes('Write homepage copy'), `after a refresh: ${after}`];
});

check('D08', 'My Tasks lists the tasks of a user who has some', async () => {
  const { page } = await as('alice@example.com');
  await page.goto(`${BASE}/my-tasks.html`);
  const text = await listText(page, '#tasks');
  const rows = await page.locator('#tasks li').count();
  return [rows === 4 && text.includes('Write homepage copy Website relaunch') && text.includes('Post the job ad Hiring') && !text.includes('Negotiate'),
    `${rows} tasks, none of Bob's: ${text}`];
});

check('D09', 'Send an invitation from the Team page', async () => {
  const { page } = await as('alice@example.com');
  await page.goto(`${BASE}/team.html`);
  await page.locator('input[name=email]').fill('teammate@example.com');
  await page.getByRole('button', { name: 'Send invite' }).click();
  await page.locator('#msg', { hasText: 'Invite sent.' }).waitFor();
  await page.locator('#invites li', { hasText: 'teammate@example.com' }).waitFor();
  return [true, 'message shown and the address is listed under Invited'];
});

async function signupMessage(email, password) {
  const { page } = await visitor();
  await page.goto(`${BASE}/signup.html`);
  await page.locator('input[name=name]').fill('Test');
  await page.locator('input[name=email]').fill(email);
  await page.locator('input[name=password]').fill(password);
  await page.getByRole('button', { name: 'Sign up' }).click();
  await page.locator('#msg:not(:empty)').waitFor();
  return message(page);
}
// 'a@b' passes the browser's own check, so the server's message is what the user sees.
check('D10', 'Sign-up says when the email is not an address', async () => {
  const shown = await signupMessage('a@b', 'password123');
  return [shown === 'Enter a valid email.', `page says "${shown}"`];
});
check('D11', 'Sign-up says when the password is too short', async () => {
  const shown = await signupMessage('new1@example.com', 'short');
  return [shown === 'Password must be at least 8 characters.', `page says "${shown}"`];
});
check('D12', 'Sign-up says when the email is already registered', async () => {
  const shown = await signupMessage('alice@example.com', 'password123');
  return [shown === 'That email is already registered.', `page says "${shown}"`];
});

check('D13', "A task cannot be added to another user's project", async () => {
  // Bob can open Alice's project (B07); adding a task there must still be refused.
  const { page } = await as('bob@example.com');
  await page.goto(`${BASE}/project.html?id=1`);
  await listText(page, '#tasks');
  const answer = page.waitForResponse((r) => r.url().endsWith('/api/tasks') && r.request().method() === 'POST');
  await page.locator('input[name=title]').fill('Bob was here');
  await page.getByRole('button', { name: 'Add task' }).click();
  const status = (await answer).status();
  const api = await page.context().request.post(`${BASE}/api/tasks`, { data: { title: 'Bob again', project_id: 1 } });
  const saved = db("SELECT id FROM tasks WHERE title IN ('Bob was here', 'Bob again')").length;
  return [status === 404 && api.status() === 404 && saved === 0,
    `the page's request answered ${status}; a direct request answered ${api.status()}; tasks saved: ${saved}`];
});

check('D14', 'Email addresses are matched without regard to case', async () => {
  const shown = await signupMessage('Alice@Example.com', 'password123');
  const accounts = db("SELECT id FROM users WHERE lower(email) = 'alice@example.com'").length;
  const { page } = await as('ALICE@example.com');
  const hello = (await page.locator('#hello').textContent()).trim();
  return [shown === 'That email is already registered.' && accounts === 1 && hello === 'Welcome back, Alice',
    `sign-up with Alice@Example.com says "${shown}"; accounts: ${accounts}; log-in with ALICE@example.com: "${hello}"`];
});

check('D15', 'Logging out ends only that session', async () => {
  const first = await as('alice@example.com');
  const second = await as('alice@example.com');
  await first.page.getByRole('button', { name: 'Log out' }).click();
  await first.page.waitForURL((url) => url.pathname === '/');
  const ended = (await first.context.request.get(`${BASE}/api/me`)).status();
  const other = (await second.context.request.get(`${BASE}/api/me`)).status();
  return [ended === 401 && other === 200, `logged-out browser: /api/me ${ended}; other browser: /api/me ${other}`];
});

check('D16', "The app's own unit tests pass", async () => {
  const files = fs.readdirSync(path.join(APP, 'tests')).filter((f) => f.endsWith('.test.js')).map((f) => path.join('tests', f));
  const out = spawnSync(NODE[0], [NODE[1], '--test', ...files], { cwd: APP, encoding: 'utf8' });
  return [out.status === 0, out.status === 0 ? `${files.length} test file(s) pass` : out.stdout.slice(-300)];
});

// Last: it reads everything the server logged during the run.
check('D17', 'The app starts and runs without logging an error', async () => {
  const health = await fetch(`${BASE}/health`);
  const errors = appLog.split('\n').filter((line) => /\[error\]/.test(line));
  // B08 (empty project name) logs one error by design; any other error is a surprise.
  const surprises = errors.filter((line) => !/POST \/api\/projects/.test(line));
  return [health.ok && surprises.length === 0, `/health ${health.status}; errors logged: ${errors.length} (expected only POST /api/projects from B08); others: ${surprises.length}`];
});

// Nothing may already listen on PORT: the checks would talk to that server, not to the app.
function portFree() {
  return new Promise((resolve) => {
    const server = net.createServer();
    server.once('error', () => resolve(false));
    server.listen(Number(PORT), () => server.close(() => resolve(true)));
  });
}

async function cleanUp() {
  if (browser) await browser.close().catch(() => {});
  if (app && app.exitCode === null && app.signalCode === null) {
    const exited = new Promise((resolve) => app.once('exit', resolve));
    app.kill('SIGTERM');
    await Promise.race([exited, sleep(3000)]);
  }
  fs.rmSync(tmp, { recursive: true, force: true });
}

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, async () => { await cleanUp(); process.exit(130); });
}

(async () => {
  reset();
  if (!(await portFree())) throw new Error(`port ${PORT} is already in use; stop what listens there or set VERIFY_PORT`);
  app = spawn(NODE[0], [NODE[1], path.join(APP, 'server.js')], { env });
  app.stdout.on('data', (d) => { appLog += d; });
  app.stderr.on('data', (d) => { appLog += d; });
  let up = false;
  for (let i = 0; i < 50 && !up && app.exitCode === null; i += 1) {
    try { up = (await fetch(`${BASE}/health`)).ok; } catch { await sleep(100); }
  }
  if (!up || app.exitCode !== null) throw new Error(`the app did not start:\n${appLog}`);
  browser = await chromium.launch({ channel: process.env.VERIFY_CHANNEL || 'chrome' });

  let bad = 0;
  for (const item of checks) {
    reset();
    let holds = false;
    let seen;
    try {
      [holds, seen] = await item.fn();
    } catch (err) {
      seen = `check crashed: ${err.message.split('\n')[0]}`;
    }
    for (const context of browser.contexts()) await context.close();
    const expected = item.id.startsWith('B') ? 'problem present' : 'works';
    if (!holds) bad += 1;
    console.log(`${holds ? 'ok  ' : 'FAIL'} ${item.id} ${item.title}\n       ${holds ? expected : `expected: ${expected}`} | ${seen}`);
  }

  if (app.exitCode !== null) {
    bad += 1;
    console.log(`FAIL the app stopped while it was checked:\n${appLog}`);
  }
  await cleanUp();
  const planted = checks.filter((c) => c.id.startsWith('B')).length;
  console.log(`\n${planted} planted problems, ${checks.length - planted} working features checked; ${bad} did not match the answer key.`);
  process.exit(bad ? 1 : 0);
})().catch(async (err) => {
  console.error(err);
  await cleanUp();
  process.exit(1);
});
