"use client";
import React, { useMemo, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { positionOf } from "../services/player-profile.js";
import { isNationalTeamCompetition } from "../services/player-team-seasons.js";
import {
  nationalFlagCode,
  nationalTeamName,
} from "../services/national-flags.js";
import {
  competitionMatchRows,
  matchExternalUrl,
} from "../services/player-competition-matches.js";
import { Media, Segments } from "./UI.jsx";
import NationalFlag from "./NationalFlag.jsx";
import { playerCompetitionHref } from "../services/player-competition-navigation.js";
import { matchGrade10 } from "../services/grades.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeCountry } from "../i18n/countries.js";
import { localizePositionBucket } from "../i18n/domain.js";
import {
  formatLocalizedNumber,
  formatShortIsoDate,
  localizeParticipationStatus,
} from "../i18n/details-client.js";
import styles from "./PlayerCompetitionMatches.module.css";
import { Term } from "./Hint.jsx";

function Team({ team, national, season }) {
  const { td, lang } = useI18n();
  if (!team) return <span>{td("player.compMatches.unknownTeam")}</span>;
  const name = national
    ? localizeCountry(nationalTeamName(team.name, season), lang)
    : team.name;
  return (
    <span className={styles.team}>
      {national && nationalFlagCode(team.name, season) ? (
        <NationalFlag
          name={team.name}
          season={season}
          className={styles.crest}
        />
      ) : team.imageUrl ? (
        <Media name={name} url={team.imageUrl} className={styles.crest} />
      ) : null}
      <span>{name || td("player.compMatches.unknownTeam")}</span>
    </span>
  );
}
function Score({ match, f }) {
  const { td, locale } = useI18n();
  if (!match) return <span>—</span>;
  const home = match.home?.score ?? match.score_home;
  const away = match.away?.score ?? match.score_away;
  const value =
    match.status === "not_started" || match.finished === false
      ? td("player.compMatches.upcoming")
      : `${formatLocalizedNumber(home, 0, locale)} – ${formatLocalizedNumber(away, 0, locale)}`;
  const external = matchExternalUrl(match);
  if (external)
    return (
      <a
        href={external}
        target="_blank"
        rel="noreferrer"
        aria-label={td("player.compMatches.seeMatchScore", { score: value })}
      >
        {value}
      </a>
    );
  if (
    !match.id ||
    String(match.id).startsWith("uefa:") ||
    match.fixtureIdentityUncertain
  )
    return <span>{value}</span>;
  return (
    <Link
      prefetch={false}
      href={f.href("/matchs/", {
        id: match.id,
        competition: match.leagueId || match.league?.id || "",
        sourceSeason: match.season || "",
        tab: "results",
      })}
      aria-label={td("player.compMatches.seeMatchScore", { score: value })}
    >
      {value}
    </Link>
  );
}
export const DISCIPLINE_COLUMNS = [
  ["yellow", "yellow", "Cartons jaunes"],
  ["secondYellow", "double", "Deuxièmes jaunes"],
  ["directRed", "red", "Rouges directs"],
];
export const CardHeading = ({ color, text }) => (
  <span className={styles.cardHeading} title={text}>
    <i className={styles[color]} aria-hidden="true" />
    <span className="sr-only">{text}</span>
  </span>
);
export default function PlayerCompetitionMatches({
  groups = [],
  matches = [],
  disciplineByMatch,
  sections: suppliedSections,
}) {
  const f = useFootballData(),
    { t, td, lang, locale } = useI18n(),
    params = useSearchParams(),
    [view, setView] = useState("compact");
  const sections = useMemo(
    () =>
      suppliedSections ||
      groups.flatMap((group) =>
        group.competitions.map((entry) => ({
          group,
          entry,
          rows: competitionMatchRows(entry.profile.rows, matches),
        })),
      ),
    [groups, matches, suppliedSections],
  );
  if (!sections.length)
    return <p>{td("player.compMatches.empty")}</p>;
  return (
    <section className={styles.matches} aria-label={td("player.compMatches.aria")}>
      <div className={styles.controls}>
        <h3>{td("player.compMatches.title")}</h3>
        <Segments
          label={td("player.compMatches.viewAria")}
          value={view}
          onChange={setView}
          items={[
            ["compact", td("player.compMatches.compact")],
            ["detailed", td("player.compMatches.detailed")],
          ]}
        />
      </div>
      {sections.map(({ group, entry, rows }) => {
        const national = isNationalTeamCompetition(entry.competition.id);
        const teamName = national
          ? localizeCountry(nationalTeamName(group.team.name, group.season), lang)
          : group.team.name;
        return (
          <section key={`${group.key}:${entry.key}`} className={styles.section}>
            <h4>
              {teamName} ·{" "}
              <Link
                className="player-competition-link"
                prefetch={false}
                href={playerCompetitionHref(
                  params,
                  group.profile?.id || entry.profile.id,
                  entry.competition.id,
                )}
              >
                {entry.competition.name}
              </Link>
              {" · "}
              {group.season}
            </h4>
            <div className={styles.scroll}>
              <table className={styles.table}>
                <caption className="sr-only">
                  {td("player.compMatches.caption", {
                    team: teamName,
                    comp: entry.competition.name,
                    season: group.season,
                  })}
                </caption>
                <thead>
                  <tr>
                    <th scope="col"><Term label="Date">{t("report.dateCol")}</Term></th>
                    <th scope="col"><Term label="Domicile">{t("filters.venue.home")}</Term></th>
                    <th scope="col"><Term label="Score">{t("report.scoreCol")}</Term></th>
                    <th scope="col"><Term label="Extérieur">{t("filters.venue.away")}</Term></th>
                    {suppliedSections && (
                      <th scope="col">
                        <Term label="Participation">{td("player.compMatches.colParticipation")}</Term>
                      </th>
                    )}
                    <th scope="col"><Term label="Poste">{t("home.colPosition")}</Term></th>
                    <th scope="col"><Term label="Buts">{t("home.goals")}</Term></th>
                    <th scope="col"><Term label="Passes déc.">{t("home.assistsShort")}</Term></th>
                    <th scope="col"><Term label="Min.">{td("player.games.colMin")}</Term></th>
                    {DISCIPLINE_COLUMNS.map(([key, color]) => (
                      <th scope="col" key={key}>
                        <CardHeading color={color} text={td(`player.compMatches.${key}`)} />
                      </th>
                    ))}
                    {view === "detailed" && (
                      <>
                        <th scope="col"><Term>xG</Term></th>
                        <th scope="col"><Term>xA</Term></th>
                        <th scope="col"><Term label="Note /10">{t("common.matchGrade")}</Term></th>
                      </>
                    )}
                  </tr>
                </thead>
                <tbody>
                  {rows.map(({ row, match, status, statusLabel }) => {
                    const matchId = row?.matchId || match?.id;
                    const cards = disciplineByMatch?.get(matchId);
                    const pos = positionOf(row);
                    return (
                      <tr key={matchId} data-participation={status}>
                        <td>{formatShortIsoDate(match?.date || row?.date, locale)}</td>
                        <td>
                          <Team
                            team={match?.home}
                            national={national}
                            season={group.season}
                          />
                        </td>
                        <td className={styles.score}>
                          <Score match={match} f={f} />
                        </td>
                        <td>
                          <Team
                            team={match?.away}
                            national={national}
                            season={group.season}
                          />
                        </td>
                        {suppliedSections && (
                          <td className={styles.participation}>
                            {localizeParticipationStatus(status, td, statusLabel)}
                          </td>
                        )}
                        <td>{pos ? localizePositionBucket(pos.label, t) : "—"}</td>
                        <td>{formatLocalizedNumber(row?.goals, 0, locale)}</td>
                        <td>{formatLocalizedNumber(row?.assists, 0, locale)}</td>
                        <td>{formatLocalizedNumber(row?.minutes, 0, locale)}</td>
                        {DISCIPLINE_COLUMNS.map(([key]) => (
                          <td key={key}>{formatLocalizedNumber(cards?.[key], 0, locale)}</td>
                        ))}
                        {view === "detailed" && (
                          <>
                            <td>{formatLocalizedNumber(row?.xg, 2, locale)}</td>
                            <td>{formatLocalizedNumber(row?.xa, 2, locale)}</td>
                            <td>{formatLocalizedNumber(matchGrade10(row?.grade), 1, locale)}</td>
                          </>
                        )}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            {!rows.length && <p>{td("player.compMatches.emptyRows")}</p>}
          </section>
        );
      })}
    </section>
  );
}
