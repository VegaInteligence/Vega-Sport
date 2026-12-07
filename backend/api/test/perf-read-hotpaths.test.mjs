// Unit & static contract tests for Read API hotpath optimizations (migration 215 + route queries).
// Runs locally without a live PostgreSQL database.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRankingRoute } from "../src/routes/rankings.mjs";
import { createNationRoute, NATIONS_SPEC } from "../src/routes/nations.mjs";
import { createMatchRoute } from "../src/routes/matches.mjs";
import { createHomeReadRoute, createHomeLocalRoute } from "../src/routes/home.mjs";
import { createPlayerReadRoute, playerRollupQuery, parsePlayerRead } from "../src/routes/players.mjs";
import { actorQuery, createActorRoute } from "../src/routes/actors.mjs";
import { clubReadQuery, parseClubRead } from "../src/routes/clubs.mjs";
import { matchRecordColumns } from "../src/match-record.mjs";
import { createDataVersions, VERSION_SQL } from "../src/data-versions.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SQL_215 = path.resolve(HERE, "../../sql/215_perf_read_api_hotpaths.sql");
const SQL_217 = path.resolve(HERE, "../../sql/217_perf_players_and_clubs.sql");
const RESTORE_PY = path.resolve(HERE, "../../vega/open_matchday_restore.py");

test("215_perf_read_api_hotpaths.sql declares lock_timeout, covering indexes, lean views, grants, and REVIEWED_SCHEMAS", () => {
  const sql = fs.readFileSync(SQL_215, "utf8");
  assert.match(sql, /SET LOCAL lock_timeout = '3s';/);
  assert.doesNotMatch(sql, /^--\s*vega:online\b/m, "index migration on core.*/agg.* must not be marked vega:online");

  for (const idx of [
    "provider_ids_pitchapi_current",
    "teams_country_cover",
    "matches_season_day_id",
    "player_list_editions_finishing_cover",
    "player_list_editions_rollup_cover",
    "team_power_season_scope_rank",
    "player_level_season_score",
    "player_power_season_score",
    "match_forecasts_season_model",
    "match_lineup_forecasts_season_computed",
    "match_forecast_log_season_computed",
    "team_elo_team_latest",
  ]) {
    assert.ok(sql.includes(idx), `migration 215 must create index ${idx}`);
  }

  for (const view of [
    "api.competitions",
    "api.edition_keys",
    "api.award_race_keys",
    "api.player_levels_keys",
    "api.power_clubs_keys",
    "api.power_players_keys",
    "api.power_run_times",
    "api.level_run_times",
    "api.award_run_times",
    "api.match_forecasts_meta",
    "api.match_forecast_log_meta",
  ]) {
    assert.ok(sql.includes(`CREATE OR REPLACE VIEW ${view}`), `migration 215 must define ${view}`);
  }
  assert.match(sql, /GRANT SELECT ON[\s\S]*api\.match_forecast_log_meta[\s\S]*TO vega_read;/);
  assert.match(sql, /SELECT ops\.track_data_changes\(\);/);

  const restorePy = fs.readFileSync(RESTORE_PY, "utf8");
  assert.ok(restorePy.includes('"215_perf_read_api_hotpaths.sql"'), "open_matchday_restore.REVIEWED_SCHEMAS must list 215");
});

