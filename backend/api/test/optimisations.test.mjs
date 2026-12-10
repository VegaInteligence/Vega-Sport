// Backend/API optimisations (GH #142, #143, #144, #146, #150, #151, #156, #184), written before the code.
// Failure modes: docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md (PERF-API-BDD).
import { test } from "node:test";
import assert from "node:assert/strict";
import { brotliDecompressSync, gunzipSync } from "node:zlib";
import { readFileSync } from "node:fs";
import { context, get, skip } from "./context.mjs";
import { adapt, edgeCacheControl } from "../../../infra/aws/transport.mjs";
import { createHandler } from "../src/handler.mjs";
import { createLiveHandler } from "../src/live.mjs";
import { resolveEditions } from "../src/publication.mjs";
import { resolveActor } from "../src/routes/actors.mjs";
import { appearanceRecord } from "../src/routes/performance.mjs";

const event = (path = "/api/x", headers = {}) => ({
  version: "2.0",
  rawPath: path,
  rawQueryString: "",
  headers,
  requestContext: { http: { method: "GET" } },
});

test("GH150-a/b: transport negotiates Brotli (q=5) over gzip, falls back per q-values, and beats gzip size", async () => {
  const payload = JSON.stringify({
    items: Array.from({ length: 120 }, (_, i) => ({
      id: `p_${String(i).padStart(6, "0")}`,
      name: `Joueur Exemple ${i}`,
      team: "Olympique de Marseille",
      league: "Ligue 1",
      xg: 0.42,
      passes: 54,
    })),
  });
  const app = adapt(async () => new Response(payload, {
    status: 200,
    headers: { "Content-Type": "application/json; charset=utf-8", ETag: '"tag1"', "Cache-Control": "public, s-maxage=60" },
  }));

  const br = await app(event("/api/test", { "accept-encoding": "gzip, deflate, br" }));
  assert.equal(br.statusCode, 200);
  assert.equal(br.headers["content-encoding"], "br");
  assert.equal(br.isBase64Encoded, true);
  assert.equal(br.headers.etag, 'W/"tag1"');
  assert.match(br.headers.vary, /Accept-Encoding/i);
  const brBuf = Buffer.from(br.body, "base64");
  assert.equal(brotliDecompressSync(brBuf).toString("utf8"), payload);

  const gz = await app(event("/api/test", { "accept-encoding": "gzip, deflate" }));
  assert.equal(gz.headers["content-encoding"], "gzip");
  const gzBuf = Buffer.from(gz.body, "base64");
  assert.equal(gunzipSync(gzBuf).toString("utf8"), payload);
  assert.ok(brBuf.length < gzBuf.length, `expected br (${brBuf.length}) < gzip (${gzBuf.length})`);

  const noBr = await app(event("/api/test", { "accept-encoding": "br;q=0, gzip;q=0.8" }));
  assert.equal(noBr.headers["content-encoding"], "gzip");

  const preferGz = await app(event("/api/test", { "accept-encoding": "br;q=0.5, gzip;q=1.0" }));
  assert.equal(preferGz.headers["content-encoding"], "gzip");

  const identity = await app(event("/api/test", { "accept-encoding": "br;q=0, gzip;q=0" }));
  assert.equal(identity.headers["content-encoding"], undefined);
  assert.equal(identity.isBase64Encoded, false);
  assert.equal(identity.body, payload);
});

test("GH144-a/b: transport measures envelope size without re-stringifying base64 body, package_api minifies", async () => {
  const transportSrc = readFileSync(new URL("../../../infra/aws/transport.mjs", import.meta.url), "utf8");
  assert.doesNotMatch(transportSrc, /JSON\.stringify\(out\)/, "transport must not JSON.stringify the whole out object");

  // Over-limit base64 payload still triggers 502.
  const huge = Buffer.alloc(5 * 1024 * 1024, 0x41); // 5 MB raw -> ~6.67 MB base64 (> 6 MiB limit)
  const app = adapt(async () => new Response(huge, { status: 200, headers: { "Content-Type": "application/octet-stream" } }));
  const over = await app(event("/api/big"));
  assert.equal(over.statusCode, 502);

  const pkgSrc = readFileSync(new URL("../../../infra/aws/package_api.py", import.meta.url), "utf8");
  assert.match(pkgSrc, /--minify-syntax/, "package_api.py should enable --minify-syntax");
  assert.match(pkgSrc, /--minify-whitespace/, "package_api.py should enable --minify-whitespace");
});

