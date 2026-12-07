"use client";
/**
 * Feature #2 — Season Rank Curve & Bench Regret Analytics Pane:
 * Inline responsive SVG chart (ResizeObserver + useId gradient + keyboard-navigable crosshair)
 * switching between Inverted Log-Scale Overall Rank Trajectory and GW vs Bench Points bars,
 * plus Best Rank, Bench Regret, Transfer Hits, and Chips usage pills.
 */
import React, { useEffect, useId, useRef, useState } from "react";
import { ArrowDown, ArrowUp, ChevronsUp, Crown, Loader2, Shuffle, Zap } from "lucide-react";
import { number } from "../../services/format.js";

const CHIP_ICONS = {
  wildcard: Shuffle,
  freehit: Zap,
  bboost: ChevronsUp,
  "3xc": Crown,
};

function formatCompactRank(r) {
  if (!r || !Number.isFinite(r)) return "—";
  if (r >= 1_000_000) return `${(r / 1_000_000).toFixed(1)}M`;
  if (r >= 10_000) return `${Math.round(r / 1_000)}k`;
  if (r >= 1_000) return `${(r / 1_000).toFixed(1)}k`;
  return String(r);
}

export default function FantasyHistoryPane({ summary, loading = false, isPulselive = false, t }) {
  const gradId = useId();
  const wrapRef = useRef(null);
  const [width, setWidth] = useState(640);
  const [mode, setMode] = useState("rank");
  const [activeIdx, setActiveIdx] = useState(-1);

  const rounds = summary?.rounds || [];

  useEffect(() => {
    const el = wrapRef.current;
    if (!el || typeof ResizeObserver === "undefined") return undefined;
    const measure = (w) => {
      if (w && w > 120) setWidth(Math.round(w));
    };
    measure(el.getBoundingClientRect().width);
    const ro = new ResizeObserver((entries) => {
      measure(entries[0]?.contentRect?.width);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [rounds.length]);

  if (!isPulselive) {
    return (
      <div className="fc-pane">
        <section className="fc-panel">
          <p className="fc-muted">{t("fantasyClub.history.unavailable")}</p>
        </section>
      </div>
    );
  }

  if (loading && !rounds.length) {
    return (
      <div className="fc-pane">
        <section className="fc-panel">
          <p className="fantasy-standings-loading">
            <Loader2 size={14} className="account-spin" aria-hidden="true" />
            <span>{t("fantasyClub.history.loading")}</span>
          </p>
        </section>
      </div>
    );
  }

  if (!rounds.length) {
    return (
      <div className="fc-pane">
        <section className="fc-panel">
          <p className="fc-muted">{t("fantasyClub.history.unavailable")}</p>
        </section>
      </div>
    );
  }

  const H = 232;
  const pad = { top: 18, right: 48, bottom: 26, left: 10 };
  const plotW = Math.max(120, width - pad.left - pad.right);
  const plotH = H - pad.top - pad.bottom;

  const stepX = rounds.length > 1 ? plotW / (rounds.length - 1) : 0;
  const xFor = (i) => pad.left + (rounds.length > 1 ? i * stepX : plotW / 2);

  // Inverted log-scale Y for overall rank (#1 at top!)
  const validRanks = rounds.map((r) => r.overallRank).filter((v) => v != null && v > 0);
  const minLog = validRanks.length ? Math.log10(Math.max(1, Math.min(...validRanks) * 0.7)) : 0;
  const maxLog = validRanks.length ? Math.log10(Math.max(10, Math.max(...validRanks) * 1.25)) : 6;
  const logSpan = Math.max(0.4, maxLog - minLog);
  const yForRank = (rank) => {
    if (!rank || rank <= 0) return pad.top + plotH;
    const norm = (Math.log10(Math.max(1, rank)) - minLog) / logSpan;
    return pad.top + Math.max(0, Math.min(1, norm)) * plotH;
  };

  // Stacked bars for GW points + Bench points
  const maxStack = Math.max(10, ...rounds.map((r) => (r.points || 0) + (r.benchPoints || 0)));
  const barW = Math.max(6, Math.min(26, (plotW / Math.max(1, rounds.length)) * 0.65));

  const rankPts = rounds
    .map((r, i) => (r.overallRank ? { i, x: xFor(i), y: yForRank(r.overallRank), r } : null))
    .filter(Boolean);
  const linePath = rankPts.map((pt, idx) => `${idx === 0 ? "M" : "L"}${pt.x.toFixed(1)},${pt.y.toFixed(1)}`).join(" ");
  const areaPath =
    rankPts.length > 1
      ? `${linePath} L${rankPts[rankPts.length - 1].x.toFixed(1)},${(pad.top + plotH).toFixed(1)} L${rankPts[0].x.toFixed(1)},${(pad.top + plotH).toFixed(1)} Z`
      : "";

  const yTicks = [0, 0.33, 0.66, 1].map((frac) => ({
    y: pad.top + frac * plotH,
    rankLabel: formatCompactRank(Math.round(Math.pow(10, minLog + frac * logSpan))),
    ptsLabel: String(Math.round(maxStack * (1 - frac))),
  }));

  const hovered = activeIdx >= 0 && activeIdx < rounds.length ? rounds[activeIdx] : null;
  const prevHovered = activeIdx > 0 ? rounds[activeIdx - 1] : null;
  const rankDelta =
    hovered?.overallRank && prevHovered?.overallRank
      ? prevHovered.overallRank - hovered.overallRank
      : null;
  const tipX = hovered ? xFor(activeIdx) : 0;
  const tipY = hovered
    ? mode === "rank"
      ? yForRank(hovered.overallRank)
      : pad.top + plotH - (((hovered.points || 0) + (hovered.benchPoints || 0)) / maxStack) * plotH
    : 0;

  return (
    <div className="fc-pane">
      {/* 4-Stat Season Summary + Chips */}
      <div className="fc-stats">
        <div className="fc-stat">
          <span className="fc-label">{t("fantasyClub.history.bestRank")}</span>
          <b>{summary.bestRank != null ? `#${summary.bestRank.toLocaleString()}` : "—"}</b>
          <small>{summary.bestRankGw ? `GW${summary.bestRankGw}` : "—"}</small>
        </div>
        <div className="fc-stat">
          <span className="fc-label">{t("fantasyClub.history.benchRegret")}</span>
          <b>
            <span className="fc-num" data-tone="warn">
              {summary.totalBenchPoints}
            </span>
          </b>
          <small>
            {t("fantasyClub.history.avgGw")}: {summary.avgPoints != null ? number(summary.avgPoints, 1) : "—"}
          </small>
        </div>
        <div className="fc-stat">
          <span className="fc-label">{t("fantasyClub.history.transferHits")}</span>
          <b>
            <span className="fc-num" data-tone={summary.totalTransferHits > 0 ? "neg" : undefined}>
              {summary.totalTransferHits > 0 ? `−${summary.totalTransferHits}` : "0"}
            </span>
          </b>
          <small>pts</small>
        </div>
        <div className="fc-stat">
          <span className="fc-label">{t("fantasyClub.history.chipsTitle")}</span>
          <div className="fc-pills">
            {summary.chipStates.map((chip) => {
              const Icon = CHIP_ICONS[chip.id] || Zap;
              return (
                <span
                  key={chip.id}
                  className="fc-pill"
                  data-tone={chip.used ? undefined : "accent"}
                  title={t(`fantasyClub.history.chip.${chip.id}`)}
                >
                  <Icon size={11} aria-hidden="true" />
                  {t(`fantasyClub.history.chip.${chip.id}`)} ·{" "}
                  {chip.used
                    ? t("fantasyClub.history.chipUsed", { gw: chip.gameweek })
                    : t("fantasyClub.history.chipReady")}
                </span>
              );
            })}
          </div>
        </div>
      </div>

      {/* Interactive Chart Panel */}
      <section className="fc-panel">
        <div className="fc-head">
          <h3>{t("fantasyClub.history.title")}</h3>
          <div className="fc-tabs fc-tabs--sm fc-end" role="tablist">
            <button
              type="button"
              role="tab"
              className="fc-tab"
              aria-selected={mode === "rank"}
              onClick={() => setMode("rank")}
            >
              {t("fantasyClub.history.rankMode")}
            </button>
            <button
              type="button"
              role="tab"
              className="fc-tab"
              aria-selected={mode === "bench"}
              onClick={() => setMode("bench")}
            >
              {t("fantasyClub.history.benchMode")}
            </button>
          </div>
        </div>

        <div
          ref={wrapRef}
          className="fc-chart"
          onMouseLeave={() => setActiveIdx(-1)}
        >
          <svg
            viewBox={`0 0 ${width} ${H}`}
            role="img"
            aria-label={t("fantasyClub.history.title")}
          >
            <defs>
              <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" />
                <stop offset="100%" />
              </linearGradient>
            </defs>

            {yTicks.map((tk, i) => (
              <g key={i}>
                <line className="fc-chart__grid" x1={pad.left} x2={pad.left + plotW} y1={tk.y} y2={tk.y} />
                <text className="fc-chart__axis" x={pad.left + plotW + 6} y={tk.y + 3}>
                  {mode === "rank" ? tk.rankLabel : tk.ptsLabel}
                </text>
              </g>
            ))}

            {mode === "rank" ? (
              <>
                {areaPath && <path d={areaPath} fill={`url(#${gradId})`} />}
                {linePath && <path d={linePath} className="fc-chart__line" />}
                {rankPts.map((pt) => {
                  const isBest = pt.r.gameweek === summary.bestRankGw;
                  return (
                    <circle
                      key={pt.r.gameweek}
                      cx={pt.x}
                      cy={pt.y}
                      r={activeIdx === pt.i ? 5 : isBest ? 4.5 : 3}
                      className={isBest ? "fc-chart__pt fc-chart__pt--best" : "fc-chart__pt"}
                    />
                  );
                })}
              </>
            ) : (
              rounds.map((r, i) => {
                const cx = xFor(i);
                const ptsH = ((r.points || 0) / maxStack) * plotH;
                const benchH = ((r.benchPoints || 0) / maxStack) * plotH;
                const yPts = pad.top + plotH - ptsH;
                const yBench = yPts - benchH;
                return (
                  <g key={r.gameweek}>
                    <rect
                      className="fc-chart__bar"
                      x={cx - barW / 2}
                      y={yPts}
                      width={barW}
                      height={Math.max(1, ptsH)}
                      rx={2}
                    />
                    {benchH > 0 && (
                      <rect
                        className="fc-chart__bar--bench"
                        x={cx - barW / 2}
                        y={yBench}
                        width={barW}
                        height={benchH}
                        rx={2}
                      />
                    )}
                  </g>
                );
              })
            )}

            {/* Crosshair & keyboard-navigable hit areas */}
            {hovered && (
              <line
                className="fc-chart__cross"
                x1={tipX}
                x2={tipX}
                y1={pad.top}
                y2={pad.top + plotH}
              />
            )}

            {rounds.map((r, i) => {
              const cx = xFor(i);
              const hitW = rounds.length > 1 ? stepX : plotW;
              const showLabel =
                rounds.length <= 12 || i === 0 || i === rounds.length - 1 || i % Math.ceil(rounds.length / 8) === 0;
              return (
                <g key={r.gameweek}>
                  {showLabel && (
                    <text
                      className="fc-chart__axis"
                      x={cx}
                      y={H - 6}
                      textAnchor="middle"
                    >
                      J{r.gameweek}
                    </text>
                  )}
                  <rect
                    className="fc-chart__hit"
                    x={cx - hitW / 2}
                    y={pad.top}
                    width={Math.max(8, hitW)}
                    height={plotH}
                    tabIndex={0}
                    aria-label={`GW${r.gameweek}`}
                    onMouseEnter={() => setActiveIdx(i)}
                    onFocus={() => setActiveIdx(i)}
                    onKeyDown={(e) => {
                      if (e.key === "ArrowRight") setActiveIdx(Math.min(rounds.length - 1, i + 1));
                      if (e.key === "ArrowLeft") setActiveIdx(Math.max(0, i - 1));
                    }}
                  />
                </g>
              );
            })}
          </svg>

          {hovered && (
            <div
              className="fc-tip"
              style={{ "--x": `${tipX}px`, "--y": `${Math.max(48, tipY)}px` }}
            >
              <span className="fc-label">GW{hovered.gameweek}</span>
              <span>{t("fantasyClub.history.rankMode")}</span>
              <b>
                {hovered.overallRank ? `#${hovered.overallRank.toLocaleString()}` : "—"}
                {rankDelta != null && rankDelta !== 0 && (
                  <span
                    className="fc-num"
                    data-tone={rankDelta > 0 ? "pos" : "neg"}
                    style={{ marginLeft: 5 }}
                  >
                    {rankDelta > 0 ? <ArrowUp size={10} /> : <ArrowDown size={10} />}
                  </span>
                )}
              </b>
              <span>{t("fantasyClub.rank.colRound")}</span>
              <b>{hovered.points} pts</b>
              <span>{t("fantasyClub.live.kpiBench")}</span>
              <b>{hovered.benchPoints} pts</b>
              {hovered.transfersCost > 0 && (
                <>
                  <span>{t("fantasyClub.history.transferHits")}</span>
                  <b className="fc-num" data-tone="neg">−{hovered.transfersCost}</b>
                </>
              )}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
