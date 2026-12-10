// Failing-first tests for Live v2 frontend features (GH #391 / VI-205, PL-72..PL-78).
// Written strictly BEFORE implementation per AGENTS.md testing discipline.
import test from "node:test";
import assert from "node:assert/strict";
import * as liveClient from "../dashboard/frontend/src/services/live-client.js";
import * as matchLive from "../dashboard/frontend/src/services/match-live.js";
import * as calendarWeek from "../dashboard/frontend/src/services/calendar-week.js";
import * as matchTabs from "../dashboard/frontend/src/services/match-tabs.js";
import * as forecasts from "../dashboard/frontend/src/services/forecasts.js";
import * as homeInsights from "../dashboard/frontend/src/services/home-insights.js";
import * as matchNav from "../dashboard/frontend/src/services/match-nav.js";
import fr from "../dashboard/frontend/src/i18n/messages/fr.js";

const makeT = (dict) => (key, params = {}) =>
  String(dict[key] || key).replace(/\{(\w+)\}/g, (_, k) => String(params[k] ?? ""));

test("PL-72: readLiveScores deduplicates batch reads, returns null on 404, and applyLive preserves relatedPlayerName & expanded stats", async () => {
  assert.equal(typeof liveClient.readLiveScores, "function", "live-client.js must export readLiveScores");
  let fetches = 0;
  const fetcher = async (url) => {
    fetches += 1;
    assert.match(String(url), /\/live\/scores$/);
    return {
      ok: true,
      status: 200,
      json: async () => ({
        updatedAt: "2026-12-05T20:00:00Z",
        matches: {
          m_bat001: { match: "m_bat001", revision: 2, status: "in_play", minute: 41, score: { home: 1, away: 0 }, families: { score: "live" } },
        },
      }),
    };
  };
  const cfg = { origin: "https://api.test", enabled: true };
  liveClient.clearLiveScoresCache?.();
  const [a, b] = await Promise.all([
    liveClient.readLiveScores({ config: cfg, fetcher, now: 1_000_000 }),
    liveClient.readLiveScores({ config: cfg, fetcher, now: 1_000_000 }),
  ]);
  assert.equal(fetches, 1, "concurrent callers must share 1 GET /live/scores request");
  assert.equal(a.matches.m_bat001.minute, 41);
  assert.equal(b.matches.m_bat001.score.home, 1);

  // 404 during rollout returns null cleanly so hooks fall back to readLive(id).
  liveClient.clearLiveScoresCache?.();
  const res404 = await liveClient.readLiveScores({
    config: cfg,
    fetcher: async () => ({ ok: false, status: 404 }),
    now: 2_000_000,
  });
  assert.equal(res404, null);

  // applyLive preserves relatedPlayerName and expanded stats!
  const base = {
    match: "m_bat001",
    revision: 1,
    status: "in_play",
    minute: 20,
    score: { home: 0, away: 0 },
    events: [],
    stats: [],
    families: { score: "live", events: "live", stats: "live" },
  };
  const next = liveClient.applyLive(base, {
    match: "m_bat001",
    revision: 2,
    state: { status: "in_play", minute: 21, home_score: 1, away_score: 0 },
    events: [
      {
        seq: 1,
        revision: 2,
        event_type: "goal",
        minute: 21,
        team_id: "t_home01",
        player_name: "H. Kane",
        related_player_name: "M. Olise",
        is_cancelled: false,
      },
    ],
    stats: [
      { team_id: "t_home01", revision: 2, possession_pct: 61, xg: 1.42, big_chances: 2, keeper_saves: 3, yellow_cards: 1 },
    ],
  });
  assert.equal(next.events[0].relatedPlayerName, "M. Olise");
  assert.equal(next.stats[0].xg, 1.42);
  assert.equal(next.stats[0].bigChances, 2);
  assert.equal(next.stats[0].keeperSaves, 3);
  assert.equal(next.stats[0].yellowCards, 1);
});

