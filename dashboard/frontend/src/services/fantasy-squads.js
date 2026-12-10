/**
 * Client-side fantasy squad persistence, ready-made watchlist synchronization,
 * and O(1) lookup indices for flagging fantasy players across tables, fixtures,
 * and match pages.
 *
 * Pure helpers (tested without DOM) + lightweight localStorage readers/writers.
 */
import { FANTASY_BY_ID } from "./fantasy-leagues.js";
import { cleanEntry, cleanResearch } from "./research-storage.js";

export const FANTASY_SQUADS_KEY = "vega.fantasy.squads.v1";
export const FANTASY_SQUADS_EVENT = "vega:fantasy-squads";
export const FANTASY_AUTO_SYNC_TTL_MS = 6 * 60 * 60 * 1000;
export const FANTASY_AUTO_SYNC_RETRY_MS = 15 * 60 * 1000;

const PLAYER_ID_RE = /^p_[A-Za-z0-9]+$/;
const TEAM_ID_RE = /^t_[A-Za-z0-9]+$/;
const HTTPS_RE = /^https:\/\//;
const POSITIONS = new Set(["G", "D", "M", "F"]);
const MAX_SQUAD_PLAYERS = 30;

const shortText = (value, max = 80) =>
  typeof value === "string" ? value.trim().slice(0, max) : "";

export const fantasyListId = (providerId) => `fantasy-${providerId}`;

export function fantasyProviderFromListId(listId) {
  if (typeof listId !== "string" || !listId.startsWith("fantasy-")) return null;
  const providerId = listId.slice("fantasy-".length);
  return FANTASY_BY_ID[providerId] ? providerId : null;
}

export function fantasyListName(provider, squad) {
  const short = provider?.shortName || "Fantasy";
  const team = shortText(squad?.teamName, 40);
  const full = team ? `${short} · ${team}` : short;
  return full.slice(0, 60);
}

/** Normalises one player row inside a synced/imported fantasy squad. */
export function cleanSquadPlayer(raw) {
  if (!raw || typeof raw !== "object") return null;
  const name = shortText(raw.name || raw.vegaPlayerName || raw.webName, 90);
  if (!name) return null;
  const vegaPlayerId = typeof raw.vegaPlayerId === "string" && PLAYER_ID_RE.test(raw.vegaPlayerId)
    ? raw.vegaPlayerId
    : "";
  const vegaTeamId = typeof raw.vegaTeamId === "string" && TEAM_ID_RE.test(raw.vegaTeamId)
    ? raw.vegaTeamId
    : "";
  const vegaImageUrl = typeof raw.vegaImageUrl === "string" && HTTPS_RE.test(raw.vegaImageUrl)
    ? raw.vegaImageUrl.slice(0, 1000)
    : "";
  const pos = typeof raw.position === "string" ? raw.position.trim().toUpperCase().slice(0, 1) : "";
  const numOrNull = (v) => (v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v)) ? Number(v) : null);
  return {
    externalId: shortText(String(raw.externalId ?? ""), 48),
    name,
    webName: shortText(raw.webName || name, 48),
    clubName: shortText(raw.clubName, 64),
    position: POSITIONS.has(pos) ? pos : "",
    isCaptain: raw.isCaptain === true,
    isViceCaptain: raw.isViceCaptain === true,
    isBench: raw.isBench === true,
    officialPoints: numOrNull(raw.officialPoints),
    officialForm: numOrNull(raw.officialForm),
    price: numOrNull(raw.price),
    ownership: numOrNull(raw.ownership),
    availability: ["a", "d", "i", "s", "u"].includes(raw.availability) ? raw.availability : "a",
    chanceOfPlaying: numOrNull(raw.chanceOfPlaying),
    news: shortText(raw.news, 140),
    vegaPlayerId,
    vegaPlayerName: shortText(raw.vegaPlayerName || name, 90),
    vegaImageUrl,
    vegaTeamId,
    matched: Boolean(vegaPlayerId),
  };
}

