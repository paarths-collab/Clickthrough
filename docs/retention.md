# Retention of run evidence

Runs accumulate under `.clickthrough/runs/<run-id>/`. They hold screenshots,
video, traces and logs that can contain personal or other sensitive data, and
nothing expires them by itself. Sensitive fields are blurred in the browser
quick check's videos and in those of Playwright tests `ct.py run` starts, and
masked in the quick check's screenshots ([video](video.md)), but the
rest of each page, the traces and the logs are kept as recorded. `scripts/ct-prune.py` lists and removes old runs.

## Usage

From the project root:

```bash
# Dry run (default): list runs older than 90 days and what would be removed.
python3 .clickthrough/bin/ct-prune.py --older-than 90

# Record the receipts of those runs in the history ledger, then remove them.
python3 .clickthrough/bin/ct-history.py snapshot
python3 .clickthrough/bin/ct-prune.py --older-than 90 --delete
```

`--older-than` must be a positive integer. Two flags loosen a default; each is
explained below:

- `--include-reviewed`: also remove runs whose review records hold only
  resolved or accepted findings.
- `--no-history`: remove runs whose receipts are not in the history ledger.

The JSON report lists each run with its age in days (from the newest file
inside it), its size in bytes, whether it is referenced, its status
(`would_remove`, `removed`, `kept` or `error`) and `kept_because`, the list of
every reason the run is kept (empty when nothing keeps it). Directories that are
not runs are listed under `skipped`. The summary has `kept_by_reason` (how many
runs each reason applies to; a run with two reasons counts under both) and
`not_runs`. The summary line goes to stderr and repeats the totals per reason,
for example `kept 4 (referenced 2, reviewed 1, too_recent 1), would remove 3,
bytes freed 1048576, not runs 2`.

## What is a run

A folder under `.clickthrough/runs/` is a run only if it holds a regular file
`run.json` (not a symlink) that parses as a JSON object. The runner writes it
when it creates the run (`ct-new-run.py`), so every real run has it. Everything
else in `runs/` is **not a run** and is never scanned, measured or removed. It is
listed under `skipped` with the reason `not a run: ...`:

- files: `CURRENT`, `hook-state.json`, `dashboard.html`, the lock file
  `.registry.lock`, temporary `.current-*` files, saved summaries;
- folders without a `run.json`, such as a folder you gave to
  `ct-dashboard.py --out` or `--save`;
- symlinks (reason `symlink`).

Snapshots saved by `ct-env.py snapshot save` (under `runs/env/snapshots/`) are
not runs, so `ct-prune.py` never removes them; delete them with `ct-env.py
snapshot delete NAME`.

Screenshots, visual diff images, probe evidence and review packets
(`runs/<run>/review/`) live inside a run folder and go with it when the run is
removed. Only the run itself is judged against the rules below.

## What is kept

A run is kept when any of these applies. Every reason that applies appears in
`kept_because`.

| Reason | Meaning |
|---|---|
| `too_recent` | the newest file inside is not older than `--older-than` days |
| `referenced` | its id, or any path inside it, appears in `flows.yaml` (`last_run`) or `bugs.yaml` (`found_in`, `fixed_in`, `proof`, `evidence`). Deleting it would invalidate current receipts and break the links from flows and bugs to their evidence |
| `current_run` | it is the run named in `runs/CURRENT`; the readiness gate reads its review records |
| `open_review_finding` | a review record in `reviews/` has a finding that is still `open`, of any severity |
| `review_record_invalid` | a review record cannot be verified: unreadable, malformed, a symlink, not a regular file, or edited since `ct-review.py` sealed it (the same `ct_core.load_review` check the readiness gate uses). The tool cannot tell whether an open finding was hidden, so it keeps the run. `--include-reviewed` does not override this |
| `reviewed` | it holds review records and every finding is resolved or accepted. Kept by default because the record is the only trace of who accepted what; `--include-reviewed` lifts this reason only |
| `history_not_snapshotted` | its receipts are not yet in the history ledger (see below) |
| `receipt_unparsable` | it holds a receipt that `ct-history.py` cannot parse or validate, so the receipt was never recorded in the ledger (see below) |

### Review records

