"use client";
/**
 * Reactive Fantasy Squads hook used both on /compte (syncing/editing squads)
 * and across player tables, fixtures, and match pages (O(1) badge lookups).
 *
 * Hydration-safe: starts empty on SSR and reads localStorage after mount so
 * static/SSR pages never trigger hydration mismatches.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useResearch } from "./ResearchContext.jsx";
import {
  buildFantasyIndex,
  cleanFantasySquad,
  FANTASY_SQUADS_EVENT,
  readFantasySquads,
  syncSquadToResearchLists,
  writeFantasySquads,
} from "../services/fantasy-squads.js";
import { preferencesChanged } from "../services/user-preferences.js";

const EMPTY = Object.freeze({});

export default function useFantasySquads() {
  const research = useResearch();
  const [squads, setSquads] = useState(EMPTY);

  useEffect(() => {
    const syncLocal = () => setSquads(readFantasySquads());
    syncLocal();
    window.addEventListener(FANTASY_SQUADS_EVENT, syncLocal);
    return () => window.removeEventListener(FANTASY_SQUADS_EVENT, syncLocal);
  }, []);

  const lists = research?.data?.lists;
  const index = useMemo(() => buildFantasyIndex(squads, lists), [squads, lists]);

  const saveSquad = useCallback(
    (providerId, rawSquad, season = "") => {
      const clean = cleanFantasySquad(providerId, rawSquad);
      if (!clean) return null;
      const next = writeFantasySquads({ ...readFantasySquads(), [providerId]: clean });
      setSquads(next);
      if (research?.update) {
        research.update((prev) => syncSquadToResearchLists(prev, providerId, clean, season));
      }
      preferencesChanged();
      return clean;
    },
    [research],
  );

  const removeSquad = useCallback(
    (providerId) => {
      const current = { ...readFantasySquads() };
      delete current[providerId];
      const next = writeFantasySquads(current);
      setSquads(next);
      if (research?.update) {
        research.update((prev) => syncSquadToResearchLists(prev, providerId, null));
      }
      preferencesChanged();
    },
    [research],
  );

  const badgesForPlayer = useCallback(
    (playerId) => (playerId ? index.playerBadges.get(playerId) || null : null),
    [index.playerBadges],
  );

  const badgesForFixture = useCallback(
    (homeTeamId, awayTeamId) => {
      const home = homeTeamId ? index.teamBadges.get(homeTeamId) : null;
      const away = awayTeamId ? index.teamBadges.get(awayTeamId) : null;
      if (!home && !away) return null;
      if (home && !away) return home;
      if (away && !home) return away;
      const merged = new Map();
      for (const item of [...home, ...away]) {
        const prev = merged.get(item.providerId);
        if (!prev) {
          merged.set(item.providerId, { ...item, players: [...item.players] });
        } else {
          for (const name of item.players) {
            if (!prev.players.includes(name)) prev.players.push(name);
          }
        }
      }
      return [...merged.values()];
    },
    [index.teamBadges],
  );

  return {
    squads,
    playerBadges: index.playerBadges,
    teamBadges: index.teamBadges,
    playerIds: index.playerIds,
    teamIds: index.teamIds,
    leagueIds: index.leagueIds,
    hasSingleLeagueLive: index.hasSingleLeagueLive,
    activeSquadCount: index.activeSquadCount,
    hasFantasyPlayers: index.playerIds.size > 0,
    badgesForPlayer,
    badgesForFixture,
    saveSquad,
    removeSquad,
  };
}
