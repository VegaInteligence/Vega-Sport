// GH #305 / VI-182: Vega-native l_v/p_v/m_v IDs in read routes (written before the implementation;
// FAILURE_MODES_OPTIMISATIONS.md GH305).
import { before, test } from "node:test";
import assert from "node:assert/strict";
import pg from "pg";
import { get, skip } from "./context.mjs";

const NATIVE_COMP_ID = 9401;
const NATIVE_LEAGUE_KEY = "l_v0009401"; // api.public_id('competition', 9401) with no pitchapi key
const NATIVE_MATCH_ID = 9401;
const NATIVE_MATCH_KEY = "m_v0009401";
const NATIVE_PLAYER_ID = 9401;
const NATIVE_PLAYER_KEY = "p_v0009401";

before(async () => {
  if (skip) return;
  const db = new pg.Client({ connectionString: process.env.VEGA_V2_API_NODE_TEST_DSN });
  await db.connect();
  try {
    await db.query("BEGIN");
    // Seed a Vega-native competition (no PitchAPI provider_id -> l_v0009401), a native match
    // (m_v0009401) and a native player (p_v0009401) so GH305-a and GH305-b test real reads.
    await db.query("INSERT INTO core.countries(code) VALUES ('ENG') ON CONFLICT DO NOTHING");
    await db.query("INSERT INTO core.competitions(id, name, country_code, kind) VALUES ($1, 'FA Cup', 'ENG', 'cup') ON CONFLICT DO NOTHING", [NATIVE_COMP_ID]);
    await db.query(
      `INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current)
       VALUES ($1, $1, 2025, '2025/2026', true) ON CONFLICT DO NOTHING`,
      [NATIVE_COMP_ID],
    );
    await db.query("INSERT INTO core.players(id, name) VALUES ($1, 'Native Cup Player') ON CONFLICT DO NOTHING", [NATIVE_PLAYER_ID]);
    await db.query(
      `INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date, kickoff_at)
       VALUES ($1, $2, 2025, 'openfootball', 'finished', 1, 2, 2, 0, '2025-09-05', '2025-09-05T19:00:00Z') ON CONFLICT DO NOTHING`,
      [NATIVE_MATCH_ID, NATIVE_COMP_ID],
    );
    await db.query(
      "INSERT INTO core.match_coverage(season_id, match_id, player_stats) VALUES (2025, $1, 'ok') ON CONFLICT DO NOTHING",
      [NATIVE_MATCH_ID],
    );
    await db.query(
      `INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, position_id, minutes_played, goals, xg)
       VALUES (2025, $1, 1, $2, NULL, 90, 1, 0.7) ON CONFLICT DO NOTHING`,
      [NATIVE_MATCH_ID, NATIVE_PLAYER_ID],
    );
    await db.query(
      `INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, position_id)
       VALUES (2025, $1, 1, $2, true, 91) ON CONFLICT DO NOTHING`,
      [NATIVE_MATCH_ID, NATIVE_PLAYER_ID],
    );
    await db.query("SELECT agg.refresh_player_list($1)", [NATIVE_COMP_ID]);
    await db.query("SELECT agg.refresh_performance_distribution($1)", [NATIVE_COMP_ID]);
    await db.query(
      `INSERT INTO agg.editions(competition_season_id, start_date, end_date, match_count, finished_count, collected_count, team_count)
       VALUES ($1, '2025-09-05', '2025-09-05', 1, 1, 1, 2) ON CONFLICT DO NOTHING`,
      [NATIVE_COMP_ID],
    );
    await db.query("COMMIT");
  } catch (err) {
    await db.query("ROLLBACK");
    throw err;
  } finally {
    await db.end();
  }
});

test("GH305-a: parseReadScope accepts l_v\\d{7} in leagues= and league= across compact routes and still rejects malformed IDs", { skip }, async () => {
  const mixed = `l_3FJFUl,${NATIVE_LEAGUE_KEY}`;
  for (const path of [
    `/api/read/players?season=2025/2026&leagues=${mixed}&minutes=0`,
    `/api/read/players?season=2025/2026&league=${NATIVE_LEAGUE_KEY}&minutes=0`,
    `/api/player-form?season=2025/2026&leagues=${mixed}`,
    `/api/read/clubs?season=2025/2026&leagues=${mixed}`,
    `/api/read/home?season=2025/2026&leagues=${mixed}`,
    `/api/read/performance?season=2025/2026&leagues=${mixed}&appearance=${NATIVE_MATCH_KEY}:${NATIVE_PLAYER_KEY}`,
  ]) {
    const { response, body } = await get(path);
    assert.equal(response.status, 200, `${path} returned ${response.status}: ${JSON.stringify(body?.error)}`);
  }
  // Native player is actually returned when querying the native league scope.
  const onlyNative = await get(`/api/read/players?season=2025/2026&league=${NATIVE_LEAGUE_KEY}&minutes=0`);
  assert.equal(onlyNative.response.status, 200);
  assert.ok(onlyNative.body.data.players.some((p) => p.id === NATIVE_PLAYER_KEY), "native league player must appear");

  // Malformed league IDs remain 400.
  for (const bad of ["leagues=l_v123", "leagues=l_v12345678", "leagues=p_v0009401", "league=l_v123", "league=l_bad"]) {
    const res = await get(`/api/read/players?season=2025/2026&${bad}`);
    assert.equal(res.response.status, 400, bad);
  }
});

test("GH305-b: clubs competition=, players match=, and player-honours id= accept Vega-native v\\d{7} IDs", { skip }, async () => {
  const clubComp = await get(`/api/read/clubs?season=2025/2026&leagues=all&competition=${NATIVE_LEAGUE_KEY}`);
  assert.equal(clubComp.response.status, 200, JSON.stringify(clubComp.body?.error));

  const playerMatch = await get(`/api/read/players?season=2025/2026&leagues=all&match=${NATIVE_MATCH_KEY}&minutes=0`);
  assert.equal(playerMatch.response.status, 200, JSON.stringify(playerMatch.body?.error));
  assert.ok(playerMatch.body.data.players.some((p) => p.id === NATIVE_PLAYER_KEY));

  // No honours row seeded for p_v0009401 -> 404 (not 400).
  const honours = await get(`/api/player-honours?id=${NATIVE_PLAYER_KEY}`);
  assert.equal(honours.response.status, 404, `expected 404 (valid ID, no row), got ${honours.response.status}`);

  // Malformed values remain 400.
  assert.equal((await get("/api/read/clubs?season=2025/2026&leagues=all&competition=l_v12")).response.status, 400);
  assert.equal((await get("/api/read/players?season=2025/2026&leagues=all&match=m_v12")).response.status, 400);
  assert.equal((await get("/api/player-honours?id=p_v12")).response.status, 400);
});
