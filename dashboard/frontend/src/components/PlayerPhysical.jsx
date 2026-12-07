"use client";

import { CompetitionPicker } from "./CompetitionPicker.jsx";
/* The « Physique » tab: his match load of the season (every player: minutes, starts, rest
 * between matches, the last four weeks) and, where his competition is tracked
 * (/api/players/{id}/physical), his figures per 90 minutes placed among the players of his
 * role, his top speed match by match and his distance split by pace. */
import React, { useId, useMemo, useState } from "react";
import { Skeleton } from "./UI.jsx";
import {
  CalendarColumns,
  DistributionStrip,
  fmt,
  Legend,
  LineChart,
  PercentileBadge,
  SegmentBar,
  TipBody,
} from "./PlayerScoutCharts.jsx";
import { number } from "../services/format.js";
import {
  LOAD_WINDOW_DAYS,
  matchLoad,
  PHYSICAL_ROWS,
  SHORT_REST_DAYS,
  speedZones,
  usePlayerPhysical,
} from "../services/profile-blocks.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import {
  formatDayMonthIso,
  formatLocalizedNumber,
  localizePeerGroup,
  localizePhysicalRow,
  localizeSpeedZoneLabel,
} from "../i18n/details-client.js";
import { Term } from "./Hint.jsx";
import s from "./PlayerScout.module.css";

function formatPhysical(key, value, locale) {
  if (value == null || !Number.isFinite(value)) return "—";
  const row = PHYSICAL_ROWS[key];
  if (!row) return formatLocalizedNumber(value, 0, locale);
  const num = formatLocalizedNumber(value * row.scale, row.digits, locale);
  if (key === "distance") return `${num} km`;
  if (key === "running" || key === "sprinting" || key === "walking") return `${num} m`;
  if (key === "topSpeed") return `${num} km/h`;
  return num;
}

function Metrics({ block }) {
  const { td, locale } = useI18n();
  const heading = useId();
  return (
    <section className={s.panel} aria-labelledby={heading}>
      <div className={s.panelTitle}>
        <h3 id={heading}>
          <Term label="Indicateurs physiques">{td("player.phys.metricsTitle")}</Term>
        </h3>
        <p>
          {block.cohort
            ? td("player.phys.metricsCohort", {
                label: localizePeerGroup(block.cohort.label, td),
                players: formatLocalizedNumber(block.cohort.players, 0, locale),
              })
            : td("player.phys.metricsNoCohort")}
        </p>
      </div>
      <div className={s.distRows}>
        {block.metrics
          .filter((metric) => PHYSICAL_ROWS[metric.key] && (metric.key !== "walking" || metric.value != null))
          .map((metric) => {
          const row = PHYSICAL_ROWS[metric.key];
          const loc = localizePhysicalRow(metric.key, td, row);
          const scaled = (v) => (v == null ? null : v * row.scale);
          const strip = metric.percentile != null && [metric.p10, metric.p25, metric.median, metric.p75, metric.p90].every((v) => v != null);
          return (
            <div className={s.distRow} key={metric.key}>
              <div className={s.distLabel}>
                <strong>
                  <Term label={row.label}>{loc.label}</Term>
                </strong>
                <small>
                  {loc.unit}
                  {metric.median != null && block.cohort
                    ? td("player.phys.medianSuffix", { value: formatPhysical(metric.key, metric.median, locale) })
                    : ""}
                </small>
              </div>
              <div>
                {strip && (
                  <DistributionStrip
                    showLabels={false}
                    metric={{
                      label: loc.label,
                      value: scaled(metric.value),
                      percentile: metric.percentile,
                      decimals: row.digits,
                      dist: [metric.p10, metric.p25, metric.median, metric.p75, metric.p90].map(scaled),
                    }}
                  />
                )}
              </div>
              <span className={s.distValue}>{formatPhysical(metric.key, metric.value, locale)}</span>
              {metric.percentile != null ? <PercentileBadge value={metric.percentile} /> : <span />}
            </div>
          );
        })}
      </div>
    </section>
  );
}

