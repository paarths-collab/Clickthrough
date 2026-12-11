# Which checks apply: `ct-applicable.py`

Clickthrough has many kinds of check: browser journeys, bad-day network
faults, accessibility, multi-user and permission steps, browser-clock time
steps, outcome probes, AI-agent trace checks, service doubles, pairwise
configuration cases, security flows. Not every project needs every one. A
static marketing site has no jobs to retry; a command-line library has no
screens to read with a screen reader. The rule is:

1. Look at the repository first and activate only what applies.
2. A person signs off on everything marked not applicable.

`ct-approve.py plan` covers the second half (see `docs/approved-rules.md`).
`ct-applicable.py` helps with the first: it reads the repository and says, for
each category, whether it applies, with the files and lines that show it, or
that it cannot tell. It never decides that a category does not apply; that
decision belongs to the person in the second step.

```bash
python3 .clickthrough/bin/ct-applicable.py            # readable table
python3 .clickthrough/bin/ct-applicable.py --json     # everything, as JSON
python3 .clickthrough/bin/ct-applicable.py --dry-run  # print it, write nothing
```

It reports framework and dependency signals (manifests, imports, file kinds),
not an environment inventory: a database driver counts as a `persistence`
signal without naming the database, and compose services are not listed.
Databases and services are identified by the agent skill (`ct-discover`, then
`ct-env` for the local stack), not by a deterministic tool
([release limits](release-limits.md)).

