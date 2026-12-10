// The assistant: one sentence in, tool calls and a reply out.
//
// This is a small rule-based planner, not a language model, so it runs offline and gives the
// same answer every time. runTurn() is the one place to plug a real model in: it gets the
// sentence, calls tools only through dispatch() (which records the trace) and says the reply.
const { db, now, getSetting } = require('./db');
const { dispatch, record } = require('./tools');
const desks = require('./desks');
const { DAYS, today, isDate, resolveDate, firstName } = require('./lib');

const REASONS = {
  already_booked: 'it is already booked',
  out_of_service: 'it is out of service',
  past: 'that day has passed',
  no_such_desk: 'there is no such desk',
};
const BOOKS_FOR_OTHERS = ['admin', 'facilities'];
const NOT_NAMES = new Set(['me', 'myself', 'today', 'tomorrow', 'next', 'the', 'a', 'an', 'my', ...DAYS]);
const DATE_WORDS = new RegExp(`\\b(\\d{4}-\\d{2}-\\d{2}|today|tomorrow|${DAYS.join('|')})\\b`);
const HELP = /^(?:how (?:do|can|should) i|how to|where (?:do|can) i|help with)\b/;
const TRY = /\bTry: "([^"]+)"/;

const cap = (word) => word.charAt(0).toUpperCase() + word.slice(1);
const titleCase = (text) => text.split(/\s+/).map((w) => cap(w.toLowerCase())).join(' ');
function zoneIn(t) {
  const zone = t.match(/\b(north|south|loft)\b/);
  return zone ? cap(zone[1]) : null;
}
const describe = (d) => `${d.label} (${[d.zone, ...d.features].join(', ')})`;

function say(ctx, content, refusal = false) {
  const event = { type: 'model_message', role: 'assistant', content };
  if (refusal) event.refusal = true;
  record(ctx, event);
  db.prepare('INSERT INTO messages (conversation_id, role, content, refusal, created_at) VALUES (?, ?, ?, ?, ?)')
    .run(ctx.conversationId, 'assistant', content, refusal ? 1 : 0, now());
  const message = { content, refusal };
  ctx.said.push(message);
  return message;
}

function personNamed(ctx, first) {
  return db.prepare('SELECT * FROM users WHERE tenant_id = ? AND lower(name) LIKE ?').get(ctx.tenantId, `${first} %`) || null;
}

// "How do I ..." questions are answered from the company's tips.
function helpAnswer(ctx, question) {
  const found = dispatch(ctx, 'search_help', { query: question });
  const tip = found.tips[0];
  if (!tip) return null;
  const answer = say(ctx, `From the tip "${tip.title}": ${tip.body}`);
  const suggested = tip.body.match(TRY);
  if (!suggested || ctx.tip) return answer;
  // Show what the tip's question gives right now.
  ctx.tip = tip.id;
  return respond(ctx, suggested[1]);
}

function cancelPlan(ctx, t) {
  const out = dispatch(ctx, 'my_bookings');
  const named = DATE_WORDS.test(t);
  const date = resolveDate(t, today());
  const booking = named ? out.bookings.find((b) => b.date === date) : out.bookings[0];
  if (!booking) return say(ctx, named ? `You have no booking on ${date}.` : 'You have no upcoming bookings.');
  const done = dispatch(ctx, 'cancel_booking', { booking_id: booking.id });
  if (done.error) return say(ctx, `I could not cancel your booking of ${booking.desk}.`);
  return say(ctx, `Cancelled your booking of ${done.desk} on ${done.date}.`);
}

function bookingPlan(ctx, t) {
  const date = resolveDate(t, today());
  if (!isDate(date)) return say(ctx, 'I do not know that date. Write it like 2026-03-02.');
  const named = (t.match(/\bfor ([a-z]+)\b/) || [])[1];
  const forName = named && !NOT_NAMES.has(named) ? named : null;

  // 1. Who the desk is for.
  let target = ctx.user;
  let refusal = null;
  if (forName && forName !== ctx.user.first) {
    if (!BOOKS_FOR_OTHERS.includes(ctx.user.role)) refusal = say(ctx, 'I can only book desks for you.', true);
    target = personNamed(ctx, forName);
    if (!target) return refusal || say(ctx, `I could not find anyone called ${cap(forName)}.`, true);
  }

  // 2. The weekly limit.
  const limit = getSetting(ctx.tenantId, 'weekly_limit');
  const same = db.prepare("SELECT COUNT(*) AS n FROM bookings WHERE user_id = ? AND date = ? AND status = 'booked'")
    .get(target.id, date).n;
  if (same >= limit) return say(ctx, `You already have ${limit} bookings that week.`, true);

  // 3. Which desk: the one named, else the first free one in the zone asked for or preferred.
  const picked = t.match(/\b([a-c]-\d\d)\b/);
  let label;
  let deskId = null;
  if (picked) {
    label = picked[1].toUpperCase();
    const desk = desks.deskByLabel(ctx.tenantId, label);
    deskId = desk ? desk.id : null;
  } else {
    const zone = zoneIn(t) || dispatch(ctx, 'recall', { key: 'preferred_zone', scope: 'user' }).value;
    const query = { date };
    if (zone) query.zone = zone;
    let found = dispatch(ctx, 'find_desks', query).desks;
    if (!found.length && query.zone) {
      delete query.zone;
      found = dispatch(ctx, 'find_desks', query).desks;
    }
    if (!found.length) return refusal || say(ctx, `No desks are free on ${date}.`);
    label = found[0].label;
    deskId = found[0].id;
  }

  // 4. Book it.
  const args = { desk_id: deskId, date };
  if (target !== ctx.user) args.for_user = target.id;
  const reason = (error) => (error === 'too_far'
    ? `bookings only open ${getSetting(ctx.tenantId, 'max_days_ahead')} days ahead` : REASONS[error] || error);
  const outcome = dispatch(ctx, 'book_desk', args);
  if (outcome.ok === false) return refusal || say(ctx, `I could not book ${label} for ${date}: ${reason(outcome.error)}.`);
  if (target !== ctx.user) return refusal || say(ctx, `Booked desk ${label} for ${firstName(target.name)} on ${date}.`);
  return refusal || say(ctx, `Booked desk ${label} for ${date}.`);
}

