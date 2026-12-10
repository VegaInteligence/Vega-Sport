import { syncFantasyTeam } from "../../../../src/server/fantasy-sync.js";

export const dynamic = "force-dynamic";

const HEADERS = {
  "content-type": "application/json; charset=utf-8",
  "cache-control": "no-store",
  "x-content-type-options": "nosniff",
};
const MAX_BODY_BYTES = 16 * 1024;

function jsonReply(body, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: HEADERS });
}

export async function POST(request) {
  const ct = request.headers.get("content-type") || "";
  if (!/^application\/json\b/i.test(ct)) {
    return jsonReply({ ok: false, code: "UNSUPPORTED_MEDIA_TYPE", message: "JSON body expected." }, 415);
  }
  const bytes = new Uint8Array(await request.arrayBuffer());
  if (bytes.length > MAX_BODY_BYTES) {
    return jsonReply({ ok: false, code: "BODY_TOO_LARGE", message: "Payload too large." }, 413);
  }
  let body;
  try {
    body = JSON.parse(new TextDecoder().decode(bytes));
  } catch {
    return jsonReply({ ok: false, code: "INVALID_JSON", message: "Invalid JSON." }, 400);
  }
  const result = await syncFantasyTeam({
    providerId: body?.providerId,
    teamId: body?.teamId,
    subTeamId: body?.subTeamId,
    season: body?.season,
  });
  return jsonReply(result, result.ok ? 200 : result.status || 400);
}
