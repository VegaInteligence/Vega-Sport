// What a stranger's junk requests cost the read API (security review of 23 November 2026, ported on 10 December
// 2026). No database: the handler is given a reader that records what it is asked.
//
// Failure modes these tests pin, and what is expected:
// - a `generation` that can never be a publication (a leading zero, more than a bigint) was read anyway: the whole read
//   then a 409, or a 503 once the fence's bigint cast failed, and each such value was one more entry of the
//   distribution's cache -> refused (400) before any query on every route that takes one; a canonical value up to
//   9223372036854775807 is read (whether it is the current publication is the base's to say);
// - /api/fixtures?q=… without a league, a season or two clubs searched every fixture of the base under the 8 s timeout
//   -> refused (400) before any query, HEAD and revalidations included; the site's searches (always a season) and the
//   lists without text are read as before; a search by text runs with a 3 s statement timeout (db.mjs,
//   PLANNER_SETTINGS), a list without text as before (one statement, the session's 8 s);
// - the manifest answered the current publication whatever `v` it was sent, each value one more cache entry and one
//   more MANIFEST_SQL -> the distribution drops `v` on that path (edge-logs.test.mjs runs the function); here, what that
//   rests on: the manifest's answer does not depend on `v`;
// - junk parameters reached the function at every request -> a 400 of the API's own validation says the distribution
//   may answer it again ten seconds (s-maxage=10; CloudFront keeps a 400 only when the origin says so), the browser
//   not at all, and nothing longer while the function fails (stale-if-error=0, where transport.mjs would add a day);
// - an error the same request may soon not get, kept -> 409 (a newer publication), 413, 401 (the ops key), 405 and
//   503 are kept by no one; a 404 keeps its minute (s-maxage=60, unchanged); the live "no state yet" 404 is never kept
//   by a browser (max-age=0) and at most 2 s by the distribution (the live/* behaviour's MaxTTL caps what it says).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { adapt } from "../../../infra/aws/transport.mjs";
import { createHandler } from "../src/handler.mjs";
import { ApiError, errorResponse } from "../src/http.mjs";
import { createLiveHandler } from "../src/live.mjs";
import { PLANNER_SETTINGS } from "../src/db.mjs";

const KEPT = "public, max-age=0, s-maxage=10, stale-if-error=0";

/** A handler whose reader records each statement with its values and options. */
function counting(answer = () => []) {
  const calls = [];
  const read = async (sql, values = [], options = {}) => {
    calls.push({ sql, values, options });
    return answer(sql, values, options);
  };
  return { calls, handle: createHandler({ read, opsKey: "k".repeat(32) }) };
}
const get = (handle, path, init) => handle(new Request("https://api.test" + path, init));
const lambdaEvent = (path, query = "", method = "GET") => ({
  version: "2.0", rawPath: path, rawQueryString: query, headers: {}, requestContext: { http: { method } },
});

// Every route that takes `generation`, with what it needs besides: the refusal comes first, whatever follows.
const PINNED = [
  "/api/read/clubs?season=2025/2026",
  "/api/read/players?season=2025/2026",
  "/api/read/home?season=2025/2026",
  "/api/read/home-favourites?season=2025/2026&personalTeams=t_aaaaa1",
  "/api/read/home-local?season=2025/2026&country=FRA",
  "/api/read/player?season=2025/2026&player=p_aaaaa1",
  "/api/read/club?season=2025/2026&team=t_aaaaa1",
  "/api/read/league?season=2025/2026&league=l_3FJFUl&detail=summary",
  "/api/read/discipline?season=2025/2026&player=p_aaaaa1&matches=m_aaaaa1",
  "/api/read/presence?season=2025/2026&player=p_aaaaa1&matches=m_aaaaa1",
  "/api/read/performance?season=2025/2026&appearance=m_aaaaa1:p_aaaaa1",
  "/api/clubs/europe?season=2025/2026",
  "/api/clubs/europe/summary?season=2025/2026",
  "/api/clubs/europe/matches?season=2025/2026&league=l_3FJFUl",
  "/api/fixtures/season?league=l_3FJFUl&season=2025/2026",
];

test("a generation that can never be a publication is refused before any query, on every route that takes one", async () => {
  const { calls, handle } = counting();
  const never = ["007", "0042", "00", "09223372036854775807", "9223372036854775808", "99999999999999999999", "-1", "+1", "1e3", "1.0", " 1", ""];
  for (const path of PINNED)
    for (const generation of never) {
      const response = await get(handle, `${path}&generation=${encodeURIComponent(generation)}`);
      assert.equal(response.status, 400, `${path} generation=${JSON.stringify(generation)}`);
      assert.equal((await response.json()).error.code, "INVALID_PARAMETER", path);
    }
  assert.equal(calls.length, 0, "no statement");
});

