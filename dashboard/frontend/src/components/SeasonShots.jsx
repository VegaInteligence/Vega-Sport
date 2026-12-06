"use client";

import React, { useMemo, useState } from "react";
import Link from "next/link";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { isNumber } from "../services/format.js";
import { shotOutcome, shotPosition, strikeQuality } from "../services/season-shots.js";
import Icon from "./Icon.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import {
  formatLocalizedNumber,
  formatShortIsoDate,
  localizeShotOutcome,
} from "../i18n/details-client.js";
import styles from "./SeasonShots.module.css";

const PITCH_LENGTH = 105;
const PITCH_WIDTH = 68;
const HALF_PITCH = PITCH_LENGTH / 2;
const FILTERS = [
  { value: "all", key: "player.shots.filterAll", color: styles.all },
  { value: "But", key: "player.shots.filterGoal", color: styles.goal },
  { value: "Cadré sans but", key: "player.shots.filterTarget", color: styles.target },
  { value: "Non cadré", key: "player.shots.filterMiss", color: styles.miss },
  { value: "Bloqué", key: "player.shots.filterBlocked", color: styles.blocked },
  { value: "Poteau", key: "player.shots.filterPost", color: styles.post },
  {
    value: "Contre son camp",
    key: "player.shots.filterOwn",
    color: styles.own,
    optional: true,
  },
  {
    value: "Résultat inconnu",
    key: "player.shots.filterUnknown",
    color: styles.unknown,
    optional: true,
  },
];
const COLORS = new Map(FILTERS.map(({ value, color }) => [value, color]));
const distanceLabel = (pos, locale) =>
  pos?.distance != null
    ? `${formatLocalizedNumber(pos.distance, 1, locale)} m`
    : "—";
const minuteLabel = (minute, locale) =>
  isNumber(minute) ? `${formatLocalizedNumber(minute, 0, locale)}′` : "";

function PitchEnd() {
  return (
    <>
      <path
        className={styles.stripes}
        d="M0 3.75h68M0 18.75h68M0 33.75h68M0 48.75h68"
      />
      <path
        className={styles.lines}
        d="M13.84 0v16.5h40.32V0M24.84 0v5.5h18.32V0M26.69 16.5a9.15 9.15 0 0 0 14.62 0M30.34 0v-2h7.32v2"
      />
      <circle className={styles.pitchSpot} cx="34" cy="11" r=".23" />
    </>
  );
}

function ShotMap({
  placed,
  selected,
  count,
  directionKnown,
  halfPitch,
  select,
}) {
  const { td, locale } = useI18n();
  const depth = halfPitch ? HALF_PITCH : PITCH_LENGTH;
  const keyboardShot = selected?.point ? selected : placed[0];
  const selectedPoint = selected?.point;
  return (
    <figure className={styles.figure}>
      <div className={styles.pitchHeader}>
        <span>{halfPitch ? td("player.shots.halfPitch") : td("player.shots.fullPitch")}</span>
        {directionKnown ? (
          <span className={styles.direction}>
            {td("player.shots.attackedGoal")} <Icon name="arrow" />
          </span>
        ) : (
          placed.length > 0 && <span>{td("player.shots.dirUnknown")}</span>
        )}
      </div>
      <div className={styles.plot}>
        <svg
          className={styles.pitch}
          viewBox={`-3 -4 ${PITCH_WIDTH + 6} ${depth + 8}`}
          role="group"
          aria-label={td("player.stats.shotMapTitle")}
        >
          <desc>{td("player.shots.kbDesc")}</desc>
          <g aria-hidden="true">
            <rect className={styles.field} width={PITCH_WIDTH} height={depth} />
            <PitchEnd />
            {halfPitch ? (
              <path
                className={styles.lines}
                d="M24.85 52.5a9.15 9.15 0 0 1 18.3 0"
              />
            ) : (
              <>
                <g transform="translate(0 105) scale(1 -1)">
                  <PitchEnd />
                </g>
                <path className={styles.lines} d="M0 52.5h68" />
                <circle className={styles.lines} cx="34" cy="52.5" r="9.15" />
              </>
            )}
            <circle className={styles.pitchSpot} cx="34" cy="52.5" r=".23" />
            <rect className={styles.lines} width={PITCH_WIDTH} height={depth} />
          </g>
          {placed.map((entry, index) => {
            const { key, shot, outcome, pos, point } = entry;
            const label = [
              shot.date && formatShortIsoDate(shot.date, locale),
              minuteLabel(shot.minute, locale),
              localizeShotOutcome(outcome, td),
              pos.distance != null &&
                td("player.shots.distFromGoal", { dist: distanceLabel(pos, locale) }),
              isNumber(shot.xg) && `xG ${formatLocalizedNumber(shot.xg, 2, locale)}`,
            ]
              .filter(Boolean)
              .join(" · ");
            return (
              <g
                key={key}
                className={`${styles.marker} ${COLORS.get(outcome)}`}
                role="button"
                tabIndex={keyboardShot === entry ? 0 : -1}
                aria-label={label}
                aria-pressed={selected === entry}
                onPointerEnter={(event) => {
                  if (event.pointerType !== "touch") select(entry);
                }}
                onFocus={() => select(entry)}
                onClick={() => select(entry)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    select(entry);
                  }
                  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
                    event.preventDefault();
                    const step = event.key === "ArrowLeft" ? -1 : 1;
                    const markers =
                      event.currentTarget.ownerSVGElement.querySelectorAll(
                        '[role="button"]',
                      );
                    markers[index + step]?.focus();
                  }
                }}
              >
                <circle
                  className={styles.hit}
                  cx={point.cx}
                  cy={point.cy}
                  r="2.7"
                />
                <circle className={styles.dot} {...point} />
              </g>
            );
          })}
          {selectedPoint && (
            <g
              className={COLORS.get(selected.outcome)}
              pointerEvents="none"
              aria-hidden="true"
            >
              <circle
                className={styles.halo}
                cx={selectedPoint.cx}
                cy={selectedPoint.cy}
                r={selectedPoint.r + 0.82}
              />
              <circle className={styles.dot} {...selectedPoint} />
            </g>
          )}
        </svg>
        {!placed.length && (
          <p className={styles.plotEmpty}>
            {count
              ? td("player.shots.noPositions")
              : td("player.shots.noForOutcome")}
          </p>
        )}
      </div>
      <figcaption>
        {placed.length < count && (
          <span>
            {td("player.shots.placedCount", {
              placed: formatLocalizedNumber(placed.length, 0, locale),
              count: formatLocalizedNumber(count, 0, locale),
            })}
          </span>
        )}
        {placed.length > 0 && <span>{td("player.shots.sizeByXg")}</span>}
      </figcaption>
    </figure>
  );
}

