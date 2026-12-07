/**
 * Pure Fantasy Football Analytics Engine powering all 7 pro capabilities:
 *   1. Rival Spy & Mini-League Head-to-Head (`compareRivalSquads`)
 *   2. Season Rank Curve & Bench Regret (`summarizeFantasyHistory`)
 *   3. Gameweek Planner: Vega Elo FDR + Captain & Start/Sit + Differentials (`buildGameweekPlanner`)
 *   4. Transfer / Waiver Upgrade Finder (`findTransferUpgrades`)
 *   5. Live Matchday Fantasy Points (`estimateLiveFantasyFromVega`, `fixtureLiveFantasySummary`)
 *   6. 1-Click Private League Importer (`buildBookmarkletCode`, `parseImportedRosterParam`)
 *   7. Pre-Deadline Readiness & Countdown (`formatDeadlineCountdown`, `computeDeadlineReadiness`)
 *
 * 100% pure, deterministic, zero DOM — unit-tested offline.
 */
import { rulesetForProvider, scoreFantasyPlayer } from "./fantasy-scoring.js";

const TERMINAL_STATUSES = new Set(["finished", "postponed", "canceled", "abandoned", "awarded"]);
const HOME_ELO_BONUS = 65;

/** Normalises names for cross-matching Pulselive market entries against Vega Read API rows. */
export function marketKey(name) {
  return String(name || "")
    .replace(/ß/g, "ss")
    .replace(/[øØ]/g, "o")
    .replace(/[æÆ]/g, "ae")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9\s]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

const MARKET_CLUB_ALIASES = {
  spurs: "tottenham",
  "man utd": "manchester",
  "man city": "manchester",
  "nott'm forest": "nottingham",
  "nottm forest": "nottingham",
  wolves: "wolverhampton",
  "west ham": "west",
  "crystal palace": "crystal",
  "aston villa": "aston",
  "leeds": "leeds",
};

function normClubHead(clubName) {
  const k = marketKey(clubName);
  if (!k) return "";
  if (MARKET_CLUB_ALIASES[k]) return MARKET_CLUB_ALIASES[k];
  return k.split(" ")[0] || "";
}

/** Builds a fast lookup index from /api/fantasy/market players (by full name, webName+club, surname+club, unique surname). */
export function buildMarketIndex(marketPlayers) {
  const byFull = new Map();
  const byWebClub = new Map();
  const bySurnameClub = new Map();
  const byWeb = new Map();
  for (const item of Array.isArray(marketPlayers) ? marketPlayers : []) {
    const full = marketKey(item.name);
    const web = marketKey(item.webName);
    const club = normClubHead(item.clubName);
    if (full && !byFull.has(full)) byFull.set(full, item);
    if (web) byWeb.set(web, byWeb.has(web) ? null : item);
    if (web && club) byWebClub.set(`${web}|${club}`, item);
    const parts = full.split(" ").filter(Boolean);
    const last = parts[parts.length - 1] || web;
    const webLast = web.split(" ").filter(Boolean).pop() || "";
    if (last && club && !bySurnameClub.has(`${last}|${club}`)) {
      bySurnameClub.set(`${last}|${club}`, item);
    }
    if (webLast && club && !bySurnameClub.has(`${webLast}|${club}`)) {
      bySurnameClub.set(`${webLast}|${club}`, item);
    }
  }
  return {
    lookup(playerName, clubName = "") {
      const full = marketKey(playerName);
      if (byFull.has(full)) return byFull.get(full);
      const club = normClubHead(clubName);
      const parts = full.split(" ").filter(Boolean);
      const last = parts[parts.length - 1] || "";
      const tail2 = parts.length >= 2 ? parts.slice(-2).join(" ") : "";
      if (club) {
        if (tail2 && byWebClub.has(`${tail2}|${club}`)) return byWebClub.get(`${tail2}|${club}`);
        if (last && byWebClub.has(`${last}|${club}`)) return byWebClub.get(`${last}|${club}`);
        if (last && bySurnameClub.has(`${last}|${club}`)) return bySurnameClub.get(`${last}|${club}`);
      }
      if (tail2 && byWeb.get(tail2)) return byWeb.get(tail2);
      if (last && byWeb.get(last)) return byWeb.get(last);
      return null;
    },
  };
}

