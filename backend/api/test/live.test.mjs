// GET /live/matches/{id} (src/live.mjs) over fake live tables: the full state at one
// revision, the families handed over to core, the expiry, and what it refuses.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createLiveHandler, liveConfig, snapshot } from "../src/live.mjs";

const NOW = Date.parse("2025-09-20T21:00:00Z");
const later = NOW / 1000 + 3600;
const tables = {
  state: {
    m_live01: {
      match: "m_live01", revision: 6, provider: "replay", status: "finished", minute: 90, minute_added: 4, period: "second_half",
      home_score: 2, away_score: 1, kickoff_at: "2025-09-20T19:00:00Z", home_team: "t_lyon01", away_team: "t_psg001",
      finished_at: "2025-09-20T20:50:00Z", updated_at: "2025-09-20T20:50:00Z", core_families: ["events"], expires_at: later,
    },
    m_gone01: { match: "m_gone01", revision: 1, status: "in_play", kickoff_at: "2025-09-17T19:00:00Z", expires_at: NOW / 1000 - 1 },
  },
  events: {
    m_live01: [
      { match: "m_live01", seq: 3, provider_event_id: "e3", revision: 5, event_type: "goal", minute: 70, period: "second_half", team_id: "t_lyon01", player_id: "p_aaaaa1", player_name: "A. Striker", is_cancelled: false, expires_at: later },
      { match: "m_live01", seq: 1, provider_event_id: "e1", revision: 2, event_type: "goal", minute: 9, period: "first_half", team_id: "t_lyon01", player_id: "p_aaaaa1", player_name: "A. Striker", is_cancelled: false, expires_at: later },
      { match: "m_live01", seq: 2, provider_event_id: "e2", revision: 3, event_type: "yellow_card", minute: 40, team_id: "t_psg001", player_name: "B. Back", is_cancelled: false, expires_at: NOW / 1000 - 5 },
      { match: "m_live01", seq: 4, provider_event_id: "e4", revision: 6, event_type: "goal", minute: 80, team_id: "t_psg001", player_name: "C. Late", is_cancelled: true, expires_at: later },
    ],
  },
  stats: { m_live01: [{ match: "m_live01", team_id: "t_lyon01", revision: 4, possession_pct: 52, total_shots: 14, expires_at: later }] },
};
const read = {
  state: async (id) => tables.state[id] ?? null,
  events: async (id) => tables.events[id] ?? [],
  stats: async (id) => tables.stats[id] ?? [],
};
const PUBLIC_CONFIG = { provider: "replay", exposure: "public" };
const handle = createLiveHandler(read, { clock: () => NOW, config: PUBLIC_CONFIG });
const get = async (path, method = "GET") => {
  const response = await handle(new Request("https://api.test" + path, { method }));
  return { response, body: method === "HEAD" ? null : await response.json() };
};

test("the full live state of a match, cached 2 s, with its revision", async () => {
  const { response, body } = await get("/live/matches/m_live01");
  assert.equal(response.status, 200);
  assert.match(response.headers.get("cache-control"), /s-maxage=2\b/);
  assert.deepEqual(
    [body.revision, body.status, body.provisional, body.minute, body.minuteAdded, body.period, body.score, body.homeTeam, body.awayTeam],
    [6, "finished", true, 90, 4, "second_half", { home: 2, away: 1 }, "t_lyon01", "t_psg001"],
  );
  // Core already has the events: the site reads those from core, the rest from the feed.
  assert.deepEqual(body.families, { score: "live", events: "core", stats: "live" });
  // In order, without the expired item; a goal cancelled by VAR stays, marked.
  assert.deepEqual(body.events.map((e) => [e.seq, e.type, e.teamId, e.player, e.cancelled]), [
    [1, "goal", "t_lyon01", "p_aaaaa1", false],
    [3, "goal", "t_lyon01", "p_aaaaa1", false],
    [4, "goal", "t_psg001", null, true],
  ]);
  assert.deepEqual(body.stats, [{ teamId: "t_lyon01", revision: 4, possessionPct: 52, totalShots: 14 }]);
  assert.equal(body.expiresAt, new Date(later * 1000).toISOString());
  // Provider identity must never appear in public REST responses (PL-14).
  assert.equal("provider" in body, false);
});

