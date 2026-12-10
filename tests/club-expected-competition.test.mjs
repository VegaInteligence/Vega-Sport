// Competition selector on the club page's « Résultats et attendus » card (ExpectedCard):
// - Lists every competition in which the club has played finished matches (primary league first).
// - Switches the 4 KPIs, points curves and expected standings table between engaged competitions,
//   without requiring the global « Comparer à » referential to leave Europe.
// - Renders the club's own competition figures synchronously while the chosen competition's
//   cohort table loads, handles errors with retry, and degrades cleanly when xG is unavailable.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { resolveI18nStub } from "./support/render-component.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const requireLocal = createRequire(path.join(root, "dashboard/package.json"));
const React = requireLocal("react");
const { renderToStaticMarkup } = requireLocal("react-dom/server");
const babel = requireLocal("next/dist/compiled/babel/core");
const preset = requireLocal("next/dist/compiled/babel/preset-react");
const commonjs = requireLocal("next/dist/compiled/babel/plugin-transform-modules-commonjs");
const h = React.createElement;

const css = new Proxy(
  {},
  { get: (_, key) => (key === "__esModule" ? false : key === "default" ? css : String(key)) },
);

function loadModule(relPath, stubs) {
  const filename = path.join(root, "dashboard/frontend/src", relPath);
  const code = babel.transformSync(fs.readFileSync(filename, "utf8"), {
    presets: [[preset, { runtime: "classic" }]],
    plugins: [commonjs],
    babelrc: false,
    configFile: false,
    filename,
  }).code;
  const mod = { exports: {} };
  vm.runInThisContext("(function(require,module,exports,process){" + code + "\n})", { filename })(
    (name) => {
      if (name.endsWith(".css")) return css;
      if (name in stubs) return stubs[name];
      const i18n = resolveI18nStub(name);
      if (i18n) return i18n;
      throw new Error(`unexpected import ${name} in ${relPath}`);
    },
    mod,
    mod.exports,
    process,
  );
  return mod.exports;
}

function loadClubScout(readCompactPagesImpl) {
  const cache = new Map();
  const load = (file) => {
    if (cache.has(file)) return cache.get(file).exports;
    const mod = { exports: {} };
    cache.set(file, mod);
    const code = babel.transformSync(fs.readFileSync(file, "utf8"), {
      presets: [[preset, { runtime: "classic" }]],
      plugins: [commonjs],
      babelrc: false,
      configFile: false,
      filename: file,
    }).code;
    vm.runInThisContext("(function(require,module,exports,process){" + code + "\n})", { filename: file })(
      (name) => {
        if (file.endsWith("club-scout.js")) {
          if (name === "react") return React;
          if (name === "../hooks/FootballContext.jsx") return { useFootball: () => null };
          if (name === "../data-url.js") return { apiUrl: (p) => p };
          if (name === "./public-api-fetch.js") return { publicApiFetch: async () => { throw new Error("unexpected fetch"); } };
          if (name === "./compact-reads.js") {
            return {
              compactGeneration: () => "",
              compactScope: (ids) => ids.join(","),
              supportsCompactRead: () => false,
              readCompact: async () => ({}),
              readCompactPages: readCompactPagesImpl || (async () => ({ pages: [] })),
            };
          }
        }
        if (name === "react") return React;
        const i18n = resolveI18nStub(name);
        if (i18n) return i18n;
        if (!name.startsWith(".")) return requireLocal(name);
        return load(path.resolve(path.dirname(file), name));
      },
      mod,
      mod.exports,
      process,
    );
    return mod.exports;
  };
  return load(path.join(root, "dashboard/frontend/src/services/club-scout.js"));
}

const scout = loadClubScout();
const supported = await import("../dashboard/frontend/src/services/club-supported.js");
const format = await import("../dashboard/frontend/src/services/format.js");
const grades = await import("../dashboard/frontend/src/services/grades.js");

