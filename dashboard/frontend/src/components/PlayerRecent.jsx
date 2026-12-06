"use client";
/* A player of « Compositions » before the kick-off, in his bubble: his last five matches of the season, every club
 * competition, and four figures chosen by his line, then a link to his page (FAILURE_MODES § 71). */
import React from "react";
import Link from "next/link";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { useResource } from "../services/resources.js";
import { readCompact } from "../services/compact-reads.js";
import { LINE_LABEL, readRecent, recentForm, recentKey, recentParams } from "../services/player-recent.js";
import { GRADE_HIGH } from "../services/grades.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import { localizePositionBucket } from "../i18n/domain.js";
import {
  formatDayMonthIso,
  formatLocalizedNumber,
  localizeRecentTileLabel,
} from "../i18n/details-client.js";
import s from "./MatchTabs.module.css";

const tone = (grade) => (grade == null ? "" : grade >= GRADE_HIGH ? s.gradeHigh : grade < 45 ? s.gradeLow : "");

export default function PlayerRecent({ playerId, name, matchId, positionId, season, replaces = null }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const whole = (value) => formatLocalizedNumber(Math.round(value), 0, locale);
  const params = recentParams(f.manifest, playerId, season);
  const read = useResource(
    recentKey(params, matchId),
    ({ signal } = {}) => readRecent((page, options) => readCompact("player", page, options), params, { matchId, signal }),
    Boolean(playerId && season),
  );
  const value = read.value;
  const form = value ? recentForm(value.data || value, { playerId, matchId, positionId }) : null;
  const label = LINE_LABEL[form?.line]
    ? localizePositionBucket(LINE_LABEL[form.line], t)
    : td("player.chart.player");
  const n = form?.matches.length || 0;
  return (
    <div className={s.recent} data-player-recent={playerId}>
      <p className={s.bubbleHead}>
        <span>{name}</span>
        {form?.grade != null && (
          <span className={`${s.grade} ${tone(form.grade)}`} title={td("player.recent.avgTitle")}>
            {whole(form.grade)}
          </span>
        )}
      </p>
      {form ? (
        <p className={s.bubbleNote}>
          {n
            ? td(pluralKey("player.recent.played", n), {
                label,
                count: n,
                minutes: whole(form.minutes),
              })
            : td("player.recent.none", { label })}
        </p>
      ) : (
        <p className={s.bubbleNote}>
          {read.error ? td("player.recent.unavailable") : td("player.recent.loading")}
        </p>
      )}
      {replaces}
      {n > 0 && (
        <ul className={s.recentStrip}>
          {form.matches.map((m) => (
            <li key={m.matchId} data-recent-match={m.matchId}>
              <small>{formatDayMonthIso(m.date, locale)}</small>
              <span className={s.recentComp}>{m.competition}</span>
              <span className={s.recentMinutes}>{m.minutes}′</span>
              <b className={`${s.recentGrade} ${tone(m.grade)}`}>{m.grade == null ? "–" : whole(m.grade)}</b>
            </li>
          ))}
        </ul>
      )}
      {form?.tiles.length > 0 && (
        <dl className={s.recentTiles}>
          {form.tiles.map((tile) => (
            <div key={tile.label}>
              <dt>{localizeRecentTileLabel(tile.label, td, t)}</dt>
              <dd>{tile.value}</dd>
            </div>
          ))}
        </dl>
      )}
      <Link className={s.recentLink} href={f.href("/joueurs/", { id: playerId, season, league: "", q: "" })} prefetch={false}>
        {td("player.recent.seeProfile")}
      </Link>
    </div>
  );
}
