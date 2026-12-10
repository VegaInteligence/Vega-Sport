"use client";
/* The « Compositions » tab: one pitch with both teams facing each other, every starter with his
 * photo, number, Vega grade, goals, cards and the minute he went off (hovered: his match in a
 * few figures; clicked: his performance of the match); beside it (under it on narrower screens),
 * each side's coach, substitutes with the minute they came on and whom they replaced, then those
 * who stayed on the bench, each opening his performance too. On a phone the pitch stands up.
 * Before the kick-off each side shows the provider's line-up (official, or « prévisionnelle »),
 * else our probable XI (outlined markers, its absents in place of the bench); from 90 minutes
 * before the kick-off the line-ups are read again every minute until both are official. */
import React, { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { ClubCrest, Empty, Media, Skeleton } from "./UI.jsx";
import { useHoverBubble } from "./HoverCard.jsx";
import PlayerRecent from "./PlayerRecent.jsx";
import { AbsenceGlyph, AbsentRows } from "./Absences.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import useFantasySquads from "../hooks/useFantasySquads.js";
import { FantasyBadges } from "./FantasyBadge.jsx";
import useMatchPlayerStats from "../hooks/useMatchPlayerStats.js";
import useMatchSection from "../hooks/useMatchSection.js";
import { useMatchGrades } from "../services/match-grades.js";
import {
  LINEUPS_WATCH, lineupSides, lineupView, lineupsWatched, playerRows, probableImages, probableView, probableWanted,
} from "../services/match-tabs.js";
import { liveEventsToLineupEvents } from "../services/match-live.js";
import { number } from "../services/format.js";
import { GRADE_HIGH, matchGrade10 } from "../services/grades.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import { formatShortIsoDate } from "../i18n/formatters.js";
import s from "./MatchTabs.module.css";
import o from "./MatchPlayerOpen.module.css";

// A surname's particle stays with it: « Théo Le Bris » → « Le Bris », « Kevin De Bruyne » → « De Bruyne ».
const PARTICLES = new Set(["de", "da", "di", "do", "dos", "du", "del", "der", "van", "von", "le", "la", "ter", "ten", "el", "al", "ben"]);
const shortName = (name) => {
  const parts = String(name || "").trim().split(/\s+/);
  if (parts.length < 2 || parts.at(-1).length <= 2) return name;
  return parts.length > 2 && PARTICLES.has(parts.at(-2).toLowerCase()) ? parts.slice(-2).join(" ") : parts.at(-1);
};
const gradeTone = (grade) => (grade == null ? "" : grade >= GRADE_HIGH ? s.gradeHigh : grade < 45 ? s.gradeLow : "");

const STATE_KEYS = {
  official: "match.lineupOfficial",
  forecast: "match.lineupForecast",
  probable: "match.lineupProbable",
};
function BasisLine({ basis }) {
  const { td, locale } = useI18n();
  if (!basis?.lineups) return null;
  const span = basis.from && basis.to ? ` · ${formatShortIsoDate(basis.from, locale)} – ${formatShortIsoDate(basis.to, locale)}` : "";
  return (
    <p className={s.bubbleNote}>
      {td("match.probableBasis", { count: basis.lineups, span })}
    </p>
  );
}
/** A side's state beside its name: official, the provider's forecast, or ours (its basis when hovered). */
function SideState({ data, bubble }) {
  const { td } = useI18n();
  if (!data?.state) return null;
  const hover =
    data.state === "probable" && data.basis
      ? {
          tabIndex: 0,
          onMouseEnter: (event) => bubble.show(event.currentTarget, <BasisLine basis={data.basis} />),
          onMouseLeave: bubble.hide,
          onFocus: (event) => bubble.show(event.currentTarget, <BasisLine basis={data.basis} />),
          onBlur: bubble.hide,
        }
      : {};
  return (
    <span className={s.sideState} data-state={data.state} {...hover}>
      <i aria-hidden="true" />
      {STATE_KEYS[data.state] ? td(STATE_KEYS[data.state]) : data.state}
    </span>
  );
}
/** Before the kick-off: each side's crest, name, formation and state, facing each other over the pitch. */
function SidesHead({ match, sides, bubble }) {
  const { td } = useI18n();
  return (
    <div className={s.sidesHead}>
      {["home", "away"].map((side) => {
        const team = match[side];
        return (
          <div key={side} className={s.sideHead} data-side={side} data-lineup-state={sides[side]?.state || "none"}>
            <ClubCrest club={team} size={28} />
            <span className={s.sideName}>
              <strong>{team.name}</strong>
              {sides[side]?.formation && <span className={s.sideFormation}>{sides[side].formation}</span>}
            </span>
            {sides[side] ? <SideState data={sides[side]} bubble={bubble} /> : <span className={s.sideState} data-state="none">{td("match.notSpecifiedFem")}</span>}
          </div>
        );
      })}
    </div>
  );
}

/** Phones get a standing pitch: home at the foot attacking up, away at the top. */
function useStanding() {
  const [standing, setStanding] = useState(false);
  useEffect(() => {
    const query = window.matchMedia("(max-width: 760px)");
    const update = () => setStanding(query.matches);
    update();
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);
  return standing;
}

/** Where a starter stands, in % of the pitch box: his side attacks to the right (or up). */
function spot(p, side, standing) {
  const depth = 3 + p.x * 46, across = 8 + p.y * 84;
  if (standing)
    return side === "home" ? { left: across, top: 100 - depth } : { left: 100 - across, top: depth };
  return side === "home" ? { left: depth, top: across } : { left: 100 - depth, top: 100 - across };
}

/** A probable starter: how often he started in the basis, whom he replaces. */
function ProbableNotes({ p, basis }) {
  const { td } = useI18n();
  const starts = p.share != null && basis?.lineups ? Math.round(p.share * basis.lineups) : null;
  if (starts == null && !p.replaces) return null;
  return (
    <>
      {starts != null && (
        <p className={s.bubbleNote}>
          {td("match.startedTimes", { starts, total: basis.lineups })}
        </p>
      )}
      {p.replaces && (
        <p className={`${s.bubbleNote} ${s.bubbleReplaces}`}>
          <AbsenceGlyph kind={p.replaces.kind || "unknown"} />
          {td("match.replaces", { name: p.replaces.name })}
        </p>
      )}
    </>
  );
}

function ProbableLine({ p, basis }) {
  return (
    <>
      <p className={s.bubbleHead}>{p.name}</p>
      <ProbableNotes p={p} basis={basis} />
    </>
  );
}

function PlayerLine({ p, row }) {
  const { t, td, lang } = useI18n();
  const facts = [
    p.minutes != null && `${number(p.minutes)} ${lang === "ru" ? "мин" : "min"}`,
    p.goals.length && `${t(pluralKey("common.goal", p.goals.length), { count: p.goals.length })} (${p.goals.map((m) => `${m}′`).join(", ")})`,
    row?.assists > 0 && t(pluralKey("common.assistShort", row.assists), { count: row.assists }),
    row?.xg != null && `${number(row.xg, 2)} xG`,
    row?.passes != null && row?.passesTotal && `${row.passes}/${row.passesTotal} ${td("match.passes").toLowerCase()}`,
    row?.duelsWon != null && td(pluralKey("match.duelsWonCount", row.duelsWon), { count: row.duelsWon }),
    row?.saves != null && td(pluralKey("match.savesCount", row.saves), { count: row.saves }),
  ].filter(Boolean);
  return (
    <>
      <p className={s.bubbleHead}>
        {p.name}
        {p.grade != null && <span className={`${s.grade} ${gradeTone(p.grade)}`}>{number(matchGrade10(p.grade), 1)}</span>}
      </p>
      <p className={s.bubbleNote}>{facts.join(" · ") || td("match.noStat")}</p>
      {p.cards.map((c, i) => (
        <p key={i} className={s.bubbleNote}>
          <i className={`${s.cardIcon} ${c.kind === "yellow" ? s.yellow : s.red}`} /> {c.minute}′
        </p>
      ))}
      {p.off && (
        <p className={s.bubbleNote}>
          ▼ {td("match.subOffAt", { minute: p.off.minute })}
          {p.off.by?.name ? ` ${td("match.subOffBy", { name: p.off.by.name })}` : ""}
        </p>
      )}
      {p.on && (
        <p className={s.bubbleNote}>
          ▲ {td("match.subOnAt", { minute: p.on.minute })}
          {p.on.for?.name ? ` ${td("match.subOnFor", { name: p.on.for.name })}` : ""}
        </p>
      )}
    </>
  );
}

function Marker({ p, side, standing, bubble, row, basis, onOpen, recent, fantasyBadges }) {
  const { td } = useI18n();
  const at = spot(p, side, standing);
  // Before the kick-off: his last five matches and a link to his page (FAILURE_MODES § 71).
  const line = recent && p.id ? (
    <PlayerRecent
      playerId={p.id}
      name={p.name}
      matchId={recent.matchId}
      season={recent.season}
      positionId={p.positionId}
      replaces={p.probable ? <ProbableNotes p={p} basis={basis} /> : null}
    />
  ) : p.probable ? (
    <ProbableLine p={p} basis={basis} />
  ) : (
    <PlayerLine p={p} row={row} />
  );
  const body = (
    <>
      <span className={s.markerPhoto}>
        <Media name={p.name} url={p.imageUrl} className={`player-avatar ${s.markerAvatar} ${side === "home" ? s.homeRing : s.awayRing}`} />
        {p.shirt && <span className={s.markerNumber}>{p.shirt}</span>}
        {fantasyBadges?.length > 0 && (
          <span className="fantasy-marker-pill" title={fantasyBadges.map((b) => b.shortName).join(", ")}>
            {fantasyBadges[0].badgeLabel}
          </span>
        )}
        {p.grade != null && <span className={`${s.markerGrade} ${gradeTone(p.grade)}`}>{number(matchGrade10(p.grade), 1)}</span>}
      </span>
      <span className={s.markerName}>
        {shortName(p.name)}
        {p.captain ? " ©" : ""}
      </span>
      {(p.goals.length > 0 || p.ownGoals.length > 0 || p.cards.length > 0 || p.off) && (
        <span className={s.markerTags}>
          {p.goals.map((m) => <span key={`g${m}`} title={td("match.goalAt", { minute: m })}>⚽</span>)}
          {p.ownGoals.map((m) => <span key={`o${m}`} title={td("match.ownGoalAt", { minute: m })} className={s.ownGoal}>⚽</span>)}
          {p.cards.map((c, i) => <i key={i} className={`${s.cardIcon} ${c.kind === "yellow" ? s.yellow : s.red}`} title={`${c.minute}′`} />)}
          {p.off && <span className={s.off}>▼ {p.off.minute}′</span>}
        </span>
      )}
    </>
  );
  const style = { left: `${at.left}%`, top: `${at.top}%` };
  const hover = {
    onMouseEnter: (event) => bubble.show(event.currentTarget, line),
    onMouseLeave: bubble.hide,
    onFocus: (event) => bubble.show(event.currentTarget, line),
    onBlur: bubble.hide,
  };
  return p.id ? (
    <button
      type="button"
      className={`${s.marker} ${o.marker} ${p.probable ? s.probable : ""}`}
      style={style}
      data-marker={p.probable ? "probable" : "lineup"}
      aria-label={`${p.name}${p.shirt ? `, ${td("match.shirtNumber", { number: p.shirt })}` : ""}${p.replaces ? `, ${td("match.replacesLower", { name: p.replaces.name })}` : ""}`}
      onClick={(event) => {
        // Before the kick-off a click (or a tap) pins the bubble, whose link opens his page.
        if (recent) return bubble.pin(event.currentTarget, line);
        bubble.hide();
        onOpen(p.id);
      }}
      {...hover}
    >
      {body}
    </button>
  ) : (
    <span className={`${s.marker} ${p.probable ? s.probable : ""}`} style={style} data-marker={p.probable ? "probable" : "lineup"}>
      {body}
    </span>
  );
}

function PitchLines({ standing }) {
  return standing ? (
    <svg className={s.pitchLines} viewBox="0 0 68 105" preserveAspectRatio="none" aria-hidden="true">
      <rect x=".5" y=".5" width="67" height="104" />
      <line x1=".5" y1="52.5" x2="67.5" y2="52.5" />
      <circle cx="34" cy="52.5" r="9" />
      <rect x="14" y=".5" width="40" height="16" />
      <rect x="14" y="88.5" width="40" height="16" />
    </svg>
  ) : (
    <svg className={s.pitchLines} viewBox="0 0 105 68" preserveAspectRatio="none" aria-hidden="true">
      <rect x=".5" y=".5" width="104" height="67" />
      <line x1="52.5" y1=".5" x2="52.5" y2="67.5" />
      <circle cx="52.5" cy="34" r="9" />
      <rect x=".5" y="14" width="16" height="40" />
      <rect x="88.5" y="14" width="16" height="40" />
    </svg>
  );
}

function BenchChips({ players, onOpen, hrefOf, badgesForPlayer }) {
  return (
    <div className={o.chips}>
      {players.map((p) => {
        const text = `${p.shirt ? `${p.shirt} · ` : ""}${p.name}`;
        const fBadges = badgesForPlayer?.(p.id);
        // Before the kick-off a substitute opens his page: the match has no performance yet (§ 71).
        if (p.id && hrefOf)
          return (
            <Link key={p.id} className={`${o.open} ${o.chip}`} href={hrefOf(p.id)} prefetch={false}>
              {text}
              <FantasyBadges badges={fBadges} compact />
            </Link>
          );
        return p.id ? (
          <button type="button" key={p.id} className={`${o.open} ${o.chip}`} onClick={() => onOpen(p.id)}>
            {text}
            <FantasyBadges badges={fBadges} compact />
          </button>
        ) : (
          <span key={p.name} className={o.chip}>
            {text}
          </span>
        );
      })}
    </div>
  );
}

function SideBench({ side, team, data, before, asOf, onOpen, hrefOf, badgesForPlayer }) {
  const { td } = useI18n();
  if (!data) return <p className={o.none}>{td("match.lineupMissing", { team: team?.name || side })}</p>;
  const head = (
    <div className={o.benchHead}>
      <Media name={team?.name} url={data.team?.image_url || team?.imageUrl} size={20} kind="club" />
      <h3>{team?.name}</h3>
      {data.formation && <strong>{data.formation}</strong>}
    </div>
  );
  // Our probable XI: its absents in place of the bench.
  if (data.state === "probable")
    return (
      <section className={`${o.bench} ${side === "away" ? o.away : ""}`} aria-label={td("match.absentsOfAria", { team: team?.name || side })} data-lineup-state="probable">
        {head}
        <p className={o.label}>{td("match.absents")}</p>
        {data.absent.length ? <AbsentRows rows={data.absent} asOf={asOf} /> : <p className={o.none}>{td("match.noAbsent")}</p>}
      </section>
    );
  // Before the kick-off: the substitutes, nobody has come on yet.
  if (before)
    return (
      <section className={`${o.bench} ${side === "away" ? o.away : ""}`} aria-label={td("match.benchOfAria", { team: team?.name || side })} data-lineup-state={data.state}>
        {head}
        {data.coach && (
          <p className={o.coach}>
            {td("match.coach")} : <b>{data.coach}</b>
          </p>
        )}
        <p className={o.label}>{td("match.subs")}</p>
        {data.bench.length ? <BenchChips players={data.bench} onOpen={onOpen} hrefOf={hrefOf} badgesForPlayer={badgesForPlayer} /> : <p className={o.none}>{td("match.notSpecifiedPlural")}</p>}
      </section>
    );
  return (
    <section className={`${o.bench} ${side === "away" ? o.away : ""}`} aria-label={td("match.benchOfAria", { team: team?.name || side })}>
      {head}
      <p className={o.coach}>
        {td("match.coach")} : <b>{data.coach || td("match.notSpecifiedMasc")}</b>
        {data.confirmed === false ? ` · ${td("match.lineupForecast").toLowerCase()}` : ""}
      </p>
      <p className={o.label}>{td("match.enteredPlay")}</p>
      {data.entered.length ? (
        data.entered.map((p) => {
          const content = (
            <>
              <span className={o.subMinute}>▲ {p.on.minute}′</span>
              <Media name={p.name} url={p.imageUrl} className={`player-avatar ${o.avatar}`} />
              <span className={o.who}>
                <span className={o.name}>
                  {p.name}
                  <FantasyBadges badges={badgesForPlayer?.(p.id)} compact />
                </span>
                <small>{td("match.forPlayer", { name: p.on.for?.name || "—" })}</small>
              </span>
              {p.grade != null ? <span className={`${s.grade} ${gradeTone(p.grade)}`}>{number(matchGrade10(p.grade), 1)}</span> : <span />}
            </>
          );
          return p.id ? (
            <button type="button" className={`${o.open} ${o.sub}`} key={p.id} onClick={() => onOpen(p.id)}>
              {content}
            </button>
          ) : (
            <div className={o.sub} key={p.name}>
              {content}
            </div>
          );
        })
      ) : (
        <p className={o.none}>{td("match.noSub")}</p>
      )}
      {data.bench.length > 0 && (
        <>
          <p className={o.label}>{td("match.unusedBench")}</p>
          <BenchChips players={data.bench} onOpen={onOpen} badgesForPlayer={badgesForPlayer} />
        </>
      )}
    </section>
  );
}

export default function MatchLineups({ match, before, now, live = null }) {
  const f = useFootballData();
  const fantasy = useFantasySquads();
  const { td } = useI18n();
  const lineupsSeen = useRef(null);
  // Watched until both sides are official, from 90 min before the kick-off to 30 min after it.
  const watch = lineupsWatched(match, lineupsSeen.current, now);
  const lineups = useMatchSection(match, "lineups", true, { every: watch ? LINEUPS_WATCH.every : 0 });
  if (lineups.data) lineupsSeen.current = lineups.data;
  const settled = useRef(false);
  if (lineups.data || lineups.error) settled.current = true;
  // Ours only while a side lacks the provider's eleven; a 404 or a failed read leaves the other states.
  const wanted = probableWanted(before, lineups.data);
  const probable = useMatchSection(match, "lineups/probable", settled.current && wanted);
  // PL-76 / P2-17 / P2-18: while live before core collection, synthesize lineup events from live.events
  // instead of issuing guaranteed-404 requests to /events, /players, or /api/rankings/match; keep
  // players/grades gated until core finishes or both events+stats have handed over, and honor an
  // authoritative empty core events array once it resolves.
  const readCoreEvents =
    !before &&
    (match.status === "finished" ||
      live?.families?.events === "core" ||
      (match.status !== "in_play" && (!live || live.status === "scheduled")));
  const readCorePlayerPost =
    !before &&
    (match.status === "finished" ||
      (live?.families?.events === "core" && live?.families?.stats === "core") ||
      (match.status !== "in_play" && (!live || live.status === "scheduled")));
  const events = useMatchSection(match, "events", readCoreEvents);
  const players = useMatchPlayerStats(match, readCorePlayerPost);
  const grades = useMatchGrades(match.id, readCorePlayerPost);
  const standing = useStanding();
  const bubble = useHoverBubble({ width: before ? 300 : 280, interactive: before });
  const recent = before ? { matchId: match.id, season: match.season || f.season } : null;
  const playerHref = before ? (id) => f.href("/joueurs/", { id, season: recent.season, league: "", q: "" }) : null;
  const rows = useMemo(() => playerRows(players.data), [players.data]);
  const byId = useMemo(() => new Map(rows.map((r) => [r.id, r])), [rows]);
  const images = useMemo(() => probableImages(probable.data), [probable.data]);
  const effectiveEvents = useMemo(() => {
    if (Array.isArray(events.data?.events)) return events.data.events;
    return !before && live ? liveEventsToLineupEvents(live) : null;
  }, [events.data, before, live]);
  const view = useMemo(
    () => lineupView(lineups.data, effectiveEvents, rows, grades, images),
    [lineups.data, effectiveEvents, rows, grades, images],
  );
  const sides = useMemo(() => lineupSides(view, probableView(probable.data)), [view, probable.data]);
  if (!settled.current || (wanted && probable.loading && !probable.data))
    return <Skeleton label={td("match.loadingLineups")} lines={4} />;
  if (!sides.home && !sides.away) return <Empty>{td("match.lineupsEmpty")}</Empty>;
  const open = (id) => f.setPlayer(`${match.id}:${id}`);
  const asOf = probable.data?.computedAt?.slice(0, 10) || null;
  const happened = ["home", "away"].some((side) =>
    (sides[side]?.starters || []).some((p) => p.goals.length || p.ownGoals.length || p.cards.length || p.off),
  );
  return (
    <section className={`card ${s.panel}`} data-lineups={before ? "before" : "played"}>
      {before && <SidesHead match={match} sides={sides} bubble={bubble} />}
      <div className={o.lineups}>
        <div className={o.pitchCol}>
          {!before && (
            <div className={s.lineupHead}>
              <div className={s.lineupSide} data-side="home">
                <h3>{match.home.name}</h3>
                {sides.home?.formation && <span className={s.sideFormation}>{sides.home.formation}</span>}
              </div>
              {happened && (
                <div className={s.legend}>
                  <span>⚽ {td("match.legendGoal")}</span>
                  <span>
                    <i className={`${s.cardIcon} ${s.yellow}`} /> {td("match.legendCard")}
                  </span>
                  <span className={s.off}>▼ {td("match.legendSubOff")}</span>
                </div>
              )}
              <div className={s.lineupSide} data-side="away">
                <h3>{match.away.name}</h3>
                {sides.away?.formation && <span className={s.sideFormation}>{sides.away.formation}</span>}
              </div>
            </div>
          )}
          <div className={`${s.pitch} ${standing ? s.pitchStanding : ""}`} data-lineup-pitch="">
            <PitchLines standing={standing} />
            {["home", "away"].flatMap((side) =>
              (sides[side]?.starters || [])
                .filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y))
                .map((p) => (
                  <Marker
                    key={`${side}:${p.id || p.name}`}
                    p={p}
                    side={side}
                    standing={standing}
                    bubble={bubble}
                    row={byId.get(p.id)}
                    basis={sides[side]?.basis}
                    onOpen={open}
                    recent={recent}
                    fantasyBadges={fantasy.badgesForPlayer(p.id)}
                  />
                )),
            )}
          </div>
        </div>
        <div className={o.benches}>
          <SideBench side="home" team={match.home} data={sides.home} before={before} asOf={asOf} onOpen={open} hrefOf={playerHref} badgesForPlayer={fantasy.badgesForPlayer} />
          <SideBench side="away" team={match.away} data={sides.away} before={before} asOf={asOf} onOpen={open} hrefOf={playerHref} badgesForPlayer={fantasy.badgesForPlayer} />
        </div>
      </div>
      {bubble.bubble}
    </section>
  );
}
