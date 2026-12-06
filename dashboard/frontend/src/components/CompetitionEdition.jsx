"use client";
import React, { useState, useEffect, useCallback, useMemo } from "react";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { Card, Pager, AsyncState, Segments, Empty, Skeleton } from "./UI.jsx";
import { MatchLink } from "./MatchLink.jsx";
import MatchdaySchedule from "./MatchdaySchedule.jsx";
import { LeagueHistoryRail, LeagueHistoryView } from "./LeagueHistory.jsx";
import {
  isHistorySeason,
  useLeagueHistory,
  withHistorySeasons,
} from "../services/league-history.js";
import {
  defaultCompetitionMatchStatus,
  orderCompetitionMatches,
} from "../services/competition-matches.js";
import { editionArtworkUrl } from "../services/competition-artwork.js";
import { hasDomesticPlayoffs } from "../services/knockout-bracket.js";
import { seasonLabel } from "../services/format.js";
import { json, useResource } from "../services/resources.js";
import { competitionFixturePreview } from "../services/fixture-pages.js";
import { compactGeneration } from "../services/compact-reads.js";
import { parisDay } from "../services/fixtures.js";
import CompetitionHighlights from "./CompetitionHighlights.jsx";
import LeagueRoundCards from "./LeagueRoundCards.jsx";
import LeagueRace from "./LeagueRace.jsx";
import { useLeagueRounds } from "../services/league-rounds.js";
import NativeKnockoutBracket from "./NativeKnockoutBracket.jsx";
import {
  EUROPE_FOCUS_IDS,
  inEuropeFocus,
} from "../../../shared/competition-scope.js";
import CompetitionStandings from "./CompetitionStandings.jsx";
import SeasonProjection from "./SeasonProjection.jsx";
import { useSeasonProjectionState } from "../services/forecasts.js";
import { WORLD_CUP_ID } from "../services/cup-catalog.js";
import EditionHeader, {
  FollowedTeam,
  useEditionPage,
} from "./EditionHeader.jsx";
import NationalFlag from "./NationalFlag.jsx";
import { nationalTeamLabel } from "../services/national-flags.js";
import { trophyArt } from "../services/trophy-art.js";
import { FEATURED_EUROPE_IDS } from "../services/competition-selector.js";
import { seasonSnapshotFixtures } from "../services/season-snapshot-fixtures.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
/**
 * A collected competition's page. A cup's (`hasKnockout`) has the edition's head: the page that holds it may offer a
 * sister competition's editions in the same selector (`editions`, `onEdition`: the World Cup's archive), open a view
 * (`initialView`), follow a team through the bracket (`highlight`, `onHighlight`) and be told of the view chosen
 * (`onView`, `onSeason`: its address follows). `embedded` (a match's « Classement » tab, FAILURE_MODES § 63): the same
 * head, views and tables, without the side cards and without changing the site's season.
 */
