// Strict TDD tests for #429 / VI-221 (§4.17 home.mjs refinements).
import { test } from "node:test";
import assert from "node:assert/strict";
import { localCompetitions, homeReadQuery } from "../src/routes/home.mjs";

test("REF-6d: localCompetitions handles PitchAPI leagues with kind IS NULL while excluding cups", () => {
  const rows = [
    { id: "l_cup001", name: "Coupe de France", country: "FRA", kind: "cup", competition_season_id: 10, level: 1650 },
    { id: "l_null01", name: "Ligue 1", country: "FRA", kind: null, competition_season_id: 20, level: 1600 },
    { id: "l_null02", name: "Ligue 2", country: "FRA", kind: null, competition_season_id: 21, level: 1450 },
  ];
  const out = localCompetitions(rows);
  assert.equal(out.tableEdition, 20, "must pick highest-level non-cup league even when kind IS NULL");

  // Explicit kind='league' takes priority over kind IS NULL
  const mixed = [
    { id: "l_null01", name: "Legacy", country: "FRA", kind: null, competition_season_id: 20, level: 1700 },
    { id: "l_lg0001", name: "Ligue 1", country: "FRA", kind: "league", competition_season_id: 30, level: 1600 },
  ];
  assert.equal(localCompetitions(mixed).tableEdition, 30);

  // Cups only -> null
  assert.equal(localCompetitions([rows[0]]).tableEdition, null);
});

test("REF-6b & 6c: homeQuery uses paired finishing_goals/finishing_xg for clinical/wasteful and real schedule length for season_progress", () => {
  const { sql } = homeReadQuery(
    { scope: { season: "2025/2026", leagueIds: null } },
    new URLSearchParams({ season: "2025/2026", leagues: "all" }),
    Date.parse("2025-11-01T12:00:00Z"),
    { seasonId: 2025, ids: [1] },
  );
  assert.match(sql, /finishing_goals/, "season_stats/BOARDS must read paired finishing_goals");
  assert.match(sql, /finishing_xg/, "season_stats/BOARDS must read paired finishing_xg");
  assert.match(sql, /max\(scheduled\)/, "table_totals must inspect real max(scheduled) for non-double-round-robin leagues");
});
