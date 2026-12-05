// Contract tests of /api/read/players (relational-players.js on main) on the seed of
// test/seed.py; expected values are recomputed by hand from that seed.
import { test } from "node:test";
import assert from "node:assert/strict";
import { get, skip } from "./context.mjs";

const players = "/api/read/players?season=2025/2026&leagues=all";
const ids = (body) => body.data.players.map((p) => p.id);
const close = (actual, expected, digits = 9) => assert.ok(Math.abs(actual - expected) < 10 ** -digits, `${actual} != ${expected}`);
// The keys of a player record in relational-players.js (main).
const METRICS = [
  "goals", "assists", "xg", "npxg", "xgot", "xa", "shots", "shotsOnTarget", "touchesBox", "chancesCreated",
  "bigChancesCreated", "passesFinalThird", "dribbles", "touches", "passesAccurate", "passesAttempted", "duelsWon",
  "duelsLost", "tackles", "interceptions", "recoveries", "clearances", "defensiveActions", "blocks", "saves",
  "fouls", "wasFouled", "dispossessed",
  "goalsPrevented", "passAccuracy", "duelRate",
];
const RECORD_KEYS = [
  "id", "playerId", "name", "imageUrl", "team", "league", "position", "power", "positionId", "matches", "minutes", "grade",
  ...METRICS, "finishingDelta", "totals", "profile",
].sort();
const PROFILE_KEYS = [
  "id", "name", "imageUrl", "role", "teams", "teamIds", "leagueIds", "leagues", "matches", "minutes", "unknownMinutes",
  "starts", "knownStarts", "grade", "gradeCount", "stats", "ratios", "identity", "latest", "rows",
].sort();

