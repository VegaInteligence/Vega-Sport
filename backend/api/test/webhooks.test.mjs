import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import test from "node:test";

import {
  MAX_BODY_BYTES,
  REPLAY_WINDOW_SECONDS,
  WEBHOOK_TTL_SECONDS,
  createWebhookHandler,
  extractMatchKey,
  parseSecrets,
  parseSignatureHeader,
  verifySignature,
} from "../src/webhooks.mjs";

function sign(secret, ts, body) {
  const buf = Buffer.isBuffer(body) ? body : Buffer.from(body, "utf8");
  const sig = createHmac("sha256", secret)
    .update(Buffer.concat([Buffer.from(`${ts}.`, "utf8"), buf]))
    .digest("hex");
  return `t=${ts},v1=${sig}`;
}

function makeEvent({
  method = "POST",
  path = "/hooks/events",
  body = "",
  isBase64Encoded = false,
  headers = {},
  version = "2.0",
} = {}) {
  return {
    version,
    rawPath: path,
    headers,
    isBase64Encoded,
    body,
    requestContext: { http: { method, path } },
  };
}

test("parseSecrets splits arrays and comma/whitespace-separated lists", () => {
  assert.deepEqual(parseSecrets("whsec_a"), ["whsec_a"]);
  assert.deepEqual(parseSecrets("whsec_new, whsec_old\n"), ["whsec_new", "whsec_old"]);
  assert.deepEqual(parseSecrets(["  whsec_1 ", "", null, "whsec_2"]), ["whsec_1", "whsec_2"]);
  assert.deepEqual(parseSecrets(""), []);
  assert.deepEqual(parseSecrets(null), []);
});

test("parseSignatureHeader parses valid headers and rejects malformed values", () => {
  const hex = "a".repeat(64);
  assert.deepEqual(parseSignatureHeader(`t=1700000000,v1=${hex}`), { ts: 1700000000, v1: hex });
  assert.deepEqual(parseSignatureHeader(`t=1700000000, v1=${hex.toUpperCase()}`), { ts: 1700000000, v1: hex });
  assert.equal(parseSignatureHeader(""), null);
  assert.equal(parseSignatureHeader("t=abc,v1=" + hex), null);
  assert.equal(parseSignatureHeader("t=1700000000,v1=deadbeef"), null);
  assert.equal(parseSignatureHeader("v1=" + hex), null);
});

test("verifySignature enforces HMAC, replay window, and multi-secret rotation", () => {
  const nowSec = 1_765_000_000;
  const payload = JSON.stringify({ id: "evt_1", type: "match.finished", data: { id: "m_08LEIz" } });
  const header = sign("whsec_active", nowSec - 10, payload);

  assert.deepEqual(verifySignature("whsec_active", header, payload, { nowSec }), { ok: true, ts: nowSec - 10 });
  assert.deepEqual(verifySignature("whsec_new,whsec_active", header, Buffer.from(payload), { nowSec }), {
    ok: true,
    ts: nowSec - 10,
  });
  assert.equal(verifySignature("whsec_wrong", header, payload, { nowSec }).reason, "invalid_signature");
  assert.equal(verifySignature("", header, payload, { nowSec }).reason, "no_secret");
  assert.equal(
    verifySignature("whsec_active", sign("whsec_active", nowSec - REPLAY_WINDOW_SECONDS - 1, payload), payload, {
      nowSec,
    }).reason,
    "timestamp_out_of_window",
  );
  assert.equal(
    verifySignature("whsec_active", sign("whsec_active", nowSec + REPLAY_WINDOW_SECONDS + 1, payload), payload, {
      nowSec,
    }).reason,
    "timestamp_out_of_window",
  );
});

