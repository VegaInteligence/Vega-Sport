-- GH #432 / VI-223: keep official SportScore standings authoritative when:
--   1. The official table is grouped by conference/group (e.g. MLS East/West, USL Group 1/2)
--      while agg.standings has only a flat ungrouped table (group_name IS NULL).
--   2. The official table is a completed uniform single-table regular season (every club at
--      the same played count > 0, no club missing or lowered in counted results, at least one
--      club strictly above official played count) AND independently verified post-season
--      evidence holds:
--        a) a finished knockout/playoff/final match kicked off AFTER the latest finished
--           regular/group match (so August UEFA qualifying play-offs cannot trigger during
--           the League Phase), with no regular/group-stage count advancing past o.played; OR
--        b) a completed full named regular season (>= 4 clubs, o.played >= 2*(N-1), every
--           club's named regular-stage count = o.played) followed strictly by finished
--           unlabelled (round_id IS NULL) post-season matches where <= N/2 clubs still have
--           upcoming not_started/in_play fixtures (rules out transient calendar-before-summary
--           unlabelled matches and ongoing multi-round-robin leagues); OR
--        c) a completed full double round-robin in a >= 14-club league (min(o.played) >= 2*(N-1),
--           covering LigaPro Serie A 30J + hexagonal and Brasileirão Serie B 38J + playoffs).
-- Preserves 159's rank-conflict withholding, J1 exclusion, S1..S54 contracts, and 43t index pushdown.
SET LOCAL lock_timeout = '3s';

-- Snapshot editions currently served as 'vega' before replacing api.standings so only editions
-- whose served table actually switches back to 'sportscore' have their resource version bumped.
CREATE TEMP TABLE _gh432_vega_before ON COMMIT DROP AS
SELECT DISTINCT competition_season_id
FROM api.standings
WHERE source = 'vega';

