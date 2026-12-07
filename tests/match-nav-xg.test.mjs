// Inline xG & pre-match/live predictions in MatchNav strip (match page bandeau) and /api/fixtures/season?detail=nav API.
import test from "node:test";
import assert from "node:assert/strict";
import { React, compile, renderToStaticMarkup, src } from "./support/render-component.mjs";
import { loadMatchNav, navMatch } from "../dashboard/frontend/src/services/match-nav.js";
import { seasonFixtures } from "../backend/api/src/routes/matches.mjs";

const h = React.createElement;

test("navMatch extracts xg_home / xg_away and preserves genuine 0 while rejecting non-finite values", () => {
  const fromApi = navMatch({
    id: "m_000001",
    date: "2026-11-29",
    time_utc: "2026-11-29T20:00:00Z",
    status: "finished",
    round_name: "14",
    home_team: { id: "t_h", name: "Home FC" },
    away_team: { id: "t_a", name: "Away FC" },
    score_home: 0,
    score_away: 2,
    xg_home: 1.17,
    xg_away: 1.74,
  });
  assert.equal(fromApi.home.xg, 1.17);
  assert.equal(fromApi.away.xg, 1.74);

  const zeroSide = navMatch({
    id: "m_000002",
    date: "2026-11-29",
    status: "finished",
    home_team: { id: "t_h", name: "Home FC" },
    away_team: { id: "t_a", name: "Away FC" },
    score_home: 1,
    score_away: 0,
    xg_home: 1.25,
    xg_away: 0,
  });
  assert.equal(zeroSide.home.xg, 1.25);
  assert.equal(zeroSide.away.xg, 0);

  const fromNormalized = navMatch({
    id: "m_000003",
    date: "2026-11-29",
    status: "finished",
    home: { id: "t_h", name: "Home FC", score: 2, xg: 2.05 },
    away: { id: "t_a", name: "Away FC", score: 1, xg: NaN },
  });
  assert.equal(fromNormalized.home.xg, 2.05);
  assert.equal(fromNormalized.away.xg, null);

  const upcomingWithForecast = navMatch({
    id: "m_000004",
    date: "2026-12-13",
    time_utc: "2026-12-13T14:00:00Z",
    status: "not_started",
    round_name: "15",
    home_team: { id: "t_h", name: "Arsenal FC" },
    away_team: { id: "t_a", name: "AFC Bournemouth" },
    score_home: null,
    score_away: null,
    forecast: { home: 0.6124, draw: 0.2365, away: 0.1511 },
    rates: { home: 1.7542, away: 0.7429 },
  });
  assert.deepEqual(upcomingWithForecast.forecast, { home: 0.6124, draw: 0.2365, away: 0.1511 });
  assert.deepEqual(upcomingWithForecast.rates, { home: 1.7542, away: 0.7429 });
  assert.equal(Object.hasOwn(fromApi, "forecast"), false);
  assert.equal(Object.hasOwn(fromApi, "rates"), false);
});

test("loadMatchNav fetches detail=nav when cached API fixtures hold finished matches without xG", async (t) => {
  const scope = { league: "l_3FJFUl", season: "2026/2027" };
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    calls.push(String(url));
    return new Response(
      JSON.stringify({
        data: {
          matches: [
            {
              id: "m_nav001",
              season: "2026/2027",
              date: "2026-11-29",
              time_utc: "2026-11-29T20:00:00Z",
              status: "finished",
              round_name: "14",
              has_playoff: false,
              home_team: { id: "t_h", name: "Home FC", image_url: null },
              away_team: { id: "t_a", name: "Away FC", image_url: null },
              score_home: 0,
              score_away: 2,
              xg_home: 1.17,
              xg_away: 1.74,
            },
          ],
        },
        meta: { generation: "99", count: 1, version: "abcdef1234567890" },
      }),
      { status: 200, headers: { "content-type": "application/json" } },
    );
  });

  const cachedApiWithoutXg = new Map([
    [
      "l_3FJFUl:2026/2027",
      {
        source: "api",
        matches: [
          {
            id: "m_nav001",
            status: "finished",
            round_name: "14",
            home_team: { id: "t_h", name: "Home FC" },
            away_team: { id: "t_a", name: "Away FC" },
            score_home: 0,
            score_away: 2,
          },
        ],
      },
    ],
  ]);

  const nav = await loadMatchNav(
    {
      manifest: {
        storage: "aws-relational",
        publicationVersion: "99",
        capabilities: { seasonFixtures: true, navSeasonFixtures: true },
      },
      client: { fixtures: cachedApiWithoutXg },
    },
    scope,
  );
  assert.equal(calls.length, 1);
  assert.match(calls[0], /\/api\/fixtures\/season\?.*detail=nav/);
  assert.equal(nav.matches[0].home.xg, 1.17);
  assert.equal(nav.matches[0].away.xg, 1.74);
});

