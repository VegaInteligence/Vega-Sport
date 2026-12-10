// The reports (/rapport): what the builders make of the API's reads, and the thread's text.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { localizeReportThread, translateDetail } from "../dashboard/frontend/src/i18n/details-client.js";
import { buildClubReport, buildMatchReport, buildPlayerReport, currentSeason, gradeOf, loadReport, reportKind } from "../dashboard/frontend/src/server/report-data.js";
import { reportImageUrl, reportSlug, reportThread } from "../dashboard/frontend/src/services/reports.js";

const today = new Date("2026-11-16T10:00:00Z");
const side = (id, name, score, xg) => ({ id, name, score, xg, imageUrl: null });

test("a report's kind and season come from its id and the day", () => {
  assert.deepEqual(["p_217YMB", "t_4NZcri", "m_3s9Uyk", "x", ""].map(reportKind), ["player", "club", "match", null, null]);
  assert.equal(currentSeason(today), "2026/2027");
  assert.equal(currentSeason(new Date("2026-03-01T00:00:00Z")), "2025/2026");
  assert.equal(gradeOf(0), 50);
  assert.equal(gradeOf(4), 90.9);
});

test("a player's season: totals, per 90, the season grade of 20 minutes or more, his matches", () => {
  const read = { data: {
    matches: [
      { id: "m1", date: "2026-08-20", home: side("t1", "Real Madrid", 2, 1.5), away: side("t2", "Espanyol", 1, 0.4) },
      { id: "m2", date: "2026-08-27", home: side("t3", "Sevilla", 0, 0.2), away: side("t1", "Real Madrid", 0, 1.1) },
      { id: "m3", date: "2026-09-03", home: side("t1", "Real Madrid", 1, 0.9), away: side("t4", "Getafe", 2, 1.0) },
    ],
    appearances: [
      { playerId: "p_aaaaa1", matchId: "m1", teamId: "t1", team: "Real Madrid", league: "LaLiga", minutes: 90, grade: 80, gradeZ: 2.4, goals: 2, assists: 0, xg: 1.2, shots: 4 },
      { playerId: "p_aaaaa1", matchId: "m2", teamId: "t1", team: "Real Madrid", league: "LaLiga", minutes: 90, grade: 50, gradeZ: 0, goals: 0, assists: 1, xg: 0.3, shots: 2 },
      { playerId: "p_aaaaa1", matchId: "m3", teamId: "t1", team: "Real Madrid", league: "LaLiga", minutes: 10, grade: 95, gradeZ: 5, goals: 0, assists: 0, xg: 0.1, shots: 1 },
    ] } };
  const r = buildPlayerReport({ id: "p_aaaaa1", season: "2026/2027", read, power: null, profile: { data: { name: "Kylian", birth_date: "1998-12-20" } }, values: null }, today);
  assert.deepEqual([r.seasonStats.matches, r.seasonStats.minutes, r.seasonStats.totals.goals, r.seasonStats.per90.goals], [3, 190, 2, 0.95]);
  // The 10-minute match is left out of the grade: z̄ = (90·2.4 + 90·0) / 180 = 1.2.
  assert.equal(r.seasonStats.grade, gradeOf(1.2));
  assert.equal(r.player.age, 27);
  assert.deepEqual(r.appearances.map((a) => [a.opponent, a.home, a.score, a.result]), [["Espanyol", true, "2-1", "V"], ["Sevilla", false, "0-0", "N"], ["Getafe", true, "1-2", "D"]]);
  assert.deepEqual(r.best.map((a) => a.matchId), ["m1", "m2"]);
  assert.match(reportThread(r), /^Kylian \(Real Madrid\) en six images\. 2 buts et 1 passe décisive en 3 matchs cette saison\.\nvegasport\.vercel\.app$/);
});