test("PL-73: effectiveLiveMinute monotonic Anchor+Tick clamping & stale-feed (>180s) indicator", () => {
  assert.equal(typeof matchLive.effectiveLiveMinute, "function", "match-live.js must export effectiveLiveMinute");
  const updatedAt = "2026-12-05T20:00:00Z";
  const t0 = Date.parse(updatedAt);
  const live1H = { status: "in_play", period: "first_half", minute: 43, minuteAdded: null, updatedAt, score: { home: 1, away: 0 }, families: { score: "live" } };
  // +65 s -> ticks +1 min (44')
  assert.equal(matchLive.effectiveLiveMinute(live1H, t0 + 65_000).minute, 44);
  // +175 s -> ticks +2 min, clamped at 45' (never 46' in first_half!)
  assert.equal(matchLive.effectiveLiveMinute(live1H, t0 + 175_000).minute, 45);
  // Never steps backward when previous rendered minute was already 44'
  assert.equal(matchLive.effectiveLiveMinute(live1H, t0 + 5_000, { minMinute: 44 }).minute, 44);
  // Half-time never ticks!
  const ht = { ...live1H, status: "half_time", minute: 45 };
  assert.equal(matchLive.effectiveLiveMinute(ht, t0 + 120_000).minute, 45);
  // Stale feed (> 180 s while in_play): switches to non-pulsing tone "stale" and freezes at last live minute (never rewinds!).
  const live30 = { status: "in_play", period: "first_half", minute: 30, minuteAdded: null, updatedAt, score: { home: 1, away: 0 }, families: { score: "live" } };
  assert.equal(matchLive.effectiveLiveMinute(live30, t0 + 179_000).minute, 32);
  assert.equal(matchLive.effectiveLiveMinute(live30, t0 + 181_000).minute, 32, "crossing 180s stale threshold must freeze at 32', never rewind to 30'");
  const staleStatus = matchLive.liveStatus(live1H, t0 + 185_000);
  assert.equal(staleStatus.tone, "stale");
  const staleTick = matchLive.liveTickState(live1H, { isLive: true, now: t0 + 185_000, t: makeT(fr) });
  assert.equal(staleTick.tone, "stale");
  assert.equal(staleTick.showDot, true);
});

test("PL-69 & PL-70 frontend: liveEvents prefers relatedPlayerName and liveStatRows emits expanded stats", () => {
  const match = { home: { id: "t_h" }, away: { id: "t_a" } };
  const live = {
    status: "in_play",
    families: { score: "live", events: "live", stats: "live" },
    events: [
      { seq: 1, type: "goal", minute: 12, teamId: "t_h", playerName: "H. Kane", relatedPlayerName: "M. Olise", cancelled: false },
      { seq: 2, type: "substitution", minute: 65, teamId: "t_h", playerName: "L. Sane", relatedPlayerName: "S. Gnabry", cancelled: false },
    ],
    stats: [
      { teamId: "t_h", possessionPct: 60, xg: 1.85, totalShots: 14, shotsOnTarget: 6, bigChances: 3, keeperSaves: 2, passes: 450, accuratePasses: 400, yellowCards: 1 },
      { teamId: "t_a", possessionPct: 40, xg: 0.55, totalShots: 5, shotsOnTarget: 2, bigChances: 1, keeperSaves: 4, passes: 310, accuratePasses: 250, yellowCards: 2 },
    ],
  };
  const evs = matchLive.liveEvents(live, match, new Map());
  assert.equal(evs[0].detail, "Passe de M. Olise");
  assert.equal(evs[1].detail, "à la place de S. Gnabry");
  const rows = matchLive.liveStatRows(live, match);
  const byKey = Object.fromEntries(rows.map((r) => [r.key, r]));
  assert.equal(byKey.expected_goals?.home, 1.85);
  assert.equal(byKey.big_chance?.home, 3);
  assert.equal(byKey.keeper_saves?.away, 4);
  assert.equal(byKey.yellow_cards?.lowerIsBetter, true);
});

test("PL-74: groupByCompetition floats competitions with live matches first while preserving followed & Top-7 order", () => {
  const mk = (id, leagueId) => ({ fixture: { id, league: { id: leagueId } }, kickoff: 1000 });
  const entries = [
    mk("m1", "l_4WFCIZ"), // PL (not live)
    mk("m2", "l_small1"), // small league (LIVE!)
    mk("m3", "l_3FJFUl"), // L1 (LIVE!)
    mk("m4", "l_0bfbkO"), // UCL (not live)
  ];
  const groups = calendarWeek.groupByCompetition(entries, {
    hasLive: (entry) => entry.fixture.id === "m2" || entry.fixture.id === "m3",
    name: (id) => ({ l_4WFCIZ: "Premier League", l_small1: "Swiss Challenge", l_3FJFUl: "Ligue 1", l_0bfbkO: "Champions League" }[id] || id),
  });
  assert.deepEqual(
    groups.map((g) => g.id),
    ["l_3FJFUl", "l_small1", "l_0bfbkO", "l_4WFCIZ"],
    "Live competitions float to top (Top-7 live before small live), followed by non-live in standard order",
  );
});