test("one revision only: items newer than the state are read again, persistent race returns 503 no-store", async () => {
  let reads = 0;
  const racing = {
    state: async () => ({ ...tables.state.m_live01, revision: reads++ === 0 ? 5 : 6 }),
    events: async () => tables.events.m_live01,
    stats: async () => tables.stats.m_live01,
  };
  // First read: the state is at 5 but event 4 is already at 6, so it reads again and gets 6 (+ consistency re-read).
  const caught = await snapshot(racing, "m_live01", NOW / 1000, { retryDelayMs: 0 });
  assert.deepEqual([reads, caught.state.revision, caught.events.map((e) => e.seq)], [3, 6, [1, 3, 4]]);
  // Astra P1-02: generation switch race (parent gen 41 rev 9, child already gen 42) MUST retry & NEVER serve 200 with 0 events!
  let genReads = 0;
  const genSwitchOnce = {
    state: async () => {
      genReads++;
      return genReads === 1
        ? { ...tables.state.m_live01, generation: 41, revision: 9 }
        : { ...tables.state.m_live01, generation: 42, revision: 10 };
    },
    events: async () => [
      { match: "m_live01", seq: 1, revision: 10, generation: 42, event_type: "goal", minute: 55, team_id: "t_lyon01", is_cancelled: false, expires_at: later },
    ],
    stats: async () => [],
  };
  const genCaught = await snapshot(genSwitchOnce, "m_live01", NOW / 1000, { retryDelayMs: 0 });
  assert.equal(genCaught.state.generation, 42);
  assert.equal(genCaught.state.revision, 10);
  assert.deepEqual(genCaught.events.map((e) => e.seq), [1]);
  assert.equal(genReads, 3, "initial gen 41 read + retry gen 42 read + consistency confirmation re-read");
  // Persistent generation race (parent stays gen 41 while child is gen 42 across 4 attempts) -> HTTP 503 no-store!
  let persistGenReads = 0;
  const genRaceHandler = createLiveHandler(
    {
      state: async () => { persistGenReads++; return { ...tables.state.m_live01, generation: 41, revision: 9 }; },
      events: async () => [
        { match: "m_live01", seq: 1, revision: 10, generation: 42, event_type: "goal", minute: 55, team_id: "t_lyon01", is_cancelled: false, expires_at: later },
      ],
      stats: async () => [],
    },
    { clock: () => NOW, config: PUBLIC_CONFIG, retryDelayMs: 0 },
  );
  const genRaced = await genRaceHandler(new Request("https://api.test/live/matches/m_live01"));
  assert.equal(persistGenReads, 4);
  assert.equal(genRaced.status, 503);
  assert.equal(genRaced.headers.get("cache-control"), "no-store");
  assert.equal(genRaced.headers.get("retry-after"), "1");
  // Parent switches to staging/new gen AFTER children read -> confirmation re-read catches it and retries!
  let midSwitchReads = 0;
  const midSwitchHandler = createLiveHandler(
    {
      state: async () => {
        midSwitchReads++;
        if (midSwitchReads === 1) return { ...tables.state.m_live01, generation: 41, revision: 9 };
        return { ...tables.state.m_live01, generation: 42, revision: 10 };
      },
      events: async () =>
        midSwitchReads <= 1
          ? []
          : [{ match: "m_live01", seq: 1, revision: 10, generation: 42, event_type: "goal", minute: 55, team_id: "t_lyon01", is_cancelled: false, expires_at: later }],
      stats: async () => [],
    },
    { clock: () => NOW, config: PUBLIC_CONFIG, retryDelayMs: 0 },
  );
  const midSwitchRes = await midSwitchHandler(new Request("https://api.test/live/matches/m_live01"));
  assert.equal(midSwitchRes.status, 200);
  const midSwitchBody = await midSwitchRes.json();
  assert.equal(midSwitchBody.revision, 10);
  assert.deepEqual(midSwitchBody.events.map((e) => e.seq), [1]);
  // A state that stays behind across all 4 attempts (including soft-removed expires_at: 0 at revision 6)
  // MUST fail closed with HTTP 503 Cache-Control: no-store Retry-After: 1 — never partial HTTP 200 (PL-16).
  const softRemoved = [
    ...tables.events.m_live01.slice(0, 2),
    { match: "m_live01", seq: 2, revision: 6, event_type: "yellow_card", minute: 40, team_id: "t_psg001", is_cancelled: false, expires_at: 0 },
  ];
  reads = 0;
  const behind = {
    state: async () => { reads++; return { ...tables.state.m_live01, revision: 5 }; },
    events: async () => softRemoved,
    stats: async () => tables.stats.m_live01,
  };
  const racingHandler = createLiveHandler(behind, { clock: () => NOW, config: PUBLIC_CONFIG, retryDelayMs: 0 });
  const raced = await racingHandler(new Request("https://api.test/live/matches/m_live01"));
  assert.equal(reads, 4);
  assert.equal(raced.status, 503);
  assert.equal(raced.headers.get("cache-control"), "no-store");
  assert.equal(raced.headers.get("retry-after"), "1");
  // Removed tombstone at revision <= state.revision is excluded, while removed tombstone at revision > state.revision triggers 503.
  const removedCurrent = {
    state: async () => ({ ...tables.state.m_live01, revision: 6, generation: 2 }),
    events: async () => [
      { match: "m_live01", seq: 1, revision: 2, generation: 2, event_type: "goal", minute: 9, team_id: "t_lyon01", is_cancelled: false, expires_at: later },
      { match: "m_live01", seq: 2, revision: 6, generation: 2, event_type: "yellow_card", minute: 40, team_id: "t_psg001", is_cancelled: false, removed: true, expires_at: later },
      // Old-generation rev-9 leftover child MUST be ignored so re-tracked match at rev 0..6 never returns 503 (P1-13)!
      { match: "m_live01", seq: 99, revision: 9, generation: 1, event_type: "goal", minute: 88, team_id: "t_psg001", is_cancelled: false, expires_at: NOW / 1000 - 10 },
    ],
    stats: async () => [{ match: "m_live01", team_id: "t_lyon01", revision: 4, generation: 2, possession_pct: 52, expires_at: later }],
  };
  const cleanGenHandler = createLiveHandler(removedCurrent, { clock: () => NOW, config: PUBLIC_CONFIG, retryDelayMs: 0 });
  const cleanGenRes = await cleanGenHandler(new Request("https://api.test/live/matches/m_live01"));
  assert.equal(cleanGenRes.status, 200);
  const cleanGenBody = await cleanGenRes.json();
  assert.deepEqual(cleanGenBody.events.map((e) => e.seq), [1], "removed tombstone and prior-generation items must be excluded");
  // Staging cold-start state also returns retryable 503 no-store across 4 attempts.
  let stageReads = 0;
  const stagingHandler = createLiveHandler(
    {
      state: async () => { stageReads++; return { ...tables.state.m_live01, staging: true }; },
      events: async () => [],
      stats: async () => [],
    },
    { clock: () => NOW, config: PUBLIC_CONFIG, retryDelayMs: 0 },
  );
  const staged = await stagingHandler(new Request("https://api.test/live/matches/m_live01"));
  assert.equal(stageReads, 4);
  assert.equal(staged.status, 503);
  assert.equal(staged.headers.get("cache-control"), "no-store");
  assert.equal(staged.headers.get("retry-after"), "1");
});

