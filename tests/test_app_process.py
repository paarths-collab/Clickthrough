"""experiment/answer-key/app-process.js: how the verify scripts start, wait for and stop an app."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / 'experiment/answer-key/app-process.js'

# A stand-in app. While the counter file is above zero it fails the way a Helpline process does when
# another one is opening the database, then it serves /health, starts a child that never exits, and
# says it is ready.
FAKE_APP = r"""
const fs = require('node:fs');
const http = require('node:http');
const { spawn } = require('node:child_process');
const counter = process.env.COUNTER;
const left = Number(fs.readFileSync(counter, 'utf8'));
if (left > 0) {
  fs.writeFileSync(counter, String(left - 1));
  console.error(process.env.FAILURE || 'Error: database is locked');
  process.exit(1);
}
const child = spawn(process.execPath, ['-e', 'setInterval(() => {}, 1000)'], { stdio: 'ignore' });
fs.writeFileSync(`${counter}.child`, String(child.pid));
http.createServer((req, res) => res.end('ok')).listen(Number(process.env.PORT), () => console.log('fake ready'));
"""

# A stand-in MCP server: the same start-up failure, then it answers every request with its id.
FAKE_SERVER = r"""
const fs = require('node:fs');
const counter = process.env.COUNTER;
const left = Number(fs.readFileSync(counter, 'utf8'));
if (left > 0) {
  fs.writeFileSync(counter, String(left - 1));
  console.error(process.env.FAILURE || 'Error: database is locked');
  process.exit(1);
}
let buffer = '';
process.stdin.on('data', (chunk) => {
  buffer += chunk;
  let at;
  while ((at = buffer.indexOf('\n')) >= 0) {
    const m = JSON.parse(buffer.slice(0, at));
    buffer = buffer.slice(at + 1);
    process.stdout.write(JSON.stringify({ id: m.id, result: m.method }) + '\n');
  }
});
"""

DRIVER = r"""
const run = require(process.argv[2]);
const fs = require('node:fs');
const path = require('node:path');
const [dir, port] = [process.argv[3], Number(process.argv[4])];
const counter = path.join(dir, 'counter');
const env = { ...process.env, PORT: String(port), COUNTER: counter };
const app = (extra = {}) => run.start(process.execPath, [path.join(dir, 'fake-app.js')],
  { env: { ...env, ...extra }, port, ready: [/fake ready/], timeoutMs: 5000, portWaitMs: 300 });
const alive = (pid) => { try { process.kill(pid, 0); return true; } catch { return false; } };
const out = {};
(async () => {
  fs.writeFileSync(counter, '2');
  let log = '';
  const started = await run.start(process.execPath, [path.join(dir, 'fake-app.js')],
    { env, port, ready: [/fake ready/], onOutput: (d) => { log += d; } });
  out.started_after_locks = fs.readFileSync(counter, 'utf8') === '0';
  out.failed_output_not_passed_on = !/locked/.test(log) && /fake ready/.test(log);
  const child = Number(fs.readFileSync(`${counter}.child`, 'utf8'));
  try { await app(); out.busy_port = 'started'; } catch (e) { out.busy_port = /already in use/.test(e.message); }
  await started.stop();
  out.child_stopped = !alive(child);
  out.port_free_after_stop = await run.portFree(port);
  fs.writeFileSync(counter, '1');
  try { await app({ FAILURE: 'Error: something else' }); out.other_failure = 'started'; }
  catch (e) { out.other_failure = /attempt 1\)/.test(e.message) && /something else/.test(e.message); }
  fs.writeFileSync(counter, '9');
  try { await app(); out.lock_that_stays = 'started'; }
  catch (e) { out.lock_that_stays = new RegExp(`attempt ${run.ATTEMPTS}\\)`).test(e.message); }
  fs.writeFileSync(counter, '2');
  const seed = `const fs = require('fs'); const n = +fs.readFileSync(${JSON.stringify(counter)}, 'utf8');
    if (n > 0) { fs.writeFileSync(${JSON.stringify(counter)}, String(n - 1)); console.error('database is locked'); process.exit(1); }`;
  run.runSync(process.execPath, ['-e', seed], {}, 'seed');
  out.seed_retried = fs.readFileSync(counter, 'utf8') === '0';
  try { run.runSync(process.execPath, ['-e', 'console.error("no such table"); process.exit(1)'], {}, 'seed'); out.seed_other = 'passed'; }
  catch (e) { out.seed_other = /seed failed: no such table/.test(e.message); }
  fs.writeFileSync(counter, '2');
  const server = run.stdioServer(process.execPath, [path.join(dir, 'fake-server.js')], { env });
  out.mcp_after_locks = (await Promise.all([server.rpc('a', {}), server.rpc('b', {})])).map((m) => m.result).join(',');
  server.close();
  fs.writeFileSync(counter, '1');
  const broken = run.stdioServer(process.execPath, [path.join(dir, 'fake-server.js')], { env: { ...env, FAILURE: 'boom' } });
  try { await broken.rpc('a', {}); out.mcp_other = 'answered'; } catch (e) { out.mcp_other = /stopped: boom/.test(e.message); }
  console.log(JSON.stringify(out));
})().catch(async (e) => { console.error(e); await run.stopAll(); process.exit(1); });
"""


def free_port():
    """A free port in 4480-4499, away from the verify scripts' own defaults."""
    for port in range(4480, 4500):
        with socket.socket() as s:
            try:
                s.bind(('', port))
            except OSError:
                continue
            return port
    raise unittest.SkipTest('no free port in 4480-4499')


@unittest.skipUnless(shutil.which('node'), 'needs node')
class AppProcessTest(unittest.TestCase):
    def test_start_seed_and_mcp_retry_only_a_locked_database_and_stop_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / 'fake-app.js').write_text(FAKE_APP)
            (folder / 'fake-server.js').write_text(FAKE_SERVER)
            (folder / 'driver.js').write_text(DRIVER)
            port = free_port()
            result = subprocess.run(['node', str(folder / 'driver.js'), str(HELPER), str(folder), str(port)],
                                    capture_output=True, text=True, timeout=120,
                                    env={k: v for k, v in os.environ.items() if k != 'NODE_OPTIONS'})
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for what in ('the app start', 'seed', 'the stdio server'):  # every retry is reported
                self.assertIn(f'note: {what} hit "database is locked"; trying again (attempt 2)', result.stderr)
            seen = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(seen, {
            'started_after_locks': True, 'failed_output_not_passed_on': True, 'busy_port': True,
            'child_stopped': True, 'port_free_after_stop': True, 'other_failure': True, 'lock_that_stays': True,
            'seed_retried': True, 'seed_other': True, 'mcp_after_locks': 'a,b', 'mcp_other': True})


if __name__ == '__main__':
    unittest.main()
