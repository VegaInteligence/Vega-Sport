-- Backend BDD, worker & Read API performance optimisations (GH #340 / VI-187; 1 Dec 2026).
-- Failure modes: docs/audits/2026-12-01/perf-backend-failure-modes.md (PERF-BDD-2..7, PERF-WRK-2..3).
-- Not marked online: updates hot views, adds indexes and optimizes archive removal guard trigger.
SET LOCAL lock_timeout = '3s';

-- 1. Transaction-local GUC fast-path for ops.reject_removed_archive_reference() (PERF-BDD-2) --------------------------
-- Migration 182's data_change row triggers ALREADY short-circuit rows 2..N in C via WHEN (current_setting(...) = ''),
-- whereas ops.reject_removed_archive_reference() (141/188/189) stays FOR EACH ROW on partitioned tables and ran an SPI
-- query on every inserted row. Cache per-kind emptiness and last verified ref ID in transaction-local GUCs (auto-reset
-- on COMMIT/ROLLBACK/SAVEPOINT and invalidated by any INSERT/UPDATE/DELETE/TRUNCATE on ops.archive_removals).
CREATE FUNCTION ops.reset_archive_removals_cache()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  PERFORM pg_catalog.set_config('vega.archive_empty_match', '', true);
  PERFORM pg_catalog.set_config('vega.archive_empty_edition', '', true);
  PERFORM pg_catalog.set_config('vega.archive_empty_round', '', true);
  PERFORM pg_catalog.set_config('vega.archive_ok_match', '', true);
  PERFORM pg_catalog.set_config('vega.archive_ok_edition', '', true);
  PERFORM pg_catalog.set_config('vega.archive_ok_round', '', true);
  RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION ops.reset_archive_removals_cache() FROM PUBLIC;

CREATE TRIGGER archive_removals_cache_reset
  AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON ops.archive_removals
  FOR EACH STATEMENT EXECUTE FUNCTION ops.reset_archive_removals_cache();

CREATE OR REPLACE FUNCTION ops.reject_removed_archive_reference()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  fields jsonb;
  wanted text := TG_ARGV[0];
  ref text;
BEGIN
  IF pg_catalog.current_setting('vega.archive_empty_' || wanted, true) = '1' THEN
    RETURN NEW;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM ops.archive_removals r WHERE r.kind = wanted LIMIT 1) THEN
    PERFORM pg_catalog.set_config('vega.archive_empty_' || wanted, '1', true);
    RETURN NEW;
  END IF;
  fields := to_jsonb(NEW);
  ref := fields ->> TG_ARGV[1];
  IF ref IS NULL OR ref = pg_catalog.current_setting('vega.archive_ok_' || wanted, true) THEN
    RETURN NEW;
  END IF;
  IF EXISTS (SELECT 1 FROM ops.archive_removals r WHERE r.kind = wanted AND r.id = ref::bigint) THEN
    RAISE EXCEPTION USING ERRCODE = 'foreign_key_violation',
      MESSAGE = format('%s.%s.%s names archive %s %s, removed by a reviewed plan', TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_ARGV[1], wanted, ref);
  END IF;
  PERFORM pg_catalog.set_config('vega.archive_ok_' || wanted, ref, true);
  RETURN NEW;
END $$;

-- 2. Optimize ops.scoped_data_version (PERF-BDD-7) --------------------------------------------------------------------
-- Single scan of ops.schema_migrations (was 4x) while preserving pg_partition_tree() for GH137A-s partition tracking.
CREATE OR REPLACE FUNCTION ops.scoped_data_version(relations text[], clock text, scopes text[][]) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH mig AS MATERIALIZED (
    SELECT max(m.version) AS head, count(*) AS cnt FROM ops.schema_migrations m
  ),
  wanted AS (SELECT DISTINCT r.relation FROM unnest(relations) AS r(relation)),
  known AS (SELECT w.relation, d.relation IS NOT NULL AS tracked, d.clock FROM wanted w LEFT JOIN ops.data_relations d ON d.relation = w.relation),
  sources AS (
    SELECT s.source, bool_or(s.partitioned) AS partitioned, to_regclass(s.source) AS oid
    FROM ops.data_sources s JOIN wanted w ON w.relation = s.relation GROUP BY s.source),
  scoped AS (
    SELECT scopes[i][1] AS source, scopes[i][2] AS scope FROM generate_subscripts(scopes, 1) x(i)),
  keys AS (
    SELECT s.source, q.scope FROM sources s
    CROSS JOIN LATERAL (
      SELECT DISTINCT k.scope FROM scoped k WHERE k.source = s.source
      UNION ALL
      SELECT '' WHERE NOT EXISTS (SELECT 1 FROM scoped k WHERE k.source = s.source)) q),
  pending AS MATERIALIZED (
    SELECT k.source, k.scope,
      (SELECT count(*) FROM (SELECT 1 FROM ops.data_changes c
        WHERE c.relation = k.source AND c.scope = k.scope LIMIT 10001) w) AS waiting
    FROM keys k),
  counted AS (
    SELECT p.source, p.scope, p.waiting,
      coalesce((SELECT v.version FROM ops.data_versions v WHERE v.relation = p.source AND v.scope = p.scope), 0) + p.waiting AS version
    FROM pending p),
  layouts AS (
    SELECT s.source,
      CASE WHEN s.partitioned THEN coalesce((
        SELECT string_agg(t.relid::oid::text || '.' || c.relfilenode::text || '.' || coalesce(i.xmin::text, '-') || CASE WHEN coalesce(i.inhdetachpending, false) THEN 'p' ELSE '' END, ',' ORDER BY t.relid::oid)
        FROM pg_partition_tree(s.oid) t JOIN pg_class c ON c.oid = t.relid LEFT JOIN pg_inherits i ON i.inhrelid = t.relid), '') ELSE '' END AS layout
    FROM sources s WHERE s.oid IS NOT NULL)
  SELECT CASE
    WHEN NOT EXISTS (SELECT 1 FROM known) OR EXISTS (SELECT 1 FROM known k WHERE NOT k.tracked OR k.clock = 'time')
      OR EXISTS (SELECT 1 FROM sources WHERE oid IS NULL)
      OR scoped_data_version.clock IS NOT NULL AND scoped_data_version.clock <> 'day'
      OR EXISTS (SELECT 1 FROM counted WHERE waiting > 10000)
      OR NOT EXISTS (SELECT 1 FROM ops.data_tracking t, mig
        WHERE t.head IS NOT DISTINCT FROM mig.head AND t.migrations = mig.cnt) THEN NULL
    ELSE encode(sha256(convert_to(json_build_array(
      (SELECT head FROM mig),
      (SELECT cnt FROM mig),
      CASE WHEN scoped_data_version.clock = 'day' OR EXISTS (SELECT 1 FROM known k WHERE k.clock = 'day') THEN to_char(current_date, 'YYYY-MM-DD') END,
      (SELECT json_agg(json_build_array(c.source, c.scope, c.version) ORDER BY c.source, c.scope) FROM counted c),
      (SELECT json_agg(json_build_array(l.source, l.layout) ORDER BY l.source) FROM layouts l))::text, 'UTF8')), 'hex')
  END
