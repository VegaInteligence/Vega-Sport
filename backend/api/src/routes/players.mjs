/**
 * GET /api/read/players — player directory and rankings, same parameters and same
 * response as the previous backend's relational-players.js on main. Added here:
 * each player record has `power`, its power ranking of the season read
 * (api.power_players), or null.
 *
 * Two reads give the same response:
 * - the season's rows per player and edition (api.player_list_editions, _teams,
 *   _positions: the calculator keeps them), when the request filters no appearance. It
 *   is the list as the site opens it: a season's players are ranked without reading
 *   each of their appearances;
 * - the appearances themselves (api.player_appearances), when a match, a period, a
 *   role, a venue or a result is asked: only they know which matches count.
 * The scope is bound by ids in both (season id, edition ids), so the season's
 * partitions and the editions are known when the statement is planned.
 *
 * Differences with the legacy read, by construction (listed for the parity
 * comparison):
 * - one row per player and match by key, so there is no duplicate appearance to drop;
 * - `profile.identity.id` and `profile.latest.id` are `<match id>:<player id>` (the base has
 *   no appearance rows of its own);
 * - search aliases come from the curated names (core.entity_names, kind alias);
 * - the rows of a player are in league, date, kick-off and match order (legacy: the
 *   order of the published partition files).
 */
import { createHash } from "node:crypto";
import { matchesEtag, reject, send, validateParams } from "../http.mjs";
import { formatPlayerPower, levelReason, POSITION_LABEL } from "./rankings.mjs";
import {
  bindValue,
  finiteSql,
  idScopeWhere,
  likeText,
  normalizedSql,
  parseReadScope,
  publicationSql,
  readPageArgs,
  readResponse,
  readValidator,
  rememberEditions,
  resolveEditions,
  versionGate,
  versionParam,
} from "../publication.mjs";

// The fewest graded matches (of 20 minutes or more) for the ranking by season grade.
export const MIN_GRADED_MATCHES = 5;
// A season grade: the grade of the minutes-weighted mean z of the player's matches of 20
// minutes or more (vega/power.py, GRADE_SEASON_MINUTES), on the 0–100 curve.
const GRADED = (a) => `${a}.minutes>=20 AND ${a}.grade_z IS NOT NULL`;
const seasonGradeSql = (zm, minutes) => `CASE WHEN ${minutes}>0 THEN 100/(1+power(10,-(${zm})/(${minutes})/4.0)) END`;

// The observed metrics of season-player.js; the columns of api.player_appearances.
export const PLAYER_COUNT_METRICS = [
  "goals", "assists", "xg", "npxg", "xgot", "xa", "shots", "shotsOnTarget", "touchesBox",
  "chancesCreated", "bigChancesCreated", "passesFinalThird", "dribbles", "touches",
  "passesAccurate", "passesAttempted", "duelsWon", "duelsLost", "tackles", "interceptions",
  "recoveries", "clearances", "defensiveActions", "blocks", "saves", "goalsPrevented",
  // Fouls committed and suffered, balls lost (116): the list's rows sum them too.
  "fouls", "wasFouled", "dispossessed",
];
const metricKeys = [...PLAYER_COUNT_METRICS, "passAccuracy", "duelRate"];
const conditionKeys = new Set([
  "goals", "assists", "xg", "xa", "shots", "shotsOnTarget", "chancesCreated", "touchesBox",
  "dribbles", "passesAccurate", "passAccuracy", "passesFinalThird", "touches", "duelsWon",
  "tackles", "interceptions", "recoveries", "clearances", "saves",
]);
const snake = (value) => value.replace(/[A-Z]/g, (letter) => `_${letter.toLowerCase()}`);
const validDay = (value) =>
  /^\d{4}-\d{2}-\d{2}$/.test(value) && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;

// Membership and ranking compare derived numbers at twelve decimals (legacy rule).
export const comparisonNumberSql = (expression) => `round((${expression})::numeric,12)`;

function numberParam(params, name, fallback, { min = -1e6, max = 1e6 } = {}) {
  if (!params.has(name) || params.get(name) === "") return fallback;
  const raw = params.get(name),
    value = Number(raw);
  if (!/^-?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(raw) || !Number.isFinite(value) || value < min || value > max)
    reject(400, `Filtre ${name} invalide.`);
  return value;
}
function option(params, name, values, fallback) {
  const value = params.get(name) || fallback;
  if (!values.includes(value)) reject(400, `Filtre ${name} invalide.`);
  return value;
}

/**
 * `group`: the role groups a player's profile is compared in (roleDefinitions: G, D, M,
 * and O for the attacking midfielders and the forwards). `pos` reads lines, and its M
 * holds the attacking midfielders: a forward's group was asked as `pos=M,A`, 3,081
 * players of the Top 7 and UEFA cups on 11 November 2026 of which the page kept the O.
 */
const ROLE_GROUPS = ["G", "D", "M", "O"];

/**
 * `whole=1`: the selection in pages of this many players, where a page holds 100 at most.
 * A player's profile compares him with his whole position group: 1,988 midfielders of
 * the Top 7 and UEFA cups on 11 November 2026. The statement works the whole selection
 * out before it keeps a page, so twenty pages cost it twenty times (0.15 to 0.4 s each
 * on the base), against 0.8 s for them all at once.
 */
export const WHOLE_PAGE = 3000;

const TEAM_ID = /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/;

export function parsePlayerRead(params) {
  validateParams(params, [
    "season", "league", "leagues", "generation", "q", "minutes", "minTotalMinutes", "teams", "pos", "role", "venue", "result",
    "gmin", "smin", "from", "to", "stats", "match", "basis", "sort", "direction", "ranking", "page", "limit", "whole", "group",
    "detail", "v",
  ]);
  const detail = params.get("detail");
  if (detail !== null && detail !== "profile") reject(400, "Détail invalide.");
  // A selection of profiles or a versioned directory read is fenced by its own version (`v`),
  // never alongside a publication generation.
  const pin = params.get("v");
  if ((pin !== null && (params.has("generation") || !/^[a-f0-9]{16}$/.test(pin))) || (detail && params.has("generation")))
    reject(400, "Publication invalide.");
  const whole = params.get("whole");
  if (whole !== null && whole !== "1") reject(400, "Pagination invalide.");
  const scope = parseReadScope(params),
    page = readPageArgs(params);
  if (whole) {
    page.limit = WHOLE_PAGE;
    page.offset = (page.page - 1) * WHOLE_PAGE;
  }
  const q = (params.get("q") || "").trim();
  if (q.length > 100 || /[\u0000-\u001f\u007f]/.test(q)) reject(400, "Recherche invalide.");
  const positions = params.get("pos") ? [...new Set(params.get("pos").split(","))] : [];
  if (positions.some((value) => !["G", "D", "M", "A"].includes(value))) reject(400, "Poste invalide.");
  const groups = params.get("group") ? [...new Set(params.get("group").split(","))] : [];
  if (groups.some((value) => !ROLE_GROUPS.includes(value))) reject(400, "Poste invalide.");
  const rawTeams = params.get("teams");
  const parsedTeams = rawTeams ? rawTeams.split(",") : [];
  if (parsedTeams.length > 60 || parsedTeams.some((id) => !TEAM_ID.test(id))) reject(400, "Équipes invalides.");
  const teamIds = [...new Set(parsedTeams)].sort();
  const from = params.get("from") || "",
    to = params.get("to") || "";
  if ((from && !validDay(from)) || (to && !validDay(to)) || (from && to && from > to)) reject(400, "Période invalide.");
  const match = params.get("match") || "all";
  if (match !== "all" && !/^m_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(match)) reject(400, "Match invalide.");
  const conditions = (params.get("stats") || "")
    .split(",")
    .filter(Boolean)
    .map((condition) => {
      const [key, raw, extra] = condition.split(":");
      if (!conditionKeys.has(key) || extra !== undefined || raw === undefined) reject(400, "Condition invalide.");
      return { key, min: numberParam(new URLSearchParams({ value: raw }), "value", null) };
    });
  if (conditions.length > 3 || conditions.some((condition) => condition.min === null)) reject(400, "Conditions invalides.");
  return {
    scope,
    ...page,
    whole: Boolean(whole),
    profiles: Boolean(detail),
    pin,
    q,
    positions,
    groups,
    teamIds,
    from,
    to,
    match,
    conditions,
    minutes: numberParam(params, "minutes", 1, { min: 0, max: 150 }),
    minTotalMinutes: numberParam(params, "minTotalMinutes", 0, { min: 0, max: 10000 }),
    grade: numberParam(params, "gmin", null, { min: 0, max: 100 }),
    minScore: numberParam(params, "smin", null, { min: 0, max: 100 }),
    role: option(params, "role", ["all", "starter", "sub"], "all"),
    venue: option(params, "venue", ["all", "home", "away"], "all"),
    result: option(params, "result", ["all", "win", "draw", "loss"], "all"),
    basis: option(params, "basis", ["total", "perMatch", "per90"], "perMatch"),
    sort: option(params, "sort", ["name", "matches", "minutes", "score", "grade", "finishingDelta", ...metricKeys], "grade"),
    direction: option(params, "direction", ["asc", "desc"], "desc"),
    ranking: option(params, "ranking", ["", "score", "grade", "goals", "assists", "clinical", "wasteful"], ""),
  };
}

// Line of a PitchAPI position id (legacy positionLineSql): AM is the attacking midfield.
export function positionLineSql(value) {
  return `CASE WHEN ${value} IN(0,11) THEN 'G'
    WHEN ${value}=1 OR ${value}>=30 AND ${value}<40 OR ${value} IN(51,59) THEN 'D'
    WHEN ${value}=2 OR ${value}>=50 AND ${value}<80 THEN 'M'
    WHEN ${value}>=80 AND ${value}<90 THEN 'AM'
    WHEN ${value}=3 OR ${value}>=90 AND ${value}<120 THEN 'A' END`;
}

const roleDefinitions = {
  G: { label: "Gardien", group: "G", peers: "gardiens", positionId: 11 },
  D: { label: "Défenseur", group: "D", peers: "défenseurs", positionId: 31 },
  M: { label: "Milieu", group: "M", peers: "milieux", positionId: 61 },
  AM: { label: "Milieu offensif", group: "O", peers: "milieux offensifs et attaquants", positionId: 81 },
  A: { label: "Attaquant", group: "O", peers: "milieux offensifs et attaquants", positionId: 91 },
};
const countProjectionFor = (keys) =>
  keys
    .flatMap((key) => {
      const column = `p.${snake(key)}`,
        valid = finiteSql(column);
      return [
        `sum(${column}) FILTER(WHERE ${valid}) AS "${key}_sum"`,
        `count(*) FILTER(WHERE ${valid})::int AS "${key}_count"`,
        `sum(p.minutes) FILTER(WHERE ${valid}) AS "${key}_minutes"`,
      ];
    })
    .join(",\n");