test("the live settings & exposure gating: shadow mode hides both /live/config and /live/matches/{id}", async () => {
  const { response, body } = await get("/live/config");
  assert.equal(response.status, 200);
  assert.deepEqual(body, { enabled: false });
  const settings = { provider: "replay", http: "abc.appsync-api.us-east-2.amazonaws.com", realtime: "abc.appsync-realtime-api.us-east-2.amazonaws.com", key: "da2-public" };
  const on = createLiveHandler(read, { clock: () => NOW, config: { ...settings, exposure: "public" } });
  const answer = await on(new Request("https://api.test/live/config"));
  assert.match(answer.headers.get("cache-control"), /s-maxage=60\b/);
  // The provider is never named (no answer names a source).
  const { provider, ...browser } = settings;
  assert.deepEqual(await answer.json(), { enabled: true, ...browser });
  // Stage 1A Shadow Mode (exposure: "off") OR omitted exposure/provider fails closed on BOTH routes (PL-27 / P2-08).
  const shadow = createLiveHandler(read, { clock: () => NOW, config: { ...settings, exposure: "off" } });
  assert.deepEqual(await (await shadow(new Request("https://api.test/live/config"))).json(), { enabled: false });
  assert.equal((await shadow(new Request("https://api.test/live/matches/m_live01"))).status, 404);
  const omittedExposure = createLiveHandler(read, { clock: () => NOW, config: settings });
  assert.deepEqual(await (await omittedExposure(new Request("https://api.test/live/config"))).json(), { enabled: false });
  assert.equal((await omittedExposure(new Request("https://api.test/live/matches/m_live01"))).status, 404);
  const noProvider = createLiveHandler(read, { clock: () => NOW, config: { exposure: "public" } });
  assert.equal((await noProvider(new Request("https://api.test/live/matches/m_live01"))).status, 404);
  // A provider without its settings is no provider: nothing to subscribe to.
  assert.deepEqual(liveConfig({ ...settings, exposure: "public", key: "" }), { enabled: false });
  assert.deepEqual(liveConfig({ ...settings }), { enabled: false });
  assert.deepEqual(liveConfig({ ...settings, exposure: "off" }), { enabled: false });
  assert.equal((await get("/live/config?x=1")).response.status, 400);
  assert.equal((await get("/live/config", "POST")).response.status, 405);
});

