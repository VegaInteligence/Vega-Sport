// Failing-first regression suite for GH #409 / VI-213:
// See docs/FAILURE_MODES_GH409_BUG_HUNT_SWEEP.md for documented failure modes BH-01..BH-09.
import test from "node:test";
import assert from "node:assert/strict";
import { React, compile, renderToStaticMarkup, src } from "./support/render-component.mjs";
import * as matchNav from "../dashboard/frontend/src/services/match-nav.js";
import * as matchdays from "../dashboard/frontend/src/services/competition-matchdays.js";
import * as homeUpcoming from "../dashboard/frontend/src/services/home-upcoming.js";
import * as homeInsights from "../dashboard/frontend/src/services/home-insights.js";
import * as matchLive from "../dashboard/frontend/src/services/match-live.js";
import * as knockout from "../dashboard/frontend/src/services/knockout-bracket.js";
import * as detailsClient from "../dashboard/frontend/src/i18n/details-client.js";
import * as fixturePages from "../dashboard/frontend/src/services/fixture-pages.js";
import detailsFr from "../dashboard/frontend/src/i18n/details-fr.js";
import fr from "../dashboard/frontend/src/i18n/messages/fr.js";

const h = React.createElement;
const tFr = (key, vars) => {
  const raw = fr[key] ?? key;
  return vars ? raw.replace(/\{([a-zA-Z0-9_]+)\}/g, (_, k) => String(vars[k] ?? "")) : raw;
};
const tdFr = (key, vars) => detailsClient.translateDetail(detailsFr, key, vars);

const INPLAY_MODEL = {
  profile: [0.1347, 0.141, 0.1556, 0.1836, 0.1601, 0.1653, 0.0597],
  down: 0.5642,
  up: 1.5727,
  ahead: 0.95,
  behind: 1.05,
  rho: -0.03,
};

// ===== BH-01 & BH-09: CalendarPage past 4.5h provisional final score, scheduled non-live, 1re journée, truncated week active day count =====
test("BH-01 & BH-09: CalendarPage retains provisional finished score past 4.5h, excludes scheduled from live, renders 1re journée & active day count", async () => {
  const calendarWeek = await src("services/calendar-week.js");
  const forecasts = await src("services/forecasts.js");
  const fixtures = await src("services/fixtures.js");
  const liveClient = await src("services/live-client.js");
  const compId = await src("services/competition-identity.js");
  const compSel = await src("services/competition-selector.js");
  const prefEff = await src("services/preference-effects.js");
  const i18nEngine = await src("i18n/engine.js");

  const NOW = Date.parse("2026-12-05T20:30:00Z"); // 21:30 Paris
  const KO_5H = "2026-12-05T15:00:00Z"; // 16:00 Paris (KO + 5h30 > 4.5h!)
  const KO_LIVE = "2026-12-05T20:00:00Z"; // 21:00 Paris (in live window)

  const staleFixture = {
    id: "m_prov5h",
    season: "2026/2027",
    date: "2026-12-05",
    time_utc: KO_5H,
    status: "not_started",
    round_name: "1",
    home_team: { id: "t_a", name: "Club Alpha", image_url: null },
    away_team: { id: "t_b", name: "Club Beta", image_url: null },
    league: { id: "l_4WFCIZ", name: "Premier League", country: "ENG" },
    score_home: null,
    score_away: null,
  };
  const schedFixture = {
    id: "m_sched1",
    season: "2026/2027",
    date: "2026-12-05",
    time_utc: KO_LIVE,
    status: "not_started",
    round_name: "1",
    home_team: { id: "t_c", name: "Club Gamma", image_url: null },
    away_team: { id: "t_d", name: "Club Delta", image_url: null },
    league: { id: "l_4WFCIZ", name: "Premier League", country: "ENG" },
    score_home: null,
    score_away: null,
  };

  let requestedLiveIds = [];
  const origNow = Date.now;
  Date.now = () => NOW;
  try {
    const { default: CalendarPage } = await compile("components/CalendarPage.jsx", {
      "../calendar.css": {},
      "next/link": { __esModule: true, default: ({ href, children, prefetch, scroll, ...p }) => h("a", { href, ...p }, children) },
      "next/navigation": { useSearchParams: () => new URLSearchParams("day=2026-12-05") },
      "../hooks/FootballContext.jsx": {
        useFootball: () => ({
          season: "2026/2027",
          focus: "all",
          filters: { league: "all", query: "" },
          manifest: {
            publicationVersion: "1",
            inplayModel: INPLAY_MODEL,
            seasons: [{ id: "2026/2027", chunks: [{ meta: { startDate: "2026-08-01", endDate: "2027-05-31" } }] }],
          },
          competitions: [{ id: "l_4WFCIZ", name: "Premier League", country: "ENG" }],
          allCompetitions: [{ id: "l_4WFCIZ", name: "Premier League", country: "ENG" }],
          data: { competitions: [] },
          catalog: [],
          preferences: { favoriteLeagueIds: [] },
          href: (p, q = {}) => p + "?" + new URLSearchParams(Object.entries(q).filter(([, v]) => v != null && v !== "")).toString(),
          changeSeason: () => {},
          changeFocus: () => {},
          setFilters: () => {},
        }),
      },
      "../hooks/useFavourites.js": { __esModule: true, default: () => ({ clubs: new Set() }) },
      "../hooks/useLiveScores.js": {
        __esModule: true,
        default: (ids, enabled) => {
          requestedLiveIds = enabled ? [...ids] : [];
          return enabled
            ? {
                m_prov5h: {
                  match: "m_prov5h",
                  status: "finished",
                  provisional: true,
                  score: { home: 2, away: 1 },
                  families: { score: "live" },
                },
                m_sched1: {
                  match: "m_sched1",
                  status: "scheduled",
                  score: { home: null, away: null },
                  families: { score: "live" },
                },
              }
            : {};
        },
      },
      "../hooks/usePreselect.js": { recordPreselectionChange: () => {} },
      "../services/match-live.js": matchLive,
      "../services/forecasts.js": forecasts,
      "../services/live-client.js": liveClient,
      "../services/resources.js": {
        useResource: (key) => {
          if (key.startsWith("calendar-week:")) {
            // Simulate a truncated week cut off at 2026-12-04 (complete: false, last: "2026-12-04")
            return { value: { matches: [], complete: false, last: "2026-12-04" }, loading: false };
          }
          if (key.startsWith("calendar-day:")) {
            return { value: { matches: [staleFixture, schedFixture], complete: true, last: "2026-12-05" }, loading: false };
          }
          return { value: null, loading: false };
        },
      },
      "../services/competition-identity.js": compId,
      "../services/competition-selector.js": compSel,
      "../services/preference-effects.js": prefEff,
      "../services/fixtures.js": fixtures,
      "../services/calendar-week.js": calendarWeek,
      "./Icon.jsx": { __esModule: true, default: () => null },
      "./UI.jsx": { Media: () => null },
      "./MatchForecastBar.jsx": { __esModule: true, default: () => null },
      "./SeasonSelect.jsx": { __esModule: true, default: () => null },
      "./CompetitionPicker.jsx": { CompetitionPicker: () => null, EUROPE_SCOPE: "europe" },
      "./ResearchUI.jsx": { ResearchLists: () => null },
      "../hooks/useFantasySquads.js": { __esModule: true, default: () => ({ hasFantasyPlayers: false, badgesForFixture: () => null }) },
      "./FantasyBadge.jsx": { FixtureFantasyBadges: () => null },
      "./CalendarSkeleton.jsx": { CalendarBodySkeleton: () => null },
      "../i18n/I18nProvider.jsx": { useI18n: () => ({ lang: "fr", t: tFr }) },
      "../i18n/engine.js": i18nEngine,
      "../i18n/countries.js": { localizeCountry: (c) => c },
    });

    const html = renderToStaticMarkup(h(CalendarPage, {}));
    // BH-01a: m_prov5h must be included in liveCandidateIds AND render "2 – 1" with data-state="over" past 4.5h!
    assert.ok(requestedLiveIds.includes("m_prov5h"), `m_prov5h past 4.5h must be in liveCandidateIds, got ${JSON.stringify(requestedLiveIds)}`);
    const rowProv = html.split('data-fixture-id="m_prov5h"')[1]?.split("</a>")[0] || "";
    assert.ok(rowProv.includes("2 – 1"), `m_prov5h past 4.5h must retain 2 – 1 score, got: ${rowProv}`);
    assert.ok(rowProv.includes('data-state="over"'), `m_prov5h past 4.5h must render data-state="over", got: ${rowProv}`);

    // BH-02c: m_sched1 (status: "scheduled") must NOT be counted as live (no "1 en direct", no live filter button)
    assert.ok(!html.includes("data-live-filter"), `scheduled match must NOT trigger live filter pill: ${html}`);

    // BH-09a: truncated week's active day pill (2026-12-05) must show "2 matchs" from dayRead instead of blank
    const todayPill = html.split('aria-current="date"')[1]?.split("</a>")[0] || "";
    assert.ok(todayPill.includes("2 matchs"), `Active day pill must display dayRead count "2 matchs" when week is truncated, got: ${todayPill}`);

    // BH-09b: French round 1 must say "1<sup>re</sup> journée", NEVER "1<sup>e</sup> journée"
    assert.ok(html.includes("1<sup>re</sup> journée"), `French round 1 must render 1re journée`);
    assert.ok(!html.includes("1<sup>e</sup> journée"), `French round 1 must NOT render 1e journée`);
  } finally {
    Date.now = origNow;
  }
});