const LIGUE_1 = { id: "l_3FJFUl", name: "Ligue 1", country: "FRA", imageUrl: "https://img.test/l1.png" };
const UCL = { id: "l_0bfbkO", name: "Champions League", country: "UEFA", imageUrl: "https://img.test/ucl.png" };
const UEL = { id: "l_38d9HA", name: "Europa League", country: "UEFA", imageUrl: "https://img.test/uel.png" };
const CUP = { id: "l_cdf001", name: "Coupe de France", country: "FRA", imageUrl: "https://img.test/cdf.png" };
const UPCOMING_CUP = { id: "l_sup001", name: "Supercoupe", country: "FRA", imageUrl: null };

function makeMatch(id, league, home, away, hs, as, date, { xg, xgot, roundName, hasPlayoff } = {}) {
  const stats = [];
  if (xg) stats.push({ key: "expected_goals", home: xg[0], away: xg[1] });
  if (xgot) stats.push({ key: "expected_goals_on_target", home: xgot[0], away: xgot[1] });
  return {
    id,
    season: "2026/2027",
    leagueId: league.id,
    league: league.name,
    ...(roundName !== undefined ? { roundName } : {}),
    ...(hasPlayoff !== undefined ? { hasPlayoff } : {}),
    date,
    timeUtc: `${date}T19:00:00Z`,
    status: "finished",
    home: { id: home.id, name: home.name, imageUrl: null, score: hs, ownGoalsFor: 0, penaltyAttempts: 0 },
    away: { id: away.id, name: away.name, imageUrl: null, score: as, ownGoalsFor: 0, penaltyAttempts: 0 },
    coverage: { teamStatsReliable: stats.length > 0 },
    stats,
    shots: [],
  };
}

const PSG = { id: "t_psg001", name: "Paris Saint-Germain" };
const OM = { id: "t_om0001", name: "Olympique de Marseille" };
const BAYERN = { id: "t_bay001", name: "Bayern Munich" };
const REAL = { id: "t_rma001", name: "Real Madrid" };
const NANTES = { id: "t_fcn001", name: "FC Nantes" };

function buildFixtureDossier() {
  const matches = [
    makeMatch("m_l1_1", LIGUE_1, PSG, OM, 3, 1, "2026-08-20", { xg: [2.4, 0.7], xgot: [2.6, 0.9] }),
    makeMatch("m_l1_2", LIGUE_1, OM, PSG, 0, 2, "2026-09-10", { xg: [0.6, 1.8], xgot: [0.8, 2.0] }),
    makeMatch("m_ucl_1", UCL, PSG, BAYERN, 1, 2, "2026-09-17", { xg: [1.9, 1.1], xgot: [2.1, 1.5] }),
    makeMatch("m_ucl_2", UCL, REAL, PSG, 1, 1, "2026-10-01", { xg: [1.3, 1.4], xgot: [1.8, 1.2] }),
    makeMatch("m_ucl_3", UCL, PSG, REAL, 2, 0, "2026-10-22", { xg: [2.2, 0.5], xgot: [2.4, 0.7] }),
    // Cup match without xG data
    makeMatch("m_cup_1", CUP, PSG, NANTES, 4, 0, "2026-11-15"),
  ];
  const upcomingSuperCup = {
    id: "m_sup_1",
    season: "2026/2027",
    leagueId: UPCOMING_CUP.id,
    league: UPCOMING_CUP.name,
    date: "2027-01-05",
    timeUtc: "2027-01-05T19:00:00Z",
    status: "not_started",
    home: { id: PSG.id, name: PSG.name, score: null },
    away: { id: OM.id, name: OM.name, score: null },
  };
  const data = {
    matches,
    fixtures: [...matches, upcomingSuperCup],
    appearances: [],
    teams: [PSG, OM, BAYERN, REAL, NANTES],
    competitions: [LIGUE_1, UCL, CUP, UPCOMING_CUP],
  };
  const { competitions, league } = scout.clubLeagues(data, PSG.id);
  // Build domestic cohort (PSG + OM) and UCL cohort (PSG + Bayern + Real)
  const makeCohort = (comp, clubList, compMatches) => {
    const clubs = clubList.map((club) => {
      const rows = scout.teamRows(compMatches, club.id, comp.id);
      const self = scout.competitionSelf({ ...club, allRows: rows }, comp.id);
      return {
        ...self,
        league: comp,
        xptsTotal: rows.filter((r) => typeof r.xpts === "number").reduce((t, r) => t + r.xpts, 0),
      };
    });
    const rebased = scout.rebase(
      { id: clubList[0].id, allRows: scout.teamRows(compMatches, clubList[0].id, comp.id), self: clubs[0] },
      [{ league: comp, clubs }],
      comp.name,
    );
    return { league: comp, clubs: rebased.clubs, stats: rebased.stats };
  };
  const l1Cohort = makeCohort(LIGUE_1, [PSG, OM], matches);
  const uclCohort = makeCohort(UCL, [PSG, BAYERN, REAL], matches);
  const cupCohort = makeCohort(CUP, [PSG, NANTES], matches);
  const base = scout.buildDossier({
    id: PSG.id,
    season: "2026/2027",
    data,
    competitions,
    league,
    cohort: l1Cohort,
  });
  return { base, l1Cohort, uclCohort, cupCohort };
}

