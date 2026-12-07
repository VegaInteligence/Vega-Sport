import test from "node:test";
import assert from "node:assert/strict";
import {
  archiveSeason,
  ballonDorRaceOpen,
  bestDefence,
  inSeason,
  bestWinStreak,
  biggestWin,
  finishedMatch,
  isMatchWorthShowing,
  isPlayerWorthShowing,
  leagueProgress,
  inWindow,
  matchOfTheWeekScore,
  matchdayWindow,
  playerOfTheWeek,
  previousMatchdayWindow,
  seasonLeaders,
  seasonTotals,
  selectMatchOfTheWeek,
  teamRanks,
  upcomingHighlights,
  weekPerformances,
  weekPeriodLabel,
  weekResults,
  xgTimeline,
} from "../dashboard/frontend/src/services/home-insights.js";

const UCL = "l_0bfbkO",
  L1 = "l_3FJFUl",
  BUN = "l_1Isor4",
  ERE = "l_4H43wr";
const match = (id, leagueId, date, home, away, hs, as, extra = {}) => ({
  id,
  leagueId,
  date,
  timeUtc: date + "T19:00:00Z",
  status: "finished",
  home: { id: home, name: home, score: hs },
  away: { id: away, name: away, score: as },
  ...extra,
});
const fixture = (
  id,
  league,
  date,
  home,
  away,
  sh,
  sa,
  status = "finished",
) => ({
  id,
  date,
  time_utc: date + "T19:00:00Z",
  status,
  league: { id: league },
  home_team: { id: home, name: home },
  away_team: { id: away, name: away },
  score_home: sh,
  score_away: sa,
});

test("a live home keeps the latest played week until the current one has a result", () => {
  const now = Date.parse("2026-11-03T11:00:00Z"),
    sunday = match("a", L1, "2026-11-01", "x", "y", 1, 0),
    upcoming = match("b", L1, "2026-11-04", "x", "y", 1, 0, {
      status: "not_started",
    });
  const current = {
    start: "2026-11-02",
    end: "2026-11-08",
    current: true,
    latest: false,
    asOf: now,
    asOfDay: "2026-11-03",
  };
  const latest = matchdayWindow([sunday, upcoming], now);
  assert.deepEqual(latest, {
    ...current,
    start: "2026-10-26",
    end: "2026-11-01",
    latest: true,
  });
  assert.deepEqual(
    weekResults([sunday, upcoming], latest).map((m) => m.id),
    ["a"],
  );
  // The first result of the current week takes over.
  assert.deepEqual(
    matchdayWindow(
      [sunday, match("monday", L1, "2026-11-02", "x", "y", 0, 0)],
      now,
    ),
    current,
  );
  // Even beyond 14 days (e.g. UCL multi-week gaps, domestic cups, international breaks),
  // the latest played week of the season stays visible until a new week has results.
  assert.deepEqual(
    matchdayWindow([match("d", L1, "2026-10-21", "x", "y", 1, 1)], now),
    { ...current, start: "2026-10-19", end: "2026-10-25", latest: true },
  );
  assert.deepEqual(
    matchdayWindow([match("e", L1, "2026-10-20", "x", "y", 1, 1)], now),
    { ...current, start: "2026-10-19", end: "2026-10-25", latest: true },
  );
  const past = matchdayWindow(
    [match("c", L1, "2026-05-24", "x", "y", 2, 2)],
    now,
  );
  assert.deepEqual(past, {
    ...current,
    start: "2026-05-18",
    end: "2026-05-24",
    latest: true,
  });
  assert.deepEqual(matchdayWindow([], now), current);
  // Previous played week lookup prefers Top 5 / UEFA when requested, falling back to any league.
  const prevPrestige = previousMatchdayWindow(
    [
      match("old-l1", L1, "2026-10-18", "x", "y", 2, 1),
      match("break-cup", "l_v0000292", "2026-10-28", "x", "y", 1, 0),
      match("this-week", L1, "2026-11-02", "x", "y", 0, 0),
    ],
    "2026-11-02",
    now,
    { prestigeOnly: true },
  );
  assert.equal(prevPrestige.start, "2026-10-12");
  assert.equal(prevPrestige.latest, true);
  // Independent worth-showing guards for Match of the Week and Player of the Week.
  assert.equal(
    isMatchWorthShowing(match("bare", L1, "2026-11-02", "x", "y", 1, 0), { hasPrestigeScope: true }),
    false,
  );
  assert.equal(
    isMatchWorthShowing({ ...match("rich", L1, "2026-11-02", "x", "y", 1, 0), shots: [{ xg: 0.2 }] }, { hasPrestigeScope: true }),
    true,
  );
  assert.equal(
    isMatchWorthShowing({ ...match("minor", "l_1xXulJ", "2026-11-02", "x", "y", 1, 0), shots: [{ xg: 0.2 }] }, { hasPrestigeScope: true }),
    false,
  );
  assert.equal(
    isMatchWorthShowing({ ...match("minor", "l_1xXulJ", "2026-11-02", "x", "y", 1, 0), shots: [{ xg: 0.2 }] }, { hasPrestigeScope: false }),
    true,
  );
  assert.equal(
    isPlayerWorthShowing({ leagueId: L1, gradeZ: 1.0 }, { hasPrestigeScope: true }),
    false,
  );
  assert.equal(
    isPlayerWorthShowing({ leagueId: L1, gradeZ: 1.6 }, { hasPrestigeScope: true }),
    true,
  );
  assert.equal(
    isPlayerWorthShowing({ leagueId: "l_1xXulJ", gradeZ: 2.2 }, { hasPrestigeScope: true }),
    false,
  );
  assert.equal(
    isPlayerWorthShowing({ leagueId: "l_1xXulJ", gradeZ: 2.2 }, { hasPrestigeScope: false }),
    true,
  );
  const results = weekResults(
    [
      match("in", L1, "2026-11-02", "x", "y", 0, 0),
      match("out", L1, "2026-11-01", "x", "y", 0, 0),
      match("future", L1, "2026-11-04", "x", "y", 0, 0),
    ],
    current,
  );
  assert.deepEqual(
    results.map((m) => m.id),
    ["in"],
  );
});

