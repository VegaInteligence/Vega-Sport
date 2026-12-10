/**
 * League-specific Fantasy Football scoring engine & club performance evaluator.
 *
 * Maps every provider in FANTASY_PROVIDERS (29 worldwide leagues) to its authentic
 * scoring criteria model so /clubs?clubsView=fantasy evaluates a user's synced or
 * imported squad on the EXACT criteria that win their specific fantasy game:
 *
 *  - fpl_standard     : FPL, Liga Portugal, SPL, Eliteserien, Allsvenskan, UCL, JPL, SPFL, etc.
 *  - mpg_notes        : MPG (Mon Petit Gazon, France Ligue 1) — match grade /10 + real goals + Rotaldo risk
 *  - laliga_stats     : LaLiga Fantasy & Biwenger (Spain) — goals/assists + shots/chances/duels/recoveries
 *  - kickbase_actions : Bundesliga Fantasy & Kickbase (Germany) — raw action-volume scoring
 *  - mls_bonus        : MLS Fantasy & Fantrax (USA) — attacking & defensive bonus points
 *  - fantavoto        : Fantacalcio (Italy) & Gran DT (Argentina) — Base vote /10 + Gol (+3) + Assist (+1)
 *  - cartola_scouts   : Cartola FC (Brazil) — G (+8), A (+5), FD (+1.2), DS (+1.2), DE (+1), FS (+0.5), FC (-0.3)
 *
 * Pure module: deterministic, zero DOM, 100% unit-testable.
 */
import { FANTASY_BY_ID } from "./fantasy-leagues.js";
import { matchGrade10 } from "./grades.js";

const POS_GOAL_FPL = { G: 10, D: 6, M: 5, F: 4 };
const POS_GOAL_LALIGA = { G: 7, D: 6, M: 5, F: 4 };
const POS_GOAL_MLS = { G: 6, D: 6, M: 5, F: 5 };

const PROVIDER_TO_RULESET = Object.freeze({
  fpl: "fpl_standard",
  liga_portugal_fantasy: "fpl_standard",
  spl_fantasy: "fpl_standard",
  eliteserien_fantasy: "fpl_standard",
  allsvenskan_fantasy: "fpl_standard",
  ucl_fantasy: "fpl_standard",
  jpl_fantasy: "fpl_standard",
  spfl_fantasy: "fpl_standard",
  superlig_fantasy: "fpl_standard",
  holdet_dk: "fpl_standard",
  ekstraklasa_fantasy: "fpl_standard",
  sfl_fantasy: "fpl_standard",
  at_bundesliga_fantasy: "fpl_standard",
  greece_fantasy: "fpl_standard",
  aleague_fantasy: "fpl_standard",
  eredivisie_fantasy: "fpl_standard",
  ligamx_fantasy: "fpl_standard",
  colombia_fantasy: "fpl_standard",
  cpl_fantasy: "fpl_standard",
  mpg: "mpg_notes",
  laliga_fantasy: "laliga_stats",
  biwenger: "laliga_stats",
  bundesliga_fantasy: "kickbase_actions",
  kickbase: "kickbase_actions",
  mls_fantasy: "mls_bonus",
  fantrax: "mls_bonus",
  fantacalcio: "fantavoto",
  gran_dt: "fantavoto",
  cartola: "cartola_scouts",
});