test("expectedCompetitions puts primary league first, orders engaged competitions by played matches, and ignores unplayed competitions", () => {
  const { base } = buildFixtureDossier();
  // Even though UCL has 3 played matches vs Ligue 1's 2, Ligue 1 is primary league so it comes first.
  const list = scout.expectedCompetitions(base);
  assert.deepEqual(
    list.map((c) => [c.id, c.name, c.played, c.imageUrl]),
    [
      [LIGUE_1.id, "Ligue 1", 2, LIGUE_1.imageUrl],
      [UCL.id, "Champions League", 3, UCL.imageUrl],
      [CUP.id, "Coupe de France", 1, CUP.imageUrl],
    ],
  );
  // Upcoming Supercoupe (0 played matches) must not appear.
  assert.ok(!list.some((c) => c.id === UPCOMING_CUP.id));
  // Missing allRows degrades cleanly.
  assert.deepEqual(scout.expectedCompetitions({ id: "t_x", league: LIGUE_1 }), []);
});

test("competitionSelf matches rebased self figures for any engaged competition", () => {
  const { base, uclCohort } = buildFixtureDossier();
  const local = scout.competitionSelf(base, UCL.id);
  const rebased = scout.rebase(base, [uclCohort], UCL.name);

  assert.equal(rebased.referential.leagueId, UCL.id);
  assert.equal(rebased.referential.inserted, false);
  assert.deepEqual(local.record, rebased.self.record);
  assert.deepEqual(supported.pairedPoints(local), supported.pairedPoints(rebased.self));
  assert.deepEqual(supported.goalsBesideXg(local), supported.goalsBesideXg(rebased.self));
  assert.deepEqual(supported.seasonTotal(local, "keeper"), supported.seasonTotal(rebased.self, "keeper"));
  assert.equal(local.rows.length, 3);
  assert.ok(local.rows.every((row) => row.match.leagueId === UCL.id));
});