/** Normalises one synced fantasy squad object, or null if invalid. */
export function cleanFantasySquad(providerId, raw) {
  const provider = FANTASY_BY_ID[providerId];
  if (!provider || !raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const teamId = shortText(String(raw.teamId ?? ""), 96);
  if (!teamId) return null;
  const players = [];
  const seen = new Set();
  for (const item of Array.isArray(raw.players) ? raw.players : []) {
    const clean = cleanSquadPlayer(item);
    if (!clean) continue;
    const dedupeKey = clean.vegaPlayerId || `${clean.externalId}:${clean.name.toLowerCase()}`;
    if (seen.has(dedupeKey)) continue;
    seen.add(dedupeKey);
    players.push(clean);
    if (players.length >= MAX_SQUAD_PLAYERS) break;
  }
  const intOrNull = (v) => (v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v)) ? Math.trunc(Number(v)) : null);
  const numOrNull = (v) => (v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v)) ? Number(v) : null);
  const leagues = (Array.isArray(raw.leagues) ? raw.leagues : [])
    .slice(0, 25)
    .map((l) => {
      if (!l || typeof l !== "object" || !l.id || !l.name) return null;
      const rank = intOrNull(l.rank);
      if (rank == null || rank <= 0) return null;
      return {
        id: shortText(String(l.id), 48),
        name: shortText(String(l.name), 80),
        kind: l.kind === "h2h" ? "h2h" : "classic",
        scope: l.scope === "private" ? "private" : "public",
        rank,
        lastRank: intOrNull(l.lastRank),
        totalEntries: intOrNull(l.totalEntries),
        percentile: intOrNull(l.percentile),
      };
    })
    .filter(Boolean);
  const standings = Array.isArray(raw.standings)
    ? raw.standings
        .slice(0, 50)
        .map((r) =>
          r && typeof r === "object"
            ? {
                rank: intOrNull(r.rank) ?? 0,
                lastRank: intOrNull(r.lastRank),
                teamId: shortText(String(r.teamId ?? ""), 48),
                teamName: shortText(String(r.teamName ?? ""), 80),
                managerName: shortText(String(r.managerName ?? ""), 80),
                totalPoints: numOrNull(r.totalPoints),
                eventPoints: numOrNull(r.eventPoints),
                isMe: r.isMe === true,
              }
            : null,
        )
        .filter(Boolean)
    : null;
  return {
    providerId,
    teamId,
    subTeamId: shortText(String(raw.subTeamId ?? ""), 64),
    teamName: shortText(raw.teamName, 80) || teamId,
    managerName: shortText(raw.managerName, 80),
    gameweek: intOrNull(raw.gameweek),
    totalPoints: intOrNull(raw.totalPoints),
    overallRank: intOrNull(raw.overallRank),
    previousRank: intOrNull(raw.previousRank),
    totalManagers: intOrNull(raw.totalManagers),
    eventPoints: numOrNull(raw.eventPoints),
    eventRank: intOrNull(raw.eventRank),
    nextGameweek: intOrNull(raw.nextGameweek),
    nextDeadline: typeof raw.nextDeadline === "string" ? raw.nextDeadline.slice(0, 40) : "",
    leagues,
    standings: standings?.length ? standings : null,
    syncMode: raw.syncMode === "live_api" ? "live_api" : provider.syncMode,
    syncedAt: typeof raw.syncedAt === "string" && raw.syncedAt ? raw.syncedAt.slice(0, 40) : "",
    players,
  };
}

/** Normalises a { [providerId]: squad } map, dropping invalid entries. */
export function cleanFantasySquads(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const out = {};
  for (const [providerId, value] of Object.entries(raw)) {
    const clean = cleanFantasySquad(providerId, value);
    if (clean) out[providerId] = clean;
  }
  return out;
}

