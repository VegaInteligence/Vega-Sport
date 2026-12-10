"use client";
/* The match page's head (FAILURE_MODES § 63.6, direction C « Le fil des matchs » chosen by hugo): the way back, the
 * competition's button (its round picker, every round's matches with a club search over the whole season), the
 * page's actions, then the thread of matches: the previous and next matches in kick-off order (into the
 * neighbouring round at either end) around a strip of the six before and six after. Without the season's list the
 * button is plain text and there is no thread. */
import React, {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useFootballData } from "../hooks/FootballContext.jsx";
import useLiveScores from "../hooks/useLiveScores.js";
import { useResource } from "../services/resources.js";
import {
  isLiveWindow,
  isProvisionalFallbackWindow,
} from "../services/live-client.js";
import { liveTickState } from "../services/match-live.js";
import { liveForecast } from "../services/forecasts.js";
import {
  PUBLICATION_UNAVAILABLE,
  isExplicitPublication,
} from "../services/publication-change.js";
import {
  loadMatchNav,
  navPosition,
  navRounds,
  navSearch,
  recoverMatchNavUnpinned,
} from "../services/match-nav.js";
import { number } from "../services/format.js";
import { ClubCrest, Modal } from "./UI.jsx";
import Icon from "./Icon.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import {
  formatClock,
  formatLocalizedDate,
  useVisitorTimeZone,
} from "../i18n/formatters.js";
import { localizeRoundLabel } from "../i18n/details-client.js";
import s from "./MatchNav.module.css";

const instant = (m) => {
  const value = Date.parse(m.timeUtc || m.date || "");
  return Number.isFinite(value) ? new Date(value) : null;
};
const finished = (m) =>
  ["finished", "abandoned", "awarded", "canceled", "postponed"].includes(
    m.status,
  );
const played = (m) =>
  m.status !== "not_started" && m.home.score != null && m.away.score != null;
/** « 2 – 1 », or the kick-off time of a match to come. */
const result = (m, locale, timeZone = "Europe/Paris") =>
  played(m)
    ? `${number(m.home.score)} – ${number(m.away.score)}`
    : instant(m) && m.timeUtc
      ? formatClock(instant(m), locale, timeZone)
      : "–";
const day = (m, locale, timeZone = "Europe/Paris") =>
  instant(m)
    ? formatLocalizedDate(instant(m), locale, {
        day: "numeric",
        month: "short",
        timeZone,
      })
    : "";
const shortWeek = (group, locale) =>
  formatLocalizedDate(`${group.name}T12:00:00Z`, locale, {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  });
const short = (group, td, locale) =>
  /^\d+$/.test(group.name)
    ? group.name
    : group.weekly
      ? shortWeek(group, locale)
      : localizeRoundLabel(group.label, td, locale);
const describe = (m, td, locale, timeZone = "Europe/Paris") =>
  `${m.home.name} ${played(m) ? `${m.home.score}–${m.away.score}` : td("match.vsWord")} ${m.away.name}${played(m) ? "" : `, ${day(m, locale, timeZone)} ${result(m, locale, timeZone)}`}`;

function useMatchHref(league, season) {
  const f = useFootballData();
  const view = useSearchParams().get("view");
  return (m, { isLive = false } = {}) =>
    f.href("/matchs/", {
      tab: m.status === "not_started" && !isLive ? "upcoming" : "results",
      id: m.id,
      competition: league,
      sourceSeason: season,
      ...(view ? { view } : {}),
    });
}

function Step({ match, href, direction }) {
  const { td, locale } = useI18n();
  const previous = direction === "previous";
  if (!match)
    return (
      <span className={`${s.step} ${s.stepOff}`} aria-hidden="true">
        <Icon name={previous ? "back" : "arrow"} />
      </span>
    );
  const label = `${previous ? td("match.prevMatch") : td("match.nextMatch")} : ${describe(match, td, locale)}`;
  return (
    <Link
      className={s.step}
      href={href(match)}
      aria-label={label}
      title={label}
      prefetch={false}
    >
      <Icon name={previous ? "back" : "arrow"} />
    </Link>
  );
}

