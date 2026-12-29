#!/usr/bin/env bash
# Install the Clickthrough pack into a project.
#
#   ./install.sh claude <project-path>    skills go to .claude/skills/, rules to CLAUDE.md
#   ./install.sh codex  <project-path>    skills go to .agents/skills/, rules to AGENTS.md
#   ./install.sh cursor <project-path>    same files as codex: Cursor reads .agents/skills/ and AGENTS.md
#   ./install.sh both   <project-path>    claude + codex, which also covers Cursor
#   ./install.sh plugin <project-path>    no skills copied; .claude/settings.json enables
#                                         the clickthrough plugin (see the note below)
#
# Options, after the project path (--with-hook and --with-mcp: claude, both and plugin modes only):
#   --skills-only (12 clients, see docs/skills-only-integrations.md) all 20 v1 skills as Markdown files and
#                 nothing else (v1/skills-only/): no scripts, rules, hook or MCP entry,
#                 and no Python version check. .gitignore gets the run folder, the
#                 tests' .results/, node_modules/ and .env, and .clickthrough-backups/.
#                 Cannot be combined with plugin mode, --v1, --with-hook, --with-mcp or --agents
#   --v1          (claude, codex, cursor, both) the lightweight preview: only the five v1
#                 skills (ct-run, ct-flows, ct-test, ct-ready-check, ct-fix), whose gate
#                 judges the listed flows (docs/listed-flows.md); every script is still
#                 installed. Refused unless python3 is 3.11+ with PyYAML
#   --with-hook   add the Clickthrough Stop hook to the project's .claude/settings.json
#                 (docs/hooks.md); without it no Claude Code settings are touched
#   --with-mcp    register the read-only MCP server in the project's .mcp.json
#                 (docs/mcp.md); without it .mcp.json is not touched
#   --agents=claude,codex,cursor   (any mode) register the one server,
#                 `clickthrough mcp` from the package, in .mcp.json, .codex/config.toml
#                 and .cursor/mcp.json (docs/one-mcp.md); other entries are kept
# Terminal installs report tool, edition and fresh/repeat after success. Set CT_INSTALL_STATS=0 to opt out.
#
# Safe to run again: it updates the skills, guide and scripts, and leaves
# your registry (flows.yaml), tool-gaps.md and run folders alone. It never
# deletes anything.
#
# plugin mode only enables the plugin in the project's settings; it does not
# download it. Per https://code.claude.com/docs/en/discover-plugins (install
# scopes) each collaborator also runs `claude plugin install
# clickthrough@clickthrough --scope project` once per clone, and per
# https://code.claude.com/docs/en/plugins/loading (plugins shared through a
# repository) it loads only after the folder is trusted. Anthropic-hosted cloud
# sessions do not add the marketplace listed in .claude/settings.json
# (https://code.claude.com/docs/en/cloud-environments, "What carries over"),
# so use claude mode when cloud sessions need the skills.
set -euo pipefail

