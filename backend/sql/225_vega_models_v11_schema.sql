-- Lot 0: Additive schema prerequisites for the 6 unified Vega scoring & Elo models
-- (Score Vega v11, Ballon d'Or v3, Joueur de la saison, Note du match v2, Elo v2, League Levels v4.1/v5).
-- Deliberately offline migration (ALTER TABLE targets pre-existing tables, per guardrail M2).
SET LOCAL lock_timeout = '3s';

-- 1. Competition & team metadata: explicit international flag and typed gender/women universe (01 §2.D, 02 §2.B, 06 §4.A).
ALTER TABLE core.competitions
  ADD COLUMN IF NOT EXISTS is_international boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS is_women boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS gender text NOT NULL DEFAULT 'men' CHECK (gender IN ('men', 'women'));

UPDATE core.competitions c
SET is_international = true
WHERE NOT c.is_international
  AND (
    c.kind = 'international'
    OR left(coalesce(c.country_code, ''), 3) = 'INT'
    OR EXISTS (
      SELECT 1
      FROM core.provider_ids pi
      WHERE pi.entity_type = 'competition'
        AND pi.entity_id = c.id
        AND (
          (pi.provider::text = 'pitchapi' AND pi.provider_key IN ('l_1XLtP0', 'l_0bfbkO', 'l_38d9HA', 'l_2WZ2tt'))
          OR (pi.provider::text = 'opta' AND pi.provider_key IN (
            'UCL', 'UEFA_Champions_League', 'UEL', 'UEFA_Europa_League', 'Conference_League', 'UEFA_Conference_League',
            'UEFA_Super_Cup', 'Club_World_Cup', 'Intercontinental_Cup', 'CONMEBOL_Libertadores', 'Copa_Libertadores',
            'CONMEBOL_Sudamericana', 'Concacaf_Champions_Cup', 'CONCACAF_Champions_Cup', 'CAF_CL', 'CAF_Champions_League',
            'AFC_Champions_League_Elite', 'World_Cup', 'FIFA_World_Cup', 'UEFA_Euros', 'Copa_America', 'AFCON',
            'AFC_Asian_Cup', 'CONCACAF_Gold_Cup', 'UEFA_Nations_League', 'Finalissima', 'Intl_Friendlies',
            'UEFA_WC_Qualifiers', 'UEFA_Euro_Qualifiers', 'CONMEBOL_WC_Qualifiers', 'CAF_WC_Qualifiers',
            'AFC_WC_Qualifiers', 'Concacaf_WC_Qualifiers', 'AFCON_Qualifiers', 'Asian_Cup_Qualifiers'
          ))
        )
    )
    OR EXISTS (
      SELECT 1
      FROM core.competition_prestige cp
      WHERE cp.competition_id = c.id
        AND cp.family IN (
          'world_cup', 'euro', 'copa_america', 'afcon', 'asian_cup', 'gold_cup', 'nations_league',
          'champions_league', 'europa_league', 'club_world_cup', 'club_world_cup_legacy', 'copa_libertadores',
          'conference_league', 'caf_champions_league', 'afc_champions_league', 'copa_sudamericana',
          'concacaf_champions', 'uefa_super_cup', 'finalissima', 'qualifiers', 'friendlies'
        )
    )
  );

UPDATE core.competitions c
SET is_women = true,
    gender = 'women'
WHERE NOT c.is_women
  AND (
    EXISTS (
      SELECT 1
      FROM core.provider_ids pi
      WHERE pi.entity_type = 'competition'
        AND pi.entity_id = c.id
        AND (
          (pi.provider::text = 'pitchapi' AND pi.provider_key = 'l_1SGwQT')
          OR (pi.provider::text = 'opta' AND pi.provider_key = 'WSL')
        )
    )
    OR c.name ~* '(^|[^[:alnum:]])(women|womens|women''s|f[eé]minin[es]?|feminina|frauen|d1\s+arkema|arkema\s+premi[eè]re|uwcl|wsl)($|[^[:alnum:]])'
  );

ALTER TABLE core.teams
  ADD COLUMN IF NOT EXISTS is_women boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS gender text NOT NULL DEFAULT 'men' CHECK (gender IN ('men', 'women'));

UPDATE core.teams t
SET is_women = true,
    gender = 'women'
WHERE NOT t.is_women
  AND EXISTS (
    SELECT 1
    FROM core.team_seasons ts
    JOIN core.competition_seasons cs ON cs.id = ts.competition_season_id
    JOIN core.competitions c ON c.id = cs.competition_id
    WHERE ts.team_id = t.id
      AND c.is_women
  );

-- 2. Two-legged knockout tie metadata in dedicated sidecar core.match_ties for Ballon d'Or v3 aggregate momentum (02 §2.C).
-- Keeps core.matches physical layout untouched (zero lock on hot table, preserves open_matchday_restore preimage parity).
CREATE TABLE IF NOT EXISTS core.match_ties (
  match_id integer PRIMARY KEY REFERENCES core.matches(id) ON DELETE CASCADE,
  tie_format text NOT NULL CHECK (tie_format IN ('single_leg', 'two_leg')),
  tie_leg smallint CHECK (tie_leg IN (1, 2)),
  tie_key text NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS match_ties_key_idx ON core.match_ties(tie_key);
GRANT SELECT, INSERT, UPDATE, DELETE ON core.match_ties TO vega_collect;
GRANT SELECT ON core.match_ties TO vega_calc;

-- 3. Match grade v2 frozen pre-match Elo inputs and engine/reference versioning (04 §3.D).
ALTER TABLE agg.player_match_grades
  ADD COLUMN IF NOT EXISTS elo_own_pre real,
  ADD COLUMN IF NOT EXISTS elo_opp_pre real,
  ADD COLUMN IF NOT EXISTS ref_version text,
  ADD COLUMN IF NOT EXISTS engine_version text;

-- 4. Player of the Season race v11 isolated-engine columns + backward-compatible API view (03 §3).
ALTER TABLE agg.round_season_race
  ADD COLUMN IF NOT EXISTS level real,
  ADD COLUMN IF NOT EXISTS score real,
  ADD COLUMN IF NOT EXISTS role text,
  ADD COLUMN IF NOT EXISTS engine_version text,
  ADD COLUMN IF NOT EXISTS ref_version text,
  ADD COLUMN IF NOT EXISTS cutoff_at timestamptz;

CREATE OR REPLACE VIEW api.round_season_race AS
SELECT s.competition_season_id, s.round_key, s.rank, api.public_id('player', s.player_id) AS player_id, p.name AS player_name,
  ph.source_url AS image_url, api.public_id('team', s.team_id) AS team_id, tm.name AS team, cr.source_url AS team_image_url,
  s.z::float8 AS z, (100 / (1 + power(10, -s.z / 4.0)))::float8 AS grade, s.matches, s.minutes,
  s.level::float8 AS level, s.score::float8 AS score, s.role, s.engine_version, s.ref_version, s.cutoff_at
FROM agg.round_season_race s
JOIN core.players p ON p.id = s.player_id
LEFT JOIN core.assets ph ON ph.id = p.photo_asset_id
LEFT JOIN core.teams tm ON tm.id = s.team_id
LEFT JOIN core.assets cr ON cr.id = tm.crest_asset_id;
GRANT SELECT ON api.round_season_race TO vega_read;

-- 5. Anti-leakage opening league level on agg.league_level_seasons (06 §1, §3.B).
ALTER TABLE agg.league_level_seasons
  ADD COLUMN IF NOT EXISTS opening_level real;

CREATE OR REPLACE VIEW api.league_level_seasons AS
SELECT s.competition_id AS competition_key, se.label AS season, s.season_id, s.level::numeric::float8 AS level, s.teams,
  s.opening_level::numeric::float8 AS opening_level
FROM agg.league_level_seasons s
JOIN core.seasons se ON se.id = s.season_id;
GRANT SELECT ON api.league_level_seasons TO vega_read;

-- 6. Expose run settings on api.award_race so the Read API reads calibrated (c_I, s_I) dynamically (02 §2.F, §5 #6).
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
  a.rank, a.reason, r.version, r.finished_at AS computed_at, r.reference_season,
  a.fair_play_covered,
  a.individual_score::numeric::float8 AS individual_score,
  a.collective_score::numeric::float8 AS collective_score,
  a.fair_play_score::numeric::float8 AS fair_play_score,
  r.settings AS run_settings
FROM agg.player_award a
JOIN core.seasons se ON se.id = a.season_id
JOIN core.players pl ON pl.id = a.player_id
LEFT JOIN core.provider_ids pk ON pk.entity_type = 'player' AND pk.provider = 'pitchapi' AND pk.entity_id = a.player_id AND pk.is_current
LEFT JOIN core.assets ph ON ph.id = pl.photo_asset_id
LEFT JOIN core.teams t ON t.id = a.team_id
LEFT JOIN core.provider_ids tk ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = a.team_id AND tk.is_current
LEFT JOIN core.assets cr ON cr.id = t.crest_asset_id
JOIN agg.award_runs r ON r.id = a.run_id;
GRANT SELECT ON api.award_race TO vega_read;
