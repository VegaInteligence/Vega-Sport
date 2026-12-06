"use client";
import Link from "next/link";
import React, { useEffect, useMemo, useRef, useState } from "react";
import { Card, Media } from "./UI.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { validDay } from "../services/fixtures.js";
import {
  competitionHighlights,
  highlightKickoff,
  highlightScore,
  highlightTeam,
  upcomingLimitFor,
  recentResultCapacity,
} from "../services/competition-highlights.js";
import { leagueStrength, useLeagueLevels } from "../services/league-levels.js";
import LeagueStrengthCard from "./LeagueStrengthCard.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatClock, formatLocalizedDate, useVisitorTimeZone } from "../i18n/formatters.js";

function HighlightMatch({ match, competition, season, upcoming }) {
  const f = useFootballData();
  const { td, locale } = useI18n();
  const timeZone = useVisitorTimeZone();
  const kickoff = highlightKickoff(match);
  const dateValue = kickoff !== null ? new Date(kickoff).toISOString() : validDay(match.date) ? match.date : "";
  const label = dateValue
    ? formatLocalizedDate(dateValue, locale, { day: "numeric", month: "short", year: "numeric", timeZone })
    : td("comp.highlights.dateTbd");
  const hour = upcoming && kickoff !== null ? formatClock(kickoff, locale, timeZone) : null;
  const home = highlightTeam(match, "home"), away = highlightTeam(match, "away");
  return (
    <Link
      className="competition-highlight-match"
      prefetch={false}
      href={f.href("/matchs/", {
        tab: "results",
        id: match.id,
        competition: match.league?.id || competition.id,
        sourceSeason: match.season || season,
      })}
    >
      <time dateTime={dateValue || undefined} className="competition-highlight-date">
        {label}{hour ? " · " + hour : ""}
      </time>
      {[home, away].map((team, index) => (
        <span key={index} className="competition-highlight-team">
          <Media name={team.name} url={team.image_url || team.imageUrl} />
          <span className="competition-highlight-name">{team.name}</span>
          {!upcoming && <strong>{highlightScore(match, index === 0 ? "home" : "away")}</strong>}
        </span>
      ))}
    </Link>
  );
}

// The standings card's own height, table and legend: on /competitions the card stretches to the column's foot
// (§ 82), so its box would only give back the column's height and nothing would ever be trimmed (hugo, 27 Nov
// 2026: « le super gap que tu as laissé sous le classement »). The veil's stretch is taken off.
function tableHeight(card) {
  const height = card.getBoundingClientRect().height;
  const veil = card.querySelector(".competition-standings");
  const first = veil?.firstElementChild, last = veil?.lastElementChild;
  if (!first || !last) return height;
  const style = window.getComputedStyle(veil);
  const content = last.getBoundingClientRect().bottom - first.getBoundingClientRect().top
    + (Number.parseFloat(style.paddingTop) || 0) + (Number.parseFloat(style.paddingBottom) || 0);
  return height - Math.max(0, veil.getBoundingClientRect().height - content);
}

// A result row's own height: on /competitions the rows share the card's rest (§ 82d), so their box is taller than
// their content and would shrink the count at each measure.
function rowHeight(row) {
  const first = row.firstElementChild, last = row.lastElementChild;
  if (!first || !last) return row.getBoundingClientRect().height;
  const style = window.getComputedStyle(row);
  return last.getBoundingClientRect().bottom - first.getBoundingClientRect().top
    + ["paddingTop", "paddingBottom", "borderTopWidth", "borderBottomWidth"].reduce((sum, key) => sum + (Number.parseFloat(style[key]) || 0), 0);
}

