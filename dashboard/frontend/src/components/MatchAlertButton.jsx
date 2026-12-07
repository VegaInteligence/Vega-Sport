"use client";
import React, { useEffect, useId, useRef, useState } from "react";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatClock, formatShortDate } from "../i18n/details-client.js";
import {
  DEFAULT_ALERT_PREFS,
  downloadMatchIcs,
  hasConfirmedKickoff,
  loadMatchAlert,
  saveMatchAlert,
} from "../services/match-alerts.js";
import s from "./MatchAlertButton.module.css";

/**
 * Pre-game "☆ M'alerter" calendar reminder popover in MatchNav:
 * Every toggle directly configures a real RFC 5545 VALARM inside the downloaded .ics file
 * (Apple Calendar, Google Calendar, Outlook). No undeliverable push toggles are shown.
 */
export default function MatchAlertButton({ match }) {
  const { td, locale } = useI18n();
  const popId = useId();
  const wrapRef = useRef(null);
  const [open, setOpen] = useState(false);
  const [prefs, setPrefs] = useState(DEFAULT_ALERT_PREFS);
  const [feedback, setFeedback] = useState(null);

  useEffect(() => {
    setPrefs(loadMatchAlert(match?.id));
    setFeedback(null);
  }, [match?.id]);

  useEffect(() => {
    if (!open) return undefined;
    const onPointer = (event) => {
      if (wrapRef.current && !wrapRef.current.contains(event.target)) setOpen(false);
    };
    const onKey = (event) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const timedKickoff = hasConfirmedKickoff(match);
  const hasDate = /^\d{4}-\d{2}-\d{2}$/.test(String(match?.date || "").trim());
  if (!match?.id || (!timedKickoff && !hasDate)) return null;

  const homeName = match.home?.name || "";
  const awayName = match.away?.name || "";
  const kickoffDay = match.date ? formatShortDate(match.date, locale) : "";
  const kickoffClock = timedKickoff ? formatClock(match.timeUtc || match.time_utc, locale) : "";
  const kickoffLabel = [kickoffDay, kickoffClock].filter(Boolean).join(" · ");

  const toggle = (key) => {
    setPrefs((prev) => ({ ...prev, [key]: !prev[key] }));
    setFeedback(null);
  };

  const handleAddToCalendar = () => {
    const alarms = [];
    if (timedKickoff) {
      if (prefs.lineups) alarms.push({ minutesBefore: 60, label: td("match.preview.alertLineups") });
      if (prefs.kickoff) alarms.push({ minutesBefore: 15, label: td("match.preview.alertKickoff") });
    }
    const ok = downloadMatchIcs(match, {
      alarms,
      description: `${homeName} – ${awayName}${match.league ? ` (${match.league})` : ""}`,
    });
    if (!ok) return;
    const saved = saveMatchAlert(match.id, { ...prefs, added: true });
    setPrefs(saved);
    setFeedback(
      timedKickoff ? td("match.preview.alertIcsReady") : td("match.preview.alertIcsDateOnlyReady"),
    );
  };

  const handleClear = () => {
    const cleared = saveMatchAlert(match.id, { ...prefs, added: false });
    setPrefs(cleared);
    setFeedback(td("match.preview.alertDisabled"));
  };

  const rows = [
    ["lineups", td("match.preview.alertLineups"), td("match.preview.alertLineupsSub")],
    ["kickoff", td("match.preview.alertKickoff"), kickoffLabel ? `${kickoffLabel} · −15 min` : td("match.preview.alertKickoffSub")],
  ];

  return (
    <div ref={wrapRef} className={s.wrap}>
      <button
        type="button"
        className={`button button-secondary ${s.trigger}${prefs.added ? ` ${s.active}` : ""}`}
        aria-expanded={open}
        aria-controls={popId}
        onClick={() => setOpen((v) => !v)}
      >
        <span className={s.star} aria-hidden="true">
          {prefs.added ? "★" : "☆"}
        </span>
        <span>{prefs.added ? td("match.preview.alertActive") : td("match.preview.alertMe")}</span>
      </button>

      {open && (
        <div id={popId} className={s.popover} role="dialog" aria-label={td("match.preview.alertTitle")}>
          <header className={s.head}>
            <h4>{td("match.preview.alertTitle")}</h4>
            <p>
              {td("match.preview.alertSubtitle", {
                home: homeName,
                away: awayName,
              })}
            </p>
          </header>

          {timedKickoff ? (
            <div className={s.list}>
              {rows.map(([key, label, sub]) => (
                <div key={key} className={s.row}>
                  <span className={s.label}>
                    <b>{label}</b>
                    <small>{sub}</small>
                  </span>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={Boolean(prefs[key])}
                    aria-label={label}
                    className={s.switch}
                    onClick={() => toggle(key)}
                  />
                </div>
              ))}
            </div>
          ) : (
            <p className={s.fine}>{td("match.preview.alertDateOnlyNote")}</p>
          )}

          <div className={s.actions}>
            <button
              type="button"
              className={s.primary}
              onClick={handleAddToCalendar}
              title={td("match.preview.alertIcsTitle")}
            >
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
                <rect x="3" y="5" width="18" height="16" rx="3" />
                <path d="M3 10h18M8 3v4M16 3v4" />
              </svg>
              {prefs.added ? td("match.preview.alertUpdate") : td("match.preview.alertEnable")}
            </button>
          </div>

          {prefs.added && (
            <button type="button" className={s.disable} onClick={handleClear}>
              {td("match.preview.alertTurnOff")}
            </button>
          )}

          {feedback ? (
            <p className={s.status} role="status">
              {feedback}
            </p>
          ) : (
            <p className={s.fine}>{td("match.preview.alertIcsNote")}</p>
          )}
        </div>
      )}
    </div>
  );
}
