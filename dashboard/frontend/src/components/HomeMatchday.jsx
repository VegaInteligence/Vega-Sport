"use client";
import Link from "next/link";
import React, { useId, useLayoutEffect, useRef, useState } from "react";
import Icon from "./Icon.jsx";
import { PhoneFoldToggle, usePhoneFold } from "./PhoneFold.jsx";
import { Media } from "./UI.jsx";
import NationalFlag from "./NationalFlag.jsx";
import { nationalTeamLabel } from "../services/national-flags.js";
import { Term } from "./Hint.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import useCrestColours from "../hooks/useCrestColours.js";
import useLiveMatch from "../hooks/useLiveMatch.js";
import { json, useResource } from "../services/resources.js";
import { number } from "../services/format.js";
import { kickoffFormatter } from "../services/fixtures.js";
import { liveRunning, liveTickState } from "../services/match-live.js";
import { liveForecast } from "../services/forecasts.js";
import {
  internationalLabel,
  leagueOf,
  matchDay,
  preferredOverallTables,
  shortCompetition,
  shotMapPoints,
  xgTimeline,
  weekPeriodLabel,
  scoreboardTicker,
  tickForecast,
} from "../services/home-insights.js";
import {
  ChartTip,
  fixtureHref,
  FormDots,
  Kicker,
  lastName,
  matchHref,
  openPerformance,
  ordinal,
  shortDay,
} from "./HomeCommon.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";

/**
 * Opens the strip on its anchor (the first tick not finished): up to two ticks before it stay in view, or their day's
 * label when the first of them opens its day, fewer when the anchor would not fit. Plain DOM and self-contained: its
 * source is also the inline script the server's HTML runs right after the nav (no jump at hydration). Returns the
 * left edge chosen, null without an anchor; the value set is kept on the element (not an attribute).
 */
export function anchorTicker(nav) {
  var kids = nav.children,
    ticks = [],
    at = -1,
    i;
  for (i = 0; i < kids.length; i++)
    if (kids[i].classList.contains("home-tick")) {
      if (kids[i].hasAttribute("data-ticker-anchor")) at = ticks.length;
      ticks.push(kids[i]);
    }
  if (at < 0) return null;
  var origin = kids[0].offsetLeft,
    anchor = ticks[at],
    right = anchor.offsetLeft + anchor.offsetWidth - origin;
  var start = function (el) {
    var before = el.previousElementSibling;
    return (
      (before && before.classList.contains("home-ticker-day") ? before : el)
        .offsetLeft - origin
    );
  };
  var left = start(anchor);
  for (var k = Math.min(2, at); k > 0; k--)
    if (right - start(ticks[at - k]) <= nav.clientWidth) {
      left = start(ticks[at - k]);
      break;
    }
  nav.scrollLeft = left;
  nav.__vegaTickerLeft = nav.scrollLeft;
  return left;
}
// Run as the server's HTML is parsed. Inside a boundary React streams hidden, the strip has no width yet: it waits
// for the reveal (a DOM move, seen by a mutation observer before the next frame is painted).
const ANCHOR_SCRIPT = `(function(n,a){if(n.clientWidth)return a(n);var o=new MutationObserver(function(){if(n.clientWidth){o.disconnect();a(n)}});o.observe(document,{childList:true,subtree:true});setTimeout(function(){o.disconnect()},30000)})(document.currentScript.parentNode.previousElementSibling,${anchorTicker})`;

/**
 * The strip (doc "Accueil", « Le bandeau »; home-insights.js, scoreboardTicker). Results only: the week's scores,
 * newest day first, the national teams' first, then the clubs' (favourites, the visitor's country as `priority`
 * says, weight). With matches in play or to come (`upcoming`, at `now`): time flows left to right, and the strip
 * opens on the first match not finished. A club opens its page, the score or the kick-off opens the match; a
 * national side opens its nation's page.
 */
