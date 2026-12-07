/**
 * Pre-game match alert preferences, model verdict feedback persistence, and RFC 5545 .ics export.
 */

const ALERTS_KEY = "vega.match-alerts.v1";
const FEEDBACK_KEY = "vega.preview-feedback.v1";

export const DEFAULT_ALERT_PREFS = Object.freeze({
  active: false,
  lineups: true,
  kickoff: true,
  goals: false,
  final: false,
});

function readStore(key) {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(key);
    const parsed = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function writeStore(key, obj) {
  if (typeof window === "undefined") return;
  try {
    // Bound stored entries so localStorage stays compact across seasons.
    const entries = Object.entries(obj).slice(-120);
    window.localStorage.setItem(key, JSON.stringify(Object.fromEntries(entries)));
  } catch {
    // Storage quota or private browsing mode: ignore gracefully.
  }
}

export function loadMatchAlert(matchId) {
  if (!matchId) return { ...DEFAULT_ALERT_PREFS };
  const all = readStore(ALERTS_KEY);
  const saved = all[matchId];
  return saved ? { ...DEFAULT_ALERT_PREFS, ...saved } : { ...DEFAULT_ALERT_PREFS };
}

export function saveMatchAlert(matchId, prefs) {
  if (!matchId) return;
  const all = readStore(ALERTS_KEY);
  const next = { ...DEFAULT_ALERT_PREFS, ...prefs };
  next.active = Boolean(next.lineups || next.kickoff || next.goals || next.final);
  if (!next.active) {
    delete all[matchId];
  } else {
    all[matchId] = next;
  }
  writeStore(ALERTS_KEY, all);
  return next;
}

export function loadVerdictFeedback(matchId) {
  if (!matchId) return null;
  const val = readStore(FEEDBACK_KEY)[matchId];
  return val === "up" || val === "down" ? val : null;
}

export function saveVerdictFeedback(matchId, vote) {
  if (!matchId) return null;
  const all = readStore(FEEDBACK_KEY);
  if (vote !== "up" && vote !== "down") {
    delete all[matchId];
    writeStore(FEEDBACK_KEY, all);
    return null;
  }
  all[matchId] = vote;
  writeStore(FEEDBACK_KEY, all);
  return vote;
}

function pad2(n) {
  return String(n).padStart(2, "0");
}

function formatIcsUtc(date) {
  return (
    date.getUTCFullYear() +
    pad2(date.getUTCMonth() + 1) +
    pad2(date.getUTCDate()) +
    "T" +
    pad2(date.getUTCHours()) +
    pad2(date.getUTCMinutes()) +
    pad2(date.getUTCSeconds()) +
    "Z"
  );
}

function escapeIcsText(value) {
  return String(value || "")
    .replace(/\\/g, "\\\\")
    .replace(/\r?\n/g, "\\n")
    .replace(/;/g, "\\;")
    .replace(/,/g, "\\,");
}

/**
 * Build a valid RFC 5545 .ics calendar payload with a 60-minute reminder alarm for a match.
 * Returns null if the match has no valid kickoff timestamp.
 */
export function buildMatchIcs(match, { alarmLabel = "Compositions officielles (H-1)", description = "" } = {}) {
  const rawTime = match?.timeUtc || (match?.date ? `${match.date}T12:00:00Z` : null);
  const startMs = Date.parse(rawTime || "");
  if (!Number.isFinite(startMs)) return null;
  const start = new Date(startMs);
  const end = new Date(startMs + 2 * 60 * 60 * 1000);
  const home = match?.home?.name || "Home";
  const away = match?.away?.name || "Away";
  const summary = `${home} – ${away}`;
  const location = match?.venue?.name || match?.stadium || "";
  const uid = `${match?.id || startMs}@vega-sport.app`;

  const lines = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//Vega Sport//Match Alert//FR",
    "CALSCALE:GREGORIAN",
    "METHOD:PUBLISH",
    "BEGIN:VEVENT",
    `UID:${escapeIcsText(uid)}`,
    `DTSTAMP:${formatIcsUtc(start)}`,
    `DTSTART:${formatIcsUtc(start)}`,
    `DTEND:${formatIcsUtc(end)}`,
    `SUMMARY:${escapeIcsText(summary)}`,
    ...(location ? [`LOCATION:${escapeIcsText(location)}`] : []),
    ...(description ? [`DESCRIPTION:${escapeIcsText(description)}`] : []),
    "BEGIN:VALARM",
    "TRIGGER:-PT60M",
    "ACTION:DISPLAY",
    `DESCRIPTION:${escapeIcsText(`${summary} · ${alarmLabel}`)}`,
    "END:VALARM",
    "END:VEVENT",
    "END:VCALENDAR",
  ];
  return lines.join("\r\n") + "\r\n";
}

/** Trigger browser download of the match .ics calendar file. */
export function downloadMatchIcs(match, options = {}) {
  if (typeof window === "undefined" || typeof document === "undefined") return false;
  const ics = buildMatchIcs(match, options);
  if (!ics) return false;
  const blob = new Blob([ics], { type: "text/calendar;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  const slug = `${match?.home?.name || "home"}-${match?.away?.name || "away"}`
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");
  a.href = url;
  a.download = `vega-${slug || match?.id || "match"}.ics`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return true;
}
