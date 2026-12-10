"use client";
import React, { useEffect, useId, useMemo, useRef, useState } from "react";
import Link from "next/link";
import Icon from "./Icon.jsx";
import ClubSkeleton from "./ClubSkeleton.jsx";
import { Grade, Media, Skeleton } from "./UI.jsx";
import { useCardFold } from "./PhoneFold.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { PercentileBar, toneVar } from "./PlayerScoutCharts.jsx";
import { RankingTrigger } from "./RankingDialog.jsx";
import { Hint, Term } from "./Hint.jsx";
import { explain } from "../services/glossary.js";
import {
  METRICS,
  SITUATION_LABELS,
  STYLE_AXES,
} from "../services/club-scout.js";
import {
  pairedPoints,
  pairedXg,
  sumKnown,
} from "../services/club-supported.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { useGlossary } from "../i18n/glossary-client.js";
import { formatOrdinal, pluralKey } from "../i18n/engine.js";
import { localizePositionBucket } from "../i18n/domain.js";
import {
  formatClubMetric,
  formatLocalizedDate,
  localizeClubMetricInfo,
  localizeClubMetricLabel,
  localizeClubPhase,
  localizePartOf,
  localizeResultLetter,
  localizeShotSituation,
  localizeSituationKey,
  localizeStyleAxis,
  normalizeSpaces,
} from "../i18n/details-client.js";
import s from "./ClubScout.module.css";

export const clubStyles = s;

/** What a club read in progress says to screen readers. */
export function loadingLabel(state, td) {
  const p = state?.progress;
  if (p?.step === "league") {
    const league = p.league ? ` · ${p.league}` : "";
    return td
      ? td("club.loading.referential", { league, done: p.done, total: p.total })
      : `Construction du référentiel${league} · ${p.done} / ${p.total} clubs lus`;
  }
  return td ? td("club.loading.club") : "Lecture du club";
}

export function ClubLoading({ state, compact = false, children }) {
  const { td } = useI18n();
  if (state.status === "error")
    return (
      <div className={s.loading} role="alert">
        <strong>{td("club.loading.failed")}</strong>
        <span>{state.error}</span>
        {children}
      </div>
    );
  const label = loadingLabel(state, td);
  return compact ? (
    <Skeleton label={label} lines={4} />
  ) : (
    <ClubSkeleton label={label} />
  );
}

/* ------------------------------------------------------------- basics */

/**
 * A club the base knows in the season without any match statistics: its
 * results may be known (`played`), but there is nothing to rank yet.
 */
export function ClubEmptySeason({ dossier, played = 0, children }) {
  const { td } = useI18n();
  const games = td(pluralKey("club.empty.gamesPlayed", played), { count: played });
  return (
    <div className={s.loading} role="status" data-empty-season="">
      <Crest club={dossier} />
      <strong>{dossier.name}</strong>
      <span>
        {[dossier.league?.name, dossier.season].filter(Boolean).join(" · ")}
      </span>
      <span>
        {played
          ? td("club.empty.resultsNoStats", { games })
          : td("club.empty.noMatches")}
      </span>
      {played > 0 && <span>{td("club.empty.willFill")}</span>}
      {children}
    </div>
  );
}

/**
 * Plain images: the site's reveal deadline would freeze Media elements that
 * mount after a long read into their initials. The source goes through the
 * site's checked resolver, as Media's does: a Vega reference is read through
 * /api/assets, never from its reserved host; a refused one shows the initials.
 * A failure belongs to its source: a new url is a new attempt, as Media's (VI-30).
 */
/** The club pages' image is the site's Media (lazy, queued, decoded before it shows). */
export function Picture({
  name = "",
  url,
  className = "crest",
  round = false,
  label,
}) {
  return (
    <Media
      key={url || ""}
      name={name}
      url={url}
      kind={round ? "player" : "club"}
      className={`${className} ${s.picture}`}
      label={label}
    />
  );
}

export const Crest = ({ club, className = "crest", label }) => (
  <Picture
    name={club?.name || ""}
    url={club?.imageUrl}
    className={className}
    label={label}
  />
);

/** `fold`: on a phone the card shows closed, its heading alone (PhoneFold). */
export function Card({
  title,
  term,
  text,
  action,
  children,
  className = "",
  id,
  fold = false,
}) {
  const f = useCardFold(fold, title);
  return (
    <section className={`${s.card} ${className}`} id={id} {...f.section}>
      {(title || action) && (
        <div className={s.cardHead} {...f.head}>
          <div>
            {title && (
              <h3>
                <Term label={term}>{title}</Term>
              </h3>
            )}
            {text && <p className={f.part || undefined}>{text}</p>}
          </div>
          {action && (
            <div className={`${s.cardAction} ${f.part}`.trim()}>{action}</div>
          )}
          {f.button}
        </div>
      )}
      {f.wrap(children)}
    </section>
  );
}

export function Kpis({ items }) {
  return (
    <div className={s.kpis}>
      {items.map(([label, value, meta, tone, term]) => (
        <div key={term || label}>
          <span>
            <Term label={term}>{label}</Term>
          </span>
          <strong className={tone ? s[tone] : undefined}>{value}</strong>
          {meta && <small>{meta}</small>}
        </div>
      ))}
    </div>
  );
}

export function FormStrip({ rows, limit = 5 }) {
  const { td, lang, locale } = useI18n();
  return (
    <span className={s.form} aria-label={td("club.formAria")}>
      {rows.slice(-limit).map((row) => (
        <span
          key={row.match.id}
          data-result={row.result}
          title={`${dateShort(row.match.date, locale)} · ${td(row.side === "home" ? "club.vsShort" : "club.atShort")} ${row.opponent.name} · ${row.gf}–${row.ga}`}
        >
          {localizeResultLetter(row.result, lang)}
        </span>
      ))}
    </span>
  );
}

/** The « i » of a value: its own note, else the glossary's sentence for its name. */
export function Info({ text, label }) {
  const { lang } = useI18n();
  const glossary = useGlossary(lang);
  return <Hint text={text || explain(label, glossary)} label={label} />;
}

export const dateShort = (value, locale = "fr-FR") =>
  value
    ? formatLocalizedDate(value, locale, {
        day: "numeric",
        month: "short",
        timeZone: "UTC",
      })
    : "";
export const fmtNum = (value, digits = 0, signed = false, locale = "fr-FR") =>
  value == null || Number.isNaN(value)
    ? "—"
    : `${signed && value > 0 ? "+" : ""}${normalizeSpaces(
        Number(value).toLocaleString(locale, {
          minimumFractionDigits: digits,
          maximumFractionDigits: digits,
        }),
      )}`;
/** "1er", "15e"; a dash when there is no rank. */
export const ordinal = (n, lang = "fr") => (n == null ? "—" : formatOrdinal(n, lang));

/* ------------------------------------------------------- metric table */

function NeutralBar({ value }) {
  return (
    <div
      style={{
        height: 6,
        background: "var(--surface-subtle)",
        overflow: "hidden",
      }}
      aria-hidden="true"
    >
      <div
        style={{
          width: `${value}%`,
          height: "100%",
          background: "var(--muted-light)",
        }}
      />
    </div>
  );
}

