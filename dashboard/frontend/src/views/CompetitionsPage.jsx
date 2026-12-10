"use client";
import "../competitions-pills.css";
import { useSearchParams } from "next/navigation";
import { useStaticQuery, useStaticRender } from "../hooks/useStaticRender.js";
import { BRAND_NAME } from "../brand-config.js";
import BackLink from "../components/BackLink.jsx";
import Link from "next/link";
import React, { useState, useEffect, useMemo } from "react";
import Icon from "../components/Icon.jsx";
import Layout from "../components/Layout.jsx";
import { useCompetitionOptionGroups } from "../components/CompetitionOptions.jsx";
import SelectPill from "../components/SelectPill.jsx";
import CompetitionSkeleton from "../components/CompetitionSkeleton.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { Card, Segments, Empty } from "../components/UI.jsx";
import { useResource } from "../services/resources.js";
import {
  cupIndex as loadCupIndex,
  servesCupWorkerIndex,
} from "../services/catalog-client.js";
import CupCompetition from "../components/CupCompetition.jsx";
import NationsCompetition from "../components/NationsCompetition.jsx";
import PageFeedback from "../components/PageFeedback.jsx";
import { inEuropeFocus } from "../../../shared/competition-scope.js";
import {
  WORLD_CUP_ID,
  WORLD_CUP_ARCHIVE_ID,
  awaitsCupIndex,
  findCompetition,
  mergeCupCatalog,
  competitionEditions,
  editionView,
} from "../services/cup-catalog.js";
import {
  FEATURED_EUROPE_IDS,
  FEATURED_LEAGUE_IDS,
  orderedFeatured,
  orderedCompetitions,
  mergeCompetitionSeasons,
} from "../services/competition-selector.js";
import {
  PREFERRED_COMPETITION_KEY,
  localeCountry,
} from "../services/competition-standings.js";
import {
  fetchVisitorCountry,
  readCachedVisitorCountry,
} from "../services/visitor-country.js";
import { writePreferredCompetition } from "../services/local-preferences.js";
import { openingCompetition } from "../services/preference-effects.js";
import useFavourites from "../hooks/useFavourites.js";
import { useResearch } from "../hooks/ResearchContext.jsx";
import { preferencesChanged } from "../services/user-preferences.js";
import CompetitionEdition from "../components/CompetitionEdition.jsx";
import { CompetitionSwitcher } from "../components/CompetitionPicker.jsx";
import { EditionPageProvider } from "../components/EditionHeader.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
export function SupplementalPanel({
  data: value,
  id = "",
  kind = "results",
  onId = () => {},
  onKind = () => {},
}) {
  const { t } = useI18n();
  const groups = useCompetitionOptionGroups(value.competitions, {
    valueKey: "folder",
  });
  const selected = value.competitions.find((c) => c.folder === id),
    rows = selected?.[kind] || [];
  return (
    <Card title={t("competitions.otherLeaguesCups")}>
      <p>{t("competitions.supplementalNote")}</p>
      <div className="select-field">
        <span>{t("ui.competition")}</span>
        <SelectPill
          label={t("ui.competition")}
          value={id}
          options={[{ value: "", label: t("ui.choose") }]}
          groups={groups}
          searchable
          onChange={onId}
        />
      </div>
      {selected && (
        <>
          <Segments
            value={kind}
            onChange={onKind}
            label={t("competitions.supplementalAria")}
            items={[
              ["results", t("calendar.results")],
              ["fixtures", t("nav.calendar")],
              ["goals", t("home.goals")],
            ]}
          />
          <div className="table-scroll">
            {rows.length ? (
              <table className="data-table">
                <thead>
                  <tr>
                    {Object.keys(rows[0]).map((k) => (
                      <th key={k}>{k}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r, i) => (
                    <tr key={i}>
                      {Object.keys(rows[0]).map((k) => (
                        <td key={k}>
                          {r[k] === null ||
                          r[k] === undefined ||
                          r[k] === "" ? (
                            <span className="missing-value">—</span>
                          ) : (
                            String(r[k])
                          )}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <Empty>{t("competitions.noData")}</Empty>
            )}
          </div>
        </>
      )}
    </Card>
  );
}
// A cup edition's views in its address, in the site's words.
const VIEW_OF_PARAM = {
  tableau: "bracket",
  groupes: "groups",
  classement: "standings",
  matchs: "matches",
  joueurs: "players",
  projection: "projection",
};
const PARAM_OF_VIEW = {
  bracket: "tableau",
  groups: "groupes",
  standings: "classement",
  matches: "matchs",
  players: "joueurs",
  projection: "projection",
};

function availableView(id, edition, view) {
  if (!view) return "";
  const firstView = editionView({ id, edition });
  if (
    firstView === "matchs" ||
    (firstView === "groupes" && view !== "matchs" && view !== "tableau")
  )
    return firstView;
  return view;
}

export default function CompetitionsPage() {
  const f = useFootballData();
  const { t } = useI18n();
  const research = useResearch(),
    favourites = useFavourites();
  // While the static page hydrates, the address its HTML was made with (GH #443): none on the directory's page,
  // the id alone on a competition's own (listing-route.jsx; the proxy sends there only an address that asks for
  // nothing more: no edition, view, team or season). Then the real address.
  const params = useStaticQuery(useSearchParams());
  const id = params.get("id");
  const requestedEdition = params.get("edition") || "";
  // A cup edition's view and the team followed through it (a nation's tile leads here) are in the address.
  const viewParam = params.get("view") || "";
  const followed = params.get("team") || "";
  // § 82: the row of ten cards and the « Toutes les compétitions » page gave way to the bar's panel of tiles.
  const openSeason = "";
  const [choice, setChoice] = useState({
    ready: false,
    saved: null,
    country: null,
  });
  useEffect(() => {
    let saved = null;
    try {
      saved = window.localStorage.getItem(PREFERRED_COMPETITION_KEY);
    } catch {}
    if (saved) {
      setChoice({ ready: true, saved, country: null });
      return;
    }
    const cached = readCachedVisitorCountry();
    // Shown at once: the country kept from an earlier visit, else the browser language's.
    setChoice({
      ready: true,
      saved: null,
      country:
        cached.country ||
        localeCountry(navigator.languages || [navigator.language]),
    });
    if (cached.country && cached.fresh) return undefined;
    // The hosting's country is kept for the next visit: what is shown now never changes.
    const controller = new AbortController();
    fetchVisitorCountry({ signal: controller.signal });
    return () => controller.abort();
  }, []);
  // The archived catalogue corrects a few provider country codes even while
  // the full season is still loading (for example Turkey's 1. Lig).
  const referenceCountries = useMemo(() => {
    const countries = new Map();
    for (const season of f.manifest.seasons) {
      for (const chunk of season.chunks) {
        for (const competition of chunk.competitions || []) {
          if (
            competition.id &&
            competition.country &&
            !countries.has(competition.id)
          )
            countries.set(competition.id, competition.country);
        }
      }
    }
    return countries;
  }, [f.manifest]);
  const legacyCupIndex = useResource("supplemental-cup-index", () =>
    loadCupIndex("supplemental"),
  );
  const workerCupIndex = useResource(
    "cup-worker-index",
    () => loadCupIndex("worker"),
    servesCupWorkerIndex(f.manifest),
  );
  const cupIndex = workerCupIndex.value?.competitions?.length
    ? workerCupIndex
    : legacyCupIndex;
  const catalogSource = f.allCatalog || f.catalog;
  const nativeCatalog = useMemo(
    () =>
      catalogSource.map((c) => ({
        ...c,
        country: referenceCountries.get(c.id) || c.country,
        seasons: mergeCompetitionSeasons(
          c.seasons || [],
          f.manifest.seasons.flatMap((s) =>
            s.chunks
              .filter((chunk) => chunk.leagueId === c.id)
              .flatMap(
                (chunk) =>
                  chunk.competitions?.find((item) => item.id === c.id)?.seasons ||
                  chunk.meta?.catalogSeasons ||
                  chunk.meta?.seasons ||
                  [],
              ),
          ),
        ),
      })),
    [catalogSource, referenceCountries, f.manifest.seasons],
  );
  const expandedCatalog = useMemo(
    () =>
      mergeCupCatalog(
        nativeCatalog,
        cupIndex.value,
        workerCupIndex.value?.native,
      ),
    [nativeCatalog, cupIndex.value, workerCupIndex.value?.native],
  );
  // § 78: the competitions chosen in the home's bar are this page's row and where it opens, as on the home (the Top 7
  // focus keeps only its own). Nothing chosen, or exactly the Top 7 Europe + UEFA, and the page is as before.
  const { followsHome, catalog, spotlight } = useMemo(() => {
    const chosenLeagues = [];
    for (const wanted of f.preferences?.favoriteLeagueIds || []) {
      const competition = findCompetition(expandedCatalog, wanted);
      if (
        competition &&
        !chosenLeagues.includes(competition) &&
        (f.focus !== "europe" || inEuropeFocus(competition))
      )
        chosenLeagues.push(competition);
    }
    const featuredIds = [...FEATURED_LEAGUE_IDS, ...FEATURED_EUROPE_IDS];
    const nextFollowsHome =
      chosenLeagues.length > 0 &&
      !(
        chosenLeagues.length === featuredIds.length &&
        chosenLeagues.every((c) => featuredIds.includes(c.id))
      );
    const nextCatalog = nextFollowsHome
      ? chosenLeagues
      : f.focus === "europe"
        ? expandedCatalog.filter(inEuropeFocus)
        : expandedCatalog;
    const nextSpotlight = nextFollowsHome
      ? [
          ...orderedCompetitions(
            chosenLeagues.filter((c) => !FEATURED_EUROPE_IDS.includes(c.id)),
          ),
          ...orderedFeatured(chosenLeagues, FEATURED_EUROPE_IDS),
        ]
      : [
          ...orderedCompetitions(orderedFeatured(nextCatalog, FEATURED_LEAGUE_IDS)),
          // The three UEFA cups after the seven leagues, in their own order.
          ...orderedFeatured(nextCatalog, FEATURED_EUROPE_IDS),
        ];
    return { followsHome: nextFollowsHome, catalog: nextCatalog, spotlight: nextSpotlight };
  }, [expandedCatalog, f.preferences?.favoriteLeagueIds, f.focus]);
  // Effects 4 and 11: the saved competition, else the first favourite club's league, else the visitor's country's
  // (homeCountry, not « Aucun pays »), else the detected country / browser language, as before.
  const chosenId =
    id ||
    (choice.ready && f.preferencesReady !== false && research?.ready !== false
      ? openingCompetition(catalog, {
          saved: choice.saved,
          favouriteClubs: favourites.order.clubs,
          clubCountries: f.manifest?.clubCountries,
          homeCountry: f.preferences?.homeCountry,
          detected: choice.country,
        })
      : null);
  // By its own id or the canonical id it answers to (l_v…, VI-30): the URL keeps the id it was asked with.
  const selected = findCompetition(id ? expandedCatalog : catalog, chosenId);
  // The head is the document's: on a competition's own page it names that competition. Another one chosen here
  // (pushState, no request) kept the first one's title and canonical in the tab, the history and a bookmark.
  // While the page shows another competition than its HTML was made for, the head names that one; back on the
  // first, or away from the page, the document's own head returns.
  const servedId = useStaticRender()?.query?.get("id") || "";
  const shownName = id && id !== servedId ? selected?.name || "" : "";
  useEffect(() => {
    if (!servedId || !shownName) return undefined;
    // The <title> node itself, never `document.title`: its setter creates a <title> when there is none. And the
    // served head comes back only where it is still ours: leaving the page by a soft navigation, Next puts the next
    // page's <title> in place before this cleanup runs (/matchs read « Ligue 1 — … », listing-seo.e2e.mjs, P15).
    const node = document.querySelector("title");
    const link = document.querySelector('link[rel="canonical"]');
    const served = { title: node?.textContent ?? null, href: link?.getAttribute("href") ?? null };
    const written = `${shownName} — ${BRAND_NAME}`;
    if (node) node.textContent = written;
    let ownHref = null;
    if (link && served.href) {
      try {
        const own = new URL(served.href, window.location.href);
        own.search = "";
        own.searchParams.set("id", id);
        ownHref = own.href;
        link.setAttribute("href", ownHref);
      } catch {}
    }
    return () => {
      if (node?.isConnected && node.textContent === written && served.title != null) node.textContent = served.title;
      if (link?.isConnected && ownHref && link.getAttribute("href") === ownHref) link.setAttribute("href", served.href);
    };
  }, [servedId, shownName, id]);
  // The bar's lists (§ 82): the page's row (« À la une », or « Mes compétitions » by § 78), then every competition
  // grouped by country, as the former « Toutes les compétitions » page.
  const lists = [
    {
      key: "spotlight",
      label: followsHome ? t("competitions.myCompetitions") : t("competitions.featured"),
      competitions: spotlight,
    },
    {
      key: "all",
      label: t("ui.all"),
      competitions: orderedCompetitions(expandedCatalog),
      grouped: true,
    },
  ];
  useEffect(() => {
    if (
      !id ||
      f.focus !== "europe" ||
      inEuropeFocus(findCompetition(expandedCatalog, id) || { id })
    )
      return;
    const url = new URL(window.location.href);
    url.searchParams.set("focus", "all");
    window.history.replaceState(null, "", url.pathname + url.search);
  }, [id, f.focus]);
  function chooseCompetition(next) {
    writePreferredCompetition(next);
    preferencesChanged();
    setChoice({ ready: true, saved: next, country: null });
    window.history.pushState(
      null,
      "",
      f.href("/competitions/", {
        id: next,
        edition: "",
        // The tab one was on follows to the next competition (§ 84); it gives way there to its first view
        // when that competition has no such tab (CompetitionEdition, CupCompetition).
        view: availableView(next, "", currentView),
        ...(f.focus === "europe" &&
        !inEuropeFocus(
          expandedCatalog.find((c) => c.id === next) || { id: next },
        )
          ? { focus: "all" }
          : {}),
      }),
    );
  }
  const isCup = (competition) =>
    Boolean(
      competition &&
      (competition.source ||
        competition.id === WORLD_CUP_ID ||
        FEATURED_EUROPE_IDS.includes(competition.id) ||
        competition.cupWorker),
    );
  // A cup outside the featured row, reached from elsewhere (a nation's tile): a way back above its title.
  const standalone =
    isCup(selected) && !spotlight.some((c) => c.id === selected.id);
  const currentView = selected
    ? availableView(selected.id, requestedEdition || openSeason, viewParam)
    : viewParam;
  useEffect(() => {
    if (currentView === viewParam) return;
    const url = new URL(window.location.href);
    if (
      url.searchParams.get("id") !== id ||
      url.searchParams.get("view") !== viewParam
    )
      return;
    url.searchParams.set("view", currentView);
    window.history.replaceState(null, "", url.pathname + url.search);
  }, [id, viewParam, currentView]);
  // The edition's address: what it holds, and what changes.
  const editionAddress = (next) => {
    const address = {
      // Preserve canonical IDs when changing the current page's controls (VI-30).
      id: id || selected.id,
      edition: requestedEdition,
      view: currentView,
      team: followed,
      ...next,
    };
    address.view = availableView(
      next.id || selected.id,
      address.edition || openSeason,
      address.view,
    );
    return f.href("/competitions/", address);
  };
  const replaceEditionAddress = (next) =>
    window.history.replaceState(null, "", editionAddress(next));
  const edition = selected && {
    initialView: VIEW_OF_PARAM[currentView] || "",
    highlight: followed,
    heading: standalone,
    editions: competitionEditions(selected, expandedCatalog),
    onEdition: (entry) =>
      window.history.pushState(
        null,
        "",
        editionAddress({ id: entry.id, edition: entry.season }),
      ),
    onSeason: (season) => replaceEditionAddress({ edition: season }),
    onView: (view) =>
      replaceEditionAddress({
        view:
          view === "standings" && selected.id === WORLD_CUP_ID
            ? "groupes"
            : PARAM_OF_VIEW[view] || "",
      }),
    onHighlight: (team) => replaceEditionAddress({ team }),
  };
  // Also shown on its own when the competition is unknown or its cups fail to load (Codex on #262): one can still
  // choose another, as the former « Toutes les compétitions » allowed.
  const bar = (
    <>
      <CompetitionSwitcher
        lists={lists}
        current={selected}
        onPick={chooseCompetition}
      />
      <Link prefetch={false}
        className="home-settings-segment edition-bar-link"
        href={f.href("/archives/")}
      >
        <Icon name="archive" />
        <span>{t("nav.archives")}</span>
      </Link>
    </>
  );
  return (
    <Layout
      path="/competitions/"
      hideHeading={Boolean(selected)}
      className="competitions-page"
      loader={<CompetitionSkeleton />}
      title={followsHome ? t("competitions.myCompetitions") : t("nav.competitions")}
    >
      <EditionPageProvider bar={bar} league={selected?.id}>
        {/* Only a cup with a page of its own: a featured cup is one of the bar's « À la une ». */}
        {standalone && (
          <BackLink
            className="inline-link cup-return"
            href={f.href("/competitions/")}
            label={t("nav.competitions")}
          />
        )}
        {selected ? (
          <>
            {selected.sourceKey === "nations-league" ? (
              <NationsCompetition key={selected.id} competition={selected} />
            ) : selected.source ? (
              <CupCompetition
                key={`${selected.id}:${requestedEdition}`}
                competition={selected}
                name={
                  selected.id === WORLD_CUP_ARCHIVE_ID
                    ? t("competitions.worldCup")
                    : selected.name
                }
                initialSeason={requestedEdition || openSeason}
                {...edition}
              />
            ) : (
              <CompetitionEdition
                key={`${selected.id}:${requestedEdition}`}
                competition={selected}
                initialSeason={requestedEdition || openSeason}
                {...(isCup(selected)
                  ? edition
                  : {
                      initialView: edition.initialView,
                      onView: edition.onView,
                      onSeason: edition.onSeason,
                    })}
              />
            )}
            <PageFeedback
              entityType="competition"
              entityName={selected.name || ""}
              entityId={selected.id || ""}
              fallbackPath="/competitions"
            />
          </>
        ) : (!id && !choice.ready) ||
          (awaitsCupIndex(id) && cupIndex.loading) ? (
          <CompetitionSkeleton detail />
        ) : awaitsCupIndex(id) && cupIndex.error ? (
          <>
            <div className="home-settings edition-bar competition-fallback-bar">
              {bar}
            </div>
            <div className="notice" role="alert">
              {t("competitions.domesticCupsUnavailable")}{" "}
              <button
                className="button button-secondary"
                onClick={cupIndex.retry}
              >
                {t("errors.retry")}
              </button>
            </div>
          </>
        ) : (
          <>
            <div className="home-settings edition-bar competition-fallback-bar">
              {bar}
            </div>
            <Empty>{t("competitions.unknownOrUnavailable")}</Empty>
          </>
        )}
      </EditionPageProvider>
    </Layout>
  );
}
