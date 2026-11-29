import {
  compactGeneration,
  compactQuery,
  mergeActorPages,
  supportsCompactRead,
} from "../services/compact-reads.js";
import { actorReadKey, actorReadParams } from "../services/actor-reads.js";
import { matchResourceKey } from "../services/match-resources.js";
import { API_ORIGIN } from "../api-origin.js";
import { edgeKeyHeaders } from "./api-edge-key.js";
import { currentSeason, gradeOf } from "./report-data.js";

const origin = process.env.NEXT_PUBLIC_API_ORIGIN || API_ORIGIN;
const BOOTSTRAP_BUDGET_MS = 2500;
const ENTITY_ID = {
  player: /^p_(?:[A-Za-z0-9]{6}|v\d{7})$/,
  club: /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/,
  match: /^m_(?:[A-Za-z0-9]{6}|v\d{7})$/,
};
const ENTITY_PAGE = {
  player: "/joueurs",
  club: "/clubs",
  match: "/matchs",
};

export function resolveEntityId(kind, value) {
  const re = ENTITY_ID[kind];
  const raw = typeof value === "string" ? value.trim() : "";
  return re && re.test(raw) ? raw : null;
}

async function serverJson(path, { revalidate = 60, signal } = {}) {
  const response = await fetch(origin + path, {
    next: { revalidate },
    headers: { Accept: "application/json", ...edgeKeyHeaders() },
    signal: signal || AbortSignal.timeout(BOOTSTRAP_BUDGET_MS),
  });
  if (response.status === 404) return null;
  if (!response.ok)
    throw new Error(`Initial entity data unavailable (${response.status})`);
  return response.json();
}

const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const sum = (rows, key) => rows.reduce((t, r) => t + (num(r?.[key]) ?? 0), 0);
const round1 = (v) => (v == null ? null : Math.round(v * 10) / 10);
const quiet = (promise) => promise.catch(() => null);

function httpActorQuery(actorParams, media) {
  const { versioned, ...rest } = actorParams;
  return compactQuery({
    ...rest,
    ...(versioned ? { generation: undefined } : {}),
    ...media,
  });
}

function summarizePlayer(id, season, read, profile, power) {
  const data = read?.data || {};
  const matches = new Map((data.matches || []).map((m) => [m.id, m]));
  const apps = (data.appearances || []).filter(
    (a) => a.playerId === id && (a.minutes ?? 0) > 0,
  );
  const finished = apps.filter((a) => {
    const m = matches.get(a.matchId);
    return !m || m.status === "finished" || m.home?.score != null;
  });
  const graded = finished.filter((a) => num(a.gradeZ) != null && (a.minutes ?? 0) >= 20);
  const gradedMins = sum(graded, "minutes");
  const grade = gradedMins > 0
    ? gradeOf(graded.reduce((t, a) => t + a.minutes * a.gradeZ, 0) / gradedMins)
    : (() => {
        const direct = finished.filter((a) => num(a.grade) != null && (a.minutes ?? 0) >= 20);
        const mins = sum(direct, "minutes");
        return mins > 0
          ? round1(direct.reduce((t, a) => t + a.minutes * a.grade, 0) / mins)
          : null;
      })();
  const sorted = [...apps].sort((a, b) =>
    String(matches.get(a.matchId)?.date || a.date || "").localeCompare(
      String(matches.get(b.matchId)?.date || b.date || ""),
    ),
  );
  const last = sorted.at(-1);
  const person = profile?.data || {};
  const p = power?.player || null;
  const name = person.name || last?.name || null;
  if (!name) return null;
  return {
    name,
    club: last?.team || null,
    league: last?.league || matches.get(last?.matchId)?.league || null,
    position: p?.position || last?.position || null,
    country: person.country_code || null,
    imageUrl: person.image_url || last?.imageUrl || null,
    season,
    matches: finished.length || apps.length,
    minutes: Math.round(sum(finished.length ? finished : apps, "minutes")),
    goals: Math.round(sum(finished.length ? finished : apps, "goals")),
    assists: Math.round(sum(finished.length ? finished : apps, "assists")),
    xg: round1(sum(finished.length ? finished : apps, "xg")),
    xa: round1(sum(finished.length ? finished : apps, "xa")),
    grade: num(p?.score) != null ? round1(p.score) : grade,
    powerRank: p?.rank ?? null,
  };
}