test("GH146-a: public non-immutable cached answers carry stale-while-revalidate while live stays bounded", async () => {
  const handle = createHandler({
    read: async (sql) => {
      if (sql.includes("api.publication")) return [{ version: "7", published_at: "2025-09-20T12:00:00Z" }];
      return [];
    },
  });
  const manifest = await handle(new Request("https://api.test/api/dashboard/manifest", { method: "HEAD" }));
  assert.equal(manifest.status, 200);
  // /api/dashboard/manifest has ttl=60 -> default stale-while-revalidate=300.
  assert.match(manifest.headers.get("cache-control"), /stale-while-revalidate=300\b/);
  assert.match(edgeCacheControl(manifest.headers.get("cache-control")), /stale-while-revalidate=300\b/);

  const now = Date.parse("2025-09-20T21:00:00Z");
  const live = createLiveHandler(
    {
      state: async () => ({
        match: "m_live01", revision: 1, status: "in_play", minute: 10, home_score: 1, away_score: 0,
        kickoff_at: "2025-09-20T20:50:00Z", expires_at: now / 1000 + 3600,
      }),
      events: async () => [],
      stats: async () => [],
    },
    { clock: () => now, config: { provider: "replay", exposure: "public" } },
  );
  // /live/config has ttl=60 -> stale-while-revalidate=300; /live/matches/* has ttl=2 -> no SWR.
  const cfg = await live(new Request("https://api.test/live/config"));
  assert.match(cfg.headers.get("cache-control"), /stale-while-revalidate=300\b/);
  const match = await live(new Request("https://api.test/live/matches/m_live01"));
  assert.doesNotMatch(match.headers.get("cache-control"), /stale-while-revalidate/);
});

test("GH151-a & GH156-a: deterministic 404 is briefly cached (60s API, 30s live), other errors remain no-store", async () => {
  const handle = createHandler({ read: async () => [] });
  const notFound = await handle(new Request("https://api.test/api/does-not-exist"));
  assert.equal(notFound.status, 404);
  assert.match(notFound.headers.get("cache-control"), /public.*s-maxage=60\b/);

  // Since the security review (abuse.test.mjs): a refused parameter is kept ten seconds by the edge, by no browser.
  const badParam = await handle(new Request("https://api.test/api/search?q=a&season=bad"));
  assert.equal(badParam.status, 400);
  assert.equal(badParam.headers.get("cache-control"), "public, max-age=0, s-maxage=10, stale-if-error=0");

  const broken = createHandler({ read: async () => { throw new Error("db down"); } });
  const err503 = await broken(new Request("https://api.test/api/health"));
  assert.equal(err503.status, 503);
  assert.equal(err503.headers.get("cache-control"), "no-store");

  const live = createLiveHandler(
    { state: async () => null, events: async () => [], stats: async () => [] },
    { clock: () => Date.now(), config: { provider: "replay", exposure: "public" } },
  );
  const noLive = await live(new Request("https://api.test/live/matches/m_aaaaaa"));
  assert.equal(noLive.status, 404);
  assert.match(noLive.headers.get("cache-control"), /public.*s-maxage=30\b/);
});

