// GH #376 / VI-198 (docs/audits/2026-12-04/cup-match-details-failure-modes.md, CMD-08).
// Written BEFORE frontend wiring changes (AGENTS.md):
// - resultsAsOpenCup & normalizeSupplementalCup preserve RDS match `id` when present, omit when absent.
// - combineCupLegs attaches `id` to each individual leg and clears parent card `id: null` (zero nested <a>).
// - CupCompetition & NationsCompetition link `/^m_/` RDS IDs to `/matchs/?id=...` while keeping
//   `world-cup-history` Fjelstul archive keys on `/matchs/?cdm=...` and uncollected matches as plain `<div>`.
import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import fs from "node:fs/promises";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import {
  normalizeOpenCup,
  normalizeSupplementalCup,
  resultsAsOpenCup,
  cupMatchHref,
} from "../dashboard/frontend/src/services/cup-matches.js";
import { combineCupLegs } from "../dashboard/frontend/src/services/knockout-bracket.js";
import { withWorldCupKeys } from "../dashboard/frontend/src/services/worldcup-matches.js";
import { editionHeaderStub } from "./edition-stubs.mjs";
import * as nationalFlags from "../dashboard/frontend/src/services/national-flags.js";
import * as trophies from "../dashboard/frontend/src/services/trophy-art.js";
import { resolveI18nStub } from "./support/render-component.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(path.join(root, "dashboard/package.json"));
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");
const babel = require("next/dist/compiled/babel/core");
const preset = require("next/dist/compiled/babel/preset-react");
const commonjs = require("next/dist/compiled/babel/plugin-transform-modules-commonjs");
const elem = React.createElement;

test("CMD-08a: resultsAsOpenCup and normalizeSupplementalCup preserve RDS id only when present", () => {
  const results = normalizeOpenCup(
    resultsAsOpenCup([
      { id: "m_v0751234", date: "2026-01-18", home: "Morocco", away: "Senegal", score: [3, 0], status: "finished" },
      { date: "2024-01-14", home: "Nigeria", away: "Equatorial Guinea", score: [1, 1], status: "finished" },
    ]),
  );
  assert.equal(results[0].id, "m_v0751234");
  assert.equal("id" in results[1], false);

  const supp = normalizeSupplementalCup(
    [
      { id: "m_v0880001", date: "2026-10-28", home: "Arsenal", away: "Bolton", ft_home: "5", ft_away: "1", gw: "3" },
      { date: "2026-09-10", home: "Barnet", away: "York", ft_home: "1", ft_away: "0", gw: "1" },
    ],
    [
      { id: "m_v0880002", date: "2026-12-20", home: "Chelsea", away: "Fulham", gw: "4" },
      { date: "2026-12-21", home: "Oldham", away: "Rochdale", gw: "4" },
    ],
  );
  assert.equal(supp.find((m) => m.home === "Arsenal").id, "m_v0880001");
  assert.equal("id" in supp.find((m) => m.home === "Barnet"), false);
  assert.equal(supp.find((m) => m.home === "Chelsea").id, "m_v0880002");
  assert.equal("id" in supp.find((m) => m.home === "Oldham"), false);
});

test("CMD-08b: combineCupLegs puts id on each leg and sets parent id to null (zero nested anchors)", () => {
  const raw = normalizeOpenCup([
    { id: "m_v0900001", date: "2025-04-08", team1: "Flamengo", team2: "Palmeiras", round: "Semi-finals", score: { ft: [2, 1] } },
    { id: "m_v0900002", date: "2025-04-15", team1: "Palmeiras", team2: "Flamengo", round: "Semi-finals", score: { ft: [1, 1] } },
  ]);
  const combined = combineCupLegs(raw);
  assert.equal(combined.length, 1);
  assert.equal(combined[0].id, null, "combined tie card must have id=null so MatchCard renders <div> around leg <Link>s");
  assert.deepEqual(
    combined[0].legs.map((l) => l.id),
    ["m_v0900001", "m_v0900002"],
  );
});

test("CMD-08c: cupMatchHref routes m_ IDs to /matchs/?id=... and preserves cdm archive keys", () => {
  const href = (page, params) => page + "?" + new URLSearchParams(params);
  assert.equal(cupMatchHref(href, "m_v0751234", { archivedWorldCup: false }), "/matchs/?id=m_v0751234");
  assert.equal(cupMatchHref(href, "m_3uGyGd", { archivedWorldCup: true }), "/matchs/?id=m_3uGyGd");
  assert.equal(cupMatchHref(href, "M-1998-64", { archivedWorldCup: true }), "/matchs/?cdm=M-1998-64");
  assert.equal(cupMatchHref(href, "M-1998-64", { archivedWorldCup: false }), null);
  assert.equal(cupMatchHref(href, "", { archivedWorldCup: false }), null);
  assert.equal(cupMatchHref(null, "m_v0751234", { archivedWorldCup: false }), null);

  // withWorldCupKeys must not clobber an existing m_ RDS ID
  const existing = [{ key: "open:0", id: "m_3uGyGd", date: "2022-12-18", home: "Argentina", away: "France", roundName: "Final", status: "finished" }];
  const merged = withWorldCupKeys(existing, [{ key: "M-2022-64", date: "2022-12-18", home: "Argentina", away: "France" }]);
  assert.equal(merged[0].id, "m_3uGyGd");
});

