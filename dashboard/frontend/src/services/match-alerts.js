/**
 * Pre-game calendar reminder (.ics) preferences, RFC 5545 multi-VALARM export,
 * and local model verdict feedback persistence.
 */

const ALERTS_KEY = "vega.match-alerts.v1";
const FEEDBACK_KEY = "vega.preview-feedback.v1";

export const DEFAULT_ALERT_PREFS = Object.freeze({
  added: false,
  lineups: true,
  kickoff: true,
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
  return saved
    ? {
        added: Boolean(saved.added),
        lineups: saved.lineups !== false,
        kickoff: saved.kickoff !== false,
      }
    : { ...DEFAULT_ALERT_PREFS };
}

export function saveMatchAlert(matchId, prefs) {
  if (!matchId) return { ...DEFAULT_ALERT_PREFS };
  const all = readStore(ALERTS_KEY);
  const next = {
    added: Boolean(prefs.added),
    lineups: Boolean(prefs.lineups),
    kickoff: Boolean(prefs.kickoff),
  };
  if (!next.added) {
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

function formatIcsDate(date) {
  return (
    date.getUTCFullYear() +
    pad2(date.getUTCMonth() + 1) +
    pad2(date.getUTCDate())
  );
}

function parseIsoDateOnly(value) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value || "").trim());
  if (!m) return null;
  const y = Number(m[1]);
  const mo = Number(m[2]);
  const d = Number(m[3]);
  const dt = new Date(Date.UTC(y, mo - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return null;
  return dt;
}

/** True only when the fixture has a confirmed kickoff timestamp (not a date-only placeholder). */
export function hasConfirmedKickoff(match) {
  const raw = match?.timeUtc || match?.time_utc || "";
  return typeof raw === "string" && /T\d{2}:\d{2}/.test(raw) && Number.isFinite(Date.parse(raw));
}

function escapeIcsText(value) {
  return String(value || "")
    .replace(/\\/g, "\\\\")
    .replace(/\r?\n/g, "\\n")
    .replace(/;/g, "\\;")
    .replace(/,/g, "\\,");
}

/**
 * Build a valid RFC 5545 .ics calendar payload.
 * - Confirmed kickoff (`timeUtc` with clock time): timed VEVENT + selectable VALARM reminders.
 * - Date-only fixture (`date` without confirmed kickoff): all-day VALUE=DATE VEVENT with zero
 *   kickoff-relative VALARMs (never substitutes an invented kickoff hour).
 * Returns null if the match has neither a valid kickoff timestamp nor a valid YYYY-MM-DD date.
 */
export function buildMatchIcs(
  match,
  { alarms = null, alarmLabel = "Compositions officielles (H-1)", description = "" } = {},
) {
  const confirmed = hasConfirmedKickoff(match);
  const home = match?.home?.name || "Home";
  const away = match?.away?.name || "Away";
  const summary = `${home} – ${away}`;
  const location = match?.venue?.name || match?.stadium || "";

  let dtStamp;
  let dtStartLine;
  let dtEndLine;
  let uidFallback;
  let alarmLines = [];

  if (confirmed) {
    const startMs = Date.parse(match.timeUtc || match.time_utc);
    const start = new Date(startMs);
    const end = new Date(startMs + 2 * 60 * 60 * 1000);
    dtStamp = formatIcsUtc(start);
    dtStartLine = `DTSTART:${formatIcsUtc(start)}`;
    dtEndLine = `DTEND:${formatIcsUtc(end)}`;
    uidFallback = startMs;

    const resolvedAlarms = Array.isArray(alarms)
      ? alarms.filter((a) => Number.isFinite(a?.minutesBefore) && a.minutesBefore > 0)
      : [{ minutesBefore: 60, label: alarmLabel }];

    alarmLines = resolvedAlarms.flatMap((a) => [
      "BEGIN:VALARM",
      `TRIGGER:-PT${Math.round(a.minutesBefore)}M`,
      "ACTION:DISPLAY",
      `DESCRIPTION:${escapeIcsText(`${summary} · ${a.label}`)}`,
      "END:VALARM",
    ]);
  } else {
    const dayStart = parseIsoDateOnly(match?.date);
    if (!dayStart) return null;
    const dayEnd = new Date(dayStart.getTime() + 24 * 60 * 60 * 1000);
    dtStamp = `${formatIcsDate(dayStart)}T000000Z`;
    dtStartLine = `DTSTART;VALUE=DATE:${formatIcsDate(dayStart)}`;
    dtEndLine = `DTEND;VALUE=DATE:${formatIcsDate(dayEnd)}`;
    uidFallback = formatIcsDate(dayStart);
  }

  const uid = `${match?.id || uidFallback}@vega-sport.app`;

  const lines = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//Vega Sport//Match Reminder//FR",
    "CALSCALE:GREGORIAN",
    "METHOD:PUBLISH",
    "BEGIN:VEVENT",
    `UID:${escapeIcsText(uid)}`,
    `DTSTAMP:${dtStamp}`,
    dtStartLine,
    dtEndLine,
    `SUMMARY:${escapeIcsText(summary)}`,
    ...(location ? [`LOCATION:${escapeIcsText(location)}`] : []),
    ...(description ? [`DESCRIPTION:${escapeIcsText(description)}`] : []),
    ...alarmLines,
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