const countProjection = countProjectionFor(PLAYER_COUNT_METRICS);
const ratioDefinitions = {
  passAccuracy: {
    numerator: "p.passes_accurate",
    denominator: "p.passes_attempted",
    valid: `${finiteSql("p.passes_accurate")} AND ${finiteSql("p.passes_attempted")} AND p.passes_attempted>0`,
  },
  duelRate: {
    numerator: "p.duels_won",
    denominator: "(p.duels_won+p.duels_lost)",
    valid: `${finiteSql("p.duels_won")} AND ${finiteSql("p.duels_lost")} AND p.duels_won+p.duels_lost>0`,
  },
};
const ratioProjectionFor = (keys) =>
  keys
    .flatMap((key) => {
      const ratio = ratioDefinitions[key];
      return [
        `sum(${ratio.numerator}) FILTER(WHERE ${ratio.valid}) AS "${key}_numerator"`,
        `sum(${ratio.denominator}) FILTER(WHERE ${ratio.valid}) AS "${key}_denominator"`,
        `count(*) FILTER(WHERE ${ratio.valid})::int AS "${key}_count"`,
        `sum(p.minutes) FILTER(WHERE ${ratio.valid}) AS "${key}_minutes"`,
      ];
    })
    .join(",\n");
const ratioProjection = ratioProjectionFor(Object.keys(ratioDefinitions));

/**
 * The finishing gap's own support (VI-23 B2): the played rows that know both goals and xG. Its
 * sum is goals minus xG on those rows, so the gap compares one sample; « Efficaces » and
 * « Maladroits » count the goals and the xG of that sample too. The ordinary totals keep theirs.
 */
export const FINISHING = ["finishing_sum", "finishing_count", "finishing_minutes", "finishing_goals", "finishing_xg"];
const finishingProjectionFor = (a, { quote = true, played = false } = {}) => {
  const valid = `${played ? `${a}.minutes>0 AND ` : ""}${finiteSql(`${a}.goals`)} AND ${finiteSql(`${a}.xg`)}`,
    name = (key) => (quote ? `"${key}"` : key);
  return [
    `sum(${a}.goals-${a}.xg) FILTER(WHERE ${valid}) AS ${name("finishing_sum")}`,
    `count(*) FILTER(WHERE ${valid})::int AS ${name("finishing_count")}`,
    `sum(${a}.minutes) FILTER(WHERE ${valid}) AS ${name("finishing_minutes")}`,
    `sum(${a}.goals) FILTER(WHERE ${valid}) AS ${name("finishing_goals")}`,
    `sum(${a}.xg) FILTER(WHERE ${valid}) AS ${name("finishing_xg")}`,
  ].join(",\n");
};
const rollupFinishing = `sum(r.finishing_sum)::float8 AS "finishing_sum",sum(r.finishing_count)::int AS "finishing_count",
 sum(r.finishing_minutes)::float8 AS "finishing_minutes",sum(r.finishing_goals)::float8 AS "finishing_goals",sum(r.finishing_xg)::float8 AS "finishing_xg"`;

// The same sums read from the season's rows (api.player_list_editions): one row per
// player and edition, already restricted to the played matches and the finite values.
const rollupCounts = (keys) =>
  keys
    .flatMap((key) => {
      const column = `r.${snake(key)}`;
      return [
        `sum(${column}_sum)::float8 AS "${key}_sum"`,
        `sum(${column}_count)::int AS "${key}_count"`,
        `sum(${column}_minutes)::float8 AS "${key}_minutes"`,
      ];
    })
    .join(",\n");
const rollupRatios = (keys) =>
  keys
    .flatMap((key) => {
      const column = `r.${snake(key)}`;
      return [
        `sum(${column}_numerator)::float8 AS "${key}_numerator"`,
        `sum(${column}_denominator)::float8 AS "${key}_denominator"`,
        `sum(${column}_count)::int AS "${key}_count"`,
        `sum(${column}_minutes)::float8 AS "${key}_minutes"`,
      ];
    })
    .join(",\n");

/**
 * A page's player as the statements give him: four parts side by side, his row of the
 * page (p), the details read for the page (x), his sums (a) and his averages (v), put
 * together by playerReadRecord. They were merged in the statement (jsonb, a new document
 * at each merge): 0.51 s of the 0.84 s a position group of 1,988 players took on the
 * base on 11 November 2026.
 */
const recordSql = (details, averages) => `json_build_object('p',to_json(p),'x',${details},'a',to_json(a)${averages ? ",'v',to_json(v)" : ""})`;

/**
 * The appearance filters of a players read (scope, generation, match, period, context).
 * editions is the scope resolved to ids (resolveEditions).
 */
export function appearanceWhere(filters, params, values, editions, alias = "a") {
  const b = (value) => bindValue(values, value);
  const where = [idScopeWhere(alias, filters.scope, editions, values)];
  if (params.has("generation")) where.push(`EXISTS(SELECT 1 FROM publication WHERE generation=${b(params.get("generation"))})`);
  // A season is its finished matches (VI-23 B1), as the calculator's rows (128) read them; one
  // match asked by its id is read as it is, whatever its status.
  if (filters.match && filters.match !== "all") where.push(`${alias}.match_id=api.internal_id('match',${b(filters.match)})`);
  else where.push(`${alias}.status='finished'`);
  if (filters.from) where.push(`${alias}.date>=${b(filters.from)}::date`);
  if (filters.to) where.push(`${alias}.date<=${b(filters.to)}::date`);
  if (filters.role && filters.role !== "all") where.push(`${alias}.starter IS ${filters.role === "starter" ? "TRUE" : "FALSE"}`);
  if (filters.venue && filters.venue !== "all") where.push(`${alias}.team_id=${alias}.${filters.venue}_team_id`);
  if (filters.result && filters.result !== "all") {
    const own = `CASE WHEN ${alias}.team_id=${alias}.home_team_id THEN ${alias}.home_score ELSE ${alias}.away_score END`;
    const other = `CASE WHEN ${alias}.team_id=${alias}.home_team_id THEN ${alias}.away_score ELSE ${alias}.home_score END`;
    where.push(
      `${alias}.team_id IN(${alias}.home_team_id,${alias}.away_team_id)`,
      `(${own}) IS NOT NULL`,
      `(${other}) IS NOT NULL`,
      `(${own})${{ win: ">", loss: "<", draw: "=" }[filters.result]}(${other})`,
    );
  }
  return where.join(" AND ");
}

/**
 * What a players read selects, whichever rows it reads: the metrics that eligibility
 * and ordering need for every player (the others are computed for the page only), the
 * thresholds, the order and the page. Both statements name their per-player sums `a`
 * ("<key>_sum", "_count", "_minutes"; a ratio's "_numerator", "_denominator") and the
 * player's row `d`; nameSort is the folded name the order compares.
 */
/**
 * The page of the selection, each player with his rank in it (result_order).
 * A whole selection keeps its page by that rank. Behind LIMIT … OFFSET the planner
 * expects a single row once the offset passes the players it expects in the selection,
 * and then reads each detail again for every player of the page: of the 36,841 profiles
 * of every competition (30,984 expected), the page from the 33,001st took 7.5 to 11.5 s
 * on the base on 11 November 2026, against 1.1 to 1.8 s by rank, with the same answer.
 * A list's page keeps LIMIT … OFFSET, which stops at its twenty players (0.28 s against
 * 0.32 s by rank, the same day).
 */
function pageSql(filters, order, limit, offset) {
  const ranked = `SELECT d.*,row_number() OVER(ORDER BY ${order}) result_order FROM filtered d`;
  return filters.whole
    ? `page AS MATERIALIZED (SELECT n.* FROM (${ranked}) n WHERE n.result_order>${offset} ORDER BY n.result_order LIMIT ${limit})`
    : `page AS MATERIALIZED (${ranked} ORDER BY ${order} LIMIT ${limit} OFFSET ${offset})`;
}

