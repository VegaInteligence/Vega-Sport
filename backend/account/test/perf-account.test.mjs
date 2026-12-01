// Account API reliability & latency optimisations (GH #340 / VI-187), written red-before-code.
// Failure modes: docs/audits/2026-12-01/perf-backend-failure-modes.md (PERF-ACC-1..3).
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createStore, createPool } from "../src/store.mjs";
import { createFront } from "../src/front.mjs";
import { createSessionVerifier } from "../src/session.mjs";
import { createKeyring } from "../src/pass.mjs";
import { createStoreClient, localInvoker } from "../src/store-client.mjs";
import { DSN, skipDb as skip, freshBase, contract, AUTH_URL, SITE, NOW, makeKey, token, jwksServer, event } from "./support.mjs";

let db, pool;
before(async () => {
  if (skip) return;
  db = await freshBase();
  pool = createPool(DSN, { role: "vega_account" });
});
after(async () => {
  await pool?.end();
  await db?.end();
});

test("PERF-ACC-1: store retries once on 57P05 idle timeout at BEGIN/read, never retries after BEGIN succeeds on writes", async () => {
  let connects = 0;
  let releasedWithError = 0;
  const fakePool = {
    async connect() {
      const attempt = ++connects;
      return {
        async query(sql) {
          if (attempt === 1) {
            const err = new Error("terminating connection due to idle-session timeout");
            err.code = "57P05";
            throw err;
          }
          if (sql.includes("account.preferences")) return { rowCount: 1, rows: [{ is_erased: false, document: { v: 1 }, revision: 3, updated_at: "2026-11-30T00:00:00Z" }] };
          if (sql.includes("account.erasures")) return { rowCount: 0, rows: [] };
          return { rowCount: 1, rows: [{ is_erased: false, created: false, is_onboarded: true, level: 1 }] };
        },
        release(err) {
          if (err) releasedWithError++;
        },
      };
    },
  };
  const store = createStore({ pool: fakePool });
  const res = await store.handle({ command: "getPreferences", accountId: "acc-idle" });
  assert.equal(res.ok, true, "57P05 must transparently retry once and succeed");
  assert.equal(connects, 2, "must reconnect once after 57P05");
  assert.equal(releasedWithError, 1, "dead client must be destroyed on release");

  // Write transaction retries once when BEGIN itself fails with 57P05.
  let beginConnects = 0;
  const beginDropPool = {
    async connect() {
      const attempt = ++beginConnects;
      return {
        async query(sql) {
          if (attempt === 1 && sql === "BEGIN") {
            const err = new Error("terminating connection due to idle-session timeout");
            err.code = "57P05";
            throw err;
          }
          if (sql.includes("account.erasures")) return { rowCount: 0, rows: [] };
          if (sql.includes("INSERT INTO account.preferences")) return { rowCount: 1, rows: [{ revision: 1 }] };
          return { rowCount: 1, rows: [] };
        },
        release() {},
      };
    },
  };
  const beginRetryStore = createStore({ pool: beginDropPool });
  const beginOk = await beginRetryStore.handle({ command: "putPreferences", accountId: "acc-begin", preferences: contract() });
  assert.equal(beginOk.ok, true, "57P05 on BEGIN must retry once and succeed");
  assert.equal(beginConnects, 2);

  // Connection loss AFTER BEGIN (including during COMMIT) on a write must NEVER retry.
  let writeConnects = 0;
  const commitDropPool = {
    async connect() {
      writeConnects++;
      return {
        async query(sql) {
          if (sql === "COMMIT") {
            const err = new Error("Connection terminated unexpectedly");
            throw err;
          }
          if (sql.includes("account.erasures")) return { rowCount: 0, rows: [] };
          if (sql.includes("INSERT INTO account.preferences")) return { rowCount: 1, rows: [{ revision: 1 }] };
          return { rowCount: 1, rows: [] };
        },
        release() {},
      };
    },
  };
  const writeStore = createStore({ pool: commitDropPool });
  await assert.rejects(
    writeStore.handle({ command: "putPreferences", accountId: "acc-commit", preferences: contract() }),
    /Connection terminated/,
  );
  assert.equal(writeConnects, 1, "write that dropped after BEGIN / during COMMIT must NEVER be retried");
});

