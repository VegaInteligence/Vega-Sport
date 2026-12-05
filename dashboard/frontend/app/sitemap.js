import { API_ORIGIN } from "../src/api-origin.js";
import { edgeKeyHeaders } from "../src/server/api-edge-key.js";
import { currentSeason } from "../src/server/report-data.js";
import { SITE_URL, buildSitemapEntries } from "../src/server/seo.js";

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
  const [clubsRes, playersRes, nationsRes, fixturesRes] = await Promise.all([
    fetchJson(`/api/rankings/power?kind=clubs&season=${qs}&limit=200`),
    fetchJson(`/api/rankings/level?season=${qs}&limit=200`),
    fetchJson(`/api/nations?season=${qs}`),
    fetchJson(`/api/fixtures?season=${qs}&status=all&limit=100`),
  ]);
  return buildSitemapEntries({
    baseUrl: SITE_URL,
    competitions: manifest?.competitions || [],
    clubs: clubsRes?.rows || [],
    players: playersRes?.rows || [],
    nations: nationsRes?.data?.nations || [],
    matches: fixturesRes?.data?.matches || [],
  });
}
