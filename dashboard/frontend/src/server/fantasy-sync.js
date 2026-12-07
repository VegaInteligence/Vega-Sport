/**
 * Server-side Fantasy League live sync & Vega-Sport player resolution engine.
 *
 * Supports:
 *  - Pulselive / FPL engine (5 live leagues: England FPL, Liga Portugal Fantasy,
 *    Saudi Pro League Fantasy, Fantasy Eliteserien, Fantasy Allsvenskan)
 *  - Cartola FC public Globo API (Brazil Brasileirão, including team search)
 *  - Fantrax public FXEA API (USA MLS, Premier League, Serie A)
 *  - Universal roster text parser & batch Vega player matcher (all 29 worldwide
 *    fantasy leagues, including USA MLS Fantasy, France MPG, Spain LaLiga Fantasy /
 *    Biwenger, Germany Bundesliga / Kickbase, Italy Fantacalcio, Netherlands Scorito,
 *    UEFA UCL Fantasy, Argentina Gran DT, Mexico Liga MX, etc.)
 *
 * Security:
 *  - Strictly allowlisted upstream origins derived only from FANTASY_BY_ID.
 *  - Bounded payload sizes, timeouts, and concurrency caps against Vega's Read API.
 *  - Injectable `fetchImpl` and `apiOrigin` for deterministic offline unit tests.
 */
import { API_ORIGIN } from "../api-origin.js";
import { FANTASY_BY_ID, parseFantasyInput } from "../services/fantasy-leagues.js";

const CACHE_TTL_MS = 15 * 60 * 1000;
const SEARCH_CONCURRENCY = 4;
const UPSTREAM_TIMEOUT_MS = 10000;
const MAX_ROSTER_ITEMS = 30;
const DEFAULT_SEASON = "2026/2027";
const SEASON_RE = /^\d{4}\/\d{4}$/;

const cache = new Map();

export function clearFantasyCache() {
  cache.clear();
}

function cacheGet(key, now = Date.now()) {
  const hit = cache.get(key);
  if (!hit) return null;
  if (hit.expires <= now) {
    cache.delete(key);
    return null;
  }
  return hit.value;
}

function cacheSet(key, value, ttl = CACHE_TTL_MS, now = Date.now()) {
  if (cache.size > 400) cache.delete(cache.keys().next().value);
  cache.set(key, { value, expires: now + ttl });
}

