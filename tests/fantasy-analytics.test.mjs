import test from "node:test";
import assert from "node:assert/strict";
import {
  buildBookmarkletCode,
  buildClubFixtureMatrix,
  buildGameweekPlanner,
  compareRivalSquads,
  computeDeadlineReadiness,
  computeEloFdr,
  estimateLiveFantasyFromVega,
  findTransferUpgrades,
  fixtureLiveFantasySummary,
  formatDeadlineCountdown,
  parseImportedRosterParam,
  summarizeFantasyHistory,
} from "../dashboard/frontend/src/services/fantasy-analytics.js";
import {
  clearFantasyCache,
  fetchFantasyHistory,
  fetchFantasyLiveGameweek,
  fetchFantasyMarket,
  fetchFantasyRivalSquad,
} from "../dashboard/frontend/src/server/fantasy-sync.js";
import { evaluateFantasyClub } from "../dashboard/frontend/src/services/fantasy-scoring.js";

function jsonResp(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } });
}

test("#1 compareRivalSquads identifies shared template, differentials, captaincy, and xPts edge", () => {
  const mySquad = {
    totalPoints: 890,
    eventPoints: 64,
    players: [
      { externalId: "10", name: "Bukayo Saka", position: "M", isCaptain: true, isBench: false, vegaPlayerId: "p_saka" },
      { externalId: "20", name: "Erling Haaland", position: "F", isCaptain: false, isBench: false, vegaPlayerId: "p_haal" },
      { externalId: "30", name: "Bench GK", position: "G", isCaptain: false, isBench: true, vegaPlayerId: "p_bgk" },
    ],
  };
  const rivalSquad = {
    totalPoints: 870,
    eventPoints: 58,
    players: [
      { externalId: "10", name: "Bukayo Saka", position: "M", isCaptain: false, isBench: false, vegaPlayerId: "p_saka" },
      { externalId: "40", name: "Mohamed Salah", position: "M", isCaptain: true, isBench: false, vegaPlayerId: "p_salah" },
    ],
  };
  const rowsById = new Map([
    ["p_saka", { playerId: "p_saka", name: "B. Saka", matches: 10, minutes: 85, grade: 7.4, totals: { goals: 5, assists: 5, xg: 4.8, xa: 4.2 } }],
    ["p_haal", { playerId: "p_haal", name: "E. Haaland", matches: 10, minutes: 88, grade: 7.6, totals: { goals: 11, assists: 1, xg: 9.5, xa: 1.0 } }],
    ["p_salah", { playerId: "p_salah", name: "M. Salah", matches: 10, minutes: 86, grade: 7.5, totals: { goals: 7, assists: 4, xg: 6.2, xa: 3.1 } }],
  ]);

  const cmp = compareRivalSquads(mySquad, rivalSquad, { providerId: "fpl", rowsById });
  assert.equal(cmp.shared.length, 1);
  assert.equal(cmp.shared[0].externalId, "10");
  assert.equal(cmp.myDifferentials.length, 1);
  assert.equal(cmp.myDifferentials[0].externalId, "20");
  assert.equal(cmp.rivalDifferentials.length, 1);
  assert.equal(cmp.rivalDifferentials[0].externalId, "40");
  assert.equal(cmp.sameCaptain, false);
  assert.equal(cmp.myCaptain.externalId, "10");
  assert.equal(cmp.rivalCaptain.externalId, "40");
  assert.equal(cmp.pointsGap, 20);
  assert.equal(cmp.gwGap, 6);
  assert.ok(Number.isFinite(cmp.projectedEdge));
});

test("#2 summarizeFantasyHistory calculates best rank, bench regret, transfer hits, and remaining chips", () => {
  const summary = summarizeFantasyHistory({
    rounds: [
      { gameweek: 1, points: 72, totalPoints: 72, overallRank: 450000, benchPoints: 11, transfers: 0, transfersCost: 0 },
      { gameweek: 2, points: 54, totalPoints: 126, overallRank: 620000, benchPoints: 14, transfers: 2, transfersCost: 4 },
      { gameweek: 3, points: 88, totalPoints: 214, overallRank: 120000, benchPoints: 6, transfers: 1, transfersCost: 0 },
    ],
    chips: [{ name: "wildcard", gameweek: 2 }],
  });
  assert.equal(summary.bestRank, 120000);
  assert.equal(summary.bestRankGw, 3);
  assert.equal(summary.worstRank, 620000);
  assert.equal(summary.totalBenchPoints, 31);
  assert.equal(summary.totalTransferHits, 4);
  assert.equal(summary.bestGwPoints, 88);
  assert.equal(summary.bestGw, 3);
  const wc = summary.chipStates.find((c) => c.id === "wildcard");
  const fh = summary.chipStates.find((c) => c.id === "freehit");
  assert.equal(wc.used, true);
  assert.equal(wc.gameweek, 2);
  assert.equal(fh.used, false);
});

