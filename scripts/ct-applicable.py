#!/usr/bin/env python3
"""Propose which Clickthrough check categories apply to a repository, and why.

Usage:
    python3 ct-applicable.py [PROJECT_DIR] [--json] [--dry-run]

Reads the repository (and the ct-inventory.py code map), records which signals
it found with file and line, and maps them to check categories with the rule
table in RULES. Each category is "applies" (with the evidence) or "cannot tell".
Pattern reading cannot prove that something is absent, so this tool never decides
that a category does not apply. Where it finds a positive reason to think so (a
library or command-line tool with nothing else in it, or a site of plain static
pages only), the row stays "cannot tell" and carries the suggestion "likely does
not apply" with that evidence, for a person to confirm or reject. "Cannot tell"
counts as applies until a person decides.

Writes one file, .clickthrough/applicability.yaml: a proposal for a person to
review (--dry-run prints the result and writes nothing). It refuses to write
through a symbolic link. It never edits coverage.yaml or flows.yaml and never
approves anything. Marking a category not applicable is a person's decision:
they set the check's status and their own reason in coverage.yaml and approve
the plan with ct-approve.py plan --by. See docs/applicability.md.

Deterministic, no network, no model calls. Pattern-based: it cannot tell what
the product is for, and it misses what it has no pattern for.

Exit 0: proposal written (or printed, with --dry-run). 1: invalid input. 2: the
proposal could not be written (for example a read-only folder); nothing was
changed. 3: the existing coverage.yaml marks a category not applicable that the
signals say applies (this wins over 2, and the result is printed either way).
"""
import argparse
import bisect
import datetime
import errno
import importlib.util
import json
import os
import re
import signal as os_signal
import stat
import sys
import tomllib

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
DOC_GENERATOR = re.compile(r"(generated\s+(?:by|with|using)|<meta[^<>]+name=[\"']generator[\"'][^<>]*content=[\"'])\s*"
                           r"(pdoc|sphinx|javadoc|typedoc|doxygen|jsdoc|rustdoc|yard|rdoc|pydoc|dokka|godoc)", re.I)
# A generator's header, not a word in prose ("browse the auto-generated reports" is not one). Only source files are
# treated as generated, and only for the signals that raise categories: what could be a UI or a server still counts.
GENERATED_CODE = re.compile(r"(@generated\b|\bcode generated\b.*\bdo not edit\b|"
                            r"\b(file|code|module|class)\s+(is|was|has\s+been)\s+(automatically\s+|auto-?)?generated\b|"
                            r"\bauto-?generated\s+(by|from|with|using)\b)", re.I)
# Signals that can block a "likely does not apply" suggestion: kept even in generated code.
BLOCKING_SIGNALS = {"web_ui", "native_ui", "ui_hint", "http_api"}
# Plain static pages: the only UI files that are inspected for scripts and forms and can be "static".
STATIC_PAGE_EXT = {".html", ".htm", ".xhtml"}
# Languages with no patterns here: code the scan cannot read for a UI, a server, stored data or calls out.
OTHER_CODE_EXT = {".pl", ".pm", ".cgi", ".lua", ".r", ".jl", ".hs", ".ml", ".mli", ".erl", ".hrl", ".zig", ".nim",
                  ".asm", ".s", ".f90", ".vim", ".el", ".ipynb", ".tcl", ".cr", ".clj", ".cljs", ".groovy", ".fs",
                  ".fsx", ".vb", ".m", ".mm", ".ps1", ".psm1", ".psd1", ".bat", ".cmd", ".vbs", ".awk"}

# The "likely does not apply" suggestion is an allow-list: it is made only when every file and folder was walked and
# each one is one of these inert kinds. Anything else (a skipped or linked folder, an unknown or script-like type, a
# dot file, a CI workflow, a file that is not UTF-8 or not a regular file) means no suggestion, named in blocked_by.
# Inert for both: plain text, documentation and licences.
INERT_TEXT_EXT = {".txt", ".md", ".markdown", ".rst", ".adoc"}
INERT_NAMES = {"LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS", "README", "CHANGELOG", "CONTRIBUTING",
               "CODEOWNERS", "CNAME", "sitemap.xml", "Thumbs.db", "desktop.ini", ".DS_Store", ".gitignore",
               ".gitattributes", ".editorconfig", ".nojekyll"}
# Inert for static_only (for no_ui an image or font may belong to an interface): media, captions, archives and feeds,
# which cannot run or take input. Not PDF or office files: they can carry scripts and forms. SVG is read like a page.
INERT_MEDIA_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".ico", ".bmp", ".tif", ".tiff", ".heic",
                   ".heif", ".jxl", ".cur", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp4", ".m4v", ".webm", ".mov",
                   ".mkv", ".avi", ".ogv", ".mp3", ".m4a", ".aac", ".flac", ".opus", ".oga", ".ogg", ".wav", ".vtt",
                   ".srt", ".zip", ".gz", ".tgz", ".tar", ".bz2", ".xz", ".7z", ".rss", ".atom", ".webmanifest"}
# Inert for no_ui only: configuration and data that cannot draw an interface (not CI workflows: see WORKFLOW).
NO_UI_DATA_EXT = {".json", ".jsonc", ".json5", ".toml", ".ini", ".cfg", ".yaml", ".yml", ".lock", ".sum", ".xml",
                  ".csv", ".tsv", ".properties", ".proto", ".graphql", ".gql", ".pyi", ".typed", ".in"}
NO_UI_NAMES = {"Makefile", ".dockerignore", "py.typed", "MANIFEST.in"}
WORKFLOW = re.compile(r"(^|/)\.github/workflows/|(^|/)(\.gitlab-ci|\.travis|azure-pipelines|bitbucket-pipelines|"
                      r"cloudbuild)\.ya?ml$|(^|/)Jenkinsfile$")
# Declared dependencies known to draw no interface (on top of every name in DEPS). Any other declared dependency
# could be a UI toolkit the scan has no entry for, so no_ui does not hold.
KNOWN_NON_UI = {"python", "pyyaml", "yaml", "numpy", "pandas", "scipy", "rich", "colorama", "tqdm", "pydantic", "attrs",
                "toml", "tomli", "tomli-w", "packaging", "setuptools", "wheel", "hatchling", "poetry-core", "flit-core",
                "pytest", "typing-extensions", "python-dateutil", "pytz", "certifi", "charset-normalizer", "idna",
                "six", "jsonschema", "tabulate", "loguru", "structlog", "orjson", "ujson", "regex", "filelock",
                "platformdirs", "psutil", "pygments", "typescript", "eslint", "prettier", "jest", "vitest", "mocha",
                "ts-node", "tsx", "esbuild", "@types/", "lodash", "chalk", "minimist", "debug", "dotenv", "zod",
                "uuid", "semver", "glob", "fs-extra", "serde", "serde-json", "serde_json", "tokio", "anyhow",
                "thiserror", "log", "env-logger", "env_logger", "rand", "chrono", "testify", "rake", "rspec",
                "minitest", "rubocop", "junit", "junit-jupiter", "slf4j-api", "go"}
