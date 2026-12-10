"use client";
/* The overview's « Profil de jeu »: where the player acts, the foot he shoots with
 * and where from (/api/players/{id}/style). */
import React from "react";
import { Skeleton } from "./UI.jsx";
import useVisibleIntent from "../hooks/useVisibleIntent.js";
import { FoldCard } from "./PlayerCareerCards.jsx";
import { usePlayerStyle } from "../services/profile-blocks.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeStyleReadings } from "../i18n/details-client.js";
import s from "./PlayerScout.module.css";

export function PlayStyleCard({ id, season }) {
  const { t, td, locale } = useI18n();
  const [ref, visible] = useVisibleIntent(`play-style:${id}:${season}`, Boolean(id && season));
  const style = usePlayerStyle(id, season, visible);
  const { lines } = localizeStyleReadings(style.value, td, locale);
  return (
    <FoldCard
      title={td("player.style.title")}
      term="Profil de jeu"
      text={td("player.style.sub")}
      sectionRef={ref}
      className={s.styleCard}
    >
      {!visible || style.loading ? (
        <Skeleton label={td("player.style.loading")} lines={3} />
      ) : style.error ? (
        <p className={s.note} role="alert">
          {td("player.style.unavailable")}{" "}
          <button type="button" className={s.retry} onClick={style.retry}>
            {t("errors.retry")}
          </button>
        </p>
      ) : lines.length ? (
        <div className={s.styleLines}>
          {lines.map((line) => (
            <div key={line.key}>
              <strong>{line.title}</strong>
              <p>{line.text}</p>
            </div>
          ))}
        </div>
      ) : (
        <p className={s.note}>{td("player.style.notEnough")}</p>
      )}
    </FoldCard>
  );
}