test("player directory: envelope, grade order, records", { skip }, async () => {
  const { response, body } = await get(players);
  assert.equal(response.status, 200);
  assert.deepEqual(Object.keys(body).sort(), ["data", "meta", "pagination"]);
  assert.deepEqual(ids(body), ["p_aaaab4", "p_aaaab3", "p_aaaab1", "p_aaaab2"]);
  assert.deepEqual(body.pagination, { page: 1, limit: 20, total: 4, pages: 1, generation: "7" });
  const p1 = body.data.players[2];
  assert.deepEqual(Object.keys(p1).sort(), RECORD_KEYS);
  assert.deepEqual(Object.keys(p1.profile).sort(), PROFILE_KEYS);
  assert.deepEqual(
    [p1.name, p1.imageUrl, p1.team, p1.league, p1.position, p1.positionId, p1.matches],
    ["Élie Durand", "https://img.example/p1.png", "Olympique Été", "Ligue 1", "Attaquant", 91, 3],
  );
  // The player power ranking of the season; p_aaaab3 is not ranked (under 900 minutes in the seed).
  assert.deepEqual(p1.power, {
    rank: 1, score: 87.5, index: 1.4, role: "centre_forward", position: "Avant-centre", roleRank: 1,
    ownContribution: 3, clubLevel: 1.2, linked: true, topDivision: true, eligible: true, provisional: false, universe: "men", inLeague: null, provisionalReason: null,
    blocks: {
      finishing: { contribution: 3.1, percentile: 95 }, creation: { contribution: 0.8, percentile: 70.5 }, defence: { contribution: 0.3, percentile: 40 },
    },
    roles: [
      { role: "centre_forward", position: "Avant-centre", matches: 2, minutes: 200, contribution: 3.9, rate: 0.539 },
      { role: "winger", position: "Ailier / milieu offensif", matches: 1, minutes: 60, contribution: 0.3, rate: 0.053 },
    ],
  });
  assert.equal(body.data.players.find((p) => p.id === "p_aaaab3").power, null);
  close(p1.minutes, 260 / 3);
  // The season grade: the grade of his minutes-weighted mean z (2.5, −3 and 0 over 90, 90 and 80 minutes).
  close(p1.grade, 100 / (1 + 10 ** (((90 * 3 - 90 * 2.5) / 260) / 4)), 6);
  close(p1.goals, 2 / 3);
  close(p1.xg, 1.9 / 3);
  close(p1.passAccuracy, (100 * 45) / 57);
  close(p1.finishingDelta, (2 - 1.9) / 3);
  assert.equal(p1.assists, null); // never observed
  assert.deepEqual(p1.totals, { goals: 2, assists: null, xg: p1.profile.stats.xg.sum });
  assert.deepEqual(p1.profile.stats.goals, { sum: 2, count: 3, minutes: 260 });
  // The finishing gap's own support (VI-23 B2): his three matches know both goals and xG.
  assert.deepEqual(Object.keys(p1.profile.stats).sort(), ["finishing", "goals", "passesAccurate", "passesAttempted", "shots", "xg"]);
  assert.deepEqual(Object.keys(p1.profile.stats.finishing).sort(), ["count", "goals", "minutes", "sum", "xg"]);
  assert.deepEqual([p1.profile.stats.finishing.count, p1.profile.stats.finishing.minutes, p1.profile.stats.finishing.goals], [3, 260, 2]);
  close(p1.profile.stats.finishing.sum, 2 - 1.9);
  assert.deepEqual(p1.profile.ratios, { passAccuracy: { numerator: 45, denominator: 57, count: 3, minutes: 260 } });
  assert.deepEqual(
    [p1.profile.teams, p1.profile.teamIds, p1.profile.leagues, p1.profile.leagueIds],
    [["Olympique Été"], ["t_aaaaa1"], ["Ligue 1"], ["l_3FJFUl"]],
  );
  assert.deepEqual(p1.profile.role, { label: "Attaquant", group: "O", peers: "milieux offensifs et attaquants", positionId: 91 });
  assert.deepEqual(p1.profile.latest, {
    id: "m_aaaaa5:p_aaaab1", playerId: "p_aaaab1", name: "Élie Durand", imageUrl: "https://img.example/p1.png",
    date: "2025-09-05", team: "Olympique Été", teamId: "t_aaaaa1", leagueId: "l_3FJFUl", league: "Ligue 1", positionId: 91,
  });
  assert.deepEqual(body.data.teams, [
    { id: "t_aaaaa1", name: "Olympique Été", imageUrl: "https://img.example/t1.png" },
    { id: "t_aaaaa2", name: "Racing Club", imageUrl: null },
    { id: "t_aaaaa4", name: "Union Sud", imageUrl: null },
  ]);
});

test("unknown minutes, bench entries and starts", { skip }, async () => {
  const { body } = await get(players);
  const p2 = body.data.players[3];
  // m1 played, m3 on the bench (statistics collected: 0 minutes), m5 minutes unknown.
  assert.deepEqual(
    [p2.matches, p2.minutes, p2.profile.minutes, p2.profile.unknownMinutes, p2.profile.starts, p2.profile.knownStarts],
    [1, 90, 90, 1, 1, 1],
  );
  assert.equal(p2.profile.identity.date, "2025-09-05"); // any row of the scope
  assert.equal(p2.profile.latest.date, "2025-09-01"); // the latest played row
  assert.equal(p2.position, "Milieu");
});

test("rankings and their eligibility", { skip }, async () => {
  assert.deepEqual(ids((await get(players + "&ranking=goals")).body), ["p_aaaab4", "p_aaaab1"]);
  // Fewer than five graded matches: nobody is ranked on the season grade.
  assert.equal((await get(players + "&ranking=grade")).body.pagination.total, 0);
  // By the Vega score of the season: the ranked players, best first.
  assert.deepEqual(ids((await get(players + "&ranking=score")).body), ["p_aaaab1", "p_aaaab4"]);
  assert.deepEqual(ids((await get(players + "&sort=score&direction=asc")).body).slice(0, 2), ["p_aaaab4", "p_aaaab1"]);
  assert.deepEqual(ids((await get(players + "&basis=total&sort=goals")).body), ["p_aaaab4", "p_aaaab1", "p_aaaab3", "p_aaaab2"]);
  assert.deepEqual(ids((await get(players + "&sort=name&direction=asc")).body), ["p_aaaab4", "p_aaaab1", "p_aaaab3", "p_aaaab2"]);
});

