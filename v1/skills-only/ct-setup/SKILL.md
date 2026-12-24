---
name: ct-setup
description: Prepare a project for its first Clickthrough check after copying the skills. Verify the installation, protect private paths, identify required tools and suggest a first journey. Clickthrough v1, skills only.
---

# Prepare a checkout for the first run

When called by `ct-run`, check the copy and privacy, then return to step 1
without suggesting a prompt or waiting for input.

Work from the project's Git root, also in a monorepo. Setup can add missing privacy entries
to `.gitignore`. Leave existing skills, agent settings, project instructions,
tests and reports alone. Do not install dependencies, start the app or
create a run during setup.

1. **Check the copy.** Look in the active agent's skills directory,
   normally `.agents/skills/` for Codex or Cursor and `.claude/skills/` for
   Claude Code. Expect 20 distinct Clickthrough folders with a `SKILL.md`
   whose name matches its folder and whose description includes
   `Clickthrough v1, skills only.`. Check for `ct-run/report-template.md`.
   Flag missing files, mixed versions or duplicate definitions loaded by
   the same agent. If the copy is incomplete, identify what to restore
   from the same pack and reopen the project in a new session.
2. **Protect private files.** Use the privacy checks in `ct-run` step 1
   without creating a run folder. Include the installer's backup path.

   ```text
   .clickthrough/runs/
   clickthrough-tests/.results/
   clickthrough-tests/node_modules/
   clickthrough-tests/.env
   .clickthrough-backups/
   ```

   Stop on an active run, which is a checkpoint under two hours old in
   `.clickthrough/runs/ACTIVE`. The exception is an explicit
   `/ct-run resume` or the user's word that the session ended. Then leave
   `ACTIVE` as it is, because `ct-run` step 1 takes it over, and go on. Stop
   on tracked private files and on a symlink at any of these paths, at
   `.gitignore`, `.clickthrough/flows.yaml`, `.clickthrough/map.md` or
   `.clickthrough/project.md`. Check the index with `git ls-files --` using
   the paths without trailing slashes. For a manual copy, add only missing
   entries to `.gitignore`. If the file is absent, apply the tracked-file
   check in `ct-run` step 1 before creating it, including in sparse
   checkouts. Verify each path individually with
   `git check-ignore -q -- <path>`, exactly as listed above. Without the
   trailing slash Git does not match a folder that does not exist yet. If
   any check fails, report the path and reason. Never expose, delete or
   untrack its contents.
3. **Identify prerequisites.** Check for a commit with `git rev-parse --verify HEAD`,
   Bash or zsh, `shasum` or `sha256sum`, a listener inspection tool and a YAML
   reader. The Playwright example in `ct-test` needs Node 20.12 or newer.
   From the README, manifests and lockfiles, identify
   the web app, runtime, package manager, browser test runner and required
   services. Flag missing tools and any existing journey list. For test
   accounts, give variable names only, such as `CT_P1_EMAIL`. The user can
   export values privately or use the verified ignored `clickthrough-tests/.env`.
   Never ask for values in chat.

Skills load when a request matches them, so nothing forces a check before a
handoff. If the user wants one every time, offer these lines for their
`CLAUDE.md` or `AGENTS.md` and add them only when they agree.

```text
After building or changing something users touch, use ct-ready-check before
saying it is done, fixed or working. Link its report and name every journey
it couldn't verify.
```

Summarize the copy, privacy checks, files changed and missing prerequisites.
Suggest `ct-env` for a disposable stack, `ct-preflight` for startup problems
or `ct-flows` for planning alone. For a first check, give one concrete prompt
in the project's terms that says what to test, such as “/ct-run test that a
member can add a task and find it after signing in again.”