// ===== BH-02: HomeTicker ComingTick hides static pre-match odds during live, and home-upcoming excludes postponed/canceled/abandoned/awarded =====
test("BH-02: Home ahead() excludes postponed/canceled/abandoned/awarded, and ComingTick hides static pre-match odds under live", async () => {
  const NOW = Date.parse("2026-12-05T15:00:00Z");
  const FUTURE = Date.parse("2026-12-05T18:00:00Z");
  for (const status of ["postponed", "canceled", "abandoned", "awarded"]) {
    const rec = {
      fixture: { id: `m_${status}`, status, home_team: { id: "t1", name: "A" }, away_team: { id: "t2", name: "B" } },
      time: FUTURE,
      day: "2026-12-05",
      weight: 99,
    };
    assert.equal(homeUpcoming.ahead(rec, NOW), false, `ahead() must be false for status=${status}`);
    assert.equal(homeInsights.tickState(rec, NOW), null, `tickState() must be null for status=${status}`);
    const picked = homeUpcoming.chooseUpcoming({ billboard: [rec], now: NOW });
    assert.equal(picked.length, 0, `chooseUpcoming must never promote ${status} fixture`);
  }

  // ComingTick: live card with liveData=null OR live score with missing rates must NOT display static pre-match odds
  const forecasts = await src("services/forecasts.js");
  const fixtures = await src("services/fixtures.js");
  const homeCommon = await compile("components/HomeCommon.jsx", { "../services/fixtures.js": fixtures });
  const liveById = new Map([
    [
      "m_norate",
      {
        match: "m_norate",
        status: "in_play",
        period: "second_half",
        minute: 70,
        score: { home: 3, away: 0 },
        families: { score: "live" },
      },
    ],
  ]);
  const { HomeTicker } = await compile("components/HomeMatchday.jsx", {
    "next/link": { __esModule: true, default: ({ href, children, prefetch, ...p }) => h("a", { href, ...p }, children) },
    "./Icon.jsx": { __esModule: true, default: () => null },
    "./PhoneFold.jsx": { PhoneFoldToggle: () => null, usePhoneFold: () => ({}) },
    "./UI.jsx": { Media: () => null },
    "./NationalFlag.jsx": { __esModule: true, default: () => null },
    "../services/national-flags.js": { nationalTeamLabel: (n) => n },
    "./Hint.jsx": { Term: ({ children }) => children },
    "../hooks/FootballContext.jsx": { useFootball: () => ({ href: (p, q) => p + "?" + new URLSearchParams(q).toString(), manifest: { inplayModel: INPLAY_MODEL } }) },
    "../hooks/useCrestColours.js": { __esModule: true, default: () => ({}) },
    "../hooks/useLiveMatch.js": { __esModule: true, default: (id, en) => (en ? (liveById.get(id) ?? null) : null) },
    "../services/match-live.js": matchLive,
    "../services/forecasts.js": forecasts,
    "../services/resources.js": { json: async () => null, useResource: () => ({}) },
    "../services/format.js": await src("services/format.js"),
    "../services/fixtures.js": fixtures,
    "../services/home-insights.js": homeInsights,
    "./HomeCommon.jsx": homeCommon,
    "../i18n/I18nProvider.jsx": { useI18n: () => ({ lang: "fr", t: tFr }) },
  });

  const PRE = { home: 0.25, draw: 0.25, away: 0.5 };
  const KICK = "2026-12-05T14:00:00Z";
  const makeRec = (id, rates) => ({
    fixture: {
      id,
      season: "2026/2027",
      date: "2026-12-05",
      time_utc: KICK,
      status: "not_started",
      home_team: { id: "t1", name: "Home FC" },
      away_team: { id: "t2", name: "Away FC" },
      league: { id: "l_4WFCIZ", name: "Premier League" },
      forecast: PRE,
      rates,
    },
    time: Date.parse(KICK),
    day: "2026-12-05",
    weight: 9,
    forecast: PRE,
    rates,
  });

  const html = renderToStaticMarkup(
    h(HomeTicker, {
      results: [],
      internationals: [],
      ranks: new Map(),
      competitions: new Map([["l_4WFCIZ", { id: "l_4WFCIZ", name: "Premier League" }]]),
      period: { start: "2026-12-01", end: "2026-12-07", current: true },
      now: NOW,
      upcoming: {
        billboard: [makeRec("m_norate", null), makeRec("m_nodata", { home: 1.1, away: 1.7 })],
        window: { start: "2026-12-04", end: "2026-12-08" },
      },
    }),
  );
  const tickOf = (id) => html.split('<div class="home-tick"').slice(1).find((s) => s.includes(`id=${id}`)) || "";
  // Live 3-0 score with inplayModel active and missing rates MUST hide stale static pre-match odds (Fable #6)
  assert.ok(
    !tickOf("m_norate").includes("home-tick-prob") && !tickOf("m_norate").includes("home-tick-draw"),
    `Live 3-0 ticker without rates must NOT show static pre-match odds: ${tickOf("m_norate")}`,
  );
  // Pre-score fallback (no live score yet) keeps F1 inline pre-match probabilities cleanly
  assert.ok(
    tickOf("m_nodata").includes('<small class="home-tick-prob" data-side="home">25 %</small>') &&
      tickOf("m_nodata").includes('<small class="home-tick-draw">Nul 25 %</small>') &&
      tickOf("m_nodata").includes('<small class="home-tick-prob" data-side="away">50 %</small>'),
    `Pre-score ticker preserves F1 inline pre-match probabilities: ${tickOf("m_nodata")}`,
  );
});