export function HomeTicker({
  results,
  internationals = [],
  ranks,
  competitions,
  period,
  localLeagues = null,
  priority,
  favourites = null,
  upcoming = null,
  now,
}) {
  const f = useFootballData();
  const { lang, t } = useI18n();
  const ref = useRef(null);
  const { days, anchor, ahead } = scoreboardTicker(
    results,
    internationals,
    ranks,
    {
      leagues: localLeagues,
      priority,
      favourites,
      upcoming,
      now,
    },
  );
  // Client renders, and a new anchor: open on it, unless the visitor has moved the strip since it was last set.
  useLayoutEffect(() => {
    const nav = ref.current;
    if (!nav || !anchor) return;
    if (Math.abs(nav.scrollLeft - (nav.__vegaTickerLeft ?? 0)) > 1) return;
    anchorTicker(nav);
  }, [anchor]);
  if (!days.length) return null;
  // The strip opens up to two matches before the anchor. Keep those crests in the HTML.
  const ids = days.flatMap(({ matches }) => matches.map((match) => match.id));
  const start = Math.max(0, ids.indexOf(anchor) - 2);
  const initial = new Set(ids.slice(start, start + 10));
  const range = `${period ? weekPeriodLabel(period, lang) : t("home.tickerOfWeek")}${period?.current === false ? t("common.archivesSuffix") : ""}`;
  return (
    <>
      <nav
        ref={ref}
        className="home-ticker"
        aria-label={
          ahead
            ? t("home.tickerResultsAndUpcoming", { range })
            : t("home.tickerResults", { range })
        }
      >
        {days.map(({ day, matches }) => (
          <React.Fragment key={day}>
            <span className="home-ticker-day">{shortDay(day, lang)}</span>
            {matches.map((m) =>
              m.tick ? (
                <ComingTick
                  key={m.id}
                  match={m}
                  deferImages={!initial.has(m.id)}
                  competitions={competitions}
                  f={f}
                  anchor={m.id === anchor}
                  now={now}
                />
              ) : m.national ? (
                <NationalTick key={m.id} match={m} />
              ) : (
                <ClubTick
                  key={m.id}
                  match={m}
                  deferImages={!initial.has(m.id)}
                  competitions={competitions}
                  f={f}
                />
              ),
            )}
          </React.Fragment>
        ))}
      </nav>
      {anchor && (
        // A script React renders itself is never run on the client and logs an error: the server's HTML carries
        // it, a client render only sets innerHTML (not run), and the layout effect above does the work.
        <div
          hidden
          suppressHydrationWarning
          dangerouslySetInnerHTML={{
            __html: `<script>${ANCHOR_SCRIPT}</script>`,
          }}
        />
      )}
    </>
  );
}

/**
 * A match to come or in play, in a result's box: the competition, the draw probability when known, and either the
 * kick-off (Paris time, as « À l'affiche ») or the live clock / status from `useLiveMatch` when `m.tick === "live"`.
 * Each team row carries its win probability inline on the right (before any live score, matching played results'
 * inline xG) so every card in the strip shares the same compact three-line height with zero bottom gap.
 */
