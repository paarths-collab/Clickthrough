import { notFound } from "next/navigation";
import { sites } from "../../../../sites";
import { pages } from "../../../../site-pages";
import Demo from "../showcase";

export const generateStaticParams = () =>
  Object.entries(pages).flatMap(([id, paths]) => paths.map((path) => ({ id, trail: path.split("/") })));
export default async function Interior({ params }) {
  const { id, trail } = await params;
  const site = sites.find((s) => s.id === id),
    path = trail.join("/");
  if (!site || !pages[id].includes(path)) notFound();
  return <Demo site={site} path={path} />;
}
