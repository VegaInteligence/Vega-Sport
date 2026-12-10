"use client";
import "../home.css";
import "../home-pills.css";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import React, { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import Layout from "../components/Layout.jsx";
import { useFootball } from "../hooks/FootballContext.jsx";
import { useResearch } from "../hooks/ResearchContext.jsx";
import { useResourceBootstrap } from "../services/resource-bootstrap.js";
import { mirrorHomeState } from "../services/home-bootstrap-preferences.js";
import { AsyncState, Empty } from "../components/UI.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import HomeSkeleton from "../components/HomeSkeleton.jsx";
import useCompactRead from "../hooks/useCompactRead.js";
import {
  compactGeneration,
  compactScope,
  supportsCompactRead,
} from "../services/compact-reads.js";
import {
  resolveHomeCountry,
} from "../services/home-country.js";
import { isExplicitPublication } from "../services/publication-change.js";
import {
  fetchVisitorCountry,
  readCachedVisitorCountry,
  writeCachedVisitorCountry,
} from "../services/visitor-country.js";
import {
  HOME_PRIORITY,
  localLeagues,
  localMatches,
  priorityOf,
} from "../services/home-priority.js";
import { chooseUpcoming } from "../services/home-upcoming.js";
import { favouriteSets, titleRaceOpening } from "../services/preference-effects.js";
import { fixtureWeek, parisDay } from "../services/fixtures.js";
const HomeSettings = lazy(() => import("../components/HomeSettings.jsx"));
import PageFeedback from "../components/PageFeedback.jsx";
import {
  HomeTicker,
  MatchOfTheWeek,
  NumberOfTheWeek,
} from "../components/HomeMatchday.jsx";
import {
  AlsoShone, YourPlayers,
  Finishing,
  PlayerOfTheWeek,
  SeasonScorers,
} from "../components/HomePlayers.jsx";
import {
  BallonDorRace,
  BallonDorTeaser,
  BestDefence,
  NextMatches,
  TitleRace,
  WinStreak,
} from "../components/HomeSeason.jsx";
import { json, useResource } from "../services/resources.js";
import { useBallonDorRanking } from "../services/ballon-dor.js";
import { competitionIndex } from "../services/competition-identity.js";
import { europeFocusIds } from "../../../shared/competition-scope.js";
import {
  CHAMPIONS_LEAGUE_ID,
  TOP_SEVEN_IDS,
  archiveSeason,
  ballonDorRaceOpen,
  bestDefences,
  bestWinStreak,
  biggestWin,
  isMatchWorthShowing,
  isPlayerWorthShowing,
  leagueOf,
  leagueProgress,
  matchdayWindow,
  playerOfTheWeek,
  personalClubIds,
  previousMatchdayWindow,
  recentGrades,
  scopeHasPrestige,
  seasonLeaders,
  seasonProgress,
  seasonTotals,
  selectMatchOfTheWeek,
  teamRanks,
  upcomingHighlights,
  weekPeriodLabel,
  weekPerformances,
  weekResults,
} from "../services/home-insights.js";

function useClock(active = true) {
  const bootstrap = useResourceBootstrap();
  const [now, setNow] = useState(() => bootstrap?.now || Date.now());
  useEffect(() => {
    const update = () => setNow(Date.now());
    const timer = active ? window.setInterval(update, 60_000) : null;
    document.addEventListener("visibilitychange", update);
    return () => {
      if (timer != null) window.clearInterval(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, [active]);
  return now;
}

/**
 * The visitor's country (VI-48): their choice (preferences.homeCountry), else the country the
 * hosting detected: on the server with the bootstrap, else from /api/visitor-country.
 */
function useHomeCountry(f) {
  const bootstrap = useResourceBootstrap();
  const choice = f.preferences.homeCountry || "";
  // undefined: not asked yet; null: asked, nothing detected.
  const [detected, setDetected] = useState(bootstrap?.visitorCountry);
  useEffect(() => {
    if (bootstrap?.visitorCountry)
      writeCachedVisitorCountry(bootstrap.visitorCountry);
  }, [bootstrap?.visitorCountry]);
  useEffect(() => {
    if (choice || detected !== undefined) return undefined;
    const cached = readCachedVisitorCountry();
    if (cached.country && cached.fresh) {
      setDetected(cached.country);
      return undefined;
    }
    const controller = new AbortController();
    fetchVisitorCountry({ signal: controller.signal }).then((country) => {
      if (!controller.signal.aborted) setDetected(country);
    });
    return () => {
      controller.abort();
    };
  }, [choice, detected]);
  return resolveHomeCountry(choice, detected);
}

/**
 * The home follows the saved competitions. Without a choice it shows the
 * Top 7 Europe leagues and the European cups; "all competitions" chosen in
 * the filter opens it to every league. `chosen`: the visitor picked these leagues
 * (the default focus is no choice), so the country's matches stay inside them.
 */
function homeScope(f, focusIds) {
  if (f.filters.league !== "all")
    return { ids: new Set([f.filters.league]), label: null, chosen: true };
  const favorites = f.preferences.favoriteLeagueIds;
  if (favorites.length)
    return {
      ids: new Set(favorites),
      label: `${favorites.length} compétition${favorites.length > 1 ? "s" : ""} suivie${favorites.length > 1 ? "s" : ""}`,
      chosen: true,
    };
  if (f.focus === "all" && f.preferences.onboardingComplete)
    return { ids: null, label: "toutes les compétitions", chosen: true };
  return { ids: focusIds, label: "Top 7 Europe et coupes d’Europe", chosen: false };
}

function LegacyOverview() {
  const f = useFootball(),
    research = useResearch(),
    params = useSearchParams(),
    now = useClock();
  const focusIds = useMemo(() => europeFocusIds(f.manifest), [f.manifest]);
  const scope = homeScope(f, focusIds),
    scopeKey = scope.ids ? [...scope.ids].sort().join(",") : "all",
    inScope = (record) => !scope.ids || scope.ids.has(leagueOf(record));
  const competitions = useMemo(
    () =>
      competitionIndex(
        f.competitions,
        f.data.competitions,
        f.catalog,
        f.allCompetitions,
      ),
    [f.competitions, f.data.competitions, f.catalog, f.allCompetitions],
  );
  const matches = f.matches;
  const scopedMatches = useMemo(
    () => matches.filter(inScope),
    [matches, scopeKey],
  );
  const scopedRows = useMemo(() => f.rows.filter(inScope), [f.rows, scopeKey]);
  const fixtures = f.data.fixtures;
  const archived =
    archiveSeason(f.season, f.manifest.defaultSeason, now) ||
    Boolean(params.get("v"));

  const matchWeek = useMemo(
    () => matchdayWindow(scopedMatches, now, { archive: archived }),
    [scopedMatches, now, archived],
  );
  const results = useMemo(
    () => weekResults(scopedMatches, matchWeek),
    [scopedMatches, matchWeek],
  );
  const progress = useMemo(
    () => leagueProgress(fixtures, scope.ids),
    [fixtures, scopeKey],
  );
  const ranks = useMemo(() => teamRanks(progress), [progress]);
  const hasPrestigeScope = useMemo(() => scopeHasPrestige(scope.ids), [scopeKey]);
  const matchIndex = useMemo(
    () => new Map(scopedMatches.map((m) => [m.id, m])),
    [scopedMatches],
  );
  const currentFeaturedRaw = useMemo(
    () => selectMatchOfTheWeek(results, ranks),
    [results, ranks],
  );
  const currentFeaturedWorth = useMemo(
    () =>
      archived
        ? null
        : selectMatchOfTheWeek(
            results.filter((m) => isMatchWorthShowing(m, { hasPrestigeScope })),
            ranks,
          ),
    [archived, results, hasPrestigeScope, ranks],
  );
  const currentPerformances = useMemo(
    () => weekPerformances(scopedRows, matchWeek, 60, matchIndex),
    [scopedRows, matchWeek, matchIndex],
  );
  const currentPotw = playerOfTheWeek(currentPerformances);
  const currentPotwWorth =
    !archived && isPlayerWorthShowing(currentPotw, { hasPrestigeScope })
      ? currentPotw
      : null;
  const prevWeek = useMemo(
    () =>
      !archived &&
      matchWeek?.start &&
      (!currentFeaturedWorth || !currentPotwWorth)
        ? previousMatchdayWindow(scopedMatches, matchWeek.start, now, {
            prestigeOnly: hasPrestigeScope,
          })
        : null,
    [
      archived,
      matchWeek,
      currentFeaturedWorth,
      currentPotwWorth,
      scopedMatches,
      now,
      hasPrestigeScope,
    ],
  );
  const prevResults = useMemo(
    () => (prevWeek ? weekResults(scopedMatches, prevWeek) : []),
    [scopedMatches, prevWeek],
  );
  const prevFeaturedWorth = useMemo(
    () =>
      !archived && !currentFeaturedWorth && prevResults.length
        ? selectMatchOfTheWeek(
            prevResults.filter((m) =>
              isMatchWorthShowing(m, { hasPrestigeScope }),
            ),
            ranks,
          ) ||
          (!currentFeaturedRaw ? selectMatchOfTheWeek(prevResults, ranks) : null)
        : null,
    [
      archived,
      currentFeaturedWorth,
      prevResults,
      hasPrestigeScope,
      ranks,
      currentFeaturedRaw,
    ],
  );
  const featured = archived
    ? currentFeaturedRaw
    : currentFeaturedWorth || prevFeaturedWorth || currentFeaturedRaw;
  const prevPerformances = useMemo(
    () =>
      !archived && !currentPotwWorth && prevWeek
        ? weekPerformances(scopedRows, prevWeek, 60, matchIndex)
        : [],
    [archived, currentPotwWorth, prevWeek, scopedRows, matchIndex],
  );
  const prevPotw = playerOfTheWeek(prevPerformances);
  const usePrevPotw =
    !archived &&
    !currentPotwWorth &&
    Boolean(prevPotw) &&
    (!currentPotw ||
      isPlayerWorthShowing(prevPotw, { hasPrestigeScope }) ||
      prevPotw.gradeZ > currentPotw.gradeZ);
  const performances = usePrevPotw ? prevPerformances : currentPerformances;
  const potw = usePrevPotw ? prevPotw : currentPotw;
  const totals = useMemo(
    () => seasonTotals(scopedRows, f.season),
    [scopedRows, f.season],
  );
  const leaders = useMemo(() => seasonLeaders(totals), [totals]);
  const personalClubs = useMemo(
    () => personalClubIds(research?.data.lists, f.rows, f.season),
    [research?.data.lists, f.rows, f.season],
  );
  const highlights = useMemo(
    () => upcomingHighlights(fixtures, now, scope.ids, ranks, 7, personalClubs),
    [fixtures, now, scopeKey, ranks, personalClubs],
  );
  const streak = useMemo(() => bestWinStreak(progress), [progress]);
  const defences = useMemo(() => bestDefences(progress), [progress]);
  const defence = defences[0];
  const bestOfFeatured = useMemo(
    () =>
      featured
        ? scopedRows
            .filter(
              (r) => r.matchId === featured.id && r.minutes >= 60 && Number.isFinite(r.gradeZ),
            )
            .sort((a, b) => b.gradeZ - a.gradeZ)[0]
        : null,
    [featured, scopedRows],
  );
  const tables = useMemo(() => {
    const order = (id) =>
      TOP_SEVEN_IDS.includes(id) ? TOP_SEVEN_IDS.indexOf(id) : 99;
    return [...progress.values()]
      .filter((t) => t.played > 0 && t.rows.length >= 4)
      .sort(
        (a, b) =>
          order(a.leagueId) - order(b.leagueId) ||
          (competitions.get(a.leagueId)?.name || "").localeCompare(
            competitions.get(b.leagueId)?.name || "",
            "fr",
          ),
      )
      .slice(0, 8);
  }, [progress, competitions]);

  // The Ballon d'Or race takes the stage once the Champions League quarter-final second legs are played.
  const rounds = useResource(
    `home-rounds:${CHAMPIONS_LEAGUE_ID}:${f.season}`,
    () =>
      json(
        `/api/matchdays?competition=${CHAMPIONS_LEAGUE_ID}&season=${encodeURIComponent(f.season)}`,
      )
        .then((d) => d.matches || {})
        .catch(() => ({})),
  );
  const override = params.get("ballondor");
  // The Ballon d'Or blocks show only the STATARENA ranking, never a stand-in list.
  const ranking = useBallonDorRanking(f.season);
  const raceOpen =
    override === "ouvert"
      ? true
      : override === "ferme"
        ? false
        : ballonDorRaceOpen({
            fixtures,
            matches: f.data.matches,
            rounds: rounds.value || {},
          });

  const win =
    biggestWin(results) ||
    (!archived && !currentFeaturedWorth && prevFeaturedWorth
      ? biggestWin(prevResults)
      : null);
  const streakNext =
    streak &&
    highlights
      .filter(
        (h) =>
          h.fixture.home_team.id === streak.id ||
          h.fixture.away_team.id === streak.id,
      )
      .sort((a, b) => a.time - b.time)[0];
  const potwMatch = potw && matchIndex.get(potw.matchId);
  const potwSeason = potw && totals.find((p) => p.playerId === potw.playerId);
  // Each recent grade with its match, for the widget's hover.
  const potwRecent = potw
    ? recentGrades(scopedRows, potw.playerId, f.season).map((row) => ({
        ...row,
        match: matchIndex.get(row.matchId) || null,
      }))
    : [];
  const others = performances
    .filter((p) => p.playerId !== potw?.playerId)
    .slice(0, 9);
  return (
    <OverviewContent
      f={f}
      scope={scope}
      scopeKey={scopeKey}
      competitions={competitions}
      archived={archived}
      now={now}
      model={{
        matchWeek,
        results,
        tables,
        highlights,
        ranks,
        featured,
        bestOfFeatured,
        potw,
        potwMatch,
        potwSeason,
        potwRecent,
        others,
        matchIndex,
        performances,
        leaders,
        streak,
        defences,
        defence,
        win,
        streakNext,
        raceOpen,
        ranking,
        progressValue: seasonProgress(progress),
        hasSeasonPlayers: totals.length > 0,
      }}
    />
  );
}

export default function OverviewPage() {
  const f = useFootball();
  return f.compactMode ? <CompactOverview /> : <LegacyOverview />;
}

function CompactOverview() {
  const f = useFootball(),
    { t } = useI18n(),
    research = useResearch(),
    params = useSearchParams();
  const isArchivedSeason =
    (f.manifest?.defaultSeason && f.season && f.season < f.manifest.defaultSeason) ||
    Boolean(params.get("v"));
  const now = useClock(!isArchivedSeason);
  const scope = homeScope(f, europeFocusIds(f.manifest)),
    scopeKey = compactScope(scope.ids ? [...scope.ids] : null),
    archived =
      archiveSeason(f.season, f.manifest.defaultSeason, now) ||
      Boolean(params.get("v")),
    entries = (research?.data.lists || []).flatMap(
      (list) => list.entries || [],
    ),
    saved = (kind) =>
      [
        ...new Set(
          entries
            .filter((entry) => entry.kind === kind)
            .map((entry) => entry.id),
        ),
      ]
        .sort()
        .slice(0, 100)
        .join(","),
    generation = compactGeneration(f.manifest),
    versionedHome =
      !isExplicitPublication(generation) &&
      f.manifest.capabilities?.versionedReads?.home === true,
    versionedLocal =
      !isExplicitPublication(generation) &&
      f.manifest.capabilities?.versionedReads?.["home-local"] === true,
    common = {
      season: f.season,
      leagues: scopeKey,
      generation,
      archive: archived ? 1 : undefined,
    },
    favourites = { personalTeams: saved("clubs"), personalPlayers: saved("players") },
    country = useHomeCountry(f),
    // Doc "Accueil", two reads: the common read is the same for every visitor of a
    // scope and cached as such; the favourites are a small personal read of their own.
    summary = useCompactRead(
      "home",
      versionedHome ? { ...common, versioned: 1 } : common,
      {
        clock: versionedHome ? parisDay(now) : Math.floor(now / 300_000),
        refreshManifest: f.refreshManifest,
      },
    ),
    personal = useCompactRead(
      "home-favourites",
      { ...common, ...favourites },
      {
        enabled: Boolean(favourites.personalTeams || favourites.personalPlayers),
        clock: Math.floor(now / 300_000),
        refreshManifest: f.refreshManifest,
      },
    );
  // Keep SSR hydration key stable on parisDay(now), while letting an open visible tab
  // revalidate via cheap conditional 304s at intraday kickoff / horizon boundaries.
  const revalidateHome = summary.revalidate;
  useEffect(() => {
    if (!versionedHome || archived || !revalidateHome) return undefined;
    const timer = window.setInterval(() => {
      if (document.visibilityState !== "hidden") revalidateHome().catch(() => {});
    }, 300_000);
    return () => window.clearInterval(timer);
  }, [versionedHome, archived, revalidateHome]);
  // The visitor's country: a common read per country (same for every visitor of it), today's window
  // only. Its matches enter the existing cards (home-priority.js); no card of its own.
  const local = useCompactRead(
    "home-local",
    {
      season: f.season,
      country,
      generation,
      ...(versionedLocal ? { versioned: 1 } : {}),
    },
    {
      enabled:
        Boolean(country) && !archived && supportsCompactRead(f.manifest, "home-local"),
      clock: versionedLocal ? parisDay(now) : Math.floor(now / 300_000),
      refreshManifest: f.refreshManifest,
    },
  );
  // While a newly chosen country's read loads, « À l'affiche » keeps the last country's choice
  // (no blank, no second reorder); « Aucun pays » applies at once.
  const lastLocal = useRef(null);
  const answered =
    local.value?.data?.country === country ? local.value.data : null;
  if (answered) lastLocal.current = answered;
  else if (!country) lastLocal.current = null;
  const shownLocal = !country
    ? null
    : answered || (local.loading ? lastLocal.current : null);
  // The synthesis refreshes in the background: the last one stays on screen, and a failed
  // refresh is tried again a minute later without a word on the page.
  const retrySummary = summary.retry;
  useEffect(() => {
    if (!summary.refreshError || !retrySummary) return undefined;
    const timer = setTimeout(retrySummary, 60_000);
    return () => clearTimeout(timer);
  }, [summary.refreshError, retrySummary]);
  useEffect(() => {
    if (!f.preferencesReady || !research?.ready) return;
    mirrorHomeState({
      preferences: f.preferences, season: f.season,
      personalTeams: saved("clubs").split(",").filter(Boolean),
      personalPlayers: saved("players").split(",").filter(Boolean),
    });
    // The server's home stays masked until the visitor's own is read; a failed read lifts the mask too, so its
    // message and « Réessayer » show (Codex on #268).
    if ((summary.value && !summary.loading) || summary.error)
      delete document.documentElement.dataset.homeBootstrapMismatch;
  }, [f.preferencesReady, research?.ready, f.preferences, f.season, scopeKey, summary.value, summary.loading, summary.error]);
  const override = params.get("ballondor");
  const compactRaceOpen =
    override === "ouvert"
      ? true
      : override === "ferme"
        ? false
        : Boolean(summary.value?.data?.raceOpen);
  const compactRanking = useBallonDorRanking(f.season, compactRaceOpen);
  // Keep a single <Layout> mounted across season/filter loading, error, and ready states
  // so header, navigation, and HomeSettings never unmount on scope changes.
  const renderReady = (value) => {
    const data = value.data,
      currentWeek = fixtureWeek(parisDay(now)),
      hasPeriodContent = Boolean(
        data.results?.length ||
          data.featured ||
          data.potw ||
          data.internationals?.length,
      ),
      pastPeriod = Boolean(
        data.period?.end && data.period.end < currentWeek.start,
      ),
      validPeriod =
        archived ||
        data.period?.start === currentWeek.start ||
        (pastPeriod && (Boolean(data.period?.latest) || hasPeriodContent)),
      matchWeek = !validPeriod
        ? { ...currentWeek, current: true }
        : !archived && pastPeriod && !data.period.latest
          ? { ...data.period, latest: true }
          : data.period,
      results = validPeriod ? data.results || [] : [],
      ranks = new Map(data.ranks || []),
      potw = validPeriod ? data.potw : null,
      others = validPeriod ? data.others || [] : [],
      competitions = competitionIndex(
        f.allCompetitions,
        f.competitions,
        data.competitions || [],
      ),
      mine = personal.value?.data,
      tickerLeagues = localLeagues(
        country,
        competitions.values(),
        answered?.competitions,
      ),
      cardLeagues = localLeagues(
        shownLocal?.country,
        competitions.values(),
        shownLocal?.competitions,
      ),
      localPool = localMatches({
        billboard: data.billboard,
        local: shownLocal,
        window: data.billboardWindow,
        scopeIds: scope.chosen ? scope.ids : null,
        leagues: cardLeagues,
      }),
      highlights = chooseUpcoming({
        editorial: data.highlights || [],
        billboard: data.billboard,
        favourites: mine?.favourites,
        matches: mine?.upcoming,
        rules: data.rules,
        now,
        local: localPool,
        priority: priorityOf(f.preferences?.homePriority),
      }),
      tickerUpcoming = archived
        ? null
        : { billboard: data.billboard, matches: mine?.upcoming, local: localPool, window: data.billboardWindow };
    return (
      <OverviewContent
        bare
        f={f}
        scope={scope}
        scopeKey={scopeKey}
        competitions={competitions}
        archived={archived}
        now={now}
        country={country}
        countryLeagues={tickerLeagues}
        model={{
          ...data,
          matchWeek,
          results,
          internationals: validPeriod ? data.internationals || [] : [],
          ranks,
          featured: validPeriod ? data.featured : null,
          bestOfFeatured: validPeriod ? data.bestOfFeatured : null,
          potw,
          others,
          performances: [potw, ...others].filter(Boolean),
          matchIndex: new Map(
            [...results, ...(data.otherMatches || [])].map((match) => [
              match.id,
              match,
            ]),
          ),
          win: validPeriod ? data.win : null,
          tables: data.tables || [],
          highlights,
          tickerUpcoming,
          yourPlayers: mine?.yourPlayers || [],
          streakNext:
            data.streakNext?.time >= now ? data.streakNext : null,
          leaders: data.leaders || {
            goals: [],
            assists: [],
            clinical: [],
            wasteful: [],
          },
          defences: data.defences || [],
          defence: data.defences?.[0],
          progressValue: data.seasonProgress,
          ranking: compactRanking,
          raceOpen: compactRaceOpen,
        }}
      />
    );
  };
  return (
    <Layout
      path="/"
      title={t("nav.home")}
      hideHeading
      className="home-page"
      loader={<HomeSkeleton />}
    >
      {summary.loading || summary.error ? (
        <>
          <h1 className="sr-only">{t("nav.home")}</h1>
          <div className="home-toolbar">
            <div className="home-section-head" aria-hidden="true">
              {summary.loading && (
                <span
                  className="skeleton-line"
                  style={{ width: "min(250px, 60vw)", height: "1.2em" }}
                />
              )}
            </div>
            <div className="home-toolbar-filters">
              <Suspense fallback={null}>
                <HomeSettings f={f} />
              </Suspense>
            </div>
          </div>
          <AsyncState
            resource={summary}
            loading={<HomeSkeleton toolbar={false} />}
          >
            {() => null}
          </AsyncState>
        </>
      ) : (
        <AsyncState
          resource={summary}
          loading={<HomeSkeleton />}
        >
          {renderReady}
        </AsyncState>
      )}
    </Layout>
  );
}

function OverviewContent({
  bare = false,
  f,
  scope,
  scopeKey,
  competitions,
  archived,
  now,
  model,
  country = null,
  countryLeagues = null,
}) {
  const { lang, t } = useI18n();
  // The visitor's favourites (every list; on the server, the home cookie's): effects 1, 2, 5.
  const research = useResearch();
  const favourites = useMemo(() => favouriteSets(research?.data.lists), [research?.data.lists]);
  const {
    matchWeek,
    results,
    internationals = [],
    tables,
    highlights,
    ranks,
    featured,
    bestOfFeatured,
    potw,
    potwMatch,
    potwSeason,
    potwRecent,
    others,
    matchIndex,
    performances,
    leaders,
    streak,
    defences,
    defence,
    win,
    streakNext,
    raceOpen,
    ranking,
    progressValue,
    hasSeasonPlayers,
    yourPlayers,
    tickerUpcoming = null,
  } = model;
  if (
    !results.length &&
    !featured &&
    !potw &&
    !tables.length &&
    !highlights.length &&
    !hasSeasonPlayers
  ) {
    const emptyBody = (
      <>
        {bare && (
          <div className="home-toolbar">
            <h1 className="page-title">{t("nav.home")}</h1>
            <div className="home-toolbar-filters">
              <Suspense fallback={null}>
                <HomeSettings f={f} />
              </Suspense>
            </div>
          </div>
        )}
        <Empty>
          {archived
            ? t("home.emptyArchived")
            : t("home.emptyCurrent")}{" "}
          {f.season !== f.manifest.defaultSeason && (
            <Link
              className="inline-link"
              href={f.href("/", {
                season: f.manifest.defaultSeason,
                league: "",
              })}
              prefetch={false}
            >
              {t("home.viewCurrentSeason")}
            </Link>
          )}
        </Empty>
        <PageFeedback entityType="overview" fallbackPath="/" />
      </>
    );
    return bare ? (
      emptyBody
    ) : (
      <Layout
        path="/"
        title={t("nav.home")}
        actions={
          <Suspense fallback={null}>
            <HomeSettings f={f} />
          </Suspense>
        }
      >
        {emptyBody}
      </Layout>
    );
  }
  // « Course au titre » (effect 2): the first favourite club's league, else the country's, else Ligue 1.
  const initialTable = titleRaceOpening(tables, competitions, {
    favouriteClubs: favourites.order.clubs,
    matches: [...results, ...(highlights || [])],
    clubCountries: f.manifest?.clubCountries,
    country,
  });
  const hasWeekSummary = Boolean(potw || win);
  const hasFinishing =
    leaders.clinical.length > 0 || leaders.wasteful.length > 0;
  const hasScorers = leaders.goals.length > 0 || leaders.assists.length > 0;
  const seasonCards =
    Number(hasFinishing) +
    Number(hasScorers) +
    Number(Boolean(streak || defence));
  const seasonSpan = (usual) =>
    seasonCards === 1
      ? "home-span-12"
      : seasonCards === 2
        ? "home-span-6"
        : usual;

  const content = (
    <>
      <h1 className="sr-only">{t("nav.home")}</h1>
      {/* The week's title and the season/competition filters share one row. */}
      <div className="home-toolbar">
        {matchWeek && (
          <div className="home-section-head">
            <h2>
              {archived
                ? t("home.archivesSeason", { season: f.season })
                : matchWeek.latest
                  ? t("home.latestWeek")
                  : t("home.currentWeek")}
              <span>
                {weekPeriodLabel(matchWeek, lang)}
              </span>
            </h2>
          </div>
        )}
        <div className="home-toolbar-filters">
          <Suspense fallback={null}>
            <HomeSettings f={f} />
          </Suspense>
        </div>
      </div>
      {!results.length &&
        !internationals.length &&
        !featured &&
        !potw &&
        !archived && (
        <p className="home-meta" role="status">
          {t("home.noMatchesWeek")}
        </p>
      )}
      {results.length > 0 && !performances.length && (
        <p className="home-meta" role="status">
          {t("home.noEligibleGrade")}
        </p>
      )}
      <HomeTicker
        results={results}
        internationals={internationals}
        ranks={ranks}
        competitions={competitions}
        period={matchWeek}
        localLeagues={countryLeagues}
        priority={priorityOf(f.preferences?.homePriority)}
        favourites={favourites.clubs}
        upcoming={tickerUpcoming}
        now={now}
      />
      <div className="home-bento">
        {featured && (
          <div className={hasWeekSummary ? "home-span-8" : "home-span-12"}>
            <MatchOfTheWeek
              match={featured}
              ranks={ranks}
              competition={competitions.get(leagueOf(featured))}
              bestPlayer={bestOfFeatured}
              period={matchWeek}
            />
          </div>
        )}
        {hasWeekSummary && (
          <div
            className={`home-stack ${featured ? "home-span-4" : "home-span-12"}`}
          >
            <PlayerOfTheWeek
              performance={potw}
              match={potwMatch}
              season={potwSeason}
              recent={potwRecent}
              period={matchWeek}
            />
            <NumberOfTheWeek
              win={win}
              competition={win && competitions.get(leagueOf(win.match))}
              period={matchWeek}
            />
          </div>
        )}
        {raceOpen && ranking?.length >= 3 && (
          <div className="home-span-12">
            <BallonDorRace ranking={ranking} />
          </div>
        )}
        {tables.length > 0 && (
          <div className={highlights.length ? "home-span-7" : "home-span-12"}>
            <TitleRace
              key={`${scopeKey}:${f.season}:${country || ""}:${initialTable || ""}`}
              tables={tables}
              competitions={competitions}
              initial={initialTable}
            />
          </div>
        )}
        {highlights.length > 0 && (
          <div className={tables.length ? "home-span-5" : "home-span-12"}>
            <NextMatches
              highlights={highlights}
              ranks={ranks}
              competitions={competitions}
              now={now}
            />
          </div>
        )}
        {hasFinishing && (
          <div className={seasonSpan("home-span-5")}>
            <Finishing
              leaders={leaders}
              favourites={favourites.players}
              scopeIds={scope.ids ? [...scope.ids] : null}
            />
          </div>
        )}
        {hasScorers && (
          <div className={seasonSpan("home-span-4")}>
            <SeasonScorers
              leaders={leaders}
              favourites={favourites.players}
              scopeIds={scope.ids ? [...scope.ids] : null}
            />
          </div>
        )}
        {(streak || defence) && (
          <div className={`${seasonSpan("home-span-3")} home-stack`}>
            <WinStreak
              streak={streak}
              competitions={competitions}
              next={streakNext}
              now={now}
            />
            <BestDefence
              defence={defence}
              contenders={defences.slice(1)}
              competitions={competitions}
            />
          </div>
        )}
        {!(raceOpen && ranking?.length >= 3) && (
          <div className="home-span-12">
            <BallonDorTeaser
              progress={progressValue}
              ranking={ranking}
              raceOpen={raceOpen}
            />
          </div>
        )}
        {yourPlayers?.length > 0 && (
          <div className={others.length > 0 ? "home-span-6" : "home-span-12"}>
            <YourPlayers players={yourPlayers} period={matchWeek} now={now} />
          </div>
        )}
        {others.length > 0 && (
          <div className={yourPlayers?.length > 0 ? "home-span-6" : "home-span-12"}>
            <AlsoShone
              performances={others}
              matches={matchIndex}
              period={matchWeek}
            />
          </div>
        )}
      </div>
      <PageFeedback entityType="overview" fallbackPath="/" />
    </>
  );
  return bare ? (
    content
  ) : (
    <Layout
      path="/"
      title={t("nav.home")}
      hideHeading
      className="home-page"
      loader={<HomeSkeleton />}
    >
      {content}
    </Layout>
  );
}
