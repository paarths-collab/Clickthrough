import { useRef, useState } from "react";
import { SiteLink, useShelf, useBug } from "./navigation";

const frames = ["Studio pair", "Acoustic filter", "Silicone tip"];
// Deliberate defect for the demo: the product page prices quantities from an
// old multi-pack table that was never updated, so three pairs show $86
// instead of 3 x $32 = $96. The bag page still charges $32 a pair, so the two
// pages disagree. The bag agent's third check is written to catch this.
const packPrices = { 1: 32, 2: 64, 3: 86 };
const linePrice = (quantity) => packPrices[quantity] ?? quantity * 32;
const tipSizes = [
  ["S", "Small", 9],
  ["M", "Medium", 11],
  ["L", "Large", 13],
];
const deliveries = {
  standard: "Standard delivery: free, arrives in 3 to 5 days",
  express: "Express delivery: $9, arrives tomorrow",
};
const finishes = ["Ultramarine", "Tangerine", "Jade"];

export function Formlight() {
  const [frame, setFrame] = useState(0);
  const [finish, setFinish] = useState(finishes[0]);
  const [quantity, setQuantity] = useState(1);
  const [bag, setBag] = useShelf("bag", {});
  const bug = useBug();
  const [tip, setTip] = useState("M"),
    [delivery, setDelivery] = useState("standard"),
    [care, setCare] = useState(false);
  const count = Object.values(bag).reduce((n, q) => n + q, 0);
  const line = "Form 01 / " + finish;
  const [, tipName, sizeWidth] = tipSizes.find(([key]) => key === tip);
  const tipWidth = bug === "large-tip" && tip === "L" ? 11 : sizeWidth;
  const shownFinish = bug === "jade-photo" && finish === "Jade" ? "Tangerine" : finish;
  return (
    <>
      <section className="product-stage" id="product" data-finish={shownFinish} data-view={frame}>
        <img
          className="earplug-photo"
          src="/studio/earplugs.webp"
          alt={finish + " earplugs, " + frames[frame]}
        />
        <div className="product-crumb">
          <SiteLink to="shop">Shop</SiteLink> / Form 01
        </div>
        <div className="product-viewer">
          <div className="photo-count">
            <b>0{frame + 1} / 03</b> <span data-check="photo">{frames[frame]}</span>
          </div>
          <div className="photo-switch">
            <button
              data-action="previous"
              aria-label="Previous product view"
              onClick={() => setFrame((frame + 2) % 3)}
            >
              ←
            </button>
            <button
              data-action="next"
              aria-label="Next product view"
              onClick={() => setFrame((frame + 1) % 3)}
            >
              →
            </button>
          </div>
        </div>
        <article className="buy-card">
          <h1>Form 01</h1>
          <div className="price">
            <b>$32</b>
            <span>One pair / reusable earplugs</span>
          </div>
          <p>A low-profile acoustic filter for busy spaces. Three tip sizes for a softer, closer fit.</p>
          <div className="finish-line">
            <strong>Core color</strong> <span data-check="finish">{finish}</span>
          </div>
          <div className="color-dots">
            {finishes.map((name, i) => (
              <button
                key={name}
                data-action={"finish-" + i}
                aria-label={name}
                aria-pressed={name === finish}
                style={{ "--dot": ["#344bbb", "#ff8043", "#82b89b"][i] }}
                onClick={() => setFinish(name)}
              />
            ))}
          </div>
          <div className="buy-line">
            <div className="quantity">
              <button
                data-action="fewer"
                aria-label="Decrease quantity"
                disabled={quantity === 1}
                onClick={() => setQuantity(quantity - 1)}
              >
                −
              </button>
              <output data-check="quantity">{quantity}</output>
              <button
                data-action="more"
                aria-label="Increase quantity"
                onClick={() => setQuantity(quantity + 1)}
              >
                +
              </button>
            </div>
            <button
              data-action="add"
              className="black-buy"
              onClick={() => setBag({ ...bag, [line]: (bag[line] || 0) + quantity })}
            >
              Add to bag / <span data-check="total">${linePrice(quantity)}</span>
            </button>
          </div>
          {count > 0 && (
            <small className="bag-feedback" role="status" data-check="bag">
              <SiteLink to="bag">{count} in your bag</SiteLink>
            </small>
          )}
        </article>
      </section>
      <section className="product-extra" id="in-the-box">
        <b>In the box</b>
        <span>Two acoustic filters</span>
        <span>Six silicone ear tips</span>
        <span>Pocket case</span>
      </section>
      <section className="product-more" id="details">
        <div>
          <h2>Tip size</h2>
          <div className="plain-options" role="group" aria-label="Tip size">
            {tipSizes.map(([key, name]) => (
              <button key={key} data-action={"tip-" + key} aria-pressed={tip === key} onClick={() => setTip(key)}>
                {name}
              </button>
            ))}
          </div>
          <p data-check="tip">
            {tipName} tips, {tipWidth} mm across
          </p>
        </div>
        <div>
          <h2>Delivery</h2>
          <div className="plain-options" role="group" aria-label="Delivery speed">
            {["standard", "express"].map((key) => (
              <button
                key={key}
                data-action={"ship-" + key}
                aria-pressed={delivery === key}
                onClick={() => setDelivery(key)}
              >
                {key === "standard" ? "Standard" : "Express"}
              </button>
            ))}
          </div>
          <p data-check="ship">
            {bug === "express-price" && delivery === "express"
              ? "Express delivery: $19, arrives tomorrow"
              : deliveries[delivery]}
          </p>
        </div>
        <div>
          <h2>Care</h2>
          <button className="text-control" data-action="care" aria-expanded={care} onClick={() => setCare(!care)}>
            {care ? "Hide cleaning steps" : "How to clean them"}
          </button>
          {care && (
            <p data-check="care">
              Rinse the tips in warm soapy water once a week and let them dry. Keep the filters out of
              water.
            </p>
          )}
        </div>
      </section>
    </>
  );
}

