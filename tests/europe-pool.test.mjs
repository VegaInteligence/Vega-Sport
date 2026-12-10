// The European pool of the club and player profiles: read from the base
// (/api/clubs/europe, then one matches read per competition), level = power-ranking Elo.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url)),
  requireLocal = createRequire(path.join(root, "dashboard/package.json")),
  React = requireLocal("react"),
  babel = requireLocal("next/dist/compiled/babel/core"),
  preset = requireLocal("next/dist/compiled/babel/preset-react"),
  commonjs = requireLocal("next/dist/compiled/babel/plugin-transform-modules-commonjs");

/** club-scout.js with its real helpers; React, the football context and the fetch helpers stubbed. */
function loadClubScout(requests) {
  const stubs = {
    react: React,
    "../hooks/FootballContext.jsx": { useFootball: () => null },
    "../data-url.js": { apiUrl: (p) => p },
    "./public-api-fetch.js": {
      publicApiFetch: async (url) => {
        requests.push(url);
        const { pathname, searchParams } = new URL(url, "https://site.test");
        const data =
          pathname === "/api/clubs/europe"
            ? POOL
            : { season: "2025/2026", leagueId: searchParams.get("league"), matches: MATCHES.filter((m) => m.leagueId === searchParams.get("league")) };
        return { ok: true, json: async () => ({ data }) };
      },
    },
  };
  const cache = new Map();
  const load = (file) => {
    if (cache.has(file)) return cache.get(file).exports;
    const mod = { exports: {} };
    cache.set(file, mod);
    const code = babel.transformSync(fs.readFileSync(file, "utf8"), {
      presets: [[preset, { runtime: "classic" }]],
      plugins: [commonjs],
      babelrc: false,
      configFile: false,
      filename: file,
    }).code;
    vm.runInThisContext("(function(require,module,exports,process){" + code + "\n})", { filename: file })(
      (name) => {
        if (name in stubs && (file.endsWith("club-scout.js") || name === "react")) return stubs[name];
        if (!name.startsWith(".")) return requireLocal(name);
        return load(path.resolve(path.dirname(file), name));
      },
      mod,
      mod.exports,
      process,
    );
    return mod.exports;
  };
  return load(path.join(root, "dashboard/frontend/src/services/club-scout.js"));
}

const LIGUE_1 = { id: "l_3FJFUl", name: "Ligue 1", country: "FRA" };
const club = (id, level, coefficient = null) => ({
  id, name: id, imageUrl: null, country: "FRA", leagueId: LIGUE_1.id, uefaCoefficient: coefficient, level, levelRank: null,
});
const POOL = {
  season: "2025/2026",
  generation: "7",
  builtAt: "2026-05-20T03:00:00.000Z",
  level: { kind: "elo", label: "Elo du classement de puissance", scope: "clubs" },
  leagues: [LIGUE_1],
  uefa: [{ id: "l_0bfbkO", name: "Champions League", country: "UEFA" }],
  clubs: [club("t_aaaaa1", 1640, 60), club("t_aaaaa2", 1500), club("t_aaaaa3", 1380)],
  // Every club ranked in the season: the pool's and a club outside it.
  levels: { t_aaaaa1: 1640, t_aaaaa2: 1500, t_aaaaa3: 1380, t_outsid: 1520 },
};
const match = (id, leagueId, home, away, hs, as, day) => ({
  id, leagueId, date: day, timeUtc: "19:00", status: "finished",
  home: { id: home, name: home, imageUrl: null, score: hs },
  away: { id: away, name: away, imageUrl: null, score: as },
  coverage: { teamStatsReliable: true },
  stats: [{ key: "expected_goals", home: 1.4, away: 0.8 }, { key: "total_shots", home: 14, away: 9 }],
});
const MATCHES = [
  match("m_aaaaa1", LIGUE_1.id, "t_aaaaa1", "t_aaaaa2", 2, 0, "2025-08-16"),
  match("m_aaaaa2", LIGUE_1.id, "t_aaaaa2", "t_aaaaa3", 1, 1, "2025-08-23"),
  match("m_aaaaa3", LIGUE_1.id, "t_aaaaa3", "t_aaaaa1", 0, 3, "2025-08-30"),
  match("m_aaaaa4", "l_0bfbkO", "t_aaaaa1", "t_outsid", 1, 0, "2025-09-17"),
];

test("the pool is read from the base, one read per competition, asked with its head", async () => {
  const requests = [];
  const scout = loadClubScout(requests);
  const competitions = [LIGUE_1, { id: "l_0bfbkO" }];
  const data = await scout.readEuropePool({ season: "2025/2026", generation: "7" }, { competitions });
  assert.deepEqual(requests, [
    "/api/clubs/europe?season=2025%2F2026&generation=7",
    "/api/clubs/europe/matches?season=2025%2F2026&generation=7&league=l_3FJFUl",
    "/api/clubs/europe/matches?season=2025%2F2026&generation=7&league=l_0bfbkO",
  ]);
  assert.equal(data.matches.length, 4);
  assert.ok(!requests.some((url) => url.includes("/demo/")));
  // The matches the API validates by their own version name no publication; the head does.
  requests.length = 0;
  const kept = await scout.readEuropePool({ season: "2025/2026", generation: "7", versioned: { europeMatches: true } }, { competitions });
  assert.deepEqual(requests, [
    "/api/clubs/europe?season=2025%2F2026&generation=7",
    "/api/clubs/europe/matches?season=2025%2F2026&league=l_3FJFUl",
    "/api/clubs/europe/matches?season=2025%2F2026&league=l_0bfbkO",
  ]);
  assert.deepEqual(kept.matches, data.matches);
  // A competition the head names and the scope does not is read once the head is there;
  // one the scope names and the head does not is not part of the pool.
  requests.length = 0;
  const late = await scout.readEuropePool({ season: "2025/2026", generation: "7" }, { competitions: [LIGUE_1, { id: "l_4WFCIZ" }] });
  assert.deepEqual(requests.map((url) => new URL(url, "https://x").searchParams.get("league")), [null, "l_3FJFUl", "l_4WFCIZ", "l_0bfbkO"]);
  assert.deepEqual(late.matches, data.matches);
  // By default the competitions are the site's European scope: the seven leagues and the three cups.
  requests.length = 0;
  await scout.readEuropePool({ season: "2025/2026", generation: "7" });
  assert.equal(requests.length, 11);
  assert.equal(requests[0], "/api/clubs/europe?season=2025%2F2026&generation=7");
});

