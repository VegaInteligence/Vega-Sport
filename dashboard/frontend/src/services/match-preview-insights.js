/**
 * Pre-game tactical & contextual insights client service.
 *
 * Fetches GET /api/matches/{id}/preview via the shared resource cache (degrading cleanly to null
 * when unavailable) and exposes pure computation helpers shared by MatchPreview, MatchupTactique,
 * MatchKeyPlayers, and MatchStyleSection.
 */
import { json, useResource } from "./resources.js";
import { clubSquad } from "./club-analysis.js";
import { formMatches, profileCount, SEASON_MINUTES } from "./match-preview.js";
import { isNumber } from "./format.js";
import { gradeOf, matchGrade10 } from "./grades.js";

export const MATCHUP_SLOTS = ["LW", "CF", "RW", "CAM", "CDM", "CM", "LB", "CB", "RB"];
export const MATCHUP_LANES = [
  { key: "left", x: 86, slots: ["LW", "CAM", "LB"] },
  { key: "centre", x: 230, slots: ["CF", "CDM", "CB"] },
  { key: "right", x: 374, slots: ["RW", "CM", "RB"] },
];
const ROW_WEIGHTS = [0.5, 0.3, 0.2];

/** Fetch /api/matches/{id}/preview; returns { loading, value } where value degrades to null on error/404. */
export function useMatchPreviewInsights(matchId, enabled = true) {
  const on = Boolean(enabled && matchId);
  const resource = useResource(
    "preview-insights:" + (matchId || "none"),
    () =>
      json(`/api/matches/${encodeURIComponent(matchId)}/preview`)
        .then((body) => body?.data ?? null)
        .catch(() => null),
    on,
  );
  if (!on) return { loading: false, value: null };
  return { loading: Boolean(resource.loading && resource.value === undefined), value: resource.value ?? null };
}

/** Last-6 goals vs xG clinical delta for a club (returns null delta if fewer than 4 of the 6 have xG). */
export function lastSixSummary(club) {
  const rows = formMatches(club, 6);
  if (rows.length < 3) return null;
  let goals = 0;
  let xg = 0;
  let xgCount = 0;
  for (const r of rows) {
    if (isNumber(r.scoreFor)) goals += r.scoreFor;
    if (isNumber(r.xgFor)) {
      xg += r.xgFor;
      xgCount += 1;
    }
  }
  const hasXg = xgCount >= Math.min(4, rows.length) && xgCount >= 3;
  // When only a subset has xG, restrict goals to the same xG-covered subset so delta is apples-to-apples.
  let coveredGoals = goals;
  if (hasXg && xgCount < rows.length) {
    coveredGoals = rows.reduce((acc, r) => (isNumber(r.xgFor) && isNumber(r.scoreFor) ? acc + r.scoreFor : acc), 0);
  }
  return {
    matches: rows.length,
    goals: coveredGoals,
    xg: hasXg ? Number(xg.toFixed(1)) : null,
    delta: hasXg ? Number((coveredGoals - xg).toFixed(1)) : null,
  };
}

/** Find top absent star players (by Score Vega or grade, >= 300 mins) across both clubs. */
export function topAbsentStars(clubs, absents, limit = 2) {
  if (!clubs?.value || !absents) return [];
  const found = [];
  for (const side of ["home", "away"]) {
    const rows = absents[side]?.view?.rows || [];
    if (!rows.length || !clubs[side]) continue;
    const profiles = new Map(clubSquad(clubs.value.data, clubs[side]).profiles.map((p) => [p.id, p]));
    for (const a of rows) {
      const p = profiles.get(a.player.id);
      if (!p || !(p.minutes >= SEASON_MINUTES)) continue;
      const rankScore = isNumber(p.score) ? p.score : isNumber(p.grade) ? p.grade * 10 : -1;
      if (rankScore < 0) continue;
      found.push({
        side,
        id: a.player.id,
        name: a.player.name,
        imageUrl: a.player.imageUrl || p.imageUrl,
        score: p.score,
        grade: p.grade,
        rankScore,
        profile: p,
        absence: a,
      });
    }
  }
  return found.sort((a, b) => b.rankScore - a.rankScore).slice(0, limit);
}

