/**
 * Failing-first tests for GH #440 / VI-226:
 * - Case 1 (FM-BK-1..FM-BK-8): Domestic playoff bracket parsing, deduplication, unlabelled sibling/return attachment,
 *   2-legged & Best-of-3 tie combining, multi-bracket splitting (Liga MX Apertura/Clausura, Serie B Play-offs/Barrage),
 *   round-less post-regular tree reconstruction (USL, CPL, MLS), and zero false positives on regular/split leagues.
 * - Case 2 (FM-PH-9): Multi-phase standings grouping, phase ordering, default active phase, and localized labels.
 * Written strictly BEFORE implementation per AGENTS.md testing discipline.
 */
import test from "node:test";
import assert from "node:assert/strict";
import {
  buildKnockoutBracket,
  bracketSides,
  domesticPlayoffBrackets,
  hasDomesticPlayoffs,
  knockoutBracketPrefix,
  knockoutStage,
} from "../dashboard/frontend/src/services/knockout-bracket.js";
import {
  standingsPhaseGroups,
  preferredOverallTables,
  localizeStandingsStage,
  localizeStandingsGroup,
} from "../dashboard/frontend/src/services/competition-standings.js";
import { tableRow } from "../dashboard/frontend/src/services/match-preview.js";

const team = (id, name) => ({ id, name });
const fx = (id, date, home, away, sh, sa, extra = {}) => ({
  id,
  date,
  status: sh != null && sa != null ? "finished" : "not_started",
  round_name: null,
  home_team: home,
  away_team: away,
  score_home: sh,
  score_away: sa,
  score_penalty_home: null,
  score_penalty_away: null,
  ...extra,
});

// ---------------------------------------------------------------------------
// Case 1 — Domestic Playoff Brackets
// ---------------------------------------------------------------------------

test("FM-BK-1: knockoutStage & prefix parse domestic prefixed knockout rounds without breaking existing rules", () => {
  assert.equal(knockoutStage("Apertura - Quarter-finals"), "quarter");
  assert.equal(knockoutStage("Apertura - Semi-finals"), "semi");
  assert.equal(knockoutStage("Clausura - Final"), "final");
  assert.equal(knockoutStage("Promotion Play-offs - Semi-finals"), "semi");
  assert.equal(knockoutStage("Relegation Play-out - Final"), "final");
  assert.equal(knockoutStage("Matchday 3"), null);
  assert.equal(knockoutStage("17"), null);
  assert.equal(knockoutBracketPrefix("Apertura - Quarter-finals"), "Apertura");
  assert.equal(knockoutBracketPrefix("Clausura - Final"), "Clausura");
  assert.equal(knockoutBracketPrefix("1/2"), "");
  // Codex P2 (PRRT_kwDOVectBM7ATngE): singular hyphenated round names must NOT be split into bogus prefixes
  assert.equal(knockoutBracketPrefix("Semi-final"), "");
  assert.equal(knockoutBracketPrefix("Semi-finals"), "");
  assert.equal(knockoutBracketPrefix("Quarter-final"), "");
  assert.equal(knockoutBracketPrefix("Quarter-finals"), "");
});

