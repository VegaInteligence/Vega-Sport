"use client";
import React, { useEffect, useId, useRef, useState } from "react";
import { badgeOverflow, placeBadges } from "../services/curve-badges.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal } from "../i18n/engine.js";
import {
  formatLocalizedNumber,
  formatMonthShort,
  formatShortIsoDate,
} from "../i18n/details-client.js";
import s from "./PlayerScoutCharts.module.css";

export const chartTokens = s.root;

/* ---------------------------------------------------------------- format */

export function fmt(
  value,
  decimals = 0,
  { signed = false, unit = "", locale = "fr-FR" } = {},
) {
  return formatLocalizedNumber(value, decimals, locale, { signed, unit });
}

export const ordinal = (rank, lang = "fr") => formatOrdinal(rank, lang);

/* ------------------------------------------------------------------ tone */

export function tone(percentile) {
  if (percentile == null) return "mid";
  if (percentile >= 80) return "pos-2";
  if (percentile >= 60) return "pos-1";
  if (percentile >= 40) return "mid";
  if (percentile >= 20) return "neg-1";
  return "neg-2";
}
export const toneVar = (percentile) => `var(--mq-${tone(percentile)})`;
export const toneClass = (percentile) => s[`tone-${tone(percentile)}`];

export function PercentileBadge({
  value,
  prefix = "P",
  className = "",
  label,
  title,
}) {
  const { td } = useI18n();
  return (
    <span
      className={`${s.badge} ${toneClass(value)} ${className}`}
      title={title ?? td("player.chart.badgeTitle", { value })}
    >
      {label ?? `${prefix}${value}`}
    </span>
  );
}

export function PercentileBar({ value }) {
  return (
    <div className={`${s.pbar} ${toneClass(value)}`} aria-hidden="true">
      <div className={s.pbarFill} style={{ width: `${value}%` }} />
      <div className={s.pbarMedian} />
    </div>
  );
}

export function ToneLegend({ label }) {
  const { td } = useI18n();
  const steps = [
    [90, "≥ 80"],
    [70, "60–79"],
    [50, "40–59"],
    [30, "20–39"],
    [10, "< 20"],
  ];
  return (
    <div className={s.legend}>
      <span>{label ?? td("player.chart.percentile")}</span>
      {steps.map(([value, text]) => (
        <span key={text} className={toneClass(value)}>
          <i className={s.swatch} />
          {text}
        </span>
      ))}
    </div>
  );
}

export function SeriesLegend({ series }) {
  return (
    <div className={s.legend}>
      {series.map((item) => (
        <span key={item.name} style={{ "--tone": item.color }}>
          <i className={item.dashed ? s.swatchDash : s.swatchLine} />
          {item.name}
        </span>
      ))}
    </div>
  );
}

export function Legend({ items }) {
  return (
    <div className={s.legend}>
      {items.map(([kind, text, color]) => (
        <span key={text} style={color ? { "--tone": color } : undefined}>
          <i className={s[kind]} />
          {text}
        </span>
      ))}
    </div>
  );
}

/* --------------------------------------------------------------- tooltip */

function useTip() {
  const ref = useRef(null);
  const [tip, setTip] = useState(null);
  const place = (x, y, content) => {
    const width = ref.current?.clientWidth || 0;
    setTip({ x: Math.max(80, Math.min(width - 80, x)), y, content });
  };
  return {
    ref,
    tip,
    hide: () => setTip(null),
    show(event, content) {
      const box = ref.current?.getBoundingClientRect();
      if (box)
        place(event.clientX - box.left, event.clientY - box.top, content);
    },
    showFor(element, content) {
      const box = ref.current?.getBoundingClientRect();
      const mark = element.getBoundingClientRect();
      if (box)
        place(
          mark.left + mark.width / 2 - box.left,
          mark.top - box.top,
          content,
        );
    },
  };
}

function Tip({ tip }) {
  if (!tip) return null;
  return (
    <div className={s.tooltip} style={{ left: tip.x, top: tip.y }}>
      {tip.content}
    </div>
  );
}

export function TipBody({ title, rows }) {
  return (
    <>
      <strong>{title}</strong>
      {rows.map(([label, value]) => (
        <span key={label}>
          {label}
          <b>{value}</b>
        </span>
      ))}
    </>
  );
}

/** Spread on a focusable SVG mark: hover and keyboard focus show the same tip. */
function tipHandlers(t, content, onActive) {
  return {
    tabIndex: 0,
    onPointerMove: (event) => {
      t.show(event, content);
      onActive?.(true);
    },
    onPointerLeave: () => {
      t.hide();
      onActive?.(false);
    },
    onFocus: (event) => {
      t.showFor(event.currentTarget, content);
      onActive?.(true);
    },
    onBlur: () => {
      t.hide();
      onActive?.(false);
    },
  };
}

/* ------------------------------------------------------------- geometry */

const polar = (cx, cy, r, angle) => [
  cx + r * Math.cos(angle),
  cy + r * Math.sin(angle),
];
function wedge(cx, cy, r0, r1, a0, a1) {
  const large = a1 - a0 > Math.PI ? 1 : 0;
  const [x0, y0] = polar(cx, cy, r1, a0);
  const [x1, y1] = polar(cx, cy, r1, a1);
  const [x2, y2] = polar(cx, cy, r0, a1);
  const [x3, y3] = polar(cx, cy, r0, a0);
  return `M${x0} ${y0}A${r1} ${r1} 0 ${large} 1 ${x1} ${y1}L${x2} ${y2}A${r0} ${r0} 0 ${large} 0 ${x3} ${y3}Z`;
}
function wrap(label, width = 14) {
  const lines = [];
  for (const word of label.split(" ")) {
    const last = lines[lines.length - 1];
    if (last && (last + " " + word).length <= width)
      lines[lines.length - 1] = `${last} ${word}`;
    else lines.push(word);
  }
  return lines;
}
function AxisLabel({ x, y, angle, lines, className, extra }) {
  const cos = Math.cos(angle),
    sin = Math.sin(angle);
  const anchor = cos > 0.25 ? "start" : cos < -0.25 ? "end" : "middle";
  const total = lines.length + (extra ? 1 : 0);
  const shift =
    sin < -0.3 ? -(total - 1) * 13 : sin > 0.3 ? 0 : -((total - 1) * 13) / 2;
  return (
    <text x={x} y={y + shift + 4} textAnchor={anchor} className={className}>
      {lines.map((line, index) => (
        <tspan key={line} x={x} dy={index ? 13 : 0}>
          {line}
        </tspan>
      ))}
      {extra && (
        <tspan x={x} dy={13} className={s.valueText}>
          {extra}
        </tspan>
      )}
    </text>
  );
}

