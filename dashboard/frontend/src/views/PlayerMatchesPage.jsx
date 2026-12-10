"use client";
import "../player-profile-redesign.css";

import React from "react";
import BackLink from "../components/BackLink.jsx";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import Layout from "../components/Layout.jsx";
import { MatchLink } from "../components/MatchLink.jsx";
import { AsyncState, Empty } from "../components/UI.jsx";
import PageFeedback from "../components/PageFeedback.jsx";
import { useFootball } from "../hooks/FootballContext.jsx";
import { nationalTeamName } from "../services/national-flags.js";
import { playerCareerGroups } from "../services/player-career.js";
import { matchExternalUrl } from "../services/player-competition-matches.js";
import {
  playerHistoryInPeriod,
  playerSeasonGroups,
  playerSeasonLog,
} from "../services/player-season-history.js";
import { isNationalTeamCompetition } from "../services/player-team-seasons.js";
import { useResource } from "../services/resources.js";
import {
  loadPlayerHistory,
  playerHistoryKey,
} from "../services/scouting-history.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeCountry } from "../i18n/countries.js";
import { formatLocalizedNumber, formatShortIsoDate } from "../i18n/formatters.js";

function groupSeason(key) {
  if (!key) return null;
  try {
    const group = JSON.parse(key);
    return Array.isArray(group) &&
      group.length === 2 &&
      typeof group[0] === "string" &&
      /^\d{4}(?:\/\d{4})?$/.test(group[0])
      ? group[0]
      : null;
  } catch {
    return null;
  }
}