test("CMD-08d: CupCompetition renders collected cup matches as <a href='/matchs/?id=...'> and uncollected as <div>", async () => {
  const cupMatches = await import("../dashboard/frontend/src/services/cup-matches.js");
  const bracket = await import("../dashboard/frontend/src/services/knockout-bracket.js");
  const archives = await import("../dashboard/frontend/src/services/cup-archives.js");
  const rows = cupMatches.normalizeOpenCup([
    { id: "m_v0751234", date: "2024-07-14", team1: "Spain", team2: "England", round: "Final", score: { ft: [2, 1] } },
    { date: "2024-06-14", team1: "Germany", team2: "Scotland", round: "Matchday 1", score: { ft: [5, 1] } },
  ]);
  const Card = ({ title, children }) => elem("section", null, elem("h2", null, title), children);
  const stubs = {
    react: React,
    "./Icon.jsx": { __esModule: true, default: () => null },
    "./UI.jsx": { Card, Media: () => null, Pager: () => null, Segments: () => null, AsyncState: ({ resource, children }) => children(resource.value), Empty: ({ children }) => elem("p", null, children), Skeleton: () => null },
    "./KnockoutBracket.jsx": { __esModule: true, default: () => null },
    "./NationalFlag.jsx": { __esModule: true, default: () => null },
    "./EditionHeader.jsx": editionHeaderStub(React),
    "next/link": { __esModule: true, default: ({ children, href, prefetch, ...rest }) => React.createElement("a", { href, ...rest }, children) },
    "../hooks/FootballContext.jsx": { get useFootballData() { return this.useFootball; }, get useFootballFilters() { return this.useFootball; }, useFootball: () => ({ href: (page, params = {}) => page + "?" + new URLSearchParams(params) }) },
    "../services/worldcup-matches.js": { useWorldCupIndex: () => ({}), withWorldCupKeys: (matches) => matches },
    "../services/national-flags.js": nationalFlags,
    "../services/trophy-art.js": trophies,
    "../services/format.js": { date: String, seasonLabel: (v) => v },
    "../services/fixtures.js": { parisDay: () => "2026-12-04" },
    "../services/resources.js": { useResource: () => ({ value: { matches: rows } }), json: () => {} },
    "../services/competition-artwork.js": await import("../dashboard/frontend/src/services/competition-artwork.js"),
    "../services/catalog-client.js": { cupTable: async () => [], cupEditionTable: async () => null },
    "../services/competition-selector.js": { competitionCountryLabel: () => "UEFA" },
    "../services/cup-matches.js": cupMatches,
    "../services/knockout-bracket.js": bracket,
    "../services/cup-archives.js": archives,
    "../services/cup-worker-client.js": { cupWorkerSnapshot: async () => ({ matches: [] }) },
    "./SeasonProjection.jsx": { __esModule: true, default: () => null },
    "../services/cup-projection.js": { useCupProjectionState: () => ({ value: null, settled: true }) },
    "./Hint.jsx": { Term: ({ children }) => children },
    "./MatchForecastBar.jsx": { __esModule: true, default: () => null },
  };
  const filename = path.join(root, "dashboard/frontend/src/components/CupCompetition.jsx");
  const compiled = babel.transformSync(await fs.readFile(filename, "utf8"), { presets: [[preset, { runtime: "classic" }]], plugins: [commonjs], babelrc: false, configFile: false, filename }).code;
  const mod = { exports: {} };
  vm.runInThisContext("(function(require,module,exports){" + compiled + "\n})", { filename })((name) => { if (name in stubs) return stubs[name]; const i18n = resolveI18nStub(name); if (i18n) return i18n; throw Error("Unexpected import " + name); }, mod, mod.exports);
  const html = renderToStaticMarkup(
    elem(mod.exports.default, {
      competition: { id: "open-cup:euro", name: "Euro", country: "UEFA", source: "openfootball", sourceKey: "euro", seasons: ["2024"], defaultSeason: "2024" },
      initialSeason: "2024",
      initialView: "matches",
    }),
  );
  assert.match(html, /<a href="\/matchs\/\?id=m_v0751234" class="match-row cup-match">/);
  assert.match(html, /<div class="match-row cup-match">.*Allemagne|Germany/);
});
