// Strict TDD tests for GH #403 / VI-211 (P0-3 Frontend Pure Logic & Math Bug Fixes).
// Written BEFORE implementation against docs/FAILURE_MODES_GH403_FRONTEND_LOGIC.md.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { compile, defaultI18nStub, resolveI18nStub } from "./support/render-component.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const requireLocal = createRequire(path.join(root, "dashboard/package.json"));
const React = requireLocal("react");
const { renderToStaticMarkup } = requireLocal("react-dom/server");
const babel = requireLocal("next/dist/compiled/babel/core");
const preset = requireLocal("next/dist/compiled/babel/preset-react");
const commonjs = requireLocal("next/dist/compiled/babel/plugin-transform-modules-commonjs");
const h = React.createElement;
const css = new Proxy({}, { get: (_, key) => (key === "__esModule" ? false : key === "default" ? css : String(key)) });

const src = (file) => import(path.join(root, "dashboard/frontend/src", file));

async function loadComponent(relPath, stubs = {}) {
  const filename = path.join(root, "dashboard/frontend/src", relPath);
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
      if (name.endsWith(".css")) return css;
      if (name in stubs) return stubs[name];
      const i18n = resolveI18nStub(name);
      if (i18n) return i18n;
      throw Error(`unexpected import ${name} in ${relPath}`);
    },
    mod,
    mod.exports,
  );
  return mod.exports;
}

/* ------------------------------------------------------------------ FE-1 */
test("FE-1 StyleSpectrum flips left/right endpoint labels on inverted axes (PPDA)", async () => {
  const STYLE_AXES = [
    { key: "ppda", label: "Pressing (PPDA)", low: "Pressing haut et agressif", high: "Bloc qui attend", invert: true },
    { key: "possession", label: "Possession", low: "Jeu sans ballon", high: "Domination du ballon" },
  ];
  const ui = await loadComponent("components/ClubScoutUI.jsx", {
    react: React,
    "next/link": { __esModule: true, default: ({ href, children, ...p }) => h("a", { href, ...p }, children) },
    "./BackLink.jsx": { __esModule: true, default: () => null },
    "./ClubSkeleton.jsx": { __esModule: true, default: () => null },
    "./CompetitionPicker.jsx": { CompetitionPicker: () => null },
    "./Hint.jsx": { Hint: () => null, Term: ({ children }) => children },
    "./Icon.jsx": { __esModule: true, default: () => null },
    "./PhoneFold.jsx": { useCardFold: () => ({ section: {}, head: {}, part: "", button: null, wrap: (c) => c }) },
    "./PlayerScoutCharts.jsx": { PercentileBar: () => null, toneVar: () => "" },
    "./RankingDialog.jsx": { RankingTrigger: ({ children }) => children },
    "./UI.jsx": { Skeleton: () => null, Media: () => null },
    "../services/grades.js": await import("../dashboard/frontend/src/services/grades.js"),
    "../hooks/FootballContext.jsx": { get useFootballData() { return this.useFootball; }, get useFootballFilters() { return this.useFootball; }, useFootball: () => ({ href: (u) => u }) },
    "../services/club-scout.js": {
      METRICS: {
        ppda: { label: "PPDA", decimals: 1 },
        possession: { label: "Possession", decimals: 0, unit: "%" },
      },
      SITUATION_LABELS: {},
      STYLE_AXES,
      formatMetric: (_k, v) => String(v),
      rolling: () => [],
    },
    "../services/club-supported.js": await src("services/club-supported.js"),
    "../services/format.js": await src("services/format.js"),
    "../services/glossary.js": { explain: () => "" },
  });
  const ppda = STYLE_AXES[0];
  const possession = STYLE_AXES[1];
  const dossier = {
    self: { id: "t_1", name: "Club 1", values: { ppda: 9.5, possession: 58 } },
    clubs: [
      { id: "t_1", name: "Club 1", values: { ppda: 9.5, possession: 58 } },
      { id: "t_2", name: "Club 2", values: { ppda: 18, possession: 42 } },
      { id: "t_3", name: "Club 3", values: { ppda: 7, possession: 65 } },
    ],
    stats: {
      ppda: { values: [7, 9.5, 18], median: 12 },
      possession: { values: [42, 58, 65], median: 52 },
    },
  };
  const markup = renderToStaticMarkup(h(ui.StyleSpectrum, { dossier, axes: [ppda, possession] }));
  // Inverted PPDA axis: ticks go high (left, e.g. 18) -> low (right, e.g. 7),
  // so left label MUST be "← Bloc qui attend" and right label MUST be "Pressing haut et agressif →".
  assert.match(markup, /← Bloc qui attend/);
  assert.match(markup, /Pressing haut et agressif →/);
  assert.doesNotMatch(markup, /← Pressing haut et agressif/);
  assert.doesNotMatch(markup, /Bloc qui attend →/);
  // Non-inverted possession axis stays unchanged: low on left, high on right (localized).
  assert.match(markup, /← Laisse le ballon/);
  assert.match(markup, /Monopolise le ballon →/);
});