test("PL-75: recoverMatchNavUnpinned loads current publication without failing on stale manifest 409", async (t) => {
  assert.equal(typeof matchNav.recoverMatchNavUnpinned, "function", "match-nav.js must export recoverMatchNavUnpinned");
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    calls.push(String(url));
    return {
      ok: true,
      status: 200,
      json: async () => ({
        meta: { generation: "99" },
        pagination: { nextCursor: null, generation: "99" },
        data: {
          matches: [
            {
              id: "m_rec001",
              date: "2026-12-05",
              time_utc: "2026-12-05T19:00:00Z",
              status: "in_play",
              round_name: "14",
              home_team: { id: "t_h", name: "Home" },
              away_team: { id: "t_a", name: "Away" },
            },
          ],
        },
      }),
    };
  });
  try {
    const recovered = await matchNav.recoverMatchNavUnpinned({ league: "l_3FJFUl", season: "2026/2027" });
    assert.equal(recovered.matches.length, 1);
    assert.equal(recovered.matches[0].id, "m_rec001");
    assert.ok(calls[0].includes("/api/fixtures?"), `expected unpinned /api/fixtures read, got ${calls}`);
    assert.ok(!calls[0].includes("generation="), "unpinned recovery must not pin stale generation");
  } finally {
    t.mock.restoreAll();
  }
});

test("PL-76: liveMatchViews hides broken 404 tabs while live; liveEventsToLineupEvents feeds lineupView; isUpcomingForOdds blocks post-kickoff 404", () => {
  assert.equal(typeof matchLive.liveMatchViews, "function", "match-live.js must export liveMatchViews");
  assert.equal(typeof matchLive.liveEventsToLineupEvents, "function", "match-live.js must export liveEventsToLineupEvents");
  assert.equal(typeof forecasts.isUpcomingForOdds, "function", "forecasts.js must export isUpcomingForOdds");

  const allViews = [
    ["overview", "match.tab.summary", "activity"],
    ["lineups", "match.tab.lineups", "pitch"],
    ["stats", "match.tab.stats", "filters"],
    ["analyses", "match.tab.analysis", "target"],
    ["standings", "match.tab.standings", "trophy"],
    ["context", "match.tab.preview", "calendar"],
  ];
  const liveView = ["live", "match.tab.live", "activity"];

  // Pure live match (all 3 families still live): hide overview/stats/analyses (404)!
  const liveAll = { status: "in_play", families: { score: "live", events: "live", stats: "live" } };
  assert.deepEqual(
    matchLive.liveMatchViews(liveAll, { status: "in_play" }, liveView, allViews).map(([k]) => k),
    ["live", "lineups", "standings", "context"],
  );
  // Once stats reaches core -> stats tab unlocks!
  const liveStatsCore = { status: "finished", families: { score: "live", events: "live", stats: "core" } };
  assert.deepEqual(
    matchLive.liveMatchViews(liveStatsCore, { status: "in_play" }, liveView, allViews).map(([k]) => k),
    ["live", "lineups", "stats", "standings", "context"],
  );
  // Once events reaches core -> overview & analyses unlock too!
  const liveEventsCore = { status: "finished", families: { score: "live", events: "core", stats: "core" } };
  assert.deepEqual(
    matchLive.liveMatchViews(liveEventsCore, { status: "in_play" }, liveView, allViews).map(([k]) => k),
    ["live", "overview", "lineups", "stats", "analyses", "standings", "context"],
  );

  // liveEventsToLineupEvents converts live goals/cards/subs into lineupView() format!
  const lineupPayload = {
    home: {
      formation: "4-2-3-1",
      confirmed: true,
      starters: [{ player_id: "p_st1", name: "H. Kane", pitch_x: 0.8, pitch_y: 0.5 }],
      subs: [{ player_id: "p_sb1", name: "M. Tel" }],
    },
    away: { formation: "4-4-2", confirmed: true, starters: [], subs: [] },
  };
  const liveFeedObj = {
    events: [
      { seq: 1, type: "goal", minute: 19, teamId: "t_h", player: "p_st1", playerName: "H. Kane", cancelled: false },
      { seq: 2, type: "yellow_card", minute: 35, teamId: "t_h", player: "p_st1", playerName: "H. Kane", cancelled: false },
      { seq: 3, type: "substitution", minute: 72, teamId: "t_h", player: "p_sb1", playerName: "M. Tel", relatedPlayer: "p_st1", relatedPlayerName: "H. Kane", cancelled: false },
      { seq: 4, type: "goal", minute: 80, teamId: "t_h", player: "p_sb1", playerName: "M. Tel", cancelled: true },
    ],
  };
  const converted = matchLive.liveEventsToLineupEvents(liveFeedObj);
  const view = matchTabs.lineupView(lineupPayload, converted, [], new Map(), new Map());
  assert.deepEqual(view.home.starters[0].goals, [19]);
  assert.equal(view.home.starters[0].cards[0].kind, "yellow");
  assert.equal(view.home.starters[0].off.minute, 72);
  assert.equal(view.home.starters[0].off.by.name, "M. Tel");
  assert.equal(view.home.entered.length, 1);
  assert.equal(view.home.entered[0].id, "p_sb1");
  assert.equal(view.home.entered[0].on.for.name, "H. Kane");
  assert.deepEqual(view.home.entered[0].goals, [], "cancelled goal must not show on lineup");

  // isUpcomingForOdds blocks odds fetch once kickoff passed or status != not_started
  const ko = Date.parse("2026-12-05T19:00:00Z");
  assert.equal(forecasts.isUpcomingForOdds({ status: "not_started", timeUtc: "2026-12-05T19:00:00Z" }, ko - 60_000), true);
  assert.equal(forecasts.isUpcomingForOdds({ status: "not_started", timeUtc: "2026-12-05T19:00:00Z" }, ko + 10_000), false);
  assert.equal(forecasts.isUpcomingForOdds({ status: "in_play", timeUtc: "2026-12-05T19:00:00Z" }, ko - 60_000), false);
});

