"use client";
/**
 * Feature #5 — Live Matchday Fantasy Points Pane:
 * Displays live/latest gameweek points for the user's XI and bench using either official
 * Pulselive `event/{gw}/live/` stats or Vega's real-time match event estimator.
 */
import React from "react";
import Link from "next/link";
import { Loader2, RefreshCw } from "lucide-react";
import { Media } from "../UI.jsx";

function buildEventChips(p) {
  const chips = [];
  if (p.goals > 0) chips.push({ key: "g", label: p.goals > 1 ? `${p.goals}G` : "G", tone: "pos" });
  if (p.assists > 0) chips.push({ key: "a", label: p.assists > 1 ? `${p.assists}A` : "A", tone: "pos" });
  if (p.cleanSheets > 0) chips.push({ key: "cs", label: "CS", tone: "accent" });
  if (p.saves >= 3) chips.push({ key: "sv", label: `${p.saves}SV`, tone: "accent" });
  if (p.bonus > 0) chips.push({ key: "b", label: `B+${p.bonus}`, tone: "gold" });
  if (p.yellowCards > 0) chips.push({ key: "yc", label: "YC", tone: "gold" });
  if (p.redCards > 0) chips.push({ key: "rc", label: "RC", tone: "neg" });
  return chips;
}

export default function FantasyLivePane({
  liveData,
  loading = false,
  onRefresh,
  squadPlayersByExt,
  href,
  t,
}) {
  if (loading && !liveData) {
    return (
      <div className="fc-pane">
        <section className="fc-panel">
          <p className="fantasy-standings-loading">
            <Loader2 size={14} className="account-spin" aria-hidden="true" />
            <span>{t("fantasyClub.loading")}</span>
          </p>
        </section>
      </div>
    );
  }

  if (!liveData?.players?.length) {
    return (
      <div className="fc-pane">
        <section className="fc-panel">
          <p className="fc-muted">{t("fantasyClub.planner.noFixtures")}</p>
        </section>
      </div>
    );
  }

  const starters = liveData.players.filter((p) => !p.isBench);
  const bench = liveData.players.filter((p) => p.isBench);

  const renderRow = (p, idx) => {
    const matched = squadPlayersByExt?.get(String(p.externalId)) || null;
    const pid = p.playerId || matched?.vegaPlayerId || "";
    const img = matched?.vegaImageUrl || "";
    const chips = buildEventChips(p);
    const rowState = p.isBench
      ? "bench"
      : p.fixtureState === "live"
        ? "live"
        : p.fixtureState === "finished"
          ? "done"
          : "pending";

    return (
      <li key={`${p.externalId || p.name}-${idx}`} data-state={rowState}>
        <Media name={p.name} url={img} className="fc-av" />
        <span className="fc-who">
          <b>
            {pid ? (
              <Link prefetch={false} className="fc-link" href={href("/joueurs/", { id: pid, q: "" })}>
                {p.webName || p.name}
              </Link>
            ) : (
              p.webName || p.name
            )}{" "}
            {p.isCaptain && (
              <span className="fc-pill fc-pill--mono fc-pill--solid" data-tone="accent">
                C{p.multiplier > 1 ? ` ×${p.multiplier}` : ""}
              </span>
            )}
            {!p.isCaptain && p.isViceCaptain && (
              <span className="fc-pill fc-pill--mono">VC</span>
            )}
          </b>
          <small>
            {p.fixtureState === "live" && (
              <span className="fc-pill fc-pill--mono" data-tone="neg" style={{ marginRight: 6 }}>
                {p.fixtureMinute}′{p.fixtureScore ? ` · ${p.fixtureScore}` : ""}
              </span>
            )}
            {p.fixtureState === "finished" && p.fixtureScore && (
              <span className="fc-pill fc-pill--mono" style={{ marginRight: 6 }}>
                FT {p.fixtureScore}
              </span>
            )}
            {p.clubName}
            {p.opponentShort ? ` vs ${p.opponentShort} (${p.isHome ? "H" : "A"})` : ""}
            {p.minutes > 0 ? ` · ${p.minutes}′` : ""}
          </small>
        </span>

        <span className="fc-ev">
          {chips.map((c) => (
            <span key={c.key} className="fc-pill fc-pill--mono" data-tone={c.tone}>
              {c.label}
            </span>
          ))}
        </span>

        <b className="fc-pts" data-bump={p.fixtureState === "live" && p.effectivePoints > 0 ? "" : undefined}>
          {p.isBench ? p.livePoints : p.effectivePoints}
        </b>
      </li>
    );
  };

  return (
    <div className="fc-pane">
      {/* Live Hero Stats Strip */}
      <section className="fc-panel">
        <div className="fc-head">
          {liveData.isLive && <span className="fc-dot" data-live="" aria-hidden="true" />}
          <h3>
            {liveData.gameweek
              ? t("fantasyClub.live.title", { gw: liveData.gameweek })
              : t("fantasyClub.tab.live")}
          </h3>
          <span className="fc-pill" data-tone={liveData.isLive ? "neg" : undefined}>
            {liveData.isLive ? t("fantasyClub.live.statusLive") : t("fantasyClub.live.statusFinal")}
          </span>
          {liveData.estimated && <small>{t("fantasyClub.live.estimatedNote")}</small>}
          {onRefresh && (
            <button
              type="button"
              className="fc-btn fc-btn--sm fc-end"
              disabled={loading}
              onClick={onRefresh}
            >
              <RefreshCw size={12} className={loading ? "account-spin" : undefined} aria-hidden="true" />
              <span>{t("fantasyClub.live.refresh")}</span>
            </button>
          )}
        </div>

        <div className="fc-stats">
          <div className="fc-stat">
            <span className="fc-label">{t("fantasyClub.live.kpiTotal")}</span>
            <b>{liveData.liveTotal}</b>
            <small>pts</small>
          </div>
          <div className="fc-stat">
            <span className="fc-label">{t("fantasyClub.live.kpiPlaying")}</span>
            <b>
              {liveData.playingCount}
              <span className="fc-muted" style={{ fontSize: "var(--text-sm)", fontWeight: 500 }}>
                / {starters.length}
              </span>
            </b>
            <small>{t("fantasyClub.live.kpiDone")}: {liveData.finishedCount}</small>
          </div>
          <div className="fc-stat">
            <span className="fc-label">{t("fantasyClub.live.kpiLeft")}</span>
            <b>{liveData.yetToPlayCount}</b>
            <small>{t("fantasyClub.filterStarters")}</small>
          </div>
          <div className="fc-stat">
            <span className="fc-label">{t("fantasyClub.live.kpiBench")}</span>
            <b>{liveData.benchTotal}</b>
            <small>pts</small>
          </div>
          <div className="fc-stat">
            <span className="fc-label">{t("fantasyClub.live.kpiCaptain")}</span>
            <b>{liveData.captainPoints}</b>
            <small>pts</small>
          </div>
        </div>
      </section>

      {/* Live Starting XI + Bench Breakdown */}
      <section className="fc-panel">
        <div className="fc-head">
          <span className="fc-label">{t("fantasyClub.filterStarters")} ({starters.length})</span>
        </div>
        <ul className="fc-list">{starters.map(renderRow)}</ul>

        {bench.length > 0 && (
          <>
            <div className="fc-head" style={{ marginTop: 16 }}>
              <span className="fc-label">{t("account.fantasy.benchShort")} ({bench.length})</span>
            </div>
            <ul className="fc-list">{bench.map(renderRow)}</ul>
          </>
        )}
      </section>
    </div>
  );
}
