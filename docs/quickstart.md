# Run your first browser check

This workflow runs configured browser journeys and produces private HTML evidence.
It complements the full Clickthrough audit: a passing quick check is **not** a
whole-product READY verdict. It requires Python 3.10+.

## Try the reproducible demo

From this repository:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-browser.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python examples/quickstart/verify_demo.py
```

The demo deliberately contains three defects: a note disappears on reload,
another user sees a private note, and a mobile overlay obstructs Save. The script
runs the broken and corrected versions through identical checks and prints the
HTML report directory. Expected result: three failures, then three passes.
These are synthetic fixtures, not evidence of performance on arbitrary projects.
The demo uses a query-string persona to illustrate isolation; this is not a real
authentication implementation. It runs trusted demo code locally, without OS
network isolation, and does not modify an existing application.

## Configure your application

After installing the pack, use your browser-enabled Python environment:

```bash
python .clickthrough/bin/ct.py init
# Edit clickthrough.json to match your app and agreed expected behavior.
python .clickthrough/bin/ct.py check --mode local
```

`init` refuses to overwrite a file. Configure `start` as an argument array,
`base_url` as an unused `http://127.0.0.1:PORT`, and a `/health` endpoint returning
200. The runner starts a fresh process, rejects an occupied port, and terminates
the process group afterward. Use `CT_DATA_DIR` for disposable runtime storage.
The app receives a minimal environment, without inherited API/database credentials.
Local mode still has host filesystem/network access: use only trusted code.

Each flow has a unique `id`, a `title`, an optional `viewport`, and `steps`:

| Action | Fields | What it does |
|---|---|---|
| `goto` | `path` | Open a path on the configured app |
| `fill` | `selector`, `value` | Enter text |
| `click` | `selector` | Activate a control |
| `reload` | none | Reload the page |
| `text` | `selector`, `value` | Assert exact text with bounded waiting |
| `count` | `selector`, integer `value` | Assert matching element count |
| `usable` | `selector` | Check visibility, stability and pointer actionability without clicking |

Every flow must contain an assertion. Each gets a fresh browser context. Your app
must isolate its test data: browser isolation does not reset a database. Browser
errors and HTTP errors fail the flow in this first version; expected-error policy
is not yet configurable. Screenshots are saved after each completed step and on
failure, with video, trace and error events. `usable` detects obstruction; it is
not a general visual-AI or accessibility audit. Inspect screenshots yourself.

## Container execution

Build the browser image once from the Clickthrough repo:

```bash
docker build -f sandbox/Dockerfile -t clickthrough-browser:1.58.0 .
CT_DEMO_MODE=docker python examples/quickstart/verify_demo.py
```

`check` defaults to Docker. Add `sandbox_files` to your config: an explicit list
of project-relative files needed to run the app. Only those files and the config
are copied into the read-only project snapshot. Do not include secrets. Package
application dependencies in a reviewed custom image and use `--image NAME`.

The container has no network, no capabilities, no host credentials or Docker
socket, a read-only root/project, writable temporary/evidence directories and
CPU/memory/process limits. Browser and application communicate over container
loopback. No ports are published. Docker must already be running; failure never
falls back to local execution. This container setup is for trusted application
checks, not a hardened service for arbitrary hostile submitted code. A full run
has a 10-minute container timeout. Local runs use per-action and boot timeouts.

## Read and compare results

```bash
python .clickthrough/bin/ct.py check --mode local --output .clickthrough/runs/check-2 \
  --compare .clickthrough/runs/check-1/summary.json
python .clickthrough/bin/ct.py verify --output .clickthrough/runs/check-2
python -m playwright show-trace .clickthrough/runs/check-2/F001/trace.zip
```

Open `report.html` in the output folder. It includes steps, failures, evidence
links and pass/fail changes. Removed flows stay visible. Comparisons are status
comparisons, not proof that changed requirements or environments are equivalent.
Use `--flow F001` to rerun one selected journey; the report records selected and
configured counts. Reports also bind the configuration and explicitly declared
`sandbox_files` to hashes; this is not a fingerprint of undeclared project files.
Exit codes: 0 all configured checks pass; 1 observed flow failure; 2 infrastructure
error. Output folders must be empty, so reruns never erase earlier evidence.

`verify` rejects incomplete/failed runs, missing evidence types and artifact hash
mismatches. Hashes detect drift, not fabricated assertions or a rewritten summary.
Raw screenshots/traces/video/logs can contain sensitive information. Keep the run
folder private and ignored; never publish it automatically. Redaction/retention
for binary artifacts and independent AI reviewers are not provided by this CLI.

## Protect reviewed tests

```bash
python scripts/ct-guard.py --base BASE_COMMIT \
  --path clickthrough-tests --path .github/workflows --path clickthrough.json
```

Any modification to protected paths requires independent review, including
legitimate edits. Run the guard from a trusted base checkout in protected CI,
with base SHA and protected paths controlled outside the candidate change. A
script or workflow the coding agent can replace is not an enforcement boundary.
The guard deliberately does not guess whether an assertion rewrite is harmless.
Use the existing `ct-check.py --require-ready` for the complete audit verdict.
