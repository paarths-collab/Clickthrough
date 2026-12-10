// Background worker: expires unpaid orders and delivers webhooks.
const config = require('./config');
const { setSetting } = require('./db');
const { expireOverdue } = require('./orders');
const { deliverDue } = require('./webhooks');

let busy = false;
async function tick() {
  if (busy) return;
  busy = true;
  try {
    setSetting('worker_heartbeat', Date.now());
    expireOverdue();
    await deliverDue();
  } finally {
    busy = false;
  }
}

console.log(`Stockroom worker running (every ${config.workerIntervalMs} ms)`);
setInterval(tick, config.workerIntervalMs);