test("archives retain their last played civil week with explicit dates", () => {
  const now = Date.parse("2026-11-06T12:00:00Z"),
    old = match("old", L1, "2026-05-24", "x", "y", 2, 2),
    period = matchdayWindow([old], now, { archive: true });
  assert.equal(period.start, "2026-05-18");
  assert.equal(period.end, "2026-05-24");
  assert.equal(period.current, false);
  assert.match(weekPeriodLabel(period), /18.*24.*mai.*2026/);
  assert.deepEqual(
    weekResults([old], period).map((m) => m.id),
    ["old"],
  );
  assert.equal(matchdayWindow([], now, { archive: true }), null);
  assert.equal(archiveSeason("2025/2026", "2026/2027", now), true);
  assert.equal(archiveSeason("2026/2027", "2026/2027", now), false);
  assert.equal(archiveSeason("2026", "2026/2027", now), false);
  assert.equal(archiveSeason("2027/2028", "2026/2027", now), false);
});

test("the week rolls over at Paris midnight across both DST changes", () => {
  for (const [instant, start, end] of [
    ["2026-03-29T21:59:59Z", "2026-03-23", "2026-03-29"],
    ["2026-03-29T22:00:00Z", "2026-03-30", "2026-04-05"],
    ["2026-10-25T22:59:59Z", "2026-10-19", "2026-10-25"],
    ["2026-10-25T23:00:00Z", "2026-10-26", "2026-11-01"],
  ]) {
    const period = matchdayWindow([], Date.parse(instant));
    assert.equal(period.start, start, instant);
    assert.equal(period.end, end, instant);
  }
});

test("weekly results and appearances use the Paris day of the match timestamp", () => {
  const now = Date.parse("2026-11-02T02:00:00Z"),
    period = matchdayWindow([], now),
    late = match("late", L1, "2026-11-01", "x", "y", 1, 0, {
      timeUtc: "2026-11-01T23:30:00Z",
    }),
    row = {
      id: "late-performance",
      playerId: "p",
      matchId: late.id,
      date: "2026-11-01",
      minutes: 90,
      gradeZ: 2,
    };
  assert.equal(inWindow(late, period), true);
  assert.deepEqual(
    weekResults([late], period).map((m) => m.id),
    ["late"],
  );
  assert.deepEqual(
    weekPerformances([row], period, 60, new Map([[late.id, late]])).map(
      (p) => p.id,
    ),
    [row.id],
  );
});