test("FM-BK-2: Liga MX 2026/27 deduplicates duplicate SF row and attaches unlabelled 2nd SF & return legs", () => {
  const mty = team("t1", "CF Monterrey"), ame = team("t2", "CF América");
  const tol = team("t3", "Deportivo Toluca FC"), atl = team("t4", "Atlas FC");
  const pac = team("t5", "CF Pachuca"), gdl = team("t6", "CD Guadalajara");
  const leo = team("t7", "Club León"), cru = team("t8", "CF Cruz Azul");

  const matches = [
    fx("r17", "2026-11-15", mty, ame, 1, 0, { round_name: "17" }),
    // 4 two-legged Quarter-finals
    fx("q1a", "2026-11-26", mty, ame, 0, 0, { round_name: "Apertura - Quarter-finals" }),
    fx("q1b", "2026-11-29", ame, mty, 0, 2, { round_name: "Apertura - Quarter-finals" }),
    fx("q2a", "2026-11-26", tol, atl, 2, 0, { round_name: "Apertura - Quarter-finals" }),
    fx("q2b", "2026-11-29", atl, tol, 2, 2, { round_name: "Apertura - Quarter-finals" }),
    fx("q3a", "2026-11-27", pac, gdl, 2, 1, { round_name: "Apertura - Quarter-finals" }),
    fx("q3b", "2026-11-30", gdl, pac, 4, 1, { round_name: "Apertura - Quarter-finals" }),
    fx("q4a", "2026-11-27", leo, cru, 0, 4, { round_name: "Apertura - Quarter-finals" }),
    fx("q4b", "2026-11-30", cru, leo, 2, 2, { round_name: "Apertura - Quarter-finals" }),
    // SF 1st leg WITH duplicate unlabelled row on same date!
    fx("s1a", "2026-12-03", tol, cru, 2, 1, { round_name: "Apertura - Semi-finals" }),
    fx("s1a_dup", "2026-12-03", tol, cru, 2, 1, { round_name: null }),
    // SF 2nd tie 1st leg unlabelled + both upcoming return legs unlabelled
    fx("s2a", "2026-12-04", mty, gdl, 0, 0, { round_name: null }),
    fx("s1b", "2026-12-06", cru, tol, null, null, { round_name: null }),
    fx("s2b", "2026-12-07", gdl, mty, null, null, { round_name: null }),
  ];

  assert.equal(hasDomesticPlayoffs(matches, {}), true);
  const brackets = domesticPlayoffBrackets(matches, {});
  assert.equal(brackets.length, 1);
  assert.equal(brackets[0].label, "Apertura");

  const built = buildKnockoutBracket(brackets[0].matches);
  assert.equal(built.rounds.length, 2);
  assert.equal(built.rounds[0].key, "quarter");
  assert.equal(built.rounds[0].matches.length, 4);
  assert.equal(built.rounds[1].key, "semi");
  assert.equal(built.rounds[1].matches.length, 2);

  // Toluca vs Cruz Azul must NOT double 2-1 into 4-2, and must hold 2 legs (finished + upcoming)
  const tolTie = built.rounds[1].matches.find((m) => m.home.includes("Toluca") || m.away.includes("Toluca"));
  assert.ok(tolTie);
  assert.equal(tolTie.legs.length, 2);
  assert.deepEqual(tolTie.legs[0].score, [2, 1]);
  assert.equal(tolTie.legs[1].status, "scheduled");
  assert.equal(tolTie.score, null);

  // Codex P2 (PRRT_kwDOVectBM7ATnf9): Monterrey vs Guadalajara (both legs unlabelled) must ALSO carry both legs!
  const mtyTie = built.rounds[1].matches.find((m) => m.home.includes("Monterrey") || m.away.includes("Monterrey"));
  assert.ok(mtyTie);
  assert.equal(mtyTie.legs.length, 2);
  assert.deepEqual(mtyTie.legs[0].score, [0, 0]);
  assert.equal(mtyTie.legs[1].status, "scheduled");
  assert.equal(mtyTie.score, null);
});

test("FM-BK-2b: EFL Championship 2025/26 attaches unlabelled 2nd semi-final tie to build full connected bracket", () => {
  const hull = team("h", "Hull City AFC"), mill = team("m", "Millwall FC");
  const boro = team("b", "Middlesbrough FC"), soton = team("s", "Southampton FC");
  const matches = [
    fx("r46", "2026-05-02", hull, mill, 1, 1, { round_name: "46" }),
    fx("sf1a", "2026-05-08", hull, mill, 0, 0, { round_name: "1/2" }),
    fx("sf2a", "2026-05-09", boro, soton, 0, 0, { round_name: null }),
    fx("sf1b", "2026-05-11", mill, hull, 0, 2, { round_name: "1/2" }),
    fx("sf2b", "2026-05-12", soton, boro, 1, 1, { round_name: null, score_penalty_home: 3, score_penalty_away: 4 }),
    fx("fin", "2026-05-23", hull, boro, 1, 0, { round_name: "final" }),
  ];

  const brackets = domesticPlayoffBrackets(matches, {});
  assert.equal(brackets.length, 1);
  const built = buildKnockoutBracket(brackets[0].matches);
  assert.equal(built.connected, true);
  assert.equal(built.rounds.length, 2);
  assert.equal(built.rounds[0].matches.length, 2);
  const sides = bracketSides(built);
  assert.ok(sides);
  assert.equal(sides.champion, "Hull City AFC");
});

test("FM-BK-3 & FM-BK-5: Serie B 2025/26 splits promotion Play-offs (1/4->1/2->2-leg final) from disjoint Play-out Barrage", () => {
  const mod = team("t1", "Modena"), juv = team("t2", "Juve Stabia"), cat = team("t3", "US Catanzaro"), ave = team("t4", "Avellino");
  const mon = team("t5", "AC Monza"), pal = team("t6", "Palermo FC");
  const bar = team("t7", "SSC Bari"), sud = team("t8", "FC Südtirol");

  const matches = [
    fx("r38", "2026-05-08", mon, pal, 1, 0, { round_name: "38" }),
    fx("q1", "2026-05-12", mod, juv, 0, 1, { round_name: "1/4" }),
    fx("q2", "2026-05-12", cat, ave, 3, 0, { round_name: "1/4" }),
    fx("po1", "2026-05-15", bar, sud, 0, 0, { round_name: "final" }),
    fx("s1a", "2026-05-16", juv, mon, 2, 2, { round_name: "1/2" }),
    fx("s2a", "2026-05-17", cat, pal, 3, 0, { round_name: "1/2" }),
    fx("s1b", "2026-05-19", mon, juv, 2, 1, { round_name: "1/2" }),
    fx("s2b", "2026-05-20", pal, cat, 2, 0, { round_name: "1/2" }),
    fx("po2", "2026-05-22", sud, bar, 0, 0, { round_name: "final" }),
    fx("f1", "2026-05-24", cat, mon, 0, 2, { round_name: "final" }),
    fx("f2", "2026-05-29", mon, cat, 0, 2, { round_name: "final", score_penalty_home: 5, score_penalty_away: 4 }),
  ];

  const brackets = domesticPlayoffBrackets(matches, {});
  assert.equal(brackets.length, 2);
  // First bracket: Promotion Play-offs with 1/4 play-in (Barrages) -> connected 1/2 -> 2-legged final (NOT 2 separate finals!)
  const promo = buildKnockoutBracket(brackets[0].matches);
  assert.equal(promo.preliminary?.matches?.length, 2);
  assert.equal(promo.connected, true);
  assert.deepEqual(promo.rounds.map((r) => [r.key, r.matches.length]), [["semi", 2], ["final", 1]]);
  assert.equal(promo.rounds[1].matches[0].legs.length, 2);
  // Second bracket: Disjoint Play-out Barrage with its own 2-legged final
  const playout = buildKnockoutBracket(brackets[1].matches);
  assert.deepEqual(playout.rounds.map((r) => [r.key, r.matches.length]), [["final", 1]]);
  assert.equal(playout.rounds[0].matches[0].legs.length, 2);
});

