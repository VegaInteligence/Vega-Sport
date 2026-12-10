// A forwarder in front of the read API for local E2E runs: the site's server reads the API through it
// (ORION_API_ORIGIN=<this>), and it records each read (method, path, query, whether the edge key came with it).
// GET /__reads?since=N answers the reads recorded from the Nth on. Not for production use.
//   node tests/e2e/support/api-recorder.mjs <port> [upstream, default the public API]
import { createServer } from "node:http";

const [port = "3472", upstream = "https://dngp6kh9jx2bl.cloudfront.net"] = process.argv.slice(2);
const reads = [];
const FORWARDED = ["accept", "if-none-match", "x-vega-edge-key"];
const RETURNED = ["content-type", "cache-control", "etag", "location", "retry-after", "x-data-source"];

createServer(async (req, res) => {
  const url = new URL(req.url, "http://recorder.local");
  if (url.pathname === "/__reads") {
    res.writeHead(200, { "content-type": "application/json", "cache-control": "no-store" });
    res.end(JSON.stringify(reads.slice(Number(url.searchParams.get("since") || 0))));
    return;
  }
  const entry = { at: Date.now(), method: req.method, path: url.pathname, query: url.search, edgeKey: Boolean(req.headers["x-vega-edge-key"]) };
  reads.push(entry);
  try {
    const headers = Object.fromEntries(FORWARDED.filter((key) => req.headers[key]).map((key) => [key, req.headers[key]]));
    const answer = await fetch(upstream + url.pathname + url.search, { method: req.method, headers, redirect: "manual", signal: AbortSignal.timeout(30_000) });
    entry.status = answer.status;
    const returned = Object.fromEntries(RETURNED.filter((key) => answer.headers.has(key)).map((key) => [key, answer.headers.get(key)]));
    res.writeHead(answer.status, returned);
    res.end(req.method === "HEAD" ? undefined : Buffer.from(await answer.arrayBuffer()));
  } catch (error) {
    entry.status = 502;
    res.writeHead(502, { "content-type": "text/plain" });
    res.end(String(error?.message || error));
  }
}).listen(Number(port), "127.0.0.1", () => console.log(`api-recorder http://127.0.0.1:${port} -> ${upstream}`));
