"use client";
import { Skeleton } from "./UI.jsx";
import React, { useId, useMemo } from "react";
import { useFootballData } from "../hooks/FootballContext.jsx";
import useCompactRead from "../hooks/useCompactRead.js";
import useVisibleIntent from "../hooks/useVisibleIntent.js";
import {
  compactGeneration,
  supportsCompactRead,
} from "../services/compact-reads.js";
import { number } from "../services/format.js";
import { HeatmapPitch } from "./PlayerScoutCharts.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import { formatLocalizedNumber } from "../i18n/formatters.js";
import s from "./PlayerScout.module.css";

export default function PlayerPresenceCard({ id, rows }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const heading = useId();
  const matches = useMemo(
    () =>
      [
        ...new Set(
          rows
            .filter(
              (row) =>
                row.playerId === id &&
                (row.minutes == null || row.minutes > 0) &&
                /^m_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(row.matchId),
            )
            .map((row) => row.matchId),
        ),
      ]
        .sort()
        .join(","),
    [id, rows],
  );
  const meta = f.data?.meta;
  const generation = compactGeneration(f.manifest);
  const ready =
    Boolean(matches) &&
    supportsCompactRead(f.manifest, "presence") &&
    meta?.complete === true &&
    meta.actor?.kind === "player" &&
    meta.actor.id === id &&
    meta.currentSeason === f.season &&
    meta.generation === generation;
  const [ref, visible] = useVisibleIntent(
    `${id}:${f.season}:${matches}`,
    ready,
  );
  const presence = useCompactRead(
    "presence",
    { player: id, season: f.season, matches, generation },
    { enabled: visible, refreshManifest: f.refreshManifest },
  );
  const data = ready ? presence.value?.data : null;
  const singleMatch = data?.requested === 1;
  let content = (
    <p className={s.note}>
      {data?.requested
        ? singleMatch
          ? td("player.presence.noneMatch")
          : td("player.presence.noneChecked", {
              count: formatLocalizedNumber(data.requested, 0, locale),
            })
        : td("player.presence.noneScope")}
    </p>
  );
  if (data?.cells?.length) {
    const grid = Array.from({ length: data.width }, () =>
      Array(data.length).fill(0),
    );
    for (const [x, y, actions] of data.cells) grid[y][x] = actions;
    content = (
      <>
        <HeatmapPitch grid={grid} />
        <p className={s.note} style={{ marginTop: 12 }}>
          {td(pluralKey("player.presence.actions", data.actions), {
            count: formatLocalizedNumber(data.actions, 0, locale),
          })}{" "}
          ·{" "}
          {td(pluralKey("player.presence.covered", data.requested), {
            covered: formatLocalizedNumber(data.covered, 0, locale),
            requested: formatLocalizedNumber(data.requested, 0, locale),
          })}
        </p>
      </>
    );
  } else if (ready && presence.error) {
    content = (
      <p className={s.note} role="alert">
        {td("player.presence.unavailable")}{" "}
        <button onClick={presence.retry}>{t("errors.retry")}</button>
      </p>
    );
  } else if (ready && !data) {
    content = <Skeleton label={td("player.presence.loading")} lines={2} />;
  }
  return (
    <section className={s.card} ref={ref} aria-labelledby={heading}>
      <div className={s.cardHead}>
        <div>
          <h3 id={heading}>{td("player.presence.title")}</h3>
          <p>{td("player.presence.sub")}</p>
        </div>
      </div>
      {content}
    </section>
  );
}