test("FM-BK-5b: Liga MX 2025/26 splits unprefixed chronological Apertura (Dec) and Clausura (May) brackets", () => {
  const a = team("a", "Club A"), b = team("b", "Club B"), c = team("c", "Club C"), d = team("d", "Club D");
  const matches = [
    // Apertura Dec 2025
    fx("as1", "2025-12-03", a, b, 2, 0, { round_name: "1/2" }),
    fx("as2", "2025-12-06", b, a, 1, 1, { round_name: "1/2" }),
    fx("as3", "2025-12-04", c, d, 1, 0, { round_name: "1/2" }),
    fx("as4", "2025-12-07", d, c, 0, 2, { round_name: "1/2" }),
    fx("af1", "2025-12-11", a, c, 1, 0, { round_name: "final" }),
    fx("af2", "2025-12-14", c, a, 0, 1, { round_name: "final" }),
    // Clausura May 2026 (>45 days later)
    fx("cs1", "2026-05-14", a, d, 3, 1, { round_name: "1/2" }),
    fx("cs2", "2026-05-17", d, a, 0, 1, { round_name: "1/2" }),
    fx("cs3", "2026-05-15", b, c, 2, 1, { round_name: "1/2" }),
    fx("cs4", "2026-05-18", c, b, 0, 0, { round_name: "1/2" }),
    fx("cf1", "2026-05-21", a, b, 2, 2, { round_name: "final" }),
    fx("cf2", "2026-05-24", b, a, 1, 2, { round_name: "final" }),
  ];

  const brackets = domesticPlayoffBrackets(matches, {});
  assert.equal(brackets.length, 2);
  for (const br of brackets) {
    const built = buildKnockoutBracket(br.matches);
    assert.equal(built.connected, true);
    assert.deepEqual(built.rounds.map((r) => [r.key, r.matches.length]), [["semi", 2], ["final", 1]]);
  }
});

test("FM-BK-6: USL 2026 & CPL 2026 reconstruct post-regular unlabelled knockout trees deterministically", () => {
  // CPL 2026: 4 clubs finish round '28', then 2 two-legged semis + 1 final all with round_name: null
  const c1 = team("c1", "Cavalry FC"), c2 = team("c2", "Supra"), c3 = team("c3", "Atlético Ottawa"), c4 = team("c4", "Forge FC");
  const cpl = [
    fx("reg1", "2026-10-25", c1, c2, 1, 0, { round_name: "28" }),
    fx("reg2", "2026-10-25", c3, c4, 2, 1, { round_name: "28" }),
    fx("po1", "2026-11-01", c3, c4, 2, 2),
    fx("po2", "2026-11-01", c2, c1, 2, 1),
    fx("po3", "2026-11-07", c1, c2, 2, 0),
    fx("po4", "2026-11-07", c4, c3, 2, 3),
    fx("po5", "2026-11-21", c1, c3, 3, 2),
  ];
  assert.equal(hasDomesticPlayoffs(cpl, {}), true);
  const cplBrackets = domesticPlayoffBrackets(cpl, {});
  assert.equal(cplBrackets.length, 1);
  const cplBuilt = buildKnockoutBracket(cplBrackets[0].matches);
  assert.equal(cplBuilt.connected, true);
  assert.deepEqual(cplBuilt.rounds.map((r) => [r.key, r.matches.length]), [["semi", 2], ["final", 1]]);
  assert.equal(bracketSides(cplBuilt).champion, "Cavalry FC");
});