test("filters: position, search and alias, venue, result, match", { skip }, async () => {
  assert.deepEqual(ids((await get(players + "&pos=G")).body), ["p_aaaab3"]);
  assert.deepEqual(ids((await get(players + "&pos=M")).body), ["p_aaaab4", "p_aaaab2"]); // AM counts as M
  // The role groups of a profile: the attacking midfielder is with the forward, not the midfielder.
  const grouped = async (group) => (await get(players + "&group=" + group)).body.data.players.map((p) => [p.id, p.profile.role.group]);
  assert.deepEqual((await grouped("O")).sort(), [["p_aaaab1", "O"], ["p_aaaab4", "O"]]);
  assert.deepEqual(await grouped("M"), [["p_aaaab2", "M"]]);
  assert.deepEqual((await grouped("G,M")).sort(), [["p_aaaab2", "M"], ["p_aaaab3", "G"]]);
  assert.deepEqual(ids((await get(players + "&group=O&pos=A")).body), ["p_aaaab1"]);
  assert.deepEqual(ids((await get(players + "&q=cr7")).body), ["p_aaaab4"]);
  assert.deepEqual(ids((await get(players + "&q=elie")).body), ["p_aaaab1"]);
  assert.deepEqual(ids((await get(players + "&q=union")).body), ["p_aaaab3"]);
  const home = (await get(players + "&venue=home")).body.data.players;
  assert.deepEqual(Object.fromEntries(home.map((p) => [p.id, p.matches])), { p_aaaab1: 2, p_aaaab2: 1, p_aaaab3: 1, p_aaaab4: 1 });
  assert.deepEqual(ids((await get(players + "&result=win")).body).sort(), ["p_aaaab1", "p_aaaab2", "p_aaaab4"]);
  assert.deepEqual(ids((await get(players + "&match=m_aaaaa1")).body).sort(), ["p_aaaab1", "p_aaaab2", "p_aaaab4"]);
  assert.equal((await get(players + "&from=2025-09-04")).body.data.players.find((p) => p.id === "p_aaaab1").matches, 1);
  assert.deepEqual(ids((await get(players + "&stats=goals:1")).body), ["p_aaaab4"]); // 1.5 per match; P1 has 0.67
});

test("player read errors", { skip }, async () => {
  for (const bad of ["&pos=X", "&group=A", "&stats=rating:1", "&from=2025-13-01", "&match=bad", "&sort=nope", "&other=1"])
    assert.equal((await get(players + bad)).response.status, 400, bad);
  assert.equal((await get(players + "&generation=6")).response.status, 409);
});

test("a whole selection comes in one page, as its pages give it", { skip }, async () => {
  const base = "/api/read/players?season=2025/2026&leagues=all&basis=total&sort=name&direction=asc&minutes=0";
  const first = (await get(base + "&limit=2&page=1")).body;
  const paged = [...first.data.players];
  for (let page = 2; page <= first.pagination.pages; page++) paged.push(...(await get(base + "&limit=2&page=" + page)).body.data.players);
  assert.ok(first.pagination.pages > 1 && paged.length === first.pagination.total);
  const { response, body } = await get(base + "&whole=1");
  assert.equal(response.status, 200);
  assert.deepEqual(body.pagination, { page: 1, limit: 3000, total: paged.length, pages: 1, generation: "7" });
  assert.deepEqual(body.data.players, paged);
  // The page's size is the route's: a limit sent with it changes nothing.
  assert.deepEqual((await get(base + "&whole=1&limit=2")).body.pagination, body.pagination);
  assert.equal((await get(base + "&whole=1&page=2")).body.data.players.length, 0);
  assert.equal((await get(base + "&whole=0")).response.status, 400);
  assert.equal((await get("/api/dashboard/manifest")).body.capabilities.wholeSelection, true);
});

