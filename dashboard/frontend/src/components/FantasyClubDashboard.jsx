"use client";
/**
 * /clubs?clubsView=fantasy — "Mon Fantasy" Club Performance Center.
 *
 * Evaluates each linked Fantasy team (FPL, MPG, LaLiga Fantasy, Biwenger, MLS Fantasy,
 * Fantrax, Bundesliga Fantasy, Kickbase, Fantacalcio, Cartola FC, Liga Portugal, SPL,
 * Eliteserien, Allsvenskan, UCL, etc.) as a real club using that league's authentic
 * scoring criteria + Vega-Sport's underlying analytics (xPts, xG+xA, Grade /10, Score Vega).
 */
import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { AlertTriangle, ArrowDownRight, ArrowRight, ArrowUpRight, Flame, Loader2, Medal, RefreshCw, Settings2, Sparkles, Trophy } from "lucide-react";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { useResearch } from "../hooks/ResearchContext.jsx";
import useFantasySquads from "../hooks/useFantasySquads.js";
import useCompactRead from "../hooks/useCompactRead.js";
import { compactGeneration } from "../services/compact-reads.js";
import { playerAverage } from "../services/player-directory.js";
import { FANTASY_BY_ID } from "../services/fantasy-leagues.js";
import { fetchFantasyStandings, syncFantasyProvider } from "../services/fantasy-client.js";
import { fantasyProviderFromListId } from "../services/fantasy-squads.js";
import { evaluateFantasyClub } from "../services/fantasy-scoring.js";
import { countryFlag } from "../services/home-country.js";
import { number } from "../services/format.js";
import { localizeCountry } from "../i18n/countries.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { Card, Empty, Grade, Media, Skeleton } from "./UI.jsx";
import PageFeedback from "./PageFeedback.jsx";

const METRIC_LABELS = {
  goalsAssists: "fantasyClub.colGA",
  goals: "fantasyClub.colGoals",
  assists: "fantasyClub.colAssists",
  xgi: "fantasyClub.colXgi",
  chancesCreated: "fantasyClub.colChances",
  shotsOnTarget: "fantasyClub.colSot",
  passesAccurate: "fantasyClub.colPasses",
  duelsWon: "fantasyClub.colDuels",
  tackles: "fantasyClub.colTackles",
  recoveries: "fantasyClub.colRecoveries",
  defensiveActions: "fantasyClub.colDefActions",
  saves: "fantasyClub.colSaves",
  avgMinutes: "fantasyClub.colAvgMin",
  grade10: "fantasyClub.colGrade",
};

function formatMetricCell(player, key) {
  if (!player.hasStats) return "—";
  if (key === "goalsAssists") return `${player.goals} + ${player.assists}`;
  if (key === "xgi") return number(player.xgi, 2);
  if (key === "avgMinutes") return `${Math.round(player.avgMinutes)}′`;
  if (key === "grade10") return player.grade10 != null ? number(player.grade10, 1) : "—";
  return number(player[key] ?? 0, 0);
}

function formatPrimaryScore(value, ruleset) {
  if (value == null) return "—";
  if (ruleset.id === "kickbase_actions") return Math.round(value).toLocaleString();
  if (ruleset.id === "mpg_notes" || ruleset.id === "fantavoto") return number(value, 2);
  return number(value, 1);
}

function formatDelta(delta, ruleset) {
  if (delta == null) return null;
  const digits = ruleset.id === "kickbase_actions" ? 0 : ruleset.id === "mpg_notes" || ruleset.id === "fantavoto" ? 2 : 1;
  const sign = delta > 0 ? "+" : "";
  return `${sign}${number(delta, digits)}`;
}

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

