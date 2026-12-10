"use client";
import React, { useId } from "react";
import Link from "next/link";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { partnerRows, usePassPartners } from "../services/pass-partners.js";
import { Media } from "./UI.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import { formatLocalizedNumber } from "../i18n/formatters.js";
import s from "./PlayerScout.module.css";

/** The team-mates a player exchanged the most passes with over the season. */
export default function PlayerPassPartners({ id }) {
  const f = useFootballData();
  const { td, locale } = useI18n();
  const heading = useId();
  const rows = partnerRows(usePassPartners(f.season, id));
  if (!rows.length) return null;
  return (
    <section className={s.card} aria-labelledby={heading}>
      <div className={s.cardHead}>
        <div>
          <h3 id={heading}>{td("player.partners.title")}</h3>
          <p>{td("player.partners.sub")}</p>
        </div>
      </div>
      <ol className={s.partners}>
        {rows.map((partner) => (
          <li key={partner.id}>
            <Link prefetch={false} href={f.href("/joueurs/", { id: partner.id, season: f.season, league: "", q: "" })}>
              <Media name={partner.name} url={partner.image_url} className="player-avatar" />
              <span className={s.partnerText}>
                <strong>{partner.name}</strong>
                <small>
                  {td(pluralKey("player.partners.detail", partner.matches), {
                    given: formatLocalizedNumber(partner.given, 0, locale),
                    received: formatLocalizedNumber(partner.received, 0, locale),
                    matches: formatLocalizedNumber(partner.matches, 0, locale),
                  })}
                </small>
              </span>
              <b>{formatLocalizedNumber(partner.passes, 0, locale)}</b>
            </Link>
          </li>
        ))}
      </ol>
    </section>
  );
}
