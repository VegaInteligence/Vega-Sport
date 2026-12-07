"use client";

import { CompetitionPicker } from "./CompetitionPicker.jsx";
import SeasonSelect from "./SeasonSelect.jsx";
import React, { useMemo } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useFootball } from "../hooks/FootballContext.jsx";
import { cachedResource, useResource } from "../services/resources.js";
import {
  loadPlayerHistory,
  playerHistoryKey,
  playerHistorySeasons,
  playerRoutes,
} from "../services/scouting-history.js";
import { loadDisciplineByMatch } from "../services/player-discipline.js";
import {
  playerHistoryInPeriod,
  playerSeasonGroups,
} from "../services/player-season-history.js";
import PlayerProfileFilters from "./PlayerProfileFilters.jsx";
import { seasonMetric } from "../services/season-player.js";
import { currentPlayerSeason } from "../services/actor-reads.js";
import { loadPlayerCompetitionFixtures } from "../services/player-competition-fixtures.js";
import { playerCompetitionHistory } from "../services/player-competition-history.js";
import { playerCompetitionHref } from "../services/player-competition-navigation.js";
import { compactGeneration, supportsCompactRead } from "../services/compact-reads.js";
import { UEFA_NATIONS_ID } from "../services/uefa-nations-snapshot.js";
import { number } from "../services/format.js";
import { nationalTeamName } from "../services/national-flags.js";
import { isNationalTeamCompetition } from "../services/player-team-seasons.js";
import { AsyncState, Media, Skeleton } from "./UI.jsx";
import NationalFlag from "./NationalFlag.jsx";
import ObservedValue from "./PlayerObservedValue.jsx";
import PlayerCompetitionMatches, {
  CardHeading,
  DISCIPLINE_COLUMNS,
} from "./PlayerCompetitionMatches.jsx";
import { Term } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeCountry } from "../i18n/countries.js";
import { formatLocalizedNumber } from "../i18n/formatters.js";

const METRICS = [
  ["goals", 0],
  ["assists", 0],
  ["xg", 2],
];

function ProfileCells({
  profile,
  matchLabel,
  matchHref,
  linkMatches,
  discipline,
  cardMatchIds = profile.rows.map((row) => row.matchId),
}) {
  const total = profile.matches + profile.unknownMinutes;
  const cards = discipline
    ? cardMatchIds.flatMap((matchId) =>
        discipline.has(matchId) ? [discipline.get(matchId)] : [],
      )
    : [];
  const played = (
    <ObservedValue
      value={profile.matches || (profile.unknownMinutes ? null : 0)}
      count={profile.matches}
      total={total}
    />
  );
  return (
    <>
      <td>
        {profile.matches && linkMatches ? (
          <Link
            className="player-season-match-count"
            aria-label={matchLabel}
            href={matchHref}
            prefetch={false}
          >
            {played}
          </Link>
        ) : (
          played
        )}
      </td>
      <td>
        <ObservedValue
          value={profile.minutes || (profile.unknownMinutes ? null : 0)}
          count={profile.matches}
          total={total}
        />
      </td>
      {METRICS.map(([metric, decimals]) => {
        const { value, count } = seasonMetric(profile, metric);
        return (
          <td key={metric}>
            <ObservedValue
              value={value}
              count={count}
              total={total}
              decimals={decimals}
            />
          </td>
        );
      })}
      {discipline &&
        DISCIPLINE_COLUMNS.map(([key]) => (
          <td key={key}>
            <ObservedValue
              value={
                cards.length
                  ? cards.reduce((sum, match) => sum + match[key], 0)
                  : null
              }
              count={cards.length}
              total={cardMatchIds.length}
            />
          </td>
        ))}
    </>
  );
}

function hasCoverageGaps(
  profile,
  discipline,
  cardMatchIds = profile.rows.map((row) => row.matchId),
) {
  return (
    profile.matches === 0 ||
    profile.unknownMinutes > 0 ||
    (discipline && cardMatchIds.some((matchId) => !discipline.has(matchId))) ||
    METRICS.some(([metric]) => {
      const { count } = seasonMetric(profile, metric);
      return count < profile.matches;
    })
  );
}