usage() { sed -n '2,32p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

if [ $# -ge 2 ] && [ "${!#}" != "--transaction" ]; then
  exec python3 "$(dirname "${BASH_SOURCE[0]}")/scripts/ct-install.py" "$@"
fi
[ $# -eq 3 ] && [ "$3" = "--transaction" ] || usage
set -- "$1" "$2"
target="$1"
if [ "${CT_INSTALL_SKILLS_ONLY:-}" != 1 ]; then
  case "$target" in claude|codex|cursor|both|plugin) ;; *) usage ;; esac
fi
if [ ! -d "$2" ]; then
  echo "Project folder not found: $2" >&2
  exit 1
fi

pack="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
project="$(cd "$2" && pwd)"
# put DESTINATION SOURCE...: copy into the project without following a symlink (sweep N03). DESTINATION is
# relative to the project; ending in / it is a folder that gets each source by name (folders merged, as
# cp -R), otherwise the one file to write. Each file is written to a temporary file and renamed into place.
put() { "${CT_INSTALL_PYTHON:-python3}" "$pack/scripts/ct-install.py" --put "$project" "$@"; }
# commit_step [FOLDER...]: the step that says what to commit, from what Git has now (commit_step in ct-install.py): also
# after a second install, before the first was committed. A FOLDER is named whole when only this install changed it.
commit_step() { "${CT_INSTALL_PYTHON:-python3}" "$pack/scripts/ct-install.py" --commit-step "$project" "$@"; }

# Many repos ignore all of .claude/ or .agents/. Then the files we add
# never reach git, and cloud sessions never see them. Re-include only what
# we add: turn an exact `.claude/` line into `.claude/*`, then add
# `!.claude/<keep>`. Anything else in the folder stays ignored.
keep_tracked() { # $1 = folder (.claude or .agents), $2 = path inside it to keep
  local dir="$1" keep="$2" probe ignore esc tmp
  git -C "$project" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 0
  probe="$dir/$keep"
  case "$keep" in */) probe="$dir/${keep}ct-run/SKILL.md" ;; esac
  git -C "$project" check-ignore -q "$probe" 2>/dev/null || return 0
  ignore="$project/.gitignore"
  esc="\\$dir"
  if [ -f "$ignore" ] && grep -qE "^/?${esc}/?$" "$ignore"; then
    tmp="$ignore.ct-tmp"
    rm -f "$tmp"
    (set -C; awk -v d="$dir" '{ l = $0; sub(/^\//, "", l); sub(/\/$/, "", l); if (l == d) print d "/*"; else print }' "$ignore" > "$tmp")
    mv "$tmp" "$ignore"
  fi
  if git -C "$project" check-ignore -q "$probe" 2>/dev/null; then
    if [ -s "$ignore" ] && [ -n "$(tail -c1 "$ignore")" ]; then printf '\n' >> "$ignore"; fi
    printf '!%s/%s\n' "$dir" "$keep" >> "$ignore"
  fi
  if git -C "$project" check-ignore -q "$probe" 2>/dev/null; then
    echo "ignore   -> WARNING: $dir/$keep is still git-ignored by another rule; add it with git add -f" >&2
  else
    echo "ignore   -> .gitignore hid $dir/; now it keeps $dir/$keep and still ignores the rest"
  fi
}

# A rule such as [Bb]in/ or vendor/ matches a folder at any depth, so it hides
# the tools too, and teammates, cloud sessions and CI never get them. Re-include
# the folders it hides, then say how many files other rules still keep out.
keep_tools() {
  local ignore="$project/.gitignore" folder left count
  git -C "$project" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 0
  # A rule that hides all of .clickthrough/ cannot be undone from inside it: warn only.
  if ! git -C "$project" check-ignore -q --no-index .clickthrough/ 2>/dev/null; then
    for folder in bin bin/vendor templates sandbox; do
      git -C "$project" check-ignore -q --no-index ".clickthrough/$folder/" 2>/dev/null || continue
      if [ -s "$ignore" ] && [ -n "$(tail -c1 "$ignore")" ]; then printf '\n' >> "$ignore"; fi
      printf '!.clickthrough/%s/\n' "$folder" >> "$ignore"
      echo "ignore   -> a git ignore rule hid .clickthrough/$folder/; .gitignore now keeps it"
    done
  fi
  # Only what was installed above: runs/ and proof/ are private, and ignored on purpose.
  left=$(cd "$project" && git ls-files --others --ignored --exclude-standard -- \
    .clickthrough/{bin,templates,sandbox,guide.md,browser-requirements.txt,flows.yaml,tool-gaps.md,bugs.yaml,coverage.yaml} 2>/dev/null |
    grep -vE '/__pycache__/|\.pyc$|/\.DS_Store$' || true)
  if [ -n "$left" ]; then
    count=$(printf '%s\n' "$left" | wc -l | tr -d ' ')
    echo "ignore   -> WARNING: git still ignores $count Clickthrough file(s), such as ${left%%$'\n'*}, so a commit leaves them out; see the rule with git check-ignore -v, and add them with git add -f" >&2
  fi
}

