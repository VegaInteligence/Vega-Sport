/**
 * The live view of a match (components/MatchLive.jsx): what the feed's state
 * (GET /live/matches/{id}, hooks/useLiveMatch.js) says, put in the order and the words the
 * page shows. Pure: the state in, rows out.
 */

export const LIVE_PERIODS = {
  first_half: "1re mi-temps",
  second_half: "2e mi-temps",
  extra_time: "Prolongation",
  penalties: "Tirs au but",
};
const GOALS = new Set(["goal", "own_goal", "penalty_goal"]);
const EVENT_LABELS = {
  goal: "But",
  own_goal: "But contre son camp",
  penalty_goal: "But sur penalty",
  missed_penalty: "Penalty manqué",
  yellow_card: "Carton jaune",
  red_card: "Carton rouge",
  substitution: "Remplacement",
  var: "Décision vidéo",
};

const PLACEHOLDER_PLAYER_RE =
  /^(?:t\.?b\.?[dca]\.?|to\s+be\s+(?:decided|confirmed|announced)|unknown(?:\s+player)?|(?:player|scorer)\s+t\.?b\.?[dca]\.?|inconnu|joueur\s+inconnu|n\/a|none|null|[-–—?.\s]+)$/i;

/** Drop provider placeholder strings (e.g. "TBD", "TBC", "Unknown") so unnamed goals never show a fake scorer. */
export function cleanLivePlayerName(value) {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return !trimmed || PLACEHOLDER_PLAYER_RE.test(trimmed) ? null : trimmed;
}

export const STALE_FEED_MS = 180_000;

export const liveMinute = (minute, added) => {
  if (!Number.isInteger(minute) || minute < 0) return "—";
  const add = Number.isInteger(added) && added > 0 ? `+${added}` : "";
  return `${minute}${add}’`;
};

/** True when an in_play feed has not received any fresh observation for > 180 s (PL-73 / P2-13). */
export function isFeedStale(live, nowMs) {
  if (!live || live.status !== "in_play" || !Number.isFinite(nowMs)) return false;
  const fresh = Date.parse(live.freshAt || live.updatedAt || "");
  return Number.isFinite(fresh) && nowMs - fresh > STALE_FEED_MS;
}

/** Smooth monotonic "Anchor + Tick" live clock clamped to period boundaries (PL-73, CLK-1, PL-79). */
export function effectiveLiveMinute(live, nowMs, { minMinute = null } = {}) {
  const stale = !live?.suspended && isFeedStale(live, nowMs);
  if (!live || !Number.isInteger(live.minute) || live.minute < 0) {
    return { minute: null, minuteAdded: null, stale };
  }
  const minuteAdded = Number.isInteger(live.minuteAdded) && live.minuteAdded > 0 ? live.minuteAdded : null;
  if (live.status !== "in_play" || live.suspended === true || live.period === "penalties" || minuteAdded != null) {
    return { minute: live.minute, minuteAdded, stale };
  }
  const ceiling =
    live.period === "first_half" || (live.period == null && live.minute <= 45)
      ? 45
      : live.period === "second_half" || (live.period == null && live.minute <= 90)
        ? 90
        : live.minute <= 105
          ? 105
          : 120;
  // CLK-1: never extrapolate backwards when reported stoppage minute already meets or exceeds the period ceiling (e.g. 93' in second_half).
  if (live.minute >= ceiling) {
    return { minute: live.minute, minuteAdded: null, stale };
  }
  let minute = live.minute;
  if (Number.isFinite(nowMs)) {
    // R2-P2-12 / PR#392 P2: anchor clock ticking to updatedAt and freeze at the stale boundary (fresh + STALE_FEED_MS - 1)
    // so crossing 180 s never rewinds a displayed minute (e.g. 32' -> 30') on list/nav/home cards.
    const anchor = Date.parse(live.updatedAt || "");
    const fresh = Date.parse(live.freshAt || live.updatedAt || "");
    const effNow = stale && Number.isFinite(fresh) ? Math.min(nowMs, fresh + STALE_FEED_MS - 1) : nowMs;
    if (Number.isFinite(anchor) && effNow > anchor) {
      const elapsedMin = Math.floor((effNow - anchor) / 60_000);
      if (elapsedMin > 0) minute = Math.min(ceiling, live.minute + elapsedMin);
    }
  }
  if (Number.isInteger(minMinute) && minMinute > minute && minMinute <= ceiling) {
    minute = minMinute;
  }
  return { minute, minuteAdded: null, stale };
}

