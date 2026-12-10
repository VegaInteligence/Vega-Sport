/**
 * The ranking catalogue of main (relational-catalog.js): /api/rankings/index,
 * /api/rankings/edition, /api/rankings/associations, /api/rankings/club and
 * /api/club-links, same parameters and bodies, read from api.ranking_editions,
 * api.ranking_entries, api.ranking_season_points and api.club_links (026).
 *
 * Differences with the legacy read, by construction (typed tables only):
 * `sourceRow` keeps only the facts the site reads (a UEFA row's overall and per-season
 * points and clubs still in competition), not the provider's whole record; editions carry
 * no file path or checksum; `quality.duplicateEntityIds` is empty (one row per entity).
 * An edition is keyed by what it covers, never by its source (030_neutral_reads.sql): the
 * season's ending year for the UEFA coefficients ("2026", legacy "2026.uefa"), the
 * publication date otherwise ("2025-09-18", legacy "2025-09-18.fifa"); when two sources
 * hold the same edition the official one is served. `kind` names the ranking itself (the
 * UEFA coefficients, the FIFA ranking), whoever supplies it; the supplier stays in the
 * body's `provider`.
 *
 * GET /api/rankings/power?kind=players|clubs|nations&season=&limit=[&page= for nations] — Vega's power
 * rankings (docs/METHODE_CLASSEMENT_BALLON_D_OR.md on main, vega/power.py): players by
 * their standardised index, the ranked players of a top division (the site's
 * `ballonDorRanking(season)` entries), clubs and national teams by their Elo strength
 * after their last match of the season.
 *
 * GET /api/rankings/leagues — the league strength index: each league's level on the
 * Elo's scale, its rank among the leagues on the common scale, and its level at the end
 * of each season.
 *
 * GET /api/forecasts/match?match= — the forecast of a match still to play (vega/forecast.py,
 * from the two Elo strengths): win, draw, loss, expected goals and the likeliest score; and,
 * once both clubs have confirmed their eleven, `lineups`: the same forecast read with them. Each forecast carries
 * `grid`, its 6 × 6 shares of scores (0 to 5+ goals a side) from the fitted model's Dixon-Coles law (FAILURE_MODES § 81.1).
 * GET /api/forecasts/live?match= — a finished or running match minute by minute: win, draw
 * and loss from the forecast (the one that read the line-ups when there is one), the score,
 * the clock and the dismissals (vega/inplay.py).
 * GET /api/forecasts/season?competition=&season= — a league replayed to its end: each
 * club's points now and projected, the share of the replays it finishes at each place, and
 * `next`, its coming league matches (the opponents' mean strength, the points forecast).
 * A UEFA cup of the league-phase format (122) gives each club `stages` too: its share of the
 * replays finishing the league phase in the first eight (top8), 9th to 24th (playoff) or below
 * (out), then reaching the round of 16, the quarter-finals, the semi-finals, the final, and
 * winning (r16, qf, sf, final, win); `format` is "league-phase".
 *
 * GET /api/forecasts/swap?season=&out=&in= — what a club's league results would become if
 * the player `in` played in the place of its player `out` (vega/lineup.py, 090): the gap
 * between their own rates, the Elo points it is worth and the expected points per match.
 * An estimate, for two outfield players of the same role.
 * GET /api/rankings/breakouts?season= — the season's breakouts: players below the ranking's
 * minutes whose rate per 90 minutes is among the best of their role's regulars.
 *
 * GET /api/rankings/match?match= — each player's grade in one match (vega/power.py, « Match
 * grades »): how exceptional the match was for his role, whatever his season, on the season's
 * 0–100 curve; ranked within the match among the grades shown (20 minutes or more, or a
 * match a full standard deviation from the ordinary), the minutes beside each. `grade`
 * keeps its tenth; `gradeExact` is the visible, finite grade read from the same SQL row.
 *
 * GET /api/rankings/power/player?season=&player= — one player's power ranking of a
 * season, for his page: the object of the player reads (powerOf) and `roleCount`, the
 * number of ranked players of his role.
 *
 * GET /api/rankings/level?season=&universe=&position=&limit=&page= — the players' level of a
 * season (Score Vega v9, vega/level.py, docs/calculs/10-score-vega-v9): how many Elo points a
 * club gains with the player, `own` (what he does at his positions and how often he starts)
 * and `club` (the level he plays at), and the score out of 100 on the level's curve. Read
 * beside the power ranking, which it does not change. `position` is one of nine: a winger
 * of the power ranking is a winger, an attacking midfielder or a wide midfielder. A rank is
 * provisional under the minutes bar, in a league whose level is not measured, or (v9.1) for a
 * keeper without goals prevented on half his minutes in goal (`provisionalReason`).
 * GET /api/rankings/level/player?season=&player= — one player's level with its parts and
 * each position he played: judged (its share, value and talents by block, in standard
 * deviations) or not (too few minutes over two seasons).
 *
 * GET /api/rankings/award?season=&limit=&page= — the Ballon d'Or race on the level (vega/award.py,
 * FAILURE_MODES §60, docs/calculs/10-score-vega-v9/04): the ranked players in their order, 30 a page
 * by default (200 at most), each with his score and the raw parts it is made of: `individual` and
 * `level` in Elo points, `collective` in honour points, `fairPlay` in card points per 90 (negative).
 * Read beside the power ranking's race, which it does not change.
 * GET /api/rankings/award/player?season=&player= — one player's race: his parts and their z, his
 * card points and covered minutes, his rank or the reason he is out of the race, and his honours.
 */
import { reject, validateParams } from "../http.mjs";
import { createDataVersions } from "../data-versions.mjs";
import { rates as inplayRates, scoreGrid, timeline as inplayTimeline } from "../../../../dashboard/shared/inplay.js";
import { ownRate, replace as replacePlayer } from "../lineup.mjs";

const TEAM = /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/;
const PLAYER = /^p_(?:[A-Za-z0-9]{6}|v\d{7})$/;
const iso = (v) => (v instanceof Date ? v.toISOString() : v ?? null);
const isoTs = (v) => (v == null ? null : v instanceof Date ? v.toISOString() : new Date(v).toISOString());
const tsDate = (v) => (v == null ? null : v instanceof Date ? v : new Date(v));

function validate(p, spec) {
  validateParams(p, Object.keys(spec));
  for (const [k, v] of p) if (!spec[k].test(v)) reject(400, "Paramètre invalide.");
  if (Object.keys(spec).some((k) => !p.has(k))) reject(400, "Paramètre manquant.");
  return Object.fromEntries(p);
}

// Each path's statements' relations (FAILURE_MODES_OPTIMISATIONS.md GH137A): its validator is their data version,
// read before the answer. The body and its former tag (W/"catalog-v1-<SHA-256 of the body>") are unchanged.
const SEASON = "api.season_keys", ID = "api.internal_id";
const POWER = ["api.power_players", "api.power_players_keys", "api.power_player_roles", SEASON, ID];
const READS = {
  "/api/rankings/power": [...POWER, "api.power_clubs", "api.power_clubs_keys", "api.league_levels"],
  "/api/rankings/power/player": [...POWER, "api.player_breakouts", "api.breakout_runs", "api.power_role_counts"],
  "/api/rankings/power/history": ["api.power_players", ID],
  "/api/rankings/level": ["api.player_levels", "api.player_levels_keys", "api.level_run_times", SEASON],
  "/api/rankings/level/player": ["api.player_levels", "api.player_levels_keys", "api.player_level_positions", "api.player_breakouts", "api.breakout_runs", SEASON, ID],
  "/api/rankings/level/history": ["api.player_levels", ID],
  "/api/rankings/award": ["api.award_race", "api.award_race_keys", "api.award_run_times", SEASON],
  "/api/rankings/award/player": ["api.award_race", "api.award_honours", SEASON, ID],
  "/api/rankings/leagues": ["api.league_levels", "api.league_level_seasons"],
  "/api/rankings/breakouts": ["api.breakout_runs", "api.player_breakouts", SEASON],
  "/api/rankings/match": ["api.match_detail_fixtures", "api.match_grades", "api.player_appearances", ID],
  "/api/rankings/rounds": ["api.edition_keys", "api.league_rounds"],
  "/api/rankings/round": ["api.edition_keys", "api.league_rounds", "api.round_teams", "api.round_season_race"],
  "/api/rankings/fates": ["api.edition_keys", "api.league_team_fates"],
  "/api/forecasts/match": ["api.match_forecasts", "api.match_lineup_forecasts", "api.forecast_models", "api.match_forecast_terms", ID],
  "/api/forecasts/odds": ["api.match_odds", "api.match_forecasts", ID],
  "/api/forecasts/season": ["api.edition_keys", "api.season_projections", "api.season_projection_places", "api.schedule_forecasts",
    "api.cup_stage_odds", "api.cup_round_opponents", "api.power_clubs", "api.cup_team_groups"],
  "/api/forecasts/live": ["api.match_strengths", "api.forecast_models", "api.inplay_models", "api.match_inplay_events", "api.match_clocks",
    "api.match_lineup_forecasts", "api.match_forecasts", "api.match_forecast_terms", "api.match_forecast_log", ID],
  "/api/forecasts/swap": ["api.forecast_models", "api.lineup_models", "api.player_own_totals", "api.power_clubs", "api.team_league_matches",
    "api.league_level_seasons", "api.league_levels", SEASON, ID],
  "/api/rankings/index": ["api.ranking_editions", "api.club_links"],
  "/api/rankings/edition": ["api.ranking_editions", "api.ranking_entries", "api.ranking_season_points"],
  "/api/rankings/associations": ["api.ranking_editions", "api.ranking_entries", "api.ranking_season_points"],
  "/api/rankings/club": ["api.club_links", "api.ranking_editions", "api.ranking_entries"],
  "/api/club-links": ["api.club_links"],
};
const LONG_RANKING_PATHS = new Set([
  "/api/rankings/power",
  "/api/rankings/power/player",
  "/api/rankings/power/history",
  "/api/rankings/level",
  "/api/rankings/level/player",
  "/api/rankings/level/history",
  "/api/rankings/award",
  "/api/rankings/award/player",
  "/api/rankings/leagues",
  "/api/rankings/breakouts",
  "/api/forecasts/season",
]);
export const RANKING_SPECS = Object.fromEntries(
  Object.entries(READS).map(([path, reads]) => [
    path,
    { family: "catalog", reads, ttl: path === "/api/forecasts/live" ? 60 : LONG_RANKING_PATHS.has(path) ? 600 : 120 },
  ]),
);

// Publication-keyed bounded LRU cache for levelRanking & awardRanking total counts (OPT-5C).
// Every hit is validated against the page query's live (version, computedAt) tuple, so a new
// publication invalidates the cached total atomically on the very first request.
const RANKING_COUNT_CACHE_MAX = 512;
const rankingCountCache = new Map();
function getCachedTotal(key) {
  const entry = rankingCountCache.get(key);
  if (!entry) return null;
  rankingCountCache.delete(key);
  rankingCountCache.set(key, entry);
  return entry;
}
function setCachedTotal(key, entry) {
  if (!entry || !Number.isFinite(entry.total) || !entry.version || !entry.computedAt) return;
  if (rankingCountCache.has(key)) rankingCountCache.delete(key);
  else if (rankingCountCache.size >= RANKING_COUNT_CACHE_MAX) {
    rankingCountCache.delete(rankingCountCache.keys().next().value);
  }
  rankingCountCache.set(key, entry);
}
export function __resetRankingCountCacheForTests() {
  rankingCountCache.clear();
}

export const indexEdition = (e) => ({
  edition: e.edition,
  kind: e.kind,
  officialEdition: e.official_edition,
  period: e.period,
  provider: e.provider,
  retrievedAt: iso(e.retrieved_at),
  rows: e.rows,
  sourceUpdatedAt: iso(e.source_updated_at) ?? (e.published_on || null),
  sourceUrl: e.source_url,
});

export function rankingRow(kind, r, seasons = []) {
  const row = {
    entityId: `${kind.startsWith("uefa") ? "uefa" : "fifa"}:${r.provider_key}`,
    entityName: r.entity_name,
    countryCode: r.country_code ?? null,
    position: r.position,
    points: r.points,
    ...(kind.startsWith("uefa") && { earnedPoints: r.earned_points }),
    previousPosition: r.previous_position ?? null,
    imageUrl: r.image_url ?? null,
    ...(kind === "fifa-men" && { confederation: r.confederation ?? null }),
  };
  if (kind.startsWith("uefa"))
    row.sourceRow = {
      overallRanking: { numberOfTeamsStillInPlaying: r.teams_still_playing ?? null },
      seasonRankings: seasons.map((s) => ({
        seasonYear: s.season_year,
        totalPoints: s.points,
        nationalAssociationPoints: s.association_points,
        numberOfTeamsStillInPlaying: s.teams_still_playing,
      })),
    };
  return row;
}

