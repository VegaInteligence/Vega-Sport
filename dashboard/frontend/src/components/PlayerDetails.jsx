import "../player-performance.css";
import Link from "next/link";
import React, { Suspense, lazy, useMemo, useState } from "react";
import Icon from "./Icon.jsx";
import { useFootball } from "../hooks/FootballContext.jsx";
import { isNumber } from "../services/format.js";
import { Modal, Media, Segments, Skeleton } from "./UI.jsx";
import { GRADE_HIGH, GRADE_LOW, matchGrade10 } from "../services/grades.js";
import PlayerData from "./PlayerData.jsx";
import MessiGoats from "./MessiGoats.jsx";
import {
  keyFigures,
  matchGradeRank,
  MIN_PEER_MINUTES,
  performanceProfile,
  positionOf,
  PROFILE_METRICS,
} from "../services/player-profile.js";
import { finishedReadAppearances } from "../services/season-player.js";
import { Term } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal } from "../i18n/engine.js";
import { localizeMetricLabel, localizePositionBucket } from "../i18n/domain.js";
import {
  formatLocalizedNumber,
  formatShortIsoDate,
  localizePeerGroup,
  localizePlayerFamily,
} from "../i18n/details-client.js";
// His match (moments, shots, activity zone) is read only once a dialog opens.
const PlayerMatchSections = lazy(() => import("./PlayerMatchSections.jsx"));
/** True on the page of that very match, where « Voir le match » would lead nowhere. */
const onMatchPage = (matchId) =>
  typeof window !== "undefined" &&
  /^\/matchs\/?$/.test(window.location.pathname) &&
  new URLSearchParams(window.location.search).get("id") === matchId;
export const metrics = [
  ["minutes", "Minutes"],
  ["grade", "Note /10"],
  ["goals", "Buts"],
  ["assists", "Passes décisives"],
  ["xg", "xG"],
  ["xa", "xA"],
  ["shots", "Tirs"],
  ["chancesCreated", "Occasions créées"],
  ["passesAccurate", "Passes réussies"],
  ["passesAttempted", "Passes tentées"],
  ["touches", "Ballons touchés"],
  ["defensiveActions", "Actions défensives"],
  ["interceptions", "Interceptions"],
  ["duelsWon", "Duels gagnés"],
  ["saves", "Arrêts"],
  ["goalsPrevented", "Buts évités"],
];
const PROFILE_LABEL_TO_KEY = Object.fromEntries(
  Object.entries(PROFILE_METRICS).map(([key, [, label]]) => [label, key]),
);
function localizeProfileMetric(key, fallback, t, td, short = false) {
  if (key === "minutes") return t("report.minutes");
  if (key === "grade") return t("common.matchGrade");
  if (key === "xg") return short ? td("player.metricShort.xg") : td("player.metricShort.xgFull");
  if (key === "xa") return short ? td("player.metricShort.xa") : td("player.metricShort.xaFull");
  if (key === "duelRate") return td("player.metricShort.duelRateFull");
  if (key === "touchesBox") return td("player.metricShort.touchesBox");
  return localizeMetricLabel(key, t, fallback);
}
const tier = (p) =>
  p >= 90 ? "is-elite" : p >= 70 ? "is-strong" : p >= 40 ? "is-mid" : "is-low";
const figure = (value, decimals, unit = "", locale = "fr-FR") =>
  isNumber(value)
    ? formatLocalizedNumber(value, decimals, locale, { unit: unit.trim() })
    : "—";
