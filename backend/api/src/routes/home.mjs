/**
 * The home page in two reads (doc "Accueil et personnalisation", "Ce qui change en v2"):
 * - GET /api/read/home, the common read: the week's results, the match and player of the
 *   week, the mini tables (the title race's leagues and the European cups' league phase),
 *   the season leaders, the big upcoming matches by editorial weight and the season
 *   markers. It depends on the scope and the time only, so
 *   CloudFront keeps one entry per scope, served stale while it is computed again
 *   (stale-while-revalidate); a new publication changes its cache key (generation);
 * - GET /api/read/home-favourites, the personal read: the favourites' upcoming matches
 *   (« Prochains matchs ») and « Vos joueurs cette semaine », never in the common cache.
 *   The site chooses the five upcoming matches from the two (home-upcoming.js).
 * The settings are data: the lists in core.editorial_lists (api.editorial_lists), the
 * weights in api.home_weight_v1, the week in api.home_period, the thresholds in
 * api.home_rules_v1 (044_home_settings.sql). Same blocks and weights as
 * relational-home.js on main.
 *
 * Importance v2 (171_home_importance_v2.sql, VI-48): stakes × level + balance, for « À l'affiche »
 * (`billboard`, the window of api.home_rules_v2, its bounds as `billboardWindow`), `highlights[].weight2` and GET /api/read/home-local
 * (a country's competitions and matches). The existing blocks keep v1 until the user validates v2:
 * HIGHLIGHT_ORDER is the switch.
 *
 * Differences with the legacy read, by construction (listed for the parity
 * comparison):
 * - a finished match with its final score counts as a result as soon as the score is
 *   known (legacy: once the partition with its details was published); its record says
 *   `detailCollected: false` until the details arrive;
 * - Champions League rounds come from the matches' rounds (legacy: the matchdays
 *   catalogue);
 * - no projection table nor process cache: the read is computed per request and cached
 *   by CloudFront (doc "Accueil": no table of its own);
 * - appearance and match records are those of performance.mjs and match-record.mjs.
 */
import { reject, validateParams } from "../http.mjs";
import { EUROPE_FOCUS } from "../../../../dashboard/shared/competition-scope.js";
import { assembleMatch, matchRecordColumns } from "../match-record.mjs";
import {
  bindValue,
  checkReadGeneration,
  editionsVersion,
  finiteSql,
  normalizedSql,
  parseReadScope,
  peekEditions,
  publicationSql,
  readResponse,
  readValidator,
  rememberEditions,
  resolveEditions,
  scopeVersion,
  scopeWhere,
  versionGate,
  versionParam,
} from "../publication.mjs";
import { FORECAST_COLUMN, fixture, forecastOf, ratesOf } from "./matches.mjs";
import { appearanceRecord } from "./performance.mjs";
import { presentHome } from "../home-presentation.mjs";

// The European club cups (a competition's nature, not an editorial choice).
export const HOME_UEFA = EUROPE_FOCUS.slice(7).map(({ id }) => id);
// Upcoming matches the common read offers: more than five, so that a match leaving at
// kick-off or taken by a favourite still leaves the five places filled.
export const UPCOMING_OFFERED = 12;
// The common read: fresh for 120–300 s (dynamic from next_change), then served stale for 5 minutes while CloudFront
// computes it again, and for 30 minutes if that fails (avoiding multi-hour/24h stale standings on matchdays).
export const HOME_STALE = { revalidate: 300, error: 1800 };
// Keep the latest played week of the season when the current week has no result yet (no 14-day blanking).
const LATEST_WEEK_LOOKBACK_DAYS = 3650;
// Vega grade >= 70 (GRADE_HIGH, top ~7% of full matches: 100 / (1 + 10^(-z/4)) >= 70).
const WORTH_SHOWING_GRADE_Z = 1.4719;
// The order of the offered upcoming matches: v1's editorial weight. Switching to v2 is
// "weight2 DESC NULLS LAST,kickoff,id" (VI-48, after the user validates it).
const HIGHLIGHT_ORDER = "editorial_weight DESC,kickoff,id";
// The statuses « À l'affiche » and home-local show: played, playing, to play.
const SHOWN = "('finished','in_play','not_started')";
// Paris today, from the read's instant.
const parisToday = (instant) => `((${instant} AT TIME ZONE 'Europe/Paris')::date)`;
const PARIS_DAY_FMT = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Paris", year: "numeric", month: "2-digit", day: "2-digit" });
const parisDateKey = (now) => PARIS_DAY_FMT.format(new Date(now));
// Importance v2 of the matches of `keys` (a statement of match ids), once per read.
const importanceSql = (season, keys) => `SELECT i.* FROM api.home_importance_v2(${season}::smallint,ARRAY(${keys})) i`;
// Enriched forecast JSON for active (upcoming/in_play/suspended) home window rows: keeps pre-match shares from
// api.match_forecasts (existing contract), prefers confirmed lineup expected-goal rates (home_goals/away_goals),
// and falls back to api.home_forecast_log (then api.match_lineup_forecasts) when forecast.refresh wipes
// agg.match_forecasts after kick-off (GH #399).
const liveForecastSql = (alias, fallback) => `coalesce(
 CASE
  WHEN ${alias}.status='not_started' THEN (
   SELECT jsonb_build_object(
     'home_win',mf.home_win,'draw',mf.draw,'away_win',mf.away_win,
     'home_goals',coalesce(mlf.home_goals,mf.home_goals),'away_goals',coalesce(mlf.away_goals,mf.away_goals))
   FROM api.match_forecasts mf LEFT JOIN api.match_lineup_forecasts mlf ON mlf.match_key=mf.match_key
   WHERE mf.match_key=${alias}.match_id LIMIT 1)
  WHEN ${alias}.status IN ('in_play','suspended') THEN coalesce(
   (SELECT jsonb_build_object(
     'home_win',mf.home_win,'draw',mf.draw,'away_win',mf.away_win,
     'home_goals',coalesce(mlf.home_goals,mf.home_goals),'away_goals',coalesce(mlf.away_goals,mf.away_goals))
    FROM api.match_forecasts mf LEFT JOIN api.match_lineup_forecasts mlf ON mlf.match_key=mf.match_key
    WHERE mf.match_key=${alias}.match_id LIMIT 1),
   (SELECT jsonb_build_object(
     'home_win',mfl.home_win,'draw',mfl.draw,'away_win',mfl.away_win,
     'home_goals',coalesce(mlf.home_goals,mfl.home_goals),'away_goals',coalesce(mlf.away_goals,mfl.away_goals))
    FROM api.home_forecast_log mfl LEFT JOIN api.match_lineup_forecasts mlf ON mlf.match_key=mfl.match_key
    WHERE mfl.match_key=${alias}.match_id LIMIT 1),
   (SELECT jsonb_build_object(
     'home_win',mlf.home_win,'draw',mlf.draw,'away_win',mlf.away_win,
     'home_goals',mlf.home_goals,'away_goals',mlf.away_goals)
    FROM api.match_lineup_forecasts mlf
    WHERE mlf.match_key=${alias}.match_id LIMIT 1))
 END,
 ${fallback})`;
// A window's matches with their importance, the most important `cap` of each Paris day: day ↑, importance ↓,
// kick-off ↑, id ↑. `source` exposes the fixtures' columns, kickoff and local_day.
const rankedWindow = (source) => `SELECT w.*,i.weight importance,extract(epoch FROM w.kickoff)*1000 time_ms,
 ${liveForecastSql("w", "CASE WHEN i.home_win IS NOT NULL THEN jsonb_build_object('home_win',i.home_win,'draw',i.draw,'away_win',i.away_win) END")} forecast,
 row_number() OVER(PARTITION BY w.local_day ORDER BY i.weight DESC NULLS LAST,w.kickoff,w.id) daily_number
 FROM (${source}) w LEFT JOIN importance i ON i.match_id=w.match_id`;
const WINDOW_ORDER = "r.local_day,r.importance DESC NULLS LAST,r.kickoff,r.id";
const windowRows = (ranked, cap) => `SELECT * FROM (${ranked}) r WHERE r.daily_number<=${cap}`;
const windowJson = (relation) => `(SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY ${WINDOW_ORDER}),'[]'::jsonb) FROM ${relation} r)`;
// The season leaderboards: [name, who qualifies, order, size] (main's relational-home.js).
const BOARDS = [
  ["goals", "goals>0", "goals DESC,coalesce(xg,0) DESC,player_id", 10],
  ["assists", "assists>0", "assists DESC,coalesce(xa,0) DESC,player_id", 10],
  ["clinical", "finishing_goals>=4 AND finishing_xg IS NOT NULL AND finishing_count>0", "finishing_goals-finishing_xg DESC,player_id", 8],
  ["wasteful", "finishing_xg>=3 AND finishing_goals IS NOT NULL AND finishing_count>0", "finishing_goals-finishing_xg,player_id", 8],
  ["grade", "grade IS NOT NULL AND grade_minutes>=(SELECT graded_min FROM grade_minimum)", "grade DESC,player_id", 10],
];

const arraySql = (values) => `ARRAY[${values.map((value) => `'${value}'`).join(",")}]::text[]`;
const uefa = arraySql(HOME_UEFA);
// The editorial lists (api.editorial_lists), read once per request.
const LISTS = `SELECT coalesce(array_agg(entity_key ORDER BY seq) FILTER(WHERE list_kind='featured_clubs'),'{}') clubs,
 coalesce(array_agg(entity_key ORDER BY seq) FILTER(WHERE list_kind='title_race_leagues'),'{}') title_race,
 coalesce(array_agg(entity_key ORDER BY seq) FILTER(WHERE list_kind='top_seven'),'{}') top_seven,
 coalesce((array_agg(entity_key ORDER BY seq) FILTER(WHERE list_kind='top_seven'))[1:5],'{}') top_five FROM api.editorial_lists`;
// Cast: "= ANY((SELECT …))" would compare with each row, not with the array.
const bigClubs = "(SELECT clubs FROM lists)::text[]",
  topFive = "(SELECT top_five FROM lists)::text[]",
  topSeven = "(SELECT top_seven FROM lists)::text[]",
  simpleLeagues = "(SELECT title_race FROM lists)::text[]";
// A European cup's league phase: its numbered rounds ("4", "League Stage - Round 4"),
// never a play-off nor a knock-out tie (1/8, 1/4, 1/2, final). Its table joins the title
// race only: the ranks, the streak, the defences and the season's progress stay those of
// the leagues.
const leaguePhase = (alias) =>
  `(${alias}.league_id=ANY(${uefa}) AND NOT coalesce(${alias}.has_playoff,false) AND ${alias}.round_name ~* '^(league stage - round )?[0-9]+$')`;
const notCup = (column = "league_id") => `NOT ${column}=ANY(${uefa})`;
// The title race's order: the Top 7, the Champions, Europa and Conference Leagues, then the
// other leagues by name.
const tableOrder = (alias) =>
  `coalesce(array_position(${topSeven},${alias}.league_id),50+array_position(${uefa},${alias}.league_id),99),${normalizedSql("c.name")},${alias}.league_id`;
const scoreSql = (value) => `(${finiteSql(value)} AND ${value}>=0 AND ${value}=trunc(${value}))`;
const jsonRows = (sql) => `(SELECT coalesce(jsonb_agg(to_jsonb(r)),'[]'::jsonb) FROM (${sql}) r)`;
const oneRow = (sql) => `(SELECT to_jsonb(r) FROM (${sql}) r)`;
const IDENT = (prefix) => new RegExp(`^${prefix}_(?:[A-Za-z0-9]{6}|v\\d{7})$`);

export function parseHomeRead(params, { personal = false } = {}) {
  validateParams(params, ["season", "league", "leagues", "generation", "archive", ...(personal ? ["personalTeams", "personalPlayers"] : ["v"])]);
  const scope = parseReadScope(params);
  if (params.has("archive") && !["0", "1"].includes(params.get("archive"))) reject(400, "Période invalide.");
  const identifiers = (key, prefix) => {
    const raw = params.get(key),
      ids = raw ? raw.split(",") : [];
    if (ids.length > 100 || ids.some((id) => !IDENT(prefix).test(id))) reject(400, "Favoris invalides.");
    return [...new Set(ids)].sort();
  };
  return {
    scope,
    archive: params.get("archive") === "1",
    personalTeams: identifiers("personalTeams", "t"),
    personalPlayers: identifiers("personalPlayers", "p"),
  };
}

// The appearance record columns of performance.mjs, for the selected appearances only.
// The appearances are read first, by their matches and their players (the index of the
// statistics rows takes both), then joined to their fixtures. Read in one join by their
// matches alone, the planner took every appearance of those matches (480 rows for 12
// matches) and compared them to every edition once per fixture: 6.9 s of the 8.2 s the
// Premier League home of 2026/2027 took on 10 November 2026.
const appearanceJson = (keys, pin) => `WITH picked AS MATERIALIZED (
  SELECT a.* FROM api.player_appearances a
  WHERE ${pin("a")} AND a.match_id=ANY(ARRAY(SELECT k.match_id FROM (${keys}) k)) AND a.player_id=ANY(ARRAY(SELECT k.player_id FROM (${keys}) k))
  AND (a.season_id,a.match_id,a.player_id) IN (${keys}))
  SELECT a.*,fx.id AS match_key,fx.id||':'||coalesce(pi.player_id,'p_v'||lpad(a.player_id::text,7,'0')) AS appearance_id,
  coalesce(pi.player_id,'p_v'||lpad(a.player_id::text,7,'0')) AS player_key,ti.team_id AS team_key
  FROM picked a JOIN api.fixtures fx ON fx.season_id=a.season_id AND fx.match_id=a.match_id
  LEFT JOIN api.player_identities pi ON pi.player_key=a.player_id
  LEFT JOIN api.team_identities ti ON ti.team_key=a.team_id
  WHERE ${pin("fx")} AND fx.match_id=ANY(ARRAY(SELECT p.match_id FROM picked p))`;