# Folders left out without blocking: version control, installed dependencies, caches, editor settings, and this
# tool's own files. Every other skipped folder is named in blocked_by, build output included (dist, build, .next,
# out, target, coverage, ...): a committed build can hold the whole UI. bin/ is read like any other folder.
SILENT_DIRS = {".git", ".hg", ".svn", "node_modules", "bower_components", "jspm_packages", ".venv", "venv",
               "site-packages", "__pycache__", ".tox", ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".cache",
               ".turbo", ".parcel-cache", ".gradle", ".idea", ".vscode", "Pods", ".clickthrough", "clickthrough-tests",
               ".claude", ".agents", ".clickthrough-backups", ".userflow", "userflow-tests"}
# Any element: a template holding one is treated as a page (when unsure, the signal counts as present).
ANY_TAG = re.compile(r"<(?:!doctype\b|/?[a-zA-Z][\w-]*(?:\s[^<>]*)?/?>)", re.I)
# What makes a page more than text to read: each can run code, send data or take input.
PAGE_NOT_PLAIN = [("a script", re.compile(r"<script\b", re.I)),
                  ("an event handler", re.compile(r"<[a-zA-Z][^<>]*\son[a-z]+\s*=", re.I)),
                  ("a form", re.compile(r"<form\b", re.I)),
                  ("a formaction", re.compile(r"\bformaction\s*=", re.I)),
                  ("a javascript: URL", re.compile(r"javascript\s*:", re.I)),
                  ("an embedded frame or object", re.compile(r"<(iframe|object|embed)\b", re.I))]
# Form tags with their attributes (quoted values may hold ">"), and action / formaction values.
FORM_TAG = re.compile(r"<(form|button|input)\b((?:\"[^\"<]*\"|'[^'<]*'|[^<>\"'])*)>", re.I)
# No "\s*" inside the quotes: with an unclosed quote it would backtrack over every space (quadratic). The value is
# stripped afterwards.
ACTION_ATTR = re.compile(r"(?<![\w-])(form)?action\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>\"']+))", re.I)
# Generator banners are looked for only at the start of a line: a repeated phrase in one long line would make the
# search quadratic.
BANNER_CHARS = 1000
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
LOCALE_DIR = re.compile(r"(^|/)(locales?|i18n|translations|lang)/")
MAX_BYTES = inventory.MAX_BYTES
MAX_EVIDENCE = 8

# Dependency names (lower case, "_" read as "-") that raise a signal, from
# manifests and import lines. A name ending in "/" matches a package scope.
DEPS = {
    "web_ui": {"react", "react-dom", "vue", "svelte", "@angular/core", "next", "nuxt", "solid-js", "preact",
               "astro", "@remix-run/react", "gatsby", "ember-source", "alpinejs", "htmx.org", "jquery",
               "streamlit", "gradio", "dash", "nicegui", "python-fasthtml", "fasthtml", "reflex"},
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
                  "microsoft.maui.controls", "use-wpf", "use-windowsforms", "use-maui", "wx", "customtkinter",
                  "dearpygui", "pygobject", "gi", "fyne", "gioui.org", "eframe", "egui", "iced", "slint", "gtk",
                  "gtk4", "tauri", "wails"},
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
                "blessed", "ink", "curses", "bubbletea", "tview", "ratatui", "tui", "cursive", "phaser", "three", "pixi.js", "mkdocs", "mkdocs-material", "sphinx", "docusaurus",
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
    # Swift: SwiftUI, UIKit, AppKit and the umbrella frameworks that bring them in (Cocoa, WatchKit, TVUIKit), and
    # SpriteKit/SceneKit views. Dart: Flutter and its packages, dart:html and dart:ui, AngularDart, package:web.
    "native_ui": re.compile(r"(\bandroidx\.compose\b|@Composable\b|"
                            r"^\s*(?:@\w+\s+)*import\s+(?:(?:struct|class|enum|protocol|func|var|let|typealias)\s+)?"
                            r"(?:SwiftUI|UIKit|AppKit|Cocoa|WatchKit|TVUIKit|SpriteKit|SceneKit|RealityKit)\b|"
                            r"\bjavafx\.|\bandroid\.widget\.|"
                            r"^\s*import\s+['\"](?:package:(?:flutter\w*|angular\w*|ngdart|web)/|dart:(?:html|ui)['\"]))"),
    # Servers written without a framework: the standard library, Go net/http, an edge worker's fetch handler.
    "http_api": re.compile(r"(\bBaseHTTPRequestHandler\b|\b(?:Threading)?HTTPServer\(|\bhttp\.server\b|"
                           r"\bhttp\.HandleFunc\(|\bhttp\.ListenAndServe\(|\bcreateServer\(|"
                           r"\bDeno\.serve\(|\bBun\.serve\(|addEventListener\(\s*['\"]fetch['\"]|"
                           r"^\s*export\s+default\s*\{\s*(?:async\s+)?fetch\s*\()"),
    # A user interface the categories cannot confirm: markup written by code, a game or terminal toolkit.
    "ui_hint": re.compile(r"(<(?:!doctype\s+html|html|body|form|button|input|h1)\b|\bpygame\.display\b|"
                          r"\bpyglet\.window\b|\barcade\.Window\b|\bcurses\.wrapper\(|\bcurses\.initscr\(|"
                          r"\btextual\.app\b|\.mainloop\(\)|\bShowAndRun\(\)|\bui\.run\()", re.I),
}
# A PHP file that emits HTML markup is a page, not only script code.
PHP_HTML = re.compile(r"<(?:!doctype|html|head|body|div|span|form|input|button|table|p|a|ul|ol|li|h[1-6]|"
                      r"section|main|nav|header|footer|select|textarea|label|img)\b", re.I)
STYLE_PATTERN = re.compile(r"@media\b[^{]*\b(max-width|min-width|orientation|hover|pointer)")
VIEWPORT = re.compile(r"<meta[^>]+name=[\"']viewport[\"']", re.I)
# In a page: a script (inline or loaded) and a form that posts to another site are code and an outbound call.
PAGE_SCRIPT = re.compile(r"<script\b", re.I)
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
QUOTED = re.compile(r"""(['"])((?:\\.|(?!\1)[^\\])*)\1""")
# Escapes, (?: (?= (?! (?< (?P groups, alternation. Not "(?, ?)" or "(?::jsonb)": SQL placeholders and casts.
REGEX_TEXT = re.compile(r"\\[bsdwBSDW.(]|\(\?(?::(?!:)|[=!<P])|\w\|\w")
# A statement written out with real spaces is SQL, whatever else the string holds: when unsure, it counts.
SQL_TEXT = re.compile(r"\b(INSERT\s+INTO|DELETE\s+FROM|UPDATE\s+\w+\s+SET|CREATE\s+TABLE|DROP\s+TABLE)\s", re.I)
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
    if REGEX_TEXT.search(strings[index].group(2)) and not SQL_TEXT.search(strings[index].group(2)):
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
# Otherwise the detector cannot tell; when one of its `not_if` facts holds (a
# positive reason) it adds the suggestion "likely does not apply" for a person to
# confirm. It never rules a category out itself. Keep it small and explicit.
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
CANNOT_TELL_NOTE = ("This tool answers only applies or cannot tell. cannot tell = no signal was found, but the detector "
                    "may have missed it; it counts as applies until a person decides. A 'likely does not apply' "
                    "suggestion is advice with its evidence, not a decision: marking a category not applicable is "
                    "that person's call, recorded in coverage.yaml and approved with ct-approve.py plan --by.")


