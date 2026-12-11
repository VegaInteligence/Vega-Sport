// Tests-first suite for GH #399 / VI-208 (LP-06, LP-09, LP-11):
// - LP-06: liveForecast() exact parity with inplay-v2 (regular, half_time, extra_time, red cards, finished/penalties hidden, fallback)
// - LP-09: live-client OFF_FOR_MS=30s recovery, peekLiveScore/peekLiveMatch warm seed, newer() full-over-seed, applyLive reds
// - LP-11: match-live liveEvents sanitizes redundant "assist by " prefix -> "Passe de Pedro Neto"
import test from "node:test";
import assert from "node:assert/strict";
import { outcome, remaining, lateShare } from "../dashboard/shared/inplay.js";
import * as forecasts from "../dashboard/frontend/src/services/forecasts.js";
import * as matchLive from "../dashboard/frontend/src/services/match-live.js";
import * as liveClient from "../dashboard/frontend/src/services/live-client.js";

// Exact prod inplay-v2 model parameters observed on 2026-12-05 (Chelsea vs Liverpool m_2nz4Kg)
const INPLAY_MODEL = {
  profile: [
    0.13472482078051398,
    0.14097173330429,
    0.15560880168970037,
    0.18360321603192695,
    0.16005087771843773,
    0.16533313625348617,
    0.059707414221644814,
  ],
  down: 0.5642328394177974,
  up: 1.5726643406338061,
  ahead: 0.95,
  behind: 1.05,
  rho: -0.029999999329447746,
};
const CHELSEA_PRE = { home: 0.2401, draw: 0.2455, away: 0.5144 };
const CHELSEA_RATES = { home: 1.1, away: 1.7157 };