test("in-progress and cancelled matches cannot supply weekly winners", () => {
  const now = Date.parse("2026-11-03T12:00:00Z"),
    period = matchdayWindow([], now),
    played = match("played", L1, "2026-11-02", "x", "y", 1, 0),
    live = { ...played, id: "live", status: "in_progress" },
    cancelled = { ...played, id: "cancelled", status: "cancelled" },
    matches = new Map([played, live, cancelled].map((m) => [m.id, m])),
    rows = [played, live, cancelled].map((m, i) => ({
      id: m.id,
      playerId: m.id,
      matchId: m.id,
      date: m.date,
      minutes: 90,
      gradeZ: 1 + i,
    }));
  assert.equal(finishedMatch(live), false);
  assert.equal(finishedMatch(cancelled), false);
  assert.deepEqual(
    weekResults([...matches.values()], period).map((m) => m.id),
    ["played"],
  );
  assert.equal(
    playerOfTheWeek(weekPerformances(rows, period, 60, matches)).id,
    "played",
  );
  assert.equal(
    playerOfTheWeek(
      weekPerformances(
        rows,
        matchdayWindow([], Date.parse("2026-11-09T12:00:00Z")),
        60,
        matches,
      ),
    ),
    null,
  );
});

test("the match of the week prefers two big clubs near the top of the table", () => {
  const ranks = new Map([
    ["t_1cpjqO", { rank: 1 }],
    ["t_386iz1", { rank: 2 }],
    ["t_0BrMnM", { rank: 6 }],
    ["t_1gkhxH", { rank: 1 }],
  ]);
  const klassiker = match(
    "klassiker",
    BUN,
    "2026-10-31",
    "t_1cpjqO",
    "t_386iz1",
    2,
    2,
  );
  const liverpool = match(
    "liverpool",
    "l_4WFCIZ",
    "2026-11-01",
    "t_0BrMnM",
    "t_1gkhxH",
    0,
    1,
  );
  const ordinary = match(
    "ordinary",
    ERE,
    "2026-11-01",
    "excelsior",
    "twente",
    0,
    9,
  );
  assert.equal(
    selectMatchOfTheWeek([ordinary, liverpool, klassiker], ranks).id,
    "klassiker",
  );
  assert.equal(selectMatchOfTheWeek([ordinary], ranks).id, "ordinary");
  assert.equal(biggestWin([ordinary, klassiker]).margin, 9);
});

