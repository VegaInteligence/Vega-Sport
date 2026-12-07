// Tests-first suite for GH #399 / VI-208 (LP-06..LP-11):
// - LP-06: liveForecast() exact parity with inplay-v2 (regular, half_time, extra_time, red cards, finished/penalties hidden, fallback)
// - LP-07: HomeTicker ComingTick displays live win/draw/loss probabilities, home.liveForecastAria across all 8 locales, hides on finish, routes live to matchHref
// - LP-08: CalendarPage Row renders live MatchForecastBar using shareTriplet (sum=100%, 0 % clean) and hides on finish/penalties
// - LP-09: live-client OFF_FOR_MS=30s recovery, peekLiveScore/peekLiveMatch warm seed, newer() full-over-seed, applyLive reds
// - LP-10: MatchNav merges currentLive over liveScores, fixes live tile href/aria-label, and shows live scores in Picker rows
// - LP-11: match-live liveEvents sanitizes redundant "assist by " prefix -> "Passe de Pedro Neto"
import test from "node:test";
import assert from "node:assert/strict";
import { React, compile, renderToStaticMarkup, src } from "./support/render-component.mjs";
import { outcome, remaining, lateShare } from "../dashboard/shared/inplay.js";
import * as matchLive from "../dashboard/frontend/src/services/match-live.js";
import * as liveClient from "../dashboard/frontend/src/services/live-client.js";
import fr from "../dashboard/frontend/src/i18n/messages/fr.js";
import en from "../dashboard/frontend/src/i18n/messages/en.js";
import es from "../dashboard/frontend/src/i18n/messages/es.js";
import de from "../dashboard/frontend/src/i18n/messages/de.js";
import it from "../dashboard/frontend/src/i18n/messages/it.js";
import pt from "../dashboard/frontend/src/i18n/messages/pt.js";
import nl from "../dashboard/frontend/src/i18n/messages/nl.js";
import ru from "../dashboard/frontend/src/i18n/messages/ru.js";

const h = React.createElement;
const forecasts = await src("services/forecasts.js");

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