test("rankings.mjs uses lean *_keys views for COUNT(*) and page_keys with strict data-versions declaration", async () => {
  const queries = [];
  const read = async (sql) => {
    queries.push(sql);
    if (sql === VERSION_SQL) return [{ version: "v1" }];
    if (sql.includes("FROM api.award_race")) {
      return [{
        rank: 1, player_id: "p_1xKTvn", name: "Test Player", position: "winger", score: 80.1,
        individual: 1200, collective: 0.5, fair_play: -0.1, level: 700,
        individual_score: 0.9, collective_score: 0.5, fair_play_score: 0.6, fair_play_covered: true,
        version: "vega-award-v2.2", computed_at: "2026-12-06T00:00:00Z", total: 9000,
      }];
    }
    if (sql.includes("FROM api.player_levels")) {
      return [{
        rank: 1, position_rank: 1, player_id: "p_1xKTvn", name: "Test Player", position: "winger",
        score: 82.0, level: 700, own: 400, club: 300, minutes: 2000, eligible: true, linked: true, measured: true,
        universe: "men", version: "vega-level-v10", computed_at: "2026-12-06T00:00:00Z", total: 30000,
      }];
    }
    if (sql.includes("FROM api.power_clubs")) {
      return [{
        rank: 1, team_id: "t_41iFW3", name: "PSG", elo: 1950, elo_change: 40, matches: 20,
        last_match_at: "2026-12-05T20:00:00Z", method_version: "v8", computed_at: "2026-12-06T00:00:00Z",
        reference_level: 1500, total: null,
      }];
    }
    if (sql.includes("FROM api.power_players")) {
      return [{
        rank: 1, role_rank: 1, player_id: "p_1xKTvn", name: "Test Player", role: "winger",
        score: 85.0, matches: 20, minutes: 1800, eligible: true, linked: true, universe: "men",
        method_version: "v8", computed_at: "2026-12-06T00:00:00Z", total: 25000,
      }];
    }
    return [];
  };

  const versioned = createDataVersions(read, { strict: true });
  const route = createRankingRoute(read, { versioned });

  for (const [url, leanView] of [
    ["https://api.test/api/rankings/award?season=2026/2027&limit=30", "api.award_race_keys"],
    ["https://api.test/api/rankings/level?season=2026/2027&limit=50", "api.player_levels_keys"],
    ["https://api.test/api/rankings/power?kind=clubs&season=2026/2027&limit=200", "api.power_clubs_keys"],
    ["https://api.test/api/rankings/power?kind=players&scope=all&season=2026/2027&limit=50", "api.power_players_keys"],
  ]) {
    queries.length = 0;
    const req = new Request(url);
    const parsed = new URL(url);
    const res = await route(req, parsed.pathname, parsed.searchParams);
    assert.equal(res.status, 200, url);
    const dataSql = queries.find((q) => q !== VERSION_SQL);
    assert.ok(dataSql.includes(leanView), `${url} must query lean view ${leanView}`);
    assert.ok(dataSql.includes("page_keys AS MATERIALIZED"), `${url} must pick page_keys before joining display views`);
    if (url.includes("kind=clubs")) {
      assert.doesNotMatch(dataSql, /count\(\*\)\s+OVER\s*\(\)/i, "power clubs must not run count(*) OVER ()");
    }
  }
});

test("matches.mjs fixturePage pushes indexed season_id pruning onto core.matches", async () => {
  const queries = [];
  const read = async (sql) => {
    queries.push(sql);
    return [{ generation: "1", published_at: "2026-12-06T00:00:00Z", rows: [] }];
  };
  const route = createMatchRoute(read);
  const req = new Request("https://api.test/api/fixtures?season=2026/2027&limit=50");
  const res = await route(req, "/api/fixtures", new URL(req.url).searchParams);
  assert.equal(res.status, 200);
  assert.match(
    queries[0],
    /f\.season_id=ANY\(ARRAY\(SELECT DISTINCT e\.season_id FROM api\.edition_keys e WHERE e\.season=ANY\(\$1::text\[\]\) OR e\.native_label=ANY\(\$1::text\[\]\)\)\)/,
  );
});

