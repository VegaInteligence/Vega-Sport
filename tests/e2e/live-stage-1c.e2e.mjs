// Stage 1C live client recovery & ET divider E2E verification in real Chromium (desktop + mobile).
// Verifies on a real built Next.js site with an 8-digit synthetic match ID (m_v12345678) at kickoff + 3.5 h:
//   1. HTTP 503 Retry-After: 1 -> 200 OK recovery (honoring Retry-After, not waiting 30 s).
//   2. Early WebSocket delta (rev 5, plain 95' goal with period=null) buffered while initial snapshot is 503
//      and replayed cleanly once rev 4 snapshot resolves.
//   3. ET divider order & 90' score: 95' (period=null) renders ABOVE "Prolongation" (1–1) in newest-first
//      order, while 90+4' (minute=90, minuteAdded=4, period=null) renders BELOW "Prolongation" and counts
//      in the 90' score.
//   4. WebSocket drop -> jittered backoff auto-reconnect -> onReconnect immediate snapshot reload (rev 8:
//      105+2' goal + 108' yellow card, both above "Prolongation" 1–1, well before the 30 s interval).
//   5. AppSync connection_error refusal -> forgetLiveConfig + immediate /live/config refresh -> reconnect
//      with rotated key ("e2e-key-2") -> live delta rev 9 (116' goal 3–2) rendered in DOM.
//   6. Zero pageerror and zero horizontal overflow on desktop (1280x800) and mobile (iPhone 15, 393x852).
//
// Usage:
//   PLAYWRIGHT_CORE=/path/to/playwright-core node tests/e2e/live-stage-1c.e2e.mjs <base-url> <evidence-dir>
import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";

const [base = "http://127.0.0.1:3000", out = "docs/audits/2026-12-04/preuves/live-stage-1c"] = process.argv.slice(2);
const { chromium, devices } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright");

const MATCH_ID = "m_v12345678";
const LEAGUE_ID = "l_3FJFUl";
const HOME = { id: "t_41iFW3", name: "Paris Saint-Germain" };
const AWAY = { id: "t_2lHmy6", name: "Olympique Lyonnais" };
const REALTIME_HOST = "live.e2e.invalid";

// Kickoff 3 h 30 m before now: inside the aligned 4.5 h live window (previously outside 3 h!).
const NOW_MS = Date.now();
const KICKOFF_ISO = new Date(NOW_MS - 3.5 * 3600 * 1000).toISOString();
const MATCH_DATE = KICKOFF_ISO.slice(0, 10);

const CORS_HEADERS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET, HEAD, OPTIONS",
  "access-control-expose-headers": "ETag, Content-Length, Cache-Control, Age, X-Cache, X-Data-Source, Server-Timing, Retry-After",
  "cache-control": "no-store",
};

const MANIFEST = {
  schemaVersion: 5,
  storage: "aws-relational",
  capabilities: {
    boundedSearch: true,
    fixturePaginationOrder: true,
    versionedPartitions: true,
    playerGradeRanking: true,
    actorSummary: true,
    wholeSelection: true,
    roleGroups: true,
    playerProfiles: true,
    marketValues: true,
    versionedReads: { league: true, club: true, player: true, europeMatches: true },
    playedLeague: true,
    resolvedMedia: false,
    boundedArchive: true,
    compactReads: { home: true, players: true, clubs: true, player: true, club: true, league: true, performance: true, discipline: true, presence: true },
  },
  defaultSeason: "2026/2027",
  retrievedAt: KICKOFF_ISO,
  publishedAt: KICKOFF_ISO,
  publicationVersion: "e2e-stage1c",
  competitions: [
    { id: LEAGUE_ID, name: "Coupe de France", country: "FRA", providerCountry: "FRA", imageUrl: null, seasons: ["2026/2027"] },
  ],
  clubCountries: {},
  scouting: { version: 2, sourceDigest: "e2e-stage1c" },
  seasons: [
    {
      id: "2026/2027",
      chunks: [
        {
          leagueId: LEAGUE_ID,
          sourceDigest: "digest-stage1c00",
          meta: {
            matchCount: 306,
            expectedFinishedMatches: 120,
            collectedMatches: 120,
            teamCount: 18,
            retrievedAt: KICKOFF_ISO,
            startDate: "2026-08-01",
            endDate: "2027-06-30",
          },
        },
      ],
    },
  ],
};

