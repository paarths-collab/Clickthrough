#!/usr/bin/env python3
"""Propose which Clickthrough check categories apply to a repository, and why.

Usage:
    python3 ct-applicable.py [PROJECT_DIR] [--json] [--dry-run]

Reads the repository (and the ct-inventory.py code map), records which signals
it found with file and line, and maps them to check categories with the rule
table in RULES. Each category is "applies", "does not apply" or "cannot tell".
"Does not apply" needs a positive reason with evidence, and the proposal lists
that evidence; without it the answer is "cannot tell". For the UI categories the
reason is a command-line entry point or background worker in a repository with a
recognised package manifest, no server or HTTP handler (framework or standard
library), no UI files, templates, UI, game or terminal toolkit, no markup written
by code, and every scanned file of a recognised non-UI type. For the other
categories it is a site of static pages only: no script files, no page scripts
and no form posting to another site. A signal that is merely absent gives
"cannot tell", which counts as applies until a person decides.

Writes one file, .clickthrough/applicability.yaml: a proposal for a person to
review (--dry-run prints the result and writes nothing). It never edits coverage.yaml or flows.yaml and never approves anything.
After review, a person copies the entries they accept into coverage.yaml and
runs ct-approve.py plan. See docs/applicability.md.

Deterministic, no network, no model calls. Pattern-based: it cannot tell what
the product is for, and it misses what it has no pattern for.

Exit 0: proposal written (or printed, with --dry-run). 1: invalid input. 2: the
proposal could not be written (for example a read-only folder); nothing was
changed. 3: the existing coverage.yaml marks a category not applicable that the
signals say applies.
"""
import argparse
import importlib.util
import json
import os
import re
import sys

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.exit("PyYAML is required: python3 -m pip install pyyaml")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True   # installed in the project's .clickthrough/bin: a run must not leave __pycache__ there
_spec = importlib.util.spec_from_file_location("ct_inventory", os.path.join(HERE, "ct-inventory.py"))
inventory = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(inventory)

# Vendored, dependency and generated folders, on top of ct-inventory's list.
SKIP_DIRS = set(inventory.SKIP_DIRS) | {"site-packages", "bower_components", "jspm_packages", "_build",
                                        "generated", "__generated__", "_generated", "third_party", "third-party"}
WEB_UI_EXT = {".html", ".htm", ".xhtml", ".jsx", ".tsx", ".vue", ".svelte", ".astro", ".marko",
              # server-side templates: Rails, Handlebars/Mustache/EJS/Pug, Jinja/Django, Twig, Razor, Blade,
              # Go html/template, JSP, Phoenix, Mako, Velocity, FreeMarker, ASP.NET, Tera
              ".erb", ".rhtml", ".haml", ".slim", ".hbs", ".handlebars", ".mustache", ".ejs", ".pug", ".jade",
              ".jinja", ".jinja2", ".j2", ".djhtml", ".njk", ".twig", ".liquid", ".cshtml", ".vbhtml", ".razor",
              ".blade.php", ".phtml", ".gohtml", ".tmpl", ".gotmpl", ".tpl", ".jsp", ".jspx", ".jspf", ".heex",
              ".eex", ".leex", ".sface", ".mako", ".vm", ".ftlh", ".aspx", ".ascx", ".master", ".cfm", ".tera"}
# Swift and Dart are general-purpose languages: their UI shows in imports (SwiftUI, UIKit, Flutter), not the extension.
NATIVE_UI_EXT = {".xib", ".storyboard", ".xaml", ".axaml", ".qml", ".ui", ".fxml", ".glade", ".kv"}
# Template engines that also render configuration and code (Ansible, Helm, code generators): a page only when the
# name says so (page.html.j2) or the file holds HTML markup.
GENERIC_TEMPLATE_EXT = {".j2", ".jinja", ".jinja2", ".tpl", ".tmpl", ".tera", ".vm", ".mustache", ".njk", ".liquid",
                        ".gotmpl"}
# Generated files describe an interface, they are not one: API documentation pages and generated code.
DOC_GENERATOR = re.compile(r"(generated\s+(?:by|with|using)|<meta[^>]+name=[\"']generator[\"'][^>]*content=[\"'])\s*"
                           r"(pdoc|sphinx|javadoc|typedoc|doxygen|jsdoc|rustdoc|yard|rdoc|pydoc|dokka|godoc)", re.I)
# A generator's header, not a word in prose ("browse the auto-generated reports" is not one). Only source files are
# treated as generated, and only for the signals that raise categories: what could be a UI or a server still counts.
GENERATED_CODE = re.compile(r"(@generated\b|\bcode generated\b.*\bdo not edit\b|"
                            r"\b(file|code|module|class)\s+(is|was|has\s+been)\s+(automatically\s+|auto-?)?generated\b|"
                            r"\bauto-?generated\s+(by|from|with|using)\b)", re.I)
# Signals that can block a "does not apply": kept even in generated code.
BLOCKING_SIGNALS = {"web_ui", "native_ui", "ui_hint", "http_api"}
# Plain static pages: the only UI files that are inspected for scripts and forms and can be "static".
STATIC_PAGE_EXT = {".html", ".htm", ".xhtml"}
# Languages with no patterns here: code the scan cannot read for a UI, a server, stored data or calls out.
OTHER_CODE_EXT = {".pl", ".pm", ".cgi", ".lua", ".r", ".jl", ".hs", ".ml", ".mli", ".erl", ".hrl", ".zig", ".nim",
                  ".asm", ".s", ".f90", ".vim", ".el", ".ipynb", ".tcl", ".cr", ".clj", ".cljs", ".groovy", ".fs",
                  ".fsx", ".vb", ".m", ".mm"}
# Files a static site carries that hold no code.
ASSET_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".svg", ".ico", ".bmp", ".tif", ".tiff", ".woff",
             ".woff2", ".ttf", ".otf", ".eot", ".mp4", ".webm", ".mp3", ".ogg", ".wav", ".pdf", ".webmanifest", ".map"}
# Extensionless scripts: read as the language their #! line names.
SHEBANG_LANG = [(re.compile(r"python"), ".py"), (re.compile(r"\b(node|deno|bun)\b"), ".js"),
                (re.compile(r"\bruby\b"), ".rb"), (re.compile(r"\b(ba|z|da|k|fi)?sh\b"), ".sh"),
                (re.compile(r"\bphp\b"), ".php")]
# Requirements files for development only: their dependencies are tools, not the product.
DEV_REQUIREMENTS = re.compile(r"requirements[-_.]?(dev|develop|test|tests|testing|lint|docs?|ci|build)\b", re.I)
STYLE_EXT = {".css", ".scss", ".sass", ".less"}
SCRIPT_EXT = {".py", ".pyx", ".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx", ".go", ".rb", ".rake",
              ".rs", ".java", ".kt", ".kts", ".scala", ".cs", ".php", ".ex", ".exs", ".swift", ".dart", ".c", ".cc",
              ".cpp", ".h", ".hpp", ".sql", ".sh", ".bash", ".zsh", ".fish", ".prisma"}
MANIFESTS = {"package.json", "pyproject.toml", "setup.cfg", "setup.py", "Pipfile", "Gemfile", "go.mod", "Cargo.toml",
             "composer.json", "pom.xml", "build.gradle", "build.gradle.kts", "build.sbt", "mix.exs", "pubspec.yaml",
             "Package.swift"}
