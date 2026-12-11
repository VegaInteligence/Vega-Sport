// Failing-first regression suite for GH #409 / VI-213:
// See docs/FAILURE_MODES_GH409_BUG_HUNT_SWEEP.md for documented failure modes BH-01..BH-09.
import test from "node:test";
import assert from "node:assert/strict";
import * as matchNav from "../dashboard/frontend/src/services/match-nav.js";
import * as matchdays from "../dashboard/frontend/src/services/competition-matchdays.js";
import * as homeUpcoming from "../dashboard/frontend/src/services/home-upcoming.js";
import * as homeInsights from "../dashboard/frontend/src/services/home-insights.js";
import * as matchLive from "../dashboard/frontend/src/services/match-live.js";
import * as matchTabs from "../dashboard/frontend/src/services/match-tabs.js";
import * as cupMatches from "../dashboard/frontend/src/services/cup-matches.js";
import * as knockout from "../dashboard/frontend/src/services/knockout-bracket.js";
import * as detailsClient from "../dashboard/frontend/src/i18n/details-client.js";
import * as fixturePages from "../dashboard/frontend/src/services/fixture-pages.js";
import detailsFr from "../dashboard/frontend/src/i18n/details-fr.js";

const tdFr = (key, vars) => detailsClient.translateDetail(detailsFr, key, vars);

// ===== BH-02: home-upcoming excludes postponed/canceled/abandoned/awarded =====
test("BH-02: Home ahead() excludes postponed/canceled/abandoned/awarded", () => {
  const NOW = Date.parse("2026-12-05T15:00:00Z");
  const FUTURE = Date.parse("2026-12-05T18:00:00Z");
  for (const status of ["postponed", "canceled", "abandoned", "awarded"]) {
    const rec = {
      fixture: { id: `m_${status}`, status, home_team: { id: "t1", name: "A" }, away_team: { id: "t2", name: "B" } },
      time: FUTURE,
      day: "2026-12-05",
      weight: 99,
    };
    assert.equal(homeUpcoming.ahead(rec, NOW), false, `ahead() must be false for status=${status}`);
    assert.equal(homeInsights.tickState(rec, NOW), null, `tickState() must be null for status=${status}`);
    const picked = homeUpcoming.chooseUpcoming({ billboard: [rec], now: NOW });
    assert.equal(picked.length, 0, `chooseUpcoming must never promote ${status} fixture`);
  }
});

// ===== BH-03 & BH-01b: liveFeed abandoned without kickoff =====
test("BH-03 & BH-01b: liveFeed omits kickoff on unplayed abandoned", () => {
  // 1. liveFeed for pre-kickoff abandoned (null score, null minute, empty events) must NOT show "Coup d’envoi"
  const unplayedAb = {
    status: "abandoned",
    minute: null,
    period: null,
    score: { home: null, away: null },
    events: [],
    families: { score: "live" },
  };
  const feed = matchLive.liveFeed(unplayedAb, { home: { id: "t1" }, away: { id: "t2" } });
  assert.equal(feed.some((r) => r.marker === "kickoff"), false, `Pre-kickoff abandoned must NOT emit Coup d’envoi row: ${JSON.stringify(feed)}`);
});