function SeasonTable({
  groups,
  id,
  caption,
  linkMatches = false,
  discipline,
  singleCompetition = false,
  totalProfile,
  totalCardMatchIds,
}) {
  const params = useSearchParams();
  const { t, td, lang, locale } = useI18n();
  const columns = [
    ["season", t("home.seasonLabel")],
    ["team", t("report.teamCol")],
    ["comp", td("club.standings.compFallback")],
    ["mp", td("player.games.colMp")],
    ["min", td("player.games.colMin")],
    ["goals", t("home.goals")],
    ["assists", t("home.assistsShort")],
    ["xg", "xG"],
  ];
  return (
    <>
      <div className="table-scroll player-season-history-table">
        <table className="data-table player-season-group-table">
          <caption className="sr-only">{caption}</caption>
          <thead>
            <tr>
              {columns.map(([colKey, label]) => (
                <th key={colKey} scope="col">
                  {label}
                </th>
              ))}
              {discipline &&
                DISCIPLINE_COLUMNS.map(([key, color]) => (
                  <th key={key} scope="col">
                    <CardHeading color={color} text={td(`player.compMatches.${key}`)} />
                  </th>
                ))}
            </tr>
          </thead>
          {groups.map(
            ({ key, season, team, profile, competitions, cardMatchIds }) => {
              const national = competitions.some(({ competition }) =>
                isNationalTeamCompetition(competition.id),
              );
              const name = national
                ? localizeCountry(nationalTeamName(team.name, season), lang)
                : team.name;
              const matchProps = (selected, label, competitionKey) => {
                if (!linkMatches) return { profile: selected, discipline };
                const query = new URLSearchParams(params.toString());
                query.delete("playerView");
                query.set("id", id);
                query.set(
                  "performanceSeason",
                  singleCompetition
                    ? params.get("performanceSeason") || "all"
                    : season,
                );
                query.set("matchGroup", key);
                query.delete("matchCompetition");
                if (competitionKey !== undefined)
                  query.set("matchCompetition", JSON.stringify(competitionKey));
                return {
                  profile: selected,
                  linkMatches,
                  discipline,
                  cardMatchIds: singleCompetition ? cardMatchIds : undefined,
                  matchLabel: td("player.seasonStats.seeMatchesAria", {
                    count: formatLocalizedNumber(selected.matches, 0, locale),
                    label,
                    season,
                  }),
                  matchHref: `/joueurs/matchs/?${query}`,
                };
              };
              return (
                <tbody key={key}>
                  <tr className="player-season-total">
                    <th
                      scope="rowgroup"
                      rowSpan={singleCompetition ? 1 : competitions.length + 1}
                      className="player-season-group-heading"
                    >
                      {season}
                    </th>
                    <th
                      scope="rowgroup"
                      rowSpan={singleCompetition ? 1 : competitions.length + 1}
                      className="player-season-group-heading"
                    >
                      <span className="player-history-identity">
                        {national ? (
                          <NationalFlag name={team.name} season={season} />
                        ) : team.imageUrl ? (
                          <Media
                            name={name}
                            url={team.imageUrl}
                            className="player-history-crest"
                          />
                        ) : null}
                        <strong>{name}</strong>
                      </span>
                    </th>
                    <th scope="row">
                      {singleCompetition ? (
                        <Link
                          className="player-competition-link"
                          href={playerCompetitionHref(
                            params,
                            id,
                            competitions[0].competition.id,
                          )}
                          prefetch={false}
                        >
                          {competitions[0].competition.name}
                        </Link>
                      ) : (
                        td("player.seasonStats.teamTotal")
                      )}
                    </th>
                    <ProfileCells
                      {...matchProps(
                        profile,
                        name,
                        singleCompetition ? competitions[0].key : undefined,
                      )}
                    />
                  </tr>
                  {!singleCompetition &&
                    competitions.map(({ key, competition, profile }) => (
                      <tr key={key} className="player-season-competition">
                        <th scope="row">
                          <Link
                            className="player-competition-link"
                            href={playerCompetitionHref(
                              params,
                              id,
                              competition.id,
                            )}
                            prefetch={false}
                          >
                            {competition.name}
                          </Link>
                        </th>
                        <ProfileCells
                          {...matchProps(
                            profile,
                            `${name} · ${competition.name}`,
                            key,
                          )}
                        />
                      </tr>
                    ))}
                </tbody>
              );
            },
          )}
          {totalProfile && (
            <tfoot>
              <tr className="player-season-total">
                <th scope="row" colSpan={3}>
                  <Term label="Total">{td("player.mode.totalCol")}</Term>
                </th>
                <ProfileCells
                  profile={totalProfile}
                  discipline={discipline}
                  cardMatchIds={totalCardMatchIds}
                />
              </tr>
            </tfoot>
          )}
        </table>
      </div>
      {groups.some(
        ({ profile, competitions, cardMatchIds }) =>
          hasCoverageGaps(profile, discipline, cardMatchIds) ||
          competitions.some(({ profile }) =>
            hasCoverageGaps(profile, discipline),
          ),
      ) && (
        <p className="player-history-footnote">
          {td("player.seasonStats.footnote")}
        </p>
      )}
    </>
  );
}

