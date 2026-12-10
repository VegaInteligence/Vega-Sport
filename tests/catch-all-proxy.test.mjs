// The site's catch-all API proxy (app/api/[...path]/route.js) forwards reads only (security port of 10 Dec 2026, audit of
// 23 Nov 2026). Written before the change, when it also exported POST, PUT and DELETE: the read API refuses them
// (backend/api/src/handler.mjs) and its CloudFront distribution allows GET, HEAD and OPTIONS only, but each one still
// woke a function and an upstream request.
//
// Failure modes and expected outcomes:
//  C1 The catch-all answers GET and HEAD; any other method is Next's 405, without an upstream request.
//  C2 Nothing the site sends with another method relies on it: each such sender in the browser's code posts to a route
//     of its own that exports that method. A new sender fails this test until it is added here with its route.
import test from "node:test";
import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { join } from "node:path";
import * as catchAll from "../dashboard/frontend/app/api/[...path]/route.js";

const site = new URL("../dashboard/frontend/", import.meta.url).pathname;

test("C1 the catch-all proxy forwards reads only", () => {
  assert.equal(typeof catchAll.GET, "function");
  assert.equal(typeof catchAll.HEAD, "function");
  for (const method of ["POST", "PUT", "PATCH", "DELETE", "OPTIONS"]) assert.equal(catchAll[method], undefined, method);
});

// The browser's requests with another method, by file: the route each one reaches and that method.
const SENDERS = {
  "src/components/WebVitalsReporter.jsx": [["app/api/vitals/route.js", "POST"]],
  "src/components/PageFeedback.jsx": [["app/api/feedback/route.js", "POST"]],
  "src/services/fantasy-client.js": [["app/api/fantasy/sync/route.js", "POST"], ["app/api/fantasy/resolve/route.js", "POST"]],
  "src/services/account-sync.js": [["app/api/account/[[...path]]/route.js", "POST"], ["app/api/account/[[...path]]/route.js", "PUT"], ["app/api/account/[[...path]]/route.js", "DELETE"]],
};
const SENDING = /method:\s*["'](?:POST|PUT|PATCH|DELETE)["']|\bcall\(\s*["'](?:POST|PUT|PATCH|DELETE)["']|sendBeacon\(/;

async function sources(dir) {
  const out = [];
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...(await sources(path)));
    else if (/\.(m?js|jsx)$/.test(entry.name)) out.push(path);
  }
  return out;
}

test("C2 every request the site sends with another method has a route of its own", async () => {
  // The server's own requests (src/server) go to other services, never through the site's /api.
  const files = (await sources(join(site, "src"))).filter((file) => !file.includes("/src/server/"));
  const senders = [];
  for (const file of files) if (SENDING.test(await readFile(file, "utf8"))) senders.push(file.slice(site.length));
  assert.deepEqual(senders.sort(), Object.keys(SENDERS).sort(), "a new sender: check the route it reaches, then list it here");
  for (const [sender, routes] of Object.entries(SENDERS))
    for (const [route, method] of routes) {
      assert.ok(existsSync(join(site, route)), `${sender}: ${route}`);
      const text = await readFile(join(site, route), "utf8");
      assert.match(text, new RegExp(`export (?:const|async function) ${method}\\b`), `${route} answers ${method}`);
    }
  // The Neon Auth client posts to its own route (src/services/auth-client.js).
  assert.match(await readFile(join(site, "app/api/auth/[...path]/route.js"), "utf8"), /export const POST\b/);
});