// ── #1 Rival Spy & Mini-League Head-to-Head ───────────────────────────────────

function playerMatchKey(p) {
  if (p?.externalId && !String(p.externalId).startsWith("manual-")) return `ext:${p.externalId}`;
  if (p?.vegaPlayerId || p?.playerId) return `vega:${p.vegaPlayerId || p.playerId}`;
  return `name:${marketKey(p?.name || p?.webName)}`;
}

/**
 * Compares the user's XI against a rival's XI:
 * separates shared template players, user's differentials, rival's differentials,
 * captaincy matchup, and projected xPts edge.
 */
export function compareRivalSquads(mySquad, rivalSquad, { providerId = "fpl", rowsById = new Map() } = {}) {
  const ruleset = rulesetForProvider(providerId);
  const myPlayers = (mySquad?.players || []).map((p) => {
    const scored = scoreFantasyPlayer(providerId, p, p.vegaPlayerId ? rowsById.get(p.vegaPlayerId) || null : null);
    return { ...p, ...scored, _key: playerMatchKey(p) };
  });
  const rivalPlayers = (rivalSquad?.players || []).map((p) => {
    const scored = scoreFantasyPlayer(providerId, p, p.vegaPlayerId ? rowsById.get(p.vegaPlayerId) || null : null);
    return { ...p, ...scored, _key: playerMatchKey(p) };
  });

  const myActive = myPlayers.filter((p) => !p.isBench);
  const rivalActive = rivalPlayers.filter((p) => !p.isBench);
  const myPool = myActive.length ? myActive : myPlayers;
  const rivalPool = rivalActive.length ? rivalActive : rivalPlayers;

  const myKeys = new Set(myPool.map((p) => p._key));
  const rivalKeys = new Set(rivalPool.map((p) => p._key));

  const shared = myPool.filter((p) => rivalKeys.has(p._key));
  const myDifferentials = myPool
    .filter((p) => !rivalKeys.has(p._key))
    .sort((a, b) => (b.effectiveExpected ?? b.officialPoints ?? -1) - (a.effectiveExpected ?? a.officialPoints ?? -1));
  const rivalDifferentials = rivalPool
    .filter((p) => !myKeys.has(p._key))
    .sort((a, b) => (b.effectiveExpected ?? b.officialPoints ?? -1) - (a.effectiveExpected ?? a.officialPoints ?? -1));

  const myCaptain = myPool.find((p) => p.isCaptain) || null;
  const rivalCaptain = rivalPool.find((p) => p.isCaptain) || null;
  const sameCaptain = Boolean(myCaptain && rivalCaptain && myCaptain._key === rivalCaptain._key);

  const sumExp = (list) => list.reduce((acc, p) => acc + (p.effectiveExpected ?? 0), 0);
  const hasAnyExpected =
    myPool.some((p) => p.effectiveExpected != null) && rivalPool.some((p) => p.effectiveExpected != null);
  const projectedEdge = hasAnyExpected ? sumExp(myPool) - sumExp(rivalPool) : null;

  const pointsGap =
    mySquad?.totalPoints != null && rivalSquad?.totalPoints != null
      ? mySquad.totalPoints - rivalSquad.totalPoints
      : null;
  const gwGap =
    mySquad?.eventPoints != null && rivalSquad?.eventPoints != null
      ? mySquad.eventPoints - rivalSquad.eventPoints
      : null;

  return {
    ruleset,
    shared,
    myDifferentials,
    rivalDifferentials,
    myCaptain,
    rivalCaptain,
    sameCaptain,
    pointsGap,
    gwGap,
    projectedEdge,
  };
}

// ── #2 Season Rank Curve & Bench Regret ───────────────────────────────────────

const STANDARD_CHIPS = Object.freeze(["wildcard", "freehit", "bboost", "3xc"]);

/**
 * Summarizes GW-by-GW Pulselive season history:
 * best rank, total bench points left behind, transfer hits paid, chips used/remaining,
 * and precomputed normalized coordinates for the inline SVG trajectory chart.
 */
