-- vega:online
-- GH #376 / VI-198 (docs/audits/2026-12-04/cup-match-details-failure-modes.md, CMD-01..CMD-07):
-- Unlock existing RDS match detail pages (/matchs/?id=m_v...) for cup and international tournament
-- matches that already hold collected Opta/PitchAPI coverage in core.match_coverage, while leaving
-- PitchAPI-era catalog/home/calendar reads (api.fixtures) and uncollected/CSV-only cup rows untouched.
-- Strictly additive & online: new view api.match_detail_fixtures, two trailing columns appended to
-- api.cup_matches and api.cup_table_rows, and identical-signature api.nation_matches update.
SET LOCAL lock_timeout = '3s';

-- 1. Single-match detail header view (same column contract as api.fixtures) -------------------------------------------
-- Covers native matches (archive_key IS NULL AND cup_key IS NULL) PLUS cup_key IS NOT NULL matches
-- that carry collected match details in core.match_coverage. Never exposes uncollected cup stubs or
-- archive_key editions. Resolves merged team FKs via coalesce(merged_into, id) for public IDs/crests
-- while keeping m.home_team_id / m.away_team_id as internal IDs for team_match_stats/lineups joins.
CREATE OR REPLACE VIEW api.match_detail_fixtures AS
SELECT m.id AS match_id, m.season_id, m.competition_season_id, m.revision,
  coalesce(mk.provider_key, 'm_v' || lpad(m.id::text, 7, '0')) AS id,
  se.label AS season, cs.native_label AS native_season, m.match_date AS day, m.kickoff_at,
  to_char(m.kickoff_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS time_utc,
  m.status::text AS status, r.name AS round_name, m.has_playoff,
  m.home_team_id AS home_internal_id,
  coalesce(hk.provider_key, 't_v' || lpad(home_kept.id::text, 7, '0')) AS home_team_id,
  coalesce(home_kept.name, m.home_team_name) AS home_name, hc.source_url AS home_image_url,
  m.away_team_id AS away_internal_id,
  coalesce(ak.provider_key, 't_v' || lpad(away_kept.id::text, 7, '0')) AS away_team_id,
  coalesce(away_kept.name, m.away_team_name) AS away_name, ac.source_url AS away_image_url,
  coalesce(ck.provider_key, 'l_v' || lpad(cs.competition_id::text, 7, '0')) AS league_id,
  coalesce(
    CASE WHEN cs.cup_key IS NOT NULL AND cs.cup_name IS NOT NULL AND btrim(cs.cup_name) <> '' AND cs.cup_name <> split_part(cs.cup_key, ':', 2)
         THEN cs.cup_name END,
    c.name
  ) AS league_name,
  lg.source_url AS league_image_url, c.country_code AS country,
  m.home_score::float8 AS score_home, m.away_score::float8 AS score_away,
  m.home_penalty_score::float8 AS score_penalty_home, m.away_penalty_score::float8 AS score_penalty_away,
  ref.id AS referee_internal_id, ref.name AS referee, v.id AS venue_internal_id, v.name AS stadium,
  emblem.source_url AS edition_emblem_url,
  CASE WHEN ht.merged_into IS NULL
       THEN coalesce(hk.provider_key, 't_v' || lpad(home_kept.id::text, 7, '0'))
       ELSE api.public_id('team', m.home_team_id) END AS home_raw_team_id,
  CASE WHEN awt.merged_into IS NULL
       THEN coalesce(ak.provider_key, 't_v' || lpad(away_kept.id::text, 7, '0'))
       ELSE api.public_id('team', m.away_team_id) END AS away_raw_team_id
FROM core.matches m
JOIN core.seasons se ON se.id = m.season_id
JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
  AND cs.archive_key IS NULL
  AND (
    cs.cup_key IS NULL
    OR EXISTS (
      SELECT 1 FROM core.match_coverage mc
      WHERE mc.season_id = m.season_id AND mc.match_id = m.id
        AND 'ok' IN (mc.player_stats::text, mc.team_stats::text, mc.events::text, mc.shots::text, mc.lineups::text)
    )
  )
JOIN core.competitions c ON c.id = cs.competition_id
LEFT JOIN core.rounds r ON r.id = m.round_id
LEFT JOIN core.teams ht ON ht.id = m.home_team_id
LEFT JOIN core.teams home_kept ON home_kept.id = coalesce(ht.merged_into, ht.id)
LEFT JOIN core.teams awt ON awt.id = m.away_team_id
LEFT JOIN core.teams away_kept ON away_kept.id = coalesce(awt.merged_into, awt.id)
LEFT JOIN core.assets hc ON hc.id = home_kept.crest_asset_id
LEFT JOIN core.assets ac ON ac.id = away_kept.crest_asset_id
LEFT JOIN core.assets lg ON lg.id = c.logo_asset_id
LEFT JOIN core.assets emblem ON emblem.id = cs.emblem_asset_id
LEFT JOIN core.referees ref ON ref.id = m.referee_id
LEFT JOIN core.venues v ON v.id = m.venue_id
LEFT JOIN core.provider_ids mk ON mk.entity_type = 'match' AND mk.entity_id = m.id AND mk.provider = 'pitchapi' AND mk.is_current
LEFT JOIN core.provider_ids hk ON hk.entity_type = 'team' AND hk.entity_id = home_kept.id AND hk.provider = 'pitchapi' AND hk.is_current
LEFT JOIN core.provider_ids ak ON ak.entity_type = 'team' AND ak.entity_id = away_kept.id AND ak.provider = 'pitchapi' AND ak.is_current
LEFT JOIN core.provider_ids ck ON ck.entity_type = 'competition' AND ck.entity_id = cs.competition_id AND ck.provider = 'pitchapi' AND ck.is_current;

GRANT SELECT ON api.match_detail_fixtures TO vega_read;

-- 2. Additive match_public_id & detail_collected columns on api.cup_matches and api.cup_table_rows --------------------
CREATE OR REPLACE VIEW api.cup_matches AS
SELECT m.competition_season_id, m.id AS match_id, m.archive_position AS position, k.provider_key AS key, m.source::text AS provider,
  m.match_date AS date, m.status::text AS status, r.name AS round, m.group_name, m.match_number,
  coalesce(m.home_team_name, ht.name) AS home, hk.provider_key AS home_key,
  coalesce(m.away_team_name, awt.name) AS away, ak.provider_key AS away_key,
  m.home_score, m.away_score, m.home_score_90, m.away_score_90, m.home_score_ht, m.away_score_ht,
  m.home_score_et, m.away_score_et, m.home_penalty_score, m.away_penalty_score,
  m.is_neutral,
  api.public_id('team', home_kept.id) AS home_team_public_id, home_crest.source_url AS home_image_url,
  api.public_id('team', away_kept.id) AS away_team_public_id, away_crest.source_url AS away_image_url,
  coalesce(mk.provider_key, 'm_v' || lpad(m.id::text, 7, '0')) AS match_public_id,
  coalesce('ok' IN (mc.player_stats::text, mc.team_stats::text, mc.events::text, mc.shots::text, mc.lineups::text), false) AS detail_collected
FROM core.matches m
JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.cup_key IS NOT NULL
LEFT JOIN core.provider_ids k ON k.entity_type = 'match' AND k.entity_id = m.id AND k.provider = m.source
LEFT JOIN core.provider_ids mk ON mk.entity_type = 'match' AND mk.entity_id = m.id AND mk.provider = 'pitchapi' AND mk.is_current
LEFT JOIN core.match_coverage mc ON mc.season_id = m.season_id AND mc.match_id = m.id
LEFT JOIN core.rounds r ON r.id = m.round_id
LEFT JOIN core.teams ht ON ht.id = m.home_team_id
LEFT JOIN core.teams awt ON awt.id = m.away_team_id
LEFT JOIN core.teams home_kept ON home_kept.id = coalesce(ht.merged_into, ht.id)
LEFT JOIN core.assets home_crest ON home_crest.id = home_kept.crest_asset_id
LEFT JOIN core.teams away_kept ON away_kept.id = coalesce(awt.merged_into, awt.id)
LEFT JOIN core.assets away_crest ON away_crest.id = away_kept.crest_asset_id
LEFT JOIN LATERAL (
  SELECT p.provider_key FROM core.provider_ids p
  WHERE p.entity_type = 'team' AND p.entity_id = m.home_team_id AND p.provider = m.source
  ORDER BY (p.provider_key = 'name:' || m.home_team_name) DESC NULLS LAST, p.is_current DESC, p.provider_key LIMIT 1
) hk ON true
LEFT JOIN LATERAL (
  SELECT p.provider_key FROM core.provider_ids p
  WHERE p.entity_type = 'team' AND p.entity_id = m.away_team_id AND p.provider = m.source
  ORDER BY (p.provider_key = 'name:' || m.away_team_name) DESC NULLS LAST, p.is_current DESC, p.provider_key LIMIT 1
) ak ON true;

CREATE OR REPLACE VIEW api.cup_table_rows AS
SELECT m.competition_season_id, split_part(cs.cup_key, ':', 2) AS competition, cs.native_label AS season, m.archive_position AS position,
  m.status::text AS status, r.name AS gw, m.match_date AS date,
  coalesce(m.home_team_name, ht.name) AS home, coalesce(m.away_team_name, awt.name) AS away,
  m.home_score, m.away_score, m.home_score_ht, m.away_score_ht,
  h.total_shots AS home_shots, a.total_shots AS away_shots, h.shots_on_target AS home_target, a.shots_on_target AS away_target,
  h.fouls AS home_fouls, a.fouls AS away_fouls, h.corners AS home_corners, a.corners AS away_corners,
  h1.corners AS home_corners_1h, a1.corners AS away_corners_1h, h2.corners AS home_corners_2h, a2.corners AS away_corners_2h,
  h.yellow_cards AS home_yellow, a.yellow_cards AS away_yellow, h.red_cards AS home_red, a.red_cards AS away_red,
  m.id AS match_id,
  api.public_id('team', hk.id) AS home_team_public_id, hcr.source_url AS home_image_url,
  api.public_id('team', ak.id) AS away_team_public_id, acr.source_url AS away_image_url,
  coalesce(mk.provider_key, 'm_v' || lpad(m.id::text, 7, '0')) AS match_public_id,
  coalesce('ok' IN (mc.player_stats::text, mc.team_stats::text, mc.events::text, mc.shots::text, mc.lineups::text), false) AS detail_collected
FROM core.matches m
JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.cup_key LIKE 'open-matchday:%'
LEFT JOIN core.provider_ids mk ON mk.entity_type = 'match' AND mk.entity_id = m.id AND mk.provider = 'pitchapi' AND mk.is_current
LEFT JOIN core.match_coverage mc ON mc.season_id = m.season_id AND mc.match_id = m.id
LEFT JOIN core.rounds r ON r.id = m.round_id
LEFT JOIN core.teams ht ON ht.id = m.home_team_id
LEFT JOIN core.teams awt ON awt.id = m.away_team_id
LEFT JOIN core.team_match_stats h ON h.season_id = m.season_id AND h.match_id = m.id AND h.team_id = m.home_team_id AND h.period = 'all'
LEFT JOIN core.team_match_stats a ON a.season_id = m.season_id AND a.match_id = m.id AND a.team_id = m.away_team_id AND a.period = 'all'
LEFT JOIN core.team_match_stats h1 ON h1.season_id = m.season_id AND h1.match_id = m.id AND h1.team_id = m.home_team_id AND h1.period = 'first_half'
LEFT JOIN core.team_match_stats a1 ON a1.season_id = m.season_id AND a1.match_id = m.id AND a1.team_id = m.away_team_id AND a1.period = 'first_half'
LEFT JOIN core.team_match_stats h2 ON h2.season_id = m.season_id AND h2.match_id = m.id AND h2.team_id = m.home_team_id AND h2.period = 'second_half'
LEFT JOIN core.team_match_stats a2 ON a2.season_id = m.season_id AND a2.match_id = m.id AND a2.team_id = m.away_team_id AND a2.period = 'second_half'
LEFT JOIN core.teams hk ON hk.id = coalesce(ht.merged_into, ht.id)
LEFT JOIN core.assets hcr ON hcr.id = hk.crest_asset_id
LEFT JOIN core.teams ak ON ak.id = coalesce(awt.merged_into, awt.id)
LEFT JOIN core.assets acr ON acr.id = ak.crest_asset_id;

-- 3. api.nation_matches: mark cup matches with collected coverage as clickable & prefer collected cup copies ----------
CREATE OR REPLACE FUNCTION api.nation_matches(team_key integer)
RETURNS TABLE(match_id text, match_date date, season text, competition text, edition text, round text, status text,
  collected boolean, home_id text, home_name text, home_image text, away_id text, away_name text, away_image text,
  home_score integer, away_score integer, home_penalties integer, away_penalties integer)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH aliases AS MATERIALIZED (
    SELECT team_key AS id
    UNION ALL
    SELECT t.id FROM core.teams t WHERE t.merged_into = team_key
  ), own AS MATERIALIZED (
    SELECT m.id, m.season_id, m.competition_season_id, m.round_id, m.status, m.home_team_id, m.away_team_id,
      m.home_score, m.away_score, m.home_penalty_score, m.away_penalty_score, coalesce(m.match_date, m.kickoff_at::date) AS d
    FROM aliases al JOIN core.matches m ON m.home_team_id = al.id
    UNION ALL
    SELECT m.id, m.season_id, m.competition_season_id, m.round_id, m.status, m.home_team_id, m.away_team_id,
      m.home_score, m.away_score, m.home_penalty_score, m.away_penalty_score, coalesce(m.match_date, m.kickoff_at::date)
    FROM aliases al JOIN core.matches m ON m.away_team_id = al.id
    WHERE m.home_team_id NOT IN (SELECT id FROM aliases)
  ), copies AS MATERIALIZED (
    SELECT o.*, cs.cup_key, cs.archive_key, coalesce(cs.cup_name, co.name) AS competition_name, r.name AS round_name,
      cs.cup_key IS NULL AND cs.archive_key IS NULL AS native,
      (cs.archive_key IS NULL AND cs.cup_key IS NOT NULL
        AND coalesce('ok' IN (mc.player_stats::text, mc.team_stats::text, mc.events::text, mc.shots::text, mc.lineups::text), false)
      ) AS has_cup_detail,
      coalesce(h.merged_into, h.id) AS h_id,
      coalesce(a.merged_into, a.id) AS a_id,
      least(coalesce(h.merged_into, h.id), coalesce(a.merged_into, a.id)) AS lo,
      greatest(coalesce(h.merged_into, h.id), coalesce(a.merged_into, a.id)) AS hi,
      CASE WHEN coalesce(h.merged_into, h.id) <= coalesce(a.merged_into, a.id) THEN o.home_score ELSE o.away_score END AS score_lo,
      CASE WHEN coalesce(h.merged_into, h.id) <= coalesce(a.merged_into, a.id) THEN o.away_score ELSE o.home_score END AS score_hi,
      CASE WHEN coalesce(h.merged_into, h.id) <= coalesce(a.merged_into, a.id) THEN o.home_penalty_score ELSE o.away_penalty_score END AS pens_lo,
      CASE WHEN coalesce(h.merged_into, h.id) <= coalesce(a.merged_into, a.id) THEN o.away_penalty_score ELSE o.home_penalty_score END AS pens_hi
    FROM own o
    JOIN core.competition_seasons cs ON cs.id = o.competition_season_id
    JOIN core.competitions co ON co.id = cs.competition_id
    JOIN core.teams h ON h.id = o.home_team_id
    JOIN core.teams a ON a.id = o.away_team_id
    LEFT JOIN core.match_coverage mc ON mc.season_id = o.season_id AND mc.match_id = o.id
    LEFT JOIN core.rounds r ON r.id = o.round_id
  ), absorbed AS MATERIALIZED (
    SELECT c.id, k.id AS by_id FROM copies c JOIN copies k
      ON k.lo = c.lo AND k.hi = c.hi AND k.d = c.d + 1 AND k.competition_season_id <> c.competition_season_id
     AND coalesce(k.score_lo, -1) = coalesce(c.score_lo, -1) AND coalesce(k.score_hi, -1) = coalesce(c.score_hi, -1)
     AND (k.native > c.native
          OR (k.native = c.native AND k.has_cup_detail > c.has_cup_detail)
          OR (k.native = c.native AND k.has_cup_detail = c.has_cup_detail AND k.id < c.id))
    UNION ALL
    SELECT c.id, k.id FROM copies c JOIN copies k
      ON k.lo = c.lo AND k.hi = c.hi AND k.d = c.d - 1 AND k.competition_season_id <> c.competition_season_id
     AND coalesce(k.score_lo, -1) = coalesce(c.score_lo, -1) AND coalesce(k.score_hi, -1) = coalesce(c.score_hi, -1)
     AND (k.native > c.native
          OR (k.native = c.native AND k.has_cup_detail > c.has_cup_detail)
          OR (k.native = c.native AND k.has_cup_detail = c.has_cup_detail AND k.id < c.id))
  ), lent AS (
    SELECT s.lo, s.hi, s.d, max(c.round_name) AS round_name, max(c.pens_lo) AS pens_lo, max(c.pens_hi) AS pens_hi
    FROM absorbed b JOIN copies c ON c.id = b.id JOIN copies s ON s.id = b.by_id
    GROUP BY s.lo, s.hi, s.d
  ), picked AS (
    SELECT c.*, row_number() OVER w AS pick,
      max(c.round_name) OVER (PARTITION BY coalesce(c.d::text, 'm' || c.id), c.lo, c.hi) AS any_round,
      max(c.pens_lo) OVER (PARTITION BY coalesce(c.d::text, 'm' || c.id), c.lo, c.hi) AS any_pens_lo,
      max(c.pens_hi) OVER (PARTITION BY coalesce(c.d::text, 'm' || c.id), c.lo, c.hi) AS any_pens_hi
    FROM copies c
    WHERE c.id NOT IN (SELECT a.id FROM absorbed a)
    WINDOW w AS (
      PARTITION BY coalesce(c.d::text, 'm' || c.id), c.lo, c.hi
      ORDER BY c.native DESC, c.has_cup_detail DESC, (c.home_score IS NOT NULL) DESC, c.id
    )
  ), kept AS (
    SELECT p.*, coalesce(p.round_name, p.any_round, x.round_name) AS round_kept,
      coalesce(p.any_pens_lo, x.pens_lo) AS pens_lo_kept, coalesce(p.any_pens_hi, x.pens_hi) AS pens_hi_kept
    FROM picked p LEFT JOIN lent x ON x.lo = p.lo AND x.hi = p.hi AND x.d = p.d
    WHERE p.pick = 1
  )
  SELECT api.public_id('match', p.id), p.d, se.label, p.competition_name, coalesce(p.cup_key, p.archive_key),
    p.round_kept, p.status::text, (p.native OR p.has_cup_detail),
    api.public_id('team', h_kept.id), h_kept.name, hc.source_url, api.public_id('team', a_kept.id), a_kept.name, ac.source_url,
    p.home_score::integer, p.away_score::integer,
    coalesce(p.home_penalty_score, CASE WHEN p.h_id = p.lo THEN p.pens_lo_kept ELSE p.pens_hi_kept END)::integer,
    coalesce(p.away_penalty_score, CASE WHEN p.a_id = p.lo THEN p.pens_lo_kept ELSE p.pens_hi_kept END)::integer
  FROM kept p
  JOIN core.seasons se ON se.id = p.season_id
  JOIN core.teams h_kept ON h_kept.id = p.h_id
  JOIN core.teams a_kept ON a_kept.id = p.a_id
  LEFT JOIN core.assets hc ON hc.id = h_kept.crest_asset_id
  LEFT JOIN core.assets ac ON ac.id = a_kept.crest_asset_id
$$;
