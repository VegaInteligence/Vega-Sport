// The site's live client (doc "Live"): the full state, the broadcast revisions applied to
// it in order (a gap reloads, a correction replaces), the hand-over to core, and the
// AppSync Events WebSocket handshake.
//
// Stage 1C failure modes and expected outcomes (written before the implementation):
//  L1 Synthetic match IDs with 7..10 digits (m_v1234567..m_v1234567890) rejected by
//     isLiveWindow / readLive / subscribeLive → MATCH accepts /^m_(?:[A-Za-z0-9]{6}|v\d{7,10})$/,
//     matching backend/api/src/live.mjs, while rejecting 6-digit m_v123456, 11-digit m_v12345678901,
//     and non-digit suffixes.
//  L2 Long extra-time/penalty/delayed matches drop out at 3 h, or "awarded" matches keep polling →
//     LIVE_SPAN_MS = 4.5 h (16_200_000 ms, matching backend MAX_LIVE_SPAN = 4.5 h), active through
//     kickoff + 4.5 h and inactive past it; "awarded" is treated as a terminal status in isLiveWindow.
//  L3 HTTP 503 from GET /live/matches/{id} drops Retry-After → readLive throws Error("Direct indisponible.")
//     with status = 503, retryable = true, retryAfterMs parsed from delta-seconds or HTTP-date,
//     defaulting to 1000 ms when missing/invalid and clamped to [250, 10000] ms; non-503 errors are not retryable.
//  L4 WebSocket drops wait up to 30 s or storm reconnects on onerror+onclose → subscribeLive reconnects
//     with jittered exponential backoff (1s -> 2s -> 4s -> 8s -> 15s, reset on connection_ack),
//     deduplicates onerror+onclose to one timer/attempt, and invokes onReconnect() ONLY on a reconnected
//     socket's connection_ack (never on the initial connect, never twice per socket).
//  L5 Offline->online recovery stays stuck in backoff or on a half-open socket → browser "online" event
//     on onlineTarget cancels pending backoff, resets attempt, reconnects immediately, and cleans up the
//     listener on unsubscribe or refusal.
//  L6 Reconnecting after explicit unsubscribe() or AppSync refusal (connection_error / subscribe_error /
//     error) loops against an expired key → refusal calls onRefused(), closes socket, detaches online
//     listener, and permanently suppresses reconnects; unsubscribe() is idempotent and suppresses reconnects.
//  L7 Stale callbacks from a replaced or unsubscribed socket corrupt state or open duplicate sockets →
//     all callbacks on non-current sockets are silently ignored without throwing.
import test from "node:test";
import assert from "node:assert/strict";
import {
  LIVE_SPAN_MS,
  applyLive,
  forgetLiveConfig,
  isLiveWindow,
  liveConfigured,
  loadLiveConfig,
  missing,
  newer,
  readLive,
  subscribeLive,
} from "../dashboard/frontend/src/services/live-client.js";

const CONFIG = { origin: "https://api.example", enabled: true, http: "abc.appsync-api.us-east-2.amazonaws.com", realtime: "abc.appsync-realtime-api.us-east-2.amazonaws.com", key: "da2-public" };
const KICKOFF = Date.parse("2025-09-20T19:00:00Z");
const STATE = {
  match: "m_live01", revision: 4, status: "in_play", provisional: false, minute: 12, minuteAdded: null, period: "first_half",
  score: { home: 1, away: 0 }, families: { score: "live", events: "live", stats: "live" },
  events: [{ seq: 1, revision: 2, type: "goal", minute: 9, teamId: "t_home01", player: null, cancelled: false }], stats: [],
};
const round = (revision, body) => ({ match: "m_live01", revision, ...body });
const live = (status, minute, home, away) => ({ status, minute, minute_added: null, period: "second_half", home_score: home, away_score: away, finished_at: null });

test("live only with a provider and the three AppSync settings", () => {
  assert.equal(liveConfigured(CONFIG), true);
  assert.equal(liveConfigured({ ...CONFIG, key: "" }), false);
  assert.equal(liveConfigured({ ...CONFIG, enabled: false }), false);
  assert.equal(liveConfigured(null), false);
});