export function summarizeFantasyHistory(history) {
  const rounds = Array.isArray(history?.rounds) ? history.rounds : [];
  const chips = Array.isArray(history?.chips) ? history.chips : [];
  if (!rounds.length) {
    return {
      rounds: [],
      chips: [],
      chipStates: STANDARD_CHIPS.map((id) => ({ id, used: false, gameweek: null })),
      bestRank: null,
      bestRankGw: null,
      worstRank: null,
      latestRank: null,
      totalBenchPoints: 0,
      totalTransferHits: 0,
      avgPoints: null,
      bestGwPoints: null,
      bestGw: null,
      maxRoundBar: 1,
    };
  }

  let bestRank = Infinity;
  let bestRankGw = null;
  let worstRank = 0;
  let totalBenchPoints = 0;
  let totalTransferHits = 0;
  let totalPtsSum = 0;
  let bestGwPoints = -Infinity;
  let bestGw = null;
  let maxRoundBar = 1;

  for (const r of rounds) {
    totalBenchPoints += r.benchPoints || 0;
    totalTransferHits += r.transfersCost || 0;
    totalPtsSum += r.points || 0;
    if (r.points > bestGwPoints) {
      bestGwPoints = r.points;
      bestGw = r.gameweek;
    }
    maxRoundBar = Math.max(maxRoundBar, r.points || 0, r.benchPoints || 0);
    if (r.overallRank != null && r.overallRank > 0) {
      if (r.overallRank < bestRank) {
        bestRank = r.overallRank;
        bestRankGw = r.gameweek;
      }
      if (r.overallRank > worstRank) worstRank = r.overallRank;
    }
  }

  const usedByName = new Map();
  for (const c of chips) {
    if (!usedByName.has(c.name)) usedByName.set(c.name, c.gameweek);
  }
  const chipStates = STANDARD_CHIPS.map((id) => ({
    id,
    used: usedByName.has(id),
    gameweek: usedByName.get(id) ?? null,
  }));

  const latest = rounds[rounds.length - 1];
  return {
    rounds,
    chips,
    chipStates,
    bestRank: Number.isFinite(bestRank) ? bestRank : null,
    bestRankGw,
    worstRank: worstRank > 0 ? worstRank : null,
    latestRank: latest?.overallRank ?? null,
    totalBenchPoints,
    totalTransferHits,
    avgPoints: totalPtsSum / rounds.length,
    bestGwPoints: Number.isFinite(bestGwPoints) ? bestGwPoints : null,
    bestGw,
    maxRoundBar,
  };
}

// ── #3 Gameweek Planner: Vega Elo FDR + Captain & Start/Sit + Differentials ──

/** Converts team vs opponent Elo ratings (+ home advantage) into a 1..5 difficulty rating. */
export function computeEloFdr(teamElo, oppElo, isHome, forecastWinProb = null) {
  let winProb = forecastWinProb;
  if (winProb == null || !Number.isFinite(winProb)) {
    if (Number.isFinite(teamElo) && Number.isFinite(oppElo)) {
      const diff = oppElo - (teamElo + (isHome ? HOME_ELO_BONUS : -HOME_ELO_BONUS));
      winProb = 1 / (1 + Math.pow(10, diff / 400));
    } else {
      return { fdr: 3, winProb: 0.45 };
    }
  }
  let fdr = 3;
  if (winProb >= 0.64) fdr = 1;
  else if (winProb >= 0.52) fdr = 2;
  else if (winProb >= 0.38) fdr = 3;
  else if (winProb >= 0.25) fdr = 4;
  else fdr = 5;
  return { fdr, winProb };
}

function shortClubCode(name) {
  const clean = String(name || "")
    .replace(/\b(?:FC|CF|SC|AC|AFC|AS|SS|CD|UD|SL|FK|BK|IF)\b/gi, "")
    .trim();
  const words = clean.split(/\s+/).filter(Boolean);
  if (words.length >= 2) {
    return (words[0][0] + words[1].slice(0, 2)).toUpperCase();
  }
  return clean.slice(0, 3).toUpperCase() || "TBD";
}