/** Render ExpectedCard with controllable useState + controllable useLeagueCohort to test every transition cleanly. */
function makeExpectedHarness(cohortByLeague) {
  let stateHookValue = null;
  let capturedOnChange = null;
  const cohortCalls = [];
  const pointsRowsSeen = [];
  const tableDossiersSeen = [];

  const common = {
    react: {
      ...React,
      useState(init) {
        const initial = typeof init === "function" ? init() : init;
        if (stateHookValue === null) stateHookValue = initial;
        return [
          stateHookValue,
          (next) => {
            stateHookValue = typeof next === "function" ? next(stateHookValue) : next;
          },
        ];
      },
    },
    "next/link": { __esModule: true, default: ({ href, children, prefetch, ...props }) => h("a", { href, ...props }, children) },
    "../services/forecasts.js": { liveForecast: () => null, share: () => "", useMatchForecast: () => null },
    "../services/cup-matches.js": { matchForecast: () => null },
    "./BackLink.jsx": { __esModule: true, default: () => null },
    "./Icon.jsx": { __esModule: true, default: () => null },
    "./CompetitionPicker.jsx": { CompetitionPicker: () => null },
    "../hooks/FootballContext.jsx": {
      get useFootballData() { return this.useFootball; },
      get useFootballFilters() { return this.useFootball; },
      useFootball: () => ({ href: (url, params) => `${url}?${new URLSearchParams(params)}` }),
    },
    "./Hint.jsx": { Hint: () => null, Term: ({ children }) => children },
    "../services/club-supported.js": supported,
    "../services/format.js": format,
    "../services/grades.js": grades,
  };

  const ui = loadModule("components/ClubScoutUI.jsx", {
    ...common,
    react: React,
    "./ClubSkeleton.jsx": { __esModule: true, default: () => null },
    "./UI.jsx": { Skeleton: () => null, Media: () => null },
    "./PhoneFold.jsx": { useCardFold: () => ({ section: {}, head: {}, part: "", button: null, wrap: (children) => children }) },
    "./PlayerScoutCharts.jsx": { PercentileBar: () => null, toneVar: () => "" },
    "./RankingDialog.jsx": { RankingTrigger: ({ children }) => children },
    "../services/glossary.js": { explain: () => "" },
    "../services/club-scout.js": scout,
  });

  const tabs = loadModule("components/ClubScoutTabs.jsx", {
    ...common,
    "./UI.jsx": {
      Segments: ({ label, value, items, onChange }) => {
        capturedOnChange = onChange;
        return h(
          "div",
          { role: "group", "aria-label": label, "data-selected": value },
          items.map(([id, text]) =>
            h("button", { key: id, "data-comp": id, "aria-pressed": value === id }, text),
          ),
        );
      },
      Skeleton: ({ label, kind }) => h("div", { "data-skeleton": kind, role: "status" }, label),
    },
    "./ResearchUI.jsx": { BookmarkButton: () => null },
    "./PhoneFold.jsx": { PhoneFoldToggle: () => null, usePhoneFold: () => ({ fold: {}, toggle: {} }) },
    "./PointsRace.jsx": {
      PointsRaceLines: ({ rows }) => {
        pointsRowsSeen.push(rows);
        return h("div", { "data-race": rows.map((r) => r.match.id).join(",") });
      },
      PointsPerMatch: ({ rows }) => h("div", { "data-per-match": rows.length }),
    },
    "../services/profile-blocks.js": { useClubSquad: () => null, weightedAge: () => null },
    "../services/resources.js": { json: async () => ({}), useResource: () => ({}) },
    "../services/power-ranking.js": { useClubRanking: () => ({ status: "idle", value: null }) },
    "./ClubInformation.jsx": { __esModule: true, default: () => null },
    "./TeamHero.jsx": { __esModule: true, default: () => null },
    "./TopBarDetailActions.jsx": { __esModule: true, default: () => null },
    "./PlayerScoutCharts.jsx": { PercentilePizza: () => null },
    "../services/club-scout.js": {
      ...scout,
      useEuropeLevels: () => ({ status: "idle" }),
      usePreviousSeasonRows: () => [],
      useLeagueCohort: (league) => {
        cohortCalls.push(league ? league.id : null);
        if (!league) return { status: "idle" };
        return cohortByLeague(league);
      },
    },
    "./ClubScoutUI.jsx": {
      ...ui,
      LeagueTable: (props) => {
        tableDossiersSeen.push(props.dossier);
        return h(ui.LeagueTable, props);
      },
    },
    "./ClubSubstitutions.jsx": { __esModule: true, default: () => null },
    "./ClubPassingTriangle.jsx": { __esModule: true, default: () => null },
    "./Absences.jsx": { AbsenceBoard: () => null, AbsenceCoverage: () => null, AbsenceMark: () => null },
    "../services/team-absences.js": { absenceView: () => null, useTeamAbsences: () => ({}) },
    "../hooks/useLiveScores.js": { __esModule: true, default: () => ({}) },
    "../services/live-client.js": { isLiveWindow: () => false, isProvisionalFallbackWindow: () => false },
    "../services/match-live.js": { liveTickState: () => ({ tone: null, showDot: false, clock: "", scores: null, isOver: false }) },
  });

  return {
    ExpectedCard: tabs.ExpectedCard,
    render: (props) => renderToStaticMarkup(h(tabs.ExpectedCard, props)),
    pick: (id) => {
      assert.equal(typeof capturedOnChange, "function", "Expected competition selector to be rendered");
      capturedOnChange(id);
    },
    cohortCalls,
    pointsRowsSeen,
    tableDossiersSeen,
  };
}