$$;
REVOKE ALL ON FUNCTION ops.scoped_data_version(text[], text, text[]) FROM PUBLIC;

-- 3. Autovacuum & fillfactor tuning on all bulk-rewritten agg.* tables (PERF-BDD-3) -----------------------------------
ALTER TABLE agg.team_elo                 SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.team_power               SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_power             SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_power_matches     SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_power_roles       SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_match_grades      SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_level             SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_level_positions   SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_level_cells       SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_award             SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_award_honours     SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_percentiles       SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.team_percentiles         SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_role_scores       SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_similar           SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.team_similar             SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_list_editions     SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_list_teams        SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_list_positions    SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.match_forecasts          SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.season_projections       SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.season_projection_places SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.edition_table_form       SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.club_season_directory    SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.performance_distribution SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.match_zeros              SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.team_game_states         SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);

-- 4. Replace per-row SECURITY DEFINER api.public_id() in hot views & nation functions with LEFT JOIN core.provider_ids (PERF-BDD-4) --
CREATE OR REPLACE VIEW api.power_players AS
SELECT se.label AS season, p.rank, p.role_rank, p.role,
  coalesce(pk.provider_key, 'p_v' || lpad(p.player_id::text, 7, '0')) AS player_id,
  pl.name, ph.source_url AS image_url,
  CASE WHEN p.team_id IS NOT NULL THEN coalesce(tk.provider_key, 't_v' || lpad(p.team_id::text, 7, '0')) END AS team_id,
  t.name AS team, cr.source_url AS team_image_url,
  p.matches, p.minutes, p.total::numeric::float8 AS total, p.rate::numeric::float8 AS rate,
  p.total_percentile::numeric::float8 AS total_percentile, p.rate_percentile::numeric::float8 AS rate_percentile,
  p.score::numeric::float8 AS score, r.finished_at AS computed_at, r.method_version,
  p.finishing_total::numeric::float8 AS finishing_total, p.creation_total::numeric::float8 AS creation_total,
  p.progression_total::numeric::float8 AS progression_total, p.defence_total::numeric::float8 AS defence_total,
  p.retention_total::numeric::float8 AS retention_total, p.shot_stopping_total::numeric::float8 AS shot_stopping_total,
  p.aerial_total::numeric::float8 AS aerial_total, p.depth_total::numeric::float8 AS depth_total,
  p.distribution_total::numeric::float8 AS distribution_total,
  p.finishing_percentile::numeric::float8 AS finishing_percentile, p.creation_percentile::numeric::float8 AS creation_percentile,
  p.progression_percentile::numeric::float8 AS progression_percentile, p.defence_percentile::numeric::float8 AS defence_percentile,
  p.retention_percentile::numeric::float8 AS retention_percentile, p.shot_stopping_percentile::numeric::float8 AS shot_stopping_percentile,
  p.aerial_percentile::numeric::float8 AS aerial_percentile, p.depth_percentile::numeric::float8 AS depth_percentile,
  p.distribution_percentile::numeric::float8 AS distribution_percentile,
  p.season_id, p.player_id AS player_key,
  p.index::numeric::float8 AS index, p.own_total::numeric::float8 AS own_total, p.level_total::numeric::float8 AS level_total,
  p.linked, p.top_division, p.eligible, p.universe, p.in_league, t.is_national IS TRUE AS team_is_national,
  p.index_season::numeric::float8 AS index_season
FROM agg.player_power p
JOIN core.seasons se ON se.id = p.season_id
JOIN core.players pl ON pl.id = p.player_id
LEFT JOIN core.provider_ids pk ON pk.entity_type = 'player' AND pk.provider = 'pitchapi' AND pk.entity_id = p.player_id AND pk.is_current
LEFT JOIN core.assets ph ON ph.id = pl.photo_asset_id
LEFT JOIN core.teams t ON t.id = p.team_id
LEFT JOIN core.provider_ids tk ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = p.team_id AND tk.is_current
LEFT JOIN core.assets cr ON cr.id = t.crest_asset_id
JOIN agg.power_runs r ON r.id = p.run_id
WHERE p.eligible OR p.rank IS NOT NULL;

CREATE OR REPLACE VIEW api.player_levels AS
SELECT se.label AS season, p.season_id, p.player_id AS player_key,
  coalesce(pk.provider_key, 'p_v' || lpad(p.player_id::text, 7, '0')) AS player_id,
  pl.name, ph.source_url AS image_url,
  CASE WHEN p.team_id IS NOT NULL THEN coalesce(tk.provider_key, 't_v' || lpad(p.team_id::text, 7, '0')) END AS team_id,
  t.name AS team, cr.source_url AS team_image_url,
  p.position, p.universe, p.eligible, p.linked, p.minutes::numeric::float8 AS minutes,
  p.level::numeric::float8 AS level, p.own::numeric::float8 AS own, p.blocks::numeric::float8 AS blocks,
  p.starts::numeric::float8 AS starts, p.club::numeric::float8 AS club, p.start_share::numeric::float8 AS start_share,
  p.club_level::numeric::float8 AS club_level, p.score::numeric::float8 AS score, p.rank, p.position_rank,
  r.version, r.finished_at AS computed_at, r.reference_season, p.measured
FROM agg.player_level p
JOIN core.seasons se ON se.id = p.season_id
JOIN core.players pl ON pl.id = p.player_id
LEFT JOIN core.provider_ids pk ON pk.entity_type = 'player' AND pk.provider = 'pitchapi' AND pk.entity_id = p.player_id AND pk.is_current
LEFT JOIN core.assets ph ON ph.id = pl.photo_asset_id
LEFT JOIN core.teams t ON t.id = p.team_id
LEFT JOIN core.provider_ids tk ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = p.team_id AND tk.is_current
LEFT JOIN core.assets cr ON cr.id = t.crest_asset_id
JOIN agg.level_runs r ON r.id = p.run_id;

