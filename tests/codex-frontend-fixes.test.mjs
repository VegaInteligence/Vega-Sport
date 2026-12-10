/**
 * Strict TDD regression suite for Codex review findings on PR #408 and PR #419 (CF-1..CF-6).
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

import { resolveI18nStub } from "./support/render-component.mjs";

const ROOT = fileURLToPath(new URL("../", import.meta.url));
const FE = path.join(ROOT, "dashboard/frontend/src");
const req = createRequire(path.join(ROOT, "dashboard/package.json"));
const React = req("react");
const { renderToStaticMarkup } = req("react-dom/server");
const babel = req("next/dist/compiled/babel/core");
const preset = req("next/dist/compiled/babel/preset-react");
const commonjs = req("next/dist/compiled/babel/plugin-transform-modules-commonjs");

const h = React.createElement;
const css = { __esModule: true, default: new Proxy({}, { get: (_, k) => String(k) }) };

function loadComponent(relPath, stubs) {
  const filename = path.join(FE, relPath);
  const code = babel.transformSync(fs.readFileSync(filename, "utf8"), {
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
      throw new Error(`unexpected import ${name} in ${relPath}`);
    },
    mod,
    mod.exports,
  );
  return mod.exports;
}

test("CF-1: cardsOf matches companion redcard 1-to-1 so an unrelated straight red in the same minute is preserved", async () => {
  const { cardsOf, cardCount } = await import(path.join(FE, "services/match-tabs.js"));
  const match = { home: { id: "t_h" }, away: { id: "t_a" } };
  const events = [
    { event_type: "secondyellow", team_id: "t_h", minute: 70, minute_added: 0, player: { id: "p_a", name: "A" } },
    { event_type: "redcard", team_id: "t_h", minute: 70, minute_added: 0, player: { id: "p_a", name: "A" } },
    { event_type: "redcard", team_id: "t_h", minute: 70, minute_added: 0, player: null },
  ];
  const cards = cardsOf(events, match);
  assert.equal(cards.length, 2, `Expected 2 dismissals (1 secondyellow + 1 separate unidentified red), got ${cards.length}`);
  assert.equal(cardCount(cards).home.red, 2);
});

test("CF-2: gameStates preserves chronology when an extra-time match has both classified and unclassified goals", async () => {
  const { gameStates } = await import(path.join(FE, "services/club-game-states.js"));
  const rows = [
    {
      gf: 1,
      ga: 1,
      points: 1,
      match: {
        id: "m_et",
        extraTime: true,
        shots: [
          { isGoal: true, teamId: "t_me", minute: 100, period: "extra_time" },
          { isGoal: true, teamId: "t_opp", minute: 110, period: null },
        ],
      },
    },
  ];
  const st = gameStates(rows, "t_me");
  assert.equal(st.scoredFirst.matches, 1, "100' goal must occur before 110' equaliser");
  assert.equal(st.concededFirst.matches, 0);
  assert.equal(st.minutes.lead, 10);
  assert.equal(st.minutes.level, 110);
});

test("CF-3: PlayerFormTrends converts grade_before, grade_last and grade delta consistently to /10 while keeping minutes intact", async () => {
  const grades = await import(path.join(FE, "services/grades.js"));
  const { default: PlayerFormTrends } = loadComponent("components/PlayerFormTrends.jsx", {
    react: React,
    "next/link": { __esModule: true, default: ({ href, children, ...p }) => h("a", { href, ...p }, children) },
    "../hooks/FootballContext.jsx": {
      useFootball: () => ({
        manifest: null,
        season: "2026/2027",
        focus: "europe",
        filters: {},
        href: (p) => p,
      }),
    },
    "../services/compact-reads.js": { compactScope: () => [], directoryScopeIds: () => [] },
    "../services/player-form.js": {
      usePlayerForm: () => ({
        value: {
          up: [{ id: "p_1", name: "Test Player", position: "Attaquant", team: { name: "Club" }, grades: [60, 60, 60, 60, 60, 80, 80, 80, 80, 80], grade_before: 60, grade_last: 80, delta: 20 }],
          minutes: [{ id: "p_1", name: "Test Player", position: "Attaquant", team: { name: "Club" }, minutes: [40, 40, 40, 40, 40, 80, 80, 80, 80, 80], minutes_before: 40, minutes_last: 80, delta: 40 }],
        },
        error: null,
        retry: () => {},
      }),
    },
    "../services/grades.js": grades,
    "./UI.jsx": {
      Empty: ({ children }) => h("div", null, children),
      Grade: ({ value, scale }) => h("span", { "data-grade": `${value}/${scale}` }, scale === 10 ? "8,0" : String(value)),
      Media: () => null,
      Skeleton: () => null,
    },
  });
  const htmlGrade = renderToStaticMarkup(h(PlayerFormTrends, { trend: "up" }));
  assert.match(htmlGrade, />6,0<\/td>/, `grade_before should be on /10 (6,0), got: ${htmlGrade}`);
  assert.match(htmlGrade, /\+2,0<\/span>/, `grade delta should be on /10 (+2,0), got: ${htmlGrade}`);
  assert.doesNotMatch(htmlGrade, />60<\/td>|\+20<\/span>/);

  const htmlMin = renderToStaticMarkup(h(PlayerFormTrends, { trend: "minutes" }));
  assert.match(htmlMin, />40′<\/td>/);
  assert.match(htmlMin, /\+40′<\/span>/);
});

test("CF-4: PlayerDetails Comparison converts grade values to /10 with 1 decimal", async () => {
  const grades = await import(path.join(FE, "services/grades.js"));
  const { Comparison } = loadComponent("components/PlayerDetails.jsx", {
    react: React,
    "next/link": { __esModule: true, default: ({ href, children, ...p }) => h("a", { href, ...p }, children) },
    "./Icon.jsx": { __esModule: true, default: () => null },
    "./PlayerData.jsx": { __esModule: true, default: () => null },
    "./MessiGoats.jsx": { __esModule: true, default: () => null },
    "../services/format.js": { isNumber: (v) => typeof v === "number" && Number.isFinite(v) },
    "../services/player-profile.js": {
      keyFigures: () => [],
      matchGradeRank: () => null,
      MIN_PEER_MINUTES: 20,
      performanceProfile: () => null,
      positionOf: () => "A",
      PROFILE_METRICS: {},
    },
    "../services/season-player.js": { finishedReadAppearances: () => [] },
    "../hooks/FootballContext.jsx": {
      useFootball: () => ({
        comparing: true,
        comparisonRows: [
          { id: "a_1", name: "Yamal", team: "Barça", date: "2026-11-29", minutes: 90, grade: 81, goals: 1, xg: 0.5 },
          { id: "a_2", name: "Pedri", team: "Barça", date: "2026-11-29", minutes: 90, grade: 75, goals: 0, xg: 0.2 },
        ],
        toggle: () => {},
        setComparing: () => {},
        setComparison: () => {},
      }),
    },
    "../services/grades.js": grades,
    "./UI.jsx": {
      Grade: () => null,
      Media: () => null,
      Modal: ({ children }) => h("div", null, children),
      Segments: () => null,
      Skeleton: () => null,
    },
    "./Hint.jsx": { Term: ({ children }) => children },
  });
  const html = renderToStaticMarkup(h(Comparison));
  assert.match(html, /<th>Note \/10<\/th><td>8,1<\/td><td>7,5<\/td>/, `Expected /10 comparison cells, got: ${html}`);
});

test("CF-5: ClubHero never substitutes tactical self.vegaIndex under Force Club when Elo ranking is absent", async () => {
  const { ClubHero } = loadComponent("components/ClubScoutTabs.jsx", {
    react: React,
    "next/link": { __esModule: true, default: ({ href, children, ...p }) => h("a", { href, ...p }, children) },
    "./CompetitionPicker.jsx": { CompetitionPicker: () => null },
    "./UI.jsx": { Segments: () => null, Skeleton: () => null },
    "./ResearchUI.jsx": { BookmarkButton: () => null },
    "./Icon.jsx": { __esModule: true, default: () => null },
    "./PhoneFold.jsx": { PhoneFoldToggle: () => null, usePhoneFold: () => ({ fold: {}, toggle: {} }) },
    "../hooks/FootballContext.jsx": { useFootball: () => ({ href: (p) => p }) },
    "../hooks/useLiveScores.js": { __esModule: true, default: () => ({}) },
    "./Hint.jsx": { Term: ({ children }) => children },
    "./PointsRace.jsx": { PointsRaceLines: () => null, PointsPerMatch: () => null },
    "../services/profile-blocks.js": { useClubSquad: () => null, weightedAge: () => null },
    "../services/resources.js": { json: async () => ({}), useResource: () => ({}) },
    "../services/power-ranking.js": { useClubRanking: () => ({ status: "ready", value: [] }) },
    "../services/forecasts.js": { liveForecast: () => null, share: () => "", useMatchForecast: () => null },
    "../services/live-client.js": { isLiveWindow: () => false, isProvisionalFallbackWindow: () => false },
    "../services/match-live.js": { liveTickState: () => ({}) },
    "../services/cup-matches.js": { matchForecast: () => null },
    "./ClubInformation.jsx": { __esModule: true, default: () => null },
    "./TeamHero.jsx": {
      __esModule: true,
      default: ({ figures }) => h("dl", null, figures.map((f) => h("div", { key: f.key, "data-fig": f.key }, h("dt", null, f.label), h("dd", null, f.value), f.note && h("small", null, f.note)))),
    },
    // The page's actions drawn in the phone's top bar (GH #422): nothing on the server.
    "./TopBarDetailActions.jsx": { __esModule: true, default: () => null },
    "./PlayerScoutCharts.jsx": { PercentilePizza: () => null },
    "../services/club-scout.js": { FAMILIES: {}, METRICS: {}, PERFORMANCE_KEYS: [], PHASES: [], competitionSelf: () => null, expectedCompetitions: () => [], opponentEloStrength: () => null, opponentStrength: () => null, rebase: (d) => d, useEuropeLevels: () => ({}), useLeagueCohort: () => ({ status: "idle" }), usePreviousSeasonRows: () => ({}) },
    "./ClubScoutUI.jsx": { Card: () => null, Crest: () => null, FormStrip: () => null, GameState: () => null, GoalPeriods: () => null, Info: () => null, Kpis: () => null, LeaguePlot: () => null, LeagueTable: () => null, mixedReferential: () => false, MatchRowLink: () => null, MatchRows: () => null, MetricTable: () => null, PhaseBars: () => null, ShotPair: () => null, SituationTable: () => null, SquadTable: () => null, StyleSpectrum: () => null, XgTrend: () => null, clubStyles: {}, dateShort: () => "", fmtNum: (v) => String(v), ordinal: (n) => `${n}e`, styleTags: () => [] },
    "./ClubSubstitutions.jsx": { __esModule: true, default: () => null },
    "./Absences.jsx": { AbsenceBoard: () => null, AbsenceCoverage: () => null, AbsenceMark: () => null },
    "../services/team-absences.js": { absenceView: () => null, useTeamAbsences: () => ({}) },
    "./ClubPassingTriangle.jsx": { __esModule: true, default: () => null },
    "../services/club-supported.js": { goalsBesideXg: () => ({}), pairedPoints: () => ({ expected: 10, delta: 1, matches: 5 }), pairedXg: () => ({}), partOf: () => null, seasonTotal: () => null },
  });
  const dossier = {
    id: "t_small",
    name: "Small Club",
    season: "2026/2027",
    league: { name: "Ligue 2" },
    allRows: [],
    competitions: [],
    self: { position: 3, vegaIndex: 82, vegaRank: 2, record: { points: 25, matches: 12, w: 7, d: 4, l: 1, gf: 20, ga: 10 } },
  };
  const html = renderToStaticMarkup(h(ClubHero, { dossier }));
  assert.match(html, /data-fig="index"><dt>Force Club<\/dt><dd>—<\/dd><\/div>/, `Expected Force Club = — without Elo row (never tactical 82), got: ${html}`);
});

test("CF-6: PlayerProjection ClubDepth labels its role-percentile column Profil par rôle rather than Score Vega", () => {
  const src = fs.readFileSync(path.join(FE, "components/PlayerProjection.jsx"), "utf8");
  assert.doesNotMatch(src, /Term label="Score Vega"/, "PlayerProjection must not label client roleAssessments as Score Vega");
  assert.match(src, /td\("player\.overview\.vegaByRole"\)/, "PlayerProjection must use Profil par rôle label");
});
