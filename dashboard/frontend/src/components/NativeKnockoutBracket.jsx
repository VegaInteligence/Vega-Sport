"use client";
import React, { useEffect, useMemo, useState } from "react";
import { AsyncState } from "./UI.jsx";
import KnockoutBracket from "./KnockoutBracket.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { json, useResource } from "../services/resources.js";
import { cupWorkerSnapshot } from "../services/cup-worker-client.js";
import { WORLD_CUP_ID } from "../services/cup-catalog.js";
import { normalizeOpenCup } from "../services/cup-matches.js";
import {
  attachNativeMatches,
  domesticPlayoffBrackets,
  nativeKnockoutMatches,
  nativeSingleKnockoutMatches,
} from "../services/knockout-bracket.js";
import { FEATURED_EUROPE_IDS } from "../services/competition-selector.js";
import { sameNationalTeam } from "../services/national-flags.js";
import { useI18n } from "../i18n/I18nProvider.jsx";

function localizeBracketLabel(label, t) {
  const low = String(label || "").trim().toLowerCase();
  if (low === "apertura") return t("competitions.phase.apertura");
  if (low === "clausura") return t("competitions.phase.clausura");
  if (low === "play-offs" || low === "playoffs") return t("competitions.phase.playoffs");
  if (low === "barrage" || low === "play-out" || low === "playout") return t("competitions.phase.playout");
  return label;
}

export default function NativeKnockoutBracket({
  competition,
  season,
  matches,
  rounds,
  standings = null,
  highlight = "",
  trophy = null,
  domesticPlayoff = false,
}) {
  const f = useFootballData();
  const { t } = useI18n();
  const worldCup = competition.id === WORLD_CUP_ID;
  const [activeBracketId, setActiveBracketId] = useState(null);
  useEffect(() => setActiveBracketId(null), [competition.id, season]);

  const resource = useResource(
    "knockout:" + competition.id + ":" + season + (domesticPlayoff ? ":dom" : ""),
    async () => {
      if (worldCup) {
        try {
          const data = await cupWorkerSnapshot(
            "open-cups",
            "world-cup-history",
            season,
            "/api/open-cups?competition=world-cup-history&season=" + encodeURIComponent(season),
          );
          return { matches: normalizeOpenCup(data.matches) };
        } catch (error) {
          if (rounds && Object.keys(rounds).length) return { rounds };
          throw error;
        }
      }
      if (domesticPlayoff) {
        const [md, st] = await Promise.all([
          rounds && Object.keys(rounds).length
            ? Promise.resolve({ matches: rounds })
            : json("/api/matchdays?competition=" + encodeURIComponent(competition.id) + "&season=" + encodeURIComponent(season)).catch(() => ({ matches: {} })),
          standings
            ? Promise.resolve(standings)
            : json("/api/standings?competition=" + encodeURIComponent(competition.id) + "&season=" + encodeURIComponent(season)).catch(() => null),
        ]);
        return { rounds: md?.matches || {}, standings: st };
      }
      if (rounds && Object.keys(rounds).length) return { rounds };
      const data = await json(
        "/api/matchdays?competition=" + encodeURIComponent(competition.id) + "&season=" + encodeURIComponent(season),
      );
      return { rounds: data.matches || {} };
    },
  );

  const domesticBrackets = useMemo(() => {
    if (!domesticPlayoff || !resource.value) return [];
    return domesticPlayoffBrackets(matches, resource.value.rounds, {
      standings: resource.value.standings,
      competitionId: competition.id,
    });
  }, [domesticPlayoff, matches, resource.value, competition.id]);

  const bracketMatches = useMemo(() => {
    if (!resource.value) return [];
    if (domesticPlayoff) {
      const selected = domesticBrackets.find((b) => b.id === activeBracketId) || domesticBrackets[0];
      return selected ? selected.matches : [];
    }
    return worldCup && resource.value.matches
      ? attachNativeMatches(resource.value.matches, matches, sameNationalTeam)
      : FEATURED_EUROPE_IDS.includes(competition.id)
        ? nativeKnockoutMatches(matches, resource.value.rounds)
        : nativeSingleKnockoutMatches(matches, resource.value.rounds);
  }, [domesticPlayoff, domesticBrackets, activeBracketId, worldCup, competition.id, matches, resource.value]);

  const hrefForMatch = (id, status) =>
    f.href("/matchs/", {
      tab: status === "scheduled" ? "upcoming" : "results",
      id,
      competition: competition.id,
      sourceSeason: season,
    });

  const activeDomestic = domesticBrackets.find((b) => b.id === activeBracketId) || domesticBrackets[0];

  return (
    <AsyncState resource={resource}>
      {() => (
        <>
          {domesticPlayoff && domesticBrackets.length > 1 && (
            <div
              className="segmented-control"
              role="group"
              aria-label={t("competitions.bracketSeriesAria")}
            >
              {domesticBrackets.map((br) => (
                <button
                  key={br.id}
                  type="button"
                  aria-pressed={br.id === activeDomestic?.id}
                  onClick={() => setActiveBracketId(br.id)}
                >
                  {localizeBracketLabel(br.label, t)}
                </button>
              ))}
            </div>
          )}
          <KnockoutBracket
            key={activeDomestic?.id || "main"}
            matches={bracketMatches}
            hrefForMatch={hrefForMatch}
            nationalTeams={worldCup}
            season={season}
            highlight={highlight}
            trophy={trophy}
          />
        </>
      )}
    </AsyncState>
  );
}