function playerSelection(filters, values, nameSort) {
  const b = (value) => bindValue(values, value);
  const metricValue = (key) => {
    if (key === "finishingDelta")
      return filters.basis === "total"
        ? `a."finishing_sum"`
        : filters.basis === "per90"
          ? `90.0*a."finishing_sum"/nullif(a."finishing_minutes",0)`
          : `a."finishing_sum"/nullif(a."finishing_count",0)`;
    if (Object.hasOwn(ratioDefinitions, key)) return `100.0*a."${key}_numerator"/nullif(a."${key}_denominator",0)`;
    return filters.basis === "total"
      ? `a."${key}_sum"`
      : filters.basis === "per90"
        ? `90.0*a."${key}_sum"/nullif(a."${key}_minutes",0)`
        : `a."${key}_sum"/nullif(a."${key}_count",0)`;
  };
  // Eligibility and ordering aggregate only the metrics they need; the page's
  // players get their complete profile after LIMIT, from the same played rows.
  const requiredMetrics = new Set(filters.conditions.map(({ key }) => key));
  const rankingMetrics = { score: [], grade: [], goals: ["goals", "xg"], assists: ["assists", "xa"], clinical: ["goals", "xg"], wasteful: ["goals", "xg"] };
  const finishingRequired = filters.ranking ? ["clinical", "wasteful"].includes(filters.ranking) : filters.sort === "finishingDelta";
  for (const key of filters.ranking
    ? rankingMetrics[filters.ranking]
    : finishingRequired
      ? ["goals", "xg"]
      : metricKeys.includes(filters.sort)
        ? [filters.sort]
        : [])
    requiredMetrics.add(key);
  const earlyCounts = PLAYER_COUNT_METRICS.filter((key) => requiredMetrics.has(key));
  const earlyRatios = Object.keys(ratioDefinitions).filter((key) => requiredMetrics.has(key));
  const sourceMetrics = new Set(earlyCounts);
  if (requiredMetrics.has("passAccuracy")) sourceMetrics.add("passesAccurate").add("passesAttempted");
  if (requiredMetrics.has("duelRate")) sourceMetrics.add("duelsWon").add("duelsLost");
  const earlyProfile = [
    ...earlyCounts.flatMap((key) => ["sum", "count", "minutes"].map((suffix) => `a."${key}_${suffix}"`)),
    ...earlyRatios.flatMap((key) => ["numerator", "denominator", "count", "minutes"].map((suffix) => `a."${key}_${suffix}"`)),
    ...metricKeys.filter((key) => requiredMetrics.has(key)).map((key) => `${metricValue(key)} AS "${key}"`),
    ...(finishingRequired ? [...FINISHING.map((key) => `a."${key}"`), `${metricValue("finishingDelta")} AS "finishingDelta"`] : []),
  ].join(",\n");
  const averageMetrics = metricKeys.map((key) => `${metricValue(key)} AS "${key}"`).join(",\n");
  const thresholds = ["true"];
  if (filters.minutes) thresholds.push(`${comparisonNumberSql("d.minutes")}>=${comparisonNumberSql(b(filters.minutes))}`);
  if (filters.minTotalMinutes)
    thresholds.push(`${comparisonNumberSql("d.total_minutes")}>=${comparisonNumberSql(b(filters.minTotalMinutes))}`);
  if (filters.grade !== null) thresholds.push(`${comparisonNumberSql("d.grade")}>=${comparisonNumberSql(b(filters.grade))}`);
  if (filters.minScore !== null)
    thresholds.push(`d.vega_score IS NOT NULL AND ${comparisonNumberSql("d.vega_score")}>=${comparisonNumberSql(b(filters.minScore))}`);
  if (filters.positions.length)
    thresholds.push(`CASE WHEN d.role_code IN('AM','M') THEN 'M' ELSE d.role_code END=ANY(${b(filters.positions)}::text[])`);
  if (filters.groups.length)
    thresholds.push(`CASE WHEN d.role_code IN('AM','A') THEN 'O' ELSE d.role_code END=ANY(${b(filters.groups)}::text[])`);
  for (const { key, min } of filters.conditions)
    thresholds.push(`${comparisonNumberSql(`d."${key}"`)}>=${comparisonNumberSql(b(min))}`);
  if (filters.q)
    thresholds.push(
      `${normalizedSql("concat_ws(' ',d.name,array_to_string(d.teams,' · '),array_to_string(d.leagues,' · '),d.search_aliases)")} LIKE ${b(`%${likeText(filters.q)}%`)}`,
    );
  const ranking = {
    // The Vega score of the season (the power ranking, rankings.mjs): every ranked player.
    score: {
      eligible: "d.vega_score IS NOT NULL",
      order: `${comparisonNumberSql("d.vega_score")} DESC NULLS LAST,d.matches DESC`,
    },
    grade: {
      eligible: `d.grade_count>=${MIN_GRADED_MATCHES}`,
      order: `${comparisonNumberSql("d.grade")} DESC NULLS LAST,d.grade_count DESC`,
    },
    goals: {
      eligible: `d."goals_count">0 AND ${comparisonNumberSql('d."goals_sum"')}>0`,
      order: `${comparisonNumberSql("d.goals")} DESC,${comparisonNumberSql("coalesce(d.xg,0)")} DESC`,
    },
    assists: {
      eligible: `d."assists_count">0 AND ${comparisonNumberSql('d."assists_sum"')}>0`,
      order: `${comparisonNumberSql("d.assists")} DESC,${comparisonNumberSql("coalesce(d.xa,0)")} DESC`,
    },
    // Four goals, or three xG, on the matches that know both (the gap's own sample).
    clinical: {
      eligible: `${comparisonNumberSql('d."finishing_goals"')}>=4 AND d."finishing_count">0`,
      order: `${comparisonNumberSql('d."finishingDelta"')} DESC`,
    },
    wasteful: {
      eligible: `${comparisonNumberSql('d."finishing_xg"')}>=3 AND d."finishing_count">0`,
      order: `${comparisonNumberSql('d."finishingDelta"')} ASC`,
    },
  }[filters.ranking];
  if (ranking) thresholds.push(ranking.eligible);
  const names = `${nameSort} ASC,d.name COLLATE "C" ASC,d.player_id ASC`;
  const order = ranking
    ? `${ranking.order},${names}`
    : filters.sort === "name"
      ? `${nameSort} ${filters.direction},d.name COLLATE "C" ${filters.direction},d.player_id ASC`
      : `${filters.sort === "matches" ? 'd."matches"' : comparisonNumberSql(`d."${filters.sort === "score" ? "vega_score" : filters.sort}"`)} ${filters.direction} NULLS LAST,${names}`;
  return {
    metricValue,
    finishingRequired,
    earlyCounts,
    earlyRatios,
    sourceMetrics,
    earlyProfile,
    // The page's averages on the asked basis: a profile carries the sums, not them.
    averages: filters.profiles
      ? ""
      : `\n CROSS JOIN LATERAL (SELECT ${averageMetrics},${metricValue("finishingDelta")} AS "finishingDelta") v`,
    thresholds: thresholds.join(" AND "),
    order,
    limit: b(filters.limit),
    offset: b(filters.offset),
  };
}

const round1 = (value) => (Number.isFinite(Number(value)) ? Math.round(Number(value) * 10) / 10 : null);

const formatPlayerLevelPower = (lv) => ({
  rank: lv.rank,
  score: round1(lv.score),
  role: lv.position,
  position: POSITION_LABEL[lv.position] ?? lv.position,
  positionKey: lv.position,
  roleRank: lv.position_rank,
  positionRank: lv.position_rank,
  ownContribution: round1(lv.own),
  clubLevel: round1(lv.club),
  linked: lv.linked !== false,
  eligible: lv.eligible !== false,
  measured: lv.measured !== false,
  provisional: levelReason(lv) !== null,
  universe: lv.universe ?? "men",
  provisionalReason: levelReason(lv),
});

const vegaScoreJoinSql = (sidBind, idExpr) =>
  `\n LEFT JOIN (SELECT coalesce(lv.player_key,pp.player_key) player_key,coalesce(lv.score,pp.score) score FROM (SELECT player_key,score FROM api.player_levels_keys WHERE season_id=${sidBind}::smallint) lv FULL OUTER JOIN (SELECT player_key,score FROM api.power_players_keys WHERE season_id=${sidBind}::smallint) pp USING(player_key)) vs ON vs.player_key=${idExpr}`;

const inlinePlayerPowerSql = (sidBind) => `,
 coalesce((SELECT jsonb_agg(jsonb_build_object('level',to_jsonb(lv),'row',to_jsonb(pp),'roles',coalesce(pr.roles,'[]'::jsonb)))
   FROM (SELECT internal_id FROM page) pg
   LEFT JOIN api.player_levels lv ON lv.season_id=${sidBind}::smallint AND lv.player_key=pg.internal_id
   LEFT JOIN api.power_players pp ON pp.season_id=${sidBind}::smallint AND pp.player_key=pg.internal_id
   LEFT JOIN (
     SELECT r.player_key,jsonb_agg(to_jsonb(r) ORDER BY r.minutes DESC,r.role) roles
     FROM api.power_player_roles r
     WHERE r.season_id=${sidBind}::smallint AND r.player_key=ANY(ARRAY(SELECT internal_id FROM page))
     GROUP BY r.player_key
   ) pr ON pr.player_key=pg.internal_id AND lv.player_key IS NULL
   WHERE lv.player_key IS NOT NULL OR pp.player_key IS NOT NULL),'[]'::jsonb) power`;

