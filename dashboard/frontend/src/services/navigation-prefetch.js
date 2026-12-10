import { actorReadKey, actorReadParams } from "./actor-reads.js";
import {
  compactGeneration,
  mergeActorPages,
  readCompactPages,
  supportsCompactRead,
} from "./compact-reads.js";
import { matchResourceKey } from "./match-resources.js";
import { publicPathname, routeExists } from "./route-data.js";
import { cachedResource, json, primeHeldResource } from "./resources.js";

const MATCH_ID_RE = /^m_(?:[A-Za-z0-9]{6}|v\d{7})$/;
const SKIP_ROUTE_PREFETCH = new Set(["/connexion", "/compte", "/rapport"]);

/**
 * Resolve a same-origin internal link to a Next.js `router.prefetch()` target (`pathname + search`),
 * or `null` for external links, non-page paths, account/report routes, or the current URL.
 */
export function routePrefetchTarget(href, currentHref) {
  let url, current;
  try {
    url = new URL(href, currentHref);
    current = new URL(currentHref);
  } catch {
    return null;
  }
  if (
    url.origin !== current.origin ||
    !/^https?:$/.test(url.protocol) ||
    url.username ||
    url.password
  )
    return null;
  const clean = publicPathname(url.pathname);
  if (SKIP_ROUTE_PREFETCH.has(clean) || !routeExists(clean)) return null;
  if (url.pathname === current.pathname && url.search === current.search) return null;
  return `${url.pathname}${url.search}`;
}

/** Build the match summary resource intent for a `/matchs?id=m_...` link. */
export function matchIntent(href, currentHref, football) {
  if (football?.manifest?.storage !== "aws-relational") return null;
  let url, current;
  try {
    url = new URL(href, currentHref);
    current = new URL(currentHref);
  } catch {
    return null;
  }
  if (
    url.origin !== current.origin ||
    !/^https?:$/.test(url.protocol) ||
    url.username ||
    url.password
  )
    return null;
  if ((url.searchParams.get("v") || "") !== (current.searchParams.get("v") || ""))
    return null;
  if (!/^\/matchs\/?$/.test(url.pathname)) return null;
  const id = (url.searchParams.get("id") || "").trim();
  if (!MATCH_ID_RE.test(id)) return null;
  return {
    kind: "match",
    id,
    key: matchResourceKey(football.manifest, "summary", id),
    manifest: football.manifest,
  };
}

export function prefetchMatch(
  intent,
  {
    prime = primeHeldResource,
    cached = cachedResource,
    readJson = json,
    signal: callerSignal,
  } = {},
) {
  if (callerSignal?.aborted) return Promise.resolve();
  if (cached(intent.key) !== undefined) return Promise.resolve();
  const load = async ({ signal } = {}) => {
    const body = await readJson(
      `/api/matches/${encodeURIComponent(intent.id)}/summary`,
      { signal },
    );
    const match = body?.data?.match;
    if (!match || match.id !== intent.id) throw new Error("Identit\u00e9 incoh\u00e9rente.");
    return match;
  };
  return callerSignal
    ? prime(intent.key, load, { signal: callerSignal })
    : prime(intent.key, load);
}

/** Dispatch either player/club or match hover/tap prefetching. */
export function prefetchNavigationIntent(intent, options = {}) {
  if (!intent) return Promise.resolve();
  return intent.kind === "match"
    ? prefetchMatch(intent, options)
    : prefetchActor(intent, options);
}

/** Build the exact actor key used by FootballProvider for a destination. */
export function actorIntent(href, currentHref, football) {
  if (
    !football?.manifest ||
    football.manifest.capabilities?.actorSummary !== true
  )
    return null;
  let url, current;
  try {
    url = new URL(href, currentHref);
    current = new URL(currentHref);
  } catch {
    return null;
  }
  if (
    url.origin !== current.origin ||
    !/^https?:$/.test(url.protocol) ||
    url.username ||
    url.password
  )
    return null;
  if (
    (url.searchParams.get("v") || "") !== (current.searchParams.get("v") || "")
  )
    return null;
  const kind = /^\/joueurs\/?$/.test(url.pathname)
    ? "player"
    : /^\/clubs\/?$/.test(url.pathname)
      ? "club"
      : null;
  const id = url.searchParams.get("id");
  if (
    !kind ||
    !new RegExp(`^${kind === "player" ? "p" : "t"}_(?:[A-Za-z0-9]{6}|v\\d{7})$`).test(
      id || "",
    ) ||
    !supportsCompactRead(football.manifest, kind)
  )
    return null;
  const season = url.searchParams.get("season") || football.season;
  if (
    !season ||
    !football.manifest.seasons?.some((entry) => entry.id === season) ||
    !compactGeneration(football.manifest)
  )
    return null;
  const params = actorReadParams(football.manifest, kind, {
    id,
    season,
  });
  return {
    kind,
    params,
    key: actorReadKey(kind, params),
    manifest: football.manifest,
  };
}

export function prefetchActor(
  intent,
  {
    prime = primeHeldResource,
    cached = cachedResource,
    read = readCompactPages,
    merge = mergeActorPages,
    signal: callerSignal,
  } = {},
) {
  if (callerSignal?.aborted) return Promise.resolve();
  if (cached(intent.key) !== undefined) return Promise.resolve();
  const load = async ({ signal } = {}) => {
    const result = await read(intent.kind, intent.params, { signal });
    if (
      String(result.meta?.generation || "") !== String(intent.params.generation)
    )
      throw new Error("Publication modifiée.");
    const expected =
      intent.params[intent.kind === "player" ? "player" : "team"];
    if (
      !result.pages?.length ||
      result.pages.some(
        (page) =>
          page.meta?.actor?.kind !== intent.kind ||
          page.meta?.actor?.id !== expected,
      )
    )
      throw new Error("Identit\u00e9 incoh\u00e9rente.");
    const data = merge(result, intent.manifest, intent.params.season);
    data.meta.actorScope = intent.params.leagues;
    return data;
  };
  return callerSignal
    ? prime(intent.key, load, { signal: callerSignal })
    : prime(intent.key, load);
}

/** Bounded intent scheduler with per-job AbortController cancellation on hover leave or stop. */
export function createIntentScheduler(
  start,
  { limit = 2, maxQueued = 2 } = {},
) {
  let active = 0,
    stopped = false;
  const queued = new Map(),
    running = new Set(),
    controllers = new Map();
  const pump = () => {
    while (!stopped && active < limit && queued.size) {
      const [key, item] = queued.entries().next().value;
      queued.delete(key);
      running.add(key);
      const controller = new AbortController();
      controllers.set(key, controller);
      active++;
      Promise.resolve()
        .then(() => start(item, { signal: controller.signal }))
        .catch(() => {})
        .finally(() => {
          active--;
          running.delete(key);
          if (controllers.get(key) === controller) controllers.delete(key);
          pump();
        });
    }
  };
  return {
    add(item) {
      if (
        stopped ||
        queued.has(item.key) ||
        running.has(item.key) ||
        queued.size >= maxQueued
      )
        return;
      queued.set(item.key, item);
      pump();
    },
    cancel(key) {
      queued.delete(key);
      const controller = controllers.get(key);
      if (controller) {
        controllers.delete(key);
        controller.abort();
      }
    },
    stop() {
      stopped = true;
      queued.clear();
      for (const controller of controllers.values()) controller.abort();
      controllers.clear();
    },
    pending() {
      return { active, queued: queued.size };
    },
  };
}