// ===== BH-03 & BH-01b: MatchNav active tile corrected score sync, core in_play past 4.5h, off-statuses, and liveFeed abandoned w/o kickoff =====
test("BH-03 & BH-01b: MatchNav syncs corrected finished score, drops stale red live badge on core in_play > 4.5h, shows postponed label; liveFeed omits kickoff on unplayed abandoned", async () => {
  // 1. liveFeed for pre-kickoff abandoned (null score, null minute, empty events) must NOT show "Coup d’envoi"
  const unplayedAb = {
    status: "abandoned",
    minute: null,
    period: null,
    score: { home: null, away: null },
    events: [],
    families: { score: "live" },
  };
  const feed = matchLive.liveFeed(unplayedAb, { home: { id: "t1" }, away: { id: "t2" } });
  assert.equal(feed.some((r) => r.marker === "kickoff"), false, `Pre-kickoff abandoned must NOT emit Coup d’envoi row: ${JSON.stringify(feed)}`);

  // 2. MatchNav tests
  const NOW = Date.parse("2026-12-05T20:30:00Z");
  const KO_5H = "2026-12-05T15:00:00Z";
  const liveClient = await src("services/live-client.js");
  const formatMod = await src("services/format.js");
  const fixturesMod = await src("services/fixtures.js");
  const origNow = Date.now;
  Date.now = () => NOW;
  try {
    let navLiveIds = [];
    const { default: MatchHead } = await compile("components/MatchNav.jsx", {
      "next/link": { __esModule: true, default: ({ href, children, prefetch, ...p }) => h("a", { href, ...p }, children) },
      "next/navigation": { useSearchParams: () => new URLSearchParams() },
      "../hooks/FootballContext.jsx": {
        useFootball: () => ({
          statusKnown: true,
          manifest: { publicationVersion: "1" },
          href: (p, q = {}) => p + "?" + new URLSearchParams(Object.entries(q).filter(([, v]) => v != null && v !== "")).toString(),
        }),
      },
      "../hooks/useLiveScores.js": {
        __esModule: true,
        default: (ids, enabled) => {
          navLiveIds = enabled ? [...ids] : [];
          return {
            m_prov5h: { match: "m_prov5h", status: "finished", provisional: true, score: { home: 3, away: 0 }, families: { score: "live" } },
          };
        },
      },
      "../services/live-client.js": liveClient,
      "../services/match-live.js": matchLive,
      "../services/forecasts.js": await src("services/forecasts.js"),
      "../services/match-nav.js": matchNav,
      "../services/format.js": formatMod,
      "../services/fixtures.js": fixturesMod,
      "../services/publication-change.js": { PUBLICATION_UNAVAILABLE: "PUB", isExplicitPublication: () => false },
      "../services/resources.js": {
        useResource: () => ({
          value: {
            matches: [
              // Active match cached with stale finished score 1-1 while authoritative match prop has corrected 2-1
              { id: "m_curr", date: "2026-12-05", timeUtc: KO_5H, status: "finished", round: { name: "14", playoff: false }, home: { id: "t1", name: "Club A", score: 1 }, away: { id: "t2", name: "Club B", score: 1 } },
              // Neighbour match core stuck in_play past 4.5h with NO feed entry -> must NOT show live red dot!
              { id: "m_stuck", date: "2026-12-05", timeUtc: KO_5H, status: "in_play", round: { name: "14", playoff: false }, home: { id: "t3", name: "Club C", score: 0 }, away: { id: "t4", name: "Club D", score: 0 } },
              // Neighbour match past 4.5h with finished provisional score 3-0 -> MUST retain 3-0!
              { id: "m_prov5h", date: "2026-12-05", timeUtc: KO_5H, status: "not_started", round: { name: "14", playoff: false }, home: { id: "t5", name: "Club E", score: null }, away: { id: "t6", name: "Club F", score: null } },
              // Postponed match -> must display Reporté
              { id: "m_post", date: "2026-12-06", timeUtc: "2026-12-06T15:00:00Z", status: "postponed", round: { name: "14", playoff: false }, home: { id: "t7", name: "Club G", score: null }, away: { id: "t8", name: "Club H", score: null } },
            ],
            rounds: {
              m_curr: { name: "14", playoff: false },
              m_stuck: { name: "14", playoff: false },
              m_prov5h: { name: "14", playoff: false },
              m_post: { name: "14", playoff: false },
            },
          },
          loading: false,
        }),
      },
      "./Icon.jsx": { __esModule: true, default: () => null },
      "./UI.jsx": { ClubCrest: () => null },
      "./MatchNav.module.css": new Proxy({}, { get: (_, k) => String(k) }),
      "../i18n/I18nProvider.jsx": { useI18n: () => ({ t: tFr, td: tdFr, locale: "fr-FR" }) },
      "../i18n/details-client.js": detailsClient,
    });

    const html = renderToStaticMarkup(
      h(MatchHead, {
        match: {
          id: "m_curr",
          leagueId: "l_4WFCIZ",
          season: "2026/2027",
          status: "finished",
          home: { id: "t1", name: "Club A", score: 2 },
          away: { id: "t2", name: "Club B", score: 1 },
        },
        competition: { id: "l_4WFCIZ", name: "Premier League" },
      }),
    );

    const tileOf = (id) => html.split(`data-match-tile="${id}"`)[1]?.split("</a>")[0] || "";
    // Astra #7: active tile must reflect corrected 2-1 score, not stale 1-1!
    assert.ok(tileOf("m_curr").includes("Club A 2–1 Club B"), `Active tile must reflect corrected 2-1 score: ${tileOf("m_curr")}`);
    // Fable #1: m_prov5h past 4.5h must be in liveTileIds and retain 3-0 Terminé
    assert.ok(navLiveIds.includes("m_prov5h"), `m_prov5h past 4.5h must be in liveTileIds: ${JSON.stringify(navLiveIds)}`);
    assert.ok(tileOf("m_prov5h").includes("Terminé") && tileOf("m_prov5h").includes(">3<"), `m_prov5h tile must retain Terminé 3-0: ${tileOf("m_prov5h")}`);
    // Fable #2: m_stuck (core in_play past 4.5h, no feed) must be queried AND must NOT show red data-live-tone="live"
    assert.ok(navLiveIds.includes("m_stuck"), `m_stuck (core in_play) must stay in liveTileIds: ${JSON.stringify(navLiveIds)}`);
    assert.ok(!tileOf("m_stuck").includes('data-live-tone="live"'), `Stuck core in_play past 4.5h with no feed must NOT show red live badge: ${tileOf("m_stuck")}`);
    // Fable #4: postponed tile must show Reporté
    assert.ok(tileOf("m_post").includes("Reporté"), `Postponed tile must show Reporté: ${tileOf("m_post")}`);
  } finally {
    Date.now = origNow;
  }
});

