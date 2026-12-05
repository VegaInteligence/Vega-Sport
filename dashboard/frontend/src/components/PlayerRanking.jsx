"use client";
/* Player side of the comparison: the club-level filter of the position
 * cohort and the full ranking behind one indicator. */
import React from "react";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { seasonMetric } from "../services/season-player.js";
import { SCOUT_METRICS } from "../services/scouting.js";
import { percentile } from "../services/player-profile.js";
import { number } from "../services/format.js";
import { RankingDialog } from "./RankingDialog.jsx";
import SettingsPicker from "./SettingsPicker.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeMetricLabel } from "../i18n/domain.js";
import {
  formatLocalizedNumber,
  localizePeerGroup,
} from "../i18n/details-client.js";
import s from "./PlayerRanking.module.css";

/** « Comparer à » in the player's bar: peers from clubs of a comparable level, or
 *  from every club. A segment of the bar's track (§ 87) whose menu holds the two pills. */
export function PlayerLevelGroup({ level, onLevel }) {
  const { td } = useI18n();
  const choices = [
    [true, td("player.rank.comparableLevel")],
    [false, td("player.rank.allClubs")],
  ];
  return (
    <SettingsPicker
      pane="level"
      icon="compare"
      label={td("player.rank.compareTo")}
      text={td("player.rank.compareToText", {
        choice: level
          ? td("player.rank.comparableLevel")
          : td("player.rank.allClubs"),
      })}
      value={String(level)}
      bare
    >
      {(close) => (
        <div
          className="home-settings-seasons"
          role="group"
          aria-label={td("player.rank.levelGroupAria")}
        >
          {choices.map(([value, label]) => (
            <button
              key={String(value)}
              type="button"
              className="home-settings-season"
              aria-pressed={level === value}
              onClick={() => {
                onLevel(value);
                close();
              }}
            >
              {label}
            </button>
          ))}
        </div>
      )}
    </SettingsPicker>
  );
}

/** The level switch's state under the bar while the levels load, fail or leave the
 *  club out. `peers` is levelPeerClubs()'s result, null when the club is outside
 *  the European pool. */
export function PlayerLevelStatus({ level, state, peers, team }) {
  const { td } = useI18n();
  const outside = level && state.status === "ready" && !peers;
  if (!level || (state.status === "ready" && !outside)) return null;
  return (
    <p className={s.summary} role="status">
      {state.status === "loading"
        ? td("player.rank.loadingLevels")
        : state.status === "error"
          ? state.error
          : td("player.rank.outsideTop7", {
              team: team?.name || td("player.rank.hisClub"),
            })}
    </p>
  );
}

/** Every eligible peer behind one indicator, per 90 minutes. */
export function PlayerRankingDialog({ profile, cohorts, metricKey, onClose }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const definition = SCOUT_METRICS[metricKey];
  const cohort = cohorts.groups.get(profile.role?.group);
  const inverted = Boolean(definition?.lowerIsBetter);
  const values = cohort?.distributions[metricKey] || [];
  const entries = (cohort?.profiles || [])
    .map((peer) => ({ peer, metric: seasonMetric(peer, metricKey, "per90") }))
    .filter(
      ({ peer, metric }) =>
        metric.value != null &&
        metric.count === peer.matches &&
        metric.minutes === peer.minutes,
    )
    .sort((a, b) =>
      inverted
        ? a.metric.value - b.metric.value
        : b.metric.value - a.metric.value,
    );
  const rows = entries.map(({ peer, metric }) => {
    const better = entries.filter(({ metric: other }) =>
      inverted ? other.value < metric.value : other.value > metric.value,
    ).length;
    const raw = values.length ? percentile(values, metric.value) : null;
    const formattedVal = definition?.unit
      ? formatLocalizedNumber(metric.value, 1, locale, {
          unit: definition.unit,
        })
      : `${formatLocalizedNumber(metric.value, 2, locale)} / 90`;
    return {
      id: peer.id,
      rank: better + 1,
      name: peer.name,
      imageUrl: peer.imageUrl,
      meta: [
        peer.teams?.join(" · "),
        `${formatLocalizedNumber(peer.minutes, 0, locale)} ${td("player.games.colMin").toLowerCase()}`,
      ]
        .filter(Boolean)
        .join(" · "),
      value: formattedVal,
      centile: raw == null ? null : inverted ? 100 - raw : raw,
      href: f.href("/joueurs/", { id: peer.id, q: "" }),
    };
  });
  const metricLabel = localizeMetricLabel(
    metricKey,
    t,
    definition?.label || metricKey,
  );
  return (
    <RankingDialog
      title={`${metricLabel}${definition?.unit ? "" : " / 90"}`}
      subtitle={td("player.rank.dialogSub", {
        count: rows.length,
        peers: localizePeerGroup(profile.role, td),
        min: cohorts.minMinutes,
      })}
      note={
        inverted ? td("player.rank.lowerBetter") : td("player.rank.bestToWorst")
      }
      rows={rows}
      selfId={profile.id}
      kind="player"
      onClose={onClose}
    />
  );
}
