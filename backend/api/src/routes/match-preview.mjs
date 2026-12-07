/**
 * GET /api/matches/{id}/preview — pre-game tactical & contextual insights bundle.
 *
 * Reads api.match_preview_bundle(api.internal_id('match', $1)) in one snapshot (migration 221)
 * and computes:
 * - xpos: league position vs expected position (xPts rank) for both sides and table neighbors;
 * - congestion: nearest finished/upcoming matches within +/-10 days across all competitions;
 * - matchup: attacking-third channel volumes vs opposing 9-slot defensive concessions (GI, xG,
 *   and xT only when genuinely collected);
 * - style: 8 bipolar tactical axes with cohort percentiles;
 * - similarSides: performance vs league opponents sharing the rival's top 3 traits;
 * - players: rotation risk, EB-shrunk to-score/assist probabilities scaled to match xG forecast,
 *   and historical xGI/90 vs the upcoming opponent.
 *
 * Strictly zero fabrication: missing inputs produce null (never synthetic 0s).
 */
import { createHash } from "node:crypto";
import { matchesEtag, reject, send } from "../http.mjs";
import { finishedMatchTtl } from "./matches.mjs";

export const SLOTS = ["LW", "CF", "RW", "CAM", "CDM", "CM", "LB", "CB", "RB"];
export const CORRIDORS = [
  { key: "left", slots: ["LW", "CAM", "LB"], weights: [0.5, 0.3, 0.2] },
  { key: "centre", slots: ["CF", "CDM", "CB"], weights: [0.5, 0.3, 0.2] },
  { key: "right", slots: ["RW", "CM", "RB"], weights: [0.5, 0.3, 0.2] },
];

