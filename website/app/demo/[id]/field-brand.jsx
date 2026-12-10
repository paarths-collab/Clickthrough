import { useState } from "react";
import { PictureLink, SectionTitle, SiteLink } from "./navigation";
import { RidgeDispatch, RelayManual, reports, resources, tokens, colorCode } from "./collections";

const stations = [
  [
    "Wind ridge",
    "312 m",
    "62°06′ N, 6°48′ W",
    "coast",
    "Wind readings come from the open slope above the access road.",
  ],
  [
    "Shore station",
    "18 m",
    "62°04′ N, 6°46′ W",
    "harbour",
    "The island cable comes ashore below the old quay.",
  ],
];
export function FieldJournal({ path }) {
  const [open, setOpen] = useState(false),
    [feet, setFeet] = useState(false);
  if (!path)
    return (
      <>
        <section className="dispatch-front">
          <img src="/studio/coast.webp" alt="Turbines above the North Atlantic" />
          <div>
            <h1>The island grid</h1>
            <p>A field edition from the North Atlantic</p>
            <SiteLink to="reports/outer-sound">Read the cover story</SiteLink>
          </div>
        </section>
        <div className="dispatch-index">
          {reports.map((r, i) => (
            <SiteLink key={r.name} to={"reports/" + (i ? "north-channel" : "outer-sound")}>
              <span>{r.name}</span>
              <strong>{r.sub}</strong>
            </SiteLink>
          ))}
        </div>
      </>
    );
  if (path === "reports")
    return (
      <section className="field-contents">
        <SectionTitle title="Field reports" />
        <div className="report-contents">
          {reports.map((r, i) => (
            <PictureLink
              key={r.name}
              to={"reports/" + (i ? "north-channel" : "outer-sound")}
              img={i ? "harbour" : "coast"}
              meta={r.name}
              title={r.sub}
            />
          ))}
        </div>
      </section>
    );
  if (path.startsWith("reports/"))
    return (
      <>
        <RidgeDispatch story={Number(path.endsWith("north-channel"))} />
        <div className="journal-tail">
          <h2>From the same survey</h2>
          <SiteLink to="atlas">Explore the field atlas</SiteLink>
          <SiteLink to="notebook/ground-transect">Read the measurements</SiteLink>
        </div>
      </>
    );
  if (path === "atlas")
    return (
      <section className="field-contents">
        <SectionTitle title="Field atlas" />
        <div className="atlas-photo">
          <img src="/studio/coast.webp" alt="Coastal field survey area" />
          {stations.map(([n], i) => (
            <SiteLink
              key={n}
              className={"map-pin pin-" + i}
              to={"atlas/" + (i ? "shore-station" : "wind-ridge")}
            >
              {n}
            </SiteLink>
          ))}
        </div>
      </section>
    );
  if (path.startsWith("atlas/")) {
    const [name, height, gps, img, body] = stations[Number(path.endsWith("shore-station"))];
    return (
      <section className="station">
        <img src={"/studio/" + img + ".webp"} alt={name} />
        <article>
          <SiteLink to="atlas">Field atlas</SiteLink>
          <h1>{name}</h1>
          <p>{body}</p>
          <button data-action="survey" onClick={() => setOpen(!open)} aria-expanded={open}>
            Station measurements
          </button>
          {open && (
            <dl data-check="station">
              <dt>Elevation</dt>
              <dd>{height} above sea level</dd>
              <dt>Position</dt>
              <dd>{gps}</dd>
            </dl>
          )}
        </article>
      </section>
    );
  }
  if (path === "notebook")
    return (
      <section className="notebook-page">
        <SectionTitle title="Field notebook" />
        <SiteLink to="notebook/ground-transect">
          <strong>Ground transect</strong>
          <p>Elevation readings from the shore to the turbine base.</p>
        </SiteLink>
      </section>
    );
  return (
    <section className="notebook-page">
      <SiteLink to="notebook">Field notebook</SiteLink>
      <h1>Ground transect</h1>
      <p>
        Readings taken at the edge of the quay, the service bend and the exposed ridge. A handheld
        altimeter was zeroed at the shore before the climb.
      </p>
      <div className="plain-options">
        <button aria-pressed={!feet} onClick={() => setFeet(false)}>
          Metres
        </button>
        <button data-action="feet" aria-pressed={feet} onClick={() => setFeet(true)}>
          Feet
        </button>
      </div>
      <table>
        <caption>Survey elevations</caption>
        <tbody>
          {[
            ["Shore station", 18],
            ["Service bend", 146],
            ["Wind ridge", 312],
          ].map(([n, m]) => (
            <tr key={n}>
              <th>{n}</th>
              <td data-check={n === "Wind ridge" ? "ridge-height" : undefined}>
                {feet ? Math.round(m * 3.28084) + " ft" : m + " m"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function Mark({ reverse = false }) {
  return (
    <div className="signature-proof" data-reverse={reverse}>
      <b className="relay-word">
        <i />
        Relay
      </b>
    </div>
  );
}
function Signature() {
  const [reverse, setReverse] = useState(false);
  const file = "relay-signature-" + (reverse ? "white" : "black") + ".svg";
  return (
    <section className="manual-sheet">
      <SiteLink to="assets">Downloads</SiteLink>
      <SectionTitle title="Master signature" />
      <Mark reverse={reverse} />
      <div className="signature-controls">
        <div className="plain-options">
          <button aria-pressed={!reverse} onClick={() => setReverse(false)}>
            Black artwork
          </button>
          <button data-action="reverse" aria-pressed={reverse} onClick={() => setReverse(true)}>
            White artwork
          </button>
        </div>
        <a className="text-control" data-check="file" href={"/studio/" + file} download={file}>
          Download SVG
        </a>
      </div>
    </section>
  );
}
export function BrandBook({ path }) {
  const [query, setQuery] = useState(""),
    [rgb, setRgb] = useState(false),
    [expanded, setExpanded] = useState(false);
  if (!path) return <RelayManual />;
  if (path === "assets/signature") return <Signature />;
  if (path === "assets")
    return (
      <section className="manual-sheet">
        <SectionTitle title="Downloads" />
        <SiteLink className="asset-entry" to="assets/signature">
          <Mark />
          <span>
            <b>Master signature</b>
            <small>Black and reversed artwork / SVG</small>
          </span>
        </SiteLink>
      </section>
    );
  if (path === "guides")
    return (
      <section className="manual-sheet">
        <SectionTitle title="Brand guidelines" />
        <div className="guide-directory">
          <SiteLink to="guides/color">
            <div className="brand-stripes" />
            <h2>Color specification</h2>
          </SiteLink>
          <SiteLink to="guides/typography">
            <div className="alphabet">Aa</div>
            <h2>Typography</h2>
          </SiteLink>
        </div>
      </section>
    );
  if (path === "guides/color")
    return (
      <section className="manual-sheet">
        <SiteLink to="guides">Guidelines</SiteLink>
        <SectionTitle title="Brand colors" />
        <div className="plain-options">
          {["HEX", "RGB"].map((f) => (
            <button
              key={f}
              data-action={f}
              aria-pressed={(rgb ? "RGB" : "HEX") === f}
              onClick={() => setRgb(f === "RGB")}
            >
              {f}
            </button>
          ))}
        </div>
        <div className="brand-standards">
          {tokens.map(([n, c], i) => (
            <div key={n} style={{ background: c, color: i === 2 ? "#171717" : "white" }}>
              <h2>{n}</h2>
              <code data-check={i === 0 ? "brand-color" : undefined}>
                {colorCode(c, rgb ? "RGB" : "HEX")}
              </code>
            </div>
          ))}
        </div>
      </section>
    );
  if (path === "resources")
    return (
      <section className="manual-sheet">
        <SectionTitle title="Resource library" />
        <input
          type="search"
          data-action="search"
          aria-label="Find a brand resource"
          placeholder="Search resources"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <div className="resource-list" data-check="results">
          {resources
            .filter(([name]) => name.toLowerCase().includes(query.toLowerCase()))
            .map(([name, d]) => (
              <SiteLink key={name} to={"resources/" + name.toLowerCase()}>
                <strong>{name}</strong>
                <span>{d}</span>
              </SiteLink>
            ))}
        </div>
      </section>
    );
  const name = path.split("/")[1],
    title = name[0].toUpperCase() + name.slice(1);
  const body = {
    icon: "Use the standalone mark where the full signature would lose legibility.",
    logo: "Keep the wordmark and broadcast symbol together.",
    typography: "Set headings in a heavy grotesque and body copy in the regular weight.",
    color: "Use signal red with studio black or paper white.",
  };
  return (
    <section className="manual-sheet">
      <SiteLink to="resources">Resource library</SiteLink>
      <SectionTitle title={title + " usage"} />
      <div className={"brand-spec spec-" + name}>
        {name === "icon" ? (
          <i className="relay-icon" />
        ) : name === "logo" ? (
          <Mark />
        ) : name === "color" ? (
          <div className="brand-stripes" />
        ) : (
          <div className="alphabet">Aa Bb Cc</div>
        )}
      </div>
      <p>{body[name]}</p>
      <button
        className="text-control"
        data-action="spec"
        aria-expanded={expanded}
        onClick={() => setExpanded(!expanded)}
      >
        View specifications
      </button>
      {expanded && (
        <p data-check="spec">
          {
            {
              icon: "Minimum digital width: 24 px",
              logo: "Minimum signature width: 72 px",
              typography: "Body type: 16 px with 24 px line height",
              color: "Signal red: #FF324C",
            }[name]
          }
        </p>
      )}{" "}
      <SiteLink to={name === "logo" ? "assets/signature" : "guides/color"}>
        {name === "logo" ? "Download the signature" : "Color specification"}
      </SiteLink>
    </section>
  );
}