# File types that are recognised and carry no UI of their own: documentation, configuration, data, build
# files and non-UI languages. Any other type (images, fonts, unknown templates) leaves the UI question open.
NEUTRAL_EXT = {".md", ".markdown", ".rst", ".txt", ".adoc", ".json", ".jsonc", ".json5", ".yaml", ".yml", ".toml",
               ".ini", ".cfg", ".conf", ".lock", ".sum", ".mod", ".xml", ".csv", ".tsv", ".proto", ".graphql",
               ".gql", ".pyi", ".pxd", ".typed", ".in", ".properties", ".gradle", ".sbt", ".ps1", ".bat", ".cmd",
               ".tf", ".hcl", ".nix", ".patch", ".diff", ".cmake", ".mk", ".csproj", ".sln", ".gemspec", ".cabal",
               ".env",
               ".example", ".sample", ".gitignore", ".dockerignore", ".editorconfig"}
NEUTRAL_NAMES = {"Makefile", "Dockerfile", "LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS", "README",
                 "CHANGELOG", "CONTRIBUTING", "Procfile", "Gemfile", "Rakefile", "Pipfile", "Brewfile", "Justfile",
                 "CODEOWNERS", "VERSION", "Vagrantfile", "CNAME"}
LOCALE_DIR = re.compile(r"(^|/)(locales?|i18n|translations|lang)/")
MAX_BYTES = inventory.MAX_BYTES
MAX_EVIDENCE = 8

# Dependency names (lower case, "_" read as "-") that raise a signal, from
# manifests and import lines. A name ending in "/" matches a package scope.
DEPS = {
    "web_ui": {"react", "react-dom", "vue", "svelte", "@angular/core", "next", "nuxt", "solid-js", "preact",
               "astro", "@remix-run/react", "gatsby", "ember-source", "alpinejs", "htmx.org", "jquery",
               "streamlit", "gradio", "dash"},
    "http_api": {"express", "fastify", "koa", "hono", "@nestjs/core", "flask", "django", "fastapi", "starlette",
                 "aiohttp", "rails", "sinatra", "gin", "echo", "fiber", "actix-web", "axum", "laravel/framework",
                 # server web frameworks by ecosystem; any of them can render pages as well as serve an API
                 "pyramid", "bottle", "tornado", "sanic", "falcon", "quart", "litestar", "cherrypy", "masonite",
                 "@hapi/hapi", "hapi", "sails", "@adonisjs/core", "restify", "elysia", "h3", "hanami", "roda",
                 "padrino", "chi", "mux", "beego", "buffalo", "revel", "iris", "rocket", "warp", "poem", "tide",
                 "symfony/framework-bundle", "symfony/http-kernel", "slim/slim", "cakephp/cakephp",
                 "codeigniter4/framework", "yiisoft/yii2", "laminas/laminas-mvc", "spring-boot-starter-web",
                 "spring-boot-starter-webflux", "spring-webmvc", "ktor-server-core", "micronaut-http-server",
                 "quarkus-rest", "quarkus-resteasy", "javalin", "dropwizard-core", "akka-http", "pekko-http",
                 "phoenix", "plug-cowboy", "vapor", "shelf", "microsoft.aspnetcore", "microsoft.net.sdk.web",
                 # edge workers answer HTTP requests, and may return pages
                 "wrangler", "@cloudflare/workers-types", "miniflare"},
    "native_ui": {"electron", "@tauri-apps/api", "react-native", "expo", "pyqt5", "pyqt6", "pyside2", "pyside6",
                  "wxpython", "kivy", "toga", "flet", "tkinter", "flutter", "androidx.compose", "javafx-controls",
                  "microsoft.maui.controls", "use-wpf", "use-windowsforms", "use-maui"},
    "auth": {"passport", "next-auth", "@auth/core", "flask-login", "flask-security", "django-allauth", "authlib",
             "python-jose", "pyjwt", "jwt", "jsonwebtoken", "jose", "bcrypt", "bcryptjs", "argon2", "argon2-cffi",
             "passlib", "devise", "omniauth", "@clerk/", "auth0", "@auth0/", "lucia", "better-auth", "fastapi-users",
             "golang-jwt"},
    "roles": {"@casl/ability", "casbin", "pycasbin", "django-guardian", "pundit", "cancancan", "rolify",
              "accesscontrol", "oso"},
    "persistence": {"sqlalchemy", "alembic", "prisma", "@prisma/client", "typeorm", "sequelize", "mongoose",
                    "mongodb", "pymongo", "motor", "knex", "drizzle-orm", "pg", "mysql", "mysql2", "psycopg2",
                    "psycopg2-binary", "psycopg", "asyncpg", "better-sqlite3", "redis", "ioredis", "peewee",
                    "tortoise-orm", "sqlmodel", "activerecord", "gorm", "sqlx", "diesel", "@supabase/supabase-js"},
    "outbound": {"requests", "httpx", "urllib3", "axios", "node-fetch", "got", "ky", "undici", "superagent",
                 "faraday", "httparty", "reqwest", "boto3", "aws-sdk", "@aws-sdk/", "@google-cloud/", "slack-sdk",
                 "@slack/"},
    "payments": {"stripe", "@stripe/", "stripe-go", "braintree", "paypalrestsdk", "@paypal/", "adyen",
                 "@adyen/", "@paddle/", "razorpay", "mollie", "square"},
    "messaging": {"twilio", "sendgrid", "@sendgrid/", "mailgun", "mailgun.js", "postmark", "resend", "nodemailer",
                  "web-push", "onesignal", "vonage", "@vonage/", "plivo", "firebase-admin"},
    "jobs": {"celery", "rq", "dramatiq", "huey", "apscheduler", "schedule", "bull", "bullmq", "agenda", "node-cron",
             "cron", "bree", "sidekiq", "resque", "good-job", "delayed-job", "whenever", "temporalio",
             "@temporalio/", "inngest", "@trigger.dev/"},
    "llm": {"openai", "anthropic", "@anthropic-ai/", "langchain", "@langchain/", "llama-index", "ai", "@ai-sdk/",
            "google-generativeai", "google-genai", "@google/generative-ai", "cohere", "cohere-ai", "mistralai",
            "@mistralai/", "ollama", "groq", "groq-sdk", "litellm", "transformers", "@modelcontextprotocol/",
            "mcp", "fastmcp", "claude-agent-sdk", "crewai", "autogen", "pydantic-ai", "instructor"},
    "flags": {"launchdarkly-server-sdk", "launchdarkly-node-server-sdk", "@launchdarkly/",
              "launchdarkly-js-client-sdk", "unleash-client", "flagsmith", "growthbook", "@growthbook/",
              "configcat", "@splitsoftware/", "flipper", "django-waffle", "@openfeature/", "openfeature-sdk"},
    "i18n": {"i18next", "react-i18next", "next-intl", "react-intl", "vue-i18n", "@angular/localize", "flask-babel",
             "babel", "rails-i18n", "@lingui/", "node-polyglot", "@formatjs/", "django-modeltranslation"},
    "upload": {"multer", "formidable", "busboy", "express-fileupload", "python-multipart", "django-storages",
               "carrierwave", "shrine", "uploadthing", "@uppy/", "react-dropzone", "filepond"},
    "cli": {"click", "typer", "commander", "yargs", "cobra", "clap", "thor", "oclif", "@oclif/"},
    # Games, terminal UIs and site generators: a user interface the UI categories cannot confirm or rule out.
    "ui_hint": {"pygame", "pyglet", "arcade", "panda3d", "ursina", "textual", "urwid", "prompt-toolkit", "npyscreen",
                "blessed", "ink", "phaser", "three", "pixi.js", "mkdocs", "mkdocs-material", "sphinx", "docusaurus",
                "@docusaurus/core", "vitepress", "vuepress", "@11ty/eleventy", "hexo", "jekyll", "mdbook",
                "docsify"},
}

