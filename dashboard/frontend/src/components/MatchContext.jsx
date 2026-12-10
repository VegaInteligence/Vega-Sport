"use client";
import React from "react";
import Link from "next/link";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { useResource } from "../services/resources.js";
import {
  matchResourceKey,
  validateMatchPublication,
} from "../services/match-resources.js";
import { loadSeason } from "../season_data.js";
import {
  headToHeadFixtures,
  loadClubSeasonDetail,
  mergeSeasonData,
  playerRoutes,
} from "../services/scouting-history.js";
import { supportsCompactRead } from "../services/compact-reads.js";
import {
  beforeMatch,
  clubMetric,
  clubSquad,
  clubSummary,
  normalizedFixture,
} from "../services/club-analysis.js";
import { isNumber, number, seasonLabel } from "../services/format.js";
import { headToHeadNote } from "../services/head-to-head.js";
import { AsyncState, Card, Empty, Media } from "./UI.jsx";
import { MatchLink } from "./MatchLink.jsx";
import { StatRows } from "./StatRows.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import { localizePositionBucket } from "../i18n/domain.js";
import {
  formatShortDate,
  localizeHeadToHeadNote,
  localizeResultLetter,
  localizeResultWord,
} from "../i18n/details-client.js";

async function contextData(f, match, { signal } = {}) {
  validateMatchPublication(f.manifest || f.client, match);
  const season = seasonLabel(match.season || f.season);
  const canReuseFullSeason =
    f.data.meta?.currentSeason === season && !f.data.meta?.actor;
  const compactClubs = supportsCompactRead(f.manifest, "club");
  // GH #394 SP-5: launch both compact club season reads immediately in parallel with
  // playerRoutes (using played=1 & detail=preview when advertised) instead of serially
  // waiting on /api/scouting/routes first.
  const routesPromise = playerRoutes(
    f.manifest,
    { teams: [match.home.id, match.away.id] },
    fetch,
    { signal },
  );
  const clubReadsPromise =
    !canReuseFullSeason && compactClubs
      ? Promise.all(
          [match.home.id, match.away.id].map((id) =>
            loadClubSeasonDetail(f.manifest, id, season, {
              signal,
              preview: true,
            }),
          ),
        ).then(mergeSeasonData)
      : null;
  // Always attach a rejection handler before awaiting routesPromise so mid-load aborts never emit unhandledRejection.
  clubReadsPromise?.catch(() => {});
  const index = await routesPromise;
  const home = index.clubRoutes?.[match.home.id] || {},
    away = index.clubRoutes?.[match.away.id] || {};
  const leagues = new Set(
    [match.leagueId, ...(home[season] || []), ...(away[season] || [])].filter(
      Boolean,
    ),
  );
  const loaded = new Set(f.data.competitions.map((c) => c.id));
  const shared = new Set([match.leagueId].filter(Boolean));
  for (const year of Object.keys(home))
    for (const id of home[year]) if (away[year]?.includes(id)) shared.add(id);
  // The season already on the page serves as it is. Otherwise each club's own season
  // is read (its matches and players), never the whole season of every league.
  const seasonData = () =>
    canReuseFullSeason && [...leagues].every((id) => loaded.has(id))
      ? f.data
      : clubReadsPromise ||
        (compactClubs
          ? Promise.all(
              [match.home.id, match.away.id].map((id) =>
                loadClubSeasonDetail(f.manifest, id, season, {
                  signal,
                  preview: true,
                }),
              ),
            ).then(mergeSeasonData)
          : loadSeason(f.manifest, season, fetch, leagues, { signal }));
  const [data, meetings] = await Promise.all([
    seasonData(),
    headToHeadFixtures(match.home.id, match.away.id, shared, { signal }),
  ]);
  const fixtures = [
    ...new Map(
      meetings.map((raw) => {
        const m = normalizedFixture(raw);
        return [m.id, m];
      }),
    ).values(),
  ];
  return { data, season, fixtures };
}
function restDays(club, match) {
  const latest = club.forms[0]?.match;
  if (!latest) return null;
  const current = Date.parse(match.timeUtc || match.date),
    previous = Date.parse(latest.timeUtc || latest.date);
  return Number.isFinite(current) && Number.isFinite(previous)
    ? Math.floor((current - previous) / 86400000)
    : null;
}
function TeamForm({ club, match, side }) {
  const f = useFootballData();
  const { t, td, lang, locale } = useI18n();
  const rest = restDays(club, match);
  return (
    <section className={`context-team context-team--${side}`}>
      <header>
        <Media name={club.name} url={match[side].imageUrl || club.imageUrl} />
        <div>
          <strong>{club.name}</strong>
          <span>
            {club.matches
              ? `${t(pluralKey("common.match", club.matches), { count: club.matches })} · ${club.wins}${localizeResultLetter("V", lang)} ${club.draws}${localizeResultLetter("N", lang)} ${club.losses}${localizeResultLetter("D", lang)}`
              : td("match.noPriorResults")}
            {isNumber(rest) && ` · ${td("match.restDays", { days: rest })}`}
          </span>
        </div>
      </header>
      {club.forms.length > 0 && (
        <ol className="context-results">
          {club.forms.slice(0, 5).map((form) => {
            const opponent =
              form.side === "home" ? form.match.away : form.match.home;
            return (
              <li key={form.match.id}>
                <Link prefetch={false}
                  href={f.href("/matchs/", {
                    tab: "results",
                    id: form.match.id,
                    competition: form.match.leagueId,
                    sourceSeason: form.match.season,
                  })}
                  title={`${localizeResultWord(form.result, t)} · ${form.match.league || ""}`}
                >
                  <span className="context-date">{formatShortDate(form.match.date, locale)}</span>
                  <span className="context-venue">
                    {form.side === "home" ? td("match.homeShort") : td("match.awayShort")}
                  </span>
                  <span className="context-opponent">
                    <Media name={opponent.name} url={opponent.imageUrl} />
                    {opponent.name}
                  </span>
                  <span className="context-score" data-result={form.result}>
                    {form.scoreFor}–{form.scoreAgainst}
                  </span>
                </Link>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
/** The seven rows of the season before the kick-off (« Repères de la saison », the preview's face-to-face, § 81.6). */
export function seasonStatRows(home, away) {
  const stat = (key, label, get, format = "double", lowerIsBetter = false) => ({
    key,
    label,
    format,
    lowerIsBetter,
    home: home.matches ? get(home) : null,
    away: away.matches ? get(away) : null,
  });
  return [
    stat(
      "points",
      "Points / match",
      (c) => clubMetric(c, "pointsPerMatch").value,
    ),
    stat(
      "goalsFor",
      "Buts marqués / match",
      (c) => clubMetric(c, "goalsFor").value,
    ),
    stat(
      "goalsAgainst",
      "Buts encaissés / match",
      (c) => clubMetric(c, "goalsAgainst").value,
      "double",
      true,
    ),
    stat(
      "expected_goals_for",
      "xG pour / match",
      (c) => clubMetric(c, "xgFor").value,
    ),
    stat(
      "expected_goals_against",
      "xG contre / match",
      (c) => clubMetric(c, "xgAgainst").value,
      "double",
      true,
    ),
    stat("shots", "Tirs / match", (c) => clubMetric(c, "shotsFor").value),
    // Season averages of two teams are not shares of one match: no split bar.
    stat(
      "possession",
      "Possession moyenne (%)",
      (c) => clubMetric(c, "possession").value,
      "integer",
    ),
  ];
}
function Content({ match, value }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const rawHome = clubSummary(value.data, match.home.id, { before: match }),
    rawAway = clubSummary(value.data, match.away.id, { before: match });
  const home = rawHome.name === "Club" && match.home?.name ? { ...rawHome, name: match.home.name } : rawHome,
    away = rawAway.name === "Club" && match.away?.name ? { ...rawAway, name: match.away.name } : rawAway;
  const h2h = value.fixtures
    .filter(
      (m) =>
        m.status === "finished" &&
        beforeMatch(m, match) &&
        [match.home.id, match.away.id].includes(m.home.id) &&
        [match.home.id, match.away.id].includes(m.away.id) &&
        isNumber(m.home.score) &&
        isNumber(m.away.score),
    )
    .sort((a, b) =>
      String(b.timeUtc || b.date).localeCompare(String(a.timeUtc || a.date)),
    );
  const h2hRecord = { [match.home.id]: 0, [match.away.id]: 0, draws: 0 };
  for (const m of h2h)
    if (m.home.score === m.away.score) h2hRecord.draws++;
    else h2hRecord[m.home.score > m.away.score ? m.home.id : m.away.id]++;
  const h2hNote = localizeHeadToHeadNote(headToHeadNote(h2h, match.home, match.away), td);
  const stats = seasonStatRows(home, away);
  const players = [home, away].map((club) =>
    clubSquad(value.data, club)
      .profiles.filter((p) => p.matches > 0)
      .slice(0, 5),
  );
  return (
    <div className="match-context">
      <div className="research-context">
        <strong>{td("match.beforeDate", { date: formatShortDate(match.timeUtc || match.date, locale) })}</strong>
        <span>{td("match.contextBanner", { season: value.season })}</span>
      </div>
      <div className="match-overview-grid">
        <Card title={td("match.formBefore")}>
          <div className="context-teams">
            <TeamForm club={home} match={match} side="home" />
            <TeamForm club={away} match={match} side="away" />
          </div>
        </Card>
        <Card title={td("match.seasonBenchmarks")}>
          {home.matches || away.matches ? (
            <StatRows match={match} stats={stats} />
          ) : (
            <Empty>{td("match.noPriorMatches")}</Empty>
          )}
        </Card>
        {/* With no previous meeting the card goes and the players' card takes the whole row,
            one team per half (FAILURE_MODES § 70). */}
        {h2h.length > 0 && (
          <Card
            title={td("match.prevMeetings")}
            action={
              <span className="data-source-tag">
                {match.home.name} {h2hRecord[match.home.id]} · {td("match.drawsPlural")}{" "}
                {h2hRecord.draws} · {match.away.name} {h2hRecord[match.away.id]}
              </span>
            }
          >
            {h2hNote && <p className="match-context-note">{h2hNote}</p>}
            <div className="club-match-list">
              {h2h.slice(0, 6).map((m) => (
                <MatchLink key={m.id} match={m} />
              ))}
            </div>
          </Card>
        )}
        <Card title={td("match.mostUsedPlayers")} className={h2h.length ? "" : "match-overview-wide"}>
          <div className="context-players">
            {[home, away].map((club, i) => (
              <section key={club.id}>
                <h3>{club.name}</h3>
                {players[i].length ? (
                  <ol>
                    {players[i].map((player) => (
                      <li key={player.id}>
                        <Link prefetch={false}
                          href={f.href("/joueurs/", {
                            id: player.id,
                            season: value.season,
                            league: "",
                            q: "",
                          })}
                        >
                          <Media
                            name={player.name}
                            url={player.imageUrl}
                            className="player-avatar"
                          />
                          <span>
                            <strong>{player.name}</strong>
                            <small>{player.role?.label ? localizePositionBucket(player.role.label, t) : t("home.colPlayer")}</small>
                          </span>
                          <b>{number(player.minutes)} min</b>
                        </Link>
                      </li>
                    ))}
                  </ol>
                ) : (
                  <Empty>{td("match.noPriorMinutes")}</Empty>
                )}
              </section>
            ))}
          </div>
        </Card>
      </div>
    </div>
  );
}
/** The two clubs' season before the kick-off and their meetings: one read, shared by the preview's blocks (§ 81). */
export function useMatchContext(match) {
  const f = useFootballData();
  return useResource(
    matchResourceKey(
      f.manifest || f.client,
      "context",
      match,
      match.leagueId,
      match.season,
    ),
    ({ signal }) => contextData(f, match, { signal }),
    Boolean(match.leagueId && match.season),
  );
}
export default function MatchContext({ match }) {
  const { td } = useI18n();
  const resource = useMatchContext(match);
  if (!match.leagueId || !match.season)
    return (
      <Card title={td("match.contextTitle")}>
        <Empty>{td("match.missingCompSeason")}</Empty>
      </Card>
    );
  return (
    <AsyncState resource={resource}>
      {(value) => <Content match={match} value={value} />}
    </AsyncState>
  );
}