/** Extracts the next `count` upcoming fixtures for each teamId with Vega Elo FDR ratings. */
export function buildClubFixtureMatrix(fixtures, clubEloByTeamId = new Map(), { now = Date.now(), count = 5 } = {}) {
  const byTeam = new Map();
  const upcoming = (Array.isArray(fixtures) ? fixtures : [])
    .filter((m) => {
      if (!m || TERMINAL_STATUSES.has(m.status)) return false;
      const homeId = m.home_team?.id || m.home?.id;
      const awayId = m.away_team?.id || m.away?.id;
      if (!homeId || !awayId) return false;
      const ts = Date.parse(m.time_utc || m.timeUtc || m.date || "");
      // Include today's not-started fixtures and future fixtures (allow 2h buffer)
      return !Number.isFinite(ts) || ts >= now - 2 * 60 * 60 * 1000;
    })
    .sort((a, b) => {
      const ta = Date.parse(a.time_utc || a.timeUtc || a.date || "") || 0;
      const tb = Date.parse(b.time_utc || b.timeUtc || b.date || "") || 0;
      return ta - tb;
    });

  for (const fx of upcoming) {
    const home = fx.home_team || fx.home;
    const away = fx.away_team || fx.away;
    const homeElo = clubEloByTeamId.get(home.id)?.elo ?? null;
    const awayElo = clubEloByTeamId.get(away.id)?.elo ?? null;
    const fc = fx.forecast || null;

    const push = (teamId, opp, isHome, myElo, oppElo, fcProb) => {
      const arr = byTeam.get(teamId) || [];
      if (arr.length >= count) return;
      const { fdr, winProb } = computeEloFdr(myElo, oppElo, isHome, fcProb);
      arr.push({
        matchId: fx.id || "",
        date: fx.date || "",
        timeUtc: fx.time_utc || fx.timeUtc || "",
        round: fx.round_name || fx.round || "",
        opponentId: opp.id || "",
        opponentName: opp.name || "",
        opponentShort: shortClubCode(opp.name),
        isHome,
        fdr,
        winProb,
      });
      byTeam.set(teamId, arr);
    };

    push(home.id, away, true, homeElo, awayElo, fc?.home ?? null);
    push(away.id, home, false, awayElo, homeElo, fc?.away ?? null);
  }
  return byTeam;
}

function fdrMultiplier(fdr, position, isHome) {
  const base = fdr === 1 ? 1.24 : fdr === 2 ? 1.11 : fdr === 3 ? 1.0 : fdr === 4 ? 0.88 : 0.76;
  const defSwing = (position === "G" || position === "D") && fdr <= 2 ? 1.05 : 1.0;
  return base * defSwing * (isHome ? 1.04 : 0.97);
}

function availabilityFactor(player) {
  if (player.availability === "i" || player.availability === "s" || player.availability === "u") return 0.15;
  if (player.chanceOfPlaying != null && player.chanceOfPlaying < 100) {
    return Math.max(0.2, player.chanceOfPlaying / 100);
  }
  if (player.lowMinutesRisk) return 0.72;
  return 1.0;
}

/**
 * Builds the complete Gameweek Planner:
 *  - Per-player upcoming 5-fixture Elo FDR matrix + next-GW projected score
 *  - Top 3 Captaincy recommendations (with multiplier & Elo edge)
 *  - Optimal Bench Order (3 outfield subs + backup GK)
 *  - Availability / Injury / Rotation flags
 *  - Breakout Differential Radar (high xPts, ownership <= 15%)
 */