async function editionBody(read, kind, edition) {
  const [e] = await read(
    `SELECT e.*,
       coalesce((SELECT json_agg(row_to_json(r) ORDER BY r.row_no)
         FROM api.ranking_entries r WHERE r.edition_id=e.edition_id), '[]'::json) AS entry_rows,
       coalesce((SELECT json_agg(row_to_json(s) ORDER BY s.row_no, s.season_year DESC)
         FROM api.ranking_season_points s WHERE s.edition_id=e.edition_id), '[]'::json) AS season_rows
     FROM api.ranking_editions e WHERE e.kind=$1 AND e.edition=$2`,
    [kind, edition],
  );
  if (!e) reject(404, "Donnée indisponible.");
  const rows = e.entry_rows;
  const seasons = e.season_rows;
  const byRow = new Map();
  for (const s of seasons) byRow.set(s.row_no, [...(byRow.get(s.row_no) || []), s]);
  return {
    kind: e.kind,
    edition: e.edition,
    provider: e.provider,
    sourceUrl: e.source_url,
    retrievedAt: iso(e.retrieved_at),
    sourceUpdatedAt: iso(e.source_updated_at) ?? (e.published_on || null),
    period: e.period,
    officialEdition: e.official_edition,
    quality: { duplicateEntityIds: [] },
    rows: rows.map((r) => rankingRow(e.kind, r, byRow.get(r.row_no) || [])),
  };
}

export const ROLE_LABEL = {
  centre_forward: "Avant-centre", winger: "Ailier / milieu offensif", central_midfielder: "Milieu central",
  defensive_midfielder: "Milieu défensif", full_back: "Latéral / piston", centre_back: "Défenseur central", goalkeeper: "Gardien",
};
const round = (v, d) => (v === null || v === undefined ? null : Math.round(v * 10 ** d) / 10 ** d);
const put = (o, k, v) => (v === null || v === undefined ? o : ((o[k] = v), o));
const BLOCKS = { finishing: "finishing", creation: "creation", progression: "progression", defence: "defence", retention: "retention",
  shot_stopping: "shotStopping", aerial: "aerial", depth: "depth", distribution: "distribution" };

/** A player's season by block (§§ 6, 8): its share of T and its percentile within the role. */
function blocksOf(r) {
  const out = {};
  for (const [column, key] of Object.entries(BLOCKS))
    if (r[column + "_total"] != null || r[column + "_percentile"] != null)
      out[key] = { contribution: round(r[column + "_total"], 2), percentile: round(r[column + "_percentile"], 1) };
  return out;
}

/** A club's season in Elo terms (§ 3). */
const clubSeason = (r) => ({
  eloStart: round(r.elo_start, 1), eloPeak: round(r.elo_peak, 1), eloLow: round(r.elo_low, 1),
  wins: r.wins ?? null, draws: r.draws ?? null, losses: r.losses ?? null,
  results: round(r.result_sum, 1), expectedResults: round(r.expected_sum, 2),
});

// The power views by their keys (064): a season by its id, players and clubs by their
// internal ids, which the tables index. Filtered on the public ids, a view computed them
// for every row of the season first.
const SEASON_KEY = "(SELECT k.season_id FROM api.season_keys k WHERE k.season=$1)";
const keysOf = (kind) => `ARRAY(SELECT api.internal_id('${kind}',k) FROM unnest($2::text[]) k)`;

/** Each role a player played in the season (§ 8), most played first. */
async function rolesOf(read, season, ids) {
  const out = new Map();
  if (!ids.length) return out;
  for (const r of await read(`SELECT * FROM api.power_player_roles WHERE season_id=${SEASON_KEY} AND player_key=ANY(${keysOf("player")}) ORDER BY minutes DESC, role`, [season, ids])) {
    if (!out.has(r.player_id)) out.set(r.player_id, []);
    out.get(r.player_id).push({ role: r.role, position: ROLE_LABEL[r.role] ?? r.role, matches: r.matches, minutes: r.minutes,
      contribution: round(r.total, 2), rate: round(r.rate, 3) });
  }
  return out;
}

/**
 * The power ranking of each club or player of a page, for one season (the club and
 * player reads carry it): clubs { rank, elo, eloChange, matches, and the season in Elo
 * terms }, players { rank, score, role, position, roleRank, blocks, roles }. A club or
 * player without one (not ranked) has none.
 */
/** Why a player's rank is provisional, the first that holds: « minutes » (under the season's
 * bar), « national » (known by his national team alone), « no_league » (his club plays in no
 * league of the base), « league » (his league's level is still measured roughly); else null. */
export function provisionalReason(r) {
  if (r.eligible === false) return "minutes";
  if (r.universe === "women" || r.linked !== false) return null;
  if (r.team_is_national) return "national";
  if (r.in_league === false) return "no_league";
  return "league";
}

/**
 * A club's or a league's score out of 100: its expected score (a draw counting half) on
 * neutral ground against the scale's reference, the mean level of the measured men's top
 * divisions (every men's league while none is measured). The Elo's own form: 50 at the
 * reference, 76 at 200 points above it, 91 at 400.
 */
export const FIXED_ELO_ANCHOR = 1500;
export const outOf100 = (elo, reference = FIXED_ELO_ANCHOR) =>
  (elo == null || reference == null ? null : round(100 / (1 + 10 ** (-(elo - reference) / 400)), 1));
export const REFERENCE_LEVEL_SQL = `SELECT ${FIXED_ELO_ANCHOR}.0::float8 AS level`;
const REFERENCE_LEVEL = REFERENCE_LEVEL_SQL;
const referenceLevel = async () => FIXED_ELO_ANCHOR;

export const formatClubPower = (r, reference = FIXED_ELO_ANCHOR) => ({
  rank: r.rank, score: outOf100(r.elo, reference), elo: round(r.elo, 1), eloChange: round(r.elo_change, 1), matches: r.matches, ...clubSeason(r),
});

export const formatRoleEntry = (r) => ({
  role: r.role, position: ROLE_LABEL[r.role] ?? r.role, matches: r.matches, minutes: r.minutes,
  contribution: round(r.total, 2), rate: round(r.rate, 3),
});

export const formatPlayerPower = (r, roleRows = []) => ({
  rank: r.rank, score: round(r.score, 1), index: round(r.index, 2), role: r.role, position: ROLE_LABEL[r.role] ?? r.role, roleRank: r.role_rank,
  ownContribution: round(r.own_total, 2), clubLevel: round(r.level_total, 2), linked: r.linked !== false, topDivision: r.top_division !== false,
  // A provisional rank: under the minutes bar, in a league whose level is still uncertain, in a
  // club the base knows in no league, or known by his national team alone (provisionalReason).
  eligible: r.eligible !== false, provisional: provisionalReason(r) !== null,
  universe: r.universe ?? "men", inLeague: r.in_league ?? null, provisionalReason: provisionalReason(r),
  blocks: blocksOf(r), roles: roleRows.map(formatRoleEntry),
});

export async function powerOf(read, kind, season, ids) {
  const out = new Map();
  if (!season || !ids.length) return out;
  if (kind === "clubs") {
    const [rows, reference] = await Promise.all([
      read(`SELECT * FROM api.power_clubs WHERE season_id=${SEASON_KEY} AND scope='clubs' AND team_key=ANY(${keysOf("team")})`, [season, ids]),
      referenceLevel(read),
    ]);
    for (const r of rows) out.set(r.team_id, formatClubPower(r, reference));
  } else {
    const rows = await read(`SELECT * FROM api.power_players WHERE season_id=${SEASON_KEY} AND player_key=ANY(${keysOf("player")})`, [season, ids]);
    const roles = await rolesOf(read, season, rows.map((r) => r.player_id));
    for (const r of rows) out.set(r.player_id, { ...formatPlayerPower(r), roles: roles.get(r.player_id) ?? [] });
  }
  return out;
}

async function leagueLevels(read, params) {
  validateParams(params, []);
  const [{ rows, seasons, reference }] = await read(
    `SELECT
       coalesce((SELECT json_agg(row_to_json(l) ORDER BY l.competition_id)
         FROM api.league_levels l), '[]'::json) AS rows,
       coalesce((SELECT json_agg(json_build_object(
         'competition_key', s.competition_key, 'season', s.season, 'level', s.level, 'teams', s.teams
       ) ORDER BY s.competition_key, s.season_id)
         FROM api.league_level_seasons s), '[]'::json) AS seasons,
       (${REFERENCE_LEVEL}) AS reference`,
  );
  if (!rows.length) reject(404, "Donnée indisponible.");
  const history = new Map();
  for (const s of seasons) {
    if (!history.has(s.competition_key)) history.set(s.competition_key, []);
    history.get(s.competition_key).push({ season: s.season, level: round(s.level, 1), teams: s.teams });
  }
  // The level shown is that of the league's last season (the clubs that play it now). Every
  // men's league has a level on the common scale (power-ranking-v4) and a rank; one whose
  // standard error is above the measured bound (onScale false) is provisional, its margin
  // the error. A women's league is a universe of its own: a level that says nothing against
  // the others, no rank, no score. What the level rests on: its matches against the other
  // leagues, the players who moved between it and another league, its division.
  const leagues = rows.map((r) => {
    const own = history.get(r.competition_key) ?? [];
    const women = r.universe === "women";
    const level = own.at(-1)?.level ?? round(r.level, 1);
    return { id: r.competition_id, name: r.name, country: r.country ?? null, level, score: women ? null : outOf100(level, reference),
      onScale: r.linked, provisional: !women && !r.linked, margin: women || r.level_se == null ? null : Math.round(r.level_se),
      universe: r.universe ?? "men", teams: own.at(-1)?.teams ?? r.teams, links: r.links,
      evidence: { matches: r.links, movers: r.movers ?? null, tier: r.tier ?? null }, seasons: own };
  }).sort((a, b) => Number(a.universe !== "men") - Number(b.universe !== "men") || b.level - a.level || a.id.localeCompare(b.id));
  let rank = 0;
  return {
    method: { version: rows[0].method_version, computedAt: isoTs(rows[0].computed_at) },
    reference: round(reference, 1),
    onScale: leagues.filter((l) => l.onScale).length,
    ranked: leagues.filter((l) => l.universe === "men").length,
    leagues: leagues.map(({ id, name, country, level, score, onScale, provisional, margin, universe, teams, links, evidence, seasons: own }) => (
      { id, name, country, level, score, rank: universe === "men" ? ++rank : null, onScale, provisional, margin, universe, teams, links, evidence, seasons: own })),
  };
}

const MATCH = /^m_(?:[A-Za-z0-9]{6}|v\d{7})$/, LEAGUE = /^l_(?:[A-Za-z0-9]{6}|v\d{7})$/;

async function matchForecast(read, params) {
  validateParams(params, ["match"]);
  const id = params.get("match");
  if (!MATCH.test(id || "")) reject(400, "Paramètre invalide.");
  // The rho the forecast's grid of scores was drawn with (FAILURE_MODES § 81.1): the forecast's own terms (231, § 92.3:
  // a hybrid forecast's is the Attack/Defense fit's, not the model's), else the model the forecast names; no grid
  // without one. The model found in SQL: a fit's time has microseconds, which a JavaScript Date sent back would lose (81b).
  const [r] = await read(
    `SELECT f.*,
       (SELECT row_to_json(l) FROM api.match_lineup_forecasts l WHERE l.match_key=f.match_key LIMIT 1) AS lineup_row,
       (SELECT m.rho FROM api.forecast_models m WHERE m.version=f.model_version AND m.fitted_at=f.fitted_at ORDER BY m.id DESC LIMIT 1) AS model_rho,
       (SELECT t.rho FROM api.match_forecast_terms t WHERE t.match_key=f.match_key LIMIT 1) AS terms_rho
     FROM api.match_forecasts f WHERE f.match_key=api.internal_id('match',$1)`,
    [id],
  );
  if (!r) reject(404, "Donnée indisponible.");
  const l = r.lineup_row;
  const rho = Number.isFinite(r.terms_rho) ? r.terms_rho : r.model_rho;
  const grid = (f) => Number.isFinite(rho) && f.home_goals > 0 && f.away_goals > 0
    ? { grid: scoreGrid(f.home_goals, f.away_goals, rho).map((row) => row.map((v) => round(v, 4))) } : {};
  const shares = (f) => ({ home: round(f.home_win, 4), draw: round(f.draw, 4), away: round(f.away_win, 4),
    homeGoals: round(f.home_goals, 2), awayGoals: round(f.away_goals, 2), score: [f.likely_home, f.likely_away], ...grid(f) });
  const side = (deviation, shift) => ({ deviation: round(deviation, 2), elo: round(shift, 1) });
  return {
    match: id,
    forecast: shares(r),
    // The Elo points each club's recent form added to its strength (forecast version 2); absent on a match too far ahead.
    ...(r.home_form || r.away_form ? { form: { home: round(r.home_form, 1), away: round(r.away_form, 1) } } : {}),
    // Once both clubs have confirmed their eleven (vega/lineup.py, 091): the same forecast with each side's
    // strength moved by what its eleven is worth against its usual one.
    ...(l ? { lineups: { forecast: shares(l), home: side(l.home_deviation, l.home_shift), away: side(l.away_deviation, l.away_shift), computedAt: isoTs(l.computed_at) } } : {}),
    model: { version: r.model_version, fittedAt: iso(r.fitted_at), matches: r.model_matches },
  };
}

/**
 * A coming match's bookmakers' odds (vega/sources/odds.py): each bookmaker's full-time result
 * prices now and when first read, its margin, the market's consensus (each bookmaker's
 * chances with its margin taken out, averaged), the best price of each outcome, and Vega's own
 * forecast beside them with its fair odds (1 / chance).
 */