`ct-review.py` stores findings in `runs/<run>/reviews/*.json`. An open finding
blocks the readiness gate until it is resolved or accepted, and removing the
run folder would remove the finding and so silently unblock the gate. A run with
an open finding, or with any record that cannot be verified, is therefore always
kept, with or without `--include-reviewed`. Each such run carries a `review`
object in the report: record count, findings by state, and the names of records
that could not be verified. Resolve or accept the finding with `ct-review.py`
(see `docs/fresh-review.md`), or restore the record, and the run becomes
removable. A review packet that was built but never recorded holds no findings
and does not keep a run.

Deleting a record removes the audit trail of who accepted a finding and why. Use
`--include-reviewed` only when that trail is kept elsewhere.

### History ledger

`ct-history.py snapshot` copies the facts of every valid receipt into
`.clickthrough/history.jsonl` so flow history survives pruning (see
`docs/history.md`). Before removing anything, `ct-prune.py` asks `ct-history.py`
itself, using its own `live_facts` and `read_ledger`, which valid receipts of the
runs it would remove are not yet in the ledger (matched by receipt key, as
`snapshot` does).

- Dry run: such a run is listed as `kept` with `history_not_snapshotted` and
  `history_receipts_missing`, and stderr says to run the snapshot.
- `--delete`: the tool refuses, exits 1 and removes **nothing**, naming the runs
  and counts. Run `ct-history.py snapshot` and try again.
- `--no-history`: skip the check and remove anyway. The facts of those
  receipts are then gone for good.
- If the ledger cannot be read (for example it is not a regular file), the tool
  refuses; `--no-history` skips the check.