test("a canonical generation, the largest bigint included, is read: the base says whether it is the current one", async () => {
  for (const path of PINNED)
    for (const generation of ["0", "7", "1234567890123456789", "9223372036854775807"]) {
      const { calls, handle } = counting();
      const response = await get(handle, `${path}&generation=${generation}`);
      assert.notEqual(response.status, 400, `${path} generation=${generation}`);
      assert.ok(calls.length > 0, `${path} generation=${generation}: read`);
    }
});

const PAGE = [{ version: "7", published_at: null, forecast_ver: "", rows: [] }];

test("a text search of the fixtures needs a league, a season or two clubs: refused before any query", async () => {
  const { calls, handle } = counting(() => PAGE);
  for (const query of ["q=zz", "q=zz&status=played", "q=zz&order=desc&limit=30", "q=zz&from=2025-01-01&to=2025-12-31"])
    for (const init of [{}, { method: "HEAD" }, { headers: { "If-None-Match": 'W/"x"' } }]) {
      const response = await get(handle, `/api/fixtures?${query}`, init);
      assert.equal(response.status, 400, `${query} ${JSON.stringify(init)}`);
    }
  assert.equal(calls.length, 0, "no statement");
  // What the site sends with a search (match-pages.js, calendar-week.js: always a season), and the other scopes.
  for (const query of [
    "season=2025/2026&status=played&order=desc&limit=30&q=lyon",
    "season=2025/2026&status=all&from=2025-09-07&to=2025-09-14&limit=50&leagues=l_3FJFUl,l_4WFCIZ&q=lyon",
    "seasons=2024/2025,2025/2026&q=lyon",
    "league=l_3FJFUl&q=lyon",
    "leagues=l_3FJFUl,l_4WFCIZ&q=lyon",
    "teams=t_aaaaa1,t_aaaaa2&q=lyon",
  ]) {
    calls.length = 0;
    const response = await get(handle, `/api/fixtures?${query}`);
    assert.equal(response.status, 200, query);
    assert.equal(calls.length, 1, query);
  }
  // No text: every list reads as before, with a scope or none.
  for (const query of ["status=played", "from=2025-09-07&to=2025-09-14", "season=2025/2026"])
    assert.equal((await get(handle, `/api/fixtures?${query}`)).status, 200, query);
});

test("a text search of the fixtures runs under the short statement timeout, a list without text does not", async () => {
  assert.equal(PLANNER_SETTINGS.searchTimeout, "statement_timeout = 3000");
  const { calls, handle } = counting(() => PAGE);
  for (const query of ["season=2025/2026&q=lyon", "season=2025/2026", "league=l_3FJFUl&q=Lyon&status=played&order=desc", "teams=t_aaaaa1,t_aaaaa2"])
    assert.equal((await get(handle, `/api/fixtures?${query}`)).status, 200, query);
  assert.deepEqual(calls.map((c) => c.options?.plan ?? []), [["searchTimeout"], [], ["searchTimeout"], []]);
});

test("the manifest answers the current publication whatever `v` is (what the distribution's dropping it rests on)", async () => {
  const row = {
    version: "7", published_at: new Date("2026-12-10T00:00:00Z"), model_ver: "1:1",
    editions: [], competitions: [], countries: [], inplay_model: null,
  };
  const { calls, handle } = counting(() => [row]);
  const bodies = new Set();
  for (const query of ["", "?v=7", "?v=20261210", "?v=anything"]) {
    const response = await get(handle, "/api/dashboard/manifest" + query);
    assert.equal(response.status, 200, query);
    bodies.add(await response.text());
  }
  assert.equal(bodies.size, 1, "one answer");
  assert.equal(calls.length, 4);
});