test("the live settings: kept for the visit when on, five minutes when off, never after a failure", async () => {
  const calls = [];
  const answer = (body) => async (url) => {
    calls.push(url);
    return { ok: true, status: 200, json: async () => body };
  };
  const { origin, ...settings } = CONFIG;
  forgetLiveConfig();
  const off = await loadLiveConfig({ origin, fetcher: answer({ enabled: false }), now: 0 });
  assert.equal(liveConfigured(off), false);
  await loadLiveConfig({ origin, fetcher: answer(settings), now: 60_000 }); // still "off": not asked
  assert.equal(calls.length, 1);
  assert.deepEqual(await loadLiveConfig({ origin, fetcher: answer(settings), now: 6 * 60_000 }), CONFIG);
  await loadLiveConfig({ origin, fetcher: answer({ enabled: false }), now: 60 * 60_000 }); // on: kept
  assert.equal(calls.length, 2);
  forgetLiveConfig();
  const failing = async () => ({ ok: false, status: 503 });
  assert.equal(await loadLiveConfig({ origin, fetcher: failing, now: 0 }), null);
  assert.deepEqual(await loadLiveConfig({ origin, fetcher: answer(settings), now: 1 }), CONFIG);
  forgetLiveConfig();
  // Nothing subscribes without the settings; a refused key asks for them again.
  let opened = 0;
  const Counted = class {
    constructor() {
      opened += 1;
    }
  };
  subscribeLive("m_live01", () => {}, { config: { ...CONFIG, enabled: false }, WebSocketImpl: Counted })();
  assert.equal(opened, 0);
  let socket = null,
    refused = 0;
  const Refusing = class {
    constructor() {
      socket = this;
      this.readyState = 1;
    }
    send() {}
    close() {}
  };
  const stop = subscribeLive("m_live01", () => {}, { config: CONFIG, WebSocketImpl: Refusing, onRefused: () => (refused += 1) });
  socket.onmessage({ data: JSON.stringify({ type: "connection_error", errors: [{ errorType: "UnauthorizedException" }] }) });
  assert.equal(refused, 1);
  stop();
});

test("the live window: 30 minutes before kick-off to 4.5 hours after, never once over (including awarded)", () => {
  assert.equal(LIVE_SPAN_MS, 4.5 * 60 * 60 * 1000);
  const match = { id: "m_live01", status: "not_started", timeUtc: "2025-09-20T19:00:00Z" };
  assert.equal(isLiveWindow(match, KICKOFF - 45 * 60000), false);
  assert.equal(isLiveWindow(match, KICKOFF - 20 * 60000), true);
  assert.equal(isLiveWindow({ ...match, status: "in_play" }, KICKOFF + 100 * 60000), true);
  assert.equal(isLiveWindow({ ...match, status: "finished" }, KICKOFF + 100 * 60000), false);
  assert.equal(isLiveWindow({ ...match, status: "awarded" }, KICKOFF + 100 * 60000), false);
  assert.equal(isLiveWindow({ ...match, status: "postponed" }, KICKOFF + 100 * 60000), false);
  assert.equal(isLiveWindow({ ...match, status: "canceled" }, KICKOFF + 100 * 60000), false);
  assert.equal(isLiveWindow({ ...match, status: "abandoned" }, KICKOFF + 100 * 60000), false);
  assert.equal(isLiveWindow(match, KICKOFF + 4 * 3600000), true);
  assert.equal(isLiveWindow(match, KICKOFF + 4.5 * 3600000), true);
  assert.equal(isLiveWindow(match, KICKOFF + 4.5 * 3600000 + 1), false);
  assert.equal(isLiveWindow({ ...match, id: "bad" }, KICKOFF), false);
});

test("L1 synthetic match IDs with 7..10 digits match live-client parity across window, read, and subscribe", async () => {
  const validIds = ["m_live01", "m_v1234567", "m_v12345678", "m_v123456789", "m_v1234567890"];
  const invalidIds = ["m_v123456", "m_v12345678901", "m_v123456a", "p_v12345678", "m_short"];
  const fetched = [];
  const fetcher = async (url) => {
    fetched.push(url);
    return { ok: true, status: 200, json: async () => STATE };
  };
  const sockets = [];
  class FakeSocket {
    constructor(url, protocols) {
      Object.assign(this, { url, protocols, sent: [], readyState: 1 });
      sockets.push(this);
    }
    send(text) {
      this.sent.push(JSON.parse(text));
    }
    close() {
      this.closed = true;
    }
  }
  for (const id of validIds) {
    assert.equal(isLiveWindow({ id, status: "not_started", timeUtc: "2025-09-20T19:00:00Z" }, KICKOFF), true, id);
    assert.deepEqual(await readLive(id, { config: CONFIG, fetcher }), STATE, id);
    const stop = subscribeLive(id, () => {}, { config: CONFIG, WebSocketImpl: FakeSocket, onlineTarget: null });
    const sock = sockets.at(-1);
    sock.onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
    assert.equal(sock.sent[0].channel, `/live/match/${id.replace(/_/g, "-")}`, id);
    stop();
  }
  assert.equal(fetched.length, validIds.length);
  const openedBefore = sockets.length;
  for (const id of invalidIds) {
    assert.equal(isLiveWindow({ id, status: "not_started", timeUtc: "2025-09-20T19:00:00Z" }, KICKOFF), false, id);
    assert.equal(await readLive(id, { config: CONFIG, fetcher }), null, id);
    subscribeLive(id, () => {}, { config: CONFIG, WebSocketImpl: FakeSocket, onlineTarget: null })();
  }
  assert.equal(fetched.length, validIds.length);
  assert.equal(sockets.length, openedBefore);
});

