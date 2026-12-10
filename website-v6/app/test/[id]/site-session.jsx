"use client";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { runTeam, startingAgents } from "./run-team";
import { bugs, findBug } from "../../../bugs.js";
import "./session.css";

// One parsed copy of the page's CSS is shared by every picture in the panel.
let sharedSheet = { css: null, sheet: null };
function pageSheet(css) {
  if (sharedSheet.css !== css) {
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(css);
    sharedSheet = { css, sheet };
  }
  return sharedSheet.sheet;
}
const frameSheet = typeof CSSStyleSheet === "undefined" ? null : new CSSStyleSheet();
frameSheet?.replaceSync(`
  :host { display: block; position: relative; overflow: hidden; }
  .shot-window { position: absolute; left: 0; top: 0; overflow: hidden; transform-origin: 0 0; }
  .shot-page { position: absolute; left: 0; top: 0; }
  .shot-page, .shot-page * { pointer-events: none !important; animation: none !important; transition: none !important; caret-color: transparent !important; }
  [data-qa-mark] { outline: 3px solid var(--mark) !important; outline-offset: 4px !important; border-radius: 3px; box-shadow: 0 0 0 9px color-mix(in srgb, var(--mark) 22%, transparent) !important; }
  [data-qa-mark="issue"] { --mark: #e5484d; }
`);

// Draws a copy of the whole page at the moment of the picture, then frames a
// 16:10 window around the marked element with room on every side. The page
// is laid out first and the mark measured in place, so the crop matches what
// was really on screen.
function Snapshot({ shot, styles, color, label }) {
  const host = useRef(null);
  useLayoutEffect(() => {
    const el = host.current;
    if (!el || !shot || !styles) return;
    let drawnWidth = 0,
      seen = false;
    const draw = () => {
      if (!seen || !el.clientWidth || el.clientWidth === drawnWidth) return;
      drawnWidth = el.clientWidth;
      const root = el.shadowRoot || el.attachShadow({ mode: "open" });
      root.adoptedStyleSheets = [pageSheet(styles), frameSheet];
      const view = document.createElement("div"),
        page = document.createElement("div");
      view.className = "shot-window";
      page.className = "shot-page";
      view.setAttribute("inert", "");
      view.style.setProperty("--mark", color);
      view.style.background = shot.background;
      page.style.width = shot.width + "px";
      page.innerHTML = shot.html;
      view.append(page);
      root.replaceChildren(view);
      const base = page.getBoundingClientRect();
      const marks = [...page.querySelectorAll("[data-qa-mark]")].map((m) => m.getBoundingClientRect());
      const pageHeight = page.scrollHeight;
      const f = marks.length
        ? {
            left: Math.min(...marks.map((r) => r.left)) - base.left,
            top: Math.min(...marks.map((r) => r.top)) - base.top,
            right: Math.max(...marks.map((r) => r.right)) - base.left,
            bottom: Math.max(...marks.map((r) => r.bottom)) - base.top,
          }
        : { left: 0, top: 0, right: shot.width, bottom: 400 };
      const pad = 44,
        ratio = 1.6;
      let w = Math.max(f.right - f.left + pad * 2, (f.bottom - f.top + pad * 2) * ratio, 460);
      w = Math.min(w, shot.width);
      const h = w / ratio;
      const clamp = (v, max) => Math.max(0, Math.min(v, Math.max(0, max)));
      const left = clamp((f.left + f.right) / 2 - w / 2, shot.width - w);
      const top = clamp((f.top + f.bottom) / 2 - h / 2, pageHeight - h);
      const scale = el.clientWidth / w;
      Object.assign(view.style, { width: w + "px", height: h + "px", transform: "scale(" + scale + ")" });
      page.style.transform = "translate(" + -left + "px," + -top + "px)";
    };
    // Pictures are drawn only once they scroll into the panel.
    const visible = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        seen = true;
        draw();
      }
    });
    const resized = new ResizeObserver(draw);
    visible.observe(el);
    resized.observe(el);
    return () => {
      visible.disconnect();
      resized.disconnect();
    };
  }, [shot, styles, color]);
  if (!shot) return null;
  return (
    <figure className="shot">
      <figcaption>{label}</figcaption>
      <div ref={host} className="shot-frame" role="img" aria-label={label} />
    </figure>
  );
}