/* ------------------------------------------------------------------ FE-2 */
test("FE-2 europeanPlaces inserts EPS direct CL slot before CL-Q for rank 5+", async () => {
  const { europeanPlaces } = await src("services/standings-zones.js");
  assert.deepEqual(europeanPlaces(5, { eps: true }), ["cl", "cl", "cl", "cl", "cl-q", "el", "ecl"]);
  assert.deepEqual(europeanPlaces(6, { eps: true }), ["cl", "cl", "cl", "cl-q", "el-q", "ecl"]);
  assert.deepEqual(europeanPlaces(1, { eps: true }), ["cl", "cl", "cl", "cl", "cl", "el", "ecl"]);
});

test("FE-2 CompactOverview wires Ballon d'Or ranking only when raceOpen or override", async () => {
  const calls = [];
  const ranking = [
    { rank: 1, name: "Joueur 1", team: "Club", score: 92 },
    { rank: 2, name: "Joueur 2", team: "Club", score: 89 },
    { rank: 3, name: "Joueur 3", team: "Club", score: 86 },
  ];
  const makeOverview = async ({ raceOpen, params = "" }) => {
    calls.length = 0;
    const summary = {
      loading: false,
      value: {
        data: {
          period: { start: "2026-10-26", end: "2026-11-01", current: true },
          results: [{
            id: "m1", leagueId: "l_4WFCIZ", league: "l_4WFCIZ", date: "2026-11-01",
            timeUtc: "2026-11-01T19:00:00Z", status: "finished",
            home: { id: "h", name: "H", score: 2 }, away: { id: "a", name: "A", score: 1 },
          }],
          featured: null, ranks: [], tables: [], highlights: [],
          leaders: { goals: [], assists: [], clinical: [], wasteful: [] },
          others: [], defences: [], hasSeasonPlayers: false, raceOpen,
        },
      },
    };
    const mod = await loadComponent("views/OverviewPage.jsx", {
      react: {
        ...React,
        useState: (init) => React.useState(typeof init === "function" ? () => Date.parse("2026-11-01T21:00:00Z") : init),
      },
      "next/link": { __esModule: true, default: ({ href, children, ...p }) => h("a", { href, ...p }, children) },
      "next/navigation": { useSearchParams: () => new URLSearchParams(params) },
      "../components/Layout.jsx": { __esModule: true, default: ({ children }) => h("main", null, children) },
      "../hooks/FootballContext.jsx": { get useFootballData() { return this.useFootball; }, get useFootballFilters() { return this.useFootball; },
        useFootball: () => ({
          compactMode: true,
          filters: { league: "all", query: "" },
          preferences: { favoriteLeagueIds: [], onboardingComplete: false },
          focus: "all", competitions: [], catalog: [], allCompetitions: [],
          manifest: { defaultSeason: "2026/2027", publicationVersion: "g1", seasons: [], competitions: [] },
          season: "2026/2027", href: (u) => u, setPlayer: () => {},
        }),
      },
      "../hooks/ResearchContext.jsx": { useResearch: () => ({ ready: true, data: { lists: [] } }) },
      "../services/resource-bootstrap.js": { useResourceBootstrap: () => null },
      "../services/home-bootstrap-preferences.js": { mirrorHomeState: () => {} },
      "../components/HomeSkeleton.jsx": { __esModule: true, default: () => null },
      "../components/UI.jsx": { Empty: () => null, AsyncState: ({ resource, children }) => children(resource.value) },
      "../hooks/useCompactRead.js": { __esModule: true, default: (kind) => (kind === "home" ? summary : { loading: false }) },
      "../services/compact-reads.js": await src("services/compact-reads.js"),
      "../services/fixtures.js": await src("services/fixtures.js"),
      "../components/HomeSettings.jsx": { __esModule: true, default: () => null },
      "../components/PageFeedback.jsx": { __esModule: true, default: () => null },
      "../components/HomeMatchday.jsx": { HomeTicker: () => null, MatchOfTheWeek: () => null, NumberOfTheWeek: () => null },
      "../components/HomePlayers.jsx": { AlsoShone: () => null, YourPlayers: () => null, Finishing: () => null, PlayerOfTheWeek: () => null, SeasonScorers: () => null },
      "../components/HomeSeason.jsx": {
        BallonDorRace: ({ ranking: list }) => h("div", { "data-race": list.length }),
        BallonDorTeaser: () => h("div", { "data-teaser": "" }),
        BestDefence: () => null, NextMatches: () => null, TitleRace: () => null, WinStreak: () => null,
      },
      "../services/format.js": { number: String },
      "../services/resources.js": { json: async () => ({}), useResource: () => ({ loading: false, value: {} }) },
      "../services/competition-identity.js": await src("services/competition-identity.js"),
      "../services/ballon-dor.js": {
        useBallonDorRanking: (season, enabled = true) => {
          calls.push({ season, enabled });
          return enabled ? ranking : null;
        },
      },
      "../data-url.js": { dataUrl: (f) => f },
      "../services/home-insights.js": await src("services/home-insights.js"),
      "../services/home-upcoming.js": await src("services/home-upcoming.js"),
      "../services/home-country.js": await src("services/home-country.js"),
      "../i18n/I18nProvider.jsx": defaultI18nStub,
      "../services/publication-change.js": { isExplicitPublication: () => false },
      "../services/visitor-country.js": { readCachedVisitorCountry: () => ({ country: null, fresh: false }), fetchVisitorCountry: async () => null, writeCachedVisitorCountry: () => {} },
      "../services/home-priority.js": await src("services/home-priority.js"),
      "../services/preference-effects.js": await src("services/preference-effects.js"),
      "../../../shared/competition-scope.js": await import(path.join(root, "dashboard/shared/competition-scope.js")),
    });
    return renderToStaticMarkup(h(mod.default));
  };

  const closedHtml = await makeOverview({ raceOpen: false });
  assert.match(closedHtml, /data-teaser/);
  assert.doesNotMatch(closedHtml, /data-race/);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].enabled, false);

  const openHtml = await makeOverview({ raceOpen: true });
  assert.match(openHtml, /data-race="3"/);
  assert.equal(calls[0].enabled, true);
});

