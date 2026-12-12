"use client";
/* The calendar as a thread of days (FAILURE_MODES § 88; piste A of https://claude.ai/artifact/Uw76VAiFvpWqZoUowgt52o,
 * chosen by hugo on 27 Nov 2026, 20 h 41 « POUR Calendrier va pour le A »): the title and the bar Saison ·
 * Compétition · search; the week's seven days in one strip, each with its number of matches; the chosen day's matches
 * on one 22 px card, by competition, results and matches to come together. The week is read by pages of 50
 * (services/calendar-week.js); choosing another day of it reads nothing. */
import "../calendar.css";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  useStaticHydration,
  useStaticQuery,
  useStaticRender,
} from "../hooks/useStaticRender.js";
import React, {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useFootball } from "../hooks/FootballContext.jsx";
import useFavourites from "../hooks/useFavourites.js";
import useFantasySquads from "../hooks/useFantasySquads.js";
import { FixtureFantasyBadges } from "./FantasyBadge.jsx";
import useLiveScores from "../hooks/useLiveScores.js";
import { recordPreselectionChange } from "../hooks/usePreselect.js";
import { liveTickState } from "../services/match-live.js";
import { liveForecast } from "../services/forecasts.js";
import { useResource } from "../services/resources.js";
import {
  competitionIndex,
  fixtureCompetition,
} from "../services/competition-identity.js";
import { orderedCompetitions } from "../services/competition-selector.js";
import { involvesFavourite } from "../services/preference-effects.js";
import { parisDay, shiftDay } from "../services/fixtures.js";
import { formatClock, useVisitorTimeZone } from "../i18n/formatters.js";
import {
  byDay,
  calendarPlace,
  coveredDay,
  dayInSentence,
  dayNumber,
  dayTitle,
  fixtureState,
  groupByCompetition,
  plural,
  PROVISIONAL_SPAN_MS,
  readWeek,
  seasonBounds,
  sharedRound,
  shortWeekday,
  weekFilters,
  weekTitle,
  DAY_PAGES,
} from "../services/calendar-week.js";
import Icon from "./Icon.jsx";
import { Media } from "./UI.jsx";
import MatchForecastBar from "./MatchForecastBar.jsx";
import SeasonSelect from "./SeasonSelect.jsx";
import { CompetitionPicker, EUROPE_SCOPE } from "./CompetitionPicker.jsx";
import { ResearchLists } from "./ResearchUI.jsx";
import { CalendarBodySkeleton } from "./CalendarSkeleton.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal, pluralKey } from "../i18n/engine.js";
import { localizeCountry } from "../i18n/countries.js";

const LIVE_LEAD_MS = 30 * 60_000;
const MAX_TIMEOUT_MS = 2_147_483_647;
function nextParisMidnightMs(now) {
  const cur = parisDay(now);
  let lo = now;
  let hi = now + 26 * 3_600_000;
  while (parisDay(hi) === cur) hi += 3_600_000;
  while (hi - lo > 1000) {
    const mid = Math.floor((lo + hi) / 2);
    if (parisDay(mid) === cur) lo = mid;
    else hi = mid;
  }
  return hi + 1000;
}
function useClock(active = true, wakeAt = null) {
  // A static page's HTML shows the days and the matches' states at the time it was made: hydrate with that
  // time, then take the real one at once (GH #439).
  const staticRender = useStaticRender();
  const serverTime = useStaticHydration() ? staticRender.renderedAt : null;
  const [now, setNow] = useState(() => serverTime ?? Date.now());
  const fromServer = useRef(serverTime != null);
  useEffect(() => {
    if (!fromServer.current) return;
    fromServer.current = false;
    setNow(Date.now());
  }, []);
  useEffect(() => {
    const update = () => setNow(Date.now());
    const timer = active ? window.setInterval(update, 30_000) : null;
    const delay =
      !active && wakeAt != null ? Math.max(0, wakeAt - Date.now()) : null;
    const wakeTimer =
      delay != null && delay <= MAX_TIMEOUT_MS
        ? window.setTimeout(update, delay)
        : null;
    document.addEventListener("visibilitychange", update);
    return () => {
      if (timer != null) window.clearInterval(timer);
      if (wakeTimer != null) window.clearTimeout(wakeTimer);
      document.removeEventListener("visibilitychange", update);
    };
  }, [active, wakeAt]);
  return now;
}

