import { useState } from "react";
import { SiteLink, SectionTitle, useShelf } from "./navigation";
import { Formlight, Stillroom } from "./editions";

function Bag() {
  const [lines, save] = useShelf("bag", {});
  const subtotal = Object.entries(lines).reduce(
    (n, [label, q]) => n + q * (label === "Travel set" ? 48 : 32),
    0,
  );
  return (
    <section className="store-sheet">
      <SectionTitle title="Your bag" />
      {Object.keys(lines).length ? (
        <>
          <div className="bag-lines">
            {Object.entries(lines).map(([label, q]) => (
              <div key={label}>
                <img src={"/studio/" + (label === "Travel set" ? "kit" : "earplugs") + ".webp"} alt="" />
                <strong>{label}</strong>
                <span>
                  {q} × ${label === "Travel set" ? 48 : 32}
                </span>
                <button
                  onClick={() => {
                    const next = { ...lines };
                    delete next[label];
                    save(next);
                  }}
                >
                  Remove
                </button>
              </div>
            ))}
          </div>
          <p className="bag-total">
            Subtotal <b data-check="subtotal">${subtotal}</b>
          </p>
        </>
      ) : (
        <p>Your bag is empty.</p>
      )}
      <SiteLink to="shop">Continue shopping</SiteLink>
    </section>
  );
}