test("ExpectedCard renders engaged competitions, switches KPIs/charts synchronously, loads cohort table, handles error & no-xG cup", () => {
  const { base, uclCohort, cupCohort } = buildFixtureDossier();
  let uclState = { status: "loading", progress: null };
  const harness = makeExpectedHarness((league) => {
    if (league.id === UCL.id) return uclState;
    if (league.id === CUP.id) return { status: "ready", value: cupCohort };
    return { status: "idle" };
  });

  // 1. Initial render: Ligue 1 selected by default, zero cohort fetches.
  const initial = harness.render({ dossier: base, base });
  assert.match(initial, /aria-label="Compétition pour les résultats et attendus"/);
  assert.match(initial, /data-comp="l_3FJFUl" aria-pressed="true">Ligue 1</);
  assert.match(initial, /data-comp="l_0bfbkO" aria-pressed="false">Champions League</);
  assert.match(initial, /data-comp="l_cdf001" aria-pressed="false">Coupe de France</);
  assert.match(initial, /le classement de Ligue 1 si chaque match/);
  assert.match(initial, /data-race="m_l1_1,m_l1_2"/);
  assert.match(initial, /Olympique de Marseille/);
  assert.doesNotMatch(initial, /Bayern Munich/);
  assert.deepEqual(harness.cohortCalls, [null]);

  // 2. Pick Champions League while cohort is still loading:
  //    KPIs, subtitle & charts switch immediately to UCL; right side shows table skeleton.
  harness.pick(UCL.id);
  const loadingUcl = harness.render({ dossier: base, base });
  assert.match(loadingUcl, /data-comp="l_0bfbkO" aria-pressed="true">Champions League</);
  assert.match(loadingUcl, /le classement de Champions League si chaque match/);
  assert.match(loadingUcl, /data-race="m_ucl_1,m_ucl_2,m_ucl_3"/);
  // UCL goals for = 1 + 1 + 2 = 4; xG for = 1.9 + 1.4 + 2.2 = 5.5
  assert.match(loadingUcl, /4 · 5,5/);
  assert.match(loadingUcl, /data-skeleton="table"/);
  assert.match(loadingUcl, /Chargement du classement attendu \(Champions League\)…/);
  assert.deepEqual(harness.cohortCalls.at(-1), UCL.id);

  // 3. UCL cohort fails: alert + retry shown while UCL KPIs & charts remain visible.
  let retried = false;
  uclState = { status: "error", error: "503", retry: () => { retried = true; } };
  const errorUcl = harness.render({ dossier: base, base });
  assert.match(errorUcl, /role="alert"/);
  assert.match(errorUcl, /Classement attendu indisponible pour Champions League\./);
  assert.match(errorUcl, /Réessayer/);
  assert.match(errorUcl, /data-race="m_ucl_1,m_ucl_2,m_ucl_3"/);
  assert.equal(retried, false);

  // 4. UCL cohort resolves: renders UCL expected standings table with Bayern & Real, never OM.
  uclState = { status: "ready", value: uclCohort };
  const readyUcl = harness.render({ dossier: base, base });
  assert.match(readyUcl, /Bayern Munich/);
  assert.match(readyUcl, /Real Madrid/);
  assert.doesNotMatch(readyUcl, /Olympique de Marseille/);
  assert.match(readyUcl, /data-self="true"/);

  // 5. Pick Coupe de France (1 match, no xG): clean fallback text, never « sur 0 matchs », table still renders.
  harness.pick(CUP.id);
  const readyCup = harness.render({ dossier: base, base });
  assert.match(readyCup, /le classement de Coupe de France si chaque match/);
  assert.match(readyCup, /xG non renseignés\./);
  assert.doesNotMatch(readyCup, /sur 0 match/);
  assert.match(readyCup, /FC Nantes/);

  // 6. Switch back to Ligue 1: reuses base directly with no cohort request.
  harness.pick(LIGUE_1.id);
  const backToL1 = harness.render({ dossier: base, base });
  assert.match(backToL1, /data-comp="l_3FJFUl" aria-pressed="true">Ligue 1</);
  assert.match(backToL1, /Olympique de Marseille/);
  assert.equal(harness.cohortCalls.at(-1), null);
});