// GH #374: /api/read/home never materializes a full season of api.fixtures (22,000+ rows on leagues=all).
// last_finished reads api.season_finished_matches, windowed blocks read only the period/live UTC-day match IDs
// via matches_season_utc_day (199_home_read_performance.sql), dirty editions fall back to api.fixtures only when
// present in api.dirty_editions, and non-windowed metadata uses lean api.home_match_meta.
export function homeReadQuery(filters, params, now, editions) {
  const values = [],
    b = (value) => bindValue(values, value),
    publication = publicationSql(filters.scope, values);
  // The scope as bound ids (resolveEditions): the season's partitions only, the editions by index.
  const season = b(editions.seasonId),
    ids = b(editions.ids),
    seasonPin = (alias) => `${alias}.season_id=${season}::smallint`,
    inScope = (alias) => `${seasonPin(alias)} AND ${alias}.competition_season_id=ANY(${ids}::int[])`;
  const fence = params.has("generation") ? ` AND EXISTS(SELECT 1 FROM publication WHERE generation=${b(params.get("generation"))})` : "";
  const instant = `${b(new Date(now).toISOString())}::timestamptz`;
  const weight = (alias, home, away) =>
    `api.home_weight_v1('editorial',${alias}.league_id,${alias}.${home},${alias}.${away},rh.rank,ra.rank,false,l.clubs,l.top_five)`;
  // Match of the Week score (stakes/prestige + on-pitch spectacle), mirrored in home-insights.js `matchOfTheWeekScore`.
  const showcaseScoreSql = (league, homeClub, awayClub, homeScore, awayScore) => `(
    CASE WHEN ${league}='l_0bfbkO' THEN 10 WHEN ${league}=ANY(l.top_five) THEN 8 WHEN ${league} IN ('l_38d9HA','l_2WZ2tt') THEN 6 ELSE 0 END
    + 3*((${homeClub} IS NOT NULL)::int+(${awayClub} IS NOT NULL)::int)
    + 2*coalesce((rh.rank<=4)::int,0)+2*coalesce((ra.rank<=4)::int,0)
    + 2*coalesce((rh.rank<=4 AND ra.rank<=4)::int,0)+coalesce((rh.rank<=2 AND ra.rank<=2)::int,0)
    + CASE WHEN ${scoreSql(homeScore)} AND ${scoreSql(awayScore)} THEN (
        2*least((${homeScore})::int,(${awayScore})::int,3)
        + least(greatest((${homeScore})::int+(${awayScore})::int-2,0),5)
        + CASE
            WHEN (${homeScore})::int+(${awayScore})::int>=4 AND abs((${homeScore})::int-(${awayScore})::int)<=1 THEN 4
            WHEN (${homeScore})::int+(${awayScore})::int>=2 AND abs((${homeScore})::int-(${awayScore})::int)<=1 THEN 2
            WHEN (${homeScore})::int+(${awayScore})::int=0 THEN -2
            ELSE 0
          END
      ) ELSE 0 END
  )`;
  const tableRow = (alias) => `jsonb_build_object('id',${alias}.team_id,'name',${alias}.name,'imageUrl',${alias}.image_url,'leagueId',${alias}.league_id,
    'played',${alias}.played,'points',${alias}.points,'goalsFor',${alias}.goals_for,'goalsAgainst',${alias}.goals_against,
    'cleanSheets',${alias}.clean_sheets,'results',${alias}.results,'cumulative',${alias}.cumulative,
    'difference',${alias}.difference,'form',${alias}.form,'streak',${alias}.streak,'rank',${alias}.rank)`;
  const seasonRow = (alias, { paired = false } = {}) => `jsonb_build_object('playerId',${alias}.player_key,'name',${alias}.name,'imageUrl',${alias}.image_url,
    'team',${alias}.team,'teamId',${alias}.team_key,'date',${alias}.date,
    'lastId',${alias}.last_match_key||':'||${alias}.player_key,'apps',${alias}.apps,
    'minutes',${alias}.minutes,'goals',${paired ? `coalesce(${alias}.finishing_goals,${alias}.goals)` : `${alias}.goals`},'assists',${alias}.assists,'xg',${paired ? `coalesce(${alias}.finishing_xg,${alias}.xg)` : `${alias}.xg`},'xa',${alias}.xa,
    'xgMatches',${paired ? `coalesce(${alias}.finishing_count,${alias}.xg_matches)` : `${alias}.xg_matches`},'xaMatches',${alias}.xa_matches,'gradeMinutes',${alias}.grade_minutes,'gradeCount',${alias}.grade_count,'grade',${alias}.grade)`;
  const leaders = (key) => {
    const [, predicate, order, limit] = BOARDS.find(([name]) => name === key);
    const paired = key === "clinical" || key === "wasteful";
    return `(SELECT coalesce(jsonb_agg(${seasonRow("p", { paired })} ORDER BY ${order}),'[]'::jsonb)
    FROM (SELECT * FROM season_rows WHERE ${predicate} ORDER BY ${order} LIMIT ${limit}) p)`;
  };
  const sql = `/*vega:v2:home*/
WITH publication AS MATERIALIZED (${publication}),
lists AS MATERIALIZED (${LISTS}),
rules AS MATERIALIZED (SELECT * FROM api.home_rules_v1),
rules2 AS MATERIALIZED (SELECT * FROM api.home_rules_v2),
scope_editions AS MATERIALIZED (
 SELECT ek.competition_season_id,ek.league_id
 FROM api.edition_keys ek
 WHERE ek.season_id=${season}::smallint AND ek.competition_season_id=ANY(${ids}::int[])
),
scoped_competitions AS MATERIALIZED (
 SELECT c.* FROM api.competitions c
 WHERE c.id=ANY(ARRAY(SELECT DISTINCT se.league_id FROM scope_editions se))
),${filters.archive ? "" : `
prestige_scope AS MATERIALIZED (
 SELECT EXISTS(SELECT 1 FROM scope_editions se WHERE se.league_id=ANY(${topFive}||${uefa})) has_prestige
),`}
last_finished AS (
 SELECT m.kickoff FROM api.season_finished_matches m
 WHERE ${inScope("m")}${fence} AND m.kickoff<=${instant}
 ORDER BY m.kickoff DESC,m.match_id LIMIT 1
), period AS MATERIALIZED (
 SELECT p.* FROM api.home_period(${instant},(SELECT kickoff FROM last_finished),${filters.archive},${LATEST_WEEK_LOOKBACK_DAYS}) p
), window_bounds AS MATERIALIZED (
 SELECT p.start_day-2 period_from,least(p.end_day,p.as_of_day)+2 period_to,
 ${parisToday(instant)}-1 upcoming_from,${parisToday(instant)}+r.upcoming_days+2 upcoming_to,
 ${parisToday(instant)}-r2.billboard_days_before-1 billboard_from,${parisToday(instant)}+r2.billboard_days_after+1 billboard_to,
 least(${parisToday(instant)}-1,${parisToday(instant)}-r2.billboard_days_before-1) live_from,
 greatest(${parisToday(instant)}+r.upcoming_days+2,${parisToday(instant)}+r2.billboard_days_after+1) live_to
 FROM period p CROSS JOIN rules r CROSS JOIN rules2 r2
), window_raw AS MATERIALIZED (
 SELECT m.match_id,m.season_id,m.competition_season_id,m.day,m.kickoff_at,m.status,m.home_internal_id,m.away_internal_id,m.score_home,m.score_away
 FROM api.home_match_dates m
 WHERE ${inScope("m")}${fence} AND (SELECT period_from FROM window_bounds) IS NOT NULL
 AND m.status='finished'
 AND coalesce(m.day,(m.kickoff_at AT TIME ZONE 'UTC')::date) BETWEEN (SELECT period_from FROM window_bounds) AND (SELECT period_to FROM window_bounds)
 UNION
 SELECT m.match_id,m.season_id,m.competition_season_id,m.day,m.kickoff_at,m.status,m.home_internal_id,m.away_internal_id,m.score_home,m.score_away
 FROM api.home_match_dates m
 WHERE ${inScope("m")}${fence} AND m.status IN ${SHOWN}
 AND coalesce(m.day,(m.kickoff_at AT TIME ZONE 'UTC')::date) BETWEEN (SELECT live_from FROM window_bounds) AND (SELECT live_to FROM window_bounds)
 AND (
  (m.status='not_started' AND coalesce(m.day,(m.kickoff_at AT TIME ZONE 'UTC')::date) BETWEEN (SELECT upcoming_from FROM window_bounds) AND (SELECT upcoming_to FROM window_bounds))
  OR coalesce(m.day,(m.kickoff_at AT TIME ZONE 'UTC')::date) BETWEEN (SELECT billboard_from FROM window_bounds) AND (SELECT billboard_to FROM window_bounds)
 )
), featured_club_keys AS MATERIALIZED (
 SELECT k.team_internal_id,k.team_id FROM (
  SELECT api.internal_id('team',c) team_internal_id,c team_id FROM unnest((SELECT clubs FROM lists)) c
 ) k WHERE k.team_internal_id IS NOT NULL AND api.public_id('team',k.team_internal_id)=k.team_id
), window_team_names AS MATERIALIZED (
 SELECT tn.team_internal_id,coalesce(tn.name,'') name FROM api.home_team_names tn
 WHERE tn.team_internal_id=ANY(ARRAY(
  SELECT home_internal_id FROM window_raw WHERE home_internal_id IS NOT NULL
   AND (status<>'finished' OR coalesce(day,(kickoff_at AT TIME ZONE 'UTC')::date) BETWEEN (SELECT billboard_from FROM window_bounds) AND (SELECT billboard_to FROM window_bounds))
  UNION
  SELECT away_internal_id FROM window_raw WHERE away_internal_id IS NOT NULL
   AND (status<>'finished' OR coalesce(day,(kickoff_at AT TIME ZONE 'UTC')::date) BETWEEN (SELECT billboard_from FROM window_bounds) AND (SELECT billboard_to FROM window_bounds))
 ))
), window_meta AS MATERIALIZED (
 SELECT m.*,se.league_id,m.kickoff_at explicit_time,coalesce(m.kickoff_at,(m.day+time '12:00') AT TIME ZONE 'UTC') kickoff,
 coalesce((m.kickoff_at AT TIME ZONE 'Europe/Paris')::date,m.day) local_day,
 fch.team_id home_club_id,fca.team_id away_club_id,coalesce(hn.name,'') home_name,coalesce(an.name,'') away_name
 FROM window_raw m
 JOIN scope_editions se ON se.competition_season_id=m.competition_season_id
 LEFT JOIN featured_club_keys fch ON fch.team_internal_id=m.home_internal_id
 LEFT JOIN featured_club_keys fca ON fca.team_internal_id=m.away_internal_id
 LEFT JOIN window_team_names hn ON hn.team_internal_id=m.home_internal_id
 LEFT JOIN window_team_names an ON an.team_internal_id=m.away_internal_id
), next_change_kickoffs AS (
 SELECT coalesce(m.kickoff_at,(m.day+time '12:00') AT TIME ZONE 'UTC') kickoff
 FROM api.home_match_dates m
 WHERE ${inScope("m")}${fence}
 AND coalesce(m.day,(m.kickoff_at AT TIME ZONE 'UTC')::date) BETWEEN ${parisToday(instant)}-2 AND ${parisToday(instant)}+greatest(10,(SELECT upcoming_days FROM rules)+2)
),
dirty AS MATERIALIZED (
 SELECT d.competition_season_id FROM api.dirty_editions d
 JOIN scope_editions se ON se.competition_season_id=d.competition_season_id
 WHERE se.league_id=ANY(${simpleLeagues}) OR se.league_id=ANY(${uefa})
), clean_ranked AS (
 SELECT e.league_id,e.internal_team_id team_internal_id,e.team_id,e.name,e.image_url,e.scheduled,e.played,e.points,e.goals_for,e.goals_against,
 e.clean_sheets,e.streak,e.results,e.cumulative,e.difference,e.form,
 row_number() OVER(PARTITION BY e.league_id ORDER BY e.points DESC,e.difference DESC,e.goals_for DESC,${normalizedSql("e.name")},e.name COLLATE "C",e.team_id)::int rank
 FROM api.edition_table_form e
 WHERE ${seasonPin("e")}
 AND e.competition_season_id=ANY(ARRAY(
  SELECT se.competition_season_id FROM scope_editions se
  WHERE (se.league_id=ANY(${simpleLeagues}) OR se.league_id=ANY(${uefa}))
  AND NOT EXISTS(SELECT 1 FROM dirty d WHERE d.competition_season_id=se.competition_season_id)
 ))${fence}
), league_sides AS MATERIALIZED (
 SELECT f.match_id,f.league_id,f.day,coalesce(f.kickoff_at,(f.day+time '12:00') AT TIME ZONE 'UTC') kickoff,
 s.team_internal_id,s.gf,s.ga,
 (f.status='finished' AND ${scoreSql("f.score_home")} AND ${scoreSql("f.score_away")}) scored
 FROM api.home_window_matches f CROSS JOIN LATERAL (VALUES(f.home_internal_id,f.score_home,f.score_away),
 (f.away_internal_id,f.score_away,f.score_home)) s(team_internal_id,gf,ga)
 WHERE ${seasonPin("f")} AND f.competition_season_id=ANY(ARRAY(SELECT competition_season_id FROM dirty))${fence}
 AND (f.league_id=ANY(${simpleLeagues}) OR ${leaguePhase("f")}) AND f.home_internal_id IS NOT NULL AND f.away_internal_id IS NOT NULL AND f.home_internal_id<>f.away_internal_id
), league_teams AS (
 SELECT league_id,team_internal_id,count(*)::int scheduled FROM league_sides GROUP BY league_id,team_internal_id
), game_points AS (
 SELECT s.*,CASE WHEN gf>ga THEN 3 WHEN gf=ga THEN 1 ELSE 0 END points,
 CASE WHEN gf>ga THEN 'W' WHEN gf=ga THEN 'D' ELSE 'L' END outcome,
 row_number() OVER(PARTITION BY s.league_id,s.team_internal_id ORDER BY s.kickoff NULLS LAST,mk.public_id) game_number
 FROM league_sides s JOIN api.match_keys mk ON mk.match_id=s.match_id WHERE s.scored
), game_history AS (
 SELECT g.*,sum(points) OVER(PARTITION BY league_id,team_internal_id ORDER BY game_number) cumulative FROM game_points g
), league_records AS (
 SELECT league_id,team_internal_id,count(*)::int played,sum(points)::int points,sum(gf)::int goals_for,sum(ga)::int goals_against,
 count(*) FILTER(WHERE ga=0)::int clean_sheets,array_agg(outcome ORDER BY game_number) results,
 array_agg(cumulative ORDER BY game_number) cumulative,
 (count(*)-coalesce(max(game_number) FILTER(WHERE outcome<>'W'),0))::int streak
 FROM game_history GROUP BY league_id,team_internal_id
), league_rows AS (
 SELECT t.league_id,t.team_internal_id,tp.team_id,tp.name,tp.image_url,t.scheduled,coalesce(r.played,0) played,coalesce(r.points,0) points,coalesce(r.goals_for,0) goals_for,
 coalesce(r.goals_against,0) goals_against,coalesce(r.clean_sheets,0) clean_sheets,coalesce(r.streak,0) streak,
 coalesce(r.results,ARRAY[]::text[]) results,coalesce(r.cumulative,ARRAY[]::bigint[]) cumulative,
 coalesce(r.goals_for-r.goals_against,0) difference,coalesce(r.results[greatest(1,r.played-4):r.played],ARRAY[]::text[]) form
 FROM league_teams t JOIN api.home_team_profiles tp ON tp.team_internal_id=t.team_internal_id
 LEFT JOIN league_records r ON r.league_id=t.league_id AND r.team_internal_id=t.team_internal_id
), dirty_ranked AS (
 SELECT r.league_id,r.team_internal_id,r.team_id,r.name,r.image_url,r.scheduled,r.played,r.points,r.goals_for,r.goals_against,
 r.clean_sheets,r.streak,r.results,r.cumulative,r.difference,r.form,
 row_number() OVER(PARTITION BY r.league_id ORDER BY r.points DESC,r.difference DESC,r.goals_for DESC,${normalizedSql("r.name")},r.name COLLATE "C",r.team_id)::int rank
 FROM league_rows r
), ranked AS MATERIALIZED (
 SELECT league_id,team_internal_id,team_id,name,image_url,scheduled,played,points,goals_for,goals_against,clean_sheets,streak,results,cumulative,difference,form,rank FROM clean_ranked
 UNION ALL
 SELECT league_id,team_internal_id,team_id,name,image_url,scheduled,played,points,goals_for,goals_against,clean_sheets,streak,results,cumulative,difference,form,rank FROM dirty_ranked
), ranks AS MATERIALIZED (
 SELECT DISTINCT ON(team_id) * FROM ranked WHERE ${notCup()} ORDER BY team_id,league_id
), streak AS MATERIALIZED (
 SELECT * FROM ranked WHERE streak>=3 AND ${notCup()} ORDER BY streak DESC,rank,league_id LIMIT 1
), table_totals AS MATERIALIZED (
 -- Real schedule length when non-double-round-robin leagues (e.g. Scotland 38, MLS 34) publish their full
 -- calendar; otherwise (team_count - 1) * 2 for leagues and max(scheduled) for UEFA league phases.
 SELECT league_id,count(*)::int team_count,max(played) played,
 (CASE WHEN ${notCup()} THEN
   CASE WHEN max(scheduled)>greatest(0,(count(*)-1)*2) OR max(scheduled)>=24 THEN max(scheduled)
        ELSE greatest(0,(count(*)-1)*2) END
  ELSE max(scheduled) END)::int games FROM ranked GROUP BY league_id
), displayed_tables AS (
 SELECT t.* FROM table_totals t LEFT JOIN scoped_competitions c ON c.id=t.league_id
 WHERE t.played>0 AND t.team_count>=4 ORDER BY ${tableOrder("t")} LIMIT 10
), weekly AS MATERIALIZED (
 SELECT m.match_id,m.season_id,m.competition_season_id,m.league_id,m.day,m.kickoff_at,m.kickoff,m.local_day,
 m.home_club_id,m.away_club_id,
 m.score_home home_score,m.score_away away_score,
 ${weight("m", "home_club_id", "away_club_id")} editorial_weight,
 ${showcaseScoreSql("m.league_id", "m.home_club_id", "m.away_club_id", "m.score_home", "m.score_away")} base_showcase_weight
 FROM window_meta m CROSS JOIN period p CROSS JOIN lists l LEFT JOIN ranks rh ON rh.team_internal_id=m.home_internal_id LEFT JOIN ranks ra ON ra.team_internal_id=m.away_internal_id
 WHERE m.status='finished' AND ${scoreSql("m.score_home")} AND ${scoreSql("m.score_away")}
 AND m.local_day BETWEEN p.start_day AND p.end_day AND m.local_day<=p.as_of_day
 AND (m.explicit_time IS NULL OR m.explicit_time<=${instant})
), ticker_cand AS (
 SELECT w.*,dense_rank() OVER(ORDER BY local_day DESC) day_number,
 rank() OVER(PARTITION BY local_day ORDER BY editorial_weight DESC,kickoff DESC) daily_rank FROM weekly w
), ticker_ordered AS (
 SELECT c.*,api.public_id('match',c.match_id) id,
 row_number() OVER(PARTITION BY c.local_day ORDER BY c.editorial_weight DESC,c.kickoff DESC,api.public_id('match',c.match_id)) daily_number
 FROM ticker_cand c WHERE c.day_number<=4 AND c.daily_rank<=8
), results AS MATERIALIZED (
 SELECT * FROM ticker_ordered WHERE daily_number<=8
),${filters.archive ? ` featured AS MATERIALIZED (
 SELECT w.season_id,w.match_id,api.public_id('match',w.match_id) id,
 w.base_showcase_weight+coalesce(sh.has_shots,0) showcase_weight
 FROM (
  SELECT w.season_id,w.match_id,w.base_showcase_weight,w.kickoff
  FROM weekly w
  WHERE w.base_showcase_weight>=(SELECT max(base_showcase_weight) FROM weekly)-1
 ) w
 LEFT JOIN LATERAL (SELECT 1 AS has_shots FROM api.match_shots sh WHERE ${seasonPin("sh")} AND sh.match_id=w.match_id LIMIT 1) sh ON true
 ORDER BY showcase_weight DESC,w.kickoff DESC,api.public_id('match',w.match_id) LIMIT 1
), biggest_win AS MATERIALIZED (
 SELECT b.season_id,b.match_id,api.public_id('match',b.match_id) id,b.margin,b.goals FROM (
  SELECT w.season_id,w.match_id,abs(home_score-away_score) margin,home_score+away_score goals,
  rank() OVER(ORDER BY abs(home_score-away_score) DESC,home_score+away_score DESC,kickoff DESC) rk
  FROM weekly w WHERE abs(home_score-away_score)>=3
 ) b WHERE b.rk=1 ORDER BY api.public_id('match',b.match_id) LIMIT 1
)` : ` featured_curr_worth AS MATERIALIZED (
 -- LATERAL LIMIT 1 over top-20 ordered prestige candidates prevents PostgreSQL from decorrelating
 -- EXISTS(api.match_shots) into a full-partition Hash Semi Join on core.shots.
 SELECT c.season_id,c.match_id,api.public_id('match',c.match_id) id
 FROM (
  SELECT w.season_id,w.match_id,w.base_showcase_weight,w.kickoff
  FROM weekly w
  WHERE (NOT (SELECT has_prestige FROM prestige_scope) OR w.league_id=ANY(${topFive}||${uefa}) OR w.home_club_id IS NOT NULL OR w.away_club_id IS NOT NULL)
  ORDER BY w.base_showcase_weight DESC,w.kickoff DESC,w.match_id
  LIMIT 20
 ) c
 JOIN LATERAL (SELECT 1 FROM api.match_shots sh WHERE ${seasonPin("sh")} AND sh.match_id=c.match_id LIMIT 1) sh ON true
 ORDER BY c.base_showcase_weight DESC,c.kickoff DESC,c.match_id LIMIT 1
), featured_curr_raw AS MATERIALIZED (
 -- LATERAL LIMIT 1 prevents PostgreSQL from decorrelating EXISTS(api.match_shots) into a full-partition
 -- core.shots scan when featured_curr_worth is empty (e.g. Mondays before current-week prestige matches).
 SELECT w.season_id,w.match_id,api.public_id('match',w.match_id) id,
 w.base_showcase_weight+coalesce(sh.has_shots,0) showcase_weight
 FROM (
  SELECT w.season_id,w.match_id,w.base_showcase_weight,w.kickoff
  FROM weekly w
  WHERE NOT EXISTS(SELECT 1 FROM featured_curr_worth)
  AND w.base_showcase_weight>=(SELECT max(base_showcase_weight) FROM weekly)-1
 ) w
 LEFT JOIN LATERAL (SELECT 1 AS has_shots FROM api.match_shots sh WHERE ${seasonPin("sh")} AND sh.match_id=w.match_id LIMIT 1) sh ON true
 ORDER BY showcase_weight DESC,w.kickoff DESC,api.public_id('match',w.match_id) LIMIT 1
)`}, finishing_stats AS MATERIALIZED (
 -- Paired goals & xG support (128): lean IOS directly on agg.player_list_editions (218).
 SELECT e.player_id,sum(e.finishing_goals)::float8 finishing_goals,sum(e.finishing_xg)::float8 finishing_xg,
 sum(e.finishing_count)::int finishing_count
 FROM api.home_finishing_stats e
 WHERE ${seasonPin("e")} AND e.competition_season_id=ANY(${ids}::int[])
 GROUP BY e.player_id
), season_players AS (
 SELECT s.player_id,sum(s.appearances)::int apps,sum(s.minutes) minutes,sum(s.goals) goals,sum(s.assists) assists,
 CASE WHEN sum(s.xg_matches)=sum(s.appearances) THEN sum(s.xg) END xg,
 CASE WHEN sum(s.xa_matches)=sum(s.appearances) THEN sum(s.xa) END xa,
 sum(s.xg_matches)::int xg_matches,sum(s.xa_matches)::int xa_matches
 FROM api.home_season_players s
 WHERE ${seasonPin("s")} AND s.competition_season_id=ANY(${ids}::int[]) AND s.appearances>0
 GROUP BY s.player_id
), season_stats AS MATERIALIZED (
 -- The season's totals from agg.player_season_stats (api.home_season_players, 046), summed
 -- over the scope's editions without upfront player_grade_editions Hash Left Join (GH374-5).
 SELECT sp.player_id,sp.apps,sp.minutes,sp.goals,sp.assists,sp.xg,sp.xa,sp.xg_matches,sp.xa_matches,
 coalesce(fs.finishing_goals,CASE WHEN sp.xg_matches=sp.apps THEN sp.goals::float8 END) finishing_goals,
 coalesce(fs.finishing_xg,CASE WHEN sp.xg_matches=sp.apps THEN sp.xg::float8 END) finishing_xg,
 coalesce(fs.finishing_count,CASE WHEN sp.xg_matches=sp.apps THEN sp.xg_matches ELSE 0 END)::int finishing_count
 FROM season_players sp
 LEFT JOIN finishing_stats fs ON fs.player_id=sp.player_id
), grade_minimum AS (SELECT greatest(450,round(coalesce(max(minutes),0)*0.4)) graded_min FROM season_stats),
grade_leaders AS (
 SELECT e.player_id FROM api.player_grade_editions e WHERE ${seasonPin("e")} AND e.competition_season_id=ANY(${ids}::int[])
 GROUP BY e.player_id
 HAVING sum(e.grade_minutes)>=(SELECT graded_min FROM grade_minimum)
 AND EXISTS(SELECT 1 FROM season_stats sp WHERE sp.player_id=e.player_id)
 ORDER BY (100/(1+power(10,-(sum(e.grade_zm)/sum(e.grade_minutes))/4.0))) DESC,e.player_id LIMIT 10
), week_apps AS MATERIALIZED (
 -- Covering Index-Only Scan on agg.player_match_grades (api.home_weekly_grades + player_match_grades_home_week, 201):
 -- avoids wide core.player_match_stats heap lookups across all weekly appearances; goals & names join only on shortlist.
 SELECT g.season_id,g.match_id,g.player_id,w.league_id,w.day,w.kickoff_at,g.grade_z
 FROM api.home_weekly_grades g JOIN weekly w ON w.season_id=g.season_id AND w.match_id=g.match_id
 WHERE ${seasonPin("g")} AND g.match_id=ANY(ARRAY(SELECT match_id FROM weekly))
), weekly_performances AS (
 SELECT DISTINCT ON(a.player_id) a.* FROM week_apps a
 ORDER BY a.player_id,a.grade_z DESC,a.league_id,a.day NULLS LAST,a.kickoff_at NULLS LAST,a.match_id
), weekly_shortlist AS MATERIALIZED (
 SELECT r.season_id,r.match_id,r.player_id,api.public_id('match',r.match_id) match_key,r.league_id,r.day,r.kickoff_at,r.grade_z,coalesce(ga.goals,0) goals,pn.name
 FROM (
  SELECT w.*,
  rank() OVER(ORDER BY (w.league_id=ANY(${topFive}||${uefa})) DESC,w.grade_z DESC) potw_rank,
  rank() OVER(ORDER BY w.grade_z DESC) other_rank
  FROM weekly_performances w
 ) r
 JOIN api.home_graded_appearances ga ON ga.season_id=r.season_id AND ga.match_id=r.match_id AND ga.player_id=r.player_id AND ga.minutes>=60
 JOIN api.home_player_names pn ON pn.player_id=r.player_id
 WHERE r.potw_rank=1 OR r.other_rank<=10
),${filters.archive ? ` potw AS MATERIALIZED (
 SELECT * FROM weekly_shortlist ORDER BY (league_id=ANY(${topFive}||${uefa})) DESC,grade_z DESC,goals DESC,${normalizedSql("name")},name COLLATE "C",league_id,day NULLS LAST,kickoff_at NULLS LAST,match_id,player_id LIMIT 1
), other_performances AS MATERIALIZED (
 SELECT * FROM weekly_shortlist WHERE player_id IS DISTINCT FROM (SELECT player_id FROM potw)
 ORDER BY grade_z DESC,goals DESC,${normalizedSql("name")},name COLLATE "C",league_id,day NULLS LAST,kickoff_at NULLS LAST,match_id,player_id LIMIT 9
)` : ` potw_curr_raw AS MATERIALIZED (
 SELECT * FROM weekly_shortlist ORDER BY (league_id=ANY(${topFive}||${uefa})) DESC,grade_z DESC,goals DESC,${normalizedSql("name")},name COLLATE "C",league_id,day NULLS LAST,kickoff_at NULLS LAST,match_id,player_id LIMIT 1
), potw_curr_worth AS MATERIALIZED (
 SELECT * FROM potw_curr_raw p
 WHERE p.grade_z>=${WORTH_SHOWING_GRADE_Z}
 AND (NOT (SELECT has_prestige FROM prestige_scope) OR p.league_id=ANY(${topFive}||${uefa}))
), prev_need AS MATERIALIZED (
 SELECT (NOT EXISTS(SELECT 1 FROM featured_curr_worth)) need_featured,
        (NOT EXISTS(SELECT 1 FROM potw_curr_worth)) need_potw
), prev_last_prestige AS MATERIALIZED (
 SELECT m.kickoff
 FROM prev_need pn
 CROSS JOIN prestige_scope ps
 CROSS JOIN period p
 JOIN LATERAL (
  SELECT m.kickoff FROM api.season_finished_matches m
  WHERE ${seasonPin("m")}${fence}
  AND m.competition_season_id=ANY(ARRAY(SELECT se.competition_season_id FROM scope_editions se WHERE se.league_id=ANY(${topFive}||${uefa})))
  AND m.kickoff<(p.start_day::timestamp AT TIME ZONE 'Europe/Paris')
  ORDER BY m.kickoff DESC,m.match_id LIMIT 1
 ) m ON true
 WHERE (pn.need_featured OR pn.need_potw) AND ps.has_prestige AND p.start_day IS NOT NULL
), prev_last_any AS MATERIALIZED (
 SELECT m.kickoff
 FROM prev_need pn
 CROSS JOIN period p
 JOIN LATERAL (
  SELECT m.kickoff FROM api.season_finished_matches m
  WHERE ${inScope("m")}${fence}
  AND m.kickoff<(p.start_day::timestamp AT TIME ZONE 'Europe/Paris')
  ORDER BY m.kickoff DESC,m.match_id LIMIT 1
 ) m ON true
 WHERE (pn.need_featured OR pn.need_potw) AND p.start_day IS NOT NULL
 AND NOT EXISTS(SELECT 1 FROM prev_last_prestige)
), prev_last_finished AS MATERIALIZED (
 SELECT kickoff FROM prev_last_prestige
 UNION ALL
 SELECT kickoff FROM prev_last_any
), prev_period AS MATERIALIZED (
 SELECT date_trunc('week',f.kickoff AT TIME ZONE 'Europe/Paris')::date start_day,
        date_trunc('week',f.kickoff AT TIME ZONE 'Europe/Paris')::date+6 end_day
 FROM prev_last_finished f
), prev_editions AS MATERIALIZED (
 -- When a prestige scope falls back to the previous week (e.g. Monday morning on leagues=all),
 -- restrict prev_window_raw to Top 7 + UEFA (~10 editions) instead of all 115+ editions.
 SELECT se.competition_season_id FROM scope_editions se
 WHERE EXISTS(SELECT 1 FROM prev_last_prestige) AND se.league_id=ANY(${topSeven}||${uefa})
 UNION ALL
 SELECT se.competition_season_id FROM scope_editions se
 WHERE NOT EXISTS(SELECT 1 FROM prev_last_prestige) AND EXISTS(SELECT 1 FROM prev_last_any)
), prev_window_raw AS MATERIALIZED (
 SELECT m.match_id,m.season_id,m.competition_season_id,m.day,m.kickoff_at,m.status,m.home_internal_id,m.away_internal_id,m.score_home,m.score_away
 FROM prev_period p
 JOIN api.home_match_dates m ON ${seasonPin("m")}${fence}
  AND m.competition_season_id=ANY(ARRAY(SELECT competition_season_id FROM prev_editions))
  AND m.status='finished'
  AND coalesce(m.day,(m.kickoff_at AT TIME ZONE 'UTC')::date) BETWEEN p.start_day-2 AND p.end_day+2
), prev_weekly AS MATERIALIZED (
 SELECT m.match_id,m.season_id,m.competition_season_id,se.league_id,m.day,m.kickoff_at,
 coalesce(m.kickoff_at,(m.day+time '12:00') AT TIME ZONE 'UTC') kickoff,
 coalesce((m.kickoff_at AT TIME ZONE 'Europe/Paris')::date,m.day) local_day,
 fch.team_id home_club_id,fca.team_id away_club_id,
 m.score_home home_score,m.score_away away_score,
 ${showcaseScoreSql("se.league_id", "fch.team_id", "fca.team_id", "m.score_home", "m.score_away")} base_showcase_weight
 FROM prev_window_raw m
 JOIN scope_editions se ON se.competition_season_id=m.competition_season_id
 CROSS JOIN prev_period p CROSS JOIN lists l
 LEFT JOIN featured_club_keys fch ON fch.team_internal_id=m.home_internal_id
 LEFT JOIN featured_club_keys fca ON fca.team_internal_id=m.away_internal_id
 LEFT JOIN ranks rh ON rh.team_internal_id=m.home_internal_id
 LEFT JOIN ranks ra ON ra.team_internal_id=m.away_internal_id
 WHERE ${scoreSql("m.score_home")} AND ${scoreSql("m.score_away")}
 AND coalesce((m.kickoff_at AT TIME ZONE 'Europe/Paris')::date,m.day) BETWEEN p.start_day AND p.end_day
 AND (m.kickoff_at IS NULL OR m.kickoff_at<=${instant})
), prev_featured_worth AS MATERIALIZED (
 SELECT c.season_id,c.match_id,api.public_id('match',c.match_id) id
 FROM (
  SELECT w.season_id,w.match_id,w.base_showcase_weight,w.kickoff
  FROM prev_weekly w
  WHERE (SELECT need_featured FROM prev_need)
  AND (NOT (SELECT has_prestige FROM prestige_scope) OR w.league_id=ANY(${topFive}||${uefa}) OR w.home_club_id IS NOT NULL OR w.away_club_id IS NOT NULL)
  ORDER BY w.base_showcase_weight DESC,w.kickoff DESC,w.match_id
  LIMIT 20
 ) c
 JOIN LATERAL (SELECT 1 FROM api.match_shots sh WHERE ${seasonPin("sh")} AND sh.match_id=c.match_id LIMIT 1) sh ON true
 ORDER BY c.base_showcase_weight DESC,c.kickoff DESC,c.match_id LIMIT 1
), prev_featured_raw AS MATERIALIZED (
 SELECT w.season_id,w.match_id,api.public_id('match',w.match_id) id
 FROM prev_weekly w
 WHERE (SELECT need_featured FROM prev_need)
 AND NOT EXISTS(SELECT 1 FROM prev_featured_worth)
 AND NOT EXISTS(SELECT 1 FROM featured_curr_raw)
 ORDER BY w.base_showcase_weight DESC,w.kickoff DESC,w.match_id LIMIT 1
), prev_featured AS MATERIALIZED (
 SELECT season_id,match_id,id FROM prev_featured_worth
 UNION ALL
 SELECT season_id,match_id,id FROM prev_featured_raw
), featured AS MATERIALIZED (
 SELECT season_id,match_id,id FROM featured_curr_worth
 UNION ALL
 SELECT season_id,match_id,id FROM prev_featured
  WHERE NOT EXISTS(SELECT 1 FROM featured_curr_worth)
 UNION ALL
 SELECT season_id,match_id,id FROM featured_curr_raw
  WHERE NOT EXISTS(SELECT 1 FROM featured_curr_worth) AND NOT EXISTS(SELECT 1 FROM prev_featured)
), biggest_win_curr AS MATERIALIZED (
 SELECT b.season_id,b.match_id,api.public_id('match',b.match_id) id,b.margin,b.goals FROM (
  SELECT w.season_id,w.match_id,abs(home_score-away_score) margin,home_score+away_score goals,
  rank() OVER(ORDER BY abs(home_score-away_score) DESC,home_score+away_score DESC,kickoff DESC) rk
  FROM weekly w WHERE abs(home_score-away_score)>=3
 ) b WHERE b.rk=1 ORDER BY api.public_id('match',b.match_id) LIMIT 1
), biggest_win_prev AS MATERIALIZED (
 SELECT b.season_id,b.match_id,api.public_id('match',b.match_id) id,b.margin,b.goals FROM (
  SELECT w.season_id,w.match_id,abs(home_score-away_score) margin,home_score+away_score goals,
  rank() OVER(ORDER BY abs(home_score-away_score) DESC,home_score+away_score DESC,kickoff DESC) rk
  FROM prev_weekly w WHERE abs(home_score-away_score)>=3
 ) b WHERE NOT EXISTS(SELECT 1 FROM biggest_win_curr)
  AND NOT EXISTS(SELECT 1 FROM featured_curr_worth) AND EXISTS(SELECT 1 FROM prev_featured) AND b.rk=1
 ORDER BY api.public_id('match',b.match_id) LIMIT 1
), biggest_win AS MATERIALIZED (
 SELECT * FROM biggest_win_curr UNION ALL SELECT * FROM biggest_win_prev
), prev_week_apps AS MATERIALIZED (
 SELECT g.season_id,g.match_id,g.player_id,w.league_id,w.day,w.kickoff_at,g.grade_z
 FROM prev_need pn
 JOIN prev_weekly w ON pn.need_potw
 JOIN api.home_weekly_grades g ON ${seasonPin("g")} AND g.season_id=w.season_id AND g.match_id=w.match_id
 WHERE g.match_id=ANY(ARRAY(SELECT match_id FROM prev_weekly WHERE (SELECT need_potw FROM prev_need)))
), prev_weekly_performances AS (
 SELECT DISTINCT ON(a.player_id) a.* FROM prev_week_apps a
 ORDER BY a.player_id,a.grade_z DESC,a.league_id,a.day NULLS LAST,a.kickoff_at NULLS LAST,a.match_id
), prev_weekly_shortlist AS MATERIALIZED (
 SELECT r.season_id,r.match_id,r.player_id,api.public_id('match',r.match_id) match_key,r.league_id,r.day,r.kickoff_at,r.grade_z,coalesce(ga.goals,0) goals,pn.name
 FROM (
  SELECT w.*,
  rank() OVER(ORDER BY (w.league_id=ANY(${topFive}||${uefa})) DESC,w.grade_z DESC) potw_rank,
  rank() OVER(ORDER BY w.grade_z DESC) other_rank
  FROM prev_weekly_performances w
 ) r
 JOIN api.home_graded_appearances ga ON ga.season_id=r.season_id AND ga.match_id=r.match_id AND ga.player_id=r.player_id AND ga.minutes>=60
 JOIN api.home_player_names pn ON pn.player_id=r.player_id
 WHERE r.potw_rank=1 OR r.other_rank<=10
), prev_potw AS MATERIALIZED (
 SELECT * FROM prev_weekly_shortlist
 ORDER BY (league_id=ANY(${topFive}||${uefa})) DESC,grade_z DESC,goals DESC,${normalizedSql("name")},name COLLATE "C",league_id,day NULLS LAST,kickoff_at NULLS LAST,match_id,player_id LIMIT 1
), use_prev_potw AS MATERIALIZED (
 SELECT EXISTS(
  SELECT 1 FROM prev_potw pp
  WHERE NOT EXISTS(SELECT 1 FROM potw_curr_worth)
  AND (NOT EXISTS(SELECT 1 FROM potw_curr_raw)
   OR (pp.grade_z>=${WORTH_SHOWING_GRADE_Z} AND (NOT (SELECT has_prestige FROM prestige_scope) OR pp.league_id=ANY(${topFive}||${uefa})))
   OR pp.grade_z>coalesce((SELECT grade_z FROM potw_curr_raw),-1e9))
 ) active
), potw AS MATERIALIZED (
 SELECT * FROM potw_curr_worth
 UNION ALL
 SELECT * FROM prev_potw WHERE (SELECT active FROM use_prev_potw)
 UNION ALL
 SELECT * FROM potw_curr_raw WHERE NOT EXISTS(SELECT 1 FROM potw_curr_worth) AND NOT (SELECT active FROM use_prev_potw)
), other_performances AS MATERIALIZED (
 SELECT * FROM (
  SELECT * FROM weekly_shortlist WHERE NOT (SELECT active FROM use_prev_potw)
  UNION ALL
  SELECT * FROM prev_weekly_shortlist WHERE (SELECT active FROM use_prev_potw)
 ) s WHERE s.player_id IS DISTINCT FROM (SELECT player_id FROM potw)
 ORDER BY s.grade_z DESC,s.goals DESC,${normalizedSql("s.name")},s.name COLLATE "C",s.league_id,s.day NULLS LAST,s.kickoff_at NULLS LAST,s.match_id,s.player_id LIMIT 9
)`}, best_featured AS MATERIALIZED (
 SELECT g.season_id,g.match_id,g.player_id,g.grade_z
 FROM api.home_weekly_grades g
 JOIN featured f ON f.season_id=g.season_id AND f.match_id=g.match_id
 JOIN api.home_graded_appearances ga ON ga.season_id=f.season_id AND ga.match_id=f.match_id AND ga.player_id=g.player_id AND ga.minutes>=60
 WHERE ${seasonPin("g")} AND g.match_id=(SELECT match_id FROM featured)
 AND ${seasonPin("ga")} AND ga.match_id=(SELECT match_id FROM featured)
 ORDER BY g.grade_z DESC,g.player_id LIMIT 1
), leader_ids AS MATERIALIZED (
 ${BOARDS.filter(([name]) => name !== "grade")
   .map(([, predicate, order, limit]) => `(SELECT player_id FROM season_stats WHERE ${predicate} ORDER BY ${order} LIMIT ${limit})`)
   .join(" UNION ")}
 UNION SELECT player_id FROM grade_leaders
 UNION SELECT player_id FROM potw
), leader_grades AS MATERIALIZED (
 SELECT e.player_id,sum(e.grade_minutes)::int grade_minutes,sum(e.grade_count)::int grade_count,sum(e.grade_zm) grade_zm
 FROM api.player_grade_editions e WHERE ${seasonPin("e")} AND e.competition_season_id=ANY(${ids}::int[]) AND e.player_id=ANY(ARRAY(SELECT player_id FROM leader_ids))
 GROUP BY e.player_id
), leader_raw AS MATERIALIZED (
 -- Covering Index-Only Scan on player_match_stats_player_season_played_cover (218): 0 wide heap fetches across ~1,600 leader matches.
 SELECT a.season_id,a.match_id,a.player_id,a.team_id
 FROM api.home_leader_matches a
 WHERE ${seasonPin("a")} AND a.player_id=ANY(ARRAY(SELECT player_id FROM leader_ids))
), leader_apps AS MATERIALIZED (
 -- Covering Index-Only Scan on matches_season_id_meta_cover (218) joined to materialized scope_editions.
 SELECT a.season_id,a.player_id,m.day AS date,m.kickoff_at,a.match_id,a.team_id,se.league_id
 FROM leader_raw a
 JOIN api.home_match_dates m ON m.season_id=a.season_id AND m.match_id=a.match_id
 JOIN scope_editions se ON se.competition_season_id=m.competition_season_id
 WHERE ${inScope("m")}${fence} AND m.match_id=ANY(ARRAY(SELECT DISTINCT match_id FROM leader_raw))
), recent_performances AS MATERIALIZED (
 SELECT r.*,row_number() OVER(ORDER BY r.date NULLS LAST,r.kickoff_at NULLS LAST,r.match_id) source_order FROM (
  SELECT a.season_id,a.match_id,a.player_id,ga.grade,a.date,a.kickoff_at
  FROM leader_apps a
  JOIN api.home_graded_appearances ga ON ga.season_id=a.season_id AND ga.match_id=a.match_id AND ga.player_id=a.player_id
  WHERE a.player_id=(SELECT player_id FROM potw) AND ${seasonPin("ga")} AND ga.player_id=(SELECT player_id FROM potw) AND ga.grade IS NOT NULL
  ORDER BY a.date DESC NULLS LAST,a.kickoff_at DESC NULLS LAST,a.match_id DESC LIMIT 6) r
), identities AS MATERIALIZED (
 -- Name, photo, latest club (a league match first) and last match, resolved once per shown player (~45 rows).
 SELECT l.player_id,pi.player_id player_key,pi.name,pi.image_url,last.date,last.match_id last_match_id,mk.public_id last_match_key,
 coalesce(club.team_id,last.team_id) team_id,ti.team_id team_key,ti.name team
 FROM leader_ids l
 JOIN api.player_identities pi ON pi.player_key=l.player_id
 CROSS JOIN LATERAL (SELECT x.date,x.match_id,x.team_id FROM leader_apps x WHERE x.player_id=l.player_id
  ORDER BY x.date DESC NULLS LAST,x.kickoff_at DESC NULLS LAST,x.match_id DESC LIMIT 1) last
 LEFT JOIN LATERAL (SELECT x.team_id FROM leader_apps x WHERE x.player_id=l.player_id AND NOT x.league_id=ANY(${uefa})
  ORDER BY x.date DESC NULLS LAST,x.kickoff_at DESC NULLS LAST,x.match_id DESC LIMIT 1) club ON true
 LEFT JOIN api.team_identities ti ON ti.team_key=coalesce(club.team_id,last.team_id)
 LEFT JOIN api.match_keys mk ON mk.match_id=last.match_id
), season_rows AS MATERIALIZED (
 SELECT p.*,g.grade_minutes,g.grade_count,
 CASE WHEN g.grade_minutes>0 THEN 100/(1+power(10,-(g.grade_zm/g.grade_minutes)/4.0)) END grade,
 i.player_key,i.name,i.image_url,i.team_id,i.team_key,i.team,i.date,i.last_match_id,i.last_match_key
 FROM season_stats p JOIN identities i USING(player_id) LEFT JOIN leader_grades g USING(player_id)
), selected_appearances AS MATERIALIZED (${appearanceJson(`SELECT season_id,match_id,player_id FROM potw UNION SELECT season_id,match_id,player_id FROM other_performances
   UNION SELECT season_id,match_id,player_id FROM best_featured UNION SELECT season_id,match_id,player_id FROM recent_performances`, seasonPin)}
), upcoming_candidates AS MATERIALIZED (
 -- The big matches of the next days in the scope, by editorial weight; the favourites'
 -- matches come from the personal read.
 SELECT f.match_id,f.season_id,f.league_id,f.kickoff,f.home_internal_id,f.away_internal_id,
 extract(epoch FROM f.kickoff)*1000 time_ms,(f.kickoff AT TIME ZONE 'Europe/Paris')::date upcoming_day,
 ${weight("f", "home_club_id", "away_club_id")} editorial_weight
 FROM window_meta f CROSS JOIN lists l LEFT JOIN ranks rh ON rh.team_internal_id=f.home_internal_id LEFT JOIN ranks ra ON ra.team_internal_id=f.away_internal_id
 WHERE f.status='not_started' AND f.kickoff>${instant}
 AND f.kickoff<=${instant}+make_interval(days=>(SELECT upcoming_days FROM rules))
 AND f.home_name<>'' AND f.away_name<>''
), upcoming_top AS (
 SELECT u.match_id FROM (
  SELECT u.match_id,u.editorial_weight,u.kickoff,rank() OVER(ORDER BY u.editorial_weight DESC,u.kickoff) rk
  FROM upcoming_candidates u
 ) u WHERE u.rk<=${UPCOMING_OFFERED}
 ORDER BY u.editorial_weight DESC,u.kickoff,api.public_id('match',u.match_id) LIMIT ${UPCOMING_OFFERED}
), streak_next_pick AS (
 SELECT u.match_id FROM upcoming_candidates u JOIN streak s ON s.team_internal_id IN(u.home_internal_id,u.away_internal_id)
 ORDER BY u.editorial_weight DESC,u.kickoff,api.public_id('match',u.match_id) LIMIT 1
), upcoming_picked AS MATERIALIZED (
 SELECT u.match_id,u.time_ms,u.upcoming_day,u.editorial_weight,(u.league_id=ANY(${uefa})) europe
 FROM upcoming_candidates u
 WHERE u.match_id IN (SELECT match_id FROM upcoming_top UNION SELECT match_id FROM streak_next_pick)
), billboard_window AS MATERIALIZED (
 -- « À l'affiche »: the scope's matches of yesterday to today + 3 (Paris days, api.home_rules_v2).
 SELECT f.match_id,f.season_id,f.kickoff,f.local_day
 FROM window_meta f CROSS JOIN rules2 r
 WHERE f.status IN ${SHOWN} AND f.local_day BETWEEN ${parisToday(instant)}-r.billboard_days_before AND ${parisToday(instant)}+r.billboard_days_after
 AND f.home_name<>'' AND f.away_name<>''
), importance AS MATERIALIZED (
 ${importanceSql(season, "SELECT match_id FROM billboard_window UNION SELECT match_id FROM upcoming_picked")}
), billboard_ranked AS (
 SELECT b.match_id,b.local_day,b.kickoff,i.weight importance,
 CASE WHEN i.home_win IS NOT NULL THEN jsonb_build_object('home_win',i.home_win,'draw',i.draw,'away_win',i.away_win) END forecast,
 rank() OVER(PARTITION BY b.local_day ORDER BY i.weight DESC NULLS LAST,b.kickoff) daily_rank
 FROM billboard_window b LEFT JOIN importance i ON i.match_id=b.match_id
), billboard_picked AS MATERIALIZED (
 SELECT * FROM (
  SELECT r.*,row_number() OVER(PARTITION BY r.local_day ORDER BY r.importance DESC NULLS LAST,r.kickoff,api.public_id('match',r.match_id)) daily_number
  FROM billboard_ranked r WHERE r.daily_rank<=(SELECT billboard_per_day FROM rules2)
 ) p WHERE p.daily_number<=(SELECT billboard_per_day FROM rules2)
), display_fixtures AS MATERIALIZED (
 -- Full api.fixtures join ONLY on the ~25-35 final displayed upcoming + billboard matches (GH374-5).
 SELECT f.*,f.kickoff_at explicit_time,coalesce(f.kickoff_at,(f.day+time '12:00') AT TIME ZONE 'UTC') kickoff,
 coalesce((f.kickoff_at AT TIME ZONE 'Europe/Paris')::date,f.day) local_day
 FROM api.fixtures f
 WHERE ${seasonPin("f")} AND f.match_id=ANY(ARRAY(SELECT match_id FROM upcoming_picked UNION SELECT match_id FROM billboard_picked))
), billboard AS MATERIALIZED (
 SELECT f.*,b.importance,extract(epoch FROM f.kickoff)*1000 time_ms,${liveForecastSql("f", "b.forecast")} forecast,b.daily_number
 FROM billboard_picked b JOIN display_fixtures f ON f.match_id=b.match_id
), upcoming AS MATERIALIZED (
 SELECT f.*,u.time_ms,u.upcoming_day,u.editorial_weight,u.europe,i.weight weight2,
 row_number() OVER(ORDER BY u.editorial_weight DESC,f.kickoff,f.id) highlight_order
 FROM upcoming_picked u JOIN display_fixtures f ON f.match_id=u.match_id LEFT JOIN importance i ON i.match_id=u.match_id
), defence_candidates AS (
 SELECT r.*,r.goals_against::float8/r.played per_game FROM ranked r WHERE played>=5 AND ${notCup("r.league_id")}
), distinct_defences AS (
 SELECT DISTINCT ON(team_id) * FROM defence_candidates ORDER BY team_id,per_game,clean_sheets DESC,league_id,rank
), defences AS (SELECT * FROM distinct_defences ORDER BY per_game,clean_sheets DESC,league_id,rank LIMIT 3),
champions_stages AS (
 SELECT btrim(regexp_replace(regexp_replace(${normalizedSql("m.round_name")},'[-–—]',' ','g'),'[[:space:]]+',' ','g')) stage,
 (m.status='finished') finished FROM api.home_match_meta m
 WHERE ${seasonPin("m")}${fence}
 AND m.competition_season_id=ANY(ARRAY(SELECT se.competition_season_id FROM scope_editions se WHERE se.league_id='l_0bfbkO'))
), record_keys AS MATERIALIZED (
 SELECT season_id,match_id FROM results UNION SELECT season_id,match_id FROM featured UNION SELECT season_id,match_id FROM biggest_win
 UNION SELECT season_id,match_id FROM potw UNION SELECT season_id,match_id FROM other_performances
), records AS (
 -- The cards show a match's sides and state; the featured match alone its shots,
 -- statistics and coverage (homeReadRecord).
 SELECT f.id,${matchRecordColumns({ shots: false, players: false, teamStats: false, season: `${season}::smallint` })} FROM api.fixtures f
 WHERE ${seasonPin("f")} AND f.match_id=ANY(ARRAY(SELECT match_id FROM record_keys)) AND (f.season_id,f.match_id) IN (SELECT season_id,match_id FROM record_keys)
 AND f.match_id IS DISTINCT FROM (SELECT match_id FROM featured)
 UNION ALL
 SELECT f.id,${matchRecordColumns({ shots: true, season: `${season}::smallint` })} FROM api.fixtures f
 WHERE ${seasonPin("f")} AND f.match_id=(SELECT match_id FROM featured)
)
SELECT publication.*,
 (SELECT min(change_at) FROM (
   SELECT kickoff AS change_at FROM next_change_kickoffs
   UNION ALL SELECT kickoff - make_interval(days=>(SELECT upcoming_days FROM rules)) FROM next_change_kickoffs
   UNION ALL SELECT (((${instant} AT TIME ZONE 'Europe/Paris')::date+1)::timestamp AT TIME ZONE 'Europe/Paris')
 ) changes WHERE change_at > ${instant}) AS next_change,
 (SELECT CASE WHEN start_day IS NULL THEN null ELSE jsonb_build_object('start',start_day,'end',end_day,'current',${!filters.archive},'latest',latest,'asOf',${b(now)}::float8,'asOfDay',as_of_day) END FROM period) period,
 (SELECT count(*)::int FROM weekly) result_count,
 (SELECT coalesce(jsonb_agg(id ORDER BY kickoff DESC,id),'[]'::jsonb) FROM results) results,
 -- The national teams' results of the week up to today (154): the strip shows them first.
 (SELECT coalesce(jsonb_agg(to_jsonb(i) - 'n' ORDER BY i.n),'[]'::jsonb) FROM period p
  CROSS JOIN LATERAL api.home_internationals(p.start_day,least(p.end_day,p.as_of_day)) WITH ORDINALITY i(match_id,match_date,tournament,home_id,home_name,home_score,home_page,away_id,away_name,away_score,away_page,n)) internationals,
 (SELECT id FROM featured) featured,
 ${oneRow("SELECT id,margin,goals FROM biggest_win")} biggest_win,
 (SELECT coalesce(jsonb_object_agg(r.id,to_jsonb(r)),'{}'::jsonb) FROM records r) records,
 ${oneRow("SELECT s.* FROM selected_appearances s JOIN potw p ON p.season_id=s.season_id AND p.match_id=s.match_id AND p.player_id=s.player_id")} potw,
 (SELECT p.match_key FROM potw p) potw_match,
 (SELECT ${seasonRow("s")} FROM season_rows s JOIN potw p USING(player_id)) potw_season,
 ${jsonRows("SELECT s.* FROM selected_appearances s JOIN recent_performances p ON p.season_id=s.season_id AND p.match_id=s.match_id AND p.player_id=s.player_id ORDER BY p.date NULLS FIRST,p.source_order")} potw_recent,
 ${oneRow("SELECT s.* FROM selected_appearances s JOIN best_featured p ON p.season_id=s.season_id AND p.match_id=s.match_id AND p.player_id=s.player_id")} best_featured,
 ${jsonRows(`SELECT s.* FROM selected_appearances s JOIN other_performances p ON p.season_id=s.season_id AND p.match_id=s.match_id AND p.player_id=s.player_id
   ORDER BY p.grade_z DESC,coalesce(p.goals,0) DESC,${normalizedSql("p.name")},p.name COLLATE "C",p.league_id,p.day NULLS LAST,p.kickoff_at NULLS LAST,p.match_id,p.player_id`)} others,
 (SELECT coalesce(jsonb_agg(DISTINCT o.match_key),'[]'::jsonb) FROM other_performances o) other_matches,
 jsonb_build_object('goals',${leaders("goals")},'assists',${leaders("assists")},'clinical',${leaders("clinical")},
 'wasteful',${leaders("wasteful")},'grade',${leaders("grade")},
 'gradedMin',(SELECT graded_min FROM grade_minimum)) leaders,
 (SELECT coalesce(jsonb_agg(jsonb_build_object('leagueId',t.league_id,'played',t.played,'games',t.games,'teamCount',t.team_count,
 'rows',(SELECT jsonb_agg(${tableRow("r")} ORDER BY r.rank) FROM ranked r WHERE r.league_id=t.league_id AND r.rank<=6))
 ORDER BY ${tableOrder("t")}),'[]'::jsonb)
 FROM displayed_tables t LEFT JOIN scoped_competitions c ON c.id=t.league_id) tables,
 (SELECT coalesce(jsonb_agg(jsonb_build_array(team_id,jsonb_build_object('id',team_id,'rank',rank,'leagueId',league_id,'form',form)) ORDER BY team_id),'[]'::jsonb) FROM ranks) ranks,
 (SELECT ${tableRow("s")} FROM streak s) streak,
 (SELECT coalesce(jsonb_agg(${tableRow("d")}||jsonb_build_object('perGame',d.per_game) ORDER BY d.per_game,d.clean_sheets DESC,d.league_id,d.rank),'[]'::jsonb) FROM defences d) defences,
 ${jsonRows(`SELECT * FROM upcoming ORDER BY highlight_order LIMIT ${UPCOMING_OFFERED}`)} highlights,
 ${windowJson("billboard")} billboard,
 -- The billboard's Paris days, so the site keeps home-local's matches to them (VI-48: the country in the cards).
 (SELECT jsonb_build_object('start',${parisToday(instant)}-billboard_days_before,'end',${parisToday(instant)}+billboard_days_after) FROM rules2) billboard_bounds,
 (SELECT to_jsonb(r) FROM rules r) rules,
 ${oneRow("SELECT u.* FROM upcoming u JOIN streak s ON s.team_id IN(u.home_team_id,u.away_team_id) ORDER BY u.highlight_order LIMIT 1")} streak_next,
 (SELECT coalesce(avg(least(1,played::float8/games)),0) FROM table_totals t WHERE games>0 AND ${notCup()}
 AND (league_id=ANY(${topFive}) OR NOT EXISTS(SELECT 1 FROM table_totals WHERE games>0 AND league_id=ANY(${topFive})))) season_progress,
 EXISTS(SELECT 1 FROM season_stats) has_season_players,
 (EXISTS(SELECT 1 FROM champions_stages WHERE stage ~ '^(1/2|semi ?finals?|demi finales?|final|finale)$' AND finished)
 OR (SELECT count(*)>=8 AND bool_and(finished) FROM champions_stages WHERE stage ~ '^(1/4|quarter ?finals?|quarts? de finale)$')) race_open,
 ${jsonRows(`SELECT c.* FROM scoped_competitions c WHERE c.id IN(SELECT DISTINCT se.league_id FROM scope_editions se WHERE true${fence} AND EXISTS(SELECT 1 FROM api.home_match_dates m WHERE m.season_id=${season}::smallint AND m.competition_season_id=se.competition_season_id)) ORDER BY c.id`)} competitions
FROM publication`;
  return { sql, values };
}

