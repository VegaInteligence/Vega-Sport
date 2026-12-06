"use client";

import { CompetitionPicker } from "./CompetitionPicker.jsx";
/* The nation pages (VI-18, approved mock-up of 16 Nov 2026): the national teams ranked by their
 * Vega Elo, and one nation's page built like a club's: its head (§ 86), then its season, its
 * Elo, its matches, the players of its latest tournament and its runs in the major tournaments.
 * Everything comes from /api/nations: a fact the base lacks (a coach, a score of an old final)
 * is left out, never filled in. */
import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import BackLink from "./BackLink.jsx";
import Icon from "./Icon.jsx";
import NationSkeleton from "./NationSkeleton.jsx";
import Link from "next/link";
import { Empty, Media, Segments, Skeleton } from "./UI.jsx";
import { BookmarkButton, ResearchTabs } from "./ResearchUI.jsx";
import { useResearch } from "../hooks/ResearchContext.jsx";
import { nationsOpeningScope } from "../services/preference-effects.js";
import { Card, dateShort, fmtNum } from "./ClubScoutUI.jsx";
import TeamHero from "./TeamHero.jsx";
import SeasonSelect from "./SeasonSelect.jsx";
import { LineChart, TipBody } from "./PlayerScoutCharts.jsx";
import FillChart from "./FillChart.jsx";
import NationalFlag from "./NationalFlag.jsx";
import { AbsenceMark } from "./Absences.jsx";
import { absenceView, useTeamAbsences } from "../services/team-absences.js";
import { Term } from "./Hint.jsx";
import { useTabParam } from "../hooks/useTabParam.js";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { normalizeText, number } from "../services/format.js";
import {
  competitionLabel,
  lastTournament,
  nationName,
  roundLabel,
  sideOf,
  useNation,
  useNations,
} from "../services/nations.js";
import { editionView, tournamentEdition } from "../services/cup-catalog.js";
import {
  RUN_STEPS,
  runDepth,
  runStage,
  runTone,
  runsByTournament,
} from "../services/tournament-runs.js";
import { matchCarousel } from "../services/nation-carousel.js";
import { scorerLine } from "../services/international-scorers.js";
import { trophyArt } from "../services/trophy-art.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal, pluralKey } from "../i18n/engine.js";
import { localizeCountry } from "../i18n/countries.js";
import {
  formatLocalizedDate,
  formatShortDate,
  localizeNationCompetition,
  localizeResultLetter,
  localizeRoundLabel,
  localizeRunStage,
} from "../i18n/details-client.js";
import s from "./Nations.module.css";

/** An axis date: « 9 juil. », or « juil. 24 » when the points span several years. */
const axisDate = (value, years, locale = "fr-FR") =>
  years
    ? formatLocalizedDate(value, locale, {
        month: "short",
        year: "2-digit",
        timeZone: "UTC",
      })
    : dateShort(value, locale);
const ordinal = (n, lang = "fr") => (n == null ? "—" : formatOrdinal(n, lang));
const signed = (v, digits = 1, locale = "fr-FR") =>
  v == null
    ? "—"
    : `${v > 0 ? "+" : v < 0 ? "−" : ""}${fmtNum(Math.abs(v), digits, false, locale)}`;
const tone = (v) => (v == null || v === 0 ? undefined : v > 0 ? s.up : s.down);
const displayNation = (name, lang) => {
  const french = nationName(name);
  return localizeCountry(french, lang) || french;
};

/** A national team's crest, else its flag, else its initials. */
function NationMark({ nation, className = "" }) {
  if (nation.imageUrl)
    return (
      <Media
        name={nation.name}
        url={nation.imageUrl}
        className={`crest ${className}`}
      />
    );
  return (
    <span className={`${s.flag} ${className}`}>
      <NationalFlag name={nation.name} />
    </span>
  );
}

function Record({ wins, draws, losses }) {
  return (
    <span className={s.record}>
      <b data-r="V">{wins}</b>
      <b data-r="N">{draws}</b>
      <b data-r="D">{losses}</b>
    </span>
  );
}

/* ---------------------------------------------------------------- index */