/* ------------------------------------------------------------------ FE-3 */
test("FE-3 playerPlayingTime handles 120' extra-time matches without blanking the season", async () => {
  const { playerPlayingTime } = await src("services/player-playing-time.js");
  const mkGame = (id, date, extra = {}) => ({
    id, date, status: "finished", leagueId: "cup", league: "Coupe",
    home: { id: "club", lineupConfirmed: true }, away: { id: "opp" },
    coverage: { players: true, playerStats: true, playedPlayers: 28 },
    ...extra,
  });
  // One 90' league match + one 120' extra-time cup match -> 210 / 210 = 100 %
  const res = playerPlayingTime(
    { matches: [mkGame("m1", "2026-09-01"), mkGame("m2", "2026-09-08", { extraTime: true })] },
    [{ matchId: "m1", minutes: 90, teamId: "club" }, { matchId: "m2", minutes: 120, teamId: "club" }],
    "club",
  );
  assert.equal(res.minutes, 210);
  assert.equal(res.totalMinutes, 210);
  assert.equal(res.covered, 2);
  assert.equal(res.percentage, 100);

  // Even without explicit extraTime flag on match header, 110' in [91, 120] uses 120' match capacity.
  const inferred = playerPlayingTime(
    { matches: [mkGame("m3", "2026-09-15")] },
    [{ matchId: "m3", minutes: 108, teamId: "club" }],
    "club",
  );
  assert.equal(inferred.totalMinutes, 120);
  assert.equal(inferred.percentage, 90);

  // Impossible >120' duration still yields null percentage.
  const invalid = playerPlayingTime(
    { matches: [mkGame("m4", "2026-09-22")] },
    [{ matchId: "m4", minutes: 135, teamId: "club" }],
    "club",
  );
  assert.equal(invalid.percentage, null);
});

