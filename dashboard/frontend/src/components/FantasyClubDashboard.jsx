"use client";
/**
 * /clubs?clubsView=fantasy — "Mon Fantasy" Club Performance Center.
 *
 * 5-tab workspace designed via Claude Opus 5.5 xhigh (`fantasy-club.css`):
 *   - Always-visible Hero + Pre-Deadline Readiness Strip (#7)
 *   - Sticky 5-tab bar: Squad (+ Upgrade Finder #4) · Planner (Elo FDR + Captain + Differentials #3)
 *     · Live Matchday (#5) · Season History & Bench Regret (#2) · Mini-Leagues & Rival Spy (#1)
 */
import "../fantasy-club.css";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  AlertTriangle,
  ArrowLeftRight,
  ArrowRight,
  BellRing,
  CalendarRange,
  CircleCheck,
  Crown,
  Flame,
  Radio,
  RefreshCw,
  Settings2,
  Sparkles,
  Timer,
  TrendingUp,
  Trophy,
  Users,
} from "lucide-react";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { useResearch } from "../hooks/ResearchContext.jsx";
import useFantasySquads from "../hooks/useFantasySquads.js";
import useCompactRead from "../hooks/useCompactRead.js";
import useLiveScores from "../hooks/useLiveScores.js";
import { useResource, json as fetchApiJson } from "../services/resources.js";
import { useClubRanking } from "../services/power-ranking.js";
import { compactGeneration } from "../services/compact-reads.js";
import { playerAverage } from "../services/player-directory.js";
import { FANTASY_BY_ID } from "../services/fantasy-leagues.js";
import {
  fetchFantasyHistory,
  fetchFantasyLive,
  fetchFantasyMarket,
  syncFantasyProvider,
} from "../services/fantasy-client.js";
import { fantasyProviderFromListId } from "../services/fantasy-squads.js";
import { evaluateFantasyClub } from "../services/fantasy-scoring.js";
import {
  buildGameweekPlanner,
  computeDeadlineReadiness,
  estimateLiveFantasyFromVega,
  findTransferUpgrades,
  summarizeFantasyHistory,
} from "../services/fantasy-analytics.js";
import { countryFlag } from "../services/home-country.js";
import { number } from "../services/format.js";
import { localizeCountry } from "../i18n/countries.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { useI18nExtra } from "../i18n/extra-client.js";
import { Empty, Grade, Media, Skeleton } from "./UI.jsx";
import NationalFlag from "./NationalFlag.jsx";
import PageFeedback from "./PageFeedback.jsx";

import FantasyPlannerPane from "./fantasy/FantasyPlannerPane.jsx";
import FantasyLivePane from "./fantasy/FantasyLivePane.jsx";
import FantasyHistoryPane from "./fantasy/FantasyHistoryPane.jsx";
import FantasyLeaguePane from "./fantasy/FantasyLeaguePane.jsx";
import FantasyUpgradeDrawer from "./fantasy/FantasyUpgradeDrawer.jsx";

const TAB_IDS = ["squad", "planner", "live", "history", "league"];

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

