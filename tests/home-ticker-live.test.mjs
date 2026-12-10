// Live score and match clock on « En direct » cards in the Overview (« Vue d'ensemble ») ticker (GH #386 / VI-204).
// Written FIRST (RED before implementation) per AGENTS.md testing discipline.
//
// Failure modes and expected outcomes:
//  L1 Active in_play live feed (`minute`, `minuteAdded`, finite `score.{home,away}`) -> `data-live-tone="live"`,
//     pulsing live dot (`.home-tick-dot`), clock (`67’`, `90+2’`), tabular scores (`<b>2</b>`, `<b>1</b>`),
//     no `.is-lost`, pre-match forecast preserved in foot, and match link opens `matchHref` (results/live view).
//  L2 Half-time (`status: "half_time"`, finite score) -> `data-live-tone="pause"`, static gold dot,
//     localized « Mi-temps », scores displayed, no `.is-lost`.
//  L3 Penalties (`period: "penalties"`, finite score) -> `data-live-tone="live"`, live dot, localized « TAB » / « PEN »,
//     scores displayed.
//  L4 Missing / unavailable / scheduled / null-score feed (`null`, `status: "scheduled"`, `score: null`,
//     `score: { home: null, away: null }`) -> `data-live-tone="live"`, pulsing dot, « En direct » (or clock),
//     NEVER a fake `0–0` and NEVER stale `fixture.score_home` (`<b>` absent), no `.is-lost`.
//  L5 Provisional end (`status: "finished"` or `status: "abandoned"`, including when `families.score === "core"`
//     before `/api/read/home` refreshes) -> `data-live-tone="over"`, NO dot, « Terminé » / « Arrêté », scores if finite,
//     and `.is-lost` on the losing side for `finished` (never on draws or `abandoned`).
//  L6 Upcoming tick (`m.tick === "upcoming"`) -> calls `useLiveMatch(id, false)`, zero `data-live-tone`, zero dot,
//     kick-off time, zero `<b>` score, keeps `fixtureHref`.
import test from "node:test";
import assert from "node:assert/strict";
import { React, compile, renderToStaticMarkup, src } from "./support/render-component.mjs";
import { liveTickState } from "../dashboard/frontend/src/services/match-live.js";
import fr from "../dashboard/frontend/src/i18n/messages/fr.js";
import en from "../dashboard/frontend/src/i18n/messages/en.js";
import es from "../dashboard/frontend/src/i18n/messages/es.js";

const h = React.createElement;
const at = (iso) => Date.parse(iso);
const NOW = at("2026-12-04T20:15:00Z");
const WINDOW = { start: "2026-12-03", end: "2026-12-07" };
const UCL = "l_0bfbkO", L1 = "l_3FJFUl";
const parisDay = (ms) => new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Paris" }).format(new Date(ms));

const makeT = (dict) => (key, params = {}) =>
  String(dict[key] || key).replace(/\{(\w+)\}/g, (_, k) => String(params[k] ?? ""));

const entry = (id, timeUtc, { league = UCL, weight = 5, status = "in_play", score = null, forecast = null } = {}) => ({
  fixture: {
    id,
    season: "2026/2027",
    date: timeUtc.slice(0, 10),
    time_utc: timeUtc,
    status,
    round_name: "6",
    home_team: { id: `t_${id}h`, name: `${id} Home`, image_url: null },
    away_team: { id: `t_${id}a`, name: `${id} Away`, image_url: null },
    league: { id: league, name: league === UCL ? "UEFA Champions League" : "Ligue 1" },
    score_home: score ? score[0] : null,
    score_away: score ? score[1] : null,
  },
  time: at(timeUtc),
  day: parisDay(at(timeUtc)),
  weight,
  forecast,
});

const FORECAST = { home: 0.46, draw: 0.26, away: 0.28 };
const COMPETITIONS = new Map([
  [UCL, { id: UCL, name: "UEFA Champions League" }],
  [L1, { id: L1, name: "Ligue 1" }],
]);
const PERIOD = { start: "2026-12-01", end: "2026-12-07", current: true };