/** Builds clean ResearchContext watchlist entries for every Vega-matched player in a squad. */
export function buildWatchlistEntries(squad, season = "") {
  if (!squad || !Array.isArray(squad.players)) return [];
  const out = [];
  const seen = new Set();
  for (const p of squad.players) {
    if (!p?.vegaPlayerId || seen.has(p.vegaPlayerId)) continue;
    const entry = cleanEntry({
      kind: "players",
      id: p.vegaPlayerId,
      name: p.vegaPlayerName || p.name,
      imageUrl: p.vegaImageUrl || "",
      season,
    });
    if (entry) {
      seen.add(entry.id);
      out.push(entry);
    }
  }
  return out;
}

/**
 * Upserts (when squad is non-null and has matched players) or removes (when squad is null)
 * the dedicated fantasy watchlist (`fantasy-<providerId>`) inside ResearchContext's data.
 * Pure: returns a cleaned Research object safe for storage & Account API sync.
 */
export function syncSquadToResearchLists(researchData, providerId, squad, season = "") {
  const base = cleanResearch(researchData);
  const provider = FANTASY_BY_ID[providerId];
  if (!provider) return base;
  const listId = fantasyListId(providerId);
  const entries = squad ? buildWatchlistEntries(squad, season) : [];

  let nextLists;
  if (!squad || entries.length === 0) {
    nextLists = base.lists.filter((list) => list.id !== listId);
  } else {
    const listObj = { id: listId, name: fantasyListName(provider, squad), entries };
    const exists = base.lists.some((list) => list.id === listId);
    nextLists = exists
      ? base.lists.map((list) => (list.id === listId ? listObj : list))
      : [...base.lists, listObj];
  }
  if (!nextLists.length) nextLists = [{ id: "main", name: "Ma sélection", entries: [] }];
  const activeList = nextLists.some((l) => l.id === base.activeList) ? base.activeList : nextLists[0].id;
  return cleanResearch({ ...base, lists: nextLists, activeList });
}

/**
 * Returns true if upserting `squad` would change the existing `fantasy-<providerId>`
 * watchlist's name or matched player IDs (avoids redundant AWS Account API writes when
 * an auto-refresh only updates points/ranks with an unchanged roster).
 */
export function fantasyWatchlistChanged(researchData, providerId, squad, season = "") {
  const provider = FANTASY_BY_ID[providerId];
  if (!provider || !squad) return false;
  const entries = buildWatchlistEntries(squad, season);
  if (!entries.length) return false;
  const listId = fantasyListId(providerId);
  const existing = (Array.isArray(researchData?.lists) ? researchData.lists : []).find(
    (list) => list?.id === listId,
  );
  if (!existing) return true;
  if (existing.name !== fantasyListName(provider, squad)) return true;
  const prevEntries = (Array.isArray(existing.entries) ? existing.entries : []).filter(
    (e) => e?.kind === "players" && e.id,
  );
  if (prevEntries.length !== entries.length) return true;
  for (let i = 0; i < entries.length; i += 1) {
    if (prevEntries[i].id !== entries[i].id || prevEntries[i].name !== entries[i].name) {
      return true;
    }
  }
  return false;
}

/**
 * Computes which linked `live_api` fantasy leagues need a background refresh:
 * - missing local squad cache (e.g. signed in on a new device)
 * - linked teamId changed since the last local sync
 * - missing or expired `syncedAt` timestamp (default TTL: 6 hours)
 * Respects per-(providerId, teamId) retry backoff to avoid hammering unreachable upstreams.
 */
