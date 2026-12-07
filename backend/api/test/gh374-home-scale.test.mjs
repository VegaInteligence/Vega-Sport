// GH #374 / VI-197: /api/read/home?leagues=all scale, query plan & parity E2E tests (red-before-code).
// Failure modes: docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md (GH374-1, GH374-2).
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import pg from "pg";
import { createReader } from "../src/db.mjs";
import { createHandler } from "../src/handler.mjs";
import { homeReadQuery } from "../src/routes/home.mjs";
import { context, get, skip } from "./context.mjs";

async function withAdminDb(fn) {
  const client = new pg.Client({ connectionString: process.env.VEGA_V2_API_NODE_TEST_DSN });
  await client.connect();
  try {
    return await fn(client);
  } finally {
    await client.end();
  }
}

function collectNodes(plan, out = []) {
  if (!plan) return out;
  out.push(plan);
  for (const child of plan.Plans || []) collectNodes(child, out);
  return out;
}

test("GH374-1: homeReadQuery avoids full-season api.fixtures materialization and prunes partitions & scans", () => {
  const { sql } = homeReadQuery(
    { scope: { season: "2026/2027", leagueIds: null }, archive: false },
    new URLSearchParams({ season: "2026/2027", leagues: "all" }),
    Date.parse("2026-12-04T12:00:00Z"),
    { seasonId: 2026, ids: [101, 102, 103] },
  );
  assert.doesNotMatch(sql, /fixture_source AS MATERIALIZED/, "homeReadQuery must not materialize all season api.fixtures");
  assert.doesNotMatch(sql, /\bfixtures AS MATERIALIZED/, "homeReadQuery must not copy all season fixtures into a full-season CTE");
  assert.doesNotMatch(sql, /\bmatches AS MATERIALIZED/, "homeReadQuery must not copy all finished fixtures into a full-season CTE");
  assert.doesNotMatch(sql, /window_fixtures AS MATERIALIZED/, "GH374-5: must not join api.fixtures across all window matches before ranking");
  assert.match(sql, /api\.season_finished_matches/, "last_finished must use lean api.season_finished_matches");
  assert.doesNotMatch(sql, /SELECT m\.kickoff,m\.local_day FROM api\.season_finished_matches/, "last_finished must select only m.kickoff for Index-Only Scan on matches_finished_season_kickoff");
  assert.match(sql, /api\.home_forecast_log/, "liveForecastSql must use lean zero-join api.home_forecast_log");
  assert.doesNotMatch(sql, /FROM api\.match_forecast_log\b/, "homeReadQuery must not join 5-table api.match_forecast_log");
  assert.match(sql, /api\.home_match_dates/, "GH374-5: window_raw and next_change_kickoffs must use zero-extra-join api.home_match_dates");
  assert.match(sql, /api\.home_window_matches/, "GH374-5: dirty league_sides must use lean api.home_window_matches");
  assert.match(sql, /api\.home_team_names/, "GH374-5: window team name checks must use pure api.home_team_names (no provider_ids)");
  assert.match(sql, /api\.home_team_profiles/, "GH374-5: dirty team profiles must be resolved once per distinct team via api.home_team_profiles");
  assert.match(sql, /featured_club_keys AS MATERIALIZED/, "GH374-5: featured clubs must resolve only lists.clubs via internal_id instead of probing provider_ids for every window team");
  assert.doesNotMatch(sql, /window_team_keys AS MATERIALIZED/, "GH374-5: must not probe core.provider_ids for every window team");
  assert.match(sql, /ga\.match_id=\(SELECT match_id FROM featured\)/, "GH374-5: best_featured must pin home_graded_appearances to the single featured match");
  assert.match(sql, /api\.home_weekly_grades/, "GH374-5: week_apps must read lean api.home_weekly_grades without joining core.player_match_stats for every appearance");
  assert.match(sql, /api\.home_graded_appearances/, "weekly_shortlist must resolve tie-break goals via api.home_graded_appearances only for shortlist rows");
  assert.match(sql, /api\.home_player_names/, "weekly_shortlist must resolve names via api.home_player_names only for shortlist rows");
  assert.match(sql, /FROM api\.player_grade_editions e WHERE e\.season_id=\$\d+::smallint AND e\.competition_season_id=ANY/, "player_grade_editions must pin season_id to use PK index");
  assert.match(sql, /season_stats AS MATERIALIZED/, "GH374-5: season_stats must aggregate home_season_players without joining all player_grade_editions upfront");
  assert.doesNotMatch(sql, /SELECT match_id FROM billboard_window UNION SELECT match_id FROM upcoming_candidates/, "GH374-5: importance must not run on all unranked upcoming_candidates");
  assert.match(sql, /base_showcase_weight/, "weekly must compute base_showcase_weight before probing api.match_shots in featured");
  assert.doesNotMatch(sql, /api\.home_weight_v1\('showcase'/, "Match of the Week base_showcase_weight must use the balanced stakes+spectacle formula rather than pre-match-only showcase v1");
  assert.match(sql, /2\*least\(\(m\.score_home\)::int,\(m\.score_away\)::int,3\)/, "base_showcase_weight must factor in on-pitch two-way scoring and spectacle");
  assert.match(sql, /FROM api\.match_shots sh WHERE sh\.season_id=\$\d+::smallint/, "featured shot probe must pin season_id at plan time");
  assert.match(sql, /api\.home_period\([^\n]+,3650\)/, "period must keep the latest played week of the season without a 14-day cutoff");
  assert.match(sql, /featured_curr_worth AS MATERIALIZED/, "featured must evaluate current-week worthiness before falling back to prev_featured");
  assert.match(sql, /JOIN LATERAL \(SELECT 1 FROM api\.match_shots sh WHERE sh\.season_id=\$\d+::smallint AND sh\.match_id=c\.match_id LIMIT 1\) sh ON true/, "featured worthiness must probe api.match_shots via bounded LATERAL LIMIT 1 instead of Hash Semi Join");
  assert.doesNotMatch(sql, /EXISTS\(SELECT 1 FROM api\.match_shots\b/, "featured_curr_raw must use LEFT JOIN LATERAL LIMIT 1 instead of bare EXISTS(api.match_shots)");
  assert.match(sql, /LEFT JOIN LATERAL \(SELECT 1 AS has_shots FROM api\.match_shots sh WHERE sh\.season_id=\$\d+::smallint AND sh\.match_id=w\.match_id LIMIT 1\) sh ON true/, "featured_curr_raw must use bounded LEFT JOIN LATERAL LIMIT 1");
  assert.match(sql, /prev_editions AS MATERIALIZED/, "previous-week fallback must scope prev_window_raw to Top 7 + UEFA when prestige scope matches");
  assert.match(sql, /potw_curr_worth AS MATERIALIZED/, "potw must evaluate current-week worthiness independently before falling back to prev_potw");
  assert.match(sql, /prev_need AS MATERIALIZED/, "previous-week fallback CTEs must short-circuit when current week already has worth-showing MOTW and POTW");
  const { sql: archiveSql } = homeReadQuery(
    { scope: { season: "2026/2027", leagueIds: null }, archive: true },
    new URLSearchParams({ season: "2026/2027", leagues: "all", archive: "1" }),
    Date.parse("2026-12-04T12:00:00Z"),
    { seasonId: 2026, ids: [101, 102, 103] },
  );
  assert.doesNotMatch(archiveSql, /prev_window_raw|prev_need|featured_curr_worth/, "archive=1 must omit live previous-week fallback CTEs completely");
  assert.doesNotMatch(archiveSql, /EXISTS\(SELECT 1 FROM api\.match_shots\b/, "archive featured must use LEFT JOIN LATERAL LIMIT 1 instead of bare EXISTS(api.match_shots)");
  assert.doesNotMatch(sql, /FROM api\.match_sides s WHERE s\.season_id=f\.season_id/, "records must pass bound season_id to matchRecordColumns");
  // SITE-SPEED-12 structural contract preserved.
  const cleanStart = sql.indexOf("clean_ranked AS");
  const dirtyStart = sql.indexOf("league_sides AS");
  assert.ok(cleanStart >= 0 && dirtyStart > cleanStart, "clean_ranked AS ... league_sides AS order must stay intact");
  const cleanSection = sql.slice(cleanStart, dirtyStart);
  assert.match(cleanSection, /SELECT se\.competition_season_id FROM scope_editions se/, "clean_ranked must push title_race/UEFA + non-dirty edition IDs into api.edition_table_form");
  assert.match(sql, /scoped_competitions AS MATERIALIZED/, "homeReadQuery must materialize api.competitions once per scope instead of scanning it 3 times");
  assert.equal((sql.match(/FROM api\.competitions\b/g) || []).length, 1, "api.competitions must appear only once in homeReadQuery");
  const dirtyLeagueSides = sql.slice(dirtyStart, sql.indexOf("league_teams AS"));
  assert.doesNotMatch(dirtyLeagueSides, /FROM api\.fixtures/, "GH374-5: dirty league_sides must not scan 15-join api.fixtures");
  // PR #375 Codex P2 (4801731147): 199_home_read_performance.sql creates an index on core.matches (SHARE lock)
  // and must NOT carry `-- vega:online`, so deploy.sh stops collection services before running it.
  const mig199Path = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../sql/199_home_read_performance.sql");
  const mig199Sql = fs.readFileSync(mig199Path, "utf8");
  assert.doesNotMatch(mig199Sql, /^\s*--\s*vega:online\b/m, "199_home_read_performance.sql builds a blocking core.matches index and must not be marked -- vega:online");
  // GH374-5: 201_home_read_ultra.sql builds covering indexes on agg.* (SHARE lock) and must NOT carry `-- vega:online`,
  // so deploy.sh stops collection services before running it (same rule as 199_home_read_performance.sql).
  const mig201Path = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../sql/201_home_read_ultra.sql");
  assert.ok(fs.existsSync(mig201Path), "201_home_read_ultra.sql must exist");
  const mig201Sql = fs.readFileSync(mig201Path, "utf8");
  assert.doesNotMatch(mig201Sql, /^\s*--\s*vega:online\b/m, "201_home_read_ultra.sql creates covering indexes and must NOT be marked -- vega:online");
  assert.match(mig201Sql, /player_season_stats_home_leaders/, "201_home_read_ultra.sql must create covering index player_season_stats_home_leaders");
  assert.match(mig201Sql, /player_grade_editions_home_leaders/, "201_home_read_ultra.sql must create covering index player_grade_editions_home_leaders");
  assert.match(mig201Sql, /player_match_grades_home_week/, "201_home_read_ultra.sql must create covering index player_match_grades_home_week");
  assert.match(mig201Sql, /player_match_stats_home_weekly/, "PR #378 Codex P2 (4803225610): 201_home_read_ultra.sql must create covering index player_match_stats_home_weekly for live minutes_played >= 60");
  // 216_home_read_timeout_and_freshness.sql creates an index on core.matches (SHARE lock) and must NOT carry `-- vega:online`.
  const mig216Path = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../sql/216_home_read_timeout_and_freshness.sql");
  assert.ok(fs.existsSync(mig216Path), "216_home_read_timeout_and_freshness.sql must exist");
  const mig216Sql = fs.readFileSync(mig216Path, "utf8");
  assert.doesNotMatch(mig216Sql, /^\s*--\s*vega:online\b/m, "216_home_read_timeout_and_freshness.sql builds an index on core.matches and must NOT be marked -- vega:online");
  assert.match(mig216Sql, /matches_finished_season_kickoff/, "216 must create covering expression index matches_finished_season_kickoff");
  assert.match(mig216Sql, /CREATE OR REPLACE VIEW api\.home_forecast_log/, "216 must create lean api.home_forecast_log view");
  assert.match(mig216Sql, /m\.season_id = e\.season_id/, "216 must partition-prune api.home_internationals via m.season_id = e.season_id");
  assert.match(mig216Sql, /AT TIME ZONE 'UTC'\)::date\) BETWEEN start_day - 1 AND end_day \+ 1/, "216 must push UTC-day range into matches_season_utc_day in api.home_internationals");
});

test("GH374-2: /api/read/home parity across scopes, archive, dirty fallback, UCL raceOpen, empty scope and generation fence", { skip }, async () => {
  const baseAll = await get("/api/read/home?season=2025/2026&leagues=all");
  assert.equal(baseAll.response.status, 200);
  const d = baseAll.body.data;
  assert.equal(d.resultCount, 5);
  assert.equal(d.featured.id, "m_aaaaa1");
  assert.equal(d.bestOfFeatured.id, "m_aaaaa1:p_aaaab1");
  assert.equal(d.potw.id, "m_aaaaa4:p_aaaab4");
  assert.equal(d.potwMatch.id, "m_aaaaa4");
  assert.deepEqual(d.potwRecent.map((a) => a.id), ["m_aaaaa1:p_aaaab4", "m_aaaaa4:p_aaaab4"]);
  assert.deepEqual(d.others.map((a) => a.id), ["m_aaaaa1:p_aaaab1", "m_aaaaa2:p_aaaab3", "m_aaaaa1:p_aaaab2"]);
  assert.deepEqual(d.otherMatches.map((m) => m.id), ["m_aaaaa1", "m_aaaaa2"]);
  assert.equal(d.raceOpen, false);

  // Single league, archive, empty scope, and mismatched generation (409).
  const single = await get("/api/read/home?season=2025/2026&leagues=l_3FJFUl");
  assert.equal(single.response.status, 200);
  assert.deepEqual(single.body.data.results, d.results);

  const arch = await get("/api/read/home?season=2025/2026&leagues=all&archive=1");
  assert.equal(arch.response.status, 200);
  assert.equal(arch.body.data.period.current, false);
  assert.equal(arch.body.data.resultCount, 5);

  const none = await get("/api/read/home?season=2025/2026&leagues=none");
  assert.equal(none.response.status, 200);
  assert.equal(none.body.data.resultCount, 0);
  assert.deepEqual(none.body.data.competitions, []);

  const wrongGen = await get("/api/read/home?season=2025/2026&leagues=all&generation=999999999");
  assert.equal(wrongGen.response.status, 409);

  // Clean vs dirty edition parity.
  await withAdminDb((db) => db.query("SELECT ops.refresh_editions()"));
  const clean = await get("/api/read/home?season=2025/2026&leagues=all");
  await withAdminDb((db) => db.query("INSERT INTO ops.dirty_editions(competition_season_id) VALUES (1) ON CONFLICT DO NOTHING"));
  try {
    const dirty = await get("/api/read/home?season=2025/2026&leagues=all");
    assert.equal(dirty.response.status, 200);
    assert.deepEqual(dirty.body.data.tables, clean.body.data.tables);
    assert.deepEqual(dirty.body.data.ranks, clean.body.data.ranks);
    assert.deepEqual(dirty.body.data.streak, clean.body.data.streak);
    assert.deepEqual(dirty.body.data.defences, clean.body.data.defences);
  } finally {
    await withAdminDb((db) => db.query("DELETE FROM ops.dirty_editions WHERE competition_season_id = 1"));
  }

  // PR #378 Codex P2 (4803225610): weekly eligibility must follow current core.player_match_stats.minutes_played
  // (not stale agg.player_match_grades.minutes) BEFORE deduplication & shortlist ranking.
  // Case A: player corrected 59 -> 60 in player_match_stats while grade still says 59 must qualify and win POTW & bestOfFeatured.
  // Case B: player corrected 60 -> 59 in player_match_stats while grade still says 60 (even with higher z) must be excluded
  //         before ranking so valid players are never displaced from potw/others/bestOfFeatured.
  const origMinutes = await withAdminDb(async (db) => {
    const { rows } = await db.query(
      `SELECT pms.match_id, pms.player_id, pms.minutes_played, g.minutes AS grade_minutes, g.z, api.public_id('player', pms.player_id) AS player_key
       FROM core.player_match_stats pms
       JOIN agg.player_match_grades g ON g.season_id=pms.season_id AND g.match_id=pms.match_id AND g.player_id=pms.player_id
       WHERE pms.season_id=2025 AND pms.match_id=api.internal_id('match','m_aaaaa1')
       ORDER BY g.z DESC LIMIT 2`,
    );
    assert.equal(rows.length, 2, "expected at least 2 graded players in m_aaaaa1");
    await db.query(
      "UPDATE core.player_match_stats SET minutes_played=59 WHERE season_id=2025 AND match_id=$1 AND player_id=$2",
      [rows[0].match_id, rows[0].player_id],
    );
    await db.query(
      "UPDATE agg.player_match_grades SET minutes=60, z=9.5 WHERE season_id=2025 AND match_id=$1 AND player_id=$2",
      [rows[0].match_id, rows[0].player_id],
    );
    await db.query(
      "UPDATE core.player_match_stats SET minutes_played=60 WHERE season_id=2025 AND match_id=$1 AND player_id=$2",
      [rows[1].match_id, rows[1].player_id],
    );
    await db.query(
      "UPDATE agg.player_match_grades SET minutes=59, z=8.5 WHERE season_id=2025 AND match_id=$1 AND player_id=$2",
      [rows[1].match_id, rows[1].player_id],
    );
    return rows;
  });
  try {
    const corrected = await get("/api/read/home?season=2025/2026&leagues=all");
    assert.equal(corrected.response.status, 200);
    const cd = corrected.body.data;
    assert.equal(
      cd.potw?.playerId,
      origMinutes[1].player_key,
      "Codex P2 (4803225610): appearance with minutes_played=60 and stale g.minutes=59 must qualify and win POTW",
    );
    assert.equal(
      cd.bestOfFeatured?.playerId,
      origMinutes[1].player_key,
      "Codex P2 (4803225610): appearance with minutes_played=60 and stale g.minutes=59 must qualify for bestOfFeatured",
    );
    assert.notEqual(
      cd.potw?.playerId,
      origMinutes[0].player_key,
      "Codex P2 (4803225610): appearance with minutes_played=59 and stale g.minutes=60 must be excluded from POTW",
    );
    assert.ok(
      !(cd.others || []).some((o) => o.id === `m_aaaaa1:${origMinutes[0].player_key}`),
      "Codex P2 (4803225610): ineligible appearance m_aaaaa1 (minutes_played=59, stale g.minutes=60) must be excluded before deduplication",
    );
    assert.ok(
      (cd.others || []).some((o) => o.playerId === origMinutes[0].player_key && o.id !== `m_aaaaa1:${origMinutes[0].player_key}`),
      "Codex P2 (4803225610): excluding m_aaaaa1 before DISTINCT ON(player_id) must preserve the player's other eligible weekly match in others",
    );
  } finally {
    await withAdminDb(async (db) => {
      for (const r of origMinutes) {
        await db.query(
          "UPDATE core.player_match_stats SET minutes_played=$1 WHERE season_id=2025 AND match_id=$2 AND player_id=$3",
          [r.minutes_played, r.match_id, r.player_id],
        );
        await db.query(
          "UPDATE agg.player_match_grades SET minutes=$1, z=$2 WHERE season_id=2025 AND match_id=$3 AND player_id=$4",
          [r.grade_minutes, r.z, r.match_id, r.player_id],
        );
      }
    });
  }
});

test("GH374-1: /api/read/home?leagues=all EXPLAIN stays indexed with zero temp spills at multi-edition multi-season scale", { skip }, async () => {
  // Seed realistic multi-edition / multi-season volume (40 editions x 2 seasons = 7,680 extra matches + 16,000 player_grade_editions).
  await withAdminDb(async (db) => {
    await db.query(`
      INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025') ON CONFLICT DO NOTHING;
      WITH new_comps AS (
        INSERT INTO core.competitions(name, country_code, kind)
        SELECT 'Scale League ' || g, 'FRA', 'league'
        FROM generate_series(1, 40) g
        RETURNING id
      ), numbered_comps AS (
        SELECT id, row_number() OVER (ORDER BY id) AS rn FROM new_comps
      ), ins_p AS (
        INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
        SELECT 'competition', 'pitchapi', 'l_sc' || lpad(rn::text, 4, '0'), id, true FROM numbered_comps
      ), ins_eds AS (
        INSERT INTO core.competition_seasons(competition_id, season_id, native_label)
        SELECT c.id, s.sid, s.sid || '/' || (s.sid + 1)
        FROM numbered_comps c CROSS JOIN (VALUES (2024::smallint), (2025::smallint)) s(sid)
        RETURNING id, competition_id, season_id
      ), ins_teams AS (
        INSERT INTO core.teams(name, country_code)
        SELECT 'Scale FC ' || g, 'FRA' FROM generate_series(1, 400) g
        RETURNING id
      ), nt AS (
        SELECT id, row_number() OVER (ORDER BY id) AS rn FROM ins_teams
      ), ins_tp AS (
        INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
        SELECT 'team', 'pitchapi', 't_sc' || lpad(rn::text, 4, '0'), id, true FROM nt
      )
      INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, kickoff_at, status, home_score, away_score, source)
      SELECT e.id, e.season_id,
        t1.id, t2.id,
        (CASE WHEN e.season_id = 2025 THEN DATE '2025-08-01' ELSE DATE '2024-08-01' END) + ((g * 3) % 260),
        ((CASE WHEN e.season_id = 2025 THEN DATE '2025-08-01' ELSE DATE '2024-08-01' END) + ((g * 3) % 260) + time '18:00') AT TIME ZONE 'UTC',
        CASE WHEN ((CASE WHEN e.season_id = 2025 THEN DATE '2025-08-01' ELSE DATE '2024-08-01' END) + ((g * 3) % 260)) < DATE '2025-09-06' THEN 'finished'::core.match_status ELSE 'not_started'::core.match_status END,
        CASE WHEN ((CASE WHEN e.season_id = 2025 THEN DATE '2025-08-01' ELSE DATE '2024-08-01' END) + ((g * 3) % 260)) < DATE '2025-09-06' THEN (g % 4)::smallint ELSE NULL END,
        CASE WHEN ((CASE WHEN e.season_id = 2025 THEN DATE '2025-08-01' ELSE DATE '2024-08-01' END) + ((g * 3) % 260)) < DATE '2025-09-06' THEN ((g + 1) % 3)::smallint ELSE NULL END,
        'pitchapi'
      FROM ins_eds e
      CROSS JOIN generate_series(1, 96) g
      JOIN nt t1 ON t1.rn = ((e.id * 7 + g) % 400) + 1
      JOIN nt t2 ON t2.rn = ((e.id * 7 + g + 1) % 400) + 1;
    `);
    await db.query(`
      WITH new_p AS (
        INSERT INTO core.players(name) SELECT 'Scale Player ' || g FROM generate_series(1, 2000) g RETURNING id
      ), np AS (
        SELECT id, row_number() OVER (ORDER BY id) AS rn FROM new_p
      ), eds AS (
        SELECT id, season_id, row_number() OVER (PARTITION BY season_id ORDER BY id) AS rn
        FROM core.competition_seasons WHERE season_id IN (2024, 2025) AND id > 1
      )
      INSERT INTO agg.player_grade_editions(season_id, competition_season_id, player_id, grade_count, grade_minutes, zm_sum)
      SELECT e.season_id, e.id, p.id, 5, 450, 225.0
      FROM eds e JOIN np p ON p.rn <= 200
      ON CONFLICT DO NOTHING;
    `);
    await db.query(`
      WITH eds AS (
        SELECT id, season_id FROM core.competition_seasons WHERE season_id IN (2024, 2025) AND id > 1
      ), ps AS (
        SELECT id, row_number() OVER (ORDER BY id) AS rn FROM core.players WHERE name LIKE 'Scale Player %'
      ), ts AS (
        SELECT id, row_number() OVER (ORDER BY id) AS rn FROM core.teams WHERE name LIKE 'Scale FC %'
      )
      INSERT INTO agg.player_season_stats(season_id, competition_season_id, player_id, team_id, appearances, starts, minutes, goals_sum, assists_sum, xg_sum, xg_n, xa_sum, xa_n)
      SELECT e.season_id, e.id, p.id, t.id, 10, 10, 900, (p.rn % 12)::int, (p.rn % 8)::int, 4.5, 10, 2.5, 10
      FROM eds e
      JOIN ps p ON p.rn <= 100
      JOIN ts t ON t.rn = ((p.rn) % 400) + 1
      ON CONFLICT DO NOTHING;
    `);
    await db.query("SELECT ops.refresh_editions()");
    await db.query("DELETE FROM ops.dirty_editions");
    await db.query("VACUUM ANALYZE core.matches, core.competition_seasons, core.provider_ids, agg.player_grade_editions, agg.player_season_stats, agg.player_match_grades, agg.edition_table_form");
  });

  // Verify real HTTP response succeeds cleanly at scale (fresh reader so resolveEditions sees newly seeded editions).
  const freshReader = createReader(process.env.VEGA_V2_API_NODE_TEST_DSN, { role: "vega_read" });
  try {
    const freshHandle = createHandler({
      read: freshReader.read,
      mediaBase: "https://media.test/",
      clock: () => context.now,
      versions: { strict: true },
    });
    const res = await freshHandle(new Request("https://api.test/api/read/home?season=2025/2026&leagues=all"));
    assert.equal(res.status, 200);
    const body = await res.json();
    assert.ok(body.data.competitions.length >= 40, `expected >=40 competitions, got ${body.data.competitions.length}`);
    assert.ok(body.data.resultCount >= 5);
  } finally {
    await freshReader.end();
  }

  // Run EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) as production vega_read role with jit=off (matching RDS).
  const editions = await withAdminDb(async (db) => {
    const { rows } = await db.query(
      "SELECT competition_season_id FROM api.edition_keys WHERE season = '2025/2026' ORDER BY competition_season_id",
    );
    return { seasonId: 2025, ids: rows.map((r) => Number(r.competition_season_id)) };
  });
  const q = homeReadQuery(
    { scope: { season: "2025/2026", leagueIds: null }, archive: false },
    new URLSearchParams({ season: "2025/2026", leagues: "all" }),
    context.now,
    editions,
  );

  const explain = await withAdminDb(async (db) => {
    await db.query("SET ROLE vega_read");
    await db.query("SET jit = off");
    await db.query(q.sql, q.values); // warm
    const { rows } = await db.query(`EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ${q.sql}`, q.values);
    return rows[0]["QUERY PLAN"][0];
  });

  const root = explain.Plan;
  const nodes = collectNodes(root);
  const totalTemp = (root["Temp Read Blocks"] || 0) + (root["Temp Written Blocks"] || 0);
  const totalShared = (root["Shared Hit Blocks"] || 0) + (root["Shared Read Blocks"] || 0);

  assert.equal(totalTemp, 0, `homeReadQuery must incur 0 temp disk blocks, got ${totalTemp}`);
  assert.ok(
    nodes.some((n) => n["Index Name"] === "matches_season_utc_day"),
    "homeReadQuery must use matches_season_utc_day index for windowed match lookup",
  );
  assert.ok(
    nodes.some((n) => n["Index Name"] === "player_season_stats_home_leaders"),
    "GH374-5: season_stats must use covering index player_season_stats_home_leaders instead of fetching 400-column heap pages",
  );
  assert.ok(
    !nodes.some((n) => n["Node Type"] === "Seq Scan" && n["Relation Name"] === "player_grade_editions"),
    "homeReadQuery must not Seq Scan agg.player_grade_editions across seasons",
  );
  assert.ok(
    totalShared < 4500,
    `homeReadQuery total shared buffers (${totalShared}) must stay < 4500 (Execution=${explain["Execution Time"]}ms)`,
  );

  // GH374-5: Even when ALL 40+ editions are marked dirty in ops.dirty_editions, shared buffers must stay bounded (< 5000)
  // because dirty filters to title_race_leagues/UEFA first and reads lean api.home_window_matches instead of api.fixtures.
  await withAdminDb((db) =>
    db.query("INSERT INTO ops.dirty_editions(competition_season_id) SELECT id FROM core.competition_seasons WHERE season_id = 2025 ON CONFLICT DO NOTHING"),
  );
  try {
    const dirtyExplain = await withAdminDb(async (db) => {
      await db.query("SET ROLE vega_read");
      await db.query("SET jit = off");
      const { rows } = await db.query(`EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ${q.sql}`, q.values);
      return rows[0]["QUERY PLAN"][0];
    });
    const dirtyRoot = dirtyExplain.Plan;
    const dirtyShared = (dirtyRoot["Shared Hit Blocks"] || 0) + (dirtyRoot["Shared Read Blocks"] || 0);
    const dirtyTemp = (dirtyRoot["Temp Read Blocks"] || 0) + (dirtyRoot["Temp Written Blocks"] || 0);
    assert.equal(dirtyTemp, 0, `dirty homeReadQuery must incur 0 temp disk blocks, got ${dirtyTemp}`);
    assert.ok(
      dirtyShared < 5000,
      `GH374-5: all-dirty homeReadQuery shared buffers (${dirtyShared}) must stay < 5000 (Execution=${dirtyExplain["Execution Time"]}ms)`,
    );
  } finally {
    await withAdminDb((db) => db.query("DELETE FROM ops.dirty_editions"));
  }
});
