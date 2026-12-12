import {
  compactGeneration,
  compactQuery,
  mergeActorPages,
  supportsCompactRead,
} from "../services/compact-reads.js";
import { actorReadKey, actorReadParams } from "../services/actor-reads.js";
import { normalizePlayerLevel, playerLevelKey, playerRecordKey } from "../services/player-resources.js";
import { matchResourceKey } from "../services/match-resources.js";
import { finishedAppearances } from "../services/season-player.js";
import { API_ORIGIN } from "../api-origin.js";
import { edgeKeyHeaders } from "./api-edge-key.js";
import { runWithDeadline } from "./bootstrap-deadline.js";
import { currentSeason, gradeOf } from "./report-data.js";

const origin = process.env.NEXT_PUBLIC_API_ORIGIN || API_ORIGIN;
const BOOTSTRAP_BUDGET_MS = 1800;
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

async function serverJson(path, { revalidate = 60, signal, onHeaders } = {}) {
  const response = await fetch(origin + path, {
    next: { revalidate },
    headers: { Accept: "application/json", ...edgeKeyHeaders() },
    signal: signal || AbortSignal.timeout(BOOTSTRAP_BUDGET_MS),
  });
  if (response.status === 404) return null;
  if (!response.ok)
    throw new Error(`Initial entity data unavailable (${response.status})`);
  onHeaders?.(response.headers);
  return response.json();
}

const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const sum = (rows, key) => rows.reduce((t, r) => t + (num(r?.[key]) ?? 0), 0);
const observedSum = (rows, key) => {
  let total = 0;
  let seen = 0;
  for (const r of rows) {
    const v = num(r?.[key]);
    if (v != null) {
      total += v;
      seen += 1;
    }
  }
  return seen > 0 ? total : null;
};
const roundInt = (v) => (v == null ? null : Math.round(v));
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

function summarizePlayer(id, season, data, profile, power, { partial = false } = {}) {
  const payload = data || {};
  const matches = new Map((payload.matches || []).map((m) => [m.id, m]));
  const apps = (payload.appearances || []).filter(
    (a) => a.playerId === id && (a.minutes ?? 0) > 0,
  );
  // Strict finished-only parity with PlayerSeasonProfile (`finishedAppearances`).
  const finished = finishedAppearances(payload, apps);
  const graded = finished.filter((a) => num(a.gradeZ) != null && (a.minutes ?? 0) >= 20);
  const gradedMins = sum(graded, "minutes");
  const grade = partial
    ? null
    : gradedMins > 0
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
    matches: partial ? null : finished.length,
    minutes: partial ? null : roundInt(observedSum(finished, "minutes")),
    goals: partial ? null : roundInt(observedSum(finished, "goals")),
    assists: partial ? null : roundInt(observedSum(finished, "assists")),
    xg: partial ? null : round1(observedSum(finished, "xg")),
    xa: partial ? null : round1(observedSum(finished, "xa")),
    grade,
    powerScore: num(p?.score) != null ? round1(p.score) : null,
    powerRank: p?.rank ?? null,
  };
}

function normalizeClubGame(record) {
  if (!record || record.id == null) return null;
  const home = record.home || record.home_team || {};
  const away = record.away || record.away_team || {};
  return {
    id: record.id,
    status: typeof record.status === "string" ? record.status : null,
    league: typeof record.league === "string" ? record.league : record.league?.name || record.league_name || null,
    home: {
      id: home.id ?? null,
      name: home.name ?? null,
      imageUrl: home.imageUrl || home.image_url || null,
      score: num(home.score ?? record.score_home),
      xg: num(home.xg ?? record.xg_home),
    },
    away: {
      id: away.id ?? null,
      name: away.name ?? null,
      imageUrl: away.imageUrl || away.image_url || null,
      score: num(away.score ?? record.score_away),
      xg: num(away.xg ?? record.xg_away),
    },
  };
}