/* --------------------------------------------------------- pizza chart */

/** How far a chart may grow past the size it is drawn for (its text grows with it). */
const GROW = 1.3;
const cap = (width) => ({ "--chart-cap": `${Math.round(width)}px` });

export function PercentilePizza({ items, cohort, size = 560, grow = GROW }) {
  const t = useTip();
  const { td, lang, locale } = useI18n();
  const [active, setActive] = useState(null);
  const c = size / 2,
    r0 = size * 0.065,
    r1 = size * 0.34;
  const step = (Math.PI * 2) / items.length;
  const radius = (p) => r0 + ((r1 - r0) * p) / 100;
  return (
    <div className={s.chart} ref={t.ref} style={cap(size * grow)}>
      <svg
        viewBox={`0 0 ${size} ${size}`}
        role="img"
        aria-label={td("player.chart.pizzaAria")}
      >
        {[25, 50, 75, 100].map((p) => (
          <circle
            key={p}
            cx={c}
            cy={c}
            r={radius(p)}
            className={p === 50 ? s.gridStrong : s.grid}
          />
        ))}
        {items.map((item, i) => {
          const a0 = -Math.PI / 2 + i * step,
            a1 = a0 + step,
            mid = (a0 + a1) / 2;
          const ranked = item.percentile != null;
          const end = radius(ranked ? item.percentile : 0);
          const inside = ranked && item.percentile >= 80;
          const [lx, ly] = polar(
            c,
            c,
            inside ? end - 15 : Math.min(end + 14, r1 - 2),
            mid,
          );
          const [tx, ty] = polar(c, c, r1 + 20, mid);
          const content = (
            <TipBody
              title={item.label}
              rows={[
                [
                  td("player.chart.valPer90"),
                  fmt(item.value, item.decimals, {
                    signed: item.signed,
                    unit: item.unit,
                    locale,
                  }),
                ],
                [
                  td("player.chart.percentile"),
                  ranked ? item.percentile : td("player.chart.unrankedLower"),
                ],
                ...(item.rank
                  ? [
                      [
                        td("player.chart.rank"),
                        `${formatOrdinal(item.rank, lang)} / ${item.peers || cohort}`,
                      ],
                    ]
                  : []),
              ]}
            />
          );
          return (
            <g
              key={item.key}
              className={active && active !== item.key ? s.dimmed : undefined}
              {...tipHandlers(t, content, (on) =>
                setActive(on ? item.key : null),
              )}
              aria-label={
                ranked
                  ? td("player.chart.pizzaItemAria", {
                      label: item.label,
                      value: item.percentile,
                    })
                  : td("player.chart.pizzaItemUnranked", { label: item.label })
              }
              style={{ outline: "none" }}
            >
              <path
                d={wedge(c, c, r0, r1, a0, a1)}
                className={s.track}
                stroke="var(--mq-gap)"
                strokeWidth="2"
              />
              {ranked && (
                <path
                  d={wedge(c, c, r0, end, a0, a1)}
                  fill={`color-mix(in srgb, ${toneVar(item.percentile)} 84%, var(--mq-gap))`}
                  stroke="var(--mq-gap)"
                  strokeWidth="2"
                />
              )}
              <text
                x={lx}
                y={ly + 4}
                textAnchor="middle"
                className={inside ? s.valueTextOnFill : s.valueText}
              >
                {ranked ? item.percentile : "—"}
              </text>
              <AxisLabel
                x={tx}
                y={ty}
                angle={mid}
                lines={wrap(item.label)}
                className={s.axisTextStrong}
              />
            </g>
          );
        })}
        <circle cx={c} cy={c} r={r0 - 1} fill="var(--mq-gap)" />
      </svg>
      <Tip tip={t.tip} />
    </div>
  );
}

/* --------------------------------------------------------- radar chart */

export function RadarChart({ axes, series, size = 420, showValues = true }) {
  const t = useTip();
  const { td } = useI18n();
  const [active, setActive] = useState(null);
  const c = size / 2,
    r = size * 0.32;
  const step = (Math.PI * 2) / axes.length;
  const angle = (i) => -Math.PI / 2 + i * step;
  const point = (i, value) => polar(c, c, (r * value) / 100, angle(i));
  const ring = (p) => axes.map((_, i) => point(i, p).join(",")).join(" ");
  const main = series[0];
  return (
    <div className={s.chart} ref={t.ref} style={cap(size * GROW)}>
      <svg
        viewBox={`0 0 ${size} ${size}`}
        role="img"
        aria-label={td("player.chart.radarAria")}
      >
        {[25, 50, 75, 100].map((p) => (
          <polygon
            key={p}
            points={ring(p)}
            className={p === 100 ? s.gridStrong : s.grid}
          />
        ))}
        {axes.map((axis, i) => {
          const [x, y] = point(i, 100);
          return (
            <line
              key={axis.key}
              x1={c}
              y1={c}
              x2={x}
              y2={y}
              className={active === axis.key ? s.gridStrong : s.grid}
            />
          );
        })}
        {[...series].reverse().map((item) => {
          const pts = axes
            .map((axis, i) =>
              Number.isFinite(item.values[axis.key])
                ? point(i, item.values[axis.key]).join(",")
                : null,
            )
            .filter(Boolean);
          if (pts.length < 3) return null;
          return (
            <polygon
              key={item.name}
              points={pts.join(" ")}
              fill={item.dashed ? "none" : item.color}
              fillOpacity={item === main ? 0.16 : 0.06}
              stroke={item.dashed ? "var(--muted)" : item.color}
              strokeWidth="2"
              strokeDasharray={item.dashed ? "5 4" : undefined}
              strokeLinejoin="round"
            />
          );
        })}
        {series
          .filter((item) => !item.dashed)
          .map((item) =>
            axes.map((axis, i) => {
              const v = item.values[axis.key];
              if (!Number.isFinite(v)) return null;
              const [x, y] = point(i, v);
              return (
                <circle
                  key={`${item.name}-${axis.key}`}
                  cx={x}
                  cy={y}
                  r={active === axis.key ? 5.5 : 4}
                  fill={item.color}
                  stroke="var(--mq-gap)"
                  strokeWidth="2"
                />
              );
            }),
          )}
        {axes.map((axis, i) => {
          const a = angle(i);
          const [tx, ty] = polar(c, c, r + 22, a);
          const content = (
            <TipBody
              title={axis.label}
              rows={series.map((item) => [
                item.name,
                item.values[axis.key] ?? "—",
              ])}
            />
          );
          const a0 = a - step / 2,
            a1 = a + step / 2;
          return (
            <g
              key={axis.key}
              {...tipHandlers(t, content, (on) =>
                setActive(on ? axis.key : null),
              )}
              style={{ outline: "none" }}
            >
              <path d={wedge(c, c, 0.1, r + 16, a0, a1)} className={s.hit} />
              <AxisLabel
                x={tx}
                y={ty}
                angle={a}
                lines={wrap(axis.label, 16)}
                className={s.axisTextStrong}
                extra={
                  showValues && main
                    ? Number.isFinite(main.values[axis.key])
                      ? `P${main.values[axis.key]}`
                      : "—"
                    : null
                }
              />
            </g>
          );
        })}
      </svg>
      <Tip tip={t.tip} />
    </div>
  );
}