test("no live state: expired, unknown, or not a match", async () => {
  assert.equal((await get("/live/matches/m_gone01")).response.status, 404); // expired, not yet deleted
  assert.equal((await get("/live/matches/m_none01")).response.status, 404);
  assert.equal((await get("/live/matches/../state")).response.status, 404);
  assert.equal((await get("/live/matches/m_live01?x=1")).response.status, 400);
  assert.equal((await get("/live/matches/m_live01", "POST")).response.status, 405);
  const head = await get("/live/matches/m_live01", "HEAD");
  assert.equal(head.response.status, 200);
});

test("the score comes from core once PitchAPI has it: no longer provisional", async () => {
  tables.state.m_live01.core_families = ["score", "events", "stats"];
  const { body } = await get("/live/matches/m_live01");
  assert.deepEqual([body.provisional, body.families], [false, { score: "core", events: "core", stats: "core" }]);
});

test("rotated key alias (replaced_by) resolves up to 3 hops, preserves requested match id, and guards cycles/expiry (Astra P2-08)", async () => {
  const later = Math.floor(NOW / 1000) + 3600;
  const aliasTables = {
    state: {
      m_old001: {
        match: "m_old001", revision: 5, generation: 1, status: "in_play", key_retired: true,
        live_finalized: true, replaced_by: "m_mid001", expires_at: later,
      },
      m_mid001: {
        match: "m_mid001", revision: 6, generation: 2, status: "in_play", key_retired: true,
        live_finalized: true, replaced_by: "m_new001", expires_at: later,
      },
      m_new001: {
        match: "m_new001", revision: 7, generation: 3, status: "in_play", minute: 62, period: "second_half",
        home_score: 2, away_score: 0, kickoff_at: "2026-04-12T18:45:00Z", home_team: "t_lyon01", away_team: "t_psg001",
        core_families: [], expires_at: later,
      },
      m_cyc001: { match: "m_cyc001", revision: 1, status: "in_play", replaced_by: "m_cyc002", expires_at: later },
      m_cyc002: { match: "m_cyc002", revision: 1, status: "in_play", replaced_by: "m_cyc001", expires_at: later },
      m_exp001: { match: "m_exp001", revision: 1, status: "in_play", replaced_by: "m_exp002", expires_at: later },
      m_exp002: { match: "m_exp002", revision: 2, status: "in_play", expires_at: Math.floor(NOW / 1000) - 60 },
      m_stg001: { match: "m_stg001", revision: 1, status: "in_play", replaced_by: "m_stg002", expires_at: later },
      m_stg002: { match: "m_stg002", revision: 2, status: "in_play", staging: true, expires_at: later },
    },
    events: {
      m_new001: [
        { match: "m_new001", seq: 1, revision: 2, generation: 3, event_type: "goal", minute: 10, team_id: "t_lyon01", is_cancelled: false, expires_at: later },
        { match: "m_new001", seq: 2, revision: 7, generation: 3, event_type: "goal", minute: 61, team_id: "t_lyon01", is_cancelled: false, expires_at: later },
      ],
    },
    stats: {
      m_new001: [{ match: "m_new001", team_id: "t_lyon01", revision: 7, generation: 3, possession_pct: 58, expires_at: later }],
    },
  };
  const aliasRead = {
    state: async (id) => aliasTables.state[id] || null,
    events: async (id) => aliasTables.events[id] || [],
    stats: async (id) => aliasTables.stats[id] || [],
  };
  const aliasHandler = createLiveHandler(aliasRead, { clock: () => NOW, config: PUBLIC_CONFIG, retryDelayMs: 0 });
  const r2hop = await aliasHandler(new Request("https://api.test/live/matches/m_old001"));
  assert.equal(r2hop.status, 200);
  const b2hop = await r2hop.json();
  assert.equal(b2hop.match, "m_old001", "resolved alias MUST preserve caller match id for live-client.js compatibility");
  assert.equal(b2hop.revision, 7);
  assert.deepEqual(b2hop.score, { home: 2, away: 0 });
  assert.deepEqual(b2hop.events.map((e) => [e.seq, e.revision]), [[1, 2], [2, 7]]);
  assert.equal((await aliasHandler(new Request("https://api.test/live/matches/m_cyc001"))).status, 404);
  assert.equal((await aliasHandler(new Request("https://api.test/live/matches/m_exp001"))).status, 404);
  assert.equal((await aliasHandler(new Request("https://api.test/live/matches/m_stg001"))).status, 503);
  // Claude R4 P2-5: invalid non-match replaced_by target (e.g. meta key "quota#account") MUST return 404!
  aliasTables.state["quota#account"] = { match: "quota#account", provider_paused_until: later, expires_at: later };
  aliasTables.state.m_bad001 = { match: "m_bad001", revision: 1, status: "in_play", replaced_by: "quota#account", expires_at: later };
  assert.equal((await aliasHandler(new Request("https://api.test/live/matches/m_bad001"))).status, 404, "non-match replaced_by meta key must never be served");
});

