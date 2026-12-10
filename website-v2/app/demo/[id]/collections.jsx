import { useState } from "react";
import { SiteLink } from "./navigation";

export const palettes = [
  ["Apricot hour", "Sunset", ["#502D58", "#875475", "#F1A16B", "#FAD699"]],
  ["Rock pool", "Nature", ["#153D47", "#38716F", "#98B5A3", "#E8E3BA"]],
  ["Disco poster", "Retro", ["#533A72", "#9568B2", "#E68EAE", "#FCE3AC"]],
  ["Fruit stand", "Retro", ["#B84639", "#EB825A", "#F2C567", "#6E7751"]],
  ["Afterglow", "Sunset", ["#263759", "#8C5265", "#E28B64", "#FCD29C"]],
  ["Alder grove", "Nature", ["#314944", "#71816D", "#ACA889", "#E4CEAD"]],
];
export function colorCode(hex, notation) {
  if (notation === "HEX") return hex;
  return (
    "rgb(" +
    hex
      .slice(1)
      .match(/../g)
      .map((n) => parseInt(n, 16))
      .join(", ") +
    ")"
  );
}
export const reports = [
  {
    name: "Outer Sound",
    sub: "The wind on the headland",
    lead: "Beyond the last cottages, three turbines turn into the Atlantic wind. On this northern ridge, the weather is part of the local power supply.",
    caption: "Looking west from the upper service road.",
  },
  {
    name: "North Channel",
    sub: "Following the cable ashore",
    lead: "The buried line reaches land just below the old slipway. Follow the inlet inland and the shore station appears between two folds in the hillside.",
    caption: "The inlet and the mainland beyond the station.",
  },
];
export function RidgeDispatch({ story = 0 }) {
  const [pin, setPin] = useState(null),
    [notes, setNotes] = useState(false),
    [feet, setFeet] = useState(false);
  const report = reports[story];
  return (
    <>
      <div className="report-tools">
        <span>
          Case studies <i>/</i> North Atlantic
        </span>
        <div>
          <SiteLink to={story ? "reports/outer-sound" : "reports/north-channel"}>
            {story ? "Outer Sound" : "North Channel"}
          </SiteLink>
        </div>
      </div>
      <section className="report-spread" id="report">
        <figure className="report-photo">
          <img
            src={story ? "/studio/harbour.webp" : "/studio/coast.webp"}
            alt="Wind turbines, green headlands and a coastal settlement"
          />
          {["Wind ridge", "Shore station"].map((name, i) => (
            <button
              key={name}
              data-action={"pin-" + i}
              className={"map-pin pin-" + i}
              aria-pressed={pin === i}
              onClick={() => setPin(i)}
            >
              <i className="pin-dot" aria-hidden="true" /> {name}
            </button>
          ))}
          <figcaption data-check="map">
            {pin === null
              ? report.caption
              : pin === 0
                ? "Wind ridge / 312 m above sea level"
                : "Shore station / 18 m above sea level"}
          </figcaption>
        </figure>
        <article className="report-copy">
          <small>
            Field report <b> / </b> 0{story + 1}
          </small>
          <h1 data-check="story">{report.name}</h1>
          <h2>{report.sub}</h2>
          <p>{report.lead}</p>
          <div className="survey-readout">
            <label>
              Ridge elevation <output data-check="elevation">{feet ? "1,024 ft" : "312 m"}</output>
            </label>
            <div aria-label="Elevation units">
              {["Metres", "Feet"].map((unit, i) => (
                <button
                  key={unit}
                  data-action={"unit-" + i}
                  aria-pressed={feet === Boolean(i)}
                  onClick={() => setFeet(Boolean(i))}
                >
                  {unit}
                </button>
              ))}
            </div>
          </div>
          <div className="report-credit">
            Words <b>Mara Linn</b>{" "}
            <span>
              Photography <b>Ridge Dispatch</b>
            </span>
          </div>
        </article>
      </section>
      <section className="field-notes" id="field-notes">
        <div>
          <small>From the field notebook</small>
          <h2>The survey notes</h2>
        </div>
        <div>
          <button data-action="notes" aria-expanded={notes} onClick={() => setNotes(!notes)}>
            {notes ? "Close field notes" : "Read field notes"}
          </button>
          {notes && (
            <p data-check="notes">
              Survey method / Ground transect
              <br />
              Instrument / Handheld altimeter
            </p>
          )}
        </div>
      </section>
    </>
  );
}

export const resources = [
  ["Logo", "The horizontal signature and clear space."],
  ["Icon", "The standalone broadcast mark."],
  ["Color", "Primary colors and screen values."],
  ["Typography", "Display and editorial type styles."],
];
export const tokens = [
  ["Signal red", "#FF324C"],
  ["Studio black", "#202124"],
  ["Paper white", "#FFFFFF"],
];
export function RelayManual() {
  const [query, setQuery] = useState(""),
    [token, setToken] = useState(0),
    [dark, setDark] = useState(false);

  const items = resources.filter(([name]) => name.toLowerCase().includes(query.trim().toLowerCase()));
  return (
    <>
      <section id="brand-home" className="brand-hero">
        <h1>Brand resources</h1>
        <p>Logos, colors and usage guides for working with Relay.</p>
      </section>
      <section className="brand-search" id="resources">
        <label>
          <svg viewBox="0 0 20 20" width="16" height="16" aria-hidden="true">
            <circle cx="8.5" cy="8.5" r="5.5" fill="none" stroke="currentColor" strokeWidth="2" />
            <path d="M13 13l4.5 4.5" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
          </svg>
          <input
            data-action="search"
            aria-label="Search brand resources"
            placeholder="Search brand resources"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>
        <div className="resource-list" data-check="resources">
          {items.map(([name, description]) => (
            <SiteLink key={name} to={"resources/" + name.toLowerCase()}>
              <strong>{name}</strong>
              <span>{description}</span>
            </SiteLink>
          ))}
        </div>
        {!items.length && <p>No matching resources.</p>}
      </section>
      <section className="brand-specimens" id="brand-specimens">
        <div className="brand-color">
          <div>
            <h2>Brand colors</h2>
            <code data-check="token">{tokens[token].join(" / ")}</code>
          </div>
          <div className="token-list">
            {tokens.map(([name, color], i) => (
              <button
                key={name}
                style={{ background: color, color: i === 0 || i === 1 ? "white" : "#202124" }}
                data-action={"token-" + i}
                aria-pressed={token === i}
                onClick={() => setToken(i)}
              >
                {name}
              </button>
            ))}
          </div>
        </div>
        <div className="brand-proof" data-check="proof" data-dark={dark}>
          <span className="relay-word">
            <i />
            Relay
          </span>
          <button data-action="proof" aria-pressed={dark} onClick={() => setDark(!dark)}>
            {dark ? "Light background" : "Dark background"}
          </button>
        </div>
      </section>
    </>
  );
}
