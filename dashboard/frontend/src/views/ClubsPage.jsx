"use client";
import "../team-pages.css";
import { useSearchParams } from "next/navigation";
import Link from "next/link";
import React, {
  useDeferredValue,
  useState,
  useMemo,
  useEffect,
  useLayoutEffect,
  useRef,
  lazy,
  Suspense,
} from "react";
import Icon from "../components/Icon.jsx";
import Layout from "../components/Layout.jsx";
import ClubSkeleton from "../components/ClubSkeleton.jsx";
import { CompetitionPicker } from "../components/CompetitionPicker.jsx";
import SeasonSelect from "../components/SeasonSelect.jsx";
import SelectPill from "../components/SelectPill.jsx";
import { FootballContext, useFootball } from "../hooks/FootballContext.jsx";
import { Media, Pager, Empty, Skeleton } from "../components/UI.jsx";
const ClubScoutProfile = lazy(
  () => import("../components/ClubScoutProfile.jsx"),
);
import StandingsClubProfile from "../components/StandingsClubProfile.jsx";
import { ResearchLists, useHasSaved } from "../components/ResearchUI.jsx";
import usePreselect from "../hooks/usePreselect.js";
import { clubsCountry } from "../services/preference-effects.js";
import { fixtureClub } from "../services/club-fixtures.js";
import { useResource } from "../services/resources.js";
import useCompactRead from "../hooks/useCompactRead.js";
import useDebouncedValue from "../hooks/useDebouncedValue.js";
import {
  compactGeneration,
  compactScope,
  directoryScopeIds,
} from "../services/compact-reads.js";
import { isExplicitPublication } from "../services/publication-change.js";
import { normalizeText, number } from "../services/format.js";
import {
  countryLabel,
  competitionCountry,
  orderedCompetitions,
} from "../services/competition-selector.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import { localizeCountry } from "../i18n/countries.js";
const EMPTY_FIXTURES = [];
// A viewport resize must not discard a server page and fetch it again at a
// different size. Twenty-four cards fit both three- and four-column grids.
const DIRECTORY_PAGE_SIZE = 24;