/* --------------------------------------------------- distribution strip */

export function DistributionStrip({ metric, showLabels = true }) {
  const t = useTip();
  const { td, locale } = useI18n();
  const [p10, p25, p50, p75, p90] = metric.dist;
  const pad = (p90 - p10) * 0.14;
  const lo = Math.min(p10, metric.value) - pad,
    hi = Math.max(p90, metric.value) + pad;
  const pos = (v) => `${((v - lo) / (hi - lo)) * 100}%`;
  const f = (v) => fmt(v, metric.decimals, { signed: metric.signed, locale });
  // Keep the median label; drop an outer label that would collide with it.
  const room = (a, b) => Math.abs((a - b) / (hi - lo)) >= 0.3;
  const labels = [
    ...(room(p10, p50) ? [["P10", p10]] : []),
    [td("player.chart.medShort"), p50],
    ...(room(p90, p50) ? [["P90", p90]] : []),
  ];
  const content = (
    <TipBody
      title={metric.label}
      rows={[
        [td("player.chart.player"), f(metric.value)],
        ["P90", f(p90)],
        ["P75", f(p75)],
        [td("player.chart.median"), f(p50)],
        ["P25", f(p25)],
        ["P10", f(p10)],
      ]}
    />
  );
  return (
    <div className={s.chart} ref={t.ref}>
      <div className={`${s.strip} ${toneClass(metric.percentile)}`}>
        <div
          className={s.stripTrack}
          {...tipHandlers(t, content)}
          aria-label={td("player.chart.stripAria", {
            label: metric.label,
            value: f(metric.value),
            median: f(p50),
          })}
          style={{ outline: "none" }}
        >
          <div
            className={s.stripLine}
            style={{ left: pos(p10), width: `calc(${pos(p90)} - ${pos(p10)})` }}
          />
          <div
            className={s.stripBand}
            style={{ left: pos(p25), width: `calc(${pos(p75)} - ${pos(p25)})` }}
          />
          <div className={s.stripTick} style={{ left: pos(p10) }} />
          <div className={s.stripTick} style={{ left: pos(p90) }} />
          <div className={s.stripMedian} style={{ left: pos(p50) }} />
          <div className={s.stripMarker} style={{ left: pos(metric.value) }} />
        </div>
        {showLabels && (
          <div className={s.stripLabels} aria-hidden="true">
            {labels.map(([text, value]) => (
              <span key={text} style={{ left: pos(value) }}>
                {text} <b>{f(value)}</b>
              </span>
            ))}
          </div>
        )}
      </div>
      <Tip tip={t.tip} />
    </div>
  );
}

/* ---------------------------------------------------------------- pitch */

/** A 105 × 68 pitch, always drawn in its true proportions. `stroke` thickens the lines
 *  for a small drawing; `radius` softens the corners of one shown inside a card. */
function PitchLines({ stroke = 0.35, radius = 0 }) {
  const line = {
    fill: "none",
    stroke: "var(--mq-pitch-line)",
    strokeWidth: stroke,
  };
  return (
    <g>
      <rect x="0" y="0" width="105" height="68" rx={radius || undefined} fill="var(--mq-pitch)" />
      <rect x="0.5" y="0.5" width="104" height="67" rx={radius ? radius - 0.5 : undefined} {...line} />
      <line x1="52.5" y1="0.5" x2="52.5" y2="67.5" {...line} />
      <circle cx="52.5" cy="34" r="9.15" {...line} />
      <rect x="0.5" y="13.85" width="16" height="40.3" {...line} />
      <rect x="88.5" y="13.85" width="16" height="40.3" {...line} />
      <rect x="0.5" y="24.85" width="5" height="18.3" {...line} />
      <rect x="99.5" y="24.85" width="5" height="18.3" {...line} />
      <path d="M16.5 26.7A9.15 9.15 0 0 1 16.5 41.3" {...line} />
      <path d="M88.5 26.7A9.15 9.15 0 0 0 88.5 41.3" {...line} />
    </g>
  );
}

// Bubble radius on the 105 × 68 pitch: the outfield lines sit 19–23 m apart on the halfway
// row, so two bubbles (9 m at most) never touch; only a goalkeeper's, pulled in off the
// touchline, could graze a large DÉF one — a split no real season shows.
const POSITION_R_MIN = 3.4;
const POSITION_R_MAX = 9;
// Rows of the breakdown beside the pitch: every position lies on the drawing, its tooltip
// tells the rest; four rows keep the tile as short as its three neighbours.
const POSITION_ROWS = 4;

/** « Postes occupés »: a true-proportion 105 × 68 mini-pitch (attack to the right) beside a
 *  ranked breakdown of the minutes' shares. A bubble and its row light up together on hover
 *  or keyboard focus; each bubble's tooltip gives the label, minutes and share. */
