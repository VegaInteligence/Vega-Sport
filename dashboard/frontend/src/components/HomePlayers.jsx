"use client";
import Link from "next/link";
import React, { useState } from "react";
import { PhoneFoldToggle, usePhoneFold } from "./PhoneFold.jsx";
import Icon from "./Icon.jsx";
import { Media, Segments } from "./UI.jsx";
import { useHoverBubble } from "./HoverCard.jsx";
import { json, useResource } from "../services/resources.js";
import tip from "./MatchTabs.module.css";
import { Term } from "./Hint.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { number } from "../services/format.js";
import { Kicker, lastName, matchHref, relativeDay, shortDay } from "./HomeCommon.jsx";
import { playerLeaderboardHref } from "../services/player-leaderboard.js";
import { matchDay, weekPeriodLabel } from "../services/home-insights.js";
import { GRADE_HIGH, matchGrade10 } from "../services/grades.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";

const countLabel = (t, base, n) => t(pluralKey(base, n), { count: number(n) });
/** Goals and assists as words, only those there are: « 1 but · 2 passes », « » for none. */
const tally = (t, goals, assists) =>
  [goals > 0 && countLabel(t, "common.goal", goals), assists > 0 && countLabel(t, "common.assist", assists)].filter(Boolean);
const capitalized = (text) => text.charAt(0).toUpperCase() + text.slice(1);
/** A grade as a pill (FAILURE_MODES § 80): green from GRADE_HIGH, as in the lineups, judged on the number shown (a 69.6
 * reads 70 and is green); « – » without one. */
function GradePill({ grade }) {
  const { t } = useI18n();
  const known = Number.isFinite(grade);
  const shown = known ? number(matchGrade10(grade), 1) : null;
  return (
    <span
      className="home-grade"
      data-high={known && Math.round(grade) >= GRADE_HIGH ? "" : undefined}
      aria-label={known ? t("home.gradeAria", { grade: shown }) : t("home.noGradeThisWeek")}
    >
      {known ? shown : "–"}
    </span>
  );
}
const share = (a, b) =>
  Number.isFinite(a) && b > 0 ? `${number((a / b) * 100)} %` : "—";

/** One of the recent grades as words: the date, the score, the grade. */
function recentLabel(r, lang, t) {
  const m = r.match;
  const score = m ? `${m.home.name} ${m.home.score}–${m.away.score} ${m.away.name}` : r.team || "";
  return t("home.recentGradeAria", {
    day: shortDay(matchDay(r), lang),
    score,
    grade: number(matchGrade10(r.grade), 1),
  });
}

/** The bubble over a recent grade: the match, its competition and the player's figures in it. */
function RecentMatch({ row: r }) {
  const { lang, t } = useI18n();
  const m = r.match;
  const facts = [
    r.minutes != null && `${number(r.minutes)}′`,
    r.goals > 0 && countLabel(t, "common.goal", r.goals),
    r.assists > 0 && countLabel(t, "common.assistShort", r.assists),
  ].filter(Boolean);
  return (
    <>
      <p className={tip.bubbleHead}>
        {shortDay(matchDay(r), lang)}
        {r.league ? ` · ${r.league}` : ""}
      </p>
      {m ? (
        <div className={tip.bubbleLine}>
          <span>
            {m.home.name} – {m.away.name}
          </span>
          <b>
            {m.home.score}–{m.away.score}
          </b>
        </div>
      ) : (
        r.team && <p className={tip.bubbleNote}>{r.team}</p>
      )}
      <div className={tip.bubbleLine}>
        <span>{t("common.matchGrade")}</span>
        <b>{number(matchGrade10(r.grade), 1)}</b>
      </div>
      {facts.length > 0 && <p className={tip.bubbleNote}>{facts.join(" · ")}</p>}
    </>
  );
}