// Pure state-mapping tests (L1..L6 + i18n)
test("L1-L6 liveTickState pure state mapping across all live, pause, fallback, over, and upcoming states", () => {
  const tFr = makeT(fr);
  const tEn = makeT(en);
  const tEs = makeT(es);
  assert.equal(typeof liveTickState, "function", "match-live.js must export liveTickState");

  // L1: in_play with minute + added time + score
  const s1 = liveTickState(
    { status: "in_play", period: "second_half", minute: 90, minuteAdded: 2, score: { home: 2, away: 1 }, families: { score: "live" } },
    { isLive: true, kickoffText: "21:00", t: tFr },
  );
  assert.deepEqual(s1, { tone: "live", showDot: true, clock: "90+2’", scores: [2, 1], isOver: false });

  // L2: half_time with score (FR + EN + ES)
  const s2Fr = liveTickState(
    { status: "half_time", minute: 45, score: { home: 1, away: 1 }, families: { score: "live" } },
    { isLive: true, kickoffText: "21:00", t: tFr },
  );
  assert.deepEqual(s2Fr, { tone: "pause", showDot: true, clock: "Mi-temps", scores: [1, 1], isOver: false });
  const s2En = liveTickState(
    { status: "half_time", minute: 45, score: { home: 1, away: 1 }, families: { score: "live" } },
    { isLive: true, kickoffText: "21:00", t: tEn },
  );
  assert.deepEqual(s2En, { tone: "pause", showDot: true, clock: "HT", scores: [1, 1], isOver: false });
  const s2Es = liveTickState(
    { status: "half_time", minute: 45, score: { home: 1, away: 1 }, families: { score: "live" } },
    { isLive: true, kickoffText: "21:00", t: tEs },
  );
  assert.deepEqual(s2Es, { tone: "pause", showDot: true, clock: "Descanso", scores: [1, 1], isOver: false });

  // L3: penalties
  const s3 = liveTickState(
    { status: "in_play", period: "penalties", minute: 120, score: { home: 2, away: 2 }, families: { score: "live" } },
    { isLive: true, kickoffText: "21:00", t: tFr },
  );
  assert.deepEqual(s3, { tone: "live", showDot: true, clock: "TAB", scores: [2, 2], isOver: false });

  // L4: null / scheduled / null-score fallback (NEVER fake 0-0)
  for (const bad of [
    null,
    undefined,
    { status: "scheduled", score: { home: 0, away: 0 } },
    { status: "in_play", minute: null, score: null },
  ]) {
    const sf = liveTickState(bad, { isLive: true, kickoffText: "21:00", t: tFr });
    assert.deepEqual(sf, { tone: "live", showDot: true, clock: "En direct", scores: null, isOver: false });
  }
  const sNoScore = liveTickState(
    { status: "in_play", minute: 12, score: { home: null, away: null } },
    { isLive: true, kickoffText: "21:00", t: tFr },
  );
  assert.deepEqual(sNoScore, { tone: "live", showDot: true, clock: "12’", scores: null, isOver: false });

  // L5: finished (provisional & core takeover) and abandoned
  for (const fam of ["live", "core"]) {
    const sFin = liveTickState(
      { status: "finished", score: { home: 3, away: 1 }, families: { score: fam } },
      { isLive: true, kickoffText: "21:00", t: tFr },
    );
    assert.deepEqual(sFin, { tone: "over", showDot: false, clock: "Terminé", scores: [3, 1], isOver: true });
  }
  const sAb = liveTickState(
    { status: "abandoned", score: { home: 1, away: 0 }, families: { score: "live" } },
    { isLive: true, kickoffText: "21:00", t: tFr },
  );
  assert.deepEqual(sAb, { tone: "over", showDot: false, clock: "Arrêté", scores: [1, 0], isOver: false });

  // L6: upcoming
  const sUp = liveTickState(
    { status: "in_play", minute: 10, score: { home: 1, away: 0 } },
    { isLive: false, kickoffText: "21:00", t: tFr },
  );
  assert.deepEqual(sUp, { tone: null, showDot: false, clock: "21:00", scores: null, isOver: false });

  // L7 (Auditor R1 P1-2): genuine 0-0, terminal states with core takeover / null score, suspended, and malformed numbers
  assert.deepEqual(
    liveTickState(
      { status: "in_play", minute: 0, minuteAdded: 0, score: { home: 0, away: 0 }, families: { score: "live" } },
      { isLive: true, kickoffText: "21:00", t: tFr },
    ),
    { tone: "live", showDot: true, clock: "0’", scores: [0, 0], isOver: false },
  );
  assert.deepEqual(
    liveTickState(
      { status: "finished", score: null, families: { score: "core" } },
      { isLive: true, kickoffText: "21:00", t: tFr },
    ),
    { tone: "over", showDot: false, clock: "Terminé", scores: null, isOver: true },
  );
  assert.deepEqual(
    liveTickState(
      { status: "abandoned", score: { home: 1, away: 0 }, families: { score: "core" } },
      { isLive: true, kickoffText: "21:00", t: tFr },
    ),
    { tone: "over", showDot: false, clock: "Arrêté", scores: [1, 0], isOver: false },
  );
  assert.deepEqual(
    liveTickState(
      { status: "suspended", minute: 62, score: { home: 1, away: 0 }, families: { score: "live" } },
      { isLive: true, kickoffText: "21:00", t: tFr },
    ),
    { tone: "pause", showDot: true, clock: "62’", scores: [1, 0], isOver: false },
  );
  for (const badMin of [NaN, -5, "", "67", 45.5]) {
    assert.deepEqual(
      liveTickState(
        { status: "in_play", minute: badMin, score: { home: 1, away: 0 } },
        { isLive: true, kickoffText: "21:00", t: tFr },
      ),
      { tone: "live", showDot: true, clock: "En direct", scores: [1, 0], isOver: false },
    );
  }
  for (const badAdd of [-2, "0", 1.5, NaN]) {
    assert.equal(
      liveTickState(
        { status: "in_play", minute: 45, minuteAdded: badAdd, score: { home: 1, away: 0 } },
        { isLive: true, kickoffText: "21:00", t: tFr },
      ).clock,
      "45’",
    );
  }
  for (const badScore of [{ home: -1, away: 2 }, { home: 1.5, away: 2 }, { home: "2", away: 1 }, { home: 1, away: null }]) {
    assert.equal(
      liveTickState(
        { status: "in_play", minute: 20, score: badScore },
        { isLive: true, kickoffText: "21:00", t: tFr },
      ).scores,
      null,
    );
  }
});

