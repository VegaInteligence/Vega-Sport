"use client";
import { usePathname, useSearchParams } from "next/navigation";
import React, { Suspense, useEffect, useState } from "react";
import { publicPathname, routeEntitySegment } from "../services/route-data.js";
import { pageIdentity } from "../services/back-navigation.js";
import { isRootPage, subscribeTab, visit } from "../services/tab-memory.js";
import { currentSection } from "../components/navigation.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { useEntityRoute } from "./useEntityRoute.js";

/* Set by the browser's back and forward buttons, read by the next page's visit. */
let traversed = false;
/* Per-history-slot fallback key when the Navigation API is absent (Safari/Firefox). */
let fallbackSeq = 0;
let lastSlotKey = "";
let lastSlotPage = "";
function historyEntryKey(url, isTraversed) {
  if (typeof window === "undefined") return "";
  const navKey = window.navigation?.currentEntry?.key;
  if (typeof navKey === "string" && navKey) return `n:${navKey}`;
  const existing = window.history.state?.__vegaTabKey;
  const pageId = pageIdentity(url);
  if (typeof existing === "string" && existing) {
    lastSlotKey = existing;
    lastSlotPage = pageId;
    return existing;
  }
  const key =
    !isTraversed && lastSlotKey && pageId === lastSlotPage
      ? lastSlotKey
      : `h:${Date.now().toString(36)}:${++fallbackSeq}`;
  lastSlotKey = key;
  lastSlotPage = pageId;
  try {
    const nextState =
      window.history.state && typeof window.history.state === "object"
        ? { ...window.history.state, __vegaTabKey: key }
        : { __vegaTabKey: key };
    History.prototype.replaceState.call(
      window.history,
      nextState,
      "",
      window.location.href,
    );
  } catch {
    // Blocked replaceState: keep the in-memory key for this render.
  }
  return key;
}
/* Distinguishes a fresh external document entry (address bar, bookmark, external link) from in-app
 * navigations within this document, so stale sessionStorage `state.active` never hijacks a deep link.
 * Keyed by pageIdentity so mount-time query normalization (?season=&focus=) stays part of initial entry. */
let initialDocumentPage =
  typeof window !== "undefined"
    ? pageIdentity(`${window.location.pathname}${window.location.search}`)
    : null;
const initialNavType = (() => {
  if (typeof performance === "undefined") return "navigate";
  return performance.getEntriesByType?.("navigation")?.[0]?.type || "navigate";
})();
const initialSameOriginReferrer = (() => {
  if (typeof document === "undefined" || !document.referrer) return false;
  try {
    return new URL(document.referrer).origin === window.location.origin;
  } catch {
    return false;
  }
})();
if (typeof window !== "undefined") {
  window.addEventListener("popstate", () => {
    traversed = true;
    initialDocumentPage = null;
  });
}

/** Maps a desktop navigation section to its 5-tab phone owner (Power Ranking lives under Joueurs on phones). */
const toPhoneSection = (section) =>
  section === "power-ranking" ? "players" : section || "";

/* Reports the address's query, as the browser shows it, each time the router changes it. In its own
   Suspense boundary: the server renders the bars whole without it, the browser reads it after. */
function SearchWatcher({ onChange }) {
  const params = useSearchParams().toString();
  useEffect(() => onChange(window.location.search), [params, onChange]);
  return null;
}

/**
 * The phone's place (GH #422): the page's section, whether it is a list page, and the tab it
 * belongs to (tab-memory.js). The tab bar, the top bar and the segments read it; all get the same
 * answer. Render the returned `watcher` once in the component that calls it.
 */
export function usePhoneTab() {
  const { lang } = useI18n();
  const internal = usePathname();
  const path = publicPathname(internal);
  const entityRoute = useEntityRoute();
  const [search, setSearch] = useState(null);
  // A player's, a club's or a match's own page: its id in the path the router serves (Vercel's render only) or,
  // until the address's query is read, the page's own word (the server and the browser's first render alike).
  const entity =
    Boolean(routeEntitySegment(internal)) || (entityRoute && search === null);
  const section = toPhoneSection(currentSection(path));
  const root = !entity && isRootPage(path, search || "");
  const [active, setActive] = useState(section || "overview");
  const [visitInfo, setVisitInfo] = useState({
    count: 0,
    url: "",
    entryKey: "",
    traversed: false,
  });
  useEffect(
    () =>
      subscribeTab((targetLang, nextSection) => {
        if (targetLang === lang && nextSection) setActive(nextSection);
      }),
    [lang],
  );
  useEffect(() => {
    if (search === null) return;
    const url = `${window.location.pathname}${window.location.search}`;
    const isInitialLoad =
      initialDocumentPage !== null && pageIdentity(url) === initialDocumentPage;
    if (!isInitialLoad) initialDocumentPage = null;
    const back =
      traversed || (isInitialLoad && initialNavType === "back_forward");
    const external =
      isInitialLoad &&
      !back &&
      initialNavType !== "reload" &&
      !initialSameOriginReferrer;
    // Cleared once every reader of this page has taken it (the same task).
    queueMicrotask(() => {
      traversed = false;
    });
    const entryKey = historyEntryKey(url, back);
    setActive(
      visit({ lang, url, section, root, traversed: back, external, entryKey }),
    );
    setVisitInfo((prev) => ({
      count: prev.count + 1,
      url,
      entryKey,
      traversed: back,
    }));
  }, [lang, internal, search, section, root]);
  const watcher = (
    <Suspense fallback={null}>
      <SearchWatcher onChange={setSearch} />
    </Suspense>
  );
  return {
    active,
    root,
    section,
    path,
    visits: visitInfo.count,
    visitUrl: visitInfo.url,
    entryKey: visitInfo.entryKey,
    traversed: visitInfo.traversed,
    watcher,
  };
}
