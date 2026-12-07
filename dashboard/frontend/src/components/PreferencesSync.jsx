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
import { readFantasySquads, writeFantasySquads } from "../services/fantasy-squads.js";

export default function PreferencesSync() {
  const f = useFootballData();
  const research = useResearch();
  const ready = Boolean(f?.preferencesReady && research?.ready);
  const latest = useRef(null);
  latest.current = { f, research };

  useEffect(() => {
    if (!ready) return undefined;
    return connectPreferences({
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
      },
    });
  }, [ready]);

  useEffect(() => {
    if (ready) preferencesChanged();
  }, [ready, f?.preferences, research?.data]);

  return null;
}
