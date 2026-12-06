// The standings tab of a match page: the table is the one the API serves for the match's
// season, read in one request; the season's fixtures are only loaded when there is none.
import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import fs from "node:fs/promises";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { defaultI18nStub, resolveI18nStub } from "./support/render-component.mjs";
import * as i18nEngine from "../dashboard/frontend/src/i18n/engine.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(path.join(root, "dashboard/package.json"));
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");
const babel = require("next/dist/compiled/babel/core");
const preset = require("next/dist/compiled/babel/preset-react");
const commonjs = require("next/dist/compiled/babel/plugin-transform-modules-commonjs");
const e = React.createElement;

async function load(file, stubs) {
  const filename = path.join(root, file);
  const code = babel.transformSync(await fs.readFile(filename, "utf8"), {
    presets: [[preset, { runtime: "classic" }]],
    plugins: [commonjs],
    babelrc: false,
    configFile: false,
    filename,
  }).code;
  const mod = { exports: {} };
  vm.runInThisContext("(function(require,module,exports){" + code + "\n})", { filename })(
    (name) => {
      if (name in stubs) return stubs[name];
      const i18n = resolveI18nStub(name);
      if (i18n) return i18n;
      throw new Error("Unexpected import " + name);
    },
    mod,
    mod.exports,
  );
  return mod.exports;
}

const football = () => ({
  season: "2026/2027",
  statusKnown: true,
  catalog: [],
  data: { competitions: [] },
  manifest: { seasons: [{ id: "2025/2026", chunks: [] }, { id: "2026/2027", chunks: [] }], publicationVersion: "42" },
  client: { fixtures: new Map(), catalog: [] },
  href: (url, params) => url + "?" + new URLSearchParams(Object.entries(params).filter(([, value]) => value !== "")),
});

/** CompetitionStandings with its real services; reads are recorded, never sent. */
async function standings(table, reads, source = "SportScore") {
  const stubs = {
    // The « i » beside a value (Hint.jsx) renders its name alone here.
    "./Hint.jsx": { Hint: () => null, Term: ({ children }) => children },
    "../components/Hint.jsx": { Hint: () => null, Term: ({ children }) => children },
    "../services/glossary.js": { explain: () => null },
    react: React,
    "next/link": { __esModule: true, default: ({ href, children, ...props }) => e("a", { href, ...props }, children) },
    "../hooks/FootballContext.jsx": { get useFootballData() { return this.useFootball; }, get useFootballFilters() { return this.useFootball; }, useFootball: football },
    "./UI.jsx": { Empty: ({ children }) => e("div", { "data-empty": "" }, children), Media: () => null, Skeleton: ({ label }) => e("div", { role: "status" }, label) },
    "./NationalFlag.jsx": { __esModule: true, default: () => null },
    "./PhoneFold.jsx": { usePhoneFold: () => ({ fold: {}, toggle: {} }), PhoneFoldToggle: () => null },
    "../services/national-flags.js": { nationalFlagCode: () => null },
    "../services/format.js": { normalizeText: (value) => String(value).toLowerCase(), number: String, date: String, seasonLabel: String },
    "../services/resources.js": {
      useResource: (key, loader, enabled = true) => {
        if (!key.startsWith("sportscore-")) return {};
        reads.push({ key, enabled });
        if (!enabled) return { loading: true };
        loader();
        return table ? { value: { source, tables: [table] } } : { value: { source, tables: [] } };
      },
      json: (url) => reads.push({ url }),
    },
    "../services/sportscore-standings.js": await import("../dashboard/frontend/src/services/sportscore-standings.js"),
    "../services/uefa-standings.js": await import("../dashboard/frontend/src/services/uefa-standings.js"),
    "../services/standings-clubs.js": await import("../dashboard/frontend/src/services/standings-clubs.js"),
    "../services/league-fates.js": { useLeagueFates: () => ({ value: null }) },
    "../services/cup-worker-client.js": { cupWorkerSnapshot: async (...args) => reads.push({ cup: args }) },
    "../services/cup-catalog.js": { WORLD_CUP_ID: "l_1XLtP0" },
    "../services/catalog-client.js": { associationRanking: async () => [] },
    "../services/competition-selector.js": { FEATURED_EUROPE_IDS: ["l_0bfbkO"], competitionCountry: () => "", isTopFlight: () => false },
    "../data-url.js": { dataUrl: (value) => value },
    "../hooks/ResearchContext.jsx": { useResearch: () => null },
    "../services/standings-zones.js": await import("../dashboard/frontend/src/services/standings-zones.js"),
    "../services/competition-standings.js": await import("../dashboard/frontend/src/services/competition-standings.js"),
    "../i18n/I18nProvider.jsx": defaultI18nStub,
    "../i18n/engine.js": i18nEngine,
  };
  return (await load("dashboard/frontend/src/components/CompetitionStandings.jsx", stubs)).default;
}