CREATE OR REPLACE VIEW api.standings AS
WITH excluded AS MATERIALIZED (
  SELECT competition_season_id FROM api.j1_standings_exclusion()
), verdict AS NOT MATERIALIZED (
  -- api.standings_rank_conflicts()'s rule, per edition, by windows partitioned by edition: a condition on the edition
  -- reaches the scan of core.standings_official (§43.4, 43t), the whole table is read only when the whole view is.
  SELECT r.competition_season_id, bool_or(r.conflict) AS conflicted
  FROM (
    SELECT o.competition_season_id,
      min(o.points) OVER (PARTITION BY o.competition_season_id, o.group_name, o.position)
        <> max(o.points) OVER (PARTITION BY o.competition_season_id, o.group_name, o.position)
      OR (bool_and(o.group_name IS NULL) OVER (PARTITION BY o.competition_season_id)
          AND max(o.position) OVER (PARTITION BY o.competition_season_id) > count(*) OVER (PARTITION BY o.competition_season_id))
        AS conflict
    FROM core.standings_official o WHERE o.source = 'sportscore' AND o.stage IS NULL
  ) r
  GROUP BY r.competition_season_id
), authority AS NOT MATERIALIZED (
  -- A table whose ranks contradict themselves is no authority: Vega's own table, if any, is served.
  SELECT o.* FROM core.standings_official o
  JOIN verdict v ON v.competition_season_id = o.competition_season_id AND NOT v.conflicted
  WHERE o.source = 'sportscore' AND o.stage IS NULL
    AND NOT EXISTS (SELECT 1 FROM excluded x WHERE x.competition_season_id = o.competition_season_id)
), unqualified AS NOT MATERIALIZED (
  SELECT e.competition_season_id
  FROM (SELECT DISTINCT o.competition_season_id FROM authority o) e
  WHERE EXISTS (SELECT 1 FROM agg.standings a WHERE a.competition_season_id = e.competition_season_id)
    AND EXISTS (
      WITH counted AS MATERIALIZED (
        SELECT team_id, results FROM core.table_results(e.competition_season_id)
      ), calculated AS (
        SELECT a.team_id, ARRAY[sum(a.played), sum(a.won), sum(a.drawn), sum(a.lost),
                                sum(a.goals_for), sum(a.goals_against)] AS results
        FROM agg.standings a WHERE a.competition_season_id = e.competition_season_id
        GROUP BY a.team_id
      ), officials AS MATERIALIZED (
        -- e is an edition of authority, whose filters hold for a whole edition: read once per edition
        -- with competition_season_id pushed down (§43.4, 43t).
        SELECT * FROM core.standings_official o
        WHERE o.competition_season_id = e.competition_season_id AND o.source = 'sportscore' AND o.stage IS NULL
      )
      SELECT 1
      -- An aggregate built before a finished or corrected result is not a current fallback.
      WHERE NOT EXISTS (
        SELECT 1 FROM counted c FULL JOIN calculated a USING (team_id)
        WHERE (c.results::bigint[]) IS DISTINCT FROM a.results
      )
      -- Keep a table the native fixture inventory was already too short to supersede. An
      -- annulment can legitimately lower the count of a club whose earlier basis covered it.
      AND NOT EXISTS (
        SELECT 1 FROM officials o LEFT JOIN counted c USING (team_id)
        WHERE o.played > coalesce(c.results[1], 0) AND (o.basis IS NULL OR o.played > o.basis[1])
      )
      -- Keep an official grouped/conference table when Vega only computes a flat ungrouped table
      -- (e.g. MLS East/West, USL Championship Group 1/2).
      AND NOT (
        EXISTS (SELECT 1 FROM officials o WHERE o.group_name IS NOT NULL)
        AND NOT EXISTS (
          SELECT 1 FROM agg.standings a
          WHERE a.competition_season_id = e.competition_season_id
            AND a.group_name IS NOT NULL
        )
      )
      -- Keep a completed uniform regular-season official table once verified post-season matches begin.
      AND NOT (
        NOT EXISTS (SELECT 1 FROM officials o WHERE o.group_name IS NOT NULL)
        AND (SELECT count(*) >= 2 AND min(o.played) = max(o.played) AND min(o.played) > 0 FROM officials o)
        AND NOT EXISTS (
          SELECT 1 FROM counted c FULL JOIN officials o USING (team_id)
          WHERE o.team_id IS NULL OR coalesce(c.results[1], 0) < o.played
        )
        AND EXISTS (
          SELECT 1 FROM counted c JOIN officials o USING (team_id)
          WHERE c.results[1] > o.played
        )
        AND (
          -- (a) Explicit post-regular knockout/playoff/final match strictly after latest regular/group match,
          --     with no regular/group-stage count advancing past o.played (Liga MX Liguilla, UEFA KO).
          (
            EXISTS (
              SELECT 1 FROM core.matches m
              JOIN core.rounds r ON r.id = m.round_id
              WHERE m.competition_season_id = e.competition_season_id
                AND m.status = 'finished'
                AND r.stage IN ('knockout', 'playoff', 'final')
                AND coalesce(m.kickoff_at, m.match_date::timestamptz) > (
                  SELECT max(coalesce(mr.kickoff_at, mr.match_date::timestamptz))
                  FROM core.matches mr
                  JOIN core.rounds rr ON rr.id = mr.round_id
                  WHERE mr.competition_season_id = e.competition_season_id
                    AND mr.status = 'finished'
                    AND mr.home_score IS NOT NULL AND mr.away_score IS NOT NULL
                    AND rr.stage IN ('regular', 'group')
                )
            )
            AND NOT EXISTS (
              SELECT 1
              FROM (
                SELECT x.team_id, count(*) AS stage_played
                FROM core.matches m
                JOIN core.rounds r ON r.id = m.round_id
                CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) AS x(team_id)
                WHERE m.competition_season_id = e.competition_season_id
                  AND m.status = 'finished'
                  AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
                  AND r.stage IN ('regular', 'group')
                GROUP BY x.team_id
              ) reg
              JOIN officials o ON o.team_id = reg.team_id
              WHERE reg.stage_played > o.played
            )
          )
          -- (b) Completed full named regular season (>= 4 clubs, >= 2*(N-1), 100% covered by named
          --     regular rounds) followed strictly by unlabelled (round_id IS NULL) playoff matches,
          --     with <= N/2 clubs having upcoming fixtures (e.g. Canadian Premier League 28J + playoffs).
          OR (
            (SELECT count(*) >= 4 AND min(o.played) >= 2 * (count(*) - 1) FROM officials o)
            AND NOT EXISTS (
              SELECT 1
              FROM officials o
              LEFT JOIN (
                SELECT x.team_id, count(*) AS regular_played
                FROM core.matches m
                JOIN core.rounds r ON r.id = m.round_id
                CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) AS x(team_id)
                WHERE m.competition_season_id = e.competition_season_id
                  AND m.status = 'finished'
                  AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
                  AND r.stage = 'regular'
                GROUP BY x.team_id
              ) reg ON reg.team_id = o.team_id
              WHERE coalesce(reg.regular_played, 0) <> o.played
            )
            AND EXISTS (
              SELECT 1 FROM core.matches m
              WHERE m.competition_season_id = e.competition_season_id
                AND m.status = 'finished'
                AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
                AND m.round_id IS NULL
            )
            AND NOT EXISTS (
              SELECT 1 FROM core.matches m
              WHERE m.competition_season_id = e.competition_season_id
                AND m.status = 'finished'
                AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
                AND m.round_id IS NULL
                AND coalesce(m.kickoff_at, m.match_date::timestamptz) <= (
                  SELECT max(coalesce(mr.kickoff_at, mr.match_date::timestamptz))
                  FROM core.matches mr
                  JOIN core.rounds rr ON rr.id = mr.round_id
                  WHERE mr.competition_season_id = e.competition_season_id
                    AND mr.status = 'finished'
                    AND mr.home_score IS NOT NULL AND mr.away_score IS NOT NULL
                    AND rr.stage = 'regular'
                )
            )
            AND (
              SELECT count(DISTINCT x.team_id)
              FROM core.matches m
              CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) AS x(team_id)
              WHERE m.competition_season_id = e.competition_season_id
                AND m.status IN ('not_started', 'in_play')
                AND x.team_id IS NOT NULL
            ) <= (SELECT count(*) / 2 FROM officials)
          )
          -- (c) Completed full double round-robin in a >= 14-club league (e.g. LigaPro Serie A 30J + hexagonal,
          --     Brasileirão Serie B 38J + playoffs).
          OR (
            SELECT count(*) >= 14 AND min(o.played) >= 2 * (count(*) - 1)
            FROM officials o
          )
        )
      )
      AND EXISTS (
        SELECT 1 FROM counted c FULL JOIN officials o USING (team_id)
        WHERE o.team_id IS NULL
          OR (
            -- An official row already reflects the current results when all its known fields agree.
            EXISTS (
              SELECT 1 FROM unnest(
                ARRAY[o.played, o.won, o.drawn, o.lost, o.goals_for, o.goals_against],
                coalesce(c.results, '{0,0,0,0,0,0}')
              ) AS s(official, native)
              WHERE s.official IS NOT NULL AND s.official <> s.native
            )
            AND ((o.basis IS NOT NULL AND o.basis IS DISTINCT FROM coalesce(c.results, '{0,0,0,0,0,0}'))
              OR (o.basis IS NULL AND EXISTS (
                SELECT 1 FROM core.matches m LEFT JOIN core.rounds r ON r.id = m.round_id
                WHERE m.competition_season_id = e.competition_season_id AND m.first_finished_at > o.as_of
                  AND m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
                  AND coalesce(r.stage, 'regular') IN ('regular', 'group'))))
          )
      )
    )
), merged AS (
  SELECT o.competition_season_id, o.stage, o.group_name, o.team_id, o.position, o.played, o.won, o.drawn,
    o.lost, o.goals_for, o.goals_against, o.points, o.source::text, o.as_of
  FROM authority o
  WHERE NOT EXISTS (SELECT 1 FROM unqualified u WHERE u.competition_season_id = o.competition_season_id)
  UNION ALL
  SELECT a.competition_season_id, a.stage, a.group_name, a.team_id, a.position, a.played, a.won, a.drawn,
    a.lost, a.goals_for, a.goals_against, a.points, 'vega', a.updated_at
  FROM agg.standings a
  WHERE NOT EXISTS (SELECT 1 FROM excluded x WHERE x.competition_season_id = a.competition_season_id)
    AND (NOT EXISTS (SELECT 1 FROM authority o WHERE o.competition_season_id = a.competition_season_id)
         OR EXISTS (SELECT 1 FROM unqualified u WHERE u.competition_season_id = a.competition_season_id))
)
SELECT merged.*, api.public_id('team', merged.team_id) AS team_public_id, t.name AS team_name,
  cr.s3_key AS crest_key, z.zone::text AS zone
FROM merged
JOIN core.teams t ON t.id = merged.team_id
LEFT JOIN core.assets cr ON cr.id = t.crest_asset_id
LEFT JOIN core.competition_zones z ON z.competition_season_id = merged.competition_season_id
  AND merged.position BETWEEN z.position_from AND z.position_to AND merged.group_name IS NULL;

-- Bump edition versions only where api.standings switched from 'vega' to 'sportscore'.
INSERT INTO ops.resource_versions(resource_kind, resource_id)
SELECT DISTINCT 'competition_season'::ops.resource_kind, s.competition_season_id
FROM api.standings s
JOIN _gh432_vega_before b ON b.competition_season_id = s.competition_season_id
WHERE s.source = 'sportscore'
ON CONFLICT (resource_kind, resource_id) DO UPDATE
SET version = ops.resource_versions.version + 1, updated_at = now();