export const FANTASY_RULESETS = Object.freeze({
  fpl_standard: Object.freeze({
    id: "fpl_standard",
    unit: "pts",
    captainMultiplier: 2,
    aggregateMode: "sum", // sum XI pts per gameweek
    criteriaKeys: ["appearance", "posGoal", "assist", "saves3", "gradeBonus", "captain2x"],
    extraMetrics: ["goalsAssists", "xgi", "chancesCreated", "saves"],
  }),
  mpg_notes: Object.freeze({
    id: "mpg_notes",
    unit: "/10",
    captainMultiplier: 1,
    aggregateMode: "avg", // team average grade /10
    criteriaKeys: ["mpgGrade", "mpgRealGoal", "mpgAssist", "mpgMinutes"],
    extraMetrics: ["goals", "assists", "xgi", "avgMinutes"],
  }),
  laliga_stats: Object.freeze({
    id: "laliga_stats",
    unit: "pts",
    captainMultiplier: 2,
    aggregateMode: "sum",
    criteriaKeys: ["appearance", "posGoal", "assist", "shotsOnTarget", "chances", "recoveries"],
    extraMetrics: ["goalsAssists", "shotsOnTarget", "chancesCreated", "recoveries"],
  }),
  kickbase_actions: Object.freeze({
    id: "kickbase_actions",
    unit: "pts",
    captainMultiplier: 1,
    aggregateMode: "sum",
    criteriaKeys: ["kbGoal", "kbAssist", "kbPasses", "kbDuels", "kbDefActions", "kbShots"],
    extraMetrics: ["goalsAssists", "duelsWon", "passesAccurate", "defensiveActions"],
  }),
  mls_bonus: Object.freeze({
    id: "mls_bonus",
    unit: "pts",
    captainMultiplier: 2,
    aggregateMode: "sum",
    criteriaKeys: ["appearance", "mlsGoal", "assist", "keyPasses", "defBonus", "saves2"],
    extraMetrics: ["goalsAssists", "chancesCreated", "defensiveActions", "shotsOnTarget"],
  }),
  fantavoto: Object.freeze({
    id: "fantavoto",
    unit: "FV",
    captainMultiplier: 1,
    aggregateMode: "avg", // team average Fantavoto
    criteriaKeys: ["fvBase", "fvGoal", "fvAssist", "fvSaves"],
    extraMetrics: ["grade10", "goals", "assists", "xgi"],
  }),
  cartola_scouts: Object.freeze({
    id: "cartola_scouts",
    unit: "pts",
    captainMultiplier: 1.5,
    aggregateMode: "sum",
    criteriaKeys: ["carGoal", "carAssist", "carFD", "carDS", "carDE", "carFSFC"],
    extraMetrics: ["goalsAssists", "shotsOnTarget", "tackles", "saves"],
  }),
});

export function rulesetForProvider(providerId) {
  const id = PROVIDER_TO_RULESET[providerId] || "fpl_standard";
  return FANTASY_RULESETS[id];
}

function posFromProfile(squadPlayer, profile) {
  const raw = String(squadPlayer?.position || "").toUpperCase();
  if (raw === "G" || raw === "D" || raw === "M" || raw === "F") return raw;
  const group = profile?.role?.group || "";
  if (group === "G") return "G";
  if (group === "D") return "D";
  if (group === "M") return "M";
  if (group === "O") return "F";
  return "M";
}

function statTotal(row, key) {
  if (!row) return 0;
  const fromProfile = row.profile?.stats?.[key]?.sum;
  if (Number.isFinite(fromProfile)) return fromProfile;
  const direct = row.totals?.[key];
  if (Number.isFinite(direct)) return direct;
  const raw = row[key];
  return Number.isFinite(raw) ? raw : 0;
}

/**
 * Evaluates a single fantasy player against the provider's authentic scoring ruleset.
 * Returns per-match score, expected score (xPts), delta (regression/upside), season total,
 * plus raw Vega metrics used to build the club performance table.
 */
