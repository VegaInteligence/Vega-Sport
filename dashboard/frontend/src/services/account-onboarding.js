/**
 * Pure rules of the account onboarding popup (VI-178, GitHub #294; docs/COMPTES_SITE.md section 11).
 * Tests: tests/account-onboarding.test.mjs.
 *
 * Kept pure (no React, no DOM) so every trigger, merge, and catalog normalization rule is deterministic
 * and directly testable.
 */
import { cleanEntry } from "./research-storage.js";
import { ACCOUNT_PATH, SIGN_IN_PATH } from "./account-links.js";
import { STATIC_PAGES } from "./route-data.js";

/** Pages where the onboarding popup never opens (auth flow, account management, legal notices). */
export const ONBOARDING_EXCLUDED_PATHS = new Set([
  SIGN_IN_PATH,
  ACCOUNT_PATH,
  ...STATIC_PAGES,
]);

const CLUB_ID = /^t_[A-Za-z0-9]+$/;
const PLAYER_ID = /^p_[A-Za-z0-9]+$/;
const IMAGE_URL = /^https:\/\//;

const barePath = (pathname) => (typeof pathname === "string" ? pathname.replace(/\/+$/, "") || "/" : "/");

const foldText = (value) =>
  typeof value === "string"
    ? value
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .toLowerCase()
        .trim()
    : "";

const safeImage = (value) => (typeof value === "string" && IMAGE_URL.test(value) ? value : "");

/** B1: whether the onboarding popup should open right now. */
export function shouldShowOnboarding({ pathname, status, isOnboarded, syncOn } = {}) {
  if (!syncOn || status !== "signed-in" || isOnboarded !== false) return false;
  return !ONBOARDING_EXCLUDED_PATHS.has(barePath(pathname));
}

/**
 * B4: appends valid onboarding selections (clubs, nations, players) to the active list without
 * removing or duplicating any favourite already present. Returns `research` unchanged when there
 * is nothing new to add.
 */
export function mergeOnboardingEntries(research, additions, season = "") {
  if (!research || !Array.isArray(research.lists) || !research.lists.length) return research;
  if (!Array.isArray(additions) || !additions.length) return research;
  const activeId = research.lists.some((list) => list.id === research.activeList)
    ? research.activeList
    : research.lists[0].id;
  const target = research.lists.find((list) => list.id === activeId) || research.lists[0];
  const seen = new Set((target.entries || []).map((entry) => `${entry.kind}:${entry.id}`));
  const toAdd = [];
  for (const raw of additions) {
    const cleaned = cleanEntry({
      ...raw,
      season: raw?.kind === "players" ? raw.season || season : "",
    });
    if (!cleaned) continue;
    const key = `${cleaned.kind}:${cleaned.id}`;
    if (seen.has(key)) continue;
    seen.add(key);
    toAdd.push(cleaned);
  }
  if (!toAdd.length) return research;
  return {
    ...research,
    lists: research.lists.map((list) =>
      list.id !== target.id ? list : { ...list, entries: [...(list.entries || []), ...toAdd] },
    ),
  };
}

/**
 * B5, B10: returns the preferences patch for competitions only when the user modified their
 * competitions during onboarding, else null (never alters onboardingComplete when skipped/untouched).
 */
export function competitionPatch({ touched = false, selectedIds = [], europeIds = [] } = {}) {
  if (!touched) return null;
  const ids = [...new Set(Array.isArray(selectedIds) ? selectedIds.filter((id) => typeof id === "string") : [])];
  const europe = Array.isArray(europeIds) ? europeIds : [];
  const isEurope = ids.length > 0 && ids.length === europe.length && europe.every((id) => ids.includes(id));
  return {
    focus: isEurope ? "europe" : "all",
    favoriteLeagueIds: ids,
    onboardingComplete: true,
  };
}

function dedupeItems(rows, mapRow) {
  if (!Array.isArray(rows)) return [];
  const seen = new Set();
  const out = [];
  for (const row of rows) {
    const item = mapRow(row);
    if (!item || seen.has(item.id)) continue;
    seen.add(item.id);
    out.push(item);
  }
  return out;
}

/** B7: normalizes rows from /api/rankings/power?kind=clubs or /api/search (`clubs`). */
export function normalizeSuggestedClubs(body) {
  const rows = Array.isArray(body) ? body : body?.rows ?? body?.clubs;
  return dedupeItems(rows, (row) => {
    const id = row?.teamId || row?.id;
    const name = row?.team || row?.name;
    if (typeof id !== "string" || !CLUB_ID.test(id) || typeof name !== "string" || !name.trim()) return null;
    return {
      id,
      kind: "clubs",
      name: name.trim(),
      subtitle: typeof (row.league || row.meta || row.country) === "string" ? (row.league || row.meta || row.country).trim() : "",
      imageUrl: safeImage(row.imageUrl || row.teamImageUrl),
    };
  });
}

/** B7: normalizes rows from /api/nations. */
export function normalizeSuggestedNations(body) {
  const rows = Array.isArray(body) ? body : body?.nations ?? body?.rows;
  return dedupeItems(rows, (row) => {
    const id = row?.id || row?.teamId;
    const name = row?.name || row?.team;
    if (typeof id !== "string" || !CLUB_ID.test(id) || typeof name !== "string" || !name.trim()) return null;
    return {
      id,
      kind: "nations",
      name: name.trim(),
      subtitle: typeof (row.confederation || row.country || row.meta) === "string" ? (row.confederation || row.country || row.meta).trim() : "",
      imageUrl: safeImage(row.imageUrl),
    };
  });
}

/** B7: normalizes rows from /api/rankings/power?kind=players or /api/search (`players`). */
export function normalizeSuggestedPlayers(body) {
  const rows = Array.isArray(body) ? body : body?.rows ?? body?.players;
  return dedupeItems(rows, (row) => {
    const id = row?.playerId || row?.id;
    const name = row?.name;
    if (typeof id !== "string" || !PLAYER_ID.test(id) || typeof name !== "string" || !name.trim()) return null;
    return {
      id,
      kind: "players",
      name: name.trim(),
      subtitle: typeof (row.team || row.meta) === "string" ? (row.team || row.meta).trim() : "",
      imageUrl: safeImage(row.imageUrl),
    };
  });
}

/** Accent-insensitive, case-insensitive local filter over normalized items. */
export function filterOnboardingItems(items, query) {
  const list = Array.isArray(items) ? items : [];
  const needle = foldText(query);
  if (!needle) return list;
  return list.filter((item) => foldText(`${item?.name || ""} ${item?.subtitle || ""}`).includes(needle));
}