// ===== BH-05: UEFA Champions League mixed Qualifying + League Phase J1..J8 inference + anti-swap guard + Qualifications FR =====
test("BH-05: inferRounds infers UEFA League Phase J6..J8 alongside Qualifying, blocks postponed/reverse swap, and localizes Qualifying", () => {
  // 1. UEFA-style 36-club League Phase with Qualifying prefix (80 matches) + named J1..J5 (18 each) + unnamed J6..J8 (54 matches)
  const clubs = Array.from({ length: 36 }, (_, i) => ({ id: `t_u${i}`, name: `Club ${i}` }));
  const day = 86_400_000;
  const t0 = Date.parse("2026-09-15T19:00:00Z");
  const makeMatch = (id, hIdx, aIdx, ts, roundName) => ({
    id,
    date: new Date(ts).toISOString().slice(0, 10),
    timeUtc: new Date(ts).toISOString(),
    status: roundName ? "finished" : "not_started",
    home: clubs[hIdx],
    away: clubs[aIdx],
  });
  const roundMatches = [];
  const roundsMap = {};
  // Qualifying match in July involving two qualifying teams (some not in League Phase!)
  const q1 = {
    id: "m_q1",
    date: "2026-07-15",
    timeUtc: "2026-07-15T18:00:00Z",
    status: "finished",
    home: { id: "t_q_ext1", name: "Qual Ext 1" },
    away: { id: "t_q_ext2", name: "Qual Ext 2" },
  };
  roundMatches.push(q1);
  roundsMap[q1.id] = { name: "Qualifying", playoff: false };

  // Build 8 valid Swiss rounds of 18 disjoint pairs each
  const ids = Array.from({ length: 36 }, (_, i) => i);
  let ring = ids.slice(1);
  for (let r = 1; r <= 8; r++) {
    const order = [0, ...ring];
    for (let i = 0; i < 18; i++) {
      const m = makeMatch(`m_ucl_${r}_${i}`, order[i], order[35 - i], t0 + r * 14 * day + i * 60_000, r <= 5 ? String(r) : null);
      roundMatches.push(m);
      if (r <= 5) roundsMap[m.id] = { name: String(r), playoff: false };
    }
    ring = [ring.at(-1), ...ring.slice(0, -1)];
  }
  const built = matchNav.navRounds({ matches: roundMatches, rounds: roundsMap });
  const regNums = built.filter((g) => /^\d+$/.test(g.name)).map((g) => Number(g.name));
  assert.deepEqual(regNums, [1, 2, 3, 4, 5, 6, 7, 8], `UEFA League Phase must infer J6..J8 alongside Qualifying, got ${JSON.stringify(regNums)}`);
  assert.ok(built.some((g) => g.name === "Qualifying"), "Qualifying stage must be preserved");
  assert.equal(built.reduce((s, g) => s + g.matches.length, 0), 1 + 8 * 18, "All Qualifying + 8 League Phase rounds must be retained in MatchNav");

  // 2. Astra #5: 4-club league where J1 C-D is postponed AFTER J4 D-C (both C-D and D-C unnamed in rest, J2 & J3 complete)
  const T = ["A", "B", "C", "D"].map((x) => ({ id: `t_${x}`, name: `Club ${x}` }));
  const mk = (id, hi, ai, iso, r) => ({
    id,
    date: iso.slice(0, 10),
    timeUtc: iso,
    status: r ? "finished" : "not_started",
    home: T[hi],
    away: T[ai],
  });
  const swapMatches = [
    mk("j1_ab", 0, 1, "2026-08-01T15:00:00Z", "1"),
    mk("j2_ac", 0, 2, "2026-08-08T15:00:00Z", "2"),
    mk("j2_bd", 1, 3, "2026-08-08T17:00:00Z", "2"),
    mk("j3_ad", 0, 3, "2026-08-15T15:00:00Z", "3"),
    mk("j3_bc", 1, 2, "2026-08-15T17:00:00Z", "3"),
    // J4 scheduled Aug 22 (reverse fixtures B-A and D-C), while postponed J1 C-D is rescheduled to Aug 29!
    mk("j4_ba", 1, 0, "2026-08-22T15:00:00Z", null),
    mk("j4_dc", 3, 2, "2026-08-22T17:00:00Z", null),
    mk("j1_cd_postponed", 2, 3, "2026-08-29T15:00:00Z", null),
  ];
  const swapRounds = {
    j1_ab: { name: "1", playoff: false },
    j2_ac: { name: "2", playoff: false },
    j2_bd: { name: "2", playoff: false },
    j3_ad: { name: "3", playoff: false },
    j3_bc: { name: "3", playoff: false },
  };
  const swapOut = matchNav.inferRounds(matchdays.matchdayGroups(swapMatches, swapRounds));
  const j1 = swapOut.find((g) => g.key === "regular:1");
  const j4 = swapOut.find((g) => g.key === "regular:4");
  assert.deepEqual(
    j1.matches.map((m) => m.id),
    ["j1_ab", "j1_cd_postponed"],
    `J1 must receive its true postponed leg C-D, not J4 reverse D-C: ${JSON.stringify(j1.matches.map((m) => m.id))}`,
  );
  assert.deepEqual(
    j4.matches.map((m) => m.id),
    ["j4_ba", "j4_dc"],
    `J4 must keep its true matches B-A and D-C: ${JSON.stringify(j4?.matches?.map((m) => m.id))}`,
  );

  // 3. Qualifying localization in French
  assert.equal(matchdays.roundLabel("Qualifying"), "Qualifications");
  assert.equal(detailsClient.localizeRoundLabel("Qualifying", tdFr, "fr-FR"), "Qualifications");
});

