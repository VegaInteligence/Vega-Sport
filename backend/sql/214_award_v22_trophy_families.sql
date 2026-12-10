-- GH #449 / Linear VI-231: Ballon d'Or award v2.2 canonical trophy families.
-- Strictly additive: records canonical competition family on agg.player_award_honours,
-- appends family to api.award_honours, and seeds core.competition_prestige family mappings
-- for supercups / curated open-cups where matching competitions exist (ON CONFLICT DO NOTHING).
SET LOCAL lock_timeout = '3s';

ALTER TABLE agg.player_award_honours
  ADD COLUMN IF NOT EXISTS family text;

CREATE OR REPLACE VIEW api.award_honours AS
SELECT h.season_id, h.player_id AS player_key,
  coalesce(tk.provider_key, 't_v' || lpad(h.team_id::text, 7, '0')) AS team_id,
  t.name AS team, coalesce(cs.cup_name, c.name) AS competition,
  h.kind, h.reached, h.league_rank, h.progress, h.factor, h.prestige, h.share, h.value, h.reason,
  h.family
FROM agg.player_award_honours h
JOIN core.teams t ON t.id = h.team_id
LEFT JOIN core.provider_ids tk ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = h.team_id AND tk.is_current
JOIN core.competition_seasons cs ON cs.id = h.competition_season_id
JOIN core.competitions c ON c.id = cs.competition_id;

GRANT SELECT ON api.award_honours TO vega_read;

-- Seed canonical family mappings for Opta supercups & open-cups international tournaments (prestige >= 1.0 preserved).
INSERT INTO core.competition_prestige (competition_id, prestige, family, source)
SELECT DISTINCT pi.entity_id, seed.prestige, seed.family, 'migration-214'
FROM core.provider_ids pi
JOIN (VALUES
  ('opta', 'UEFA_Super_Cup', 1.00::real, 'uefa_super_cup'),
  ('opta', 'Intercontinental_Cup', 1.04::real, 'club_world_cup_legacy'),
  ('opta', 'Finalissima', 1.00::real, 'finalissima')
) AS seed(provider, provider_key, prestige, family)
  ON pi.entity_type = 'competition'
 AND pi.provider::text = seed.provider
 AND pi.provider_key = seed.provider_key
 AND pi.is_current
ON CONFLICT (competition_id) DO NOTHING;

INSERT INTO core.competition_prestige (competition_id, prestige, family, source)
SELECT DISTINCT cs.competition_id, seed.prestige, seed.family, 'migration-214'
FROM core.competition_seasons cs
JOIN (VALUES
  ('world-cup-history', 1.30::real, 'world_cup'),
  ('euro', 1.20::real, 'euro'),
  ('copa-america', 1.20::real, 'copa_america'),
  ('afcon', 1.20::real, 'afcon'),
  ('asian-cup', 1.20::real, 'asian_cup'),
  ('gold-cup', 1.20::real, 'gold_cup'),
  ('nations-league', 1.05::real, 'nations_league'),
  ('club-world-cup', 1.10::real, 'club_world_cup'),
  ('copa-libertadores', 1.15::real, 'copa_libertadores'),
  ('copa-sudamericana', 1.08::real, 'copa_sudamericana'),
  ('caf-champions-league', 1.15::real, 'caf_champions_league'),
  ('afc-champions-league', 1.15::real, 'afc_champions_league'),
  ('concacaf-champions', 1.15::real, 'concacaf_champions')
) AS seed(cup_slug, prestige, family)
  ON split_part(cs.cup_key, ':', 2) = seed.cup_slug
WHERE cs.cup_key IS NOT NULL
ON CONFLICT (competition_id) DO NOTHING;
