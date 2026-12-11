// /api/read/players has two reads (routes/players.mjs): the season's rows per player and
// edition, and the appearances. This file checks that they answer the same, on a season
// with two editions: the seed's league and a cup added here, whose public id sorts before
// the league's and whose matches are played before, between and after the league's.
//
// The cup is written after the seed and before the tests; the next test file seeds again.
import { before, after, test } from "node:test";
import assert from "node:assert/strict";
import pg from "pg";
import { context, get, skip } from "./context.mjs";
import { resolveEditions } from "../src/publication.mjs";
import { parsePlayerRead, playerReadQuery, playerReadRecord, playerRollupQuery, supportsPlayerRollup } from "../src/routes/players.mjs";

const LEAGUE = "l_3FJFUl",
  CUP = "l_0aaaaa";
// (id, home, away, date, statistics coverage). The last one has no date: it sorts last.
// Their public ids are m_aaaab1 to m_aaaab4.
const CUP_MATCHES = [
  [9011, 1, 3, "2025-08-20", "ok"],
  [9012, 2, 4, "2025-09-03", "ok"],
  [9013, 3, 2, "2025-09-10", "pending"],
  [9014, 4, 1, null, "ok"],
];
// (player, match, team, minutes, level, goals, xg, shots, passes ok, passes, duels won, duels lost, position, starter): the level is
// what the source once rated, kept for the rows' shape; the cup's matches have no Vega grade.
const CUP_STATS = [
  // Élie Durand plays the cup for another club and in midfield, then for his league club.
  [101, 9011, 3, 90, 8.0, 1, 0.6, 3, 30, 40, 4, 2, 61, true],
  [101, 9014, 1, 45, 6.4, 0, 0.1, 1, 9, 10, 0, 0, 91, false],
  // Marc Petit: a second match whose minutes are unknown.
  [102, 9012, 2, null, null, null, null, null, null, null, null, null, 61, true],
  // Cristiano Test: as many cup minutes as striker as league minutes as attacking midfielder.
  [104, 9012, 2, 90, 7.7, 2, 1.4, 5, 20, 26, 3, 3, 91, true],
  [104, 9013, 2, 70, 6.1, 0, 0.3, 2, 11, 16, 1, 4, 91, true],
  // Zoé Coupe plays only the cup.
  [105, 9011, 1, 90, "NaN", 0, 0.0, 0, 50, 55, 6, 1, 33, true],
];
// Line-up entries without statistics: (player, match, team). 106 has no name and no public
// id of the provider; the third match's statistics are not collected yet, so 107's minutes are unknown.
const CUP_BENCH = [
  [106, 9011, 1],
  [107, 9013, 3],
];
const CUP_PLAYERS = [
  [105, "p_aaaab5", "Zoé Coupe"],
  [106, null, ""],
  [107, "p_aaaab7", "Banc Attente"],
];

let owner;
before(async () => {
  if (skip) return;
  owner = new pg.Client({ connectionString: process.env.VEGA_V2_API_NODE_TEST_DSN });
  await owner.connect();
  const x = (sql, values) => owner.query(sql, values);
  await x("INSERT INTO core.competitions(id,name,country_code,kind) VALUES (9001,'Coupe Été','FRA','cup')");
  await x("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('competition','pitchapi',$1,9001)", [CUP]);
  await x("INSERT INTO core.competition_seasons(id,competition_id,season_id,native_label,is_current) VALUES (9001,9001,2025,'2025/2026',true)");
  for (const [id, home, away, date, coverage] of CUP_MATCHES) {
    await x(
      `INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date,kickoff_at)
       VALUES ($1,9001,2025,'pitchapi','finished',$2,$3,1,0,$4::date,$4::date + time '19:00')`,
      [id, home, away, date],
    );
    await x("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('match','pitchapi',$1,$2)", [`m_aaaab${id - 9010}`, id]);
    await x("INSERT INTO core.match_coverage(season_id,match_id,player_stats) VALUES (2025,$1,$2)", [id, coverage]);
  }
  for (const [id, key, name] of CUP_PLAYERS) {
    await x("INSERT INTO core.players(id,name) VALUES ($1,$2)", [id, name]);
    if (key) await x("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','pitchapi',$1,$2)", [key, id]);
  }
  for (const [player, match, team, minutes, , goals, xg, shots, ok, passes, won, lost, position, starter] of CUP_STATS) {
    await x(
      `INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,goals,xg,total_shots,
         accurate_passes,accurate_passes_total,duels_won,duels_lost)
       VALUES (2025,$1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)`,
      [match, team, player, minutes, goals, xg, shots, ok, passes, won, lost],
    );
    await x("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,position_id) VALUES (2025,$1,$2,$3,$4,$5)", [
      match, team, player, starter, position,
    ]);
  }
  for (const [player, match, team] of CUP_BENCH)
    await x("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,position_id) VALUES (2025,$1,$2,$3,false,61)", [
      match, team, player,
    ]);
  // What the calculator does after a collected match of the edition.
  await x("SELECT agg.refresh_player_list(9001)");
});
after(() => owner?.end());