export const releases = [
  { name: "Soft Signal", artist: "Noa Vale", type: "Album", date: "08.11", art: "signal", cat: "SAP-014", released: "8 November 2026", formats: "LP, cassette, digital" },
  { name: "Coast Lines", artist: "Low Shore", type: "EP", date: "24.10", art: "shore", cat: "SAP-013", released: "24 October 2026", formats: "12-inch, digital" },
  { name: "Relay / Reverse", artist: "Orris", type: "EP", date: "17.10", art: "reverse", cat: "SAP-012", released: "17 October 2026", formats: "7-inch, digital" },
  { name: "Open Interval", artist: "Tess North", type: "Album", date: "03.10", art: "interval", cat: "SAP-011", released: "3 October 2026", formats: "LP, digital" },
];
export const slug = (name) =>
  name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/-$/, "");
const features = [
  ["Noa Vale", "Soft Signal", "artist", "A new suite for cello and tape."],
  ["Low Shore", "Coast Lines", "coast", "Field recordings from the outer islands."],
];
export const tracks = [
  ["Silt", "2:42"],
  ["Tide Table", "3:18"],
  ["Afterimage", "4:06"],
];

const formats = [
  ["lp", "LP", 28, "180 g black vinyl, ships in two days"],
  ["cassette", "Cassette", 14, "Chrome tape, numbered run of 300"],
  ["digital", "Digital", 9, "FLAC and MP3, instant download"],
];
const emailPattern = /^[^@\s]+@[^@\s]+\.[a-z]{2,}$/i;