export default function PlayerSeasonStats({ id, season }) {
  const f = useFootball();
  const { td } = useI18n();
  const playerMeta = f.data?.meta;
  const currentComplete =
    playerMeta?.complete === true &&
    playerMeta.actor?.kind === "player" &&
    playerMeta.actor.id === id &&
    playerMeta.currentSeason === season &&
    playerMeta.generation === compactGeneration(f.manifest);
  const seasonReady = Boolean(
    f.manifest &&
      id &&
      season &&
      (season !== f.season ||
        currentComplete ||
        !supportsCompactRead(f.manifest, "player") ||
        (!f.loading && Boolean(f.data || f.error))),
  );
  const history = useResource(
    playerHistoryKey(f.manifest, id, season),
    ({ signal }) =>
      loadPlayerHistory(f.manifest, id, {
        signal,
        season,
        cachedSeason: (value) => currentPlayerSeason(f, id, value),
      }),
    seasonReady,
  );
  const groups = useMemo(
    () =>
      playerSeasonGroups(
        playerHistoryInPeriod(history.value || [], id, f.filters?.advanced),
        id,
      ),
    [history.value, id, f.filters?.advanced?.from, f.filters?.advanced?.to],
  );
  return (
    <section className="player-season-history">
      <div className="season-section-heading">
        <h3>{td("player.overview.seasonAria", { season })}</h3>
      </div>
      <AsyncState resource={history}>
        {() =>
          groups.length ? (
            <SeasonTable
              groups={groups}
              id={id}
              caption={td("player.seasonStats.captionSeason", { season })}
            />
          ) : (
            <p className="club-note">
              {td("player.seasonStats.emptySeason")}
            </p>
          )
        }
      </AsyncState>
    </section>
  );
}

const NO_DISCIPLINE = new Map();

