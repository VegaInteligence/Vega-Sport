/**
 * Live matches (doc "Live"): the full state from GET /live/matches/{id}
 * (the API's distribution, cached 2 s), then each revision as AppSync Events publishes it on
 * /live/match/{id}: one message per revision, applied in order, the full state read again
 * when one is missing. The browser never talks to the live provider: one feed per match,
 * on the server. The settings come from GET /live/config at run time (loadLiveConfig): while
 * no live provider is chosen it says so, and nothing here runs.
 */

const ORIGIN = process.env.NEXT_PUBLIC_API_ORIGIN || "";
// "Live off" is asked again after this long: a provider switched on reaches an open page.
const OFF_FOR_MS = 5 * 60 * 1000;

let cached = null,
  cachedAt = 0,
  pending = null,
  configGen = 0;
/** The live settings: { origin, enabled, http, realtime, key }, or null when they could not
 * be read. Settings that turn live on are kept for the visit (forgetLiveConfig drops them),
 * "live off" for OFF_FOR_MS, a failed read not at all: the next call asks again. */
export function loadLiveConfig({ origin = ORIGIN, fetcher = fetch, now = Date.now() } = {}) {
  if (cached && (liveConfigured(cached) || now - cachedAt < OFF_FOR_MS)) return Promise.resolve(cached);
  if (!pending) {
    const gen = configGen;
    const req = fetcher(`${origin}/live/config`, { headers: { Accept: "application/json" } })
      .then((response) => (response.ok ? response.json() : Promise.reject(new Error(String(response.status)))))
      .then((body) => {
        const settings = { origin, enabled: body?.enabled === true, http: body?.http || "", realtime: body?.realtime || "", key: body?.key || "" };
        if (gen === configGen) {
          cached = settings;
          cachedAt = now;
        }
        return settings;
      })
      .catch(() => null)
      .finally(() => {
        if (pending === req) pending = null;
      });
    pending = req;
  }
  return pending;
}
/** Forget the settings read: the next loadLiveConfig asks the API again (a refused key).
 * When `expected` is passed (from a refused subscriber), invalidation is deduplicated across
 * simultaneous cards sharing the same stale config so N cards trigger only 1 refresh request. */
export const forgetLiveConfig = (expected = null) => {
  if (expected != null) {
    if (!cached) return;
    if (
      cached.key !== expected.key ||
      cached.realtime !== expected.realtime ||
      cached.http !== expected.http ||
      cached.origin !== expected.origin
    ) {
      return;
    }
  }
  configGen += 1;
  cached = null;
  pending = null;
};
export const liveConfigured = (config) =>
  Boolean(config && config.enabled && config.http && config.realtime && config.key);

const MATCH = /^m_(?:[A-Za-z0-9]{6}|v\d{7,10})$/;
const AHEAD = 30 * 60 * 1000,
  SPAN = 4.5 * 60 * 60 * 1000;
const TERMINAL = ["finished", "postponed", "canceled", "abandoned", "awarded"];
const RETRY_DEFAULT_MS = 1000,
  RETRY_MIN_MS = 250,
  RETRY_MAX_MS = 10_000;
const RECONNECT_DELAYS_MS = [1000, 2000, 4000, 8000, 15_000];

/** How long after its kick-off a match not over by the feed is still taken as under way (the live window). */
export const LIVE_SPAN_MS = SPAN;

/** A match worth a live read: not over, kick-off within 30 minutes or under way (4.5 h). */
export function isLiveWindow(match, now = Date.now()) {
  if (!match || !MATCH.test(match.id || "")) return false;
  if (TERMINAL.includes(match.status)) return false;
  const kickoff = Date.parse(match.timeUtc || "");
  return Number.isFinite(kickoff) && now >= kickoff - AHEAD && now <= kickoff + SPAN;
}