test("MatchNav renders inline xG on played tiles, inline predictions on upcoming/live tiles, and omits them when absent/finished", async () => {
  const INPLAY_MODEL = {
    profile: [0.1347, 0.141, 0.1556, 0.1836, 0.1601, 0.1653, 0.0597],
    down: 0.5642,
    up: 1.5727,
    ahead: 0.95,
    behind: 1.05,
    rho: -0.03,
  };
  const NOW = Date.parse("2026-11-30T15:30:00Z");
  const navRows = [
    navMatch({
      id: "m_played",
      date: "2026-11-29",
      time_utc: "2026-11-29T16:00:00Z",
      status: "finished",
      round_name: "14",
      home_team: { id: "t_1", name: "Club A" },
      away_team: { id: "t_2", name: "Club B" },
      score_home: 0,
      score_away: 2,
      xg_home: 1.17,
      xg_away: 1.74,
      // Even if raw data somehow carries a stale forecast, a finished tile must never render probabilities.
      forecast: { home: 0.4, draw: 0.3, away: 0.3 },
    }),
    navMatch({
      id: "m_current",
      date: "2026-11-29",
      time_utc: "2026-11-29T18:00:00Z",
      status: "finished",
      round_name: "14",
      home_team: { id: "t_3", name: "Club C" },
      away_team: { id: "t_4", name: "Club D" },
      score_home: 2,
      score_away: 1,
      // Intentionally missing in cached nav -> must sync from MatchDetail's authoritative `match` prop!
    }),
    navMatch({
      id: "m_noxg",
      date: "2026-11-29",
      time_utc: "2026-11-29T19:00:00Z",
      status: "finished",
      round_name: "14",
      home_team: { id: "t_5", name: "Club E" },
      away_team: { id: "t_6", name: "Club F" },
      score_home: 1,
      score_away: 1,
    }),
    navMatch({
      id: "m_liv001",
      date: "2026-11-30",
      time_utc: "2026-11-30T15:00:00Z",
      status: "in_play",
      round_name: "14",
      home_team: { id: "t_9", name: "Club I" },
      away_team: { id: "t_10", name: "Club J" },
      score_home: 1,
      score_away: 0,
      forecast: { home: 0.5, draw: 0.25, away: 0.25 },
      rates: { home: 1.6, away: 1.0 },
    }),
    navMatch({
      id: "m_ovr001",
      date: "2026-11-30",
      time_utc: "2026-11-30T13:00:00Z",
      status: "not_started",
      round_name: "14",
      home_team: { id: "t_11", name: "Club K" },
      away_team: { id: "t_12", name: "Club L" },
      score_home: null,
      score_away: null,
      forecast: { home: 0.5, draw: 0.25, away: 0.25 },
      rates: { home: 1.6, away: 1.0 },
    }),
    navMatch({
      id: "m_upc001",
      date: "2026-12-13",
      time_utc: "2026-12-13T14:00:00Z",
      status: "not_started",
      round_name: "15",
      home_team: { id: "t_13", name: "Arsenal FC" },
      away_team: { id: "t_14", name: "AFC Bournemouth" },
      score_home: null,
      score_away: null,
      forecast: { home: 0.6124, draw: 0.2365, away: 0.1511 },
      rates: { home: 1.7542, away: 0.7429 },
    }),
    navMatch({
      id: "m_upc002",
      date: "2026-12-14",
      time_utc: "2026-12-14T20:00:00Z",
      status: "not_started",
      round_name: "15",
      home_team: { id: "t_7", name: "Club G" },
      away_team: { id: "t_8", name: "Club H" },
      score_home: null,
      score_away: null,
    }),
  ];
  const rounds = Object.fromEntries(navRows.map((m) => [m.id, m.round]));
  const link = {
    __esModule: true,
    default: ({ href, children, prefetch, ...props }) => h("a", { href, ...props }, children),
  };
  const hrefOf = (p, params = {}) =>
    p + "?" + new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null)).toString();
  const origNow = Date.now;
  Date.now = () => NOW;
  let html;
  try {
    const matchNavMod = await compile("components/MatchNav.jsx", {
      "next/link": link,
      "next/navigation": { useSearchParams: () => new URLSearchParams() },
      "../hooks/FootballContext.jsx": {
        useFootballData: () => ({
          href: hrefOf,
          statusKnown: true,
          manifest: { publicationVersion: "1", inplayModel: INPLAY_MODEL },
        }),
      },
      "../hooks/useLiveScores.js": {
        __esModule: true,
        default: () => ({
          m_liv001: {
            match: "m_liv001",
            status: "in_play",
            period: "first_half",
            minute: 30,
            score: { home: 1, away: 0 },
            families: { score: "live" },
          },
          m_ovr001: {
            match: "m_ovr001",
            status: "finished",
            provisional: true,
            score: { home: 2, away: 1 },
            families: { score: "live" },
          },
        }),
      },
      "../services/resources.js": { useResource: () => ({ value: { matches: navRows, rounds }, loading: false }) },
      "../services/live-client.js": await src("services/live-client.js"),
      "../services/match-live.js": await src("services/match-live.js"),
      "../services/forecasts.js": await src("services/forecasts.js"),
      "../services/publication-change.js": await src("services/publication-change.js"),
      "../services/match-nav.js": await src("services/match-nav.js"),
      "../services/format.js": await src("services/format.js"),
      "./UI.jsx": { ClubCrest: () => h("span", { className: "crest" }), Modal: () => null },
      "./Icon.jsx": { __esModule: true, default: () => null },
      "./MatchNav.module.css": { __esModule: true, default: new Proxy({}, { get: (_, k) => String(k) }) },
    });
    const MatchHead = matchNavMod.default;
    html = renderToStaticMarkup(
      h(MatchHead, {
        match: {
          id: "m_current",
          leagueId: "l_3FJFUl",
          league: "Ligue 1",
          season: "2026/2027",
          status: "finished",
          home: { id: "t_3", name: "Club C", score: 2, xg: 2.34 },
          away: { id: "t_4", name: "Club D", score: 1, xg: 0.68 },
        },
        competition: { id: "l_3FJFUl", name: "Ligue 1" },
        back: null,
        logo: null,
        actions: null,
      }),
    );
  } finally {
    Date.now = origNow;
  }

  const tileOf = (id) => {
    const marker = `data-match-tile="${id}"`;
    const idx = html.indexOf(marker);
    assert.ok(idx > -1, `missing tile ${id}`);
    return html.slice(idx, html.indexOf("</a>", idx));
  };

  const playedTile = tileOf("m_played");
  assert.ok(playedTile.includes("<small>1,17 xG</small><strong>0</strong>"), playedTile);
  assert.ok(playedTile.includes("<small>1,74 xG</small><strong>2</strong>"), playedTile);
  assert.ok(!playedTile.includes("data-side=") && !playedTile.includes("%"), playedTile);

  const currentTile = tileOf("m_current");
  assert.ok(currentTile.includes("<small>2,34 xG</small><strong>2</strong>"), currentTile);
  assert.ok(currentTile.includes("<small>0,68 xG</small><strong>1</strong>"), currentTile);

  const noXgTile = tileOf("m_noxg");
  assert.ok(!noXgTile.includes("xG") && !noXgTile.includes("%"), noXgTile);
  assert.ok(noXgTile.includes("<strong>1</strong>"), noXgTile);

  const upcomingPredTile = tileOf("m_upc001");
  assert.ok(upcomingPredTile.includes("<span>Nul 24 %</span>"), upcomingPredTile);
  assert.ok(upcomingPredTile.includes('<small data-side="home">61 %</small>'), upcomingPredTile);
  assert.ok(upcomingPredTile.includes('<small data-side="away">15 %</small>'), upcomingPredTile);
  assert.ok(!upcomingPredTile.includes("xG") && !upcomingPredTile.includes("<strong>"), upcomingPredTile);
  assert.ok(upcomingPredTile.includes("61 %") && upcomingPredTile.includes("Arsenal FC"), upcomingPredTile);

  const upcomingTile = tileOf("m_upc002");
  assert.ok(!upcomingTile.includes("xG") && !upcomingTile.includes("<strong>") && !upcomingTile.includes("%"), upcomingTile);

  const liveProbTile = tileOf("m_liv001");
  // Live tile with coreScore=1-0 + live feed 30' must render live probabilities inline BEFORE <strong>score</strong>
  assert.match(liveProbTile, /<span>Nul \d+ %<\/span>/, liveProbTile);
  assert.match(liveProbTile, /<small data-side="home">\d+ %<\/small><strong>1<\/strong>/, liveProbTile);
  assert.match(liveProbTile, /<small data-side="away">\d+ %<\/small><strong>0<\/strong>/, liveProbTile);
  // Leading 1-0 at 30' shifts home win probability strictly above pre-match 50 %
  const homeLivePct = Number(liveProbTile.match(/data-side="home">(\d+) %/)?.[1]);
  assert.ok(homeLivePct > 50, `expected live home win % > 50 when 1-0 up at 30', got ${homeLivePct}`);

  const liveOverTile = tileOf("m_ovr001");
  assert.ok(!liveOverTile.includes("data-side=") && !liveOverTile.includes("%"), liveOverTile);
  assert.ok(liveOverTile.includes("<strong>2</strong>") && liveOverTile.includes("<strong>1</strong>"), liveOverTile);
});