test("L3 readLive 503 parses Retry-After (delta-seconds, HTTP-date, default 1000 ms, clamped [250, 10000] ms)", async () => {
  const now = Date.parse("2026-12-04T12:00:00Z");
  const resp503 = (retryAfter) => async () => ({
    ok: false,
    status: 503,
    headers: retryAfter === undefined ? undefined : new Headers(retryAfter === null ? {} : { "Retry-After": retryAfter }),
  });
  const cases = [
    [undefined, 1000, "missing headers object"],
    [null, 1000, "absent Retry-After"],
    ["", 1000, "empty Retry-After"],
    ["not-a-date", 1000, "garbage Retry-After"],
    ["1, 2", 1000, "comma-separated malformed Retry-After defaults to 1000 ms"],
    ["2026-12-01", 1000, "ISO date (non-HTTP-date) defaults to 1000 ms"],
    ["-5", 1000, "negative delta-seconds"],
    ["0", 250, "zero clamped to 250 ms"],
    ["0.1", 250, "100 ms clamped to 250 ms"],
    ["0.5", 500, "fractional seconds"],
    ["1", 1000, "1 second"],
    [" 3 ", 3000, "padded 3 seconds"],
    ["30", 10000, "30 s clamped to 10000 ms"],
    [new Date(now + 4000).toUTCString(), 4000, "HTTP-date +4s"],
    [new Date(now - 5000).toUTCString(), 250, "past HTTP-date clamped to 250 ms"],
    [new Date(now + 60000).toUTCString(), 10000, "far future HTTP-date clamped to 10000 ms"],
  ];
  for (const [header, expectedMs, label] of cases) {
    await assert.rejects(
      () => readLive("m_live01", { config: CONFIG, fetcher: resp503(header), now }),
      (err) => {
        assert.equal(err instanceof Error, true, label);
        assert.equal(err.message, "Direct indisponible.", label);
        assert.equal(err.status, 503, label);
        assert.equal(err.retryable, true, label);
        assert.equal(err.retryAfterMs, expectedMs, label);
        return true;
      },
      label,
    );
  }
  await assert.rejects(
    () => readLive("m_live01", { config: CONFIG, fetcher: async () => ({ ok: false, status: 500, headers: new Headers({ "Retry-After": "1" }) }), now }),
    (err) => {
      assert.equal(err.message, "Direct indisponible.");
      assert.notEqual(err.retryable, true);
      assert.equal(err.retryAfterMs, undefined);
      return true;
    },
  );
});

test("the full state is read once, a missing one is null", async () => {
  const calls = [];
  const fetcher = async (url) => {
    calls.push(url);
    return url.endsWith("m_live01") ? { ok: true, status: 200, json: async () => STATE } : { ok: false, status: 404 };
  };
  assert.deepEqual(await readLive("m_live01", { config: CONFIG, fetcher }), STATE);
  assert.equal(await readLive("m_none01", { config: CONFIG, fetcher }), null);
  assert.equal(await readLive("../x", { config: CONFIG, fetcher }), null);
  assert.deepEqual(calls, ["https://api.example/live/matches/m_live01", "https://api.example/live/matches/m_none01"]);
});

test("revisions in order: state, a new event, statistics, a VAR correction, then core takes the score", () => {
  let state = applyLive(STATE, round(5, { state: live("in_play", 70, 2, 0) }));
  assert.deepEqual([state.revision, state.minute, state.score], [5, 70, { home: 2, away: 0 }]);
  const goal = { seq: 2, provider_event_id: "e2", revision: 6, event_type: "goal", minute: 70, team_id: "t_home01", player_id: "p_aaaaa1", player_name: "Buteur", is_cancelled: false };
  state = applyLive(state, round(6, { state: live("in_play", 70, 3, 0), events: [goal] }));
  assert.equal(applyLive(state, round(6, { events: [goal] })), state); // already applied
  assert.deepEqual(state.events.map((e) => [e.seq, e.type, e.player]), [[1, "goal", null], [2, "goal", "p_aaaaa1"]]);
  state = applyLive(state, round(7, { stats: [{ team_id: "t_home01", possession_pct: 55, total_shots: 9, revision: 7 }] }));
  assert.deepEqual(state.stats, [{ teamId: "t_home01", revision: 7, possessionPct: 55, totalShots: 9 }]);
  // VAR: the same event, a new revision, cancelled, and the score back.
  state = applyLive(state, round(8, { state: live("in_play", 72, 2, 0), events: [{ ...goal, revision: 8, is_cancelled: true }] }));
  assert.deepEqual([state.events.length, state.events[1].cancelled, state.events[1].revision, state.score.home], [2, true, 8, 2]);
  state = applyLive(state, round(9, { state: { ...live("finished", 90, 2, 1), finished_at: "2025-09-20T20:55:00Z" } }));
  assert.deepEqual([state.provisional, state.finishedAt], [true, "2025-09-20T20:55:00Z"]); // the whistle: a provisional result
  state = applyLive(state, round(10, { families: ["score"] }));
  assert.deepEqual([state.provisional, state.families], [false, { score: "core", events: "live", stats: "live" }]);
});

