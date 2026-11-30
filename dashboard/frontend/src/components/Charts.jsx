"use client";
import React from "react";
import { isNumber, number } from "../services/format.js";
import { Empty } from "./UI.jsx";
import { useHoverBubble } from "./HoverCard.jsx";
import tStyles from "./MatchTabs.module.css";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
// A match page gives its teams their crests' colours (--chart-home / --chart-away, § 64).
const colors = [
  "var(--chart-home, light-dark(#1d6fd6, #3b8eff))",
  "var(--chart-away, light-dark(#53687f, #9cc7ff))",
];
function bounds(values) {
  const hi = values.reduce((max, v) => Math.max(max, v), 1);
  return { max: hi * 1.05, ticks: [0, hi / 4, hi / 2, (hi * 3) / 4, hi] };
}
function ScatterPlotView({
  appearances = [],
  xKey = "xg",
  yKey = "xa",
  xLabel = "xG",
  yLabel = "xA",
  onPlayer = () => {},
}) {
  const { t, td, formatNumber } = useI18n();
  const compact = (v) =>
    isNumber(v) ? formatNumber(v, { maximumFractionDigits: 2 }) : "—";
  const valid = appearances.filter(
    (r) => isNumber(r[xKey]) && isNumber(r[yKey]),
  );
  if (!valid.length)
    return <Empty>{td("chart.scatterUnavailable")}</Empty>;
  const shown =
      valid.length > 1200
        ? Array.from(
            { length: 1200 },
            (_, i) => valid[Math.floor((i * valid.length) / 1200)],
          )
        : valid,
    x = bounds(valid.map((r) => r[xKey])),
    y = bounds(valid.map((r) => r[yKey]));
  return (
    <figure className="chart-figure">
      <svg
        className="scatter-chart"
        viewBox="0 0 640 310"
        role="img"
        aria-label={td("chart.scatterAria", { x: xLabel, y: yLabel })}
      >
        <title>{td("chart.scatterTitle", { x: xLabel, y: yLabel })}</title>
        <desc>{td("chart.scatterDesc", { count: valid.length })}</desc>
        {y.ticks.map((v, i) => (
          <g key={i}>
            <line
              x1="44"
              y1={260 - (v / y.max) * 225}
              x2="615"
              y2={260 - (v / y.max) * 225}
              stroke="light-dark(#dedee0, #2a2a2c)"
            />
            <text
              className="chart-tick"
              x="38"
              y={264 - (v / y.max) * 225}
              textAnchor="end"
              fill="light-dark(#606062, #9e9ea0)"
              fontSize="10"
            >
              {number(v, 1)}
            </text>
          </g>
        ))}
        {x.ticks.map((v, i) => (
          <text
            key={i}
            className="chart-tick"
            x={44 + (v / x.max) * 570}
            y="280"
            fill="light-dark(#606062, #9e9ea0)"
            fontSize="10"
          >
            {number(v, 1)}
          </text>
        ))}
        <text
          className="chart-axis"
          x="44"
          y="15"
          fill="light-dark(#606062, #9e9ea0)"
          fontSize="11"
        >
          {yLabel === "xA" ? t("metrics.xa") : yLabel}
        </text>
        <text
          className="chart-axis"
          x="615"
          y="305"
          textAnchor="end"
          fill="light-dark(#606062, #9e9ea0)"
          fontSize="11"
        >
          {xLabel === "xG" ? t("metrics.xg") : xLabel}
        </text>
        {/* One delegated handler for all points; each point is named by its
            <title>, which is also its tooltip. */}
        <g
          onClick={(e) => {
            const id =
              e.target.closest?.("[data-open-player]")?.dataset.openPlayer;
            if (id) onPlayer(id);
          }}
          onKeyDown={(e) => {
            const id = e.target.dataset?.openPlayer;
            if (id && ["Enter", " "].includes(e.key)) {
              e.preventDefault();
              onPlayer(id);
            }
          }}
        >
          {shown.map((r, i) => (
            <circle
              key={`${r.id}:${i}`}
              className="chart-point"
              data-open-player={r.id}
              cx={44 + (r[xKey] / x.max) * 570}
              cy={260 - (r[yKey] / y.max) * 225}
              r="3.2"
              fill={colors[0]}
              stroke="light-dark(#eaeaec, #18181a)"
              strokeWidth="0.7"
              opacity=".65"
              role="button"
              tabIndex="0"
            >
              <title>{`${r.name} · ${r.team} · ${xLabel} : ${compact(r[xKey])} · ${yLabel} : ${compact(r[yKey])}`}</title>
            </circle>
          ))}
        </g>
      </svg>
      <figcaption>
        {td("chart.scatterCaption", {
          valid: formatNumber(valid.length),
          shown: formatNumber(shown.length),
          missing: formatNumber(appearances.length - valid.length),
        })}
      </figcaption>
    </figure>
  );
}
// The overview re-renders on every provider update (dialog, comparison…);
// redrawing up to 1,200 interactive points is skipped unless inputs change.
export const ScatterPlot = React.memo(ScatterPlotView);
/** Lets the page paint first, then draws the plot in a background render. */
export function DeferredScatterPlot(props) {
  const { td } = useI18n();
  const ready = React.useDeferredValue(true, false);
  return ready ? (
    <ScatterPlot {...props} />
  ) : (
    <div
      className="chart-pending"
      role="status"
      aria-label={td("chart.loadingAria")}
    />
  );
}
const OUTCOMES = {
  Goal: ["chart.shot.goal", "But"],
  OwnGoal: ["chart.shot.ownGoal", "But contre son camp"],
  Miss: ["chart.shot.miss", "Tir non cadré"],
  Post: ["chart.shot.post", "Poteau"],
};
const BODY_PARTS = {
  RightFoot: ["chart.body.rightFoot", "Pied droit"],
  LeftFoot: ["chart.body.leftFoot", "Pied gauche"],
  Header: ["chart.body.header", "Tête"],
  OtherBodyParts: ["chart.body.other", "Autre"],
};
const SITUATIONS = {
  RegularPlay: ["chart.sit.regularPlay", "Jeu placé"],
  FromCorner: ["chart.sit.corner", "Corner"],
  SetPiece: ["chart.sit.setPiece", "Coup de pied arrêté"],
  FastBreak: ["chart.sit.fastBreak", "Contre-attaque"],
  FreeKick: ["chart.sit.freeKick", "Coup franc"],
  ThrowInSetPiece: ["chart.sit.throwIn", "Touche"],
  Penalty: ["chart.sit.penalty", "Penalty"],
  IndividualPlay: ["chart.sit.individual", "Action individuelle"],
};
const resolvePair = (fn, pair) => (fn ? fn(pair[0]) : pair[1]);
/** But, poteau, tir contré, cadré or non cadré, from the fields a shot row carries. */
function shotOutcome(s, td) {
  if (s.isOwnGoal) return resolvePair(td, OUTCOMES.OwnGoal);
  if (s.isGoal) return resolvePair(td, OUTCOMES.Goal);
  if (s.isBlocked) return td ? td("chart.shot.blocked") : "Tir contré";
  if (OUTCOMES[s.type]) return resolvePair(td, OUTCOMES[s.type]);
  if (s.type === "AttemptSaved" || s.isOnTarget === true)
    return td ? td("chart.shot.onTarget") : "Tir cadré";
  if (s.isOnTarget === false) return resolvePair(td, OUTCOMES.Miss);
  return td ? td("chart.shot.shot") : "Tir";
}
const shotMinute = (s) =>
  isNumber(s.minute)
    ? `${number(s.minute)}${isNumber(s.minuteAdded) && s.minuteAdded > 0 ? `+${number(s.minuteAdded)}` : ""}′`
    : "—";