function PerformanceRows({
  id,
  history,
  season,
  competition,
  hasSeasons,
  children,
}) {
  const f = useFootball();
  const { t, td } = useI18n();
  const entries = history.value;
  const from = f.filters?.advanced?.from || "";
  const to = f.filters?.advanced?.to || "";
  const visibleEntries = useMemo(
    () => playerHistoryInPeriod(entries || [], id, { from, to }),
    [entries, id, from, to],
  );
  const baseGroups = useMemo(
    () => playerSeasonGroups(visibleEntries, id),
    [visibleEntries, id],
  );
  const exactCompetition = competition !== "all";
  const fixtureEnabled = Boolean(
    exactCompetition &&
    entries?.length &&
    f.client &&
    f.statusKnown &&
    /^l_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(competition) &&
    supportsCompactRead(f.manifest, "club"),
  );
  const fixtures = useResource(
    playerHistoryKey(f.manifest, id, season, competition) +
      ":team-fixtures:" +
      f.client?.id,
    ({ signal }) =>
      loadPlayerCompetitionFixtures(f.manifest, entries, id, competition, {
        client: f.client,
        signal,
      }),
    fixtureEnabled,
  );
  const detail = useMemo(
    () =>
      exactCompetition
        ? playerCompetitionHistory(
            entries || [],
            id,
            competition,
            fixtures.value || [],
            { from, to },
          )
        : null,
    [exactCompetition, entries, id, competition, fixtures.value, from, to],
  );
  const groups = detail?.groups || baseGroups;
  const matches = useMemo(
    () => [
      ...new Map(
        [
          visibleEntries.flatMap(({ data }) => data?.matches || []),
          ...(fixtures.value || []).map(({ match }) => match),
        ].map((match) => [match.id, match]),
      ).values(),
    ],
    [visibleEntries, fixtures.value],
  );
  const cardMatchIds = useMemo(
    () => [
      ...new Set(
        groups.flatMap(
          (group) =>
            group.cardMatchIds || group.profile.rows.map((row) => row.matchId),
        ),
      ),
    ],
    [groups],
  );
  const nativeMatches = useMemo(() => {
    const ids = new Set(cardMatchIds);
    return matches.filter(
      (match) => ids.has(match.id) && /^m_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(match.id),
    );
  }, [matches, cardMatchIds]);
  const disciplineEnabled = Boolean(
    f.client &&
    f.statusKnown &&
    nativeMatches.length &&
    (!fixtureEnabled || !fixtures.loading),
  );
  const discipline = useResource(
    playerHistoryKey(f.manifest, id, season, competition) +
      ":cards:" +
      nativeMatches
        .map(({ id }) => id)
        .sort()
        .join(","),
    ({ signal }) =>
      loadDisciplineByMatch(f.client, nativeMatches, id, { signal }),
    disciplineEnabled,
  );
  return (
    <>
      {season ? (
        <AsyncState resource={history}>
          {() =>
            groups.length ? (
              <>
                <SeasonTable
                  groups={groups}
                  id={id}
                  caption={
                    exactCompetition
                      ? td("player.seasonStats.captionComp")
                      : td("player.seasonStats.captionAll")
                  }
                  discipline={discipline.value || NO_DISCIPLINE}
                  singleCompetition={exactCompetition}
                  totalProfile={exactCompetition ? detail.profile : undefined}
                  totalCardMatchIds={
                    exactCompetition ? cardMatchIds : undefined
                  }
                  linkMatches
                />
                {fixtureEnabled && fixtures.loading && (
                  <Skeleton label={td("player.seasonStats.loadingSheets")} lines={2} />
                )}
                {fixtures.error && (
                  <p role="alert">
                    {td("player.seasonStats.sheetsError")}{" "}
                    <button onClick={fixtures.retry}>{t("errors.retry")}</button>
                  </p>
                )}
                {disciplineEnabled && discipline.loading && (
                  <Skeleton label={td("player.seasonStats.loadingCards")} lines={2} />
                )}
              </>
            ) : (
              <p className="club-note">
                {td("player.seasonStats.emptySelection")}
              </p>
            )
          }
        </AsyncState>
      ) : (
        <p className="club-note">
          {hasSeasons
            ? td("player.seasonStats.seasonUnavail")
            : td("player.seasonStats.noSeasons")}
        </p>
      )}
      {groups.length > 0 && (
        <>
          <PlayerCompetitionMatches
            groups={groups}
            matches={matches}
            sections={detail?.sections}
            disciplineByMatch={discipline.value}
          />
          {exactCompetition && (
            <p className="player-history-footnote">
              {td("player.seasonStats.presenceNote")}
            </p>
          )}
          {children}
        </>
      )}
    </>
  );
}