// ===== BH-04: MatchLink Paris date alignment (late UTC + rescheduled) + off-status + live score =====
test("BH-04: MatchLink aligns date in Paris timezone from time_utc, shows off-statuses, and renders live/provisional state", async () => {
  const formatMod = await src("services/format.js");
  const forecasts = await src("services/forecasts.js");
  const { MatchLink } = await compile("components/MatchLink.jsx", {
    "next/link": { __esModule: true, default: ({ href, children, prefetch, ...p }) => h("a", { href, ...p }, children) },
    "../hooks/FootballContext.jsx": {
      useFootball: () => ({
        manifest: { inplayModel: INPLAY_MODEL },
        client: { normalizedRemote: (m) => m },
        href: (p, q = {}) => p + "?" + new URLSearchParams(Object.entries(q).filter(([, v]) => v != null && v !== "")).toString(),
      }),
    },
    "../services/format.js": formatMod,
    "../services/national-flags.js": { nationalFlagCode: () => null, nationalTeamName: (n) => n },
    "../services/match-live.js": matchLive,
    "../services/forecasts.js": forecasts,
    "./Icon.jsx": { __esModule: true, default: () => null },
    "./NationalFlag.jsx": { __esModule: true, default: () => null },
    "./UI.jsx": { Media: () => null },
    "./MatchForecastBar.jsx": { __esModule: true, default: ({ forecast }) => h("span", { "data-forecast-live": String(Boolean(forecast?.isLive)) }) },
    "../i18n/I18nProvider.jsx": { useI18n: () => ({ lang: "fr", locale: "fr-FR", t: tFr, td: tdFr }) },
    "../i18n/details-client.js": detailsClient,
    "../i18n/countries.js": { localizeCountry: (c) => c },
  });

  // 1. Late UTC kickoff 2026-12-05T23:30:00Z -> MUST render 6 déc. 2026 (Paris), NOT 5 déc. 2026!
  const lateHtml = renderToStaticMarkup(
    h(MatchLink, {
      showKickoff: true,
      match: {
        id: "m_late01",
        date: "2026-12-05",
        time_utc: "2026-12-05T23:30:00Z",
        status: "not_started",
        home: { id: "t1", name: "Boca" },
        away: { id: "t2", name: "River" },
      },
    }),
  );
  assert.ok(lateHtml.includes("6 déc. 2026"), `Late UTC 23:30Z must render Paris date 6 déc. 2026, got: ${lateHtml}`);
  assert.ok(!lateHtml.includes("5 déc. 2026"), `Late UTC 23:30Z must NOT render stale UTC date 5 déc. 2026: ${lateHtml}`);

  // 2. Rescheduled LaLiga Espanyol–Celta (stale date 2026-12-14, time_utc 2026-12-13T14:00:00Z) -> 13 déc. 2026
  const reschHtml = renderToStaticMarkup(
    h(MatchLink, {
      showKickoff: true,
      match: {
        id: "m_0c0TBD",
        date: "2026-12-14",
        time_utc: "2026-12-13T14:00:00Z",
        status: "not_started",
        home: { id: "t1", name: "Espanyol" },
        away: { id: "t2", name: "Celta" },
      },
    }),
  );
  assert.ok(reschHtml.includes("13 déc. 2026"), `Rescheduled match must use time_utc date 13 déc. 2026, got: ${reschHtml}`);

  // 3. Postponed match -> must render Reporté, NOT "— – —"
  const postHtml = renderToStaticMarkup(
    h(MatchLink, {
      showKickoff: true,
      match: {
        id: "m_post01",
        date: "2026-12-05",
        time_utc: "2026-12-05T15:00:00Z",
        status: "postponed",
        home: { id: "t1", name: "A" },
        away: { id: "t2", name: "B" },
      },
    }),
  );
  assert.ok(postHtml.includes("Reporté"), `Postponed MatchLink must render Reporté, got: ${postHtml}`);
  assert.ok(!postHtml.includes("— – —"), `Postponed MatchLink must NOT render — – —: ${postHtml}`);

  // 4. Live match in Competition schedule -> renders live score 2 – 1 + minute, NO tab=upcoming, NO static pre-match bar!
  const liveFeedDoc = {
    match: "m_live01",
    status: "in_play",
    period: "first_half",
    minute: 28,
    score: { home: 2, away: 1 },
    families: { score: "live" },
  };
  const liveTick = matchLive.liveTickState(liveFeedDoc, {
    isLive: true,
    kickoffText: "21:00",
    t: tFr,
    now: Date.parse("2026-12-05T20:30:00Z"),
  });
  const liveOdds = forecasts.liveForecast(
    { home: 0.89, draw: 0.08, away: 0.03 },
    { home: 2.5, away: 0.4 },
    liveFeedDoc,
    INPLAY_MODEL,
    { now: Date.parse("2026-12-05T20:30:00Z") },
  );
  const liveHtml = renderToStaticMarkup(
    h(MatchLink, {
      showKickoff: true,
      liveTick,
      liveOdds,
      match: {
        id: "m_live01",
        date: "2026-12-05",
        time_utc: "2026-12-05T20:00:00Z",
        status: "not_started",
        forecast: { home: 0.89, draw: 0.08, away: 0.03 },
        rates: { home: 2.5, away: 0.4 },
        home: { id: "t1", name: "Barça" },
        away: { id: "t2", name: "Celta" },
      },
    }),
  );
  assert.ok(liveHtml.includes("2 – 1") && liveHtml.includes("28’"), `Live MatchLink must render score & clock: ${liveHtml}`);
  assert.ok(!liveHtml.includes("tab=upcoming"), `Live MatchLink must NOT link to tab=upcoming: ${liveHtml}`);
  assert.ok(liveHtml.includes('data-forecast-live="true"'), `Live MatchLink must render live forecast when isLive: ${liveHtml}`);
  assert.ok(!liveHtml.includes('data-forecast-live="false"'), `Live MatchLink must NOT render static pre-match forecast: ${liveHtml}`);
});

