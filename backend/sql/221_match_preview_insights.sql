-- vega:online
-- Pre-game tactical & contextual insights (Matchup tactique, xPos, schedule congestion,
-- 8-axis style profiles, vs similar sides, player scoring/rotation/vs-opponent rates).
-- Strictly additive online migration: zero DDL or locks on existing core.*/agg.* tables,
-- no foreign keys to core.matches/core.teams/core.competition_seasons, and no new api.* views
-- (exposed via SECURITY DEFINER function api.match_preview_bundle(integer) for vega_read).
SET LOCAL lock_timeout = '3s';

-- 1. Pre-aggregated attacking-third channel distribution per (competition_season, team).
CREATE TABLE IF NOT EXISTS agg.team_attacking_zones (
  competition_season_id integer NOT NULL,
  season_id smallint NOT NULL,
  team_id integer NOT NULL,
  matches integer NOT NULL CHECK (matches >= 0),
  left_actions double precision NOT NULL DEFAULT 0 CHECK (left_actions >= 0),
  centre_actions double precision NOT NULL DEFAULT 0 CHECK (centre_actions >= 0),
  right_actions double precision NOT NULL DEFAULT 0 CHECK (right_actions >= 0),
  total_actions double precision NOT NULL DEFAULT 0 CHECK (total_actions >= 0),
  source text NOT NULL DEFAULT 'heatmaps' CHECK (source IN ('heatmaps', 'actions', 'shots', 'mixed')),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (competition_season_id, team_id)
);
CREATE INDEX IF NOT EXISTS team_attacking_zones_season_idx
  ON agg.team_attacking_zones (season_id, team_id);

-- 2. Pre-aggregated defensive concessions per opposing tactical slot (9-slot grid).
CREATE TABLE IF NOT EXISTS agg.team_conceded_by_position (
  competition_season_id integer NOT NULL,
  season_id smallint NOT NULL,
  team_id integer NOT NULL,
  slot text NOT NULL CHECK (slot IN ('LW', 'CF', 'RW', 'CAM', 'CDM', 'CM', 'LB', 'CB', 'RB')),
  matches integer NOT NULL CHECK (matches >= 0),
  goals integer NOT NULL DEFAULT 0 CHECK (goals >= 0),
  assists integer NOT NULL DEFAULT 0 CHECK (assists >= 0),
  gi integer NOT NULL DEFAULT 0 CHECK (gi >= 0),
  xg double precision NOT NULL DEFAULT 0 CHECK (xg >= 0),
  xa double precision NOT NULL DEFAULT 0 CHECK (xa >= 0),
  xg_matches integer NOT NULL DEFAULT 0 CHECK (xg_matches >= 0),
  xt double precision,
  xt_matches integer NOT NULL DEFAULT 0 CHECK (xt_matches >= 0),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (competition_season_id, team_id, slot)
);
CREATE INDEX IF NOT EXISTS team_conceded_by_position_season_idx
  ON agg.team_conceded_by_position (season_id, team_id);

GRANT SELECT, INSERT, UPDATE, DELETE ON agg.team_attacking_zones, agg.team_conceded_by_position TO vega_calc;

