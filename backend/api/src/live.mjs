/**
 * GET /live/matches/{id} — the full live state of a match (doc "Live", état complet):
 * cached 2 s by CloudFront, the revisions in between arriving by AppSync Events on
 * /live/match/{id}. It reads the live tables only (DynamoDB, infra/aws/live.yaml),
 * never the database, so it runs in its own function outside the private network.
 *
 * Read at one revision, never assembled from pieces of two: the ingestor writes a
 * revision's events and statistics together with its state in one atomic transaction.
 * We check `item.revision > state.revision` BEFORE filtering by `expires_at > now`, so
 * soft-removed items (`expires_at = 0` at `revision = R+1`) are never misread as absent
 * at `revision = R`. If concurrent writes race all 4 attempts (or the match is staging),
 * we fail closed with HTTP 503 (`Cache-Control: no-store`, `Retry-After: 1`) so
 * CloudFront never caches a torn revision.
 *
 * `families` says, for score, events and stats, whether the site reads it from the live
 * feed or already from core (core wins). A finished feed is a provisional result until
 * core has the score. Expired data is never served, even before DynamoDB deletes it.
 */
import { ApiError, errorResponse, reject, send } from "./http.mjs";

const MATCH = /^\/live\/matches\/(m_(?:[A-Za-z0-9]{6}|v\d{7,10}))$/;
const MATCH_ID = /^m_(?:[A-Za-z0-9]{6}|v\d{7,10})$/;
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
const ATTEMPTS = 4;
const MAX_ALIAS_HOPS = 3;
const DETAIL_TOUCH_INTERVAL_MS = 30_000;
const DETAIL_TOUCH_TIMEOUT_MS = 250;
const MAX_TOUCH_ENTRIES = 2000;
const camel = (key) => key.replace(/_([a-z])/g, (_, c) => c.toUpperCase());
const PLACEHOLDER_PLAYER_RE =
  /^(?:t\.?b\.?[dca]\.?|to\s+be\s+(?:decided|confirmed|announced)|unknown(?:\s+player)?|(?:player|scorer)\s+t\.?b\.?[dca]\.?|inconnu|joueur\s+inconnu|n\/a|none|null|[-–—?.\s]+)$/i;
const cleanPlayerName = (value) => {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return !trimmed || PLACEHOLDER_PLAYER_RE.test(trimmed) ? null : trimmed;
};

class LiveSnapshotRacingError extends ApiError {
  constructor() {
    super(503, "Données indisponibles.", "DATA_UNAVAILABLE");
  }
}

function redCount(value) {
  return Number.isInteger(value) && value >= 0 ? value : null;
}

function penaltiesOf(state, events = null) {
  const ph = redCount(state.home_penalty_score);
  const pa = redCount(state.away_penalty_score);
  if (ph !== null && pa !== null) return { home: ph, away: pa };
  if (Array.isArray(events) && (state.home_team || state.away_team)) {
    let seen = false;
    let home = 0;
    let away = 0;
    for (const e of events) {
      if (e.period !== "penalties" || e.is_cancelled) continue;
      if (e.event_type !== "penalty_goal" && e.event_type !== "missed_penalty") continue;
      seen = true;
      if (e.event_type === "penalty_goal") {
        if (state.home_team && e.team_id === state.home_team) home += 1;
        else if (state.away_team && e.team_id === state.away_team) away += 1;
        else return null; // Astra #8: never report a fabricated 0-0 when a scored kick cannot be attributed.
      }
    }
    if (seen) return { home, away };
  }
  return null;
}

function redsOf(state, events = null) {
  const sh = redCount(state.home_red_cards);
  const sa = redCount(state.away_red_cards);
  if (sh !== null || sa !== null) {
    return { home: sh ?? 0, away: sa ?? 0 };
  }
  if (Array.isArray(events) && (state.home_team || state.away_team)) {
    let home = 0;
    let away = 0;
    for (const e of events) {
      if (e.event_type !== "red_card" || e.is_cancelled || e.period === "penalties") continue;
      if (state.home_team && e.team_id === state.home_team) home += 1;
      else if (state.away_team && e.team_id === state.away_team) away += 1;
    }
    return { home, away };
  }
  return { home: 0, away: 0 };
}