/** The feed runs the page: it has a state, the match has started, and the base has not taken the score over. */
export const liveRunning = (live) => Boolean(live && live.status !== "scheduled" && live.families?.score !== "core");

function abandonedStatusInfo(reason) {
  if (reason === "postponed") return { label: "Reporté", clock: "Reporté", tone: "over", statusReason: "postponed" };
  if (reason === "canceled") return { label: "Annulé", clock: "Annulé", tone: "over", statusReason: "canceled" };
  if (reason === "awarded") return { label: "Forfait", clock: "Forfait", tone: "over", statusReason: "awarded" };
  return { label: "Match arrêté", clock: "Arrêté", tone: "over", statusReason: "abandoned" };
}

/** The words of the state: { label, clock, tone } with tone "live" (in play), "pause", "stale" or "over". */
export function liveStatus(live, nowMs, { minMinute = null } = {}) {
  if (!liveRunning(live)) return null;
  if (live.status === "finished") return { label: "Résultat provisoire", clock: "Terminé", tone: "over" };
  if (live.status === "abandoned") return abandonedStatusInfo(live.statusReason);
  if (live.suspended === true || live.status === "suspended") {
    const hasMin = Number.isInteger(live.minute) && live.minute >= 0;
    const clock = hasMin ? liveMinute(live.minute, live.minuteAdded) : "Interrompu";
    return {
      label: hasMin ? `Interrompu · ${clock}` : "Interrompu",
      clock,
      tone: "pause",
      suspended: true,
      ...(hasMin ? { period: "Interrompu" } : {}),
    };
  }
  if (live.status === "half_time") return { label: "Mi-temps", clock: "Mi-temps", tone: "pause" };
  if (live.period === "penalties") {
    if (Number.isFinite(nowMs) && isFeedStale(live, nowMs)) {
      return { label: "Fil en pause · Tirs au but", clock: "Tirs au but", tone: "stale", period: LIVE_PERIODS.penalties };
    }
    return { label: "En direct · Tirs au but", clock: "Tirs au but", tone: "live", period: LIVE_PERIODS.penalties };
  }
  const eff = Number.isFinite(nowMs)
    ? effectiveLiveMinute(live, nowMs, { minMinute })
    : { minute: live.minute, minuteAdded: live.minuteAdded, stale: false };
  const hasMin = Number.isInteger(eff.minute) && eff.minute >= 0;
  const clock = hasMin ? liveMinute(eff.minute, eff.minuteAdded) : "En direct";
  if (eff.stale) {
    return {
      label: hasMin ? `Fil en pause · ${clock}` : "Fil en pause",
      clock,
      tone: "stale",
      period: LIVE_PERIODS[live.period] || null,
    };
  }
  return { label: hasMin ? `En direct · ${clock}` : "En direct", clock, tone: "live", period: LIVE_PERIODS[live.period] || null };
}

/**
 * Compact live state for an Overview (« Vue d'ensemble ») ticker card (`ComingTick`) and `/matchs` rows:
 * `{ tone, showDot, clock, scores, penalties, isOver, suspended }`.
 */