export function buildGameweekPlanner({
  providerId = "fpl",
  squad,
  evaluatedPlayers = [],
  fixtures = [],
  clubEloByTeamId = new Map(),
  cohortRows = [],
  marketPlayers = [],
  now = Date.now(),
} = {}) {
  const ruleset = rulesetForProvider(providerId);
  const matrixByTeam = buildClubFixtureMatrix(fixtures, clubEloByTeamId, { now, count: 5 });
  const marketIndex = buildMarketIndex(marketPlayers);

  const squadTeamByPlayerId = new Map();
  for (const sp of squad?.players || []) {
    if (sp.vegaPlayerId && sp.vegaTeamId) squadTeamByPlayerId.set(sp.vegaPlayerId, sp.vegaTeamId);
  }

  const rows = evaluatedPlayers.map((p) => {
    const teamId = squadTeamByPlayerId.get(p.playerId) || "";
    const nextFixtures = teamId ? matrixByTeam.get(teamId) || [] : [];
    const avgFdr = nextFixtures.length
      ? nextFixtures.reduce((s, f) => s + f.fdr, 0) / nextFixtures.length
      : null;
    const nextFx = nextFixtures[0] || null;
    const mkt = marketIndex.lookup(p.name, p.clubName);
    const ownership = p.ownership ?? mkt?.ownership ?? null;
    const price = p.price ?? mkt?.price ?? null;
    const availability = p.availability && p.availability !== "a" ? p.availability : mkt?.availability || "a";
    const chanceOfPlaying = p.chanceOfPlaying ?? mkt?.chanceOfPlaying ?? (availability === "a" ? 100 : null);
    const news = p.news || mkt?.news || "";

    const baseXpts = p.expectedPerMatch ?? p.perMatch ?? (p.officialForm ?? null);
    const avail = availabilityFactor({ availability, chanceOfPlaying, lowMinutesRisk: p.lowMinutesRisk });
    const fxMult = nextFx ? fdrMultiplier(nextFx.fdr, p.position, nextFx.isHome) : 1.0;
    const nextGwProjected = baseXpts != null ? baseXpts * fxMult * avail : null;
    const hasFlag =
      availability !== "a" || (chanceOfPlaying != null && chanceOfPlaying < 75) || p.lowMinutesRisk;

    return {
      ...p,
      teamId,
      nextFixtures,
      nextFixture: nextFx,
      avgFdr,
      ownership,
      price,
      availability,
      chanceOfPlaying,
      news,
      nextGwProjected,
      hasFlag,
    };
  });

  // Top 3 captain candidates (exclude goalkeepers unless no outfielders have projections)
  const capPool = rows.filter((r) => r.nextGwProjected != null && r.availability !== "i" && r.availability !== "s");
  const outfieldCap = capPool.filter((r) => r.position !== "G");
  const captainPicks = (outfieldCap.length ? outfieldCap : capPool)
    .sort((a, b) => (b.nextGwProjected ?? -1) - (a.nextGwProjected ?? -1))
    .slice(0, 3)
    .map((p, idx) => ({
      rank: idx + 1,
      ...p,
      captainProjected: p.nextGwProjected != null ? p.nextGwProjected * ruleset.captainMultiplier : null,
      isDifferential: p.ownership != null && p.ownership <= 15,
    }));

  // Optimal bench order (outfield bench sorted by nextGwProjected desc)
  const benchRows = rows.filter((r) => r.isBench);
  const benchOrder = [
    ...benchRows.filter((r) => r.position !== "G").sort((a, b) => (b.nextGwProjected ?? -1) - (a.nextGwProjected ?? -1)),
    ...benchRows.filter((r) => r.position === "G"),
  ];

  // Starters with pre-deadline warning flags
  const starterFlags = rows.filter((r) => !r.isBench && r.hasFlag);

  // Differential radar from league cohort (ownership <= 15% when market data available, else top xPts non-owned)
  const ownedIds = new Set(rows.map((r) => r.playerId).filter(Boolean));
  const differentials = [];
  for (const row of Array.isArray(cohortRows) ? cohortRows : []) {
    const pid = row.playerId || row.id;
    if (!pid || ownedIds.has(pid)) continue;
    const scored = scoreFantasyPlayer(providerId, { vegaPlayerId: pid, name: row.name, clubName: row.team }, row);
    if (!scored.hasStats || scored.matches < 3 || scored.expectedPerMatch == null) continue;
    const mkt = marketIndex.lookup(scored.name, scored.clubName);
    const ownership = mkt?.ownership ?? null;
    if (marketPlayers.length > 0 && (ownership == null || ownership > 15)) continue;
    if (mkt && (mkt.availability === "i" || mkt.availability === "s" || mkt.availability === "u")) continue;
    const teamId = row.teamId || row.profile?.teamId || "";
    const nextFx = teamId ? matrixByTeam.get(teamId) || [] : [];
    const avgFdr = nextFx.length ? nextFx.reduce((s, f) => s + f.fdr, 0) / nextFx.length : null;
    const price = mkt?.price ?? null;
    differentials.push({
      ...scored,
      teamId,
      ownership,
      price,
      valuePerCost: price && price > 0 ? scored.expectedPerMatch / price : null,
      avgFdr,
      nextFixture: nextFx[0] || null,
    });
  }
  differentials.sort((a, b) => (b.expectedPerMatch ?? 0) - (a.expectedPerMatch ?? 0));

  return {
    ruleset,
    rows,
    captainPicks,
    benchOrder,
    starterFlags,
    differentials: differentials.slice(0, 6),
    hasFixtures: rows.some((r) => r.nextFixtures.length > 0),
  };
}