function summarizeClub(id, season, read, powerList) {
  const data = read?.data || {};
  const team = (data.teams || []).find((t) => t.id === id) || null;
  const matches = (data.matches || []).filter(
    (m) =>
      (m.home?.id === id || m.away?.id === id) &&
      (m.status === "finished" || (num(m.home?.score) != null && num(m.away?.score) != null)),
  );
  let wins = 0, draws = 0, losses = 0, goalsFor = 0, goalsAgainst = 0, xgFor = 0, xgAgainst = 0, xgMatches = 0;
  let fallbackName = null, fallbackImage = null, league = null;
  for (const m of matches) {
    const isHome = m.home?.id === id;
    const own = isHome ? m.home : m.away;
    const opp = isHome ? m.away : m.home;
    if (!fallbackName && own?.name) fallbackName = own.name;
    if (!fallbackImage && own?.imageUrl) fallbackImage = own.imageUrl;
    const sf = num(own?.score), sa = num(opp?.score);
    if (sf != null && sa != null) {
      goalsFor += sf;
      goalsAgainst += sa;
      if (sf > sa) wins += 1;
      else if (sf === sa) draws += 1;
      else losses += 1;
    }
    if (num(own?.xg) != null && num(opp?.xg) != null) {
      xgFor += own.xg;
      xgAgainst += opp.xg;
      xgMatches += 1;
    }
  }
  const comps = data.competitions || [];
  const domestic = comps.find((c) => !["INT", "INT-2", "UEFA", "FIFA", "WORLD"].includes(c.country));
  league = domestic?.name || comps[0]?.name || matches[0]?.league || null;
  const name = team?.name || fallbackName;
  if (!name) return null;
  const rankRows = powerList?.rows || powerList?.rankings || powerList?.clubs || [];
  const powerRow = rankRows.find((r) => r.id === id || r.teamId === id) || null;
  return {
    name,
    league,
    country: team?.country || domestic?.country || null,
    imageUrl: team?.imageUrl || fallbackImage || null,
    season,
    played: wins + draws + losses,
    wins,
    draws,
    losses,
    points: wins * 3 + draws,
    goalsFor,
    goalsAgainst,
    xgFor: xgMatches ? Math.round((xgFor / xgMatches) * 100) / 100 : null,
    xgAgainst: xgMatches ? Math.round((xgAgainst / xgMatches) * 100) / 100 : null,
    power: num(powerRow?.elo ?? powerRow?.score) != null ? Math.round(powerRow.elo ?? powerRow.score) : null,
    powerRank: powerRow?.rank ?? null,
  };
}

function summarizeMatch(match) {
  if (!match || typeof match !== "object") return null;
  const home = match.home || match.home_team || {};
  const away = match.away || match.away_team || {};
  const homeName = home.name || null;
  const awayName = away.name || null;
  if (!homeName || !awayName) return null;
  const homeScore = num(home.score ?? match.score_home);
  const awayScore = num(away.score ?? match.score_away);
  const homeXg = num(home.xg ?? match.xg_home);
  const awayXg = num(away.xg ?? match.xg_away);
  return {
    homeName,
    awayName,
    homeScore,
    awayScore,
    homeXg: homeXg != null ? Math.round(homeXg * 100) / 100 : null,
    awayXg: awayXg != null ? Math.round(awayXg * 100) / 100 : null,
    homeImageUrl: home.imageUrl || home.image_url || null,
    awayImageUrl: away.imageUrl || away.image_url || null,
    league: typeof match.league === "string" ? match.league : match.league?.name || null,
    round: match.roundName || match.round || match.round_name || null,
    date: match.date || null,
    time: match.timeUtc || match.time || match.time_utc || null,
    status: match.status || null,
    stadium: match.stadium || null,
    season: match.season || null,
  };
}

/**
 * Prepare SSR bootstrap data for `/joueurs?id=...`, `/clubs?id=...`, or `/matchs?id=...`.
 * Returns `null` (0 fetches) on directory URLs without a valid `id` or when `?v=` is explicit,
 * and falls back gracefully to `null` if the Read API is unreachable or exceeds the 2 s budget.
 */
