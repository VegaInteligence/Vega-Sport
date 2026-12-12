"use client";
import "../players-pills.css";
import { Skeleton } from "../components/UI.jsx";
import { useSearchParams } from "next/navigation";
import { useStaticQuery } from "../hooks/useStaticRender.js";
import React, {
  lazy,
  Suspense,
  useState,
  useMemo,
  useDeferredValue,
  useCallback,
  useEffect,
} from "react";
import Layout from "../components/Layout.jsx";
import {
  FootballContext,
  FootballDataContext,
  FootballFilterContext,
  useFootball,
  useFootballData,
  useFootballFilters,
} from "../hooks/FootballContext.jsx";
const LazyProfile = lazy(
  () => import("../components/PlayerSeasonProfile.jsx"),
);
import PlayerWorkspace from "../components/PlayerWorkspace.jsx";
import PlayersSkeleton from "../components/PlayersSkeleton.jsx";
const PlayerMatchesPage = lazy(() => import("./PlayerMatchesPage.jsx"));
import { ResearchComparisonTray } from "../components/ResearchUI.jsx";
import PageFeedback from "../components/PageFeedback.jsx";
import useCompactRead from "../hooks/useCompactRead.js";
import useFantasySquads from "../hooks/useFantasySquads.js";
import {
  cohortGroupParams,
  compactGeneration,
  compactQuery,
  playerReadParams,
} from "../services/compact-reads.js";
import {
  aggregateSeason,
  aggregateSeasonPlayers,
  finishedAppearances,
  MIN_SEASON_MINUTES,
} from "../services/season-player.js";
import {
  PLAYER_RANKINGS,
  playerDirectoryRanking,
  playerDirectoryView,
  rankSeasonPlayers,
} from "../services/player-leaderboard.js";
import {
  filterPlayerAverages,
  playerAverage,
  playerDirectoryScope,
  searchPlayerAverages,
  sortPlayerAverages,
} from "../services/player-directory.js";
import { EMPTY_ADVANCED } from "../services/advanced-filters.js";
import usePreselect from "../hooks/usePreselect.js";
import { playersLeague } from "../services/preference-effects.js";
import { PUBLICATION_UNAVAILABLE } from "../services/publication-change.js";
import { useI18n } from "../i18n/I18nProvider.jsx";

const OTHER_PROFILE_VIEWS = [
  "stats",
  "advanced",
  "games",
  "similar",
  "compare",
  "evolution",
  "physical",
  "projection",
  "matches",
];

// The pages of the directory's cohort read at once, after the first.
const DIRECTORY_COHORT_PAGES = 4;

function DeferredProfile(props) {
  const { t } = useI18n();
  return (
    <Suspense fallback={<Skeleton data-page-loading="" label={t("players.loadingProfile")} lines={2} />}>
      <LazyProfile {...props} />
    </Suspense>
  );
}

