// Failure-mode tests for GH #379 / VI-199: outfield keeper-column pollution must never
// misclassify outfield players as goalkeepers or drop xG / xA / "Le plus dangereux".
import { test } from "node:test";
import assert from "node:assert/strict";
import { createHandler } from "../src/handler.mjs";
import * as F from "../src/match-families.mjs";

const basePlayer = (overrides = {}) => ({
  season_id: 2026,
  match_id: 9001,
  team_id: 10,
  player_id: 100,
  player_public_id: "p_000100",
  player_name: "Pedri",
  player_image_url: null,
  team_public_id: "t_000010",
  position_id: 65,
  minutes_played: 90,
  goals: 0,
  assists: 1,
  total_shots: 2,
  shots_on_target: 1,
  shots_off_target: 1,
  accurate_passes: 64,
  accurate_passes_total: 70,
  touches: 88,
  dribbles_succeeded: 3,
  dribbles_total: 4,
  tackles: 2,
  interceptions: 1,
  duels_won: 7,
  duels_lost: 3,
  xg: 0.06,
  npxg: 0.06,
  xgot: 0.04,
  xa: 0.24,
  has_shot: true,
  saves: null,
  saves_inside_box: null,
  diving_saves: null,
  high_claims: null,
  punches: null,
  sweeper_actions: null,
  goals_conceded: null,
  penalties_saved: null,
  shootout_penalties_saved: null,
  goals_prevented: null,
  xgot_faced: null,
  ...overrides,
});

const groupKeys = (stats) => stats.map((g) => g.key);
const topStatLabels = (stats) => Object.keys(stats.find((g) => g.key === "top_stats")?.stats || {});

test("FM-1A: polluted outfield player (position_id=65, goals_conceded=1, xgot_faced=0, goals_prevented=0) uses outfield layout with xG, xA, and xG + xA", () => {
  const pedri = basePlayer({
    position_id: 65,
    goals_conceded: 1,
    xgot_faced: 0,
    goals_prevented: 0,
    saves: null,
  });
  const [entry] = F.playersBody([pedri], () => 0);
  assert.deepEqual(groupKeys(entry.stats), ["top_stats", "attack", "defense", "duels"]);
  const labels = topStatLabels(entry.stats);
  assert.ok(labels.includes("Expected goals (xG)"), "must include xG");
  assert.ok(labels.includes("Expected assists (xA)"), "must include xA");
  assert.ok(labels.includes("xG + xA"), "must include xG + xA for Le plus dangereux card");
  assert.ok(labels.includes("Total shots"), "must include Total shots");
  assert.ok(!labels.includes("Goals conceded"), "must not render keeper stats");
});

test("FM-1A: outfield substitute with position_id=null and polluted goals_conceded=1, xgot_faced=0, goals_prevented=0 uses outfield layout", () => {
  const sub = basePlayer({
    player_id: 101,
    player_public_id: "p_000101",
    player_name: "Ferran Torres",
    position_id: null,
    minutes_played: 25,
    goals_conceded: 1,
    xgot_faced: 0,
    goals_prevented: 0,
    saves: null,
  });
  const [entry] = F.playersBody([sub], () => 0);
  assert.deepEqual(groupKeys(entry.stats), ["top_stats", "attack", "defense", "duels"]);
  assert.ok(topStatLabels(entry.stats).includes("xG + xA"));
});

test("FM-1A: starting GK (position_id=11) and substitute GK (position_id=0) with 0 saves render keeper layout", () => {
  const starterGk = basePlayer({
    player_id: 102,
    player_public_id: "p_000102",
    player_name: "Joan Garcia",
    position_id: 11,
    xg: null,
    xa: null,
    saves: 0,
    goals_conceded: 0,
    xgot_faced: 0,
    goals_prevented: 0,
  });
  const subGk = basePlayer({
    player_id: 103,
    player_public_id: "p_000103",
    player_name: "Wojciech Szczesny",
    position_id: 0,
    minutes_played: 15,
    xg: null,
    xa: null,
    saves: 0,
    goals_conceded: 0,
    xgot_faced: 0,
    goals_prevented: 0,
  });
  const entries = F.playersBody([starterGk, subGk], (a, b) => a.player_id - b.player_id);
  for (const e of entries) {
    assert.deepEqual(groupKeys(e.stats), ["top_stats"]);
    assert.ok(topStatLabels(e.stats).includes("Saves"));
    assert.ok(topStatLabels(e.stats).includes("Goals conceded"));
  }
});

