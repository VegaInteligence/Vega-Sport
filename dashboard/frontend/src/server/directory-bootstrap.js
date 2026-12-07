// Server-side ISR bootstrap for strategic directory & ranking pages (OPT-3A).
// Seeds exact client `useResource` keys so cold SSR HTML paints real content without loading skeletons,
// while failing gracefully to `null` during offline builds or transient API outages.
import { API_ORIGIN } from "../api-origin.js";
import { edgeKeyHeaders } from "./api-edge-key.js";
import { runWithDeadline } from "./bootstrap-deadline.js";
import { currentSeason } from "./report-data.js";
import {
  calendarPlace,
  seasonBounds,
  weekFilters,
} from "../services/calendar-week.js";
import { parisDay } from "../services/fixtures.js";
import { archiveSeasons } from "../../../shared/archive.js";
import {
  compactGeneration,
  compactQuery,
  compactScope,
  directoryScopeIds,
  playerReadParams,
  supportsCompactRead,
} from "../services/compact-reads.js";
import { isExplicitPublication } from "../services/publication-change.js";
import { EMPTY_ADVANCED } from "../services/advanced-filters.js";
import {
  PLAYER_RANKINGS,
  playerDirectoryRanking,
} from "../services/player-leaderboard.js";
import { slimBootstrapManifest } from "../services/bootstrap-manifest.js";

const servesCupWorkerIndex = (manifest) =>
  manifest?.capabilities?.cupWorkerIndex === true;
const breakoutEntries = (body) =>
  (body?.rows || []).map((row) => ({ ...row, score: row.percentile }));
const normalizeLevelBody = (body) =>
  body
    ? {
        ...body,
        role: body.position ?? body.role ?? null,
        rows: (body.rows || []).map((r) => ({
          ...r,
          role: r.positionKey ?? r.role ?? null,
          roleRank: r.positionRank ?? r.roleRank ?? null,
        })),
      }
    : null;

const origin = process.env.NEXT_PUBLIC_API_ORIGIN || API_ORIGIN;
const BOOTSTRAP_BUDGET_MS = 1600;
const CALENDAR_BOOTSTRAP_PAGES = 4;

const ROUTE_PATH = Object.freeze({
  "power-ranking": "/power-ranking",
  "classement-joueurs": "/classement-joueurs",
  competitions: "/competitions",
  nations: "/nations",
  matchs: "/matchs",
  archives: "/archives",
  clubs: "/clubs",
  joueurs: "/joueurs",
});

async function serverJson(path, { revalidate = 300, signal } = {}) {
  const response = await fetch(origin + path, {
    next: { revalidate },
    headers: { Accept: "application/json", ...edgeKeyHeaders() },
    signal: signal || AbortSignal.timeout(BOOTSTRAP_BUDGET_MS),
  });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`Directory bootstrap unavailable (${response.status})`);
  return response.json();
}

const quiet = (promise) => promise.catch(() => null);

async function readCalendarWeekServer(filters, fetchJson, signal) {
  if (!filters) return null;
  const matches = [];
  let cursor = null;
  let generation = null;
  let complete = false;
  for (let page = 0; page < CALENDAR_BOOTSTRAP_PAGES; page++) {
    const params = new URLSearchParams(filters);
    if (cursor) params.set("cursor", cursor);
    const body = await quiet(fetchJson(`/api/fixtures?${params.toString()}`, { revalidate: 120, signal }));
    if (!body?.data?.matches || !body?.pagination) return null;
    if (generation !== null && body.pagination.generation !== generation) return null;
    generation = body.pagination.generation;
    matches.push(...body.data.matches);
    cursor = body.pagination.nextCursor;
    if (!cursor) {
      complete = true;
      break;
    }
  }
  if (!matches.length && !complete) return null;
  const last = matches.at(-1)?.date || null;
  return { matches, complete, generation, last };
}