// ── #4 Transfer / Waiver Upgrade Finder ───────────────────────────────────────

/**
 * Finds the Top 5 same-position, same-league upgrades for an outgoing squad player,
 * ranked by expected fantasy points (xPts), upcoming Vega Elo FDR, and value per price.
 */
export function findTransferUpgrades({
  outgoingPlayer,
  cohortRows = [],
  squadPlayerIds = new Set(),
  providerId = "fpl",
  fixtures = [],
  clubEloByTeamId = new Map(),
  marketPlayers = [],
  maxPrice = null,
  limit = 5,
  now = Date.now(),
} = {}) {
  if (!outgoingPlayer) return [];
  const targetPos = outgoingPlayer.position || "";
  const matrixByTeam = buildClubFixtureMatrix(fixtures, clubEloByTeamId, { now, count: 4 });
  const marketIndex = buildMarketIndex(marketPlayers);
  const outExpected = outgoingPlayer.expectedPerMatch ?? outgoingPlayer.perMatch ?? 0;

  const candidates = [];
  for (const row of Array.isArray(cohortRows) ? cohortRows : []) {
    const pid = row.playerId || row.id;
    if (!pid || pid === outgoingPlayer.playerId || squadPlayerIds.has(pid)) continue;
    const scored = scoreFantasyPlayer(providerId, { vegaPlayerId: pid, name: row.name, clubName: row.team }, row);
    if (!scored.hasStats || scored.matches < 2 || scored.expectedPerMatch == null) continue;
    if (targetPos && scored.position && scored.position !== targetPos) continue;

    const mkt = marketIndex.lookup(scored.name, scored.clubName);
    if (mkt && (mkt.availability === "i" || mkt.availability === "s" || mkt.availability === "u")) continue;
    const price = mkt?.price ?? null;
    if (maxPrice != null && price != null && price > maxPrice) continue;

    const teamId = row.teamId || row.profile?.teamId || "";
    const nextFixtures = teamId ? matrixByTeam.get(teamId) || [] : [];
    const avgFdr = nextFixtures.length
      ? nextFixtures.reduce((s, f) => s + f.fdr, 0) / nextFixtures.length
      : null;
    const fdrBonus = avgFdr != null ? (3 - avgFdr) * 0.25 : 0;
    const xPtsDelta = scored.expectedPerMatch - outExpected;
    const rankScore = scored.expectedPerMatch + fdrBonus + (scored.avgMinutes >= 70 ? 0.25 : 0);

    candidates.push({
      ...scored,
      teamId,
      price,
      ownership: mkt?.ownership ?? null,
      valuePerCost: price && price > 0 ? scored.expectedPerMatch / price : null,
      nextFixtures,
      avgFdr,
      xPtsDelta,
      rankScore,
    });
  }

  candidates.sort((a, b) => b.rankScore - a.rankScore);
  return candidates.slice(0, limit);
}

// ── #5 Live Matchday Fantasy Points (Vega Fallback + /matchs Pill) ────────────

const GOAL_PTS_BY_POS = { G: 10, D: 6, M: 5, F: 4 };

/**
 * Fallback real-time matchday points estimator for non-Pulselive leagues (MPG, LaLiga,
 * Biwenger, MLS, Bundesliga, Kickbase, Fantacalcio, Cartola, Fantrax) using Vega's live fixtures & scores.
 */