// ===== BH-06: defaultMatchday resists advance J23 hijack & matchdayGroups falls back to fixture round_name =====
test("BH-06: defaultMatchday picks in-progress J15 over sparse advance J23, and matchdayGroups falls back to match.round_name", () => {
  const NOW = Date.parse("2026-12-05T20:00:00Z");
  const groups = [
    {
      key: "regular:15",
      name: "15",
      playoff: false,
      matches: [
        { id: "m15_1", status: "finished", time_utc: "2026-12-04T20:00:00Z" },
        { id: "m15_2", status: "not_started", time_utc: "2026-12-06T15:00:00Z" },
      ],
    },
    {
      key: "regular:23",
      name: "23",
      playoff: false,
      matches: [
        { id: "m23_1", status: "finished", time_utc: "2026-12-05T18:00:00Z" },
        { id: "m23_2", status: "not_started", time_utc: "2027-02-07T15:00:00Z" },
        { id: "m23_3", status: "not_started", time_utc: "2027-02-07T17:00:00Z" },
        { id: "m23_4", status: "not_started", time_utc: "2027-02-08T15:00:00Z" },
      ],
    },
  ];
  assert.equal(matchdays.defaultMatchday(groups, "finished", NOW), "regular:15", "In-progress J15 must win over sparse advance J23");

  // matchdayGroups with empty rounds map must still read match.round_name when present
  const fallbackGroups = matchdays.matchdayGroups(
    [
      { id: "m_sf", date: "2026-04-29", status: "finished", round_name: "1/2" },
      { id: "m_fin", date: "2026-05-30", status: "finished", round_name: "final" },
    ],
    {},
  );
  assert.deepEqual(fallbackGroups.map((g) => g.key), ["regular:1/2", "regular:final"]);
});

// ===== BH-07: Native hyphenated season normalization (2026-2027 -> 2026/2027) =====
test("BH-07: completeFixtures normalizes hyphenated native seasons 2026-2027 -> 2026/2027 before calling /api/fixtures/season", async () => {
  const seenUrls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    seenUrls.push(String(url));
    return new Response(
      JSON.stringify({ meta: { generation: "1" }, data: { matches: [{ id: "m_v1", season: "2026-2027" }] } }),
      { status: 200, headers: { "content-type": "application/json" } },
    );
  };
  try {
    const rows = await fixturePages.completeFixtures(
      { league: "l_v0000345", season: "2026-2027" },
      { manifest: { publicationVersion: "1", capabilities: { navSeasonFixtures: true, seasonFixtures: true } }, nav: true },
    );
    assert.equal(rows.length, 1);
    assert.ok(seenUrls.some((u) => u.includes("season=2026%2F2027")), `Expected normalized season=2026/2027 in URLs, got: ${JSON.stringify(seenUrls)}`);
    assert.ok(!seenUrls.some((u) => u.includes("season=2026-2027")), `Must NEVER send hyphenated season=2026-2027: ${JSON.stringify(seenUrls)}`);
  } finally {
    globalThis.fetch = origFetch;
  }
});