test("a missing revision asks for the full state; another match or an older read changes nothing", () => {
  assert.equal(missing(STATE, round(5, {})), false);
  assert.equal(missing(STATE, round(7, {})), true);
  assert.equal(applyLive(STATE, round(7, { state: live("in_play", 80, 5, 5) })), STATE);
  assert.equal(missing(STATE, { ...round(9, {}), match: "m_other1" }), false);
  assert.equal(applyLive(STATE, { ...round(5, { state: live("in_play", 80, 5, 5) }), match: "m_other1" }), STATE);
  assert.equal(missing(null, round(9, {})), false);
  assert.equal(newer(STATE, { revision: 3 }), false);
  assert.equal(newer(STATE, { revision: 4 }), true);
  assert.equal(newer(null, { revision: 1 }), true);
});

test("AppSync Events: the key in the subprotocol, init, then the match channel", () => {
  const sockets = [];
  class FakeSocket {
    constructor(url, protocols) {
      Object.assign(this, { url, protocols, sent: [], readyState: 1 });
      sockets.push(this);
    }
    send(text) {
      this.sent.push(JSON.parse(text));
    }
    close() {
      this.closed = true;
    }
  }
  const changes = [];
  const stop = subscribeLive("m_live01", (c) => changes.push(c), { config: CONFIG, WebSocketImpl: FakeSocket });
  const socket = sockets[0];
  assert.equal(socket.url, `wss://${CONFIG.realtime}/event/realtime`);
  assert.equal(socket.protocols[0], "aws-appsync-event-ws");
  const header = JSON.parse(Buffer.from(socket.protocols[1].slice("header-".length), "base64url").toString());
  assert.deepEqual(header, { host: CONFIG.http, "x-api-key": CONFIG.key });
  socket.onopen();
  socket.onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  assert.deepEqual(socket.sent.map((m) => m.type), ["connection_init", "subscribe"]);
  assert.equal(socket.sent[1].channel, "/live/match/m-live01"); // AppSync: no underscore in a segment
  socket.onmessage({ data: JSON.stringify({ type: "data", id: socket.sent[1].id, event: JSON.stringify({ match: "m_live01", revision: 1 }) }) });
  socket.onmessage({ data: JSON.stringify({ type: "data", id: "other", event: "{}" }) });
  assert.deepEqual(changes, [{ match: "m_live01", revision: 1 }]);
  stop();
  assert.equal(socket.sent.at(-1).type, "unsubscribe");
  assert.equal(socket.closed, true);
});

function createFakeTimers() {
  let nextId = 1;
  const scheduled = new Map();
  const history = [];
  return {
    scheduled,
    history,
    setTimer(fn, delay) {
      const id = nextId++;
      scheduled.set(id, { fn, delay });
      history.push({ id, delay });
      return id;
    },
    clearTimer(id) {
      scheduled.delete(id);
    },
    fireNext() {
      const entry = scheduled.entries().next().value;
      assert.ok(entry, "expected a scheduled timer");
      const [id, { fn, delay }] = entry;
      scheduled.delete(id);
      fn();
      return delay;
    },
  };
}

function createOnlineTarget() {
  const listeners = new Map();
  return {
    listeners,
    addEventListener(name, fn) {
      if (!listeners.has(name)) listeners.set(name, new Set());
      listeners.get(name).add(fn);
    },
    removeEventListener(name, fn) {
      listeners.get(name)?.delete(fn);
    },
    emit(name) {
      for (const fn of [...(listeners.get(name) || [])]) fn();
    },
  };
}

