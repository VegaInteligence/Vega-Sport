-- Site-speed BDD & precomputation optimisations (GH #304, #179, #153; 29 Nov 2026).
--
-- 1. Partial indexes on core.matches for finished-match scope lookups (api.season_finished_matches)
--    and home/away upcoming lookups (matches_upcoming_home, matches_upcoming_away).
-- 2. Lean api.season_finished_matches & api.dirty_editions views (eliminating full-season api.fixtures
--    scans in /api/read/home-favourites).
-- 3. Statement-level triggers on core.matches marking affected non-archive/non-cup editions in
--    ops.dirty_editions so direct mutations fall back cleanly to live computation until refreshed.
-- 4. Precomputed agg.edition_table_form (serving /api/read/home tables/ranks/streak/defences) and
--    agg.club_season_directory (serving /api/read/clubs directory & record aggregates), refreshed
--    incrementally from ops.refresh_editions(integer[]) alongside agg.editions.
SET LOCAL lock_timeout = '3s';

-- 1. Partial indexes on core.matches (#179, #304) ---------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS matches_finished_season_edition_kickoff
  ON core.matches (season_id, competition_season_id, kickoff_at DESC NULLS LAST, match_date DESC NULLS LAST, id)
  WHERE status = 'finished' AND home_score IS NOT NULL AND away_score IS NOT NULL AND home_score >= 0 AND away_score >= 0;

CREATE INDEX IF NOT EXISTS matches_upcoming_home
  ON core.matches (home_team_id, kickoff_at, id)
  WHERE status = 'not_started' AND kickoff_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS matches_upcoming_away
  ON core.matches (away_team_id, kickoff_at, id)
  WHERE status = 'not_started' AND kickoff_at IS NOT NULL;

-- 2. Lean views for home-favourites and dirty-edition checks ----------------------------------------------------------
CREATE OR REPLACE VIEW api.season_finished_matches AS
SELECT m.id AS match_id,
  m.season_id,
  m.competition_season_id,
  m.match_date AS day,
  m.kickoff_at,
  coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') AS kickoff,
  coalesce((m.kickoff_at AT TIME ZONE 'Europe/Paris')::date, m.match_date) AS local_day
FROM core.matches m
JOIN core.competition_seasons cs
  ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
WHERE m.status = 'finished'
  AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
  AND m.home_score >= 0 AND m.away_score >= 0;

CREATE OR REPLACE VIEW api.dirty_editions AS
SELECT competition_season_id FROM ops.dirty_editions;

GRANT SELECT ON api.season_finished_matches, api.dirty_editions TO vega_read;

-- 3. Statement-level triggers on core.matches -> ops.dirty_editions ---------------------------------------------------
CREATE FUNCTION ops.matches_dirty_editions_ins() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  INSERT INTO ops.dirty_editions (competition_season_id)
  SELECT DISTINCT n.competition_season_id
  FROM new_rows n
  JOIN core.competition_seasons cs
    ON cs.id = n.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
  ON CONFLICT DO NOTHING;
  RETURN NULL;
END $$;

CREATE FUNCTION ops.matches_dirty_editions_upd() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  INSERT INTO ops.dirty_editions (competition_season_id)
  SELECT DISTINCT x.competition_season_id
  FROM (
    SELECT n.competition_season_id
    FROM new_rows n
    JOIN old_rows o ON o.id = n.id
    WHERE (o.competition_season_id, o.status, o.home_team_id, o.away_team_id, o.home_score, o.away_score,
           o.match_date, o.kickoff_at, o.round_id, o.has_playoff)
      IS DISTINCT FROM
          (n.competition_season_id, n.status, n.home_team_id, n.away_team_id, n.home_score, n.away_score,
           n.match_date, n.kickoff_at, n.round_id, n.has_playoff)
    UNION
    SELECT o.competition_season_id
    FROM new_rows n
    JOIN old_rows o ON o.id = n.id
    WHERE o.competition_season_id IS DISTINCT FROM n.competition_season_id
  ) x
  JOIN core.competition_seasons cs
    ON cs.id = x.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
  ON CONFLICT DO NOTHING;
  RETURN NULL;
END $$;

CREATE FUNCTION ops.matches_dirty_editions_del() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  INSERT INTO ops.dirty_editions (competition_season_id)
  SELECT DISTINCT o.competition_season_id
  FROM old_rows o
  JOIN core.competition_seasons cs
    ON cs.id = o.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
  ON CONFLICT DO NOTHING;
  RETURN NULL;
END $$;

REVOKE ALL ON FUNCTION
  ops.matches_dirty_editions_ins(),
  ops.matches_dirty_editions_upd(),
  ops.matches_dirty_editions_del()
FROM PUBLIC;

CREATE TRIGGER matches_dirty_editions_ins AFTER INSERT ON core.matches
  REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.matches_dirty_editions_ins();
CREATE TRIGGER matches_dirty_editions_upd AFTER UPDATE ON core.matches
  REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.matches_dirty_editions_upd();
CREATE TRIGGER matches_dirty_editions_del AFTER DELETE ON core.matches
  REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.matches_dirty_editions_del();

-- 4. Precomputed agg.edition_table_form & agg.club_season_directory ---------------------------------------------------
CREATE TABLE agg.edition_table_form (
  season_id smallint NOT NULL,
  competition_season_id integer NOT NULL REFERENCES core.competition_seasons(id) ON DELETE CASCADE,
  team_id integer NOT NULL,
  scheduled integer NOT NULL,
  played integer NOT NULL,
  points integer NOT NULL,
  goals_for integer NOT NULL,
  goals_against integer NOT NULL,
  clean_sheets integer NOT NULL,
  streak integer NOT NULL,
  results text[] NOT NULL,
  cumulative bigint[] NOT NULL,
  difference integer NOT NULL,
  form text[] NOT NULL,
  rank integer NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (competition_season_id, team_id)
) WITH (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);

CREATE INDEX edition_table_form_season_edition
  ON agg.edition_table_form (season_id, competition_season_id);

CREATE TRIGGER archive_removed_competition_season_id_ins AFTER INSERT ON agg.edition_table_form
  REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_removed_archive_edition_stmt();
CREATE TRIGGER archive_removed_competition_season_id_upd AFTER UPDATE ON agg.edition_table_form
  REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_removed_archive_edition_stmt();

CREATE TABLE agg.club_season_directory (
  season_id smallint NOT NULL,
  competition_season_id integer NOT NULL REFERENCES core.competition_seasons(id) ON DELETE CASCADE,
  team_id integer NOT NULL,
  match_count integer NOT NULL,
  first_chronology timestamptz,
  first_order_seq integer NOT NULL,
  last_chronology timestamptz,
  last_order_seq integer NOT NULL,
  max_order_seq integer NOT NULL,
  rec_played integer NOT NULL,
  rec_won integer NOT NULL,
  rec_drawn integer NOT NULL,
  rec_lost integer NOT NULL,
  rec_points integer NOT NULL,
  rec_gf integer NOT NULL,
  rec_ga integer NOT NULL,
  rec_cs integer NOT NULL,
  home_played integer NOT NULL,
  home_won integer NOT NULL,
  home_drawn integer NOT NULL,
  home_lost integer NOT NULL,
  home_points integer NOT NULL,
  home_gf integer NOT NULL,
  home_ga integer NOT NULL,
  home_cs integer NOT NULL,
  away_played integer NOT NULL,
  away_won integer NOT NULL,
  away_drawn integer NOT NULL,
  away_lost integer NOT NULL,
  away_points integer NOT NULL,
  away_gf integer NOT NULL,
  away_ga integer NOT NULL,
  away_cs integer NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (competition_season_id, team_id)
) WITH (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);

CREATE INDEX club_season_directory_season_edition
  ON agg.club_season_directory (season_id, competition_season_id);

CREATE TRIGGER archive_removed_competition_season_id_ins AFTER INSERT ON agg.club_season_directory
  REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_removed_archive_edition_stmt();
CREATE TRIGGER archive_removed_competition_season_id_upd AFTER UPDATE ON agg.club_season_directory
  REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_removed_archive_edition_stmt();

REVOKE ALL ON agg.edition_table_form, agg.club_season_directory FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON agg.edition_table_form, agg.club_season_directory TO vega_calc;

CREATE OR REPLACE VIEW api.edition_table_form AS
SELECT f.season_id,
  f.competition_season_id,
  coalesce(ck.provider_key, 'l_v' || lpad(cs.competition_id::text, 7, '0')) AS league_id,
  f.team_id AS internal_team_id,
  coalesce(tk.provider_key, 't_v' || lpad(f.team_id::text, 7, '0')) AS team_id,
  t.name,
  ti.source_url AS image_url,
  f.scheduled,
  f.played,
  f.points,
  f.goals_for,
  f.goals_against,
  f.clean_sheets,
  f.streak,
  f.results,
  f.cumulative,
  f.difference,
  f.form,
  f.rank
FROM agg.edition_table_form f
JOIN core.competition_seasons cs ON cs.id = f.competition_season_id
JOIN core.teams t ON t.id = f.team_id
LEFT JOIN core.assets ti ON ti.id = t.crest_asset_id
LEFT JOIN core.provider_ids ck
  ON ck.entity_type = 'competition' AND ck.provider = 'pitchapi' AND ck.entity_id = cs.competition_id AND ck.is_current
LEFT JOIN core.provider_ids tk
  ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = f.team_id AND tk.is_current;

CREATE OR REPLACE VIEW api.club_season_directory AS
SELECT d.season_id,
  d.competition_season_id,
  coalesce(ck.provider_key, 'l_v' || lpad(cs.competition_id::text, 7, '0')) AS league_id,
  c.name AS league,
  c.country_code AS league_country,
  d.team_id AS internal_team_id,
  coalesce(tk.provider_key, 't_v' || lpad(d.team_id::text, 7, '0')) AS team_id,
  t.name,
  ti.source_url AS image_url,
  t.country_code AS country,
  d.match_count,
  d.first_chronology,
  d.first_order_seq,
  d.last_chronology,
  d.last_order_seq,
  d.max_order_seq,
  d.rec_played, d.rec_won, d.rec_drawn, d.rec_lost, d.rec_points, d.rec_gf, d.rec_ga, d.rec_cs,
  d.home_played, d.home_won, d.home_drawn, d.home_lost, d.home_points, d.home_gf, d.home_ga, d.home_cs,
  d.away_played, d.away_won, d.away_drawn, d.away_lost, d.away_points, d.away_gf, d.away_ga, d.away_cs
FROM agg.club_season_directory d
JOIN core.competition_seasons cs ON cs.id = d.competition_season_id
JOIN core.competitions c ON c.id = cs.competition_id
JOIN core.teams t ON t.id = d.team_id
LEFT JOIN core.assets ti ON ti.id = t.crest_asset_id
LEFT JOIN core.provider_ids ck
  ON ck.entity_type = 'competition' AND ck.provider = 'pitchapi' AND ck.entity_id = cs.competition_id AND ck.is_current
LEFT JOIN core.provider_ids tk
  ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = d.team_id AND tk.is_current;

GRANT SELECT ON api.edition_table_form, api.club_season_directory TO vega_read;

-- 5. Incremental refresh functions ------------------------------------------------------------------------------------
CREATE FUNCTION ops.refresh_edition_table_form(only_editions integer[]) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  changed integer;
BEGIN
  IF only_editions IS NOT NULL AND cardinality(only_editions) = 0 THEN
    RETURN 0;
  END IF;
  WITH scoped_matches AS (
    SELECT m.id,
      m.season_id,
      m.competition_season_id,
      coalesce(mk.provider_key, 'm_v' || lpad(m.id::text, 7, '0')) AS match_public_id,
      coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') AS kickoff,
      m.home_team_id,
      m.away_team_id,
      m.home_score,
      m.away_score,
      (m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
        AND m.home_score >= 0 AND m.away_score >= 0) AS scored
    FROM core.matches m
    JOIN core.competition_seasons cs
      ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
    LEFT JOIN core.provider_ids ck
      ON ck.entity_type = 'competition' AND ck.provider = 'pitchapi' AND ck.entity_id = cs.competition_id AND ck.is_current
    LEFT JOIN core.rounds r ON r.id = m.round_id
    LEFT JOIN core.provider_ids mk
      ON mk.entity_type = 'match' AND mk.provider = 'pitchapi' AND mk.entity_id = m.id AND mk.is_current
    WHERE (only_editions IS NULL OR m.competition_season_id = ANY(only_editions))
      AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL AND m.home_team_id <> m.away_team_id
      AND (
        coalesce(ck.provider_key, 'l_v' || lpad(cs.competition_id::text, 7, '0')) <> ALL(ARRAY['l_0bfbkO','l_38d9HA','l_2WZ2tt']::text[])
        OR (NOT coalesce(m.has_playoff, false) AND r.name ~* '^(league stage - round )?[0-9]+$')
      )
  ), sides AS (
    SELECT m.season_id, m.competition_season_id, m.match_public_id, m.kickoff, m.scored,
      s.team_id, s.gf, s.ga
    FROM scoped_matches m
    CROSS JOIN LATERAL (VALUES
      (m.home_team_id, m.home_score, m.away_score),
      (m.away_team_id, m.away_score, m.home_score)
    ) AS s(team_id, gf, ga)
  ), edition_teams AS (
    SELECT season_id, competition_season_id, team_id, count(*)::int AS scheduled
    FROM sides
    GROUP BY season_id, competition_season_id, team_id
  ), game_points AS (
    SELECT s.competition_season_id, s.team_id, s.gf, s.ga,
      CASE WHEN s.gf > s.ga THEN 3 WHEN s.gf = s.ga THEN 1 ELSE 0 END AS points,
      CASE WHEN s.gf > s.ga THEN 'W' WHEN s.gf = s.ga THEN 'D' ELSE 'L' END AS outcome,
      row_number() OVER (PARTITION BY s.competition_season_id, s.team_id ORDER BY s.kickoff NULLS LAST, s.match_public_id) AS game_number
    FROM sides s
    WHERE s.scored
  ), game_history AS (
    SELECT g.*,
      sum(g.points) OVER (PARTITION BY g.competition_season_id, g.team_id ORDER BY g.game_number) AS cumulative
    FROM game_points g
  ), records AS (
    SELECT competition_season_id, team_id,
      count(*)::int AS played,
      sum(points)::int AS points,
      sum(gf)::int AS goals_for,
      sum(ga)::int AS goals_against,
      count(*) FILTER (WHERE ga = 0)::int AS clean_sheets,
      array_agg(outcome ORDER BY game_number) AS results,
      array_agg(cumulative ORDER BY game_number) AS cumulative,
      (count(*) - coalesce(max(game_number) FILTER (WHERE outcome <> 'W'), 0))::int AS streak
    FROM game_history
    GROUP BY competition_season_id, team_id
  ), joined AS (
    SELECT et.season_id, et.competition_season_id, et.team_id, et.scheduled,
      coalesce(r.played, 0) AS played,
      coalesce(r.points, 0) AS points,
      coalesce(r.goals_for, 0) AS goals_for,
      coalesce(r.goals_against, 0) AS goals_against,
      coalesce(r.clean_sheets, 0) AS clean_sheets,
      coalesce(r.streak, 0) AS streak,
      coalesce(r.results, ARRAY[]::text[]) AS results,
      coalesce(r.cumulative, ARRAY[]::bigint[]) AS cumulative,
      coalesce(r.goals_for - r.goals_against, 0) AS difference,
      coalesce(r.results[greatest(1, r.played - 4):r.played], ARRAY[]::text[]) AS form,
      t.name AS team_name,
      coalesce(tk.provider_key, 't_v' || lpad(et.team_id::text, 7, '0')) AS team_public_id
    FROM edition_teams et
    LEFT JOIN records r USING (competition_season_id, team_id)
    JOIN core.teams t ON t.id = et.team_id
    LEFT JOIN core.provider_ids tk
      ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = et.team_id AND tk.is_current
  ), fresh AS (
    SELECT season_id, competition_season_id, team_id, scheduled, played, points, goals_for, goals_against,
      clean_sheets, streak, results, cumulative, difference, form,
      row_number() OVER (
        PARTITION BY competition_season_id
        ORDER BY points DESC, difference DESC, goals_for DESC,
          regexp_replace(normalize(lower(coalesce(team_name, '')), NFD), U&'[\0300-\036F]', '', 'g'),
          team_name COLLATE "C",
          team_public_id
      )::int AS rank
    FROM joined
  ), gone AS (
    DELETE FROM agg.edition_table_form e
    WHERE (only_editions IS NULL OR e.competition_season_id = ANY(only_editions))
      AND NOT EXISTS (
        SELECT 1 FROM fresh f
        WHERE f.competition_season_id = e.competition_season_id AND f.team_id = e.team_id
      )
    RETURNING 1
  ), written AS (
    INSERT INTO agg.edition_table_form AS e (
      season_id, competition_season_id, team_id, scheduled, played, points, goals_for, goals_against,
      clean_sheets, streak, results, cumulative, difference, form, rank
    )
    SELECT season_id, competition_season_id, team_id, scheduled, played, points, goals_for, goals_against,
      clean_sheets, streak, results, cumulative, difference, form, rank
    FROM fresh
    ON CONFLICT (competition_season_id, team_id) DO UPDATE SET
      season_id = EXCLUDED.season_id,
      scheduled = EXCLUDED.scheduled,
      played = EXCLUDED.played,
      points = EXCLUDED.points,
      goals_for = EXCLUDED.goals_for,
      goals_against = EXCLUDED.goals_against,
      clean_sheets = EXCLUDED.clean_sheets,
      streak = EXCLUDED.streak,
      results = EXCLUDED.results,
      cumulative = EXCLUDED.cumulative,
      difference = EXCLUDED.difference,
      form = EXCLUDED.form,
      rank = EXCLUDED.rank,
      updated_at = now()
    WHERE (e.season_id, e.scheduled, e.played, e.points, e.goals_for, e.goals_against,
           e.clean_sheets, e.streak, e.results, e.cumulative, e.difference, e.form, e.rank)
      IS DISTINCT FROM
          (EXCLUDED.season_id, EXCLUDED.scheduled, EXCLUDED.played, EXCLUDED.points, EXCLUDED.goals_for, EXCLUDED.goals_against,
           EXCLUDED.clean_sheets, EXCLUDED.streak, EXCLUDED.results, EXCLUDED.cumulative, EXCLUDED.difference, EXCLUDED.form, EXCLUDED.rank)
    RETURNING 1
  )
  SELECT (SELECT count(*) FROM gone) + (SELECT count(*) FROM written) INTO changed;
  RETURN changed;
END
$$;

CREATE FUNCTION ops.refresh_club_season_directory(only_editions integer[]) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  changed integer;
BEGIN
  IF only_editions IS NOT NULL AND cardinality(only_editions) = 0 THEN
    RETURN 0;
  END IF;
  WITH sides AS (
    SELECT m.season_id,
      m.competition_season_id,
      m.id AS order_seq,
      coalesce(m.kickoff_at, (m.match_date::timestamp AT TIME ZONE 'UTC')) AS chronology,
      x.side,
      x.team_id,
      x.own,
      x.against,
      (m.status = 'finished' AND x.own IS NOT NULL AND x.against IS NOT NULL) AS scored
    FROM core.matches m
    JOIN core.competition_seasons cs
      ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
    CROSS JOIN LATERAL (VALUES
      ('home', m.home_team_id, m.home_score, m.away_score),
      ('away', m.away_team_id, m.away_score, m.home_score)
    ) AS x(side, team_id, own, against)
    WHERE (only_editions IS NULL OR m.competition_season_id = ANY(only_editions))
      AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL AND m.home_team_id <> m.away_team_id
  ), first_seen AS (
    SELECT DISTINCT ON (competition_season_id, team_id)
      competition_season_id, team_id, chronology AS first_chronology, order_seq AS first_order_seq
    FROM sides
    ORDER BY competition_season_id, team_id, chronology ASC NULLS LAST, order_seq ASC
  ), last_seen AS (
    SELECT DISTINCT ON (competition_season_id, team_id)
      competition_season_id, team_id, chronology AS last_chronology, order_seq AS last_order_seq
    FROM sides
    ORDER BY competition_season_id, team_id, chronology DESC NULLS LAST, order_seq ASC
  ), agg_rows AS (
    SELECT season_id, competition_season_id, team_id,
      count(*)::int AS match_count,
      max(order_seq)::int AS max_order_seq,
      count(*) FILTER (WHERE scored)::int AS rec_played,
      count(*) FILTER (WHERE scored AND own > against)::int AS rec_won,
      count(*) FILTER (WHERE scored AND own = against)::int AS rec_drawn,
      count(*) FILTER (WHERE scored AND own < against)::int AS rec_lost,
      coalesce(sum(CASE WHEN own > against THEN 3 WHEN own = against THEN 1 ELSE 0 END) FILTER (WHERE scored), 0)::int AS rec_points,
      coalesce(sum(own) FILTER (WHERE scored), 0)::int AS rec_gf,
      coalesce(sum(against) FILTER (WHERE scored), 0)::int AS rec_ga,
      count(*) FILTER (WHERE scored AND against = 0)::int AS rec_cs,
      count(*) FILTER (WHERE scored AND side = 'home')::int AS home_played,
      count(*) FILTER (WHERE scored AND side = 'home' AND own > against)::int AS home_won,
      count(*) FILTER (WHERE scored AND side = 'home' AND own = against)::int AS home_drawn,
      count(*) FILTER (WHERE scored AND side = 'home' AND own < against)::int AS home_lost,
      coalesce(sum(CASE WHEN own > against THEN 3 WHEN own = against THEN 1 ELSE 0 END) FILTER (WHERE scored AND side = 'home'), 0)::int AS home_points,
      coalesce(sum(own) FILTER (WHERE scored AND side = 'home'), 0)::int AS home_gf,
      coalesce(sum(against) FILTER (WHERE scored AND side = 'home'), 0)::int AS home_ga,
      count(*) FILTER (WHERE scored AND side = 'home' AND against = 0)::int AS home_cs,
      count(*) FILTER (WHERE scored AND side = 'away')::int AS away_played,
      count(*) FILTER (WHERE scored AND side = 'away' AND own > against)::int AS away_won,
      count(*) FILTER (WHERE scored AND side = 'away' AND own = against)::int AS away_drawn,
      count(*) FILTER (WHERE scored AND side = 'away' AND own < against)::int AS away_lost,
      coalesce(sum(CASE WHEN own > against THEN 3 WHEN own = against THEN 1 ELSE 0 END) FILTER (WHERE scored AND side = 'away'), 0)::int AS away_points,
      coalesce(sum(own) FILTER (WHERE scored AND side = 'away'), 0)::int AS away_gf,
      coalesce(sum(against) FILTER (WHERE scored AND side = 'away'), 0)::int AS away_ga,
      count(*) FILTER (WHERE scored AND side = 'away' AND against = 0)::int AS away_cs
    FROM sides
    GROUP BY season_id, competition_season_id, team_id
  ), fresh AS (
    SELECT a.*, f.first_chronology, f.first_order_seq, l.last_chronology, l.last_order_seq
    FROM agg_rows a
    JOIN first_seen f USING (competition_season_id, team_id)
    JOIN last_seen l USING (competition_season_id, team_id)
  ), gone AS (
    DELETE FROM agg.club_season_directory d
    WHERE (only_editions IS NULL OR d.competition_season_id = ANY(only_editions))
      AND NOT EXISTS (
        SELECT 1 FROM fresh f
        WHERE f.competition_season_id = d.competition_season_id AND f.team_id = d.team_id
      )
    RETURNING 1
  ), written AS (
    INSERT INTO agg.club_season_directory AS d (
      season_id, competition_season_id, team_id, match_count,
      first_chronology, first_order_seq, last_chronology, last_order_seq, max_order_seq,
      rec_played, rec_won, rec_drawn, rec_lost, rec_points, rec_gf, rec_ga, rec_cs,
      home_played, home_won, home_drawn, home_lost, home_points, home_gf, home_ga, home_cs,
      away_played, away_won, away_drawn, away_lost, away_points, away_gf, away_ga, away_cs
    )
    SELECT season_id, competition_season_id, team_id, match_count,
      first_chronology, first_order_seq, last_chronology, last_order_seq, max_order_seq,
      rec_played, rec_won, rec_drawn, rec_lost, rec_points, rec_gf, rec_ga, rec_cs,
      home_played, home_won, home_drawn, home_lost, home_points, home_gf, home_ga, home_cs,
      away_played, away_won, away_drawn, away_lost, away_points, away_gf, away_ga, away_cs
    FROM fresh
    ON CONFLICT (competition_season_id, team_id) DO UPDATE SET
      season_id = EXCLUDED.season_id,
      match_count = EXCLUDED.match_count,
      first_chronology = EXCLUDED.first_chronology,
      first_order_seq = EXCLUDED.first_order_seq,
      last_chronology = EXCLUDED.last_chronology,
      last_order_seq = EXCLUDED.last_order_seq,
      max_order_seq = EXCLUDED.max_order_seq,
      rec_played = EXCLUDED.rec_played, rec_won = EXCLUDED.rec_won, rec_drawn = EXCLUDED.rec_drawn,
      rec_lost = EXCLUDED.rec_lost, rec_points = EXCLUDED.rec_points, rec_gf = EXCLUDED.rec_gf,
      rec_ga = EXCLUDED.rec_ga, rec_cs = EXCLUDED.rec_cs,
      home_played = EXCLUDED.home_played, home_won = EXCLUDED.home_won, home_drawn = EXCLUDED.home_drawn,
      home_lost = EXCLUDED.home_lost, home_points = EXCLUDED.home_points, home_gf = EXCLUDED.home_gf,
      home_ga = EXCLUDED.home_ga, home_cs = EXCLUDED.home_cs,
      away_played = EXCLUDED.away_played, away_won = EXCLUDED.away_won, away_drawn = EXCLUDED.away_drawn,
      away_lost = EXCLUDED.away_lost, away_points = EXCLUDED.away_points, away_gf = EXCLUDED.away_gf,
      away_ga = EXCLUDED.away_ga, away_cs = EXCLUDED.away_cs,
      updated_at = now()
    WHERE (d.season_id, d.match_count, d.first_chronology, d.first_order_seq, d.last_chronology, d.last_order_seq, d.max_order_seq,
           d.rec_played, d.rec_won, d.rec_drawn, d.rec_lost, d.rec_points, d.rec_gf, d.rec_ga, d.rec_cs,
           d.home_played, d.home_won, d.home_drawn, d.home_lost, d.home_points, d.home_gf, d.home_ga, d.home_cs,
           d.away_played, d.away_won, d.away_drawn, d.away_lost, d.away_points, d.away_gf, d.away_ga, d.away_cs)
      IS DISTINCT FROM
          (EXCLUDED.season_id, EXCLUDED.match_count, EXCLUDED.first_chronology, EXCLUDED.first_order_seq, EXCLUDED.last_chronology, EXCLUDED.last_order_seq, EXCLUDED.max_order_seq,
           EXCLUDED.rec_played, EXCLUDED.rec_won, EXCLUDED.rec_drawn, EXCLUDED.rec_lost, EXCLUDED.rec_points, EXCLUDED.rec_gf, EXCLUDED.rec_ga, EXCLUDED.rec_cs,
           EXCLUDED.home_played, EXCLUDED.home_won, EXCLUDED.home_drawn, EXCLUDED.home_lost, EXCLUDED.home_points, EXCLUDED.home_gf, EXCLUDED.home_ga, EXCLUDED.home_cs,
           EXCLUDED.away_played, EXCLUDED.away_won, EXCLUDED.away_drawn, EXCLUDED.away_lost, EXCLUDED.away_points, EXCLUDED.away_gf, EXCLUDED.away_ga, EXCLUDED.away_cs)
    RETURNING 1
  )
  SELECT (SELECT count(*) FROM gone) + (SELECT count(*) FROM written) INTO changed;
  RETURN changed;
END
$$;

REVOKE ALL ON FUNCTION ops.refresh_edition_table_form(integer[]), ops.refresh_club_season_directory(integer[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.refresh_edition_table_form(integer[]), ops.refresh_club_season_directory(integer[]) TO vega_collect, vega_calc;

-- Update ops.refresh_editions(integer[]) to also refresh agg.edition_table_form and agg.club_season_directory,
-- preserving drain-before-read on ops.dirty_editions.
CREATE OR REPLACE FUNCTION ops.refresh_editions(only_editions integer[]) RETURNS integer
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
  PERFORM ops.refresh_edition_table_form(only_editions);
  PERFORM ops.refresh_club_season_directory(only_editions);
  RETURN changed;
END
$$;

-- Backfill precomputed tables for existing data.
SELECT ops.refresh_edition_table_form(NULL);
SELECT ops.refresh_club_season_directory(NULL);