/* ------------------------------------------------------------------ FE-4 */
test("FE-4 PlayerNeighbours reads raw metadata from answer.similar (not dead answer.neighbours)", async () => {
  const playerNeighbours = await src("services/player-neighbours.js");
  const mod = await loadComponent("components/PlayerNeighbours.jsx", {
    react: React,
    "next/link": { __esModule: true, default: ({ href, children, ...p }) => h("a", { href, ...p }, children) },
    "../hooks/FootballContext.jsx": { get useFootballData() { return this.useFootball; }, get useFootballFilters() { return this.useFootball; }, useFootball: () => ({ season: "2026/2027", href: (u) => u }) },
    "../services/player-neighbours.js": {
      ...playerNeighbours,
      usePlayerNeighbours: () => ({
        compared: 120,
        similar: [
          {
            id: "p_2",
            name: "Vitinha",
            team: { id: "t_psg", name: "PSG" },
            position: "Milieu",
            score: 84.4,
            similarity: 0.94,
          },
        ],
      }),
    },
    "../i18n/I18nProvider.jsx": {
      useI18n: () => ({
        locale: "en-GB",
        t: (k) => (k === "position.midfielder" ? "Midfielder" : k),
        td: (k, v = {}) => (k === "player.neighbours.indexTag" ? `Index ${v.score}` : k),
      }),
    },
    "./UI.jsx": { Media: () => null },
  });
  const html = renderToStaticMarkup(h(mod.default, { id: "p_1" }));
  assert.match(html, /Vitinha/);
  // Proves rawById matched answer.similar: localized EN "Index 84" (not fallback French "Indice 84").
  assert.match(html, /Index 84/);
  assert.doesNotMatch(html, /Indice 84/);
});

/* ------------------------------------------------------------------ FE-5 */
test("FE-5 PlayerSeasonProfile inverts lowerIsBetter percentiles to match PlayerScoutOverview", async () => {
  const scouting = await src("services/scouting.js");
  // Confirm fouls / dispossessed / duelsLost are lowerIsBetter
  assert.equal(scouting.SCOUT_METRICS.fouls.lowerIsBetter, true);
  assert.equal(scouting.SCOUT_METRICS.dispossessed.lowerIsBetter, true);
  assert.equal(typeof scouting.displayMetricPercentile, "function");
  assert.equal(scouting.displayMetricPercentile("fouls", 10), 90);
  assert.equal(scouting.displayMetricPercentile("dispossessed", 25), 75);
  assert.equal(scouting.displayMetricPercentile("goals", 90), 90);
  assert.equal(scouting.displayMetricPercentile("fouls", null), null);
  const source = await fs.readFile(
    path.join(root, "dashboard/frontend/src/components/PlayerSeasonProfile.jsx"),
    "utf8",
  );
  assert.match(source, /displayMetricPercentile\(key,\s*rank\.percentile\)/);
  assert.doesNotMatch(source, /formatLocalizedNumber\(rank\.percentile,\s*0,\s*locale\)/);
});

