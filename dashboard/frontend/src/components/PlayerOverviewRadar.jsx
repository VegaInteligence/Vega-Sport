"use client";
import React from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { overviewRadarValues } from "../services/player-overview-radar.js";
import { playerCompetitionHref } from "../services/player-competition-navigation.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeMetricLabel } from "../i18n/domain.js";
import { formatLocalizedNumber, localizePeerGroup } from "../i18n/details-client.js";
import styles from "./PlayerOverviewRadar.module.css";

const center = [210, 166];
const plotRadius = 105;
const labelRadius = 145;
const known = Number.isFinite;
const percentage = (value, locale) =>
  known(value) ? formatLocalizedNumber(value, 0, locale, { unit: "%" }) : "—";
const rate = (value, locale) =>
  known(value) ? formatLocalizedNumber(value, 2, locale) : "—";

function point(index, distance) {
  const angle = -Math.PI / 2 + (index * Math.PI) / 3;
  return [
    center[0] + Math.cos(angle) * distance,
    center[1] + Math.sin(angle) * distance,
  ];
}

function RadarSeries({ axes, field, className, name, td, locale }) {
  const points = axes.map((axis, index) => {
    if (!known(axis[field]) || !known(axis.maximum)) return null;
    const range = axis.maximum - axis.minimum;
    return point(
      index,
      range > 0 ? (plotRadius * (axis[field] - axis.minimum)) / range : 0,
    );
  });
  const complete = points.every(Boolean);
  return (
    <g className={className} data-series={field}>
      {complete && (
        <polygon points={points.map((p) => p.join(",")).join(" ")} />
      )}
      {points.map((position, index) => {
        if (!position) return null;
        const [x, y] = position;
        const next = points[(index + 1) % points.length];
        const axis = axes[index];
        return (
          <g key={axis.key}>
            {!complete && next && (
              <line x1={x} y1={y} x2={next[0]} y2={next[1]} />
            )}
            <circle cx={x} cy={y} r={field === "mean" ? 2.8 : 3.5}>
              <title>
                {td("player.radar.pointTitle", {
                  name,
                  label: axis.label,
                  rate: rate(axis[field], locale),
                })}
              </title>
            </circle>
          </g>
        );
      })}
    </g>
  );
}

function PercentileBars({ axes, td, locale }) {
  return (
    <section
      className={styles.percentiles}
      aria-label={td("player.radar.pctAria")}
    >
      <div className={styles.barHeading}>
        <h4>{td("player.radar.percentiles")}</h4>
        <p>
          <span className={styles.meanTick} aria-hidden="true" />{" "}
          {td("player.radar.meanTick")}
        </p>
      </div>
      <ul className={styles.bars}>
        {axes.map(
          ({ key, label, value, mean, percentile, meanPercentile, peers }) => (
            <li key={key}>
              <div className={styles.barLabel}>
                <span>{label}</span>
                <small
                  title={td("player.radar.meanTitle", {
                    peers: formatLocalizedNumber(peers, 0, locale),
                  })}
                >
                  {td("player.radar.valMean", {
                    value: rate(value, locale),
                    mean: rate(mean, locale),
                  })}
                </small>
                <strong>{percentage(percentile, locale)}</strong>
              </div>
              <div
                className={styles.track}
                role="img"
                aria-label={td("player.radar.barAria", {
                  label,
                  pct: percentage(percentile, locale),
                  meanPct: percentage(meanPercentile, locale),
                })}
              >
                {known(percentile) && (
                  <span
                    className={styles.barFill}
                    style={{ width: `${percentile}%` }}
                  />
                )}
                {known(meanPercentile) && (
                  <span
                    className={styles.meanMarker}
                    style={{ left: `${meanPercentile}%` }}
                    title={td("player.radar.meanMarkerTitle", {
                      mean: rate(mean, locale),
                      pct: meanPercentile,
                    })}
                  />
                )}
              </div>
            </li>
          ),
        )}
      </ul>
    </section>
  );
}

