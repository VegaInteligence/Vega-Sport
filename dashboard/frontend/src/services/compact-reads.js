import { publicApiFetch, wasPublicApiThrottle } from "./public-api-fetch.js";
import {
  isExplicitPublication,
  notifyPublicationChanged,
  PUBLICATION_UNAVAILABLE,
} from "./publication-change.js";
import { apiUrl } from "../data-url.js";
import { europeFocusIds } from "../../../shared/competition-scope.js";
import { advancedQuery, EMPTY_ADVANCED } from "./advanced-filters.js";
import {
  acceptMediaPayload,
  mediaRepresentationEnabled,
} from "./media-registry.js";

export function supportsCompactRead(manifest, kind, { ranking } = {}) {
  return (
    manifest?.storage === "aws-relational" &&
    manifest.capabilities?.compactReads?.[kind] === true &&
    (kind !== "players" ||
      ranking !== "grade" ||
      manifest.capabilities.playerGradeRanking === true)
  );
}

export const compactGeneration = (manifest) =>
  manifest?.publicationVersion || manifest?.scouting?.sourceDigest || "";

/** Catalogue identities keep the selected edition's counts without its rows. */
export function compactCatalogue(manifest, season) {
  const catalog = new Map(
    (manifest?.competitions || []).map((item) => [item.id, item]),
  );
  return (
    manifest?.seasons?.find((item) => item.id === season)?.chunks || []
  ).map((chunk) => {
    const competition =
        chunk.competitions?.find((item) => item.id === chunk.leagueId) || {},
      count = chunk.meta?.matchCount ?? competition.sampleMatches ?? 0;
    return {
      ...catalog.get(chunk.leagueId),
      ...competition,
      id: chunk.leagueId,
      sampleMatches: count,
      sampleSeasons: count ? [season] : [],
    };
  });
}

/** null means all; [] means the intersection really is empty. */
export function directoryScopeIds(manifest, season, focus, filters = {}) {
  let ids = focus === "europe" ? europeFocusIds(manifest) : null;
  for (const selection of [
    filters.league && filters.league !== "all" ? [filters.league] : [],
    filters.leagues || [],
  ]) {
    if (!selection.length) continue;
    ids = new Set(selection.filter((id) => !ids || ids.has(id)));
  }
  if (!ids) return null;
  const published = new Set(
    manifest?.seasons
      ?.find((item) => item.id === season)
      ?.chunks?.map((chunk) => chunk.leagueId) || [],
  );
  return [...ids].filter((id) => published.has(id)).sort();
}

export const compactScope = (ids) =>
  ids == null
    ? "all"
    : ids.length
      ? [...new Set(ids)].sort().join(",")
      : "none";

export function compactQuery(values) {
  return new URLSearchParams(
    Object.entries(values)
      .filter(
        ([, value]) => value !== undefined && value !== null && value !== "",
      )
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([key, value]) => [key, String(value)]),
  ).toString();
}