export function PlayerPerformanceStats({ id, children }) {
  const f = useFootball();
  const { t, td, locale } = useI18n();
  const params = useSearchParams();
  const routing = useResource(
    playerHistoryKey(f.manifest, id) + ":routes",
    async ({ signal }) => {
      const index = await playerRoutes(f.manifest, { players: [id] }, fetch, {
        signal,
      });
      return { index, seasons: playerHistorySeasons(index, id) };
    },
    Boolean(f.manifest && id),
  );
  const competition = params.get("performanceCompetition") || "all";
  const nationsLeagueLabel = td("nation.comp.nationsLeague");
  const competitionOptions = useMemo(() => {
    const known = new Map(
      (f.manifest?.competitions || []).map((item) => [item.id, item]),
    );
    known.set(UEFA_NATIONS_ID, {
      id: UEFA_NATIONS_ID,
      name: nationsLeagueLabel,
    });
    const ids = new Set(
      Object.values(routing.value?.index.routes[id] || {}).flat(),
    );
    if (
      routing.value &&
      playerHistorySeasons(routing.value.index, id, UEFA_NATIONS_ID).length
    )
      ids.add(UEFA_NATIONS_ID);
    return [...ids]
      .map((key) => ({
        id: key,
        name: known.get(key)?.name || td("player.seasonStats.unnamedComp"),
      }))
      .sort((a, b) => a.name.localeCompare(b.name, locale));
  }, [f.manifest, routing.value, id, nationsLeagueLabel, td, locale]);
  const validCompetition =
    competition === "all" ||
    competitionOptions.some(({ id }) => id === competition) ||
    (!routing.value &&
      (competition === UEFA_NATIONS_ID ||
        f.manifest?.competitions?.some(({ id }) => id === competition)));
  const selectedCompetitionName =
    competitionOptions.find(({ id }) => id === competition)?.name ||
    f.manifest?.competitions?.find(({ id }) => id === competition)?.name ||
    (competition === UEFA_NATIONS_ID
      ? nationsLeagueLabel
      : td("player.seasonStats.unavailComp"));
  const seasons = useMemo(
    () =>
      routing.value
        ? playerHistorySeasons(routing.value.index, id, competition)
        : [],
    [routing.value, id, competition],
  );
  const requested = params.get("performanceSeason");
  const preferred = requested ?? (competition === "all" ? f.season : "all");
  const season =
    preferred === "all"
      ? "all"
      : seasons.includes(preferred) ||
          (!routing.value &&
            f.manifest?.seasons?.some((item) => item.id === preferred))
        ? preferred
        : "";
  const history = useResource(
    playerHistoryKey(f.manifest, id, season, competition),
    ({ signal }) =>
      loadPlayerHistory(f.manifest, id, {
        signal,
        season: season === "all" ? undefined : season,
        competition,
        routing: routing.value?.index,
        cachedSeason: (value) =>
          currentPlayerSeason(f, id, value) ||
          cachedResource(playerHistoryKey(f.manifest, id, value))?.[0] ||
          cachedResource(playerHistoryKey(f.manifest, id))?.find(
            (entry) => entry.season === value,
          ),
      }),
    Boolean(validCompetition && season && (season !== "all" || routing.value)),
  );
  const selectSeason = (value) => {
    const url = new URL(window.location.href);
    url.searchParams.set("performanceSeason", value);
    window.history.replaceState(null, "", url);
  };
  const selectCompetition = (value) => {
    const url = new URL(window.location.href);
    if (value === "all")
      url.searchParams.delete("performanceCompetition");
    else url.searchParams.set("performanceCompetition", value);
    url.searchParams.set("performanceSeason", "all");
    window.history.replaceState(null, "", url);
  };
  return (
    <section
      className="player-season-history"
      aria-label={td("player.seasonStats.title")}
    >
      <PlayerProfileFilters>
        <div className="player-performance-filters">
          <CompetitionPicker
            value={competition}
            competitions={competition !== "all" && !competitionOptions.some(({ id }) => id === competition)
              ? [{ id: competition, name: selectedCompetitionName, disabled: !validCompetition }, ...competitionOptions]
              : competitionOptions}
            onChange={selectCompetition}
          />
          <SeasonSelect
            value={season}
            allLabel={td("player.seasonStats.allSeasons")}
            seasons={[
              ...(!season ? [{ value: "", label: td("player.seasonStats.seasonOptUnavail"), disabled: true }] : []),
              ...(season && season !== "all" && !seasons.includes(season) ? [season] : []),
              ...seasons,
            ]}
            onChange={selectSeason}
          />
        </div>
      </PlayerProfileFilters>
      <div className="season-section-heading">
        <h3>{td("player.seasonStats.title")}</h3>
      </div>
      {routing.error && (
        <p role="alert">
          {routing.error} <button onClick={routing.retry}>{t("errors.retry")}</button>
        </p>
      )}
      {!validCompetition ? (
        <p className="club-note">
          {td("player.seasonStats.compUnavailForPlayer")}
        </p>
      ) : (
        <PerformanceRows
          id={id}
          history={history}
          season={season}
          competition={competition}
          hasSeasons={seasons.length > 0}
        >
          {competition === "all" && season === f.season && children}
        </PerformanceRows>
      )}
    </section>
  );
}
