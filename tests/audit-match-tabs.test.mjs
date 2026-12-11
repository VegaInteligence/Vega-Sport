// The match page's shooters, players board and leaders keep an unknown unknown (calculation
// audit of 16 Nov 2026, VI-23 B5). Written before the correction:
// docs/calculs/09-audit-2026-11/FAILURE_MODES.md §6.2.
//
// The API's players family leaves out what the source did not publish (no zero is restored,
// api.match_player_stat_rows and match-families.mjs): the browser does not invent one.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { boardRows, leaders, playerRows, shootersOf, sortRows } from "../dashboard/frontend/src/services/match-tabs.js";

const stat = (key, value) => ({ key, stat: { type: "integer", value } });
const player = (id, team, stats) => ({ player: { id, name: id.toUpperCase() }, team_id: team,
  stats: [{ key: "top_stats", stats: Object.fromEntries(stats.map((s, i) => [`k${i}`, s])) }] });

test("a shooter whose shot has no xG has no xG, and comes after the known ones", () => {
  const shots = [
    { teamId: "t_h", playerId: "p_a", playerName: "A", xg: 0.4, isGoal: true },
    { teamId: "t_h", playerId: "p_a", playerName: "A", xg: null },
    { teamId: "t_h", playerId: "p_b", playerName: "B", xg: 0.1 },
    { teamId: "t_h", playerId: "p_c", playerName: "C", xg: 0.05 },
  ];
  const rows = shootersOf(shots, "t_h");
  assert.deepEqual(rows.map((r) => [r.name, r.shots, r.xg, r.goals]), [["B", 1, 0.1, 0], ["C", 1, 0.05, 0], ["A", 2, null, 1]]);
});

test("threat needs both xG and xA, tackles plus interceptions both terms", () => {
  const rows = boardRows([
    player("p_full", "t_h", [stat("minutes_played", 90), stat("expected_goals", 0.4), stat("expected_assists", 0.2), stat("matchstats.headers.tackles", 2), stat("interceptions", 1)]),
    player("p_noxg", "t_h", [stat("minutes_played", 80), stat("expected_assists", 0.9), stat("matchstats.headers.tackles", 4)]),
    player("p_noxa", "t_a", [stat("minutes_played", 70), stat("expected_goals", 0.8), stat("interceptions", 3)]),
  ], [], new Map());
  const by = Object.fromEntries(rows.map((r) => [r.id, r]));
  assert.ok(Math.abs(by.p_full.threat - 0.6) < 1e-12, String(by.p_full.threat));
  assert.equal(by.p_full.recovered, 3);
  assert.deepEqual([by.p_noxg.threat, by.p_noxg.recovered], [null, null]);
  assert.deepEqual([by.p_noxa.threat, by.p_noxa.recovered], [null, null]);
  // An unknown can neither lead nor sort as a known value (the unknowns last, by name).
  assert.equal(leaders(rows).threat.id, "p_full");
  assert.deepEqual(sortRows(rows, { key: "recovered", direction: "desc" }).map((r) => r.id), ["p_full", "p_noxa", "p_noxg"]);
});

test("the real players family: a player without xG published leads nothing", () => {
  const payload = JSON.parse(fs.readFileSync(new URL("../backend/tests/fixtures/match_m_08LEIz/players.json", import.meta.url), "utf8")).data;
  const raw = playerRows(payload).filter((r) => r.minutes > 0);
  const rows = boardRows(payload, [], new Map());
  assert.equal(rows.length, 29);
  // The source publishes neither shots nor xG for 13 of them: their threat is unknown.
  const unknownXg = raw.filter((r) => r.xg == null).map((r) => r.id);
  assert.equal(unknownXg.length, 13);
  const by = Object.fromEntries(rows.map((r) => [r.id, r]));
  assert.ok(unknownXg.every((id) => by[id].threat === null), "unknown xG gives an unknown threat");
  assert.ok(rows.filter((r) => r.xa == null).every((r) => r.threat === null), "unknown xA gives an unknown threat");
  const leader = leaders(rows).threat;
  assert.ok(leader && leader.xg != null && leader.xa != null, "the threat leader knows both");
  assert.equal(leader.threat, Math.max(...rows.filter((r) => r.threat != null).map((r) => r.threat)));
});

/* ------------------------------------- shoot-out kicks among the shooters (§16.4, stage 7) */

// Written before the correction. The same period predicate as the club service (§14.4).

const REGULAR = [
  { teamId: "t_h", playerId: "p_a", playerName: "A", xg: 0.4, isGoal: true, period: "first_half" },
  { teamId: "t_h", playerId: "p_a", playerName: "A", xg: 0.76, period: "second_half", situation: "penalty" }, // an in-match penalty
  { teamId: "t_h", playerId: "p_b", playerName: "B", xg: 0.3, period: "extra_time" }, // an extra-time shot
  { teamId: "t_h", playerId: "p_c", playerName: "C", xg: null, period: "second_half" }, // a missing xG: sticky
  { teamId: "t_h", playerId: "p_c", playerName: "C", xg: 0.2, period: "second_half" },
  { teamId: "t_a", playerId: "p_z", playerName: "Z", xg: 0.5, period: "first_half" },
];
const SHOOTOUT = [
  // A shoot-out-only player whose kick would outrank B's regular 0.3 xG.
  { teamId: "t_h", playerId: "p_d", playerName: "D", xg: 0.78, isGoal: true, period: "Penalties" },
  { teamId: "t_h", playerId: "p_c", playerName: "C", xg: null, period: "penalties" }, // a shoot-out kick without xG
  { teamId: "t_h", playerId: "p_e", playerName: "E", xg: 0.78, period: "Penalties" }, // shoot-out only, missed
  { teamId: "t_a", playerId: "p_z", playerName: "Z", xg: 0.78, isGoal: true, period: "Penalties" },
];
const figures = (rows) => rows.map((r) => [r.name, r.shots, r.xg === null ? null : Math.round(r.xg * 100) / 100, r.goals]);

test("shoot-out kicks are no shots of the match's shooters; in-match penalties and extra time stay (§16.4)", () => {
  const shots = [...REGULAR, ...SHOOTOUT], before = structuredClone(shots);
  const regular = shootersOf(REGULAR, "t_h", 5);
  assert.deepEqual(figures(regular), [["A", 2, 1.16, 1], ["B", 1, 0.3, 0], ["C", 2, null, 0]], "the regular shooters");
  assert.deepEqual(figures(shootersOf(shots, "t_h", 5)), figures(regular), "the shoot-out changes no value and no order");
  assert.deepEqual(figures(shootersOf(shots, "t_a", 5)), [["Z", 1, 0.5, 0]], "both spellings, both sides");
  assert.deepEqual(shots, before, "the input is not mutated");
});
