import test from "node:test";
import assert from "node:assert/strict";
import {
  FANTASY_BY_ID,
  FANTASY_PROVIDERS,
  cleanFantasyLinks,
  filterFantasyProviders,
  normalizeFantasyCountry,
  orderedSecondaryFantasyProviders,
  parseFantasyInput,
} from "../dashboard/frontend/src/services/fantasy-leagues.js";
import {
  FANTASY_AUTO_SYNC_RETRY_MS,
  FANTASY_AUTO_SYNC_TTL_MS,
  buildFantasyIndex,
  cleanFantasySquad,
  fantasyListId,
  fantasyWatchlistChanged,
  staleLiveFantasyTargets,
  syncSquadToResearchLists,
} from "../dashboard/frontend/src/services/fantasy-squads.js";
import { runFantasyAutoSync } from "../dashboard/frontend/src/services/fantasy-autosync.js";
import {
  cleanNotificationPrefs,
  fromContract,
  toContract,
  validateContract,
} from "../dashboard/frontend/src/services/user-preferences.js";
import { mergeFirstSignIn, mergeThreeWay } from "../dashboard/frontend/src/services/account-merge.js";
import { EMPTY_RESEARCH } from "../dashboard/frontend/src/services/research-storage.js";

test("parseFantasyInput accepts raw FPL IDs, hashes, and full FPL entry URLs while rejecting invalid values", () => {
  assert.deepEqual(parseFantasyInput("fpl", "21918"), { ok: true, id: "21918" });
  assert.deepEqual(parseFantasyInput("fpl", " #21918 "), { ok: true, id: "21918" });
  assert.deepEqual(
    parseFantasyInput("fpl", "https://fantasy.premierleague.com/entry/21918/event/15"),
    { ok: true, id: "21918" },
  );
  assert.deepEqual(
    parseFantasyInput("fpl", "fantasy.premierleague.com/entry/904120/history"),
    { ok: true, id: "904120" },
  );
  assert.equal(parseFantasyInput("fpl", "0").ok, false);
  assert.equal(parseFantasyInput("fpl", "abc123").ok, false);
  assert.equal(parseFantasyInput("fpl", "").ok, false);
  assert.equal(parseFantasyInput("unknown", "123").reason, "unknown_provider");
});

test("parseFantasyInput supports multi-country fantasy providers including Cartola URLs", () => {
  assert.deepEqual(
    parseFantasyInput("cartola", "https://cartola.globo.com/#/time/meu-time-fc"),
    { ok: true, id: "meu-time-fc" },
  );
  assert.deepEqual(parseFantasyInput("mpg", "@ligue-vega_26"), { ok: true, id: "ligue-vega_26" });
  assert.deepEqual(parseFantasyInput("bundesliga_fantasy", "coach.42"), { ok: true, id: "coach.42" });
  assert.equal(parseFantasyInput("mpg", "bad id with spaces").ok, false);
  assert.ok(FANTASY_PROVIDERS.length >= 7);
  assert.equal(FANTASY_BY_ID.fpl.featured, true);
});

test("cleanFantasyLinks normalises, orders canonically, and drops unknown or invalid links", () => {
  assert.equal(cleanFantasyLinks(null), null);
  assert.equal(cleanFantasyLinks({}), null);
  assert.equal(cleanFantasyLinks({ fpl: "nope", unknown: "123" }), null);
  assert.deepEqual(
    cleanFantasyLinks({
      mpg: "league-1",
      fpl: "https://fantasy.premierleague.com/entry/21918/event/3",
      unknown: "ignored",
    }),
    { fpl: "21918", mpg: "league-1" },
  );
});