function ShotDetail({ selected }) {
  const f = useFootballData();
  const { td, locale } = useI18n();
  const shot = selected?.shot;
  const match =
    shot?.matchId && f.data.matches.find(({ id }) => id === shot.matchId);
  const matchLabel =
    match?.home?.name && match.away?.name
      ? `${match.home.name} – ${match.away.name}`
      : null;
  return (
    <aside className={styles.inspector} aria-label={td("player.shots.detailAria")}>
      {shot ? (
        <>
          <div className={styles.event}>
            <div className={styles.outcome}>
              <span
                className={`${styles.swatch} ${COLORS.get(selected.outcome)}`}
                aria-hidden="true"
              />
              <strong>{localizeShotOutcome(selected.outcome, td)}</strong>
            </div>
            {minuteLabel(shot.minute, locale) && (
              <span className={styles.minute}>{minuteLabel(shot.minute, locale)}</span>
            )}
          </div>
          <div className={styles.match}>
            {matchLabel && <strong>{matchLabel}</strong>}
            <span>{formatShortIsoDate(shot.date, locale)}</span>
          </div>
          <dl className={styles.metrics}>
            <div>
              <dt>{td("player.shots.distToGoal")}</dt>
              <dd>{distanceLabel(selected.pos, locale)}</dd>
            </div>
            <div>
              <dt>{td("player.shots.shotXg")}</dt>
              <dd>{formatLocalizedNumber(shot.xg, 2, locale)}</dd>
            </div>
          </dl>
          {shot.matchId && (
            <Link
              className={styles.matchLink}
              href={f.href("/matchs/", {
                id: shot.matchId,
                competition: shot.leagueId,
                sourceSeason: shot.season,
              })}
              prefetch={false}
            >
              {td("player.shots.seeMatch")} <Icon name="arrow" />
            </Link>
          )}
        </>
      ) : (
        <p className={styles.positionNote}>
          {td("player.shots.hoverHint")}
        </p>
      )}
    </aside>
  );
}