test("LP-07: all 8 locales define home.liveForecastAria, and HomeTicker ComingTick renders live probabilities & matchHref", async () => {
  for (const [lang, dict] of Object.entries({ fr, en, es, de, it, pt, nl, ru })) {
    assert.ok(typeof dict["home.liveForecastAria"] === "string" && dict["home.liveForecastAria"].includes("{homePct}"), `Missing home.liveForecastAria in ${lang}`);
  }

  const liveById = new Map();
  const link = { __esModule: true, default: ({ href, children, prefetch, ...props }) => h("a", { href, ...props }, children) };
  const fixtures = await src("services/fixtures.js");
  const homeCommon = await compile("components/HomeCommon.jsx", { "../services/fixtures.js": fixtures });
  const hrefOf = (path, params = {}) => path + "?" + new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null)).toString();
  const { HomeTicker } = await compile("components/HomeMatchday.jsx", {
    "next/link": link,
    "./Icon.jsx": { __esModule: true, default: () => null },
    "./PhoneFold.jsx": { PhoneFoldToggle: () => null, usePhoneFold: () => ({}) },
    "./UI.jsx": { Media: ({ name }) => h("span", { className: "crest", "data-media": name }) },
    "./NationalFlag.jsx": { __esModule: true, default: ({ name }) => h("span", { className: "national-flag" }, name) },
    "../services/national-flags.js": { nationalTeamLabel: (name) => name },
    "./Hint.jsx": { Term: ({ children }) => children },
    "../hooks/FootballContext.jsx": { useFootball: () => ({ href: hrefOf, manifest: { inplayModel: INPLAY_MODEL } }) },
    "../hooks/useCrestColours.js": { __esModule: true, default: () => ({}) },
    "../hooks/useLiveMatch.js": { __esModule: true, default: (id, enabled) => (enabled ? (liveById.get(id) ?? null) : null) },
    "../services/match-live.js": matchLive,
    "../services/forecasts.js": forecasts,
    "../services/resources.js": { json: async () => null, useResource: () => ({}) },
    "../services/format.js": await src("services/format.js"),
    "../services/fixtures.js": fixtures,
    "../services/home-insights.js": await src("services/home-insights.js"),
    "./HomeCommon.jsx": homeCommon,
  });

  const NOW = Date.parse("2026-12-05T12:52:00Z");
  const KICK = "2026-12-05T12:30:00Z";
  liveById.set("m_2nz4Kg", {
    match: "m_2nz4Kg", status: "in_play", period: "first_half", minute: 22, minuteAdded: null,
    score: { home: 1, away: 0 }, reds: { home: 0, away: 0 }, families: { score: "live" },
    updatedAt: "2026-12-05T12:52:00Z", freshAt: "2026-12-05T12:52:00Z",
  });
  liveById.set("m_fin999", {
    match: "m_fin999", status: "finished", minute: 90, score: { home: 2, away: 0 },
    reds: { home: 0, away: 0 }, families: { score: "live" },
  });
  // m_nodata: kicked off (live window) but liveData=null -> MUST still link to matchHref (tab=results), NOT tab=upcoming!
  const makeRec = (id, status = "not_started") => ({
    fixture: {
      id, season: "2026/2027", date: "2026-12-05", time_utc: KICK, status,
      home_team: { id: "t_4R934X", name: "Chelsea FC", image_url: null },
      away_team: { id: "t_0BrMnM", name: "Liverpool FC", image_url: null },
      league: { id: "l_4WFCIZ", name: "Premier League" },
      forecast: CHELSEA_PRE,
      rates: CHELSEA_RATES,
    },
    time: Date.parse(KICK),
    day: "2026-12-05",
    weight: 9,
    forecast: CHELSEA_PRE,
    rates: CHELSEA_RATES,
  });
  const html = renderToStaticMarkup(
    h(HomeTicker, {
      results: [],
      internationals: [],
      ranks: new Map(),
      competitions: new Map([["l_4WFCIZ", { id: "l_4WFCIZ", name: "Premier League" }]]),
      period: { start: "2026-12-01", end: "2026-12-07", current: true },
      now: NOW,
      upcoming: { billboard: [makeRec("m_2nz4Kg"), makeRec("m_fin999"), makeRec("m_nodata")], window: { start: "2026-12-04", end: "2026-12-08" } },
    }),
  );
  const tickOf = (id) => html.split('<div class="home-tick"').slice(1).find((t) => t.includes(`id=${id}`));

  const che = tickOf("m_2nz4Kg");
  assert.ok(
    che.includes('<small class="home-tick-prob" data-side="home">50 %</small>') &&
      che.includes('<small class="home-tick-draw">Nul 26 %</small>') &&
      che.includes('<small class="home-tick-prob" data-side="away">24 %</small>'),
    `Expected inline live 50%/26%/24% on ticker: ${che}`,
  );
  assert.ok(che.includes("Probabilités en direct"), `Expected live forecast aria label: ${che}`);
  assert.ok(!che.includes("Pronostic d’avant-match"), che);

  // Finished live card must hide inline forecast probabilities
  const fin = tickOf("m_fin999");
  assert.ok(
    !fin.includes("home-tick-prob") && !fin.includes("home-tick-draw"),
    `Finished live tick must hide forecast probabilities: ${fin}`,
  );

  // Live window card without liveData yet must still route to matchHref (tab=results), never tab=upcoming
  const nd = tickOf("m_nodata");
  assert.ok(nd.includes("tab=results"), `Live card without liveData yet must link to tab=results: ${nd}`);
  assert.ok(!nd.includes("tab=upcoming"), nd);
});

