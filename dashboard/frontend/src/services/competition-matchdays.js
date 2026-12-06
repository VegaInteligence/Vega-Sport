import { activeLocale } from "../i18n/engine.js";

function instant(match) {
  const value = match.time_utc || match.timeUtc || match.date;
  if (!value) return null;
  const time = Date.parse(value);
  return Number.isFinite(time) ? time : null;
}

export function roundLabel(name, playoff = false) {
  const value = String(name).trim();
  const numeric = /^\d+$/.test(value);
  const known = {
    qualifying: "Qualifications",
    "1/16": "Seizièmes de finale",
    "1/8": "Huitièmes de finale",
    "1/4": "Quarts de finale",
    "1/2": "Demi-finales",
    final: "Finale",
    bronze: "Match pour la 3ᵉ place",
  };
  const stage = /^League Stage - Round (\d+)$/i.exec(value);
  const ordinal = (number) =>
    Number(number) === 1 ? "1ʳᵉ" : `${Number(number)}ᵉ`;
  const label = numeric
    ? `${ordinal(value)} journée`
    : known[value.toLowerCase()] ||
      (stage ? `Phase de ligue · ${ordinal(stage[1])} journée` : value);
  return playoff ? `Play-offs · ${label}` : label;
}

export function matchdayGroups(matches, rounds) {
  const grouped = new Map();
  for (const match of matches || []) {
    const round =
      rounds?.[match.id] ||
      (match.round_name != null && String(match.round_name).trim()
        ? { name: String(match.round_name).trim(), playoff: match.has_playoff === true }
        : null);
    const raw = round?.name != null ? String(round.name).trim() : "";
    // The base names a league phase's round « 3 » or « League Stage - Round 3 »: one round,
    // named by its number, labelled as the league phase when one of its rows says so (§ 64).
    const stage = /^League Stage - Round (\d+)$/i.exec(raw);
    const name = stage ? String(Number(stage[1])) : raw;
    const key = name
      ? `${round.playoff ? "playoff" : "regular"}:${name}`
      : "unknown";
    if (!grouped.has(key))
      grouped.set(key, {
        key,
        name,
        playoff: Boolean(round?.playoff),
        label: name
          ? roundLabel(raw, round.playoff)
          : "Journée non renseignée",
        matches: [],
      });
    const group = grouped.get(key);
    if (stage) group.label = roundLabel(raw, round.playoff);
    group.matches.push(match);
  }
  const groups = [...grouped.values()];
  for (const group of groups) {
    group.matches.sort(
      (a, b) => (instant(a) ?? Infinity) - (instant(b) ?? Infinity),
    );
    group.firstTime =
      group.matches.map(instant).find((time) => time != null) ?? Infinity;
  }
  groups.sort((a, b) => {
    if (a.key === "unknown" || b.key === "unknown")
      return a.key === "unknown" ? 1 : -1;
    if (a.playoff === b.playoff && /^\d+$/.test(a.name) && /^\d+$/.test(b.name))
      return Number(a.name) - Number(b.name);
    return a.firstTime - b.firstTime || a.label.localeCompare(b.label, "fr");
  });
  return groups;
}

export function defaultMatchday(
  groups,
  preferred = "finished",
  now = Date.now(),
) {
  if (preferred === "not_started") {
    let next = null;
    let nearest = Infinity;
    for (const group of groups) {
      for (const match of group.matches) {
        const time = instant(match);
        if (
          (match.status === "not_started" || match.finished === false) &&
          time != null &&
          time >= now &&
          time < nearest
        ) {
          nearest = time;
          next = group.key;
        }
      }
    }
    if (next) return next;
  }
  const known = groups.filter((group) => group.key !== "unknown");
  let selected = null;
  let latest = -Infinity;
  for (const group of known) {
    for (const match of group.matches) {
      if (
        (match.status === "finished" || match.finished === true) &&
        instant(match) != null &&
        instant(match) > latest
      ) {
        latest = instant(match);
        selected = group.key;
      }
    }
  }
  // GH #409: guard against a sparse future advance round (e.g. LaLiga J23 played early in Dec while rest is in Feb)
  // hijacking the default schedule away from an actively in-progress earlier matchday (e.g. J15).
  const DAY_MS = 86_400_000;
  const pickedGroup = selected ? known.find((g) => g.key === selected) : null;
  if (pickedGroup && !pickedGroup.playoff && /^\d+$/.test(pickedGroup.name || "")) {
    const pickedPlayed = pickedGroup.matches.filter(isPlayed).length;
    const pickedRemaining = pickedGroup.matches.filter((m) => !isPlayed(m));
    const earliestRemaining = pickedRemaining
      .map(instant)
      .filter((t) => t != null)
      .reduce((min, t) => (t < min ? t : min), Infinity);
    const sparseAdvance =
      pickedRemaining.length > 0 &&
      pickedPlayed * 2 < pickedGroup.matches.length &&
      earliestRemaining > now + 21 * DAY_MS;
    if (sparseAdvance) {
      const isOpenFixture = (m) =>
        m.status === "not_started" ||
        m.status === "in_play" ||
        (m.status == null && m.finished === false);
      let activeKey = null;
      let activeLatest = -Infinity;
      let fallbackKey = null;
      let fallbackLatest = -Infinity;
      for (const group of known) {
        if (group.key === pickedGroup.key || group.playoff || !/^\d+$/.test(group.name || "")) continue;
        if (Number(group.name) >= Number(pickedGroup.name)) continue;
        const finTimes = group.matches.filter(isPlayed).map(instant).filter((t) => t != null);
        if (!finTimes.length) continue;
        const maxFin = Math.max(...finTimes);
        if (maxFin > fallbackLatest) {
          fallbackLatest = maxFin;
          fallbackKey = group.key;
        }
        const nearOpen = group.matches.some((m) => {
          if (!isOpenFixture(m)) return false;
          const t = instant(m);
          return t != null && Math.abs(t - now) <= 14 * DAY_MS;
        });
        if (nearOpen && maxFin > activeLatest) {
          activeLatest = maxFin;
          activeKey = group.key;
        }
      }
      if (activeKey || fallbackKey) return activeKey || fallbackKey;
    }
  }
  return selected || known[0]?.key || groups[0]?.key || null;
}

