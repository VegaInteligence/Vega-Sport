"use client";
import "../calendar.css";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useStaticQuery } from "../hooks/useStaticRender.js";
import React, { lazy, Suspense, useEffect, useState } from "react";
import Layout from "../components/Layout.jsx";
import { useFootball } from "../hooks/FootballContext.jsx";
import { Card, Empty, Pager, AsyncState } from "../components/UI.jsx";
import { MatchLink } from "../components/MatchLink.jsx";
const loadMatchDetail = () => import("../components/MatchDetail.jsx");
const MatchDetail = lazy(loadMatchDetail);
import MatchSkeleton from "../components/MatchSkeleton.jsx";
const UpcomingMatches = lazy(() => import("../components/UpcomingMatches.jsx"));
import { useResource, primeResource, json } from "../services/resources.js";
import { loadMatchNav } from "../services/match-nav.js";
import { loadRemoteMatch } from "../services/remote-match.js";
import {
  matchResourceKey,
  validateMatchPublication,
} from "../services/match-resources.js";
import { ResearchLists, useHasSaved } from "../components/ResearchUI.jsx";
import useFavourites from "../hooks/useFavourites.js";
import { favouritesFirstWithinDay, involvesFavourite, matchesLeague } from "../services/preference-effects.js";
import usePreselect from "../hooks/usePreselect.js";
const WorldCupArchiveMatch = lazy(
  () => import("../components/WorldCupArchiveMatch.jsx"),
);
import CalendarPage from "../components/CalendarPage.jsx";
import CalendarSkeleton from "../components/CalendarSkeleton.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
function RemoteDetail({ id }) {
  const f = useFootball(),
    search = useSearchParams(),
    competition = search.get("competition") || "",
    sourceSeason = search.get("sourceSeason") || "",
    pubVersion = f.manifest?.publicationVersion || "",
    resource = useResource(
      matchResourceKey(f.manifest || f.client, "summary", id),
      async ({ signal }) => {
        validateMatchPublication(f.manifest || f.client, { id });
        return loadRemoteMatch(id, f.client, json, { signal });
      },
    );
  // GH #394 SP-5: start MatchDetail chunk + MatchNav fetch in parallel with summary when
  // URL already names competition & sourceSeason (eliminates serial waterfall to MatchNav).
  useEffect(() => {
    void loadMatchDetail().catch(() => {});
    if (competition && sourceSeason && f.statusKnown && f.manifest) {
      void primeResource(
        `match-nav:${competition}:${sourceSeason}:${pubVersion}`,
        ({ signal }) => loadMatchNav(f, { league: competition, season: sourceSeason }, { signal }),
      ).catch(() => {});
    }
  }, [competition, sourceSeason, pubVersion, f.statusKnown, f.manifest, f]);
  return (
    <AsyncState resource={resource} loading={<MatchSkeleton />}>
      {(match) => (
        <Suspense fallback={<MatchSkeleton />}>
          <MatchDetail key={match.id} match={match} />
        </Suspense>
      )}
    </AsyncState>
  );
}
export default function MatchesPage() {
  const f = useFootball(),
    { t } = useI18n(),
    [page, setPage] = useState(1),
    // The static page's HTML had no query: none while it hydrates, then the real one (GH #439).
    search = useStaticQuery(useSearchParams()),
    // An archived World Cup match (its key in the Fjelstul World Cup Database): its own page.
    archived = search.get("cdm"),
    id = search.get("id") || archived || f.entityId || null,
    hasSaved = useHasSaved("matches"),
    tab = search.get("tab"),
    // The calendar (§ 88, the matches read by pages) opens on its day; « Mes matchs » only when asked for.
    calendar = !id && f.pagedMatches,
    saved = tab === "saved" || (!tab && hasSaved && !calendar),
    upcoming = !saved && tab !== "results",
    selected = f.data.matches.find((m) => m.id === id),
    fixture = f.data.fixtures?.find((m) => m.id === id),
    favouriteClubs = useFavourites().clubs,
    // Effect 3: within a day, a favourite club's result first.
    results = favouritesFirstWithinDay(f.matches, (m) => m.date, (m) => involvesFavourite(m, favouriteClubs)),
    pages = Math.max(1, Math.ceil(f.matches.length / 30)),
    current = Math.min(page, pages);
  // Effect 9: the league filter starts on the first followed league (not over the URL's, not after a clear).
  usePreselect("matches", {
    ready: Boolean(f.preferencesReady && !id && !saved && f.competitions?.length),
    candidate: matchesLeague(f.preferences?.favoriteLeagueIds),
    inUrl: Boolean(search.get("league") || search.get("leagues")),
    options: new Set((f.competitions || []).map((c) => c.id)),
    current: f.filters.league,
    apply: (league) => f.setFilters((v) => ({ ...v, league, leagues: [], match: "all" })),
  });
  if (calendar)
    return (
      <Layout path="/matchs/" title={t("nav.calendar")} hideHeading className="calendar-page" loader={<CalendarSkeleton />}>
        <CalendarPage saved={saved} />
      </Layout>
    );
  return (
    <Layout
      path={archived ? "/competitions/" : "/matchs/"}
      title={t("nav.calendar")}
      filters={!id && !saved}
      filterKind={upcoming ? "fixtures" : "performances"}
      hideHeading={!!id}
      className={id ? "match-workspace" : ""}
      loader={id && !archived ? <MatchSkeleton /> : undefined}
      subnav={
        !id && (
          <nav className="matches-view-switch" data-secondary-nav="" aria-label={t("calendar.matchesViewAria")}>
            {[
              ...(hasSaved ? [["saved", t("calendar.myMatches")]] : []),
              ["upcoming", t("calendar.upcoming")],
              ["results", t("calendar.results")],
              ...(hasSaved ? [] : [["saved", t("calendar.myMatches")]]),
            ].map(([tab, label]) => (
              <Link prefetch={false}
                key={tab}
                href={f.href("/matchs/", {
                  tab,
                  ...(search.get("week") ? { week: search.get("week") } : {}),
                })}
                aria-current={
                  (saved ? "saved" : upcoming ? "upcoming" : "results") === tab
                    ? "page"
                    : undefined
                }
              >
                {label}
              </Link>
            ))}
          </nav>
        )
      }
    >
      {archived ? (
        <Suspense fallback={<MatchSkeleton />}>
          <WorldCupArchiveMatch matchKey={archived} />
        </Suspense>
      ) : id ? (
        <>
          {selected ? (
            <Suspense fallback={<MatchSkeleton />}>
              <MatchDetail key={selected.id} match={selected} />
            </Suspense>
          ) : fixture ? (
            <Suspense fallback={<MatchSkeleton />}>
              <MatchDetail
                key={fixture.id}
                match={f.client.normalizedRemote(fixture)}
              />
            </Suspense>
          ) : (
            <RemoteDetail id={id} />
          )}
        </>
      ) : saved ? (
        <ResearchLists kind="matches" />
      ) : upcoming ? (
        <Suspense fallback={null}>
          <UpcomingMatches />
        </Suspense>
      ) : (
        <Card title={t("calendar.results")}>
          {results.slice((current - 1) * 30, current * 30).map((m) => (
            <MatchLink key={m.id} match={m} week={search.get("week")} />
          ))}
          {!f.matches.length && (
            <Empty>{t("calendar.noSearchMatches")}</Empty>
          )}
          <Pager page={current} total={pages} onChange={setPage} />
        </Card>
      )}
    </Layout>
  );
}
