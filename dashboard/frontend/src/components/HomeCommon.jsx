import React from "react";
import { parisDay } from "../services/fixtures.js";
import { formatOrdinal, languageMeta } from "../i18n/engine.js";
import { useI18n } from "../i18n/I18nProvider.jsx";

export const ordinal = (n, lang = "fr") => formatOrdinal(n, lang);
export const lastName = (name = "") =>
  String(name).trim().split(/\s+/).at(-1) || name;
const dayFormatters = new Map();
const weekdayFormatters = new Map();
function dayFormatFor(lang = "fr") {
  const locale = languageMeta(lang).locale;
  let fmt = dayFormatters.get(locale);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat(locale, {
      weekday: "short",
      day: "numeric",
      month: "short",
      timeZone: "UTC",
    });
    dayFormatters.set(locale, fmt);
  }
  return fmt;
}
function weekdayFormatFor(lang = "fr") {
  const locale = languageMeta(lang).locale;
  let fmt = weekdayFormatters.get(locale);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat(locale, {
      weekday: "long",
      timeZone: "UTC",
    });
    weekdayFormatters.set(locale, fmt);
  }
  return fmt;
}
export const shortDay = (day, lang = "fr") =>
  day ? dayFormatFor(lang).format(new Date(day.slice(0, 10) + "T12:00:00Z")) : "";
/** "Aujourd’hui", "Demain" or the weekday of a kickoff, in Paris time. */
export function relativeDay(time, now, lang = "fr", t) {
  const day = parisDay(time),
    today = parisDay(now),
    tomorrow = parisDay(now + 864e5);
  if (day === today) return t ? t("common.today") : "Aujourd’hui";
  if (day === tomorrow) return t ? t("common.tomorrow") : "Demain";
  return weekdayFormatFor(lang).format(new Date(day + "T12:00:00Z"));
}
export function countdown(time, now, t) {
  const hours = Math.round((time - now) / 36e5);
  if (hours < 1) return t ? t("common.soon") : "Bientôt";
  if (hours < 36) return t ? t("common.inHours", { hours }) : `Dans ${hours} h`;
  const days = Math.round(hours / 24);
  return t ? t("common.inDays", { days }) : `Dans ${days} j`;
}
export function FormDots({ form = [], label }) {
  const { t } = useI18n();
  if (!form.length) return null;
  const words = { W: t("common.win"), D: t("common.draw"), L: t("common.loss") };
  return (
    <span
      className="home-form"
      aria-label={`${label || t("common.form")} : ${form.map((r) => words[r]).join(", ")}`}
    >
      {form.map((r, i) => (
        <i key={i} className={`home-form-${r}`} />
      ))}
    </span>
  );
}
export function Kicker({ children, tone = "" }) {
  return (
    <span className={`home-kicker${tone ? " home-kicker-" + tone : ""}`}>
      {children}
    </span>
  );
}
export function matchHref(f, match) {
  return f.href("/matchs/", {
    tab: "results",
    id: match.id,
    competition: match.leagueId || match.league?.id || "",
    sourceSeason: match.season || "",
  });
}
export function fixtureHref(f, fixture) {
  return f.href("/matchs/", {
    id: fixture.id,
    competition: fixture.league?.id || "",
    sourceSeason: fixture.season || "",
    from: "upcoming",
    tab: "upcoming",
  });
}
/** Tooltip placed in percent of its positioned parent, flipped near the edges. */
export function ChartTip({ x, y, children }) {
  if (x == null) return null;
  const side = x > 65 ? " is-left" : x < 35 ? " is-right" : "";
  return (
    <span
      className={`home-tip${side}${y < 30 ? " is-below" : ""}`}
      style={{ left: `${x}%`, top: `${y}%` }}
      role="status"
    >
      {children}
    </span>
  );
}
/** Opens the performance card of a player in a given match when it is loaded. */
export function openPerformance(f, matchId, playerId) {
  const id = `${matchId}:${playerId}`;
  if (playerId && (f.compactPerformanceAvailable || f.byAppearance.has(id)))
    f.setPlayer(id);
}