function summarizeClub(id, season, data, powerList, { partial = false } = {}) {
  const payload = data || {};
  const team = (payload.teams || []).find((t) => t.id === id) || null;
  // Merge finished fixtures (including those without detail_collected) and detailed matches by id.
  const gamesById = new Map();
  for (const raw of payload.fixtures || []) {
    const g = normalizeClubGame(raw);
    if (g) gamesById.set(g.id, g);
  }
  for (const raw of payload.matches || []) {
    const g = normalizeClubGame(raw);
    if (!g) continue;
    const prev = gamesById.get(g.id);
    gamesById.set(g.id, prev ? {
      id: g.id,
      status: g.status || prev.status,
      league: g.league || prev.league,
      home: {
        id: g.home.id ?? prev.home.id,
        name: g.home.name ?? prev.home.name,
        imageUrl: g.home.imageUrl || prev.home.imageUrl,
        score: g.home.score ?? prev.home.score,
        xg: g.home.xg ?? prev.home.xg,
      },
      away: {
        id: g.away.id ?? prev.away.id,
        name: g.away.name ?? prev.away.name,
        imageUrl: g.away.imageUrl || prev.away.imageUrl,
        score: g.away.score ?? prev.away.score,
        xg: g.away.xg ?? prev.away.xg,
      },
    } : g);
  }
  const allClubGames = [...gamesById.values()].filter(
    (m) => m.home.id === id || m.away.id === id,
  );
  const finishedGames = allClubGames.filter((m) => m.status === "finished");
  let wins = 0, draws = 0, losses = 0, goalsFor = 0, goalsAgainst = 0, xgFor = 0, xgAgainst = 0, xgMatches = 0;
  let fallbackName = null, fallbackImage = null, league = null;
  for (const m of allClubGames) {
    const own = m.home.id === id ? m.home : m.away;
    if (!fallbackName && own.name) fallbackName = own.name;
    if (!fallbackImage && own.imageUrl) fallbackImage = own.imageUrl;
  }
  for (const m of finishedGames) {
    const isHome = m.home.id === id;
    const own = isHome ? m.home : m.away;
    const opp = isHome ? m.away : m.home;
    const sf = own.score, sa = opp.score;
    if (sf != null && sa != null) {
      goalsFor += sf;
      goalsAgainst += sa;
      if (sf > sa) wins += 1;
      else if (sf === sa) draws += 1;
      else losses += 1;
    }
    if (own.xg != null && opp.xg != null) {
      xgFor += own.xg;
      xgAgainst += opp.xg;
      xgMatches += 1;
    }
  }
  const comps = payload.competitions || [];
  const domestic = comps.find((c) => !["INT", "INT-2", "UEFA", "FIFA", "WORLD"].includes(c.country));
  league = domestic?.name || comps[0]?.name || allClubGames[0]?.league || null;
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
    played: partial ? null : wins + draws + losses,
    wins: partial ? null : wins,
    draws: partial ? null : draws,
    losses: partial ? null : losses,
    points: partial ? null : wins * 3 + draws,
    goalsFor: partial ? null : goalsFor,
    goalsAgainst: partial ? null : goalsAgainst,
    xgFor: partial ? null : xgMatches ? Math.round((xgFor / xgMatches) * 100) / 100 : null,
    xgAgainst: partial ? null : xgMatches ? Math.round((xgAgainst / xgMatches) * 100) / 100 : null,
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
  { timeoutMs } = {},
) {
  const id = resolveEntityId(kind, search?.get?.("id"));
  if (!id || search?.get?.("v")) return null;
  const effectiveTimeout =
    timeoutMs !== undefined
      ? timeoutMs
      : fetchJson === serverJson
        ? BOOTSTRAP_BUDGET_MS
        : 0;
  const requestedSeason = /^\d{4}\/\d{4}$/.test(search?.get?.("season") || "")
    ? search.get("season")
    : null;
  const optimisticSeason = requestedSeason || currentSeason(new Date(now));
  try {
    return await runWithDeadline(
      async (budget) => {
        if (kind === "match") {
          // 1-RTT parallel fetch: manifest and match summary have zero sequential dependency.
          const [manifest, summary] = await Promise.all([
            fetchJson("/api/dashboard/manifest", { revalidate: 60, signal: budget }),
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

        // 1-RTT parallel fetch for player & club: omit `media=1` to match production's `resolvedMedia: false`
        // so the optimistic request is reused directly on the happy path without a second sequential round-trip.
        const optimisticQuery = compactQuery({
          season: optimisticSeason,
          [kind === "player" ? "player" : "team"]: id,
          leagues: "all",
          detail: "summary",
          limit: 100,
        });
        const manifestPromise = fetchJson("/api/dashboard/manifest", {
          revalidate: 60,
          signal: budget,
        });
        const optimisticReadPromise = quiet(
          fetchJson(`/api/read/${kind}?${optimisticQuery}`, {
            revalidate: 60,
            signal: budget,
          }),
        );
        // A cached HTTP response can predate the static page that uses it.
        const resourceTimes = {};
        const readPlayer = (key, path) => quiet(fetchJson(path, {
          revalidate: 300,
          signal: budget,
          onHeaders(headers) {
            const date = Date.parse(headers.get("date"));
            const age = Number(headers.get("age") || 0);
            if (Number.isFinite(date) && Number.isFinite(age) && age >= 0)
              resourceTimes[key] = Math.min(date, now - age * 1000);
          },
        }));
        const readLevel = (season) => readPlayer(
          playerLevelKey(season, id),
          `/api/rankings/level/player?${compactQuery({ season, player: id })}`,
        );
        const extraPromises =
          kind === "player"
            ? [
                readPlayer(playerRecordKey(id), `/api/players/${encodeURIComponent(id)}`),
                readLevel(optimisticSeason),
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
        const totalPages = Math.max(1, Number(read.pagination?.pages ?? 1));
        let pages = [read.data];
        let mergedMedia = read.media ? { ...read.media } : null;
        let complete = totalPages === 1 && !read.meta?.hasMore;

        if (totalPages > 1 && totalPages <= 4) {
          const rest = await Promise.all(
            Array.from({ length: totalPages - 1 }, (_, index) => {
              const nextParams = new URLSearchParams(exactQuery);
              nextParams.set("page", String(index + 2));
              if (read.meta?.version) nextParams.set("v", String(read.meta.version));
              return quiet(
                fetchJson(`/api/read/${kind}?${nextParams.toString()}`, {
                  revalidate: 60,
                  signal: budget,
                }),
              );
            }),
          );
          if (rest.every((item) => item?.data)) {
            pages = [read.data, ...rest.map((item) => item.data)];
            for (const item of rest) {
              if (item.media) mergedMedia = { ...(mergedMedia || {}), ...item.media };
            }
            complete = true;
          }
        }

        const resources = { manifest };
        let summarySource = read.data;
        if (complete) {
          const merged = mergeActorPages({ pages, meta }, manifest, season);
          merged.meta.actorScope = "all";
          resources[actorReadKey(kind, actorParams)] = merged;
          summarySource = merged;
        }

        if (kind === "player") {
          const [profile, optimisticPower] = extras;
          const power = season === optimisticSeason ? optimisticPower : await readLevel(season);
          const recordKey = playerRecordKey(id);
          const levelKey = playerLevelKey(season, id);
          if (profile?.data?.id === id && resourceTimes[recordKey] != null)
            resources[recordKey] = profile.data;
          if (power?.season === season && power?.player?.id === id && resourceTimes[levelKey] != null)
            resources[levelKey] = normalizePlayerLevel(power.player);
          const seo = summarizePlayer(id, season, summarySource, profile, power, {
            partial: !complete,
          });
          if (!seo) return null;
          return {
            resources,
            resourceTimes,
            state: { page: ENTITY_PAGE.player, season },
            now,
            createdAt: now,
            entityReady: { kind: "player", id, season, seo },
            media: mergedMedia,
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
        const seo = summarizeClub(id, season, summarySource, powerList, {
          partial: !complete,
        });
        if (!seo) return null;
        return {
          resources,
          state: { page: ENTITY_PAGE.club, season },
          now,
          createdAt: now,
          entityReady: { kind: "club", id, season, seo },
          media: mergedMedia,
        };
      },
      effectiveTimeout,
      null,
    );
  } catch {
    return null;
  }
}
