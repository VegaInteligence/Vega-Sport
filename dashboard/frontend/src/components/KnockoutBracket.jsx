"use client";
/* A cup's bracket on one screen (mock-up validated 18 Nov 2026): both halves towards the final in the middle, the
 * champion above it, the third-place match below; as tall as the screen leaves, so nothing scrolls. A phone shows one
 * round a screen. A bracket whose crossings the source does not give lists its rounds one by one. */
import React, { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { Empty, Media } from "./UI.jsx";
import { normalizeText } from "../model.js";
import { bracketSides, bracketTeamLabel, bracketWinner, buildKnockoutBracket } from "../services/knockout-bracket.js";
import { bracketGroups, finalGroup } from "../services/cup-matches.js";
import { nationalFlagCode, nationalTeamLabel, sameNationalTeam } from "../services/national-flags.js";
import NationalFlag from "./NationalFlag.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeCountry } from "../i18n/countries.js";
import { formatShortDate, localizeRoundLabel } from "../i18n/details-client.js";

const SHORT_KEYS = {
  round64: "comp.round.r64Short",
  round32: "comp.round.r32Short",
  round16: "comp.round.r16Short",
  quarter: "comp.round.qfShort",
  semi: "comp.round.sfShort",
  final: "comp.round.final",
};
const teamKey = (name) => normalizeText(name).trim().replace(/\s+/g, " ");

function MatchCard({ match, view }) {
  const { t, td, lang, locale } = useI18n();
  const { hrefForMatch, nationalTeams, season, follows, hover, onHover } = view;
  const winner = bracketWinner(match);
  const href = match.id && hrefForMatch ? hrefForMatch(match.id, match.status) : null;
  const Tag = href ? Link : "div";
  const teams = [
    { name: match.home, image: match.homeImage },
    { name: match.away, image: match.awayImage },
  ];
  const label = (name) => bracketTeamLabel(nationalTeams ? localizeCountry(nationalTeamLabel(name), lang) : name);
  const canceled = match.status === "canceled";
  const tag = canceled ? t("calendar.canceled") : match.penalties ? td("match.pensAbbr") : match.notes?.includes("après prolongation") ? td("match.aetAbbr") : match.seriesFormat === "bo3" ? "Bo3" : null;
  const followed = teams.some((team) => follows(team.name));
  const dimmed = hover && !teams.some((team) => teamKey(team.name) === hover);
  return (
    <Tag
      className={"knockout-match" + (href ? " knockout-match-link" : "") + (followed ? " knockout-followed" : "") + (dimmed ? " knockout-dimmed" : "")}
      title={[match.date ? formatShortDate(match.date, locale) : "", canceled ? t("calendar.canceled") : match.penalties ? td("cup.noteShootout") : match.notes?.includes("après prolongation") ? td("cup.noteExtraTime") : "", ...(match.notes?.includes("match rejoué") ? [td("cup.noteReplay")] : [])].filter(Boolean).join(" · ") || undefined}
      {...(href ? { href, prefetch: false } : {})}
    >
      {tag && <span className="knockout-tag">{tag}</span>}
      {teams.map((team, index) => {
        const key = teamKey(team.name);
        const state = !winner ? "" : winner === key ? " knockout-winner" : " knockout-loser";
        return (
          <div
            key={index}
            className={"knockout-team" + state + (follows(team.name) ? " knockout-own" : "")}
            onMouseEnter={() => onHover(key)}
            onMouseLeave={() => onHover("")}
          >
            {nationalTeams && nationalFlagCode(team.name, season || match.date) ? (
              <NationalFlag name={team.name} season={season || match.date} />
            ) : team.image ? (
              <Media name={team.name} url={team.image} className="knockout-crest" />
            ) : null}
            <span className="knockout-team-name" title={label(team.name)}>{label(team.name)}</span>
            {match.score ? (
              <strong>{match.score[index]}</strong>
            ) : index === 0 && match.date && !canceled ? (
              <span className="knockout-when">{formatShortDate(match.date, locale)}</span>
            ) : (
              <strong>–</strong>
            )}
            {match.penalties && <small aria-label={td("cup.penaltiesCountAria", { count: match.penalties[index] })}>({match.penalties[index]})</small>}
          </div>
        );
      })}
      {match.legs?.length > 0 && (
        <div className="knockout-legs" aria-label={td("cup.legsAria")}>
          {match.legs.map((leg, index) => {
            const legLabel = match.seriesFormat === "bo3"
              ? t("competitions.seriesGame", { num: index + 1 })
              : index === 0 ? td("cup.firstLeg") : td("cup.secondLeg");
            const penText = leg.penalties ? " (" + leg.penalties.join("–") + ")" : "";
            const text = legLabel + (leg.score ? " " + leg.score.join("–") + penText : " " + td("match.upcomingLower"));
            const legHref = leg.id && hrefForMatch ? hrefForMatch(leg.id, leg.status) : null;
            return legHref ? <Link key={leg.id} href={legHref} prefetch={false}>{text}</Link> : <span key={index}>{text}</span>;
          })}
        </div>
      )}
    </Tag>
  );
}

function Champion({ sides, view, trophy }) {
  const { lang } = useI18n();
  if (!sides.champion) return null;
  const { nationalTeams, season } = view;
  const image = !sides.final ? null : teamKey(sides.final.home) === teamKey(sides.champion) ? sides.final.homeImage : sides.final.awayImage;
  return (
    <div className="knockout-champion">
      {trophy && <img src={trophy} alt="" />}
      <b>
        {nationalTeams && nationalFlagCode(sides.champion, season || sides.final?.date) ? (
          <NationalFlag name={sides.champion} season={season || sides.final?.date} />
        ) : image ? (
          <Media name={sides.champion} url={image} className="knockout-crest" />
        ) : null}
        {bracketTeamLabel(nationalTeams ? localizeCountry(nationalTeamLabel(sides.champion), lang) : sides.champion)}
      </b>
    </div>
  );
}

/* A group the bracket starts from (1974's and 1978's second round, 1982's, 1930's groups) or ends with (1950's final
 * round): its table, with the established winner highlighted. */
function GroupCard({ table, view }) {
  const { t, td, lang, locale } = useI18n();
  const { nationalTeams, season, follows } = view;
  const leader = table.rows.find((row) => row.position === 1 && !row.tied);
  return (
    <div className={"knockout-match knockout-group" + (table.rows.some((row) => follows(row.name)) ? " knockout-followed" : "")}>
      <div className="knockout-group-name">
        <span>{localizeRoundLabel(table.name, td, locale)}</span>
        <span>{t("competitions.colPts")}</span>
      </div>
      {table.rows.map((row) => {
        const displayName = nationalTeams ? localizeCountry(nationalTeamLabel(row.name), lang) : row.name;
        return (
          <div key={row.name} className={"knockout-team" + (leader ? (row === leader ? " knockout-winner" : " knockout-loser") : "") + (follows(row.name) ? " knockout-own" : "")}>
            {nationalTeams && nationalFlagCode(row.name, season) ? <NationalFlag name={row.name} season={season} /> : null}
            <span className="knockout-team-name" title={displayName}>{displayName}</span>
            <strong>{row.points ?? "—"}</strong>
          </div>
        );
      })}
    </div>
  );
}

const ThirdPlace = ({ match, view }) => {
  const { td } = useI18n();
  return match ? (
    <div className="knockout-third">
      <small>{td("comp.round.thirdPlaceShort")}</small>
      <MatchCard match={match} view={view} />
    </div>
  ) : null;
};

/** The round a phone opens on: the first one still to be played, else the final. */
function openRound(rounds) {
  const pending = rounds.findIndex((round) => round.matches.some((match) => !["finished", "canceled"].includes(match.status)));
  return pending === -1 ? rounds.length - 1 : pending;
}

export default function KnockoutBracket({ matches, hrefForMatch, nationalTeams = false, competition, season, highlight = "", trophy = null }) {
  const { t, td, locale } = useI18n();
  const bracket = useMemo(() => buildKnockoutBracket(matches), [matches]);
  const early = bracket.rounds.length > 1 && bracket.rounds[0].key === "round64" ? bracket.rounds[0] : null;
  const rounds = early ? bracket.rounds.slice(1) : bracket.rounds;
  const sides = useMemo(() => bracketSides({ ...bracket, rounds }), [bracket, early]);
  const groups = useMemo(() => bracketGroups(sides, matches, { competition, season }), [sides, matches, competition, season]);
  const last = useMemo(() => finalGroup(matches, { competition, season }), [matches, competition, season]);
  const [hover, setHover] = useState("");
  const [phoneRound, setPhoneRound] = useState(null);
  // The bracket takes the height the screen leaves under its own top edge.
  const grid = useRef(null);
  useEffect(() => {
    const node = grid.current;
    if (!node) return undefined;
    const measure = () => node.style.setProperty("--knockout-top", Math.round(node.getBoundingClientRect().top + window.scrollY) + "px");
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [sides]);
  const view = {
    hrefForMatch,
    nationalTeams,
    season,
    hover,
    onHover: setHover,
    follows: (name) => Boolean(highlight) && (nationalTeams ? sameNationalTeam(name, highlight) : teamKey(name) === teamKey(highlight)),
  };
  if (!bracket.rounds.length && !bracket.preliminary && !bracket.thirdPlace.length) {
    if (!last) return <Empty>{td("cup.bracketPending")}</Empty>;
    return (
      <section className="knockout-section knockout-final-group" aria-label={td("cup.bracketAria")}>
        <Champion sides={{ champion: last.champion }} view={view} trophy={trophy} />
        <GroupCard table={last.table} view={view} />
      </section>
    );
  }
  const started = rounds.some((round) => round.matches.some((match) => match.status === "finished"));
  const legs = rounds.some((round) => round.matches.some((match) => match.legs?.length));
  // A phone's tabs: the groups the bracket starts from, then its rounds.
  const tabs = [...(groups ? [{ key: "groups", label: groups.label === "Second tour" ? td("comp.round.secondRoundShort") : t("competitions.groupsTab"), tables: [...groups.left, ...groups.right] }] : []), ...rounds];
  const activeTab = tabs.find((tab) => tab.key === phoneRound) ?? tabs[openRound(rounds) + (groups ? 1 : 0)];
  // With groups before it, a round's ties are twice as tall: two groups lead to each tie of the first round.
  const depth = groups ? 1 : 0;
  const column = (round, index, side) => (
    <div key={side + round.key} className={"knockout-column knockout-" + side + (index === 0 && !groups ? " knockout-first" : "") + (index === sides.rounds.length - 1 ? " knockout-last" : "")}>
      {round[side].map((match) => (
        <div className="knockout-slot" key={match.key} style={{ gridRow: "span " + 2 ** (index + depth) }}>
          <MatchCard match={match} view={view} />
        </div>
      ))}
    </div>
  );
  const groupColumn = (side) => (
    <div key={side + "groups"} className={"knockout-column knockout-first knockout-" + side + (sides.rounds.length ? "" : " knockout-last")}>
      {groups[side].map((table) => (
        <div className="knockout-slot" key={table.name}>
          <GroupCard table={table} view={view} />
        </div>
      ))}
    </div>
  );
  return (
    <section className={"knockout-section" + (legs ? " knockout-two-legged" : "") + (groups ? " knockout-with-groups" : "")} aria-label={td("cup.bracketAria")}>
      {early && (
        <details className="knockout-early">
          <summary>{td("cup.r64Summary", { count: early.matches.length })}</summary>
          <div className="knockout-list">{early.matches.map((match) => <MatchCard key={match.key} match={match} view={view} />)}</div>
        </details>
      )}
      {bracket.preliminary && (
        <details className="knockout-early" open={!started}>
          <summary>{td("cup.prelimSummary", { label: localizeRoundLabel(bracket.preliminary.label, td, locale), count: bracket.preliminary.matches.length })}</summary>
          <div className="knockout-list">{bracket.preliminary.matches.map((match) => <MatchCard key={match.key} match={match} view={view} />)}</div>
        </details>
      )}
      {sides ? (
        <>
          <div className="knockout-bracket" style={{ "--knockout-columns": sides.rounds.length * 2 + 1 + (groups ? 2 : 0), "--knockout-half": groups ? groups.left.length : sides.half }}>
            <div className="knockout-labels" aria-hidden="true">
              {groups && <span>{localizeRoundLabel(groups.label, td, locale)}</span>}
              {sides.rounds.map((round) => <span key={"left" + round.key}>{localizeRoundLabel(round.label, td, locale)}</span>)}
              <span className="knockout-label-final">{td("comp.round.final")}</span>
              {[...sides.rounds].reverse().map((round) => <span key={"right" + round.key}>{localizeRoundLabel(round.label, td, locale)}</span>)}
              {groups && <span>{localizeRoundLabel(groups.label, td, locale)}</span>}
            </div>
            <div className="knockout-grid" ref={grid}>
              {groups && groupColumn("left")}
              {sides.rounds.map((round, index) => column(round, index, "left"))}
              <div className="knockout-centre">
                <Champion sides={sides} view={view} trophy={trophy} />
                <div className="knockout-final"><MatchCard match={sides.final} view={view} /></div>
                <ThirdPlace match={sides.third} view={view} />
              </div>
              {sides.rounds.map((round, index) => column(round, index, "right")).reverse()}
              {groups && groupColumn("right")}
            </div>
          </div>
          <div className="knockout-phone">
            <div className="segmented-control knockout-rounds" aria-label={td("cup.bracketRoundAria")}>
              {tabs.map((tab) => (
                <button key={tab.key} type="button" aria-pressed={tab === activeTab} onClick={() => setPhoneRound(tab.key)}>
                  {SHORT_KEYS[tab.key] ? td(SHORT_KEYS[tab.key]) : localizeRoundLabel(tab.label, td, locale)}
                </button>
              ))}
            </div>
            {activeTab.key === "final" && <Champion sides={sides} view={view} trophy={trophy} />}
            {activeTab.tables ? (
              <div className="knockout-list">{activeTab.tables.map((table) => <GroupCard key={table.name} table={table} view={view} />)}</div>
            ) : (
              <div className={"knockout-list" + (activeTab.matches.length < 3 ? " knockout-list-single" : "")}>
                {activeTab.matches.map((match) => <MatchCard key={match.key} match={match} view={view} />)}
              </div>
            )}
            {activeTab.key === "final" && <ThirdPlace match={sides.third} view={view} />}
          </div>
        </>
      ) : (
        <div className="knockout-rows">
          {rounds.map((round) => (
            <section key={round.key}>
              <h3>{localizeRoundLabel(round.label, td, locale)}</h3>
              <div className="knockout-list">{round.matches.map((match) => <MatchCard key={match.key} match={match} view={view} />)}</div>
            </section>
          ))}
          {bracket.thirdPlace.length > 0 && (
            <section>
              <h3>{td("comp.round.thirdPlace")}</h3>
              <div className="knockout-list">{bracket.thirdPlace.map((match) => <MatchCard key={match.key} match={match} view={view} />)}</div>
            </section>
          )}
        </div>
      )}
    </section>
  );
}