function TravelSet() {
  const [lines, save] = useShelf("bag", {}),
    [quantity, setQuantity] = useState(1);
  return (
    <section className="retail-detail">
      <img src="/studio/kit.webp" alt="Tangerine earplugs in their open travel case" />
      <article>
        <SiteLink to="bundles">Bundles</SiteLink>
        <h1>Travel set</h1>
        <p>Form 01 in Tangerine with a hard-shell case, a short carry strap and three pairs of tips.</p>
        <strong>$48 per set</strong>
        <div className="quantity">
          <button
            aria-label="Decrease quantity"
            disabled={quantity === 1}
            onClick={() => setQuantity(quantity - 1)}
          >
            −
          </button>
          <output>{quantity}</output>
          <button
            data-action="more"
            aria-label="Increase quantity"
            onClick={() => setQuantity(quantity + 1)}
          >
            +
          </button>
        </div>
        <button
          className="buy-solid"
          data-action="add"
          onClick={() => save({ ...lines, "Travel set": (lines["Travel set"] || 0) + quantity })}
        >
          Add to bag <b data-check="price">${quantity * 48}</b>
        </button>
        {lines["Travel set"] > 0 && (
          <p data-check="added">
            {lines["Travel set"]} travel sets in your bag. <SiteLink to="bag">View bag</SiteLink>
          </p>
        )}
      </article>
    </section>
  );
}
const finishTones = [
  ["Ultramarine", "#344bbb", 0],
  ["Tangerine", "#ff8043", 145],
  ["Jade", "#82b89b", 263],
];
function FinishCard() {
  const [finish, setFinish] = useState(0);
  const [name, , tone] = finishTones[finish];
  return (
    <article className="fl-product">
      <SiteLink to="shop/form-01" className="fl-shot">
        <img
          src="/studio/earplugs.webp"
          alt={"Form 01 in " + name}
          style={{ filter: "hue-rotate(" + tone + "deg)" }}
        />
        <span className="fl-badge">Most chosen</span>
      </SiteLink>
      <div className="fl-product-line">
        <SiteLink to="shop/form-01">
          <h2>Form 01</h2>
        </SiteLink>
        <b>$32</b>
      </div>
      <p>
        One pair, three tip sizes. <span data-finish-name>{name}</span>
      </p>
      <div className="fl-swatches" role="group" aria-label="Preview a core color">
        {finishTones.map(([label, dot], i) => (
          <button
            key={label}
            aria-label={label}
            aria-pressed={i === finish}
            style={{ "--dot": dot }}
            onClick={() => setFinish(i)}
          />
        ))}
      </div>
    </article>
  );
}
function SetCard() {
  return (
    <article className="fl-product">
      <SiteLink to="bundles/travel" className="fl-shot">
        <img src="/studio/kit.webp" alt="Tangerine earplugs in their open travel case" />
      </SiteLink>
      <div className="fl-product-line">
        <SiteLink to="bundles/travel">
          <h2>Travel set</h2>
        </SiteLink>
        <b>$48</b>
      </div>
      <p>Form 01 in Tangerine with a hard-shell case and carry strap.</p>
    </article>
  );
}
const uses = [
  ["Concerts", "Takes about 17 dB off a loud room and keeps voices and melody clear."],
  ["Open-plan work", "The medium tip seals best for long days at a desk."],
  ["Sleep", "Low-profile filters sit flush when you lie on your side."],
];
function ShopFloor({ bundles = false }) {
  const [kind, setKind] = useState(bundles ? "Sets" : "All");
  const show = (k) => kind === "All" || kind === k;
  return (
    <section className="store-sheet fl-shop">
      <header className="fl-shop-head">
        <h1>{bundles ? "Bundles" : "Shop earplugs"}</h1>
        <div className="fl-filter" role="group" aria-label="Product type">
          {["All", "Earplugs", "Sets"].map((k) => (
            <button key={k} aria-pressed={kind === k} onClick={() => setKind(k)}>
              {k}
            </button>
          ))}
        </div>
      </header>
      <div className="fl-grid">
        {show("Earplugs") && <FinishCard />}
        {show("Sets") && <SetCard />}
        <aside className="fl-fit-note">
          <h2>Not sure about size?</h2>
          <p>Every pair ships with small, medium and large tips. You can wear a different size in each ear.</p>
          <SiteLink to="fit/size-guide">Compare tip sizes</SiteLink>
        </aside>
      </div>
      <section className="fl-uses" aria-labelledby="uses-title">
        <h2 id="uses-title">Where people wear Form 01</h2>
        <dl>
          {uses.map(([where, note]) => (
            <div key={where}>
              <dt>{where}</dt>
              <dd>{note}</dd>
            </div>
          ))}
        </dl>
      </section>
    </section>
  );
}
export function Store({ path }) {
  const [fit, setFit] = useState("");
  if (path === "bag") return <Bag />;
  if (path === "shop/form-01") return <Formlight />;
  if (path === "bundles/travel") return <TravelSet />;
  if (!path)
    return (
      <>
        <section className="shop-campaign">
          <div>
            <h1>Form 01</h1>
            <p>Reusable acoustic filters in translucent blue.</p>
            <SiteLink to="shop">Shop earplugs</SiteLink>
          </div>
          <img src="/studio/earplugs.webp" alt="Two ultramarine earplugs" />
        </section>
        <section className="fl-colors" aria-labelledby="colors-title">
          <h2 id="colors-title">Three core colors</h2>
          <div>
            {finishTones.map(([name, , tone]) => (
              <SiteLink key={name} to="shop/form-01">
                <img src="/studio/earplugs.webp" alt="" style={{ filter: "hue-rotate(" + tone + "deg)" }} />
                <span>{name}</span>
              </SiteLink>
            ))}
          </div>
        </section>
        <section className="fl-home-row">
          <SiteLink to="bundles/travel" className="fl-shot">
            <img src="/studio/kit.webp" alt="Tangerine earplugs in their open travel case" />
          </SiteLink>
          <div>
            <h2>The travel set</h2>
            <p>Form 01 in Tangerine, a hard-shell case and a short carry strap. $48.</p>
            <SiteLink to="bundles/travel">View the set</SiteLink>
            <h2>Find your fit</h2>
            <p>Small, medium and large tips come with every pair.</p>
            <SiteLink to="fit">Open the fit guide</SiteLink>
          </div>
        </section>
      </>
    );
  if (path === "shop" || path === "bundles") return <ShopFloor bundles={path === "bundles"} />;
  if (path === "fit")
    return (
      <section className="retail-detail">
        <img
          src="/studio/earplugs.webp"
          className="tip-crop"
          alt="Close view of the silicone ear tips"
        />
        <article>
          <h1>Fit guide</h1>
          <p>
            The tip should rest comfortably without pressure. The box includes small, medium and large
            tips, and you can use a different size in each ear.
          </p>
          <SiteLink className="buy-solid" to="fit/size-guide">
            Compare tip sizes
          </SiteLink>
        </article>
      </section>
    );
  return (
    <section className="store-sheet fitting">
      <SectionTitle title="Tip sizes">Choose a tip to see its outside diameter.</SectionTitle>
      <div className="tip-ruler">
        {["Small", "Medium", "Large"].map((s, i) => (
          <button data-action={"tip-" + s} key={s} aria-pressed={fit === s} onClick={() => setFit(s)}>
            <i style={{ width: 55 + i * 15, height: 55 + i * 15 }} />
            {s}
          </button>
        ))}
      </div>
      {fit && (
        <p className="fit-result" data-check="fit">
          {fit} tip, {{ Small: 9, Medium: 11, Large: 13 }[fit]} mm diameter
        </p>
      )}
      <SiteLink to="shop/form-01">View Form 01</SiteLink>
    </section>
  );
}