test("L4 subscribeLive backoff (1s->2s->4s->8s->15s, jittered, reset on ack), onerror+onclose dedup, onReconnect", () => {
  const timers = createFakeTimers();
  const onlineTarget = createOnlineTarget();
  const sockets = [];
  class FakeSocket {
    constructor(url, protocols) {
      Object.assign(this, { url, protocols, sent: [], readyState: 1, closed: false });
      sockets.push(this);
    }
    send(text) {
      this.sent.push(JSON.parse(text));
    }
    close() {
      this.closed = true;
      this.readyState = 3;
    }
  }
  let reconnects = 0;
  // random = () => 1 yields the upper bound of [0.8*base, 1.0*base], exact 1000, 2000, 4000, 8000, 15000.
  const stop = subscribeLive("m_live01", () => {}, {
    config: CONFIG,
    WebSocketImpl: FakeSocket,
    onReconnect: () => (reconnects += 1),
    setTimer: timers.setTimer,
    clearTimer: timers.clearTimer,
    random: () => 1,
    onlineTarget,
  });
  assert.equal(sockets.length, 1);
  // First connect: connection_ack must NOT fire onReconnect.
  sockets[0].onopen();
  sockets[0].onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  sockets[0].onmessage({ data: JSON.stringify({ type: "connection_ack" }) }); // duplicate ack ignored
  assert.equal(reconnects, 0);
  assert.equal(sockets[0].sent.filter((m) => m.type === "subscribe").length, 1);

  // Drop 1: onerror immediately followed by onclose -> must schedule ONLY ONE timer (1s).
  sockets[0].onerror(new Error("boom"));
  sockets[0].onclose();
  assert.equal(timers.scheduled.size, 1);
  assert.equal(timers.fireNext(), 1000);
  assert.equal(sockets.length, 2);

  // Consecutive drops without connection_ack: 2s, 4s, 8s, 15s, 15s (capped).
  const expectedDelays = [2000, 4000, 8000, 15000, 15000];
  for (const expected of expectedDelays) {
    sockets.at(-1).onclose();
    assert.equal(timers.scheduled.size, 1);
    assert.equal(timers.fireNext(), expected);
  }
  assert.equal(reconnects, 0);

  // Reconnected socket finally receives connection_ack -> fires onReconnect ONCE and resets backoff!
  const recovered = sockets.at(-1);
  recovered.onopen();
  recovered.onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  recovered.onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  assert.equal(reconnects, 1);
  assert.equal(recovered.sent.filter((m) => m.type === "subscribe").length, 1);

  // Next drop starts back at 1s!
  recovered.onclose();
  assert.equal(timers.fireNext(), 1000);
  stop();

  // Jitter check: random = () => 0 produces strictly shorter delay than random = () => 1 (and > 0).
  const jitterTimers = createFakeTimers();
  const jitterSockets = [];
  class JitterSocket extends FakeSocket {
    constructor(u, p) {
      super(u, p);
      jitterSockets.push(this);
    }
  }
  const stopJitter = subscribeLive("m_live01", () => {}, {
    config: CONFIG,
    WebSocketImpl: JitterSocket,
    setTimer: jitterTimers.setTimer,
    clearTimer: jitterTimers.clearTimer,
    random: () => 0,
    onlineTarget: null,
  });
  jitterSockets[0].onclose();
  const lowDelay = jitterTimers.history[0].delay;
  assert.ok(lowDelay >= 750 && lowDelay < 1000, `expected jittered 1s delay in [750, 1000), got ${lowDelay}`);
  stopJitter();
});

test("L5 browser online event cancels backoff, resets schedule, reconnects immediately, and cleans up", () => {
  const timers = createFakeTimers();
  const onlineTarget = createOnlineTarget();
  const sockets = [];
  class FakeSocket {
    constructor() {
      Object.assign(this, { sent: [], readyState: 1, closed: false });
      sockets.push(this);
    }
    send(text) {
      this.sent.push(JSON.parse(text));
    }
    close() {
      this.closed = true;
      this.readyState = 3;
    }
  }
  let reconnects = 0;
  const stop = subscribeLive("m_live01", () => {}, {
    config: CONFIG,
    WebSocketImpl: FakeSocket,
    onReconnect: () => (reconnects += 1),
    setTimer: timers.setTimer,
    clearTimer: timers.clearTimer,
    random: () => 1,
    onlineTarget,
  });
  assert.equal(onlineTarget.listeners.get("online")?.size, 1);

  // P2-4a: firing "online" BEFORE the very first connection_ack replaces socket #0,
  // and socket #1's first connection_ack must NOT trigger onReconnect!
  onlineTarget.emit("online");
  assert.equal(sockets.length, 2);
  sockets[1].onopen();
  sockets[1].onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  assert.equal(reconnects, 0, "first-ever connection_ack after pre-ACK online must NOT fire onReconnect");

  // Drop twice after initial ACK to push backoff to 2s, then leave backoff timer pending.
  sockets[1].onclose();
  timers.fireNext(); // 1s -> sockets[2]
  sockets[2].onclose(); // schedules 2s timer
  assert.equal(timers.scheduled.size, 1);

  // Browser comes back online -> cancels pending 2s timer and opens socket immediately!
  onlineTarget.emit("online");
  assert.equal(timers.scheduled.size, 0);
  assert.equal(sockets.length, 4);
  sockets[3].onopen();
  sockets[3].onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  assert.equal(reconnects, 1);

  // Half-open zombie socket (readyState === 1) when browser transitions online -> replaces socket & fires onReconnect.
  onlineTarget.emit("online");
  assert.equal(sockets[3].closed, true);
  assert.equal(sockets.length, 5);
  sockets[4].onopen();
  sockets[4].onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  assert.equal(reconnects, 2);

  // Stuck CONNECTING socket (readyState === 0) when browser transitions online -> also replaced immediately!
  sockets[4].readyState = 0;
  onlineTarget.emit("online");
  assert.equal(sockets[4].closed, true);
  assert.equal(sockets.length, 6);
  sockets[5].onopen();
  sockets[5].onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  assert.equal(reconnects, 3);

  // Unsubscribe removes online listener and prevents any further reconnects.
  stop();
  assert.equal(onlineTarget.listeners.get("online")?.size || 0, 0);
  onlineTarget.emit("online");
  assert.equal(sockets.length, 6);
});

