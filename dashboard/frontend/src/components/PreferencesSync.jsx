"use client";
// The one place where the stores meet the account sync (#69, user-preferences.js). Renders nothing. Without an
// adapter (setPreferencesSync, VI-38) every call here is a no-op: no read, no timer, no request.
import { useEffect, useRef } from "react";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { useResearch } from "../hooks/ResearchContext.jsx";
import {
  connectPreferences,
  fromContract,
  preferencesChanged,
  toContract,
} from "../services/user-preferences.js";
import {
  applyLanguage,
  applyTheme,
  readFantasyLinks,
  readLanguage,
  readNotificationPrefs,
  readPreferredCompetition,
  readTheme,
  writeFantasyLinks,
  writeNotificationPrefs,
  writePreferredCompetition,
} from "../services/local-preferences.js";
import {
  readFantasySquads,
  staleLiveFantasyTargets,
  writeFantasySquads,
} from "../services/fantasy-squads.js";

export default function PreferencesSync() {
  const f = useFootballData();
  const research = useResearch();
  const ready = Boolean(f?.preferencesReady && research?.ready);
  const latest = useRef(null);
  latest.current = { f, research };

  useEffect(() => {
    if (!ready) return undefined;
    let timer = null;
    let cancelled = false;

    const triggerAutoSync = () => {
      if (cancelled) return;
      const stale = staleLiveFantasyTargets(readFantasyLinks(), readFantasySquads());
      if (!stale.length) return;
      import("../services/fantasy-autosync.js")
        .then(({ runFantasyAutoSync }) => {
          if (cancelled) return;
          return runFantasyAutoSync({
            season: latest.current?.f?.season || "",
            getResearchData: () => latest.current?.research?.data || null,
            updateResearch: latest.current?.research?.update || null,
            onWatchlistUpdated: () => preferencesChanged(),
          });
        })
        .catch(() => {});
    };

    const scheduleAutoSync = (delayMs = 1500) => {
      if (cancelled) return;
      if (timer) window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        timer = null;
        triggerAutoSync();
      }, delayMs);
    };

    const disconnect = connectPreferences({
      read: () =>
        toContract({
          preferences: latest.current.f.preferences,
          research: latest.current.research.data,
          theme: readTheme(),
          language: readLanguage(),
          competition: readPreferredCompetition(),
          fantasy: readFantasyLinks(),
          notifications: readNotificationPrefs(),
        }),
      // The account's contract, through the existing setters.
      write: (contract) => {
        const next = fromContract(contract);
        latest.current.f.savePreferences(next.preferences);
        latest.current.research.update(() => next.research);
        if (next.theme !== readTheme()) applyTheme(next.theme);
        if (next.language && next.language !== readLanguage()) applyLanguage(next.language);
        writePreferredCompetition(next.competition);
        writeFantasyLinks(next.fantasy ?? null);
        // Prune local squad caches for providers no longer linked (e.g. sign-out or remote disconnect).
        const allowedLinks = next.fantasy || {};
        const currentSquads = readFantasySquads();
        const prunedSquads = Object.fromEntries(
          Object.entries(currentSquads).filter(([id]) => Boolean(allowedLinks[id])),
        );
        if (Object.keys(prunedSquads).length !== Object.keys(currentSquads).length) {
          writeFantasySquads(prunedSquads);
        }
        writeNotificationPrefs(next.notifications ?? null);
        // Hydrate any linked live-API fantasy squads missing or stale after remote account sync.
        if (Object.keys(allowedLinks).length > 0) {
          scheduleAutoSync(150);
        }
      },
    });

    // Run once gently after hydration for returning visitors whose cached live squads expired (> 6h).
    scheduleAutoSync(1500);

    const onVisibility = () => {
      if (document.visibilityState === "visible") scheduleAutoSync(400);
    };
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
      disconnect?.();
    };
  }, [ready]);

  useEffect(() => {
    if (ready) preferencesChanged();
  }, [ready, f?.preferences, research?.data]);

  return null;
}
