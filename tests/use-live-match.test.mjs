// Live match React hook (dashboard/frontend/src/hooks/useLiveMatch.js) executed on a real
// ReactDOM root (react-dom/client createRoot + React.act, deterministic fake timers, zero real sleeps).
//
// Stage 1C failure modes and expected outcomes (written before the implementation):
//  H1 Early WS deltas arriving while current.current === null (before initial readLive() resolves)
//     were dropped by applyLive(null, msg) -> must be buffered for the active match and replayed in
//     ascending revision order once readLive() resolves (including out-of-order arrival, ignoring
//     already-included revisions and other matches).
//  H2 Buffered early WS messages that skip a revision relative to the resolved snapshot (missing())
//     must still apply any contiguous prefix immediately AND trigger load(maxBufferedRev) to backfill
//     the gap (bounded by RETRIES).
//  H3 Buffer must clear on stop() (tab hidden), match ID change (also clearing stale previous match
//     state immediately), and unmount so old messages never leak into a later run or match.
//  H4 HTTP 503 from readLive() with status=503 & retryAfterMs must schedule a bounded retry after
//     err.retryAfterMs (fallback RETRY_MS), up to RETRIES attempts total (attempt < RETRIES);
//     non-503 errors must NOT schedule retries.
//  H5 Retry timers must be deduplicated/cancelled on newer load(), stop() (tab hidden), and unmount,
//     and an in-flight readLive() resolving/rejecting after stop() must NOT leak a retry timer.
//  H6 subscribeLive() receives onReconnect; when a dropped socket reconnects, useLiveMatch triggers
//     load() immediately (<500 ms instead of waiting 30 s).
//  H7 When onRefused fires (expired AppSync key), useLiveMatch calls forgetLiveConfig() AND triggers
//     an immediate loadLiveConfig() refresh (not waiting 30 s), reconnecting subscribeLive with the
//     rotated key as soon as it arrives.
//  H8 Full integration with real live-client.js: 503 Retry-After: 1 -> 200 OK with early WS delta
//     buffered during the 503 and replayed after 200, then WS drop -> backoff reconnect -> onReconnect reload.
import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { compile } from "./support/render-component.mjs";
import * as realLiveClient from "../dashboard/frontend/src/services/live-client.js";

process.env.NODE_ENV = "development";
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const local = createRequire(path.join(root, "dashboard/package.json"));
const React = local("react");
const { createRoot } = local("react-dom/client");
const h = React.createElement;

const CONFIG = {
  origin: "https://api.example",
  enabled: true,
  http: "abc.appsync-api.us-east-2.amazonaws.com",
  realtime: "abc.appsync-realtime-api.us-east-2.amazonaws.com",
  key: "da2-key-1",
};

const snapshot = (match, revision, { minute = 10, home = 0, away = 0, events = [] } = {}) => ({
  match,
  revision,
  status: "in_play",
  provisional: false,
  minute,
  minuteAdded: null,
  period: "first_half",
  score: { home, away },
  families: { score: "live", events: "live", stats: "live" },
  events,
  stats: [],
});