// A page fills the viewport with whole rows of cards (never fewer than
// DIRECTORY_PAGE_SIZE, so phones still scroll a full page). Measured from the
// summary line above the grid, so loading notices between them do not change
// the size and re-trigger the read.
const CARD_HEIGHT = 66;
function useDirectoryCapacity(gridRef, anchorRef, active, scope) {
  const [layout, setLayout] = useState({ capacity: null, height: undefined });
  useLayoutEffect(() => {
    if (!active || !gridRef.current || !anchorRef.current) return;
    const grid = gridRef.current,
      anchor = anchorRef.current;
    const measure = () => {
      const style = getComputedStyle(grid);
      const columns = Math.max(
        1,
        style.gridTemplateColumns.split(" ").filter(Boolean).length,
      );
      const gap = parseFloat(style.rowGap) || 0;
      const height =
        grid.firstElementChild?.getBoundingClientRect().height || CARD_HEIGHT;
      const top =
        anchor.getBoundingClientRect().bottom +
        (parseFloat(getComputedStyle(anchor).marginBottom) || 0);
      // Reserve the pager, its margin and a small bottom gutter.
      const available = window.innerHeight - top - 64;
      const rows = Math.max(
        Math.ceil(DIRECTORY_PAGE_SIZE / columns),
        Math.floor((available + gap) / (height + gap)),
      );
      const capacity = Math.min(100, columns * rows);
      const shownRows = Math.ceil(capacity / columns);
      const pageHeight = shownRows * height + (shownRows - 1) * gap;
      setLayout((previous) =>
        previous.capacity === capacity && previous.height === pageHeight
          ? previous
          : { capacity, height: pageHeight },
      );
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(grid);
    window.addEventListener("resize", measure);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, [gridRef, anchorRef, active, scope]);
  return layout;
}

function ClubsViewSwitch({ saved = false, savedFirst = false, href }) {
  const { t } = useI18n();
  const tabs = [
    ["explore", t("clubs.explore"), !saved],
    ["saved", t("clubs.myClubs"), saved],
  ];
  if (savedFirst) tabs.reverse();
  return (
    <nav className="matches-view-switch" aria-label={t("clubs.viewAria")}>
      {tabs.map(([view, label, current]) => (
        <Link prefetch={false}
          key={view}
          href={href("/clubs/", { clubsView: view })}
          aria-current={current ? "page" : undefined}
        >
          {label}
        </Link>
      ))}
    </nav>
  );
}

export default function ClubsPage() {
  const f = useFootball(),
    { lang, locale, t } = useI18n(),
    [query, setQuery] = useState(""),
    [competitionId, setCompetitionId] = useState("all"),
    [paging, setPaging] = useState({ key: "", page: 1 });
  const params = useSearchParams(),
    id = params.get("id"),
    hasSavedClubs = useHasSaved("clubs");
  const manifestCountries = useMemo(() => {
    const scopeIds = directoryScopeIds(f.manifest, f.season, f.focus);
    const scopeSet = scopeIds ? new Set(scopeIds) : null;
    const set = new Set();
    for (const c of f.manifest?.competitions || []) {
      if (scopeSet && !scopeSet.has(c.id)) continue;
      if (c.country && !["UEFA", "INT", "INT-2", "FIFA"].includes(c.country)) {
        set.add(c.country);
      }
    }
    return set;
  }, [f.manifest, f.season, f.focus]);
  // Apply homeCountry preselection synchronously before the first /api/read/clubs fetch
  // whenever manifest countries already confirm the visitor's country is in scope.
  const initialCountry = (() => {
    const candidate = clubsCountry(f.preferences?.homeCountry);
    return candidate && manifestCountries.has(candidate) ? candidate : "all";
  })();
  const [country, setCountry] = useState(initialCountry);
  const clubLeague = params.get("clubLeague") || "",
    clubLeagueName = params.get("clubLeagueName") || "",
    clubSeason = params.get("clubSeason") || "",
    clubTeam = params.get("clubTeam") || "";
  const fromStandings = Boolean(clubLeague && clubSeason && clubTeam);
  const gridRef = useRef(null),
    summaryRef = useRef(null);
  const search = normalizeText(useDeferredValue(query)),
    remoteQuery = useDebouncedValue(search),
    savedView =
      params.get("clubsView") === "saved" ||
      (!params.get("clubsView") && hasSavedClubs),
    directoryView = !id && !savedView && !fromStandings,
    layout = { capacity: DIRECTORY_PAGE_SIZE, height: undefined },
    remoteKey = [
      f.season,
      f.focus,
      remoteQuery,
      country,
      competitionId,
      DIRECTORY_PAGE_SIZE,
    ].join("|"),
    generation = compactGeneration(f.manifest),
    versionedClubs =
      !isExplicitPublication(generation) &&
      f.manifest.capabilities?.versionedReads?.clubs === true,
    preselectionReady = f.preferencesReady !== false,
    directory = useCompactRead(
      "clubs",
      {
        season: f.season,
        leagues: compactScope(directoryScopeIds(f.manifest, f.season, f.focus)),
        generation,
        ...(versionedClubs ? { versioned: 1 } : {}),
        q: remoteQuery,
        country: country === "all" ? undefined : country,
        competition: competitionId === "all" ? undefined : competitionId,
        page: paging.key === remoteKey ? paging.page : 1,
        limit: DIRECTORY_PAGE_SIZE,
      },
      {
        enabled: f.compactMode && directoryView && preselectionReady,
        refreshManifest: f.refreshManifest,
      },
    );
  const localClubs = useMemo(() => {
    const map = new Map();
    const competitions = new Map(f.data.competitions.map((c) => [c.id, c]));
    for (const m of f.data.matches)
      for (const side of ["home", "away"]) {
        const t = m[side];
        const leagueCountry = competitions.get(m.leagueId)?.country;
        const domestic =
          leagueCountry &&
          !["UEFA", "INT", "INT-2", "FIFA"].includes(leagueCountry);
        if (!map.has(t.id))
          map.set(t.id, {
            ...t,
            league: m.league,
            count: 0,
            competitionCounts: {},
            country:
              f.manifest.clubCountries?.[t.id] ||
              (domestic ? leagueCountry : "unknown"),
          });
        if (domestic && map.get(t.id).country === "unknown")
          map.get(t.id).country = leagueCountry;
        map.get(t.id).count++;
        const counts = map.get(t.id).competitionCounts;
        counts[m.leagueId] = (counts[m.leagueId] || 0) + 1;
      }
    return [...map.values()]
      .sort((a, b) => a.name.localeCompare(b.name))
      .map((club) => ({ ...club, search: normalizeText(club.name) }));
  }, [f.data, f.manifest.clubCountries]);
  const remoteDirectory = f.compactMode && !id,
    clubs = remoteDirectory ? directory.value?.data.clubs || [] : localClubs;
  const countries = useMemo(
    () =>
      [
        ...new Set(
          remoteDirectory
            ? directory.value?.data.facets.countries || []
            : clubs.map((c) => c.country),
        ),
      ].sort((a, b) =>
        a === "unknown"
          ? 1
          : b === "unknown"
            ? -1
            : localizeCountry(countryLabel(a), lang).localeCompare(localizeCountry(countryLabel(b), lang), locale),
      ),
    [clubs, remoteDirectory, directory.value, lang, locale],
  );
  const activeCountry = countries.includes(country) ? country : "all";
  // Effect 12: the directory's country filter starts on the visitor's country (not « Aucun pays »).
  const preselectOptions = useMemo(
    () => (countries.length ? new Set(countries) : manifestCountries),
    [countries, manifestCountries],
  );
  usePreselect("clubs", {
    ready: Boolean(f.preferencesReady && directoryView && preselectOptions.size),
    candidate: clubsCountry(f.preferences?.homeCountry),
    inUrl: false,
    options: preselectOptions,
    current: country,
    apply: setCountry,
  });
  const competitions = useMemo(() => {
    const represented = new Set(
      remoteDirectory
        ? directory.value?.data.facets.competitionIds || []
        : clubs.flatMap((club) => Object.keys(club.competitionCounts)),
    );
    return orderedCompetitions(
      f.data.competitions.filter(
        (competition) =>
          represented.has(competition.id) &&
          (activeCountry === "all" ||
            competitionCountry(competition) === activeCountry),
      ),
    );
  }, [
    clubs,
    f.data.competitions,
    activeCountry,
    remoteDirectory,
    directory.value,
  ]);
  const activeCompetition = competitions.find((c) => c.id === competitionId);
  const activeCompetitionId = activeCompetition?.id || "all";
  const localSelected = useMemo(
    () =>
      clubs.find((club) => club.id === id) ||
      fixtureClub(f.data.fixtures, id, f.manifest.clubCountries, f.allCatalog),
    [clubs, f.data.fixtures, f.manifest.clubCountries, f.allCatalog, id],
  );
  const hasLeagueFixtures = useMemo(
    () =>
      (f.data.fixtures || []).some(
        (match) =>
          (match.league?.id || match.leagueId) === clubLeague &&
          (match.home_team?.id === id || match.away_team?.id === id),
      ),
    [f.data.fixtures, id, clubLeague],
  );
  const loadFixtures = Boolean(
    id &&
    !hasLeagueFixtures &&
    fromStandings &&
    /^l_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(clubLeague),
  );
  const additional = useResource(
    `club-fixtures:${clubLeague}:${clubSeason}`,
    async () => {
      const query = new URLSearchParams({ season: clubSeason, status: "all" });
      const response = await f.client.request(
        `leagues/${clubLeague}/matches?${query}`,
      );
      return (response.data?.matches || []).map((match) => ({
        ...match,
        season: match.season || clubSeason,
        league: match.league || { id: clubLeague, name: clubLeagueName },
      }));
    },
    loadFixtures,
  );
  const extraFixtures = additional.value || EMPTY_FIXTURES;
  const found =
    localSelected ||
    fixtureClub(extraFixtures, id, f.manifest.clubCountries, f.allCatalog);
  // A season where the club played no match keeps its page (its profile says the season is
  // empty), never the directory: named as it was in the season the visitor came from.
  const [lastClub, setLastClub] = useState(null);
  useEffect(() => {
    if (found)
      setLastClub((last) =>
        last?.id === found.id && last.name === found.name ? last : found,
      );
  }, [found]);
  const selected =
    found ||
    (!fromStandings && /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id || "")
      ? lastClub?.id === id
        ? lastClub
        : { id }
      : null);
  const profileData = useMemo(
    () =>
      extraFixtures.length
        ? {
            ...f.data,
            fixtures: [...(f.data.fixtures || []), ...extraFixtures],
          }
        : f.data,
    [f.data, extraFixtures],
  );
  const profileContext = useMemo(
    () =>
      profileData === f.data
        ? f
        : Object.assign(Object.create(f), { data: profileData }),
    [f, profileData],
  );
  const visible = useMemo(
      () =>
        remoteDirectory
          ? clubs
          : clubs.filter(
              (c) =>
                c.search.includes(search) &&
                (activeCountry === "all" || c.country === activeCountry) &&
                (activeCompetitionId === "all" ||
                  c.competitionCounts[activeCompetitionId] > 0),
            ),
      [clubs, search, activeCountry, activeCompetitionId, remoteDirectory],
    ),
    capacity = pageSize,
    pageKey = [
      f.season,
      f.focus,
      search,
      activeCountry,
      activeCompetitionId,
      capacity,
    ].join("|"),
    pages = remoteDirectory
      ? directory.value?.pagination.pages || 1
      : Math.max(1, Math.ceil(visible.length / capacity)),
    current = remoteDirectory
      ? directory.value?.pagination.page || 1
      : paging.key === pageKey && paging.data === f.data
        ? Math.min(paging.page, pages)
        : 1,
    shown = remoteDirectory
      ? visible
      : visible.slice((current - 1) * capacity, current * capacity),
    visibleTotal = remoteDirectory
      ? directory.value?.pagination.total || 0
      : visible.length;
  useEffect(() => {
    if (!remoteDirectory) setPaging({ key: pageKey, data: f.data, page: 1 });
  }, [pageKey, f.data, remoteDirectory]);
  return (
    <Layout
      path="/clubs/"
      title={t("nav.clubs")}
      hideHeading={Boolean(selected)}
      className={selected ? "team-page club-page" : ""}
      loader={id ? <ClubSkeleton /> : undefined}
    >
      {selected ? (
        <>
          <FootballContext.Provider value={profileContext}>
            <Suspense
              fallback={<ClubSkeleton label={t("clubs.loadingProfile")} />}
            >
              <ClubScoutProfile
                key={selected.id}
                clubId={selected.id}
                club={selected}
                backHref={f.href("/clubs/", { clubView: "", clubScope: "", vs: "" })}
              />
            </Suspense>
          </FootballContext.Provider>
        </>
      ) : fromStandings ? (
        loadFixtures && additional.loading ? (
          <Skeleton data-page-loading="" label={t("clubs.loadingTeam")} />
        ) : (
          <StandingsClubProfile
            leagueId={clubLeague}
            leagueName={clubLeagueName}
            season={clubSeason}
            name={clubTeam}
            cup={params.get("clubCup") === "1"}
          />
        )
      ) : params.get("clubsView") === "saved" ||
        (!params.get("clubsView") && hasSavedClubs) ? (
        <>
          <ClubsViewSwitch saved savedFirst={hasSavedClubs} href={f.href} />
          <ResearchLists kind="clubs" />
        </>
      ) : (
        <>
          <ClubsViewSwitch savedFirst={hasSavedClubs} href={f.href} />
          <div className="clubs-toolbar club-directory-toolbar">
            <label className="home-settings-search club-directory-search">
              <Icon name="search" />
              <input
                placeholder={t("clubs.searchPlaceholder")}
                type="search"
                aria-label={t("clubs.searchAria")}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </label>
            <div className="filter-rail">
              <SelectPill
                className="club-directory-select"
                icon="globe"
                label={t("clubs.countryAria")}
                value={activeCountry}
                searchable
                options={[
                  { value: "all", label: t("clubs.allCountries") },
                  ...countries.map((value) => ({
                    value,
                    label:
                      value === "unknown"
                        ? t("clubs.unknownCountry")
                        : localizeCountry(countryLabel(value), lang),
                  })),
                ]}
                onChange={(val) => {
                  setCountry(val);
                  setCompetitionId("all");
                }}
              />
              <CompetitionPicker
                label={t("clubs.competitionAria")}
                competitions={competitions}
                value={activeCompetitionId}
                onChange={setCompetitionId}
              />
              <SeasonSelect
                value={f.season}
                seasons={f.manifest.seasons.map(({ id }) => id)}
                onChange={(season) => {
                  setQuery("");
                  setCountry("all");
                  setCompetitionId("all");
                  f.changeSeason(season);
                }}
              />
            </div>
          </div>
          <div
            ref={summaryRef}
            className="club-directory-summary"
            role="status"
            aria-live="polite"
          >
            <span>
              {remoteDirectory && search !== remoteQuery
                ? t("ui.searching")
                : t(pluralKey("clubs.clubCount", visibleTotal), {
                    count: number(visibleTotal),
                  })}
            </span>
            {(query ||
              activeCountry !== "all" ||
              activeCompetitionId !== "all") && (
              <button
                className="filter-reset-button"
                onClick={() => {
                  setQuery("");
                  setCountry("all");
                  setCompetitionId("all");
                }}
              >
                <Icon name="reset" /> {t("ui.reset")}
              </button>
            )}
          </div>
          {remoteDirectory && directory.loading && (
            <Skeleton data-page-loading="" label={t("clubs.loadingClubs")} kind="table" lines={8} />
          )}
          {remoteDirectory && directory.error && (
            <p role="alert">
              {directory.error}{" "}
              <button onClick={directory.retry}>{t("errors.retry")}</button>
            </p>
          )}
          {remoteDirectory && directory.refreshing && (
            <p role="status" className="notice">
              {t("clubs.refreshingClubs")}
            </p>
          )}
          {remoteDirectory && directory.refreshError && (
            <p role="status" className="notice notice-warning">
              {t("ui.lastPublicationShown")}{" "}
              <button onClick={directory.retry}>{t("errors.retry")}</button>
            </p>
          )}
          <div
            className="competition-grid directory-grid club-directory-grid"
            ref={gridRef}
            style={{ minHeight: pages > 1 ? layout.height : undefined }}
          >
            {shown.map((c) => {
              const count = activeCompetition
                ? c.competitionCounts[activeCompetitionId]
                : c.count;
              return (
                <Link prefetch={false}
                  className="competition-card"
                  key={c.id}
                  href={f.href("/clubs/", { id: c.id })}
                >
                  <div className="competition-card-header">
                    <Media name={c.name} url={c.imageUrl} />
                    <div>
                      <h2>{c.name}</h2>
                      <p>
                        {c.country === "unknown"
                          ? activeCompetition?.name || c.league
                          : localizeCountry(countryLabel(c.country), lang) +
                            " · " +
                            (activeCompetition?.name || c.league)}
                      </p>
                    </div>
                  </div>
                  <div className="directory-card-footer">
                    <span>
                      {t(pluralKey("common.match", count), {
                        count: number(count),
                      })}
                    </span>
                    <Icon name="arrow" />
                  </div>
                </Link>
              );
            })}
          </div>
          {!visible.length &&
            !(remoteDirectory && (directory.loading || directory.error)) && (
              <Empty>{t("clubs.emptyFiltered")}</Empty>
            )}
          <Pager
            page={current}
            total={pages}
            label={t("clubs.paginationAria")}
            onChange={(page) =>
              setPaging({
                key: remoteDirectory ? remoteKey : pageKey,
                data: f.data,
                page,
              })
            }
          />
        </>
      )}
    </Layout>
  );
}
