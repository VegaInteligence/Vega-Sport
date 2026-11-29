-- BDD optimisations (GH #174, #175, #176, #177, #178, #180, #184; 29 Nov 2026).
-- Numbered 189 to avoid filename collision with in-flight PannaData native migrations (187, 188).
--
-- 1. #177 (B7): Trigram GIN indexes on core.players(search_name) and core.teams(search_name),
--    text_pattern_ops index on core.teams(search_initials); drop unused players_name_trgm & entity_names_trgm.
-- 2. #180 (B10) & #184: Rewrite api.competitions, api.team_countries, api.editions with LEFT JOIN core.provider_ids
--    instead of per-row SECURITY DEFINER api.public_id().
-- 3. #174 (B4): Replace row-level to_jsonb(NEW) archive removal triggers with set-based FOR EACH STATEMENT
--    (REFERENCING NEW TABLE) triggers on non-partitioned tables; add empty-tombstone fast path for partitioned tables.
-- 4. #175 (B5): Maintain lock-free O(1) ops.version_totals + ops.version_deltas counter via statement triggers on
--    ops.resource_versions, track edition watermarks on ops.family_state, and add incremental ops.refresh_editions().
-- 5. #176 (B6): Drop superseded ops.fetch_jobs_pending index; tune fillfactor and autovacuum on hot tables.
-- 6. #178 (B8): Add ops.purge_old_fetch_log(retain_months integer DEFAULT 3) to drop old monthly partitions.
-- 7. #184 (F5): Dynamically prune non-archive core.match_events partitions in agg.refresh_archive_seasons().
SET LOCAL lock_timeout = '3s';

-- 1. Search trigram & prefix indexes (#177 B7) ------------------------------------------------------------------------
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX IF NOT EXISTS players_search_name_trgm ON core.players USING gin (search_name gin_trgm_ops) WITH (fastupdate = off);
CREATE INDEX IF NOT EXISTS teams_search_name_trgm ON core.teams USING gin (search_name gin_trgm_ops) WITH (fastupdate = off);
CREATE INDEX IF NOT EXISTS teams_search_initials ON core.teams (search_initials text_pattern_ops);
DROP INDEX IF EXISTS core.players_name_trgm;
DROP INDEX IF EXISTS core.entity_names_trgm;

-- 2. Rewrite views to join core.provider_ids instead of calling api.public_id() per row (#180 B10, #184) --------------
CREATE OR REPLACE VIEW api.competitions AS
SELECT coalesce(cp.provider_key, 'l_v' || lpad(c.id::text, 7, '0')) AS id,
  c.name, c.country_code AS country, c.kind::text AS kind,
  lg.source_url AS image_url,
  (SELECT array_agg(cs.native_label ORDER BY cs.season_id DESC, cs.id DESC)
   FROM core.competition_seasons cs
   WHERE cs.competition_id = c.id AND cs.archive_key IS NULL AND cs.cup_key IS NULL) AS seasons
FROM core.competitions c
LEFT JOIN core.assets lg ON lg.id = c.logo_asset_id
LEFT JOIN core.provider_ids cp
  ON cp.entity_type = 'competition' AND cp.provider = 'pitchapi' AND cp.entity_id = c.id AND cp.is_current
WHERE NOT EXISTS (SELECT 1 FROM core.competition_seasons cs WHERE cs.competition_id = c.id AND (cs.archive_key IS NOT NULL OR cs.cup_key IS NOT NULL))
   OR EXISTS (SELECT 1 FROM core.competition_seasons cs WHERE cs.competition_id = c.id AND cs.archive_key IS NULL AND cs.cup_key IS NULL);

CREATE OR REPLACE VIEW api.team_countries AS
SELECT coalesce(tk.provider_key, 't_v' || lpad(t.id::text, 7, '0')) AS team_id,
  t.country_code AS country
FROM core.teams t
LEFT JOIN core.provider_ids tk
  ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = t.id AND tk.is_current
WHERE t.country_code IS NOT NULL;

CREATE OR REPLACE VIEW api.editions AS
SELECT cs.id AS competition_season_id, s.label AS season, cs.native_label, cs.is_current,
  coalesce(cp.provider_key, 'l_v' || lpad(c.id::text, 7, '0')) AS league_id,
  c.name AS league_name, c.country_code AS country,
  c.kind::text AS kind, lg.source_url AS league_image_url,
  x.start_date, x.end_date, x.match_count, x.finished_count, x.collected_count, x.team_count, x.retrieved_at
FROM core.competition_seasons cs
JOIN core.seasons s ON s.id = cs.season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
JOIN core.competitions c ON c.id = cs.competition_id
LEFT JOIN core.provider_ids cp
  ON cp.entity_type = 'competition' AND cp.provider = 'pitchapi' AND cp.entity_id = c.id AND cp.is_current
LEFT JOIN core.assets lg ON lg.id = c.logo_asset_id
JOIN agg.editions x ON x.competition_season_id = cs.id AND x.match_count > 0;

GRANT SELECT ON api.competitions, api.team_countries, api.editions TO vega_read;

-- 3. Set-based statement-level archive removal guards (#174 B4) -------------------------------------------------------
-- Fast-path row trigger (for partitioned tables and polymorphic entity_id/resource_id triggers): skip to_jsonb(NEW)
-- completely when ops.archive_removals has no tombstones.
CREATE OR REPLACE FUNCTION ops.reject_removed_archive_reference()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  fields jsonb;
  wanted text := TG_ARGV[0];
  ref text;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ops.archive_removals LIMIT 1) THEN
    RETURN NEW;
  END IF;
  fields := to_jsonb(NEW);
  ref := fields ->> TG_ARGV[1];
  IF ref IS NOT NULL AND EXISTS (SELECT 1 FROM ops.archive_removals r WHERE r.kind = wanted AND r.id = ref::bigint) THEN
    RAISE EXCEPTION USING ERRCODE = 'foreign_key_violation',
      MESSAGE = format('%s.%s.%s names archive %s %s, removed by a reviewed plan', TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_ARGV[1], wanted, ref);
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION ops.reject_removed_archive_match_stmt()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  bad_id bigint;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ops.archive_removals WHERE kind = 'match' LIMIT 1) THEN
    RETURN NULL;
  END IF;
  SELECT r.id INTO bad_id
  FROM new_rows n
  JOIN ops.archive_removals r ON r.kind = 'match' AND r.id = n.match_id
  LIMIT 1;
  IF bad_id IS NOT NULL THEN
    RAISE EXCEPTION USING ERRCODE = 'foreign_key_violation',
      MESSAGE = format('%s.%s.match_id names archive match %s, removed by a reviewed plan', TG_TABLE_SCHEMA, TG_TABLE_NAME, bad_id);
  END IF;
  RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION ops.reject_removed_archive_match_stmt() FROM PUBLIC;

CREATE FUNCTION ops.reject_removed_archive_edition_stmt()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  bad_id bigint;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ops.archive_removals WHERE kind = 'edition' LIMIT 1) THEN
    RETURN NULL;
  END IF;
  SELECT r.id INTO bad_id
  FROM new_rows n
  JOIN ops.archive_removals r ON r.kind = 'edition' AND r.id = n.competition_season_id
  LIMIT 1;
  IF bad_id IS NOT NULL THEN
    RAISE EXCEPTION USING ERRCODE = 'foreign_key_violation',
      MESSAGE = format('%s.%s.competition_season_id names archive edition %s, removed by a reviewed plan', TG_TABLE_SCHEMA, TG_TABLE_NAME, bad_id);
  END IF;
  RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION ops.reject_removed_archive_edition_stmt() FROM PUBLIC;

-- Replace FOR EACH ROW triggers on non-partitioned tables for match_id and competition_season_id with statement-level
-- transition-table triggers. Trigger names keep the archive_removed_* prefix so ops.archive_lock_references() locks them.
DO $$
DECLARE
  rec record;
BEGIN
  FOR rec IN
    SELECT n.nspname AS schema_name, c.relname AS table_name, t.tgname
    FROM pg_trigger t
    JOIN pg_class c ON c.oid = t.tgrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname IN ('core', 'agg', 'ops')
      AND c.relkind = 'r' AND NOT c.relispartition
      AND NOT t.tgisinternal
      AND t.tgname IN ('archive_removed_match_id', 'archive_removed_competition_season_id')
    ORDER BY 1, 2, 3
  LOOP
    EXECUTE format('DROP TRIGGER %I ON %I.%I', rec.tgname, rec.schema_name, rec.table_name);
    IF rec.tgname = 'archive_removed_match_id' THEN
      EXECUTE format(
        'CREATE TRIGGER archive_removed_match_id_ins AFTER INSERT ON %I.%I '
        'REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_removed_archive_match_stmt()',
        rec.schema_name, rec.table_name);
      EXECUTE format(
        'CREATE TRIGGER archive_removed_match_id_upd AFTER UPDATE ON %I.%I '
        'REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_removed_archive_match_stmt()',
        rec.schema_name, rec.table_name);
    ELSE
      EXECUTE format(
        'CREATE TRIGGER archive_removed_competition_season_id_ins AFTER INSERT ON %I.%I '
        'REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_removed_archive_edition_stmt()',
        rec.schema_name, rec.table_name);
      EXECUTE format(
        'CREATE TRIGGER archive_removed_competition_season_id_upd AFTER UPDATE ON %I.%I '
        'REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_removed_archive_edition_stmt()',
        rec.schema_name, rec.table_name);
    END IF;
  END LOOP;
END $$;

-- 4. Lock-free O(1) version_totals counter & incremental ops.refresh_editions (#175 B5) -------------------------------
-- Append-only ops.version_deltas avoids row-lock contention and deadlocks across concurrent ops.resource_versions
-- writers; ops.compact_version_totals() folds committed deltas into ops.version_totals on publish.
CREATE TABLE ops.version_totals (
  id smallint PRIMARY KEY CHECK (id = 1),
  total bigint NOT NULL DEFAULT 0
);
INSERT INTO ops.version_totals (id, total)
SELECT 1, coalesce(sum(version), 0)::bigint FROM ops.resource_versions;

CREATE TABLE ops.version_deltas (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  delta bigint NOT NULL
) WITH (autovacuum_vacuum_scale_factor = 0.01, autovacuum_vacuum_cost_delay = 0);

CREATE TABLE ops.dirty_editions (
  competition_season_id integer PRIMARY KEY
);
CREATE TRIGGER archive_removed_competition_season_id_ins AFTER INSERT ON ops.dirty_editions
  REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_removed_archive_edition_stmt();
CREATE TRIGGER archive_removed_competition_season_id_upd AFTER UPDATE ON ops.dirty_editions
  REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_removed_archive_edition_stmt();

REVOKE ALL ON ops.version_totals, ops.version_deltas, ops.dirty_editions FROM PUBLIC;
GRANT SELECT ON ops.version_totals, ops.version_deltas TO vega_collect, vega_calc;
GRANT SELECT, DELETE ON ops.dirty_editions TO vega_collect, vega_calc;

CREATE FUNCTION ops.version_total() RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
  SELECT (SELECT total FROM ops.version_totals WHERE id = 1)
       + coalesce((SELECT sum(delta) FROM ops.version_deltas), 0)::bigint;
$$;

CREATE FUNCTION ops.compact_version_totals() RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  new_total bigint;
BEGIN
  PERFORM pg_advisory_xact_lock(92005, 0);
  WITH drained AS (
    DELETE FROM ops.version_deltas RETURNING delta
  )
  UPDATE ops.version_totals
  SET total = total + coalesce((SELECT sum(delta) FROM drained), 0)
  WHERE id = 1
  RETURNING total INTO new_total;
  RETURN new_total;
END $$;

REVOKE ALL ON FUNCTION ops.version_total(), ops.compact_version_totals() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.version_total(), ops.compact_version_totals() TO vega_collect, vega_calc;

CREATE FUNCTION ops.version_totals_ins() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  d bigint;
BEGIN
  SELECT coalesce(sum(version), 0)::bigint INTO d FROM new_rows;
  IF d <> 0 THEN
    INSERT INTO ops.version_deltas (delta) VALUES (d);
  END IF;
  INSERT INTO ops.dirty_editions (competition_season_id)
  SELECT DISTINCT resource_id FROM new_rows WHERE resource_kind = 'competition_season'
  ON CONFLICT DO NOTHING;
  RETURN NULL;
END $$;

CREATE FUNCTION ops.version_totals_upd() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  d bigint;
BEGIN
  SELECT (SELECT coalesce(sum(version), 0)::bigint FROM new_rows)
       - (SELECT coalesce(sum(version), 0)::bigint FROM old_rows)
  INTO d;
  IF d <> 0 THEN
    INSERT INTO ops.version_deltas (delta) VALUES (d);
  END IF;
  INSERT INTO ops.dirty_editions (competition_season_id)
  SELECT DISTINCT resource_id FROM new_rows WHERE resource_kind = 'competition_season'
  ON CONFLICT DO NOTHING;
  RETURN NULL;
END $$;

CREATE FUNCTION ops.version_totals_del() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  d bigint;
BEGIN
  SELECT -coalesce(sum(version), 0)::bigint INTO d FROM old_rows;
  IF d <> 0 THEN
    INSERT INTO ops.version_deltas (delta) VALUES (d);
  END IF;
  INSERT INTO ops.dirty_editions (competition_season_id)
  SELECT DISTINCT resource_id FROM old_rows WHERE resource_kind = 'competition_season'
  ON CONFLICT DO NOTHING;
  RETURN NULL;
END $$;

CREATE FUNCTION ops.version_totals_trunc() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  PERFORM pg_advisory_xact_lock(92005, 0);
  DELETE FROM ops.version_deltas;
  UPDATE ops.version_totals SET total = 0 WHERE id = 1;
  DELETE FROM ops.dirty_editions;
  RETURN NULL;
END $$;

CREATE FUNCTION ops.family_state_dirty_editions_ins() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  INSERT INTO ops.dirty_editions (competition_season_id)
  SELECT DISTINCT m.competition_season_id
  FROM new_rows n
  JOIN core.matches m ON m.id = n.match_id
  JOIN core.competition_seasons cs
    ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
  WHERE n.last_success_at IS NOT NULL
  ON CONFLICT DO NOTHING;
  RETURN NULL;
END $$;

CREATE FUNCTION ops.family_state_dirty_editions_upd() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  INSERT INTO ops.dirty_editions (competition_season_id)
  SELECT DISTINCT m.competition_season_id
  FROM new_rows n
  JOIN old_rows o ON o.match_id = n.match_id AND o.family = n.family
  JOIN core.matches m ON m.id = n.match_id
  JOIN core.competition_seasons cs
    ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
  WHERE n.last_success_at IS DISTINCT FROM o.last_success_at
  ON CONFLICT DO NOTHING;
  RETURN NULL;
END $$;

REVOKE ALL ON FUNCTION
  ops.version_totals_ins(), ops.version_totals_upd(), ops.version_totals_del(), ops.version_totals_trunc(),
  ops.family_state_dirty_editions_ins(), ops.family_state_dirty_editions_upd()
FROM PUBLIC;

CREATE TRIGGER resource_versions_totals_ins AFTER INSERT ON ops.resource_versions
  REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.version_totals_ins();
CREATE TRIGGER resource_versions_totals_upd AFTER UPDATE ON ops.resource_versions
  REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.version_totals_upd();
CREATE TRIGGER resource_versions_totals_del AFTER DELETE ON ops.resource_versions
  REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.version_totals_del();
CREATE TRIGGER resource_versions_totals_trunc AFTER TRUNCATE ON ops.resource_versions
  FOR EACH STATEMENT EXECUTE FUNCTION ops.version_totals_trunc();

CREATE TRIGGER family_state_dirty_editions_ins AFTER INSERT ON ops.family_state
  REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.family_state_dirty_editions_ins();
CREATE TRIGGER family_state_dirty_editions_upd AFTER UPDATE ON ops.family_state
  REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.family_state_dirty_editions_upd();

-- Incremental edition refresh: NULL refreshes all editions (full), a non-null array refreshes only those editions.
-- Claims dirty markers BEFORE computing the refresh snapshot so concurrent commits after the drain are never lost.
CREATE FUNCTION ops.refresh_editions(only_editions integer[]) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  changed integer;
BEGIN
  IF only_editions IS NOT NULL AND cardinality(only_editions) = 0 THEN
    RETURN 0;
  END IF;
  IF only_editions IS NULL THEN
    DELETE FROM ops.dirty_editions;
  ELSE
    DELETE FROM ops.dirty_editions WHERE competition_season_id = ANY(only_editions);
  END IF;
  WITH scoped_matches AS (
    SELECT m.id, m.competition_season_id, m.season_id, m.status, m.match_date
    FROM core.matches m
    JOIN core.competition_seasons cs
      ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
    WHERE only_editions IS NULL OR m.competition_season_id = ANY(only_editions)
  ), fresh AS (
    SELECT m.competition_season_id,
      min(m.match_date) AS start_date,
      max(m.match_date) AS end_date,
      count(*) AS match_count,
      count(*) FILTER (WHERE m.status = 'finished') AS finished_count,
      count(*) FILTER (WHERE mc.player_stats = 'ok') AS collected_count,
      max(f.last_success_at) AS retrieved_at
    FROM scoped_matches m
    LEFT JOIN LATERAL (
      SELECT max(fs.last_success_at) AS last_success_at
      FROM ops.family_state fs
      WHERE fs.match_id = m.id
    ) f ON true
    LEFT JOIN core.match_coverage mc ON mc.season_id = m.season_id AND mc.match_id = m.id
    GROUP BY m.competition_season_id
  ), teams AS (
    SELECT ts.competition_season_id, count(*) AS team_count
    FROM core.team_seasons ts
    WHERE only_editions IS NULL OR ts.competition_season_id = ANY(only_editions)
    GROUP BY ts.competition_season_id
  ), next AS (
    SELECT fr.*, coalesce(t.team_count, 0) AS team_count
    FROM fresh fr LEFT JOIN teams t USING (competition_season_id)
  ), gone AS (
    DELETE FROM agg.editions e
    WHERE (only_editions IS NULL OR e.competition_season_id = ANY(only_editions))
      AND NOT EXISTS (SELECT 1 FROM next n WHERE n.competition_season_id = e.competition_season_id)
    RETURNING 1
  ), written AS (
    INSERT INTO agg.editions AS e (competition_season_id, start_date, end_date, match_count, finished_count, collected_count, team_count, retrieved_at)
    SELECT competition_season_id, start_date, end_date, match_count, finished_count, collected_count, team_count, retrieved_at FROM next
    ON CONFLICT (competition_season_id) DO UPDATE SET
      start_date = EXCLUDED.start_date, end_date = EXCLUDED.end_date, match_count = EXCLUDED.match_count,
      finished_count = EXCLUDED.finished_count, collected_count = EXCLUDED.collected_count,
      team_count = EXCLUDED.team_count, retrieved_at = EXCLUDED.retrieved_at, updated_at = now()
    WHERE (e.start_date, e.end_date, e.match_count, e.finished_count, e.collected_count, e.team_count, e.retrieved_at)
      IS DISTINCT FROM (EXCLUDED.start_date, EXCLUDED.end_date, EXCLUDED.match_count, EXCLUDED.finished_count,
                        EXCLUDED.collected_count, EXCLUDED.team_count, EXCLUDED.retrieved_at)
    RETURNING 1
  )
  SELECT (SELECT count(*) FROM gone) + (SELECT count(*) FROM written) INTO changed;
  RETURN changed;
END
$$;
REVOKE ALL ON FUNCTION ops.refresh_editions(integer[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.refresh_editions(integer[]) TO vega_collect, vega_calc;

CREATE OR REPLACE FUNCTION ops.refresh_editions() RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
  SELECT ops.refresh_editions(NULL::integer[]);
$$;

-- 5. Drop superseded index & tune hot-table fillfactor/autovacuum (#176 B6) -------------------------------------------
DROP INDEX IF EXISTS ops.fetch_jobs_pending;

ALTER TABLE agg.player_season_stats SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.team_season_stats   SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.standings           SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.editions            SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE core.matches            SET (fillfactor = 90, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.02);
ALTER TABLE ops.family_state        SET (fillfactor = 90, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.02);
ALTER TABLE ops.resource_versions   SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.01, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE ops.fetch_jobs          SET (autovacuum_vacuum_scale_factor = 0.01, autovacuum_vacuum_cost_delay = 0);
ALTER TABLE ops.dirty_scopes        SET (autovacuum_vacuum_scale_factor = 0.01, autovacuum_vacuum_cost_delay = 0);

-- 6. Monthly fetch_log partition retention (#178 B8) ------------------------------------------------------------------
CREATE FUNCTION ops.purge_old_fetch_log(retain_months integer DEFAULT 3) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  cutoff date;
  part record;
  part_month date;
  dropped integer := 0;
BEGIN
  IF retain_months IS NULL OR retain_months < 1 THEN
    RAISE EXCEPTION 'retain_months must be >= 1';
  END IF;
  cutoff := (date_trunc('month', now() AT TIME ZONE 'UTC') - make_interval(months => retain_months))::date;
  PERFORM pg_advisory_xact_lock(92004, 0);
  FOR part IN
    SELECT c.relname
    FROM pg_inherits i
    JOIN pg_class c ON c.oid = i.inhrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE i.inhparent = 'ops.fetch_log'::regclass
      AND n.nspname = 'ops'
      AND c.relname ~ '^fetch_log_[0-9]{6}$'
    ORDER BY c.relname
  LOOP
    part_month := to_date(substring(part.relname FROM '^fetch_log_([0-9]{6})$'), 'YYYYMM');
    IF part_month < cutoff THEN
      EXECUTE format('DROP TABLE IF EXISTS ops.%I', part.relname);
      dropped := dropped + 1;
    END IF;
  END LOOP;
  RETURN dropped;
END $$;
REVOKE ALL ON FUNCTION ops.purge_old_fetch_log(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.purge_old_fetch_log(integer) TO vega_collect, vega_calc;

-- 7. Dynamic partition pruning in agg.refresh_archive_seasons() (#184 F5) ---------------------------------------------
CREATE OR REPLACE FUNCTION agg.refresh_archive_seasons() RETURNS integer
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
  changed integer;
  archive_seasons integer[];
BEGIN
  PERFORM pg_advisory_xact_lock(92003, 0);
  SELECT coalesce(array_agg(DISTINCT season_id), ARRAY[]::integer[])
  INTO archive_seasons
  FROM core.matches
  WHERE archive_key IS NOT NULL;
  WITH r AS (
    SELECT m.season_id, count(DISTINCT cs.archive_key)::integer AS competitions, count(*)::integer AS matches,
      (count(*) FILTER (WHERE m.home_score IS NOT NULL AND m.away_score IS NOT NULL AND m.status::text <> 'canceled'))::integer AS results,
      (count(*) FILTER (WHERE m.status::text = 'canceled'))::integer AS unplayed,
      (count(*) FILTER (WHERE m.date_unverified))::integer AS unverified_dates
    FROM core.matches m
    JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
    WHERE m.archive_key LIKE 'r:%'
    GROUP BY m.season_id
  ), g AS (
    SELECT m.season_id, count(DISTINCT cs.archive_key)::integer AS competitions, count(*)::integer AS matches,
      sum(e.goals)::integer AS events, sum(e.disagreements)::integer AS score_disagreements, max(m.match_date) AS latest
    FROM (SELECT e.season_id, e.match_id, count(*) AS goals, count(*) FILTER (WHERE e.score_disagreement) AS disagreements
          FROM core.match_events e
          WHERE e.event_type = 'goal' AND e.season_id = ANY(archive_seasons)
          GROUP BY e.season_id, e.match_id) e
    JOIN core.matches m ON m.season_id = e.season_id AND m.id = e.match_id AND m.archive_key IS NOT NULL
    JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
    GROUP BY m.season_id
  ), fresh AS (
    SELECT coalesce(r.season_id, g.season_id) AS season_id,
      coalesce(r.competitions, 0) AS result_competitions, coalesce(r.matches, 0) AS result_matches,
      coalesce(r.results, 0) AS results, coalesce(r.unplayed, 0) AS unplayed, coalesce(r.unverified_dates, 0) AS unverified_dates,
      coalesce(g.competitions, 0) AS goal_competitions, coalesce(g.matches, 0) AS goal_matches,
      coalesce(g.events, 0) AS goal_events, coalesce(g.score_disagreements, 0) AS score_disagreements, g.latest AS latest_goal_match
    FROM r FULL JOIN g ON g.season_id = r.season_id
  ), gone AS (
    DELETE FROM agg.archive_seasons a
    WHERE NOT EXISTS (SELECT 1 FROM fresh f WHERE f.season_id = a.season_id)
    RETURNING 1
  ), written AS (
    INSERT INTO agg.archive_seasons AS a (season_id, result_competitions, result_matches, results, unplayed, unverified_dates,
      goal_competitions, goal_matches, goal_events, score_disagreements, latest_goal_match)
    SELECT f.season_id, f.result_competitions, f.result_matches, f.results, f.unplayed, f.unverified_dates,
      f.goal_competitions, f.goal_matches, f.goal_events, f.score_disagreements, f.latest_goal_match
    FROM fresh f
    ON CONFLICT (season_id) DO UPDATE SET
      result_competitions = EXCLUDED.result_competitions, result_matches = EXCLUDED.result_matches,
      results = EXCLUDED.results, unplayed = EXCLUDED.unplayed, unverified_dates = EXCLUDED.unverified_dates,
      goal_competitions = EXCLUDED.goal_competitions, goal_matches = EXCLUDED.goal_matches,
      goal_events = EXCLUDED.goal_events, score_disagreements = EXCLUDED.score_disagreements,
      latest_goal_match = EXCLUDED.latest_goal_match
    WHERE (a.result_competitions, a.result_matches, a.results, a.unplayed, a.unverified_dates,
           a.goal_competitions, a.goal_matches, a.goal_events, a.score_disagreements, a.latest_goal_match)
      IS DISTINCT FROM
          (EXCLUDED.result_competitions, EXCLUDED.result_matches, EXCLUDED.results, EXCLUDED.unplayed, EXCLUDED.unverified_dates,
           EXCLUDED.goal_competitions, EXCLUDED.goal_matches, EXCLUDED.goal_events, EXCLUDED.score_disagreements, EXCLUDED.latest_goal_match)
    RETURNING 1
  )
  SELECT (SELECT count(*) FROM gone) + (SELECT count(*) FROM written) INTO changed;
  RETURN changed;
END
$$;