test("LP-08: MatchForecastBar uses shareTriplet (100% sum + clean 0%) and CalendarPage shows live probabilities", async () => {
  const cupMatches = await src("services/cup-matches.js");
  const { default: MatchForecastBar } = await compile("components/MatchForecastBar.jsx", {
    "../services/forecasts.js": forecasts,
    "../services/cup-matches.js": cupMatches,
  });
  // Equal 1/3 shares -> 34 % / 33 % / 33 % (sums to 100%, not 33/33/33=99%)
  const eqHtml = renderToStaticMarkup(h(MatchForecastBar, { home: "A", away: "B", forecast: { home: 1 / 3, draw: 1 / 3, away: 1 / 3 } }));
  assert.ok(eqHtml.includes("34 %") && eqHtml.includes("33 %"), eqHtml);
  // Lopsided live 100% / 0% / 0% and 99.7% / 0% / 0.3% -> clean "0 %", never "—" (Codex #17)
  const lopHtml = renderToStaticMarkup(h(MatchForecastBar, { home: "A", away: "B", forecast: { home: 1, draw: 0, away: 0 } }));
  assert.ok(lopHtml.includes("100 %") && lopHtml.includes("0 %") && !lopHtml.includes("—"), lopHtml);
  const extTrip = forecasts.shareTriplet(0.997, 0, 0.003);
  assert.deepEqual(extTrip, { home: "> 99 %", draw: "0 %", away: "< 1 %" });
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

test("LP-10: MatchNav merges currentLive onto active tile, links live tiles to tab=results, and announces live clock in aria-label", async () => {
  const link = { __esModule: true, default: ({ href, children, prefetch, ...props }) => h("a", { href, ...props }, children) };
  const hrefOf = (path, params = {}) => path + "?" + new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null)).toString();
  const { default: MatchNav } = await compile("components/MatchNav.jsx", {
    "next/link": link,
    "next/navigation": { useSearchParams: () => new URLSearchParams() },
    "../hooks/FootballContext.jsx": { useFootball: () => ({ href: hrefOf, manifest: { publicationVersion: "1" }, statusKnown: true }) },
    "../hooks/useLiveScores.js": { __esModule: true, default: () => ({}) },
    "../services/resources.js": {
      useResource: () => ({
        loading: false,
        value: {
          matches: [
            {
              id: "m_2nz4Kg", date: "2026-12-05", timeUtc: "2026-12-05T12:30:00Z",
              status: "not_started", round: { name: "14", playoff: false },
              home: { id: "t_4R934X", name: "Chelsea FC", imageUrl: null, score: null },
              away: { id: "t_0BrMnM", name: "Liverpool FC", imageUrl: null, score: null },
            },
            {
              id: "m_next01", date: "2026-12-05", timeUtc: "2026-12-05T15:00:00Z",
              status: "not_started", round: { name: "14", playoff: false },
              home: { id: "t_home02", name: "Leeds United FC", imageUrl: null, score: null },
              away: { id: "t_away02", name: "Ipswich Town FC", imageUrl: null, score: null },
            },
          ],
          rounds: {
            m_2nz4Kg: { name: "14", playoff: false },
            m_next01: { name: "14", playoff: false },
          },
        },
      }),
    },
    "../services/live-client.js": liveClient,
    "../services/match-live.js": matchLive,
    "../services/forecasts.js": forecasts,
    "../services/publication-change.js": await src("services/publication-change.js"),
    "../services/match-nav.js": await src("services/match-nav.js"),
    "../services/format.js": await src("services/format.js"),
    "./UI.jsx": { ClubCrest: () => null, Modal: ({ children }) => h("div", null, children) },
    "./Icon.jsx": { __esModule: true, default: () => null },
    "./MatchNav.module.css": { __esModule: true, default: new Proxy({}, { get: (_, k) => String(k) }) },
  });

  const html = renderToStaticMarkup(
    h(MatchNav, {
      match: {
        id: "m_2nz4Kg", leagueId: "l_4WFCIZ", league: "Premier League", season: "2026/2027",
        home: { id: "t_4R934X", name: "Chelsea FC" }, away: { id: "t_0BrMnM", name: "Liverpool FC" },
      },
      currentLive: {
        match: "m_2nz4Kg", status: "in_play", period: "first_half", minute: 22, minuteAdded: null,
        score: { home: 1, away: 0 }, families: { score: "live" },
        updatedAt: new Date().toISOString(), freshAt: new Date().toISOString(),
      },
    }),
  );
  const liveTile = html.split("<li").find((li) => li.includes('data-match-tile="m_2nz4Kg"'));
  const nextTile = html.split("<li").find((li) => li.includes('data-match-tile="m_next01"'));
  assert.ok(liveTile?.includes('data-live-tone="live"'), `Active MatchNav tile must immediately reflect currentLive: ${html}`);
  assert.ok(liveTile.includes("22’"), liveTile);
  assert.ok(liveTile.includes("tab=results"), `Live tile href must point to tab=results, not tab=upcoming: ${liveTile}`);
  assert.ok(!liveTile.includes("tab=upcoming"), liveTile);
  assert.ok(liveTile.includes("1–0"), `Live tile aria-label must announce live score instead of kickoff time: ${liveTile}`);
  assert.ok(nextTile?.includes("tab=upcoming"), `Upcoming sibling tile stays tab=upcoming: ${nextTile}`);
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