/**
 * Exact Shin (1993) devigging for 3-way decimal odds (home, draw, away).
 * Solves sum_i p_i(z) = 1 where p_i(z) = (sqrt(z^2 + 4*(1-z)*q_i^2 / S) - z) / (2*(1-z))
 * with q_i = 1 / odd_i and S = sum_i q_i. Eliminates favourite-longshot distortion.
 */
export function shinDevig(homeOdd, drawOdd, awayOdd) {
  const odds = [Number(homeOdd), Number(drawOdd), Number(awayOdd)];
  if (odds.some((o) => !Number.isFinite(o) || o <= 1)) return null;
  const q = odds.map((o) => 1 / o);
  const S = q[0] + q[1] + q[2];
  if (S <= 1 + 1e-12) return { home: q[0] / S, draw: q[1] / S, away: q[2] / S };
  const probsOf = (z) => {
    const denom = 2 * (1 - z);
    return q.map((qi) => (Math.sqrt(z * z + (4 * (1 - z) * qi * qi) / S) - z) / denom);
  };
  let lo = 0, hi = 1 - 1e-9;
  for (let iter = 0; iter < 60; iter++) {
    const mid = 0.5 * (lo + hi);
    const s = probsOf(mid).reduce((a, b) => a + b, 0);
    if (s > 1) lo = mid;
    else hi = mid;
  }
  const p = probsOf(0.5 * (lo + hi));
  const total = p[0] + p[1] + p[2];
  return { home: p[0] / total, draw: p[1] / total, away: p[2] / total };
}

/**
 * Inverse-margin-weighted Shin consensus across bookmaker rows [{home, draw, away, overround?}].
 */
export function consensusOdds(rows) {
  let wSum = 0, hSum = 0, dSum = 0, aSum = 0;
  for (const r of rows) {
    const shin = shinDevig(r.home, r.draw, r.away);
    if (!shin) continue;
    const overround = Number.isFinite(Number(r.overround)) && Number(r.overround) > 0
      ? Number(r.overround)
      : (1 / r.home + 1 / r.draw + 1 / r.away);
    const margin = Math.max(0, overround - 1);
    const w = 1 / (margin + 0.01);
    wSum += w;
    hSum += w * shin.home;
    dSum += w * shin.draw;
    aSum += w * shin.away;
  }
  if (wSum <= 0) return { home: null, draw: null, away: null };
  const h = hSum / wSum, d = dSum / wSum, a = aSum / wSum;
  const total = h + d + a;
  return { home: round(h / total, 4), draw: round(d / total, 4), away: round(a / total, 4) };
}

async function matchOdds(read, params) {
  validateParams(params, ["match"]);
  const id = params.get("match");
  if (!MATCH.test(id || "")) reject(400, "Paramètre invalide.");
  const [{ rows, forecast: f }] = await read(
    `WITH k AS MATERIALIZED (SELECT api.internal_id('match',$1) AS match_key)
     SELECT
       coalesce((SELECT json_agg(row_to_json(o) ORDER BY o.title)
         FROM api.match_odds o WHERE o.match_key=(SELECT match_key FROM k)), '[]'::json) AS rows,
       (SELECT row_to_json(f) FROM api.match_forecasts f WHERE f.match_key=(SELECT match_key FROM k) LIMIT 1) AS forecast`,
    [id],
  );
  if (!rows.length) reject(404, "Donnée indisponible.");
  const best = (key) => round(Math.max(...rows.map((r) => r[key])), 2);
  const fair = (chance) => (chance > 0 ? round(1 / chance, 2) : null);
  return {
    match: id,
    bookmakers: rows.map((r) => ({
      key: r.bookmaker, name: r.title, home: round(r.home, 2), draw: round(r.draw, 2), away: round(r.away, 2),
      opening: { home: round(r.first_home, 2), draw: round(r.first_draw, 2), away: round(r.first_away, 2) },
      margin: round(r.overround - 1, 4), updatedAt: isoTs(r.updated_at), readAt: isoTs(r.fetched_at),
    })),
    market: consensusOdds(rows),
    best: { home: best("home"), draw: best("draw"), away: best("away") },
    vega: f
      ? { home: round(f.home_win, 4), draw: round(f.draw, 4), away: round(f.away_win, 4), fair: { home: fair(f.home_win), draw: fair(f.draw), away: fair(f.away_win) } }
      : null,
  };
}

/**
 * A match minute by minute in one statement (GH141, docs/audits/2026-12-01/wave2-api-failure-modes.md FM-10):
 * its strengths, only when its forecast can be read, and with them the latest forecast and in-play models, the
 * line-up forecast, the clock and the goals and dismissals with a side in order. No row: nothing else is read
 * (each join runs for the row only). The models and the line-up forecast are typed columns, under names none of
 * them shares with the strengths (`has_…` says one was found); the events, integers and text, in JSON; the events
 * and the clock bound to the row's season. With them what the match's forecast was published with (FAILURE_MODES
 * § 92.3): the expected goals of the line-up forecast, of the forecast and of the forecast kept once played, and the
 * rho of their grid (the forecast's terms, the kept forecast's), each under its own name.
 */
export const LIVE_SQL = `SELECT s.*, f.*, m.*, l.*, mf.*, t.*, k.*,
    (SELECT c.minute FROM api.match_clocks c WHERE c.season_id=s.season_id AND c.match_key=s.match_key LIMIT 1) AS clock_minute,
    (SELECT coalesce(json_agg(json_build_object('kind',e.kind,'minute',e.minute,'added',e.minute_added,'side',e.side,'period',e.period) ORDER BY e.seq),'[]'::json)
       FROM api.match_inplay_events e WHERE e.season_id=s.season_id AND e.match_key=s.match_key AND e.side IS NOT NULL) AS events
  FROM api.match_strengths s
  LEFT JOIN LATERAL (SELECT true AS has_forecast, x.home_base, x.home_slope, x.away_base, x.away_slope, x.rho
    FROM api.forecast_models x ORDER BY x.fitted_at DESC, x.id DESC LIMIT 1) f ON true
  LEFT JOIN LATERAL (SELECT true AS has_model, x.version, x.fitted_at, x.matches, x.q1, x.q2, x.q3, x.q4, x.q5, x.q6, x.after_90,
      x.down, x.up, x.ahead, x.behind
    FROM api.inplay_models x ORDER BY x.fitted_at DESC, x.id DESC LIMIT 1) m ON true
  LEFT JOIN LATERAL (SELECT true AS has_lineups, x.home_shift, x.away_shift, x.home_strength, x.away_strength,
      x.home_goals AS lineup_home_goals, x.away_goals AS lineup_away_goals
    FROM api.match_lineup_forecasts x WHERE x.match_key=s.match_key LIMIT 1) l ON true
  LEFT JOIN LATERAL (SELECT x.home_form, x.away_form, x.home_goals AS forecast_home_goals, x.away_goals AS forecast_away_goals
    FROM api.match_forecasts x WHERE x.match_key=s.match_key LIMIT 1) mf ON true
  LEFT JOIN LATERAL (SELECT x.rho AS terms_rho
    FROM api.match_forecast_terms x WHERE x.match_key=s.match_key LIMIT 1) t ON true
  LEFT JOIN LATERAL (SELECT x.home_goals AS kept_home_goals, x.away_goals AS kept_away_goals, x.rho AS kept_rho
    FROM api.match_forecast_log x WHERE x.match_key=s.match_key LIMIT 1) k ON true
  WHERE s.match_key=api.internal_id('match',$1) AND s.home_elo IS NOT NULL AND s.away_elo IS NOT NULL
    AND s.status IN ('finished','in_play','not_started')`;

/**
 * Where a match's minute-by-minute read starts (FAILURE_MODES § 92.3): the expected goals and the rho its forecast
 * was published with. A match whose two confirmed line-ups were read before it (091) starts from the forecast that
 * read them; otherwise from its forecast, and once that is emptied (a match played) from the forecast kept (194).
 * Since forecast-v3 these are not the Elo's from the model's coefficients (the Attack/Defense fit moves them and
 * gives the grid its rho): rebuilding them here drew a kick-off point that was not the published forecast.
 * A match with none of them (played before the forecasts were kept, or never forecast within the horizon), or whose
 * stored expected goals are no rates, is read as before: the coefficients at each side's strength and form.
 */
export function publishedStart(s, forecast, lineups) {
  const usable = (home, away) => (Number.isFinite(home) && Number.isFinite(away) && home > 0 && away > 0 ? [home, away] : null);
  const rates = (lineups ? usable(s.lineup_home_goals, s.lineup_away_goals) : null)
    ?? usable(s.forecast_home_goals, s.forecast_away_goals)
    ?? usable(s.kept_home_goals, s.kept_away_goals)
    ?? (lineups
      ? inplayRates(forecast, lineups.home_strength + lineups.home_shift, lineups.away_strength + lineups.away_shift, s.neutral)
      : inplayRates(forecast, s.home_elo + (s.home_form ?? 0), s.away_elo + (s.away_form ?? 0), s.neutral));
  const rho = [s.terms_rho, s.kept_rho].find((value) => Number.isFinite(value)) ?? forecast.rho;
  return { rates, rho };
}

function normalizeEventClock(e) {
  const m = e.minute, a = e.added || 0, p = e.period ?? null;
  if (p === "first_half" && m > 45) return { minute: 45, added: a + (m - 45), kind: e.kind, side: e.side };
  if (p === "second_half" && m > 90) return { minute: 90, added: a + (m - 90), kind: e.kind, side: e.side };
  return { minute: m, added: a, kind: e.kind, side: e.side };
}

/**
 * A match minute by minute: win, draw and loss from the forecast's expected goals, the
 * score, the clock and the dismissals (dashboard/shared/inplay.js). A finished match runs to the 90th
 * minute, where its last point is its result; a match in play stops at its clock. A finished
 * match with an extra-time or a shoot-out score, or with a goal or a red card after the 90th
 * minute (the source gives no extra-time score, and added time is the 90th plus `added`), runs
 * to the 120th (`extraTime`), its last point the result, level when a shoot-out decided it
 * (`penalties`: the shoot-out's score, outside the model, null when the base has none). The base does not say a match in play is in extra time (no period, a clock past the
 * 90th being added time as well): it stops at the 90th, the live feed's period carrying it on. A match
 * the base has not read yet (still "not_started" there, though it may be under way) gets
 * its kick-off point only; `inplay` and `rho` are the model the points were drawn with,
 * which the site carries on with the live feed's goals and red cards. The expected goals and `rho` are the
 * published forecast's (publishedStart): the kick-off point is the forecast the match's page showed before it.
 */
async function liveProbability(read, params) {
  validateParams(params, ["match"]);
  const id = params.get("match");
  if (!MATCH.test(id || "")) reject(400, "Paramètre invalide.");
  const [s] = await read(LIVE_SQL, [id]);
  if (!s || s.home_elo === null || s.away_elo === null || !["finished", "in_play", "not_started"].includes(s.status)) reject(404, "Donnée indisponible.");
  // The row is the forecast (home_base, home_slope, away_base, away_slope, rho), the in-play model and the line-up forecast.
  const forecast = s.has_forecast ? s : null, model = s.has_model ? s : null, lineups = s.has_lineups ? s : null;
  const rawEvents = s.events || [];
  if (!forecast || !model) reject(404, "Donnée indisponible.");
  const finished = s.status === "finished";
  const events = rawEvents.map(normalizeEventClock);
  const goals = (side) => events.filter((e) => e.kind === "goal" && e.side === side).length;
  // A finished match whose goal events do not give its score has no timeline to show.
  if (finished && (goals("home") !== s.home_score || goals("away") !== s.away_score)) reject(404, "Donnée indisponible.");
  const seen = Math.max(s.clock_minute ?? 0, ...events.map((e) => e.minute), 0);
  // Opta encodes 2H stoppage time as period='second_half', minute=94: only treat minute > 90 as extra time
  // when period === 'extra_time' or period is unknown (legacy PitchAPI rows without extra-time scores).
  const extra = finished && (
    (s.home_score_et ?? null) !== null
    || (s.home_penalty_score ?? null) !== null
    || rawEvents.some((e) => e.period === "extra_time" || (e.period == null && e.minute > 90))
  );
  const last = extra ? 120 : finished ? 90 : s.status === "not_started" ? 0 : Math.max(0, Math.min(90, Math.floor(seen)));
  const { rates: [rateHome, rateAway], rho } = publishedStart(s, forecast, lineups);
  const inplay = { profile: [model.q1, model.q2, model.q3, model.q4, model.q5, model.q6, model.after_90], down: model.down, up: model.up, ahead: model.ahead ?? 1, behind: model.behind ?? 1 };
  const points = inplayTimeline(rateHome, rateAway, events, { ...inplay, version: model.version }, rho, last, extra);
  if (finished) {
    const end = points.at(-1), [h, a] = end.score;
    Object.assign(end, { home: h > a ? 1 : 0, draw: h === a ? 1 : 0, away: h < a ? 1 : 0 });
  }
  return {
    match: id, status: s.status,
    // Four decimals: the site draws a live match's minutes from them (shared/inplay.js).
    rates: { home: round(rateHome, 4), away: round(rateAway, 4) },
    ...(lineups ? { lineups: true } : {}),
    ...(extra ? { extraTime: true, penalties: (s.home_penalty_score ?? null) !== null && (s.away_penalty_score ?? null) !== null ? [s.home_penalty_score, s.away_penalty_score] : null } : {}),
    model: { version: model.version, fittedAt: iso(model.fitted_at), matches: model.matches },
    inplay, rho,
    points: points.map((p) => ({ minute: p.minute, home: round(p.home, 4), draw: round(p.draw, 4), away: round(p.away, 4), score: p.score })),
    events: events.map((e) => ({ minute: e.minute, added: e.added, kind: e.kind, side: e.side })),
  };
}

