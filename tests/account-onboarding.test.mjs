// Pure rules of the account onboarding popup (VI-178, GitHub #294): docs/COMPTES_SITE.md section 11.
// Written BEFORE dashboard/frontend/src/services/account-onboarding.js:
//  B1  shouldShowOnboarding: only when sync is on, signed-in, isOnboarded === false, and not on excluded paths.
//  B4  mergeOnboardingEntries: appends selected clubs/nations/players to the active list without removing or
//      duplicating existing favourites; cleanEntry validates every addition.
//  B5  competitionPatch: returns null when untouched (skip / no competition change), else { focus, favoriteLeagueIds }.
//  B7  normalizers for /api/rankings/power (clubs, players), /api/nations, and /api/search tolerate missing/bad shapes.
//  B10 independent of preferences.onboardingComplete.
import test from "node:test";
import assert from "node:assert/strict";
import {
  ONBOARDING_EXCLUDED_PATHS,
  competitionPatch,
  filterOnboardingItems,
  mergeOnboardingEntries,
  normalizeSuggestedClubs,
  normalizeSuggestedNations,
  normalizeSuggestedPlayers,
  shouldShowOnboarding,
} from "../dashboard/frontend/src/services/account-onboarding.js";
import { EMPTY_RESEARCH } from "../dashboard/frontend/src/services/research-storage.js";

test("B1 shouldShowOnboarding opens only for signed-in non-onboarded accounts with sync on content pages", () => {
  assert.equal(
    shouldShowOnboarding({ pathname: "/", status: "signed-in", isOnboarded: false, syncOn: true }),
    true,
  );
  assert.equal(
    shouldShowOnboarding({ pathname: "/clubs", status: "signed-in", isOnboarded: false, syncOn: true }),
    true,
  );
  // Signed-out, unknown, off, sync off, already onboarded, or unknown isOnboarded (null/undefined): never opens.
  for (const caseArgs of [
    { pathname: "/", status: "signed-out", isOnboarded: false, syncOn: true },
    { pathname: "/", status: "unknown", isOnboarded: false, syncOn: true },
    { pathname: "/", status: "off", isOnboarded: false, syncOn: true },
    { pathname: "/", status: "signed-in", isOnboarded: false, syncOn: false },
    { pathname: "/", status: "signed-in", isOnboarded: true, syncOn: true },
    { pathname: "/", status: "signed-in", isOnboarded: null, syncOn: true },
    { pathname: "/", status: "signed-in", isOnboarded: undefined, syncOn: true },
  ]) {
    assert.equal(shouldShowOnboarding(caseArgs), false, JSON.stringify(caseArgs));
  }
  // Excluded paths (with or without trailing slash): /connexion, /compte, legal pages.
  for (const excluded of [
    "/connexion",
    "/connexion/",
    "/compte",
    "/compte/",
    "/confidentialite",
    "/conditions-utilisation",
    "/conditions-generales-de-vente",
  ]) {
    assert.equal(
      shouldShowOnboarding({ pathname: excluded, status: "signed-in", isOnboarded: false, syncOn: true }),
      false,
      excluded,
    );
  }
  assert.ok(ONBOARDING_EXCLUDED_PATHS.has("/connexion"));
  assert.ok(ONBOARDING_EXCLUDED_PATHS.has("/compte"));
});

test("B4 mergeOnboardingEntries appends valid selections without dropping or duplicating pre-existing favourites", () => {
  const existing = {
    ...EMPTY_RESEARCH,
    activeList: "main",
    lists: [
      {
        id: "main",
        name: "Ma sélection",
        entries: [
          { id: "t_41iFW3", kind: "clubs", name: "Paris Saint-Germain", season: "", imageUrl: "" },
        ],
      },
      {
        id: "watch",
        name: "Veille",
        entries: [
          { id: "p_0QyXN7", kind: "players", name: "Vitinha", season: "2026/2027", imageUrl: "" },
        ],
      },
    ],
  };
  const next = mergeOnboardingEntries(
    existing,
    [
      // Duplicate of existing club -> ignored
      { id: "t_41iFW3", kind: "clubs", name: "PSG", imageUrl: "https://example.test/psg.png" },
      // New club, nation, player -> added
      { id: "t_4NZcri", kind: "clubs", name: "Real Madrid", imageUrl: "https://example.test/rm.png" },
      { id: "t_Fra001", kind: "nations", name: "France", imageUrl: "https://example.test/fr.png" },
      { id: "p_1xKTvn", kind: "players", name: "Ousmane Dembélé", imageUrl: "https://example.test/od.png" },
      // Invalid id/kind -> dropped safely
      { id: "bad", kind: "clubs", name: "Bad" },
      { id: "p_1xKTvn", kind: "clubs", name: "Mismatch" },
    ],
    "2026/2027",
  );
  const main = next.lists.find((l) => l.id === "main");
  assert.deepEqual(
    main.entries.map((e) => `${e.kind}:${e.id}`),
    ["clubs:t_41iFW3", "clubs:t_4NZcri", "nations:t_Fra001", "players:p_1xKTvn"],
  );
  // Original entry kept intact (name not overwritten).
  assert.equal(main.entries[0].name, "Paris Saint-Germain");
  // Player gets season filled in.
  assert.equal(main.entries[3].season, "2026/2027");
  // Non-active lists stay untouched.
  assert.deepEqual(next.lists.find((l) => l.id === "watch").entries, existing.lists[1].entries);
  // Empty selections return the original reference unchanged.
  assert.equal(mergeOnboardingEntries(existing, [], "2026/2027"), existing);
});

