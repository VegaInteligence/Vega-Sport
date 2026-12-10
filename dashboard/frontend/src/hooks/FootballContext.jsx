"use client";
import { usePathname, useSearchParams } from "next/navigation";
import { useStaticQuery } from "./useStaticRender.js";
import React, {
  createContext,
  useCallback,
  useContext,
  useDeferredValue,
  useMemo,
  useRef,
  useState,
  useEffect,
} from "react";
import {
  filterAppearances,
  filterMatches,
  csvString,
  normalizeText,
  per90,
  seasonLabel,
} from "../model.js";
import {
  json,
  useResource,
  download,
  primeResource,
  cachedResource,
} from "../services/resources.js";
import { expandManifest } from "../services/manifest-shape.js";
import {
  filterSeasonPlayerScope,
  finishedReadAppearances,
} from "../services/season-player.js";
import {
  playerDirectoryRanking,
  playerDirectoryView,
  playerLeagueIds,
  playerRankingKey,
} from "../services/player-leaderboard.js";
import {
  advancedKey,
  advancedQuery,
  advancedTest,
  EMPTY_ADVANCED,
  parseAdvanced,
} from "../services/advanced-filters.js";
import { FootballDataClient } from "../services/football-client.js";
import { matchResourceKey } from "../services/match-resources.js";
import {
  pagedMatchList,
  seasonVersion,
  selectSeasonSnapshot,
} from "../services/season-version.js";
import usePublishedDataRefresh from "./usePublishedDataRefresh.js";
import { createBrowserStateStore, useBrowserState } from "../services/browser-state.js";
import {
  compactGeneration,
  compactCatalogue,
  compactScope,
  directoryScopeIds,
  mergeActorPages,
  readCompact,
  readCompactPages,
  playerReadParams,
  supportsCompactRead,
} from "../services/compact-reads.js";
import { t as translateActive } from "../i18n/engine.js";
import { enrichSeasonCompetitions } from "../services/competition-identity.js";
import { actorReadKey, actorReadParams } from "../services/actor-reads.js";
import {
  holdExplicitPublication,
  onPublicationChanged,
} from "../services/publication-change.js";

function clubDataTeam(params, { playerOpen = false, comparing = false } = {}) {
  if (playerOpen || comparing || ["style", "compare"].includes(params.get("clubView"))) return null;
  const id = params.get("id");
  return /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id || "") ? id : null;
}
import { AsyncState, Skeleton } from "../components/UI.jsx";
import LoadingPage from "../components/LoadingPage.jsx";
import {
  europeFocusIds,
  inEuropeFocus,
  PREFERENCES_KEY,
} from "../../../shared/competition-scope.js";
export const FootballContext = createContext(null);
export const FootballDataContext = createContext(null);
export const FootballFilterContext = createContext(null);
export const FootballUIContext = createContext(null);
const loadedScopes = new Set();
const PAGE_SEASONS_KEY = "statarena:page-seasons:v1";
const EMPTY_PREFERENCES = {
  focus: "europe",
  defaultSeason: "",
  favoriteLeagueIds: [],
  onboardingComplete: false,
  homeCountry: "",
  // Carried for the account (user-preferences.js), not applied yet: home-priority.js keeps HOME_PRIORITY.
  homePriority: "",
};
const EMPTY_PAGE_SEASONS = {};
const preferenceStore = createBrowserStateStore({
  key: PREFERENCES_KEY,
  storage: "localStorage",
  fallback: EMPTY_PREFERENCES,
  preserveRequestFallback: true,
  normalize: (saved) => {
    if (saved === null) throw Error("Invalid preferences");
    return {
      focus: saved.focus === "all" ? "all" : "europe",
      defaultSeason: typeof saved.defaultSeason === "string" ? saved.defaultSeason : "",
      favoriteLeagueIds: Array.isArray(saved.favoriteLeagueIds)
        ? [...new Set(saved.favoriteLeagueIds.filter((id) => typeof id === "string"))]
        : [],
      onboardingComplete: saved.onboardingComplete === true,
      // The visitor's country (VI-48): as normalizeHomeState keeps it for the home cookie.
      homeCountry:
        typeof saved.homeCountry === "string" && /^(?:[A-Z]{3}|none)$/.test(saved.homeCountry)
          ? saved.homeCountry
          : "",
      homePriority: ["location", "importance"].includes(saved.homePriority) ? saved.homePriority : "",
    };
  },
});
const pageSeasonStore = createBrowserStateStore({
  key: PAGE_SEASONS_KEY,
  storage: "sessionStorage",
  fallback: EMPTY_PAGE_SEASONS,
  preserveRequestFallback: true,
  normalize: (saved) => {
    if (!saved || typeof saved !== "object" || Array.isArray(saved))
      throw Error("Invalid page seasons");
    return Object.fromEntries(Object.entries(saved).filter(
      ([path, value]) => path.startsWith("/") && typeof value === "string",
    ));
  },
});
import { publicPathname, routeEntitySegment, routeHomeSegment } from "../services/route-data.js";
const seasonPage = (path) => publicPathname(path);
const metricBasis = (value) =>
  value === "per90" || value === "total" ? value : "perMatch";
