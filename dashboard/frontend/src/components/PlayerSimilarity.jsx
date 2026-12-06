"use client";
import React, { useMemo } from "react";
import Link from "next/link";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { similarPlayers, SCOUT_METRICS } from "../services/scouting.js";
import { Empty, Media } from "./UI.jsx";
import { BookmarkButton, ComparePlayerButton } from "./ResearchUI.jsx";
import { PercentileBar } from "./PlayerScoutCharts.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeMetricLabel, localizePositionBucket } from "../i18n/domain.js";
import { formatLocalizedNumber } from "../i18n/formatters.js";
import scout from "./PlayerScout.module.css";
export default function PlayerSimilarity({ profile, cohorts }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const similar = useMemo(
    () => similarPlayers(profile, cohorts),
    [profile, cohorts],
  );
  const roleLabel = profile.role?.label
    ? localizePositionBucket(profile.role.label, t)
    : td("player.posPitch.unknown");
  return similar.length ? (
    <>
      <div className={scout.sectionHead}>
        <div>
          <h2 className={scout.similarTitle}>{td("player.tab.similar")}</h2>
          <p className={scout.similarIntro}>
            {td("player.sim.sub", { role: roleLabel, min: cohorts.minMinutes })}
          </p>
        </div>
      </div>
      <div className={scout.similarGrid}>
        {similar.map((item) => {
          const score = Math.round(item.similarity);
          const gap = item.parts.at(-1);
          return (
            <article className={scout.similar} key={item.profile.id}>
              <div className={scout.similarHead}>
                <Media
                  name={item.profile.name}
                  url={item.profile.imageUrl}
                  className="player-avatar"
                />
                <Link prefetch={false}
                  className={scout.similarName}
                  href={f.href("/joueurs/", {
                    id: item.profile.id,
                    q: "",
                    gmin: "",
                    smin: "",
                    stats: "",
                    minutes: "1",
                    playerView: "overview",
                  })}
                >
                  <strong>{item.profile.name}</strong>
                  <small>{item.profile.teams.join(" · ")}</small>
                </Link>
                <span
                  className={scout.similarScore}
                  title={td("player.sim.scoreTitle")}
                >
                  <b>{formatLocalizedNumber(item.similarity, 1, locale)}</b>
                  <small>{td("player.sim.proximity")}</small>
                </span>
              </div>
              <PercentileBar value={score} />
              <div className={scout.similarMeta}>
                <span>
                  <b>{formatLocalizedNumber(item.profile.minutes, 0, locale)}</b>{" "}
                  {td("player.games.colMin").toLowerCase()}
                </span>
                <span>
                  <b>{item.parts.length}</b> {td("player.sim.sharedMetrics")}
                </span>
              </div>
              <div className={scout.tags}>
                {item.parts.slice(0, 3).map((part) => (
                  <span key={part.key}>
                    {localizeMetricLabel(part.key, t, SCOUT_METRICS[part.key].label)}
                  </span>
                ))}
              </div>
              {gap && (
                <p className={scout.gap}>
                  {td("player.sim.mainGap", {
                    label: localizeMetricLabel(gap.key, t, SCOUT_METRICS[gap.key].label),
                    target: formatLocalizedNumber(gap.target, 2, locale),
                    other: formatLocalizedNumber(gap.other, 2, locale),
                  })}
                </p>
              )}
              <div className="research-toolbar">
                <ComparePlayerButton profile={item.profile} season={f.season} />
                <BookmarkButton
                  kind="players"
                  id={item.profile.id}
                  name={item.profile.name}
                  imageUrl={item.profile.imageUrl}
                  season={f.season}
                  compact
                />
              </div>
            </article>
          );
        })}
      </div>
    </>
  ) : (
    <Empty>{td("player.sim.empty")}</Empty>
  );
}
