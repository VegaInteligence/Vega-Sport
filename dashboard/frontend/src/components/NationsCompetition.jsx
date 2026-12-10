"use client";
import React, { useMemo, useState } from "react";
import Icon from "./Icon.jsx";
import { AsyncState, Card, Segments } from "./UI.jsx";
import EditionHeader, { useEditionPage } from "./EditionHeader.jsx";
import { CupMatchList } from "./CupCompetition.jsx";
import KnockoutBracket from "./KnockoutBracket.jsx";
import { useResource } from "../services/resources.js";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { cupMatchHref } from "../services/cup-matches.js";
import { cupWorkerSnapshot } from "../services/cup-worker-client.js";
import { nationsStandings } from "../services/nations-standings.js";
import NationalFlag from "./NationalFlag.jsx";
import { Term } from "./Hint.jsx";
import { Heat } from "./SeasonProjection.jsx";
import { nationsProjectionRows, useNationsProjection } from "../services/nations-projection.js";
import { nationName } from "../services/nations.js";
import { number } from "../services/format.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeCountry } from "../i18n/countries.js";
import { localizeNationsColumn } from "../i18n/details-client.js";

function Groups({ matches }) {
  const { t, td, lang } = useI18n();
  const groups = useMemo(() => nationsStandings(matches), [matches]);
  return <>
    <div className="nations-groups">
      {groups.map((group) => <section className="nations-group" key={group.group}>
        <h3>{td("comp.round.group", { name: group.group })}</h3>
        <div className="table-scroll"><table className="data-table nations-table" aria-label={td("comp.nations.groupStandingsAria", { group: group.group })}>
          <thead>
            <tr>
              <th scope="col">#</th>
              <th scope="col"><Term label="Équipe">{t("report.teamCol")}</Term></th>
              <th scope="col"><Term label="J">{t("competitions.colPlayed")}</Term></th>
              <th scope="col"><Term label="G">{t("competitions.colWon")}</Term></th>
              <th scope="col"><Term label="N">{t("competitions.colDrawn")}</Term></th>
              <th scope="col"><Term label="D">{t("competitions.colLost")}</Term></th>
              <th scope="col"><Term label="BP">{t("competitions.colGF")}</Term></th>
              <th scope="col"><Term label="BC">{t("competitions.colGA")}</Term></th>
              <th scope="col"><Term label="Diff.">{t("competitions.colGD")}</Term></th>
              <th scope="col"><Term label="Pts">{t("competitions.colPts")}</Term></th>
            </tr>
          </thead>
          <tbody>{group.rows.map((team) => <tr key={team.id}><td>{team.position}</td><th scope="row"><span className="national-team"><NationalFlag name={team.name} season="2026/2027" />{localizeCountry(team.name, lang)}</span></th><td>{team.played}</td><td>{team.wins}</td><td>{team.draws}</td><td>{team.losses}</td><td>{team.goals}</td><td>{team.against}</td><td>{team.difference > 0 ? "+" : ""}{team.difference}</td><td><strong>{team.points}</strong></td></tr>)}</tbody>
        </table></div>
      </section>)}
    </div>
    <p className="nations-note">{td("cup.groupsDerivedNote")}{groups.some((group) => group.unresolved) ? ` ${td("comp.nations.unresolvedTiebreak")}` : ""}</p>
  </>;
}
/** The league's groups replayed to their end (125): each nation's chance of each place, and League A's Final Four. */
function Projection({ projection, league }) {
  const { t, td, lang } = useI18n();
  const { rows, columns } = nationsProjectionRows(projection, league);
  const localizedCols = columns.map((col) => localizeNationsColumn(col, td, lang));
  return <>
    <div className="table-scroll standings-scroll" role="region" aria-label={td("comp.nations.projectionAria")} tabIndex={0}>
      <table className="data-table standings-table season-projection nations-projection">
        <caption className="sr-only">{td("comp.nations.projectionCaption")}</caption>
        <thead>
          <tr>
            <th scope="col">#</th>
            <th scope="col"><Term label="Sélection">{t("nations.colTeam")}</Term></th>
            <th scope="col" title={td("comp.nations.groupTitle")}>{td("comp.nations.groupShort")}</th>
            <th scope="col" title={td("comp.nations.currentPointsTitle")}><Term label="Pts">{t("competitions.colPts")}</Term></th>
            <th scope="col" title={t("home.matchesPlayed")}><Term label="J">{t("competitions.colPlayed")}</Term></th>
            {localizedCols.map((column) => <th key={column.key} scope="col" title={column.title} className="projection-group" data-first={column.start || undefined}>{column.label}{column.range && <small>{column.range}</small>}</th>)}
          </tr>
        </thead>
        <tbody>{rows.map((row, index) => {
          const start = league !== "A" && rows[index - 1]?.group !== row.group, rank = league === "A" ? index + 1 : index - rows.findIndex((r) => r.group === row.group) + 1;
          return <tr key={row.id} data-group-start={start || undefined}><td>{rank}</td><th scope="row"><span className="national-team"><NationalFlag name={row.name} season="2026/2027" />{localizeCountry(nationName(row.name), lang)}</span></th><td>{String(row.group).replace(/^[A-D]/, "")}</td><td className="standings-points">{row.points}</td><td>{row.played}</td>
            {localizedCols.map((column) => <Heat key={column.key} value={row.stages[column.key]} tone={column.tone} first={column.start} />)}</tr>;
        })}</tbody>
      </table>
    </div>
    <p className="standings-note">
      {td("comp.nations.noteBase", { replays: number(projection.model?.replays || 0) })}
      {league === "A" ? ` ${td("comp.nations.noteLeagueA")}` : league === "D" ? ` ${td("comp.nations.noteLeagueD")}` : ""}
    </p>
  </>;
}
export default function NationsCompetition({ competition }) {
  const f = useFootballData();
  const { t, td } = useI18n();
  const hrefForMatch = (key) => cupMatchHref(f?.href, key);
  const titled = useEditionPage();
  const [league, setLeague] = useState("A"), [view, setView] = useState("standings"), [status, setStatus] = useState("finished"), [query, setQuery] = useState(""), [page, setPage] = useState(1);
  const leagueA = useResource("nations-league-a:2026/2027", () => cupWorkerSnapshot("openligadb", "nations-league", "2026/2027", "/api/openligadb?competition=nations-league&season=2026%2F2027"), league === "A");
  const otherLeagues = useResource("nations-league-other:2026/2027", () => cupWorkerSnapshot("nations-results", "nations-league", "2026/2027", "/api/nations-results?season=2026%2F2027"), league !== "A");
  const resource = league === "A" ? leagueA : otherLeagues;
  const projection = useNationsProjection(league, "2026/2027"), projected = nationsProjectionRows(projection, league).rows.length > 0;
  const shown = view === "projection" && !projected ? "standings" : view;
  const chooseLeague = (next) => { setLeague(next); if (view === "bracket" && next !== "A") setView("standings"); setPage(1); };
  // On the competition page (§ 82) the head is the page's title, above the card.
  const head = (
    <EditionHeader imageUrl={competition.imageUrl} name={competition.name} season="2026/2027" onSeason={() => {}} label={td("cup.editionLabel")} editions={[{ season: "2026/2027", id: competition.id }]}>
      <Segments label={t("competitions.viewAria")} value={shown} onChange={setView} items={[["standings", td("comp.nations.standingsPlural")], ["matches", t("ranking.matches")], ...(league === "A" ? [["bracket", t("competitions.bracketTab")]] : []), ...(projected ? [["projection", t("competitions.projectionTab")]] : [])]} />
    </EditionHeader>
  );
  return <>{titled && head}<Card className="cup-detail nations-detail edition-card">
    {!titled && head}
    <div className="nations-league-switch"><span>{td("comp.nations.leagueLabel")}</span><Segments label={td("comp.nations.leagueLabel")} value={league} onChange={chooseLeague} items={[["A", "A"], ["B", "B"], ["C", "C"], ["D", "D"]]} /></div>
    {shown === "matches" && <div className="cup-controls">
      <><Segments label={t("calendar.matchesViewAria")} value={status} onChange={(next) => { setStatus(next); setPage(1); }} items={[["finished", t("calendar.results")], ["scheduled", t("calendar.upcoming")], ["all", t("ui.allMasculine")]]} /><label className="home-settings-search"><Icon name="search" /><input type="search" aria-label={t("nations.searchPlaceholder")} placeholder={td("comp.nations.searchPlaceholder")} value={query} onChange={(event) => { setQuery(event.target.value); setPage(1); }} /></label></>
    </div>}
    {league !== "A" && <p className="cup-source">{td("comp.nations.otherLeaguesNote")}</p>}
    <AsyncState resource={resource}>{(value) => { const matches = league === "A" ? value.matches : value.matches.filter((match) => match.league === league); return shown === "projection" ? <Projection projection={projection} league={league} /> : shown === "standings" ? <Groups matches={matches} /> : shown === "matches" ? <CupMatchList matches={matches} hrefForMatch={hrefForMatch} status={status} query={query} page={page} onPage={setPage} nationalTeams season="2026/2027" /> : <KnockoutBracket matches={matches} hrefForMatch={hrefForMatch} nationalTeams season="2026/2027" />; }}</AsyncState>
  </Card></>;
}