export async function prepareDirectoryBootstrap(
  kind,
  fetchJson = serverJson,
  now = Date.now(),
  { timeoutMs } = {},
) {
  const page = ROUTE_PATH[kind];
  if (!page) return null;
  const effectiveTimeout =
    timeoutMs !== undefined
      ? timeoutMs
      : fetchJson === serverJson
        ? BOOTSTRAP_BUDGET_MS
        : 0;
  try {
    return await runWithDeadline(
      async (signal) => {
        const canSpeculate = fetchJson === serverJson;
        const optimisticSeason = currentSeason(new Date(now));

        // 1-RTT parallel fetch: fire manifest alongside season-known directory queries.
        const manifestPromise = fetchJson("/api/dashboard/manifest", { revalidate: 60, signal });
        let speculative = null;
        if (canSpeculate) {
          if (kind === "power-ranking") {
            speculative = Promise.all([
              quiet(
                fetchJson(
                  "/api/rankings/level?" +
                    new URLSearchParams({
                      season: optimisticSeason,
                      universe: "men",
                      limit: "50",
                      page: "1",
                    }),
                  { revalidate: 300, signal },
                ),
              ),
              quiet(
                fetchJson(
                  "/api/rankings/power?" +
                    new URLSearchParams({ kind: "clubs", season: optimisticSeason, limit: "200" }),
                  { revalidate: 300, signal },
                ),
              ),
            ]);
          } else if (kind === "classement-joueurs") {
            speculative = Promise.all([
              quiet(
                fetchJson(
                  "/api/rankings/award?" +
                    new URLSearchParams({ season: optimisticSeason, limit: "30" }),
                  { revalidate: 300, signal },
                ),
              ),
              quiet(
                fetchJson(
                  "/api/rankings/breakouts?" + new URLSearchParams({ season: optimisticSeason }),
                  { revalidate: 300, signal },
                ),
              ),
            ]);
          } else if (kind === "nations") {
            speculative = quiet(
              fetchJson(`/api/nations?${new URLSearchParams({ season: optimisticSeason })}`, {
                revalidate: 300,
                signal,
              }),
            );
          } else if (kind === "archives") {
            speculative = Promise.all([
              quiet(fetchJson("/api/archives/index?kind=results", { revalidate: 3600, signal })),
              quiet(fetchJson("/api/archives/index?kind=goals", { revalidate: 3600, signal })),
            ]);
          }
        }

        const manifest = await manifestPromise;
        if (!manifest || typeof manifest !== "object") return null;

        const season = manifest.defaultSeason || optimisticSeason;
        const generation =
          manifest.publicationVersion || manifest.scouting?.sourceDigest || "";
        const resources = {
          manifest: slimBootstrapManifest(manifest, {
            activeSeason: season,
            keepClubCountries: kind === "clubs" || kind === "competitions",
          }),
        };

        if (kind === "power-ranking") {
          const [playersBody, clubsBody] =
            speculative && season === optimisticSeason
              ? await speculative
              : await Promise.all([
                  quiet(
                    fetchJson(
                      "/api/rankings/level?" +
                        new URLSearchParams({
                          season,
                          universe: "men",
                          limit: "50",
                          page: "1",
                        }),
                      { revalidate: 300, signal },
                    ),
                  ),
                  quiet(
                    fetchJson(
                      "/api/rankings/power?" +
                        new URLSearchParams({ kind: "clubs", season, limit: "200" }),
                      { revalidate: 300, signal },
                    ),
                  ),
                ]);
          if (playersBody) {
            resources[`power-ranking:all:${season}:men:all:1`] = normalizeLevelBody(playersBody);
          }
          if (clubsBody?.rows) {
            resources[`power-ranking:clubs:${season}`] = clubsBody.rows;
          }
        } else if (kind === "classement-joueurs") {
          let rawAward, breakoutsBody;
          if (speculative && season === optimisticSeason) {
            [rawAward, breakoutsBody] = await speculative;
          } else {
            [rawAward, breakoutsBody] = await Promise.all([
              quiet(
                fetchJson(
                  "/api/rankings/award?" +
                    new URLSearchParams({ season, limit: "30" }),
                  { revalidate: 300, signal },
                ),
              ),
              quiet(
                fetchJson(
                  "/api/rankings/breakouts?" + new URLSearchParams({ season }),
                  { revalidate: 300, signal },
                ),
              ),
            ]);
          }
          const awardBody = rawAward?.rows
            ? { rows: rawAward.rows.map((row) => ({ ...row, rankingSource: "award" })) }
            : await quiet(
                fetchJson(
                  "/api/rankings/level?" +
                    new URLSearchParams({ season, universe: "men", limit: "30" }),
                  { revalidate: 300, signal },
                ),
              ).then((fallback) =>
                fallback?.rows
                  ? { rows: fallback.rows.map((row) => ({ ...row, rankingSource: "level" })) }
                  : null,
              );
          if (awardBody?.rows) {
            resources[`power-ranking:players:${season}`] = awardBody.rows;
          }
          if (breakoutsBody) {
            resources[`power-ranking:breakouts:${season}`] = breakoutEntries(breakoutsBody);
          }
        } else if (kind === "nations") {
          const nationsBody =
            speculative && season === optimisticSeason
              ? await speculative
              : await quiet(
                  fetchJson(`/api/nations?${new URLSearchParams({ season })}`, {
                    revalidate: 300,
                    signal,
                  }),
                );
          if (nationsBody?.data) {
            resources[`nations:${season}`] = nationsBody.data;
          }
        } else if (kind === "competitions") {
          if (servesCupWorkerIndex(manifest)) {
            const workerCups = await quiet(
              fetchJson("/api/cup-index?kind=worker", { revalidate: 300, signal }),
            );
            if (workerCups) resources["cup-worker-index"] = workerCups;
          } else {
            const legacyCups = await quiet(
              fetchJson("/api/cup-index?kind=supplemental", { revalidate: 300, signal }),
            );
            if (legacyCups) resources["supplemental-cup-index"] = legacyCups;
          }
        } else if (kind === "matchs") {
          const bounds = seasonBounds(manifest, season);
          const place = calendarPlace({ today: parisDay(now), bounds });
          const filters = weekFilters({
            manifest,
            season,
            focus: "europe",
            league: "all",
            query: "",
            range: place.week,
          });
          if (filters) {
            const weekData = await readCalendarWeekServer(filters, fetchJson, signal);
            if (weekData) {
              resources[`calendar-week:${generation}:${JSON.stringify(filters)}:0`] = weekData;
            }
          }
        } else if (kind === "archives") {
          const [resultsIndex, goalsIndex] = speculative
            ? await speculative
            : await Promise.all([
                quiet(fetchJson("/api/archives/index?kind=results", { revalidate: 3600, signal })),
                quiet(fetchJson("/api/archives/index?kind=goals", { revalidate: 3600, signal })),
              ]);
          if (resultsIndex || goalsIndex) {
            resources[`archive:indexes:${generation}`] = archiveSeasons(resultsIndex, goalsIndex);
          }
        } else if (kind === "clubs") {
          if (supportsCompactRead(manifest, "clubs")) {
            const compactGen = compactGeneration(manifest);
            const versionedClubs =
              !isExplicitPublication(compactGen) &&
              manifest?.capabilities?.versionedReads?.clubs === true;
            const params = {
              season,
              leagues: compactScope(directoryScopeIds(manifest, season, "europe")),
              generation: compactGen,
              ...(versionedClubs ? { versioned: 1 } : {}),
              q: "",
              country: undefined,
              competition: undefined,
              page: 1,
              limit: 24,
            };
            const { versioned: _v, ...named } = params;
            const httpQuery = compactQuery({
              ...named,
              ...(versionedClubs ? { generation: undefined } : {}),
              ...(manifest.capabilities?.resolvedMedia ? { media: 1 } : {}),
            });
            const body = await quiet(
              fetchJson(`/api/read/clubs?${httpQuery}`, { revalidate: 300, signal }),
            );
            if (body?.data) {
              if (versionedClubs && compactGen && body.meta) {
                body.meta = { ...body.meta, generation: String(compactGen) };
              }
              resources[`compact:clubs:${compactQuery(params)}:`] = body;
              if (body.media) return { resources, state: { page, season }, media: body.media, createdAt: now };
            }
          }
        } else if (kind === "joueurs") {
          if (supportsCompactRead(manifest, "players")) {
            const compactGen = compactGeneration(manifest);
            const filters = {
              query: "",
              league: "all",
              leagues: [],
              minutes: 1,
              basis: "perMatch",
              ranking: "",
              match: "all",
              advanced: EMPTY_ADVANCED,
            };
            const ranking = playerDirectoryRanking(filters, true, true);
            const sort = PLAYER_RANKINGS[ranking]?.sort || { key: "grade", direction: "desc" };
            const params = playerReadParams(
              { manifest, season, focus: "europe", filters },
              { sort, ranking, page: 1 },
            );
            const clock = params.generation ? "" : compactGen;
            const httpQuery = compactQuery({
              ...params,
              ...(manifest.capabilities?.resolvedMedia ? { media: 1 } : {}),
            });
            const body = await quiet(
              fetchJson(`/api/read/players?${httpQuery}`, { revalidate: 300, signal }),
            );
            if (body?.data) {
              resources[`compact:players:${compactQuery(params)}:${clock}`] = body;
              if (body.media) return { resources, state: { page, season }, media: body.media, createdAt: now };
            }
          }
        }

        return {
          resources,
          state: { page, season },
          createdAt: now,
        };
      },
      effectiveTimeout,
      null,
    );
  } catch {
    return null;
  }
}
