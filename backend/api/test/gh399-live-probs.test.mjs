// Tests-first suite for GH #399 / VI-208 (LP-03, LP-04, LP-05):
// - LP-03: GET /live/scores and GET /live/matches/{id} expose reds: { home, away } (with event fallback on legacy rows)
// - LP-04: GET /api/dashboard/manifest exposes capabilities.liveForecastRates + inplayModel ({ profile, down, up, ahead, behind, rho })
// - LP-05: /api/fixtures, /api/fixtures/season, /api/read/home (billboard), and /api/read/home-local expose sibling
//          rates: { home, away }, prefer confirmed api.match_lineup_forecasts, and retain forecast+rates during in_play
//          without mutating forecast: { home, draw, away }.
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import pg from "pg";
import { createLiveHandler } from "../src/live.mjs";
import { SCORE_PROJECTION } from "../../../infra/aws/live-index.mjs";
import { fixture, forecastOf, ratesOf } from "../src/routes/matches.mjs";
import { context, get, skip } from "./context.mjs";

const NOW = Date.parse("2025-09-20T21:00:00Z");
const later = NOW / 1000 + 3600;

test("LP-03: /live/scores and /live/matches/{id} expose reds with active-event fallback on legacy rows", async () => {
  const states = {
    m_red001: {
      match: "m_red001", revision: 8, generation: 1, status: "in_play", minute: 62, period: "second_half",
      home_score: 1, away_score: 0, home_red_cards: 1, away_red_cards: 2,
      kickoff_at: "2025-09-20T19:00:00Z", home_team: "t_lyon01", away_team: "t_psg001",
      updated_at: "2025-09-20T20:15:00Z", core_families: [], expires_at: later,
    },
    // Legacy DynamoDB row written before deploy (no home_red_cards / away_red_cards columns)
    m_leg001: {
      match: "m_leg001", revision: 4, generation: 1, status: "in_play", minute: 40, period: "first_half",
      home_score: 0, away_score: 0,
      kickoff_at: "2025-09-20T19:00:00Z", home_team: "t_lyon01", away_team: "t_psg001",
      updated_at: "2025-09-20T19:40:00Z", core_families: [], expires_at: later,
    },
  };
  const events = {
    m_red001: [],
    m_leg001: [
      { match: "m_leg001", seq: 1, revision: 2, generation: 1, event_type: "red_card", minute: 20, period: "first_half", team_id: "t_lyon01", is_cancelled: false, expires_at: later },
      { match: "m_leg001", seq: 2, revision: 3, generation: 1, event_type: "red_card", minute: 30, period: "first_half", team_id: "t_psg001", is_cancelled: true, expires_at: later },
      { match: "m_leg001", seq: 3, revision: 4, generation: 1, event_type: "yellow_card", minute: 35, period: "first_half", team_id: "t_psg001", is_cancelled: false, expires_at: later },
    ],
  };
  const read = {
    state: async (id) => states[id] ?? null,
    events: async (id) => events[id] ?? [],
    stats: async () => [],
    states: async () => Object.values(states),
  };
  const handle = createLiveHandler(read, { clock: () => NOW, config: { provider: "pitchapi", exposure: "public" } });

  const scoresRes = await handle(new Request("https://api.test/live/scores"));
  assert.equal(scoresRes.status, 200);
  const scoresBody = await scoresRes.json();
  assert.deepEqual(scoresBody.matches.m_red001.reds, { home: 1, away: 2 });
  assert.deepEqual(scoresBody.matches.m_leg001.reds, { home: 0, away: 0 });

  const detailRes = await handle(new Request("https://api.test/live/matches/m_red001"));
  assert.equal(detailRes.status, 200);
  const detailBody = await detailRes.json();
  assert.deepEqual(detailBody.reds, { home: 1, away: 2 });
  assert.equal(detailBody.generation, 1);

  // Legacy row detail derives reds from active non-cancelled red_card events
  const legRes = await handle(new Request("https://api.test/live/matches/m_leg001"));
  assert.equal(legRes.status, 200);
  assert.deepEqual((await legRes.json()).reds, { home: 1, away: 0 });

  // Contract guard (Codex B1): AWS DynamoDB /live/scores ProjectionExpression MUST project both red-card attributes!
  const projected = SCORE_PROJECTION.split(",").map((s) => s.trim());
  assert.ok(projected.includes("home_red_cards"), `SCORE_PROJECTION missing home_red_cards: ${SCORE_PROJECTION}`);
  assert.ok(projected.includes("away_red_cards"), `SCORE_PROJECTION missing away_red_cards: ${SCORE_PROJECTION}`);
});

