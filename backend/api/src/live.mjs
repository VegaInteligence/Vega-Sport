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
const STATS = ["possession_pct", "total_shots", "shots_on_target", "corners", "fouls"];
const ATTEMPTS = 4;
const MAX_ALIAS_HOPS = 3;
const camel = (key) => key.replace(/_([a-z])/g, (_, c) => c.toUpperCase());

class LiveSnapshotRacingError extends ApiError {
  constructor() {
    super(503, "Données indisponibles.", "DATA_UNAVAILABLE");
  }
}

export function liveBody(state, events, stats) {
  const core = new Set(state.core_families || []);
  return {
    match: state.match,
    revision: state.revision ?? 0,
    status: state.status,
    provisional: state.status === "finished" && !core.has("score"),
    minute: state.minute ?? null,
    minuteAdded: state.minute_added ?? null,
    period: state.period ?? null,
    score: { home: state.home_score ?? null, away: state.away_score ?? null },
    kickoffAt: state.kickoff_at,
    homeTeam: state.home_team ?? null,
    awayTeam: state.away_team ?? null,
    finishedAt: state.finished_at ?? null,
    updatedAt: state.updated_at ?? null,
    families: Object.fromEntries(FAMILIES.map((f) => [f, core.has(f) ? "core" : "live"])),
    events: events.map((e) => ({
      seq: e.seq, revision: e.revision, type: e.event_type, minute: e.minute ?? null, minuteAdded: e.minute_added ?? null,
      period: e.period ?? null, teamId: e.team_id ?? null, player: e.player_id ?? null, relatedPlayer: e.related_player_id ?? null,
      playerName: e.player_name ?? null, cancelled: Boolean(e.is_cancelled),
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
    if (!state || !live(state)) return null;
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
        if (!confirm || !live(confirm)) return null;
        if (
          confirm.staging !== true &&
          !confirm.replaced_by &&
          (confirm.generation ?? 0) === stateGen &&
          (confirm.revision ?? 0) === revision
        ) {
          return {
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

/** read: { state(id), events(id), stats(id) } over the live tables; clock in ms; config the
 * live settings (liveConfig). */
export function createLiveHandler(read, { clock = () => Date.now(), config = {}, retryDelayMs = 20 } = {}) {
  return async (req) => {
    try {
      const url = new URL(req.url);
      const settings = url.pathname === "/live/config";
      const found = url.pathname.match(MATCH);
      if (!found && !settings) reject(404, "Ressource introuvable.");
      if (!["GET", "HEAD"].includes(req.method)) reject(405, "Méthode non autorisée.");
      if (url.search) reject(400, "Paramètre invalide.");
      if (settings) return send(req, liveConfig(config), 200, { ttl: 60 });
      if (!isExposed(config)) reject(404, "Pas de direct pour ce match.", undefined, { ttl: 30 });
      const snap = await snapshot(read, found[1], clock() / 1000, { retryDelayMs });
      if (!snap) reject(404, "Pas de direct pour ce match.", undefined, { ttl: 30 });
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
