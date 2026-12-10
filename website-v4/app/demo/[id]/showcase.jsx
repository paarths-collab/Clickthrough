"use client";
import { useEffect, useRef } from "react";
import { Store, Museum } from "./store-museum";
import { Records } from "./records";
import { PalettePages } from "./palette-pages";
import { FieldJournal, BrandBook } from "./field-brand";
import { SiteContext } from "./navigation";
import { SiteHeader, SiteFooter } from "./chrome";
import "./studio.css";
import "./publication.css";
import "./chrome.css";
import "./listings.css";
import "./tested.css";
const renderers = {
  formlight: Store,
  "side-a": Records,
  stillroom: Museum,
  "tint-index": PalettePages,
  "ridge-dispatch": FieldJournal,
  "relay-manual": BrandBook,
};
export default function Demo({ site, path = "" }) {
  const root = useRef(null);
  useEffect(() => {
    root.current.dataset.ready = "true";
    const h = root.current.querySelector("h1");
    if (h) document.title = h.textContent + " | " + site.site;
  }, [site, path]);
  const Page = renderers[site.id];
  return (
    <SiteContext.Provider value={{ site, path }}>
      <main ref={root} data-route={path} className={"studio " + site.id}>
        <SiteHeader />
        <Page path={path} />
        <SiteFooter />
      </main>
    </SiteContext.Provider>
  );
}