function ComingTick({ match: m, competitions, f, anchor, now, deferImages }) {
  const { t } = useI18n();
  const { fixture } = m,
    live = m.tick === "live",
    liveData = useLiveMatch(fixture.id, live, { scoreOnly: true }),
    coreSuspendedFallback =
      fixture.status === "suspended" && (!liveData || liveData.status === "scheduled"),
    tickLive = coreSuspendedFallback
      ? {
          tone: "pause",
          showDot: true,
          clock: t("calendar.suspended"),
          scores:
            Number.isFinite(fixture.score_home) && Number.isFinite(fixture.score_away)
              ? [fixture.score_home, fixture.score_away]
              : null,
          isOver: false,
        }
      : liveTickState(liveData, {
          isLive: live,
          kickoffText: live || !Number.isFinite(m.time) ? "" : kickoffFormatter.format(m.time),
          t,
          now,
        }),
    home = fixture.home_team || {},
    away = fixture.away_team || {},
    competition = competitions.get(leagueOf(fixture)),
    compLabel = shortCompetition(
      leagueOf(fixture),
      competition?.name || fixture.league?.name,
    ),
    rawForecast = m?.forecast || m?.fixture?.forecast,
    rawRates = m?.rates || m?.fixture?.rates,
    computedLiveForecast =
      live && tickLive.tone !== "over"
        ? liveForecast(rawForecast, rawRates, liveData, f.manifest?.inplayModel, { now })
        : null,
    // GH #409 (BH-02 / Fable #6): when the live in-play model is active and a live score is already displayed
    // (e.g. 3–0), never show stale static pre-match shares beside it; keep F1 pre-match odds only before scores arrive.
    activeForecast = live
      ? tickLive.tone === "over"
        ? null
        : f.manifest?.inplayModel && tickLive.scores
          ? computedLiveForecast?.isLive
            ? computedLiveForecast
            : null
          : computedLiveForecast
      : rawForecast,
    odds = activeForecast ? tickForecast({ forecast: activeForecast }) : null,
    isLiveOdds = Boolean(activeForecast?.isLive),
    // As the matches lists: upcoming matches open on « À venir », live/in-play ticks open directly on the match view.
    href =
      live || fixture.status === "in_play" || fixture.status === "suspended"
        ? matchHref(f, {
            id: fixture.id,
            leagueId: fixture.league?.id,
            season: fixture.season,
          })
        : fixtureHref(f, fixture),
    oddsAriaLabel = odds
      ? t(isLiveOdds ? "home.liveForecastAria" : "home.preMatchForecastAria", {
          home: home.name,
          homePct: odds.home,
          drawPct: odds.draw,
          away: away.name,
          awayPct: odds.away,
        })
      : null,
    liveAriaBase = live
      ? `${compLabel} — ${home.name} – ${away.name}, ${
          tickLive.tone === "live" && tickLive.clock !== t("common.live")
            ? `${t("common.live")} ${tickLive.clock}`
            : tickLive.clock
        }`
      : null,
    topAriaLabel = live
      ? oddsAriaLabel
        ? `${liveAriaBase} — ${oddsAriaLabel}`
        : liveAriaBase
      : oddsAriaLabel ||
        t("home.viewMatchAria", { home: home.name, away: away.name });
  return (
    <div
      className="home-tick"
      data-tick={live ? "live" : "upcoming"}
      data-live-tone={tickLive.tone || undefined}
      data-ticker-anchor={anchor ? "" : undefined}
    >
      <Link
        className="home-tick-top"
        href={href}
        prefetch={false}
        aria-label={topAriaLabel}
      >
        <span>{compLabel}</span>
        {odds && (
          <small className="home-tick-draw">
            {`${t("filters.result.draw")} ${odds.draw} %`}
          </small>
        )}
        {tickLive.tone ? (
          <span className="home-tick-live" data-tone={tickLive.tone}>
            {tickLive.showDot && (
              <i className="home-tick-dot" aria-hidden="true" />
            )}
            <span>{tickLive.clock}</span>
          </span>
        ) : (
          <span>{tickLive.clock}</span>
        )}
      </Link>
      {[home, away].map((team, i) => {
        const score = tickLive.scores ? tickLive.scores[i] : null,
          other = tickLive.scores ? tickLive.scores[1 - i] : null,
          penScore = tickLive.penalties ? tickLive.penalties[i] : null,
          penOther = tickLive.penalties ? tickLive.penalties[1 - i] : null,
          prob = odds ? (i === 0 ? odds.home : odds.away) : null,
          lost =
            tickLive.isOver &&
            score !== null &&
            other !== null &&
            (score < other || (score === other && penScore !== null && penOther !== null && penScore < penOther));
        return (
          <div
            key={i}
            className={`home-tick-team${lost ? " is-lost" : ""}`}
          >
            <Link
              className="home-tick-club"
              href={f.href("/clubs/", { id: team.id })}
              prefetch={false}
            >
              <Media
                defer={deferImages}
                name={team.name}
                url={team.image_url}
                className="crest home-crest-xs"
              />
              <span>{team.name}</span>
            </Link>
            {prob !== null && (
              <small
                className="home-tick-prob"
                data-side={i === 0 ? "home" : "away"}
              >
                {`${prob} %`}
              </small>
            )}
            {score !== null && <b>{penScore !== null ? `${score} (${penScore})` : score}</b>}
          </div>
        );
      })}
    </div>
  );
}

/** A national teams' result: the flags, the French names, the tournament; no expected goals. */
function NationalTick({ match: m }) {
  const f = useFootballData();
  const { t } = useI18n();
  return (
    <div className="home-tick">
      <div className="home-tick-top">
        <span title={internationalLabel(m.tournament)}>
          {internationalLabel(m.tournament)}
        </span>
        <span>{t("common.finished")}</span>
      </div>
      {[m.home, m.away].map((team, i) => {
        const other = i ? m.home : m.away,
          className = `home-tick-team${team.score < other.score ? " is-lost" : ""}`,
          body = (
            <>
              <NationalFlag name={team.name} season={m.date.slice(0, 4)} />
              <span>{nationalTeamLabel(team.name)}</span>
              <b>{team.score}</b>
            </>
          );
        return team.page ? (
          <Link
            key={i}
            className={className}
            href={f.href("/nations/", { id: team.id })}
            prefetch={false}
          >
            {body}
          </Link>
        ) : (
          <div key={i} className={className}>
            {body}
          </div>
        );
      })}
    </div>
  );
}

