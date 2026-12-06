import React, { useState } from "react";
import Link from "next/link";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { AsyncState, Empty, Media } from "./UI.jsx";
import { Term } from "./Hint.jsx";
import SelectPill from "./SelectPill.jsx";
import { ZoneLegend } from "./CompetitionStandings.jsx";
import { ZONES } from "../services/standings-zones.js";
import { number } from "../services/format.js";
import { matchdayLabel, shortClub, useLeagueHistory } from "../services/league-history.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import { formatShortDate, localizeRoundLabel } from "../i18n/details-client.js";

/** A club of an archived season: a link to its page when the site holds it, its name otherwise. */
function Club({ club, className, crestAfter = false }) {
  const f = useFootballData();
  const crest = <Media name={club.name} url={club.imageUrl} />;
  const body = crestAfter ? <><span>{club.name}</span>{crest}</> : <>{crest} <span>{club.name}</span></>;
  return club.id ? (
    <Link className={className} href={f.href("/clubs/", { id: club.id, season: f.season })} prefetch={false}>{body}</Link>
  ) : (
    <span className={className}>{body}</span>
  );
}

const STANDING_COLS = [
  ["Pts", "competitions.colPts"],
  ["J", "competitions.colPlayed"],
  ["G", "competitions.colWon"],
  ["N", "competitions.colDrawn"],
  ["D", "competitions.colLost"],
  ["BP", "competitions.colGF"],
  ["BC", "competitions.colGA"],
  ["Diff.", "competitions.colGD"],
];