export function liveTickState(live, { isLive = false, kickoffText = "", t = (k) => k, now = null, minMinute = null } = {}) {
  if (!isLive) {
    return { tone: null, showDot: false, clock: kickoffText, scores: null, isOver: false };
  }
  const validScore = (v) => Number.isInteger(v) && v >= 0;
  const hasScores = validScore(live?.score?.home) && validScore(live?.score?.away);
  const scores = hasScores ? [live.score.home, live.score.away] : null;
  const hasPens = validScore(live?.penalties?.home) && validScore(live?.penalties?.away);
  const penField = hasPens ? { penalties: [live.penalties.home, live.penalties.away] } : {};
  if (live?.status === "finished") {
    return { tone: "over", showDot: false, clock: t("common.finished"), scores, ...penField, isOver: true };
  }
  if (live?.status === "abandoned") {
    const reason = live.statusReason;
    const clock =
      reason === "postponed"
        ? t("calendar.postponed")
        : reason === "canceled"
          ? t("calendar.canceled")
          : reason === "awarded"
            ? t("calendar.awarded")
            : t("common.abandoned");
    return { tone: "over", showDot: false, clock, scores, ...penField, isOver: reason === "awarded" && Boolean(scores) };
  }
  if (!liveRunning(live)) {
    return { tone: "live", showDot: true, clock: t("common.live"), scores: null, isOver: false };
  }
  if (live.suspended === true || live.status === "suspended") {
    const hasMin = Number.isInteger(live.minute) && live.minute >= 0;
    return {
      tone: "pause",
      showDot: true,
      clock: hasMin ? liveMinute(live.minute, live.minuteAdded) : t("calendar.suspended"),
      scores,
      ...penField,
      isOver: false,
    };
  }
  if (live.status === "half_time") {
    return { tone: "pause", showDot: true, clock: t("common.halfTime"), scores, ...penField, isOver: false };
  }
  if (live.period === "penalties") {
    const stale = Number.isFinite(now) && isFeedStale(live, now);
    return { tone: stale ? "stale" : "live", showDot: true, clock: t("common.penaltiesShort"), scores, ...penField, isOver: false };
  }
  const eff = Number.isFinite(now)
    ? effectiveLiveMinute(live, now, { minMinute })
    : { minute: live.minute, minuteAdded: live.minuteAdded, stale: false };
  const hasMinute = Number.isInteger(eff.minute) && eff.minute >= 0;
  const clock = hasMinute ? liveMinute(eff.minute, eff.minuteAdded) : t("common.live");
  return { tone: eff.stale ? "stale" : "live", showDot: true, clock, scores, ...penField, isOver: false };
}

const sideOf = (teamId, match) => (teamId === match?.home?.id ? "home" : teamId === match?.away?.id ? "away" : null);
// A first-half event: the feed says so, or it gives no period and the minute is one of the first 45.
const inFirstHalf = (e) => (e.period ? e.period === "first_half" : (e.minute ?? 0) <= 45);
const hasExtraContext = (live, list) =>
  ["extra_time", "penalties"].includes(live?.period) ||
  list.some((e) => e.period === "extra_time" || (e.period == null && (e.minute ?? 0) > 105));
const isExtraEvent = (e, inExtra) =>
  e.period === "extra_time" || (inExtra && e.period == null && (e.minute ?? 0) > 90);
const phaseOf = (e, inExtra) => (inFirstHalf(e) ? 1 : isExtraEvent(e, inExtra) ? 3 : 2);
function rawFeedEvents(live) {
  const list = (live?.events || []).filter((e) => EVENT_LABELS[e.type] && e.period !== "penalties");
  const inExtra = hasExtraContext(live, list);
  list.sort(
    (a, b) =>
      phaseOf(a, inExtra) - phaseOf(b, inExtra) ||
      (a.minute ?? 0) - (b.minute ?? 0) ||
      (a.minuteAdded ?? 0) - (b.minuteAdded ?? 0) ||
      a.seq - b.seq,
  );
  return { list, inExtra };
}

/**
 * The feed's events, oldest first, each with its side, its words and, for a goal that stands,
 * the score it made. `names`: Map of player id → name (the line-ups), for the players the
 * feed only names by id (the passer of a goal, the player a substitute replaces).
 * Shoot-out kicks are left to liveShootout.
 */
