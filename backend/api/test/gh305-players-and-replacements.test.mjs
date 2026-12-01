// GH #305 / VI-182: Vega-native l_v/p_v/m_v IDs in read routes and /api/players/{id}/similar
// gate optimisation (written before the implementation; FAILURE_MODES_OPTIMISATIONS.md GH305).
import { before, test } from "node:test";
import assert from "node:assert/strict";
import pg from "pg";
import { context, get, skip } from "./context.mjs";
import { createHandler } from "../src/handler.mjs";

const NATIVE_COMP_ID = 9401;
const NATIVE_LEAGUE_KEY = "l_v0009401"; // api.public_id('competition', 9401) with no pitchapi key
const NATIVE_MATCH_ID = 9401;
const NATIVE_MATCH_KEY = "m_v0009401";
const NATIVE_PLAYER_ID = 9401;
const NATIVE_PLAYER_KEY = "p_v0009401";

before(async () => {
  if (skip) return;
  const db = new pg.Client({ connectionString: process.env.VEGA_V2_API_NODE_TEST_DSN });
  await db.connect();
  try {
    await db.query("BEGIN");
    // Seed a Vega-native competition (no PitchAPI provider_id -> l_v0009401), a native match
    // (m_v0009401) and a native player (p_v0009401) so GH305-a and GH305-b test real reads.
    await db.query("INSERT INTO core.countries(code) VALUES ('ENG') ON CONFLICT DO NOTHING");
    await db.query("INSERT INTO core.competitions(id, name, country_code, kind) VALUES ($1, 'FA Cup', 'ENG', 'cup') ON CONFLICT DO NOTHING", [NATIVE_COMP_ID]);
    await db.query(
      `INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current)
       VALUES ($1, $1, 2025, '2025/2026', true) ON CONFLICT DO NOTHING`,
      [NATIVE_COMP_ID],
    );
    await db.query("INSERT INTO core.players(id, name) VALUES ($1, 'Native Cup Player') ON CONFLICT DO NOTHING", [NATIVE_PLAYER_ID]);
    await db.query(
      `INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date, kickoff_at)
       VALUES ($1, $2, 2025, 'openfootball', 'finished', 1, 2, 2, 0, '2025-09-05', '2025-09-05T19:00:00Z') ON CONFLICT DO NOTHING`,
      [NATIVE_MATCH_ID, NATIVE_COMP_ID],
    );
    await db.query(
      "INSERT INTO core.match_coverage(season_id, match_id, player_stats) VALUES (2025, $1, 'ok') ON CONFLICT DO NOTHING",
      [NATIVE_MATCH_ID],
    );
    await db.query(
      `INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, position_id, minutes_played, goals, xg)
       VALUES (2025, $1, 1, $2, NULL, 90, 1, 0.7) ON CONFLICT DO NOTHING`,
      [NATIVE_MATCH_ID, NATIVE_PLAYER_ID],
    );
    await db.query(
      `INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, position_id)
       VALUES (2025, $1, 1, $2, true, 91) ON CONFLICT DO NOTHING`,
      [NATIVE_MATCH_ID, NATIVE_PLAYER_ID],
    );
    await db.query("SELECT agg.refresh_player_list($1)", [NATIVE_COMP_ID]);
    await db.query("SELECT agg.refresh_performance_distribution($1)", [NATIVE_COMP_ID]);
    await db.query(
      `INSERT INTO agg.editions(competition_season_id, start_date, end_date, match_count, finished_count, collected_count, team_count)
       VALUES ($1, '2025-09-05', '2025-09-05', 1, 1, 1, 2) ON CONFLICT DO NOTHING`,
      [NATIVE_COMP_ID],
    );
    // Replacement test players (105..114) matching player-replacements.test.mjs so GH305-d/e work standalone.
    const zeros = Array(8).fill(0).join(",");
    const extras = [
      [9405, "p_gh305a", "Jeune Proche", 1, 0, "2004-01-01"],
      [9406, "p_gh305b", "Date Liée", 0, 1.5, null],
      [9407, "p_gh305c", "Sans Valeur", 1.8, 0, "2002-01-01"],
      [9408, "p_gh305d", "Quarantaine", 2.0, 0, null],
      [9409, "p_gh305e", "Trop Cher", 2.2, 0, "1998-01-01"],
      [9410, "p_gh305f", "Loin 1", 20, 0, "2003-01-01"],
      [9411, "p_gh305g", "Loin 2", 30, 0, "2003-01-01"],
      [9412, "p_gh305h", "Loin 3", 40, 0, "2003-01-01"],
      [9413, "p_gh305i", "Loin 4", 50, 0, "2003-01-01"],
    ];
    for (const [id, key, name, e1, e2, birth] of extras) {
      await db.query("INSERT INTO core.players(id, name, birth_date) VALUES ($1,$2,$3) ON CONFLICT DO NOTHING", [id, name, birth]);
      await db.query("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES ('player','pitchapi',$1,$2) ON CONFLICT DO NOTHING", [key, id]);
      await db.query(`INSERT INTO agg.player_embeddings(season_id,player_id,minutes,women,e1,e2,e3,e4,e5,e6,e7,e8,e9,e10) VALUES (2025,$1,900,false,$2,$3,${zeros}) ON CONFLICT DO NOTHING`, [id, e1, e2]);
    }
    await db.query("UPDATE core.players SET birth_date='1996-01-01' WHERE id=101");
    await db.query(`INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','transfermarkt','94006',9406),('player','transfermarkt','94008',9408) ON CONFLICT DO NOTHING`);
    await db.query(`INSERT INTO core.provider_players(provider,provider_key,birth_date,read_on) VALUES ('transfermarkt','94006','2003-03-03','2026-06-01'),('transfermarkt','94008','2005-05-05','2026-06-01') ON CONFLICT DO NOTHING`);
    await db.query(`INSERT INTO ops.provider_links(entity_type,provider,provider_key,entity_id,rule,quarantined_at,quarantine_reason) VALUES ('player','transfermarkt','94008',9408,'test',now(),'test') ON CONFLICT DO NOTHING`);
    await db.query(`INSERT INTO core.player_market_values(player_id,valued_at,value_eur,source,as_of,absent_since) VALUES
      (9405,'2026-01-10',20000000,'transfermarkt','2026-06-01',NULL),
      (9405,'2026-09-01',99000000,'transfermarkt','2026-09-02',NULL),
      (9406,'2026-02-01',10000000,'transfermarkt','2026-06-01',NULL),
      (9408,'2026-02-01',5000000,'transfermarkt','2026-06-01',NULL),
      (9409,'2026-03-01',80000000,'transfermarkt','2026-06-01',NULL) ON CONFLICT DO NOTHING`);
    await db.query("COMMIT");
  } catch (err) {
    await db.query("ROLLBACK");
    throw err;
  } finally {
    await db.end();
  }
});