export function liveBody(state, events, stats) {
  const core = new Set(state.core_families || []);
  return {
    match: state.match,
    revision: state.revision ?? 0,
    generation: state.generation ?? 0,
    status: state.status,
    suspended: Boolean(state.suspended),
    statusReason: state.status === "abandoned" ? (state.status_reason ?? null) : null,
    provisional: state.status === "finished" && !core.has("score"),
    minute: state.minute ?? null,
    minuteAdded: state.minute_added ?? null,
    period: state.period ?? null,
    score: { home: state.home_score ?? null, away: state.away_score ?? null },
    penalties: penaltiesOf(state, events),
    reds: redsOf(state, events),
    kickoffAt: state.kickoff_at,
    homeTeam: state.home_team ?? null,
    awayTeam: state.away_team ?? null,
    finishedAt: state.finished_at ?? null,
    updatedAt: state.updated_at ?? null,
    freshAt: state.last_fresh_at ?? state.updated_at ?? null,
    families: Object.fromEntries(FAMILIES.map((f) => [f, core.has(f) ? "core" : "live"])),
    events: events.map((e) => ({
      seq: e.seq, revision: e.revision, type: e.event_type, minute: e.minute ?? null, minuteAdded: e.minute_added ?? null,
      period: e.period ?? null, teamId: e.team_id ?? null, player: e.player_id ?? null, relatedPlayer: e.related_player_id ?? null,
      playerName: cleanPlayerName(e.player_name), relatedPlayerName: cleanPlayerName(e.related_player_name), cancelled: Boolean(e.is_cancelled),
    })),
    stats: stats.map((s) => ({
      teamId: s.team_id, revision: s.revision,
      ...Object.fromEntries(STATS.filter((k) => s[k] != null).map((k) => [camel(k), s[k]])),
    })),
    expiresAt: new Date(state.expires_at * 1000).toISOString(),
  };
}

const pause = (ms) => (ms > 0 ? new Promise((resolve) => setTimeout(resolve, ms)) : Promise.resolve());

/** One consistent snapshot: every event and statistic at or below the state's revision in one generation.
 * Follows unexpired `replaced_by` rotation aliases (up to 3 hops, cycle-guarded) and preserves caller `id` (Astra P2-08). */