const HTTP_DATE =
  /^(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), \d{2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{4} \d{2}:\d{2}:\d{2} GMT|(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), \d{2}-(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)-\d{2} \d{2}:\d{2}:\d{2} GMT|(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (?: \d|\d{2}) \d{2}:\d{2}:\d{2} \d{4})$/;
const clampRetry = (ms) => Math.min(RETRY_MAX_MS, Math.max(RETRY_MIN_MS, Math.round(ms)));
function parseRetryAfter(header, now) {
  if (typeof header !== "string") return RETRY_DEFAULT_MS;
  const raw = header.trim();
  if (!raw || /^[+-]/.test(raw)) return RETRY_DEFAULT_MS;
  if (/^\d+(?:\.\d+)?$/.test(raw)) return clampRetry(Number(raw) * 1000);
  if (!HTTP_DATE.test(raw)) return RETRY_DEFAULT_MS;
  const at = Date.parse(raw);
  return Number.isFinite(at) ? clampRetry(at - now) : RETRY_DEFAULT_MS;
}

/** The full live state, or null when the match has none (404). */
export async function readLive(id, { config, fetcher = fetch, signal, now } = {}) {
  if (!MATCH.test(id || "")) return null;
  const response = await fetcher(`${config?.origin ?? ORIGIN}/live/matches/${id}`, { signal, headers: { Accept: "application/json" } });
  if (response.status === 404) return null;
  if (response.status === 503) {
    const error = new Error("Direct indisponible.");
    const header = typeof response.headers?.get === "function" ? response.headers.get("retry-after") : null;
    error.status = 503;
    error.retryable = true;
    error.retryAfterMs = parseRetryAfter(header, now ?? Date.now());
    throw error;
  }
  if (!response.ok) {
    const error = new Error("Direct indisponible.");
    error.status = response.status;
    throw error;
  }
  return response.json();
}

const camel = (key) => key.replace(/_([a-z])/g, (_, c) => c.toUpperCase());
const FAMILIES = ["score", "events", "stats"];
const STATS = ["possession_pct", "total_shots", "shots_on_target", "corners", "fouls"];

const liveEvent = (e) => ({
  seq: e.seq, revision: e.revision, type: e.event_type, minute: e.minute ?? null, minuteAdded: e.minute_added ?? null,
  period: e.period ?? null, teamId: e.team_id ?? null, player: e.player_id ?? null, relatedPlayer: e.related_player_id ?? null,
  playerName: e.player_name ?? null, cancelled: Boolean(e.is_cancelled),
});
const liveStats = (s) => ({
  teamId: s.team_id, revision: s.revision,
  ...Object.fromEntries(STATS.filter((k) => s[k] != null).map((k) => [camel(k), s[k]])),
});

/** True when a broadcast skips a revision: the full state must be read again (doc "Écriture
 * réussie, diffusion ratée"). */
export function missing(state, message) {
  return Boolean(state && message && message.match === state.match && (message.revision ?? 0) > (state.revision ?? 0) + 1);
}

/** The next revision applied to the full state (what GET /live/matches/{id} returns). A
 * revision already applied, another match's or one after a gap leaves the state as it is.
 * A corrected event (goal cancelled by VAR) replaces the event of the same seq. */
export function applyLive(state, message) {
  if (!state || !message || message.match !== state.match) return state;
  if ((message.revision ?? 0) !== (state.revision ?? 0) + 1) return state;
  let next = { ...state, revision: message.revision };
  if (message.state) {
    const s = message.state;
    next = {
      ...next, status: s.status, minute: s.minute ?? null, minuteAdded: s.minute_added ?? null, period: s.period ?? null,
      score: { home: s.home_score ?? null, away: s.away_score ?? null }, finishedAt: s.finished_at ?? next.finishedAt ?? null,
    };
  }
  if (message.events?.length) {
    const bySeq = new Map((next.events || []).map((e) => [e.seq, e]));
    for (const e of message.events) bySeq.set(e.seq, liveEvent(e));
    next.events = [...bySeq.values()].sort((a, b) => a.seq - b.seq);
  }
  if (message.stats?.length) {
    const byTeam = new Map((next.stats || []).map((s) => [s.teamId, s]));
    for (const s of message.stats) byTeam.set(s.team_id, liveStats(s));
    next.stats = [...byTeam.values()];
  }
  if (message.families) {
    const core = new Set(message.families);
    next.families = Object.fromEntries(FAMILIES.map((f) => [f, core.has(f) ? "core" : "live"]));
  }
  next.provisional = next.status === "finished" && next.families?.score !== "core";
  return next;
}

/** A full read never replaces a newer state (CloudFront may serve one up to 2 s old). */
export const newer = (current, body) => !current || !body || (body.revision ?? 0) >= (current.revision ?? 0);

const base64url = (text) =>
  btoa(String.fromCharCode(...new TextEncoder().encode(text))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

const _WS_POOL = new WeakMap();

function _poolFor(WebSocketImpl) {
  let map = _WS_POOL.get(WebSocketImpl);
  if (!map) {
    map = new Map();
    _WS_POOL.set(WebSocketImpl, map);
  }
  return map;
}

function _createSharedConnection({
  pool,
  poolKey,
  config,
  WebSocketImpl,
  setTimer,
  clearTimer,
  random,
  onlineTarget,
}) {
  const authorization = { host: config.http, "x-api-key": config.key };
  const url = `wss://${config.realtime}/event/realtime`;
  const protocols = ["aws-appsync-event-ws", "header-" + base64url(JSON.stringify(authorization))];
  const subscribers = new Map();
  let subSeq = 0,
    currentSocket = null,
    acked = false,
    reconnectTimer = null,
    attempt = 0,
    hasConnectedOnce = false,
    hadFailure = false,
    closed = false,
    refused = false,
    onlineBound = false;

  const evict = () => {
    if (pool.get(poolKey) === conn) pool.delete(poolKey);
  };
  const clearReconnectTimer = () => {
    if (reconnectTimer !== null) {
      clearTimer(reconnectTimer);
      reconnectTimer = null;
    }
  };
  const detachOnline = () => {
    if (onlineBound && onlineTarget && typeof onlineTarget.removeEventListener === "function") {
      onlineTarget.removeEventListener("online", onOnline);
    }
    onlineBound = false;
  };
  const closeSocket = (sock, sendUnsubscribes = false) => {
    if (!sock) return;
    try {
      if (sendUnsubscribes && sock.readyState === 1) {
        for (const subId of subscribers.keys()) {
          sock.send(JSON.stringify({ type: "unsubscribe", id: subId }));
        }
      }
      sock.close();
    } catch {
      /* already closed */
    }
  };
  const jitteredDelay = (base) => {
    const r = Number(random());
    const unit = Number.isFinite(r) ? Math.min(1, Math.max(0, r)) : 0.5;
    return Math.round(base * (0.8 + 0.2 * unit));
  };
  const scheduleReconnect = () => {
    if (closed || refused || reconnectTimer !== null) return;
    const base = RECONNECT_DELAYS_MS[Math.min(attempt, RECONNECT_DELAYS_MS.length - 1)];
    attempt += 1;
    reconnectTimer = setTimer(() => {
      reconnectTimer = null;
      if (!closed && !refused && subscribers.size > 0) connect();
    }, jitteredDelay(base));
  };
  const drop = (sock) => {
    if (closed || refused || sock !== currentSocket) return;
    hadFailure = true;
    acked = false;
    currentSocket = null;
    closeSocket(sock, false);
    scheduleReconnect();
  };
  const sendSub = (sock, sub) => {
    sock.send(JSON.stringify({ type: "subscribe", id: sub.subId, channel: sub.channel, authorization }));
  };
  const connect = () => {
    if (closed || refused || subscribers.size === 0) return;
    let sock;
    try {
      sock = new WebSocketImpl(url, protocols);
    } catch {
      hadFailure = true;
      scheduleReconnect();
      return;
    }
    currentSocket = sock;
    acked = false;
    sock.onopen = () => {
      if (closed || refused || sock !== currentSocket) return;
      try {
        sock.send(JSON.stringify({ type: "connection_init" }));
      } catch {
        drop(sock);
      }
    };
    sock.onmessage = (message) => {
      if (closed || refused || sock !== currentSocket) return;
      let data;
      try {
        data = JSON.parse(message.data);
      } catch {
        return;
      }
      if (data.type === "connection_ack") {
        if (acked) return;
        acked = true;
        attempt = 0;
        const activeSubs = [...subscribers.values()];
        try {
          for (const sub of activeSubs) {
            if (!sub.closed) sendSub(sock, sub);
          }
        } catch {
          drop(sock);
          return;
        }
        const shouldNotify = hasConnectedOnce || hadFailure;
        hasConnectedOnce = true;
        hadFailure = false;
        if (shouldNotify) {
          for (const sub of activeSubs) {
            if (!sub.closed) sub.onReconnect();
          }
        }
      } else if (["connection_error", "subscribe_error", "error"].includes(data.type)) {
        refused = true;
        acked = false;
        evict();
        clearReconnectTimer();
        detachOnline();
        currentSocket = null;
        closeSocket(sock, false);
        const activeSubs = [...subscribers.values()];
        subscribers.clear();
        for (const sub of activeSubs) {
          if (!sub.closed) {
            sub.closed = true;
            sub.onRefused();
          }
        }
      } else if (data.type === "data") {
        const sub = subscribers.get(data.id);
        if (!sub || sub.closed) return;
        try {
          sub.onChange(JSON.parse(data.event));
        } catch {
          /* a change that is not JSON is ignored; the next full read repairs the state */
        }
      }
    };
    sock.onerror = () => drop(sock);
    sock.onclose = () => drop(sock);
  };
  function onOnline() {
    if (closed || refused || subscribers.size === 0) return;
    clearReconnectTimer();
    const prev = currentSocket;
    acked = false;
    currentSocket = null;
    closeSocket(prev, false);
    attempt = 0;
    connect();
  }

  const conn = {
    add(id, onChange, { onRefused, onReconnect }) {
      const baseId = `live-${id}`;
      let subId = baseId;
      while (subscribers.has(subId)) {
        subSeq += 1;
        subId = `${baseId}-${subSeq}`;
      }
      // AppSync channel segments take letters, digits and dashes only: m_2fkSwK -> m-2fkSwK.
      const channel = `/live/match/${id.replace(/_/g, "-")}`;
      const sub = { subId, channel, onChange, onRefused, onReconnect, closed: false };
      subscribers.set(subId, sub);
      if (!onlineBound && onlineTarget && typeof onlineTarget.addEventListener === "function") {
        onlineTarget.addEventListener("online", onOnline);
        onlineBound = true;
      }
      if (!currentSocket && reconnectTimer === null) {
        connect();
      } else if (currentSocket && acked && currentSocket.readyState !== 2 && currentSocket.readyState !== 3) {
        try {
          sendSub(currentSocket, sub);
        } catch {
          drop(currentSocket);
        }
      }
      return () => {
        if (sub.closed) return;
        sub.closed = true;
        if (!subscribers.delete(subId)) return;
        if (subscribers.size > 0) {
          if (currentSocket && acked && currentSocket.readyState === 1) {
            try {
              currentSocket.send(JSON.stringify({ type: "unsubscribe", id: subId }));
            } catch {
              /* socket already closing */
            }
          }
          return;
        }
        closed = true;
        const wasAcked = acked;
        acked = false;
        evict();
        clearReconnectTimer();
        detachOnline();
        const sock = currentSocket;
        currentSocket = null;
        if (sock) {
          try {
            if (wasAcked && sock.readyState === 1) sock.send(JSON.stringify({ type: "unsubscribe", id: subId }));
            sock.close();
          } catch {
            /* already closed */
          }
        }
      };
    },
  };
  return conn;
}

/** Subscribe to /live/match/{id} (AppSync Events WebSocket); returns the unsubscribe.
 * Multiplexes concurrent match subscriptions for the same AppSync config over ONE shared
 * WebSocket connection (L8), reconnecting with jittered exponential backoff (1s -> 2s -> 4s
 * -> 8s -> 15s, reset on connection_ack) on socket error/close and browser `online` events,
 * calling `onReconnect` when a reconnected socket (or one recovering from initial drop/offline)
 * receives `connection_ack`. Never reconnects after explicit unsubscribe or AppSync refusal. */
export function subscribeLive(
  id,
  onChange,
  {
    config,
    WebSocketImpl = globalThis.WebSocket,
    onRefused = () => {},
    onReconnect = () => {},
    setTimer = setTimeout,
    clearTimer = clearTimeout,
    random = Math.random,
    onlineTarget = globalThis.window,
  } = {},
) {
  if (!WebSocketImpl || !MATCH.test(id || "") || !liveConfigured(config)) return () => {};
  const pool = _poolFor(WebSocketImpl);
  const poolKey = `${config.realtime}\0${config.http}\0${config.key}`;
  let conn = pool.get(poolKey);
  if (!conn) {
    conn = _createSharedConnection({
      pool,
      poolKey,
      config,
      WebSocketImpl,
      setTimer,
      clearTimer,
      random,
      onlineTarget,
    });
    pool.set(poolKey, conn);
  }
  return conn.add(id, onChange, { onRefused, onReconnect });
}