export function estimateLiveFantasyFromVega({ providerId, squad, fixtures = [], liveScores = {} } = {}) {
  const ruleset = rulesetForProvider(providerId);
  const byTeam = new Map();
  for (const fx of Array.isArray(fixtures) ? fixtures : []) {
    const home = fx.home_team || fx.home;
    const away = fx.away_team || fx.away;
    if (!home?.id || !away?.id) continue;
    const live = liveScores?.[fx.id] || null;
    const status = live?.status || fx.status || "not_started";
    const state =
      status === "in_play" || status === "half_time" || status === "live"
        ? "live"
        : status === "finished"
          ? "finished"
          : "upcoming";
    const sh = live?.score?.home ?? fx.score?.home ?? fx.home_score ?? null;
    const sa = live?.score?.away ?? fx.score?.away ?? fx.away_score ?? null;
    const scoreStr = sh != null && sa != null ? `${sh}–${sa}` : "";
    const events = Array.isArray(live?.events) ? live.events : [];
    const minute = Number(live?.minute ?? (state === "finished" ? 90 : 0)) || 0;

    const put = (tid, opp, isHome, goalsAgainst) => {
      const existing = byTeam.get(tid);
      if (!existing || state === "live") {
        byTeam.set(tid, {
          matchId: fx.id,
          state,
          score: scoreStr,
          minute,
          opponentShort: shortClubCode(opp.name),
          isHome,
          goalsAgainst: goalsAgainst ?? 0,
          events,
        });
      }
    };
    put(home.id, away, true, sa);
    put(away.id, home, false, sh);
  }

  let liveTotal = 0;
  let benchTotal = 0;
  let playingCount = 0;
  let finishedCount = 0;
  let yetToPlayCount = 0;
  let captainPoints = 0;
  let isLive = false;

  const players = (squad?.players || []).map((p) => {
    const fx = p.vegaTeamId ? byTeam.get(p.vegaTeamId) || null : null;
    const state = fx?.state || "upcoming";
    if (state === "live") isLive = true;

    let goals = 0;
    let assists = 0;
    let yellowCards = 0;
    let redCards = 0;
    if (fx?.events?.length && p.vegaPlayerId) {
      for (const ev of fx.events) {
        if (ev.cancelled) continue;
        if (ev.type === "goal" && ev.playerId === p.vegaPlayerId) goals += 1;
        if (ev.type === "goal" && ev.assistPlayerId === p.vegaPlayerId) assists += 1;
        if (ev.type === "yellow_card" && ev.playerId === p.vegaPlayerId) yellowCards += 1;
        if (ev.type === "red_card" && ev.playerId === p.vegaPlayerId) redCards += 1;
      }
    }

    const pos = p.position || "M";
    const mins = state === "upcoming" ? 0 : fx?.minute || 0;
    const cleanSheets = state !== "upcoming" && mins >= 60 && (fx?.goalsAgainst ?? 1) === 0 && (pos === "G" || pos === "D" || pos === "M") ? 1 : 0;
    let rawPts = 0;
    if (state !== "upcoming") {
      const appPts = mins >= 60 ? 2 : mins > 0 ? 1 : 0;
      const csPts = cleanSheets ? (pos === "M" ? 1 : 4) : 0;
      rawPts =
        appPts +
        goals * (GOAL_PTS_BY_POS[pos] || 5) +
        assists * 3 +
        csPts -
        yellowCards -
        redCards * 3;
    }

    const multiplier = p.isBench ? 0 : p.isCaptain ? ruleset.captainMultiplier : 1;
    const effectivePoints = rawPts * multiplier;
    if (!p.isBench) {
      liveTotal += effectivePoints;
      if (state === "live") playingCount += 1;
      else if (state === "finished") finishedCount += 1;
      else yetToPlayCount += 1;
    } else {
      benchTotal += rawPts;
    }
    if (p.isCaptain) captainPoints = effectivePoints;

    return {
      externalId: p.externalId || p.vegaPlayerId || p.name,
      playerId: p.vegaPlayerId || "",
      name: p.vegaPlayerName || p.name,
      webName: p.webName || p.name,
      clubName: p.clubName || "",
      position: pos,
      isCaptain: Boolean(p.isCaptain),
      isViceCaptain: Boolean(p.isViceCaptain),
      isBench: Boolean(p.isBench),
      multiplier,
      livePoints: rawPts,
      effectivePoints,
      minutes: mins,
      goals,
      assists,
      cleanSheets,
      saves: 0,
      yellowCards,
      redCards,
      bonus: 0,
      bps: 0,
      fixtureState: state,
      fixtureScore: fx?.score || "",
      fixtureMinute: fx?.minute || 0,
      opponentShort: fx?.opponentShort || "",
      isHome: fx?.isHome ?? true,
    };
  });

  return {
    ok: true,
    estimated: true,
    providerId,
    gameweek: squad?.gameweek || null,
    isLive,
    liveTotal,
    benchTotal,
    playingCount,
    finishedCount,
    yetToPlayCount,
    captainPoints,
    players,
  };
}