const round2 = (value) => (value == null ? null : Math.round(Number(value) * 100) / 100);

const upcomingRecord = (row) =>
  row
    ? {
        fixture: fixture(row),
        time: Number(row.time_ms),
        day: row.upcoming_day,
        europe: Boolean(row.europe),
        weight: row.editorial_weight,
        weight2: round2(row.weight2),
      }
    : null;

// A match of a window (« À l'affiche », home-local): its fixture, kick-off, Paris day, importance v2, forecast and scoring rates.
export const windowRecord = (row) => {
  const rates = row.status === "not_started" || row.status === "in_play" ? ratesOf(row.forecast) : null;
  return {
    fixture: fixture(row),
    time: Number(row.time_ms),
    day: row.local_day,
    weight: round2(row.importance),
    forecast: forecastOf(row.forecast),
    ...(rates && { rates }),
  };
};

export const homeRules = (row) =>
  row
    ? {
        places: row.upcoming_places, favouritePlaces: row.favourite_places, upcomingDays: row.upcoming_days,
        favouriteDays: row.favourite_days, bigCardHours: row.big_card_hours, latestWeekDays: row.latest_week_days,
      }
    : null;

export function homeReadRecord(snapshot) {
  const records = snapshot.records || {};
  // A result row carries its sides only (legacy assembleMatches without children);
  // the featured match also its shots, statistics and coverage.
  const match = (id, { full = false } = {}) => {
    const m = id ? assembleMatch(records[id], { allowPending: true }) : null;
    if (!m) return null;
    m.players = [];
    if (!full) Object.assign(m, { shots: [], stats: [], coverage: {} });
    return m;
  };
  const appearance = (value) => (value ? appearanceRecord(value) : null);
  return {
    period: snapshot.period,
    resultCount: snapshot.result_count,
    results: (snapshot.results || []).map((id) => match(id)),
    internationals: (snapshot.internationals || []).map((i) => ({
      id: i.match_id, date: i.match_date, tournament: i.tournament,
      home: { id: i.home_id, name: i.home_name, score: i.home_score, page: i.home_page },
      away: { id: i.away_id, name: i.away_name, score: i.away_score, page: i.away_page },
    })),
    featured: match(snapshot.featured, { full: true }),
    bestOfFeatured: appearance(snapshot.best_featured),
    potw: appearance(snapshot.potw),
    potwMatch: match(snapshot.potw_match),
    potwSeason: snapshot.potw_season,
    potwRecent: (snapshot.potw_recent || []).map(appearance),
    others: (snapshot.others || []).map(appearance),
    otherMatches: (snapshot.other_matches || []).sort().map((id) => match(id)),
    leaders: snapshot.leaders,
    tables: snapshot.tables || [],
    ranks: snapshot.ranks || [],
    highlights: (snapshot.highlights || []).map(upcomingRecord),
    billboard: (snapshot.billboard || []).map(windowRecord),
    billboardWindow: snapshot.billboard_bounds ?? null,
    streak: snapshot.streak,
    defences: snapshot.defences || [],
    win: snapshot.biggest_win ? { match: match(snapshot.biggest_win.id), margin: snapshot.biggest_win.margin, goals: snapshot.biggest_win.goals } : null,
    streakNext: upcomingRecord(snapshot.streak_next),
    rules: homeRules(snapshot.rules),
    seasonProgress: snapshot.season_progress,
    hasSeasonPlayers: snapshot.has_season_players,
    raceOpen: Boolean(snapshot.race_open),
    competitions: (snapshot.competitions || []).map((c) => ({
      id: c.id, name: c.name, country: c.country, providerCountry: c.country, imageUrl: c.image_url, seasons: [],
    })),
  };
}

