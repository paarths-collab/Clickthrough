import { createContext, useContext, useEffect, useState } from "react";
import { sections } from "../../../site-pages";
export const SiteContext = createContext(null);

export function SiteLink({ to = "", children, ...props }) {
  const { site } = useContext(SiteContext);
  return (
    <a href={site.source + (to ? "/" + to : "")} data-to={to} {...props}>
      {children}
    </a>
  );
}
export function SiteHeader() {
  const { site, path } = useContext(SiteContext);
  const words = {
    formlight: "formlight",
    "side-a": "SIDE A",
    stillroom: "Stillroom Museum",
    "tint-index": "Tint Index",
    "ridge-dispatch": "RIDGE × DISPATCH",
    "relay-manual": "Relay",
  };
  return (
    <>
      {site.id === "formlight" && (
        <div className="shop-strip">Complimentary delivery on orders over $50</div>
      )}
      <header className="publication-nav">
        <SiteLink className="publication-word">{words[site.id]}</SiteLink>
        <nav aria-label={site.site + " navigation"}>
          {sections[site.id].map(([to, label]) => (
            <SiteLink key={to} to={to} aria-current={path.split("/")[0] === to ? "page" : undefined}>
              {label}
            </SiteLink>
          ))}
        </nav>
        {site.id === "formlight" && (
          <SiteLink to="bag" className="nav-bag">
            Bag
          </SiteLink>
        )}
      </header>
    </>
  );
}
export function SiteFooter() {
  const { site } = useContext(SiteContext);
  return (
    <footer className="publication-foot">
      <SiteLink>{site.site}</SiteLink>
      <nav>
        {sections[site.id].map(([to, name]) => (
          <SiteLink to={to} key={to}>
            {name}
          </SiteLink>
        ))}
      </nav>
    </footer>
  );
}
export function useShelf(key, initial) {
  const { site } = useContext(SiteContext);
  const [value, setValue] = useState(initial);
  function storageKey() {
    return ["clickthrough", site.id, window.name || "visitor", key].join("/");
  }
  useEffect(() => {
    try {
      const raw = sessionStorage.getItem(storageKey());
      if (raw !== null) setValue(JSON.parse(raw));
    } catch {}
  }, [site.id, key]);
  function save(next) {
    sessionStorage.setItem(storageKey(), JSON.stringify(next));
    setValue(next);
  }
  return [value, save];
}
export function SectionTitle({ title, children }) {
  return (
    <header className="section-title">
      <h1>{title}</h1>
      {children && <p>{children}</p>}
    </header>
  );
}
export function PictureLink({ to, img, title, meta, art }) {
  return (
    <SiteLink to={to} className="picture-link">
      {img ? (
        <img src={"/studio/" + img + ".webp"} alt="" />
      ) : (
        <div className={"cover " + art}>
          <i />
          <strong>{title}</strong>
        </div>
      )}
      <small>{meta}</small>
      <strong>{title}</strong>
    </SiteLink>
  );
}