function ProfileSection({ section, peers }) {
  const { t, td, locale } = useI18n();
  return (
    <section className="pc-section">
      <h4>{localizePlayerFamily(section.title, td, section.title)}</h4>
      <ul>
        {section.metrics.map((m) => (
          <li key={m.key}>
            <span className="pc-metric-label">
              {localizeProfileMetric(m.key, m.label, t, td)}
            </span>
            <strong className="pc-metric-value">
              {figure(m.value, m.decimals, m.unit, locale)}
            </strong>
            <span
              className={`pc-bar ${m.percentile == null ? "is-empty" : tier(m.percentile)}`}
              title={
                m.percentile == null
                  ? td("player.dialog.pctUnavailable")
                  : td("player.dialog.abovePeers", { pct: m.percentile, peers })
              }
            >
              <i style={{ width: `${m.percentile ?? 0}%` }} />
            </span>
            <span
              className={`pc-pct ${m.percentile == null ? "" : tier(m.percentile)}`}
            >
              {m.percentile ?? "—"}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}
export function PlayerDialog() {
  const f = useFootball(),
    { t, td, lang, locale } = useI18n(),
    [view, setView] = useState("overview"),
    remote = f.performanceSummary,
    row = remote ? remote.value?.data.row : f.byAppearance.get(f.player),
    appearances = f.performanceData.appearances;
  // The opened performance is shown whatever its match's status, and ranked among the season's
  // finished performances (VI-23 stage 7, §16.1); its match rank reads every observation.
  const peers = useMemo(
    () => (f.compactMode ? [] : finishedReadAppearances(f.performanceData)),
    [f.compactMode, f.performanceData],
  );
  const profile = useMemo(
      () =>
        remote
          ? remote.value?.data.profile
          : row
            ? performanceProfile(row, peers)
            : null,
      [row, peers, remote],
    ),
    rank = useMemo(
      () =>
        remote
          ? remote.value?.data.rank
          : row && !f.compactMode
            ? matchGradeRank(row, appearances)
            : null,
      [row, appearances, remote, f.compactMode],
    );
  if (!row && f.player && f.deferredPerformance) {
    const state = f.deferredPerformance;
    if (state.loading)
      return (
        <Modal title={td("player.dialog.title")} onClose={() => f.setPlayer(null)}>
          <Skeleton label={td("player.dialog.loading")} lines={2} />
        </Modal>
      );
    return (
      <Modal title={td("player.dialog.title")} onClose={() => f.setPlayer(null)}>
        <div role="alert">
          {state.error || td("player.dialog.unavailable")}
          {state.error && <button onClick={state.retry}>{t("errors.retry")}</button>}
        </div>
      </Modal>
    );
  }
  if (!row) return null;
  const match =
    remote?.value?.data.match ||
    f.performanceData.matches.find((m) => m.id === row.matchId);
  const competition =
    remote?.value?.data.competition ||
    f.performanceData.competitions.find((c) => c.id === row.leagueId);
  const line = positionOf(row);
  const close = () => f.setPlayer(null);
  const role =
    row.starter === true
      ? td("player.phys.starter")
      : row.starter === false
        ? td("player.dialog.subIn")
        : td("player.dialog.appearance");
  const peersLabel = localizePeerGroup(profile?.line, td);
  return (
    <Modal
      title={row.name}
      onClose={close}
      className="player-performance"
      header={
        <div className="pc-head">
          <div className="pc-hero">
            <Media
              name={row.name}
              url={row.imageUrl}
              className="player-avatar pc-portrait"
            />
            <div className="pc-identity">
              <h2>{row.name}</h2>
              <p className="pc-meta">
                <span className="pc-club">
                  <span>{td("player.dialog.clubInMatch")}</span>
                  {match && (
                    <Media
                      name={row.team}
                      url={
                        (match.home.id === row.teamId ? match.home : match.away)
                          .imageUrl
                      }
                    />
                  )}
                  {row.team}
                </span>
                {line && <span>{localizePositionBucket(line.label, t)}</span>}
                {row.shirtNumber && (
                  <span>{td("player.dialog.shirtNo", { num: row.shirtNumber })}</span>
                )}
              </p>
            </div>
            {isNumber(row.grade) && (
              <div
                className={`pc-rating${row.grade >= GRADE_HIGH ? " is-high" : row.grade < GRADE_LOW ? " is-low" : ""}`}
                title={td("player.dialog.gradeTitle")}
              >
                <strong>{formatLocalizedNumber(matchGrade10(row.grade), 1, locale)}</strong>
                <span>{t("common.matchGrade")}</span>
                {rank && rank.total > 1 && (
                  <small>
                    {rank.rank === 1
                      ? td("player.dialog.bestGrade")
                      : td("player.dialog.nthGrade", {
                          rank: formatOrdinal(rank.rank, lang),
                          total: rank.total,
                        })}
                  </small>
                )}
              </div>
            )}
          </div>
          {match && (
            <div className="pc-fixture">
              <span className="pc-fixture-competition">
                {competition && (
                  <Media name={competition.name} url={competition.imageUrl} />
                )}
                {row.league}
                <span>{formatShortIsoDate(row.date, locale)}</span>
              </span>
              <span className="pc-fixture-score">
                {[match.home, match.away].map((team, i) => (
                  <React.Fragment key={team.id}>
                    {i === 1 && (
                      <b>
                        {formatLocalizedNumber(match.home.score, 0, locale)}
                        <i>–</i>
                        {formatLocalizedNumber(match.away.score, 0, locale)}
                      </b>
                    )}
                    <span
                      className={`pc-fixture-team${team.id === row.teamId ? " is-own" : ""}${i ? " away" : ""}`}
                    >
                      <Media name={team.name} url={team.imageUrl} />
                      {team.name}
                    </span>
                  </React.Fragment>
                ))}
              </span>
              <span className="pc-fixture-role">
                {role}
                {isNumber(row.minutes) && (
                  <b>{formatLocalizedNumber(row.minutes, 0, locale)} {lang === "ru" ? "мин" : "min"}</b>
                )}
              </span>
            </div>
          )}
        </div>
      }
      footer={
        <>
          <button
            className="button button-secondary"
            onClick={() => f.toggle(row.id)}
          >
            <Icon name={f.comparison.includes(row.id) ? "check" : "players"} />
            {f.comparison.includes(row.id)
              ? td("player.dialog.removeCompare")
              : td("player.dialog.comparePlayer")}
          </button>
          <div className="performance-links">
            <Link prefetch={false}
              className={`button ${onMatchPage(row.matchId) ? "button-primary" : "button-ghost"}`}
              href={f.href("/joueurs/", { id: row.playerId, q: "" })}
              onClick={close}
            >
              {td("player.dialog.playerProfile")}
            </Link>
            {!onMatchPage(row.matchId) && (
              <Link prefetch={false}
                className="button button-primary"
                href={f.href("/matchs/", { id: row.matchId })}
                onClick={close}
              >
                {td("player.shots.seeMatch")}
                <Icon name="arrow" />
              </Link>
            )}
          </div>
        </>
      }
    >
      <MessiGoats id={row.playerId} />
      <div className="pc-tabs">
        <Segments
          label={td("player.dialog.viewAria")}
          value={view}
          onChange={setView}
          items={[
            ["overview", td("player.dialog.overview")],
            ["stats", td("player.dialog.allStats")],
          ]}
        />
      </div>
      {!row.statsReliable && (
        <p role="status" className="notice notice-warning">
          {td("player.dialog.inconsistent")}
        </p>
      )}
      {view !== "overview" ? (
        <PlayerData key={row.id} row={row} match={match} />
      ) : (
        <>
          <dl className="pc-figures">
            {keyFigures(row).map((k) => (
              <div key={k.key}>
                <dt>{localizeProfileMetric(k.key, k.label, t, td, true)}</dt>
                <dd className={isNumber(k.value) ? "" : "is-missing"}>
                  {figure(k.value, k.decimals, k.unit, locale)}
                </dd>
              </div>
            ))}
          </dl>
          {row.matchId && row.playerId && (
            <Suspense fallback={null}>
              <PlayerMatchSections match={match} row={row} />
            </Suspense>
          )}
          {profile.sections.length > 0 && (
            <section
              className="pc-profile"
              aria-label={td("player.dialog.profileTitle")}
            >
              <header>
                <h3>{td("player.dialog.profileTitle")}</h3>
                <p>
                  {profile.peers >= 30
                    ? td("player.dialog.profilePeers", {
                        peers: formatLocalizedNumber(profile.peers, 0, locale),
                        line: peersLabel,
                        min: MIN_PEER_MINUTES,
                      })
                    : td("player.dialog.smallSample")}
                  {profile.peers >= 30 &&
                    isNumber(row.minutes) &&
                    row.minutes < MIN_PEER_MINUTES &&
                    td("player.dialog.lowMinutesNote", {
                      minutes: formatLocalizedNumber(row.minutes, 0, locale),
                    })}
                </p>
              </header>
              <div className="pc-sections">
                {profile.sections.map((section) => (
                  <ProfileSection
                    key={section.id}
                    section={section}
                    peers={peersLabel}
                  />
                ))}
              </div>
              {profile.missing.length > 0 && (
                <p className="pc-missing">
                  {td("player.dialog.missingList", {
                    list: profile.missing
                      .map((label) => {
                        const k = PROFILE_LABEL_TO_KEY[label];
                        return k ? localizeProfileMetric(k, label, t, td) : label;
                      })
                      .join(", "),
                  })}
                </p>
              )}
            </section>
          )}
        </>
      )}
    </Modal>
  );
}
export function Comparison() {
  const f = useFootball(),
    { t, td, locale } = useI18n(),
    rows = f.comparisonRows;
  return (
    <>
      {rows.length > 0 && (
        <aside
          className="compare-tray"
          aria-label={td("player.dialog.trayAria")}
        >
          <span>
            {t("research.compare")} <strong>{rows.length}/3</strong>
          </span>
          {rows.map((r) => (
            <span className="compare-pill" key={r.id}>
              {r.name}
              <button
                aria-label={td("player.scompare.removeAria", { name: r.name })}
                onClick={() => f.toggle(r.id)}
              >
                ×
              </button>
            </span>
          ))}
          <button
            className="button button-primary"
            disabled={rows.length < 2}
            onClick={() => f.setComparing(true)}
          >
            {t("research.compare")}
          </button>
          <button
            className="button button-ghost"
            aria-label={td("player.dialog.clearAria")}
            onClick={() => f.setComparison([])}
          >
            {td("player.dialog.clear")}
          </button>
        </aside>
      )}
      {f.comparing && (
        <Modal
          title={td("player.dialog.compareModalTitle")}
          onClose={() => f.setComparing(false)}
        >
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th><Term label="Indicateur">{td("player.stats.colIndicator")}</Term></th>
                  {rows.map((r) => (
                    <th key={r.id}>
                      {r.name}
                      <br />
                      {r.team}
                      <br />
                      {formatShortIsoDate(r.date, locale)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {metrics.map(([key, label]) => (
                  <tr key={key}>
                    <th>{localizeProfileMetric(key, label, t, td, true)}</th>
                    {rows.map((r) => (
                      <td key={r.id}>
                        {formatLocalizedNumber(
                          key === "grade" ? matchGrade10(r[key]) : r[key],
                          key === "grade"
                            ? 1
                            : ["xg", "xa", "goalsPrevented"].includes(key)
                              ? 2
                              : 0,
                          locale,
                        )}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Modal>
      )}
    </>
  );
}

export default PlayerDialog;
