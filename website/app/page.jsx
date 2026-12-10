import { sites, defaultSite } from "../sites.js";
import WallController from "./wall-controller.jsx";

export default function WallPage() {
  return (
    <>
      <header className="mast">
        <a className="mark" href="/" aria-label="Wall home">
          <img src="/assets/cursor.svg" alt="" />
        </a>
        <p className="wall-intro">Choose a website to watch three agents test it live.</p>
        <div className="wall-controls">
          <p id="wall-status" role="status" aria-atomic="true"></p>
          <a className="pill" id="open-live" href={"/test/" + defaultSite.id}>
            <span>Run parallel agents</span>
          </a>
        </div>
      </header>
      <main>
        <h1 className="sr-only">Clickthrough agent test wall</h1>
        <canvas
          id="wall"
          tabIndex="0"
          aria-label="Agent test wall. Drag or use arrow keys to explore. Press Enter to watch a screen."
        ></canvas>
        <section id="wall-fallback" aria-label="Agent test screens">
          {sites.map((run) => (
            <a key={run.id} href={"/test/" + run.id} data-recording={run.id}>
              <img src={run.poster} alt="" decoding="async" />
              <span>{run.site}</span>
            </a>
          ))}
        </section>
        <div className="vignette" aria-hidden="true"></div>
        <nav id="wall-links" aria-label="Choose an agent test screen"></nav>
        <button id="preview-motion" type="button" hidden>Play wall previews</button>
      </main>
      <WallController />
    </>
  );
}
