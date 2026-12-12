"use client";
import React, { useId, useMemo, useState } from "react";
import { Card, Empty } from "./UI.jsx";
import { StatRows } from "./StatRows.jsx";
import MatchWinProbability from "./MatchWinProbability.jsx";
import Icon from "./Icon.jsx";
import useMatchSection from "../hooks/useMatchSection.js";
import {
  liveFeed,
  liveInsights,
  liveShootout,
  liveStatGroups,
  liveStatRows,
  liveStatus,
} from "../services/match-live.js";
import {
  probabilityLines,
  useMatchWinProbability,
  withLive,
} from "../services/forecasts.js";
import { number } from "../services/format.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import {
  localizeLiveDetail,
  localizeLiveLabel,
  localizeLiveStatus,
} from "../i18n/details-client.js";
import s from "./MatchLive.module.css";

function EventIcon({ type, cancelled }) {
  if (type === "yellow_card" || type === "red_card")
    return (
      <i
        className={`${s.cardIcon} ${type === "red_card" ? s.red : s.yellow}`}
        aria-hidden="true"
      />
    );
  if (type === "substitution")
    return (
      <svg className={s.icon} viewBox="0 0 16 16" aria-hidden="true">
        <path d="M5 2 1.5 6.5h2.5V10h2V6.5h2.5z" className={s.subIn} />
        <path d="M11 14l3.5-4.5H12V6h-2v3.5H7.5z" className={s.subOut} />
      </svg>
    );
  if (type === "var")
    return (
      <span className={s.var} aria-hidden="true">
        VAR
      </span>
    );
  // A goal, or one that does not count (a penalty missed, a goal cancelled): the same ball, dimmed.
  return (
    <span
      className={`${s.ball}${type === "missed_penalty" || cancelled ? ` ${s.missed}` : ""}`}
      aria-hidden="true"
    >
      ⚽
    </span>
  );
}

function FeedRow({ row }) {
  const { t, td } = useI18n();
  const label = localizeLiveLabel(row.label, t, td);
  const detail = localizeLiveDetail(row.detail, td);
  if (row.marker)
    return (
      <li className={s.marker} data-marker={row.marker}>
        <span>{label}</span>
        {row.score && <b>{row.score}</b>}
      </li>
    );
  const unnamedSpecialGoal =
    !row.name && (row.type === "penalty_goal" || row.type === "own_goal");
  const note = row.cancelled
    ? row.name
      ? `${label} · ${detail}`
      : detail
    : row.goal
      ? unnamedSpecialGoal
        ? null
        : detail || (row.name ? t("common.goal") : null)
      : row.type === "substitution"
        ? detail || (row.name ? label : null)
        : row.name
          ? label
          : null;
  return (
    <li
      className={`${s.row} ${row.side === "away" ? s.away : s.home}${row.cancelled ? ` ${s.cancelled}` : ""}${row.goal && !row.cancelled ? ` ${s.goal}` : ""}`}
      data-event={row.type}
    >
      <span className={s.minute}>{row.minute}</span>
      <span className={s.entry}>
        <EventIcon type={row.type} cancelled={row.cancelled} />
        <span className={s.body}>
          <span className={s.what}>
            <strong>{row.name || label}</strong>
            {row.score && <b className={s.score}>{row.score}</b>}
          </span>
          {note && <small>{note}</small>}
        </span>
      </span>
    </li>
  );
}

function Shootout({ shootout, match }) {
  const { td } = useI18n();
  const side = (key) => (
    <div>
      <span className={s.shootTeam}>{match[key].name}</span>
      <ol>
        {shootout[key].map((k) => (
          <li
            key={k.seq}
            className={k.scored ? s.scored : s.missedKick}
            title={k.name || undefined}
          >
            <span className="sr-only">{`${k.name || td("match.taker")} : ${k.scored ? td("match.kickScored") : td("match.kickMissed")}`}</span>
          </li>
        ))}
      </ol>
    </div>
  );
  const hasKicks = shootout.home.length > 0 || shootout.away.length > 0;
  return (
    <Card
      title={td("match.shootoutTitle")}
      className={s.shootoutCard}
      action={<b className={s.shootScore}>{shootout.score}</b>}
    >
      {hasKicks && (
        <div className={s.shootout}>
          {side("home")}
          {side("away")}
        </div>
      )}
    </Card>
  );
}

function formatPtsDelta(val, td) {
  if (!Number.isFinite(val)) return "—";
  const sign = val > 0 ? "+" : val < 0 ? "−" : "";
  return td("match.live.ptsDelta", { delta: `${sign}${Math.abs(val)}` });
}

function formatEffVal(row, val) {
  if (val == null || !Number.isFinite(val)) return "—";
  if (row.kind === "percent") return `${number(val, 0)} %`;
  if (row.kind === "signedDecimal") {
    const sign = val > 0.005 ? "+" : val < -0.005 ? "−" : "";
    return `${sign}${number(Math.abs(val), 2)}`;
  }
  return number(val, 2);
}

