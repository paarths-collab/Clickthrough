const path = require('node:path');

// Settings, read once at start-up. See README.md for what each one does.
const port = Number(process.env.PORT || 4380);

module.exports = Object.freeze({
  port,
  dbFile: process.env.STOCKROOM_DB || path.join(__dirname, 'stockroom.db'),
  baseUrl: process.env.BASE_URL || `http://localhost:${port}`,
  orderTtlMinutes: Number(process.env.ORDER_TTL_MINUTES || 30),
  rateLimit: Number(process.env.RATE_LIMIT || 120),
  rateWindowMs: Number(process.env.RATE_WINDOW_MS || 60000),
  workerIntervalMs: Number(process.env.WORKER_INTERVAL_MS || 1500),
  webhookRetryBaseMs: Number(process.env.WEBHOOK_RETRY_BASE_MS || 60000),
  webhookMaxAttempts: 5,
});
