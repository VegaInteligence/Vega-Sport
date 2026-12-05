-- GH #125 / VI-66: Score Vega v10 and Season Trophy / Award v2 additive schema.
-- Adds per-component sufficient-statistics jsonb on agg.player_level_cells, 2-index context
-- columns (league_level, dominance) on agg.player_level, bounded criterion scores and explicit
-- fair_play_covered missingness flag on agg.player_award, canonical provider-agnostic
-- core.competition_prestige table, and appends new columns to api.player_levels & api.award_race.
-- Strictly additive; no column of core.matches or agg.power_runs is modified.
SET LOCAL lock_timeout = '3s';

ALTER TABLE agg.player_level_cells
  ADD COLUMN IF NOT EXISTS components jsonb;

ALTER TABLE agg.player_level
  ADD COLUMN IF NOT EXISTS league_level real,
  ADD COLUMN IF NOT EXISTS dominance real;

ALTER TABLE agg.player_award
  ADD COLUMN IF NOT EXISTS fair_play_covered boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS individual_score real,
  ADD COLUMN IF NOT EXISTS collective_score real,
  ADD COLUMN IF NOT EXISTS fair_play_score real;

CREATE TABLE IF NOT EXISTS core.competition_prestige (
  competition_id integer PRIMARY KEY REFERENCES core.competitions ON DELETE CASCADE,
  prestige real NOT NULL CHECK (prestige >= 1.0),
  family text NOT NULL,
  source text NOT NULL DEFAULT 'canonical',
  updated_at timestamptz NOT NULL DEFAULT now()
);

GRANT SELECT ON core.competition_prestige TO vega_read, vega_calc;
GRANT INSERT, UPDATE, DELETE ON core.competition_prestige TO vega_calc;

-- Seed canonical prestige for known PitchAPI and Opta major international & continental competitions.
INSERT INTO core.competition_prestige (competition_id, prestige, family, source)
SELECT DISTINCT pi.entity_id, seed.prestige, seed.family, 'migration-205'
FROM core.provider_ids pi
JOIN (VALUES
  ('pitchapi', 'l_1XLtP0', 1.30::real, 'world_cup'),
  ('pitchapi', 'l_0bfbkO', 1.15::real, 'champions_league'),
  ('pitchapi', 'l_38d9HA', 1.08::real, 'europa_league'),
  ('pitchapi', 'l_2WZ2tt', 1.04::real, 'conference_league'),
  ('opta', 'World_Cup', 1.30::real, 'world_cup'),
  ('opta', 'UEFA_Euros', 1.20::real, 'euro'),
  ('opta', 'Copa_America', 1.20::real, 'copa_america'),
  ('opta', 'AFCON', 1.20::real, 'afcon'),
  ('opta', 'AFC_Asian_Cup', 1.20::real, 'asian_cup'),
  ('opta', 'CONCACAF_Gold_Cup', 1.20::real, 'gold_cup'),
  ('opta', 'UCL', 1.15::real, 'champions_league'),
  ('opta', 'Club_World_Cup', 1.15::real, 'club_world_cup'),
  ('opta', 'CONMEBOL_Libertadores', 1.15::real, 'copa_libertadores'),
  ('opta', 'AFC_Champions_League_Elite', 1.15::real, 'afc_champions_league'),
  ('opta', 'CAF_Champions_League', 1.15::real, 'caf_champions_league'),
  ('opta', 'Concacaf_Champions_Cup', 1.15::real, 'concacaf_champions'),
  ('opta', 'UEL', 1.08::real, 'europa_league'),
  ('opta', 'CONMEBOL_Sudamericana', 1.08::real, 'copa_sudamericana'),
  ('opta', 'UEFA_Nations_League', 1.05::real, 'nations_league'),
  ('opta', 'Conference_League', 1.04::real, 'conference_league')
) AS seed(provider, provider_key, prestige, family)
  ON pi.entity_type = 'competition'
 AND pi.provider::text = seed.provider
 AND pi.provider_key = seed.provider_key
 AND pi.is_current
ON CONFLICT (competition_id) DO NOTHING;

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
  r.version, r.finished_at AS computed_at, r.reference_season, p.measured,
  p.league_level::numeric::float8 AS league_level, p.dominance::numeric::float8 AS dominance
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
  a.rank, a.reason, r.version, r.finished_at AS computed_at, r.reference_season,
  a.fair_play_covered,
  a.individual_score::numeric::float8 AS individual_score,
  a.collective_score::numeric::float8 AS collective_score,
  a.fair_play_score::numeric::float8 AS fair_play_score
FROM agg.player_award a
JOIN core.seasons se ON se.id = a.season_id
JOIN core.players pl ON pl.id = a.player_id
LEFT JOIN core.provider_ids pk ON pk.entity_type = 'player' AND pk.provider = 'pitchapi' AND pk.entity_id = a.player_id AND pk.is_current
LEFT JOIN core.assets ph ON ph.id = pl.photo_asset_id
LEFT JOIN core.teams t ON t.id = a.team_id
LEFT JOIN core.provider_ids tk ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = a.team_id AND tk.is_current
LEFT JOIN core.assets cr ON cr.id = t.crest_asset_id
JOIN agg.award_runs r ON r.id = a.run_id;

GRANT SELECT ON api.player_levels, api.award_race TO vega_read;