Receipts that fail validation (damaged, or artifacts changed) are never recorded
by `snapshot`, so deleting their run would lose them without a trace. Such a run
is kept, with `receipt_unparsable` and a `receipts_unparsable` list (each
receipt's path and the problems `ct-history.py` found), and stderr says why.
Inspect them, then remove the run by hand or with `--no-history`. A run with no
receipts at all needs no ledger. The check runs only for runs that nothing else
keeps; a run kept for another reason
is checked once that reason goes away. The ledger is not tamper-proof (see
`docs/history.md`); this check shows that the facts were written down, not that
they are true.

## Refusals

- **Anything when a registry cannot be trusted.** `flows.yaml` must exist and
  hold a `flows` list. If it is missing, empty, unparseable or has no `flows`
  list (for example a `flow:` typo), the tool refuses, exits non-zero and deletes
  nothing: it cannot tell which runs are referenced. `bugs.yaml` is optional, but
  if it exists it must parse and hold a `bugs` list.
- **Anything when a run cannot be scanned.** Every run is scanned (age and size)
  before the first deletion. If any scan fails, for example an unreadable
  directory inside a run, the tool refuses, names the run, and deletes nothing.
  The same applies to an unreadable `reviews/` folder or `runs/CURRENT`.
- **Unsnapshotted receipts** (above), unless `--no-history`.
- **Symlinks.** A symlink in `runs/` is skipped, and a symlink inside a run is
  removed as a link without touching its target. If `.clickthrough` or
  `.clickthrough/runs` is itself a symlink, or `runs/` resolves outside the
  project, the tool refuses.

## When deletion fails part way

With `--delete`, runs are removed one at a time after all checks succeed. If one
removal fails, the tool records the error on that run (`status` `error`), keeps
going, still prints the full JSON report showing which runs were actually
removed, and exits 1. `summary.errors` counts the failures. A run that failed
may be partly deleted.

## What deletion does not do

Deleting a run from disk does not remove anything already committed, uploaded or
shared. Copies in Git history, in exports under `.clickthrough/shared/`, in
pull requests, or in any external system stay where they are. Review those
separately.

## Redaction of shared text

Run folders keep evidence as it was recorded. Text that is written to be read
elsewhere is redacted first, with one set of patterns kept in
`scripts/ct_core.py` (`SECRET_PATTERNS`, `PERSONAL_PATTERNS` and, for review
packets, `STRICT_PATTERNS`):

| Where | Secret shapes | Email and phone |
|---|---|---|
| `ct.py export` (files and `--from-browser-run`) | left out with all other raw text ([shareable-output.md](shareable-output.md)) | left out |
| `ct.py export --include-raw` | masked by pattern, which is not complete: a person must read the copy before it is shared; the export is refused if a listed shape is still found afterwards | masked (`--keep-personal-data` keeps them) |
| `ct-summary.py`: step summary, `::error`/`::warning` annotations, JUnit | masked | masked |
| `ct-dashboard.py`: receipt, review and registry text, checker errors and warnings | masked | masked |
| `ct-review.py` packets | masked, plus the stricter pass ([fresh-review.md](fresh-review.md)) | masked |
| receipts (`ct.py run`/`record`), probe evidence, environment log tails | masked | kept: these are local records |
| `ct-trace.py` `arguments_exclude` | `secrets: true` fails on them | `personal: true` fails on them |

The patterns read text after invisible characters are taken out: format
characters (zero-width spaces and joiners, bidi controls) and control
characters other than tabs and line breaks are dropped, and other spaces (a
no-break space, for example) count as plain spaces, so `Bea<zero-width
space>rer <token>` is a bearer token. Text in which nothing is found is left
exactly as it was; text in which something is masked comes out without those
characters (a string in a JSON file in which only a secret split across strings
is masked keeps them). The caller's own `--redact-key` and `--redact-pattern`
(and a service double's `redact_keys` and `redact_patterns`) are read on the
text as it came as well, so a value that runs on past a U+2028 or a no-break
space is masked whole. `ct-summary.py` redacts the text as it came, then also joins each
line and redacts it again before it shortens it, so nothing it removes afterwards can rejoin a secret, and the
dashboard redacts a label before it shortens it.

A secret can also be split across several strings. `ct.py export --include-raw`
(`.json`, `.jsonl`) and review packets (`.json`, `.har`, `.jsonl`, `.cast`) also read the
strings of a file together, one per line, so a private key printed one line per
JSON value or a `Bearer` and its token in two values are masked. The strings
under one key (the `text` of every JSON Lines record, the items of one list)
are also read as one stream with nothing between them, because a terminal or a
logger cuts text anywhere, and as lines on their own (without the other keys'
strings between them, so `Cookie: ` in one record's `text` and its value in the
next record's `text` are read as one line even when each record also has a
`type`), so a token cut mid-token between two records is
masked, also when its first piece is long enough to match by itself or the
piece before it ends in a letter or digit (`build ok` then `ghp_...`: a token
without spaces is also looked for from the start of each piece); personal
data is not looked for this way; packets read the output events of an
asciinema recording (`.cast`) as one stream too, and read the events without
their codes (`o`, `i`), so a match never replaces a code. Only a list whose
first item is a number and whose second item is one of asciinema's codes
(`o`, `i`, `m`, `r`, `x`) is an event; any other list in a `.cast` file
(`["Authorization", "Bearer ..."]`, `[0.1, "password=...", "o"]`) is data,
and its second item is scrubbed like every other string. A long run without
spaces cut into many records is read in linear time. A stream is read as it was
and again after each string's own secrets are replaced. Whatever any of these
readings of the strings as they came finds goes. Where a match crosses
strings, the part in each is replaced, and a string a match runs into also
loses every secret of its own text, so a match that takes the word `Bearer`
from the start of one string cannot leave its token. The rules for short password
names, curl's user option, `Basic` in a header of another name and "the
password's ..." (below) read one string at a time, because two records that
follow each other often read as one command or assignment (`curl works`, then
`python3 -u run.py:12`). Across strings they hide only a value that is itself cut
(`DB_PASS=abc` in one record and the rest in the next, or text typed one
character a record) and the password in a string that starts with curl's user
option. `ct.py export --include-raw` refuses a JSON
file in which a secret shape is still found in a string, across its strings (but
for those rules), or as a private key whose lines are dict keys. A key whose `BEGIN` line has no `END` line after it takes the rest of
the file. In a JSON list, the item after a header name (`["Cookie",
"..."]`, as Node's `rawHeaders` and `[[name, value]]` lists print them) is
replaced, and so is the password after the user option in an argument list that
runs curl (`["curl", "-u", "admin:..."]`). These rules, which read a string as a name (the `name` of a `{name,
value}` pair, a header name in a list), read the document as it came, after
all the joined readings, so a joined match that takes the name itself (the
string before it ends in `Bearer` or in `password:`, and the match runs over
the line end) cannot leave the value. Each string's own shapes are also read
on that string alone as it came, and what they find is masked together with
what the joined readings find, so a joined match that starts in the string
before cannot leave the rest of the string's own secret. Such a name can
itself come out as `<redacted>`.

Known limits of reading a document's structure (the first version did not hide
these either): a header value in a list is found only when it is the item
right after an `Authorization`, `Proxy-Authorization`, `Cookie` or
`Set-Cookie` item of the same list, or `Basic` and a value after a name that holds
`auth` (`["X-Api-Key", "..."]`, `[["Cookie"],
["..."]]` or a name and value in two different lists pass, unless the value
has a secret shape of its own); a pair is read only as `name` and `value`
(`{"key": "Cookie", "value": "..."}` or `{"name": "Cookie", "values":
[...]}` pass the same way); and `ct.py export --include-raw` does not refuse a file in which
such a value is left, because its check looks for secret shapes, not names.

The secret shapes:

- `Authorization` and `Proxy-Authorization` header lines, whatever the value
  (so `Authorization: only admins` is masked too), and `Cookie` and
  `Set-Cookie` header lines that carry a `name=value` pair or a
  credential-like value, also inside a quoted argument (`curl -H "Cookie: ..."`,
  where the value ends at the closing quote) and with a quoted value
  (`sid="..."`); curl's own cookie option (`-b 'sid=...'`,
  `--cookie "sid=..."`);
- `Bearer` and the token after it, whatever it looks like, on the same line or
  after a line break, also URL-encoded (`Bearer%20...`), so "the bearer of bad
  news" loses a word; `Basic` credentials (whole
  base64 groups, so "basic flow_2024" stays) and `Digest` credentials (with a
  `username`, `response`, `nonce`, `cnonce`, `realm` or `opaque` parameter, so
  "digest sha256=..." stays) wherever they appear; and `Basic` after a name that
  holds `auth` (`X-Auth: Basic ...`, but not `author`, `authority` or
  `authenticated`) when the value looks generated (a digit, a sign or a capital
  inside it) or has eight or more characters and ends the line. A challenge or
  prose stays (`Basic realm=...`, `basic authentication`, `Basic usage of the
  API`);
