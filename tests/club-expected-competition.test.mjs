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
const babel = requireLocal("next/dist/compiled/babel/core");
const preset = requireLocal("next/dist/compiled/babel/preset-react");
const commonjs = requireLocal("next/dist/compiled/babel/plugin-transform-modules-commonjs");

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
  const base = scout.buildDossier({
    id: PSG.id,
    season: "2026/2027",
    data,
    competitions,
    league,
    cohort: l1Cohort,
  });
  return { base, uclCohort };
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