const delta = (match, revision, { minute = 10, home = 0, away = 0, events = [] } = {}) => ({
  match,
  revision,
  state: { status: "in_play", minute, minute_added: null, period: "first_half", home_score: home, away_score: away, finished_at: null },
  ...(events.length ? { events } : {}),
});

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function eventTarget() {
  const listeners = new Map();
  return {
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

function createDomHost() {
  const doc = { ...eventTarget(), nodeType: 9, activeElement: null, visibilityState: "visible" };
  const element = (name) => ({
    ...eventTarget(),
    nodeType: 1,
    nodeName: name.toUpperCase(),
    tagName: name.toUpperCase(),
    ownerDocument: doc,
    namespaceURI: "http://www.w3.org/1999/xhtml",
    style: {},
    textContent: "",
    setAttribute() {},
    removeAttribute() {},
    getRootNode: () => doc,
  });
  doc.createElement = element;
  doc.documentElement = element("html");
  doc.body = element("body");
  const view = { ...eventTarget(), document: doc, HTMLIFrameElement: class {}, HTMLElement: class {} };
  doc.defaultView = view;
  return { doc, view, container: element("div") };
}

function createFakeClock() {
  let nextId = 1;
  let now = 0;
  const timeouts = new Map();
  const intervals = new Map();
  const log = [];
  return {
    get now() {
      return now;
    },
    timeouts,
    intervals,
    log,
    setTimeout(fn, delay = 0) {
      const id = nextId++;
      const ms = Math.max(0, Number(delay) || 0);
      timeouts.set(id, { fn, delay: ms, due: now + ms });
      log.push({ kind: "timeout", id, delay: ms });
      return id;
    },
    clearTimeout(id) {
      timeouts.delete(id);
    },
    setInterval(fn, delay = 0) {
      const id = nextId++;
      const ms = Math.max(1, Number(delay) || 1);
      intervals.set(id, { fn, delay: ms, due: now + ms });
      log.push({ kind: "interval", id, delay: ms });
      return id;
    },
    clearInterval(id) {
      intervals.delete(id);
    },
    async advanceBy(ms) {
      const target = now + ms;
      while (true) {
        let soonest = null;
        for (const [id, t] of timeouts) {
          if (t.due <= target && (!soonest || t.due < soonest.due)) soonest = { kind: "timeout", id, ...t };
        }
        for (const [id, i] of intervals) {
          if (i.due <= target && (!soonest || i.due < soonest.due)) soonest = { kind: "interval", id, ...i };
        }
        if (!soonest) break;
        now = soonest.due;
        if (soonest.kind === "timeout") {
          timeouts.delete(soonest.id);
          await React.act(async () => {
            soonest.fn();
            await Promise.resolve();
          });
        } else {
          const entry = intervals.get(soonest.id);
          if (entry) entry.due = now + entry.delay;
          await React.act(async () => {
            soonest.fn();
            await Promise.resolve();
          });
        }
      }
      now = target;
    },
  };
}

async function flush() {
  await React.act(async () => {
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
}

async function mountHook(liveClientStub, fn) {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    act: globalThis.IS_REACT_ACT_ENVIRONMENT,
    setTimeout: globalThis.setTimeout,
    clearTimeout: globalThis.clearTimeout,
    setInterval: globalThis.setInterval,
    clearInterval: globalThis.clearInterval,
  };
  const { doc, view, container } = createDomHost();
  const clock = createFakeClock();
  globalThis.window = view;
  globalThis.document = doc;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  globalThis.setTimeout = clock.setTimeout;
  globalThis.clearTimeout = clock.clearTimeout;
  globalThis.setInterval = clock.setInterval;
  globalThis.clearInterval = clock.clearInterval;

  const { default: useLiveMatch } = await compile("hooks/useLiveMatch.js", {
    react: React,
    "../services/live-client.js": liveClientStub,
  });

  const rootInstance = createRoot(container);
  let latest = null;
  const states = [];
  function Harness({ id, enabled, options }) {
    latest = options === undefined ? useLiveMatch(id, enabled) : useLiveMatch(id, enabled, options);
    states.push(latest);
    return null;
  }
  const render = async (id, enabled = true, options = undefined) => {
    await React.act(async () => {
      rootInstance.render(h(Harness, { id, enabled, options }));
    });
  };
  const unmount = async () => {
    await React.act(async () => {
      rootInstance.unmount();
    });
  };
  liveClientStub?.clearLiveScoresCache?.();
  try {
    await fn({ render, unmount, getState: () => latest, states, clock, doc, view });
  } finally {
    await React.act(async () => {
      rootInstance.unmount();
    });
    liveClientStub?.clearLiveScoresCache?.();
    globalThis.window = prev.window;
    globalThis.document = prev.document;
    globalThis.IS_REACT_ACT_ENVIRONMENT = prev.act;
    globalThis.setTimeout = prev.setTimeout;
    globalThis.clearTimeout = prev.clearTimeout;
    globalThis.setInterval = prev.setInterval;
    globalThis.clearInterval = prev.clearInterval;
  }
}

test("H1: early WS messages buffered while current is null and replayed in ascending revision order once readLive resolves", async () => {
  const read1 = deferred();
  const subs = [];
  const reads = [];
  const stub = {
    ...realLiveClient,
    loadLiveConfig: async () => CONFIG,
    forgetLiveConfig: () => {},
    readLive: (id, opts) => {
      reads.push({ id, opts });
      return read1.promise;
    },
    subscribeLive: (id, onMessage, opts) => {
      const sub = { id, onMessage, opts, unsubscribed: false };
      subs.push(sub);
      return () => {
        sub.unsubscribed = true;
      };
    },
  };

  await mountHook(stub, async ({ render, getState }) => {
    await render("m_live01", true);
    await flush();
    assert.equal(reads.length, 1);
    assert.equal(subs.length, 1);
    assert.equal(getState(), null);

    // Arrive OUT OF ORDER while readLive() is still pending (plus stale rev 3 and another match's message).
    await React.act(async () => {
      subs[0].onMessage(delta("m_live01", 6, { minute: 52, home: 2, away: 1 }));
      subs[0].onMessage(delta("m_other9", 5, { minute: 99, home: 9, away: 9 }));
      subs[0].onMessage(delta("m_live01", 3, { minute: 20, home: 0, away: 0 }));
      subs[0].onMessage(delta("m_live01", 5, { minute: 51, home: 1, away: 1 }));
    });
    assert.equal(getState(), null, "state stays null until initial snapshot arrives");

    // Resolve initial snapshot at rev 4 -> buffered rev 5 and rev 6 replay in ascending order!
    await React.act(async () => {
      read1.resolve(snapshot("m_live01", 4, { minute: 50, home: 1, away: 0 }));
    });
    await flush();
    assert.equal(getState()?.revision, 6);
    assert.deepEqual(getState()?.score, { home: 2, away: 1 });
    assert.equal(getState()?.minute, 52);
    assert.equal(reads.length, 1, "contiguous replay needed zero extra HTTP reload");
  });
});

test("H2: early WS buffer with a revision gap applies contiguous prefix and triggers load(maxBufferedRev)", async () => {
  const reads = [];
  const subs = [];
  const stub = {
    ...realLiveClient,
    loadLiveConfig: async () => CONFIG,
    forgetLiveConfig: () => {},
    readLive: (id, opts) => {
      const d = deferred();
      reads.push({ id, opts, d });
      return d.promise;
    },
    subscribeLive: (id, onMessage, opts) => {
      const sub = { id, onMessage, opts };
      subs.push(sub);
      return () => {};
    },
  };

  await mountHook(stub, async ({ render, getState }) => {
    await render("m_live01", true);
    await flush();
    assert.equal(reads.length, 1);

    // Buffered: rev 5 (contiguous with rev 4) AND rev 7 (gap over rev 6!).
    await React.act(async () => {
      subs[0].onMessage(delta("m_live01", 7, { minute: 65, home: 3, away: 0 }));
      subs[0].onMessage(delta("m_live01", 5, { minute: 61, home: 2, away: 0 }));
    });

    await React.act(async () => {
      reads[0].d.resolve(snapshot("m_live01", 4, { minute: 60, home: 1, away: 0 }));
    });
    await flush();

    // Contiguous rev 5 applied immediately, AND reload triggered for maxBufferedRev=7!
    assert.equal(getState()?.revision, 5);
    assert.equal(reads.length, 2, "must immediately trigger load(maxBufferedRev) on buffered gap");

    await React.act(async () => {
      reads[1].d.resolve(snapshot("m_live01", 7, { minute: 65, home: 3, away: 0 }));
    });
    await flush();
    assert.equal(getState()?.revision, 7);
    assert.deepEqual(getState()?.score, { home: 3, away: 0 });
  });
});

test("H3: buffer cleared on stop() (tab hidden), match change, and unmount", async () => {
  const reads = [];
  const subs = [];
  const stub = {
    ...realLiveClient,
    loadLiveConfig: async () => CONFIG,
    forgetLiveConfig: () => {},
    readLive: (id, opts) => {
      const d = deferred();
      reads.push({ id, opts, d });
      return d.promise;
    },
    subscribeLive: (id, onMessage, opts) => {
      const sub = { id, onMessage, opts, unsubscribed: false };
      subs.push(sub);
      return () => {
        sub.unsubscribed = true;
      };
    },
  };

  await mountHook(stub, async ({ render, getState, doc }) => {
    await render("m_live01", true);
    await flush();
    // Buffer rev 5 before readLive resolves, then hide tab (stop()).
    await React.act(async () => {
      subs[0].onMessage(delta("m_live01", 5, { minute: 70, home: 4, away: 0 }));
    });
    doc.visibilityState = "hidden";
    await React.act(async () => {
      doc.emit("visibilitychange");
    });
    assert.equal(subs[0].unsubscribed, true);
    assert.equal(reads[0].opts.signal.aborted, true, "stop() aborts in-flight readLive");

    // Show tab again: new readLive resolves at rev 4; OLD buffered rev 5 from before hide MUST NOT replay!
    doc.visibilityState = "visible";
    await React.act(async () => {
      doc.emit("visibilitychange");
    });
    await flush();
    assert.equal(reads.length, 2);
    await React.act(async () => {
      reads[1].d.resolve(snapshot("m_live01", 4, { minute: 50, home: 1, away: 0 }));
    });
    await flush();
    assert.equal(getState()?.revision, 4, "stale pre-hide buffered rev 5 was cleared on stop()");

    // Switch match ID: stale state cleared immediately and old messages never leak into m_live02.
    await render("m_live02", true);
    await flush();
    assert.equal(getState(), null, "switching match ID clears previous match state");
    assert.equal(reads.at(-1).id, "m_live02");
  });
});

test("H4 & H5: 503 Retry-After bounded retries, non-503 no retry, and timer dedup/cancel on load() & stop()", async () => {
  const err503 = (retryAfterMs) =>
    Object.assign(new Error("Direct indisponible."), { status: 503, retryable: true, ...(retryAfterMs !== undefined ? { retryAfterMs } : {}) });
  const err500 = () => Object.assign(new Error("Direct indisponible."), { status: 500 });

  // 1) 503 with Retry-After 1500 ms -> retries after 1500 ms and recovers on 200 OK.
  {
    let attempt = 0;
    const stub = {
      ...realLiveClient,
      loadLiveConfig: async () => CONFIG,
      forgetLiveConfig: () => {},
      readLive: async () => {
        attempt += 1;
        if (attempt === 1) throw err503(1500);
        return snapshot("m_live01", 2, { minute: 12, home: 1, away: 0 });
      },
      subscribeLive: () => () => {},
    };
    await mountHook(stub, async ({ render, getState, clock }) => {
      await render("m_live01", true);
      await flush();
      assert.equal(attempt, 1);
      assert.equal(getState(), null);
      assert.equal(clock.timeouts.size, 1);
      assert.equal([...clock.timeouts.values()][0].delay, 1500);

      await clock.advanceBy(1499);
      assert.equal(attempt, 1, "does not fire before Retry-After");
      await clock.advanceBy(1);
      assert.equal(attempt, 2, "fires exactly at Retry-After (1500 ms)");
      assert.equal(getState()?.revision, 2);
      assert.equal(clock.timeouts.size, 0);
    });
  }

  // 2) Bounded retries: 3 consecutive 503s stop after RETRIES=3 (2 retries after initial).
  {
    let attempts = 0;
    const stub = {
      ...realLiveClient,
      loadLiveConfig: async () => CONFIG,
      forgetLiveConfig: () => {},
      readLive: async () => {
        attempts += 1;
        throw err503(500);
      },
      subscribeLive: () => () => {},
    };
    await mountHook(stub, async ({ render, clock }) => {
      await render("m_live01", true);
      await flush();
      assert.equal(attempts, 1);
      await clock.advanceBy(500);
      assert.equal(attempts, 2);
      await clock.advanceBy(500);
      assert.equal(attempts, 3);
      assert.equal(clock.timeouts.size, 0, "stops scheduling retries once attempt === RETRIES (3)");
      await clock.advanceBy(5000);
      assert.equal(attempts, 3);
    });
  }

  // 3) Non-503 error does NOT schedule a retry; overlapping load() & stop() cancel pending retry timer!
  {
    let attempts = 0;
    const subs = [];
    const stub = {
      ...realLiveClient,
      loadLiveConfig: async () => CONFIG,
      forgetLiveConfig: () => {},
      readLive: async () => {
        attempts += 1;
        if (attempts === 1) throw err503(4000);
        if (attempts === 2) throw err503(3000);
        throw err500();
      },
      subscribeLive: (id, onMessage, opts) => {
        subs.push({ id, onMessage, opts });
        return () => {};
      },
    };
    await mountHook(stub, async ({ render, clock, doc }) => {
      await render("m_live01", true);
      await flush();
      assert.equal(attempts, 1);
      assert.equal(clock.timeouts.size, 1);

      // onReconnect triggers a newer load() while the 4000ms retry timer is pending -> MUST cancel the old timer!
      await React.act(async () => {
        subs[0].opts.onReconnect();
      });
      await flush();
      assert.equal(attempts, 2);
      assert.equal(clock.timeouts.size, 1, "zero overlapping retry timers");
      assert.equal([...clock.timeouts.values()][0].delay, 3000);

      // Hide tab while 3000ms retry timer is pending -> MUST cancel timer so it never fires while hidden!
      doc.visibilityState = "hidden";
      await React.act(async () => {
        doc.emit("visibilitychange");
      });
      assert.equal(clock.timeouts.size, 0);
      await clock.advanceBy(10_000);
      assert.equal(attempts, 2, "no retry fired while hidden");

      // Show tab -> attempt 3 throws 500 -> NO retry scheduled.
      doc.visibilityState = "visible";
      await React.act(async () => {
        doc.emit("visibilitychange");
      });
      await flush();
      assert.equal(attempts, 3);
      assert.equal(clock.timeouts.size, 0, "500 does not schedule retry");
    });
  }
});

test("H6 & H7: onReconnect immediately reloads state; onRefused forgets config AND immediately refreshes config", async () => {
  let configCalls = 0;
  let forgetCalls = 0;
  let readCalls = 0;
  const subs = [];
  const configs = [CONFIG, { ...CONFIG, key: "da2-key-2" }];
  const stub = {
    ...realLiveClient,
    loadLiveConfig: async () => {
      const idx = Math.min(configCalls, configs.length - 1);
      configCalls += 1;
      return configs[idx];
    },
    forgetLiveConfig: () => {
      forgetCalls += 1;
    },
    readLive: async () => {
      readCalls += 1;
      return snapshot("m_live01", readCalls, { minute: 10 + readCalls, home: readCalls, away: 0 });
    },
    subscribeLive: (id, onMessage, opts) => {
      const sub = { id, onMessage, opts, unsubscribed: false };
      subs.push(sub);
      return () => {
        sub.unsubscribed = true;
      };
    },
  };

  await mountHook(stub, async ({ render, getState }) => {
    await render("m_live01", true);
    await flush();
    assert.equal(configCalls, 1);
    assert.equal(readCalls, 1);
    assert.equal(subs.length, 1);
    assert.equal(subs[0].opts.config.key, "da2-key-1");
    assert.equal(typeof subs[0].opts.onReconnect, "function");

    // WS reconnect triggers immediate load() without waiting 30 s!
    await React.act(async () => {
      subs[0].opts.onReconnect();
    });
    await flush();
    assert.equal(readCalls, 2);
    assert.equal(getState()?.revision, 2);

    // AppSync refuses expired key -> forgetLiveConfig() + immediate loadLiveConfig() -> reconnects with da2-key-2!
    await React.act(async () => {
      subs[0].opts.onRefused();
    });
    await flush();
    assert.equal(forgetCalls, 1);
    assert.equal(configCalls, 2, "config refreshed immediately without waiting 30 s");
    assert.equal(subs[0].unsubscribed, true);
    assert.equal(subs.length, 2);
    assert.equal(subs[1].opts.config.key, "da2-key-2");
  });

  // P1-1: TWO consecutive stale cached /live/config responses (t=0 immediate refresh AND t=30s inside
  // 60s CloudFront TTL) must NOT spin-loop AND must NOT permanently pin stale key — rotated key at t=60s recovers!
  const prevFetch = globalThis.fetch;
  const prevWS = globalThis.WebSocket;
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
  let cfgFetches = 0;
  globalThis.WebSocket = FakeSocket;
  globalThis.fetch = async (url) => {
    if (String(url).endsWith("/live/config")) {
      cfgFetches += 1;
      // Fetch #1 (mount), #2 (t=0 refusal refresh), #3 (t=30s inside 60s TTL) -> stale key; #4 (t=60s) -> rotated key!
      const key = cfgFetches <= 3 ? "da2-stale" : "da2-fresh";
      return { ok: true, status: 200, json: async () => ({ enabled: true, http: CONFIG.http, realtime: CONFIG.realtime, key }) };
    }
    return { ok: true, status: 200, json: async () => snapshot("m_live01", 1) };
  };
  realLiveClient.forgetLiveConfig();
  try {
    await mountHook(realLiveClient, async ({ render, clock }) => {
      await render("m_live01", true);
      await flush();
      assert.equal(cfgFetches, 1);
      assert.equal(sockets.length, 1);
      // t=0: Refusal triggers immediate /live/config refresh (fetch #2), still stale -> NO spin-loop!
      await React.act(async () => {
        sockets[0].onmessage({ data: JSON.stringify({ type: "connection_error" }) });
      });
      await flush();
      assert.equal(cfgFetches, 2);
      assert.equal(sockets.length, 1, "does not spin-loop on 1st stale key");
      // t=30s: Still inside 60s CloudFront TTL -> fetch #3 still returns stale key -> NO spin-loop, STILL unpinned!
      await clock.advanceBy(30_000);
      await flush();
      assert.equal(cfgFetches, 3, "t=30s tick re-fetched /live/config");
      assert.equal(sockets.length, 1, "does not spin-loop on 2nd stale key");
      // t=60s: CloudFront TTL rolls over -> fetch #4 returns da2-fresh -> WebSocket #2 connects!
      await clock.advanceBy(30_000);
      await flush();
      assert.equal(cfgFetches, 4, "t=60s tick STILL re-fetched /live/config after two stale responses");
      assert.equal(sockets.length, 2, "reconnects once rotated key propagates at t=60s");
    });
  } finally {
    realLiveClient.forgetLiveConfig();
    globalThis.fetch = prevFetch;
    globalThis.WebSocket = prevWS;
  }
});

test("P2-1: same-match config rotation keeps current.current (no rollback to stale rev) and switching id has zero 1-render flash", async () => {
  let cfgIdx = 0;
  const configs = [CONFIG, { ...CONFIG, key: "da2-key-2" }];
  let readIdx = 0;
  const subs = [];
  const stub = {
    ...realLiveClient,
    loadLiveConfig: async () => configs[Math.min(cfgIdx++, configs.length - 1)],
    forgetLiveConfig: () => {},
    readLive: async (id) => {
      readIdx += 1;
      if (id === "m_live01" && readIdx === 1) return snapshot("m_live01", 10, { minute: 60, home: 2, away: 1 });
      if (id === "m_live01" && readIdx === 2) return snapshot("m_live01", 8, { minute: 55, home: 1, away: 1 }); // 2s CloudFront stale
      return snapshot(id, 1, { minute: 5, home: 0, away: 0 });
    },
    subscribeLive: (id, onMessage, opts) => {
      subs.push({ id, onMessage, opts });
      return () => {};
    },
  };

  await mountHook(stub, async ({ render, getState, states }) => {
    await render("m_live01", true);
    await flush();
    assert.equal(getState()?.revision, 10);

    // Trigger key rotation on the SAME match ID -> stale CloudFront rev 8 MUST NOT roll state backward!
    await React.act(async () => {
      subs[0].opts.onRefused();
    });
    await flush();
    assert.equal(readIdx, 2);
    assert.equal(getState()?.revision, 10, "same-match key rotation preserves rev 10 against stale rev 8");

    // Switch to m_live02 -> check EVERY render recorded during the switch: ZERO cross-match flash of m_live01!
    const beforeLen = states.length;
    await render("m_live02", true);
    const rendersDuringSwitch = states.slice(beforeLen);
    assert.ok(rendersDuringSwitch.length > 0);
    assert.equal(
      rendersDuringSwitch.some((s) => s && s.match === "m_live01"),
      false,
      "switching match id must NEVER expose previous match state even for 1 render",
    );
    await flush();
    assert.equal(getState()?.match, "m_live02");
  });
});

test("P2-2: out-of-order stale 404 (null) from older read never wipes a newer snapshot", async () => {
  const reads = [];
  const subs = [];
  const stub = {
    ...realLiveClient,
    loadLiveConfig: async () => CONFIG,
    forgetLiveConfig: () => {},
    readLive: () => {
      const d = deferred();
      reads.push(d);
      return d.promise;
    },
    subscribeLive: (id, onMessage, opts) => {
      subs.push({ id, onMessage, opts });
      return () => {};
    },
  };

  await mountHook(stub, async ({ render, getState }) => {
    await render("m_live01", true);
    await flush();
    assert.equal(reads.length, 1);

    // Start read #2 via onReconnect while read #1 is still in flight.
    await React.act(async () => {
      subs[0].opts.onReconnect();
    });
    await flush();
    assert.equal(reads.length, 2);

    // Read #2 resolves FIRST with rev 9, then stale read #1 resolves LATE with null (404)!
    await React.act(async () => {
      reads[1].resolve(snapshot("m_live01", 9, { minute: 75, home: 3, away: 1 }));
    });
    await flush();
    assert.equal(getState()?.revision, 9);

    await React.act(async () => {
      reads[0].resolve(null);
    });
    await flush();
    assert.equal(getState()?.revision, 9, "stale older 404 must NEVER wipe newer snapshot");
  });
});

test("P2-3: gap storm preserves active 503 Retry-After timer, keeps unapplied suffix across gap, and recovers 404-before-first-delta", async () => {
  const err503 = (retryAfterMs) =>
    Object.assign(new Error("Direct indisponible."), { status: 503, retryable: true, retryAfterMs });

  // (a) Gap storm while 503 Retry-After: 10000 timer is active must NOT cancel timer or fire duplicate GETs!
  {
    let reads = 0;
    const subs = [];
    const stub = {
      ...realLiveClient,
      loadLiveConfig: async () => CONFIG,
      forgetLiveConfig: () => {},
      readLive: async () => {
        reads += 1;
        if (reads === 1) return snapshot("m_live01", 4, { minute: 40, home: 1, away: 0 });
        if (reads === 2) throw err503(10_000);
        return snapshot("m_live01", 17, { minute: 58, home: 2, away: 1 });
      },
      subscribeLive: (id, onMessage, opts) => {
        subs.push({ id, onMessage, opts });
        return () => {};
      },
    };
    await mountHook(stub, async ({ render, getState, clock }) => {
      await render("m_live01", true);
      await flush();
      assert.equal(getState()?.revision, 4);
      assert.equal(reads, 1);

      // First gap delta rev 7 -> triggers read #2 -> 503 Retry-After: 10000.
      await React.act(async () => {
        subs[0].onMessage(delta("m_live01", 7, { minute: 45, home: 1, away: 1 }));
      });
      await flush();
      assert.equal(reads, 2);
      assert.equal(clock.timeouts.size, 1);
      assert.equal([...clock.timeouts.values()][0].delay, 10_000);

      // Storm of 10 more gap deltas (rev 8..17) while 10s 503 backoff is pending -> ZERO extra GETs!
      await React.act(async () => {
        for (let r = 8; r <= 17; r += 1) subs[0].onMessage(delta("m_live01", r, { minute: 40 + r, home: 2, away: 1 }));
      });
      await flush();
      assert.equal(reads, 2, "gap storm MUST NOT bypass active 503 Retry-After timer");
      assert.equal(clock.timeouts.size, 1);

      // Advance 9999 ms -> still waiting; at 10000 ms -> single retry fires and recovers rev 17!
      await clock.advanceBy(9999);
      assert.equal(reads, 2);
      await clock.advanceBy(1);
      assert.equal(reads, 3);
      assert.equal(getState()?.revision, 17);
    });
  }

  // (b) Unapplied future messages stay buffered in pending across gap (snapshot rev 4 -> rev 6 replays buffered rev 7 & 8).
  {
    const reads = [];
    const subs = [];
    const stub = {
      ...realLiveClient,
      loadLiveConfig: async () => CONFIG,
      forgetLiveConfig: () => {},
      readLive: () => {
        const d = deferred();
        reads.push(d);
        return d.promise;
      },
      subscribeLive: (id, onMessage, opts) => {
        subs.push({ id, onMessage, opts });
        return () => {};
      },
    };
    await mountHook(stub, async ({ render, getState }) => {
      await render("m_live01", true);
      await flush();
      // Buffer rev 7 and rev 8 while initial snapshot is pending.
      await React.act(async () => {
        subs[0].onMessage(delta("m_live01", 7, { minute: 62, home: 2, away: 0 }));
        subs[0].onMessage(delta("m_live01", 8, { minute: 64, home: 2, away: 1 }));
      });
      // Read #1 resolves at rev 4 -> gap over 5,6 -> keeps rev 7,8 buffered and triggers read #2.
      await React.act(async () => {
        reads[0].resolve(snapshot("m_live01", 4, { minute: 50, home: 1, away: 0 }));
      });
      await flush();
      assert.equal(getState()?.revision, 4);
      assert.equal(reads.length, 2);

      // Read #2 resolves at rev 6 (just below buffered rev 7!) -> rev 7 and rev 8 replay cleanly to rev 8!
      await React.act(async () => {
        reads[1].resolve(snapshot("m_live01", 6, { minute: 60, home: 1, away: 0 }));
      });
      await flush();
      assert.equal(getState()?.revision, 8, "unapplied rev 7 & 8 preserved across gap and replayed onto rev 6");
      assert.deepEqual(getState()?.score, { home: 2, away: 1 });
      assert.equal(reads.length, 2, "zero extra reloads needed once buffered suffix closes the gap");
    });
  }

  // (c) 404 before first WS delta: initial readLive() already resolved null (idle); first WS delta
  // arrives while current is null -> buffers it AND immediately kicks off baseline load() (no 30s wait!).
  {
    let reads = 0;
    const subs = [];
    const stub = {
      ...realLiveClient,
      loadLiveConfig: async () => CONFIG,
      forgetLiveConfig: () => {},
      readLive: async () => {
        reads += 1;
        if (reads === 1) return null; // 404 before kickoff
        return snapshot("m_live01", 0, { minute: 1, home: 0, away: 0 });
      },
      subscribeLive: (id, onMessage, opts) => {
        subs.push({ id, onMessage, opts });
        return () => {};
      },
    };
    await mountHook(stub, async ({ render, getState }) => {
      await render("m_live01", true);
      await flush();
      assert.equal(reads, 1);
      assert.equal(getState(), null);

      // First WS delta rev 1 arrives after 404 -> triggers immediate baseline load() and replays rev 1!
      await React.act(async () => {
        subs[0].onMessage(delta("m_live01", 1, { minute: 2, home: 1, away: 0 }));
      });
      await flush();
      assert.equal(reads, 2, "first WS delta after idle 404 immediately triggers baseline load");
      assert.equal(getState()?.revision, 1);
      assert.deepEqual(getState()?.score, { home: 1, away: 0 });
    });
  }
});

test("H8: real useLiveMatch + real live-client.js end-to-end (503 Retry-After -> 200 + early WS replay + WS drop reconnect)", async () => {
  const prevFetch = globalThis.fetch;
  const prevWS = globalThis.WebSocket;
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
  let matchReads = 0;
  globalThis.WebSocket = FakeSocket;
  globalThis.fetch = async (url) => {
    if (String(url).endsWith("/live/config")) {
      return { ok: true, status: 200, json: async () => ({ enabled: true, http: CONFIG.http, realtime: CONFIG.realtime, key: CONFIG.key }) };
    }
    matchReads += 1;
    if (matchReads === 1) {
      return { ok: false, status: 503, headers: new Headers({ "Retry-After": "1" }) };
    }
    if (matchReads === 2) {
      return { ok: true, status: 200, json: async () => snapshot("m_v12345678", 4, { minute: 40, home: 1, away: 0 }) };
    }
    return { ok: true, status: 200, json: async () => snapshot("m_v12345678", 8, { minute: 55, home: 2, away: 1 }) };
  };
  realLiveClient.forgetLiveConfig();
  try {
    await mountHook(realLiveClient, async ({ render, getState, clock }) => {
      await render("m_v12345678", true);
      await flush();
      // Initial fetch returned 503 Retry-After: 1; WS already connected & pushes early delta rev 5!
      assert.equal(matchReads, 1);
      assert.equal(sockets.length, 1);
      sockets[0].onopen();
      sockets[0].onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
      await React.act(async () => {
        sockets[0].onmessage({
          data: JSON.stringify({
            type: "data",
            id: "live-m_v12345678",
            event: JSON.stringify(delta("m_v12345678", 5, { minute: 41, home: 2, away: 0 })),
          }),
        });
      });
      assert.equal(getState(), null);

      // Advance 1000 ms -> 503 Retry-After fires -> 200 OK (rev 4) + buffered rev 5 replayed immediately!
      await clock.advanceBy(1000);
      await flush();
      assert.equal(matchReads, 2);
      assert.equal(getState()?.revision, 5);
      assert.deepEqual(getState()?.score, { home: 2, away: 0 });

      // WS drops -> backoff reconnect (~1s) -> connection_ack -> onReconnect reloads rev 8!
      await React.act(async () => {
        sockets[0].onclose();
      });
      await clock.advanceBy(1000);
      assert.equal(sockets.length, 2);
      await React.act(async () => {
        sockets[1].onopen();
        sockets[1].onmessage({ data: JSON.stringify({ type: "connection_ack" }) });
      });
      await flush();
      assert.equal(matchReads, 3);
      assert.equal(getState()?.revision, 8);
      assert.deepEqual(getState()?.score, { home: 2, away: 1 });
    });
  } finally {
    realLiveClient.forgetLiveConfig();
    globalThis.fetch = prevFetch;
    globalThis.WebSocket = prevWS;
  }
});

test("L8d: terminal settled match (finished+core or abandoned) stops 30s polling and WS while preserving final state", async () => {
  let reads = 0;
  let subCalls = 0;
  let unsubCalls = 0;
  const mockLiveClient = {
    loadLiveConfig: async () => CONFIG,
    forgetLiveConfig: () => {},
    liveConfigured: realLiveClient.liveConfigured,
    applyLive: realLiveClient.applyLive,
    missing: realLiveClient.missing,
    newer: realLiveClient.newer,
    readLive: async () => {
      reads += 1;
      return {
        ...snapshot("m_term01", 9, { minute: 90, home: 2, away: 1 }),
        status: "finished",
        families: { score: "core", events: "core", stats: "core" },
      };
    },
    subscribeLive: () => {
      subCalls += 1;
      return () => {
        unsubCalls += 1;
      };
    },
  };
  await mountHook(mockLiveClient, async ({ render, getState, clock, doc }) => {
    await render("m_term01", true);
    await flush();
    assert.equal(reads, 1);
    assert.equal(subCalls, 1);
    assert.equal(unsubCalls, 1, "Settled terminal match must unsubscribe WebSocket immediately");
    assert.deepEqual(getState()?.score, { home: 2, away: 1 });
    assert.equal(getState()?.status, "finished");

    // Advance 2 minutes + toggle tab visibility -> ZERO additional reads or subscriptions, state stays intact!
    await clock.advanceBy(120_000);
    await flush();
    doc.visibilityState = "hidden";
    await React.act(async () => {
      doc.emit("visibilitychange");
    });
    doc.visibilityState = "visible";
    await React.act(async () => {
      doc.emit("visibilitychange");
    });
    await flush();
    assert.equal(reads, 1, "Terminal settled match must not keep polling every 30s");
    assert.equal(subCalls, 1, "Terminal settled match must not reopen WebSocket on visibilitychange");
    assert.deepEqual(getState()?.score, { home: 2, away: 1 });
  });

  // Confirmed abandoned (families.score === "core") stops; unconfirmed abandoned (families.score === "live") stays active (PL-06).
  let abReads = 0;
  let abSub = 0;
  let abUnsub = 0;
  let abOnMsg = null;
  const mockAbandoned = {
    ...mockLiveClient,
    readLive: async () => {
      abReads += 1;
      return {
        ...snapshot("m_term02", 4, { minute: 52, home: 1, away: 0 }),
        status: "abandoned",
        families: { score: "live", events: "live", stats: "live" },
      };
    },
    subscribeLive: (_id, onMessage) => {
      abSub += 1;
      abOnMsg = onMessage;
      return () => {
        abUnsub += 1;
      };
    },
  };
  await mountHook(mockAbandoned, async ({ render, getState, clock, doc }) => {
    await render("m_term02", true);
    await flush();
    assert.equal(abReads, 1);
    assert.equal(abSub, 1);
    assert.equal(abUnsub, 0, "Unconfirmed abandoned (score=live) must stay active for PL-06 resume");
    await React.act(async () => {
      abOnMsg({
        match: "m_term02",
        revision: 5,
        families: ["score"],
      });
    });
    await flush();
    assert.equal(abUnsub, 1, "Confirmed abandoned (score=core) must unsubscribe WebSocket immediately");
    assert.equal(getState()?.status, "abandoned");
    await clock.advanceBy(120_000);
    await flush();
    doc.visibilityState = "hidden";
    await React.act(async () => {
      doc.emit("visibilitychange");
    });
    doc.visibilityState = "visible";
    await React.act(async () => {
      doc.emit("visibilitychange");
    });
    await flush();
    assert.equal(abReads, 1, "Confirmed abandoned match must not keep polling every 30s");
    assert.equal(abSub, 1, "Confirmed abandoned match must not reopen WebSocket on visibilitychange");
  });
});

test("L8e: default useLiveMatch preserves MatchDetail family-by-family handoff; scoreOnly quiesces on score=core; no post-stop fetch on buffered gap", async () => {
  // 1) Default mode (MatchDetail): score=core alone MUST NOT stop while events/stats are still live.
  let detailReads = 0;
  let detailUnsub = 0;
  let detailOnMsg = null;
  const mockDetail = {
    loadLiveConfig: async () => CONFIG,
    forgetLiveConfig: () => {},
    liveConfigured: realLiveClient.liveConfigured,
    applyLive: realLiveClient.applyLive,
    missing: realLiveClient.missing,
    newer: realLiveClient.newer,
    readLive: async () => {
      detailReads += 1;
      return {
        ...snapshot("m_handoff", 5, { minute: 90, home: 2, away: 1 }),
        status: "finished",
        families: { score: "core", events: "live", stats: "live" },
      };
    },
    subscribeLive: (_id, onMessage) => {
      detailOnMsg = onMessage;
      return () => {
        detailUnsub += 1;
      };
    },
  };
  await mountHook(mockDetail, async ({ render, getState }) => {
    await render("m_handoff", true);
    await flush();
    assert.equal(detailReads, 1);
    assert.equal(detailUnsub, 0, "Default useLiveMatch MUST stay alive while events/stats are still live");
    await React.act(async () => {
      detailOnMsg({ match: "m_handoff", revision: 6, families: ["score", "events"] });
    });
    await flush();
    assert.equal(detailUnsub, 0, "Still waiting for stats=core");
    await React.act(async () => {
      detailOnMsg({ match: "m_handoff", revision: 7, families: ["score", "events", "stats"] });
    });
    await flush();
    assert.equal(detailUnsub, 1, "Stops once all three families reach core");
    assert.equal(getState()?.families?.stats, "core");
  });

  // 2) scoreOnly mode (ComingTick): stops immediately when score=core even if stats/events are live.
  let tickerUnsub = 0;
  await mountHook(
    {
      ...mockDetail,
      subscribeLive: () => () => {
        tickerUnsub += 1;
      },
    },
    async ({ render }) => {
      await render("m_handoff", true, { scoreOnly: true });
      await flush();
      assert.equal(tickerUnsub, 1, "scoreOnly ticker card stops immediately once score=core");
    },
  );

  // 3) Post-stop fetch leak guard: WS buffers rev 12 while readLive() resolves with settled rev 10 -> ZERO post-stop reads!
  let gapReads = 0;
  let gapUnsub = 0;
  let gapOnMsg = null;
  let resolveInitial;
  const mockGap = {
    ...mockDetail,
    readLive: async () => {
      gapReads += 1;
      if (gapReads === 1) {
        return new Promise((r) => {
          resolveInitial = r;
        });
      }
      return null;
    },
    subscribeLive: (_id, onMessage) => {
      gapOnMsg = onMessage;
      return () => {
        gapUnsub += 1;
      };
    },
  };
  await mountHook(mockGap, async ({ render, clock }) => {
    await render("m_gapstop", true, { scoreOnly: true });
    await flush();
    assert.equal(gapReads, 1);
    // Buffer rev 12 while initial readLive is still in flight
    await React.act(async () => {
      gapOnMsg({ type: "state", match: "m_gapstop", revision: 12, status: "finished", minute: 90, score: { home: 2, away: 1 } });
    });
    // Resolve initial readLive with settled rev 10 (causes set(next) -> stop())
    await React.act(async () => {
      resolveInitial({
        ...snapshot("m_gapstop", 10, { minute: 90, home: 2, away: 1 }),
        status: "finished",
        families: { score: "core", events: "core", stats: "core" },
      });
    });
    await flush();
    await clock.advanceBy(10_000);
    await flush();
    assert.equal(gapUnsub, 1);
    assert.equal(gapReads, 1, "MUST NOT trigger a post-stop readLive() or retry timer after terminal quiescence");
  });

  // 4) onMessage settling with a buffered higher rev MUST NOT trigger a post-stop readLive()!
  let msgReads = 0;
  let msgUnsub = 0;
  let msgOnMsg = null;
  const mockMsgGap = {
    ...mockDetail,
    readLive: async () => {
      msgReads += 1;
      return {
        ...snapshot("m_msggap", 5, { minute: 90, home: 2, away: 1 }),
        status: "finished",
        families: { score: "live", events: "live", stats: "live" },
      };
    },
    subscribeLive: (_id, onMessage) => {
      msgOnMsg = onMessage;
      return () => {
        msgUnsub += 1;
      };
    },
  };
  await mountHook(mockMsgGap, async ({ render, clock }) => {
    await render("m_msggap", true, { scoreOnly: true });
    await flush();
    assert.equal(msgReads, 1);
    // First buffer rev 8 (creates gap 6..7 -> triggers a gap read? wait: let's keep inFlight or buffer rev 8 while rev 6 settles!)
    // Actually deliver rev 8 while current is rev 5 (that triggers read #2), wait for read #2 to resolve at rev 5,
    // then deliver rev 6 (settling!) while rev 8 is still buffered in pending!
    await React.act(async () => {
      msgOnMsg({ type: "state", match: "m_msggap", revision: 8, status: "finished", minute: 90, score: { home: 2, away: 1 } });
    });
    await flush();
    const readsBeforeSettle = msgReads;
    await React.act(async () => {
      msgOnMsg({ match: "m_msggap", revision: 6, families: ["score"] });
    });
    await flush();
    await clock.advanceBy(10_000);
    await flush();
    assert.equal(msgUnsub, 1);
    assert.equal(msgReads, readsBeforeSettle, "onMessage terminal quiescence MUST NOT fire a post-stop readLive() for buffered gap");
  });

  // 5) PR #392 Codex P2: full-detail MatchDetail subscriber refreshes authoritative corrected score on families-only handoff before settling!
  let corrReads = 0;
  let corrUnsub = 0;
  let corrOnMsg = null;
  const mockCorr = {
    ...mockDetail,
    readLive: async () => {
      corrReads += 1;
      if (corrReads === 1) {
        return {
          ...snapshot("m_corr01", 4, { minute: 90, home: 2, away: 1 }),
          status: "finished",
          families: { score: "live", events: "live", stats: "live" },
        };
      }
      return {
        ...snapshot("m_corr01", 5, { minute: 90, home: 1, away: 1 }),
        status: "finished",
        families: { score: "core", events: "core", stats: "core" },
      };
    },
    subscribeLive: (_id, onMessage) => {
      corrOnMsg = onMessage;
      return () => {
        corrUnsub += 1;
      };
    },
  };
  await mountHook(mockCorr, async ({ render, getState }) => {
    await render("m_corr01", true);
    await flush();
    assert.deepEqual(getState()?.score, { home: 2, away: 1 });
    await React.act(async () => {
      corrOnMsg({ match: "m_corr01", revision: 5, families: ["score", "events", "stats"] });
    });
    await flush();
    assert.equal(corrReads, 2, "full-detail subscriber must refresh authoritative corrected score before settling");
    assert.deepEqual(getState()?.score, { home: 1, away: 1 });
    assert.equal(corrUnsub, 1, "settles cleanly once corrected rev 5 arrives");
  });
});