test("PL-69 & PL-70: liveBody emits relatedPlayerName and expanded live team stats without ratings", async () => {
  const richTables = {
    state: {
      m_rich01: {
        match: "m_rich01", revision: 3, provider: "pitchapi", status: "in_play", minute: 68, period: "second_half",
        home_score: 2, away_score: 1, kickoff_at: "2025-09-20T19:00:00Z", home_team: "t_lyon01", away_team: "t_psg001",
        updated_at: "2025-09-20T20:20:00Z", core_families: [], expires_at: later,
      },
    },
    events: {
      m_rich01: [
        {
          match: "m_rich01", seq: 1, revision: 2, event_type: "goal", minute: 22, period: "first_half",
          team_id: "t_lyon01", player_id: "p_aaaaa1", player_name: "H. Kane",
          related_player_id: "p_bbbbb2", related_player_name: "M. Olise", is_cancelled: false, expires_at: later,
        },
      ],
    },
    stats: {
      m_rich01: [
        {
          match: "m_rich01", team_id: "t_lyon01", revision: 3,
          possession_pct: 58, xg: 1.85, total_shots: 14, shots_on_target: 7, shots_off_target: 4,
          blocked_shots: 3, shots_inside_box: 10, big_chances: 3, keeper_saves: 2, offsides: 1,
          passes: 512, accurate_passes: 465, corners: 6, fouls: 8, yellow_cards: 1, red_cards: 0,
          rating: 7.9, expires_at: later,
        },
      ],
    },
  };
  const h = createLiveHandler(
    {
      state: async (id) => richTables.state[id] ?? null,
      events: async (id) => richTables.events[id] ?? [],
      stats: async (id) => richTables.stats[id] ?? [],
    },
    { clock: () => NOW, config: PUBLIC_CONFIG },
  );
  const res = await h(new Request("https://api.test/live/matches/m_rich01"));
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.events[0].relatedPlayerName, "M. Olise");
  assert.deepEqual(body.stats[0], {
    teamId: "t_lyon01",
    revision: 3,
    possessionPct: 58,
    xg: 1.85,
    totalShots: 14,
    shotsOnTarget: 7,
    shotsOffTarget: 4,
    blockedShots: 3,
    shotsInsideBox: 10,
    bigChances: 3,
    keeperSaves: 2,
    offsides: 1,
    passes: 512,
    accuratePasses: 465,
    corners: 6,
    fouls: 8,
    yellowCards: 1,
    redCards: 0,
  });
  assert.equal("rating" in body.stats[0], false);
});