/** A round's short name on a tile: « J14 » for a numbered round, omitted for weekly groups (the tile already shows the match date), else its label. */
const roundTag = (group, t, td, locale) =>
  /^\d+$/.test(group.name)
    ? t("common.matchdayShort", { day: group.name })
    : group.weekly
      ? ""
      : localizeRoundLabel(group.label, td, locale);

const OFF_STATUS_KEYS = {
  postponed: "calendar.postponed",
  canceled: "calendar.canceled",
  abandoned: "calendar.abandoned",
  suspended: "calendar.suspended",
};
const offStatusLabel = (match, t) =>
  OFF_STATUS_KEYS[match?.status] ? t(OFF_STATUS_KEYS[match.status]) : null;

/** Whole-percentage home / draw / away shares summing to 100 (largest remainder, matching HomeTicker). */
function tileOdds(forecast) {
  if (!forecast || typeof forecast !== "object") return null;
  const parts = [forecast.home, forecast.draw, forecast.away];
  if (!parts.every((v) => typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= 1)) return null;
  const total = parts[0] + parts[1] + parts[2];
  if (total <= 0.98 || total >= 1.02) return null;
  const exact = parts.map((v) => (v / total) * 100);
  const whole = exact.map(Math.floor);
  let left = 100 - (whole[0] + whole[1] + whole[2]);
  for (const i of [0, 1, 2].sort((a, b) => exact[b] - whole[b] - (exact[a] - whole[a]) || a - b)) {
    if (left-- > 0) whole[i] += 1;
  }
  return { home: whole[0], draw: whole[1], away: whole[2] };
}