# Code patterns, one line at a time, in script and template files (not test code).
CODE_PATTERNS = {
    "auth": re.compile(r"\b(login_required|LoginManager|getServerSession|useSession|current_user|currentUser|"
                       r"check_password|verify_password|OAuth2PasswordBearer|has_secure_password|"
                       r"authenticate_user|requireAuth|require_auth)\b"),
    "roles": re.compile(r"\b(is_admin|isAdmin|is_staff|has_role|hasRole|has_permission|hasPermission|"
                        r"permission_required|roles_required|require_role|requireRole|tenant_id|tenantId|org_id|"
                        r"orgId|organization_id|organizationId|workspace_id|workspaceId|ROLE_[A-Z]+)\b|"
                        r"\b(?:user|current_user|currentUser|member|account)\.role\b|\brole\s*(?:==|===|!=|!==)"),
    "persistence": re.compile(r"(\bCREATE TABLE\b|\bINSERT INTO\b|\bmodels\.Model\b|\bdb\.Column\(|@Entity\b|"
                              r"\.objects\.(?:create|filter|get)\(|\bsqlite3\.connect\()"),
    "payments": re.compile(r"(\bstripe\.\w|\bStripe\(|\bpaypal\.\w|\bbraintree\.\w|\bPaymentIntent\b|"
                           r"\bcheckout\.sessions\b)"),
    "expiry": re.compile(r"\b(expires_at|expiresAt|expires_in|expiresIn|expiry|expiration|valid_until|validUntil|"
                         r"ttl|TTL|max_age|maxAge|token_lifetime|[A-Z_]*EXPIRE[A-Z_]*|trial_ends?_at|trialEndsAt)\b"),
    "upload": re.compile(r"(multipart/form-data|type=[\"']file[\"']|\brequest\.files\b|\bUploadFile\b|"
                         r"\bFileField\b|\bImageField\b|\bupload\.(?:single|array|fields)\(|has_(?:one|many)_attached)"),
    "llm": re.compile(r"(\binput_schema\b|\btool_choice\b|\bmessages\.create\(|\bchat\.completions\.create\(|"
                      r"\bgenerateText\(|\bstreamText\(|\bChatOpenAI\b|\bChatAnthropic\b|api\.openai\.com|"
                      r"api\.anthropic\.com)"),
    "flags": re.compile(r"\b(feature_flags?|featureFlags?|isFeatureEnabled|is_feature_enabled|FEATURE_[A-Z0-9_]+)\b"),
    "i18n": re.compile(r"(\buseTranslation\(|\bFormattedMessage\b|\bI18n\.t\(|\bgettext\(|\bngettext\(|"
                       r"\{%\s*trans\b|\b_\(\s*['\"]|\bt\(\s*['\"][\w-]+\.[\w.-]+['\"]\s*\))"),
    "cli": re.compile(r"(\bargparse\.ArgumentParser\(|\btyper\.Typer\(|\bclick\.(?:command|group)\b)"),
    "native_ui": re.compile(r"(\bandroidx\.compose\b|@Composable\b|^\s*import\s+(?:SwiftUI|UIKit|AppKit)\b|"
                            r"\bjavafx\.|\bandroid\.widget\.|^\s*import\s+['\"]package:flutter/)"),
    # Servers written without a framework: the standard library, Go net/http, an edge worker's fetch handler.
    "http_api": re.compile(r"(\bBaseHTTPRequestHandler\b|\b(?:Threading)?HTTPServer\(|\bhttp\.server\b|"
                           r"\bhttp\.HandleFunc\(|\bhttp\.ListenAndServe\(|\bhttp\.createServer\(|"
                           r"\bDeno\.serve\(|\bBun\.serve\(|addEventListener\(\s*['\"]fetch['\"]|"
                           r"^\s*export\s+default\s*\{\s*(?:async\s+)?fetch\s*\()"),
    # A user interface the categories cannot confirm: markup written by code, a game or terminal toolkit.
    "ui_hint": re.compile(r"(<(?:!doctype\s+html|html|body|form|button|input|h1)\b|\bpygame\.display\b|"
                          r"\bpyglet\.window\b|\barcade\.Window\b|\bcurses\.wrapper\(|\bcurses\.initscr\(|"
                          r"\btextual\.app\b)", re.I),
}
# A PHP file that emits HTML markup is a page, not only script code.
PHP_HTML = re.compile(r"<(?:!doctype|html|head|body|div|span|form|input|button|table|p|a|ul|ol|li|h[1-6]|"
                      r"section|main|nav|header|footer|select|textarea|label|img)\b", re.I)
STYLE_PATTERN = re.compile(r"@media\b[^{]*\b(max-width|min-width|orientation|hover|pointer)")
VIEWPORT = re.compile(r"<meta[^>]+name=[\"']viewport[\"']", re.I)
# In a page: a script (inline or loaded) and a form that posts to another site are code and an outbound call.
PAGE_SCRIPT = re.compile(r"<script\b", re.I)
# Matched over the whole page: a formatter may spread the tag over lines. "//host" is another site too.
FORM_ELSEWHERE = re.compile(r"<form\b[^>]*?\baction\s*=\s*[\"']?((?:https?:)?//[^\"'\s>]+)", re.I)
# Whole words of an environment variable name (MODE, not the MODE inside MODEL). Combinations need two of them.
CONFIG_ENV = re.compile(r"(?:^|_)(ENABLED?|DISABLED?|MODE|FLAGS?|FEATURES?|PROVIDER|BACKEND|DRIVER|REGION|LOCALE|"
                        r"PLAN|TIER)(?:_|$)")
# Job queues that use Redis as their broker: there Redis alone is not the product's stored data.
QUEUE_DEPS = {"celery", "rq", "dramatiq", "huey", "arq", "bull", "bullmq", "sidekiq", "resque", "kombu"}
# Languages whose code can declare a native UI; elsewhere these names are only mentioned.
NATIVE_LANG = {".kt", ".kts", ".java", ".scala", ".swift", ".dart"}
# What the code map reports that is not evidence on its own: a browser timer is not a background job unless the file
# is a worker; fetch() to a non-literal or relative URL is the page calling its own server (or a worker's fetch
# handler); deleting from a Set or Map is not stored data.
WORKER_PATH = re.compile(r"(^|/)[^/]*(worker|job|cron|queue|schedul|daemon)[^/]*$", re.I)
ABSOLUTE_FETCH = re.compile(r"^fetch\(\s*[`'\"]https?://", re.I)
STORED_WRITE = re.compile(r"(DELETE\s+FROM|TRUNCATE|DROP\s+TABLE|deleteMany|delete_many|\.remove\(\s*\{)", re.I)
QUOTED = re.compile(r"""(['"])((?:\\.|(?!\1).)*)\1""")
# Escapes, (?: (?= (?! (?< (?P groups, alternation. Not "(?, ?)": SQL placeholders.
REGEX_TEXT = re.compile(r"\\[bsdwBSDW.(]|\(\?[:=!<P]|\w\|\w")
# A source line that is only a comment ("# ... expiry ...", "// ...", "/* ... */"): words there describe, not do.
# Not #!, #include/#define/#if/#import/#pragma or Rust's #[...], which are code.
COMMENT_LINE = re.compile(r"^\s*(#(?![!\[]|include|define|if|import|pragma)|//|/\*|\*(?:\s|/|$)|\{/\*)")


def is_comment(ext, line):
    return ext in SCRIPT_EXT and bool(COMMENT_LINE.match(line))


def mentioned_not_used(line, start):
    """A match inside a regular expression, or inside a run of three or more quoted names separated by commas: a
    table of names (this tool's own pattern tables, a fixture, documentation), not a use."""
    strings = list(QUOTED.finditer(line))
    index = next((i for i, m in enumerate(strings) if m.start() <= start < m.end()), None)
    if index is None:
        return False
    if REGEX_TEXT.search(strings[index].group(2)):
        return True
    run = 1
    for step in (-1, 1):
        i = index
        while 0 <= i + step < len(strings):
            a, b = (strings[i], strings[i + step]) if step == 1 else (strings[i + step], strings[i])
            if not re.fullmatch(r"\s*,\s*", line[a.end():b.start()]):
                break
            run += 1
            i += step
    return run >= 3