test("a player's profile carries his birth date and height when the base holds them", { skip }, async () => {
  const known = (await get("/api/players/p_aaaab2")).body.data;
  assert.deepEqual([known.name, known.birth_date, known.height_cm], ["Marc Petit", "1999-05-06", 181]);
  const unknown = (await get("/api/players/p_aaaab1")).body.data;
  assert.equal("birth_date" in unknown || "height_cm" in unknown, false);
});

test("player profiles publish known feet and only unambiguous active contract dates", { skip }, async () => {
  const { data: known } = (await get("/api/players/p_aaaab2")).body;
  assert.equal(known.preferred_foot, "both");
  assert.match(known.contract_until, /^\d{4}-\d{2}-\d{2}$/);
  assert.equal(known.contract_team, "Olympique Été");
  const { data: ambiguous } = (await get("/api/players/p_aaaab3")).body;
  assert.equal("preferred_foot" in ambiguous || "contract_until" in ambiguous, false);
});

test("a club's age profile counts known and unknown ages from played minutes only", { skip }, async () => {
  const { response, body } = await get("/api/teams/t_aaaaa1/age-profile?season=2025/2026");
  assert.equal(response.status, 200);
  assert.deepEqual(body.data, {
    id: "t_aaaaa1",
    season: "2025/2026",
    minutesByAge: [{ age: 26, minutes: 90 }, { age: null, minutes: 260 }],
  });
  assert.equal((await get("/api/teams/t_aaaaa1/age-profile")).response.status, 400);
});

test("snapshot expiry remains dated and separate from the confirmed contract", { skip }, async () => {
  const { data } = (await get("/api/players/p_aaaab2")).body;
  assert.deepEqual(
    [data.observed_contract_until, data.observed_contract_team, data.observed_contract_on],
    ["2027-06-30", "Former Club", "2026-07-06"],
  );
  assert.equal(data.contract_team, "Olympique Été");
  const { data: coverage } = (await get("/api/players/facts-coverage")).body;
  assert.equal(coverage.snapshot_matches, 1);
  assert.equal(coverage.observed_expiries, 1);
  assert.equal(coverage.confirmed_expiries, 2);
  assert.equal(coverage.market_value_players, 1);
  assert.equal(coverage.market_value_points, 2);
});

test("a season contract and dated market values are published without inventing a calendar expiry", { skip }, async () => {
  const { data: season } = (await get("/api/players/p_aaaab4")).body;
  assert.equal(season.contract_until, undefined);
  assert.equal(season.contract_until_season, 2099);
  assert.equal(season.contract_season_competition, "MLS");
  const { data } = (await get("/api/players/p_aaaab2")).body;
  assert.deepEqual([data.market_value_eur, data.market_value_updated_at], [15000000, "2026-06-02"]);
  assert.deepEqual((await get("/api/player-market-values?id=p_aaaab2")).body.data, {
    currency: "EUR", source: "Transfermarkt",
    history: [{ date: "2025-06-01", valueEur: 0 }, { date: "2026-06-02", valueEur: 15000000 }],
  });
  assert.equal((await get("/api/player-market-values?id=p_aaaab1")).response.status, 404);
  assert.equal((await get("/api/player-market-values?id=bad")).response.status, 400);
});