test("match of the week balances stakes/prestige with on-pitch spectacle without letting lower-tier shootouts hijack it", () => {
  const LALIGA = "l_0ErfuF",
    PL = "l_4WFCIZ",
    BL2 = "l_3hvsne";
  const ranks = new Map([
    ["t_32jSEF", { rank: 1 }], // Barcelona
    ["t_3NIiXl", { rank: 3 }], // Atlético Madrid
    ["t_betis", { rank: 4 }], // Real Betis
    ["t_4NZcri", { rank: 1 }], // Real Madrid
    ["t_1cpjqO", { rank: 1 }], // Bayern
    ["t_1gkhxH", { rank: 1 }], // Arsenal
    ["t_0BrMnM", { rank: 2 }], // Liverpool
    ["t_2bl_a", { rank: 1 }], // 2. Bundesliga 1st
    ["t_2bl_b", { rank: 2 }], // 2. Bundesliga 2nd
    ["t_2bl_c", { rank: 9 }],
    ["t_2bl_d", { rank: 12 }],
    ["t_mid_a", { rank: 10 }],
    ["t_mid_b", { rank: 12 }],
  ]);

  const atletiBetis56 = match(
    "atleti-betis-5-6",
    LALIGA,
    "2026-12-06",
    "t_3NIiXl",
    "t_betis",
    5,
    6,
  );
  const barcaAtleti21 = match(
    "barca-atleti-2-1",
    LALIGA,
    "2026-12-02",
    "t_32jSEF",
    "t_3NIiXl",
    2,
    1,
  );
  const barcaCelta60 = match(
    "barca-celta-6-0",
    LALIGA,
    "2026-12-05",
    "t_32jSEF",
    "t_celta",
    6,
    0,
  );
  const arsenalLiv00 = match(
    "arsenal-liv-0-0",
    PL,
    "2026-12-06",
    "t_1gkhxH",
    "t_0BrMnM",
    0,
    0,
  );
  const uclRealBayern32 = match(
    "ucl-real-bayern-3-2",
    UCL,
    "2026-12-03",
    "t_4NZcri",
    "t_1cpjqO",
    3,
    2,
  );
  const uclRealBayern10 = match(
    "ucl-real-bayern-1-0",
    UCL,
    "2026-12-03",
    "t_4NZcri",
    "t_1cpjqO",
    1,
    0,
  );
  const plMid43 = match(
    "pl-mid-4-3",
    PL,
    "2026-12-06",
    "t_mid_a",
    "t_mid_b",
    4,
    3,
  );
  const bl2Top66 = match(
    "bl2-top-6-6",
    BL2,
    "2026-12-06",
    "t_2bl_a",
    "t_2bl_b",
    6,
    6,
  );
  const bl2Mid66 = match(
    "bl2-mid-6-6",
    BL2,
    "2026-12-06",
    "t_2bl_c",
    "t_2bl_d",
    6,
    6,
  );

  // Top-4 LaLiga 5-6 thriller beats a tight 2-1 big-club clash and a 6-0 blowout
  assert.equal(
    selectMatchOfTheWeek([barcaAtleti21, barcaCelta60, atletiBetis56], ranks)
      .id,
    "atleti-betis-5-6",
  );
  // High-stakes LaLiga 1v3 2-1 still beats a mid-table Top-5 4-3 and any 2. Bundesliga 6-6
  assert.equal(
    selectMatchOfTheWeek([bl2Top66, bl2Mid66, plMid43, barcaAtleti21], ranks)
      .id,
    "barca-atleti-2-1",
  );
  // Even a tight 1-0 UCL clash of giants beats a 2. Bundesliga 1st vs 2nd 6-6
  assert.ok(
    matchOfTheWeekScore(uclRealBayern10, ranks) >
      matchOfTheWeekScore(bl2Top66, ranks),
  );
  // A UCL 3-2 clash of giants edges a Top-4 domestic 5-6 thriller
  assert.ok(
    matchOfTheWeekScore(uclRealBayern32, ranks) >
      matchOfTheWeekScore(atletiBetis56, ranks),
  );
  // A 0-0 stalemate loses to genuine Top-5 goal fests, and a 6-0 blowout scores below a tight clash
  assert.ok(
    matchOfTheWeekScore(plMid43, ranks) >
      matchOfTheWeekScore(arsenalLiv00, ranks),
  );
  assert.ok(
    matchOfTheWeekScore(barcaAtleti21, ranks) >
      matchOfTheWeekScore(barcaCelta60, ranks),
  );
  // Mid-table 2. Bundesliga 6-6 is ineligible on prestige scopes and scores below Top-5 clashes
  assert.equal(
    isMatchWorthShowing({ ...bl2Mid66, shots: [{ teamId: "t_2bl_c" }] }, { hasPrestigeScope: true }),
    false,
  );
  assert.ok(
    matchOfTheWeekScore(arsenalLiv00, ranks) >
      matchOfTheWeekScore(bl2Mid66, ranks),
  );
});

test("expected goals accumulate per team and an own goal counts for the other side", () => {
  const m = match("m", L1, "2026-11-01", "h", "a", 1, 1, {
    shots: [
      {
        teamId: "h",
        minute: 10,
        xg: 0.4,
        isGoal: true,
        playerName: "Alpha One",
      },
      { teamId: "a", minute: 30, xg: 0.2, isGoal: false, playerName: "Beta" },
      {
        teamId: "h",
        minute: 80,
        xg: 0.1,
        isGoal: false,
        isOwnGoal: true,
        playerName: "Gamma",
      },
    ],
  });
  const line = xgTimeline(m);
  assert.equal(line.total.home, 0.4);
  assert.equal(line.total.away, 0.2);
  assert.deepEqual(
    line.goals.map((g) => [g.side, g.minute, g.ownGoal]),
    [
      ["home", 10, false],
      ["away", 80, true],
    ],
  );
  assert.equal(line.end, 90);
});

test("league progress keeps points after every game, the form and the winning run", () => {
  const fixtures = [
    fixture("1", L1, "2026-08-01", "psg", "lille", 2, 0),
    fixture("2", L1, "2026-08-08", "lille", "psg", 1, 1),
    fixture("3", L1, "2026-08-15", "psg", "lyon", 3, 0),
    fixture("4", L1, "2026-08-22", "lyon", "lille", 0, 1),
    fixture("5", L1, "2026-08-29", "psg", "lyon", null, null, "not_started"),
    fixture("u", UCL, "2026-09-01", "psg", "inter", 1, 0),
  ];
  const progress = leagueProgress(fixtures);
  assert.deepEqual([...progress.keys()], [L1]);
  const table = progress.get(L1),
    psg = table.rows[0];
  assert.equal(psg.id, "psg");
  assert.deepEqual(psg.cumulative, [3, 4, 7]);
  assert.deepEqual(psg.form, ["W", "D", "W"]);
  assert.equal(psg.streak, 1);
  assert.equal(table.games, 4);
  assert.equal(teamRanks(progress).get("lyon").rank, 3);
  assert.equal(bestWinStreak(progress), null);
});