def code_map_counts(item, line_text):
    """Whether a ct-inventory finding is evidence for its signal."""
    kind, what, path = item["kind"], item["what"], item["where"].rpartition(":")[0]
    if line_text is not None:
        if is_comment(os.path.splitext(path)[1].lower(), line_text):
            return False
        start = line_text.lower().find(what.lower()[:20])
        if start >= 0 and mentioned_not_used(line_text, start):
            return False
    if kind == "job" and what.lower().startswith("setinterval"):
        return bool(WORKER_PATH.search(path))
    if kind == "outbound" and what.startswith("fetch("):
        return bool(ABSOLUTE_FETCH.match(what))
    if kind == "data_write":
        return bool(STORED_WRITE.search(what))
    return True
# ct-inventory item kinds that are evidence for a signal.
INVENTORY_KINDS = {"page": "web_ui", "route": "http_api", "webhook": "http_api", "cli": "cli", "mcp_tool": "llm",
                   "job": "jobs", "outbound": "outbound", "email": "messaging", "data_write": "persistence"}

SIGNALS = {
    "web_ui": "Web UI: pages, routes, templates or a frontend framework",
    "native_ui": "Native app UI sources (Swift, Dart, Android layouts)",
    "responsive": "Responsive layout: @media rules, viewport meta, Tailwind",
    "http_api": "HTTP endpoints, webhooks or a server framework",
    "cli": "Command-line entry points",
    "auth": "Sign-in or authentication code",
    "roles": "More than one role or tenant: role, permission or tenant identifiers, or several personas",
    "persistence": "Stored data: ORM, database driver, SQL, migrations",
    "outbound": "Outbound calls to other systems (HTTP clients, cloud SDKs)",
    "payments": "Payment provider",
    "messaging": "Email, SMS or push sending",
    "jobs": "Background jobs, queues, schedules",
    "expiry": "Expiry, TTL or token lifetimes",
    "upload": "File upload",
    "llm": "LLM or agent use: model SDK, tool definitions, MCP",
    "flags": "Feature flags or configuration dimensions",
    "i18n": "Translations or locale files",
    "ui_hint": "A possible user interface the categories cannot confirm: markup written by code, a game, terminal UI "
               "or site generator, inline page scripts",
}
# Files that make a site from Markdown or other sources: a website, even without a UI file in the repository.
SITE_CONFIG = re.compile(r"^(mkdocs\.ya?ml|docusaurus\.config\.(js|ts|mjs)|_config\.ya?ml|hugo\.(toml|ya?ml|json)|"
                         r"book\.toml|\.eleventy\.js|eleventy\.config\.(js|mjs|cjs))$")

NO_UI = "no_ui"
# Something a person or client uses: without one, account, role and expiry names (an SDK's parameters, a model's
# fields) are not a flow to check.
SURFACES = ["web_ui", "native_ui", "ui_hint", "http_api"]
STATIC_ONLY = "static_only"

# The rule table. A category applies when any `applies_if` signal was found.
# Otherwise it does not apply only when one of its `not_if` facts holds (a
# positive reason); else the detector cannot tell. Keep it small and explicit.
RULES = [
    {"id": "browser_journeys", "label": "Browser journeys", "coverage": None,
     "applies_if": ["web_ui"], "not_if": [NO_UI],
     "tool": "ct.py init/check/verify (configured browser journeys)", "doc": "docs/quickstart.md",
     "needs": ["browser", "running stack"]},
    {"id": "accessibility", "label": "Accessibility", "coverage": "accessibility",
     "applies_if": ["web_ui", "native_ui"], "not_if": [NO_UI],
     "tool": "accessibility steps in browser checks", "doc": "docs/quickstart.md#bad-day-checks-faults-and-accessibility",
     "needs": ["browser", "running stack"]},
    {"id": "devices", "label": "Phone size, zoom, touch", "coverage": "devices",
     "applies_if": ["responsive", "native_ui"], "not_if": [NO_UI],
     "tool": "browser journeys at phone viewport and zoom", "doc": "skills/ct-patterns/SKILL.md",
     "needs": ["browser", "running stack"]},
    {"id": "api_calls", "label": "API endpoint flows", "coverage": None,
     "applies_if": ["http_api"], "not_if": [STATIC_ONLY],
     "tool": "ct-catalog endpoint flows run with ct.py run", "doc": "skills/ct-catalog/SKILL.md",
     "needs": ["running stack"]},
    {"id": "cli_commands", "label": "CLI command flows", "coverage": None,
     "applies_if": ["cli"], "not_if": [STATIC_ONLY],
     "tool": "ct-catalog command flows run with ct.py run", "doc": "skills/ct-catalog/SKILL.md",
     "needs": ["local process"]},
    {"id": "network_faults", "label": "Bad-day network faults and recovery", "coverage": "recovery",
     "applies_if": ["persistence", "http_api"], "not_if": [STATIC_ONLY],
     "tool": "fault steps (drop_response, fail_request, offline); ct-double.py failure scenarios",
     "doc": "docs/quickstart.md#bad-day-checks-faults-and-accessibility",
     "needs": ["browser", "running stack", "writable test data"]},
    {"id": "concurrency", "label": "Concurrent edits and repeated submits", "coverage": "concurrency",
     "applies_if": ["persistence"], "not_if": [STATIC_ONLY],
     "tool": "together steps in browser checks", "doc": "docs/multi-user.md#together-conflicting-edits",
     "needs": ["browser", "running stack", "writable test data"]},
    {"id": "background", "label": "Background jobs and schedules", "coverage": "background",
     "applies_if": ["jobs"], "not_if": [STATIC_ONLY],
     "tool": "ct-catalog job flows", "doc": "skills/ct-catalog/SKILL.md",
     "needs": ["running stack with workers", "writable test data"]},
    {"id": "upgrades", "label": "Existing data after an upgrade", "coverage": "upgrades",
     "applies_if": ["persistence"], "not_if": [STATIC_ONLY],
     "tool": "flows seeded with previous-version data (no dedicated tool)", "doc": "skills/ct-patterns/SKILL.md",
     "needs": ["running stack", "previous-version data"]},
    {"id": "performance", "label": "Performance limits", "coverage": "performance",
     "applies_if": ["http_api", "persistence"], "not_if": [],
     "tool": "none yet: record agreed limits, then measure", "doc": "templates/coverage.yaml",
     "needs": ["running stack", "representative data volume"]},
    {"id": "external_services", "label": "External services", "coverage": "external_services",
     "applies_if": ["outbound", "payments", "messaging"], "not_if": [STATIC_ONLY],
     "tool": "ct-double.py (contract), provider sandbox (pass)", "doc": "docs/service-doubles.md",
     "needs": ["running stack", "provider sandbox for a pass"]},
    {"id": "multi_user", "label": "Multi-user, permissions, tenants", "coverage": None,
     "applies_if": ["auth", "roles"], "not_if": [STATIC_ONLY], "needs_surface": SURFACES,
     "tool": "actors and denied steps in browser checks", "doc": "docs/multi-user.md",
     "needs": ["browser", "running stack", "two or more test accounts"]},
    {"id": "time_clock", "label": "Time and expiry (browser clock)", "coverage": None,
     "applies_if": ["expiry", "jobs"], "not_if": [STATIC_ONLY], "needs_surface": ["web_ui", "native_ui", "ui_hint"],
     "tool": "clock_install / clock_advance steps", "doc": "docs/multi-user.md#time-clock_install-and-clock_advance",
     "needs": ["browser", "running stack"]},
    {"id": "outcome_probes", "label": "Outcome probes (what was saved or sent)", "coverage": None,
     "applies_if": ["persistence", "messaging", "upload"], "not_if": [STATIC_ONLY],
     "tool": "probes in flows.yaml run by ct.py run", "doc": "docs/outcome-checks.md",
     "needs": ["running stack", "writable test data"]},
    {"id": "ai_agent", "label": "AI-agent trace checks", "coverage": None,
     "applies_if": ["llm"], "not_if": [STATIC_ONLY],
     "tool": "ct-trace.py", "doc": "docs/ai-checks.md",
     "needs": ["recorded agent traces"]},
    {"id": "pairwise_config", "label": "Configuration combinations (pairwise)", "coverage": None,
     "applies_if": ["flags"], "not_if": [STATIC_ONLY],
     "tool": "ct-pairs.py", "doc": "docs/pairwise.md",
     "needs": ["one run per combination"]},
    {"id": "security", "label": "Security flows", "coverage": None,
     "applies_if": ["http_api", "auth", "roles", "upload", "llm"], "not_if": [STATIC_ONLY], "needs_surface": SURFACES,
     "tool": "ct-security skill", "doc": "skills/ct-security/SKILL.md",
     "needs": ["running stack", "two or more test accounts"]},
    {"id": "localization", "label": "Localization", "coverage": None,
     "applies_if": ["i18n"], "not_if": [],
     "tool": "browser journeys per locale", "doc": "docs/quickstart.md",
     "needs": ["browser", "running stack"]},
]
COVERAGE_IDS = {"accessibility": "Q01", "devices": "Q02", "recovery": "Q03", "concurrency": "Q04",
                "background": "Q05", "upgrades": "Q06", "performance": "Q07", "external_services": "Q08"}