function TopSpeed({ block }) {
  const { t, td, locale } = useI18n();
  const heading = useId();
  const points = block.games
    .filter((g) => g.topSpeed != null)
    .map((g) => ({ x: formatDayMonthIso(g.date, locale), y: g.topSpeed, game: g }));
  const median = block.metrics.find((m) => m.key === "topSpeed")?.median;
  const left = block.games.length - points.length;
  if (points.length < 2) return null;
  const low = Math.floor(Math.min(...points.map((p) => p.y), median ?? Infinity) - 1);
  const high = Math.ceil(Math.max(...points.map((p) => p.y), median ?? -Infinity) + 1);
  return (
    <section className={s.panel} aria-labelledby={heading}>
      <div className={s.panelTitle}>
        <h3 id={heading}>
          <Term label="Vitesse de pointe par match">{td("player.phys.topSpeedTitle")}</Term>
        </h3>
        <p>
          {td("player.phys.topSpeedSub", {
            max: formatLocalizedNumber(block.maxSpeed, 1, locale),
            median:
              median != null && block.cohort
                ? td("player.phys.topSpeedMedian", { value: formatLocalizedNumber(median, 1, locale) })
                : "",
            left: left
              ? td(pluralKey("player.phys.topSpeedLeft", left), {
                  count: formatLocalizedNumber(left, 0, locale),
                })
              : "",
          })}
        </p>
      </div>
      <div className={s.panelBody}>
        <LineChart
          width={520}
          points={points}
          domain={[low, high]}
          ticks={Array.from({ length: high - low + 1 }, (_, i) => low + i).filter((v, i, all) => all.length <= 8 || i % 2 === 0)}
          labelEvery={Math.max(1, Math.ceil(points.length / 8))}
          reference={median != null && block.cohort ? { y: median, label: td("player.chart.median") } : undefined}
          format={(v) => formatLocalizedNumber(v, 1, locale)}
          ariaLabel={td("player.phys.topSpeedTitle")}
          tip={(point) => (
            <TipBody
              title={`${point.game.opponent || t("metrics.periodShort.All")} · ${formatDayMonthIso(point.game.date, locale)}`}
              rows={[
                [td("player.phys.maxSpeedTip"), `${formatLocalizedNumber(point.y, 1, locale)} km/h`],
                [t("report.minutes"), formatLocalizedNumber(point.game.minutes, 0, locale)],
                [td("player.chart.distance"), `${formatLocalizedNumber(point.game.distance / 1000, 1, locale)} km`],
              ]}
            />
          )}
        />
      </div>
    </section>
  );
}

function Zones({ block }) {
  const { td, locale } = useI18n();
  const heading = useId();
  const zones = speedZones(block.metrics);
  if (!zones) return null;
  return (
    <section className={s.panel} aria-labelledby={heading}>
      <div className={s.panelTitle}>
        <h3 id={heading}>
          <Term label="Distance par allure">{td("player.phys.zonesTitle")}</Term>
        </h3>
        <p>{td("player.phys.unit.m90")}</p>
      </div>
      <div className={s.panelBody}>
        <SegmentBar
          items={zones.map((z) => ({
            ...z,
            label: localizeSpeedZoneLabel(z.label, td),
            range: td("player.mode.per90"),
          }))}
          format={(v) => `${formatLocalizedNumber(v, 0, locale)} m`}
        />
      </div>
    </section>
  );
}