/** The search of the bar: a round button that opens into a pill with its field and a cross. */
function CalendarSearch() {
  const f = useFootball(),
    { t } = useI18n(),
    external = f.filters.query;
  const [open, setOpen] = useState(Boolean(external));
  const [value, setValue] = useState(external);
  const committed = useRef(external),
    timer = useRef(null),
    field = useRef(null);
  useEffect(() => {
    if (external === committed.current) return;
    committed.current = external;
    window.clearTimeout(timer.current);
    setValue(external);
    if (external) setOpen(true);
  }, [external]);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const commit = (text) => {
    window.clearTimeout(timer.current);
    if (text === committed.current) return;
    committed.current = text;
    f.setFilters((v) => ({ ...v, query: text }));
  };
  if (!open)
    return (
      <button
        type="button"
        className="home-settings-segment calendar-search"
        aria-label={t("calendar.searchAria")}
        onClick={() => {
          setOpen(true);
          requestAnimationFrame(() => field.current?.focus());
        }}
      >
        <Icon name="search" />
      </button>
    );
  return (
    <label className="home-settings-segment calendar-search is-open">
      <Icon name="search" />
      <input
        ref={field}
        type="search"
        aria-label={t("calendar.filterAria")}
        placeholder={t("calendar.searchPlaceholder")}
        autoComplete="off"
        spellCheck="false"
        maxLength={100}
        value={value}
        onChange={(event) => {
          const text = event.target.value;
          setValue(text);
          window.clearTimeout(timer.current);
          if (!text) commit(text);
          else timer.current = window.setTimeout(() => commit(text), 220);
        }}
        onKeyDown={(event) => {
          if (event.key === "Enter") commit(value);
          if (event.key === "Escape" && !value) setOpen(false);
        }}
        onBlur={() => {
          if (!value) setOpen(false);
        }}
      />
      <button
        type="button"
        className="calendar-search-clear"
        aria-label={t("calendar.clearSearch")}
        onMouseDown={(event) => event.preventDefault()}
        onClick={() => {
          setValue("");
          commit("");
          setOpen(false);
        }}
      >
        <Icon name="close" />
      </button>
    </label>
  );
}

/** Saison · Compétition · search, in one 40 px track (the archives' and the competition page's bar, § 82). */
function CalendarBar() {
  const f = useFootball();
  const { t } = useI18n();
  const competitions = useMemo(
    () => orderedCompetitions(f.allCompetitions || f.competitions),
    [f.allCompetitions, f.competitions],
  );
  return (
    <div
      className="home-settings calendar-bar"
      role="group"
      aria-label={t("calendar.settingsAria")}
    >
      <SeasonSelect
        bare
        controlId="season-filter"
        value={f.season}
        seasons={f.manifest.seasons.map((season) => season.id)}
        onChange={(season) => {
          if (season === f.season) return;
          f.changeSeason(season);
          // Another season opens on its own days, not on the day left in the address.
          const url = new URL(window.location.href);
          url.searchParams.delete("day");
          url.searchParams.delete("week");
          window.history.replaceState(
            null,
            "",
            url.pathname + url.search + url.hash,
          );
        }}
      />
      <CompetitionPicker
        bare
        controlId="league-filter"
        competitions={competitions}
        value={
          f.filters.league === "all" && f.focus === "europe"
            ? EUROPE_SCOPE
            : f.filters.league
        }
        topEurope
        onChange={(value) => {
          const preset = value === "all" || value === EUROPE_SCOPE;
          const focus = value === EUROPE_SCOPE ? "europe" : "all";
          const league = preset ? "all" : value;
          // A scope change can remount the view before its preselection effect observes the clear.
          recordPreselectionChange("matches", league);
          if (
            preset
              ? f.focus !== focus
              : !f.competitions.some((competition) => competition.id === value)
          )
            f.changeFocus(focus);
          f.setFilters((v) => ({ ...v, league, leagues: [], match: "all" }));
        }}
      />
      <CalendarSearch />
    </div>
  );
}