// ===== BH-05: UEFA Champions League mixed Qualifying + League Phase J1..J8 inference + anti-swap guard + Qualifications FR =====
test("BH-05: inferRounds infers UEFA League Phase J6..J8 alongside Qualifying, blocks postponed/reverse swap, and localizes Qualifying", () => {
  // 1. UEFA-style 36-club League Phase with Qualifying prefix (80 matches) + named J1..J5 (18 each) + unnamed J6..J8 (54 matches)
  const clubs = Array.from({ length: 36 }, (_, i) => ({ id: `t_u${i}`, name: `Club ${i}` }));
  const day = 86_400_000;
  const t0 = Date.parse("2026-09-15T19:00:00Z");
  const makeMatch = (id, hIdx, aIdx, ts, roundName) => ({
    id,
    date: new Date(ts).toISOString().slice(0, 10),
    timeUtc: new Date(ts).toISOString(),
    status: roundName ? "finished" : "not_started",
    home: clubs[hIdx],
    away: clubs[aIdx],
  });
  const roundMatches = [];
  const roundsMap = {};
  // Qualifying match in July involving two qualifying teams (some not in League Phase!)
  const q1 = {
    id: "m_q1",
    date: "2026-07-15",
    timeUtc: "2026-07-15T18:00:00Z",
    status: "finished",
    home: { id: "t_q_ext1", name: "Qual Ext 1" },
    away: { id: "t_q_ext2", name: "Qual Ext 2" },
  };
  roundMatches.push(q1);
  roundsMap[q1.id] = { name: "Qualifying", playoff: false };

  // Build 8 valid Swiss rounds of 18 disjoint pairs each
  const ids = Array.from({ length: 36 }, (_, i) => i);
  let ring = ids.slice(1);
  for (let r = 1; r <= 8; r++) {
    const order = [0, ...ring];
    for (let i = 0; i < 18; i++) {
      const m = makeMatch(`m_ucl_${r}_${i}`, order[i], order[35 - i], t0 + r * 14 * day + i * 60_000, r <= 5 ? String(r) : null);
      roundMatches.push(m);
      if (r <= 5) roundsMap[m.id] = { name: String(r), playoff: false };
    }
    ring = [ring.at(-1), ...ring.slice(0, -1)];
  }
  const built = matchNav.navRounds({ matches: roundMatches, rounds: roundsMap });
  const regNums = built.filter((g) => /^\d+$/.test(g.name)).map((g) => Number(g.name));
  assert.deepEqual(regNums, [1, 2, 3, 4, 5, 6, 7, 8], `UEFA League Phase must infer J6..J8 alongside Qualifying, got ${JSON.stringify(regNums)}`);
  assert.ok(built.some((g) => g.name === "Qualifying"), "Qualifying stage must be preserved");
  assert.equal(built.reduce((s, g) => s + g.matches.length, 0), 1 + 8 * 18, "All Qualifying + 8 League Phase rounds must be retained in MatchNav");

  // 2. Astra #5: 4-club league where J1 C-D is postponed AFTER J4 D-C (both C-D and D-C unnamed in rest, J2 & J3 complete)
  const T = ["A", "B", "C", "D"].map((x) => ({ id: `t_${x}`, name: `Club ${x}` }));
  const mk = (id, hi, ai, iso, r) => ({
    id,
    date: iso.slice(0, 10),
    timeUtc: iso,
    status: r ? "finished" : "not_started",
    home: T[hi],
    away: T[ai],
  });
  const swapMatches = [
    mk("j1_ab", 0, 1, "2026-08-01T15:00:00Z", "1"),
    mk("j2_ac", 0, 2, "2026-08-08T15:00:00Z", "2"),
    mk("j2_bd", 1, 3, "2026-08-08T17:00:00Z", "2"),
    mk("j3_ad", 0, 3, "2026-08-15T15:00:00Z", "3"),
    mk("j3_bc", 1, 2, "2026-08-15T17:00:00Z", "3"),
    // J4 scheduled Aug 22 (reverse fixtures B-A and D-C), while postponed J1 C-D is rescheduled to Aug 29!
    mk("j4_ba", 1, 0, "2026-08-22T15:00:00Z", null),
    mk("j4_dc", 3, 2, "2026-08-22T17:00:00Z", null),
    mk("j1_cd_postponed", 2, 3, "2026-08-29T15:00:00Z", null),
  ];
  const swapRounds = {
    j1_ab: { name: "1", playoff: false },
    j2_ac: { name: "2", playoff: false },
    j2_bd: { name: "2", playoff: false },
    j3_ad: { name: "3", playoff: false },
    j3_bc: { name: "3", playoff: false },
  };
  const swapOut = matchNav.inferRounds(matchdays.matchdayGroups(swapMatches, swapRounds));
  const j1 = swapOut.find((g) => g.key === "regular:1");
  const j4 = swapOut.find((g) => g.key === "regular:4");
  assert.deepEqual(
    j1.matches.map((m) => m.id),
    ["j1_ab", "j1_cd_postponed"],
    `J1 must receive its true postponed leg C-D, not J4 reverse D-C: ${JSON.stringify(j1.matches.map((m) => m.id))}`,
  );
  assert.deepEqual(
    j4.matches.map((m) => m.id),
    ["j4_ba", "j4_dc"],
    `J4 must keep its true matches B-A and D-C: ${JSON.stringify(j4?.matches?.map((m) => m.id))}`,
  );

  // 3. Qualifying localization in French
  assert.equal(matchdays.roundLabel("Qualifying"), "Qualifications");
  assert.equal(detailsClient.localizeRoundLabel("Qualifying", tdFr, "fr-FR"), "Qualifications");
});

// ===== BH-06: defaultMatchday resists advance J23 hijack & matchdayGroups falls back to fixture round_name =====
test("BH-06: defaultMatchday picks in-progress J15 over sparse advance J23, and matchdayGroups falls back to match.round_name", () => {
  const NOW = Date.parse("2026-12-05T20:00:00Z");
  const groups = [
    {
      key: "regular:15",
      name: "15",
      playoff: false,
      matches: [
        { id: "m15_1", status: "finished", time_utc: "2026-12-04T20:00:00Z" },
        { id: "m15_2", status: "not_started", time_utc: "2026-12-06T15:00:00Z" },
      ],
    },
    {
      key: "regular:23",
      name: "23",
      playoff: false,
      matches: [
        { id: "m23_1", status: "finished", time_utc: "2026-12-05T18:00:00Z" },
        { id: "m23_2", status: "not_started", time_utc: "2027-02-07T15:00:00Z" },
        { id: "m23_3", status: "not_started", time_utc: "2027-02-07T17:00:00Z" },
        { id: "m23_4", status: "not_started", time_utc: "2027-02-08T15:00:00Z" },
      ],
    },
  ];
  assert.equal(matchdays.defaultMatchday(groups, "finished", NOW), "regular:15", "In-progress J15 must win over sparse advance J23");

  // matchdayGroups with empty rounds map must still read match.round_name when present
  const fallbackGroups = matchdays.matchdayGroups(
    [
      { id: "m_sf", date: "2026-04-29", status: "finished", round_name: "1/2" },
      { id: "m_fin", date: "2026-05-30", status: "finished", round_name: "final" },
    ],
    {},
  );
  assert.deepEqual(fallbackGroups.map((g) => g.key), ["regular:1/2", "regular:final"]);
});

// ===== BH-07: Native hyphenated season normalization (2026-2027 -> 2026/2027) =====
test("BH-07: completeFixtures normalizes hyphenated native seasons 2026-2027 -> 2026/2027 before calling /api/fixtures/season", async () => {
  const seenUrls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    seenUrls.push(String(url));
    return new Response(
      JSON.stringify({ meta: { generation: "1" }, data: { matches: [{ id: "m_v1", season: "2026-2027" }] } }),
      { status: 200, headers: { "content-type": "application/json" } },
    );
  };
  try {
    const rows = await fixturePages.completeFixtures(
      { league: "l_v0000345", season: "2026-2027" },
      { manifest: { publicationVersion: "1", capabilities: { navSeasonFixtures: true, seasonFixtures: true } }, nav: true },
    );
    assert.equal(rows.length, 1);
    assert.ok(seenUrls.some((u) => u.includes("season=2026%2F2027")), `Expected normalized season=2026/2027 in URLs, got: ${JSON.stringify(seenUrls)}`);
    assert.ok(!seenUrls.some((u) => u.includes("season=2026-2027")), `Must NEVER send hyphenated season=2026-2027: ${JSON.stringify(seenUrls)}`);
  } finally {
    globalThis.fetch = origFetch;
  }
});