test("a player's passing partners of a season, the most exchanged first", { skip }, async () => {
  const { data } = (await get("/api/players/p_aaaab1/partners?season=2025/2026")).body;
  assert.deepEqual(data, { id: "p_aaaab1", season: "2025/2026", partners: [
    { id: "p_aaaab2", name: "Marc Petit", given: 10, received: 4, matches: 2 },
    { id: "p_aaaab4", name: "Cristiano Test", given: 2, received: 0, matches: 1 },
  ] });
  // A player without a network that season, a missing or malformed season.
  assert.equal((await get("/api/players/p_aaaab3/partners?season=2025/2026")).response.status, 404);
  assert.equal((await get("/api/players/p_aaaab1/partners?season=2024/2025")).response.status, 404);
  assert.equal((await get("/api/players/p_aaaab1/partners")).response.status, 400);
  assert.equal((await get("/api/players/p_aaaab1/partners?season=2025")).response.status, 400);
});

test("the players whose season's profile is the closest to a player's", { skip }, async () => {
  const { data } = (await get("/api/players/p_aaaab1/similar?season=2025/2026")).body;
  assert.deepEqual([data.id, data.season, data.compared], ["p_aaaab1", "2025/2026", 2]);
  // 102 at a distance of 5, 103 at 10: the median is 7.5. The player of the women's competition is not compared with him.
  assert.deepEqual(data.similar.map((p) => [p.id, p.name, p.similarity, p.minutes]), [["p_aaaab2", "Marc Petit", 33, 800], ["p_aaaab3", "Hugo Sud", 0, 700]]);
  // The club, role and score come from the power ranking when the player is in it.
  const ranked = data.similar.filter((p) => p.role);
  assert.ok(ranked.every((p) => typeof p.position === "string" && p.position.length > 0));
  // Alone in her pool: nobody to compare with.
  assert.equal((await get("/api/players/p_aaaab4/similar?season=2025/2026")).response.status, 404);
  assert.equal((await get("/api/players/p_aaaab1/similar?season=2024/2025")).response.status, 404);
  assert.equal((await get("/api/players/p_aaaab1/similar")).response.status, 400);
});

test("the similarity runs from 100 for the same profile to 0 at the median distance", async () => {
  const { similarity } = await import("../src/routes/profiles.mjs");
  assert.deepEqual([similarity(0, 12), similarity(3, 12), similarity(12, 12), similarity(30, 12), similarity(1, 0)], [100, 75, 0, 0, 0]);
});

test("what followed a club's first change of each match", { skip }, async () => {
  const { data } = (await get("/api/teams/t_aaaaa1/substitutions?season=2025/2026")).body;
  // Match 1: leading 2-0 at its first change (65'), won. Match 5: level at 60', drawn. Match 3 has no change recorded.
  assert.deepEqual(data, { id: "t_aaaaa1", season: "2025/2026", framing: "descriptive_non_causal", matches: 2, pointsThen: 4, points: 4, gained: 0, minute: 63,
    leading: { matches: 1, pointsThen: 3, points: 3 }, level: { matches: 1, pointsThen: 1, points: 1 }, behind: { matches: 0, pointsThen: 0, points: 0 }, substitutes: [] });
  assert.equal((await get("/api/teams/t_aaaaa3/substitutions?season=2025/2026")).response.status, 404);
  assert.equal((await get("/api/teams/t_aaaaa1/substitutions")).response.status, 400);
});

test("points before and after the changes, by the state of the score", async () => {
  const { changeImpact } = await import("../src/routes/profiles.mjs");
  const row = (thenFor, thenAgainst, goalsFor, goalsAgainst, minute = 60, complete = true) =>
    ({ change_minute: minute, goals_for_then: thenFor, goals_against_then: thenAgainst, goals_for: goalsFor, goals_against: goalsAgainst, complete });
  const impact = changeImpact([
    row(0, 1, 2, 1, 55), // behind, then won: +3
    row(0, 1, 1, 1, 46), // behind, then drawn: +1
    row(1, 0, 1, 1, 70), // leading, then drawn: -2
    row(0, 0, 0, 0, 65), // level, stayed level
    row(0, 2, 3, 2, 30, false), // a timeline that does not give the final score is left out
  ]);
  assert.deepEqual(impact, { framing: "descriptive_non_causal", matches: 4, pointsThen: 4, points: 6, gained: 2, minute: 59,
    leading: { matches: 1, pointsThen: 3, points: 1 }, level: { matches: 1, pointsThen: 1, points: 1 }, behind: { matches: 2, pointsThen: 0, points: 4 } });
  assert.equal(changeImpact([]).matches, 0);
});

