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
`ct-applicable.py` covers the first: it reads the repository and proposes, for
each category, whether it applies and why, with the files and lines that
decided it.

```bash
python3 .clickthrough/bin/ct-applicable.py            # readable table
python3 .clickthrough/bin/ct-applicable.py --json     # everything, as JSON
python3 .clickthrough/bin/ct-applicable.py --dry-run  # print it, write nothing
```

It is deterministic, makes no network or model calls, and writes exactly one
file: `.clickthrough/applicability.yaml`, a proposal. With `--dry-run` it
writes nothing (use it on a read-only checkout or someone else's repository).
It never edits `coverage.yaml` or `flows.yaml` and never approves anything.

## Three answers, and why "cannot tell" is not "no"

| Answer | When | What it means for the audit |
|---|---|---|
| `applies` | At least one signal for the category was found. | Plan checks for it. |
| `does_not_apply` | No signal, **and** a positive reason holds (below), **and** that reason's evidence is listed. | Proposed as `not_applicable` with that reason and its evidence. A person still has to accept it. |
| `cannot_tell` | No signal, and no positive reason with evidence. | Counts as **applies** until a person decides. Proposed as `untested`. |

The detector works from patterns. Not finding a pattern is not proof that the
thing is absent: the code may use a library it does not know, or do the work
in a way no pattern describes. A wrong "does not apply" is the serious
mistake, because it removes checks; a wrong "cannot tell" only asks a person.
So "does not apply" is only concluded from something the detector can
establish about the repository as a whole, and only with the files that
establish it listed as the row's evidence. A proposal never contains a
`not_applicable` entry with an empty evidence list; with no evidence the
answer is `cannot_tell`.

A "does not apply" also rests only on files that were read. A file the scan
skipped or could not read in full never counts as evidence of absence: a file
over the size limit, a file with lines over 600 characters, source in a
language the scan has no patterns for (Perl, Lua, R, Haskell, Erlang, ...), or
a file of a type it does not read. Each of these blocks both positive reasons
and is listed under `blocked_by`.

| Positive reason | Holds when | Evidence listed |
|---|---|---|
| `no_ui` | The repository is positively classified as a library or command-line tool. All of these must hold: a recognised package manifest; a positive sign of another interface, a command-line entry point or a background worker (a library with neither is `cannot_tell`: the absence of a user interface is not established); no server web framework and no HTTP handler, including standard-library and framework-less servers (`http.server`, `BaseHTTPRequestHandler`, Go `net/http`, Node `http.createServer`, `Deno.serve`, `Bun.serve`, an edge worker's `fetch` handler); no UI file of any kind (HTML, JSX/TSX, Vue, Svelte, Astro, server templates, PHP files that emit HTML, native app sources and layouts); no page in the `ct-inventory.py` code map; no web, native, game or terminal UI toolkit and no static site generator; no markup written by code (`<html`, `<body`, `<form` in a string); no style sheets; and every file was read and is of a type the scan recognises as non-UI. Extensionless `#!` scripts are read as the language they name (Python, Node, Ruby, shell, PHP); one naming another interpreter blocks `no_ui`. One image, font, unknown file type, unread file or source in another language is enough to leave the answer at `cannot_tell`. | The manifest and the command-line or worker lines. |
| `static_only` | Every UI file is a plain page (`.html`, `.htm`, `.xhtml`), read whole; there is no server or script code at all (no `.py`, `.js`, `.ts`, `.mts`, `.go`, `.rb`, `.sql`, extensionless `#!` script, source in another language, ...); no `<script>` in any page (inline or with `src`, on any line however long); no form posting to another site (`action="https://..."` or `"//host/..."`, also when the tag spans several lines); and no file of an unknown type other than images, fonts and media. Templates and components (JSP, Liquid, Jinja, JSX, Vue, ...) are rendered by a server or a build, so they are never static. A page script can sign people in, store data with a hosted backend or call out; a form can send data elsewhere. | The static pages. |

An empty repository has neither, so every category is `cannot_tell`. When a
reason does not hold, the facts in the JSON output list why under
`blocked_by`, and the affected categories' reasons repeat it.

What `no_ui` establishes is narrow: within this repository, the scan found
an interface that is not a user interface, nothing that could be one, and
could account for every file. It does not establish that the product has no
interface somewhere else (see Limits).

Three categories also need something to exercise them. Multi-user and
security need a user interface or a server (`web_ui`, `native_ui`, a possible
UI, or `http_api`); time and expiry needs a user interface. An SDK's
`organization_id` parameter or a cache's `ttl` is not a flow, so without one
of those the answer is `cannot_tell` rather than `applies`.

## Signals

Each signal records every file and line that raised it (the first eight per
signal are shown in each category). Sources: dependency manifests (`package.json`
dependencies, `requirements*.txt`, `pyproject.toml`, `setup.cfg`, `setup.py`,
`Pipfile`, `Gemfile`, `go.mod`, `Cargo.toml`, `composer.json`, `pom.xml`,
`build.gradle(.kts)`, `build.sbt`, `*.csproj`, `mix.exs`, `pubspec.yaml`,
`Package.swift`), import lines, a short list of code patterns, file types, and
the `ct-inventory.py` code map.

| Signal | Raised by (examples) |
|---|---|
| `web_ui` | UI files and server-side templates: HTML, JSX/TSX, Vue, Svelte, Astro; ERB/Haml/Slim, Jinja/Django, Twig, Razor (`.cshtml`), Blade (`.blade.php`), Go templates (`.gohtml`), JSP, Phoenix (`.heex`, `.eex`), Handlebars, EJS, Pug, Mako, FreeMarker (`.ftlh`), ASP.NET pages; generic template files (`.j2`, `.jinja`, `.tpl`, `.tmpl`, `.mustache`, `.liquid`, ...) only when the name says HTML (`page.html.j2`) or the file holds markup, because most are configuration templates; PHP files that emit HTML markup; inventory pages; React, Vue, Svelte, Angular, Next, Streamlit, ... |
| `native_ui` | `.storyboard`, `.xib`, XAML, QML, Qt `.ui`, FXML; Android `res/layout` and `AndroidManifest.xml`; in Kotlin, Java, Swift or Dart code: Jetpack Compose (`androidx.compose`, `@Composable`), SwiftUI/UIKit/AppKit imports, `package:flutter`; Flutter, Electron, Tauri, React Native, Qt, Tk, Kivy, MAUI, WPF, WinForms. A `.swift` or `.dart` file alone is not a UI (command-line tools and servers are written in both). |
| `ui_hint` | A possible user interface the categories cannot confirm: markup written by code (`<html`, `<body`, `<form` in a source string), game and terminal toolkits (pygame, pyglet, arcade, Textual, urwid, prompt-toolkit, ...), static site generators (MkDocs, Sphinx, Docusaurus, Hugo, Jekyll, Eleventy, mdBook configuration), and `<script>` in a page. It raises nothing on its own; it blocks `no_ui` and `static_only` and counts as a surface (below). |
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
  SQL placeholder such as `VALUES (?, ?)` is not one);
- inside a run of three or more quoted names separated by commas (a table of
  names: a tool's own pattern lists, a fixture, documentation).

So the detector run on its own repository does not find payments, messaging or
uploads in its pattern tables.

Not scanned: test code (same rule as `ct-inventory.py`), minified files, and
vendored, dependency and generated folders (`node_modules`, `.venv`, `venv`,
`dist`, `build`, `out`, `target`, `.next`, `vendor`, `site-packages`,
`generated`, `_generated`, `third_party` and the rest of `ct-inventory.py`'s
skip list). Also ignored: generated API documentation pages (pdoc, Sphinx,
Javadoc, TypeDoc, Doxygen, rustdoc, ...), generic templates that hold no
markup (configuration and code templates; each one is read to decide), and
development requirements files (`requirements-dev.txt`,
`requirements-test.txt`, `requirements-docs.txt`, ...), whose dependencies are
tools, not the product. Generated source files (a generator's header in the
first lines: `@generated`, `Code generated ... DO NOT EDIT`, `This file was
auto-generated`, `auto-generated by ...`) and TypeScript declaration files
(`.d.ts`) are still read, but only for what could block a "does not apply" (a
UI, a possible UI or a server); their parameter names raise nothing else. The
header check applies to source files only: a page, a manifest (a pip-compile or
uv `requirements.txt`) or a word in prose ("the auto-generated reports") is
read in full. Hidden folders are skipped except `.github`;
`.clickthrough/flows.yaml` is read only for its personas.

## The rule table

A category applies when any of its signals was found (for multi-user, time
and expiry, and security, only when there is also a surface to exercise them;
see above). Otherwise it does not apply only when its positive reason holds
with evidence; else the detector cannot tell.

| Category | Coverage category | Applies if any of | Does not apply if | Covered by | Needs |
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
  `proposed`, `why` or `reason`, and `evidence`. A `does_not_apply` category is
  proposed as `status: not_applicable` with the positive reason; `applies` and
  `cannot_tell` are proposed as `status: untested`.
- `capabilities`: every category with its decision, reason, evidence, tool,
  doc and needs (the evidence for a `does_not_apply` is listed here too, also
  for categories with no coverage entry).
- `disagreements_with_coverage`: the comparison below, or `null` when there is
  no `coverage.yaml` yet.

A person reads it, then copies the entries they accept into
`.clickthrough/coverage.yaml` (splitting them into specific checks and
rewriting `expected` for the product), and marks not applicable anything they
know does not apply, including `cannot_tell` entries the detector could not
rule out. Then they approve the plan, which pins every not-applicable entry
and its reason:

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
| anything else | `does_not_apply` | Note: it could be marked not applicable. |
| category missing | any | Note. |

A contradiction is not automatically right. The signal may be a false match
(a variable called `ttl` in a script that never expires anything). Either fix
the coverage entry, or keep it and write in its reason why the signal does not
mean what it seems; the person approving the plan sees both.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Proposal written (with `--dry-run`: printed, nothing written). |
| 1 | Invalid input: not a folder, or `coverage.yaml` / `flows.yaml` cannot be read or has the wrong shape (including a check whose `id`, `category` or `status` is not a single name). Nothing written. |
| 2 | The proposal cannot be written, for example the folder is read-only. A one-line message names the folder and suggests `--dry-run`; nothing is left behind. |
| 3 | Proposal written (or printed), and `coverage.yaml` marks a category not applicable that the signals say applies. |

## Limits

- **Pattern-based.** It matches names of libraries, imports, file types and a
  few code idioms. It does not run the product, resolve dynamic imports or
  follow configuration. A framework or provider it has no pattern for usually
  gives `cannot_tell`, and any file type it does not recognise keeps the UI
  categories at `cannot_tell`. It cannot rule out an unknown framework written
  in a recognised language: a command-line repository whose `.js` files
  quietly render a UI with a library the detector does not know would get
  `no_ui`. That is why `does_not_apply` always lists the evidence it rests on,
  and why a person accepts it.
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
  never produce `does_not_apply`.
- **One repository at a time.** A UI or worker that lives in another
  repository is invisible: a command-line repository gets `no_ui` even when a
  web app elsewhere wraps it. The person reviewing the proposal knows this;
  the detector does not.
- **Libraries are mostly `cannot_tell`.** A library with no command-line
  entry point or worker does not get `no_ui`: nothing positive shows it has
  no interface, so the UI categories stay open for a person to close.
- **Coverage categories are fixed.** Only the eight categories `ct-check.py`
  accepts become `coverage.yaml` entries; the rest are planning guidance.