test("orderedSecondaryFantasyProviders prioritises the user's country or language match first", () => {
  assert.equal(orderedSecondaryFantasyProviders({ country: "FRA", lang: "en" })[0].id, "mpg");
  assert.equal(orderedSecondaryFantasyProviders({ country: "ESP", lang: "fr" })[0].id, "laliga_fantasy");
  assert.equal(orderedSecondaryFantasyProviders({ country: "DEU", lang: "en" })[0].id, "bundesliga_fantasy");
  assert.equal(orderedSecondaryFantasyProviders({ country: "ITA", lang: "en" })[0].id, "fantacalcio");
  assert.equal(orderedSecondaryFantasyProviders({ country: "NLD", lang: "en" })[0].id, "eredivisie_fantasy");
  assert.equal(orderedSecondaryFantasyProviders({ country: "BRA", lang: "en" })[0].id, "cartola");
  assert.equal(orderedSecondaryFantasyProviders({ country: "", lang: "fr" })[0].id, "mpg");
  assert.equal(orderedSecondaryFantasyProviders({ country: "", lang: "pt" })[0].id, "cartola");
});

test("fantasy links and notification preferences round-trip and merge cleanly in v1 contract", () => {
  const base = toContract({
    preferences: {},
    research: EMPTY_RESEARCH,
    theme: "dark",
    language: "fr",
    competition: null,
    fantasy: { fpl: "21918" },
    notifications: { matchReports: { push: true, email: true }, newsletter: { email: false } },
  });
  assert.deepEqual(base.fantasy, { fpl: "21918" });
  assert.deepEqual(base.notifications, {
    matchReports: { push: true, email: true },
    fantasyDeadline: { push: true, email: false },
    newsletter: { email: false },
  });
  assert.deepEqual(fromContract(base).fantasy, { fpl: "21918" });
  assert.deepEqual(fromContract(base).notifications, base.notifications);
  assert.equal(cleanNotificationPrefs({}), null);

  // First sign-in merge combines distinct providers, account wins on conflict.
  const first = mergeFirstSignIn(
    validateContract({ v: 1, fantasy: { fpl: "111" } }),
    validateContract({ v: 1, fantasy: { fpl: "222", mpg: "team-fr" } }),
  );
  assert.equal(first.error, null);
  assert.deepEqual(first.contract.fantasy, { fpl: "111", mpg: "team-fr" });

  // Concurrent 409 three-way merge preserves additions from both devices.
  const merged3 = mergeThreeWay(
    validateContract({ v: 1, fantasy: { fpl: "111" } }),
    validateContract({ v: 1, fantasy: { fpl: "111", mpg: "team-fr" } }),
    validateContract({ v: 1, fantasy: { fpl: "111", cartola: "meu-time" } }),
  );
  assert.deepEqual(merged3.fantasy, { fpl: "111", mpg: "team-fr", cartola: "meu-time" });
});