// The report's value curve names the clubs he joined as the player page does (same rules:
// tests/player-transfer-curve.test.mjs). Failure modes: transfers not read → the valuations'
// clubs stand in; neither → no club, the curve as before; a club without a crest keeps its name
// (the card draws its initials); the history itself stays { date, valueEur }.
test("a player's value curve: the clubs he joined, from his transfers or else his valuations", () => {
  const read = { data: { matches: [], appearances: [] } };
  const club = (id, name) => ({ id, name, image_url: `https://img.test/${id}.png` });
  const history = [
    { date: "2020-01-01", valueEur: 1e6, club: { name: "Tours FC" } },
    { date: "2022-01-01", valueEur: 5e6, club: club("t_a", "Arsenal") },
    { date: "2024-01-01", valueEur: 3e6, club: club("t_c", "Chelsea") },
  ];
  const values = { data: { source: "Transfermarkt", history } };
  const transfers = { data: { transfers: [
    { date: "2021-07-01", kind: "transfer", feeEur: 2e6, from: { name: "Tours FC" }, to: club("t_a", "Arsenal") },
    { date: "2023-01-31", kind: "loan", feeEur: null, from: club("t_a", "Arsenal"), to: club("t_c", "Chelsea") },
    { date: "2025-07-01", kind: "free", feeEur: null, from: club("t_c", "Chelsea"), to: null },
  ] } };
  const build = (extra) => buildPlayerReport({ id: "p_aaaaa1", season: "2026/2027", read, power: null, profile: null, ...extra }, today).values;
  const drawn = build({ values, transfers });
  assert.deepEqual(drawn.clubs, [
    { at: "2020-01-01", name: "Tours FC", imageUrl: null },
    { at: "2021-07-01", name: "Arsenal", imageUrl: "https://img.test/t_a.png" },
    { at: "2023-01-31", name: "Chelsea", imageUrl: "https://img.test/t_c.png" },
  ]);
  assert.deepEqual(drawn.history, history.map(({ date, valueEur }) => ({ date, valueEur })));
  // Transfers not read: each club at the first valuation made there.
  assert.deepEqual(build({ values, transfers: null }).clubs.map((c) => `${c.at} ${c.name}`), ["2020-01-01 Tours FC", "2022-01-01 Arsenal", "2024-01-01 Chelsea"]);
  // Neither transfers nor a club on the valuations, or no valuation at all.
  assert.deepEqual(build({ values: { data: { history: history.map(({ date, valueEur }) => ({ date, valueEur })) } }, transfers: null }).clubs, []);
  assert.deepEqual(build({ values: null, transfers }).clubs, []);
});

