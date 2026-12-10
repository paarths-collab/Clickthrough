import { useState } from "react";
import { SiteLink, PictureLink, SectionTitle } from "./navigation";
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
  const [filter, setFilter] = useState("All");
  const matches = releases.filter((r) => filter === "All" || r.type === filter);
  return (
    <section className="label-archive">
      <SectionTitle title="Release archive" />
      <div className="archive-filters">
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
      <div className="release-shelves" data-check="releases">
        {matches.map((r) => (
          <PictureLink
            key={r.name}
            to={"releases/" + slug(r.name)}
            art={r.art}
            meta={r.artist + " / " + r.type}
            title={r.name}
          />
        ))}
      </div>
    </section>
  );
}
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
          <dt>Format</dt>
          <dd>{r.type}</dd>
          <dt>Label</dt>
          <dd>Side A Press</dd>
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
  if (path === "news" || path === "artists") {
    const news = path === "news";
    return (
      <section className="label-archive">
        <SectionTitle title={news ? "Label news" : "Artists"} />
        <div className="record-index">
          <PictureLink
            to={news ? "news/soft-signal" : "artists/noa-vale"}
            img={news ? "studio" : "artist"}
            meta={news ? "In the studio" : "Cello and tape"}
            title={news ? "The Soft Signal sessions" : "Noa Vale"}
          />
          <PictureLink
            to={news ? "news/coast-lines" : "artists/low-shore"}
            img="coast"
            meta={news ? "Release notes" : "Field recordings"}
            title={news ? "Recording Coast Lines" : "Low Shore"}
          />
        </div>
      </section>
    );
  }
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