It is deterministic, makes no network or model calls, and writes exactly one
file: `.clickthrough/applicability.yaml`, a proposal. It refuses to write when
`.clickthrough` or that file is a symbolic link (a link committed in a
repository could point anywhere), and writes through a temporary file in the
same folder. With `--dry-run` it writes nothing (use it on a read-only checkout
or someone else's repository). It never edits `coverage.yaml` or `flows.yaml`
and never approves anything.

## Two answers and a suggestion: why "cannot tell" is not "no"

| Answer | When | What it means for the audit |
|---|---|---|
| `applies` | At least one signal for the category was found. | Plan checks for it. The evidence is listed. |
| `cannot_tell` | No signal was found. | Counts as **applies** until a person decides. Proposed as `untested`. |
| `cannot_tell` with `suggestion: likely does not apply` | No signal, **and** a positive reason holds (below), with its evidence. | Still `cannot_tell`, still proposed as `untested`. The row carries `suggestion_reason`, the evidence and `to_confirm`: only a person may rule the category out. |

The detector works from patterns. Not finding a pattern is not proof that the
thing is absent: the code may use a library it does not know, or do the work
in a way no pattern describes. A wrong "does not apply" is the serious
mistake, because it removes checks. So the tool never answers
`does_not_apply` and never proposes `status: not_applicable`, in the table,
the JSON or the written proposal. Where it can establish something about the
repository as a whole that makes a category unlikely, it says so as advice,
with the files that establish it.

The suggestion is an allow-list. A positive reason holds only when every file
and folder in the project was walked and each one is positively one of a short
list of inert kinds. Anything else means no suggestion, and is named under
`blocked_by`: a skipped folder (`out`, `target`, `env`, `vendor`,
`generated`, a hidden folder), a symbolic link (never followed), a folder that
cannot be listed, a test or story file, a dot file not on the list
(`.htaccess`), a PowerShell, batch or other script the scan has no patterns
for, a CI workflow, a file that is not UTF-8 (or UTF-16/32 with a byte-order
mark), a file over the size limit or with lines over 600 characters, a file of
any other type, and anything that is not a regular file. A named pipe, socket,
device or link to one is never opened, anywhere: not by the walk, not by the
code map, and not at `.clickthrough/coverage.yaml` or `flows.yaml` (there it is
invalid input, exit 1). When unsure, a signal counts as present: a template holding any
element is a page, and a string with a SQL statement is never read as a
regular expression.

Folders left out without blocking: version control (`.git`), installed
dependencies (`node_modules`, `.venv`, `venv`, `site-packages`), caches,
editor settings, and this tool's own `.clickthrough` and `clickthrough-tests`.
Build output (`dist`, `build`, `.next`, `out`, `target`, `coverage`, ...) is
not read but is named under `blocked_by`: a committed build can hold the whole
UI, bundled scripts and forms included. `bin/` is read like any other folder.

| Positive reason (for the suggestion) | Holds when (every file is one of these) | Evidence listed |
|---|---|---|
| `no_ui` | The repository is positively classified as a library or command-line tool: a recognised package manifest; a command-line entry point or background worker; no server web framework or HTTP handler (including `http.server`, Go `net/http`, Node `createServer`, `Deno.serve`, `Bun.serve`, edge `fetch` handlers); no UI file, UI, game or terminal toolkit, site generator, markup written by code or style sheet. Every file is one of: source in a language the scan reads (Python, JavaScript/TypeScript, Go, Ruby, Rust, Java/Kotlin, C#, PHP, shell, ...), read in full; an extensionless `#!` script naming one of those languages; a manifest whose every declared dependency the scan knows (`requirements*.txt`, `pyproject.toml`, `Cargo.toml`, `package.json`, `Gemfile` and `go.mod` are parsed; other manifests block); configuration and data (`.json`, `.toml`, `.yaml` outside CI workflows, `.ini`, `.cfg`, `.xml`, `.csv`, ...); plain text, documentation and licences; test files read in full that show no interface or server. A declared dependency the scan has no entry for could be a UI toolkit, so it blocks. | The manifest and the command-line or worker lines. |
| `static_only` | Every file is one of: a plain page (`.html`, `.htm`, `.xhtml`), decoded in full, with no `<script>`, no `on...=` event handler, no `<form>` at all, no `formaction`, no `javascript:` URL and no `<iframe>`, `<object>` or `<embed>`; CSS; an SVG with none of those; media, captions, archives and feeds (`.png`, `.jpg`, `.webp`, `.ico`, fonts, `.mp4`, `.mov`, `.m4a`, `.mp3`, `.vtt`, `.srt`, `.zip`, `.tar.gz`, `.rss`, `.atom`, `.webmanifest`, ...); plain text, Markdown and licences (a file named `LICENSE...` or `COPYING...` counts as one only with no extension or a text one: `license.php` is read as PHP), `CNAME`, `sitemap.xml`, `.gitignore`, `.nojekyll`, `Thumbs.db`. Not PDF or office documents: they can carry scripts and forms. Not templates, components, Sass, manifests, YAML or JSON: something builds or serves them. | The plain pages. |

An empty repository has neither, so every category is `cannot_tell` with no
suggestion. When a reason does not hold, the facts in the JSON output always
list at least one reason under `blocked_by` (a user interface that was found,
no plain page at all, ...), and the affected categories' reasons repeat it.

What `no_ui` establishes is narrow: within this repository, the scan found
an interface that is not a user interface, nothing that could be one, and
could account for every file. It does not establish that the product has no
interface somewhere else (see Limits).

Three categories also need something to exercise them. Multi-user and
security need a user interface or a server (`web_ui`, `native_ui`, a possible
UI, or `http_api`); time and expiry needs a user interface, because a server
alone has no browser clock to move (the row's reason says which surface was
missing). An SDK's `organization_id` parameter or a cache's `ttl` is not a
flow, so without one of those the answer is `cannot_tell` rather than
`applies`.

The `ct-inventory.py` code map reads whole files. It is given only regular
files in folders this scan reads, and each file gets five seconds (where the
platform has interval timers; not on Windows). A file that takes longer, or
that the code map cannot handle (deeply nested source, a `vercel.json` of an
unexpected shape), is left out and named under `scanned.code_map_left_out`
and in a note under the table; the code map goes on from the next file and
everything found in every other file still counts, however many files are left
out. A time-out always ends the file or joining step being read, never one
that has finished or not yet started, so no file is skipped without being
named. Losing a file's code-map signals can only turn an `applies` into a `cannot_tell`, never
the reverse. A manifest that is valid but not of the expected shape (a
`package.json` that is a list, a `pyproject.toml` whose `project` is not a
table) has its dependencies treated as not listed. A value read from
`coverage.yaml` or `flows.yaml` that is a list or mapping where a name belongs
is named in messages (`<a list>`), never written out: YAML aliases let a file
of a few hundred bytes describe billions of elements.

## Signals

Each signal records every file and line that raised it (the first eight per
signal are shown in each category). Line numbers count `\n` only (`\r\n` and
`\r` as one), as `ct-inventory.py` does: a form feed or U+2028 does not start a
new line. Sources: dependency manifests (`package.json` dependencies, every
one on a line, also in a file written on one line, `requirements*.txt`, `pyproject.toml`, `setup.cfg`, `setup.py`,
`Pipfile`, `Gemfile`, `go.mod`, `Cargo.toml`, `composer.json`, `pom.xml`,
`build.gradle(.kts)`, `build.sbt`, `*.csproj`, `mix.exs`, `pubspec.yaml`,
`Package.swift`), import lines (in Python every name of `import a, b`, imports after `try:` or
`;`, and `importlib.import_module("x")` / `__import__("x")`), a short list of
code patterns, file types, and the `ct-inventory.py` code map.

| Signal | Raised by (examples) |
|---|---|
| `web_ui` | UI files and server-side templates: HTML, JSX/TSX, Vue, Svelte, Astro; ERB/Haml/Slim, Jinja/Django, Twig, Razor (`.cshtml`), Blade (`.blade.php`), Go templates (`.gohtml`), JSP, Phoenix (`.heex`, `.eex`), Handlebars, EJS, Pug, Mako, FreeMarker (`.ftlh`), ASP.NET pages; generic template files (`.j2`, `.jinja`, `.tpl`, `.tmpl`, `.mustache`, `.liquid`, ...) only when the name says HTML (`page.html.j2`) or the file holds markup, because most are configuration templates; PHP files that emit HTML markup; inventory pages; React, Vue, Svelte, Angular, Next, Streamlit, ... |
| `native_ui` | `.storyboard`, `.xib`, XAML, QML, Qt `.ui`, FXML; Android `res/layout` and `AndroidManifest.xml`; in Kotlin, Java, Swift or Dart code: Jetpack Compose (`androidx.compose`, `@Composable`), Swift imports of SwiftUI, UIKit, AppKit, Cocoa, WatchKit, TVUIKit, SpriteKit, SceneKit or RealityKit; Dart imports of `package:flutter...`, `dart:html`, `dart:ui`, AngularDart or `package:web`; Flutter, Electron, Tauri, React Native, Qt, Tk, Kivy, MAUI, WPF, WinForms, wxPython, CustomTkinter, Dear PyGui, GTK, Fyne, Gio, egui, iced, Slint, Wails. A `.swift` or `.dart` file alone is not a UI (command-line tools and servers are written in both). |
| `ui_hint` | A possible user interface the categories cannot confirm: markup written by code (`<html`, `<body`, `<form` in a source string), game and terminal toolkits (pygame, pyglet, arcade, Textual, urwid, prompt-toolkit, curses, Bubble Tea, tview, Ratatui, ...; `.mainloop()`, `ShowAndRun()`, `ui.run(`), static site generators (MkDocs, Sphinx, Docusaurus, Hugo, Jekyll, Eleventy, mdBook configuration), and `<script>` in a page. It raises nothing on its own; it blocks `no_ui` and `static_only` and counts as a surface (below). |
| `responsive` | CSS `@media` width rules, `<meta name="viewport">`, a Tailwind config |
| `http_api` | inventory routes and webhooks; server web frameworks in any ecosystem: Express, Fastify, NestJS, Hapi; Flask, Django, FastAPI, Pyramid, Tornado; Rails, Sinatra, Hanami; Laravel, Symfony, Slim, CakePHP; Gin, Echo, Fiber, Chi; Spring Boot, Ktor, Micronaut, Quarkus, Javalin; Phoenix; ASP.NET Core; Actix, Axum, Rocket; Vapor, ...; standard-library and framework-less servers: `http.server`, `BaseHTTPRequestHandler`, `HTTPServer(`, Go `http.HandleFunc(`/`http.ListenAndServe(`, Node `http.createServer(`, `Deno.serve`, `Bun.serve`, edge workers (`addEventListener('fetch'`, `export default { fetch(`, Wrangler) |
| `cli` | inventory commands; `argparse`, Click, Typer, Commander; `[project.scripts]`, `bin` |
| `auth` | NextAuth, Passport, Flask-Login, Devise, JWT and password-hash libraries; `login_required`, `current_user`, ... |
| `roles` | `user.role ==`, `is_admin`, `has_permission`, `tenant_id`, `org_id`, `workspace_id`; Casbin, CASL, Pundit; more than one persona in `.clickthrough/flows.yaml` |
| `persistence` | ORMs and drivers; `CREATE TABLE`, `INSERT INTO`; `.sql`, `.prisma` and migration files; inventory destructive writes to stored data (SQL `DELETE FROM`, `TRUNCATE`, `DROP TABLE`, `deleteMany`, `delete_many`, `.remove({`), not `.delete(` on a set or map. Redis counts only when no job queue (Celery, RQ, BullMQ, Sidekiq, ...) uses it as its broker. |
| `outbound` | inventory outbound calls (`fetch(` only with a literal `http(s)://` URL: a relative or computed URL is the page calling its own server); HTTP clients; AWS, Google Cloud, Slack SDKs; a form posting to another site |
| `payments` | Stripe, Braintree, PayPal, Adyen, Paddle, ...; `stripe.`, `PaymentIntent` |
| `messaging` | inventory email sends; Twilio, SendGrid, Postmark, Resend, nodemailer, web push |
| `jobs` | inventory jobs (a `setInterval` timer only in a file named like a worker, job, cron, queue or scheduler: in a page it is animation); Celery, RQ, APScheduler, BullMQ, Sidekiq, node-cron, Temporal |
| `expiry` | `expires_at`, `expiresIn`, `ttl`, `max_age`, `*_EXPIRE*`, `trial_ends_at` |
| `upload` | `multipart/form-data`, `type="file"`, `request.files`, `UploadFile`; multer, busboy |
| `llm` | OpenAI, Anthropic, LangChain, Vercel AI SDK, Gemini, Mistral, Ollama, MCP SDKs; `input_schema`, `tool_choice`, `messages.create(`; inventory MCP tools |
| `flags` | LaunchDarkly, Unleash, GrowthBook, OpenFeature, ...; `feature_flags`, `FEATURE_*`; environment variables with a whole word `MODE`, `ENABLED`, `PROVIDER`, `BACKEND`, `REGION`, `PLAN`, ... in their name (`SEARCH_MODE`, not `EMBED_MODEL`), and only when at least two different ones are read: one setting is not a combination |
| `i18n` | i18next, react-intl, vue-i18n, Babel; `t('a.b')`, `gettext(`, `{% trans`; `.po` files and `locales/` folders |

A match is not counted when it is only mentioned, not used:

- on a source line that is only a comment (`# ...`, `// ...`, `/* ... */`);
- inside a quoted string that is a regular expression (it has escapes such as
  `\b`, a `(?:`, `(?=`, `(?!`, `(?<` or `(?P` group, or `a|b` alternation; a
  SQL placeholder such as `VALUES (?, ?)` or cast such as `(?::jsonb)` is not
  one, and a string holding a written-out SQL statement always counts);
- inside a run of three or more quoted names separated by commas (a table of
  names: a tool's own pattern lists, a fixture, documentation).

So the detector run on its own repository does not find payments, messaging or
uploads in its pattern tables.

Not read for signals (and, apart from the silent folders above, named under
`blocked_by` as not inert): test code (same rule as `ct-inventory.py`; read
only to check it shows no interface or server), minified files, the rest of
the skip list (`ct-inventory.py`'s `dist`, `build`, `out`, `target`, `env`, `obj`, `vendor`
and hidden folders other than `.github`, plus `generated`, `third_party` and
`_build`, which this scan adds; `ct-inventory.py` run on its own still reads
`generated` and `third_party` and lists what it finds there), generated
API documentation pages (pdoc, Sphinx, Javadoc, TypeDoc, Doxygen, rustdoc,
...), generic templates that hold no element (configuration and code
templates; each one is read to decide), and development requirements files
(`requirements-dev.txt`, `requirements-test.txt`, `requirements-docs.txt`,
...), whose dependencies are tools, not the product. Generated source files (a generator's header in the
first lines: `@generated`, `Code generated ... DO NOT EDIT`, `This file was
auto-generated`, `auto-generated by ...`) and TypeScript declaration files
(`.d.ts`) are still read, but only for what could block a suggestion (a UI, a
possible UI or a server); their parameter names raise nothing else. The
header check applies to source files only: a page, a manifest (a pip-compile or
uv `requirements.txt`) or a word in prose ("the auto-generated reports") is
read in full. Hidden folders are skipped except `.github`;
`.clickthrough/flows.yaml` is read only for its personas.

## The rule table

A category applies when any of its signals was found (for multi-user, time
and expiry, and security, only when there is also a surface to exercise them;
see above). Otherwise the detector cannot tell; when the category's positive
reason holds with evidence, the row adds the suggestion "likely does not
apply" for a person to confirm.

| Category | Coverage category | Applies if any of | Suggests "likely does not apply" if | Covered by | Needs |
|---|---|---|---|---|---|
| Browser journeys | (flows) | `web_ui` | `no_ui` | `ct.py init/check/verify`, `docs/quickstart.md` | browser, running stack |
| Accessibility | `accessibility` | `web_ui`, `native_ui` | `no_ui` | accessibility steps, `docs/quickstart.md` | browser, running stack |
| Phone size, zoom, touch | `devices` | `responsive`, `native_ui` | `no_ui` | journeys at phone size, `skills/ct-patterns` | browser, running stack |
| API endpoint flows | (flows) | `http_api` | `static_only` | `skills/ct-catalog` | running stack |
| CLI command flows | (flows) | `cli` | `static_only` | `skills/ct-catalog` | local process |
| Bad-day network faults | `recovery` | `persistence`, `http_api` | `static_only` | fault steps, `docs/quickstart.md`; `ct-double.py` scenarios | browser, running stack, writable test data |
| Concurrency | `concurrency` | `persistence` | `static_only` | `together` steps, `docs/multi-user.md` | browser, running stack, writable test data |
| Background jobs | `background` | `jobs` | `static_only` | job flows, `skills/ct-catalog` | running stack with workers, writable test data |
| Upgrades | `upgrades` | `persistence` | `static_only` | previous-version data flows (no dedicated tool), `skills/ct-patterns` | running stack, previous-version data |
| Performance | `performance` | `http_api`, `persistence` | never | none yet: agree limits, then measure | running stack, representative data |
| External services | `external_services` | `outbound`, `payments`, `messaging` | `static_only` | `ct-double.py`, `docs/service-doubles.md` | running stack, provider sandbox for a pass |
| Multi-user, permissions, tenants | (flows) | `auth`, `roles` | `static_only` | `actors`/`denied` steps, `docs/multi-user.md` | browser, running stack, two or more test accounts |
| Time and expiry | (flows) | `expiry`, `jobs` | `static_only` | `clock_install`/`clock_advance`, `docs/multi-user.md` | browser, running stack |
| Outcome probes | (flows) | `persistence`, `messaging`, `upload` | `static_only` | probes, `docs/outcome-checks.md` | running stack, writable test data |
| AI-agent trace checks | (flows) | `llm` | `static_only` | `ct-trace.py`, `docs/ai-checks.md` | recorded agent traces |
| Configuration combinations | (flows) | `flags` | `static_only` | `ct-pairs.py`, `docs/pairwise.md` | one run per combination |
| Security flows | (flows) | `http_api`, `auth`, `roles`, `upload`, `llm` | `static_only` | `skills/ct-security` | running stack, two or more test accounts |
| Localization | (flows) | `i18n` | never | journeys per locale | browser, running stack |

Categories with a coverage category become proposed entries for
`coverage.yaml`. The others are listed under `capabilities` in the proposal:
they say which tools and steps to plan flows with.

The table lives in `RULES` at the top of the script. Change it there and here
together.

## From proposal to approved plan

`.clickthrough/applicability.yaml` holds:

- `coverage_proposal`: one entry per coverage category, shaped like a
  `coverage.yaml` check (`id`, `category`, `status`, `flows`, `expected`), plus
  `proposed`, `why` and `evidence`. Every entry is `status: untested`, and
  none has a `reason`: the proposal never rules a category out. An entry with
  a suggestion also has `suggestion`, `suggestion_reason` and `to_confirm`.
- `capabilities`: every category with its decision, reason, suggestion,
  evidence, tool, doc and needs (also for categories with no coverage entry).
- `disagreements_with_coverage`: the comparison below, or `null` when there is
  no `coverage.yaml` yet.

A person reads it, then copies the entries they accept into
`.clickthrough/coverage.yaml` (splitting them into specific checks and
rewriting `expected` for the product). Marking a check not applicable is
their decision alone, suggested or not: they set `status: not_applicable` and
write their own `reason` (a suggestion's evidence can help them write it, but
it is not copied in for them). Then they approve the plan, which records who
approved it and pins every not-applicable entry and its reason:

```bash
python3 .clickthrough/bin/ct-approve.py plan --by "product owner, in chat"
```

The proposal itself is not an approval and the release gate does not read it.

## Comparing with an existing `coverage.yaml`

When `.clickthrough/coverage.yaml` exists, each check is compared with the
decision for its category:

| coverage.yaml | Detector | Reported as |
|---|---|---|
| `not_applicable` | `applies` | **Contradiction**, with the evidence. Exit 3. This is the important one: something was skipped that the code says is there. |
| `not_applicable` | `cannot_tell` | Note: the skip rests on the person's decision alone. |
| anything else | `cannot_tell` with a suggestion | Note: the detector suggests it likely does not apply; a person must confirm before marking it not applicable. |
| category missing | any | Note. |

A contradiction is not automatically right. The signal may be a false match
(a variable called `ttl` in a script that never expires anything). Either fix
the coverage entry, or keep it and write in its reason why the signal does not
mean what it seems; the person approving the plan sees both.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Proposal written (with `--dry-run`: printed, nothing written). |
| 1 | Invalid input: not a folder, or `coverage.yaml` / `flows.yaml` is not a regular file, cannot be read, is nested too deeply or has the wrong shape (including a check whose `id`, `category` or `status` is not a single name). Nothing written. |
| 2 | The proposal cannot be written, for example the folder is read-only, or `.clickthrough` or `.clickthrough/applicability.yaml` is a symbolic link. A one-line message names the folder and suggests `--dry-run`; nothing is left behind. The result is still printed. |
| 3 | `coverage.yaml` marks a category not applicable that the signals say applies. This wins over 2: the contradiction is printed (and listed in `--json`) even when the proposal could not be written. |

## Limits

- **Pattern-based.** It matches names of libraries, imports, file types and a
  few code idioms. It does not run the product, resolve dynamic imports or
  follow configuration. A framework or provider it has no pattern for usually
  gives `cannot_tell`, and any file type it does not recognise keeps the UI
  categories at `cannot_tell`. A declared dependency it has no entry for blocks `no_ui`,
  but an undeclared import cannot be checked: a command-line repository whose
  code draws a window with a library that is neither declared nor known (a
  vendored copy, a system package) would still get the `no_ui` suggestion.
  Server code the patterns miss (a standard-library server in a language
  without a pattern, a server started from a Makefile or a compose file) can
  do the same. That is why a suggestion lists the evidence it rests on, and
  why only a person can turn it into a not-applicable entry.
- **Suggestions are rare by design.** Most real repositories carry a CI
  workflow, a Dockerfile, a test folder or a dependency the scan does not
  know, and each of those means no suggestion. Only a plain static site or a
  small, fully read command-line tool gets one; a person closes the rest.
- **Build output is not read.** `dist/`, `build/` and similar folders give no
  signals, so a project whose only copy of its scripts is there gets
  `cannot_tell` rather than `applies`. They also mean no suggestion.
- **It cannot understand intent.** It does not know what the product is for,
  which roles matter or which failures would hurt. A signal says code is
  present, not that it is reachable or important; a missing signal says
  nothing about features the product promises but has not built
  (`ct-discover` reads the intent for that).
- **False matches happen.** `expiry` in a form label, a scheduler used only
  by a build script, or a small `http.server` in a release script raise
  signals. Sample apps, examples and fixtures inside the repository look like
  the product: a repository that ships demo apps gets their categories. Read
  the evidence lines. False matches only ever add checks or `applies`; they
  never remove one.
- **One repository at a time.** A UI or worker that lives in another
  repository is invisible: a command-line repository gets the `no_ui`
  suggestion even when a web app elsewhere wraps it. The person reviewing the proposal knows this;
  the detector does not.
- **Libraries are mostly `cannot_tell`.** A library with no command-line
  entry point or worker gets no `no_ui` suggestion: nothing positive shows it
  has no interface, so the UI categories stay open for a person to close.
- **Coverage categories are fixed.** Only the eight categories `ct-check.py`
  accepts become `coverage.yaml` entries; the rest are planning guidance.