test("FM-BK-4 & FM-BK-6b: MLS 2026 round-less Best-of-3 Round 1 + QF + SF placeholders reconstructs bracket", () => {
  // 8 clubs with 2 regular games each, then Round 1 Bo3 (4 ties -> 2 ties -> 1 tie, or QF + SF placeholders)
  const teams = Array.from({ length: 8 }, (_, i) => team(`m${i + 1}`, `Club ${i + 1}`));
  const matches = [];
  // Regular season (all clubs play 2 games in Sep-Oct)
  for (let i = 0; i < 8; i += 2) {
    matches.push(fx(`reg_a_${i}`, "2026-09-10", teams[i], teams[i + 1], 1, 0));
    matches.push(fx(`reg_b_${i}`, "2026-10-10", teams[i + 1], teams[i], 0, 1));
  }
  // Post-season QF wave (Best-of-3 on tie 0, 2-0 sweep on ties 1..3)
  matches.push(fx("qf0_1", "2026-11-01", teams[0], teams[1], 2, 0));
  matches.push(fx("qf0_2", "2026-11-05", teams[1], teams[0], 1, 0));
  matches.push(fx("qf0_3", "2026-11-09", teams[0], teams[1], 2, 1));
  matches.push(fx("qf1_1", "2026-11-01", teams[2], teams[3], 2, 0));
  matches.push(fx("qf1_2", "2026-11-05", teams[3], teams[2], 0, 1));
  matches.push(fx("qf2_1", "2026-11-02", teams[4], teams[5], 3, 1));
  matches.push(fx("qf2_2", "2026-11-06", teams[5], teams[4], 1, 2));
  matches.push(fx("qf3_1", "2026-11-02", teams[6], teams[7], 1, 0));
  matches.push(fx("qf3_2", "2026-11-06", teams[7], teams[6], 0, 2));
  // SF wave with Winner QF placeholders (upcoming)
  matches.push(fx("sf1", "2026-11-16", teams[0], teams[2], 2, 1));
  matches.push(fx("sf2", "2026-11-16", team("w3", "Winner QF 3"), team("w4", "Winner QF 4"), null, null));

  const standings = {
    source: "SportScore",
    tables: [{ name: "East", rows: teams.map((t, i) => ({ id: t.id, name: t.name, played: 2, position: i + 1, points: 6 - i })) }],
  };
  assert.equal(hasDomesticPlayoffs(matches, {}, { standings }), true);
  const brackets = domesticPlayoffBrackets(matches, {}, { standings });
  assert.equal(brackets.length, 1);
  const built = buildKnockoutBracket(brackets[0].matches);
  assert.deepEqual(built.rounds.map((r) => [r.key, r.matches.length]), [["quarter", 4], ["semi", 2]]);
  const bo3Tie = built.rounds[0].matches.find((m) => m.legs?.length === 3);
  assert.ok(bo3Tie, "Best-of-3 tie must preserve all 3 games");
  assert.deepEqual(bo3Tie.score, [2, 1]);
  assert.equal(bo3Tie.seriesFormat, "bo3");
});

test("Codex P2 (PRRT_kwDOVectBM7ATnf_): MLS Round 1 all-sweep (2-0) stays Best-of-3 via competitionId", () => {
  // 16 clubs finish 2 regular games, then 8 Round-1 ties all finish 2-0 with NO Game 3s, 4 QF, 2 SF, 1 Final
  const clubs = Array.from({ length: 16 }, (_, i) => team(`s${i + 1}`, `MLS ${i + 1}`));
  const matches = [];
  for (let i = 0; i < 16; i += 2) {
    matches.push(fx(`rg1_${i}`, "2026-09-10", clubs[i], clubs[i + 1], 1, 0));
    matches.push(fx(`rg2_${i}`, "2026-10-10", clubs[i + 1], clubs[i], 0, 1));
  }
  // 8 Round-1 sweeps (scores 3-0 and 1-0 -> must display 2-0 series, NOT 4-0 aggregate!)
  for (let i = 0; i < 8; i++) {
    matches.push(fx(`r1a_${i}`, "2026-11-01", clubs[i * 2], clubs[i * 2 + 1], 3, 0));
    matches.push(fx(`r1b_${i}`, "2026-11-05", clubs[i * 2 + 1], clubs[i * 2], 0, 1));
  }
  // 4 QF
  for (let i = 0; i < 4; i++) {
    matches.push(fx(`qf_${i}`, "2026-11-14", clubs[i * 4], clubs[i * 4 + 2], 2, 1));
  }
  // 2 SF + 1 Final
  matches.push(fx("sf_0", "2026-11-21", clubs[0], clubs[4], 1, 0));
  matches.push(fx("sf_1", "2026-11-21", clubs[8], clubs[12], 2, 0));
  matches.push(fx("fin", "2026-11-28", clubs[0], clubs[8], 2, 1));

  const standings = {
    source: "SportScore",
    tables: [{ name: "East", rows: clubs.map((c, i) => ({ id: c.id, name: c.name, played: 2, position: i + 1, points: 6 })) }],
  };
  const brackets = domesticPlayoffBrackets(matches, {}, { standings, competitionId: "l_0eg6C9" });
  assert.equal(brackets.length, 1);
  const built = buildKnockoutBracket(brackets[0].matches);
  const r16 = built.rounds.find((r) => r.key === "round16");
  assert.ok(r16 && r16.matches.length === 8);
  assert.equal(r16.matches[0].seriesFormat, "bo3");
  assert.deepEqual(r16.matches[0].score, [2, 0]);
});