/**
 * Semantic validator for GET /api/read/home (GH #394 SP-4): replaces the blind 5-minute
 * periodKey bucket that caused 0% origin 304s. Invalidates in 1 SQL statement on:
 * - any scoped edition version or published counts change,
 * - Paris day rollover (billboard/period bounds),
 * - any scoped match crossing kickoff or entering the rules.upcoming_days horizon,
 * - forecast model refreshes, editorial/rules changes, or international results.
 */
async function homeVersion(read, filters, now) {
  const instant = "$3::timestamptz";
  const parisDay = parisToday(instant);
  const cached = peekEditions(read, filters.scope, { now: () => now });
  const hasBoundSeason = cached?.seasonId != null;
  // Bind season_id directly as $1::smallint whenever cached so PG prunes all 4 partitioned tables at
  // plan time; always return live season_id + edition ids alongside the version so createHomeReadRoute
  // skips the redundant resolveEditions round-trip while keeping homeVersion as query #1 and 304 = 1 query.
  const seasonId = hasBoundSeason ? "$1::smallint" : "(SELECT k.season_id FROM api.season_keys k WHERE k.season=$1)";
  const editionFilter = hasBoundSeason ? "season_id=$1::smallint" : "season=$1";
  const editionSource = `SELECT e.competition_season_id AS id FROM api.edition_keys e WHERE e.${editionFilter} AND ($2::text[] IS NULL OR e.league_id=ANY($2::text[]))`;
  const intlSql = filters.archive
    ? "NULL"
    : `(SELECT coalesce(json_agg(json_build_array(i.match_id,i.home_score,i.away_score) ORDER BY i.match_date DESC,i.match_id),'[]'::json) FROM api.home_internationals(${parisDay}-14,${parisDay}) AS i)`;
  const extra = `SELECT json_build_array(
    ${parisDay},
    (SELECT json_build_array(
       count(*) FILTER(WHERE coalesce(m.kickoff_at,(m.day+time '12:00') AT TIME ZONE 'UTC')<=${instant}),
       count(*) FILTER(WHERE m.status='not_started'
         AND coalesce(m.kickoff_at,(m.day+time '12:00') AT TIME ZONE 'UTC')>${instant}
         AND coalesce(m.kickoff_at,(m.day+time '12:00') AT TIME ZONE 'UTC')<=${instant}+make_interval(days=>(SELECT upcoming_days FROM api.home_rules_v1)))
     )
     FROM api.home_match_dates m
     WHERE m.season_id=${seasonId}
       AND ($2::text[] IS NULL OR m.competition_season_id=ANY(ARRAY(SELECT ek.competition_season_id FROM api.edition_keys ek WHERE ek.${editionFilter} AND ek.league_id=ANY($2::text[]))))
       AND coalesce(m.day,(m.kickoff_at AT TIME ZONE 'UTC')::date) BETWEEN ${parisDay}-2 AND ${parisDay}+greatest(10,(SELECT upcoming_days FROM api.home_rules_v1)+2)),
    (SELECT json_build_array(count(*),max(f.fitted_at)) FROM api.match_forecasts_meta f WHERE f.season_id=${seasonId}),
    (SELECT json_build_array(count(*),max(l.computed_at)) FROM api.match_lineup_forecasts l WHERE l.season_id=${seasonId}),
    (SELECT json_build_array(count(*),max(fl.computed_at)) FROM api.match_forecast_log_meta fl WHERE fl.season_id=${seasonId}),
    ${intlSql},
    (SELECT coalesce(json_agg(json_build_array(l.list_kind,l.entity_type,l.entity_key,l.seq) ORDER BY l.list_kind,l.entity_type,l.seq),'[]'::json) FROM api.editorial_lists l),
    (SELECT r.finished_at FROM api.power_run_times r WHERE r.kind='elo' AND EXISTS(SELECT 1 FROM api.power_clubs_keys w WHERE w.season_id=${seasonId} AND w.scope='clubs' AND w.run_id=r.id) ORDER BY r.finished_at DESC NULLS LAST LIMIT 1)
  )`;
  const params = [hasBoundSeason ? cached.seasonId : filters.scope.season, filters.scope.leagueIds, new Date(now).toISOString()];
  const { version, row } = await editionsVersion(
    read,
    [`home-v4:${filters.archive ? 1 : 0}`, filters.scope.season],
    editionSource,
    params,
    now,
    {
      extra,
      returnMeta: `${seasonId} AS season_id, coalesce(array_agg(DISTINCT e.id ORDER BY e.id), '{}') AS ids`,
    },
  );
  const editions = { seasonId: row?.season_id ?? null, ids: (row?.ids || []).map(Number) };
  rememberEditions(read, filters.scope, editions, { now: () => now });
  return { version, editions };
}