test("L6/L7 refusal and unsubscribe never reconnect, and stale socket callbacks are completely ignored", () => {
  for (const errorType of ["connection_error", "subscribe_error", "error"]) {
    const timers = createFakeTimers();
    const onlineTarget = createOnlineTarget();
    const sockets = [];
    const changes = [];
    let refused = 0;
    let reconnects = 0;
    class FakeSocket {
      constructor() {
        Object.assign(this, { sent: [], readyState: 1, closed: false });
        sockets.push(this);
      }
      send(text) {
        this.sent.push(JSON.parse(text));
      }
      close() {
        this.closed = true;
        this.readyState = 3;
      }
    }
    const stop = subscribeLive("m_live01", (c) => changes.push(c), {
      config: CONFIG,
      WebSocketImpl: FakeSocket,
      onRefused: () => (refused += 1),
      onReconnect: () => (reconnects += 1),
      setTimer: timers.setTimer,
      clearTimer: timers.clearTimer,
      random: () => 1,
      onlineTarget,
    });
    const sock = sockets[0];
    sock.onmessage({ data: JSON.stringify({ type: errorType }) });
    assert.equal(refused, 1, errorType);
    assert.equal(sock.closed, true, errorType);
    assert.equal(onlineTarget.listeners.get("online")?.size || 0, 0, errorType);
    // AppSync closing the socket right after refusal must NOT schedule a reconnect.
    sock.onclose();
    sock.onerror(new Error("after-refused"));
    onlineTarget.emit("online");
    assert.equal(timers.scheduled.size, 0, errorType);
    assert.equal(sockets.length, 1, errorType);
    assert.equal(reconnects, 0, errorType);
    stop();
    stop(); // idempotent
  }

  // Stale socket callbacks after replacement and after unsubscribe.
  const timers = createFakeTimers();
  const onlineTarget = createOnlineTarget();
  const sockets = [];
  const changes = [];
  let refused = 0;
  let reconnects = 0;
  class FakeSocket {
    constructor() {
      Object.assign(this, { sent: [], readyState: 1, closed: false });
      sockets.push(this);
    }
    send(text) {
      this.sent.push(JSON.parse(text));
    }
    close() {
      this.closed = true;
      this.readyState = 3;
    }
  }
  const stop = subscribeLive("m_live01", (c) => changes.push(c), {
    config: CONFIG,
    WebSocketImpl: FakeSocket,
    onRefused: () => (refused += 1),
    onReconnect: () => (reconnects += 1),
    setTimer: timers.setTimer,
    clearTimer: timers.clearTimer,
    random: () => 1,
    onlineTarget,
  });
  const s1 = sockets[0];
  s1.onopen();
  s1.onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  s1.onclose();
  timers.fireNext();
  const s2 = sockets[1];
  s2.onopen();
  s2.onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  assert.equal(reconnects, 1);

  // Stale s1 firing events must do nothing and must not throw.
  const s2SentBefore = s2.sent.length;
  s1.onopen();
  s1.onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  s1.onmessage({ data: JSON.stringify({ type: "connection_error" }) });
  s1.onmessage({ data: JSON.stringify({ type: "data", id: "live-m_live01", event: JSON.stringify({ match: "m_live01", revision: 99 }) }) });
  s1.onerror(new Error("stale"));
  s1.onclose();
  assert.deepEqual(changes, []);
  assert.equal(refused, 0);
  assert.equal(reconnects, 1);
  assert.equal(timers.scheduled.size, 0);
  assert.equal(s2.sent.length, s2SentBefore);

  // Unsubscribe while a reconnect timer is pending cancels timer and ignores late callbacks.
  s2.onclose();
  assert.equal(timers.scheduled.size, 1);
  stop();
  assert.equal(timers.scheduled.size, 0);
  s2.onmessage({ data: JSON.stringify({ type: "data", id: "live-m_live01", event: JSON.stringify({ match: "m_live01", revision: 100 }) }) });
  s2.onclose();
  assert.deepEqual(changes, []);
  assert.equal(timers.scheduled.size, 0);
  assert.equal(sockets.length, 2);
});

test("P1-1: stale in-flight loadLiveConfig started before forgetLiveConfig never overwrites cache or clears newer pending", async () => {
  const { origin, ...base } = CONFIG;
  let res1, res2;
  const p1 = new Promise((r) => (res1 = r));
  const p2 = new Promise((r) => (res2 = r));
  let calls = 0;
  const fetcher = () => {
    calls += 1;
    return calls === 1 ? p1 : p2;
  };
  forgetLiveConfig();
  const req1 = loadLiveConfig({ origin, fetcher, now: 100 });
  forgetLiveConfig();
  const req2 = loadLiveConfig({ origin, fetcher, now: 200 });
  const req2Coalesced = loadLiveConfig({ origin, fetcher, now: 201 });
  assert.equal(req2, req2Coalesced, "same in-flight request coalesced");
  assert.equal(calls, 2);

  // Stale req1 resolves with old key BEFORE req2 resolves -> MUST NOT populate cache or clear req2 pending!
  res1({ ok: true, status: 200, json: async () => ({ ...base, key: "da2-stale" }) });
  await req1;
  // Another call while req2 is still in-flight MUST still coalesce with req2 (NOT start call #3 or return da2-stale!).
  const req2StillCoalesced = loadLiveConfig({ origin, fetcher, now: 202 });
  assert.equal(req2StillCoalesced, req2, "stale req1 finally did not clear newer pending or poison cache");
  assert.equal(calls, 2);

  // Now req2 resolves with fresh key -> populates cache cleanly!
  res2({ ok: true, status: 200, json: async () => ({ ...base, key: "da2-fresh" }) });
  const fresh = await req2;
  assert.equal(fresh.key, "da2-fresh");
  const fromCache = await loadLiveConfig({ origin, fetcher, now: 203 });
  assert.equal(fromCache.key, "da2-fresh");
  assert.equal(calls, 2);
  forgetLiveConfig();
});