test("FM-BK-7: split round-robin pools (Veikkausliiga) and plain leagues MUST NOT trigger false playoff brackets", () => {
  // 6 clubs finish round 22, then play a 5-round round-robin split pool (every club faces 5 distinct opponents!)
  const clubs = Array.from({ length: 6 }, (_, i) => team(`f${i}`, `Finn ${i}`));
  const matches = [
    fx("r22a", "2026-09-10", clubs[0], clubs[1], 1, 0, { round_name: "22" }),
    fx("r22b", "2026-09-10", clubs[2], clubs[3], 1, 0, { round_name: "22" }),
    fx("r22c", "2026-09-10", clubs[4], clubs[5], 1, 0, { round_name: "22" }),
  ];
  // Round-robin split matches (all 15 pairs across 5 dates)
  let id = 0;
  for (let i = 0; i < 6; i++) {
    for (let j = i + 1; j < 6; j++) {
      id++;
      matches.push(fx(`rr_${id}`, `2026-10-${String(1 + (id % 25)).padStart(2, "0")}`, clubs[i], clubs[j], 1, 0));
    }
  }
  assert.equal(hasDomesticPlayoffs(matches, {}), false);
  assert.deepEqual(domesticPlayoffBrackets(matches, {}), []);

  // Plain regular league mid-season
  const plain = [
    fx("p1", "2026-09-01", clubs[0], clubs[1], 2, 1, { round_name: "1" }),
    fx("p2", "2026-09-08", clubs[1], clubs[2], 0, 0, { round_name: "2" }),
  ];
  assert.equal(hasDomesticPlayoffs(plain, {}), false);
});

// ---------------------------------------------------------------------------
// Case 2 — Multi-Phase Standings Grouping & Localization
// ---------------------------------------------------------------------------

test("FM-PH-9: standingsPhaseGroups groups multi-phase tables cleanly and omits phase switcher on single-phase leagues", () => {
  // Single-phase (no stage): 1 group, hasPhases = false
  const single = standingsPhaseGroups([{ name: "East", rows: [] }, { name: "West", rows: [] }]);
  assert.equal(single.hasPhases, false);
  assert.equal(single.phases.length, 1);

  // Veikkausliiga split: playoffs (2 tables) + regular (1 table)
  const split = standingsPhaseGroups([
    { stage: "playoffs", name: "Title Play-offs", rows: [{ id: "a" }] },
    { stage: "playoffs", name: "Relegation Play-offs", rows: [{ id: "b" }] },
    { stage: "regular", name: "", rows: [{ id: "a" }, { id: "b" }] },
  ]);
  assert.equal(split.hasPhases, true);
  assert.deepEqual(split.phases.map((p) => [p.stage, p.tables.length]), [["playoffs", 2], ["regular", 1]]);

  // Primera A: playoffs (2 tables) + clausura (1) + apertura (1)
  const primera = standingsPhaseGroups([
    { stage: "playoffs", name: "Group 1", rows: [] },
    { stage: "playoffs", name: "Group 2", rows: [] },
    { stage: "clausura", name: "", rows: [] },
    { stage: "apertura", name: "", rows: [] },
  ]);
  assert.equal(primera.hasPhases, true);
  assert.deepEqual(primera.phases.map((p) => p.stage), ["playoffs", "clausura", "apertura"]);

  // Localization helper maps canonical stage/group tokens cleanly using t()
  const mockT = (k, p) => {
    const map = {
      "competitions.phase.regular": "Saison régulière",
      "competitions.phase.playoffs": "Playoffs",
      "competitions.phase.apertura": "Ouverture",
      "competitions.phase.clausura": "Clôture",
      "competitions.splitGroup.titlePlayoffs": "Groupe Championnat",
      "competitions.splitGroup.relegationPlayoffs": "Groupe Relégation",
      "competitions.splitGroup.europePlayoffs": "Groupe Europe",
    };
    return map[k] || k;
  };
  assert.equal(localizeStandingsStage("regular", mockT), "Saison régulière");
  assert.equal(localizeStandingsStage("playoffs", mockT), "Playoffs");
  assert.equal(localizeStandingsStage("apertura", mockT), "Ouverture");
  assert.equal(localizeStandingsStage("clausura", mockT), "Clôture");
  assert.equal(localizeStandingsGroup("Title Play-offs", mockT), "Groupe Championnat");
  assert.equal(localizeStandingsGroup("Relegation Play-offs", mockT), "Groupe Relégation");
  assert.equal(localizeStandingsGroup("Relegation Playoffs", mockT), "Groupe Relégation");
  assert.equal(localizeStandingsGroup("East", mockT), "East");
});

