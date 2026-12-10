// The report's reads of the API (src/server/report-data.js, apiGet) and the catch-all proxy's (src/server/bun-proxy.js)
// share one limiter: four reads in flight per process (security port of 10 Dec 2026). Written before the change: the
// report read with a bare fetch, beside the limiter, its edge key exempting it from the API's per-address limit.
//
// Failure modes and expected outcomes (the network replaced by a fetch that answers when told to):
//  L1 With the proxy's four reads in flight, a report's read waits; the first permit the proxy frees goes to it.
//  L2 Twelve report reads at once: four in flight at most, all answered.
//  L3 The report's read keeps its edge key and its timeout's signal through the limiter.
import test, { after, before } from "node:test";
import assert from "node:assert/strict";
import { apiGet } from "../dashboard/frontend/src/server/report-data.js";
import { proxy } from "../dashboard/frontend/src/server/bun-proxy.js";

const EDGE_KEY = "permits-test-edge-key-0123456789abcdef";
const saved = {};
before(() => {
  for (const key of ["ORION_API_ORIGIN", "NEXT_PUBLIC_API_ORIGIN", "VEGA_API_EDGE_KEY"]) saved[key] = process.env[key];
  process.env.ORION_API_ORIGIN = "http://api.test";
  delete process.env.NEXT_PUBLIC_API_ORIGIN;
  process.env.VEGA_API_EDGE_KEY = EDGE_KEY;
});
after(() => {
  for (const [key, value] of Object.entries(saved)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
});

/** The network, replaced: each request waits in `waiting` until answered. */
async function withNetwork(work) {
  const realFetch = globalThis.fetch;
  const waiting = [];
  globalThis.fetch = (url, options) => new Promise((resolve) => waiting.push({ url: String(url), options, resolve }));
  const ok = () => new Response("{}", { status: 200, headers: { "content-type": "application/json" } });
  const answer = (w) => w.resolve(ok());
  try {
    return await work({ waiting, answer });
  } finally {
    for (const w of waiting.splice(0)) answer(w);
    globalThis.fetch = realFetch;
  }
}
const tick = () => new Promise((resolve) => setTimeout(resolve, 20));

test("L1 the report's reads and the proxy's share four upstream permits per process", () =>
  withNetwork(async ({ waiting, answer }) => {
    const held = Array.from({ length: 4 }, (_, i) => proxy(new Request(`https://site.test/api/teams/t_aaaaa${i}`)));
    await tick();
    assert.equal(waiting.length, 4, "the proxy holds four reads in flight");
    const report = apiGet("/api/players/p_aaaaa1");
    await tick();
    assert.equal(waiting.length, 4, "the report's read waits for a permit");
    answer(waiting.shift());
    await held[0];
    await tick();
    assert.equal(waiting.length, 4, "a permit freed by the proxy goes to the report's read");
    assert.ok(waiting.some((w) => w.url.endsWith("/api/players/p_aaaaa1")));
    for (const w of waiting.splice(0)) answer(w);
    await Promise.all([...held, report]);
  }));

test("L2 twelve report reads at once: four in flight at most, all answered", () =>
  withNetwork(async ({ waiting, answer }) => {
    let answered = 0;
    const reads = Array.from({ length: 12 }, (_, i) => apiGet(`/api/players/p_aaaa${String(i).padStart(2, "0")}`).then((body) => (answered++, body)));
    for (let round = 0; round < 3; round++) {
      await tick();
      assert.equal(waiting.length, 4, `round ${round}: four in flight`);
      for (const w of waiting.splice(0)) answer(w);
    }
    assert.deepEqual(await Promise.all(reads), Array(12).fill({}));
    assert.equal(answered, 12);
  }));

test("L3 the report's read keeps its edge key and a timeout through the limiter", () =>
  withNetwork(async ({ waiting, answer }) => {
    const read = apiGet("/api/teams/t_aaaaa1", { season: "2026/2027" });
    await tick();
    const [request] = waiting;
    assert.equal(request.url, "http://api.test/api/teams/t_aaaaa1?season=2026%2F2027");
    assert.equal(request.options.method, "GET");
    assert.equal(new Headers(request.options.headers).get("x-vega-edge-key"), EDGE_KEY);
    assert.ok(request.options.signal instanceof AbortSignal);
    answer(waiting.shift());
    assert.deepEqual(await read, {});
  }));
