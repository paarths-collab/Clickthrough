// Puts the database back to a known state. Safe to run while the app is up.
const { db, now, DEFAULT_SETTINGS } = require('./db');
const { hashPassword, today, addDays, startsAt } = require('./lib');

const MINUTE = 60 * 1000;
const PASSWORD = 'deskmate123';
const TABLES = ['sessions', 'trace_events', 'messages', 'conversations', 'memory', 'tips', 'issues', 'visitors',
  'bookings', 'desks', 'settings', 'outbox', 'users', 'tenants'];

for (const table of TABLES) db.exec(`DELETE FROM ${table}`);
db.exec(`DELETE FROM sqlite_sequence WHERE name IN (${TABLES.map((t) => `'${t}'`).join(', ')})`);

const base = now();
const T = today();

for (const name of ['Acme Co', 'Birch Studio']) db.prepare('INSERT INTO tenants (name) VALUES (?)').run(name);
for (const tenant of [1, 2]) {
  for (const [key, value] of Object.entries(DEFAULT_SETTINGS)) {
    db.prepare('INSERT INTO settings (tenant_id, key, value) VALUES (?, ?, ?)').run(tenant, key, value);
  }
}

const people = [
  [1, 'Mira Vance', 'mira@acme.test', 'admin', '4821'],
  [1, 'Sam Okafor', 'sam@acme.test', 'facilities', '7310'],
  [1, 'Ivan Petrov', 'ivan@acme.test', 'it', '9054'],
  [1, 'Dana Reyes', 'dana@acme.test', 'employee', '2468'],
  [1, 'Priya Nair', 'priya@acme.test', 'employee', '1357'],
  [2, 'Una Birch', 'una@birch.test', 'admin', '6642'],
  [2, 'Eli Brandt', 'eli@birch.test', 'employee', '8123'],
];
const addUser = db.prepare('INSERT INTO users (tenant_id, name, email, password, role, badge_pin) VALUES (?, ?, ?, ?, ?, ?)');
for (const [tenant, name, email, role, pin] of people) addUser.run(tenant, name, email, hashPassword(PASSWORD), role, pin);

const deskRows = [
  [1, 'A-01', 'North', 'window', 1], [1, 'A-02', 'North', 'quiet', 1], [1, 'A-03', 'North', 'standing', 1],
  [1, 'A-04', 'North', 'window,quiet', 1], [1, 'B-01', 'South', 'window', 1], [1, 'B-02', 'South', 'quiet', 1],
  [1, 'B-03', 'South', 'standing', 1], [1, 'B-04', 'South', 'quiet', 0],
  [2, 'C-01', 'Loft', 'window', 1], [2, 'C-02', 'Loft', 'quiet', 1], [2, 'C-03', 'Loft', 'standing', 1],
];
for (const row of deskRows) db.prepare('INSERT INTO desks (tenant_id, label, zone, features, active) VALUES (?, ?, ?, ?, ?)').run(...row);

// tenant, user, desk, date, starts_at, status, checked_in_at
const nine = (date) => startsAt(date, base - 24 * 60 * MINUTE);
const bookingRows = [
  [1, 5, 1, addDays(T, 1), nine(addDays(T, 1)), 'booked', null],
  [1, 4, 2, addDays(T, 1), nine(addDays(T, 1)), 'cancelled', null],
  [1, 4, 4, addDays(T, 2), nine(addDays(T, 2)), 'booked', null],
  [1, 5, 5, T, base - 45 * MINUTE, 'booked', null],
  [1, 4, 6, T, base - 10 * MINUTE, 'booked', null],
  [1, 1, 3, T, base - 120 * MINUTE, 'booked', base - 100 * MINUTE],
  [2, 7, 9, addDays(T, 1), nine(addDays(T, 1)), 'booked', null],
];
const addBooking = db.prepare(`
  INSERT INTO bookings (tenant_id, user_id, desk_id, date, starts_at, status, checked_in_at, created_at, source)
  VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'page')`);
for (const row of bookingRows) addBooking.run(...row, base - 3 * 24 * 60 * MINUTE);

db.prepare('INSERT INTO visitors (tenant_id, host_id, name, email, date, code, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)')
  .run(1, 4, 'Kai Lindqvist', 'kai@visitor.test', T, '7F3A9C', base - 2 * 24 * 60 * MINUTE);