// ---------------------------------------------------------------------------
// Adversarial Hardening Regression Tests (PR #442)
// ---------------------------------------------------------------------------

test("Adv #1: stray unlabelled postponed match or 1->1 chain after final regular round MUST NOT create a fake bracket", () => {
  const a = team("a", "Club A"), b = team("b", "Club B"), c = team("c", "Club C");
  // Single postponed 1-leg unlabelled game after J34
  const singlePostponed = [
    fx("r34", "2026-05-15", a, b, 1, 0, { round_name: "34" }),
    fx("post1", "2026-05-20", a, c, 2, 1, { round_name: null }),
  ];
  assert.equal(hasDomesticPlayoffs(singlePostponed, {}), false);

  // Two unlabelled postponed games forming a 1->1 chain (Club A plays twice)
  const chainPostponed = [
    fx("r34", "2026-05-15", a, b, 1, 0, { round_name: "34" }),
    fx("post1", "2026-05-20", a, b, 1, 0, { round_name: null }),
    fx("post2", "2026-05-25", a, c, 2, 0, { round_name: null }),
  ];
  assert.equal(hasDomesticPlayoffs(chainPostponed, {}), false);
});

test("Adv #8: Liga MX Apertura unlabelled return legs still attach after Clausura regular rounds exist", () => {
  const mty = team("t1", "CF Monterrey"), ame = team("t2", "CF América");
  const tol = team("t3", "Deportivo Toluca FC"), atl = team("t4", "Atlas FC");
  const pac = team("t5", "CF Pachuca"), gdl = team("t6", "CD Guadalajara");
  const leo = team("t7", "Club León"), cru = team("t8", "CF Cruz Azul");

  const matches = [
    fx("q1a", "2026-11-26", mty, ame, 0, 0, { round_name: "Apertura - Quarter-finals" }),
    fx("q1b", "2026-11-29", ame, mty, 0, 2, { round_name: "Apertura - Quarter-finals" }),
    fx("q2a", "2026-11-26", tol, atl, 2, 0, { round_name: "Apertura - Quarter-finals" }),
    fx("q2b", "2026-11-29", atl, tol, 2, 2, { round_name: "Apertura - Quarter-finals" }),
    fx("q3a", "2026-11-27", pac, gdl, 2, 1, { round_name: "Apertura - Quarter-finals" }),
    fx("q3b", "2026-11-30", gdl, pac, 4, 1, { round_name: "Apertura - Quarter-finals" }),
    fx("q4a", "2026-11-27", leo, cru, 0, 4, { round_name: "Apertura - Quarter-finals" }),
    fx("q4b", "2026-11-30", cru, leo, 2, 2, { round_name: "Apertura - Quarter-finals" }),
    fx("s1a", "2026-12-03", tol, cru, 2, 1, { round_name: "Apertura - Semi-finals" }),
    fx("s2a", "2026-12-04", mty, gdl, 0, 0, { round_name: null }),
    fx("s1b", "2026-12-06", cru, tol, 1, 1, { round_name: null }),
    fx("s2b", "2026-12-07", gdl, mty, 1, 2, { round_name: null }),
    // Clausura regular rounds played months later MUST NOT break Apertura unlabelled attachment!
    fx("cl1", "2027-01-10", mty, tol, 1, 1, { round_name: "1" }),
    fx("cl2", "2027-01-17", cru, gdl, 2, 0, { round_name: "2" }),
  ];

  const brackets = domesticPlayoffBrackets(matches, {});
  assert.equal(brackets.length, 1);
  const built = buildKnockoutBracket(brackets[0].matches);
  const semi = built.rounds.find((r) => r.key === "semi");
  assert.equal(semi.matches.length, 2);
  assert.ok(semi.matches.every((m) => m.legs.length === 2));
});

