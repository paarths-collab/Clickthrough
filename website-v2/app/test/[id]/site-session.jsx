"use client";
import { useEffect, useRef, useState } from "react";
import { runTeam, startingAgents } from "./run-team";
import "./session.css";

function Session({ run, restart, sessionId }) {
  const frame = useRef(null);
  const [agents, setAgents] = useState(() => startingAgents(run)),
    [checks, setChecks] = useState(false),
    [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    runTeam(frame.current, run, setAgents, controller.signal).catch((e) => {
      if (!controller.signal.aborted) setError(e.message);
    });
    return () => {
      controller.abort();
      const prefix = "clickthrough/" + run.id + "/" + sessionId + "/";
      for (const key of Object.keys(sessionStorage))
        if (key.startsWith(prefix)) sessionStorage.removeItem(key);
    };
  }, [run, sessionId]);
  const done = agents.every((a) => ["passed", "failed"].includes(a.status));
  const status =
    error || (done && agents.some((a) => a.status === "failed"))
      ? "Failed"
      : done
        ? "Passed"
        : agents.some((a) => a.status === "running")
          ? "Live"
          : "Opening";
  const count = agents.reduce((n, a) => n + a.events.filter((e) => e.status === "passed").length, 0);
  return (
    <main className="site-session" data-state={status}>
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
        <span className="session-state" data-status={status} role="status">
          {status}
        </span>
        <button aria-expanded={checks} aria-controls="session-checks" onClick={() => setChecks(!checks)}>
          Checks {count}
        </button>
        {(done || error) && <button onClick={restart}>Run again</button>}
      </nav>
      <aside id="session-checks" className="session-checks" hidden={!checks} aria-label="Test evidence">
        <header>
          <h2>Checks</h2>
          <button onClick={() => setChecks(false)}>Close</button>
        </header>
        {error && <p role="alert">{error}</p>}
        {agents.map((a) => (
          <section key={a.id} data-agent-id={a.id} data-status={a.status}>
            <h3 style={{ color: a.color }}>{a.agent}</h3>
            <p>{a.result || a.caption}</p>
            <ol>
              {a.events.map((e, i) => (
                <li key={i}>
                  <b>{e.caption}</b>
                  <code>{e.path}</code>
                  <small data-status={e.status}>{e.detail || e.status}</small>
                </li>
              ))}
            </ol>
          </section>
        ))}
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
