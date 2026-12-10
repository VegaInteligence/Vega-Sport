import Link from "next/link";
import React, { lazy, Suspense, useMemo, useState } from "react";
import { useSearchParams } from "next/navigation";
import {
  useFootballData,
  useFootballFilters,
} from "../hooks/FootballContext.jsx";
import { useResearch } from "../hooks/ResearchContext.jsx";
import useFantasySquads from "../hooks/useFantasySquads.js";
import { FantasyBadges } from "./FantasyBadge.jsx";
import PageFeedback from "./PageFeedback.jsx";
import { playerSelection } from "../services/research-storage.js";
import { SCOUT_METRICS } from "../services/scouting.js";
import { number } from "../services/format.js";
import {
  Card,
  Empty,
  Media,
  Pager,
  Grade,
  MatchGrade,
  Segments,
  Skeleton,
} from "./UI.jsx";
import SelectPill from "./SelectPill.jsx";
import { FORM_FILTERS, formFilter } from "../services/player-form.js";
const PlayerFormTrends = lazy(() => import("./PlayerFormTrends.jsx"));
import PerformanceContext from "./PerformanceContext.jsx";
import { PLAYER_RANKINGS } from "../services/player-leaderboard.js";
import {
  BookmarkButton,
  MetricInfo,
  MetricPicker,
  SavedViews,
} from "./ResearchUI.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeMetricLabel } from "../i18n/domain.js";
const LABEL_KEYS = {
  matches: "ranking.matches",
  minutes: "players.colAvgMin",
  score: "players.colVegaScore",
  grade: "common.matchGrade",
  finishingDelta: "players.colFinishingDelta",
};
function translatedKey(t, prefix, key, fallback) {
  const full = `${prefix}.${key}`;
  const out = t(full);
  return out === full ? fallback : out;
}
export default function PlayerDirectory({
  rows,
  sort,
  onSort,
  mode,
  onMode,
  ranking = "",
  onRanking,
  pagination,
  onPage,
  fantasyOnly = false,
  onFantasyOnly,
}) {
  const f = useFootballData(),
    flt = useFootballFilters(),
    selectionCtx = useMemo(
      () => ({ season: f.season, focus: f.focus, filters: flt.filters }),
      [f.season, f.focus, flt.filters],
    ),
    r = useResearch(),
    fantasy = useFantasySquads(),
    { t } = useI18n(),
    params = useSearchParams();
  const [page, setPage] = useState({ rows: null, value: 1 });
  const [localFantasyOnly, setLocalFantasyOnly] = useState(false);
  const activeFantasyOnly = onFantasyOnly ? fantasyOnly : localFantasyOnly;
  const toggleFantasyOnly = () =>
    onFantasyOnly ? onFantasyOnly(!fantasyOnly) : setLocalFantasyOnly((on) => !on);
  // « Forme » (VI-40): the rises, falls or rising playing time replace the table.
  const form = formFilter(params);
  const setForm = (value) => {
    const url = new URL(window.location.href);
    if (value === "all") url.searchParams.delete("forme");
    else url.searchParams.set("forme", value);
    if (url.searchParams.get("playersView") === "form")
      url.searchParams.delete("playersView");
    window.history.replaceState(null, "", url.pathname + url.search);
  };
  const activeSortMetric =
    sort?.key &&
    sort.key !== "name" &&
    (LABEL_KEYS[sort.key] || SCOUT_METRICS[sort.key])
      ? sort.key
      : "";
  const columns = [
    ...new Set([
      ...(PLAYER_RANKINGS[ranking]?.columns || []),
      ...r.data.settings.columns,
      ...(activeSortMetric ? [activeSortMetric] : []),
    ]),
  ];
  const phoneMetric = activeSortMetric || columns[0] || "";
  const fields = columns.map((key) => [
    key,
    LABEL_KEYS[key]
      ? t(LABEL_KEYS[key])
      : localizeMetricLabel(key, t, SCOUT_METRICS[key]?.label),
  ]);
  const filteredRows =
    activeFantasyOnly && !onFantasyOnly && fantasy.hasFantasyPlayers
      ? rows.filter((row) => fantasy.playerIds.has(row.playerId))
      : rows;
  const total = pagination?.total ?? filteredRows.length,
    pages = pagination?.pages ?? Math.max(1, Math.ceil(filteredRows.length / 20)),
    current =
      pagination?.page ??
      (page.rows === filteredRows ? Math.min(page.value, pages) : 1),
    visible = pagination ? filteredRows : filteredRows.slice((current - 1) * 20, current * 20);
  const basisCaption =
    mode === "total"
      ? t("players.captionTotal")
      : mode === "per90"
        ? t("players.captionPer90")
        : t("players.captionPerMatch");
  return (
    // The tab above names the view: no title; ranking, calculation and the table's actions
    // share one row (one scrolling row of pills on a phone).
    <>
    <Card className="player-directory-card">
      <div className="player-directory-toolbar">
        <div className="filter-rail">
          {onRanking && (
            <div className="player-ranking-field">
              <span>{t("home.rankingLabel")}</span>
              <SelectPill
                controlId="player-ranking-filter"
                label={t("home.rankingLabel")}
                value={ranking}
                options={[
                  { value: "", label: t("nav.allPlayers") },
                  ...Object.entries(PLAYER_RANKINGS).map(([key, value]) => ({
                    value: key,
                    label: translatedKey(
                      t,
                      "players.ranking",
                      key,
                      value.label,
                    ),
                  })),
                ]}
                onChange={onRanking}
              />
            </div>
          )}
          <Segments
            label={t("players.basisAria")}
            value={mode}
            onChange={onMode}
            items={[
              ["total", t("players.basisTotal")],
              ["perMatch", t("players.basisPerMatch")],
              ["per90", t("players.basisPer90")],
            ]}
          />
          <div
            role="group"
            aria-label={t("common.form")}
            className="player-form-filter"
          >
            <span className="player-form-filter-label" aria-hidden="true">
              {t("common.form")}
            </span>
            <div className="segmented-control">
              {FORM_FILTERS.map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  aria-pressed={form === key}
                  onClick={() => setForm(key)}
                >
                  {translatedKey(t, "players.form", key, label)}
                </button>
              ))}
            </div>
          </div>
          <div className="card-actions player-directory-actions">
            {fantasy.hasFantasyPlayers && (
              <button
                type="button"
                className="fantasy-filter-pill"
                aria-pressed={activeFantasyOnly}
                onClick={toggleFantasyOnly}
              >
                {t("account.fantasy.filterMySquad")}
              </button>
            )}
            <SavedViews />
            <MetricPicker
              label={t("players.columns")}
              value={r.data.settings.columns}
              includeMeta
              onChange={(columns) => r.setSettings({ columns })}
            />
          </div>
        </div>
      </div>
      {form !== "all" ? (
        <Suspense fallback={<Skeleton kind="table" lines={8} />}>
          <PlayerFormTrends trend={form} />
        </Suspense>
      ) : filteredRows.length ? (
        <div className="table-scroll">
          <table className="data-table player-directory-table">
            <caption className="sr-only">
              {t("players.tableCaption", { basis: basisCaption })}
            </caption>
            <thead>
              <tr>
                <th scope="col">
                  <span className="sr-only">{t("players.compareAndSave")}</span>
                </th>
                {[["name", t("home.colPlayer")], ...fields].map(
                  ([key, label]) => (
                    <th
                      key={key}
                      scope="col"
                      data-phone-col={
                        key === "name"
                          ? "player"
                          : key === phoneMetric
                            ? "metric"
                            : undefined
                      }
                      aria-sort={
                        sort.key === key
                          ? sort.direction === "asc"
                            ? "ascending"
                            : "descending"
                          : "none"
                      }
                    >
                      <button
                        onClick={() =>
                          onSort({
                            key,
                            direction:
                              sort.key === key
                                ? sort.direction === "desc"
                                  ? "asc"
                                  : "desc"
                                : key === "name"
                                  ? "asc"
                                  : "desc",
                          })
                        }
                      >
                        {label}
                        <span className="sort-indicator" aria-hidden="true">
                          {sort.key === key
                            ? sort.direction === "asc"
                              ? "↑"
                              : "↓"
                            : "↕"}
                        </span>
                      </button>
                      {SCOUT_METRICS[key] && <MetricInfo metric={key} />}
                    </th>
                  ),
                )}
              </tr>
            </thead>
            <tbody>
              {visible.map((row) => {
                const entry = playerSelection(row.profile, selectionCtx);
                return (
                  <tr key={row.playerId} data-player-id={row.playerId}>
                    <td>
                      <span className="research-row-actions">
                        <label className="research-check">
                          <input
                            type="checkbox"
                            aria-label={t("players.compareAria", {
                              name: row.name,
                            })}
                            checked={r.isComparing(entry)}
                            onChange={() => r.toggleComparison(entry)}
                          />
                        </label>
                        <BookmarkButton
                          kind="players"
                          id={row.playerId}
                          name={row.name}
                          imageUrl={row.imageUrl}
                          season={f.season}
                          compact
                        />
                      </span>
                    </td>
                    <td data-phone-col="player">
                      <Link
                        prefetch={false}
                        className="table-player"
                        href={f.href("/joueurs/", { id: row.playerId, q: "" })}
                      >
                        <Media
                          name={row.name}
                          url={row.imageUrl}
                          className="player-avatar"
                        />
                        <span className="player-copy">
                          <strong className="player-name">
                            {row.name}
                            <FantasyBadges badges={fantasy.badgesForPlayer(row.playerId)} />
                          </strong>
                          <span className="player-meta">
                            <PerformanceContext
                              position={row.position}
                              teamIds={
                                row.profile.teamIds.length
                                  ? row.profile.teamIds
                                  : [row.profile.identity?.teamId]
                              }
                              team={row.team}
                            />
                          </span>
                        </span>
                      </Link>
                    </td>
                    {fields.map(([key]) => {
                      const observed =
                        key === "grade"
                          ? row.profile.gradeCount
                          : (row.profile.stats[key]?.count ??
                            row.profile.ratios[key]?.count);
                      return (
                        <td
                          key={key}
                          data-phone-col={
                            key === phoneMetric ? "metric" : undefined
                          }
                          title={
                            observed != null
                              ? t("players.matchesRecorded", {
                                  observed,
                                  total: row.matches,
                                })
                              : undefined
                          }
                        >
                          {key === "score" ? (
                            row.score == null ? (
                              "—"
                            ) : (
                              <Grade
                                value={row.score}
                                title={t("players.scoreTitle")}
                              />
                            )
                          ) : key === "grade" ? (
                            row.grade == null ? (
                              "—"
                            ) : (
                              <MatchGrade
                                value={row.grade}
                                title={t("players.gradeTitle")}
                              />
                            )
                          ) : (
                            <>
                              {number(
                                row[key],
                                key === "matches"
                                  ? 0
                                  : key === "minutes"
                                    ? 1
                                    : 2,
                              )}
                              {SCOUT_METRICS[key]?.unit
                                ? ` ${SCOUT_METRICS[key].unit}`
                                : ""}
                            </>
                          )}
                        </td>
                      );
                    })}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty>{t("players.emptyFiltered")}</Empty>
      )}
      {form === "all" && (
        <Pager
          page={current}
          total={pages}
          label={t("players.paginationAria")}
          onChange={onPage || ((value) => setPage({ rows, value }))}
        />
      )}
    </Card>
    {activeFantasyOnly && fantasy.hasFantasyPlayers && (
      <PageFeedback
        entityType="fantasy"
        entityName={
          Object.values(fantasy.squads || {})
            .map((s) => s?.teamName)
            .filter(Boolean)
            .join(", ") || "Fantasy"
        }
        fallbackPath="/joueurs"
      />
    )}
    </>
  );
}