export function foldText(value) {
  return String(value || "")
    .replace(/ß/g, "ss")
    .replace(/ẞ/g, "ss")
    .replace(/[øØ]/g, "o")
    .replace(/[æÆ]/g, "ae")
    .replace(/[œŒ]/g, "oe")
    .replace(/[łŁ]/g, "l")
    .replace(/[đĐ]/g, "d")
    .replace(/[ıİ]/g, "i")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9\s'-]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

const CLUB_ALIASES = Object.freeze({
  "man city": "manchester city",
  "man utd": "manchester united",
  "man united": "manchester united",
  spurs: "tottenham hotspur",
  "nottm forest": "nottingham forest",
  "nott'm forest": "nottingham forest",
  wolves: "wolverhampton wanderers",
  "west ham": "west ham united",
  newcastle: "newcastle united",
  brighton: "brighton hove albion",
  bournemouth: "afc bournemouth",
  "crystal palace": "crystal palace",
  psg: "paris saint germain",
  om: "olympique marseille",
  ol: "olympique lyonnais",
  atleti: "atletico madrid",
  barca: "barcelona",
  inter: "internazionale",
  "ac milan": "milan",
  "inter miami": "inter miami",
  lafc: "los angeles fc",
  nycfc: "new york city",
  "ny red bulls": "new york red bulls",
});

const CLUB_NOISE = new Set([
  "fc", "cf", "sc", "ac", "sl", "fk", "sk", "bk", "if", "sv", "vfb", "vfl", "tsg",
  "rc", "ogc", "as", "us", "ss", "cd", "ud", "afc", "ec", "se", "cr", "de", "da", "do",
]);

function normalizeClub(raw) {
  const folded = foldText(raw).replace(/'/g, "");
  const aliased = CLUB_ALIASES[folded] || folded;
  return aliased
    .split(/\s+/)
    .filter((tok) => tok.length > 1 && !CLUB_NOISE.has(tok))
    .join(" ");
}

function clubTokenForSearch(raw) {
  const norm = normalizeClub(raw);
  if (!norm) return "";
  const parts = norm.split(" ").filter((t) => t.length >= 3);
  return parts[0] || "";
}

function clubsMatch(a, b) {
  const na = normalizeClub(a);
  const nb = normalizeClub(b);
  if (!na || !nb) return false;
  if (na === nb || na.includes(nb) || nb.includes(na)) return true;
  const ta = new Set(na.split(" ").filter((w) => w.length >= 3));
  const tb = nb.split(" ").filter((w) => w.length >= 3);
  return tb.some((w) => ta.has(w));
}

function nameTokens(raw) {
  return foldText(raw)
    .replace(/['-]/g, " ")
    .split(/\s+/)
    .filter(Boolean);
}

async function mapConcurrent(items, limit, fn) {
  const results = new Array(items.length);
  let cursor = 0;
  const workers = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (cursor < items.length) {
      const idx = cursor++;
      results[idx] = await fn(items[idx], idx);
    }
  });
  await Promise.all(workers);
  return results;
}

async function fetchJson(url, { fetchImpl = globalThis.fetch, timeoutMs = UPSTREAM_TIMEOUT_MS, headers = {} } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(new Error("timeout")), timeoutMs);
  try {
    const res = await fetchImpl(url, {
      headers: {
        accept: "application/json",
        "user-agent": "VegaSport/1.0 (+https://vegasport.app)",
        ...headers,
      },
      cache: "no-store",
      signal: controller.signal,
    });
    if (res.status === 204) return { ok: false, status: 204, data: null };
    const text = await res.text();
    if (!res.ok) return { ok: false, status: res.status, data: null };
    try {
      return { ok: true, status: res.status, data: JSON.parse(text) };
    } catch {
      return { ok: false, status: 502, data: null };
    }
  } catch {
    return { ok: false, status: 502, data: null };
  } finally {
    clearTimeout(timer);
  }
}

function resolveSeason(season) {
  return typeof season === "string" && SEASON_RE.test(season.trim()) ? season.trim() : DEFAULT_SEASON;
}

function getApiOrigin(override) {
  const raw = override || process.env.NEXT_PUBLIC_API_ORIGIN || API_ORIGIN;
  return String(raw).replace(/\/+$/, "");
}

/** Matches Vega Read API's /api/search NFD folding (preserves ß, ø, æ, & etc.). */
function vegaSearchQuery(value) {
  return String(value || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/\./g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

async function searchVega(query, season, { fetchImpl, apiOrigin }) {
  const q = vegaSearchQuery(query);
  if (q.length < 2) return { players: [], clubs: [] };
  const key = `vega:search:${season}:${q}`;
  const cached = cacheGet(key);
  if (cached) return cached;
  const params = new URLSearchParams({ q, season });
  const res = await fetchJson(`${getApiOrigin(apiOrigin)}/api/search?${params}`, { fetchImpl, timeoutMs: 10000 });
  const body =
    res.ok && res.data && Array.isArray(res.data.players) && Array.isArray(res.data.clubs)
      ? res.data
      : { players: [], clubs: [] };
  if (res.ok) cacheSet(key, body, CACHE_TTL_MS);
  return body;
}

/** Scores how well a Vega /api/search player candidate matches an external fantasy player. */
export function scorePlayerCandidate(candidate, player) {
  if (!candidate?.id || !candidate?.name) return -100;
  const candTokens = nameTokens(candidate.name);
  if (!candTokens.length) return -100;

  const webTokens = nameTokens(player.webName || "");
  const fullTokens = nameTokens(player.name || "");
  const lastTokens = nameTokens(player.lastName || "");
  const firstTokens = nameTokens(player.firstName || "");
  const targetTokens = fullTokens.length ? fullTokens : webTokens;
  const targetSurname =
    lastTokens[lastTokens.length - 1] ||
    webTokens[webTokens.length - 1] ||
    targetTokens[targetTokens.length - 1] ||
    "";
  const targetFirst = firstTokens[0] || (targetTokens.length > 1 ? targetTokens[0] : "");

  const candFull = candTokens.join(" ");
  const candSurname = candTokens[candTokens.length - 1];
  const candFirst = candTokens[0];

  let score = 0;

  if (candFull === targetTokens.join(" ") || (webTokens.length && candFull === webTokens.join(" "))) {
    score += 45;
  }

  // Exact surname / web-name token overlap
  const targetSet = new Set([...targetTokens, ...webTokens, ...lastTokens]);
  if (targetSurname && (candTokens.includes(targetSurname) || candSurname === targetSurname)) {
    score += 30;
  } else if (webTokens.length && webTokens.every((tok) => tok.length > 1 && candTokens.includes(tok))) {
    score += 28;
  } else {
    const shared = candTokens.filter((tok) => tok.length >= 3 && targetSet.has(tok));
    score += Math.min(24, shared.length * 14);
  }

  // First name or initial check ("B. Saka" <-> "Bukayo Saka")
  if (targetFirst && candTokens.length >= 2) {
    if (candFirst === targetFirst) score += 16;
    else if (candFirst.length === 1 && targetFirst.startsWith(candFirst)) score += 14;
    else if (targetFirst.length === 1 && candFirst.startsWith(targetFirst)) score += 12;
  }

  // Club check
  const hasLatinClub = Boolean(normalizeClub(player.clubName));
  if (hasLatinClub && candidate.meta) {
    if (clubsMatch(candidate.meta, player.clubName)) score += 55;
    else score -= 18;
  }

  if (candidate.outside === false) score += 6;
  if (candidate.rank === 0) score += 5;

  return score;
}

async function resolveOnePlayer(player, season, deps) {
  const queries = [];
  const clubHint = clubTokenForSearch(player.clubName);
  const cleanWeb = vegaSearchQuery(player.webName || "");
  const cleanFull = vegaSearchQuery(player.name || "");
  const firstLast = vegaSearchQuery(`${player.firstName || ""} ${player.lastName || ""}`);
  const lastOnly = vegaSearchQuery(player.lastName || "").split(" ").pop() || "";

  const pushQuery = (q) => {
    const trimmed = q.replace(/\s+/g, " ").trim();
    if (trimmed.length >= 2 && !queries.includes(trimmed)) queries.push(trimmed);
  };

  if (cleanWeb && clubHint) pushQuery(`${cleanWeb} ${clubHint}`);
  if (lastOnly && clubHint && lastOnly !== cleanWeb) pushQuery(`${lastOnly} ${clubHint}`);
  if (firstLast && firstLast.split(" ").length <= 3) pushQuery(firstLast);
  if (cleanFull && cleanFull.split(" ").length <= 3) pushQuery(cleanFull);
  if (cleanWeb) pushQuery(cleanWeb);
  if (lastOnly && lastOnly.length >= 3) pushQuery(lastOnly);

  let best = null;
  let bestScore = -100;

  for (const q of queries.slice(0, 4)) {
    const res = await searchVega(q, season, deps);
    for (const cand of res.players) {
      const score = scorePlayerCandidate(cand, player);
      if (score > bestScore) {
        bestScore = score;
        best = cand;
      }
    }
    if (bestScore >= 65) break;
  }

  const minThreshold = normalizeClub(player.clubName) ? 28 : 26;
  if (!best || bestScore < minThreshold) {
    return {
      ...player,
      vegaPlayerId: "",
      vegaPlayerName: player.name,
      vegaImageUrl: "",
      vegaTeamId: "",
      matched: false,
    };
  }

  return {
    ...player,
    clubName: player.clubName || best.meta || "",
    vegaPlayerId: best.id,
    vegaPlayerName: best.name,
    vegaImageUrl: best.imageUrl || "",
    vegaTeamName: best.meta || "",
    vegaTeamId: "",
    matched: true,
  };
}

/** Resolves Vega player IDs + club IDs for a list of external/manual fantasy players. */
export async function matchPlayersToVega(players, season, deps = {}) {
  const safeSeason = resolveSeason(season);
  const resolved = await mapConcurrent(players.slice(0, MAX_ROSTER_ITEMS), SEARCH_CONCURRENCY, (player) =>
    resolveOnePlayer(player, safeSeason, deps),
  );

  // Resolve unique matched Vega club names -> Vega team IDs (t_...) for fixture highlighting.
  const uniqueClubNames = [
    ...new Set(resolved.map((p) => p.vegaTeamName).filter((name) => typeof name === "string" && name.length >= 2)),
  ];
  const clubIdByName = new Map();
  await mapConcurrent(uniqueClubNames, SEARCH_CONCURRENCY, async (clubName) => {
    const key = `vega:club:${safeSeason}:${foldText(clubName)}`;
    const cached = cacheGet(key);
    if (cached !== null) {
      if (cached) clubIdByName.set(clubName, cached);
      return;
    }
    const res = await searchVega(clubName, safeSeason, deps);
    const exact =
      res.clubs.find((c) => foldText(c.name) === foldText(clubName)) ||
      res.clubs.find((c) => clubsMatch(c.name, clubName)) ||
      res.clubs[0];
    const id = exact?.id || "";
    cacheSet(key, id, CACHE_TTL_MS);
    if (id) clubIdByName.set(clubName, id);
  });

  return resolved.map((p) => {
    const vegaTeamId = p.vegaTeamName ? clubIdByName.get(p.vegaTeamName) || "" : "";
    const { vegaTeamName: _drop, ...clean } = p;
    return { ...clean, vegaTeamId };
  });
}

// ── Pulselive / FPL engine (FPL, Liga Portugal, SPL, Eliteserien, Allsvenskan) ──

const PULSELIVE_POS = { 1: "G", 2: "D", 3: "M", 4: "F" };

async function getPulseliveBootstrap(provider, deps) {
  const key = `pulselive:boot:${provider.id}`;
  const cached = cacheGet(key);
  if (cached) return cached;
  const res = await fetchJson(`${provider.apiBase}/api/bootstrap-static/`, deps);
  if (!res.ok || !res.data || !Array.isArray(res.data.elements)) return null;
  const elements = new Map(res.data.elements.map((el) => [el.id, el]));
  const teams = new Map((res.data.teams || []).map((tm) => [tm.id, tm]));
  const events = Array.isArray(res.data.events) ? res.data.events : [];
  const currentEventObj =
    events.find((e) => e.is_current) ||
    events.filter((e) => e.finished).slice(-1)[0] ||
    null;
  const nextEventObj =
    events.find((e) => e.is_next) ||
    events.find((e) => !e.finished && e.deadline_time && Date.parse(e.deadline_time) > Date.now()) ||
    null;
  const slim = {
    elements,
    teams,
    currentEvent: currentEventObj?.id || 1,
    currentEventFinished: currentEventObj?.finished === true,
    nextEvent: nextEventObj
      ? {
          id: Number(nextEventObj.id) || null,
          name: String(nextEventObj.name || "").slice(0, 40),
          deadlineTime: typeof nextEventObj.deadline_time === "string" ? nextEventObj.deadline_time : "",
        }
      : null,
    totalPlayers: Number(res.data.total_players) || null,
  };
  cacheSet(key, slim, CACHE_TTL_MS);
  return slim;
}

function normalizePulseliveLeagues(entry) {
  const classic = Array.isArray(entry?.leagues?.classic) ? entry.leagues.classic : [];
  const h2h = Array.isArray(entry?.leagues?.h2h) ? entry.leagues.h2h : [];
  const mapRow = (l, kind) => {
    if (!l?.id || !l?.name) return null;
    const rank = Number(l.entry_rank);
    if (!Number.isFinite(rank) || rank <= 0) return null;
    const lastRank = Number(l.entry_last_rank);
    const totalEntries = Number(l.rank_count);
    const pct = Number(l.entry_percentile_rank);
    return {
      id: String(l.id),
      name: String(l.name).slice(0, 80),
      kind, // "classic" | "h2h"
      scope: l.league_type === "x" ? "private" : "public",
      rank,
      lastRank: Number.isFinite(lastRank) && lastRank > 0 ? lastRank : null,
      totalEntries: Number.isFinite(totalEntries) && totalEntries > 0 ? totalEntries : null,
      percentile: Number.isFinite(pct) && pct > 0 ? pct : null,
    };
  };
  const all = [
    ...classic.map((l) => mapRow(l, "classic")),
    ...h2h.map((l) => mapRow(l, "h2h")),
  ].filter(Boolean);
  // Private mini-leagues first, then official global/country/club leagues.
  all.sort((a, b) => {
    const ap = a.scope === "private" ? 1 : 0;
    const bp = b.scope === "private" ? 1 : 0;
    if (ap !== bp) return bp - ap;
    return (a.rank || 0) - (b.rank || 0);
  });
  return all.slice(0, 25);
}

async function syncPulseliveProvider(provider, teamId, season, deps) {
  const [boot, entryRes] = await Promise.all([
    getPulseliveBootstrap(provider, deps),
    fetchJson(`${provider.apiBase}/api/entry/${encodeURIComponent(teamId)}/`, deps),
  ]);
  if (!boot) {
    return { ok: false, status: 502, code: "UPSTREAM_UNAVAILABLE", message: "Fantasy service temporarily unavailable." };
  }
  if (!entryRes.ok) {
    const notFound = entryRes.status === 404;
    return {
      ok: false,
      status: notFound ? 404 : 502,
      code: notFound ? "TEAM_NOT_FOUND" : "UPSTREAM_UNAVAILABLE",
      message: notFound ? "Fantasy team ID not found." : "Fantasy service temporarily unavailable.",
    };
  }
  const entry = entryRes.data;
  let gw = entry.current_event || boot.currentEvent || 1;
  let picksRes = await fetchJson(`${provider.apiBase}/api/entry/${encodeURIComponent(teamId)}/event/${gw}/picks/`, deps);
  if (!picksRes.ok && gw > 1) {
    gw -= 1;
    picksRes = await fetchJson(`${provider.apiBase}/api/entry/${encodeURIComponent(teamId)}/event/${gw}/picks/`, deps);
  }
  if (!picksRes.ok || !Array.isArray(picksRes.data?.picks)) {
    return {
      ok: false,
      status: 404,
      code: "PICKS_UNAVAILABLE",
      message: "No active gameweek squad published yet for this team.",
    };
  }

  const rawPlayers = picksRes.data.picks
    .map((pick) => {
      const el = boot.elements.get(pick.element);
      if (!el) return null;
      const club = boot.teams.get(el.team);
      const fullName = `${el.first_name || ""} ${el.second_name || ""}`.trim() || el.web_name;
      return {
        externalId: String(el.id),
        name: fullName,
        webName: el.web_name || fullName,
        firstName: el.first_name || "",
        lastName: el.second_name || "",
        clubName: club?.name || "",
        position: PULSELIVE_POS[el.element_type] || "",
        isCaptain: pick.is_captain === true,
        isViceCaptain: pick.is_vice_captain === true,
        isBench: Number(pick.position) > 11,
        officialPoints: Number.isFinite(Number(el.total_points)) ? Number(el.total_points) : null,
        officialForm: Number.isFinite(Number(el.form)) ? Number(el.form) : null,
        price: Number.isFinite(Number(el.now_cost)) ? Number(el.now_cost) / 10 : null,
        ownership: Number.isFinite(Number(el.selected_by_percent)) ? Number(el.selected_by_percent) : null,
        availability: ["a", "d", "i", "s", "u"].includes(el.status) ? el.status : "a",
        chanceOfPlaying:
          el.chance_of_playing_next_round != null && Number.isFinite(Number(el.chance_of_playing_next_round))
            ? Number(el.chance_of_playing_next_round)
            : el.status === "a"
              ? 100
              : null,
        news: typeof el.news === "string" ? el.news.trim().slice(0, 140) : "",
      };
    })
    .filter(Boolean);

  const players = await matchPlayersToVega(rawPlayers, season, deps);
  const managerName = `${entry.player_first_name || ""} ${entry.player_last_name || ""}`.trim();
  const matchedCount = players.filter((p) => p.matched).length;

  const leagues = normalizePulseliveLeagues(entry);
  const overallLeague = leagues.find((l) => l.scope === "public" && /overall|geral|general|alle/i.test(l.name));

  return {
    ok: true,
    providerId: provider.id,
    teamId: String(entry.id ?? teamId),
    subTeamId: "",
    teamName: entry.name || `${provider.shortName} #${teamId}`,
    managerName,
    gameweek: gw,
    totalPoints: entry.summary_overall_points ?? null,
    overallRank: entry.summary_overall_rank ?? null,
    previousRank: overallLeague?.lastRank ?? null,
    totalManagers: boot.totalPlayers ?? overallLeague?.totalEntries ?? null,
    eventPoints: entry.summary_event_points ?? null,
    eventRank: entry.summary_event_rank ?? null,
    nextGameweek: boot.nextEvent?.id ?? null,
    nextDeadline: boot.nextEvent?.deadlineTime ?? "",
    leagues,
    standings: null,
    syncMode: "live_api",
    syncedAt: new Date().toISOString(),
    players,
    matchedCount,
    totalCount: players.length,
  };
}

// ── Cartola FC (Brazil Brasileirão) ────────────────────────────────────────────

const CARTOLA_POS = { 1: "G", 2: "D", 3: "D", 4: "M", 5: "F" };

async function getCartolaMeta(provider, deps) {
  const key = "cartola:meta";
  const cached = cacheGet(key);
  if (cached) return cached;
  const [statusRes, clubesRes] = await Promise.all([
    fetchJson(`${provider.apiBase}/mercado/status`, deps),
    fetchJson(`${provider.apiBase}/clubes`, deps),
  ]);
  if (!statusRes.ok || !statusRes.data) return null;
  const clubs = new Map();
  if (clubesRes.ok && clubesRes.data && typeof clubesRes.data === "object") {
    for (const club of Object.values(clubesRes.data)) {
      if (club?.id && club?.nome) clubs.set(Number(club.id), club.nome);
    }
  }
  const fechamentoTs = Number(statusRes.data.fechamento?.timestamp);
  const meta = {
    rodadaAtual: Number(statusRes.data.rodada_atual) || 1,
    statusMercado: Number(statusRes.data.status_mercado) || 1,
    nextDeadline: Number.isFinite(fechamentoTs) && fechamentoTs > 0 ? new Date(fechamentoTs * 1000).toISOString() : "",
    clubs,
  };
  cacheSet(key, meta, CACHE_TTL_MS);
  return meta;
}

async function fetchCartolaTeamPayload(provider, teamId, rodada, deps) {
  const isNumeric = /^\d+$/.test(teamId);
  const roundsToTry = [rodada, rodada > 1 ? rodada - 1 : null, null].filter((v, i, arr) => arr.indexOf(v) === i);
  for (const r of roundsToTry) {
    const path = isNumeric
      ? r
        ? `/time/id/${encodeURIComponent(teamId)}/${r}`
        : `/time/id/${encodeURIComponent(teamId)}`
      : r
        ? `/time/slug/${encodeURIComponent(teamId)}/${r}`
        : `/time/slug/${encodeURIComponent(teamId)}`;
    const res = await fetchJson(`${provider.apiBase}${path}`, deps);
    if (res.ok && res.data?.time && Array.isArray(res.data.atletas) && res.data.atletas.length > 0) {
      return { data: res.data, round: r ?? res.data.rodada_atual ?? rodada };
    }
  }
  return null;
}

async function syncCartolaProvider(provider, teamId, season, deps) {
  const meta = await getCartolaMeta(provider, deps);
  if (!meta) {
    return { ok: false, status: 502, code: "UPSTREAM_UNAVAILABLE", message: "Cartola FC API temporarily unavailable." };
  }

  let found = await fetchCartolaTeamPayload(provider, teamId, meta.rodadaAtual, deps);
  if (!found && !/^\d+$/.test(teamId)) {
    const searchRes = await fetchJson(`${provider.apiBase}/times?q=${encodeURIComponent(teamId)}`, deps);
    const match = Array.isArray(searchRes.data)
      ? searchRes.data.find((t) => t.slug === teamId || foldText(t.nome) === foldText(teamId)) || searchRes.data[0]
      : null;
    if (match?.time_id) {
      found = await fetchCartolaTeamPayload(provider, String(match.time_id), meta.rodadaAtual, deps);
    }
  }

  if (!found) {
    return {
      ok: false,
      status: 404,
      code: "TEAM_NOT_FOUND",
      message: "Cartola FC team not found or no squad lined up yet.",
    };
  }

  const { data, round } = found;
  const captainId = Number(data.capitao_id) || 0;
  const mapAtleta = (a, isBench) => {
    if (!a || Number(a.posicao_id) === 6) return null; // skip coach (Técnico)
    const fullName = (a.nome || a.apelido || "").trim();
    const webName = (a.apelido || fullName).trim();
    const parts = fullName.split(/\s+/);
    return {
      externalId: String(a.atleta_id ?? ""),
      name: fullName,
      webName,
      firstName: parts[0] || "",
      lastName: parts.length > 1 ? parts[parts.length - 1] : "",
      clubName: meta.clubs.get(Number(a.clube_id)) || "",
      position: CARTOLA_POS[Number(a.posicao_id)] || "",
      isCaptain: !isBench && Number(a.atleta_id) === captainId,
      isViceCaptain: false,
      isBench,
      officialPoints: Number.isFinite(Number(a.pontos_num)) ? Number(a.pontos_num) : null,
      officialForm: Number.isFinite(Number(a.media_num)) ? Number(a.media_num) : null,
      price: Number.isFinite(Number(a.preco_num)) ? Number(a.preco_num) : null,
      availability:
        Number(a.status_id) === 7
          ? "a"
          : Number(a.status_id) === 2
            ? "d"
            : Number(a.status_id) === 3
              ? "s"
              : Number(a.status_id) === 5
                ? "i"
                : Number(a.status_id) === 6
                  ? "u"
                  : "a",
      chanceOfPlaying:
        Number(a.status_id) === 7
          ? 100
          : Number(a.status_id) === 2
            ? 50
            : Number(a.status_id) === 3 || Number(a.status_id) === 5
              ? 0
              : null,
    };
  };

  const starters = (Array.isArray(data.atletas) ? data.atletas : []).map((a) => mapAtleta(a, false)).filter(Boolean);
  const bench = (Array.isArray(data.reservas) ? data.reservas : []).map((a) => mapAtleta(a, true)).filter(Boolean);
  const players = await matchPlayersToVega([...starters, ...bench], season, deps);
  const matchedCount = players.filter((p) => p.matched).length;

  const overallRank = Number(data.ranking?.atual?.posicao);
  const previousRank = Number(data.ranking?.anterior?.posicao);
  const eventPoints = Number(data.pontos);

  return {
    ok: true,
    providerId: provider.id,
    teamId: data.time.slug || String(data.time.time_id || teamId),
    subTeamId: "",
    teamName: data.time.nome || teamId,
    managerName: data.time.nome_cartola || "",
    gameweek: Number(round) || meta.rodadaAtual,
    totalPoints: Number.isFinite(Number(data.pontos_campeonato)) ? Math.round(Number(data.pontos_campeonato)) : null,
    overallRank: Number.isFinite(overallRank) && overallRank > 0 ? overallRank : null,
    previousRank: Number.isFinite(previousRank) && previousRank > 0 ? previousRank : null,
    totalManagers: null,
    eventPoints: Number.isFinite(eventPoints) ? Number(eventPoints.toFixed(1)) : null,
    eventRank: null,
    nextGameweek: meta.rodadaAtual || null,
    nextDeadline: meta.nextDeadline || "",
    leagues: [],
    standings: null,
    syncMode: "live_api",
    syncedAt: new Date().toISOString(),
    players,
    matchedCount,
    totalCount: players.length,
  };
}

export async function searchCartolaTeams(query, deps = {}) {
  const q = String(query || "").trim();
  if (q.length < 2) return { ok: true, teams: [] };
  const provider = FANTASY_BY_ID.cartola;
  const res = await fetchJson(`${provider.apiBase}/times?q=${encodeURIComponent(q)}`, deps);
  if (!res.ok || !Array.isArray(res.data)) {
    return { ok: false, status: 502, code: "UPSTREAM_UNAVAILABLE", teams: [] };
  }
  const teams = res.data.slice(0, 8).map((item) => ({
    timeId: String(item.time_id || ""),
    slug: String(item.slug || ""),
    name: String(item.nome || ""),
    managerName: String(item.nome_cartola || ""),
  })).filter((t) => t.slug || t.timeId);
  return { ok: true, teams };
}

// ── Fantrax Public Leagues (USA MLS / Premier League / Serie A) ────────────────

const FANTRAX_SPORTS = ["MLS", "EPL", "ITA"];

async function getFantraxPlayerMap(provider, sport, deps) {
  const key = `fantrax:players:${sport}`;
  const cached = cacheGet(key);
  if (cached) return cached;
  const res = await fetchJson(`${provider.apiBase}/fxea/general/getPlayerIds?sport=${encodeURIComponent(sport)}`, deps);
  if (!res.ok || !res.data || typeof res.data !== "object" || res.data.error) return null;
  cacheSet(key, res.data, CACHE_TTL_MS);
  return res.data;
}

function flipLastFirst(raw) {
  const text = String(raw || "").trim();
  if (!text.includes(",")) return text;
  const [last, first] = text.split(",").map((s) => s.trim());
  return first ? `${first} ${last}`.trim() : last;
}

async function syncFantraxProvider(provider, rawTeamId, subTeamId, season, deps) {
  const [leagueId, embeddedTeam] = String(rawTeamId).split(":");
  const chosenTeamId = (subTeamId || embeddedTeam || "").trim();
  const [infoRes, rostersRes, standingsRes] = await Promise.all([
    fetchJson(`${provider.apiBase}/fxea/general/getLeagueInfo?leagueId=${encodeURIComponent(leagueId)}`, deps),
    fetchJson(`${provider.apiBase}/fxea/general/getTeamRosters?leagueId=${encodeURIComponent(leagueId)}`, deps),
    fetchJson(`${provider.apiBase}/fxea/general/getStandings?leagueId=${encodeURIComponent(leagueId)}`, deps),
  ]);
  if (!rostersRes.ok || !rostersRes.data || rostersRes.data.error || !rostersRes.data.rosters) {
    return {
      ok: false,
      status: 404,
      code: "TEAM_NOT_FOUND",
      message: "Fantrax league not found or set to private.",
    };
  }
  const rosters = rostersRes.data.rosters;
  const teams = Object.entries(rosters).map(([id, entry]) => ({
    id,
    name: entry?.teamName || id,
  }));
  if (!teams.length) {
    return { ok: false, status: 404, code: "TEAM_NOT_FOUND", message: "No teams found in this Fantrax league." };
  }

  const leagueName = infoRes.data?.leagueName || "";
  const targetTeamId = chosenTeamId && rosters[chosenTeamId] ? chosenTeamId : teams.length === 1 ? teams[0].id : "";
  if (!targetTeamId) {
    return {
      ok: true,
      needsTeamSelection: true,
      providerId: provider.id,
      teamId: leagueId,
      leagueName,
      teams,
    };
  }

  const rosterEntry = rosters[targetTeamId];
  const rosterItems = Array.isArray(rosterEntry?.rosterItems) ? rosterEntry.rosterItems : [];
  const sampleIds = rosterItems.map((i) => i.id).filter(Boolean).slice(0, 8);

  // Detect which soccer catalog holds this league's player IDs (MLS, EPL, or ITA).
  let playerCatalog = {};
  for (const sport of FANTRAX_SPORTS) {
    const map = await getFantraxPlayerMap(provider, sport, deps);
    if (map && sampleIds.some((id) => Boolean(map[id]))) {
      playerCatalog = map;
      break;
    }
  }

  const rawPlayers = rosterItems
    .map((item) => {
      const meta = playerCatalog[item.id];
      const fullName = flipLastFirst(meta?.name || "");
      if (!fullName) return null;
      const parts = fullName.split(/\s+/);
      const pos = String(item.position || meta?.position || "").toUpperCase().slice(0, 1);
      return {
        externalId: String(item.id),
        name: fullName,
        webName: parts[parts.length - 1] || fullName,
        firstName: parts[0] || "",
        lastName: parts.length > 1 ? parts[parts.length - 1] : "",
        clubName: meta?.team && meta.team !== "(N/A)" ? meta.team : "",
        position: ["G", "D", "M", "F"].includes(pos) ? pos : "",
        isCaptain: false,
        isViceCaptain: false,
        isBench: String(item.status || "").toUpperCase() === "RESERVE",
      };
    })
    .filter(Boolean);

  const players = await matchPlayersToVega(rawPlayers, season, deps);
  const matchedCount = players.filter((p) => p.matched).length;

  const rawStandings = Array.isArray(standingsRes?.data) ? standingsRes.data : [];
  const standings = rawStandings.slice(0, 30).map((row, idx) => ({
    rank: Number(row.rank) || idx + 1,
    lastRank: null,
    teamId: String(row.teamId || ""),
    teamName: String(row.teamName || ""),
    managerName: String(row.points || ""),
    totalPoints: Number.isFinite(Number(row.pointsFor ?? row.totalPoints ?? row.points))
      ? Number(row.pointsFor ?? row.totalPoints ?? row.points)
      : null,
    eventPoints: null,
    isMe: String(row.teamId || "") === targetTeamId,
  }));
  const myStanding = standings.find((s) => s.isMe) || null;

  return {
    ok: true,
    providerId: provider.id,
    teamId: `${leagueId}:${targetTeamId}`,
    subTeamId: targetTeamId,
    teamName: rosterEntry.teamName || leagueName || leagueId,
    managerName: leagueName,
    gameweek: Number(rostersRes.data.period) || null,
    totalPoints: myStanding?.totalPoints ?? null,
    overallRank: myStanding?.rank ?? null,
    previousRank: null,
    totalManagers: standings.length || teams.length || null,
    eventPoints: null,
    eventRank: null,
    leagues: leagueName
      ? [
          {
            id: leagueId,
            name: leagueName,
            kind: "classic",
            scope: "private",
            rank: myStanding?.rank ?? 1,
            lastRank: null,
            totalEntries: standings.length || teams.length,
            percentile: null,
          },
        ]
      : [],
    standings: standings.length ? standings : null,
    syncMode: "live_api",
    syncedAt: new Date().toISOString(),
    players,
    matchedCount,
    totalCount: players.length,
  };
}

/** Fetches the live top-50 standings table of a Pulselive classic or H2H mini-league. */
export async function fetchFantasyLeagueStandings({ providerId, leagueId, kind = "classic" } = {}, deps = {}) {
  const provider = FANTASY_BY_ID[providerId];
  if (!provider || provider.engine !== "pulselive" || !provider.apiBase) {
    return { ok: false, status: 400, code: "UNSUPPORTED_PROVIDER", rows: [] };
  }
  const cleanId = String(leagueId || "").trim();
  if (!/^[1-9]\d{0,9}$/.test(cleanId)) {
    return { ok: false, status: 400, code: "INVALID_ID", rows: [] };
  }
  const segment = kind === "h2h" ? "leagues-h2h" : "leagues-classic";
  const cacheKey = `pulselive:standings:${providerId}:${segment}:${cleanId}`;
  const cached = cacheGet(cacheKey);
  if (cached) return cached;

  const res = await fetchJson(`${provider.apiBase}/api/${segment}/${encodeURIComponent(cleanId)}/standings/`, deps);
  if (!res.ok || !res.data?.standings?.results) {
    return {
      ok: false,
      status: res.status === 404 ? 404 : 502,
      code: res.status === 404 ? "LEAGUE_NOT_FOUND" : "UPSTREAM_UNAVAILABLE",
      rows: [],
    };
  }
  const rows = res.data.standings.results.slice(0, 50).map((r) => ({
    rank: Number(r.rank) || 0,
    lastRank: Number(r.last_rank) > 0 ? Number(r.last_rank) : null,
    teamId: String(r.entry || ""),
    teamName: String(r.entry_name || ""),
    managerName: String(r.player_name || ""),
    totalPoints: Number.isFinite(Number(r.total)) ? Number(r.total) : null,
    eventPoints: Number.isFinite(Number(r.event_total)) ? Number(r.event_total) : null,
  }));
  const payload = {
    ok: true,
    providerId,
    leagueId: cleanId,
    leagueName: String(res.data.league?.name || ""),
    hasNext: Boolean(res.data.standings.has_next),
    rows,
  };
  cacheSet(cacheKey, payload, 5 * 60 * 1000);
  return payload;
}

/**
 * Feature #1 — Rival Spy: fetches any rival manager's active gameweek XI from a Pulselive league
 * and matches players to Vega IDs so we can compare shared players, differentials, and captaincy.
 */
export async function fetchFantasyRivalSquad({ providerId, rivalId, gameweek = null, season = DEFAULT_SEASON } = {}, deps = {}) {
  const provider = FANTASY_BY_ID[providerId];
  if (!provider || provider.engine !== "pulselive") {
    return { ok: false, status: 400, code: "UNSUPPORTED_RIVAL", message: "Rival spy requires a live Pulselive league." };
  }
  const cleanId = String(rivalId || "").trim();
  if (!/^\d{1,12}$/.test(cleanId)) {
    return { ok: false, status: 400, code: "INVALID_ID", message: "Invalid rival team identifier." };
  }
  const safeSeason = resolveSeason(season);
  const cacheKey = `pulselive:rival:${providerId}:${cleanId}:${gameweek || "cur"}:${safeSeason}`;
  const cached = cacheGet(cacheKey);
  if (cached) return cached;

  const [boot, entryRes] = await Promise.all([
    getPulseliveBootstrap(provider, deps),
    fetchJson(`${provider.apiBase}/api/entry/${encodeURIComponent(cleanId)}/`, deps),
  ]);
  if (!boot || !entryRes.ok || !entryRes.data) {
    return { ok: false, status: entryRes.status === 404 ? 404 : 502, code: "RIVAL_UNAVAILABLE", message: "Rival team unavailable." };
  }
  const entry = entryRes.data;
  const reqGw = Number(gameweek);
  let gw = Number.isInteger(reqGw) && reqGw > 0 ? reqGw : entry.current_event || boot.currentEvent || 1;
  let picksRes = await fetchJson(`${provider.apiBase}/api/entry/${encodeURIComponent(cleanId)}/event/${gw}/picks/`, deps);
  if (!picksRes.ok && gw > 1) {
    gw -= 1;
    picksRes = await fetchJson(`${provider.apiBase}/api/entry/${encodeURIComponent(cleanId)}/event/${gw}/picks/`, deps);
  }
  if (!picksRes.ok || !Array.isArray(picksRes.data?.picks)) {
    return { ok: false, status: 404, code: "PICKS_UNAVAILABLE", message: "Rival squad unavailable for this round." };
  }

  const rawPlayers = picksRes.data.picks
    .map((pick) => {
      const el = boot.elements.get(pick.element);
      if (!el) return null;
      const club = boot.teams.get(el.team);
      const fullName = `${el.first_name || ""} ${el.second_name || ""}`.trim() || el.web_name;
      return {
        externalId: String(el.id),
        name: fullName,
        webName: el.web_name || fullName,
        firstName: el.first_name || "",
        lastName: el.second_name || "",
        clubName: club?.name || "",
        position: PULSELIVE_POS[el.element_type] || "",
        isCaptain: pick.is_captain === true,
        isViceCaptain: pick.is_vice_captain === true,
        isBench: Number(pick.position) > 11,
        officialPoints: Number.isFinite(Number(el.total_points)) ? Number(el.total_points) : null,
        officialForm: Number.isFinite(Number(el.form)) ? Number(el.form) : null,
        price: Number.isFinite(Number(el.now_cost)) ? Number(el.now_cost) / 10 : null,
        ownership: Number.isFinite(Number(el.selected_by_percent)) ? Number(el.selected_by_percent) : null,
      };
    })
    .filter(Boolean);

  const players = await matchPlayersToVega(rawPlayers, safeSeason, deps);
  const payload = {
    ok: true,
    providerId,
    teamId: String(entry.id ?? cleanId),
    teamName: entry.name || `#${cleanId}`,
    managerName: `${entry.player_first_name || ""} ${entry.player_last_name || ""}`.trim(),
    gameweek: gw,
    totalPoints: entry.summary_overall_points ?? null,
    overallRank: entry.summary_overall_rank ?? null,
    eventPoints: entry.summary_event_points ?? null,
    activeChip: picksRes.data.active_chip || "",
    players,
  };
  cacheSet(cacheKey, payload, 5 * 60 * 1000);
  return payload;
}

/**
 * Feature #2 — Season History & Bench Regret: fetches GW-by-GW rank trajectory, points left
 * on the bench, transfer hit costs, and chip usage from Pulselive `entry/{id}/history/`.
 */
export async function fetchFantasyHistory({ providerId, teamId } = {}, deps = {}) {
  const provider = FANTASY_BY_ID[providerId];
  if (!provider || provider.engine !== "pulselive") {
    return { ok: false, status: 400, code: "UNSUPPORTED_HISTORY", message: "Season history requires a live Pulselive league." };
  }
  const cleanId = String(teamId || "").trim();
  if (!/^\d{1,12}$/.test(cleanId)) {
    return { ok: false, status: 400, code: "INVALID_ID", message: "Invalid team identifier." };
  }
  const cacheKey = `pulselive:history:${providerId}:${cleanId}`;
  const cached = cacheGet(cacheKey);
  if (cached) return cached;

  const res = await fetchJson(`${provider.apiBase}/api/entry/${encodeURIComponent(cleanId)}/history/`, deps);
  if (!res.ok || !res.data || !Array.isArray(res.data.current)) {
    return { ok: false, status: res.status === 404 ? 404 : 502, code: "HISTORY_UNAVAILABLE", message: "Season history unavailable." };
  }

  const rounds = res.data.current.map((r) => ({
    gameweek: Number(r.event) || 0,
    points: Number(r.points) || 0,
    totalPoints: Number(r.total_points) || 0,
    rank: Number(r.rank) > 0 ? Number(r.rank) : null,
    overallRank: Number(r.overall_rank) > 0 ? Number(r.overall_rank) : null,
    benchPoints: Number(r.points_on_bench) || 0,
    transfers: Number(r.event_transfers) || 0,
    transfersCost: Number(r.event_transfers_cost) || 0,
    value: Number.isFinite(Number(r.value)) ? Number(r.value) / 10 : null,
    bank: Number.isFinite(Number(r.bank)) ? Number(r.bank) / 10 : null,
  }));

  const chips = (Array.isArray(res.data.chips) ? res.data.chips : []).map((c) => ({
    name: String(c.name || "").slice(0, 32),
    gameweek: Number(c.event) || 0,
    time: typeof c.time === "string" ? c.time.slice(0, 40) : "",
  }));

  const pastSeasons = (Array.isArray(res.data.past) ? res.data.past : []).slice(-5).map((p) => ({
    season: String(p.season_name || "").slice(0, 16),
    totalPoints: Number(p.total_points) || 0,
    rank: Number(p.rank) > 0 ? Number(p.rank) : null,
  }));

  const payload = { ok: true, providerId, teamId: cleanId, rounds, chips, pastSeasons };
  cacheSet(cacheKey, payload, 10 * 60 * 1000);
  return payload;
}

/**
 * Feature #5 — Live Matchday Fantasy Points: combines Pulselive `event/{gw}/live/`,
 * `entry/{id}/event/{gw}/picks/`, and `fixtures/?event={gw}` into real-time per-player scoring.
 */
export async function fetchFantasyLiveGameweek({ providerId, teamId, gameweek = null } = {}, deps = {}) {
  const provider = FANTASY_BY_ID[providerId];
  if (!provider || provider.engine !== "pulselive") {
    return { ok: false, status: 400, code: "UNSUPPORTED_LIVE", message: "Live gameweek scoring requires a Pulselive league." };
  }
  const cleanId = String(teamId || "").trim();
  if (!/^\d{1,12}$/.test(cleanId)) {
    return { ok: false, status: 400, code: "INVALID_ID", message: "Invalid team identifier." };
  }
  const boot = await getPulseliveBootstrap(provider, deps);
  if (!boot) {
    return { ok: false, status: 502, code: "UPSTREAM_UNAVAILABLE", message: "Fantasy service unavailable." };
  }
  const reqGw = Number(gameweek);
  const gw = Number.isInteger(reqGw) && reqGw > 0 ? reqGw : boot.currentEvent || 1;

  const liveCacheKey = `pulselive:live-ev:${providerId}:${gw}`;
  const fixCacheKey = `pulselive:live-fx:${providerId}:${gw}`;
  const picksCacheKey = `pulselive:live-pk:${providerId}:${cleanId}:${gw}`;

  let liveData = cacheGet(liveCacheKey);
  let fixData = cacheGet(fixCacheKey);
  let picksData = cacheGet(picksCacheKey);

  const tasks = [];
  if (!liveData) {
    tasks.push(
      fetchJson(`${provider.apiBase}/api/event/${gw}/live/`, deps).then((r) => {
        if (r.ok && r.data) {
          liveData = r.data;
          cacheSet(liveCacheKey, liveData, 45 * 1000);
        }
      }),
    );
  }
  if (!fixData) {
    tasks.push(
      fetchJson(`${provider.apiBase}/api/fixtures/?event=${gw}`, deps).then((r) => {
        if (r.ok && Array.isArray(r.data)) {
          fixData = r.data;
          cacheSet(fixCacheKey, fixData, 45 * 1000);
        }
      }),
    );
  }
  if (!picksData) {
    tasks.push(
      fetchJson(`${provider.apiBase}/api/entry/${encodeURIComponent(cleanId)}/event/${gw}/picks/`, deps).then((r) => {
        if (r.ok && r.data && Array.isArray(r.data.picks)) {
          picksData = r.data;
          cacheSet(picksCacheKey, picksData, 2 * 60 * 1000);
        }
      }),
    );
  }
  await Promise.all(tasks);

  if (!liveData || !Array.isArray(liveData.elements) || !picksData || !Array.isArray(picksData.picks)) {
    return { ok: false, status: 404, code: "LIVE_UNAVAILABLE", message: "Live gameweek data unavailable." };
  }

  const liveByEl = new Map(liveData.elements.map((e) => [Number(e.id), e.stats || {}]));
  const fixturesByTeam = new Map();
  for (const fx of Array.isArray(fixData) ? fixData : []) {
    const homeTeam = boot.teams.get(fx.team_h);
    const awayTeam = boot.teams.get(fx.team_a);
    const state = fx.finished || fx.finished_provisional ? "finished" : fx.started ? "live" : "upcoming";
    const score = fx.started && fx.team_h_score != null && fx.team_a_score != null ? `${fx.team_h_score}–${fx.team_a_score}` : "";
    const pushTeam = (teamIdNum, opp, isHome) => {
      const list = fixturesByTeam.get(teamIdNum) || [];
      list.push({
        state,
        score,
        minute: Number(fx.minutes) || 0,
        opponentShort: opp?.short_name || opp?.name?.slice(0, 3)?.toUpperCase() || "",
        isHome,
      });
      fixturesByTeam.set(teamIdNum, list);
    };
    pushTeam(fx.team_h, awayTeam, true);
    pushTeam(fx.team_a, homeTeam, false);
  }

  let liveTotal = 0;
  let benchTotal = 0;
  let playingCount = 0;
  let finishedCount = 0;
  let yetToPlayCount = 0;
  let captainPoints = 0;
  let anyLive = false;

  const activeChip = picksData.active_chip || "";
  const players = picksData.picks
    .map((pick) => {
      const el = boot.elements.get(pick.element);
      if (!el) return null;
      const club = boot.teams.get(el.team);
      const st = liveByEl.get(Number(el.id)) || {};
      const teamFx = fixturesByTeam.get(el.team) || [];
      const primaryFx = teamFx.find((x) => x.state === "live") || teamFx[0] || null;
      const state = teamFx.some((x) => x.state === "live")
        ? "live"
        : teamFx.length && teamFx.every((x) => x.state === "finished")
          ? "finished"
          : "upcoming";
      if (state === "live") anyLive = true;

      const isBench = Number(pick.position) > 11;
      const multiplier = Number.isFinite(Number(pick.multiplier))
        ? Number(pick.multiplier)
        : isBench && activeChip !== "bboost"
          ? 0
          : pick.is_captain
            ? 2
            : 1;
      const rawPoints = Number(st.total_points) || 0;
      const effectivePoints = rawPoints * multiplier;

      if (!isBench || activeChip === "bboost") {
        liveTotal += effectivePoints;
        if (state === "live") playingCount += 1;
        else if (state === "finished") finishedCount += 1;
        else yetToPlayCount += 1;
      } else {
        benchTotal += rawPoints;
      }
      if (pick.is_captain) captainPoints = effectivePoints;

      return {
        externalId: String(el.id),
        name: `${el.first_name || ""} ${el.second_name || ""}`.trim() || el.web_name,
        webName: el.web_name || "",
        clubName: club?.name || "",
        position: PULSELIVE_POS[el.element_type] || "",
        isCaptain: pick.is_captain === true,
        isViceCaptain: pick.is_vice_captain === true,
        isBench,
        multiplier,
        livePoints: rawPoints,
        effectivePoints,
        minutes: Number(st.minutes) || 0,
        goals: Number(st.goals_scored) || 0,
        assists: Number(st.assists) || 0,
        cleanSheets: Number(st.clean_sheets) || 0,
        saves: Number(st.saves) || 0,
        yellowCards: Number(st.yellow_cards) || 0,
        redCards: Number(st.red_cards) || 0,
        bonus: Number(st.bonus) || 0,
        bps: Number(st.bps) || 0,
        fixtureState: state,
        fixtureScore: primaryFx?.score || "",
        fixtureMinute: primaryFx?.minute || 0,
        opponentShort: primaryFx?.opponentShort || "",
        isHome: primaryFx?.isHome ?? true,
      };
    })
    .filter(Boolean);

  return {
    ok: true,
    providerId,
    teamId: cleanId,
    gameweek: gw,
    activeChip,
    isLive: anyLive,
    liveTotal,
    benchTotal,
    playingCount,
    finishedCount,
    yetToPlayCount,
    captainPoints,
    updatedAt: new Date().toISOString(),
    players,
  };
}

/**
 * Feature #3 & #4 — Pulselive Market Snapshot: returns slim price, ownership %, availability,
 * and official points/form for the league's active player pool so Differentials & Transfer
 * Upgrade Finder enrich Vega Read API cohorts with real fantasy market signals.
 */
export async function fetchFantasyMarket({ providerId } = {}, deps = {}) {
  const provider = FANTASY_BY_ID[providerId];
  if (!provider || provider.engine !== "pulselive") {
    return { ok: false, status: 400, code: "UNSUPPORTED_MARKET", message: "Market data requires a live Pulselive league." };
  }
  const cacheKey = `pulselive:market:${providerId}`;
  const cached = cacheGet(cacheKey);
  if (cached) return cached;

  const boot = await getPulseliveBootstrap(provider, deps);
  if (!boot) {
    return { ok: false, status: 502, code: "UPSTREAM_UNAVAILABLE", message: "Fantasy market unavailable." };
  }

  const players = [...boot.elements.values()]
    .filter((el) => (Number(el.minutes) || 0) > 0 || (Number(el.total_points) || 0) > 0 || Number(el.selected_by_percent) >= 0.5)
    .sort((a, b) => (Number(b.total_points) || 0) - (Number(a.total_points) || 0))
    .slice(0, 450)
    .map((el) => {
      const club = boot.teams.get(el.team);
      return {
        externalId: String(el.id),
        name: `${el.first_name || ""} ${el.second_name || ""}`.trim() || el.web_name,
        webName: el.web_name || "",
        clubName: club?.name || "",
        clubShort: club?.short_name || "",
        position: PULSELIVE_POS[el.element_type] || "",
        price: Number.isFinite(Number(el.now_cost)) ? Number(el.now_cost) / 10 : null,
        ownership: Number.isFinite(Number(el.selected_by_percent)) ? Number(el.selected_by_percent) : null,
        officialPoints: Number.isFinite(Number(el.total_points)) ? Number(el.total_points) : null,
        form: Number.isFinite(Number(el.form)) ? Number(el.form) : null,
        availability: ["a", "d", "i", "s", "u"].includes(el.status) ? el.status : "a",
        chanceOfPlaying:
          el.chance_of_playing_next_round != null && Number.isFinite(Number(el.chance_of_playing_next_round))
            ? Number(el.chance_of_playing_next_round)
            : el.status === "a"
              ? 100
              : null,
        news: typeof el.news === "string" ? el.news.trim().slice(0, 120) : "",
      };
    });

  const payload = {
    ok: true,
    providerId,
    currentEvent: boot.currentEvent,
    nextEvent: boot.nextEvent,
    players,
  };
  cacheSet(cacheKey, payload, CACHE_TTL_MS);
  return payload;
}

// ── Public Entrypoints ─────────────────────────────────────────────────────────

export async function syncFantasyTeam({ providerId, teamId, subTeamId = "", season = DEFAULT_SEASON } = {}, deps = {}) {
  const provider = FANTASY_BY_ID[providerId];
  if (!provider) {
    return { ok: false, status: 400, code: "INVALID_PROVIDER", message: "Unknown fantasy provider." };
  }
  const parsed = parseFantasyInput(providerId, teamId);
  if (!parsed.ok) {
    return { ok: false, status: 400, code: "INVALID_ID", message: "Invalid fantasy team identifier." };
  }
  if (provider.syncMode !== "live_api") {
    return {
      ok: false,
      status: 400,
      code: "MANUAL_IMPORT_PROVIDER",
      message: "This league uses squad search & roster import.",
    };
  }
  if (provider.engine === "pulselive") {
    return syncPulseliveProvider(provider, parsed.id, season, deps);
  }
  if (provider.engine === "cartola") {
    return syncCartolaProvider(provider, parsed.id, season, deps);
  }
  if (provider.engine === "fantrax") {
    return syncFantraxProvider(provider, parsed.id, subTeamId, season, deps);
  }
  return { ok: false, status: 400, code: "UNSUPPORTED_ENGINE", message: "Unsupported fantasy engine." };
}

/**
 * Parses pasted squad text from any fantasy platform (MPG, MLS Fantasy, LaLiga Fantasy,
 * Biwenger, Bundesliga Fantasy, Kickbase, Fantacalcio, Scorito, UCL Fantasy, Gran DT, etc.)
 * into clean player name entries, detecting captain markers like (C) or ©.
 */
export function parseRosterText(raw) {
  if (typeof raw !== "string") return [];
  const chunks = raw
    .split(/[\r\n,;]+/)
    .map((line) => line.trim())
    .filter(Boolean);
  const out = [];
  const seen = new Set();
  for (const chunk of chunks) {
    const isCaptain = /(?:\(\s*c\s*\)|\[\s*c\s*\]|©|\bcaptain\b|\bcap\b)/i.test(chunk);
    const cleaned = chunk
      .replace(/^\s*(?:\d{1,2}\s*[.):-]\s*|[-•*]\s*)/, "")
      .replace(/\s*(?:\(\s*c\s*\)|\[\s*c\s*\]|©)/gi, "")
      .replace(/\s*(?:\([^)]{1,24}\)|\[[^\]]{1,24}\])/g, "")
      .replace(/\s+(?:[€$£]\s*\d+(?:[.,]\d+)?\s*[mk]?|\d+(?:[.,]\d+)?\s*(?:m|k|€|\$|£|pts?))(?=\s|$)/gi, "")
      .replace(/\s+/g, " ")
      .trim();
    if (cleaned.length < 2 || cleaned.length > 72) continue;
    const key = foldText(cleaned);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    const parts = cleaned.split(/\s+/);
    out.push({
      externalId: `manual-${out.length + 1}`,
      name: cleaned,
      webName: parts[parts.length - 1] || cleaned,
      firstName: parts.length > 1 ? parts[0] : "",
      lastName: parts.length > 1 ? parts[parts.length - 1] : cleaned,
      clubName: "",
      position: "",
      isCaptain,
      isViceCaptain: false,
      isBench: false,
    });
    if (out.length >= MAX_ROSTER_ITEMS) break;
  }
  return out;
}

/** Batch-resolves pasted roster text or a list of player names against Vega-Sport's Read API. */
export async function resolveManualRoster({ providerId, text = "", names = null, season = DEFAULT_SEASON } = {}, deps = {}) {
  const provider = FANTASY_BY_ID[providerId];
  if (!provider) {
    return { ok: false, status: 400, code: "INVALID_PROVIDER", message: "Unknown fantasy provider." };
  }
  const parsed = Array.isArray(names)
    ? parseRosterText(names.filter((n) => typeof n === "string").join("\n"))
    : parseRosterText(text);
  if (!parsed.length) {
    return { ok: false, status: 400, code: "EMPTY_ROSTER", message: "No player names found to import." };
  }
  const players = await matchPlayersToVega(parsed, season, deps);
  return {
    ok: true,
    providerId,
    players,
    matchedCount: players.filter((p) => p.matched).length,
    totalCount: players.length,
  };
}