test("home.mjs and home-local validators use lean forecast & power run metadata views", async () => {
  const homeQueries = [];
  const homeRead = async (sql) => {
    homeQueries.push(sql);
    if (sql.includes("/*vega:v2:home*/")) {
      return [{ generation: "1", published_at: "2026-12-06T00:00:00Z", records: {} }];
    }
    return [{ editions: [], extra: [], season_id: 2026, ids: [1] }];
  };
  const homeRoute = createHomeReadRoute(homeRead, () => Date.parse("2026-12-06T12:00:00Z"));
  const homeReq = new Request("https://api.test/api/read/home?season=2026/2027&leagues=l_3FJFUl");
  await homeRoute(homeReq, "/api/read/home", new URL(homeReq.url).searchParams);
  const homeVerSql = homeQueries[0];
  assert.ok(homeVerSql.includes("api.match_forecasts_meta"));
  assert.ok(homeVerSql.includes("api.match_forecast_log_meta"));
  assert.ok(homeVerSql.includes("api.power_run_times"));
  assert.ok(homeVerSql.includes("api.power_clubs_keys"));
  assert.doesNotMatch(homeVerSql, /FROM api\.match_forecast_log\b/);
  assert.doesNotMatch(homeVerSql, /FROM api\.power_clubs\b/);

  const localQueries = [];
  const localRead = async (sql) => {
    localQueries.push(sql);
    if (sql.includes("home-local-competitions")) {
      return [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA", kind: "league", competition_season_id: 1, season_id: 2026, is_current: true, level: 1700 }];
    }
    if (sql.includes("/*vega:v2:home-local*/")) {
      return [{ generation: "1", published_at: "2026-12-06T00:00:00Z", window: null, matches: [], table: null }];
    }
    return [{ editions: [], extra: [] }];
  };
  const localRoute = createHomeLocalRoute(localRead, () => Date.parse("2026-12-06T12:00:00Z"));
  const localReq = new Request("https://api.test/api/read/home-local?season=2026/2027&country=FRA");
  await localRoute(localReq, "/api/read/home-local", new URL(localReq.url).searchParams);
  const localVerSql = localQueries[1];
  assert.ok(localVerSql.includes("api.match_forecasts_meta"));
  assert.ok(localVerSql.includes("api.match_forecast_log_meta"));
  assert.doesNotMatch(localVerSql, /FROM api\.match_forecast_log\b/);
});

test("players.mjs uses lean key & run timestamp views instead of 8-table ranking views", async () => {
  const params = new URLSearchParams("season=2026/2027&leagues=all&sort=score");
  const { sql } = playerRollupQuery(parsePlayerRead(params), params, { seasonId: 2026, ids: [1] });
  assert.ok(sql.includes("FROM api.player_levels_keys"));
  assert.ok(sql.includes("FROM api.power_players_keys"));
  assert.doesNotMatch(sql, /FROM api\.player_levels\b/);
  assert.doesNotMatch(sql, /FROM api\.power_players\b/);

  const queries = [];
  const read = async (sql) => {
    queries.push(sql);
    if (sql.includes("AS power_at")) {
      return [{ season_id: 2026, ids: [1], pub_gen: "1", editions: [], list: [0, 0, 0, 0], power_at: null }];
    }
    return [{ generation: "1", published_at: "2026-12-06T00:00:00Z", total: 0, players: [], teams: [], power: [] }];
  };
  const route = createPlayerReadRoute(read, () => Date.parse("2026-12-06T12:00:00Z"));
  const req = new Request("https://api.test/api/read/players?season=2026/2027&leagues=all");
  const res = await route(req, "/api/read/players", new URL(req.url).searchParams);
  assert.equal(res.status, 200);
  const dirSql = queries.find((q) => q.includes("AS power_at"));
  assert.ok(dirSql.includes("api.power_run_times"));
  assert.ok(dirSql.includes("api.level_run_times"));
  assert.doesNotMatch(dirSql, /FROM api\.power_players\b/);
  assert.doesNotMatch(dirSql, /FROM api\.player_levels\b/);
});

test("nations.mjs declares and joins lean api.power_clubs_keys", async () => {
  assert.ok(NATIONS_SPEC.reads.includes("api.power_clubs_keys"));
  assert.ok(!NATIONS_SPEC.reads.includes("api.power_clubs"));

  const queries = [];
  const read = async (sql) => {
    queries.push(sql);
    if (sql === VERSION_SQL) return [{ version: "v1" }];
    return [];
  };
  const versioned = createDataVersions(read, { strict: true });
  const route = createNationRoute(read, { versioned });
  const req = new Request("https://api.test/api/nations?season=2026/2027");
  const res = await route(req, "/api/nations", new URL(req.url).searchParams);
  assert.equal(res.status, 200);
  const dataSql = queries.find((q) => q !== VERSION_SQL);
  assert.ok(dataSql.includes("LEFT JOIN api.power_clubs_keys"));
  assert.doesNotMatch(dataSql, /api\.power_clubs\b/);
});

test("217_perf_players_and_clubs.sql declares lock_timeout, covering indexes, lean views, grants, and REVIEWED_SCHEMAS", () => {
  const sql = fs.readFileSync(SQL_217, "utf8");
  assert.match(sql, /SET LOCAL lock_timeout = '3s';/);
  assert.doesNotMatch(sql, /^--\s*vega:online\b/m, "index migration on core.*/agg.* must not be marked vega:online");

  for (const idx of [
    "lineup_players_player_season",
    "player_match_stats_player_season_match",
    "player_list_teams_season_player_cover",
    "player_list_positions_season_player_cover",
    "player_list_teams_season_edition_team_cover",
    "player_list_positions_season_edition_cover",
  ]) {
    assert.ok(sql.includes(idx), `migration 217 must create index ${idx}`);
  }

  for (const view of ["api.match_shots", "api.match_player_summary", "api.club_directory_sides"]) {
    assert.ok(sql.includes(`CREATE OR REPLACE VIEW ${view}`), `migration 217 must define ${view}`);
  }
  assert.match(sql, /GRANT SELECT ON[\s\S]*api\.club_directory_sides[\s\S]*TO vega_read;/);
  assert.match(sql, /SELECT ops\.track_data_changes\(\);/);

  const restorePy = fs.readFileSync(RESTORE_PY, "utf8");
  assert.ok(restorePy.includes('"217_perf_players_and_clubs.sql"'), "open_matchday_restore.REVIEWED_SCHEMAS must list 217");
});

test("actors.mjs eliminates correlated api.fixtures subqueries, 8-table freshness scans, and per-row api.public_id()", async () => {
  const scope = { season: "2026/2027", leagueIds: null };
  const resolved = { seasonId: 2026, ids: [], actorId: 42 };
  const page = { page: 1, limit: 25, offset: 0 };

  const clubFull = actorQuery("club", scope, "t_32jSEF", new Set(["appearances", "shots"]), page, null, resolved, { detail: "full" });
  assert.ok(clubFull.sql.includes("context_team_matches AS MATERIALIZED"), "must compute context team stats via set-based CTE");
  assert.ok(clubFull.sql.includes("actor_appearances AS MATERIALIZED"), "must materialize appearances once for both payload and player_scores");
  assert.ok(clubFull.sql.includes("FROM api.match_player_summary"), "full record players aggregate must use lean api.match_player_summary");
  assert.doesNotMatch(clubFull.sql, /api\.public_id\(/, "club actor query must not call SECURITY DEFINER api.public_id()");
  assert.equal((clubFull.sql.match(/FROM api\.fixtures\b/g) || []).length, 1, "api.fixtures must only execute for final page CTE `f`");

  const playerFull = actorQuery("player", scope, "p_2e0FPo", new Set(["appearances", "shots"]), page, null, resolved, { detail: "full" });
  assert.ok(playerFull.sql.includes("FROM api.player_match_keys"), "player candidates must use api.player_match_keys");
  assert.doesNotMatch(playerFull.sql, /api\.public_id\(/, "player actor query must not call SECURITY DEFINER api.public_id()");
  assert.equal((playerFull.sql.match(/FROM api\.fixtures\b/g) || []).length, 1, "player query must only read api.fixtures for page `f`");

  // Versioned actor routes must use lean freshness & home_match_dates / player_match_keys
  const queries = [];
  const read = async (sql) => {
    queries.push(sql);
    if (sql.includes("api.internal_id")) return [{ season_id: 2026, ids: [1], actor: 42 }];
    if (sql.includes("AS editions")) return [{ editions: [], extra: null }];
    return [{ generation: "1", total: 0, fixtures: [], records: [], appearances: [], teams: [], competitions: [], player_scores: {} }];
  };
  const route = createActorRoute(read, { clock: () => Date.parse("2026-12-06T12:00:00Z") });

  queries.length = 0;
  const clubRes = await route(
    new Request("https://api.test/api/read/club?season=2026/2027&leagues=all&team=t_32jSEF&include=appearances"),
    "/api/read/club",
    new URLSearchParams("season=2026/2027&leagues=all&team=t_32jSEF&include=appearances"),
  );
  assert.equal(clubRes.status, 200);
  const clubVerSql = queries.find((q) => q.includes("AS editions"));
  assert.ok(clubVerSql.includes("api.level_run_times"), "club freshness must read api.level_run_times");
  assert.ok(clubVerSql.includes("api.power_run_times"), "club freshness must read api.power_run_times");
  assert.ok(clubVerSql.includes("api.home_match_dates"), "club version & forecasts must read api.home_match_dates");
  assert.doesNotMatch(clubVerSql, /FROM api\.player_levels\b/, "club freshness must not scan 8-table api.player_levels");
  assert.doesNotMatch(clubVerSql, /FROM api\.power_players\b/, "club freshness must not scan 8-table api.power_players");
  assert.doesNotMatch(clubVerSql, /FROM api\.fixtures\b/, "club version & forecasts must not scan 15-table api.fixtures");

  queries.length = 0;
  const playerRes = await route(
    new Request("https://api.test/api/read/player?season=2026/2027&leagues=all&player=p_2e0FPo&detail=summary"),
    "/api/read/player",
    new URLSearchParams("season=2026/2027&leagues=all&player=p_2e0FPo&detail=summary"),
  );
  assert.equal(playerRes.status, 200);
  const playerVerSql = queries.find((q) => q.includes("AS editions"));
  assert.ok(playerVerSql.includes("api.player_match_keys"), "player version must read api.player_match_keys");
  assert.ok(playerVerSql.includes("api.home_match_dates"), "player version must join api.home_match_dates");
  assert.doesNotMatch(playerVerSql, /FROM api\.player_appearances\b/, "player version must not scan 10-table api.player_appearances");
});

test("match-record.mjs, clubs.mjs, and players.mjs use 217 lean views & HAVING pushdown", () => {
  const cols = matchRecordColumns({ shots: true, players: true, teamStats: true, scoring: true, season: "$1::smallint" });
  assert.ok(cols.includes("x.player_public_id"), "shot fields must use inline player_public_id");
  assert.ok(cols.includes("x.keeper_public_id"), "shot fields must use inline keeper_public_id");
  assert.ok(cols.includes("FROM api.match_player_summary"), "match record players aggregate must use api.match_player_summary");
  assert.doesNotMatch(cols, /api\.public_id\(/, "matchRecordColumns must not call api.public_id()");

  const clubParams = new URLSearchParams("season=2026/2027&leagues=all&page=1&limit=24");
  const { sql: clubSql } = clubReadQuery(parseClubRead(clubParams), clubParams, { seasonId: 2026, ids: [1, 2] });
  assert.ok(clubSql.includes("FROM api.club_directory_sides"), "dirty_sides must read lean api.club_directory_sides");
  assert.doesNotMatch(clubSql, /FROM api\.club_match_sides\b/, "non-analysis /api/read/clubs must not scan 16-table api.club_match_sides");

  const cohortParams = new URLSearchParams("season=2026/2027&leagues=all&detail=profile&group=O&whole=1&minutes=0&minTotalMinutes=450");
  const { sql: cohortSql } = playerRollupQuery(parsePlayerRead(cohortParams), cohortParams, { seasonId: 2026, ids: [1] });
  assert.match(cohortSql, /aggregates AS MATERIALIZED[\s\S]*HAVING/, "minTotalMinutes>0 must push HAVING into materialized aggregates");
  assert.match(cohortSql, /identities AS[\s\S]*r\.player_id IN\(SELECT player_id FROM aggregates\)/, "early identities must restrict to aggregates survivors");
  assert.match(cohortSql, /position_totals AS[\s\S]*r\.player_id IN\(SELECT player_id FROM aggregates\)/, "early position_totals must restrict to aggregates survivors");

  const minAvgParams = new URLSearchParams("season=2026/2027&leagues=all&minutes=60");
  const { sql: minAvgSql } = playerRollupQuery(parsePlayerRead(minAvgParams), minAvgParams, { seasonId: 2026, ids: [1] });
  assert.match(minAvgSql, /nullif\(sum\(r\.matches\)::int,0\)/, "minutes HAVING must guard against division by zero with nullif()");
});