test("#3 & #4 Vega Elo FDR, Gameweek Planner (Captain/Bench/Differentials), and Transfer Upgrade Finder", () => {
  // Strong home favorite -> FDR 1; big away underdog -> FDR 5
  assert.equal(computeEloFdr(2050, 1750, true).fdr, 1);
  assert.equal(computeEloFdr(1700, 2050, false).fdr, 5);

  const now = Date.UTC(2026, 11, 7, 12, 0, 0);
  const clubElo = new Map([
    ["t_ars", { elo: 2020 }],
    ["t_sou", { elo: 1710 }],
    ["t_mci", { elo: 2040 }],
    ["t_eve", { elo: 1790 }],
  ]);
  const fixtures = [
    {
      id: "m_1",
      status: "not_started",
      time_utc: new Date(now + 48 * 3600_000).toISOString(),
      home_team: { id: "t_ars", name: "Arsenal" },
      away_team: { id: "t_sou", name: "Southampton" },
      round_name: "16",
    },
    {
      id: "m_2",
      status: "not_started",
      time_utc: new Date(now + 48 * 3600_000).toISOString(),
      home_team: { id: "t_eve", name: "Everton" },
      away_team: { id: "t_mci", name: "Manchester City" },
      round_name: "16",
    },
  ];
  const matrix = buildClubFixtureMatrix(fixtures, clubElo, { now, count: 4 });
  assert.equal(matrix.get("t_ars")[0].fdr, 1);
  assert.equal(matrix.get("t_ars")[0].isHome, true);
  assert.equal(matrix.get("t_sou")[0].fdr, 5);

  const squad = {
    nextGameweek: 16,
    nextDeadline: new Date(now + 3 * 3600_000).toISOString(),
    players: [
      { externalId: "1", name: "Bukayo Saka", clubName: "Arsenal", position: "M", isCaptain: false, isBench: false, vegaPlayerId: "p_saka", vegaTeamId: "t_ars", ownership: 38, price: 10.1 },
      { externalId: "2", name: "Struggling Mid", clubName: "Southampton", position: "M", isCaptain: false, isBench: false, vegaPlayerId: "p_weak", vegaTeamId: "t_sou", availability: "d", chanceOfPlaying: 50, price: 6.5 },
      { externalId: "3", name: "Bench Mid", clubName: "Everton", position: "M", isCaptain: false, isBench: true, vegaPlayerId: "p_bench", vegaTeamId: "t_eve" },
    ],
  };
  const rowsById = new Map([
    ["p_saka", { playerId: "p_saka", name: "B. Saka", team: "Arsenal", teamId: "t_ars", matches: 10, minutes: 86, grade: 7.6, totals: { goals: 6, assists: 6, xg: 5.5, xa: 5.0 } }],
    ["p_weak", { playerId: "p_weak", name: "S. Mid", team: "Southampton", teamId: "t_sou", matches: 10, minutes: 48, grade: 6.1, totals: { goals: 0, assists: 1, xg: 0.8, xa: 0.7 } }],
    ["p_bench", { playerId: "p_bench", name: "B. Mid", team: "Everton", teamId: "t_eve", matches: 10, minutes: 78, grade: 6.7, totals: { goals: 2, assists: 2, xg: 2.1, xa: 1.8 } }],
  ]);
  const cohortRows = [
    ...rowsById.values(),
    { playerId: "p_diff", name: "Martin Odegaard", team: "Arsenal", teamId: "t_ars", matches: 10, minutes: 88, grade: 7.7, profile: { role: { group: "M" } }, totals: { goals: 5, assists: 7, xg: 4.5, xa: 6.4 } },
  ];
  const marketPlayers = [
    { name: "Martin Odegaard", webName: "Odegaard", clubName: "Arsenal", position: "M", price: 8.3, ownership: 9.2, availability: "a", chanceOfPlaying: 100 },
  ];

  const report = evaluateFantasyClub("fpl", squad, rowsById);
  const planner = buildGameweekPlanner({
    providerId: "fpl",
    squad,
    evaluatedPlayers: report.players,
    fixtures,
    clubEloByTeamId: clubElo,
    cohortRows,
    marketPlayers,
    now,
  });

  assert.equal(planner.captainPicks[0].playerId, "p_saka");
  assert.equal(planner.starterFlags.length, 1);
  assert.equal(planner.starterFlags[0].playerId, "p_weak");
  assert.equal(planner.differentials.length, 1);
  assert.equal(planner.differentials[0].playerId, "p_diff");

  const upgrades = findTransferUpgrades({
    outgoingPlayer: report.players[1], // p_weak (M)
    cohortRows,
    squadPlayerIds: new Set(["p_saka", "p_weak", "p_bench"]),
    providerId: "fpl",
    fixtures,
    clubEloByTeamId: clubElo,
    marketPlayers,
    now,
  });
  assert.equal(upgrades.length, 1);
  assert.equal(upgrades[0].playerId, "p_diff");
  assert.ok(upgrades[0].xPtsDelta > 2);
  assert.equal(upgrades[0].price, 8.3);

  // #7 Deadline Readiness
  const countdown = formatDeadlineCountdown(squad.nextDeadline, now);
  assert.equal(countdown.locked, false);
  assert.equal(countdown.urgent, true);
  assert.equal(countdown.hours, 3);
  const readiness = computeDeadlineReadiness(squad, planner, { now });
  assert.equal(readiness.status, "warn");
  assert.equal(readiness.flagCount, 1);
  assert.equal(readiness.topCaptain.playerId, "p_saka");
});