// ===== BH-08: Knockout brackets — Copa Libertadores 2024 ("Finals, Final") & native penalty shootout champions =====
test("BH-08: Knockout brackets resolve Copa Libertadores prefixed stages and native penalty shootout winners/champions", () => {
  // 1. Copa Libertadores 2024 ("Finals, Semifinals" & "Finals, Final" with normalized round "Demi-finales" / "Finale")
  const libMatches = [
    { key: "sf1a", date: "2024-10-22", home: "Atlético Mineiro", away: "River Plate", roundName: "Finals, Semifinals", round: "Demi-finales", score: [3, 0], status: "finished" },
    { key: "sf1b", date: "2024-10-29", home: "River Plate", away: "Atlético Mineiro", roundName: "Finals, Semifinals", round: "Demi-finales", score: [0, 0], status: "finished" },
    { key: "sf2a", date: "2024-10-23", home: "Botafogo", away: "Peñarol", roundName: "Finals, Semifinals", round: "Demi-finales", score: [5, 0], status: "finished" },
    { key: "sf2b", date: "2024-10-30", home: "Peñarol", away: "Botafogo", roundName: "Finals, Semifinals", round: "Demi-finales", score: [3, 1], status: "finished" },
    { key: "fin", date: "2024-11-30", home: "Atlético Mineiro", away: "Botafogo", roundName: "Finals, Final", round: "Finale", score: [1, 3], status: "finished" },
  ];
  const combined = knockout.combineCupLegs(libMatches);
  const bracket = knockout.buildKnockoutBracket(combined);
  assert.deepEqual(bracket.rounds.map((r) => r.key), ["semi", "final"], `Copa Libertadores 2024 bracket must include semi + final, got ${JSON.stringify(bracket.rounds)}`);
  const sides = knockout.bracketSides(bracket);
  assert.equal(sides?.champion, "Botafogo", `Copa Libertadores 2024 champion must be Botafogo, got ${sides?.champion}`);

  // 2. Native European final decided on penalties (1-1, 5-4 pens) & 2-leg SF decided on penalties on 2nd leg (reversed home/away!)
  const uefaMatches = [
    { id: "m_sf1a", date: "2026-04-28", status: "finished", round_name: "1/2", home_team: { id: "t1", name: "Team A" }, away_team: { id: "t2", name: "Team B" }, score_home: 1, score_away: 0 },
    { id: "m_sf1b", date: "2026-05-05", status: "finished", round_name: "1/2", home_team: { id: "t2", name: "Team B" }, away_team: { id: "t1", name: "Team A" }, score_home: 1, score_away: 0, score_penalty_home: 3, score_penalty_away: 5 },
    { id: "m_sf2a", date: "2026-04-29", status: "finished", round_name: "1/2", home_team: { id: "t3", name: "Team C" }, away_team: { id: "t4", name: "Team D" }, score_home: 2, score_away: 0 },
    { id: "m_sf2b", date: "2026-05-06", status: "finished", round_name: "1/2", home_team: { id: "t4", name: "Team D" }, away_team: { id: "t3", name: "Team C" }, score_home: 0, score_away: 1 },
    { id: "m_fin", date: "2026-05-30", status: "finished", round_name: "final", home_team: { id: "t1", name: "Team A" }, away_team: { id: "t3", name: "Team C" }, score_home: 1, score_away: 1, score_penalty_home: 5, score_penalty_away: 4 },
  ];
  const nativeTies = knockout.nativeKnockoutMatches(uefaMatches, {});
  const sf1 = nativeTies.find((t) => t.home === "Team A" && t.away === "Team B");
  assert.deepEqual(sf1?.penalties, [5, 3], `2nd-leg reversed shootout must align to first-leg home Team A (5-3), got ${JSON.stringify(sf1?.penalties)}`);
  const uefaBracket = knockout.buildKnockoutBracket(nativeTies);
  const uefaSides = knockout.bracketSides(uefaBracket);
  assert.equal(uefaSides?.champion, "Team A", `Penalty-decided native UEFA final must set champion=Team A, got ${uefaSides?.champion}`);

  // 3. nativeSingleKnockoutMatches preserves penalties too
  const singleTies = knockout.nativeSingleKnockoutMatches([uefaMatches[4]], {});
  assert.deepEqual(singleTies[0]?.penalties, [5, 4], `nativeSingleKnockoutMatches must preserve penalty pair [5, 4], got ${JSON.stringify(singleTies[0]?.penalties)}`);
});

// ===== Round-2 Adversarial Review Regressions (Fable & Astra) =====
test("GH409-R2-1: inferRounds handles Astra #1 (12-day gap) and Fable #7 (2-day gap) before J4, plus UEFA league-phase label inheritance", () => {
  const T = ["A", "B", "C", "D"].map((x) => ({ id: `t_${x}`, name: `Club ${x}` }));
  const mk = (id, hi, ai, iso, r) => ({
    id,
    date: iso.slice(0, 10),
    timeUtc: iso,
    status: r ? "finished" : "not_started",
    home: T[hi],
    away: T[ai],
  });
  const basePlayed = [
    mk("j1_ab", 0, 1, "2026-08-01T15:00:00Z", "1"),
    mk("j2_ac", 0, 2, "2026-08-08T15:00:00Z", "2"),
    mk("j2_bd", 1, 3, "2026-08-08T17:00:00Z", "2"),
    mk("j3_ad", 0, 3, "2026-08-15T15:00:00Z", "3"),
    mk("j3_bc", 1, 2, "2026-08-15T17:00:00Z", "3"),
  ];
  const baseRounds = Object.fromEntries(basePlayed.map((m, i) => [m.id, { name: i === 0 ? "1" : i <= 2 ? "2" : "3", playoff: false }]));

  // Astra #1: C-D postponed to Aug 10 (12 days before J4 Aug 22 [B-A, D-C])
  const out12d = matchNav.inferRounds(
    matchdays.matchdayGroups(
      [
        ...basePlayed,
        mk("j1_cd_10", 2, 3, "2026-08-10T18:00:00Z", null),
        mk("j4_ba", 1, 0, "2026-08-22T15:00:00Z", null),
        mk("j4_dc", 3, 2, "2026-08-22T17:00:00Z", null),
      ],
      baseRounds,
    ),
  );
  assert.deepEqual(out12d.find((g) => g.key === "regular:1").matches.map((m) => m.id), ["j1_ab", "j1_cd_10"]);
  assert.deepEqual(out12d.find((g) => g.key === "regular:4").matches.map((m) => m.id), ["j4_ba", "j4_dc"]);

  // Fable #7: C-D replayed Aug 20 (2 days before J4 Aug 22 [B-A, D-C])
  const out2d = matchNav.inferRounds(
    matchdays.matchdayGroups(
      [
        ...basePlayed,
        mk("j1_cd_20", 2, 3, "2026-08-20T18:00:00Z", null),
        mk("j4_ba", 1, 0, "2026-08-22T15:00:00Z", null),
        mk("j4_dc", 3, 2, "2026-08-22T17:00:00Z", null),
      ],
      baseRounds,
    ),
  );
  assert.deepEqual(out2d.find((g) => g.key === "regular:1").matches.map((m) => m.id), ["j1_ab", "j1_cd_20"]);
  assert.deepEqual(out2d.find((g) => g.key === "regular:4").matches.map((m) => m.id), ["j4_ba", "j4_dc"]);

  // Fable #8: UEFA league-phase label carries forward to inferred J6
  const uefaGroups = matchdays.matchdayGroups(
    [
      mk("u1", 0, 1, "2026-09-15T19:00:00Z", "League Stage - Round 1"),
      mk("u2", 2, 3, "2026-09-15T20:00:00Z", "League Stage - Round 1"),
      mk("u3", 0, 2, "2026-10-01T19:00:00Z", null),
      mk("u4", 1, 3, "2026-10-01T20:00:00Z", null),
    ],
    {
      u1: { name: "League Stage - Round 1", playoff: false },
      u2: { name: "League Stage - Round 1", playoff: false },
    },
  );
  const inferred = matchNav.inferRounds(uefaGroups);
  assert.equal(inferred.find((g) => g.key === "regular:2")?.label, "Phase de ligue · 2ᵉ journée");
});