export function SideA() {
  const [feature, setFeature] = useState(0),
    [filter, setFilter] = useState("All"),
    [track, setTrack] = useState(0),
    [format, setFormat] = useState("lp"),
    [email, setEmail] = useState(""),
    [joined, setJoined] = useState("");
  const bug = useBug();
  const [, formatName, listPrice, formatNote] = formats.find(([key]) => key === format);
  const formatPrice = bug === "cassette-price" && format === "cassette" ? 41 : listPrice;
  const validEmail = emailPattern.test(email);

  const audio = useRef(null);
  const [artist, title, photo, sub] = features[feature];
  return (
    <>
      <section className="music-feature" id="feature">
        <img
          src={"/studio/" + photo + ".webp"}
          alt={feature ? "North Atlantic coastline" : "Cellist Noa Vale with her instrument"}
        />
        <div className="feature-copy">
          <h1 data-check="feature">{title}</h1>
          <p>
            {artist} <i>—</i> {sub}
          </p>
          <SiteLink className="inline-story" to={feature ? "news/coast-lines" : "news/soft-signal"}>
            Read the story
          </SiteLink>
        </div>
        <div className="feature-controls">
          <span>0{feature + 1} / 02</span>
          <button
            data-action="prev-news"
            aria-label="Previous feature"
            onClick={() => setFeature(1 - feature)}
          >
            ←
          </button>
          <button
            data-action="next-news"
            aria-label="Next feature"
            onClick={() => setFeature(1 - feature)}
          >
            →
          </button>
        </div>
      </section>
      <section className="releases" id="releases">
        <header>
          <h2>Latest releases</h2>
          <div className="tabs">
            {["All", "Album", "EP"].map((type) => (
              <button
                key={type}
                data-action={"filter-" + type}
                aria-pressed={filter === type}
                onClick={() => setFilter(type)}
              >
                {type}
              </button>
            ))}
          </div>
        </header>
        <div className="record-grid" data-check="catalog">
          {releases
            .filter((r) => filter === "All" || r.type === (bug === "ep-filter" && filter === "EP" ? "E.P." : filter))
            .map((r) => (
              <SiteLink key={r.name} className="record-card" to={"releases/" + slug(r.name)}>
                <span className={"cover " + r.art}>
                  <i />
                  <strong>{r.name}</strong>
                  <small>{r.artist}</small>
                </span>
                <span>
                  {r.name}{" "}
                  <small>
                    {r.date} / {r.type}
                  </small>
                </span>
              </SiteLink>
            ))}
        </div>
      </section>
      <section className="track-bar" id="tracklist">
        <span className="track-caption">
          Listening room <b>Soft Signal / track index</b>
        </span>
        <div className="track-paging">
          <button
            data-action="prev-track"
            aria-label="Previous track"
            onClick={() => setTrack((track + 2) % 3)}
          >
            ←
          </button>
          <b data-check="track">{tracks[track].join(" / ")}</b>
          <button
            data-action="next-track"
            aria-label="Next track"
            onClick={() => setTrack((track + 1) % 3)}
          >
            →
          </button>
        </div>
        <button
          onClick={() => {
            if (audio.current.paused) void audio.current.play().catch(() => {});
            else audio.current.pause();
          }}
        >
          Play / pause sampler
        </button>
        <audio ref={audio} src={"/studio/preview-soft-signal-" + track + ".wav"} preload="metadata" />
      </section>
      <section className="sa-buy" id="buy">
        <div>
          <h2>Buy Soft Signal</h2>
          <div className="tabs" role="group" aria-label="Format">
            {formats.map(([key, name]) => (
              <button key={key} data-action={"format-" + key} aria-pressed={format === key} onClick={() => setFormat(key)}>
                {name}
              </button>
            ))}
          </div>
          <p data-check="format">
            {formatName}, ${formatPrice}. {formatNote}
          </p>
        </div>
        <form
          className="sa-list"
          onSubmit={(event) => {
            event.preventDefault();
            if (validEmail) setJoined(email);
          }}
        >
          <h2>Mailing list</h2>
          {joined ? (
            <p data-check="joined">{joined} is on the Side A list</p>
          ) : (
            <>
              <div className="sa-list-field">
                <input
                  type="email"
                  data-action="email"
                  aria-label="Email address"
                  placeholder="Email address"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                />
                <button
                  type="button"
                  data-action="join"
                  disabled={!validEmail}
                  onClick={() => bug !== "join-dead" && setJoined(email)}
                >
                  Join
                </button>
              </div>
              <p data-check="email-hint">
                {validEmail ? "Ready to join as " + email : "One email per release. No other mail."}
              </p>
            </>
          )}
        </form>
      </section>
      <SiteLink className="all-releases" to="releases">
        Browse the release archive
      </SiteLink>
    </>
  );
}

const details = [
  ["The pitcher", "Cobalt stripes curve around the body of the jug.", "50% 82%"],
  ["The petals", "Vermilion petals were added over dry ochre paint.", "45% 14%"],
  ["The ground", "Bare linen shows between the stems near the table edge.", "88% 58%"],
];