function Tile({
  match,
  group,
  current,
  href,
  liveData = null,
  now = null,
  inplayModel = null,
}) {
  const { t, td, locale } = useI18n();
  const isFinished = finished(match);
  const coreScore = played(match);
  const inWindow = now != null ? isLiveWindow(match, now) : true;
  // P2-15 + GH #409 (BH-01/BH-03): only badge live when feed has moved past "scheduled", or core is in_play
  // INSIDE the live window (never paint a permanent red live dot on stuck core in_play past 4.5 h without feed).
  const hasFeedLive = Boolean(liveData && liveData.status !== "scheduled");
  const hasProvisionalTerminal = Boolean(
    liveData &&
    (liveData.status === "finished" || liveData.status === "abandoned"),
  );
  // Outside the 4.5 h window, retain terminal provisional entries or the active match's authoritative currentLive,
  // never letting a stale nonterminal batch entry revive a neighbour tile past cutoff (Astra #3).
  const showLive =
    !isFinished &&
    (inWindow
      ? hasFeedLive || match.status === "in_play"
      : hasProvisionalTerminal || (current && hasFeedLive));
  const offLabel =
    (!coreScore || match.status === "suspended") && !showLive
      ? offStatusLabel(match, t)
      : null;
  const tick = showLive
    ? liveTickState(liveData, { isLive: true, kickoffText: "", t, now })
    : null;
  const hasLiveScore = Boolean(tick?.scores);
  const showScore = coreScore || hasLiveScore;
  const hx = Number.isFinite(match.home?.xg) ? match.home.xg : null;
  const ax = Number.isFinite(match.away?.xg) ? match.away.xg : null;
  const showXg =
    coreScore && !showLive && hx != null && ax != null && hx + ax > 0;
  const computedLiveForecast =
    showLive && tick?.tone !== "over"
      ? liveForecast(match.forecast, match.rates, liveData, inplayModel, { now })
      : null;
  const activeForecast = isFinished
    ? null
    : showLive
      ? tick?.tone === "over"
        ? null
        : inplayModel && showScore
          ? computedLiveForecast?.isLive
            ? computedLiveForecast
            : null
          : computedLiveForecast
      : coreScore || offLabel
        ? null
        : match.forecast || null;
  const odds = activeForecast ? tileOdds(activeForecast) : null;
  const isLiveOdds = Boolean(activeForecast?.isLive);
  const oddsAriaSuffix = odds
    ? `, ${t(isLiveOdds ? "home.liveForecastAria" : "home.preMatchForecastAria", {
        home: match.home.name,
        homePct: odds.home,
        drawPct: odds.draw,
        away: match.away.name,
        awayPct: odds.away,
      })}`
    : "";
  const sideScore = (side, idx) =>
    hasLiveScore ? tick.scores[idx] : coreScore ? side.score : null;
  const penSuffix = tick?.penalties
    ? ` (${tick.penalties[0]}–${tick.penalties[1]} ${t("common.penaltiesShort")})`
    : "";
  const tileAriaLabel =
    (showLive && tick
      ? `${match.home.name} ${hasLiveScore ? `${tick.scores[0]}–${tick.scores[1]}${penSuffix}` : td("match.vsWord")} ${match.away.name}, ${tick.clock}`
      : offLabel
        ? `${match.home.name} ${coreScore ? `${match.home.score}–${match.away.score}` : td("match.vsWord")} ${match.away.name}, ${offLabel}`
        : describe(match, td, locale)) + oddsAriaSuffix;
  const tag = roundTag(group, t, td, locale);
  const sep = tag ? " · " : "";
  return (
    <li>
      <Link
        className={s.tile}
        href={href(match, { isLive: showLive })}
        data-match-tile={match.id}
        data-live-tone={showLive && tick?.tone ? tick.tone : undefined}
        aria-current={current ? "page" : undefined}
        aria-label={tileAriaLabel}
        prefetch={false}
      >
        <small className={s.tileHead}>
          <span className={s.tileMeta}>
            {tag}
            {showLive && tick?.tone ? (
              <>
                {sep}
                <span className={s.tileLive} data-tone={tick.tone}>
                  {tick.showDot && <i aria-hidden="true" />}
                  {tick.clock}
                </span>
              </>
            ) : offLabel ? (
              <>
                {sep}
                <span>{offLabel}</span>
              </>
            ) : (
              <>
                {sep}
                {day(match, locale)}
                {!coreScore && instant(match) && match.timeUtc
                  ? ` · ${result(match, locale)}`
                  : ""}
              </>
            )}
          </span>
          {odds && (
            <span className={s.draw}>
              {`${t("filters.result.draw")} ${odds.draw} %`}
            </span>
          )}
        </small>
        {[match.home, match.away].map((side, i) => (
          <span key={i} className={s.tileSide}>
            <ClubCrest club={side} size={16} />
            <span className={s.tileName}>{side.name}</span>
            {showXg && (
              <small className={s.xg}>{number(i ? ax : hx, 2)} xG</small>
            )}
            {!showXg && odds && (
              <small
                className={s.prob}
                data-side={i === 0 ? "home" : "away"}
              >
                {`${i === 0 ? odds.home : odds.away} %`}
              </small>
            )}
            {showScore && (
              <strong className={s.score}>
                {number(sideScore(side, i))}
                {tick?.penalties ? ` (${number(tick.penalties[i])})` : ""}
              </strong>
            )}
          </span>
        ))}
      </Link>
    </li>
  );
}

/** A match's score, its kick-off time, or « à venir » while its time is not set. */
const middle = (m, td, locale, timeZone = "Europe/Paris") =>
  played(m) || (instant(m) && m.timeUtc)
    ? result(m, locale, timeZone)
    : td("match.upcomingLower");