function VisitPlanner({ saved = false }) {
  const [plan, save] = useShelf("visit", null),
    [time, setTime] = useState("10:00"),
    [people, setPeople] = useState(1);
  return (
    <section className="visit-spread">
      <img src="/studio/museum.webp" alt="Sunlight in the permanent collection gallery" />
      <article>
        <h1>{saved ? "Your itinerary" : "Plan a visit"}</h1>
        {saved ? (
          <>
            {plan ? (
              <p data-check="itinerary">
                {plan.people} {plan.people === 1 ? "visitor" : "visitors"} at {plan.time}, South entrance
              </p>
            ) : (
              <p>Your itinerary is empty.</p>
            )}
            <SiteLink to="visit/plan">Edit visit</SiteLink>
          </>
        ) : (
          <>
            <h2>Arrival time</h2>
            <div className="plain-options">
              {["10:00", "12:30", "15:00"].map((t) => (
                <button
                  data-action={"time-" + t}
                  aria-pressed={t === time}
                  key={t}
                  onClick={() => setTime(t)}
                >
                  {t}
                </button>
              ))}
            </div>
            <h2>Visitors</h2>
            <div className="quantity">
              <button disabled={people === 1} onClick={() => setPeople(people - 1)}>
                −
              </button>
              <output data-check="visitors">{people}</output>
              <button data-action="guest" aria-label="Add visitor" onClick={() => setPeople(people + 1)}>
                +
              </button>
            </div>
            <SiteLink to="visit/itinerary" className="museum-cta" onClick={() => save({ time, people })}>
              Save itinerary
            </SiteLink>
            <p className="fine-print">Saved in this browser. Admission is separate.</p>
          </>
        )}
      </article>
    </section>
  );
}
export function Museum({ path }) {
  const [stop, setStop] = useState(0);
  if (path === "collection/poppies") return <Stillroom />;
  if (path === "visit/plan" || path === "visit/itinerary")
    return <VisitPlanner saved={path.endsWith("itinerary")} />;
  if (!path)
    return (
      <>
        <section className="museum-front">
          <img src="/studio/painting.webp" alt="Poppies, daisies and a striped jug" />
          <div>
            <h1>Room in Bloom</h1>
            <p>Still lifes from the permanent collection</p>
            <SiteLink to="exhibitions/room-in-bloom">Explore the exhibition</SiteLink>
          </div>
        </section>
        <div className="museum-index">
          <SiteLink to="collection">The collection</SiteLink>
          <SiteLink to="visit/plan">Plan your visit</SiteLink>
        </div>
      </>
    );
  if (path === "collection")
    return (
      <section className="sr-sheet">
        <header className="sr-sheet-head">
          <h1>The collection</h1>
          <p>
            Paintings, drawings and household objects made between 1850 and 1910, given to the town by
            the Maris family in 1962.
          </p>
        </header>
        <article className="sr-highlight">
          <SiteLink to="collection/poppies">
            <img src="/studio/painting.webp" alt="Poppies, daisies and a striped jug" />
          </SiteLink>
          <div>
            <small>Collection highlight</small>
            <h2>
              <SiteLink to="collection/poppies">Poppies in a striped jug</SiteLink>
            </h2>
            <p>Adèle Martel, 1894</p>
            <dl>
              <dt>Object number</dt>
              <dd>SM 62.014</dd>
              <dt>Medium</dt>
              <dd>Oil on linen</dd>
              <dt>Size</dt>
              <dd>61 × 76 cm</dd>
              <dt>Location</dt>
              <dd>East gallery</dd>
            </dl>
            <SiteLink className="museum-cta" to="collection/poppies">
              Look closely
            </SiteLink>
          </div>
        </article>
        <section className="sr-ways" aria-labelledby="ways-title">
          <h2 id="ways-title">Ways into the collection</h2>
          <SiteLink to="exhibitions/gallery-guide">
            <strong>Gallery guide</strong>
            <span>Three stops inside the painting: the pitcher, the petals and the bare ground.</span>
          </SiteLink>
          <SiteLink to="exhibitions/room-in-bloom">
            <strong>Room in Bloom</strong>
            <span>Still lifes from the permanent collection, on view in the east gallery.</span>
          </SiteLink>
          <SiteLink to="visit/plan">
            <strong>Plan your visit</strong>
            <span>Pick an arrival time and party size, then keep the itinerary on your phone.</span>
          </SiteLink>
        </section>
      </section>
    );
  if (path === "exhibitions")
    return (
      <section className="sr-sheet">
        <header className="sr-sheet-head">
          <h1>Exhibitions</h1>
        </header>
        <article className="sr-highlight sr-now">
          <SiteLink to="exhibitions/room-in-bloom">
            <img src="/studio/museum.webp" alt="Sunlight in the east gallery" />
          </SiteLink>
          <div>
            <small>Now on view</small>
            <h2>
              <SiteLink to="exhibitions/room-in-bloom">Room in Bloom</SiteLink>
            </h2>
            <p>4 October 2026 – 1 March 2027</p>
            <dl>
              <dt>Where</dt>
              <dd>East gallery, ground floor</dd>
              <dt>Tickets</dt>
              <dd>Included with admission</dd>
            </dl>
            <SiteLink className="museum-cta" to="exhibitions/gallery-guide">
              Read the gallery guide
            </SiteLink>
          </div>
        </article>
        <section className="sr-ways" aria-labelledby="also-title">
          <h2 id="also-title">Also on view</h2>
          <SiteLink to="collection">
            <strong>The permanent collection</strong>
            <span>Paintings and household objects from the Maris gift, rehung each spring.</span>
          </SiteLink>
        </section>
      </section>
    );
  if (path === "exhibitions/gallery-guide")
    return (
      <section className="guide-spread">
        <div className={"guide-crop crop-" + stop}>
          <img src="/studio/painting.webp" alt="Detail from Martel's still life" />
        </div>
        <article>
          <SiteLink to="exhibitions/room-in-bloom">Room in Bloom</SiteLink>
          <h1>Gallery guide</h1>
          <div className="plain-options">
            {["The pitcher", "The petals", "The ground"].map((s, i) => (
              <button
                key={s}
                data-action={"stop-" + i}
                aria-pressed={stop === i}
                onClick={() => setStop(i)}
              >
                {s}
              </button>
            ))}
          </div>
          <p data-check="guide">
            {
              [
                "Cobalt stripes curve around the body of the jug.",
                "Vermilion petals were added over dry ochre paint.",
                "Exposed linen appears between the stems.",
              ][stop]
            }
          </p>
        </article>
      </section>
    );
  const visit = path === "visit";
  return (
    <section className="visit-spread">
      <img
        src={"/studio/" + (visit ? "museum" : "painting") + ".webp"}
        alt={visit ? "The east gallery" : "Flowers from the exhibition"}
      />
      <article>
        <h1>{visit ? "Visit Stillroom" : "Room in Bloom"}</h1>
        <p>
          {visit
            ? "Enter through the south courtyard. The east gallery and collection rooms are on the ground floor."
            : "A close look at Adèle Martel's flower paintings, from the vessel to the last layer of pigment."}
        </p>
        <dl>
          <dt>{visit ? "Open" : "Gallery"}</dt>
          <dd>{visit ? "Tuesday–Sunday, 10:00–17:30" : "East gallery, ground floor"}</dd>
        </dl>
        <SiteLink className="museum-cta" to={visit ? "visit/plan" : "exhibitions/gallery-guide"}>
          {visit ? "Plan your visit" : "Read the gallery guide"}
        </SiteLink>
      </article>
    </section>
  );
}
