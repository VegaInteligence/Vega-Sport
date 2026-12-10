"use client";
import { Skeleton } from "../components/UI.jsx";
import React, {
  createContext,
  lazy,
  Suspense,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  cleanEntry,
  cleanResearch,
  cleanSettings,
  comparisonKey,
  EMPTY_RESEARCH,
  RESEARCH_KEY,
} from "../services/research-storage.js";
import { createBrowserStateStore, useBrowserState } from "../services/browser-state.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
const ComparisonDialog = lazy(
  () => import("../components/PlayerComparison.jsx"),
);
const Context = createContext(null);
const researchStore = createBrowserStateStore({
  key: RESEARCH_KEY,
  storage: "localStorage",
  fallback: EMPTY_RESEARCH,
  normalize: cleanResearch,
});
export const useResearch = () => useContext(Context);
export function ResearchProvider({ children, initialState }) {
  const { t } = useI18n();
  const tRef = useRef(t);
  tRef.current = t;
  const serverData = useMemo(() => initialState ? {
    ...EMPTY_RESEARCH,
    lists: [{ id: "main", name: "Ma sélection", entries: [
      ...(initialState.personalTeams || []).map((id) => ({ kind: "clubs", id })),
      ...(initialState.personalPlayers || []).map((id) => ({ kind: "players", id })),
    ] }],
  } : EMPTY_RESEARCH, [initialState]);
  const [data, setData, ready] = useBrowserState(researchStore, serverData);
  const [message, setMessage] = useState("");
  const [comparing, setComparing] = useState(false);
  const [comparisonKind, setComparisonKind] = useState("players");
  const update = useCallback(
    (action) => {
      if (!setData(action))
        setMessage(tRef.current("research.storageUnavailable"));
    },
    [setData],
  );
  const currentList = useMemo(
    () => data.lists.find((list) => list.id === data.activeList) || data.lists[0],
    [data.lists, data.activeList],
  );
  const toggleFavorite = useCallback(
    (value) => {
      const entry = cleanEntry(value);
      if (!entry) return;
      update((previous) => ({
        ...previous,
        lists: previous.lists.map((list) =>
          list.id !== previous.activeList
            ? list
            : {
                ...list,
                entries: list.entries.some(
                  (item) => item.kind === entry.kind && item.id === entry.id,
                )
                  ? list.entries.filter(
                      (item) =>
                        !(item.kind === entry.kind && item.id === entry.id),
                    )
                  : [...list.entries, entry],
              },
        ),
      }));
    },
    [update],
  );
  const toggleComparison = useCallback(
    (value) => {
      const entry = cleanEntry({ ...value, kind: "players" });
      if (!entry?.season) return;
      const key = comparisonKey(entry);
      const exists = data.comparison.some((item) => comparisonKey(item) === key);
      if (!exists && data.comparison.length >= 4) {
        setMessage(tRef.current("research.compareMax4"));
        return;
      }
      setComparisonKind("players");
      update((previous) => ({
        ...previous,
        comparison: exists
          ? previous.comparison.filter((item) => comparisonKey(item) !== key)
          : [...previous.comparison, entry],
      }));
    },
    [data.comparison, update],
  );
  const setSettings = useCallback(
    (patch) =>
      update((previous) => ({
        ...previous,
        settings: cleanSettings({ ...previous.settings, ...patch }),
      })),
    [update],
  );
  const isFavorite = useCallback(
    (kind, id) =>
      currentList.entries.some(
        (item) => item.kind === kind && item.id === id,
      ),
    [currentList],
  );
  const isComparing = useCallback(
    (entry) =>
      data.comparison.some(
        (item) => comparisonKey(item) === comparisonKey(entry),
      ),
    [data.comparison],
  );
  const value = useMemo(
    () => ({
      data,
      ready,
      update,
      currentList,
      toggleFavorite,
      toggleComparison,
      comparing,
      setComparing,
      comparisonKind,
      setComparisonKind,
      message,
      setMessage,
      setSettings,
      isFavorite,
      isComparing,
    }),
    [
      data,
      ready,
      update,
      currentList,
      toggleFavorite,
      toggleComparison,
      comparing,
      comparisonKind,
      message,
      setSettings,
      isFavorite,
      isComparing,
    ],
  );
  return (
    <Context.Provider value={value}>
      {children}
      {message && (
        <div className="research-toast" role="status">
          {message}
          <button
            className="button button-ghost"
            aria-label={t("research.closeAlert")}
            onClick={() => setMessage("")}
          >
            ×
          </button>
        </div>
      )}
      {comparing && (
        <Suspense
          fallback={
            <Skeleton label={t("research.loadingComparison")} />
          }
        >
          <ComparisonDialog onClose={() => setComparing(false)} />
        </Suspense>
      )}
    </Context.Provider>
  );
}