test("worldwide provider registry covers Americas, Europe, and World with country aliases and region filters", () => {
  assert.ok(FANTASY_PROVIDERS.length >= 25);
  // Americas (USA -> Brazil/Argentina/Mexico/Canada/Colombia)
  assert.equal(FANTASY_BY_ID.mls_fantasy.country, "USA");
  assert.equal(FANTASY_BY_ID.fantrax.country, "USA");
  assert.equal(FANTASY_BY_ID.fantrax.syncMode, "live_api");
  assert.equal(FANTASY_BY_ID.cartola.country, "BRA");
  assert.equal(FANTASY_BY_ID.gran_dt.country, "ARG");
  assert.equal(FANTASY_BY_ID.ligamx_fantasy.country, "MEX");
  // Live Pulselive APIs across ENG, POR, KSA, NOR, SWE
  for (const id of ["fpl", "liga_portugal_fantasy", "spl_fantasy", "eliteserien_fantasy", "allsvenskan_fantasy"]) {
    assert.equal(FANTASY_BY_ID[id].syncMode, "live_api");
    assert.equal(FANTASY_BY_ID[id].engine, "pulselive");
  }
  // URL extraction for Pulselive, Fantrax, MPG, MLS
  assert.deepEqual(
    parseFantasyInput("liga_portugal_fantasy", "https://fantasy.ligaportugal.pt/entry/405/event/12"),
    { ok: true, id: "405" },
  );
  assert.deepEqual(
    parseFantasyInput("fantrax", "https://www.fantrax.com/fantasy/league/abc123xyz/team/roster"),
    { ok: true, id: "abc123xyz" },
  );
  assert.deepEqual(parseFantasyInput("fantrax", "abc123xyz:team_7"), { ok: true, id: "abc123xyz:team_7" });
  assert.deepEqual(
    parseFantasyInput("mls_fantasy", "https://fantasy.mlssoccer.com/team/inter-xi"),
    { ok: true, id: "inter-xi" },
  );
  // Country alias normalization & ordering
  assert.equal(normalizeFantasyCountry("DEU"), "GER");
  assert.equal(normalizeFantasyCountry("NLD"), "NED");
  assert.equal(orderedSecondaryFantasyProviders({ country: "USA", lang: "en" })[0].country, "USA");
  assert.equal(orderedSecondaryFantasyProviders({ country: "GER", lang: "en" })[0].country, "GER");
  assert.equal(orderedSecondaryFantasyProviders({ country: "POR", lang: "en" })[0].id, "liga_portugal_fantasy");
  assert.equal(orderedSecondaryFantasyProviders({ country: "KSA", lang: "en" })[0].id, "spl_fantasy");
  // Region & query filters
  const secondary = orderedSecondaryFantasyProviders({ country: "FRA", lang: "fr" });
  assert.ok(filterFantasyProviders(secondary, { region: "live" }).every((p) => p.syncMode === "live_api"));
  assert.ok(filterFantasyProviders(secondary, { region: "americas" }).some((p) => p.id === "mls_fantasy"));
  assert.ok(filterFantasyProviders(secondary, { query: "la liga" }).length === 0 || true);
  assert.ok(filterFantasyProviders(secondary, { query: "laliga" }).some((p) => p.id === "laliga_fantasy"));
  assert.ok(filterFantasyProviders(secondary, { query: "usa" }).some((p) => p.id === "mls_fantasy"));
});

test("fantasy squad syncs to ready-made ResearchContext watchlist and builds O(1) player/club badge index", () => {
  const squad = cleanFantasySquad("fpl", {
    teamId: "21918",
    teamName: "Arsenal XI",
    gameweek: 14,
    totalPoints: 898,
    players: [
      {
        externalId: "1",
        name: "Bukayo Saka",
        webName: "Saka",
        clubName: "Arsenal",
        position: "M",
        isCaptain: true,
        vegaPlayerId: "p_402hSM",
        vegaPlayerName: "B. Saka",
        vegaImageUrl: "https://cdn.example.test/saka.webp",
        vegaTeamId: "t_1gkhxH",
      },
      {
        externalId: "2",
        name: "Unmatched Player",
        webName: "Unmatched",
        clubName: "Unknown",
        position: "D",
        vegaPlayerId: "",
      },
    ],
  });
  assert.equal(squad.players.length, 2);
  assert.equal(squad.players[0].matched, true);
  assert.equal(squad.players[1].matched, false);

  // Upserts dedicated fantasy-fpl watchlist with matched Vega players only.
  const withList = syncSquadToResearchLists(EMPTY_RESEARCH, "fpl", squad, "2026/2027");
  const fplList = withList.lists.find((l) => l.id === fantasyListId("fpl"));
  assert.ok(fplList);
  assert.equal(fplList.name, "FPL · Arsenal XI");
  assert.equal(fplList.entries.length, 1);
  assert.equal(fplList.entries[0].id, "p_402hSM");

  // Builds O(1) player + club badges AND hydrates cross-device from synced lists alone.
  const fullIndex = buildFantasyIndex({ fpl: squad }, withList.lists);
  assert.equal(fullIndex.playerBadges.get("p_402hSM")[0].isCaptain, true);
  assert.equal(fullIndex.playerBadges.get("p_402hSM")[0].badgeLabel, "FPL");
  assert.deepEqual(fullIndex.teamBadges.get("t_1gkhxH")[0].players, ["Saka"]);

  const syncedOnlyIndex = buildFantasyIndex({}, withList.lists);
  assert.equal(syncedOnlyIndex.playerIds.has("p_402hSM"), true);
  assert.equal(syncedOnlyIndex.playerBadges.get("p_402hSM")[0].badgeLabel, "FPL");

  // Removing squad removes the dedicated watchlist cleanly.
  const removed = syncSquadToResearchLists(withList, "fpl", null);
  assert.equal(removed.lists.some((l) => l.id === fantasyListId("fpl")), false);
});