/** Build structured verdict metadata for the Model Verdict & Projected xG bento hero. */
export function verdictSummary(reading, homeName, awayName, clubs, absents) {
  if (!reading?.forecast) return null;
  const f = reading.forecast;
  const maxWin = Math.max(f.home, f.away);
  const gap = Math.abs(f.home - f.away);
  const confidence = maxWin >= 0.62 && gap >= 0.24 ? "high" : maxWin >= 0.45 && gap >= 0.1 ? "medium" : "low";
  let verdictKey = "even";
  let favSide = f.home >= f.away ? "home" : "away";
  if (gap < 0.06) {
    verdictKey = "even";
  } else if (favSide === "home") {
    verdictKey = f.home >= 0.62 ? "homeStrong" : "homeEdge";
  } else {
    verdictKey = f.away >= 0.62 ? "awayStrong" : "awayEdge";
  }
  const xgEdge = Number(Math.abs((f.homeGoals || 0) - (f.awayGoals || 0)).toFixed(2));
  const xgFavSide = (f.homeGoals || 0) >= (f.awayGoals || 0) ? "home" : "away";
  const missingStars = topAbsentStars(clubs, absents, 2);
  const sampleMatches = (clubs?.home?.matches || 0) + (clubs?.away?.matches || 0);
  return {
    confidence,
    verdictKey,
    favSide,
    favName: favSide === "home" ? homeName : awayName,
    xgEdge,
    xgFavSide,
    xgFavName: xgFavSide === "home" ? homeName : awayName,
    missingStars,
    sampleMatches,
  };
}

/** Compute the unified Matchup Tactique model for one direction ('home'|'away') and metric ('gi'|'xg'|'xt'). */
export function computeMatchupModel(matchup, dir = "home", metric = "gi") {
  if (!matchup?.attacking || !matchup?.defensive) return null;
  const attSide = dir === "away" ? "away" : "home";
  const defSide = attSide === "home" ? "away" : "home";
  const att = matchup.attacking[attSide];
  const def = matchup.defensive[defSide];
  const oppDef = matchup.defensive[attSide];
  if (!att || !def) return null;

  const activeMetric = matchup.availableMetrics?.includes(metric) ? metric : matchup.availableMetrics?.[0] || "gi";
  const defMap = def[activeMetric];
  const oppDefMap = oppDef?.[activeMetric] || defMap;
  if (!defMap) return null;

  const values = Object.fromEntries(MATCHUP_SLOTS.map((slot) => [slot, isNumber(defMap[slot]) ? defMap[slot] : 0]));
  const oppValues = Object.fromEntries(MATCHUP_SLOTS.map((slot) => [slot, isNumber(oppDefMap[slot]) ? oppDefMap[slot] : 0]));
  const max = Math.max(0, ...Object.values(values));
  const globalMax = Math.max(max, ...Object.values(oppValues));
  const shares = [att.channels.left.share, att.channels.centre.share, att.channels.right.share];
  const maxShare = Math.max(1, ...shares);

  const lanes = MATCHUP_LANES.map((lane, index) => {
    const ch = att.channels[lane.key];
    const weighted = lane.slots.reduce((acc, slot, j) => acc + values[slot] * ROW_WEIGHTS[j], 0);
    const vuln = globalMax > 0 ? weighted / globalMax : 0;
    const status = vuln >= 0.55 ? "open" : vuln < 0.3 ? "lock" : "mid";
    const underused = status === "open" && ch.share < 25;
    return {
      ...lane,
      index,
      share: ch.share,
      actions: ch.actions,
      vuln,
      status,
      underused,
    };
  });

  const classify = (v) => (max > 0 && v > 0 && v >= 0.55 * max ? "hot" : max === 0 || v <= 0.12 * max ? "lock" : "mod");
  const top3 = MATCHUP_SLOTS.map((slot, i) => ({
    slot,
    value: values[slot],
    laneKey: MATCHUP_LANES.find((l) => l.slots.includes(slot))?.key || "centre",
    index: i,
  }))
    .sort((a, b) => b.value - a.value || a.index - b.index)
    .slice(0, 3);

  const primaryLane = lanes.reduce((best, l) => (l.share > best.share ? l : best), lanes[0]);
  const aligned = top3[0]?.laneKey === primaryLane.key;

  return {
    attSide,
    defSide,
    metric: activeMetric,
    att,
    def,
    values,
    max,
    globalMax,
    maxShare,
    lanes,
    classify,
    top3,
    primaryLane,
    aligned,
  };
}

const rowGrade = (row) => (isNumber(row?.grade) ? row.grade : isNumber(row?.gradeZ) ? gradeOf(row.gradeZ) : null);

/**
 * Assemble the enriched Key Players rows for both clubs, merging season Score Vega (/100),
 * last-5 match grades (/10) sparkline, xGI/90, Mins %, and API insights (toScore %, assist %,
 * rotation risk, historical vsOpponent xGI/90).
 */