test("extractMatchKey handles match.finished, match.status, and match.lineups", () => {
  assert.equal(extractMatchKey("match.finished", { id: "m_08LEIz" }), "m_08LEIz");
  assert.equal(extractMatchKey("match.status", { id: "m_AbC123" }), "m_AbC123");
  assert.equal(extractMatchKey("match.lineups", { match_id: "m_08LEIz", id: "ignored" }), "m_08LEIz");
  assert.equal(extractMatchKey("match.lineups", { id: "m_08LEIz" }), "m_08LEIz");
  assert.equal(extractMatchKey("match.finished", { id: "m_short" }), null);
  assert.equal(extractMatchKey("match.finished", { id: "../bad" }), null);
  assert.equal(extractMatchKey("match.finished", null), null);
});

test("createWebhookHandler enforces HTTP contract, size cap, and secret configuration", async () => {
  const logs = [];
  const handler = createWebhookHandler({
    getSecrets: async () => ["whsec_1"],
    enqueue: async () => "queued",
    now: () => 1_765_000_000_000,
    log: (obj) => logs.push(obj),
  });

  assert.equal((await handler({ version: "1.0" })).statusCode, 400);
  assert.equal((await handler(makeEvent({ path: "/unknown" }))).statusCode, 404);

  const getResp = await handler(makeEvent({ method: "GET" }));
  assert.equal(getResp.statusCode, 405);
  assert.equal(getResp.headers.allow, "POST");

  const huge = await handler(makeEvent({ body: "x".repeat(MAX_BODY_BYTES + 1) }));
  assert.equal(huge.statusCode, 413);

  const unconfigured = createWebhookHandler({
    getSecrets: async () => [],
    enqueue: async () => "queued",
    log: () => {},
  });
  assert.equal((await unconfigured(makeEvent({ body: "{}" }))).statusCode, 503);

  const brokenSsm = createWebhookHandler({
    getSecrets: async () => {
      throw new Error("SSM down");
    },
    enqueue: async () => "queued",
    log: () => {},
  });
  assert.equal((await brokenSsm(makeEvent({ body: "{}" }))).statusCode, 503);
});

test("createWebhookHandler verifies signatures, supports secret rotation refresh, base64 bodies, and dedupe", async () => {
  const nowMs = 1_765_000_000_500;
  const nowSec = Math.floor(nowMs / 1000);
  const queued = [];
  const refreshCalls = [];
  let cachedSecret = "whsec_old";
  const latestSecret = "whsec_rotated";

  const handler = createWebhookHandler({
    getSecrets: async ({ forceRefresh }) => {
      refreshCalls.push(forceRefresh);
      if (forceRefresh) cachedSecret = latestSecret;
      return [cachedSecret];
    },
    enqueue: async (item) => {
      if (queued.some((q) => q.eventId === item.eventId)) return "duplicate";
      queued.push(item);
      return "queued";
    },
    now: () => nowMs,
    log: () => {},
  });

  // 1. Secret rotated on PitchAPI: initial cached secret fails, forced refresh succeeds.
  const finishedBody = JSON.stringify({
    id: "evt_001",
    type: "match.finished",
    created_at: "2026-12-07T12:00:00Z",
    data: { id: "m_08LEIz", home_score: 2, away_score: 1, raw_blob: "never_stored" },
  });
  const res1 = await handler(
    makeEvent({
      path: "/",
      body: finishedBody,
      headers: { "X-PitchAPI-Signature": sign(latestSecret, nowSec - 2, finishedBody) },
    }),
  );
  assert.equal(res1.statusCode, 200);
  assert.deepEqual(JSON.parse(res1.body), { ok: true, queued: true });
  assert.deepEqual(refreshCalls, [false, true]);
  assert.equal(queued.length, 1);
  assert.deepEqual(queued[0], {
    eventId: "evt_001",
    eventType: "match.finished",
    matchKey: "m_08LEIz",
    createdAt: "2026-12-07T12:00:00Z",
    receivedAt: nowMs,
    expiresAt: nowSec + WEBHOOK_TTL_SECONDS,
  });

  // 2. Duplicate delivery returns 200 duplicate without double queueing.
  const resDup = await handler(
    makeEvent({
      body: finishedBody,
      headers: { "x-pitchapi-signature": sign(latestSecret, nowSec - 1, finishedBody) },
    }),
  );
  assert.equal(resDup.statusCode, 200);
  assert.deepEqual(JSON.parse(resDup.body), { ok: true, duplicate: true });
  assert.equal(queued.length, 1);

  // 3. Base64-encoded match.lineups body is verified over decoded raw bytes.
  const lineupsBody = JSON.stringify({
    id: "evt_002",
    type: "match.lineups",
    created_at: "2026-12-07T12:05:00Z",
    data: { match_id: "m_9zK2Lp", confirmed: true },
  });
  const resBase64 = await handler(
    makeEvent({
      body: Buffer.from(lineupsBody, "utf8").toString("base64"),
      isBase64Encoded: true,
      headers: { "X-PitchAPI-Signature": sign(latestSecret, nowSec, lineupsBody) },
    }),
  );
  assert.equal(resBase64.statusCode, 200);
  assert.deepEqual(JSON.parse(resBase64.body), { ok: true, queued: true });
  assert.equal(queued[1].eventType, "match.lineups");
  assert.equal(queued[1].matchKey, "m_9zK2Lp");

  // 4. Unknown supported-envelope event type returns 200 ignored without enqueueing.
  const ignoredBody = JSON.stringify({ id: "evt_003", type: "export.completed", data: { id: "exp_1" } });
  const resIgnored = await handler(
    makeEvent({
      body: ignoredBody,
      headers: { "X-PitchAPI-Signature": sign(latestSecret, nowSec, ignoredBody) },
    }),
  );
  assert.equal(resIgnored.statusCode, 200);
  assert.deepEqual(JSON.parse(resIgnored.body), { ok: true, ignored: true });
  assert.equal(queued.length, 2);
});