function ClubTick({ match: m, competitions, f, deferImages }) {
  const { t } = useI18n();
  const hx = Number.isFinite(m.home.xg) ? m.home.xg : null,
    ax = Number.isFinite(m.away.xg) ? m.away.xg : null,
    hasXg = hx != null && ax != null && hx + ax > 0,
    competition = competitions.get(leagueOf(m)),
    href = matchHref(f, m);
  return (
    <div className="home-tick" data-tick="result">
      <Link
        className="home-tick-top"
        href={href}
        prefetch={false}
        aria-label={t("home.viewMatchAria", { home: m.home.name, away: m.away.name })}
      >
        <span>
          {shortCompetition(leagueOf(m), competition?.name || m.league)}
        </span>
        <span>{t("common.finished")}</span>
      </Link>
      {[m.home, m.away].map((team, i) => {
        const other = i ? m.home : m.away,
          xg = i ? ax : hx;
        return (
          <div
            key={i}
            className={`home-tick-team${team.score < other.score ? " is-lost" : ""}`}
          >
            <Link
              className="home-tick-club"
              href={f.href("/clubs/", { id: team.id })}
              prefetch={false}
            >
              <Media
                defer={deferImages}
                name={team.name}
                url={team.imageUrl}
                className="crest home-crest-xs"
              />
              <span>{team.name}</span>
            </Link>
            {hasXg && <small className="home-tick-xg">{number(xg, 2)} xG</small>}
            <b>{team.score}</b>
          </div>
        );
      })}
    </div>
  );
}

function renderBoldToken(text, placeholder, boldValue) {
  const parts = String(text).split(placeholder);
  if (parts.length < 2) return text;
  return (
    <>
      {parts[0]}
      <b>{boldValue}</b>
      {parts.slice(1).join(boldValue)}
    </>
  );
}

const W = 560,
  H = 215,
  P = { l: 30, r: 12, t: 18, b: 22 };