export default function PlayerOverviewRadar({ profile, cohorts, comparison }) {
  const { t, td, locale } = useI18n();
  const params = useSearchParams();
  const awaitingPeers = comparison && !comparison.value;
  const axes = overviewRadarValues(profile, cohorts).map((axis) => {
    const localized = { ...axis, label: localizeMetricLabel(axis.key, t, axis.label) };
    return awaitingPeers
      ? {
          ...localized,
          mean: null,
          percentile: null,
          meanPercentile: null,
          minimum: null,
          maximum: null,
          peers: 0,
        }
      : localized;
  });
  const competitions = [
    ...new Map(
      profile.rows
        .filter(({ leagueId, league }) => leagueId && league)
        .map(({ leagueId, league }) => [leagueId, league]),
    ),
  ];
  const hasComparison = axes.some(
    ({ value, mean }) => known(value) && known(mean),
  );
  const partial = axes.some(
    ({ percentile, meanPercentile }) =>
      !known(percentile) || !known(meanPercentile),
  );
  const smallSamples = axes.filter(
    ({ mean, peers }) => known(mean) && peers < cohorts.minPeers,
  );
  const peersLabel = localizePeerGroup(profile.role, td);
  const playerWord = td("player.chart.player");
  const posMeanWord = td("player.radar.posMean");
  return (
    <section className={styles.radar} aria-label={td("player.overview.statProfile")}>
      <h3>{td("player.overview.statProfile")}</h3>
      <p className={styles.intro}>
        {td("player.radar.intro", { peers: peersLabel })}
        {competitions.length > 0 && (hasComparison || comparison) && (
          <strong className={styles.scope}>
            {competitions.map(([id, name], index) => (
              <React.Fragment key={id}>
                {index > 0 && " · "}
                <Link
                  className="player-competition-link"
                  prefetch={false}
                  href={playerCompetitionHref(params, profile.id, id)}
                >
                  {name}
                </Link>
              </React.Fragment>
            ))}
          </strong>
        )}
      </p>
      <div className={styles.legend}>
        <span>
          <i className={styles.playerLine} aria-hidden="true" /> {playerWord}
        </span>
        <span>
          <i className={styles.meanLine} aria-hidden="true" /> {posMeanWord}
        </span>
      </div>
      <svg
        className={styles.chart}
        viewBox="0 0 420 332"
        role="img"
        aria-label={td("player.radar.svgAria")}
        aria-busy={Boolean(comparison?.loading)}
      >
        <desc>
          {axes
            .map(({ label, value, mean }) =>
              td("player.radar.descItem", {
                label,
                value: rate(value, locale),
                mean: rate(mean, locale),
              }),
            )
            .join(". ")}
        </desc>
        {[0.25, 0.5, 0.75, 1].map((level) => (
          <polygon
            key={level}
            className={styles.grid}
            points={axes
              .map((_, i) => point(i, plotRadius * level).join(","))
              .join(" ")}
          />
        ))}
        {axes.map(({ key }, index) => {
          const [x, y] = point(index, plotRadius);
          return (
            <line
              key={key}
              className={styles.grid}
              x1={center[0]}
              y1={center[1]}
              x2={x}
              y2={y}
            />
          );
        })}
        <RadarSeries
          axes={axes}
          field="value"
          className={styles.playerSeries}
          name={playerWord}
          td={td}
          locale={locale}
        />
        <RadarSeries
          axes={axes}
          field="mean"
          className={styles.meanSeries}
          name={posMeanWord}
          td={td}
          locale={locale}
        />
        {axes.map(({ key, label }, index) => {
          const [x, y] = point(index, labelRadius);
          const words = label.split(" ");
          return (
            <text
              key={key}
              className={styles.axisLabel}
              x={x}
              y={y - (words.length - 1) * 7}
              textAnchor="middle"
              dominantBaseline="central"
            >
              {words.map((word, row) => (
                <tspan key={word} x={x} dy={row ? 14 : 0}>
                  {word}
                </tspan>
              ))}
            </text>
          );
        })}
      </svg>
      <p className={styles.note}>{td("player.radar.ownScale")}</p>
      <PercentileBars axes={axes} td={td} locale={locale} />
      {smallSamples.map(({ key, label, peers }) => (
        <p key={key} className={styles.note}>
          {td("player.radar.smallSample", {
            label,
            peers: formatLocalizedNumber(peers, 0, locale),
          })}
        </p>
      ))}
      {comparison?.loading ? (
        <p className={styles.note} role="status">
          {td("player.radar.loading")}
        </p>
      ) : comparison?.error ? (
        <p className={styles.note} role="alert">
          {td("player.radar.error")}{" "}
          <button
            type="button"
            className="inline-link"
            onClick={comparison.retry}
          >
            {t("errors.retry")}
          </button>
        </p>
      ) : !hasComparison ? (
        <p className={styles.note}>
          {td("player.radar.insufficient")}
        </p>
      ) : partial ? (
        <p className={styles.note}>
          {td("player.radar.dashNote")}
        </p>
      ) : null}
    </section>
  );
}
