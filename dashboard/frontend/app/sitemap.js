import { API_ORIGIN } from "../src/api-origin.js";
import { edgeKeyHeaders } from "../src/server/api-edge-key.js";
import { currentSeason } from "../src/server/report-data.js";
import { SITE_URL, buildSitemapEntries } from "../src/server/seo.js";
import { sitemapCompetitions } from "../src/server/seo-listing.js";

export const revalidate = 3600;

const origin = process.env.NEXT_PUBLIC_API_ORIGIN || API_ORIGIN;

async function fetchJson(path) {
  try {
    const response = await fetch(origin + path, {
      next: { revalidate: 3600 },
      headers: { Accept: "application/json", ...edgeKeyHeaders() },
      signal: AbortSignal.timeout(3000),
    });
    if (!response.ok) return null;
    return response.json();
  } catch {
    return null;
  }
}

export default async function sitemap() {
  const manifest = await fetchJson("/api/dashboard/manifest");
  const season = manifest?.defaultSeason || currentSeason();
  const qs = encodeURIComponent(season);
  // The cup index the competitions' page reads (the worker's where the manifest says it is served): with the
  // season's chunks it tells which competitions that page can open.
  const cupKind = manifest?.capabilities?.cupWorkerIndex === true ? "worker" : "supplemental";
  const [cupIndex, clubsRes, playersP1, playersP2, nationsRes, finishedRes, upcomingRes] = await Promise.all([
    fetchJson(`/api/cup-index?kind=${cupKind}`),
    fetchJson(`/api/rankings/power?kind=clubs&season=${qs}&limit=200`),
    fetchJson(`/api/rankings/level?season=${qs}&limit=200&page=1`),
    fetchJson(`/api/rankings/level?season=${qs}&limit=200&page=2`),
    fetchJson(`/api/nations?season=${qs}`),
    fetchJson(`/api/fixtures?season=${qs}&status=finished&limit=100`),
    fetchJson(`/api/fixtures?season=${qs}&status=upcoming&limit=100`),
  ]);
  return buildSitemapEntries({
    baseUrl: SITE_URL,
    competitions: sitemapCompetitions(manifest, season, { [cupKind]: cupIndex }),
    clubs: clubsRes?.rows || [],
    players: [...(playersP1?.rows || []), ...(playersP2?.rows || [])],
    nations: nationsRes?.data?.nations || [],
    matches: [...(finishedRes?.data?.matches || []), ...(upcomingRes?.data?.matches || [])],
  });
}