test("upcoming highlights stay within a week, in the selection, the biggest first", () => {
  const now = Date.parse("2026-11-03T10:00:00Z");
  const list = upcomingHighlights(
    [
      fixture(
        "small",
        L1,
        "2026-11-04",
        "lorient",
        "brest",
        null,
        null,
        "not_started",
      ),
      fixture(
        "big",
        UCL,
        "2026-11-04",
        "t_3NIiXl",
        "t_1cpjqO",
        null,
        null,
        "not_started",
      ),
      fixture(
        "late",
        UCL,
        "2026-11-20",
        "t_3NIiXl",
        "t_1cpjqO",
        null,
        null,
        "not_started",
      ),
      fixture(
        "other",
        "l_other",
        "2026-11-04",
        "x",
        "y",
        null,
        null,
        "not_started",
      ),
    ],
    now,
    new Set([L1, UCL]),
  );
  assert.deepEqual(
    list.map((h) => h.fixture.id),
    ["big", "small"],
  );
});

test("the player of the week comes from a Top 5 league or a European cup first", () => {
  const window = { start: "2026-10-26", end: "2026-11-01" };
  const rows = [
    {
      id: "a",
      playerId: "p1",
      name: "Twente star",
      leagueId: ERE,
      date: "2026-11-01",
      minutes: 90,
      gradeZ: 2.9,
      goals: 4,
    },
    {
      id: "b",
      playerId: "p2",
      name: "Hakimi",
      leagueId: L1,
      date: "2026-10-30",
      minutes: 71,
      gradeZ: 2.8,
      goals: 3,
    },
    {
      id: "c",
      playerId: "p3",
      name: "Short",
      leagueId: L1,
      date: "2026-10-30",
      minutes: 30,
      gradeZ: 3,
    },
  ];
  const week = weekPerformances(rows, window);
  assert.deepEqual(
    week.map((r) => r.id),
    ["a", "b"],
  );
  assert.equal(playerOfTheWeek(week).id, "b");
});

test("season leaders compare goals with expected goals", () => {
  const rows = [
    ...Array.from({ length: 10 }, (_, i) => ({
      id: "r" + i,
      playerId: "raph",
      name: "Raphinha",
      team: "Barcelona",
      leagueId: "l_0ErfuF",
      date: "2026-10-" + String(10 + i),
      minutes: 90,
      goals: 2,
      xg: 1,
      gradeZ: 1,
    })),
    ...Array.from({ length: 10 }, (_, i) => ({
      id: "g" + i,
      playerId: "garcia",
      name: "García",
      team: "Real Madrid",
      leagueId: "l_0ErfuF",
      date: "2026-10-" + String(10 + i),
      minutes: 90,
      goals: i ? 0 : 1,
      xg: 0.5,
      gradeZ: -0.5,
    })),
  ];
  const leaders = seasonLeaders(seasonTotals(rows));
  assert.equal(leaders.goals[0].name, "Raphinha");
  assert.equal(leaders.clinical[0].goals - leaders.clinical[0].xg, 10);
  assert.equal(leaders.wasteful[0].name, "García");
  assert.equal(leaders.grade[0].name, "Raphinha");
  assert.equal(leaders.goals[0].lastId, "r9");
});