function Row({
  match,
  current,
  href,
  onPick,
  showDay = false,
  liveData = null,
  now = null,
}) {
  const { t, td, locale } = useI18n();
  const timeZone = useVisitorTimeZone();
  const isFinished = finished(match);
  const inWindow = now != null ? isLiveWindow(match, now) : true;
  const hasFeedLive = Boolean(liveData && liveData.status !== "scheduled");
  const hasProvisionalTerminal = Boolean(
    liveData &&
    (liveData.status === "finished" || liveData.status === "abandoned"),
  );
  // Outside the 4.5 h window, retain terminal provisional entries or the active match's authoritative currentLive,
  // never letting a stale nonterminal batch entry revive a neighbour tile past cutoff (Astra #3).
  const showLive =
    !isFinished &&
    (inWindow
      ? hasFeedLive || match.status === "in_play"
      : hasProvisionalTerminal || (current && hasFeedLive));
  const offLabel =
    (!played(match) || match.status === "suspended") && !showLive
      ? offStatusLabel(match, t)
      : null;
  const tick = showLive
    ? liveTickState(liveData, { isLive: true, kickoffText: "", t, now })
    : null;
  const hasLiveScore = Boolean(tick?.scores);
  const rowPenSuffix = tick?.penalties
    ? ` (${tick.penalties[0]}–${tick.penalties[1]} ${t("common.penaltiesShort")})`
    : "";
  const rowScoreText = hasLiveScore
    ? `${number(tick.scores[0])} – ${number(tick.scores[1])}${rowPenSuffix}`
    : match.status === "suspended" && played(match)
      ? `${result(match, locale, timeZone)} · ${offLabel || tick?.clock || t("calendar.suspended")}`
      : null;
  const rowAriaLabel =
    showLive && tick
      ? `${match.home.name} ${hasLiveScore ? `${tick.scores[0]}–${tick.scores[1]}${rowPenSuffix}` : td("match.vsWord")} ${match.away.name}, ${tick.clock}`
      : offLabel
        ? `${match.home.name} ${played(match) ? `${match.home.score}–${match.away.score}` : td("match.vsWord")} ${match.away.name}, ${offLabel}`
        : describe(match, td, locale, timeZone);
  return (
    <li>
      <Link
        className={s.row}
        href={href(match, { isLive: showLive })}
        aria-current={current ? "page" : undefined}
        aria-label={rowAriaLabel}
        prefetch={false}
        onClick={onPick}
        data-day={showDay || undefined}
      >
        {showDay && (
          <span className={s.rowDay}>{day(match, locale, timeZone)}</span>
        )}
        <span className={`${s.rowTeam} ${s.rowHome}`}>
          <span>{match.home.name}</span>
          <ClubCrest club={match.home} size={20} />
        </span>
        <strong className={played(match) || hasLiveScore ? s.score : s.kickoff}>
          {rowScoreText ||
            (showLive && tick?.clock
              ? tick.clock
              : offLabel || middle(match, td, locale, timeZone))}
        </strong>
        <span className={s.rowTeam}>
          <ClubCrest club={match.away} size={20} />
          <span>{match.away.name}</span>
        </span>
      </Link>
    </li>
  );
}

/** A round's matches under the day they are played. */
function Days({
  matches,
  current,
  href,
  onPick,
  liveByMatch = null,
  now = null,
}) {
  const { td, locale } = useI18n();
  const timeZone = useVisitorTimeZone();
  const days = [];
  for (const m of matches) {
    const name = instant(m)
      ? formatLocalizedDate(instant(m), locale, {
          weekday: "long",
          day: "numeric",
          month: "long",
          timeZone,
        })
      : td("match.dateTbd");
    if (days.at(-1)?.name !== name) days.push({ name, matches: [] });
    days.at(-1).matches.push(m);
  }
  return days.map((d) => (
    <section key={d.name} className={s.day}>
      <h4>{d.name}</h4>
      <ul className={s.list}>
        {d.matches.map((m) => (
          <Row
            key={m.id}
            match={m}
            current={m.id === current}
            href={href}
            onPick={onPick}
            liveData={liveByMatch?.[m.id] || null}
            now={now}
          />
        ))}
      </ul>
    </section>
  ));
}