const xgText = (v, t) =>
  isNumber(v) ? number(v, 2) : t ? t("metrics.missing") : "Non renseigné";
export const shotText = (s, t, td) =>
  `${s.playerName || (td ? td("chart.unknownPlayer") : "Joueur inconnu")} · ${shotMinute(s)} · ${shotOutcome(s, td)} · xG : ${xgText(s.xg, t)}`;
export const eventId = (match, s) =>
  s.playerId ? `${match.id}:${s.playerId}` : undefined;
/** The bubble of a shot: who, when, for whom, its xG and how it ended. */
export function ShotCard({ match, shot }) {
  const { t, td } = useI18n();
  const home = shot.teamId === match.home.id;
  const team = home ? match.home : shot.teamId === match.away.id ? match.away : null;
  const rows = [
    ["xG", xgText(shot.xg, t)],
    [td("chart.outcomeLabel"), shotOutcome(shot, td)],
    BODY_PARTS[shot.bodyPart] && [td("chart.bodyPartLabel"), resolvePair(td, BODY_PARTS[shot.bodyPart])],
    SITUATIONS[shot.situation] && [td("chart.situationLabel"), resolvePair(td, SITUATIONS[shot.situation])],
  ].filter(Boolean);
  return (
    <div data-shot-card>
      <p className={tStyles.bubbleHead}>{shot.playerName || td("chart.unknownPlayer")}</p>
      <p className={tStyles.bubbleNote}>
        {team && (
          <i
            className="legend-dot"
            style={{ background: colors[home ? 0 : 1] }}
          />
        )}
        {[team?.name, shotMinute(shot)].filter(Boolean).join(" · ")}
      </p>
      {rows.map(([label, value]) => (
        <p key={label} className={tStyles.bubbleRow}>
          <span>{label}</span>
          <span />
          <b>{value}</b>
        </p>
      ))}
    </div>
  );
}
function Point({ match, shot, x, y, onPlayer, showGoalBall = false, bubble }) {
  const { t, td } = useI18n();
  const id = eventId(match, shot);
  const label = shotText(shot, t, td);
  const teamColor = colors[shot.teamId === match.home.id ? 0 : 1];
  const ball = showGoalBall && shot.isGoal;
  const show = (event) =>
    bubble?.show(event.currentTarget, <ShotCard match={match} shot={shot} />);
  const point = (
    <circle
      className="chart-point shot-point"
      data-open-player={id}
      cx={x}
      cy={y}
      r={ball ? 8 : shot.isGoal ? 6 : 4}
      fill={ball ? "#f8fafc" : shot.isGoal ? teamColor : "transparent"}
      stroke={teamColor}
      role={id ? "button" : "img"}
      tabIndex={0}
      aria-label={label}
      onMouseEnter={show}
      onMouseLeave={bubble?.hide}
      onFocus={show}
      onBlur={bubble?.hide}
      onClick={() => id && onPlayer(id)}
      onKeyDown={(e) => {
        if (e.key === "Escape") bubble?.hide();
        else if (id && ["Enter", " "].includes(e.key)) {
          e.preventDefault();
          onPlayer(id);
        }
      }}
    />
  );

  if (!ball) return point;
  return (
    <g className="xg-goal-marker">
      {point}
      <path
        d="M0-3.5 3.3-1.1 2 2.8h-4L-3.3-1.1Z
           M-2.3-7.1h4.6L0-5.5Z
           M6-4.3l1.4 4.4-2.3-1.8Z M6 4.5 2.3 7.2l1-2.6Z
           M-2.3 7.2-6 4.5l2.7.1Z M-7.4.1-6-4.3l.9 2.6Z
           M0-3.5V-5.7 M3.3-1.1l2-.7 M2 2.8l1.4 1.9
           M-2 2.8l-1.4 1.9 M-3.3-1.1l-2-.7"
        transform={`translate(${x} ${y})`}
        fill="#1e293b"
        stroke="#1e293b"
        strokeWidth="0.7"
        strokeLinejoin="round"
        strokeLinecap="round"
        pointerEvents="none"
        aria-hidden="true"
      />
    </g>
  );
}
export function ShotMap({ match, teamId = "all", onPlayer = () => {} }) {
  const { td } = useI18n();
  const bubble = useHoverBubble({ width: 240 });
  if (match.coverage?.shots === false || !match.shots?.length)
    return <Empty>{td("match.shotsUnavailable")}</Empty>;
  const shots = match.shots.filter(
      (s) => teamId === "all" || s.teamId === teamId,
    ),
    located = shots.filter((s) => isNumber(s.x) && isNumber(s.y));
  if (!located.length) return <Empty>{td("match.shotCoordsUnavailable")}</Empty>;
  const mapLabel = td("chart.shotMapAria", { home: match.home.name, away: match.away.name });
  return (
    <figure className="chart-figure">
      <div className="chart-legend">
        {["home", "away"]
          .filter((side) => teamId === "all" || match[side].id === teamId)
          .map((side) => (
            <span key={side}>
              <i
                className="legend-dot"
                style={{ background: colors[side === "home" ? 0 : 1] }}
              />
              {match[side].name}
            </span>
          ))}
      </div>
      <svg
        viewBox="0 0 660 443"
        role="img"
        aria-label={mapLabel}
      >
        <title>{mapLabel}</title>
        <desc>{td("chart.shotMapDesc")}</desc>
        <rect
          x="26"
          y="22"
          width="608"
          height="394"
          fill="light-dark(#ebebed, #18181a)"
          stroke="light-dark(#d0d0d2, #3d3d3f)"
        />
        <path
          d="M330 22v394M26 102h96v234H26M634 102h-96v234h96"
          fill="none"
          stroke="light-dark(#d0d0d2, #3d3d3f)"
        />
        <circle
          cx="330"
          cy="219"
          r="53"
          fill="none"
          stroke="light-dark(#d0d0d2, #3d3d3f)"
        />
        {located.map((s, i) => (
          <Point
            key={s.id || i}
            match={match}
            shot={s}
            x={26 + (s.x / 105) * 608}
            y={22 + (s.y / 68) * 394}
            onPlayer={onPlayer}
            bubble={bubble}
          />
        ))}
      </svg>
      {bubble.bubble}
      {(() => {
        // Only the gaps there are: a complete map says nothing under it.
        const gaps = [
          [shots.filter((s) => !isNumber(s.xg)).length, td("chart.xgMissing")],
          [shots.length - located.length, td("chart.coordsMissing")],
        ].filter(([n]) => n > 0);
        return gaps.length ? (
          <figcaption>{gaps.map(([n, label]) => `${n} ${label}`).join(" · ")}</figcaption>
        ) : null;
      })()}
    </figure>
  );
}
/** The width of the box a drawing is given, once it is on the page. */
function useBoxWidth() {
  const ref = React.useRef(null);
  const [width, setWidth] = React.useState(0);
  React.useEffect(() => {
    const node = ref.current;
    if (!node || typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(([entry]) =>
      setWidth(Math.round(entry.contentRect.width)),
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

/**
 * `maxHeight`: the height its place caps the drawing at (the match overview: 290 px).
 * A wide box then gets a wider drawing at the same scale, where the 640 px one sat in
 * the middle of it with a third of the width left empty (1 015 px wide at 1920).
 * `extraTime`: the match went to extra time (/api/forecasts/live, as the win-probability
 * chart reads it); a shot of the extra time (its period, or a minute past the 90th, added
 * time being 90 + minute_added) says so too. The chart then runs to the 120th with the
 * win-probability chart's ticks and its marks at the 90th and the 105th. A finished match's
 * lines run to the end of the span: no shot after the last one adds no xG.
 */
export function XgTimeline({
  match,
  teamId = "all",
  onPlayer = () => {},
  maxHeight,
  extraTime = false,
}) {
  const { td, formatNumber } = useI18n();
  const compact = (v) =>
    isNumber(v) ? formatNumber(v, { maximumFractionDigits: 2 }) : "—";
  const [box, boxWidth] = useBoxWidth();
  const bubble = useHoverBubble({ width: 240 });
  const width =
      maxHeight && boxWidth
        ? Math.max(640, Math.round((boxWidth * 280) / maxHeight))
        : 640,
    plot = width - 70;
  if (match.coverage?.shots === false || !match.shots?.length)
    return <Empty>{td("match.shotsUnavailable")}</Empty>;
  const selected = match.shots.filter(
      (s) => teamId === "all" || s.teamId === teamId,
    ),
    valid = selected
      .filter((s) => isNumber(s.xg) && isNumber(s.minute) && !s.isOwnGoal)
      .sort((a, b) => a.minute - b.minute);
  if (!valid.length) return <Empty>{td("chart.xgUnavailable")}</Empty>;
  const sides = ["home", "away"].filter(
      (side) => teamId === "all" || match[side].id === teamId,
    ),
    series = sides.map((side) => {
      let total = 0;
      return {
        side,
        events: valid
          .filter((s) => s.teamId === match[side].id)
          .map((s) => ({ shot: s, total: (total += s.xg) })),
        get total() {
          return total;
        },
      };
    }),
    rawMax = Math.max(1, ...series.map((s) => s.total)) * 1.1,
    step =
      rawMax <= 1
        ? 0.25
        : rawMax <= 3
          ? 0.5
          : rawMax <= 6
            ? 1
            : Math.ceil(rawMax / 4),
    max = Math.ceil(rawMax / step) * step,
    ticks = Array.from(
      { length: Math.round(max / step) + 1 },
      (_, i) => i * step,
    ),
    extra =
      extraTime ||
      match.shots.some(
        (s) =>
          s.period === "extra_time" || (isNumber(s.minute) && s.minute > 90),
      ),
    duration = Math.max(
      extra ? 120 : 90,
      Math.ceil(Math.max(90, ...valid.map((s) => s.minute)) / 15) * 15,
    ),
    timeStep = extra ? 15 : Math.max(15, Math.ceil(duration / 6 / 15) * 15),
    x = (minute) => 44 + (minute / duration) * plot,
    end = match.status === "finished" ? `H${x(duration)}` : "",
    timeTicks = Array.from(
      { length: Math.floor(duration / timeStep) + 1 },
      (_, i) => i * timeStep,
    ),
    differs = series.some(
      (s) =>
        isNumber(match[s.side].xg) &&
        Math.abs(s.total - match[s.side].xg) > 0.02,
    ),
    timelineLabel = td("chart.xgTimelineAria", {
      home: match.home.name,
      away: match.away.name,
    }),
    excludedCount = selected.length - valid.length;
  return (
    <figure className="chart-figure" ref={box}>
      <svg
        className="xg-timeline"
        viewBox={`0 0 ${width} 280`}
        role="img"
        aria-label={timelineLabel}
      >
        <title>{timelineLabel}</title>
        <desc>{td("chart.xgTimelineDesc")}</desc>
        {ticks.map((value) => (
          <g key={value}>
            <line
              x1="44"
              x2={width - 26}
              y1={245 - (value / max) * 220}
              y2={245 - (value / max) * 220}
              stroke="light-dark(#dadadc, #303032)"
            />
            <text
              className="chart-tick"
              x="34"
              y={249 - (value / max) * 220}
              textAnchor="end"
              fill="light-dark(#666668, #9a9a9c)"
              fontSize="11"
            >
              {compact(value)}
            </text>
          </g>
        ))}
        {extra && (
          <g data-extra-time>
            <line
              x1={x(90)}
              x2={x(90)}
              y1="25"
              y2="245"
              stroke="var(--muted)"
              strokeWidth="1.5"
            />
            <line
              x1={x(105)}
              x2={x(105)}
              y1="25"
              y2="245"
              stroke="var(--border-strong)"
              strokeDasharray="2 3"
            />
          </g>
        )}
        {timeTicks.map((value) => (
          <text
            key={value}
            className="chart-tick"
            x={x(value)}
            y="268"
            textAnchor="middle"
            fill="light-dark(#666668, #9a9a9c)"
            fontSize="11"
          >
            {value}′
          </text>
        ))}
        <text
          className="chart-axis"
          x="44"
          y="13"
          fill="light-dark(#666668, #9a9a9c)"
          fontSize="10"
        >
          {td("chart.xgAxis")}
        </text>
        {series.map(({ side, events }, i) => (
          <g key={side}>
            <path
              data-series={side}
              d={`M44 245 ${events.map((e) => `H${x(e.shot.minute)} V${245 - (e.total / max) * 220}`).join(" ")} ${end}`}
              stroke={colors[side === "home" ? 0 : 1]}
              strokeWidth="2"
              fill="none"
            />
            {events.map((e, j) => (
              <Point
                key={e.shot.id || j}
                match={match}
                shot={e.shot}
                x={x(e.shot.minute)}
                y={245 - (e.total / max) * 220}
                onPlayer={onPlayer}
                showGoalBall
                bubble={bubble}
              />
            ))}
          </g>
        ))}
      </svg>
      {bubble.bubble}
      <div className="chart-legend">
        {series.map((s) => (
          <span key={s.side}>
            <i
              className="legend-dot"
              style={{ background: colors[s.side === "home" ? 0 : 1] }}
            />
            {match[s.side].name} <strong>{compact(s.total)} xG</strong>
          </span>
        ))}
      </div>
      <figcaption>
        {td("chart.xgCaption", { differs: differs ? td("chart.xgDiffers") : "" })}
        {excludedCount > 0 && (
          <> {td(pluralKey("chart.eventsExcluded", excludedCount), { count: excludedCount })}</>
        )}
      </figcaption>
    </figure>
  );
}