export function createHomeReadRoute(read, clock = Date.now) {
  // Process-local singleflight coalescing (GH #394 SP-4): coalesces concurrent cold misses
  // within a long-lived Node handler (SSR/dev/container); on single-concurrency AWS Lambda,
  // CloudFront origin shielding and stale-while-revalidate protect RDS across sandboxes.
  const inFlight = new Map();
  return async (req, path, params) => {
    if (path !== "/api/read/home") return null;
    if (!["GET", "HEAD"].includes(req.method)) reject(405, "Méthode non autorisée.");
    const filters = parseHomeRead(params),
      now = clock();
    const baseTtl = filters.archive ? 3600 : 120;
    const versioned = versionParam(params);
    // Both versioned and generation-pinned homes use the semantic version so kickoffs and
    // horizon crossings invalidate conditional ETags immediately without 5-min polling churn.
    const { version: semVersion, editions } = await homeVersion(read, filters, now);
    const periodKey = versioned ? parisDateKey(now) : semVersion;
    const gate = versioned
      ? versionGate(req, params, semVersion, {
          ttl: baseTtl,
          stale: HOME_STALE,
        })
      : null;
    if (gate?.unchanged) return gate.unchanged;
    const validated = versioned ? null : await readValidator(req, params, filters.scope, read, { periodKey, ttl: baseTtl, stale: HOME_STALE });
    if (validated) return validated;
    const flightKey = `${versioned ? gate.version : `${params.get("generation") || ""}:${semVersion}`}|${filters.scope.season}|${filters.scope.leagueIds === null ? "*" : filters.scope.leagueIds.join(",")}|${filters.archive ? 1 : 0}|${periodKey}`;
    let pending = inFlight.get(flightKey);
    if (!pending) {
      pending = (async () => {
        try {
          const { sql, values } = homeReadQuery(filters, params, now, editions);
          const [snapshot] = await read(sql, values);
          checkReadGeneration(params, snapshot?.generation);
          const raw = homeReadRecord(snapshot);
          if (raw.period) raw.period = { ...raw.period, asOf: now };
          const data = presentHome(raw);
          return { snapshot, data };
        } finally {
          inFlight.delete(flightKey);
        }
      })();
      inFlight.set(flightKey, pending);
    }
    const { snapshot, data: shared } = await pending;
    checkReadGeneration(params, snapshot?.generation);
    const data = shared?.period && shared.period.asOf !== now ? { ...shared, period: { ...shared.period, asOf: now } } : shared;
    const deltaSec = snapshot?.next_change ? Math.floor((Date.parse(snapshot.next_change) - now) / 1000) : 300;
    const ttl = filters.archive ? 3600 : Math.max(120, Math.min(300, Number.isFinite(deltaSec) ? deltaSec : 300));
    // A slightly old home rather than an error: served stale while computed again.
    return readResponse(req, params, snapshot, data, {
      periodKey,
      maxBytes: 1024 * 1024,
      ttl,
      stale: HOME_STALE,
      ...(gate && { version: gate.version, etag: gate.etag }),
    });
  };
}

