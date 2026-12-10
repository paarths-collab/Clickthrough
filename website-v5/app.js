import { sites, defaultSite } from "./sites.js";
import { createFallback } from "./fallback.js";

export function mountWall() {
  const controller = new AbortController();
  const { signal } = controller;
  const $ = id => document.getElementById(id);
  const canvas = $("wall"), links = $("wall-links"), cover = $("wall-fallback");
  const initialPosters = cover.innerHTML;
  const legacy = location.hash.match(/^#run\/(.+)$/);
  if (legacy) {
    const site = sites.find(run => run.id === legacy[1] || run.legacy === legacy[1]) || defaultSite;
    location.replace("/test/" + site.id);
    return () => controller.abort();
  }
  let fallback;
  function select(site) {
    location.assign("/test/" + site.id);
  }
  links.replaceChildren(...sites.map(site => {
    const link = document.createElement("a");
    link.href = "/test/" + site.id;
    link.textContent = site.site;
    return link;
  }));
  function showFallback() {
    if (fallback || signal.aborted) return;
    canvas.hidden = links.hidden = true;
    $("preview-motion").hidden = true;
    cover.hidden = false;
    cover.dataset.ready = "";
    cover.replaceChildren();
    fallback = createFallback(cover, sites, select, sites);
  }
  async function startGallery() {
    try {
      const { createGallery } = await import("./gallery.js");
      if (signal.aborted) return;
      const gallery = await createGallery(canvas, sites, select, showFallback, () => {
        if (fallback || signal.aborted) return;
        canvas.setAttribute("data-painted", "");
        cover.hidden = true;
      }, signal);
      if (signal.aborted) return;
      if (gallery.setRuns(sites)) gallery.setVisible(true);
      else showFallback();
    } catch (error) {
      if (signal.aborted) return;
      console.warn("Using the poster wall.", error);
      showFallback();
    }
  }
  void startGallery();
  return () => {
    controller.abort();
    canvas.removeAttribute("data-painted");
    canvas.hidden = links.hidden = cover.hidden = false;
    links.replaceChildren();
    cover.innerHTML = initialPosters;
  };
}