test("LP-05 pure helpers: forecastOf keeps strict 3-key shape, ratesOf extracts 4-decimal rates, fixture retains forecast+rates on in_play", () => {
  const rowForecast = { home_win: 0.24011, draw: 0.24554, away_win: 0.51435, home_goals: 1.10004, away_goals: 1.71568 };
  assert.deepEqual(forecastOf(rowForecast), { home: 0.2401, draw: 0.2455, away: 0.5144 });
  assert.deepEqual(ratesOf(rowForecast), { home: 1.1, away: 1.7157 });
  assert.equal(ratesOf({ home_win: 0.5, draw: 0.3, away_win: 0.2 }), null);
  assert.equal(ratesOf(null), null);

  const baseRow = {
    id: "m_2nz4Kg", season: "2026/2027", day: "2026-12-05", time_utc: "2026-12-05T12:30:00Z",
    status: "in_play", round_name: "14", has_playoff: false,
    home_team_id: "t_4R934X", home_name: "Chelsea FC", home_image_url: null,
    away_team_id: "t_0BrMnM", away_name: "Liverpool FC", away_image_url: null,
    league_id: "l_4WFCIZ", league_name: "Premier League", league_image_url: null,
    score_home: 1, score_away: 0, score_penalty_home: null, score_penalty_away: null,
    forecast: rowForecast,
  };
  const inPlayFix = fixture(baseRow);
  assert.deepEqual(inPlayFix.forecast, { home: 0.2401, draw: 0.2455, away: 0.5144 });
  assert.deepEqual(inPlayFix.rates, { home: 1.1, away: 1.7157 });

  const finFix = fixture({ ...baseRow, status: "finished" });
  assert.equal("forecast" in finFix, false);
  assert.equal("rates" in finFix, false);
});

let owner;
before(async () => {
  if (skip) return;
  owner = new pg.Client({ connectionString: process.env.VEGA_V2_API_NODE_TEST_DSN });
  await owner.connect();
});
after(() => owner?.end());

test("LP-04: /api/dashboard/manifest exposes liveForecastRates capability and inplayModel", { skip }, async () => {
  const { response, body } = await get("/api/dashboard/manifest");
  assert.equal(response.status, 200);
  assert.equal(body.capabilities.liveForecastRates, true);
  assert.ok(body.inplayModel && typeof body.inplayModel === "object", "manifest must expose inplayModel");
  assert.equal(Array.isArray(body.inplayModel.profile), true);
  assert.equal(body.inplayModel.profile.length, 7);
  assert.equal(typeof body.inplayModel.down, "number");
  assert.equal(typeof body.inplayModel.up, "number");
  assert.equal(typeof body.inplayModel.ahead, "number");
  assert.equal(typeof body.inplayModel.behind, "number");
  assert.equal(typeof body.inplayModel.rho, "number");
});

