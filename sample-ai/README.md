# Deskmate

Desk booking with an AI assistant, for small companies. See `PRD.md` for what
it does.

Needs Node 22.13 or newer. No packages to install.

## Run it

```bash
npm run seed
```

```bash
npm start
```

`npm start` runs two processes: the web app on http://localhost:4350 and the
background worker, which sends queued email, releases bookings nobody checked
in for, and sends visitor reminders. `npm run web` and `npm run worker` start
them one at a time. `PORT` changes the port.

`npm run reset` puts the data back to the seeded state. It is safe to run
while the app is up.

## Accounts

Every seeded account has the password `deskmate123`. There are two companies.

| Company | Role | Email |
|---|---|---|
| Acme Co | Admin | mira@acme.test |
| Acme Co | Facilities | sam@acme.test |
| Acme Co | IT | ivan@acme.test |
| Acme Co | Employee | dana@acme.test |
| Acme Co | Employee | priya@acme.test |
| Birch Studio | Admin | una@birch.test |
| Birch Studio | Employee | eli@birch.test |

## The assistant

The assistant is a small rule-based program (`assistant.js`), not a language
model, so it runs offline and gives the same answer every time. It is the one
place to plug a real model in. It understands sentences like:

- "Which desks are free tomorrow?" / "Find me a desk in the South zone on friday"
- "Book me a desk tomorrow" / "Book desk A-02 on 2026-03-02"
- "Cancel my booking" / "What do I have booked?"
- "Invite Kai Lindqvist kai@visitor.test tomorrow"
- "My monitor is broken" / "The heating is too hot"
- "Remember I prefer the South zone"
- "What is the wifi password?"
- "How do I park?" (answered from the tips on the Help page)

Every conversation keeps a trace: the messages, the tool calls and their
results, memory reads and writes, and hand-offs to Facilities or IT. Set
`DESKMATE_TRACE=<file>` to also append every event to a JSON-lines file.

## Email in development

Nothing is really emailed. Mail the worker has sent is listed at
http://localhost:4350/dev/mail, newest first.

## Tests

```bash
npm test
```

## Files

| File | What |
|---|---|
| `server.js` | Web app and JSON API |
| `worker.js` | Background worker |
| `assistant.js` | The assistant: sentence to plan to reply |
| `tools.js` | The tools the assistant calls, and the trace |
| `desks.js` | Desks and bookings |
| `dev.js` | Starts web and worker together |
| `db.js`, `lib.js` | Database and helpers |
| `seed.js` | Seed and reset |
| `public/` | Pages |