/** The read on the appearances: any filter. editions is the scope resolved to ids. */
export function playerReadQuery(filters, params, editions, { includePower = false } = {}) {
  const values = [],
    publication = publicationSql(filters.scope, values);
  const where = appearanceWhere(filters, params, values, editions);
  const { finishingRequired, earlyCounts, earlyRatios, sourceMetrics, earlyProfile, averages, thresholds, order, limit, offset } = playerSelection(
    filters,
    values,
    normalizedSql("d.name"),
  );
  const earlyAggregates = [countProjectionFor(earlyCounts), ratioProjectionFor(earlyRatios), finishingRequired ? finishingProjectionFor("p") : ""]
    .filter(Boolean)
    .join(",\n");
  // The Vega score of the season, read for ranking, sorting or filtering (smin) by it.
  const scored = filters.ranking === "score" || filters.sort === "score" || filters.minScore !== null;
  const identityColumns = `s.player_id,s.player_name AS name,s.image_url,s.match_id,s.date,s.team,s.team_id,s.league_id,s.league,s.position_number`;
  const identityJson = (alias) =>
    `CASE WHEN ${alias}.player_id IS NULL THEN NULL ELSE json_build_object('id',api.public_id('match',${alias}.match_id)||':'||p.player_id,
     'name',${alias}.name,'image_url',${alias}.image_url,'date',${alias}.date,'team',${alias}.team,
     'team_id',api.public_id('team',${alias}.team_id),'league_id',${alias}.league_id,'league',${alias}.league,
     'position_number',${alias}.position_number) END`;
  const teamThreshold = filters.teamIds?.length
    ? ` AND d.internal_team_ids && ARRAY(SELECT api.internal_id('team',t) FROM unnest(${bindValue(values, filters.teamIds)}::text[]) t)`
    : "";
  const sql = `/*vega:v2:players*/
WITH publication AS MATERIALIZED (${publication}),
source AS MATERIALIZED (
 SELECT a.season_id,a.match_id,a.player_id,a.player_name,a.image_url,a.team_id,a.team,a.league_id,a.league,a.date,
 a.minutes,a.grade_z,a.starter,a.position_number,${[...sourceMetrics].map((key) => `a.${snake(key)},`).join("")}
 row_number() OVER(ORDER BY a.league_id,a.date NULLS LAST,a.kickoff_at NULLS LAST,a.match_id,a.player_id) source_order
 FROM api.player_appearances a WHERE ${where}
), identities AS (
 SELECT ${identityColumns} FROM (SELECT DISTINCT ON(player_id) * FROM source ORDER BY player_id,date DESC NULLS LAST,source_order) s
), played AS MATERIALIZED (
 SELECT s.*,${positionLineSql("s.position_number")} role_code FROM source s WHERE s.minutes>0
), latest AS (
 SELECT ${identityColumns} FROM (SELECT DISTINCT ON(player_id) * FROM played ORDER BY player_id,date DESC NULLS LAST,source_order) s
), unknown AS (
 SELECT s.player_id,count(DISTINCT s.match_id)::int amount FROM source s WHERE s.minutes IS NULL GROUP BY s.player_id
), leagues AS (
 SELECT player_id,array_agg(league ORDER BY first_order) names FROM (
   SELECT player_id,league,min(source_order) first_order FROM source WHERE league IS NOT NULL AND league<>'' GROUP BY player_id,league
 ) l GROUP BY player_id
), teams AS (
 SELECT player_id,array_agg(team ORDER BY first_order) names FROM (
   SELECT player_id,team,min(source_order) first_order FROM played WHERE team IS NOT NULL AND team<>'' GROUP BY player_id,team
 ) t GROUP BY player_id
), position_totals AS (
 SELECT player_id,role_code,CASE WHEN role_code IN('AM','A') THEN 'O' ELSE role_code END role_group,
 sum(minutes) minutes,min(source_order) first_order FROM played WHERE role_code IS NOT NULL GROUP BY player_id,role_code
), group_totals AS (
 SELECT player_id,role_group,sum(minutes) minutes,min(first_order) first_order FROM position_totals GROUP BY player_id,role_group
), main_group AS (
 SELECT DISTINCT ON(player_id) * FROM group_totals ORDER BY player_id,minutes DESC,first_order
), main_role AS (
 SELECT DISTINCT ON(p.player_id) p.player_id,p.role_code FROM position_totals p JOIN main_group g USING(player_id,role_group)
 ORDER BY p.player_id,p.minutes DESC,p.first_order
), aggregates AS (
 SELECT p.player_id,count(*)::int matches,sum(p.minutes) total_minutes,
 count(*) FILTER(WHERE p.starter IS TRUE)::int starts,count(*) FILTER(WHERE p.starter IS NOT NULL)::int known_starts,
 ${seasonGradeSql(`sum(p.minutes*p.grade_z) FILTER(WHERE ${GRADED("p")})`, `sum(p.minutes) FILTER(WHERE ${GRADED("p")})`)} grade,
 count(*) FILTER(WHERE ${GRADED("p")})::int grade_count,
 array_agg(DISTINCT p.team_id) FILTER(WHERE p.team_id IS NOT NULL) internal_team_ids,
 array_agg(DISTINCT p.league_id) FILTER(WHERE p.league_id IS NOT NULL) league_ids${earlyAggregates ? `,\n${earlyAggregates}` : ""}
 FROM played p GROUP BY p.player_id
), averages AS (
 SELECT i.player_id internal_id,api.public_id('player',i.player_id) player_id,
 coalesce(nullif(l.name,''),nullif(i.name,''),'Joueur') name,coalesce(l.image_url,i.image_url) image_url,
 coalesce(t.names,CASE WHEN i.team IS NOT NULL AND i.team<>'' THEN ARRAY[i.team] ELSE '{}'::text[] END) teams,
 coalesce(le.names,'{}'::text[]) leagues,coalesce(r.role_code,${positionLineSql("i.position_number")}) role_code,
 coalesce(a.matches,0) matches,CASE WHEN a.matches>0 THEN a.total_minutes/a.matches WHEN u.amount>0 THEN NULL ELSE 0 END minutes,
 coalesce(a.total_minutes,0) total_minutes,coalesce(a.starts,0) starts,coalesce(a.known_starts,0) known_starts,
 coalesce(u.amount,0) unknown_minutes,a.grade,coalesce(a.grade_count,0) grade_count,
 coalesce(a.internal_team_ids,'{}'::int[]) internal_team_ids,coalesce(a.league_ids,'{}'::text[]) league_ids,
 al.search_aliases${scored ? ",vs.score vega_score" : ""}${earlyProfile ? `,\n${earlyProfile}` : ""}
 FROM identities i LEFT JOIN aggregates a USING(player_id) LEFT JOIN latest l USING(player_id)
 LEFT JOIN unknown u USING(player_id) LEFT JOIN teams t USING(player_id) LEFT JOIN leagues le USING(player_id)
 LEFT JOIN main_role r USING(player_id) LEFT JOIN api.player_search_aliases al ON al.player_id=i.player_id${
   scored ? vegaScoreJoinSql(bindValue(values, editions.seasonId), "i.player_id") : ""
 }
), filtered AS MATERIALIZED (SELECT d.* FROM averages d WHERE ${thresholds}${teamThreshold}),
${pageSql(filters, order, limit, offset)},
page_metrics AS (
 SELECT p.player_id,${countProjection},${ratioProjection},${finishingProjectionFor("p")}
 FROM api.player_appearances p
 -- The played rows of the page's players: the same filters as source, minutes > 0
 -- (re-applied rather than joined to the played CTE; the page's players are given as
 -- one array, an index condition on the player).
 WHERE ${appearanceWhere(filters, params, values, editions, "p")} AND p.minutes>0 AND p.player_id=ANY(ARRAY(SELECT internal_id FROM page))
 GROUP BY p.player_id
), page_records AS (
 SELECT p.result_order,${recordSql(`json_build_object(
     'team_ids',coalesce((SELECT jsonb_agg(api.public_id('team',x) ORDER BY api.public_id('team',x)) FROM unnest(p.internal_team_ids) x),'[]'::jsonb),
     'identity',(SELECT ${identityJson("i")} FROM identities i WHERE i.player_id=p.internal_id),
     'latest',(SELECT ${identityJson("l")} FROM latest l WHERE l.player_id=p.internal_id))`, averages)} AS record
 FROM page p LEFT JOIN page_metrics a ON a.player_id=p.internal_id${averages}
)
SELECT publication.*,(SELECT count(*)::int FROM filtered) total,
 coalesce((SELECT json_agg(p.record ORDER BY p.result_order) FROM page_records p),'[]'::json) players,
 coalesce((SELECT jsonb_agg(jsonb_build_object('id',t.public_id,'name',t.name,'imageUrl',t.image_url) ORDER BY t.public_id)
   FROM api.team_keys t WHERE t.team_id IN(SELECT unnest(internal_team_ids) FROM page)),'[]'::jsonb) teams${
   includePower ? inlinePlayerPowerSql(bindValue(values, editions.seasonId)) : ""
 }
FROM publication`;
  return { sql, values };
}

// The sums of api.player_list_editions (060) for the rows `f` of one player and edition:
// a metric over his played matches that give it, how many do, and their minutes.
const listCounts = (keys) =>
  keys.flatMap((key) => {
    const column = `f.${snake(key)}`,
      valid = `f.minutes>0 AND ${finiteSql(column)}`;
    return [
      `sum(${column}) FILTER(WHERE ${valid}) ${snake(key)}_sum`,
      `count(*) FILTER(WHERE ${valid})::int ${snake(key)}_count`,
      `sum(f.minutes) FILTER(WHERE ${valid}) ${snake(key)}_minutes`,
    ];
  });
const listRatios = (keys) =>
  keys.flatMap((key) => {
    const ratio = ratioDefinitions[key],
      on = (text) => text.replaceAll("p.", "f."),
      valid = `f.minutes>0 AND ${on(ratio.valid)}`;
    return [
      `sum(${on(ratio.numerator)}) FILTER(WHERE ${valid}) ${snake(key)}_numerator`,
      `sum(${on(ratio.denominator)}) FILTER(WHERE ${valid}) ${snake(key)}_denominator`,
      `count(*) FILTER(WHERE ${valid})::int ${snake(key)}_count`,
      `sum(f.minutes) FILTER(WHERE ${valid}) ${snake(key)}_minutes`,
    ];
  });
// A date or a kick-off that is not known comes last.
const LAST = "9223372036854775807";

/**
 * The season's rows of a request that filters appearances, worked out from them in one
 * read: the columns of api.player_list_editions, _teams and _positions (060) that
 * playerRollupQuery reads, for the appearances the filters keep.
 *
 * The appearances are read once (facts). A player's most recent row of an edition, and
 * his most recent played one, are the smallest of his rows' keys (date, kick-off, match,
 * then the row's club and position): no sort. first_order is a row's key, oldest first,
 * where the calculator stores a rank: both only order a player's rows. Every metric is
 * summed for the page's players alone (list_metrics, after the page); the thresholds'
 * and the order's metrics for every player.
 *
 * The statement on the appearances (playerReadQuery) read them twice and sorted them
 * four times: 7 to 9 s for the home matches of every competition of 2026/2027 on
 * 11 November 2026 (239,000 rows), against the 8 s limit.
 */
function appearanceRows(filters, params, values, editions, earlyCounts, earlyRatios, finishingRequired) {
  const day = `(a.date-DATE '1970-01-01')::bigint`,
    kick = `coalesce((extract(epoch FROM a.kickoff_at)*1000000)::bigint,${LAST})`;
  // Most recent first: date DESC NULLS LAST, kick-off NULLS LAST, match.
  const recent = `ARRAY[coalesce(-f.day,${LAST}),f.kick,f.match_id::bigint,coalesce(f.team_id::bigint,-1),coalesce(f.position_number::bigint,-1)]`;
  const unpack = (key, prefix) => `x.${key}[3]::int ${prefix}_match_id,
   CASE WHEN x.${key}[1]<>${LAST} THEN DATE '1970-01-01'+(-x.${key}[1])::int END ${prefix}_date,nullif(x.${key}[2],${LAST}) ${prefix}_kickoff,
   nullif(x.${key}[4],-1)::int ${prefix}_team_id,nullif(x.${key}[5],-1)::int ${prefix}_position`;
  // The finishing gap's own support, by the names of api.player_list_editions (128).
  const finishing = finishingProjectionFor("f", { quote: false, played: true });
  const early = [...listCounts(earlyCounts), ...listRatios(earlyRatios), ...(finishingRequired ? [finishing] : [])];
  const before = `facts AS MATERIALIZED (
 SELECT a.season_id,a.competition_season_id,a.match_id,a.player_id,a.team_id,a.position_number,a.starter,a.minutes,a.grade_z,
 ${PLAYER_COUNT_METRICS.map((key) => `a.${snake(key)}`).join(",")},
 ${day} AS day,${kick} AS kick,ARRAY[coalesce(${day},${LAST}),${kick},a.match_id::bigint] AS ord
 FROM api.player_appearances a WHERE ${appearanceWhere(filters, params, values, editions)}
), list_editions AS MATERIALIZED (
 SELECT x.*,${unpack("i", "identity")},${unpack("l", "latest")} FROM (
   SELECT f.season_id,f.competition_season_id,f.player_id,
   count(*) FILTER(WHERE f.minutes>0)::int matches,coalesce(sum(f.minutes) FILTER(WHERE f.minutes>0),0) total_minutes,
   count(*) FILTER(WHERE f.minutes IS NULL)::int unknown_matches,
   count(*) FILTER(WHERE f.minutes>0 AND f.starter IS TRUE)::int starts,
   count(*) FILTER(WHERE f.minutes>0 AND f.starter IS NOT NULL)::int known_starts,
   sum(f.minutes*f.grade_z) FILTER(WHERE ${GRADED("f")}) grade_zm,
   coalesce(sum(f.minutes) FILTER(WHERE ${GRADED("f")}),0)::int grade_minutes,
   count(*) FILTER(WHERE ${GRADED("f")})::int grade_count,
   min(${recent}) i,min(${recent}) FILTER(WHERE f.minutes>0) l${early.length ? `,\n   ${early.join(",")}` : ""}
   FROM facts f GROUP BY f.season_id,f.competition_season_id,f.player_id
 ) x
), list_teams AS MATERIALIZED (
 SELECT f.season_id,f.competition_season_id,f.player_id,f.team_id,min(f.ord) first_order
 FROM facts f WHERE f.minutes>0 AND f.team_id IS NOT NULL GROUP BY f.season_id,f.competition_season_id,f.player_id,f.team_id
), list_positions AS MATERIALIZED (
 SELECT f.season_id,f.competition_season_id,f.player_id,f.position_number,sum(f.minutes) minutes,min(f.ord) first_order
 FROM facts f WHERE f.minutes>0 AND f.position_number IS NOT NULL
 GROUP BY f.season_id,f.competition_season_id,f.player_id,f.position_number
),
`;
  const afterPage = `list_metrics AS MATERIALIZED (
 SELECT f.season_id,f.competition_season_id,f.player_id,${[...listCounts(PLAYER_COUNT_METRICS), ...listRatios(Object.keys(ratioDefinitions)), finishing].join(",")}
 FROM facts f WHERE f.player_id=ANY(ARRAY(SELECT internal_id FROM page)) GROUP BY f.season_id,f.competition_season_id,f.player_id
),
`;
  return { before, afterPage };
}