test("PL-63c: offline-first-load or dropped initial WebSocket triggers onReconnect on first connection_ack", () => {
  const sockets = [];
  class FakeWS {
    constructor(url, protocols) {
      this.url = url;
      this.protocols = protocols;
      this.readyState = 0;
      this.sent = [];
      sockets.push(this);
    }
    send(msg) { this.sent.push(JSON.parse(msg)); }
    close() { this.readyState = 3; }
  }
  const timers = [];
  const listeners = new Map();
  const onlineTarget = {
    addEventListener(ev, fn) { listeners.set(ev, fn); },
    removeEventListener(ev) { listeners.delete(ev); },
  };
  let reconnects = 0;
  const stop = subscribeLive("m_123456", () => {}, {
    config: CONFIG,
    WebSocketImpl: FakeWS,
    onReconnect: () => { reconnects += 1; },
    setTimer: (fn) => { timers.push(fn); return timers.length; },
    clearTimer: () => {},
    onlineTarget,
  });

  // 1) Initial attempt fails BEFORE connection_ack (simulates offline-first-load / immediate socket drop)
  assert.equal(sockets.length, 1);
  sockets[0].onclose();
  assert.equal(reconnects, 0);
  assert.equal(timers.length, 1, "reconnect timer scheduled");

  // 2) Network recovers and retry socket receives the VERY FIRST connection_ack -> MUST call onReconnect()!
  timers.shift()();
  assert.equal(sockets.length, 2);
  sockets[1].onopen();
  sockets[1].onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  assert.equal(reconnects, 1, "PL-63c: recovery after failed initial connect must call onReconnect()");

  // 3) Healthy first connect without prior failure must NOT call onReconnect()
  let healthyReconnects = 0;
  const healthySockets = [];
  class HealthyWS {
    constructor() { this.sent = []; healthySockets.push(this); }
    send(msg) { this.sent.push(JSON.parse(msg)); }
    close() {}
  }
  const stop2 = subscribeLive("m_123456", () => {}, {
    config: CONFIG,
    WebSocketImpl: HealthyWS,
    onReconnect: () => { healthyReconnects += 1; },
    setTimer: () => 1,
    clearTimer: () => {},
  });
  healthySockets[0].onopen();
  healthySockets[0].onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  assert.equal(healthyReconnects, 0, "healthy first connection must not double-fetch via onReconnect");
  stop();
  stop2();
});

