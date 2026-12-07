"use client";
import React, { useEffect, useId, useRef, useState } from "react";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatClock, formatShortDate } from "../i18n/details-client.js";
import {
  DEFAULT_ALERT_PREFS,
  downloadMatchIcs,
  loadMatchAlert,
  saveMatchAlert,
} from "../services/match-alerts.js";
import s from "./MatchAlertButton.module.css";

/** Pre-game "☆ M'alerter" popover button in MatchNav: local alert preferences + RFC 5545 .ics calendar export. */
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

  if (!match?.id) return null;

  const homeName = match.home?.name || "";
  const awayName = match.away?.name || "";
  const kickoffDay = match.date ? formatShortDate(match.date, locale) : "";
  const kickoffClock = match.timeUtc ? formatClock(match.timeUtc, locale) : "";
  const kickoffLabel = [kickoffDay, kickoffClock].filter(Boolean).join(" · ");

  const toggle = (key) => {
    setPrefs((prev) => ({ ...prev, [key]: !prev[key] }));
    setFeedback(null);
  };

  const handleSave = () => {
    const anyOn = Boolean(prefs.lineups || prefs.kickoff || prefs.goals || prefs.final);
    const saved = saveMatchAlert(match.id, anyOn ? prefs : { ...prefs, lineups: true, kickoff: true });
    if (saved) setPrefs(saved);
    setFeedback(td("match.preview.alertSaved"));
  };

  const handleDisable = () => {
    const cleared = saveMatchAlert(match.id, { lineups: false, kickoff: false, goals: false, final: false });
    setPrefs({ ...DEFAULT_ALERT_PREFS, ...cleared, active: false });
    setFeedback(td("match.preview.alertDisabled"));
  };

  const handleIcs = () => {
    const ok = downloadMatchIcs(match, {
      alarmLabel: td("match.preview.alertLineupsSub"),
      description: `${homeName} – ${awayName}${match.league ? ` (${match.league})` : ""}`,
    });
    if (ok) setFeedback(td("match.preview.alertIcsReady"));
  };

  const rows = [
    ["lineups", td("match.preview.alertLineups"), td("match.preview.alertLineupsSub")],
    ["kickoff", td("match.preview.alertKickoff"), kickoffLabel || td("match.preview.alertKickoffSub")],
    ["goals", td("match.preview.alertGoals"), td("match.preview.alertGoalsSub")],
    ["final", td("match.preview.alertFinal"), td("match.preview.alertFinalSub")],
  ];

  return (
    <div ref={wrapRef} className={s.wrap}>
      <button
        type="button"
        className={`button button-secondary ${s.trigger}${prefs.active ? ` ${s.active}` : ""}`}
        aria-expanded={open}
        aria-controls={popId}
        onClick={() => setOpen((v) => !v)}
      >
        <span className={s.star} aria-hidden="true">
          {prefs.active ? "★" : "☆"}
        </span>
        <span>{prefs.active ? td("match.preview.alertActive") : td("match.preview.alertMe")}</span>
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

          <div className={s.actions}>
            <button type="button" className={s.primary} onClick={handleSave}>
              {prefs.active ? td("match.preview.alertUpdate") : td("match.preview.alertEnable")}
            </button>
            {match.timeUtc || match.date ? (
              <button type="button" className={s.secondary} onClick={handleIcs} title={td("match.preview.alertIcsTitle")}>
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
                  <rect x="3" y="5" width="18" height="16" rx="3" />
                  <path d="M3 10h18M8 3v4M16 3v4" />
                </svg>
                .ics
              </button>
            ) : null}
          </div>

          {prefs.active && (
            <button type="button" className={s.disable} onClick={handleDisable}>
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