/** Indicator, value, league median, rank and centile, one row per metric. */
export function MetricTable({ dossier, keys, club = dossier.self, caption }) {
  const { td, lang, locale } = useI18n();
  const total = dossier.clubs.length;
  return (
    <div className={s.tableScroll}>
      <table className={s.table}>
        {caption && <caption className="sr-only">{caption}</caption>}
        <thead>
          <tr>
            <th scope="col"><Term label="Indicateur">{td("club.col.indicator")}</Term></th>
            <th scope="col">{club.name}</th>
            <th scope="col"><Term label="Médiane">{td("club.col.median")}</Term></th>
            <th scope="col"><Term label="Rang">{td("club.col.rank")}</Term></th>
            <th scope="col"><Term label="Centile">{td("club.col.centile")}</Term></th>
          </tr>
        </thead>
        <tbody>
          {keys.map((key) => {
            const metric = METRICS[key],
              c = club.centiles?.[key],
              rank = club.ranks?.[key];
            const label = localizeClubMetricLabel(key, td, metric.label);
            const info = localizeClubMetricInfo(key, td, metric.info);
            return (
              <tr key={key}>
                <th scope="row">
                  <RankingTrigger target={{ type: "metric", key }}>
                    {label}
                    {metric.better === -1 ? " ↓" : ""}
                  </RankingTrigger>
                  <Info text={info} label={metric.label} />
                </th>
                <td>
                  {formatClubMetric(metric, club.values[key], locale, { total: metric.total })}
                </td>
                <td className={s.muted}>
                  {formatClubMetric(metric, dossier.stats[key]?.median, locale, {
                    total: metric.total,
                  })}
                </td>
                <td>{rank ? `${ordinal(rank, lang)} / ${total}` : "—"}</td>
                <td>
                  {c == null ? (
                    "—"
                  ) : (
                    <span className={s.centileCell}>
                      {metric.better === 0 ? (
                        <NeutralBar value={c} />
                      ) : (
                        <PercentileBar value={c} />
                      )}
                      <span>{c}</span>
                    </span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/* --------------------------------------------------------- phase bars */

export function PhaseBars({
  dossier,
  phases,
  club = dossier.self,
  base = false,
}) {
  const { td, lang } = useI18n();
  const glossary = useGlossary(lang);
  const total = dossier.clubs.length;
  return (
    <div className={s.phases}>
      {phases.map((phase) => {
        const value = club.phases?.[phase.key];
        const rank =
          value == null
            ? null
            : 1 +
              dossier.clubs.filter((c) => (c.phases[phase.key] ?? -1) > value)
                .length;
        return (
          <div className={s.phase} key={phase.key}>
            <span>
              <RankingTrigger target={{ type: "phase", key: phase.key, base }}>
                {localizeClubPhase(phase.key, td, phase.label)}
              </RankingTrigger>
              <Hint text={explain(phase.label, glossary)} label={phase.label} />
              <small>
                {rank
                  ? td("shared.rankOfTotal", { rank: ordinal(rank, lang), total })
                  : td("club.unranked")}
              </small>
            </span>
            {value == null ? <span /> : <PercentileBar value={value} />}
            <strong>{value ?? "—"}</strong>
          </div>
        );
      })}
    </div>
  );
}

/* -------------------------------------------------------- mirror bars */

/**
 * For / against reading, the core of a team: what the club produces on the
 * left, what it concedes on the right, league median as a tick on each side.
 */
export function MirrorBars({ dossier, rows, club = dossier.self }) {
  const { td, locale } = useI18n();
  const values = dossier.clubs;
  return (
    <div className={s.mirror}>
      <div className={s.mirrorHead}>
        <span />
        <span>{club.name}</span>
        <span />
        <span>{td("club.opponents")}</span>
        <span />
      </div>
      {rows.map(({ label, own, opp, digits = 1, unit = "" }) => {
        const ownValue = club.values[own],
          oppValue = club.values[opp];
        const all = values
          .flatMap((c) => [c.values[own], c.values[opp]])
          .filter((v) => v != null);
        const max = Math.max(...all, ownValue || 0, oppValue || 0) || 1;
        const ownMedian = dossier.stats[own]?.median,
          oppMedian = dossier.stats[opp]?.median;
        const pct = (v) =>
          `${Math.max(0, Math.min(100, (100 * (v || 0)) / max))}%`;
        return (
          <div className={s.mirrorRow} key={label}>
            <span>
              {fmtNum(ownValue, digits, false, locale)}
              {unit}
            </span>
            <span className={s.mirrorTrack} data-side="own">
              <i style={{ width: pct(ownValue) }} />
              {ownMedian != null && (
                <b
                  style={{ right: pct(ownMedian) }}
                  title={td("club.leagueMedian")}
                />
              )}
            </span>
            <span className={s.mirrorLabel}>{label}</span>
            <span className={s.mirrorTrack} data-side="opp">
              <i style={{ width: pct(oppValue) }} />
              {oppMedian != null && (
                <b
                  style={{ left: pct(oppMedian) }}
                  title={td("club.leagueMedian")}
                />
              )}
            </span>
            <span>
              {fmtNum(oppValue, digits, false, locale)}
              {unit}
            </span>
          </div>
        );
      })}
      <p className={s.note}>{td("club.medianLineNote")}</p>
    </div>
  );
}

/* --------------------------------------------------------- league plot */

/** Every league club placed on two indicators, crests as marks. */
export function LeaguePlot({
  dossier,
  x,
  y,
  invertY = false,
  invertX = false,
  xLabel,
  yLabel,
  quadrants = [],
  highlight = [],
  ratio,
  fill = false,
}) {
  const { td, locale } = useI18n();
  const [hover, setHover] = useState(null);
  const resolvedXLabel = xLabel || localizeClubMetricLabel(x, td, METRICS[x].label);
  const resolvedYLabel = yLabel || localizeClubMetricLabel(y, td, METRICS[y].label);
  const clubs = dossier.clubs.filter(
    (c) => c.values[x] != null && c.values[y] != null,
  );
  const xs = clubs.map((c) => c.values[x]),
    ys = clubs.map((c) => c.values[y]);
  const pad = (lo, hi) => (hi - lo || 1) * 0.1;
  const x0 = Math.min(...xs) - pad(Math.min(...xs), Math.max(...xs)),
    x1 = Math.max(...xs) + pad(Math.min(...xs), Math.max(...xs));
  const y0 = Math.min(...ys) - pad(Math.min(...ys), Math.max(...ys)),
    y1 = Math.max(...ys) + pad(Math.min(...ys), Math.max(...ys));
  const m = { l: 8, r: 3, t: 4, b: 10 };
  const px = (v) => {
    const t = (v - x0) / (x1 - x0);
    return m.l + (invertX ? 1 - t : t) * (100 - m.l - m.r);
  };
  const py = (v) => {
    const t = (v - y0) / (y1 - y0);
    return m.t + (invertY ? t : 1 - t) * (100 - m.t - m.b);
  };
  const mx = dossier.stats[x]?.median,
    my = dossier.stats[y]?.median;
  const ticks = (lo, hi) => [0.15, 0.5, 0.85].map((t) => lo + (hi - lo) * t);
  return (
    <div
      className={fill ? `${s.plot} ${s.plotFill}` : s.plot}
      style={ratio && !fill ? { aspectRatio: ratio } : undefined}
      onMouseLeave={() => setHover(null)}
    >
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        {ticks(x0, x1).map((v) => (
          <line
            key={`x${v}`}
            x1={px(v)}
            x2={px(v)}
            y1={m.t}
            y2={100 - m.b}
            className={s.plotGrid}
            vectorEffect="non-scaling-stroke"
          />
        ))}
        {ticks(y0, y1).map((v) => (
          <line
            key={`y${v}`}
            y1={py(v)}
            y2={py(v)}
            x1={m.l}
            x2={100 - m.r}
            className={s.plotGrid}
            vectorEffect="non-scaling-stroke"
          />
        ))}
        {mx != null && (
          <line
            x1={px(mx)}
            x2={px(mx)}
            y1={m.t}
            y2={100 - m.b}
            className={s.plotMedian}
            vectorEffect="non-scaling-stroke"
          />
        )}
        {my != null && (
          <line
            y1={py(my)}
            y2={py(my)}
            x1={m.l}
            x2={100 - m.r}
            className={s.plotMedian}
            vectorEffect="non-scaling-stroke"
          />
        )}
      </svg>
      {ticks(x0, x1).map((v) => (
        <span
          key={`xl${v}`}
          className={s.plotAxis}
          style={{
            position: "absolute",
            left: `${px(v)}%`,
            top: `${100 - m.b + 2}%`,
            transform: "translateX(-50%)",
            fontSize: 11,
            color: "var(--muted)",
          }}
        >
          {fmtNum(v, METRICS[x].digits, false, locale)}
        </span>
      ))}
      {ticks(y0, y1).map((v) => (
        <span
          key={`yl${v}`}
          style={{
            position: "absolute",
            left: 0,
            top: `${py(v)}%`,
            transform: "translateY(-50%)",
            fontSize: 11,
            color: "var(--muted)",
          }}
        >
          {fmtNum(v, METRICS[y].digits, false, locale)}
        </span>
      ))}
      <span
        style={{
          position: "absolute",
          right: `${m.r}%`,
          bottom: 0,
          fontSize: 11,
          color: "var(--muted)",
        }}
      >
        {resolvedXLabel} {invertX ? "←" : "→"}
      </span>
      <span
        style={{
          position: "absolute",
          left: `${m.l + 1}%`,
          top: 0,
          fontSize: 11,
          color: "var(--muted)",
        }}
      >
        {invertY ? "↓" : "↑"} {resolvedYLabel}
      </span>
      {quadrants.map(([text, corner]) => (
        <span
          key={text}
          className={s.quadrant}
          style={{
            [corner.includes("top") ? "top" : "bottom"]: corner.includes("top")
              ? `${m.t + 2}%`
              : `${m.b + 3}%`,
            [corner.includes("left") ? "left" : "right"]: corner.includes(
              "left",
            )
              ? `${m.l + 2}%`
              : `${m.r + 2}%`,
          }}
        >
          {text}
        </span>
      ))}
      {clubs.map((club) => (
        <span
          key={club.id}
          className={s.plotDot}
          // Every club shows its crest (user, 20 Nov 2026); a large referential draws them smaller.
          data-dense={clubs.length > 30 || undefined}
          data-self={club.id === dossier.id || highlight.includes(club.id)}
          style={{
            left: `${px(club.values[x])}%`,
            top: `${py(club.values[y])}%`,
          }}
          onMouseEnter={() => setHover(club)}
          tabIndex={0}
          onFocus={() => setHover(club)}
          onBlur={() => setHover(null)}
          aria-label={`${club.name} : ${formatClubMetric(METRICS[x], club.values[x], locale)}, ${formatClubMetric(METRICS[y], club.values[y], locale)}`}
        >
          <Crest club={club} />
        </span>
      ))}
      {hover && (
        <div
          className={s.plotTip}
          style={{
            left: `${px(hover.values[x])}%`,
            top: `${py(hover.values[y])}%`,
          }}
        >
          <strong>
            {hover.position}. {hover.name}
          </strong>
          <span>
            {localizeClubMetricLabel(x, td, METRICS[x].label)}{" "}
            <b>{formatClubMetric(METRICS[x], hover.values[x], locale)}</b>
          </span>
          <span>
            {localizeClubMetricLabel(y, td, METRICS[y].label)}{" "}
            <b>{formatClubMetric(METRICS[y], hover.values[y], locale)}</b>
          </span>
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------- style spectrum */

// A style axis drawn on a real scale (mock-up A, user, 22 Nov 2026): round graduations, the median, every club's crest
// at its value. Crests take lanes around the centre line in this order, each LANE px apart, a crest needing GAP px.
const SWARM = [0, 1, -1, 2, -2], LANE = 19, GAP = 19, EDGE = 16, MEDIAN_ROOM = 16;
const STEPS = [0.5, 1, 2, 2.5, 5, 10, 20];

/** Round graduations covering the values: the smallest step of STEPS giving at most six intervals, three marks at least. */
export function spectrumScale(values) {
  const lo = Math.min(...values),
    hi = Math.max(...values);
  const step = STEPS.find((s) => (hi - lo) / s <= 6) ?? Math.ceil((hi - lo) / 60) * 10;
  const ticks = [];
  for (let k = Math.floor(lo / step + 1e-9); ticks.length < 3 || ticks.at(-1) < hi - 1e-9; k++)
    ticks.push(Math.round(k * step * 1e6) / 1e6);
  return ticks;
}

const median = (values) => {
  const v = [...values].sort((a, b) => a - b),
    m = v.length >> 1;
  return v.length % 2 ? v[m] : (v[m - 1] + v[m]) / 2;
};

export function StyleSpectrum({
  dossier,
  club = dossier.self,
  axes = STYLE_AXES,
}) {
  // The club under the pointer, lit with its value on every axis.
  const [active, setActive] = useState(null);
  return (
    <div className={s.spectrum} data-active={active ? "" : undefined}>
      {axes.map((axis) => (
        <SpectrumRow key={axis.key} axis={axis} dossier={dossier} club={club} active={active} setActive={setActive} />
      ))}
    </div>
  );
}

function SpectrumRow({ axis, dossier, club, active, setActive }) {
  const { td, locale } = useI18n();
  const [ref, width] = useBoxWidth(640);
  const localizedAxis = localizeStyleAxis(axis, td);
  const metric = METRICS[axis.key];
  const metricLabel = localizeClubMetricLabel(axis.key, td, metric.label);
  const metricInfo = localizeClubMetricInfo(axis.key, td, metric.info);
  const value = club.values[axis.key];
  const others = dossier.clubs.filter((c) => c.id !== club.id && c.values[axis.key] != null);
  if (value == null || !others.length) return null;
  const all = [value, ...others.map((c) => c.values[axis.key])];
  const ticks = spectrumScale(all);
  const [lo, hi] = [ticks[0], ticks.at(-1)];
  const x = (v) => {
    const t = (v - lo) / (hi - lo);
    return EDGE + (axis.invert ? 1 - t : t) * (width - 2 * EDGE);
  };
  const mid = dossier.stats?.[axis.key]?.median ?? median(all);
  // Each crest on the first lane, in SWARM order, where it clears the last crest; past that, the freest lane.
  const last = new Map(),
    marks = [];
  for (const c of others.map((c) => ({ c, x: x(c.values[axis.key]) })).sort((a, b) => a.x - b.x)) {
    let lane = SWARM.find((l) => !last.has(l) || c.x - last.get(l) >= GAP);
    if (lane == null) lane = SWARM.reduce((best, l) => (last.get(l) < last.get(best) ? l : best));
    last.set(lane, c.x);
    marks.push({ ...c, lane });
  }
  const spread = Math.max(0, ...marks.map((m) => Math.abs(m.lane)));
  const swarm = Math.max(40, (2 * spread + 1) * LANE + 14);
  const centre = MEDIAN_ROOM + swarm / 2;
  const mark = (c, x, top, self) => {
    const on = active === c.id;
    const text = formatClubMetric(metric, c.values[axis.key], locale);
    return (
      <span
        key={c.id}
        className={self ? s.spectrumSelf : s.spectrumMark}
        data-club=""
        data-self={self ? "true" : undefined}
        data-name={c.name}
        data-value={text}
        data-raw={c.values[axis.key]}
        data-on={on ? "true" : undefined}
        role="img"
        aria-label={`${c.name} : ${text}`}
        style={{ left: x, top }}
        onPointerEnter={(e) => e.pointerType === "mouse" && setActive(c.id)}
        onPointerLeave={(e) => e.pointerType === "mouse" && setActive(null)}
        onPointerDown={(e) => e.pointerType !== "mouse" && setActive(on ? null : c.id)}
      >
        <Crest club={c} label />
        {on && (
          <span className={s.spectrumTag} data-tag="">
            {c.name} · {text}
          </span>
        )}
      </span>
    );
  };
  return (
    <div className={s.spectrumRow} data-axis={axis.key} ref={ref}>
      <div className={s.spectrumTitle}>
        <strong>
          {metricLabel}
          <Info text={metricInfo} label={metric.label} />
        </strong>
        <span data-self-value="">{formatClubMetric(metric, value, locale)}</span>
      </div>
      <div className={s.spectrumTrack} data-track="" style={{ height: MEDIAN_ROOM + swarm }}>
        {(axis.invert ? [...ticks].reverse() : ticks).map((t) => (
          <span key={t} className={s.spectrumGrid} data-grid={t} style={{ left: x(t), top: MEDIAN_ROOM }} />
        ))}
        <span className={s.spectrumMedian} data-median={mid} style={{ left: x(mid), top: MEDIAN_ROOM }} />
        <span className={s.spectrumMedianLabel} data-median-label="" style={{ left: x(mid) }}>
          {td("club.medianPrefix", { value: formatClubMetric(metric, mid, locale) })}
        </span>
        {marks.map(({ c, x: at, lane }) => mark(c, at, centre + lane * LANE))}
        {mark(club, x(value), centre, true)}
      </div>
      <div className={s.spectrumAxis}>
        {/* Left to right as drawn; the two end labels held inside the row. */}
        {(axis.invert ? [...ticks].reverse() : ticks).map((t, i, list) => (
          <span
            key={t}
            data-tick={t}
            style={i === list.length - 1 ? { right: 0 } : i === 0 ? { left: 0 } : { left: x(t) }}
            data-edge={i === 0 ? "start" : i === list.length - 1 ? "end" : undefined}
          >
            {formatClubMetric(metric, t, locale).replace(/[,.]0(?=\D|$)/, "")}
          </span>
        ))}
      </div>
      <div className={s.spectrumEnds}>
        <span>← {axis.invert ? localizedAxis.high : localizedAxis.low}</span>
        <span>{axis.invert ? localizedAxis.low : localizedAxis.high} →</span>
      </div>
    </div>
  );
}

/** Plain-language tags derived from the style centiles. */
export function styleTags(club, td) {
  const c = club.centiles || {},
    tags = [];
  const label = (key, fr) => (td ? td(key) : fr);
  if (c.possession >= 75) tags.push(label("club.tag.dominantPossession", "Possession dominante"));
  else if (c.possession <= 25) tags.push(label("club.tag.withoutBall", "Accepte de ne pas avoir le ballon"));
  if (c.fieldTilt >= 75) tags.push(label("club.tag.oppHalf", "Installé dans le camp adverse"));
  if (c.ppda >= 75) tags.push(label("club.tag.highPress", "Pressing haut et agressif"));
  else if (c.ppda <= 25) tags.push(label("club.tag.lowBlock", "Bloc qui attend l’adversaire"));
  if (c.directness >= 75) tags.push(label("club.tag.directPlay", "Jeu direct, longs ballons"));
  else if (c.directness <= 25) tags.push(label("club.tag.shortBuildup", "Relance courte"));
  if (c.crosses >= 75) tags.push(label("club.tag.manyCrosses", "Beaucoup de centres"));
  if (c.setShare >= 75) tags.push(label("club.tag.setPieceThreat", "Dangereux sur coups de pied arrêtés"));
  if (c.xgPerShot >= 75) tags.push(label("club.tag.highShotQuality", "Tirs de grande qualité"));
  if (c.xga >= 75) tags.push(label("club.tag.tightDefence", "Défense qui concède peu"));
  if (c.duels >= 75) tags.push(label("club.tag.duelWinner", "Gagne ses duels"));
  if (c.finishing >= 80) tags.push(label("club.tag.overperformingXg", "Finition au-dessus des xG"));
  else if (c.finishing <= 20) tags.push(label("club.tag.underperformingXg", "Finition en dessous des xG"));
  return tags.slice(0, 6);
}

/* ---------------------------------------------------------- line chart */

/** A box's laid-out width, measured: a chart drawn at it keeps its text at its own size.
 * `fallback` until measured (the server's rendering, a test). */
export function useBoxWidth(fallback) {
  // A callback ref: the box may appear after the first rendering (data still loading).
  const [node, setNode] = useState(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    if (!node) return undefined;
    const read = () => node.clientWidth && setWidth(Math.round(node.clientWidth));
    read();
    if (typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(read);
    observer.observe(node);
    return () => observer.disconnect();
  }, [node]);
  return [setNode, width];
}

const DAY_MS = 86_400_000;
const dayOf = (iso) => Date.parse(`${String(iso).slice(0, 10)}T00:00:00Z`);
const nextMonth = (time) => {
  const d = new Date(time);
  return Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 1);
};
/** A tick label: whole numbers bare, halves with their decimal. */
const tickText = (v, locale = "fr-FR") => fmtNum(v, Number.isInteger(v) ? 0 : 1, false, locale);

const bothXg = (row) => row.own?.xg != null && row.opp?.xg != null;
const shortSeason = (season) => String(season).replace(/^20(\d\d)\/20(\d\d)$/, "$1/$2");

/**
 * The mean of each match's last `size` matches, xG for and against, with how many matches it holds
 * (`n`) and how many come from the previous season (`fromPrev`). `lead` holds the previous season's
 * rows that complete the first windows; without it (null) a mean waits for `size` matches.
 */
function rollingMeans(rows, lead, size) {
  const series = [...(lead || []), ...rows],
    off = series.length - rows.length;
  return rows.map((row, i) => {
    const window = series.slice(Math.max(0, off + i - size + 1), off + i + 1);
    if (!lead && window.length < size) return null;
    return {
      for: window.reduce((sum, r) => sum + r.own.xg, 0) / window.length,
      against: window.reduce((sum, r) => sum + r.opp.xg, 0) / window.length,
      n: window.length,
      fromPrev: window.filter((r) => r.match.season !== row.match.season).length,
    };
  });
}

/** What the card says a mean is made of. */
function meanLabel(mean, size, prevSeason, td) {
  const prev = mean.fromPrev
    ? td("club.xg.fromPrevSuffix", { count: mean.fromPrev, season: prevSeason })
    : "";
  return mean.n < size
    ? td(pluralKey("club.xg.meanOf", mean.n), { count: mean.n, prev })
    : td("club.xg.meanWindow", { size, prev });
}

/**
 * The club's xG for and against: each match a dot at its real date, the means over the last
 * `window` matches as two lines, the space between them coloured by the side ahead. Drawn at its
 * measured width; the match nearest the pointer gets its card.
 * `previous` (the previous season's rows; undefined while read) completes the first windows with
 * its last matches; without any, the first means are partial. Both are drawn dashed and fainter
 * until the first mean of `window` matches of the season alone.
 */
export function XgTrend({ rows, previous, window = 5 }) {
  const { td, locale } = useI18n();
  const [ref, width] = useBoxWidth(720);
  const [active, setActive] = useState(null);
  const usable = rows.filter(bothXg);
  if (!usable.length) return <p className={s.muted}>{td("club.xg.notSpecified")}</p>;
  const FOR = "var(--accent)",
    AGAINST = "var(--mq-series-2)";
  const phone = width < 560;
  const height = phone ? 220 : 260;
  const m = { t: 12, r: phone ? 8 : 104, b: 26, l: 30 };
  const iw = width - m.l - m.r,
    ih = height - m.t - m.b;
  const days = usable.map((row) => dayOf(row.match.date));
  const pad = usable.length > 1 ? 4 * DAY_MS : 15 * DAY_MS;
  const t0 = days[0] - pad,
    t1 = days[days.length - 1] + pad;
  const x = (t) => m.l + ((t - t0) / (t1 - t0)) * iw;
  const xg = usable.map((row) => row.own.xg),
    xga = usable.map((row) => row.opp.xg);
  const first = usable[0]?.match.date;
  const lead =
    previous === undefined
      ? null
      : previous
          .filter((row) => bothXg(row) && row.match.date < first)
          .slice(-(window - 1));
  const means = rollingMeans(usable, lead, window);
  const meanFor = means.map((v) => v?.for ?? null),
    meanAgainst = means.map((v) => v?.against ?? null);
  const prevSeason = lead?.[0]?.match.season;
  // The first mean of `window` matches of this season alone: before it, the start is dashed.
  const pure = means.findIndex((v) => v && v.n === window && !v.fromPrev);
  const split = pure < 0 ? usable.length - 1 : pure;
  const leadKind = !means[0] || split === 0 ? null : prevSeason ? "previous" : "partial";
  const peak = Math.max(0.5, ...xg, ...xga);
  let step = peak > 2.5 ? 1 : 0.5;
  if (peak / step > 6) step *= 2;
  const top = Math.max(Math.ceil(peak / step) * step, peak * 1.04);
  const ticks = [];
  for (let v = 0; v <= top + 1e-9; v += step) ticks.push(v);
  const y = (v) => m.t + (1 - v / top) * ih;
  const months = [];
  for (let t = nextMonth(t0); t < t1; t = nextMonth(t)) months.push(t);
  const monthLabel = (t) =>
    formatLocalizedDate(new Date(t), locale, { month: "short", timeZone: "UTC" });
  const known = usable.map((_, i) => i).filter((i) => meanFor[i] != null);
  const line = (values, from = 0, to = usable.length - 1) =>
    known
      .filter((i) => i >= from && i <= to)
      .map((i, k) => `${k ? "L" : "M"}${x(days[i])},${y(values[i])}`)
      .join("");
  // The space between the two means, cut where they cross: blue where the club creates more.
  const gaps = [];
  for (let k = 0; k < known.length - 1; k++) {
    const i = known[k],
      j = known[k + 1];
    const lerp = (a, b, t) => a + (b - a) * t;
    const piece = (ta, tb) => {
      const [xa, xb] = [lerp(days[i], days[j], ta), lerp(days[i], days[j], tb)];
      const [fa, fb] = [lerp(meanFor[i], meanFor[j], ta), lerp(meanFor[i], meanFor[j], tb)];
      const [ga, gb] = [lerp(meanAgainst[i], meanAgainst[j], ta), lerp(meanAgainst[i], meanAgainst[j], tb)];
      gaps.push({
        d: `M${x(xa)},${y(fa)}L${x(xb)},${y(fb)}L${x(xb)},${y(gb)}L${x(xa)},${y(ga)}Z`,
        ahead: fa + fb >= ga + gb,
        faint: i < split,
      });
    };
    const d0 = meanFor[i] - meanAgainst[i],
      d1 = meanFor[j] - meanAgainst[j];
    if (d0 * d1 < 0) {
      const t = d0 / (d0 - d1);
      piece(0, t);
      piece(t, 1);
    } else piece(0, 1);
  }
  const last = usable.length - 1;
  const ends =
    meanFor[last] == null
      ? []
      : [
          ["for", meanFor[last], FOR, td("club.xg.for")],
          ["against", meanAgainst[last], AGAINST, td("club.xg.against")],
        ];
  // Labels at the right end, kept apart when the two means meet.
  let labelY = ends.map(([, v]) => y(v));
  if (ends.length && Math.abs(labelY[0] - labelY[1]) < 30) {
    const mid = (labelY[0] + labelY[1]) / 2;
    labelY = labelY[0] <= labelY[1] ? [mid - 15, mid + 15] : [mid + 15, mid - 15];
  }
  const pick = (event) => {
    const box = event.currentTarget.getBoundingClientRect();
    const vx = event.clientX - box.left;
    let best = 0;
    days.forEach((d, i) => {
      if (Math.abs(x(d) - vx) < Math.abs(x(days[best]) - vx)) best = i;
    });
    setActive(best);
  };
  const row = active == null ? null : usable[active];
  return (
    <div ref={ref} className={s.xgTrend}>
      <div className={s.trendLegend} data-legend>
        <span>
          <i style={{ background: FOR }} />
          {td("club.xg.forMean", { window })}
        </span>
        <span>
          <i style={{ background: AGAINST }} />
          {td("club.xg.againstMean", { window })}
        </span>
        <span>
          <i className={s.legendDot} />
          {td("club.xg.oneMatch")}
        </span>
        {leadKind && (
          <span data-legend-lead={leadKind}>
            <i className={s.legendDash} />
            {leadKind === "previous"
              ? td("club.xg.withPrevSeason", { season: shortSeason(prevSeason) })
              : td("club.xg.fewerMatches", { window })}
          </span>
        )}
      </div>
      <div className={s.xgPlot}>
      <svg
        data-chart="xg-trend"
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={td("club.xg.chartAria", { window })}
        className={s.xgSvg}
        onPointerMove={pick}
        onPointerDown={pick}
        onPointerLeave={() => setActive(null)}
      >
        {ticks.map((v) => (
          <g key={v}>
            <line
              x1={m.l}
              x2={width - m.r}
              y1={y(v)}
              y2={y(v)}
              stroke={v ? "var(--grid)" : "var(--border-strong)"}
              strokeDasharray={v ? "2 3" : undefined}
            />
            <text data-tick="y" x={m.l - 8} y={y(v) + 4} textAnchor="end" className={s.axisText}>
              {tickText(v, locale)}
            </text>
          </g>
        ))}
        {months.map((t) => (
          <g key={t}>
            <line x1={x(t)} x2={x(t)} y1={m.t} y2={height - m.b} stroke="var(--grid)" strokeDasharray="2 3" />
            <text x={x(t) + 4} y={height - 8} className={s.axisText}>
              {monthLabel(t)}
            </text>
          </g>
        ))}
        {(!months.length || x(months[0]) - m.l > 40) && (
          <text x={m.l + 2} y={height - 8} className={s.axisText}>
            {monthLabel(t0)}
          </text>
        )}
        {gaps.map((gap, i) => (
          <path key={i} d={gap.d} fill={gap.ahead ? FOR : AGAINST} opacity={gap.faint ? 0.08 : 0.2} />
        ))}
        {active != null && (
          <line x1={x(days[active])} x2={x(days[active])} y1={m.t} y2={height - m.b} stroke="var(--border-strong)" />
        )}
        {usable.map((r, i) => (
          <g key={r.match.id ?? i} opacity={active == null || active === i ? 1 : 0.6}>
            <circle data-dot="against" data-match={r.match.id} cx={x(days[i])} cy={y(r.opp.xg)} r={active === i ? 4.5 : 3} fill={AGAINST} fillOpacity={active === i ? 1 : 0.55} />
            <circle data-dot="for" data-match={r.match.id} cx={x(days[i])} cy={y(r.own.xg)} r={active === i ? 4.5 : 3} fill={FOR} fillOpacity={active === i ? 1 : 0.55} />
          </g>
        ))}
        {known.length > 1 &&
          [
            ["against", meanAgainst, AGAINST],
            ["for", meanFor, FOR],
          ].map(([key, values, color]) => (
            <g key={key}>
              {leadKind && (
                <path
                  data-mean={key}
                  data-part="lead"
                  d={line(values, 0, split)}
                  fill="none"
                  stroke={color}
                  strokeWidth="2"
                  strokeDasharray="4 4"
                  strokeOpacity="0.6"
                  strokeLinejoin="round"
                />
              )}
              {split < usable.length - 1 && (
                <path
                  data-mean={key}
                  data-part="full"
                  d={line(values, leadKind ? split : 0)}
                  fill="none"
                  stroke={color}
                  strokeWidth="2.25"
                  strokeLinejoin="round"
                />
              )}
            </g>
          ))}
        {ends.map(([key, v, color, label], k) => (
          <g key={key}>
            <circle cx={x(days[last])} cy={y(v)} r="4.5" fill={color} stroke="var(--bg)" strokeWidth="2" />
            {!phone && (
              <>
                <text data-end={key} x={x(days[last]) + 12} y={labelY[k] - 1} className={s.endValue}>
                  {fmtNum(v, 2, false, locale)}
                </text>
                <text x={x(days[last]) + 12} y={labelY[k] + 13} className={s.axisText}>
                  {label}
                </text>
              </>
            )}
          </g>
        ))}
      </svg>
      {row && (
        <div
          className={`${s.plotTip} ${s.sideTip}`}
          data-tip
          data-flip={x(days[active]) > width / 2 || undefined}
          style={{ left: x(days[active]), top: height / 2 }}
        >
          <strong>
            {dateShort(row.match.date, locale)} · {td(row.side === "home" ? "club.vsShort" : "club.atShort")} {row.opponent.name} {row.gf}–{row.ga}
          </strong>
          {row.match.league && <small className={s.tipNote}>{row.match.league}</small>}
          <span>
            {td("club.xg.for")} <b>{fmtNum(row.own.xg, 2, false, locale)}</b>
          </span>
          <span>
            {td("club.xg.against")} <b>{fmtNum(row.opp.xg, 2, false, locale)}</b>
          </span>
          {meanFor[active] != null && (
            <>
              <small className={s.plotTipRule}>{meanLabel(means[active], window, prevSeason, td)}</small>
              <span>
                {td("club.xg.forShort")} <b>{fmtNum(meanFor[active], 2, false, locale)}</b>
              </span>
              <span>
                {td("club.xg.againstShort")} <b>{fmtNum(meanAgainst[active], 2, false, locale)}</b>
              </span>
            </>
          )}
        </div>
      )}
      </div>
    </div>
  );
}

/* --------------------------------------------------------- goal periods */

export function GoalPeriods({ times }) {
  const { td } = useI18n();
  const labels = ["0–15′", "16–30′", "31–45′", "46–60′", "61–75′", "76–90′+"];
  const max = Math.max(1, ...times.for, ...times.against);
  return (
    <>
      <div className={s.trendLegend}>
        <span>
          <i style={{ background: "var(--accent)" }} /> {td("club.goals.scored")}
        </span>
        <span>
          <i style={{ background: "var(--mq-series-2)" }} /> {td("club.goals.conceded")}
        </span>
      </div>
      <div
        className={s.periods}
        role="table"
        aria-label={td("club.goals.periodsAria")}
      >
        {labels.map((label, i) => (
          <div className={s.period} key={label} role="row">
            <div className={s.periodBars} aria-hidden="true">
              <i style={{ height: `${(100 * times.for[i]) / max}%` }} />
              <i style={{ height: `${(100 * times.against[i]) / max}%` }} />
            </div>
            <span className={s.periodValues} role="cell">
              {times.for[i]} – {times.against[i]}
            </span>
            <span role="rowheader">{label}</span>
          </div>
        ))}
      </div>
    </>
  );
}

/* ----------------------------------------------------------- game state */

export function GameState({ states }) {
  const { td, lang, locale } = useI18n();
  // No match of known chronology: the time in each state is unknown, not 0 %.
  const minutes = states.minutes;
  const total = minutes
    ? minutes.lead + minutes.level + minutes.behind || 1
    : null;
  const pct = (v) => (total ? (100 * v) / total : 0);
  const pctSep = lang === "fr" ? " %" : "%";
  const share = (v) => (total ? `${fmtNum(pct(v), 0, false, locale)}${pctSep}` : "—");
  const wL = localizeResultLetter("V", lang);
  const dL = localizeResultLetter("N", lang);
  const lL = localizeResultLetter("D", lang);
  const line = (bucket) =>
    bucket.matches
      ? `${bucket.w}${wL} ${bucket.d}${dL} ${bucket.l}${lL} · ${fmtNum(bucket.points / bucket.matches, 2, false, locale)} ${td("club.state.ptsPerMatchShort")}`
      : "—";
  const halfMatches = states.halfMatches ?? states.matches;
  return (
    <div className={s.stack}>
      <div>
        <div className={s.stateBar} aria-hidden="true">
          <i style={{ width: `${pct(minutes?.lead)}%` }} />
          <i style={{ width: `${pct(minutes?.level)}%` }} />
          <i style={{ width: `${pct(minutes?.behind)}%` }} />
        </div>
        <div className={s.stateLegend}>
          <span>
            {td("club.state.leading")} <b>{share(minutes?.lead)}</b>
          </span>
          <span>
            {td("club.state.level")} <b>{share(minutes?.level)}</b>
          </span>
          <span>
            {td("club.state.behind")} <b>{share(minutes?.behind)}</b>
          </span>
          <span>{td("club.state.ofPlayingTime")}</span>
        </div>
      </div>
      <dl className={s.facts}>
        <div>
          <dt>{td("club.state.scoredFirst")}</dt>
          <dd>
            {states.scoredFirst.matches} <small>{td("club.state.matchesUnit")}</small>
          </dd>
          <small>{line(states.scoredFirst)}</small>
        </div>
        <div>
          <dt>{td("club.state.concededFirst")}</dt>
          <dd>
            {states.concededFirst.matches} <small>{td("club.state.matchesUnit")}</small>
          </dd>
          <small>{line(states.concededFirst)}</small>
        </div>
        <div>
          <dt>{td("club.state.pointsFromBehind")}</dt>
          <dd>{states.pointsFromBehind}</dd>
          <small>
            {td("club.state.comebacksNote", { count: states.comebacks.length })}
          </small>
        </div>
        <div>
          <dt>{td("club.state.pointsDropped")}</dt>
          <dd>{states.pointsDropped}</dd>
          <small>
            {td("club.state.collapsesNote", { count: states.collapses.length })}
          </small>
        </div>
        {states.halves && halfMatches > 0 && (
          <>
            {[
              [td("club.state.firstHalf"), states.halves.first],
              [td("club.state.secondHalf"), states.halves.second],
            ].map(([label, half]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>
                  {half.gf - half.ga > 0 ? "+" : ""}
                  {half.gf - half.ga} <small>{td("club.state.goalDiffUnit")}</small>
                </dd>
                <small>
                  {td("club.state.scoredConceded", { gf: half.gf, ga: half.ga })}
                </small>
              </div>
            ))}
          </>
        )}
      </dl>
      <p className={s.note}>
        {td("club.state.chronoNote", { count: states.matches })}
        {states.halves &&
          halfMatches > 0 &&
          (halfMatches < states.matches
            ? td("club.state.halftimeClausePart", {
                part: halfMatches,
                htPts: states.halves.halfTimePoints,
                pts: states.halves.points,
              })
            : td("club.state.halftimeClauseAll", {
                htPts: states.halves.halfTimePoints,
                pts: states.halves.points,
              }))}
      </p>
    </div>
  );
}

/* ------------------------------------------------------- shots, maps */

const OUTCOME_KEY = {
  goal: "club.shots.outcome.goal",
  saved: "club.shots.outcome.saved",
  off: "club.shots.outcome.off",
  blocked: "club.shots.outcome.blocked",
};

/** A shot's mark radius in pixels, by its xG: the same on every screen, so the key holds. */
const shotRadius = (xg) => 2 + Math.sqrt(Math.max(0, xg)) * 17;

/** Half pitch for a whole season of team shots, drawn at its measured width: goals filled in the
 * side's colour, saved shots filled grey, the others hollow; size by xG; a dashed arc at the
 * shots' mean distance; the shot nearest the pointer gets its card. */
function TeamShotMap({ side, title, shots, goalColor, depth }) {
  const { td, locale } = useI18n();
  const [ref, measured] = useBoxWidth(560);
  const [active, setActive] = useState(null);
  const clip = useId();
  const w = Math.min(measured, 600);
  const near = shots.filter((shot) => shot.x <= 40);
  const dist = (shot) => Math.hypot(shot.x, shot.y - 34);
  const total = sumKnown(shots.map((shot) => shot.xg));
  const goals = shots.filter((shot) => shot.outcome === "goal").length;
  const meanDist = shots.length
    ? shots.reduce((sum, shot) => sum + dist(shot), 0) / shots.length
    : null;
  const k = w / 68;
  const top = 2.6 * k;
  const h = top + depth * k;
  const X = (across) => across * k,
    Y = (out) => top + out * k;
  const radius = (shot) => (Number.isFinite(shot.xg) ? shotRadius(shot.xg) : 2);
  const kind = (shot) =>
    shot.outcome === "goal" ? "goal" : shot.outcome === "saved" ? "saved" : "miss";
  const order = { miss: 0, saved: 1, goal: 2 };
  const drawn = [...near].sort(
    (a, b) =>
      order[kind(a)] - order[kind(b)] ||
      (Number.isFinite(b.xg) ? b.xg : -1) - (Number.isFinite(a.xg) ? a.xg : -1),
  );
  const pick = (event) => {
    const box = event.currentTarget.getBoundingClientRect();
    const px = event.clientX - box.left,
      py = event.clientY - box.top;
    let best = null,
      bestD = Infinity;
    for (const shot of near) {
      const d = Math.hypot(X(shot.y) - px, Y(shot.x) - py) - radius(shot);
      if (d < bestD) [best, bestD] = [shot, d];
    }
    setActive(bestD <= 10 ? best : null);
  };
  const line = { fill: "none", stroke: "var(--mq-pitch-line)", strokeWidth: 1.25 };
  const figures = [
    ["shots", td("club.shots.fig.shots"), String(shots.length)],
    ["xg", "xG", fmtNum(total, 1, false, locale)],
    ["goals", td("club.shots.fig.goals"), String(goals)],
    [
      "diff",
      td("club.shots.fig.diff"),
      total == null ? "—" : fmtNum(goals - total, 1, true, locale).replace("-", "−"),
    ],
    [
      "perShot",
      td("club.shots.fig.perShot"),
      total == null || !shots.length ? "—" : fmtNum(total / shots.length, 2, false, locale),
    ],
    [
      "distance",
      td("club.shots.fig.avgDist"),
      meanDist == null ? "—" : `${fmtNum(meanDist, 1, false, locale)} m`,
    ],
  ];
  const arcLabel = meanDist != null && meanDist < depth - 1;
  return (
    <div data-shotmap={side} className={s.shotMap}>
      <strong className={s.shotTitle}>{title}</strong>
      <dl className={s.shotFigures}>
        {figures.map(([key, label, value]) => (
          <div key={key} data-figure={key}>
            <dt>{label}</dt>
            <dd>
              <b>{value}</b>
            </dd>
          </div>
        ))}
      </dl>
      <div ref={ref} className={s.shotPlot}>
        <svg
          width={w}
          height={h}
          viewBox={`0 0 ${w} ${h}`}
          role="img"
          aria-label={td("club.shots.aria", {
            title,
            shots: shots.length,
            xg: fmtNum(total, 1, false, locale),
            goals,
          })}
          onPointerMove={pick}
          onPointerDown={pick}
          onPointerLeave={() => setActive(null)}
        >
          <defs>
            <clipPath id={clip}>
              <rect x="0" y={top} width={w} height={depth * k} />
            </clipPath>
          </defs>
          <rect x="0" y={top} width={w} height={depth * k} fill="var(--mq-pitch)" />
          <line x1="0" x2={w} y1={top} y2={top} {...line} />
          <rect x={X(13.85)} y={top} width={40.3 * k} height={16.5 * k} {...line} />
          <rect x={X(24.85)} y={top} width={18.3 * k} height={5.5 * k} {...line} />
          <path d={`M${X(34 - 7.3)} ${Y(16.5)}A${9.15 * k} ${9.15 * k} 0 0 0 ${X(34 + 7.3)} ${Y(16.5)}`} {...line} />
          <circle cx={X(34)} cy={Y(11)} r="1.6" fill="var(--mq-pitch-line)" />
          <rect x={X(30.34)} y={top - 2.2 * k} width={7.32 * k} height={2.2 * k} fill="none" stroke="var(--muted)" strokeWidth="1.5" />
          {meanDist != null && (
            <g clipPath={`url(#${clip})`}>
              <circle data-arc cx={X(34)} cy={top} r={meanDist * k} fill="none" stroke="var(--muted)" strokeDasharray="3 4" opacity="0.7" />
            </g>
          )}
          {arcLabel && (
            <text
              x={X(34) + meanDist * k * Math.cos(Math.PI * 0.08) + 6}
              y={top + meanDist * k * Math.sin(Math.PI * 0.08) + 4}
              className={s.axisText}
            >
              {fmtNum(meanDist, 1, false, locale)} m
            </text>
          )}
          {drawn.map((shot) => {
            const mark = kind(shot);
            const unknown = !Number.isFinite(shot.xg);
            const common = { "data-mark": mark, cx: X(shot.y), cy: Y(shot.x), r: radius(shot), strokeDasharray: unknown ? "2 2" : undefined };
            return mark === "goal" ? (
              <circle key={shot.id} {...common} fill={goalColor} stroke="var(--mq-pitch)" strokeWidth="1.5" />
            ) : mark === "saved" ? (
              <circle key={shot.id} {...common} fill="var(--muted-light)" fillOpacity="0.45" stroke="var(--mq-pitch)" strokeWidth="1" />
            ) : (
              <circle key={shot.id} {...common} fill="none" stroke="var(--muted)" strokeOpacity="0.6" strokeWidth="1" />
            );
          })}
          {active && (
            <circle cx={X(active.y)} cy={Y(active.x)} r={radius(active) + 3} fill="none" stroke="var(--ink-strong)" strokeWidth="1.5" />
          )}
        </svg>
        {active && (
          <div
            className={`${s.plotTip} ${s.sideTip}`}
            data-tip
            data-flip={X(active.y) > w / 2 || undefined}
            style={{ left: X(active.y), top: Y(active.x) }}
          >
            <strong>
              {active.player || "—"}
              {active.minute != null ? ` · ${active.minute}′` : ""}
            </strong>
            <small className={s.tipNote}>
              {[dateShort(active.date, locale), active.opponent].filter(Boolean).join(" · ")}
            </small>
            <span>
              {td("chart.outcomeLabel")}{" "}
              <b>{OUTCOME_KEY[active.outcome] ? td(OUTCOME_KEY[active.outcome]) : "—"}</b>
            </span>
            <span>
              xG{" "}
              <b>
                {Number.isFinite(active.xg)
                  ? fmtNum(active.xg, 2, false, locale)
                  : td("club.shots.unavailable")}
              </b>
            </span>
            <span>
              {td("chart.situationLabel")} <b>{localizeShotSituation(active.situation, td)}</b>
            </span>
            <span>
              {td("club.shots.distanceLabel")} <b>{fmtNum(dist(active), 1, false, locale)} m</b>
            </span>
          </div>
        )}
      </div>
    </div>
  );
}

export function ShotPair({ profile, own, against }) {
  const { td, locale } = useI18n();
  const ownTitle = own || td("club.shots.clubOwn");
  const againstTitle = against || td("club.shots.conceded");
  // One depth for both halves, fitted to the farthest shot drawn: the two maps compare.
  const far = [...profile.mapFor, ...profile.mapAgainst].map((shot) => shot.x).filter((x) => x <= 40);
  const depth = Math.min(40, Math.max(28, Math.ceil(Math.max(0, ...far) + 2)));
  return (
    <div className={s.shotPair}>
      <div className={s.pitchPair}>
        <TeamShotMap side="for" title={ownTitle} shots={profile.mapFor} goalColor="var(--accent)" depth={depth} />
        <TeamShotMap side="against" title={againstTitle} shots={profile.mapAgainst} goalColor="var(--mq-series-2)" depth={depth} />
      </div>
      <div className={s.trendLegend}>
        <span>
          <i className={s.legendDot} style={{ background: "var(--accent)" }} /> {td("club.shots.legendGoalFor")}
        </span>
        <span>
          <i className={s.legendDot} style={{ background: "var(--mq-series-2)" }} /> {td("club.shots.legendGoalAgainst")}
        </span>
        <span>
          <i className={s.legendDot} style={{ background: "color-mix(in srgb, var(--muted-light) 55%, transparent)" }} /> {td("club.shots.legendSaved")}
        </span>
        <span>
          <i className={s.legendRing} /> {td("club.shots.legendOffBlocked")}
        </span>
        <span>
          <i className={s.legendDash} /> {td("club.shots.legendAvgDist")}
        </span>
        <span className={s.sizeKey}>
          {td("club.shots.legendSizeXg")}
          {[0.05, 0.2, 0.5].map((v) => (
            <span key={v}>
              <i style={{ width: 2 * shotRadius(v), height: 2 * shotRadius(v) }} />
              {fmtNum(v, 2, false, locale)}
            </span>
          ))}
        </span>
      </div>
    </div>
  );
}

export function SituationTable({ profile }) {
  const { td, locale } = useI18n();
  const keys = Object.keys(SITUATION_LABELS);
  return (
    <div className={s.tableScroll}>
      <table className={s.table}>
        <caption className="sr-only">{td("club.sitTable.caption")}</caption>
        <thead>
          <tr>
            <th scope="col"><Term label="Situation">{td("chart.situationLabel")}</Term></th>
            <th scope="col"><Term label="Tirs pour">{td("club.sitTable.shotsFor")}</Term></th>
            <th scope="col"><Term label="xG pour">{td("club.sitTable.xgFor")}</Term></th>
            <th scope="col"><Term label="Buts">{td("club.shots.fig.goals")}</Term></th>
            <th scope="col"><Term label="Tirs contre">{td("club.sitTable.shotsAgainst")}</Term></th>
            <th scope="col"><Term label="xG contre">{td("club.sitTable.xgAgainst")}</Term></th>
            <th scope="col"><Term label="Encaissés">{td("club.sitTable.conceded")}</Term></th>
          </tr>
        </thead>
        <tbody>
          {keys.map((key) => (
            <tr key={key}>
              <th scope="row">{localizeSituationKey(key, td, SITUATION_LABELS[key])}</th>
              <td>{profile.for[key].shots}</td>
              <td>{fmtNum(profile.for[key].xg, 1, false, locale)}</td>
              <td>{profile.for[key].goals}</td>
              <td>{profile.against[key].shots}</td>
              <td>{fmtNum(profile.against[key].xg, 1, false, locale)}</td>
              <td>{profile.against[key].goals}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* --------------------------------------------------------------- matches */

/**
 * A club match row: a link to the match's page (as MatchLink), or a plain row when the
 * match has no page.
 */
export function MatchRowLink({ match, className, children }) {
  const f = useFootballData();
  const upcoming = match.status === "not_started";
  if (!match.id || String(match.id).startsWith("uefa:"))
    return <div className={className}>{children}</div>;
  return (
    <Link
      prefetch={false}
      className={`${className} ${s.matchLink}`}
      href={f.href("/matchs/", {
        tab: upcoming ? "upcoming" : "results",
        ...(upcoming ? { from: "upcoming" } : {}),
        id: match.id,
        competition: match.league?.id || match.leagueId || "",
        sourceSeason: match.season || "",
      })}
    >
      {children}
    </Link>
  );
}

export function MatchRows({ rows, limit = 99, competitionName = true }) {
  const { td, lang, locale } = useI18n();
  const max = Math.max(
    1,
    ...rows.flatMap((row) => (row.own ? [row.own.xg, row.opp.xg] : [])),
  );
  return (
    <div className={s.matchList}>
      {[...rows]
        .reverse()
        .slice(0, limit)
        .map((row) => (
          <MatchRowLink className={s.matchRow} key={row.match.id} match={row.match}>
            <span className={s.matchDate}>{dateShort(row.match.date, locale)}</span>
            <span className={s.form}>
              <span data-result={row.result}>{localizeResultLetter(row.result, lang)}</span>
            </span>
            <span className={s.matchOpp}>
              <Crest club={row.opponent} />
              <span>
                {row.opponent.name}{" "}
                <small>{td(row.side === "home" ? "club.homeAbbr" : "club.awayAbbr")}</small>
              </span>
            </span>
            <span className={s.matchScore}>
              {row.gf}–{row.ga}
            </span>
            <span
              title={
                row.own
                  ? `xG ${fmtNum(row.own.xg, 2, false, locale)} – ${fmtNum(row.opp.xg, 2, false, locale)}`
                  : td("club.xgUnpublished")
              }
            >
              {row.own ? (
                <>
                  <span className={s.xgBar}>
                    <span>
                      <i style={{ width: `${(100 * row.own.xg) / max}%` }} />
                    </span>
                    <span>
                      <i style={{ width: `${(100 * row.opp.xg) / max}%` }} />
                    </span>
                  </span>
                  <small className={s.muted} style={{ fontSize: 11 }}>
                    xG {fmtNum(row.own.xg, 2, false, locale)} – {fmtNum(row.opp.xg, 2, false, locale)}
                  </small>
                </>
              ) : (
                <small className={s.muted}>{td("club.xgUnpublished")}</small>
              )}
            </span>
            <span className={s.matchComp}>
              {competitionName ? row.match.league : ""}
            </span>
          </MatchRowLink>
        ))}
    </div>
  );
}

/* ----------------------------------------------------------------- squad */

/** `mark(playerId)`: what stands beside a player's name (the squad tab: his absence's mark), or nothing. */
export function SquadTable({ dossier, mark = null, limit = 30 }) {
  const f = useFootballData();
  const { t, td, lang, locale } = useI18n();
  const possible = dossier.allRecord.matches * 90 || 1;
  const rows = dossier.squad.profiles
    .filter((p) => p.minutes > 0)
    .slice(0, limit);
  const pctSep = lang === "fr" ? " %" : "%";
  return (
    <div className={s.tableScroll}>
      <table className={s.table}>
        <caption className="sr-only">{td("club.squadTable.caption")}</caption>
        <thead>
          <tr>
            <th scope="col"><Term label="Joueur">{td("club.squadTable.player")}</Term></th>
            <th scope="col"><Term label="MJ">{td("club.squadTable.mp")}</Term></th>
            <th scope="col"><Term label="Tit.">{td("club.squadTable.starts")}</Term></th>
            <th scope="col"><Term label="Minutes">{td("club.squadTable.minutes")}</Term></th>
            <th scope="col"><Term label="Part du temps">{td("club.squadTable.timeShare")}</Term></th>
            <th scope="col"><Term label="Buts">{td("club.shots.fig.goals")}</Term></th>
            <th scope="col"><Term label="PD">{td("club.squadTable.assists")}</Term></th>
            <th scope="col"><Term>xG + xA</Term></th>
            <th scope="col"><Term label="Score Vega">{t("players.colVegaScore")}</Term></th>
          </tr>
        </thead>
        <tbody>
          {rows.map((player) => {
            const share = (100 * player.minutes) / possible;
            const xg = player.stats.xg?.sum ?? null,
              xa = player.stats.xa?.sum ?? null;
            return (
              <tr key={player.id}>
                <th scope="row">
                  <Link prefetch={false}
                    className={s.player}
                    href={f.href("/joueurs/", { id: player.id, q: "" })}
                  >
                    <Picture
                      name={player.name}
                      url={player.imageUrl}
                      className={s.avatar}
                      round
                    />
                    <span>
                      <strong>
                        {player.name}
                        {mark?.(player.id)}
                      </strong>
                      <small>
                        {player.role?.label
                          ? localizePositionBucket(player.role.label, t)
                          : td("club.roleUnknown")}
                      </small>
                    </span>
                  </Link>
                </th>
                <td>{player.matches}</td>
                <td>{player.knownStarts ? player.starts : "—"}</td>
                <td>{fmtNum(player.minutes, 0, false, locale)}</td>
                <td>
                  <span className={s.share}>
                    <span>
                      <i style={{ width: `${Math.min(100, share)}%` }} />
                    </span>
                    {fmtNum(share, 0, false, locale)}
                    {pctSep}
                  </span>
                </td>
                <td>{fmtNum(player.stats.goals?.sum ?? null, 0, false, locale)}</td>
                <td>{fmtNum(player.stats.assists?.sum ?? null, 0, false, locale)}</td>
                <td>
                  {xg == null && xa == null
                    ? "—"
                    : fmtNum((xg || 0) + (xa || 0), 1, false, locale)}
                </td>
                <td>
                  {player.score == null ? (
                    "—"
                  ) : (
                    <Grade value={player.score} title={t("players.scoreTitle")} />
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/* --------------------------------------------------------- league table */

/** A table's club: a link to its page, except the club the page is about. */
function ClubCell({ club, self, children }) {
  const f = useFootballData();
  if (self || !club.id) return <span className={s.clubCell}>{children}</span>;
  return (
    <Link prefetch={false}
      className={`${s.clubCell} ${s.clubLink}`}
      href={f.href("/clubs/", { id: club.id, clubView: "", clubScope: "", vs: "" })}
    >
      {children}
    </Link>
  );
}

export function LeagueTable({ dossier, sort = "points", compact = false }) {
  const { td, locale } = useI18n();
  const rows = [...dossier.clubs].sort((a, b) =>
    sort === "xpts" ? a.xptsPosition - b.xptsPosition : a.position - b.position,
  );
  // Points beside xPts, and xG for beside xG against, on the same matches (club-supported.js).
  const tone = (value) =>
    Number.isFinite(value) && value !== 0 ? (value > 0 ? s.up : s.down) : undefined;
  return (
    <div className={s.tableScroll}>
      <table className={s.table}>
        <caption className="sr-only">{td("club.leagueTable.caption")}</caption>
        <thead>
          <tr>
            <th scope="col">
              {sort === "xpts" ? (
                <Term label="Rang aux xPts">{td("club.leagueTable.xptsRankClub")}</Term>
              ) : (
                td("club.leagueTable.club")
              )}
            </th>
            <th scope="col">
              {sort === "xpts" ? (
                <Term label="Réel">{td("club.leagueTable.actual")}</Term>
              ) : (
                <Term hint={td("club.leagueTable.xptsRankHint")}>xPts</Term>
              )}
            </th>
            <th scope="col"><Term label="MJ">{td("club.squadTable.mp")}</Term></th>
            <th scope="col"><Term label="Pts">{td("club.leagueTable.pts")}</Term></th>
            <th scope="col"><Term>xPts</Term></th>
            <th scope="col"><Term label="Écart">{td("club.leagueTable.gap")}</Term></th>
            {!compact && <th scope="col"><Term label="Diff.">{td("club.leagueTable.diff")}</Term></th>}
            {!compact && <th scope="col"><Term label="Diff. xG / match">{td("club.leagueTable.diffXg")}</Term></th>}
          </tr>
        </thead>
        <tbody>
          {rows.map((club, i) => {
            const paired = pairedPoints(club),
              xg = pairedXg(club);
            const part = localizePartOf(paired.matches, club.record.matches, td);
            const partTitle = part
              ? td("club.leagueTable.partMissingXg", { part })
              : undefined;
            const xgPart = localizePartOf(xg.matches, club.record.matches, td);
            return (
              <tr key={club.id} data-self={club.id === dossier.id}>
                <th scope="row">
                  <ClubCell club={club} self={club.id === dossier.id}>
                    <span
                      className={s.muted}
                      style={{ width: 18, textAlign: "right" }}
                    >
                      {i + 1}
                    </span>
                    <Crest club={club} />
                    {club.name}
                  </ClubCell>
                </th>
                <td className={s.muted}>
                  {sort === "xpts" ? club.position : club.xptsPosition}
                  {sort === "xpts" && club.position !== club.xptsPosition && (
                    <small
                      className={
                        club.position < club.xptsPosition ? s.up : s.down
                      }
                      title={
                        club.position < club.xptsPosition
                          ? td("club.leagueTable.betterThanXpts")
                          : td("club.leagueTable.worseThanXpts")
                      }
                    >
                      {" "}
                      {club.position < club.xptsPosition ? "▲" : "▼"}
                    </small>
                  )}
                </td>
                <td>{club.record.matches}</td>
                <td>{club.record.points}</td>
                <td title={partTitle}>{fmtNum(paired.expected, 1, false, locale)}</td>
                <td className={tone(paired.delta)} title={partTitle}>
                  {fmtNum(paired.delta, 1, true, locale)}
                </td>
                {!compact && (
                  <td>{fmtNum(club.record.gf - club.record.ga, 0, true, locale)}</td>
                )}
                {!compact && (
                  <td title={xgPart ? td("club.leagueTable.partOn", { part: xgPart }) : undefined}>
                    {fmtNum(xg.delta, 1, true, locale)}
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Several leagues in one pool: totals and table positions do not compare. */
export const mixedReferential = (dossier) => {
  const ref = dossier.referential;
  return Boolean(ref && (ref.europe || ref.multi || ref.inserted));
};

/**
 * Expected table of a mixed referential. Leagues differ in calendar and
 * size, so no cross-league position: each club's gap to its expected points
 * per match (comparable everywhere), with its positions in its own league.
 */
export function ExpectedGapTable({ dossier }) {
  const { td, lang, locale } = useI18n();
  // Per match on the matches whose xPts is known; unknown without one (club-supported.js).
  const per = (club, key) => {
    const paired = pairedPoints(club);
    return paired.matches && Number.isFinite(paired[key])
      ? paired[key] / paired.matches
      : null;
  };
  const gap = (club) => per(club, "delta");
  const rows = [...dossier.clubs].sort(
    (a, b) => (gap(b) ?? -Infinity) - (gap(a) ?? -Infinity),
  );
  return (
    <div className={s.tableScroll}>
      <table className={s.table}>
        <caption className="sr-only">{td("club.gapTable.caption")}</caption>
        <thead>
          <tr>
            <th scope="col"><Term label="Club">{td("club.leagueTable.club")}</Term></th>
            <th scope="col">
              <Term label="Champ. réel · xPts">{td("club.gapTable.leagueRealXpts")}</Term>
            </th>
            <th scope="col"><Term label="MJ">{td("club.squadTable.mp")}</Term></th>
            <th scope="col"><Term label="Pts / m">{td("club.gapTable.ptsPerM")}</Term></th>
            <th scope="col"><Term label="xPts / m">{td("club.gapTable.xptsPerM")}</Term></th>
            <th scope="col">
              <Term label="Écart / m">{td("club.gapTable.gapPerM")}</Term>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((club, i) => {
            const g = gap(club);
            return (
              <tr key={club.id} data-self={club.id === dossier.id}>
                <th scope="row">
                  <ClubCell club={club} self={club.id === dossier.id}>
                    <span
                      className={s.muted}
                      style={{ width: 18, textAlign: "right" }}
                    >
                      {i + 1}
                    </span>
                    <Crest club={club} />
                    <span>
                      {club.name}
                      <small className={s.muted}> · {club.league?.name}</small>
                    </span>
                  </ClubCell>
                </th>
                <td className={s.muted}>
                  {club.leaguePosition
                    ? `${ordinal(club.leaguePosition, lang)} · ${ordinal(club.leagueXptsPosition, lang)}`
                    : "—"}
                </td>
                <td>{club.record.matches}</td>
                <td>{fmtNum(per(club, "actual"), 2, false, locale)}</td>
                <td>{fmtNum(per(club, "expected"), 2, false, locale)}</td>
                <td
                  className={
                    g > 0 ? s.up : g < 0 ? s.down : undefined
                  }
                >
                  {fmtNum(g, 2, true, locale)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export { toneVar };

/* ------------------------------------------------------ search menu */

/**
 * Dropdown with a search field: suggestions while the query is short, then
 * results (sync or async) as the user types. Arrow keys and Enter pick.
 */
export function SearchMenu({
  label,
  button,
  placeholder,
  suggestions = [],
  suggestionsLabel,
  search,
  minLength = 2,
  itemKey = (item) => item.id,
  renderItem,
  onSelect,
}) {
  const { td } = useI18n();
  const resolvedSuggestionsLabel = suggestionsLabel || td("club.search.suggestions");
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [found, setFound] = useState({
    items: [],
    loading: false,
    error: null,
  });
  const [active, setActive] = useState(0);
  const root = useRef(null),
    input = useRef(null);
  const listId = useId();
  const typed = query.trim().length >= minLength;
  const items = typed ? found.items : suggestions;
  useEffect(() => {
    if (!open) return;
    input.current?.focus();
    const down = (event) => {
      if (!root.current?.contains(event.target)) setOpen(false);
    };
    document.addEventListener("mousedown", down);
    return () => document.removeEventListener("mousedown", down);
  }, [open]);
  useEffect(() => {
    setActive(0);
    if (!typed) {
      setFound({ items: [], loading: false, error: null });
      return;
    }
    const controller = new AbortController();
    setFound((previous) => ({ ...previous, loading: true, error: null }));
    const timer = setTimeout(async () => {
      try {
        const result = await search(query.trim(), controller.signal);
        if (!controller.signal.aborted)
          setFound({ items: result, loading: false, error: null });
      } catch (error) {
        if (!controller.signal.aborted)
          setFound({
            items: [],
            loading: false,
            error: error?.message || td("club.search.error"),
          });
      }
    }, 200);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
    // `search` is recreated on every render; the query drives the read.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, typed]);
  const pick = (item) => {
    onSelect(item);
    setOpen(false);
    setQuery("");
  };
  return (
    <div className={s.menu} ref={root}>
      {label && <span className={s.menuLabel}>{label}</span>}
      <span className={s.menuAnchor}>
        <button
          type="button"
          className={s.menuButton}
          aria-haspopup="dialog"
          aria-expanded={open}
          onClick={() => setOpen((value) => !value)}
        >
          <span className={s.menuValue}>{button}</span>
          <Icon name="chevron" />
        </button>
        {open && (
          <div
            className={s.menuPanel}
            role="dialog"
            aria-label={label || placeholder}
          >
            <label className={`home-settings-search ${s.menuSearch}`}>
              <Icon name="search" />
              <input
                ref={input}
                type="search"
                value={query}
                placeholder={placeholder}
                autoComplete="off"
                role="combobox"
                aria-expanded="true"
                aria-controls={listId}
                aria-activedescendant={
                  items[active] ? `${listId}-${active}` : undefined
                }
                onChange={(event) => setQuery(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Escape") setOpen(false);
                  else if (event.key === "ArrowDown") {
                    event.preventDefault();
                    setActive((i) => Math.min(items.length - 1, i + 1));
                  } else if (event.key === "ArrowUp") {
                    event.preventDefault();
                    setActive((i) => Math.max(0, i - 1));
                  } else if (event.key === "Enter" && items[active]) {
                    event.preventDefault();
                    pick(items[active]);
                  }
                }}
              />
            </label>
            <p className={s.menuHint}>
              {!typed
                ? resolvedSuggestionsLabel
                : found.loading
                  ? td("club.search.searching")
                  : found.error
                    ? found.error
                    : items.length
                      ? td(pluralKey("club.search.results", items.length), { count: items.length })
                      : td("club.search.noResults")}
            </p>
            <ul className={s.menuList} id={listId} role="listbox">
              {items.map((item, i) => (
                <li
                  key={itemKey(item)}
                  id={`${listId}-${i}`}
                  role="option"
                  aria-selected={i === active}
                  onMouseEnter={() => setActive(i)}
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => pick(item)}
                >
                  {renderItem(item)}
                </li>
              ))}
            </ul>
          </div>
        )}
      </span>
    </div>
  );
}

/** One line of a club or competition in a search menu. */
export function MenuItem({ item, meta }) {
  return (
    <span className={s.menuItem}>
      <Crest club={item} />
      <span>
        <strong>{item.name}</strong>
        {meta && <small>{meta}</small>}
      </span>
    </span>
  );
}