export function playerReadParams(
  f,
  {
    sort,
    ranking = f.filters.ranking,
    page = 1,
    limit = 20,
    cohort = false,
    minTotalMinutes = null,
    teams = null,
  } = {},
) {
  const filters = f.filters,
    advanced = cohort
      ? { ...filters.advanced, positions: [], grade: null, minScore: null, conditions: [] }
      : filters.advanced || EMPTY_ADVANCED;
  const advQuery = advancedQuery(advanced);
  // Zero-downtime progressive capability: only forward smin when advertised by the API (GH #441).
  if (!cohort && f.manifest?.capabilities?.playerScoreMin !== true) {
    delete advQuery.smin;
  }
  // A cohort is its players' profiles. Where the API gives them alone, the request names
  // no publication: the API validates the answer by what it is made from, and whoever
  // holds it (this browser, the distribution) keeps it until that changes. Named by the
  // publication, it was read again every five minutes: 5 MB that had not changed.
  const generation = compactGeneration(f.manifest);
  const profiles = cohort && f.manifest?.capabilities?.playerProfiles === true;
  const versionedDirectory =
    !cohort &&
    !isExplicitPublication(generation) &&
    f.manifest?.capabilities?.versionedReads?.players === true;
  const supportsCohortFilters =
    cohort && f.manifest?.capabilities?.playerCohortFilters === true;
  const cleanTeams =
    supportsCohortFilters && Array.isArray(teams) && teams.length > 0 && teams.length <= 60
      ? [...new Set(teams)].sort().join(",")
      : undefined;
  const cleanMinTotalMinutes =
    supportsCohortFilters && Number.isFinite(minTotalMinutes) && minTotalMinutes > 0
      ? Math.floor(minTotalMinutes)
      : undefined;
  return {
    season: f.season,
    leagues: compactScope(
      directoryScopeIds(f.manifest, f.season, f.focus, filters),
    ),
    generation: profiles || versionedDirectory ? undefined : generation,
    ...(profiles ? { detail: "profile" } : {}),
    q: cohort ? "" : filters.query,
    minutes: cohort ? 0 : filters.minutes,
    ...(cleanMinTotalMinutes ? { minTotalMinutes: cleanMinTotalMinutes } : {}),
    ...(cleanTeams ? { teams: cleanTeams } : {}),
    basis: cohort ? "total" : filters.basis,
    match: filters.match !== "all" ? filters.match : "",
    ...advQuery,
    ranking: cohort || ranking === "all" ? "" : ranking,
    sort: cohort ? "name" : sort?.key || "score",
    direction: cohort ? "asc" : sort?.direction || "desc",
    page,
    limit,
    // A cohort is read whole: the API gives it in one page when it can, where it
    // took twenty pages of a hundred players, each worked out from the whole cohort.
    ...(cohort && f.manifest?.capabilities?.wholeSelection === true
      ? { whole: 1 }
      : {}),
  };
}

// The lines (`pos`) that hold a role group: the API's M line includes the attacking
// midfielders and its A line the forwards, the two halves of the offensive group.
const GROUP_LINES = { G: "G", D: "D", M: "M", O: "M,A" };

/**
 * The filter of a player's comparison read: his role group itself where the API filters
 * on it, otherwise the lines that hold it. A forward's page read the midfielders too
 * (3,081 players in two reads for the Top 7 and UEFA cups on 11 November 2026) and kept
 * its own group of them.
 */
export function cohortGroupParams(manifest, group) {
  if (!Object.hasOwn(GROUP_LINES, group ?? "")) return {};
  return manifest?.capabilities?.roleGroups === true
    ? { group }
    : { pos: GROUP_LINES[group] };
}

/** The answer of a read made under the current publication, given to the one the site
 * holds: its callers keep their key and their check (`meta.generation` is the held one);
 * `servedGeneration` says which publication answered. */
function heldPublication(body, held) {
  if (!held || !body?.meta || body.meta.generation === held) return body;
  body.meta.servedGeneration = body.meta.generation;
  body.meta.generation = held;
  if (body.pagination) body.pagination.generation = held;
  return body;
}

/**
 * An advertised compact route must fail visibly; never fall back to a bulk read.
 *
 * A read pinned to the publication the site holds is refused (409) once the worker has
 * published a newer one, until the site re-reads its manifest (every four minutes). It is
 * then read once more without the pin, so the current publication answers it, and the site
 * is told to re-read its manifest: the refusal is never shown (its text was, as it came,
 * in the player's performance window).
 * `recover: false` leaves the refusal to readCompactPages, which reads its pages again
 * from the first.
 */
export async function readCompact(
  kind,
  params,
  { signal, fetcher = fetch, recover = true } = {},
) {
  try {
    return await readCompactOnce(kind, params, { signal, fetcher });
  } catch (error) {
    if (
      !recover ||
      error?.status !== 409 ||
      !params.generation ||
      params.versioned ||
      params.v ||
      // A publication asked for by the link (?v=) is shown or refused, never another.
      isExplicitPublication(params.generation) ||
      signal?.aborted
    )
      throw error;
    notifyPublicationChanged();
    const body = await readCompactOnce(
      kind,
      { ...params, generation: undefined },
      { signal, fetcher },
    );
    return heldPublication(body, params.generation);
  }
}

