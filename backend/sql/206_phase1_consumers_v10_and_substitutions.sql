-- Phase 1.2 (GH #410 / VI-214): Consumer unification onto Score Vega v10 + RDS & substitutions penalty exclusion.
-- All schema changes are additive; existing view column order and types are preserved.
SET LOCAL lock_timeout = '3s';

-- 1. Breakouts v3: universe separation (men/women) and posterior exceedance probability
ALTER TABLE agg.player_breakouts
  ADD COLUMN IF NOT EXISTS universe text NOT NULL DEFAULT 'men' CHECK (universe IN ('men', 'women')),
  ADD COLUMN IF NOT EXISTS exceedance_prob real CHECK (exceedance_prob IS NULL OR (exceedance_prob >= 0 AND exceedance_prob <= 1));

CREATE OR REPLACE VIEW api.player_breakouts AS
SELECT b.season_id, b.player_id AS player_key, api.public_id('player', b.player_id) AS player_id, p.name, ph.source_url AS image_url,
  b.role, api.public_id('team', b.team_id) AS team_id, t.name AS team, cr.source_url AS team_image_url,
  b.minutes, b.rate::numeric::float8 AS rate, b.percentile::numeric::float8 AS percentile, b.regulars, b.rank,
  b.universe, b.exceedance_prob::numeric::float8 AS exceedance_prob
FROM agg.player_breakouts b
JOIN core.players p ON p.id = b.player_id
LEFT JOIN core.assets ph ON ph.id = p.photo_asset_id
LEFT JOIN core.teams t ON t.id = b.team_id
LEFT JOIN core.assets cr ON cr.id = t.crest_asset_id;

-- 2. Returns v3: GK vs outfield curves + verified Transfermarkt absence source
ALTER TABLE agg.return_curves
  ADD COLUMN IF NOT EXISTS role_group text NOT NULL DEFAULT 'outfield' CHECK (role_group IN ('outfield', 'goalkeeper'));

ALTER TABLE agg.return_curves DROP CONSTRAINT IF EXISTS return_curves_pkey;
ALTER TABLE agg.return_curves ADD PRIMARY KEY (bucket, match_no, role_group);

ALTER TABLE agg.player_returns
  ADD COLUMN IF NOT EXISTS absence_source text NOT NULL DEFAULT 'lineup_gap' CHECK (absence_source IN ('injury', 'suspension', 'lineup_gap')),
  ADD COLUMN IF NOT EXISTS role_group text NOT NULL DEFAULT 'outfield' CHECK (role_group IN ('outfield', 'goalkeeper'));

CREATE OR REPLACE VIEW api.return_curves AS
SELECT c.bucket, c.match_no, c.returns, c.minutes::numeric::float8 AS minutes, c.usual_minutes::numeric::float8 AS usual_minutes,
  c.version, c.computed_at, c.role_group
FROM agg.return_curves c;

CREATE OR REPLACE VIEW api.player_returns AS
SELECT r.player_id AS player_key, api.public_id('team', r.team_id) AS team_id, t.name AS team, r.absent_from::text AS absent_from,
  r.returned_on::text AS returned_on, r.days, r.matches_missed, r.matches_back, r.bucket,
  r.usual_minutes::numeric::float8 AS usual_minutes, r.minutes_back::numeric::float8 AS minutes_back,
  r.absence_source, r.role_group
FROM agg.player_returns r
JOIN core.teams t ON t.id = r.team_id;

-- 3. Team fit v2: men/women universe column
ALTER TABLE agg.player_team_fit
  ADD COLUMN IF NOT EXISTS universe text NOT NULL DEFAULT 'men' CHECK (universe IN ('men', 'women'));

CREATE OR REPLACE VIEW api.player_team_fit AS
SELECT f.season_id, f.player_id AS player_key, f.team_id AS team_key, f.role, f.minutes,
  f.share_touches::float8 AS share_touches, f.share_passes::float8 AS share_passes, f.share_final_third::float8 AS share_final_third,
  f.share_chances::float8 AS share_chances, f.share_shots::float8 AS share_shots, f.share_defensive::float8 AS share_defensive,
  f.role_touches, f.role_passes, f.role_final_third, f.role_chances, f.role_shots, f.role_defensive,
  f.defensive_p90::float8 AS defensive_p90, f.defensive,
  f.distance_p90::float8 AS distance_p90, f.running_p90::float8 AS running_p90, f.sprints_p90::float8 AS sprints_p90, f.effort,
  f.fouls_p90::float8 AS fouls_p90, f.card_points_p90::float8 AS card_points_p90, f.discipline,
  f.universe
FROM agg.player_team_fit f;

-- 4. Lineup & swap: expose Score Vega v10 own & measured flag beside v8 own_total
CREATE OR REPLACE VIEW api.player_own_totals AS
SELECT p.season_id, p.player_id AS player_key, api.public_id('player', p.player_id) AS player_id, pl.name, p.role,
  p.team_id AS team_key, api.public_id('team', p.team_id) AS team_id, t.name AS team,
  p.minutes, p.own_total::numeric::float8 AS own_total,
  plv.own::numeric::float8 AS v10_own, plv.measured AS v10_measured, plv.position AS v10_position
FROM agg.player_power p
JOIN core.players pl ON pl.id = p.player_id
LEFT JOIN core.teams t ON t.id = p.team_id
LEFT JOIN agg.player_level plv ON plv.season_id = p.season_id AND plv.player_id = p.player_id;

-- 5. Player form: expose team_is_national so national-team matches can be excluded from club form windows
CREATE OR REPLACE VIEW api.player_form_grades AS
SELECT g.season_id, m.competition_season_id, g.match_id AS match_key, m.match_date, m.kickoff_at,
  g.player_id AS player_key, g.team_id AS team_key, g.minutes, g.z::float8 AS z,
  coalesce(t.is_national, false) AS team_is_national
FROM agg.player_match_grades g
JOIN core.matches m ON m.id = g.match_id AND m.season_id = g.season_id
LEFT JOIN core.teams t ON t.id = g.team_id
WHERE m.status = 'finished';

-- 6. Substitutions (strictly descriptive): exclude penalty shoot-out goals from pre-change and final goal counts
CREATE OR REPLACE VIEW api.team_change_matches AS
SELECT m.season_id, m.home_team_id AS team_key, m.id AS match_key, m.competition_season_id, f.minute AS change_minute,
  g.scored::smallint AS goals_for_then, g.conceded::smallint AS goals_against_then,
  m.home_score AS goals_for, m.away_score AS goals_against,
  z.scored = m.home_score AND z.conceded = m.away_score AS complete
FROM core.matches m
JOIN LATERAL (SELECT e.seq, e.minute FROM core.match_events e
              WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.team_id = m.home_team_id AND e.event_type = 'substitution'
              ORDER BY e.seq LIMIT 1) f ON true
CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE e.team_id = m.home_team_id) AS scored,
                      count(*) FILTER (WHERE e.team_id = m.away_team_id) AS conceded
                    FROM core.match_events e
                    WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.event_type = 'goal'
                      AND e.period IS DISTINCT FROM 'penalties' AND e.seq < f.seq) g
CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE e.team_id = m.home_team_id) AS scored,
                      count(*) FILTER (WHERE e.team_id = m.away_team_id) AS conceded
                    FROM core.match_events e
                    WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.event_type = 'goal'
                      AND e.period IS DISTINCT FROM 'penalties') z
WHERE m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
UNION ALL
SELECT m.season_id, m.away_team_id AS team_key, m.id AS match_key, m.competition_season_id, f.minute AS change_minute,
  g.scored::smallint AS goals_for_then, g.conceded::smallint AS goals_against_then,
  m.away_score AS goals_for, m.home_score AS goals_against,
  z.scored = m.away_score AND z.conceded = m.home_score AS complete
FROM core.matches m
JOIN LATERAL (SELECT e.seq, e.minute FROM core.match_events e
              WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.team_id = m.away_team_id AND e.event_type = 'substitution'
              ORDER BY e.seq LIMIT 1) f ON true
CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE e.team_id = m.away_team_id) AS scored,
                      count(*) FILTER (WHERE e.team_id = m.home_team_id) AS conceded
                    FROM core.match_events e
                    WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.event_type = 'goal'
                      AND e.period IS DISTINCT FROM 'penalties' AND e.seq < f.seq) g
CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE e.team_id = m.away_team_id) AS scored,
                      count(*) FILTER (WHERE e.team_id = m.home_team_id) AS conceded
                    FROM core.match_events e
                    WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.event_type = 'goal'
                      AND e.period IS DISTINCT FROM 'penalties') z
WHERE m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL;

GRANT SELECT ON api.player_breakouts, api.return_curves, api.player_returns, api.player_team_fit,
  api.player_own_totals, api.player_form_grades, api.team_change_matches TO vega_read;
