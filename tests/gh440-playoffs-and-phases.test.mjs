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
  localizeStandingsStage,
  localizeStandingsGroup,
} from "../dashboard/frontend/src/services/competition-standings.js";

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