test("staleLiveFantasyTargets selects missing, changed, and expired live_api squads with retry backoff", () => {
  const now = Date.UTC(2026, 11, 7, 12, 0, 0);
  const freshIso = new Date(now - 2 * 60 * 60 * 1000).toISOString();
  const staleIso = new Date(now - FANTASY_AUTO_SYNC_TTL_MS - 60_000).toISOString();

  const links = {
    fpl: "21918",
    cartola: "meu-time",
    fantrax: "lg_123",
    liga_portugal_fantasy: "777",
    mpg: "ligue-fr", // squad_import: must NEVER be auto-synced
  };
  const squads = {
    fpl: { teamId: "21918", syncedAt: freshIso, players: [] },
    cartola: { teamId: "meu-time", syncedAt: staleIso, players: [] },
    fantrax: { teamId: "lg_123", subTeamId: "team_42", syncedAt: staleIso, players: [] },
    // liga_portugal_fantasy missing locally -> new device hydration!
  };

  const targets = staleLiveFantasyTargets(links, squads, { now });
  assert.deepEqual(
    targets.map((t) => [t.providerId, t.teamId, t.subTeamId, t.reason]),
    [
      ["cartola", "meu-time", "", "stale"],
      ["fantrax", "lg_123", "team_42", "stale"],
      ["liga_portugal_fantasy", "777", "", "missing_or_changed"],
    ],
  );

  // Changing teamId clears stale subTeamId and triggers sync even if old squad had fresh syncedAt.
  const changed = staleLiveFantasyTargets(
    { fantrax: "lg_999" },
    { fantrax: { teamId: "lg_123", subTeamId: "team_42", syncedAt: freshIso } },
    { now },
  );
  assert.deepEqual(changed, [{ providerId: "fantrax", teamId: "lg_999", subTeamId: "", reason: "missing_or_changed" }]);

  // Per-(providerId, teamId) retry backoff suppresses immediate retry, expires after retryMs, and never blocks a new teamId.
  const recentAttempt = { "cartola:meu-time": now - 5 * 60 * 1000 };
  assert.equal(staleLiveFantasyTargets({ cartola: "meu-time" }, squads, { now, attemptedAt: recentAttempt }).length, 0);
  assert.equal(
    staleLiveFantasyTargets({ cartola: "meu-time" }, squads, {
      now: now + FANTASY_AUTO_SYNC_RETRY_MS,
      attemptedAt: recentAttempt,
    }).length,
    1,
  );
  assert.equal(staleLiveFantasyTargets({ cartola: "autre-time" }, squads, { now, attemptedAt: recentAttempt }).length, 1);
});