export function liveEvents(live, match, names = new Map()) {
  const score = { home: 0, away: 0 };
  return rawFeedEvents(live).list
    .map((e) => {
      const side = sideOf(e.teamId, match);
      const goal = GOALS.has(e.type);
      if (goal && !e.cancelled && side) score[side]++;
      const stripAssist = (value) =>
        typeof value === "string" && e.type === "goal"
          ? cleanLivePlayerName(value.replace(/^\s*assist\s+by(?:\s+|$)/i, ""))
          : cleanLivePlayerName(value);
      const other = stripAssist(e.relatedPlayerName) || (e.relatedPlayer ? cleanLivePlayerName(names.get(e.relatedPlayer)) : null);
      const name = cleanLivePlayerName(e.playerName) || (e.player ? cleanLivePlayerName(names.get(e.player)) : null);
      return {
        seq: e.seq,
        type: e.type,
        side,
        minute: liveMinute(e.minute, e.minuteAdded),
        firstHalf: inFirstHalf(e),
        period: e.period || null,
        label: EVENT_LABELS[e.type],
        name,
        player: e.player || null,
        detail: e.cancelled
          ? "Annulé (VAR)"
          : e.type === "substitution"
            ? other && `à la place de ${other}`
            : e.type === "goal"
              ? other && `Passe de ${other}`
              : e.type === "penalty_goal"
                ? "Penalty"
                : e.type === "own_goal"
                  ? "Contre son camp"
                  : null,
        cancelled: Boolean(e.cancelled),
        goal,
        score: goal && !e.cancelled && side ? `${score.home}–${score.away}` : null,
      };
    });
}

/**
 * The page's feed, newest first: the events with the match's moments between them (kick-off,
 * half-time with its score, extra time, the end). A moment is a row { marker, label, score }.
 */
export function liveFeed(live, match, names) {
  if (!liveRunning(live)) return [];
  const { list: raw, inExtra } = rawFeedEvents(live);
  const events = liveEvents(live, match, names);
  // Pre-kickoff abandoned / canceled feed (null score, null minute, zero events): omit synthetic kickoff row.
  const hasFullScore = Number.isInteger(live.score?.home) && Number.isInteger(live.score?.away);
  const hasAnyScore = Number.isInteger(live.score?.home) || Number.isInteger(live.score?.away);
  const hasAnyMinute = Number.isInteger(live.minute) && live.minute >= 0;
  const abandonedLabel = abandonedStatusInfo(live.statusReason).label;
  if (live.status === "abandoned" && !events.length && !hasAnyScore && !hasAnyMinute) {
    return [{ marker: "abandoned", label: abandonedLabel }];
  }
  const rows = [{ marker: "kickoff", label: "Coup d’envoi" }];
  const finalEvScore = events.filter((e) => e.score).at(-1)?.score || "0–0";
  const eventsMatchScore = !hasFullScore ? false : finalEvScore === `${live.score.home}–${live.score.away}`;
  const tally = (list) => {
    if (!eventsMatchScore) return null;
    const last = list.filter((e) => e.score).at(-1);
    return last ? last.score : "0–0";
  };
  const first = events.filter((e) => e.firstHalf);
  const extra = events.filter((e, i) => !e.firstHalf && isExtraEvent(raw[i], inExtra));
  const regular = events.filter((e, i) => !e.firstHalf && !isExtraEvent(raw[i], inExtra));
  const pastFirstHalf =
    live.status === "half_time" || live.status === "finished" || regular.length > 0 || extra.length > 0 ||
    ["second_half", "extra_time", "penalties"].includes(live.period) || (live.period == null && (live.minute ?? 0) > 45);
  rows.push(...first);
  if (pastFirstHalf) {
    // TL-1: at regulation first-half break, authoritative live.score wins over empty/incomplete events;
    // at extra-time halftime (period === "extra_time" or minute > 60), keep first-half event tally.
    const isRegHalfTime =
      live.status === "half_time" &&
      live.period !== "extra_time" &&
      live.period !== "penalties" &&
      !(Number.isInteger(live.minute) && live.minute > 60);
    const htScore = isRegHalfTime && hasFullScore ? `${live.score.home}–${live.score.away}` : tally(first);
    rows.push(htScore ? { marker: "half_time", label: "Mi-temps", score: htScore } : { marker: "half_time", label: "Mi-temps" });
  }
  rows.push(...regular);
  if (inExtra) {
    const etScore = tally([...first, ...regular]);
    rows.push(etScore ? { marker: "extra_time", label: "Prolongation", score: etScore } : { marker: "extra_time", label: "Prolongation" });
  }
  rows.push(...extra);
  if (live.period === "penalties" || live.penalties || (live.events || []).some((e) => e.period === "penalties")) {
    const penRegScore = hasFullScore ? `${live.score.home}–${live.score.away}` : tally(events);
    rows.push(penRegScore ? { marker: "penalties", label: "Tirs au but", score: penRegScore } : { marker: "penalties", label: "Tirs au but" });
  }
  if (live.status === "finished") {
    // TL-1: omit final score when unavailable rather than fabricating 0–0.
    rows.push(
      hasFullScore
        ? { marker: "full_time", label: "Fin du match", score: `${live.score.home}–${live.score.away}` }
        : { marker: "full_time", label: "Fin du match" },
    );
  }
  if (live.status === "abandoned") rows.push({ marker: "abandoned", label: abandonedLabel });
  return rows.reverse();
}