export function keyPlayerRows(match, clubs, absents, insights) {
  if (!clubs?.value) return [];
  const data = clubs.value.data;
  const apiPlayers = insights?.players || {};
  const lookupApi = (side, id) =>
    apiPlayers[`${side}:${id}`] || (apiPlayers[id]?.side === side ? apiPlayers[id] : null);
  const absentMap = new Map();
  for (const side of ["home", "away"]) {
    for (const a of absents?.[side]?.view?.rows || []) {
      absentMap.set(`${side}:${a.player.id}`, a);
    }
  }

  // Last 5 finished match IDs per club (oldest -> newest) for aligned 5-bar sparklines
  const last5IdsBySide = {
    home: (clubs.home?.forms || []).slice(0, 5).reverse().map((f) => f.match.id),
    away: (clubs.away?.forms || []).slice(0, 5).reverse().map((f) => f.match.id),
  };

  // Index per-match appearance grades by (teamId, playerId, matchId)
  const appGrade = new Map();
  for (const row of data?.appearances || []) {
    const g = rowGrade(row);
    if (g == null) continue;
    appGrade.set(`${row.teamId}:${row.playerId}:${row.matchId}`, matchGrade10(g));
  }

  const rows = [];
  for (const side of ["home", "away"]) {
    const club = clubs[side];
    if (!club) continue;
    const squad = clubSquad(data, club).profiles || [];
    const teamMatches = club.matches || 0;
    const last5Ids = last5IdsBySide[side];

    // Club rank by Score Vega (/100) among active (non-departed) squad members
    const ranked = [...squad]
      .filter((p) => !lookupApi(side, p.id)?.departed && p.minutes >= SEASON_MINUTES && isNumber(p.score))
      .sort((a, b) => b.score - a.score);
    const rankById = new Map(ranked.map((p, i) => [p.id, i + 1]));

    for (const p of squad) {
      if (!(p.minutes > 0)) continue;
      const api = lookupApi(side, p.id);
      if (api?.departed) continue;
      const absence = absentMap.get(`${side}:${p.id}`) || null;
      const absent = Boolean(absence) || api?.probableRole === "absent";
      const last5 = last5Ids.map((mid) => appGrade.get(`${club.id}:${p.id}:${mid}`) ?? null);

      const xgStat = p.stats?.xg;
      const xaStat = p.stats?.xa;
      const fallbackXgi90 =
        xgStat &&
        xaStat &&
        isNumber(xgStat.sum) &&
        isNumber(xaStat.sum) &&
        xgStat.minutes >= 90 &&
        xaStat.minutes >= 90
          ? Number(((xgStat.sum * 90) / xgStat.minutes + (xaStat.sum * 90) / xaStat.minutes).toFixed(2))
          : null;
      const xgiPer90 = isNumber(api?.xgiPer90) ? api.xgiPer90 : fallbackXgi90;
      const minsPct = isNumber(api?.minsPct)
        ? api.minsPct
        : teamMatches > 0
          ? Math.min(100, Math.round((p.minutes / (teamMatches * 90)) * 100))
          : null;

      const toScorePct = absent ? null : isNumber(api?.toScorePct) ? api.toScorePct : null;
      const assistPct = absent ? null : isNumber(api?.assistPct) ? api.assistPct : null;
      const rotation = absent ? null : api?.rotation || null;
      const vsOpponent = api?.vsOpponent || null;
      const positionLabel =
        typeof p.position === "string"
          ? p.position
          : typeof p.role === "string"
            ? p.role
            : typeof p.role?.label === "string"
              ? p.role.label
              : null;

      rows.push({
        id: p.id,
        name: p.name,
        imageUrl: p.imageUrl,
        position: positionLabel,
        side,
        teamName: match[side]?.name || "",
        score: isNumber(p.score) ? p.score : null,
        rank: rankById.get(p.id) ?? null,
        minutes: p.minutes,
        goals: profileCount(p, "goals"),
        assists: profileCount(p, "assists"),
        last5,
        toScorePct,
        assistPct,
        xgiPer90,
        minsPct: absent ? null : minsPct,
        rotation,
        vsOpponent,
        absent,
        absence,
      });
    }
  }

  return rows.sort((a, b) => {
    // Active attacking/high-impact contributors first, absent high-profile players still reachable
    if (a.absent !== b.absent) return a.absent ? 1 : -1;
    const scA = a.toScorePct ?? -1;
    const scB = b.toScorePct ?? -1;
    if (scA !== scB) return scB - scA;
    const sA = a.score ?? -1;
    const sB = b.score ?? -1;
    if (sA !== sB) return sB - sA;
    const xA = a.xgiPer90 ?? -1;
    const xB = b.xgiPer90 ?? -1;
    if (xA !== xB) return xB - xA;
    return (b.minutes || 0) - (a.minutes || 0);
  });
}