export async function snapshot(read, id, now, { retryDelayMs = 20 } = {}) {
  const live = (item) => item.expires_at > now;
  for (let attempt = 1; attempt <= ATTEMPTS; attempt++) {
    let targetId = id;
    let state = await read.state(targetId);
    const visited = new Set([targetId]);
    let hops = 0;
    while (state && live(state) && typeof state.replaced_by === "string" && state.replaced_by) {
      // Claude R4 P2-5: validate alias target against match-ID syntax so meta keys (e.g. quota#account) are never read!
      if (!MATCH_ID.test(state.replaced_by)) return null;
      if (hops >= MAX_ALIAS_HOPS || visited.has(state.replaced_by)) return null;
      visited.add(state.replaced_by);
      targetId = state.replaced_by;
      hops += 1;
      state = await read.state(targetId);
    }
    if (!state || !live(state) || state.key_retired === true || state.out_of_scope === true) return null;
    if (state.staging === true) {
      if (attempt === ATTEMPTS) throw new LiveSnapshotRacingError();
      await pause(retryDelayMs);
      continue;
    }
    const revision = state.revision ?? 0;
    const stateGen = state.generation ?? 0;
    const [rawEvents, rawStats] = await Promise.all([read.events(targetId), read.stats(targetId)]);
    // Astra P1-02: any child carrying a NEWER generation signals an active generation switch or staged write.
    const newerGen = [...rawEvents, ...rawStats].some((item) => (item.generation ?? 0) > stateGen);
    if (!newerGen) {
      const sameGen = (item) => (item.generation ?? 0) === stateGen;
      // Exclude prior-generation children (re-tracked expired matches) before comparing revisions,
      // while checking newer revisions BEFORE filtering removed/expired tombstones within the current generation.
      const events = rawEvents.filter(sameGen);
      const stats = rawStats.filter(sameGen);
      const newerRev = [...events, ...stats].some((item) => (item.revision ?? 0) > revision);
      if (!newerRev) {
        // Re-read parent consistently AFTER reading children so a concurrent generation switch,
        // revision bump, or staging transition cannot serve stale parent + empty/mixed children.
        const confirm = await read.state(targetId);
        if (!confirm || !live(confirm) || confirm.key_retired === true || confirm.out_of_scope === true) return null;
        if (
          confirm.staging !== true &&
          !confirm.replaced_by &&
          (confirm.generation ?? 0) === stateGen &&
          (confirm.revision ?? 0) === revision
        ) {
          return {
            targetId,
            state: targetId === id ? confirm : { ...confirm, match: id },
            events: events.filter((item) => item.removed !== true && live(item)).sort((a, b) => a.seq - b.seq),
            stats: stats.filter((item) => item.removed !== true && live(item)),
          };
        }
      }
    }
    if (attempt === ATTEMPTS) throw new LiveSnapshotRacingError();
    await pause(retryDelayMs);
  }
  throw new LiveSnapshotRacingError();
}

/**
 * GET /live/config — what a browser needs to follow a match live, or { enabled: false }
 * while no live provider is chosen or Stage 1A Shadow Mode (`exposure !== "public"`) is active.
 * The provider is never named: no answer of the API names a source.
 */
export function liveConfig({ provider = "", http = "", realtime = "", key = "", exposure = "off" } = {}) {
  if (exposure !== "public") return { enabled: false };
  return provider && http && realtime && key ? { enabled: true, http, realtime, key } : { enabled: false };
}

function isExposed(config = {}) {
  return config.exposure === "public" && Boolean(config.provider);
}

/** Compact public score state for GET /live/scores (PL-71; zero provider fields). */
export function scoreItem(state, matchId = state.match) {
  const core = new Set(state.core_families || []);
  return {
    match: matchId,
    revision: state.revision ?? 0,
    generation: state.generation ?? 0,
    status: state.status,
    suspended: Boolean(state.suspended),
    statusReason: state.status === "abandoned" ? (state.status_reason ?? null) : null,
    provisional: state.status === "finished" && !core.has("score"),
    minute: state.minute ?? null,
    minuteAdded: state.minute_added ?? null,
    period: state.period ?? null,
    score: { home: state.home_score ?? null, away: state.away_score ?? null },
    penalties: penaltiesOf(state),
    reds: redsOf(state),
    kickoffAt: state.kickoff_at ?? null,
    finishedAt: state.finished_at ?? null,
    updatedAt: state.updated_at ?? null,
    freshAt: state.last_fresh_at ?? state.updated_at ?? null,
    families: Object.fromEntries(FAMILIES.map((f) => [f, core.has(f) ? "core" : "live"])),
    expiresAt: new Date(state.expires_at * 1000).toISOString(),
  };
}

