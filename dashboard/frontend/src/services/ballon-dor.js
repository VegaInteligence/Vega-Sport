/**
 * The STATARENA Ballon d'Or / Trophée Saison ranking of each season, shared by the ranking page
 * and the home: the award race (/api/rankings/award, falling back to /api/rankings/level when
 * the season's award race is not yet published), its 30 first entries
 * ({ rank, playerId, name, imageUrl, team, teamImageUrl, position, score }), or null
 * for a season without a published ranking.
 */
import { useResource, json } from "./resources.js";
import { archiveSeason } from "./home-insights.js";

/**
 * Bounded 0..100 sub-scores of the 3 Ballon d'Or criteria (60% individual, 30% collective,
 * 10% fair play) from `/api/rankings/award`, or null on level-fallback / legacy payloads.
 */
export function awardCriteria(entry) {
  if (!entry) return null;
  const individual = Number(entry.individualScore);
  const collective = Number(entry.collectiveScore);
  const fairPlay = Number(entry.fairPlayScore);
  if (
    entry.individualScore == null ||
    entry.collectiveScore == null ||
    entry.fairPlayScore == null ||
    !Number.isFinite(individual) ||
    !Number.isFinite(collective) ||
    !Number.isFinite(fairPlay)
  ) {
    return null;
  }
  return {
    individual,
    collective,
    fairPlay,
    fairPlayCovered: entry.fairPlayCovered !== false,
  };
}

/** True when a Ballon d'Or season is finished and its winner is settled (never "Leading the race"). */
export function isAwardSeasonSettled(season, seasons = [], defaultSeason = null, now = Date.now()) {
  const latest = defaultSeason || seasons?.[0]?.id || null;
  return archiveSeason(season, latest, now);
}

/** True only when the loaded ranking rows come from a published /api/rankings/award race (not /api/rankings/level fallback). */
export function isPublishedAwardRanking(rows) {
  if (!Array.isArray(rows) || !rows.length) return false;
  const first = rows[0];
  if (first?.rankingSource === "level") return false;
  if (first?.rankingSource === "award") return true;
  return (
    first?.individual !== undefined ||
    first?.collective !== undefined ||
    first?.individualScore !== undefined
  );
}

const tagRankingRows = (rows, rankingSource) =>
  Array.isArray(rows) ? rows.map((row) => ({ ...row, rankingSource })) : null;

const isNotFound = (error) => error?.status === 404 || /\bHTTP 404\b/.test(error?.message || "");

const normalizePlayerLevel = (p) =>
  p
    ? {
        ...p,
        role: p.positionKey ?? p.role ?? null,
        roleRank: p.positionRank ?? p.roleRank ?? null,
        roleCount: p.positionCount ?? p.roleCount ?? null,
        ownContribution: p.own ?? p.ownContribution ?? null,
        clubLevel: p.club ?? p.clubLevel ?? null,
      }
    : null;

export function useBallonDorRanking(season, enabled = true) {
  const resource = useResource(
    `power-ranking:players:${season || "none"}`,
    () =>
      json("/api/rankings/award?" + new URLSearchParams({ season, limit: "30" }))
        .then((body) => tagRankingRows(body.rows, "award"))
        // Before the season's award race is published (HTTP 404), fall back to the top-30 level ranking.
        .catch((error) => {
          if (!isNotFound(error)) return Promise.reject(error);
          return json("/api/rankings/level?" + new URLSearchParams({ season, universe: "men", limit: "30" }))
            .then((body) => tagRankingRows(body.rows, "level"))
            .catch((fallbackErr) => (isNotFound(fallbackErr) ? null : Promise.reject(fallbackErr)));
        }),
    Boolean(season) && enabled,
  );
  return resource.value ?? null;
}

/**
 * One player's Score Vega level of a season, for his page (/api/rankings/level/player):
 * { score, role, position, roleRank, roleCount, ownContribution, clubLevel, … };
 * null for a player or a season without one, undefined while it loads.
 */
/** The player's ranking read of a season: its key and loader, shared by the hook and the page's first reads. */
export const playerPowerResource = (season, id) => [
  `power-ranking:player:${season || "none"}:${id || "none"}`,
  ({ signal } = {}) =>
    json("/api/rankings/level/player?" + new URLSearchParams({ season, player: id }), { signal })
      .then((body) => normalizePlayerLevel(body?.player || null))
      .catch((error) => (isNotFound(error) ? null : Promise.reject(error))),
];

export function usePlayerPower(season, id) {
  const enabled = Boolean(season && /^p_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id || ""));
  const resource = useResource(...playerPowerResource(season, id), enabled);
  if (!enabled || resource.error) return null;
  return resource.value === undefined ? undefined : resource.value;
}

const points = (value) =>
  value.toLocaleString(globalThis.__vegaActiveLocale?.() || "fr-FR", { minimumFractionDigits: 1, maximumFractionDigits: 1 });

/**
 * The two parts of a player's power ranking total, as one sentence for his page: what he
 * produced on the pitch and what the level of his club adds. Null without both.
 */
export function vegaParts(power) {
  const own = power?.own ?? power?.ownContribution,
    club = power?.club ?? power?.clubLevel;
  if (!Number.isFinite(own) || !Number.isFinite(club)) return null;
  return `Ce qu’il produit : ${points(own)} · niveau de son club : ${points(club)} (points du classement de la saison).`;
}

/**
 * The season's breakouts (/api/rankings/breakouts): players below the ranking's minutes
 * whose rate per 90 minutes is among the best of their role's regulars. Entries take the
 * ranking's shape ({ rank, playerId, name, team, position, … }) with `score` the share of
 * the regulars the player is ahead of; null for a season without a run.
 */
export function useBreakouts(season) {
  const resource = useResource(
    `power-ranking:breakouts:${season || "none"}`,
    () =>
      json("/api/rankings/breakouts?" + new URLSearchParams({ season }))
        .then((body) => breakoutEntries(body))
        .catch((error) => (/\bHTTP 404\b/.test(error?.message || "") ? null : Promise.reject(error))),
    Boolean(season),
  );
  return resource.value ?? null;
}

export function breakoutEntries(body) {
  return (body?.rows || []).map((row) => ({ ...row, score: row.percentile }));
}

/** One sentence for a flagged player's page; null when he is not flagged. */
export function breakoutSignal(breakout) {
  if (!Number.isFinite(breakout?.percentile) || !Number.isFinite(breakout?.minutes)) return null;
  const ahead = Math.min(99, Math.round(breakout.percentile));
  return `Révélation : en ${breakout.minutes.toLocaleString(globalThis.__vegaActiveLocale?.() || "fr-FR")} minutes, son rendement par 90 minutes le place devant ${ahead} % des titulaires à son poste.`;
}