async function readCompactOnce(kind, params, { signal, fetcher }) {
  signal?.throwIfAborted();
  // `versioned`: the API validates this read by its own version. Its address names no
  // publication, so what a browser or the distribution holds is not asked again in full
  // at each publication (every five minutes while anything is collected); the answer
  // is the current one, and takes the publication the site holds.
  const { versioned, ...named } = params;
  const query = compactQuery({
    ...named,
    ...(versioned ? { generation: undefined } : {}),
    ...(kind !== "presence" && mediaRepresentationEnabled() ? { media: 1 } : {}),
  });
  const response = await publicApiFetch(
    apiUrl(`/api/read/${kind}?${query}`),
    {
      signal,
      headers: { Accept: "application/json" },
    },
    fetcher,
  );
  let body;
  try {
    body = await response.json();
  } catch {
    if (response.status === 409) {
      const error = new Error(PUBLICATION_UNAVAILABLE);
      error.status = 409;
      throw error;
    }
    throw new Error("La réponse des données est invalide.");
  }
  if (!response.ok || body.error) {
    // A refused publication is the site's to recover, never the reader's to act on.
    const error = new Error(
      response.status === 409
        ? PUBLICATION_UNAVAILABLE
        : body.error?.message ||
            `Données indisponibles (HTTP ${response.status}).`,
    );
    error.status = response.status;
    if (body.error?.code) error.code = body.error.code;
    error.throttled = wasPublicApiThrottle(response);
    throw error;
  }
  if (versioned && params.generation && body.meta?.version) {
    body.meta.generation = params.generation;
    if (body.pagination) body.pagination.generation = params.generation;
  }
  const generation = body.pagination?.generation || body.meta?.generation;
  if (
    !body.data ||
    !generation ||
    (params.generation && params.generation !== generation)
  )
    throw new Error("La publication reçue ne correspond pas à la sélection.");
  acceptMediaPayload(`/api/read/${kind}`, body);
  return body;
}

/** Exact selected actor matches, split only to respect the API's 200-ID budget. */
export async function readPlayerDiscipline(
  manifest,
  season,
  player,
  matchIds,
  { signal, fetcher = fetch } = {},
) {
  const ids = [
      ...new Set(matchIds.filter((id) => /^m_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id))),
    ].sort(),
    totals = { yellow: 0, directRed: 0, secondYellow: 0, covered: 0, total: 0 };
  let generation = compactGeneration(manifest);
  for (let offset = 0; offset < ids.length; offset += 200) {
    signal?.throwIfAborted();
    const batch = ids.slice(offset, offset + 200),
      result = await readCompact(
        "discipline",
        {
          season,
          player,
          matches: batch.join(","),
          generation,
        },
        { signal, fetcher },
      );
    generation ||= result.meta.generation;
    const counts = result.data;
    if (
      Object.keys(totals).some(
        (key) => !Number.isSafeInteger(counts[key]) || counts[key] < 0,
      ) ||
      counts.covered > counts.total ||
      counts.total > batch.length
    )
      throw new Error(
        "La couverture des événements disciplinaires est invalide.",
      );
    for (const key of Object.keys(totals)) totals[key] += counts[key];
  }
  signal?.throwIfAborted();
  return totals;
}