test("GH305-a: parseReadScope accepts l_v\\d{7} in leagues= and league= across compact routes and still rejects malformed IDs", { skip }, async () => {
  const mixed = `l_3FJFUl,${NATIVE_LEAGUE_KEY}`;
  for (const path of [
    `/api/read/players?season=2025/2026&leagues=${mixed}&minutes=0`,
    `/api/read/players?season=2025/2026&league=${NATIVE_LEAGUE_KEY}&minutes=0`,
    `/api/player-form?season=2025/2026&leagues=${mixed}`,
    `/api/read/clubs?season=2025/2026&leagues=${mixed}`,
    `/api/read/home?season=2025/2026&leagues=${mixed}`,
    `/api/read/performance?season=2025/2026&leagues=${mixed}&appearance=${NATIVE_MATCH_KEY}:${NATIVE_PLAYER_KEY}`,
  ]) {
    const { response, body } = await get(path);
    assert.equal(response.status, 200, `${path} returned ${response.status}: ${JSON.stringify(body?.error)}`);
  }
  // Native player is actually returned when querying the native league scope.
  const onlyNative = await get(`/api/read/players?season=2025/2026&league=${NATIVE_LEAGUE_KEY}&minutes=0`);
  assert.equal(onlyNative.response.status, 200);
  assert.ok(onlyNative.body.data.players.some((p) => p.id === NATIVE_PLAYER_KEY), "native league player must appear");

  // Malformed league IDs remain 400.
  for (const bad of ["leagues=l_v123", "leagues=l_v12345678", "leagues=p_v0009401", "league=l_v123", "league=l_bad"]) {
    const res = await get(`/api/read/players?season=2025/2026&${bad}`);
    assert.equal(res.response.status, 400, bad);
  }
});