export function PositionsPitch({ positions, total }) {
  const tip = useTip();
  const { t, td, locale } = useI18n();
  const [active, setActive] = useState(null);
  const max = Math.max(0, ...positions.map((p) => p.minutes || 0));
  const denom =
    total > 0
      ? total
      : positions.reduce((sum, p) => sum + (p.minutes || 0), 0);
  const shareOf = (minutes) =>
    denom > 0 ? Math.round(((minutes || 0) / denom) * 100) : 0;
  const pct = (share) => formatLocalizedNumber(share, 0, locale, { unit: "%" });
  const ranked = [...positions].sort((a, b) => b.minutes - a.minutes);
  const listed = ranked.filter((p) => shareOf(p.minutes) > 0);
  const rows = (listed.length ? listed : ranked.slice(0, 1)).slice(0, POSITION_ROWS);
  return (
    <div className={s.positions} ref={tip.ref}>
      <div className={s.positionsPitch}>
        <svg
          viewBox="0 0 105 68"
          role="img"
          aria-label={td("player.chart.positionsPitchAria")}
        >
          <PitchLines stroke={0.6} radius={3} />
          <g aria-hidden="true">
            <title>{td("player.chart.direction")}</title>
            <path
              d="M45.5 61.5H59.5M56 58.5L59.5 61.5L56 64.5"
              fill="none"
              stroke="var(--muted-light)"
              strokeWidth="0.9"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </g>
          {/* Largest first: the smallest bubble is drawn last, never hidden by a neighbour. */}
          {ranked.map((p) => {
            const ratio = max > 0 ? p.minutes / max : 0;
            const r = POSITION_R_MIN + (POSITION_R_MAX - POSITION_R_MIN) * Math.sqrt(ratio);
            // The goalkeeper's spot (x = 6 %) is pulled in so his bubble stays on the pitch.
            const x = Math.max(r + 1, Math.min(105 - r - 1, (p.x / 100) * 105));
            const y = (p.y / 100) * 68;
            const content = (
              <TipBody
                title={p.label}
                rows={[
                  [t("report.minutes"), formatLocalizedNumber(p.minutes, 0, locale)],
                  [td("player.chart.timeShare"), pct(shareOf(p.minutes))],
                ]}
              />
            );
            const on = active === p.code;
            return (
              <g
                key={p.code}
                className={`${s.positionMark}${active && !on ? ` ${s.dimmed}` : ""}`}
                data-active={on || undefined}
                {...tipHandlers(tip, content, (state) => setActive(state ? p.code : null))}
              >
                <circle className={s.positionRing} cx={x} cy={y} r={r + 1.6} />
                <circle
                  cx={x}
                  cy={y}
                  r={r}
                  fill="var(--accent)"
                  fillOpacity={0.4 + 0.6 * ratio}
                  stroke="var(--mq-pitch)"
                  strokeWidth="0.8"
                />
              </g>
            );
          })}
        </svg>
      </div>
      <ol className={s.positionsList}>
        {rows.map((p) => {
          const share = shareOf(p.minutes);
          return (
            <li
              key={p.code}
              data-active={active === p.code || undefined}
              onPointerEnter={() => setActive(p.code)}
              onPointerLeave={() => setActive(null)}
            >
              <span className={s.positionsRow}>
                <b title={p.label}>{p.code}</b>
                <span>{pct(share)}</span>
              </span>
              <span className={s.positionsBar} aria-hidden="true">
                <i style={{ width: `${Math.max(2, Math.min(100, share))}%` }} />
              </span>
            </li>
          );
        })}
      </ol>
      <Tip tip={tip.tip} />
    </div>
  );
}

export function HeatmapPitch({ grid }) {
  const { td } = useI18n();
  const rows = grid.length,
    cols = grid[0].length;
  const max = Math.max(...grid.flat());
  const w = 105 / cols,
    h = 68 / rows;
  return (
    <div className={s.chart} style={cap(600)}>
      <svg
        viewBox="0 0 105 68"
        role="img"
        aria-label={td("player.chart.heatmapAria")}
      >
        <PitchLines />
        {grid.map((row, y) =>
          row.map((value, x) =>
            value ? (
              <rect
                key={`${x}-${y}`}
                x={x * w + 0.4}
                y={y * h + 0.4}
                width={w - 0.8}
                height={h - 0.8}
                fill="var(--accent)"
                fillOpacity={(value / max) * 0.85}
              />
            ) : null,
          ),
        )}
      </svg>
    </div>
  );
}

/* ------------------------------------------------------------- shot map */

const SHOT_KEYS = {
  goal: "player.chart.shotGoal",
  saved: "player.chart.shotSaved",
  off: "player.chart.shotOff",
  blocked: "player.chart.shotBlocked",
};

export function ShotMap({ shots }) {
  const t = useTip();
  const { td, locale } = useI18n();
  const line = {
    fill: "none",
    stroke: "var(--mq-pitch-line)",
    strokeWidth: 0.35,
  };
  return (
    <div className={s.chart} ref={t.ref} style={cap(640)}>
      <svg
        viewBox="0 0 68 40"
        role="img"
        aria-label={td("player.chart.shotMapAria")}
      >
        <rect x="0" y="0" width="68" height="40" fill="var(--mq-pitch)" />
        <rect x="0.5" y="0.5" width="67" height="39" {...line} />
        <rect x="13.85" y="0.5" width="40.3" height="16" {...line} />
        <rect x="24.85" y="0.5" width="18.3" height="5" {...line} />
        <path d="M26.7 16.5A9.15 9.15 0 0 0 41.3 16.5" {...line} />
        <line
          x1="30.34"
          y1="0.5"
          x2="37.66"
          y2="0.5"
          stroke="var(--ink)"
          strokeWidth="0.9"
        />
        {[...shots]
          .sort((a, b) => b.xg - a.xg)
          .map((shot, i) => {
            const radius = 0.7 + Math.sqrt(shot.xg) * 2.6;
            const goal = shot.outcome === "goal";
            const content = (
              <TipBody
                title={SHOT_KEYS[shot.outcome] ? td(SHOT_KEYS[shot.outcome]) : shot.outcome}
                rows={[
                  ["xG", formatLocalizedNumber(shot.xg, 2, locale)],
                  [td("player.chart.distance"), `${shot.x} m`],
                ]}
              />
            );
            return (
              <circle
                key={i}
                cx={shot.y}
                cy={shot.x}
                r={radius}
                fill={goal ? "var(--accent)" : "transparent"}
                stroke={
                  goal
                    ? "var(--mq-pitch)"
                    : shot.outcome === "saved"
                      ? "var(--ink)"
                      : "var(--muted-light)"
                }
                strokeOpacity={goal ? 1 : shot.outcome === "saved" ? 0.8 : 0.6}
                strokeWidth={goal ? 0.4 : 0.3}
                {...tipHandlers(t, content)}
                style={{ outline: "none" }}
              />
            );
          })}
      </svg>
      <Tip tip={t.tip} />
    </div>
  );
}

