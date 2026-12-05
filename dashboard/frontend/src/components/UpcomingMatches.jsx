"use client";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import React, { useDeferredValue, useEffect, useMemo, useState } from "react";
import { useFootball } from "../hooks/FootballContext.jsx";
import useFavourites from "../hooks/useFavourites.js";
import { favouritesFirstWithinDay, involvesFavourite } from "../services/preference-effects.js";
import { Media, Pager } from "./UI.jsx";
import Icon from "./Icon.jsx";
import {
  competitionIndex,
  fixtureCompetition,
} from "../services/competition-identity.js";
import {
  dayLabel,
  fixtureWeek,
  parisDay,
  shiftDay,
  upcomingFixtures,
  validDay,
} from "../services/fixtures.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import { formatClock, useVisitorTimeZone } from "../i18n/formatters.js";

const CHAMPIONS_LEAGUE_ID = "l_0bfbkO";
function useClock() {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const update = () => setNow(Date.now());
    const timer = window.setInterval(update, 30_000);
    document.addEventListener("visibilitychange", update);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, []);
  return now;
}
function Fixture({ entry, week, compact, competitions }) {
  const f = useFootball(),
    { t, locale } = useI18n(),
    timeZone = useVisitorTimeZone(),
    { fixture, kickoff, day } = entry,
    competition = fixtureCompetition(fixture, competitions);
  return (
    <Link prefetch={false}
      className={`fixture-link${compact ? " fixture-tile" : ""}`}
      href={f.href("/matchs/", {
        id: fixture.id,
        competition: fixture.league?.id,
        sourceSeason: fixture.season,
        from: "upcoming",
        tab: "upcoming",
        week,
      })}
      data-fixture-id={fixture.id}
    >
      <span className="fixture-competition">
        <Media
          name={competition.name}
          url={competition.imageUrl}
          className="crest fixture-competition-crest"
          initials={false}
        />
        <span className="fixture-competition-copy">
          <span className="fixture-competition-name">{competition.name}</span>
          {competition.country && (
            <span className="fixture-competition-country">
              {competition.country}
            </span>
          )}
        </span>
      </span>
      <span className="fixture-teams">
        {[fixture.home_team, fixture.away_team].map((team, i) => (
          <span className="fixture-team" key={i}>
            <Media name={team?.name || t("calendar.team")} url={team?.image_url} />
            <strong>{team?.name || t("calendar.teamTbd")}</strong>
          </span>
        ))}
      </span>
      <span className="fixture-kickoff">
        {compact && (
          <span>{dayLabel(day, { weekday: "short", month: "short" })}</span>
        )}
        {kickoff === null ? (
          <strong>{t("calendar.timeTbd")}</strong>
        ) : (
          <time dateTime={new Date(kickoff).toISOString()}>
            {formatClock(kickoff, locale, timeZone)}
          </time>
        )}
      </span>
      <Icon name="arrow" className="fixture-arrow" />
    </Link>
  );
}
export default function UpcomingMatches({
  compact = false,
  paginated = false,
  nextPageAvailable = false,
}) {
  const f = useFootball(),
    { t } = useI18n(),
    search = useSearchParams(),
    now = useClock();
  const currentWeek = fixtureWeek(parisDay(now));
  const requested = search.get("week");
  const week =
    !compact && validDay(requested) ? fixtureWeek(requested) : currentWeek;
  const current = week.start === currentWeek.start;
  const [page, setPage] = useState(1);
  const competitions = useMemo(
    () => competitionIndex(f.competitions, f.data.competitions, f.catalog),
    [f.competitions, f.data.competitions, f.catalog],
  );
  // Follows the search without blocking the keystroke that changed it.
  const query = useDeferredValue(f.filters.query),
    league = useDeferredValue(f.filters.league),
    favoriteLeagueIds =
      compact && f.filters.league === "all"
        ? f.preferences.favoriteLeagueIds
        : undefined;
  const favouriteClubs = useFavourites().clubs;
  const entries = useMemo(() => {
    const listed = upcomingFixtures(f.data.fixtures, {
      week,
      now,
      league,
      query,
      favoriteLeagueIds,
    });
    // Effect 3: on the matches page, a favourite club's match leads its day.
    return compact
      ? listed
      : favouritesFirstWithinDay(
          listed,
          (entry) => entry.day,
          (entry) => involvesFavourite(entry.fixture, favouriteClubs),
        );
  }, [f.data.fixtures, week.start, now, league, query, favoriteLeagueIds, compact, favouriteClubs]);
  // The home preview always lists Champions League matches first.
  const preview = useMemo(
    () =>
      compact
        ? [...entries].sort(
            (a, b) =>
              (b.fixture.league?.id === CHAMPIONS_LEAGUE_ID) -
              (a.fixture.league?.id === CHAMPIONS_LEAGUE_ID),
          )
        : entries,
    [compact, entries],
  );
  const pageCount = Math.max(1, Math.ceil(entries.length / 40));
  const selectedPage = Math.min(page, pageCount);
  useEffect(
    () => setPage(1),
    [week.start, f.filters.league, f.filters.query, f.focus, f.season],
  );
  const visible = compact
    ? preview.slice(0, 6)
    : entries.slice((selectedPage - 1) * 40, selectedPage * 40);
  const groups = new Map();
  for (const entry of visible) {
    if (!groups.has(entry.day)) groups.set(entry.day, []);
    groups.get(entry.day).push(entry);
  }
  const calendarHref = (start) =>
    f.href("/matchs/", { tab: "upcoming", week: start });
  return (
    <section
      className={`upcoming-section${compact ? " upcoming-preview" : " weekly-calendar"}`}
      aria-label={compact ? t("calendar.upcomingThisWeek") : t("calendar.upcomingMatches")}
    >
      <div className="upcoming-heading">
        <div>
          <h2>
            {compact
              ? t("calendar.upcomingThisWeek")
              : `${dayLabel(week.start, { month: "short" })} — ${dayLabel(week.end, { month: "short", year: "numeric" })}`}
          </h2>
          <span className="upcoming-meta">
            <span>
              {t(pluralKey("common.match", entries.length), { count: entries.length })}
              {paginated ? t("calendar.onThisPage") : ""}
            </span>
            <span>{t("calendar.parisTimeCap")}</span>
          </span>
        </div>
        {compact ? (
          <Link prefetch={false} className="inline-link" href={calendarHref(week.start)}>
            {t("calendar.allUpcoming")} <Icon name="arrow" />
          </Link>
        ) : (
          <nav className="week-navigation" aria-label={t("calendar.chooseWeekAria")}>
            <Link prefetch={false}
              className="button button-secondary week-arrow"
              aria-label={t("calendar.prevWeek")}
              href={calendarHref(shiftDay(week.start, -7))}
            >
              <Icon name="back" />
            </Link>
            <Link prefetch={false}
              className={`button ${current ? "button-primary" : "button-secondary"}`}
              aria-current={current ? "date" : undefined}
              href={calendarHref(currentWeek.start)}
            >
              {t("calendar.thisWeek")}
            </Link>
            <Link prefetch={false}
              className="button button-secondary week-arrow"
              aria-label={t("calendar.nextWeek")}
              href={calendarHref(shiftDay(week.start, 7))}
            >
              <Icon name="arrow" />
            </Link>
          </nav>
        )}
      </div>
      {entries.length ? (
        compact ? (
          <div className="fixture-preview-grid">
            {visible.map((entry) => (
              <Fixture
                key={entry.fixture.id}
                entry={entry}
                week={week.start}
                competitions={competitions}
                compact
              />
            ))}
          </div>
        ) : (
          <div className="fixture-days">
            {[...groups].map(([day, items]) => (
              <section
                className="fixture-day"
                key={day}
                aria-label={dayLabel(day, { weekday: "long" })}
              >
                <h3>
                  <span>
                    {day === parisDay(now)
                      ? t("common.today")
                      : dayLabel(day, {
                          weekday: "long",
                          day: undefined,
                          month: undefined,
                        })}
                  </span>
                  <time dateTime={day}>
                    {dayLabel(day, { month: "short" })}
                  </time>
                </h3>
                <div className="fixture-day-list">
                  {items.map((entry) => (
                    <Fixture
                      key={entry.fixture.id}
                      entry={entry}
                      week={week.start}
                      competitions={competitions}
                    />
                  ))}
                </div>
              </section>
            ))}
          </div>
        )
      ) : (
        <div className="fixtures-empty">
          <Icon name="calendar" />
          <p>
            {paginated
              ? t("calendar.emptyPage")
              : f.season !== f.manifest.defaultSeason
                ? t("calendar.emptySeasonWeek")
                : compact && favoriteLeagueIds?.length
                  ? t("calendar.emptyScopedWeek")
                  : t("calendar.emptyFilteredWeek")}
          </p>
          {paginated && nextPageAvailable && (
            <p>{t("calendar.moreOnNextPage")}</p>
          )}
          {f.season !== f.manifest.defaultSeason ? (
            <Link prefetch={false}
              className="button button-secondary"
              href={f.href("/matchs/", {
                tab: "upcoming",
                season: f.manifest.defaultSeason,
                week: currentWeek.start,
                league: "",
                q: "",
              })}
            >
              {t("calendar.currentSeason")} <Icon name="arrow" />
            </Link>
          ) : (
            <Link prefetch={false}
              className="button button-secondary"
              href={calendarHref(shiftDay(week.start, 7))}
            >
              {t("calendar.nextWeek")} <Icon name="arrow" />
            </Link>
          )}
        </div>
      )}
      {!compact && !paginated && pageCount > 1 && (
        <Pager page={selectedPage} total={pageCount} onChange={setPage} />
      )}
    </section>
  );
}
