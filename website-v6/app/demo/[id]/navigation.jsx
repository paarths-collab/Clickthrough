import { createContext, useContext, useEffect, useState } from "react";
export const SiteContext = createContext(null);

export function SiteLink({ to = "", children, ...props }) {
  const { site } = useContext(SiteContext);
  return (
    <a href={site.source + (to ? "/" + to : "")} data-to={to} {...props}>
      {children}
    </a>
  );
}
export function useShelf(key, initial) {
  const { site } = useContext(SiteContext);
  const [value, setValue] = useState(initial);
  function storageKey() {
    return ["clickthrough", site.id, window.name || "visitor", key].join("/");
  }
  useEffect(() => {
    function load() {
      try {
        const raw = sessionStorage.getItem(storageKey());
        if (raw !== null) setValue(JSON.parse(raw));
      } catch {}
    }
    load();
    // Other components on the page (the header bag count, for example) read
    // the same shelf, so a save anywhere refreshes every reader.
    const sync = (event) => event.detail === storageKey() && load();
    window.addEventListener("clickthrough-shelf", sync);
    return () => window.removeEventListener("clickthrough-shelf", sync);
  }, [site.id, key]);
  function save(next) {
    sessionStorage.setItem(storageKey(), JSON.stringify(next));
    setValue(next);
    window.dispatchEvent(new CustomEvent("clickthrough-shelf", { detail: storageKey() }));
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

// The bug a visitor shipped into this page, from `?bug=<id>` in its URL.
// Read after mount so the server render and first client render agree.
export function useBug() {
  const [bug, setBug] = useState(null);
  useEffect(() => setBug(new URLSearchParams(window.location.search).get("bug")), []);
  return bug;
}