/** Poster-style card of the week's best performance, with its recent form and season. */
export function PlayerOfTheWeek({
  performance,
  match,
  season,
  recent = [],
  period,
}) {
  const f = useFootballData(),
    { lang, t } = useI18n(),
    p = performance;
  // On a phone the card opens on the three figures; the rest unfolds on demand.
  const detail = usePhoneFold();
  const bubble = useHoverBubble({ width: 260 });
  // The week's matches are on the page; an older one is read from its summary.
  const missing = recent.filter((r) => !r.match && r.matchId).map((r) => r.matchId);
  const older = useResource(
    `potw-recent:${missing.join(",")}`,
    () =>
      Promise.all(
        missing.map((id) =>
          json(`/api/matches/${encodeURIComponent(id)}/summary`)
            .then((body) => body?.data?.match || null)
            .catch(() => null),
        ),
      ),
    missing.length > 0,
  );
  const known = new Map((older.value || []).filter(Boolean).map((m) => [m.id, m]));
  const form = recent.map((r) => (r.match ? r : { ...r, match: known.get(r.matchId) || null }));
  if (!p) return null;
  const duels = (p.duelsWon || 0) + (p.duelsLost || 0);
  return (
    <article className="card home-potw" {...detail.fold}>
      <span className="home-potw-ghost" aria-hidden="true">
        {lastName(p.name)}
      </span>
      <div className="home-potw-top">
        <Kicker tone="green">
          {t("home.potwKicker")}{period?.current === false && t("common.archivesSuffix")}
        </Kicker>
        <span className="home-chip">{shortDay(matchDay(match || p), lang)}</span>
      </div>
      {p.playerId ? (
        <Link
          className="home-potw-id"
          href={f.href("/joueurs/", { id: p.playerId, q: "" })}
          prefetch={false}
        >
          <Media
            name={p.name}
            url={p.imageUrl}
            className="player-avatar home-avatar-xl"
            priority
          />
          <span>
            <strong>{p.name}</strong>
            <small>{p.team}</small>
          </span>
        </Link>
      ) : (
        <button
          type="button"
          className="home-potw-id"
          onClick={() => f.setPlayer(p.id)}
        >
          <Media
            name={p.name}
            url={p.imageUrl}
            className="player-avatar home-avatar-xl"
            priority
          />
          <span>
            <strong>{p.name}</strong>
            <small>{p.team}</small>
          </span>
        </button>
      )}
      <div className="home-potw-big">
        <div>
          <b>{number(matchGrade10(p.grade), 1)}</b>
          <span><Term label="Note du match">{t("home.potwMatchGrade")}</Term></span>
        </div>
        <div>
          <b>{number(p.goals || 0)}</b>
          <span><Term label="Buts">{t("home.goals")}</Term></span>
        </div>
        <div>
          <b>{number(p.assists || 0)}</b>
          <span><Term label="Passes déc.">{t("home.assistsShort")}</Term></span>
        </div>
      </div>
      <PhoneFoldToggle {...detail.toggle} label={t("home.potwStatsToggle")} />
      <dl className="home-potw-stats phone-fold-part">
        <div>
          <dt><Term>xG</Term></dt>
          <dd>{number(p.xg, 2)}</dd>
        </div>
        <div>
          <dt><Term label="Tirs (cadrés)">{t("home.shotsOnTargetPair")}</Term></dt>
          <dd>
            {number(p.shots)} ({number(p.shotsOnTarget)})
          </dd>
        </div>
        <div>
          <dt><Term label="Occasions créées">{t("home.chancesCreated")}</Term></dt>
          <dd>{number(p.chancesCreated)}</dd>
        </div>
        <div>
          <dt><Term label="Passes réussies">{t("home.passesAccurate")}</Term></dt>
          <dd>{share(p.passesAccurate, p.passesAttempted)}</dd>
        </div>
        <div>
          <dt><Term label="Duels gagnés">{t("home.statDuelsWon")}</Term></dt>
          <dd>{duels ? `${number(p.duelsWon || 0)}/${number(duels)}` : "—"}</dd>
        </div>
        <div>
          <dt><Term label="Touches">{t("home.touches")}</Term></dt>
          <dd>{number(p.touches)}</dd>
        </div>
        <div>
          <dt><Term label="Actions défensives">{t("home.defensiveActions")}</Term></dt>
          <dd>{number(p.defensiveActions)}</dd>
        </div>
        <div>
          <dt><Term hint={t("home.minutesPlayedHint")}>{t("home.minutesPlayed")}</Term></dt>
          <dd>{number(p.minutes)}′</dd>
        </div>
      </dl>
      {form.length > 1 && (
        <div className="home-potw-form phone-fold-part">
          <span className="home-potw-label">{t("home.recentMatches")}</span>
          <ol>
            {form.map((r) => {
              const body = (
                <>
                  <i
                    className={r.id === p.id ? "is-current" : ""}
                    style={{
                      height: `${Math.max(8, r.grade)}%`,
                    }}
                  />
                  <span>{number(r.grade, 0)}</span>
                </>
              );
              // Hovered, focused or touched: which match the grade was.
              const show = (event) =>
                bubble.show(event.currentTarget, <RecentMatch row={r} />);
              const hover = {
                onMouseEnter: show,
                onFocus: show,
                onMouseLeave: bubble.hide,
                onBlur: bubble.hide,
                "aria-label": recentLabel(r, lang, t),
              };
              return (
                <li key={r.id}>
                  {r.match ? (
                    <Link
                      className="home-potw-bar"
                      href={matchHref(f, r.match)}
                      prefetch={false}
                      {...hover}
                    >
                      {body}
                    </Link>
                  ) : (
                    <span className="home-potw-bar" tabIndex={0} {...hover}>
                      {body}
                    </span>
                  )}
                </li>
              );
            })}
          </ol>
          {bubble.bubble}
        </div>
      )}
      {season && (
        <p className="home-potw-season phone-fold-part">
          {t("home.seasonSummaryPrefix")} <b>{countLabel(t, "common.goal", season.goals)}</b>,{" "}
          <b>{countLabel(t, "common.assist", season.assists)}</b>
          {season.grade != null && (
            <>
              , {t("home.seasonSummaryGrade")} <b>{number(season.grade, 0)}</b>
            </>
          )}{" "}
          {t("home.seasonSummaryIn")} {countLabel(t, "common.match", season.apps)}.
        </p>
      )}
      {match && (
        <div className="home-potw-match">
          <span>
            {match.home.name}{" "}
            <b>
              {match.home.score}–{match.away.score}
            </b>{" "}
            {match.away.name}
          </span>
          <Link
            className="inline-link"
            href={matchHref(f, match)}
            prefetch={false}
          >
            {t("home.theMatch")} <Icon name="arrow" />
          </Link>
        </div>
      )}
    </article>
  );
}