test("GH305-b: clubs competition=, players match=, and player-honours id= accept Vega-native v\\d{7} IDs", { skip }, async () => {
  const clubComp = await get(`/api/read/clubs?season=2025/2026&leagues=all&competition=${NATIVE_LEAGUE_KEY}`);
  assert.equal(clubComp.response.status, 200, JSON.stringify(clubComp.body?.error));

  const playerMatch = await get(`/api/read/players?season=2025/2026&leagues=all&match=${NATIVE_MATCH_KEY}&minutes=0`);
  assert.equal(playerMatch.response.status, 200, JSON.stringify(playerMatch.body?.error));
  assert.ok(playerMatch.body.data.players.some((p) => p.id === NATIVE_PLAYER_KEY));

  // No honours row seeded for p_v0009401 -> 404 (not 400).
  const honours = await get(`/api/player-honours?id=${NATIVE_PLAYER_KEY}`);
  assert.equal(honours.response.status, 404, `expected 404 (valid ID, no row), got ${honours.response.status}`);

  // Malformed values remain 400.
  assert.equal((await get("/api/read/clubs?season=2025/2026&leagues=all&competition=l_v12")).response.status, 400);
  assert.equal((await get("/api/read/players?season=2025/2026&leagues=all&match=m_v12")).response.status, 400);
  assert.equal((await get("/api/player-honours?id=p_v12")).response.status, 400);
});

test("GH305-d & GH305-e: replacements() skips facts join when unfiltered and uses dedicated set-based views when filtered", { skip }, async () => {
  const statements = [];
  const handle = createHandler({
    read: async (sql, params) => {
      statements.push(sql);
      return context.reader.read(sql, params);
    },
    clock: () => Date.parse("2025-09-06T12:00:00Z"),
    versions: { strict: true },
  });
  const call = async (query, headers = {}) => {
    statements.length = 0;
    const response = await handle(new Request(`https://api.test/api/players/p_aaaab1/similar?season=2025/2026&${query}`, { headers }));
    const body = response.status === 304 ? null : await response.json();
    return { status: response.status, etag: response.headers.get("etag"), body, statements: [...statements] };
  };

  // Unfiltered: gate query (the distance/median query) must NOT join api.player_replacement_facts/_ages/_values.
  const unfiltered = await call("limit=40");
  assert.equal(unfiltered.status, 200);
  const gateUnfiltered = unfiltered.statements.find((s) => s.includes("percentile_cont(0.5)"));
  assert.ok(gateUnfiltered, "expected gate query");
  assert.doesNotMatch(gateUnfiltered, /player_replacement_facts|player_replacement_ages|player_replacement_values/,
    "unfiltered gate must not join replacement facts/ages/values");
  // Conditional revalidation works in 1 query (strict data-versions).
  const reval = await call("limit=40", { "if-none-match": unfiltered.etag });
  assert.equal(reval.status, 304);
  assert.equal(reval.statements.length, 1);

  // maxAge only: gate uses api.player_replacement_ages and never player_replacement_facts / player_replacement_values.
  const byAge = await call("limit=40&maxAge=25");
  assert.equal(byAge.status, 200);
  const gateAge = byAge.statements.find((s) => s.includes("percentile_cont(0.5)"));
  assert.match(gateAge, /api\.player_replacement_ages/);
  assert.doesNotMatch(gateAge, /player_replacement_facts|player_replacement_values/);
  const ageIds = byAge.body.data.similar.map((p) => p.id);
  assert.ok(ageIds.includes("p_gh305a") && ageIds.includes("p_gh305b") && ageIds.includes("p_gh305c"));
  assert.ok(!ageIds.includes("p_gh305d"), "quarantined birth date must be excluded");
  assert.ok(!ageIds.includes("p_gh305e"), "older player must be excluded");

  // maxValue only: gate uses api.player_replacement_values and never player_replacement_facts / player_replacement_ages.
  const byVal = await call("limit=40&maxValue=25000000");
  assert.equal(byVal.status, 200);
  const gateVal = byVal.statements.find((s) => s.includes("percentile_cont(0.5)"));
  assert.match(gateVal, /api\.player_replacement_values/);
  assert.doesNotMatch(gateVal, /player_replacement_facts|player_replacement_ages/);
  const valIds = byVal.body.data.similar.map((p) => p.id);
  assert.ok(valIds.includes("p_gh305a") && valIds.includes("p_gh305b"));
  assert.ok(!valIds.includes("p_gh305c"), "missing value must be excluded");
  assert.ok(!valIds.includes("p_gh305d"), "quarantined value must be excluded");
  assert.ok(!valIds.includes("p_gh305e"), "over-budget player must be excluded");

  // Both filters together.
  const both = await call("limit=40&maxAge=22&maxValue=25000000");
  assert.equal(both.status, 200);
  const gateBoth = both.statements.find((s) => s.includes("percentile_cont(0.5)"));
  assert.match(gateBoth, /api\.player_replacement_ages/);
  assert.match(gateBoth, /api\.player_replacement_values/);
  assert.doesNotMatch(gateBoth, /player_replacement_facts/);
  assert.deepEqual(both.body.data.similar.map((p) => p.id), ["p_gh305a"]);
});