test("#5 estimateLiveFantasyFromVega & fixtureLiveFantasySummary score live goals/assists/CS/cards", () => {
  const squad = {
    gameweek: 16,
    players: [
      { externalId: "1", name: "Kylian Mbappé", webName: "Mbappé", position: "F", isCaptain: true, isBench: false, vegaPlayerId: "p_km", vegaTeamId: "t_rma" },
      { externalId: "2", name: "Bench Def", webName: "Def", position: "D", isCaptain: false, isBench: true, vegaPlayerId: "p_def", vegaTeamId: "t_rma" },
    ],
  };
  const fixtures = [
    { id: "m_live1", status: "in_play", home_team: { id: "t_rma", name: "Real Madrid" }, away_team: { id: "t_sev", name: "Sevilla" } },
  ];
  const liveScores = {
    m_live1: {
      status: "in_play",
      minute: 68,
      score: { home: 2, away: 0 },
      events: [
        { type: "goal", playerId: "p_km", playerName: "Mbappé", assistPlayerId: "p_def" },
        { type: "yellow_card", playerId: "p_def" },
      ],
    },
  };
  const live = estimateLiveFantasyFromVega({ providerId: "laliga_fantasy", squad, fixtures, liveScores });
  assert.equal(live.isLive, true);
  assert.equal(live.playingCount, 1);
  // Mbappé: 2 (68m) + 4 (F goal) = 6 * 2 (captain) = 12
  assert.equal(live.liveTotal, 12);
  // Bench Def: 2 (68m) + 3 (assist) + 4 (CS) - 1 (YC) = 8
  assert.equal(live.benchTotal, 8);

  const pill = fixtureLiveFantasySummary(liveScores.m_live1, new Set(["p_km", "p_def"]));
  assert.deepEqual(pill, { goals: 1, assists: 1, reds: 0, scorers: ["Mbappé"] });
});

test("#6 buildBookmarkletCode & parseImportedRosterParam produce safe bounded imports", () => {
  const code = buildBookmarkletCode("https://vegasport.app/", "mpg");
  assert.ok(code.startsWith("javascript:"));
  assert.ok(code.includes("fantasyImport=mpg"));
  assert.ok(code.includes("https://vegasport.app"));

  const clean = parseImportedRosterParam("Ousmane Dembélé\n<script>x</script>\n1\nBradley Barcola\n");
  assert.equal(clean, "Ousmane Dembélé\nscriptx/script\nBradley Barcola");
});