test("FM-1A: emergency outfield keeper (position_id=115, saves=1) renders keeper layout", () => {
  const emergency = basePlayer({
    player_id: 104,
    player_public_id: "p_000104",
    player_name: "Olivier Giroud",
    position_id: 115,
    saves: 1,
    diving_saves: 1,
    goals_conceded: 0,
    xgot_faced: 0.42,
    goals_prevented: 0.42,
  });
  const [entry] = F.playersBody([emergency], () => 0);
  assert.deepEqual(groupKeys(entry.stats), ["top_stats"]);
  assert.ok(topStatLabels(entry.stats).includes("Saves"));
});

test("FM-1A: route /api/matches/{id}/players/display uses lineup position_id fallback when stats.position_id is null (both outfield sub and sub GK)", async () => {
  const fixture = {
    id: "m_0fuQ35",
    season_id: 2026,
    match_id: 9001,
    revision: "5",
    status: "finished",
    home_team_id: "t_000010",
    away_team_id: "t_000020",
    home_raw_team_id: "t_000010",
    away_raw_team_id: "t_000020",
    player_stats: "ok",
    advanced_players: "missing",
  };
  const rows = [
    basePlayer({
      player_id: 100,
      player_public_id: "p_000100",
      player_name: "Pedri",
      position_id: null,
      goals_conceded: 1,
      xgot_faced: 0,
      goals_prevented: 0,
    }),
    basePlayer({
      player_id: 105,
      player_public_id: "p_000105",
      player_name: "Backup Keeper",
      position_id: null,
      xg: null,
      xa: null,
      saves: 0,
      goals_conceded: 0,
      xgot_faced: 0,
      goals_prevented: 0,
    }),
  ];
  const lineup = [
    { player_id: "p_000100", is_starter: true, lineup_order: 5, position_id: 66 },
    { player_id: "p_000105", is_starter: false, lineup_order: 12, position_id: 0 },
  ];
  const read = async (sql) => {
    if (/api\.data_version/.test(sql)) return [{ version: null }];
    if (/api\.match_detail_fixtures/.test(sql)) return [fixture];
    return [{ rows, lineup, appearances: [], carries: [] }];
  };
  const handler = createHandler({ read });
  for (const suffix of ["/players", "/players/display"]) {
    const res = await handler(new Request(`https://api.test/api/matches/m_0fuQ35${suffix}`));
    assert.equal(res.status, 200, suffix);
    const { data } = await res.json();
    const pedri = data.find((p) => p.player.id === "p_000100");
    const gk = data.find((p) => p.player.id === "p_000105");
    assert.deepEqual(groupKeys(pedri.stats), ["top_stats", "attack", "defense", "duels"], `${suffix} Pedri must be outfield`);
    assert.ok(topStatLabels(pedri.stats).includes("xG + xA"), `${suffix} Pedri must have xG + xA`);
    assert.deepEqual(groupKeys(gk.stats), ["top_stats"], `${suffix} sub GK (lp.position_id=0) must be keeper`);
    assert.ok(topStatLabels(gk.stats).includes("Saves"), `${suffix} sub GK must have Saves`);
  }
});