const SUMMARY = {
  id: MATCH_ID,
  season: "2026/2027",
  leagueId: LEAGUE_ID,
  league: "Coupe de France",
  summaryVersion: 1,
  date: MATCH_DATE,
  timeUtc: KICKOFF_ISO,
  status: "in_play",
  home: { ...HOME, score: null },
  away: { ...AWAY, score: null },
  shots: [],
  stats: [],
  leadingPlayers: [],
  coverage: {},
};

const SNAPSHOT_REV4 = {
  match: MATCH_ID,
  revision: 4,
  status: "in_play",
  provisional: false,
  minute: 92,
  minuteAdded: null,
  period: "extra_time",
  score: { home: 1, away: 1 },
  kickoffAt: KICKOFF_ISO,
  homeTeam: HOME.id,
  awayTeam: AWAY.id,
  finishedAt: null,
  updatedAt: new Date(NOW_MS).toISOString(),
  families: { score: "live", events: "live", stats: "live" },
  events: [
    {
      seq: 1, revision: 2, type: "goal", minute: 25, minuteAdded: null, period: "first_half",
      teamId: HOME.id, player: "p_h00001", relatedPlayer: null, playerName: "Bradley Barcola", cancelled: false,
    },
    {
      seq: 2, revision: 4, type: "goal", minute: 90, minuteAdded: 4, period: null,
      teamId: AWAY.id, player: "p_a00001", relatedPlayer: null, playerName: "Rayan Cherki", cancelled: false,
    },
  ],
  stats: [
    { teamId: HOME.id, revision: 4, possessionPct: 58, totalShots: 16, shotsOnTarget: 7, corners: 8, fouls: 10 },
    { teamId: AWAY.id, revision: 4, possessionPct: 42, totalShots: 11, shotsOnTarget: 5, corners: 4, fouls: 13 },
  ],
};

// Early WS delta rev 5: plain 95' goal with period: null (must render ABOVE Prolongation and NOT alter 90' 1-1 score!).
const DELTA_REV5 = {
  match: MATCH_ID,
  revision: 5,
  state: {
    status: "in_play",
    minute: 95,
    minute_added: null,
    period: "extra_time",
    home_score: 1,
    away_score: 2,
    finished_at: null,
  },
  events: [
    {
      seq: 3, revision: 5, event_type: "goal", minute: 95, minute_added: null, period: null,
      team_id: AWAY.id, player_id: "p_a00002", related_player_id: null, player_name: "Georges Mikautadze", is_cancelled: false,
    },
  ],
};

// Snapshot rev 8 served after WS drop -> auto-reconnect -> onReconnect immediate reload.
const SNAPSHOT_REV8 = {
  ...SNAPSHOT_REV4,
  revision: 8,
  minute: 109,
  period: "extra_time",
  score: { home: 2, away: 2 },
  events: [
    ...SNAPSHOT_REV4.events,
    {
      seq: 3, revision: 5, type: "goal", minute: 95, minuteAdded: null, period: null,
      teamId: AWAY.id, player: "p_a00002", relatedPlayer: null, playerName: "Georges Mikautadze", cancelled: false,
    },
    {
      seq: 4, revision: 7, type: "goal", minute: 105, minuteAdded: 2, period: null,
      teamId: HOME.id, player: "p_h00002", relatedPlayer: null, playerName: "Vitinha", cancelled: false,
    },
    {
      seq: 5, revision: 8, type: "yellow_card", minute: 108, minuteAdded: null, period: null,
      teamId: AWAY.id, player: "p_a00003", relatedPlayer: null, playerName: "Corentin Tolisso", cancelled: false,
    },
  ],
};