test("GH409-R2-2: defaultMatchday resists sparse J23 when J14 is complete (J15 not started) and ignores canceled/postponed old rounds", () => {
  const NOW = Date.parse("2026-12-05T20:00:00Z");
  const groups = [
    {
      key: "regular:12",
      name: "12",
      playoff: false,
      matches: [
        { id: "m12_1", status: "finished", time_utc: "2026-11-15T15:00:00Z" },
        { id: "m12_2", status: "canceled", time_utc: "2026-12-01T15:00:00Z" },
      ],
    },
    {
      key: "regular:14",
      name: "14",
      playoff: false,
      matches: [
        { id: "m14_1", status: "finished", time_utc: "2026-12-01T20:00:00Z" },
        { id: "m14_2", status: "finished", time_utc: "2026-12-02T20:00:00Z" },
      ],
    },
    {
      key: "regular:15",
      name: "15",
      playoff: false,
      matches: [
        { id: "m15_1", status: "not_started", time_utc: "2026-12-06T15:00:00Z" },
      ],
    },
    {
      key: "regular:23",
      name: "23",
      playoff: false,
      matches: [
        { id: "m23_1", status: "finished", time_utc: "2026-12-05T18:00:00Z" },
        { id: "m23_2", status: "not_started", time_utc: "2027-02-07T15:00:00Z" },
        { id: "m23_3", status: "not_started", time_utc: "2027-02-07T18:00:00Z" },
      ],
    },
  ];
  // Must pick regular:14 (NOT regular:23 and NOT regular:12 with canceled fixture!)
  assert.equal(matchdays.defaultMatchday(groups, "finished", NOW), "regular:14");
});

test("GH409-R2-3: lineupsBeforeKickoff returns false for awarded, and normalizeOpenCup -> combineCupLegs restores full Libertadores bracket", async () => {
  const matchTabs = await src("services/match-tabs.js");
  const cupMatches = await src("services/cup-matches.js");
  const NOW = Date.parse("2026-12-05T15:00:00Z");
  assert.equal(
    matchTabs.lineupsBeforeKickoff(
      { status: "awarded", timeUtc: "2026-12-06T15:00:00Z", home: { score: null }, away: { score: null } },
      NOW,
    ),
    false,
  );
  // Real OpenFootball shape for Copa Libertadores 2024 passed through normalizeOpenCup -> combineCupLegs -> buildKnockoutBracket
  const normalized = cupMatches.normalizeOpenCup([
    { round: "Finals, Semifinals", date: "2024-10-22", team1: "Atlético Mineiro", team2: "River Plate", score: { ft: [3, 0] } },
    { round: "Finals, Semifinals", date: "2024-10-29", team1: "River Plate", team2: "Atlético Mineiro", score: { ft: [0, 0] } },
    { round: "Finals, Semifinals", date: "2024-10-23", team1: "Botafogo", team2: "Peñarol", score: { ft: [5, 0] } },
    { round: "Finals, Semifinals", date: "2024-10-30", team1: "Peñarol", team2: "Botafogo", score: { ft: [3, 1] } },
    { round: "Finals, Final", date: "2024-11-30", team1: "Atlético Mineiro", team2: "Botafogo", score: { ft: [1, 3] } },
  ]);
  const bracket = knockout.buildKnockoutBracket(knockout.combineCupLegs(normalized));
  assert.equal(bracket.connected, true);
  assert.equal(knockout.bracketSides(bracket)?.champion, "Botafogo");
});

test("GH409-R2-4: MatchNav clears cached scores on canceled null summary & blocks stale nonterminal batch feed past 4.5h", async () => {
  const NOW = Date.parse("2026-12-05T20:30:00Z");
  const KO_5H = "2026-12-05T15:00:00Z";
  const liveClient = await src("services/live-client.js");
  const formatMod = await src("services/format.js");
  const fixturesMod = await src("services/fixtures.js");
  const origNow = Date.now;
  Date.now = () => NOW;
  try {
    const { default: MatchHead } = await compile("components/MatchNav.jsx", {
      "next/link": { __esModule: true, default: ({ href, children, prefetch, ...p }) => h("a", { href, ...p }, children) },
      "next/navigation": { useSearchParams: () => new URLSearchParams() },
      "../hooks/FootballContext.jsx": {
        useFootball: () => ({
          statusKnown: true,
          manifest: { publicationVersion: "1" },
          href: (p, q = {}) => p + "?" + new URLSearchParams(Object.entries(q).filter(([, v]) => v != null && v !== "")).toString(),
        }),
      },
      "../hooks/useLiveScores.js": {
        __esModule: true,
        default: () => ({
          // Stale nonterminal in_play entry lingering in /live/scores past 4.5h!
          m_oldin: { match: "m_oldin", status: "in_play", minute: 70, score: { home: 3, away: 0 }, families: { score: "live" } },
        }),
      },
      "../services/live-client.js": liveClient,
      "../services/match-live.js": matchLive,
      "../services/forecasts.js": await src("services/forecasts.js"),
      "../services/match-nav.js": matchNav,
      "../services/format.js": formatMod,
      "../services/fixtures.js": fixturesMod,
      "../services/publication-change.js": { PUBLICATION_UNAVAILABLE: "PUB", isExplicitPublication: () => false },
      "../services/resources.js": {
        useResource: () => ({
          value: {
            matches: [
              { id: "m_canc", date: "2026-12-05", timeUtc: KO_5H, status: "finished", round: { name: "14", playoff: false }, home: { id: "t1", name: "Club A", score: 1 }, away: { id: "t2", name: "Club B", score: 1 } },
              { id: "m_oldin", date: "2026-12-05", timeUtc: KO_5H, status: "not_started", round: { name: "14", playoff: false }, home: { id: "t3", name: "Club C", score: null }, away: { id: "t4", name: "Club D", score: null } },
            ],
            rounds: { m_canc: { name: "14", playoff: false }, m_oldin: { name: "14", playoff: false } },
          },
          loading: false,
        }),
      },
      "./Icon.jsx": { __esModule: true, default: () => null },
      "./UI.jsx": { ClubCrest: () => null },
      "./MatchNav.module.css": new Proxy({}, { get: (_, k) => String(k) }),
      "../i18n/I18nProvider.jsx": { useI18n: () => ({ t: tFr, td: tdFr, locale: "fr-FR" }) },
      "../i18n/details-client.js": detailsClient,
    });
    const html = renderToStaticMarkup(
      h(MatchHead, {
        match: {
          id: "m_canc",
          leagueId: "l_4WFCIZ",
          season: "2026/2027",
          status: "canceled",
          home: { id: "t1", name: "Club A", score: null },
          away: { id: "t2", name: "Club B", score: null },
        },
        competition: { id: "l_4WFCIZ", name: "Premier League" },
      }),
    );
    const tileOf = (id) => html.split(`data-match-tile="${id}"`)[1]?.split("</a>")[0] || "";
    assert.ok(tileOf("m_canc").includes("Annulé"), `Canceled active tile must show Annulé: ${tileOf("m_canc")}`);
    assert.ok(!tileOf("m_canc").includes("1–1"), `Canceled active tile must clear cached 1-1 score: ${tileOf("m_canc")}`);
    assert.ok(!tileOf("m_oldin").includes('data-live-tone="live"'), `Neighbour past 4.5h with stale nonterminal feed must NOT show live badge: ${tileOf("m_oldin")}`);
  } finally {
    Date.now = origNow;
  }
});

