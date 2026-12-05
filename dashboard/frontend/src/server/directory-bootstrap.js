// Server-side ISR bootstrap for strategic directory & ranking pages (OPT-3A).
// Seeds exact client `useResource` keys so cold SSR HTML paints real content without loading skeletons,
// while failing gracefully to `null` during offline builds or transient API outages.
import { API_ORIGIN } from "../api-origin.js";
import { edgeKeyHeaders } from "./api-edge-key.js";
import { currentSeason } from "./report-data.js";
import {
  calendarPlace,
  seasonBounds,
  weekFilters,
} from "../services/calendar-week.js";
import { parisDay } from "../services/fixtures.js";
import { archiveSeasons } from "../../../shared/archive.js";

const servesCupWorkerIndex = (manifest) =>
  manifest?.capabilities?.cupWorkerIndex === true;
const breakoutEntries = (body) =>
  (body?.rows || []).map((row) => ({ ...row, score: row.percentile }));

const origin = process.env.NEXT_PUBLIC_API_ORIGIN || API_ORIGIN;
const BOOTSTRAP_BUDGET_MS = 2000;
const CALENDAR_BOOTSTRAP_PAGES = 4;

const ROUTE_PATH = Object.freeze({
  "power-ranking": "/power-ranking",
  "classement-joueurs": "/classement-joueurs",
  competitions: "/competitions",
  nations: "/nations",
  matchs: "/matchs",
  archives: "/archives",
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
) {
  const page = ROUTE_PATH[kind];
  if (!page) return null;
  try {
    const signal = fetchJson === serverJson ? AbortSignal.timeout(BOOTSTRAP_BUDGET_MS) : undefined;
    const manifest = await fetchJson("/api/dashboard/manifest", { revalidate: 60, signal });
    if (!manifest || typeof manifest !== "object") return null;

    const season = manifest.defaultSeason || currentSeason();
    const generation =
      manifest.publicationVersion || manifest.scouting?.sourceDigest || "";
    const resources = { manifest };

    if (kind === "power-ranking") {
      const [playersBody, clubsBody] = await Promise.all([
        quiet(
          fetchJson(
            "/api/rankings/power?" +
              new URLSearchParams({
                kind: "players",
                season,
                scope: "all",
                limit: "50",
                page: "1",
                universe: "men",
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
        resources[`power-ranking:all:${season}:men:all:1`] = playersBody;
      }
      if (clubsBody?.rows) {
        resources[`power-ranking:clubs:${season}`] = clubsBody.rows;
      }
    } else if (kind === "classement-joueurs") {
      const [rankingBody, breakoutsBody] = await Promise.all([
        quiet(
          fetchJson(
            "/api/rankings/power?" +
              new URLSearchParams({ kind: "players", season, limit: "30" }),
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
      if (rankingBody?.rows) {
        resources[`power-ranking:players:${season}`] = rankingBody.rows;
      }
      if (breakoutsBody) {
        resources[`power-ranking:breakouts:${season}`] = breakoutEntries(breakoutsBody);
      }
    } else if (kind === "nations") {
      const nationsBody = await quiet(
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
      const [resultsIndex, goalsIndex] = await Promise.all([
        quiet(fetchJson("/api/archives/index?kind=results", { revalidate: 3600, signal })),
        quiet(fetchJson("/api/archives/index?kind=goals", { revalidate: 3600, signal })),
      ]);
      if (resultsIndex || goalsIndex) {
        resources[`archive:indexes:${generation}`] = archiveSeasons(resultsIndex, goalsIndex);
      }
    }

    return {
      resources,
      state: { page, season },
      createdAt: now,
    };
  } catch {
    return null;
  }
}
