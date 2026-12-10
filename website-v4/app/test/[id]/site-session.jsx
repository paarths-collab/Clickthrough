"use client";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { runTeam, startingAgents } from "./run-team";
import "./session.css";

// One parsed copy of the page's CSS is shared by every snapshot in the panel.
let sharedSheet = { css: null, sheet: null };
function pageSheet(css) {
  if (sharedSheet.css !== css) {
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(css);
    sharedSheet = { css, sheet };
  }
  return sharedSheet.sheet;
}
const markSheet = typeof CSSStyleSheet === "undefined" ? null : new CSSStyleSheet();
markSheet?.replaceSync(`
  :host { display: block; overflow: hidden; border-radius: 4px; }
  .snap-frame, .snap-frame * { pointer-events: none !important; animation: none !important; transition: none !important; }
  .snap-frame { position: relative; overflow: hidden; transform-origin: 0 0; min-height: 0 !important; }
  [data-qa-mark] { outline: 3px solid var(--mark) !important; outline-offset: 2px !important; }
  [data-qa-mark="issue"] { outline-color: #e5484d !important; }
`);

// Renders an inert copy of part of the tested page, cropped around the
// control or evidence it marks.
function Snapshot({ shot, styles, color, label }) {
  const host = useRef(null);
  useLayoutEffect(() => {
    const el = host.current;
    if (!el || !shot || !styles) return;
    const root = el.shadowRoot || el.attachShadow({ mode: "open" });
    root.adoptedStyleSheets = [pageSheet(styles), markSheet];
    // The panel starts hidden, so draw once the host has a width and again
    // whenever that width changes.
    let drawnWidth = 0;
    const observer = new ResizeObserver(() => {
      if (el.clientWidth && el.clientWidth !== drawnWidth) draw();
    });
    observer.observe(el);
    if (el.clientWidth) draw();
    return () => observer.disconnect();
    function draw() {
      drawnWidth = el.clientWidth;
      const viewW = Math.min(shot.width, 520);
      const viewH = Math.min(shot.height, Math.round(viewW * 0.72));
      const f = shot.focus || { left: 0, top: 0, right: viewW, bottom: viewH };
      const clamp = (v, max) => Math.max(0, Math.min(v, max));
      const left = clamp((f.left + f.right) / 2 - viewW / 2, shot.width - viewW);
      const top = clamp((f.top + f.bottom) / 2 - viewH / 2, shot.height - viewH);
      const scale = el.clientWidth / viewW;
      el.style.height = Math.round(viewH * scale) + "px";
      const frame = document.createElement("div");
      frame.className = "snap-frame " + shot.wrapper;
      frame.setAttribute("inert", "");
      Object.assign(frame.style, {
        width: viewW + "px",
        height: viewH + "px",
        background: shot.background,
        transform: "scale(" + scale + ")",
      });
      frame.style.setProperty("--mark", color);
      const inner = document.createElement("div");
      Object.assign(inner.style, {
        width: shot.width + "px",
        marginLeft: -left + "px",
        marginTop: -top + "px",
      });
      inner.innerHTML = shot.html;
      frame.append(inner);
      root.replaceChildren(frame);
    }
  }, [shot, styles, color]);
  if (!shot) return null;
  return (
    <figure className="snap">
      <div ref={host} className="snap-host" role="img" aria-label={label} />
      <figcaption>{label}</figcaption>
    </figure>
  );
}

function Evidence({ event, styles, color }) {
  const issue = event.kind === "issue";
  return (
    <>
      {issue && (
        <dl className="issue-diff">
          <dt>Expected</dt>
          <dd>{event.expected}</dd>
          <dt>Page shows</dt>
          <dd>{event.observed}</dd>
        </dl>
      )}
      {(event.before || event.after) && (
        <div className="snap-pair">
          <Snapshot shot={event.before} styles={styles} color={color} label="Before" />
          <Snapshot shot={event.after} styles={styles} color={color} label={issue ? "Page shows" : "After"} />
        </div>
      )}
    </>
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
function Session({ run, restart, sessionId }) {
  const frame = useRef(null),
    paused = useRef(false);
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
      let previous = null;
      for (let n = 1; !signal.aborted; n++) {
        if (n > 1) {
          setPhase("between");
          await sleep(2600, signal);
          while (paused.current) {
            setPhase("paused");
            await sleep(250, signal);
          }
          clearStorage(prefix);
          const el = frame.current,
            name = sessionId + "-r" + n;
          el.name = name;
          el.contentWindow.name = name;
          el.contentWindow.location.reload();
          setAgents(startingAgents(run));
        }
        setRound(n);
        setPhase("running");
        const result = await runTeam(frame.current, run, setAgents, signal, setStyles, {
          round: n,
          previous,
        });
        previous = result.doc;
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
        <iframe ref={frame} name={sessionId} title={run.site + " shared website"} src={run.testPage} />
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
          {plural(run.roles.length, "agent")} / round {round} / {plural(total, "check")} passed so far
        </p>
        {issues.length > 0 && (
          <section className="issue-summary" aria-label="Issues found">
            <h3>{issues.length === 1 ? "Issue found" : plural(issues.length, "issue") + " found"}</h3>
            {issues.map(({ event: e, rounds }, i) => (
              <article key={i}>
                <p>
                  <b style={{ color: e.agent.color }}>{e.agent.agent}</b> / {e.caption}
                </p>
                <p className="issue-rounds">
                  {rounds.length === history.length && rounds.length > 1
                    ? "Found again in every round (" + rounds.length + " of " + history.length + ")"
                    : "Found in round " + rounds.join(", ")}
                </p>
                <Evidence event={e} styles={styles} color={e.agent.color} />
              </article>
            ))}
          </section>
        )}
        <h3 className="round-title">Round {round}</h3>
        {agents.map((a) => (
          <section key={a.id} data-agent-id={a.id} data-status={a.status}>
            <h3 style={{ color: a.color }}>{a.agent}</h3>
            <ol>
              {a.events.map((e, i) => (
                <li key={i} data-kind={e.kind}>
                  <b>{e.caption}</b>
                  <small data-status={e.status}>
                    {e.kind === "issue" ? "Issue found" : e.detail || e.status}
                  </small>
                  {e.kind !== "issue" && <Evidence event={e} styles={styles} color={a.color} />}
                </li>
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
                  <b>Round {h.round}</b> {plural(h.passed, "check")} passed
                  {h.issues ? ", " + plural(h.issues, "issue") : ""}
                  {h.broken ? ", " + plural(h.broken, "failure") : ""}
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
  const [id, setId] = useState("");
  useEffect(() => setId(crypto.randomUUID()), []);
  return id ? (
    <Session key={id} run={run} sessionId={id} restart={() => setId(crypto.randomUUID())} />
  ) : (
    <main className="site-session">
      <p className="opening-site">Opening {run.site}…</p>
    </main>
  );
}