export function Stillroom() {
  const [zoom, setZoom] = useState(1),
    [dimensions, setDimensions] = useState(false),
    [tab, setTab] = useState("Object"),
    [inches, setInches] = useState(false),
    [detail, setDetail] = useState(null),
    [where, setWhere] = useState(false),
    [saved, setSaved] = useState(false);
  const bug = useBug();
  const zoomLimit = bug === "zoom-cap" ? 1.5 : 2;
  return (
    <>
      <div className="museum-layout">
        <section className="museum-image" id="painting">
          <div className="painting-viewport">
            <img
              data-check="art"
              src="/studio/painting.webp"
              alt="Poppies and daisies in a blue-striped jug"
              style={{ transform: "scale(" + zoom + ")" }}
            />
          </div>
          {dimensions && (
            <div className="measure-overlay" data-check="dimension">
              <span>{inches ? (bug === "inches" ? "61 in" : "24 in") : "61 cm"}</span>
              <b>{inches ? (bug === "inches" ? "76 in" : "29.9 in") : "76 cm"}</b>
            </div>
          )}
          <div className="museum-tools">
            <button
              data-action="size"
              aria-pressed={dimensions}
              onClick={() => setDimensions(!dimensions)}
            >
              Dimensions
            </button>
            <div className="unit-switch" role="group" aria-label="Units">
              {["cm", "in"].map((unit) => (
                <button
                  key={unit}
                  data-action={"unit-" + unit}
                  aria-pressed={inches === (unit === "in")}
                  onClick={() => setInches(unit === "in")}
                >
                  {unit}
                </button>
              ))}
            </div>
            <div>
              <button
                data-action="zoom-out"
                aria-label="Zoom out"
                disabled={zoom <= 1}
                onClick={() => setZoom(Math.max(1, zoom - 0.5))}
              >
                −
              </button>
              <output data-check="zoom">{Math.round(zoom * 100)}%</output>
              <button
                data-action="zoom-in"
                aria-label="Zoom in"
                disabled={zoom >= 2}
                onClick={() => setZoom(Math.min(zoomLimit, zoom + 0.5))}
              >
                +
              </button>
            </div>
          </div>
        </section>
        <article className="object-info" id="catalogue">
          <small>Collection / Paintings</small>
          <h1>Poppies in a striped jug</h1>
          <p className="byline">
            Adèle Martel
            <br />
            Saint-Rémy, summer 1894
          </p>
          <div className="object-tabs">
            {["Object", "Provenance", "Technique"].map((name) => (
              <button
                key={name}
                data-action={name}
                aria-pressed={tab === name}
                onClick={() => setTab(name)}
              >
                {name}
              </button>
            ))}
          </div>
          <div data-check="object">
            {tab === "Object" ? (
              <>
                <h2>About this work</h2>
                <p>
                  A tight cluster of poppies and daisies spills over a striped earthenware jug. Scraped
                  ochre paint peeks through the upright stems.
                </p>
              </>
            ) : tab === "Provenance" && bug !== "provenance" ? (
              <>
                <h2>Provenance</h2>
                <p>Gift of the Maris family, 1962. Collection number SM 62.014.</p>
              </>
            ) : (
              <>
                <h2>Technique</h2>
                <p>Oil on linen. Short strokes of vermilion sit over a thin ground of yellow ochre.</p>
              </>
            )}
          </div>
          <div className="look-closer">
            <h2>Look closer</h2>
            <div className="object-tabs">
              {details.map(([name], i) => (
                <button key={name} data-action={"detail-" + i} aria-pressed={detail === i} onClick={() => setDetail(i)}>
                  {name}
                </button>
              ))}
            </div>
            {detail !== null && (
              <figure data-check="detail">
                <span className="detail-crop">
                  <img src="/studio/painting.webp" alt="" style={{ objectPosition: details[detail][2] }} />
                </span>
                <figcaption>
                  <b>{details[detail][0]}</b> {details[detail][1]}
                </figcaption>
              </figure>
            )}
          </div>
          <footer>
            Stillroom Museum Collection <span>SM 62.014</span>
          </footer>
        </article>
      </div>
      <section className="object-visit" id="visit-this-work">
        <div>
          <h2>See it in person</h2>
          <button className="text-control" data-action="where" aria-expanded={where} onClick={() => setWhere(!where)}>
            {where ? "Hide location" : "Where to find it"}
          </button>
          {where && <p data-check="where">East gallery, room 4, ground floor. Two minutes from the south entrance.</p>}
        </div>
        <div>
          <h2>Your visit</h2>
          <button className="museum-cta" data-action="save-visit" aria-pressed={saved} onClick={() => setSaved(!saved)}>
            {saved ? "Remove from your visit" : "Save to your visit"}
          </button>
          <p data-check="visit-saved">{saved ? "Saved to your visit plan" : "Not in your visit plan"}</p>
        </div>
      </section>
    </>
  );
}