/** Expected goals over the match; hovering follows the minute and the nearest shot. */
function XgRace({ match, timeline, active, onActive }) {
  const { t } = useI18n();
  const id = useId().replace(/:/g, "");
  const [hover, setHover] = useState(null);
  const { lines, total, goals, events, end } = timeline;
  const top = Math.max(1, total.home, total.away) * 1.15;
  const X = (m) => P.l + (m / end) * (W - P.l - P.r),
    Y = (v) => H - P.b - (v / top) * (H - P.t - P.b);
  const path = (pts) =>
    pts
      .map(
        (p, i) => `${i ? "L" : "M"}${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`,
      )
      .join("");
  const area = (pts) =>
    `${path(pts)}L${X(end).toFixed(1)},${Y(0)}L${X(0)},${Y(0)}Z`;
  const ticks = [0, 1, 2, 3, 4, 5, 6].filter((v) => v <= top);
  const valueAt = (side, minute) => {
    let value = 0;
    for (const [m, v] of lines[side]) if (m <= minute) value = v;
    return value;
  };
  function move(event) {
    const rect = event.currentTarget.getBoundingClientRect(),
      vx = ((event.clientX - rect.left) / rect.width) * W,
      minute = Math.max(0, Math.min(end, ((vx - P.l) / (W - P.l - P.r)) * end));
    const near = events.reduce(
      (best, e) =>
        Math.abs(e.minute - minute) <= 2.5 &&
        (!best || Math.abs(e.minute - minute) < Math.abs(best.minute - minute))
          ? e
          : best,
      null,
    );
    setHover({ minute: near ? near.minute : Math.round(minute), shot: near });
    onActive(near?.id || null);
  }
  const shown =
    hover ||
    (active && events.some((e) => e.id === active)
      ? {
          minute: events.find((e) => e.id === active).minute,
          shot: events.find((e) => e.id === active),
        }
      : null);
  const goalOf = (shot) => goals.find((g) => g.shotId && g.shotId === shot?.id);
  return (
    <div className="home-viz">
      <svg
        className="home-xg-race"
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={t("home.cumXgAria", {
          home: match.home.name,
          homeXg: number(total.home, 2),
          away: match.away.name,
          awayXg: number(total.away, 2),
        })}
        onPointerMove={move}
        onPointerLeave={() => {
          setHover(null);
          onActive(null);
        }}
      >
        <defs>
          <linearGradient id={`${id}h`} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor="var(--home)" stopOpacity=".3" />
            <stop offset="1" stopColor="var(--home)" stopOpacity="0" />
          </linearGradient>
          <linearGradient id={`${id}a`} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor="var(--away)" stopOpacity=".24" />
            <stop offset="1" stopColor="var(--away)" stopOpacity="0" />
          </linearGradient>
        </defs>
        <rect x="0" y="0" width={W} height={H} fill="transparent" />
        {ticks.map((v) => (
          <g key={v}>
            <line
              x1={P.l}
              x2={W - P.r}
              y1={Y(v)}
              y2={Y(v)}
              className="home-grid"
            />
            <text
              x={P.l - 8}
              y={Y(v) + 3.5}
              textAnchor="end"
              className="home-axis"
            >
              {v}
            </text>
          </g>
        ))}
        {[0, 15, 30, 45, 60, 75, 90].map((m) => (
          <text
            key={m}
            x={X(m)}
            y={H - 6}
            textAnchor="middle"
            className="home-axis"
          >
            {m}′
          </text>
        ))}
        <line
          x1={X(45)}
          x2={X(45)}
          y1={P.t}
          y2={H - P.b}
          className="home-grid home-grid-dash"
        />
        <path d={area(lines.home)} fill={`url(#${id}h)`} />
        <path d={area(lines.away)} fill={`url(#${id}a)`} />
        <path d={path(lines.home)} className="home-line home-line-home" />
        <path d={path(lines.away)} className="home-line home-line-away" />
        {events.map((e) => (
          <circle
            key={e.id || e.minute + e.side}
            cx={X(e.minute)}
            cy={Y(e.total)}
            r={e.id === shown?.shot?.id ? 4 : 2}
            className={`home-shot-tick home-goal-${e.side}`}
          />
        ))}
        {shown && (
          <line
            x1={X(shown.minute)}
            x2={X(shown.minute)}
            y1={P.t}
            y2={H - P.b}
            className="home-guide"
          />
        )}
        {goals.map((g, i) => {
          const x = X(g.minute),
            y = Y(g.xg);
          return (
            <g key={i}>
              <circle
                cx={x}
                cy={y}
                r={g.shotId && g.shotId === shown?.shot?.id ? 6.5 : 5}
                className={`home-goal-dot home-goal-${g.side}`}
              />
              <text
                x={x}
                y={y - 9}
                textAnchor={x > W - 80 ? "end" : x < 70 ? "start" : "middle"}
                className="home-goal-label"
              >
                {lastName(g.player)} {g.minute}′
                {g.ownGoal ? " (csc)" : g.penalty ? " (p)" : ""}
              </text>
            </g>
          );
        })}
      </svg>
      {shown && (
        <ChartTip
          x={(X(shown.minute) / W) * 100}
          y={
            (Y(
              shown.shot
                ? shown.shot.total
                : Math.max(
                    valueAt("home", shown.minute),
                    valueAt("away", shown.minute),
                  ),
            ) /
              H) *
            100
          }
        >
          <b>{shown.minute}′</b>
          <span className="home-tip-row">
            <i className="is-home" />
            {match.home.name}
            <b>{number(valueAt("home", shown.minute), 2)} xG</b>
          </span>
          <span className="home-tip-row">
            <i className="is-away" />
            {match.away.name}
            <b>{number(valueAt("away", shown.minute), 2)} xG</b>
          </span>
          {shown.shot && (
            <span className="home-tip-shot">
              {renderBoldToken(
                t("home.shotBy", {
                  kind: goalOf(shown.shot) ? t("common.goal") : t("common.shot"),
                  player: "\u0000",
                }),
                "\u0000",
                shown.shot.player,
              )}{" "}
              · {number(shown.shot.xg, 2)} xG · {shown.shot.outcome}
            </span>
          )}
        </ChartTip>
      )}
    </div>
  );
}

