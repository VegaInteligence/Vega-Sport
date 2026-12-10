"use client";
/**
 * Feature #1 — Mini-Leagues & Rival Spy Split-Panel Pane:
 * Displays official global rank, mini-league cards, clickable standings table, and
 * side-by-side Rival Spy drawer (shared players, your differentials, their differentials,
 * captaincy duel, and projected xPts edge).
 */
import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { ArrowDownRight, ArrowUpRight, Eye, Loader2, Medal, RefreshCw, X } from "lucide-react";
import { fetchFantasyRival, fetchFantasyStandings } from "../../services/fantasy-client.js";
import { compareRivalSquads } from "../../services/fantasy-analytics.js";
import { number } from "../../services/format.js";
import { Media } from "../UI.jsx";

function RankMovement({ rank, lastRank }) {
  if (!rank || !lastRank || rank === lastRank) return null;
  const up = rank < lastRank;
  const diff = Math.abs(lastRank - rank);
  return (
    <span className={`fantasy-rank-move ${up ? "is-up" : "is-down"}`}>
      {up ? <ArrowUpRight size={13} strokeWidth={2.2} aria-hidden="true" /> : <ArrowDownRight size={13} strokeWidth={2.2} aria-hidden="true" />}
      <span>{diff.toLocaleString()}</span>
    </span>
  );
}