// ===== BH-08: Knockout brackets — Copa Libertadores 2024 ("Finals, Final") & native penalty shootout champions =====
test("BH-08: Knockout brackets resolve Copa Libertadores prefixed stages and native penalty shootout winners/champions", () => {
  // 1. Copa Libertadores 2024 ("Finals, Semifinals" & "Finals, Final" with normalized round "Demi-finales" / "Finale")
  const libMatches = [
    { key: "sf1a", date: "2024-10-22", home: "Atlético Mineiro", away: "River Plate", roundName: "Finals, Semifinals", round: "Demi-finales", score: [3, 0], status: "finished" },
    { key: "sf1b", date: "2024-10-29", home: "River Plate", away: "Atlético Mineiro", roundName: "Finals, Semifinals", round: "Demi-finales", score: [0, 0], status: "finished" },
    { key: "sf2a", date: "2024-10-23", home: "Botafogo", away: "Peñarol", roundName: "Finals, Semifinals", round: "Demi-finales", score: [5, 0], status: "finished" },
    { key: "sf2b", date: "2024-10-30", home: "Peñarol", away: "Botafogo", roundName: "Finals, Semifinals", round: "Demi-finales", score: [3, 1], status: "finished" },
    { key: "fin", date: "2024-11-30", home: "Atlético Mineiro", away: "Botafogo", roundName: "Finals, Final", round: "Finale", score: [1, 3], status: "finished" },
  ];
  const combined = knockout.combineCupLegs(libMatches);
  const bracket = knockout.buildKnockoutBracket(combined);
  assert.deepEqual(bracket.rounds.map((r) => r.key), ["semi", "final"], `Copa Libertadores 2024 bracket must include semi + final, got ${JSON.stringify(bracket.rounds)}`);
  const sides = knockout.bracketSides(bracket);
  assert.equal(sides?.champion, "Botafogo", `Copa Libertadores 2024 champion must be Botafogo, got ${sides?.champion}`);

  // 2. Native European final decided on penalties (1-1, 5-4 pens) & 2-leg SF decided on penalties on 2nd leg (reversed home/away!)
  const uefaMatches = [
    { id: "m_sf1a", date: "2026-04-28", status: "finished", round_name: "1/2", home_team: { id: "t1", name: "Team A" }, away_team: { id: "t2", name: "Team B" }, score_home: 1, score_away: 0 },
    { id: "m_sf1b", date: "2026-05-05", status: "finished", round_name: "1/2", home_team: { id: "t2", name: "Team B" }, away_team: { id: "t1", name: "Team A" }, score_home: 1, score_away: 0, score_penalty_home: 3, score_penalty_away: 5 },
    { id: "m_sf2a", date: "2026-04-29", status: "finished", round_name: "1/2", home_team: { id: "t3", name: "Team C" }, away_team: { id: "t4", name: "Team D" }, score_home: 2, score_away: 0 },
    { id: "m_sf2b", date: "2026-05-06", status: "finished", round_name: "1/2", home_team: { id: "t4", name: "Team D" }, away_team: { id: "t3", name: "Team C" }, score_home: 0, score_away: 1 },
    { id: "m_fin", date: "2026-05-30", status: "finished", round_name: "final", home_team: { id: "t1", name: "Team A" }, away_team: { id: "t3", name: "Team C" }, score_home: 1, score_away: 1, score_penalty_home: 5, score_penalty_away: 4 },
  ];
  const nativeTies = knockout.nativeKnockoutMatches(uefaMatches, {});
  const sf1 = nativeTies.find((t) => t.home === "Team A" && t.away === "Team B");
  assert.deepEqual(sf1?.penalties, [5, 3], `2nd-leg reversed shootout must align to first-leg home Team A (5-3), got ${JSON.stringify(sf1?.penalties)}`);
  const uefaBracket = knockout.buildKnockoutBracket(nativeTies);
  const uefaSides = knockout.bracketSides(uefaBracket);
  assert.equal(uefaSides?.champion, "Team A", `Penalty-decided native UEFA final must set champion=Team A, got ${uefaSides?.champion}`);

  // 3. nativeSingleKnockoutMatches preserves penalties too
  const singleTies = knockout.nativeSingleKnockoutMatches([uefaMatches[4]], {});
  assert.deepEqual(singleTies[0]?.penalties, [5, 4], `nativeSingleKnockoutMatches must preserve penalty pair [5, 4], got ${JSON.stringify(singleTies[0]?.penalties)}`);
});