- a header whose name is quoted, as a dict (`"Authorization": "..."`,
  `'Cookie': '...'`) or as a tuple (`('cookie', '...')`, as httpx and requests
  print headers), and HAR-style pairs (`{"name": "Cookie", "value": "..."}`,
  with the value first too, as text, as escaped JSON text, quoted as a Python
  repr prints them (each string single- or double-quoted on its own), or as
  JSON);
- passwords in URLs, the user name kept (`postgres://user:<redacted>@host`,
  `redis://:<redacted>@cache`), also when the password holds a `/` or an `@`
  (up to the last `@`), with JSON-escaped slashes (`https:\/\/...`) and in a
  percent-encoded URL (`https%3A%2F%2Fuser%3A<redacted>%40host`); a port and
  a path (`http://localhost:3000/@fs/...`, `http://localhost:3000?email=...`)
  are not a password unless the `@` is followed by a host name with a dot;
- URL and form parameters that carry a secret, after `?`, `&`, `#`, `;`, their
  URL-encoded forms (`%3F`, `%26`, ... as in a redirect inside a redirect) or
  at the start of a form body (`code=...&grant_type=...`), with `=` or `%3D`:
  `authorization`, `access_token`, `refresh_token`, `id_token`, `session_token`, `token`,
  `client_secret`, `secret`, `password`, `api_key`, `signature`,
  `oauth_token`, `oauth_verifier`, `oauth_signature` and the AWS and Google
  signature fields (`X-Amz-Signature`, `X-Amz-Credential`,
  `X-Amz-Security-Token`, `X-Goog-Signature`, `X-Goog-Credential`), whatever
  the value; `code`, `state`, `sig`, `key` and `auth` only when the value looks
  like a credential (6 or more characters with a digit or mixed case, or 10 or
  more), so `?state=empty` and `?key=value` stay;
- JSON Web Tokens (three base64url segments starting `eyJ`, an empty payload
  `e30` included);
