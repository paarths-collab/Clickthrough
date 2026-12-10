import live from "../../../../../capture/shared-site.cjs";
import { sites } from "../../../../../sites.js";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
const key = Symbol.for("clickthrough.originalDemoSessions");
const headers = { "Cache-Control": "no-store" };
const json = (data, status = 200) => Response.json(data, { status, headers });
async function handle(request, context) {
  const { id, path = [] } = await context.params;
  const url = new URL(request.url);
  const host = request.headers.get("host") || "";
  if (!/^(localhost|127\.0\.0\.1|\[::1\])(?::\d+)?$/.test(host) ||
      (request.headers.get("origin") && request.headers.get("origin") !== url.protocol + "//" + host) ||
      request.headers.get("sec-fetch-site") === "cross-site") return json({ error: "Open the local wall" }, 403);
  if (!sites.some(run => run.id === id)) return json({ error: "Unknown website" }, 404);
  const sessions = globalThis[key] ??= new Map();
  if (!sessions.has(id)) sessions.set(id, live.createSharedSite(sites.find(run => run.id === id), url.protocol + "//" + host));
  const runner = sessions.get(id);
  if (request.method === "POST") {
    if (path.length) return json({ error: "Invalid route" }, 405);
    if ([...sessions.values()].filter(session => session.read().status === "running").length >= 3 && runner.read().status !== "running") return json({ error: "Three websites are testing. Try again when one finishes." }, 429);
    return json(runner.start(), 202);
  }
  if (!path.length) return json(runner.read());
  if (path.length === 2 && path[0] === "frame" && path[1] === "shared" && url.searchParams.get("batch") === runner.read().startedAt) {
    const bytes = runner.image(url.searchParams.get("v"));
    if (bytes) return new Response(bytes, { headers: { ...headers, "Content-Type": "image/jpeg" } });
  }
  return json({ error: "Frame unavailable" }, 404);
}
export const GET = handle;
export const POST = handle;