function Diff({ event }) {
  return (
    <dl className="issue-diff">
      <dt>Expected</dt>
      <dd>{event.expected}</dd>
      <dt>Page shows</dt>
      <dd>{event.observed}</dd>
    </dl>
  );
}
function Pictures({ event, styles, color }) {
  if (!event.before && !event.after) return null;
  const issue = event.kind === "issue";
  return (
    <div className="shot-pair">
      <Snapshot shot={event.before} styles={styles} color={color} label="Before" />
      <Snapshot shot={event.after} styles={styles} color={color} label={issue ? "Page shows" : "After"} />
    </div>
  );
}
function IssueCard({ event, styles, note }) {
  return (
    <article className="issue-card">
      <p className="issue-who">
        <b style={{ color: event.agent.color }}>{event.agent.agent}</b>
        <span>{event.caption}</span>
      </p>
      {note && <p className="issue-note">{note}</p>}
      <Diff event={event} />
      <Pictures event={event} styles={styles} color={event.agent.color} />
    </article>
  );
}
// One line per check. Passed checks open to show their pictures on click.
function CheckRow({ event, styles, color }) {
  const [open, setOpen] = useState(false);
  const issue = event.kind === "issue",
    running = event.status === "running";
  const mark = issue ? "!" : event.status === "passed" ? "✓" : running ? "" : "×";
  const result = issue ? "Issue found, see above" : running ? "Checking…" : event.detail || event.status;
  const canOpen = !issue && !running && (event.before || event.after);
  return (
    <li data-kind={event.kind} data-status={event.status} data-open={open}>
      <button className="check-line" disabled={!canOpen} aria-expanded={canOpen ? open : undefined} onClick={() => setOpen(!open)}>
        <i aria-hidden="true">{mark}</i>
        <b>{event.caption}</b>
        <small data-status={event.status}>{result}</small>
      </button>
      {open && canOpen && <Pictures event={event} styles={styles} color={color} />}
    </li>
  );
}

const sleep = (ms, signal) =>
  new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(new DOMException("Run ended", "AbortError"));
      },
      { once: true },
    );
  });
function clearStorage(prefix) {
  for (const key of Object.keys(sessionStorage)) if (key.startsWith(prefix)) sessionStorage.removeItem(key);
}
const plural = (n, word) => n + " " + word + (n === 1 ? "" : "s");

// The agents test the page in rounds. Each round opens a fresh copy of the
// page with empty storage, so every check starts from the same state. Rounds
// repeat until the visitor pauses the loop or leaves.
const pageFor = (run, bug) => run.testPage + (bug ? "?bug=" + encodeURIComponent(bug) : "");
const seconds = (ms) => (ms / 1000).toFixed(1) + " s";

