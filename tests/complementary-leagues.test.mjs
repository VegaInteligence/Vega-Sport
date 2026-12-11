// The complementary leagues on the site (VI-19/VI-21, the user on 17 Nov 2026: « by pass the mockup and do for all of
// them directly »): every league of open-matchday the base holds (the 19 PitchAPI has not: National League, Scottish
// and Welsh divisions, Ukraine, Cyprus…) has its page, as the cups do: its standings from the results, its matches
// (each one to come with its forecast) and its projection. A league the main source holds is never listed twice.
import test from "node:test";
import assert from "node:assert/strict";
import { mergeCupCatalog, supplementalLeagueCatalog } from "../dashboard/frontend/src/services/cup-catalog.js";
import { leagueTable } from "../dashboard/frontend/src/services/cup-matches.js";

const index = { meta: { source_generated_at_utc: "2026-11-17T00:00:00Z" }, competitions: [
  { folder: "ENG_5_national-league", name: "National League", country_code: "ENG", season: "2026/2027", tables: { results: { rows: 200 }, fixtures: { rows: 352 } } },
  { folder: "IRE_3_national-league", name: "League of Ireland National League", country_code: "IRE", season: "2026/2027", tables: { results: { rows: 60 }, fixtures: { rows: 2 } } },
  { folder: "KAZ_1_premier-league", name: "Kazakhstan Premier League", country_code: "KAZ", season: "2026/2027", tables: { results: { rows: 107 }, fixtures: { rows: 0 } } },
  { folder: "ENG_1_premier-league", name: "Premier League", country_code: "ENG", season: "2026/2027", tables: { results: { rows: 10 } } },
  { folder: "WAL_9_empty", name: "Empty", country_code: "WAL", season: "2026/2027", tables: { results: { rows: 0 }, fixtures: { rows: 0 } } },
  { folder: "ESP_CUP_copa-del-rey", name: "Copa del Rey", country_code: "ESP", season: "2026/2027", tables: { results: { rows: 2 } } },
] };

test("every complementary league is listed once, a league the main source holds never twice", () => {
  const native = [{ id: "l_aaaaaa", name: "Premier League", country: "ENG", seasons: ["2026/2027"] }];
  const leagues = supplementalLeagueCatalog(index, native);
  assert.deepEqual(leagues.map((l) => [l.id, l.name, l.country, l.kind, l.defaultSeason]), [
    ["open-matchday:ENG_5_national-league", "National League", "ENG", "league", "2026/2027"],
    ["open-matchday:IRE_3_national-league", "National League irlandaise", "IRL", "league", "2026/2027"],
    ["open-matchday:KAZ_1_premier-league", "Premier League du Kazakhstan", "KAZ", "league", "2026/2027"],
  ]);
  assert.ok(leagues[1].aliases.includes("League of Ireland National League"));
  const merged = mergeCupCatalog(native, index);
  assert.equal(merged.filter((c) => /Premier League$/.test(c.name) && c.country === "ENG").length, 1);
  assert.ok(merged.some((c) => c.id === "open-matchday:ENG_5_national-league"));
  assert.ok(merged.some((c) => c.id === "open-matchday:ESP_CUP_copa-del-rey" && c.kind !== "league"));
});

test("a league's standings from its results: points, goal difference, goals, then the name", () => {
  const m = (home, away, score) => ({ key: home + away, home, away, score, status: score ? "finished" : "scheduled" });
  const rows = leagueTable([m("York", "Woking", [2, 0]), m("Woking", "Barnet", [1, 1]), m("Barnet", "York", [3, 1]), m("Halifax", "York", null), m("Barnet", "Woking", [0, 0])]);
  assert.deepEqual(rows.map((r) => [r.position, r.name, r.played, r.wins, r.draws, r.losses, r.goalsFor, r.goalsAgainst, r.difference, r.points]), [
    [1, "Barnet", 3, 1, 2, 0, 4, 2, 2, 5],
    [2, "York", 2, 1, 0, 1, 3, 3, 0, 3],
    [3, "Woking", 3, 0, 2, 1, 1, 3, -2, 2],
    [4, "Halifax", 0, 0, 0, 0, 0, 0, 0, 0], // no match played yet, in the table all the same
  ]);
  assert.deepEqual(leagueTable([]), []);
});
