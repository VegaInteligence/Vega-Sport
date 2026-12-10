"use client";
/* The career tab's Vega index season by season and the player's injuries. */
import React from "react";
import { useCardFold } from "./PhoneFold.jsx";
import { Skeleton } from "./UI.jsx";
import { Term } from "./Hint.jsx";
import { InjuryTimeline, Legend, LineChart, TipBody } from "./PlayerScoutCharts.jsx";
import { availability, injuryRows, missedTotal, usePlayerInjuries, usePowerHistory } from "../services/player-availability.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal, pluralKey } from "../i18n/engine.js";
import {
  formatLocalizedNumber,
  formatShortIsoDate,
  localizeAbsenceReason,
} from "../i18n/details-client.js";
import s from "./PlayerScout.module.css";

/** A card of the profile: on a phone it shows closed, its heading alone. */
export function FoldCard({ title, term, text, sectionRef, className = "", children }) {
  const f = useCardFold(true, title);
  return (
    <section className={`${s.card} ${className}`.trim()} ref={sectionRef} {...f.section}>
      <div className={s.cardHead} {...f.head}>
        <div>
          <h3>
            <Term label={term || title}>{title}</Term>
          </h3>
          {text && <p className={f.part}>{text}</p>}
        </div>
        {f.button}
      </div>
      {f.wrap(children)}
    </section>
  );
}

export function VegaIndexHistory({ id }) {
  const { td, lang, locale } = useI18n();
  const history = usePowerHistory(id);
  const rows = history.value || [];
  const latest = rows.at(-1) || null;
  const low = Math.max(0, Math.floor(Math.min(50, ...rows.map((r) => r.score)) / 10) * 10);
  return (
    <section className={s.evolutionCard}>
      <header className={s.evolutionHead}>
        <div className={s.evolutionTitleGroup}>
          <h2>
            <Term label="Évolution de l’indice Vega">{td("player.vegaHist.title")}</Term>
          </h2>
          <p className={s.note}>{td("player.vegaHist.sub")}</p>
        </div>
        {latest && (
          <div className={s.evolutionLatest}>
            <strong>{formatLocalizedNumber(latest.score, 0, locale)}</strong>
            <span className={s.note}>{latest.season}</span>
          </div>
        )}
      </header>
      <div className={s.evolutionPlot}>
        {history.loading ? (
          <div className={s.evolutionEmpty}>
            <Skeleton label={td("player.vegaHist.loading")} lines={4} />
          </div>
        ) : rows.length < 2 ? (
          <div className={s.evolutionEmpty}>
            <p className={s.note}>
              {rows.length
                ? td("player.vegaHist.oneSeason", {
                    score: formatLocalizedNumber(rows[0].score, 0, locale),
                    season: rows[0].season,
                  })
                : td("player.vegaHist.none")}
            </p>
          </div>
        ) : (
          <LineChart
            width={600}
            height={220}
            leftMargin={40}
            points={rows.map((row) => ({ x: row.season.replace(/^20(\d\d)\/20(\d\d)$/, "$1/$2"), y: row.score, row }))}
            domain={[low, 100]}
            ticks={Array.from({ length: (100 - low) / 10 + 1 }, (_, i) => low + i * 10)}
            ariaLabel={td("player.vegaHist.aria")}
            tip={(point) => (
              <TipBody
                title={point.row.season}
                rows={[
                  [td("player.vegaHist.indexLabel"), formatLocalizedNumber(point.y, 0, locale)],
                  [
                    td("player.chart.rank"),
                    point.row.rank
                      ? `${formatOrdinal(point.row.rank, lang)}${point.row.provisional ? td("player.vegaHist.provisional") : ""}`
                      : "—",
                  ],
                  [td("club.leagueTable.club"), point.row.team || "—"],
                  [td("player.halves.minutesPlayed"), formatLocalizedNumber(point.row.minutes, 0, locale)],
                ]}
              />
            )}
          />
        )}
      </div>
    </section>
  );
}

export function PlayerInjuries({ id }) {
  const { td, lang, locale } = useI18n();
  const injuries = usePlayerInjuries(id);
  const rawInjuries = injuries.value || null;
  const rows = rawInjuries
    ? injuryRows(rawInjuries).map((row, idx) => {
        const raw = rawInjuries.filter((i) => i.start)[idx];
        return {
          ...row,
          label: localizeAbsenceReason(raw, td, lang, row.label) || row.label,
        };
      })
    : null;
  const totals = rows ? availability(rows) : null;
  const seasons = rows ? [...new Set(rows.map((r) => r.season))].sort().reverse().slice(0, 6) : [];
  // Null when one absence has its matches missed unknown: the heading then leaves the total out.
  const missed = rows ? missedTotal(rows) : null;
  return (
    <section className={s.block}>
      <div className={s.sectionHead}>
        <div>
          <h2>{td("player.injuries.title")}</h2>
          <p>
            {injuries.loading
              ? td("player.injuries.subLoading")
              : injuries.error
                ? td("player.injuries.unavailable")
                : !rows
                  ? td("player.injuries.notCollected")
                  : rows.length
                    ? td("player.injuries.summary", {
                        absences: td(pluralKey("player.injuries.recorded", rows.length), {
                          count: formatLocalizedNumber(rows.length, 0, locale),
                        }),
                        weeks: td(pluralKey("player.injuries.weeks12m", totals.weeks), {
                          count: formatLocalizedNumber(totals.weeks, 0, locale),
                        }),
                        missed:
                          missed != null
                            ? ` · ${td(pluralKey("player.return.missed", missed), {
                                count: formatLocalizedNumber(missed, 0, locale),
                              })}`
                            : "",
                      })
                    : td("player.injuries.none")}
          </p>
        </div>
        {rows?.length ? <Legend items={[["swatch", td("player.injuries.legend"), "var(--mq-neg-2)"]]} /> : null}
      </div>
      {injuries.loading ? (
        <Skeleton label={td("player.injuries.loading")} lines={3} />
      ) : rows?.length ? (
        <>
          <div className={s.card} style={{ marginBottom: 12 }}>
            <InjuryTimeline seasons={seasons} injuries={rows} />
          </div>
          <div className={s.tableCard}>
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th><Term label="Saison">{td("club.ranking.colSeason")}</Term></th>
                    <th><Term label="Motif">{td("player.injuries.colReason")}</Term></th>
                    <th><Term label="Du">{td("player.filter.from")}</Term></th>
                    <th><Term label="Au">{td("player.filter.to")}</Term></th>
                    <th className={s.num}><Term label="Jours">{td("player.injuries.colDays")}</Term></th>
                    <th className={s.num}><Term label="Matchs manqués">{td("player.chart.missedMatches")}</Term></th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((item) => (
                    <tr key={`${item.start}:${item.label}`}>
                      <th scope="row">{item.season}</th>
                      <td>{item.label}</td>
                      <td>{formatShortIsoDate(item.start, locale)}</td>
                      <td>{item.ongoing ? td("player.injuries.ongoing") : formatShortIsoDate(item.end, locale)}</td>
                      <td className={s.num}>{formatLocalizedNumber(item.days, 0, locale)}</td>
                      <td className={s.num}>{formatLocalizedNumber(item.missed, 0, locale)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      ) : null}
    </section>
  );
}
