import test from "node:test";
import assert from "node:assert/strict";
import {
  FANTASY_BY_ID,
  FANTASY_PROVIDERS,
  cleanFantasyLinks,
  orderedSecondaryFantasyProviders,
  parseFantasyInput,
} from "../dashboard/frontend/src/services/fantasy-leagues.js";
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
