import Link from "next/link";
import React, { useMemo } from "react";
import { useFootball } from "../hooks/FootballContext.jsx";
import { playerSearchResults } from "../services/season-player.js";
import { Media } from "./UI.jsx";
import Icon from "./Icon.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";

/** The existing search still filters performances; this is a player-level entry point. */
export default function PlayerSearchResults() {
  const f = useFootball();
  const { t } = useI18n();
  const players = useMemo(
    () => playerSearchResults(f.rows, f.filters.query),
    [f.rows, f.filters.query],
  );
  if (!players.length) return null;
  return (
    <section className="player-search-results" aria-label={t("players.foundHeading")}>
      <h2>{t("players.foundHeading")}</h2>
      <div className="player-search-list">
        {players.map((player) => (
          <Link prefetch={false}
            key={player.id}
            className="player-search-result"
            href={f.href("/joueurs/", { id: player.id, q: "" })}
          >
            <Media
              name={player.name}
              url={player.imageUrl}
              className="player-avatar"
            />
            <span className="player-copy">
              <strong>{player.name}</strong>
              <span className="player-meta">{player.team || t("home.colPlayer")}</span>
            </span>
            <span className="player-search-action">
              {t("players.viewProfile")} <Icon name="arrow" />
            </span>
          </Link>
        ))}
      </div>
      {f.partial && (
        <p className="player-search-loading">
          {t("players.otherCompetitionsLoading")}
        </p>
      )}
    </section>
  );
}