// A player needs this many minutes over the two award years his rate is read on.
export const SWAP_MIN_MINUTES = 450;

/** Why no estimate is given for two players ({role, minutes, measured?} each), or null when one is.
 *  Measured goalkeepers (both `measured === true`) are supported; unmeasured goalkeepers return "goalkeeper". */
export const swapReason = (leaving, coming) =>
  (leaving.role === "goalkeeper" || coming.role === "goalkeeper")
    ? (leaving.role === "goalkeeper" && coming.role === "goalkeeper" && leaving.measured === true && coming.measured === true
      ? (Math.min(leaving.minutes, coming.minutes) < SWAP_MIN_MINUTES ? "minutes" : null)
      : "goalkeeper")
    : leaving.role !== coming.role ? "role"
    : Math.min(leaving.minutes, coming.minutes) < SWAP_MIN_MINUTES ? "minutes" : null;

/**
 * What a club's league results would become if `in` played in the place of `out`
 * (src/lineup.mjs). The club and the role are `out`'s of the season; a rate is read on the
 * season and the one before. Without an estimate, `reason` says why: the two roles differ,
 * a goalkeeper (no effect of a goalkeeper's rate could be measured), or too few minutes.
 */
async function swap(read, params) {
  validateParams(params, ["season", "out", "in"]);
  const season = params.get("season"), out = params.get("out"), into = params.get("in");
  if (!/^\d{4}\/\d{4}$/.test(season || "") || !PLAYER.test(out || "") || !PLAYER.test(into || "") || out === into) reject(400, "Paramètre invalide.");
  const [{ forecast, model, rows }] = await read(
    `WITH s AS MATERIALIZED (SELECT ${SEASON_KEY} AS season_id)
     SELECT
       (SELECT row_to_json(f) FROM (SELECT * FROM api.forecast_models ORDER BY fitted_at DESC, id DESC LIMIT 1) f) AS forecast,
       (SELECT row_to_json(m) FROM (SELECT * FROM api.lineup_models ORDER BY fitted_at DESC, id DESC LIMIT 1) m) AS model,
       coalesce((SELECT json_agg(row_to_json(p))
         FROM (SELECT o.*, o.season_id=(SELECT season_id FROM s) AS present
               FROM api.player_own_totals o
               WHERE o.season_id IN ((SELECT season_id FROM s), (SELECT season_id FROM s)-1)
                 AND o.player_key IN (api.internal_id('player',$2), api.internal_id('player',$3))) p), '[]'::json) AS rows`,
    [season, out, into],
  );
  const player = (id) => {
    const own = rows.filter((r) => r.player_id === id && r.own_total !== null), now = own.find((r) => r.present);
    if (!now) return null;
    const total = own.reduce((sum, r) => sum + r.own_total, 0), minutes = own.reduce((sum, r) => sum + r.minutes, 0);
    // Keep swap on the exact ownRate scale that lineup.py fits elo_per_unit against (never mix v10_own Elo scale).
    return { ...now, minutes, measured: now.v10_measured ?? false, rate: ownRate(total, minutes) };
  };
  const leaving = player(out), coming = player(into);
  if (!forecast || !model || !leaving || !coming || leaving.team_key === null) reject(404, "Donnée indisponible.");
  const side = (p, team) => put({ id: p.player_id, name: p.name, rate: round(p.rate, 3), minutes: p.minutes }, "team", team && p.team_id ? { id: p.team_id, name: p.team } : null);
  const answer = {
    season, role: leaving.role, position: ROLE_LABEL[leaving.role] ?? leaving.role,
    club: { id: leaving.team_id, name: leaving.team },
    out: side(leaving, false), in: side(coming, true),
    model: { version: model.version, fittedAt: isoTs(model.fitted_at), matches: model.matches, eloPerUnit: round(model.elo_per_unit, 1), error: round(model.elo_per_unit_error, 1) },
  };
  const reason = swapReason(leaving, coming);
  if (reason) return { ...answer, reason, ...(reason === "role" ? { inRole: coming.role, inPosition: ROLE_LABEL[coming.role] ?? coming.role } : {}) };
  const [clubInfo] = await read(
    `WITH lg AS MATERIALIZED (
       SELECT competition_key, count(*)::int AS matches
       FROM api.team_league_matches
       WHERE season_id=$1 AND team_key=$2
       GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 1
     )
     SELECT
       (SELECT elo FROM api.power_clubs WHERE season_id=$1 AND scope='clubs' AND team_key=$2 LIMIT 1) AS club_elo,
       (SELECT matches FROM lg) AS league_matches,
       (SELECT row_to_json(lv) FROM (
         SELECT s.level, s.teams, l.name, l.competition_id
         FROM api.league_level_seasons s
         JOIN api.league_levels l ON l.competition_key=s.competition_key
         WHERE s.competition_key=(SELECT competition_key FROM lg) AND s.season_id=$1
         LIMIT 1
       ) lv) AS level,
       coalesce((SELECT json_agg(pc.elo) FROM api.power_clubs pc
         WHERE pc.season_id=$1 AND pc.scope='clubs' AND pc.team_key <> $2
           AND pc.team_key IN (SELECT DISTINCT m.team_key FROM api.team_league_matches m
                               WHERE m.season_id=$1 AND m.competition_key=(SELECT competition_key FROM lg))), '[]'::json) AS opponent_elos`,
    [leaving.season_id, leaving.team_key],
  );
  const clubElo = clubInfo?.club_elo ?? null;
  const leagueMatches = clubInfo?.league_matches ?? null;
  const level = clubInfo?.level ?? null;
  if (clubElo === null || !level || !(level.teams > 1)) reject(404, "Donnée indisponible.");
  // Exact N-1 opponent Elos when available (eliminating Jensen's inequality), else league mean fallback.
  const oppList = Array.isArray(clubInfo?.opponent_elos) ? clubInfo.opponent_elos.filter((x) => Number.isFinite(Number(x))) : [];
  const opponents = (level.level * level.teams - clubElo) / (level.teams - 1);
  const oppTarget = oppList.length >= 2 ? oppList : opponents;
  // Measured goalkeepers contribute at GK_WEIGHT = 0.5 matching lineup.py's side_sums() / deviations().
  const gkScale = leaving.role === "goalkeeper" ? 0.5 : 1.0;
  const gain = replacePlayer(forecast, model.elo_per_unit, clubElo, oppTarget, coming.rate * gkScale, leaving.rate * gkScale);
  return {
    ...answer,
    club: { ...answer.club, elo: round(clubElo, 0), league: { id: level.competition_id, name: level.name, matches: leagueMatches, opponentsElo: round(opponents, 0) } },
    estimate: { rateGap: round(coming.rate - leaving.rate, 3), elo: round(gain.shift, 1), pointsPerMatch: round(gain.points, 3), pointsPerSeason: round(gain.points * leagueMatches, 1) },
  };
}

// The stages of a UEFA cup's projection (122), in order.
const CUP_STAGES = ["top8", "playoff", "out", "first", "second", "third", "fourth", "stay", "barrage", "relegated", "promoted",
  "next_a", "next_b", "next_c", "r64", "r32", "r16", "qf", "sf", "final", "win"];
const LEAGUE_PHASE = ["top8", "playoff", "out"];
const GROUP_PLACES = ["first", "second", "third", "fourth"];

/**
 * "league-phase" for a UEFA cup's league phase and bracket (122), "nations" for the Nations League's groups and
 * League A's knockout (125), "knockout" for a domestic cup's rounds (124), else null.
 */
export function cupFormat(stages) {
  if (!stages.size) return null;
  const any = (keys) => [...stages.values()].some((s) => keys.some((k) => s[k] > 0));
  return any(LEAGUE_PHASE) ? "league-phase" : any(GROUP_PLACES) ? "nations" : "knockout";
}

/** Each nation's group in the Nations League (125). */
export function groupsByTeam(rows) {
  return new Map(rows.map((r) => [r.team_key, r.group_name]));
}

/** Each club's Elo (rows: one per club, its latest season's), rounded: a knockout cup's level column (124). */
export function levelsByTeam(rows) {
  return new Map(rows.map((r) => [r.team_key, Math.round(r.elo)]));
}

/** Each club's opponent of a knockout cup's round in play: its first match still to play (124). */
export function roundOpponents(rows) {
  const out = new Map();
  for (const r of [...rows].sort((a, b) => String(a.day).localeCompare(String(b.day))))
    if (!out.has(r.team_key)) out.set(r.team_key, { id: r.opponent_id, name: r.opponent_name, imageUrl: r.opponent_image ?? null, home: Boolean(r.home) });
  return out;
}

/** Each club's share of every stage of a cup's projection, 0 for a stage it never reaches. */
export function cupStages(rows) {
  const out = new Map();
  for (const r of rows) {
    if (!out.has(r.team_key)) out.set(r.team_key, Object.fromEntries(CUP_STAGES.map((stage) => [stage, 0])));
    if (CUP_STAGES.includes(r.stage)) out.get(r.team_key)[r.stage] = round(r.probability, 4);
  }
  return out;
}