export function staleLiveFantasyTargets(
  links,
  squads,
  {
    now = Date.now(),
    ttlMs = FANTASY_AUTO_SYNC_TTL_MS,
    retryMs = FANTASY_AUTO_SYNC_RETRY_MS,
    attemptedAt = {},
  } = {},
) {
  if (!links || typeof links !== "object") return [];
  const targets = [];
  for (const [providerId, rawTeamId] of Object.entries(links)) {
    const provider = FANTASY_BY_ID[providerId];
    if (!provider || provider.syncMode !== "live_api") continue;
    const teamId = typeof rawTeamId === "string" ? rawTeamId.trim() : "";
    if (!teamId) continue;

    const attemptKey = `${providerId}:${teamId}`;
    const lastAttempt = attemptedAt?.[attemptKey];
    if (typeof lastAttempt === "number" && Number.isFinite(lastAttempt) && now - lastAttempt < retryMs) {
      continue;
    }

    const squad = squads?.[providerId];
    const teamChanged = !squad || squad.teamId !== teamId;
    const syncedMs = squad?.syncedAt ? Date.parse(squad.syncedAt) : NaN;
    const expired = !Number.isFinite(syncedMs) || now - syncedMs >= ttlMs;
    if (!teamChanged && !expired) continue;

    targets.push({
      providerId,
      teamId,
      subTeamId: !teamChanged && squad?.subTeamId ? squad.subTeamId : "",
      reason: teamChanged ? "missing_or_changed" : "stale",
    });
  }
  return targets;
}

/**
 * Builds fast O(1) lookup structures from local fantasy squads + synced ResearchContext
 * `fantasy-*` lists (so cross-device sign-ins show badges immediately before a manual refresh).
 */
export function buildFantasyIndex(squads = {}, researchLists = []) {
  const playerBadges = new Map();
  const teamBadges = new Map();
  const playerIds = new Set();
  const leagueIdsSet = new Set();
  const seenProviderPlayer = new Set();
  let allSingleLeagueLive = true;

  const pushPlayerBadge = (playerId, badge) => {
    const key = `${badge.providerId}:${playerId}`;
    if (seenProviderPlayer.has(key)) return;
    seenProviderPlayer.add(key);
    playerIds.add(playerId);
    const list = playerBadges.get(playerId) || [];
    list.push(badge);
    playerBadges.set(playerId, list);
  };

  let activeSquadCount = 0;

  for (const [providerId, squad] of Object.entries(squads || {})) {
    const provider = FANTASY_BY_ID[providerId];
    if (!provider || !squad?.players?.length) continue;
    let matchedInSquad = 0;
    const perTeam = new Map();
    for (const p of squad.players) {
      if (!p.vegaPlayerId) continue;
      matchedInSquad += 1;
      pushPlayerBadge(p.vegaPlayerId, {
        providerId,
        shortName: provider.shortName,
        badgeLabel: provider.badgeLabel,
        country: provider.country,
        isCaptain: Boolean(p.isCaptain),
        isViceCaptain: Boolean(p.isViceCaptain),
        isBench: Boolean(p.isBench),
      });
      if (p.vegaTeamId) {
        const names = perTeam.get(p.vegaTeamId) || [];
        names.push(p.webName || p.vegaPlayerName || p.name);
        perTeam.set(p.vegaTeamId, names);
      }
    }
    if (matchedInSquad > 0) {
      activeSquadCount += 1;
      if (provider.leagueId && provider.id !== "fantrax") leagueIdsSet.add(provider.leagueId);
      if (provider.syncMode !== "live_api" || provider.id === "fantrax") allSingleLeagueLive = false;
    }
    for (const [teamId, names] of perTeam.entries()) {
      const list = teamBadges.get(teamId) || [];
      list.push({
        providerId,
        shortName: provider.shortName,
        badgeLabel: provider.badgeLabel,
        country: provider.country,
        players: names,
      });
      teamBadges.set(teamId, list);
    }
  }

  // Hydrate player badges from synced ResearchContext fantasy-* lists if local squad cache is absent.
  for (const list of Array.isArray(researchLists) ? researchLists : []) {
    const providerId = fantasyProviderFromListId(list?.id);
    if (!providerId) continue;
    const provider = FANTASY_BY_ID[providerId];
    let addedFromList = false;
    for (const entry of Array.isArray(list.entries) ? list.entries : []) {
      if (entry?.kind !== "players" || !PLAYER_ID_RE.test(entry.id || "")) continue;
      const before = seenProviderPlayer.size;
      pushPlayerBadge(entry.id, {
        providerId,
        shortName: provider.shortName,
        badgeLabel: provider.badgeLabel,
        country: provider.country,
        isCaptain: false,
        isViceCaptain: false,
        isBench: false,
      });
      if (seenProviderPlayer.size > before) addedFromList = true;
    }
    if (addedFromList && !squads?.[providerId]?.players?.length) {
      activeSquadCount += 1;
      if (provider.leagueId && provider.id !== "fantrax") leagueIdsSet.add(provider.leagueId);
      allSingleLeagueLive = false;
    }
  }

  const teamIds = [...teamBadges.keys()].sort();
  const leagueIds = [...leagueIdsSet].sort();
  return {
    playerBadges,
    teamBadges,
    playerIds,
    teamIds,
    leagueIds,
    hasSingleLeagueLive: activeSquadCount > 0 && allSingleLeagueLive && teamIds.length > 0 && leagueIds.length > 0,
    activeSquadCount,
  };
}