test("PL-77: shareTriplet rounds 3-way probabilities with exact 100% largest-remainder sum", () => {
  assert.equal(typeof forecasts.shareTriplet, "function", "forecasts.js must export shareTriplet");
  // Regression from Bayern-Paderborn audit: 0.946 / 0.048 / 0.006 previously rendered 95% + 5% + 1% = 101%!
  const bayern = forecasts.shareTriplet(0.946, 0.048, 0.006);
  const nums = [bayern.home, bayern.draw, bayern.away].map((s) => Number(s.replace(/\D+/g, "")));
  assert.equal(nums[0] + nums[1] + nums[2], 100, `triplet must sum to 100%, got ${JSON.stringify(bayern)}`);
  // Symmetric 1/3 split: 34% + 33% + 33% = 100% (never 99%!)
  const even = forecasts.shareTriplet(1 / 3, 1 / 3, 1 / 3);
  const evenNums = [even.home, even.draw, even.away].map((s) => Number(s.replace(/\D+/g, "")));
  assert.equal(evenNums[0] + evenNums[1] + evenNums[2], 100);
  // Finished match (1 / 0 / 0)
  assert.deepEqual(forecasts.shareTriplet(1, 0, 0), { home: "100 %", draw: "0 %", away: "0 %" });
  // Astra P3-3: preserve extreme non-zero tails (< 1 %) and non-certain leaders (> 99 %) per PL-77!
  assert.deepEqual(forecasts.shareTriplet(0.998, 0.001, 0.001), { home: "> 99 %", draw: "< 1 %", away: "< 1 %" });
});