/** The goals and dismissals of each side, for the scoreboard: { home: [...], away: [...] }, oldest first. */
export function liveScorers(live, match, names) {
  const out = { home: [], away: [] };
  if (!liveRunning(live)) return out;
  for (const e of liveEvents(live, match, names))
    if (e.side && !e.cancelled && (e.goal || e.type === "red_card"))
      out[e.side].push({ seq: e.seq, name: e.name || e.label, minute: e.minute, red: e.type === "red_card", note: e.type === "penalty_goal" ? "pen." : e.type === "own_goal" ? "csc" : null });
  return out;
}

/** The shoot-out, kick by kick: { home: [{seq, name, scored}], away: [...], score: "4–3" }, or null without one. */
export function liveShootout(live, match, names = new Map()) {
  const validScore = (v) => Number.isInteger(v) && v >= 0;
  const hasStatePens = validScore(live?.penalties?.home) && validScore(live?.penalties?.away);
  const kicks = (live?.events || []).filter((e) => e.period === "penalties" && ["penalty_goal", "missed_penalty"].includes(e.type) && !e.cancelled).sort((a, b) => a.seq - b.seq);
  if (!kicks.length && !hasStatePens) return null;
  const out = { home: [], away: [] };
  for (const e of kicks) {
    const side = sideOf(e.teamId, match);
    if (side) out[side].push({ seq: e.seq, name: cleanLivePlayerName(e.playerName) || (e.player ? cleanLivePlayerName(names.get(e.player)) : null), scored: e.type === "penalty_goal" });
  }
  const made = (list) => list.filter((k) => k.scored).length;
  const score = hasStatePens ? `${live.penalties.home}–${live.penalties.away}` : `${made(out.home)}–${made(out.away)}`;
  return { ...out, score };
}

const STATS = [
  ["BallPossesion", "possessionPct", "Possession"],
  ["expected_goals", "xg", "Buts attendus · xG"],
  ["totalShots", "totalShots", "Tirs"],
  ["shotsOnTarget", "shotsOnTarget", "Tirs cadrés"],
  ["ShotsOffTarget", "shotsOffTarget", "Tirs non cadrés"],
  ["blocked_shots", "blockedShots", "Tirs contrés"],
  ["shots_inside_box", "shotsInsideBox", "Tirs dans la surface"],
  ["big_chance", "bigChances", "Grosses occasions"],
  ["keeper_saves", "keeperSaves", "Arrêts"],
  ["corners", "corners", "Corners"],
  ["Offsides", "offsides", "Hors-jeu", true],
  ["passes", "passes", "Passes tentées"],
  ["accurate_passes", "accuratePasses", "Passes réussies"],
  ["fouls", "fouls", "Fautes", true],
  ["yellow_cards", "yellowCards", "Cartons jaunes", true],
  ["red_cards", "redCards", "Cartons rouges", true],
];
/** The feed's team statistics as comparison rows (components/StatRows.jsx), or null until both sides have some. */
export function liveStatRows(live, match) {
  if (!live || live.families?.stats === "core") return null;
  const home = (live.stats || []).find((s) => s.teamId === match?.home?.id);
  const away = (live.stats || []).find((s) => s.teamId === match?.away?.id);
  if (!home || !away) return null;
  const rows = STATS.filter(([, key]) => home[key] != null && away[key] != null).map(([key, field, label, lowerIsBetter]) => ({
    key, label, home: home[field], away: away[field], ...(lowerIsBetter ? { lowerIsBetter: true } : {}),
  }));
  return rows.length ? rows : null;
}

