/**
 * GET /api/players/{id}, GET /api/teams/{id} and GET /api/competitions — the profiles and
 * the competition catalogue the site reads today through the legacy provider proxy
 * (`{data}`; legacy /api/pitchapi/players/{id}, /teams/{id}, /leagues), from
 * api.player_profiles, api.team_profiles (031) and api.competitions (016).
 *
 * GET /api/players/{id}/partners?season= — the player's passing partners of a season
 * (api.player_pass_partners, 079): the passes given to and received from each team-mate
 * in the pass networks, the most exchanged first.
 *
 * GET /api/players/{id}/similar?season= — the players whose whole statistical profile of
 * the season is the closest to his (vega/embedding.py, 081): the nearest on the learnt
 * axes, each with a similarity from 100 (the same profile) to 0 (as far as his median
 * distance to the season's other players).
 *
 * GET /api/teams/{id}/similar?season=&league= — the clubs whose style of play is the closest,
 * across every league of the base (123, VI-22): 100 less the mean distance between the two
 * clubs' centiles on the ten style axes, each club placed among its own league's clubs, less
 * LEAGUE_GAP_COST per point of the two leagues' gap on the league strength scale beyond
 * LEAGUE_GAP_FREE: a club dominating a much weaker league does not pass for a club of a strong
 * one. The clubs' own level never counts. `league` narrows the pool to one league, whatever its
 * level, with the same numbers. Each club with its league, its place, its record, its closest axes.
 *
 * GET /api/teams/{id}/substitutions?season= — what followed the club's first change of each
 * finished match (082): the points the score then would have given against the points
 * taken, by the state of the score at that moment, and its most decisive substitutes.
 *
 * GET /api/players/{id}/return — the absence the player is coming back from, when he is in
 * the middle of a return (vega/returns.py, 087): its length, his minutes since against his
 * usual ones, and the base's curve for an absence of that length.
 * GET /api/players/{id}/halves?season= — the player's season by half (083): his minutes
 * and totals in first halves and in second halves, on his complete halves (129; null without
 * one), and `coverage`: each metric on the halves of finished matches he played that publish
 * it, `{sum, count, minutes}` (sum null when none does), with the halves the totals leave out
 * (137). 404 only without a played half of a finished match in the season.
 * GET /api/teams/{id}/age-profile?season= — minutes played by age on the match date.
 * GET /api/teams/{id}/passing?season= — the club's most used passing triangle and its most
 * linked pair, from the season's pass networks (083).
 * GET /api/players/{id}/faced?season= — a goalkeeper's shots on target faced in the season
 * (092): how many, the goals they were expected to give once struck, the goals they gave,
 * and his place among the keepers who faced enough of them.
 * GET /api/players/{id}/actions?season= — the source's action values of the player's league
 * season (vega/actions.py, 089): each per 90 minutes of that league, with its rank and
 * percentile among the players of his role there when they are enough to place him.
 *
 * GET /api/teams/{id}/squad?season= — the club record's squad (117): its value, its top 18's,
 * the players' average age and number, the day it was read, and its place by value among the
 * clubs of its league that have one, once three quarters of them do.
 * GET /api/players/{id}/physical?season= — the player's tracked matches (117), per competition:
 * his figures per 90 minutes and the median of his match top speeds, each placed among the
 * players of his role tracked there for 450 minutes or more.
 * GET /api/players/{id}/style?season= — where he acts (his activity maps summed by third and
 * side), the foot he shoots with and his share of his team's passes in its pass networks,
 * placed among the players of his role in his league (117).
 *
 * GET /api/players/{id}/injuries — the player's injuries once they were read, most recent first (116, 160), with his
 * suspensions in the same list and shape (`kind: "suspension"`, 174).
 * GET /api/teams/{id}/absences — the club's current injured and suspended players (174, FAILURE_MODES.md §59): `squad`
 * counts the members of its current Transfermarkt squad and those whose absences were read (45 days or less), `asOf` is
 * the oldest of those reads; each absence names its player, kind, label, start, expected return, matches missed and,
 * for a suspension, the matches remaining and the competition. 404 only for an unknown team.
 *
 * GET /api/matches/{id}/absences — each side's injured and suspended players on the day of a match that has kicked off
 * (181, FAILURE_MODES.md § 79): `on` the match day, each side `{ team, asOf, squad, absences }` in the shape of
 * /api/teams/{id}/absences, read as of that day (the squad of the match's season, the episodes over it, never a player
 * on its sheet; `matchesRemaining` null). 404 for an unknown match and one not started (its status `not_started`
 * and its kick-off to come: its card reads the teams').
 *
 * GET /api/players/{id}/transfers — the player's transfers once they were read, oldest first
 * (135): the date, the kind (transfer, free, loan, loan_return, internal; null when the
 * provider gives none), the fee when it is known, the club left and the club joined. A club
 * of ours carries its id, our name and its crest; another one the provider's name alone; a
 * club nobody names, or a name that is no club (« Without Club », « Retired »), is null. GET /api/player-market-values names each valuation's club the
 * same way (`club`), when it is known.
 *
 * Differences with the legacy read: a field without a value is omitted; a competition
 * carries no `is_free` (a plan of the source, not a fact of the competition); team
 * profiles are served (legacy: none was kept).
 */
import { createHash } from "node:crypto";
import { matchesEtag, reject, send, validateParams } from "../http.mjs";
import { createDataVersions } from "../data-versions.mjs";
import { ROLE_LABEL } from "./rankings.mjs";

const PLAYER = /^\/api\/players\/(p_(?:[A-Za-z0-9]{6}|v\d{7}))$/;
// The club profile declarations supply both their matchers and the cold-read coverage check.
const clubProfileSuffixes = {
  TEAM: "", CLUB_SIMILAR: "/similar", PASSING: "/passing", AGE_PROFILE: "/age-profile",
  TEAM_ABSENCES: "/absences", SQUAD: "/squad", CHANGES: "/substitutions",
};
export const CLUB_PROFILE_SUFFIXES = Object.values(clubProfileSuffixes);
const { TEAM, CLUB_SIMILAR, PASSING, AGE_PROFILE, TEAM_ABSENCES, SQUAD, CHANGES } = Object.fromEntries(
  Object.entries(clubProfileSuffixes).map(([name, suffix]) => [name, new RegExp(String.raw`^/api/teams/(t_(?:[A-Za-z0-9]{6}|v\d{7}))${suffix}$`)]),
);
const PARTNERS = /^\/api\/players\/(p_(?:[A-Za-z0-9]{6}|v\d{7}))\/partners$/;
const PARTNER_COUNT = 5;
const SIMILAR = /^\/api\/players\/(p_(?:[A-Za-z0-9]{6}|v\d{7}))\/similar$/;
const SIMILAR_COUNT = 8;
const LEAGUE = /^l_(?:[A-Za-z0-9]{6}|v\d{7})$/;
// Style axes (vega/models.py TEAM_SIMILARITY_AXES) and the site's name of each (club-scout.js).
const STYLE_AXES = {
  possession_pct: "possession", field_tilt_pct: "fieldTilt", directness_pct: "directness", ppda_approx: "ppda",
  crosses_pm: "crosses", set_share_pct: "setShare", def_actions_adj: "defActions", xg_pm: "xg", xga_pm: "xga",
  pass_accuracy_pct: "passAccuracy",
};
// The cost of a league gap on the league strength scale (Elo points): free up to 50, then 0.15
// point of similarity per point. Measured on 17 November 2026: a window cut at 125 let Ecuador's
// champion lead Paris's list, then dropped it when the levels moved by 3 points; this cost
// keeps LaLiga, Serie A and the Bundesliga for Arsenal and sends the leaders of much weaker
// leagues down for Paris, with no threshold.
export const LEAGUE_GAP_FREE = 50, LEAGUE_GAP_COST = 0.15;
// A league ranks a club once it has this many clubs; an axis counts on this many matches.
const LEAGUE_CLUBS = 10, AXIS_MATCHES = 5, CLUB_SIMILAR_COUNT = 10;
const DIMENSIONS = 10;
const SQUARES = Array.from({ length: DIMENSIONS }, (_, i) => `power(o.e${i + 1}-me.e${i + 1},2)`).join("+");

const RETURN = /^\/api\/players\/(p_(?:[A-Za-z0-9]{6}|v\d{7}))\/return$/;
const HALVES = /^\/api\/players\/(p_(?:[A-Za-z0-9]{6}|v\d{7}))\/halves$/;
const ACTIONS = /^\/api\/players\/(p_(?:[A-Za-z0-9]{6}|v\d{7}))\/actions$/;
const FACED = /^\/api\/players\/(p_(?:[A-Za-z0-9]{6}|v\d{7}))\/faced$/;
// GET /api/players/{id}/injuries: a player's injuries and suspensions, most recent first (api.player_injuries, 116;
// api.player_suspensions, 174).
const INJURIES = /^\/api\/players\/(p_(?:[A-Za-z0-9]{6}|v\d{7}))\/injuries$/;
// GET /api/teams/{id}/absences: a club's current injured and suspended players (api.team_absences, 174).
// GET /api/matches/{id}/absences: a match's absent players on its day (api.match_absences, 181).
const MATCH_ABSENCES = /^\/api\/matches\/(m_(?:[A-Za-z0-9]{6}|v\d{7}))\/absences$/;
// GET /api/players/{id}/transfers: a player's transfers, oldest first (api.player_transfers, 135).
const TRANSFERS = /^\/api\/players\/(p_(?:[A-Za-z0-9]{6}|v\d{7}))\/transfers$/;
// Share of a league's clubs with a squad value before a club's rank among them is given.
export const SQUAD_RANKED = 0.75;
const PHYSICAL = /^\/api\/players\/(p_(?:[A-Za-z0-9]{6}|v\d{7}))\/physical$/;
const STYLE = /^\/api\/players\/(p_(?:[A-Za-z0-9]{6}|v\d{7}))\/style$/;
// Shots on target a keeper must have faced in the season to be placed among the others.
export const FACED_MIN_SHOTS = 30;
// Empirical Bayes prior shots pulling small-sample keeper GSAA/100 toward 0 (GH #411 / VI-215).
export const KEEPER_PRIOR_SHOTS = 60;