- key shapes, also when glued to a word by an underscore (`key_sk_live_...`):
  `sk-` and 16 or more word characters or dashes, whatever they look like (so
  the CSS class `sk-spinner-double-bounce` is masked too), Stripe `sk_live_`/`sk_test_`/`rk_live_`/
  `rk_test_` and `whsec_`, Slack `xoxb-`/`xoxp-`/`xoxa-`/`xoxe-` (and `xoxo-`,
  `xoxr-`, `xoxs-`, `xoxe.xoxp-`), GitHub `ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`
  and `github_pat_`, AWS `AKIA`/`ASIA` access key ids (`sk-`, the GitHub
  prefixes and `AKIA` in any case; `ASIA` in capitals only);
- private key blocks, the body included (also one cut off inside its `BEGIN`
  line), and the tail of one whose `BEGIN` line was cut off (base64 lines up
  to `-----END ... PRIVATE KEY-----`), the `BEGIN` and `END` lines in any case
  (`-----begin rsa private key-----`);
- `NAME: value` and `NAME=value` where the name is `password`, `passwd`,
  `secret`, `token` or an API key, or holds one of those words, an access key,
  a private key or `credential` as a part of it (`AWS_SECRET_ACCESS_KEY=...`,
  `access_token = ...`, `GITHUB_TOKEN=...`), spaces allowed around the sign.
  For such a compound name a number alone (`max_tokens=500`) is not a secret,
  and neither is a name that describes one (ending in `type`, `count`, `hint`,
  `url`, `uri`, `endpoint`, `expires`, `expires_in`, `name`, `length` or
  `limit`, as `token_type=bearer`). A quoted value goes whole, also when an
  earlier shape already replaced its first word (`password: "Bearer abc
  rest"` becomes `password: "<redacted>"`), and so does what is glued to its
  closing quote. An unquoted value runs to whitespace, a double quote, `<` or
  `>` (after `=`, and after `:` for a name that only holds the word as a part
  (`AWS_SECRET_ACCESS_KEY: ...`), also `&`): a `#`, `%`, `'`, `,`, `;` or `}` inside it does not
  end it (`password=Summer#2024...`, `password: hunter2}...`). The same holds
  for a URL or form parameter with such a name (`?access_token=...`,
  `-d "user=a&password=..."`), and for escaped JSON inside a string
  (`\"password\": \"...\"`);
- the same for a short password name: `pass`, `pwd`, `pw`, `passphrase` or
  `passcode` whole or as the last part of a name, as `DB_PASS=...`,
  `MYSQL_PWD=...`, `dbPass=...`, `"db_pass": "..."` and `db_pass: ...`. The value
  runs to the next space, or to its closing quote. A value stays only when the
  whole of it is a result (`pass=12`, `tests_pass: 12/15`, `"pass": "3 of 4"`,
  `first_pass: ok`), a placeholder (`<your password>`) or, for `PWD` and `OLDPWD`
  only, a folder (`PWD=/home/ci`). `PASS: test_login` stays, and so does a bare
  `pass: ...`;
