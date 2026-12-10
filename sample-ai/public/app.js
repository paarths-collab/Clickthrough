// Shared helpers for every page.
const $ = (id) => document.getElementById(id);

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

async function api(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = {};
  try { data = await res.json(); } catch { /* no body */ }
  return { ok: res.ok, status: res.status, data };
}

function say(id, text, kind) {
  const el = $(id);
  el.textContent = text;
  el.className = `msg ${kind || ''}`;
}

const param = (name) => new URLSearchParams(location.search).get(name);

function localToday() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

const MAIN = [
  ['Chat', '/chat.html'],
  ['Desks', '/desks.html'],
  ['My bookings', '/bookings.html'],
  ['Visitors', '/visitors.html'],
  ['Floor plan', '/floorplan.html'],
  ['Problems', '/issues.html'],
  ['Help', '/help.html'],
];
const NAV = {
  employee: MAIN,
  facilities: MAIN,
  it: MAIN,
  admin: [...MAIN, ['Settings', '/settings.html']],
};

// The logged-in user; anyone else goes to the login page.
async function requireLogin() {
  const me = await api('GET', '/api/me');
  if (!me.ok) {
    location.href = '/';
    return new Promise(() => {});
  }
  return me.data;
}

function renderSidebar(user) {
  const links = NAV[user.role].map(([label, href]) =>
    `<a href="${href}" class="${location.pathname === href ? 'here' : ''}">${label}</a>`).join('');
  $('sidebar').innerHTML = `<h2>${esc(user.tenant.name)}</h2><nav>${links}
    <button class="link" id="logout">Log out</button></nav>
    <p class="who">Signed in as ${esc(user.name)}<br><span class="muted">${esc(user.role)}</span></p>`;
  $('logout').addEventListener('click', async () => {
    await api('POST', '/api/logout');
    location.href = '/';
  });
}

function noAccess() {
  document.querySelector('main').innerHTML = '<h1>No access</h1><p>You do not have access to this page.</p>';
}