// ===== Round-2 Adversarial Review Regressions (Fable & Astra) =====
test("GH409-R2-1: inferRounds handles Astra #1 (12-day gap) and Fable #7 (2-day gap) before J4, plus UEFA league-phase label inheritance", () => {
  const T = ["A", "B", "C", "D"].map((x) => ({ id: `t_${x}`, name: `Club ${x}` }));
  const mk = (id, hi, ai, iso, r) => ({
    id,
    date: iso.slice(0, 10),
    timeUtc: iso,
    status: r ? "finished" : "not_started",
    home: T[hi],
    away: T[ai],
  });
  const basePlayed = [
    mk("j1_ab", 0, 1, "2026-08-01T15:00:00Z", "1"),
    mk("j2_ac", 0, 2, "2026-08-08T15:00:00Z", "2"),
    mk("j2_bd", 1, 3, "2026-08-08T17:00:00Z", "2"),
    mk("j3_ad", 0, 3, "2026-08-15T15:00:00Z", "3"),
    mk("j3_bc", 1, 2, "2026-08-15T17:00:00Z", "3"),
  ];
  const baseRounds = Object.fromEntries(basePlayed.map((m, i) => [m.id, { name: i === 0 ? "1" : i <= 2 ? "2" : "3", playoff: false }]));

  // Astra #1: C-D postponed to Aug 10 (12 days before J4 Aug 22 [B-A, D-C])
  const out12d = matchNav.inferRounds(
    matchdays.matchdayGroups(
      [
        ...basePlayed,
        mk("j1_cd_10", 2, 3, "2026-08-10T18:00:00Z", null),
        mk("j4_ba", 1, 0, "2026-08-22T15:00:00Z", null),
        mk("j4_dc", 3, 2, "2026-08-22T17:00:00Z", null),
      ],
      baseRounds,
    ),
  );
  assert.deepEqual(out12d.find((g) => g.key === "regular:1").matches.map((m) => m.id), ["j1_ab", "j1_cd_10"]);
  assert.deepEqual(out12d.find((g) => g.key === "regular:4").matches.map((m) => m.id), ["j4_ba", "j4_dc"]);

  // Fable #7: C-D replayed Aug 20 (2 days before J4 Aug 22 [B-A, D-C])
  const out2d = matchNav.inferRounds(
    matchdays.matchdayGroups(
      [
        ...basePlayed,
        mk("j1_cd_20", 2, 3, "2026-08-20T18:00:00Z", null),
        mk("j4_ba", 1, 0, "2026-08-22T15:00:00Z", null),
        mk("j4_dc", 3, 2, "2026-08-22T17:00:00Z", null),
      ],
      baseRounds,
    ),
  );
  assert.deepEqual(out2d.find((g) => g.key === "regular:1").matches.map((m) => m.id), ["j1_ab", "j1_cd_20"]);
  assert.deepEqual(out2d.find((g) => g.key === "regular:4").matches.map((m) => m.id), ["j4_ba", "j4_dc"]);

  // Fable #8: UEFA league-phase label carries forward to inferred J6
  const uefaGroups = matchdays.matchdayGroups(
    [
      mk("u1", 0, 1, "2026-09-15T19:00:00Z", "League Stage - Round 1"),
      mk("u2", 2, 3, "2026-09-15T20:00:00Z", "League Stage - Round 1"),
      mk("u3", 0, 2, "2026-10-01T19:00:00Z", null),
      mk("u4", 1, 3, "2026-10-01T20:00:00Z", null),
    ],
    {
      u1: { name: "League Stage - Round 1", playoff: false },
      u2: { name: "League Stage - Round 1", playoff: false },
    },
  );
  const inferred = matchNav.inferRounds(uefaGroups);
  assert.equal(inferred.find((g) => g.key === "regular:2")?.label, "Phase de ligue · 2ᵉ journée");
});