const FILTER_QUERY_KEYS = ["q", "league", "minutes", "basis", "ranking", "leagues"];
const ADVANCED_QUERY_KEYS = ["pos", "role", "venue", "result", "gmin", "smin", "from", "to", "stats"];
const Context = FootballContext;
export const useFootball = () => useContext(Context);
export const useFootballData = () => useContext(FootballDataContext) || useContext(Context);
export const useFootballFilters = () => useContext(FootballFilterContext) || useContext(Context);
export const useFootballUI = () => useContext(FootballUIContext) || useContext(Context);
export function FootballProvider({
  children,
  loadData = true,
  initialState,
  passthroughWhileBootstrapping = false,
}) {
  // On a static page, the query its HTML was made with while it hydrates (none; the id alone on a competition's
  // or a nation's own page), then the real one (GH #439).
  const initial = useStaticQuery(useSearchParams());
  const rawPathname = usePathname();
  const pathname = publicPathname(rawPathname);
  const entitySeg = routeEntitySegment(rawPathname);
  const homeSeg = routeHomeSegment(rawPathname);
  const urlId = initial.get("id") || entitySeg?.id || null;
  const currentPage = seasonPage(pathname);
  const playerDirectory = currentPage === "/joueurs" && !urlId;
  const [matchFilter, setMatchFilter] = useState("all");
  const [allowOuterManifest, setAllowOuterManifest] = useState(!passthroughWhileBootstrapping);
  useEffect(() => {
    if (!allowOuterManifest) setAllowOuterManifest(true);
  }, [allowOuterManifest]);
  const [preferences, setPreferences, preferencesLoaded] = useBrowserState(
    preferenceStore, initialState?.preferences || EMPTY_PREFERENCES,
  );
  const serverPageSeasons = useMemo(
    () =>
      initialState?.season
        ? { [initialState.page || "/"]: initialState.season }
        : EMPTY_PAGE_SEASONS,
    [initialState?.page, initialState?.season],
  );
  const [pageSeasons, setPageSeasons, pageSeasonsLoaded] = useBrowserState(
    pageSeasonStore, serverPageSeasons,
  );
  const preferencesReady = preferencesLoaded && pageSeasonsLoaded;
  const requestedFocus = initial.get("focus") || homeSeg?.focus || null;
  const defaultPlayerScope =
    playerDirectory && !initial.get("league") && !initial.get("leagues");
  const focus =
    requestedFocus === "europe" || requestedFocus === "all"
      ? requestedFocus
      : defaultPlayerScope
        ? "europe"
        : preferences.focus;
  const savePreferences = useCallback(
    (values) => {
      setPreferences((previous) => ({ ...previous, ...values }));
    },
    [setPreferences],
  );
  const season = initial.get("season") || entitySeg?.season || homeSeg?.season || "";
  // Playing time and advanced filters belong to the players page: they stay
  // in the URL across pages but only narrow the data there.
  const playerScope = pathname.startsWith("/joueurs"),
    // The home page has no list filter: the navbar search navigates instead.
    homeScope = pathname === "/" || pathname === "";
  // Isolate filter-relevant URL keys so local view/tab params (playerView, clubView, view, tab,
  // forme, day, performanceCompetition, performanceSeason, etc.) never rebuild urlFilters,
  // while keeping ADVANCED_QUERY_KEYS preserved in urlFilters so href() carries them across routes.
  const filterSearchKey = useMemo(() => {
    const out = new URLSearchParams();
    for (const key of [...FILTER_QUERY_KEYS, ...ADVANCED_QUERY_KEYS]) {
      const value = initial.get(key);
      if (value != null) out.set(key, value);
    }
    return out.toString();
  }, [initial]);
  const urlFilters = useMemo(() => {
    const scopedParams = new URLSearchParams(filterSearchKey);
    return {
      query: scopedParams.get("q") || "",
      league: scopedParams.get("league") || "all",
      minutes: Number(scopedParams.get("minutes") || 1),
      basis: metricBasis(scopedParams.get("basis")),
      ranking: playerRankingKey(scopedParams.get("ranking")),
      leagues: playerLeagueIds(scopedParams.get("leagues")),
      match: matchFilter,
      advanced: parseAdvanced(scopedParams),
    };
  }, [filterSearchKey, matchFilter]);
  const filters = useMemo(() => {
    const scoped = playerScope
      ? urlFilters
      : { ...urlFilters, minutes: 1, advanced: EMPTY_ADVANCED };
    return homeScope && scoped.query ? { ...scoped, query: "" } : scoped;
  }, [urlFilters, playerScope, homeScope]);
  function updateQuery(values) {
    const url = new URL(window.location.href);
    for (const [key, value] of Object.entries(values)) {
      if (value === "" || value == null) url.searchParams.delete(key);
      else url.searchParams.set(key, String(value));
    }
    // The hash stays: an anchor followed to this page (/compte#preferences) still has to land.
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  }
  function setFilters(action) {
    // History updates are synchronous; Next's search-parameter render may follow
    // a frame later. Apply quick successive edits to the latest URL scope.
    const current = new URLSearchParams(window.location.search);
    const latest = {
      ...filters,
      query: current.get("q") || "",
      league: current.get("league") || "all",
      minutes: Number(current.get("minutes") ?? 1),
      basis: metricBasis(current.get("basis")),
      ranking: playerRankingKey(current.get("ranking")),
      leagues: playerLeagueIds(current.get("leagues")),
      advanced: parseAdvanced(current),
    };
    const next = typeof action === "function" ? action(latest) : action;
    setMatchFilter(next.match || "all");
    updateQuery({
      q: next.query,
      league: next.league === "all" ? "" : next.league,
      minutes: next.minutes === 1 ? "" : next.minutes,
      basis: metricBasis(next.basis) === "perMatch" ? "" : next.basis,
      ranking: playerRankingKey(next.ranking),
      leagues: Array.isArray(next.leagues) ? next.leagues.join(",") : "",
      ...advancedQuery(next.advanced || EMPTY_ADVANCED),
    });
  }
  const [selectedPerformances, setSelectedPerformances] = useState([]),
    [player, setPlayer] = useState(null),
    [comparing, setComparing] = useState(false),
    [notice, setNotice] = useState("");
  const currentManifest = useResource(
    "manifest",
    ({ signal } = {}) => json("/api/dashboard/manifest", { signal }),
    allowOuterManifest,
  );
  const requestedVersion = initial.get("v");
  const pinnedManifest = useResource(
    `manifest:${requestedVersion}`,
    ({ signal } = {}) =>
      json(
        `/api/dashboard/manifest?v=${encodeURIComponent(requestedVersion)}`,
        { signal },
      ),
    Boolean(requestedVersion) && allowOuterManifest,
  );
  const receivedManifest = requestedVersion ? pinnedManifest : currentManifest;
  // The pages read each league's entry with its competition (manifest-shape.js).
  const manifest = useMemo(
    () =>
      receivedManifest.value
        ? { ...receivedManifest, value: expandManifest(receivedManifest.value) }
        : receivedManifest,
    [receivedManifest],
  );
  const isAwsRelational = manifest.value?.storage === "aws-relational";
  const readConnection = ({ signal } = {}) =>
    json("/api/status", { signal })
      .then((value) => value.configured === true)
      .catch((error) => {
        if (error.name === "AbortError") throw error;
        return false;
      });
  // When manifest.storage === "aws-relational", connectivity is already proven by the manifest
  // itself: skip the /api/status waterfall gate and keep FootballDataClient stable.
  const connection = useResource(
    "status:api",
    readConnection,
    Boolean(manifest.value) && !isAwsRelational,
  );
  const catalogueManifest = manifest.value;
  // Background refresh never unpins an explicitly requested representation.
  const refreshCurrentManifest = currentManifest.revalidate;
  const refreshManifest = useCallback(
    () => refreshCurrentManifest(),
    [refreshCurrentManifest],
  );
  usePublishedDataRefresh(refreshManifest, Boolean(currentManifest.value));
  // A read refused for naming an older publication recovered on its own
  // (compact-reads.js, match-pages.js): the manifest is re-read now, not at the
  // next four-minute check, at most every ten seconds whatever the reads refused.
  useEffect(() => {
    let last = -Infinity;
    return onPublicationChanged(() => {
      const now = Date.now();
      if (now - last < 10_000) return;
      last = now;
      void Promise.resolve(refreshManifest()).catch(() => {});
    });
  }, [refreshManifest]);
  // Top 7 Europe + UEFA, extended to the national and super cups of the
  // seven countries present in the manifest.
  const EUROPE_FOCUS_IDS = useMemo(
    () => europeFocusIds(manifest.value),
    [manifest.value],
  );
  const validSeason = (value) =>
    manifest.value?.seasons.some((s) => s.id === value);
  const chosen = validSeason(season)
    ? season
    : validSeason(pageSeasons[currentPage])
      ? pageSeasons[currentPage]
      : manifest.value?.defaultSeason;
  // OPT-5A: Hydrate the full manifest in the background when SSR seeded a slim projection.
  // Urgent when switching away from the active season or entering /clubs or /competitions;
  // deferred to browser idle otherwise (and suppressed under ?acceptance=1).
  const slimHydratedRef = useRef(null);
  useEffect(() => {
    const raw = currentManifest.value;
    if (!raw?._slim || requestedVersion) return undefined;
    if (slimHydratedRef.current === raw) return undefined;
    const urgent = Boolean(
      (chosen && raw._slimSeason && chosen !== raw._slimSeason) ||
        pathname.startsWith("/clubs") ||
        pathname.startsWith("/competitions"),
    );
    const run = () => {
      if (slimHydratedRef.current === raw) return;
      slimHydratedRef.current = raw;
      void Promise.resolve(refreshManifest()).catch(() => {});
    };
    if (urgent) {
      run();
      return undefined;
    }
    if (
      typeof window !== "undefined" &&
      new URLSearchParams(window.location.search).get("acceptance") === "1"
    ) {
      return undefined;
    }
    if (typeof window !== "undefined" && typeof window.requestIdleCallback === "function") {
      const id = window.requestIdleCallback(run, { timeout: 2500 });
      return () => window.cancelIdleCallback(id);
    }
    const timer = setTimeout(run, 1500);
    return () => clearTimeout(timer);
  }, [currentManifest.value, chosen, pathname, requestedVersion, refreshManifest]);
  // A competition filter only narrows the download when the whole scope has
  // not been loaded yet (deep link). Once it has, the filter runs in memory:
  // no second download, no re-merge, no loading screen.
  const actorId = urlId;
  const clubDetail = pathname.startsWith("/clubs") && Boolean(actorId);
  const playerDetail = playerScope && Boolean(actorId);
  const clubTeam =
    clubDetail
      ? clubDataTeam(initial, { playerOpen: Boolean(player), comparing })
      : null;
  // A profile's code, and a club's own reads, leave with the page's read of the actor.
  // The page is shown once that read has answered: the code was asked for then, and the
  // club's reads once the profile had rendered (0.3 s, then 0.3 s more, on 11 November
  // 2026).
  const actorGeneration = compactGeneration(manifest.value);
  // A versioned link (?v=) holds its publication: its reads are never recovered at
  // another one (compact-reads.js).
  const explicitGeneration = requestedVersion ? actorGeneration : "";
  useEffect(
    () => holdExplicitPublication(explicitGeneration),
    [explicitGeneration],
  );
  useEffect(() => {
    if (!actorId || !actorGeneration) return;
    const quiet = (start) => start().catch(() => {});
    if (/^\/joueurs\/?$/.test(pathname) && /^p_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(actorId))
      quiet(() =>
        import("../components/PlayerSeasonProfile.jsx").then((profile) =>
          profile.preloadProfileParts?.(),
        ),
      );
    if (clubDetail && /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(actorId)) {
      quiet(() => import("../components/ClubScoutProfile.jsx"));
      quiet(() =>
        import("../services/club-scout.js").then((scout) =>
          scout.startClubDossier(actorId, {
            manifest: manifest.value,
            season: chosen,
          }),
        ),
      );
    }
    // `manifest.value` is what the generation names.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [actorId, actorGeneration, chosen, clubDetail, pathname]);
  // A profile can span competitions outside the directory's discovery focus.
  const dataFocus = clubDetail || playerDetail ? "all" : focus;
  const pagedMatches = pagedMatchList(
    manifest.value,
    pathname,
    urlId,
  );
  const compactKind = homeScope
      ? "home"
      : playerScope
        ? actorId
          ? "player"
          : "players"
        : pathname.startsWith("/clubs")
          ? actorId
            ? "club"
            : "clubs"
          : null,
    compactRanking =
      playerDirectory &&
      playerDirectoryView(initial.get("playersView")) === "table"
        ? playerDirectoryRanking(filters, true)
        : "",
    compactMode = Boolean(
      compactKind &&
      supportsCompactRead(manifest.value, compactKind, {
        ranking: compactRanking,
      }),
    ),
    compactActor = compactMode && ["player", "club"].includes(compactKind),
    actorScope =
      compactKind === "club" || compactKind === "player"
        ? "all"
        : compactScope(
            directoryScopeIds(manifest.value, chosen, focus, filters),
          ),
    actorInclude = manifest.value?.capabilities?.actorSummary
      ? ""
      : compactKind === "player"
        ? initial.get("playerView") === "stats"
          ? "shots"
          : ""
        : initial.get("clubView") === "squad"
          ? "appearances"
          : initial.get("clubView") === "matches"
            ? "shots"
            : "";
  const actorParams = actorReadParams(manifest.value, compactKind, {
    id: actorId,
    season: chosen,
    leagues: actorScope,
    include: actorInclude,
  });
  const versions = useMemo(
    () => ({
      all: seasonVersion(manifest.value, chosen),
      europe: seasonVersion(manifest.value, chosen, EUROPE_FOCUS_IDS),
      league: seasonVersion(manifest.value, chosen, new Set([filters.league])),
    }),
    [manifest.value, chosen, EUROPE_FOCUS_IDS, filters.league],
  );
  const scopeVersion = dataFocus === "europe" ? versions.europe : versions.all;
  const previousDataset = useRef(null);
  // The user intent excludes the digest, but includes every filter and the
  // actual competition membership. A changed intent never inherits stale data.
  const dataIntent = JSON.stringify([
    pathname,
    urlId,
    requestedVersion,
    chosen,
    dataFocus,
    clubTeam,
    pagedMatches,
    compactMode,
    compactKind,
    actorScope,
    actorInclude,
    loadData,
    filters,
    JSON.parse(scopeVersion)[2].map(([leagueId]) => leagueId),
  ]);
  const renewingFullScope =
    previousDataset.current?.intent === dataIntent &&
    previousDataset.current.fullScope;
  const scopeKey = `${chosen}:${dataFocus}:${scopeVersion}`,
    leagueOnly =
      !pathname.startsWith("/clubs") &&
      filters.league !== "all" &&
      !renewingFullScope &&
      !loadedScopes.has(scopeKey),
    // "All competitions" first shows the Top 7 + UEFA chunks (a quarter of
    // the bytes), then merges the other leagues loaded in the background.
    // Pages opened on a specific record wait for the full scope instead.
    progressive =
      !pagedMatches &&
      !compactMode &&
      !renewingFullScope &&
      loadData &&
      dataFocus === "all" &&
      (pathname.startsWith("/clubs") || filters.league === "all") &&
      !urlId &&
      !loadedScopes.has(scopeKey),
    fullKey = `season:${chosen}:${dataFocus}:${scopeVersion}:all:full`;
  const seasonKey = compactMode
    ? compactActor && loadData
      ? actorReadKey(compactKind, actorParams)
      : `compact-catalogue:${chosen}:${compactKind}:${compactGeneration(manifest.value)}`
    : clubTeam
      ? `club-season:${chosen}:${clubTeam}:${versions.all}`
      : pagedMatches
        ? `match-catalogue:${chosen}:${scopeVersion}`
        : progressive
          ? `season:${chosen}:europe:${versions.europe}:all:full`
          : `season:${chosen}:${loadData ? `${dataFocus}:${leagueOnly ? versions.league : scopeVersion}:${leagueOnly ? filters.league : "all"}:full` : `catalog:${scopeVersion}`}`;
  const detailId =
    /^\/matchs\/?$/.test(pathname) &&
    /^m_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(urlId || "")
      ? urlId
      : null;
  // Reuse the scope that exists on entering this match. Later intent loads must not
  // replace the rendered match, recreate its client, or discard the active tab.
  const warmSeason = useMemo(() => {
    const cached = detailId && cachedResource(seasonKey);
    if (
      cached?.matches?.some((m) => m.id === detailId) ||
      cached?.fixtures?.some(
        (m) => m.id === detailId && m.status !== "finished",
      )
    )
      return cached;
    return null;
  }, [detailId, seasonKey]);
  const deferSeason = Boolean(detailId && !warmSeason);
  const emptySeason = useMemo(
    () =>
      !manifest.value || !chosen
        ? null
        : {
            meta: {
              retrievedAt: manifest.value.retrievedAt,
              storage: manifest.value.storage,
            },
            competitions:
              manifest.value.storage === "aws-relational"
                ? compactCatalogue(catalogueManifest, chosen)
                : catalogueManifest?.competitions || [],
            teams: [],
            matches: [],
            appearances: [],
            fixtures: [],
            metrics: [],
          },
    [manifest.value, catalogueManifest, chosen, compactMode],
  );
  function loadScope({ signal } = {}) {
    if (compactActor)
      return readCompactPages(compactKind, actorParams, { signal })
        .then((value) => {
          const data = mergeActorPages(value, manifest.value, chosen);
          data.meta.actorScope = actorScope;
          return data;
        })
        .catch((error) => {
          if (error.status === 409) void refreshManifest().catch(() => {});
          throw error;
        });
    if (compactMode) return Promise.resolve(emptySeason);
    if (pagedMatches) return Promise.resolve(emptySeason);
    if (clubTeam)
      return import("../services/scouting-history.js").then(({ loadClubSeason }) =>
        loadClubSeason(manifest.value, clubTeam, chosen, fetch, {
          signal,
        }),
      );
    return import("../season_data.js").then(({ loadSeason }) =>
      loadSeason(
        manifest.value,
        chosen,
        fetch,
        leagueOnly
          ? new Set(
              dataFocus !== "europe" || EUROPE_FOCUS_IDS.has(filters.league)
                ? [filters.league]
                : [],
            )
          : dataFocus === "europe" || progressive
            ? EUROPE_FOCUS_IDS
            : null,
        { signal },
      ),
    );
  }
  const dataset = useResource(
    seasonKey,
    ({ signal } = {}) =>
      !chosen
        ? null
        : loadData
          ? loadScope({ signal }).then((value) => {
              if (
                !compactMode &&
                !leagueOnly &&
                !pagedMatches &&
                !clubTeam
              )
                loadedScopes.add(
                  progressive
                    ? `${chosen}:europe:${versions.europe}`
                    : scopeKey,
                );
              return value;
            })
          : emptySeason,
    !deferSeason,
  );
  // GH129: a player page's reads that need only his id start with his season's read (player-prefetch.js), on the
  // default view, where each of them is read; they waited for it before. The page holds them: leaving it (another
  // player, view or page) lets them go, and a read no block holds is cancelled (GH129-j).
  const prefetchedPlayer =
    compactActor && compactKind === "player" && (initial.get("playerView") || "overview") === "overview" ? actorId : null;
  const prefetchManifest = manifest.value;
  useEffect(() => {
    if (!prefetchedPlayer || !prefetchManifest || !chosen) return undefined;
    let cancelled = false;
    let release = null;
    void import("../services/player-prefetch.js")
      .then(({ prefetchPlayerPage }) => {
        if (cancelled) return;
        release = prefetchPlayerPage({ manifest: prefetchManifest, season: chosen }, prefetchedPlayer);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
      release?.();
    };
    // The manifest's publication, not its object: a re-read of the same publication keeps the reads held.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [prefetchedPlayer, prefetchManifest?.publicationVersion, chosen]);
  const currentSnapshot = {
    key: seasonKey,
    intent: dataIntent,
    // The page the read belongs to, without its season: a change of season on the same page
    // keeps the page on screen (selectSeasonSnapshot).
    page: JSON.stringify([
      pathname,
      urlId,
      requestedVersion,
      dataFocus,
      clubTeam,
      compactMode,
      compactKind,
      loadData,
    ]),
    season: chosen,
    scope: JSON.stringify([
      leagueOnly,
      progressive,
      clubTeam,
      pagedMatches,
      compactMode,
      compactKind,
    ]),
    fullScope: !leagueOnly && !progressive,
    manifest: manifest.value,
    data: dataset.value,
  };
  const displayedSnapshot = selectSeasonSnapshot(
    previousDataset.current,
    currentSnapshot,
    !deferSeason,
  );
  useEffect(() => {
    if (currentSnapshot.data) previousDataset.current = currentSnapshot;
  }, [
    dataset.value,
    seasonKey,
    dataIntent,
    currentSnapshot.scope,
    manifest.value,
  ]);
  const instantEmptySeason = Boolean(
    emptySeason && (!loadData || pagedMatches || (compactMode && !compactActor)),
  );
  const displayedDataset = displayedSnapshot.retained
    ? { ...dataset, value: displayedSnapshot.data, loading: false, error: null }
    : !dataset.value && !dataset.error && instantEmptySeason
      ? { ...dataset, value: emptySeason, loading: false, error: null }
      : dataset;
  const displayedManifest = displayedSnapshot.manifest;
  const refreshing =
    (displayedSnapshot.retained && dataset.loading) || dataset.refreshing;
  const refreshError = displayedSnapshot.retained
    ? dataset.error
    : dataset.refreshError;
  // The season's data refreshes in the background: the last version stays on screen, and a
  // failed refresh is tried again a minute later without a word on the page.
  const retryDataset = dataset.retry;
  useEffect(() => {
    if (!refreshError || !retryDataset) return undefined;
    const timer = setTimeout(retryDataset, 60_000);
    return () => clearTimeout(timer);
  }, [refreshError, retryDataset]);
  const data = deferSeason ? emptySeason : warmSeason || displayedDataset.value;
  const lastRecoveryManifest = useRef(currentManifest.value);
  useEffect(() => {
    const revalidated = lastRecoveryManifest.current !== currentManifest.value;
    lastRecoveryManifest.current = currentManifest.value;
    // Retry a failed season at the next manifest refresh, even if its digest
    // is unchanged. An error alone never schedules an immediate retry loop.
    if (revalidated && dataset.error) dataset.revalidate().catch(() => {});
  }, [currentManifest.value, dataset.revalidate]);
  useEffect(() => {
    if (!detailId) return;
    return () => setPlayer(null);
  }, [detailId, chosen]);
  // A retained comparison belongs to its original rows. Only a player action
  // on the displayed match may request the new match's owning cohort.
  const detailPlayer = Boolean(
    detailId && typeof player === "string" && player.startsWith(detailId + ":"),
  );
  const selectedMatch = detailPlayer
    ? (deferSeason
        ? cachedResource(
            matchResourceKey(displayedManifest, "summary", detailId),
          )
        : data?.matches.find((match) => match.id === detailId)) || {
        leagueId: initial.get("competition"),
        season: initial.get("sourceSeason"),
      }
    : null;
  const performanceContext = useMemo(() => {
    const leagueIds = directoryScopeIds(
      manifest.value,
      chosen,
      dataFocus,
      filters,
    );
    if (!selectedMatch?.leagueId)
      return { season: chosen, leagueIds, matchOnly: false };
    const sourceSeason = selectedMatch.season || initial.get("sourceSeason"),
      candidates = sourceSeason
        ? [sourceSeason, seasonLabel(sourceSeason)]
        : [chosen];
    // A match link carries its own edition and competition even when the
    // previous directory's championship filter remains in the URL.
    const target = candidates.find((id) =>
      manifest.value?.seasons.some(
        (item) =>
          item.id === id &&
          item.chunks.some(
            (chunk) => chunk.leagueId === selectedMatch.leagueId,
          ),
      ),
    );
    const matchOnly =
      target !== chosen ||
      (leagueIds !== null && !leagueIds.includes(selectedMatch.leagueId));
    return {
      season: target,
      leagueIds: matchOnly ? [selectedMatch.leagueId] : leagueIds,
      matchOnly,
    };
  }, [manifest.value, chosen, dataFocus, filters, selectedMatch, initial]);
  const unavailablePerformance = () =>
    new Error(translateActive("errors.perfCompUnavailable"));
  const compactPerformanceAvailable = supportsCompactRead(
      manifest.value,
      "performance",
    ),
    compactPerformance = compactPerformanceAvailable && Boolean(player),
    performanceParams = {
      season: performanceContext.season,
      appearance: player,
      leagues: compactScope(performanceContext.leagueIds),
      // A performance is a single read. Only a versioned link pins it to the manifest.
      generation: requestedVersion ? actorGeneration : undefined,
    },
    performanceSummary = useResource(
      `compact-performance:${performanceParams.season}:${player}:${performanceParams.leagues}:${performanceParams.generation ?? `current:${actorGeneration}`}`,
      ({ signal }) => {
        if (!performanceContext.season)
          return Promise.reject(unavailablePerformance());
        return readCompact("performance", performanceParams, {
          signal,
          // A versioned link's performance is its publication's, or an error.
          recover: !requestedVersion,
        }).catch(
          (error) => {
            if (error.status === 409) void refreshManifest().catch(() => {});
            throw error;
          },
        );
      },
      compactPerformance,
    );
  const perfIntent =
    !compactPerformance && deferSeason && Boolean(selectedMatch);
  const perf = useResource(
    `detail-cohort:${detailId}:${seasonKey}`,
    async () => {
      const match = selectedMatch;
      if (!match?.leagueId) return primeResource(seasonKey, loadScope);
      const target = performanceContext.season;
      if (!target) throw unavailablePerformance();
      const targetScope = () =>
        import("../season_data.js").then(({ loadSeason }) =>
          loadSeason(manifest.value, target, fetch, new Set([match.leagueId])),
        );
      if (performanceContext.matchOnly) return targetScope();
      const scope = await primeResource(seasonKey, loadScope);
      if (!scope.competitions.some((c) => c.id === match.leagueId))
        return targetScope();
      return scope;
    },
    perfIntent,
  );
  const performanceData = useMemo(() => {
    const summary = compactPerformance && performanceSummary.value?.data;
    return summary
      ? {
          ...data,
          appearances: [summary.row],
          matches: summary.match ? [summary.match] : [],
          competitions: summary.competition
            ? [summary.competition]
            : data?.competitions || [],
        }
      : perfIntent && perf.value
        ? perf.value
        : data;
  }, [
    compactPerformance,
    performanceSummary.value,
    data,
    perfIntent,
    perf.value,
  ]);
  const [, settle] = useState(0);
  useEffect(() => {
    if (!progressive || !data) return;
    let active = true;
    primeResource(fullKey, () =>
      import("../season_data.js").then(({ loadSeason }) =>
        loadSeason(manifest.value, chosen, fetch, null).then((value) => {
          loadedScopes.add(scopeKey);
          return value;
        }),
      ),
    )
      .then(() => active && settle((n) => n + 1))
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [progressive, data, fullKey]);
  const clientManifest = displayedManifest;
  const relationalConnection =
    isAwsRelational || data?.meta?.storage === "aws-relational";
  const connectionValue = relationalConnection ? true : connection.value;
  const client = useMemo(
    () => {
      if (!data) return null;
      const next = new FootballDataClient({ data, manifest: clientManifest });
      if (typeof connectionValue === "boolean") {
        next.configured = connectionValue;
        next.statusKnown = true;
      }
      return next;
    },
    [data, clientManifest, connectionValue],
  );
  const clientStatus = useResource(
    `status:${client?.id}`,
    async () => {
      client.configured = await primeResource("status:api", readConnection);
      client.statusKnown = true;
      if (loadData && data.meta?.storage !== "aws-relational")
        await client.init();
      return client.configured;
    },
    Boolean(client) && !relationalConnection,
  );
  const status = relationalConnection
    ? { value: true, loading: false }
    : clientStatus;
  const seasonCompetitions = useMemo(() => {
    const season = catalogueManifest?.seasons.find(
      (item) => item.id === chosen,
    );
    if (!season) return data?.competitions || [];
    const ids = new Set(season.chunks.map((chunk) => chunk.leagueId));
    const byId = new Map(
      (catalogueManifest.competitions || [])
        .filter((c) => ids.has(c.id))
        .map((c) => [c.id, c]),
    );
    // A loaded competition has more precise, season-specific coverage counts.
    for (const item of data?.competitions || []) byId.set(item.id, item);
    return enrichSeasonCompetitions([...byId.values()], client?.catalog).sort(
      (a, b) => (a.name || "").localeCompare(b.name || "", "fr"),
    );
  }, [catalogueManifest, chosen, data, client, status.value, status.loading]);
  // The navbar search and the competition directory ignore the selected
  // scope: they always see every competition of the season.
  const allCatalog = useMemo(() => {
    const byId = new Map();
    for (const c of [
      ...(client?.catalog || data?.competitions || []),
      ...seasonCompetitions,
    ])
      if (c?.id && !byId.has(c.id)) byId.set(c.id, c);
    return [...byId.values()];
  }, [client, data, seasonCompetitions, status.value, status.loading]);
  const searchDataKey = `season:${chosen}:all:${versions.all}:all:full`;
  function searchData() {
    const fullSeason =
      !pagedMatches &&
      !compactMode &&
      loadData &&
      !deferSeason &&
      !clubTeam &&
      dataFocus === "all" &&
      !leagueOnly &&
      !progressive;
    if (fullSeason && data && !displayedSnapshot.retained)
      return Promise.resolve(data);
    return primeResource(searchDataKey, () =>
      import("../season_data.js").then(({ loadSeason }) =>
        loadSeason(manifest.value, chosen, fetch, null).then((value) => {
          loadedScopes.add(`${chosen}:all:${versions.all}`);
          return value;
        }),
      ),
    );
  }
  const competitions = useMemo(
    () =>
      seasonCompetitions.filter((c) => focus !== "europe" || inEuropeFocus(c)),
    [seasonCompetitions, focus],
  );
  const catalog = useMemo(
    () =>
      (client?.catalog || data?.competitions || []).filter(
        (c) => focus !== "europe" || inEuropeFocus(c),
      ),
    [client, data, focus, status.value, status.loading],
  );
  const matchIndex = useMemo(
    () => new Map((data?.matches || []).map((m) => [m.id, m])),
    [data],
  );
  const scope = useMemo(
    () => ({
      ...filters,
      season: chosen,
      test: advancedTest(filters.advanced, matchIndex),
      advancedKey: advancedKey(filters.advanced),
    }),
    [filters, chosen, matchIndex],
  );
  // Inputs update at once; the filtered lists follow in a deferred render.
  const deferredScope = useDeferredValue(scope);
  const lastSearch = useRef(null),
    recentRows = useRef({ data: null, entries: new Map() });
  const rows = useMemo(() => {
    if (!data) return [];
    const query = normalizeText(deferredScope.query).trim(),
      base = [
        deferredScope.league,
        deferredScope.season,
        deferredScope.minutes,
        deferredScope.match,
        deferredScope.advancedKey,
      ].join("|"),
      recent = recentRows.current;
    // Going back to a recent filter returns the same list (and its sorts).
    if (recent.data !== data) {
      recent.data = data;
      recent.entries.clear();
    }
    const signature = `${base}|${query}`;
    if (recent.entries.has(signature)) return recent.entries.get(signature);
    // Typing more letters only narrows the previous result, so each new
    // letter filters the last matches instead of the whole season.
    const previous = lastSearch.current,
      source =
        previous?.data === data &&
        previous.base === base &&
        previous.query &&
        query.includes(previous.query)
          ? previous.rows
          : data.appearances,
      result = filterAppearances(source, deferredScope);
    lastSearch.current = { data, base, query, rows: result };
    recent.entries.set(signature, result);
    if (recent.entries.size > 8)
      recent.entries.delete(recent.entries.keys().next().value);
    return result;
  }, [data, deferredScope]);
  // A player's season and its peers share the active filters, but not the
  // search text or the selected single-match filter. Compute only on demand.
  const seasonPlayerScope = useMemo(() => {
    let value;
    return () =>
      (value ??= data
        ? filterSeasonPlayerScope(data.appearances, deferredScope)
        : []);
  }, [data, deferredScope]);
  // Computed on first use: the players pages never read the match list.
  const matchList = useMemo(() => {
    let value;
    return () =>
      (value ??= data
        ? filterMatches(data.matches, data.appearances, deferredScope)
        : []);
  }, [data, deferredScope]);
  // Index of every performance by id, filled in idle time after a load and
  // completed at once if a card opens before it is ready.
  const appearanceIndex = useMemo(() => {
    const list = performanceData?.appearances || [],
      index = new Map();
    let next = 0;
    const fill = (budget = Infinity) => {
      const stop = performance.now() + budget;
      while (next < list.length) {
        const end = Math.min(next + 5000, list.length);
        for (; next < end; next++) index.set(list[next].id, list[next]);
        if (performance.now() > stop) break;
      }
      return next >= list.length;
    };
    const get = () => (fill(), index);
    get.fill = fill;
    return get;
  }, [performanceData]);
  useEffect(() => {
    if (!loadData || !data || deferSeason || (!player && !selectedPerformances.length)) return;
    // The performance card's peers: the read's finished appearances (VI-23 stage 7, §16.1).
    let cancelled = false;
    let cancelProfiles = () => {};
    void import("../services/player-profile.js")
      .then(({ warmProfiles }) => {
        if (cancelled) return;
        cancelProfiles = warmProfiles(finishedReadAppearances(data));
      })
      .catch(() => {});
    const idle =
        window.requestIdleCallback ||
        ((callback) =>
          setTimeout(() => callback({ timeRemaining: () => 8 }), 50)),
      cancelIdle = window.cancelIdleCallback || clearTimeout;
    let handle;
    const step = (deadline) => {
      if (
        !cancelled &&
        !appearanceIndex.fill(
          Math.max(4, Math.min(12, deadline.timeRemaining())),
        )
      )
        handle = idle(step, { timeout: 2000 });
    };
    handle = idle(step, { timeout: 2000 });
    return () => {
      cancelled = true;
      cancelProfiles();
      cancelIdle(handle);
    };
  }, [data, loadData, deferSeason, appearanceIndex, player, selectedPerformances.length]);
  function changeSeason(value) {
    updateQuery({
      season: value,
      league: "",
      leagues: "",
    });
    setMatchFilter("all");
    setComparison([]);
    setPlayer(null);
  }
  const href = (page, params = {}) => {
    const query = new URLSearchParams({
      season: chosen || "",
      focus,
      ...(urlFilters.query ? { q: urlFilters.query } : {}),
      ...(urlFilters.league !== "all" ? { league: urlFilters.league } : {}),
      ...(urlFilters.minutes !== 1
        ? { minutes: String(urlFilters.minutes) }
        : {}),
      ...(urlFilters.basis !== "perMatch" ? { basis: urlFilters.basis } : {}),
      ...(seasonPage(page) === "/joueurs"
        ? {
            ranking: urlFilters.ranking,
            leagues: urlFilters.leagues.join(","),
            playersView: initial.get("playersView") || "",
          }
        : {}),
      ...Object.fromEntries(
        Object.entries(advancedQuery(urlFilters.advanced)).filter(
          ([, value]) => value,
        ),
      ),
      ...params,
    });
    // An emptied parameter means "absent", not "empty value".
    for (const [key, value] of [...query]) if (value === "") query.delete(key);
    return `${page}${query.size ? "?" + query : ""}`;
  };
  // Site navigation restores the destination page's selection. Links to a
  // specific match, player or club keep using href with their source context.
  const navigationHref = (page, params = {}) => {
    const destination = seasonPage(page);
    const saved =
      destination === currentPage ? chosen : pageSeasons[destination];
    const enteringPlayers = destination === "/joueurs" && !playerDirectory;
    return href(page, {
      season: validSeason(saved) ? saved : manifest.value?.defaultSeason || "",
      ...(enteringPlayers
        ? {
            focus: "europe",
            league: "",
            leagues: "",
            ranking: "",
            playersView: "",
            q: "",
          }
        : {}),
      ...params,
    });
  };
  function changeFocus(next) {
    const value = next === "europe" ? "europe" : "all";
    const params = new URLSearchParams(window.location.search);
    const league = params.get("league");
    updateQuery({
      focus: value,
      leagues: "",
      ...(value === "europe" && league && !EUROPE_FOCUS_IDS.has(league)
        ? { league: "" }
        : {}),
      ...(value === "europe" &&
      window.location.pathname.startsWith("/competitions") &&
      params.get("id") &&
      !EUROPE_FOCUS_IDS.has(params.get("id")) &&
      !inEuropeFocus({ id: params.get("id") })
        ? { id: "" }
        : {}),
    });
    savePreferences({ focus: value });
    setComparison([]);
    setPlayer(null);
    setMatchFilter("all");
  }
  const comparison = selectedPerformances.map((row) => row.id);
  function setComparison(next) {
    setSelectedPerformances((previous) => {
      const ids =
        typeof next === "function" ? next(previous.map((row) => row.id)) : next;
      return ids
        .map(
          (id) =>
            previous.find((row) => row.id === id) || appearanceIndex().get(id),
        )
        .filter(Boolean);
    });
  }
  function toggle(id) {
    setComparison((list) =>
      list.includes(id)
        ? list.filter((x) => x !== id)
        : list.length < 3
          ? [...list, id]
          : (setNotice(translateActive("errors.compareMax3")), list),
    );
  }
  async function exportRows(mode = "total", selectedRows) {
    if (
      compactMode &&
      compactKind === "players" &&
      selectedRows === undefined
    ) {
      try {
        const params = playerReadParams(
            {
              manifest: manifest.value,
              season: chosen,
              focus,
              filters: { ...filters, basis: mode },
            },
            {
              limit: 100,
              ranking: playerDirectoryRanking(
                filters,
                playerDirectory &&
                  playerDirectoryView(initial.get("playersView")) === "table",
              ),
            },
          ),
          result = await readCompactPages("players", params),
          allPlayers = result.pages.flatMap((page) => page.players);
        const { directoryCSV } = await import("../services/player-directory.js");
        download(
          translateActive("csv.playersFilename"),
          directoryCSV(allPlayers, mode),
          "text/csv;charset=utf-8",
        );
      } catch (error) {
        setNotice(translateActive("csv.exportUnavailable", { message: error.message }));
      }
      return;
    }
    selectedRows ||= rows;
    const fields = [
      "date",
      "matchId",
      "playerId",
      "name",
      "team",
      "league",
      "season",
      "minutes",
      "grade",
      "goals",
      "assists",
      "xg",
      "xa",
      "shots",
      "chancesCreated",
      "defensiveActions",
      "saves",
      "goalsPrevented",
    ];
    download(
      translateActive("csv.performancesFilename"),
      csvString(
        fields,
        selectedRows.map((r) =>
          fields.map((key) =>
            mode === "per90" &&
            ![
              "date",
              "matchId",
              "playerId",
              "name",
              "team",
              "league",
              "season",
              "minutes",
              "grade",
            ].includes(key)
              ? per90(r[key], r.minutes)
              : key === "season"
                ? seasonLabel(r[key])
                : r[key],
          ),
        ),
      ),
      "text/csv;charset=utf-8",
    );
  }
  const urlSeason = initial.get("season") || "";
  const defaultSeason = manifest.value?.defaultSeason || "";
  useEffect(() => {
    if (!preferencesReady || !chosen) return;
    setPageSeasons((previous) =>
      previous[currentPage] === chosen
        ? previous
        : { ...previous, [currentPage]: chosen },
    );
    // Avoid mount replaceState storm when URL omits ?season= and chosen is already the default season.
    if (urlSeason !== chosen && (urlSeason !== "" || chosen !== defaultSeason)) {
      updateQuery({ season: chosen });
    }
  }, [preferencesReady, chosen, urlSeason, defaultSeason, currentPage]);
  const dataValue = useMemo(
    () => ({
      data,
      entityId: urlId,
      compactMode,
      compactKind,
      actorScope,
      pagedMatches,
      refreshManifest,
      setPlayer,
      focus,
      changeFocus,
      competitions,
      catalog,
      allCatalog,
      allCompetitions: seasonCompetitions,
      searchData,
      searchDataKey,
      preferences,
      preferencesReady,
      savePreferences,
      manifest: displayedManifest,
      season: chosen,
      changeSeason,
      get seasonPlayerScope() {
        return seasonPlayerScope();
      },
      partial: progressive && Boolean(data),
      client,
      configured: status.value === true,
      statusKnown: !status.loading,
      href,
      navigationHref,
      performanceData,
      compactPerformanceAvailable,
      performanceSummary: compactPerformance ? performanceSummary : null,
      deferredPerformance: compactPerformance
        ? performanceSummary
        : perfIntent
          ? perf
          : detailPlayer
            ? { loading: false }
            : null,
      get byAppearance() {
        return appearanceIndex();
      },
      exportRows,
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [
      data,
      compactMode,
      compactKind,
      actorScope,
      pagedMatches,
      refreshManifest,
      setPlayer,
      focus,
      competitions,
      catalog,
      allCatalog,
      seasonCompetitions,
      searchDataKey,
      preferences,
      preferencesReady,
      savePreferences,
      displayedManifest,
      chosen,
      seasonPlayerScope,
      progressive,
      client,
      status.value,
      status.loading,
      appearanceIndex,
      performanceData,
      compactPerformanceAvailable,
      compactPerformance,
      performanceSummary,
      perfIntent,
      perf,
      detailPlayer,
      pageSeasons,
      currentPage,
      urlId,
    ],
  );
  const filterValue = useMemo(
    () => ({
      filters,
      setFilters,
      rows,
      get matches() {
        return matchList();
      },
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [filters, rows, matchList],
  );
  const uiValue = useMemo(
    () => ({
      refreshManifest,
      refreshing: Boolean(refreshing),
      refreshError,
      comparison,
      get comparisonRows() {
        return selectedPerformances.map(
          (row) => appearanceIndex().get(row.id) || row,
        );
      },
      setComparison,
      toggle,
      player,
      setPlayer,
      comparing,
      setComparing,
      notice,
      setNotice,
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [
      refreshManifest,
      refreshing,
      refreshError,
      selectedPerformances,
      appearanceIndex,
      player,
      comparing,
      notice,
    ],
  );
  const value = useMemo(
    () => ({
      data,
      entityId: urlId,
      compactMode,
      compactKind,
      actorScope,
      pagedMatches,
      refreshManifest,
      refreshing: Boolean(refreshing),
      refreshError,
      focus,
      changeFocus,
      competitions,
      catalog,
      allCatalog,
      allCompetitions: seasonCompetitions,
      searchData,
      searchDataKey,
      preferences,
      preferencesReady,
      savePreferences,
      manifest: displayedManifest,
      season: chosen,
      changeSeason,
      filters,
      setFilters,
      rows,
      get seasonPlayerScope() {
        return seasonPlayerScope();
      },
      get matches() {
        return matchList();
      },
      partial: progressive && Boolean(data),
      client,
      configured: status.value === true,
      statusKnown: !status.loading,
      href,
      navigationHref,
      comparison,
      get comparisonRows() {
        return selectedPerformances.map(
          (row) => appearanceIndex().get(row.id) || row,
        );
      },
      setComparison,
      toggle,
      performanceData,
      compactPerformanceAvailable,
      performanceSummary: compactPerformance ? performanceSummary : null,
      deferredPerformance: compactPerformance
        ? performanceSummary
        : perfIntent
          ? perf
          : detailPlayer
            ? { loading: false }
            : null,
      get byAppearance() {
        return appearanceIndex();
      },
      player,
      setPlayer,
      comparing,
      setComparing,
      notice,
      setNotice,
      exportRows,
    }),
    // Memoized on meaningful state slices so local view/tab searchParams do not cascade full-tree renders.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [dataValue, filterValue, uiValue],
  );
  if (passthroughWhileBootstrapping && !manifest.value && !manifest.error) {
    return (
      <FootballDataContext.Provider value={dataValue}>
        <FootballFilterContext.Provider value={filterValue}>
          <FootballUIContext.Provider value={uiValue}>
            <Context.Provider value={value}>{children}</Context.Provider>
          </FootballUIContext.Provider>
        </FootballFilterContext.Provider>
      </FootballDataContext.Provider>
    );
  }
  return (
    <FootballDataContext.Provider value={dataValue}>
      <FootballFilterContext.Provider value={filterValue}>
        <FootballUIContext.Provider value={uiValue}>
          <Context.Provider value={value}>
            <AsyncState
              resource={manifest}
              loading={<LoadingPage href={navigationHref} />}
            >
              {() => (
                <AsyncState
                  resource={deferSeason ? { value: data } : displayedDataset}
                  loading={<LoadingPage href={navigationHref} />}
                >
                  {(value) =>
                    value ? (
                      <>
                        {children}
                      </>
                    ) : (
                      <Skeleton label={translateActive("ui.loadingSeason")} />
                    )
                  }
                </AsyncState>
              )}
            </AsyncState>
          </Context.Provider>
        </FootballUIContext.Provider>
      </FootballFilterContext.Provider>
    </FootballDataContext.Provider>
  );
}
