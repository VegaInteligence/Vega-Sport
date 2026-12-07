import { searchCartolaTeams } from "../../../../src/server/fantasy-sync.js";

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
  const provider = url.searchParams.get("provider") || "";
  const q = (url.searchParams.get("q") || "").trim();
  if (provider !== "cartola") {
    return jsonReply({ ok: false, code: "INVALID_PROVIDER", teams: [] }, 400);
  }
  if (q.length < 2 || q.length > 64) {
    return jsonReply({ ok: true, teams: [] }, 200);
  }
  const result = await searchCartolaTeams(q);
  return jsonReply(result, result.ok ? 200 : result.status || 502);
}