export async function prepareEntityBootstrap(
  kind,
  search,
  fetchJson = serverJson,
  now = Date.now(),
  { timeoutMs = BOOTSTRAP_BUDGET_MS } = {},
) {
  const id = resolveEntityId(kind, search?.get?.("id"));
  if (!id || search?.get?.("v")) return null;
  const budget = fetchJson === serverJson ? AbortSignal.timeout(timeoutMs) : undefined;
  const requestedSeason = /^\d{4}\/\d{4}$/.test(search?.get?.("season") || "")
    ? search.get("season")
    : null;
  const optimisticSeason = requestedSeason || currentSeason(new Date(now));
  try {
    if (kind === "match") {
      // 1-RTT parallel fetch: manifest and match summary have zero sequential dependency.
      const [manifest, summary] = await Promise.all([
        fetchJson("/api/dashboard/manifest", { revalidate: 15, signal: budget }),
        fetchJson(`/api/matches/${encodeURIComponent(id)}/summary`, {
          revalidate: 60,
          signal: budget,
        }),
      ]);
      if (!manifest || manifest.storage !== "aws-relational") return null;
      const match = summary?.data?.match;
      if (!match) return null;
      const seo = summarizeMatch(match);
      if (!seo) return null;
      const season = [requestedSeason, seo.season, manifest.defaultSeason].find((value) =>
        manifest.seasons?.some((entry) => entry.id === value),
      );
      const resources = {
        manifest,
        [matchResourceKey(manifest, "summary", id)]: match,
      };
      return {
        resources,
        state: { page: ENTITY_PAGE.match, season: seo.season || season || manifest.defaultSeason },
        now,
        createdAt: now,
        entityReady: { kind: "match", id, season: seo.season || season || null, seo },
        media: summary?.media || null,
      };
    }

    // 1-RTT parallel fetch for player & club: launch manifest + optimistic versioned compact read + enrichment together.
    const optimisticQuery = compactQuery({
      season: optimisticSeason,
      [kind === "player" ? "player" : "team"]: id,
      leagues: "all",
      detail: "summary",
      limit: 100,
      media: 1,
    });
    const manifestPromise = fetchJson("/api/dashboard/manifest", {
      revalidate: 15,
      signal: budget,
    });
    const optimisticReadPromise = quiet(
      fetchJson(`/api/read/${kind}?${optimisticQuery}`, {
        revalidate: 60,
        signal: budget,
      }),
    );
    const extraPromises =
      kind === "player"
        ? [
            quiet(
              fetchJson(`/api/players/${encodeURIComponent(id)}`, {
                revalidate: 300,
                signal: budget,
              }),
            ),
            quiet(
              fetchJson(
                `/api/rankings/power/player?${compactQuery({ season: optimisticSeason, player: id })}`,
                { revalidate: 300, signal: budget },
              ),
            ),
          ]
        : [
            quiet(
              fetchJson(
                `/api/rankings/power?${compactQuery({ kind: "clubs", season: optimisticSeason, limit: 200 })}`,
                { revalidate: 300, signal: budget },
              ),
            ),
          ];

    const [manifest, optimisticRead, ...extras] = await Promise.all([
      manifestPromise,
      optimisticReadPromise,
      ...extraPromises,
    ]);
    if (!manifest || manifest.storage !== "aws-relational") return null;
    const season = [requestedSeason, manifest.defaultSeason].find((value) =>
      manifest.seasons?.some((entry) => entry.id === value),
    );
    if (!season || !supportsCompactRead(manifest, kind)) return null;

    const generation = compactGeneration(manifest);
    const media = manifest.capabilities?.resolvedMedia ? { media: 1 } : {};
    const actorParams = actorReadParams(manifest, kind, {
      id,
      season,
      leagues: "all",
      include: "",
    });
    const exactQuery = httpActorQuery(actorParams, media);
    const read =
      exactQuery === optimisticQuery && optimisticRead?.data
        ? optimisticRead
        : await fetchJson(`/api/read/${kind}?${exactQuery}`, {
            revalidate: 60,
            signal: budget,
          });
    if (!read?.data) return null;

    const versioned = actorParams.versioned === 1;
    const meta =
      versioned && generation && read.meta
        ? { ...read.meta, generation: String(generation) }
        : read.meta || {};
    const resources = { manifest };
    if (!read.meta?.hasMore) {
      const merged = mergeActorPages({ pages: [read.data], meta }, manifest, season);
      merged.meta.actorScope = "all";
      resources[actorReadKey(kind, actorParams)] = merged;
    }

    if (kind === "player") {
      const [profile, optimisticPower] = extras;
      const power =
        season === optimisticSeason
          ? optimisticPower
          : await quiet(
              fetchJson(
                `/api/rankings/power/player?${compactQuery({ season, player: id })}`,
                { revalidate: 300, signal: budget },
              ),
            );
      const seo = summarizePlayer(id, season, read, profile, power);
      if (!seo) return null;
      return {
        resources,
        state: { page: ENTITY_PAGE.player, season },
        now,
        createdAt: now,
        entityReady: { kind: "player", id, season, seo },
        media: read.media || null,
      };
    }

    const [optimisticPowerList] = extras;
    const powerList =
      season === optimisticSeason
        ? optimisticPowerList
        : await quiet(
            fetchJson(
              `/api/rankings/power?${compactQuery({ kind: "clubs", season, limit: 200 })}`,
              { revalidate: 300, signal: budget },
            ),
          );
    const seo = summarizeClub(id, season, read, powerList);
    if (!seo) return null;
    return {
      resources,
      state: { page: ENTITY_PAGE.club, season },
      now,
      createdAt: now,
      entityReady: { kind: "club", id, season, seo },
      media: read.media || null,
    };
  } catch {
    return null;
  }
}
