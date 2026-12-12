"use client";
/**
 * Shared ranking primitives for /power-ranking/ (Clubs, Joueurs, Nations) and /nations/ (NationIndex).
 * Keeps Top 3 podium cards, score pills, square W/D/L marks, and numeric table alignment identical
 * across every ranking surface (GH #445 / VI-229, vercel.com/design.md discipline).
 */
import React from "react";
import Link from "next/link";
import { Card, Media, NearbyImage } from "./UI.jsx";
import NationalFlag from "./NationalFlag.jsx";
import { Term } from "./Hint.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { number } from "../services/format.js";
import { nationName } from "../services/nations.js";
import { localizeCountry } from "../i18n/countries.js";
import { formatShortDate } from "../i18n/details-client.js";

/** Elite Elo threshold for national teams: consistent across Top 3 and table rows. */
export const NATION_ELITE_ELO = 2050;

export function displayNationName(name, lang) {
  const french = nationName(name);
  return localizeCountry(french, lang) || french;
}

export function signedNumber(value, digits = 1, locale = "fr-FR") {
  if (value == null || !Number.isFinite(Number(value))) return "—";
  const num = Number(value);
  const abs = Math.abs(num).toLocaleString(locale, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
  if (num > 0) return `+${abs}`;
  if (num < 0) return `−${abs}`;
  return abs;
}

export function deltaClass(value) {
  if (value == null || Number(value) === 0) return "power-delta-flat";
  return Number(value) > 0 ? "power-delta-up" : "power-delta-down";
}

/** Rows standing in for a page of the ranking while it loads. */
export function RankingSkeletonRows({ count = 12, columns = 5 }) {
  return Array.from({ length: count }, (_, i) => (
    <tr key={i} aria-hidden="true">
      {Array.from({ length: columns }, (_, j) => (
        <td key={j} className={j === 0 || j === columns - 1 ? "is-num" : undefined}>
          <span className="skeleton-line" style={{ width: j === 1 ? "70%" : "45%" }} />
        </td>
      ))}
    </tr>
  ));
}

/** A primary ranking metric pill (Score /100 or Elo), filled from highThreshold. */
export function RankingScore({ value, digits = 1, highThreshold = 90, title }) {
  const { locale } = useI18n();
  if (value == null || !Number.isFinite(Number(value))) return "—";
  return (
    <span
      className={`power-score${Number(value) >= highThreshold ? " is-high" : ""}`}
      title={title}
    >
      {number(value, digits, locale)}
    </span>
  );
}

/** The first three of a ranking on three equal-height cards; `children(row)` renders a card's body. */
export function RankingTopThree({ rows, label, keyFor, teamIdFor, children }) {
  if (!rows?.length) return null;
  return (
    <ol className="power-top3" role="list" aria-label={label}>
      {rows.slice(0, 3).map((row, index) => (
        <li
          key={keyFor ? keyFor(row) : row.playerId || row.teamId || row.id}
          className={`power-top3-card power-top3-${index + 1}`}
          data-team-id={teamIdFor ? teamIdFor(row) : undefined}
        >
          <span className="power-top3-rank" aria-hidden="true">
            {index + 1}
          </span>
          {children(row)}
        </li>
      ))}
    </ol>
  );
}

/** A national team's crest via shared Media, falling back to its NationalFlag. */
export function NationCrest({ nation, size = 24, className = "" }) {
  if (nation?.imageUrl) {
    return (
      <Media
        name={nation.name}
        url={nation.imageUrl}
        kind="club"
        size={size}
        className={`crest ${className}`.trim()}
      />
    );
  }
  return (
    <span
      className={`power-nation-flag ${className}`.trim()}
      style={{ width: size, height: size }}
      aria-hidden="true"
    >
      <NationalFlag name={nation?.name || ""} />
    </span>
  );
}

/** Square W/D/L record chips (vercel.com/design.md: data marks are square). */
export function NationRecord({ wins, draws, losses }) {
  return (
    <span className="power-record">
      <b data-r="V">{wins ?? 0}</b>
      <b data-r="N">{draws ?? 0}</b>
      <b data-r="D">{losses ?? 0}</b>
    </span>
  );
}

/**
 * Unified Nations ranking section (Top 3 podium + full-width aligned table).
 * Rendered identically on /power-ranking/?tab=nations and /nations/ (NationIndex).
 */
export function NationsRankingView({
  rows = [],
  ranked = true,
  showTop3 = true,
  loading = false,
  error = null,
  emptyMessage = "",
  title,
  countLabel,
  onRetry,
}) {
  const f = useFootballData();
  const { t, lang, locale, formatDate, formatNumber } = useI18n();
  const top =
    showTop3 && ranked && !loading && !error && rows.length > 3
      ? rows.slice(0, 3)
      : null;
  const tableRows = top ? rows.slice(3) : rows;
  const colSpan = ranked ? 7 : 4;

  return (
    <>
      {top && (
        <RankingTopThree
          rows={top}
          label={t("ranking.topThreeNationsAria")}
          keyFor={(n) => n.id}
          teamIdFor={(n) => n.id}
        >
          {(n) => {
            const r = n.ranking || {};
            const name = displayNationName(n.name, lang);
            return (
              <>
                <Link
                  className="power-top3-who"
                  href={f.href("/nations/", { id: n.id })}
                  prefetch={false}
                >
                  <NationCrest nation={n} size={48} />
                  <span>
                    <strong>{name}</strong>
                    <small>
                      <span className="power-top3-sub">
                        {r.wins ?? 0}–{r.draws ?? 0}–{r.losses ?? 0} ·{" "}
                        <span className={deltaClass(r.eloChange)}>
                          {signedNumber(r.eloChange, 1, locale)}
                        </span>
                      </span>
                    </small>
                  </span>
                </Link>
                <RankingScore
                  value={r.elo ?? n.elo}
                  digits={0}
                  highThreshold={NATION_ELITE_ELO}
                  title={t("nations.colElo")}
                />
              </>
            );
          }}
        </RankingTopThree>
      )}
      <Card
        title={title}
        action={
          countLabel ? (
            <span className="power-card-count">{countLabel}</span>
          ) : null
        }
      >
        <div className="table-scroll">
          <table className="data-table power-ranking-table">
            <thead>
              <tr>
                {ranked && (
                  <th scope="col" className="is-num">
                    <Term label="Rang">{t("ranking.rank")}</Term>
                  </th>
                )}
                <th scope="col">{t("nations.colTeam")}</th>
                <th scope="col" className="is-num">
                  <Term label="Elo Vega">{t("nations.colElo")}</Term>
                </th>
                {ranked ? (
                  <>
                    <th scope="col" className="is-num">
                      <Term hint={t("nations.colEvolutionHint")}>
                        {t("nations.colEvolution")}
                      </Term>
                    </th>
                    <th scope="col" className="is-num">
                      {t("ranking.matches")}
                    </th>
                    <th scope="col" className="is-num">
                      <Term hint={t("nations.colRecord")}>
                        {t("nations.recordShort")}
                      </Term>
                    </th>
                    <th scope="col" className="is-num">
                      <Term hint={t("nations.colResultsMinusExpectedHint")}>
                        {t("nations.resultsMinusExpectedShort")}
                      </Term>
                    </th>
                  </>
                ) : (
                  <>
                    <th scope="col" className="is-num">
                      {t("ranking.matches")}
                    </th>
                    <th scope="col" className="is-num">
                      {t("nations.colLastMatch")}
                    </th>
                  </>
                )}
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <RankingSkeletonRows columns={colSpan} />
              ) : error ? (
                <tr>
                  <td colSpan={colSpan}>
                    {String(error.message || error)}{" "}
                    {onRetry && (
                      <button
                        type="button"
                        className="button button-secondary"
                        onClick={onRetry}
                      >
                        {t("errors.retry")}
                      </button>
                    )}
                  </td>
                </tr>
              ) : !tableRows.length ? (
                <tr>
                  <td colSpan={colSpan} className="power-muted">
                    {emptyMessage || t("ranking.noSeasonRanking")}
                  </td>
                </tr>
              ) : (
                tableRows.map((n, index) => {
                  const r = n.ranking;
                  const elo = ranked ? r?.elo : n.elo;
                  const diff =
                    r && r.results != null && r.expected != null
                      ? r.results - r.expected
                      : null;
                  const name = displayNationName(n.name, lang);
                  return (
                    <tr key={n.id} data-team-id={n.id}>
                      {ranked && (
                        <td className="power-rank is-num">
                          {number(r?.rank, 0, locale)}
                        </td>
                      )}
                      <th scope="row">
                        <Link
                          className="power-ranking-name"
                          href={f.href("/nations/", { id: n.id })}
                          prefetch={false}
                        >
                          {index < 16 ? (
                            <NationCrest nation={n} />
                          ) : (
                            <NearbyImage className="power-nation-flag" size={24}>
                              <NationCrest nation={n} />
                            </NearbyImage>
                          )}
                          <strong>{name}</strong>
                        </Link>
                      </th>
                      <td className="is-num">
                        <RankingScore
                          value={elo}
                          digits={0}
                          highThreshold={NATION_ELITE_ELO}
                          title={t("nations.colElo")}
                        />
                      </td>
                      {ranked ? (
                        <>
                          <td className={`is-num ${deltaClass(r?.eloChange)}`}>
                            {signedNumber(r?.eloChange, 1, locale)}
                          </td>
                          <td className="is-num power-muted">
                            {formatNumber(r?.matches)}
                          </td>
                          <td className="is-num">
                            <NationRecord
                              wins={r?.wins}
                              draws={r?.draws}
                              losses={r?.losses}
                            />
                          </td>
                          <td className={`is-num ${deltaClass(diff)}`}>
                            {signedNumber(diff, 2, locale)}
                          </td>
                        </>
                      ) : (
                        <>
                          <td className="is-num power-muted">
                            {formatNumber(n.matches)}
                          </td>
                          <td className="is-num power-muted">
                            {n.lastMatch
                              ? formatDate
                                ? formatDate(n.lastMatch)
                                : formatShortDate(n.lastMatch, locale)
                              : "—"}
                          </td>
                        </>
                      )}
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}
