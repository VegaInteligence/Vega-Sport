// Red-before-code tests for GH #417 / VI-217:
// - Live API: suspended, statusReason, penalties (including 0-valued sides & event fallback), SCORE_PROJECTION (#susp alias)
// - Read API: bounded season labels (2025 Morocco, 2023 Cote d'Ivoire, Intl_Friendlies_2026, 2026-2027),
//             summaryMatch ready/pending native_season parity, nativeSnapshot penalty scores.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createLiveHandler, liveBody, scoreItem } from "../src/live.mjs";
import { SCORE_PROJECTION } from "../../../infra/aws/live-index.mjs";
import { createMatchRoute, summaryMatch, tag } from "../src/routes/matches.mjs";
import { createReferenceRoute } from "../src/routes/reference.mjs";
import { createCupRoute } from "../src/routes/cups.mjs";

const NOW = Date.parse("2026-12-05T21:00:00Z");
const LATER = NOW / 1000 + 3600;
const PUBLIC_CONFIG = { provider: "pitchapi", exposure: "public" };

test("PL-79/PL-80/PL-81: SCORE_PROJECTION aliases suspended (#susp) and projects status_reason & penalty scores", () => {
  assert.match(SCORE_PROJECTION, /#susp\b/, "SCORE_PROJECTION must use #susp alias for suspended");
  assert.doesNotMatch(SCORE_PROJECTION, /\bsuspended\b/, "bare reserved-risk 'suspended' must not appear unaliased");
  assert.match(SCORE_PROJECTION, /\bstatus_reason\b/);
  assert.match(SCORE_PROJECTION, /\bhome_penalty_score\b/);
  assert.match(SCORE_PROJECTION, /\baway_penalty_score\b/);
});

test("PL-79/PL-80/PL-81: /live/matches/{id} and /live/scores expose suspended, statusReason, and penalties (preserving 0)", async () => {
  const states = {
    m_susp01: {
      match: "m_susp01", revision: 4, generation: 1, status: "in_play", suspended: true,
      minute: 57, period: null, home_score: 1, away_score: 1,
      kickoff_at: "2026-12-05T19:00:00Z", updated_at: "2026-12-05T20:10:00Z",
      expires_at: LATER,
    },
    m_pens01: {
      match: "m_pens01", revision: 9, generation: 1, status: "in_play",
      minute: 120, period: "penalties", home_score: 1, away_score: 1,
      home_penalty_score: 0, away_penalty_score: 2,
      kickoff_at: "2026-12-05T18:00:00Z", updated_at: "2026-12-05T20:55:00Z",
      expires_at: LATER,
    },
    m_post01: {
      match: "m_post01", revision: 2, generation: 1, status: "abandoned", status_reason: "postponed",
      kickoff_at: "2026-12-05T19:00:00Z", updated_at: "2026-12-05T18:30:00Z",
      expires_at: LATER,
    },
  };
  const read = {
    state: async (id) => states[id] ?? null,
    states: async () => Object.values(states),
    events: async () => [],
    stats: async () => [],
  };
  const handle = createLiveHandler(read, { clock: () => NOW, config: PUBLIC_CONFIG });
  const get = async (path) => (await handle(new Request("https://api.test" + path))).json();

  const scores = await get("/live/scores");
  assert.equal(scores.matches.m_susp01.suspended, true);
  assert.equal(scores.matches.m_susp01.penalties, null);
  assert.equal(scores.matches.m_susp01.statusReason, null);

  assert.equal(scores.matches.m_pens01.suspended, false);
  assert.deepEqual(scores.matches.m_pens01.penalties, { home: 0, away: 2 });

  assert.equal(scores.matches.m_post01.status, "abandoned");
  assert.equal(scores.matches.m_post01.statusReason, "postponed");

  const detailSusp = await get("/live/matches/m_susp01");
  assert.equal(detailSusp.suspended, true);
  const detailPens = await get("/live/matches/m_pens01");
  assert.deepEqual(detailPens.penalties, { home: 0, away: 2 });
  const detailPost = await get("/live/matches/m_post01");
  assert.equal(detailPost.statusReason, "postponed");

  // Event fallback on pre-deploy liveBody rows without home_penalty_score/away_penalty_score
  const preDeploy = liveBody(
    {
      match: "m_pens02", revision: 5, status: "in_play", period: "penalties",
      home_score: 2, away_score: 2, home_team: "t_h", away_team: "t_a", expires_at: LATER,
    },
    [
      { seq: 1, revision: 4, event_type: "penalty_goal", period: "penalties", team_id: "t_h", is_cancelled: false },
      { seq: 2, revision: 5, event_type: "missed_penalty", period: "penalties", team_id: "t_a", is_cancelled: false },
    ],
    [],
  );
  assert.deepEqual(preDeploy.penalties, { home: 1, away: 0 });
  assert.equal(scoreItem(states.m_susp01).suspended, true);
});

test("R1: Read API season validators accept native international & hyphenated labels and still reject junk", async () => {
  const validLabels = [
    "2025",
    "2025/2026",
    "2026-2027",
    "2025 Morocco",
    "2023 Cote d'Ivoire",
    "2025 USA - Canada",
    "2026 Canada-Mexico-United States",
    "Intl_Friendlies_2026",
  ];
  const badLabels = ["bad", "2025-26", "2026; DROP TABLE", "   ", "2026/2027\nfoo"];

  const noopRead = async (sql) => {
    if (sql.includes("api.editions")) return [{ editions: [], total_matches: 0 }];
    if (sql.includes("api.publication")) return [{ version: "1", published_at: "2026-12-05T00:00:00Z", forecast_ver: "", rows: [], rounds: [] }];
    return [];
  };
  const matchRoute = createMatchRoute(noopRead);
  const refRoute = createReferenceRoute(noopRead);
  const cupRoute = createCupRoute(noopRead, { versioned: (_req, _params, _spec, fn) => fn(noopRead) });

  for (const label of validLabels) {
    const enc = encodeURIComponent(label);
    // /api/fixtures
    const rFix = await matchRoute(new Request(`https://api.test/api/fixtures?league=l_v0000180&season=${enc}`), "/api/fixtures", new URLSearchParams(`league=l_v0000180&season=${enc}`));
    assert.notEqual(rFix.status, 400, `/api/fixtures rejected valid label ${label}`);
    // /api/fixtures/season
    const rSeason = await matchRoute(new Request(`https://api.test/api/fixtures/season?league=l_v0000180&season=${enc}&detail=nav`), "/api/fixtures/season", new URLSearchParams(`league=l_v0000180&season=${enc}&detail=nav`));
    assert.notEqual(rSeason.status, 400, `/api/fixtures/season rejected valid label ${label}`);
    // /api/standings (404 expected from empty mock, NEVER 400!)
    let stStand = 200;
    try {
      await refRoute(new Request(`https://api.test/api/standings?competition=l_v0000180&season=${enc}`), "/api/standings", new URLSearchParams(`competition=l_v0000180&season=${enc}`));
    } catch (e) {
      stStand = e.status || 500;
    }
    assert.notEqual(stStand, 400, `/api/standings rejected valid label ${label}`);
    // /api/matchdays
    let stMd = 200;
    try {
      await refRoute(new Request(`https://api.test/api/matchdays?competition=l_v0000180&season=${enc}`), "/api/matchdays", new URLSearchParams(`competition=l_v0000180&season=${enc}`));
    } catch (e) {
      stMd = e.status || 500;
    }
    assert.notEqual(stMd, 400, `/api/matchdays rejected valid label ${label}`);
    // /api/cup-snapshot?kind=native
    let stCup = 200;
    try {
      await cupRoute(new Request(`https://api.test/api/cup-snapshot?kind=native&competition=l_v0000180&season=${enc}`), "/api/cup-snapshot", new URLSearchParams(`kind=native&competition=l_v0000180&season=${enc}`));
    } catch (e) {
      stCup = e.status || 500;
    }
    assert.notEqual(stCup, 400, `/api/cup-snapshot rejected valid label ${label}`);
  }

  for (const bad of badLabels) {
    const enc = encodeURIComponent(bad);
    for (const [label, fn] of [
      ["fixtures", () => matchRoute(new Request(`https://api.test/api/fixtures?league=l_v0000180&season=${enc}`), "/api/fixtures", new URLSearchParams(`league=l_v0000180&season=${enc}`))],
      ["standings", () => refRoute(new Request(`https://api.test/api/standings?competition=l_v0000180&season=${enc}`), "/api/standings", new URLSearchParams(`competition=l_v0000180&season=${enc}`))],
      ["cup-snapshot", () => cupRoute(new Request(`https://api.test/api/cup-snapshot?kind=native&competition=l_v0000180&season=${enc}`), "/api/cup-snapshot", new URLSearchParams(`kind=native&competition=l_v0000180&season=${enc}`))],
    ]) {
      let status = 200;
      try {
        const res = await fn();
        status = res?.status ?? 200;
      } catch (e) {
        status = e.status || 500;
      }
      assert.equal(status, 400, `${label} must reject invalid season ${JSON.stringify(bad)}`);
    }
  }
});

test("R1b: summaryMatch ready branch prefers native_season like pending branch and fixture()", () => {
  const f = {
    id: "m_2z5NAl", season: "2026/2027", native_season: "2026",
    league_id: "l_0eg6C9", league_name: "MLS", country: "USA",
    day: "2026-10-18", time_utc: "2026-10-18T23:00:00Z", status: "finished",
    round_name: null, has_playoff: false,
    home_team_id: "t_h", home_name: "Home", home_image_url: null,
    away_team_id: "t_a", away_name: "Away", away_image_url: null,
    score_home: 2, score_away: 1, score_penalty_home: null, score_penalty_away: null,
  };
  const pending = summaryMatch({ fixture: f, state: { detail_collected: false } });
  const ready = summaryMatch({ fixture: f, state: { detail_collected: true }, sides: [], shots: [], players: {}, leading: [] });
  assert.equal(pending.match.season, "2026");
  assert.equal(ready.match.season, "2026");
});

test("R1c: nativeSnapshot preserves score_penalty_home and score_penalty_away for knockout brackets", async () => {
  const row = {
    id: "m_v0999001", season: "2025/2026", native_season: "2025 Morocco",
    day: "2026-01-18", time_utc: "2026-01-18T19:00:00Z", status: "finished",
    round: "Finale", playoff: true, round_name: "Finale", has_playoff: true,
    league_id: "l_v0000180", league_name: "CAN", league_image_url: null, edition_emblem_url: null,
    home_team_id: "t_h", home_name: "Morocco", home_image_url: null,
    away_team_id: "t_a", away_name: "Senegal", away_image_url: null,
    score_home: 1, score_away: 1, score_penalty_home: 4, score_penalty_away: 2,
    published_at: "2026-12-05T00:00:00Z",
  };
  const mockRead = async () => [row];
  const cupRoute = createCupRoute(mockRead, { versioned: (_req, _params, _spec, fn) => fn(mockRead) });
  const body = await cupRoute(
    new Request("https://api.test/api/cup-snapshot?kind=native&competition=l_v0000180&season=2025%20Morocco"),
    "/api/cup-snapshot",
    new URLSearchParams("kind=native&competition=l_v0000180&season=2025%20Morocco"),
  );
  assert.equal(body.matches[0].score_penalty_home, 4);
  assert.equal(body.matches[0].score_penalty_away, 2);
});

test("Round-2 API regressions: unattributed shootout kick returns null penalties, empty season= returns 400, summary ETag bumped", async () => {
  const unattr = liveBody(
    {
      match: "m_pens03", revision: 6, status: "in_play", period: "penalties",
      home_score: 1, away_score: 1, home_team: "t_h", away_team: "t_a", expires_at: LATER,
    },
    [
      { seq: 1, revision: 5, event_type: "penalty_goal", period: "penalties", team_id: "t_h", is_cancelled: false },
      { seq: 2, revision: 6, event_type: "penalty_goal", period: "penalties", team_id: "t_unknown", is_cancelled: false },
    ],
    [],
  );
  assert.equal(unattr.penalties, null, "unattributed penalty_goal must prevent misleading partial penalty score");

  const noopRead = async () => [];
  const matchRoute = createMatchRoute(noopRead);
  for (const qs of ["league=l_v0000180&season=", "league=l_v0000180&seasons="]) {
    let status = 200;
    try {
      const r = await matchRoute(new Request(`https://api.test/api/fixtures?${qs}`), "/api/fixtures", new URLSearchParams(qs));
      status = r?.status ?? 200;
    } catch (e) {
      status = e.status || 500;
    }
    assert.equal(status, 400, `/api/fixtures?${qs} must return HTTP 400`);
  }

  // Summary ETag carries representation version s2 so old CloudFront entries using canonical season invalidate cleanly
  const fakeSummaryRead = async (sql) => {
    if (sql.includes("api.match_detail_fixtures")) {
      return [{
        version: "pub1:1",
        state: { detail_collected: true, has_events: false, has_lineups: false, has_player_stats: false },
        fixture: {
          id: "m_2z5NAl", season: "2026/2027", native_season: "2026",
          league_id: "l_0eg6C9", league_name: "MLS", country: "USA",
          day: "2026-10-18", time_utc: "2026-10-18T23:00:00Z", status: "finished",
          round_name: null, has_playoff: false,
          home_team_id: "t_h", home_name: "Home", home_image_url: null,
          away_team_id: "t_a", away_name: "Away", away_image_url: null,
          score_home: 2, score_away: 1, score_penalty_home: null, score_penalty_away: null,
        },
        sides: [], shots: [], players: {}, leaders: [],
      }];
    }
    return [];
  };
  const summaryRoute = createMatchRoute(fakeSummaryRead);
  const summaryReq = new Request("https://api.test/api/matches/m_2z5NAl/summary");
  const res = await summaryRoute(
    summaryReq,
    "/api/matches/m_2z5NAl/summary",
    new URLSearchParams(),
  );
  assert.equal(res.status, 200);
  const etag = res.headers.get("etag") || "";
  assert.equal(etag, tag(summaryReq, "pub1:1:s2"), `summary ETag must match s2 version tag, got ${etag}`);
  assert.notEqual(etag, tag(summaryReq, "pub1:1"), "summary ETag must invalidate pre-s2 CloudFront cache");
});
