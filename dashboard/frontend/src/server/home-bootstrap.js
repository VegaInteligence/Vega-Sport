import {
  compactGeneration,
  compactQuery,
  compactScope,
} from "../services/compact-reads.js";
import { slimBootstrapManifest } from "../services/bootstrap-manifest.js";
import { europeFocusIds } from "../../../shared/competition-scope.js";
import { archiveSeason } from "../services/home-insights.js";
import { API_ORIGIN } from "../api-origin.js";
import { edgeKeyHeaders } from "./api-edge-key.js";
import { runWithDeadline } from "./bootstrap-deadline.js";
import { currentSeason } from "./report-data.js";
import {
  DEFAULT_HOME_STATE,
  normalizeHomeState,
} from "../services/home-bootstrap-preferences.js";
import { resolveHomeCountry } from "../services/home-country.js";
import { parisDay } from "../services/fixtures.js";

const origin = process.env.NEXT_PUBLIC_API_ORIGIN || API_ORIGIN;
const BOOTSTRAP_BUDGET_MS = 1600;

// Remember the last observed default Europe scope across warm serverless invocations purely
// as a 1-RTT speculative prefetch hint (always verified strictly against the live manifest).
let lastDefaultEuropeScope = "";

const quiet = (promise) => promise.catch(() => null);

async function serverJson(path, { revalidate = 60, signal } = {}) {
  const response = await fetch(origin + path, {
    next: { revalidate },
    headers: edgeKeyHeaders(),
    signal: signal || AbortSignal.timeout(BOOTSTRAP_BUDGET_MS),
  });
  if (!response.ok)
    throw new Error(`Initial data unavailable (${response.status})`);
  return response.json();
}

/**
 * `country`: the hosting's ISO-2 code of the visitor (x-vercel-ip-country), when there is one.
 * The result names it (`visitorCountry`) and the cards' country (`homeCountry`, the browser's
 * own rule: home-country.js), and seeds its read under the browser's key, so that the server
 * and the browser's first render pick the same matches (home-priority.js).
 */