export function scoreFantasyPlayer(providerId, squadPlayer, directoryRow) {
  const ruleset = rulesetForProvider(providerId);
  const profile = directoryRow?.profile || null;
  const position = posFromProfile(squadPlayer, profile);
  const matches = Number(directoryRow?.matches ?? profile?.matches ?? 0) || 0;
  const totalMinutes = Number(profile?.minutes ?? (directoryRow?.minutes ? directoryRow.minutes * matches : 0)) || 0;
  const avgMinutes = matches > 0 ? totalMinutes / matches : 0;
  const rawGrade = directoryRow?.grade ?? profile?.grade ?? null;
  const grade10 = rawGrade != null ? matchGrade10(rawGrade) : null;
  const vegaScore = directoryRow?.score ?? directoryRow?.power?.score ?? null;

  const goals = statTotal(directoryRow, "goals");
  const assists = statTotal(directoryRow, "assists");
  const xg = statTotal(directoryRow, "xg");
  const xa = statTotal(directoryRow, "xa");
  const shotsOnTarget = statTotal(directoryRow, "shotsOnTarget");
  const chancesCreated = statTotal(directoryRow, "chancesCreated");
  const bigChancesCreated = statTotal(directoryRow, "bigChancesCreated");
  const passesAccurate = statTotal(directoryRow, "passesAccurate");
  const dribbles = statTotal(directoryRow, "dribbles");
  const duelsWon = statTotal(directoryRow, "duelsWon");
  const tackles = statTotal(directoryRow, "tackles");
  const interceptions = statTotal(directoryRow, "interceptions");
  const recoveries = statTotal(directoryRow, "recoveries");
  const clearances = statTotal(directoryRow, "clearances");
  const defensiveActions = statTotal(directoryRow, "defensiveActions") || tackles + interceptions + clearances;
  const saves = statTotal(directoryRow, "saves");
  const fouls = statTotal(directoryRow, "fouls");
  const wasFouled = statTotal(directoryRow, "wasFouled");

  let totalPts = 0;
  let perMatch = null;
  let expectedPerMatch = null;
  let bonusPerMatch = 0;

  if (matches > 0) {
    const appPerMatch = avgMinutes >= 60 ? 2 : avgMinutes >= 1 ? 1 : 0;
    const gradeBonus =
      grade10 == null ? 0 : grade10 >= 7.6 ? 2.2 : grade10 >= 7.1 ? 1.1 : grade10 >= 6.7 ? 0.4 : 0;

    if (ruleset.id === "fpl_standard") {
      const gw = POS_GOAL_FPL[position] || 5;
      const savePts = position === "G" ? saves / 3 : 0;
      const basePts = matches * appPerMatch + savePts + matches * gradeBonus;
      totalPts = basePts + goals * gw + assists * 3;
      perMatch = totalPts / matches;
      expectedPerMatch = (basePts + xg * gw + xa * 3) / matches;
      bonusPerMatch = gradeBonus;
    } else if (ruleset.id === "mpg_notes") {
      const baseNote = grade10 ?? 5.5;
      perMatch = baseNote;
      // Expected MPG rating shift from xG+xA vs actual goals+assists
      expectedPerMatch = Math.max(3, Math.min(9.5, baseNote + ((xg - goals) * 0.45 + (xa - assists) * 0.2) / matches));
      totalPts = baseNote * matches + goals * 10;
      bonusPerMatch = goals / matches;
    } else if (ruleset.id === "laliga_stats") {
      const gw = POS_GOAL_LALIGA[position] || 5;
      const actionPts =
        shotsOnTarget * 0.5 +
        chancesCreated * 0.45 +
        bigChancesCreated * 0.6 +
        (dribbles + duelsWon) * 0.2 +
        (recoveries + clearances) * 0.22 +
        (position === "G" ? saves * 0.5 : 0);
      const basePts = matches * appPerMatch + actionPts + matches * gradeBonus;
      totalPts = basePts + goals * gw + assists * 3;
      perMatch = totalPts / matches;
      expectedPerMatch = (basePts + xg * gw + xa * 3) / matches;
      bonusPerMatch = actionPts / matches;
    } else if (ruleset.id === "kickbase_actions") {
      const actionPts =
        matches * (avgMinutes >= 60 ? 20 : 10) +
        shotsOnTarget * 15 +
        chancesCreated * 12 +
        passesAccurate * 1.35 +
        duelsWon * 7.5 +
        defensiveActions * 5.5 +
        (position === "G" ? saves * 15 : 0);
      totalPts = actionPts + goals * 100 + assists * 60;
      perMatch = totalPts / matches;
      expectedPerMatch = (actionPts + xg * 100 + xa * 60) / matches;
      bonusPerMatch = actionPts / matches;
    } else if (ruleset.id === "mls_bonus") {
      const gw = POS_GOAL_MLS[position] || 5;
      const bonus =
        chancesCreated * 0.45 +
        shotsOnTarget * 0.4 +
        defensiveActions * 0.28 +
        (position === "G" ? saves * 0.5 : 0);
      const basePts = matches * appPerMatch + bonus;
      totalPts = basePts + goals * gw + assists * 3;
      perMatch = totalPts / matches;
      expectedPerMatch = (basePts + xg * gw + xa * 3) / matches;
      bonusPerMatch = bonus / matches;
    } else if (ruleset.id === "fantavoto") {
      const baseVote = grade10 ?? 6.0;
      const gkBonus = position === "G" ? (saves / 3) * 0.5 : 0;
      perMatch = baseVote + (goals * 3 + assists * 1 + gkBonus) / matches;
      expectedPerMatch = baseVote + (xg * 3 + xa * 1 + gkBonus) / matches;
      totalPts = perMatch * matches;
      bonusPerMatch = perMatch - baseVote;
    } else if (ruleset.id === "cartola_scouts") {
      const scouts =
        shotsOnTarget * 1.2 +
        tackles * 1.2 +
        (position === "G" ? saves * 1.0 : 0) +
        wasFouled * 0.5 -
        fouls * 0.3;
      totalPts = goals * 8 + assists * 5 + scouts;
      perMatch = totalPts / matches;
      expectedPerMatch = (xg * 8 + xa * 5 + scouts) / matches;
      bonusPerMatch = scouts / matches;
    }
  }

  const effectivePerMatch =
    perMatch != null && squadPlayer?.isCaptain && !squadPlayer?.isBench
      ? perMatch * ruleset.captainMultiplier
      : perMatch;
  const effectiveExpected =
    expectedPerMatch != null && squadPlayer?.isCaptain && !squadPlayer?.isBench
      ? expectedPerMatch * ruleset.captainMultiplier
      : expectedPerMatch;

  const expectedDelta =
    perMatch != null && expectedPerMatch != null ? perMatch - expectedPerMatch : null;

  const numOrNull = (v) => (v != null && v !== "" && Number.isFinite(Number(v)) ? Number(v) : null);

  return {
    providerId,
    rulesetId: ruleset.id,
    playerId: squadPlayer?.vegaPlayerId || directoryRow?.playerId || "",
    name: directoryRow?.name || squadPlayer?.vegaPlayerName || squadPlayer?.name || "",
    imageUrl: directoryRow?.imageUrl || squadPlayer?.vegaImageUrl || "",
    clubName: directoryRow?.team || squadPlayer?.clubName || "",
    position,
    isCaptain: Boolean(squadPlayer?.isCaptain),
    isViceCaptain: Boolean(squadPlayer?.isViceCaptain),
    isBench: Boolean(squadPlayer?.isBench),
    matched: Boolean(squadPlayer?.matched || directoryRow),
    hasStats: matches > 0,
    matches,
    avgMinutes,
    grade10,
    vegaScore,
    goals,
    assists,
    goalsAssists: goals + assists,
    xg,
    xa,
    xgi: xg + xa,
    shotsOnTarget,
    chancesCreated,
    passesAccurate,
    duelsWon,
    tackles,
    recoveries,
    defensiveActions,
    saves,
    officialPoints: numOrNull(squadPlayer?.officialPoints),
    officialForm: numOrNull(squadPlayer?.officialForm),
    price: numOrNull(squadPlayer?.price),
    ownership: numOrNull(squadPlayer?.ownership),
    availability: ["a", "d", "i", "s", "u"].includes(squadPlayer?.availability) ? squadPlayer.availability : "a",
    chanceOfPlaying: numOrNull(squadPlayer?.chanceOfPlaying),
    news: typeof squadPlayer?.news === "string" ? squadPlayer.news : "",
    perMatch,
    effectivePerMatch,
    expectedPerMatch,
    effectiveExpected,
    expectedDelta,
    bonusPerMatch,
    totalPts,
    lowMinutesRisk: matches > 0 && avgMinutes < 55,
  };
}

