import { publicApiFetch } from "./public-api-fetch.js";
import { apiUrl } from "../data-url.js";

const SEARCH_CACHE_MAX = 64;
const SEARCH_CACHE_TTL_MS = 60_000;
const CACHE_BY_FETCHER = new WeakMap();

export const hasBoundedSearch = (manifest) =>
  manifest?.storage === "aws-relational" &&
  manifest.capabilities?.boundedSearch === true;

export function canonicalSearchQuery(query) {
  return String(query || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .trim()
    .replace(/\s+/g, " ");
}

function fetcherCache(fetcher) {
  let cache = CACHE_BY_FETCHER.get(fetcher);
  if (!cache) {
    cache = new Map();
    CACHE_BY_FETCHER.set(fetcher, cache);
  }
  return cache;
}

export async function searchIdentities(
  query,
  season,
  { signal, fetcher = fetch, now = Date.now } = {},
) {
  const q = canonicalSearchQuery(query);
  if (q.length < 2 || !season)
    return {
      players: [],
      clubs: [],
      playersHasMore: false,
      clubsHasMore: false,
    };
  const cache = fetcherCache(fetcher);
  const key = `${season}\0${q}`;
  const ts = now();
  const hit = cache.get(key);
  if (hit && hit.expires > ts) {
    cache.delete(key);
    cache.set(key, hit);
    return hit.value;
  }
  if (hit) cache.delete(key);
  const params = new URLSearchParams({ q, season });
  const response = await publicApiFetch(
    apiUrl(`/api/search?${params}`),
    { signal },
    fetcher,
  );
  if (!response.ok)
    throw new Error("La recherche est momentanément indisponible.");
  const body = await response.json();
  if (
    !Array.isArray(body.players) ||
    !Array.isArray(body.clubs) ||
    body.players.length > 6 ||
    body.clubs.length > 4
  )
    throw new Error("Résultats de recherche invalides.");
  if (cache.size >= SEARCH_CACHE_MAX) cache.delete(cache.keys().next().value);
  cache.set(key, { value: body, expires: ts + SEARCH_CACHE_TTL_MS });
  return body;
}