function MatchLoad({ load }) {
  const { t, td, locale } = useI18n();
  const heading = useId();
  if (!load) return <p className={s.note}>{td("player.phys.noLoad")}</p>;
  const formatDays = (n) =>
    td(Math.abs(n) < 2 ? "player.return.days_one" : "player.return.days_other", {
      count: formatLocalizedNumber(n, n % 1 ? 1 : 0, locale),
    });
  const kpis = [
    [
      "Matchs joués",
      td("player.phys.kpiPlayed"),
      formatLocalizedNumber(load.matches, 0, locale),
      load.starts == null
        ? ""
        : td(pluralKey("player.phys.kpiStarts", load.starts), {
            count: formatLocalizedNumber(load.starts, 0, locale),
          }),
    ],
    [
      "Minutes",
      t("report.minutes"),
      formatLocalizedNumber(load.minutes, 0, locale),
      td("player.overview.minPerMatch", {
        minutes: formatLocalizedNumber(load.perMatch, 0, locale),
      }),
    ],
    [
      "Matchs complets",
      td("player.phys.kpiFull"),
      formatLocalizedNumber(load.full, 0, locale),
      td("player.phys.kpiFullSub"),
    ],
    [
      "Repos médian",
      td("player.phys.kpiRest"),
      load.restMedian == null ? "—" : formatDays(load.restMedian),
      td("player.phys.kpiRestSub"),
    ],
    [
      "Enchaînements courts",
      td("player.phys.kpiShortRest"),
      formatLocalizedNumber(load.shortRest, 0, locale),
      td("player.phys.kpiShortRestSub", { days: SHORT_REST_DAYS }),
    ],
    [
      `${LOAD_WINDOW_DAYS} derniers jours`,
      td("player.phys.kpiWindow", { days: LOAD_WINDOW_DAYS }),
      `${formatLocalizedNumber(load.recent.minutes, 0, locale)} min`,
      td("player.phys.kpiWindowSub", {
        matches: t(pluralKey("common.match", load.recent.matches), {
          count: formatLocalizedNumber(load.recent.matches, 0, locale),
        }),
        date: formatDayMonthIso(load.recent.until, locale),
      }),
    ],
  ];
  return (
    <>
      <div className={`${s.kpiStrip} ${s.loadStrip}`}>
        {kpis.map(([termLabel, label, value, note]) => (
          <div key={termLabel}>
            <span>
              <Term label={termLabel}>{label}</Term>
            </span>
            <strong>{value}</strong>
            {note && <small>{note}</small>}
          </div>
        ))}
      </div>
      {load.games.length >= 2 && (
        <section className={s.panel} aria-labelledby={heading}>
          <div className={s.panelTitle}>
            <h3 id={heading}>
              <Term label="Minutes par match">{td("player.phys.minutesByMatch")}</Term>
            </h3>
            <Legend
              items={[
                ["swatchColumn", td("player.phys.starter")],
                ["swatchColumnOff", td("player.phys.sub")],
                ["swatchRest", td("player.phys.shortRestLegend", { days: SHORT_REST_DAYS })],
              ]}
            />
          </div>
          <div className={s.panelBody}>
            <CalendarColumns
              games={load.games.map((game) => ({ ...game, value: game.minutes }))}
              tickLabel={(v) => (v ? `${v}′` : "0")}
              shortRest={SHORT_REST_DAYS}
              windowDays={LOAD_WINDOW_DAYS}
              ariaLabel={td("player.phys.calAria")}
              tip={(game) => (
                <TipBody
                  title={`${game.league || t("metrics.periodShort.All")} · ${formatDayMonthIso(game.date, locale)}`}
                  rows={[
                    [t("report.minutes"), formatLocalizedNumber(game.minutes, 0, locale)],
                    [
                      td("player.phys.starter"),
                      game.starter == null
                        ? "—"
                        : game.starter
                          ? td("player.phys.yes")
                          : td("player.phys.no"),
                    ],
                    [
                      td("player.phys.restBefore"),
                      game.rest == null ? "—" : formatDays(game.rest),
                    ],
                  ]}
                />
              )}
            />
          </div>
        </section>
      )}
    </>
  );
}

export default function PlayerPhysical({ id, season, rows }) {
  const { td, locale } = useI18n();
  const physical = usePlayerPhysical(id, season);
  const load = useMemo(() => matchLoad(rows), [rows]);
  const [chosen, setChosen] = useState(null);
  const blocks = physical.value?.competitions || [];
  const block = blocks.find((b) => b.name === chosen) || blocks[0];
  return (
    <>
      {block && (
        <div className={s.block}>
          <div className={s.sectionHead}>
            <div>
              <h2>
                <Term label="Suivi physique">{td("player.phys.title")}</Term>
              </h2>
              <p>
                {td("player.phys.sub", {
                  name: block.name,
                  matches: td(pluralKey("player.phys.tracked", block.matches), {
                    count: formatLocalizedNumber(block.matches, 0, locale),
                  }),
                  minutes: formatLocalizedNumber(block.minutes, 0, locale),
                  partial:
                    block.tracked != null && block.finished && block.tracked < block.finished
                      ? td("player.phys.trackedPartial", {
                          tracked: formatLocalizedNumber(block.tracked, 0, locale),
                          finished: formatLocalizedNumber(block.finished, 0, locale),
                        })
                      : "",
                })}
              </p>
            </div>
            {blocks.length > 1 && (
              <CompetitionPicker value={block.name} competitions={blocks.map(({ name }) => ({ id: name, name }))} allLabel={null} onChange={setChosen} />
            )}
          </div>
          <div className={s.grid2}>
            <Metrics block={block} />
            <div className={s.stack}>
              <TopSpeed block={block} />
              <Zones block={block} />
            </div>
          </div>
        </div>
      )}
      <div className={s.block}>
        <div className={s.sectionHead}>
          <div>
            <h2>
              <Term label="Charge de matchs">{td("player.phys.loadTitle")}</Term>
            </h2>
            <p>
              {td("player.phys.loadSub", {
                extra: physical.loading
                  ? ""
                  : physical.error
                    ? td("player.phys.trackingError")
                    : !block
                      ? td("player.phys.noTracking")
                      : "",
              })}
            </p>
          </div>
        </div>
        <MatchLoad load={load} />
      </div>
    </>
  );
}