/** Live rankings & interactive mini-league standings panel inside /clubs?clubsView=fantasy. */
function FantasyStandingsPanel({ provider, squad, onRefresh, refreshing, t }) {
  const isPulselive = provider.engine === "pulselive";
  const isLive = provider.syncMode === "live_api";
  const leagues = Array.isArray(squad.leagues) ? squad.leagues : [];
  const inlineStandings = Array.isArray(squad.standings) ? squad.standings : null;

  const [selectedLeague, setSelectedLeague] = useState(null);
  const [tableState, setTableState] = useState({ leagueId: "", loading: false, error: false, rows: [], leagueName: "" });

  // Reset selected league when switching between fantasy teams.
  useEffect(() => {
    setSelectedLeague(null);
    setTableState({ leagueId: "", loading: false, error: false, rows: [], leagueName: "" });
  }, [provider.id, squad.teamId]);

  async function openLeague(league) {
    if (!isPulselive || !league?.id) return;
    if (selectedLeague?.id === league.id && tableState.rows.length) {
      setSelectedLeague(null);
      return;
    }
    setSelectedLeague(league);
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

  if (!isLive) {
    return (
      <Card className="fantasy-standings-card is-private-note">
        <div className="fantasy-standings-head">
          <h3 className="fantasy-club-block-title">
            <Medal size={15} strokeWidth={2} aria-hidden="true" />
            <span>{t("fantasyClub.rank.title")}</span>
          </h3>
        </div>
        <p className="fantasy-standings-quiet">{t("fantasyClub.rank.privateNotice", { league: provider.shortName })}</p>
      </Card>
    );
  }

  const topPct =
    squad.overallRank && squad.totalManagers && squad.totalManagers > 0
      ? Math.max(0.1, (squad.overallRank / squad.totalManagers) * 100)
      : null;
  const needsRefreshForLeagues = isPulselive && leagues.length === 0 && squad.teamId;
  const activeRows = inlineStandings || (selectedLeague && tableState.leagueId === selectedLeague.id ? tableState.rows : null);

  return (
    <Card className="fantasy-standings-card">
      <div className="fantasy-standings-head">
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
              <span className="fantasy-badge" data-captain="true">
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

      {needsRefreshForLeagues && (
        <div className="fantasy-standings-refresh">
          <p className="fantasy-standings-quiet">{t("fantasyClub.rank.refreshHint")}</p>
          <button type="button" className="button button-secondary" onClick={onRefresh} disabled={refreshing}>
            <RefreshCw size={13} strokeWidth={2} className={refreshing ? "account-spin" : undefined} aria-hidden="true" />
            <span>{t("fantasyClub.rank.loadAction")}</span>
          </button>
        </div>
      )}

      {leagues.length > 0 && (
        <div className="fantasy-leagues-grid">
          {leagues.map((lg) => {
            const isOpen = selectedLeague?.id === lg.id;
            return (
              <button
                key={`${lg.kind}-${lg.id}`}
                type="button"
                className="fantasy-mini-league"
                aria-pressed={isOpen}
                disabled={!isPulselive}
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
            );
          })}
        </div>
      )}

      {selectedLeague && tableState.loading && (
        <p className="fantasy-standings-loading">
          <Loader2 size={14} className="account-spin" aria-hidden="true" />
          <span>{t("fantasyClub.rank.loadingTable", { name: selectedLeague.name })}</span>
        </p>
      )}
      {selectedLeague && tableState.error && (
        <p className="fantasy-standings-quiet">{t("fantasyClub.rank.tableUnavailable")}</p>
      )}

      {activeRows && activeRows.length > 0 && (
        <div className="fantasy-standings-table-wrap">
          {selectedLeague && (
            <div className="fantasy-standings-table-title">
              <strong>{tableState.leagueName || selectedLeague.name}</strong>
              <small>{t("fantasyClub.rank.topShown", { count: activeRows.length })}</small>
            </div>
          )}
          <div className="table-scroll">
            <table className="data-table fantasy-standings-table">
              <thead>
                <tr>
                  <th scope="col">#</th>
                  <th scope="col">{t("fantasyClub.rank.colTeam")}</th>
                  <th scope="col" className="fantasy-standings-num">{t("fantasyClub.rank.colRound")}</th>
                  <th scope="col" className="fantasy-standings-num">{t("fantasyClub.rank.colTotal")}</th>
                </tr>
              </thead>
              <tbody>
                {activeRows.map((row, idx) => {
                  const isMe =
                    row.isMe ||
                    (row.teamId && (row.teamId === squad.teamId || row.teamId === squad.subTeamId));
                  return (
                    <tr key={`${row.teamId || row.teamName}-${idx}`} data-me={isMe ? "true" : undefined}>
                      <td className="fantasy-standings-pos">
                        <span className="fantasy-standings-pos-inner">
                          <span>{row.rank}</span>
                          <RankMovement rank={row.rank} lastRank={row.lastRank} />
                        </span>
                      </td>
                      <td>
                        <strong className="fantasy-standings-team">
                          {row.teamName}
                          {isMe && <span className="fantasy-badge" data-captain="true">{t("fantasyClub.rank.youBadge")}</span>}
                        </strong>
                        {row.managerName && <small className="fantasy-standings-mgr">{row.managerName}</small>}
                      </td>
                      <td className="fantasy-standings-num">{row.eventPoints != null ? row.eventPoints : "—"}</td>
                      <td className="fantasy-standings-num fantasy-club-num-strong">{row.totalPoints != null ? row.totalPoints.toLocaleString() : "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </Card>
  );
}

/** Builds the list of selectable Fantasy teams from local squads + cross-device synced fantasy-* watchlists. */
function useAvailableFantasyTeams(squads, researchLists) {
  return useMemo(() => {
    const byId = new Map();
    for (const [providerId, squad] of Object.entries(squads || {})) {
      if (!FANTASY_BY_ID[providerId] || !squad?.players?.length) continue;
      byId.set(providerId, squad);
    }
    for (const list of Array.isArray(researchLists) ? researchLists : []) {
      const providerId = fantasyProviderFromListId(list?.id);
      if (!providerId || byId.has(providerId)) continue;
      const entries = (list.entries || []).filter((e) => e?.kind === "players" && e.id);
      if (!entries.length) continue;
      byId.set(providerId, {
        providerId,
        teamId: providerId,
        teamName: list.name || FANTASY_BY_ID[providerId].shortName,
        managerName: "",
        gameweek: null,
        totalPoints: null,
        overallRank: null,
        syncMode: FANTASY_BY_ID[providerId].syncMode,
        players: entries.map((e) => ({
          externalId: e.id,
          name: e.name,
          webName: e.name,
          clubName: "",
          position: "",
          isCaptain: false,
          isViceCaptain: false,
          isBench: false,
          vegaPlayerId: e.id,
          vegaPlayerName: e.name,
          vegaImageUrl: e.imageUrl || "",
          vegaTeamId: "",
          matched: true,
        })),
      });
    }
    return [...byId.entries()].map(([providerId, squad]) => ({
      providerId,
      provider: FANTASY_BY_ID[providerId],
      squad,
    }));
  }, [squads, researchLists]);
}

export default function FantasyClubDashboard() {
  const f = useFootballData();
  const research = useResearch();
  const fantasy = useFantasySquads();
  const { lang, t } = useI18n();

  const teams = useAvailableFantasyTeams(fantasy.squads, research?.data?.lists);
  const [selectedId, setSelectedId] = useState("");
  const [filterLine, setFilterLine] = useState("all");
  const [sortBy, setSortBy] = useState("perf");
  const [refreshing, setRefreshing] = useState(false);

  const active = useMemo(
    () => teams.find((item) => item.providerId === selectedId) || teams[0] || null,
    [teams, selectedId],
  );

  async function handleRefreshLive() {
    if (!active || active.provider.syncMode !== "live_api" || refreshing) return;
    setRefreshing(true);
    try {
      const res = await syncFantasyProvider({
        providerId: active.providerId,
        teamId: active.squad.teamId,
        subTeamId: active.squad.subTeamId || "",
        season: f.season || "",
      });
      if (res.ok && !res.needsTeamSelection) {
        fantasy.saveSquad(active.providerId, res, f.season || "");
      }
    } finally {
      setRefreshing(false);
    }
  }

  // Fetch Vega stats for the active Fantasy team's clubs/league in one bounded query.
  const activeTeamIds = useMemo(() => {
    if (!active) return [];
    return [...new Set(active.squad.players.map((p) => p.vegaTeamId).filter(Boolean))].sort();
  }, [active]);

  const queryParams = useMemo(() => {
    if (!active) return null;
    const provider = active.provider;
    const publishedLeagues = new Set(
      f.manifest?.seasons?.find((s) => s.id === f.season)?.chunks?.map((c) => c.leagueId) || [],
    );
    const hasPublishedLeague =
      provider.leagueId &&
      provider.id !== "fantrax" &&
      (!publishedLeagues.size || publishedLeagues.has(provider.leagueId));

    if (provider.syncMode === "live_api" && hasPublishedLeague && activeTeamIds.length > 0) {
      return {
        season: f.season,
        leagues: provider.leagueId,
        teams: activeTeamIds.slice(0, 60).join(","),
        whole: 1,
        minutes: 0,
        basis: "total",
        sort: "score",
        direction: "desc",
        page: 1,
        limit: 100,
      };
    }
    if (activeTeamIds.length > 0) {
      return {
        season: f.season,
        leagues: "all",
        teams: activeTeamIds.slice(0, 60).join(","),
        whole: 1,
        detail: "profile",
        minutes: 0,
        page: 1,
        limit: 100,
      };
    }
    if (hasPublishedLeague) {
      return {
        season: f.season,
        leagues: provider.leagueId,
        whole: 1,
        detail: "profile",
        minutes: 0,
        page: 1,
        limit: 100,
      };
    }
    return null;
  }, [active, activeTeamIds, f.manifest, f.season]);

  const statsRead = useCompactRead("players", queryParams || {}, {
    enabled: Boolean(f.compactMode && queryParams),
    refreshManifest: f.refreshManifest,
    clock: compactGeneration(f.manifest),
  });

  const rowsById = useMemo(() => {
    const map = new Map();
    const raw = statsRead.value?.data?.players || [];
    const isProfile = queryParams?.detail === "profile";
    for (const row of raw) {
      const pid = row.playerId || row.id;
      if (!pid) continue;
      if (isProfile && row.profile) {
        map.set(pid, playerAverage(row.profile, "total"));
      } else {
        map.set(pid, { ...row, score: row.power?.score ?? null });
      }
    }
    return map;
  }, [statsRead.value, queryParams?.detail]);

  const report = useMemo(
    () => (active ? evaluateFantasyClub(active.providerId, active.squad, rowsById) : null),
    [active, rowsById],
  );

  const visiblePlayers = useMemo(() => {
    if (!report) return [];
    let list = report.players;
    if (filterLine === "starters") list = list.filter((p) => !p.isBench);
    else if (filterLine === "bench") list = list.filter((p) => p.isBench);
    else if (["G", "D", "M", "F"].includes(filterLine)) list = list.filter((p) => p.position === filterLine);

    return [...list].sort((a, b) => {
      if (sortBy === "xpts") return (b.expectedPerMatch ?? -Infinity) - (a.expectedPerMatch ?? -Infinity);
      if (sortBy === "grade") return (b.grade10 ?? -Infinity) - (a.grade10 ?? -Infinity);
      if (sortBy === "score") return (b.vegaScore ?? -Infinity) - (a.vegaScore ?? -Infinity);
      if (sortBy === "official") return (b.officialPoints ?? -Infinity) - (a.officialPoints ?? -Infinity);
      // Default: starters first (if showing all), then highest league fantasy score
      if (filterLine === "all" && a.isBench !== b.isBench) return a.isBench ? 1 : -1;
      return (b.effectivePerMatch ?? b.perMatch ?? -Infinity) - (a.effectivePerMatch ?? a.perMatch ?? -Infinity);
    });
  }, [report, filterLine, sortBy]);

  if (!teams.length) {
    return (
      <>
        <Card className="fantasy-club-empty">
          <Empty>{t("fantasyClub.empty")}</Empty>
          <Link prefetch={false} href="/compte#fantasy" className="button button-primary">
            {t("fantasyClub.connectCta")}
          </Link>
        </Card>
        <PageFeedback
          entityType="fantasy"
          entityName="Fantasy"
          fallbackPath="/clubs?clubsView=fantasy"
        />
      </>
    );
  }

  const { provider, ruleset, squad, summary, lines, mvp, duePlayer, rotationRisks } = report;
  const flag = countryFlag(provider.country);
  const hasOfficialPts = report.players.some((p) => p.officialPoints != null);
  const hasBench = report.players.some((p) => p.isBench);
  const maxLinePts = Math.max(1, ...lines.map((l) => l.avgPts || 0));

  return (
    <>
    <div className="fantasy-club-wrap">
      {/* Switcher across multiple linked countries/leagues */}
      {teams.length > 1 && (
        <div className="fantasy-club-switcher" role="tablist" aria-label={t("fantasyClub.teamsAria")}>
          {teams.map((item) => {
            const fCode = countryFlag(item.provider.country);
            const isSelected = item.providerId === active.providerId;
            return (
              <button
                key={item.providerId}
                type="button"
                role="tab"
                aria-selected={isSelected}
                className="fantasy-club-pill"
                onClick={() => {
                  setSelectedId(item.providerId);
                  setFilterLine("all");
                }}
              >
                {fCode && <span className={`fi fi-${fCode} fantasy-club-flag`} aria-hidden="true" />}
                <span>{item.provider.shortName}</span>
                <small>{item.squad.teamName}</small>
              </button>
            );
          })}
        </div>
      )}

      {/* Hero Club Card + Scoring Rules Criteria */}
      <section className="card fantasy-club-hero">
        <div className="fantasy-club-hero-top">
          <div className="fantasy-club-identity">
            <span className="fantasy-club-emblem" aria-hidden="true">
              {flag ? <span className={`fi fi-${flag} fantasy-club-emblem-flag`} /> : <Trophy size={22} />}
            </span>
            <div>
              <div className="fantasy-club-kicker">
                <span>{provider.name}</span>
                <span>·</span>
                <span>{provider.competition}</span>
                <span>·</span>
                <span>{localizeCountry(provider.country, lang)}</span>
              </div>
              <h2 className="fantasy-club-name">{squad.teamName}</h2>
              <div className="fantasy-club-sub">
                {squad.managerName && <span>{squad.managerName}</span>}
                {squad.gameweek != null && (
                  <span>{t("account.fantasy.gameweekShort", { gw: squad.gameweek })}</span>
                )}
                {squad.totalPoints != null && (
                  <strong>{t("account.fantasy.pointsShort", { pts: squad.totalPoints.toLocaleString() })}</strong>
                )}
                {squad.overallRank != null && <span>#{squad.overallRank.toLocaleString()}</span>}
                <span>
                  {t("fantasyClub.evaluatedCount", {
                    evaluated: report.withStatsCount,
                    total: report.players.length,
                  })}
                </span>
              </div>
            </div>
          </div>

          <div className="fantasy-club-actions">
            {provider.syncMode === "live_api" && squad.teamId && (
              <button
                type="button"
                className="button button-secondary"
                onClick={handleRefreshLive}
                disabled={refreshing}
              >
                <RefreshCw size={14} strokeWidth={1.9} className={refreshing ? "account-spin" : undefined} aria-hidden="true" />
                <span>{t("account.fantasy.refreshAction")}</span>
              </button>
            )}
            <Link prefetch={false} href="/compte#fantasy" className="button button-secondary">
              <Settings2 size={14} strokeWidth={1.9} aria-hidden="true" />
              <span>{t("fantasyClub.manageAction")}</span>
            </Link>
            <Link prefetch={false} href={f.href("/joueurs/", { playersView: "lists" })} className="button button-ghost">
              <span>{t("account.fantasy.openWatchlist")}</span>
              <ArrowRight size={14} strokeWidth={1.9} aria-hidden="true" />
            </Link>
          </div>
        </div>

        <div className="fantasy-club-rules">
          <span className="fantasy-club-rules-title">
            <Sparkles size={13} strokeWidth={2} aria-hidden="true" />
            <span>{t(`fantasyClub.ruleset.${ruleset.id}.title`)}</span>
          </span>
          <ul className="fantasy-club-criteria">
            {ruleset.criteriaKeys.map((key) => (
              <li key={key}>{t(`fantasyClub.criteria.${key}`)}</li>
            ))}
          </ul>
        </div>
      </section>

      {statsRead.loading && !statsRead.value ? (
        <Skeleton kind="table" lines={8} label={t("fantasyClub.loading")} />
      ) : (
        <>
          {/* 5-KPI Club Performance Strip */}
          <dl className="fantasy-club-kpis">
            <div className="card fantasy-club-kpi is-lead">
              <dt>{t(`fantasyClub.ruleset.${ruleset.id}.primaryKpi`)}</dt>
              <dd>
                <strong>{formatPrimaryScore(summary.teamPerf, ruleset)}</strong>
                {summary.teamPerf != null && <small>{ruleset.unit}</small>}
              </dd>
              <span className="fantasy-club-kpi-note">
                {t("fantasyClub.startersBasis", { count: report.startersCount || report.withStatsCount })}
              </span>
            </div>

            <div className="card fantasy-club-kpi">
              <dt>{t("fantasyClub.kpiExpected")}</dt>
              <dd>
                <strong>{formatPrimaryScore(summary.teamExpected, ruleset)}</strong>
                {summary.teamDelta != null && (
                  <span
                    className={`fantasy-club-delta ${summary.teamDelta >= 0 ? "is-pos" : "is-neg"}`}
                    title={t("fantasyClub.deltaHint")}
                  >
                    {formatDelta(summary.teamDelta, ruleset)}
                  </span>
                )}
              </dd>
              <span className="fantasy-club-kpi-note">
                {summary.teamDelta != null && summary.teamDelta < -0.5
                  ? t("fantasyClub.deltaDue")
                  : summary.teamDelta != null && summary.teamDelta > 0.5
                    ? t("fantasyClub.deltaHot")
                    : t("fantasyClub.deltaOnPar")}
              </span>
            </div>

            <div className="card fantasy-club-kpi">
              <dt>{t("fantasyClub.kpiGrade")}</dt>
              <dd>
                <strong>{summary.avgGrade10 != null ? number(summary.avgGrade10, 2) : "—"}</strong>
                {summary.avgGrade10 != null && <small>/10</small>}
              </dd>
              <span className="fantasy-club-kpi-note">{t("fantasyClub.kpiGradeHint")}</span>
            </div>

            <div className="card fantasy-club-kpi">
              <dt>{t("fantasyClub.kpiVegaScore")}</dt>
              <dd>
                {summary.avgVegaScore != null ? (
                  <Grade value={summary.avgVegaScore} title={t("players.scoreTitle")} />
                ) : (
                  <strong>{summary.avgMins != null ? `${Math.round(summary.avgMins)}′` : "—"}</strong>
                )}
              </dd>
              <span className="fantasy-club-kpi-note">
                {summary.avgVegaScore != null ? t("fantasyClub.kpiVegaScoreHint") : t("fantasyClub.kpiAvgMinHint")}
              </span>
            </div>

            <div className="card fantasy-club-kpi">
              <dt>{t("fantasyClub.kpiOutput")}</dt>
              <dd>
                <strong>
                  {summary.totalGoals}G · {summary.totalAssists}A
                </strong>
              </dd>
              <span className="fantasy-club-kpi-note">
                xG + xA : {number(summary.totalXgi, 1)}
              </span>
            </div>
          </dl>

          {/* Official Rankings & Mini-League Standings */}
          <FantasyStandingsPanel
            provider={provider}
            squad={squad}
            onRefresh={handleRefreshLive}
            refreshing={refreshing}
            t={t}
          />

          {/* Line-by-line strength & Smart insights */}
          <div className="fantasy-club-insights">
            <Card className="fantasy-club-lines">
              <h3 className="fantasy-club-block-title">{t("fantasyClub.linesTitle")}</h3>
              <ul className="fantasy-club-line-list">
                {lines.map((line) => {
                  const pct = line.avgPts != null ? Math.min(100, Math.round((line.avgPts / maxLinePts) * 100)) : 0;
                  return (
                    <li key={line.pos} className="fantasy-club-line-row">
                      <span className="fantasy-club-pos-tag" data-pos={line.pos}>
                        {t(`positions.${line.pos === "F" ? "A" : line.pos}`)}
                      </span>
                      <span className="fantasy-club-line-count">{line.count}</span>
                      <span className="fantasy-club-bar" aria-hidden="true">
                        <span style={{ width: `${pct}%` }} />
                      </span>
                      <strong className="fantasy-club-line-val">
                        {formatPrimaryScore(line.avgPts, ruleset)}
                        {line.avgPts != null ? ` ${ruleset.unit}` : ""}
                      </strong>
                      <small className="fantasy-club-line-meta">
                        {line.avgGrade10 != null ? `${number(line.avgGrade10, 1)}/10` : "—"}
                      </small>
                    </li>
                  );
                })}
              </ul>
            </Card>

            <Card className="fantasy-club-callouts">
              <h3 className="fantasy-club-block-title">{t("fantasyClub.insightsTitle")}</h3>
              <ul className="fantasy-club-callout-list">
                {mvp && (
                  <li className="fantasy-club-callout is-mvp">
                    <Trophy size={15} strokeWidth={2} aria-hidden="true" />
                    <div>
                      <strong>{t("fantasyClub.mvpLabel")}</strong>
                      <p>
                        <Link prefetch={false} href={f.href("/joueurs/", { id: mvp.playerId })}>
                          {mvp.name}
                        </Link>{" "}
                        · {formatPrimaryScore(mvp.perMatch, ruleset)} {ruleset.unit} ({mvp.goals}G, {mvp.assists}A)
                      </p>
                    </div>
                  </li>
                )}
                {duePlayer && (
                  <li className="fantasy-club-callout is-upside">
                    <Flame size={15} strokeWidth={2} aria-hidden="true" />
                    <div>
                      <strong>{t("fantasyClub.upsideLabel")}</strong>
                      <p>
                        <Link prefetch={false} href={f.href("/joueurs/", { id: duePlayer.playerId })}>
                          {duePlayer.name}
                        </Link>{" "}
                        · {t("fantasyClub.upsideCopy", {
                          actual: formatPrimaryScore(duePlayer.perMatch, ruleset),
                          expected: formatPrimaryScore(duePlayer.expectedPerMatch, ruleset),
                          unit: ruleset.unit,
                        })}
                      </p>
                    </div>
                  </li>
                )}
                {rotationRisks.length > 0 && (
                  <li className="fantasy-club-callout is-warn">
                    <AlertTriangle size={15} strokeWidth={2} aria-hidden="true" />
                    <div>
                      <strong>{t("fantasyClub.rotationLabel")}</strong>
                      <p>
                        {rotationRisks
                          .slice(0, 3)
                          .map((p) => `${p.name} (${Math.round(p.avgMinutes)}′)`)
                          .join(", ")}
                      </p>
                    </div>
                  </li>
                )}
                {!mvp && !duePlayer && !rotationRisks.length && (
                  <li className="fantasy-club-callout">
                    <p>{t("fantasyClub.noInsightsYet")}</p>
                  </li>
                )}
              </ul>
            </Card>
          </div>

          {/* Squad Performance Table tailored to the league's scoring criteria */}
          <Card className="fantasy-club-table-card">
            <div className="fantasy-club-table-head">
              <div className="segmented-control" role="group" aria-label={t("fantasyClub.filterRoleAria")}>
                {[
                  ["all", t("fantasyClub.filterAll")],
                  ...(hasBench
                    ? [
                        ["starters", t("fantasyClub.filterStarters")],
                        ["bench", t("account.fantasy.benchShort")],
                      ]
                    : []),
                  ["G", "G"],
                  ["D", "D"],
                  ["M", "M"],
                  ["F", "A"],
                ].map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    aria-pressed={filterLine === key}
                    onClick={() => setFilterLine(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>

              <div className="segmented-control" role="group" aria-label={t("fantasyClub.sortAria")}>
                {[
                  ["perf", t("fantasyClub.sortLeague")],
                  ["xpts", t("fantasyClub.sortExpected")],
                  ["grade", t("fantasyClub.colGrade")],
                  ...(hasOfficialPts ? [["official", t("fantasyClub.colOfficial")]] : []),
                  ["score", t("players.colVegaScore")],
                ].map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    aria-pressed={sortBy === key}
                    onClick={() => setSortBy(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            <div className="table-scroll">
              <table className="data-table fantasy-club-table">
                <thead>
                  <tr>
                    <th scope="col">{t("home.colPlayer")}</th>
                    <th scope="col">{t("fantasyClub.colLeaguePerf")}</th>
                    <th scope="col">{t("fantasyClub.colExpected")}</th>
                    {hasOfficialPts && <th scope="col">{t("fantasyClub.colOfficial")}</th>}
                    {ruleset.extraMetrics.map((mKey) => (
                      <th scope="col" key={mKey}>
                        {t(METRIC_LABELS[mKey])}
                      </th>
                    ))}
                    <th scope="col">{t("fantasyClub.colGrade")}</th>
                    <th scope="col">{t("players.colVegaScore")}</th>
                  </tr>
                </thead>
                <tbody>
                  {visiblePlayers.map((p, idx) => (
                    <tr
                      key={p.playerId || `${p.name}-${idx}`}
                      data-bench={p.isBench ? "true" : undefined}
                      data-captain={p.isCaptain ? "true" : undefined}
                    >
                      <td>
                        {p.playerId ? (
                          <Link
                            prefetch={false}
                            className="table-player"
                            href={f.href("/joueurs/", { id: p.playerId, q: "" })}
                          >
                            <Media name={p.name} url={p.imageUrl} className="player-avatar" />
                            <span className="player-copy">
                              <strong className="player-name">
                                {p.name}
                                {p.isCaptain && (
                                  <span className="fantasy-badge" data-captain="true">
                                    C{ruleset.captainMultiplier > 1 ? ` ×${ruleset.captainMultiplier}` : ""}
                                  </span>
                                )}
                                {p.isBench && (
                                  <span className="fantasy-club-bench-tag">
                                    {t("account.fantasy.benchShort")}
                                  </span>
                                )}
                              </strong>
                              <span className="player-meta">
                                {p.position} · {p.clubName || "—"}
                                {p.matches > 0 ? ` · ${p.matches}M (${Math.round(p.avgMinutes)}′)` : ""}
                                {p.lowMinutesRisk ? " ⚠" : ""}
                              </span>
                            </span>
                          </Link>
                        ) : (
                          <span className="player-copy">
                            <strong className="player-name">{p.name}</strong>
                            <span className="player-meta">{p.position} · {p.clubName || "—"}</span>
                          </span>
                        )}
                      </td>
                      <td className="fantasy-club-num-strong">
                        {formatPrimaryScore(p.effectivePerMatch, ruleset)}
                        {p.effectivePerMatch != null && <small> {ruleset.unit}</small>}
                      </td>
                      <td>
                        {formatPrimaryScore(p.effectiveExpected, ruleset)}
                        {p.expectedDelta != null && Math.abs(p.expectedDelta) >= 0.2 && (
                          <span className={`fantasy-club-delta ${p.expectedDelta >= 0 ? "is-pos" : "is-neg"}`}>
                            {formatDelta(p.expectedDelta, ruleset)}
                          </span>
                        )}
                      </td>
                      {hasOfficialPts && (
                        <td>
                          {p.officialPoints != null ? (
                            <span>
                              <strong>{p.officialPoints}</strong>
                              {p.price != null && <small className="fantasy-club-price"> · {number(p.price, 1)}</small>}
                            </span>
                          ) : (
                            "—"
                          )}
                        </td>
                      )}
                      {ruleset.extraMetrics.map((mKey) => (
                        <td key={mKey}>{formatMetricCell(p, mKey)}</td>
                      ))}
                      <td>{p.grade10 != null ? number(p.grade10, 1) : "—"}</td>
                      <td>
                        {p.vegaScore != null ? (
                          <Grade value={p.vegaScore} title={t("players.scoreTitle")} />
                        ) : (
                          "—"
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        </>
      )}
    </div>
    <PageFeedback
      entityType="fantasy"
      entityName={`${provider.shortName} · ${squad.teamName}`}
      entityId={provider.id}
      fallbackPath="/clubs?clubsView=fantasy"
    />
    </>
  );
}