const numbered = (g) => /^\d+$/.test(g.name);
const complete = (g) => g.matches.every(played);
/** Rounds per row of the numbered grid on a computer: one row up to 19, else rows as even as can be (17 + 17 for 34). */
const perRow = (n) => Math.ceil(n / Math.ceil(n / 19));

function Picker({
  title,
  logo,
  groups,
  current,
  currentGroup,
  href,
  onClose,
  liveByMatch = null,
  now = null,
}) {
  const { td, locale } = useI18n();
  const [selected, setSelected] = useState(currentGroup.key);
  const [query, setQuery] = useState("");
  const grid = useRef(null);
  const at = groups.findIndex((g) => g.key === selected);
  const group = groups[at] || currentGroup;
  const found = useMemo(() => navSearch(groups, query), [groups, query]);
  const allNumbered = groups.every(numbered);
  const nextKey = groups.find((g) => !complete(g))?.key;
  const done = groups.filter(complete).length;
  const move = (by, focus = false) => {
    const next = groups[Math.min(groups.length - 1, Math.max(0, at + by))];
    if (!next) return;
    setSelected(next.key);
    if (focus)
      queueMicrotask(() =>
        grid.current
          ?.querySelector(`[data-round="${CSS.escape(next.key)}"]`)
          ?.focus(),
      );
  };
  const searching = query.trim().length > 0;
  const byRound = searching
    ? groups
        .map((g) => ({
          group: g,
          matches: found.filter((f) => f.group === g).map((f) => f.match),
        }))
        .filter((g) => g.matches.length)
    : [];
  const span = (g) => {
    const first = g.matches[0],
      last = g.matches.at(-1);
    return day(first, locale) === day(last, locale)
      ? day(first, locale)
      : `${day(first, locale)} – ${day(last, locale)}`;
  };
  const state = (g) => {
    const n = g.matches.filter(played).length;
    if (n === g.matches.length)
      return td(pluralKey("match.matchesPlayed", n), { count: n });
    return n
      ? td("match.playedOf", { played: n, total: g.matches.length })
      : td("match.upcomingLower");
  };
  const groupLabel = (g) => localizeRoundLabel(g.label, td, locale);
  return (
    <Modal
      title={title}
      onClose={onClose}
      className={s.picker}
      header={
        <h2 className={s.pickerTitle}>
          {logo}
          <span className={s.pickerName}>{title}</span>
        </h2>
      }
    >
      <label className={s.search}>
        <Icon name="search" />
        <input
          className={s.searchInput}
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={td("match.searchTeamPlaceholder")}
          aria-label={td("match.searchTeamPlaceholder")}
          autoComplete="off"
        />
      </label>
      {!searching && (
        <>
          <div
            ref={grid}
            className={s.rounds}
            role="group"
            aria-label={td("match.matchdaysAria")}
            data-numbered={allNumbered || undefined}
            style={
              allNumbered
                ? { "--round-cols": perRow(groups.length) }
                : undefined
            }
            onKeyDown={(e) => {
              if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
              e.preventDefault();
              move(e.key === "ArrowLeft" ? -1 : 1, true);
            }}
          >
            {groups.map((g) => {
              const gLabel = groupLabel(g);
              return (
                <button
                  key={g.key}
                  type="button"
                  data-round={g.key}
                  className={s.round}
                  aria-pressed={g.key === group.key}
                  aria-label={gLabel}
                  title={`${gLabel} · ${span(g)}`}
                  data-state={
                    complete(g)
                      ? "played"
                      : g.key === nextKey
                        ? "next"
                        : undefined
                  }
                  data-current={g.key === currentGroup.key || undefined}
                  tabIndex={g.key === group.key ? 0 : -1}
                  onClick={() => setSelected(g.key)}
                >
                  {short(g, td, locale)}
                </button>
              );
            })}
          </div>
          {allNumbered && (
            <div className={s.progress} data-round-progress="">
              <i aria-hidden="true">
                <b style={{ width: `${(done / groups.length) * 100}%` }} />
              </i>
              <span>
                {td(pluralKey("match.roundsPlayed", done), {
                  done,
                  total: groups.length,
                })}
              </span>
            </div>
          )}
          <div className={s.groupHead}>
            <div>
              <h3>{groupLabel(group)}</h3>
              <small>
                {span(group)} · {state(group)}
              </small>
            </div>
            <button
              type="button"
              className={s.roundStep}
              onClick={() => move(-1)}
              disabled={at <= 0}
              aria-label={td("match.prevRound")}
            >
              <Icon name="back" />
            </button>
            <button
              type="button"
              className={s.roundStep}
              onClick={() => move(1)}
              disabled={at >= groups.length - 1}
              aria-label={td("match.nextRound")}
            >
              <Icon name="arrow" />
            </button>
          </div>
          <Days
            matches={group.matches}
            current={current}
            href={href}
            onPick={onClose}
            liveByMatch={liveByMatch}
            now={now}
          />
        </>
      )}
      {searching &&
        (byRound.length ? (
          byRound.map(({ group: g, matches }) => (
            <section key={g.key} className={s.found}>
              <h3 className={s.foundHead}>
                <span>{groupLabel(g)}</span>
                <small>{span({ matches })}</small>
              </h3>
              <ul className={s.list}>
                {matches.map((m) => (
                  <Row
                    key={m.id}
                    match={m}
                    current={m.id === current}
                    href={href}
                    onPick={onClose}
                    showDay
                    liveData={liveByMatch?.[m.id] || null}
                    now={now}
                  />
                ))}
              </ul>
            </section>
          ))
        ) : (
          <p className={s.none}>{td("match.noTeamFound")}</p>
        ))}
    </Modal>
  );
}