/**
 * GET /api/read/home-favourites — the personal read (doc "Prochains matchs : comment on
 * choisit", steps 1 and 2, and « Vos joueurs cette semaine »):
 * - the favourites and their strength: a followed club (1), the last observed club of a
 *   followed player, his latest league or European cup match (2), the national team of a
 *   followed player, his latest international match (3); a team that is several of
 *   these keeps its strongest;
 * - their matches: every one of the next upcoming_days (7) days, and each favourite's
 *   next match whatever the competition up to favourite_days (21) days, as in the doc's
 *   international break example (France – Allemagne, then the clubs at 10 and 11 days,
 *   then France – Espagne). A match between two favourites is one match;
 * - each followed player's matches of the displayed week and his club's next match.
 * Never in the common cache (private): a visitor's favourites only change his own read.
 */
export function homeFavouritesQuery(filters, params, now, editions) {
  const values = [],
    b = (value) => bindValue(values, value),
    publication = publicationSql(filters.scope, values);
  const season = b(editions.seasonId),
    ids = b(editions.ids),
    seasonPin = (alias) => `${alias}.season_id=${season}::smallint`,
    // The favourites' upcoming matches and latest clubs, whatever the season shown: the
    // recent seasons' partitions only (season ids are start years).
    recent = (alias, years) => `${alias}.season_id>=${b(new Date(now).getUTCFullYear() - years)}::smallint`;
  const fence = params.has("generation") ? ` AND EXISTS(SELECT 1 FROM publication WHERE generation=${b(params.get("generation"))})` : "";
  const instant = `${b(new Date(now).toISOString())}::timestamptz`,
    teams = `${b(filters.personalTeams)}::text[]`,
    players = `${b(filters.personalPlayers)}::text[]`;
  // The followed players' ids, given to each read of their appearances as an array (FAILURE_MODES_OPTIMISATIONS.md,
  // GH220): both branches of api.player_appearances (statistics rows, line-up rows without them) take it at their tables
  // (player_match_stats_player_id_season_id, lineup_players_player_id). Only joined to the list, the line-up branch (an
  // anti-join) could not take the id: the view was computed for whole seasons before the join, 14.7 million buffers for
  // one player on a base of 240 000 appearances a season, and 503 after 8 s in production (GH #220). The keys become ids
  // in this statement (followed_players): the ids and the appearances are read in one snapshot.
  // « Vos joueurs » of the week (GH #220 reopened, FAILURE_MODES_OPTIMISATIONS.md GH220.4): the followed players'
  // appearances are cut to the displayed week first (your_apps), then the fixtures of those matches only are read, by
  // their ids, as appearanceJson does. Joined on the appearances of the whole season, the planner rebuilt api.fixtures for
  // the season once an appearance (687 984 provider lookups for one player, 7 s a followed player on production).
  const followedRows = "a.player_id=ANY(ARRAY(SELECT y.player_id FROM followed_players y WHERE y.player_id IS NOT NULL))";
  const sql = `/*vega:v2:home-favourites*/
WITH publication AS MATERIALIZED (${publication}),
rules AS MATERIALIZED (SELECT * FROM api.home_rules_v1),
last_finished AS (
 SELECT m.kickoff FROM api.season_finished_matches m
 WHERE ${seasonPin("m")} AND m.competition_season_id=ANY(${ids}::int[])${fence} AND m.kickoff<=${instant}
 ORDER BY m.kickoff DESC,m.match_id LIMIT 1
), period AS MATERIALIZED (
 SELECT p.* FROM api.home_period(${instant},(SELECT kickoff FROM last_finished),${filters.archive},${LATEST_WEEK_LOOKBACK_DAYS}) p
),
followed_players AS MATERIALIZED (
 SELECT DISTINCT ON (player_id) player_key, player_id
 FROM (
  SELECT k AS player_key, api.internal_id('player', k) AS player_id
  FROM unnest(${players}) k
 ) r
 WHERE player_id IS NOT NULL
 ORDER BY player_id, (player_key = api.public_id('player', player_id)) DESC, player_key
), followed_played AS MATERIALIZED (
 -- Single covering scan of played appearances across all followed players (218: player_match_stats_player_season_played_cover
 -- + matches_season_id_meta_cover) replacing 4 separate 10-table api.player_appearances scans.
 SELECT y.player_key,y.player_id,a.season_id,a.match_id,a.team_id,a.date,a.team,a.team_is_national,a.country,a.league_id
 FROM followed_players y JOIN api.home_player_played a ON a.player_id=y.player_id
 WHERE ${followedRows} AND (${seasonPin("a")} OR ${recent("a", 3)})
), player_clubs AS MATERIALIZED (
 SELECT DISTINCT ON(a.player_id) a.player_key,a.team_id FROM followed_played a
 WHERE ${seasonPin("a")} AND a.team_id IS NOT NULL AND a.date IS NOT NULL AND a.team_is_national IS NOT TRUE
 AND (coalesce(a.country,'') NOT IN('INT','INT-2','UEFA','WORLD') OR a.league_id=ANY(${uefa}))
 ORDER BY a.player_id,a.date DESC,a.match_id DESC
), player_nations AS MATERIALIZED (
 SELECT DISTINCT ON(a.player_id) a.player_key,a.team_id FROM followed_played a
 WHERE ${recent("a", 3)} AND a.team_is_national AND a.date IS NOT NULL
 ORDER BY a.player_id,a.date DESC,a.match_id DESC
), favourite_rows AS (
 SELECT api.internal_id('team',k) team_id,1 strength,'club' reason,NULL::text player_key FROM unnest(${teams}) k
 UNION ALL SELECT team_id,2,'player_club',player_key FROM player_clubs
 UNION ALL SELECT team_id,3,'player_nation',player_key FROM player_nations
), favourites AS MATERIALIZED (
 SELECT team_id,api.public_id('team',team_id) team_key,min(strength) strength,(array_agg(reason ORDER BY strength))[1] reason,
 coalesce(array_agg(DISTINCT player_key) FILTER(WHERE player_key IS NOT NULL),'{}') players
 FROM favourite_rows WHERE team_id IS NOT NULL GROUP BY team_id
), favourite_fixture_ids AS MATERIALIZED (
 SELECT m.season_id,m.match_id,v.team_id fav_team_id,v.team_key favourite,v.strength
 FROM favourites v JOIN api.home_match_dates m ON m.home_internal_id=v.team_id
 WHERE ${recent("m", 1)} AND m.status='not_started' AND m.kickoff_at>${instant}
 AND m.kickoff_at<=${instant}+make_interval(days=>(SELECT favourite_days FROM rules))
 UNION ALL
 SELECT m.season_id,m.match_id,v.team_id fav_team_id,v.team_key favourite,v.strength
 FROM favourites v JOIN api.home_match_dates m ON m.away_internal_id=v.team_id
 WHERE ${recent("m", 1)} AND m.status='not_started' AND m.kickoff_at>${instant}
 AND m.kickoff_at<=${instant}+make_interval(days=>(SELECT favourite_days FROM rules))
 AND m.home_internal_id IS DISTINCT FROM m.away_internal_id
), favourite_fixtures_raw AS (
 SELECT f.*,m.fav_team_id,m.favourite,m.strength
 FROM favourite_fixture_ids m JOIN api.fixtures f ON f.season_id=m.season_id AND f.match_id=m.match_id
 WHERE ${recent("f", 1)} AND f.match_id=ANY(ARRAY(SELECT DISTINCT match_id FROM favourite_fixture_ids))
 AND coalesce(f.home_name,'')<>'' AND coalesce(f.away_name,'')<>''
), favourite_fixtures AS MATERIALIZED (
 SELECT f.*,row_number() OVER(PARTITION BY f.fav_team_id ORDER BY f.kickoff_at,f.id) nth
 FROM favourite_fixtures_raw f
), candidates AS (
 SELECT f.id,min(f.strength) strength,array_agg(DISTINCT f.favourite) favourites FROM favourite_fixtures f
 WHERE f.nth=1 OR f.kickoff_at<=${instant}+make_interval(days=>(SELECT upcoming_days FROM rules)) GROUP BY f.id
), upcoming AS (
 SELECT DISTINCT ON(f.id) f.*,${FORECAST_COLUMN},c.strength best_strength,c.favourites favourite_keys,extract(epoch FROM f.kickoff_at)*1000 time_ms,
 (f.kickoff_at AT TIME ZONE 'Europe/Paris')::date upcoming_day,(f.league_id=ANY(${uefa})) europe
 FROM candidates c JOIN favourite_fixtures f ON f.id=c.id ORDER BY f.id
), your_week AS MATERIALIZED (
 SELECT a.player_key,a.player_id,a.season_id,a.match_id,a.team_id,a.date
 FROM followed_played a
 WHERE ${seasonPin("a")} AND a.date BETWEEN (SELECT start_day FROM period) AND (SELECT end_day FROM period)
), your_apps AS MATERIALIZED (
 SELECT w.player_key,w.season_id,w.match_id,w.team_id,w.date,m.minutes,m.grade,m.grade_z,m.goals,m.assists
 FROM your_week w JOIN api.home_player_matches m ON m.season_id=w.season_id AND m.match_id=w.match_id AND m.player_id=w.player_id
 WHERE ${seasonPin("m")} AND m.match_id=ANY(ARRAY(SELECT DISTINCT match_id FROM your_week))
 AND m.player_id=ANY(ARRAY(SELECT DISTINCT player_id FROM your_week))
), your_matches AS MATERIALIZED (
 SELECT w.player_key,f.id match_key,w.date,w.minutes,w.grade,w.grade_z,w.goals,w.assists,
 CASE WHEN w.team_id=f.home_internal_id THEN f.away_team_id ELSE f.home_team_id END opponent_id,
 CASE WHEN w.team_id=f.home_internal_id THEN f.away_name ELSE f.home_name END opponent,
 CASE WHEN w.team_id=f.home_internal_id THEN f.score_home ELSE f.score_away END gf,
 CASE WHEN w.team_id=f.home_internal_id THEN f.score_away ELSE f.score_home END ga
 FROM your_apps w JOIN api.fixtures f ON f.season_id=w.season_id AND f.match_id=w.match_id
 WHERE ${seasonPin("f")} AND f.match_id=ANY(ARRAY(SELECT DISTINCT y.match_id FROM your_apps y))
), your_clubs AS MATERIALIZED (
 SELECT c.player_key,c.player_id,pi.name player_name,pi.image_url,c.team_id,c.team
 FROM (
  SELECT DISTINCT ON(a.player_id) a.player_key,a.player_id,a.team_id,a.team
  FROM followed_played a
  WHERE ${recent("a", 2)} AND a.team_id IS NOT NULL AND a.date IS NOT NULL AND a.team_is_national IS NOT TRUE
  ORDER BY a.player_id,a.date DESC,a.match_id DESC
 ) c
 JOIN api.player_identities pi ON pi.player_key=c.player_id
), your_next_ids AS MATERIALIZED (
 SELECT c.player_key,n.season_id,n.match_id FROM your_clubs c CROSS JOIN LATERAL (
  SELECT u.season_id,u.match_id FROM (
   (SELECT m.season_id,m.match_id,m.kickoff_at,mk.public_id id
    FROM api.home_match_dates m JOIN api.match_keys mk ON mk.match_id=m.match_id
    WHERE ${recent("m", 1)} AND m.home_internal_id=c.team_id AND m.status='not_started' AND m.kickoff_at>${instant}
    ORDER BY m.kickoff_at,mk.public_id LIMIT 1)
   UNION ALL
   (SELECT m.season_id,m.match_id,m.kickoff_at,mk.public_id id
    FROM api.home_match_dates m JOIN api.match_keys mk ON mk.match_id=m.match_id
    WHERE ${recent("m", 1)} AND m.away_internal_id=c.team_id AND m.status='not_started' AND m.kickoff_at>${instant}
    ORDER BY m.kickoff_at,mk.public_id LIMIT 1)
  ) u ORDER BY u.kickoff_at,u.id LIMIT 1
 ) n
), your_next AS MATERIALIZED (
 SELECT n.player_key,f.id,extract(epoch FROM f.kickoff_at)*1000 time_ms,f.league_id,f.home_team_id,f.home_name,f.away_team_id,f.away_name
 FROM your_next_ids n JOIN api.fixtures f ON f.season_id=n.season_id AND f.match_id=n.match_id
 WHERE ${recent("f", 1)} AND f.match_id=ANY(ARRAY(SELECT DISTINCT match_id FROM your_next_ids))
)
SELECT publication.*,
 (SELECT CASE WHEN start_day IS NULL THEN null ELSE jsonb_build_object('start',start_day,'end',end_day,'latest',latest) END FROM period) period,
 (SELECT to_jsonb(r) FROM rules r) rules,
 (SELECT coalesce(jsonb_agg(jsonb_build_object('teamId',team_key,'strength',strength,'reason',reason,'players',players)
   ORDER BY strength,team_key),'[]'::jsonb) FROM favourites) favourites,
 ${jsonRows("SELECT * FROM upcoming ORDER BY kickoff_at,id")} upcoming,
 (SELECT coalesce(jsonb_agg(to_jsonb(x)-'best' ORDER BY x.best DESC NULLS LAST,x.name,x.player_id),'[]'::jsonb) FROM (
  SELECT c.player_key player_id,c.player_name name,c.image_url,api.public_id('team',c.team_id) team_id,c.team,
  (SELECT max(w.grade_z) FROM your_matches w WHERE w.player_key=c.player_key AND w.minutes>=60) best,
  (SELECT coalesce(jsonb_agg(jsonb_build_object('matchId',w.match_key,'date',w.date,'minutes',w.minutes,'grade',w.grade,'goals',w.goals,
    'assists',w.assists,'opponentId',w.opponent_id,'opponent',w.opponent,'score',jsonb_build_array(w.gf,w.ga)) ORDER BY w.date,w.match_key),'[]'::jsonb)
   FROM your_matches w WHERE w.player_key=c.player_key) matches,
  (SELECT to_jsonb(n)-'player_key' FROM your_next n WHERE n.player_key=c.player_key) next
  FROM your_clubs c) x WHERE jsonb_array_length(x.matches)>0 OR x.next IS NOT NULL) your_players
FROM publication`;
  return { sql, values };
}