CREATE OR REPLACE VIEW api.award_race AS
SELECT se.label AS season, a.season_id, a.player_id AS player_key,
  coalesce(pk.provider_key, 'p_v' || lpad(a.player_id::text, 7, '0')) AS player_id,
  pl.name, ph.source_url AS image_url,
  CASE WHEN a.team_id IS NOT NULL THEN coalesce(tk.provider_key, 't_v' || lpad(a.team_id::text, 7, '0')) END AS team_id,
  t.name AS team, cr.source_url AS team_image_url,
  a.position, a.universe, a.eligible, a.linked, a.top_division, a.measured,
  a.individual::numeric::float8 AS individual, a.collective::numeric::float8 AS collective, a.card_points,
  a.fair_play_minutes::numeric::float8 AS fair_play_minutes, a.fair_play::numeric::float8 AS fair_play,
  a.z_individual::numeric::float8 AS z_individual, a.z_collective::numeric::float8 AS z_collective,
  a.z_fair_play::numeric::float8 AS z_fair_play, a.level::numeric::float8 AS level, a.score::numeric::float8 AS score,
  a.rank, a.reason, r.version, r.finished_at AS computed_at, r.reference_season
FROM agg.player_award a
JOIN core.seasons se ON se.id = a.season_id
JOIN core.players pl ON pl.id = a.player_id
LEFT JOIN core.provider_ids pk ON pk.entity_type = 'player' AND pk.provider = 'pitchapi' AND pk.entity_id = a.player_id AND pk.is_current
LEFT JOIN core.assets ph ON ph.id = pl.photo_asset_id
LEFT JOIN core.teams t ON t.id = a.team_id
LEFT JOIN core.provider_ids tk ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = a.team_id AND tk.is_current
LEFT JOIN core.assets cr ON cr.id = t.crest_asset_id
JOIN agg.award_runs r ON r.id = a.run_id;

CREATE OR REPLACE VIEW api.award_honours AS
SELECT h.season_id, h.player_id AS player_key,
  coalesce(tk.provider_key, 't_v' || lpad(h.team_id::text, 7, '0')) AS team_id,
  t.name AS team, coalesce(cs.cup_name, c.name) AS competition,
  h.kind, h.reached, h.league_rank, h.progress, h.factor, h.prestige, h.share, h.value, h.reason
FROM agg.player_award_honours h
JOIN core.teams t ON t.id = h.team_id
LEFT JOIN core.provider_ids tk ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = h.team_id AND tk.is_current
JOIN core.competition_seasons cs ON cs.id = h.competition_season_id
JOIN core.competitions c ON c.id = cs.competition_id;

CREATE OR REPLACE VIEW api.power_clubs AS
SELECT se.label AS season, p.scope, p.rank,
  coalesce(tk.provider_key, 't_v' || lpad(p.team_id::text, 7, '0')) AS team_id,
  t.name, cr.source_url AS image_url, t.country_code AS country,
  p.elo::numeric::float8 AS elo, p.elo_change::numeric::float8 AS elo_change, p.matches,
  p.last_match_at, r.finished_at AS computed_at, r.method_version,
  p.elo_start::numeric::float8 AS elo_start, p.elo_peak::numeric::float8 AS elo_peak, p.elo_low::numeric::float8 AS elo_low,
  p.wins, p.draws, p.losses, p.result_sum::numeric::float8 AS result_sum, p.expected_sum::numeric::float8 AS expected_sum,
  p.season_id, p.team_id AS team_key, p.provisional
FROM agg.team_power p
JOIN core.seasons se ON se.id = p.season_id
JOIN core.teams t ON t.id = p.team_id
LEFT JOIN core.provider_ids tk ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = p.team_id AND tk.is_current
LEFT JOIN core.assets cr ON cr.id = t.crest_asset_id
JOIN agg.power_runs r ON r.id = p.run_id;

CREATE OR REPLACE VIEW api.match_keys AS
SELECT m.id AS match_id,
  coalesce(mk.provider_key, 'm_v' || lpad(m.id::text, 7, '0')) AS public_id
FROM core.matches m
LEFT JOIN core.provider_ids mk
  ON mk.entity_type = 'match' AND mk.entity_id = m.id AND mk.provider = 'pitchapi' AND mk.is_current;