test("a refused parameter may be kept ten seconds by the distribution, never by the browser", async () => {
  const { calls, handle } = counting();
  for (const [path, init] of [
    ["/api/health?junk=1"],
    ["/api/health?junk=1", { method: "HEAD" }],
    ["/api/read/clubs?season=bad"],
    ["/api/fixtures?limit=0"],
  ]) {
    const response = await get(handle, path, init);
    assert.equal(response.status, 400, path);
    for (const name of ["cache-control", "cdn-cache-control", "vercel-cdn-cache-control"])
      assert.equal(response.headers.get(name), KEPT, `${path} ${name}`);
  }
  assert.equal(calls.length, 0);
  // What the distribution is told, through the function's transport: the same, without the twins it removes, and no
  // day of stale-if-error added (the answer names its own).
  const lambda = adapt(handle);
  for (const method of ["GET", "HEAD"]) {
    const out = await lambda(lambdaEvent("/api/health", "junk=1", method));
    assert.equal(out.statusCode, 400);
    assert.equal(out.headers["cache-control"], KEPT);
    assert.equal(out.headers["cdn-cache-control"], undefined);
  }
  // A refusal that depends on time or state says so (ttl 0) and is kept by no one.
  const unkept = errorResponse(new Request("https://api.test/api/x"), new ApiError(400, "Plus tard.", undefined, { ttl: 0 }));
  assert.equal(unkept.status, 400);
  assert.equal(unkept.headers.get("cache-control"), "no-store");
});

test("a newer publication, a season too large, the ops key's refusal, a wrong method and an unavailable base are kept by no one", async () => {
  const noStore = (response, status, what) => {
    assert.equal(response.status, status, what);
    for (const name of ["cache-control", "cdn-cache-control", "vercel-cdn-cache-control"]) assert.equal(response.headers.get(name), "no-store", `${what} ${name}`);
  };
  // 409: a page of an older publication; the same request succeeds once the site has read its manifest again.
  const changed = counting(() => [{ generation: "8", published_at: null }]);
  noStore(await get(changed.handle, "/api/read/clubs?season=2025/2026&generation=7", { headers: { "If-None-Match": 'W/"x"' } }), 409, "409");
  // 413: a season of more than 1 000 fixtures.
  const large = counting(() => [{ version: "7", published_at: null, forecast_ver: "", rows: Array.from({ length: 1001 }, () => ({})) }]);
  noStore(await get(large.handle, "/api/fixtures/season?league=l_3FJFUl&season=2025/2026"), 413, "413");
  // 401: the status page's key, missing or wrong.
  const { handle } = counting();
  noStore(await get(handle, "/api/ops/status"), 401, "401");
  noStore(await get(handle, "/api/ops/status", { headers: { "X-Vega-Ops-Key": "x".repeat(32) } }), 401, "401 wrong key");
  // 405, and 503: no publication, a failing base.
  noStore(await get(handle, "/api/health", { method: "POST" }), 405, "405");
  noStore(await get(handle, "/api/dashboard/manifest"), 503, "503 no publication");
  const failing = createHandler({ read: async () => { throw Object.assign(new Error("boom"), { code: "57014", severity: "ERROR" }); } });
  noStore(await get(failing, "/api/health"), 503, "503 base");
});

const TEMPLATE = readFileSync(new URL("../../../infra/aws/api.yaml", import.meta.url), "utf8");
/** MinTTL, DefaultTTL and MaxTTL of a cache policy of the template. */
const ttls = (name) => {
  const block = new RegExp(`\\n  ${name}:\\n    Type: AWS::CloudFront::CachePolicy\\n((?:    .*\\n)+)`).exec(TEMPLATE);
  assert.ok(block, name);
  return ["MinTTL", "DefaultTTL", "MaxTTL"].map((k) => Number(new RegExp(`\\n        ${k}: (\\d+)\\n`).exec("\n" + block[1])[1]));
};

test("a 404 keeps its minute; the live 'no state yet' 404 is never kept by a browser and 2 s at most by the distribution", async () => {
  const { handle } = counting();
  const unknown = await get(handle, "/api/nothing-here");
  assert.equal(unknown.status, 404);
  assert.equal(unknown.headers.get("cache-control"), "public, max-age=0, s-maxage=60, must-revalidate");
  // The live function: the state of a match about to start may appear at any moment (useLiveMatch.js reads it again
  // on the first realtime message).
  const live = createLiveHandler(
    { state: async () => null, events: async () => [], stats: async () => [] },
    { config: { provider: "replay", exposure: "public" } },
  );
  const none = await live(new Request("https://api.test/live/matches/m_aaaaa1"));
  assert.equal(none.status, 404);
  assert.match(none.headers.get("cache-control"), /^public, max-age=0, /, "never kept by a browser");
  // AWS: an error's max-age or s-maxage "cannot be greater than the Maximum TTL value set for the cache behavior";
  // live/* takes LiveCache, MaxTTL 2 (test_api_cache_behaviors.py keeps the behaviour on it).
  assert.deepEqual(ttls("LiveCache"), [0, 2, 2]);
  assert.match(TEMPLATE, /- PathPattern: live\/\*\n(?: {12}.*\n)*? {12}CachePolicyId: !Ref LiveCache\n/);
});
