import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import fs from "node:fs/promises";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { editionHeaderStub } from "./edition-stubs.mjs";
import * as nationalFlags from "../dashboard/frontend/src/services/national-flags.js";
import * as trophies from "../dashboard/frontend/src/services/trophy-art.js";
import * as i18nEngine from "../dashboard/frontend/src/i18n/engine.js";
import { defaultI18nStub } from "./support/render-component.mjs";
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(__dirname, "..");
const localRequire = createRequire(path.join(root, "dashboard/package.json"));
const React = localRequire("react");
const { renderToStaticMarkup } = localRequire("react-dom/server");
const babel = localRequire("next/dist/compiled/babel/core");
const preset = localRequire("next/dist/compiled/babel/preset-react");
const commonjs = localRequire("next/dist/compiled/babel/plugin-transform-modules-commonjs");
const elem = React.createElement;

test("competition page renders a result-derived league table and its limits", async () => {
  const standings = await import("../dashboard/frontend/src/services/competition-standings.js");
  const selector = await import("../dashboard/frontend/src/services/competition-selector.js");
  const sportscore = await import("../dashboard/frontend/src/services/sportscore-standings.js");
  const uefa = await import("../dashboard/frontend/src/services/uefa-standings.js");
  const ordering = await import("../dashboard/frontend/src/services/competition-matches.js");
  const cups = await import("../dashboard/frontend/src/services/cup-catalog.js");
  let requestedId = "l_3FJFUl";
  let requestedEdition = "";
  let forceMatchView = false, forceBracketView = false;
  let forceDirectory = false, hookCount = 0;
  const reactStub = { ...React, useState: (initial) => { const [value, setValue] = React.useState(initial); hookCount++; if (forceDirectory && hookCount === 3) return [true, setValue]; return [forceBracketView && initial === "standings" ? "bracket" : forceMatchView && initial === "standings" ? "matches" : value, setValue]; } };
  let externalTable = null, fixturesPending = false;
  const resourceCalls = [];
  const requestedStandings = [];
  const league = { id: "l_3FJFUl", name: "Ligue 1", country: "FRA", seasons: ["2026/2027", "2025/2026"] };
  const matches = [
    { id: "m_old", status: "finished", date: "2026-08-01", home_team: { id: "c", name: "Reims" }, away_team: { id: "d", name: "Nice" }, score_home: 1, score_away: 0 },
    { id: "m_1", status: "finished", date: "2026-11-01", home_team: { id: "a", name: "Paris" }, away_team: { id: "b", name: "Lille" }, score_home: 2, score_away: 0 },
    { id: "m_future", status: "not_started", date: "2026-11-08", home_team: { id: "a", name: "Paris" }, away_team: { id: "b", name: "Lille" } },
  ];
  const context = { catalog: [league], manifest: { seasons: [{ id: "2026/2027", chunks: [] }] }, season: "2026/2027", focus: "all", client: { id: 1 }, statusKnown: true, configured: false, href: (url) => url };
  const Link = ({ href, children, ...props }) => elem("a", { href, ...props }, children);
  const Card = ({ title, children }) => elem("section", null, elem("h2", null, title), children);
  const UI = { Card, Media: () => null, Pager: () => null, Segments: ({ items, value }) => elem("div", null, items.map(([id, text]) => elem("button", { key: id, "aria-pressed": value === id }, text))), Empty: ({ children }) => elem("div", null, children), AsyncState: ({ resource, children }) => children(resource.value) };
  const stubs = {
    // The « i » beside a value (Hint.jsx) renders its name alone here.
    "./Hint.jsx": { Hint: () => null, Term: ({ children }) => children },
    "../components/Hint.jsx": { Hint: () => null, Term: ({ children }) => children },
    "../services/glossary.js": { explain: () => null },
    "react": reactStub, "next/navigation": { useSearchParams: () => new URLSearchParams({ id: requestedId, edition: requestedEdition }) },
    "next/link": { __esModule: true, default: Link },
    // The server render of a « ← » button (BackLink.jsx): its fixed link and label, or a button.
    "../components/BackLink.jsx": { __esModule: true, default: ({ href, label, prefix = "← ", onFallback, ...props }) => href ? elem("a", { href, ...props }, prefix, label) : elem("button", { type: "button", ...props }, prefix, label) },
    "../components/Icon.jsx": { __esModule: true, default: () => null },
    "../components/CompetitionOptions.jsx": { __esModule: true, default: () => null, useCompetitionOptionGroups: () => [] },
    "../components/SelectPill.jsx": { __esModule: true, default: ({ label, value }) => elem("button", { type: "button", "aria-label": label, "data-value": value }, value) },
    "../components/CompetitionSkeleton.jsx": { __esModule: true, default: ({ label = "Chargement de la compétition…" }) => elem("div", { "data-page-loading": "" }, label) },
    "../components/CupCompetition.jsx": { __esModule: true, default: ({ competition, initialSeason }) => elem("section", { "data-cup-id": competition.id, "data-edition": initialSeason }, competition.name) },
    "../components/NationsCompetition.jsx": { __esModule: true, default: ({ competition }) => elem("section", { "data-nations-id": competition.id }, competition.name) },
    "../components/NativeKnockoutBracket.jsx": { __esModule: true, default: ({ competition }) => elem("section", { "data-native-bracket": competition.id }, "Tableau éliminatoire") },
    "../components/CompetitionHighlights.jsx": { __esModule: true, default: ({ season }) => elem("aside", { "data-highlights-season": season }, "Prochains matchs et derniers résultats") },
    // The league's projection (its own tests are in forecasts.test.mjs): none here, so no "Projection" view.
    "../components/SeasonProjection.jsx": { __esModule: true, default: () => elem("div", null, "Projection") },
    "../components/LeagueRoundCards.jsx": { __esModule: true, default: () => elem("div", null, "Joueur de la saison et équipe de la journée") },
    "../components/LeagueRace.jsx": { __esModule: true, default: () => elem("div", null, "Course entière") },
    "../services/league-rounds.js": { useLeagueRounds: () => ({ loading: false, value: null }) },
    "../services/forecasts.js": { useSeasonProjection: () => null, useSeasonProjectionState: () => ({ value: null, settled: true }) },
    // The archived seasons of the five big leagues (league-history.test.mjs covers the view).
    "../services/league-history.js": { ...(await import("../dashboard/frontend/src/services/league-history.js")), useLeagueHistory: () => ({ loading: false, value: null }) },
    "../components/LeagueHistory.jsx": { LeagueHistoryView: () => elem("div", null, "Saison archivée"), LeagueHistoryRail: () => null },
    "../components/Layout.jsx": { __esModule: true, default: ({ children, title, actions }) => elem("main", null, elem("h1", null, title), actions, children) },
    "../hooks/FootballContext.jsx": { get useFootballData() { return this.useFootball; }, get useFootballFilters() { return this.useFootball; }, useFootball: () => context }, "../components/UI.jsx": UI,
    "../components/MatchLink.jsx": { MatchLink: ({ match }) => elem("p", { "data-match": match.id }, match.id) },
    "../components/MatchdaySchedule.jsx": { __esModule: true, default: ({ matches, initialStatus }) => elem("section", { "data-matchday-status": initialStatus }, matches.map((match) => elem("p", { key: match.id, "data-match": match.id }, match.id))) },
    "../services/format.js": { normalizeText: String, seasonLabel: String, number: String, date: String },
    "../services/resources.js": { useResource: (key, loader, enabled = true) => { resourceCalls.push({ key, enabled }); if (key.startsWith("sportscore-standings:") && enabled) loader(); if (fixturesPending && key.startsWith("fixtures:")) return { loading: true }; return { value: key === "supplemental-cup-index" ? { competitions: [{ folder: "ESP_CUP_copa-del-rey", name: "Copa del Rey", country_code: "ESP", season: "2026/2027", tables: { results: { rows: 1 } } }, { folder: "SUI_CUP_swiss-cup", name: "Swiss Cup", country_code: "SUI", season: "2026/2027", tables: { results: { rows: 1 } } }] } : key.startsWith("sportscore-standings:") && enabled && externalTable ? externalTable : { matches, source: "snapshot" } }; }, json: (url) => { requestedStandings.push(url); return Promise.resolve({}); }, download: () => {} },
    "../services/fixture-pages.js": await import("../dashboard/frontend/src/services/fixture-pages.js"),
    "../services/compact-reads.js": await import("../dashboard/frontend/src/services/compact-reads.js"),
    "../services/fixtures.js": await import("../dashboard/frontend/src/services/fixtures.js"),
    "../model.js": { csvString: () => "" },
    "../services/competition-artwork.js": await import("../dashboard/frontend/src/services/competition-artwork.js"),
    "../services/catalog-client.js": await import("../dashboard/frontend/src/services/catalog-client.js"),
    "../components/SeasonSelect.jsx": { __esModule: true, default: ({ label, allLabel, seasons }) => elem("select", { "aria-label": label }, allLabel && elem("option", { value: "all" }, allLabel), seasons.map((value) => elem("option", { key: value, value }, value))) },
    "../../../shared/competition-scope.js": { EUROPE_FOCUS_IDS: new Set(), inEuropeFocus: () => false },
    "../hooks/ResearchContext.jsx": { useResearch: () => null },
    "../services/standings-zones.js": await import("../dashboard/frontend/src/services/standings-zones.js"),
    "../services/competition-standings.js": standings,
    "../services/visitor-country.js": {
      readCachedVisitorCountry: () => ({ country: null, fresh: false }),
      fetchVisitorCountry: async () => null,
      writeCachedVisitorCountry: () => {},
    },
    "../services/competition-selector.js": selector,
    "../services/season-snapshot-fixtures.js": { seasonSnapshotFixtures: async (_f, scoped, c, s) => scoped.fixtures.get(c.id + ":" + s) },
    "../services/cup-catalog.js": cups,
    "../services/sportscore-standings.js": sportscore,
    "../services/uefa-standings.js": uefa,
    "../services/standings-clubs.js": await import("../dashboard/frontend/src/services/standings-clubs.js"),
    "../services/league-fates.js": { useLeagueFates: () => ({ value: null }) },
    "../services/cup-worker-client.js": { cupWorkerSnapshot: async () => ({ tables: [] }) },
    "../services/competition-matches.js": ordering,
    // The account sync (user-preferences.test.mjs): no adapter here, so a no-op.
    "../services/local-preferences.js": { writePreferredCompetition: () => {} },
    "../services/user-preferences.js": { preferencesChanged: () => {} },
    "../services/preference-effects.js": await import("../dashboard/frontend/src/services/preference-effects.js"),
    "../hooks/useFavourites.js": { __esModule: true, default: () => ({ clubs: new Set(), players: new Set(), order: { clubs: [], players: [] } }) },
    // GH #443: the real module; outside a static page it passes the query through.
    "../hooks/useStaticRender.js": await import("../dashboard/frontend/src/hooks/useStaticRender.js"),
    // The brand's name, for the head of a competition chosen in the page.
    "../brand-config.js": await import("../dashboard/frontend/src/brand-config.js"),
  };
  stubs["./UI.jsx"] = UI;
  stubs["./NationalFlag.jsx"] = { __esModule: true, default: () => null };
  stubs["./PhoneFold.jsx"] = { usePhoneFold: () => ({ fold: {}, toggle: {} }), PhoneFoldToggle: () => null };
  stubs["../services/national-flags.js"] = { nationalFlagCode: () => null, nationalTeamLabel: String, sameNationalTeam: () => false };
  stubs["../services/knockout-bracket.js"] = { hasDomesticPlayoffs: () => false, domesticPlayoffBrackets: () => [] };
  // § 82: on the competition page the head carries the page's bar; written out here before the edition.
  stubs["../components/EditionHeader.jsx"] = { ...editionHeaderStub(React), EditionPageProvider: ({ bar, children }) => elem(React.Fragment, null, bar, children) };
  // § 82: the bar's choice of competition, its lists written out (the panel's own behaviour is in the E2E).
  stubs["../components/CompetitionPicker.jsx"] = { CompetitionSwitcher: ({ lists, current }) => elem("nav", { "data-switcher": current?.id }, lists.map((list) => elem("section", { key: list.key, "data-list": list.key }, elem("h2", null, list.label), list.competitions.map((c) => elem("h3", { key: c.id }, c.name))))) };
  stubs["../components/NationalFlag.jsx"] = { __esModule: true, default: () => null };
  stubs["../components/PageFeedback.jsx"] = { __esModule: true, default: () => null };
  stubs["../services/trophy-art.js"] = trophies;
  stubs["../i18n/I18nProvider.jsx"] = defaultI18nStub;
  stubs["../i18n/engine.js"] = i18nEngine;
  const standingsFile = path.join(root, "dashboard/frontend/src/components/CompetitionStandings.jsx");
  const standingsSource = await fs.readFile(standingsFile, "utf8");
  const standingsCode = babel.transformSync(standingsSource, { presets: [[preset, { runtime: "classic" }]], plugins: [commonjs], babelrc: false, configFile: false, filename: standingsFile }).code;
  const standingsModule = { exports: {} };
  vm.runInThisContext("(function(require,module,exports){" + standingsCode + "\n})", { filename: standingsFile })(
    (name) => { if (name.endsWith(".css")) return {}; if (!(name in stubs)) throw Error("Unexpected import " + name); return stubs[name]; },
    standingsModule, standingsModule.exports,
  );
  stubs["../components/CompetitionStandings.jsx"] = { __esModule: true, default: standingsModule.exports.default };
  // The competition's block (CompetitionEdition.jsx, moved out of the page for the match's « Classement » tab, § 63.3),
  // compiled with the same stubs: its own imports are relative to components/.
  const editionFile = path.join(root, "dashboard/frontend/src/components/CompetitionEdition.jsx");
  const editionCode = babel.transformSync(await fs.readFile(editionFile, "utf8"), { presets: [[preset, { runtime: "classic" }]], plugins: [commonjs], babelrc: false, configFile: false, filename: editionFile }).code;
  const editionModule = { exports: {} };
  vm.runInThisContext("(function(require,module,exports){" + editionCode + "\n})", { filename: editionFile })(
    (name) => {
      if (name.endsWith(".css")) return {};
      const key = name in stubs ? name : name.replace(/^\.\//, "../components/");
      if (!(key in stubs)) throw Error("Unexpected import " + name);
      return stubs[key];
    },
    editionModule, editionModule.exports,
  );
  stubs["../components/CompetitionEdition.jsx"] = { __esModule: true, default: editionModule.exports.default };
  const filename = path.join(root, "dashboard/frontend/src/views/CompetitionsPage.jsx");
  const source = await fs.readFile(filename, "utf8");
  const compiled = babel.transformSync(source, { presets: [[preset, { runtime: "classic" }]], plugins: [commonjs], babelrc: false, configFile: false, filename }).code;
  const mod = { exports: {} };
  const run = vm.runInThisContext("(function(require,module,exports){" + compiled + "\n})", { filename });
  run((name) => { if (name.endsWith(".css")) return {}; if (!(name in stubs)) throw Error("Unexpected import " + name); return stubs[name]; }, mod, mod.exports);
  const html = renderToStaticMarkup(elem(mod.exports.default));
  assert.match(html, /Classement calculé à partir des résultats disponibles/);
  // § 82: no row of cards nor « Toutes les compétitions » page; the bar chooses (its lists), Archives beside it.
  assert.match(html, /data-switcher="l_3FJFUl"/);
  assert.doesNotMatch(html, /league-spotlight|Toutes les compétitions/);
  assert.doesNotMatch(html, /Explorer les coupes/);
  assert.doesNotMatch(html, /Retrouvez les sept grandes ligues/);
  assert.match(html, /<a[^>]*href="\/archives\/"[^>]*><span>Archives<\/span><\/a>/);
  assert.doesNotMatch(html, /Archives de buts/);
  assert.ok(html.indexOf("data-switcher") < html.indexOf(">Archives</span></a>"));
  assert.match(html, /France/);
  assert.match(html, /Paris/);
  assert.match(html, /Lille/);
  assert.match(html, /sanctions/);
  assert.match(html, /<table/);
  assert.match(html, /data-highlights-season="2026\/2027"/);

  externalTable = { tables: [
    { name: "Groupe A", rows: [{ name: "Paris", position: 1, points: 3, played: 1, wins: 1, draws: 0, losses: 0, goalsFor: 2, goalsAgainst: 0, difference: 2 }] },
    { name: "Groupe B", rows: [{ name: "Lille", position: 1, points: 3, played: 1, wins: 1, draws: 0, losses: 0, goalsFor: 1, goalsAgainst: 0, difference: 1 }] },
  ] };
  const sourced = renderToStaticMarkup(elem(mod.exports.default));
  assert.match(sourced, /Groupe A/);
  assert.match(sourced, /Groupe B/);
  assert.doesNotMatch(sourced, /Les classements SportScore et les matchs PitchAPI/);
  fixturesPending = true;
  const parallel = renderToStaticMarkup(elem(mod.exports.default));
  assert.match(parallel, /Groupe A/, "standings render before the full calendar finishes");
  context.manifest.capabilities = { fixturePaginationOrder: true };
  resourceCalls.length = 0;
  const bounded = renderToStaticMarkup(elem(mod.exports.default));
  assert.match(bounded, /Groupe A/);
  assert.equal(resourceCalls.find(({ key }) => key.startsWith("fixtures:")).enabled, false, "published standings do not need a season-wide fixture drain");
  assert.equal(resourceCalls.find(({ key }) => key.startsWith("competition-preview:")).enabled, true);
  delete context.manifest.capabilities;
  fixturesPending = false;
  context.season = "2025/2026";
  // A past league season: the table the API serves, here the one the base computed from
  // the results. The page says so, and reads the fixtures' preview, not the calendar.
  const official = externalTable;
  externalTable = { source: "Vega", tables: [{ name: "Ligue 1", rows: [
    { id: "t_paris1", name: "Paris", position: 1, points: 3, played: 1, wins: 1, draws: 0, losses: 0, goalsFor: 2, goalsAgainst: 0, difference: 2 },
    { id: "t_lille1", name: "Lille", position: 2, points: 0, played: 1, wins: 0, draws: 0, losses: 1, goalsFor: 0, goalsAgainst: 2, difference: -2 },
  ] }] };
  context.manifest.capabilities = { fixturePaginationOrder: true };
  resourceCalls.length = 0;
  const historic = renderToStaticMarkup(elem(mod.exports.default));
  assert.doesNotMatch(historic, /Groupe A/);
  assert.match(historic, /Classement calculé à partir des résultats disponibles/);
  assert.match(historic, /1 matchs pris en compte/);
  assert.ok(requestedStandings.includes("/api/standings?competition=l_3FJFUl&season=2025%2F2026"));
  assert.equal(resourceCalls.find(({ key }) => key.startsWith("fixtures:")).enabled, false, "a served table does not need the season's calendar");
  assert.equal(resourceCalls.find(({ key }) => key.startsWith("competition-preview:")).enabled, true);
  delete context.manifest.capabilities;
  // No table served for that season: the one computed from the fixtures, as before.
  externalTable = null;
  const computed = renderToStaticMarkup(elem(mod.exports.default));
  assert.doesNotMatch(computed, /Groupe A/);
  assert.match(computed, /Classement calculé à partir des résultats disponibles/);
  assert.match(computed, /dernier match le/);
  externalTable = official;

  context.catalog = [{ id: "l_0bfbkO", name: "Champions League", country: "INT", seasons: ["2026/2027", "2025/2026"] }];
  requestedId = "l_0bfbkO";
  const historicChampions = renderToStaticMarkup(elem(mod.exports.default));
  assert.match(historicChampions, /Groupe A/);
  assert.ok(requestedStandings.includes("/api/standings?competition=l_0bfbkO&season=2025%2F2026"));
  context.catalog = [league];

  requestedId = "openligadb:nations-league";
  const nations = renderToStaticMarkup(elem(mod.exports.default));
  assert.match(nations, /data-nations-id="openligadb:nations-league"/);
  requestedId = "open-cup:euro";
  requestedEdition = "2024";
  context.focus = "europe";
  const euro = renderToStaticMarkup(elem(mod.exports.default));
  assert.match(euro, /data-cup-id="open-cup:euro"/);
  assert.match(euro, /data-edition="2024"/);
  requestedEdition = "";
  requestedId = "open-matchday:ESP_CUP_copa-del-rey";
  context.focus = "all";
  const spanishCup = renderToStaticMarkup(elem(mod.exports.default));
  assert.match(spanishCup, /data-cup-id="open-matchday:ESP_CUP_copa-del-rey"/);
  requestedId = "l_1XLtP0";
  forceBracketView = true;
  const worldBracket = renderToStaticMarkup(elem(mod.exports.default));
  assert.match(worldBracket, /data-native-bracket="l_1XLtP0"/);
  assert.match(worldBracket, /Tableau éliminatoire/);
  forceBracketView = false;
  requestedId = "l_3FJFUl";

  forceMatchView = true;
  context.season = "2026/2027";
  const resultView = renderToStaticMarkup(elem(mod.exports.default));
  assert.match(resultView, /data-matchday-status="finished"/);
  assert.match(resultView, /data-match="m_1"/);
  assert.match(resultView, /data-match="m_old"/);
  assert.match(resultView, /data-match="m_future"/);
  assert.doesNotMatch(resultView, /data-highlights-season/);

  context.catalog = [
    { id: "championship", name: "Championship", country: "ENG", seasons: [] },
    { id: "australia", name: "A-League", country: "AUS", seasons: [] },
    { id: "england", name: "Premier League", country: "ENG", seasons: [] },
    { id: "champions", name: "Champions League", country: "INT", seasons: [] },
    { id: "germany", name: "Bundesliga", country: "GER", seasons: [] },
    { id: "turkey2", name: "1. Lig", country: "INT", seasons: [] },
  ];
  context.manifest.seasons[0].chunks = [{ leagueId: "turkey2", competitions: [{ id: "turkey2", country: "TUR", seasons: [] }] }];
  forceMatchView = false;
  // The former « Toutes les compétitions » page is the bar's « Toutes » list: every competition, in the site's order
  // (its grouping by country is competitionGroups, competition-directory.test.mjs).
  requestedId = "england";
  const directory = renderToStaticMarkup(elem(mod.exports.default));
  const all = directory.slice(directory.indexOf('data-list="all"'));
  for (const name of ["Premier League", "Championship", "A-League", "Champions League", "Bundesliga", "1. Lig"]) assert.match(all, new RegExp(">" + name + "</h3>"));
  assert.doesNotMatch(directory, /<h1>Toutes les compétitions<\/h1>/);
  assert.doesNotMatch(directory, /Autres ligues et coupes/);

  // Codex on #262: an unknown competition keeps the bar, to choose another one (« Toutes » as before).
  requestedId = "l_unknown";
  const unknown = renderToStaticMarkup(elem(mod.exports.default));
  assert.match(unknown, /Compétition inconnue ou indisponible/);
  assert.match(unknown, /class="home-settings edition-bar competition-fallback-bar"><nav/);
  assert.match(unknown, /data-list="all"/);
  assert.match(unknown, /<span>Archives<\/span><\/a>/);


});
