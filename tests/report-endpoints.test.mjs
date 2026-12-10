// The report routes (/api/rapport and /api/rapport/image) against invented ids, seasons and parameters (security
// port of 10 Dec 2026, from the audit of 23 Nov 2026). Written before the change. Seen in production on 10 Dec:
// /api/rapport?id=p_<invented> answered 200 with an empty « Joueur » report the CDN kept, and &junk=1 or
// season=1901/1902 made a new miss each time, five reads of the API each, all of them exempt from the API's
// per-address limit (the site's edge key).
//
// Failure modes and expected outcomes (a local fake of the API records every read):
//  Q1 A parameter the site does not send, one given twice, out of the site's order or spelled otherwise (another
//     encoding of the same value): 400 before any read.
//  Q2 An image's n other than 1 to 6 as the site writes it (01, 1.0, 7), a language other than the site's eight
//     codes (FR, fr-FR, xx): 400 before any read.
//  E1 An invented player, club or match: 404, kept a minute by the CDN, after the one cheap read of the entity
//     (/api/players/{id}, /api/teams/{id}, /api/matches/{id}, which the API answers 404); none of the heavy reads.
//  S1 A season the site does not publish (absent from the manifest) or a malformed one: 404 before any read of the
//     entity; the manifest itself is read once for many requests. An empty one is not written by the site (Q1).
//  R1 A real player, club and match, the current season and a published past one: 200, the same report as the
//     builders make of the same reads, public ten minutes; the heavy reads start once the entity is known.
//  R2 Every read keeps the site's edge key (the API's WAF exempts the server's few shared addresses with it).
//  I1 The image route: Q1, Q2, E1 and S1 before any drawing; a real report's image is drawn in the language its
//     address names, public.
//  P1 The report page reads the report at the address services/reports.js writes, which the route accepts.
// Elsewhere: the reads' permits (report-upstream-permits.test.mjs), an image's language (report-image-language.test.mjs).
import test, { after, before } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { once } from "node:events";
import { readFileSync } from "node:fs";
import path from "node:path";
import { root } from "./support/render-component.mjs";
import { compileImageRoute } from "./support/report-image-route.mjs";
// Namespaces: before the change some exports are missing, and each test fails on its own.
import * as reportData from "../dashboard/frontend/src/server/report-data.js";
import * as reports from "../dashboard/frontend/src/services/reports.js";
import { GET as reportRoute } from "../dashboard/frontend/app/api/rapport/route.js";

const { buildClubReport, buildMatchReport, buildPlayerReport, currentSeason } = reportData;
const EDGE_KEY = "report-test-edge-key-0123456789abcdef";
const REAL = { player: "p_real01", club: "t_real01", match: "m_real01" };
const SEASONS = ["2026/2027", "2025/2026", "2024/2025"];
const CURRENT = currentSeason(new Date());
const PAST = SEASONS.find((s) => s !== CURRENT);

// The API's answers, as production gives them: an invented id's entity read is 404, its season reads 200 and empty.
const PLAYER_READ = {
  data: {
    matches: [{ id: "m_aaaaa1", date: "2026-11-07", home: { id: REAL.club, name: "Real Club", score: 2 }, away: { id: "t_other1", name: "Other", score: 1 } }],
    appearances: [{ playerId: REAL.player, matchId: "m_aaaaa1", teamId: REAL.club, team: "Real Club", league: "Liga", minutes: 90, grade: 71, gradeZ: 1.1, goals: 1 }],
  },
};
const CLUB_READ = {
  data: {
    teams: [{ id: REAL.club, name: "Real Club", country: "ESP" }],
    matches: [{ id: "m_aaaaa1", status: "finished", date: "2026-11-07", home: { id: REAL.club, name: "Real Club", score: 2 }, away: { id: "t_other1", name: "Other", score: 1 } }],
    fixtures: [],
    competitions: [],
    appearances: [{ playerId: REAL.player, teamId: REAL.club, name: "Real Player", minutes: 90, gradeZ: 1.1, goals: 1 }],
  },
};
const ENTITY = {
  [`/api/players/${REAL.player}`]: { data: { id: REAL.player, name: "Real Player", country_code: "ESP" } },
  [`/api/teams/${REAL.club}`]: { data: { id: REAL.club, name: "Real Club", country_code: "ESP" } },
  [`/api/matches/${REAL.match}`]: {
    data: { id: REAL.match, date: "2026-11-07", status: "finished", home_team: { id: REAL.club, name: "Real Club" }, away_team: { id: "t_other1", name: "Other" }, score_home: 2, score_away: 1 },
  },
};
function answer(pathname) {
  if (pathname === "/api/dashboard/manifest") return { defaultSeason: SEASONS[0], seasons: SEASONS.map((id) => ({ id, chunks: [] })) };
  if (pathname in ENTITY) return ENTITY[pathname];
  if (/^\/api\/(players|teams|matches)\/[^/]+$/.test(pathname)) return null;
  if (pathname === "/api/read/player") return PLAYER_READ;
  if (pathname === "/api/read/club") return CLUB_READ;
  if (pathname === "/api/rankings/level/player") return { player: { score: 70.5, rank: 12, position: "FW", blocks: {} } };
  if (pathname === "/api/rankings/power") return { rows: [{ teamId: REAL.club, rank: 3, score: 80.2, elo: 1800, eloChange: 4 }] };
  if (pathname === `/api/matches/${REAL.match}/stats`) return { data: { periods: [{ period: "All", groups: [{ items: [{ key: "expected_goals", home: "1.20", away: "0.40" }] }] }] } };
  if (pathname === "/api/rankings/match") return { grades: [{ playerId: REAL.player, teamId: REAL.club, name: "Real Player", grade: 71 }] };
  if (pathname === "/api/forecasts/live") return { points: [{ minute: 0, home: 0.5, draw: 0.3, away: 0.2 }], events: [] };
  return null;
}