/* ------------------------------------------------------------------ FE-6 */
test("FE-6 ClubScoutProfile Gaps & Comparison never coerce missing centiles to 0", async () => {
  const { compareGaps } = await src("services/club-supported.js");
  const keys = ["xg", "xga", "ppda", "shots", "shotsAgainst", "possession"];
  const self = {
    id: "t_self",
    name: "Self FC",
    centiles: { xg: 80, xga: 65, ppda: 95, shots: 70, shotsAgainst: 60, possession: 55 },
  };
  const other = {
    id: "t_rival",
    name: "Rival FC",
    // ppda is missing (null) for rival! Must NOT become a phantom +95 gap for Self FC.
    centiles: { xg: 70, xga: 60, ppda: null, shots: 65, shotsAgainst: 55, possession: 50 },
  };
  const gaps = compareGaps(self, other, keys);
  assert.equal(gaps.some((g) => g.key === "ppda"), false, "axis missing on one club must not produce a phantom gap");
  assert.equal(gaps.find((g) => g.key === "xg").diff, 10);

  const profileSrc = await fs.readFile(
    path.join(root, "dashboard/frontend/src/components/ClubScoutProfile.jsx"),
    "utf8",
  );
  assert.match(profileSrc, /compareGaps\(self,\s*other,\s*PERFORMANCE_KEYS\)/);
  assert.doesNotMatch(profileSrc, /club\.centiles\[key\]\s*\?\?\s*0/);

  // Also check RadarChart itself handles null cleanly without NaN or Pnull
  const charts = await loadComponent("components/PlayerScoutCharts.jsx", {
    react: React,
    "../services/format.js": await src("services/format.js"),
    "../services/curve-badges.js": await src("services/curve-badges.js"),
    "./Hint.jsx": { Hint: () => null, Term: ({ children }) => children },
    "./Icon.jsx": { __esModule: true, default: () => null },
  });
  const radarMarkup = renderToStaticMarkup(
    h(charts.RadarChart, {
      size: 320,
      showValues: true,
      axes: [
        { key: "a", label: "A" },
        { key: "b", label: "B" },
        { key: "c", label: "C" },
      ],
      series: [{ name: "Club", color: "#000", values: { a: 80, b: null, c: 60 } }],
    }),
  );
  assert.doesNotMatch(radarMarkup, /NaN|Pnull/);
  // Only 2 circles drawn (null axis b gets no fake circle at origin)
  assert.equal((radarMarkup.match(/<circle /g) || []).length, 2);
});

/* ------------------------------------------------------------------ FE-7 */
test("FE-7 goalsBesideXg excludes known own goals on both sides", async () => {
  const { goalsBesideXg } = await src("services/club-supported.js");
  const club = {
    rows: [
      {
        side: "home",
        gf: 3, // includes 1 opponent own goal -> 2 non-OG goals
        ga: 2, // includes 1 own goal conceded -> 1 non-OG goal conceded
        own: { xg: 1.8 },
        opp: { xg: 0.9 },
        match: {
          home: { ownGoalsFor: 1 },
          away: { ownGoalsFor: 1 },
        },
      },
    ],
  };
  const out = goalsBesideXg(club);
  assert.equal(out.for.goals, 2);
  assert.ok(Math.abs(out.for.delta - 0.2) < 1e-9);
  assert.equal(out.against.goals, 1);
  assert.ok(Math.abs(out.against.delta - 0.1) < 1e-9);
});

/* ------------------------------------------------------------------ FE-8 */
test("FE-8 club-game-states excludes shoot-outs, fixes Opta 1H/2H stoppage order, and respects 120' ET", async () => {
  const { gameStates } = await src("services/club-game-states.js");
  const CLUB = "t_c", OPP = "t_o";
  const g = (minute, mine, extra = {}) => ({ isGoal: true, minute, teamId: mine ? CLUB : OPP, ...extra });
  const row = (gf, ga, shots, extraMatch = {}) => ({
    gf, ga, points: gf > ga ? 3 : gf === ga ? 1 : 0,
    result: gf > ga ? "V" : gf === ga ? "N" : "D",
    match: { shots, ...extraMatch },
  });

  // 1) Shoot-out penalties must NOT break match validation or enter regular goals
  const withShootout = gameStates([
    row(1, 1, [
      g(30, true, { period: "first_half" }),
      g(70, false, { period: "second_half" }),
      g(120, true, { period: "penalties" }),
      g(120, false, { period: "Penalties" }),
    ], { extraTime: true }),
  ], CLUB);
  assert.equal(withShootout.matches, 1);
  assert.equal(withShootout.scoredFirst.matches, 1);
  // Extra-time match spans 120 minutes: 30 level + 40 lead + 50 level = 120
  assert.equal(
    withShootout.minutes.lead + withShootout.minutes.level + withShootout.minutes.behind,
    120,
  );
  assert.deepEqual(withShootout.minutes, { lead: 40, level: 80, behind: 0 });

  // 2) Opta first-half stoppage goal (minute 47, period "first_half") MUST precede 46' second_half goal!
  const optaOrder = gameStates([
    row(1, 1, [
      g(46, false, { period: "second_half" }),
      g(47, true, { period: "first_half" }),
    ]),
  ], CLUB);
  assert.equal(optaOrder.matches, 1);
  assert.equal(optaOrder.scoredFirst.matches, 1, "47' first_half came BEFORE 46' second_half");
  assert.equal(optaOrder.concededFirst.matches, 0);
  assert.ok(optaOrder.minutes.lead >= 0 && optaOrder.minutes.level >= 0 && optaOrder.minutes.behind >= 0);
  assert.equal(optaOrder.minutes.lead, 1, "led from 45' (1H stoppage) until 46' equaliser");

  // 3) 90+6 stoppage goal uses real added minutes (96), not 90.06
  const stoppage2h = gameStates([
    row(1, 0, [g(90, true, { minuteAdded: 6, period: "second_half" })]),
  ], CLUB);
  assert.equal(stoppage2h.minutes.level, 96);
  assert.equal(stoppage2h.minutes.lead, 1);
});