const ROWS = [
  { id: "t_aaaaaa", name: "Alpha", imageUrl: null, position: 1, points: 89, played: 34, wins: 28, draws: 5, losses: 1, goalsFor: 122, goalsAgainst: 36, difference: 86 },
  { id: "t_bbbbbb", name: "Bravo", imageUrl: null, position: 2, points: 73, played: 34, wins: 22, draws: 7, losses: 5, goalsFor: 70, goalsAgainst: 34, difference: 36 },
];
const BUNDESLIGA = { id: "l_1Isor4", name: "Bundesliga", seasons: ["2026/2027", "2025/2026"] };

test("a past season's table is read from the API, and its rows link to their club without any fixture", async () => {
  const reads = [];
  const Standings = await standings({ name: "Bundesliga", rows: ROWS }, reads, "Vega");
  const html = renderToStaticMarkup(
    e(Standings, { competition: BUNDESLIGA, season: "2025/2026", matches: [], served: true, highlightTeams: [{ id: "t_bbbbbb", name: "Bravo" }] }),
  );
  assert.deepEqual(reads.filter((r) => r.url).map((r) => r.url), ["/api/standings?competition=l_1Isor4&season=2025%2F2026"]);
  assert.equal(reads.find((r) => r.key).enabled, true);
  assert.match(html, /<a[^>]*id=t_aaaaaa[^>]*>[^<]*<span>Alpha<\/span><\/a>/);
  assert.match(html, /<tr[^>]*data-match-team="true"[^>]*>(?:(?!<\/tr>).)*Bravo/s);
  assert.doesNotMatch(html, /<tr[^>]*data-match-team="true"[^>]*>(?:(?!<\/tr>).)*Alpha/s);
  assert.match(html, />89</);
  // The base computed it from the results: the page says so, and does not repeat the league's name.
  assert.match(html, /34 matchs pris en compte/);
  assert.match(html, /Classement calculé à partir des résultats disponibles/);
  assert.doesNotMatch(html, /<h3>/);
});

test("a result-derived table is kept to plain league formats; an official one is shown as it is", async () => {
  const split = { id: "l_split1", name: "Split League", seasons: ["2026/2027", "2025/2026"] };
  const uneven = [{ ...ROWS[0], played: 38 }, { ...ROWS[1], played: 38 }, { id: "t_cccccc", name: "Charlie", position: 3, points: 40, played: 38, wins: 10, draws: 10, losses: 18, goalsFor: 40, goalsAgainst: 60, difference: -20 }];
  const reads = [];
  // Three clubs, 38 matches each: not a double round-robin, and not a league known to be plain.
  let Standings = await standings({ name: "Split League", rows: uneven }, reads, "Vega");
  let html = renderToStaticMarkup(e(Standings, { competition: split, season: "2025/2026", matches: [], served: true, fixturesLoading: true }));
  assert.doesNotMatch(html, /standings-table/);
  assert.match(html, /Chargement du classement/);
  // The same league, a finished double round-robin (three clubs, four matches each): shown.
  const even = uneven.map((row) => ({ ...row, played: 4 }));
  Standings = await standings({ name: "Split League", rows: even }, reads, "Vega");
  html = renderToStaticMarkup(e(Standings, { competition: split, season: "2025/2026", matches: [], served: true }));
  assert.match(html, /standings-table/);
  assert.match(html, /6 matchs pris en compte/);
  // An official table is never filtered, and carries no such note.
  Standings = await standings({ name: "", rows: uneven }, reads, "SportScore");
  html = renderToStaticMarkup(e(Standings, { competition: split, season: "2025/2026", matches: [], served: true }));
  assert.match(html, /standings-table/);
  assert.doesNotMatch(html, /matchs pris en compte/);
});

test("the current season keeps its read without a season; a cup is not read this way", async () => {
  const reads = [];
  const Standings = await standings({ name: null, rows: ROWS }, reads);
  renderToStaticMarkup(e(Standings, { competition: BUNDESLIGA, season: "2026/2027", matches: [], served: true }));
  assert.deepEqual(reads.filter((r) => r.url).map((r) => r.url), ["/api/standings?competition=l_1Isor4"]);
  reads.length = 0;
  // A European cup of a past season: not the served league table.
  renderToStaticMarkup(
    e(Standings, { competition: { id: "l_0bfbkO", name: "Champions League", seasons: ["2026/2027", "2019/2020"] }, season: "2019/2020", matches: [], served: true }),
  );
  assert.equal(reads.some((r) => r.url), false);
});

