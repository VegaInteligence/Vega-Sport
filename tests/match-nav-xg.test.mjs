// Inline xG in MatchNav strip (match page bandeau) and /api/fixtures/season?detail=nav API.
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

test("MatchNav renders inline xG beside score on played tiles, syncs active match xG, and omits xG on upcoming/live/missing", async () => {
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
      id: "m_upcoming",
      date: "2026-11-30",
      time_utc: "2026-11-30T20:00:00Z",
      status: "not_started",
      round_name: "14",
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
  const matchNavMod = await compile("components/MatchNav.jsx", {
    "next/link": link,
    "next/navigation": { useSearchParams: () => new URLSearchParams() },
    "../hooks/FootballContext.jsx": {
      useFootballData: () => ({ href: hrefOf, statusKnown: true, manifest: { publicationVersion: "1" } }),
    },
    "../hooks/useLiveScores.js": { __esModule: true, default: () => ({}) },
    "../services/resources.js": { useResource: () => ({ value: { matches: navRows, rounds }, loading: false }) },
    "../services/live-client.js": await src("services/live-client.js"),
    "../services/match-live.js": await src("services/match-live.js"),
    "../services/publication-change.js": await src("services/publication-change.js"),
    "../services/match-nav.js": await src("services/match-nav.js"),
    "../services/format.js": await src("services/format.js"),
    "./UI.jsx": { ClubCrest: () => h("span", { className: "crest" }), Modal: () => null },
    "./Icon.jsx": { __esModule: true, default: () => null },
    "./MatchNav.module.css": { __esModule: true, default: new Proxy({}, { get: (_, k) => String(k) }) },
  });
  const MatchHead = matchNavMod.default;
  const html = renderToStaticMarkup(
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

  const tileOf = (id) => {
    const marker = `data-match-tile="${id}"`;
    const idx = html.indexOf(marker);
    assert.ok(idx > -1, `missing tile ${id}`);
    return html.slice(idx, html.indexOf("</a>", idx));
  };

  const playedTile = tileOf("m_played");
  assert.ok(playedTile.includes("<small>1,17 xG</small><strong>0</strong>"), playedTile);
  assert.ok(playedTile.includes("<small>1,74 xG</small><strong>2</strong>"), playedTile);

  const currentTile = tileOf("m_current");
  assert.ok(currentTile.includes("<small>2,34 xG</small><strong>2</strong>"), currentTile);
  assert.ok(currentTile.includes("<small>0,68 xG</small><strong>1</strong>"), currentTile);

  const noXgTile = tileOf("m_noxg");
  assert.ok(!noXgTile.includes("xG"), noXgTile);
  assert.ok(noXgTile.includes("<strong>1</strong>"), noXgTile);

  const upcomingTile = tileOf("m_upcoming");
  assert.ok(!upcomingTile.includes("xG") && !upcomingTile.includes("<strong>"), upcomingTile);
});

test("seasonFixtures detail=nav selects xg_home/xg_away for finished matches and omits them when null", async () => {
  const seenSql = [];
  const mockRead = async (sql) => {
    seenSql.push(sql);
    if (sql.includes("FROM api.editions e")) {
      return [{ editions: [[1, 1, null, 2, 1, 1, 20]], total_matches: 2 }];
    }
    return [
      {
        version: "42",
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
  assert.equal(Object.hasOwn(body.data.matches[1], "xg_home"), false);
  assert.equal(Object.hasOwn(body.data.matches[1], "xg_away"), false);
  assert.ok(
    seenSql.some((s) => s.includes("api.match_team_stat_rows") && s.includes("xg_home") && s.includes("xg_away")),
    "detail=nav SQL must query api.match_team_stat_rows for xg_home/xg_away",
  );
});
