// Starting, seeding and stopping a benchmark app for the verify scripts, so every verifier
// waits for the app and cleans up the same way. Keep this file away from any agent being evaluated.
//
// - The port must be free before an app starts; otherwise the probes would talk to another server.
// - An app has started when /health answers and every line it prints when ready has appeared. A
//   process that exits first has failed to start.
// - "database is locked": Helpline, Stockroom and Deskmate open their database with
//   `PRAGMA journal_mode = WAL` before they set a busy timeout, so two processes opening one database
//   at the same moment (web and worker under dev.js, a seed or an MCP server beside a running app)
//   can fail at once instead of waiting. A start, seed or other process that fails with exactly that
//   error before doing anything is tried again; any other failure is reported as it is.
// - Every app runs in its own process group and stop() ends the whole group (dev.js's web and worker
//   too) and waits for its port to be free again: after each build, on an error, on Ctrl-C and at exit.
// - An MCP server over stdio (stdioServer) is started again on the same lock error, and a server that
//   stops fails the requests waiting for it instead of leaving the probe waiting.
const { spawn, spawnSync } = require('node:child_process');
const net = require('node:net');

const LOCKED = /database is locked/;
const ATTEMPTS = 4;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const sleepSync = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
const running = new Set();
// Every retry is reported on stderr, so a run that needed one says so.
const note = (what, attempt) => console.error(`note: ${what} hit "database is locked"; trying again (attempt ${attempt + 1})`);

// True when nothing listens on port.
function portFree(port) {
  return new Promise((resolve) => {
    const server = net.createServer();
    server.once('error', () => resolve(false));
    server.listen(Number(port), () => server.close(() => resolve(true)));
  });
}

async function waitPortFree(port, ms) {
  for (const end = Date.now() + ms; ; await sleep(100)) {
    if (await portFree(port)) return true;
    if (Date.now() > end) return false;
  }
}

// spawnSync that tries again while the process fails with "database is locked".
function runSync(command, args, options, what = command) {
  for (let attempt = 1; ; attempt += 1) {
    const out = spawnSync(command, args, options);
    if (out.status === 0) return out;
    const text = `${out.stderr || ''}${out.stdout || ''}`;
    if (!LOCKED.test(text) || attempt >= ATTEMPTS) throw new Error(`${what} failed: ${text}`);
    note(what, attempt);
    sleepSync(150 * attempt);
  }
}

function alive(pid) {
  try { process.kill(-pid, 0); return true; } catch { return false; }
}

function signalGroup(pid, signal) {
  try { process.kill(-pid, signal); } catch { /* already gone */ }
}

class App {
  constructor(command, args, options, port) {
    this.port = port;
    this.log = '';
    this.child = spawn(command, args, { ...options, detached: true });
    this.exited = new Promise((resolve) => this.child.once('exit', resolve));
    this.child.stdout.on('data', (d) => this.output(d));
    this.child.stderr.on('data', (d) => this.output(d));
    this.listener = null;
    running.add(this);
  }

  output(chunk) {
    this.log += chunk;
    if (this.listener) this.listener(chunk);
  }

  get stopped() {
    return this.child.exitCode !== null || this.child.signalCode !== null;
  }

  // Ends the process and everything it started, then waits for its port to be free.
  async stop() {
    if (!running.delete(this)) return;
    const pid = this.child.pid;
    signalGroup(pid, 'SIGTERM');
    await Promise.race([this.exited, sleep(3000)]);
    for (let i = 0; i < 20 && alive(pid); i += 1) await sleep(100);
    if (alive(pid)) signalGroup(pid, 'SIGKILL');
    if (this.port && !(await waitPortFree(this.port, 5000))) {
      throw new Error(`port ${this.port} is still in use after the app was stopped`);
    }
  }
}

async function ready(app, { port, health, lines, timeoutMs }) {
  const end = Date.now() + timeoutMs;
  let up = !port;
  while (Date.now() < end && !app.stopped) {
    if (!up) {
      try { up = (await fetch(`http://localhost:${port}${health}`)).ok; } catch { /* not up yet */ }
    }
    if (up && lines.every((line) => line.test(app.log))) return true;
    await sleep(100);
  }
  return false;
}