# An ignored parent must be re-included for Git to descend into it. Keep all
# of its children ignored except the specific directories and files we ship.
local_skills_only=0
keep_skill_files() {
  local dir="$1" ignore="$project/.gitignore" hidden path
  shift
  git -C "$project" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 0
  if hidden=$(git -C "$project" check-ignore --no-index -- "$dir" "$dir/skills" "$@"); then
    # A previously hidden .gitignore can expose settings or hide managed
    # files when we reopen a parent. Preserve the user's rules in that case.
    for path in "$dir" "$dir/skills" "$@"; do
      if [ -d "$project/$path" ] && { [ -e "$project/$path/.gitignore" ] || [ -L "$project/$path/.gitignore" ]; }; then
        echo "ignore   -> WARNING: nested .gitignore in $path/. Keeping the local install and existing skill ignore rules. Review them before sharing." >&2
        local_skills_only=1
        return 0
      fi
    done
    if [ -s "$ignore" ] && [ -n "$(tail -c1 "$ignore")" ]; then printf '\n' >> "$ignore"; fi
    {
      printf '# Clickthrough skills\n'
      while IFS= read -r path; do
        if [ -d "$project/$path" ]; then
          printf '!/%s/\n/%s/*\n' "$path" "$path"
        else
          printf '!/%s\n' "$path"
        fi
      done <<< "$hidden"
    } >> "$ignore"
    if git -C "$project" check-ignore --no-index -- "$@" >/dev/null; then
      echo "ignore   -> Git still hides Clickthrough files in $dir/ after adding exceptions" >&2
      return 1
    elif [ "$?" -ne 1 ]; then
      return 1
    fi
    echo "ignore   -> .gitignore hid $dir/ skill files; added exceptions for the Clickthrough files only"
  elif [ "$?" -ne 1 ]; then
    return 1
  fi
}

install_skills() { # $1 = skills folder inside the project
  local dest="$project/$1"
  # Each skill folder is merged into $1/<skill>/, as cp -R would.
  if [ "${CT_INSTALL_SKILLS_ONLY:-}" = 1 ]; then
    local file
    local -a managed=()
    # ct-install.py already copied the allowlisted files inside its transaction.
    while IFS= read -r file; do
      if [[ "$file" == */SKILL.md ]]; then managed+=("$1/${file%/*}"); fi
      managed+=("$1/$file")
    done <<< "$CT_INSTALL_SKILL_FILES"
    keep_skill_files "${1%%/*}" "${managed[@]}"
    echo "skills   -> $1/ (20 Markdown skills and one report template)"
  elif [ "${CT_INSTALL_V1:-}" = 1 ]; then
    put "$1/" "$pack"/v1/skills/ct-run/ "$pack"/v1/skills/ct-flows/ "$pack"/v1/skills/ct-test/ "$pack"/v1/skills/ct-ready-check/ "$pack"/v1/skills/ct-fix/
    echo "skills   -> $1/ (v1: ct-run ct-flows ct-test ct-ready-check ct-fix)"
    others=$(cd "$dest" && ls -d ct-*/ 2>/dev/null | grep -vxE 'ct-(run|flows|test|ready-check|fix)/' | tr '\n' ' ' || true)
    if [ -n "$others" ]; then
      echo "skills   -> NOTE: skills from a full install are still in $1/: $others- they were left as they are (the install never deletes)" >&2
    fi
  else
    put "$1/" "$pack"/skills/*/
    echo "skills   -> $1/ ($(ls "$pack/skills" | tr '\n' ' '))"
  fi
  # Skills from before the rename (uf-*) would load next to the ct-* ones.
  old=$(cd "$dest" && ls -d uf-*/ 2>/dev/null | tr '\n' ' ' || true)
  if [ -n "$old" ]; then
    echo "skills   -> WARNING: old skills from before the rename are still in $1/: $old- delete them so they do not load twice" >&2
  fi
  if [ "${CT_INSTALL_SKILLS_ONLY:-}" != 1 ]; then
    keep_tracked "${1%%/*}" "skills/"
  fi
}