EXPECTED = {  # the same starting text as templates/coverage.yaml
    "accessibility": "P0 journeys complete with keyboard and accessible names; focus and errors announced",
    "devices": "Named supported browsers, phone viewport, zoom and touch complete the journeys",
    "recovery": "Disconnect, timeout after write and refresh do not lose or duplicate work",
    "concurrency": "Concurrent edits, repeated submits and permission revocation preserve invariants",
    "background": "Duplicate/out-of-order delivery, poison records, restart and retry exhaustion are handled",
    "upgrades": "Previous-version data, links and sessions survive the upgrade",
    "performance": "Record agreed latency/queue limits and representative data volumes before testing",
    "external_services": "Separate double contract checks from provider sandbox verification",
}
CANNOT_TELL_NOTE = ("cannot tell = no signal was found, but the detector may have missed it. It counts as applies "
                    "until a person decides; marking it not applicable is that person's call.")


def skipped(rel):
    parts = rel.replace(os.sep, "/").split("/")[:-1]
    return any(p in SKIP_DIRS or (p.startswith(".") and p != ".github") for p in parts)


def norm(name):
    return name.strip().lower().replace("_", "-")


def dep_signals(name):
    name = norm(name)
    hits = []
    for signal, names in DEPS.items():
        for dep in names:
            if name == dep or (dep.endswith("/") and name.startswith(dep)) or \
                    ("/" in name and not name.startswith("@") and name.rsplit("/", 1)[-1] == dep):
                hits.append(signal)
                break
    return hits


PY_IMPORT = re.compile(r"^\s*(?:from|import)\s+([A-Za-z_][\w]*)")
JS_IMPORT = re.compile(r"(?:require\(\s*|\bfrom\s+|^\s*import\s+)['\"](@[\w.-]+/[\w.-]+|[\w.-]+)")
RB_IMPORT = re.compile(r"^\s*(?:require|gem)\s+['\"]([\w./-]+)['\"]")
MANIFEST_LINE = [re.compile(r"^\s*\"(@?[\w./-]+)\"\s*:\s*\""),                    # package.json / composer.json
                 re.compile(r"^\s*[\"']?([A-Za-z0-9][\w.-]*)\s*(?:[<>=!~;\[\s]|$)"),  # requirements, Pipfile, TOML keys
                 re.compile(r"[\"']([A-Za-z0-9][\w.-]*)\s*(?:[<>=!~\[;][^\"']*)?[\"']"),  # pyproject lists
                 re.compile(r"^\s*(?:require\s+)?([\w.-]+\.[\w]+/[\w./-]+)\s+v"),      # go.mod
                 re.compile(r"^\s*gem\s+['\"]([\w-]+)['\"]")]


def json_dependencies(path):
    """Dependency names declared in package.json or composer.json (not scripts or other keys)."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return set()
    if not isinstance(data, dict):
        return set()
    names = set()
    for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies", "require"):
        if isinstance(data.get(key), dict):
            names.update(data[key])
    return names


GRADLE_COORD = re.compile(r"[\"']([\w.-]+):([\w.-]+)(?::[^\"']*)?[\"']")
SBT_COORD = re.compile(r"\"([\w.-]+)\"\s*%%?\s*\"([\w.-]+)\"")


def manifest_names(name, line, declared=()):
    if name == "pom.xml":
        return re.findall(r"<artifactId>\s*([\w.-]+)\s*</artifactId>", line)
    if name in ("build.gradle", "build.gradle.kts", "build.sbt"):
        names = []
        for group, artifact in GRADLE_COORD.findall(line):
            names.append("androidx.compose" if group.startswith("androidx.compose") else artifact)
        return names + [a for _, a in SBT_COORD.findall(line)]
    if name.endswith(".csproj"):
        names = re.findall(r"(?:Include|Sdk)=\"([\w.]+)\"", line)
        names = ["microsoft.aspnetcore" if n.lower().startswith("microsoft.aspnetcore") else n for n in names]
        return names + ["use-" + m.lower() for m in re.findall(r"<Use(WPF|WindowsForms|Maui)>\s*true", line)]
    if name == "mix.exs":
        return re.findall(r"\{\s*:(\w+)", line)
    if name == "pubspec.yaml":
        m = re.match(r"^\s+([\w-]+)\s*:", line)
        return [m.group(1)] if m else []
    if name == "Package.swift":
        return [m.rsplit("/", 1)[-1] for m in re.findall(r"url:\s*\"([^\"]+?)(?:\.git)?\"", line)]
    if name in ("package.json", "composer.json"):
        m = MANIFEST_LINE[0].match(line)
        return [m.group(1)] if m and m.group(1) in declared else []
    if name == "go.mod":
        m = MANIFEST_LINE[3].match(line)
        return [re.sub(r"/v[0-9]+$", "", m.group(1))] if m else []
    if name == "Gemfile":
        m = MANIFEST_LINE[4].match(line)
        return [m.group(1)] if m else []
    if line.lstrip().startswith(("#", "-", "[")):
        return []
    names = [m.group(1) for m in MANIFEST_LINE[2].finditer(line)]
    m = MANIFEST_LINE[1].match(line)
    return names + ([m.group(1)] if m else [])


def import_names(ext, line):
    if ext in (".py", ".pyx"):
        m = PY_IMPORT.match(line)
        return [m.group(1)] if m else []
    if ext in (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx", ".vue", ".svelte", ".astro"):
        return [m.group(1) for m in JS_IMPORT.finditer(line)]
    if ext in (".rb", ".rake"):
        m = RB_IMPORT.match(line)
        return [m.group(1)] if m else []
    return []


def read_lines(path):
    """The file's lines, or None when it is too big or cannot be read."""
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.readlines()
    except OSError:
        return None