test("a club's season: record, top players, projection and coming matches", () => {
  const read = { data: {
    teams: [{ id: "t1", name: "Real Madrid", country: "ESP" }],
    competitions: [{ id: "l1", name: "LaLiga", country: "ESP" }, { id: "l2", name: "Champions League", country: "INT-2" }],
    matches: [
      { id: "m1", status: "finished", date: "2026-08-20", home: side("t1", "Real Madrid", 2, 1.5), away: side("t2", "Espanyol", 1, 0.4) },
      { id: "m2", status: "finished", date: "2026-08-27", home: side("t3", "Sevilla", 1, 0.2), away: side("t1", "Real Madrid", 0, 1.1) },
    ],
    fixtures: [{ id: "m9", status: "not_started", date: "2026-11-21", time_utc: "2026-11-21T20:00:00Z", home_team: { id: "t1" }, away_team: { id: "t5", name: "Celta Vigo" }, league: { name: "LaLiga" } }],
    appearances: [
      { playerId: "p1", teamId: "t1", name: "Güler", minutes: 180, gradeZ: 1, goals: 1, assists: 1 },
      { playerId: "p2", teamId: "t1", name: "Mbappé", minutes: 170, gradeZ: 2, goals: 2, assists: 0 },
      { playerId: "p3", teamId: "t1", name: "Rarely", minutes: 20, gradeZ: 5, goals: 0, assists: 0 },
    ] } };
  const projection = { competition: "l1", teams: [
    { id: "t9", name: "Barcelona", played: 12, points: 33, projectedPoints: 96, places: [0.6, 0.4, 0, 0] },
    { id: "t1", name: "Real Madrid", played: 12, points: 30, projectedPoints: 92.7, places: [0.322, 0.6, 0.074, 0.004] },
  ] };
  const r = buildClubReport({ id: "t1", season: "2026/2027", read, clubs: { rows: [{ teamId: "t1", rank: 5, score: 93.4, elo: 1961, eloChange: 50 }] }, projection,
    forecasts: { m9: { forecast: { home: 0.8495, draw: 0.1054, away: 0.0452 } } } }, today);
  assert.deepEqual([r.record.wins, r.record.losses, r.record.goalsFor, r.record.points], [1, 1, 2, 3]);
  // A regular plays 270 minutes or more: none here, so nobody is ranked; the list holds them all.
  assert.deepEqual([r.top.length, r.players.map((p) => p.name)], [0, ["Güler", "Mbappé", "Rarely"]]);
  assert.deepEqual([r.outlook.position, r.outlook.title, r.outlook.top4, r.club.league], [2, 32.2, 100, "LaLiga"]);
  assert.equal(r.outlook.replays, null);
  const replayed = buildClubReport({
    id: "t1", season: "2026/2027", read, clubs: { rows: [] },
    projection: { ...projection, model: { replays: 10_000 } },
  }, today);
  assert.equal(replayed.outlook.replays, 10_000);
  assert.deepEqual(r.upcoming.map((m) => [m.opponent, m.win, m.draw, m.loss]), [["Celta Vigo", 85, 11, 5]]);
  assert.match(reportThread(r), /Score Vega 93,4\/100|Score Vega 93\/100/);
});

// GH139-h/i (FAILURE_MODES_OPTIMISATIONS.md, written before the change): a fixture of the club read carries its match's
// forecast (null without one); one without the field (an API before GH139) is read on its own, as before.
test("GH139-h/i: the club report's next matches take their forecast from the club read, the others their own read", async () => {
  const club = "t_aaaaa2", side = (id, name) => ({ id, name, image_url: null });
  const shares = { m1: { home: 0.5123, draw: 0.2501, away: 0.2376 }, m2: { home: 0.2, draw: 0.3, away: 0.5 }, m3: null, m4: { home: 0.6, draw: 0.2, away: 0.2 } };
  const coming = (id, day, home, away, carried) => ({ id, status: "not_started", date: day, time_utc: `${day}T19:00:00Z`,
    home_team: side(...home), away_team: side(...away), league: { id: "l1", name: "LaLiga" }, ...(carried.includes(id) && { forecast: shares[id] }) });
  async function report(carried) {
    const asked = [];
    const get = async (path, params = {}) => {
      if (path === "/api/forecasts/match") {
        asked.push(params.match);
        return shares[params.match] && { match: params.match, forecast: { ...shares[params.match], homeGoals: 1.6, awayGoals: 1, score: [1, 0] } };
      }
      // A season the site publishes and a club the API knows (report-endpoints.test.mjs: S1, E1).
      if (path === "/api/dashboard/manifest") return { seasons: [{ id: "2026/2027" }] };
      if (path === `/api/teams/${club}`) return { data: { id: club, name: "Real Madrid" } };
      if (path !== "/api/read/club") return null;
      return { data: { teams: [{ id: club, name: "Real Madrid" }], competitions: [{ id: "l1", name: "LaLiga", country: "ESP" }], matches: [], appearances: [],
        fixtures: [
          coming("m4", "2026-12-20", [club, "Real Madrid"], ["t5", "Celta Vigo"], carried),
          coming("m3", "2026-12-06", ["t4", "Getafe"], [club, "Real Madrid"], carried),
          coming("m2", "2026-11-29", ["t3", "Sevilla"], [club, "Real Madrid"], carried),
          coming("m1", "2026-11-21", [club, "Real Madrid"], ["t2", "Espanyol"], carried),
        ] } };
    };
    const r = await loadReport(club, { season: "2026/2027", get, today });
    return { asked, upcoming: r.upcoming.map((m) => [m.id, m.home, m.win, m.draw, m.loss]) };
  }
  // The three next matches, the club's own share first: the home share at home, the away share away.
  const want = [["m1", true, 51, 25, 24], ["m2", false, 50, 30, 20], ["m3", false, null, null, null]];
  assert.deepEqual(await report(["m1", "m2", "m3", "m4"]), { asked: [], upcoming: want });
  assert.deepEqual(await report([]), { asked: ["m1", "m2", "m3"], upcoming: want });
  assert.deepEqual(await report(["m1", "m3"]), { asked: ["m2"], upcoming: want });
});

