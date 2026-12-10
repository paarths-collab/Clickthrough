import { useState } from "react";
import { SiteLink } from "./navigation";
import { SideA, releases, slug, tracks } from "./editions";

const coastTracks = [
  ["Low Water", "4:14"],
  ["Buoy Signal", "2:55"],
  ["West Pier", "3:22"],
];
const tracklists = {
  "soft-signal": tracks,
  "coast-lines": coastTracks,
  "relay-reverse": [
    ["Relay", "3:12"],
    ["Reverse", "4:01"],
  ],
  "open-interval": [
    ["First Interval", "3:04"],
    ["Third Interval", "3:51"],
  ],
};
function ReleaseArchive() {
  const [filter, setFilter] = useState("All"),
    [view, setView] = useState("Grid");
  const matches = releases.filter((r) => filter === "All" || r.type === filter);
  return (
    <section className="label-archive">
      <header className="sa-archive-head">
        <h1>Release archive</h1>
        <p>
          {matches.length} of {releases.length} releases
        </p>
      </header>
      <div className="sa-archive-tools">
        <div className="archive-filters" role="group" aria-label="Format">
          {["All", "Album", "EP"].map((f) => (
            <button
              key={f}
              data-action={"filter-" + f}
              aria-pressed={filter === f}
              onClick={() => setFilter(f)}
            >
              {f}
            </button>
          ))}
        </div>
        <div className="archive-filters" role="group" aria-label="Layout">
          {["Grid", "List"].map((v) => (
            <button key={v} aria-pressed={view === v} onClick={() => setView(v)}>
              {v}
            </button>
          ))}
        </div>
      </div>
      {view === "Grid" ? (
        <div className="sa-shelf" data-check="releases">
          {matches.map((r) => (
            <SiteLink key={r.name} to={"releases/" + slug(r.name)} data-title={r.name}>
              <span className={"cover " + r.art}>
                <i />
                <strong>{r.name}</strong>
                <small>{r.artist}</small>
              </span>
              <span className="sa-shelf-meta">
                <b>{r.name}</b>
                <span>{r.artist}</span>
                <small>
                  {r.cat} / {r.type}
                </small>
              </span>
            </SiteLink>
          ))}
        </div>
      ) : (
        <table className="sa-catalogue" data-check="releases">
          <thead>
            <tr>
              <th scope="col">Cat. no.</th>
              <th scope="col">Title</th>
              <th scope="col">Artist</th>
              <th scope="col">Format</th>
              <th scope="col">Released</th>
            </tr>
          </thead>
          <tbody>
            {matches.map((r) => (
              <tr key={r.name}>
                <td>{r.cat}</td>
                <td>
                  <SiteLink to={"releases/" + slug(r.name)}>{r.name}</SiteLink>
                </td>
                <td>{r.artist}</td>
                <td>{r.type}</td>
                <td>{r.released}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
const stories = [
  {
    to: "news/soft-signal",
    img: "studio",
    date: "12 November 2026",
    kind: "In the studio",
    title: "The Soft Signal sessions",
    dek: "Noa Vale recorded cello at one end of a long room and fed it back through tape. The bow and its echo drift apart across the record.",
  },
  {
    to: "news/coast-lines",
    img: "coast",
    date: "27 October 2026",
    kind: "Release notes",
    title: "Recording Coast Lines",
    dek: "Low Shore set microphones on the West Pier over three tides. A loose chain on the pier keeps time on the opening track.",
  },
  {
    to: "releases/relay-reverse",
    date: "17 October 2026",
    kind: "New release",
    title: "Orris cut Relay / Reverse to a 7-inch",
    dek: "Two tracks, one per side. The B-side is the A-side played back through a broken shortwave receiver.",
  },
];
const roster = [
  ["Noa Vale", "Cello and tape", "Soft Signal", "artists/noa-vale"],
  ["Low Shore", "Field recordings", "Coast Lines", "artists/low-shore"],
  ["Orris", "Shortwave and drum machine", "Relay / Reverse", "releases/relay-reverse"],
  ["Tess North", "Piano and organ", "Open Interval", "releases/open-interval"],
];
function Release({ id }) {
  const r = releases.find((item) => slug(item.name) === id),
    [open, setOpen] = useState(false);
  return (
    <section className="release-spread">
      <div className={"cover " + r.art}>
        <i />
        <strong>{r.name}</strong>
        <small>{r.artist}</small>
      </div>
      <article>
        <SiteLink to="releases">Release archive</SiteLink>
        <h1>{r.name}</h1>
        <h2>{r.artist}</h2>
        <dl>
          <dt>Catalogue</dt>
          <dd>{r.cat}</dd>
          <dt>Released</dt>
          <dd>{r.released}</dd>
          <dt>Formats</dt>
          <dd>{r.formats}</dd>
        </dl>
        <button data-action="tracklist" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Close tracklist" : "View tracklist"}
        </button>
        {open && (
          <ol className="track-list" data-check="tracks">
            {tracklists[id].map(([name, duration]) => (
              <li key={name}>
                <span>{name}</span>
                <time>{duration}</time>
              </li>
            ))}
          </ol>
        )}
        {["soft-signal", "coast-lines"].includes(id) && (
          <SiteLink to={"listen/" + id}>Listening notes and audio</SiteLink>
        )}
      </article>
    </section>
  );
}
function Player({ id }) {
  const songs = tracklists[id],
    [index, setIndex] = useState(0);
  const release = releases.find((r) => slug(r.name) === id);
  return (
    <section className="listen-page">
      <div className={"cover " + release.art}>
        <i />
        <strong>{release.name}</strong>
        <small>{release.artist}</small>
      </div>
      <article>
        <SiteLink to={"releases/" + id}>Release details</SiteLink>
        <h1>Listening room</h1>
        <h2>{release.name}</h2>
        <ol className="track-list">
          {songs.map(([name, time], i) => (
            <li key={name}>
              <button aria-pressed={i === index} data-action={"track-" + i} onClick={() => setIndex(i)}>
                {name}
                <time>{time}</time>
              </button>
            </li>
          ))}
        </ol>
        <p data-check="track">
          {songs[index][0]} / {songs[index][1]}
        </p>
        <audio
          key={index}
          controls
          preload="metadata"
          aria-label={"Audio excerpt from " + songs[index][0]}
          src={"/studio/preview-" + id + "-" + index + ".wav"}
        />
      </article>
    </section>
  );
}
export function Records({ path }) {
  const [credits, setCredits] = useState(false);
  if (!path) return <SideA />;
  if (path === "releases") return <ReleaseArchive />;
  if (path.startsWith("releases/")) return <Release id={path.split("/")[1]} />;
  if (path.startsWith("listen/")) return <Player id={path.split("/")[1]} />;
  if (path === "news")
    return (
      <section className="label-archive">
        <header className="sa-archive-head">
          <h1>Label news</h1>
        </header>
        <div className="sa-news">
          {stories.map((story) => (
            <SiteLink key={story.title} to={story.to} className={story.img ? "" : "sa-news-text"}>
              {story.img && <img src={"/studio/" + story.img + ".webp"} alt="" />}
              <span>
                <small>
                  {story.date} / {story.kind}
                </small>
                <strong>{story.title}</strong>
                <span>{story.dek}</span>
              </span>
            </SiteLink>
          ))}
        </div>
      </section>
    );
  if (path === "artists")
    return (
      <section className="label-archive">
        <header className="sa-archive-head">
          <h1>Artists</h1>
          <p>Four artists, fourteen releases since the first cassette.</p>
        </header>
        <ol className="sa-roster">
          {roster.map(([name, practice, latest, to]) => (
            <li key={name}>
              <SiteLink to={to}>
                <strong>{name}</strong>
                <span>{practice}</span>
                <small>Latest: {latest}</small>
              </SiteLink>
            </li>
          ))}
        </ol>
      </section>
    );
  const isNews = path.startsWith("news/"),
    noa = path.endsWith("soft-signal") || path.endsWith("noa-vale");
  const artist = noa ? "Noa Vale" : "Low Shore",
    release = noa ? "Soft Signal" : "Coast Lines",
    id = slug(release);
  return (
    <article className={isNews ? "label-story" : "artist-profile"}>
      <img
        src={"/studio/" + (noa ? (isNews ? "studio" : "artist") : "coast") + ".webp"}
        alt={noa ? "Noa Vale's cello sessions" : "The coast where Low Shore recorded"}
      />
      <div>
        <SiteLink to={isNews ? "news" : "artists"}>{isNews ? "Label news" : "Artists"}</SiteLink>
        <h1>{isNews ? (noa ? "The Soft Signal sessions" : "Recording Coast Lines") : artist}</h1>
        <p>
          {noa
            ? "Noa Vale recorded the cello at the end of the room and ran the sound back through a tape machine. On the record, the bow and its echo drift apart."
            : "Low Shore recorded a harbour over three successive tides. The pulse on the opening track comes from a loose chain on the pier."}
        </p>
        {isNews ? (
          <>
            <button data-action="credits" aria-expanded={credits} onClick={() => setCredits(!credits)}>
              Session credits
            </button>
            {credits && (
              <dl data-check="credits">
                <dt>Recorded at</dt>
                <dd>{noa ? "Copper Mill Studio" : "West Pier"}</dd>
                <dt>Performer</dt>
                <dd>{artist}</dd>
              </dl>
            )}
            <SiteLink to={"releases/" + id}>View {release}</SiteLink>
          </>
        ) : (
          <>
            <h2>Selected recording</h2>
            <SiteLink className="artist-release" to={"listen/" + id}>
              {release} <span>Listen to the excerpts</span>
            </SiteLink>
          </>
        )}
      </div>
    </article>
  );
}