export function readFantasySquads() {
  try {
    const raw = window.localStorage.getItem(FANTASY_SQUADS_KEY);
    return raw ? cleanFantasySquads(JSON.parse(raw)) : {};
  } catch {
    return {};
  }
}

export function writeFantasySquads(squads, { emit = true } = {}) {
  const clean = cleanFantasySquads(squads);
  const hasAny = Object.keys(clean).length > 0;
  try {
    if (hasAny) window.localStorage.setItem(FANTASY_SQUADS_KEY, JSON.stringify(clean));
    else window.localStorage.removeItem(FANTASY_SQUADS_KEY);
  } catch {}
  if (emit && typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(FANTASY_SQUADS_EVENT, { detail: clean }));
  }
  return clean;
}

/** Lightweight zero-credential bookmarklet generator (avoids bundling analytics into /compte). */
export function buildBookmarkletCode(origin, providerId = "mpg") {
  const safeOrigin = String(origin || "https://vegasport.app").replace(/\/+$/, "");
  const safeProvider = /^[a-z0-9_]+$/i.test(providerId) ? providerId : "mpg";
  const script = `(function(){var s=(window.getSelection&&String(window.getSelection()).trim())||'';var out=[];if(s){out=s.split(/[\\r\\n,;]+/)}else{var sel='[class*="player-name"],[class*="playerName"],[class*="PlayerName"],[data-testid*="player"],.pitch .name,.lineup .name,td[class*="player"],.roster-player-name';document.querySelectorAll(sel).forEach(function(el){var t=(el.innerText||el.textContent||'').trim().split('\\n')[0];if(t&&t.length>=2&&t.length<=42&&!/^\\d+$/.test(t))out.push(t);});}var seen={},clean=[];out.forEach(function(n){var k=n.trim().toLowerCase();if(k.length>=2&&!seen[k]&&clean.length<25){seen[k]=1;clean.push(n.trim());}});if(!clean.length){alert('Select your squad names on the page first, then click Send to Vega Fantasy.');return;}window.open(${JSON.stringify(safeOrigin)}+'/compte?fantasyImport=${safeProvider}&roster='+encodeURIComponent(clean.join('\\n'))+'#fantasy','_blank');})();`;
  return `javascript:${script}`;
}

/** Safely bounds & sanitises `?fantasyImport=<provider>&roster=<names>` URL query params. */
export function parseImportedRosterParam(rawRoster) {
  if (typeof rawRoster !== "string") return "";
  return rawRoster
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f<>]/g, "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length >= 2 && line.length <= 72)
    .slice(0, 30)
    .join("\n")
    .slice(0, 2000);
}