async function seasonProjection(read, params) {
  validateParams(params, ["competition", "season"]);
  const competition = params.get("competition"), season = params.get("season");
  if (!LEAGUE.test(competition || "") || !/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
  // Batched into one SQL snapshot (PERF-API-3: 7-8 serial/parallel queries -> 1).
  const [snap] = await read(
    `WITH ed AS MATERIALIZED (
       SELECT competition_season_id FROM api.edition_keys
       WHERE league_id=$1 AND season=$2
       ORDER BY competition_season_id DESC LIMIT 1
     ),
     teams AS MATERIALIZED (
       SELECT t.* FROM api.season_projections t
       WHERE t.competition_season_id=(SELECT competition_season_id FROM ed)
       ORDER BY t.projected_points DESC, t.name
     ),
     stages AS MATERIALIZED (
       SELECT s.team_key, s.stage, s.probability FROM api.cup_stage_odds s
       WHERE s.competition_season_id=(SELECT competition_season_id FROM ed)
     ),
     fmt AS MATERIALIZED (
       SELECT CASE
         WHEN NOT EXISTS (SELECT 1 FROM stages) THEN NULL
         WHEN EXISTS (SELECT 1 FROM stages WHERE stage IN ('top8','playoff','out') AND probability > 0) THEN 'league-phase'
         WHEN EXISTS (SELECT 1 FROM stages WHERE stage IN ('first','second','third','fourth') AND probability > 0) THEN 'nations'
         ELSE 'knockout'
       END AS kind
     )
     SELECT
       (SELECT competition_season_id FROM ed) AS competition_season_id,
       coalesce((SELECT jsonb_agg(to_jsonb(t) ORDER BY t.projected_points DESC, t.name) FROM teams t), '[]'::jsonb) AS teams,
       coalesce((SELECT jsonb_agg(jsonb_build_object('team_key', p.team_key, 'place', p.place, 'probability', p.probability))
         FROM api.season_projection_places p WHERE p.competition_season_id=(SELECT competition_season_id FROM ed)), '[]'::jsonb) AS places,
       coalesce((SELECT jsonb_agg(to_jsonb(f) ORDER BY f.kickoff_at NULLS LAST, f.match_key)
         FROM api.schedule_forecasts f WHERE f.competition_season_id=(SELECT competition_season_id FROM ed)), '[]'::jsonb) AS fixtures,
       coalesce((SELECT jsonb_agg(to_jsonb(s)) FROM stages s), '[]'::jsonb) AS stages,
       coalesce((SELECT jsonb_agg(jsonb_build_object('team_key', o.team_key, 'day', o.day, 'opponent_id', o.opponent_id,
         'opponent_name', o.opponent_name, 'opponent_image', o.opponent_image, 'home', o.home))
         FROM api.cup_round_opponents o
         WHERE (SELECT kind FROM fmt)='knockout' AND o.competition_season_id=(SELECT competition_season_id FROM ed)), '[]'::jsonb) AS opponents,
       coalesce((SELECT jsonb_agg(to_jsonb(l)) FROM (
         SELECT DISTINCT ON (pc.team_key) pc.team_key, pc.elo
         FROM api.power_clubs pc
         WHERE (SELECT kind FROM fmt) IN ('knockout','nations')
           AND pc.team_key=ANY(ARRAY(SELECT team_key FROM teams))
         ORDER BY pc.team_key, pc.season_id DESC
       ) l), '[]'::jsonb) AS levels,
       coalesce((SELECT jsonb_agg(jsonb_build_object('team_key', g.team_key, 'group_name', g.group_name))
         FROM api.cup_team_groups g
         WHERE (SELECT kind FROM fmt)='nations' AND g.competition_season_id=(SELECT competition_season_id FROM ed)), '[]'::jsonb) AS groups`,
    [competition, season],
  );
  if (!snap?.competition_season_id || !snap.teams?.length) reject(404, "Donnée indisponible.");
  const teams = snap.teams, places = snap.places || [], fixtures = snap.fixtures || [];
  const stages = cupStages(snap.stages || []);
  const format = cupFormat(stages);
  const opponents = format === "knockout" ? roundOpponents(snap.opponents || []) : new Map();
  const levels = format === "knockout" || format === "nations" ? levelsByTeam(snap.levels || []) : new Map();
  const groups = format === "nations" ? groupsByTeam(snap.groups || []) : new Map();
  const next = comingMatches(fixtures);
  // One share per place, 0 for a place the club never reached.
  const shares = new Map(teams.map((team) => [team.team_key, Array(teams.length).fill(0)]));
  for (const p of places) if (shares.has(p.team_key) && p.place <= teams.length) shares.get(p.team_key)[p.place - 1] = round(p.probability, 4);
  return {
    competition, season,
    model: { version: teams[0].model_version, fittedAt: iso(teams[0].fitted_at), replays: teams[0].simulations },
    teams: teams.map((team) => ({ id: team.team_id, name: team.name, imageUrl: team.image_url ?? null, played: team.played, points: team.points,
      projectedPoints: round(team.projected_points, 1), places: shares.get(team.team_key), next: next.get(team.team_key) ?? null,
      ...(stages.size ? { stages: stages.get(team.team_key) ?? cupStages([{ team_key: team.team_key }]).get(team.team_key) } : {}),
      ...(format === "knockout" ? { elo: levels.get(team.team_key) ?? null, opponent: opponents.get(team.team_key) ?? null } : {}),
      ...(format === "nations" ? { elo: levels.get(team.team_key) ?? null, group: groups.get(team.team_key) ?? null } : {}) })),
    // A UEFA cup of the league-phase format: its league phase, then its bracket (122); a domestic
    // cup: its rounds from the one in play, each club with its drawn opponent (124).
    ...(format ? { format } : {}),
  };
}

const COMING = 5;

/**
 * Each club's next COMING league matches: how many, how many at home, the mean strength
 * of the opponents (their Elo before the match), the points the forecasts give it, and
 * `rank`, 1 for the hardest run of opponents among the clubs with as many matches ahead.
 */
const COMING_HOME_ADVANTAGE = 65;

export function comingMatches(fixtures, count = COMING) {
  const runs = new Map();
  const add = (team, home, opponent, win, draw) => {
    const run = runs.get(team) ?? runs.set(team, { matches: 0, home: 0, level: 0, difficulty: 0, points: 0 }).get(team);
    if (run.matches >= count) return;
    run.matches++;
    run.home += home ? 1 : 0;
    run.level += opponent;
    run.difficulty += opponent + (home ? -COMING_HOME_ADVANTAGE : COMING_HOME_ADVANTAGE);
    run.points += 3 * win + draw;
  };
  for (const f of fixtures) {
    add(f.home_key, true, f.away_elo, f.home_win, f.draw);
    add(f.away_key, false, f.home_elo, f.away_win, f.draw);
  }
  const full = [...runs.values()].filter((run) => run.matches === count).map((run) => run.difficulty).sort((a, b) => b - a);
  return new Map([...runs].map(([team, run]) => [team, {
    matches: run.matches, home: run.home, opponentLevel: Math.round(run.level / run.matches),
    difficultyLevel: Math.round(run.difficulty / run.matches),
    expectedPoints: round(run.points, 1),
    rank: run.matches === count ? full.indexOf(run.difficulty) + 1 : null,
  }]));
}

const BREAKOUTS_SHOWN = 30;
// breakout.MODEL_VERSION (vega/breakout.py): a list computed under an earlier rule is not
// served as the present one's; it comes back when the season is computed again.
export const BREAKOUT_RULE = "breakout-v3";
const breakoutOf = (r) => ({ rank: r.rank, minutes: r.minutes, percentile: round(r.percentile, 1), regulars: r.regulars, role: r.role, position: ROLE_LABEL[r.role] ?? r.role });

/**
 * The season's players below the ranking's minutes who already play like its regulars
 * (vega/breakout.py): the first BREAKOUTS_SHOWN, each with the share of his role's
 * regulars his rate per 90 minutes is ahead of.
 */
async function breakouts(read, params) {
  validateParams(params, ["season"]);
  const season = params.get("season");
  if (!/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
  const [run] = await read(`SELECT * FROM api.breakout_runs WHERE season_id=${SEASON_KEY}`, [season]);
  if (!run || run.version !== BREAKOUT_RULE) reject(404, "Donnée indisponible.");
  const rows = await read(`SELECT * FROM api.player_breakouts WHERE season_id=${SEASON_KEY} ORDER BY rank LIMIT ${BREAKOUTS_SHOWN}`, [season]);
  return {
    season, computedAt: iso(run.computed_at), candidates: run.candidates, flagged: run.flagged,
    rows: rows.map((r) => ({ ...breakoutOf(r), playerId: r.player_id, name: r.name, imageUrl: r.image_url ?? null,
      teamId: r.team_id ?? null, team: r.team ?? null, teamImageUrl: r.team_image_url ?? null })),
  };
}

/**
 * A player's Vega score season by season (the player page's « Évolution de l'indice Vega »):
 * every season of the ranking he has a score in, oldest first.
 */
async function powerHistory(read, params) {
  validateParams(params, ["player"]);
  const id = params.get("player");
  if (!PLAYER.test(id || "")) reject(400, "Paramètre invalide.");
  const rows = await read(
    `SELECT season, rank, role_rank, role, team, score, index_season, minutes, matches, eligible, linked, universe, team_is_national, in_league
     FROM api.power_players WHERE player_key=api.internal_id('player',$1) AND score IS NOT NULL ORDER BY season`,
    [id],
  );
  if (!rows.length) reject(404, "Donnée indisponible.");
  return {
    id,
    seasons: rows.map((r) => ({
      season: r.season, score: round(r.score, 1), rank: r.rank ?? null, roleRank: r.role_rank ?? null,
      position: ROLE_LABEL[r.role] ?? r.role ?? null, team: r.team ?? null, minutes: r.minutes ?? null, matches: r.matches ?? null,
      provisional: provisionalReason(r) !== null,
    })),
  };
}

async function powerPlayer(read, params) {
  validateParams(params, ["season", "player"]);
  const season = params.get("season"), id = params.get("player");
  if (!/^\d{4}\/\d{4}$/.test(season || "") || !PLAYER.test(id || "")) reject(400, "Paramètre invalide.");
  const [snap] = await read(
    `WITH k AS MATERIALIZED (
       SELECT ${SEASON_KEY} AS season_id, api.internal_id('player',$2) AS player_key
     ),
     p AS MATERIALIZED (
       SELECT * FROM api.power_players
       WHERE season_id=(SELECT season_id FROM k) AND player_key=(SELECT player_key FROM k)
       LIMIT 1
     )
     SELECT
       (SELECT row_to_json(p) FROM p) AS power_row,
       coalesce((SELECT json_agg(row_to_json(r) ORDER BY r.minutes DESC, r.role)
         FROM api.power_player_roles r
         WHERE EXISTS (SELECT 1 FROM p)
           AND r.season_id=(SELECT season_id FROM k) AND r.player_key=(SELECT player_key FROM k)), '[]'::json) AS roles,
       (SELECT row_to_json(b) FROM api.player_breakouts b
         JOIN api.breakout_runs r ON r.season_id=b.season_id AND r.version=$3
         WHERE b.season_id=(SELECT season_id FROM k) AND b.player_key=(SELECT player_key FROM k)
         LIMIT 1) AS flag,
       (SELECT c.ranked FROM api.power_role_counts c
         WHERE c.season_id=(SELECT season_id FROM k)
           AND c.role=(SELECT role FROM p)
           AND c.universe=coalesce((SELECT universe FROM p), 'men')
         LIMIT 1) AS role_count`,
    [season, id, BREAKOUT_RULE],
  );
  const power = snap?.power_row ? formatPlayerPower(snap.power_row, snap.roles) : null;
  const flag = snap?.flag ?? null;
  // A player below the ranking's minutes has no ranking of his own, but may be flagged as a breakout.
  if (!power && !flag) reject(404, "Donnée indisponible.");
  const breakout = flag ? breakoutOf(flag) : null;
  if (!power) return { season, player: { id, breakout } };
  return { season, player: { id, ...power, roleCount: snap.role_count ?? null, breakout } };
}

// A match grade is shown from this many minutes, or below them when it is a full standard
// deviation from an ordinary match of the role (something worth noting happened).
const GRADE_MINUTES = 20;

async function matchGrades(read, params) {
  validateParams(params, ["match"]);
  const id = params.get("match");
  if (!MATCH.test(id || "")) reject(400, "Paramètre invalide.");
  // The match's grades, read where its statistics are (the edition's season, the match), each with the player's appearance (name, photo, team, goals), so a match the source rated no
  // one in still lists its best players.
  const rows = await read(
    `SELECT g.*, a.player_name AS name, a.image_url, a.team, a.goals, a.assists,
       f.home_team_id, f.away_team_id, f.home_raw_team_id, f.away_raw_team_id, f.home_name, f.away_name
     FROM api.match_detail_fixtures f JOIN api.match_grades g
       ON g.edition_season=f.season_id AND g.match_key=f.match_id
     LEFT JOIN api.player_appearances a
       ON a.season_id=f.season_id AND a.match_id=f.match_id AND a.player_id=api.internal_id('player',g.player_id)
     WHERE f.match_id=api.internal_id('match',$1)
     ORDER BY g.match_index DESC, g.player_id`,
    [id],
  );
  if (!rows.length) reject(404, "Donnée indisponible.");
  // The grades shown first, best first; the others after them, by minutes.
  const shown = (r) => r.minutes >= GRADE_MINUTES || Math.abs(r.match_index) >= 1;
  const ordered = [...rows.filter(shown), ...rows.filter((r) => !shown(r)).sort((a, b) => b.minutes - a.minutes)];
  // Standard competition tie-ranking (1, 1, 3) on equal match_index for visible grades.
  let seen = 0, lastRank = 0, lastIndex = null;
  return {
    match: id,
    grades: ordered.map((r) => {
      const visible = shown(r);
      const gradeExact = visible && Number.isFinite(r.grade) && r.grade >= 0 && r.grade <= 100 ? r.grade : null;
      let rank = null;
      if (visible) {
        seen++;
        const idx = Number(r.match_index);
        if (!(Number.isFinite(lastIndex) && Number.isFinite(idx) && Math.abs(idx - lastIndex) <= 1e-9)) {
          lastRank = seen;
          lastIndex = idx;
        }
        rank = lastRank;
      }
      const isHomeMerged = r.team_id != null && r.team_id === r.home_raw_team_id && r.home_team_id != null;
      const isAwayMerged = r.team_id != null && r.team_id === r.away_raw_team_id && r.away_team_id != null;
      const teamId = isHomeMerged ? r.home_team_id : isAwayMerged ? r.away_team_id : (r.team_id ?? null);
      const teamName = isHomeMerged ? (r.home_name ?? r.team ?? null) : isAwayMerged ? (r.away_name ?? r.team ?? null) : (r.team ?? null);
      return {
        playerId: r.player_id, teamId, name: r.name ?? null, imageUrl: r.image_url ?? null, team: teamName,
        role: r.role, position: ROLE_LABEL[r.role] ?? r.role, minutes: r.minutes, goals: r.goals ?? null, assists: r.assists ?? null,
        grade: visible ? round(r.grade, 1) : null, rank, gradeExact,
      };
    }),
  };
}

async function powerRanking(read, params) {
  validateParams(params, ["kind", "season", "limit", "scope", "page", "role", "universe"]);
  const kind = params.get("kind") ?? "players", season = params.get("season"), limitRaw = params.get("limit") ?? "30";
  if (!/^(players|clubs|nations)$/.test(kind) || !/^\d{4}\/\d{4}$/.test(season || "") || !/^[1-9]\d{0,2}$/.test(limitRaw) || Number(limitRaw) > 200)
    reject(400, "Paramètre invalide.");
  const limit = Number(limitRaw);
  if (kind === "players" && params.get("scope") === "all") return wholeRanking(read, params, season, limit);
  // The nations' world ranking (about 205 nations from 2021/22, FAILURE_MODES §51) is read a page at a time.
  const paged = kind === "nations" && params.has("page");
  if (params.has("scope") || (params.has("page") && !paged) || params.has("role") || params.has("universe")) reject(400, "Paramètre invalide.");
  if (paged && !/^[1-9]\d{0,3}$/.test(params.get("page"))) reject(400, "Paramètre invalide.");
  const page = paged ? Number(params.get("page")) : 1;
  if (kind === "players") {
    // The award race: the eligible players of a measured top division, numbered in their
    // order (`powerRank` is the player's rank among every ranked player; since
    // power-ranking-v5 every player who played has one, provisional below the minutes bar or
    // in a provisional league, and the race keeps the others).
    const rows = await read(
      // By the year's own index (index_season): last season's prior plays no part in the award race (power-ranking-v8).
      // Pick top-N keys via lean api.power_players_keys (agg.player_power_award_race) before joining display views.
      `WITH sk AS MATERIALIZED (SELECT season_id FROM api.season_keys WHERE season=$1),
       page_keys AS MATERIALIZED (
         SELECT k.season_id, k.player_key
         FROM api.power_players_keys k
         WHERE k.season_id=(SELECT season_id FROM sk) AND k.rank IS NOT NULL AND k.top_division AND k.eligible AND k.linked
         ORDER BY coalesce(k.index_season, k.index) DESC NULLS LAST, k.rank, k.player_key
         LIMIT $2
       )
       SELECT p.*, coalesce(rl.roles, '[]'::jsonb) AS role_rows
       FROM api.power_players p
       JOIN page_keys pk ON pk.season_id=p.season_id AND pk.player_key=p.player_key
       LEFT JOIN LATERAL (
         SELECT jsonb_agg(to_jsonb(r) ORDER BY r.minutes DESC, r.role) AS roles
         FROM api.power_player_roles r
         WHERE r.season_id=p.season_id AND r.player_key=p.player_key
       ) rl ON true
       ORDER BY coalesce(p.index_season, p.index) DESC NULLS LAST, p.rank, p.player_key`,
      [season, limit],
    );
    if (!rows.length) reject(404, "Donnée indisponible.");
    return {
      season, kind, method: { version: rows[0].method_version, computedAt: iso(rows[0].computed_at) },
      rows: rows.map((r, i) => ({
        rank: i + 1, playerId: r.player_id, name: r.name, imageUrl: r.image_url ?? null, teamId: r.team_id ?? null, team: r.team ?? null,
        teamImageUrl: r.team_image_url ?? null, position: ROLE_LABEL[r.role] ?? r.role, role: r.role, roleRank: r.role_rank, powerRank: r.rank,
        score: round(r.index_season == null ? r.score : 100 / (1 + 10 ** (-r.index_season / 4)), 1), index: round(r.index_season ?? r.index, 2),
        matches: r.matches, minutes: r.minutes,
        eligible: r.eligible !== false, measured: r.linked !== false, provisional: r.eligible === false || r.linked === false,
        contribution: round(r.total, 2), ownContribution: round(r.own_total, 2), clubLevel: round(r.level_total, 2), rate: round(r.rate, 3),
        contributionPercentile: round(r.total_percentile, 1), ratePercentile: round(r.rate_percentile, 1),
        blocks: blocksOf(r), roles: (r.role_rows || []).map(formatRoleEntry),
      })),
    };
  }
  const rows = await read(
    `WITH sk AS MATERIALIZED (SELECT season_id FROM api.season_keys WHERE season=$1),
     page_keys AS MATERIALIZED (
       SELECT k.season_id, k.team_key
       FROM api.power_clubs_keys k
       WHERE k.season_id=(SELECT season_id FROM sk) AND k.scope=$2
       ORDER BY k.rank, k.team_key LIMIT $3 OFFSET $4
     )
     SELECT c.*, ${kind === "nations" ? "(SELECT count(*)::int FROM api.power_clubs_keys k WHERE k.season_id=(SELECT season_id FROM sk) AND k.scope=$2)" : "NULL::integer"} AS total, (${REFERENCE_LEVEL}) AS reference_level
     FROM api.power_clubs c
     JOIN page_keys pk ON pk.season_id=c.season_id AND pk.team_key=c.team_key
     ORDER BY c.rank, c.team_key`,
    [season, kind, limit, (page - 1) * limit],
  );
  if (!rows.length) reject(404, "Donnée indisponible.");
  const reference = rows[0].reference_level ?? null;
  return {
    season, kind, method: { version: rows[0].method_version, computedAt: iso(rows[0].computed_at) },
    ...(kind === "clubs" ? { reference: round(reference, 1) } : { page, limit, total: rows[0].total }),
    rows: rows.map((r) => powerRow(kind, r, reference)),
  };
}

/** One row of the clubs' or the nations' power ranking. A club's score out of 100 is read against the clubs' leagues:
 * national teams have none; a nation's row says whether its place is provisional (§51). */
export function powerRow(kind, r, reference) {
  return {
    rank: r.rank, teamId: r.team_id, name: r.name, imageUrl: r.image_url ?? null, country: r.country ?? null,
    ...(kind === "clubs" ? { score: outOf100(r.elo, reference) } : {}), elo: round(r.elo, 1), eloChange: round(r.elo_change, 1), matches: r.matches, lastMatchAt: iso(r.last_match_at), ...clubSeason(r),
    ...(kind === "nations" ? { provisional: r.provisional === true } : {}),
  };
}

/**
 * The whole player ranking of a season (`scope=all`), for the Power Ranking page: every
 * ranked player of a universe (men by default, or women: their own ranking), optionally of
 * one role, in the ranking's order, a page of `limit` at a time. `rank` is the player's rank
 * in his universe; a provisional rank says why (provisionalReason).
 */
async function wholeRanking(read, params, season, limit) {
  const pageRaw = params.get("page") ?? "1", role = params.get("role"), universe = params.get("universe") ?? "men";
  if (!/^[1-9]\d{0,4}$/.test(pageRaw) || (role && !Object.hasOwn(ROLE_LABEL, role)) || !["men", "women"].includes(universe))
    reject(400, "Paramètre invalide.");
  const page = Number(pageRaw);
  const keyWhere = `season_id=(SELECT season_id FROM sk) AND rank IS NOT NULL AND universe=$2${role ? " AND role=$5" : ""}`;
  const values = [season, universe, limit, (page - 1) * limit, ...(role ? [role] : [])];
  // Lean key index-only scan for both page keys and scalar total before joining display views.
  const rows = await read(
    `WITH sk AS MATERIALIZED (SELECT season_id FROM api.season_keys WHERE season=$1),
     page_keys AS MATERIALIZED (
       SELECT season_id, player_key FROM api.power_players_keys
       WHERE ${keyWhere}
       ORDER BY ${role ? "role_rank" : "rank"}, player_key LIMIT $3 OFFSET $4
     )
     SELECT p.*, (SELECT count(*)::int FROM api.power_players_keys WHERE ${keyWhere}) AS total
     FROM api.power_players p
     JOIN page_keys pk ON pk.season_id=p.season_id AND pk.player_key=p.player_key
     ORDER BY ${role ? "p.role_rank" : "p.rank"}, p.player_key`,
    values,
  );
  let total = rows.length ? rows[0].total : 0;
  if (!rows.length) {
    if (page === 1) reject(404, "Donnée indisponible.");
    const [count] = await read(
      `WITH sk AS MATERIALIZED (SELECT season_id FROM api.season_keys WHERE season=$1)
       SELECT count(*)::int AS total FROM api.power_players_keys WHERE ${keyWhere.replace("$5", "$3")}`,
      [season, universe, ...(role ? [role] : [])],
    );
    total = count?.total || 0;
    if (!total) reject(404, "Donnée indisponible.");
  }
  return {
    season, kind: "players", scope: "all", universe, role: role ?? null, page, limit, total,
    method: rows.length ? { version: rows[0].method_version, computedAt: iso(rows[0].computed_at) } : null,
    rows: rows.map((r) => ({
      rank: r.rank, roleRank: r.role_rank, playerId: r.player_id, name: r.name, imageUrl: r.image_url ?? null, teamId: r.team_id ?? null,
      team: r.team ?? null, teamImageUrl: r.team_image_url ?? null, position: ROLE_LABEL[r.role] ?? r.role, role: r.role,
      score: round(r.score, 1), matches: r.matches, minutes: r.minutes, provisional: provisionalReason(r) !== null, provisionalReason: provisionalReason(r),
    })),
  };
}

// The level's nine positions (vega/level.py), in French.
export const POSITION_LABEL = {
  centre_forward: "Avant-centre", attacking_midfielder: "Milieu offensif", winger: "Ailier", wide_midfielder: "Milieu excentré",
  central_midfielder: "Milieu central", defensive_midfielder: "Milieu défensif", full_back: "Latéral / piston", centre_back: "Défenseur central",
  goalkeeper: "Gardien",
};
const LEVEL_BLOCKS = ["finishing", "creation", "progression", "defence", "retention"];
/** Why a level's rank is provisional, the first that holds: « minutes » (under the season's bar), « league » (men, a
 * league whose level is not measured), « keeper_data » (a keeper without goals prevented on half his minutes in goal:
 * his level is his starts and his club alone, Score Vega v9.1); else null. */
export const levelReason = (r) => (r.eligible === false ? "minutes" : r.universe !== "women" && r.linked === false ? "league"
  : r.measured === false ? "keeper_data" : null);

/** The players' level of a season, in the level's order, a page of `limit` at a time; optionally one position. */
async function levelRanking(read, params) {
  validateParams(params, ["season", "universe", "position", "limit", "page"]);
  const season = params.get("season"), universe = params.get("universe") ?? "men", position = params.get("position");
  const limitRaw = params.get("limit") ?? "50", pageRaw = params.get("page") ?? "1";
  if (!/^\d{4}\/\d{4}$/.test(season || "") || !["men", "women"].includes(universe) || (position !== null && !Object.hasOwn(POSITION_LABEL, position))
    || !/^[1-9]\d{0,2}$/.test(limitRaw) || Number(limitRaw) > 200 || !/^[1-9]\d{0,4}$/.test(pageRaw))
    reject(400, "Paramètre invalide.");
  const limit = Number(limitRaw), page = Number(pageRaw);
  const keyWhere = `season_id=(SELECT season_id FROM sk) AND universe=$2${position ? " AND position=$3" : ""}`;
  const values = [season, universe, ...(position ? [position] : [])];
  const cacheKey = `level|${season}|${universe}|${position || ""}`;
  const cached = getCachedTotal(cacheKey);
  const rows = await read(
    `WITH sk AS MATERIALIZED (SELECT season_id FROM api.season_keys WHERE season=$1),
     page_keys AS MATERIALIZED (
       SELECT season_id, player_key FROM api.player_levels_keys
       WHERE ${keyWhere}
       ORDER BY rank, player_key LIMIT $${values.length + 1} OFFSET $${values.length + 2}
     )
     SELECT p.*${cached ? "" : `, (SELECT count(*)::int FROM api.player_levels_keys WHERE ${keyWhere}) AS total`}
     FROM api.player_levels p
     JOIN page_keys pk ON pk.season_id=p.season_id AND pk.player_key=p.player_key
     ORDER BY p.rank, p.player_key`,
    [...values, limit, (page - 1) * limit],
  );
  let total, version, computedAt;
  if (rows.length) {
    version = rows[0].version;
    computedAt = iso(rows[0].computed_at);
    if (cached) {
      if (cached.version === version && cached.computedAt === computedAt) {
        total = cached.total;
      } else {
        const [fresh] = await read(
          `WITH sk AS MATERIALIZED (SELECT season_id FROM api.season_keys WHERE season=$1)
           SELECT count(*)::int AS total FROM api.player_levels_keys WHERE ${keyWhere}`,
          values,
        );
        total = fresh?.total ?? rows.length;
        setCachedTotal(cacheKey, { total, version, computedAt });
      }
    } else {
      total = rows[0].total;
      setCachedTotal(cacheKey, { total, version, computedAt });
    }
  } else {
    if (page === 1) reject(404, "Donnée indisponible.");
    const [count] = await read(
      `WITH sk AS MATERIALIZED (SELECT season_id FROM api.season_keys WHERE season=$1)
       SELECT count(*)::int AS total,
         (SELECT max(r.version) FROM api.level_run_times r WHERE r.season_id=(SELECT season_id FROM sk)
           AND EXISTS (SELECT 1 FROM api.player_levels_keys k WHERE k.season_id=r.season_id AND k.run_id=r.id)) AS version,
         (SELECT max(r.finished_at) FROM api.level_run_times r WHERE r.season_id=(SELECT season_id FROM sk)
           AND EXISTS (SELECT 1 FROM api.player_levels_keys k WHERE k.season_id=r.season_id AND k.run_id=r.id)) AS computed_at
       FROM api.player_levels_keys WHERE ${keyWhere}`,
      values,
    );
    if (!count?.total) reject(404, "Donnée indisponible.");
    total = count.total;
    version = count.version;
    computedAt = iso(count.computed_at);
    setCachedTotal(cacheKey, { total, version, computedAt });
  }
  return {
    season, universe, position: position ?? null, page, limit, total,
    method: { version, computedAt },
    rows: rows.map((r) => ({
      rank: r.rank, positionRank: r.position_rank, playerId: r.player_id, name: r.name, imageUrl: r.image_url ?? null, teamId: r.team_id ?? null,
      team: r.team ?? null, teamImageUrl: r.team_image_url ?? null, position: POSITION_LABEL[r.position] ?? r.position, positionKey: r.position,
      score: round(r.score, 1), level: round(r.level, 1), own: round(r.own, 1), club: round(r.club, 1), minutes: Math.round(r.minutes),
      provisional: levelReason(r) !== null, provisionalReason: levelReason(r),
    })),
  };
}

/** One player's level of a season: its parts, its position peer count, any breakout flag, and each position he played, the judged ones first. */
async function levelPlayer(read, params) {
  validateParams(params, ["season", "player"]);
  const season = params.get("season"), id = params.get("player");
  if (!/^\d{4}\/\d{4}$/.test(season || "") || !PLAYER.test(id || "")) reject(400, "Paramètre invalide.");
  const [snap] = await read(
    `WITH k AS MATERIALIZED (
       SELECT ${SEASON_KEY} AS season_id, api.internal_id('player',$2) AS player_key
     ),
     r AS MATERIALIZED (
       SELECT * FROM api.player_levels
       WHERE season_id=(SELECT season_id FROM k) AND player_key=(SELECT player_key FROM k)
       LIMIT 1
     )
     SELECT
       (SELECT row_to_json(r) FROM r) AS level_row,
       coalesce((SELECT json_agg(row_to_json(p) ORDER BY p.acquired DESC, p.share DESC NULLS LAST, p.minutes_two_seasons DESC, p.position)
         FROM api.player_level_positions p
         WHERE EXISTS (SELECT 1 FROM r)
           AND p.season_id=(SELECT season_id FROM k) AND p.player_key=(SELECT player_key FROM k)), '[]'::json) AS position_rows,
       (SELECT count(*)::int FROM api.player_levels_keys c
         WHERE EXISTS (SELECT 1 FROM r)
           AND c.season_id=(SELECT season_id FROM k)
           AND c.universe=(SELECT universe FROM r)
           AND c.position=(SELECT position FROM r)) AS position_count,
       (SELECT row_to_json(b) FROM api.player_breakouts b
         JOIN api.breakout_runs br ON br.season_id=b.season_id AND br.version=$3
         WHERE b.season_id=(SELECT season_id FROM k) AND b.player_key=(SELECT player_key FROM k)
         LIMIT 1) AS flag`,
    [season, id, BREAKOUT_RULE],
  );
  const r = snap?.level_row ?? null;
  const flag = snap?.flag ?? null;
  if (!r && !flag) reject(404, "Donnée indisponible.");
  const breakout = flag ? breakoutOf(flag) : null;
  if (!r) return { season, player: { id, breakout } };
  const positions = snap.position_rows || [];
  return {
    season, method: { version: r.version, computedAt: isoTs(r.computed_at) },
    player: {
      id, rank: r.rank, positionRank: r.position_rank, positionCount: snap.position_count ?? null,
      position: POSITION_LABEL[r.position] ?? r.position, positionKey: r.position,
      score: round(r.score, 1), level: round(r.level, 1), own: round(r.own, 1), blocks: round(r.blocks, 1), starts: round(r.starts, 1), club: round(r.club, 1),
      startShare: round(r.start_share, 3), minutes: Math.round(r.minutes), universe: r.universe, eligible: r.eligible !== false, linked: r.linked !== false,
      measured: r.measured !== false, provisional: levelReason(r) !== null, provisionalReason: levelReason(r),
      breakout,
      positions: positions.map((p) => ({
        position: POSITION_LABEL[p.position] ?? p.position, positionKey: p.position, judged: p.acquired, minutes: Math.round(p.minutes),
        minutesTwoSeasons: Math.round(p.minutes_two_seasons), share: round(p.share, 3), value: round(p.value, 1), level: round(p.level, 1),
        talents: p.acquired && LEVEL_BLOCKS.some((b) => p[b] != null) ? Object.fromEntries(LEVEL_BLOCKS.map((b) => [b, round(p[b], 2)])) : null,
      })),
    },
  };
}

/** A player's Score Vega level season by season, oldest first. */
async function levelHistory(read, params) {
  validateParams(params, ["player"]);
  const id = params.get("player");
  if (!PLAYER.test(id || "")) reject(400, "Paramètre invalide.");
  const rows = await read(
    `SELECT season, rank, position_rank, position, team, score, minutes, eligible, linked, measured, universe
     FROM api.player_levels WHERE player_key=api.internal_id('player',$1) AND score IS NOT NULL ORDER BY season`,
    [id],
  );
  if (!rows.length) reject(404, "Donnée indisponible.");
  return {
    id,
    seasons: rows.map((r) => ({
      season: r.season, score: round(r.score, 1), rank: r.rank ?? null, positionRank: r.position_rank ?? null, roleRank: r.position_rank ?? null,
      position: POSITION_LABEL[r.position] ?? r.position ?? null, positionKey: r.position ?? null, team: r.team ?? null,
      minutes: r.minutes != null ? Math.round(r.minutes) : null, provisional: levelReason(r) !== null, provisionalReason: levelReason(r),
    })),
  };
}

const AWARD_INDIVIDUAL_CENTER_Z = 1.5;
const AWARD_INDIVIDUAL_SCALE_Z = 1.8;
const AWARD_COLLECTIVE_SCALE_C_V21 = 0.85;
const AWARD_COLLECTIVE_SCALE_C_V22 = 1.0;
const AWARD_FAIR_PLAY_SCALE_Z = 1.8;
const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));

