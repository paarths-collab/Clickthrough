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
```

It is deterministic, makes no network or model calls, and writes exactly one
file: `.clickthrough/applicability.yaml`, a proposal. It never edits
`coverage.yaml` or `flows.yaml` and never approves anything.

## Three answers, and why "cannot tell" is not "no"

| Answer | When | What it means for the audit |
|---|---|---|
| `applies` | At least one signal for the category was found. | Plan checks for it. |
| `does_not_apply` | No signal, **and** a positive reason holds (below). | Proposed as `not_applicable` with that reason. A person still has to accept it. |
| `cannot_tell` | No signal, and no positive reason. | Counts as **applies** until a person decides. Proposed as `untested`. |

The detector works from patterns. Not finding a pattern is not proof that the
thing is absent: the code may use a library it does not know, or do the work
in a way no pattern describes. So "does not apply" is only concluded from
something the detector can establish about the repository as a whole:

| Positive reason | Holds when |
|---|---|
| `no_ui` | The repository is positively classified as a library or command-line tool. All of these must hold: a recognised package manifest was found; no server web framework and no HTTP route or webhook was found (a server can render pages, so an API-only server is `cannot_tell`, not `no_ui`); no UI file of any kind (HTML, JSX/TSX, Vue, Svelte, Astro, server templates, PHP files that emit HTML, native app sources and layouts); no page in the `ct-inventory.py` code map; no web or native UI framework; no style sheets; and every scanned file is of a type the scan recognises as non-UI (source code in a non-UI language, documentation, configuration, data, build files, or an extensionless script starting with `#!`). One image, font or unknown file type is enough to leave the answer at `cannot_tell`. |
| `static_only` | There are UI files but no server or script code at all (no `.py`, `.js`, `.ts`, `.go`, `.rb`, `.sql`, ...): only HTML, styles and assets. Nothing can store data, call out, run jobs or check access. |

An empty repository has neither, so every category is `cannot_tell`. When
`no_ui` does not hold, the facts in the JSON output list why under
`blocked_by`, and the UI categories' reasons repeat it.