const ATTACK_STAT_KEYS = new Set([
  "expected_goals",
  "totalShots",
  "shotsOnTarget",
  "ShotsOffTarget",
  "blocked_shots",
  "shots_inside_box",
  "big_chance",
]);

/**
 * Split live stat rows into an optional full-width Possession hero row plus two balanced
 * groups (Attack & shots vs Play & discipline) for wide full-width presentation.
 */
export function liveStatGroups(rows) {
  if (!Array.isArray(rows) || !rows.length) return { possession: null, groups: [] };
  let possession = null;
  const attack = [];
  const play = [];
  for (const row of rows) {
    if (row.key === "BallPossesion") possession = row;
    else if (ATTACK_STAT_KEYS.has(row.key)) attack.push(row);
    else play.push(row);
  }
  const groups = [];
  if (attack.length) groups.push({ key: "attack", titleKey: "match.live.statsGroupAttack", rows: attack });
  if (play.length) groups.push({ key: "play", titleKey: "match.live.statsGroupPlay", rows: play });
  return { possession, groups };
}

/**
 * Derived live match insights for the 1/4 companion card beside Win Probability:
 * - probability shift since kick-off & biggest turning-point goal (from `chart`);
 * - derived efficiency ratios (xG/shot, Goals − xG, shot accuracy, pass accuracy, box shot share);
 * - match management (substitutions made, yellow/red cards, tactical formations).
 * Strictly zero fabrication: omits any item whose backing live data is absent.
 */