def skipped(rel):
    """Under a folder the scan does not read. bin/ is read: it is where hand-written entry points and servers live."""
    parts = rel.replace(os.sep, "/").split("/")[:-1]
    return any((p in SKIP_DIRS and p != "bin") or (p.startswith(".") and p != ".github") for p in parts)


def norm(name):
    return name.strip().lower().replace("_", "-")


def _dep_index():
    """DEPS indexed once: whole names to their signals, and the prefixes (names ending in "/")."""
    exact, prefixes = {}, []
    for signal, names in DEPS.items():
        for dep in names:
            if dep.endswith("/"):
                prefixes.append((dep, signal))
            else:
                exact.setdefault(dep, set()).add(signal)
    return exact, prefixes


_DEP_EXACT, _DEP_PREFIXES = _dep_index()
_SIGNAL_ORDER = {signal: n for n, signal in enumerate(DEPS)}


def dep_signals(name):
    """The signals a dependency or import name raises: the name itself, a DEPS prefix it starts with, or (for a path
    such as github.com/x/gin) its last part. A dictionary lookup per name, not a pass over the whole table."""
    name = norm(name)
    hits = set(_DEP_EXACT.get(name, ()))
    if "/" in name and not name.startswith("@"):
        hits |= _DEP_EXACT.get(name.rsplit("/", 1)[-1], set())
    hits.update(signal for dep, signal in _DEP_PREFIXES if name.startswith(dep))
    return sorted(hits, key=_SIGNAL_ORDER.get)


# A Python import statement (also after "try:" and the like, or after ";"), and imports by name at run time.
PY_IMPORT = re.compile(r"^\s*(?:(?:try|else|finally)\s*:\s*)?(from|import)\s+(.*)")
PY_DYNAMIC_IMPORT = re.compile(r"\b(?:import_module|__import__)\(\s*['\"]([A-Za-z_][\w.]*)['\"]")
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
    except (OSError, ValueError, RecursionError):
        return set()
    if not isinstance(data, dict):
        return set()
    names = set()
    for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies", "require"):
        if isinstance(data.get(key), dict):
            names.update(data[key])
    return names


JSON_PAIR = re.compile(r"\"(@?[\w./-]+)\"\s*:\s*\"")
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
        # Every "name": "version" pair on the line (a compact file has them all on one), when it is a declared
        # dependency: scripts and other keys are not.
        return [m.group(1) for m in JSON_PAIR.finditer(line) if m.group(1) in declared]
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


def python_imports(line):
    """Every top-level module a Python line imports: each name of "import a, b as c", "from a import x", an import
    after "try:" or ";", and importlib.import_module("a") / __import__("a")."""
    names = [m.group(1).split(".")[0] for m in PY_DYNAMIC_IMPORT.finditer(line)]
    for part in line.split(";"):
        m = PY_IMPORT.match(part)
        if not m:
            continue
        rest = m.group(2).split("#")[0]
        items = [rest] if m.group(1) == "from" else rest.strip().strip("()\\").split(",")
        for item in items:
            name = re.match(r"\s*([A-Za-z_]\w*)", item)   # "from . import x" names no package
            if name:
                names.append(name.group(1))
    return names