export function NationIndex() {
  const f = useFootballData();
  const { t, lang, locale, formatDate, formatNumber } = useI18n();
  const nations = useNations(f.season);
  const research = useResearch();
  const saved = useMemo(
    () =>
      new Set(
        (research?.ready ? research.data.lists : []).flatMap((list) =>
          list.entries
            .filter((entry) => entry.kind === "nations")
            .map((entry) => entry.id),
        ),
      ),
    [research?.ready, research?.data.lists],
  );
  // Effect 8: opens on « Mes sélections » when a nation is saved (as Clubs on « Mes clubs »), until the visitor picks.
  const [picked, setScope] = useState(null);
  const scope = picked ?? nationsOpeningScope(saved.size);
  const [query, setQuery] = useState("");
  const data = nations.value;
  const rows = useMemo(() => {
    const all = data?.nations || [];
    const needle = normalizeText(query.trim());
    return all
      .filter((n) =>
        scope === "saved" ? saved.has(n.id) : scope === "all" || n.ranking,
      )
      .filter(
        (n) =>
          !needle ||
          normalizeText(`${nationName(n.name)} ${n.name} ${displayNation(n.name, lang)}`).includes(needle),
      );
  }, [data, scope, query, saved, lang]);
  if (nations.loading && !data)
    return (
      <Skeleton
        data-page-loading=""
        label={t("nations.loading")}
        lines={8}
      />
    );
  if (nations.error)
    return (
      <p role="alert" className="notice notice-warning">
        {t("nations.unavailable")} {String(nations.error.message || nations.error)}
      </p>
    );
  if (!data) return <Empty>{t("nations.empty")}</Empty>;
  const ranked = scope === "ranked";
  return (
    <div className={s.page}>
      <div className={s.bar}>
        <label className={`home-settings-search ${s.search}`}>
          <Icon name="search" />
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t("nations.searchPlaceholder")}
            aria-label={t("nations.searchPlaceholder")}
          />
        </label>
        <Segments
          label={t("nations.scopeAria")}
          value={scope}
          onChange={setScope}
          items={[
            ["ranked", t("nations.rankedSeason", { count: data.ranked })],
            ["all", t("nations.allTeams", { count: data.nations.length })],
            ["saved", t("nations.myTeams", { count: saved.size })],
          ]}
        />
      </div>
      <section className={`card ${s.tableCard}`}>
        <div className="table-scroll">
          <table className={`data-table ${s.table}`}>
            <thead>
              <tr>
                {ranked && <th scope="col">{t("ranking.rank")}</th>}
                <th scope="col">{t("nations.colTeam")}</th>
                <th scope="col">
                  <Term label="Elo Vega">{t("nations.colElo")}</Term>
                </th>
                {ranked ? (
                  <>
                    <th scope="col">
                      <Term hint={t("nations.colEvolutionHint")}>
                        {t("nations.colEvolution")}
                      </Term>
                    </th>
                    <th scope="col">{t("ranking.matches")}</th>
                    <th scope="col">{t("nations.colRecord")}</th>
                    <th scope="col">
                      <Term hint={t("nations.colResultsMinusExpectedHint")}>
                        {t("nations.colResultsMinusExpected")}
                      </Term>
                    </th>
                  </>
                ) : (
                  <>
                    <th scope="col">{t("ranking.matches")}</th>
                    <th scope="col">{t("nations.colLastMatch")}</th>
                  </>
                )}
              </tr>
            </thead>
            <tbody>
              {rows.map((n) => {
                const r = n.ranking;
                const diff =
                  r && r.results != null && r.expected != null
                    ? r.results - r.expected
                    : null;
                return (
                  <tr key={n.id}>
                    {ranked && <td>{r.rank}</td>}
                    <th scope="row">
                      <Link prefetch={false}
                        className={s.who}
                        href={f.href("/nations/", { id: n.id })}
                      >
                        <NationMark nation={n} className={s.mark} />
                        {displayNation(n.name, lang)}
                      </Link>
                    </th>
                    <td>
                      <b>{fmtNum(ranked ? r.elo : n.elo, 0, false, locale)}</b>
                    </td>
                    {ranked ? (
                      <>
                        <td className={tone(r.eloChange)}>
                          {signed(r.eloChange, 1, locale)}
                        </td>
                        <td>{r.matches}</td>
                        <td>
                          <Record
                            wins={r.wins}
                            draws={r.draws}
                            losses={r.losses}
                          />
                        </td>
                        <td className={tone(diff)}>{signed(diff, 2, locale)}</td>
                      </>
                    ) : (
                      <>
                        <td>{formatNumber(n.matches)}</td>
                        <td>
                          {n.lastMatch
                            ? formatDate
                              ? formatDate(n.lastMatch)
                              : formatShortDate(n.lastMatch, locale)
                            : "—"}
                        </td>
                      </>
                    )}
                  </tr>
                );
              })}
              {!rows.length && (
                <tr>
                  <td colSpan={7} className={s.muted}>
                    {scope === "saved" && !saved.size
                      ? t("nations.emptySaved")
                      : t("nations.emptyFiltered")}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

/* ----------------------------------------------------------------- page */

const NATION_TAB_SPECS = [
  ["overview", "nation.tab.overview"],
  ["matches", "nation.tab.matches"],
  ["players", "nation.tab.players"],
];
const TAB_KEYS = NATION_TAB_SPECS.map(([key]) => key);
/** The Elo card's recent window: the last matches. */
const RECENT_ELO = 16;
/** Rows of the column beside the Elo chart: the coming matches, then the latest results. */
const MATCH_ROWS = 6;

/** A match's day, with its year under it when it is not this year's. */
function MatchDate({ date }) {
  const { locale } = useI18n();
  if (!date) return <span className={s.date}>—</span>;
  const year = date.slice(0, 4);
  return (
    <span className={s.date}>
      {dateShort(date, locale)}
      {year !== String(new Date().getFullYear()) && <small>{year}</small>}
    </span>
  );
}

function MatchRow({ match, id, withScorers = false, ...rest }) {
  const f = useFootballData();
  const { td, lang, locale } = useI18n();
  const side = sideOf(match, id);
  // International Results' scorers, only when the list is complete (§57).
  const scorers = withScorers ? scorerLine(match.scorers) : null;
  const score =
    match.homeScore == null
      ? match.status === "finished"
        ? "–"
        : td("match.upcomingLower")
      : `${match.homeScore}–${match.awayScore}`;
  const compText = localizeNationCompetition(competitionLabel(match), td);
  const roundText = localizeRoundLabel(roundLabel(match.round), td, locale);
  const body = (
    <>
      <MatchDate date={match.date} />
      <span className={s.teams}>
        <b>
          {displayNation(match.home.name, lang)} – {displayNation(match.away.name, lang)}
        </b>
        <small>
          {[compText, roundText].filter(Boolean).join(" · ")}
          {side.pens
            ? ` · ${td("match.pensAbbr")} ${match.homePenalties}–${match.awayPenalties}`
            : ""}
        </small>
        {scorers && (
          <small className={s.scorers} aria-label={td("cup.scorersAria")}>
            {scorers}
          </small>
        )}
      </span>
      <span className={s.score}>{score}</span>
      {side.result ? (
        <b className={s.result} data-r={side.result}>
          {localizeResultLetter(side.result, lang)}
        </b>
      ) : (
        <span />
      )}
    </>
  );
  return match.id ? (
    <Link
      className={s.match}
      href={f.href("/matchs/", { id: match.id })}
      prefetch={false}
      {...rest}
    >
      {body}
    </Link>
  ) : (
    <div className={s.match} {...rest}>
      {body}
    </div>
  );
}

function EloChart({ points, height, wide = false }) {
  const { td, locale } = useI18n();
  if (points.length < 2)
    return <p className={s.muted}>{td("nation.eloEmpty")}</p>;
  const values = points.map((p) => p.elo);
  const lo = Math.floor((Math.min(...values) - 10) / 20) * 20,
    hi = Math.ceil((Math.max(...values) + 10) / 20) * 20;
  const step = (hi - lo) / 4;
  const years =
    new Set(points.map((p) => (p.date || "").slice(0, 4)).filter(Boolean))
      .size > 1;
  return (
    <LineChart
      width={wide ? 1000 : 640}
      height={height}
      points={points.map((p) => ({
        x: p.date ? axisDate(p.date, years, locale) : "",
        y: p.elo,
        row: p,
      }))}
      domain={[lo, hi]}
      ticks={[0, 1, 2, 3, 4].map((i) => Math.round(lo + i * step))}
      labelEvery={Math.max(1, Math.ceil(points.length / 7))}
      format={(value) => fmtNum(value, 0, false, locale)}
      leftMargin={44}
      ariaLabel={td("nation.eloAria")}
      tip={(point) => (
        <TipBody
          title={
            point.row.date
              ? formatShortDate(point.row.date, locale)
              : td("nation.eloMatchFallback")
          }
          rows={[
            ["Elo", fmtNum(point.row.elo, 0, false, locale)],
            [
              td("nation.eloResult"),
              point.row.result === 1
                ? td("club.upcoming.win")
                : point.row.result === 0
                  ? td("club.upcoming.loss")
                  : td("club.upcoming.draw"),
            ],
          ]}
        />
      )}
    />
  );
}

function PlayersTable({ nationId, players, limit }) {
  const f = useFootballData();
  const { td, locale, formatNumber } = useI18n();
  // Injured or ill today (the side's own read): most likely not available. A club's suspension does not count here.
  const absences = absenceView(useTeamAbsences(nationId).value, { suspensions: false });
  const rows = limit ? players.rows.slice(0, limit) : players.rows;
  return (
    <div className="table-scroll">
      <table className={`data-table ${s.table}`}>
        <thead>
          <tr>
            <th scope="col">{td("club.squadTable.player")}</th>
            <th scope="col">{td("club.leagueTable.club")}</th>
            <th scope="col">
              <Term hint={td("nation.players.colMpHint")}>{td("club.squadTable.mp")}</Term>
            </th>
            <th scope="col">{td("nation.players.colMin")}</th>
            <th scope="col">{td("club.shots.fig.goals")}</th>
            <th scope="col">
              <Term label="PD">{td("club.squadTable.assists")}</Term>
            </th>
            <th scope="col">
              <Term>xG</Term>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((p) => (
            <tr key={p.id}>
              <th scope="row">
                <Link
                  className={s.who}
                  href={f.href("/joueurs/", { id: p.id })}
                  prefetch={false}
                >
                  <Media
                    name={p.name}
                    url={p.imageUrl}
                    className={`player-avatar ${s.avatar}`}
                  />
                  <span>
                    {p.name}
                    <AbsenceMark
                      absence={absences?.byPlayer.get(p.id)}
                      asOf={absences?.asOf}
                    />
                  </span>
                </Link>
              </th>
              <td className={s.muted}>
                {p.club ? (
                  <Link
                    href={f.href("/clubs/", { id: p.club.id })}
                    prefetch={false}
                  >
                    {p.club.name}
                  </Link>
                ) : (
                  "—"
                )}
              </td>
              <td>{p.matches}</td>
              <td>{formatNumber(p.minutes)}</td>
              <td>{p.goals}</td>
              <td>{p.assists}</td>
              <td>{p.xg == null ? "—" : fmtNum(p.xg, 2, false, locale)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const MEDAL_TONES = ["gold", "silver", "bronze"];

function medalWords(tone, count, td) {
  if (tone === "gold") return td(pluralKey("nation.medal.gold", count), { count });
  if (tone === "silver") return td("nation.medal.silver", { count });
  return td("nation.medal.bronze", { count });
}

/* The nation's runs (mock-up validated 18 Nov 2026, proposal A): a row per competition with its own medals, a tile per
 * edition with a gauge when its stage is known. A tile opens the edition's available view, with the nation followed. */
function Tournaments({ runs, nation }) {
  const f = useFootballData();
  const { td, lang } = useI18n();
  return (
    <div className={s.tournaments}>
      {runsByTournament(runs).map((group) => {
        const art = trophyArt({
          title: group.label,
          trophyYear: group.runs.at(-1).year,
        });
        const groupLabel = localizeNationCompetition(group.label, td);
        return (
          <div key={group.tournament} className={s.tournament}>
            <div className={s.tournamentName}>
              {art && <img src={art} alt="" />}
              <div>
                {groupLabel}
                <span className={s.medals}>
                  {MEDAL_TONES.filter((tone) => group.medals[tone]).map(
                    (tone) => {
                      const label = medalWords(tone, group.medals[tone], td);
                      return (
                        <span
                          key={tone}
                          data-tone={tone}
                          title={label}
                          aria-label={label}
                        >
                          {group.medals[tone]}
                        </span>
                      );
                    },
                  )}
                </span>
              </div>
            </div>
            <div className={s.runs}>
              {group.runs.map((run) => {
                const page = tournamentEdition(run.tournament, run.year);
                const stage = localizeRunStage(runStage(run), td, lang);
                const depth = runDepth(run);
                const tone = runTone(run);
                const runLabel = localizeNationCompetition(run.label, td);
                const title = td(pluralKey("nation.runTitle", run.matches), {
                  label: runLabel,
                  stage,
                  count: run.matches,
                });
                const body = (
                  <>
                    <span className={s.runYear}>{run.year}</span>
                    {depth > 0 && (
                      <span className={s.gauge} aria-hidden="true">
                        {Array.from({ length: RUN_STEPS }, (_, step) => (
                          <i
                            key={step}
                            data-on={step < depth ? "" : undefined}
                          />
                        ))}
                      </span>
                    )}
                    <span
                      className={s.runStage}
                      data-unknown={depth === 0 ? "" : undefined}
                    >
                      {stage}
                    </span>
                  </>
                );
                return page ? (
                  <Link
                    key={run.year}
                    className={s.run}
                    data-tone={tone}
                    title={title}
                    prefetch={false}
                    href={f.href("/competitions/", {
                      id: page.id,
                      edition: page.edition,
                      view: editionView(page),
                      team: nation.name,
                    })}
                  >
                    {body}
                  </Link>
                ) : (
                  <div
                    key={run.year}
                    className={s.run}
                    data-tone={tone}
                    title={title}
                  >
                    {body}
                  </div>
                );
              })}
            </div>
          </div>
        );
      })}
    </div>
  );
}

/** One match of the carousel: round and day, each side with its flag and goals, the winner in bold, the result
 * from the nation's side; the match's page when the base holds it. */
function MatchTile({ match, id }) {
  const f = useFootballData();
  const { td, lang, locale } = useI18n();
  const side = sideOf(match, id);
  const pens = match.homePenalties != null && match.awayPenalties != null;
  const homeWins =
    match.homeScore > match.awayScore ||
    (match.homeScore === match.awayScore &&
      pens &&
      match.homePenalties > match.awayPenalties);
  const awayWins =
    match.awayScore > match.homeScore ||
    (match.homeScore === match.awayScore &&
      pens &&
      match.awayPenalties > match.homePenalties);
  const round = roundLabel(match.round);
  const roundDisplay = round
    ? localizeRoundLabel(round, td, locale)
    : localizeNationCompetition(competitionLabel(match), td);
  const row = (team, goals, wins) => (
    <span
      className={s.tileTeam}
      data-w={wins ? "" : undefined}
      data-d={!homeWins && !awayWins ? "" : undefined}
    >
      <NationalFlag
        name={team.name}
        season={match.date}
        className={s.tileFlag}
      />
      <span className={s.tileName}>{displayNation(team.name, lang)}</span>
      <b>{goals}</b>
    </span>
  );
  const body = (
    <>
      <span className={s.tileTop}>
        <span>{roundDisplay}</span>
        <span>{dateShort(match.date, locale)}</span>
      </span>
      {row(match.home, match.homeScore, homeWins)}
      {row(match.away, match.awayScore, awayWins)}
      <span className={s.tileFoot}>
        <span>
          {pens
            ? `${td("match.pensAbbr")} ${match.homePenalties}–${match.awayPenalties}`
            : ""}
        </span>
        {side.result && (
          <b className={s.result} data-r={side.result}>
            {localizeResultLetter(side.result, lang)}
          </b>
        )}
      </span>
    </>
  );
  const final = round === "Finale" ? "" : undefined;
  return match.id ? (
    <Link
      className={s.tile}
      data-final={final}
      href={f.href("/matchs/", { id: match.id })}
      prefetch={false}
    >
      {body}
    </Link>
  ) : (
    <div className={s.tile} data-final={final}>
      {body}
    </div>
  );
}

/** Every played match of the nation, newest first, one group per competition edition (mock-up B, 20 Nov 2026):
 * arrows, swipe, and the row of editions to jump to. */
function MatchCarousel({ nation }) {
  const { td, lang } = useI18n();
  const groups = useMemo(() => matchCarousel(nation), [nation]);
  const track = useRef(null);
  const [at, setAt] = useState({ group: 0, start: true, end: false });
  const update = useCallback(() => {
    const t = track.current;
    if (!t) return;
    const parts = [...t.querySelectorAll("[data-group]")];
    const group = Math.max(
      0,
      parts.findLastIndex(
        (part) => part.offsetLeft - t.offsetLeft <= t.scrollLeft + 8,
      ),
    );
    setAt({
      group,
      start: t.scrollLeft < 4,
      end: t.scrollLeft + t.clientWidth >= t.scrollWidth - 4,
    });
  }, []);
  useEffect(() => {
    update();
    window.addEventListener("resize", update);
    return () => window.removeEventListener("resize", update);
  }, [update, groups]);
  if (!groups.length) return null;
  const scroll = (direction) =>
    track.current?.scrollBy({
      left: direction * track.current.clientWidth * 0.8,
      behavior: "smooth",
    });
  const jump = (i) => {
    const t = track.current,
      part = t?.querySelector(`[data-group="${i}"]`);
    if (part)
      t.scrollTo({ left: part.offsetLeft - t.offsetLeft, behavior: "smooth" });
  };
  return (
    <Card
      // An element, not a string: the title is not looked up in the glossary (its « i » said what a match is).
      title={<>{td("nation.tab.matches")}</>}
      action={
        <span className={s.arrows}>
          <button
            type="button"
            aria-label={td("nation.newerMatchesAria")}
            disabled={at.start}
            onClick={() => scroll(-1)}
          >
            ‹
          </button>
          <button
            type="button"
            aria-label={td("nation.olderMatchesAria")}
            disabled={at.end}
            onClick={() => scroll(1)}
          >
            ›
          </button>
        </span>
      }
    >
      {groups.length > 1 && (
        <CompetitionPicker
          label={td("club.ref.competitionsAria")}
          value={String(at.group)}
          competitions={groups.map((group, index) => ({
            id: String(index),
            name: localizeNationCompetition(group.label, td),
            detail: group.stage ? localizeRunStage(group.stage, td, lang) : null,
          }))}
          allLabel={null}
          onChange={(id) => jump(Number(id))}
        />
      )}
      <div className={s.rail}>
        <div className={s.track} ref={track} onScroll={update}>
          {groups.map((group, i) => (
            <div key={group.key} className={s.group} data-group={i}>
              <div className={s.groupLabel}>
                <b>{localizeNationCompetition(group.label, td)}</b>
                {[
                  group.stage ? localizeRunStage(group.stage, td, lang) : null,
                  td(pluralKey("absence.matchesCount", group.matches.length), {
                    count: group.matches.length,
                  }),
                ]
                  .filter(Boolean)
                  .map((part) => ` · ${part}`)
                  .join("")}
              </div>
              <div className={s.tiles}>
                {group.matches.map((match, j) => (
                  <MatchTile
                    key={match.id || `${match.date}-${j}`}
                    match={match}
                    id={nation.id}
                  />
                ))}
              </div>
            </div>
          ))}
        </div>
      </div>
    </Card>
  );
}

/** A nation's season, chosen in the head's bar: the page reads the nation in it (as a club's, § 86). */
function NationSeasonSelect({ season }) {
  const f = useFootballData();
  const seasons = (f?.manifest?.seasons || []).map((item) => item.id);
  if (!seasons.length || !f.changeSeason) return null;
  return <SeasonSelect value={season || f.season} seasons={seasons} onChange={f.changeSeason} bare />;
}

/**
 * The nation's head (FAILURE_MODES § 86, piste B; the identity column before): the flag, the name, « Sélection
 * nationale » and its latest competition; the season and « Favoris » at the right; under them the Vega ranking, the
 * Elo, the record, the goals, the form and the last major tournament. The overview's strip that repeated them goes.
 */
function NationHero({ nation, last }) {
  const { td, lang, locale } = useI18n();
  const played = nation.matches.filter(
    (m) => m.status === "finished" && m.homeScore != null,
  );
  const current = played[0];
  const form = played
    .slice(0, 6)
    .map((m) => sideOf(m, nation.id))
    .reverse();
  const r = nation.ranking,
    rec = nation.record;
  const lastGoals = last
    ? last.games.reduce(
        (sum, g) => {
          const side = sideOf(g, nation.id);
          return side.own == null
            ? sum
            : [sum[0] + side.own, sum[1] + side.other];
        },
        [0, 0],
      )
    : null;
  const localizedName = displayNation(nation.name, lang);
  return (
    <TeamHero
      label={td("nation.hero.aria")}
      mark={<NationMark nation={nation} className={`team-hero-crest ${s.bigMark}`} />}
      name={localizedName}
      sub={[
        td("nation.hero.subtitle"),
        current &&
          [
            localizeNationCompetition(competitionLabel(current), td),
            localizeRoundLabel(roundLabel(current.round), td, locale),
          ]
            .filter(Boolean)
            .join(" · "),
      ]}
      segments={<NationSeasonSelect season={nation.season} />}
      actions={
        <BookmarkButton
          kind="nations"
          id={nation.id}
          name={localizedName}
          imageUrl={nation.imageUrl}
          season={nation.season}
        />
      }
      figures={[
        {
          key: "rank",
          label: td("nation.hero.vegaRank"),
          value: r ? ordinal(r.rank, lang) : "—",
          note: r
            ? td("nation.hero.ofNations", { count: nation.ranked })
            : td("nation.hero.unrankedSeason"),
          lead: true,
        },
        {
          key: "elo",
          label: td("nation.hero.vegaElo"),
          value: fmtNum(r ? r.elo : nation.elo, 0, false, locale),
          note:
            r?.eloChange != null
              ? td("nation.hero.thisSeason", { delta: signed(r.eloChange, 1, locale) })
              : null,
          tone: r?.eloChange > 0 ? "up" : r?.eloChange < 0 ? "down" : undefined,
          lead: true,
        },
        {
          key: "record",
          label: td("club.hero.record"),
          value: rec.played ? `${rec.wins}-${rec.draws}-${rec.losses}` : "—",
          note: rec.played
            ? td(pluralKey("nation.hero.matchesWdl", rec.played), {
                count: rec.played,
                wdl: td("club.hero.wdlLegend"),
              })
            : td("nation.hero.noMatchSeason"),
        },
        {
          key: "goals",
          label: td("club.shots.fig.goals"),
          value: rec.played ? `${rec.goalsFor}–${rec.goalsAgainst}` : "—",
          note: rec.played ? td("club.hero.forAgainst") : null,
        },
        {
          key: "form",
          label: td("club.hero.form"),
          value: form.length ? (
            <span className={s.form} aria-label={td("nation.hero.formAria")}>
              {form.map((side, i) => (
                <b key={i} data-r={side.result || undefined}>
                  {side.result ? localizeResultLetter(side.result, lang) : "?"}
                </b>
              ))}
            </span>
          ) : (
            "—"
          ),
          note: form.length
            ? td(pluralKey("club.hero.lastMatches", form.length), { count: form.length })
            : null,
          form: true,
        },
        {
          key: "tournament",
          label: last
            ? localizeNationCompetition(last.label, td)
            : td("nation.hero.majorTournament"),
          value: last ? localizeRunStage(last.stage, td, lang) : "—",
          note: last
            ? `${td(pluralKey("absence.matchesCount", last.matches), { count: last.matches })} · ${lastGoals[0]}–${lastGoals[1]}`
            : null,
        },
      ]}
    />
  );
}

/** The Elo after each ranked match: the recent window, or the whole history. */
function EloCard({ nation, wide }) {
  const { td } = useI18n();
  const [period, setPeriod] = useState("recent");
  const points = period === "all" ? nation.elo : nation.elo.slice(-RECENT_ELO);
  const first = nation.elo.find((p) => p.date)?.date?.slice(0, 4);
  return (
    <Card
      title={td("nation.elo.title")}
      term="Évolution de l’Elo"
      text={td("nation.elo.text")}
      className={s.fill}
      action={
        nation.elo.length > RECENT_ELO && (
          <Segments
            label={td("nation.elo.periodAria")}
            value={period}
            onChange={setPeriod}
            items={[
              ["recent", td("nation.elo.recent")],
              ["all", first ? td("nation.elo.sinceYear", { year: first }) : td("club.stats.all")],
            ]}
          />
        )
      }
    >
      <FillChart base={240} cap={640 * 1.3}>
        {(height) => <EloChart points={points} height={height} wide={wide} />}
      </FillChart>
    </Card>
  );
}

function Overview({ nation, last, onTab }) {
  const { td } = useI18n();
  const upcoming = nation.matches
    .filter((m) => m.status === "not_started")
    .sort((a, b) => String(a.date || "9").localeCompare(String(b.date || "9")))
    .slice(0, 4);
  // The column beside the chart holds six rows: the coming matches, then the latest results.
  const results = nation.matches
    .filter((m) => m.status === "finished" && m.homeScore != null)
    .slice(0, MATCH_ROWS - upcoming.length);
  return (
    <div className={s.stack}>
      {upcoming.length || results.length ? (
        <div className={s.grid2}>
          <EloCard nation={nation} />
          <Card
            title={
              upcoming.length ? (
                <>{td("club.upcoming.title")}</>
              ) : (
                <>{td("comp.highlights.recentResults")}</>
              )
            }
          >
            {upcoming.length > 0 && (
              <div className={s.matches}>
                {upcoming.map((m, i) => (
                  <MatchRow
                    key={m.id || `${m.date}:${i}`}
                    match={m}
                    id={nation.id}
                    data-upcoming={m.date || ""}
                  />
                ))}
              </div>
            )}
            {results.length > 0 && (
              <>
                {upcoming.length > 0 && (
                  <h4 className={s.subhead}>{td("comp.highlights.recentResults")}</h4>
                )}
                <div className={s.matches}>
                  {results.map((m, i) => (
                    <MatchRow
                      key={m.id || `${m.date}:${i}`}
                      match={m}
                      id={nation.id}
                      data-result={m.date || ""}
                    />
                  ))}
                </div>
              </>
            )}
          </Card>
        </div>
      ) : (
        <EloCard nation={nation} wide />
      )}
      <MatchCarousel nation={nation} />
      {nation.players && (
        <Card
          title={td("nation.overview.playersTitle", {
            competition: localizeNationCompetition(nation.players.competition, td),
          })}
          text={td("nation.overview.playersText")}
          action={
            <button
              type="button"
              className={s.link}
              onClick={() => onTab("players")}
            >
              {td("comp.hist.allNPlayers", { count: nation.players.rows.length })}
            </button>
          }
        >
          <PlayersTable nationId={nation.id} players={nation.players} limit={5} />
        </Card>
      )}
      {nation.tournaments.length > 0 && (
        <Card title={td("nation.overview.majorTournaments")} term="Grands tournois">
          <Tournaments runs={nation.tournaments} nation={nation} />
        </Card>
      )}
    </div>
  );
}

function Matches({ nation }) {
  const { td, formatNumber } = useI18n();
  const [competition, setCompetition] = useState("all");
  const labels = [...new Set(nation.matches.map(competitionLabel))];
  const rows = nation.matches.filter(
    (m) => competition === "all" || competitionLabel(m) === competition,
  );
  return (
    <Card
      title={td("club.lastMatches.allMatches")}
      text={td("nation.matches.collectedText", {
        count: formatNumber(nation.matches.length),
      })}
    >
      {labels.length > 1 && (
        <div className={s.filters}>
          <CompetitionPicker
            value={competition}
            onChange={setCompetition}
            competitions={labels.map((name) => ({
              id: name,
              name: localizeNationCompetition(name, td),
            }))}
          />
        </div>
      )}
      <div className={s.matches}>
        {rows.map((m, i) => (
          <MatchRow key={m.id || `${m.date}:${i}`} match={m} id={nation.id} withScorers />
        ))}
      </div>
    </Card>
  );
}

export function NationProfile({ id }) {
  const f = useFootballData();
  const { td } = useI18n();
  const nation = useNation(id, f.season);
  const [tab, setTab] = useTabParam("nationView", TAB_KEYS);
  const tabs = useMemo(
    () => NATION_TAB_SPECS.map(([key, msgKey]) => [key, td(msgKey)]),
    [td],
  );
  const value = nation.value;
  const backHref = f.href("/nations/", { id: "" });
  // No identity column while reading, after an error or for an unknown nation: the link stays above.
  const back = (
    <BackLink
      className="inline-link competition-back"
      href={backHref}
      label={td("nation.backAll")}
    />
  );
  if (nation.loading && !value)
    return <NationSkeleton />;
  if (nation.error)
    return (
      <>
        {back}
        <p role="alert" className="notice notice-warning">
          {td("nation.unavailable")} {String(nation.error.message || nation.error)}
        </p>
      </>
    );
  if (!value)
    return (
      <>
        {back}
        <Empty>{td("nation.notFound")}</Empty>
      </>
    );
  const last = lastTournament(value);
  return (
    <>
      <div className="team-layout">
        <NationHero nation={value} last={last} />
        <div>
          <ResearchTabs
            animated
            label={td("nation.tabsAria")}
            items={tabs}
            value={tab}
            onChange={setTab}
            panelId="nation-panel"
          />
          <div
            id="nation-panel"
            role="tabpanel"
            aria-label={tabs.find(([key]) => key === tab)?.[1]}
            className={s.panel}
          >
            {tab === "overview" && (
              <Overview nation={value} last={last} onTab={setTab} />
            )}
            {tab === "matches" && <Matches nation={value} />}
            {tab === "players" &&
              (value.players ? (
                <Card
                  title={td("nation.overview.playersTitle", {
                    competition: localizeNationCompetition(value.players.competition, td),
                  })}
                  text={td("nation.overview.playersText")}
                >
                  <PlayersTable nationId={value.id} players={value.players} />
                </Card>
              ) : (
                <Empty>{td("nation.noPlayerStats")}</Empty>
              ))}
          </div>
        </div>
      </div>
    </>
  );
}