// Component render tests with mock useLiveMatch
const hookCalls = [];
const liveById = new Map();

const link = { __esModule: true, default: ({ href, children, prefetch, ...props }) => h("a", { href, ...props }, children) };
const fixtures = await src("services/fixtures.js");
const homeCommon = await compile("components/HomeCommon.jsx", { "../services/fixtures.js": fixtures });
const hrefOf = (path, params = {}) => path + "?" + new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null)).toString();
const matchLiveMod = await src("services/match-live.js");
const matchday = await compile("components/HomeMatchday.jsx", {
  "next/link": link,
  "./Icon.jsx": { __esModule: true, default: () => null },
  "./PhoneFold.jsx": { PhoneFoldToggle: () => null, usePhoneFold: () => ({}) },
  "./UI.jsx": { Media: ({ name }) => h("span", { className: "crest", "data-media": name }) },
  "./NationalFlag.jsx": { __esModule: true, default: ({ name }) => h("span", { className: "national-flag" }, name) },
  "../services/national-flags.js": { nationalTeamLabel: (name) => name },
  "./Hint.jsx": { Term: ({ children }) => children },
  "../hooks/FootballContext.jsx": { useFootball: () => ({ href: hrefOf }) },
  "../hooks/useCrestColours.js": { __esModule: true, default: () => ({}) },
  "../hooks/useLiveMatch.js": {
    __esModule: true,
    default: (id, enabled) => {
      hookCalls.push([id, Boolean(enabled)]);
      return enabled ? (liveById.get(id) ?? null) : null;
    },
  },
  "../services/match-live.js": matchLiveMod,
  "../services/forecasts.js": await src("services/forecasts.js"),
  "../services/resources.js": { json: async () => null, useResource: () => ({}) },
  "../services/format.js": await src("services/format.js"),
  "../services/fixtures.js": fixtures,
  "../services/home-insights.js": await src("services/home-insights.js"),
  "./HomeCommon.jsx": homeCommon,
});