// The fake API: every read recorded (path, query, edge key, when), an entity's answer sent after 25 ms.
const reads = [];
const ENTITY_DELAY_MS = 25;
let server, origin;
const saved = {};
before(async () => {
  server = createServer(async (req, res) => {
    const url = new URL(req.url, "http://api.test");
    const entry = { path: url.pathname, query: url.search, edgeKey: req.headers["x-vega-edge-key"] ?? null, at: performance.now() };
    reads.push(entry);
    const body = answer(url.pathname);
    const entity = /^\/api\/(players|teams|matches)\/[^/]+$/.test(url.pathname);
    if (entity) await new Promise((resolve) => setTimeout(resolve, ENTITY_DELAY_MS));
    entry.answeredAt = performance.now();
    if (body == null) {
      res.writeHead(404, { "content-type": "application/json", "cache-control": "public, s-maxage=60" });
      res.end(JSON.stringify({ error: { message: "Donnée indisponible." } }));
      return;
    }
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify(body));
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  origin = `http://127.0.0.1:${server.address().port}`;
  for (const key of ["ORION_API_ORIGIN", "NEXT_PUBLIC_API_ORIGIN", "VEGA_API_EDGE_KEY"]) saved[key] = process.env[key];
  process.env.ORION_API_ORIGIN = origin;
  delete process.env.NEXT_PUBLIC_API_ORIGIN;
  process.env.VEGA_API_EDGE_KEY = EDGE_KEY;
});
after(async () => {
  for (const [key, value] of Object.entries(saved)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  server?.closeAllConnections?.();
  if (server?.listening) await new Promise((resolve) => server.close(resolve));
});

const SITE = "https://site.test";
/** The reads one call makes, the manifest's apart (it is read once for many requests: S1). */
async function recorded(work) {
  const start = reads.length;
  const result = await work();
  const made = reads.slice(start);
  return { result, made, paths: made.map((r) => r.path).filter((p) => p !== "/api/dashboard/manifest"), manifest: made.filter((r) => r.path === "/api/dashboard/manifest").length };
}
const callReport = (query, headers = {}) => recorded(() => reportRoute(new Request(`${SITE}/api/rapport${query}`, { headers })));

// The image route as Next runs it: its drawing, fonts and portraits stubbed; its report reads real.
const imageRoute = await compileImageRoute();
async function callImage(query, headers = {}) {
  const before = imageRoute.drawn.length;
  const out = await recorded(() => imageRoute.GET(new Request(`${SITE}/api/rapport/image${query}`, { headers })));
  return { ...out, drawn: imageRoute.drawn.slice(before) };
}

const HEAVY = (paths, entity) => paths.filter((p) => p !== entity);

test("Q1 a parameter the site does not send, twice, out of order or spelled otherwise: 400 before any read", async () => {
  for (const query of [
    `?id=${REAL.player}&junk=1`,
    `?id=${REAL.player}&id=${REAL.player}`,
    `?id=${REAL.player}&season=${encodeURIComponent(PAST)}&season=${encodeURIComponent(PAST)}`,
    `?season=${encodeURIComponent(PAST)}&id=${REAL.player}`,
    `?id=${REAL.player}&n=1`,
    `?id=${REAL.player}&lang=fr`,
    `?id=%70_real01`,
    `?id=${REAL.player}&season=2025%2f2026`,
    `?id=${REAL.player}&season=%32025%2F2026`,
    `?id=${REAL.player}&season=`,
    `?id=${REAL.player}&`,
    `?ID=${REAL.player}`,
    `?id=${REAL.player}&utm_source=x`,
    "?",
    "",
  ]) {
    const { result, made } = await callReport(query);
    assert.equal(result.status, 400, query);
    assert.deepEqual(made, [], `${query}: no read`);
    assert.match(result.headers.get("cache-control") || "", /no-store/, query);
  }
});

test("E1 an invented player, club or match: 404 kept a minute, after the one cheap read of the entity", async () => {
  for (const [id, entity] of [["p_zzzzzz", "/api/players/p_zzzzzz"], ["t_zzzzzz", "/api/teams/t_zzzzzz"], ["m_zzzzzz", "/api/matches/m_zzzzzz"], ["p_v9999999", "/api/players/p_v9999999"]]) {
    const { result, paths } = await callReport(`?id=${id}`);
    assert.equal(result.status, 404, id);
    assert.deepEqual(paths, [entity], `${id}: the entity's read alone`);
    assert.equal(result.headers.get("cache-control"), "public, s-maxage=60", id);
    assert.deepEqual(await result.json(), { error: "Rapport indisponible." });
  }
  // An id of no kind: no read at all.
  for (const id of ["nothing", "p_short", "x_aaaaaa"]) {
    const { result, made } = await callReport(`?id=${id}`);
    assert.equal(result.status, 404, id);
    assert.deepEqual(made, [], id);
  }
});

test("S1 a season the site does not publish or a malformed one: 404 before any read of the entity", async () => {
  let manifests = 0;
  for (const season of ["1901/1902", "2030/2031", "2026-27", "2026/2028x"]) {
    const query = `?${new URLSearchParams({ id: REAL.player, season })}`;
    const { result, paths, manifest } = await callReport(query);
    manifests += manifest;
    assert.equal(result.status, 404, query);
    assert.deepEqual(paths, [], `${query}: no read of the player`);
    assert.equal(result.headers.get("cache-control"), "public, s-maxage=60", query);
  }
  // The same for an invented id: its entity is not even asked for.
  const { result, paths, manifest } = await callReport(`?${new URLSearchParams({ id: "p_zzzzzz", season: "1901/1902" })}`);
  manifests += manifest;
  assert.equal(result.status, 404);
  assert.deepEqual(paths, []);
  assert.ok(manifests <= 1, `the manifest read ${manifests} times`);
});

/** The reads of a report, checked in order: the entity's first and answered before any other starts. */
function entityFirst(made, entity) {
  const reads = made.filter((r) => r.path !== "/api/dashboard/manifest");
  assert.equal(reads[0]?.path, entity, "the entity is read first");
  const known = reads[0].answeredAt;
  for (const r of reads.slice(1)) assert.ok(r.at >= known, `${r.path} started before the entity was known`);
  for (const r of made) assert.equal(r.edgeKey, EDGE_KEY, `${r.path} carries the edge key (R2)`);
}
// As the route sends it (JSON drops undefined fields), without the time it was made.
const withoutTime = (report) => {
  const { generatedAt, ...rest } = JSON.parse(JSON.stringify(report));
  return rest;
};
const playerExtras = () => ({ power: answer("/api/rankings/level/player"), profile: ENTITY[`/api/players/${REAL.player}`], values: null, transfers: null });

test("R1 R2 a real player, club and match: the same reports as before, the heavy reads once the entity is known", async () => {
  const player = await callReport(`?id=${REAL.player}`);
  assert.equal(player.result.status, 200);
  assert.equal(player.result.headers.get("cache-control"), "public, s-maxage=600, stale-while-revalidate=3600");
  entityFirst(player.made, `/api/players/${REAL.player}`);
  assert.deepEqual(HEAVY(player.paths, `/api/players/${REAL.player}`).sort(),
    ["/api/player-market-values", `/api/players/${REAL.player}/transfers`, "/api/rankings/level/player", "/api/read/player"]);
  assert.deepEqual(withoutTime(await player.result.json()),
    withoutTime(buildPlayerReport({ id: REAL.player, season: CURRENT, read: PLAYER_READ, ...playerExtras() })));

  const past = await callReport(`?${new URLSearchParams({ id: REAL.player, season: PAST })}`);
  assert.equal(past.result.status, 200);
  const body = await past.result.json();
  assert.equal(body.season, PAST);
  assert.ok(past.made.filter((r) => r.path === "/api/read/player").every((r) => new URLSearchParams(r.query).get("season") === PAST));
  assert.deepEqual(withoutTime(body), withoutTime(buildPlayerReport({ id: REAL.player, season: PAST, read: PLAYER_READ, ...playerExtras() })));
  // The season's slash as a link written by hand keeps it.
  assert.equal((await callReport(`?id=${REAL.player}&season=${PAST}`)).result.status, 200);

  const club = await callReport(`?id=${REAL.club}`);
  assert.equal(club.result.status, 200);
  entityFirst(club.made, `/api/teams/${REAL.club}`);
  assert.deepEqual(HEAVY(club.paths, `/api/teams/${REAL.club}`).sort(), ["/api/rankings/power", "/api/read/club"]);
  assert.deepEqual(withoutTime(await club.result.json()),
    withoutTime(buildClubReport({ id: REAL.club, season: CURRENT, read: CLUB_READ, clubs: answer("/api/rankings/power"), projection: null })));

  const match = await callReport(`?${new URLSearchParams({ id: REAL.match, season: PAST })}`);
  assert.equal(match.result.status, 200);
  entityFirst(match.made, `/api/matches/${REAL.match}`);
  assert.deepEqual(HEAVY(match.paths, `/api/matches/${REAL.match}`).sort(), ["/api/forecasts/live", `/api/matches/${REAL.match}/stats`, "/api/rankings/match"]);
  assert.deepEqual(withoutTime(await match.result.json()), withoutTime(buildMatchReport({
    id: REAL.match, match: ENTITY[`/api/matches/${REAL.match}`], stats: answer(`/api/matches/${REAL.match}/stats`),
    grades: answer("/api/rankings/match"), live: answer("/api/forecasts/live"), forecast: null })));
});

test("I1 the image route: the same refusals before any read or drawing", async () => {
  for (const query of [
    `?id=${REAL.player}&n=1&lang=fr&junk=1`,
    `?id=${REAL.player}&n=1&n=2&lang=fr`,
    `?n=1&id=${REAL.player}&lang=fr`,
    `?id=${REAL.player}&lang=fr&n=1`,
    `?id=${REAL.player}&n=01&lang=fr`,
    `?id=${REAL.player}&n=1.0&lang=fr`,
    `?id=${REAL.player}&n=7&lang=fr`,
    `?id=${REAL.player}&n=0&lang=fr`,
    `?id=${REAL.player}&lang=fr`,
    `?id=${REAL.player}&n=1&lang=FR`,
    `?id=${REAL.player}&n=1&lang=fr-FR`,
    `?id=${REAL.player}&n=1&lang=xx`,
    `?id=${REAL.player}&n=1&lang=`,
    `?id=${REAL.player}&n=%31&lang=fr`,
    `?id=%70_real01&n=1&lang=fr`,
  ]) {
    const { result, made, drawn } = await callImage(query);
    assert.equal(result.status, 400, query);
    assert.deepEqual([made, drawn], [[], []], `${query}: no read, no drawing`);
  }
  for (const [query, entity] of [[`?id=p_zzzzzz&n=1&lang=fr`, ["/api/players/p_zzzzzz"]], [`?id=m_zzzzzz&n=4&lang=en`, ["/api/matches/m_zzzzzz"]],
    [`?${new URLSearchParams({ id: REAL.player, n: "1", season: "1901/1902", lang: "fr" })}`, []]]) {
    const { result, paths, drawn } = await callImage(query);
    assert.equal(result.status, 404, query);
    assert.deepEqual([paths, drawn], [entity, []], query);
    assert.equal(result.headers.get("cache-control"), "public, s-maxage=60", query);
  }
  const real = await callImage(`?${new URLSearchParams({ id: REAL.club, n: "1", season: PAST, lang: "en" })}`);
  assert.equal(real.result.status, 200);
  entityFirst(real.made, `/api/teams/${REAL.club}`);
  assert.deepEqual(real.drawn.map((d) => d.element), [{ id: REAL.club, n: 1, lang: "en" }]);
  assert.equal(real.result.headers.get("cache-control"), "public, s-maxage=3600, stale-while-revalidate=86400");
});

test("P1 the page reads the report at the helper's address, which the route accepts", () => {
  const { reportUrl } = reports;
  assert.equal(typeof reportUrl, "function", "services/reports.js writes the report's address");
  assert.equal(typeof reportData.reportQuery, "function", "report-data.js reads a route's query");
  assert.equal(reportUrl("t_aaaaa1"), "/api/rapport?id=t_aaaaa1");
  assert.equal(reportUrl("t_aaaaa1", "2025/2026"), "/api/rapport?id=t_aaaaa1&season=2025%2F2026");
  for (const season of [undefined, "", "2025/2026"])
    assert.deepEqual(reportData.reportQuery(new URL(reportUrl("p_aaaaa1", season), SITE), "report"), { id: "p_aaaaa1", season: season || null }, `${season}`);
  const page = readFileSync(path.join(root, "dashboard/frontend/src/views/ReportPage.jsx"), "utf8");
  assert.match(page, /reportUrl\(id, season\)/, "the page reads the report at the helper's address");
});