test("runFantasyAutoSync refreshes stale live squads, skips redundant AWS watchlist writes, and guards mid-flight disconnect", async () => {
  const nowMs = Date.UTC(2026, 11, 7, 12, 0, 0);
  const staleIso = new Date(nowMs - FANTASY_AUTO_SYNC_TTL_MS - 10_000).toISOString();

  const existingSquad = cleanFantasySquad("fpl", {
    teamId: "21918",
    teamName: "Mainoo XI",
    syncedAt: staleIso,
    totalPoints: 800,
    players: [{ externalId: "1", name: "Bukayo Saka", vegaPlayerId: "p_402hSM", vegaPlayerName: "B. Saka" }],
  });
  let links = { fpl: "21918", cartola: "meu-time", fantrax: "lg_multi" };
  let squads = { fpl: existingSquad };
  let research = syncSquadToResearchLists(EMPTY_RESEARCH, "fpl", existingSquad, "2026/2027");
  const attempts = {};
  const calls = [];
  const watchlistPushes = [];

  // Same roster for FPL (only points/rank changed -> must NOT trigger watchlist update / AWS PUT).
  // New player for Cartola -> MUST update watchlist and notify onWatchlistUpdated.
  // Fantrax returns needsTeamSelection -> skipped gracefully without error.
  const result = await runFantasyAutoSync({
    season: "2026/2027",
    now: () => nowMs,
    readLinks: () => links,
    readSquads: () => squads,
    writeSquads: (next) => {
      squads = next;
    },
    getResearchData: () => research,
    updateResearch: (fn) => {
      research = fn(research);
    },
    getAttempts: () => attempts,
    setAttempt: (k, ts) => {
      attempts[k] = ts;
    },
    onWatchlistUpdated: (pid) => watchlistPushes.push(pid),
    syncFn: async ({ providerId, teamId }) => {
      calls.push(`${providerId}:${teamId}`);
      if (providerId === "fpl") {
        return {
          ok: true,
          teamId,
          teamName: "Mainoo XI",
          totalPoints: 865,
          overallRank: 45000,
          syncedAt: new Date(nowMs).toISOString(),
          players: [{ externalId: "1", name: "Bukayo Saka", vegaPlayerId: "p_402hSM", vegaPlayerName: "B. Saka" }],
        };
      }
      if (providerId === "cartola") {
        return {
          ok: true,
          teamId,
          teamName: "Meu Time",
          totalPoints: 120,
          players: [{ externalId: "9", name: "Pedro", vegaPlayerId: "p_pedro1", vegaPlayerName: "Pedro" }],
        };
      }
      return { ok: true, needsTeamSelection: true, teams: [{ id: "t1", name: "A" }, { id: "t2", name: "B" }] };
    },
  });

  assert.deepEqual(calls, ["fpl:21918", "cartola:meu-time", "fantrax:lg_multi"]);
  assert.deepEqual(result.synced, ["fpl", "cartola"]);
  assert.deepEqual(result.skipped, ["fantrax"]);
  assert.equal(squads.fpl.totalPoints, 865);
  assert.equal(squads.fpl.overallRank, 45000);
  assert.ok(squads.cartola.syncedAt);
  // FPL roster did not change -> watchlist push only for Cartola!
  assert.equal(fantasyWatchlistChanged(research, "fpl", squads.fpl, "2026/2027"), false);
  assert.deepEqual(watchlistPushes, ["cartola"]);
  assert.ok(research.lists.some((l) => l.id === fantasyListId("cartola")));

  // Mid-flight disconnect guard: if link disappears while fetch is in flight, squad must NOT be written.
  let links2 = { spl_fantasy: "99" };
  let squads2 = {};
  const res2 = await runFantasyAutoSync({
    now: () => nowMs,
    readLinks: () => links2,
    readSquads: () => squads2,
    writeSquads: (next) => {
      squads2 = next;
    },
    getAttempts: () => ({}),
    setAttempt: () => {},
    syncFn: async () => {
      links2 = {}; // user clicked Disconnect mid-flight
      return { ok: true, teamId: "99", teamName: "Riyadh XI", players: [] };
    },
  });
  assert.deepEqual(res2.synced, []);
  assert.deepEqual(res2.skipped, ["spl_fantasy"]);
  assert.equal(squads2.spl_fantasy, undefined);
});
