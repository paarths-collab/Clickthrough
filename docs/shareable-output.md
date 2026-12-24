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
- counts, timings, step numbers and exit codes, under fields that hold them;
- timestamps, versions, sha256 hashes and commits;
- ids in the form Clickthrough's docs give them (`F001`, `B2`, `F001-C1`,
  `F001@mobile`) and run ids;
- HTTP methods, and paths as templates: common route words stay (`/api/login`,
  `/users`), any other part is `{param}`, whatever follows a step that carries a
  token (`/reset/`, `/verify/`, `/invite/`, ...) is always `{param}`, and a query
  is `?{query}`. The host is left out;
- step names, built from the action, the path template and a plain selector
  (`fill #password`); any other selector is `(an element)`;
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
  form: `"status": "open"` stays, `"role": "open"` does not. A field name that
  could be a token or an address becomes `[name N left out]`, N being its place.
- **A browser run** keeps the statuses, steps, accessibility counts and the
  comparison. A journey whose id has another form is `journey-N`, and the actors
  of a journey with several users are `actor-1`, `actor-2`. The timeline copied
  next to a blurred video is rewritten by the same rules; the video itself is
  copied as it is.

Fields you name with `--redact-key` and values that match a `--redact-pattern` are
left out as well. The command prints how many values it left out (`raw_text`).

## With `--include-raw`

`--include-raw` puts the raw text in and redacts it: the credential shapes, email
addresses and phone numbers listed in
[retention.md](retention.md#redaction-of-shared-text) are masked, and in a browser
run typed text and local paths too. The export is refused when a listed shape is
still found afterwards. Those are patterns, and a pattern misses what it does not
know. Use it only when the reader needs the text, and read the whole copy before
you share it.

## What it does not protect

Read the default copy before you share it too. It shows some names as they are:

- field names of a JSON file, names of files in the project, and the ids and
  classes of elements in steps (`#jane-doe` stays);
- the sha256 of the original, from which somebody can confirm a guess at a very
  short file;
- the picture in a blurred video, apart from the blurred fields.