def template_is_page(name, ext, path):
    """A generic template is a page when its inner extension is HTML or it holds markup (home.page.tmpl and
    base.layout.j2 are read: their inner part is a name, not a type). One that cannot be read counts as a page."""
    if os.path.splitext(name[:-len(ext)])[1].lower() in (".html", ".htm", ".xhtml"):
        return True
    lines = read_lines(path)
    return lines is None or any(PHP_HTML.search(line) for line in lines)


def gather(root):
    """Walk the repository once. Returns (signals, facts, counts)."""
    signals = {s: [] for s in SIGNALS}
    seen = set()

    def add(signal, path, line, match):
        key = (signal, path, line)
        if key not in seen:
            seen.add(key)
            signals[signal].append({"path": path, "line": line, "match": match.strip()[:80]})

    counts = {"files": 0, "web_ui": 0, "native_ui": 0, "script": 0, "style": 0, "manifests": [],
              "unrecognised": 0, "unrecognised_examples": [], "page_scripts": 0, "ui_files": [],
              # What was not read, or not read whole: a "does not apply" cannot rest on these files.
              "unread": [], "partly_read": [], "other_code": [], "rendered_ui": [], "unknown_files": []}
    ignored = set()   # non-page templates and generated docs: the code map's findings in them do not count either
    generated = set()   # generated source: only signals that could block a "does not apply" count
    redis, queue = [], False   # Redis entries, and whether a job queue (which uses Redis as its broker) was found
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        dirnames[:] = sorted(d for d in dirnames if not skipped(os.path.normpath(os.path.join(rel_dir, d, "x"))))
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            ext = ".blade.php" if name.lower().endswith(".blade.php") else os.path.splitext(name)[1].lower()
            if inventory.is_test_path(rel) or name.endswith((".min.js", ".min.css")):
                continue
            manifest = name in MANIFESTS or name.endswith(".csproj") or re.match(r"requirements[\w.-]*\.txt$", name)
            if manifest:
                counts["manifests"].append(rel)
            if not ext and not manifest and name not in NEUTRAL_NAMES and shebang(path):
                ext = shebang_ext(path)   # read an extensionless script as the language its #! line names
                if not ext:
                    counts["other_code"].append(rel)
                    continue
            locale_file = LOCALE_DIR.search(rel) and ext in (".json", ".po", ".yml", ".yaml", ".properties", ".ftl")
            if name == "AndroidManifest.xml" or (ext == ".xml" and "/res/layout" in "/" + rel):
                counts["native_ui"] += 1
                add("native_ui", rel, 1, "Android UI file")
                continue
            if ext == ".po" or locale_file:
                add("i18n", rel, 1, "translation file")
                continue
            if re.match(r"tailwind\.config\.(js|cjs|mjs|ts)$", name):
                add("responsive", rel, 1, "Tailwind config (mobile-first breakpoints)")
            if SITE_CONFIG.match(name):
                add("ui_hint", rel, 1, "site generator configuration (%s): the repository builds a website" % name)
            ui_ext = ext in WEB_UI_EXT
            if ext in GENERIC_TEMPLATE_EXT and not template_is_page(name, ext, path):
                ignored.add(rel)
                continue   # a configuration or code template (read: it holds no markup), not a page
            if ext in (".html", ".htm") and any(DOC_GENERATOR.search(line) for line in (read_lines(path) or [])[:40]):
                ignored.add(rel)
                continue   # generated API documentation: recognised, and not the product's interface
            if ext in OTHER_CODE_EXT:
                counts["other_code"].append(rel)
                continue
            if not (manifest or ui_ext or ext in STYLE_EXT or ext in SCRIPT_EXT or ext in NATIVE_UI_EXT):
                if not (ext in NEUTRAL_EXT or name in NEUTRAL_NAMES or name.startswith(".")):
                    counts["unrecognised"] += 1
                    if len(counts["unrecognised_examples"]) < MAX_EVIDENCE:
                        counts["unrecognised_examples"].append(rel)
                    if ext not in ASSET_EXT:
                        counts["unknown_files"].append(rel)
                continue
            counts["files"] += 1
            if ext in WEB_UI_EXT:
                counts["web_ui"] += 1
                counts["ui_files"].append(rel)
                add("web_ui", rel, 1, "UI file (%s)" % ext)
                if ext not in STATIC_PAGE_EXT:
                    counts["rendered_ui"].append(rel)
            if ext in NATIVE_UI_EXT:
                counts["native_ui"] += 1
                add("native_ui", rel, 1, "native UI source (%s)" % ext)
            if ext in SCRIPT_EXT:
                counts["script"] += 1
            if ext in STYLE_EXT:
                counts["style"] += 1
            if ext == ".sql" or ext == ".prisma" or re.search(r"(^|/)(migrations|migrate|alembic)/", rel):
                if ext in SCRIPT_EXT:
                    add("persistence", rel, 1, "schema or migration file")
            lines = read_lines(path)
            if lines is None:
                if ext not in STYLE_EXT:
                    counts["unread"].append(rel)
                continue
            if ext in SCRIPT_EXT and (name.endswith(".d.ts") or any(GENERATED_CODE.search(line) for line in lines[:5])):
                generated.add(rel)   # type declarations and generated code: parameter names, not behaviour
            if manifest and DEV_REQUIREMENTS.match(name):
                continue   # development tools, not the product
            declared = json_dependencies(path) if name in ("package.json", "composer.json") else ()
            if ext in STATIC_PAGE_EXT:
                text = "".join(lines)   # the whole page: long lines, and tags spread over several lines
                for m in PAGE_SCRIPT.finditer(text):
                    counts["page_scripts"] += 1
                    add("ui_hint", rel, text.count("\n", 0, m.start()) + 1,
                        "page script: " + text[m.start():m.start() + 70])
                for m in FORM_ELSEWHERE.finditer(text):
                    add("outbound", rel, text.count("\n", 0, m.start()) + 1,
                        "form posts to another site: " + m.group(1))
            keep = BLOCKING_SIGNALS if rel in generated else SIGNALS
            for number, line in enumerate(lines, 1):
                if len(line) > 600:
                    if ext not in STYLE_EXT and rel not in counts["partly_read"]:
                        counts["partly_read"].append(rel)
                    continue
                if ext in STYLE_EXT or ext in (".html", ".htm", ".vue", ".svelte", ".astro"):
                    m = STYLE_PATTERN.search(line)
                    if m:
                        add("responsive", rel, number, m.group(0))
                    m = VIEWPORT.search(line)
                    if m:
                        add("responsive", rel, number, m.group(0))
                if ext in STYLE_EXT:
                    continue
                if ext == ".php" and PHP_HTML.search(line):
                    add("web_ui", rel, number, "PHP file emitting HTML: " + line)
                if manifest:
                    names = manifest_names(name, line, declared)
                    if name == "package.json" and re.match(r'^\s*"bin"\s*:', line):
                        add("cli", rel, number, line)
                    if re.match(r"^\s*\[(project\.scripts|tool\.poetry\.scripts)\]|^\s*console_scripts\b", line):
                        add("cli", rel, number, line)
                else:
                    names = import_names(ext, line)
                for dep in names:
                    queue = queue or norm(dep) in QUEUE_DEPS
                    for signal in dep_signals(dep):
                        if signal in keep:
                            add(signal, rel, number, line)
                        if signal == "persistence" and norm(dep) in ("redis", "ioredis"):
                            redis.append((rel, number))
                if manifest or is_comment(ext, line):
                    continue
                for signal, pattern in CODE_PATTERNS.items():
                    if signal not in keep:
                        continue
                    if signal == "ui_hint" and (ext not in SCRIPT_EXT or ext in WEB_UI_EXT):
                        continue   # markup in a page or a JSX file is already a UI file
                    if signal == "native_ui" and ext not in NATIVE_LANG:
                        continue
                    m = pattern.search(line)
                    if m and not mentioned_not_used(line, m.start()):
                        add(signal, rel, number, m.group(0))

    if queue and signals["persistence"] and all((e["path"], e["line"]) in redis for e in signals["persistence"]):
        signals["persistence"] = []   # Redis here is the job queue's broker, not evidence of stored product data
    diagnostics, texts, config_vars = [], {}, []
    for item in sorted(inventory.scan(root, diagnostics), key=lambda i: i["where"]):
        path, _, line = item["where"].rpartition(":")
        if item.get("test") or skipped(path) or path in ignored:
            continue
        if path in generated and INVENTORY_KINDS.get(item["kind"]) not in BLOCKING_SIGNALS:
            continue
        if path not in texts:
            texts[path] = read_lines(os.path.join(root, path)) or []
        number = int(line or 1)
        text = texts[path][number - 1] if 0 < number <= len(texts[path]) else None
        signal = INVENTORY_KINDS.get(item["kind"])
        if signal and code_map_counts(item, text):
            add(signal, path, number, "%s: %s" % (item["kind"], item["what"]))
        elif item["kind"] == "env" and CONFIG_ENV.search(item["what"]):
            config_vars.append((path, number, item["what"]))
    if len({name for _, _, name in config_vars}) >= 2:
        for path, number, name in config_vars:
            add("flags", path, number, "config variable " + name)
    return signals, counts