test("GH409-R2-5: CalendarPage keeps core in_play live even if feed is scheduled, and binds calendar-mid data-state to rowState", async () => {
  const calendarWeek = await src("services/calendar-week.js");
  const forecasts = await src("services/forecasts.js");
  const fixtures = await src("services/fixtures.js");
  const compId = await src("services/competition-identity.js");
  const compSel = await src("services/competition-selector.js");
  const prefEff = await src("services/preference-effects.js");
  const i18nEngine = await src("i18n/engine.js");

  const NOW = Date.parse("2026-12-05T20:30:00Z");
  const KO = "2026-12-05T20:00:00Z";
  const origNow = Date.now;
  Date.now = () => NOW;
  try {
    const { default: CalendarPage } = await compile("components/CalendarPage.jsx", {
      "../calendar.css": {},
      "next/link": { __esModule: true, default: ({ href, children, prefetch, scroll, ...p }) => h("a", { href, ...p }, children) },
      "next/navigation": { useSearchParams: () => new URLSearchParams("day=2026-12-05") },
      "../hooks/FootballContext.jsx": {
        useFootball: () => ({
          season: "2026/2027",
          focus: "all",
          filters: { league: "all", query: "" },
          manifest: {
            publicationVersion: "1",
            inplayModel: INPLAY_MODEL,
            seasons: [{ id: "2026/2027", chunks: [{ meta: { startDate: "2026-08-01", endDate: "2027-05-31" } }] }],
          },
          competitions: [{ id: "l_4WFCIZ", name: "Premier League", country: "ENG" }],
          allCompetitions: [{ id: "l_4WFCIZ", name: "Premier League", country: "ENG" }],
          data: { competitions: [] },
          catalog: [],
          preferences: { favoriteLeagueIds: [] },
          href: (p, q = {}) => p + "?" + new URLSearchParams(Object.entries(q).filter(([, v]) => v != null && v !== "")).toString(),
          changeSeason: () => {},
          changeFocus: () => {},
          setFilters: () => {},
        }),
      },
      "../hooks/useFavourites.js": { __esModule: true, default: () => ({ clubs: new Set() }) },
      "../hooks/useLiveScores.js": {
        __esModule: true,
        default: () => ({
          m_coreip: { match: "m_coreip", status: "scheduled", score: { home: null, away: null }, families: { score: "live" } },
          m_sched2: { match: "m_sched2", status: "scheduled", score: { home: null, away: null }, families: { score: "live" } },
        }),
      },
      "../hooks/usePreselect.js": { recordPreselectionChange: () => {} },
      "../services/match-live.js": matchLive,
      "../services/forecasts.js": forecasts,
      "../services/resources.js": {
        useResource: () => ({
          value: {
            complete: true,
            last: "2026-12-05",
            matches: [
              { id: "m_coreip", season: "2026/2027", date: "2026-12-05", time_utc: KO, status: "in_play", round_name: "14", home_team: { id: "t1", name: "A" }, away_team: { id: "t2", name: "B" }, league: { id: "l_4WFCIZ", name: "Premier League", country: "ENG" } },
              { id: "m_sched2", season: "2026/2027", date: "2026-12-05", time_utc: KO, status: "not_started", round_name: "14", home_team: { id: "t3", name: "C" }, away_team: { id: "t4", name: "D" }, league: { id: "l_4WFCIZ", name: "Premier League", country: "ENG" } },
            ],
          },
          loading: false,
        }),
      },
      "../services/competition-identity.js": compId,
      "../services/competition-selector.js": compSel,
      "../services/preference-effects.js": prefEff,
      "../services/fixtures.js": fixtures,
      "../services/calendar-week.js": calendarWeek,
      "./Icon.jsx": { __esModule: true, default: () => null },
      "./UI.jsx": { Media: () => null },
      "./MatchForecastBar.jsx": { __esModule: true, default: () => null },
      "./SeasonSelect.jsx": { __esModule: true, default: () => null },
      "./CompetitionPicker.jsx": { CompetitionPicker: () => null, EUROPE_SCOPE: "europe" },
      "./ResearchUI.jsx": { ResearchLists: () => null },
      "../hooks/useFantasySquads.js": { __esModule: true, default: () => ({ hasFantasyPlayers: false, badgesForFixture: () => null }) },
      "./FantasyBadge.jsx": { FixtureFantasyBadges: () => null },
      "./CalendarSkeleton.jsx": { CalendarBodySkeleton: () => null },
      "../i18n/I18nProvider.jsx": { useI18n: () => ({ lang: "fr", t: tFr }) },
      "../i18n/engine.js": i18nEngine,
      "../i18n/countries.js": { localizeCountry: (c) => c },
    });
    const html = renderToStaticMarkup(h(CalendarPage, {}));
    const coreRow = html.split('data-fixture-id="m_coreip"')[1]?.split("</a>")[0] || "";
    const schedRow = html.split('data-fixture-id="m_sched2"')[1]?.split("</a>")[0] || "";
    assert.ok(coreRow.includes('data-state="live"'), `Core in_play must NOT be demoted when feed is scheduled: ${coreRow}`);
    assert.ok(schedRow.includes('<strong class="calendar-mid" data-state="upcoming"'), `Scheduled row calendar-mid must have data-state="upcoming", not live: ${schedRow}`);
  } finally {
    Date.now = origNow;
  }
});
