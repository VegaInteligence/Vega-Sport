/* A player's last matches for the bubble of « Compositions » before the kick-off (FAILURE_MODES § 71): his season
 * read over every club competition, the matches he played, and four figures chosen by his line. */
import { compactGeneration } from "./compact-reads.js";
import { weightedMeanGrade } from "./grades.js";
import { shortCompetition } from "./home-insights.js";
import { activeLocale } from "../i18n/engine.js";

export const RECENT_MATCHES = 5;
// A few more than five: an appearance on the bench without minutes, and the match itself, are listed too.
export const RECENT_READ = 12;
// A grade is shown from 20 minutes, as on the rest of the site.
const GRADE_MINUTES = 20;
// A clean sheet counts from 60 minutes on the pitch.
const CLEAN_SHEET_MINUTES = 60;

export const LINE_LABEL = { G: "Gardien", D: "Défenseur", M: "Milieu", A: "Attaquant" };

/** The line of a PitchAPI position id (the API's positionLineSql), the attacking midfielder as a forward. */
export function positionLine(id) {
  if (!Number.isInteger(id)) return null;
  if (id === 0 || id === 11) return "G";
  if (id === 1 || (id >= 30 && id < 40) || id === 51 || id === 59) return "D";
  if (id === 2 || (id >= 50 && id < 80)) return "M";
  if (id === 3 || (id >= 80 && id < 120)) return "A";
  return null;
}

/** The season read of one player over every competition, newest first. */
export function recentParams(manifest, id, season) {
  return { season, player: id, leagues: "all", limit: RECENT_READ, generation: compactGeneration(manifest) };
}

export const recentKey = (params, matchId = "") => `player-recent:${params.player}:${params.season}:${params.generation}:${matchId}`;

// The read pages by date without looking at minutes: a reserve's newest entries can all be benches. At most four
// pages (48 matches, most of a season).
export const RECENT_PAGES = 4;

const playedIn = (appearances, matchId) =>
  appearances.filter((a) => a.matchId !== matchId && has(a.minutes) && a.minutes > 0).length;

/**
 * The season read, page after page, until RECENT_MATCHES matches played (the match itself left out), the last page,
 * or RECENT_PAGES. `read(params, { signal, recover })` answers one page (readCompact). The pages after the first are
 * pinned to the publication that answered it and never recovered alone: a publication change between pages moves
 * their boundaries, so it restarts the whole read, once.
 */
export async function readRecent(read, params, { matchId, signal } = {}) {
  try {
    return await readPages(read, params, { matchId, signal });
  } catch (error) {
    if (error?.status !== 409 || signal?.aborted) throw error;
    return readPages(read, params, { matchId, signal });
  }
}

async function readPages(read, params, { matchId, signal }) {
  const first = await read(params, { signal });
  const data = first?.data || first || {};
  const appearances = [...(data.appearances || [])];
  const competitions = new Map((data.competitions || []).map((c) => [c.id, c]));
  const pages = Number.isInteger(first?.pagination?.pages) ? first.pagination.pages : 1;
  // The publication that answered page 1, even when the read recovered from an older pin.
  const generation =
    first?.meta?.servedGeneration || first?.pagination?.generation || first?.meta?.generation || params.generation;
  const seen = new Set(appearances.map((a) => a.id).filter(Boolean));
  for (let page = 2; page <= Math.min(pages, RECENT_PAGES) && playedIn(appearances, matchId) < RECENT_MATCHES; page += 1) {
    signal?.throwIfAborted?.();
    const next = await read({ ...params, generation, page }, { signal, recover: false });
    const more = next?.data || next || {};
    for (const a of more.appearances || []) {
      if (a.id && seen.has(a.id)) continue;
      if (a.id) seen.add(a.id);
      appearances.push(a);
    }
    for (const c of more.competitions || []) if (!competitions.has(c.id)) competitions.set(c.id, c);
  }
  return { ...first, data: { ...data, appearances, competitions: [...competitions.values()] } };
}

const fr = (value, digits = 0) =>
  value.toLocaleString(activeLocale(), { minimumFractionDigits: digits, maximumFractionDigits: digits });
const has = (value) => typeof value === "number" && Number.isFinite(value);

/** The sum of a figure over the matches, or null when no match carries it. */
function total(matches, ...keys) {
  let seen = false, sum = 0;
  for (const m of matches)
    for (const key of keys)
      if (has(m[key])) {
        seen = true;
        sum += m[key];
      }
  return seen ? sum : null;
}