test("server Pulselive rival, history, live, and market endpoints normalize upstream payloads", async () => {
  clearFantasyCache();
  const mockFetch = async (url) => {
    const u = String(url);
    if (u.includes("bootstrap-static")) {
      return jsonResp({
        total_players: 10000000,
        events: [
          { id: 15, is_current: true, finished: false, deadline_time: "2026-12-05T11:00:00Z" },
          { id: 16, is_next: true, finished: false, deadline_time: "2026-12-12T11:00:00Z" },
        ],
        teams: [
          { id: 1, name: "Arsenal", short_name: "ARS" },
          { id: 2, name: "Chelsea", short_name: "CHE" },
        ],
        elements: [
          { id: 100, first_name: "Bukayo", second_name: "Saka", web_name: "Saka", team: 1, element_type: 3, total_points: 95, form: "7.2", now_cost: 101, selected_by_percent: "34.5", status: "a", chance_of_playing_next_round: 100, minutes: 1200 },
          { id: 101, first_name: "Cole", second_name: "Palmer", web_name: "Palmer", team: 2, element_type: 3, total_points: 102, form: "8.1", now_cost: 106, selected_by_percent: "12.0", status: "d", chance_of_playing_next_round: 75, news: "Knock", minutes: 1180 },
        ],
      });
    }
    if (u.includes("/entry/555/history/")) {
      return jsonResp({
        current: [
          { event: 14, points: 62, total_points: 810, rank: 900000, overall_rank: 250000, points_on_bench: 12, event_transfers: 1, event_transfers_cost: 0, value: 1015, bank: 10 },
          { event: 15, points: 78, total_points: 888, rank: 210000, overall_rank: 140000, points_on_bench: 8, event_transfers: 2, event_transfers_cost: 4, value: 1020, bank: 5 },
        ],
        chips: [{ name: "wildcard", event: 8, time: "2026-10-10T10:00:00Z" }],
        past: [{ season_name: "2025/26", total_points: 2310, rank: 95000 }],
      });
    }
    if (u.includes("/entry/999/event/15/picks/")) {
      return jsonResp({
        active_chip: null,
        picks: [{ element: 101, position: 1, multiplier: 2, is_captain: true, is_vice_captain: false }],
      });
    }
    if (u.includes("/entry/999/")) {
      return jsonResp({
        id: 999,
        name: "Rival FC",
        player_first_name: "Alex",
        player_last_name: "Doe",
        current_event: 15,
        summary_overall_points: 870,
        summary_overall_rank: 180000,
        summary_event_points: 70,
      });
    }
    if (u.includes("/event/15/live/")) {
      return jsonResp({
        elements: [{ id: 101, stats: { minutes: 74, goals_scored: 1, assists: 1, clean_sheets: 0, saves: 0, yellow_cards: 0, red_cards: 0, bonus: 3, bps: 38, total_points: 13 } }],
      });
    }
    if (u.includes("/fixtures/?event=15")) {
      return jsonResp([
        { id: 1, team_h: 2, team_a: 1, team_h_score: 2, team_a_score: 1, started: true, finished: false, minutes: 74 },
      ]);
    }
    if (u.includes("/api/search")) {
      return jsonResp({
        players: [{ id: "p_palmer", name: "C. Palmer", meta: "Chelsea", imageUrl: "https://cdn.test/p.webp" }],
        clubs: [{ id: "t_che", name: "Chelsea" }],
      });
    }
    return jsonResp({}, 404);
  };

  const deps = { fetchImpl: mockFetch, apiOrigin: "https://api.test" };
  const [rival, history, live, market] = await Promise.all([
    fetchFantasyRivalSquad({ providerId: "fpl", rivalId: "999", gameweek: 15 }, deps),
    fetchFantasyHistory({ providerId: "fpl", teamId: "555" }, deps),
    fetchFantasyLiveGameweek({ providerId: "fpl", teamId: "999", gameweek: 15 }, deps),
    fetchFantasyMarket({ providerId: "fpl" }, deps),
  ]);

  assert.equal(rival.ok, true);
  assert.equal(rival.teamName, "Rival FC");
  assert.equal(rival.players[0].vegaPlayerId, "p_palmer");

  assert.equal(history.ok, true);
  assert.equal(history.rounds.length, 2);
  assert.equal(history.chips[0].name, "wildcard");

  assert.equal(live.ok, true);
  assert.equal(live.isLive, true);
  assert.equal(live.liveTotal, 26); // 13 * 2 captain
  assert.equal(live.players[0].goals, 1);
  assert.equal(live.players[0].fixtureScore, "2–1");

  assert.equal(market.ok, true);
  assert.equal(market.nextEvent.id, 16);
  assert.equal(market.players.length, 2);
});