const OFF_KEYS = {
  postponed: "calendar.postponed",
  canceled: "calendar.canceled",
  abandoned: "calendar.abandoned",
  suspended: "calendar.suspended",
};
function Row({ entry, now, day, deferImages, favourite, liveData = null, fantasyBadges = null, fantasyPlayerIds = null }) {
  const f = useFootball(),
    { t, locale } = useI18n(),
    timeZone = useVisitorTimeZone(),
    { fixture, kickoff } = entry,
    state = fixtureState(fixture, kickoff, now);
  const home = fixture.home_team || {},
    away = fixture.away_team || {};
  const hour =
    kickoff === null
      ? t("calendar.tbd")
      : formatClock(kickoff, locale, timeZone);
  // GH #409 (BH-01): past KO + 4.5h (`state === "stale"`), retain finished/abandoned provisional results from /live/scores.
  const provisionalPast =
    state === "stale" &&
    Boolean(
      liveData &&
      (liveData.status === "finished" || liveData.status === "abandoned"),
    );
  // GH #409 (Fable #3): never demote a match that core already marks in_play back to upcoming.
  const liveScheduled =
    state === "live" &&
    fixture.status !== "in_play" &&
    liveData?.status === "scheduled";
  const liveForSuspended =
    state === "suspended" &&
    Boolean(liveData && liveData.status !== "scheduled");
  const tick =
    (state === "live" && !liveScheduled) || provisionalPast || liveForSuspended
      ? liveTickState(liveData, { isLive: true, kickoffText: hour, t, now })
      : null;
  const liveOver = Boolean(tick?.isOver);
  const liveAbandoned =
    (state === "live" || provisionalPast || liveForSuspended) &&
    tick?.tone === "over" &&
    !liveOver;
  const sh = liveOver && tick.scores ? tick.scores[0] : fixture.score_home,
    sa = liveOver && tick.scores ? tick.scores[1] : fixture.score_away,
    ph = tick?.penalties ? tick.penalties[0] : fixture.score_penalty_home,
    pa = tick?.penalties ? tick.penalties[1] : fixture.score_penalty_away;
  const scored =
    (state === "over" || liveOver) &&
    Number.isFinite(sh) &&
    Number.isFinite(sa);
  const coreSuspendedScored =
    state === "suspended" &&
    !tick &&
    Number.isFinite(fixture.score_home) &&
    Number.isFinite(fixture.score_away);
  const livePenalties = Boolean(
    tick?.penalties && tick?.scores && tick.scores[0] === tick.scores[1],
  );
  const penalties =
    (scored && sh === sa && Number.isFinite(ph) && Number.isFinite(pa)) ||
    livePenalties;
  const winner = !scored
    ? null
    : sh !== sa
      ? sh > sa
        ? "home"
        : "away"
      : penalties && ph !== pa
        ? ph > pa
          ? "home"
          : "away"
        : null;
  const team = (side, info) => (
    <span
      className={`calendar-team is-${side}${winner === side ? " is-win" : ""}${scored && winner && winner !== side ? " is-lost" : ""}`}
    >
      <span className="calendar-team-name">
        {info.name || t("calendar.teamTbd")}
      </span>
      <Media
        defer={deferImages}
        name={info.name || t("calendar.team")}
        url={info.image_url || info.imageUrl}
        className="crest calendar-crest"
      />
    </span>
  );
  const penText = penalties
    ? t("calendar.penalties", { home: ph, away: pa })
    : undefined;
  const rowState = liveOver
    ? "over"
    : liveAbandoned
      ? "off"
      : liveForSuspended
        ? "live"
        : liveScheduled
          ? "upcoming"
          : state;
  const computedLiveForecast =
    rowState === "live"
      ? liveForecast(
          fixture.forecast,
          fixture.rates,
          liveData,
          f.manifest?.inplayModel,
          { now },
        )
      : null;
  // On Calendar live rows, render the probability bar ONLY when truly live-updated (never static pre-match shares beside a live score).
  const rowForecast =
    rowState === "live"
      ? computedLiveForecast?.isLive
        ? computedLiveForecast
        : null
      : rowState === "upcoming"
        ? fixture.forecast
        : null;
  return (
    <Link
      className={`calendar-row${favourite ? " is-favourite" : ""}`}
      data-state={rowState}
      data-live-tone={rowState === "live" ? tick?.tone || undefined : undefined}
      data-fixture-id={fixture.id}
      prefetch={false}
      href={f.href("/matchs/", {
        id: fixture.id,
        competition: fixture.league?.id || "",
        sourceSeason: fixture.season || "",
        from: "calendar",
        day,
      })}
    >
      {team("home", home)}
      {rowState === "live" ? (
        <strong
          className="calendar-mid"
          data-state="live"
          data-tone={tick?.tone || "live"}
        >
          {tick?.showDot && <i aria-hidden="true" />}
          {tick?.scores ? (
            <>
              <span className="calendar-live-score">{`${tick.scores[0]} – ${tick.scores[1]}`}</span>
              <span className="calendar-live-clock">{tick.clock}</span>
            </>
          ) : (
            tick?.clock || t("common.live")
          )}
        </strong>
      ) : scored ? (
        <strong className="calendar-mid" data-state="over" title={penText}>
          {`${sh} – ${sa}`}
        </strong>
      ) : rowState === "suspended" ? (
        <strong className="calendar-mid" data-state="off">
          {coreSuspendedScored
            ? `${fixture.score_home} – ${fixture.score_away}`
            : t("calendar.suspended")}
        </strong>
      ) : rowState === "off" ? (
        <strong className="calendar-mid" data-state="off">
          {liveAbandoned
            ? tick.clock
            : OFF_KEYS[fixture.status]
              ? t(OFF_KEYS[fixture.status])
              : ""}
        </strong>
      ) : (
        <strong className="calendar-mid" data-state={rowState}>
          {kickoff === null ? (
            hour
          ) : (
            <time dateTime={new Date(kickoff).toISOString()}>{hour}</time>
          )}
        </strong>
      )}
      {team("away", away)}
      {penalties ? (
        <small className="calendar-note">{penText}</small>
      ) : coreSuspendedScored ? (
        <small className="calendar-note">{t("calendar.suspended")}</small>
      ) : null}
      {(rowState === "upcoming" || rowState === "live") && rowForecast && (
        <MatchForecastBar
          home={home.name}
          away={away.name}
          forecast={rowForecast}
        />
      )}
      <FixtureFantasyBadges badges={fantasyBadges} liveData={liveData} playerIds={fantasyPlayerIds} />
    </Link>
  );
}