function awardCollectiveScaleC(version) {
  const m = typeof version === "string" ? /^vega-award-v(\d+)(?:\.(\d+))?/.exec(version) : null;
  if (m) {
    const major = Number(m[1]), minor = Number(m[2] ?? 0);
    if (major > 2 || (major === 2 && minor >= 2)) return AWARD_COLLECTIVE_SCALE_C_V22;
  }
  return AWARD_COLLECTIVE_SCALE_C_V21;
}

/** Bounded 0..100 sub-scores matching backend/vega/award.py (0.60 * I* + 0.30 * C* + 0.10 * F*).
 *  Prefers the persisted api.award_race columns (205_score_v10_and_award_v2.sql) when present,
 *  falling back cleanly to the bounded z_* formulas using run-level (individual_center_z,
 *  individual_scale_z, collective_scale_c, fair_play_scale_z) from run_settings/settings (02 §2.F, §5 #6). */
export function awardCriteriaScores(r = {}, settings = null) {
  const finiteNum = (v, { positive = false } = {}) => {
    if (v == null || v === "") return null;
    const n = Number(v);
    if (!Number.isFinite(n)) return null;
    if (positive && n <= 0) return null;
    return n;
  };
  const meta = settings && typeof settings === "object"
    ? settings
    : (r.run_settings && typeof r.run_settings === "object"
      ? r.run_settings
      : (r.settings && typeof r.settings === "object" ? r.settings : null));
  const centerZ = finiteNum(meta?.individual_center_z) ?? AWARD_INDIVIDUAL_CENTER_Z;
  const scaleZ = finiteNum(meta?.individual_scale_z, { positive: true }) ?? AWARD_INDIVIDUAL_SCALE_Z;
  const fpScaleZ = finiteNum(meta?.fair_play_scale_z, { positive: true }) ?? AWARD_FAIR_PLAY_SCALE_Z;
  const scaleC = finiteNum(meta?.collective_scale_c, { positive: true }) ?? awardCollectiveScaleC(r.version);

  const persistedUnit = (v) => {
    if (v == null) return null;
    const n = Number(v);
    return Number.isFinite(n) && n >= 0 && n <= 1 ? round(100 * n, 1) : null;
  };

  const persistedIndividual = persistedUnit(r.individual_score);
  const persistedCollective = persistedUnit(r.collective_score);
  const persistedFairPlay = persistedUnit(r.fair_play_score);
  const hasPersisted =
    persistedIndividual !== null || persistedCollective !== null || persistedFairPlay !== null;

  let individualScore = persistedIndividual;
  if (individualScore === null) {
    const zI = r.z_individual == null ? null : Number(r.z_individual);
    if (zI != null && Number.isFinite(zI)) {
      individualScore = round(100 / (1 + Math.exp(-clamp((zI - centerZ) / scaleZ, -30, 30))), 1);
    }
  }

  let collectiveScore = persistedCollective;
  if (collectiveScore === null) {
    const zC = r.z_collective == null ? null : Number(r.z_collective);
    const rawC = r.collective == null ? null : Number(r.collective);
    if (zC != null && Number.isFinite(zC) && zC >= 0 && zC <= 1) {
      collectiveScore = round(100 * zC, 1);
    } else if (rawC != null && Number.isFinite(rawC)) {
      collectiveScore = round(rawC > 0 ? 100 * (1 - Math.exp(-rawC / scaleC)) : 0, 1);
    }
  }

  const fpMin = r.fair_play_minutes == null ? null : Number(r.fair_play_minutes);
  // Migration 205 backfilled fair_play_covered with DEFAULT false on pre-v2 legacy rows where
  // persisted sub-scores remain null; only treat fair_play_covered=false as authoritative when
  // persisted sub-scores are present.
  const fairPlayCovered =
    hasPersisted && typeof r.fair_play_covered === "boolean"
      ? r.fair_play_covered
      : r.fair_play_covered === true || (fpMin != null && Number.isFinite(fpMin) && fpMin > 0);
  const fpMode = meta?.fair_play_mode === "asymmetric_v3" ? "asymmetric_v3" : "symmetric_v3";
  let fairPlayScore = persistedFairPlay;
  if (fairPlayScore === null) {
    const zF = r.z_fair_play == null ? null : Number(r.z_fair_play);
    if ((hasPersisted && r.fair_play_covered === false) || (fpMin != null && Number.isFinite(fpMin) && !fairPlayCovered)) {
      fairPlayScore = 50;
    } else if (zF != null && Number.isFinite(zF)) {
      if (fpMode === "asymmetric_v3") {
        fairPlayScore = zF >= 0
          ? round(100 * (0.5 + 0.08 * Math.tanh(zF / 3.6)), 1)
          : round(100 / (1 + Math.exp(-clamp(zF / fpScaleZ, -30, 30))), 1);
      } else {
        fairPlayScore = round(100 / (1 + Math.exp(-clamp(zF / fpScaleZ, -30, 30))), 1);
      }
    }
  }

  return { individualScore, collectiveScore, fairPlayScore, fairPlayCovered };
}

