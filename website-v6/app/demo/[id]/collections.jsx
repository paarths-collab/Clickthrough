import { useState } from "react";
import { SiteLink, useBug } from "./navigation";

export const palettes = [
  ["Apricot hour", "Sunset", ["#502D58", "#875475", "#F1A16B", "#FAD699"]],
  ["Rock pool", "Nature", ["#153D47", "#38716F", "#98B5A3", "#E8E3BA"]],
  ["Disco poster", "Retro", ["#533A72", "#9568B2", "#E68EAE", "#FCE3AC"]],
  ["Fruit stand", "Retro", ["#B84639", "#EB825A", "#F2C567", "#6E7751"]],
  ["Afterglow", "Sunset", ["#263759", "#8C5265", "#E28B64", "#FCD29C"]],
  ["Alder grove", "Nature", ["#314944", "#71816D", "#ACA889", "#E4CEAD"]],
];
function channels(hex) {
  return hex
    .slice(1)
    .match(/../g)
    .map((n) => parseInt(n, 16));
}
export function toHsl(hex) {
  const [r, g, b] = channels(hex).map((c) => c / 255);
  const max = Math.max(r, g, b),
    min = Math.min(r, g, b),
    light = (max + min) / 2;
  let hue = 0,
    sat = 0;
  if (max !== min) {
    const d = max - min;
    sat = light > 0.5 ? d / (2 - max - min) : d / (max + min);
    hue = max === r ? (g - b) / d + (g < b ? 6 : 0) : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
    hue *= 60;
  }
  return "hsl(" + Math.round(hue) + ", " + Math.round(sat * 100) + "%, " + Math.round(light * 100) + "%)";
}
// WCAG 2 contrast ratio between two colors, to one decimal place.
export function contrast(a, b) {
  const lum = (hex) =>
    channels(hex)
      .map((c) => {
        const v = c / 255;
        return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
      })
      .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
  const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
  return ((hi + 0.05) / (lo + 0.05)).toFixed(1);
}
export function colorCode(hex, notation) {
  if (notation === "HEX") return hex;
  if (notation === "HSL") return toHsl(hex);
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
const forecast = [
  ["Mon", "Monday: wind 14 m/s from the west, gusting 21"],
  ["Tue", "Tuesday: wind 9 m/s from the south-west, light rain"],
  ["Wed", "Wednesday: wind 26 m/s from the north, turbines feathered"],
];
const turbines = [
  ["T1", "Turbine 1: 900 kW, 52 m hub, running"],
  ["T2", "Turbine 2: 900 kW, 52 m hub, stopped for blade inspection"],
  ["T3", "Turbine 3: 900 kW, 52 m hub, running at reduced output"],
];
export function RidgeDispatch({ story = 0 }) {
  const [pin, setPin] = useState(null),
    [notes, setNotes] = useState(false),
    [feet, setFeet] = useState(false),
    [day, setDay] = useState(0),
    [turbine, setTurbine] = useState(null);
  const bug = useBug();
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
              : pin === 0 || bug === "shore-pin"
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
              Ridge elevation <output data-check="elevation">{feet ? (bug === "feet" ? "312 ft" : "1,024 ft") : "312 m"}</output>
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
      <section className="ridge-live" id="conditions">
        <div>
          <h2>Conditions on the ridge</h2>
          <div className="plain-options" role="group" aria-label="Forecast day">
            {forecast.map(([label], i) => (
              <button key={label} data-action={"day-" + i} aria-pressed={day === i} onClick={() => setDay(i)}>
                {label}
              </button>
            ))}
          </div>
          <p data-check="weather">{forecast[day][1]}</p>
        </div>
        <div>
          <h2>The three turbines</h2>
          <div className="plain-options" role="group" aria-label="Turbine">
            {turbines.map(([label], i) => (
              <button key={label} data-action={"turbine-" + i} aria-pressed={turbine === i} onClick={() => setTurbine(i)}>
                {label}
              </button>
            ))}
          </div>
          <p data-check="turbine">{turbine === null
              ? "Choose a turbine to see its status."
              : bug === "turbine-status" && turbine === 1
                ? "Turbine 2: 900 kW, 52 m hub, running"
                : turbines[turbine][1]}</p>
        </div>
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
const weights = [
  ["Regular", 400],
  ["Bold", 700],
  ["Black", 900],
];
const fileFormats = {
  svg: "relay-signature.svg: vector, 4 KB, for screens and print",
  png: "relay-signature.png: 2400 px wide, 86 KB, for slides and documents",
  pdf: "relay-signature.pdf: print ready, 120 KB, for signage",
};
export function RelayManual() {
  const [query, setQuery] = useState(""),
    [token, setToken] = useState(0),
    [dark, setDark] = useState(false),
    [space, setSpace] = useState(false),
    [weight, setWeight] = useState(1),
    [file, setFile] = useState("svg");
  const bug = useBug();
  const shownTokens = tokens.map(([n, c]) => [n, bug === "black-token" && n === "Studio black" ? "#000000" : c]);

  const term = query.trim().toLowerCase();
  const items = resources.filter(
    ([name]) => name.toLowerCase().includes(term) && !(bug === "long-search" && term.length > 5),
  );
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
            <code data-check="token">{shownTokens[token].join(" / ")}</code>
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
        <div
          className="brand-proof"
          data-check="proof"
          data-dark={bug === "dark-proof" && dark ? "ture" : dark}
          data-space={space}
        >
          <span className="relay-word">
            <i />
            Relay
          </span>
          <div className="proof-controls">
            <button data-action="proof" aria-pressed={dark} onClick={() => setDark(!dark)}>
              {dark ? "Light background" : "Dark background"}
            </button>
            <button data-action="clearspace" aria-pressed={space} onClick={() => setSpace(!space)}>
              {space ? "Hide clear space" : "Show clear space"}
            </button>
          </div>
          {space && <small data-check="clearspace">Clear space: one icon height on every side</small>}
        </div>
      </section>
      <section className="brand-extras" id="brand-extras">
        <div>
          <h2>Type weights</h2>
          <div className="plain-options" role="group" aria-label="Weight">
            {weights.map(([label, value], i) => (
              <button key={label} data-action={"weight-" + value} aria-pressed={weight === i} onClick={() => setWeight(i)}>
                {label}
              </button>
            ))}
          </div>
          <p className="type-line" style={{ fontWeight: weights[weight][1] }}>
            Every signal, clearly
          </p>
          <p data-check="weight">
            {weights[weight][0]} {weights[weight][1]}, 32 px on a 40 px line
          </p>
        </div>
        <div>
          <h2>Signature files</h2>
          <div className="plain-options" role="group" aria-label="File format">
            {Object.keys(fileFormats).map((key) => (
              <button key={key} data-action={"file-" + key} aria-pressed={file === key} onClick={() => setFile(key)}>
                {key.toUpperCase()}
              </button>
            ))}
          </div>
          <p data-check="file-format">{fileFormats[file]}</p>
          <SiteLink className="text-control" to="assets/signature">
            Open the signature page
          </SiteLink>
        </div>
      </section>
    </>
  );
}
