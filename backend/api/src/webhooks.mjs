/**
 * Signed PitchAPI webhook receiver (outside VPC, zero RDS access).
 *
 * Verifies X-PitchAPI-Signature (HMAC-SHA256 over `<t>.<rawBody>` with 5-minute replay
 * window and constant-time comparison), deduplicates deliveries atomically on `event.id`
 * in DynamoDB (`vega-v2-live-webhooks`), and stores only minimal wake-up routing fields
 * (`event_id`, `event_type`, `match_key`, timestamps) — never raw provider responses.
 */
import { createHmac, timingSafeEqual } from "node:crypto";

export const MAX_BODY_BYTES = 512 * 1024;
export const REPLAY_WINDOW_SECONDS = 300;
export const WEBHOOK_TTL_SECONDS = 7 * 86400;
export const ACCEPTED_PATHS = new Set(["/", "/hooks/events"]);
const MATCH_KEY_RE = /^m_[A-Za-z0-9]{6}$/;
const HEX_SHA256_RE = /^[0-9a-f]{64}$/i;
const TIMESTAMP_RE = /^\d{1,12}$/;

const SUPPORTED_EVENTS = new Set(["match.finished", "match.lineups", "match.status"]);

function jsonResponse(statusCode, body, extraHeaders = {}) {
  return {
    statusCode,
    headers: {
      "cache-control": "no-store",
      "content-type": "application/json; charset=utf-8",
      ...extraHeaders,
    },
    body: JSON.stringify(body),
  };
}

function headerValue(headers, name) {
  if (!headers || typeof headers !== "object") return null;
  const lower = name.toLowerCase();
  for (const [k, v] of Object.entries(headers)) {
    if (k.toLowerCase() === lower && typeof v === "string") return v;
  }
  return null;
}