export default function CompetitionEdition({
  competition,
  day,
  initialSeason,
  initialView,
  editions,
  onEdition,
  onView,
  onSeason,
  highlight = "",
  onHighlight,
  heading = false,
  embedded = false,
  highlightTeams,
}) {
  const titled = useEditionPage();
  const f = useFootballData();
  const { t } = useI18n();
  // The five big leagues also offer their archived seasons, 2010/11–2020/21 (services/league-history.js).
  const seasons = withHistorySeasons(competition);
  const [season, setSeason] = useState(
    (initialSeason &&
      seasons.find(
        (s) => String(s) === initialSeason || seasonLabel(s) === initialSeason,
      )) ||
      competition?.seasons?.find((s) => seasonLabel(s) === f.season) ||
      competition?.seasons?.[0] ||
      f.season,
  );
  const supported = !day;
  const archived =
    !day && isHistorySeason(competition?.id, seasonLabel(season));
  // Any past collected season (e.g. 2025/2026 when defaultSeason is 2026/2027) has no active
  // season forecast, no upcoming fixtures, and no live round race.
  const pastSeason =
    archived ||
    Boolean(
      f.manifest?.defaultSeason &&
        /^\d{4}\/\d{4}$/.test(seasonLabel(season)) &&
        seasonLabel(season) < f.manifest.defaultSeason,
    );
  const history = useLeagueHistory(
    archived ? competition?.id : null,
    seasonLabel(season),
  );
  const hasKnockout = Boolean(
    competition &&
    (competition.id === WORLD_CUP_ID ||
      FEATURED_EUROPE_IDS.includes(competition.id) ||
      competition.cupWorker),
  );
  // The World Cup opens on its bracket (mock-up of 18 Nov 2026), any other competition on its table.
  const worldCup = competition?.id === WORLD_CUP_ID;
  const asked = initialView === "groups" ? "standings" : initialView;
  const [view, setViewState] = useState(
    !supported
      ? "matches"
      : asked === "standings" ||
          asked === "matches" ||
          (asked === "bracket" && !archived) ||
          (asked === "players" && !hasKnockout) ||
          asked === "projection"
        ? asked
        : worldCup
          ? "bracket"
          : "standings",
  );
  const setView = (next) => {
    setViewState(next);
    onView?.(next);
  };
  function pickSeason(value) {
    const other = (editions || []).find(
      (edition) =>
        edition.season === String(value) && edition.id !== competition.id,
    );
    if (other) return onEdition?.(other);
    setSeason(value);
    onSeason?.(String(value));
    const next = seasonLabel(value);
    if (!embedded && f.manifest.seasons.some((s) => s.id === next))
      f.changeSeason(next);
    setPage(1);
  }
  const changeView = (next) => {
    if (next === "matches" && view !== "matches") {
      setStatus("finished");
      setPage(1);
    }
    setView(next);
  };
  useEffect(() => {
    if (competition?.seasons?.includes(season)) return;
    const equivalent = competition?.seasons?.find(
      (item) => seasonLabel(item) === seasonLabel(season),
    );
    if (equivalent) setSeason(equivalent);
  }, [competition?.seasons, season]);
  const [status, setStatus] = useState(() =>
    defaultCompetitionMatchStatus(day),
  );
  const [page, setPage] = useState(1);
  // A league's table is read from the API for any season (the official one, else the one
  // the base computes from the results), so the standings view needs a preview of the
  // fixtures, not the season's whole calendar. CompetitionStandings asks for the
  // calendar when that table cannot be shown (needFixtures below).
  const previewEnabled =
    !day &&
    !archived &&
    Boolean(competition) &&
    !hasKnockout &&
    f.manifest.capabilities?.fixturePaginationOrder === true;
  const fixtureScope = `${competition?.id}:${season}`;
  const [fallbackScope, setFallbackScope] = useState(null);
  const needFixtures = useCallback(
    () => setFallbackScope(fixtureScope),
    [fixtureScope],
  );
  const needsFullCalendar =
    !previewEnabled || view !== "standings" || fallbackScope === fixtureScope;
  const preview = useResource(
    `competition-preview:${fixtureScope}:${compactGeneration(f.manifest)}:${parisDay(Date.now())}:${pastSeason ? "past" : "cur"}`,
    ({ signal }) =>
      competitionFixturePreview(
        {
          league: competition.id,
          season,
          generation: compactGeneration(f.manifest),
          archived: pastSeason,
        },
        { signal },
      ).catch((error) => {
        if (error.status === 409) void f.refreshManifest().catch(() => {});
        throw error;
      }),
    previewEnabled && view === "standings",
  );
  const resource = useResource(
    "fixtures:" +
      competition?.id +
      ":" +
      season +
      ":" +
      day +
      ":" +
      f.configured +
      ":" +
      (f.manifest.publicationVersion ||
        f.manifest.scouting?.sourceDigest ||
        "") +
      // The match's tab may read the season's partition (below): its value is kept apart from the page's.
      (embedded ? ":match" : ""),
    async ({ signal }) => {
      const scoped = Object.assign(Object.create(f.client), {
        // The shared resource owns freshness. A client's older in-memory map
        // must not override a newly published season or a deliberate retry.
        fixtures: new Map(),
        browseMode: day ? "day" : "catalog",
        day,
        competitionId: competition?.id,
        season,
        competition,
        useCupSnapshot: hasKnockout || Boolean(competition?.cupWorker),
      });
      await f.client.loadFixtures.call(scoped, { signal });
      // A match outside the site's season (§ 63.7): its tab reads that season's partition when the snapshot is empty.
      if (embedded && !day)
        return seasonSnapshotFixtures(f, scoped, competition, season, {
          signal,
        });
      return scoped.fixtures.get(
        day ? "date:" + day : competition.id + ":" + season,
      );
    },
    f.statusKnown && needsFullCalendar && !archived,
  );
  const showHighlights =
    !embedded && supported && view === "standings" && !archived;
  // The league replayed to its end, where the base projects it (a domestic league in progress).
  const projectionState = useSeasonProjectionState(
    supported && !pastSeason ? competition?.id : null,
    seasonLabel(season),
  );
  const projection = projectionState.value;
  // Kept from another competition or the address (§ 84), the Projection tab gives way to the table where the
  // league has none (a cup, a season over, an archive).
  const noProjection =
    view === "projection" && projectionState.settled && !projection;
  useEffect(() => {
    if (noProjection) setViewState(worldCup ? "bracket" : "standings");
  }, [noProjection]);
  // A league with a closed round has the whole Player of the Season race (VI-44); a cup or archived season has no rounds.
  const leagueRounds = useLeagueRounds(
    supported && !hasKnockout && !pastSeason ? competition?.id : null,
    seasonLabel(season),
  );
  const hasRace = Boolean(leagueRounds.value?.latest);
  // Asked for by its address, the view gives way to the table where the league has no race.
  const noRace =
    !archived && view === "players" && !leagueRounds.loading && !hasRace;
  useEffect(() => {
    if (noRace) setViewState("standings");
  }, [noRace]);
  const [standingsSnapshot, setStandingsSnapshot] = useState(null);
  const handleStandings = useCallback(
    (value) => setStandingsSnapshot({ scope: fixtureScope, value }),
    [fixtureScope],
  );
  const scopedStandings =
    standingsSnapshot?.scope === fixtureScope ? standingsSnapshot.value : null;
  const overviewFixtures = resource.value || preview.value;
  const isCurrentSeason =
    Boolean(competition?.seasons?.[0]) &&
    String(competition.seasons[0]) === String(season);
  const unlabelledFixtures =
    Boolean(overviewFixtures?.matches?.length) &&
    !overviewFixtures.matches.some((m) => m?.round_name) &&
    !Object.keys(overviewFixtures.rounds || {}).length;
  // On a direct ?view=bracket deep link (or ?view=matches for an entirely unlabelled league like MLS),
  // CompetitionStandings is unmounted, so fetch /api/standings here before deciding whether a bracket exists.
  const needBracketStandings =
    supported &&
    !hasKnockout &&
    !archived &&
    !scopedStandings &&
    Boolean(competition?.id) &&
    (view === "bracket" || (view !== "standings" && unlabelledFixtures));
  const bracketStandings = useResource(
    `bracket-standings:${competition?.id}:${season}:${f.manifest?.publicationVersion || f.manifest?.scouting?.sourceDigest || ""}`,
    () =>
      json(
        "/api/standings?competition=" +
          encodeURIComponent(competition.id) +
          (isCurrentSeason ? "" : "&season=" + encodeURIComponent(season)),
      ).catch(() => null),
    needBracketStandings,
  );
  const effectiveStandings = scopedStandings || bracketStandings.value || null;
  const bracketStandingsLoading = needBracketStandings && bracketStandings.loading;
  const domesticPlayoffs = useMemo(
    () =>
      !hasKnockout &&
      !archived &&
      hasDomesticPlayoffs(overviewFixtures?.matches, overviewFixtures?.rounds, {
        standings: effectiveStandings,
        competitionId: competition?.id,
      }),
    [hasKnockout, archived, overviewFixtures?.matches, overviewFixtures?.rounds, effectiveStandings, competition?.id],
  );
  const hasBracket = hasKnockout || domesticPlayoffs;
  const overviewFixturesLoading = needsFullCalendar
    ? resource.loading
    : preview.loading;
  const noBracket =
    view === "bracket" &&
    (archived ||
      (!hasBracket &&
        !overviewFixturesLoading &&
        !bracketStandingsLoading &&
        Boolean(overviewFixtures)));
  useEffect(() => {
    if (noBracket) setView("standings");
  }, [noBracket]);
  const views = archived
    ? [
        ["standings", t("competitions.standingsTab")],
        ["matches", t("ranking.matches")],
        ["players", t("nav.players")],
      ]
    : worldCup
      ? [
          ["bracket", t("competitions.bracketTab")],
          ["standings", t("competitions.groupsTab")],
          ["matches", t("ranking.matches")],
        ]
      : [
          ["standings", t("competitions.standingsTab")],
          ["matches", t("ranking.matches")],
          ...(hasBracket ? [["bracket", t("competitions.bracketTab")]] : []),
          ...(projection ? [["projection", t("competitions.projectionTab")]] : []),
          ...(hasRace ? [["players", t("nav.players")]] : []),
        ];
  // Every competition, league or cup, has the edition's head on one row (#61).
  const editionHead = !day;
  const artwork =
    resource.error || resource.refreshError
      ? null
      : overviewFixtures?.editionArtwork;
  const imageUrl = editionArtworkUrl(
    competition?.id,
    competition?.imageUrl,
    artwork,
  );
  // On the competition page (§ 82) the head is the page's title, above the card and the column beside it.
  const head = editionHead && (
    <EditionHeader
      imageUrl={imageUrl}
      name={competition.name}
      heading={heading}
      label={t("competitions.seasonAria")}
      season={String(season)}
      onSeason={pickSeason}
      editions={
        editions ||
        seasons.map((value) => ({
          season: String(value),
          id: competition.id,
        }))
      }
    >
      {highlight && worldCup && (
        <FollowedTeam
          label={nationalTeamLabel(highlight)}
          flag={<NationalFlag name={highlight} season={season} />}
          onClear={() => onHighlight?.("")}
        />
      )}
      {supported && (
        <Segments
          value={view}
          onChange={changeView}
          label={t("competitions.viewAria")}
          items={views}
        />
      )}
    </EditionHeader>
  );
  return (
    <>
      {titled && head}
      <div
        className={
          "competition-detail-layout" +
          (showHighlights || archived
            ? " competition-detail-layout--overview"
            : "")
        }
      >
        <Card
          title={editionHead ? null : t("competitions.calendarByDate")}
          className={
            "competition-detail" + (editionHead ? " edition-card" : "")
          }
        >
          {!titled && head}
          {archived ? (
            <LeagueHistoryView resource={history} view={view} />
          ) : supported && view === "standings" ? (
            <CompetitionStandings
              competition={competition}
              season={season}
              matches={overviewFixtures?.matches || []}
              source={resource.value?.source}
              fixturesLoading={!resource.value}
              fixturesError={resource.error}
              onRetry={resource.retry}
              onNeedFixtures={needFixtures}
              onStandings={handleStandings}
              highlightTeams={highlightTeams}
              served
            />
          ) : supported &&
            view === "players" &&
            !hasKnockout &&
            (hasRace || leagueRounds.loading) ? (
            <LeagueRace
              key={seasonLabel(season)}
              competition={competition?.id}
              season={seasonLabel(season)}
            />
          ) : supported && view === "projection" && !projectionState.settled ? (
            <Skeleton label={t("competitions.loadingProjection")} lines={8} />
          ) : supported && view === "projection" && projection ? (
            <SeasonProjection
              projection={projection}
              competition={competition}
              season={season}
            />
          ) : (
            <AsyncState resource={resource}>
              {(value) => {
                const rows = orderCompetitionMatches(
                  (value.matches || []).filter(
                    (m) =>
                      f.focus !== "europe" ||
                      inEuropeFocus(competition) ||
                      EUROPE_FOCUS_IDS.has(m.league?.id || m.leagueId),
                  ),
                  { status, day: Boolean(day) },
                );
                const pages = Math.max(1, Math.ceil(rows.length / 30)),
                  current = Math.min(page, pages);
                return (
                  <>
                    {supported && view === "bracket" && !hasBracket && bracketStandingsLoading ? (
                      <Skeleton label={t("competitions.loadingStandings")} lines={6} />
                    ) : supported && view === "bracket" && hasBracket ? (
                      <NativeKnockoutBracket
                        competition={competition}
                        season={season}
                        matches={value.matches || []}
                        rounds={value.rounds}
                        standings={effectiveStandings}
                        highlight={highlight}
                        domesticPlayoff={!hasKnockout && domesticPlayoffs}
                        trophy={trophyArt({
                          title: competition.name,
                          trophyYear: Number(String(season).slice(0, 4)),
                        })}
                      />
                    ) : supported ? (
                      <MatchdaySchedule
                        key={competition.id + ":" + season}
                        competition={competition}
                        season={season}
                        initialStatus={status}
                        initialRounds={value.rounds}
                        matches={(value.matches || []).filter(
                          (m) =>
                            f.focus !== "europe" ||
                            inEuropeFocus(competition) ||
                            EUROPE_FOCUS_IDS.has(m.league?.id || m.leagueId),
                        )}
                      />
                    ) : (
                      <>
                        <Segments
                          value={status}
                          onChange={(v) => {
                            setStatus(v);
                            setPage(1);
                          }}
                          label={t("competitions.matchStatusAria")}
                          items={[
                            ["finished", t("calendar.results")],
                            ["not_started", t("calendar.upcoming")],
                            ["all", t("ui.allMasculine")],
                          ]}
                        />
                        {!day && (
                          <p className="competition-matches-order">
                            {status === "finished"
                              ? t("competitions.orderRecentFirst")
                              : status === "not_started"
                                ? t("competitions.orderUpcomingFirst")
                                : t("competitions.orderMixed")}
                          </p>
                        )}
                        {rows
                          .slice((current - 1) * 30, current * 30)
                          .map((m) => (
                            <MatchLink key={m.id} match={m} />
                          ))}
                        {!rows.length && (
                          <Empty>
                            {status === "finished"
                              ? t("competitions.noFinishedSeason")
                              : t("competitions.noMatchesCollected")}
                          </Empty>
                        )}
                        <Pager
                          page={current}
                          total={pages}
                          onChange={setPage}
                        />
                      </>
                    )}
                  </>
                );
              }}
            </AsyncState>
          )}
        </Card>
        {archived && history.value && (
          <LeagueHistoryRail value={history.value} />
        )}
        {showHighlights && overviewFixtures && (
          <CompetitionHighlights
            matches={overviewFixtures.matches || []}
            competition={competition}
            season={season}
            onShowMatches={(next) => {
              setStatus(next);
              setPage(1);
              setView("matches");
            }}
          />
        )}
        {showHighlights && !hasKnockout && !pastSeason && (
          <LeagueRoundCards
            competition={competition?.id}
            season={seasonLabel(season)}
            onAllPlayers={() => setView("players")}
          />
        )}
      </div>
    </>
  );
}
