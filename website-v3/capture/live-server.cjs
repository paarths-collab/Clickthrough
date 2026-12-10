const http = require("node:http");
const fs = require("node:fs");
const path = require("node:path");
const { pipeline } = require("node:stream/promises");
const { createLiveSessions } = require("./live-session.cjs");

const root = path.resolve(__dirname, "..");
const mime = {
  ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
  ".js": "text/javascript; charset=utf-8", ".json": "application/json",
  ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
  ".svg": "image/svg+xml", ".ico": "image/x-icon", ".mp4": "video/mp4", ".webm": "video/webm",
  ".woff2": "font/woff2", ".woff": "font/woff",
};
function json(res, code, body) {
  res.writeHead(code, { "Content-Type": "application/json", "Cache-Control": "no-store" });
  res.end(JSON.stringify(body));
}
function jpeg(req, res, bytes) {
  res.writeHead(200, { "Content-Type": "image/jpeg", "Content-Length": bytes.length, "Cache-Control": "no-store" });
  res.end(req.method === "HEAD" ? undefined : bytes);
}
function readRange(header, size) {
  const parts = /^bytes=(\d*)-(\d*)$/.exec(header);
  if (!parts || (!parts[1] && !parts[2]) || !size) return null;
  const start = parts[1] ? Number(parts[1]) : Math.max(0, size - Number(parts[2]));
  const end = parts[1] && parts[2] ? Math.min(size - 1, Number(parts[2])) : size - 1;
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start > end) return null;
  return { start, end };
}
async function serveFile(req, res, pathname) {
  const publicPath = pathname === "/" ? "/index.html" : pathname;
  const ext = path.extname(publicPath).toLowerCase();
  if (!mime[ext] || publicPath.startsWith("/capture/") || publicPath.split("/").some((part) => part.startsWith("."))) {
    return json(res, 404, { error: "File not found" });
  }
  const file = await fs.promises.realpath(path.join(root, publicPath));
  if (!file.startsWith(root + path.sep)) return json(res, 404, { error: "File not found" });
  const stat = await fs.promises.stat(file);
  if (!stat.isFile()) return json(res, 404, { error: "File not found" });

  const headers = { "Content-Type": mime[ext], "Accept-Ranges": "bytes", "Cache-Control": "no-cache" };
  let range;
  if (req.headers.range) {
    range = readRange(req.headers.range, stat.size);
    if (!range) {
      res.writeHead(416, { "Content-Range": "bytes */" + stat.size });
      return res.end();
    }
    headers["Content-Range"] = "bytes " + range.start + "-" + range.end + "/" + stat.size;
  }
  headers["Content-Length"] = range ? range.end - range.start + 1 : stat.size;
  res.writeHead(range ? 206 : 200, headers);
  if (req.method === "HEAD") return res.end();
  await pipeline(fs.createReadStream(file, range), res);
}

function createLiveServer() {
  const sessions = createLiveSessions();
  async function handle(req, res) {
    const port = req.socket.localPort;
    const host = req.headers.host?.toLowerCase();
    const validHost = ["localhost", "127.0.0.1"].some((name) =>
      host === name + ":" + port || (port === 80 && host === name));
    if (!validHost) return json(res, 403, { error: "Use the local server address." });
    const url = new URL(req.url, "http://" + host);
    const pathname = decodeURIComponent(url.pathname);
    const foreignOrigin = (req.headers.origin && req.headers.origin !== "http://" + host) ||
      ["cross-site", "same-site"].includes(req.headers["sec-fetch-site"]);
    if (pathname.includes("\0") || pathname.includes("\\")) return json(res, 400, { error: "Invalid path" });
    res.setHeader("X-Content-Type-Options", "nosniff");
    if (pathname === "/api/live") {
      if (req.method === "GET") return json(res, 200, sessions.read());
      if (req.method === "POST") {
        if (foreignOrigin) {
          return json(res, 403, { error: "Start tests from this local wall." });
        }
        // The batch is configured on the server. The POST accepts no targets or options.
        if (url.search || req.headers["transfer-encoding"] || Number(req.headers["content-length"] || 0) !== 0) {
          return json(res, 400, { error: "Send an empty POST to start the three configured tests." });
        }
        return json(res, 202, sessions.start());
      }
      res.setHeader("Allow", "GET, POST");
      return json(res, 405, { error: "Method not allowed" });
    }
    if (req.method !== "GET" && req.method !== "HEAD") {
      res.setHeader("Allow", "GET, HEAD");
      return json(res, 405, { error: "Method not allowed" });
    }
    if (pathname.startsWith("/api/live/frame/")) {
      const id = pathname.slice("/api/live/frame/".length);
      const bytes = sessions.image(id);
      if (!bytes || (url.searchParams.has("batch") && url.searchParams.get("batch") !== sessions.read().startedAt)) {
        return json(res, 404, { error: "Frame unavailable" });
      }
      return jpeg(req, res, bytes);
    }
    if (pathname.startsWith("/api/live/replay/")) {
      if (foreignOrigin) return json(res, 403, { error: "Open replays from this local wall." });
      const match = /^\/api\/live\/replay\/([a-z0-9-]+)(?:\/([1-9]\d*))?$/.exec(pathname);
      const batches = url.searchParams.getAll("batch");
      if (!match || batches.length !== 1) return json(res, 404, { error: "Replay unavailable" });
      const result = sessions.replay(match[1], batches[0], match[2] === undefined ? undefined : Number(match[2]));
      if (result.code === 409) return json(res, 409, { error: "The agent is still running." });
      if (result.code !== 200) return json(res, 404, { error: "Replay unavailable" });
      if (result.bytes) return jpeg(req, res, result.bytes);
      return json(res, 200, result.manifest);
    }
    return serveFile(req, res, pathname);
  }
  const server = http.createServer((req, res) => {
    handle(req, res).catch((error) => {
      if (res.headersSent || res.destroyed) return res.destroy();
      if (error.code === "ENOENT" || error.code === "ENOTDIR") return json(res, 404, { error: "File not found" });
      if (error instanceof URIError || error instanceof TypeError) return json(res, 400, { error: "Invalid request" });
      json(res, 500, { error: "Could not serve this request" });
    });
  });
  return {
    listen(port) {
      return new Promise((resolve, reject) => {
        server.once("error", reject);
        server.listen(port, "127.0.0.1", () => {
          server.removeListener("error", reject);
          resolve(server.address());
        });
      });
    },
    async close() {
      const closed = new Promise((resolve) => server.close(resolve));
      server.closeAllConnections();
      await Promise.all([closed, sessions.stop()]);
    },
  };
}

if (require.main === module) {
  const port = Number(process.argv[2] || 8000);
  if (!Number.isInteger(port) || port < 0 || port > 65535) throw Error("Pass a valid local port.");
  const app = createLiveServer();
  app.listen(port).then(({ port: chosen }) => {
    console.log("Clickthrough wall is ready at http://127.0.0.1:" + chosen);
    process.once("SIGINT", () => app.close());
    process.once("SIGTERM", () => app.close());
  }).catch((error) => {
    console.error(error.message);
    process.exitCode = 1;
  });
}
module.exports = { createLiveServer };