/** Explicit analysis/detail intent only: complete aggregates or one actor, one generation. */
export async function readCompactPages(
  kind,
  params,
  { signal, fetcher = fetch, onPage, parallelPages = false } = {},
) {
  const pages = [],
    seen = new Set();
  // The first page is read alone: it gives the number of pages, and what fences the
  // others. Those are then read side by side, a pair at a time where `parallelPages`
  // is true, or as many at a time as it says.
  const width =
    parallelPages === true
      ? 2
      : Math.max(1, Math.floor(Number(parallelPages) || 1));
  let generation = params.generation,
    version,
    expectedPages,
    expectedTotal;
  const isClubPreview =
    kind === "club" &&
    params.detail === "preview" &&
    !/shots/.test(params.include || "");
  const limit =
    (!isClubPreview && /(?:appearances|shots)/.test(params.include || "")) ||
    (kind === "player" && params.detail !== "summary")
      ? 25
      : params.limit || 100;
  const load = (page) =>
    readCompact(
      kind,
      { ...params, page, limit, generation, ...(version ? { v: version } : {}) },
      { signal, fetcher, recover: false },
    );
  function accept(result, page) {
    signal?.throwIfAborted();
    const pagination = result.pagination;
    if (
      !pagination ||
      pagination.page !== page ||
      !Number.isInteger(pagination.pages) ||
      pagination.pages < 1 ||
      !Number.isInteger(pagination.total) ||
      pagination.total < 0 ||
      (expectedPages != null &&
        (expectedPages !== pagination.pages ||
          expectedTotal !== pagination.total))
    )
      throw new Error("La pagination des données est invalide.");
    // An answer that names its own version fences its next pages with it (`v`); any
    // other, with the publication it was read in.
    if ((params.versioned || !params.generation) && result.meta?.version) {
      version ||= result.meta.version;
      if (result.meta.version !== version)
        throw new Error("La publication reçue ne correspond pas à la sélection.");
    } else generation ||= pagination.generation;
    expectedPages = pagination.pages;
    expectedTotal = pagination.total;
    const ids =
      kind === "players" || kind === "clubs"
        ? (result.data[kind] || []).map((row) => row.playerId || row.id)
        : [
            ...new Set(
              [
                ...(result.data.matches || []),
                ...(result.data.fixtures || []),
              ].map((row) => row.id),
            ),
          ];
    if (
      !Number.isInteger(pagination.limit) ||
      pagination.limit < 1 ||
      ids.length !==
        Math.min(
          pagination.limit,
          Math.max(0, expectedTotal - (page - 1) * pagination.limit),
        ) ||
      ids.some((id) => !id || seen.has(id)) ||
      new Set(ids).size !== ids.length
    )
      throw new Error("La page reçue est incomplète ou contient des doublons.");
    ids.forEach((id) => seen.add(id));
    pages.push(result.data);
    onPage?.({ page, pages: expectedPages, total: expectedTotal });
    if (page === expectedPages && seen.size !== expectedTotal)
      throw new Error("La cohorte reçue est incomplète.");
    if (page > expectedPages)
      throw new Error("La pagination des données est invalide.");
    return { pages, meta: result.meta, pagination };
  }
  async function readAll() {
    let final;
    for (let first = 1; first <= (expectedPages ?? 1);) {
      signal?.throwIfAborted();
      const count = Math.min(width, (expectedPages ?? 1) - first + 1);
      const settled = await Promise.allSettled(
        Array.from({ length: count }, (_, index) => load(first + index)),
      );
      signal?.throwIfAborted();
      for (const item of settled)
        if (
          item.status === "rejected" &&
          (width === 1 ||
            item.reason?.throttled ||
            ![502, 503, 504].includes(item.reason?.status))
        )
          throw item.reason;
      for (let index = 0; index < settled.length; index++) {
        signal?.throwIfAborted();
        const item = settled[index];
        const result =
          item.status === "fulfilled" ? item.value : await load(first + index);
        final = accept(result, first + index);
      }
      first += count;
    }
    return final;
  }
  const held = params.versioned ? undefined : params.generation,
    // A publication asked for by the link (?v=): its pages are read again only when the
    // selection's own version changed, and still at that publication.
    explicit = !params.versioned && isExplicitPublication(params.generation);
  try {
    return await readAll();
  } catch (error) {
    // The selection's version, or the publication its pages are fenced by, changed
    // between two of its pages (or the site holds a publication no longer served): it is
    // read again from the first one, once, without the stale fence. Its pages are then
    // all of the publication that first page gives, never of two.
    if (error?.status !== 409 || signal?.aborted || (explicit && !version))
      throw error;
    if (!version) notifyPublicationChanged();
    pages.length = 0;
    seen.clear();
    version = expectedPages = expectedTotal = undefined;
    generation =
      params.versioned || explicit ? params.generation : undefined;
    const result = await readAll();
    return heldPublication(result, held);
  }
}

export function mergeActorPages(result, manifest, season) {
  const names = [
    "matches",
    "fixtures",
    "appearances",
    "teams",
    "competitions",
    "metrics",
  ];
  const playerScores = Object.assign(
    {},
    ...result.pages.map((page) => page?.playerScores || {}),
  );
  return {
    meta: {
      storage: manifest.storage,
      currentSeason: season,
      ...result.pages[0]?.meta,
      ...result.meta,
      complete: true,
    },
    ...(Object.keys(playerScores).length ? { playerScores } : {}),
    ...Object.fromEntries(
      names.map((name) => [
        name,
        [
          ...new Map(
            result.pages
              .flatMap((page) => page[name] || [])
              .map((row) => [row.id || row.key, row]),
          ).values(),
        ],
      ]),
    ),
  };
}