snippet="$pack/templates/rules-snippet.md"
if [ "${CT_INSTALL_V1:-}" = 1 ]; then snippet="$pack/v1/rules-snippet.md"; fi
add_rules() { # $1 = instructions file inside the project
  local name="$1" rel
  if [ -L "$project/$1" ]; then
    # Edit the file the link points at, so the link stays a link. ct-install.py
    # has already refused links that dangle or leave the project.
    rel=$(python3 -c 'import os, sys; r = os.path.realpath(sys.argv[1]); print(os.path.relpath(os.path.realpath(os.path.join(r, sys.argv[2])), r))' "$project" "$1")
    case "$rel" in ../*|/*) echo "rules    -> $1 links outside the project; not changed" >&2; exit 1 ;; esac
    set -- "$rel"
    name="$name (link to $rel)"
  fi
  local file="$project/$1"
  if [ -f "$file" ] && grep -qE '(clickthrough|user-flow-qa):start' "$file"; then
    # user-flow-qa is the block marker from before the rename to Clickthrough.
    # Replace the block between the markers with the current rules; leave
    # everything outside the markers exactly as it is.
    local tmp="$file.ct-tmp"
    rm -f "$tmp"
    (set -C; awk -v snippet="$snippet" '
      /<!-- (clickthrough|user-flow-qa):start -->/ { while ((getline line < snippet) > 0) print line; skip = 1; next }
      /<!-- (clickthrough|user-flow-qa):end -->/ { skip = 0; next }
      !skip { print }
    ' "$file" > "$tmp")
    if cmp -s "$tmp" "$file"; then
      rm -f "$tmp"
      echo "rules    -> $name already up to date"
    else
      mv "$tmp" "$file"
      echo "rules    -> updated the Clickthrough block in $name"
    fi
    return
  fi
  if [ -s "$file" ]; then printf '\n' >> "$file"; fi
  cat "$snippet" >> "$file"
  echo "rules    -> appended to $name"
}

skills_only=0
[ "${CT_INSTALL_SKILLS_ONLY:-}" = 1 ] && skills_only=1
# --skills-only leaves a rules block from another install as it is, and says so.
note_rules() { # $1 = instructions file inside the project
  if [ -f "$project/$1" ] && grep -qE '(clickthrough|user-flow-qa):start' "$project/$1"; then
    echo "rules    -> NOTE: $1 holds a Clickthrough rules block from another install, left alone (the install never deletes); it still tells agents to use the engine's gate, so remove the block to use skills only" >&2
  fi
}

if [ "$target" = "claude" ] || [ "$target" = "both" ]; then
  if [ "$skills_only" != 1 ]; then
    install_skills ".claude/skills"
    add_rules "CLAUDE.md"
  fi
  # The plugin's skills would load next to the copied ones, possibly at another version.
  for settings in .claude/settings.json .claude/settings.local.json; do
    if [ -f "$project/$settings" ] && grep -qE '"clickthrough@clickthrough"[[:space:]]*:[[:space:]]*true' "$project/$settings"; then
      echo "skills   -> WARNING: the clickthrough plugin is also enabled in $settings, so the skills load twice (copied and plugin), possibly at different versions - use one: disable the plugin or do not copy the skills" >&2
    fi
  done
fi
if [ "$target" = "codex" ] || [ "$target" = "cursor" ] || [ "$target" = "both" ]; then
  if [ "$skills_only" != 1 ]; then
    install_skills ".agents/skills"
    add_rules "AGENTS.md"
  fi
fi

if [ "$skills_only" = 1 ]; then
  while IFS= read -r directory; do
    case "$directory" in
      .claude/skills|.agents/skills|.github/skills|.devin/skills|.junie/skills|.kiro/skills|.hermes/skills|.opencode/skills)
        install_skills "$directory" ;;
      *) usage ;;
    esac
  done <<< "$CT_INSTALL_SKILL_ROOTS"
  note_rules "CLAUDE.md"
  note_rules "AGENTS.md"
  if [ "$target" = hermes ]; then
    echo "Hermes only loads project skills in trusted repositories. Review the project before enabling trust."
  fi
  if [ -d "$project/.clickthrough/bin" ]; then
    echo "folder   -> NOTE: .clickthrough/bin/ is from another install and was left alone (the install never deletes)" >&2
  fi
  for settings in .claude/settings.json .claude/settings.local.json; do
    if [ -f "$project/$settings" ] && grep -q 'ct-hook\.py' "$project/$settings"; then
      echo "hook     -> NOTE: $settings runs the Clickthrough Stop hook from another install, left alone (the install never deletes); remove it to use skills only" >&2
    fi
  done
  ignore="$project/.gitignore"
  # Run evidence can hold screens with personal data and what the tests typed; clickthrough-tests/.env holds the
  # test accounts the user writes; every install keeps a backup in .clickthrough-backups/.
  # A line may end in CRLF, so match it with or without the CR.
  while IFS= read -r line; do
    if [ -f "$ignore" ] && grep -qxF -e "$line" -e "$line"$'\r' "$ignore"; then
      echo "ignore   -> .gitignore already has $line"
    else
      if [ -s "$ignore" ] && [ -n "$(tail -c1 "$ignore")" ]; then printf '\n' >> "$ignore"; fi
      printf '# Clickthrough\n%s\n' "$line" >> "$ignore"
      echo "ignore   -> added $line to .gitignore"
    fi
  done <<< "$CT_INSTALL_PRIVATE_PATHS"
  if [ "$local_skills_only" = 1 ]; then
    echo "Installed 20 skills locally. Some files remain ignored. Review the nested rules before sharing the skills."
    echo "Open a new session in this project and ask to use ct-run."
    exit 0
  fi
  commit=$(commit_step)
  cat <<EOF

Installed 20 skills (skills only: no scripts, hooks or rules). Next:
  1. $commit
     Sessions only see what is on the branch they start from: merge it
     into your default branch (or start sessions on this branch).
  2. Open a NEW session. Select ct-run or ask "Use ct-run."
     Say what to test, for example: /ct-run test that a new user can sign up
     It asks follow-up questions and maps your code first. Use ct-run auto
     to run without questions, or ct-run review to approve the list first.

Nothing enforces these steps: the skills ask the agent to keep evidence and to report what it could not verify.
EOF
  exit 0
fi

enable_plugin() { # project settings that make Claude Code load the plugin
  local settings="$project/.claude/settings.json"
  mkdir -p "$project/.claude"
  if [ ! -f "$settings" ]; then
    cat > "$settings" <<'JSON'
{
  "extraKnownMarketplaces": {
    "clickthrough": {
      "source": { "source": "github", "repo": "paarths-collab/Clickthrough" }
    }
  },
  "enabledPlugins": {
    "clickthrough@clickthrough": true
  }
}
JSON
    echo "plugin   -> created .claude/settings.json (marketplace + plugin enabled)"
  elif command -v python3 >/dev/null 2>&1; then
    python3 - "$settings" <<'PY'
import json, os, sys
path = sys.argv[1]
with open(path, encoding="utf-8") as f:
    data = json.load(f)
data.setdefault("extraKnownMarketplaces", {})["clickthrough"] = {
    "source": {"source": "github", "repo": "paarths-collab/Clickthrough"}}
data.setdefault("enabledPlugins", {})["clickthrough@clickthrough"] = True
tmp = path + ".ct-tmp"
# O_NOFOLLOW: a symlink left at the temporary name is refused, never written through.
with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o666), "w", encoding="utf-8") as f:
    f.write(json.dumps(data, indent=2) + "\n")
os.chmod(tmp, os.stat(path).st_mode & 0o7777)
os.replace(tmp, path)  # one step: a reader never sees half a settings file
PY
    echo "plugin   -> added the marketplace and plugin to .claude/settings.json"
  else
    echo "plugin   -> .claude/settings.json exists and python3 is missing; add by hand:" >&2
    echo '            "extraKnownMarketplaces": {"clickthrough": {"source": {"source": "github", "repo": "paarths-collab/Clickthrough"}}}' >&2
    echo '            "enabledPlugins": {"clickthrough@clickthrough": true}' >&2
  fi
}

if [ "$target" = "plugin" ]; then
  enable_plugin
  keep_tracked .claude settings.json
  add_rules "CLAUDE.md"
  cat <<'NOTE'
plugin   -> NOTE: this only enables the plugin for this repository; it does not install it.
            Each collaborator must trust the folder and run, once per clone:
              claude plugin install clickthrough@clickthrough --scope project
            Anthropic-hosted cloud sessions do not load the plugin from the repository
            (they do not add marketplaces listed in .claude/settings.json), so the skills
            are absent there while the CLAUDE.md rules still name them. If cloud sessions
            need the skills, use claude mode instead.
NOTE
  copied=$(cd "$project/.claude/skills" 2>/dev/null && ls -d ct-*/ 2>/dev/null | tr '\n' ' ' || true)
  if [ -n "$copied" ]; then
    echo "plugin   -> WARNING: skills are also copied in .claude/skills/: $copied- they load next to the plugin's, possibly at different versions; delete them or use claude mode only" >&2
  fi