- the password in curl's user option, the user kept (`curl -u
  admin:<redacted>`), also in a group (`-sSu`), as `-U`, `--user` or
  `--proxy-user`, quoted, after quoted arguments and long bodies, on a continued
  line, and in a printed argument list. The same option of another command
  (`docker run -u node:node`) stays;
- a value after "the password's", "the token's" and the like in a sentence when it
  looks generated: it has a digit, a sign or a capital inside it. A plain word
  there cannot be told from prose and stays ("the password's length", but also
  "the password's opensesame"), and so does a camel-case word made of letters only
  ("the token's expiresAt", but also "the password's openSesame").

Every shape is matched on the text as it was, not only after the shapes
before it replaced their part, so an earlier replacement cannot stop a later
shape short; where two shapes overlap, the larger part goes. The first
version's rules (its `redact()` and, for review packets, its stricter pass)
also run, on the text as it came (before invisible characters are taken out,
as the first version read it), so nothing it hid comes through: a token after
a control or zero-width character (`<BEL>ghp_...`) or a packet's header value
that runs over a line separator (U+2028). Only the exact replacements written
here (`<redacted>`, `<redacted private key>`, `<redacted email>`, `<redacted
phone>`) count as an earlier replacement that is left as it is; a value that
only starts like one (`password: <redactedabc>`) is a value.

Keys named like a secret (`password`, `token`, `cookie`, `authorization`, API
keys) are replaced whatever their value, and so is the value of a `{name,
value}` pair whose name is one. A key or pair with a short password name
(`DB_PASS`) loses its text (a result, a placeholder or a folder as above stays) and
a number of six or more digits, and one that holds `auth` its `Basic`
credentials. A list under such a key goes whole when one of its items is a secret,
but not under a bare `pass`, which lists what passed.
Dict keys are redacted like any other text
(`{"https://app/cb?code=...": 1}`). `ct-trace.py` `secrets: true` fails on
a secret shape in an argument value or key, or text under a
secret-named key or pair (a number, empty text or digits alone, such as
`max_tokens: 500`, are not counted). It reads each string on its own: a `DB_PASS`
key and a curl argument list are not counted.

Email addresses (also `user%40example.com`) become `<redacted email>`. Phone
numbers become `<redacted phone>` when their shape says so (a leading `+`
with groups after it, as in `+44 20 7946 0958`, or 11 to 15 digits, as in
`tel:+15551234567`; an area code in brackets; 3-3-4 digits split by dashes or
dots, as in `555-123-4567`) or a word before them does (`call`, `phone`, `tel`,
`mobile`, `cell`, `sms`, `fax`, `whatsapp`: `call 5551234567`). Groups of
numbers split only by spaces, with no such word, are not masked, nor are other
dash or dot groups: `ports 8080 3000 5000`, `timings 120 250 3000 ms`,
`diff +1234 -5678`, `order id 1234-5678-9012`, `lines 120-130-140`,
`build 2026.1211.0001` and `+1700000000` are test output, not phone numbers.
Image names (`logo@2X.PNG`, `icon@3x.avif`) are not email addresses.

Personal data is masked by default in what leaves the machine because an
export, a pull-request summary or a packet is read by people who did not run
the check; receipts keep it because they are the local record and their text
is what the gate compares.

The patterns are tuned not to touch ordinary text: words such as "Basic
authentication" or "the digest", git commit hashes, UUIDs, IP addresses,
versions such as `react@18.2.0`, image names such as `logo@2x.png`, local URLs
with a port and an `@` in the path (`http://localhost:5173/@fs/...`) and lists
of numbers stay as they are.

### Known limits of masking by pattern

The other side of that choice: the patterns are shapes, not a guarantee. That is
why `ct.py export` leaves raw text out unless you pass `--include-raw`
([shareable-output.md](shareable-output.md)), and why a person must read the whole
of a copy made with it before it is shared. These pass through, among others:

- a secret of a shape not listed above, a password in plain prose, and a name in a
  screenshot;
- a short password (`DB_PASS`) that is only a number of up to five digits, or one
  of the words of a result (`ok`, `done`, `none`), and one after a bare `pass: ...`
  or as a list under `"pass"`;
- the words after the first of a password with spaces and no quotes (`db_pass: two
  words`), and what follows the space in a shell value joined from quoted parts
  (`'it'\''s two'`);
- a password after a name that does not end in the word (`DB_PASS_PROD=...`), or
  after an option and a space (`--db-pass ...`, `mysql -p...`), in XML
  (`<add key="DB_PASS" value="..."/>`) or in a table;
- `Basic` and a short plain word in a header such as `X-Auth`, and a plain or
  camel-case word after "the password's";
- curl's user option after more than 200 arguments, after an argument with a quote
  inside it that opens no argument (`it's`), when user and password are quoted
  apart (`-u 'admin':'...'`), or in a config file (`user = "admin:..."`);
- a quoted password that starts with a few signs which look like the end of a string
  (`DB_PASS=":{..."`), and a value of letters and signs after "the password's" when no
  sign comes right before a letter;
- a password name, a curl command, `X-Auth: Basic` or "the password's" in one string
  and its value in the next, or such a value cut into two strings (two records of a
  log, or a terminal recording with a string for each key);
- the end of a password with a quote inside it, when its record follows one that ends
  in a token (`Basic ...`, `ghp_...`): the token is read on into the next record.

They also hide some text that is no secret, such as a list or a sentence under a
name that ends in `pass` (`"flows_pass": [...]`, `proxy_pass: http://...`).
