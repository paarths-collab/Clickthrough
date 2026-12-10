import { useContext, useState } from "react";
import { sections } from "../../../site-pages";
import { SiteContext, SiteLink, useShelf } from "./navigation";

// Every website has its own masthead and footer. They share only the section
// list in site-pages.js, so a link here always reaches a real interior page.

function Sections({ className, label }) {
  const { site, path } = useContext(SiteContext);
  return (
    <nav className={className} aria-label={label || site.site + " navigation"}>
      {sections[site.id].map(([to, name]) => (
        <SiteLink key={to} to={to} aria-current={path.split("/")[0] === to ? "page" : undefined}>
          {name}
        </SiteLink>
      ))}
    </nav>
  );
}

function FormlightHeader() {
  const [bag] = useShelf("bag", {});
  const count = Object.values(bag).reduce((n, q) => n + q, 0);
  return (
    <>
      <div className="shop-strip">Complimentary delivery on orders over $50</div>
      <header className="publication-nav fl-head">
        <SiteLink className="publication-word">formlight</SiteLink>
        <Sections />
        <SiteLink to="bag" className="nav-bag" aria-label={"Bag, " + count + " items"}>
          Bag <span className="fl-count">{count}</span>
        </SiteLink>
      </header>
    </>
  );
}

function FormlightFooter() {
  const [email, setEmail] = useState(""),
    [joined, setJoined] = useState("");
  return (
    <footer className="fl-foot">
      <form
        className="fl-news"
        onSubmit={(event) => {
          event.preventDefault();
          setJoined(email.trim());
        }}
      >
        <h2>Restock notes</h2>
        <p>One email when a color comes back. Nothing else.</p>
        {joined ? (
          <p className="fl-joined" role="status">
            {joined} will hear about the next restock.
          </p>
        ) : (
          <div className="fl-field">
            <input
              type="email"
              required
              aria-label="Email address"
              placeholder="Email address"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
            <button type="submit">Sign up</button>
          </div>
        )}
      </form>
      <nav aria-label="Shop">
        <h3>Shop</h3>
        <SiteLink to="shop/form-01">Form 01</SiteLink>
        <SiteLink to="bundles/travel">Travel set</SiteLink>
        <SiteLink to="bundles">Bundles</SiteLink>
      </nav>
      <nav aria-label="Help">
        <h3>Help</h3>
        <SiteLink to="fit">Fit guide</SiteLink>
        <SiteLink to="fit/size-guide">Tip sizes</SiteLink>
        <SiteLink to="bag">Your bag</SiteLink>
      </nav>
      <p className="fl-legal">Formlight reusable earplugs. Filters tuned for music, work and sleep.</p>
    </footer>
  );
}

function SideAHeader() {
  return (
    <header className="publication-nav sa-head">
      <SiteLink className="publication-word">SIDE A</SiteLink>
      <Sections />
    </header>
  );
}

function SideAFooter() {
  return (
    <footer className="sa-foot">
      <SiteLink className="sa-foot-word">SIDE A PRESS</SiteLink>
      <div>
        <p>An independent label for cello, tape and field recordings. Pressed in runs of 500.</p>
        <Sections label="Side A Press sections" />
        <SiteLink to="listen/soft-signal">Listening room</SiteLink>
      </div>
    </footer>
  );
}

function StillroomHeader() {
  return (
    <>
      <div className="sr-util">
        <span>Open today 10:00–17:30</span>
        <SiteLink to="visit/plan">Plan your visit</SiteLink>
      </div>
      <header className="publication-nav sr-head">
        <SiteLink className="publication-word">Stillroom Museum</SiteLink>
        <Sections />
      </header>
    </>
  );
}

function StillroomFooter() {
  return (
    <footer className="sr-foot">
      <div>
        <h2>Stillroom Museum</h2>
        <p>Enter through the south courtyard. All galleries are on the ground floor.</p>
      </div>
      <dl>
        <dt>Tuesday–Sunday</dt>
        <dd>10:00–17:30</dd>
        <dt>Monday</dt>
        <dd>Closed</dd>
      </dl>
      <nav aria-label="Explore Stillroom">
        <SiteLink to="collection/poppies">Poppies in a striped jug</SiteLink>
        <SiteLink to="exhibitions/room-in-bloom">Room in Bloom</SiteLink>
        <SiteLink to="exhibitions/gallery-guide">Gallery guide</SiteLink>
        <SiteLink to="visit/itinerary">Your itinerary</SiteLink>
      </nav>
    </footer>
  );
}

function TintHeader() {
  const [saved] = useShelf("library", []);
  return (
    <header className="publication-nav ti-head">
      <SiteLink className="publication-word">
        <span className="ti-mark" aria-hidden="true">
          <i />
          <i />
          <i />
          <i />
        </span>
        Tint Index
      </SiteLink>
      <Sections />
      <SiteLink to="collections/saved" className="ti-saved">
        Saved <span>{saved.length}</span>
      </SiteLink>
    </header>
  );
}

function TintFooter() {
  return (
    <footer className="publication-foot ti-foot">
      <p>Four colors per palette, picked by hand and checked on screen and paper.</p>
      <Sections label="Tint Index sections" />
    </footer>
  );
}

function RidgeHeader() {
  return (
    <header className="rd-head">
      <div className="rd-issue">
        <span>Field edition 14</span>
        <span>North Atlantic</span>
        <span>Autumn 2026</span>
      </div>
      <SiteLink className="publication-word">RIDGE × DISPATCH</SiteLink>
      <Sections />
    </header>
  );
}

function RidgeFooter() {
  return (
    <footer className="rd-foot">
      <p>
        Ridge Dispatch reports on the people and places behind island power. Edition 14 was surveyed
        on foot between the shore station and the wind ridge.
      </p>
      <Sections label="Ridge Dispatch sections" />
    </footer>
  );
}

function RelayHeader() {
  return (
    <header className="publication-nav rl-head">
      <SiteLink className="publication-word relay-word">
        <i />
        Relay
      </SiteLink>
      <Sections />
      <SiteLink to="assets/signature" className="rl-get">
        Get the signature
      </SiteLink>
    </header>
  );
}

function RelayFooter() {
  return (
    <footer className="publication-foot rl-foot">
      <p>
        Relay brand resources. <span>Reviewed November 2026.</span>
      </p>
      <Sections label="Relay sections" />
    </footer>
  );
}

const chrome = {
  formlight: [FormlightHeader, FormlightFooter],
  "side-a": [SideAHeader, SideAFooter],
  stillroom: [StillroomHeader, StillroomFooter],
  "tint-index": [TintHeader, TintFooter],
  "ridge-dispatch": [RidgeHeader, RidgeFooter],
  "relay-manual": [RelayHeader, RelayFooter],
};

export function SiteHeader() {
  const { site } = useContext(SiteContext);
  const Header = chrome[site.id][0];
  return <Header />;
}
export function SiteFooter() {
  const { site } = useContext(SiteContext);
  const Footer = chrome[site.id][1];
  return <Footer />;
}