/** A request the season's rows answer: no filter on which appearances count. */
export const supportsPlayerRollup = (filters) =>
  filters.match === "all" && !filters.from && !filters.to && filters.role === "all" && filters.venue === "all" && filters.result === "all";

/**
 * The read on the season's rows (one per player and edition, kept by the calculator):
 * the same response as playerReadQuery for a request that filters no appearance.
 *
 * Every player of the scope gets only what the thresholds and the order need: his
 * sums, his name, and his role or his clubs and leagues when a position or a text is
 * asked. The rest (identity, latest match, clubs, leagues, role, every metric) is read
 * after LIMIT, for the page's players alone.
 *
 * The appearance read orders a player's rows by league, date, kick-off and match. The
 * season's rows keep that order inside an edition (first_order, the identity and latest
 * rows); across editions the league id decides, as there: a league has one edition in
 * a season.
 */
export function playerRollupQuery(filters, params, editions, { fromAppearances = false, includePower = false } = {}) {
  const values = [],
    publication = publicationSql(filters.scope, values);
  const scope = (alias) => idScopeWhere(alias, filters.scope, editions, values);
  // The season's rows: the calculator's tables, or the same rows worked out from the
  // appearances a request filters (appearanceRows).
  const rows = fromAppearances
    ? { editions: "list_editions", teams: "list_teams", positions: "list_positions", metrics: "list_metrics" }
    : { editions: "api.player_list_editions", teams: "api.player_list_teams", positions: "api.player_list_positions", metrics: "page_editions" };
  const { finishingRequired, earlyCounts, earlyRatios, earlyProfile, averages, thresholds, order, limit, offset } = playerSelection(
    filters,
    values,
    "d.sort_name",
  );
  const generation = params.has("generation")
    ? ` AND EXISTS(SELECT 1 FROM publication WHERE generation=${bindValue(values, params.get("generation"))})`
    : "";
  const earlyAggregates = [rollupCounts(earlyCounts), rollupRatios(earlyRatios), finishingRequired ? rollupFinishing : ""].filter(Boolean).join(",\n");
  // The Vega score of the season, read for ranking, sorting or filtering (smin) by it.
  const scored = filters.ranking === "score" || filters.sort === "score" || filters.minScore !== null;
  // What the thresholds read beyond the sums; everything else waits for the page.
  const needsRole = filters.positions.length > 0 || filters.groups.length > 0,
    needsText = Boolean(filters.q);
  // Push minute thresholds into aggregates HAVING and restrict early identities/roles/names CTEs to
  // surviving players whenever minTotalMinutes, minutes, or teamIds narrows the candidate pool.
  const earlyHaving = [];
  if (filters.minTotalMinutes)
    earlyHaving.push(
      `${comparisonNumberSql("sum(r.total_minutes)::float8")}>=${comparisonNumberSql(bindValue(values, filters.minTotalMinutes))}`,
    );
  if (filters.minutes)
    earlyHaving.push(
      `sum(r.matches)::int>0 AND ${comparisonNumberSql("sum(r.total_minutes)::float8/nullif(sum(r.matches)::int,0)")}>=${comparisonNumberSql(bindValue(values, filters.minutes))}`,
    );
  const restrictEarlyDetails = earlyHaving.length > 0 || Boolean(filters.teamIds?.length);
  const earlyAggFilter = (alias) => (restrictEarlyDetails ? ` AND ${alias}.player_id IN(SELECT player_id FROM aggregates)` : "");
  const paged = (alias, early) => (early ? earlyAggFilter(alias) : ` AND ${alias}.player_id=ANY(ARRAY(SELECT internal_id FROM page))`);
  const edition = (alias) => `JOIN editions e ON e.competition_season_id=${alias}.competition_season_id`;
  // The most recent row of the player (prefix identity), or the most recent played one
  // (prefix latest, where he played): one candidate per edition, the first is kept.
  // Late calls read from page_editions (materialized once after LIMIT, PERF-API-2).
  const recent = (name, prefix, early) =>
    early
      ? `${name} AS (
 SELECT DISTINCT ON(r.player_id) r.player_id,r.${prefix}_match_id match_id,r.${prefix}_date date,r.${prefix}_team_id team_id,
 e.league_id,e.league,r.${prefix}_position position_number
 FROM ${rows.editions} r ${edition("r")}
 WHERE ${scope("r")}${earlyAggFilter("r")}${prefix === "latest" ? " AND r.matches>0" : ""}
 ORDER BY r.player_id,r.${prefix}_date DESC NULLS LAST,e.league_id,r.${prefix}_kickoff NULLS LAST,r.${prefix}_match_id
)`
      : `${name} AS (
 SELECT DISTINCT ON(r.player_id) r.player_id,r.${prefix}_match_id match_id,r.${prefix}_date date,r.${prefix}_team_id team_id,
 r.league_id,r.league,r.${prefix}_position position_number
 FROM page_editions r
 ${prefix === "latest" ? "WHERE r.matches>0" : ""}
 ORDER BY r.player_id,r.${prefix}_date DESC NULLS LAST,r.league_id,r.${prefix}_kickoff NULLS LAST,r.${prefix}_match_id
)`;
  // Sort-free HashAggregate tie-breaking (PERF-API-2): avoids global WindowAgg sort across all team/position rows.
  // Uses jsonb_agg(...)->0 so both integer first_order (table) and bigint[] first_order (fromAppearances) compare numerically.
  const teamNames = (early) => `team_names AS (
 SELECT player_id,array_agg(name ORDER BY first_league,first_ord) names FROM (
   SELECT r.player_id,t.name,
     (array_agg(e.league_id ORDER BY e.league_id,r.first_order))[1] first_league,
     (jsonb_agg(r.first_order ORDER BY e.league_id,r.first_order)->0) first_ord
   FROM ${early ? rows.teams : "page_teams"} r ${edition("r")}
   JOIN api.team_keys t ON t.team_id=r.team_id
   WHERE ${early ? `${scope("r")}${earlyAggFilter("r")} AND ` : ""}t.name<>''
   GROUP BY r.player_id,t.name
 ) n GROUP BY player_id
)`;
  const leagueNames = (early) =>
    early
      ? `league_names AS (
 SELECT player_id,array_agg(league ORDER BY first_league) names FROM (
   SELECT r.player_id,e.league,min(e.league_id) first_league FROM ${rows.editions} r ${edition("r")}
   WHERE ${scope("r")}${earlyAggFilter("r")} AND e.league<>'' GROUP BY r.player_id,e.league
 ) l GROUP BY player_id
)`
      : `league_names AS (
 SELECT player_id,array_agg(league ORDER BY first_league) names FROM (
   SELECT r.player_id,r.league,min(r.league_id) first_league FROM page_editions r
   WHERE r.league<>'' GROUP BY r.player_id,r.league
 ) l GROUP BY player_id
)`;
  const roles = (early) =>
    fromAppearances
      ? `main_role AS (
 SELECT DISTINCT ON(player_id) player_id,role_code FROM (
   SELECT player_id,role_code,minutes,first_league,first_ord,
     sum(minutes) OVER g group_minutes,
     first_value(first_league) OVER g group_first_league,
     first_value(first_ord) OVER g group_first_ord
   FROM (
     SELECT r.player_id,r.role_code,CASE WHEN r.role_code IN('AM','A') THEN 'O' ELSE r.role_code END role_group,
       sum(r.minutes) minutes,
       (array_agg(e.league_id ORDER BY e.league_id,r.first_order))[1] first_league,
       (jsonb_agg(r.first_order ORDER BY e.league_id,r.first_order)->0) first_ord
     FROM (
       SELECT r.player_id,r.competition_season_id,${positionLineSql("r.position_number")} role_code,r.minutes,r.first_order
       FROM ${rows.positions} r WHERE ${scope("r")}${paged("r", early)}
     ) r ${edition("r")}
     WHERE r.role_code IS NOT NULL GROUP BY r.player_id,r.role_code
   ) p
   WINDOW g AS (PARTITION BY player_id,role_group ORDER BY first_league,first_ord ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)
 ) r
 ORDER BY player_id,group_minutes DESC,group_first_league,group_first_ord,minutes DESC,first_league,first_ord
)`
      : `main_role AS (
 SELECT DISTINCT ON(player_id) player_id,role_code FROM (
   SELECT player_id,role_code,minutes,first_key,
     sum(minutes) OVER g group_minutes,
     min(first_key) OVER g group_first_key
   FROM (
     SELECT r.player_id,r.role_code,CASE WHEN r.role_code IN('AM','A') THEN 'O' ELSE r.role_code END role_group,
       sum(r.minutes) minutes,
       min(ARRAY[e.league_id,lpad(r.first_order::text,10,'0')]) first_key
     FROM (
       SELECT r.player_id,r.competition_season_id,${positionLineSql("r.position_number")} role_code,r.minutes,r.first_order
       FROM ${rows.positions} r WHERE ${scope("r")}${paged("r", early)}
     ) r ${edition("r")}
     WHERE r.role_code IS NOT NULL GROUP BY r.player_id,r.role_code
   ) p
   WINDOW g AS (PARTITION BY player_id,role_group)
 ) r
 ORDER BY player_id,group_minutes DESC,group_first_key,minutes DESC,first_key
)`;
  // Each detail is read once: before the thresholds for every player when they need
  // it, after LIMIT for the page's players otherwise. On indexed rollups without a
  // text query, identities stay after LIMIT and only the rare NULL main_role falls back.
  const earlyIdentity = needsText || (needsRole && fromAppearances);
  const details = [
    [earlyIdentity, (early) => recent("identities", "identity", early)],
    [needsRole, roles],
    [needsText, teamNames],
    [needsText, leagueNames],
  ];
  const detailSql = (early) =>
    details
      .filter(([needed]) => needed === early)
      .map(([, build]) => `${build(early)},\n`)
      .join("");
  const roleSql = `coalesce(mr.role_code,${positionLineSql("i.position_number")})`;
  const earlyRoleSql = earlyIdentity ? roleSql : "coalesce(mr.role_code,ir.role_code)";
  const lazyRoleFallbackJoin = () =>
    needsRole && !earlyIdentity
      ? `\n LEFT JOIN LATERAL (
   SELECT ${positionLineSql("r.identity_position")} role_code
   FROM ${rows.editions} r ${edition("r")}
   WHERE mr.role_code IS NULL AND ${scope("r")} AND r.player_id=a.player_id
   ORDER BY r.identity_date DESC NULLS LAST,e.league_id,r.identity_kickoff NULLS LAST,r.identity_match_id LIMIT 1
 ) ir ON mr.role_code IS NULL`
      : "";
  const teamsSql = `coalesce(t.names,CASE WHEN it.name IS NOT NULL AND it.name<>'' THEN ARRAY[it.name] ELSE '{}'::text[] END)`;
  const leaguesSql = `coalesce(le.names,'{}'::text[])`;
  // Set-based join on api.match_keys (PERF-API-2): replaces 6,000 correlated subqueries on 3,000-profile reads.
  const identityJson = (alias, team, mk, playerNameExpr = "p.raw_name", imageUrlExpr = "p.image_url") =>
    `CASE WHEN ${alias}.player_id IS NULL THEN NULL ELSE json_build_object('id',${mk}.public_id||':'||p.player_id,
     'name',${playerNameExpr},'image_url',${imageUrlExpr},'date',${alias}.date,'team',${team}.name,'team_id',${team}.public_id,
     'league_id',${alias}.league_id,'league',${alias}.league,'position_number',${alias}.position_number) END`;
  const prefIdentityJson = (prefix, team, mk) =>
    `CASE WHEN ${prefix}_player_id IS NULL THEN NULL ELSE json_build_object('id',${mk}.public_id||':'||p.player_id,
     'name',p.raw_name,'image_url',p.image_url,'date',${prefix}_date,'team',${team}.name,'team_id',${team}.public_id,
     'league_id',${prefix}_league_id,'league',${prefix}_league,'position_number',${prefix}_position_number) END`;
  const worked = fromAppearances ? appearanceRows(filters, params, values, editions, earlyCounts, earlyRatios, finishingRequired) : null;
  // For indexed rollup tables (!fromAppearances), probe player_list_{editions,teams,positions} per page player
  // via index-backed LEFT JOIN LATERAL (PERF-API-2): guarantees O(N log N) even when complex filters like
  // group=O cause the planner to underestimate `page` on whole=1 (3,000-36,000 rows), avoiding O(N^2) Nested Loops.
  const lateIndexedSql = () => {
    const idPrefix = earlyIdentity ? "p.i" : "a.i";
    const teamExpr = needsText
      ? "p.teams"
      : `coalesce(ti.names,CASE WHEN it.name IS NOT NULL AND it.name<>'' THEN ARRAY[it.name] ELSE '{}'::text[] END)`;
    const leagueExpr = needsText ? "p.leagues" : `coalesce(a.leagues,'{}'::text[])`;
    const roleExpr = needsRole ? "p.role_code" : `coalesce(mr.role_code,${positionLineSql(`${idPrefix}_position_number`)})`;
    const lateRoleJoin = needsRole
      ? ""
      : `
 LEFT JOIN LATERAL (
   SELECT role_code FROM (
     SELECT role_code,minutes,first_key,
       sum(minutes) OVER g group_minutes,
       min(first_key) OVER g group_first_key
     FROM (
       SELECT r.role_code,CASE WHEN r.role_code IN('AM','A') THEN 'O' ELSE r.role_code END role_group,
         sum(r.minutes) minutes,
         min(ARRAY[e.league_id,lpad(r.first_order::text,10,'0')]) first_key
       FROM (
         SELECT r.competition_season_id,${positionLineSql("r.position_number")} role_code,r.minutes,r.first_order
         FROM api.player_list_positions r WHERE ${scope("r")} AND r.player_id=p.internal_id
       ) r ${edition("r")}
       WHERE r.role_code IS NOT NULL GROUP BY r.role_code
     ) pt
     WINDOW g AS (PARTITION BY role_group)
   ) r ORDER BY group_minutes DESC,group_first_key,minutes DESC,first_key LIMIT 1
 ) mr ON true`;
    return `page_records AS (
 SELECT p.result_order,
   ${recordSql(`json_build_object('image_url',p.image_url,'teams',${teamExpr},'leagues',${leagueExpr},'role_code',${roleExpr},
     'league_ids',coalesce(a.league_ids,'{}'::text[]),
     'team_ids',coalesce(ti.public_ids,'[]'::jsonb),
     'identity',${prefIdentityJson(idPrefix, "it", "imk")},'latest',${prefIdentityJson("a.l", "lt", "lmk")})`, averages)} AS record
 FROM page p
 LEFT JOIN LATERAL (
   WITH pe AS MATERIALIZED (
     SELECT r.*,e.league_id,e.league FROM api.player_list_editions r ${edition("r")}
     WHERE ${scope("r")} AND r.player_id=p.internal_id
   )
   SELECT m.*,
     l.player_id l_player_id,l.match_id l_match_id,l.date l_date,l.team_id l_team_id,l.league_id l_league_id,l.league l_league,l.position_number l_position_number${
       earlyIdentity
         ? ""
         : `,
     i.player_id i_player_id,i.match_id i_match_id,i.date i_date,i.team_id i_team_id,i.league_id i_league_id,i.league i_league,i.position_number i_position_number`
     }${
       needsText
         ? ""
         : `,
     coalesce((SELECT array_agg(x.league ORDER BY x.first_league) FROM (SELECT pe.league,min(pe.league_id) first_league FROM pe WHERE pe.league<>'' GROUP BY pe.league) x),'{}'::text[]) leagues`
     }
   FROM (
     SELECT ${rollupCounts(PLAYER_COUNT_METRICS)},${rollupRatios(Object.keys(ratioDefinitions))},${rollupFinishing},
       coalesce(array_agg(DISTINCT r.league_id) FILTER(WHERE r.matches>0),'{}'::text[]) league_ids
     FROM pe r
   ) m
   LEFT JOIN (
     SELECT pe.player_id,pe.latest_match_id match_id,pe.latest_date date,pe.latest_team_id team_id,pe.league_id,pe.league,pe.latest_position position_number
     FROM pe WHERE pe.matches>0
     ORDER BY pe.latest_date DESC NULLS LAST,pe.league_id,pe.latest_kickoff NULLS LAST,pe.latest_match_id LIMIT 1
   ) l ON true${
     earlyIdentity
       ? ""
       : `
   LEFT JOIN (
     SELECT pe.player_id,pe.identity_match_id match_id,pe.identity_date date,pe.identity_team_id team_id,pe.league_id,pe.league,pe.identity_position position_number
     FROM pe
     ORDER BY pe.identity_date DESC NULLS LAST,pe.league_id,pe.identity_kickoff NULLS LAST,pe.identity_match_id LIMIT 1
   ) i ON true`
   }
 ) a ON true
 LEFT JOIN LATERAL (
   WITH pt AS MATERIALIZED (
     SELECT r.team_id,e.league_id,r.first_order,tk.public_id,tk.name
     FROM api.player_list_teams r ${edition("r")} LEFT JOIN api.team_keys tk ON tk.team_id=r.team_id
     WHERE ${scope("r")} AND r.player_id=p.internal_id
   )
   SELECT coalesce(jsonb_agg(DISTINCT pt.public_id ORDER BY pt.public_id) FILTER(WHERE pt.public_id IS NOT NULL),'[]'::jsonb) public_ids${
       needsText
         ? ""
         : `,
     (SELECT array_agg(n.name ORDER BY n.first_league,n.first_ord) FROM (
       SELECT pt.name,
         (array_agg(pt.league_id ORDER BY pt.league_id,pt.first_order))[1] first_league,
         (jsonb_agg(pt.first_order ORDER BY pt.league_id,pt.first_order)->0) first_ord
       FROM pt WHERE pt.name IS NOT NULL AND pt.name<>'' GROUP BY pt.name
     ) n) names`
     }
   FROM pt
 ) ti ON true${lateRoleJoin}
 LEFT JOIN api.team_keys it ON it.team_id=${idPrefix}_team_id LEFT JOIN api.match_keys imk ON imk.match_id=${idPrefix}_match_id
 LEFT JOIN api.team_keys lt ON lt.team_id=a.l_team_id LEFT JOIN api.match_keys lmk ON lmk.match_id=a.l_match_id${averages}
)`;
  };
  const lateAppearsSql = () => `${worked.afterPage}page_editions AS MATERIALIZED (
 SELECT r.*,e.league_id,e.league FROM ${rows.editions} r ${edition("r")}
 WHERE ${scope("r")} AND r.player_id=ANY(ARRAY(SELECT internal_id FROM page))
),
page_teams AS MATERIALIZED (
 SELECT r.player_id,r.competition_season_id,r.team_id,r.first_order FROM ${rows.teams} r
 WHERE ${scope("r")} AND r.player_id=ANY(ARRAY(SELECT internal_id FROM page))
),
${detailSql(false)}${recent("latest", "latest", false)},
team_ids AS (
 SELECT r.player_id,array_agg(DISTINCT r.team_id) ids,
   coalesce(jsonb_agg(DISTINCT tk.public_id ORDER BY tk.public_id) FILTER(WHERE tk.public_id IS NOT NULL),'[]'::jsonb) public_ids
 FROM page_teams r LEFT JOIN api.team_keys tk ON tk.team_id=r.team_id
 GROUP BY r.player_id
), league_ids AS (
 SELECT r.player_id,array_agg(DISTINCT r.league_id) ids FROM page_editions r
 WHERE r.matches>0 GROUP BY r.player_id
), page_metrics AS (
 SELECT r.player_id,${rollupCounts(PLAYER_COUNT_METRICS)},${rollupRatios(Object.keys(ratioDefinitions))},${rollupFinishing}
 FROM ${rows.metrics} r WHERE ${scope("r")}${paged("r", false)} GROUP BY r.player_id
), page_records AS (
 SELECT p.result_order,${recordSql(`json_build_object('image_url',p.image_url,'teams',${needsText ? "p.teams" : teamsSql},'leagues',${needsText ? "p.leagues" : leaguesSql},'role_code',${needsRole ? "p.role_code" : roleSql},
     'league_ids',coalesce(li.ids,'{}'::text[]),
     'team_ids',coalesce(ti.public_ids,'[]'::jsonb),
     'identity',${identityJson("i", "it", "imk")},'latest',${identityJson("l", "lt", "lmk")})`, averages)} AS record
 FROM page p
 LEFT JOIN identities i ON i.player_id=p.internal_id LEFT JOIN api.team_keys it ON it.team_id=i.team_id LEFT JOIN api.match_keys imk ON imk.match_id=i.match_id
 LEFT JOIN latest l ON l.player_id=p.internal_id LEFT JOIN api.team_keys lt ON lt.team_id=l.team_id LEFT JOIN api.match_keys lmk ON lmk.match_id=l.match_id
 ${needsText ? "" : "LEFT JOIN team_names t ON t.player_id=p.internal_id LEFT JOIN league_names le ON le.player_id=p.internal_id"}
 ${needsRole ? "" : "LEFT JOIN main_role mr ON mr.player_id=p.internal_id"} LEFT JOIN team_ids ti ON ti.player_id=p.internal_id
 LEFT JOIN league_ids li ON li.player_id=p.internal_id LEFT JOIN page_metrics a ON a.player_id=p.internal_id${averages}
)`;
  // Early club-cohort restriction (GH #394 SP-7): restricts rollup aggregation to players
  // belonging to the requested teams (e.g. comparable-level clubs) before aggregating metrics.
  const teamFilterCte = filters.teamIds?.length
    ? `team_filter AS MATERIALIZED (
 SELECT DISTINCT r.player_id FROM ${rows.teams} r
 WHERE ${scope("r")} AND r.team_id=ANY(ARRAY(SELECT api.internal_id('team',t) FROM unnest(${bindValue(values, filters.teamIds)}::text[]) t))
),
`
    : "";
  const teamFilterWhere = filters.teamIds?.length ? " AND r.player_id IN(SELECT player_id FROM team_filter)" : "";
  const sql = `/*vega:v2:players:${fromAppearances ? "appearances" : "rollup"}*/
WITH publication AS MATERIALIZED (${publication}),
${worked ? worked.before : ""}editions AS MATERIALIZED (
 SELECT e.competition_season_id,e.league_id,e.league FROM api.edition_keys e WHERE ${scope("e")}
), ${teamFilterCte}aggregates AS${restrictEarlyDetails ? " MATERIALIZED" : ""} (
 SELECT r.player_id,sum(r.matches)::int matches,sum(r.total_minutes)::float8 total_minutes,
 sum(r.unknown_matches)::int unknown_minutes,sum(r.starts)::int starts,sum(r.known_starts)::int known_starts,
 ${seasonGradeSql("sum(r.grade_zm)", "sum(r.grade_minutes)")} grade,coalesce(sum(r.grade_count),0)::int grade_count${earlyAggregates ? `,\n${earlyAggregates}` : ""}
 FROM ${rows.editions} r WHERE ${scope("r")}${teamFilterWhere}${generation}
 GROUP BY r.player_id${earlyHaving.length ? `\n HAVING ${earlyHaving.join(" AND ")}` : ""}
),
${detailSql(true)}averages AS (
 SELECT a.player_id internal_id,k.public_id player_id,coalesce(nullif(k.name,''),'Joueur') name,k.name raw_name,k.image_url,
 -- The stored folded name (the folding of normalizedSql); 'Joueur' folds to 'joueur'.
 CASE WHEN k.name IS NULL OR k.name='' THEN 'joueur' ELSE k.search_name END sort_name,
 a.matches,CASE WHEN a.matches>0 THEN a.total_minutes/a.matches WHEN a.unknown_minutes>0 THEN NULL ELSE 0 END minutes,
 a.total_minutes,a.starts,a.known_starts,a.unknown_minutes,a.grade,a.grade_count${scored ? ",vs.score vega_score" : ""}${
   earlyIdentity && !fromAppearances
     ? ",\n i.player_id i_player_id,i.match_id i_match_id,i.date i_date,i.team_id i_team_id,i.league_id i_league_id,i.league i_league,i.position_number i_position_number"
     : ""
 }${needsRole ? `,\n ${earlyRoleSql} role_code` : ""}${
   needsText ? `,\n ${teamsSql} teams,${leaguesSql} leagues,al.search_aliases` : ""
 }${earlyProfile ? `,\n${earlyProfile}` : ""}
 FROM aggregates a${
   needsRole ? "\n LEFT JOIN main_role mr ON mr.player_id=a.player_id" : ""
 }${lazyRoleFallbackJoin()}
 JOIN api.player_keys k ON k.player_id=a.player_id${
   scored ? vegaScoreJoinSql(bindValue(values, editions.seasonId), "a.player_id") : ""
 }${
   earlyIdentity ? "\n LEFT JOIN identities i ON i.player_id=a.player_id" : ""
 }${
   needsText
     ? `\n LEFT JOIN api.team_keys it ON it.team_id=i.team_id LEFT JOIN team_names t ON t.player_id=a.player_id
 LEFT JOIN league_names le ON le.player_id=a.player_id LEFT JOIN api.player_search_aliases al ON al.player_id=a.player_id`
     : ""
 }
), filtered AS MATERIALIZED (SELECT d.* FROM averages d WHERE ${thresholds}),
${pageSql(filters, order, limit, offset)},
${fromAppearances ? lateAppearsSql() : lateIndexedSql()}
SELECT publication.*,(SELECT count(*)::int FROM filtered) total,
 coalesce((SELECT json_agg(p.record ORDER BY p.result_order) FROM page_records p),'[]'::json) players,
 coalesce((SELECT jsonb_agg(jsonb_build_object('id',t.public_id,'name',t.name,'imageUrl',t.image_url) ORDER BY t.public_id)
   FROM api.team_keys t WHERE t.team_id IN(${
     fromAppearances
       ? "SELECT unnest(ids) FROM team_ids"
       : `SELECT DISTINCT r.team_id FROM api.player_list_teams r WHERE ${scope("r")} AND r.player_id=ANY(ARRAY(SELECT internal_id FROM page))`
   })),'[]'::jsonb) teams${
   includePower ? inlinePlayerPowerSql(bindValue(values, editions.seasonId)) : ""
 }
FROM publication`;
  return { sql, values };
}