CREATE OR REPLACE FUNCTION api.nation_list(season_key smallint)
RETURNS TABLE(team_id text, team_key integer, name text, image_url text, matches integer, last_match date,
  elo float8, elo_at date, rank integer, season_elo float8, elo_change float8, season_matches integer,
  wins integer, draws integer, losses integer, result_sum float8, expected_sum float8)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH nations AS MATERIALIZED (
    SELECT t.id, t.name, t.crest_asset_id FROM core.teams t WHERE t.is_national AND t.merged_into IS NULL
  ), games AS MATERIALIZED (
    SELECT g.team, g.d, least(g.h, g.v) AS a, greatest(g.h, g.v) AS b, g.match, g.edition, g.single,
      coalesce(cs.cup_key IS NULL AND cs.archive_key IS NULL, true) AS native,
      coalesce(CASE WHEN g.h <= g.v THEN g.hs ELSE g.vs END, -1) AS score_a,
      coalesce(CASE WHEN g.h <= g.v THEN g.vs ELSE g.hs END, -1) AS score_b, g.played
    FROM (
      SELECT n.id AS team, m.id AS match, coalesce(m.match_date, m.kickoff_at::date) AS d, m.home_team_id AS h,
        m.away_team_id AS v, m.home_score AS hs, m.away_score AS vs, m.competition_season_id AS edition, true AS single,
        (m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL) AS played
      FROM nations n JOIN core.matches m ON m.home_team_id = n.id
      UNION ALL
      SELECT n.id, m.id, coalesce(m.match_date, m.kickoff_at::date), m.home_team_id, m.away_team_id, m.home_score,
        m.away_score, m.competition_season_id, m.home_team_id NOT IN (SELECT x.id FROM nations x),
        (m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL)
      FROM nations n JOIN core.matches m ON m.away_team_id = n.id
    ) g
    LEFT JOIN core.competition_seasons cs ON cs.id = g.edition
  ), adjacent AS MATERIALIZED (
    SELECT x.a, x.b, x.score_a, x.score_b, x.w
    FROM (
      SELECT g.a, g.b, g.score_a, g.score_b, g.d AS w, g.d, g.edition FROM games g WHERE g.single AND g.d IS NOT NULL AND g.edition IS NOT NULL
      UNION ALL
      SELECT g.a, g.b, g.score_a, g.score_b, g.d - 1, g.d, g.edition FROM games g WHERE g.single AND g.d IS NOT NULL AND g.edition IS NOT NULL
    ) x
    GROUP BY x.a, x.b, x.score_a, x.score_b, x.w
    HAVING min(x.d) <> max(x.d) AND min(x.edition) <> max(x.edition)
  ), candidates AS MATERIALIZED (
    SELECT g.* FROM games g WHERE g.single AND EXISTS (
      SELECT 1 FROM adjacent j WHERE j.a = g.a AND j.b = g.b AND j.score_a = g.score_a AND j.score_b = g.score_b
        AND (g.d = j.w OR g.d = j.w + 1))
  ), absorbed AS MATERIALIZED (
    SELECT g.match FROM candidates g JOIN candidates k
      ON k.a = g.a AND k.b = g.b AND k.d = g.d + 1 AND k.score_a = g.score_a AND k.score_b = g.score_b
     AND k.edition <> g.edition AND (k.native > g.native OR (k.native = g.native AND k.match < g.match))
    UNION
    SELECT g.match FROM candidates g JOIN candidates k
      ON k.a = g.a AND k.b = g.b AND k.d = g.d - 1 AND k.score_a = g.score_a AND k.score_b = g.score_b
     AND k.edition <> g.edition AND (k.native > g.native OR (k.native = g.native AND k.match < g.match))
  ), played AS MATERIALIZED (
    SELECT k.team, count(*)::integer AS matches, max(k.d) FILTER (WHERE k.played) AS last_match
    FROM (
      SELECT g.team, g.d, g.a, g.b, CASE WHEN g.d IS NULL OR g.a IS NULL OR g.b IS NULL THEN g.match END AS solo,
        bool_or(g.played) AS played
      FROM games g
      WHERE g.match NOT IN (SELECT x.match FROM absorbed x)
      GROUP BY 1, 2, 3, 4, 5
    ) k
    GROUP BY k.team
  )
  SELECT coalesce(tk.provider_key, 't_v' || lpad(n.id::text, 7, '0')), n.id, n.name, cr.source_url, p.matches, p.last_match,
    e.elo_after::numeric::float8, e.kickoff_at::date,
    tp.rank, tp.elo::numeric::float8, tp.elo_change::numeric::float8, tp.matches, tp.wins, tp.draws, tp.losses,
    tp.result_sum::numeric::float8, tp.expected_sum::numeric::float8
  FROM nations n
  JOIN played p ON p.team = n.id
  LEFT JOIN core.provider_ids tk ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = n.id AND tk.is_current
  LEFT JOIN core.assets cr ON cr.id = n.crest_asset_id
  LEFT JOIN LATERAL (
    SELECT x.elo_after, x.kickoff_at FROM agg.team_elo x WHERE x.team_id = n.id ORDER BY x.kickoff_at DESC NULLS LAST LIMIT 1
  ) e ON true
  LEFT JOIN agg.team_power tp ON tp.season_id = season_key AND tp.team_id = n.id AND tp.scope = 'nations'
$$;

-- Single-nation summary for GET /api/nations/{id}: pushes team_id into core.matches instead of scanning all 200+ nations.
CREATE OR REPLACE FUNCTION api.nation_summary(season_key smallint, target_team_id integer)
RETURNS TABLE(team_id text, team_key integer, name text, image_url text, matches integer, last_match date,
  elo float8, elo_at date, rank integer, season_elo float8, elo_change float8, season_matches integer,
  wins integer, draws integer, losses integer, result_sum float8, expected_sum float8, provisional boolean)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH nation AS MATERIALIZED (
    SELECT t.id, t.name, t.crest_asset_id
    FROM core.teams t
    WHERE t.id = target_team_id AND t.is_national AND t.merged_into IS NULL
  ), games AS MATERIALIZED (
    SELECT g.team, g.d, least(g.h, g.v) AS a, greatest(g.h, g.v) AS b, g.match, g.edition,
      coalesce(cs.cup_key IS NULL AND cs.archive_key IS NULL, true) AS native,
      coalesce(CASE WHEN g.h <= g.v THEN g.hs ELSE g.vs END, -1) AS score_a,
      coalesce(CASE WHEN g.h <= g.v THEN g.vs ELSE g.hs END, -1) AS score_b, g.played
    FROM (
      SELECT n.id AS team, m.id AS match, coalesce(m.match_date, m.kickoff_at::date) AS d, m.home_team_id AS h,
        m.away_team_id AS v, m.home_score AS hs, m.away_score AS vs, m.competition_season_id AS edition,
        (m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL) AS played
      FROM nation n JOIN core.matches m ON m.home_team_id = n.id
      UNION ALL
      SELECT n.id, m.id, coalesce(m.match_date, m.kickoff_at::date), m.home_team_id, m.away_team_id, m.home_score,
        m.away_score, m.competition_season_id,
        (m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL)
      FROM nation n JOIN core.matches m ON m.away_team_id = n.id
    ) g
    LEFT JOIN core.competition_seasons cs ON cs.id = g.edition
  ), adjacent AS MATERIALIZED (
    SELECT x.a, x.b, x.score_a, x.score_b, x.w
    FROM (
      SELECT g.a, g.b, g.score_a, g.score_b, g.d AS w, g.d, g.edition FROM games g WHERE g.d IS NOT NULL AND g.edition IS NOT NULL
      UNION ALL
      SELECT g.a, g.b, g.score_a, g.score_b, g.d - 1, g.d, g.edition FROM games g WHERE g.d IS NOT NULL AND g.edition IS NOT NULL
    ) x
    GROUP BY x.a, x.b, x.score_a, x.score_b, x.w
    HAVING min(x.d) <> max(x.d) AND min(x.edition) <> max(x.edition)
  ), candidates AS MATERIALIZED (
    SELECT g.* FROM games g WHERE EXISTS (
      SELECT 1 FROM adjacent j WHERE j.a = g.a AND j.b = g.b AND j.score_a = g.score_a AND j.score_b = g.score_b
        AND (g.d = j.w OR g.d = j.w + 1))
  ), absorbed AS MATERIALIZED (
    SELECT g.match FROM candidates g JOIN candidates k
      ON k.a = g.a AND k.b = g.b AND k.d = g.d + 1 AND k.score_a = g.score_a AND k.score_b = g.score_b
     AND k.edition <> g.edition AND (k.native > g.native OR (k.native = g.native AND k.match < g.match))
    UNION
    SELECT g.match FROM candidates g JOIN candidates k
      ON k.a = g.a AND k.b = g.b AND k.d = g.d - 1 AND k.score_a = g.score_a AND k.score_b = g.score_b
     AND k.edition <> g.edition AND (k.native > g.native OR (k.native = g.native AND k.match < g.match))
  ), played AS MATERIALIZED (
    SELECT k.team, count(*)::integer AS matches, max(k.d) FILTER (WHERE k.played) AS last_match
    FROM (
      SELECT g.team, g.d, g.a, g.b, CASE WHEN g.d IS NULL OR g.a IS NULL OR g.b IS NULL THEN g.match END AS solo,
        bool_or(g.played) AS played
      FROM games g
      WHERE g.match NOT IN (SELECT x.match FROM absorbed x)
      GROUP BY 1, 2, 3, 4, 5
    ) k
    GROUP BY k.team
  )
  SELECT coalesce(tk.provider_key, 't_v' || lpad(n.id::text, 7, '0')), n.id, n.name, cr.source_url, p.matches, p.last_match,
    e.elo_after::numeric::float8, e.kickoff_at::date,
    tp.rank, tp.elo::numeric::float8, tp.elo_change::numeric::float8, tp.matches, tp.wins, tp.draws, tp.losses,
    tp.result_sum::numeric::float8, tp.expected_sum::numeric::float8, coalesce(tp.provisional, false)
  FROM nation n
  JOIN played p ON p.team = n.id
  LEFT JOIN core.provider_ids tk ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = n.id AND tk.is_current
  LEFT JOIN core.assets cr ON cr.id = n.crest_asset_id
  LEFT JOIN LATERAL (
    SELECT x.elo_after, x.kickoff_at FROM agg.team_elo x WHERE x.team_id = n.id ORDER BY x.kickoff_at DESC NULLS LAST LIMIT 1
  ) e ON true
  LEFT JOIN agg.team_power tp ON tp.season_id = season_key AND tp.team_id = n.id AND tp.scope = 'nations'