test("ExpectedCard hides selector when club plays only one competition, and reuses non-mixed referential dossier directly", () => {
  const { base, uclCohort } = buildFixtureDossier();

  // Single competition club: no selector rendered.
  const singleBase = {
    ...base,
    allRows: base.allRows.filter((row) => row.match.leagueId === LIGUE_1.id),
    competitions: base.competitions.filter((c) => c.id === LIGUE_1.id),
  };
  const singleHarness = makeExpectedHarness(() => {
    throw new Error("should not fetch cohort for single competition");
  });
  const singleHtml = singleHarness.render({ dossier: singleBase, base: singleBase });
  assert.doesNotMatch(singleHtml, /aria-label="Compétition pour les résultats et attendus"/);
  assert.deepEqual(singleHarness.cohortCalls, [null]);

  // Global referential already rebased onto Champions League: defaults to UCL and switches to Ligue 1 with 0 fetches.
  const uclView = scout.rebase(base, [uclCohort], UCL.name);
  const refHarness = makeExpectedHarness(() => {
    throw new Error("should not fetch when switching between active referential and base league");
  });
  const refHtml = refHarness.render({ dossier: uclView, base });
  assert.match(refHtml, /data-comp="l_0bfbkO" aria-pressed="true">Champions League</);
  assert.match(refHtml, /Bayern Munich/);
  refHarness.pick(LIGUE_1.id);
  const l1Html = refHarness.render({ dossier: uclView, base });
  assert.match(l1Html, /data-comp="l_3FJFUl" aria-pressed="true">Ligue 1</);
  assert.match(l1Html, /Olympique de Marseille/);
  assert.deepEqual(refHarness.cohortCalls, [null, null]);
});

test("isUefaLeaguePhaseMatch keeps only numbered/league-stage non-playoff UEFA rounds", () => {
  const ucl = (roundName, hasPlayoff = false) => ({ leagueId: UCL.id, roundName, hasPlayoff });
  const uel = (roundName, hasPlayoff = null) => ({ leagueId: UEL.id, roundName, hasPlayoff });
  assert.equal(scout.isUefaLeaguePhaseMatch(ucl("1")), true);
  assert.equal(scout.isUefaLeaguePhaseMatch(ucl("8")), true);
  assert.equal(scout.isUefaLeaguePhaseMatch(ucl("League Stage - Round 3", null)), true);
  assert.equal(scout.isUefaLeaguePhaseMatch(uel(" 6 ", null)), true);

  assert.equal(scout.isUefaLeaguePhaseMatch(ucl("Qualifying", null)), false);
  assert.equal(scout.isUefaLeaguePhaseMatch(ucl("1/16", false)), false);
  assert.equal(scout.isUefaLeaguePhaseMatch(ucl("1/8", false)), false);
  assert.equal(scout.isUefaLeaguePhaseMatch(ucl("final", false)), false);
  assert.equal(scout.isUefaLeaguePhaseMatch(ucl("1", true)), false);
  assert.equal(scout.isUefaLeaguePhaseMatch(ucl(null, null)), false);

  // Domestic leagues and national cups are never filtered by UEFA round rules.
  assert.equal(scout.isUefaLeaguePhaseMatch({ leagueId: LIGUE_1.id, roundName: "Qualifying", hasPlayoff: true }), true);
  assert.equal(scout.isUefaLeaguePhaseMatch({ leagueId: CUP.id, roundName: "1/8", hasPlayoff: false }), true);
});

