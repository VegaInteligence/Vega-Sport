"use client";
import { Skeleton } from "./UI.jsx";
import React, { lazy, Suspense } from "react";
import { useSearchParams } from "next/navigation";
import PlayerDirectory from "./PlayerDirectory.jsx";
import { QueryField } from "./Layout.jsx";
import { ResearchLists, ResearchTabs, useHasSaved } from "./ResearchUI.jsx";
import { playerDirectoryView } from "../services/player-leaderboard.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
const PlayerReplacements = lazy(() => import("./PlayerReplacements.jsx"));
export default function PlayerWorkspace({
  profiles: _profiles,
  resource,
  ...props
}) {
  const { t } = useI18n();
  const params = useSearchParams(),
    hasSaved = useHasSaved("players");
  const items = [
    ...(hasSaved ? [["lists", t("players.myLists")]] : []),
    ["table", t("players.performancesTab")],
    ["replace", t("players.replacementTab")],
    ...(hasSaved ? [] : [["lists", t("players.myLists")]]),
  ];
  const view = playerDirectoryView(params.get("playersView"));
  const change = (value) => {
    const url = new URL(window.location.href);
    url.searchParams.set("playersView", value);
    window.history.replaceState(null, "", url.pathname + url.search);
  };
  return (
    <>
      {/* § 87: the views in a track, the search in a pill on their line. */}
      <div className="players-tabs-row">
        <ResearchTabs
          label={t("players.viewsAria")}
          value={view}
          items={items}
          onChange={change}
          panelId="player-workspace-panel"
        />
        <label className="home-settings-search players-search">
          <QueryField bare label={t("players.filterAria")} placeholder={t("players.filterPlaceholder")} />
        </label>
      </div>
      <div
        id="player-workspace-panel"
        role="tabpanel"
        aria-label={items.find(([key]) => key === view)[1]}
      >
        <Suspense
          fallback={
            <Skeleton data-page-loading="" label={t("players.loadingAnalysis")} />
          }
        >
          {resource?.loading ? (
            <Skeleton
              data-page-loading=""
              kind={view === "table" ? "table" : "block"}
              lines={view === "table" ? 10 : 4}
              label={view === "table" ? t("players.loadingPlayers") : t("players.loadingCohort")}
            />
          ) : resource?.error ? (
            <div role="alert">
              {resource.error}{" "}
              <button onClick={resource.retry}>{t("errors.retry")}</button>
            </div>
          ) : (
            <>
              {resource?.refreshing && (
                <p className="notice" role="status">
                  {t("players.refreshingPlayers")}
                </p>
              )}
              {resource?.refreshError && (
                <p className="notice notice-warning" role="status">
                  {t("ui.lastPublicationShown")}{" "}
                  <button onClick={resource.retry}>{t("errors.retry")}</button>
                </p>
              )}
              {view === "table" && <PlayerDirectory {...props} />}
              {view === "replace" && (
                <PlayerReplacements fallback={props.rows?.[0]} />
              )}
              {view === "lists" && <ResearchLists kind="players" />}
            </>
          )}
        </Suspense>
      </div>
    </>
  );
}
