"use client";
import Link from "next/link";
import React, { useEffect, useRef, useState } from "react";
import Icon from "./Icon.jsx";
import { PhoneFoldToggle, usePhoneFold } from "./PhoneFold.jsx";
import BallonDorIcon from "./BallonDorIcon.jsx";
import { AvatarGroup, Media } from "./UI.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { number } from "../services/format.js";
import { kickoffFormatter } from "../services/fixtures.js";
import {
  leagueOf,
  shortCompetition,
  upcomingDayOrder,
} from "../services/home-insights.js";
import {
  ChartTip,
  countdown,
  fixtureHref,
  FormDots,
  Kicker,
  lastName,
  ordinal,
  relativeDay,
} from "./HomeCommon.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";

const RACE_COLORS = [
  "var(--home-c1)",
  "var(--home-c2)",
  "var(--home-c3)",
  "var(--home-c4)",
  "var(--home-c5)",
  "var(--home-c6)",
];
const RACE_SIZE = 6;
const P = { l: 26, r: 30, t: 12, b: 22 };
const playedOf = (team) =>
  Number.isFinite(team?.played) ? team.played : (team?.cumulative?.length ?? 0);

/** Points after every matchday; hovering shows the table at that matchday. */
function RaceChart({ table, focus, onFocus }) {
  const { t } = useI18n();
  const [day, setDay] = useState(null);
  const container = useRef(null);
  const [width, setWidth] = useState(520);
  useEffect(() => {
    const node = container.current;
    if (!node) return;
    const observer = new ResizeObserver(([entry]) => {
      setWidth(Math.max(280, Math.round(entry.contentRect.width)));
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  const W = width,
    H = Math.round(Math.max(210, Math.min(360, width * 0.56)));
  const teams = table.rows.slice(0, RACE_SIZE);
  const counts = teams.map((team) => team.cumulative.length);
  const n = Math.max(1, ...counts),
    minPlayed = counts.length ? Math.min(...counts) : n,
    uneven = minPlayed < n,
    top = Math.max(3, ...teams.map((t) => t.points)) + 2;
  const X = (i) => P.l + (i / n) * (W - P.l - P.r),
    Y = (v) => H - P.b - (v / top) * (H - P.t - P.b);
  const step = top > 60 ? 20 : top > 30 ? 10 : 5;
  const grid = Array.from(
    { length: Math.floor(top / step) + 1 },
    (_, i) => i * step,
  );
  const every = n > 24 ? 4 : n > 12 ? 2 : 1;
  const points = (t, j) =>
    j === 0 ? 0 : t.cumulative[Math.min(j, t.cumulative.length) - 1];
  function move(event) {
    const rect = event.currentTarget.getBoundingClientRect(),
      vx = ((event.clientX - rect.left) / rect.width) * W;
    setDay(
      Math.max(1, Math.min(n, Math.round(((vx - P.l) / (W - P.l - P.r)) * n))),
    );
  }
  const standings =
    day &&
    teams
      .map((t, i) => ({
        t,
        i,
        played: t.cumulative.length,
        pending: day > t.cumulative.length,
        points: points(t, day),
      }))
      .sort((a, b) => b.points - a.points || b.played - a.played);
  return (
    <div className="home-viz" ref={container}>
      <svg
        className="home-race-chart"
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={t("home.titleRaceAria", { count: teams.length, played: table.played })}
        onPointerMove={move}
        onPointerLeave={() => setDay(null)}
      >
        <rect x="0" y="0" width={W} height={H} fill="transparent" />
        {grid.map((v) => (
          <g key={v}>
            <line
              x1={P.l}
              x2={W - P.r}
              y1={Y(v)}
              y2={Y(v)}
              className="home-grid"
            />
            <text
              x={P.l - 7}
              y={Y(v) + 3.5}
              textAnchor="end"
              className="home-axis"
            >
              {v}
            </text>
          </g>
        ))}
        {Array.from({ length: n }, (_, i) => i + 1)
          .filter((i) => i % every === 0)
          .map((i) => (
            <text
              key={i}
              x={X(i)}
              y={H - 6}
              textAnchor="middle"
              className="home-axis"
            >
              {t("common.matchdayShort", { day: i })}
            </text>
          ))}
        {day && (
          <line
            x1={X(day)}
            x2={X(day)}
            y1={P.t}
            y2={H - P.b}
            className="home-guide"
          />
        )}
        {teams.map((t, i) => {
          const dim = focus && focus !== t.id;
          return (
            <g key={t.id} className={dim ? "is-dim" : ""}>
              <path
                d={[0, ...t.cumulative]
                  .map(
                    (v, j) =>
                      `${j ? "L" : "M"}${X(j).toFixed(1)},${Y(v).toFixed(1)}`,
                  )
                  .join("")}
                fill="none"
                stroke={RACE_COLORS[i]}
                strokeWidth={focus === t.id || (!focus && i === 0) ? 2.8 : 1.8}
                strokeLinejoin="round"
                onPointerEnter={() => onFocus(t.id)}
                onPointerLeave={() => onFocus(null)}
              />
              <circle
                cx={X(t.cumulative.length)}
                cy={Y(t.points)}
                r="3.5"
                fill={RACE_COLORS[i]}
              />
              {day && day <= t.cumulative.length && (
                <circle
                  cx={X(day)}
                  cy={Y(points(t, day))}
                  r="3"
                  fill={RACE_COLORS[i]}
                />
              )}
            </g>
          );
        })}
      </svg>
      {standings && (
        <ChartTip x={(X(day) / W) * 100} y={(Y(standings[0].points) / H) * 100}>
          <b>{t("common.matchday", { day })}</b>
          {standings.map(({ t: team, i, played, pending, points: pts }) => (
            <span
              className={`home-tip-row${pending ? " is-pending" : ""}`}
              key={team.id}
            >
              <i style={{ background: RACE_COLORS[i] }} />
              {team.name}
              <b>
                {pts} {t("common.pts")}
                {pending && (
                  <small>
                    {" "}
                    ({t("home.titleRacePlayedShort", { played })})
                  </small>
                )}
              </b>
            </span>
          ))}
        </ChartTip>
      )}
      {uneven && (
        <p className="home-race-note">
          {t("home.titleRaceUneven", { min: minPlayed, max: n })}
        </p>
      )}
    </div>
  );
}

/** Points after every game for the top six of each followed league. */
export function TitleRace({ tables, competitions, initial }) {
  const f = useFootballData(),
    { t } = useI18n(),
    [league, setLeague] = useState(initial),
    [focus, setFocus] = useState(null);
  const tabsScroll = useRef(null);
  useEffect(() => {
    const scroller = tabsScroll.current;
    if (!scroller) return;
    const updateEdges = () => {
      const { scrollLeft, scrollWidth, clientWidth } = scroller;
      scroller.toggleAttribute("data-overflow-left", scrollLeft > 1);
      scroller.toggleAttribute("data-overflow-right", scrollWidth - clientWidth - scrollLeft > 1);
    };
    const observer = new ResizeObserver(updateEdges);
    observer.observe(scroller);
    for (const button of scroller.children) observer.observe(button);
    scroller.addEventListener("scroll", updateEdges, { passive: true });
    updateEdges();
    return () => {
      observer.disconnect();
      scroller.removeEventListener("scroll", updateEdges);
    };
  }, [tables]);
  const table = tables.find((tbl) => tbl.leagueId === league) || tables[0];
  if (!table) return null;
  const topTeams = table.rows.slice(0, RACE_SIZE),
    leader = topTeams[0],
    second = topTeams[1],
    playedCounts = topTeams.map(playedOf),
    maxPlayed = playedCounts.length ? Math.max(...playedCounts) : 0,
    minPlayed = playedCounts.length ? Math.min(...playedCounts) : 0,
    uneven = minPlayed < maxPlayed;
  return (
    <article className="card home-race">
      <div className="home-card-head">
        <div>
          <Kicker>{t("home.titleRaceKicker")}</Kicker>
          <h2>{t("home.titleRaceHeading")}</h2>
        </div>
        <Link prefetch={false}
          className="inline-link"
          href={f.href("/competitions/", { id: table.leagueId })}
        >
          {t("home.fullStandings")} <Icon name="arrow" />
        </Link>
      </div>
      {tables.length > 1 && (
        <div className="home-tabs" role="group" aria-label={t("home.leagueLabel")}>
          <div className="home-tabs-scroll" ref={tabsScroll}>
            {tables.map((tbl) => {
              const c = competitions.get(tbl.leagueId);
              return (
                <button
                  key={tbl.leagueId}
                  type="button"
                  aria-pressed={tbl.leagueId === table.leagueId}
                  onClick={() => {
                    setLeague(tbl.leagueId);
                    setFocus(null);
                  }}
                >
                  <Media defer
                    name={c?.name || ""}
                    url={c?.imageUrl}
                    className="crest home-crest-xs"
                  />
                  {c?.name || tbl.leagueId}
                </button>
              );
            })}
          </div>
        </div>
      )}
      <div className="home-race-body">
        <RaceChart
          key={table.leagueId}
          table={table}
          focus={focus}
          onFocus={setFocus}
        />
        <div className="home-race-legend">
          {topTeams.map((team, i) => {
            const teamPlayed = playedOf(team);
            return (
              <Link
                key={team.id}
                className={`home-race-row${focus && focus !== team.id ? " is-dim" : ""}`}
                href={f.href("/clubs/", { id: team.id })}
                prefetch={false}
                onPointerEnter={() => setFocus(team.id)}
                onPointerLeave={() => setFocus(null)}
                onFocus={() => setFocus(team.id)}
                onBlur={() => setFocus(null)}
              >
                <i style={{ background: RACE_COLORS[i] }} />
                <Media defer name={team.name} url={team.imageUrl} className="crest" />
                <span>
                  <strong>{team.name}</strong>
                  <small>
                    {i
                      ? leader.points > team.points
                        ? t("home.pointsBehind", { diff: leader.points - team.points })
                        : t("home.levelOnPoints")
                      : second && leader.points > second.points
                        ? t("home.pointsAhead", { diff: leader.points - second.points })
                        : t("home.levelOnPoints")}{" "}
                    · <FormDots form={team.form} />
                  </small>
                </span>
                <span className="home-race-pts">
                  <b>{team.points}</b>
                  {uneven && (
                    <small
                      className={teamPlayed < maxPlayed ? "is-behind" : undefined}
                      title={t("home.titleRacePlayedTitle", { played: teamPlayed })}
                    >
                      {t("home.titleRacePlayedShort", { played: teamPlayed })}
                    </small>
                  )}
                </span>
              </Link>
            );
          })}
        </div>
      </div>
    </article>
  );
}

/**
 * « À l'affiche » (VI-48): a countdown to the main game, then the others in kickoff order; only
 * matches to come (home-upcoming.js: chooseBillboard from the API's billboard, else today's choice).
 */
export function NextMatches({ highlights, ranks, competitions, now }) {
  const f = useFootballData();
  const { lang, t } = useI18n();
  if (!highlights.length) return null;
  const [main] = highlights,
    rest = highlights.slice(1, 5).sort(upcomingDayOrder);
  const competition = (fixture) =>
    competitions.get(leagueOf(fixture)) || { name: fixture.league?.name };
  const side = (team) => {
    const rank = ranks.get(team.id);
    return (
      <span className="home-next-team">
        <Media defer
          name={team.name}
          url={team.image_url}
          className="crest home-crest-md"
        />
        <strong>{team.name}</strong>
        <small>{rank ? t("home.inLeague", { rank: ordinal(rank.rank, lang) }) : " "}</small>
        <FormDots form={rank?.form} />
      </span>
    );
  };
  const c = competition(main.fixture);
  return (
    <article className="card home-next">
      <div className="home-card-head">
        <div>
          <Kicker>{t("home.nextKicker")}</Kicker>
          {/* A favourite's next match may be up to 21 days ahead (international break). */}
          <h2>
            {main.billboard
              ? t("home.nextBillboard")
              : highlights.some((h) => h.time - now > 7 * 86_400_000)
                ? t("home.nextUpcoming")
                : t("home.next7Days")}
          </h2>
        </div>
        <Link
          className="inline-link"
          href={f.href("/matchs/")}
          prefetch={false}
        >
          {t("nav.calendar")} <Icon name="arrow" />
        </Link>
      </div>
      <Link
        className="home-next-main"
        href={fixtureHref(f, main.fixture)}
        prefetch={false}
      >
        <span className="home-next-when">
          <span className="home-meta">
            <Media defer
              name={c.name || ""}
              url={c.imageUrl}
              className="crest home-crest-xs"
            />
            {c.name}
          </span>
          <b>{countdown(main.time, now, t)}</b>
        </span>
        <span className="home-next-vs">
          {side(main.fixture.home_team)}
          <em>{kickoffFormatter.format(main.time)}</em>
          {side(main.fixture.away_team)}
        </span>
      </Link>
      <ul className="home-next-list">
        {rest.map(({ fixture, time }) => (
          <li key={fixture.id}>
            <Link href={fixtureHref(f, fixture)} prefetch={false}>
              <span className="home-next-time">
                <b>{kickoffFormatter.format(time)}</b>
                {relativeDay(time, now, lang, t)}
              </span>
              <span className="home-next-teams">
                {[fixture.home_team, fixture.away_team].map((team, i) => (
                  <span key={i}>
                    <Media defer
                      name={team.name}
                      url={team.image_url}
                      className="crest home-crest-xs"
                    />
                    <em>{team.name}</em>
                    <small>
                      {i
                        ? shortCompetition(
                            leagueOf(fixture),
                            competition(fixture).name,
                          )
                        : ranks.get(team.id)
                          ? ordinal(ranks.get(team.id).rank, lang)
                          : ""}
                    </small>
                  </span>
                ))}
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </article>
  );
}

export function WinStreak({ streak, competitions, next, now }) {
  const f = useFootballData();
  const { lang, t } = useI18n();
  if (!streak) return null;
  const c = competitions.get(streak.leagueId);
  return (
    <article className="card home-trend home-streak">
      <Kicker>{t("home.streakKicker")}</Kicker>
      <div className="home-streak-head">
        <b>{streak.streak}</b>
        <span>
          <strong>{t("home.winsInARow")}</strong>
          <Link href={f.href("/clubs/", { id: streak.id })} prefetch={false}>
            <Media defer
              name={streak.name}
              url={streak.imageUrl}
              className="crest home-crest-xs"
            />
            {streak.name}
          </Link>
        </span>
      </div>
      <span className="home-streak-dots" aria-hidden="true">
        {Array.from({ length: Math.min(streak.streak, 20) }, (_, i) => (
          <i key={i} />
        ))}
      </span>
      <p className="home-trend-lead">
        {t("home.streakLead", {
          rank: ordinal(streak.rank, lang),
          comp: c?.name ? t("home.streakOfComp", { competition: c.name }) : "",
          points: streak.points,
          played: streak.played,
        })}
      </p>
      {next && (
        <Link
          className="home-streak-next"
          href={fixtureHref(f, next.fixture)}
          prefetch={false}
        >
          <span>
            <small>{t("home.nextTest")}</small>
            <small>
              {relativeDay(next.time, now, lang, t)} ·{" "}
              {kickoffFormatter.format(next.time)}
            </small>
          </span>
          <span>
            <span>
              <Media defer
                name={next.fixture.home_team.name}
                url={next.fixture.home_team.image_url}
                className="crest"
              />
              <strong>{next.fixture.home_team.name}</strong>
            </span>
            <span>–</span>
            <span>
              <strong>{next.fixture.away_team.name}</strong>
              <Media defer
                name={next.fixture.away_team.name}
                url={next.fixture.away_team.image_url}
                className="crest"
              />
            </span>
          </span>
        </Link>
      )}
    </article>
  );
}

/** The meanest defence of the followed leagues. */
export function BestDefence({ defence, contenders = [], competitions }) {
  const f = useFootballData();
  const { lang, t } = useI18n();
  // On a phone the card opens on the figure and the two rivals.
  const detail = usePhoneFold();
  if (!defence) return null;
  const c = competitions.get(defence.leagueId);
  return (
    <article
      className="card home-trend home-defence"
      aria-label={t("home.defenceKicker")}
      {...detail.fold}
    >
      <Kicker>{t("home.defenceKicker")}</Kicker>
      <Link
        className="home-defence-main"
        href={f.href("/clubs/", { id: defence.id })}
        prefetch={false}
      >
        <div className="home-streak-head">
          <b>{number(defence.perGame, 2)}</b>
          <span>
            <strong>{t("home.goalsConcededPerMatch")}</strong>
            <span className="home-meta">
              <Media defer
                name={defence.name}
                url={defence.imageUrl}
                className="crest home-crest-xs"
              />
              {defence.name}
            </span>
          </span>
        </div>
      </Link>
      <PhoneFoldToggle {...detail.toggle} label={t("home.itsStatsToggle")} />
      <dl className="home-defence-stats phone-fold-part">
        <div>
          <dt>{t("home.matchesPlayed")}</dt>
          <dd>{number(defence.played)}</dd>
        </div>
        <div>
          <dt>{t("home.goalsConceded")}</dt>
          <dd>{number(defence.goalsAgainst)}</dd>
        </div>
        <div>
          <dt>{t("home.cleanSheets")}</dt>
          <dd>{number(defence.cleanSheets)}</dd>
        </div>
        <div>
          <dt>{t("home.cleanSheetRate")}</dt>
          <dd>{number((100 * defence.cleanSheets) / defence.played)} %</dd>
        </div>
        <div>
          <dt>{t("home.rankingLabel")}</dt>
          <dd>
            {ordinal(defence.rank, lang)}
            {c?.name ? ` · ${shortCompetition(defence.leagueId, c.name)}` : ""}
          </dd>
        </div>
      </dl>
      {contenders.length > 0 && (
        <ol className="home-defence-rivals" start={2}>
          {contenders.map((team, index) => (
            <li key={team.id}>
              <Link href={f.href("/clubs/", { id: team.id })} prefetch={false}>
                <span className="home-defence-rank">{index + 2}</span>
                <Media defer
                  name={team.name}
                  url={team.imageUrl}
                  className="crest home-crest-md"
                />
                <span>
                  <strong>{team.name}</strong>
                  <small>
                    {t("home.defenceRivalMeta", { goals: team.goalsAgainst, played: team.played })}
                  </small>
                </span>
                <span className="home-defence-rate">
                  <b>{number(team.perGame, 2)}</b>
                  <small>{t("home.goalPerMatchShort")}</small>
                </span>
              </Link>
            </li>
          ))}
        </ol>
      )}
    </article>
  );
}

/**
 * Banner to the Ballon d'Or page. It only shows what the STATARENA ranking
 * holds: while the ranking is empty, its places stay empty here too.
 */
export function BallonDorTeaser({ progress, ranking, raceOpen }) {
  const f = useFootballData(),
    { t } = useI18n(),
    share = Math.round(progress * 100),
    R = 26,
    C = 2 * Math.PI * R,
    top = ranking?.length ? ranking.slice(0, 3) : null;
  return (
    <Link prefetch={false}
      className="card home-bdo-teaser"
      href={f.href("/classement-joueurs/")}
    >
      <span className="home-bdo-ring">
        <svg width="64" height="64" viewBox="0 0 64 64" aria-hidden="true">
          <circle cx="32" cy="32" r={R} className="home-ring-track" />
          <circle
            cx="32"
            cy="32"
            r={R}
            className="home-ring-value"
            strokeDasharray={`${(C * share) / 100} ${C}`}
            transform="rotate(-90 32 32)"
          />
        </svg>
        <span>
          <b>{share} %</b>
          <small>{t("home.bdoSeasonPlayed")}</small>
        </span>
      </span>
      <span className="home-bdo-copy">
        <span className="home-chip home-chip-gold">
          <BallonDorIcon className="home-bdo-icon" />
          {raceOpen ? t("home.bdoChipOpen") : t("home.bdoChipClosed")}
        </span>
        <span className="home-bdo-title">
          {top ? t("home.bdoTitleOpen") : t("home.bdoTitleClosed")}
        </span>
        <span className="home-bdo-text">
          {t("home.bdoDescBase")}{" "}
          {raceOpen ? t("home.bdoDescOpen") : t("home.bdoDescClosed")}
        </span>
      </span>
      <span className="home-bdo-peek">
        <AvatarGroup members={top || []} slots={3} size={28} />
        {top ? (
          <>
            {t("home.bdoLeading")}{" "}
            <b>{top.map((p) => lastName(p.name)).join(", ")}</b>
          </>
        ) : (
          t("home.bdoPodiumPending")
        )}
      </span>
      <Icon name="arrow" className="home-bdo-arrow" />
    </Link>
  );
}

/** From the end of the Champions League quarter-finals, once the ranking exists: podium and top ten. */
export function BallonDorRace({ ranking }) {
  const f = useFootballData();
  const { t } = useI18n();
  if (!ranking || ranking.length < 3) return null;
  const at = (rank) => ranking.find((e) => e.rank === rank);
  const podium = (p, rank) =>
    p && (
      <Link prefetch={false}
        className={`home-pod home-pod-${rank}`}
        href={f.href("/classement-joueurs/")}
      >
        <span className="home-pod-medal">{rank}</span>
        <Media defer
          name={p.name}
          url={p.imageUrl}
          className={`player-avatar${rank === 1 ? " home-avatar-xl" : " home-avatar-lg"}`}
        />
        <strong>{p.name}</strong>
        <small>{p.team}</small>
        <b>{number(p.score, 1)}</b>
        {p.position && <small>{p.position}</small>}
      </Link>
    );
  return (
    <section className="card home-bdo">
      <div className="home-bdo-intro">
        <span className="home-chip home-chip-gold">
          <BallonDorIcon className="home-bdo-icon" />
          {t("home.bdoRaceChip")}
        </span>
        <h2>{t("home.bdoRaceTitle")}</h2>
        <p>{t("home.bdoRaceDesc")}</p>
        <div className="home-podium">
          {podium(at(2), 2)}
          {podium(at(1), 1)}
          {podium(at(3), 3)}
        </div>
      </div>
      <div className="home-bdo-list">
        <div className="home-bdo-row is-head">
          <span>#</span>
          <span />
          <span>{t("home.colPlayer")}</span>
          <span>{t("home.colPosition")}</span>
          <span>{t("home.colScore")}</span>
        </div>
        {ranking
          .filter((e) => e.rank >= 4 && e.rank <= 10)
          .sort((a, b) => a.rank - b.rank)
          .map((p) => (
            <Link prefetch={false}
              key={p.rank}
              className="home-bdo-row"
              href={f.href("/classement-joueurs/")}
            >
              <span>{p.rank}</span>
              <Media defer
                name={p.name}
                url={p.imageUrl}
                className="player-avatar home-avatar-sm"
              />
              <span>
                <strong>{p.name}</strong>
                <small>{p.team}</small>
              </span>
              <span>{p.position || ""}</span>
              <b>{number(p.score, 1)}</b>
            </Link>
          ))}
        <div className="home-bdo-actions">
          <Link prefetch={false}
            className="button button-primary"
            href={f.href("/classement-joueurs/")}
          >
            {t("home.fullStandings")} <Icon name="arrow" />
          </Link>
        </div>
      </div>
    </section>
  );
}