function Table({ rows }) {
  const { t, td } = useI18n();
  const zones = rows.map((r) => r.zone);
  const zoneTitle = (zoneKey) => {
    if (!zoneKey) return undefined;
    const trKey = `competitions.zone.${zoneKey}`;
    const localized = t(trKey);
    return localized !== trKey ? localized : ZONES[zoneKey]?.label;
  };
  return (
    <div className="competition-standings">
      <div className="table-scroll standings-scroll" role="region" aria-label={t("competitions.standingsRegionAria")} tabIndex={0}>
        <table className="data-table standings-table">
          <caption className="sr-only">{t("competitions.standingsTab")}</caption>
          <thead>
            <tr>
              <th scope="col">#</th>
              <th scope="col"><Term label="Équipe">{t("report.teamCol")}</Term></th>
              {STANDING_COLS.map(([canonical, key]) => (
                <th scope="col" key={canonical}><Term label={canonical}>{t(key)}</Term></th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const diff = r.goalsFor - r.goalsAgainst;
              return (
                <tr key={r.rank} data-zone={r.zone || undefined} title={zoneTitle(r.zone)}>
                  <td>{r.rank}</td>
                  <th scope="row"><Club club={r.team} className="standings-team" /></th>
                  <td className="standings-points" title={r.deduction ? td("comp.hist.pointsDeducted", { count: r.deduction }) : undefined}>
                    {r.points}{r.deduction ? "*" : ""}
                  </td>
                  <td>{r.played}</td>
                  <td>{r.wins}</td>
                  <td>{r.draws}</td>
                  <td>{r.losses}</td>
                  <td>{r.goalsFor}</td>
                  <td>{r.goalsAgainst}</td>
                  <td>{diff > 0 ? "+" : ""}{diff}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <ZoneLegend zones={zones} observed />
    </div>
  );
}

function Matchdays({ groups }) {
  const { td, locale } = useI18n();
  const [index, setIndex] = useState(groups.length - 1);
  const current = groups[Math.min(Math.max(index, 0), groups.length - 1)];
  if (!current) return <Empty>{td("comp.hist.noMatch")}</Empty>;
  const label = localizeRoundLabel(matchdayLabel(current), td, locale);
  return (
    <section className="matchday-schedule" aria-label={td("match.matchesByRoundAria")}>
      <div className="matchday-toolbar">
        <h3 className="matchday-heading" aria-live="polite">{label}</h3>
        <nav className="matchday-navigation" aria-label={td("match.roundsNavAria")}>
          <button type="button" className="button button-secondary matchday-arrow" aria-label={td("match.prevRound")} disabled={index <= 0} onClick={() => setIndex(index - 1)}>←</button>
          <SelectPill
            controlId="matchday-choice"
            label={td("match.chooseRound")}
            value={String(index)}
            options={groups.map((g, i) => ({
              value: String(i),
              label: localizeRoundLabel(matchdayLabel(g), td, locale),
            }))}
            onChange={(val) => setIndex(Number(val))}
          />
          <button type="button" className="button button-secondary matchday-arrow" aria-label={td("match.nextRound")} disabled={index >= groups.length - 1} onClick={() => setIndex(index + 1)}>→</button>
        </nav>
      </div>
      {current.matches.map((m, i) => (
        <div className="match-row" key={i}>
          <span className="match-date">{m.date ? formatShortDate(m.date, locale) : ""}</span>
          <span className="match-teams">
            <Club club={m.home} className="team-name home-team" crestAfter />
            <strong className="score">{m.score ? `${m.score[0]} – ${m.score[1]}` : "–"}</strong>
            <Club club={m.away} className="team-name" />
          </span>
        </div>
      ))}
    </section>
  );
}

function Players({ players }) {
  const { t, td } = useI18n();
  const [all, setAll] = useState(false);
  const appearances = players.kind === "appearances";
  const rows = all ? players.rows : players.rows.slice(0, 30);
  if (!players.rows.length) return <Empty>{td("comp.hist.noScorerArchive")}</Empty>;
  return (
    <div className="league-race-view">
      <div className="table-scroll" role="region" aria-label={t("home.seasonScorersTitle")} tabIndex={0}>
        <table className="data-table league-race-table" aria-label={t("home.seasonScorersTitle")}>
          <thead>
            <tr>
              <th scope="col">#</th>
              <th scope="col">{t("home.colPlayer")}</th>
              {appearances && <th scope="col" className="league-race-minutes">{t("report.minutes")}</th>}
              {appearances && <th scope="col" className="league-race-minutes">{td("comp.hist.assistsCol")}</th>}
              <th scope="col">{t("home.goals")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((p, i) => (
              <tr key={`${p.name}:${p.club.name}`}>
                <td className="league-race-rank">{i + 1}</td>
                <th scope="row">
                  <span className="power-ranking-name">
                    <Media name={p.name} url={p.imageUrl} className="player-avatar" />
                    <span>
                      <strong>{p.name}</strong>
                      <small>{p.club.name}{appearances ? ` · ${t(pluralKey("common.match", p.matches), { count: p.matches })}` : ""}</small>
                    </span>
                  </span>
                </th>
                {appearances && <td className="league-race-minutes">{number(p.minutes)}</td>}
                {appearances && <td className="league-race-minutes">{p.assists}</td>}
                <td><span className="rating-pill">{p.goals}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {players.incomplete && <p className="standings-note">{td("comp.hist.incompleteSheets")}</p>}
      {!all && players.rows.length > rows.length && (
        <button type="button" className="button button-secondary" onClick={() => setAll(true)}>
          {td("comp.hist.allNPlayers", { count: players.rows.length })}
        </button>
      )}
    </div>
  );
}

/** The side column: the season in four lines, then its last matchday. */
export function LeagueHistoryRail({ value }) {
  const { t, td, locale } = useI18n();
  const s = value.summary;
  const last = value.matchdays.at(-1);
  return (
    <aside className="competition-highlights competition-highlights--level" aria-label={td("comp.hist.theSeasonAria")}>
      <section className="card competition-highlights-card competition-level">
        <div className="card-header"><h2 className="card-title">{td("comp.hist.seasonTitle", { season: value.season })}</h2></div>
        <div className="card-body">
          <ul className="competition-level-rows" aria-label={td("comp.hist.theSeasonAria")}>
            {s.champion && <li><span>{td("comp.hist.champion")}</span><span>{s.champion.team.name} · {s.champion.points} {t("common.pts")}</span></li>}
            {s.topScorer && <li><span>{td("comp.hist.topScorer")}</span><span>{s.topScorer.name} · {s.topScorer.goals}</span></li>}
            {s.goalsPerMatch != null && <li><span>{td("comp.hist.goalsPerMatch")}</span><span>{number(s.goalsPerMatch, 2)}</span></li>}
            {s.relegated.length > 0 && <li><span>{td("comp.hist.relegated")}</span><span>{s.relegated.map((team) => shortClub(team.name)).join(", ")}</span></li>}
          </ul>
        </div>
      </section>
      {last && (
        <section className="card competition-highlights-card">
          <div className="card-header"><h2 className="card-title">{localizeRoundLabel(matchdayLabel(last), td, locale)}</h2></div>
          <div className="card-body">
            {last.matches.slice(0, 6).map((m, i) => (
              <div className="competition-highlight-match" key={i}>
                <span className="competition-highlight-date">{m.date ? formatShortDate(m.date, locale) : ""}</span>
                {[[m.home, m.score?.[0]], [m.away, m.score?.[1]]].map(([club, goals], k) => (
                  <span className="competition-highlight-team" key={k}>
                    <Media name={club.name} url={club.imageUrl} />
                    <span className="competition-highlight-name">{club.name}</span>
                    <strong className="competition-highlight-score">{goals ?? ""}</strong>
                  </span>
                ))}
              </div>
            ))}
          </div>
        </section>
      )}
    </aside>
  );
}

/** An archived season's view: the table, the matchdays or the players (`view`), from GET /api/league-history. */
export function LeagueHistoryView({ resource, view }) {
  const { td } = useI18n();
  return (
    <AsyncState resource={resource}>
      {(value) =>
        !value ? (
          <Empty>{td("comp.hist.seasonUnavailable")}</Empty>
        ) : view === "matches" ? (
          <Matchdays key={value.season} groups={value.matchdays} />
        ) : view === "players" ? (
          <Players players={value.players} />
        ) : (
          <Table rows={value.standings} />
        )
      }
    </AsyncState>
  );
}

export { useLeagueHistory };