test("UEFA leagueCohort excludes qualifying & knock-out rounds so standings match the league phase", async () => {
  const QUAL_A = { id: "t_qla001", name: "Qualifier A" };
  const QUAL_B = { id: "t_qlb001", name: "Qualifier B" };
  const LILLE = { id: "t_los001", name: "LOSC Lille" };
  const NICE = { id: "t_ogn001", name: "OGC Nice" };
  const allClubs = [PSG, BAYERN, REAL, LILLE, QUAL_A, QUAL_B, NICE];
  const uclMatches = [
    // Summer qualifying rounds (two clubs eliminated in qualifying, plus Lille playing qualifiers before entering league phase)
    makeMatch("m_q1", UCL, QUAL_A, QUAL_B, 2, 1, "2026-07-22", { xg: [1.5, 0.8], roundName: "Qualifying", hasPlayoff: null }),
    makeMatch("m_q2", UCL, LILLE, NICE, 2, 0, "2026-08-12", { xg: [1.8, 0.5], roundName: "Qualifying", hasPlayoff: null }),
    // Unlabelled qualifying tie (null/null)
    makeMatch("m_q3", UCL, QUAL_A, NICE, 1, 1, "2026-08-19", { xg: [0.9, 1.0], roundName: null, hasPlayoff: null }),
    // League phase matches (numbered and "League Stage - Round N")
    makeMatch("m_lp1", UCL, PSG, BAYERN, 2, 1, "2026-09-16", { xg: [2.1, 1.0], roundName: "1", hasPlayoff: false }),
    makeMatch("m_lp2", UCL, REAL, LILLE, 0, 1, "2026-09-17", { xg: [1.4, 1.2], roundName: "League Stage - Round 1", hasPlayoff: null }),
    makeMatch("m_lp3", UCL, LILLE, PSG, 1, 1, "2026-10-01", { xg: [1.1, 1.3], roundName: "2", hasPlayoff: false }),
    makeMatch("m_lp4", UCL, BAYERN, REAL, 3, 2, "2026-10-02", { xg: [2.3, 1.6], roundName: "2", hasPlayoff: false }),
    // Playoff / knock-out ties (excluded from league-phase standings)
    makeMatch("m_ko1", UCL, PSG, LILLE, 3, 0, "2027-02-18", { xg: [2.6, 0.4], roundName: "1/16", hasPlayoff: true }),
    makeMatch("m_ko2", UCL, BAYERN, PSG, 1, 2, "2027-03-11", { xg: [1.2, 1.7], roundName: "1/8", hasPlayoff: false }),
    makeMatch("m_ko3", UCL, PSG, REAL, 2, 0, "2027-05-30", { xg: [2.0, 0.7], roundName: "final", hasPlayoff: false }),
  ];

  const scopedScout = loadClubScout(async (kind, params) => {
    if (kind === "clubs") return { pages: [{ clubs: allClubs }] };
    if (kind === "league") return { pages: [{ matches: uclMatches, fixtures: [], appearances: [], teams: [], competitions: [] }] };
    if (kind === "club") {
      return {
        pages: [{
          matches: uclMatches.filter((m) => m.home.id === params.team || m.away.id === params.team),
          fixtures: [],
          appearances: [],
          teams: [],
          competitions: [],
        }],
      };
    }
    throw new Error(`unexpected kind ${kind}`);
  });

  const whole = await scopedScout.leagueCohort(UCL, { season: "2026/2027", generation: "u1", whole: true, played: true }).promise;
  const byClub = await scopedScout.leagueCohort(UCL, { season: "2026/2027", generation: "u2", whole: false }).promise;

  // Qualifying-only clubs (Qualifier A, Qualifier B, OGC Nice) are excluded; only the 4 league-phase clubs remain.
  assert.deepEqual(
    whole.clubs.map((c) => [c.id, c.record.matches, c.record.points]),
    [
      [PSG.id, 2, 4],
      [LILLE.id, 2, 4],
      [BAYERN.id, 2, 3],
      [REAL.id, 2, 0],
    ],
  );
  assert.deepEqual(
    byClub.clubs.map((c) => [c.id, c.record.matches, c.record.points]),
    whole.clubs.map((c) => [c.id, c.record.matches, c.record.points]),
  );

  // Europe pool (mixed league + UEFA scope) keeps ALL UEFA matches untouched.
  const l1Match = makeMatch("m_dom1", LIGUE_1, PSG, LILLE, 2, 0, "2026-08-25", { xg: [2.0, 0.6], roundName: "1" });
  const europePool = scopedScout.buildEuropePool({
    season: "2026/2027",
    builtAt: "2026-10-05T00:00:00Z",
    leagues: [LIGUE_1],
    uefa: [UCL],
    clubs: [
      { ...PSG, leagueId: LIGUE_1.id, level: 2000 },
      { ...LILLE, leagueId: LIGUE_1.id, level: 1800 },
    ],
    matches: [l1Match, ...uclMatches],
    levels: {},
  });
  const psgPool = europePool.clubs.find((c) => c.id === PSG.id);
  // 1 domestic + 2 league-phase + 3 knock-out UCL matches = 6 matches in the European pool
  assert.equal(psgPool.record.matches, 6);

  // expectedCompetitions & competitionSelf for Lille (Ligue 1 + UCL qualifying + UCL league phase + UCL knock-out):
  const lilleMatches = [l1Match, ...uclMatches.filter((m) => m.home.id === LILLE.id || m.away.id === LILLE.id)];
  const lilleBase = scopedScout.buildDossier({
    id: LILLE.id,
    season: "2026/2027",
    data: { matches: lilleMatches, fixtures: lilleMatches, appearances: [], teams: [PSG, LILLE, REAL, NICE], competitions: [LIGUE_1, UCL] },
    competitions: [LIGUE_1, UCL],
    league: LIGUE_1,
    cohort: null,
  });
  assert.deepEqual(
    scopedScout.expectedCompetitions(lilleBase).map((c) => [c.id, c.played]),
    [[LIGUE_1.id, 1], [UCL.id, 2]],
  );
  const localLille = scopedScout.competitionSelf(lilleBase, UCL.id);
  const rebasedLille = scopedScout.rebase(lilleBase, [whole], UCL.name);
  assert.deepEqual(localLille.record, rebasedLille.self.record);
  assert.deepEqual(
    localLille.rows.map((r) => r.match.id),
    ["m_lp2", "m_lp3"],
  );

  // Club eliminated in UCL qualifying and playing Europa League league phase:
  // UCL is excluded from expectedCompetitions; Ligue 1 and Europa League remain.
  const uelMatch = makeMatch("m_uel1", UEL, NICE, NANTES, 2, 1, "2026-09-24", { xg: [1.7, 0.9], roundName: "1", hasPlayoff: false });
  const niceDom = makeMatch("m_dom2", LIGUE_1, NICE, PSG, 1, 2, "2026-08-30", { xg: [1.0, 1.9], roundName: "2" });
  const niceMatches = [
    niceDom,
    ...uclMatches.filter((m) => m.home.id === NICE.id || m.away.id === NICE.id),
    uelMatch,
  ];
  const niceBase = scopedScout.buildDossier({
    id: NICE.id,
    season: "2026/2027",
    data: { matches: niceMatches, fixtures: niceMatches, appearances: [], teams: [NICE, PSG, LILLE, QUAL_A, NANTES], competitions: [LIGUE_1, UCL, UEL] },
    competitions: [LIGUE_1, UCL, UEL],
    league: LIGUE_1,
    cohort: null,
  });
  assert.deepEqual(
    scopedScout.expectedCompetitions(niceBase).map((c) => [c.id, c.played]),
    [[LIGUE_1.id, 1], [UEL.id, 1]],
  );

  // Club whose only matches in DB are UCL qualifying rounds (no domestic league):
  // buildDossier falls back gracefully without emptying self.rows.
  const qualOnlyMatches = uclMatches.filter((m) => m.home.id === QUAL_A.id || m.away.id === QUAL_A.id);
  const qualDossier = scopedScout.buildDossier({
    id: QUAL_A.id,
    season: "2026/2027",
    data: { matches: qualOnlyMatches, fixtures: qualOnlyMatches, appearances: [], teams: [QUAL_A, QUAL_B, NICE], competitions: [UCL] },
    competitions: [UCL],
    league: UCL,
    cohort: whole,
  });
  assert.equal(qualDossier.self.record.matches, 2);
  assert.equal(qualDossier.clubs.length, 1);
});