def shebang(path):
    """An extensionless file that starts with #! is a script: a recognised, non-UI type."""
    if os.path.splitext(path)[1]:
        return False
    try:
        with open(path, "rb") as handle:
            return handle.read(2) == b"#!"
    except OSError:
        return False


def shebang_ext(path):
    """The extension to read an extensionless #! script as, or None for an interpreter with no patterns here."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            first = handle.readline()
    except OSError:
        return None
    return next((ext for pattern, ext in SHEBANG_LANG if pattern.search(first)), None)


def read_yaml(path, label):
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError("%s cannot be read: %s" % (label, exc))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("%s must be a mapping" % label)
    return data


def personas_evidence(root, signals):
    path = os.path.join(root, ".clickthrough", "flows.yaml")
    data = read_yaml(path, ".clickthrough/flows.yaml")
    if not data:
        return
    personas = data.get("personas") or []
    if not isinstance(personas, list):
        raise ValueError(".clickthrough/flows.yaml: personas must be a list")
    named = [p for p in personas if isinstance(p, dict)]
    if len(named) > 1:
        with open(path, encoding="utf-8") as handle:
            number = next((n for n, line in enumerate(handle, 1) if line.startswith("personas:")), 1)
        ids = ", ".join(str(p.get("id") or p.get("name")) for p in named)
        signals["roles"].append({"path": ".clickthrough/flows.yaml", "line": number,
                                 "match": "%d personas in the registry: %s" % (len(named), ids)})


def ui_blockers(counts, signals):
    """Why the scan cannot positively classify the repository as having no user interface."""
    blockers = []
    if not counts["manifests"]:
        blockers.append("no recognised package manifest, so it cannot be classified as a library or command-line "
                        "tool")
    if signals["http_api"]:
        e = signals["http_api"][0]
        blockers.append("a server framework or HTTP routes were found (%s:%s), and a server can render pages"
                        % (e["path"], e["line"]))
    if counts["style"]:
        blockers.append("%d style sheet(s) found" % counts["style"])
    if counts["unrecognised"]:
        blockers.append("%d file(s) of a type the scan does not recognise, e.g. %s"
                        % (counts["unrecognised"], ", ".join(counts["unrecognised_examples"][:3])))
    if signals["ui_hint"]:
        e = signals["ui_hint"][0]
        blockers.append("a possible user interface was found (%s:%s %s)" % (e["path"], e["line"], e["match"]))
    if not (signals["cli"] or signals["jobs"]):
        blockers.append("no positive sign of another interface (a command-line entry point or a background worker), "
                        "so the absence of a user interface is not established")
    return blockers + not_read(counts, ("unread", "partly_read", "other_code"))


NOT_READ = {
    "unread": "%d file(s) too large or unreadable, so not read, e.g. %s",
    "partly_read": "%d file(s) with lines over 600 characters that were not read, e.g. %s",
    "other_code": "%d source file(s) in a language the scan has no patterns for, e.g. %s",
    "rendered_ui": "%d UI file(s) rendered by a server or a build (templates, components), e.g. %s",
    "unknown_files": "%d file(s) of a type the scan does not read, e.g. %s",
}


def not_read(counts, keys):
    """A "does not apply" may only rest on files that were read: name the ones that were not."""
    return [NOT_READ[k] % (len(counts[k]), ", ".join(counts[k][:3])) for k in keys if counts[k]]


def facts_from(counts, signals):
    """Positive reasons a category does not apply. Each holds only with evidence, which the proposal lists."""
    ui = counts["web_ui"] or counts["native_ui"] or signals["web_ui"] or signals["native_ui"]
    blockers = [] if ui else ui_blockers(counts, signals)
    no_ui = bool(counts["files"]) and not ui and not blockers
    interface = [dict(e, signal=s) for s in ("cli", "jobs") for e in signals[s][:3]]
    no_ui_evidence = [{"path": m, "line": 1, "match": "package manifest", "signal": NO_UI}
                      for m in counts["manifests"][:2]] + interface if no_ui else []
    static_blockers = []
    if counts["page_scripts"]:
        static_blockers.append("%d page script(s), e.g. %s:%s" % (counts["page_scripts"], signals["ui_hint"][0]["path"],
                                                                  signals["ui_hint"][0]["line"]))
    if signals["outbound"]:
        e = signals["outbound"][0]
        static_blockers.append("an outbound call (%s:%s %s)" % (e["path"], e["line"], e["match"]))
    static_blockers += not_read(counts, ("rendered_ui", "other_code", "unknown_files", "unread"))
    static_only = bool(counts["web_ui"]) and not counts["script"] and not static_blockers
    static_evidence = [{"path": p, "line": 1, "match": "static page: no script, no form posting elsewhere",
                        "signal": STATIC_ONLY} for p in counts["ui_files"][:MAX_EVIDENCE]] if static_only else []
    return {
        NO_UI: {"holds": no_ui and bool(no_ui_evidence),
                "reason": "classified as a library or command-line tool with no user interface: recognised "
                          "manifest (%s), a command-line entry point or background worker, no server or HTTP handler, no UI files "
                          "(HTML, JSX/TSX, Vue, Svelte, server templates, PHP emitting HTML, native app sources), no UI "
                          "or game toolkit, no markup written by code, and all %d scanned source files are of "
                          "recognised non-UI types" % (", ".join(counts["manifests"][:3]), counts["files"]),
                "evidence": no_ui_evidence, "blocked_by": blockers},
        STATIC_ONLY: {"holds": static_only,
                      "reason": "only static UI files (%d) and styles: no server or script code at all, no page "
                                "scripts and no form posting to another site, so nothing stores data, calls out, runs "
                                "jobs or checks access" % counts["web_ui"],
                      "evidence": static_evidence, "blocked_by": static_blockers},
    }


def decide(signals, facts):
    rows = []
    for rule in RULES:
        found = [s for s in rule["applies_if"] if signals[s]]
        holding = [f for f in rule["not_if"] if facts[f]["holds"]]
        evidence = [dict(e, signal=s) for s in found for e in signals[s][:MAX_EVIDENCE]]
        surface = [s for s in rule.get("needs_surface", []) if signals[s]]
        if found and rule.get("needs_surface") and not surface:
            decision = "cannot_tell"
            because = ("signals found: %s, but no user interface or server was found to exercise them (an SDK's "
                       "parameters or a model's fields are not a flow)" % ", ".join(found))
        elif found:
            decision = "applies"
            because = "signals found: " + ", ".join(found)
        elif holding and facts[holding[0]]["evidence"]:
            # Never "does not apply" without the evidence for it in the proposal.
            decision = "does_not_apply"
            because = facts[holding[0]]["reason"]
            evidence = facts[holding[0]]["evidence"]
        else:
            decision = "cannot_tell"
            because = "no signal found for: %s; that is not proof of absence" % ", ".join(rule["applies_if"])
            blocked = [b for f in rule["not_if"] for b in facts[f].get("blocked_by", [])]
            if blocked:
                because += "; no reason it does not apply could be established: " + "; ".join(blocked)
        rows.append({"id": rule["id"], "label": rule["label"], "decision": decision, "because": because,
                     "coverage_category": rule["coverage"], "signals": found, "evidence": evidence,
                     "tool": rule["tool"], "doc": rule["doc"], "needs": rule["needs"]})
    return rows


def coverage_proposal(rows):
    out = []
    for row in rows:
        if not row["coverage_category"]:
            continue
        entry = {"id": COVERAGE_IDS[row["coverage_category"]], "category": row["coverage_category"],
                 "status": "not_applicable" if row["decision"] == "does_not_apply" else "untested",
                 "flows": [], "expected": EXPECTED[row["coverage_category"]], "proposed": row["decision"]}
        if row["decision"] == "does_not_apply":
            entry["reason"] = "ct-applicable: " + row["because"]
        else:
            entry["why"] = row["because"]
        entry["evidence"] = ["%s:%s %s" % (e["path"], e["line"], e["match"]) for e in row["evidence"][:MAX_EVIDENCE]]
        out.append(entry)
    return out


def compare(root, rows):
    data = read_yaml(os.path.join(root, ".clickthrough", "coverage.yaml"), ".clickthrough/coverage.yaml")
    if data is None:
        return None
    checks = data.get("checks", [])
    if not isinstance(checks, list) or any(not isinstance(c, dict) for c in checks):
        raise ValueError(".clickthrough/coverage.yaml: checks must be a list of mappings")
    for check in checks:
        for key in ("id", "category", "status"):
            if not isinstance(check.get(key), (str, type(None))):
                raise ValueError(".clickthrough/coverage.yaml: check %r has %s %r; it must be a single name"
                                 % (check.get("id"), key, check.get(key)))
    by_category = {r["coverage_category"]: r for r in rows if r["coverage_category"]}
    contradictions, notes = [], []
    for check in checks:
        row = by_category.get(check.get("category"))
        if not row:
            continue
        cid, status = check.get("id"), check.get("status")
        if status == "not_applicable" and row["decision"] == "applies":
            reason = check.get("reason")   # YAML reads "reason: 2026-01-05" as a date: keep it as written
            contradictions.append({"check": cid, "category": check.get("category"),
                                   "reason": reason if reason is None or isinstance(reason, str) else str(reason),
                                   "signals": row["signals"],
                                   "evidence": ["%s:%s %s" % (e["path"], e["line"], e["match"])
                                                for e in row["evidence"][:MAX_EVIDENCE]]})
        elif status == "not_applicable" and row["decision"] == "cannot_tell":
            notes.append("%s (%s) is marked not applicable; the detector found no signal either way, so this rests "
                         "on the person's decision" % (cid, check.get("category")))
        elif status != "not_applicable" and row["decision"] == "does_not_apply":
            notes.append("%s (%s) is %s, but the detector found a reason it does not apply: %s"
                         % (cid, check.get("category"), status, row["because"]))
    present = {c.get("category") for c in checks}
    for category in sorted(set(by_category) - present):
        notes.append("coverage.yaml has no check for category %s (detector: %s)"
                     % (category, by_category[category]["decision"]))
    return {"contradictions": contradictions, "notes": notes}


def table(rows):
    marks = {"applies": "applies", "does_not_apply": "does not apply", "cannot_tell": "cannot tell -> applies"}
    out = ["| Category | Decision | Why | Covered by | Needs |", "|---|---|---|---|---|"]
    for r in rows:
        why = r["because"]
        if r["evidence"]:
            e = r["evidence"][0]
            why += " (e.g. %s:%s)" % (e["path"], e["line"])
        out.append("| %s | %s | %s | %s (%s) | %s |" % (r["label"], marks[r["decision"]], why.replace("|", "/"),
                                                     r["tool"], r["doc"], ", ".join(r["needs"])))
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("project", nargs="?", default=".")
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the result and write nothing (for a read-only checkout)")
    args = parser.parse_args(argv)
    root = os.path.abspath(args.project)
    if not os.path.isdir(root):
        print("Not a folder: %s" % root, file=sys.stderr)
        return 1
    try:
        signals, counts = gather(root)
        personas_evidence(root, signals)
        facts = facts_from(counts, signals)
        rows = decide(signals, facts)
        comparison = compare(root, rows)
    except ValueError as exc:
        print("invalid input: %s" % exc, file=sys.stderr)
        return 1
    proposal = {
        "version": 1,
        "generated_by": "ct-applicable.py",
        "status": "proposal: not reviewed, not approved",
        "note": CANNOT_TELL_NOTE,
        "how_to_accept": "A person reviews each entry, copies the ones they accept into .clickthrough/coverage.yaml "
                         "(keeping or rewriting expected outcomes), then runs ct-approve.py plan --by \"<who>\".",
        "coverage_proposal": coverage_proposal(rows),
        "capabilities": [dict({k: r[k] for k in ("id", "decision", "because", "tool", "doc", "needs")},
                              evidence=["%s:%s %s" % (e["path"], e["line"], e["match"])
                                        for e in r["evidence"][:MAX_EVIDENCE]])
                         for r in rows],
        "disagreements_with_coverage": comparison,
    }
    if not args.dry_run:
        out_dir = os.path.join(root, ".clickthrough")
        created = not os.path.isdir(out_dir)
        try:
            os.makedirs(out_dir, exist_ok=True)
            with open(os.path.join(out_dir, "applicability.yaml"), "w", encoding="utf-8") as handle:
                handle.write("# Proposal from ct-applicable.py. Review it; it approves nothing. "
                             "See docs/applicability.md.\n")
                yaml.safe_dump(proposal, handle, sort_keys=False, width=120, allow_unicode=True)
        except OSError as exc:
            if created and os.path.isdir(out_dir) and not os.listdir(out_dir):
                os.rmdir(out_dir)
            print("cannot write .clickthrough/applicability.yaml in %s (%s). Nothing was written; run again with "
                  "--dry-run to print the result without writing." % (root, exc.strerror or exc), file=sys.stderr)
            return 2
    contradicted = bool(comparison and comparison["contradictions"])
    if args.json:
        print(json.dumps({"version": 1, "scanned": counts,
                          "facts": facts,
                          "signals": {s: {"found": bool(v), "count": len(v), "evidence": v[:MAX_EVIDENCE]}
                                      for s, v in signals.items()},
                          "categories": rows, "coverage": comparison, "note": CANNOT_TELL_NOTE,
                          "proposal": None if args.dry_run else ".clickthrough/applicability.yaml"}, indent=2))
    else:
        print(table(rows))
        print("\n" + CANNOT_TELL_NOTE)
        if comparison:
            for c in comparison["contradictions"]:
                print("\nCONTRADICTION: %s (%s) is marked not applicable (%s), but signals say it applies: %s"
                      % (c["check"], c["category"], c["reason"], "; ".join(c["evidence"][:3])))
            for note in comparison["notes"]:
                print("note: " + note)
        print("\nDry run: nothing was written." if args.dry_run else
              "\nWrote .clickthrough/applicability.yaml (a proposal; nothing was approved or edited).")
    return 3 if contradicted else 0


if __name__ == "__main__":
    sys.exit(main())