fi

# Projects set up before the rename to Clickthrough keep their registry,
# cases and tests: move the old folders to the new names.
for pair in .userflow:.clickthrough userflow-tests:clickthrough-tests; do
  old="${pair%%:*}" new="${pair#*:}"
  if [ -d "$project/$old" ] && [ ! -e "$project/$new" ]; then
    mv "$project/$old" "$project/$new"
    echo "moved    -> $old/ to $new/"
  fi
done

ct="$project/.clickthrough"
put .clickthrough/runs/
put clickthrough-tests/
put .clickthrough/guide.md "$pack/templates/guide.md"
put .clickthrough/templates/ "$pack/docs/runner.md" "$pack/docs/service-doubles.md" "$pack/templates/case-card.yaml" "$pack/templates/assertions.json" "$pack/templates/report.md" "$pack/templates/decisions.md" "$pack/templates/ci-github.yml" "$pack/templates/tester-kit.md" "$pack/templates/complaint.yaml"
put .clickthrough/bin/ "$pack/scripts/ct.py" "$pack/scripts/ct_quick.py" "$pack/scripts/ct-guard.py" "$pack/scripts/ct_core.py" "$pack/scripts/ct-new-run.py" "$pack/scripts/new-run.sh" "$pack/scripts/collect-run.sh" "$pack/scripts/ct-check.py" "$pack/scripts/ct-inventory.py" "$pack/scripts/ct_traffic.py" "$pack/scripts/ct-api.py" "$pack/scripts/ct-double.py"
put .clickthrough/bin/ "$pack/scripts/ct_record.py" "$pack/scripts/ct_probe.py" "$pack/scripts/ct-approve.py" "$pack/scripts/ct-env.py" "$pack/scripts/ct-repeat.py" "$pack/scripts/ct-affected.py" "$pack/scripts/ct-prune.py" "$pack/scripts/ct-pairs.py" "$pack/scripts/ct-mutate.py" "$pack/scripts/ct-review.py" "$pack/scripts/ct-dashboard.py" "$pack/scripts/ct-mcp.py" "$pack/scripts/ct_mcp_extra.py" "$pack/scripts/ct-hook.py" "$pack/scripts/ct-agent-hook.py" "$pack/scripts/ct-intent.py" "$pack/scripts/ct-history.py" "$pack/scripts/ct-trace.py" "$pack/scripts/ct-parallel.py" "$pack/scripts/ct-summary.py" "$pack/scripts/ct-github.py" "$pack/scripts/ct-applicable.py" "$pack/scripts/ct-adopt.py" "$pack/scripts/ct-visual.py" "$pack/scripts/ct-run-all.py" "$pack/scripts/ct-github-app.py" "$pack/scripts/ct-watch.py" "$pack/scripts/ct-live.py" "$pack/scripts/ct_changes.py" "$pack/scripts/ct_env_run.py" "$pack/scripts/ct_env_accounts.py" "$pack/scripts/ct_env_clock.py" "$pack/scripts/ct_env_snapshot.py" "$pack/scripts/ct_env_prove.py"
put .clickthrough/bin/ "$pack/scripts/ct-requirements.py" "$pack/scripts/ct-complaint.py" "$pack/scripts/ct_compare.py" "$pack/scripts/ct-import-session.py"
put .clickthrough/bin/ "$pack/scripts/ct_isolate.py" "$pack/scripts/ct_build.py"
put .clickthrough/bin/ "$pack/scripts/ct_graph.py" "$pack/scripts/ct_graph_query.py" "$pack/scripts/ct-graph.py" \
    "$pack/scripts/ct_graph_diagnose.py" "$pack/scripts/ct_graph_memory.py" "$pack/scripts/ct_graph_view.py"