// Starts `command args` and resolves to an App once it is ready. Options: env, cwd, port (checked
// free first; null for a process without one), health (default /health), ready (log lines that must
// appear), name (for messages), timeoutMs (per attempt), portWaitMs (how long a busy port may take to
// come free), onOutput (called with every chunk the started app prints, beginning with what it
// printed while starting; a failed attempt's output is not passed on).
async function start(command, args, {
  env, cwd, port = null, health = '/health', ready: lines = [], name = 'the app', onOutput = null, timeoutMs = 10000,
  portWaitMs = 2000,
} = {}) {
  const tries = [];
  for (let attempt = 1; ; attempt += 1) {
    if (port && !(await waitPortFree(port, portWaitMs))) {
      throw new Error(`port ${port} is already in use; stop what listens there or set VERIFY_PORT`);
    }
    const app = new App(command, args, { env, cwd }, port);
    const ok = await ready(app, { port, health, lines, timeoutMs });
    if (ok && !app.stopped) {
      if (onOutput) {
        onOutput(app.log);
        app.listener = onOutput;
      }
      return app;
    }
    await app.stop();
    tries.push(app.log);
    if (!LOCKED.test(app.log) || attempt >= ATTEMPTS) {
      throw new Error(`${name} did not start (attempt ${attempt}):\n${tries.join('\n---\n')}`);
    }
    note(`${name} start`, attempt);
    await sleep(150 * attempt);
  }
}

// A JSON-RPC server over stdio (an MCP server): { rpc(method, params), close() }. A server that stops
// before it answers anything because it failed opening the database ("database is locked") is
// started again and given the same requests; any other stop fails the waiting requests with what it
// printed, so a probe never waits for ever.
function stdioServer(command, args, options = {}) {
  const waiting = new Map();
  let next = 0;
  let answered = false;
  let starts = 0;
  let child;
  const launch = () => {
    starts += 1;
    let buffer = '';
    let errors = '';
    child = spawn(command, args, options);
    child.stdin.on('error', () => {});
    child.stderr.on('data', (d) => { errors += d; });
    child.stdout.on('data', (chunk) => {
      buffer += chunk;
      let at;
      while ((at = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, at);
        buffer = buffer.slice(at + 1);
        if (!line.trim()) continue;
        const message = JSON.parse(line);
        answered = true;
        const entry = waiting.get(message.id);
        if (entry) { waiting.delete(message.id); entry.resolve(message); }
      }
    });
    child.once('exit', () => {
      if (!waiting.size) return;
      if (!answered && LOCKED.test(errors) && starts < ATTEMPTS) {
        note('the stdio server', starts);
        setTimeout(() => {
          launch();
          for (const entry of waiting.values()) child.stdin.write(entry.line);
        }, 150 * starts);
        return;
      }
      for (const entry of waiting.values()) entry.reject(new Error(`the server stopped: ${errors.trim()}`));
      waiting.clear();
    });
  };
  launch();
  return {
    rpc: (method, params) => new Promise((resolve, reject) => {
      next += 1;
      const line = `${JSON.stringify({ jsonrpc: '2.0', id: next, method, params })}\n`;
      waiting.set(next, { resolve, reject, line });
      child.stdin.write(line);
    }),
    close: () => { waiting.clear(); child.kill(); },
  };
}

// A probe's error in one line, with the network cause a bare "fetch failed" leaves out.
function failure(err) {
  const cause = err && err.cause ? ` (${err.cause.code || err.cause.message})` : '';
  return `${String(err && err.message).split('\n')[0]}${cause}`;
}

async function stopAll() {
  for (const app of [...running]) await app.stop().catch(() => {});
}

// Ctrl-C or a kill: stop every app, run the verifier's own cleanup, exit 130. At any exit, end
// every process group still running, so nothing outlives the verifier.
function onInterrupt(cleanup) {
  for (const signal of ['SIGINT', 'SIGTERM']) {
    process.once(signal, async () => {
      await stopAll();
      try { cleanup(); } catch { /* best effort */ }
      process.exit(130);
    });
  }
}
process.on('exit', () => {
  for (const app of running) signalGroup(app.child.pid, 'SIGKILL');
});

module.exports = { LOCKED, ATTEMPTS, portFree, waitPortFree, runSync, start, stdioServer, stopAll, onInterrupt, sleep, failure };