/**
 * A keeper's shots faced and his place: goals prevented are the expected goals of the
 * shots once struck less the goals they gave; exposes both raw `per100` and empirical-Bayes
 * shrunk `shrunkPer100 = 100 * (xgot - goals) / (shots + KEEPER_PRIOR_SHOTS)`.
 * `rows`: [{own, shots, goals, xgot}].
 */
export function keeperStanding(rows, min = FACED_MIN_SHOTS) {
  const own = rows.find((r) => r.own);
  if (!own || !(own.shots > 0)) return null;
  const rate = (r) => (r.xgot - r.goals) / r.shots;
  const shrunk = (r) => (r.xgot - r.goals) / (r.shots + KEEPER_PRIOR_SHOTS);
  const round = (v, d) => Math.round(v * 10 ** d) / 10 ** d;
  const out = {
    shots: own.shots, goals: own.goals, xgot: round(own.xgot, 2),
    prevented: round(own.xgot - own.goals, 2),
    per100: round(100 * rate(own), 1),
    shrunkPer100: round(100 * shrunk(own), 1),
  };
  if (own.shots >= min) {
    const field = rows.filter((r) => r.shots >= min);
    out.rank = 1 + field.filter((r) => shrunk(r) > shrunk(own)).length;
    out.keepers = field.length;
  }
  return out;
}
// The source's three totals, and the two parts it gives of two of them.
const ACTION_VALUES = [["vaep", true], ["pv", true], ["xt", false]];
// Only what the source publishes per half: it gives no chances created or expected assists there.
const HALF_FIELDS = ["matches", "minutes", "goals", "shots", "xg", "touches_box", "dribbles", "passes", "touches", "duels_won", "tackles", "recoveries"];
// The metrics among them, each with its own coverage (api.player_half_coverage, 137).
const HALF_METRICS = HALF_FIELDS.slice(2);

/**
 * The three players of a club who exchange the most passes: among the trios whose three
 * pairs all exchanged passes, the one with the largest total; and the most linked pair.
 * `pairs`: [{a, b, passes}] with a < b.
 */
export function passingTriangle(pairs) {
  const links = new Map(), players = new Set();
  let pair = null;
  for (const p of pairs) {
    if (!(p.passes > 0)) continue;
    links.set(`${p.a}:${p.b}`, p.passes);
    players.add(p.a).add(p.b);
    if (!pair || p.passes > pair.passes || (p.passes === pair.passes && (p.a < pair.players[0] || (p.a === pair.players[0] && p.b < pair.players[1]))))
      pair = { players: [p.a, p.b], passes: p.passes };
  }
  const ids = [...players].sort((x, y) => x - y);
  const of = (x, y) => links.get(`${x}:${y}`) ?? 0;
  let triangle = null;
  for (let i = 0; i < ids.length; i++)
    for (let j = i + 1; j < ids.length; j++) {
      const ab = of(ids[i], ids[j]);
      if (!ab) continue;
      for (let k = j + 1; k < ids.length; k++) {
        const ac = of(ids[i], ids[k]), bc = of(ids[j], ids[k]);
        if (!ac || !bc) continue;
        const passes = ab + ac + bc;
        if (!triangle || passes > triangle.passes) triangle = { players: [ids[i], ids[j], ids[k]], passes };
      }
    }
  return { triangle, pair };
}

const SUBSTITUTES_SHOWN = 3;
const pointsOf = (scored, conceded) => (scored > conceded ? 3 : scored === conceded ? 1 : 0);

/**
 * Strictly descriptive post-first-substitution score evolution (non-causal, GH #410 / VI-214):
 * records the points implied by the score at the club's first change vs the final score,
 * split by match state at the first change. Does NOT claim a causal effect of substitutions.
 */
export function changeImpact(rows) {
  const state = () => ({ matches: 0, pointsThen: 0, points: 0 });
  const out = {
    framing: "descriptive_non_causal",
    matches: 0, pointsThen: 0, points: 0, gained: 0, minute: null,
    leading: state(), level: state(), behind: state(),
  };
  let minutes = 0, timed = 0;
  for (const r of rows) {
    if (!r.complete) continue;
    const then = pointsOf(r.goals_for_then, r.goals_against_then), final = pointsOf(r.goals_for, r.goals_against);
    const bucket = out[then === 3 ? "leading" : then === 1 ? "level" : "behind"];
    for (const target of [out, bucket]) {
      target.matches++;
      target.pointsThen += then;
      target.points += final;
    }
    if (Number.isFinite(r.change_minute)) {
      minutes += r.change_minute;
      timed++;
    }
  }
  out.gained = out.points - out.pointsThen;
  out.minute = timed ? Math.round(minutes / timed) : null;
  return out;
}

/** 100 for the same profile, 0 from the median distance between the player and the others. */
export const similarity = (distance, median) => (median > 0 ? Math.max(0, Math.round(100 * (1 - distance / median))) : 0);
const put = (o, k, v) => (v === null || v === undefined ? o : ((o[k] = v), o));
/** transfermarkt.py NO_CLUB: provider names that are no club (a player without one, retired,
 * unknown or on a break), in the reader's comparison form. A test keeps the two lists equal. */
export const NO_CLUB = ["withoutclub", "retired", "unknown", "careerbreak", "vereinslos", "karriereende", "unbekannt", "pause"];
const comparable = (name) => name.normalize("NFKD").toLowerCase().replace(/[^a-z0-9]/g, "");
/** A club as the transfers and the valuations name it: null when nobody names it, or when
 * the provider's name is no club. */
const namedClub = (id, name, image) =>
  name && (id || !NO_CLUB.includes(comparable(name))) ? put(put(put({}, "id", id), "name", name), "image_url", image) : null;

/**
 * The « Remplaçant » read (VI-39): GET /api/players/{id}/similar?season=&limit=[&maxAge=][&maxValue=].
 * The whole season's cohort is searched; the filters apply before the limit and only players
 * closer than the median distance are kept. The similarity and `compared` are measured on the
 * unfiltered cohort, so a filter never moves a score; `matched` counts what the filters keep.
 * Each player, the reference included, with his age, value, season grade and profile axes
 * (api.player_replacement_facts, api.player_profile_axes, 161).
 */
const REPLACEMENT_PARAMS = ["limit", "maxAge", "maxValue"];
export const REPLACEMENT_LIMIT = 50, REPLACEMENT_DEFAULT = 20;
const AXES = ["construction", "creation", "percussion", "defense", "finishing"];
const boundedInt = (raw, low, high) => {
  if (raw === null) return null;
  if (!/^\d{1,12}$/.test(raw) || Number(raw) < low || Number(raw) > high) reject(400, "Paramètre invalide.");
  return Number(raw);
};
const PERSON = `p.player_id, p.name, p.image_url, p.minutes, p.role, p.team_id, p.team, p.score,
  x.age, x.value_eur, x.value_date, x.grade, ${AXES.map((a) => `a.${a}`).join(", ")}`;
// Laterals kept apart (OFFSET 0), so each view is read for the listed players only: joined
// plainly, the planner built the facts and axes of every season's players first (30 s on the
// 2026/2027 base, 20 Nov 2026).
const keyed = (view, alias) => `SELECT * FROM ${view} v WHERE v.season_id=${alias}.season_id AND v.player_key=${alias}.player_key OFFSET 0`;
const PERSON_JOINS = (alias) => `CROSS JOIN LATERAL (${keyed("api.player_embedding_people", alias)}) p
  CROSS JOIN LATERAL (${keyed("api.player_replacement_facts", alias)}) x
  LEFT JOIN LATERAL (${keyed("api.player_profile_axes", alias)}) a ON true`;
