"use client";
/* The overview's « Profil de jeu » and « Contexte d'équipe »: where the player acts, the foot
 * he shoots with and where from (/api/players/{id}/style), and his club's style as the club
 * page reads it in its league (the same cohort, the same centiles and tags). */
import React, { useMemo } from "react";
import { Skeleton } from "./UI.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import useVisibleIntent from "../hooks/useVisibleIntent.js";
import { FoldCard } from "./PlayerCareerCards.jsx";
import { clubStyles as c, StyleSpectrum, styleTags } from "./ClubScoutUI.jsx";
import { clubLeagues, STYLE_AXES, useLeagueCohort } from "../services/club-scout.js";
import { usePlayerStyle } from "../services/profile-blocks.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import {
  formatLocalizedNumber,
  localizeStyleReadings,
} from "../i18n/details-client.js";
import s from "./PlayerScout.module.css";

const TEAM_AXES = STYLE_AXES.filter((axis) => ["possession", "fieldTilt", "directness", "ppda"].includes(axis.key));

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
          {td("player.style.unavailable")} <button onClick={style.retry}>{t("errors.retry")}</button>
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

export function TeamContextCard({ id, season, team }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const [ref, visible] = useVisibleIntent(`team-context:${id}:${team?.id}:${season}`, Boolean(team?.id && season));
  const league = useMemo(
    () => (team?.id && f.data?.matches ? clubLeagues(f.data, team.id).league || null : null),
    [team?.id, f.data],
  );
  const cohort = useLeagueCohort(visible ? league : null);
  const style = usePlayerStyle(id, season, visible);
  const club = cohort.status === "ready" ? cohort.value.clubs.find((cl) => cl.id === team.id) : null;
  const { passes } = localizeStyleReadings(style.value, td, locale);
  const tags = club ? styleTags(club, td).slice(0, 3) : [];
  return (
    <FoldCard
      sectionRef={ref}
      title={td("player.style.teamCtxTitle")}
      term="Contexte d’équipe"
      text={
        club
          ? td("player.style.teamCtxSub", {
              team: team.name,
              league: league.name,
              count: formatLocalizedNumber(cohort.value.clubs.length, 0, locale),
            })
          : team
            ? td("player.style.styleOfTeam", { team: team.name })
            : td("player.style.styleOfOwnTeam")
      }
    >
      {!team || (!league && f.data?.matches) ? (
        <p className={s.note}>{td("player.style.noLeague")}</p>
      ) : !visible || cohort.status === "loading" || cohort.status === "idle" ? (
        <Skeleton label={td("player.style.loadingTeam")} lines={3} />
      ) : cohort.status === "error" ? (
        <p className={s.note} role="alert">
          {td("player.style.teamUnavailable")}{" "}
          <button type="button" className={s.retry} onClick={cohort.retry}>
            {t("errors.retry")}
          </button>
        </p>
      ) : club ? (
        <>
          {tags.length > 0 && (
            <div className={c.tags} style={{ marginBottom: 12 }}>
              {tags.map((tag) => (
                <span key={tag} className={c.tag}>
                  {tag}
                </span>
              ))}
            </div>
          )}
          <div className={s.teamSpectrum}>
            <StyleSpectrum dossier={cohort.value} club={club} axes={TEAM_AXES} />
          </div>
        </>
      ) : (
        <p className={s.note}>{td("player.style.noAnalysedMatch")}</p>
      )}
      {passes && (
        <p className={s.note} style={{ marginTop: 12 }}>
          <b style={{ color: "var(--ink-strong)" }}>{passes.text}</b>
          {passes.rank ? `, ${passes.rank}` : ""} · {passes.note}.
        </p>
      )}
    </FoldCard>
  );
}