function Session({ run, restart, sessionId, initialBug }) {
  const frame = useRef(null),
    paused = useRef(false),
    nextBug = useRef(initialBug),
    roundControl = useRef(null),
    live_ = useRef(initialBug);
  // `deploy` follows one shipped bug: the round it went live in, when that
  // round's page was ready, and when (and by which check) it was caught.
  const [deploy, setDeploy] = useState(null),
    [live, setLive] = useState(initialBug),
    [menu, setMenu] = useState(false),
    [now, setNow] = useState(0);
  const [agents, setAgents] = useState(() => startingAgents(run)),
    [round, setRound] = useState(1),
    [phase, setPhase] = useState("running"),
    [history, setHistory] = useState([]),
    [issueLog, setIssueLog] = useState({}),
    [isPaused, setPaused] = useState(false),
    [checks, setChecks] = useState(false),
    [styles, setStyles] = useState(""),
    [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController(),
      signal = controller.signal,
      prefix = "clickthrough/" + run.id + "/" + sessionId;
    (async () => {
      let previous = null,
        shipping = false;
      for (let n = 1; !signal.aborted; n++) {
        if (n > 1) {
          if (!shipping) {
            setPhase("between");
            await sleep(2600, signal);
            while (paused.current && nextBug.current === live_.current) {
              setPhase("paused");
              await sleep(250, signal);
            }
          }
          shipping = false;
          clearStorage(prefix);
          const el = frame.current,
            name = sessionId + "-r" + n;
          el.name = name;
          el.contentWindow.name = name;
          el.contentWindow.location.replace(pageFor(run, nextBug.current));
          setAgents(startingAgents(run));
        }
        // Each round has its own controller, so shipping a bug can cut the
        // current round short and start a fresh one with the bug in place.
        const roundSignal = new AbortController();
        roundControl.current = roundSignal;
        signal.addEventListener("abort", () => roundSignal.abort(), { once: true });
        const bugNow = nextBug.current;
        live_.current = bugNow;
        setLive(bugNow);
        setRound(n);
        setPhase("running");
        const result = await runTeam(frame.current, run, setAgents, roundSignal.signal, setStyles, {
          round: n,
          previous,
          onReady: (at) =>
            setDeploy((d) =>
              !bugNow ? null : d?.bug === bugNow ? d : { bug: bugNow, round: n, readyAt: at, caughtAt: null, by: null },
            ),
        });
        previous = result.doc;
        if (roundSignal.signal.aborted && !signal.aborted) {
          shipping = true;
          continue;
        }
        const events = result.agents.flatMap((a) =>
          a.events.map((e) => ({ ...e, agent: { id: a.id, agent: a.agent, color: a.color } })),
        );
        const issues = events.filter((e) => e.kind === "issue");
        setHistory((h) => [
          ...h,
          {
            round: n,
            passed: events.filter((e) => e.status === "passed").length,
            issues: issues.length,
            broken: events.filter((e) => e.status === "failed" && e.kind !== "issue").length,
          },
        ]);
        setIssueLog((log) => {
          const next = { ...log };
          for (const e of issues) {
            const key = e.agent.agent + "|" + e.caption;
            next[key] = { event: e, rounds: [...(log[key]?.rounds || []), n] };
          }
          return next;
        });
      }
    })().catch((e) => {
      if (!signal.aborted) setError(e.message);
    });
    return () => {
      controller.abort();
      clearStorage(prefix);
    };
  }, [run, sessionId]);
  // Catch the shipped bug as soon as its check reports an issue, and keep a
  // running clock until then.
  const bug = deploy ? findBug(run.id, deploy.bug) : null;
  useEffect(() => {
    if (!deploy || deploy.caughtAt || round !== deploy.round || !bug) return;
    for (const a of agents)
      for (const e of a.events)
        if (e.kind === "issue" && a.agent === bug.agent + " agent" && e.caption === bug.check) {
          setDeploy({ ...deploy, caughtAt: e.at, by: { ...e, agent: a } });
          return;
        }
    if (agents.every((a) => ["passed", "failed"].includes(a.status)) && agents.some((a) => a.events.length))
      setDeploy({ ...deploy, missed: true });
  }, [agents, deploy, round, bug]);
  useEffect(() => {
    if (!deploy || deploy.caughtAt || deploy.missed) return;
    const timer = setInterval(() => setNow(performance.now()), 100);
    return () => clearInterval(timer);
  }, [deploy]);
  function ship(id) {
    setMenu(false);
    nextBug.current = id;
    if (!id) setDeploy(null);
    roundControl.current?.abort();
  }
  function togglePause() {
    paused.current = !paused.current;
    setPaused(paused.current);
  }
  const roundDone = agents.every((a) => ["passed", "failed"].includes(a.status));
  const events = agents.flatMap((a) => a.events.map((e) => ({ ...e, agent: a })));
  const current = events.filter((e) => e.status === "passed").length;
  const earlier = history.reduce((n, h) => n + h.passed, 0);
  const total = earlier + (history.at(-1)?.round === round ? 0 : current);
  const issues = Object.values(issueLog);
  const broken = history.some((h) => h.broken) || events.some((e) => e.status === "failed" && e.kind !== "issue");
  const status = error
    ? "Failed"
    : phase === "paused"
      ? "Paused after round " + (round)
      : phase === "between"
        ? "Round " + round + " done"
        : roundDone
          ? "Round " + round + " done"
          : agents.some((a) => a.status === "running")
            ? "Round " + round + " live"
            : "Opening round " + round;
  return (
    <main
      className="site-session"
      data-state={broken ? "Failed" : issues.length ? "Issue" : "Passed"}
      data-completed={history.length}
    >
      <section className="session-stage" aria-label={run.site + " live website"}>
        <iframe ref={frame} name={sessionId} title={run.site + " shared website"} src={pageFor(run, initialBug)} />
      </section>
      <nav className="session-toolbar" aria-label="Run controls">
        <a className="session-back" href="/">
          Wall
        </a>
        <a className="session-address" href={run.testPage} target="_blank" rel="noreferrer">
          {run.site}
        </a>
        <span className="session-state" data-status={broken ? "Failed" : "ok"} role="status">
          {status}
        </span>
        {issues.length > 0 && (
          <button className="session-state session-issue" data-status="Issue" onClick={() => setChecks(true)}>
            {plural(issues.length, "issue") + " found"}
          </button>
        )}
        {deploy && bug && (
          <span
            className="session-bug"
            data-state={deploy.caughtAt ? "caught" : deploy.missed ? "missed" : "live"}
            role="status"
          >
            {deploy.caughtAt
              ? "Bug caught in " + seconds(deploy.caughtAt - deploy.readyAt)
              : deploy.missed
                ? "Bug not caught"
                : "Bug live " + seconds(Math.max(0, now - deploy.readyAt))}
          </span>
        )}
        <div className="ship-menu">
          <button aria-expanded={menu} aria-haspopup="menu" onClick={() => setMenu(!menu)}>
            {live ? "Bug shipped" : "Ship a bug"}
          </button>
          {menu && (
            <div className="ship-list" role="menu" aria-label={"Bugs to ship into " + run.site}>
              <p>Ship a bug into {run.site}. A fresh round starts with it in place.</p>
              {bugs[run.id].map((b) => (
                <button key={b.id} role="menuitemradio" aria-checked={live === b.id} onClick={() => ship(b.id)}>
                  <b>{b.label}</b>
                  <span>{b.detail}</span>
                </button>
              ))}
              {live && (
                <button role="menuitem" className="ship-rollback" onClick={() => ship(null)}>
                  <b>Roll back to a clean build</b>
                </button>
              )}
            </div>
          )}
        </div>
        <button aria-expanded={checks} aria-controls="session-checks" onClick={() => setChecks(!checks)}>
          Checks {total}
        </button>
        <button onClick={togglePause} aria-pressed={isPaused}>
          {isPaused ? "Resume loop" : "Pause loop"}
        </button>
        <button onClick={restart}>Restart</button>
      </nav>
      <aside id="session-checks" className="session-checks" hidden={!checks} aria-label="Test evidence">
        <header>
          <h2>Checks</h2>
          <button onClick={() => setChecks(false)}>Close</button>
        </header>
        {error && <p role="alert">{error}</p>}
        <p className="round-tally">
          {plural(run.roles.length, "agent")}, round {round}, {plural(total, "check")} passed so far
        </p>
        {deploy && bug && (
          <section className="shipped-bug" aria-label="Shipped bug">
            <p className="card-kicker">Shipped bug</p>
            <h3>{bug.label}</h3>
            <p className="shipped-result" data-state={deploy.caughtAt ? "caught" : deploy.missed ? "missed" : "live"}>
              {deploy.caughtAt
                ? "Caught in " + seconds(deploy.caughtAt - deploy.readyAt) + " by the " + bug.agent + " agent"
                : deploy.missed
                  ? "Round " + deploy.round + " finished without catching it"
                  : "Live since round " + deploy.round + ". The " + bug.agent + " agent is on it."}
            </p>
            <p className="card-note">{bug.detail}</p>
            {deploy.by && (
              <>
                <Diff event={deploy.by} />
                <Pictures event={deploy.by} styles={styles} color={deploy.by.agent.color} />
              </>
            )}
          </section>
        )}
        {(() => {
          // The shipped bug already has its own card, so it is not repeated here.
          const shown = issues.filter(
            ({ event: e }) => !(bug && e.agent.agent === bug.agent + " agent" && e.caption === bug.check),
          );
          if (!shown.length) return null;
          return (
            <section className="issue-summary" aria-label="Issues found">
              <p className="card-kicker">{shown.length === 1 ? "Issue found" : plural(shown.length, "issue") + " found"}</p>
              {shown.map(({ event: e, rounds }, i) => (
                <IssueCard
                  key={i}
                  event={e}
                  styles={styles}
                  note={
                    rounds.length === history.length && rounds.length > 1
                      ? "Found in every round (" + rounds.length + " of " + history.length + ")"
                      : "Found in round " + rounds.join(", ")
                  }
                />
              ))}
            </section>
          );
        })()}
        <h3 className="round-title">Round {round}</h3>
        {agents.map((a) => (
          <section key={a.id} className="agent-checks" data-agent-id={a.id} data-status={a.status}>
            <h4 style={{ color: a.color }}>{a.agent}</h4>
            <ol>
              {a.events.map((e, i) => (
                <CheckRow key={i} event={e} styles={styles} color={a.color} />
              ))}
            </ol>
          </section>
        ))}
        {history.length > 0 && (
          <section className="round-history" aria-label="Earlier rounds">
            <h3>Rounds</h3>
            <ol>
              {[...history].reverse().map((h) => (
                <li key={h.round}>
                  <b>Round {h.round}</b>
                  <span>
                    {plural(h.passed, "check")} passed
                    {h.issues ? ", " + plural(h.issues, "issue") : ""}
                    {h.broken ? ", " + plural(h.broken, "failure") : ""}
                  </span>
                </li>
              ))}
            </ol>
          </section>
        )}
      </aside>
    </main>
  );
}
export default function SiteSession({ run }) {
  const [id, setId] = useState(""),
    [initialBug, setInitialBug] = useState(null);
  useEffect(() => {
    const asked = new URLSearchParams(window.location.search).get("bug");
    setInitialBug(findBug(run.id, asked) ? asked : null);
    setId(crypto.randomUUID());
  }, [run.id]);
  return id ? (
    <Session
      key={id}
      run={run}
      sessionId={id}
      initialBug={initialBug}
      restart={() => setId(crypto.randomUUID())}
    />
  ) : (
    <main className="site-session">
      <p className="opening-site">Opening {run.site}…</p>
    </main>
  );
}