/* ------------------------------------------------------ injury timeline */

const SEASON_MONTH_INDEXES = [6, 7, 8, 9, 10, 11, 0, 1, 2, 3, 4, 5];
const day = 86400000;
const parse = (value) => new Date(`${value}T00:00:00Z`).getTime();
export const dateFr = (value, locale = "fr-FR") =>
  formatShortIsoDate(value, locale);

export function InjuryTimeline({ seasons, injuries }) {
  const t = useTip();
  const { td, locale } = useI18n();
  return (
    <div className={s.chart} ref={t.ref}>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "52px 1fr",
          gap: "6px 10px",
          alignItems: "center",
        }}
      >
        <span />
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(12, 1fr)",
            color: "var(--muted-light)",
            fontSize: "var(--text-2xs)",
          }}
        >
          {SEASON_MONTH_INDEXES.map((m) => (
            <span key={m} style={{ textAlign: "center" }}>
              {formatMonthShort(m, locale)}
            </span>
          ))}
        </div>
        {seasons.map((season) => {
          const startYear = Number(season.slice(0, 4));
          const origin = Date.UTC(startYear, 6, 1);
          const items = injuries.filter((item) => item.season === season);
          return (
            <React.Fragment key={season}>
              <span
                style={{
                  color: "var(--muted)",
                  fontSize: "var(--text-xs)",
                  fontVariantNumeric: "tabular-nums",
                }}
              >
                {season.replace(/^20(\d\d)\/(\d\d)$/, "$1-$2")}
              </span>
              <div
                style={{
                  position: "relative",
                  height: 18,
                  background:
                    "repeating-linear-gradient(90deg, var(--mq-track) 0 calc(100% / 12 - 1px), var(--mq-gap) calc(100% / 12 - 1px) calc(100% / 12))",
                }}
              >
                {items.map((item) => {
                  const start = (parse(item.start) - origin) / day,
                    length = (parse(item.end) - parse(item.start)) / day + 1;
                  const content = (
                    <TipBody
                      title={item.label}
                      rows={[
                        [td("player.filter.from"), formatShortIsoDate(item.start, locale)],
                        [td("player.filter.to"), formatShortIsoDate(item.end, locale)],
                        [td("player.chart.duration"), td("player.tile.daysShort", { count: length })],
                        ...(item.missed != null
                          ? [[td("player.chart.missedMatches"), item.missed]]
                          : []),
                      ]}
                    />
                  );
                  return (
                    <div
                      key={item.start}
                      {...tipHandlers(t, content)}
                      aria-label={td("player.chart.injuryBarAria", {
                        label: item.label,
                        days: length,
                      })}
                      style={{
                        position: "absolute",
                        top: 3,
                        bottom: 3,
                        left: `${(start / 365) * 100}%`,
                        width: `max(6px, ${(length / 365) * 100}%)`,
                        // An episode the source did not class is neutral, never an injury's red.
                        background:
                          item.type === "suspension"
                            ? "var(--muted-light)"
                            : item.type === "unknown"
                              ? "var(--mq-mid)"
                              : "var(--mq-neg-2)",
                        outline: "none",
                        cursor: "default",
                      }}
                    />
                  );
                })}
              </div>
            </React.Fragment>
          );
        })}
      </div>
      <Tip tip={t.tip} />
    </div>
  );
}

export function injuryTotals(injuries, currentSeason) {
  const days = injuries.reduce(
    (sum, item) => sum + (parse(item.end) - parse(item.start)) / day + 1,
    0,
  );
  return {
    count: injuries.length,
    weeks: Math.round(days / 7),
    current: injuries
      .filter((item) => item.season === currentSeason)
      .reduce(
        (sum, item) => sum + (parse(item.end) - parse(item.start)) / day + 1,
        0,
      ),
    missed: injuries.reduce((sum, item) => sum + item.missed, 0),
  };
}

/* ----------------------------------------------------------- line chart */

/** Pixels on the screen per unit of a drawing `width` units wide, once it is laid out;
 * measured only for a chart that asks (`wanted`). */
function useScale(ref, width, wanted) {
  const [scale, setScale] = useState(null);
  useEffect(() => {
    const node = ref.current;
    if (!wanted || !node) return undefined;
    const read = () => setScale(node.clientWidth / width || null);
    read();
    const observer = new ResizeObserver(read);
    observer.observe(node);
    return () => observer.disconnect();
  }, [ref, width, wanted]);
  return scale;
}
/* ---------------------------------------------------- calendar columns */

const DAY_MS = 86_400_000;
const dayOf = (iso) => Date.parse(`${String(iso).slice(0, 10)}T00:00:00Z`);
const monthStart = (time, step = 0) => {
  const d = new Date(time);
  return Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + step, 1);
};

/** One thin square column per match, placed at its real date: filled when he started,
 * outlined when he came on, a dot under a match played after `shortRest` days or fewer,
 * a gap of `gapDays` or more named, the last `windowDays` shaded. Drawn at its measured
 * width, so its text keeps its size on every screen. `games`: { date, value, starter, rest }. */