/* ------------------------------------------------------------------ FE-9 */
test("FE-9 match-tabs deduplicates secondyellow + redcard and enforces 20' minimum on grade leader", async () => {
  const { cardsOf, cardCount, leaders } = await src("services/match-tabs.js");
  const match = { home: { id: "t_h" }, away: { id: "t_a" } };
  const events = [
    { minute: 30, event_type: "yellowcard", team_id: "t_h", player: { id: "p_1", name: "P1" } },
    { minute: 72, event_type: "secondyellow", team_id: "t_h", player: { id: "p_1", name: "P1" } },
    { minute: 72, event_type: "redcard", team_id: "t_h", player: { id: "p_1", name: "P1" } },
    { minute: 85, event_type: "redcard", team_id: "t_a", player: { id: "p_2", name: "P2" } },
  ];
  const cards = cardsOf(events, match);
  assert.equal(cards.length, 3, "companion redcard for secondyellow must be deduplicated");
  assert.deepEqual(cardCount(cards), { home: { yellow: 1, red: 1 }, away: { yellow: 0, red: 1 } });

  const top = leaders([
    { id: "p_sub", minutes: 5, grade: 91.2, threat: 0.4, passes: 3, duelsWon: 1 },
    { id: "p_starter", minutes: 90, grade: 81.5, threat: 0.9, passes: 60, duelsWon: 8 },
  ]);
  assert.equal(top.grade.id, "p_starter", "5-minute cameo must not beat a 90' starter for MOTM");
});

/* ------------------------------------------------------------------ FE-10 */
test("FE-10 momentumSpells averages duplicate floored minutes and rejects half-time/full-time crossing spells", async () => {
  const { momentumSpells } = await src("services/momentum.js");
  // Build 40 minutes: minutes 1..40 all neutral (value 10), EXCEPT:
  // - minute 45 has 5 stoppage samples of +20 (mean 20, NOT sum 100!)
  // - minutes 43, 44, 45, 46, 47 all have +50 (crosses half-time 45 -> 46, MUST be rejected!)
  // - minutes 20..24 have +35 (valid clean first-half spell!)
  const pts = [];
  for (let m = 1; m <= 95; m++) {
    if (m >= 43 && m <= 47) continue;
    if (m >= 89 && m <= 92) continue;
    pts.push({ minute: m, value: m >= 20 && m <= 24 ? 45 : 5 });
  }
  // High half-time crossing burst (must be rejected)
  for (const m of [43, 44, 46, 47]) pts.push({ minute: m, value: 80 });
  // Multiple stoppage readings at minute 45 (should average to 20, not sum to 100!)
  for (let i = 0; i < 5; i++) pts.push({ minute: 45 + i * 0.1, value: 20 });
  // High full-time crossing burst (89..92; 86..90 = 5+5+5+90+90 = 195 < 20..24 = 225, while 88..92 = 365 crosses 90->91 and MUST be rejected)
  for (const m of [89, 90, 91, 92]) pts.push({ minute: m, value: 90 });

  const spells = momentumSpells(pts, { count: 3 });
  assert.ok(spells.length > 0);
  // Best spell MUST be 20..24 (sum = 175), NOT 41..45 (which would be inflated if 45 summed to 100),
  // NOT 43..47 (crosses half-time), NOT 88..92 (crosses full-time)!
  assert.equal(spells[0].from, 20);
  assert.equal(spells[0].to, 24);
  for (const sp of spells) {
    assert.equal(sp.from <= 45 && sp.to >= 46, false, `spell ${sp.from}-${sp.to} must not cross half-time`);
    assert.equal(sp.from <= 90 && sp.to >= 91, false, `spell ${sp.from}-${sp.to} must not cross full-time`);
  }
});