test("GH142-a/b/c: resolveEditions and resolveActor cache non-null ids per read handler for 60s and never cache null", async () => {
  let calls = 0;
  let now = 1_000_000;
  const readA = async (sql, params) => {
    calls++;
    if (params[0] === "2099/2100") return [{ season_id: null, ids: [], actor: null }];
    return [{ season_id: 2025, ids: [1, 2], actor: params[2] === "p_missing" ? null : 101 }];
  };
  const readB = async () => {
    calls++;
    return [{ season_id: 2025, ids: [9], actor: 202 }];
  };

  // First call queries DB; second call within 60s hits cache.
  const first = await resolveEditions(readA, { season: "2025/2026", leagueIds: null }, { now: () => now });
  const second = await resolveEditions(readA, { season: "2025/2026", leagueIds: null }, { now: () => now + 10_000 });
  assert.deepEqual(first, { seasonId: 2025, ids: [1, 2] });
  assert.deepEqual(second, first);
  assert.equal(calls, 1, "second resolveEditions within 60s must hit cache");

  // Different read handler never shares cache.
  const other = await resolveEditions(readB, { season: "2025/2026", leagueIds: null }, { now: () => now + 10_000 });
  assert.deepEqual(other, { seasonId: 2025, ids: [9] });
  assert.equal(calls, 2);

  // After 60s TTL expires, re-queries DB.
  await resolveEditions(readA, { season: "2025/2026", leagueIds: null }, { now: () => now + 61_000 });
  assert.equal(calls, 3, "expired entry must re-query");

  // Null seasonId is never cached.
  await resolveEditions(readA, { season: "2099/2100", leagueIds: null }, { now: () => now });
  await resolveEditions(readA, { season: "2099/2100", leagueIds: null }, { now: () => now + 100 });
  assert.equal(calls, 5, "null seasonId must never be cached");

  // resolveActor caches non-null actor and skips null actor.
  const beforeActor = calls;
  const a1 = await resolveActor(readA, "player", { season: "2025/2026", leagueIds: null }, "p_aaaab1", { now: () => now + 61_000 });
  const a2 = await resolveActor(readA, "player", { season: "2025/2026", leagueIds: null }, "p_aaaab1", { now: () => now + 62_000 });
  assert.deepEqual(a1, { seasonId: 2025, ids: [1, 2], actorId: 101 });
  assert.deepEqual(a2, a1);
  assert.equal(calls - beforeActor, 1, "second resolveActor within 60s must hit cache");

  const beforeNull = calls;
  await resolveActor(readA, "player", { season: "2025/2026", leagueIds: null }, "p_missing", { now: () => now + 62_000 });
  await resolveActor(readA, "player", { season: "2025/2026", leagueIds: null }, "p_missing", { now: () => now + 62_100 });
  assert.equal(calls - beforeNull, 2, "null actorId must never be cached");
});

test("GH143-a: actor appearances omit null sparse metrics while preserving structural keys", () => {
  const sample = {
    appearance_id: "m_aaaaa1:p_aaaab1",
    player_key: "p_aaaab1",
    team_key: "t_aaaaa1",
    match_key: "m_aaaaa1",
    league_id: "l_3FJFUl",
    date: "2025-09-01",
    player_name: "Élie Durand",
    image_url: null,
    position_number: 91,
    minutes: 90,
    goals: 2,
    assists: null,
    saves: null,
    xgot_faced: null,
    starter: true,
  };
  const compact = appearanceRecord(sample, { omitNulls: true });
  assert.equal(compact.id, "m_aaaaa1:p_aaaab1");
  assert.equal(compact.minutes, 90);
  assert.equal(compact.goals, 2);
  assert.equal(compact.imageUrl, null, "structural keys remain present");
  assert.equal("assists" in compact, false, "null sparse metric keys omitted in compact mode");
  assert.equal("saves" in compact, false);
  assert.equal("xgotFaced" in compact, false);

  const full = appearanceRecord(sample);
  assert.equal(full.assists, null, "default mode preserves explicit null for /api/read/performance");
});

test("GH184-a: presence and discipline pin season_id via idScopeWhere for partition pruning", { skip }, async () => {
  const seen = [];
  const handle = createHandler({
    read: (sql, params) => (seen.push(sql), context.reader.read(sql, params)),
    mediaBase: "https://media.test/",
    clock: () => context.now,
  });
  const p = await handle(new Request("https://api.test/api/read/presence?season=2025/2026&leagues=all&player=p_aaaab1&matches=m_aaaaa1"));
  assert.equal(p.status, 200);
  const d = await handle(new Request("https://api.test/api/read/discipline?season=2025/2026&leagues=all&player=p_aaaab1&matches=m_aaaaa1"));
  assert.equal(d.status, 200);
  const presenceMain = seen.find((s) => s.includes("api.player_presence"));
  const disciplineMain = seen.find((s) => s.includes("api.player_cards"));
  assert.match(presenceMain, /a\.season_id=\$\d+::smallint/, "presence query must bind a.season_id::smallint");
  assert.match(disciplineMain, /a\.season_id=\$\d+::smallint/, "discipline query must bind a.season_id::smallint");
});
