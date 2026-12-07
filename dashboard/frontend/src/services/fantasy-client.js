/**
 * Browser client for same-origin /api/fantasy/* endpoints.
 * All external fantasy API traffic stays server-side (zero CORS issues, cached bootstraps).
 */

async function postJson(url, body, { signal } = {}) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json", accept: "application/json" },
    body: JSON.stringify(body),
    cache: "no-store",
    signal,
  });
  let data = null;
  try {
    data = await res.json();
  } catch {}
  if (!res.ok || !data?.ok) {
    return {
      ok: false,
      status: res.status,
      code: data?.code || "UPSTREAM_UNAVAILABLE",
      message: data?.message || "",
    };
  }
  return data;
}

export function syncFantasyProvider({ providerId, teamId, subTeamId = "", season = "" }, options) {
  return postJson("/api/fantasy/sync", { providerId, teamId, subTeamId, season }, options);
}

export function resolveFantasyRoster({ providerId, text = "", names = null, season = "" }, options) {
  return postJson("/api/fantasy/resolve", { providerId, text, names, season }, options);
}

export async function searchCartolaTeams(query, { signal } = {}) {
  const q = String(query || "").trim();
  if (q.length < 2) return { ok: true, teams: [] };
  try {
    const res = await fetch(`/api/fantasy/search?${new URLSearchParams({ provider: "cartola", q })}`, {
      headers: { accept: "application/json" },
      cache: "no-store",
      signal,
    });
    const data = await res.json();
    return res.ok && data?.ok ? data : { ok: false, teams: [] };
  } catch {
    return { ok: false, teams: [] };
  }
}

export async function fetchFantasyStandings({ providerId, leagueId, kind = "classic" }, { signal } = {}) {
  try {
    const params = new URLSearchParams({ providerId, leagueId, kind });
    const res = await fetch(`/api/fantasy/standings?${params}`, {
      headers: { accept: "application/json" },
      cache: "no-store",
      signal,
    });
    const data = await res.json();
    return res.ok && data?.ok ? data : { ok: false, rows: [] };
  } catch {
    return { ok: false, rows: [] };
  }
}

export async function fetchFantasyRival({ providerId, rivalId, gameweek = null, season = "" }, { signal } = {}) {
  try {
    const params = new URLSearchParams({ providerId, rivalId: String(rivalId) });
    if (gameweek) params.set("gameweek", String(gameweek));
    if (season) params.set("season", season);
    const res = await fetch(`/api/fantasy/rival?${params}`, {
      headers: { accept: "application/json" },
      cache: "no-store",
      signal,
    });
    const data = await res.json();
    return res.ok && data?.ok ? data : { ok: false, players: [] };
  } catch {
    return { ok: false, players: [] };
  }
}

export async function fetchFantasyHistory({ providerId, teamId }, { signal } = {}) {
  try {
    const params = new URLSearchParams({ providerId, teamId: String(teamId) });
    const res = await fetch(`/api/fantasy/history?${params}`, {
      headers: { accept: "application/json" },
      cache: "no-store",
      signal,
    });
    const data = await res.json();
    return res.ok && data?.ok ? data : { ok: false, rounds: [], chips: [] };
  } catch {
    return { ok: false, rounds: [], chips: [] };
  }
}

export async function fetchFantasyLive({ providerId, teamId, gameweek = null }, { signal } = {}) {
  try {
    const params = new URLSearchParams({ providerId, teamId: String(teamId) });
    if (gameweek) params.set("gameweek", String(gameweek));
    const res = await fetch(`/api/fantasy/live?${params}`, {
      headers: { accept: "application/json" },
      cache: "no-store",
      signal,
    });
    const data = await res.json();
    return res.ok && data?.ok ? data : { ok: false, players: [] };
  } catch {
    return { ok: false, players: [] };
  }
}

export async function fetchFantasyMarket({ providerId }, { signal } = {}) {
  try {
    const params = new URLSearchParams({ providerId });
    const res = await fetch(`/api/fantasy/market?${params}`, {
      headers: { accept: "application/json" },
      signal,
    });
    const data = await res.json();
    return res.ok && data?.ok ? data : { ok: false, players: [] };
  } catch {
    return { ok: false, players: [] };
  }
}
