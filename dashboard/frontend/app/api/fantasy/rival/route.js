import { fetchFantasyRivalSquad } from "../../../../src/server/fantasy-sync.js";

export const dynamic = "force-dynamic";

const HEADERS = {
  "content-type": "application/json; charset=utf-8",
  "cache-control": "no-store",
  "x-content-type-options": "nosniff",
};

export async function GET(request) {
  const { searchParams } = new URL(request.url);
  const result = await fetchFantasyRivalSquad({
    providerId: searchParams.get("providerId") || "",
    rivalId: searchParams.get("rivalId") || "",
    gameweek: searchParams.get("gameweek") || null,
    season: searchParams.get("season") || undefined,
  });
  return new Response(JSON.stringify(result), {
    status: result.ok ? 200 : result.status || 400,
    headers: HEADERS,
  });
}