// Delta rev 9 pushed on WebSocket #3 after auth refusal -> immediate /live/config key rotation!
const DELTA_REV9 = {
  match: MATCH_ID,
  revision: 9,
  state: {
    status: "in_play",
    minute: 116,
    minute_added: null,
    period: "extra_time",
    home_score: 3,
    away_score: 2,
    finished_at: null,
  },
  events: [
    {
      seq: 6, revision: 9, event_type: "goal", minute: 116, minute_added: null, period: "extra_time",
      team_id: HOME.id, player_id: "p_h00003", related_player_id: null, player_name: "Désiré Doué", is_cancelled: false,
    },
  ],
};

const DESKTOP = { viewport: { width: 1280, height: 800 } };
const MOBILE = { ...devices["iPhone 15"], viewport: { width: 393, height: 852 } };

function decodeWsKey(url, headers) {
  const proto = headers?.["sec-websocket-protocol"] || "";
  const part = proto.split(",").map((s) => s.trim()).find((s) => s.startsWith("header-"));
  if (!part) return null;
  try {
    return JSON.parse(Buffer.from(part.slice("header-".length), "base64url").toString("utf8"))?.["x-api-key"] ?? null;
  } catch {
    return null;
  }
}

function withTimeout(promise, ms, label, diag = () => "") {
  let timer;
  return Promise.race([
    promise,
    new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`Timeout after ${ms}ms waiting for ${label}${diag()}`)), ms);
    }),
  ]).finally(() => clearTimeout(timer));
}

async function readFeedRows(page) {
  return page.locator('[data-live-view] ol li').evaluateAll((nodes) =>
    nodes.map((li) => ({
      marker: li.getAttribute("data-marker"),
      event: li.getAttribute("data-event"),
      text: li.textContent.replace(/\s+/g, " ").trim(),
    })),
  );
}

await mkdir(out, { recursive: true });
const browser = await chromium.launch();
const report = {
  base,
  matchId: MATCH_ID,
  kickoffIso: KICKOFF_ISO,
  runs: [],
};