test("missing or partial xG coverage stays unknown and cannot create a finishing leader", () => {
  const base = {
    team: "Club",
    leagueId: L1,
    season: "2026/2027",
    date: "2026-11-02",
    minutes: 90,
    goals: 4,
    assists: 1,
    gradeZ: 1,
  };
  const totals = seasonTotals(
    [
      { ...base, id: "missing", playerId: "missing", xg: null, xa: null },
      { ...base, id: "partial-a", playerId: "partial", xg: 1, xa: 0.5 },
      { ...base, id: "partial-b", playerId: "partial", xg: null, xa: null },
      { ...base, id: "zero", playerId: "zero", xg: 0, xa: 0 },
    ],
    "2026/2027",
  );
  const byId = new Map(totals.map((p) => [p.playerId, p]));
  assert.equal(byId.get("missing").xg, null);
  assert.equal(byId.get("missing").xa, null);
  assert.equal(byId.get("partial").xg, null);
  assert.equal(byId.get("partial").xa, null);
  assert.equal(byId.get("partial").xgMatches, 1);
  assert.equal(byId.get("partial").apps, 2);
  assert.equal(byId.get("zero").xg, 0);
  assert.equal(byId.get("zero").xa, 0);
  const leaders = seasonLeaders(totals);
  assert.deepEqual(
    leaders.clinical.map((p) => p.playerId),
    ["zero"],
  );
  assert.deepEqual(leaders.goals.map((p) => p.playerId).sort(), [
    "missing",
    "partial",
    "zero",
  ]);
});

test("the Ballon d'Or race opens once every Champions League quarter-final is played", () => {
  const legs = Array.from({ length: 8 }, (_, i) =>
    fixture(
      "q" + i,
      UCL,
      "2027-04-1" + (i % 2 ? 4 : 7),
      "a" + i,
      "b" + i,
      1,
      0,
    ),
  );
  const rounds = Object.fromEntries(legs.map((f) => [f.id, { name: "1/4" }]));
  assert.equal(ballonDorRaceOpen({ fixtures: legs, rounds }), true);
  const pending = legs.map((f, i) =>
    i === 7
      ? { ...f, status: "not_started", score_home: null, score_away: null }
      : f,
  );
  assert.equal(ballonDorRaceOpen({ fixtures: pending, rounds }), false);
  assert.equal(
    ballonDorRaceOpen({ fixtures: legs.slice(0, 4), rounds }),
    false,
  );
  assert.equal(ballonDorRaceOpen({ fixtures: legs, rounds: {} }), false);
  const semi = fixture("s1", UCL, "2027-04-28", "a", "b", 2, 1);
  assert.equal(
    ballonDorRaceOpen({
      fixtures: [semi],
      rounds: { s1: { name: "Semi-finals" } },
    }),
    true,
  );
  assert.equal(
    ballonDorRaceOpen({
      fixtures: [{ ...semi, status: "not_started" }],
      rounds: { s1: { name: "1/2" } },
    }),
    false,
  );
});

test("season totals leave out an international tournament of the previous season", () => {
  const club = {
    id: "c",
    playerId: "p",
    name: "Mbappé",
    leagueId: "l_0ErfuF",
    country: "ESP",
    season: "2026/2027",
    date: "2026-09-01",
    minutes: 90,
    goals: 1,
  };
  const worldCup = {
    ...club,
    id: "w",
    leagueId: "l_1XLtP0",
    country: "INT",
    season: "2026",
    date: "2026-07-01",
    goals: 5,
  };
  const ucl = {
    ...club,
    id: "u",
    leagueId: "l_0bfbkO",
    country: "INT",
    season: "2026/2027",
    goals: 2,
  };
  const sweden = {
    ...club,
    id: "s",
    leagueId: "l_1XsMdH",
    country: "SWE",
    season: "2026",
    goals: 3,
  };
  assert.equal(inSeason(worldCup, "2026/2027"), false);
  assert.equal(inSeason(ucl, "2026/2027"), true);
  assert.equal(inSeason(sweden, "2026/2027"), true);
  assert.equal(seasonTotals([club, worldCup, ucl], "2026/2027")[0].goals, 3);
});

test("the meanest defence concedes the fewest goals per game after five games", () => {
  const games = [];
  for (let i = 0; i < 6; i++)
    games.push(
      fixture(
        "g" + i,
        L1,
        "2026-08-0" + (i + 1),
        i % 2 ? "wall" : "other" + i,
        i % 2 ? "other" + i : "wall",
        i === 0 ? 0 : 1,
        i === 0 ? 2 : 0,
      ),
    );
  const defence = bestDefence(leagueProgress(games));
  assert.equal(defence.id, "wall");
  assert.equal(defence.cleanSheets, 4);
  assert.equal(defence.goalsAgainst, 2);
});

