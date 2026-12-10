import { useState } from "react";
import { SiteLink, PictureLink, SectionTitle, useShelf } from "./navigation";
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
        <div className="shop-pair">
          <PictureLink to="bundles/travel" img="kit" title="The travel set" meta="$48" />
          <div>
            <h2>Find your fit</h2>
            <p>Compare the three tip sizes included with every pair.</p>
            <SiteLink to="fit">Open the fit guide</SiteLink>
          </div>
        </div>
      </>
    );
  if (path === "shop" || path === "bundles")
    return (
      <section className="store-sheet">
        <SectionTitle title={path === "shop" ? "Shop earplugs" : "Bundles"} />
        <div className="shop-pair">
          {path === "shop" && (
            <PictureLink to="shop/form-01" img="earplugs" title="Form 01" meta="$32 / three colors" />
          )}
          <PictureLink to="bundles/travel" img="kit" title="Travel set" meta="$48 / earplugs and case" />
        </div>
      </section>
    );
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
  if (path === "collection" || path === "exhibitions")
    return (
      <section className="museum-sheet">
        <SectionTitle title={path === "collection" ? "The collection" : "Exhibitions"} />
        <div className="museum-listing">
          <PictureLink
            to={path === "collection" ? "collection/poppies" : "exhibitions/room-in-bloom"}
            img={path === "collection" ? "painting" : "museum"}
            title={path === "collection" ? "Poppies in a striped jug" : "Room in Bloom"}
            meta={path === "collection" ? "Adèle Martel, 1894" : "East gallery"}
          />
          <div>
            <h2>{path === "collection" ? "Paintings" : "On view"}</h2>
            <p>
              {path === "collection"
                ? "Look closely at the paint surface, compare dimensions and read each object's acquisition record."
                : "A pitcher, a cut stem and a patch of bare canvas. Three stops trace the making of a flower painting."}
            </p>
          </div>
        </div>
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