/** Compact live fantasy goal/card pill for `/matchs` fixture rows when a user's fantasy players score live. */
export function fixtureLiveFantasySummary(liveData, squadPlayerIds, playersById = new Map()) {
  if (!liveData || !Array.isArray(liveData.events) || !squadPlayerIds?.size) return null;
  let goals = 0;
  let assists = 0;
  let reds = 0;
  const scorers = [];
  for (const ev of liveData.events) {
    if (ev.cancelled) continue;
    if (ev.type === "goal" && ev.playerId && squadPlayerIds.has(ev.playerId)) {
      goals += 1;
      const nm = playersById.get(ev.playerId)?.webName || ev.playerName || "";
      if (nm && !scorers.includes(nm)) scorers.push(nm);
    }
    if (ev.type === "goal" && ev.assistPlayerId && squadPlayerIds.has(ev.assistPlayerId)) {
      assists += 1;
    }
    if (ev.type === "red_card" && ev.playerId && squadPlayerIds.has(ev.playerId)) {
      reds += 1;
    }
  }
  if (!goals && !assists && !reds) return null;
  return { goals, assists, reds, scorers };
}

// ── #6 1-Click Private League Importer (re-exported from fantasy-squads.js) ──
export { buildBookmarkletCode, parseImportedRosterParam } from "./fantasy-squads.js";

// ── #7 Pre-Deadline Alerts & Countdown ────────────────────────────────────────

/** Computes structured countdown parts for a gameweek deadline ISO timestamp. */
export function formatDeadlineCountdown(deadlineIso, now = Date.now()) {
  if (!deadlineIso || typeof deadlineIso !== "string") return null;
  const target = Date.parse(deadlineIso);
  if (!Number.isFinite(target)) return null;
  const diffMs = target - now;
  if (diffMs <= 0) {
    return { locked: true, urgent: false, days: 0, hours: 0, minutes: 0, totalHours: 0, iso: deadlineIso };
  }
  const totalMinutes = Math.floor(diffMs / 60_000);
  const days = Math.floor(totalMinutes / (60 * 24));
  const hours = Math.floor((totalMinutes % (60 * 24)) / 60);
  const minutes = totalMinutes % 60;
  const totalHours = diffMs / 3_600_000;
  return {
    locked: false,
    urgent: totalHours <= 6,
    days,
    hours,
    minutes,
    totalHours,
    iso: deadlineIso,
  };
}

/** Computes the Pre-Deadline Readiness Strip state (countdown + XI flags + top captain). */
export function computeDeadlineReadiness(squad, planner, { now = Date.now() } = {}) {
  const countdown = formatDeadlineCountdown(squad?.nextDeadline, now);
  const flags = planner?.starterFlags || [];
  const topCaptain = planner?.captainPicks?.[0] || null;
  return {
    nextGameweek: squad?.nextGameweek ?? (squad?.gameweek ? squad.gameweek + 1 : null),
    countdown,
    flagCount: flags.length,
    flags: flags.slice(0, 4),
    status: flags.length > 0 ? "warn" : "ready",
    topCaptain,
  };
}