try {
  for (const [label, device] of [["desktop", DESKTOP], ["mobile", MOBILE]]) {
    const context = await browser.newContext({ ...device, locale: "fr-FR", colorScheme: "dark" });
    const page = await context.newPage();
    page.setDefaultTimeout(15_000);

    const run = {
      label,
      viewport: device.viewport,
      configCalls: 0,
      matchReads: [],
      wsConnections: [],
      errors: [],
      checks: {},
    };
    report.runs.push(run);

    await page.addInitScript(() => {
      localStorage.setItem("vega.consent.v1", JSON.stringify({ measurement: false, at: "2026-12-04T00:00:00Z" }));
    });
    page.on("pageerror", (err) => run.errors.push(err.message));

    const reply = (route, json, status = 200, extraHeaders = {}) =>
      route.fulfill({ status, headers: { ...CORS_HEADERS, ...extraHeaders }, json });

    const seenUrls = [];
    page.on("request", (req) => {
      const u = req.url();
      if (u.includes("/api/") || u.includes("/live/")) seenUrls.push(u);
    });

    // Stub all external/API endpoints cleanly so the page runs 100% offline-deterministic (last registered matches first!).
    await context.route("**/api/**", (route) => reply(route, { error: "unavailable" }, 404));
    await context.route("**/api/status*", (route) => reply(route, { ok: true, storage: "aws-relational", publicationVersion: "e2e-stage1c" }));
    await context.route("**/api/dashboard/manifest*", (route) => reply(route, MANIFEST));
    await context.route("**/api/seasons/partition*", (route) =>
      reply(route, {
        data: { matches: [], fixtures: [], teams: [], players: [], appearances: [], standings: [] },
        pagination: { generation: "digest-stage1c00", nextCursor: null },
      }),
    );
    await context.route("**/api/visitor-country*", (route) => reply(route, { country: "FR" }));
    await context.route("**/api/consent-region*", (route) => reply(route, { region: "EU", consentRequired: true }));
    await context.route("**/api/matches/" + MATCH_ID + "/summary*", (route) => reply(route, { data: { match: SUMMARY } }));

    // Live config endpoint: returns e2e-key-1 on first read, e2e-key-2 on immediate refresh after refusal!
    let configPhase = 1;
    await context.route("**/live/config*", (route) => {
      run.configCalls += 1;
      const key = configPhase === 1 ? "e2e-key-1" : "e2e-key-2";
      return reply(route, { enabled: true, http: REALTIME_HOST, realtime: REALTIME_HOST, key });
    });

    // Live match endpoint:
    //  Read #1 -> 503 with Retry-After: 1
    //  Read #2 -> 200 rev 4 (buffered rev 5 WS delta replays on top!)
    //  Read #3+ -> 200 rev 8 (onReconnect snapshot reload!)
    let snapshotPhase = 4;
    let first503At = 0;
    let second200At = 0;
    let dropAt = 0;
    let reconnectReadAt = 0;
    let firstReadGateResolve;
    const firstReadArrived = new Promise((res) => (firstReadGateResolve = res));
    let earlyDeltaSentResolve;
    const earlyDeltaSent = new Promise((res) => (earlyDeltaSentResolve = res));

    await context.route("**/live/matches/" + MATCH_ID + "*", async (route) => {
      const idx = run.matchReads.length + 1;
      const at = Date.now();
      if (idx === 1) {
        first503At = at;
        run.matchReads.push({ idx, status: 503, retryAfter: "2", at });
        firstReadGateResolve();
        return reply(
          route,
          { ok: false, available: false, error: { code: "DATA_UNAVAILABLE", message: "Données indisponibles.", retry: true } },
          503,
          { "retry-after": "2" },
        );
      }
      if (idx === 2) {
        // Record true HTTP #2 arrival timestamp BEFORE awaiting earlyDeltaSent so retryDeltaMs measures Retry-After: 2 accurately!
        second200At = at;
        await earlyDeltaSent;
        run.matchReads.push({ idx, status: 200, revision: 4, at: second200At });
        return reply(route, SNAPSHOT_REV4);
      }
      reconnectReadAt = at;
      run.matchReads.push({ idx, status: 200, revision: snapshotPhase, at });
      return reply(route, SNAPSHOT_REV8);
    });

    // AppSync Events WebSocket mock via Playwright routeWebSocket!
    const sockets = [];
    let ws1SubscribedResolve;
    const ws1Subscribed = new Promise((res) => (ws1SubscribedResolve = res));
    let ws2SubscribedResolve;
    const ws2Subscribed = new Promise((res) => (ws2SubscribedResolve = res));
    let ws3SubscribedResolve;
    const ws3Subscribed = new Promise((res) => (ws3SubscribedResolve = res));

    await context.routeWebSocket(`wss://${REALTIME_HOST}/event/realtime*`, (ws) => {
      const connIndex = sockets.length + 1;
      const entry = { connIndex, ws, channel: null, key: null, sent: [] };
      sockets.push(entry);
      run.wsConnections.push({ connIndex, openedAt: Date.now() });

      ws.onMessage((raw) => {
        let msg;
        try {
          msg = JSON.parse(String(raw));
        } catch {
          return;
        }
        entry.sent.push(msg.type);
        if (msg.type === "connection_init") {
          ws.send(JSON.stringify({ type: "connection_ack" }));
        } else if (msg.type === "subscribe") {
          entry.channel = msg.channel;
          entry.key = msg.authorization?.["x-api-key"] ?? null;
          run.wsConnections[connIndex - 1].channel = entry.channel;
          run.wsConnections[connIndex - 1].key = entry.key;
          ws.send(JSON.stringify({ type: "subscribe_success", id: msg.id }));
          if (connIndex === 1) {
            ws1SubscribedResolve(msg.id);
          } else if (connIndex === 2) {
            ws2SubscribedResolve(msg.id);
          } else if (connIndex === 3) {
            ws3SubscribedResolve(msg.id);
          }
        }
      });
    });

    const diag = () => ` | configCalls=${run.configCalls} reads=${run.matchReads.length} ws=${sockets.length} errors=${JSON.stringify(run.errors)} urls=${JSON.stringify(seenUrls.slice(-10))}`;

    // Navigate to match page with synthetic 8-digit ID.
    await page.goto(`${base}/matchs?id=${MATCH_ID}`, { waitUntil: "domcontentloaded", timeout: 45_000 });

    // Wait for initial 503 AND WebSocket #1 subscribe, then push early delta rev 5 BEFORE 200 arrives!
    await withTimeout(firstReadArrived, 12_000, "firstReadArrived", diag);
    const subId1 = await withTimeout(ws1Subscribed, 12_000, "ws1Subscribed", diag);
    assert.equal(sockets[0].channel, `/live/match/${MATCH_ID.replace(/_/g, "-")}`);
    assert.equal(sockets[0].key, "e2e-key-1");

    // Push early rev 5 delta (95' plain period=null goal) while current.current === null (during 503 retry wait)!
    sockets[0].ws.send(JSON.stringify({ type: "data", id: subId1, event: JSON.stringify(DELTA_REV5) }));
    earlyDeltaSentResolve();

    // Wait for live view to appear with BOTH rev 4 snapshot AND replayed rev 5 early delta (95' Mikautadze 1–2)!
    await page.locator('[data-live-view]').waitFor({ timeout: 10_000 });
    await page.locator('[data-live-view] ol li').filter({ hasText: "Georges Mikautadze" }).waitFor({ timeout: 10_000 });

    const rowsAfterReplay = await readFeedRows(page);
    const idx95 = rowsAfterReplay.findIndex((r) => r.text.includes("Georges Mikautadze") && r.text.includes("95’"));
    const idxEt = rowsAfterReplay.findIndex((r) => r.marker === "extra_time");
    const idx904 = rowsAfterReplay.findIndex((r) => r.text.includes("Rayan Cherki") && r.text.includes("90+4’"));
    const idxHt = rowsAfterReplay.findIndex((r) => r.marker === "half_time");
    const idx25 = rowsAfterReplay.findIndex((r) => r.text.includes("Bradley Barcola") && r.text.includes("25’"));
    const idxKo = rowsAfterReplay.findIndex((r) => r.marker === "kickoff");

    const retryDeltaMs = second200At - first503At;
    assert.ok(retryDeltaMs >= 1750 && retryDeltaMs < 6000, `503 Retry-After: 2 delta=${retryDeltaMs}ms`);
    assert.ok(idx95 >= 0 && idxEt > idx95, `95' (${idx95}) must render ABOVE Prolongation (${idxEt})`);
    assert.ok(idx904 > idxEt, `90+4' (${idx904}) must render BELOW Prolongation (${idxEt})`);
    assert.ok(idxHt > idx904 && idx25 > idxHt && idxKo > idx25, "half-time, 25', kickoff ordered");
    assert.ok(rowsAfterReplay[idxEt].text.includes("Prolongation") && rowsAfterReplay[idxEt].text.includes("1–1"),
      `Prolongation row must show exact 90' score 1–1, got: ${rowsAfterReplay[idxEt].text}`);
    assert.ok(rowsAfterReplay[idx95].text.includes("1–2"), `95' ET goal must show 1–2, got: ${rowsAfterReplay[idx95].text}`);

    run.checks.retry503AndEarlyDeltaReplay = {
      passed: true,
      retryDeltaMs,
      rowsAfterReplay,
    };

    // Phase 2: Forcefully drop WebSocket #1 -> verify backoff reconnect + onReconnect immediate rev 8 reload!
    snapshotPhase = 8;
    dropAt = Date.now();
    sockets[0].ws.close({ code: 1006, reason: "e2e-network-drop" });

    const subId2 = await withTimeout(ws2Subscribed, 12_000, "ws2Subscribed", diag);
    await page.locator('[data-live-view] ol li').filter({ hasText: "Corentin Tolisso" }).waitFor({ timeout: 10_000 });
    const reconnectDelayMs = reconnectReadAt - dropAt;
    assert.ok(reconnectDelayMs < 5000, `onReconnect reload must happen in <5s (not 30s), got ${reconnectDelayMs}ms`);

    const rowsAfterReconnect = await readFeedRows(page);
    const r108 = rowsAfterReconnect.findIndex((r) => r.text.includes("Corentin Tolisso") && r.text.includes("108’"));
    const r105 = rowsAfterReconnect.findIndex((r) => r.text.includes("Vitinha") && r.text.includes("105+2’"));
    const r95 = rowsAfterReconnect.findIndex((r) => r.text.includes("Georges Mikautadze") && r.text.includes("95’"));
    const rEt = rowsAfterReconnect.findIndex((r) => r.marker === "extra_time");
    const r904 = rowsAfterReconnect.findIndex((r) => r.text.includes("Rayan Cherki") && r.text.includes("90+4’"));
    assert.ok(r108 >= 0 && r105 > r108 && r95 > r105 && rEt > r95 && r904 > rEt,
      `Expected 108'(${r108}) < 105+2'(${r105}) < 95'(${r95}) < ET(${rEt}) < 90+4'(${r904})`);
    assert.ok(rowsAfterReconnect[rEt].text.includes("1–1"), `Prolongation keeps 90' score 1–1, got: ${rowsAfterReconnect[rEt].text}`);

    run.checks.wsReconnectAndEtFeedOrder = {
      passed: true,
      reconnectDelayMs,
      wsCount: sockets.length,
      rowsAfterReconnect,
    };

    // Phase 3: Simulate AppSync auth refusal on WS #2 -> immediate /live/config key rotation -> WS #3 with e2e-key-2 -> rev 9 delta!
    configPhase = 2;
    const refusedAt = Date.now();
    sockets[1].ws.send(JSON.stringify({ type: "connection_error", errors: [{ errorType: "UnauthorizedException" }] }));
    sockets[1].ws.close({ code: 1000, reason: "unauthorized" });

    const subId3 = await withTimeout(ws3Subscribed, 12_000, "ws3Subscribed", diag);
    const refusalRecoveryMs = Date.now() - refusedAt;
    assert.equal(run.configCalls, 2, "refusal must trigger immediate /live/config refresh");
    assert.equal(sockets[2].key, "e2e-key-2", "reconnected WS #3 must use rotated key");
    assert.ok(refusalRecoveryMs < 5000, `refusal recovery took ${refusalRecoveryMs}ms (must not wait 30s)`);

    // Push rev 9 winning goal over the rotated-key WebSocket #3!
    sockets[2].ws.send(JSON.stringify({ type: "data", id: subId3, event: JSON.stringify(DELTA_REV9) }));
    await page.locator('[data-live-view] ol li').filter({ hasText: "Désiré Doué" }).waitFor({ timeout: 10_000 });

    const rowsFinal = await readFeedRows(page);
    const f116 = rowsFinal.findIndex((r) => r.text.includes("Désiré Doué") && r.text.includes("116’"));
    const fEt = rowsFinal.findIndex((r) => r.marker === "extra_time");
    assert.ok(f116 === 0 && fEt > f116, `116' goal (${f116}) at top above Prolongation (${fEt})`);
    assert.ok(rowsFinal[f116].text.includes("3–2"), `116' goal carries 3–2, got: ${rowsFinal[f116].text}`);

    const overflowX = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert.ok(overflowX <= 0, `horizontal overflow on ${label}: ${overflowX}px`);
    assert.deepEqual(run.errors, [], `pageerror on ${label}: ${run.errors.join("; ")}`);

    // Dismiss consent prompt if shown so the evidence screenshot shows the full ET feed unobstructed.
    const refuse = page.getByRole("button", { name: "Refuser" });
    if (await refuse.isVisible().catch(() => false)) {
      await refuse.click();
      await refuse.waitFor({ state: "hidden", timeout: 3000 }).catch(() => {});
    }

    const screenshotFile = `${label}-et-recovery.png`;
    await page.screenshot({ path: join(out, screenshotFile), fullPage: true });

    run.checks.refusedKeyRotationAndFinalDom = {
      passed: true,
      refusalRecoveryMs,
      configCalls: run.configCalls,
      rotatedKey: sockets[2].key,
      overflowX,
      screenshot: screenshotFile,
      rowsFinal,
    };

    process.stdout.write(
      `PASS ${label}: 503->200=${retryDeltaMs}ms, wsReconnect=${reconnectDelayMs}ms, keyRotation=${refusalRecoveryMs}ms, overflowX=${overflowX}\n`,
    );
    await context.close();
  }
} finally {
  await browser.close();
}

await writeFile(join(out, "report.json"), JSON.stringify(report, null, 2) + "\n");
process.stdout.write(`E2E PASS: evidence written to ${out}\n`);