/**
 * Evaluates a whole fantasy team as a "club" under its league's scoring criteria:
 * - Team headline performance (XI sum or XI average depending on league)
 * - Expected team performance & finishing/luck delta
 * - Average Vega Score & Match Grade /10
 * - Line-by-line strength (G / D / M / F)
 * - Callouts: MVP, best xG+xA upside, low-minutes rotation alerts
 */
export function evaluateFantasyClub(providerId, squad, rowsById = new Map()) {
  const provider = FANTASY_BY_ID[providerId];
  const ruleset = rulesetForProvider(providerId);
  const rawPlayers = Array.isArray(squad?.players) ? squad.players : [];

  const players = rawPlayers.map((sp) =>
    scoreFantasyPlayer(providerId, sp, sp.vegaPlayerId ? rowsById.get(sp.vegaPlayerId) || null : null),
  );

  // Use starters (up to 11) for headline XI KPIs; if no bench flag exists, take all active players (max 11).
  const hasBenchFlags = players.some((p) => p.isBench);
  const starters = (hasBenchFlags ? players.filter((p) => !p.isBench) : players.slice(0, 11)).filter(
    (p) => p.hasStats,
  );
  const allWithStats = players.filter((p) => p.hasStats);
  const activePool = starters.length ? starters : allWithStats;

  const avg = (arr) => (arr.length ? arr.reduce((a, b) => a + b, 0) / arr.length : null);
  const sum = (arr) => arr.reduce((a, b) => a + b, 0);

  const effScores = activePool.map((p) => p.effectivePerMatch).filter((v) => v != null);
  const expScores = activePool.map((p) => p.effectiveExpected).filter((v) => v != null);

  const teamPerf =
    effScores.length === 0
      ? null
      : ruleset.aggregateMode === "avg"
        ? avg(effScores)
        : sum(effScores);
  const teamExpected =
    expScores.length === 0
      ? null
      : ruleset.aggregateMode === "avg"
        ? avg(expScores)
        : sum(expScores);
  const teamDelta = teamPerf != null && teamExpected != null ? teamPerf - teamExpected : null;

  const avgGrade10 = avg(activePool.map((p) => p.grade10).filter((v) => v != null));
  const avgVegaScore = avg(activePool.map((p) => p.vegaScore).filter((v) => v != null));
  const avgMins = avg(activePool.map((p) => p.avgMinutes));
  const totalGoals = sum(allWithStats.map((p) => p.goals));
  const totalAssists = sum(allWithStats.map((p) => p.assists));
  const totalXgi = sum(allWithStats.map((p) => p.xgi));

  // Line-by-line breakdown (G / D / M / F)
  const lines = ["G", "D", "M", "F"].map((pos) => {
    const group = players.filter((p) => p.position === pos);
    const groupWithStats = group.filter((p) => p.hasStats);
    const vals = groupWithStats.map((p) => p.perMatch).filter((v) => v != null);
    const grades = groupWithStats.map((p) => p.grade10).filter((v) => v != null);
    return {
      pos,
      count: group.length,
      avgPts: avg(vals),
      sumPts: vals.length ? sum(vals) : 0,
      avgGrade10: avg(grades),
      goalsAssists: sum(groupWithStats.map((p) => p.goalsAssists)),
    };
  });

  const byPerf = [...activePool].sort(
    (a, b) => (b.effectivePerMatch ?? b.perMatch ?? -Infinity) - (a.effectivePerMatch ?? a.perMatch ?? -Infinity),
  );
  const mvp = byPerf[0] || null;

  // Player most "due" (expected > actual, i.e. negative delta = underperforming xG/xA!)
  const duePlayer =
    [...allWithStats]
      .filter((p) => p.expectedDelta != null && p.expectedDelta < -0.2)
      .sort((a, b) => a.expectedDelta - b.expectedDelta)[0] || null;

  // Starters with < 55 min/match (FPL 60-min / MPG Rotaldo rotation alert)
  const rotationRisks = (hasBenchFlags ? players.filter((p) => !p.isBench) : players).filter(
    (p) => p.lowMinutesRisk,
  );

  return {
    provider,
    ruleset,
    squad,
    players,
    startersCount: starters.length,
    withStatsCount: allWithStats.length,
    summary: {
      teamPerf,
      teamExpected,
      teamDelta,
      avgGrade10,
      avgVegaScore,
      avgMins,
      totalGoals,
      totalAssists,
      totalXgi,
    },
    lines,
    mvp,
    duePlayer,
    rotationRisks,
  };
}