/** Every shot on one pitch; hover for the shooter and the chance, click for his match card. */
function ShotMap({ match, active, onActive }) {
  const f = useFootballData();
  const { t } = useI18n();
  const points = shotMapPoints(match);
  const shown = points.find((s) => s.id && s.id === active);
  return (
    <div className="home-viz">
      <svg
        className="home-shot-map"
        viewBox="-1 -1 107 70"
        role="img"
        aria-label={t("home.shotMapAria", { count: points.length })}
        onPointerLeave={() => onActive(null)}
      >
        <g className="home-pitch">
          <rect x="0" y="0" width="105" height="68" />
          <line x1="52.5" y1="0" x2="52.5" y2="68" />
          <circle cx="52.5" cy="34" r="9.15" />
          <rect x="0" y="13.85" width="16.5" height="40.3" />
          <rect x="88.5" y="13.85" width="16.5" height="40.3" />
          <rect x="0" y="24.85" width="5.5" height="18.3" />
          <rect x="99.5" y="24.85" width="5.5" height="18.3" />
        </g>
        {shown && (
          <line
            key={shown.id}
            className={`home-shot-path is-${shown.side}${shown.goal ? " is-goal" : ""}${shown.measured ? "" : " is-estimated"}`}
            x1={shown.x}
            y1={shown.y}
            x2={shown.end ? shown.end[0] : shown.side === "home" ? 0 : 105}
            y2={shown.end ? shown.end[1] : 34}
          />
        )}
        {points.map((s, i) => {
          const r = Math.min(3.6, 1.1 + Math.sqrt(s.xg) * 3.2),
            on = s.id && s.id === active;
          return (
            <g
              key={s.id || i}
              className="home-shot-hit"
              onPointerEnter={() => onActive(s.id)}
              onClick={() => openPerformance(f, match.id, s.playerId)}
            >
              <circle
                cx={s.x}
                cy={s.y}
                r={Math.max(r, 2.6)}
                fill="transparent"
              />
              <circle
                cx={s.x}
                cy={s.y}
                r={on ? r + 0.8 : r}
                className={`home-shot home-shot-${s.side}${s.goal ? " is-goal" : ""}${on ? " is-active" : ""}`}
              />
            </g>
          );
        })}
      </svg>
      {shown && (
        <ChartTip
          x={((shown.x + 1) / 107) * 100}
          y={((shown.y + 1) / 70) * 100}
        >
          <b>{shown.player}</b>
          <span>
            {shown.minute}′ · {number(shown.xg, 2)} xG
            {shown.body ? ` · ${shown.body}` : ""}
            {shown.height != null
              ? ` · ${t("home.shotHeight", { height: number(shown.height, 1) })}`
              : ""}
          </span>
          <span>
            {shown.situation ? `${shown.situation} · ` : ""}
            <b>{shown.outcome}</b>
          </span>
        </ChartTip>
      )}
    </div>
  );
}

function StatBar({ label, term, home, away, format = (v) => number(v) }) {
  if (!Number.isFinite(home) || !Number.isFinite(away)) return null;
  const total = home + away || 1;
  return (
    <div className="home-stat-bar">
      <b>{format(home)}</b>
      <span className="home-stat-track is-home">
        <i style={{ width: `${(home / total) * 100}%` }} />
      </span>
      <span>
        <Term label={term}>{label}</Term>
      </span>
      <span className="home-stat-track is-away">
        <i style={{ width: `${(away / total) * 100}%` }} />
      </span>
      <b>{format(away)}</b>
    </div>
  );
}
function verdict(match, t) {
  const h = match.home,
    a = match.away;
  if (!Number.isFinite(h.xg) || !Number.isFinite(a.xg)) return null;
  const leader = h.xg > a.xg ? h : a,
    other = leader === h ? a : h,
    gap = Math.abs(h.xg - a.xg);
  if (gap >= 1.2 && leader.score <= other.score) {
    const key =
      leader.score === other.score
        ? "home.verdictUpsetDraw"
        : "home.verdictUpsetLoss";
    return renderBoldToken(
      t(key, {
        leader: "\u0000",
        leaderXg: number(leader.xg, 1),
        otherXg: number(other.xg, 1),
      }),
      "\u0000",
      leader.name,
    );
  }
  if (gap >= 1.2) {
    return renderBoldToken(
      t("home.verdictDominated", {
        leader: "\u0000",
        leaderXg: number(leader.xg, 1),
        otherXg: number(other.xg, 1),
      }),
      "\u0000",
      leader.name,
    );
  }
  return t("home.verdictBalanced", {
    homeXg: number(h.xg, 1),
    awayXg: number(a.xg, 1),
  });
}