/** The Ballon d'Or race on the level of a season (§60): its ranked players, a page of `limit` at a time. */
async function awardRanking(read, params) {
  validateParams(params, ["season", "limit", "page"]);
  const season = params.get("season"), limitRaw = params.get("limit") ?? "30", pageRaw = params.get("page") ?? "1";
  if (!/^\d{4}\/\d{4}$/.test(season || "") || !/^[1-9]\d{0,2}$/.test(limitRaw) || Number(limitRaw) > 200 || !/^[1-9]\d{0,4}$/.test(pageRaw))
    reject(400, "Paramètre invalide.");
  const limit = Number(limitRaw), page = Number(pageRaw);
  const keyWhere = "season_id=(SELECT season_id FROM sk) AND rank IS NOT NULL";
  const cacheKey = `award|${season}`;
  const cached = getCachedTotal(cacheKey);
  const rows = await read(
    `WITH sk AS MATERIALIZED (SELECT season_id FROM api.season_keys WHERE season=$1),
     page_keys AS MATERIALIZED (
       SELECT season_id, player_key FROM api.award_race_keys
       WHERE ${keyWhere}
       ORDER BY rank, player_key LIMIT $2 OFFSET $3
     )
     SELECT p.*${cached ? "" : `, (SELECT count(*)::int FROM api.award_race_keys WHERE ${keyWhere}) AS total`}
     FROM api.award_race p
     JOIN page_keys pk ON pk.season_id=p.season_id AND pk.player_key=p.player_key
     ORDER BY p.rank, p.player_key`,
    [season, limit, (page - 1) * limit],
  );
  let total, version, computedAt;
  if (rows.length) {
    version = rows[0].version;
    computedAt = iso(rows[0].computed_at);
    if (cached) {
      if (cached.version === version && cached.computedAt === computedAt) {
        total = cached.total;
      } else {
        const [fresh] = await read(
          `WITH sk AS MATERIALIZED (SELECT season_id FROM api.season_keys WHERE season=$1)
           SELECT count(*)::int AS total FROM api.award_race_keys WHERE ${keyWhere}`,
          [season],
        );
        total = fresh?.total ?? rows.length;
        setCachedTotal(cacheKey, { total, version, computedAt });
      }
    } else {
      total = rows[0].total;
      setCachedTotal(cacheKey, { total, version, computedAt });
    }
  } else {
    if (page === 1) reject(404, "Donnée indisponible.");
    const [count] = await read(
      `WITH sk AS MATERIALIZED (SELECT season_id FROM api.season_keys WHERE season=$1)
       SELECT count(*)::int AS total,
         (SELECT max(r.version) FROM api.award_run_times r WHERE r.season_id=(SELECT season_id FROM sk)
           AND EXISTS (SELECT 1 FROM api.award_race_keys k WHERE k.season_id=r.season_id AND k.run_id=r.id)) AS version,
         (SELECT max(r.finished_at) FROM api.award_run_times r WHERE r.season_id=(SELECT season_id FROM sk)
           AND EXISTS (SELECT 1 FROM api.award_race_keys k WHERE k.season_id=r.season_id AND k.run_id=r.id)) AS computed_at
       FROM api.award_race_keys WHERE ${keyWhere}`,
      [season],
    );
    if (!count?.total) reject(404, "Donnée indisponible.");
    total = count.total;
    version = count.version;
    computedAt = iso(count.computed_at);
    setCachedTotal(cacheKey, { total, version, computedAt });
  }
  return {
    season, page, limit, total, method: { version, computedAt },
    rows: rows.map((r) => ({
      rank: r.rank, playerId: r.player_id, name: r.name, imageUrl: r.image_url ?? null, teamId: r.team_id ?? null, team: r.team ?? null,
      teamImageUrl: r.team_image_url ?? null, position: POSITION_LABEL[r.position] ?? r.position, score: round(r.score, 1),
      individual: round(r.individual, 1), collective: round(r.collective, 2), fairPlay: round(r.fair_play, 2), level: round(r.level, 1),
      ...awardCriteriaScores(r),
    })),
  };
}