export default function SeasonShots({
  shots: sourceShots,
  title,
  legacyPitchApi = false,
}) {
  const { t, td, locale } = useI18n();
  const heading = title || td("player.shots.defaultTitle");
  const shots = useMemo(
    () =>
      sourceShots.map((source, index) => {
        const shot =
          legacyPitchApi && !source.coordinateFrame && !source.coordinate_frame
            ? { ...source, coordinateFrame: "acting_ltr" }
            : source;
        const pos = shotPosition(shot);
        return {
          key: `${shot.matchId}:${shot.id || index}`,
          shot,
          pos,
          outcome: shotOutcome(shot),
          point: pos && {
            cx: pos.y * PITCH_WIDTH,
            cy: (1 - pos.x) * PITCH_LENGTH,
            r: isNumber(shot.xg)
              ? 0.68 + 0.92 * Math.sqrt(Math.max(0, Math.min(1, shot.xg)))
              : 0.76,
          },
        };
      }),
    [sourceShots, legacyPitchApi],
  );
  const [filter, setFilter] = useState("all");
  const [selectedKey, setSelectedKey] = useState(null);
  if (!shots.length)
    return (
      <section className={styles.shots} aria-label={heading}>
        <h3>{heading}</h3>
        <p className={styles.positionNote}>
          {td("player.shots.noneInScope")}
        </p>
      </section>
    );

  const observed = new Set(shots.map(({ outcome }) => outcome));
  const availableFilters = FILTERS.filter(
    ({ value, optional }) => !optional || observed.has(value),
  );
  const active = availableFilters.some(({ value }) => value === filter)
    ? filter
    : "all";
  const filtered =
    active === "all"
      ? shots
      : shots.filter(({ outcome }) => outcome === active);
  const select = ({ key }) => setSelectedKey(key);
  const positioned = shots.filter(({ point }) => point);
  const placed =
    active === "all" ? positioned : filtered.filter(({ point }) => point);
  const selected = placed.find(({ key }) => key === selectedKey);
  const directionKnown =
    positioned.length > 0 && positioned.every(({ pos }) => pos.verified);
  const halfPitch =
    directionKnown && positioned.every(({ pos }) => pos.x >= 0.5);
  const goals = filtered.filter(({ outcome }) => outcome === "But").length;
  const xgEligible = filtered.filter(({ shot }) => !shot.isOwnGoal);
  const knownXg = xgEligible.filter(({ shot }) => isNumber(shot.xg));
  const totalXg = knownXg.length
    ? knownXg.reduce((total, { shot }) => total + shot.xg, 0)
    : null;
  const strike = strikeQuality(filtered.map(({ shot }) => shot));
  const hasDistance = positioned.some(({ pos }) => pos.distance != null);
  const usesReferencePitch = positioned.some(
    ({ pos }) => pos.distance != null && pos.approximate,
  );

  return (
    <section className={styles.shots} aria-label={heading}>
      <div className={styles.heading}>
        <h3>{heading}</h3>
        <dl className={styles.totals} aria-label={td("player.shots.totalsAria")}>
          <div>
            <dt>{t("metrics.shots")}</dt>
            <dd>{formatLocalizedNumber(filtered.length, 0, locale)}</dd>
          </div>
          <div>
            <dt>{t("home.goals")}</dt>
            <dd>{formatLocalizedNumber(goals, 0, locale)}</dd>
          </div>
          <div>
            <dt>{td("player.shots.cumulXg")}</dt>
            <dd>{formatLocalizedNumber(totalXg, 2, locale)}</dd>
            {knownXg.length < xgEligible.length && (
              <small>
                {td("player.shots.recordedCount", {
                  known: knownXg.length,
                  total: xgEligible.length,
                })}
              </small>
            )}
          </div>
          {strike && (
            <div title={td("player.shots.strikeTitle")}>
              <dt>{td("player.shots.postShot")}</dt>
              <dd>
                {formatLocalizedNumber(strike.value, 2, locale, { signed: true })}
              </dd>
              <small>
                {td("player.shots.xgotSub", {
                  count: formatLocalizedNumber(strike.onTarget, 0, locale),
                })}
              </small>
            </div>
          )}
        </dl>
      </div>
      <div
        className={styles.filters}
        role="group"
        aria-label={td("player.shots.filterAria")}
      >
        {availableFilters.map(({ value, key, color }) => (
          <button
            className={styles.filter}
            key={value}
            type="button"
            aria-pressed={active === value}
            onClick={() => setFilter(value)}
          >
            <span className={`${styles.swatch} ${color}`} aria-hidden="true" />
            <span className={styles.filterLabel}>{td(key)}</span>
          </button>
        ))}
      </div>
      <div className={styles.layout}>
        <ShotMap
          placed={placed}
          selected={selected}
          count={filtered.length}
          directionKnown={directionKnown}
          halfPitch={halfPitch}
          select={select}
        />
        {placed.length > 0 && <ShotDetail selected={selected} />}
      </div>
      {hasDistance && (
        <p className={styles.note}>
          {td("player.shots.distNote")}
          {usesReferencePitch && td("player.shots.refPitch")}
        </p>
      )}
    </section>
  );
}
