// Background worker: sends queued email, releases bookings nobody checked in for, and reminds hosts of visitors.
const { db, now, getSetting, queueMail } = require('./db');
const { today, firstName } = require('./lib');

const INTERVAL = Number(process.env.WORKER_INTERVAL_MS || 1500);

function deliver(mail) {
  // Development transport: a mail counts as sent once it is marked sent.
  // The web app lists sent mail at /dev/mail.
  db.prepare('UPDATE outbox SET sent_at = ? WHERE id = ?').run(now(), mail.id);
}

function sendQueuedMail() {
  const queued = db.prepare('SELECT * FROM outbox WHERE sent_at IS NULL ORDER BY id').all();
  for (const mail of queued) deliver(mail);
  return queued.length;
}

function releaseBooking(b) {
  db.prepare("UPDATE bookings SET status = 'released', released_at = ? WHERE id = ?").run(now(), b.id);
  queueMail(b.email, `Booking released: ${b.label}`,
    `Hi ${firstName(b.name)},\n\nYou did not check in, so desk ${b.label} on ${b.date} was released.\n`);
}

function releaseUnclaimed() {
  const started = db.prepare(`
    SELECT b.*, d.label, u.email, u.name FROM bookings b JOIN desks d ON d.id = b.desk_id JOIN users u ON u.id = b.user_id
    WHERE b.status = 'booked' AND b.checked_in_at IS NULL AND b.starts_at <= ?`).all(now());
  let released = 0;
  for (const b of started) {
    const minutes = getSetting(b.tenant_id, 'release_after_minutes');
    if (now() - b.starts_at > minutes * 60) {
      releaseBooking(b);
      released += 1;
    }
  }
  return released;
}

function markReminded(id) {
  db.prepare('UPDATE visitors SET reminded_at = ? WHERE id = ?').run(now(), id);
}

function sendReminders() {
  const due = db.prepare(`
    SELECT v.*, u.email AS host_email, u.name AS host_name FROM visitors v JOIN users u ON u.id = v.host_id
    WHERE v.date = ? AND v.reminded_at IS NULL`).all(today());
  for (const v of due) {
    queueMail(v.host_email, `Visitor today: ${v.name}`, `Hi ${firstName(v.host_name)},\n\n${v.name} is expected today.\n`);
  }
  return due.length;
}

function tick() {
  const released = releaseUnclaimed();
  const reminded = sendReminders();
  const sent = sendQueuedMail();
  if (sent || released || reminded) {
    console.log(`[worker] sent ${sent} mail, released ${released} booking(s), ${reminded} visitor reminder(s)`);
  }
}

console.log(`Deskmate worker running (every ${INTERVAL} ms)`);
setInterval(tick, INTERVAL);