test("without the option nothing changes: a past league season is not read from the API", async () => {
  const reads = [];
  const Standings = await standings({ name: null, rows: ROWS }, reads);
  renderToStaticMarkup(e(Standings, { competition: BUNDESLIGA, season: "2025/2026", matches: [] }));
  assert.equal(reads.find((r) => r.key).enabled, false);
  assert.equal(reads.some((r) => r.url), false);
});

test("a match page asks for the served table and does not load the season's fixtures first", async () => {
  const resources = [];
  let props;
  const MatchStandings = (
    await load("dashboard/frontend/src/components/MatchStandings.jsx", {
      react: React,
      "../hooks/FootballContext.jsx": { get useFootballData() { return this.useFootball; }, get useFootballFilters() { return this.useFootball; }, useFootball: football },
      "../services/resources.js": {
        useResource: (key, loader, enabled = true) => {
          resources.push({ key, enabled });
          return { loading: true };
        },
      },
      "../services/match-resources.js": {
        matchReadSource: () => "native",
        matchResourceKey: (_manifest, kind, subject, ...rest) => [kind, subject.id, ...rest].join(":"),
        validateMatchPublication: () => {},
      },
      "../services/season-snapshot-fixtures.js": { seasonSnapshotFixtures: async () => undefined },
      "../services/format.js": { seasonLabel: String },
      "../services/competition-selector.js": { competitionLabel: (c) => c.name },
      "./CompetitionStandings.jsx": {
        __esModule: true,
        default: (received) => {
          props = received;
          return e("div", { "data-standings": "" });
        },
      },
      "./UI.jsx": { Card: ({ children }) => e("section", null, children), Empty: ({ children }) => e("div", null, children), Skeleton: ({ label }) => e("div", { role: "status" }, label) },
    })
  ).default;
  const html = renderToStaticMarkup(
    e(MatchStandings, {
      match: { id: "m_000001", leagueId: "l_1Isor4", league: "Bundesliga", season: "2025/2026", home: { id: "t_aaaaaa", name: "Alpha" }, away: { id: "t_bbbbbb", name: "Bravo" } },
    }),
  );
  assert.match(html, /data-standings/);
  assert.equal(resources.length, 1);
  assert.equal(resources[0].enabled, false, "the fixtures wait until the table asks for them");
  assert.equal(props.served, true);
  assert.equal(typeof props.onNeedFixtures, "function");
  assert.equal(props.fixturesLoading, false);
  assert.deepEqual(props.matches, []);
  assert.deepEqual(props.highlightTeams.map((t) => t.id), ["t_aaaaaa", "t_bbbbbb"]);
});

test("R27 a European league phase computed from the results is shown (§ 65)", async () => {
  const ucl = { id: "l_0bfbkO", name: "Champions League", seasons: ["2026/2027", "2025/2026", "2023/2024"] };
  // 36 clubs after a match night: some have played five matches, the others four.
  const phase = Array.from({ length: 36 }, (_, i) => ({
    id: "t_" + String(i).padStart(6, "0"), name: i === 5 ? "Arsenal" : i === 7 ? "Borussia Dortmund" : "Club " + i,
    imageUrl: null, position: i + 1, points: 36 - i, played: i % 2 ? 4 : 5, wins: 3, draws: 1, losses: 1,
    goalsFor: 10, goalsAgainst: 5, difference: 5,
  }));
  const teams = [{ id: "t_000005", name: "Arsenal" }, { id: "t_000007", name: "Borussia Dortmund" }];
  const reads = [];
  let Standings = await standings({ name: "Champions League", rows: phase }, reads, "Vega");
  let html = renderToStaticMarkup(e(Standings, { competition: ucl, season: "2026/2027", matches: [], served: true, highlightTeams: teams }));
  assert.match(html, /standings-table/);
  assert.match(html, /matchs pris en compte/);
  assert.match(html, /<tr[^>]*data-match-team="true"[^>]*>(?:(?!<\/tr>).)*Arsenal/s);
  assert.match(html, /<tr[^>]*data-match-team="true"[^>]*>(?:(?!<\/tr>).)*Borussia Dortmund/s);
  assert.doesNotMatch(html, /indisponible/);
  // A club with nine matches: not a league phase.
  Standings = await standings({ name: "Champions League", rows: phase.map((row, i) => (i ? row : { ...row, played: 9 })) }, reads, "Vega");
  html = renderToStaticMarkup(e(Standings, { competition: ucl, season: "2026/2027", matches: [], served: true }));
  assert.doesNotMatch(html, /standings-table/);
  // A season of groups (before 2024/2025): a table computed from the results is not UEFA's.
  Standings = await standings({ name: "Champions League", rows: phase }, reads, "Vega");
  html = renderToStaticMarkup(e(Standings, { competition: ucl, season: "2023/2024", matches: [], served: true }));
  assert.doesNotMatch(html, /standings-table/);
});