test("PERF-ACC-2: session executes in 1 post-lock CTE (<=4 SQL incl. BEGIN/lock/COMMIT), getPreferences in 1 SQL, and concurrent erase+session never resurrects erased GDPR account", { skip }, async () => {
  const queries = [];
  const tracedPool = {
    async connect() {
      const client = await pool.connect();
      return {
        query(sql, values) {
          queries.push(sql);
          return client.query(sql, values);
        },
        release(err) {
          return client.release(err);
        },
      };
    },
  };
  const store = createStore({ pool: tracedPool });

  // First session creates account with 1 post-lock work statement (<=4 total incl. BEGIN/lock/COMMIT; was 8).
  queries.length = 0;
  const first = await store.handle({ command: "session", accountId: "perf-1" });
  assert.deepEqual(first, { ok: true, value: { created: true, level: 1, isOnboarded: false } });
  assert.ok(queries.length <= 4, `session ran ${queries.length} SQL statements (expected <=4): ${queries.join(" | ")}`);

  // Repeat session same day returns created:false without rewriting xmin.
  const xminBefore = (await db.query("SELECT xmin::text FROM account.accounts WHERE account_id = 'perf-1'")).rows[0].xmin;
  queries.length = 0;
  const second = await store.handle({ command: "session", accountId: "perf-1" });
  assert.deepEqual(second, { ok: true, value: { created: false, level: 1, isOnboarded: false } });
  assert.ok(queries.length <= 4);
  const xminAfter = (await db.query("SELECT xmin::text FROM account.accounts WHERE account_id = 'perf-1'")).rows[0].xmin;
  assert.equal(xminAfter, xminBefore, "same-day repeat session must not rewrite row");

  // getPreferences executes in 1 SQL statement.
  queries.length = 0;
  const emptyPrefs = await store.handle({ command: "getPreferences", accountId: "perf-1" });
  assert.deepEqual(emptyPrefs, { ok: true, value: { contract: null, revision: null } });
  assert.equal(queries.length, 1, `getPreferences ran ${queries.length} SQL statements (expected 1): ${queries.join(" | ")}`);

  // Erased account still refused by both session and getPreferences.
  await store.handle({ command: "erase", accountId: "perf-1" });
  for (const command of ["session", "getPreferences"]) {
    queries.length = 0;
    const refused = await store.handle({ command, accountId: "perf-1" });
    assert.equal(refused.ok, false);
    assert.equal(refused.code, "ACCOUNT_ERASED");
    assert.ok(queries.length <= (command === "session" ? 4 : 1), `${command} on erased account ran ${queries.length} SQL statements`);
  }

  // Concurrent MVCC race: erase(id) holds advisory lock, deletes account & inserts erasure, then commits while
  // session(id) waits on the lock -> session MUST observe the post-lock erasure and NEVER resurrect the account!
  const raceId = "perf-gdpr-race";
  await store.handle({ command: "session", accountId: raceId });
  const eraserPool = createPool(DSN, { role: "vega_account" });
  const eraser = await eraserPool.connect();
  try {
    await eraser.query("BEGIN");
    await eraser.query("SELECT pg_advisory_xact_lock(hashtextextended($1, 38))", [raceId]);
    await eraser.query("DELETE FROM account.accounts WHERE account_id = $1", [raceId]);
    await eraser.query("INSERT INTO account.erasures (account_id) VALUES ($1) ON CONFLICT DO NOTHING", [raceId]);

    // Launch session(raceId) while erase holds the lock; wait briefly so session blocks on the lock.
    const sessionPromise = store.handle({ command: "session", accountId: raceId });
    await new Promise((r) => setTimeout(r, 80));
    await eraser.query("COMMIT");

    const raceRes = await sessionPromise;
    assert.equal(raceRes.ok, false, `concurrent session must refuse erased account, got ${JSON.stringify(raceRes)}`);
    assert.equal(raceRes.code, "ACCOUNT_ERASED");
    const surviving = (await db.query("SELECT count(*)::int AS n FROM account.accounts WHERE account_id = $1", [raceId])).rows[0].n;
    assert.equal(surviving, 0, "erased GDPR account must NEVER be resurrected in account.accounts");
  } finally {
    await eraser.query("ROLLBACK").catch(() => {});
    eraser.release();
    await eraserPool.end();
  }
});

test("PERF-ACC-2: GET /account/preferences always returns 200 JSON (never 304, preserving account-proxy.js contract)", async () => {
  const key = makeKey("k1");
  const jwks = jwksServer(() => [key]);
  const store = createStoreClient(localInvoker(async () => ({ ok: true, value: { contract: contract(), revision: 7 } })));
  const handler = createFront({
    verifier: createSessionVerifier({ authUrl: AUTH_URL, fetchJwks: jwks.fetch, clock: () => NOW }),
    origins: [SITE],
    keyring: createKeyring({ current: "k1", keys: { k1: Buffer.alloc(32, 7) } }),
    store,
    clock: () => NOW,
  });
  const headers = { "X-Vega-Session": token(key), Origin: SITE, "If-None-Match": '"7"' };
  const res = await handler(event("GET", "/account/preferences", { headers }));
  assert.equal(res.statusCode, 200);
  assert.equal(res.headers["cache-control"], "no-store");
  assert.equal(JSON.parse(res.body).revision, 7);
});

test("PERF-ACC-3: store-client warms dynamic @aws-sdk/client-lambda import ONLY when store function env is configured", () => {
  const src = readFileSync(new URL("../src/store-client.mjs", import.meta.url), "utf8");
  assert.doesNotMatch(src, /^import\s+.*@aws-sdk\/client-lambda/m, "must not statically import externalized @aws-sdk/client-lambda");
  assert.match(src, /VEGA_ACCOUNT_STORE_FUNCTION[\s\S]*import\(["']@aws-sdk\/client-lambda["']\)/, "must gate dynamic SDK preload on Lambda store function env");
});