const identity = (row, playerId) =>
  row
    ? {
        id: row.id,
        playerId,
        name: row.name,
        imageUrl: row.image_url,
        date: row.date,
        team: row.team,
        teamId: row.team_id,
        leagueId: row.league_id,
        league: row.league,
        positionId: row.position_number,
      }
    : null;

/** A player's row, from the parts of recordSql: the later part decides, and his sums
 * are keyed by his internal id, which the response does not carry. */
function playerRow({ p, x, a, v }) {
  const { player_id: _, ...sums } = a || {};
  return { ...p, ...x, ...sums, ...v };
}

/** A player's profile of the selection: what the site's scouting reads (season-player.js). */
function playerProfile(row) {
  const role = roleDefinitions[row.role_code] || null;
  const stats = {},
    ratios = {};
  for (const key of PLAYER_COUNT_METRICS)
    if (Number(row[`${key}_count`]) > 0)
      stats[key] = { sum: row[`${key}_sum`], count: Number(row[`${key}_count`]), minutes: row[`${key}_minutes`] };
  // The finishing gap's own sample (VI-23 B2): its sum is goals minus xG on it.
  if (Number(row.finishing_count) > 0)
    stats.finishing = {
      sum: row.finishing_sum,
      count: Number(row.finishing_count),
      minutes: row.finishing_minutes,
      goals: row.finishing_goals,
      xg: row.finishing_xg,
    };
  for (const key of Object.keys(ratioDefinitions))
    if (Number(row[`${key}_count`]) > 0)
      ratios[key] = {
        numerator: row[`${key}_numerator`],
        denominator: row[`${key}_denominator`],
        count: Number(row[`${key}_count`]),
        minutes: row[`${key}_minutes`],
      };
  return {
    id: row.player_id,
    name: row.name,
    imageUrl: row.image_url,
    role,
    teams: row.teams,
    teamIds: row.team_ids,
    leagueIds: row.league_ids,
    leagues: row.leagues,
    matches: Number(row.matches),
    minutes: row.total_minutes,
    unknownMinutes: Number(row.unknown_minutes),
    starts: Number(row.starts),
    knownStarts: Number(row.known_starts),
    grade: row.grade,
    gradeCount: Number(row.grade_count),
    stats,
    ratios,
    identity: identity(row.identity, row.player_id),
    latest: identity(row.latest, row.player_id),
    rows: [],
  };
}