function CardCountPill({ cards }) {
  if (!cards.yellow && !cards.red) return <span>0</span>;
  return (
    <span className={s.cardPills}>
      {cards.yellow > 0 && (
        <span className={s.cardPair}>
          <i className={`${s.miniCard} ${s.yellow}`} aria-hidden="true" />
          {cards.yellow}
        </span>
      )}
      {cards.red > 0 && (
        <span className={s.cardPair}>
          <i className={`${s.miniCard} ${s.red}`} aria-hidden="true" />
          {cards.red}
        </span>
      )}
    </span>
  );
}

function LiveInsightsCard({ match, insights, standalone = false }) {
  const { td } = useI18n();
  if (!insights) return null;
  const { probShift, turningPoint, efficiency, subs, cards, formations } =
    insights;
  const tpDelta = turningPoint
    ? `${turningPoint.deltaPct > 0 ? "+" : turningPoint.deltaPct < 0 ? "−" : ""}${Math.abs(turningPoint.deltaPct)} %`
    : null;
  return (
    <Card
      title={td("match.live.insightsTitle")}
      className={`${s.insightsCard}${standalone ? ` ${s.insightsStandalone}` : ""}`}
      data-live-insights=""
    >
      <div className={s.insightsTeams}>
        <span className={s.insightsTeam}>
          <i className="team-dot home" aria-hidden="true" />
          <span>{match.home?.name}</span>
        </span>
        <span className={`${s.insightsTeam} ${s.insightsTeamAway}`}>
          <span>{match.away?.name}</span>
          <i className="team-dot away" aria-hidden="true" />
        </span>
      </div>
      <div className={s.insightsBlocks}>
        {(probShift || turningPoint) && (
          <section className={s.insightGroup}>
            <h3 className={s.insightHeading}>{td("match.live.probShift")}</h3>
            {probShift && (
              <div className={s.insightRow}>
                <strong
                  className={`${s.insightVal}${probShift.home > 0 ? ` ${s.deltaPos}` : probShift.home < 0 ? ` ${s.deltaNeg}` : ""}`}
                >
                  {formatPtsDelta(probShift.home, td)}
                </strong>
                <span className={s.insightLabel}>
                  {td("match.live.probDeltaLabel")}
                </span>
                <strong
                  className={`${s.insightVal} ${s.insightValAway}${probShift.away > 0 ? ` ${s.deltaPos}` : probShift.away < 0 ? ` ${s.deltaNeg}` : ""}`}
                >
                  {formatPtsDelta(probShift.away, td)}
                </strong>
              </div>
            )}
            {turningPoint && (
              <div className={s.turningPoint} data-turning-point="">
                <span className={s.tpMeta}>
                  <i
                    className={s.tpDot}
                    style={{
                      background:
                        turningPoint.side === "home"
                          ? "var(--home)"
                          : "var(--away)",
                    }}
                    aria-hidden="true"
                  />
                  <span>{td("match.live.turningPoint")}</span>
                </span>
                <span className={s.tpValue}>
                  <b>
                    {turningPoint.minute}′ · {turningPoint.label}
                  </b>
                  <em>{tpDelta}</em>
                </span>
              </div>
            )}
          </section>
        )}

        {efficiency.length > 0 && (
          <section className={s.insightGroup}>
            <h3 className={s.insightHeading}>{td("match.live.efficiency")}</h3>
            <dl className={s.insightList}>
              {efficiency.map((row) => {
                const both =
                  row.home != null &&
                  row.away != null &&
                  Number.isFinite(row.home) &&
                  Number.isFinite(row.away);
                const homeLead = both && row.home > row.away;
                const awayLead = both && row.away > row.home;
                return (
                  <div className={s.insightRow} key={row.key}>
                    <dd
                      className={`${s.insightVal}${homeLead ? ` ${s.insightLead}` : ""}`}
                    >
                      {formatEffVal(row, row.home)}
                    </dd>
                    <dt className={s.insightLabel}>{td(row.labelKey)}</dt>
                    <dd
                      className={`${s.insightVal} ${s.insightValAway}${awayLead ? ` ${s.insightLead}` : ""}`}
                    >
                      {formatEffVal(row, row.away)}
                    </dd>
                  </div>
                );
              })}
            </dl>
          </section>
        )}

        <section className={s.insightGroup}>
          <h3 className={s.insightHeading}>{td("match.live.matchControl")}</h3>
          <dl className={s.insightList}>
            <div className={s.insightRow}>
              <dd className={s.insightVal}>{subs.home}</dd>
              <dt className={s.insightLabel}>
                {td("match.live.substitutions")}
              </dt>
              <dd className={`${s.insightVal} ${s.insightValAway}`}>
                {subs.away}
              </dd>
            </div>
            <div className={s.insightRow}>
              <dd className={s.insightVal}>
                <CardCountPill cards={cards.home} />
              </dd>
              <dt className={s.insightLabel}>{td("match.live.cards")}</dt>
              <dd className={`${s.insightVal} ${s.insightValAway}`}>
                <CardCountPill cards={cards.away} />
              </dd>
            </div>
            {formations && (
              <div className={s.insightRow}>
                <dd className={`${s.insightVal} ${s.formationVal}`}>
                  {formations.home || "—"}
                </dd>
                <dt className={s.insightLabel}>
                  {td("match.live.formations")}
                </dt>
                <dd
                  className={`${s.insightVal} ${s.insightValAway} ${s.formationVal}`}
                >
                  {formations.away || "—"}
                </dd>
              </div>
            )}
          </dl>
        </section>
      </div>
    </Card>
  );
}

