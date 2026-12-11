# Isolating the test command

By default `ct.py run` starts a flow's test with the whole shell environment,
your user's files and full network access. An `isolation:` block on a target in
`.clickthrough/flows.yaml` narrows that for the **test command only**. It
applies to every run on that target, including runs started by `ct-parallel.py`,
`ct-repeat.py` and `ct-run-all.py`.

There are two levels:

- `env-only` (any OS) narrows the environment variables. It does **not** hide
  files: with `env-only` a test can still read `~/.aws/credentials`, a `.env`
  file in the project or anything else your user can read, and it can still use
  the network. It is a hygiene filter, not a secret boundary: it keeps
  variables out of what a test reads by accident, not from a test that looks.
  On Linux the withheld variables stay readable from the parent `ct.py`
  process through `/proc/<ppid>/environ`, and `ps eww` prints them.
- `sandbox-exec` (macOS only) also hides your home folder, limits writes and
  the network, and denies the keychain, clipboard and app-launch services. It is
  checked before every test, and the run is refused when the check cannot show
  each of these.

Real confinement exists only through macOS `sandbox-exec`. Linux gets only
`env-only` for now. Docker and `bwrap` mechanisms are not
built, and neither are memory or CPU limits for `ct.py run` (see
[parallel runs](parallel.md#resource-limits)).

## The block

```yaml
targets:
  - name: local
    url: http://127.0.0.1:3000
    data: writable-test
    confirmed_by: "human, in chat, <date>"
    isolation:
      env: [CT_OWNER_EMAIL, CT_OWNER_PASSWORD]   # required; [] for none
      mechanism: sandbox-exec    # env-only (default) | sandbox-exec | auto
      network: loopback          # loopback | none | unrestricted (sandbox-exec only, required)
      read: [~/.nvm]             # folders under HOME the test may read
      write: []                  # extra writable folders outside the project
      hide: [.env]               # project paths the test may not read
```

- `env` is required: there is no default, so the reviewed file says exactly
  which variables the test gets. Names only, never values. Names that load
  other code before the test (`NODE_OPTIONS`, `PYTHONPATH`, `LD_PRELOAD`,
  `DYLD_INSERT_LIBRARIES` and the rest of the list in `ct_core.py`) are refused.
- `auto` means `sandbox-exec` on macOS. On any other OS it refuses and says so.
  It never falls back to a weaker mechanism.
- `read`, `write` and `hide` are checked before anything runs. Refused: a
  `read` or `write` path that does not exist, HOME itself or a folder holding
  it, anything under `~/.docker` or named `docker.sock`, a path that holds or
  is inside one of the credential paths below (so `~/Library` and
  `~/Library/Application Support` are refused; name a narrower folder such as
  `~/Library/Caches/ms-playwright`), and a `write` path inside the project
  (writes there would change the product the receipt hashes). A `hide` path
  may be absent; it is checked only when it exists.
- Unknown keys, `mechanism: docker` or `bwrap`, `limits` and `image` are
  refused with the reason.

A bad block refuses the run before any probe or test starts, and no attempt
folder is created.

## What the test gets

With either mechanism the test gets only `PATH HOME USER LANG LC_ALL TMPDIR
TERM` (the list `ct-env` gives the stack), the names in `env` that are set, and
the runner's `CT_ASSERTIONS_FILE CT_EVIDENCE_DIR CT_RECORD CT_FLOW_ID CT_TARGET
CT_BASE_URL` and `PYTHONPYCACHEPREFIX` (an empty bytecode cache of the run's
own; under `sandbox-exec` it is inside the private `TMPDIR`). macOS and Python may add `__CF_USER_TEXT_ENCODING` and
`LC_CTYPE` inside the process.

Under `sandbox-exec` the test also runs under a profile written for this
attempt. A copy is kept as `isolation.sb` in its evidence folder; the check and
the test are given the profile text itself (`sandbox-exec -p`), not that file,
so a later change to the file does not change what they run under. The profile holds this
machine's absolute paths, such as your home folder; `.clickthrough/runs/` is
git-ignored, so check it before you share an evidence folder.

| Area | What the profile does |
|---|---|
| Files | HOME (both `$HOME` and your account's home folder) and this user's temporary folders under `/private/var/folders` cannot be read, except `read:` paths. The folder is the one macOS names (`getconf DARWIN_USER_TEMP_DIR`), not `TMPDIR`. If macOS does not name it, it is not hidden, and the record says so under `not_isolated`. The project can be read, **including untracked files such as `.env`**, except `hide:` paths. Other places such as `/etc`, `/opt` and `/tmp` can still be read. |
| Writes | Only the attempt's evidence folder (`CT_EVIDENCE_DIR`), a private `TMPDIR` made for this attempt and removed after it, `write:` paths, and `/dev/null`, `/dev/zero`, ttys and `/dev/fd`. The project cannot be written. |
| Network | `loopback`: connections only to this machine. `none`: no outbound connections, this machine included. `unrestricted`: not isolated, **including Unix sockets**: a test can reach SSH, GPG and password-manager agents and Docker's socket even though variables such as `SSH_AUTH_SOCK` are withheld. Under `loopback` and `none` connecting to a Unix socket is denied (`EPERM`); this is shown by the test suite on macOS, not by the check before each test. |
| macOS services | Lookups of `com.apple.SecurityServer` and `com.apple.securityd` (keychain), `com.apple.pasteboard.1` (clipboard), `com.apple.coreservices.launchservicesd` and every `com.apple.lsd.*` name (opening apps and URLs, which is what `open` uses) and `com.apple.coreservices.appleevents` are denied. |

Use `loopback` for a local target. `loopback` with a target URL on another
host is refused: the test could not reach it. For a remote staging target use
`unrestricted`; files and environment are still isolated, but Unix sockets are
not, so SSH, GPG and password-manager agents on this machine can be reached.

## The check before each test

Before each test, after the attempt folder and its profile are written, the
runner runs a small Python check (`python3 -I -S`, the interpreter running
`ct.py`) under **the same profile text and the same environment**. The run is
refused, the profile and the empty attempt folder are removed, and nothing
else runs unless the check shows all of these:

1. Each credential path that exists on the host (`~/.ssh ~/.aws ~/.config/gh
   ~/.netrc ~/.docker/config.json ~/.kube ~/.gnupg ~/.npmrc ~/.pypirc
   ~/.git-credentials ~/Library/Keychains ~/Library/Cookies ~/Library/Safari`
   and the Chrome, Firefox, Edge, Brave and Arc folders under
   `~/Library/Application Support`), one more top-level entry of HOME (recorded as "one
   other HOME entry", not by name), the user temporary folder and each existing `hide:` path give `EPERM` when opened or listed.
2. The environment inside is exactly the one built (plus the two names macOS
   and Python add).
3. For `loopback` and `none`: a connect to `192.0.2.1` (a test address that is
   never routed) fails with `EPERM`. A timeout or "no route" is **not** a pass:
   a machine without a route answers the same way, so the run is refused with
   "cannot tell whether the network is isolated here". For `loopback` a connect
   to the target's port must not be denied (refused, because nothing listens,
   is fine); for `none` it must be denied.
4. For each of keychain, clipboard, opening apps and AppleEvents, at least one
   service name is found outside the sandbox and refused inside with 1100 (not
   privileged). Any other failure, such as 1102 (unknown service), shows
   nothing. A name this macOS does not have is listed under
   `service_names_not_present`, not as denied. No listed name may be reachable
   inside. `security list-keychains` and `pbpaste` must not succeed (exit 0);
   a missing command or one that cannot start also counts, and the record
   lists each answer under `commands_failed` (their output is discarded). Asking LaunchServices which app opens `https` links
   (a read-only question; nothing is opened) must be answered outside and
   refused inside, which shows `open` cannot start apps or URLs from the test.
5. A write into the project fails; writes into the evidence folder and the
   private `TMPDIR` succeed.

The interpreter the check runs is made readable when it lives under HOME; the
record lists that under `read_added_for_check`.

What this shows: **this sandbox profile was checked before the test**, by a
Python check run under it. The test itself is not checked; it runs under the
profile text that was checked, whose SHA-256 is in the receipt. Paths that
would put a quote, backslash or control character into the profile, including
a `read:`, `write:` or `hide:` link that resolves to such a name, are refused
before anything runs.

## The receipt record

Names, counts, HOME-relative paths and a hash; never a value.

```json
"isolation": {"mechanism": "sandbox-exec", "network": "loopback",
  "env_passed": ["CT_OWNER_EMAIL"], "env_unset": [], "env_withheld_count": 41,
  "files": "home and this user's temporary folders hidden except read:; project readable (including untracked files such as .env, except hide:); project not writable",
  "read": ["~/.nvm"], "read_added_for_check": ["~/.local/share/uv/python/..."], "write": [], "hide": [".env"],
  "profile_sha256": "...",
  "verified": {"statement": "this sandbox profile was checked by a python3 check run under it before the test; the test itself was not checked",
               "paths_denied": ["~/.ssh", "one other HOME entry", "user temporary folder", "hide: .env"], "outside_connect": "denied (EPERM)",
               "loopback_connect": "not denied (ECONNREFUSED: nothing listening)", "services_denied": ["AppleEvents", "clipboard", "keychain", "opening apps and URLs"],
               "launch_services": "asking LaunchServices which app opens https links: answered outside, refused inside",
               "service_names_denied": ["com.apple.SecurityServer", "..."], "service_names_not_present": ["com.apple.securityd"],
               "commands_failed": {"keychain": 1, "clipboard": 1}, "writes": "project denied; evidence folder and TMPDIR writable"},
  "not_isolated": ["services on this machine reachable over loopback", "..."]}
```

With `env-only` the record says `"files": "not isolated"` and
`"network": "not isolated"`. A target without `isolation:` writes no record.

The gate (`ct-check.py`) reads this record as it reads every other field: it
does not change any verdict. Isolation never turns a failure into a pass, and
its absence never blocks READY. A failing test under isolation is recorded as a
failure like any other.

One gate input is deliberately unchanged: when the shell `ct.py run` was
started in sets a code-loading variable such as `NODE_OPTIONS`, the receipt
still records `binding_problem` and the pass does not count, even though an
isolated test never receives that variable.

## The protection is as strong as review of flows.yaml

Isolation lives in `flows.yaml`. There is no command-line switch to turn it
off, but an agent that can edit `flows.yaml` can delete or widen the block, and
the next run is then not isolated. Only a person reviewing `flows.yaml`, or
`ct-guard.py` run from a trusted base in CI with `flows.yaml` among its
protected paths, will notice. The receipt shows whether a run was isolated.

## Recipes

These were tried on macOS 27.2.1 with the sample app (`sample-app/`) started
on the host at `http://127.0.0.1:4173`, each test run through `ct.py run`:

- the sample app's own unit tests (`node --test tests/`), Node installed under
  HOME: passed under `sandbox-exec` with `network: loopback` and the Node
  install folder in `read:`;
- a Python Playwright test that opens the sample app in Chromium and takes a
  screenshot into `CT_EVIDENCE_DIR`: passed, with the Python environment's
  folders (here `~/.cache/uv` and `~/.local/share/uv`) and
  `~/Library/Caches/ms-playwright` in `read:`;
- a pytest run with `-p no:cacheprovider`: passed;
- the same three under `env-only` with `env: []`: all passed; none needed an
  extra variable.

Toolchains under HOME need their folders in `read:`: for example `~/.nvm`
(nvm), `~/.volta`, `~/.pyenv`, `~/.local/share/uv` and `~/.cache/uv` (uv), or a
virtual environment's folder. A browser test needs the browser folder,
`~/Library/Caches/ms-playwright` by default on macOS.

Variables a test commonly needs and must be listed in `env`, when your setup
uses them: `PLAYWRIGHT_BROWSERS_PATH` (browsers in another place), `NVM_DIR`,
`SSL_CERT_FILE` and `NODE_EXTRA_CA_CERTS` (a company certificate),
`HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY`, `CI`, and the target's own test
accounts (`CT_OWNER_EMAIL`, ...).

Runners that write into the project fail or warn under `sandbox-exec`,
because the project is not writable:

- pytest: pass `-p no:cacheprovider` (or `-o cache_dir=$TMPDIR/pytest-cache`).
  Python's bytecode goes to the run's own cache, not to `__pycache__`.
- Playwright Test (Node) writes `test-results/` by default: set `outputDir` in
  `playwright.config` to a folder under `process.env.CT_EVIDENCE_DIR` or
  `process.env.TMPDIR`. Not tried here.
- Node tools that cache under `node_modules/.cache`: point their cache at
  `TMPDIR`. Not tried here.
- `ct.py check` (the quick check) writes its result folder under
  `.clickthrough/runs/` unless given `--output`. It was not run under
  `sandbox-exec` here; under `env-only` it needs `PLAYWRIGHT_BROWSERS_PATH`
  listed if you set it.

## What it does not do

- It is not a defence against code built to escape a sandbox (kernel or
  sandbox-exec exploits). It keeps ordinary and agent-written test code away
  from your credentials and the wider network.
- `sandbox-exec` is deprecated by Apple and its profile language is not
  documented. It still ships (checked on macOS 27.2.1); the check runs before
  every test for that reason.
- `loopback` means anything listening on this machine, including local
  databases, proxies and SSH tunnels, not only the app.
- Files outside HOME and the user temporary folders (`/etc`, `/opt`, `/tmp`,
  `/Applications`) stay readable. So do the command lines of your other
  processes. Only the macOS services listed above are denied; other
  services reached by message are not.
- With `network: unrestricted`, Unix-socket agents (SSH, GPG, password
  managers) on this machine can be reached; the record lists this under
  `not_isolated`.
- The app `ct-env` boots, `run.seed` and `run.reset`, and outcome probes still
  run on the host with `ct-env`'s minimal environment and full network.
- It does not stop a test from writing to a remote target it can reach. See
  "Production writes" below.
- No Linux sandbox, no Docker mechanism, no CPU or memory limits, no host-name
  allow-list.

## Production writes

Clickthrough refuses to run a flow that does not declare `read_only: true` on
a target with `data: read-only`, including every production target. It cannot
see or block what a test sends over the network, so on a remote target
`read_only` is the flow author's declaration that the runner holds them to, not
a guarantee that nothing was written. Use read-only credentials for production
targets. With `isolation.env`, the test only gets the credentials you list.

## Check a target here

```bash
python3 .clickthrough/bin/ct_isolate.py doctor --target local
```

prints JSON: which mechanisms this machine has, the target's block, and
whether the check passes here (run under a temporary evidence folder). For an
`env-only` target no check runs, and `check` says so instead of `passed`. It runs
nothing from the product. Exit 0 when the block is valid and the check passed,
1 otherwise.