function MatchResults({ rows, matches, label, season }) {
  const f = useFootball();
  const { td, locale } = useI18n();
  if (!rows.length) return <Empty>{td("player.matchesPage.none")}</Empty>;
  const byId = new Map(matches.map((match) => [match.id, match]));
  return (
    <section className="player-match-results" aria-label={td("player.tab.games")}>
      <h1 className="page-title">
        {td("player.matchesPage.heading", {
          name: rows[0].name || td("player.matchSec.thisPlayer"),
        })}
      </h1>
      <p className="player-match-scope">
        {[
          season && td("player.overview.seasonAria", { season }),
          label,
          td("player.matchesPage.playedCount", {
            count: formatLocalizedNumber(rows.length, 0, locale),
          }),
        ]
          .filter(Boolean)
          .join(" · ")}
      </p>
      <ul className="player-fixture-list">
        {rows.map((row) => {
          const match = byId.get(row.matchId);
          return (
            <li key={row.matchId}>
              {match ? (
                <MatchLink
                  match={match}
                  externalHref={matchExternalUrl(match)}
                  nationalTeams={isNationalTeamCompetition(
                    match.leagueId || row.leagueId,
                  )}
                />
              ) : (
                <div className="match-row">
                  <span className="match-date">
                    {formatShortIsoDate(row.date, locale)}
                  </span>
                  {/^m_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(row.matchId) ? (
                    <Link
                      href={f.href("/matchs/", {
                        id: row.matchId,
                        competition: row.leagueId || "",
                        sourceSeason: row.season || season,
                        tab: "results",
                      })}
                      prefetch={false}
                    >
                      {td("player.matchesPage.matchPage")}
                    </Link>
                  ) : (
                    td("player.matchesPage.matchUnavail")
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function HistoryMatches({ seasons, id, groupKey, competitionKey, season }) {
  const { td, lang } = useI18n();
  const group = groupKey
    ? playerSeasonGroups(seasons, id, { log: true }).find(
        (item) => item.key === groupKey,
      )
    : null;
  const detail = group?.competitions.find(
    (item) => JSON.stringify(item.key) === competitionKey,
  );
  const entry = seasons.find(
    (item) => item.season === (group?.season || season),
  );
  if (!entry || (groupKey && !group) || (competitionKey !== null && !detail))
    return <Empty>{td("player.matchesPage.scopeUnavail")}</Empty>;
  const national = group?.competitions.some(({ competition }) =>
    isNationalTeamCompetition(competition.id),
  );
  const team = national
    ? localizeCountry(nationalTeamName(group.team.name, entry.season), lang)
    : group?.team.name;
  return (
    <MatchResults
      // The log lists every played observation; a season's summary counts finished matches.
      rows={
        (detail?.profile || group?.profile || playerSeasonLog(entry, id)).rows
      }
      matches={entry.data?.matches || []}
      label={[team, detail?.competition.name].filter(Boolean).join(" · ")}
      season={entry.season}
    />
  );
}

function CareerMatches({ seasons, id, group, matchKey }) {
  const { td, lang } = useI18n();
  const entry = playerCareerGroups(seasons, id, { log: true })[group].find(
    (item) => item.key === matchKey,
  );
  if (!entry) return <Empty>{td("player.matchesPage.scopeUnavail")}</Empty>;
  const name =
    group === "selections"
      ? localizeCountry(nationalTeamName(entry.name, entry.seasons[0]), lang)
      : entry.name;
  return (
    <MatchResults
      rows={entry.profile.rows}
      matches={seasons.flatMap(({ data }) => data?.matches || [])}
      label={td("player.matchesPage.careerSum", { name })}
    />
  );
}

export default function PlayerMatchesPage({ currentRows } = {}) {
  const params = useSearchParams();
  const f = useFootball();
  const { td } = useI18n();
  const id = params.get("id") || "";
  const groupKey = params.get("matchGroup");
  const competitionKey = params.get("matchCompetition");
  const careerGroup = params.get("careerGroup");
  const careerKey = params.get("careerKey");
  const career = careerGroup !== null || careerKey !== null;
  const validCareer =
    ["clubs", "competitions", "selections"].includes(careerGroup) &&
    Boolean(careerKey) &&
    groupKey === null &&
    competitionKey === null;
  const returnToOverview =
    validCareer && params.get("playerView") === "overview";
  const selectedSeason = groupSeason(groupKey);
  const season = selectedSeason || params.get("season") || f.season;
  const valid = /^p_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id);
  const history = useResource(
    playerHistoryKey(f.manifest, id, career ? undefined : season),
    ({ signal }) =>
      loadPlayerHistory(f.manifest, id, {
        signal,
        season: career ? undefined : season,
      }),
    valid && currentRows === undefined && (!career || validCareer),
  );
  const back = new URLSearchParams(params.toString());
  back.delete("matchGroup");
  back.delete("matchCompetition");
  back.delete("careerGroup");
  back.delete("careerKey");
  if (valid) {
    back.set("playerView", returnToOverview ? "overview" : "stats");
    if (
      !career &&
      selectedSeason &&
      !(params.get("performanceCompetition") && params.get("performanceSeason"))
    )
      back.set("performanceSeason", selectedSeason);
  } else {
    back.delete("id");
    back.delete("playerView");
  }
  return (
    <Layout
      path="/joueurs/"
      title={td("player.matchesPage.title")}
      hideHeading
      performanceComparison={false}
    >
      <BackLink
        className="inline-link competition-back"
        href={`/joueurs/${back.size ? `?${back}` : ""}`}
        label={
          valid
            ? returnToOverview
              ? td("player.matchesPage.backOverview")
              : td("player.matchesPage.backStats")
            : td("player.matchesPage.backAll")
        }
      />
      {!valid ? (
        <Empty>{td("player.matchesPage.playerUnavail")}</Empty>
      ) : career && !validCareer ? (
        <Empty>{td("player.matchesPage.scopeUnavail")}</Empty>
      ) : currentRows !== undefined ? (
        <MatchResults
          rows={currentRows}
          matches={f.data.matches}
          season={season}
        />
      ) : (
        <AsyncState resource={history}>
          {(seasons) =>
            career ? (
              <CareerMatches
                seasons={seasons}
                id={id}
                group={careerGroup}
                matchKey={careerKey}
              />
            ) : (
              <HistoryMatches
                seasons={playerHistoryInPeriod(
                  seasons,
                  id,
                  f.filters?.advanced,
                )}
                id={id}
                groupKey={groupKey}
                competitionKey={competitionKey}
                season={season}
              />
            )
          }
        </AsyncState>
      )}
      {valid && (
        <PageFeedback
          entityType="player"
          entityName={currentRows?.[0]?.name || ""}
          entityId={id}
          fallbackPath="/joueurs/matchs"
        />
      )}
    </Layout>
  );
}