test("B5 B10 competitionPatch updates preferences only when the user touched competitions and leaves skip untouched", () => {
  assert.equal(competitionPatch({ touched: false, selectedIds: ["l_3FJFUl"], europeIds: ["l_3FJFUl"] }), null);
  assert.deepEqual(
    competitionPatch({ touched: true, selectedIds: ["l_3FJFUl", "l_4WFCIZ"], europeIds: ["l_3FJFUl", "l_4WFCIZ"] }),
    { focus: "europe", favoriteLeagueIds: ["l_3FJFUl", "l_4WFCIZ"], onboardingComplete: true },
  );
  assert.deepEqual(
    competitionPatch({ touched: true, selectedIds: ["l_3FJFUl"], europeIds: ["l_3FJFUl", "l_4WFCIZ"] }),
    { focus: "all", favoriteLeagueIds: ["l_3FJFUl"], onboardingComplete: true },
  );
  assert.deepEqual(
    competitionPatch({ touched: true, selectedIds: [], europeIds: ["l_3FJFUl", "l_4WFCIZ"] }),
    { focus: "all", favoriteLeagueIds: [], onboardingComplete: true },
  );
});

test("B7 normalizers handle valid API rows, deduplicate, and tolerate empty or malformed payloads", () => {
  assert.deepEqual(normalizeSuggestedClubs(null), []);
  assert.deepEqual(normalizeSuggestedNations(undefined), []);
  assert.deepEqual(normalizeSuggestedPlayers({ rows: "bad" }), []);

  const clubs = normalizeSuggestedClubs({
    rows: [
      { teamId: "t_41iFW3", team: "Paris Saint-Germain", league: "Ligue 1", imageUrl: "https://cdn.test/psg.webp" },
      { teamId: "t_41iFW3", team: "Duplicate" },
      { id: "t_4NZcri", name: "Real Madrid", meta: "LaLiga", imageUrl: "https://cdn.test/rm.webp" },
      { teamId: "not-valid", team: "Ignored" },
    ],
  });
  assert.deepEqual(clubs, [
    { id: "t_41iFW3", kind: "clubs", name: "Paris Saint-Germain", subtitle: "Ligue 1", imageUrl: "https://cdn.test/psg.webp" },
    { id: "t_4NZcri", kind: "clubs", name: "Real Madrid", subtitle: "LaLiga", imageUrl: "https://cdn.test/rm.webp" },
  ]);

  const nations = normalizeSuggestedNations({
    nations: [
      { id: "t_Fra001", name: "France", confederation: "UEFA", imageUrl: "https://cdn.test/fr.webp" },
      { teamId: "t_Esp001", team: "Espagne", country: "UEFA", imageUrl: "" },
      { id: "invalid", name: "Nope" },
    ],
  });
  assert.deepEqual(nations, [
    { id: "t_Fra001", kind: "nations", name: "France", subtitle: "UEFA", imageUrl: "https://cdn.test/fr.webp" },
    { id: "t_Esp001", kind: "nations", name: "Espagne", subtitle: "UEFA", imageUrl: "" },
  ]);

  const players = normalizeSuggestedPlayers({
    rows: [
      { playerId: "p_1xKTvn", name: "Ousmane Dembélé", team: "Paris Saint-Germain", imageUrl: "https://cdn.test/od.webp" },
      { id: "p_217YMB", name: "Kylian Mbappé", meta: "Real Madrid", imageUrl: "" },
      { playerId: "t_wrong", name: "Not a player" },
    ],
  });
  assert.deepEqual(players, [
    { id: "p_1xKTvn", kind: "players", name: "Ousmane Dembélé", subtitle: "Paris Saint-Germain", imageUrl: "https://cdn.test/od.webp" },
    { id: "p_217YMB", kind: "players", name: "Kylian Mbappé", subtitle: "Real Madrid", imageUrl: "" },
  ]);

  const filtered = filterOnboardingItems(players, "dembele");
  assert.deepEqual(filtered.map((p) => p.id), ["p_1xKTvn"]);
  assert.deepEqual(filterOnboardingItems(players, "real").map((p) => p.id), ["p_217YMB"]);
  assert.deepEqual(filterOnboardingItems(players, "").map((p) => p.id), ["p_1xKTvn", "p_217YMB"]);
});