test("a player's season by half", { skip }, async () => {
  // The seed's two halves of p_aaaab1 are incomplete (VI-23 B3: the first has no tackles and
  // no recoveries, the second no duels won, dribbles or recoveries): no totals, never a 0.
  // Prior contract (129): 404. Each metric's own coverage (audit 15c, 137; FAILURE_MODES §4.1)
  // serves what was observed, an unpublished metric unknown. Complete halves are read in
  // player-halves.test.mjs.
  const { response, body } = await get("/api/players/p_aaaab1/halves?season=2025/2026");
  assert.equal(response.status, 200);
  const stat = (sum) => ({ sum, count: 1, minutes: 45 }), none = { sum: null, count: 0, minutes: 0 };
  const half = (stats) => ({ matches: 1, minutes: 45, excluded: { matches: 1, minutes: 45 }, stats });
  assert.deepEqual(body.data, {
    id: "p_aaaab1", season: "2025/2026", first: null, second: null,
    coverage: {
      first: half({ goals: stat(2), shots: stat(3), xg: stat(0.9), touches_box: stat(4), dribbles: stat(1), passes: stat(8), touches: stat(20), duels_won: stat(3), tackles: none, recoveries: none }),
      second: half({ goals: stat(0), shots: stat(1), xg: stat(0.3), touches_box: stat(2), dribbles: none, passes: stat(12), touches: stat(25), duels_won: none, tackles: stat(1), recoveries: none }),
    },
  });
  // A player without any half of the season.
  assert.equal((await get("/api/players/p_aaaab3/halves?season=2025/2026")).response.status, 404);
  assert.equal((await get("/api/players/p_aaaab1/halves")).response.status, 400);
});

test("a keeper's shots faced: the goals they should have given, the goals they gave, his place", async () => {
  const { keeperStanding } = await import("../src/routes/profiles.mjs");
  const others = Array.from({ length: 9 }, (_, i) => ({ own: false, shots: 100, goals: 30, xgot: 32 + i }));
  // 40 shots worth 14.3 goals for 11 conceded: 3.3 prevented, 8.3 raw per 100, 3.3 EB-shrunk per 100 (prior 60 shots -> rank 6 of 10).
  assert.deepEqual(keeperStanding([{ own: true, shots: 40, goals: 11, xgot: 14.3 }, ...others, { own: false, shots: 12, goals: 0, xgot: 6 }]),
    { shots: 40, goals: 11, xgot: 14.3, prevented: 3.3, per100: 8.3, shrunkPer100: 3.3, rank: 6, keepers: 10 });
  // Too few shots faced: his figures, without a place; a player who faced none has no reading.
  assert.deepEqual(keeperStanding([{ own: true, shots: 12, goals: 5, xgot: 3.5 }, ...others]), { shots: 12, goals: 5, xgot: 3.5, prevented: -1.5, per100: -12.5, shrunkPer100: -2.1 });
  assert.equal(keeperStanding(others), null);
});

test("a player no shot on target names as its keeper has no such reading", { skip }, async () => {
  // The view behind the route is checked on shots of its own in backend/tests/test_models.py.
  assert.equal((await get("/api/players/p_aaaab1/faced?season=2025/2026")).response.status, 404);
  assert.equal((await get("/api/players/p_aaaab3/faced")).response.status, 400);
});