test("LP-06: liveForecast matches inplay-v2 across 1H goal, red card, half-time, extra-time, finished/penalties hidden, and fallback", () => {
  assert.equal(typeof forecasts.liveForecast, "function", "forecasts.js must export liveForecast");

  // 1. Chelsea 1-0 Liverpool at 22' -> exact parity with inplay.outcome() (~50% / 26% / 24%)
  const live22 = {
    status: "in_play",
    minute: 22,
    minuteAdded: null,
    period: "first_half",
    score: { home: 1, away: 0 },
    reds: { home: 0, away: 0 },
    families: { score: "live", events: "live", stats: "live" },
  };
  const res22 = forecasts.liveForecast(CHELSEA_PRE, CHELSEA_RATES, live22, INPLAY_MODEL);
  const [eh, ed, ea] = outcome(
    CHELSEA_RATES.home,
    CHELSEA_RATES.away,
    remaining(INPLAY_MODEL.profile, 22, 0),
    1,
    0,
    0,
    0,
    INPLAY_MODEL,
    INPLAY_MODEL.rho,
    lateShare(INPLAY_MODEL.profile, 22, 0),
  );
  assert.equal(res22.isLive, true);
  assert.ok(Math.abs(res22.home - eh) < 1e-9);
  assert.ok(Math.abs(res22.draw - ed) < 1e-9);
  assert.ok(Math.abs(res22.away - ea) < 1e-9);
  assert.deepEqual(forecasts.shareTriplet(res22.home, res22.draw, res22.away), { home: "50 %", draw: "26 %", away: "24 %" });

  // 2. Red card to home drops home win prob sharply
  const resRed = forecasts.liveForecast(
    CHELSEA_PRE,
    CHELSEA_RATES,
    { ...live22, reds: { home: 1, away: 0 } },
    INPLAY_MODEL,
  );
  assert.equal(resRed.isLive, true);
  assert.ok(resRed.home < res22.home - 0.1, `Home red card must drop home win prob significantly: ${resRed.home} vs ${res22.home}`);

  // 3. Half-time uses minute=45 regardless of stale live.minute
  const resHt = forecasts.liveForecast(
    CHELSEA_PRE,
    CHELSEA_RATES,
    { ...live22, status: "half_time", minute: 48, score: { home: 1, away: 0 } },
    INPLAY_MODEL,
  );
  const [htH, htD, htA] = outcome(
    CHELSEA_RATES.home,
    CHELSEA_RATES.away,
    remaining(INPLAY_MODEL.profile, 45, 0),
    1,
    0,
    0,
    0,
    INPLAY_MODEL,
    INPLAY_MODEL.rho,
    lateShare(INPLAY_MODEL.profile, 45, 0),
  );
  assert.ok(Math.abs(resHt.home - htH) < 1e-9);
  assert.ok(Math.abs(resHt.draw - htD) < 1e-9);
  assert.ok(Math.abs(resHt.away - htA) < 1e-9);

  // 3b. Unknown minute in_play (e.g. suspended with minute=null) falls back to isLive: false (never minute 0)
  const nullMin = forecasts.liveForecast(
    CHELSEA_PRE,
    CHELSEA_RATES,
    { ...live22, status: "in_play", period: null, minute: null, minuteAdded: null },
    INPLAY_MODEL,
  );
  assert.equal(nullMin.isLive, false);
  assert.equal(nullMin.home, CHELSEA_PRE.home);

  // 3c. Extra-time break at 90' uses extraRemaining(90), NOT hardcoded 105' (Claude M3)
  const etStart = forecasts.liveForecast(
    CHELSEA_PRE,
    CHELSEA_RATES,
    { status: "half_time", period: "extra_time", minute: 90, score: { home: 1, away: 1 }, reds: { home: 0, away: 0 } },
    INPLAY_MODEL,
  );
  const etMid = forecasts.liveForecast(
    CHELSEA_PRE,
    CHELSEA_RATES,
    { status: "half_time", period: "extra_time", minute: 105, score: { home: 1, away: 1 }, reds: { home: 0, away: 0 } },
    INPLAY_MODEL,
  );
  assert.equal(etStart.isLive, true);
  assert.ok(etMid.draw > etStart.draw, `ET half-time at 105' (${etMid.draw}) must have higher draw prob than pre-ET break at 90' (${etStart.draw})`);

  // 4. Finished, abandoned, and penalties return null (hide 1X2 forecast bar)
  assert.equal(forecasts.liveForecast(CHELSEA_PRE, CHELSEA_RATES, { ...live22, status: "finished" }, INPLAY_MODEL), null);
  assert.equal(forecasts.liveForecast(CHELSEA_PRE, CHELSEA_RATES, { ...live22, status: "abandoned" }, INPLAY_MODEL), null);
  assert.equal(forecasts.liveForecast(CHELSEA_PRE, CHELSEA_RATES, { ...live22, period: "penalties", score: { home: 1, away: 1 } }, INPLAY_MODEL), null);

  // 5. Scheduled / null liveData -> returns pre-match (isLive: false)
  const pre = forecasts.liveForecast(CHELSEA_PRE, CHELSEA_RATES, null, INPLAY_MODEL);
  assert.deepEqual(pre, { ...CHELSEA_PRE, isLive: false });

  // 6. Missing rates or inplayModel while live -> graceful fallback to pre-match (isLive: false)
  const fb = forecasts.liveForecast(CHELSEA_PRE, null, live22, INPLAY_MODEL);
  assert.deepEqual(fb, { ...CHELSEA_PRE, isLive: false });
  const fb2 = forecasts.liveForecast(CHELSEA_PRE, CHELSEA_RATES, live22, null);
  assert.deepEqual(fb2, { ...CHELSEA_PRE, isLive: false });
});