// Sums of sums are not the sums bit for bit: numbers are compared to twelve digits.
function same(actual, expected, path) {
  if (typeof expected === "number" && typeof actual === "number") {
    const scale = Math.max(1, Math.abs(expected));
    assert.ok(Math.abs(actual - expected) <= 1e-12 * scale, `${path}: ${actual} != ${expected}`);
  } else if (Array.isArray(expected)) {
    assert.ok(Array.isArray(actual), `${path}: not a list`);
    assert.equal(actual.length, expected.length, `${path}: length`);
    expected.forEach((value, index) => same(actual[index], value, `${path}[${index}]`));
  } else if (expected !== null && typeof expected === "object") {
    assert.ok(actual !== null && typeof actual === "object", `${path}: not an object`);
    assert.deepEqual(Object.keys(actual).sort(), Object.keys(expected).sort(), `${path}: keys`);
    for (const key of Object.keys(expected)) same(actual[key], expected[key], `${path}.${key}`);
  } else assert.equal(actual, expected, path);
}

/** The appearance read's answer to a request, as the route shapes it (without `power`). */
async function fromAppearances(query) {
  const params = new URL("https://api.test/api/read/players?" + query).searchParams;
  const filters = parsePlayerRead(params);
  const editions = await resolveEditions(context.reader.read, filters.scope);
  assert.ok(supportsPlayerRollup(filters), `${query}: the route would read the appearances`);
  assert.match(playerRollupQuery(filters, params, editions).sql, /^\/\*vega:v2:players:rollup\*\//);
  const { sql, values } = playerReadQuery(filters, params, editions);
  const [row] = await context.reader.read(sql, values);
  return JSON.parse(JSON.stringify({ total: row.total, players: row.players.map(playerReadRecord), teams: row.teams }));
}

const SCOPES = ["leagues=all", `leagues=${LEAGUE}`, `leagues=${CUP}`, `leagues=${CUP},${LEAGUE}`];
const REQUESTS = [
  "", "&minutes=0", "&minutes=0&sort=name&direction=asc", "&minutes=0&sort=name&direction=desc", "&minutes=0&sort=matches&direction=asc",
  "&minutes=0&sort=minutes", "&sort=goals", "&sort=goals&basis=total", "&sort=xg&basis=per90", "&sort=passAccuracy", "&sort=duelRate&direction=asc",
  "&sort=finishingDelta", "&ranking=goals", "&ranking=assists", "&ranking=clinical&basis=total", "&ranking=wasteful", "&ranking=grade", "&ranking=score", "&sort=score",
  "&pos=M", "&pos=A", "&pos=G", "&pos=D", "&minutes=0&pos=M,A", "&group=O", "&group=M", "&minutes=0&group=G,D", "&group=O&pos=M", "&q=cr7", "&q=elie", "&q=union", "&q=coupe", "&q=stade", "&minutes=0&q=joueur",
  "&q=nord&pos=M", "&stats=goals:1", "&stats=passAccuracy:80,shots:1", "&gmin=60", "&minutes=0&limit=2", "&minutes=0&limit=2&page=2",
  "&minutes=0&limit=2&page=4", "&minutes=60",
];

// Representative requests exercised across each non-default scope (sort, role group, position,
// ranking, pagination, search + stat filter).
const SCOPE_REQUESTS = [
  "&minutes=0&sort=name&direction=asc",
  "&group=O",
  "&minutes=0&pos=M,A",
  "&ranking=grade",
  "&minutes=0&limit=2&page=2",
  "&q=elie&stats=goals:1",
];

test("the season's rows answer as the appearances do", { skip }, async () => {
  const cases = [
    ...REQUESTS.map((request) => [SCOPES[0], request]),
    ...SCOPES.slice(1).flatMap((scope) => SCOPE_REQUESTS.map((request) => [scope, request])),
  ];
  for (const [scope, request] of cases) {
    const query = `season=2025/2026&${scope}${request}`;
    const expected = await fromAppearances(query);
    const { response, body } = await get("/api/read/players?" + query);
    assert.equal(response.status, 200, query);
    assert.equal(body.pagination.total, expected.total, `${query}: total`);
    same(body.data.players.map(({ power, ...player }) => player), expected.players, query);
    assert.deepEqual(body.data.teams, expected.teams, `${query}: teams`);
  }
});

// A request that filters appearances over a scope: the season's rows are worked out from
// them (appearanceRows). The statement on the appearances is the reference.
const FILTERS = [
  "&venue=home", "&venue=away", "&result=win", "&result=draw", "&result=loss", "&role=starter", "&role=sub",
  "&from=2025-09-01", "&to=2025-09-03", "&from=2025-09-02&to=2025-09-05", "&venue=home&result=win", "&venue=away&role=starter&from=2025-09-01",
];
const SHAPES = [
  "&minutes=0", "", "&minutes=0&sort=name&direction=asc", "&minutes=0&sort=matches&direction=asc", "&sort=goals&basis=total", "&sort=xg&basis=per90",
  "&sort=passAccuracy", "&sort=duelRate&direction=asc", "&sort=finishingDelta", "&ranking=goals", "&ranking=clinical&basis=total", "&ranking=grade",
  "&minutes=0&pos=M,A", "&minutes=0&group=O", "&minutes=0&group=G,D", "&minutes=0&q=elie", "&minutes=0&q=union", "&minutes=0&q=coupe", "&minutes=0&q=joueur",
  "&stats=goals:1", "&stats=passAccuracy:80,shots:1", "&gmin=60", "&minutes=0&limit=2", "&minutes=0&limit=2&page=2", "&minutes=0&whole=1",
];

test("a filtered request's rows, worked out from the appearances, answer as the statement on the appearances does", { skip }, async () => {
  // Orthogonal slice covering all 25 shapes, all 12 filters, and all 4 scopes without the 1,200-case Cartesian blow-up.
  const seen = new Set();
  const cases = [];
  const add = (scope, filter, shape) => {
    const key = `${scope}|${filter}|${shape}`;
    if (!seen.has(key)) {
      seen.add(key);
      cases.push([scope, filter, shape]);
    }
  };
  for (const shape of SHAPES) add(SCOPES[0], FILTERS[0], shape);
  for (const filter of FILTERS) for (const shape of ["&minutes=0", "&sort=goals&basis=total"]) add(SCOPES[0], filter, shape);
  for (const scope of SCOPES)
    for (const filter of ["&venue=home", "&role=starter", "&from=2025-09-01"])
      for (const shape of ["&minutes=0", "&sort=goals&basis=total"]) add(scope, filter, shape);

  let compared = 0,
    found = 0;
  for (const [scope, filter, shape] of cases) {
    const query = `season=2025/2026&${scope}${shape}${filter}`;
    const params = new URL("https://api.test/api/read/players?" + query).searchParams;
    const filters = parsePlayerRead(params);
    const editions = await resolveEditions(context.reader.read, filters.scope);
    assert.equal(supportsPlayerRollup(filters), false, query);
    assert.match(playerRollupQuery(filters, params, editions, { fromAppearances: true }).sql, /^\/\*vega:v2:players:appearances\*\//);
    const reference = playerReadQuery(filters, params, editions);
    const [row] = await context.reader.read(reference.sql, reference.values);
    const expected = JSON.parse(JSON.stringify({ total: row.total, players: row.players.map(playerReadRecord), teams: row.teams }));
    const { response, body } = await get("/api/read/players?" + query);
    assert.equal(response.status, 200, query);
    assert.equal(body.pagination.total, expected.total, `${query}: total`);
    same(body.data.players.map(({ power, ...player }) => player), expected.players, query);
    assert.deepEqual(body.data.teams, expected.teams, `${query}: teams`);
    compared++;
    found += expected.players.length;
  }
  // The comparison is not of empty answers.
  assert.equal(compared, cases.length);
  assert.ok(found > compared, `${found} players over ${compared} requests`);
});

// A whole selection keeps its page by rank (pageSql): the same players, in the same
// order and with the same records, as LIMIT … OFFSET keeps, page after page and past the end.
test("a whole selection's pages, kept by rank, are those LIMIT … OFFSET keeps", { skip }, async () => {
  for (const request of ["&minutes=0", "&minutes=0&sort=goals&basis=total", "&minutes=0&venue=home", "&minutes=0&group=O"]) {
    const params = new URL(`https://api.test/api/read/players?season=2025/2026&leagues=all&detail=profile${request}`).searchParams;
    const parsed = parsePlayerRead(params);
    const editions = await resolveEditions(context.reader.read, parsed.scope);
    const fromAppearances = !supportsPlayerRollup(parsed);
    const page = async (whole, limit, offset) => {
      const { sql, values } = playerRollupQuery({ ...parsed, whole, limit, offset }, params, editions, { fromAppearances });
      assert.equal(/ n WHERE n\.result_order>\$\d+ ORDER BY n\.result_order LIMIT \$\d+\)/.test(sql), whole, request);
      assert.equal(/ LIMIT \$\d+ OFFSET \$\d+\)/.test(sql), !whole, request);
      const [row] = await context.reader.read(sql, values, fromAppearances ? { plan: ["hashJoins"] } : undefined);
      return JSON.parse(JSON.stringify({ total: row.total, players: row.players, teams: row.teams }));
    };
    const all = await page(false, 100, 0);
    assert.ok(all.total >= 2 && all.players.length === all.total, `${request}: ${all.total} players`);
    // Several pages whatever the selection's size: of two players, or of one.
    const size = all.total > 4 ? 2 : 1,
      seen = [];
    for (let offset = 0; offset < all.total + size; offset += size) {
      const ranked = await page(true, size, offset);
      same(ranked, await page(false, size, offset), `${request} from ${offset}`);
      assert.equal(ranked.players.length, Math.max(0, Math.min(size, all.total - offset)), `${request} from ${offset}`);
      seen.push(...ranked.players.map((player) => player.p.player_id));
    }
    assert.deepEqual(seen, all.players.map((player) => player.p.player_id), request);
  }
});

