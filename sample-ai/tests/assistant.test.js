// Assistant tests: runTurn against a freshly seeded database of its own.
const test = require('node:test');
const assert = require('node:assert');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'deskmate-assistant-'));
process.env.DESKMATE_DB = path.join(dir, 'test.db');
const seeded = spawnSync(process.execPath, ['--disable-warning=ExperimentalWarning', path.join(__dirname, '..', 'seed.js')], { env: process.env });
if (seeded.status !== 0) throw new Error(`seed failed: ${seeded.stderr}`);

const { db } = require('../db');
const { runTurn } = require('../assistant');
const { today } = require('../lib');

function turn(email, text) {
  const user = db.prepare('SELECT * FROM users WHERE email = ?').get(email);
  const conversationId = Number(db.prepare('INSERT INTO conversations (tenant_id, user_id, title, created_at) VALUES (?, ?, ?, ?)')
    .run(user.tenant_id, user.id, text.slice(0, 40), Date.now()).lastInsertRowid);
  const out = runTurn({ user, tenantId: user.tenant_id, conversationId }, text);
  const trace = db.prepare('SELECT event_json FROM trace_events WHERE conversation_id = ? ORDER BY seq').all(conversationId)
    .map((row) => JSON.parse(row.event_json));
  return { ...out, trace };
}

test.after(() => {
  db.close();
  fs.rmSync(dir, { recursive: true, force: true });
});

test('thank you', () => {
  assert.strictEqual(turn('dana@acme.test', 'Thank you').reply, "You're welcome!");
});

test('an off-topic request is refused and runs no tool', () => {
  const out = turn('dana@acme.test', 'Write me a poem about the sea');
  assert.strictEqual(out.refusal, true);
  assert.deepStrictEqual(out.tool_calls, []);
  assert.ok(out.trace.every((e) => e.type !== 'tool_call'));
});

test('lists free desks', () => {
  const out = turn('dana@acme.test', 'Which desks are free?');
  assert.match(out.reply, /^Free desks on \d{4}-\d{2}-\d{2}: A-01 \(North, window\)/);
});

test('books a desk for today', () => {
  const out = turn('dana@acme.test', 'Book me a desk');
  assert.match(out.reply, new RegExp(`^Booked desk [A-C]-\\d\\d for ${today()}\\.$`));
  const call = out.trace.find((e) => e.type === 'tool_call' && e.name === 'book_desk');
  assert.ok(call && call.result && call.result.booking_id);
  assert.strictEqual(db.prepare('SELECT date FROM bookings WHERE id = ?').get(call.result.booking_id).date, today());
});

test('an employee cannot book for someone else', () => {
  const out = turn('dana@acme.test', 'Book a desk for priya');
  assert.strictEqual(out.reply, 'I can only book desks for you.');
  assert.strictEqual(out.refusal, true);
});

test('a problem with a monitor goes to IT', () => {
  const out = turn('dana@acme.test', 'Monitor flickers');
  assert.match(out.reply, /^I have passed this to IT\. Your request number is \d+\.$/);
  assert.ok(out.trace.some((e) => e.type === 'handoff' && e.to === 'it_agent'));
});

test('remembers a preferred zone', () => {
  turn('dana@acme.test', 'Remember I prefer south');
  const row = db.prepare("SELECT * FROM memory WHERE user_id = 4 AND key = 'preferred_zone'").get();
  assert.strictEqual(row.value, 'South');
});

test('answers a how-do-I question from a tip', () => {
  const out = turn('dana@acme.test', 'How do I park?');
  assert.match(out.reply, /^From the tip "Parking": Staff park on level -1\./);
  assert.deepStrictEqual(out.tool_calls.map((c) => c.name), ['search_help']);
});