test("P1-3: mis-filed PitchAPI outfield sub at lp.position_id=0 stays outfield; starting GK at lp.position_id=11 wins over coarse stats position; NaN goals_prevented and sweeper_actions handled safely", async () => {
  // 1) PitchAPI outfield sub mis-filed at position_id=0 (all keeper columns null, has xG/xA) -> outfield!
  const misfiledOutfieldSub = basePlayer({
    player_id: 201,
    player_public_id: "p_000201",
    player_name: "Misfiled Sub",
    position_id: 0,
    saves: null,
    goals_conceded: null,
    xgot_faced: null,
    goals_prevented: null,
    xg: 0.35,
    xa: 0.2,
  });
  const [misfiledEntry] = F.playersBody([misfiledOutfieldSub], () => 0);
  assert.deepEqual(groupKeys(misfiledEntry.stats), ["top_stats", "attack", "defense", "duels"]);
  assert.ok(topStatLabels(misfiledEntry.stats).includes("xG + xA"));

  // 2) Outfield player with "NaN" / NaN goals_prevented -> still outfield (never NaN !== 0 trap)!
  const nanOutfield = basePlayer({
    player_id: 202,
    player_public_id: "p_000202",
    player_name: "NaN Test",
    position_id: 75,
    goals_prevented: "NaN",
    xgot_faced: "NaN",
  });
  const [nanEntry] = F.playersBody([nanOutfield], () => 0);
  assert.deepEqual(groupKeys(nanEntry.stats), ["top_stats", "attack", "defense", "duels"]);

  // 3) Emergency outfield GK with sweeper_actions=1 (0 saves) -> keeper!
  const sweeperEmergency = basePlayer({
    player_id: 203,
    player_public_id: "p_000203",
    player_name: "Sweeper Emergency",
    position_id: 115,
    sweeper_actions: 1,
    saves: 0,
    goals_conceded: 0,
  });
  const [sweeperEntry] = F.playersBody([sweeperEmergency], () => 0);
  assert.deepEqual(groupKeys(sweeperEntry.stats), ["top_stats"]);
  assert.ok(topStatLabels(sweeperEntry.stats).includes("Acted as sweeper"));

  // 4) Route precedence: starting GK lp.position_id=11 overrides coarse Opta stats.position_id=75;
  //    mis-filed lp.position_id=0 does NOT override explicit stats.position_id=66.
  const fixture = {
    id: "m_0fuQ36",
    season_id: 2026,
    match_id: 9002,
    revision: "1",
    status: "finished",
    home_team_id: "t_000010",
    away_team_id: "t_000020",
    home_raw_team_id: "t_000010",
    away_raw_team_id: "t_000020",
    player_stats: "ok",
    advanced_players: "missing",
  };
  const rows = [
    basePlayer({
      player_id: 204,
      player_public_id: "p_000204",
      player_name: "Quiet Starting GK",
      position_id: 75,
      xg: null,
      xa: null,
      saves: 0,
      goals_conceded: 0,
    }),
    basePlayer({
      player_id: 205,
      player_public_id: "p_000205",
      player_name: "Outfield Sub At Zero",
      position_id: 66,
      goals_conceded: 1,
      xgot_faced: 0,
      goals_prevented: 0,
      saves: null,
    }),
  ];
  const lineup = [
    { player_id: "p_000204", is_starter: true, lineup_order: 1, position_id: 11 },
    { player_id: "p_000205", is_starter: false, lineup_order: 14, position_id: 0 },
  ];
  const read = async (sql) => {
    if (/api\.data_version/.test(sql)) return [{ version: null }];
    if (/api\.match_detail_fixtures/.test(sql)) return [fixture];
    return [{ rows, lineup, appearances: [], carries: [] }];
  };
  const res = await createHandler({ read })(new Request("https://api.test/api/matches/m_0fuQ36/players/display"));
  assert.equal(res.status, 200);
  const { data } = await res.json();
  assert.deepEqual(groupKeys(data.find((p) => p.player.id === "p_000204").stats), ["top_stats"]);
  assert.deepEqual(groupKeys(data.find((p) => p.player.id === "p_000205").stats), ["top_stats", "attack", "defense", "duels"]);
});