def import_names(ext, line):
    if ext in (".py", ".pyx"):
        return python_imports(line)
    if ext in (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx", ".vue", ".svelte", ".astro"):
        return [m.group(1) for m in JS_IMPORT.finditer(line)]
    if ext in (".rb", ".rake"):
        m = RB_IMPORT.match(line)
        return [m.group(1)] if m else []
    return []


def regular(path):
    """True only for a regular file: never open a named pipe, socket or device (it can block forever)."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def read_text(path):
    """(lines, problem). problem is None when the file was decoded in full as text. A byte-order mark selects
    UTF-8, UTF-16 or UTF-32; without one the file must be UTF-8. A file that is not UTF-8 is still returned
    (decoded with replacement characters) so its signals count, but it is not "read in full"."""
    if not regular(path):
        return None, "not a regular file"
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None, "too large"
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return None, "unreadable"
    for bom, codec in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"),
                       (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(bom):
            try:
                return split_lines(data.decode(codec)), None
            except UnicodeDecodeError:
                return None, "not decodable as %s" % codec
    if b"\x00" in data:
        return None, "binary, or UTF-16 without a byte-order mark"
    try:
        return split_lines(data.decode("utf-8")), None
    except UnicodeDecodeError:
        return split_lines(data.decode("utf-8", errors="replace")), "not UTF-8"


def split_lines(text):
    """Lines as ct-inventory.py and Python's text mode number them: \r\n and \r become \n, and only \n ends a line.
    str.splitlines would also break at a form feed, \x85 or U+2028 and shift every later line number."""
    parts = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return [part + "\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def read_lines(path):
    """The file's lines, or None when it is not a regular file, too big or cannot be read."""
    return read_text(path)[0]


def template_is_page(name, ext, path):
    """A generic template is a page when its inner extension is HTML or it holds any tag (home.page.tmpl and
    base.layout.j2 are read: their inner part is a name, not a type). When unsure it is a page: one that cannot be
    read, or that holds anything that looks like an element."""
    if os.path.splitext(name[:-len(ext)])[1].lower() in (".html", ".htm", ".xhtml"):
        return True
    lines = read_lines(path)
    return lines is None or any(ANY_TAG.search(line) for line in lines)


def line_at(text):
    """A function from an offset in text to its 1-based line number: the newlines are found once, then each lookup
    is a binary search (recounting from the start for every match is quadratic on a page with many matches)."""
    newlines = [m.start() for m in re.finditer("\n", text)]
    return lambda offset: bisect.bisect_left(newlines, offset) + 1


def page_problems(text):
    """Why a page is not plain HTML that can do nothing but be read: scripts, handlers, forms, script URLs."""
    found = []
    for label, pattern in PAGE_NOT_PLAIN:
        m = pattern.search(text)
        if m:
            found.append("%s at line %d" % (label, line_at(text)(m.start())))
    return found


def forms_elsewhere(text):
    """(line, url) for every form action or button/input formaction that sends to another site."""
    out = []
    line = line_at(text)
    for tag in FORM_TAG.finditer(text):
        for attr in ACTION_ATTR.finditer(tag.group(2)):
            if attr.group(1) and tag.group(1).lower() == "form":
                continue   # formaction belongs on a button or input
            if not attr.group(1) and tag.group(1).lower() != "form":
                continue   # action belongs on the form
            value = (attr.group(2) or attr.group(3) or attr.group(4) or "").strip()
            if re.match(r"(https?:)?//", value, re.I):
                out.append((line(tag.start()), value))
    return out


def inert_kind(rel, name, ext):
    """The inert kinds that need no reading: (for static_only, for no_ui), or None when the file is something else."""
    # A licence text by name (LICENSE-MIT, COPYING.LESSER): only with no extension or a text one. license.php or
    # copying.js is read as what its extension says.
    licence = name.upper().startswith(("LICENSE", "LICENCE", "COPYING")) and ("." not in name or ext in INERT_TEXT_EXT)
    if name in INERT_NAMES or licence or ext in INERT_TEXT_EXT:
        return True, True
    if ext in INERT_MEDIA_EXT:
        return True, False   # for no_ui an image or font may belong to an interface
    if (ext in NO_UI_DATA_EXT or name in NO_UI_NAMES) and not WORKFLOW.search(rel):
        return False, True
    return None


def gather(root):
    """Walk the repository once. Returns (signals, counts)."""
    signals = {s: [] for s in SIGNALS}
    seen = set()

    def add(signal, path, line, match):
        key = (signal, path, line)
        if key not in seen:
            seen.add(key)
            signals[signal].append({"path": path, "line": line, "match": match.strip()[:80]})

    counts = {"files": 0, "web_ui": 0, "native_ui": 0, "script": 0, "style": 0, "manifests": [],
              "page_scripts": 0, "ui_files": [], "pages": [], "special": [], "unknown_deps": [],
              # Files and folders that are not on the inert list for each fact, by group, in the order found.
              "not_inert": {STATIC_ONLY: {}, NO_UI: {}}}

    marked = set()   # (fact, group, path): a set, so that each check is constant time on a large tree

    def block(rel, group, facts=(STATIC_ONLY, NO_UI)):
        for fact in facts:
            if (fact, group, rel) not in marked:
                marked.add((fact, group, rel))
                counts["not_inert"][fact].setdefault(group, []).append(rel)

    def walk_error(exc):
        rel = os.path.relpath(exc.filename or root, root).replace(os.sep, "/")
        block(rel + "/", "folder")

    ignored = set()   # non-page templates and generated docs: the code map's findings in them do not count
    generated = set()   # generated source: only signals that could block a suggestion count
    redis, queue = set(), False   # Redis entries, and whether a job queue (which uses Redis as its broker) was found
    unknown = set()   # declared dependencies the scan has no entry for (counts["unknown_deps"] keeps their order)
    for dirpath, dirnames, filenames in os.walk(root, onerror=walk_error):
        rel_dir = os.path.relpath(dirpath, root)
        kept = []
        for d in sorted(dirnames):
            rel = os.path.normpath(os.path.join(rel_dir, d)).replace(os.sep, "/")
            if os.path.islink(os.path.join(dirpath, d)):
                block(rel + "/", "link")   # not followed: what it points to was not read
            elif d in SILENT_DIRS:
                continue   # version control, installed dependencies, build output and caches
            elif skipped(rel + "/x"):
                block(rel + "/", "folder")
            else:
                kept.append(d)
        dirnames[:] = kept
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            ext = ".blade.php" if name.lower().endswith(".blade.php") else os.path.splitext(name)[1].lower()
            if os.path.islink(path):
                block(rel, "link")
                continue
            if not regular(path):
                counts["special"].append(rel)
                block(rel, "unread")
                continue
            if inventory.is_test_path(rel):
                test_file(rel, path, ext, block)
                continue
            if name.endswith((".min.js", ".min.css")):
                block(rel, "minified", (NO_UI,) if name.endswith(".min.css") else (STATIC_ONLY, NO_UI))
                if name.endswith(".min.css"):
                    counts["style"] += 1
                continue
            manifest = name in MANIFESTS or name.endswith(".csproj") or re.match(r"requirements[\w.-]*\.txt$", name)
            if manifest:
                counts["manifests"].append(rel)
            if not ext and not manifest and shebang(path):
                ext = shebang_ext(path)   # read an extensionless script as the language its #! line names
                if not ext:
                    block(rel, "other_code")
                    continue
            locale_file = LOCALE_DIR.search(rel) and ext in (".json", ".po", ".yml", ".yaml", ".properties", ".ftl")
            if name == "AndroidManifest.xml" or (ext == ".xml" and "/res/layout" in "/" + rel):
                counts["native_ui"] += 1
                add("native_ui", rel, 1, "Android UI file")
                continue
            if ext == ".po" or locale_file:
                add("i18n", rel, 1, "translation file")
                block(rel, "type", (STATIC_ONLY,))
                continue
            if re.match(r"tailwind\.config\.(js|cjs|mjs|ts)$", name):
                add("responsive", rel, 1, "Tailwind config (mobile-first breakpoints)")
            if SITE_CONFIG.match(name):
                add("ui_hint", rel, 1, "site generator configuration (%s): the repository builds a website" % name)
            ui_ext = ext in WEB_UI_EXT
            if ext in GENERIC_TEMPLATE_EXT and not template_is_page(name, ext, path):
                ignored.add(rel)
                block(rel, "template")   # a configuration or code template (read: no markup), not inert either
                continue
            if ext in (".html", ".htm") and any(DOC_GENERATOR.search(line[:BANNER_CHARS]) for line in (read_lines(path) or [])[:40]):
                ignored.add(rel)
                block(rel, "generated_docs")
                continue   # generated API documentation: not the product's interface, but not inert
            if ext == ".svg":
                lines, problem = read_text(path)
                if problem or page_problems("".join(lines or [])):
                    block(rel, "page" if not problem else "unread", (STATIC_ONLY,))
                block(rel, "type", (NO_UI,))
                continue
            kind = inert_kind(rel, name, ext)
            if kind is not None and not manifest:
                for fact, inert in zip((STATIC_ONLY, NO_UI), kind):
                    if not inert:
                        block(rel, "type", (fact,))
                continue
            if ext in OTHER_CODE_EXT:
                block(rel, "other_code")
                continue
            if not (manifest or ui_ext or ext in STYLE_EXT or ext in SCRIPT_EXT or ext in NATIVE_UI_EXT):
                block(rel, "workflow" if WORKFLOW.search(rel) else "type")
                continue
            counts["files"] += 1
            if ext in WEB_UI_EXT:
                counts["web_ui"] += 1
                counts["ui_files"].append(rel)
                add("web_ui", rel, 1, "UI file (%s)" % ext)
                if ext not in STATIC_PAGE_EXT:
                    block(rel, "rendered", (STATIC_ONLY,))
            if ext in NATIVE_UI_EXT:
                counts["native_ui"] += 1
                add("native_ui", rel, 1, "native UI source (%s)" % ext)
            if ext in SCRIPT_EXT:
                counts["script"] += 1
            if ext in STYLE_EXT:
                counts["style"] += 1
                if ext != ".css":
                    block(rel, "rendered", (STATIC_ONLY,))   # Sass and Less need a build step
            if manifest or ext in SCRIPT_EXT:
                block(rel, "code", (STATIC_ONLY,))
            if ext == ".sql" or ext == ".prisma" or re.search(r"(^|/)(migrations|migrate|alembic)/", rel):
                if ext in SCRIPT_EXT:
                    add("persistence", rel, 1, "schema or migration file")
            lines, problem = read_text(path)
            if problem:
                block(rel, "encoding" if lines is not None else "unread")
            if lines is None:
                continue
            if ext in SCRIPT_EXT and (name.endswith(".d.ts") or any(GENERATED_CODE.search(line[:BANNER_CHARS]) for line in lines[:5])):
                generated.add(rel)   # type declarations and generated code: parameter names, not behaviour
            if manifest and DEV_REQUIREMENTS.match(name):
                continue   # development tools, not the product
            declared = json_dependencies(path) if name in ("package.json", "composer.json") else ()
            if manifest:
                deps = declared_dependencies(name, path, lines)
                if deps is None:
                    block(rel, "manifest", (NO_UI,))   # its dependencies could not be listed, so not checked
                for dep in deps or []:
                    if dep not in unknown and not known_dependency(dep):
                        unknown.add(dep)
                        counts["unknown_deps"].append(dep)
            if ext in STATIC_PAGE_EXT:
                text = "".join(lines)   # the whole page: long lines, and tags spread over several lines
                counts["pages"].append(rel)
                line_of = line_at(text)
                for m in PAGE_SCRIPT.finditer(text):
                    counts["page_scripts"] += 1
                    add("ui_hint", rel, line_of(m.start()),
                        "page script: " + text[m.start():m.start() + 70])
                for number, url in forms_elsewhere(text):
                    add("outbound", rel, number, "form posts to another site: " + url)
                if page_problems(text):
                    block(rel, "page", (STATIC_ONLY,))
            keep = BLOCKING_SIGNALS if rel in generated else SIGNALS
            for number, line in enumerate(lines, 1):
                if len(line) > 600:
                    if ext not in STYLE_EXT and ext not in STATIC_PAGE_EXT:
                        block(rel, "partly_read")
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
                    if name == "package.json" and re.search(r'"bin"\s*:', line):   # also in a one-line file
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
                            redis.add((rel, number))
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
    texts, config_vars = {}, []
    items, counts["code_map_left_out"] = code_map(root)
    for item in sorted(items, key=lambda i: i["where"]):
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


# The code map (ct-inventory.py) analyses whole files. Each file gets this many seconds; one that takes longer, or that
# the code map cannot handle, is left out and named, and every other file still counts.
CODE_MAP_SECONDS = 5.0


class CodeMapTimeout(Exception):
    pass


def regular_target(path):
    """True when the path, followed through any link, is a regular file."""
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except OSError:
        return False


def code_map_files(root):
    """(folder, name, path relative to root) of every file the code map reads, in walk order: only regular files
    (never a link, pipe, socket or device), in folders both this scan and ct-inventory read."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))
                       and d not in SILENT_DIRS
                       and (d not in inventory.SKIP_DIRS and not d.startswith(".") or d == ".github")
                       and not skipped(os.path.normpath(os.path.join(rel_dir, d, "x")).replace(os.sep, "/"))]
        for name in filenames:
            path = os.path.join(dirpath, name)
            if regular(path):
                out.append((dirpath, name, os.path.relpath(path, root).replace(os.sep, "/")))
    return out


def code_map(root):
    """(items, left out) from ct-inventory's scan, one file at a time, each bounded in time where the platform allows
    it (not on Windows). A file that times out or fails is left out and named; the scan goes on from the next file
    and keeps everything found before it, so one bad file never costs the others' signals."""
    left_out = []
    files = code_map_files(root)
    state = {}
    position = [0]   # the next file to give the code map
    current = [None, 0]   # the file being read, and where its items start in state["found"]
    timer = hasattr(os_signal, "setitimer")
    real_walk = os.walk

    def alarm(signum, frame):
        # A time-out ends the file or step being read. When the signal lands in this function's own bookkeeping
        # (moving to the next file, arming the timer, handling a failure), whatever was being read has already
        # finished or been dealt with: raising there would blame the wrong file, or skip one without naming it.
        if frame is not None and frame.f_code in own:
            return
        raise CodeMapTimeout()

    def arm(what):
        current[0], current[1] = what, len(state.get("found", []))
        if timer:
            os_signal.setitimer(os_signal.ITIMER_REAL, CODE_MAP_SECONDS)

    def walk(top, *args, **kwargs):
        while position[0] < len(files):
            dirpath, name, rel = files[position[0]]
            position[0] += 1
            arm(rel)
            yield dirpath, [], [name]   # one file at a time, so that each one has its own time bound

    def step(phase):   # a joining step after the walk (Python, client-side or ASP.NET routes): bounded on its own
        arm("(%s)" % phase)

    def safe_open(path, *args, **kwargs):
        if not regular_target(path):
            raise OSError(errno.EINVAL, "not a regular file", path)
        return open(path, *args, **kwargs)

    own = {code_map.__code__, walk.__code__, arm.__code__, step.__code__}
    previous = None
    if timer:
        try:
            previous = os_signal.signal(os_signal.SIGALRM, alarm)
        except ValueError:   # not the main thread: no time bound
            timer = False
    os.walk, inventory.open = walk, safe_open
    try:
        while True:
            try:
                return inventory.scan(root, [], state, step), left_out
            except Exception as exc:   # a time-out, or RecursionError, MemoryError or a shape error in one file
                if timer:
                    os_signal.setitimer(os_signal.ITIMER_REAL, 0)
                what = current[0] or "(the code map)"
                reason = ("took over %g seconds" % CODE_MAP_SECONDS if isinstance(exc, CodeMapTimeout)
                          else "the code map failed on it (%s)" % type(exc).__name__)
                left_out.append({"path": what, "reason": reason})
                # Drop what that file (or step) had added so far, and its entries in the tables the joining steps
                # read; then go on from the next file, or skip the step.
                del state.setdefault("found", [])[current[1]:]
                for table in ("client", "pyfiles", "csfiles"):
                    for key in (what, what.replace("/", os.sep)):
                        state.setdefault(table, {}).pop(key, None)
                if what.startswith("("):
                    if what == "(the code map)" or what[1:-1] in state.setdefault("skip", set()):
                        return state["found"], left_out   # failed outside any file or step: keep what was found
                    state["skip"].add(what[1:-1])
    finally:
        if timer:
            os_signal.setitimer(os_signal.ITIMER_REAL, 0)
            os_signal.signal(os_signal.SIGALRM, previous)
        os.walk = real_walk
        del inventory.open


REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def declared_dependencies(name, path, lines):
    """The product dependencies a manifest declares, or None when this kind of manifest is not parsed here."""
    if name.startswith("requirements") and name.endswith(".txt"):
        return [m.group(1) for line in lines if not line.lstrip().startswith(("#", "-"))
                for m in [REQUIREMENT_NAME.match(line)] if m]
    if name in ("pyproject.toml", "Cargo.toml"):
        try:
            data = tomllib.loads("".join(lines))
        except (tomllib.TOMLDecodeError, UnicodeError, RecursionError):
            return None

        def table(value, *keys):   # a nested table, or None when any level has another shape
            for key in keys:
                value = value.get(key, {}) if isinstance(value, dict) else None
            return value if isinstance(value, dict) else None

        if name == "Cargo.toml":
            deps = table(data, "dependencies")
            return None if deps is None else list(deps)
        project, poetry = table(data, "project"), table(data, "tool", "poetry", "dependencies")
        extras = table(project or {}, "optional-dependencies")
        reqs = (project or {}).get("dependencies", [])
        if project is None or poetry is None or extras is None or not isinstance(reqs, list) or \
                any(not isinstance(v, list) for v in extras.values()):
            return None   # not the shape this scan reads: its dependencies are not listed
        reqs = reqs + [r for extra in extras.values() for r in extra]
        return [m.group(1) for r in reqs if isinstance(r, str) for m in [REQUIREMENT_NAME.match(r)] if m] + \
            list(poetry)
    if name == "package.json":
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(data, dict):
            return None   # valid JSON, but not a package manifest: its dependencies are not listed
        return [d for key in ("dependencies", "peerDependencies", "optionalDependencies")
                for d in (data.get(key) or {}) if isinstance(data.get(key), dict)]
    if name == "Gemfile":
        return [m.group(1) for line in lines for m in [re.match(r"^\s*gem\s+['\"]([\w.-]+)['\"]", line)] if m]
    if name == "go.mod":
        block, out = False, []
        for line in lines:
            text = line.split("//")[0].strip()
            if text.startswith("require ("):
                block = True
            elif block and text == ")":
                block = False
            elif block and text:
                out.append(re.sub(r"/v[0-9]+$", "", text.split()[0]))
            elif text.startswith("require "):
                out.append(re.sub(r"/v[0-9]+$", "", text.split()[1]))
        return out
    return None


def known_dependency(name):
    """A dependency the scan has an entry for: in DEPS (any category) or known to draw no interface."""
    n = norm(name)
    last = n.rsplit("/", 1)[-1] if "/" in n and not n.startswith("@") else n
    return bool(dep_signals(name)) or n in KNOWN_NON_UI or last in KNOWN_NON_UI or n.startswith(KNOWN_NON_UI_PREFIXES)


KNOWN_NON_UI_PREFIXES = tuple(sorted(k for k in KNOWN_NON_UI if k.endswith("/")))


def test_file(rel, path, ext, block):
    """Test code raises no signals, but it is only inert for no_ui when it was read in full as source and shows no
    interface or server; for static_only it is never inert."""
    block(rel, "test", (STATIC_ONLY,))
    if ext not in SCRIPT_EXT or ext in WEB_UI_EXT:
        block(rel, "test", (NO_UI,))
        return
    lines, problem = read_text(path)
    if problem or lines is None or any(len(line) > 600 for line in lines):
        block(rel, "test", (NO_UI,))
        return
    for line in lines:
        if is_comment(ext, line):
            continue
        if any(s in BLOCKING_SIGNALS for dep in import_names(ext, line) for s in dep_signals(dep)) or any(
                (m := CODE_PATTERNS[s].search(line)) and not mentioned_not_used(line, m.start())
                for s in ("http_api", "ui_hint", "web_ui") if s in CODE_PATTERNS):
            block(rel, "test", (NO_UI,))
            return


def shebang(path):
    """Whether an extensionless regular file starts with #!."""
    if os.path.splitext(path)[1] or not regular(path):
        return False
    try:
        with open(path, "rb") as handle:
            return handle.read(2) == b"#!"
    except OSError:
        return False


def shebang_ext(path):
    """The extension to read an extensionless #! script as, or None for an interpreter with no patterns here."""
    if not regular(path):
        return None
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            first = handle.readline()
    except OSError:
        return None
    return next((ext for pattern, ext in SHEBANG_LANG if pattern.search(first)), None)


def read_yaml(path, label):
    if not os.path.lexists(path):
        return None
    if not regular_target(path):   # a named pipe or a device would block or never end
        raise ValueError("%s is not a regular file" % label)
    try:
        if os.path.getsize(path) > MAX_BYTES:
            raise ValueError("%s is over %d bytes" % (label, MAX_BYTES))
        with open(path, encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError("%s cannot be read: %s" % (label, exc))
    except (RecursionError, MemoryError):
        raise ValueError("%s is nested too deeply to read" % label)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("%s must be a mapping" % label)
    return data


def short(value, quote=True):
    """A value read from YAML, for a message. Scalars are shown (cut at 80 characters); a list or mapping is named,
    never rendered: YAML aliases let a file of a few hundred bytes describe billions of elements."""
    if value is None or isinstance(value, (str, int, float, bool, datetime.date)):
        text = str(value)
        text = text[:80] + ("..." if len(text) > 80 else "")
        return repr(text) if quote else text
    return "<a %s>" % type(value).__name__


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
        ids = ", ".join(short(p.get("id") or p.get("name")) for p in named[:20])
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
    groups = counts["not_inert"][NO_UI]
    blockers += not_inert(groups, ["type"], NO_UI)
    if counts["unknown_deps"]:
        blockers.append("%d declared dependency(ies) the scan has no entry for, any of which could draw an interface, "
                        "e.g. %s" % (len(counts["unknown_deps"]), ", ".join(counts["unknown_deps"][:3])))
    if signals["ui_hint"]:
        e = signals["ui_hint"][0]
        blockers.append("a possible user interface was found (%s:%s %s)" % (e["path"], e["line"], e["match"]))
    if not (signals["cli"] or signals["jobs"]):
        blockers.append("no positive sign of another interface (a command-line entry point or a background worker), "
                        "so the absence of a user interface is not established")
    return blockers + not_inert(groups, [g for g in groups if g != "type"], NO_UI)


# Why a file or folder is not on the inert list, per fact. Each names up to three paths.
NOT_INERT = {
    "type": {NO_UI: "%d file(s) of a type the scan does not recognise, e.g. %s",
             STATIC_ONLY: "%d file(s) that are not plain pages, CSS, media, archives, feeds or text, e.g. %s"},
    "folder": "%d folder(s) skipped or not listable, so not read, e.g. %s",
    "link": "%d symbolic link(s), not followed, e.g. %s",
    "unread": "%d file(s) not read (too large, unreadable, binary, or not a regular file), e.g. %s",
    "encoding": "%d file(s) not valid UTF-8 (or UTF-16/32 with a byte-order mark), e.g. %s",
    "partly_read": "%d file(s) with lines over 600 characters that were not read, e.g. %s",
    "minified": "%d minified file(s), not read, e.g. %s",
    "other_code": "%d script or source file(s) in a language the scan has no patterns for, e.g. %s",
    "workflow": "%d CI workflow file(s), which can run jobs and call out, e.g. %s",
    "template": "%d template(s) holding no markup (configuration or code), e.g. %s",
    "generated_docs": "%d generated documentation page(s), e.g. %s",
    "test": "%d test or story file(s) that could hold an interface or server, e.g. %s",
    "code": "%d source or package file(s): code that can store data, call out or check access, e.g. %s",
    "manifest": "%d manifest(s) whose dependencies this scan does not list (setup.py, pom.xml, ...), e.g. %s",
    "rendered": "%d file(s) rendered by a server or a build (templates, components, Sass), e.g. %s",
    "page": "%d page(s) with a script, event handler, form, formaction, javascript: URL or frame, e.g. %s",
}


def not_inert(groups, keys, fact):
    """A suggestion may only rest on files that were read and found inert: name the ones that were not."""
    out = []
    for key in keys:
        if groups.get(key):
            text = NOT_INERT[key][fact] if isinstance(NOT_INERT[key], dict) else NOT_INERT[key]
            out.append(text % (len(groups[key]), ", ".join(groups[key][:3])))
    return out


def facts_from(counts, signals):
    """Positive reasons to suggest a category likely does not apply. Each holds only with evidence, which the
    proposal lists, and only when every file and folder was walked and found inert."""
    ui = counts["web_ui"] or counts["native_ui"] or signals["web_ui"] or signals["native_ui"]
    if ui:
        e = (signals["web_ui"] or signals["native_ui"] or [{"path": (counts["ui_files"] or ["?"])[0], "line": 1}])[0]
        blockers = ["a user interface was found (%s:%s)" % (e["path"], e["line"])]
    else:
        blockers = ui_blockers(counts, signals)
    no_ui = bool(counts["files"]) and not ui and not blockers
    interface = [dict(e, signal=s) for s in ("cli", "jobs") for e in signals[s][:3]]
    no_ui_evidence = [{"path": m, "line": 1, "match": "package manifest", "signal": NO_UI}
                      for m in counts["manifests"][:2]] + interface if no_ui else []
    groups = counts["not_inert"][STATIC_ONLY]
    static_blockers = not_inert(groups, list(groups), STATIC_ONLY)
    if not counts["pages"]:
        static_blockers.insert(0, "no plain HTML page was found, so a site of static pages is not established")
    if signals["outbound"]:
        e = signals["outbound"][0]
        static_blockers.append("an outbound call (%s:%s %s)" % (e["path"], e["line"], e["match"]))
    static_only = bool(counts["pages"]) and not counts["script"] and not static_blockers
    static_evidence = [{"path": p, "line": 1, "match": "plain page: no script, handler, form or frame",
                        "signal": STATIC_ONLY} for p in counts["pages"][:MAX_EVIDENCE]] if static_only else []
    return {
        NO_UI: {"holds": no_ui and bool(no_ui_evidence),
                "reason": "classified as a library or command-line tool with no user interface: recognised "
                          "manifest (%s), a command-line entry point or background worker, no server or HTTP "
                          "handler, no UI files (HTML, JSX/TSX, Vue, Svelte, server templates, PHP emitting HTML, "
                          "native app sources), no UI or game toolkit the scan knows, no markup written by code, and "
                          "every file and folder was read and is source, a manifest, configuration or text (%d source "
                          "files)" % (", ".join(counts["manifests"][:3]), counts["files"]),
                "evidence": no_ui_evidence, "blocked_by": blockers},
        STATIC_ONLY: {"holds": static_only,
                      "reason": "only plain static pages (%d) and CSS, media and text: no server or script code at "
                                "all, no page scripts, event handlers, forms or frames, so nothing stores data, calls "
                                "out, runs jobs or checks access" % len(counts["pages"]),
                      "evidence": static_evidence, "blocked_by": static_blockers},
    }


SUGGESTION = "likely does not apply"
TO_CONFIRM = ("A suggestion, not a decision: reading patterns cannot prove that something is absent. Only a person "
              "may rule this category out: they set the check's status to not_applicable with their own reason in "
              ".clickthrough/coverage.yaml, then approve the plan with ct-approve.py plan --by \"<who>\".")


def decide(signals, facts):
    """applies (signals found, with evidence) or cannot_tell. Never "does not apply": where a positive reason to think
    so holds, the row stays cannot_tell and carries a suggestion, its reason and evidence, for a person to confirm."""
    rows = []
    for rule in RULES:
        found = [s for s in rule["applies_if"] if signals[s]]
        holding = [f for f in rule["not_if"] if facts[f]["holds"] and facts[f]["evidence"]]
        evidence = [dict(e, signal=s) for s in found for e in signals[s][:MAX_EVIDENCE]]
        surface = [s for s in rule.get("needs_surface", []) if signals[s]]
        suggestion = suggestion_reason = None
        if found and rule.get("needs_surface") and not surface:
            decision = "cannot_tell"
            needed = "user interface or server" if "http_api" in rule["needs_surface"] else "user interface"
            because = ("signals found: %s, but no %s was found to exercise them (an SDK's parameters or a model's "
                       "fields are not a flow%s)" % (", ".join(found), needed, "" if "http_api" in rule["needs_surface"]
                                                     else "; a browser clock needs a user interface, a server alone "
                                                          "is not enough"))
        elif found:
            decision = "applies"
            because = "signals found: " + ", ".join(found)
        else:
            decision = "cannot_tell"
            because = "no signal found for: %s; that is not proof of absence" % ", ".join(rule["applies_if"])
            if holding:
                suggestion, suggestion_reason = SUGGESTION, facts[holding[0]]["reason"]
                evidence = facts[holding[0]]["evidence"]
            else:
                blocked = [b for f in rule["not_if"] for b in facts[f].get("blocked_by", [])]
                if blocked:
                    because += "; no reason to suggest it does not apply: " + "; ".join(blocked)
        rows.append({"id": rule["id"], "label": rule["label"], "decision": decision, "because": because,
                     "suggestion": suggestion, "suggestion_reason": suggestion_reason,
                     "to_confirm": TO_CONFIRM if suggestion else None,
                     "coverage_category": rule["coverage"], "signals": found, "evidence": evidence,
                     "tool": rule["tool"], "doc": rule["doc"], "needs": rule["needs"]})
    return rows


def coverage_proposal(rows):
    """Every entry is untested: the proposal never rules a category out. A suggestion is carried as advice, with
    its evidence and what a person must do to confirm it."""
    out = []
    for row in rows:
        if not row["coverage_category"]:
            continue
        entry = {"id": COVERAGE_IDS[row["coverage_category"]], "category": row["coverage_category"],
                 "status": "untested", "flows": [], "expected": EXPECTED[row["coverage_category"]],
                 "proposed": row["decision"], "why": row["because"]}
        if row["suggestion"]:
            entry.update(suggestion=row["suggestion"], suggestion_reason=row["suggestion_reason"],
                         to_confirm=row["to_confirm"])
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
                raise ValueError(".clickthrough/coverage.yaml: check %s has %s %s; it must be a single name"
                                 % (short(check.get("id")), key, short(check.get(key))))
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
                                   "reason": reason if reason is None or isinstance(reason, str) else short(reason, quote=False),
                                   "signals": row["signals"],
                                   "evidence": ["%s:%s %s" % (e["path"], e["line"], e["match"])
                                                for e in row["evidence"][:MAX_EVIDENCE]]})
        elif status == "not_applicable":
            notes.append("%s (%s) is marked not applicable; the detector found no signal either way%s, so this "
                         "rests on the person's decision" % (cid, check.get("category"),
                                                             " (it suggests: %s)" % row["suggestion"]
                                                             if row["suggestion"] else ""))
        elif row["suggestion"]:
            notes.append("%s (%s) is %s; the detector suggests it %s (%s). A person must confirm that before it "
                         "is marked not applicable" % (cid, check.get("category"), status, row["suggestion"],
                                                       row["suggestion_reason"]))
    present = {c.get("category") for c in checks}
    for category in sorted(set(by_category) - present):
        row = by_category[category]
        notes.append("coverage.yaml has no check for category %s (detector: %s%s)"
                     % (category, row["decision"], ", suggests: " + row["suggestion"] if row["suggestion"] else ""))
    return {"contradictions": contradictions, "notes": notes}