/** Batch active live scores from StateTable only (PL-71): excludes meta/staging/retired/out-of-scope/expired rows, resolves replaced_by aliases. */
export async function liveScores(read, nowSec) {
  const raw = typeof read.states === "function" ? await read.states() : [];
  const byId = new Map();
  for (const item of raw || []) {
    if (!item || typeof item.match !== "string" || !MATCH_ID.test(item.match)) continue;
    if (!(item.expires_at > nowSec)) continue;
    byId.set(item.match, item);
  }
  const matches = {};
  for (const [id, initial] of byId) {
    let target = initial;
    const visited = new Set([id]);
    let hops = 0;
    while (target && typeof target.replaced_by === "string" && target.replaced_by) {
      if (!MATCH_ID.test(target.replaced_by) || hops >= MAX_ALIAS_HOPS || visited.has(target.replaced_by)) {
        target = null;
        break;
      }
      visited.add(target.replaced_by);
      target = byId.get(target.replaced_by) || null;
      hops += 1;
    }
    if (
      !target ||
      target.staging === true ||
      target.key_retired === true ||
      target.out_of_scope === true ||
      !(target.expires_at > nowSec)
    ) {
      continue;
    }
    matches[id] = scoreItem(target, id);
  }
  return { updatedAt: new Date(nowSec * 1000).toISOString(), matches };
}

/** read: { state(id), events(id), stats(id), states?(), touchDetailView?(id, nowSec, opts?) } over the live tables;
 * clock in ms; config the live settings (liveConfig). */
export function createLiveHandler(
  read,
  { clock = () => Date.now(), config = {}, retryDelayMs = 20, touchTimeoutMs = DETAIL_TOUCH_TIMEOUT_MS } = {},
) {
  const lastTouch = new Map();
  const maybeTouch = async (targetId, nowMs) => {
    if (typeof read.touchDetailView !== "function" || !targetId) return;
    const prev = lastTouch.get(targetId);
    if (prev != null && nowMs - prev < DETAIL_TOUCH_INTERVAL_MS) return;
    lastTouch.set(targetId, nowMs);
    if (lastTouch.size > MAX_TOUCH_ENTRIES) {
      const oldestKey = lastTouch.keys().next().value;
      if (oldestKey !== undefined) lastTouch.delete(oldestKey);
    }
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    let timer = null;
    try {
      const writePromise = Promise.resolve().then(() =>
        read.touchDetailView(targetId, Math.floor(nowMs / 1000), controller ? { signal: controller.signal } : undefined),
      );
      if (touchTimeoutMs > 0) {
        const timeoutPromise = new Promise((resolve) => {
          timer = setTimeout(() => {
            controller?.abort();
            resolve();
          }, touchTimeoutMs);
        });
        writePromise.catch(() => {});
        await Promise.race([writePromise, timeoutPromise]);
      } else {
        await writePromise;
      }
    } catch {
      /* viewer-demand telemetry must never break a live read */
    } finally {
      if (timer != null) clearTimeout(timer);
    }
  };
  return async (req) => {
    try {
      const url = new URL(req.url);
      const settings = url.pathname === "/live/config";
      const scores = url.pathname === "/live/scores";
      const found = url.pathname.match(MATCH);
      if (!found && !settings && !scores) reject(404, "Ressource introuvable.");
      if (!["GET", "HEAD"].includes(req.method)) reject(405, "Méthode non autorisée.");
      if (url.search) reject(400, "Paramètre invalide.");
      if (settings) return send(req, liveConfig(config), 200, { ttl: 60 });
      if (!isExposed(config)) reject(404, "Pas de direct pour ce match.", undefined, { ttl: 30 });
      const nowMs = clock();
      if (scores) return send(req, await liveScores(read, nowMs / 1000), 200, { ttl: 2 });
      const snap = await snapshot(read, found[1], nowMs / 1000, { retryDelayMs });
      if (!snap) reject(404, "Pas de direct pour ce match.", undefined, { ttl: 30 });
      if (req.method === "GET") await maybeTouch(snap.targetId || found[1], nowMs);
      return send(req, liveBody(snap.state, snap.events, snap.stats), 200, { ttl: 2 });
    } catch (error) {
      if (error instanceof LiveSnapshotRacingError) {
        return send(
          req,
          { ok: false, available: false, error: { code: "DATA_UNAVAILABLE", message: "Données indisponibles.", retry: true } },
          503,
          { headers: { "Retry-After": "1" } },
        );
      }
      return errorResponse(req, error);
    }
  };
}