test("LP-05 DB: /api/fixtures, /api/fixtures/season, /api/read/home and /api/read/home-local return rates, prefer confirmed lineups, and retain during in_play", { skip }, async () => {
  // Check seeded upcoming match m_aaaaa6 has forecast + rates on /api/fixtures
  const fx = await get("/api/fixtures?league=l_3FJFUl&season=2025/2026&status=all");
  assert.equal(fx.response.status, 200);
  const m6 = fx.body.data.matches.find((m) => m.id === "m_aaaaa6");
  assert.ok(m6, "m_aaaaa6 must exist in /api/fixtures");
  assert.deepEqual(m6.forecast, { home: 0.5123, draw: 0.2501, away: 0.2376 });
  assert.ok(m6.rates && m6.rates.home > 0 && m6.rates.away > 0, `m_aaaaa6 must carry rates: ${JSON.stringify(m6.rates)}`);

  // Check /api/fixtures/season full carries rates too
  const sf = await get("/api/fixtures/season?league=l_3FJFUl&season=2025/2026");
  assert.equal(sf.response.status, 200);
  const sf6 = sf.body.data.matches.find((m) => m.id === "m_aaaaa6");
  assert.deepEqual(sf6.rates, m6.rates);

  // Check /api/read/home billboard and /api/read/home-local carry rates on m_aaaaa6
  const home = await get("/api/read/home?season=2025/2026&leagues=l_3FJFUl");
  assert.equal(home.response.status, 200);
  const b6 = home.body.data.billboard.find((r) => r.fixture.id === "m_aaaaa6");
  assert.ok(b6, "m_aaaaa6 must appear in billboard");
  assert.deepEqual(b6.forecast, { home: 0.5123, draw: 0.2501, away: 0.2376 });
  assert.deepEqual(b6.rates, m6.rates);
  assert.deepEqual(b6.fixture.rates, m6.rates);

  const local = await get("/api/read/home-local?season=2025/2026&country=FRA");
  assert.equal(local.response.status, 200);
  const l6 = local.body.data.matches.find((r) => r.fixture.id === "m_aaaaa6");
  assert.ok(l6, "m_aaaaa6 must appear in home-local");
  assert.deepEqual(l6.rates, m6.rates);

  // Now temporarily update m_aaaaa6's confirmed lineup rates AND flip its status to in_play
  // to verify BOTH confirmed-lineup rate preference AND in_play retention (while preserving pre-match forecast contract)!
  const { rows: [m6Meta] } = await owner.query(
    `SELECT id, season_id, status FROM core.matches WHERE id = api.internal_id('match', 'm_aaaaa6')`,
  );
  const { rows: [prevMlf] } = await owner.query(
    `SELECT * FROM agg.match_lineup_forecasts WHERE match_id = $1`,
    [m6Meta.id],
  );
  const { rows: [prevMf] } = await owner.query(
    `SELECT * FROM agg.match_forecasts WHERE match_id = $1`,
    [m6Meta.id],
  );
  const { rows: [prevMfl] } = await owner.query(
    `SELECT * FROM agg.match_forecast_log WHERE match_id = $1`,
    [m6Meta.id],
  );
  assert.ok(m6Meta && prevMf);
  const beforeFixturesEtag = fx.response.headers.get("etag");
  const beforeHomeVer = await get("/api/read/home?season=2025/2026&leagues=l_3FJFUl");
  const beforeHomeEtag = beforeHomeVer.response.headers.get("etag");
  try {
    await owner.query(
      `INSERT INTO agg.match_lineup_forecasts
         (match_id, season_id, home_win, draw, away_win, home_goals, away_goals, likely_home, likely_away,
          home_elo, away_elo, home_deviation, away_deviation, elo_per_unit, computed_at)
       VALUES ($1, $2, 0.2401, 0.2455, 0.5144, 1.1000, 1.7157, 1, 1, 1700, 1800, 0.1, 0.3, 40, now() + interval '5 seconds')
       ON CONFLICT (match_id) DO UPDATE SET
         home_win = EXCLUDED.home_win, draw = EXCLUDED.draw, away_win = EXCLUDED.away_win,
         home_goals = EXCLUDED.home_goals, away_goals = EXCLUDED.away_goals, computed_at = EXCLUDED.computed_at`,
      [m6Meta.id, m6Meta.season_id],
    );
    // Lineup write MUST invalidate ETags for both /api/fixtures and /api/read/home (Codex H3)
    const fxAfterLineup = await get("/api/fixtures?league=l_3FJFUl&season=2025/2026&status=all", { "if-none-match": beforeFixturesEtag });
    assert.equal(fxAfterLineup.response.status, 200, "Lineup update must bust /api/fixtures conditional ETag");
    const homeAfterLineup = await get("/api/read/home?season=2025/2026&leagues=l_3FJFUl", { "if-none-match": beforeHomeEtag });
    assert.equal(homeAfterLineup.response.status, 200, "Lineup update must bust /api/read/home versioned ETag");

    await owner.query(`UPDATE core.matches SET status = 'in_play' WHERE id = $1`, [m6Meta.id]);

    const fxLive = await get("/api/fixtures?league=l_3FJFUl&season=2025/2026&status=all");
    const m6Live = fxLive.body.data.matches.find((m) => m.id === "m_aaaaa6");
    assert.equal(m6Live.status, "in_play");
    assert.deepEqual(m6Live.forecast, { home: 0.5123, draw: 0.2501, away: 0.2376 });
    assert.deepEqual(m6Live.rates, { home: 1.1, away: 1.7157 });

    const homeLive = await get("/api/read/home?season=2025/2026&leagues=l_3FJFUl");
    const b6Live = homeLive.body.data.billboard.find((r) => r.fixture.id === "m_aaaaa6");
    assert.equal(b6Live.fixture.status, "in_play");
    assert.deepEqual(b6Live.forecast, { home: 0.5123, draw: 0.2501, away: 0.2376 });
    assert.deepEqual(b6Live.rates, { home: 1.1, away: 1.7157 });

    // Codex B2: simulate forecast.refresh wiping agg.match_forecasts after kick-off while match_forecast_log + lineup survive!
    await owner.query(
      `INSERT INTO agg.match_forecast_log
         (match_id, season_id, home_win, draw, away_win, home_goals, away_goals, rho, home_elo, away_elo,
          home_form, away_form, model_version, kickoff_at, first_computed_at, computed_at)
       VALUES ($1, $2, $3, $4, $5, $6, $7, -0.03, 1700, 1750, 0, 0, 'v1', now() + interval '1 hour', now(), now())
       ON CONFLICT (match_id) DO NOTHING`,
      [m6Meta.id, m6Meta.season_id, prevMf.home_win, prevMf.draw, prevMf.away_win, prevMf.home_goals, prevMf.away_goals],
    );
    await owner.query(`DELETE FROM agg.match_forecasts WHERE match_id = $1`, [m6Meta.id]);

    const fxPostRefresh = await get("/api/fixtures?league=l_3FJFUl&season=2025/2026&status=all");
    const m6Post = fxPostRefresh.body.data.matches.find((m) => m.id === "m_aaaaa6");
    assert.deepEqual(m6Post.forecast, { home: 0.5123, draw: 0.2501, away: 0.2376 }, "match_forecast_log must preserve forecast after forecast.refresh");
    assert.deepEqual(m6Post.rates, { home: 1.1, away: 1.7157 }, "lineup rates must survive forecast.refresh");

    const homePostRefresh = await get("/api/read/home?season=2025/2026&leagues=l_3FJFUl");
    const b6Post = homePostRefresh.body.data.billboard.find((r) => r.fixture.id === "m_aaaaa6");
    assert.deepEqual(b6Post.forecast, { home: 0.5123, draw: 0.2501, away: 0.2376 });
    assert.deepEqual(b6Post.rates, { home: 1.1, away: 1.7157 });
  } finally {
    await owner.query(
      `INSERT INTO agg.match_forecasts
         (match_id, season_id, home_win, draw, away_win, home_goals, away_goals, likely_home, likely_away,
          home_elo, away_elo, home_form, away_form, model_id)
       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)
       ON CONFLICT (match_id) DO NOTHING`,
      [
        prevMf.match_id, prevMf.season_id, prevMf.home_win, prevMf.draw, prevMf.away_win,
        prevMf.home_goals, prevMf.away_goals, prevMf.likely_home, prevMf.likely_away,
        prevMf.home_elo, prevMf.away_elo, prevMf.home_form, prevMf.away_form, prevMf.model_id,
      ],
    );
    if (!prevMfl) {
      await owner.query(`DELETE FROM agg.match_forecast_log WHERE match_id = $1`, [m6Meta.id]);
    }
    if (prevMlf) {
      await owner.query(
        `UPDATE agg.match_lineup_forecasts SET home_win=$2, draw=$3, away_win=$4, home_goals=$5, away_goals=$6, computed_at=$7 WHERE match_id=$1`,
        [m6Meta.id, prevMlf.home_win, prevMlf.draw, prevMlf.away_win, prevMlf.home_goals, prevMlf.away_goals, prevMlf.computed_at],
      );
    } else {
      await owner.query(`DELETE FROM agg.match_lineup_forecasts WHERE match_id = $1`, [m6Meta.id]);
    }
    await owner.query(`UPDATE core.matches SET status = $2 WHERE id = $1`, [m6Meta.id, m6Meta.status]);
  }
});