test("a club's level is its Elo, for pool clubs and the others", async () => {
  const scout = loadClubScout([]);
  const pool = scout.buildEuropePool({ ...POOL, matches: MATCHES });
  assert.deepEqual(
    ["t_aaaaa1", "t_aaaaa2", "t_aaaaa3"].map((id) => pool.strength.get(id).score),
    [1640, 1500, 1380],
  );
  assert.deepEqual(pool.clubs.map((c) => [c.id, c.strength]).sort(), [["t_aaaaa1", 1640], ["t_aaaaa2", 1500], ["t_aaaaa3", 1380]]);
  assert.equal(pool.strength.get("t_aaaaa1").coefficient, 60);
  // A club outside the pool has comparable-level peers through its own Elo.
  const peers = scout.levelPeerClubs(pool, "t_outsid");
  assert.deepEqual([...peers.ids].sort(), ["t_aaaaa1", "t_aaaaa2", "t_aaaaa3", "t_outsid"]);
  assert.equal(peers.clubs[0].id, "t_aaaaa2"); // 1500 is the closest to 1520
  // No hand-set calibration with an Elo pool: a club without Elo has no level.
  assert.equal(scout.clubStrength({ id: "t_unknwn", league: LIGUE_1, self: { values: { xg: 2, xga: 0 } } }, pool), null);
  assert.equal(scout.levelPeerClubs(pool, "t_unknwn"), null);
});

test("a player's comparable-level clubs come from the pool's clubs and levels, without a match", async () => {
  const scout = loadClubScout([]);
  const full = scout.buildEuropePool({ ...POOL, matches: MATCHES });
  const light = scout.buildEuropeLevels(POOL);
  for (const id of ["t_aaaaa1", "t_aaaaa2", "t_aaaaa3", "t_outsid"]) {
    const a = scout.levelPeerClubs(full, id),
      b = scout.levelPeerClubs(light, id);
    assert.deepEqual([...b.ids], [...a.ids], id);
    assert.deepEqual(b.clubs.map((c) => [c.id, c.strength, c.league.id]), a.clubs.map((c) => [c.id, c.strength, c.league.id]), id);
    assert.equal(b.leagues, a.leagues);
  }
  assert.equal(scout.levelPeerClubs(light, "t_unknwn"), null);
  // A club without a level is nobody's peer, as in the full pool.
  const unranked = scout.buildEuropeLevels({ ...POOL, clubs: [...POOL.clubs, { ...POOL.clubs[0], id: "t_nolevl", level: null }] });
  assert.ok(!scout.levelPeerClubs(unranked, "t_aaaaa1").ids.has("t_nolevl"));
});

test("team physical metrics compute per-match km/m averages in both club-scout and europe-pool with scarce guard", async () => {
  const scout = loadClubScout([]);
  const { summarizeEuropeMatches, buildEuropePoolFromSummary } = await import("../dashboard/shared/europe-pool.js");
  const physMatch = {
    ...MATCHES[0],
    stats: [
      ...MATCHES[0].stats,
      { key: "physical_metrics_distance_covered", home: 116276, away: 108097 },
      { key: "physical_metrics_running", home: 24904, away: 22307 },
      { key: "physical_metrics_sprinting", home: 1731, away: 1702 },
      { key: "physical_metrics_walking", home: 41200, away: 39800 },
      { key: "physical_metrics_number_of_sprints", home: 96, away: 97 },
    ],
  };
  const trackedMatches = [physMatch, ...MATCHES.slice(1)];
  const full = scout.buildEuropePool({ ...POOL, matches: trackedMatches });
  const summary = buildEuropePoolFromSummary(summarizeEuropeMatches({ ...POOL, matches: trackedMatches }));
  const clubFull = full.clubs.find((c) => c.id === "t_aaaaa1");
  const clubSummary = summary.clubs.find((c) => c.id === "t_aaaaa1");
  for (const [key, expected] of [
    ["distance", 116.276],
    ["running", 24.904],
    ["sprinting", 1731],
    ["walking", 41.2],
    ["sprints", 96],
  ]) {
    assert.equal(clubFull.values[key], expected, `club-scout ${key}`);
    assert.equal(clubSummary.values[key], expected, `europe-pool ${key}`);
    // Only 2 tracked clubs (< MIN_MEASURED = 5): scarce guard prevents fake ranks.
    assert.equal(clubFull.ranks[key], null, `club-scout scarce rank ${key}`);
    assert.equal(clubSummary.ranks[key], null, `europe-pool scarce rank ${key}`);
  }
});
