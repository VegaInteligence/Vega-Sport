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
