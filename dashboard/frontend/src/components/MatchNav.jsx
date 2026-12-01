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
import { useFootball } from "../hooks/FootballContext.jsx";
import { useResource } from "../services/resources.js";
import {
  loadMatchNav,
  navPosition,
  navRounds,
  navSearch,
} from "../services/match-nav.js";
import { number } from "../services/format.js";
import { ClubCrest, Modal } from "./UI.jsx";
import Icon from "./Icon.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import {
  formatClock,
  formatLocalizedDate,
  localizeRoundLabel,
} from "../i18n/details-client.js";
import s from "./MatchNav.module.css";

const instant = (m) => {
  const value = Date.parse(m.timeUtc || m.date || "");
  return Number.isFinite(value) ? new Date(value) : null;
};
const played = (m) =>
  m.status !== "not_started" && m.home.score != null && m.away.score != null;
/** « 2 – 1 », or the kick-off time of a match to come. */
const result = (m, locale) =>
  played(m)
    ? `${number(m.home.score)} – ${number(m.away.score)}`
    : instant(m) && m.timeUtc
      ? formatClock(instant(m), locale)
      : "–";
const day = (m, locale) =>
  instant(m)
    ? formatLocalizedDate(instant(m), locale, {
        day: "numeric",
        month: "short",
        timeZone: "Europe/Paris",
      })
    : "";
const short = (group, td, locale) =>
  /^\d+$/.test(group.name)
    ? group.name
    : localizeRoundLabel(group.label, td, locale);
const describe = (m, td, locale) =>
  `${m.home.name} ${played(m) ? `${m.home.score}–${m.away.score}` : td("match.vsWord")} ${m.away.name}${played(m) ? "" : `, ${day(m, locale)} ${result(m, locale)}`}`;

function useMatchHref(league, season) {
  const f = useFootball();
  const view = useSearchParams().get("view");
  return (m) =>
    f.href("/matchs/", {
      tab: m.status === "not_started" ? "upcoming" : "results",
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

/** A round's short name on a tile: « J14 » for a numbered round, else its label. */
const roundTag = (group, t, td, locale) =>
  /^\d+$/.test(group.name)
    ? t("common.matchdayShort", { day: group.name })
    : localizeRoundLabel(group.label, td, locale);

function Tile({ match, group, current, href }) {
  const { t, td, locale } = useI18n();
  const score = played(match);
  return (
    <li>
      <Link
        className={s.tile}
        href={href(match)}
        data-match-tile={match.id}
        aria-current={current ? "page" : undefined}
        aria-label={describe(match, td, locale)}
        prefetch={false}
      >
        <small className={s.tileHead}>
          {roundTag(group, t, td, locale)} · {day(match, locale)}
          {!score && instant(match) && match.timeUtc
            ? ` · ${result(match, locale)}`
            : ""}
        </small>
        {[match.home, match.away].map((side, i) => (
          <span key={i} className={s.tileSide}>
            <ClubCrest club={side} size={16} />
            <span className={s.tileName}>{side.name}</span>
            {score && <strong className={s.score}>{number(side.score)}</strong>}
          </span>
        ))}
      </Link>
    </li>
  );
}

/** A match's score, its kick-off time, or « à venir » while its time is not set. */
const middle = (m, td, locale) =>
  played(m) || (instant(m) && m.timeUtc) ? result(m, locale) : td("match.upcomingLower");

function Row({ match, current, href, onPick, showDay = false }) {
  const { td, locale } = useI18n();
  return (
    <li>
      <Link
        className={s.row}
        href={href(match)}
        aria-current={current ? "page" : undefined}
        aria-label={describe(match, td, locale)}
        prefetch={false}
        onClick={onPick}
        data-day={showDay || undefined}
      >
        {showDay && <span className={s.rowDay}>{day(match, locale)}</span>}
        <span className={`${s.rowTeam} ${s.rowHome}`}>
          <span>{match.home.name}</span>
          <ClubCrest club={match.home} size={20} />
        </span>
        <strong className={played(match) ? s.score : s.kickoff}>
          {middle(match, td, locale)}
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
function Days({ matches, current, href, onPick }) {
  const { td, locale } = useI18n();
  const days = [];
  for (const m of matches) {
    const name = instant(m)
      ? formatLocalizedDate(instant(m), locale, {
          weekday: "long",
          day: "numeric",
          month: "long",
          timeZone: "Europe/Paris",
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

function Picker({ title, logo, groups, current, currentGroup, href, onClose }) {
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

function Thread({ groups, position, current, href }) {
  const { td } = useI18n();
  const strip = useRef(null);
  const tiles = useMemo(() => windowOf(groups, current), [groups, current]);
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
          />
        ))}
      </ol>
      <Step match={position.next} href={href} direction="next" />
    </nav>
  );
}

/** The head of the match page: `back` (the way back), `logo` (the competition's), `actions` (report, bookmark). */
export default function MatchHead({ match, competition, back, logo, actions }) {
  const f = useFootball();
  const { t, td, locale } = useI18n();
  const league = match.leagueId || competition?.id || "";
  const season = match.season || "";
  const resource = useResource(
    `match-nav:${league}:${season}:${f.manifest?.publicationVersion || ""}`,
    ({ signal }) => loadMatchNav(f, { league, season }, { signal }),
    Boolean(league && season && f.statusKnown),
  );
  const groups = useMemo(() => navRounds(resource.value), [resource.value]);
  const position = useMemo(
    () => navPosition(groups, match.id),
    [groups, match.id],
  );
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
  const loading =
    Boolean(league && season) && resource.loading && !resource.value;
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
              onClick={() => setOpen(true)}
              aria-haspopup="dialog"
              aria-expanded={open}
            >
              {label}
            </button>
          ) : (
            <span className={`${s.center} ${s.centerStatic}`}>{label}</span>
          )}
        </div>
        <div className={s.actions}>{actions}</div>
      </div>
      {loading && (
        <div className={s.threadLoading} data-loading aria-hidden="true" />
      )}
      {position && (
        <Thread
          groups={groups}
          position={position}
          current={match.id}
          href={href}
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
        />
      )}
    </div>
  );
}