/* ------------------------------------------------------------------ FE-11 */
test("FE-11 availability merges overlapping absences and never double-counts days", async () => {
  const { availability, injuryRows } = await src("services/player-availability.js");
  const today = new Date("2026-12-05T12:00:00Z");
  const rows = injuryRows([
    { start: "2026-01-01", end: "2026-06-30", kind: "injury", label: "Knee", matchesMissed: 20 },
    { start: "2026-02-01", end: "2026-07-31", kind: "illness", label: "Flu", matchesMissed: 0 },
    { start: "2026-03-01", end: "2026-05-31", kind: "injury", label: "Hamstring", matchesMissed: 0 },
  ], today);
  const avail = availability(rows, today);
  // Union of Jan 1..Jul 31 = 212 days -> 30 weeks (NOT 181+181+92 = 454 days / 65 weeks!).
  assert.equal(avail.weeks, Math.round(212 / 7));
  assert.ok(avail.weeks <= 52, "weeks out in last 12 months must never exceed 52");
});

test("FE-11 grades.js exports zOfGrade/weightedMeanGrade and recentForm + inForm average in z-space", async () => {
  const grades = await src("services/grades.js");
  const { recentForm } = await src("services/player-recent.js");
  const { inForm } = await src("services/match-preview.js");

  assert.equal(typeof grades.zOfGrade, "function");
  assert.equal(typeof grades.weightedMeanGrade, "function");
  // Exact inverse round-trip
  for (const z of [-2.5, -0.7, 0, 1.3, 3.2]) {
    assert.ok(Math.abs(grades.zOfGrade(grades.gradeOf(z)) - z) < 1e-9);
  }
  // Extreme asymmetric grades: z = 0 (50.0) and z = +4 (90.909...) ->
  // arithmetic mean is 70.45, z-space mean is gradeOf(2.0) = 75.97!
  const g0 = grades.gradeOf(0);
  const g4 = grades.gradeOf(4);
  const expectedZMean = grades.gradeOf(2);

  const rf = recentForm(
    {
      appearances: [
        { playerId: "p1", matchId: "m1", date: "2026-11-10", minutes: 90, grade: g0, gradeZ: 0 },
        { playerId: "p1", matchId: "m2", date: "2026-11-17", minutes: 90, grade: g4, gradeZ: 4 },
      ],
      competitions: [],
    },
    { playerId: "p1", matchId: "m_next", positionId: 105 },
  );
  assert.ok(Math.abs(rf.grade - expectedZMean) < 1e-6, `recentForm grade ${rf.grade} should equal z-space mean ${expectedZMean}`);

  const best = inForm(
    {
      appearances: [
        { playerId: "p1", teamId: "t1", matchId: "m1", date: "2026-11-01", minutes: 90, grade: g0, gradeZ: 0 },
        { playerId: "p1", teamId: "t1", matchId: "m2", date: "2026-11-08", minutes: 90, grade: g4, gradeZ: 4 },
        { playerId: "p1", teamId: "t1", matchId: "m3", date: "2026-11-15", minutes: 90, grade: g4, gradeZ: 4 },
      ],
    },
    {
      id: "t1",
      games: [
        { id: "m1", status: "finished" },
        { id: "m2", status: "finished" },
        { id: "m3", status: "finished" },
      ],
    },
  );
  const expectedBest = grades.gradeOf((0 + 4 + 4) / 3);
  assert.ok(Math.abs(best.grade - expectedBest) < 1e-6, `inForm grade ${best.grade} should equal z-space mean ${expectedBest}`);
});
