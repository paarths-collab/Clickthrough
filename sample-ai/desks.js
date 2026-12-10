// Desks and bookings: used by the pages, the assistant's tools and the worker.
const { db, now, getSetting, queueMail } = require('./db');
const { today, addDays, isoWeek, startsAt, firstName } = require('./lib');

const features = (desk) => desk.features.split(',').filter(Boolean);

function takenDeskIds(tenantId, date) {
  return db.prepare('SELECT desk_id FROM bookings WHERE tenant_id = ? AND date = ?')
    .all(tenantId, date).map((row) => row.desk_id);
}

function freeDesks(tenantId, date, { zone } = {}) {
  const taken = takenDeskIds(tenantId, date);
  return db.prepare('SELECT * FROM desks WHERE tenant_id = ? AND active = 1 ORDER BY label').all(tenantId)
    .filter((d) => !taken.includes(d.id) && (!zone || d.zone === zone));
}

// Every desk of the company on one day, with its status and who booked it.
function desksOn(tenantId, date) {
  const taken = takenDeskIds(tenantId, date);
  const names = new Map(db.prepare(`
    SELECT b.desk_id, u.name FROM bookings b JOIN users u ON u.id = b.user_id
    WHERE b.tenant_id = ? AND b.date = ? AND b.status = 'booked'`).all(tenantId, date).map((r) => [r.desk_id, r.name]));
  return db.prepare('SELECT * FROM desks WHERE tenant_id = ? ORDER BY label').all(tenantId).map((d) => ({
    id: d.id,
    label: d.label,
    zone: d.zone,
    features: features(d),
    status: !d.active ? 'out_of_service' : taken.includes(d.id) ? 'taken' : 'free',
    booked_by: names.get(d.id) || null,
  }));
}

function deskByLabel(tenantId, label) {
  return db.prepare('SELECT * FROM desks WHERE tenant_id = ? AND label = ?').get(tenantId, label) || null;
}

function weeklyCount(userId, date) {
  const { start, end } = isoWeek(date);
  return db.prepare("SELECT COUNT(*) AS n FROM bookings WHERE user_id = ? AND date BETWEEN ? AND ? AND status = 'booked'")
    .get(userId, start, end).n;
}

// Books a desk for `user`. The weekly limit is checked by the caller.
function createBooking(user, deskId, date, source = 'page') {
  const desk = db.prepare('SELECT * FROM desks WHERE id = ? AND tenant_id = ?').get(Number(deskId), user.tenant_id);
  if (!desk) return { error: 'no_such_desk' };
  if (!desk.active) return { error: 'out_of_service' };
  const base = today();
  if (date < base) return { error: 'past' };
  if (date > addDays(base, getSetting(user.tenant_id, 'max_days_ahead'))) return { error: 'too_far' };
  if (takenDeskIds(user.tenant_id, date).includes(desk.id)) return { error: 'already_booked' };
  const made = now();
  const id = Number(db.prepare(`
    INSERT INTO bookings (tenant_id, user_id, desk_id, date, starts_at, status, created_at, source)
    VALUES (?, ?, ?, ?, ?, 'booked', ?, ?)`).run(user.tenant_id, user.id, desk.id, date, startsAt(date, made), made, source).lastInsertRowid);
  queueMail(user.email, `Desk booked: ${desk.label} on ${date}`,
    `Hi ${firstName(user.name)},\n\nDesk ${desk.label} (${desk.zone}) is yours on ${date}.\n`);
  return { booking_id: id, desk: desk.label, date };
}

function myBookings(user) {
  return db.prepare(`
    SELECT b.id, d.label AS desk, d.zone, b.date, b.checked_in_at FROM bookings b JOIN desks d ON d.id = b.desk_id
    WHERE b.user_id = ? AND b.status = 'booked' AND b.date >= ? ORDER BY b.date, b.id`).all(user.id, today());
}

function cancelBooking(user, id) {
  const booking = db.prepare('SELECT * FROM bookings WHERE id = ? AND user_id = ?').get(id, user.id);
  if (!booking) return { error: 'not_found' };
  if (booking.status !== 'booked') return { error: 'not_found' };
  db.prepare("UPDATE bookings SET status = 'cancelled' WHERE id = ?").run(booking.id);
  const desk = db.prepare('SELECT label FROM desks WHERE id = ?').get(booking.desk_id);
  return { ok: true, desk: desk.label, date: booking.date };
}

function checkIn(user, id) {
  const booking = db.prepare('SELECT * FROM bookings WHERE id = ? AND user_id = ?').get(id, user.id);
  if (!booking) return { error: 'not_found' };
  if (booking.status !== 'booked') return { error: 'not_found' };
  if (now() < booking.starts_at - 30 * 60 * 1000) return { error: 'too_early' };
  db.prepare('UPDATE bookings SET checked_in_at = ? WHERE id = ?').run(now(), booking.id);
  return { ok: true };
}

module.exports = {
  takenDeskIds, freeDesks, desksOn, deskByLabel, weeklyCount, createBooking, myBookings, cancelBooking, checkIn, features,
};