/** « Ils ont aussi brillé » (FAILURE_MODES § 90.3, Variant A): editorial hairline card inside
 * the home bento matching « Buteurs de la saison » and « Devant le but »; 2-column ranked list
 * linking directly to each player's page, 5 rows on a phone with a fold pill. */
export function AlsoShone({ performances, matches, period }) {
  const f = useFootballData();
  const { lang, t } = useI18n();
  const more = usePhoneFold();
  if (!performances.length) return null;
  const folds = performances.length > 5;
  const sub = `${
    period
      ? `${weekPeriodLabel(period, lang)}${period.current ? "" : t("common.archivesSuffix")}`
      : t("home.alsoShoneDefaultSub")
  } · ${t("home.min60")}`;
  return (
    <article
      className="card home-trend home-week-list"
      aria-labelledby="home-also"
      {...more.fold}
    >
      <div className="home-trend-head">
        <Kicker tone="green">
          <span id="home-also">{t("home.alsoShone")}</span>
          <span className="home-kicker-meta">· {sub}</span>
        </Kicker>
      </div>
      <ol className="home-list is-ranked">
        {performances.map((p, i) => {
          const m = matches.get(p.matchId);
          const facts = tally(t, p.goals || 0, p.assists || 0);
          const body = (
            <>
              <span className="home-list-rank">{i + 1}</span>
              <Media defer
                name={p.name}
                url={p.imageUrl}
                kind="player"
                size={32}
                className="player-avatar home-list-avatar"
              />
              <span className="home-list-copy">
                <span className="home-list-name">
                  <strong>{p.name}</strong> <small>{p.team}</small>
                </span>
                <span className="home-list-line">
                  {m && (
                    <span>
                      {m.home.name} <b>{m.home.score}–{m.away.score}</b> {m.away.name}
                    </span>
                  )}
                  {facts.map((fact) => (
                    <span key={fact}>{fact}</span>
                  ))}
                </span>
              </span>
              <GradePill grade={p.grade} />
            </>
          );
          return (
            <li key={p.id} className={i >= 5 ? "phone-fold-part" : undefined}>
              {p.playerId ? (
                <Link
                  className="home-list-row"
                  href={f.href("/joueurs/", { id: p.playerId, q: "" })}
                  prefetch={false}
                >
                  {body}
                </Link>
              ) : (
                <button
                  type="button"
                  className="home-list-row"
                  onClick={() => f.setPlayer(p.id)}
                >
                  {body}
                </button>
              )}
            </li>
          );
        })}
      </ol>
      {folds && (
        <PhoneFoldToggle
          {...more.toggle}
          label={more.toggle.open ? t("common.seeLess") : t("home.seeAllNPlayers", { count: performances.length })}
        />
      )}
      <Link prefetch={false} className="inline-link home-trend-more" href={f.href("/joueurs/")}>
        {t("nav.allPlayers")} <Icon name="arrow" />
      </Link>
    </article>
  );
}