test("L8: subscribeLive multiplexes concurrent matches over ONE shared WebSocket and deduplicates refusal config refresh", async () => {
  const timers = createFakeTimers();
  const onlineTarget = createOnlineTarget();
  const sockets = [];
  class SharedFakeSocket {
    constructor(url, protocols) {
      Object.assign(this, { url, protocols, sent: [], readyState: 1, closed: false });
      sockets.push(this);
    }
    send(text) {
      this.sent.push(JSON.parse(text));
    }
    close() {
      this.closed = true;
      this.readyState = 3;
    }
  }
  const got1 = [], got2 = [], got3 = [], got1Dup = [];
  let rec1 = 0, rec2 = 0, rec3 = 0, ref1 = 0, ref2 = 0;

  // 1) Two concurrent matches share ONE socket & ONE online listener!
  const stop1 = subscribeLive("m_live01", (c) => got1.push(c), {
    config: CONFIG, WebSocketImpl: SharedFakeSocket,
    onReconnect: () => (rec1 += 1), onRefused: () => (ref1 += 1),
    setTimer: timers.setTimer, clearTimer: timers.clearTimer, random: () => 1, onlineTarget,
  });
  const stop2 = subscribeLive("m_live02", (c) => got2.push(c), {
    config: CONFIG, WebSocketImpl: SharedFakeSocket,
    onReconnect: () => (rec2 += 1), onRefused: () => (ref2 += 1),
    setTimer: timers.setTimer, clearTimer: timers.clearTimer, random: () => 1, onlineTarget,
  });
  // Duplicate subscriber on same match gets unique AppSync subscription id without opening a 2nd socket!
  const stop1Dup = subscribeLive("m_live01", (c) => got1Dup.push(c), {
    config: CONFIG, WebSocketImpl: SharedFakeSocket,
    setTimer: timers.setTimer, clearTimer: timers.clearTimer, random: () => 1, onlineTarget,
  });
  assert.equal(sockets.length, 1, "Multiple live cards MUST multiplex over 1 shared WebSocket");
  assert.equal(onlineTarget.listeners.get("online")?.size, 1, "Shared connection registers 1 online listener");

  const s0 = sockets[0];
  s0.onopen();
  s0.onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  const subMsgs = s0.sent.filter((m) => m.type === "subscribe");
  assert.equal(subMsgs.length, 3);
  assert.equal(new Set(subMsgs.map((m) => m.id)).size, 3, "Every subscriber must have a unique subscription id");
  assert.equal(rec1, 0);
  assert.equal(rec2, 0);

  // 2) Late joiner on already-acked socket subscribes immediately without opening a 2nd socket or firing onReconnect!
  const stop3 = subscribeLive("m_live03", (c) => got3.push(c), {
    config: CONFIG, WebSocketImpl: SharedFakeSocket,
    onReconnect: () => (rec3 += 1),
    setTimer: timers.setTimer, clearTimer: timers.clearTimer, random: () => 1, onlineTarget,
  });
  assert.equal(sockets.length, 1);
  assert.equal(s0.sent.filter((m) => m.type === "subscribe").length, 4);
  assert.equal(rec3, 0);

  // 3) Events route strictly to their own subscriber ids
  const idByMatch = (ch) => s0.sent.filter((m) => m.type === "subscribe" && m.channel === ch).map((m) => m.id);
  const [id1a, id1b] = idByMatch("/live/match/m-live01");
  const [id2] = idByMatch("/live/match/m-live02");
  const [id3] = idByMatch("/live/match/m-live03");
  s0.onmessage({ data: JSON.stringify({ type: "data", id: id1a, event: JSON.stringify({ match: "m_live01", revision: 1 }) }) });
  s0.onmessage({ data: JSON.stringify({ type: "data", id: id1b, event: JSON.stringify({ match: "m_live01", revision: 1 }) }) });
  s0.onmessage({ data: JSON.stringify({ type: "data", id: id2, event: JSON.stringify({ match: "m_live02", revision: 2 }) }) });
  s0.onmessage({ data: JSON.stringify({ type: "data", id: id3, event: JSON.stringify({ match: "m_live03", revision: 3 }) }) });
  assert.deepEqual(got1, [{ match: "m_live01", revision: 1 }]);
  assert.deepEqual(got1Dup, [{ match: "m_live01", revision: 1 }]);
  assert.deepEqual(got2, [{ match: "m_live02", revision: 2 }]);
  assert.deepEqual(got3, [{ match: "m_live03", revision: 3 }]);

  // 4) Unsubscribing one match sends unsubscribe for that id ONLY and keeps the shared socket open!
  stop1Dup();
  stop3();
  assert.equal(s0.closed, false, "Shared socket must stay open while other subscribers remain");
  assert.deepEqual(s0.sent.filter((m) => m.type === "unsubscribe").map((m) => m.id), [id1b, id3]);

  // 5) Shared socket drops -> ONE backoff timer -> reconnects ONCE -> re-subscribes & notifies remaining active subs!
  s0.onclose();
  assert.equal(timers.scheduled.size, 1);
  timers.fireNext();
  assert.equal(sockets.length, 2);
  const s1 = sockets[1];
  s1.onopen();
  s1.onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
  assert.equal(s1.sent.filter((m) => m.type === "subscribe").length, 2);
  assert.equal(rec1, 1);
  assert.equal(rec2, 1);
  assert.equal(rec3, 0);

  // 6) Refusal notifies ALL remaining subscribers and closes socket; deduplicated forgetLiveConfig(CONFIG) avoids N-request storm!
  const { origin, ...base } = CONFIG;
  let cfgCalls = 0;
  let resolveCfg;
  const fetcher = () => {
    cfgCalls += 1;
    if (cfgCalls === 1) return Promise.resolve({ ok: true, status: 200, json: async () => base });
    return new Promise((r) => (resolveCfg = r));
  };
  forgetLiveConfig();
  const initialCfg = await loadLiveConfig({ origin, fetcher, now: 100 });
  assert.equal(cfgCalls, 1);
  s1.onmessage({ data: JSON.stringify({ type: "connection_error" }) });
  assert.equal(ref1, 1);
  assert.equal(ref2, 1);
  assert.equal(s1.closed, true);
  assert.equal(onlineTarget.listeners.get("online")?.size || 0, 0);
  // Both refused cards call forgetLiveConfig(initialCfg) + loadLiveConfig(...) -> ONLY ONE new /live/config request!
  forgetLiveConfig(initialCfg);
  const pA = loadLiveConfig({ origin, fetcher, now: 200 });
  forgetLiveConfig(initialCfg);
  const pB = loadLiveConfig({ origin, fetcher, now: 201 });
  assert.equal(cfgCalls, 2, "Deduplicated forgetLiveConfig(badConfig) must prevent N-request /live/config storm");
  assert.equal(pA, pB);
  resolveCfg({ ok: true, status: 200, json: async () => ({ ...base, key: "da2-rotated" }) });
  const rot = await pA;
  assert.equal(rot.key, "da2-rotated");
  stop1();
  stop2();
  forgetLiveConfig();
});