/** The tiles around the current match: up to `around` before and after, in the season's order. */
function windowOf(groups, id, around = 6) {
  const order = groups.flatMap((group) =>
    group.matches.map((match) => ({ match, group })),
  );
  const at = order.findIndex((item) => item.match.id === id);
  return at < 0 ? [] : order.slice(Math.max(0, at - around), at + around + 1);
}

function Thread({ tiles, position, current, href, liveByMatch, now, inplayModel }) {
  const { td } = useI18n();
  const strip = useRef(null);
  // The current tile in the middle of the strip, without moving the page.
  useLayoutEffect(() => {
    const box = strip.current,
      tile = box?.querySelector('[aria-current="page"]');
    if (!box || !tile) return;
    const li = tile.parentElement;
    box.scrollLeft = li.offsetLeft - (box.clientWidth - li.offsetWidth) / 2;
  }, [current, tiles]);
  return (
    <nav className={s.thread} aria-label={td("match.competitionMatchesAria")}>
      <Step match={position.previous} href={href} direction="previous" />
      <ol ref={strip} className={s.strip} data-match-strip="">
        {tiles.map(({ match, group }) => (
          <Tile
            key={match.id}
            match={match}
            group={group}
            current={match.id === current}
            href={href}
            liveData={liveByMatch[match.id] || null}
            now={now}
            inplayModel={inplayModel}
          />
        ))}
      </ol>
      <Step match={position.next} href={href} direction="next" />
    </nav>
  );
}