function formatCountdownText(cd, lang) {
  if (!cd || cd.locked) return "";
  const dUnit = lang === "fr" ? "j" : lang === "de" ? "T" : "d";
  if (cd.days > 0) return `${cd.days}${dUnit} ${cd.hours}h ${String(cd.minutes).padStart(2, "0")}m`;
  if (cd.hours > 0) return `${cd.hours}h ${String(cd.minutes).padStart(2, "0")}m`;
  return `${Math.max(1, cd.minutes)}m`;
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
  useI18nExtra();
  const f = useFootballData();
  const research = useResearch();
  const fantasy = useFantasySquads();
  const params = useSearchParams();
  const { lang, t } = useI18n();

  const teams = useAvailableFantasyTeams(fantasy.squads, research?.data?.lists);
  const [selectedId, setSelectedId] = useState("");
  const [filterLine, setFilterLine] = useState("all");
  const [sortBy, setSortBy] = useState("perf");
  const [refreshing, setRefreshing] = useState(false);

  // Tab state (persisted in URL via replaceState for deep links)
  const urlTab = params.get("fantasyTab");
  const [activeTab, setActiveTab] = useState(() => (TAB_IDS.includes(urlTab) ? urlTab : "squad"));
  const [mountedTabs, setMountedTabs] = useState(() => new Set([TAB_IDS.includes(urlTab) ? urlTab : "squad"]));
  const [flagsOnly, setFlagsOnly] = useState(false);
  const [upgradeTargetId, setUpgradeTargetId] = useState("");
  const [clockNow, setClockNow] = useState(() => Date.now());
  const tabRefs = useRef([]);

  const selectTab = useCallback((tab) => {
    if (!TAB_IDS.includes(tab)) return;
    setActiveTab(tab);
    setMountedTabs((prev) => (prev.has(tab) ? prev : new Set(prev).add(tab)));
    try {
      const u = new URL(window.location.href);
      if (tab === "squad") u.searchParams.delete("fantasyTab");
      else u.searchParams.set("fantasyTab", tab);
      window.history.replaceState(null, "", u.pathname + u.search);
    } catch {}
  }, []);

  const active = useMemo(
    () => teams.find((item) => item.providerId === selectedId) || teams[0] || null,
    [teams, selectedId],
  );

  // Live minute ticker for Pre-Deadline countdown strip (#7)
  useEffect(() => {
    const id = window.setInterval(() => setClockNow(Date.now()), 60_000);
    return () => window.clearInterval(id);
  }, []);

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

  // 1. Fetch Vega stats for the active Fantasy team's clubs/league in one bounded query.
  const activeTeamIds = useMemo(() => {
    if (!active) return [];
    return [...new Set(active.squad.players.map((p) => p.vegaTeamId).filter(Boolean))].sort();
  }, [active]);

  const hasPublishedLeague = useMemo(() => {
    if (!active?.provider?.leagueId || active.provider.id === "fantrax") return false;
    const published = new Set(
      f.manifest?.seasons?.find((s) => s.id === f.season)?.chunks?.map((c) => c.leagueId) || [],
    );
    return !published.size || published.has(active.provider.leagueId);
  }, [active, f.manifest, f.season]);

  const queryParams = useMemo(() => {
    if (!active) return null;
    const provider = active.provider;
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
  }, [active, activeTeamIds, hasPublishedLeague, f.season]);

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

  // 2. Load club Elo & season fixtures for Pre-Deadline Strip (#7), Planner (#3), Upgrade Finder (#4), and Live (#5)
  const needsPlannerOrUpgrade = Boolean(
    active && (mountedTabs.has("planner") || mountedTabs.has("live") || Boolean(upgradeTargetId)),
  );
  const clubRankingRes = useClubRanking(active ? f.season : "");
  const clubEloByTeamId = useMemo(() => {
    const map = new Map();
    for (const row of clubRankingRes.value || []) {
      if (row?.teamId) map.set(row.teamId, row);
    }
    return map;
  }, [clubRankingRes.value]);

  const leagueIdForFixtures = hasPublishedLeague ? active?.provider?.leagueId || "" : "";
  const fixturesRes = useResource(
    `fantasy-fixtures:${leagueIdForFixtures}:${f.season || ""}`,
    () =>
      fetchApiJson(
        "/api/fixtures/season?" +
          new URLSearchParams({ league: leagueIdForFixtures, season: f.season || "", detail: "nav" }),
      ).catch(() => null),
    Boolean(active && leagueIdForFixtures && f.season),
  );
  const seasonFixtures = useMemo(() => {
    const fromSeason = fixturesRes.value?.matches || fixturesRes.value?.data?.matches || [];
    if (fromSeason.length) return fromSeason;
    return f.data?.fixtures || [];
  }, [fixturesRes.value, f.data?.fixtures]);

  // League cohort for Differential Radar (#3) & Transfer Upgrade Finder (#4)
  const cohortRead = useCompactRead(
    "players",
    leagueIdForFixtures
      ? {
          season: f.season,
          leagues: leagueIdForFixtures,
          whole: 1,
          minutes: 0,
          basis: "total",
          sort: "score",
          direction: "desc",
          page: 1,
          limit: 100,
        }
      : {},
    {
      enabled: Boolean(
        f.compactMode &&
          leagueIdForFixtures &&
          (mountedTabs.has("planner") || Boolean(upgradeTargetId)),
      ),
      refreshManifest: f.refreshManifest,
      clock: compactGeneration(f.manifest),
    },
  );
  const cohortRows = useMemo(
    () =>
      (cohortRead.value?.data?.players || []).map((row) => ({
        ...row,
        score: row.power?.score ?? null,
      })),
    [cohortRead.value],
  );

  const isPulselive = active?.provider?.engine === "pulselive";

  // Pulselive market pool (price, ownership %, injury status) for Planner & Upgrades
  const [marketPlayers, setMarketPlayers] = useState([]);
  useEffect(() => {
    if (!isPulselive || !needsPlannerOrUpgrade) {
      setMarketPlayers([]);
      return undefined;
    }
    let alive = true;
    fetchFantasyMarket({ providerId: active.providerId }).then((res) => {
      if (alive && res.ok) setMarketPlayers(res.players || []);
    });
    return () => {
      alive = false;
    };
  }, [isPulselive, active?.providerId, needsPlannerOrUpgrade]);

  // #2 Season History (Pulselive)
  const [historyState, setHistoryState] = useState({ key: "", loading: false, data: null });
  useEffect(() => {
    if (!isPulselive || !active?.squad?.teamId || !mountedTabs.has("history")) return undefined;
    const key = `${active.providerId}:${active.squad.teamId}`;
    if (historyState.key === key && historyState.data) return undefined;
    let alive = true;
    setHistoryState({ key, loading: true, data: null });
    fetchFantasyHistory({ providerId: active.providerId, teamId: active.squad.teamId }).then((res) => {
      if (alive) setHistoryState({ key, loading: false, data: res.ok ? res : null });
    });
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isPulselive, active?.providerId, active?.squad?.teamId, mountedTabs]);

  const historySummary = useMemo(
    () => (historyState.data ? summarizeFantasyHistory(historyState.data) : null),
    [historyState.data],
  );

  // #5 Live Matchday (Pulselive official live API, or Vega live scores fallback)
  const [liveApiState, setLiveApiState] = useState({ key: "", loading: false, data: null });
  const loadPulseliveLive = useCallback(() => {
    if (!isPulselive || !active?.squad?.teamId) return;
    const key = `${active.providerId}:${active.squad.teamId}:${active.squad.gameweek || ""}`;
    setLiveApiState((prev) => ({ key, loading: true, data: prev.key === key ? prev.data : null }));
    fetchFantasyLive({
      providerId: active.providerId,
      teamId: active.squad.teamId,
      gameweek: active.squad.gameweek || null,
    }).then((res) => {
      setLiveApiState({ key, loading: false, data: res.ok ? res : null });
    });
  }, [isPulselive, active?.providerId, active?.squad?.teamId, active?.squad?.gameweek]);

  useEffect(() => {
    if (isPulselive && mountedTabs.has("live")) {
      loadPulseliveLive();
    }
  }, [isPulselive, mountedTabs, loadPulseliveLive]);

  const liveFixtureIds = useMemo(() => {
    if (isPulselive || !mountedTabs.has("live") || !activeTeamIds.length) return [];
    const teamSet = new Set(activeTeamIds);
    return seasonFixtures
      .filter((fx) => {
        const h = fx.home_team?.id || fx.home?.id;
        const a = fx.away_team?.id || fx.away?.id;
        return (h && teamSet.has(h)) || (a && teamSet.has(a));
      })
      .slice(0, 20)
      .map((fx) => fx.id)
      .filter(Boolean);
  }, [isPulselive, mountedTabs, activeTeamIds, seasonFixtures]);
  const vegaLiveScores = useLiveScores(liveFixtureIds, !isPulselive && mountedTabs.has("live") && liveFixtureIds.length > 0);

  const liveMatchdayData = useMemo(() => {
    if (!active) return null;
    if (isPulselive) return liveApiState.data;
    return estimateLiveFantasyFromVega({
      providerId: active.providerId,
      squad: active.squad,
      fixtures: seasonFixtures,
      liveScores: vegaLiveScores,
    });
  }, [active, isPulselive, liveApiState.data, seasonFixtures, vegaLiveScores]);

  const squadPlayersByExt = useMemo(() => {
    const map = new Map();
    for (const p of active?.squad?.players || []) {
      if (p.externalId) map.set(String(p.externalId), p);
    }
    return map;
  }, [active]);

  // #3 Gameweek Planner & #7 Pre-Deadline Readiness
  const planner = useMemo(() => {
    if (!report) return null;
    return buildGameweekPlanner({
      providerId: active.providerId,
      squad: active.squad,
      evaluatedPlayers: report.players,
      fixtures: seasonFixtures,
      clubEloByTeamId,
      cohortRows,
      marketPlayers,
      now: clockNow,
    });
  }, [report, active, seasonFixtures, clubEloByTeamId, cohortRows, marketPlayers, clockNow]);

  const readiness = useMemo(
    () => (active ? computeDeadlineReadiness(active.squad, planner, { now: clockNow }) : null),
    [active, planner, clockNow],
  );

  // #4 Transfer Upgrade Candidates for the currently expanded player row
  const squadPlayerIds = useMemo(
    () => new Set((active?.squad?.players || []).map((p) => p.vegaPlayerId).filter(Boolean)),
    [active],
  );
  const outgoingPlayer = useMemo(
    () => (upgradeTargetId && report ? report.players.find((p) => p.playerId === upgradeTargetId) || null : null),
    [upgradeTargetId, report],
  );
  const upgradeCandidates = useMemo(() => {
    if (!outgoingPlayer || !active) return [];
    return findTransferUpgrades({
      outgoingPlayer,
      cohortRows,
      squadPlayerIds,
      providerId: active.providerId,
      fixtures: seasonFixtures,
      clubEloByTeamId,
      marketPlayers,
      now: clockNow,
    });
  }, [outgoingPlayer, active, cohortRows, squadPlayerIds, seasonFixtures, clubEloByTeamId, marketPlayers, clockNow]);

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
      if (filterLine === "all" && a.isBench !== b.isBench) return a.isBench ? 1 : -1;
      return (b.effectivePerMatch ?? b.perMatch ?? -Infinity) - (a.effectivePerMatch ?? a.perMatch ?? -Infinity);
    });
  }, [report, filterLine, sortBy]);

  if (!teams.length) {
    return (
      <>
        <div className="fc-root">
          <section className="fc-panel fantasy-club-empty">
            <Empty>{t("fantasyClub.empty")}</Empty>
            <Link prefetch={false} href="/compte#fantasy" className="fc-btn fc-btn--accent">
              {t("fantasyClub.connectCta")}
            </Link>
          </section>
        </div>
        <PageFeedback entityType="fantasy" entityName="Fantasy" fallbackPath="/clubs?clubsView=fantasy" />
      </>
    );
  }

  const { provider, ruleset, squad, summary, lines, mvp, duePlayer, rotationRisks } = report;
  const flag = countryFlag(provider.country);
  const hasOfficialPts = report.players.some((p) => p.officialPoints != null);
  const hasBench = report.players.some((p) => p.isBench);
  const maxLinePts = Math.max(1, ...lines.map((l) => l.avgPts || 0));
  const tableColCount = 5 + (hasOfficialPts ? 1 : 0) + ruleset.extraMetrics.length + (leagueIdForFixtures ? 1 : 0);

  const cdText = readiness?.countdown ? formatCountdownText(readiness.countdown, lang) : "";
  const stripTone =
    readiness?.flagCount > 0 && readiness?.countdown?.urgent
      ? "neg"
      : readiness?.flagCount > 0
        ? "warn"
        : "pos";
  const showPlannerCountdown =
    readiness?.countdown && !readiness.countdown.locked && readiness.countdown.totalHours <= 24;
  const isAnyLive = Boolean(liveMatchdayData?.isLive);

  const tabs = [
    { id: "squad", label: t("fantasyClub.tab.overview"), icon: Users },
    { id: "planner", label: t("fantasyClub.tab.planner"), icon: CalendarRange },
    { id: "live", label: t("fantasyClub.tab.live"), icon: Radio },
    { id: "history", label: t("fantasyClub.tab.history"), icon: TrendingUp },
    { id: "league", label: t("fantasyClub.tab.leagues"), icon: Trophy },
  ];

  const onTabKeyDown = (e, idx) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    e.preventDefault();
    const nextIdx = (idx + (e.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
    selectTab(tabs[nextIdx].id);
    tabRefs.current[nextIdx]?.focus();
  };

  return (
    <>
      <div className="fc-root fantasy-club-wrap">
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
                    setUpgradeTargetId("");
                  }}
                >
                  {fCode && (
                    <NationalFlag
                      code={fCode}
                      name={localizeCountry(item.provider.country, lang)}
                      className="fantasy-club-flag"
                    />
                  )}
                  <span>{item.provider.shortName}</span>
                  <small>{item.squad.teamName}</small>
                </button>
              );
            })}
          </div>
        )}

        {/* Hero Club Card + Integrated KPI Figures + Scoring Rules (matches .team-hero) */}
        <section className="fc-hero fantasy-club-hero">
          <div className="fantasy-club-hero-top">
            <div className="fantasy-club-identity">
              <span className="fantasy-club-emblem" aria-hidden="true">
                {flag ? (
                  <NationalFlag
                    code={flag}
                    name={localizeCountry(provider.country, lang)}
                    className="fantasy-club-emblem-flag"
                  />
                ) : (
                  <Trophy size={22} />
                )}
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
                  className="fc-btn fc-btn--accent"
                  onClick={handleRefreshLive}
                  disabled={refreshing}
                >
                  <RefreshCw size={14} strokeWidth={1.9} className={refreshing ? "account-spin" : undefined} aria-hidden="true" />
                  <span>{t("account.fantasy.refreshAction")}</span>
                </button>
              )}
              <Link prefetch={false} href="/compte#fantasy" className="fc-btn">
                <Settings2 size={14} strokeWidth={1.9} aria-hidden="true" />
                <span>{t("fantasyClub.manageAction")}</span>
              </Link>
              <Link prefetch={false} href={f.href("/joueurs/", { playersView: "lists" })} className="fc-btn">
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

          {/* 5-KPI Club Performance Figures integrated inside the Hero (.team-hero-figs language) */}
          <dl className="fc-hero-figs">
            <div className="fc-fig fc-fig--lead">
              <dt>{t(`fantasyClub.ruleset.${ruleset.id}.primaryKpi`)}</dt>
              <dd>
                <strong>{formatPrimaryScore(summary.teamPerf, ruleset)}</strong>
                {summary.teamPerf != null && <small>{ruleset.unit}</small>}
              </dd>
              <span className="fantasy-club-kpi-note">
                {t("fantasyClub.startersBasis", { count: report.startersCount || report.withStatsCount })}
              </span>
            </div>

            <div className="fc-fig">
              <dt>{t("fantasyClub.kpiExpected")}</dt>
              <dd>
                <strong>{formatPrimaryScore(summary.teamExpected, ruleset)}</strong>
                {summary.teamDelta != null && (
                  <span
                    className="fc-pill fc-pill--mono"
                    data-tone={summary.teamDelta >= 0 ? "pos" : "warn"}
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

            <div className="fc-fig">
              <dt>{t("fantasyClub.kpiGrade")}</dt>
              <dd>
                <strong>{summary.avgGrade10 != null ? number(summary.avgGrade10, 2) : "—"}</strong>
                {summary.avgGrade10 != null && <small>/10</small>}
              </dd>
              <span className="fantasy-club-kpi-note">{t("fantasyClub.kpiGradeHint")}</span>
            </div>

            <div className="fc-fig">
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

            <div className="fc-fig">
              <dt>{t("fantasyClub.kpiOutput")}</dt>
              <dd>
                <strong>
                  {summary.totalGoals}G · {summary.totalAssists}A
                </strong>
              </dd>
              <span className="fantasy-club-kpi-note">xG + xA : {number(summary.totalXgi, 1)}</span>
            </div>
          </dl>
        </section>

        {/* Feature #7 — Pre-Deadline Readiness Strip (always visible above tabs) */}
        {readiness && (
          <div className="fc-strip" data-tone={stripTone} role="status">
            <Timer size={16} aria-hidden="true" />
            {readiness.countdown ? (
              readiness.countdown.locked ? (
                <span className="fc-clock">{t("fantasyClub.deadline.locked")}</span>
              ) : (
                <span>
                  <span className="fc-muted">
                    {t("fantasyClub.deadline.nextLock", { gw: readiness.nextGameweek || "?", time: "" }).trim()}{" "}
                  </span>
                  <time className="fc-clock" dateTime={readiness.countdown.iso}>
                    {cdText}
                  </time>
                </span>
              )
            ) : (
              <span className="fc-muted">
                {provider.shortName}
                {squad.gameweek != null ? ` · ${t("account.fantasy.gameweekShort", { gw: squad.gameweek })}` : ""}
              </span>
            )}

            <i className="fc-sep" aria-hidden="true" />

            {readiness.flagCount > 0 ? (
              <button
                type="button"
                className="fc-pill"
                data-tone={stripTone}
                onClick={() => {
                  setFlagsOnly(true);
                  selectTab("planner");
                }}
              >
                <AlertTriangle size={12} aria-hidden="true" />
                <span>{t("fantasyClub.deadline.flags", { count: readiness.flagCount })}</span>
              </button>
            ) : (
              <span className="fc-pill" data-tone="pos">
                <CircleCheck size={12} aria-hidden="true" />
                <span>{t("fantasyClub.deadline.ready")}</span>
              </span>
            )}

            {readiness.topCaptain && (
              <>
                <i className="fc-sep" aria-hidden="true" />
                <button
                  type="button"
                  className="fc-btn fc-btn--sm"
                  onClick={() => {
                    setFlagsOnly(false);
                    selectTab("planner");
                  }}
                >
                  <Crown size={12} aria-hidden="true" />
                  <span>
                    {t("fantasyClub.deadline.captainPick", {
                      name: readiness.topCaptain.name.split(" ").slice(-1)[0],
                    })}
                    {readiness.topCaptain.captainProjected != null
                      ? ` · ${formatPrimaryScore(readiness.topCaptain.captainProjected, ruleset)}`
                      : ""}
                  </span>
                </button>
              </>
            )}

            <Link prefetch={false} href="/compte#notifications" className="fc-btn fc-btn--sm fc-end">
              <BellRing size={12} aria-hidden="true" />
              <span>{t("fantasyClub.deadline.alertsLink")}</span>
            </Link>
          </div>
        )}

        {/* Sticky 5-Tab Workspace Navigation */}
        <div className="fc-tabs" data-secondary-nav="" role="tablist" aria-label={t("fantasyClub.tabsAria")}>
          {tabs.map((tab, idx) => {
            const Icon = tab.icon;
            const selected = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                ref={(el) => {
                  tabRefs.current[idx] = el;
                }}
                type="button"
                role="tab"
                className="fc-tab"
                tabIndex={selected ? 0 : -1}
                aria-selected={selected}
                onClick={() => {
                  if (tab.id === "planner") setFlagsOnly(false);
                  selectTab(tab.id);
                }}
                onKeyDown={(e) => onTabKeyDown(e, idx)}
              >
                {tab.id === "live" && isAnyLive ? (
                  <span className="fc-dot" data-live="" aria-hidden="true" />
                ) : (
                  <Icon size={14} strokeWidth={1.9} aria-hidden="true" />
                )}
                <span>{tab.label}</span>
                {tab.id === "planner" && showPlannerCountdown && (
                  <span className="fc-pill fc-pill--mono" data-tone="warn">
                    {Math.max(1, Math.round(readiness.countdown.totalHours))}h
                  </span>
                )}
              </button>
            );
          })}
        </div>

        {/* PANE 1: Overview & Squad (+ Feature #4 Upgrade Finder) */}
        <div className="fc-pane" hidden={activeTab !== "squad"}>
          {statsRead.loading && !statsRead.value ? (
            <Skeleton kind="table" lines={8} label={t("fantasyClub.loading")} />
          ) : (
            <>
              {/* Line-by-line strength & Smart insights */}
              <div className="fantasy-club-insights">
                <section className="fc-panel fantasy-club-lines">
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
                </section>

                <section className="fc-panel fantasy-club-callouts">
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
                            ·{" "}
                            {t("fantasyClub.upsideCopy", {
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
                </section>
              </div>

              {/* Squad Performance Table + Inline Feature #4 Upgrade Finder */}
              <section className="fc-panel fantasy-club-table-card">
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

                <div className="fc-scroll">
                  <table className="fc-table fantasy-club-table">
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
                        {leagueIdForFixtures && (
                          <th scope="col" aria-label={t("fantasyClub.upgrade.action")} />
                        )}
                      </tr>
                    </thead>
                    <tbody>
                      {visiblePlayers.map((p, idx) => {
                        const rowKey = p.playerId || `${p.name}-${idx}`;
                        const isUpgradeOpen = Boolean(p.playerId && upgradeTargetId === p.playerId);
                        return (
                          <React.Fragment key={rowKey}>
                            <tr
                              data-bench={p.isBench ? "true" : undefined}
                              data-captain={p.isCaptain ? "true" : undefined}
                              data-open={isUpgradeOpen ? "" : undefined}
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
                                        {p.position ? t(`positions.${p.position === "F" ? "A" : p.position}`) : "—"} · {p.clubName || "—"}
                                        {p.matches > 0 ? ` · ${p.matches}M (${Math.round(p.avgMinutes)}′)` : ""}
                                        {p.lowMinutesRisk ? " ⚠" : ""}
                                      </span>
                                    </span>
                                  </Link>
                                ) : (
                                  <span className="player-copy">
                                    <strong className="player-name">{p.name}</strong>
                                    <span className="player-meta">
                                      {p.position} · {p.clubName || "—"}
                                    </span>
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
                                      {p.price != null && (
                                        <small className="fantasy-club-price"> · {number(p.price, 1)}</small>
                                      )}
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
                              {leagueIdForFixtures && (
                                <td className="is-num">
                                  {p.playerId && (
                                    <button
                                      type="button"
                                      className="fc-btn fc-btn--sm fc-reveal"
                                      aria-expanded={isUpgradeOpen}
                                      onClick={() =>
                                        setUpgradeTargetId((cur) => (cur === p.playerId ? "" : p.playerId))
                                      }
                                    >
                                      <ArrowLeftRight size={12} aria-hidden="true" />
                                      <span className="fc-hide-sm">{t("fantasyClub.upgrade.action")}</span>
                                    </button>
                                  )}
                                </td>
                              )}
                            </tr>

                            {isUpgradeOpen && (
                              <FantasyUpgradeDrawer
                                outgoing={p}
                                upgrades={upgradeCandidates}
                                loading={cohortRead.loading && !cohortRows.length}
                                ruleset={ruleset}
                                colSpan={tableColCount}
                                href={f.href}
                                onClose={() => setUpgradeTargetId("")}
                                t={t}
                              />
                            )}
                          </React.Fragment>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </section>
            </>
          )}
        </div>

        {/* PANE 2: Feature #3 Gameweek Planner (Elo FDR + Captain Advisor + Differentials) */}
        {mountedTabs.has("planner") && (
          <div hidden={activeTab !== "planner"}>
            <FantasyPlannerPane
              planner={planner}
              ruleset={ruleset}
              flagsOnly={flagsOnly}
              onToggleFlagsOnly={setFlagsOnly}
              href={f.href}
              t={t}
            />
          </div>
        )}

        {/* PANE 3: Feature #5 Live Matchday Fantasy Points */}
        {mountedTabs.has("live") && (
          <div hidden={activeTab !== "live"}>
            <FantasyLivePane
              liveData={liveMatchdayData}
              loading={isPulselive ? liveApiState.loading : false}
              onRefresh={isPulselive ? loadPulseliveLive : null}
              squadPlayersByExt={squadPlayersByExt}
              href={f.href}
              t={t}
            />
          </div>
        )}

        {/* PANE 4: Feature #2 Season Rank Curve & Bench Regret */}
        {mountedTabs.has("history") && (
          <div hidden={activeTab !== "history"}>
            <FantasyHistoryPane
              summary={historySummary}
              loading={historyState.loading}
              isPulselive={isPulselive}
              t={t}
            />
          </div>
        )}

        {/* PANE 5: Feature #1 Mini-Leagues & Rival Spy */}
        {mountedTabs.has("league") && (
          <div hidden={activeTab !== "league"}>
            <FantasyLeaguePane
              provider={provider}
              squad={squad}
              rowsById={rowsById}
              season={f.season}
              onRefresh={handleRefreshLive}
              refreshing={refreshing}
              href={f.href}
              t={t}
            />
          </div>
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