function person(r) {
  const row = { id: r.player_id, name: r.name, minutes: r.minutes };
  put(row, "image_url", r.image_url);
  put(row, "role", r.role);
  put(row, "position", r.role ? (ROLE_LABEL[r.role] ?? r.role) : null);
  if (r.team_id) row.team = { id: r.team_id, name: r.team };
  put(row, "score", r.score === null || r.score === undefined ? null : Math.round(r.score * 10) / 10);
  put(row, "age", r.age);
  put(row, "value_eur", r.value_eur);
  put(row, "value_date", r.value_date);
  put(row, "grade", r.grade === null || r.grade === undefined ? null : Math.round(r.grade));
  if (AXES.some((a) => r[a] !== null && r[a] !== undefined))
    row.axes = Object.fromEntries(AXES.map((a) => [a, r[a] === null || r[a] === undefined ? null : Math.round(r[a])]));
  return row;
}
// Compatibility with the replaced player's team (VI-40, docs/calculs/05-joueurs/
// 13-remplacant-compatibilite-equipe.md): the FIT_GATE closest in profile, less his team-mates,
// ranked by Σ weight × component ÷ Σ weights of the known components, less LEAGUE_GAP_COST per
// point of a weaker league beyond LEAGUE_GAP_FREE (agg.player_team_fit, team_fit.py, 162).
export const FIT_WEIGHTS = { profile: 40, role: 20, style: 15, defense: 10, effort: 10, discipline: 5 };
export const FIT_GATE = 300, FIT_MIN_SHARES = 4, FIT_MIN_STYLE = 5;
const SHARE_KEYS = [["touches", "touches"], ["passes", "passes"], ["final_third", "finalThird"], ["chances", "chances"], ["shots", "shots"], ["defensive", "defensive"]];
const known = (v) => v !== null && v !== undefined && Number.isFinite(Number(v));
const gapOf = (a, b, min) => {
  const pairs = a.map((v, i) => [v, b[i]]).filter(([x, y]) => known(x) && known(y));
  return pairs.length >= min ? 100 - pairs.reduce((sum, [x, y]) => sum + Math.abs(x - y), 0) / pairs.length : null;
};
const notBelow = (ref, cand) => (known(ref) && known(cand) ? 100 - Math.max(0, ref - cand) : null);
/** Each club's style in the league edition where it has the most matches, and that league's level. */
function clubStyles(rows) {
  const editions = new Map();
  for (const r of rows) {
    const key = `${r.team_key}:${r.competition_season_id}`;
    if (!editions.has(key)) editions.set(key, { team: r.team_key, covered: 0, level: r.league_level, centiles: {} });
    const e = editions.get(key);
    e.covered += Number(r.covered_matches) || 0;
    e.centiles[r.metric_key] = r.percentile;
  }
  const best = new Map();
  for (const e of editions.values()) if (!best.has(e.team) || e.covered > best.get(e.team).covered) best.set(e.team, e);
  return best;
}
const styleVector = (style) => Object.keys(STYLE_AXES).map((k) => style?.centiles[k]);
export function compatibility(similarityValue, ref, cand, refStyle, candStyle) {
  const parts = {
    profile: similarityValue,
    role: ref && cand ? gapOf(SHARE_KEYS.map(([k]) => ref[`role_${k}`]), SHARE_KEYS.map(([k]) => cand[`role_${k}`]), FIT_MIN_SHARES) : null,
    style: refStyle && candStyle ? gapOf(styleVector(refStyle), styleVector(candStyle), FIT_MIN_STYLE) : null,
    defense: notBelow(ref?.defensive, cand?.defensive),
    effort: notBelow(ref?.effort, cand?.effort),
    discipline: notBelow(ref?.discipline, cand?.discipline),
  };
  // Positive similarity core (profile, role, style) is renormalized across its available axes;
  // one-sided `notBelow` checks (defense, effort, discipline) apply pure deficit penalties
  // `(w / 100) * (100 - part)` so missing optional tracking (`effort` outside Premier League)
  // never inflates or deflates the score by +2..+5 points.
  const coreKeys = ["profile", "role", "style"];
  const guardKeys = ["defense", "effort", "discipline"];
  let coreWeight = 0, coreTotal = 0;
  for (const k of coreKeys) {
    if (parts[k] !== null) {
      coreWeight += FIT_WEIGHTS[k];
      coreTotal += FIT_WEIGHTS[k] * parts[k];
    }
  }
  const coreScore = coreWeight > 0 ? coreTotal / coreWeight : 0;
  const totalBudget = Object.values(FIT_WEIGHTS).reduce((s, w) => s + w, 0);
  let deficitPenalty = 0;
  for (const k of guardKeys) {
    if (parts[k] !== null) deficitPenalty += (FIT_WEIGHTS[k] / totalBudget) * (100 - parts[k]);
  }
  const gap = known(refStyle?.level) && known(candStyle?.level) ? Math.round(refStyle.level - candStyle.level) : null;
  const leaguePenalty = gap !== null ? Math.max(0, gap - LEAGUE_GAP_FREE) * LEAGUE_GAP_COST : 0;
  const exact = Math.max(0, coreScore - deficitPenalty - leaguePenalty);
  const fit = { score: Math.max(0, Math.round(exact)) };
  for (const k of Object.keys(FIT_WEIGHTS)) fit[k] = parts[k] === null ? null : Math.round(parts[k]);
  // The gap is returned only when it costs points (a weaker league beyond LEAGUE_GAP_FREE).
  return { fit, exact, levelGap: gap !== null && gap > LEAGUE_GAP_FREE ? gap : null };
}
const round = (v, d) => (known(v) ? Math.round(Number(v) * 10 ** d) / 10 ** d : null);
/** What the comparison panel shows of a player in his team. */
function teamContext(row, style, teamName) {
  if (!row) return undefined;
  const context = { team: { id: row.team_id, name: teamName } };
  context.shares = Object.fromEntries(SHARE_KEYS.map(([k, name]) => [name, round(row[`share_${k}`], 3)]));
  for (const [key, value] of [["defensive", row.defensive], ["defensiveP90", round(row.defensive_p90, 1)], ["effort", row.effort],
    ["distanceP90", round(row.distance_p90, 0)], ["runningP90", round(row.running_p90, 0)], ["sprintsP90", round(row.sprints_p90, 1)],
    ["discipline", row.discipline], ["foulsP90", round(row.fouls_p90, 2)], ["cardPointsP90", round(row.card_points_p90, 2)]])
    put(context, key, value);
  if (style) context.style = Object.fromEntries(Object.entries(STYLE_AXES).map(([k, name]) => [name, style.centiles[k] ?? null]));
  return context;
}