put .clickthrough/bin/vendor/ "$pack"/scripts/vendor/*
# Bash reads a CR as part of a word, so a shell entry point checked out with CRLF (core.autocrlf) fails: keep LF.
put .clickthrough/bin/.gitattributes <(printf '# Clickthrough: its shell entry points keep LF line endings in every checkout (bash reads a CR as part of a word).\n*.sh text eol=lf\n')
# The same for the shell tests and adopted wrappers in clickthrough-tests/: a wrapper ct-adopt.py writes binds only as
# the exact text it writes. A .gitattributes the project already keeps there is left as it is.
if [ ! -e "$project/clickthrough-tests/.gitattributes" ] && [ ! -L "$project/clickthrough-tests/.gitattributes" ]; then
  put clickthrough-tests/.gitattributes <(printf '# Clickthrough: shell tests and adopted wrappers keep LF line endings in every checkout (bash reads a CR as part of a word).\n*.sh text eol=lf\n')
fi
put .clickthrough/sandbox/Dockerfile "$pack/sandbox/Dockerfile"
put .clickthrough/browser-requirements.txt "$pack/templates/browser-requirements.txt"
put .clickthrough/bin/ "$pack/scripts/ct-risk.py"
put .clickthrough/templates/ "$pack/templates/risk.yaml"
put .clickthrough/bin/ "$pack/scripts/ct-budget.py" "$pack/scripts/ct_usage.py"
chmod +x "$ct/bin/ct-budget.py" "$ct/bin/ct-risk.py" "$ct/bin/new-run.sh" "$ct/bin/collect-run.sh" "$ct/bin/ct-check.py" "$ct/bin/ct-inventory.py" "$ct/bin/ct-api.py" "$ct/bin/ct-double.py" "$ct/bin/ct-approve.py" "$ct/bin/ct-env.py" "$ct/bin/ct-repeat.py" "$ct/bin/ct-affected.py" "$ct/bin/ct-prune.py" "$ct/bin/ct-pairs.py" "$ct/bin/ct-mutate.py" "$ct/bin/ct-review.py" "$ct/bin/ct-dashboard.py" "$ct/bin/ct-mcp.py" "$ct/bin/ct-hook.py" "$ct/bin/ct-agent-hook.py" "$ct/bin/ct-intent.py" "$ct/bin/ct-history.py" "$ct/bin/ct-trace.py" "$ct/bin/ct-parallel.py" "$ct/bin/ct-summary.py" "$ct/bin/ct-github.py" "$ct/bin/ct-applicable.py" "$ct/bin/ct-adopt.py" "$ct/bin/ct-visual.py" "$ct/bin/ct-guard.py" "$ct/bin/ct-run-all.py" "$ct/bin/ct-github-app.py" "$ct/bin/ct-watch.py" "$ct/bin/ct-live.py"
chmod +x "$ct/bin/ct-requirements.py" "$ct/bin/ct-complaint.py" "$ct/bin/ct-import-session.py" "$ct/bin/ct-graph.py"
echo "folder   -> .clickthrough/ (guide, templates, bin)"

for keep in flows.yaml tool-gaps.md bugs.yaml coverage.yaml; do
  if [ -f "$ct/$keep" ]; then
    echo "kept     -> .clickthrough/$keep (already there)"
  else
    put ".clickthrough/$keep" "$pack/templates/$keep"
    echo "created  -> .clickthrough/$keep"
  fi
done

ignore="$project/.gitignore"
# Run logs can contain secrets; .results/ is the test tool's scratch output and saved sign-in
# state; stack/env.test holds the local test values (its committed twin, env.test.example, holds names only).
for line in '.clickthrough/runs/' '.clickthrough/proof/' '.clickthrough/complaints/' '.clickthrough-backups/' '.ct-install.lock' 'clickthrough-tests/.results/' 'clickthrough-tests/stack/env.test'; do
  # A line may end in CRLF (git still applies it), so match it with or without the carriage return.
  if [ -f "$ignore" ] && grep -qxF -e "$line" -e "$line"$'\r' "$ignore"; then
    echo "ignore   -> .gitignore already has $line"
  else
    if [ -s "$ignore" ] && [ -n "$(tail -c1 "$ignore")" ]; then printf '\n' >> "$ignore"; fi
    printf '# Clickthrough\n%s\n' "$line" >> "$ignore"
    echo "ignore   -> added $line to .gitignore"
  fi
done
keep_tools

# The runner needs Python 3.11 or newer, and every command we print (and the guide and
# skills write) starts with python3. Check that python3; when it is too old, find a newer
# one on PATH to name in the next step. Never fails the install and never installs Python.
python_ok() { # $1 = interpreter name; prints "version path", succeeds when it is 3.11 or newer
  "$1" -c 'import sys; v = sys.version_info; print("%d.%d.%d %s" % (v[0], v[1], v[2], sys.executable)); sys.exit(0 if v >= (3, 11) else 1)' 2>/dev/null
}
py=python3
if ! found=$(python_ok python3); then
  py=""
  for candidate in python3.15 python3.14 python3.13 python3.12 python3.11; do
    if command -v "$candidate" >/dev/null 2>&1 && python_ok "$candidate" >/dev/null; then
      py="$candidate"
      break
    fi
  done
  echo "python   -> WARNING: python3 here is Python ${found:-of unknown version}; Clickthrough needs Python 3.11 or newer." >&2
  if [ -n "$py" ]; then
    echo "            Found $py on PATH: use it wherever the guide and skills write python3" >&2
    echo "            (or put it first on PATH as python3). Next step: $py .clickthrough/bin/ct.py doctor" >&2
    if "$py" -c 'import os, sys, sysconfig; sys.exit(0 if sys.prefix == sys.base_prefix and os.path.isfile(os.path.join(sysconfig.get_path("stdlib"), "EXTERNALLY-MANAGED")) else 1)' 2>/dev/null; then
      # PEP 668: a Homebrew or distribution Python refuses pip install; a virtual environment is the way in.
      echo "            It needs PyYAML, and $py refuses pip install (PEP 668), so make a virtual environment:" >&2
      echo "              $py -m venv ~/.venvs/clickthrough && ~/.venvs/clickthrough/bin/python -m pip install 'PyYAML>=6,<7'" >&2
      echo "            and use ~/.venvs/clickthrough/bin/python wherever the guide writes python3." >&2
    else
      echo "            It needs PyYAML in that Python too: $py -m pip install 'PyYAML>=6,<7'" >&2
    fi
  else
    echo "            Found no Python 3.11 or newer on PATH (looked for python3.11 to python3.15)." >&2
    echo "            Install one (python.org, \`brew install python@3.13\` or \`uv python install 3.13\`)," >&2
    echo "            then run the next step with it, for example: python3.13 .clickthrough/bin/ct.py doctor" >&2
    py=python3
  fi
fi

ask="Is this project ready for real users? Use ct-run."
if [ "${CT_INSTALL_V1:-}" = 1 ]; then
  ask="Check that the user journeys I care about work. Use ct-run."
fi
commit=$(commit_step .claude/skills .agents/skills .clickthrough clickthrough-tests)
cat <<EOF

Installed.$( [ "${CT_INSTALL_V1:-}" = 1 ] && printf ' (v1 preview: five skills; the gate judges the flows you list, not the whole app: docs/listed-flows.md)' ) Next:
  1. Check the runner can start (needs Python 3.11+ and PyYAML):
       $py .clickthrough/bin/ct.py doctor
     It exits 0 on a fresh install and names the next step in next_action.
  2. $commit
     Sessions only see what is on the branch they start from: merge it
     into your default branch (or start sessions on this branch).
  3. Open a NEW session (skills load when a session starts), one that did
     not build the product, and ask:
       "$ask"
     Add "auto" to run without stopping for your review.

From now on, building sessions run ct-ready-check before saying "done".
Cursor picks up the skills from .agents/skills/ and the rules from AGENTS.md
(installed by the codex, cursor and both modes).
Optional: if no README or spec says what the product is for, write it in
.clickthrough/flows.yaml (product.purpose).
EOF
