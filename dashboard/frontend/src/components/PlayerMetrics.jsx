import React from "react";
import { Empty } from "./UI.jsx";
import { number, isNumber } from "../services/format.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { t as translateActive } from "../i18n/engine.js";

const PERIOD_KEYS = {
  All: "metrics.period.All",
  FirstHalf: "metrics.period.FirstHalf",
  SecondHalf: "metrics.period.SecondHalf",
  ExtraFirstHalf: "metrics.period.ExtraFirstHalf",
  ExtraSecondHalf: "metrics.period.ExtraSecondHalf",
};
const PERIOD_SHORT_KEYS = {
  All: "metrics.periodShort.All",
  FirstHalf: "metrics.periodShort.FirstHalf",
  SecondHalf: "metrics.periodShort.SecondHalf",
  ExtraFirstHalf: "metrics.periodShort.ExtraFirstHalf",
  ExtraSecondHalf: "metrics.periodShort.ExtraSecondHalf",
};

export const periodLabel = (period, t = translateActive) =>
  PERIOD_KEYS[period] ? t(PERIOD_KEYS[period]) : period;
export const periodShort = (period, t = translateActive) =>
  PERIOD_SHORT_KEYS[period] ? t(PERIOD_SHORT_KEYS[period]) : periodLabel(period, t);

const GROUP_KEYS = {
  top_stats: "metrics.group.top_stats",
  attack: "metrics.group.attack",
  defense: "metrics.group.defense",
  duels: "metrics.group.duels",
  goalkeeping: "metrics.group.goalkeeping",
  passes: "metrics.group.passes",
};
// Source labels are English; unknown ones are shown as provided.
const LABEL_KEYS = {
  "Accurate crosses": "metrics.src.accurateCrosses",
  "Accurate long balls": "metrics.src.accurateLongBalls",
  "Accurate passes": "metrics.passesAccurate",
  "Acted as sweeper": "metrics.src.sweeper",
  "Aerial duels won": "metrics.src.aerialDuelsWon",
  Assists: "metrics.assists",
  "Big chances created": "metrics.bigChancesCreated",
  "Big chances missed": "metrics.src.bigChancesMissed",
  Blocks: "metrics.blocks",
  "Blocked shots": "metrics.src.blockedShots",
  "Chances created": "metrics.chancesCreated",
  "Clearance off the line": "metrics.src.clearanceOffLine",
  Clearances: "metrics.clearances",
  "Conceded penalty": "metrics.src.concededPenalty",
  Corners: "metrics.src.corners",
  "Defensive actions": "metrics.defensiveActions",
  Dispossessed: "metrics.dispossessed",
  "Diving save": "metrics.src.divingSave",
  "Dribbled past": "metrics.src.dribbledPast",
  "Duels lost": "metrics.duelsLost",
  "Duels won": "metrics.duelsWon",
  "Error led to goal": "metrics.src.errorLedToGoal",
  "Expected assists (xA)": "metrics.xa",
  "Expected goals (xG)": "metrics.xg",
  "Expected goals on target (xGOT)": "metrics.xgot",
  "Fouls committed": "metrics.fouls",
  Goals: "metrics.goals",
  "Goals conceded": "metrics.src.goalsConceded",
  "Goals prevented": "metrics.goalsPrevented",
  "Ground duels won": "metrics.src.groundDuelsWon",
  "Headed clearance": "metrics.src.headedClearance",
  "High claim": "metrics.src.highClaim",
  "Hit woodwork": "metrics.src.hitWoodwork",
  Interceptions: "metrics.interceptions",
  "Last man tackle": "metrics.src.lastManTackle",
  "Line breaking passes": "metrics.src.lineBreakingPasses",
  "Minutes played": "metrics.src.minutesPlayed",
  Offsides: "metrics.src.offsides",
  "Own goal": "metrics.src.ownGoal",
  "Passes into final third": "metrics.passesFinalThird",
  "Penalties won": "metrics.src.penaltiesWon",
  Punches: "metrics.src.punches",
  Rating: "metrics.src.rating",
  "Vega grade": "home.colVegaGrade",
  Recoveries: "metrics.recoveries",
  Saves: "metrics.saves",
  "Saves inside box": "metrics.src.savesInsideBox",
  "Shot accuracy": "metrics.src.shotAccuracy",
  "Shots off target": "metrics.src.shotsOffTarget",
  "Shots on target": "metrics.shotsOnTarget",
  "Successful dribbles": "metrics.dribbles",
  Tackles: "metrics.tackles",
  Throws: "metrics.src.throws",
  "Total shots": "metrics.shots",
  Touches: "metrics.touches",
  "Touches in opposition box": "metrics.src.touchesOppBox",
  "Was fouled": "metrics.wasFouled",
  "xG Non-penalty": "metrics.npxg",
  "xGOT faced": "metrics.src.xgotFaced",
};
const HIDDEN = new Set(["Shotmap"]);
const decimalsOf = (stat) =>
  stat.type === "double" ||
  (isNumber(stat.value) && !Number.isInteger(stat.value))
    ? 2
    : 0;