/* The competitions folded on a phone (GH #436, mock-up docs/maquettes/mobile-matchs-avant-apres.png, variant A,
 * validated 6 Dec 2026): a tap on a group's head folds it, and it stays folded for the tab's session, from day to
 * day. Wider screens ignore it (calendar.css). */
const FOLDED_KEY = "vega:calendar-folded";
const NONE_FOLDED = new Set();
const foldListeners = new Set();
let folded = null;
function readFolded() {
  if (folded) return folded;
  let ids = [];
  try {
    ids = JSON.parse(window.sessionStorage.getItem(FOLDED_KEY) || "[]");
  } catch {
    ids = [];
  }
  folded = new Set(
    Array.isArray(ids) ? ids.filter((id) => typeof id === "string") : [],
  );
  return folded;
}
function subscribeFolded(listener) {
  foldListeners.add(listener);
  return () => foldListeners.delete(listener);
}
function toggleFolded(id) {
  const next = new Set(readFolded());
  if (next.has(id)) next.delete(id);
  else next.add(id);
  folded = next;
  try {
    window.sessionStorage.setItem(FOLDED_KEY, JSON.stringify([...next]));
  } catch {
    // Private mode: folded for this page only.
  }
  foldListeners.forEach((listener) => listener());
}

function DayCard({ entries, now, day, liveScores = null, isEntryLive = null }) {
  const f = useFootball(),
    { lang, t } = useI18n(),
    favouriteClubs = useFavourites().clubs;
  const foldedIds = useSyncExternalStore(
    subscribeFolded,
    readFolded,
    () => NONE_FOLDED,
  );
  const uid = useId();
  const index = useMemo(
    () => competitionIndex(f.competitions, f.data?.competitions, f.catalog),
    [f.competitions, f.data?.competitions, f.catalog],
  );
  const fantasy = useFantasySquads();
  const followed = useMemo(
    () => new Set(f.preferences?.favoriteLeagueIds || []),
    [f.preferences?.favoriteLeagueIds],
  );
  const favourite = (fixture) => involvesFavourite(fixture, favouriteClubs);
  const groups = useMemo(
    () =>
      groupByCompetition(entries, {
        followed,
        favourite: (fixture) => involvesFavourite(fixture, favouriteClubs),
        hasLive: isEntryLive || undefined,
        name: (id) => index.get(id)?.name || id,
      }),
    [entries, followed, favouriteClubs, isEntryLive, index],
  );
  let firstRow = 0;
  const roundOrdinal = (r) =>
    ["en", "es", "nl"].includes(lang) ? r : formatOrdinal(Number(r), lang);
  return (
    <section
      className="calendar-card"
      aria-label={t("calendar.matchesOfDayAria", {
        day: dayInSentence(day, lang),
      })}
    >
      {groups.map(({ id, entries: list }, position) => {
        const start = firstRow;
        firstRow += list.length;
        const competition = fixtureCompetition(list[0].fixture, index),
          round = sharedRound(list),
          isFolded = foldedIds.has(id),
          rowsId = `${uid}-rows-${position}`;
        return (
          <div
            className="calendar-group"
            key={id}
            data-league={id}
            data-folded={isFolded ? "" : undefined}
            aria-label={competition.name}
          >
            <header className="calendar-group-head">
              <Media
                name={competition.name}
                url={competition.imageUrl}
                defer={start >= 10}
                className="crest calendar-group-logo"
              />
              <span className="calendar-group-name">{competition.name}</span>
              <span className="calendar-group-count" aria-hidden="true">
                {list.length}
              </span>
              <span className="calendar-group-meta">
                {localizeCountry(competition.country, lang)}
                {round && (
                  <>
                    {competition.country ? " · " : ""}
                    {lang === "fr" ? (
                      round === "1" ? (
                        <>
                          1<sup>re</sup> journée
                        </>
                      ) : (
                        <>
                          {round}
                          <sup>e</sup> journée
                        </>
                      )
                    ) : (
                      t("calendar.roundLabel", { ordinal: roundOrdinal(round) })
                    )}
                  </>
                )}
              </span>
              {/* Phone only: the head folds the group, its chevron opens the competition. */}
              <button
                type="button"
                className="calendar-group-fold"
                aria-expanded={!isFolded}
                aria-controls={rowsId}
                aria-label={`${competition.name}, ${t(pluralKey("common.match", list.length), { count: list.length })}`}
                onClick={() => toggleFolded(id)}
              >
                <Icon name="chevron" />
              </button>
              {competition.id && (
                <Link
                  prefetch={false}
                  className="calendar-group-open"
                  href={f.href("/competitions/", { id: competition.id })}
                  aria-label={t("calendar.openCompetition", {
                    name: competition.name,
                  })}
                >
                  <Icon name="right" />
                </Link>
              )}
            </header>
            <div className="calendar-rows" id={rowsId}>
              {list.map((entry, index) => (
                <Row
                  deferImages={start + index >= 10}
                  key={entry.fixture.id}
                  entry={entry}
                  now={now}
                  day={day}
                  favourite={favourite(entry.fixture)}
                  liveData={liveScores?.[entry.fixture.id] || null}
                  fantasyBadges={fantasy.badgesForFixture(
                    entry.fixture.home_team?.id,
                    entry.fixture.away_team?.id,
                  )}
                  fantasyPlayerIds={fantasy.playerIds}
                />
              ))}
            </div>
          </div>
        );
      })}
    </section>
  );
}

