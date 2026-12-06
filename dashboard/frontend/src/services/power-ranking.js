/**
 * The Power Ranking page's reads (/api/rankings/level for players, /api/rankings/power for clubs):
 * every ranked player of a season, a page at a time (by universe and position), and the clubs' ranking by Elo.
 */
import { useResource, json } from "./resources.js";

export const PLAYERS_PER_PAGE = 50;

/** The nine positions of the ranking, as the API names and labels them. */
export const RANKING_ROLES = [
  ["", "Tous les postes"],
  ["goalkeeper", "Gardiens"],
  ["centre_back", "Défenseurs centraux"],
  ["full_back", "Latéraux"],
  ["defensive_midfielder", "Milieux défensifs"],
  ["central_midfielder", "Milieux centraux"],
  ["wide_midfielder", "Milieux excentrés"],
  ["attacking_midfielder", "Milieux offensifs"],
  ["winger", "Ailiers"],
  ["centre_forward", "Avant-centres"],
];

/** One player's position (api.player_levels.position), as the ranking's table names it (rankings.mjs POSITION_LABEL). */
export const ROLE_LABEL = {
  goalkeeper: "Gardien",
  centre_back: "Défenseur central",
  full_back: "Latéral / piston",
  defensive_midfielder: "Milieu défensif",
  central_midfielder: "Milieu central",
  wide_midfielder: "Milieu excentré",
  attacking_midfielder: "Milieu offensif",
  winger: "Ailier",
  centre_forward: "Avant-centre",
};

/** Why a rank is provisional, in a few words for a table cell (the API's provisionalReason). */
export const PROVISIONAL_SHORT = {
  minutes: "Peu de minutes",
  league: "Championnat mesuré à peu près",
  no_league: "Club sans championnat suivi",
  national: "Connu en sélection seulement",
  keeper_data: "Données gardien partielles",
};

const missing = (error) => (/\bHTTP 404\b/.test(error?.message || "") ? null : Promise.reject(error));

const normalizeLevelBody = (body) =>
  body
    ? {
        ...body,
        role: body.position ?? body.role ?? null,
        rows: (body.rows || []).map((r) => ({
          ...r,
          role: r.positionKey ?? r.role ?? null,
          roleRank: r.positionRank ?? r.roleRank ?? null,
        })),
      }
    : null;

/** { total, rows: [{ rank, roleRank, playerId, name, team, position, score, provisionalReason… }] }, null without a ranking. */
export function useWholeRanking(season, { page = 1, role = "", universe = "men" } = {}) {
  const query = { season, universe, limit: String(PLAYERS_PER_PAGE), page: String(page), ...(role ? { position: role } : {}) };
  return useResource(
    `power-ranking:all:${season || "none"}:${universe}:${role || "all"}:${page}`,
    () =>
      json("/api/rankings/level?" + new URLSearchParams(query))
        .then(normalizeLevelBody)
        .catch(missing),
    Boolean(season),
  );
}

/** The clubs' ranking by Elo: [{ rank, teamId, name, imageUrl, country, score (out of 100), elo, eloChange, matches }], null without one. */
export function useClubRanking(season) {
  return useResource(
    `power-ranking:clubs:${season || "none"}`,
    () =>
      json("/api/rankings/power?" + new URLSearchParams({ kind: "clubs", season, limit: "200" }))
        .then((body) => body.rows || null)
        .catch(missing),
    Boolean(season),
  );
}
