"use client";
import React from "react";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { usePlayerSwaps } from "../services/player-swap.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeSwapLine } from "../i18n/details-client.js";
import s from "./PlayerScout.module.css";

/** What the club's league results would become if a compared player played in the page's player's place. */
export default function PlayerSwap({ player, others }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const answers = usePlayerSwaps(f.season, player.id, others.map((other) => other.id));
  const lines = (answers || []).map((ans) => localizeSwapLine(ans, td, t, locale)).filter(Boolean);
  if (!lines.length) return null;
  const club = lines.find((line) => line.club)?.club || null;
  const estimated = lines.some((line) => line.estimate);
  return (
    <section className={s.block}>
      <div className={s.sectionHead}>
        <div>
          <h2>{td("player.swap.title")}</h2>
          <p>
            {td("player.swap.sub", {
              club: club ? td("player.swap.ofClub", { club }) : "",
              player: player.name,
            })}
          </p>
        </div>
      </div>
      <div className={s.slots}>
        {lines.map((line) => (
          <div className={s.slot} key={line.key}>
            <div>
              <strong>{line.title}</strong>
              <small>
                {line.text}
                {line.detail ? ` ${line.detail}` : ""}
              </small>
            </div>
          </div>
        ))}
      </div>
      {estimated && (
        <p className={s.note} style={{ marginTop: 8 }}>
          {td("player.swap.footnote")}
        </p>
      )}
    </section>
  );
}
