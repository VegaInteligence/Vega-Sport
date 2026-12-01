/**
 * A league's matchweeks (/api/rankings/rounds, /api/rankings/round): the rounds of an
 * edition and, for a closed one, its Team of the Round and the Player of the Season race
 * after it (backend/vega/rounds.py). A league without rounds yet has none (HTTP 404: null).
 */
import { useResource, json } from "./resources.js";

const missing = (error) =>
  error?.status === 404 || /\bHTTP 404\b/.test(error?.message || "") ? null : Promise.reject(error);

export function useLeagueRounds(competition, season) {
  return useResource(
    `league-rounds:${competition || "none"}:${season || "none"}`,
    () => json("/api/rankings/rounds?" + new URLSearchParams({ competition, season })).catch(missing),
    Boolean(competition && season),
  );
}

export function useLeagueRound(competition, season, round) {
  return useResource(
    `league-round:${competition || "none"}:${season || "none"}:${round || "latest"}`,
    () => json("/api/rankings/round?" + new URLSearchParams({ competition, season, ...(round ? { round } : {}) })).catch(missing),
    Boolean(competition && season),
  );
}

/** A closed round's whole Player of the Season race (race=all), for the competition's « Joueurs » view (VI-44). */
export function useLeagueRace(competition, season, round) {
  return useResource(
    `league-race:${competition || "none"}:${season || "none"}:${round || "latest"}`,
    () => json("/api/rankings/round?" + new URLSearchParams({ competition, season, ...(round ? { round } : {}), race: "all" })).catch(missing),
    Boolean(competition && season),
  );
}

/** The Player of the Round: the slot of the Team of the Round's best grade, the lowest slot on a tie; null without one. */
export function roundStar(team) {
  let best = null;
  for (const p of team?.players || []) {
    if (!Number.isFinite(p.grade)) continue;
    if (!best || p.grade > best.grade || (p.grade === best.grade && p.slot < best.slot)) best = p;
  }
  return best ? best.slot : null;
}

// The whole race's rows a page.
export const RACE_PAGE = 20;

/** One page of the whole race: the page asked for, kept between the first and the last. */
export function racePage(race, page) {
  const rows = Array.isArray(race) ? race : [];
  const pages = Math.max(1, Math.ceil(rows.length / RACE_PAGE));
  const current = Math.min(pages, Math.max(1, Math.trunc(Number(page)) || 1));
  return { page: current, pages, rows: rows.slice((current - 1) * RACE_PAGE, current * RACE_PAGE) };
}

/** A round's label for the page: « Journée 5 » for a numbered round, its own label otherwise. */
export function roundLabel(round) {
  if (!round) return "";
  return /^\d+$/.test(round.label) ? `Journée ${round.label}` : round.label.replace(/^Semaine du (\d{4})-(\d{2})-(\d{2})$/, "Semaine du $3/$2/$1");
}

/** A Team of the Round's players by line, from the forwards (top) to the goalkeeper. */
export function teamLines(team) {
  const lines = new Map();
  for (const player of team?.players || []) {
    if (!lines.has(player.line)) lines.set(player.line, []);
    lines.get(player.line).push(player);
  }
  return [...lines.entries()].sort((a, b) => b[0] - a[0]).map(([, players]) => players.sort((a, b) => a.slot - b.slot));
}

/** Rows of the Player of the Season race that fit, whole, in `available` pixels (rows of
 * `rowHeight` separated by `gap`), at least one and at most `max` (the race kept). */
export function raceRowsThatFit({ available, rowHeight, gap = 0, max }) {
  if (![available, rowHeight, gap, max].every(Number.isFinite) || rowHeight <= 0) return max;
  return Math.min(max, Math.max(1, Math.floor((available + gap) / (rowHeight + gap))));
}
