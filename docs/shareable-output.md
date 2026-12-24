# Shareable output: raw text is left out by default

`ct.py export` writes the copy of a result that leaves your machine. It is
default-deny for raw text: only structured facts of a kind Clickthrough knows go
in, and everything else is left out. This holds for both of its forms:

- `ct.py export FILE --out COPY`, for a `.json`, `.jsonl`, `.txt`, `.log` or `.md`
  file;
- `ct.py export --from-browser-run DIR --out FILE.md`, for a quick-check result,
  with or without `--include-blurred-video` ([video](video.md)).

[The runner guide](runner.md#compare-reports-and-share-evidence) has the commands.

## What goes in

- statuses, severities and verdicts from a closed list of words;
- numbers, only under a field that holds a count, a timing, a step number, an
  exit code or an HTTP status, and only when they can be one (a count up to
  99999, a timing up to a day). `pass` holds a count only next to other counts
  (`{"executed": 3, "pass": 2, "fail": 1}`): anywhere else it is a password;
- timestamps, versions, sha256 hashes and commits;
- ids in the form Clickthrough's docs give them (`F001`, `B2`, `RQ001`,
  `F001-C1`, `F001@mobile`), run folder names, and an id of 32 hex digits only
  where a run or attempt id belongs (`run_id`, `attempts`), not under `id`;
- HTTP methods, and paths as templates: common route words stay (`/api/login`,
  `/users`), any other part is `{param}`, whatever follows a step that carries a
  token (`/reset/`, `/verify/`, `/invite/`, ...) is always `{param}`, and a query
  is `?{query}`. The host is left out;
- step names, built from the action, the path template and a plain selector: a
  tag, and ids and classes made of common interface words (`fill #password`,
  `button.primary`); any other selector is `(an element)`;
- names of files that exist inside the project;
- Clickthrough's own fixed sentences.

## What is left out

Anything else is text from the product or from a person. It becomes:

    [raw text left out; rerun with --include-raw]

That is logs, console text, page text, HTML, titles, error messages, warnings,
notes, request and response bodies, headers, cookies, commands, environment
values, values typed or observed, names of people, and URLs as they were. Nothing
has to be recognised as a secret to stay out, so a password of a shape no pattern
knows cannot leak from there.

- **A text file** is raw text as a whole. The copy gives its name, its sha256, its
  number of lines and characters, and the marker.
- **A JSON or JSON Lines file** keeps its structure. A value stays only when the
  exact name of its field says what it is (`status`, `duration_ms`, `flow_id`,
  `recorded_at`, `sha256`, `method`, `url`, `artifact`) and the value has that
  form: `"status": "open"` stays, `"role": "open"` does not. A field name stays
  only when Clickthrough's own formats or an ordinary request record use it
  (`assertions`, `flow_id`, `headers`, `Content-Type`), or when it is an id of
  the forms above or a file of the project. Any other name may be data (a user
  name or an answer used as a key) and becomes `[name N left out]`, N being its
  place.
- **A browser run** keeps the statuses, steps, accessibility counts and the
  comparison. A journey whose id has another form is `journey-N`, and the actors
  of a journey with several users are `actor-1`, `actor-2`. The timeline copied
  next to a blurred video is rewritten by the same rules; the video itself is
  copied as it is.

Fields you name with `--redact-key` and values that match a `--redact-pattern`
are left out as well, a URL also when the pattern matches only its path
template. With `--include-raw`, a step of a browser run is one line of text: use
`--redact-pattern` for what it shows. A pattern that is not a valid regular expression ends the command with
exit code 2, and nothing is written. The command prints how many values it left
out (`raw_text`).

## With `--include-raw`

`--include-raw` puts the raw text in and masks what its patterns find: the
credential shapes, email addresses and phone numbers listed in
[retention.md](retention.md#redaction-of-shared-text), and in a browser run typed
text and local paths too. The export is refused when a listed shape is still found
afterwards.

**Masking by pattern is not complete.** A password, a name or an address of a
shape no pattern knows is still in the file
([known limits](retention.md#known-limits-of-masking-by-pattern)). A person must
read the whole copy before it is shared. The command says so in what it prints
(`review_required`). Use `--include-raw` only when the reader needs the text.

## What it does not protect

Read the default copy before you share it too. It shows some names as they are:

- names of files that exist in the project, unless a part of the name looks like
  a token (`notes/jane-doe.txt` stays);
- the sha256 of the original, from which somebody can confirm a guess at a very
  short file;
- the picture in a blurred video, apart from the blurred fields.