test("Adv #9 & #10: MLS SF + Final placeholders split across waves and 1-0 Bo3 stays scheduled", () => {
  const clubs = Array.from({ length: 8 }, (_, i) => team(`m${i + 1}`, `MLS ${i + 1}`));
  const matches = [];
  for (let i = 0; i < 8; i += 2) {
    matches.push(fx(`rg1_${i}`, "2026-09-10", clubs[i], clubs[i + 1], 1, 0));
    matches.push(fx(`rg2_${i}`, "2026-10-10", clubs[i + 1], clubs[i], 0, 1));
  }
  // 4 QF ties (all real teams)
  matches.push(fx("qf0", "2026-12-05", clubs[0], clubs[1], 2, 1));
  matches.push(fx("qf1", "2026-12-05", clubs[2], clubs[3], 1, 0));
  matches.push(fx("qf2", "2026-12-06", clubs[4], clubs[5], 3, 1));
  matches.push(fx("qf3", "2026-12-06", clubs[6], clubs[7], 0, 2));
  // 2 SF placeholders (Dec 11) + 1 Final placeholder (Dec 19) -> > 4 days apart!
  matches.push(fx("sf1", "2026-12-11", team("w1", "Winner QF 1"), team("w2", "Winner QF 2"), null, null));
  matches.push(fx("sf2", "2026-12-11", team("w3", "Winner QF 3"), team("w4", "Winner QF 4"), null, null));
  matches.push(fx("fin", "2026-12-19", team("ws1", "Winner SF 1"), team("ws2", "Winner SF 2"), null, null));

  const standings = {
    source: "SportScore",
    tables: [{ name: "East", rows: clubs.map((c, i) => ({ id: c.id, name: c.name, played: 2, position: i + 1, points: 6 })) }],
  };
  const brackets = domesticPlayoffBrackets(matches, {}, { standings, competitionId: "l_0eg6C9" });
  assert.equal(brackets.length, 1);
  const built = buildKnockoutBracket(brackets[0].matches);
  assert.deepEqual(
    built.rounds.map((r) => [r.key, r.matches.length]),
    [["quarter", 4], ["semi", 2], ["final", 1]],
  );

  // Adv #10: MLS Round 1 Bo3 with only Game 1 finished (1-0) must stay scheduled (NOT finished!)
  const clubs16 = Array.from({ length: 16 }, (_, i) => team(`b${i + 1}`, `Club ${i + 1}`));
  const bo3Matches = [];
  for (let i = 0; i < 16; i += 2) {
    bo3Matches.push(fx(`br1_${i}`, "2026-09-10", clubs16[i], clubs16[i + 1], 1, 0));
    bo3Matches.push(fx(`br2_${i}`, "2026-10-10", clubs16[i + 1], clubs16[i], 0, 1));
  }
  for (let i = 0; i < 8; i++) {
    // Only Game 1 played for tie 0; ties 1..7 have 2 games
    bo3Matches.push(fx(`g1_${i}`, "2026-11-01", clubs16[i * 2], clubs16[i * 2 + 1], 2, 0));
    if (i > 0) bo3Matches.push(fx(`g2_${i}`, "2026-11-05", clubs16[i * 2 + 1], clubs16[i * 2], 0, 1));
  }
  for (let i = 0; i < 4; i++) {
    bo3Matches.push(fx(`bqf_${i}`, "2026-11-15", team(`qha_${i}`, `Winner R1 ${i * 2 + 1}`), team(`qhb_${i}`, `Winner R1 ${i * 2 + 2}`), null, null));
  }
  bo3Matches.push(fx("bsf1", "2026-11-22", team("s1", "Winner QF 1"), team("s2", "Winner QF 2"), null, null));
  bo3Matches.push(fx("bsf2", "2026-11-22", team("s3", "Winner QF 3"), team("s4", "Winner QF 4"), null, null));
  const st16 = {
    source: "SportScore",
    tables: [{ name: "East", rows: clubs16.map((c, i) => ({ id: c.id, name: c.name, played: 2, position: i + 1, points: 6 })) }],
  };
  const bo3Br = domesticPlayoffBrackets(bo3Matches, {}, { standings: st16, competitionId: "l_0eg6C9" });
  const bo3Built = buildKnockoutBracket(bo3Br[0].matches);
  const tie0 = bo3Built.rounds.find((r) => r.key === "round16").matches.find((m) => m.home === "Club 1");
  assert.equal(tie0.seriesFormat, "bo3");
  assert.equal(tie0.status, "scheduled");
  assert.equal(tie0.score, null);
});

test("Adv #11: strict prefix whitelisting accepts space-separated prefixes and rejects Qualifying/Group/1/4-final", () => {
  assert.equal(knockoutStage("Apertura Final"), "final");
  assert.equal(knockoutBracketPrefix("Apertura Final"), "Apertura");
  assert.equal(knockoutStage("Apertura Semi-final"), "semi");
  assert.equal(knockoutBracketPrefix("Apertura Semi-final"), "Apertura");
  assert.equal(knockoutStage("Promotion Play-offs - Semi-final"), "semi");
  assert.equal(knockoutBracketPrefix("Promotion Play-offs - Semi-final"), "Promotion Play-offs");
  for (const bad of ["Qualifying - Final", "Preliminary - Final", "Group Stage - Final", "1/4-final"]) {
    assert.equal(knockoutStage(bad), null, `expected null stage for ${bad}`);
    assert.equal(knockoutBracketPrefix(bad), "", `expected empty prefix for ${bad}`);
  }
});