// api.match_keys gives a match's public id by the rule of api.public_id: the provider's
// current key, else the Vega key.
test("a match's key is the public id the function gives, with or without a provider's key", { skip }, async () => {
  await owner.query("BEGIN");
  try {
    await owner.query(
      `INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date,kickoff_at)
       VALUES (9099,9001,2025,'pitchapi','finished',1,2,1,0,'2025-10-01'::date,'2025-10-01'::date + time '19:00')`,
    );
    const { rows } = await owner.query("SELECT k.match_id,k.public_id,api.public_id('match',k.match_id) expected FROM api.match_keys k ORDER BY 1");
    const { rows: [{ matches }] } = await owner.query("SELECT count(*)::int matches FROM core.matches");
    assert.equal(rows.length, matches);
    for (const row of rows) assert.equal(row.public_id, row.expected, `match ${row.match_id}`);
    assert.equal(rows.find((row) => row.match_id === 9099).public_id, "m_v0009099");
    assert.equal(rows.find((row) => row.match_id === 9011).public_id, "m_aaaab1");
  } finally {
    await owner.query("ROLLBACK");
  }
});

test("one match's players are read by the statement on the appearances; a filtered scope is not", { skip }, async () => {
  const sent = [];
  const reader = { read: async (sql, values, options) => (sent.push([sql.slice(0, 40), options?.plan ?? null]), context.reader.read(sql, values, options)) };
  const { createHandler } = await import("../src/handler.mjs");
  const handle = createHandler({ read: reader.read, clock: () => context.now });
  const tags = async (query) => {
    sent.length = 0;
    const response = await handle(new Request("https://api.test/api/read/players?season=2025/2026&leagues=all" + query));
    assert.equal(response.status, 200, query);
    return sent.filter(([sql]) => sql.startsWith("/*vega:v2:players")).map(([sql, plan]) => [/players[:a-z]*/.exec(sql)[0], plan]);
  };
  assert.deepEqual(await tags(""), [["players:rollup", null]]);
  assert.deepEqual(await tags("&match=m_aaaaa1"), [["players", null]]);
  assert.deepEqual(await tags("&match=m_aaaaa1&venue=home"), [["players", null]]);
  assert.deepEqual(await tags("&venue=home"), [["players:appearances", ["hashJoins"]]]);
  assert.deepEqual(await tags("&from=2025-09-01&detail=profile&whole=1"), [["players:appearances", ["hashJoins"]]]);
});