-- Guard unprotected competition_season_id references against tombstoned archive editions (141_archive_removal_guards.sql, §24).
-- Using triggers instead of foreign keys keeps this migration strictly -- vega:online (zero locks on core.competition_seasons).
DROP TRIGGER IF EXISTS archive_removed_competition_season_id ON agg.team_attacking_zones;
CREATE TRIGGER archive_removed_competition_season_id
  BEFORE INSERT OR UPDATE OF competition_season_id ON agg.team_attacking_zones
  FOR EACH ROW
  WHEN (NEW.competition_season_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('edition', 'competition_season_id');

DROP TRIGGER IF EXISTS archive_removed_competition_season_id ON agg.team_conceded_by_position;
CREATE TRIGGER archive_removed_competition_season_id
  BEFORE INSERT OR UPDATE OF competition_season_id ON agg.team_conceded_by_position
  FOR EACH ROW
  WHEN (NEW.competition_season_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('edition', 'competition_season_id');

-- 3. Deterministic 9-slot tactical decoder matching power.py:role_of orientation
--    (tens = vertical row 3..11; units = horizontal lane 1,2=left, 4..6=centre, 8,9=right).
CREATE OR REPLACE FUNCTION core.tactical_slot(
  pos smallint,
  formation text DEFAULT NULL,
  top_pos smallint DEFAULT NULL
) RETURNS text
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
DECLARE
  row_num integer;
  place_num integer;
  digits text;
  back_three boolean;
  front_four boolean;
BEGIN
  IF pos IS NULL OR pos <= 3 OR pos = 11 THEN
    RETURN NULL;
  END IF;
  row_num := pos / 10;
  place_num := pos % 10;
  digits := regexp_replace(coalesce(formation, ''), '[^0-9]', '', 'g');
  back_three := length(digits) >= 3 AND left(digits, 1) = '3';
  front_four := length(digits) >= 3 AND right(digits, 1) = '4';

  IF row_num = 3 THEN
    IF place_num IN (1, 2) THEN RETURN 'LB';
    ELSIF place_num IN (8, 9) THEN RETURN 'RB';
    ELSE RETURN 'CB';
    END IF;
  ELSIF row_num = 4 THEN
    IF place_num <= 4 THEN RETURN 'LB';
    ELSIF place_num >= 6 THEN RETURN 'RB';
    ELSE RETURN 'CB';
    END IF;
  ELSIF row_num = 5 THEN
    IF place_num IN (1, 2) THEN RETURN 'LB';
    ELSIF place_num IN (8, 9) THEN RETURN 'RB';
    ELSE RETURN 'CDM';
    END IF;
  ELSIF row_num = 6 THEN
    IF place_num IN (1, 2) THEN RETURN CASE WHEN back_three THEN 'LB' ELSE 'LW' END;
    ELSIF place_num IN (8, 9) THEN RETURN CASE WHEN back_three THEN 'RB' ELSE 'RW' END;
    ELSIF place_num IN (3, 7) THEN RETURN 'CM';
    ELSE RETURN 'CDM';
    END IF;
  ELSIF row_num = 7 THEN
    IF place_num IN (1, 2) THEN RETURN CASE WHEN back_three THEN 'LB' ELSE 'LW' END;
    ELSIF place_num IN (8, 9) THEN RETURN CASE WHEN back_three THEN 'RB' ELSE 'RW' END;
    ELSE RETURN 'CM';
    END IF;
  ELSIF row_num = 8 THEN
    IF place_num IN (1, 2) THEN RETURN CASE WHEN back_three THEN 'LB' ELSE 'LW' END;
    ELSIF place_num IN (8, 9) THEN RETURN CASE WHEN back_three THEN 'RB' ELSE 'RW' END;
    ELSE RETURN 'CAM';
    END IF;
  ELSIF row_num = 9 THEN
    IF place_num IN (1, 2, 3) THEN RETURN 'LW';
    ELSIF place_num IN (7, 8, 9) THEN RETURN 'RW';
    ELSIF coalesce(top_pos, 100) / 10 <= 9 THEN RETURN 'CF';
    ELSE RETURN 'CAM';
    END IF;
  ELSIF row_num IN (10, 11) THEN
    IF place_num IN (1, 2) THEN RETURN 'LW';
    ELSIF place_num IN (8, 9) THEN RETURN 'RW';
    ELSIF place_num = 3 THEN RETURN CASE WHEN front_four THEN 'CF' ELSE 'LW' END;
    ELSIF place_num = 7 THEN RETURN CASE WHEN front_four THEN 'CF' ELSE 'RW' END;
    ELSE RETURN 'CF';
    END IF;
  END IF;
  RETURN NULL;
END
$$;

REVOKE ALL ON FUNCTION core.tactical_slot(smallint, text, smallint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.tactical_slot(smallint, text, smallint) TO vega_calc, vega_read;

-- 4. Single-snapshot pre-game insights bundle for GET /api/matches/{id}/preview.
--    Uses no wall-clock functions (pure relative to m.kickoff_at) so ops.track_data_changes()
--    validates it cleanly under data-versions v2.
CREATE OR REPLACE FUNCTION api.match_preview_bundle(p_match_key integer)
RETURNS jsonb
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH fixture AS MATERIALIZED (
    SELECT
      m.id AS match_id,
      api.public_id('match', m.id) AS match_public_id,
      m.season_id,
      m.competition_season_id,
      m.home_team_id,
      m.away_team_id,
      api.public_id('team', m.home_team_id) AS home_team_public_id,
      api.public_id('team', m.away_team_id) AS away_team_public_id,
      h.name AS home_name,
      a.name AS away_name,
      coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') AS kickoff_at,
      m.match_date,
      m.status::text AS status,
      m.revision,
      co.kind::text AS comp_kind,
      co.name AS comp_name
    FROM core.matches m
    JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
    JOIN core.competitions co ON co.id = cs.competition_id
    JOIN core.teams h ON h.id = m.home_team_id
    JOIN core.teams a ON a.id = m.away_team_id
    WHERE m.id = p_match_key
  ),
  forecast AS (
    SELECT
      coalesce(lf.home_goals, mf.home_goals)::double precision AS home_goals,
      coalesce(lf.away_goals, mf.away_goals)::double precision AS away_goals,
      coalesce(lf.home_win, mf.home_win)::double precision AS home_win,
      coalesce(lf.draw, mf.draw)::double precision AS draw,
      coalesce(lf.away_win, mf.away_win)::double precision AS away_win,
      CASE WHEN lf.match_id IS NOT NULL THEN 'lineup' WHEN mf.match_id IS NOT NULL THEN 'base' END AS source
    FROM fixture f
    LEFT JOIN agg.match_lineup_forecasts lf ON lf.match_id = f.match_id AND lf.season_id = f.season_id
    LEFT JOIN agg.match_forecasts mf ON mf.match_id = f.match_id AND mf.season_id = f.season_id
  ),
  -- League table vs xPos (only for league editions with >= 4 teams having xPts >= 3 matches)
  league_xpts AS MATERIALIZED (
    SELECT
      ts.team_id,
      ts.matches,
      ts.points,
      ts.goals_for,
      ts.goals_against,
      ts.xpts::double precision AS xpts,
      ts.xpts_matches,
      coalesce(ts.has_xg_for, 0)::double precision - coalesce(ts.has_xg_against, 0)::double precision AS xgd,
      st.position AS official_pos
    FROM fixture f
    JOIN agg.team_season_stats ts ON ts.competition_season_id = f.competition_season_id AND ts.season_id = f.season_id
    LEFT JOIN LATERAL (
      SELECT s.position
      FROM agg.standings s
      WHERE s.competition_season_id = f.competition_season_id
        AND s.team_id = ts.team_id
        AND s.group_name IS NULL
        AND (s.stage IS NULL OR s.stage = 'regular')
      ORDER BY (s.stage IS NULL) DESC, s.id ASC
      LIMIT 1
    ) st ON true
    WHERE f.comp_kind = 'league'
  ),
  league_ranked AS (
    SELECT
      lx.team_id,
      count(*) OVER ()::integer AS league_size,
      count(*) FILTER (WHERE lx.xpts IS NOT NULL AND lx.xpts_matches >= 3) OVER ()::integer AS xpts_teams,
      coalesce(
        lx.official_pos::integer,
        row_number() OVER (ORDER BY lx.points DESC, (lx.goals_for - lx.goals_against) DESC, lx.goals_for DESC, lx.team_id)::integer
      ) AS table_pos,
      CASE
        WHEN lx.xpts IS NOT NULL AND lx.xpts_matches >= 3 THEN
          row_number() OVER (
            ORDER BY
              (lx.xpts IS NULL OR lx.xpts_matches < 3),
              lx.xpts DESC NULLS LAST,
              lx.xgd DESC NULLS LAST,
              lx.team_id
          )::integer
      END AS xpos,
      lx.xpts,
      lx.xpts_matches
    FROM league_xpts lx
  ),
  xpos_rows AS (
    SELECT
      CASE WHEN lr.team_id = f.home_team_id THEN 'home' WHEN lr.team_id = f.away_team_id THEN 'away' END AS side,
      api.public_id('team', lr.team_id) AS team_id,
      lr.table_pos,
      lr.xpos,
      lr.xpts,
      lr.xpts_matches,
      lr.league_size
    FROM fixture f
    JOIN league_ranked lr ON true
    WHERE lr.xpts_teams >= 4 AND lr.xpos IS NOT NULL
  ),
  -- Multi-competition schedule congestion (+/- 10 days around kickoff)
  team_sides AS (
    SELECT 'home'::text AS side, home_team_id AS team_id, kickoff_at, match_id FROM fixture
    UNION ALL
    SELECT 'away'::text AS side, away_team_id AS team_id, kickoff_at, match_id FROM fixture
  ),
  congestion_before AS (
    SELECT DISTINCT ON (ts.side)
      ts.side,
      'before'::text AS relation,
      round(extract(epoch FROM (ts.kickoff_at - coalesce(m2.kickoff_at, (m2.match_date + time '12:00') AT TIME ZONE 'UTC'))) / 86400.0)::integer AS days_offset,
      co.name AS competition_name,
      opp.name AS opponent_name,
      CASE WHEN m2.home_team_id = ts.team_id THEN 'home' ELSE 'away' END AS venue,
      coalesce(m2.kickoff_at, (m2.match_date + time '12:00') AT TIME ZONE 'UTC') AS kickoff_at
    FROM team_sides ts
    JOIN core.matches m2
      ON (m2.home_team_id = ts.team_id OR m2.away_team_id = ts.team_id)
     AND m2.id <> ts.match_id
     AND m2.status = 'finished'
     AND coalesce(m2.kickoff_at, (m2.match_date + time '12:00') AT TIME ZONE 'UTC') < ts.kickoff_at
     AND coalesce(m2.kickoff_at, (m2.match_date + time '12:00') AT TIME ZONE 'UTC') >= ts.kickoff_at - interval '10 days'
    JOIN core.competition_seasons cs ON cs.id = m2.competition_season_id
    JOIN core.competitions co ON co.id = cs.competition_id
    JOIN core.teams opp ON opp.id = CASE WHEN m2.home_team_id = ts.team_id THEN m2.away_team_id ELSE m2.home_team_id END
    ORDER BY ts.side, coalesce(m2.kickoff_at, (m2.match_date + time '12:00') AT TIME ZONE 'UTC') DESC
  ),
  congestion_after AS (
    SELECT DISTINCT ON (ts.side)
      ts.side,
      'after'::text AS relation,
      round(extract(epoch FROM (coalesce(m2.kickoff_at, (m2.match_date + time '12:00') AT TIME ZONE 'UTC') - ts.kickoff_at)) / 86400.0)::integer AS days_offset,
      co.name AS competition_name,
      opp.name AS opponent_name,
      CASE WHEN m2.home_team_id = ts.team_id THEN 'home' ELSE 'away' END AS venue,
      coalesce(m2.kickoff_at, (m2.match_date + time '12:00') AT TIME ZONE 'UTC') AS kickoff_at
    FROM team_sides ts
    JOIN core.matches m2
      ON (m2.home_team_id = ts.team_id OR m2.away_team_id = ts.team_id)
     AND m2.id <> ts.match_id
     AND m2.status IN ('not_started', 'in_play')
     AND coalesce(m2.kickoff_at, (m2.match_date + time '12:00') AT TIME ZONE 'UTC') > ts.kickoff_at
     AND coalesce(m2.kickoff_at, (m2.match_date + time '12:00') AT TIME ZONE 'UTC') <= ts.kickoff_at + interval '10 days'
    JOIN core.competition_seasons cs ON cs.id = m2.competition_season_id
    JOIN core.competitions co ON co.id = cs.competition_id
    JOIN core.teams opp ON opp.id = CASE WHEN m2.home_team_id = ts.team_id THEN m2.away_team_id ELSE m2.home_team_id END
    ORDER BY ts.side, coalesce(m2.kickoff_at, (m2.match_date + time '12:00') AT TIME ZONE 'UTC') ASC
  ),
  congestion_all AS (
    SELECT * FROM congestion_before
    UNION ALL
    SELECT * FROM congestion_after
  ),
  -- Attacking zones: pre-aggregated agg.team_attacking_zones with bounded single-edition fallback
  att_pre AS (
    SELECT
      CASE WHEN z.team_id = f.home_team_id THEN 'home' ELSE 'away' END AS side,
      z.team_id,
      z.matches,
      z.left_actions,
      z.centre_actions,
      z.right_actions,
      z.total_actions,
      z.source
    FROM fixture f
    JOIN agg.team_attacking_zones z
      ON z.competition_season_id = f.competition_season_id
     AND z.team_id IN (f.home_team_id, f.away_team_id)
  ),
  att_missing_teams AS MATERIALIZED (
    SELECT ts.side, ts.team_id, f.season_id, f.competition_season_id
    FROM team_sides ts
    CROSS JOIN fixture f
    WHERE NOT EXISTS (SELECT 1 FROM att_pre ap WHERE ap.team_id = ts.team_id)
  ),
  att_fb_matches AS MATERIALIZED (
    SELECT mt.side, mt.team_id, m.id AS match_id, m.season_id
    FROM att_missing_teams mt
    JOIN core.matches m
      ON m.season_id = mt.season_id
     AND m.competition_season_id = mt.competition_season_id
     AND m.status = 'finished'
     AND (m.home_team_id = mt.team_id OR m.away_team_id = mt.team_id)
  ),
  att_fb_hm AS MATERIALIZED (
    SELECT
      fm.side, fm.team_id, fm.match_id,
      coalesce(sum(CASE WHEN (u.i - 1) / 16 >= 8 AND (u.i - 1) % 16 >= 11 THEN u.v::double precision
                        WHEN (u.i - 1) / 16 >= 8 AND (u.i - 1) % 16 = 10 THEN u.v::double precision / 3.0 ELSE 0 END), 0) AS left_a,
      coalesce(sum(CASE WHEN (u.i - 1) / 16 BETWEEN 4 AND 7 AND (u.i - 1) % 16 >= 11 THEN u.v::double precision
                        WHEN (u.i - 1) / 16 BETWEEN 4 AND 7 AND (u.i - 1) % 16 = 10 THEN u.v::double precision / 3.0 ELSE 0 END), 0) AS centre_a,
      coalesce(sum(CASE WHEN (u.i - 1) / 16 <= 3 AND (u.i - 1) % 16 >= 11 THEN u.v::double precision
                        WHEN (u.i - 1) / 16 <= 3 AND (u.i - 1) % 16 = 10 THEN u.v::double precision / 3.0 ELSE 0 END), 0) AS right_a
    FROM att_fb_matches fm
    JOIN core.team_heatmaps h
      ON h.season_id = fm.season_id AND h.match_id = fm.match_id AND h.team_id = fm.team_id AND h.actions > 0 AND h.cells IS NOT NULL
    CROSS JOIN LATERAL unnest(h.cells) WITH ORDINALITY u(v, i)
    GROUP BY fm.side, fm.team_id, fm.match_id
  ),
  att_fb_act AS (
    SELECT
      fm.side, fm.team_id, fm.match_id,
      count(*) FILTER (WHERE a.y >= 200.0 / 3.0)::double precision AS left_a,
      count(*) FILTER (WHERE a.y >= 100.0 / 3.0 AND a.y < 200.0 / 3.0)::double precision AS centre_a,
      count(*) FILTER (WHERE a.y < 100.0 / 3.0)::double precision AS right_a
    FROM att_fb_matches fm
    JOIN core.match_actions a
      ON a.season_id = fm.season_id AND a.match_id = fm.match_id AND a.team_id = fm.team_id
     AND a.x >= 200.0 / 3.0 AND a.y IS NOT NULL
     AND (a.type_code IS NULL OR a.type_code NOT IN (17, 43))
    WHERE NOT EXISTS (SELECT 1 FROM att_fb_hm hm WHERE hm.match_id = fm.match_id AND hm.team_id = fm.team_id)
    GROUP BY fm.side, fm.team_id, fm.match_id
  ),
  att_fb_combined AS (
    SELECT side, team_id, match_id, left_a, centre_a, right_a, 'heatmaps'::text AS src FROM att_fb_hm
    UNION ALL
    SELECT side, team_id, match_id, left_a, centre_a, right_a, 'actions'::text AS src FROM att_fb_act
  ),
  att_fb AS (
    SELECT
      side, team_id,
      count(DISTINCT match_id)::integer AS matches,
      sum(left_a) AS left_actions,
      sum(centre_a) AS centre_actions,
      sum(right_a) AS right_actions,
      sum(left_a + centre_a + right_a) AS total_actions,
      CASE WHEN count(DISTINCT src) > 1 THEN 'mixed' ELSE min(src) END AS source
    FROM att_fb_combined
    GROUP BY side, team_id
    HAVING sum(left_a + centre_a + right_a) > 0
  ),
  att_final AS (
    SELECT * FROM att_pre
    UNION ALL
    SELECT * FROM att_fb
  ),
  -- Defensive concessions by opposing tactical slot (9 slots): pre-aggregated with bounded fallback
  def_pre AS (
    SELECT
      CASE WHEN d.team_id = f.home_team_id THEN 'home' ELSE 'away' END AS side,
      d.team_id, d.slot, d.matches, d.goals, d.assists, d.gi, d.xg, d.xa, d.xg_matches, d.xt, d.xt_matches
    FROM fixture f
    JOIN agg.team_conceded_by_position d
      ON d.competition_season_id = f.competition_season_id
     AND d.team_id IN (f.home_team_id, f.away_team_id)
  ),
  def_missing_teams AS MATERIALIZED (
    SELECT ts.side, ts.team_id, f.season_id, f.competition_season_id
    FROM team_sides ts
    CROSS JOIN fixture f
    WHERE NOT EXISTS (SELECT 1 FROM def_pre dp WHERE dp.team_id = ts.team_id)
  ),
  def_fb_matches AS MATERIALIZED (
    SELECT
      mt.side, mt.team_id, m.id AS match_id, m.season_id, m.source::text AS match_source,
      CASE WHEN m.home_team_id = mt.team_id THEN m.away_team_id ELSE m.home_team_id END AS opp_team_id
    FROM def_missing_teams mt
    JOIN core.matches m
      ON m.season_id = mt.season_id
     AND m.competition_season_id = mt.competition_season_id
     AND m.status = 'finished'
     AND (m.home_team_id = mt.team_id OR m.away_team_id = mt.team_id)
  ),
  def_fb_opp_top AS MATERIALIZED (
    SELECT fm.match_id, fm.opp_team_id, max(lp.position_id)::smallint AS top_pos
    FROM def_fb_matches fm
    JOIN core.lineup_players lp
      ON lp.season_id = fm.season_id AND lp.match_id = fm.match_id AND lp.team_id = fm.opp_team_id AND lp.position_id > 11
    GROUP BY fm.match_id, fm.opp_team_id
  ),
  def_fb_players AS MATERIALIZED (
    SELECT
      fm.side, fm.team_id, fm.match_id,
      core.tactical_slot(
        coalesce(
          CASE WHEN fm.match_source = 'opta' THEN core.opta_position_id(od.position, od.position_side, od.sub_position, l.formation) END,
          nullif(lp.position_id, 0::smallint),
          nullif(ps.position_id, 0::smallint)
        ),
        l.formation,
        ot.top_pos
      ) AS slot,
      coalesce(ps.goals, 0)::integer AS goals,
      coalesce(ps.assists, 0)::integer AS assists,
      (ps.xg IS NOT NULL) AS has_xg,
      coalesce(ps.xg, 0)::double precision AS xg,
      coalesce(ps.xa, 0)::double precision AS xa,
      (pa.xt_total IS NOT NULL) AS has_xt,
      pa.xt_total::double precision AS xt_total
    FROM def_fb_matches fm
    JOIN core.player_match_stats ps
      ON ps.season_id = fm.season_id AND ps.match_id = fm.match_id AND ps.team_id = fm.opp_team_id AND ps.minutes_played > 0
    LEFT JOIN core.lineups l
      ON l.season_id = fm.season_id AND l.match_id = fm.match_id AND l.team_id = fm.opp_team_id
    LEFT JOIN core.lineup_players lp
      ON lp.season_id = fm.season_id AND lp.match_id = fm.match_id AND lp.player_id = ps.player_id
    LEFT JOIN core.opta_lineup_details od
      ON od.season_id = fm.season_id AND od.match_id = fm.match_id AND od.player_id = ps.player_id
    LEFT JOIN def_fb_opp_top ot
      ON ot.match_id = fm.match_id AND ot.opp_team_id = fm.opp_team_id
    LEFT JOIN core.player_match_advanced pa
      ON pa.season_id = fm.season_id AND pa.match_id = fm.match_id AND pa.player_id = ps.player_id
  ),
  -- Count ONLY matches where opposing players decoded to usable tactical slots (never fabricate 0.00 locks on uncovered games)
  def_fb_team_counts AS MATERIALIZED (
    SELECT
      p.side, p.team_id,
      count(DISTINCT p.match_id)::integer AS matches,
      count(DISTINCT p.match_id) FILTER (WHERE p.has_xg)::integer AS xg_matches,
      count(DISTINCT p.match_id) FILTER (WHERE p.has_xt)::integer AS xt_matches
    FROM def_fb_players p
    WHERE p.slot IS NOT NULL
    GROUP BY p.side, p.team_id
  ),
  def_fb AS (
    SELECT
      tc.side, tc.team_id, s.slot,
      tc.matches,
      coalesce(sum(p.goals), 0)::integer AS goals,
      coalesce(sum(p.assists), 0)::integer AS assists,
      coalesce(sum(p.goals + p.assists), 0)::integer AS gi,
      coalesce(sum(p.xg) FILTER (WHERE p.has_xg), 0)::double precision AS xg,
      coalesce(sum(p.xa) FILTER (WHERE p.has_xg), 0)::double precision AS xa,
      tc.xg_matches,
      CASE WHEN tc.xt_matches > 0 THEN coalesce(sum(p.xt_total) FILTER (WHERE p.has_xt), 0)::double precision END AS xt,
      tc.xt_matches
    FROM def_fb_team_counts tc
    CROSS JOIN (VALUES ('LW'), ('CF'), ('RW'), ('CAM'), ('CDM'), ('CM'), ('LB'), ('CB'), ('RB')) AS s(slot)
    LEFT JOIN def_fb_players p ON p.team_id = tc.team_id AND p.slot = s.slot
    WHERE tc.matches > 0
    GROUP BY tc.side, tc.team_id, s.slot, tc.matches, tc.xg_matches, tc.xt_matches
  ),
  def_final AS (
    SELECT * FROM def_pre
    UNION ALL
    SELECT * FROM def_fb
  ),
  -- League style percentiles + pre-aggregated advanced stats for ALL teams in the edition
  edition_cohort AS (
    SELECT c.id AS cohort_id, c.size AS cohort_size
    FROM fixture f
    JOIN agg.cohorts c ON c.key = 'team:' || f.season_id::text || ':cs:' || f.competition_season_id::text
  ),
  style_percentiles AS (
    SELECT
      tp.team_id,
      tp.metric_key,
      tp.value::double precision AS value,
      tp.percentile::integer AS percentile,
      tp.covered_matches::integer AS covered_matches
    FROM edition_cohort ec
    JOIN agg.team_percentiles tp ON tp.cohort_id = ec.cohort_id
    WHERE tp.metric_key IN (
      'ppda_approx', 'duels_pct', 'aerials_pct', 'field_tilt_pct', 'pass_accuracy_pct',
      'possession_pct', 'directness_pct', 'crosses_pm', 'def_actions_adj', 'fouls_pm',
      'yellow_pm', 'xg_per_shot', 'box_shots_pct', 'set_share_pct', 'xg_pm', 'xga_pm'
    )
  ),
  style_advanced AS (
    SELECT
      ts.team_id,
      ts.matches,
      CASE WHEN ts.for_adv_counterpress_regains_5s_n > 0 THEN ts.for_adv_counterpress_regains_5s_sum::double precision / ts.for_adv_counterpress_regains_5s_n END AS counterpress_5s,
      ts.for_adv_counterpress_regains_5s_n AS counterpress_n,
      CASE WHEN ts.for_adv_avg_defensive_action_x_w > 0 THEN ts.for_adv_avg_defensive_action_x_wsum::double precision / ts.for_adv_avg_defensive_action_x_w END AS def_line_x,
      ts.for_adv_avg_defensive_action_x_n AS def_line_n,
      CASE WHEN ts.for_adv_passes_per_sequence_n > 0 THEN ts.for_adv_passes_per_sequence_sum::double precision / ts.for_adv_passes_per_sequence_n END AS passes_per_seq,
      ts.for_adv_passes_per_sequence_n AS passes_per_seq_n,
      CASE WHEN ts.for_adv_direct_speed_n > 0 THEN ts.for_adv_direct_speed_sum::double precision / ts.for_adv_direct_speed_n END AS direct_speed,
      ts.for_adv_direct_speed_n AS direct_speed_n,
      CASE WHEN ts.for_adv_ppda_n > 0 THEN ts.for_adv_ppda_sum::double precision / ts.for_adv_ppda_n END AS adv_ppda,
      ts.for_adv_ppda_n AS adv_ppda_n
    FROM fixture f
    JOIN agg.team_season_stats ts ON ts.competition_season_id = f.competition_season_id AND ts.season_id = f.season_id
  ),
  -- Edition finished matches for vs-similar-sides aggregation
  edition_matches AS (
    SELECT
      m.home_team_id,
      m.away_team_id,
      m.home_score,
      m.away_score,
      m.home_score_ht,
      m.away_score_ht,
      sh.xg::double precision AS home_xg,
      sa.xg::double precision AS away_xg
    FROM fixture f
    JOIN core.matches m
      ON m.season_id = f.season_id
     AND m.competition_season_id = f.competition_season_id
     AND m.status = 'finished'
     AND m.home_score IS NOT NULL
     AND m.away_score IS NOT NULL
    LEFT JOIN core.team_match_stats sh
      ON sh.season_id = m.season_id AND sh.match_id = m.id AND sh.team_id = m.home_team_id AND sh.period = 'all'
    LEFT JOIN core.team_match_stats sa
      ON sa.season_id = m.season_id AND sa.match_id = m.id AND sa.team_id = m.away_team_id AND sa.period = 'all'
    WHERE f.comp_kind = 'league'
  ),
  -- Probable lineup shares + recent 5-match starts + season xG/xA rates for key players
  probable_rows AS (
    SELECT
      p.team_id,
      CASE WHEN p.team_id = f.home_team_id THEN 'home' ELSE 'away' END AS side,
      p.player_id,
      api.public_id('player', p.player_id) AS player_public_id,
      p.role,
      p.share::double precision AS share,
      p.position_id,
      CASE WHEN p.replaces_player_id IS NOT NULL THEN api.public_id('player', p.replaces_player_id) END AS replaces_id
    FROM fixture f
    JOIN agg.match_probable_lineup_players p ON p.match_id = f.match_id
  ),
  recent_team_matches AS MATERIALIZED (
    SELECT side, team_id, match_id, season_id
    FROM (
      SELECT
        ts.side, ts.team_id, m.id AS match_id, m.season_id,
        row_number() OVER (
          PARTITION BY ts.team_id
          ORDER BY coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') DESC, m.id DESC
        ) AS rn
      FROM team_sides ts
      JOIN fixture f ON true
      JOIN core.matches m
        ON m.season_id = f.season_id
       AND m.status = 'finished'
       AND (m.home_team_id = ts.team_id OR m.away_team_id = ts.team_id)
       AND coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') < f.kickoff_at
    ) ranked
    WHERE rn <= 5
  ),
  recent_starts AS (
    SELECT
      rm.team_id,
      lp.player_id,
      count(*) FILTER (WHERE lp.is_starter IS TRUE)::integer AS recent_starts,
      (SELECT count(*)::integer FROM recent_team_matches r2 WHERE r2.team_id = rm.team_id) AS recent_matches
    FROM recent_team_matches rm
    JOIN core.lineup_players lp
      ON lp.season_id = rm.season_id AND lp.match_id = rm.match_id AND lp.team_id = rm.team_id
    GROUP BY rm.team_id, lp.player_id
  ),
  squad_candidates AS MATERIALIZED (
    SELECT
      pss.player_id,
      pss.team_id,
      CASE WHEN pss.team_id = f.home_team_id THEN 'home' ELSE 'away' END AS side,
      pss.appearances,
      pss.starts,
      pss.minutes,
      pss.goals_sum,
      pss.assists_sum,
      pss.xg_sum::double precision AS xg_sum,
      pss.xg_min,
      pss.xa_sum::double precision AS xa_sum,
      pss.xa_min
    FROM fixture f
    JOIN agg.player_season_stats pss
      ON pss.competition_season_id = f.competition_season_id
     AND pss.season_id = f.season_id
     AND pss.team_id IN (f.home_team_id, f.away_team_id)
     AND pss.minutes > 0
  ),
  squad_team_matches AS (
    SELECT
      CASE WHEN ts.team_id = f.home_team_id THEN 'home' ELSE 'away' END AS side,
      ts.team_id,
      ts.matches AS team_matches
    FROM fixture f
    JOIN agg.team_season_stats ts
      ON ts.competition_season_id = f.competition_season_id
     AND ts.season_id = f.season_id
     AND ts.team_id IN (f.home_team_id, f.away_team_id)
  ),
  -- Detect players who left a non-national club mid-season (mirrors probable.py:811-835, 1007-1013):
  -- either they appeared later for another non-national club, or the club's current Transfermarkt
  -- squad snapshot (read on/after their last appearance for the club) no longer lists them.
  -- Gated on ct.is_national IS NOT TRUE so international fixtures never mark club players as departed.
  player_latest_club AS (
    SELECT
      sc.player_id,
      sc.team_id,
      (
        SELECT lp.team_id
        FROM core.lineup_players lp
        JOIN core.matches m ON m.id = lp.match_id AND m.season_id = lp.season_id
        JOIN core.teams t ON t.id = lp.team_id AND t.is_national IS NOT TRUE
        CROSS JOIN fixture f
        WHERE lp.player_id = sc.player_id
          AND lp.season_id = f.season_id
          AND coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') < f.kickoff_at
        ORDER BY coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') DESC, m.id DESC
        LIMIT 1
      ) AS latest_club_id,
      (
        SELECT max(m.match_date)
        FROM core.lineup_players lp
        JOIN core.matches m ON m.id = lp.match_id AND m.season_id = lp.season_id
        CROSS JOIN fixture f
        WHERE lp.player_id = sc.player_id
          AND lp.team_id = sc.team_id
          AND lp.season_id = f.season_id
          AND coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') < f.kickoff_at
      ) AS last_club_day
    FROM squad_candidates sc
    JOIN core.teams ct ON ct.id = sc.team_id AND ct.is_national IS NOT TRUE
  ),
  tm_club_squads AS MATERIALIZED (
    SELECT i.entity_id AS team_id, q.player_key, q.read_on
    FROM team_sides ts
    JOIN core.teams ct ON ct.id = ts.team_id AND ct.is_national IS NOT TRUE
    JOIN core.provider_ids i
      ON i.entity_type = 'team' AND i.provider = 'transfermarkt' AND i.is_current AND i.entity_id = ts.team_id
    JOIN LATERAL (
      SELECT max(s.season_year) AS year
      FROM core.provider_squads s
      WHERE s.provider = 'transfermarkt' AND s.club_key = i.provider_key AND s.absent_since IS NULL
    ) last_yr ON last_yr.year IS NOT NULL
    JOIN core.provider_squads q
      ON q.provider = 'transfermarkt' AND q.club_key = i.provider_key
     AND q.season_year = last_yr.year AND q.absent_since IS NULL
    WHERE NOT EXISTS (
      SELECT 1 FROM ops.provider_links k
      WHERE k.entity_type = 'team' AND k.provider = 'transfermarkt'
        AND k.provider_key = i.provider_key AND k.quarantined_at IS NOT NULL
    )
  ),
  tm_club_read AS (
    SELECT team_id, max(read_on) AS read_on
    FROM tm_club_squads
    GROUP BY team_id
  ),
  player_departed AS (
    SELECT
      lc.player_id,
      lc.team_id,
      (
        (lc.latest_club_id IS NOT NULL AND lc.latest_club_id <> lc.team_id)
        OR (
          tcr.read_on IS NOT NULL
          AND (lc.last_club_day IS NULL OR tcr.read_on >= lc.last_club_day)
          AND EXISTS (
            SELECT 1 FROM core.provider_ids pi
            WHERE pi.entity_type = 'player' AND pi.provider = 'transfermarkt'
              AND pi.is_current AND pi.entity_id = lc.player_id
              AND NOT EXISTS (
                SELECT 1 FROM ops.provider_links k
                WHERE k.entity_type = 'player' AND k.provider = 'transfermarkt'
                  AND k.provider_key = pi.provider_key AND k.quarantined_at IS NOT NULL
              )
          )
          AND NOT EXISTS (
            SELECT 1 FROM core.provider_ids pi
            JOIN tm_club_squads tcs ON tcs.team_id = lc.team_id AND tcs.player_key = pi.provider_key
            WHERE pi.entity_type = 'player' AND pi.provider = 'transfermarkt'
              AND pi.is_current AND pi.entity_id = lc.player_id
              AND NOT EXISTS (
                SELECT 1 FROM ops.provider_links k
                WHERE k.entity_type = 'player' AND k.provider = 'transfermarkt'
                  AND k.provider_key = pi.provider_key AND k.quarantined_at IS NOT NULL
              )
          )
        )
      ) AS departed
    FROM player_latest_club lc
    LEFT JOIN tm_club_read tcr ON tcr.team_id = lc.team_id
  ),
  -- Historical player performance vs the opposing club (last 5 seasons, finished matches only)
  vs_opp AS (
    SELECT
      sc.player_id,
      sc.side,
      count(DISTINCT s.match_id)::integer AS matches,
      sum(s.minutes_played)::integer AS minutes,
      coalesce(sum(s.goals), 0)::integer AS goals,
      coalesce(sum(s.assists), 0)::integer AS assists,
      sum(s.xg) FILTER (WHERE s.xg IS NOT NULL AND s.xa IS NOT NULL)::double precision AS xg,
      sum(s.xa) FILTER (WHERE s.xg IS NOT NULL AND s.xa IS NOT NULL)::double precision AS xa,
      sum(s.minutes_played) FILTER (WHERE s.xg IS NOT NULL AND s.xa IS NOT NULL)::integer AS xgi_minutes
    FROM squad_candidates sc
    CROSS JOIN fixture f
    JOIN core.player_match_stats s
      ON s.player_id = sc.player_id
     AND s.season_id BETWEEN (f.season_id - 4)::smallint AND f.season_id
     AND s.minutes_played > 0
    JOIN core.matches m
      ON m.season_id = s.season_id
     AND m.id = s.match_id
     AND m.status = 'finished'
     AND (
       (sc.side = 'home' AND (m.home_team_id = f.away_team_id OR m.away_team_id = f.away_team_id) AND s.team_id <> f.away_team_id)
       OR
       (sc.side = 'away' AND (m.home_team_id = f.home_team_id OR m.away_team_id = f.home_team_id) AND s.team_id <> f.home_team_id)
     )
    GROUP BY sc.player_id, sc.side
  ),
  player_bundle AS (
    SELECT
      api.public_id('player', sc.player_id) AS player_id,
      sc.side,
      sc.appearances,
      sc.starts,
      sc.minutes,
      coalesce(stm.team_matches, 0) AS team_matches,
      sc.goals_sum AS goals,
      sc.assists_sum AS assists,
      sc.xg_sum AS xg,
      sc.xg_min,
      sc.xa_sum AS xa,
      sc.xa_min,
      pr.role AS probable_role,
      pr.share AS probable_share,
      pr.replaces_id,
      coalesce(pd.departed, false) AS departed,
      coalesce(rs.recent_starts, 0) AS recent_starts,
      coalesce(rs.recent_matches, 0) AS recent_matches,
      vo.matches AS vs_matches,
      vo.minutes AS vs_minutes,
      vo.goals AS vs_goals,
      vo.assists AS vs_assists,
      vo.xg AS vs_xg,
      vo.xa AS vs_xa,
      vo.xgi_minutes AS vs_xgi_minutes
    FROM squad_candidates sc
    LEFT JOIN squad_team_matches stm ON stm.team_id = sc.team_id
    LEFT JOIN probable_rows pr ON pr.team_id = sc.team_id AND pr.player_id = sc.player_id
    LEFT JOIN player_departed pd ON pd.team_id = sc.team_id AND pd.player_id = sc.player_id
    LEFT JOIN recent_starts rs ON rs.team_id = sc.team_id AND rs.player_id = sc.player_id
    LEFT JOIN vs_opp vo ON vo.player_id = sc.player_id AND vo.side = sc.side
  )
  SELECT jsonb_build_object(
    'match', (
      SELECT jsonb_build_object(
        'match_id', f.match_public_id,
        'match_key', f.match_id,
        'season_id', f.season_id,
        'competition_season_id', f.competition_season_id,
        'comp_kind', f.comp_kind,
        'comp_name', f.comp_name,
        'home_team_id', f.home_team_public_id,
        'away_team_id', f.away_team_public_id,
        'home_team_key', f.home_team_id,
        'away_team_key', f.away_team_id,
        'home_name', f.home_name,
        'away_name', f.away_name,
        'kickoff_at', f.kickoff_at,
        'status', f.status,
        'revision', f.revision
      )
      FROM fixture f
    ),
    'forecast', (
      SELECT to_jsonb(fc) FROM forecast fc
    ),
    'xpos', jsonb_build_object(
      'sides', coalesce((
        SELECT jsonb_object_agg(x.side, jsonb_build_object(
          'table_pos', x.table_pos,
          'xpos', x.xpos,
          'xpts', x.xpts,
          'xpts_matches', x.xpts_matches,
          'league_size', x.league_size
        ))
        FROM xpos_rows x WHERE x.side IS NOT NULL
      ), '{}'::jsonb),
      'by_team', coalesce((
        SELECT jsonb_object_agg(x.team_id, x.xpos)
        FROM xpos_rows x
      ), '{}'::jsonb)
    ),
    'congestion', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
        'side', c.side,
        'relation', c.relation,
        'days_offset', c.days_offset,
        'competition_name', c.competition_name,
        'opponent_name', c.opponent_name,
        'venue', c.venue,
        'kickoff_at', c.kickoff_at
      ) ORDER BY c.side, c.relation, c.days_offset)
      FROM congestion_all c
    ), '[]'::jsonb),
    'attacking_zones', coalesce((
      SELECT jsonb_object_agg(a.side, jsonb_build_object(
        'matches', a.matches,
        'left', a.left_actions,
        'centre', a.centre_actions,
        'right', a.right_actions,
        'total', a.total_actions,
        'source', a.source
      ))
      FROM att_final a
    ), '{}'::jsonb),
    'defensive_weak_spots', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
        'side', d.side,
        'slot', d.slot,
        'matches', d.matches,
        'goals', d.goals,
        'assists', d.assists,
        'gi', d.gi,
        'xg', d.xg,
        'xa', d.xa,
        'xg_matches', d.xg_matches,
        'xt', d.xt,
        'xt_matches', d.xt_matches
      ) ORDER BY d.side, d.slot)
      FROM def_final d
    ), '[]'::jsonb),
    'style_percentiles', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
        'team_key', sp.team_id,
        'metric_key', sp.metric_key,
        'value', sp.value,
        'percentile', sp.percentile,
        'covered_matches', sp.covered_matches
      ))
      FROM style_percentiles sp
    ), '[]'::jsonb),
    'style_advanced', coalesce((
      SELECT jsonb_agg(to_jsonb(sa))
      FROM style_advanced sa
    ), '[]'::jsonb),
    'edition_matches', coalesce((
      SELECT jsonb_agg(to_jsonb(em))
      FROM edition_matches em
    ), '[]'::jsonb),
    'players', coalesce((
      SELECT jsonb_agg(to_jsonb(pb))
      FROM player_bundle pb
    ), '[]'::jsonb)
  )
  FROM fixture f
$$;

REVOKE ALL ON FUNCTION api.match_preview_bundle(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.match_preview_bundle(integer) TO vega_read;