test("Adv #12 & #13: in-progress Serie B splits Play-out without fracturing Promotion; partial bracket skips Barrages", () => {
  const mod = team("t1", "Modena"), juv = team("t2", "Juve Stabia"), cat = team("t3", "US Catanzaro"), ave = team("t4", "Avellino");
  const mon = team("t5", "AC Monza"), pal = team("t6", "Palermo FC");
  const bar = team("t7", "SSC Bari"), sud = team("t8", "FC Südtirol");

  // In-progress Serie B: Promotion has 1/4 + 1/2 (NO Promotion final yet), Play-out already has final!
  const inProgress = [
    fx("q1", "2026-05-12", mod, juv, 0, 1, { round_name: "1/4" }),
    fx("q2", "2026-05-12", cat, ave, 3, 0, { round_name: "1/4" }),
    fx("po1", "2026-05-15", bar, sud, 0, 0, { round_name: "final" }),
    fx("s1a", "2026-05-16", juv, mon, 2, 2, { round_name: "1/2" }),
    fx("s2a", "2026-05-17", cat, pal, 3, 0, { round_name: "1/2" }),
    fx("po2", "2026-05-22", sud, bar, 1, 0, { round_name: "final" }),
  ];
  const brackets = domesticPlayoffBrackets(inProgress, {});
  assert.equal(brackets.length, 2);
  const promo = buildKnockoutBracket(brackets[0].matches);
  assert.equal(promo.preliminary?.matches?.length, 2, "1/4 play-in with 2 advancing + 2 bye seeds folds to Barrages");
  assert.deepEqual(promo.rounds.map((r) => [r.key, r.matches.length]), [["semi", 2]]);
  const playout = buildKnockoutBracket(brackets[1].matches);
  assert.deepEqual(playout.rounds.map((r) => [r.key, r.matches.length]), [["final", 1]]);

  // Adv #13: partial bracket with 1 QF and 2 SF with placeholder teams (no bye teams) must NOT demote QF to Barrages
  const partial = buildKnockoutBracket([
    { key: "q1", date: "2026-05-01", home: "Club A", away: "Club B", roundName: "1/4", score: [2, 0], status: "finished" },
    { key: "s1", date: "2026-05-08", home: "Winner QF 1", away: "Winner QF 2", roundName: "1/2", score: null, status: "scheduled" },
    { key: "s2", date: "2026-05-08", home: "Winner QF 3", away: "Winner QF 4", roundName: "1/2", score: null, status: "scheduled" },
  ]);
  assert.equal(partial.preliminary, null);
  assert.deepEqual(partial.rounds.map((r) => r.key), ["quarter", "semi"]);
});

test("Adv #16: preferredOverallTables & match-preview tableRow pick overall rank before split playoff mini-tables", () => {
  const veikkaus = {
    source: "SportScore",
    tables: [
      { stage: "playoffs", name: "Title Play-offs", rows: [{ id: "t_kups", name: "KuPS", position: 1, points: 64 }] },
      { stage: "playoffs", name: "Relegation Play-offs", rows: [{ id: "t_lahti", name: "FC Lahti", position: 1, points: 34 }] },
      { stage: "regular", name: "", rows: [{ id: "t_kups", name: "KuPS", position: 1, points: 45 }, { id: "t_lahti", name: "FC Lahti", position: 7, points: 25 }] },
    ],
  };
  const ordered = preferredOverallTables(veikkaus.tables);
  assert.equal(ordered[0].stage, "regular");
  const lahti = tableRow(veikkaus, "t_lahti");
  assert.equal(lahti.position, 7, "FC Lahti must report 7th overall, NOT 1st from Relegation Play-offs");

  const primera = {
    source: "SportScore",
    tables: [
      { stage: "playoffs", name: "Group 1", rows: [{ id: "t_mil", name: "Millonarios", position: 1, points: 6 }] },
      { stage: "clausura", name: "", rows: [{ id: "t_mil", name: "Millonarios", position: 4, points: 31 }] },
      { stage: "apertura", name: "", rows: [{ id: "t_mil", name: "Millonarios", position: 12, points: 19 }] },
    ],
  };
  const mil = tableRow(primera, "t_mil");
  assert.equal(mil.position, 4, "Primera A must pick Clausura (4th) ahead of Apertura (12th) and Playoffs (1st)");
});

test("Live-sweep guard: mid-season unlabelled preview with international break MUST NOT trigger false playoff bracket", () => {
  const clubs = Array.from({ length: 14 }, (_, i) => team(`g${i + 1}`, `Greek ${i + 1}`));
  // 14 clubs at played=12 with an upcoming fixture and an international break gap in preview (no round_name)
  const preview = [
    fx("m1", "2026-11-08", clubs[0], clubs[1], 1, 0),
    fx("m2", "2026-11-22", clubs[2], clubs[3], 2, 0),
    fx("m3", "2026-11-22", clubs[4], clubs[5], 1, 0),
    fx("m4", "2026-11-22", clubs[6], clubs[7], 3, 1),
    fx("m5", "2026-11-22", clubs[8], clubs[9], 2, 1),
    fx("m6", "2026-11-29", clubs[2], clubs[4], 1, 0),
    fx("m7", "2026-11-29", clubs[6], clubs[8], 2, 0),
    fx("m8", "2026-12-06", clubs[2], clubs[6], null, null),
  ];
  const st = {
    source: "SportScore",
    tables: [{ name: "", rows: clubs.map((c, i) => ({ id: c.id, name: c.name, played: 12, position: i + 1, points: 24 - i })) }],
  };
  assert.equal(hasDomesticPlayoffs(preview, {}, { standings: st }), false);
});