export default function CompetitionHighlights({ matches, competition, season, onShowMatches }) {
  const { t, td } = useI18n();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60000);
    return () => clearInterval(timer);
  }, []);
  const [recentLimit, setRecentLimit] = useState(5);
  const [upcomingLimit, setUpcomingLimit] = useState(4);
  const highlightsRef = useRef(null);
  const { upcoming: allUpcoming, recent: allRecent } = useMemo(
    () => competitionHighlights(matches, now, Math.max(4, recentLimit)),
    [matches, now, recentLimit],
  );
  const upcoming = allUpcoming.slice(0, upcomingLimit);
  const upcomingCount = allUpcoming.length;
  const recent = allRecent.slice(0, recentLimit);
  const levels = useLeagueLevels();
  const strength = useMemo(() => leagueStrength(levels, competition.id), [levels, competition.id]);
  useEffect(() => {
    const aside = highlightsRef.current;
    const standings = aside?.closest(".competition-detail-layout--overview")?.querySelector(".competition-detail");
    const nextCard = aside?.querySelector(".competition-highlights-upcoming");
    const levelCard = aside?.querySelector(".competition-level");
    const resultsCard = aside?.querySelector(".competition-highlights-results");
    const header = resultsCard?.querySelector(".card-header");
    if (!aside || !standings || !nextCard || !resultsCard || !header) return;
    const update = () => {
      if (!window.matchMedia("(min-width: 1051px)").matches) {
        setRecentLimit(5);
        setUpcomingLimit(4);
        return;
      }
      const row = resultsCard.querySelector(".competition-highlight-match");
      if (!row) return;
      const gap = Number.parseFloat(window.getComputedStyle(aside).rowGap) || 0;
      const sizes = {
        standingsHeight: tableHeight(standings),
        // The league's level card stands above the two others: its height and its gap are theirs to give.
        upcomingHeight: nextCard.getBoundingClientRect().height + (levelCard ? levelCard.getBoundingClientRect().height + gap : 0),
        headerHeight: header.getBoundingClientRect().height,
        rowHeight: rowHeight(row),
        gap,
      };
      // A short table (18 clubs, or fewer): fewer next matches before the column runs past it.
      const nextRow = nextCard.querySelector(".competition-highlight-match");
      const upcomingLimit = upcomingLimitFor({
        sizes, shown: nextCard.querySelectorAll(".competition-highlight-match").length,
        upcomingRow: nextRow?.getBoundingClientRect().height, available: upcomingCount,
      });
      if (upcomingLimit !== null) setUpcomingLimit((previous) => previous === upcomingLimit ? previous : upcomingLimit);
      const limit = recentResultCapacity(sizes);
      setRecentLimit((previous) => previous === limit ? previous : limit);
    };
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(update);
    observer?.observe(standings);
    const table = standings.querySelector(".competition-standings")?.firstElementChild;
    if (table) observer?.observe(table);
    observer?.observe(nextCard);
    if (levelCard) observer?.observe(levelCard);
    observer?.observe(header);
    window.addEventListener("resize", update);
    update();
    return () => { observer?.disconnect(); window.removeEventListener("resize", update); };
  }, [competition.id, season, matches, upcoming.length, upcomingCount, upcomingLimit, Boolean(strength)]);
  return (
    <aside ref={highlightsRef} className={"competition-highlights" + (strength ? " competition-highlights--level" : "")} aria-label={td("match.competitionMatchesAria")}>
      <LeagueStrengthCard strength={strength} />
      <Card title={t("report.nextMatches")} className="competition-highlights-card competition-highlights-upcoming" action={
        <button type="button" className="competition-highlights-more" onClick={() => onShowMatches("not_started")}>{td("comp.highlights.seeAll")}</button>
      }>
        {upcoming.length ? <>
          {upcoming.some((match) => highlightKickoff(match) !== null) && <p className="competition-highlights-caption">{td("comp.highlights.parisHours")}</p>}
          {upcoming.map((match) => <HighlightMatch key={match.id} match={match} competition={competition} season={season} upcoming />)}
        </> : <p className="competition-highlights-empty">{td("comp.highlights.noUpcoming")}</p>}
      </Card>
      <Card title={td("comp.highlights.recentResults")} className="competition-highlights-card competition-highlights-results" action={
        <button type="button" className="competition-highlights-more" onClick={() => onShowMatches("finished")}>{td("comp.highlights.seeAll")}</button>
      }>
        {recent.length ? recent.map((match) => <HighlightMatch key={match.id} match={match} competition={competition} season={season} />)
          : <p className="competition-highlights-empty">{td("comp.highlights.noResults")}</p>}
      </Card>
    </aside>
  );
}