export function homeFavouritesRecord(snapshot) {
  return {
    period: snapshot.period,
    rules: homeRules(snapshot.rules),
    favourites: snapshot.favourites || [],
    upcoming: (snapshot.upcoming || []).map((row) => ({
      fixture: fixture(row),
      time: Number(row.time_ms),
      day: row.upcoming_day,
      europe: Boolean(row.europe),
      strength: row.best_strength,
      favourites: [...(row.favourite_keys || [])].sort(),
    })),
    // « Vos joueurs cette semaine » (doc, retained): each followed player's matches of
    // the displayed week and the next match of his latest club.
    yourPlayers: (snapshot.your_players || []).map((p) => ({
      playerId: p.player_id, name: p.name, imageUrl: p.image_url ?? null, teamId: p.team_id, team: p.team, matches: p.matches,
      next: p.next
        ? { id: p.next.id, time: Number(p.next.time_ms), leagueId: p.next.league_id,
            home: { id: p.next.home_team_id, name: p.next.home_name }, away: { id: p.next.away_team_id, name: p.next.away_name } }
        : null,
    })),
  };
}

export function createHomeFavouritesRoute(read, clock = Date.now) {
  return async (req, path, params) => {
    if (path !== "/api/read/home-favourites") return null;
    if (!["GET", "HEAD"].includes(req.method)) reject(405, "Méthode non autorisée.");
    const filters = parseHomeRead(params, { personal: true }),
      now = clock(),
      periodKey = Math.floor(now / 300_000);
    if (!filters.personalTeams.length && !filters.personalPlayers.length) reject(400, "Favoris manquants.");
    const validated = await readValidator(req, params, filters.scope, read, { periodKey, personal: true });
    if (validated) return validated;
    const { sql, values } = homeFavouritesQuery(filters, params, now, await resolveEditions(read, filters.scope));
    const [snapshot] = await read(sql, values);
    checkReadGeneration(params, snapshot?.generation);
    return readResponse(req, params, snapshot, homeFavouritesRecord(snapshot), { periodKey, maxBytes: 512 * 1024, personal: true });
  };
}