/** Goals scored against expected goals: who finishes above or below their chances. */
export function Finishing({ leaders, scopeIds, favourites = null }) {
  const f = useFootballData(),
    { t } = useI18n(),
    [mode, setMode] = useState("clinical");
  const list = leaders[mode];
  if (!leaders.clinical.length && !leaders.wasteful.length) return null;
  const max = Math.max(1, ...list.map((p) => Math.max(p.goals, p.xg))) * 1.08;
  return (
    <article
      className="card home-trend home-finishing"
      aria-label={t("home.finishingKicker")}
    >
      <div className="home-trend-head">
        <Kicker>{t("home.finishingKicker")}</Kicker>
        <Segments
          label={t("home.finishingEfficiency")}
          value={mode}
          items={[
            ["clinical", t("home.finishingClinical")],
            ["wasteful", t("home.finishingWasteful")],
          ]}
          onChange={setMode}
        />
      </div>
      <h3>
        {mode === "clinical"
          ? t("home.finishingClinicalTitle")
          : t("home.finishingWastefulTitle")}
      </h3>
      <p className="home-trend-lead">
        {t("home.finishingLead")}
      </p>
      <ol className="home-dumbbells">
        {list.map((p) => {
          const delta = p.goals - p.xg,
            lo = (Math.min(p.goals, p.xg) / max) * 100,
            hi = (Math.max(p.goals, p.xg) / max) * 100;
          return (
            <li
              key={p.playerId}
              data-player-id={p.playerId}
              data-followed={favourites?.has(p.playerId) || undefined}
            >
              <button type="button" onClick={() => f.setPlayer(p.lastId)}>
                <Media defer
                  name={p.name}
                  url={p.imageUrl}
                  className="player-avatar home-avatar-sm"
                />
                <span className="home-dumbbell-copy">
                  <span className="home-dumbbell-name">
                    <strong>{p.name}</strong>{" "}
                    <small>
                      {p.team} · {countLabel(t, "common.goal", p.goals)}, {number(p.xg, 1)} xG
                    </small>
                  </span>
                  <span className="home-dumbbell-track" aria-hidden="true">
                    <i
                      className="home-dumbbell-line"
                      style={{ left: `${lo}%`, width: `${hi - lo}%` }}
                    />
                    <i
                      className="home-dumbbell-xg"
                      style={{ left: `${(p.xg / max) * 100}%` }}
                    />
                    <i
                      className={`home-dumbbell-goals${delta < 0 ? " is-below" : ""}`}
                      style={{ left: `${(p.goals / max) * 100}%` }}
                    />
                  </span>
                </span>
                <b className={delta >= 0 ? "is-up" : "is-down"}>
                  {delta >= 0 ? "+" : "−"}
                  {number(Math.abs(delta), 1)}
                </b>
              </button>
            </li>
          );
        })}
      </ol>
      <Link prefetch={false}
        className="inline-link home-trend-more"
        href={playerLeaderboardHref(f, mode, scopeIds)}
      >
        {t("nav.allPlayers")} <Icon name="arrow" />
      </Link>
    </article>
  );
}

/** Season scorers and assist providers, switched like the finishing card. A row opens
 * the player's page, not his last match. */