export function CalendarColumns({
  games,
  ticks = [0, 45, 90],
  tickLabel = (v) => `${v}`,
  shortRest,
  windowDays,
  gapDays = 12,
  tip,
  ariaLabel,
}) {
  const t = useTip();
  const { td, locale } = useI18n();
  const [width, setWidth] = useState(0);
  const [active, setActive] = useState(null);
  useEffect(() => {
    const box = t.ref.current;
    if (!box) return undefined;
    const measure = () => setWidth(Math.round(box.clientWidth));
    measure();
    if (typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    return () => observer.disconnect();
  }, [t.ref]);
  const phone = width > 0 && width < 520;
  const height = phone ? 150 : 176;
  if (!width || !games.length)
    return (
      <div
        className={s.calendar}
        ref={t.ref}
        style={{ height }}
        aria-label={ariaLabel}
        role="img"
      />
    );

  const m = { top: 10, right: 4, bottom: 24, left: 30 };
  const iw = width - m.left - m.right,
    ih = height - m.top - m.bottom;
  const days = games.map((g) => dayOf(g.date));
  const first = days[0] - 2 * DAY_MS,
    last = days[days.length - 1] + 2 * DAY_MS;
  const top =
    Math.max(ticks[ticks.length - 1], ...games.map((g) => g.value)) / 0.94;
  const x = (time) => m.left + (iw * (time - first)) / (last - first);
  const y = (v) => m.top + ih - (v / top) * ih;
  const base = y(0);
  const spacing = Math.min(
    Infinity,
    ...days.slice(1).map((d, i) => x(d) - x(days[i])),
  );
  const bar = Math.max(2, Math.min(phone ? 5 : 8, spacing - 2));
  const windowStart = days[days.length - 1] - windowDays * DAY_MS;
  const inWindow = (d) => windowDays != null && d > windowStart;

  const months = [];
  for (let at = monthStart(first, 1); at < last; at = monthStart(at, 1))
    months.push(at);
  const monthLabels = [
    { at: first, x: m.left },
    ...months.map((at) => ({ at, x: x(at) + 4 })),
  ].filter(
    (label, i, all) =>
      label.x < width - 28 && (!i || label.x - all[i - 1].x >= 34),
  );

  const gaps = days
    .map((d, i) =>
      i
        ? {
            days: Math.round((d - days[i - 1]) / DAY_MS),
            x0: x(days[i - 1]),
            x1: x(d),
          }
        : null,
    )
    .filter((gap) => gap && gap.days >= gapDays && gap.x1 - gap.x0 >= 34);

  const show = (i, event) => {
    setActive(i);
    if (event) t.show(event, tip(games[i], i));
  };
  const pick = (event) => {
    const box = event.currentTarget.getBoundingClientRect();
    const px = event.clientX - box.left;
    let best = 0;
    days.forEach((d, i) => {
      if (Math.abs(x(d) - px) < Math.abs(x(days[best]) - px)) best = i;
    });
    show(best, event);
  };
  const leave = () => {
    setActive(null);
    t.hide();
  };

  return (
    <div className={s.calendar} ref={t.ref}>
      <svg
        data-chart="minutes"
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={ariaLabel}
        onPointerMove={pick}
        onPointerLeave={leave}
      >
        {windowDays != null && (
          <g data-window>
            <rect
              x={x(windowStart + DAY_MS / 2)}
              y={m.top - 6}
              width={width - m.right - x(windowStart + DAY_MS / 2)}
              height={base - m.top + 6}
              className={s.calendarWindow}
            />
            <text
              x={width - m.right - 4}
              y={m.top + 5}
              textAnchor="end"
              className={s.axisMuted}
            >
              {td("player.tile.daysShort", { count: windowDays })}
            </text>
          </g>
        )}
        {ticks.map((v) => (
          <g key={v}>
            <line
              x1={m.left}
              x2={width - m.right}
              y1={y(v)}
              y2={y(v)}
              className={v ? s.grid : s.gridStrong}
            />
            <text
              data-y-tick
              x={m.left - 8}
              y={y(v) + 4}
              textAnchor="end"
              className={s.axisMuted}
            >
              {tickLabel(v)}
            </text>
          </g>
        ))}
        {months.map((at) => (
          <line
            key={at}
            x1={x(at)}
            x2={x(at)}
            y1={base}
            y2={base + 5}
            className={s.gridStrong}
          />
        ))}
        {monthLabels.map((label) => (
          <text
            data-month
            key={label.at}
            x={label.x}
            y={height - 5}
            className={s.axisText}
          >
            {formatMonthShort(new Date(label.at).getUTCMonth(), locale)}
          </text>
        ))}
        {gaps.map((gap) => (
          <text
            data-gap
            key={gap.x0}
            x={(gap.x0 + gap.x1) / 2}
            y={y(ticks[Math.floor(ticks.length / 2)]) + 4}
            textAnchor="middle"
            className={s.axisMuted}
          >
            {gap.x1 - gap.x0 >= 128
              ? td("player.chart.daysWithoutPlaying", { days: gap.days })
              : td("player.tile.daysShort", { count: gap.days })}
          </text>
        ))}
        {active != null && (
          <line
            x1={x(days[active])}
            x2={x(days[active])}
            y1={m.top - 6}
            y2={base}
            className={s.gridStrong}
          />
        )}
        {games.map((g, i) => {
          const cx = x(days[i]);
          const h = base - y(g.value);
          const starter = g.starter !== false;
          return (
            <g
              key={g.date + i}
              opacity={active != null && active !== i ? 0.55 : 1}
            >
              <rect
                data-match
                data-date={String(g.date).slice(0, 10)}
                data-minutes={g.value}
                data-starter={g.starter == null ? "" : String(g.starter)}
                data-recent={String(inWindow(days[i]))}
                x={starter ? cx - bar / 2 : cx - bar / 2 + 0.75}
                y={starter ? base - h : base - h + 0.75}
                width={starter ? bar : Math.max(0.5, bar - 1.5)}
                height={starter ? h : Math.max(0, h - 0.75)}
                className={starter ? s.columnOn : s.columnOff}
                tabIndex={0}
                aria-label={`${String(g.date).slice(0, 10)} : ${g.value}`}
                onFocus={(event) => {
                  setActive(i);
                  t.showFor(event.currentTarget, tip(g, i));
                }}
                onBlur={leave}
              />
              {g.rest != null && g.rest <= shortRest && (
                <circle
                  data-short-rest
                  cx={cx}
                  cy={base + 7}
                  r={2.5}
                  className={s.shortRest}
                />
              )}
            </g>
          );
        })}
      </svg>
      <Tip tip={t.tip} />
    </div>
  );
}

/** A badge's size on the screen, whatever the drawing's own scale. */
const BADGE = 22;

/**
 * `badges` ({ key, x, name, icon, tip, onActive }, by x, in the unit of `xValue`) float above
 * the line at their own x, each on a stem down to the line: a club's crest at the date of a
 * transfer. They get a band above the plot, which grows when badges close in time are
 * stacked, and one dated after the last point extends the axis to its date.
 */
export function LineChart({
  points,
  domain,
  ticks,
  height = 200,
  width = 640,
  format,
  tip,
  reference,
  area = true,
  labelEvery = 1,
  color = "var(--accent)",
  ariaLabel,
  xValue,
  xTicks,
  leftMargin = 36,
  badges = [],
}) {
  const t = useTip();
  const { td, locale } = useI18n();
  const formatVal = format || ((v) => formatLocalizedNumber(v, 0, locale));
  const scale = useScale(t.ref, width, badges.length > 0);
  const [active, setActive] = useState(null);
  // Room beside the axis for a badge on the first point.
  const inset = badges.length ? 10 : 0;
  const axisGap = badges.length ? 12 : 8;
  const left = leftMargin,
    right = 16;
  const iw = width - left - right,
    ih = height - 14 - 26;
  const xValues = xValue ? points.map(xValue) : points.map((_, i) => i);
  const xMin = Math.min(...xValues);
  const xLast = Math.max(...xValues);
  const xEnd = Math.max(xLast, ...badges.map((badge) => badge.x));
  const xRange = xEnd - xMin;
  const xAt = (value) =>
    left + inset + (iw - inset) * (xRange > 0 ? (value - xMin) / xRange : 0.5);
  const x = (i) => xAt(xValues[i]);
  const rise = (v) => ((v - domain[0]) / (domain[1] - domain[0])) * ih;
  // The badges' band over the plot: 20 units, and what a stack of badges needs beyond them.
  // Sizes meant on the screen are turned into the drawing's units: nothing is placed before
  // the drawing is measured.
  const radius = BADGE / 2 / (scale || 1);
  const band = badges.length ? 20 : 0;
  const loose = scale
    ? placeBadges(
        points.map((p, i) => ({ x: x(i), y: 14 + band + ih - rise(p.y) })),
        badges.map((badge) => ({ x: xAt(badge.x) })),
        { radius, gap: 7 / scale, margin: 2 / scale, spacing: 4 / scale },
      )
    : [];
  const lift = Math.ceil(badgeOverflow(loose, radius, 3 / (scale || 1)));
  const spots = loose.map((spot) => ({
    x: spot.x,
    y: spot.y + lift,
    footY: spot.footY + lift,
  }));
  const m = { top: 14 + band + lift, right, bottom: 26, left };
  const full = height + band + lift;
  const y = (v) => m.top + ih - rise(v);
  const line = points
    .map((p, i) => `${i ? "L" : "M"}${x(i)} ${y(p.y)}`)
    .join("");
  const fill = `${line}L${x(points.length - 1)} ${m.top + ih}L${x(0)} ${m.top + ih}Z`;
  const gradient = `mq-grad-${useId().replace(/[^a-zA-Z0-9]/g, "")}`;
  const pointTip = (i) =>
    tip ? (
      tip(points[i], i)
    ) : (
      <TipBody
        title={points[i].x}
        rows={[[td("player.chart.value"), formatVal(points[i].y)]]}
      />
    );
  const pick = (event) => {
    const box = event.currentTarget.ownerSVGElement.getBoundingClientRect();
    const vx = ((event.clientX - box.left) / box.width) * width;
    let best = 0;
    points.forEach((_, i) => {
      if (Math.abs(x(i) - vx) < Math.abs(x(best) - vx)) best = i;
    });
    setActive(best);
    t.show(event, pointTip(best));
  };
  return (
    <div className={s.chart} ref={t.ref} style={cap(width * GROW)}>
      <svg viewBox={`0 0 ${width} ${full}`} role="img" aria-label={ariaLabel}>
        <defs>
          <linearGradient id={gradient} x1="0" x2="0" y1="0" y2="1">
            <stop offset="0" stopColor={color} stopOpacity="0.14" />
            <stop offset="1" stopColor={color} stopOpacity="0" />
          </linearGradient>
        </defs>
        {ticks.map((v) => (
          <g key={v}>
            <line
              x1={m.left}
              x2={width - m.right}
              y1={y(v)}
              y2={y(v)}
              className={s.grid}
            />
            <text
              x={m.left - axisGap}
              y={y(v) + 4}
              textAnchor="end"
              className={s.axisText}
            >
              {formatVal(v)}
            </text>
          </g>
        ))}
        {reference && (
          <g>
            <line
              x1={m.left}
              x2={width - m.right}
              y1={y(reference.y)}
              y2={y(reference.y)}
              stroke="var(--muted)"
              strokeDasharray="4 4"
            />
            <text
              x={width - m.right}
              y={y(reference.y) - 6}
              textAnchor="end"
              className={s.axisText}
            >
              {reference.label}
            </text>
          </g>
        )}
        {area && <path d={fill} fill={`url(#${gradient})`} />}
        <path
          d={line}
          fill="none"
          stroke={color}
          strokeWidth="2"
          strokeLinejoin="round"
          strokeLinecap="round"
        />
        {active != null && (
          <line
            x1={x(active)}
            x2={x(active)}
            y1={m.top}
            y2={m.top + ih}
            className={s.gridStrong}
          />
        )}
        {points.map((p, i) => (
          <circle
            key={i}
            cx={x(i)}
            cy={y(p.y)}
            r={active === i ? 5 : 3.5}
            fill={color}
            stroke="var(--mq-gap)"
            strokeWidth="2"
          />
        ))}
        {xEnd > xLast && (
          <line
            x1={x(points.length - 1)}
            x2={xAt(xEnd)}
            y1={y(points.at(-1).y)}
            y2={y(points.at(-1).y)}
            stroke={color}
            strokeWidth="2"
            strokeDasharray="2 5"
            strokeLinecap="round"
          />
        )}
        {spots.map((spot, i) => (
          <g key={badges[i].key}>
            <line
              x1={spot.x}
              x2={spot.x}
              y1={spot.footY}
              y2={spot.y + radius}
              stroke={color}
              strokeWidth="1"
            />
            <circle
              cx={spot.x}
              cy={spot.footY}
              r="3.5"
              fill="var(--mq-gap)"
              stroke={color}
              strokeWidth="2"
            />
          </g>
        ))}
        {xTicks
          ? xTicks.map(({ value, label }, i) => {
              let anchor = "middle";
              if (xTicks.length > 1 && i === 0) anchor = "start";
              if (i > 0 && i === xTicks.length - 1) anchor = "end";
              return (
                <text
                  key={value}
                  x={xAt(value)}
                  y={full - 6}
                  textAnchor={anchor}
                  className={s.axisText}
                >
                  {label}
                </text>
              );
            })
          : points.map((p, i) =>
              i % labelEvery === 0 || i === points.length - 1 ? (
                <text
                  key={`l${i}`}
                  x={x(i)}
                  y={full - 6}
                  textAnchor={
                    points.length > 1 && i === 0
                      ? "start"
                      : i > 0 && i === points.length - 1
                        ? "end"
                        : "middle"
                  }
                  className={s.axisText}
                >
                  {p.x}
                </text>
              ) : null,
            )}
        <rect
          x={m.left - 10}
          y={m.top}
          width={iw + 20}
          height={ih}
          className={s.hit}
          onPointerDown={pick}
          onPointerMove={pick}
          onPointerLeave={() => {
            setActive(null);
            t.hide();
          }}
        />
      </svg>
      {spots.map((spot, i) => {
        const badge = badges[i];
        const show = (event) => {
          t.showFor(event.currentTarget, badge.tip);
          badge.onActive?.(true);
        };
        const hide = () => {
          t.hide();
          badge.onActive?.(false);
        };
        return (
          <span
            key={badge.key}
            role="img"
            aria-label={badge.name}
            tabIndex={0}
            className={s.lineBadge}
            style={{
              left: `${(spot.x * 100) / width}%`,
              top: `${(spot.y * 100) / full}%`,
              width: BADGE,
              height: BADGE,
            }}
            onPointerEnter={show}
            onPointerDown={show}
            // A finger lifted leaves the badge: its tip stays until the next touch.
            onPointerLeave={(event) => event.pointerType !== "touch" && hide()}
            onFocus={show}
            onBlur={hide}
          >
            {badge.icon}
          </span>
        );
      })}
      <Tip tip={t.tip} />
    </div>
  );
}

/* --------------------------------------------------------- segmented bar */

export function SegmentBar({ items, format }) {
  const t = useTip();
  const { td, locale } = useI18n();
  const total = items.reduce((sum, item) => sum + item.value, 0);
  const shade = (i) =>
    `color-mix(in srgb, var(--accent) ${30 + (70 * i) / Math.max(1, items.length - 1)}%, var(--surface))`;
  return (
    <div className={s.chart} ref={t.ref}>
      <div className={s.segments}>
        {items.map((item, i) => (
          <div
            key={item.label}
            style={{ flex: item.value, "--tone": shade(i), outline: "none" }}
            {...tipHandlers(
              t,
              <TipBody
                title={`${item.label} (${item.range})`}
                rows={[
                  [td("player.chart.distPer90"), format(item.value)],
                  [
                    td("player.chart.share"),
                    formatLocalizedNumber(Math.round((item.value / total) * 100), 0, locale, { unit: "%" }),
                  ],
                ]}
              />,
            )}
            aria-label={`${item.label} : ${format(item.value)}`}
          />
        ))}
      </div>
      <div className={s.legend} style={{ marginTop: 10 }}>
        {items.map((item, i) => (
          <span key={item.label} style={{ "--tone": shade(i) }}>
            <i className={s.swatch} />
            {item.label}{" "}
            <b style={{ color: "var(--ink-strong)", fontWeight: 600 }}>
              {format(item.value)}
            </b>
          </span>
        ))}
      </div>
      <Tip tip={t.tip} />
    </div>
  );
}

/* ---------------------------------------------------------------- gauge */

export function Gauge({ value, label, size = 180 }) {
  const { td } = useI18n();
  const c = size / 2,
    r = size * 0.4;
  const a0 = Math.PI * 0.8,
    a1 = Math.PI * 2.2;
  const at = a0 + ((a1 - a0) * value) / 100;
  const arc = (from, to) => {
    const [x0, y0] = polar(c, c, r, from);
    const [x1, y1] = polar(c, c, r, to);
    return `M${x0} ${y0}A${r} ${r} 0 ${to - from > Math.PI ? 1 : 0} 1 ${x1} ${y1}`;
  };
  return (
    <svg
      viewBox={`0 0 ${size} ${size * 0.86}`}
      role="img"
      aria-label={td("player.chart.gaugeAria", { label, value })}
      style={{ display: "block", width: "100%", height: "auto" }}
    >
      <path
        d={arc(a0, a1)}
        fill="none"
        stroke="var(--mq-track)"
        strokeWidth="10"
      />
      <path
        d={arc(a0, at)}
        fill="none"
        stroke="var(--accent)"
        strokeWidth="10"
      />
      <text x={c} y={c + 8} textAnchor="middle" className={s.gaugeValue}>
        {value}
      </text>
      <text x={c} y={c + 28} textAnchor="middle" className={s.gaugeLabel}>
        {label}
      </text>
    </svg>
  );
}

/* ------------------------------------------------------------ sparkline */

export function Sparkline({ values, width = 84, height = 26 }) {
  const min = Math.min(...values),
    max = Math.max(...values);
  const x = (i) => 2 + (i / (values.length - 1)) * (width - 4);
  const y = (v) => height - 3 - ((v - min) / (max - min || 1)) * (height - 6);
  const d = values.map((v, i) => `${i ? "L" : "M"}${x(i)} ${y(v)}`).join("");
  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      width={width}
      height={height}
      aria-hidden="true"
    >
      <path
        d={d}
        fill="none"
        stroke="var(--accent)"
        strokeWidth="1.5"
        strokeLinejoin="round"
      />
      <circle
        cx={x(values.length - 1)}
        cy={y(values[values.length - 1])}
        r="2.5"
        fill="var(--accent)"
      />
    </svg>
  );
}