test("PL-78: scoreboardTicker prioritizes live Big-5/Top-7/UEFA ahead of non-Top-7 local tier-2 matches (including upcoming)", () => {
  const now = Date.parse("2026-12-04T20:15:00Z");
  const window = { start: "2026-12-03", end: "2026-12-07" };
  const L1 = "l_3FJFUl", L2 = "l_ligue2", BUN = "l_1Isor4", LIGA = "l_0ErfuF", SA = "l_0ALvwF";
  const makeRec = (id, league, weight, homeId = `t_${id}h`, timeIso = "2026-12-04T19:30:00Z", status = "in_play") => ({
    fixture: {
      id,
      season: "2026/2027",
      date: "2026-12-04",
      time_utc: timeIso,
      status,
      home_team: { id: homeId, name: `${id} H` },
      away_team: { id: `t_${id}a`, name: `${id} A` },
      league: { id: league, name: league },
    },
    time: Date.parse(timeIso),
    day: "2026-12-04",
    weight,
  });
  const localL2 = Array.from({ length: 6 }, (_, i) => makeRec(`m_l2_${i}`, L2, 1));
  const topLive = [
    makeRec("m_l1", L1, 5),
    makeRec("m_bun", BUN, 8),
    makeRec("m_liga", LIGA, 7),
    makeRec("m_sa", SA, 6),
  ];
  const favL2 = makeRec("m_fav_l2", L2, 1, "t_fav_club");
  const strip = homeInsights.scoreboardTicker([], [], new Map(), {
    leagues: new Set([L1, L2]),
    priority: "location",
    favourites: new Set(["t_fav_club"]),
    upcoming: { billboard: topLive, matches: [favL2], local: localL2, window },
    now,
  });
  const ids = strip.days.find((d) => d.day === "2026-12-04").matches.map((m) => m.id);
  assert.equal(ids.length, 8);
  for (const mustHave of ["m_fav_l2", "m_l1", "m_bun", "m_liga", "m_sa"]) {
    assert.ok(ids.includes(mustHave), `Expected ${mustHave} in Top 7 ticker strip, got ${JSON.stringify(ids)}`);
  }

  // Astra P3-4: 8 upcoming local Ligue 2 matches must NOT displace a live LaLiga match!
  const upcomingL2 = Array.from({ length: 8 }, (_, i) =>
    makeRec(`m_ul2_${i}`, L2, 1, `t_ul2_${i}h`, "2026-12-04T21:30:00Z", "not_started"),
  );
  const mixedStrip = homeInsights.scoreboardTicker([], [], new Map(), {
    leagues: new Set([L1, L2]),
    priority: "location",
    upcoming: { billboard: [makeRec("m_liga_live", LIGA, 7)], local: upcomingL2, window },
    now,
  });
  const mixedIds = mixedStrip.days.find((d) => d.day === "2026-12-04").matches.map((m) => m.id);
  assert.ok(mixedIds.includes("m_liga_live"), `Live LaLiga must beat upcoming local Ligue 2: ${JSON.stringify(mixedIds)}`);
});

