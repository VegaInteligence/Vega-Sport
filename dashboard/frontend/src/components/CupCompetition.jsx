"use client";
import React, { useMemo, useState } from "react";
import Link from "next/link";
import Icon from "./Icon.jsx";
import { Card, Media, Pager, Segments, AsyncState, Empty, Skeleton } from "./UI.jsx";
import { seasonLabel } from "../services/format.js";
import { parisDay } from "../services/fixtures.js";
import KnockoutBracket from "./KnockoutBracket.jsx";
import { cupEditionTable, cupTable } from "../services/catalog-client.js";
import { useResource } from "../services/resources.js";
import { editionArtworkUrl } from "../services/competition-artwork.js";
import { competitionCountryLabel } from "../services/competition-selector.js";
import { normalizeOpenCup, normalizeRoundSides, normalizeSupplementalCup, filterCupMatches, resultsAsOpenCup, leagueTable, numberedCupRounds, groupTables, scorerLines, cupMatchHref } from "../services/cup-matches.js";
import { combineCupLegs, knockoutStage } from "../services/knockout-bracket.js";
import { cupWorkerSnapshot } from "../services/cup-worker-client.js";
import { NATIONAL_CUP_ARCHIVES, GERMAN_CUP_FOLDER, isGermanCupSeason } from "../services/cup-archives.js";
import NationalFlag from "./NationalFlag.jsx";
import SeasonProjection from "./SeasonProjection.jsx";
import { useCupProjectionState } from "../services/cup-projection.js";
import MatchForecastBar from "./MatchForecastBar.jsx";
import { Term } from "./Hint.jsx";
import EditionHeader, { FollowedTeam, useEditionPage } from "./EditionHeader.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { useWorldCupIndex, withWorldCupKeys } from "../services/worldcup-matches.js";
import { nationalTeamLabel, sameNationalTeam } from "../services/national-flags.js";
import { trophyArt } from "../services/trophy-art.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeCountry } from "../i18n/countries.js";
import { formatShortDate, localizeCupNote, localizeRoundLabel } from "../i18n/details-client.js";

function editionLabel(competition, season, td) {
  return competition.sourceKey === "euro" && season === "2020"
    ? td("cup.euro2020Played2021")
    : season;
}
/** A complementary league's standings, from the results its source gives (VI-19). */
function LeagueStandings({ name, matches }) {
  const { t, td } = useI18n();
  const rows = useMemo(() => leagueTable(matches), [matches]);
  if (!rows.length) return <Empty>{td("cup.noResultEdition")}</Empty>;
  const aria = td("cup.standingsOfAria", { name });
  return <>
    <div className="table-scroll" role="region" aria-label={aria} tabIndex={0}>
      <table className="data-table nations-table" aria-label={aria}>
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
        <tbody>{rows.map((row) => <tr key={row.name}><td>{row.position}</td><th scope="row"><span className="cup-match-team">{row.name}</span></th><td>{row.played}</td><td>{row.wins}</td><td>{row.draws}</td><td>{row.losses}</td><td>{row.goalsFor}</td><td>{row.goalsAgainst}</td><td>{row.difference > 0 ? "+" : ""}{row.difference}</td><td><strong>{row.points}</strong></td></tr>)}</tbody>
      </table>
    </div>
    <p className="nations-note">{td("cup.standingsDerivedNote")}</p>
  </>;
}
/** A tournament's groups (the archives' World Cups and Euros): one table a group, computed from its results. */
function GroupTables({ matches, competition, season, highlight }) {
  const { t, td, lang, locale } = useI18n();
  const today = parisDay(Date.now());
  const tables = useMemo(() => groupTables(matches, { competition, season, today }), [matches, competition, season, today]);
  if (!tables.length) return <Empty>{td("cup.noGroupsEdition")}</Empty>;
  return (
    <>
      <div className="edition-groups">
        {tables.map((table) => {
          const groupTitle = localizeRoundLabel(table.name, td, locale);
          return (
            <section className="edition-group" key={table.name}>
              <h3>{groupTitle}</h3>
              <table className="data-table" aria-label={groupTitle}>
                <thead>
                  <tr>
                    <th scope="col">#</th>
                    <th scope="col">{t("report.teamCol")}</th>
                    <th scope="col" title={t("home.matchesPlayed")}>{t("competitions.colPlayed")}</th>
                    <th scope="col" title={td("cup.goalDiffTitle")}>{t("competitions.colGD")}</th>
                    <th scope="col" title={td("cup.pointsTitle")}>{t("competitions.colPts")}</th>
                  </tr>
                </thead>
                <tbody>{table.rows.map((row) => {
                  const displayName = localizeCountry(nationalTeamLabel(row.name), lang);
                  return (
                    <tr key={row.name} className={highlight && sameNationalTeam(row.name, highlight) ? "edition-own" : undefined}>
                      <td title={row.tied ? td("cup.tiebreakUnavailable") : undefined}>{row.position == null ? "—" : row.position + (row.tied ? "=" : "")}</td>
                      <th scope="row"><span className="cup-match-team"><NationalFlag name={row.name} season={season} /><span title={displayName}>{displayName}</span></span></th>
                      <td>{row.played}</td><td>{row.difference == null ? "—" : (row.difference > 0 ? "+" : "") + row.difference}</td><td><strong>{row.points ?? "—"}</strong></td>
                    </tr>
                  );
                })}</tbody>
              </table>
            </section>
          );
        })}
      </div>
      <p className="nations-note">{td("cup.groupsDerivedNote")}</p>
    </>
  );
}
/**
 * A cup's match, in the main lists' design (date, teams around the score, round), and its forecast before kick-off.
 * A club's badge is the crest of its own side (homeImage, awayImage: the row's foreign key, VI-30), else its initials.
 */