test("createWebhookHandler rejects bad signatures, malformed payloads, and enqueue failures", async () => {
  const nowSec = 1_765_000_000;
  let shouldFailEnqueue = false;
  const handler = createWebhookHandler({
    getSecrets: async () => ["whsec_secret"],
    enqueue: async () => {
      if (shouldFailEnqueue) throw new Error("DDB throttled");
      return "queued";
    },
    now: () => nowSec * 1000,
    log: () => {},
  });

  // Missing signature -> 401
  assert.equal((await handler(makeEvent({ body: "{}" }))).statusCode, 401);

  // Invalid JSON with valid signature -> 400
  const badJson = "{not-json";
  assert.equal(
    (
      await handler(
        makeEvent({
          body: badJson,
          headers: { "x-pitchapi-signature": sign("whsec_secret", nowSec, badJson) },
        }),
      )
    ).statusCode,
    400,
  );

  // Missing event fields -> 400
  const missingFields = JSON.stringify({ id: "", type: "match.finished" });
  assert.equal(
    (
      await handler(
        makeEvent({
          body: missingFields,
          headers: { "x-pitchapi-signature": sign("whsec_secret", nowSec, missingFields) },
        }),
      )
    ).statusCode,
    400,
  );

  // Invalid match key -> 400
  const badMatch = JSON.stringify({ id: "evt_bad", type: "match.status", data: { id: "bad_key" } });
  assert.equal(
    (
      await handler(
        makeEvent({
          body: badMatch,
          headers: { "x-pitchapi-signature": sign("whsec_secret", nowSec, badMatch) },
        }),
      )
    ).statusCode,
    400,
  );

  // Enqueue failure -> 500 so PitchAPI retries
  shouldFailEnqueue = true;
  const goodBody = JSON.stringify({ id: "evt_retry", type: "match.status", data: { id: "m_08LEIz" } });
  assert.equal(
    (
      await handler(
        makeEvent({
          body: goodBody,
          headers: { "x-pitchapi-signature": sign("whsec_secret", nowSec, goodBody) },
        }),
      )
    ).statusCode,
    500,
  );
});