const { HomeTicker } = matchday;
const tickOf = (html, id) =>
  html.slice(0, html.indexOf("</nav>")).split('<div class="home-tick"').slice(1).find((t) => t.includes(`id=${id}`));

test("L1-L6 HomeTicker ComingTick renders live score/clock, pause, fallback without fake 0-0, provisional finished with is-lost, and leaves upcoming unsubscribed", () => {
  hookCalls.length = 0;
  liveById.clear();
  liveById.set("m_live1", { status: "in_play", period: "second_half", minute: 67, minuteAdded: null, score: { home: 2, away: 1 }, families: { score: "live" } });
  liveById.set("m_ht1", { status: "half_time", minute: 45, score: { home: 1, away: 1 }, families: { score: "live" } });
  liveById.set("m_fin1", { status: "finished", minute: 90, score: { home: 3, away: 1 }, families: { score: "live" } });
  // m_fall1 intentionally absent -> null (404 / feed off)

  const billboard = [
    entry("m_live1", "2026-12-04T19:00:00Z", { status: "in_play", forecast: FORECAST, weight: 9 }),
    entry("m_ht1", "2026-12-04T19:15:00Z", { status: "in_play", forecast: FORECAST, weight: 8 }),
    entry("m_fall1", "2026-12-04T19:30:00Z", { status: "not_started", score: [4, 4], forecast: FORECAST, weight: 7 }),
    entry("m_fin1", "2026-12-04T18:00:00Z", { status: "in_play", forecast: FORECAST, weight: 6 }),
    entry("m_up1", "2026-12-04T21:00:00Z", { status: "not_started", score: [2, 0], forecast: FORECAST, weight: 5 }),
  ];

  const html = renderToStaticMarkup(
    h(HomeTicker, {
      results: [],
      internationals: [],
      ranks: new Map(),
      competitions: COMPETITIONS,
      period: PERIOD,
      now: NOW,
      upcoming: { billboard, window: WINDOW },
    }),
  );

  // L6: upcoming MUST pass enabled=false to useLiveMatch; live ticks MUST pass enabled=true
  assert.deepEqual(
    hookCalls.find(([id]) => id === "m_up1"),
    ["m_up1", false],
    "Upcoming tick must NEVER subscribe to live updates",
  );
  for (const lid of ["m_live1", "m_ht1", "m_fall1", "m_fin1"]) {
    assert.deepEqual(hookCalls.find(([id]) => id === lid), [lid, true], `${lid} must subscribe`);
  }

  // L1: in_play card shows live tone, pulsing dot, 67’, scores 2 & 1, inline forecast, NO is-lost, matchHref link
  const liveTick = tickOf(html, "m_live1");
  assert.ok(liveTick.includes('data-live-tone="live"'), liveTick);
  assert.ok(liveTick.includes('class="home-tick-dot"'), liveTick);
  assert.ok(liveTick.includes("67’"), liveTick);
  assert.ok(liveTick.includes("<span>m_live1 Home</span></a><small class=\"home-tick-prob\" data-side=\"home\">46 %</small><b>2</b>"), liveTick);
  assert.ok(liveTick.includes("<span>m_live1 Away</span></a><small class=\"home-tick-prob\" data-side=\"away\">28 %</small><b>1</b>"), liveTick);
  assert.ok(liveTick.includes('<small class="home-tick-draw">Nul 26 %</small>'), liveTick);
  assert.ok(!liveTick.includes("is-lost"), liveTick);
  assert.ok(!liveTick.includes("home-tick-foot"), liveTick);
  assert.ok(liveTick.includes("tab=results"), liveTick);

  // L2: half_time card shows pause tone, dot, Mi-temps, scores 1 & 1, NO is-lost
  const htTick = tickOf(html, "m_ht1");
  assert.ok(htTick.includes('data-live-tone="pause"'), htTick);
  assert.ok(htTick.includes('class="home-tick-dot"'), htTick);
  assert.ok(htTick.includes("Mi-temps"), htTick);
  assert.ok(htTick.includes('<span>m_ht1 Home</span></a><small class="home-tick-prob" data-side="home">46 %</small><b>1</b>'), htTick);
  assert.ok(htTick.includes('<span>m_ht1 Away</span></a><small class="home-tick-prob" data-side="away">28 %</small><b>1</b>'), htTick);
  assert.ok(!htTick.includes("is-lost"), htTick);

  // L4: fallback card (null feed, even when cached fixture has score=[4,4]) shows dot + En direct + ZERO <b>!
  const fallTick = tickOf(html, "m_fall1");
  assert.ok(fallTick.includes('data-live-tone="live"'), fallTick);
  assert.ok(fallTick.includes('class="home-tick-dot"'), fallTick);
  assert.ok(fallTick.includes("En direct"), fallTick);
  assert.ok(!fallTick.includes("<b>"), `Fallback must never show fake or cached fixture score: ${fallTick}`);
  assert.ok(!fallTick.includes("is-lost"), fallTick);

  // L5: provisional finished card shows over tone, NO dot, Terminé, scores 3 & 1, NO forecast probs, and .is-lost on losing away side!
  const finTick = tickOf(html, "m_fin1");
  assert.ok(finTick.includes('data-live-tone="over"'), finTick);
  assert.ok(!finTick.includes('class="home-tick-dot"'), finTick);
  assert.ok(finTick.includes("Terminé"), finTick);
  assert.ok(!finTick.includes("home-tick-prob") && !finTick.includes("home-tick-draw"), finTick);
  assert.ok(finTick.includes('class="home-tick-team"><a href="/clubs/?id=t_m_fin1h" class="home-tick-club"><span class="crest" data-media="m_fin1 Home"></span><span>m_fin1 Home</span></a><b>3</b>'), finTick);
  assert.ok(finTick.includes('class="home-tick-team is-lost"><a href="/clubs/?id=t_m_fin1a" class="home-tick-club"><span class="crest" data-media="m_fin1 Away"></span><span>m_fin1 Away</span></a><b>1</b>'), finTick);

  // L6: upcoming card has NO live tone, NO dot, NO <b>, shows Paris kickoff 22:00, links to fixtureHref
  const upTick = tickOf(html, "m_up1");
  assert.ok(!upTick.includes("data-live-tone"), upTick);
  assert.ok(!upTick.includes('class="home-tick-dot"'), upTick);
  assert.ok(!upTick.includes("<b>"), upTick);
  assert.ok(upTick.includes("<span>22:00</span>"), upTick);
  assert.ok(upTick.includes("tab=upcoming"), upTick);

  // L7 (Auditor R1 P1-1 & P2): in_play fixture with NaN time must NOT crash, live-without-score opens matchHref,
  // and .home-tick-top carries an explicit accessible aria-label announcing live state + teams!
  assert.ok(
    liveTick.includes('aria-label="LDC — m_live1 Home – m_live1 Away, En direct 67’ — Pronostic d’avant-match : m_live1 Home 46 %, nul 26 %, m_live1 Away 28 %"'),
    `Expected accessible live aria-label on .home-tick-top: ${liveTick}`,
  );
  liveById.set("m_nan1", { status: "in_play", minute: 12, score: null, families: { score: "live" } });
  const nanEntry = {
    ...entry("m_nan1", "2026-12-04T19:00:00Z", { status: "not_started", weight: 4 }),
    fixture: { ...entry("m_nan1", "2026-12-04T19:00:00Z", { status: "in_play" }).fixture, time_utc: null },
    time: NaN,
    day: "2026-12-04",
  };
  const htmlNan = renderToStaticMarkup(
    h(HomeTicker, {
      results: [],
      internationals: [],
      ranks: new Map(),
      competitions: COMPETITIONS,
      period: PERIOD,
      now: NOW,
      upcoming: { billboard: [nanEntry], window: WINDOW },
    }),
  );
  const nanTick = tickOf(htmlNan, "m_nan1");
  assert.ok(nanTick.includes("12’"), nanTick);
  assert.ok(nanTick.includes("tab=results"), `Active live feed without scores must still open matchHref: ${nanTick}`);
});
