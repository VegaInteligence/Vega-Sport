import { fetchFantasyLeagueStandings } from "../../../../src/server/fantasy-sync.js";

export const dynamic = "force-dynamic";

const HEADERS = {
  "content-type": "application/json; charset=utf-8",
  "cache-control": "no-store",
  "x-content-type-options": "nosniff",
};

function jsonReply(body, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: HEADERS });
}

export async function GET(request) {
  const url = new URL(request.url);
  const providerId = url.searchParams.get("providerId") || "";
  const leagueId = url.searchParams.get("leagueId") || "";
  const kind = url.searchParams.get("kind") === "h2h" ? "h2h" : "classic";
  const result = await fetchFantasyLeagueStandings({ providerId, leagueId, kind });
  return jsonReply(result, result.ok ? 200 : result.status || 400);
}
