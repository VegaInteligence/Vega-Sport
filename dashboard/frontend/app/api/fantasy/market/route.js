import { fetchFantasyMarket } from "../../../../src/server/fantasy-sync.js";

export const dynamic = "force-dynamic";

const HEADERS = {
  "content-type": "application/json; charset=utf-8",
  "cache-control": "public, max-age=300, stale-while-revalidate=600",
  "x-content-type-options": "nosniff",
};

export async function GET(request) {
  const { searchParams } = new URL(request.url);
  const result = await fetchFantasyMarket({
    providerId: searchParams.get("providerId") || "",
  });
  return new Response(JSON.stringify(result), {
    status: result.ok ? 200 : result.status || 400,
    headers: HEADERS,
  });
}