export default function FantasyLeaguePane({
  provider,
  squad,
  rowsById,
  season,
  onRefresh,
  refreshing,
  href,
  t,
}) {
  const isPulselive = provider.engine === "pulselive";
  const isLive = provider.syncMode === "live_api";
  const leagues = Array.isArray(squad.leagues) ? squad.leagues : [];
  const inlineStandings = Array.isArray(squad.standings) ? squad.standings : null;

  const [selectedLeague, setSelectedLeague] = useState(null);
  const [tableState, setTableState] = useState({ leagueId: "", loading: false, error: false, rows: [], leagueName: "" });
  const [rivalState, setRivalState] = useState({ teamId: "", row: null, loading: false, error: false, data: null });

  useEffect(() => {
    setSelectedLeague(null);
    setTableState({ leagueId: "", loading: false, error: false, rows: [], leagueName: "" });
    setRivalState({ teamId: "", row: null, loading: false, error: false, data: null });
  }, [provider.id, squad.teamId]);

  // Auto-open the first private mini-league (or first league) on desktop so standings aren't empty.
  useEffect(() => {
    if (isPulselive && leagues.length > 0 && !selectedLeague && !inlineStandings) {
      openLeague(leagues[0]);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [provider.id, squad.teamId, leagues.length]);

  useEffect(() => {
    if (!rivalState.teamId) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") setRivalState({ teamId: "", row: null, loading: false, error: false, data: null });
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [rivalState.teamId]);

  async function openLeague(league) {
    if (!isPulselive || !league?.id) return;
    setSelectedLeague(league);
    setRivalState({ teamId: "", row: null, loading: false, error: false, data: null });
    setTableState({ leagueId: league.id, loading: true, error: false, rows: [], leagueName: league.name });
    const res = await fetchFantasyStandings({
      providerId: provider.id,
      leagueId: league.id,
      kind: league.kind || "classic",
    });
    if (!res.ok) {
      setTableState({ leagueId: league.id, loading: false, error: true, rows: [], leagueName: league.name });
      return;
    }
    setTableState({
      leagueId: league.id,
      loading: false,
      error: false,
      rows: res.rows || [],
      leagueName: res.leagueName || league.name,
    });
  }

  async function openRival(row) {
    if (!isPulselive || !row?.teamId) return;
    if (rivalState.teamId === row.teamId) {
      setRivalState({ teamId: "", row: null, loading: false, error: false, data: null });
      return;
    }
    setRivalState({ teamId: row.teamId, row, loading: true, error: false, data: null });
    const res = await fetchFantasyRival({
      providerId: provider.id,
      rivalId: row.teamId,
      gameweek: squad.gameweek || null,
      season: season || "",
    });
    if (!res.ok) {
      setRivalState({ teamId: row.teamId, row, loading: false, error: true, data: null });
      return;
    }
    setRivalState({ teamId: row.teamId, row, loading: false, error: false, data: res });
  }

  const comparison = useMemo(() => {
    if (!rivalState.data) return null;
    return compareRivalSquads(squad, rivalState.data, {
      providerId: provider.id,
      rowsById: rowsById || new Map(),
    });
  }, [rivalState.data, squad, provider.id, rowsById]);

  if (!isLive) {
    return (
      <div className="fc-pane">
        <section className="fc-panel">
          <div className="fc-head">
            <Medal size={15} strokeWidth={2} aria-hidden="true" />
            <h3>{t("fantasyClub.rank.title")}</h3>
          </div>
          <p className="fc-muted">{t("fantasyClub.rank.privateNotice", { league: provider.shortName })}</p>
        </section>
      </div>
    );
  }

  const topPct =
    squad.overallRank && squad.totalManagers && squad.totalManagers > 0
      ? Math.max(0.1, (squad.overallRank / squad.totalManagers) * 100)
      : null;
  const needsRefresh = isPulselive && leagues.length === 0 && squad.teamId;
  const activeRows = inlineStandings || (selectedLeague && tableState.leagueId === selectedLeague.id ? tableState.rows : null);
  const drawerOpen = Boolean(rivalState.teamId);

  const renderDiffItem = (p, idx) => (
    <li key={`${p.externalId || p.name}-${idx}`} data-key={p.isCaptain ? "" : undefined}>
      <Media name={p.name} url={p.imageUrl} className="fc-av" />
      <span className="fc-who">
        <b>
          {p.playerId ? (
            <Link prefetch={false} className="fc-link" href={href("/joueurs/", { id: p.playerId, q: "" })}>
              {p.webName || p.name}
            </Link>
          ) : (
            p.webName || p.name
          )}{" "}
          {p.isCaptain && <span className="fc-pill fc-pill--mono fc-pill--solid" data-tone="accent">C</span>}
        </b>
        <small>
          {p.position ? t(`positions.${p.position === "F" ? "A" : p.position}`) : "—"} · {p.clubName || "—"}
        </small>
      </span>
      <span className="fc-num">
        {p.effectiveExpected != null
          ? `${number(p.effectiveExpected, 1)} xP`
          : p.officialPoints != null
            ? `${p.officialPoints} pts`
            : "—"}
      </span>
    </li>
  );

  return (
    <div className="fc-pane">
      {/* Global Rank & Mini-League Selector */}
      <section className="fc-panel">
        <div className="fantasy-standings-head" style={{ marginBottom: leagues.length ? 12 : 0 }}>
          <h3 className="fantasy-club-block-title">
            <Medal size={15} strokeWidth={2} aria-hidden="true" />
            <span>{t("fantasyClub.rank.title")}</span>
          </h3>
          {squad.overallRank != null && (
            <div className="fantasy-standings-global">
              <span className="fantasy-standings-global-rank">
                <strong>#{squad.overallRank.toLocaleString()}</strong>
                {squad.totalManagers != null && <small> / {squad.totalManagers.toLocaleString()}</small>}
              </span>
              {topPct != null && (
                <span className="fc-pill" data-tone="accent">
                  Top {topPct < 10 ? number(topPct, 1) : Math.round(topPct)}%
                </span>
              )}
              <RankMovement rank={squad.overallRank} lastRank={squad.previousRank} />
              {squad.eventPoints != null && (
                <span className="fantasy-standings-gw">
                  {t("fantasyClub.rank.lastRound", { pts: squad.eventPoints })}
                </span>
              )}
            </div>
          )}
        </div>

        {needsRefresh && (
          <div className="fantasy-standings-refresh">
            <p className="fantasy-standings-quiet">{t("fantasyClub.rank.refreshHint")}</p>
            <button type="button" className="fc-btn" onClick={onRefresh} disabled={refreshing}>
              <RefreshCw size={13} className={refreshing ? "account-spin" : undefined} aria-hidden="true" />
              <span>{t("fantasyClub.rank.loadAction")}</span>
            </button>
          </div>
        )}

        {leagues.length > 0 && (
          <div className="fantasy-leagues-grid">
            {leagues.map((lg) => (
              <button
                key={`${lg.kind}-${lg.id}`}
                type="button"
                className="fantasy-mini-league"
                aria-pressed={selectedLeague?.id === lg.id}
                onClick={() => openLeague(lg)}
              >
                <span className="fantasy-mini-league-top">
                  <strong>{lg.name}</strong>
                  <span className={`fantasy-mini-scope ${lg.scope === "private" ? "is-private" : ""}`}>
                    {lg.kind === "h2h"
                      ? "H2H"
                      : lg.scope === "private"
                        ? t("fantasyClub.rank.privateScope")
                        : t("fantasyClub.rank.officialScope")}
                  </span>
                </span>
                <span className="fantasy-mini-league-foot">
                  <span className="fantasy-mini-rank">
                    #{lg.rank.toLocaleString()}
                    {lg.totalEntries ? <small> / {lg.totalEntries.toLocaleString()}</small> : null}
                  </span>
                  <RankMovement rank={lg.rank} lastRank={lg.lastRank} />
                </span>
              </button>
            ))}
          </div>
        )}
      </section>

      {selectedLeague && tableState.loading && (
        <section className="fc-panel">
          <p className="fantasy-standings-loading">
            <Loader2 size={14} className="account-spin" aria-hidden="true" />
            <span>{t("fantasyClub.rank.loadingTable", { name: selectedLeague.name })}</span>
          </p>
        </section>
      )}
      {selectedLeague && tableState.error && (
        <section className="fc-panel">
          <p className="fc-muted">{t("fantasyClub.rank.tableUnavailable")}</p>
        </section>
      )}

      {/* Split Layout: Standings Table (0.85fr) + Sticky Rival Spy Drawer (1.15fr) */}
      {activeRows && activeRows.length > 0 && (
        <div className="fc-split" data-open={drawerOpen ? "" : undefined}>
          <section className="fc-panel">
            <div className="fc-head">
              <h3>{tableState.leagueName || selectedLeague?.name || provider.shortName}</h3>
              <small>
                {isPulselive
                  ? t("fantasyClub.rival.clickHint")
                  : t("fantasyClub.rank.topShown", { count: activeRows.length })}
              </small>
            </div>
            <div className="fc-scroll">
              <table className="fc-table fc-table--compact">
                <thead>
                  <tr>
                    <th scope="col">#</th>
                    <th scope="col">{t("fantasyClub.rank.colTeam")}</th>
                    <th scope="col" className="is-num fc-hide-split">
                      {t("fantasyClub.rank.colRound")}
                    </th>
                    <th scope="col" className="is-num">
                      {t("fantasyClub.rank.colTotal")}
                    </th>
                    {isPulselive && <th scope="col" aria-label={t("fantasyClub.rival.spyAction")} />}
                  </tr>
                </thead>
                <tbody>
                  {activeRows.map((row, idx) => {
                    const isMe =
                      row.isMe ||
                      (row.teamId && (row.teamId === squad.teamId || row.teamId === squad.subTeamId));
                    const isOpen = Boolean(row.teamId && rivalState.teamId === row.teamId);
                    const canSpy = isPulselive && !isMe && Boolean(row.teamId);
                    return (
                      <tr
                        key={`${row.teamId || row.teamName}-${idx}`}
                        data-me={isMe ? "" : undefined}
                        data-open={isOpen ? "" : undefined}
                        style={canSpy ? { cursor: "pointer" } : undefined}
                        onClick={canSpy ? () => openRival(row) : undefined}
                      >
                        <td>
                          <span className="fc-cell">
                            <strong>{row.rank}</strong>
                            <RankMovement rank={row.rank} lastRank={row.lastRank} />
                          </span>
                        </td>
                        <td>
                          <span className="fc-cell">
                            <span className="fc-who">
                              {canSpy ? (
                                <button
                                  type="button"
                                  className="fc-link"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    openRival(row);
                                  }}
                                >
                                  <b>{row.teamName}</b>
                                </button>
                              ) : (
                                <b>
                                  {row.teamName}
                                  {isMe && (
                                    <span className="fc-pill fc-pill--mono" data-tone="accent" style={{ marginLeft: 6 }}>
                                      {t("fantasyClub.rank.youBadge")}
                                    </span>
                                  )}
                                </b>
                              )}
                              {row.managerName && <small>{row.managerName}</small>}
                            </span>
                          </span>
                        </td>
                        <td className="is-num fc-hide-split">
                          {row.eventPoints != null ? row.eventPoints : "—"}
                        </td>
                        <td className="is-num">
                          <strong>{row.totalPoints != null ? row.totalPoints.toLocaleString() : "—"}</strong>
                        </td>
                        {isPulselive && (
                          <td className="is-num">
                            {canSpy && (
                              <button
                                type="button"
                                className="fc-btn fc-btn--sm fc-reveal"
                                aria-expanded={isOpen}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  openRival(row);
                                }}
                              >
                                <Eye size={12} aria-hidden="true" />
                                <span className="fc-hide-sm">{t("fantasyClub.rival.spyAction")}</span>
                              </button>
                            )}
                          </td>
                        )}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>

          {drawerOpen && (
            <>
              <div
                className="fc-scrim"
                onClick={() => setRivalState({ teamId: "", row: null, loading: false, error: false, data: null })}
                aria-hidden="true"
              />
              <aside
                className="fc-drawer"
                data-sheet=""
                role="dialog"
                aria-label={t("fantasyClub.rival.title", { name: rivalState.row?.teamName || "" })}
              >
                <header className="fc-drawer__head fc-vs">
                  <span className="fc-who fc-who--lg">
                    <b>{squad.teamName}</b>
                    <small>
                      {squad.totalPoints != null ? `${squad.totalPoints.toLocaleString()} pts` : "—"}
                      {squad.eventPoints != null ? ` · GW ${squad.eventPoints}` : ""}
                    </small>
                  </span>
                  {comparison?.pointsGap != null ? (
                    <span className="fc-pill" data-tone={comparison.pointsGap >= 0 ? "pos" : "neg"}>
                      {comparison.pointsGap > 0 ? "+" : ""}
                      {comparison.pointsGap}
                    </span>
                  ) : (
                    <span className="fc-pill">VS</span>
                  )}
                  <span className="fc-who fc-who--lg">
                    <b>{rivalState.data?.teamName || rivalState.row?.teamName}</b>
                    <small>
                      {rivalState.row?.totalPoints != null
                        ? `${rivalState.row.totalPoints.toLocaleString()} pts`
                        : "—"}
                      {rivalState.row?.eventPoints != null ? ` · GW ${rivalState.row.eventPoints}` : ""}
                    </small>
                  </span>
                  <button
                    type="button"
                    className="fc-btn fc-btn--icon"
                    aria-label={t("ui.close")}
                    onClick={() => setRivalState({ teamId: "", row: null, loading: false, error: false, data: null })}
                  >
                    <X size={14} aria-hidden="true" />
                  </button>
                </header>

                <div className="fc-drawer__body">
                  {rivalState.loading ? (
                    <p className="fantasy-standings-loading">
                      <Loader2 size={14} className="account-spin" aria-hidden="true" />
                      <span>{t("fantasyClub.rival.loading", { name: rivalState.row?.teamName || "" })}</span>
                    </p>
                  ) : rivalState.error || !comparison ? (
                    <p className="fc-muted">{t("fantasyClub.rival.unavailable")}</p>
                  ) : (
                    <>
                      <div className="fc-stats fc-stats--sm">
                        <div className="fc-stat">
                          <span className="fc-label">{t("fantasyClub.rival.captainMatchup")}</span>
                          <b style={{ fontSize: "var(--text-md)" }}>
                            {comparison.sameCaptain
                              ? t("fantasyClub.rival.sameCaptain")
                              : `${comparison.myCaptain?.webName || "—"} vs ${comparison.rivalCaptain?.webName || "—"}`}
                          </b>
                        </div>
                        <div className="fc-stat">
                          <span className="fc-label">{t("fantasyClub.rival.xptsEdge")}</span>
                          <b>
                            {comparison.projectedEdge != null ? (
                              <span
                                className="fc-pill"
                                data-tone={comparison.projectedEdge >= 0 ? "pos" : "neg"}
                              >
                                {comparison.projectedEdge > 0 ? "+" : ""}
                                {number(comparison.projectedEdge, 1)} xP
                              </span>
                            ) : (
                              "—"
                            )}
                          </b>
                        </div>
                      </div>

                      <div className="fc-cmp">
                        <section>
                          <span className="fc-label">
                            {t("fantasyClub.rival.yourDiffs", { count: comparison.myDifferentials.length })}
                          </span>
                          {comparison.myDifferentials.length ? (
                            <ul className="fc-list">{comparison.myDifferentials.map(renderDiffItem)}</ul>
                          ) : (
                            <p className="fc-muted">{t("fantasyClub.rival.noDiffs")}</p>
                          )}
                        </section>

                        <section>
                          <span className="fc-label">
                            {t("fantasyClub.rival.shared", { count: comparison.shared.length })}
                          </span>
                          <div className="fc-pills">
                            {comparison.shared.map((p, i) => (
                              <span key={`${p.externalId || p.name}-${i}`} className="fc-pill">
                                {p.webName || p.name}
                              </span>
                            ))}
                          </div>
                        </section>

                        <section>
                          <span className="fc-label">
                            {t("fantasyClub.rival.theirDiffs", { count: comparison.rivalDifferentials.length })}
                          </span>
                          {comparison.rivalDifferentials.length ? (
                            <ul className="fc-list">{comparison.rivalDifferentials.map(renderDiffItem)}</ul>
                          ) : (
                            <p className="fc-muted">{t("fantasyClub.rival.noDiffs")}</p>
                          )}
                        </section>
                      </div>
                    </>
                  )}
                </div>
              </aside>
            </>
          )}
        </div>
      )}
    </div>
  );
}