/** The record of a player of a list: his profile, and his values on the asked basis. */
export function playerReadRecord(parts) {
  const row = playerRow(parts),
    profile = playerProfile(row),
    { role, stats } = profile;
  return {
    id: row.player_id,
    playerId: row.player_id,
    name: row.name,
    imageUrl: row.image_url,
    team: row.teams.join(" · "),
    league: row.leagues.join(" · "),
    position: role?.label || "—",
    positionId: role?.positionId ?? null,
    matches: profile.matches,
    minutes: row.minutes,
    grade: row.grade,
    ...Object.fromEntries(metricKeys.map((key) => [key, row[key] ?? null])),
    finishingDelta: row.finishingDelta,
    totals: { goals: stats.goals?.sum ?? null, assists: stats.assists?.sum ?? null, xg: stats.xg?.sum ?? null },
    profile,
  };
}

/** `detail=profile`: the profile alone. A player's page compares him with his group's
 * profiles and reads nothing else of a list's record (3.2 kB of it, of which 2.7 kB the
 * profile, on 11 November 2026). */
export function playerProfileRecord(parts) {
  const row = playerRow(parts);
  return { id: row.player_id, profile: playerProfile(row) };
}

// What a selection of profiles is made of besides its data; a change of the record
// changes it, so that no kept answer of the previous shape is said unchanged.
const PROFILE_SHAPE = "profile-3"; // 2: fouls, fouls suffered and balls lost (116); 3: the finishing gap's own support (128)
const DIR_SHAPE = "players-dir-2";
const DAY = 86_400_000;