test("a match: its statistics read from the « All » period, the best grades and the forecast at kick-off", () => {
  const r = buildMatchReport({ id: "m_aaaaa1",
    match: { data: { date: "2026-11-07", home_team: { id: "t1", name: "Valencia" }, away_team: { id: "t2", name: "Real Madrid" }, score_home: 0, score_away: 3 } },
    stats: { data: { periods: [{ period: "FirstHalf", groups: [{ items: [{ key: "expected_goals", home: "0.06", away: "0.76" }] }] },
      { period: "All", groups: [{ items: [{ key: "expected_goals", home: "0.16", away: "2.20" }, { key: "accurate_passes", home: "223 (79%)", away: "565 (91%)" }] }] }] } },
    grades: { grades: [{ playerId: "p1", teamId: "t2", name: "Güler", grade: 74.3 }, { playerId: "p2", teamId: "t1", name: "Guerra", grade: 53 }, { playerId: "p3", teamId: "t2", name: "Mbappé", grade: 66.3 }] },
    live: { points: [{ minute: 0, home: 0.1, draw: 0.17, away: 0.73 }, { minute: 90, home: 0, draw: 0, away: 1 }], events: [{ minute: 28, kind: "goal", side: "away" }] } }, today);
  assert.deepEqual(r.stats.map((s) => [s.key, s.home, s.away]), [["expected_goals", 0.16, 2.2], ["accurate_passes", 223, 565]]);
  assert.deepEqual([r.best.away.map((p) => p.name), r.playerOfMatch.name, r.before], [["Güler", "Mbappé"], "Güler", { home: 10, draw: 17, away: 73 }]);
  assert.equal(reportThread(r), "Valencia 0–3 Real Madrid en six images. xG 0,16–2,20. Joueur du match : Güler, 74/100.\nvegasport.vercel.app");
  assert.equal(reportSlug(r), "vega-valencia-real-madrid");
  assert.equal(reportImageUrl("m_aaaaa1", 3), "/api/rapport/image?id=m_aaaaa1&n=3");
});

test("the match report's share text rounds the same exact grade as its image", () => {
  const match = {
    kind: "match",
    match: { home: { name: "Orenburg", score: 0 }, away: { name: "CSKA", score: 1 } },
    playerOfMatch: { name: "Krugovoy", grade: 78.5, gradeExact: 78.47 },
  };
  const en = JSON.parse(readFileSync(new URL("../dashboard/frontend/public/i18n/details/en.json", import.meta.url), "utf8"));
  const french = (key, vars) => translateDetail({}, key, vars);
  const english = (key, vars) => translateDetail(en, key, vars);
  assert.match(reportThread(match), /Krugovoy, 78\/100/);
  assert.match(localizeReportThread(match, french), /Krugovoy, 78\/100/);
  assert.match(localizeReportThread(match, english, "en", "en-US"), /Krugovoy, 78\/100/);

  const old = { ...match, playerOfMatch: { name: "Krugovoy", grade: 78.5 } };
  assert.match(reportThread(old), /Krugovoy, 79\/100/);
  assert.match(localizeReportThread(old, french), /Krugovoy, 79\/100/);
});