test("PL-71: GET /live/scores batches active scores without touching detail views; GET /live/matches/{id} throttles touchDetailView", async () => {
  let nowMs = NOW;
  const touched = [];
  let touchShouldFail = false;
  const scoreRows = [
    { match: "lease#ingestor", lease_owner: "o1", expires_at: later },
    { match: "quota#account", provider_paused_until: later, expires_at: later },
    { match: "view#m_live02", detail_viewed_at: Math.floor(NOW / 1000), expires_at: later },
    {
      match: "m_live02", revision: 4, provider: "pitchapi", status: "in_play", minute: 53, minute_added: null,
      period: "second_half", home_score: 1, away_score: 2, kickoff_at: "2025-09-20T19:00:00Z",
      updated_at: "2025-09-20T20:10:00Z", core_families: [], expires_at: later,
    },
    {
      match: "m_old009", revision: 2, status: "in_play", replaced_by: "m_live02", expires_at: later,
    },
    {
      match: "m_stg009", revision: 1, status: "in_play", staging: true, expires_at: later,
    },
    {
      match: "m_exp009", revision: 1, status: "in_play", expires_at: Math.floor(NOW / 1000) - 10,
    },
  ];
  const byId = Object.fromEntries(scoreRows.map((r) => [r.match, r]));
  const batchRead = {
    state: async (id) => byId[id] ?? null,
    events: async () => [],
    stats: async () => [],
    states: async () => scoreRows,
    touchDetailView: async (id, ts) => {
      touched.push([id, ts]);
      if (touchShouldFail) throw new Error("ddb throttle");
    },
  };
  const h = createLiveHandler(batchRead, { clock: () => nowMs, config: PUBLIC_CONFIG });

  // 1. GET /live/scores returns compact active scores (incl. resolved alias), excludes meta/staging/expired, NEVER stamps detail view!
  const scRes = await h(new Request("https://api.test/live/scores"));
  assert.equal(scRes.status, 200);
  assert.match(scRes.headers.get("cache-control"), /s-maxage=2\b/);
  const scBody = await scRes.json();
  assert.deepEqual(Object.keys(scBody.matches).sort(), ["m_live02", "m_old009"]);
  assert.deepEqual(scBody.matches.m_live02.score, { home: 1, away: 2 });
  assert.equal(scBody.matches.m_live02.minute, 53);
  assert.equal(scBody.matches.m_live02.status, "in_play");
  assert.equal("provider" in scBody.matches.m_live02, false);
  assert.equal(scBody.matches.m_old009.match, "m_old009");
  assert.deepEqual(scBody.matches.m_old009.score, { home: 1, away: 2 });
  assert.equal(touched.length, 0, "GET /live/scores must NEVER stamp detail_viewed_at");
  assert.equal((await h(new Request("https://api.test/live/scores?x=1"))).status, 400);
  assert.equal((await h(new Request("https://api.test/live/scores", { method: "POST" }))).status, 405);
  const shadowH = createLiveHandler(batchRead, { clock: () => nowMs, config: { provider: "pitchapi", exposure: "off" } });
  assert.equal((await shadowH(new Request("https://api.test/live/scores"))).status, 404);

  // 2. GET /live/matches/{id} stamps touchDetailView(targetId) at most once per 30 s per match (and swallows errors)!
  const r1 = await h(new Request("https://api.test/live/matches/m_old009"));
  assert.equal(r1.status, 200);
  assert.equal(touched.length, 1);
  assert.equal(touched[0][0], "m_live02", "alias read must stamp canonical targetId");
  // Within 30 s: throttled (no second write).
  nowMs += 10_000;
  assert.equal((await h(new Request("https://api.test/live/matches/m_live02"))).status, 200);
  assert.equal(touched.length, 1);
  // After 30 s: stamps again; even if touchDetailView throws, GET still returns 200 OK!
  nowMs += 25_000;
  touchShouldFail = true;
  assert.equal((await h(new Request("https://api.test/live/matches/m_live02"))).status, 200);
  assert.equal(touched.length, 2);

  // Astra P2-2 & P2-13: key_retired / out_of_scope FINAL targets excluded from /live/scores;
  // retired alias resolving to active canonical target still resolves; freshAt exposed from last_fresh_at!
  const retRows = [
    { match: "m_ok0001", revision: 2, status: "in_play", minute: 40, home_score: 1, away_score: 0, expires_at: later, last_fresh_at: "2025-09-20T20:10:55Z", updated_at: "2025-09-20T20:10:00Z" },
    { match: "m_ret001", revision: 2, status: "in_play", minute: 40, home_score: 2, away_score: 0, key_retired: true, expires_at: later },
    { match: "m_oos001", revision: 2, status: "in_play", minute: 40, home_score: 3, away_score: 0, out_of_scope: true, expires_at: later },
    { match: "m_ali001", revision: 1, status: "in_play", key_retired: true, replaced_by: "m_ok0001", expires_at: later },
  ];
  const retById = Object.fromEntries(retRows.map((r) => [r.match, r]));
  const retRead = {
    state: async (id) => retById[id] ?? null,
    events: async () => [],
    stats: async () => [],
    states: async () => retRows,
  };
  const retRes = await createLiveHandler(retRead, { clock: () => nowMs, config: PUBLIC_CONFIG })(
    new Request("https://api.test/live/scores"),
  );
  const retBody = await retRes.json();
  assert.equal(retBody.matches.m_ret001, undefined, "key_retired final target must be excluded");
  assert.equal(retBody.matches.m_oos001, undefined, "out_of_scope final target must be excluded");
  assert.equal(retBody.matches.m_ali001?.score?.home, 1, "retired alias to active target must resolve");
  assert.equal(retBody.matches.m_ok0001?.freshAt, "2025-09-20T20:10:55Z", "freshAt must come from last_fresh_at");

  // Astra P2-4: slow/hanging touchDetailView must be bounded by touchTimeoutMs and never stall GET /live/matches/{id}!
  let slowCalled = false;
  const slowRead = { ...retRead, touchDetailView: () => { slowCalled = true; return new Promise(() => {}); } };
  const t0 = Date.now();
  const fastRes = await createLiveHandler(slowRead, { clock: () => nowMs, config: PUBLIC_CONFIG, touchTimeoutMs: 40 })(
    new Request("https://api.test/live/matches/m_ok0001"),
  );
  assert.equal(fastRes.status, 200);
  assert.ok(slowCalled);
  assert.ok(Date.now() - t0 < 400, `hung touchDetailView stalled response for ${Date.now() - t0}ms`);

  // R2-P2-5 & R2-P2-6: scoreItem exposes numeric generation; GET /live/matches/{alias} to excluded final target returns 404 & never stamps!
  assert.equal(typeof retBody.matches.m_ok0001?.generation, "number", "scoreItem must expose numeric generation");
  const exclTouches = [];
  const exclRows = {
    m_alx01: { match: "m_alx01", revision: 1, generation: 1, status: "in_play", key_retired: true, replaced_by: "m_oos01", expires_at: later },
    m_oos01: { match: "m_oos01", revision: 2, generation: 2, status: "in_play", out_of_scope: true, home_score: 2, away_score: 1, kickoff_at: "2025-09-20T19:00:00Z", expires_at: later },
  };
  const exclHandler = createLiveHandler(
    {
      state: async (id) => exclRows[id] ?? null,
      states: async () => Object.values(exclRows),
      events: async () => [],
      stats: async () => [],
      touchDetailView: async (id) => exclTouches.push(id),
    },
    { clock: () => nowMs, config: PUBLIC_CONFIG },
  );
  assert.equal((await exclHandler(new Request("https://api.test/live/matches/m_alx01"))).status, 404);
  assert.deepEqual(exclTouches, [], "excluded final target must never be stamped as detail-viewed");
});