// T1–T2 (19 Nov 2026, written before the code): the week strip with the national teams' results. During the
// international break the national teams go first (the user: « vaut mieux mettre les équipes directement que les
// clubs »), in the API's order (the two sides' Elo), then the clubs by their weight; 8 a day, the 4 latest days.
test("the week strip puts the national teams first, then the clubs, 8 a day over the 4 latest days", async () => {
  const { weekTicker, internationalLabel } = await import("../dashboard/frontend/src/services/home-insights.js");
  const club = (id, date, league = "l_x") => ({ id, date, leagueId: league, home: { id: `t_${id}h`, score: 1 }, away: { id: `t_${id}a`, score: 0 } });
  const nation = (id, date, tournament = "Friendly") => ({ id, date, tournament, home: { id: null, name: "Chile", score: 0 }, away: { id: null, name: "Colombia", score: 0 } });
  const results = [club("c1", "2026-11-17"), club("c2", "2026-11-16"), club("c3", "2026-11-16", "l_3FJFUl"), club("c4", "2026-11-12")];
  const internationals = [nation("n1", "2026-11-17"), nation("n2", "2026-11-17"), ...Array.from({ length: 7 }, (_, i) => nation(`m${i}`, "2026-11-16")),
    nation("n3", "2026-11-15"), nation("n4", "2026-11-14")];
  const days = weekTicker(results, internationals, new Map());
  // The four latest days of both lists: Tuesday 17, Monday 16, Sunday 15, Saturday 14 (Thursday 12 drops out).
  assert.deepEqual(days.map((d) => d.day), ["2026-11-17", "2026-11-16", "2026-11-15", "2026-11-14"]);
  // Tuesday: the two national matches, then the club.
  assert.deepEqual(days[0].matches.map((m) => m.id), ["n1", "n2", "c1"]);
  // Monday: seven national matches, then the heavier club (Ligue 1) fills the eighth place.
  assert.deepEqual(days[1].matches.map((m) => m.id), ["m0", "m1", "m2", "m3", "m4", "m5", "m6", "c3"]);
  assert.ok(days[1].matches.slice(0, 7).every((m) => m.national) && !days[1].matches[7].national);
  // T2: the tournaments' short labels in French; an unknown one as the source writes it.
  assert.deepEqual(
    ["Friendly", "UEFA Nations League", "CONCACAF Nations League", "African Cup of Nations qualification", "FIFA World Cup qualification", "King's Cup"].map(internationalLabel),
    ["Amical", "LN UEFA", "LN CONCACAF", "Qualif. CAN", "Qualif. CM", "King's Cup"],
  );
});

// FAILURE_MODES § 90 (P2): shots whose raw coordinates overflow the 105×68 m pitch (e.g. y = 72.2 flipped to -4.2)
// are clamped onto the pitch rectangle without dropping the shot or altering its xG.
test("shotMapPoints and onPitch clamp out-of-pitch coordinates without dropping shots", async () => {
  const { onPitch, shotMapPoints } = await import("../dashboard/frontend/src/services/home-insights.js");
  assert.deepEqual(onPitch(18, -4.2), [18, 0]);
  assert.deepEqual(onPitch(-3, 75), [0, 68]);
  assert.deepEqual(onPitch(110, 34), [105, 34]);
  assert.deepEqual(onPitch(40, 25), [40, 25]);
  const match = {
    home: { id: "t_home", name: "PSG" },
    away: { id: "t_away", name: "Roma" },
    shots: [
      { id: "s1", teamId: "t_home", x: 87, y: 72.2, xg: 0.019, goalCrossedY: 71, minute: 22, playerName: "Ousmane Dembélé" },
      { id: "s2", teamId: "t_home", x: 92, y: 34, xg: 0.35, isBlocked: true, blockedX: 98, blockedY: -2, minute: 41, playerName: "Player B" },
      { id: "s3", teamId: "t_away", x: 95, y: 30, xg: 0.21, isGoal: true, goalCrossedY: 35, minute: 67, playerName: "Player C" },
    ],
  };
  const points = shotMapPoints(match);
  assert.equal(points.length, 3);
  assert.equal(points[0].x, 18);
  assert.equal(points[0].y, 0);
  assert.deepEqual(points[0].end, [0, 0]);
  assert.equal(points[0].xg, 0.019);
  assert.equal(points[1].x, 13);
  assert.equal(points[1].y, 34);
  assert.deepEqual(points[1].end, [7, 68]);
  assert.equal(points[2].x, 95);
  assert.equal(points[2].y, 30);
  assert.deepEqual(points[2].end, [105, 35]);
});