const num = (v) => {
  if (v == null || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
};
const round = (v, d = 2) => (v == null || !Number.isFinite(v) ? null : Number(v.toFixed(d)));
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const avg = (arr) => {
  const valid = arr.filter((v) => v != null && Number.isFinite(v));
  return valid.length ? valid.reduce((a, b) => a + b, 0) / valid.length : null;
};

/** Compute 0..100 cohort percentile rank for a raw numeric map { teamKey -> value }. */
export function percentileMap(entries, { invert = false } = {}) {
  const valid = entries.filter(([, v]) => v != null && Number.isFinite(v));
  if (valid.length < 6) return new Map();
  const sorted = [...valid].sort((a, b) => (invert ? b[1] - a[1] : a[1] - b[1]));
  const n = sorted.length;
  const out = new Map();
  let i = 0;
  while (i < n) {
    let j = i;
    while (j + 1 < n && sorted[j + 1][1] === sorted[i][1]) j++;
    const mid = (i + j) / 2;
    const pct = Math.round((mid / Math.max(1, n - 1)) * 100);
    for (let k = i; k <= j; k++) out.set(sorted[k][0], pct);
    i = j + 1;
  }
  return out;
}

/** Build league position vs xPos comparison. */
export function buildXPos(raw) {
  const xp = raw?.xpos;
  if (!xp) return null;
  const sides = xp.sides || {};
  const byTeam = xp.by_team || {};
  const fmt = (row) => {
    if (!row) return null;
    const tablePos = num(row.table_pos);
    const xpos = num(row.xpos);
    const leagueSize = num(row.league_size);
    if (tablePos == null || xpos == null || leagueSize == null || leagueSize < 4) return null;
    return {
      tablePos,
      xpos,
      delta: tablePos - xpos,
      xpts: round(num(row.xpts), 1),
      xptsMatches: num(row.xpts_matches) ?? 0,
      leagueSize,
    };
  };
  const home = fmt(sides.home);
  const away = fmt(sides.away);
  if (!home && !away) return null;
  const cleanByTeam = {};
  for (const [k, v] of Object.entries(byTeam)) {
    const n = num(v);
    if (n != null) cleanByTeam[k] = n;
  }
  return { home, away, byTeam: cleanByTeam };
}

/** Build multi-competition schedule congestion (+/-10 days around kickoff). */
export function buildCongestion(raw) {
  const rows = Array.isArray(raw?.congestion) ? raw.congestion : [];
  return rows
    .map((r) => {
      const daysOffset = num(r.days_offset);
      if (daysOffset == null || daysOffset < 1 || daysOffset > 10) return null;
      return {
        side: r.side === "home" ? "home" : "away",
        relation: r.relation === "after" ? "after" : "before",
        daysOffset: Math.round(daysOffset),
        competition: r.competition_name || null,
        opponent: r.opponent_name || null,
        venue: r.venue === "home" ? "home" : "away",
        kickoffAt: r.kickoff_at || null,
      };
    })
    .filter(Boolean);
}

/** Round 3 non-negative volumes into integer percentages that sum cleanly to 100. */
function shareTriple(l, c, r) {
  const tot = l + c + r;
  if (!(tot > 0)) return [0, 0, 0];
  const raw = [(100 * l) / tot, (100 * c) / tot, (100 * r) / tot];
  const floors = raw.map(Math.floor);
  let rem = 100 - floors.reduce((a, b) => a + b, 0);
  const order = raw.map((v, i) => [v - floors[i], i]).sort((a, b) => b[0] - a[0]);
  for (let k = 0; k < rem; k++) floors[order[k][1]] += 1;
  return floors;
}

/** Build unified Matchup tactique payload (attacking channels + 9-slot defensive concessions). */
export function buildMatchup(raw) {
  const attRaw = raw?.attacking_zones || {};
  const defRows = Array.isArray(raw?.defensive_weak_spots) ? raw.defensive_weak_spots : [];

  const fmtAtt = (a) => {
    if (!a) return null;
    const matches = num(a.matches) ?? 0;
    const left = Math.max(0, num(a.left) ?? 0);
    const centre = Math.max(0, num(a.centre) ?? 0);
    const right = Math.max(0, num(a.right) ?? 0);
    const total = left + centre + right;
    if (matches < 2 || !(total > 0)) return null;
    const [ls, cs, rs] = shareTriple(left, centre, right);
    return {
      matches,
      total: Math.round(total),
      source: a.source || "heatmaps",
      channels: {
        left: { actions: Math.round(left), share: ls },
        centre: { actions: Math.round(centre), share: cs },
        right: { actions: Math.round(right), share: rs },
      },
    };
  };

  const attacking = { home: fmtAtt(attRaw.home), away: fmtAtt(attRaw.away) };

  const fmtDef = (side) => {
    const rows = defRows.filter((r) => r.side === side);
    if (!rows.length) return null;
    const bySlot = new Map(rows.map((r) => [r.slot, r]));
    const matches = Math.max(...rows.map((r) => num(r.matches) ?? 0));
    const xgMatches = Math.max(...rows.map((r) => num(r.xg_matches) ?? 0));
    const xtMatches = Math.max(...rows.map((r) => num(r.xt_matches) ?? 0));
    if (matches < 2) return null;
    const hasXg = xgMatches >= 2;
    const hasXt = xtMatches >= 3 && rows.some((r) => r.xt != null && num(r.xt) != null);

    const gi = {};
    const xg = hasXg ? {} : null;
    const xt = hasXt ? {} : null;
    for (const slot of SLOTS) {
      const r = bySlot.get(slot);
      gi[slot] = round((num(r?.gi) ?? 0) / matches, 2);
      if (xg) xg[slot] = round(((num(r?.xg) ?? 0) + (num(r?.xa) ?? 0)) / xgMatches, 2);
      if (xt) xt[slot] = round((num(r?.xt) ?? 0) / xtMatches, 2);
    }
    return { matches, xgMatches, xtMatches, gi, xg, xt };
  };

  const defensive = { home: fmtDef("home"), away: fmtDef("away") };
  if (!attacking.home || !attacking.away || !defensive.home || !defensive.away) return null;

  const availableMetrics = ["gi"];
  if (defensive.home.xg && defensive.away.xg) availableMetrics.push("xg");
  if (defensive.home.xt && defensive.away.xt) availableMetrics.push("xt");

  const sampleMatches = Math.min(
    attacking.home.matches,
    attacking.away.matches,
    defensive.home.matches,
    defensive.away.matches,
  );

  return { sampleMatches, availableMetrics, attacking, defensive };
}

/** Build 8 bipolar style axes from league cohort percentiles + pre-aggregated advanced metrics. */
export function buildStyleAndTraits(raw) {
  const m = raw?.match;
  if (!m) return { style: null, similarSides: null };
  const homeKey = num(m.home_team_key);
  const awayKey = num(m.away_team_key);
  const pctRows = Array.isArray(raw.style_percentiles) ? raw.style_percentiles : [];
  const advRows = Array.isArray(raw.style_advanced) ? raw.style_advanced : [];
  const matches = Array.isArray(raw.edition_matches) ? raw.edition_matches : [];

  // Index percentiles: teamKey -> metricKey -> { pct, value, covered }
  const pctByTeam = new Map();
  let coveredHome = 0;
  let coveredAway = 0;
  for (const r of pctRows) {
    const tk = num(r.team_key);
    const p = num(r.percentile);
    if (tk == null || p == null) continue;
    if (!pctByTeam.has(tk)) pctByTeam.set(tk, new Map());
    pctByTeam.get(tk).set(r.metric_key, { pct: p, value: num(r.value), covered: num(r.covered_matches) ?? 0 });
    if (tk === homeKey) coveredHome = Math.max(coveredHome, num(r.covered_matches) ?? 0);
    if (tk === awayKey) coveredAway = Math.max(coveredAway, num(r.covered_matches) ?? 0);
  }

  // Cohort percentile maps for advanced metrics (when >= 6 teams have >= 4 covered matches)
  const counterpressPct = percentileMap(
    advRows.filter((r) => (num(r.counterpress_n) ?? 0) >= 4).map((r) => [num(r.team_id), num(r.counterpress_5s)]),
  );
  const defLinePct = percentileMap(
    advRows.filter((r) => (num(r.def_line_n) ?? 0) >= 4).map((r) => [num(r.team_id), num(r.def_line_x)]),
  );
  const directSpeedPct = percentileMap(
    advRows.filter((r) => (num(r.direct_speed_n) ?? 0) >= 4).map((r) => [num(r.team_id), num(r.direct_speed)]),
  );

  // First-half scoring rate per team across edition_matches (for "fast_starting" trait)
  const fhStats = new Map();
  for (const g of matches) {
    const h = num(g.home_team_id);
    const a = num(g.away_team_id);
    const hht = num(g.home_score_ht);
    const aht = num(g.away_score_ht);
    if (h != null && hht != null) {
      const s = fhStats.get(h) || { g: 0, n: 0 };
      s.g += hht;
      s.n += 1;
      fhStats.set(h, s);
    }
    if (a != null && aht != null) {
      const s = fhStats.get(a) || { g: 0, n: 0 };
      s.g += aht;
      s.n += 1;
      fhStats.set(a, s);
    }
  }
  const fastStartPct = percentileMap(
    [...fhStats.entries()].filter(([, s]) => s.n >= 3).map(([tk, s]) => [tk, s.g / s.n]),
  );

  const getP = (tk, key) => pctByTeam.get(tk)?.get(key)?.pct ?? null;
  const inv = (v) => (v == null ? null : 100 - v);

  // Compute the 8 bipolar axes for any teamKey in the league cohort
  const axesFor = (tk) => {
    const pressing = counterpressPct.get(tk) ?? getP(tk, "ppda_approx");
    const physicality = avg([getP(tk, "duels_pct"), getP(tk, "aerials_pct")]);
    const defensiveLine = defLinePct.get(tk) ?? getP(tk, "field_tilt_pct");
    const control =
      getP(tk, "pass_accuracy_pct") != null && getP(tk, "possession_pct") != null
        ? 0.6 * getP(tk, "pass_accuracy_pct") + 0.4 * getP(tk, "possession_pct")
        : getP(tk, "pass_accuracy_pct") ?? getP(tk, "possession_pct");
    const directness =
      directSpeedPct.get(tk) ?? avg([getP(tk, "directness_pct"), inv(getP(tk, "possession_pct"))]);
    const risk = avg([inv(getP(tk, "xg_per_shot")), inv(getP(tk, "box_shots_pct"))]);
    const width = getP(tk, "crosses_pm");
    const intensity = avg([getP(tk, "def_actions_adj"), getP(tk, "fouls_pm")]);
    return {
      pressing: pressing == null ? null : Math.round(clamp(pressing, 0, 100)),
      physicality: physicality == null ? null : Math.round(clamp(physicality, 0, 100)),
      defensiveLine: defensiveLine == null ? null : Math.round(clamp(defensiveLine, 0, 100)),
      control: control == null ? null : Math.round(clamp(control, 0, 100)),
      directness: directness == null ? null : Math.round(clamp(directness, 0, 100)),
      risk: risk == null ? null : Math.round(clamp(risk, 0, 100)),
      width: width == null ? null : Math.round(clamp(width, 0, 100)),
      intensity: intensity == null ? null : Math.round(clamp(intensity, 0, 100)),
    };
  };

  const coveredMatches = Math.min(coveredHome, coveredAway);
  const homeAxes = homeKey != null ? axesFor(homeKey) : {};
  const awayAxes = awayKey != null ? axesFor(awayKey) : {};
  const AXIS_ORDER = ["pressing", "physicality", "defensiveLine", "control", "directness", "risk", "width", "intensity"];
  const axes = AXIS_ORDER.map((key) => {
    const h = homeAxes[key];
    const a = awayAxes[key];
    if (h == null || a == null) return null;
    return { key, homePct: h, awayPct: a };
  }).filter(Boolean);

  const style =
    axes.length >= 4 && coveredMatches >= 4
      ? { coveredMatches, settled: coveredMatches >= 8, axes }
      : null;

  // Build similarSides (only for league editions with enough teams & matches)
  const similarSides = buildSimilarSides({
    homeKey,
    awayKey,
    pctByTeam,
    axesFor,
    fastStartPct,
    matches,
    coveredMatches,
  });

  return { style, similarSides };
}

const OPPOSITE_TRAIT = {
  patient: "direct",
  direct: "patient",
  low_block: "high_press",
  high_press: "low_block",
  combative: "clean",
  clean: "combative",
};

function buildSimilarSides({ homeKey, awayKey, pctByTeam, axesFor, fastStartPct, matches, coveredMatches }) {
  if (homeKey == null || awayKey == null || pctByTeam.size < 8 || matches.length < 20) return null;
  const allTeams = [...pctByTeam.keys()];
  const getP = (tk, key) => pctByTeam.get(tk)?.get(key)?.pct ?? null;
  const inv = (v) => (v == null ? null : 100 - v);

  // Trait score 0..100 per team
  const traitScores = new Map();
  for (const tk of allTeams) {
    const ax = axesFor(tk);
    traitScores.set(tk, {
      fast_starting: fastStartPct.get(tk) ?? null,
      combative: ax.intensity,
      physical: ax.physicality,
      patient: avg([getP(tk, "possession_pct"), getP(tk, "pass_accuracy_pct")]),
      clean: avg([getP(tk, "yellow_pm"), inv(getP(tk, "fouls_pm"))]),
      low_block: inv(ax.defensiveLine),
      high_press: ax.pressing,
      direct: ax.directness,
      wide: ax.width,
      set_piece: getP(tk, "set_share_pct"),
    });
  }

  // Per-club finished match log
  const gamesOf = (tk) =>
    matches
      .filter((g) => num(g.home_team_id) === tk || num(g.away_team_id) === tk)
      .map((g) => {
        const isHome = num(g.home_team_id) === tk;
        const gf = num(isHome ? g.home_score : g.away_score);
        const ga = num(isHome ? g.away_score : g.home_score);
        const xgf = num(isHome ? g.home_xg : g.away_xg);
        const xga = num(isHome ? g.away_xg : g.home_xg);
        const opp = num(isHome ? g.away_team_id : g.home_team_id);
        const pts = gf > ga ? 3 : gf === ga ? 1 : 0;
        return { opp, gf, ga, xgf, xga, pts };
      });

  const rowsFor = (subjectKey, rivalKey) => {
    const rivalTraits = traitScores.get(rivalKey);
    if (!rivalTraits) return [];
    const rankedTraits = Object.entries(rivalTraits)
      .filter(([, score]) => score != null && Number.isFinite(score))
      .sort((a, b) => b[1] - a[1]);

    // Pick rival's top 3 non-contradictory traits (preferring scores >= 52)
    const chosen = [];
    for (const [trait, score] of rankedTraits) {
      if (chosen.length >= 3) break;
      if (chosen.some((t) => OPPOSITE_TRAIT[t] === trait)) continue;
      if (score >= 52 || chosen.length < 3) chosen.push(trait);
    }

    const allGames = gamesOf(subjectKey);
    if (allGames.length < 4) return [];
    const xgGames = allGames.filter((g) => g.xgf != null && g.xga != null);
    const baseXgf = xgGames.length >= 3 ? xgGames.reduce((s, g) => s + g.xgf, 0) / xgGames.length : null;
    const baseXga = xgGames.length >= 3 ? xgGames.reduce((s, g) => s + g.xga, 0) / xgGames.length : null;

    const peerCount = Math.max(4, Math.round(allTeams.length * 0.35));
    const out = [];
    for (const trait of chosen) {
      const peers = new Set(
        allTeams
          .filter((tk) => tk !== subjectKey && traitScores.get(tk)?.[trait] != null)
          .sort((a, b) => traitScores.get(b)[trait] - traitScores.get(a)[trait])
          .slice(0, peerCount)
          .filter((tk) => traitScores.get(tk)[trait] >= 55),
      );
      const sub = allGames.filter((g) => peers.has(g.opp));
      if (sub.length < 2) continue;
      const subXg = sub.filter((g) => g.xgf != null && g.xga != null);
      const xgf = subXg.length >= 2 ? subXg.reduce((s, g) => s + g.xgf, 0) / subXg.length : null;
      const xga = subXg.length >= 2 ? subXg.reduce((s, g) => s + g.xga, 0) / subXg.length : null;
      const ppg = sub.reduce((s, g) => s + g.pts, 0) / sub.length;
      out.push({
        trait,
        matches: sub.length,
        xgFor: round(xgf, 1),
        xgForDelta: xgf != null && baseXgf != null ? round(xgf - baseXgf, 1) : null,
        xgAgainst: round(xga, 1),
        xgAgainstDelta: xga != null && baseXga != null ? round(xga - baseXga, 1) : null,
        ppg: round(ppg, 1),
      });
    }
    return out;
  };

  const home = rowsFor(homeKey, awayKey);
  const away = rowsFor(awayKey, homeKey);
  if (!home.length && !away.length) return null;
  return { coveredMatches, settled: coveredMatches >= 8, home, away };
}

/** Build per-player pre-game insights (rotation risk, EB to-score/assist %, vsOpponent xGI/90). */
export function buildPlayerInsights(raw) {
  const rows = Array.isArray(raw?.players) ? raw.players : [];
  if (!rows.length) return {};
  const fc = raw?.forecast || {};
  const lambdaBySide = {
    home: num(fc.home_goals),
    away: num(fc.away_goals),
  };

  // Pre-pass: compute unnormalized EB weights per side so toScore/assist shares sum coherently
  const PRIOR_G_PER90 = 0.08;
  const PRIOR_A_PER90 = 0.05;
  const PRIOR_MIN = 270;

  const sideSumG = { home: 0, away: 0 };
  const sideSumA = { home: 0, away: 0 };

  const enriched = rows.map((r) => {
    const side = r.side === "home" ? "home" : "away";
    const minutes = num(r.minutes) ?? 0;
    const starts = num(r.starts) ?? 0;
    const teamMatches = num(r.team_matches) ?? 0;
    const probableRole = r.probable_role || null;
    const probableShare = num(r.probable_share);
    const recentStarts = num(r.recent_starts) ?? 0;
    const recentMatches = num(r.recent_matches) ?? 0;
    const departed = Boolean(r.departed);
    const absent = probableRole === "absent" || departed;

    // Rotation risk
    let rotation = null;
    if (!absent) {
      let startRate = null;
      if (probableShare != null) startRate = probableShare;
      else if (recentMatches >= 3) startRate = recentStarts / recentMatches;
      else if (teamMatches >= 4) startRate = starts / teamMatches;
      if (startRate != null) {
        rotation = startRate >= 0.72 ? "low" : startRate >= 0.42 ? "medium" : "high";
      }
    }

    const minsPct = teamMatches > 0 ? Math.round(clamp((minutes / (teamMatches * 90)) * 100, 0, 100)) : null;

    // Expected minutes share in upcoming match (0..0.95)
    let expMinShare = 0;
    if (!absent) {
      const avgMinPerStart = starts > 0 ? clamp(minutes / starts, 45, 90) : 72;
      if (probableRole === "starter") expMinShare = clamp(avgMinPerStart / 90, 0.55, 0.96);
      else if (probableShare != null) expMinShare = clamp(probableShare * (avgMinPerStart / 90), 0.12, 0.92);
      else if (teamMatches > 0) expMinShare = clamp(minutes / (teamMatches * 90), 0.08, 0.94);
      else expMinShare = 0.45;
    }

    const xg = num(r.xg);
    const xgMin = num(r.xg_min) ?? 0;
    const xa = num(r.xa);
    const xaMin = num(r.xa_min) ?? 0;

    let wg = null;
    let wa = null;
    if (!absent && xg != null && xgMin >= 90) {
      const xg90Eb = (xg + PRIOR_G_PER90 * (PRIOR_MIN / 90)) / ((xgMin + PRIOR_MIN) / 90);
      wg = Math.max(0, xg90Eb * expMinShare);
      sideSumG[side] += wg;
    }
    if (!absent && xa != null && xaMin >= 90) {
      const xa90Eb = (xa + PRIOR_A_PER90 * (PRIOR_MIN / 90)) / ((xaMin + PRIOR_MIN) / 90);
      wa = Math.max(0, xa90Eb * expMinShare);
      sideSumA[side] += wa;
    }

    const xgiPer90 =
      xg != null && xa != null && xgMin >= 90 && xaMin >= 90
        ? round((xg * 90) / xgMin + (xa * 90) / xaMin, 2)
        : null;

    // Historical vs opponent
    const vsMatches = num(r.vs_matches) ?? 0;
    const vsMinutes = num(r.vs_minutes) ?? 0;
    const vsXgiMinutes = num(r.vs_xgi_minutes) ?? 0;
    const vsXg = num(r.vs_xg);
    const vsXa = num(r.vs_xa);
    let vsOpponent = null;
    if (vsMatches > 0 && vsMinutes >= 20) {
      vsOpponent = {
        matches: vsMatches,
        minutes: vsMinutes,
        goals: num(r.vs_goals) ?? 0,
        assists: num(r.vs_assists) ?? 0,
        xgiPer90:
          vsXgiMinutes >= 20 && vsXg != null && vsXa != null
            ? round(((vsXg + vsXa) * 90) / vsXgiMinutes, 2)
            : null,
      };
    }

    return {
      playerId: r.player_id,
      side,
      absent,
      departed,
      probableRole: departed ? "departed" : probableRole,
      probableShare: probableShare == null ? null : round(probableShare, 2),
      replacesId: r.replaces_id || null,
      rotation,
      minsPct,
      xgiPer90,
      wg,
      wa,
      vsOpponent,
    };
  });

  const out = {};
  for (const p of enriched) {
    const teamLambda = lambdaBySide[p.side];
    let toScorePct = null;
    let assistPct = null;
    if (!p.absent && teamLambda != null && teamLambda > 0) {
      if (p.wg != null && sideSumG[p.side] > 0) {
        const denomG = Math.max(sideSumG[p.side], teamLambda);
        const lpG = teamLambda * (p.wg / denomG);
        toScorePct = Math.round(clamp((1 - Math.exp(-lpG)) * 100, 0, 85));
      }
      if (p.wa != null && sideSumA[p.side] > 0) {
        const teamAssists = 0.72 * teamLambda;
        const denomA = Math.max(sideSumA[p.side], teamAssists);
        const lpA = teamAssists * (p.wa / denomA);
        assistPct = Math.round(clamp((1 - Math.exp(-lpA)) * 100, 0, 75));
      }
    }
    out[`${p.side}:${p.playerId}`] = {
      playerId: p.playerId,
      side: p.side,
      departed: p.departed,
      rotation: p.rotation,
      probableRole: p.probableRole,
      probableShare: p.probableShare,
      replacesId: p.replacesId,
      minsPct: p.minsPct,
      xgiPer90: p.xgiPer90,
      toScorePct,
      assistPct,
      vsOpponent: p.vsOpponent,
    };
  }
  return out;
}

/** Assemble the full public JSON payload from api.match_preview_bundle() output. */
export function buildPreviewPayload(raw) {
  if (!raw?.match) return null;
  const { style, similarSides } = buildStyleAndTraits(raw);
  return {
    match_id: raw.match.match_id,
    status: raw.match.status,
    xpos: buildXPos(raw),
    congestion: buildCongestion(raw),
    matchup: buildMatchup(raw),
    style,
    similarSides,
    players: buildPlayerInsights(raw),
  };
}

/** Handle GET /api/matches/{id}/preview. */
export async function serveMatchPreview(read, req, id, params, clock = Date.now) {
  if (params.has("v") && !/^[\w.-]{1,200}$/.test(params.get("v"))) reject(400, "Paramètre invalide.");
  const rows = await read(
    "SELECT api.match_preview_bundle(api.internal_id('match', $1)) AS bundle",
    [id],
  );
  const raw = rows?.[0]?.bundle;
  if (!raw?.match) reject(404, "Match introuvable.");
  const data = buildPreviewPayload(raw);
  const url = new URL(req.url);
  const hash = createHash("sha256")
    .update(`${url.pathname}|${raw.match.revision ?? 0}|${JSON.stringify(data)}`)
    .digest("hex");
  const etag = `W/"match-preview-v1-${hash}"`;
  const ttl =
    raw.match.status === "not_started"
      ? 120
      : finishedMatchTtl(raw.match.status, raw.match.kickoff_at, null, clock());
  if (req.method === "HEAD" || matchesEtag(req.headers.get("if-none-match"), etag)) {
    return send(req, null, 200, { etag, ttl });
  }
  return send(req, { data }, 200, { etag, ttl, maxBytes: 1024 * 1024 });
}