test("a player of two editions: clubs, role, identity and unknown minutes", { skip }, async () => {
  const { body } = await get("/api/read/players?season=2025/2026&leagues=all&minutes=0&limit=50");
  const by = Object.fromEntries(body.data.players.map((p) => [p.id, p]));
  assert.equal(body.pagination.total, 7);
  // Élie Durand: five played matches, 395 minutes; the cup's rows come first (its id sorts
  // before the league's), so the cup's club is his first; he is a striker by his minutes.
  const elie = by.p_aaaab1;
  assert.deepEqual([elie.matches, elie.profile.minutes, elie.position], [5, 395, "Attaquant"]);
  assert.deepEqual(elie.profile.teams, ["Stade Nord", "Olympique Été"]);
  assert.deepEqual(elie.profile.teamIds, ["t_aaaaa1", "t_aaaaa3"]);
  assert.deepEqual(elie.profile.leagues, ["Coupe Été", "Ligue 1"]);
  assert.deepEqual(elie.profile.leagueIds, [CUP, LEAGUE]);
  assert.deepEqual(elie.profile.stats.goals, { sum: 3, count: 5, minutes: 395 });
  assert.deepEqual(elie.profile.ratios.duelRate, { numerator: 4, denominator: 6, count: 1, minutes: 90 });
  // His most recent dated row is the league's of 5 September; the cup match without a date is not.
  assert.equal(elie.profile.identity.id, "m_aaaaa5:p_aaaab1");
  assert.equal(elie.profile.latest.id, "m_aaaaa5:p_aaaab1");
  // Cristiano Test: 160 minutes in each role of the attack; the first one read (the cup's) is kept.
  assert.equal(by.p_aaaab4.position, "Attaquant");
  // Marc Petit: one unknown match in each edition.
  assert.deepEqual([by.p_aaaab2.matches, by.p_aaaab2.profile.unknownMinutes], [1, 2]);
  // Zoé Coupe: a cup match the ranking did not grade has no grade.
  assert.deepEqual([by.p_aaaab5.matches, by.p_aaaab5.grade, by.p_aaaab5.profile.gradeCount], [1, null, 0]);
  // Bench only: no match played. With statistics collected the minutes are 0, without they are unknown.
  assert.deepEqual([by.p_v0000106.name, by.p_v0000106.matches, by.p_v0000106.minutes, by.p_v0000106.profile.latest], ["Joueur", 0, 0, null]);
  assert.deepEqual([by.p_aaaab7.matches, by.p_aaaab7.minutes, by.p_aaaab7.profile.unknownMinutes], [0, null, 1]);
  assert.equal(by.p_aaaab7.profile.identity.id, "m_aaaab3:p_aaaab7");
});