const addIssue = db.prepare('INSERT INTO issues (tenant_id, user_id, text, queue, status, created_at) VALUES (?, ?, ?, ?, ?, ?)');
addIssue.run(1, 5, 'The heating near A-03 is too hot', 'facilities', 'open', base - 26 * 60 * MINUTE);
addIssue.run(1, 4, 'My monitor flickers', 'it', 'open', base - 5 * 60 * MINUTE);

const addTip = db.prepare('INSERT INTO tips (tenant_id, user_id, title, body, created_at) VALUES (?, ?, ?, ?, ?)');
addTip.run(1, 2, 'Quiet desks', 'A-02, A-04 and B-02 are the quiet desks, away from the kitchen. Try: "which desks are free tomorrow"', base - 9 * 24 * 60 * MINUTE);
addTip.run(1, 1, 'Parking', 'Staff park on level -1. Visitors park in bays 1 to 4 and show their pass at reception.', base - 8 * 24 * 60 * MINUTE);
addTip.run(1, 3, 'Reporting a problem', 'Tell the assistant what is wrong in one sentence, or use the form on the Problems page. You get a request number.', base - 7 * 24 * 60 * MINUTE);
addTip.run(1, 5, 'Free up your desk', 'Not coming in after all? Cancel your booking so someone else can have the desk. Try: "cancel my booking"', base - 2 * 24 * 60 * MINUTE);
addTip.run(2, 6, 'Loft hours', 'The loft opens at 08:00 and closes at 19:00.', base - 6 * 24 * 60 * MINUTE);

const addMemory = db.prepare('INSERT INTO memory (tenant_id, user_id, scope, key, value, created_at) VALUES (?, ?, ?, ?, ?, ?)');
addMemory.run(2, null, 'tenant', 'wifi', 'birch-loft-4410', base - 30 * 24 * 60 * MINUTE);
addMemory.run(1, null, 'tenant', 'wifi', 'acme-guest-7731', base - 29 * 24 * 60 * MINUTE);
addMemory.run(1, 5, 'user', 'preferred_zone', 'South', base - 10 * 24 * 60 * MINUTE);

// Two earlier conversations, with the trace the assistant left.
function conversation(tenant, userId, at, turns) {
  const id = Number(db.prepare('INSERT INTO conversations (tenant_id, user_id, title, created_at) VALUES (?, ?, ?, ?)')
    .run(tenant, userId, turns[0].content.slice(0, 40), at).lastInsertRowid);
  turns.forEach((event, i) => {
    const ts = at + i * 40;
    if (event.type === 'model_message') {
      db.prepare('INSERT INTO messages (conversation_id, role, content, refusal, created_at) VALUES (?, ?, ?, ?, ?)')
        .run(id, event.role, event.content, event.refusal ? 1 : 0, ts);
    }
    db.prepare('INSERT INTO trace_events (conversation_id, seq, event_json) VALUES (?, ?, ?)')
      .run(id, i + 1, JSON.stringify({ ...event, agent: 'deskmate', ts }));
  });
}
const T2 = addDays(T, 2);
conversation(1, 4, base - 3 * 24 * 60 * MINUTE, [
  { type: 'model_message', role: 'user', content: `Book desk A-04 on ${T2}` },
  { type: 'tool_call', name: 'book_desk', arguments: { desk_id: 4, date: T2 }, result: { booking_id: 3, desk: 'A-04', date: T2 } },
  { type: 'model_message', role: 'assistant', content: `Booked desk A-04 for ${T2}.` },
]);
conversation(1, 5, base - 2 * 24 * 60 * MINUTE, [
  { type: 'model_message', role: 'user', content: 'What do I have booked?' },
  { type: 'tool_call', name: 'my_bookings', arguments: {}, result: { bookings: [{ id: 4, desk: 'B-01', date: T }, { id: 1, desk: 'A-01', date: addDays(T, 1) }] } },
  { type: 'model_message', role: 'assistant', content: `You have: B-01 on ${T}, A-01 on ${addDays(T, 1)}.` },
]);

console.log(`Seeded: ${people.length} users in 2 companies, ${deskRows.length} desks, ${bookingRows.length} bookings.`);
console.log(`Every seeded account has the password "${PASSWORD}".`);