test("LP-09: live-client OFF_FOR_MS=30s, peekLiveScore/peekLiveMatch seed, newer() full-over-seed, and applyLive reds", async () => {
  // 1. OFF_FOR_MS = 30s recovery after deploy maintenance
  liveClient.forgetLiveConfig();
  let calls = 0;
  const okJson = (body) => async () => {
    calls += 1;
    return { ok: true, status: 200, json: async () => body };
  };
  const cfgOn = { enabled: true, http: "h", realtime: "r", key: "k" };
  await liveClient.loadLiveConfig({ origin: "https://t", fetcher: okJson({ enabled: false }), now: 0 });
  assert.equal(calls, 1);
  await liveClient.loadLiveConfig({ origin: "https://t", fetcher: okJson(cfgOn), now: 15_000 });
  assert.equal(calls, 1, "within 30s should still be cached");
  const recovered = await liveClient.loadLiveConfig({ origin: "https://t", fetcher: okJson(cfgOn), now: 30_000 });
  assert.equal(calls, 2, "at 30s must re-query /live/config so open tabs recover fast after deploy");
  assert.equal(liveClient.liveConfigured(recovered), true);
  liveClient.forgetLiveConfig();

  // 2. applyLive updates reds from message.state.home_red_cards / away_red_cards
  const base = {
    match: "m_2nz4Kg", revision: 10, status: "in_play", minute: 20, period: "first_half",
    score: { home: 1, away: 0 }, reds: { home: 0, away: 0 }, families: { score: "live", events: "live", stats: "live" },
    events: [], stats: [],
  };
  const afterRed = liveClient.applyLive(base, {
    match: "m_2nz4Kg",
    revision: 11,
    state: { status: "in_play", minute: 24, minute_added: null, period: "first_half", home_score: 1, away_score: 0, home_red_cards: 0, away_red_cards: 1 },
  });
  assert.deepEqual(afterRed.reds, { home: 0, away: 1 });

  // 3. peekLiveScore / peekLiveMatch and newer() full-over-seed
  assert.equal(typeof liveClient.peekLiveScore, "function");
  assert.equal(typeof liveClient.peekLiveMatch, "function");
  liveClient.clearLiveScoresCache();
  await liveClient.readLiveScores({
    config: { origin: "https://t" },
    now: 1000,
    fetcher: async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        updatedAt: "2026-12-05T12:52:00Z",
        matches: { m_2nz4Kg: { ...base, revision: 12 } },
      }),
    }),
  });
  const seeded = liveClient.peekLiveScore("m_2nz4Kg", { origin: "https://t", now: 5000 });
  assert.equal(seeded?.revision, 12);
  const fullSnap = { ...base, generation: 1, revision: 12, events: [{ seq: 1, type: "goal" }], stats: [{ teamId: "t_4R934X" }] };
  assert.equal(liveClient.newer({ ...seeded, generation: 1, _scoreOnlySeed: true }, fullSnap), true, "full detail snapshot must replace score-only seed at same revision");
  assert.equal(liveClient.newer(fullSnap, { ...seeded, generation: 1, _scoreOnlySeed: true }), false, "score-only seed must never overwrite full detail snapshot");
  // Codex #5: higher generation ALWAYS beats higher revision of older generation (retrack resets revision to 0!)
  assert.equal(
    liveClient.newer({ ...seeded, generation: 1, revision: 40, _scoreOnlySeed: true }, { ...fullSnap, generation: 2, revision: 1 }),
    true,
    "retracked generation 2 rev 1 must replace stale generation 1 rev 40 seed",
  );
  assert.equal(
    liveClient.newer({ ...fullSnap, generation: 2, revision: 1 }, { ...fullSnap, generation: 1, revision: 40 }),
    false,
    "older generation 1 rev 40 must never overwrite generation 2 rev 1",
  );
  // Codex #13 / Claude L1: peekLiveMatch returns fresher /live/scores over stale full matchCache, and rememberLiveMatch never rewinds
  liveClient.rememberLiveMatch({ ...fullSnap, generation: 1, revision: 10 }, { origin: "https://t", now: 2000 });
  liveClient.rememberLiveMatch({ ...fullSnap, generation: 1, revision: 9 }, { origin: "https://t", now: 2500 });
  const peeked = liveClient.peekLiveMatch("m_2nz4Kg", { origin: "https://t", now: 5000 });
  assert.equal(peeked?.revision, 12, "peekLiveMatch must prefer newer score revision 12 over older cached full revision 10");
  assert.equal(peeked?._scoreOnlySeed, true);
  liveClient.rememberLiveMatch({ ...fullSnap, generation: 1, revision: 15 }, { origin: "https://t", now: 3000 });
  const peekedWs = liveClient.peekLiveMatch("m_2nz4Kg", { origin: "https://t", now: 5000 });
  assert.equal(peekedWs?.revision, 15, "rememberLiveMatch WS write-back must surface as full snapshot");
  assert.equal(peekedWs?._scoreOnlySeed, undefined);
  liveClient.clearLiveScoresCache();
});

test("LP-11: liveEvents strips redundant 'assist by ' prefix from relatedPlayerName", () => {
  const match = { home: { id: "t_4R934X" }, away: { id: "t_0BrMnM" } };
  const live = {
    status: "in_play",
    families: { score: "live", events: "live", stats: "live" },
    events: [
      {
        seq: 2, type: "goal", minute: 17, period: "first_half", teamId: "t_4R934X",
        playerName: "Moisés Caicedo", relatedPlayerName: "assist by Pedro Neto", cancelled: false,
      },
    ],
  };
  const evs = matchLive.liveEvents(live, match);
  assert.equal(evs[0].detail, "Passe de Pedro Neto");
  const bare = matchLive.liveEvents({
    ...live,
    events: [{ seq: 3, type: "goal", minute: 20, period: "first_half", teamId: "t_4R934X", playerName: "Caicedo", relatedPlayerName: "assist by  ", cancelled: false }],
  }, match);
  assert.equal(bare[0].detail, null, "prefix-only 'assist by ' must yield null detail, never 'Passe de assist by'");
});