test("liveBody strips TBD/Unknown placeholder scorer and assist names while preserving real player names", async () => {
  const placeholderTables = {
    state: {
      m_tbd001: {
        match: "m_tbd001", revision: 2, provider: "pitchapi", status: "in_play", minute: 41, period: "first_half",
        home_score: 1, away_score: 0, kickoff_at: "2025-09-20T19:00:00Z", home_team: "t_lyon01", away_team: "t_psg001",
        updated_at: "2025-09-20T19:41:00Z", core_families: [], expires_at: later,
      },
    },
    events: {
      m_tbd001: [
        { match: "m_tbd001", seq: 1, revision: 2, event_type: "goal", minute: 40, period: "first_half", team_id: "t_lyon01", player_name: "TBD", related_player_name: "Unknown", is_cancelled: false, expires_at: later },
        { match: "m_tbd001", seq: 2, revision: 2, event_type: "yellow_card", minute: 41, period: "first_half", team_id: "t_psg001", player_name: "Na", is_cancelled: false, expires_at: later },
      ],
    },
    stats: { m_tbd001: [] },
  };
  const tbdHandler = createLiveHandler(
    {
      state: async (id) => placeholderTables.state[id] ?? null,
      events: async (id) => placeholderTables.events[id] ?? [],
      stats: async (id) => placeholderTables.stats[id] ?? [],
    },
    { clock: () => NOW, config: PUBLIC_CONFIG },
  );
  const res = await tbdHandler(new Request("https://api.test/live/matches/m_tbd001"));
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.events[0].playerName, null, "TBD player_name must be served as null");
  assert.equal(body.events[0].relatedPlayerName, null, "Unknown related_player_name must be served as null");
  assert.equal(body.events[1].playerName, "Na", "real short surname must be preserved");
});
