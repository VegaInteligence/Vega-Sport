"use client";
import React from "react";
import { shareTriplet } from "../services/forecasts.js";
import { matchForecast } from "../services/cup-matches.js";
import { useI18n } from "../i18n/I18nProvider.jsx";

/**
 * A match's forecast in a list (VI-19, GH #399): a bar of three parts (home, draw, away), then the three shares
 * rounded via largest-remainder (`shareTriplet`) so displayed percentages sum to 100 % and render `0 %` cleanly
 * during lopsided live games. Nothing without a forecast.
 */
export default function MatchForecastBar({ home, away, forecast }) {
  const { t } = useI18n();
  const f = matchForecast(forecast);
  if (!f) return null;
  const pct = shareTriplet(f.home, f.draw, f.away, forecast.isLive);
  const parts = [
    [home, f.home, pct.home, "home"],
    [t("filters.result.draw"), f.draw, pct.draw, "draw"],
    [away, f.away, pct.away, "away"],
  ];
  return (
    <span className="list-forecast" role="img" aria-label={parts.map(([name, , label]) => `${name} ${label}`).join(", ")}>
      <span className="list-forecast-bar">{parts.map(([, value, , side]) => <i key={side} data-side={side} style={{ flexGrow: Math.max(value, 0.02) }} />)}</span>
      <span className="list-forecast-shares">{parts.map(([, , label, side]) => <b key={side} data-side={side}>{label}</b>)}</span>
    </span>
  );
}