export async function resolveDirectoryState(read, scope, now) {
  // Resolve season_id, competition_season_ids, edition versions, list sums, and power_at in
  // 1 SQL statement (cold 200 <= 2 queries total; cold 304 = 1 query!).
  const [row] = await read(
    `WITH ed AS MATERIALIZED (
       SELECT (SELECT k.season_id FROM api.season_keys k WHERE k.season=$1) AS season_id,
         coalesce((SELECT array_agg(e.competition_season_id ORDER BY e.competition_season_id) FROM api.edition_keys e
           WHERE e.season=$1 AND ($2::text[] IS NULL OR e.league_id=ANY($2::text[]))),'{}'::int[]) AS ids
     )
     SELECT ed.season_id, ed.ids,
       (SELECT generation::text FROM api.publication) AS pub_gen,
       coalesce((SELECT json_agg(json_build_array(v.resource_id,v.version) ORDER BY v.resource_id) FROM api.versions v
         WHERE v.resource_kind='competition_season' AND v.resource_id=ANY(ed.ids)),'[]'::json) AS editions,
       (SELECT json_build_array(count(*),sum(r.matches),sum(r.total_minutes),sum(r.unknown_matches)) FROM api.player_list_editions r
         WHERE r.season_id=ed.season_id AND r.competition_season_id=ANY(ed.ids)) AS list,
       greatest(
         (SELECT r.finished_at FROM api.power_run_times r WHERE r.season_id=ed.season_id AND r.kind='players'
           AND EXISTS(SELECT 1 FROM api.power_players_keys w WHERE w.season_id=ed.season_id AND w.run_id=r.id)
           ORDER BY r.finished_at DESC NULLS LAST LIMIT 1),
         (SELECT r.finished_at FROM api.level_run_times r WHERE r.season_id=ed.season_id
           AND EXISTS(SELECT 1 FROM api.player_levels_keys l WHERE l.season_id=ed.season_id AND l.run_id=r.id)
           ORDER BY r.finished_at DESC NULLS LAST LIMIT 1)
       ) AS power_at
     FROM ed`,
    [scope.season, scope.leagueIds],
  );
  const editions = { seasonId: row?.season_id ?? null, ids: (row?.ids || []).map(Number) };
  rememberEditions(read, scope, editions);
  const parts = [DIR_SHAPE, editions.seasonId, editions.ids, row?.editions ?? [], row?.list ?? [], row?.power_at ?? null, Math.floor(now / DAY)];
  const version = createHash("sha256").update(JSON.stringify(parts)).digest("hex").slice(0, 16);
  return { editions, version, pubGen: row?.pub_gen ?? null };
}

/**
 * The version of a selection of profiles: what its answer is made from, in 16 hexadecimal
 * characters. An answer was fenced and validated by the publication, which changes every
 * five minutes while anything is collected: on 11 November 2026 the ten editions of the
 * site's European scope had not changed for twenty hours, and a player's page read his
 * group again (1 to 1.4 s in the function, 5 MB) at each publication.
 *
 * It names the scope's editions with their versions (the collector advances an edition's
 * with each match written, the calculator after each refresh of its rows) and the count
 * and sums of the season's rows read (a daily recount advances no version). A player's or
 * a club's name and image are not in it: their versions advance with every match of
 * every season, a backfill's included. The day is, so none stays more than a day.
 */
export async function selectionVersion(read, editions, now) {
  const [row] = await read(
    `SELECT coalesce((SELECT json_agg(json_build_array(v.resource_id,v.version) ORDER BY v.resource_id) FROM api.versions v
       WHERE v.resource_kind='competition_season' AND v.resource_id=ANY($2::int[])),'[]'::json) AS editions,
     (SELECT json_build_array(count(*),sum(r.matches),sum(r.total_minutes),sum(r.unknown_matches)) FROM api.player_list_editions r
       WHERE r.season_id=$1::smallint AND r.competition_season_id=ANY($2::int[])) AS list`,
    [editions.seasonId, editions.ids],
  );
  const parts = [PROFILE_SHAPE, editions.seasonId, editions.ids, row?.editions ?? [], row?.list ?? [], Math.floor(now / DAY)];
  return createHash("sha256").update(JSON.stringify(parts)).digest("hex").slice(0, 16);
}

/**
 * The selection: from the season's rows the calculator keeps, or from the appearances
 * when a request filters them.
 * - One match's players are a few rows found by the match's id: the statement on the
 *   appearances (playerReadQuery), with the usual plan.
 * - A venue, a result, a role or a period over a whole scope: the season's rows are
 *   worked out from the appearances (appearanceRows) and read as the calculator's are.
 *   The statement is planned without nested loops (db.mjs, PLANNER_SETTINGS.hashJoins):
 *   the planner expects one row from each table it has just computed and would compare
 *   them row by row.
 */
const seasonTtl = (season, now) => {
  const endYear = Number(String(season || "").slice(-4));
  return Number.isFinite(endYear) && endYear > 0 && endYear < new Date(now).getUTCFullYear() ? 3600 : 120;
};

function readSelection(read, filters, params, editions, { includePower = false } = {}) {
  if (supportsPlayerRollup(filters)) {
    const { sql, values } = playerRollupQuery(filters, params, editions, { includePower });
    return read(sql, values);
  }
  if (filters.match !== "all") {
    const { sql, values } = playerReadQuery(filters, params, editions, { includePower });
    return read(sql, values);
  }
  const { sql, values } = playerRollupQuery(filters, params, editions, { fromAppearances: true, includePower });
  return read(sql, values, { plan: ["hashJoins"] });
}

/**
 * GET /api/read/players?detail=profile: the selection's profiles, kept by whoever holds
 * them until the selection's version changes. The request names no publication; `v`
 * fences the pages after the first on the version the first one gave (409 otherwise).
 */
async function profileSelection(req, params, filters, read, now) {
  // Profile selections carry a version-derived ETag: cache 300 s for current seasons, 3600 s for archived seasons (PERF-API-5).
  const ttl = seasonTtl(filters.scope.season, now) >= 3600 ? 3600 : 300;
  const editions = await resolveEditions(read, filters.scope);
  const version = await selectionVersion(read, editions, now);
  if (filters.pin && filters.pin !== version) reject(409, "Les données ont été actualisées. Rechargez la première page.");
  const signature = [[...params].sort(([a], [b]) => a.localeCompare(b)), version];
  const etag = `W/"players-profile-${createHash("sha256").update(JSON.stringify(signature)).digest("hex")}"`;
  // Unchanged for whoever holds it: neither the selection nor its answer is worked out.
  if (req.method === "HEAD" || matchesEtag(req.headers.get("if-none-match"), etag)) return send(req, null, 200, { etag, ttl });
  const [snapshot] = await readSelection(read, filters, params, editions, { includePower: false });
  const total = Number(snapshot?.total || 0);
  return readResponse(
    req,
    params,
    snapshot,
    { players: (snapshot?.players || []).map(playerProfileRecord), teams: snapshot?.teams || [] },
    {
      pagination: { page: filters.page, limit: filters.limit, total, pages: Math.max(1, Math.ceil(total / filters.limit)) },
      maxBytes: filters.whole ? 16 * 1024 * 1024 : 1024 * 1024,
      ttl,
      version,
      etag,
    },
  );
}

export function createPlayerReadRoute(read, { clock = Date.now } = {}) {
  return async (req, path, params) => {
    if (path !== "/api/read/players") return null;
    if (!["GET", "HEAD"].includes(req.method)) reject(405, "Méthode non autorisée.");
    const filters = parsePlayerRead(params);
    const now = clock();
    if (filters.profiles) return profileSelection(req, params, filters, read, now);
    const ttl = seasonTtl(filters.scope.season, now);
    const versioned = versionParam(params);
    const dirState = versioned ? await resolveDirectoryState(read, filters.scope, now) : null;
    let gate = versioned
      ? versionGate(req, params, dirState.version, { ttl })
      : null;
    if (gate?.unchanged) return gate.unchanged;
    const validated = versioned ? null : await readValidator(req, params, filters.scope, read, { ttl });
    if (validated) return validated;
    const resolvedEditions = dirState?.editions || (await resolveEditions(read, filters.scope));
    const [snapshot] = await readSelection(read, filters, params, resolvedEditions, { includePower: true });
    // Guard against a publication committing between resolveDirectoryState and readSelection:
    // zero extra queries when generation matches (99.99% path), re-validates or rejects 409 otherwise.
    if (gate && snapshot?.generation != null && dirState.pubGen != null && String(snapshot.generation) !== String(dirState.pubGen)) {
      const after = await resolveDirectoryState(read, filters.scope, now);
      if (after.version !== dirState.version) {
        gate = versionGate(req, params, after.version, { ttl });
      }
    }
    const total = Number(snapshot?.total || 0);
    const players = (snapshot?.players || []).map(playerReadRecord);
    // Each player's Score Vega of the season (api.player_levels first, fallback to api.power_players, PERF-API-3).
    const power = new Map(
      (snapshot?.power || []).map(({ level, row, roles }) =>
        level
          ? [level.player_id, formatPlayerLevelPower(level)]
          : [row.player_id, formatPlayerPower(row, roles || [])],
      ),
    );
    for (const p of players) p.power = power.get(p.id) ?? null;
    return readResponse(
      req,
      params,
      snapshot,
      { players, teams: snapshot?.teams || [] },
      {
        pagination: { page: filters.page, limit: filters.limit, total, pages: Math.max(1, Math.ceil(total / filters.limit)) },
        // A whole selection: 330 kB for 100 players on 11 November 2026, so 10 MB for
        // 3,000; compressed by the transport (about a sixth), within its 6 MB.
        maxBytes: filters.whole ? 16 * 1024 * 1024 : 1024 * 1024,
        ttl,
        ...(gate && { version: gate.version, etag: gate.etag }),
      },
    );
  };
}