function CupMatch({ match, nationalTeams, season, highlight, hrefForMatch }) {
  const { t, td, lang, locale } = useI18n();
  const badge = (name, image) => (nationalTeams ? <NationalFlag name={name} season={season || match.date} /> : <Media name={name} url={image} />);
  const label = (name) => (nationalTeams ? localizeCountry(nationalTeamLabel(name), lang) : name);
  // A match with a page of its own (an archived World Cup match) opens it.
  const href = match.id && hrefForMatch ? hrefForMatch(match.id) : null;
  const Row = href ? Link : "div";
  // International Results' scorers, only when the list is complete (§57).
  const scorers = scorerLines(match.scorers);
  return (
    <Row {...(href ? { href, prefetch: false } : {})} className={"match-row cup-match" + (highlight && nationalTeams && [match.home, match.away].some((name) => sameNationalTeam(name, highlight)) ? " cup-match-own" : "")}>
      <span className="match-date">{match.date ? formatShortDate(match.date, locale) : td("cup.dateToConfirm")}</span>
      <span className="match-teams">
        <span className="team-name home-team"><span>{label(match.home)}</span>{badge(match.home, match.homeImage)}</span>
        <strong className="score">{match.status === "canceled" ? t("calendar.canceled") : match.score ? match.score[0] + " – " + match.score[1] : t("calendar.upcoming")}</strong>
        <span className="team-name">{badge(match.away, match.awayImage)}<span>{label(match.away)}</span></span>
        {match.notes?.length > 0 && <span className="cup-match-notes">{match.notes.map((n) => localizeCupNote(n, td)).join(" · ")}</span>}
        {scorers && <span className="cup-match-notes cup-match-scorers" aria-label={td("cup.scorersAria")}><span>{scorers.home}</span><span>{scorers.away}</span></span>}
        {match.status === "scheduled" && <MatchForecastBar home={label(match.home)} away={label(match.away)} forecast={match.forecast} />}
      </span>
      <span className="match-league">{match.round ? localizeRoundLabel(match.round, td, locale) : ""}</span>
    </Row>
  );
}

/**
 * A cup's page. The page that holds it may name it otherwise (`name`: the World Cup's archive is the World Cup), offer
 * the editions of a sister competition in the same selector (`editions`, `onEdition`), open a view (`initialView`),
 * follow a team through the edition (`highlight`, `onHighlight`) and be told of the edition and view chosen
 * (`onSeason`, `onView`: its address follows).
 */