export function nearestUntried(matches, tried, now = Date.now(), limit = 24) {
  return (matches || [])
    .filter((match) => match.id && !tried.has(match.id))
    .map((match, order) => ({
      match,
      order,
      distance: Math.abs((instant(match) ?? Infinity) - now),
    }))
    .sort((a, b) => a.distance - b.distance || a.order - b.order)
    .slice(0, limit)
    .map(({ match }) => match);
}

const isPlayed = (match) => match.status === "finished" || match.finished === true;
const teamKey = (team) => team?.id || team?.name || null;
/**
 * The API names the round of played matches only. When no named matchday is still to
 * play, the next one is read from the earliest unnamed fixtures to come: each club once, at
 * most as many matches as a named matchday holds. It becomes « Prochaine journée », just
 * before the unnamed rest (« Journée non renseignée »), which stays last.
 */
export function withNextMatchday(groups, now = Date.now()) {
  const unknown = groups.find((group) => group.key === "unknown");
  const named = groups.filter((group) => group.key !== "unknown");
  const size = Math.max(0, ...named.filter((group) => !group.playoff).map((group) => group.matches.length));
  if (!unknown || size < 2) return groups;
  const namedToCome = named.some((group) =>
    group.matches.some((match) => !isPlayed(match) && (instant(match) ?? -Infinity) >= now),
  );
  if (namedToCome) return groups;
  const taken = [], teams = new Set();
  for (const match of unknown.matches) {
    const time = instant(match);
    if (isPlayed(match) || time == null || time < now - 12 * 3600000) continue;
    const sides = [teamKey(match.home_team || match.home), teamKey(match.away_team || match.away)];
    if (sides.some((side) => !side || teams.has(side))) break;
    sides.forEach((side) => teams.add(side));
    taken.push(match);
    if (taken.length >= size) break;
  }
  if (!taken.length) return groups;
  const rest = unknown.matches.filter((match) => !taken.includes(match));
  const next = {
    key: "next",
    name: "",
    playoff: false,
    label: "Prochaine journée",
    matches: taken,
    firstTime: instant(taken[0]) ?? Infinity,
  };
  return [...named, next, ...(rest.length ? [{ ...unknown, matches: rest }] : [])];
}

const WEEK_DAY_MS = 86_400_000;
const MIDNIGHT_UTC_RE = /T00:00(:00(\.0+)?)?Z$/;

function weekStartInfo(match, unsetMidnightTimes = null) {
  const rawExplicit = match.time_utc || match.timeUtc;
  const isUnsetMidnight =
    Boolean(rawExplicit) &&
    unsetMidnightTimes != null &&
    unsetMidnightTimes.has(rawExplicit);
  let ms = NaN;
  if (rawExplicit && !isUnsetMidnight) {
    ms = Date.parse(rawExplicit);
  }
  if (!Number.isFinite(ms)) {
    const rawDate =
      match.date != null && String(match.date).trim()
        ? String(match.date).trim()
        : isUnsetMidnight
          ? String(rawExplicit).slice(0, 10)
          : "";
    if (!rawDate) return null;
    ms = /^\d{4}-\d{2}-\d{2}$/.test(rawDate)
      ? Date.parse(`${rawDate}T12:00:00Z`)
      : Date.parse(rawDate);
  }
  if (!Number.isFinite(ms)) return null;
  const d = new Date(ms);
  // Competition weeks run Tuesday 12:00 UTC -> next Tuesday 12:00 UTC (matching backend/vega/rounds.py:week_key).
  let start = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate(), 12, 0, 0);
  const daysSinceTuesday = (d.getUTCDay() - 2 + 7) % 7;
  start -= daysSinceTuesday * WEEK_DAY_MS;
  if (start > ms) start -= 7 * WEEK_DAY_MS;
  const s = new Date(start);
  const y = String(s.getUTCFullYear()).padStart(4, "0");
  const m = String(s.getUTCMonth() + 1).padStart(2, "0");
  const day = String(s.getUTCDate()).padStart(2, "0");
  return { iso: `${y}-${m}-${day}`, label: `Semaine du ${day}/${m}/${y}` };
}