/** The match of the week told by its data: score, expected goals over time, shots and key figures. */
export function MatchOfTheWeek({
  match,
  ranks,
  competition,
  bestPlayer,
  period,
}) {
  const f = useFootballData(),
    { lang, t } = useI18n(),
    h = match.home,
    a = match.away;
  const [active, setActive] = useState(null);
  // Each team in its crest's colour, as on the match page (FAILURE_MODES § 66).
  const teamColours = useCrestColours(h, a, { charts: false });
  // Each team's place in the match's competition (FAILURE_MODES § 68): the served rank when it is that competition's,
  // else the competition's table for the match's season; never another competition's rank.
  const leagueId = match.leagueId;
  const served = (t) => {
    const rank = ranks.get(t.id);
    return rank && rank.leagueId === leagueId ? rank : null;
  };
  const elsewhere = Boolean(leagueId) && (!served(h) || !served(a));
  const standingsUrl =
    "/api/standings?" +
    new URLSearchParams({ competition: leagueId || "", ...(match.season && { season: String(match.season) }) });
  const competitionTable = useResource(
    "home-competition-table:" + standingsUrl,
    () => json(standingsUrl),
    elsewhere,
  );
  const rankOf = (t) => {
    const own = served(t);
    if (own) return own;
    for (const table of preferredOverallTables(competitionTable.value?.tables)) {
      const row = table.rows?.find((item) => item.id === t.id);
      if (row && Number.isFinite(row.position)) return { rank: row.position, form: [] };
    }
    return null;
  };
  // On a phone the card opens on the score; its charts unfold on demand.
  const detail = usePhoneFold();
  const timeline = xgTimeline(match);
  const scorers = (side) =>
    timeline.goals
      .filter((g) => g.side === side)
      .map((g, i) => (
        <React.Fragment key={i}>
          {i > 0 && " · "}
          <button
            type="button"
            className={`home-scorer${g.shotId && g.shotId === active ? " is-active" : ""}`}
            onPointerEnter={() => setActive(g.shotId || null)}
            onPointerLeave={() => setActive(null)}
            onFocus={() => setActive(g.shotId || null)}
            onBlur={() => setActive(null)}
            onClick={() => openPerformance(f, match.id, g.playerId)}
          >
            {lastName(g.player)} {g.minute}′
            {g.ownGoal ? " (csc)" : g.penalty ? " (p)" : ""}
          </button>
        </React.Fragment>
      ));
  const team = (club, side) => {
    const rank = rankOf(club);
    return (
      <Link
        className={`home-match-side is-${side}`}
        href={f.href("/clubs/", { id: club.id })}
        prefetch={false}
      >
        <Media name={club.name} url={club.imageUrl} className="crest home-crest-lg" />
        <span>
          <strong>{club.name}</strong>
          {rank && (
            <small>
              {ordinal(rank.rank, lang)}
              {rank.form?.length ? (
                <>
                  {" "}
                  · <FormDots form={rank.form} />
                </>
              ) : null}
            </small>
          )}
        </span>
      </Link>
    );
  };
  const hasShots = match.shots?.some((s) => Number.isFinite(s.xg));
  const text = verdict(match, t);
  return (
    <article className="card home-motw" style={teamColours} {...detail.fold}>
      <div className="home-motw-top">
        <Kicker>
          {t("home.motwKicker")}
          {period?.current === false && t("common.archivesSuffix")}
        </Kicker>
        <span className="home-meta">
          <Media
            name={competition?.name || match.league}
            url={competition?.imageUrl}
            className="crest home-crest-xs"
          />
          {competition?.name || match.league} · {shortDay(matchDay(match), lang)}
        </span>
      </div>
      <div className="home-score">
        {team(h, "home")}
        <Link prefetch={false}
          className="home-score-value"
          href={matchHref(f, match)}
          aria-label={t("home.scoreAria", { home: h.score, away: a.score })}
        >
          {h.score}
          <i>–</i>
          {a.score}
        </Link>
        {team(a, "away")}
      </div>
      <div className="home-scorers">
        <span>{scorers("home")}</span>
        <span className="home-scorers-status">{t("common.finished")}</span>
        <span>{scorers("away")}</span>
      </div>
      {text && <p className="home-verdict">{text}</p>}
      <PhoneFoldToggle {...detail.toggle} label={t("home.matchDetailToggle")} />
      <div className="home-motw-content">
        <div className="home-motw-column phone-fold-part">
          {hasShots && (
            <figure>
              <figcaption>
                <span>{t("home.cumXg")}</span>
                <span className="home-legend">
                  <span>
                    <i className="is-home" />
                    {h.name}
                  </span>
                  <span>
                    <i className="is-away" />
                    {a.name}
                  </span>
                </span>
              </figcaption>
              <XgRace
                match={match}
                timeline={timeline}
                active={active}
                onActive={setActive}
              />
            </figure>
          )}
          <div className="home-stat-bars">
            <StatBar
              label={t("home.statPossession")}
              term="Possession"
              home={h.possession}
              away={a.possession}
              format={(v) => `${number(v)} %`}
            />
            <StatBar
              label={t("home.statShots")}
              term="Tirs"
              home={h.shots}
              away={a.shots}
            />
            <StatBar
              label={t("home.statShotsOnTarget")}
              term="Cadrés"
              home={h.shotsOnTarget}
              away={a.shotsOnTarget}
            />
            <StatBar
              label="xG"
              term="xG"
              home={h.xg}
              away={a.xg}
              format={(v) => number(v, 2)}
            />
            {[
              ["big_chance", t("home.statBigChances"), "Grosses occasions"],
              ["duel_won", t("home.statDuelsWon"), "Duels gagnés"],
              ["corners", t("home.statCorners"), "Corners"],
              ["keeper_saves", t("home.statSaves"), "Arrêts"],
            ].map(([key, label, term]) => {
              const stat = match.stats?.find((s) => s.key === key);
              return stat ? (
                <StatBar
                  key={key}
                  label={label}
                  term={term}
                  home={stat.home}
                  away={stat.away}
                />
              ) : null;
            })}
          </div>
        </div>
        <div className="home-motw-column">
          {hasShots && (
            <figure className="phone-fold-part">
              <figcaption>
                <span>{t("home.shotMap")}</span>
                <span className="home-legend">
                  <span>{t("home.shotMapLegendGoal")}</span>
                  <span>{t("home.shotMapLegendShot")}</span>
                </span>
              </figcaption>
              <ShotMap match={match} active={active} onActive={setActive} />
            </figure>
          )}
          <div className="home-motw-actions">
            {bestPlayer && (
              <button
                type="button"
                className="home-motm"
                onClick={() => f.setPlayer(bestPlayer.id)}
              >
                <Media
                  name={bestPlayer.name}
                  url={bestPlayer.imageUrl}
                  className="player-avatar"
                />
                <span>
                  <small>{t("home.bestMatchGrade")}</small>
                  <strong>{bestPlayer.name}</strong>
                  <span>{bestPlayer.team}</span>
                </span>
                <b>{number(bestPlayer.grade, 0)}</b>
              </button>
            )}
            <Link prefetch={false} className="button button-primary" href={matchHref(f, match)}>
              {t("home.fullMatchAnalysis")} <Icon name="arrow" />
            </Link>
          </div>
        </div>
      </div>
    </article>
  );
}

export function NumberOfTheWeek({ win, competition, period }) {
  const f = useFootballData();
  const { t } = useI18n();
  if (!win) return null;
  const m = win.match;
  return (
    <Link className="card home-number" href={matchHref(f, m)} prefetch={false}>
      <span className="home-number-value">{win.margin}</span>
      <span>
        <Kicker>
          {t("home.numberKicker")}
          {period?.current === false && t("common.archivesSuffix")}
        </Kicker>
        <span className="home-number-copy">
          {t("home.numberGoalMargin")}{" "}
          <b>
            {m.home.name} {m.home.score}–{m.away.score} {m.away.name}
          </b>
          {competition?.name
            ? ` ${t("home.numberInCompetition", { competition: competition.name })}`
            : ""}
          . {t("home.numberLargestWin")}
        </span>
      </span>
    </Link>
  );
}