test("seasonFixtures detail=nav selects xg_home/xg_away for finished matches and forecast/rates for upcoming/live matches", async () => {
  const seenSql = [];
  const mockRead = async (sql) => {
    seenSql.push(sql);
    if (sql.includes("FROM api.editions e")) {
      return [{ editions: [[1, 1, null, 2, 1, 1, 20]], total_matches: 2, forecast_ver: [[10, "2026-12-06T12:00:00Z"], [0, null], [0, null]] }];
    }
    return [
      {
        version: "42",
        forecast_ver: "|",
        rows: [
          {
            id: "m_fin001",
            season: "2026/2027",
            native_season: "2026/2027",
            day: "2026-11-29",
            time_utc: "2026-11-29T19:00:00Z",
            status: "finished",
            round_name: "14",
            has_playoff: false,
            home_team_id: "t_aaaaa1",
            home_name: "Home",
            home_image_url: null,
            away_team_id: "t_aaaaa2",
            away_name: "Away",
            away_image_url: null,
            score_home: 0,
            score_away: 2,
            score_penalty_home: null,
            score_penalty_away: null,
            xg_home: 1.17,
            xg_away: 0,
            forecast: null,
          },
          {
            id: "m_upc001",
            season: "2026/2027",
            native_season: "2026/2027",
            day: "2026-12-06",
            time_utc: "2026-12-06T19:00:00Z",
            status: "not_started",
            round_name: "15",
            has_playoff: false,
            home_team_id: "t_aaaaa2",
            home_name: "Away",
            home_image_url: null,
            away_team_id: "t_aaaaa1",
            away_name: "Home",
            away_image_url: null,
            score_home: null,
            score_away: null,
            score_penalty_home: null,
            score_penalty_away: null,
            xg_home: null,
            xg_away: null,
            forecast: {
              home_win: 0.6124,
              draw: 0.2365,
              away_win: 0.1511,
              home_goals: 1.7542,
              away_goals: 0.7429,
            },
          },
        ],
      },
    ];
  };

  const params = new URLSearchParams({ league: "l_3FJFUl", season: "2026/2027", detail: "nav" });
  const response = await seasonFixtures(
    new Request("https://api.test/api/fixtures/season?" + params),
    params,
    mockRead,
  );
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.equal(body.data.matches[0].xg_home, 1.17);
  assert.equal(body.data.matches[0].xg_away, 0);
  assert.equal(Object.hasOwn(body.data.matches[0], "forecast"), false);
  assert.equal(Object.hasOwn(body.data.matches[0], "rates"), false);
  assert.equal(Object.hasOwn(body.data.matches[1], "xg_home"), false);
  assert.equal(Object.hasOwn(body.data.matches[1], "xg_away"), false);
  assert.deepEqual(body.data.matches[1].forecast, { home: 0.6124, draw: 0.2365, away: 0.1511 });
  assert.deepEqual(body.data.matches[1].rates, { home: 1.7542, away: 0.7429 });
  const verSql = seenSql.find((s) => s.includes("FROM api.editions e"));
  assert.ok(verSql?.includes("api.match_forecasts_meta"), "detail=nav 304 query must track api.match_forecasts_meta");
  assert.ok(verSql?.includes("api.match_forecast_log_meta"), "detail=nav 304 query must track api.match_forecast_log_meta");
  assert.doesNotMatch(verSql || "", /FROM api\.match_forecast_log\b/, "detail=nav 304 query must avoid 5-table api.match_forecast_log");
  assert.ok(
    seenSql.some(
      (s) =>
        s.includes("api.match_team_stat_rows") &&
        s.includes("xg_home") &&
        s.includes("xg_away") &&
        s.includes("api.match_forecasts"),
    ),
    "detail=nav SQL must query api.match_team_stat_rows for xG and api.match_forecasts for forecasts",
  );
});
