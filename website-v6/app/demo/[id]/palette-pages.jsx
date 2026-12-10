import { useState } from "react";
import { SiteLink, SectionTitle, useShelf, useBug } from "./navigation";
import { palettes, colorCode, contrast } from "./collections";
import { slug } from "./editions";
function Bands({ colors }) {
  return (
    <span className="bands">
      {colors.map((c) => (
        <i style={{ background: c }} key={c} />
      ))}
    </span>
  );
}
const baseLikes = {
  "Apricot hour": 1482,
  "Rock pool": 936,
  "Disco poster": 1207,
  "Fruit stand": 688,
  Afterglow: 1544,
  "Alder grove": 412,
};
function Palettes({ items, sort = "Popular" }) {
  const [liked, setLiked] = useShelf("liked", []);
  const likes = (name) => baseLikes[name] + (liked.includes(name) ? 1 : 0);
  const ordered = [...items].sort((a, b) =>
    sort === "Popular" ? likes(b[0]) - likes(a[0]) : a[0].localeCompare(b[0]),
  );
  return (
    <div className="palette-results" data-check="palette-results">
      {ordered.map(([name, tag, colors]) => (
        <div className="palette-tile" key={name}>
          <SiteLink to={"palette/" + slug(name)} aria-label={name + ", " + tag}>
            <Bands colors={colors} />
          </SiteLink>
          <div className="palette-tile-line">
            <SiteLink to={"palette/" + slug(name)}>
              <strong>{name}</strong>
            </SiteLink>
            <button
              className="palette-like"
              aria-pressed={liked.includes(name)}
              aria-label={(liked.includes(name) ? "Unlike " : "Like ") + name}
              onClick={() =>
                setLiked(liked.includes(name) ? liked.filter((n) => n !== name) : [...liked, name])
              }
            >
              <svg viewBox="0 0 20 18" width="14" height="13" aria-hidden="true">
                <path d="M10 17 2.6 9.6A4.6 4.6 0 0 1 10 3.4a4.6 4.6 0 0 1 7.4 6.2Z" />
              </svg>
              {likes(name).toLocaleString("en-US")}
            </button>
          </div>
          <small>{tag}</small>
        </div>
      ))}
    </div>
  );
}
// Text and background pairs from the palette, with their WCAG grade.
const pairings = [
  [3, 0, "Cream on plum"],
  [0, 2, "Plum on apricot"],
  [1, 3, "Mauve on cream"],
];
function grade(ratio, bug) {
  return ratio >= (bug === "contrast-grade" ? 8.5 : 7) ? "AAA" : ratio >= 4.5 ? "AA" : ratio >= 3 ? "AA for large text only" : "fails";
}
function PaletteExtras({ name, colors }) {
  const bug = useBug();
  const [pair, setPair] = useState(0),
    [liked, setLiked] = useShelf("liked", []);
  const [text, background, label] = pairings[pair];
  const ratio = contrast(colors[text], colors[background]);
  const likes = baseLikes[name] + (liked.includes(name) ? 1 : 0);
  return (
    <div className="palette-extras">
      <section>
        <h2>Contrast check</h2>
        <div className="plain-options" role="group" aria-label="Text on background">
          {pairings.map(([, , pairLabel], i) => (
            <button key={pairLabel} data-action={"contrast-" + i} aria-pressed={pair === i} onClick={() => setPair(i)}>
              {pairLabel}
            </button>
          ))}
        </div>
        <p className="contrast-proof" style={{ color: colors[text], background: colors[background] }}>
          Aa {name}
        </p>
        <p data-check="contrast">
          {label}: {ratio}:1, {grade(Number(ratio), bug)}
        </p>
      </section>
      <section>
        <h2>Community</h2>
        <button
          className="palette-like"
          data-action="like"
          aria-pressed={liked.includes(name)}
          onClick={() => setLiked(liked.includes(name) ? liked.filter((n) => n !== name) : [...liked, name])}
        >
          <svg viewBox="0 0 20 18" width="14" height="13" aria-hidden="true">
            <path d="M10 17 2.6 9.6A4.6 4.6 0 0 1 10 3.4a4.6 4.6 0 0 1 7.4 6.2Z" />
          </svg>
          {liked.includes(name) ? "Liked" : "Like"}
        </button>
        <p data-check="likes">{likes.toLocaleString("en-US")} likes</p>
      </section>
    </div>
  );
}
const pigments = [
  ["Plum", "#502D58"],
  ["Teal", "#153D47"],
];
export function PalettePages({ path }) {
  const [saved, setSaved] = useShelf("library", []),
    [format, setFormat] = useState(path.startsWith("palette/") ? "RGB" : "HEX"),
    [query, setQuery] = useState(""),
    [swatch, setSwatch] = useState(null),
    [sort, setSort] = useState("Popular");
  const bug = useBug();
  // Shipped bugs: reversed RGB channels, and a save that never sticks.
  const code = (c, f) =>
    bug === "rgb-order" && f === "RGB" ? colorCode("#" + c.slice(5, 7) + c.slice(3, 5) + c.slice(1, 3), f) : colorCode(c, f);
  const [section, id] = path.split("/");
  const toggle = (name) =>
    setSaved(saved.includes(name) ? saved.filter((n) => n !== name) : [...saved, name]);
  let content;
  if (section === "palette") {
    const [name, tag, colors] = palettes.find((p) => slug(p[0]) === id);
    content = (
      <>
        <SectionTitle title={name} />
        <div className="palette-proof">
          <div className="bands sample-bands" aria-label="Sample a color">
            {colors.map((color, i) => (
              <button
                key={color}
                data-action={"sample-" + i}
                aria-label={"Inspect " + color}
                aria-pressed={swatch === i}
                style={{ background: color }}
                onClick={() => setSwatch(i)}
              >
                {swatch === i && <output data-check="sample">{color}</output>}
              </button>
            ))}
          </div>
          <div>
            <SiteLink to={"palettes/" + tag.toLowerCase()}>{tag} palettes</SiteLink>
            <h2>Color values</h2>
            <div className="plain-options">
              {["HEX", "HSL", "RGB"].map((v) => (
                <button data-action={v} key={v} onClick={() => setFormat(v)} aria-pressed={format === v}>
                  {v}
                </button>
              ))}
            </div>
            <ol data-check="values">
              {colors.map((c) => (
                <li key={c}>
                  <i style={{ background: c }} />
                  {code(c, format)}
                </li>
              ))}
            </ol>
            <button
              className="text-control"
              data-action="bookmark"
              aria-pressed={saved.includes(name)}
              onClick={() => (bug === "save-dead" && !saved.includes(name) ? null : toggle(name))}
            >
              {saved.includes(name) ? "Remove from collection" : "Save palette"}
            </button>
            <p className="saved-status" data-check="saved" role="status">
              {saved.includes(name) ? name + " saved to your collection" : "Outside your collection"}
            </p>
          </div>
        </div>
        <PaletteExtras name={name} colors={colors} />
      </>
    );
  } else if (section === "colors" && id) {
    const [name, hex] = pigments.find(([n]) => slug(n) === id);
    content = (
      <>
        <div className="pigment-sample" style={{ background: hex }}>
          <h1>{name}</h1>
          <code data-check="pigment">{colorCode(hex, format)}</code>
        </div>
        <div className="plain-options">
          <button data-action="rgb" onClick={() => setFormat("RGB")}>
            RGB
          </button>
          <button onClick={() => setFormat("HEX")}>Hex</button>
        </div>
        <h2>Palettes containing {name.toLowerCase()}</h2>
        <Palettes items={palettes.filter((p) => p[2].includes(hex))} />
      </>
    );
  } else if (section === "colors") {
    content = (
      <>
        <SectionTitle title="Color index" />
        <div className="pigment-index">
          {pigments.map(([n, c]) => (
            <SiteLink key={n} to={"colors/" + slug(n)}>
              <i style={{ background: c }} />
              <strong>{n}</strong>
              <code>{c}</code>
            </SiteLink>
          ))}
        </div>
      </>
    );
  } else if (section === "collections") {
    const edit = id === "edit",
      view = id === "saved";
    content = (
      <>
        <SectionTitle title={edit ? "Edit collection" : view ? "Saved palettes" : "Your collection"} />
        {edit ? (
          <>
            <div className="palette-editor">
              {palettes.map(([n, , colors]) => (
                <button
                  key={n}
                  data-action={"save-" + slug(n)}
                  aria-pressed={saved.includes(n)}
                  onClick={() => toggle(n)}
                >
                  <Bands colors={colors} />
                  {n}
                  <b>{saved.includes(n) ? "Saved" : "Save"}</b>
                </button>
              ))}
            </div>
            <p data-check="saved-count">{saved.length} saved</p>
            <SiteLink className="text-control" to="collections/saved">
              View saved palettes
            </SiteLink>
          </>
        ) : (
          <>
            <p>{saved.length ? "Palettes saved in this browser." : "Your collection is empty."}</p>
            <SiteLink className="text-control" to="collections/edit">
              {view ? "Edit collection" : "Choose palettes"}
            </SiteLink>
            <div data-check="library">
              <Palettes items={palettes.filter((p) => saved.includes(p[0]))} />
            </div>
          </>
        )}
      </>
    );
  } else {
    const category = id ? id[0].toUpperCase() + id.slice(1) : "";
    const found = palettes.filter(
      ([n, t]) => (!category || t === category) && n.toLowerCase().includes(query.toLowerCase()),
    );
    content = (
      <>
        <div className="palette-title">
          <h1>{category ? category + " palettes" : "Color palettes"}</h1>
          <input
            type="search"
            aria-label="Search palettes"
            placeholder="Search palettes"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
        <div className="palette-sort">
          <span>{found.length} palettes</span>
          <div className="plain-options" role="group" aria-label="Sort palettes">
            {["Popular", "A to Z"].map((v) => (
              <button key={v} aria-pressed={sort === v} onClick={() => setSort(v)}>
                {v}
              </button>
            ))}
          </div>
        </div>
        {found.length ? <Palettes items={found} sort={sort} /> : <p>No palettes match “{query}”.</p>}
      </>
    );
  }
  return (
    <div className="palette-workspace">
      <aside>
        <SiteLink to="palettes">All palettes</SiteLink>
        {["Sunset", "Nature", "Retro"].map((t) => (
          <SiteLink key={t} to={"palettes/" + slug(t)}>
            {t}
          </SiteLink>
        ))}
        <hr />
        <SiteLink to="colors">Color index</SiteLink>
        <SiteLink to="collections/saved">Saved palettes</SiteLink>
      </aside>
      <section>{content}</section>
    </div>
  );
}
