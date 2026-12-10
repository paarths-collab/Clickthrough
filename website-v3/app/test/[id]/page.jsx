import { notFound, redirect } from "next/navigation";
import { sites, defaultSite } from "../../../sites";
import SiteSession from "./site-session";
export default async function TestPage({ params }) {
  const { id } = await params;
  const site = sites.find(item => item.id === id);
  if (site) return <SiteSession run={site} />;
  const legacy = sites.find(item => item.legacy === id);
  if (legacy || ["fluid", "froggy", "silk", "rhythm", "ai-quests", "hexgl"].includes(id)) {
    redirect("/test/" + (legacy || defaultSite).id);
  }
  notFound();
}