test("GH409-R2-2: defaultMatchday resists sparse J23 when J14 is complete (J15 not started) and ignores canceled/postponed old rounds", () => {
  const NOW = Date.parse("2026-12-05T20:00:00Z");
  const groups = [
    {
      key: "regular:12",
      name: "12",
      playoff: false,
      matches: [
        { id: "m12_1", status: "finished", time_utc: "2026-11-15T15:00:00Z" },
        { id: "m12_2", status: "canceled", time_utc: "2026-12-01T15:00:00Z" },
      ],
    },
    {
      key: "regular:14",
      name: "14",
      playoff: false,
      matches: [
        { id: "m14_1", status: "finished", time_utc: "2026-12-01T20:00:00Z" },
        { id: "m14_2", status: "finished", time_utc: "2026-12-02T20:00:00Z" },
      ],
    },
    {
      key: "regular:15",
      name: "15",
      playoff: false,
      matches: [
        { id: "m15_1", status: "not_started", time_utc: "2026-12-06T15:00:00Z" },
      ],
    },
    {
      key: "regular:23",
      name: "23",
      playoff: false,
      matches: [
        { id: "m23_1", status: "finished", time_utc: "2026-12-05T18:00:00Z" },
        { id: "m23_2", status: "not_started", time_utc: "2027-02-07T15:00:00Z" },
        { id: "m23_3", status: "not_started", time_utc: "2027-02-07T18:00:00Z" },
      ],
    },
  ];
  // Must pick regular:14 (NOT regular:23 and NOT regular:12 with canceled fixture!)
  assert.equal(matchdays.defaultMatchday(groups, "finished", NOW), "regular:14");
});

test("GH409-R2-3: lineupsBeforeKickoff returns false for awarded, and normalizeOpenCup -> combineCupLegs restores full Libertadores bracket", () => {
  const NOW = Date.parse("2026-12-05T15:00:00Z");
  assert.equal(
    matchTabs.lineupsBeforeKickoff(
      { status: "awarded", timeUtc: "2026-12-06T15:00:00Z", home: { score: null }, away: { score: null } },
      NOW,
    ),
    false,
  );
  // Real OpenFootball shape for Copa Libertadores 2024 passed through normalizeOpenCup -> combineCupLegs -> buildKnockoutBracket
  const normalized = cupMatches.normalizeOpenCup([
    { round: "Finals, Semifinals", date: "2024-10-22", team1: "Atlético Mineiro", team2: "River Plate", score: { ft: [3, 0] } },
    { round: "Finals, Semifinals", date: "2024-10-29", team1: "River Plate", team2: "Atlético Mineiro", score: { ft: [0, 0] } },
    { round: "Finals, Semifinals", date: "2024-10-23", team1: "Botafogo", team2: "Peñarol", score: { ft: [5, 0] } },
    { round: "Finals, Semifinals", date: "2024-10-30", team1: "Peñarol", team2: "Botafogo", score: { ft: [3, 1] } },
    { round: "Finals, Final", date: "2024-11-30", team1: "Atlético Mineiro", team2: "Botafogo", score: { ft: [1, 3] } },
  ]);
  const bracket = knockout.buildKnockoutBracket(knockout.combineCupLegs(normalized));
  assert.equal(bracket.connected, true);
  assert.equal(knockout.bracketSides(bracket)?.champion, "Botafogo");
});
