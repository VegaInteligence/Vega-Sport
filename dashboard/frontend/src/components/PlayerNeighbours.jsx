"use client";
import React, { useId } from "react";
import Link from "next/link";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { neighbourRows, usePlayerNeighbours } from "../services/player-neighbours.js";
import { Media } from "./UI.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizePositionBucket } from "../i18n/domain.js";
import { formatLocalizedNumber } from "../i18n/formatters.js";
import s from "./PlayerScout.module.css";

/** The players whose season reads the most like this one's, on every statistic at once. */
export default function PlayerNeighbours({ id }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const heading = useId();
  const answer = usePlayerNeighbours(f.season, id);
  const rows = neighbourRows(answer);
  if (!rows.length) return null;
  const rawById = new Map((answer?.similar || []).map((p) => [p.id, p]));
  return (
    <section className={s.card} aria-labelledby={heading}>
      <div className={s.cardHead}>
        <div>
          <h3 id={heading}>{td("player.neighbours.title")}</h3>
          <p>
            {td("player.neighbours.sub", {
              count: formatLocalizedNumber(answer.compared, 0, locale),
            })}
          </p>
        </div>
      </div>
      <ol className={s.partners}>
        {rows.map((player) => {
          const raw = rawById.get(player.id);
          const ctx = raw
            ? [
                raw.team?.name,
                raw.position ? localizePositionBucket(raw.position, t) : null,
                Number.isFinite(raw.score)
                  ? td("player.neighbours.indexTag", { score: Math.round(raw.score) })
                  : null,
              ]
                .filter(Boolean)
                .join(" · ")
            : player.context;
          return (
            <li key={player.id}>
              <Link prefetch={false} href={f.href("/joueurs/", { id: player.id, season: f.season, league: "", q: "" })}>
                <Media name={player.name} url={player.imageUrl} className="player-avatar" />
                <span className={s.partnerText}>
                  <strong>{player.name}</strong>
                  {ctx && <small>{ctx}</small>}
                </span>
                {player.similarity !== null && (
                  <b title={td("player.neighbours.scoreTitle")}>{player.similarity}</b>
                )}
              </Link>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