def table(rows):
    marks = {"applies": "applies", "cannot_tell": "cannot tell -> applies"}
    out = ["| Category | Decision | Why | Covered by | Needs |", "|---|---|---|---|---|"]
    for r in rows:
        mark, why = marks[r["decision"]], r["because"]
        if r["suggestion"]:
            mark += " (suggests: %s; a person must confirm)" % r["suggestion"]
            why += "; suggested because: " + r["suggestion_reason"]
        if r["evidence"]:
            e = r["evidence"][0]
            why += " (e.g. %s:%s)" % (e["path"], e["line"])
        out.append("| %s | %s | %s | %s (%s) | %s |" % (r["label"], mark, why.replace("|", "/"),
                                                     r["tool"], r["doc"], ", ".join(r["needs"])))
    return "\n".join(out)


def write_proposal(root, proposal):
    """Write .clickthrough/applicability.yaml inside the project, never through a symbolic link: a link committed in
    a repository could point anywhere. Written to a temporary file, then moved into place."""
    out_dir = os.path.join(root, ".clickthrough")
    target = os.path.join(out_dir, "applicability.yaml")
    if os.path.islink(out_dir) or (os.path.lexists(out_dir) and not os.path.isdir(out_dir)):
        raise OSError(errno.EEXIST, ".clickthrough is a symbolic link or not a folder; refusing to write through it")
    if os.path.lexists(target) and not regular(target):
        raise OSError(errno.EEXIST, ".clickthrough/applicability.yaml is a symbolic link or not a regular file; "
                                    "refusing to write through it")
    created = not os.path.isdir(out_dir)
    temp = os.path.join(out_dir, ".applicability.yaml.%d.tmp" % os.getpid())
    try:
        os.makedirs(out_dir, exist_ok=True)
        if os.path.realpath(out_dir) != os.path.join(os.path.realpath(root), ".clickthrough"):
            raise OSError(errno.EXDEV, ".clickthrough does not resolve inside the project; refusing to write")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("# Proposal from ct-applicable.py. Review it; it approves nothing and rules nothing out. "
                         "See docs/applicability.md.\n")
            yaml.safe_dump(proposal, handle, sort_keys=False, width=120, allow_unicode=True)
        os.replace(temp, target)
    except OSError:
        if os.path.lexists(temp):
            os.remove(temp)
        if created and os.path.isdir(out_dir) and not os.listdir(out_dir):
            os.rmdir(out_dir)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("project", nargs="?", default=".")
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the result and write nothing (for a read-only checkout)")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):   # a console that cannot show a character gets an escape, not a crash
            stream.reconfigure(errors="backslashreplace")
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
                         "(keeping or rewriting expected outcomes), then runs ct-approve.py plan --by \"<who>\". "
                         "Every entry is proposed as untested. A 'likely does not apply' suggestion rules nothing "
                         "out: only that person may mark a check not_applicable, with their own reason.",
        "coverage_proposal": coverage_proposal(rows),
        "capabilities": [dict({k: r[k] for k in ("id", "decision", "because", "suggestion", "suggestion_reason",
                                                 "tool", "doc", "needs")},
                              evidence=["%s:%s %s" % (e["path"], e["line"], e["match"])
                                        for e in r["evidence"][:MAX_EVIDENCE]])
                         for r in rows],
        "disagreements_with_coverage": comparison,
    }
    written = False
    if not args.dry_run:
        try:
            write_proposal(root, proposal)
            written = True
        except OSError as exc:
            # Still print the result below: a contradiction must not be lost because the proposal could not be saved.
            print("cannot write .clickthrough/applicability.yaml in %s (%s). Nothing was written; run again with "
                  "--dry-run to print the result without writing." % (root, exc.strerror or exc), file=sys.stderr)
    contradicted = bool(comparison and comparison["contradictions"])
    if args.json:
        print(json.dumps({"version": 1, "scanned": counts,
                          "facts": facts,
                          "signals": {s: {"found": bool(v), "count": len(v), "evidence": v[:MAX_EVIDENCE]}
                                      for s, v in signals.items()},
                          "categories": rows, "coverage": comparison, "note": CANNOT_TELL_NOTE,
                          "proposal": ".clickthrough/applicability.yaml" if written else None}, indent=2))
    else:
        print(table(rows))
        print("\n" + CANNOT_TELL_NOTE)
        for item in counts["code_map_left_out"]:
            print("note: the code map left out %s: %s" % (item["path"], item["reason"]))
        if comparison:
            for c in comparison["contradictions"]:
                print("\nCONTRADICTION: %s (%s) is marked not applicable (%s), but signals say it applies: %s"
                      % (c["check"], c["category"], c["reason"], "; ".join(c["evidence"][:3])))
            for note in comparison["notes"]:
                print("note: " + note)
        print("\nDry run: nothing was written." if args.dry_run else
              "\nWrote .clickthrough/applicability.yaml (a proposal; nothing was approved or edited)." if written
              else "\nThe proposal could not be written (see the message above); nothing was written.")
    if contradicted:
        return 3   # wins over a failed write: the contradiction is the more important finding
    return 0 if written or args.dry_run else 2


if __name__ == "__main__":
    sys.exit(main())
