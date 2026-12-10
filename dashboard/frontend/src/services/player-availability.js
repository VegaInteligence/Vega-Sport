/**
 * A player's injuries (/api/players/{id}/injuries) and his Vega score season by season
 * (/api/rankings/power/history): the career tab's injuries and index, and the rail's
 * availability. A player without any has none (HTTP 404 or an empty list: null).
 */
import { useResource, json } from "./resources.js";
import { absenceLabel } from "./injury-labels.js";

const missing = (error) =>
  error?.status === 404 || /\bHTTP 404\b/.test(error?.message || "") ? null : Promise.reject(error);
const DAY = 86400000;
const parse = (iso) => Date.parse(`${iso}T00:00:00Z`);

/** The injuries' read: its key and loader, shared by the hook and the page's first reads (player-prefetch.js); its
 * request ends with its last holder (the cache's signal: GH129-j). */
export const playerInjuriesResource = (id) => [
  `player-injuries:${id || "none"}`,
  ({ signal } = {}) => json(`/api/players/${id}/injuries`, { signal }).then((body) => body?.data?.injuries || []).catch(missing),
];

export function usePlayerInjuries(id) {
  return useResource(...playerInjuriesResource(id), Boolean(id));
}

export function usePowerHistory(id) {
  return useResource(
    `power-history:${id || "none"}`,
    () =>
      json("/api/rankings/level/history?" + new URLSearchParams({ player: id }))
        .then((body) => body?.seasons || null)
        .catch((error) =>
          error?.status === 404 || /\bHTTP 404\b/.test(error?.message || "")
            ? json("/api/rankings/power/history?" + new URLSearchParams({ player: id }))
                .then((body) => body?.seasons || null)
                .catch(missing)
            : Promise.reject(error),
        ),
    Boolean(id),
  );
}

/** « 2025/26 » for the season that starts in 2025. */
export const shortSeason = (year) => `${year}/${String((year + 1) % 100).padStart(2, "0")}`;

/** The injuries as the timeline draws them: an injury still running ends today. `type` is « injury », « suspension »
 * or « unknown » (an episode the source did not class: never drawn nor named as an injury); `missed` stays null when
 * the matches missed are not known. */
export function injuryRows(injuries, today = new Date()) {
  const now = today.toISOString().slice(0, 10);
  return (injuries || []).filter((i) => i.start).map((i) => {
    const end = i.end && i.end <= now ? i.end : now;
    const year = Number.isInteger(i.season) ? i.season : Number(i.start.slice(0, 4)) - (Number(i.start.slice(5, 7)) < 7 ? 1 : 0);
    return { season: shortSeason(year), start: i.start, end, ongoing: !i.end || i.end > now, label: absenceLabel(i.label, i.kind),
      type: i.kind === "suspension" ? "suspension" : i.kind === "injury" || i.kind === "illness" ? "injury" : "unknown",
      missed: Number.isFinite(i.matchesMissed) ? i.matchesMissed : null,
      days: Math.round((parse(end) - parse(i.start)) / DAY) + 1 };
  });
}

/** The rail's availability: absences and weeks out over the last twelve months, and the
 * days of an absence still running (null when he is available). `missed` is null when one of the
 * months' absences has its matches missed unknown. */
export function availability(rows, today = new Date()) {
  const since = new Date(today.getTime() - 365 * DAY).toISOString().slice(0, 10);
  const now = today.toISOString().slice(0, 10);
  const recent = rows.filter((r) => r.end >= since);
  // Merge overlapping/adjacent clipped intervals so concurrent absences never double-count days.
  const intervals = recent
    .map((r) => ({
      start: parse(r.start < since ? since : r.start),
      end: parse(r.end > now ? now : r.end),
    }))
    .filter((iv) => Number.isFinite(iv.start) && Number.isFinite(iv.end) && iv.end >= iv.start)
    .sort((a, b) => a.start - b.start || a.end - b.end);
  const merged = [];
  for (const iv of intervals) {
    const prev = merged.at(-1);
    if (!prev || iv.start > prev.end + DAY) merged.push({ ...iv });
    else if (iv.end > prev.end) prev.end = iv.end;
  }
  const days = merged.reduce((total, iv) => total + Math.round((iv.end - iv.start) / DAY) + 1, 0);
  const running = rows.find((r) => r.ongoing);
  return { count: recent.length, weeks: Math.round(days / 7), current: running ? running.days : null, missed: missedTotal(recent) };
}

/** The matches missed over these absences; null when one of them is not known. */
export function missedTotal(rows) {
  return rows.some((r) => r.missed == null) ? null : rows.reduce((t, r) => t + r.missed, 0);
}
