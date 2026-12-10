import React from "react";
import Icon from "./Icon.jsx";
import { Term } from "./Hint.jsx";
import { isNumber } from "../services/format.js";
import { statPercentage, statValue } from "../services/match-data.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeMatchStatLabel } from "../i18n/details-client.js";
/** Two-team comparison rows shared by the match overview and its context. */
const SHARE_KEYS = new Set(["BallPossesion"]);
export function StatRow({ match, stat: s }) {
  const { t, td } = useI18n();
  const home = s.home ?? s.homeValue,
    away = s.away ?? s.awayValue;
  const valid =
    s.reliable !== false &&
    isNumber(home) &&
    isNumber(away) &&
    home >= 0 &&
    away >= 0 &&
    home + away > 0;
  const share = SHARE_KEYS.has(s.key),
    max = Math.max(home, away),
    better = s.lowerIsBetter ? (a, b) => a < b : (a, b) => a > b,
    lead = !valid
      ? null
      : better(home, away)
        ? "home"
        : better(away, home)
          ? "away"
          : "both";
  const value = (side) => (
    <dd
      className={`stat-value ${side}${lead === side || lead === "both" ? " is-lead" : ""}`}
      aria-label={`${match[side].name} : ${statValue(s, side)}${statPercentage(s, side) ? ` (${statPercentage(s, side)})` : ""}`}
    >
      {side === "away" && statPercentage(s, side) && (
        <small>{statPercentage(s, side)}</small>
      )}
      {statValue(s, side)}
      {side === "home" && statPercentage(s, side) && (
        <small>{statPercentage(s, side)}</small>
      )}
    </dd>
  );
  return (
    <div className={`stat-row${share ? " is-share" : ""}`}>
      <dt>
        <Term label={s.label}>{localizeMatchStatLabel(s.label, t, td)}</Term>
        {s.reliable === false && (
          <span title={td("match.unreliableValue")}>
            <Icon name="info" />
          </span>
        )}
      </dt>
      {value("home")}
      {value("away")}
      <dd className={`stat-bars${valid ? "" : " is-empty"}`} aria-hidden="true">
        {share ? (
          <span className="stat-track">
            <i
              className="home"
              style={{ width: valid ? `${(home / (home + away)) * 100}%` : 0 }}
            />
            <i
              className="away"
              style={{ width: valid ? `${(away / (home + away)) * 100}%` : 0 }}
            />
          </span>
        ) : (
          ["home", "away"].map((side) => (
            <span className={`stat-track ${side}`} key={side}>
              <i
                className={
                  lead && lead !== side && lead !== "both" ? "is-trailing" : ""
                }
                style={{
                  width: valid
                    ? `${((side === "home" ? home : away) / max) * 100}%`
                    : 0,
                }}
              />
            </span>
          ))
        )}
      </dd>
    </div>
  );
}
export function StatRows({ match, stats, possession = null, groups = null, wide = false }) {
  const { td } = useI18n();
  if (!groups) {
    return (
      <div className="comparison-stats">
        <div className="comparison-teams">
          <span>
            <i className="team-dot home" />
            {match.home.name}
          </span>
          <span>
            <i className="team-dot away" />
            {match.away.name}
          </span>
        </div>
        <dl className="stat-rows">
          {stats.map((s, i) => (
            <StatRow key={`${s.key}:${i}`} match={match} stat={s} />
          ))}
        </dl>
      </div>
    );
  }
  const multiCol = wide && groups.length > 1;
  return (
    <div
      className={`comparison-stats${multiCol ? " is-wide" : ""}`}
      data-stats-layout={multiCol ? "two-col" : "single"}
    >
      <div className="comparison-teams">
        <span>
          <i className="team-dot home" />
          {match.home.name}
        </span>
        <span>
          <i className="team-dot away" />
          {match.away.name}
        </span>
      </div>
      {possession && (
        <dl className="stat-rows live-stats-possession">
          <StatRow match={match} stat={possession} />
        </dl>
      )}
      {groups.length > 0 && (
        <div className={`live-stats-groups${multiCol ? " is-two-col" : ""}`}>
          {groups.map((group) => (
            <section className="live-stats-group" key={group.key}>
              {groups.length > 1 && (
                <h3 className="live-stats-group-title">{td(group.titleKey)}</h3>
              )}
              <dl className="stat-rows">
                {group.rows.map((s, i) => (
                  <StatRow key={`${s.key}:${i}`} match={match} stat={s} />
                ))}
              </dl>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