/** The head of the match page: `back` (the way back), `logo` (the competition's), `actions` (report, bookmark). */
export default function MatchHead({
  match,
  competition,
  back,
  logo,
  actions,
  currentLive = null,
}) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const league = match.leagueId || competition?.id || "";
  const season = match.season || "";
  const pubVersion = f.manifest?.publicationVersion || "";
  const resource = useResource(
    `match-nav:${league}:${season}:${pubVersion}`,
    ({ signal }) => loadMatchNav(f, { league, season }, { signal }),
    Boolean(league && season && f.statusKnown),
  );
  // PL-75 / P3-1: when a mid-session 409 publication flip stalls loadMatchNav on manifest N,
  // recover from unpinned /api/fixtures into local fallback state without mutating N caches.
  // Keep fallback visible across pubVersion changes until the new resource resolves (or explicit pub / scope change).
  const [fallback, setFallback] = useState(null);
  useEffect(() => {
    setFallback(null);
  }, [league, season]);
  useEffect(() => {
    if (resource.value || isExplicitPublication(pubVersion)) setFallback(null);
  }, [resource.value, pubVersion]);
  const needsRecovery = Boolean(
    league &&
    season &&
    !resource.value &&
    resource.error === PUBLICATION_UNAVAILABLE &&
    !isExplicitPublication(pubVersion),
  );
  useEffect(() => {
    if (!needsRecovery) return;
    const ac = new AbortController();
    let retryTimer = null;
    const attempt = (retriesLeft) => {
      recoverMatchNavUnpinned({ league, season }, { signal: ac.signal })
        .then((data) => {
          if (!ac.signal.aborted && data?.matches?.length) setFallback(data);
        })
        .catch(() => {
          if (!ac.signal.aborted && retriesLeft > 0) {
            retryTimer = window.setTimeout(
              () => attempt(retriesLeft - 1),
              2_000,
            );
          }
        });
    };
    attempt(1);
    return () => {
      ac.abort();
      if (retryTimer != null) window.clearTimeout(retryTimer);
    };
  }, [needsRecovery, league, season]);
  const navData = resource.value || fallback;
  const groups = useMemo(() => {
    const built = navRounds(navData);
    // Keep the active match's tile & picker row in sync with MatchDetail's authoritative summary
    // (e.g. after live-to-core handoff while /api/fixtures/season still holds the cached pre-handoff fixture).
    if (!match?.id || (!finished(match) && !played(match))) return built;
    let changed = false;
    const synced = built.map((group) => {
      if (!group.matches.some((m) => m.id === match.id)) return group;
      const matches = group.matches.map((m) => {
        if (m.id !== match.id) return m;
        const nextStatus = match.status || m.status;
        // Preserve explicit null score corrections (e.g. canceled match clearing cached 1–1; Astra #2).
        const nextHomeScore = Object.hasOwn(match.home || {}, "score")
          ? match.home.score
          : m.home.score;
        const nextAwayScore = Object.hasOwn(match.away || {}, "score")
          ? match.away.score
          : m.away.score;
        const nextHomeXg = Number.isFinite(match.home?.xg)
          ? match.home.xg
          : m.home.xg;
        const nextAwayXg = Number.isFinite(match.away?.xg)
          ? match.away.xg
          : m.away.xg;
        if (
          m.status === nextStatus &&
          m.home.score === nextHomeScore &&
          m.away.score === nextAwayScore &&
          m.home.xg === nextHomeXg &&
          m.away.xg === nextAwayXg
        ) {
          return m;
        }
        changed = true;
        return {
          ...m,
          status: nextStatus,
          home: { ...m.home, score: nextHomeScore, xg: nextHomeXg },
          away: { ...m.away, score: nextAwayScore, xg: nextAwayXg },
        };
      });
      return { ...group, matches };
    });
    return changed ? synced : built;
  }, [navData, match]);
  const position = useMemo(
    () => navPosition(groups, match.id),
    [groups, match.id],
  );
  const [now, setNow] = useState(() => Date.now());
  const tiles = useMemo(() => windowOf(groups, match.id), [groups, match.id]);
  const allMatches = useMemo(() => groups.flatMap((g) => g.matches), [groups]);
  const liveTileIds = useMemo(
    () =>
      allMatches
        .filter(
          (m) =>
            !finished(m) &&
            (m.status === "in_play" ||
              isLiveWindow(m, now) ||
              isProvisionalFallbackWindow(m, now)),
        )
        .map((m) => m.id),
    [allMatches, now],
  );
  useEffect(() => {
    if (liveTileIds.length) {
      const id = window.setInterval(() => setNow(Date.now()), 30_000);
      return () => window.clearInterval(id);
    }
    const curNow = Math.max(now, Date.now());
    if (allMatches.some((m) => !finished(m) && isLiveWindow(m, curNow))) {
      setNow(curNow);
      return undefined;
    }
    let nextWake = Infinity;
    for (const m of allMatches) {
      if (finished(m)) continue;
      const ko = Date.parse(m.timeUtc || "");
      if (!Number.isFinite(ko)) continue;
      const openAt = ko - 30 * 60 * 1000;
      if (openAt > curNow && openAt < nextWake) nextWake = openAt;
    }
    if (!Number.isFinite(nextWake)) return undefined;
    const delay = Math.min(3_600_000, Math.max(1_000, nextWake - curNow));
    const timer = window.setTimeout(() => setNow(Date.now()), delay);
    return () => window.clearTimeout(timer);
  }, [liveTileIds.length, allMatches, now]);
  const liveScores = useLiveScores(liveTileIds, liveTileIds.length > 0);
  // LP-10: merge MatchDetail's authoritative live state for the current match over batch liveScores
  // so the active tile never lags behind or contradicts the hero scoreboard.
  const liveByMatch = useMemo(() => {
    if (!currentLive || currentLive.match !== match.id) return liveScores;
    const batch = liveScores[match.id];
    const batchGen = Number.isFinite(batch?.generation)
      ? batch.generation
      : null;
    const curGen = Number.isFinite(currentLive?.generation)
      ? currentLive.generation
      : null;
    const batchNewer = Boolean(
      batch &&
      (batchGen !== null && curGen !== null && batchGen !== curGen
        ? batchGen > curGen
        : (batch.revision ?? 0) > (currentLive.revision ?? 0)),
    );
    return { ...liveScores, [match.id]: batchNewer ? batch : currentLive };
  }, [liveScores, currentLive, match.id]);
  const href = useMatchHref(league, season);
  const [open, setOpen] = useState(false);
  useEffect(() => setOpen(false), [match.id]);
  const name = match.league || competition?.name || t("ui.competition");
  const label = (
    <>
      {logo}
      <span className={s.centerName}>{name}</span>
      {season && <span className={s.centerSeason}>{season}</span>}
      {position && (
        <>
          <span className={s.centerDot} aria-hidden="true">
            ·
          </span>
          <span>{localizeRoundLabel(position.group.label, td, locale)}</span>
          <Icon name="chevron" />
        </>
      )}
    </>
  );
  const loading = Boolean(league && season) && resource.loading && !navData;
  return (
    <div className="match-head">
      <div className={s.top}>
        <div className={s.crumbs}>
          {back}
          {position ? (
            <button
              type="button"
              className={s.center}
              data-match-picker=""
              data-league={league || undefined}
              onClick={() => setOpen(true)}
              aria-haspopup="dialog"
              aria-expanded={open}
            >
              {label}
            </button>
          ) : (
            <span
              className={`${s.center} ${s.centerStatic}`}
              data-league={league || undefined}
            >
              {label}
            </span>
          )}
        </div>
        <div className={`${s.actions} match-head-actions`}>{actions}</div>
      </div>
      {loading && (
        <div className={s.threadLoading} data-loading aria-hidden="true" />
      )}
      {position && (
        <Thread
          tiles={tiles}
          position={position}
          current={match.id}
          href={href}
          liveByMatch={liveByMatch}
          now={now}
          inplayModel={f.manifest?.inplayModel}
        />
      )}
      {open && position && (
        <Picker
          title={`${name} · ${season}`}
          logo={logo}
          groups={groups}
          current={match.id}
          currentGroup={position.group}
          href={href}
          onClose={() => setOpen(false)}
          liveByMatch={liveByMatch}
          now={now}
        />
      )}
    </div>
  );
}
