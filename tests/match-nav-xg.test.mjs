// Inline xG & pre-match/live predictions in MatchNav strip (match page bandeau) and /api/fixtures/season?detail=nav API.
import test from "node:test";
import assert from "node:assert/strict";
import { loadMatchNav, navMatch } from "../dashboard/frontend/src/services/match-nav.js";
import { seasonFixtures } from "../backend/api/src/routes/matches.mjs";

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
