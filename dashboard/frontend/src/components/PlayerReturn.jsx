"use client";
import React, { useId } from "react";
import { usePlayerReturn } from "../services/player-return.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeReturnSummary } from "../i18n/details-client.js";
import s from "./PlayerScout.module.css";

/** Shown while a player is coming back from an absence: how long, and his playing time since. */
export default function PlayerReturn({ id }) {
  const { t, td, locale } = useI18n();
  const heading = useId();
  const summary = localizeReturnSummary(usePlayerReturn(id), td, t, locale);
  if (!summary) return null;
  return (
    <section className={s.card} aria-labelledby={heading}>
      <div className={s.cardHead}>
        <div>
          <h3 id={heading}>{td("player.return.title")}</h3>
          <p>{summary.headline}</p>
        </div>
      </div>
      <p className={s.note}>
        {summary.since}
        {summary.base && ` ${summary.base}`}
      </p>
    </section>
  );
}
