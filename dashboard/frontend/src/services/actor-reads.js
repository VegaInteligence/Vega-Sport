import { compactGeneration, compactQuery } from "./compact-reads.js";
import { aggregateSeason, finishedAppearances } from "./season-player.js";

export function actorReadParams(
  manifest,
  kind,
  { id, season, leagues = "all", include = "", preview = false },
) {
  const summary = manifest?.capabilities?.actorSummary === true && !include;
  const clubPreview =
    kind === "club" &&
    preview &&
    manifest?.capabilities?.clubPreview === true;
  const playedClub =
    kind === "club" &&
    preview &&
    manifest?.capabilities?.playedClub === true;
  return {
    season,
    [kind === "player" ? "player" : "team"]: id,
    leagues,
    include,
    ...(clubPreview
      ? { detail: "preview", limit: 100 }
      : summary
        ? { detail: "summary", limit: 100 }
        : playedClub
          ? { limit: 100 }
          : {}),
    ...(playedClub ? { played: 1 } : {}),
    generation: compactGeneration(manifest),
    // The API validates this read by the version of the actor's own editions: its
    // request then names no publication (readCompact), and whoever holds the answer is
    // told it is unchanged. The site keeps the publication it was read under.
    ...(manifest?.capabilities?.versionedReads?.[kind] === true
      ? { versioned: 1 }
      : {}),
  };
}

export const actorReadKey = (kind, params) =>
  `compact-actor:${kind}:${compactQuery(params)}`;

/**
 * Reuse only a complete, same-generation season covering every competition. Its summary counts
 * finished matches (finishedAppearances); the read is returned as it is (VI-23 stage 5, §14.2).
 */
export function currentPlayerSeason(context, id, season) {
  const data = context?.data;
  if (
    context?.season !== season ||
    data?.meta?.actor?.kind !== "player" ||
    data.meta.actor.id !== id ||
    data.meta.actorScope !== "all" ||
    data.meta.complete !== true ||
    data.meta.generation !== compactGeneration(context.manifest)
  )
    return undefined;
  return {
    season,
    data,
    profile: aggregateSeason(finishedAppearances(data), id),
  };
}