/**
 * A match while it is played: full-width statistics first with a button that slides them left
 * to reveal the live feed ("Fil du match") on the right; below, full-width win probability (3/4)
 * paired with derived live match indicators (1/4). `live`: the state of hooks/useLiveMatch.js.
 */
export default function MatchLive({ match, live, now = null, minMinute = null }) {
  const { t, td } = useI18n();
  const [showTimeline, setShowTimeline] = useState(false);
  const timelineId = useId();
  const lineups = useMatchSection(match, "lineups");
  const names = useMemo(() => {
    const map = new Map();
    for (const side of ["home", "away"])
      for (const list of ["starters", "subs"])
        for (const p of lineups.data?.[side]?.[list] || [])
          if (p.player_id && p.name) map.set(p.player_id, p.name);
    return map;
  }, [lineups.data]);
  const feed = useMemo(() => liveFeed(live, match, names), [live, match, names]);
  const eventCount = useMemo(
    () => feed.filter((row) => !row.marker).length,
    [feed],
  );
  const stats = useMemo(() => liveStatRows(live, match), [live, match]);
  const grouped = useMemo(() => liveStatGroups(stats), [stats]);
  const shootout = useMemo(
    () => liveShootout(live, match, names),
    [live, match, names],
  );
  const status = localizeLiveStatus(
    liveStatus(live, now, { minMinute }),
    t,
    td,
  );
  const rawProb = useMatchWinProbability(match?.id);
  const probChart = useMemo(
    () => probabilityLines(withLive(rawProb, live, match, { now, minMinute })),
    [rawProb, live, match, now, minMinute],
  );
  const insights = useMemo(
    () => liveInsights(live, match, { chart: probChart, lineups: lineups.data }),
    [live, match, probChart, lineups.data],
  );
  if (!status) return null;

  return (
    <div
      className={s.live}
      data-live-view=""
      data-live-tone={status.tone}
      data-timeline-open={showTimeline ? "true" : "false"}
    >
      {shootout && <Shootout shootout={shootout} match={match} />}

      <div
        className={`${s.stage}${showTimeline ? ` ${s.stageOpen}` : ""}`}
        data-live-stage=""
      >
        <Card
          title={td("match.tab.stats")}
          className={s.statsCard}
          action={
            <div className={s.statsActions}>
              <span className={`${s.state} ${s[status.tone]}`}>
                {status.tone !== "over" && <i aria-hidden="true" />}
                {status.clock}
                {status.period && status.period !== status.clock && (
                  <em>{status.period}</em>
                )}
              </span>
              <button
                type="button"
                className={`button ${showTimeline ? "button-primary" : ""} ${s.timelineToggle}`}
                aria-expanded={showTimeline}
                aria-controls={timelineId}
                data-live-timeline-toggle=""
                onClick={() => setShowTimeline((open) => !open)}
              >
                <Icon
                  name={showTimeline ? "panelClose" : "panelOpen"}
                  className={s.toggleIcon}
                />
                <span>
                  {showTimeline
                    ? td("match.live.hideFeed")
                    : td("match.liveFeedTitle")}
                </span>
                {!showTimeline && eventCount > 0 && (
                  <span className={s.eventBadge} aria-hidden="true">
                    {eventCount}
                  </span>
                )}
              </button>
            </div>
          }
        >
          {stats ? (
            <StatRows
              match={match}
              stats={stats}
              possession={grouped.possession}
              groups={grouped.groups}
              wide={!showTimeline}
            />
          ) : (
            <Empty>{td("match.liveStatsEmpty")}</Empty>
          )}
        </Card>

        <div
          id={timelineId}
          className={s.timelinePane}
          aria-hidden={!showTimeline}
          inert={!showTimeline ? true : undefined}
          data-live-timeline=""
        >
          <Card
            title={td("match.liveFeedTitle")}
            className={s.feedCard}
            action={
              <button
                type="button"
                className={`button ${s.timelineClose}`}
                aria-label={td("match.live.closeFeedAria")}
                onClick={() => setShowTimeline(false)}
              >
                <Icon name="close" />
              </button>
            }
          >
            <div className={s.feedScroll}>
              <ol
                className={s.feed}
                aria-live="polite"
                aria-label={td("match.liveFeedAria")}
              >
                {feed.map((row) => (
                  <FeedRow key={row.marker || row.seq} row={row} />
                ))}
              </ol>
            </div>
          </Card>
        </div>
      </div>

      <div
        className={`${s.probRow}${probChart ? "" : ` ${s.probRowSingle}`}`}
        data-live-prob-row=""
      >
        {probChart && (
          <div className={s.probCol}>
            <MatchWinProbability match={match} chart={probChart} />
          </div>
        )}
        <LiveInsightsCard
          match={match}
          insights={insights}
          standalone={!probChart}
        />
      </div>
    </div>
  );
}