test("Astra R1 frontend regressions: freshAt staleness, shootout staleness, and readLiveScores abort isolation", async () => {
  const nowMs = Date.parse("2026-12-05T19:35:00Z");
  // P2-13: freshAt within 180s keeps live tone even when updatedAt > 180s old!
  const freshUnchanged = {
    status: "in_play",
    period: "first_half",
    minute: 30,
    updatedAt: "2026-12-05T19:30:00Z",
    freshAt: "2026-12-05T19:34:50Z",
    families: { score: "live" },
  };
  assert.equal(matchLive.liveStatus(freshUnchanged, nowMs).tone, "live");
  // P2-14: stale shootout must switch to stale tone!
  const staleShootout = {
    status: "in_play",
    period: "penalties",
    minute: 120,
    updatedAt: "2026-12-05T19:30:00Z",
    freshAt: "2026-12-05T19:30:00Z",
    families: { score: "live" },
  };
  assert.equal(matchLive.liveStatus(staleShootout, nowMs).tone, "stale");
  assert.equal(matchLive.liveTickState(staleShootout, { isLive: true, now: nowMs }).tone, "stale");

  // P2-11: aborting consumer A on shared readLiveScores must NOT reject consumer B!
  liveClient.clearLiveScoresCache();
  let resolveFetch;
  const fetcher = () =>
    new Promise((res) => {
      resolveFetch = () =>
        res(new Response(JSON.stringify({ updatedAt: "2026-12-05T19:35:00Z", matches: {} }), { status: 200 }));
    });
  const acA = new AbortController();
  const acB = new AbortController();
  const pA = liveClient.readLiveScores({ config: { origin: "https://ex.test" }, fetcher, signal: acA.signal, now: nowMs });
  const pB = liveClient.readLiveScores({ config: { origin: "https://ex.test" }, fetcher, signal: acB.signal, now: nowMs });
  acA.abort();
  resolveFetch();
  await assert.rejects(pA, { name: "AbortError" });
  const bRes = await pB;
  assert.deepEqual(bRes.matches, {});

  // R2-P2-12: WS frame carrying old fresh_at keeps stale tone; unchanged-minute freshAt heartbeat never ticks clock backward!
  const staleWs = liveClient.applyLive(
    { match: "m_ws01", revision: 4, status: "in_play", period: "penalties", minute: 120, updatedAt: "2026-12-05T19:20:00Z", freshAt: "2026-12-05T19:20:00Z", families: { score: "live" } },
    { match: "m_ws01", revision: 5, updated_at: "2026-12-05T19:35:00Z", fresh_at: "2026-12-05T19:20:00Z", state: { status: "in_play", period: "penalties", minute: 120, home_score: 1, away_score: 1 } },
  );
  assert.equal(matchLive.liveStatus(staleWs, nowMs).tone, "stale", "stale WS frame must preserve old fresh_at");
  const unchangedHeartbeat = {
    status: "in_play",
    period: "first_half",
    minute: 30,
    updatedAt: "2026-12-05T19:33:50Z",
    freshAt: "2026-12-05T19:34:55Z",
    families: { score: "live" },
  };
  assert.equal(matchLive.effectiveLiveMinute(unchangedHeartbeat, nowMs).minute, 31, "freshAt heartbeat must not rewind ticked minute from 31 to 30");

  // R2-P2-11: Late non-auth subscribe_error for an already-unsubscribed ID must NOT kill healthy peers!
  const sockets = [];
  class FakeWS {
    constructor() {
      this.sent = [];
      this.readyState = 1;
      this.closed = false;
      sockets.push(this);
    }
    send(msg) {
      this.sent.push(JSON.parse(msg));
    }
    close() {
      this.closed = true;
      this.readyState = 3;
    }
  }
  const cfg = { enabled: true, http: "h.test", realtime: "r.test", key: "k-r2" };
  let bRefused = 0;
  const stopA = liveClient.subscribeLive("m_r2subA", () => {}, { config: cfg, WebSocketImpl: FakeWS });
  const stopB = liveClient.subscribeLive("m_r2subB", () => {}, { config: cfg, WebSocketImpl: FakeWS, onRefused: () => (bRefused += 1) });
  const sock = sockets[0];
  sock.onopen();
  sock.onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  const subAId = sock.sent.find((m) => m.type === "subscribe" && m.channel.includes("m-r2subA")).id;
  stopA();
  sock.onmessage({ data: JSON.stringify({ type: "subscribe_error", id: subAId, errors: [{ errorType: "SubscriptionProcessingError" }] }) });
  assert.equal(sock.closed, false, "late non-auth error for unsubscribed ID must not close peer socket");
  assert.equal(bRefused, 0, "healthy peer B must not be refused");
  stopB();

  // R2-P2-10: Stalled forced readLiveScores transport releases pending slot after timeoutMs!
  liveClient.clearLiveScoresCache();
  let scoreCalls = 0;
  const hangOnceFetcher = (_url, opts) => {
    scoreCalls += 1;
    if (scoreCalls === 1) {
      return new Promise((_, reject) => {
        opts?.signal?.addEventListener("abort", () => reject(Object.assign(new Error("timeout"), { name: "AbortError" })), { once: true });
      });
    }
    return Promise.resolve(new Response(JSON.stringify({ updatedAt: "2026-12-05T19:35:00Z", matches: {} }), { status: 200 }));
  };
  await assert.rejects(
    liveClient.readLiveScores({ config: { origin: "https://hang.test" }, fetcher: hangOnceFetcher, force: true, timeoutMs: 25 }),
  );
  const recovered = await liveClient.readLiveScores({ config: { origin: "https://hang.test" }, fetcher: hangOnceFetcher, force: true, timeoutMs: 25 });
  assert.deepEqual(recovered.matches, {}, "subsequent readLiveScores must recover after prior stalled transport times out");
});
