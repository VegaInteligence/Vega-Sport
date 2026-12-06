"use client";
import React, { useId } from "react";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { number } from "../services/format.js";
import { ACTION_MIN_MINUTES, actionRows, usePlayerActions } from "../services/player-actions.js";
import { PercentileBadge, PercentileBar } from "./PlayerScoutCharts.jsx";
import { Hint } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal, pluralKey } from "../i18n/engine.js";
import { localizePositionBucket } from "../i18n/domain.js";
import { formatLocalizedNumber } from "../i18n/formatters.js";
import s from "./PlayerScout.module.css";

/** The source's action values of the player's league season, among the players of his role there. */
export default function PlayerActionValues({ id }) {
  const f = useFootballData();
  const { t, td, lang, locale } = useI18n();
  const heading = useId();
  const table = actionRows(usePlayerActions(f.season, id));
  if (!table) return null;
  const posText = table.position ? ` (${localizePositionBucket(table.position, t).toLowerCase()})` : "";
  const cohort = td(pluralKey("player.actions.cohort", table.peers), {
    count: formatLocalizedNumber(table.peers, 0, locale),
    pos: posText,
  });
  return (
    <section className={s.panel} aria-labelledby={heading}>
      <div className={s.panelTitle}>
        <h3 id={heading}>{td("player.actions.title")}</h3>
        <p>
          {td("player.actions.sub", {
            comp: table.competition ? td("player.actions.inComp", { comp: table.competition }) : "",
            cohort,
            min: ACTION_MIN_MINUTES,
          })}
        </p>
      </div>
      <div className={s.distRows}>
        {table.rows.map((row) => {
          const rowLabel = row.key === "pv" ? td("player.actions.pvLabel") : row.key === "xt" ? td("player.actions.xtLabel") : row.label;
          const rowHint = row.key === "pv" ? td("player.actions.pvHint") : row.key === "xt" ? td("player.actions.xtHint") : row.hint;
          return (
            <div className={s.distRow} key={row.key}>
              <div className={s.distLabel}>
                <strong>
                  {rowLabel}
                  <Hint text={rowHint} label={row.label} />
                </strong>
                <small>
                  {row.rank
                    ? td("player.overview.rankOf", {
                        rank: formatOrdinal(row.rank, lang),
                        total: table.peers,
                      })
                    : rowHint}
                  {row.parts
                    ? td("player.actions.offDef", {
                        off: formatLocalizedNumber(row.parts.offensive, 2, locale, { signed: true }),
                        def: formatLocalizedNumber(row.parts.defensive, 2, locale, { signed: true }),
                      })
                    : ""}
                </small>
              </div>
              <div>{row.percentile != null && <PercentileBar value={row.percentile} />}</div>
              <span className={s.distValue}>{formatLocalizedNumber(row.value, 2, locale)}</span>
              {row.percentile != null ? <PercentileBadge value={row.percentile} /> : <span />}
            </div>
          );
        })}
      </div>
      <div className={s.panelBody}>
        <p className={s.note}>
          {td("player.actions.note", {
            unplaced: table.placed ? "" : td("player.actions.unplaced"),
          })}
        </p>
      </div>
    </section>
  );
}