function display(stat, showMissing, t) {
  if (stat?.value == null) return { text: showMissing ? t("metrics.missing") : "—", missing: true };
  if (stat.total != null && isNumber(stat.value) && isNumber(stat.total))
    return {
      text: `${number(stat.value, decimalsOf(stat))}/${number(stat.total, decimalsOf({ value: stat.total }))}`,
      detail:
        stat.total > 0
          ? `${number((stat.value / stat.total) * 100)} %`
          : undefined,
    };
  if (isNumber(stat.value))
    return { text: number(stat.value, decimalsOf(stat)) };
  return { text: String(stat.value) };
}

const DETAIL_ROWS = [
  ["top_stats", "Total shots", "total_shots"],
  ["top_stats", "Expected goals (xG)", "expected_goals"],
  ["attack", "Successful dribbles", "dribbles_succeeded"],
  ["duels", "Was fouled", "was_fouled"],
];

function withMissingRows(groups) {
  const stats = groups.flatMap((group) => Object.values(group.stats || {}));
  // The keeper layout has different shot and duel measures.
  if (stats.some(({ key }) => key === "saves" || key === "goals_conceded")) return groups;
  const byGroup = new Map(groups.map((group) => [group.key, { ...group, stats: { ...group.stats } }]));
  const keys = new Set(stats.map(({ key }) => key));
  for (const [groupKey, label, key] of DETAIL_ROWS) {
    if (keys.has(key)) continue;
    if (!byGroup.has(groupKey)) byGroup.set(groupKey, { key: groupKey, stats: {} });
    byGroup.get(groupKey).stats[label] = { key, stat: { value: null } };
  }
  return [...byGroup.values()];
}

export default function PlayerMetrics({ row, showMissing = false }) {
  const { t } = useI18n();
  if (!row?.stats?.length) return <Empty>{t("metrics.empty")}</Empty>;
  const groups = showMissing ? withMissingRows(row.stats) : row.stats;
  return (
    <div className="source-metric-groups">
      {groups.map((group, index) => {
        const entries = Object.entries(group.stats || {}).filter(
          ([label]) => !HIDDEN.has(label),
        );
        if (!entries.length) return null;
        return (
          <section key={`${group.key}:${index}`}>
            <h3>{GROUP_KEYS[group.key] ? t(GROUP_KEYS[group.key]) : group.title || group.key}</h3>
            <dl className="performance-stat-list">
              {entries.map(([label, item]) => {
                const value = display(item.stat, showMissing, t);
                return (
                  <div key={label} data-metric-key={item.key || label}>
                    <dt>{LABEL_KEYS[label] ? t(LABEL_KEYS[label]) : label}</dt>
                    <dd
                      className={
                        value.missing ? "missing-value" : undefined
                      }
                    >
                      {value.text}
                      {value.detail && <small>{value.detail}</small>}
                    </dd>
                  </div>
                );
              })}
            </dl>
          </section>
        );
      })}
    </div>
  );
}