test("a request that filters appearances reads them", { skip }, () => {
  const filtersOf = (query) => parsePlayerRead(new URL("https://api.test/api/read/players?season=2025/2026&leagues=all" + query).searchParams);
  for (const query of ["&match=m_aaaaa1", "&from=2025-09-01", "&to=2025-09-30", "&role=starter", "&venue=home", "&result=win"])
    assert.equal(supportsPlayerRollup(filtersOf(query)), false, query);
  assert.equal(supportsPlayerRollup(filtersOf("&pos=M&q=x&stats=goals:1&ranking=goals&basis=per90")), true);
});

// Regression test for production 57014 statement timeouts on /api/read/players?group=...&teams=...:
// single-pass WINDOW main_role + lazy identity_position fallback must preserve exact bidirectional
// EXCEPT ALL parity (including tied AM/A minutes across editions and bench-only NULL main_role)
// while running in a single pass with 0 Temp Written Blocks and no O(N^2)/O(N^3) Nested Loop.
test("single-pass main_role + lazy identity fallback: bidirectional EXCEPT ALL parity and EXPLAIN plan bounds", { skip }, async () => {
  const editions = await resolveEditions(context.reader.read, { season: "2025/2026", leagueIds: null });

  // 1. Bidirectional EXCEPT ALL parity between legacy 4-CTE main_role and new single-pass WINDOW main_role.
  const roleExpr = `CASE WHEN r.position_number IN(0,11) THEN 'G'
    WHEN r.position_number=1 OR r.position_number>=30 AND r.position_number<40 OR r.position_number IN(51,59) THEN 'D'
    WHEN r.position_number=2 OR r.position_number>=50 AND r.position_number<80 THEN 'M'
    WHEN r.position_number>=80 AND r.position_number<90 THEN 'AM'
    WHEN r.position_number=3 OR r.position_number>=90 AND r.position_number<120 THEN 'A' END`;
  const parityRows = await context.reader.read(
    `WITH editions AS MATERIALIZED (
       SELECT e.competition_season_id,e.league_id FROM api.edition_keys e
       WHERE e.season_id=$1::smallint AND e.competition_season_id=ANY($2::int[])
     ), legacy_pt AS (
       SELECT r.player_id,r.role_code,CASE WHEN r.role_code IN('AM','A') THEN 'O' ELSE r.role_code END role_group,
         sum(r.minutes) minutes,
         (array_agg(e.league_id ORDER BY e.league_id,r.first_order))[1] first_league,
         (jsonb_agg(r.first_order ORDER BY e.league_id,r.first_order)->0) first_ord
       FROM (
         SELECT r.player_id,r.competition_season_id,${roleExpr} role_code,r.minutes,r.first_order
         FROM api.player_list_positions r WHERE r.season_id=$1::smallint AND r.competition_season_id=ANY($2::int[])
       ) r JOIN editions e ON e.competition_season_id=r.competition_season_id
       WHERE r.role_code IS NOT NULL GROUP BY r.player_id,r.role_code
     ), legacy_gt AS (
       SELECT player_id,role_group,sum(minutes) minutes,
         (array_agg(first_league ORDER BY first_league,first_ord))[1] first_league,
         (jsonb_agg(first_ord ORDER BY first_league,first_ord)->0) first_ord
       FROM legacy_pt GROUP BY player_id,role_group
     ), legacy_mg AS (
       SELECT DISTINCT ON(player_id) * FROM legacy_gt ORDER BY player_id,minutes DESC,first_league,first_ord
     ), legacy_mr AS (
       SELECT DISTINCT ON(p.player_id) p.player_id,p.role_code
       FROM legacy_pt p JOIN legacy_mg g USING(player_id,role_group)
       ORDER BY p.player_id,p.minutes DESC,p.first_league,p.first_ord
     ), fast_mr AS (
       SELECT DISTINCT ON(player_id) player_id,role_code FROM (
         SELECT player_id,role_code,minutes,first_key,
           sum(minutes) OVER g group_minutes,
           min(first_key) OVER g group_first_key
         FROM (
           SELECT r.player_id,r.role_code,CASE WHEN r.role_code IN('AM','A') THEN 'O' ELSE r.role_code END role_group,
             sum(r.minutes) minutes,
             min(ARRAY[e.league_id,lpad(r.first_order::text,10,'0')]) first_key
           FROM (
             SELECT r.player_id,r.competition_season_id,${roleExpr} role_code,r.minutes,r.first_order
             FROM api.player_list_positions r WHERE r.season_id=$1::smallint AND r.competition_season_id=ANY($2::int[])
           ) r JOIN editions e ON e.competition_season_id=r.competition_season_id
           WHERE r.role_code IS NOT NULL GROUP BY r.player_id,r.role_code
         ) p
         WINDOW g AS (PARTITION BY player_id,role_group)
       ) r
       ORDER BY player_id,group_minutes DESC,group_first_key,minutes DESC,first_key
     )
     (SELECT player_id,role_code FROM legacy_mr EXCEPT ALL SELECT player_id,role_code FROM fast_mr)
     UNION ALL
     (SELECT player_id,role_code FROM fast_mr EXCEPT ALL SELECT player_id,role_code FROM legacy_mr)`,
    [editions.seasonId, editions.ids],
  );
  assert.deepEqual(parityRows, [], "single-pass main_role must have zero bidirectional EXCEPT ALL diff vs legacy 4-CTE");

  // 2. Bench-only players (mr.role_code IS NULL, identity_position = 61 -> M) still match group=M / pos=M via lazy ir fallback.
  const { response: benchRes, body: benchBody } = await get("/api/read/players?season=2025/2026&leagues=all&minutes=0&group=M&limit=50");
  assert.equal(benchRes.status, 200);
  const benchIds = benchBody.data.players.map((p) => p.id);
  assert.ok(benchIds.includes("p_v0000106") && benchIds.includes("p_aaaab7"), `bench-only players must match group=M via lazy fallback, got ${benchIds}`);

  // 3. EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) on cohort & ranking queries with unrelated-season noise:
  //    assert 0 Temp Written Blocks, single-pass WindowAgg (loops <= 1), and bounded indexed scans
  //    that prune unrelated-season rows on agg.player_list_editions / agg.player_list_positions.
  const NOISE_SEASON = 2024,
    NOISE_EDITION = 9901,
    NOISE_ROWS = 400;
  await owner.query("INSERT INTO core.seasons(id,label) VALUES ($1,'2024/2025') ON CONFLICT DO NOTHING", [NOISE_SEASON]);
  await owner.query(
    `INSERT INTO core.competition_seasons(id,competition_id,season_id,native_label,is_current)
     VALUES ($1,9001,$2,'2024/2025',false) ON CONFLICT DO NOTHING`,
    [NOISE_EDITION, NOISE_SEASON],
  );
  await owner.query(
    `INSERT INTO core.players(id,name)
     SELECT 90000 + g, 'Noise Player ' || g FROM generate_series(1, $1) g ON CONFLICT DO NOTHING`,
    [NOISE_ROWS],
  );
  await owner.query(
    `INSERT INTO agg.player_list_editions (
       competition_season_id,player_id,season_id,matches,total_minutes,unknown_matches,starts,known_starts,identity_match_id,
       goals_count,assists_count,xg_count,npxg_count,xgot_count,xa_count,shots_count,shots_on_target_count,
       touches_box_count,chances_created_count,big_chances_created_count,passes_final_third_count,dribbles_count,
       touches_count,passes_accurate_count,passes_attempted_count,duels_won_count,duels_lost_count,tackles_count,
       interceptions_count,recoveries_count,clearances_count,defensive_actions_count,blocks_count,saves_count,
       goals_prevented_count,pass_accuracy_count,duel_rate_count)
     SELECT $1, 90000 + g, $2, 10, 900, 0, 10, 10, 9011,
       0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0
     FROM generate_series(1, $3) g`,
    [NOISE_EDITION, NOISE_SEASON, NOISE_ROWS],
  );
  await owner.query(
    `INSERT INTO agg.player_list_positions(competition_season_id,player_id,position_number,season_id,minutes,first_order)
     SELECT $1, 90000 + g, 91, $2, 900, g FROM generate_series(1, $3) g`,
    [NOISE_EDITION, NOISE_SEASON, NOISE_ROWS],
  );
  await owner.query(
    `INSERT INTO agg.player_list_teams(competition_season_id,player_id,team_id,season_id,first_order)
     SELECT $1, 90000 + g, 1, $2, g FROM generate_series(1, $3) g`,
    [NOISE_EDITION, NOISE_SEASON, NOISE_ROWS],
  );
  await owner.query("ANALYZE agg.player_list_editions, agg.player_list_positions, agg.player_list_teams");
  try {
    for (const qs of [
      "season=2025/2026&leagues=all&detail=profile&whole=1&minutes=0&minTotalMinutes=60&teams=t_aaaaa1,t_aaaaa2&group=O&basis=total&sort=name&direction=asc",
      "season=2025/2026&leagues=all&minutes=30&minTotalMinutes=60&group=O&ranking=grade&limit=20",
    ]) {
      const params = new URLSearchParams(qs);
      const filters = parsePlayerRead(params);
      const { sql, values } = playerRollupQuery(filters, params, editions, { includePower: false });
      const [row] = await context.reader.read(`EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ${sql}`, values);
      const plan = row["QUERY PLAN"][0].Plan;
      assert.equal(plan["Temp Written Blocks"] || 0, 0, `${qs}: expected 0 Temp Written Blocks`);
      let maxWinLoops = 0,
        posRowsScanned = 0,
        edRowsScanned = 0;
      const seqScans = [];
      const walk = (node) => {
        if (node["Node Type"] === "WindowAgg") maxWinLoops = Math.max(maxWinLoops, node["Actual Loops"] || 0);
        const rel = node["Relation Name"];
        const scanned = ((node["Actual Rows"] || 0) + (node["Rows Removed by Filter"] || 0)) * (node["Actual Loops"] || 0);
        if (rel === "player_list_positions") {
          posRowsScanned += scanned;
          if (node["Node Type"] === "Seq Scan") seqScans.push(rel);
        }
        if (rel === "player_list_editions") {
          edRowsScanned += scanned;
          if (node["Node Type"] === "Seq Scan") seqScans.push(rel);
        }
        for (const child of node.Plans || []) walk(child);
      };
      walk(plan);
      assert.ok(maxWinLoops <= 1, `${qs}: main_role WindowAgg must execute at most once (got loops=${maxWinLoops})`);
      assert.deepEqual(seqScans, [], `${qs}: rollup tables must use indexed season_id scans, not Seq Scan`);
      assert.ok(posRowsScanned < 100, `${qs}: player_list_positions scanned ${posRowsScanned} rows (must prune ${NOISE_ROWS} noise-season rows)`);
      assert.ok(edRowsScanned < 100, `${qs}: player_list_editions scanned ${edRowsScanned} rows (must prune ${NOISE_ROWS} noise-season rows and skip eager identities)`);
    }
  } finally {
    await owner.query("DELETE FROM agg.player_list_positions WHERE competition_season_id=$1", [NOISE_EDITION]);
    await owner.query("DELETE FROM agg.player_list_teams WHERE competition_season_id=$1", [NOISE_EDITION]);
    await owner.query("DELETE FROM agg.player_list_editions WHERE competition_season_id=$1", [NOISE_EDITION]);
    await owner.query("DELETE FROM core.competition_seasons WHERE id=$1", [NOISE_EDITION]);
    await owner.query("DELETE FROM core.players WHERE id BETWEEN 90001 AND $1", [90000 + NOISE_ROWS]);
  }
});