export default function CupCompetition({ competition, initialSeason, name = competition.name, editions, onEdition, initialView, onSeason, onView, highlight = "", onHighlight, heading = false }) {
  const { t, td, lang, locale } = useI18n();
  const titled = useEditionPage();
  const [season, setSeason] = useState(
    () =>
      (initialSeason &&
        competition.seasons?.find((value) => String(value) === initialSeason || seasonLabel(value) === initialSeason)) ||
      competition.defaultSeason,
  );
  // A complementary league (VI-19): its standings first, its matches, its projection; no bracket.
  const league = competition.kind === "league";
  const supportsBracket = !league && (competition.source === "openfootball" || competition.source === "open-matchday");
  const nationalTeams = ["euro", "world-cup-history", "afcon", "copa-america", "asian-cup", "gold-cup"].includes(competition.sourceKey);
  // A national teams' tournament with rounds (the World Cup's archive, the Euro) opens on its bracket and has its groups.
  const tournament = nationalTeams && supportsBracket;
  const finalPool = competition.sourceKey === "world-cup-history" && season === "1950";
  const tournamentViews = finalPool
    ? [["groups", t("competitions.groupsTab")], ["bracket", t("competitions.bracketTab")], ["matches", t("ranking.matches")]]
    : [["bracket", t("competitions.bracketTab")], ["groups", t("competitions.groupsTab")], ["matches", t("ranking.matches")]];
  const views = tournament ? tournamentViews.map(([value]) => value) : league ? ["standings", "matches", "projection"] : supportsBracket ? ["matches", "bracket", "projection"] : ["matches"];
  const [preferredView, setViewState] = useState(initialView);
  const setView = (next) => { setViewState(next); onView?.(next); };
  const archive = NATIONAL_CUP_ARCHIVES[competition.folder];
  const germany = competition.folder === GERMAN_CUP_FOLDER;
  // A domestic cup whose next round is drawn: its rounds replayed (124); a complementary league replayed to its end (VI-19).
  const projectionState = useCupProjectionState(competition, typeof season === "string" ? season : String(season));
  const projection = projectionState.value;
  const projected = projection?.format === "knockout" || (!projection?.format && projection?.teams?.length > 0);
  // Projection, kept from another competition or the address (§ 84): held while it is read, then the first view
  // where the competition has none.
  const awaitingProjection = preferredView === "projection" && views.includes("projection") && !projectionState.settled;
  const view = views.includes(preferredView) && (preferredView !== "projection" || projected || awaitingProjection) ? preferredView : views[0];
  const showProjection = view === "projection" && projected;
  const [status, setStatus] = useState(
    (competition.source === "open-matchday" && !Number(competition.tables?.results?.rows)) ||
    (competition.sourceKey === "euro" && season === "2028") ? "scheduled" : "finished",
  );
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const tables = competition.editions?.[season] || (season === competition.defaultSeason ? competition.tables : null);
  const version = competition.source === "open-matchday" ? [tables?.results?.sha256, tables?.fixtures?.sha256].join(":") : season;
  const mode = competition.source === "nations-results" ? "results"
    : competition.source !== "open-matchday" ? "openfootball"
    : view === "bracket" && germany && isGermanCupSeason(season) ? "openligadb"
    : view === "bracket" && archive && season === archive.season ? "archive"
    : tables ? "supplemental"
    : germany && isGermanCupSeason(season) ? "openligadb"
    : archive && season === archive.season ? "archive"
    : "unavailable";
  const resource = useResource("cup:" + competition.id + ":" + mode + ":" + view + ":" + season + ":" + version, async ({ signal }) => {
    if (mode === "supplemental") {
      const payload = competition.canonicalId
        ? await cupEditionTable(competition.canonicalId, season, { signal }).catch(() => {
            signal.throwIfAborted();
            return null;
          })
        : null;
      const validTable = Array.isArray(payload?.results) && Array.isArray(payload?.fixtures);
      const [results, fixtures] = validTable ? [payload.results, payload.fixtures] : await Promise.all(["results", "fixtures"].map(kind => tables?.[kind] && Number(tables[kind].rows) !== 0 ? cupTable(competition.folder, season, kind, { signal }) : []));
      // A cup's numbered rounds named by their ties (its bracket, VI-19); a league's matches as they are.
      const normalized = normalizeSupplementalCup(results, fixtures);
      const matches = league ? normalized : numberedCupRounds(normalized);
      const editionArtwork = validTable ? payload.editionArtwork : undefined;
      if (view !== "bracket") return { matches, editionArtwork };
      return matches.some((match) => knockoutStage(match.roundName))
        ? { matches: combineCupLegs(matches), editionArtwork }
        : { matches, unavailable: true, editionArtwork };
    }
    if (mode === "unavailable") return { matches: [], unavailable: true };
    if (mode === "openligadb") {
      const payload = await cupWorkerSnapshot("openligadb", "germany-cup", season, "/api/openligadb?competition=germany-cup&season=" + encodeURIComponent(season), { signal });
      return { ...payload, matches: normalizeRoundSides(payload.matches) };
    }
    if (mode === "results") {
      // International Results: played matches only, without rounds (results-v1).
      const payload = await cupWorkerSnapshot("nations-results", competition.sourceKey, season, null, { signal });
      return { matches: normalizeOpenCup(resultsAsOpenCup(payload.matches)), source: payload.source, editionArtwork: payload.editionArtwork };
    }
    const key = mode === "archive" ? archive.key : competition.sourceKey;
    const payload = await cupWorkerSnapshot("open-cups", key, season, "/api/open-cups?competition=" + encodeURIComponent(key) + "&season=" + encodeURIComponent(season), { signal });
    const matches = normalizeOpenCup(payload.matches);
    // GH #409 (Fable #2): combine two-legged open-cup ties (e.g. Copa Libertadores) in bracket view too.
    return { matches: view === "bracket" ? combineCupLegs(matches) : matches, source: payload.source, editionArtwork: payload.editionArtwork };
  });
  // The edition's own emblem when the API attests it, else the competition's logo where it is no edition's (VI-30).
  const artwork = resource.error || resource.refreshError ? null : resource.value?.editionArtwork;
  const imageUrl = editionArtworkUrl(competition.id, competition.imageUrl, artwork);
  // An archived World Cup's matches open their page (the Fjelstul World Cup Database): the edition's index gives each
  // its key; without it (a failed read, an edition it does not hold) the matches stay as they are.
  const f = useFootballData();
  const archivedWorldCup = competition.sourceKey === "world-cup-history";
  const pages = useWorldCupIndex(String(season), archivedWorldCup);
  const hrefForMatch = (key) => cupMatchHref(f?.href, key, { archivedWorldCup });
  const withPages = (matches) => (archivedWorldCup && pages.value?.length ? withWorldCupKeys(matches, pages.value) : matches);
  function pickSeason(next) {
    const other = (editions || []).find((edition) => edition.season === next && edition.id !== competition.id);
    if (other) return onEdition?.(other);
    setSeason(next);
    setStatus(competition.sourceKey === "euro" && next === "2028" ? "scheduled" : "finished");
    setPage(1);
    onSeason?.(next);
  }
  // On the competition page (§ 82) the head is the page's title, above the card.
  const head = (
      <EditionHeader imageUrl={imageUrl} name={name} heading={heading} season={season} onSeason={pickSeason} label={td("cup.cupEditionLabel")}
        editions={(editions || competition.seasons.map((value) => ({ season: value, id: competition.id }))).map((edition) => ({ ...edition, label: editionLabel(competition, edition.season, td) }))}>
        {highlight && nationalTeams && <FollowedTeam label={localizeCountry(nationalTeamLabel(highlight), lang)} flag={<NationalFlag name={highlight} season={season} />} onClear={() => onHighlight?.("")} />}
        {tournament && <Segments label={t("competitions.viewAria")} value={view} onChange={setView} items={tournamentViews} />}
        {supportsBracket && !tournament && <Segments label={t("competitions.viewAria")} value={view} onChange={setView} items={[["matches", t("ranking.matches")], ["bracket", t("competitions.bracketTab")], ...(projected ? [["projection", t("competitions.projectionTab")]] : [])]} />}
        {league && <Segments label={t("competitions.viewAria")} value={view} onChange={setView} items={[["standings", t("competitions.standingsTab")], ["matches", t("ranking.matches")], ...(projected ? [["projection", t("competitions.projectionTab")]] : [])]} />}
      </EditionHeader>
  );
  return (
    <>{titled && head}<Card className="cup-detail edition-card">
      {!titled && head}
      {view === "matches" && <div className="cup-controls">
        <Segments label={t("calendar.matchesViewAria")} value={status} onChange={(next) => { setStatus(next); setPage(1); }} items={[["finished", t("calendar.results")], ["scheduled", t("calendar.upcoming")], ["all", t("ui.allMasculine")]]} />
        <label className="home-settings-search"><Icon name="search" /><input type="search" aria-label={td("cup.searchTeamAria")} placeholder={td("cup.searchTeamPlaceholder")} value={query} onChange={(event) => { setQuery(event.target.value); setPage(1); }} /></label>
      </div>}
      {awaitingProjection ? <Skeleton label={t("competitions.loadingProjection")} lines={8} /> : showProjection ? <SeasonProjection projection={projection} competition={competition} season={season} /> : <>
      {tournament && view !== "matches" ? null : mode === "archive" ? <p className="cup-source">{td("cup.archiveSeason", { season })}</p> : mode === "openligadb" ? <p className="cup-source">{td("cup.resultsAndFixtures")}</p> : competition.source === "open-matchday" ? (competition.sourceDate && <p className="cup-source">{td("cup.dataFromDate", { date: formatShortDate(competition.sourceDate, locale) })}</p>) : <p className="cup-source">{competition.coverage || td("cup.resultsAndFixtures")}</p>}
      {competition.sourceKey === "euro" && season === "2028" && <p className="cup-source">{td("cup.euro2028CodesNote")}</p>}
      <AsyncState resource={resource}>
        {(value) => value.unavailable ? <div className="cup-bracket-unavailable"><Empty>{td("cup.roundsUnavailable")}</Empty>{archive && season !== archive.season && <button className="button button-secondary" onClick={() => setSeason(archive.season)}>{td("cup.seeBracketSeason", { season: archive.season })}</button>}</div> : <>
          {value.matches.some((match) => match.status === "scheduled" && match.date && match.date < parisDay(Date.now())) && <p className="cup-source">{td("cup.missingScoresNote")}</p>}
          {view === "bracket" ? <KnockoutBracket matches={withPages(value.matches)} hrefForMatch={hrefForMatch} nationalTeams={nationalTeams} competition={competition.sourceKey} season={season} highlight={highlight} trophy={trophyArt({ title: name, trophyYear: Number(String(season).slice(0, 4)) })} /> : view === "groups" ? <GroupTables matches={value.matches} competition={competition.sourceKey} season={season} highlight={highlight} /> : view === "standings" ? <LeagueStandings name={competition.name} matches={value.matches} /> : <CupMatchList matches={withPages(value.matches)} hrefForMatch={hrefForMatch} status={status} query={query} page={page} onPage={setPage} nationalTeams={nationalTeams} season={season} highlight={highlight} />}
        </>}
      </AsyncState>
      </>}
    </Card></>
  );
}
export function CupMatchList({ matches, status, query, page, onPage, nationalTeams = false, season, highlight = "", hrefForMatch }) {
  const { td, lang } = useI18n();
  const rows = useMemo(() => {
    const teamLabel = nationalTeams
      ? (name) => {
          const french = nationalTeamLabel(name);
          const localized = localizeCountry(french, lang);
          return localized && localized !== french ? `${french} ${localized}` : french;
        }
      : undefined;
    return filterCupMatches(matches, status, query, Date.now(), teamLabel);
  }, [matches, status, query, nationalTeams, lang]);
  const pages = Math.max(1, Math.ceil(rows.length / 30)), current = Math.min(page, pages);
  return <>
    <div className="cup-match-list">{rows.slice((current - 1) * 30, current * 30).map((match) => <CupMatch key={match.key} match={match} nationalTeams={nationalTeams} season={season} highlight={highlight} hrefForMatch={hrefForMatch} />)}</div>
    {!rows.length && <Empty>{status === "scheduled" ? td("cup.noUpcoming") : td("cup.noResultsSelection")}</Empty>}
    <Pager page={current} total={pages} onChange={onPage} />
  </>;
}