export function liveInsights(live, match, { chart = null, lineups = null } = {}) {
  if (!live) return null;
  const homeId = match?.home?.id;
  const awayId = match?.away?.id;

  // 1. Probability dynamics (directly complements the 3/4 Win Probability chart beside it).
  let probShift = null;
  let turningPoint = null;
  if (chart?.start && chart?.end) {
    const startH = Math.round(chart.start.home * 100);
    const startA = Math.round(chart.start.away * 100);
    const endH = Math.round(chart.end.home * 100);
    const endA = Math.round(chart.end.away * 100);
    if ([startH, startA, endH, endA].every(Number.isFinite)) {
      probShift = { home: endH - startH, away: endA - startA };
    }
    const swung = (chart.goals || []).filter((g) => Number.isFinite(g.from) && Number.isFinite(g.to));
    if (swung.length) {
      let best = swung[0];
      for (const g of swung) {
        const curDiff = Math.abs(g.to - g.from);
        const bestDiff = Math.abs(best.to - best.from);
        if (curDiff > bestDiff || (curDiff === bestDiff && g.minute >= best.minute)) best = g;
      }
      turningPoint = {
        minute: best.minute,
        side: best.side,
        label: best.label,
        deltaPct: Math.round((best.to - best.from) * 100),
      };
    }
  }

  // 2. Derived efficiency metrics from live team stats (distinct from raw counts in StatRows).
  const homeStats = (live.stats || []).find((s) => s.teamId === homeId) || null;
  const awayStats = (live.stats || []).find((s) => s.teamId === awayId) || null;
  const efficiency = [];
  if (homeStats && awayStats) {
    const fin = (v) => typeof v === "number" && Number.isFinite(v);
    if (fin(homeStats.xg) && fin(awayStats.xg) && fin(homeStats.totalShots) && fin(awayStats.totalShots) && (homeStats.totalShots > 0 || awayStats.totalShots > 0)) {
      efficiency.push({
        key: "xgPerShot",
        labelKey: "match.live.xgPerShot",
        kind: "decimal",
        home: homeStats.totalShots > 0 ? homeStats.xg / homeStats.totalShots : null,
        away: awayStats.totalShots > 0 ? awayStats.xg / awayStats.totalShots : null,
      });
    }
    if (
      fin(homeStats.xg) &&
      fin(awayStats.xg) &&
      Number.isInteger(live.score?.home) &&
      Number.isInteger(live.score?.away)
    ) {
      efficiency.push({
        key: "finishing",
        labelKey: "match.live.finishing",
        kind: "signedDecimal",
        home: live.score.home - homeStats.xg,
        away: live.score.away - awayStats.xg,
      });
    }
    if (
      fin(homeStats.shotsOnTarget) &&
      fin(awayStats.shotsOnTarget) &&
      fin(homeStats.totalShots) &&
      fin(awayStats.totalShots) &&
      (homeStats.totalShots > 0 || awayStats.totalShots > 0)
    ) {
      efficiency.push({
        key: "shotAccuracy",
        labelKey: "match.live.shotAccuracy",
        kind: "percent",
        home: homeStats.totalShots > 0 ? Math.min(100, Math.round((homeStats.shotsOnTarget / homeStats.totalShots) * 100)) : null,
        away: awayStats.totalShots > 0 ? Math.min(100, Math.round((awayStats.shotsOnTarget / awayStats.totalShots) * 100)) : null,
      });
    }
    if (
      fin(homeStats.accuratePasses) &&
      fin(awayStats.accuratePasses) &&
      fin(homeStats.passes) &&
      fin(awayStats.passes) &&
      (homeStats.passes > 0 || awayStats.passes > 0)
    ) {
      efficiency.push({
        key: "passAccuracy",
        labelKey: "match.live.passAccuracy",
        kind: "percent",
        home: homeStats.passes > 0 ? Math.min(100, Math.round((homeStats.accuratePasses / homeStats.passes) * 100)) : null,
        away: awayStats.passes > 0 ? Math.min(100, Math.round((awayStats.accuratePasses / awayStats.passes) * 100)) : null,
      });
    }
    if (
      efficiency.length < 4 &&
      fin(homeStats.shotsInsideBox) &&
      fin(awayStats.shotsInsideBox) &&
      fin(homeStats.totalShots) &&
      fin(awayStats.totalShots) &&
      (homeStats.totalShots > 0 || awayStats.totalShots > 0)
    ) {
      efficiency.push({
        key: "boxShotShare",
        labelKey: "match.live.boxShotShare",
        kind: "percent",
        home: homeStats.totalShots > 0 ? Math.min(100, Math.round((homeStats.shotsInsideBox / homeStats.totalShots) * 100)) : null,
        away: awayStats.totalShots > 0 ? Math.min(100, Math.round((awayStats.shotsInsideBox / awayStats.totalShots) * 100)) : null,
      });
    }
  }

  // 3. Match management: substitutions, cards, tactical formations.
  const subs = { home: 0, away: 0 };
  const eventYellows = { home: 0, away: 0 };
  const eventReds = { home: 0, away: 0 };
  for (const e of live.events || []) {
    if (!e || e.cancelled || e.period === "penalties") continue;
    const side = sideOf(e.teamId, match);
    if (!side) continue;
    if (e.type === "substitution") subs[side] += 1;
    else if (e.type === "yellow_card") eventYellows[side] += 1;
    else if (e.type === "red_card") eventReds[side] += 1;
  }
  const intOr = (v) => (Number.isInteger(v) && v >= 0 ? v : 0);
  const cards = {
    home: {
      yellow: Math.max(intOr(homeStats?.yellowCards), eventYellows.home),
      red: Math.max(intOr(homeStats?.redCards), intOr(live.reds?.home), eventReds.home),
    },
    away: {
      yellow: Math.max(intOr(awayStats?.yellowCards), eventYellows.away),
      red: Math.max(intOr(awayStats?.redCards), intOr(live.reds?.away), eventReds.away),
    },
  };
  const homeFormation = lineups?.home?.formation || match?.home?.formation || null;
  const awayFormation = lineups?.away?.formation || match?.away?.formation || null;
  const formations = homeFormation || awayFormation ? { home: homeFormation, away: awayFormation } : null;

  return {
    probShift,
    turningPoint,
    efficiency: efficiency.slice(0, 4),
    subs,
    cards,
    formations,
  };
}