async function replacements(read, id, params) {
  validateParams(params, ["season", ...REPLACEMENT_PARAMS]);
  const season = params.get("season");
  if (!/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
  const limit = boundedInt(params.get("limit"), 1, REPLACEMENT_LIMIT) ?? REPLACEMENT_DEFAULT;
  const maxAge = boundedInt(params.get("maxAge"), 15, 45);
  const maxValue = boundedInt(params.get("maxValue"), 1, 1e12);
  // Batched snapshot: Query 1 computes the gate (unfiltered never touches replacement facts/ages/values, GH305-d/e)
  // plus player_team_fit + team_identities (zero api.public_id) + styles; Query 2 loads PERSON_JOINS for reference
  // and the top `limit` candidates together (PERF-API-3: 7 -> 3 total statements).
  const queryParams = [id, season];
  const factJoins = [];
  if (maxAge !== null) {
    queryParams.push(maxAge);
    factJoins.push(`JOIN api.player_replacement_ages a ON a.season_id=c.season_id AND a.player_key=c.player_key AND a.age <= $${queryParams.length}::int`);
  }
  if (maxValue !== null) {
    queryParams.push(maxValue);
    factJoins.push(`JOIN api.player_replacement_values v ON v.season_id=c.season_id AND v.player_key=c.player_key AND v.value_eur <= $${queryParams.length}::float8`);
  }
  const [snap] = await read(
    `WITH me AS MATERIALIZED (
       SELECT * FROM api.player_embedding_vectors
       WHERE season_id=(SELECT k.season_id FROM api.season_keys k WHERE k.season=$2) AND player_key=api.internal_id('player',$1)
     ),
     ref_fit AS MATERIALIZED (
       SELECT me.season_id AS season_key, me.player_key, t.team_key AS fit_team
       FROM me LEFT JOIN LATERAL (${keyed("api.player_team_fit", "me")}) t ON true
     ),
     d AS (
       SELECT o.season_id, o.player_key, sqrt(${SQUARES}) AS distance FROM api.player_embedding_vectors o
       JOIN me ON o.season_id=me.season_id AND o.women=me.women AND o.subspace=me.subspace AND o.player_key<>me.player_key
     ),
     m AS MATERIALIZED (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY distance) AS median, count(*)::int AS players FROM d),
     c AS MATERIALIZED (
       SELECT d.season_id, d.player_key, d.distance FROM d CROSS JOIN m
       WHERE d.distance < m.median
         AND ((SELECT fit_team FROM ref_fit) IS NULL OR NOT EXISTS (
           SELECT 1 FROM api.player_team_fit t
           WHERE t.season_id=d.season_id AND t.player_key=d.player_key AND t.team_key=(SELECT fit_team FROM ref_fit)))
     ),
     f AS MATERIALIZED (
       SELECT c.season_id, c.player_key, c.distance FROM c
       ${factJoins.join("\n       ")}
     ),
     n AS MATERIALIZED (SELECT * FROM f ORDER BY distance, player_key LIMIT ${FIT_GATE}),
     keys AS (SELECT player_key FROM me UNION ALL SELECT player_key FROM n),
     fits_raw AS MATERIALIZED (
       SELECT ft.*, ti.team_id, ti.name AS team_name
       FROM api.player_team_fit ft
       LEFT JOIN api.team_identities ti ON ti.team_key=ft.team_key
       WHERE ft.season_id=(SELECT season_id FROM me)
         AND ft.player_key=ANY(ARRAY(SELECT player_key FROM keys))
     ),
     styles_raw AS (
       SELECT team_key, competition_season_id, metric_key, percentile, covered_matches, league_level
       FROM api.team_style_centiles
       WHERE season_id=(SELECT season_id FROM me)
         AND team_key=ANY(ARRAY(SELECT DISTINCT team_key FROM fits_raw WHERE team_key IS NOT NULL))
         AND NOT women
     )
     SELECT
       (SELECT season_key FROM ref_fit) AS season_key,
       (SELECT player_key FROM ref_fit) AS player_key,
       (SELECT median FROM m) AS median,
       (SELECT players FROM m) AS compared,
       (SELECT count(*)::int FROM f) AS matched,
       coalesce((SELECT jsonb_agg(jsonb_build_object('player_key', n.player_key, 'distance', n.distance) ORDER BY n.distance, n.player_key) FROM n), '[]'::jsonb) AS candidates,
       coalesce((SELECT jsonb_agg(to_jsonb(fr)) FROM fits_raw fr), '[]'::jsonb) AS fits,
       coalesce((SELECT jsonb_agg(to_jsonb(sr)) FROM styles_raw sr), '[]'::jsonb) AS styles`,
    queryParams,
  );
  if (snap?.player_key == null) reject(404, "Donnée indisponible.");
  const seasonKey = snap.season_key;
  const refKey = snap.player_key;
  const median = snap.median;
  const candidates = (snap.candidates || []).map((r) => ({ ...r, median }));
  const fits = new Map((snap.fits || []).map((r) => [r.player_key, r]));
  const styles = (snap.styles || []).length ? clubStyles(snap.styles) : new Map();
  const refFit = fits.get(refKey);
  const refStyle = refFit ? styles.get(refFit.team_key) : undefined;
  const ranked = candidates
    .map((r) => {
      const row = fits.get(r.player_key), value = similarity(r.distance, r.median);
      return { r, row, similarity: value, ...compatibility(value, refFit, row, refStyle, row && styles.get(row.team_key)) };
    })
    .sort((a, b) => b.exact - a.exact || a.r.distance - b.r.distance || a.r.player_key - b.r.player_key)
    .slice(0, limit);
  const people = new Map((await read(
    `SELECT ${PERSON}, n.player_key FROM (SELECT $1::smallint AS season_id, k AS player_key FROM unnest($2::int[]) k) n ${PERSON_JOINS("n")}`,
    [seasonKey, [refKey, ...ranked.map((c) => c.r.player_key)]],
  )).map((r) => [r.player_key, r]));
  const reference = people.get(refKey);
  if (!reference) reject(404, "Donnée indisponible.");
  const withContext = (row, fit) => {
    const context = teamContext(fit, fit && styles.get(fit.team_key), fit?.team_name);
    return context ? { ...row, context } : row;
  };
  return {
    id, season, compared: snap.compared ?? 0, matched: snap.matched ?? 0,
    reference: withContext(person(reference), refFit),
    similar: ranked.filter((c) => people.has(c.r.player_key)).map((c) =>
      withContext(put({ ...person(people.get(c.r.player_key)), similarity: c.similarity, fit: c.fit }, "levelGap", c.levelGap), c.row)),
  };
}

// Each other path's statements' relations (FAILURE_MODES_OPTIMISATIONS.md GH137A): its validator is their data version, read
// before the answer. The body ({ data }) and its former tag (W/"profile-v1-<SHA-256 of data>") are unchanged.
const SEASON = "api.season_keys", ID = "api.internal_id", PUBLIC = "api.public_id";
const profile = (reads, extra = {}) => ({ family: "profile", data: true, ttl: 300, maxBytes: 2 * 1024 * 1024, reads, ...extra });
const PEOPLE = ["api.player_embedding_vectors", "api.player_embedding_people", SEASON, ID];
/** The declaration of a path of this route, in the order the route reads them; null for a path it does not serve. */
export function profileSpec(path, params) {
  if (SQUAD.test(path)) return profile(["api.club_squad", SEASON, ID]);
  if (PHYSICAL.test(path)) return profile(["api.player_physical_matches", "api.competition_physical_peers", SEASON, ID]);
  if (STYLE.test(path)) return profile(["api.player_zones", "api.player_shot_profile", "api.player_pass_share", SEASON, ID]);
  if (INJURIES.test(path)) return profile(["api.player_injuries", "api.player_suspensions", "api.player_injury_reads", ID]);
  // Its own statement reads current_date (a member's injuries read 45 days ago at most).
  if (TEAM_ABSENCES.test(path)) return profile(["api.team_keys", "api.team_absence_players", "api.team_absences", ID], { clock: "day" });
  if (MATCH_ABSENCES.test(path)) return profile(["api.match_detail_fixtures", "api.match_absence_players", "api.match_absences", ID]);
  if (PARTNERS.test(path)) return profile(["api.player_pass_partners", SEASON, ID]);
  if (RETURN.test(path)) return profile(["api.player_returns", "api.return_curves", ID]);
  if (HALVES.test(path)) return profile(["api.player_half_coverage", "api.player_half_totals", SEASON, ID]);
  if (FACED.test(path)) return profile(["api.keeper_shot_totals", SEASON, ID]);
  if (ACTIONS.test(path)) return profile(["api.player_action_values", SEASON, ID]);
  if (AGE_PROFILE.test(path)) return profile(["api.club_age_minutes", SEASON, ID]);
  if (PASSING.test(path)) return profile(["api.team_pass_edges", "api.player_identities", SEASON, ID]);
  if (CHANGES.test(path)) return profile(["api.team_change_matches", "api.team_substitute_matches", "api.player_identities", SEASON, ID]);
  if (CLUB_SIMILAR.test(path)) return profile(["api.team_style_centiles", "api.team_profiles", "api.team_season", PUBLIC, SEASON, ID]);
  if (SIMILAR.test(path) && REPLACEMENT_PARAMS.some((key) => params.has(key)))
    return profile([...PEOPLE, "api.player_replacement_facts", "api.player_replacement_ages", "api.player_replacement_values",
      "api.player_profile_axes", "api.player_team_fit", "api.team_style_centiles", "api.team_identities"]);
  if (SIMILAR.test(path)) return profile(PEOPLE);
  if (path === "/api/player-market-values") return profile(["api.player_market_values", ID]);
  if (path === "/api/players/facts-coverage") return profile(["api.player_fact_coverage"]);
  if (PLAYER.test(path)) return profile(["api.player_profiles", ID]);
  if (TEAM.test(path)) return profile(["api.team_profiles", ID]);
  if (path === "/api/competitions") return profile(["api.competitions"]);
  return null;
}

// A role's players, and its line where the role has too few to place anyone (fewer than
// ROLE_PEERS); goalkeepers are only ever compared with goalkeepers.
export const ROLE_PEERS = 30;
const LINE = { goalkeeper: "G", centre_back: "D", full_back: "D", defensive_midfielder: "M", central_midfielder: "M", winger: "A", centre_forward: "A" };
const PEERS_LABEL = {
  centre_forward: "avant-centres", winger: "ailiers et milieux offensifs", central_midfielder: "milieux centraux",
  defensive_midfielder: "milieux défensifs", full_back: "latéraux", centre_back: "défenseurs centraux", goalkeeper: "gardiens",
  G: "gardiens", D: "défenseurs", M: "milieux", A: "attaquants",
};

/** The players a player of `role` is placed among: his role's, or his line's when it has too few. */
export function roleCohort(rows, role, min = ROLE_PEERS) {
  if (!role || !LINE[role]) return null;
  const own = rows.filter((r) => r.role === role);
  if (own.length >= min) return { scope: "role", key: role, label: PEERS_LABEL[role], rows: own };
  const line = rows.filter((r) => LINE[r.role] === LINE[role]);
  return { scope: "line", key: LINE[role], label: PEERS_LABEL[LINE[role]], rows: line };
}

/** Share of `values` below `value`, ties counted half, from 0 to 100; null without a value. */
export function centileOf(values, value) {
  if (value == null || !values.length) return null;
  let below = 0, same = 0;
  for (const v of values) if (v < value) below++; else if (v === value) same++;
  return Math.round((100 * (below + same / 2)) / values.length);
}

const quantile = (sorted, q) => {
  if (!sorted.length) return null;
  const at = (sorted.length - 1) * q, low = Math.floor(at);
  return sorted[low] + (sorted[Math.min(low + 1, sorted.length - 1)] - sorted[low]) * (at - low);
};
const round1 = (v) => (v == null ? null : Math.round(v * 10) / 10);

// Tracked figures: per 90 minutes (distances in metres), and the median of match top speeds.
export const PHYSICAL_METRICS = ["distance", "running", "sprinting", "walking", "sprints", "topSpeed"];
export const PHYSICAL_MINUTES = 450;
const PLACE_MIN = 10;

/** A player's figures of one competition from his tracked matches, as the peers' read gives them. */
export function physicalTotals(games) {
  const per90 = (key) => {
    const kept = games.filter((g) => g[key] != null);
    const minutes = kept.reduce((t, g) => t + g.minutes, 0);
    return minutes ? (90 * kept.reduce((t, g) => t + g[key], 0)) / minutes : null;
  };
  const speeds = games.map((g) => g.topSpeed).filter((v) => v != null).sort((a, b) => a - b);
  return {
    minutes: games.reduce((t, g) => t + g.minutes, 0),
    distance: per90("distance"), running: per90("running"), sprinting: per90("sprinting"), walking: per90("walking"), sprints: per90("sprints"),
    topSpeed: quantile(speeds, 0.5), maxSpeed: speeds.length ? speeds[speeds.length - 1] : null,
  };
}

/** One competition's block: the player's figures, each placed among his role's tracked players. */
export function physicalBlock({ name, games, peers, role }) {
  const own = physicalTotals(games);
  const cohort = roleCohort(peers.filter((p) => p.minutes >= PHYSICAL_MINUTES), role);
  const placed = own.minutes >= PHYSICAL_MINUTES && cohort && cohort.rows.length >= PLACE_MIN;
  const column = { distance: "distance_m", running: "running_m", sprinting: "sprinting_m", walking: "walking_m", sprints: "sprints", topSpeed: "top_speed_kmh" };
  const metrics = PHYSICAL_METRICS.map((key) => {
    const values = (cohort?.rows || []).map((r) => r[column[key]]).filter((v) => v != null).sort((a, b) => a - b);
    return {
      key, value: round1(own[key]),
      percentile: placed && values.length >= PLACE_MIN ? centileOf(values, own[key]) : null,
      p10: round1(quantile(values, 0.1)), p25: round1(quantile(values, 0.25)), median: round1(quantile(values, 0.5)),
      p75: round1(quantile(values, 0.75)), p90: round1(quantile(values, 0.9)),
    };
  });
  const first = peers[0];
  return {
    name, matches: games.length, minutes: own.minutes, maxSpeed: round1(own.maxSpeed),
    tracked: first?.tracked ?? null, finished: first?.finished ?? null,
    cohort: cohort && placed ? { scope: cohort.scope, key: cohort.key, label: cohort.label, players: cohort.rows.length } : null,
    metrics,
    games: games.map((g) => ({ date: g.date, opponent: g.opponent, minutes: g.minutes, distance: round1(g.distance),
      walking: round1(g.walking), sprints: g.sprints, topSpeed: round1(g.topSpeed) })),
  };
}

/** His share of his team's passes in the networks he is in, placed among his role's players. */
export function passShare(rows, playerKey, min = 5) {
  const share = (r) => (r.total > 0 ? r.received / r.total : null);
  const me = rows.find((r) => r.player_id === playerKey);
  if (!me || me.networks < min) return null;
  const cohort = roleCohort(rows.filter((r) => r.networks >= min), me.role);
  const values = (cohort?.rows || []).map(share).filter((v) => v != null);
  return {
    competition: me.competition_name, networks: me.networks, received: me.received, total: me.total,
    share: Math.round(1000 * share(me)) / 10,
    percentile: cohort && values.length >= PLACE_MIN ? centileOf(values, share(me)) : null,
    cohort: cohort && values.length >= PLACE_MIN ? { scope: cohort.scope, key: cohort.key, label: cohort.label, players: values.length } : null,
  };
}

const seasonParam = (params) => {
  validateParams(params, ["season"]);
  const season = params.get("season");
  if (!/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
  return season;
};
const SEASON_KEY = "(SELECT season_id FROM api.season_keys WHERE season=$2)";

// The base commit's validator, the hash of the data: /api/players/{id}/transfers keeps it (FAILURE_MODES_OPTIMISATIONS.md
// GH137A-o), its written contract keeping a client's tag through a reader's pass that leaves the list as it was
// (test_transfermarkt_history.py 35w–35z: a refused refresh records its attempt in the tables the list reads).
function respond(req, data) {
  const etag = `W/"profile-v1-${createHash("sha256").update(JSON.stringify(data)).digest("hex")}"`;
  if (req.method === "HEAD" || matchesEtag(req.headers.get("if-none-match"), etag)) return send(req, null, 200, { etag, ttl: 300 });
  return send(req, { data }, 200, { etag, ttl: 300, maxBytes: 2 * 1024 * 1024 });
}

export function createProfileRoute(read, { versioned = createDataVersions(read), now = Date.now } = {}) {
  return async (req, path, params) => {
    const transfers = path.match(TRANSFERS);
    if (transfers) {
      validateParams(params, []);
      return respond(req, await transferHistory(read, transfers[1]));
    }
    const spec = profileSpec(path, params);
    return spec ? versioned(req, params, spec, (guarded) => profileAnswer(guarded, path, params, now)) : null;
  };
}

/** The answer of a path of this route (its data), read with `read`. */
async function profileAnswer(read, path, params, now = Date.now) {
  {
    const squad = path.match(SQUAD);
    if (squad) {
      const season = seasonParam(params);
      const [r] = await read(
        `SELECT squad_value_eur, top18_value_eur, average_age, squad_size, read_on::text AS read_on, league_rank, league_clubs, league_valued
         FROM api.club_squad(${SEASON_KEY}, api.internal_id('team',$1))`,
        [squad[1], season],
      );
      if (!r) reject(404, "Donnée indisponible.");
      const data = { id: squad[1], season, value: Number(r.squad_value_eur), readOn: r.read_on };
      put(data, "top18Value", r.top18_value_eur == null ? null : Number(r.top18_value_eur));
      put(data, "averageAge", r.average_age);
      put(data, "size", r.squad_size);
      // A rank among the league's clubs that have a value, once three quarters of them have one;
      // the page says how many were valued.
      if (r.league_clubs > 1 && r.league_valued >= SQUAD_RANKED * r.league_clubs)
        data.league = { rank: r.league_rank, valued: r.league_valued, clubs: r.league_clubs };
      return (data);
    }
    const physical = path.match(PHYSICAL);
    if (physical) {
      const season = seasonParam(params);
      const [snap] = await read(
        `WITH k AS MATERIALIZED (
           SELECT ${SEASON_KEY} AS season_id, api.internal_id('player',$1) AS player_id
         ),
         m AS MATERIALIZED (
           SELECT competition_id, competition_name, match_date, match_id, opponent_name, role, minutes,
                  distance_m, running_m, sprinting_m, walking_m, sprints, top_speed_kmh
           FROM api.player_physical_matches((SELECT season_id FROM k), (SELECT player_id FROM k))
         ),
         comps AS (SELECT DISTINCT competition_id FROM m)
         SELECT
           coalesce((SELECT json_agg(json_build_object(
             'competition_id', m.competition_id, 'competition_name', m.competition_name,
             'match_date', m.match_date::text, 'opponent_name', m.opponent_name, 'role', m.role,
             'minutes', m.minutes, 'distance_m', m.distance_m, 'running_m', m.running_m,
             'sprinting_m', m.sprinting_m, 'walking_m', m.walking_m, 'sprints', m.sprints, 'top_speed_kmh', m.top_speed_kmh
           ) ORDER BY m.match_date, m.match_id) FROM m), '[]'::json) AS rows,
           coalesce((SELECT json_agg(json_build_object(
             'competition_id', c.competition_id,
             'peers', coalesce((SELECT json_agg(row_to_json(p))
                                FROM api.competition_physical_peers((SELECT season_id FROM k), c.competition_id::integer) p), '[]'::json)
           )) FROM comps c), '[]'::json) AS peers_by_comp`,
        [physical[1], season],
      );
      const rows = snap?.rows ?? [];
      if (!rows.length) reject(404, "Donnée indisponible.");
      const byCompetition = new Map();
      for (const r of rows) {
        if (!byCompetition.has(r.competition_id)) byCompetition.set(r.competition_id, { name: r.competition_name, games: [] });
        byCompetition.get(r.competition_id).games.push({ date: r.match_date, opponent: r.opponent_name, minutes: r.minutes,
          distance: r.distance_m, running: r.running_m, sprinting: r.sprinting_m, walking: r.walking_m, sprints: r.sprints, topSpeed: r.top_speed_kmh });
      }
      const peersByCompetition = new Map((snap.peers_by_comp ?? []).map((entry) => [entry.competition_id, entry.peers ?? []]));
      const blocks = [...byCompetition].map(([key, { name, games }]) =>
        physicalBlock({ name, games, peers: peersByCompetition.get(key) ?? [], role: rows[0].role }));
      blocks.sort((a, b) => b.minutes - a.minutes);
      return ({ id: physical[1], season, competitions: blocks });
    }
    const style = path.match(STYLE);
    if (style) {
      const season = seasonParam(params);
      const [{ zones, shots, passes }] = await read(
        `WITH k AS MATERIALIZED (
           SELECT ${SEASON_KEY} AS season_id, api.internal_id('player',$1) AS player_id
         )
         SELECT
           (SELECT row_to_json(z) FROM api.player_zones((SELECT season_id FROM k), (SELECT player_id FROM k)) z LIMIT 1) AS zones,
           (SELECT row_to_json(s) FROM api.player_shot_profile((SELECT season_id FROM k), (SELECT player_id FROM k)) s LIMIT 1) AS shots,
           coalesce((SELECT json_agg(row_to_json(p))
             FROM (SELECT ps.*, ps.player_id = (SELECT player_id FROM k) AS me
                   FROM api.player_pass_share((SELECT season_id FROM k), (SELECT player_id FROM k)) ps) p), '[]'::json) AS passes`,
        [style[1], season],
      );
      const me = passes.find((r) => r.me);
      const data = { id: style[1], season };
      put(data, "zones", zones?.matches ? {
        matches: zones.matches, minutes: zones.minutes, actions: Number(zones.actions),
        thirds: [zones.own_third, zones.middle_third, zones.final_third].map(Number),
        sides: [zones.right_side, zones.centre, zones.left_side].map(Number),
      } : null);
      put(data, "shots", shots?.shots ? {
        shots: shots.shots, rightFoot: shots.right_foot, leftFoot: shots.left_foot, header: shots.header, other: shots.other, insideBox: shots.inside_box,
      } : null);
      put(data, "passes", me ? passShare(passes, me.player_id) : null);
      if (!data.zones && !data.shots && !data.passes) reject(404, "Donnée indisponible.");
      return (data);
    }
    const injuries = path.match(INJURIES);
    if (injuries) {
      validateParams(params, []);
      // The suspensions (174) in the same list and shape, kind "suspension"; « known » stays the injuries' read.
      const [{ known, rows }] = await read(
        `WITH k AS MATERIALIZED (
           SELECT api.internal_id('player',$1) AS player_key
         ),
         rd AS MATERIALIZED (
           SELECT EXISTS(SELECT 1 FROM api.player_injury_reads WHERE player_key=(SELECT player_key FROM k)) AS known
         )
         SELECT
           (SELECT known FROM rd) AS known,
           coalesce((SELECT json_agg(json_build_object(
             'kind', e.kind, 'label', e.label, 'start_date', e.start_date::text, 'end_date', e.end_date::text,
             'days', e.days, 'matches_missed', e.matches_missed, 'season_year', e.season_year,
             'absent_since', e.absent_since::text
           ) ORDER BY e.start_date DESC, e.label)
           FROM (
             SELECT kind, label, start_date, end_date, days, matches_missed, season_year, absent_since
             FROM api.player_injuries WHERE (SELECT known FROM rd) AND player_key=(SELECT player_key FROM k)
             UNION ALL
             SELECT kind, label, start_date, end_date, days, matches_missed, season_year, absent_since
             FROM api.player_suspensions WHERE (SELECT known FROM rd) AND player_key=(SELECT player_key FROM k)
           ) e), '[]'::json) AS rows`,
        [injuries[1]],
      );
      // A player whose injuries were never read is not known: no list, rather than an empty one.
      if (!known) reject(404, "Donnée indisponible.");
      return ({
        id: injuries[1],
        // absentSince: the first day the provider's accepted list no longer named the episode (160); omitted otherwise.
        injuries: rows.map((r) => ({ kind: r.kind ?? null, label: r.label ?? null, start: r.start_date, end: r.end_date ?? null,
          days: r.days ?? null, matchesMissed: r.matches_missed ?? null, season: r.season_year ?? null,
          ...(r.absent_since && { absentSince: r.absent_since }) })),
      });
    }
    const absences = path.match(TEAM_ABSENCES);
    if (absences) {
      validateParams(params, []);
      // A member counts as read when his injuries were read 45 days ago at most (api.team_absence_players' window),
      // whatever his suspensions (59ao, hugo on 24 Nov 2026: the card shows the injured first; the suspensions, new,
      // were read over a week and left the counter at 0 beside two injured players).
      const [{ known, squad, rows }] = await read(
        `WITH k AS MATERIALIZED (
           SELECT api.internal_id('team',$1) AS team_key
         ),
         tm AS MATERIALIZED (
           SELECT EXISTS(SELECT 1 FROM api.team_keys WHERE team_id=(SELECT team_key FROM k)) AS known
         )
         SELECT
           (SELECT known FROM tm) AS known,
           (SELECT json_build_object(
              'players', count(*)::int,
              'read', count(*) FILTER (WHERE fresh)::int,
              'as_of', min(injuries_read_at::date) FILTER (WHERE fresh)::text
            )
            FROM (SELECT injuries_read_at, (injuries_read_at >= current_date - 45) IS TRUE AS fresh
                  FROM api.team_absence_players WHERE (SELECT known FROM tm) AND team_key=(SELECT team_key FROM k)) s) AS squad,
           coalesce((SELECT json_agg(json_build_object(
             'player_id', a.player_id, 'name', a.name, 'image_url', a.image_url, 'role', a.role,
             'kind', a.kind, 'label', a.label, 'start_date', a.start_date::text, 'end_date', a.end_date::text,
             'matches_missed', a.matches_missed, 'matches_remaining', a.matches_remaining,
             'competition_code', a.competition_code, 'competition_id', a.competition_id,
             'competition_name', a.competition_name, 'read_on', a.read_on::text
           ) ORDER BY a.start_date DESC, a.name, a.label)
           FROM api.team_absences a WHERE (SELECT known FROM tm) AND a.team_key=(SELECT team_key FROM k)), '[]'::json) AS rows`,
        [absences[1]],
      );
      // 404 only for a team the base does not know; a known one without a read squad has an empty list.
      if (!known) reject(404, "Donnée indisponible.");
      return ({
        id: absences[1],
        // The oldest injuries read of the squad's read players; a member never read (or read too long ago) is unknown, not available.
        asOf: squad.as_of ?? null,
        squad: { players: squad.players, read: squad.read },
        absences: rows.map((r) => ({
          player: { id: r.player_id, name: r.name ?? null, imageUrl: r.image_url ?? null, role: r.role ?? null },
          kind: r.kind ?? null, label: r.label ?? null, start: r.start_date, expectedReturn: r.end_date ?? null,
          matchesMissed: r.matches_missed ?? null, matchesRemaining: r.kind === "suspension" ? r.matches_remaining ?? null : null,
          competition: r.kind === "suspension" && r.competition_code
            ? { code: r.competition_code, id: r.competition_id ?? null, name: r.competition_name ?? null } : null,
          readAt: r.read_on,
        })),
      });
    }
    const matchAbsences = path.match(MATCH_ABSENCES);
    if (matchAbsences) {
      validateParams(params, []);
      const at = now();
      const [f] = await read(
        // Started: the base's status says so, or its kick-off has passed (the base keeps « not_started » while the
        // match is played; the live status lives elsewhere, and the page switches at the kick-off, § 79.1).
        // Evaluated against JS wall clock $2 rather than SQL now() so api.data_version validates 304s in one query (GH137A-ma):
        // before kick-off the route answers 404 (no ETag); once started it stays started unless core.matches changes.
        `SELECT f.match_id, f.home_team_id, f.away_team_id, coalesce(f.day, (f.kickoff_at AT TIME ZONE 'UTC')::date)::text AS day,
           f.status, (extract(epoch FROM f.kickoff_at) * 1000)::double precision AS kickoff_ms,
           coalesce((SELECT json_agg(json_build_object(
             'side', s.side, 'players', s.players, 'read', s.read, 'as_of', s.as_of
           )) FROM (
             SELECT side, count(*)::int AS players, count(*) FILTER (WHERE is_read)::int AS read,
               min(injuries_read_at::date) FILTER (WHERE is_read)::text AS as_of
             FROM api.match_absence_players
             WHERE ((f.status IS NOT NULL AND f.status <> 'not_started')
                    OR (f.kickoff_at IS NOT NULL AND (extract(epoch FROM f.kickoff_at) * 1000)::double precision <= $2::double precision))
               AND match_key=f.match_id
             GROUP BY side
           ) s), '[]'::json) AS squads,
           coalesce((SELECT json_agg(json_build_object(
             'side', a.side, 'player_id', a.player_id, 'name', a.name, 'image_url', a.image_url, 'role', a.role,
             'kind', a.kind, 'label', a.label, 'start_date', a.start_date::text, 'end_date', a.end_date::text,
             'matches_missed', a.matches_missed, 'competition_code', a.competition_code,
             'competition_id', a.competition_id, 'competition_name', a.competition_name, 'read_on', a.read_on::text
           ) ORDER BY a.side, a.start_date DESC, a.name, a.label)
           FROM api.match_absences a
           WHERE ((f.status IS NOT NULL AND f.status <> 'not_started')
                  OR (f.kickoff_at IS NOT NULL AND (extract(epoch FROM f.kickoff_at) * 1000)::double precision <= $2::double precision))
             AND a.match_key=f.match_id), '[]'::json) AS rows
         FROM api.match_detail_fixtures f WHERE f.match_id=api.internal_id('match',$1)`,
        [matchAbsences[1], at],
      );
      const started = Boolean(f && ((f.status != null && f.status !== "not_started") || (f.kickoff_ms != null && f.kickoff_ms <= at)));
      // Before the kick-off the card reads each team's absences of today (§ 59); an unknown match is 404 too.
      if (!started) reject(404, "Donnée indisponible.");
      const { squads, rows } = f;
      const side = (key, team) => {
        const squad = squads.find((r) => r.side === key);
        return {
          team,
          asOf: squad?.as_of ?? null,
          squad: { players: squad?.players ?? 0, read: squad?.read ?? 0 },
          absences: rows.filter((r) => r.side === key).map((r) => ({
            player: { id: r.player_id, name: r.name ?? null, imageUrl: r.image_url ?? null, role: r.role ?? null },
            kind: r.kind ?? null, label: r.label ?? null, start: r.start_date, expectedReturn: r.end_date ?? null,
            // The count to serve read today says nothing of the match day (79.4).
            matchesMissed: r.matches_missed ?? null, matchesRemaining: null,
            competition: r.kind === "suspension" && r.competition_code
              ? { code: r.competition_code, id: r.competition_id ?? null, name: r.competition_name ?? null } : null,
            readAt: r.read_on,
          })),
        };
      };
      return { id: matchAbsences[1], on: f.day, home: side("home", f.home_team_id), away: side("away", f.away_team_id) };
    }
    const partners = path.match(PARTNERS);
    if (partners) {
      validateParams(params, ["season"]);
      const season = params.get("season");
      if (!/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
      const rows = await read(
        `SELECT partner_id, partner_name, partner_image_url, given, received, matches FROM api.player_pass_partners
         WHERE season_id=(SELECT k.season_id FROM api.season_keys k WHERE k.season=$2) AND player_key=api.internal_id('player',$1)
         ORDER BY given+received DESC, partner_name, partner_id LIMIT ${PARTNER_COUNT}`,
        [partners[1], season],
      );
      if (!rows.length) reject(404, "Donnée indisponible.");
      return ({
        id: partners[1], season,
        partners: rows.map((r) => put({ id: r.partner_id, name: r.partner_name, given: r.given, received: r.received, matches: r.matches }, "image_url", r.partner_image_url)),
      });
    }
    const back = path.match(RETURN);
    if (back) {
      validateParams(params, []);
      const [r] = await read("SELECT * FROM api.player_returns WHERE player_key=api.internal_id('player',$1)", [back[1]]);
      if (!r) reject(404, "Donnée indisponible.");
      const curve = await read(
        "SELECT match_no, returns, minutes, usual_minutes FROM api.return_curves WHERE bucket=$1 AND role_group=coalesce($2, 'outfield') ORDER BY match_no",
        [r.bucket, r.role_group ?? "outfield"],
      );
      return ({
        id: back[1],
        team: { id: r.team_id, name: r.team },
        absence: { from: r.absent_from, returnedOn: r.returned_on, days: r.days, matchesMissed: r.matches_missed },
        matchesBack: r.matches_back, minutesBack: Math.round(r.minutes_back), usualMinutes: Math.round(r.usual_minutes),
        // The base's curve for an absence of this length: the share of his usual minutes a player gets in each match back.
        curve: curve.map((c) => ({ match: c.match_no, returns: c.returns, share: Math.round((100 * c.minutes) / c.usual_minutes) / 100 })),
      });
    }
    const halves = path.match(HALVES);
    if (halves) {
      validateParams(params, ["season"]);
      const season = params.get("season");
      if (!/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
      // One statement (one snapshot): each period's coverage (137) and its complete halves (129),
      // each view filtered by the season and the player, so that each reads his rows alone.
      const scope = "season_id=(SELECT k.season_id FROM api.season_keys k WHERE k.season=$2) AND player_key=api.internal_id('player',$1)";
      const rows = await read(
        `SELECT c.*, to_jsonb(t) AS complete
         FROM (SELECT * FROM api.player_half_coverage WHERE ${scope}) c
         LEFT JOIN (SELECT * FROM api.player_half_totals WHERE ${scope}) t USING (period)`,
        [halves[1], season],
      );
      // No played half of a finished match in the season: nothing to show.
      if (!rows.length) reject(404, "Donnée indisponible.");
      const of = (name) => rows.find((row) => row.period === name);
      // The complete halves' totals, as before 137: null without a complete half.
      const half = (r) => (r?.complete ? Object.fromEntries(HALF_FIELDS.map((k) => [k, k === "xg" ? Math.round(r.complete[k] * 100) / 100 : r.complete[k]])) : null);
      // Every eligible half: each metric on the halves that publish it (its sum, null without
      // any, never 0), and the halves the totals leave out. The xG sum comes as the exact decimal
      // of its stored values (numeric, a string here): converted to a number once, here.
      const sum = (k, v) => (k === "xg" && v !== null ? Number(v) : v);
      const coverage = (r) => r ? {
        matches: r.matches, minutes: r.minutes,
        excluded: { matches: r.excluded_matches, minutes: r.excluded_minutes },
        stats: Object.fromEntries(HALF_METRICS.map((k) => [k, { sum: sum(k, r[`${k}_sum`]), count: r[`${k}_count`], minutes: r[`${k}_minutes`] }])),
      } : null;
      const first = of("first_half"), second = of("second_half");
      return ({ id: halves[1], season, first: half(first), second: half(second), coverage: { first: coverage(first), second: coverage(second) } });
    }
    const faced = path.match(FACED);
    if (faced) {
      validateParams(params, ["season"]);
      const season = params.get("season");
      if (!/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
      const rows = await read(
        `SELECT k.shots, k.goals, k.xgot, k.keeper_key=api.internal_id('player',$1) AS own FROM api.keeper_shot_totals k
         WHERE k.season_id=(SELECT s.season_id FROM api.season_keys s WHERE s.season=$2)`,
        [faced[1], season],
      );
      const standing = keeperStanding(rows);
      if (!standing) reject(404, "Donnée indisponible.");
      return ({ id: faced[1], season, ...standing, minShots: FACED_MIN_SHOTS });
    }
    const actions = path.match(ACTIONS);
    if (actions) {
      validateParams(params, ["season"]);
      const season = params.get("season");
      if (!/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
      const [r] = await read(
        `SELECT * FROM api.player_action_values
         WHERE season_id=(SELECT k.season_id FROM api.season_keys k WHERE k.season=$2) AND player_key=api.internal_id('player',$1)`,
        [actions[1], season],
      );
      if (!r) reject(404, "Donnée indisponible.");
      const rounded = (v, d) => (v === null || v === undefined ? null : Math.round(v * 10 ** d) / 10 ** d);
      return ({
        id: actions[1], season,
        competition: { id: r.competition_id, name: r.competition },
        role: r.role, position: ROLE_LABEL[r.role] ?? r.role, minutes: r.minutes, peers: r.peers,
        // Per 90 minutes of the league; a rank and a percentile only among enough players of the role.
        values: ACTION_VALUES.map(([key, parts]) => {
          const value = { key, value: rounded(r[key], 3) };
          put(value, "rank", r[`${key}_rank`]);
          put(value, "percentile", rounded(r[`${key}_percentile`], 1));
          if (parts) {
            put(value, "offensive", rounded(r[`${key}_offensive`], 3));
            put(value, "defensive", rounded(r[`${key}_defensive`], 3));
          }
          return value;
        }),
        method: { version: r.version, computedAt: new Date(r.computed_at).toISOString() },
      });
    }
    const ageProfile = path.match(AGE_PROFILE);
    if (ageProfile) {
      validateParams(params, ["season"]);
      const season = params.get("season");
      if (!/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
      const minutesByAge = await read(
        `SELECT age, minutes FROM api.club_age_minutes(
           (SELECT season_id FROM api.season_keys WHERE season=$2),
           api.internal_id('team',$1)
         )
         ORDER BY age`,
        [ageProfile[1], season],
      );
      return ({ id: ageProfile[1], season, minutesByAge });
    }
    const passing = path.match(PASSING);
    if (passing) {
      validateParams(params, ["season"]);
      const season = params.get("season");
      if (!/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
      const pairs = await read(
        `SELECT least(e.from_player_id, e.to_player_id) AS a, greatest(e.from_player_id, e.to_player_id) AS b, sum(e.passes)::int AS passes
         FROM api.team_pass_edges e
         WHERE e.season_id=(SELECT k.season_id FROM api.season_keys k WHERE k.season=$2) AND e.team_key=api.internal_id('team',$1)
           AND e.from_player_id <> e.to_player_id
         GROUP BY 1, 2`,
        [passing[1], season],
      );
      const { triangle, pair } = passingTriangle(pairs);
      if (!pair) reject(404, "Donnée indisponible.");
      const wanted = [...new Set([...(triangle?.players ?? []), ...pair.players])];
      const people = new Map((await read("SELECT player_key, player_id, name, image_url FROM api.player_identities WHERE player_key = ANY($1::int[])", [wanted]))
        .map((r) => [r.player_key, put({ id: r.player_id, name: r.name }, "image_url", r.image_url)]));
      const named = (group) => (group ? { passes: group.passes, players: group.players.map((key) => people.get(key)).filter(Boolean) } : null);
      return ({ id: passing[1], season, triangle: named(triangle), pair: named(pair) });
    }
    const changes = path.match(CHANGES);
    if (changes) {
      validateParams(params, ["season"]);
      const season = params.get("season");
      if (!/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
      // core.seasons enforces id = start year (YYYY/YYYY+1), so binding $3 enables plan-time partition pruning
      // across core.match_events, core.lineup_players, and core.player_match_stats while still verifying
      // existence via api.season_keys in the same single data query (preserving strict 2-statement budget).
      const seasonId = Number(season.slice(0, 4));
      const [{ matches, substitutes }] = await read(
        `WITH k AS MATERIALIZED (
           SELECT sk.season_id, api.internal_id('team',$1) AS team_key
           FROM api.season_keys sk WHERE sk.season=$2
         ),
         decisive AS MATERIALIZED (
           SELECT player_key, count(*) AS entries, sum(minutes) AS minutes, sum(goals) AS goals, sum(assists) AS assists
           FROM api.team_substitute_matches
           WHERE season_id=$3::smallint AND EXISTS (SELECT 1 FROM k WHERE k.season_id=$3::smallint)
             AND team_key=(SELECT team_key FROM k)
           GROUP BY player_key
           HAVING sum(goals) + sum(assists) > 0
         )
         SELECT
           coalesce((SELECT json_agg(json_build_object(
             'change_minute', m.change_minute, 'goals_for_then', m.goals_for_then, 'goals_against_then', m.goals_against_then,
             'goals_for', m.goals_for, 'goals_against', m.goals_against, 'complete', m.complete
           )) FROM api.team_change_matches m
              WHERE m.season_id=$3::smallint AND EXISTS (SELECT 1 FROM k WHERE k.season_id=$3::smallint)
                AND m.team_key=(SELECT team_key FROM k)), '[]'::json) AS matches,
           coalesce((SELECT json_agg(json_build_object(
             'id', s.id, 'name', s.name, 'image_url', s.image_url, 'entries', s.entries,
             'minutes', s.minutes, 'goals', s.goals, 'assists', s.assists
           ) ORDER BY s.goals + s.assists DESC, s.goals DESC, s.minutes, s.name, s.player_key) FROM (
             SELECT p.player_id AS id, p.name, p.image_url, d.entries::int, d.minutes::int, d.goals::int, d.assists::int, d.player_key
             FROM decisive d JOIN api.player_identities p USING (player_key)
             ORDER BY d.goals + d.assists DESC, d.goals DESC, d.minutes, p.name, d.player_key
             LIMIT ${SUBSTITUTES_SHOWN}
           ) s), '[]'::json) AS substitutes`,
        [changes[1], season, seasonId],
      );
      const impact = changeImpact(matches);
      if (!impact.matches) reject(404, "Donnée indisponible.");
      return ({
        id: changes[1], season, ...impact,
        substitutes: substitutes.map((r) => put({ id: r.id, name: r.name, entries: r.entries, minutes: r.minutes, goals: r.goals, assists: r.assists }, "image_url", r.image_url)),
      });
    }
    const club = path.match(CLUB_SIMILAR);
    if (club) {
      validateParams(params, ["season", "league"]);
      const season = params.get("season"), league = params.get("league");
      if (!/^\d{4}\/\d{4}$/.test(season || "") || (params.has("league") && !LEAGUE.test(league))) reject(400, "Paramètre invalide.");
      // One league cohort per club (the one with the most matches); a pair needs
      // max(5, ⌈0.75 × the club's axes⌉) axes in common (as agg.player_similar).
      const rows = await read(
        // The ids are resolved once (k), not for each of the season's rows.
        `WITH k AS MATERIALIZED (SELECT api.internal_id('team',$1) AS team, api.internal_id('competition',$3) AS league),
              s AS (SELECT * FROM api.team_style_centiles WHERE season_id=${SEASON_KEY} AND league_clubs >= ${LEAGUE_CLUBS}),
              pick AS (SELECT DISTINCT ON (team_key) team_key, competition_season_id FROM s
                       GROUP BY 1, 2 ORDER BY team_key, max(covered_matches) DESC, competition_season_id),
              p AS (SELECT s.* FROM s JOIN pick USING (team_key, competition_season_id)
                    WHERE s.percentile IS NOT NULL AND s.covered_matches >= ${AXIS_MATCHES}),
              me AS (SELECT * FROM p WHERE team_key=(SELECT team FROM k)),
              mine AS (SELECT max(league_level) AS level, bool_or(women) AS women, count(*)::int AS axes FROM me),
              pool AS (
                SELECT o.team_key, o.competition_season_id, o.competition_key, o.league_name, o.country,
                       100 - avg(abs(me.percentile - o.percentile))
                         - greatest(0, coalesce(abs(max(o.league_level) - max(mine.level))::numeric, 0) - ${LEAGUE_GAP_FREE}) * ${LEAGUE_GAP_COST} AS similarity,
                       (array_agg(o.metric_key ORDER BY abs(me.percentile - o.percentile), array_position($4::text[], o.metric_key)))[1:3] AS closest
                FROM me JOIN p o USING (metric_key) CROSS JOIN mine
                WHERE o.team_key <> me.team_key AND o.women = mine.women
                  AND CASE WHEN $3::text IS NOT NULL THEN o.competition_key = (SELECT league FROM k)
                           ELSE mine.level IS NULL OR o.league_level IS NOT NULL END
                GROUP BY 1, 2, 3, 4, 5
                HAVING count(*) >= greatest(5, ceil(0.75 * max(mine.axes)))),
              top AS (SELECT * FROM pool ORDER BY similarity DESC, team_key LIMIT ${CLUB_SIMILAR_COUNT})
         SELECT mine.axes, (SELECT count(*) FROM pool)::int AS compared,
                api.public_id('team', t.team_key) AS id, pr.name, pr.image_url, t.similarity, t.closest,
                api.public_id('competition', t.competition_key) AS league_id, t.league_name, t.country,
                st.position, st.matches, st.won, st.drawn, st.lost
         FROM mine LEFT JOIN top t ON true
         LEFT JOIN api.team_profiles pr ON pr.team_id = t.team_key
         LEFT JOIN LATERAL (
           SELECT x.* FROM (SELECT team_id, matches, won, drawn, lost,
                                   rank() OVER (ORDER BY points DESC, goals_for - goals_against DESC, goals_for DESC)::int AS position
                            FROM api.team_season WHERE competition_season_id = t.competition_season_id) x
           WHERE x.team_id = t.team_key) st ON true
         ORDER BY t.similarity DESC, t.team_key`,
        [club[1], season, league, Object.keys(STYLE_AXES)],
      );
      if (!rows[0]?.axes) reject(404, "Donnée indisponible.");
      const data = { id: club[1], season, compared: rows[0].compared };
      put(data, "league", league);
      data.similar = rows
        .filter((r) => r.id)
        .map((r) => {
          const row = { id: r.id, name: r.name };
          put(row, "image_url", r.image_url);
          row.similarity = Math.max(0, Math.round(r.similarity));
          row.closest = r.closest.map((key) => STYLE_AXES[key]);
          row.league = { id: r.league_id, name: r.league_name, country: r.country ?? null };
          if (r.position != null) {
            row.position = r.position;
            row.record = { matches: r.matches, won: r.won, drawn: r.drawn, lost: r.lost };
          }
          return row;
        });
      return (data);
    }
    const similar = path.match(SIMILAR);
    if (similar && REPLACEMENT_PARAMS.some((key) => params.has(key))) return (await replacements(read, similar[1], params));
    if (similar) {
      validateParams(params, ["season"]);
      const season = params.get("season");
      if (!/^\d{4}\/\d{4}$/.test(season || "")) reject(400, "Paramètre invalide.");
      // The distances are computed on the vectors alone; only the nearest are then named.
      const rows = await read(
        `WITH me AS (SELECT * FROM api.player_embedding_vectors
                     WHERE season_id=(SELECT k.season_id FROM api.season_keys k WHERE k.season=$2) AND player_key=api.internal_id('player',$1)),
              d AS (SELECT o.season_id, o.player_key, sqrt(${SQUARES}) AS distance FROM api.player_embedding_vectors o
                    JOIN me ON o.season_id=me.season_id AND o.women=me.women AND o.subspace=me.subspace AND o.player_key<>me.player_key),
              m AS (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY distance) AS median, count(*)::int AS players FROM d),
              n AS (SELECT * FROM d ORDER BY distance, player_key LIMIT ${SIMILAR_COUNT})
         SELECT p.player_id, p.name, p.image_url, p.minutes, p.role, p.team_id, p.team, p.score, n.distance, m.median, m.players
         FROM n CROSS JOIN m JOIN api.player_embedding_people p ON p.season_id=n.season_id AND p.player_key=n.player_key
         ORDER BY n.distance, n.player_key`,
        [similar[1], season],
      );
      if (!rows.length) reject(404, "Donnée indisponible.");
      return ({
        id: similar[1], season, compared: rows[0].players,
        similar: rows.map((r) => {
          const row = { id: r.player_id, name: r.name, similarity: similarity(r.distance, r.median), minutes: r.minutes };
          put(row, "image_url", r.image_url);
          put(row, "role", r.role);
          put(row, "position", r.role ? (ROLE_LABEL[r.role] ?? r.role) : null);
          if (r.team_id) row.team = { id: r.team_id, name: r.team };
          put(row, "score", r.score === null || r.score === undefined ? null : Math.round(r.score * 10) / 10);
          return row;
        }),
      });
    }
    if (path === "/api/player-market-values") {
      validateParams(params, ["id"]);
      const id = params.get("id");
      if (!PLAYER.test(`/api/players/${id}`)) reject(400, "Paramètre invalide.");
      const rows = await read(
        `SELECT valued_at::text AS date, value_eur AS "valueEur", club_id, club_name, club_image_url, absent_since::text AS absent_since
         FROM api.player_market_values
         WHERE player_id=api.internal_id('player',$1)
         ORDER BY valued_at`,
        [id],
      );
      if (!rows.length) reject(404, "Donnée indisponible.");
      return ({
        currency: "EUR", source: "Transfermarkt",
        // absentSince: the first day the provider's accepted history no longer listed the point (160); omitted otherwise.
        history: rows.map((r) => put(put({ date: r.date, valueEur: r.valueEur }, "club", namedClub(r.club_id, r.club_name, r.club_image_url)),
          "absentSince", r.absent_since)),
      });
    }
    if (path === "/api/players/facts-coverage") {
      validateParams(params, []);
      const [coverage] = await read("SELECT * FROM api.player_fact_coverage");
      return (coverage);
    }
    const player = path.match(PLAYER), team = path.match(TEAM);
    if (player || team) {
      validateParams(params, []);
      const [r] = player
        ? await read("SELECT * FROM api.player_profiles WHERE player_id=api.internal_id('player',$1)", [player[1]])
        : await read("SELECT * FROM api.team_profiles WHERE team_id=api.internal_id('team',$1)", [team[1]]);
      if (!r) reject(404, "Donnée indisponible.");
      const data = { id: r.public_id, name: r.name };
      for (const k of ["short_name", "country_code", "image_url", "position_id"]) put(data, k, r[k]);
      if (player) {
        put(data, "shirt_number", r.shirt_number === null ? null : String(r.shirt_number));
        put(data, "birth_date", r.birth_date);
        put(data, "height_cm", r.height_cm);
        put(data, "preferred_foot", r.preferred_foot);
        put(data, "contract_until", r.contract_until);
        put(data, "contract_team", r.contract_team);
        put(data, "contract_until_season", r.contract_until_season);
        put(data, "contract_season_competition", r.contract_season_competition);
        put(data, "observed_contract_until", r.observed_contract_until);
        put(data, "observed_contract_team", r.observed_contract_team);
        put(data, "observed_contract_on", r.observed_contract_on);
        put(data, "market_value_eur", r.market_value_eur);
        put(data, "market_value_updated_at", r.market_value_updated_at);
      }
      return (data);
    }
    if (path === "/api/competitions") {
      validateParams(params, []);
      const rows = await read("SELECT * FROM api.competitions ORDER BY name, id");
      return ({
        leagues: rows.map((c) => put(put({ id: c.id, name: c.name, seasons: [...(c.seasons || [])].sort() }, "image_url", c.image_url), "country_code", c.country)),
      });
    }
    return null;
  }
}

async function transferHistory(read, player) {
  // Two moves of one day in the provider's order: its key is a number written as text.
  const [{ known, rows }] = await read(
    `WITH k AS MATERIALIZED (
       SELECT api.internal_id('player',$1) AS player_key
     ),
     rd AS MATERIALIZED (
       SELECT EXISTS(SELECT 1 FROM api.player_transfer_reads WHERE player_key=(SELECT player_key FROM k)) AS known
     )
     SELECT
       (SELECT known FROM rd) AS known,
       coalesce((SELECT json_agg(json_build_object(
         'date', t.transfer_date::text, 'kind', t.kind, 'fee_eur', t.fee_eur,
         'from_id', t.from_id, 'from_name', t.from_name, 'from_image_url', t.from_image_url,
         'to_id', t.to_id, 'to_name', t.to_name, 'to_image_url', t.to_image_url,
         'absent_since', t.absent_since::text
       ) ORDER BY t.transfer_date, length(t.source_key), t.source_key)
       FROM api.player_transfers t
       WHERE (SELECT known FROM rd) AND t.player_key=(SELECT player_key FROM k)), '[]'::json) AS rows`,
    [player],
  );
  if (!known) reject(404, "Donnée indisponible.");
  return {
    id: player,
    // absentSince: the first day the provider's accepted history no longer listed the move (153); omitted otherwise.
    transfers: rows.map((r) => ({ date: r.date, kind: r.kind ?? null, feeEur: r.fee_eur ?? null,
      from: namedClub(r.from_id, r.from_name, r.from_image_url), to: namedClub(r.to_id, r.to_name, r.to_image_url),
      ...(r.absent_since && { absentSince: r.absent_since }) })),
  };
}