/** Sum two paired figures over matches carrying both, or null when no match does. */
function paired(matches, a, b) {
  let seen = false, sumA = 0, sumB = 0;
  for (const m of matches)
    if (has(m[a]) && has(m[b])) {
      seen = true;
      sumA += m[a];
      sumB += m[b];
    }
  return seen ? [sumA, sumB] : null;
}

const count = (value) => (value == null ? "–" : fr(value));
const share = (part, whole) => (part == null || !whole ? "–" : `${fr((100 * part) / whole)} %`);

function tilesOf(line, matches) {
  const passPair = paired(matches, "passesAccurate", "passesAttempted");
  const passes = passPair == null ? "–" : share(passPair[0], passPair[1]);
  if (line === "G") {
    const prevented = total(matches, "goalsPrevented");
    const known = matches.filter((m) => has(m.goalsConceded));
    return [
      { label: "Arrêts", value: count(total(matches, "saves")) },
      { label: "Buts encaissés", value: count(total(matches, "goalsConceded")) },
      { label: "Buts évités", value: prevented == null ? "–" : `${prevented >= 0 ? "+" : ""}${fr(prevented, 1)}` },
      {
        label: "Sans encaisser",
        value: known.length
          ? `${known.filter((m) => m.goalsConceded === 0 && m.minutes >= CLEAN_SHEET_MINUTES).length} / ${matches.length}`
          : "–",
      },
    ];
  }
  if (line === "D") {
    const duels = paired(matches, "duelsWon", "duelsLost");
    return [
      // A share needs both parts: an unknown half is never read as zero.
      { label: "Duels gagnés", value: duels == null ? "–" : share(duels[0], duels[0] + duels[1]) },
      { label: "Tacles + interc.", value: count(total(matches, "tackles", "interceptions")) },
      { label: "Dégagements", value: count(total(matches, "clearances")) },
      { label: "Passes réussies", value: passes },
    ];
  }
  if (line === "M") {
    const goals = total(matches, "goals"), assists = total(matches, "assists");
    return [
      { label: "Passes réussies", value: passes },
      { label: "Occasions créées", value: count(total(matches, "chancesCreated")) },
      { label: "Récupérations", value: count(total(matches, "recoveries")) },
      { label: "Buts · passes d.", value: goals == null || assists == null ? "–" : `${goals} · ${assists}` },
    ];
  }
  if (line === "A") {
    const xg = total(matches, "xg"), shotPair = paired(matches, "shotsOnTarget", "shots");
    return [
      { label: "Buts", value: count(total(matches, "goals")) },
      { label: "Passes d.", value: count(total(matches, "assists")) },
      { label: "xG", value: xg == null ? "–" : fr(xg, 1) },
      { label: "Tirs cadrés", value: shotPair == null ? "–" : `${shotPair[0]} / ${shotPair[1]}` },
    ];
  }
  return [];
}

/** The most frequent line of the matches read (a substitute's id 1/2/3 names his line too). */
function usualLine(appearances) {
  const counts = new Map();
  for (const a of appearances) {
    const line = positionLine(a.positionId);
    if (line) counts.set(line, (counts.get(line) || 0) + 1);
  }
  return [...counts].sort((a, b) => b[1] - a[1])[0]?.[0] || null;
}

/**
 * The bubble's figures from a /api/read/player answer: the RECENT_MATCHES newest appearances with minutes, the
 * match itself left out; `line` from the line-up's position id, else from his matches.
 */
export function recentForm(body, { playerId, matchId, positionId } = {}) {
  const names = new Map((body?.competitions || []).map((c) => [c.id, c.name]));
  const own = (body?.appearances || []).filter((a) => !playerId || !a.playerId || a.playerId === playerId);
  const line = positionLine(positionId) || usualLine(own);
  const played = own
    .filter((a) => a.matchId !== matchId && has(a.minutes) && a.minutes > 0)
    .sort((a, b) => String(b.date || "").localeCompare(String(a.date || "")) || String(b.matchId).localeCompare(String(a.matchId)))
    .slice(0, RECENT_MATCHES);
  const matches = played.map((a) => ({
    ...a,
    competition: shortCompetition(a.leagueId, names.get(a.leagueId) || ""),
    grade: has(a.grade) && a.minutes >= GRADE_MINUTES ? a.grade : null,
  }));
  const graded = matches.filter((m) => m.grade != null);
  return {
    line,
    matches,
    minutes: matches.reduce((sum, m) => sum + m.minutes, 0),
    grade: weightedMeanGrade(graded, { minMinutes: GRADE_MINUTES, weighted: true }),
    tiles: matches.length ? tilesOf(line, matches) : [],
  };
}
