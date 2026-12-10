/**
 * Live matches (doc "Live"): the full state from GET /live/matches/{id}
 * (the API's distribution, cached 2 s), then each revision as AppSync Events publishes it on
 * /live/match/{id}: one message per revision, applied in order, the full state read again
 * when one is missing. The browser never talks to the live provider: one feed per match,
 * on the server. The settings come from GET /live/config at run time (loadLiveConfig): while
 * no live provider is chosen it says so, and nothing here runs.
 */

const ORIGIN = process.env.NEXT_PUBLIC_API_ORIGIN || "";
// "Live off" is asked again after 30 s (absorbed by CloudFront's 60 s /live/config cache):
// an open page recovers promptly once a deploy maintenance window re-enables live (GH #399, LP-09).
const OFF_FOR_MS = 30 * 1000;

const LIVE_TIMEOUT_MS = 15_000;
let cached = null,
  cachedAt = 0,
  pending = null,
  configGen = 0;
/** The live settings: { origin, enabled, http, realtime, key }, or null when they could not
 * be read. Settings that turn live on are kept for the visit (forgetLiveConfig drops them),
 * "live off" for OFF_FOR_MS, a failed read not at all: the next call asks again. */
export function loadLiveConfig({ origin = ORIGIN, fetcher = fetch, now = Date.now(), timeoutMs = LIVE_TIMEOUT_MS } = {}) {
  if (cached && (liveConfigured(cached) || now - cachedAt < OFF_FOR_MS)) return Promise.resolve(cached);
  if (!pending) {
    const gen = configGen;
    const ac = typeof AbortController === "function" && timeoutMs > 0 ? new AbortController() : null;
    const timer = ac ? setTimeout(() => ac.abort(), timeoutMs) : null;
    const req = fetcher(`${origin}/live/config`, {
      signal: ac?.signal,
      headers: { Accept: "application/json" },
    })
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
        if (timer != null) clearTimeout(timer);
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
/** Synchronously read already-verified active live config (for instant frame-0 live hydration on SPA navigation). */
export const peekLiveConfig = () => (cached && liveConfigured(cached) ? cached : null);

const MATCH = /^m_(?:[A-Za-z0-9]{6}|v\d{7,10})$/;
const AHEAD = 30 * 60 * 1000,
  SPAN = 4.5 * 60 * 60 * 1000,
  PROVISIONAL_SPAN = 72 * 60 * 60 * 1000;
const TERMINAL = ["finished", "postponed", "canceled", "abandoned", "awarded"];
const RETRY_DEFAULT_MS = 1000,
  RETRY_MIN_MS = 250,
  RETRY_MAX_MS = 10_000;
const RECONNECT_DELAYS_MS = [1000, 2000, 4000, 8000, 15_000];

/** How long after its kick-off a match not over by the feed is still taken as under way (the live window). */
export const LIVE_SPAN_MS = SPAN;
/** Maximum DynamoDB retention for an unhanded-over provisional result (matches handoff.py KEEP_AT_MOST = 72 h). */
export const PROVISIONAL_SPAN_MS = PROVISIONAL_SPAN;

/** A match worth a live read: not over, kick-off within 30 minutes or under way (4.5 h). */
export function isLiveWindow(match, now = Date.now()) {
  if (!match || !MATCH.test(match.id || "")) return false;
  if (TERMINAL.includes(match.status)) return false;
  const kickoff = Date.parse(match.timeUtc || "");
  return Number.isFinite(kickoff) && now >= kickoff - AHEAD && now <= kickoff + SPAN;
}

/** Past the active 4.5 h live window while core is still non-terminal: allows one-shot provisional read on MatchDetail (GH #404). */
export function isProvisionalFallbackWindow(match, now = Date.now()) {
  if (!match || !MATCH.test(match.id || "")) return false;
  if (TERMINAL.includes(match.status)) return false;
  const kickoff = Date.parse(match.timeUtc || "");
  return Number.isFinite(kickoff) && now > kickoff + SPAN && now <= kickoff + PROVISIONAL_SPAN;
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

const MATCH_CACHE_MAX = 32;
const WARM_PEEK_MS = 60_000;
const matchCache = new Map();

/** Compare two live snapshots by (generation, revision): > 0 if `a` is strictly newer than `b`,
 * < 0 if older, 0 if equal. Only compares generation when both carry a finite numeric generation. */
function compareOrder(a, b) {
  const ga = Number.isFinite(a?.generation) ? a.generation : null;
  const gb = Number.isFinite(b?.generation) ? b.generation : null;
  if (ga !== null && gb !== null && ga !== gb) return ga - gb;
  return (a?.revision ?? 0) - (b?.revision ?? 0);
}

/** Remember a full live match snapshot in the bounded in-memory cache without ever rewinding
 * to an older generation/revision (used by both HTTP reads and WebSocket-applied updates). */
export function rememberLiveMatch(doc, { origin = ORIGIN, now = Date.now() } = {}) {
  if (!doc || !doc.match || doc._scoreOnlySeed) return;
  const key = `${origin}|${doc.match}`;
  const existing = matchCache.get(key);
  if (existing && compareOrder(doc, existing.doc) < 0) return;
  matchCache.delete(key);
  matchCache.set(key, { doc, at: now });
  if (matchCache.size > MATCH_CACHE_MAX) {
    const oldest = matchCache.keys().next().value;
    if (oldest !== undefined) matchCache.delete(oldest);
  }
}

/** The full live state, or null when the match has none (404). */
export async function readLive(id, { config, fetcher = fetch, signal, now, timeoutMs = LIVE_TIMEOUT_MS } = {}) {
  if (!MATCH.test(id || "")) return null;
  const origin = config?.origin ?? ORIGIN;
  const ac = typeof AbortController === "function" && timeoutMs > 0 ? new AbortController() : null;
  const onParentAbort = () => ac?.abort(signal.reason);
  if (ac && signal) {
    if (signal.aborted) ac.abort(signal.reason);
    else signal.addEventListener("abort", onParentAbort, { once: true });
  }
  const timer = ac ? setTimeout(() => ac.abort(), timeoutMs) : null;
  try {
    const response = await fetcher(`${origin}/live/matches/${id}`, {
      signal: ac?.signal ?? signal,
      headers: { Accept: "application/json" },
    });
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
    const body = await response.json();
    rememberLiveMatch(body, { origin, now: now ?? Date.now() });
    return body;
  } finally {
    if (timer != null) clearTimeout(timer);
    if (ac && signal) signal.removeEventListener("abort", onParentAbort);
  }
}

const SCORES_TTL_MS = 2_000;
const SCORES_TIMEOUT_MS = 15_000;
let scoresCached = null,
  scoresCachedAt = 0,
  scoresCachedOrigin = null,
  scoresCachedSeq = 0,
  scoresPending = null,
  scoresPendingOrigin = null,
  scoresForcePending = null,
  scoresForceOrigin = null,
  scoresSeq = 0;

/** Clear the in-memory /live/scores and /live/matches warm caches (used by tests and explicit refreshes). */
export function clearLiveScoresCache() {
  scoresCached = null;
  scoresCachedAt = 0;
  scoresCachedOrigin = null;
  scoresCachedSeq = 0;
  scoresPending = null;
  scoresPendingOrigin = null;
  scoresForcePending = null;
  scoresForceOrigin = null;
  scoresSeq += 1;
  matchCache.clear();
}

/** Synchronously peek a warm score-only entry from the in-memory /live/scores cache (GH #399, LP-09). */
export function peekLiveScore(id, { origin = ORIGIN, now = Date.now(), maxAgeMs = WARM_PEEK_MS } = {}) {
  if (!id || !scoresCached || scoresCachedOrigin !== origin) return null;
  if (now - scoresCachedAt > maxAgeMs) return null;
  return scoresCached.matches?.[id] ?? null;
}

/** Synchronously peek warm score-only entries for a list of match IDs (for MatchNav / Calendar frame-0 render). */
export function peekLiveScores(ids, { origin = ORIGIN, now = Date.now(), maxAgeMs = WARM_PEEK_MS } = {}) {
  if (!Array.isArray(ids) || !ids.length || !scoresCached || scoresCachedOrigin !== origin) return {};
  if (now - scoresCachedAt > maxAgeMs) return {};
  const out = {};
  for (const id of ids) {
    const item = scoresCached.matches?.[id];
    if (item) out[id] = item;
  }
  return out;
}

/** Synchronously peek a warm live match state: compares full detail cache and /live/scores
 * by (generation, revision) and returns whichever is fresher (prefers full detail on tie). */
export function peekLiveMatch(id, { origin = ORIGIN, now = Date.now(), maxAgeMs = WARM_PEEK_MS } = {}) {
  if (!id) return null;
  const cachedMatch = matchCache.get(`${origin}|${id}`);
  const full = cachedMatch && now - cachedMatch.at <= maxAgeMs ? cachedMatch.doc : null;
  const score = peekLiveScore(id, { origin, now, maxAgeMs });
  if (full && score) {
    return compareOrder(score, full) > 0 ? { ...score, _scoreOnlySeed: true } : full;
  }
  if (full) return full;
  return score ? { ...score, _scoreOnlySeed: true } : null;
}

function _abortError(signal) {
  if (signal?.reason instanceof Error) return signal.reason;
  const err = new Error("The operation was aborted.");
  err.name = "AbortError";
  return err;
}

function _withAbort(promise, signal) {
  if (!signal) return promise;
  if (signal.aborted) return Promise.reject(_abortError(signal));
  return new Promise((resolve, reject) => {
    const onAbort = () => reject(_abortError(signal));
    signal.addEventListener("abort", onAbort, { once: true });
    promise.then(
      (value) => {
        signal.removeEventListener("abort", onAbort);
        resolve(value);
      },
      (error) => {
        signal.removeEventListener("abort", onAbort);
        reject(error);
      },
    );
  });
}

/** Batch compact live scores for all active matches (GET /live/scores, cached 2 s at CloudFront).
 * Deduplicates concurrent normal and force requests without coupling one caller's AbortSignal to
 * other callers (P2-11), fences cache writes with a monotonic sequence, and returns null on 404. */
export function readLiveScores({ config, fetcher = fetch, signal, now = Date.now(), force = false, timeoutMs = SCORES_TIMEOUT_MS } = {}) {
  const origin = config?.origin ?? ORIGIN;
  if (signal?.aborted) return Promise.reject(_abortError(signal));
  if (!force && scoresCached && scoresCachedOrigin === origin && now - scoresCachedAt < SCORES_TTL_MS) {
    return _withAbort(Promise.resolve(scoresCached), signal);
  }
  if (!force && scoresPending && scoresPendingOrigin === origin) {
    return _withAbort(scoresPending, signal);
  }
  if (force && scoresForcePending && scoresForceOrigin === origin) {
    return _withAbort(scoresForcePending, signal);
  }
  const seq = ++scoresSeq;
  const transportAc = typeof AbortController === "function" ? new AbortController() : null;
  let timeoutId = null;
  if (transportAc && timeoutMs > 0) {
    timeoutId = setTimeout(() => transportAc.abort(), timeoutMs);
  }
  const req = fetcher(`${origin}/live/scores`, {
    signal: transportAc?.signal,
    headers: { Accept: "application/json" },
  })
    .then((response) => {
      if (response.status === 404) return null;
      if (!response.ok) {
        const error = new Error("Direct indisponible.");
        error.status = response.status;
        throw error;
      }
      return response.json();
    })
    .then((body) => {
      if (body && typeof body === "object" && body.matches && typeof body.matches === "object") {
        if (seq >= scoresCachedSeq) {
          scoresCached = body;
          scoresCachedAt = now;
          scoresCachedOrigin = origin;
          scoresCachedSeq = seq;
        }
        return body;
      }
      return null;
    })
    .finally(() => {
      if (timeoutId != null) clearTimeout(timeoutId);
      if (scoresPending === req) {
        scoresPending = null;
        scoresPendingOrigin = null;
      }
      if (scoresForcePending === req) {
        scoresForcePending = null;
        scoresForceOrigin = null;
      }
    });
  scoresPending = req;
  scoresPendingOrigin = origin;
  if (force) {
    scoresForcePending = req;
    scoresForceOrigin = origin;
  }
  return _withAbort(req, signal);
}

const camel = (key) => key.replace(/_([a-z])/g, (_, c) => c.toUpperCase());
const FAMILIES = ["score", "events", "stats"];
const STATS = [
  "possession_pct",
  "xg",
  "total_shots",
  "shots_on_target",
  "shots_off_target",
  "blocked_shots",
  "shots_inside_box",
  "big_chances",
  "keeper_saves",
  "offsides",
  "passes",
  "accurate_passes",
  "corners",
  "fouls",
  "yellow_cards",
  "red_cards",
];

const PLACEHOLDER_PLAYER_RE =
  /^(?:t\.?b\.?[dca]\.?|to\s+be\s+(?:decided|confirmed|announced)|unknown(?:\s+player)?|(?:player|scorer)\s+t\.?b\.?[dca]\.?|inconnu|joueur\s+inconnu|n\/a|none|null|[-–—?.\s]+)$/i;
const cleanPlayerName = (value) => {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return !trimmed || PLACEHOLDER_PLAYER_RE.test(trimmed) ? null : trimmed;
};

const liveEvent = (e) => ({
  seq: e.seq, revision: e.revision, type: e.event_type, minute: e.minute ?? null, minuteAdded: e.minute_added ?? null,
  period: e.period ?? null, teamId: e.team_id ?? null, player: e.player_id ?? null, relatedPlayer: e.related_player_id ?? null,
  playerName: cleanPlayerName(e.player_name), relatedPlayerName: cleanPlayerName(e.related_player_name), cancelled: Boolean(e.is_cancelled),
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
    const ts = message.updated_at || new Date().toISOString();
    const reds =
      Number.isInteger(s.home_red_cards) || Number.isInteger(s.away_red_cards)
        ? {
            home: Number.isInteger(s.home_red_cards) && s.home_red_cards >= 0 ? s.home_red_cards : 0,
            away: Number.isInteger(s.away_red_cards) && s.away_red_cards >= 0 ? s.away_red_cards : 0,
          }
        : next.reds;
    const hasPenKeys = Object.hasOwn(s, "home_penalty_score") || Object.hasOwn(s, "away_penalty_score");
    const validPen = (v) => Number.isInteger(v) && v >= 0;
    const penalties = hasPenKeys
      ? validPen(s.home_penalty_score) && validPen(s.away_penalty_score)
        ? { home: s.home_penalty_score, away: s.away_penalty_score }
        : null
      : s.status === "scheduled"
        ? null
        : (next.penalties ?? null);
    const suspended = Object.hasOwn(s, "suspended")
      ? Boolean(s.suspended)
      : s.status === "finished" || s.status === "abandoned" || s.status === "scheduled"
        ? false
        : Boolean(next.suspended);
    const statusReason =
      s.status !== "abandoned"
        ? null
        : Object.hasOwn(s, "status_reason")
          ? (s.status_reason ?? null)
          : (next.statusReason ?? null);
    next = {
      ...next, status: s.status, suspended, statusReason,
      minute: s.minute ?? null, minuteAdded: s.minute_added ?? null, period: s.period ?? null,
      score: { home: s.home_score ?? null, away: s.away_score ?? null },
      penalties,
      ...(reds ? { reds } : {}),
      finishedAt: s.finished_at ?? next.finishedAt ?? null,
      updatedAt: ts, freshAt: message.fresh_at ?? ts,
    };
  } else if (message.fresh_at || message.updated_at) {
    next.freshAt = message.fresh_at ?? message.updated_at;
  }
  if (message.events?.length) {
    const bySeq = new Map((next.events || []).map((e) => [e.seq, e]));
    for (const e of message.events) bySeq.set(e.seq, liveEvent(e));
    next.events = [...bySeq.values()].sort((a, b) => a.seq - b.seq);
    if (
      !(message.state && (Number.isInteger(message.state.home_red_cards) || Number.isInteger(message.state.away_red_cards))) &&
      (next.homeTeam || next.awayTeam)
    ) {
      let home = 0;
      let away = 0;
      for (const e of next.events) {
        if (e.type !== "red_card" || e.cancelled || e.period === "penalties") continue;
        if (next.homeTeam && e.teamId === next.homeTeam) home += 1;
        else if (next.awayTeam && e.teamId === next.awayTeam) away += 1;
      }
      next.reds = { home, away };
    }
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

/** A full read never replaces a newer state (CloudFront may serve one up to 2 s old),
 * comparing generation first (retrack resets revision to 0 with a higher generation) then revision.
 * A full detail snapshot upgrades a score-only warm seed at the same or newer (generation, revision);
 * a score-only seed never overwrites a full detail snapshot (GH #399, LP-09). */
export const newer = (current, body) => {
  if (!current || !body) return true;
  if (!current._scoreOnlySeed && body._scoreOnlySeed) return false;
  return compareOrder(body, current) >= 0;
};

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
      } else if (data.type === "subscribe_error") {
        const errText = JSON.stringify(data.errors || data.error || "");
        const isAuthError = /Unauthorized|AccessDenied|NotAuthorized|ExpiredToken|InvalidApiKey/i.test(errText);
        // P2-12 / R2-P2-11: ignore late non-auth errors for unsubscribed IDs and isolate single-sub errors on shared sockets!
        if (!isAuthError && data.id) {
          const sub = subscribers.get(data.id);
          if (!sub) return;
          if (subscribers.size > 1) {
            subscribers.delete(data.id);
            sub.closed = true;
            return;
          }
        }
        refused = true;
        acked = false;
        evict();
        clearReconnectTimer();
        detachOnline();
        currentSocket = null;
        closeSocket(sock, false);
        const activeSubs = [...subscribers.values()];
        subscribers.clear();
        for (const s of activeSubs) {
          if (!s.closed) {
            s.closed = true;
            s.onRefused();
          }
        }
      } else if (["connection_error", "error"].includes(data.type)) {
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
