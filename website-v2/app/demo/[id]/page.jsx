import { notFound } from "next/navigation";
import { sites } from "../../../sites";
import Demo from "./showcase";
export const generateStaticParams = () => sites.map(({ id }) => ({ id }));
export default async function DemoPage({ params }) {
  const { id } = await params;
  const demo = sites.find((item) => item.id === id);
  if (!demo) notFound();
  return <Demo site={demo} />;
}