/**
 * Competitions whose provider publishes no round names at all (MLS, Allsvenskan,
 * Women's Super League, domestic cups, etc.) would otherwise land in a single
 * « Journée non renseignée » bucket. Partition their dated matches into weekly
 * matchweeks (Tuesday 12:00 UTC cut) while preserving mixed-round competitions
 * and undated matches verbatim.
 */
export function withWeeklyMatchdays(groups) {
  if (!Array.isArray(groups) || groups.length !== 1 || groups[0].key !== "unknown") {
    return groups;
  }
  const unknown = groups[0];
  const matches = unknown.matches || [];
  // Mirror match-nav.js:withoutUnsetTimes() so Competition and Match pages place
  // unset-time fixtures (5+ fixtures sharing midnight UTC) into the exact same week.
  const midnightCounts = new Map();
  for (const match of matches) {
    const raw = match.time_utc || match.timeUtc;
    if (raw && MIDNIGHT_UTC_RE.test(raw)) {
      midnightCounts.set(raw, (midnightCounts.get(raw) || 0) + 1);
    }
  }
  const unsetMidnightTimes = new Set();
  for (const [ts, count] of midnightCounts) {
    if (count >= 5) unsetMidnightTimes.add(ts);
  }
  const byWeek = new Map();
  const undated = [];
  for (const match of matches) {
    const week = weekStartInfo(match, unsetMidnightTimes);
    if (!week) {
      undated.push(match);
      continue;
    }
    const key = `week:${week.iso}`;
    if (!byWeek.has(key)) {
      byWeek.set(key, {
        key,
        name: week.iso,
        playoff: false,
        weekly: true,
        label: week.label,
        matches: [],
      });
    }
    byWeek.get(key).matches.push(match);
  }
  if (!byWeek.size) return groups;
  const out = [...byWeek.values()].sort((a, b) => a.name.localeCompare(b.name));
  for (const group of out) {
    group.matches.sort(
      (a, b) => (instant(a) ?? Infinity) - (instant(b) ?? Infinity),
    );
    group.firstTime =
      group.matches.map(instant).find((time) => time != null) ?? Infinity;
  }
  if (undated.length) {
    out.push({
      ...unknown,
      matches: undated,
      firstTime: Infinity,
    });
  }
  return out;
}

const parisDayFormats = new Map();
const parisParts = (time) => {
  const loc = activeLocale();
  let fmt = parisDayFormats.get(loc);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat(loc, { timeZone: "Europe/Paris", day: "numeric", month: "short" });
    parisDayFormats.set(loc, fmt);
  }
  const parts = Object.fromEntries(fmt.formatToParts(new Date(time)).map((p) => [p.type, p.value]));
  return { day: parts.day, month: parts.month };
};

/** A matchday's line under its title (§ 83): its days in Paris, « 20 – 22 nov. », then « 9 matchs joués »,
 *  « 3 joués sur 9 » or « 9 matchs à venir ». */
export function matchdaySummary(group) {
  const matches = group?.matches || [];
  if (!matches.length) return "";
  const times = matches.map(instant).filter((time) => time != null);
  let days = "";
  if (times.length) {
    const first = parisParts(Math.min(...times));
    const last = parisParts(Math.max(...times));
    days =
      first.day === last.day && first.month === last.month
        ? `${first.day} ${first.month}`
        : first.month === last.month
          ? `${first.day} – ${last.day} ${last.month}`
          : `${first.day} ${first.month} – ${last.day} ${last.month}`;
  }
  const n = matches.length;
  const played = matches.filter(isPlayed).length;
  const state =
    played === n
      ? `${n} ${n > 1 ? "matchs joués" : "match joué"}`
      : played
        ? `${played} ${played > 1 ? "joués" : "joué"} sur ${n}`
        : `${n} ${n > 1 ? "matchs à venir" : "match à venir"}`;
  return days ? `${days} · ${state}` : state;
}