What `no_ui` establishes is narrow: within this repository, the scan found
nothing that could be a user interface and could account for every file. It
does not establish that the product has no interface somewhere else (see
Limits).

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
| `web_ui` | UI files and server-side templates: HTML, JSX/TSX, Vue, Svelte, Astro; ERB/Haml/Slim, Jinja/Django, Twig, Razor (`.cshtml`), Blade (`.blade.php`), Go templates (`.gohtml`, `.tmpl`, `.tpl`), JSP, Phoenix (`.heex`, `.eex`), Handlebars, Mustache, EJS, Pug, Mako, Velocity, FreeMarker (`.ftlh`), ASP.NET pages; PHP files that emit HTML markup; inventory pages; React, Vue, Svelte, Angular, Next, Streamlit, ... |
| `native_ui` | `.swift`, `.dart`, `.storyboard`, `.xib`, XAML, QML, Qt `.ui`, FXML; Android `res/layout` and `AndroidManifest.xml`; Jetpack Compose (`androidx.compose`, `@Composable`), SwiftUI/UIKit imports, Flutter, Electron, Tauri, React Native, Qt, Tk, Kivy, MAUI, WPF, WinForms |
| `responsive` | CSS `@media` width rules, `<meta name="viewport">`, a Tailwind config |
| `http_api` | inventory routes and webhooks; server web frameworks in any ecosystem: Express, Fastify, NestJS, Hapi; Flask, Django, FastAPI, Pyramid, Tornado; Rails, Sinatra, Hanami; Laravel, Symfony, Slim, CakePHP; Gin, Echo, Fiber, Chi; Spring Boot, Ktor, Micronaut, Quarkus, Javalin; Phoenix; ASP.NET Core; Actix, Axum, Rocket; Vapor, ... |
| `cli` | inventory commands; `argparse`, Click, Typer, Commander; `[project.scripts]`, `bin` |
| `auth` | NextAuth, Passport, Flask-Login, Devise, JWT and password-hash libraries; `login_required`, `current_user`, ... |
| `roles` | `user.role ==`, `is_admin`, `has_permission`, `tenant_id`, `org_id`, `workspace_id`; Casbin, CASL, Pundit; more than one persona in `.clickthrough/flows.yaml` |
| `persistence` | ORMs and drivers; `CREATE TABLE`, `INSERT INTO`; `.sql`, `.prisma` and migration files; inventory destructive writes |
| `outbound` | inventory outbound calls; HTTP clients; AWS, Google Cloud, Slack SDKs |
| `payments` | Stripe, Braintree, PayPal, Adyen, Paddle, ...; `stripe.`, `PaymentIntent` |
| `messaging` | inventory email sends; Twilio, SendGrid, Postmark, Resend, nodemailer, web push |
| `jobs` | inventory jobs; Celery, RQ, APScheduler, BullMQ, Sidekiq, node-cron, Temporal |
| `expiry` | `expires_at`, `expiresIn`, `ttl`, `max_age`, `*_EXPIRE*`, `trial_ends_at` |
| `upload` | `multipart/form-data`, `type="file"`, `request.files`, `UploadFile`; multer, busboy |
| `llm` | OpenAI, Anthropic, LangChain, Vercel AI SDK, Gemini, Mistral, Ollama, MCP SDKs; `input_schema`, `tool_choice`, `messages.create(`; inventory MCP tools |
| `flags` | LaunchDarkly, Unleash, GrowthBook, OpenFeature, ...; `feature_flags`, `FEATURE_*`; environment variables named `*_MODE`, `*_ENABLED`, `*_PROVIDER`, ... |
| `i18n` | i18next, react-intl, vue-i18n, Babel; `t('a.b')`, `gettext(`, `{% trans`; `.po` files and `locales/` folders |

Not scanned: test code (same rule as `ct-inventory.py`), minified files, and
vendored, dependency and generated folders (`node_modules`, `.venv`, `venv`,
`dist`, `build`, `out`, `target`, `.next`, `vendor`, `site-packages`,
`generated`, `third_party` and the rest of `ct-inventory.py`'s skip list).
Hidden folders are skipped except `.github`; `.clickthrough/flows.yaml` is read
only for its personas.

## The rule table

A category applies when any of its signals was found. Otherwise it does not
apply only when its positive reason holds; else the detector cannot tell.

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
- `capabilities`: every category with its decision, tool, doc and needs.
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
| 0 | Proposal written. |
| 1 | Invalid input: not a folder, or `coverage.yaml` / `flows.yaml` cannot be read or has the wrong shape. Nothing written. |
| 3 | Proposal written, and `coverage.yaml` marks a category not applicable that the signals say applies. |

## Limits

- **Pattern-based.** It matches names of libraries, imports, file types and a
  few code idioms. It does not run the product, resolve dynamic imports or
  follow configuration. A framework or provider it has no pattern for gives
  `cannot_tell`, never `does_not_apply`; for the UI categories the same holds
  for any file type it does not recognise.
- **It cannot understand intent.** It does not know what the product is for,
  which roles matter or which failures would hurt. A signal says code is
  present, not that it is reachable or important; a missing signal says
  nothing about features the product promises but has not built
  (`ct-discover` reads the intent for that).
- **False matches happen.** `expiry` in a form label or a scheduler used only
  by a build script raise signals. Read the evidence lines.
- **One repository at a time.** A UI or worker that lives in another
  repository is invisible: a library or command-line repository gets `no_ui`
  even when a web app elsewhere wraps it. The person reviewing the proposal
  knows this; the detector does not.
- **Coverage categories are fixed.** Only the eight categories `ct-check.py`
  accepts become `coverage.yaml` entries; the rest are planning guidance.