export default function PlayersPage({ Profile = DeferredProfile }) {
  const { t } = useI18n();
  const params = useStaticQuery(useSearchParams());
  const profileView = params.get("playerView") || "overview";
  const directoryView = playerDirectoryView(params.get("playersView"));
  const f = useFootball(),
    fData = useFootballData(),
    fFilters = useFootballFilters(),
    [manualSort, setManualSort] = useState(null),
    [fantasyOnly, setFantasyOnly] = useState(false),
    fantasy = useFantasySquads() || {},
    activeFantasyFilter = Boolean(fantasyOnly && fantasy.hasFantasyPlayers),
    [directoryPage, setDirectoryPage] = useState({ key: "", page: 1 }),
    [directoryFence, setDirectoryFence] = useState({ key: "", version: "" }),
    [comparisonIntent, setComparisonIntent] = useState(""),
    [cohortHints, setCohortHints] = useState({
      key: "",
      minTotalMinutes: MIN_SEASON_MINUTES,
      teams: null,
      waitingLevel: false,
    });
  const updateCohortHints = useCallback((next) => {
    setCohortHints((prev) => {
      const sameTeams =
        prev.teams === next.teams ||
        (Array.isArray(prev.teams) &&
          Array.isArray(next.teams) &&
          prev.teams.length === next.teams.length &&
          prev.teams.every((t, i) => t === next.teams[i]));
      if (
        prev.key === next.key &&
        prev.minTotalMinutes === next.minTotalMinutes &&
        prev.waitingLevel === next.waitingLevel &&
        sameTeams
      )
        return prev;
      return next;
    });
  }, []);
  const id = params.get("id") || f.entityId || null;
  // Effect 10: the league filter starts on the followed league when exactly one is followed.
  usePreselect("players", {
    ready: Boolean(f.preferencesReady && !id && f.competitions?.length),
    candidate: playersLeague(f.preferences?.favoriteLeagueIds),
    inUrl: Boolean(params.get("league") || params.get("leagues")),
    options: new Set((f.competitions || []).map((c) => c.id)),
    current: f.filters.league,
    apply: (league) => f.setFilters((v) => ({ ...v, league, leagues: [], match: "all" })),
  });
  const deferredFilters = useDeferredValue(f.filters);
  const filters = useMemo(
    () =>
      id
        ? {
            ...deferredFilters,
            minutes: 0,
            advanced: {
              ...EMPTY_ADVANCED,
              from: deferredFilters.advanced.from,
              to: deferredFilters.advanced.to,
            },
          }
        : deferredFilters,
    [id, deferredFilters],
  );
  const overview = Boolean(id && !OTHER_PROFILE_VIEWS.includes(profileView));
  // « Remplaçant » reads the directory's first page in Performances' order (its default
  // reference is the first player there).
  const ranking = playerDirectoryRanking(
    f.filters,
    !id && ["table", "replace"].includes(directoryView),
    f.compactMode,
  );
  const defaultSort = useMemo(
    () => ({ key: f.compactMode ? "score" : "grade", direction: "desc" }),
    [f.compactMode],
  );
  const sort = PLAYER_RANKINGS[ranking]?.sort || manualSort || defaultSort;
  const setSort = (next) => {
    setManualSort(next);
    if (ranking) f.setFilters((current) => ({ ...current, ranking: "all" }));
  };
  const mode = f.filters.basis;
  const setMode = (basis) => f.setFilters((v) => ({ ...v, basis }));
  // « Remplaçant » without a reference in the URL starts from the directory's first player: the
  // same first page Performances reads (cached when the visitor comes from it).
  const directoryRead =
    !id &&
    (directoryView === "table" ||
      (directoryView === "replace" && !params.get("replace")));
  const queryKey = compactQuery({
      ...playerReadParams(f, { sort, ranking }),
      page: undefined,
      generation: undefined,
    }),
    requestedPage = directoryPage.key === queryKey ? directoryPage.page : 1,
    activeFence =
      requestedPage > 1 && directoryFence.key === queryKey
        ? directoryFence.version
        : "",
    baseDirectoryParams = playerReadParams(f, { sort, ranking, page: requestedPage }),
    directoryParams =
      !baseDirectoryParams.generation && activeFence
        ? { ...baseDirectoryParams, v: activeFence }
        : baseDirectoryParams,
    directory = useCompactRead(
      "players",
      directoryParams,
      {
        enabled: f.compactMode && directoryRead && !activeFantasyFilter,
        refreshManifest: f.refreshManifest,
        clock: directoryParams.generation ? "" : compactGeneration(f.manifest),
      },
    ),
    fantasyDirectoryParams = useMemo(() => {
      const leagueIds = fantasy.leagueIds || [];
      const teamIds = fantasy.teamIds || [];
      const publishedLeagues = new Set(
        f.manifest?.seasons
          ?.find((s) => s.id === f.season)
          ?.chunks?.map((c) => c.leagueId) || [],
      );
      const scopedLeagues = leagueIds.filter(
        (lid) => !publishedLeagues.size || publishedLeagues.has(lid),
      );
      if (
        fantasy.hasSingleLeagueLive &&
        scopedLeagues.length > 0 &&
        scopedLeagues.length === leagueIds.length
      ) {
        return {
          season: f.season,
          leagues: scopedLeagues.join(","),
          teams: teamIds.slice(0, 60).join(","),
          whole: 1,
          minutes: 0,
          basis: mode,
          sort: sort?.key || "score",
          direction: sort?.direction || "desc",
          page: 1,
          limit: 100,
        };
      }
      if (teamIds.length > 0) {
        return {
          season: f.season,
          leagues: "all",
          teams: teamIds.slice(0, 60).join(","),
          whole: 1,
          detail: "profile",
          minutes: 0,
          page: 1,
          limit: 100,
        };
      }
      return {
        season: f.season,
        leagues: scopedLeagues.length
          ? scopedLeagues.join(",")
          : baseDirectoryParams.leagues,
        whole: 1,
        detail: "profile",
        minutes: 0,
        page: 1,
        limit: 100,
      };
    }, [
      f.manifest,
      f.season,
      fantasy.hasSingleLeagueLive,
      fantasy.leagueIds,
      fantasy.teamIds,
      mode,
      sort?.key,
      sort?.direction,
      baseDirectoryParams.leagues,
    ]),
    fantasyDirectory = useCompactRead(
      "players",
      fantasyDirectoryParams,
      {
        enabled: f.compactMode && directoryRead && activeFantasyFilter,
        refreshManifest: f.refreshManifest,
        clock: compactGeneration(f.manifest),
      },
    );
  useEffect(() => {
    const version = directory.value?.meta?.version;
    if (requestedPage === 1 && !baseDirectoryParams.generation && version) {
      setDirectoryFence((prev) =>
        prev.key === queryKey && prev.version === version
          ? prev
          : { key: queryKey, version },
      );
    }
  }, [requestedPage, baseDirectoryParams.generation, directory.value?.meta?.version, queryKey]);
  useEffect(() => {
    if (
      requestedPage > 1 &&
      activeFence &&
      (directory.error === PUBLICATION_UNAVAILABLE ||
        directory.refreshError === PUBLICATION_UNAVAILABLE)
    ) {
      setDirectoryFence({ key: "", version: "" });
      setDirectoryPage({ key: queryKey, page: 1 });
    }
  }, [requestedPage, activeFence, directory.error, directory.refreshError, queryKey]);
  const matchIndex = useMemo(
    () => new Map(f.data.matches.map((match) => [match.id, match])),
    [f.data.matches],
  );
  const contextRows = useMemo(
    () =>
      playerDirectoryScope(f.data.appearances, f.season, filters, matchIndex),
    [
      f.data.appearances,
      f.season,
      matchIndex,
      filters.league,
      filters.match,
      filters.advanced.role,
      filters.advanced.venue,
      filters.advanced.result,
      filters.advanced.from,
      filters.advanced.to,
      filters.leagues,
    ],
  );
  // The summaries count finished matches only; the match log (playerRows) keeps every
  // observation (VI-23 stage 5, FAILURE_MODES §14.2).
  const summaryRows = useMemo(
    () => finishedAppearances(f.data, contextRows),
    [f.data, contextRows],
  );
  const subject = useMemo(
    () => (id ? aggregateSeason(summaryRows, id) : null),
    [summaryRows, id],
  );
  const radarLeagues = subject?.rows.every(
    ({ leagueId }) =>
      leagueId && (!f.compactMode || /^l_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(leagueId)),
  )
    ? subject.leagueIds
    : undefined;
  // Overview, Stats avancées and similar profiles rank against one cohort:
  // the whole position group in the selected competitions.
  const localProfiles = useMemo(
    () => aggregateSeasonPlayers(summaryRows),
    [summaryRows],
  );
  const radarGroup = cohortGroupParams(
    f.manifest,
    subject?.minutes >= MIN_SEASON_MINUTES ? subject.role?.group : undefined,
  );
  const radarEligible = Boolean(
    Object.keys(radarGroup).length && radarLeagues?.length,
  );
  const supportsCohortFilters =
    Boolean(id) && f.manifest?.capabilities?.playerCohortFilters === true;
  const cohortParams = playerReadParams(id ? { ...f, filters } : f, {
    cohort: true,
    limit: 100,
    ...(supportsCohortFilters
      ? {
          minTotalMinutes: cohortHints.minTotalMinutes,
          teams: cohortHints.teams,
        }
      : {}),
  });
  const subjectGroup = subject?.role?.group;
  if (overview) {
    Object.assign(cohortParams, radarGroup);
  } else if (id) {
    // Always scope player detail cohorts (including Comparaison) to the actor's
    // position group: PlayerScoutCompare only ranks peers in cohorts.groups.get(group).
    Object.assign(
      cohortParams,
      cohortGroupParams(f.manifest, subjectGroup),
    );
  }
  // Key intent on player + scope + group (independent of minTotalMinutes/teams narrowing)
  // so toggling "niveau comparable" or lowering minMinutes immediately refetches cleanly.
  const comparisonKey = `${id || "directory"}:${f.season}:${cohortParams.leagues}:${cohortParams.group || cohortParams.pos || ""}`;
  const requestComparisons = useCallback(
    () => setComparisonIntent(comparisonKey),
    [comparisonKey],
  );
  const expectedHintsKey = `${id || ""}:${f.season}:${overview ? "overview" : profileView}`;
  const waitingForLevelTeams =
    supportsCohortFilters &&
    (cohortHints.key !== expectedHintsKey || cohortHints.waitingLevel);
  const needsCohort =
    f.compactMode &&
    !waitingForLevelTeams &&
    (id
      ? Boolean(subjectGroup) &&
        ([
          "similar",
          "compare",
          "advanced",
          "evolution",
          "games",
          "physical",
          "projection",
        ].includes(profileView) ||
          (((overview && radarEligible) || profileView === "stats") &&
            comparisonIntent === comparisonKey))
      : false);
  // Tabs built on the cohort; elsewhere it only feeds the rail's Vega index.
  const cohortTab = ["similar", "compare", "advanced", "stats"].includes(
    profileView,
  );
  const cohort = useCompactRead("players", cohortParams, {
    enabled: needsCohort,
    allPages: true,
    // Profile cohorts (and the all-positions comparison) read a bounded
    // pair of pages at a time. The directory's cohort is every player of the
    // selection: its pages are read four at a time.
    parallelPages: id ? true : DIRECTORY_COHORT_PAGES,
    refreshManifest: f.refreshManifest,
    // A cohort that names no publication is asked again at each new one: the API
    // answers that it is unchanged, or gives the new one.
    clock: cohortParams.generation ? "" : compactGeneration(f.manifest),
  });
  const profiles = useMemo(
    () =>
      f.compactMode
        ? cohort.value?.data.players.map((row) => row.profile) || []
        : localProfiles,
    [f.compactMode, cohort.value, localProfiles],
  );
  // Each profile's averages on the basis, its paired finishing gap and its totals
  // (player-directory.js playerAverage).
  const averages = useMemo(
    () => profiles.map((profile) => playerAverage(profile, mode)),
    [profiles, mode],
  );
  const eligible = useMemo(
    () => filterPlayerAverages(averages, filters),
    [averages, filters.minutes, filters.advanced],
  );
  const directoryRows = useMemo(() => {
    if (f.compactMode && directoryRead && activeFantasyFilter) {
      const raw = fantasyDirectory.value?.data.players || [];
      const rows =
        fantasyDirectoryParams.detail === "profile"
          ? raw
              .filter((row) => fantasy.playerIds.has(row.id || row.playerId))
              .map((row) => playerAverage(row.profile, mode))
          : raw
              .filter((row) => fantasy.playerIds.has(row.playerId || row.id))
              .map((row) => ({
                ...row,
                score: row.power?.score ?? null,
              }));
      const searched = searchPlayerAverages(rows, filters.query);
      return ranking
        ? rankSeasonPlayers(searched, ranking)
        : sortPlayerAverages(searched, sort);
    }
    if (f.compactMode && directoryRead) {
      return (directory.value?.data.players || []).map((row) => ({
        ...row,
        score: row.power?.score ?? null,
      }));
    }
    const base = activeFantasyFilter
      ? eligible.filter((row) => fantasy.playerIds.has(row.playerId))
      : eligible;
    return ranking
      ? rankSeasonPlayers(searchPlayerAverages(base, filters.query), ranking)
      : sortPlayerAverages(searchPlayerAverages(base, filters.query), sort);
  }, [
    eligible,
    filters.query,
    sort,
    ranking,
    mode,
    f.compactMode,
    directoryRead,
    directory.value,
    activeFantasyFilter,
    fantasyDirectory.value,
    fantasyDirectoryParams.detail,
    fantasy.playerIds,
  ]);
  const playerRows = useMemo(() => {
    if (!id) return [];
    return contextRows.filter((row) => row.playerId === id);
  }, [id, contextRows]);
  const mergedTeams = useMemo(() => {
    if (!f.compactMode) return null;
    return [
      ...new Map(
        [
          ...(fData.data.teams || []),
          ...(directory.value?.data.teams || []),
          ...(fantasyDirectory.value?.data.teams || []),
          ...(cohort.value?.data.teams || []),
        ].map((team) => [team.id, team]),
      ).values(),
    ];
  }, [f.compactMode, fData.data.teams, directory.value, fantasyDirectory.value, cohort.value]);
  const displayDataContext = useMemo(
    () =>
      mergedTeams
        ? Object.assign(Object.create(fData), {
            data: { ...fData.data, teams: mergedTeams },
          })
        : fData,
    [fData, mergedTeams],
  );
  const displayFilterContext = useMemo(
    () => (id ? Object.assign(Object.create(fFilters), { filters }) : fFilters),
    [fFilters, id, filters],
  );
  const displayContext = useMemo(() => {
    const profileFilters = id ? { filters } : {};
    if (!mergedTeams)
      return id ? Object.assign(Object.create(f), profileFilters) : f;
    return Object.assign(Object.create(f), {
      ...profileFilters,
      data: { ...f.data, teams: mergedTeams },
    });
  }, [f, id, filters, mergedTeams]);
  // Preserve old profile links while the dedicated route owns new match lists.
  if (id && profileView === "matches")
    return (
      <Suspense fallback={<PlayersSkeleton player />}>
        <PlayerMatchesPage currentRows={aggregateSeason(playerRows, id).rows} />
      </Suspense>
    );
  return (
    <FootballDataContext.Provider value={displayDataContext}>
      <FootballFilterContext.Provider value={displayFilterContext}>
        <FootballContext.Provider value={displayContext}>
      <Layout
        path="/joueurs/"
        title={t("nav.players")}
        filters={!id}
        hideHeading={Boolean(id)}
        filterKind="players"
        className={id ? "players-page player-page" : "players-page"}
        loader={<PlayersSkeleton player={Boolean(id)} />}
        performanceComparison={Boolean(id)}
      >
        {id && !overview && cohortTab && needsCohort && cohort.loading && (
          <Skeleton label={t("players.loadingComparisons")} lines={2} />
        )}
        {id && !overview && cohortTab && needsCohort && cohort.error && (
          <p role="alert" className="notice notice-warning">
            {t("players.comparisonsUnavailable")} {cohort.error}{" "}
            <button onClick={cohort.retry}>{t("errors.retry")}</button>
          </p>
        )}
        {id && (
          <Profile
            id={id}
            backHref={f.href("/joueurs/", { id: "", q: "" })}
            rows={playerRows}
            summaryProfile={subject}
            scopeRows={summaryRows}
            profiles={profiles}
            comparisonsReady={
              !f.compactMode ||
              (overview && !radarEligible) ||
              Boolean(cohort.value)
            }
            onNeedComparisons={requestComparisons}
            onCohortHints={updateCohortHints}
            radarComparison={
              overview && f.compactMode && radarEligible ? cohort : null
            }
          />
        )}
        {!id && (
          <PlayerWorkspace
            profiles={profiles}
            rows={directoryRows}
            players={averages}
            sort={sort}
            onSort={setSort}
            ranking={ranking}
            onRanking={(value) =>
              f.setFilters((current) => ({
                ...current,
                ranking: value || "all",
                basis: value && value !== "grade" ? "total" : current.basis,
              }))
            }
            mode={mode}
            onMode={setMode}
            fantasyOnly={activeFantasyFilter}
            onFantasyOnly={setFantasyOnly}
            pagination={
              f.compactMode && !activeFantasyFilter
                ? directory.value?.pagination
                : undefined
            }
            onPage={
              f.compactMode && !activeFantasyFilter
                ? (value) => setDirectoryPage({ key: queryKey, page: value })
                : undefined
            }
            resource={
              f.compactMode
                ? directoryView === "table"
                  ? activeFantasyFilter
                    ? fantasyDirectory
                    : directory
                  : null
                : null
            }
          />
        )}
        {id && (
          <PageFeedback
            entityType="player"
            entityName={subject?.name || playerRows[0]?.name || ""}
            entityId={id}
            fallbackPath="/joueurs"
          />
        )}
        <ResearchComparisonTray performanceComparison={Boolean(id)} />
      </Layout>
        </FootballContext.Provider>
      </FootballFilterContext.Provider>
    </FootballDataContext.Provider>
  );
}