test("a player's action values of his league season, placed among his role", { skip }, async () => {
  const { data } = (await get("/api/players/p_aaaab1/actions?season=2025/2026")).body;
  assert.deepEqual(data, {
    id: "p_aaaab1", season: "2025/2026", competition: { id: data.competition.id, name: "Ligue 1" },
    role: "centre_forward", position: "Avant-centre", minutes: 1260, peers: 24,
    values: [
      { key: "vaep", value: 0.413, rank: 3, percentile: 89.6, offensive: 0.439, defensive: -0.027 },
      { key: "pv", value: 0.387, rank: 5, percentile: 81.3, offensive: 0.38, defensive: 0.007 },
      { key: "xt", value: 0.083, rank: 14, percentile: 43.8 },
    ],
    method: { version: "actions-v2", computedAt: "2025-09-06T03:13:00.000Z" },
  });
  assert.match(data.competition.id, /^l_/);
  // Too few players of his role in his league: his values, without a place; a part the source did not send is left out.
  const alone = (await get("/api/players/p_aaaab2/actions?season=2025/2026")).body.data;
  assert.deepEqual([alone.peers, alone.values], [7, [{ key: "vaep", value: 0.151, offensive: 0.14, defensive: 0.011 }, { key: "pv", value: 0.13 }, { key: "xt", value: 0.091 }]]);
  assert.equal((await get("/api/players/p_aaaab3/actions?season=2025/2026")).response.status, 404);
  assert.equal((await get("/api/players/p_aaaab1/actions?season=2024/2025")).response.status, 404);
  assert.equal((await get("/api/players/p_aaaab1/actions")).response.status, 400);
});

test("a club's most used passing triangle and its most linked pair", { skip }, async () => {
  // The seed's edges of team 1: 101-102 (7+4+3), 101-104 (2), 102-104 (9).
  const { data } = (await get("/api/teams/t_aaaaa1/passing?season=2025/2026")).body;
  assert.deepEqual([data.triangle.passes, data.triangle.players.map((p) => p.id)], [25, ["p_aaaab1", "p_aaaab2", "p_aaaab4"]]);
  assert.deepEqual([data.pair.passes, data.pair.players.map((p) => p.name)], [14, ["Élie Durand", "Marc Petit"]]);
  assert.equal((await get("/api/teams/t_aaaaa3/passing?season=2025/2026")).response.status, 404);
});

test("the triangle needs its three sides", async () => {
  const { passingTriangle } = await import("../src/routes/profiles.mjs");
  const found = passingTriangle([{ a: 1, b: 2, passes: 50 }, { a: 2, b: 3, passes: 5 }, { a: 1, b: 3, passes: 4 }, { a: 4, b: 5, passes: 60 }, { a: 5, b: 6, passes: 40 }, { a: 4, b: 7, passes: 0 }]);
  // 4-5-6 exchanges more in total but 4 and 6 never pass to each other: no triangle there.
  assert.deepEqual(found, { triangle: { players: [1, 2, 3], passes: 59 }, pair: { players: [4, 5], passes: 60 } });
  assert.deepEqual(passingTriangle([{ a: 1, b: 2, passes: 3 }]), { triangle: null, pair: { players: [1, 2], passes: 3 } });
  assert.deepEqual(passingTriangle([]), { triangle: null, pair: null });
});

test("the absence a player is coming back from, with the base's curve for its length", { skip }, async () => {
  const { data } = (await get("/api/players/p_aaaab2/return")).body;
  assert.deepEqual(data, {
    id: "p_aaaab2", team: { id: "t_aaaaa1", name: "Olympique Été" },
    absence: { from: "2025-08-16", returnedOn: "2025-09-27", days: 42, matchesMissed: 5 },
    matchesBack: 2, minutesBack: 52, usualMinutes: 84,
    curve: [{ match: 1, returns: 7000, share: 0.69 }, { match: 2, returns: 6000, share: 0.89 }, { match: 3, returns: 5000, share: 0.98 }],
  });
  // A player who is not coming back from anything; a parameter the route does not take.
  assert.equal((await get("/api/players/p_aaaab1/return")).response.status, 404);
  assert.equal((await get("/api/players/p_aaaab2/return?season=2025/2026")).response.status, 400);
});