export async function prepareHomeBootstrap(
  search,
  saved,
  fetchJson = serverJson,
  now = Date.now(),
  { country = null, timeoutMs } = {},
) {
  const normalized = normalizeHomeState(
    saved?.clientOnly ? DEFAULT_HOME_STATE : saved || DEFAULT_HOME_STATE,
  );
  const state = normalized.clientOnly
    ? normalizeHomeState(DEFAULT_HOME_STATE)
    : normalized;
  const visitorCountry = /^[A-Z]{2}$/.test(country || "") ? country : null;
  const homeCountry = resolveHomeCountry(
    state.preferences.homeCountry,
    visitorCountry,
  );
  const effectiveTimeout =
    timeoutMs !== undefined
      ? timeoutMs
      : fetchJson === serverJson
        ? BOOTSTRAP_BUDGET_MS
        : 0;

  return runWithDeadline(
    async (budget) => {
      const canSpeculate =
        fetchJson === serverJson &&
        !saved?.clientOnly &&
        !normalized.clientOnly &&
        !search.get("v");
      const optimisticSeason =
        search.get("season") || state.season || currentSeason(new Date(now));
      const optimisticArchive = archiveSeason(
        optimisticSeason,
        currentSeason(new Date(now)),
        now,
      );
      const optimisticFocus = ["all", "europe"].includes(search.get("focus"))
        ? search.get("focus")
        : state.preferences.focus;
      const optimisticLeague = search.get("league") || "all";
      const optimisticScope =
        optimisticLeague !== "all"
          ? compactScope([optimisticLeague])
          : state.preferences.favoriteLeagueIds.length
            ? compactScope(state.preferences.favoriteLeagueIds)
            : optimisticFocus === "all" && state.preferences.onboardingComplete
              ? compactScope(null)
              : lastDefaultEuropeScope;

      const optimisticHomeQuery =
        canSpeculate && optimisticSeason && optimisticScope
          ? compactQuery({
              season: optimisticSeason,
              leagues: optimisticScope,
              archive: optimisticArchive ? 1 : undefined,
            })
          : "";
      const optimisticLocalQuery =
        canSpeculate && optimisticSeason && homeCountry && !optimisticArchive
          ? compactQuery({
              season: optimisticSeason,
              country: homeCountry,
            })
          : "";

      // 1-RTT parallel fetch: fire manifest alongside optimistic home & home-local reads.
      const manifestPromise = fetchJson("/api/dashboard/manifest", {
        revalidate: 60,
        signal: budget,
      });
      const optimisticHomePromise = optimisticHomeQuery
        ? quiet(
            fetchJson(`/api/read/home?${optimisticHomeQuery}`, {
              revalidate: 60,
              signal: budget,
            }),
          )
        : null;
      const optimisticLocalPromise = optimisticLocalQuery
        ? quiet(
            fetchJson(`/api/read/home-local?${optimisticLocalQuery}`, {
              revalidate: 60,
              signal: budget,
            }),
          )
        : null;

      const manifest = await manifestPromise;
      const resources = {
        manifest: slimBootstrapManifest(manifest, {
          activeSeason: state.season || manifest?.defaultSeason || "",
          preserveClubIds: state.personalTeams,
        }),
      };
      const result = {
        resources,
        state,
        now,
        createdAt: now,
        homeReady: false,
        visitorCountry,
        homeCountry,
      };
      if (
        saved?.clientOnly ||
        normalized.clientOnly ||
        search.get("v") ||
        manifest.storage !== "aws-relational" ||
        !manifest.capabilities?.compactReads?.home
      )
        return result;
      const season = [
        search.get("season"),
        state.season,
        manifest.defaultSeason,
      ].find((value) => manifest.seasons?.some((entry) => entry.id === value));
      if (!season) return result;
      state.season = season;
      const focus = ["all", "europe"].includes(search.get("focus"))
        ? search.get("focus")
        : state.preferences.focus;
      const league = search.get("league") || "all";
      const isDefaultEurope =
        league === "all" &&
        !state.preferences.favoriteLeagueIds.length &&
        !(focus === "all" && state.preferences.onboardingComplete);
      const ids =
        league !== "all"
          ? [league]
          : state.preferences.favoriteLeagueIds.length
            ? state.preferences.favoriteLeagueIds
            : focus === "all" && state.preferences.onboardingComplete
              ? null
              : [...europeFocusIds(manifest)];
      const scopeValue = compactScope(ids);
      if (isDefaultEurope && scopeValue) lastDefaultEuropeScope = scopeValue;
      const generation = compactGeneration(manifest);
      const versionedHome = manifest.capabilities?.versionedReads?.home === true;
      const versionedLocal =
        manifest.capabilities?.versionedReads?.["home-local"] === true;
      const params = {
        season,
        leagues: scopeValue,
        generation,
        archive: archiveSeason(season, manifest.defaultSeason, now)
          ? 1
          : undefined,
        ...(versionedHome ? { versioned: 1 } : {}),
        // The common read takes no favourites: they have their own read, client side.
      };
      const media = manifest.capabilities.resolvedMedia ? { media: 1 } : {};
      // The visitor's country (VI-48): its common read, beside the home's; never in the way of the home.
      const localParams =
        result.homeCountry &&
        !params.archive &&
        manifest.capabilities.compactReads["home-local"] === true
          ? {
              season,
              country: result.homeCountry,
              generation,
              ...(versionedLocal ? { versioned: 1 } : {}),
            }
          : null;
      const httpQuery = (named, isVersioned) => {
        const { versioned: _v, ...rest } = named;
        return compactQuery({
          ...rest,
          ...(isVersioned ? { generation: undefined } : {}),
          ...media,
        });
      };
      const exactHomeQuery = httpQuery(params, versionedHome);
      const exactLocalQuery = localParams
        ? httpQuery(localParams, versionedLocal)
        : "";
      const homePromise =
        optimisticHomePromise && exactHomeQuery === optimisticHomeQuery
          ? optimisticHomePromise.then(
              (body) =>
                body ||
                fetchJson(`/api/read/home?${exactHomeQuery}`, {
                  revalidate: 60,
                  signal: budget,
                }),
            )
          : fetchJson(`/api/read/home?${exactHomeQuery}`, {
              revalidate: 60,
              signal: budget,
            });
      const localPromise = !localParams
        ? null
        : optimisticLocalPromise && exactLocalQuery === optimisticLocalQuery
          ? optimisticLocalPromise
          : fetchJson(`/api/read/home-local?${exactLocalQuery}`, {
              revalidate: 60,
              signal: budget,
            }).catch(() => null);

      const [summary, local] = await Promise.all([homePromise, localPromise]);
      const summaryValid = versionedHome
        ? Boolean(summary?.data && summary.meta?.generation != null)
        : Boolean(
            summary?.data &&
              String(summary.meta?.generation) === String(generation),
          );
      if (!summaryValid) return result;
      if (versionedHome && generation && summary.meta)
        summary.meta = { ...summary.meta, generation: String(generation) };
      resources.manifest = slimBootstrapManifest(manifest, {
        activeSeason: season,
        preserveClubIds: state.personalTeams,
      });
      result.compactCatalogueSeed = { season, kind: "home", generation };
      const homeClock = versionedHome
        ? parisDay(now)
        : Math.floor(now / 300_000);
      const localClock = versionedLocal
        ? parisDay(now)
        : Math.floor(now / 300_000);
      resources[`compact:home:${compactQuery(params)}:${homeClock}`] = summary;
      const localValid = versionedLocal
        ? Boolean(local?.data && local.meta?.generation != null)
        : Boolean(
            local?.data &&
              String(local.meta?.generation) === String(generation),
          );
      if (localValid) {
        if (versionedLocal && generation && local.meta)
          local.meta = { ...local.meta, generation: String(generation) };
        resources[
          `compact:home-local:${compactQuery(localParams)}:${localClock}`
        ] = local;
      }
      result.homeReady = true;
      result.media =
        summary.media || local?.media
          ? { ...summary.media, ...local?.media }
          : null;
      result.homeKey = compactQuery(params);
      return result;
    },
    effectiveTimeout,
    null,
  );
}
