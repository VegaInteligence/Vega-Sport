// Cross-package parity test (MC-04): verifies that the frontend user-preferences
// contract (dashboard/frontend/src/services/user-preferences.js) and the backend
// Account API validator (backend/account/src/contract.mjs) share the exact same
// CONTRACT_VERSION, round-trip defaults/themes/max-bound payloads, and reject
// malformed documents identically.
import test from "node:test";
import assert from "node:assert/strict";
import {
  CONTRACT_VERSION as SITE_CONTRACT_VERSION,
  LIMITS,
  fromContract,
  toContract,
  validateContract,
} from "../dashboard/frontend/src/services/user-preferences.js";
import {
  EMPTY_RESEARCH,
  cleanResearch,
} from "../dashboard/frontend/src/services/research-storage.js";
import {
  CONTRACT_VERSION as ACCOUNT_CONTRACT_VERSION,
  ContractError,
  MAX_DOCUMENT_BYTES,
  checkContract,
} from "../backend/account/src/contract.mjs";

const entry = (kind, id, extra = {}) => ({
  kind,
  id,
  name: id,
  season: "",
  imageUrl: "",
  ...(kind === "players"
    ? {
        scope: {
          league: "all",
          focus: "all",
          role: "all",
          venue: "all",
          result: "all",
          from: "",
          to: "",
        },
      }
    : {}),
  ...extra,
});

test("MC-04a: frontend and backend Account API share identical CONTRACT_VERSION", () => {
  assert.equal(SITE_CONTRACT_VERSION, 1);
  assert.equal(ACCOUNT_CONTRACT_VERSION, SITE_CONTRACT_VERSION);
});

test("MC-04b: default, populated, and 'system' theme contracts pass checkContract and round-trip losslessly", () => {
  for (const theme of ["light", "dark", "system", null]) {
    const doc = toContract({
      preferences: {},
      research: EMPTY_RESEARCH,
      theme,
      language: "fr",
      competition: null,
    });
    const serialized = checkContract(doc);
    assert.equal(typeof serialized, "string");
    assert.ok(Buffer.byteLength(serialized, "utf8") <= MAX_DOCUMENT_BYTES);
    const parsed = JSON.parse(serialized);
    assert.deepEqual(validateContract(parsed), doc);
    assert.equal(fromContract(parsed).theme, theme);
  }

  const populated = toContract({
    preferences: {
      focus: "all",
      defaultSeason: "2026/2027",
      favoriteLeagueIds: ["l_3FJFUl", "l_4WFCIZ"],
      onboardingComplete: true,
      homeCountry: "none",
      homePriority: "location",
    },
    research: cleanResearch({
      version: 1,
      activeList: "scouting",
      lists: [
        {
          id: "main",
          name: "Ma sélection",
          entries: [
            entry("clubs", "t_aaaaa1"),
            entry("players", "p_aaaab1", { replaces: true, season: "2026/2027" }),
          ],
        },
        {
          id: "scouting",
          name: "Pistes ⭐",
          entries: [entry("nations", "t_bbbbb1"), entry("matches", "m_ccccc1")],
        },
      ],
      views: [{ id: "v1", name: "Ailiers", query: "pos=F&minutes=900" }],
      templates: [
        {
          id: "t1",
          name: "Mon indice",
          groups: ["F"],
          minMinutes: 600,
          weights: [{ key: "xg", direction: "max", weight: 2 }],
        },
      ],
      comparison: [entry("players", "p_aaaab1", { season: "2026/2027" })],
      settings: { columns: ["matches", "xg"] },
    }),
    theme: "system",
    language: "en",
    competition: "l_3FJFUl",
  });

  const serialized = checkContract(populated);
  const roundTripped = validateContract(JSON.parse(serialized));
  assert.deepEqual(roundTripped, populated);
  assert.equal(roundTripped.theme, "system");
  assert.equal(roundTripped.country, "none");
  assert.equal(roundTripped.homePriority, "location");
});

test("MC-04c: maximum-bound site contract stays accepted by backend checkContract within MAX_DOCUMENT_BYTES", () => {
  const many = (n, fn) => Array.from({ length: n }, (_, i) => fn(i));
  const maxDoc = validateContract({
    v: SITE_CONTRACT_VERSION,
    focus: "all",
    theme: "system",
    leagues: many(LIMITS.leagues, (i) => `l_x${i}`),
    lists: many(LIMITS.lists, (i) => ({
      id: `list_${i}`,
      name: `List ${i}`,
      entries: i === 0 ? many(LIMITS.entries, (j) => entry("clubs", `t_c${j}`)) : [],
    })),
    views: many(LIMITS.views, (i) => ({ id: `v_${i}`, name: `View ${i}`, query: "pos=F" })),
    templates: many(LIMITS.templates, (i) => ({
      id: `t_${i}`,
      name: `Template ${i}`,
      groups: ["F"],
      minMinutes: 300,
      weights: [{ key: "xg", direction: "max", weight: 1 }],
    })),
    comparison: many(LIMITS.comparison, (i) => entry("players", `p_p${i}`, { season: "2026/2027" })),
  });

  assert.equal(maxDoc.leagues.length, LIMITS.leagues);
  assert.equal(maxDoc.lists.length, LIMITS.lists);
  assert.equal(maxDoc.lists[0].entries.length, LIMITS.entries);
  const text = checkContract(maxDoc);
  assert.ok(Buffer.byteLength(text, "utf8") <= MAX_DOCUMENT_BYTES);
  assert.deepEqual(validateContract(JSON.parse(text)), maxDoc);
});

test("MC-04d: invalid versions, non-objects, NUL bytes, and lone surrogates are rejected", () => {
  for (const badVersion of [0, 2, "1", null, undefined]) {
    const payload = { ...toContract(), v: badVersion };
    assert.throws(() => validateContract(payload), /version/i);
    assert.throws(
      () => checkContract(payload),
      (err) => err instanceof ContractError && err.code === "CONTRACT_VERSION",
    );
  }

  for (const nonObject of [null, "text", 123, [], true]) {
    assert.throws(() => validateContract(nonObject));
    assert.throws(
      () => checkContract(nonObject),
      (err) => err instanceof ContractError && err.code === "CONTRACT_INVALID",
    );
  }

  // PostgreSQL jsonb rejects NUL (\u0000) and lone surrogates (\ud800..\udfff).
  const withNul = { ...toContract(), lists: [{ id: "main", name: "Bad\u0000Name", entries: [] }] };
  assert.throws(
    () => checkContract(withNul),
    (err) => err instanceof ContractError && err.code === "CONTRACT_INVALID",
  );
  const withSurrogate = {
    ...toContract(),
    lists: [{ id: "main", name: "Bad\ud800Name", entries: [] }],
  };
  assert.throws(
    () => checkContract(withSurrogate),
    (err) => err instanceof ContractError && err.code === "CONTRACT_INVALID",
  );

  // Valid astral Unicode (surrogate pair) and literal backslash-u text are accepted.
  const validUnicode = {
    ...toContract(),
    lists: [{ id: "main", name: "Équipe ⚽ \\u0000", entries: [] }],
  };
  assert.ok(checkContract(validUnicode));
});
