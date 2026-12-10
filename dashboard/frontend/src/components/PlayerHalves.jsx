"use client";
import React, { useId } from "react";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { number } from "../services/format.js";
import { halfRows, usePlayerHalves } from "../services/player-halves.js";
import s from "./PlayerScout.module.css";
import { Term } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeMetricLabel } from "../i18n/domain.js";
import { formatLocalizedNumber } from "../i18n/formatters.js";

const HALF_KEY_TO_METRIC = Object.freeze({
  goals: "goals",
  shots: "shots",
  xg: "xg",
  chances: "chancesCreated",
  dribbles: "dribbles",
  passes: "passesAccurate",
  touches: "touches",
  duels_won: "duelsWon",
  tackles: "tackles",
  recoveries: "recoveries",
});

/** What the player produces per 90 minutes in first halves and in second halves. */
export default function PlayerHalves({ id }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const heading = useId();
  const table = halfRows(usePlayerHalves(f.season, id));
  if (!table) return null;
  return (
    <section className={s.card} aria-labelledby={heading}>
      <div className={s.cardHead}>
        <div>
          <h3 id={heading}>{td("player.halves.title")}</h3>
          <p>{td("player.halves.sub")}</p>
        </div>
      </div>
      <div className="table-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th scope="col"><Term label="Statistique">{td("player.halves.colStat")}</Term></th>
              <th scope="col"><Term label="1re mi-temps">{td("player.halves.colFirst")}</Term></th>
              <th scope="col"><Term label="2e mi-temps">{td("player.halves.colSecond")}</Term></th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <th scope="row"><Term label="Minutes jouées">{td("player.halves.minutesPlayed")}</Term></th>
              <td>{formatLocalizedNumber(table.minutes[0], 0, locale)}</td>
              <td>{formatLocalizedNumber(table.minutes[1], 0, locale)}</td>
            </tr>
            {table.rows.map((row) => (
              <tr key={row.key}>
                <th scope="row">
                  {localizeMetricLabel(HALF_KEY_TO_METRIC[row.key] || row.key, t, row.label)}
                </th>
                <td>{formatLocalizedNumber(row.first, row.decimals, locale)}</td>
                <td>{formatLocalizedNumber(row.second, row.decimals, locale)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