$$;

CREATE OR REPLACE VIEW api.team_identities AS
SELECT t.id AS team_key,
  coalesce(tk.provider_key, 't_v' || lpad(t.id::text, 7, '0')) AS team_id,
  t.name
FROM core.teams t
LEFT JOIN core.provider_ids tk ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = t.id AND tk.is_current;

GRANT SELECT ON api.power_players, api.player_levels, api.award_race, api.award_honours, api.power_clubs, api.match_keys, api.team_identities TO vega_read;
REVOKE ALL ON FUNCTION api.nation_list(smallint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.nation_list(smallint) TO vega_read;
REVOKE ALL ON FUNCTION api.nation_summary(smallint, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.nation_summary(smallint, integer) TO vega_read;

-- 5. Composite/partial ranking & Elo indexes (PERF-BDD-5) -------------------------------------------------------------
CREATE INDEX IF NOT EXISTS player_power_season_universe_rank
  ON agg.player_power (season_id, universe, rank, player_id)
  WHERE rank IS NOT NULL;
CREATE INDEX IF NOT EXISTS player_power_season_universe_role_rank
  ON agg.player_power (season_id, universe, role, role_rank, player_id)
  WHERE rank IS NOT NULL;
CREATE INDEX IF NOT EXISTS player_power_award_race
  ON agg.player_power (season_id, (coalesce(index_season, index)) DESC NULLS LAST, rank, player_id)
  WHERE rank IS NOT NULL AND top_division AND eligible AND linked;
CREATE INDEX IF NOT EXISTS player_level_season_universe_rank
  ON agg.player_level (season_id, universe, rank, player_id);
CREATE INDEX IF NOT EXISTS player_level_season_universe_pos_rank
  ON agg.player_level (season_id, universe, position, rank, player_id);
CREATE INDEX IF NOT EXISTS player_award_season_rank
  ON agg.player_award (season_id, rank, player_id)
  WHERE rank IS NOT NULL;
CREATE INDEX IF NOT EXISTS team_elo_run_id
  ON agg.team_elo (run_id);

-- 6. Refactor api.player_appearances to eliminate double scans of player_match_stats & lineup_players (PERF-BDD-6) ----
CREATE OR REPLACE VIEW api.player_appearances AS
 SELECT s.season_id,
    se.label AS season,
    s.match_id,
    m.competition_season_id,
    COALESCE(cp.provider_key, 'l_v'::text || lpad(cs.competition_id::text, 7, '0'::text)) AS league_id,
    c.name AS league,
    c.country_code AS country,
    m.match_date AS date,
    m.kickoff_at,
    m.status::text AS status,
    m.home_team_id,
    m.away_team_id,
    m.home_score,
    m.away_score,
    s.player_id,
    COALESCE(s.team_id, lp.team_id) AS team_id,
    t.name AS team,
    t.is_national AS team_is_national,
    p.name AS player_name,
    ph.source_url AS image_url,
    COALESCE(s.position_id, lp.position_id) AS position_number,
    lp.is_starter AS starter,
    lp.is_captain,
    lp.shirt_number::double precision AS shirt_number,
    lp.pitch_x::numeric::double precision AS raw_pitch_x,
    lp.pitch_y::numeric::double precision AS raw_pitch_y,
    s.minutes_played::double precision AS minutes,
    COALESCE(s.goals::integer, CASE WHEN s.touches IS NOT NULL AND z.goals THEN 0 ELSE NULL::integer END)::double precision AS goals,
    COALESCE(s.assists::integer, CASE WHEN s.touches IS NOT NULL AND z.assists THEN 0 ELSE NULL::integer END)::double precision AS assists,
    COALESCE(s.xg, CASE WHEN s.touches IS NOT NULL AND z.xg THEN 0 ELSE NULL::integer END::real)::numeric::double precision AS xg,
    COALESCE(s.npxg, CASE WHEN s.touches IS NOT NULL AND z.npxg THEN 0 ELSE NULL::integer END::real)::numeric::double precision AS npxg,
    COALESCE(s.xa, CASE WHEN s.touches IS NOT NULL AND z.xa THEN 0 ELSE NULL::integer END::real)::numeric::double precision AS xa,
    COALESCE(s.xgot, CASE WHEN s.touches IS NOT NULL AND z.xgot THEN 0 ELSE NULL::integer END::real)::numeric::double precision AS xgot,
    COALESCE(s.total_shots::integer, CASE WHEN s.touches IS NOT NULL AND z.total_shots THEN 0 ELSE NULL::integer END)::double precision AS shots,
    COALESCE(s.shots_on_target::integer, CASE WHEN s.touches IS NOT NULL AND z.shots_on_target THEN 0 ELSE NULL::integer END)::double precision AS shots_on_target,
    COALESCE(s.chances_created::integer, CASE WHEN s.touches IS NOT NULL AND z.chances_created THEN 0 ELSE NULL::integer END)::double precision AS chances_created,
    COALESCE(s.big_chances_created::integer, CASE WHEN s.touches IS NOT NULL AND z.big_chances_created THEN 0 ELSE NULL::integer END)::double precision AS big_chances_created,
    s.accurate_passes::double precision AS passes_accurate,
    s.defensive_actions::double precision AS defensive_actions,
    s.interceptions::double precision AS interceptions,
    s.tackles::double precision AS tackles,
    s.recoveries::double precision AS recoveries,
    COALESCE(s.duels_won::integer, CASE WHEN s.touches IS NOT NULL AND z.duels_won THEN 0 ELSE NULL::integer END)::double precision AS duels_won,
    COALESCE(s.duels_lost::integer, CASE WHEN s.touches IS NOT NULL AND z.duels_lost THEN 0 ELSE NULL::integer END)::double precision AS duels_lost,
    s.touches::double precision AS touches,
    COALESCE(s.touches_opp_box::integer, CASE WHEN s.touches IS NOT NULL AND z.touches_opp_box THEN 0 ELSE NULL::integer END)::double precision AS touches_box,
    COALESCE(s.passes_into_final_third::integer, CASE WHEN s.touches IS NOT NULL AND z.passes_into_final_third THEN 0 ELSE NULL::integer END)::double precision AS passes_final_third,
    s.clearances::double precision AS clearances,
    COALESCE(s.shot_blocks::integer, CASE WHEN s.touches IS NOT NULL AND z.shot_blocks THEN 0 ELSE NULL::integer END)::double precision AS blocks,
    COALESCE(s.dribbles_succeeded::integer, CASE WHEN s.touches IS NOT NULL AND z.dribbles_succeeded THEN 0 ELSE NULL::integer END)::double precision AS dribbles,
    s.saves::double precision AS saves,
    COALESCE(s.goals_prevented, CASE WHEN s.touches IS NOT NULL AND lp.position_id = 11 AND COALESCE(s.saves::integer, 0) = 0 AND COALESCE(s.goals_conceded::integer, 0) = 0 AND z.goals_prevented THEN 0 ELSE NULL::integer END::real)::numeric::double precision AS goals_prevented,
    COALESCE(s.shots_off_target::integer, CASE WHEN s.touches IS NOT NULL AND z.shots_off_target THEN 0 ELSE NULL::integer END)::double precision AS shots_off_target,
    COALESCE(s.blocked_shots::integer, CASE WHEN s.touches IS NOT NULL AND z.blocked_shots THEN 0 ELSE NULL::integer END)::double precision AS blocked_shots,
    COALESCE(s.shots_woodwork::integer, CASE WHEN s.touches IS NOT NULL AND z.shots_woodwork THEN 0 ELSE NULL::integer END)::double precision AS shots_woodwork,
    COALESCE(s.big_chances_missed::integer, CASE WHEN s.touches IS NOT NULL AND z.big_chances_missed THEN 0 ELSE NULL::integer END)::double precision AS big_chances_missed,
    COALESCE(s.long_balls_accurate::integer, CASE WHEN s.touches IS NOT NULL AND z.long_balls_accurate THEN 0 ELSE NULL::integer END)::double precision AS long_balls_accurate,
    s.line_breaking_passes::double precision AS line_breaking_passes,
    COALESCE(s.accurate_crosses::integer, CASE WHEN s.touches IS NOT NULL AND z.accurate_crosses THEN 0 ELSE NULL::integer END)::double precision AS accurate_crosses,
    COALESCE(s.corners::integer, CASE WHEN s.touches IS NOT NULL AND z.corners THEN 0 ELSE NULL::integer END)::double precision AS corners,
    COALESCE(s.throw_ins::integer, CASE WHEN s.touches IS NOT NULL AND z.throw_ins THEN 0 ELSE NULL::integer END)::double precision AS throws,
    COALESCE(s.offsides::integer, CASE WHEN s.touches IS NOT NULL AND z.offsides THEN 0 ELSE NULL::integer END)::double precision AS offsides,
    COALESCE(s.dispossessed::integer, CASE WHEN s.touches IS NOT NULL AND z.dispossessed THEN 0 ELSE NULL::integer END)::double precision AS dispossessed,
    COALESCE(s.dribbled_past::integer, CASE WHEN s.touches IS NOT NULL AND z.dribbled_past THEN 0 ELSE NULL::integer END)::double precision AS dribbled_past,
    COALESCE(s.headed_clearances::integer, CASE WHEN s.touches IS NOT NULL AND z.headed_clearances THEN 0 ELSE NULL::integer END)::double precision AS headed_clearances,
    COALESCE(s.aerials_won::integer, CASE WHEN s.touches IS NOT NULL AND z.aerials_won THEN 0 ELSE NULL::integer END)::double precision AS aerials_won,
    COALESCE(s.ground_duels_won::integer, CASE WHEN s.touches IS NOT NULL AND z.ground_duels_won THEN 0 ELSE NULL::integer END)::double precision AS ground_duels_won,
    s.fouls::double precision AS fouls,
    COALESCE(s.was_fouled::integer, CASE WHEN s.touches IS NOT NULL AND z.was_fouled THEN 0 ELSE NULL::integer END)::double precision AS was_fouled,
    COALESCE(s.errors_led_to_goal::integer, CASE WHEN s.touches IS NOT NULL AND z.errors_led_to_goal THEN 0 ELSE NULL::integer END)::double precision AS errors_led_to_goal,
    s.goals_conceded::double precision AS goals_conceded,
    s.saves_inside_box::double precision AS saves_inside_box,
    s.diving_saves::double precision AS dive_saves,
    s.sweeper_actions::double precision AS sweeper_actions,
    s.high_claims::double precision AS high_claims,
    s.punches::double precision AS punches,
    COALESCE(s.xgot_faced, CASE WHEN s.touches IS NOT NULL AND lp.position_id = 11 AND COALESCE(s.saves::integer, 0) = 0 AND COALESCE(s.goals_conceded::integer, 0) = 0 AND z.xgot_faced THEN 0 ELSE NULL::integer END::real)::numeric::double precision AS xgot_faced,
    s.distance_m::numeric::double precision AS distance_covered,
    s.top_speed_kmh::numeric::double precision AS top_speed,
    s.sprints::double precision AS sprints,
    s.running_m::numeric::double precision AS running_distance,
    s.sprinting_m::numeric::double precision AS sprinting_distance,
    s.fantasy_points::numeric::double precision AS fantasy_points,
    s.accurate_passes_total::double precision AS passes_attempted,
    COALESCE(s.long_balls_total::integer, CASE WHEN s.touches IS NOT NULL AND z.long_balls_total THEN 0 ELSE NULL::integer END)::double precision AS long_balls_attempted,
    COALESCE(s.accurate_crosses_total::integer, CASE WHEN s.touches IS NOT NULL AND z.accurate_crosses_total THEN 0 ELSE NULL::integer END)::double precision AS crosses_attempted,
    COALESCE(s.ground_duels_total::integer, CASE WHEN s.touches IS NOT NULL AND z.ground_duels_total THEN 0 ELSE NULL::integer END)::double precision AS ground_duels,
    COALESCE(s.aerials_total::integer, CASE WHEN s.touches IS NOT NULL AND z.aerials_total THEN 0 ELSE NULL::integer END)::double precision AS aerial_duels,
    COALESCE(s.dribbles_total::integer, CASE WHEN s.touches IS NOT NULL AND z.dribbles_total THEN 0 ELSE NULL::integer END)::double precision AS dribbles_attempted,
    CASE
      WHEN COALESCE(s.xg, CASE WHEN s.touches IS NOT NULL AND z.xg THEN 0 ELSE NULL::integer END::real) IS NOT NULL
       AND COALESCE(s.xa, CASE WHEN s.touches IS NOT NULL AND z.xa THEN 0 ELSE NULL::integer END::real) IS NOT NULL
      THEN (COALESCE(s.xg, CASE WHEN s.touches IS NOT NULL AND z.xg THEN 0 ELSE NULL::integer END::real)::numeric
          + COALESCE(s.xa, CASE WHEN s.touches IS NOT NULL AND z.xa THEN 0 ELSE NULL::integer END::real)::numeric)::double precision
      ELSE NULL::double precision
    END AS xg_plus_xa,
    true AS has_stats,
    g.z::double precision AS grade_z,
    CASE
      WHEN g.minutes >= 20 OR abs(g.z) >= 1::double precision THEN 100::double precision / (1::double precision + power(10::double precision, (- g.z) / 4.0::double precision))
      ELSE NULL::double precision
    END AS grade
   FROM core.player_match_stats s
     LEFT JOIN core.lineup_players lp ON lp.season_id = s.season_id AND lp.match_id = s.match_id AND lp.player_id = s.player_id
     LEFT JOIN agg.match_zeros z ON z.season_id = s.season_id AND z.match_id = s.match_id
     LEFT JOIN agg.player_match_grades g ON g.season_id = s.season_id AND g.match_id = s.match_id AND g.player_id = s.player_id
     JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id
     JOIN core.seasons se ON se.id = s.season_id
     JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.season_id = s.season_id
     JOIN core.competitions c ON c.id = cs.competition_id
     JOIN core.players p ON p.id = s.player_id
     LEFT JOIN core.assets ph ON ph.id = p.photo_asset_id
     LEFT JOIN core.teams t ON t.id = COALESCE(s.team_id, lp.team_id)
     LEFT JOIN core.provider_ids cp ON cp.entity_type = 'competition'::core.entity_type AND cp.entity_id = cs.competition_id AND cp.provider = 'pitchapi'::core.provider AND cp.is_current
 UNION ALL
 SELECT lp.season_id,
    se.label AS season,
    lp.match_id,
    m.competition_season_id,
    COALESCE(cp.provider_key, 'l_v'::text || lpad(cs.competition_id::text, 7, '0'::text)) AS league_id,
    c.name AS league,
    c.country_code AS country,
    m.match_date AS date,
    m.kickoff_at,
    m.status::text AS status,
    m.home_team_id,
    m.away_team_id,
    m.home_score,
    m.away_score,
    lp.player_id,
    lp.team_id,
    t.name AS team,
    t.is_national AS team_is_national,
    p.name AS player_name,
    ph.source_url AS image_url,
    lp.position_id AS position_number,
    lp.is_starter AS starter,
    lp.is_captain,
    lp.shirt_number::double precision AS shirt_number,
    lp.pitch_x::numeric::double precision AS raw_pitch_x,
    lp.pitch_y::numeric::double precision AS raw_pitch_y,
    CASE WHEN mc.player_stats = 'ok'::core.coverage_status THEN 0::double precision ELSE NULL::double precision END AS minutes,
    NULL::double precision AS goals,
    NULL::double precision AS assists,
    NULL::double precision AS xg,
    NULL::double precision AS npxg,
    NULL::double precision AS xa,
    NULL::double precision AS xgot,
    NULL::double precision AS shots,
    NULL::double precision AS shots_on_target,
    NULL::double precision AS chances_created,
    NULL::double precision AS big_chances_created,
    NULL::double precision AS passes_accurate,
    NULL::double precision AS defensive_actions,
    NULL::double precision AS interceptions,
    NULL::double precision AS tackles,
    NULL::double precision AS recoveries,
    NULL::double precision AS duels_won,
    NULL::double precision AS duels_lost,
    NULL::double precision AS touches,
    NULL::double precision AS touches_box,
    NULL::double precision AS passes_final_third,
    NULL::double precision AS clearances,
    NULL::double precision AS blocks,
    NULL::double precision AS dribbles,
    NULL::double precision AS saves,
    NULL::double precision AS goals_prevented,
    NULL::double precision AS shots_off_target,
    NULL::double precision AS blocked_shots,
    NULL::double precision AS shots_woodwork,
    NULL::double precision AS big_chances_missed,
    NULL::double precision AS long_balls_accurate,
    NULL::double precision AS line_breaking_passes,
    NULL::double precision AS accurate_crosses,
    NULL::double precision AS corners,
    NULL::double precision AS throws,
    NULL::double precision AS offsides,
    NULL::double precision AS dispossessed,
    NULL::double precision AS dribbled_past,
    NULL::double precision AS headed_clearances,
    NULL::double precision AS aerials_won,
    NULL::double precision AS ground_duels_won,
    NULL::double precision AS fouls,
    NULL::double precision AS was_fouled,
    NULL::double precision AS errors_led_to_goal,
    NULL::double precision AS goals_conceded,
    NULL::double precision AS saves_inside_box,
    NULL::double precision AS dive_saves,
    NULL::double precision AS sweeper_actions,
    NULL::double precision AS high_claims,
    NULL::double precision AS punches,
    NULL::double precision AS xgot_faced,
    NULL::double precision AS distance_covered,
    NULL::double precision AS top_speed,
    NULL::double precision AS sprints,
    NULL::double precision AS running_distance,
    NULL::double precision AS sprinting_distance,
    NULL::double precision AS fantasy_points,
    NULL::double precision AS passes_attempted,
    NULL::double precision AS long_balls_attempted,
    NULL::double precision AS crosses_attempted,
    NULL::double precision AS ground_duels,
    NULL::double precision AS aerial_duels,
    NULL::double precision AS dribbles_attempted,
    NULL::double precision AS xg_plus_xa,
    false AS has_stats,
    g.z::double precision AS grade_z,
    CASE
      WHEN g.minutes >= 20 OR abs(g.z) >= 1::double precision THEN 100::double precision / (1::double precision + power(10::double precision, (- g.z) / 4.0::double precision))
      ELSE NULL::double precision
    END AS grade
   FROM core.lineup_players lp
     LEFT JOIN core.match_coverage mc ON mc.season_id = lp.season_id AND mc.match_id = lp.match_id
     LEFT JOIN agg.player_match_grades g ON g.season_id = lp.season_id AND g.match_id = lp.match_id AND g.player_id = lp.player_id
     JOIN core.matches m ON m.id = lp.match_id AND m.season_id = lp.season_id
     JOIN core.seasons se ON se.id = lp.season_id
     JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.season_id = lp.season_id
     JOIN core.competitions c ON c.id = cs.competition_id
     JOIN core.players p ON p.id = lp.player_id
     LEFT JOIN core.assets ph ON ph.id = p.photo_asset_id
     LEFT JOIN core.teams t ON t.id = lp.team_id
     LEFT JOIN core.provider_ids cp ON cp.entity_type = 'competition'::core.entity_type AND cp.entity_id = cs.competition_id AND cp.provider = 'pitchapi'::core.provider AND cp.is_current
  WHERE NOT EXISTS (
    SELECT 1 FROM core.player_match_stats x
    WHERE x.season_id = lp.season_id AND x.match_id = lp.match_id AND x.player_id = lp.player_id
  );
GRANT SELECT ON api.player_appearances TO vega_read;

-- 7. Worker watermark & fast dirty-edition drain helpers (PERF-WRK-2, PERF-WRK-3) -------------------------------------
CREATE FUNCTION ops.elo_input_watermark() RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH rels(rel) AS (
    VALUES ('core.matches'), ('core.competition_seasons'), ('agg.team_elo')
  ),
  counts AS (
    SELECT r.rel,
      (SELECT count(*) FROM (SELECT 1 FROM ops.data_changes c WHERE c.relation = r.rel AND c.scope = '' LIMIT 10001) w) AS pending,
      coalesce((SELECT v.version FROM ops.data_versions v WHERE v.relation = r.rel AND v.scope = ''), 0) AS folded
    FROM rels r
  )
  SELECT CASE
    WHEN EXISTS (SELECT 1 FROM counts WHERE pending > 10000) THEN NULL
    ELSE (SELECT string_agg(rel || '=' || (folded + pending)::text || '@' || (rel::regclass::oid)::text, ',' ORDER BY rel) FROM counts)
         || '#p=' || (SELECT count(*)::text FROM pg_inherits WHERE inhparent = 'core.matches'::regclass)
  END
$$;
REVOKE ALL ON FUNCTION ops.elo_input_watermark() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.elo_input_watermark() TO vega_collect, vega_calc;

-- Drains ops.dirty_editions into agg.editions / agg.edition_table_form / agg.club_season_directory without advancing
-- ops.publication.generation, serialized against publish() via advisory xact lock 92004 (non-blocking skip if busy).
CREATE FUNCTION ops.drain_dirty_editions() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  dirty integer[];
BEGIN
  IF NOT pg_try_advisory_xact_lock(92004) THEN
    RETURN 0;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM ops.publication WHERE generation > 0) THEN
    RETURN 0;
  END IF;
  WITH taken AS (
    DELETE FROM ops.dirty_editions RETURNING competition_season_id
  )
  SELECT array_agg(DISTINCT competition_season_id ORDER BY competition_season_id) INTO dirty FROM taken;
  IF dirty IS NULL OR cardinality(dirty) = 0 THEN
    RETURN 0;
  END IF;
  PERFORM ops.refresh_editions(dirty);
  RETURN cardinality(dirty);
END
$$;
REVOKE ALL ON FUNCTION ops.drain_dirty_editions() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.drain_dirty_editions() TO vega_collect, vega_calc;

-- Durable marker for debounced edition rollups (PERF-WRK-4): persisted atomically inside process_dirty() before
-- clearing ops.dirty_scopes so OOM/SIGKILL restarts never drop pending refresh_performance_distribution/player_list.
CREATE TABLE ops.deferred_edition_rollups (
  competition_season_id integer PRIMARY KEY REFERENCES core.competition_seasons(id) ON DELETE CASCADE,
  first_queued_at timestamptz NOT NULL DEFAULT now(),
  last_queued_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON ops.deferred_edition_rollups FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON ops.deferred_edition_rollups TO vega_collect, vega_calc;
