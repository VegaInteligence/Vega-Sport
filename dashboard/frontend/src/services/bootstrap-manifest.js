/**
 * SSR bootstrap manifest slimming & synchronous compact-catalogue derivation (OPT-5A).
 *
 * Cuts ~170-210 KiB of redundant RSC Flight JSON from cold HTML without changing any
 * client contract:
 *  - Non-active seasons keep their `id` (for <SeasonSelect>) and bare `{ leagueId }` chunk refs.
 *  - Active season keeps `sourceDigest` and compact `meta` (`matchCount`, `startDate`, `endDate`).
 *  - `clubCountries` (2,500+ clubs, ~50 KiB) is omitted except for explicit favourites or routes
 *    that need full club country lookups (`/clubs`, `/competitions`).
 *  - `compact-catalogue:<season>:<kind>:<generation>` is derived synchronously from `manifest`
 *    with WeakMap referential stability (React 19 `useSyncExternalStore` parity).
 */
import { compactCatalogue } from "./compact-reads.js";

const derivedCatalogueCache = new WeakMap();

function slimChunkMeta(meta) {
  if (!meta || typeof meta !== "object") return undefined;
  const out = {};
  if (meta.matchCount !== undefined) out.matchCount = meta.matchCount;
  if (meta.startDate !== undefined) out.startDate = meta.startDate;
  if (meta.endDate !== undefined) out.endDate = meta.endDate;
  return Object.keys(out).length ? out : undefined;
}

function slimActiveChunk(chunk) {
  if (!chunk || typeof chunk !== "object") return chunk;
  const out = {};
  if (chunk.leagueId !== undefined) out.leagueId = chunk.leagueId;
  else if (chunk.id !== undefined) out.id = chunk.id;
  if (chunk.sourceDigest !== undefined) out.sourceDigest = chunk.sourceDigest;
  const meta = slimChunkMeta(chunk.meta);
  if (meta) out.meta = meta;
  return out;
}

function slimInactiveChunk(chunk) {
  if (!chunk || typeof chunk !== "object") return chunk;
  if (chunk.leagueId !== undefined) return { leagueId: chunk.leagueId };
  if (chunk.id !== undefined) return { id: chunk.id };
  return {};
}

/**
 * Returns a lean SSR-serializable projection of `/api/dashboard/manifest`.
 * Tagged with `_slim: true` so `FootballContext` can hydrate the full manifest lazily.
 */
export function slimBootstrapManifest(
  manifest,
  { activeSeason = "", keepClubCountries = false, preserveClubIds = [] } = {},
) {
  if (!manifest || typeof manifest !== "object" || !Array.isArray(manifest.seasons)) {
    return manifest;
  }
  const targetSeason = activeSeason || manifest.defaultSeason || manifest.seasons[0]?.id || "";
  const seasons = manifest.seasons.map((season) => {
    if (!season || typeof season !== "object") return season;
    const chunks = Array.isArray(season.chunks)
      ? season.id === targetSeason
        ? season.chunks.map(slimActiveChunk)
        : season.chunks.map(slimInactiveChunk)
      : season.chunks;
    return { ...season, chunks };
  });

  let clubCountries = manifest.clubCountries;
  if (!keepClubCountries && clubCountries && typeof clubCountries === "object") {
    const kept = {};
    if (Array.isArray(preserveClubIds)) {
      for (const id of preserveClubIds) {
        if (typeof id === "string" && Object.hasOwn(clubCountries, id)) {
          kept[id] = clubCountries[id];
        }
      }
    }
    clubCountries = kept;
  }

  return {
    ...manifest,
    seasons,
    ...(clubCountries !== undefined ? { clubCountries } : {}),
    _slim: true,
    _slimSeason: targetSeason,
  };
}

/** Returns the resource key for a compactCatalogueSeed descriptor, or null. */
export function compactCatalogueSeedKey(seed) {
  if (!seed?.season || !seed?.kind) return null;
  return `compact-catalogue:${seed.season}:${seed.kind}:${seed.generation || ""}`;
}

/**
 * Resolves a resource from an SSR bootstrap object, synthesizing `compact-catalogue:*`
 * synchronously from `bootstrap.resources.manifest` when `compactCatalogueSeed` is present.
 * Memoized per bootstrap object via WeakMap so React `useSyncExternalStore` receives a
 * referentially stable snapshot on both server and client.
 */
export function resolveBootstrapResource(bootstrap, key) {
  if (!bootstrap || typeof bootstrap !== "object") return undefined;
  if (bootstrap.resources && Object.hasOwn(bootstrap.resources, key)) {
    return bootstrap.resources[key];
  }
  const seed = bootstrap.compactCatalogueSeed;
  const manifest = bootstrap.resources?.manifest;
  if (!seed || !manifest) return undefined;
  const expectedKey = compactCatalogueSeedKey(seed);
  if (!expectedKey || key !== expectedKey) return undefined;

  let byKey = derivedCatalogueCache.get(bootstrap);
  if (!byKey) {
    byKey = new Map();
    derivedCatalogueCache.set(bootstrap, byKey);
  }
  if (byKey.has(key)) return byKey.get(key);

  const value = {
    meta: { retrievedAt: manifest.retrievedAt, storage: manifest.storage },
    competitions: compactCatalogue(manifest, seed.season),
    teams: [],
    matches: [],
    appearances: [],
    fixtures: [],
    metrics: [],
  };
  byKey.set(key, value);
  return value;
}