/** Parse comma/newline-separated signing secrets (supports zero-downtime secret rotation). */
export function parseSecrets(raw) {
  if (Array.isArray(raw)) return raw.map((s) => String(s || "").trim()).filter(Boolean);
  if (typeof raw !== "string") return [];
  return raw
    .split(/[\s,]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

/** Parse `t=<unix>,v1=<hex>` from X-PitchAPI-Signature; returns null if malformed. */
export function parseSignatureHeader(header) {
  if (typeof header !== "string" || !header.trim()) return null;
  let ts = null;
  let v1 = null;
  for (const part of header.split(",")) {
    const eq = part.indexOf("=");
    if (eq <= 0) continue;
    const key = part.slice(0, eq).trim();
    const val = part.slice(eq + 1).trim();
    if (key === "t" && TIMESTAMP_RE.test(val)) ts = Number(val);
    else if (key === "v1" && HEX_SHA256_RE.test(val)) v1 = val.toLowerCase();
  }
  if (ts === null || !Number.isSafeInteger(ts) || v1 === null) return null;
  return { ts, v1 };
}

/** Verify X-PitchAPI-Signature against any active secret with constant-time comparison. */
export function verifySignature(secrets, header, rawBody, { nowSec = Math.floor(Date.now() / 1000), toleranceSec = REPLAY_WINDOW_SECONDS } = {}) {
  const list = parseSecrets(secrets);
  if (!list.length) return { ok: false, reason: "no_secret" };
  const parsed = parseSignatureHeader(header);
  if (!parsed) return { ok: false, reason: "malformed_signature" };
  if (Math.abs(nowSec - parsed.ts) > toleranceSec) return { ok: false, reason: "timestamp_out_of_window" };
  const bodyBuf = Buffer.isBuffer(rawBody) ? rawBody : Buffer.from(String(rawBody ?? ""), "utf8");
  const payload = Buffer.concat([Buffer.from(`${parsed.ts}.`, "utf8"), bodyBuf]);
  const gotBuf = Buffer.from(parsed.v1, "utf8");
  for (const secret of list) {
    const expected = createHmac("sha256", secret).update(payload).digest("hex");
    const expectedBuf = Buffer.from(expected, "utf8");
    if (expectedBuf.length === gotBuf.length && timingSafeEqual(expectedBuf, gotBuf)) {
      return { ok: true, ts: parsed.ts };
    }
  }
  return { ok: false, reason: "invalid_signature" };
}

/** Extract the PitchAPI match key (`m_xxxxxx`) from a verified webhook envelope. */
export function extractMatchKey(eventType, data) {
  if (!data || typeof data !== "object") return null;
  const candidate = eventType === "match.lineups" ? (data.match_id ?? data.id) : data.id;
  return typeof candidate === "string" && MATCH_KEY_RE.test(candidate) ? candidate : null;
}

/**
 * Create a Lambda Function URL (HTTP API v2.0) webhook handler.
 * `deps`:
 *   - `getSecrets({ forceRefresh })`: async () => string[] | string
 *   - `enqueue(item)`: async (item) => "queued" | "duplicate"
 *   - `now`: () => epoch ms (optional)
 *   - `log`: (obj) => void (optional)
 */
export function createWebhookHandler({ getSecrets, enqueue, now = Date.now, log = (obj) => console.info(JSON.stringify(obj)) }) {
  return async function handleWebhook(event) {
    const method = event?.requestContext?.http?.method;
    const path = event?.rawPath;
    if (event?.version !== "2.0" || typeof method !== "string" || typeof path !== "string") {
      return jsonResponse(400, { error: "invalid_request" });
    }
    if (!ACCEPTED_PATHS.has(path)) {
      return jsonResponse(404, { error: "not_found" });
    }
    if (method !== "POST") {
      return jsonResponse(405, { error: "method_not_allowed" }, { allow: "POST" });
    }

    const rawText = typeof event.body === "string" ? event.body : "";
    if (Buffer.byteLength(rawText, "utf8") > MAX_BODY_BYTES * 2) {
      return jsonResponse(413, { error: "payload_too_large" });
    }
    const rawBody = Buffer.from(rawText, event.isBase64Encoded ? "base64" : "utf8");
    if (rawBody.length > MAX_BODY_BYTES) {
      return jsonResponse(413, { error: "payload_too_large" });
    }

    const sigHeader = headerValue(event.headers, "x-pitchapi-signature");
    const nowMs = now();
    const nowSec = Math.floor(nowMs / 1000);

    let secrets;
    try {
      secrets = parseSecrets(await getSecrets({ forceRefresh: false }));
    } catch (error) {
      log({ event: "webhook_secret_error", code: error?.name || "Error" });
      return jsonResponse(503, { error: "secret_unavailable" });
    }
    if (!secrets.length) {
      return jsonResponse(503, { error: "not_configured" });
    }

    let check = verifySignature(secrets, sigHeader, rawBody, { nowSec });
    if (!check.ok && check.reason === "invalid_signature") {
      try {
        const refreshed = parseSecrets(await getSecrets({ forceRefresh: true }));
        if (refreshed.length) {
          check = verifySignature(refreshed, sigHeader, rawBody, { nowSec });
        }
      } catch (error) {
        log({ event: "webhook_secret_refresh_error", code: error?.name || "Error" });
      }
    }
    if (!check.ok) {
      log({ event: "webhook_rejected", reason: check.reason });
      return jsonResponse(401, { error: check.reason });
    }

    let body;
    try {
      body = JSON.parse(rawBody.toString("utf8"));
    } catch {
      return jsonResponse(400, { error: "invalid_json" });
    }
    if (!body || typeof body !== "object" || Array.isArray(body)) {
      return jsonResponse(400, { error: "invalid_payload" });
    }

    const eventId = typeof body.id === "string" ? body.id.trim() : "";
    const eventType = typeof body.type === "string" ? body.type.trim() : "";
    if (!eventId || eventId.length > 128 || !eventType || eventType.length > 64) {
      return jsonResponse(400, { error: "missing_event_fields" });
    }

    if (!SUPPORTED_EVENTS.has(eventType)) {
      log({ event: "webhook_ignored", id: eventId, type: eventType });
      return jsonResponse(200, { ok: true, ignored: true });
    }

    const matchKey = extractMatchKey(eventType, body.data);
    if (!matchKey) {
      log({ event: "webhook_invalid_match", id: eventId, type: eventType });
      return jsonResponse(400, { error: "invalid_match_id" });
    }

    const item = {
      eventId,
      eventType,
      matchKey,
      createdAt: typeof body.created_at === "string" ? body.created_at.slice(0, 40) : null,
      receivedAt: Math.floor(nowMs),
      expiresAt: nowSec + WEBHOOK_TTL_SECONDS,
    };

    try {
      const outcome = await enqueue(item);
      log({ event: "webhook_ingest", id: eventId, type: eventType, match: matchKey, outcome });
      return jsonResponse(200, outcome === "duplicate" ? { ok: true, duplicate: true } : { ok: true, queued: true });
    } catch (error) {
      log({ event: "webhook_enqueue_error", id: eventId, type: eventType, match: matchKey, code: error?.name || "Error" });
      return jsonResponse(500, { error: "enqueue_failed" });
    }
  };
}
