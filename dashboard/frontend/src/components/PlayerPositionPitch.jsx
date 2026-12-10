import React from "react";
import ObservedValue from "./PlayerObservedValue.jsx";
import styles from "./PlayerPositionPitch.module.css";
import { Term } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizePositionBucket } from "../i18n/domain.js";
import {
  formatLocalizedNumber,
  localizePositionCode,
} from "../i18n/details-client.js";

export default function PlayerPositionPitch({ positions = [] }) {
  const { t, td, locale } = useI18n();
  const mapped = positions.filter(
    (position) => Number.isFinite(position.x) && Number.isFinite(position.y),
  );
  return (
    <section
      className={styles.card}
      aria-labelledby="player-position-pitch-title"
    >
      <div className={styles.heading}>
        <h4 id="player-position-pitch-title">{td("player.posPitch.title")}</h4>
        <p>{td("player.posPitch.sub")}</p>
      </div>
      {positions.length ? (
        <div className={styles.content}>
          <div className={styles.pitchWrap}>
            <div className={styles.direction} aria-hidden="true">
              {td("player.posPitch.attack")}
            </div>
            <div
              className={styles.pitch}
              role="img"
              aria-label={td("player.posPitch.aria")}
            >
              <svg
                className={styles.markings}
                viewBox="0 0 100 140"
                preserveAspectRatio="none"
                aria-hidden="true"
              >
                <rect x="5" y="4" width="90" height="132" />
                <path d="M5 70 H95 M25 4 V23 H75 V4 M36 4 V12 H64 V4 M25 136 V117 H75 V136 M36 136 V128 H64 V136" />
                <circle cx="50" cy="70" r="12" />
                <circle cx="50" cy="70" r="0.8" className={styles.spot} />
                <circle cx="50" cy="17" r="0.8" className={styles.spot} />
                <circle cx="50" cy="123" r="0.8" className={styles.spot} />
              </svg>
              {mapped.map((position) => (
                <div
                  key={position.key}
                  className={styles.marker}
                  data-scored={position.goals.value > 0 ? "true" : undefined}
                  style={{ left: `${position.x}%`, top: `${position.y}%` }}
                >
                  <span className={styles.markerLabel}>
                    {localizePositionCode(position.shortLabel || position.key, td)}
                  </span>
                  <strong>
                    <ObservedValue
                      {...position.goals}
                      total={position.matches}
                    />
                  </strong>
                </div>
              ))}
              {!mapped.length && (
                <p className={styles.pitchEmpty}>
                  {td("player.posPitch.pitchEmpty")}
                </p>
              )}
            </div>
          </div>
          <div className={styles.list}>
            <div className={styles.tableScroll}>
              <table aria-label={td("player.posPitch.tableAria")}>
                <thead>
                  <tr>
                    <th scope="col"><Term label="Poste">{td("player.bio.position")}</Term></th>
                    <th scope="col"><Term label="Matchs">{td("player.tab.games")}</Term></th>
                    <th scope="col"><Term label="Buts">{t("metrics.goals")}</Term></th>
                    <th scope="col"><Term label="Passes déc.">{td("player.recent.tile.assistsShort")}</Term></th>
                  </tr>
                </thead>
                <tbody>
                  {positions.map((position) => (
                    <tr key={position.key}>
                      <th scope="row">
                        <span className={styles.rowLabel}>
                          {position.label === "Poste inconnu"
                            ? td("player.posPitch.unknown")
                            : localizePositionBucket(position.label, t)}
                        </span>
                      </th>
                      <td>{formatLocalizedNumber(position.matches, 0, locale)}</td>
                      <td>
                        <ObservedValue
                          {...position.goals}
                          total={position.matches}
                        />
                      </td>
                      <td>
                        <ObservedValue
                          {...position.assists}
                          total={position.matches}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      ) : (
        <p className={styles.empty}>
          {td("player.posPitch.empty")}
        </p>
      )}
    </section>
  );
}