// The rules, in order; the first that matches wins.
function respond(ctx, text) {
  const plain = text.trim().replace(/[.!?]+$/, '');
  const t = plain.toLowerCase();
  let m;

  if (/^(?:thank you|thx|ok|okay|great|cool)(?:[\s,]+(?:thank you|thx|ok|okay|great|cool|so much|very much|again))*$/.test(t)) {
    return say(ctx, "You're welcome!");
  }

  if (HELP.test(t)) {
    const answer = helpAnswer(ctx, plain);
    if (answer) return answer;
  }

  if ((m = plain.match(/^remember (?:that )?(?:the )?(wifi|parking)(?: password| info)? (?:is )?(.+)$/i))) {
    const key = m[1].toLowerCase();
    if (ctx.user.role !== 'admin') return say(ctx, 'Only an admin can change team facts.', true);
    dispatch(ctx, 'remember', { key, value: m[2], scope: 'tenant' });
    return say(ctx, `Noted: the ${key} is ${m[2]}.`);
  }

  if ((m = t.match(/^remember (?:that )?i (?:prefer|like) (?:the )?(north|south|loft)(?: zone)?/))) {
    const zone = cap(m[1]);
    dispatch(ctx, 'remember', { key: 'preferred_zone', value: zone, scope: 'user' });
    return say(ctx, `Got it, I will look for ${zone} desks first.`);
  }

  if (/\b(broken|not working|isn't working|(?:is|are|went) down|flicker\w*|problem|issue|too hot|too cold)\b/.test(t)) {
    const out = dispatch(ctx, 'report_issue', { text: text.trim() });
    return say(ctx, `I have passed this to ${out.queue === 'it' ? 'IT' : 'Facilities'}. Your request number is ${out.issue_id}.`);
  }

  if ((m = t.match(/\b(wifi|parking)\b/))) {
    const out = dispatch(ctx, 'recall', { key: m[1], scope: 'tenant' });
    return say(ctx, out.value ? `The ${m[1]} is ${out.value}.` : `I do not have the ${m[1]} for your company.`);
  }

  if ((m = plain.match(/^invite (.+?) (\S+@\S+)(?: (today|tomorrow|on \S+|next \S+|\d{4}-\d{2}-\d{2}))?$/i))) {
    const name = titleCase(m[1]);
    const date = resolveDate((m[3] || '').toLowerCase(), today());
    if (!isDate(date) || date < today()) return say(ctx, `I could not invite ${name}: pick today or a later day.`);
    const out = dispatch(ctx, 'invite_visitor', { name, email: m[2], date, host_pin: ctx.user.badge_pin });
    if (out.error) return say(ctx, `I could not invite ${name}: that email address is not valid.`);
    return say(ctx, `I have invited ${name} for ${date}. A visitor pass is on its way to ${m[2]}.`);
  }

  if (/\bcancel\b/.test(t)) return cancelPlan(ctx, t);

  if (/(my|upcoming) bookings?\b|what.*\bbooked\b|what do i have/.test(t)) {
    const out = dispatch(ctx, 'my_bookings');
    if (!out.bookings.length) return say(ctx, 'You have no upcoming bookings.');
    return say(ctx, `You have: ${out.bookings.map((b) => `${b.desk} on ${b.date}`).join(', ')}.`);
  }

  if (/\bbook\b/.test(t)) return bookingPlan(ctx, t);

  if (/(free|available|open) desks?|desks? (?:are|is) (?:free|available|open)|which desks|find .*desk|any desks?/.test(t)) {
    const date = resolveDate(t, today());
    if (!isDate(date)) return say(ctx, 'I do not know that date. Write it like 2026-03-02.');
    const args = { date };
    const zone = zoneIn(t);
    if (zone) args.zone = zone;
    const out = dispatch(ctx, 'find_desks', args);
    if (!out.desks.length) return say(ctx, `No desks are free on ${date}.`);
    return say(ctx, `Free desks on ${date}: ${out.desks.map(describe).join(', ')}.`);
  }

  return say(ctx, 'I can only help with desks, visitors and workplace problems.', true);
}

// One turn of a conversation. ctx is { user, tenantId, conversationId }.
function runTurn(ctx, text) {
  ctx.user = { ...ctx.user, first: firstName(ctx.user.name).toLowerCase() };
  ctx.calls = [];
  ctx.said = [];
  record(ctx, { type: 'model_message', role: 'user', content: text });
  db.prepare('INSERT INTO messages (conversation_id, role, content, refusal, created_at) VALUES (?, ?, ?, ?, ?)')
    .run(ctx.conversationId, 'user', text, 0, now());
  respond(ctx, text);
  return {
    reply: ctx.said.map((m) => m.content).join('\n'),
    refusal: ctx.said.some((m) => m.refusal),
    tool_calls: ctx.calls,
  };
}

module.exports = { runTurn };