/**
 * Available match tabs while a live feed runs the page (PL-76): hides post-match tabs that would 404
 * until their core families are collected (`stats` unlocks on `families.stats === "core"`,
 * `overview` and `analyses` unlock on `families.events === "core"` or `match.status === "finished"`).
 */
export function liveMatchViews(live, match, liveView, allViews) {
  const finishedCore = match?.status === "finished";
  const hasStats = finishedCore || live?.families?.stats === "core";
  const hasEvents = finishedCore || live?.families?.events === "core";
  const allowed = new Set(["lineups", "standings", "context"]);
  if (hasStats) allowed.add("stats");
  if (hasEvents) {
    allowed.add("overview");
    allowed.add("analyses");
  }
  // GH #404: once the match is finished or abandoned in the live feed, never label its primary tab "Direct".
  const liveOver = live?.status === "finished" || live?.status === "abandoned";
  const primary =
    liveOver && Array.isArray(liveView)
      ? [liveView[0], hasEvents ? "match.liveFeedTitle" : "match.tab.summary", liveView[2]]
      : liveView;
  return [primary, ...(allViews || []).filter(([key]) => allowed.has(key))];
}

/**
 * Convert live feed events into `lineupView()`'s core-event shape so `Compositions` renders live goals,
 * cards, sub-offs, and `Entrés en jeu` while core `/events` is not yet collected (PL-76).
 */
export function liveEventsToLineupEvents(live) {
  const out = [];
  for (const e of live?.events || []) {
    if (!e || e.cancelled || e.period === "penalties") continue;
    if (e.type === "goal" || e.type === "own_goal" || e.type === "penalty_goal") {
      if (!e.player) continue;
      out.push({
        event_type: "goal",
        is_own_goal: e.type === "own_goal",
        minute: e.minute,
        player: { id: e.player, name: cleanLivePlayerName(e.playerName) },
      });
    } else if (e.type === "yellow_card" || e.type === "red_card") {
      if (!e.player) continue;
      out.push({
        event_type: e.type === "yellow_card" ? "yellowcard" : "redcard",
        minute: e.minute,
        player: { id: e.player, name: cleanLivePlayerName(e.playerName) },
      });
    } else if (e.type === "substitution") {
      const outName = cleanLivePlayerName(e.relatedPlayerName);
      const inName = cleanLivePlayerName(e.playerName);
      out.push({
        event_type: "substitution",
        minute: e.minute,
        // Core /events puts outgoing player in `player` and incoming substitute in `sub_in_player`.
        player: e.relatedPlayer || outName ? { id: e.relatedPlayer || null, name: outName } : null,
        sub_in_player: e.player || inName ? { id: e.player || null, name: inName } : null,
      });
    }
  }
  return out;
}

function compareLiveDocOrder(prev, next) {
  const pGen = Number.isFinite(prev.generation) ? prev.generation : 0;
  const nGen = Number.isFinite(next.generation) ? next.generation : 0;
  if (nGen !== pGen) return nGen - pGen;
  const pRev = Number.isFinite(prev.revision) ? prev.revision : 0;
  const nRev = Number.isFinite(next.revision) ? next.revision : 0;
  return nRev - pRev;
}

/**
 * Resolve one-shot provisional fallback updates against a retained terminal live snapshot.
 * - Missing (`null`) or older documents never overwrite a retained terminal result.
 * - Newer or equal terminal (`finished` / `abandoned`) documents replace the retained result.
 * - Strictly newer non-terminal documents (e.g. play resumed via ingestor `clear_provisional`)
 *   clear the withdrawn provisional finish so the page stops showing a stale final score.
 */
export function resolveProvisionalFallbackDoc(retained, incoming) {
  if (!incoming) return { data: retained ?? null, cleared: false };
  const isTerminal =
    incoming.status === "finished" || incoming.status === "abandoned";
  if (!retained) return { data: isTerminal ? incoming : null, cleared: false };
  const order = compareLiveDocOrder(retained, incoming);
  if (isTerminal) {
    return { data: order >= 0 ? incoming : retained, cleared: false };
  }
  if (order > 0) {
    return { data: null, cleared: true };
  }
  return { data: retained, cleared: false };
}