/**
 * GET /api/read/home-local?season=YYYY/YYYY&country=XXX — a country's corner of the home (VI-48): its competitions of
 * the season (api.editions: the PitchAPI editions holding matches, with their level, api.league_levels), their
 * matches of yesterday → today + 7 Paris days (api.home_rules_v2, its own window, given back as `window`) with their
 * importance v2 and forecast, the most important `local_per_day` of each day, and the top of the table of the
 * country's highest league (api.standing_rows). Common to every visitor: no scope, no favourite; cached as the home.
 * A well-formed code that no competition has answers empty lists (cacheable, so an unknown country costs nothing).
 */
const COUNTRY = /^[A-Z]{3}$/;

export function parseHomeLocal(params) {
  validateParams(params, ["season", "country", "generation", "v"]);
  const { season } = parseReadScope(params);
  const country = params.get("country");
  if (!COUNTRY.test(country || "")) reject(400, "Pays invalide.");
  return { season, country };
}

// The country's competitions of the season, the highest level first (a league before a cup at equal level).
// Also returns e.season_id so createHomeLocalRoute skips a separate resolveEditions round-trip (PERF-API-3).
export const LOCAL_COMPETITIONS_SQL = `/*vega:v2:home-local-competitions*/
SELECT e.league_id id,e.league_name name,e.country,e.kind,e.competition_season_id,
  (SELECT k.season_id FROM api.season_keys k WHERE k.season=$1) season_id,e.is_current,l.level
FROM api.editions e LEFT JOIN api.league_levels l ON l.competition_id=e.league_id
WHERE e.season=$1 AND e.country=$2
ORDER BY l.level DESC NULLS LAST,${normalizedSql("e.league_name")},e.league_id,coalesce(e.is_current,false) DESC,e.competition_season_id DESC`;

/** The competitions once each, and the edition of the table: the highest league with a level (its current edition). */
export function localCompetitions(rows) {
  const competitions = [];
  for (const r of rows)
    if (!competitions.some((c) => c.id === r.id)) competitions.push({ id: r.id, name: r.name, country: r.country, level: r.level == null ? null : Number(r.level) });
  const top =
    rows.find((r) => r.kind === "league" && r.level != null)
    || rows.find((r) => r.kind == null && r.level != null);
  return { competitions, tableEdition: top ? Number(top.competition_season_id) : null };
}

export function homeLocalQuery(filters, params, now, editions, tableEdition) {
  const values = [],
    b = (value) => bindValue(values, value),
    publication = publicationSql(filters.scope, values);
  const season = b(editions.seasonId),
    ids = b(editions.ids),
    instant = `${b(new Date(now).toISOString())}::timestamptz`,
    fence = params.has("generation") ? ` AND EXISTS(SELECT 1 FROM publication WHERE generation=${b(params.get("generation"))})` : "";
  const sql = `/*vega:v2:home-local*/
WITH publication AS MATERIALIZED (${publication}),
rules2 AS MATERIALIZED (SELECT * FROM api.home_rules_v2),
bounds AS MATERIALIZED (
 SELECT ${parisToday(instant)}-local_days_before start_day,${parisToday(instant)}+local_days_after end_day FROM rules2
), fixture_source AS MATERIALIZED (
 -- The editions' fixtures near the window only: a fixture's date is its UTC day, a Paris day at most one off.
 SELECT f.*,f.kickoff_at explicit_time FROM api.fixtures f
 WHERE f.season_id=${season}::smallint AND f.competition_season_id=ANY(${ids}::int[])${fence}
 AND coalesce(f.day,(f.kickoff_at AT TIME ZONE 'UTC')::date) BETWEEN (SELECT start_day FROM bounds)-1 AND (SELECT end_day FROM bounds)+1
), local_window AS MATERIALIZED (
 SELECT f.* FROM (
  SELECT f.*,coalesce(explicit_time,(f.day+time '12:00') AT TIME ZONE 'UTC') kickoff,
  coalesce((explicit_time AT TIME ZONE 'Europe/Paris')::date,f.day) local_day FROM fixture_source f) f
 CROSS JOIN bounds w
 WHERE f.status IN ${SHOWN} AND f.local_day BETWEEN w.start_day AND w.end_day
 AND coalesce(f.home_name,'')<>'' AND coalesce(f.away_name,'')<>''
), importance AS MATERIALIZED (
 ${importanceSql(season, "SELECT match_id FROM local_window")}
), local_matches AS MATERIALIZED (
 ${windowRows(rankedWindow("SELECT * FROM local_window"), "(SELECT local_per_day FROM rules2)")}
)
SELECT publication.*,
 (SELECT jsonb_build_object('start',start_day,'end',end_day) FROM bounds) "window",
 ${windowJson("local_matches")} matches,
 (SELECT jsonb_build_object('leagueId',min(t.league_id),'name',min(t.league_name),'rows',jsonb_agg(jsonb_build_object('id',t.id,'name',t.name,
   'imageUrl',t.image_url,'position',t.position,'played',t.played,'wins',t.wins,'draws',t.draws,'losses',t.losses,
   'goalsFor',t.goals_for,'goalsAgainst',t.goals_against,'difference',t.difference,'points',t.points) ORDER BY t.position,t.name))
  FROM (SELECT r.* FROM (
    SELECT r.*, dense_rank() OVER (ORDER BY CASE WHEN r.stage IS NULL THEN 0 WHEN r.stage='clausura' THEN 1 WHEN r.stage='regular' THEN 2 WHEN r.stage='apertura' THEN 3 ELSE 4 END) AS stage_rk
    FROM api.standing_rows r WHERE r.competition_season_id=${b(tableEdition)}::int AND r.group_name IS NULL
   ) r WHERE r.stage_rk=1
   ORDER BY r.position,r.name LIMIT (SELECT local_table_rows FROM rules2)) t HAVING count(*)>0) "table"
FROM publication`;
  return { sql, values };
}

export function homeLocalRecord(snapshot, country, competitions) {
  return {
    country,
    window: snapshot.window,
    competitions,
    matches: (snapshot.matches || []).map(windowRecord),
    table: snapshot.table ?? null,
  };
}

const LOCAL_COMPETITIONS_TTL_MS = 60_000;
const LOCAL_COMPETITIONS_MAX = 500;

export function createHomeLocalRoute(read, clock = Date.now) {
  const localCache = new Map();
  const resolveLocal = async (season, country, ts) => {
    const key = `${season}|${country}`;
    const hit = localCache.get(key);
    if (hit && hit.expires > ts) return hit.rows;
    const rows = await read(LOCAL_COMPETITIONS_SQL, [season, country]);
    if (rows.length) {
      if (localCache.size >= LOCAL_COMPETITIONS_MAX) localCache.delete(localCache.keys().next().value);
      localCache.set(key, { rows, expires: ts + LOCAL_COMPETITIONS_TTL_MS });
    }
    return rows;
  };
  return async (req, path, params) => {
    if (path !== "/api/read/home-local") return null;
    if (!["GET", "HEAD"].includes(req.method)) reject(405, "Méthode non autorisée.");
    const filters = parseHomeLocal(params),
      now = clock(),
      periodKey = parisDateKey(now);
    const localRows = await resolveLocal(filters.season, filters.country, now);
    const { competitions, tableEdition } = localCompetitions(localRows);
    // The scope: the country's competitions (none: an empty scope, still a publication to answer with).
    const scope = { season: filters.season, leagueIds: competitions.map((c) => c.id).sort() };
    const levelSignature = competitions.map((c) => [c.id, c.level]);
    const localPeriodKey = `${periodKey}:${tableEdition ?? "none"}:${JSON.stringify(levelSignature)}`;
    const versioned = versionParam(params);
    const gate = versioned
      ? versionGate(
          req,
          params,
          await editionsVersion(
            read,
            [`home-local-v3:${filters.country}:${periodKey}`, filters.season, tableEdition, levelSignature],
            `SELECT e.competition_season_id AS id FROM api.edition_keys e WHERE e.season=$1 AND ($2::text[] IS NULL OR e.league_id=ANY($2::text[]))`,
            [filters.season, scope.leagueIds],
            now,
            {
              extra: `SELECT json_build_array(
                (SELECT json_build_array(count(*),max(f.fitted_at)) FROM api.match_forecasts_meta f WHERE f.season_id=(SELECT k.season_id FROM api.season_keys k WHERE k.season=$1)),
                (SELECT json_build_array(count(*),max(l.computed_at)) FROM api.match_lineup_forecasts l WHERE l.season_id=(SELECT k.season_id FROM api.season_keys k WHERE k.season=$1)),
                (SELECT json_build_array(count(*),max(fl.computed_at)) FROM api.match_forecast_log_meta fl WHERE fl.season_id=(SELECT k.season_id FROM api.season_keys k WHERE k.season=$1)),
                ${
                  tableEdition != null
                    ? `(SELECT json_build_array(count(*),coalesce(sum(r.points),0),coalesce(max(r.played),0)) FROM (SELECT r.points,r.played,dense_rank() OVER (ORDER BY CASE WHEN r.stage IS NULL THEN 0 WHEN r.stage='clausura' THEN 1 WHEN r.stage='regular' THEN 2 WHEN r.stage='apertura' THEN 3 ELSE 4 END) AS stage_rk FROM api.standing_rows r WHERE r.competition_season_id=${Number(tableEdition)} AND r.group_name IS NULL) r WHERE r.stage_rk=1)`
                    : "NULL"
                }
              )`,
            },
          ),
          {
            ttl: 120,
            stale: HOME_STALE,
          },
        )
      : null;
    if (gate?.unchanged) return gate.unchanged;
    const validated = versioned ? null : await readValidator(req, params, scope, read, { periodKey: localPeriodKey, ttl: 120, stale: HOME_STALE });
    if (validated) return validated;
    const editions =
      localRows.length && localRows[0].season_id != null
        ? { seasonId: Number(localRows[0].season_id), ids: [...new Set(localRows.map((r) => Number(r.competition_season_id)))].sort((a, b) => a - b) }
        : await resolveEditions(read, scope);
    const { sql, values } = homeLocalQuery({ scope }, params, now, editions, tableEdition);
    const [snapshot] = await read(sql, values);
    checkReadGeneration(params, snapshot?.generation);
    return readResponse(req, params, snapshot, homeLocalRecord(snapshot, filters.country, competitions), {
      periodKey: localPeriodKey,
      maxBytes: 512 * 1024,
      ttl: 120,
      stale: HOME_STALE,
      ...(gate && { version: gate.version, etag: gate.etag }),
    });
  };
}