export function SeasonScorers({ leaders, scopeIds, favourites = null }) {
  const f = useFootballData(),
    { t } = useI18n(),
    [mode, setMode] = useState("goals");
  const list = leaders[mode] || [];
  if (!leaders.goals.length && !leaders.assists?.length) return null;
  const goals = mode === "goals";
  const heading = goals ? t("home.seasonScorersTitle") : t("home.seasonAssistersTitle");
  return (
    <article
      className="card home-trend home-season-scorers"
      aria-label={heading}
    >
      <div className="home-trend-head">
        <Kicker>{heading}</Kicker>
        <Segments
          label={t("home.rankingLabel")}
          value={mode}
          items={[
            ["goals", t("home.scorersTab")],
            ["assists", t("home.assistersTab")],
          ]}
          onChange={setMode}
        />
      </div>
      <ol className="home-scorers-list">
        {list.map((p, i) => (
          <li
            key={p.playerId}
            data-player-id={p.playerId}
            data-followed={favourites?.has(p.playerId) || undefined}
          >
            <Link prefetch={false} href={f.href("/joueurs/", { id: p.playerId })}>
              <span className="home-scorer-rank">{i + 1}</span>
              <Media defer
                name={p.name}
                url={p.imageUrl}
                className="player-avatar home-avatar-sm"
              />
              <span>
                <strong>{p.name}</strong>
                <small>
                  {p.team} ·{" "}
                  {goals ? `${number(p.xg, 1)} xG` : `${number(p.xa, 1)} xA`} ·{" "}
                  {countLabel(t, "common.match", p.apps)}
                </small>
              </span>
              <b>{number(goals ? p.goals : p.assists)}</b>
            </Link>
          </li>
        ))}
      </ol>
      <Link prefetch={false}
        className="inline-link home-trend-more"
        href={playerLeaderboardHref(f, mode, scopeIds)}
      >
        {t("nav.allPlayers")} <Icon name="arrow" />
      </Link>
    </article>
  );
}

/** « Vos joueurs cette semaine » (FAILURE_MODES § 90.3, Variant A): editorial hairline card
 * inside the home bento listing each followed player's week and next club match. */
export function YourPlayers({ players, period, now }) {
  const f = useFootballData();
  const { lang, t } = useI18n();
  if (!players?.length) return null;
  return (
    <article
      className="card home-trend home-week-list"
      aria-labelledby="home-yours"
    >
      <div className="home-trend-head">
        <Kicker>
          <span id="home-yours">{t("home.yourPlayersTitle")}</span>
          {period && (
            <span className="home-kicker-meta">· {weekPeriodLabel(period, lang)}</span>
          )}
        </Kicker>
        <Link
          className="inline-link"
          href={f.href("/joueurs/", { playersView: "lists" })}
          prefetch={false}
        >
          {t("research.favorites")} <Icon name="arrow" />
        </Link>
      </div>
      <ol className="home-list">
        {players.map((p) => {
          const graded = p.matches.filter((m) => Number.isFinite(m.grade));
          return (
            <li key={p.playerId}>
              <Link
                className="home-list-row"
                href={f.href("/joueurs/", { id: p.playerId })}
                prefetch={false}
              >
                <Media defer
                  name={p.name}
                  url={p.imageUrl}
                  kind="player"
                  size={32}
                  className="player-avatar home-list-avatar"
                />
                <span className="home-list-copy">
                  <span className="home-list-name">
                    <strong>{p.name}</strong> <small>{p.team}</small>
                  </span>
                  {p.matches.length ? (
                    p.matches.map((m) => (
                      <span className="home-list-line is-week" key={m.matchId}>
                        <span className="home-list-group">
                          <span>{shortDay(m.date, lang)}</span>
                          <span className="home-list-opponent">{t("common.against", { opponent: m.opponent })}</span>
                          <b className="home-list-score">
                            {m.score?.[0] ?? "–"}–{m.score?.[1] ?? "–"}
                          </b>
                        </span>
                        <span className="home-list-group">
                          <span>{number(m.minutes || 0)}′</span>
                          {tally(t, m.goals || 0, m.assists || 0).map((fact) => (
                            <span key={fact}>{fact}</span>
                          ))}
                        </span>
                      </span>
                    ))
                  ) : (
                    <span className="home-list-line">{t("home.noMatchThisWeek")}</span>
                  )}
                  {p.next && p.next.time >= now && (
                    <span className="home-list-line is-next">
                      <Icon name="calendar" />
                      <span>
                        <b>{capitalized(relativeDay(p.next.time, now, lang, t))}</b> · {p.next.home.name} – {p.next.away.name}
                      </span>
                    </span>
                  )}
                </span>
                <GradePill grade={graded.length ? Math.max(...graded.map((m) => m.grade)) : null} />
              </Link>
            </li>
          );
        })}
      </ol>
    </article>
  );
}
