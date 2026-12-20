# Build provenance: test the build of the source you are checking

A runner receipt is bound to the content of the checkout. That alone says
nothing about the app that answered the test. A release image, a container
started last week, or a dev server that did not reload can serve old code
while the checkout holds new code; the test then passes for code that is not
the code being checked. `run.build` closes that gap, after the
[SLSA build provenance](https://slsa.dev/provenance/v1) model:

1. **Fingerprint.** `ct.py build` copies the product files into a snapshot
   folder: every file Git tracks or does not ignore, uncommitted and untracked
   changes included (the same files the product fingerprint covers), and
   hashes the copy with the product fingerprint's formula.
2. **Build.** It runs your build command in that snapshot.
3. **Identify.** It records the artifact the command made, such as a Docker
   image id, in a provenance record: an in-toto Statement with an SLSA v1
   provenance predicate.
4. **Verify.** Before each test, `ct.py run` asks what answers the target and
   refuses to run unless it is that artifact and the checkout still holds the
   source it was built from. After the test it asks again.
5. **Bind.** The receipt records the source hash, the artifact, what answered
   before and after the test, and the hash of the provenance record.

## Declaring it

```yaml
run:
  base_url: http://127.0.0.1:3000
  build:
    # Runs in the snapshot folder (CT_SNAPSHOT_DIR): build from it, then start what was built.
    command: docker build -t myapp:ct . && docker compose -f "$CT_PROJECT_ROOT/compose.yml" up -d --force-recreate app
    # Prints one line: the identity of what was built.
    artifact: docker image inspect --format '{{.Id}}' myapp:ct
    # What answers base_url: `docker` finds the one running container that publishes the
    # base URL's port and prints its image id; anything else is a command that prints one line.
    served: docker
```

The build command gets `CT_SOURCE_SHA256` (the snapshot hash),
`CT_SNAPSHOT_DIR`, `CT_PROJECT_ROOT`, `CT_BUILD_ID` and, when the local target
has one, `CT_BASE_URL`. Docker users can add
`--label org.opencontainers.image.revision=$CT_SOURCE_SHA256` or BuildKit's
`--provenance=mode=max`; Clickthrough does not require either, because it
compares the image id it recorded with the image of the running container.

The snapshot holds no `.git` folder: Git metadata is not product content and
is not hashed. A build that reads it (a Dockerfile that mounts `.git` for a
version string) can make a repository from the snapshot itself, so what it
reads still comes from the hashed files:

```yaml
    command: >-
      git init -q && git add -A && git -c user.name=snapshot -c user.email=snapshot@example.invalid commit -qm snapshot &&
      docker build -t myapp:ct . && docker compose -f "$CT_PROJECT_ROOT/compose.yml" up -d --force-recreate app
```

A `served` command for an app outside Docker must print what is answering
`CT_BASE_URL` now, in the same form `artifact` printed, for example a build id
the app serves at a version endpoint, or the hash of the bundle a process
loaded.

## What it changes

- `ct.py build` writes `.clickthrough/builds/<id>/provenance.json`, the build
  log and `.clickthrough/builds/current.json`. All of it stays out of Git (a
  `.gitignore` in that folder). Each build copies and hashes the whole
  snapshot again; nothing is cached. Earlier snapshots are removed; their
  records stay.
- `ct.py run` refuses to run, and records nothing, when no build is recorded,
  the source changed since the build, or something else answers. A build that
  changes while the test runs is recorded in the receipt, and that pass does
  not count.
- The listed-flows gate (`--scope listed`) requires `run.build`. Without it,
  or for a pass whose receipt does not show a verified build of its own
  source, the verdict is `CANNOT TELL`. A failure still counts as a failure.
  The full gate requires it only when `run.build` is declared.
- The Stop hook blocks once with the next step: `ct.py build`, start what it
  built, rerun.

## What it does not prove

- **What the probe reports.** `served: docker` proves that the one container
  publishing the base URL's port on this machine runs the recorded image. It
  cannot see a proxy in front of that port that sends requests elsewhere, and
  it does not check other containers the app uses (a background worker
  started from another image). A `served` command is trusted to report what
  answers.
- **A reproducible build.** The record says which source went into the build
  command and which artifact came out. Inputs the command fetches (base
  images, packages) are not pinned by Clickthrough.
- **Agent-reported walks.** `ct.py record` does not ask what answers, so its
  passes have no build identity and do not count where one is required.
- **Forgery.** The provenance record is an unsigned local file, like a
  receipt: a consistent rewrite of the record and every receipt is not
  detected ([release limits](release-limits.md)).