/** One player's Ballon d'Or race of a season: his parts and their z, his cards, his rank or his reason, his honours. */
async function awardPlayer(read, params) {
  validateParams(params, ["season", "player"]);
  const season = params.get("season"), id = params.get("player");
  if (!/^\d{4}\/\d{4}$/.test(season || "") || !PLAYER.test(id || "")) reject(400, "Paramètre invalide.");
  const [r] = await read(
    `SELECT r.*,
       coalesce((SELECT json_agg(row_to_json(h) ORDER BY h.value DESC, h.competition, h.team_id)
         FROM api.award_honours h
         WHERE h.season_id=r.season_id AND h.player_key=r.player_key), '[]'::json) AS honour_rows
     FROM api.award_race r
     WHERE r.season_id=${SEASON_KEY} AND r.player_key=api.internal_id('player',$2)`,
    [season, id],
  );
  if (!r) reject(404, "Donnée indisponible.");
  const honours = r.honour_rows;
  return {
    season, method: { version: r.version, computedAt: iso(r.computed_at) },
    player: {
      id, rank: r.rank, reason: r.reason ?? null, position: POSITION_LABEL[r.position] ?? r.position, positionKey: r.position,
      teamId: r.team_id ?? null, team: r.team ?? null, score: round(r.score, 1), individual: round(r.individual, 1), collective: round(r.collective, 2),
      fairPlay: round(r.fair_play, 2), level: round(r.level, 1), zIndividual: round(r.z_individual, 2), zCollective: round(r.z_collective, 2),
      zFairPlay: round(r.z_fair_play, 2), ...awardCriteriaScores(r), cardPoints: r.card_points, fairPlayMinutes: Math.round(r.fair_play_minutes),
      eligible: r.eligible !== false, linked: r.linked !== false, topDivision: r.top_division !== false, measured: r.measured !== false,
      honours: honours.map((h) => ({
        competition: h.competition, teamId: h.team_id, team: h.team, kind: h.kind, reached: h.reached ?? null, leagueRank: h.league_rank ?? null,
        progress: round(h.progress, 3), factor: round(h.factor, 3), prestige: round(h.prestige, 2), share: round(h.share, 3), value: round(h.value, 3),
        reason: h.reason ?? null,
      })),
    },
  };
}

/** A league edition's competition_season_id from its public id and season, or a 404. */
async function editionOf(read, params) {
  const competition = params.get("competition"), season = params.get("season");
  if (!LEAGUE.test(competition || "") || !/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
  const [edition] = await read("SELECT competition_season_id FROM api.edition_keys WHERE league_id=$1 AND season=$2 ORDER BY competition_season_id DESC LIMIT 1", [competition, season]);
  if (!edition) reject(404, "Donnée indisponible.");
  return { competition, season, edition: edition.competition_season_id };
}

const roundOf = (r) => ({
  key: r.round_key, label: r.label, status: r.status, closedAt: iso(r.closed_at), matches: r.matches, played: r.played, excused: r.excused,
  start: iso(r.window_start), end: iso(r.window_end),
});

/**
 * A league edition's matchweeks (vega/rounds.py), in order, and the latest closed one: a
 * round closes once its matches are over (a postponed match never blocks it); « amended »
 * when a late match of a closed round was played since.
 */
async function leagueRounds(read, params) {
  validateParams(params, ["competition", "season"]);
  const { competition, season, edition } = await editionOf(read, params);
  const rows = await read("SELECT * FROM api.league_rounds WHERE competition_season_id=$1 ORDER BY window_start, round_key", [edition]);
  if (!rows.length) reject(404, "Donnée indisponible.");
  const closed = rows.filter((r) => r.status !== "open");
  return { competition, season, rounds: rows.map(roundOf), latest: closed.length ? closed[closed.length - 1].round_key : null };
}

// The race the round's card shows: its first ten; race=all serves it whole (VI-44).
export const RACE_CARD = 10;

/** A round's race rows as asked: the card's first ten (mode null) or all of them ("all"); any other value is refused. */
export function roundRace(rows, mode) {
  if (mode !== null && mode !== "all") reject(400, "Paramètre invalide.");
  return { rows: mode === "all" ? rows : rows.slice(0, RACE_CARD), total: rows.length };
}

/**
 * One closed round of a league (the latest by default): its Team of the Round, the best
 * eleven by Vega's match grades in the formation that fits them best, and the league's
 * Player of the Season race after it (the shrunk mean grade of the season), both frozen at
 * the round's closure. The race is its first ten unless race=all; raceTotal counts all of it.
 */
async function leagueRound(read, params) {
  validateParams(params, ["competition", "season", "round", "race"]);
  // The parameters' own form before any statement (FAILURE_MODES_OPTIMISATIONS.md GH137A-y): a malformed round or race
  // is a 400 without the base, even for an edition the base does not hold.
  const key = params.get("round");
  if (key !== null && !/^(r\d{1,9}|w\d{4}-\d{2}-\d{2})$/.test(key)) reject(400, "Paramètre invalide.");
  const mode = params.get("race");
  roundRace([], mode);
  const competition = params.get("competition"), season = params.get("season");
  if (!LEAGUE.test(competition || "") || !/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
  const [current] = await read(
    `WITH ed AS MATERIALIZED (
       SELECT competition_season_id FROM api.edition_keys
       WHERE league_id=$1 AND season=$2
       ORDER BY competition_season_id DESC LIMIT 1
     ),
     cur AS MATERIALIZED (
       ${key
         ? "SELECT * FROM api.league_rounds WHERE competition_season_id=(SELECT competition_season_id FROM ed) AND round_key=$3 AND status<>'open'"
         : "SELECT * FROM api.league_rounds WHERE competition_season_id=(SELECT competition_season_id FROM ed) AND status<>'open' ORDER BY window_start DESC, round_key DESC LIMIT 1"}
     )
     SELECT cur.*,
       coalesce((SELECT json_agg(row_to_json(t) ORDER BY t.slot)
         FROM api.round_teams t
         WHERE t.competition_season_id=cur.competition_season_id AND t.round_key=cur.round_key), '[]'::json) AS team_rows,
       coalesce((SELECT json_agg(row_to_json(r) ORDER BY r.rank)
         FROM api.round_season_race r
         WHERE r.competition_season_id=cur.competition_season_id AND r.round_key=cur.round_key), '[]'::json) AS race_rows
     FROM cur`,
    key ? [competition, season, key] : [competition, season],
  );
  if (!current) reject(404, "Donnée indisponible.");
  const team = current.team_rows;
  const race = current.race_rows;
  const person = (r) => ({ playerId: r.player_id, name: r.player_name, imageUrl: r.image_url ?? null, teamId: r.team_id ?? null, team: r.team ?? null,
    teamImageUrl: r.team_image_url ?? null });
  const served = roundRace(race, mode);
  return {
    competition, season, round: roundOf(current),
    team: team.length
      ? { formation: team[0].formation, players: team.map((r) => ({ slot: r.slot, line: r.line, slotRole: r.slot_role, position: ROLE_LABEL[r.role] ?? r.role,
          ...person(r), matchId: r.match_id, minutes: r.minutes, grade: round(r.grade, 1) })) }
      : null,
    race: served.rows.map((r) => ({ rank: r.rank, ...person(r), grade: round(r.score ?? r.grade, 1), matches: r.matches, minutes: r.minutes })),
    raceTotal: served.total,
  };
}

/**
 * What became of each club of a finished league edition, read from the next season: a
 * European competition, a promotion or a relegation (api.league_team_fates). An edition
 * without a next season in the base has none ({}): its table keeps the league's rules.
 */
async function teamFates(read, params) {
  validateParams(params, ["competition", "season"]);
  const { competition, season, edition } = await editionOf(read, params);
  const rows = await read("SELECT team_id, fate FROM api.league_team_fates WHERE competition_season_id=$1 AND fate IS NOT NULL", [edition]);
  return { competition, season, teams: Object.fromEntries(rows.map((r) => [r.team_id, r.fate])) };
}

/** The catalogue's index: every edition, and how many clubs are linked to a ranking. */
async function rankingIndex(read, params) {
  validate(params, {});
  const [{ editions: rawEditions, linked }] = await read(
    `SELECT
       coalesce((SELECT json_agg(row_to_json(e) ORDER BY e.kind DESC, e.edition DESC)
         FROM api.ranking_editions e), '[]'::json) AS editions,
       (SELECT count(*)::int FROM api.club_links) AS linked`,
  );
  const editions = rawEditions.map((e) => ({
    ...e,
    retrieved_at: tsDate(e.retrieved_at),
    source_updated_at: tsDate(e.source_updated_at),
  }));
  const retrieved = editions.map((e) => iso(e.retrieved_at)).filter(Boolean).sort();
  return {
    schemaVersion: 1,
    retrievedAt: retrieved.at(-1) ?? null,
    editions: editions.map(indexEdition),
    errors: [],
    notes: {
      "uefa-associations": "Association club coefficients, not national-team strength.",
      historicalDates: "UEFA period is a season ending year, not a known publication date. SportsAPI updatedAt is a source refresh timestamp, not an official edition date.",
    },
    clubMapping: { linked },
  };
}

async function clubRanking(read, params) {
  const p = validate(params, { club: TEAM });
  const [link] = await read("SELECT * FROM api.club_links WHERE team_id=$1", [p.club]);
  if (!link) return { rows: null };
  const editions = await read("SELECT * FROM api.ranking_editions WHERE kind='uefa-clubs' AND provider='UEFA' ORDER BY edition DESC");
  const rows = await read(
    `SELECT r.* FROM api.ranking_entries r JOIN api.ranking_editions e ON e.edition_id=r.edition_id
     WHERE e.kind='uefa-clubs' AND r.internal_team_id=$1`,
    [link.internal_team_id],
  );
  const byEdition = new Map(rows.map((r) => [r.edition_id, r]));
  return {
    rows: editions.map((e) => {
      const row = byEdition.get(e.edition_id);
      return { edition: indexEdition(e), row: row ? rankingRow("uefa-clubs", row) : null };
    }),
  };
}

async function clubLinks(read, params) {
  const p = validate(params, { club: TEAM });
  const [link] = await read("SELECT * FROM api.club_links WHERE team_id=$1", [p.club]);
  return {
    links: link
      ? { [p.club]: { clubName: link.club_name, countryCode: link.country_code, entityId: link.entity_id, method: link.method, rankingName: link.ranking_name } }
      : {},
  };
}

async function edition(read, params) {
  const p = validate(params, { kind: /^(uefa-clubs|uefa-associations|fifa-men)$/, edition: /^\d{4}(?:-\d{2}-\d{2})?$/ });
  return editionBody(read, p.kind, p.edition);
}

const associations = (read, params) => editionBody(read, "uefa-associations", validate(params, { year: /^\d{4}$/ }).year);

export function createRankingRoute(read, { versioned = createDataVersions(read) } = {}) {
  return async (req, path, params) => {
    const serve = (build) => versioned(req, params, RANKING_SPECS[path], (guarded) => build(guarded, params));
    if (path === "/api/rankings/power") return serve(powerRanking);
    if (path === "/api/rankings/power/player") return serve(powerPlayer);
    if (path === "/api/rankings/power/history") return serve(powerHistory);
    if (path === "/api/rankings/level") return serve(levelRanking);
    if (path === "/api/rankings/level/player") return serve(levelPlayer);
    if (path === "/api/rankings/level/history") return serve(levelHistory);
    if (path === "/api/rankings/award") return serve(awardRanking);
    if (path === "/api/rankings/award/player") return serve(awardPlayer);
    if (path === "/api/rankings/leagues") return serve(leagueLevels);
    if (path === "/api/rankings/breakouts") return serve(breakouts);
    if (path === "/api/rankings/match") return serve(matchGrades);
    if (path === "/api/rankings/rounds") return serve(leagueRounds);
    if (path === "/api/rankings/round") return serve(leagueRound);
    if (path === "/api/rankings/fates") return serve(teamFates);
    if (path === "/api/forecasts/match") return serve(matchForecast);
    if (path === "/api/forecasts/odds") return serve(matchOdds);
    if (path === "/api/forecasts/season") return serve(seasonProjection);
    if (path === "/api/forecasts/live") return serve(liveProbability);
    if (path === "/api/forecasts/swap") return serve(swap);
    if (path === "/api/rankings/index") return serve(rankingIndex);
    if (path === "/api/rankings/edition") return serve(edition);
    if (path === "/api/rankings/associations") return serve(associations);
    if (path === "/api/rankings/club") return serve(clubRanking);
    if (path === "/api/club-links") return serve(clubLinks);
    return null;
  };
}
