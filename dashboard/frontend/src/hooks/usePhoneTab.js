"use client";
import { usePathname, useSearchParams } from "next/navigation";
import React, { Suspense, useEffect, useState } from "react";
import { publicPathname, routeEntitySegment } from "../services/route-data.js";
import { isRootPage, visit } from "../services/tab-memory.js";
import { currentSection } from "../components/navigation.js";
import { useI18n } from "../i18n/I18nProvider.jsx";

/* Set by the browser's back and forward buttons, read by the next page's visit. */
let traversed = false;
if (typeof window !== "undefined") {
  window.addEventListener("popstate", () => {
    traversed = true;
  });
}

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
  // A player's, a club's or a match's own page (its id in the path the router serves).
  const entity = Boolean(routeEntitySegment(internal));
  const [search, setSearch] = useState(null);
  const section = currentSection(path) || "";
  const root = !entity && isRootPage(path, search || "");
  const [active, setActive] = useState(section || "overview");
  const [visits, setVisits] = useState(0);
  useEffect(() => {
    if (search === null) return;
    const url = `${window.location.pathname}${window.location.search}`;
    const back = traversed;
    // Cleared once every reader of this page has taken it (the same task).
    queueMicrotask(() => {
      traversed = false;
    });
    setActive(visit({ lang, url, section, root, traversed: back }));
    setVisits((count) => count + 1);
  }, [lang, internal, search, section, root]);
  const watcher = (
    <Suspense fallback={null}>
      <SearchWatcher onChange={setSearch} />
    </Suspense>
  );
  return { active, root, section, path, visits, watcher };
}