const Empty = ({ text, children }) => (
  <div className="calendar-empty">
    <p>{text}</p>
    {children}
  </div>
);

export default function CalendarPage({ saved = false }) {
  const f = useFootball(),
    { lang, t } = useI18n(),
    // The static page's HTML had no query: none while it hydrates, then the real one (GH #439).
    search = useStaticQuery(useSearchParams());
  const [clockActive, setClockActive] = useState(false);
  const [clockWakeAt, setClockWakeAt] = useState(null);
  const now = useClock(clockActive, clockWakeAt),
    today = parisDay(now);
  const todayLabel = t("common.today");
  const matchCount = (n) => t(pluralKey("common.match", n), { count: n });
  const bounds = useMemo(
    () => seasonBounds(f.manifest, f.season),
    [f.manifest, f.season],
  );
  const place = calendarPlace({
    day: search.get("day"),
    week: search.get("week"),
    today,
    bounds,
  });
  const { week } = place;
  const publication =
    f.manifest.publicationVersion || f.manifest.scouting?.sourceDigest || "";
  const scope = {
    manifest: f.manifest,
    season: f.season,
    focus: f.focus,
    league: f.filters.league,
    query: f.filters.query,
  };
  const filters = weekFilters({ ...scope, range: week });
  const listKey = JSON.stringify(filters);
  const [attempt, setAttempt] = useState(0);
  const resource = useResource(
    `calendar-week:${publication}:${listKey}:${attempt}`,
    ({ signal } = {}) => readWeek(filters, { signal }),
    !saved,
  );
  // The week shown stays while the same week is read again (a new publication, « Actualiser »): no flash.
  const shown = useRef(null);
  const fresh =
    resource.value && !resource.value.publicationUnsettled
      ? resource.value
      : null;
  useEffect(() => {
    if (fresh) shown.current = { key: listKey, value: fresh };
  }, [fresh, listKey]);
  const kept = shown.current?.key === listKey ? shown.current.value : null;
  const read = fresh || kept;
  const unsettled = Boolean(resource.value?.publicationUnsettled);
  const days = useMemo(
    () => (read ? byDay(read.matches, week) : null),
    [read, week.start],
  );
  const weekDays = useMemo(
    () => Array.from({ length: 7 }, (_, i) => shiftDay(week.start, i)),
    [week.start],
  );
  // The week's first day with matches when the address names none of it (a former `week=`, another season).
  const day =
    place.day && !place.pick
      ? place.day
      : days
        ? weekDays.find((d) => days.get(d)?.length) ||
          (place.day && weekDays.includes(place.day) ? place.day : week.start)
        : null;
  // Selected-day fast path: read the selected day in 1 RTT in parallel with the full week so
  // DayCard paints immediately while 7-day strip counts hydrate asynchronously. Also covers
  // a week truncated before the selected day.
  const needsSelectedDay =
    !saved &&
    Boolean(day) &&
    ((!read && Boolean(place.day && !place.pick)) ||
      (Boolean(read) && !coveredDay(day, read)));
  const dayFilters = needsSelectedDay
    ? weekFilters({ ...scope, range: { start: day, end: day } })
    : null;
  const dayResource = useResource(
    `calendar-day:${publication}:${JSON.stringify(dayFilters)}:${attempt}`,
    ({ signal } = {}) => readWeek(dayFilters, { signal, pages: DAY_PAGES }),
    Boolean(dayFilters),
  );
  const dayRead = dayFilters ? dayResource.value : null;
  const dayError =
    dayFilters &&
    dayResource.error &&
    !dayRead &&
    (!read || !coveredDay(day, read))
      ? dayResource.error
      : null;
  const dayUnsettled = Boolean(
    dayRead?.publicationUnsettled && (!read || !coveredDay(day, read)),
  );
  // The day itself longer than its pages: what was read is shown, said to be cut (never as the whole day).
  const dayCut = Boolean(
    dayRead && !dayRead.publicationUnsettled && !dayRead.complete,
  );
  const entries = useMemo(() => {
    if (read && day && coveredDay(day, read) && days)
      return days.get(day) || [];
    if (dayFilters && dayRead && !dayRead.publicationUnsettled && day) {
      return byDay(dayRead.matches, { start: day, end: day }).get(day) || [];
    }
    return null;
  }, [read, day, days, dayFilters, dayRead]);
  // Cover the whole visible week so unselected day live dots receive both clock ticks and live-score status updates (e.g. finished).
  const weekEntries = useMemo(() => {
    if (!days) return entries || [];
    const list = [];
    for (const d of weekDays) {
      if (coveredDay(d, read)) {
        const dayRows = days.get(d);
        if (dayRows?.length) list.push(...dayRows);
      } else if (d === day && entries?.length) {
        list.push(...entries);
      }
    }
    return list;
  }, [days, weekDays, read, day, entries]);
  const liveCandidateIds = useMemo(
    () =>
      weekEntries
        .filter((e) => {
          const st = fixtureState(e.fixture, e.kickoff, now);
          if (
            st === "live" ||
            st === "suspended" ||
            e.fixture.status === "in_play"
          )
            return true;
          return (
            st === "stale" &&
            e.kickoff != null &&
            now - e.kickoff <= PROVISIONAL_SPAN_MS
          );
        })
        .map((e) => e.fixture.id),
    [weekEntries, now],
  );
  // Not while a static page hydrates: that render still draws the served day, whose live work would be
  // started for nothing when the address asks for another one (GH #439).
  const staticHydration = useStaticHydration();
  const liveScores = useLiveScores(
    liveCandidateIds,
    !staticHydration && !saved && liveCandidateIds.length > 0,
  );
  const { hasLiveWindow, nextWakeAt } = useMemo(() => {
    let earliestWake = nextParisMidnightMs(now);
    if (!weekEntries.length)
      return { hasLiveWindow: false, nextWakeAt: earliestWake };
    for (const entry of weekEntries) {
      const state = fixtureState(entry.fixture, entry.kickoff, now);
      if (state === "live") return { hasLiveWindow: true, nextWakeAt: null };
      if (state === "suspended") {
        const ld = liveScores[entry.fixture.id];
        if (
          ld &&
          ld.status !== "scheduled" &&
          ld.status !== "finished" &&
          ld.status !== "abandoned"
        ) {
          return { hasLiveWindow: true, nextWakeAt: null };
        }
      }
      if (state === "upcoming" && entry.kickoff != null) {
        if (entry.kickoff - now <= LIVE_LEAD_MS) {
          return { hasLiveWindow: true, nextWakeAt: null };
        }
        const wake = entry.kickoff - LIVE_LEAD_MS;
        if (wake < earliestWake) earliestWake = wake;
      }
    }
    return { hasLiveWindow: false, nextWakeAt: earliestWake };
  }, [weekEntries, now, liveScores]);
  useEffect(() => {
    setClockActive(hasLiveWindow);
    setClockWakeAt(nextWakeAt);
  }, [hasLiveWindow, nextWakeAt]);
  const [liveOnly, setLiveOnly] = useState(false);
  useEffect(() => {
    setLiveOnly(false);
  }, [day]);
  const isEntryLive = useMemo(
    () => (entry) => {
      const st = fixtureState(entry.fixture, entry.kickoff, now);
      const ld = liveScores[entry.fixture.id];
      if (st === "suspended") {
        return Boolean(
          ld &&
          ld.status !== "scheduled" &&
          ld.status !== "finished" &&
          ld.status !== "abandoned",
        );
      }
      if (st !== "live") return false;
      if (ld?.status === "finished" || ld?.status === "abandoned") return false;
      return entry.fixture.status === "in_play" || ld?.status !== "scheduled";
    },
    [now, liveScores],
  );
  // The day's matches in play: the day head's pill (wide screens) and the filters (phone) read them.
  const liveEntries = useMemo(
    () => (entries || []).filter(isEntryLive),
    [entries, isEntryLive],
  );
  const live = liveEntries.length;
  const activeLiveOnly = liveOnly && live > 0;
  const again = () => {
    setAttempt((n) => n + 1);
    void Promise.resolve(f.refreshManifest?.()).catch(() => {});
  };
  const currentWeek =
    bounds && (today < bounds.start || today > bounds.end)
      ? null
      : week.start <= today && today <= week.end;
  const href = (params) => f.href("/matchs/", params);
  const dayHref = (d) => href({ day: d });

  let body;
  if (saved)
    body = (
      <div className="calendar-saved-list">
        <ResearchLists kind="matches" />
      </div>
    );
  else if (resource.error && !read)
    body = (
      <div role="alert" className="notice notice-warning calendar-error">
        {resource.error}{" "}
        <button className="button button-secondary" onClick={resource.retry}>
          {t("errors.retry")}
        </button>
      </div>
    );
  else if (dayError)
    body = (
      <div role="alert" className="notice notice-warning calendar-error">
        {dayError}{" "}
        <button className="button button-secondary" onClick={dayResource.retry}>
          {t("errors.retry")}
        </button>
      </div>
    );
  else if ((!read && unsettled) || dayUnsettled)
    body = (
      <p role="status" className="calendar-notice">
        {t("calendar.weekUpdating")}{" "}
        <button type="button" className="calendar-pill" onClick={again}>
          {t("ui.refresh")}
        </button>
      </p>
    );
  else if (!day || entries === null) body = <CalendarBodySkeleton />;
  else if (!entries.length && !dayCut) {
    const later = days
        ? weekDays.find((d) => d > day && days.get(d)?.length)
        : null,
      earlier = days
        ? [...weekDays].reverse().find((d) => d < day && days.get(d)?.length)
        : null,
      target = later || earlier,
      // A week cut before its end is never declared empty: its days not read stay in the strip.
      weekEmpty = Boolean(read) && !target && read.complete;
    body = (
      <Empty
        text={
          weekEmpty
            ? t("calendar.noMatchesWeek")
            : t("calendar.noMatchesDay", { day: dayInSentence(day, lang) })
        }
      >
        {target ? (
          <Link
            prefetch={false}
            className="calendar-pill is-filled"
            href={dayHref(target)}
            scroll={false}
          >
            {dayTitle(target, today, lang, todayLabel)}
            <Icon name="right" />
          </Link>
        ) : weekEmpty ? (
          <Link
            prefetch={false}
            className="calendar-pill is-filled"
            href={href({
              week: shiftDay(
                week.start,
                bounds && week.start >= bounds.end ? -7 : 7,
              ),
            })}
            scroll={false}
          >
            {bounds && week.start >= bounds.end
              ? t("calendar.prevWeek")
              : t("calendar.nextWeek")}
            <Icon name="right" />
          </Link>
        ) : null}
      </Empty>
    );
  } else {
    const over = entries.filter((e) => {
      const st = fixtureState(e.fixture, e.kickoff, now);
      return (
        st === "over" ||
        ((st === "live" || st === "stale" || st === "suspended") &&
          liveScores[e.fixture.id]?.status === "finished")
      );
    }).length;
    const displayedEntries = activeLiveOnly ? liveEntries : entries;
    body = (
      <>
        <div className="calendar-day-head">
          <h2>{dayTitle(day, today, lang, todayLabel)}</h2>
          <span className="calendar-day-summary">
            {dayCut
              ? entries.length
                ? t("calendar.atLeastMatches", {
                    matches: matchCount(entries.length),
                  })
                : t("calendar.incompleteList")
              : matchCount(entries.length)}
            {live ? ` · ${t("calendar.liveCount", { count: live })}` : ""}
            {over && over < entries.length
              ? ` · ${t(pluralKey("calendar.finishedCount", over), { count: over })}`
              : ""}
            {` · ${t("calendar.parisTime")}`}
          </span>
          {live > 0 && (
            <button
              type="button"
              className={`calendar-pill calendar-live-filter${activeLiveOnly ? " is-filled" : ""}`}
              aria-pressed={activeLiveOnly}
              data-live-filter=""
              onClick={() => setLiveOnly((v) => !v)}
            >
              <i aria-hidden="true" />
              {`${t("common.live")} (${live})`}
            </button>
          )}
        </div>
        {unsettled && (
          <p role="status" className="calendar-notice">
            {t("calendar.weekUpdating")}{" "}
            <button type="button" className="calendar-pill" onClick={again}>
              {t("ui.refresh")}
            </button>
          </p>
        )}
        {dayCut && (
          <p role="status" className="calendar-notice">
            {t("calendar.tooManyMatches")}
          </p>
        )}
        {displayedEntries.length > 0 && (
          <DayCard
            entries={displayedEntries}
            now={now}
            day={day}
            liveScores={liveScores}
            isEntryLive={isEntryLive}
          />
        )}
      </>
    );
  }

  return (
    <div className="calendar" aria-busy={resource.loading || undefined}>
      <header className="calendar-head">
        {/* On a phone the page is the Matchs tab: its title is the tab's name, drawn by calendar.css from
            data-phone-title (the page's text stays « Calendrier ») and read by the top bar. */}
        <h1 className="page-title" data-phone-title={t("nav.matches")}>
          <span className="calendar-title">{t("nav.calendar")}</span>
        </h1>
        <CalendarBar />
      </header>
      <div className="calendar-nav">
        <div
          className="calendar-strip"
          role="group"
          aria-label={t("calendar.weekOfAria", { week: weekTitle(week, lang) })}
        >
          <Link
            prefetch={false}
            className="calendar-arrow"
            aria-label={t("calendar.prevWeek")}
            href={href({ week: shiftDay(week.start, -7) })}
            scroll={false}
          >
            <Icon name="left" />
          </Link>
          <div className="calendar-days">
            {weekDays.map((d) => {
              const dayFallbackKnown =
                d === day &&
                Boolean(
                  dayRead &&
                  !dayRead.publicationUnsettled &&
                  dayRead.complete &&
                  Array.isArray(entries),
                );
              const known =
                (Boolean(days) && coveredDay(d, read)) || dayFallbackKnown;
              const dayList =
                Boolean(days) && coveredDay(d, read)
                  ? days.get(d) || []
                  : dayFallbackKnown
                    ? entries
                    : [];
              const n = dayList.length;
              const hasLive = d === day ? live > 0 : dayList.some(isEntryLive);
              const count = !known ? "" : n ? matchCount(n) : "—";
              return (
                <Link
                  prefetch={false}
                  key={d}
                  className={`calendar-day${d === today ? " is-today" : ""}${known && !n ? " is-empty" : ""}${hasLive ? " has-live" : ""}`}
                  aria-current={!saved && d === day ? "date" : undefined}
                  aria-label={`${dayTitle(d, today, lang, todayLabel)}${count && count !== "—" ? `, ${count}` : ""}${hasLive ? `, ${t("common.live")}` : ""}`}
                  href={dayHref(d)}
                  scroll={false}
                >
                  <span className="calendar-day-name">
                    {d === today ? todayLabel : shortWeekday(d, lang)}
                  </span>
                  <span className="calendar-day-number">{dayNumber(d)}</span>
                  {hasLive && (
                    <span className="calendar-day-live" aria-hidden="true" />
                  )}
                  <span
                    className="calendar-day-count"
                    data-short={known ? (n ? String(n) : "—") : ""}
                  >
                    {count ||
                      (days ? (
                        ""
                      ) : (
                        <span
                          className="skeleton-line calendar-day-count-skeleton"
                          aria-hidden="true"
                        />
                      ))}
                  </span>
                </Link>
              );
            })}
          </div>
          <Link
            prefetch={false}
            className="calendar-arrow"
            aria-label={t("calendar.nextWeek")}
            href={href({ week: shiftDay(week.start, 7) })}
            scroll={false}
          >
            <Icon name="right" />
          </Link>
        </div>
        <div className="calendar-side">
          <span className="calendar-week">{weekTitle(week, lang)}</span>
          {/* Tous · En direct are the phone's (the day head keeps its live pill on wider screens); the group
              draws no box of its own there (calendar.css). */}
          <div
            className="calendar-filters"
            role="group"
            aria-label={t("calendar.filtersAria")}
          >
            {saved ? (
              <Link
                prefetch={false}
                className="calendar-pill calendar-filter"
                href={dayHref(day || week.start)}
                scroll={false}
              >
                {t("calendar.allMatches")}
              </Link>
            ) : (
              <button
                type="button"
                className={`calendar-pill calendar-filter${activeLiveOnly ? "" : " is-filled"}`}
                aria-pressed={!activeLiveOnly}
                onClick={() => setLiveOnly(false)}
              >
                {t("calendar.allMatches")}
              </button>
            )}
            <button
              type="button"
              className={`calendar-pill calendar-filter calendar-live-chip${activeLiveOnly ? " is-filled" : ""}`}
              aria-pressed={activeLiveOnly}
              disabled={saved || !live}
              onClick={() => setLiveOnly((v) => !v)}
            >
              <i aria-hidden="true" />
              {live ? `${t("common.live")} (${live})` : t("common.live")}
            </button>
            {currentWeek === false && (
              <Link
                prefetch={false}
                className="calendar-pill"
                href={href({})}
                scroll={false}
              >
                {todayLabel}
              </Link>
            )}
            <Link
              prefetch={false}
              className={`calendar-pill calendar-saved${saved ? " is-filled" : ""}`}
              aria-current={saved ? "page" : undefined}
              href={
                saved
                  ? dayHref(day || week.start)
                  : href({ tab: "saved", day: day || "" })
              }
              scroll={false}
            >
              {t("calendar.myMatches")}
            </Link>
          </div>
        </div>
      </div>
      {body}
    </div>
  );
}
