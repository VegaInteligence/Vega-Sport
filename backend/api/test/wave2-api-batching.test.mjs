// Wave 2 Track A: Red-before-code SQL batching, parity & strict data-version contract tests.
// Failure modes & query budgets: docs/audits/2026-12-01/wave2-api-failure-modes.md (W2A-MD1..CP2, FM-1..8).
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import pg from "pg";
import { context, heldTag, skip } from "./context.mjs";
import { createHandler } from "../src/handler.mjs";
import { createDataVersions } from "../src/data-versions.mjs";
import { createProfileRoute } from "../src/routes/profiles.mjs";

const DSN = process.env.VEGA_V2_API_NODE_TEST_DSN;
const NOW = Date.parse("2025-09-06T12:00:00Z");
const ISO_UTC = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;

function traced(read = context.reader.read) {
  const statements = [];
  const handle = createHandler({
    read: async (sql, ...rest) => {
      statements.push(sql);
      return read(sql, ...rest);
    },
    mediaBase: "https://media.test/",
    clock: () => NOW,
    versions: { strict: true },
  });
  const ask = async (path, headers = {}, method = "GET") => {
    statements.length = 0;
    const response = await handle(new Request("https://api.test" + path, { headers, method }));
    heldTag(headers, response);
    const text = response.status === 304 || method === "HEAD" ? "" : await response.text();
    return {
      status: response.status,
      etag: response.headers.get("etag"),
      cache: response.headers.get("cache-control"),
      body: text ? JSON.parse(text) : null,
      statements: [...statements],
    };
  };
  return { ask };
}

let owner;
before(async () => {
  if (skip) return;
  owner = new pg.Client({ connectionString: DSN });
  await owner.connect();
  const q = (sql, args) => owner.query(sql, args);

  // Enrich seed for /injuries, /transfers, /teams/{id}/absences, /matches/{id}/absences, /physical (2 comps), /style, /worldcup.
  await q(`INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES
    ('team', 'transfermarkt', '583', 1),
    ('player', 'transfermarkt', '9101', 101),
    ('player', 'transfermarkt', '9102', 102)
    ON CONFLICT DO NOTHING`);
  await q(`INSERT INTO core.provider_squads(provider, club_key, season_year, player_key, read_on) VALUES
    ('transfermarkt', '583', 2025, '9101', current_date),
    ('transfermarkt', '583', 2025, '9102', current_date)
    ON CONFLICT DO NOTHING`);
  await q(`INSERT INTO ops.transfermarkt_reads(kind, provider_key, priority, next_due_at, read_at) VALUES
    ('injuries', '9101', 1, now() + interval '1 day', now()),
    ('suspensions', '9101', 1, now() + interval '1 day', now()),
    ('injuries', '9102', 1, now() + interval '1 day', now()),
    ('transfers', '9102', 1, now() + interval '1 day', now())
    ON CONFLICT DO NOTHING`);
  await q(`INSERT INTO core.player_injuries(player_id, kind, label, start_date, end_date, matches_missed, source, as_of, days, season_year) VALUES
    (101, 'injury', 'Ankle sprain', current_date - 10, current_date + 10, 2, 'transfermarkt', current_date, 21, 2025),
    (102, 'injury', 'Hamstring', '2025-09-01', '2025-09-10', 1, 'transfermarkt', current_date, 10, 2025)`);
  await q(`INSERT INTO core.player_suspensions(player_id, label, start_date, end_date, days, matches_missed, matches_possible,
      competition_code, competition_id, season_year, source, as_of) VALUES
    (101, 'Yellow card ban', current_date - 1, current_date + 3, 5, 0, 1, 'FR1', 1, 2025, 'transfermarkt', current_date)`);
  await q(`INSERT INTO core.player_transfers(player_id, transfer_date, from_team_id, to_team_id, kind, fee_eur, source, as_of, source_key, pending) VALUES
    (102, '2021-06-30', 2, 1, 'transfer', 1500000, 'transfermarkt', current_date, '100', false),
    (102, '2021-06-30', 1, 2, 'loan_return', NULL, 'transfermarkt', current_date, '99', false)`);

  // Physical tracking across TWO distinct competitions (Ligue 1 + a second cup competition) to verify N+1 elimination.
  await q(`INSERT INTO agg.league_levels(competition_id, entry_level, level, teams, links, linked, run_id)
    SELECT 1, 1500, 1500, 4, 0, true, id FROM agg.power_runs ORDER BY id LIMIT 1 ON CONFLICT DO NOTHING`);
  for (const [match, distance, speed] of [[1, 10500, 33.5], [3, 9800, 32.1], [5, 8800, 31.9]]) {
    await q(`UPDATE core.player_match_stats SET distance_m = $2, running_m = 1500, sprinting_m = 250, sprints = 11, top_speed_kmh = $3
      WHERE season_id = 2025 AND player_id = 101 AND match_id = $1`, [match, distance, speed]);
  }
  const comp2 = (await q(`INSERT INTO core.competitions(name, country_code, kind) VALUES ('Coupe Physique', 'FRA', 'cup') RETURNING id`)).rows[0].id;
  const cs2 = (await q(`INSERT INTO core.competition_seasons(competition_id, season_id, native_label, is_current) VALUES ($1, 2025, '2025/2026', true) RETURNING id`, [comp2])).rows[0].id;
  const m2 = (await q(`INSERT INTO core.matches(season_id, competition_season_id, home_team_id, away_team_id, match_date, kickoff_at, status, home_score, away_score, source)
    VALUES (2025, $1, 1, 2, '2025-09-04', '2025-09-04T19:00:00Z', 'finished', 1, 0, 'pitchapi') RETURNING id`, [cs2])).rows[0].id;
  await q(`INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, distance_m, running_m, sprinting_m, sprints, top_speed_kmh)
    VALUES (2025, $1, 1, 101, 90, 11200, 1700, 310, 14, 34.2)`, [m2]);

  // Seed World Cup 1974 fixtures (matching worldcup.test.mjs).
  const tests = fileURLToPath(new URL("../../tests", import.meta.url));
  const backend = fileURLToPath(new URL("../..", import.meta.url));
  const wcScript = `
import sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from datetime import datetime, timezone
from vega.store import connect_local
from vega.sources import cups, worldcup
import worldcup_samples
now = datetime(2026, 11, 18, tzinfo=timezone.utc)
db = connect_local(sys.argv[3])
archive = {"name": "World Cup 1974", "season": "1974", "source": {"name": "OpenFootball", "url": "https://github.com/openfootball/worldcup.json"}, "matches": [
    {"round": "Final", "date": "1974-07-07", "team1": "West Germany", "team2": "Netherlands", "score": [2, 1]},
    {"round": "Matchday 1", "group": "Group 1", "date": "1974-06-14", "team1": "USA", "team2": "Sweden", "score": {"ft": [1, 1], "et": [1, 1], "p": [4, 5]}},
    {"round": "Matchday 1", "group": "Group 2", "date": "1974-06-13", "team1": "Brazil", "team2": "Yugoslavia", "score": [0, 0]}]}
files = worldcup_samples.texts()
worldcup.FILES, worldcup.COMMIT = worldcup_samples.digests(files), "a" * 40
with db.transaction():
    cups.save(db, "open-cups", "world-cup-history", "1974", archive, now)
    worldcup.run(db, lambda url, as_text=False: files[url.rsplit("/", 1)[1][:-4]], "worldcup", now)
`;
  const wc = spawnSync("python3", ["-c", wcScript, backend, tests, DSN], { encoding: "utf8" });
  assert.equal(wc.status, 0, wc.stderr);
});
after(() => owner?.end());

test("W2A-PR1..PR7: profiles.mjs batched query counts, multi-competition /physical N+1 fix, strict versions & 304/404 parity", { skip }, async () => {
  const { ask } = traced();

  // W2A-PR1: /players/{id}/style -> 2 statements (data_version + 1)
  const style = await ask("/api/players/p_aaaab1/style?season=2025/2026");
  assert.equal(style.status, 200);
  assert.equal(style.statements.length, 2, `/style ran ${style.statements.length} statements (expected 2)`);
  assert.equal(style.body.data.zones.matches, 2);
  const style304 = await ask("/api/players/p_aaaab1/style?season=2025/2026", { "if-none-match": style.etag });
  assert.deepEqual([style304.status, style304.statements.length], [304, 1]);
  assert.equal((await ask("/api/players/p_aaaab3/style?season=2025/2026")).status, 404);

  // W2A-PR2: /players/{id}/injuries -> 2 statements (data_version + 1)
  const inj = await ask("/api/players/p_aaaab1/injuries");
  assert.equal(inj.status, 200);
  assert.equal(inj.statements.length, 2, `/injuries ran ${inj.statements.length} statements (expected 2)`);
  assert.equal(inj.body.data.injuries.length, 2);
  assert.equal(inj.body.data.injuries[0].kind, "suspension");
  assert.equal(inj.body.data.injuries[1].kind, "injury");
  assert.deepEqual([(await ask("/api/players/p_aaaab1/injuries", { "if-none-match": inj.etag })).status, 1], [304, 1]);
  assert.equal((await ask("/api/players/p_aaaab4/injuries")).status, 404);

  // W2A-PR3: /players/{id}/transfers -> 1 statement (non-versioned profile-v1)
  const tr = await ask("/api/players/p_aaaab2/transfers");
  assert.equal(tr.status, 200);
  assert.equal(tr.statements.length, 1, `/transfers ran ${tr.statements.length} statements (expected 1)`);
  assert.deepEqual(tr.body.data.transfers.map((t) => [t.kind, t.feeEur]), [["loan_return", null], ["transfer", 1500000]]);
  assert.equal((await ask("/api/players/p_aaaab2/transfers", { "if-none-match": tr.etag })).status, 304);
  assert.equal((await ask("/api/players/p_aaaab4/transfers")).status, 404);

  // W2A-PR4: /players/{id}/physical across 2 competitions -> 2 statements (data_version + 1; zero N+1!)
  const phys = await ask("/api/players/p_aaaab1/physical?season=2025/2026");
  assert.equal(phys.status, 200);
  assert.equal(phys.body.data.competitions.length, 2, "must cover 2 competitions");
  assert.equal(phys.statements.length, 2, `/physical (2 comps) ran ${phys.statements.length} statements (expected 2, eliminating N+1)`);
  assert.deepEqual(phys.body.data.competitions.map((c) => c.name), ["Ligue 1", "Coupe Physique"]);
  const phys304 = await ask("/api/players/p_aaaab1/physical?season=2025/2026", { "if-none-match": phys.etag });
  assert.deepEqual([phys304.status, phys304.statements.length], [304, 1]);

  // W2A-PR5: /teams/{id}/absences -> 2 statements (data_version + 1, keeps clock: day)
  const tabs = await ask("/api/teams/t_aaaaa1/absences");
  assert.equal(tabs.status, 200);
  assert.equal(tabs.statements.length, 2, `/teams/.../absences ran ${tabs.statements.length} statements (expected 2)`);
  assert.deepEqual(tabs.body.data.squad, { players: 2, read: 2 });
  assert.equal(tabs.body.data.absences.length, 2);
  assert.equal((await ask("/api/teams/t_aaaaa2/absences")).status, 200);
  assert.equal((await ask("/api/teams/t_zzzzz9/absences")).status, 404);
  const tabs304 = await ask("/api/teams/t_aaaaa1/absences", { "if-none-match": tabs.etag });
  assert.deepEqual([tabs304.status, tabs304.statements.length], [304, 1]);

  // W2A-PR6: /matches/{id}/absences -> 2 statements (data_version + 1, zero SQL now())
  const mabs = await ask("/api/matches/m_aaaaa5/absences");
  assert.equal(mabs.status, 200);
  assert.equal(mabs.statements.length, 2, `/matches/.../absences ran ${mabs.statements.length} statements (expected 2)`);
  assert.equal(mabs.body.data.on, "2025-09-05");
  assert.equal((await ask("/api/matches/m_zzzzz9/absences")).status, 404);
  const mabs304 = await ask("/api/matches/m_aaaaa5/absences", { "if-none-match": mabs.etag });
  assert.deepEqual([mabs304.status, mabs304.statements.length], [304, 1]);
  // Verify § 79.1 JS wall-clock gate (FM-3): m_aaaaa6 (not_started, kickoff 2025-09-20) is 404 before kickoff, 200 after.
  const clockStmts = [];
  const clockRead = async (sql, ...rest) => { clockStmts.push(sql); return context.reader.read(sql, ...rest); };
  const preKickoff = createProfileRoute(clockRead, { versioned: createDataVersions(clockRead, { strict: true }), now: () => NOW });
  await assert.rejects(
    () => preKickoff(new Request("https://api.test/api/matches/m_aaaaa6/absences"), "/api/matches/m_aaaaa6/absences", new URLSearchParams()),
    (err) => err?.status === 404,
  );
  assert.equal(clockStmts.length, 2, `pre-kickoff /matches/.../absences ran ${clockStmts.length} statements (expected 2)`);
  const postKickoff = await ask("/api/matches/m_aaaaa6/absences");
  assert.deepEqual([postKickoff.status, postKickoff.statements.length], [200, 2]);

  // W2A-PR7: /teams/{id}/substitutions -> 2 statements (data_version + 1)
  const subs = await ask("/api/teams/t_aaaaa1/substitutions?season=2025/2026");
  assert.equal(subs.status, 200);
  assert.equal(subs.statements.length, 2, `/substitutions ran ${subs.statements.length} statements (expected 2)`);
  const subs304 = await ask("/api/teams/t_aaaaa1/substitutions?season=2025/2026", { "if-none-match": subs.etag });
  assert.deepEqual([subs304.status, subs304.statements.length], [304, 1]);
});

test("W2A-RK1..RK10: rankings.mjs batched query counts, timestamp fidelity & 304/404 parity", { skip }, async () => {
  const { ask } = traced();

  // W2A-RK1: /api/rankings/leagues -> 2 statements
  const leagues = await ask("/api/rankings/leagues");
  assert.equal(leagues.status, 200);
  assert.equal(leagues.statements.length, 2, `/rankings/leagues ran ${leagues.statements.length} (expected 2)`);
  assert.match(leagues.body.method.computedAt, ISO_UTC);

  // W2A-RK2: /api/forecasts/match -> 2 statements
  const fm = await ask("/api/forecasts/match?match=m_aaaaa6");
  assert.equal(fm.status, 200);
  assert.equal(fm.statements.length, 2, `/forecasts/match ran ${fm.statements.length} (expected 2)`);
  assert.match(fm.body.model.fittedAt, ISO_UTC);
  assert.ok(Array.isArray(fm.body.forecast.grid));
  assert.equal((await ask("/api/forecasts/match?match=m_zzzzz9")).status, 404);

  // W2A-RK3: /api/forecasts/odds -> 2 statements
  const odds = await ask("/api/forecasts/odds?match=m_aaaaa6");
  assert.equal(odds.status, 200);
  assert.equal(odds.statements.length, 2, `/forecasts/odds ran ${odds.statements.length} (expected 2)`);
  assert.match(odds.body.bookmakers[0].updatedAt, ISO_UTC);
  assert.match(odds.body.bookmakers[0].readAt, ISO_UTC);
  assert.ok(odds.body.vega);

  // W2A-RK4: /api/forecasts/swap -> 3 statements with estimate, 2 statements on reason short-circuit
  const swapFull = await ask("/api/forecasts/swap?season=2025/2026&out=p_aaaab2&in=p_aaaab1");
  assert.equal(swapFull.status, 200);
  assert.equal(swapFull.statements.length, 3, `/forecasts/swap full ran ${swapFull.statements.length} (expected 3)`);
  assert.match(swapFull.body.model.fittedAt, ISO_UTC);
  assert.ok(swapFull.body.estimate);
  const swapShort = await ask("/api/forecasts/swap?season=2025/2026&out=p_aaaab1&in=p_aaaab3");
  assert.equal(swapShort.status, 200);
  assert.equal(swapShort.body.reason, "goalkeeper");
  assert.equal(swapShort.statements.length, 2, `/forecasts/swap short-circuit ran ${swapShort.statements.length} (expected 2)`);

  // W2A-RK5..RK10: all 2 statements (data_version + 1)
  for (const [label, path, check] of [
    ["power/player", "/api/rankings/power/player?season=2025/2026&player=p_aaaab1", (b) => assert.equal(b.player.roleCount, 1)],
    ["level/player", "/api/rankings/level/player?season=2025/2026&player=p_aaaab1", (b) => assert.match(b.method.computedAt, ISO_UTC)],
    ["award/player", "/api/rankings/award/player?season=2025/2026&player=p_aaaab1", (b) => { assert.match(b.method.computedAt, ISO_UTC); assert.ok(b.player.honours.length >= 1); }],
    ["round", "/api/rankings/round?competition=l_3FJFUl&season=2025/2026", (b) => { assert.match(b.round.closedAt, ISO_UTC); assert.ok(b.race.length >= 1); }],
    ["round explicit", "/api/rankings/round?competition=l_3FJFUl&season=2025/2026&round=r1&race=all", (b) => assert.equal(b.round.key, "r1")],
    ["index", "/api/rankings/index", (b) => { assert.match(b.retrievedAt, ISO_UTC); assert.ok(b.clubMapping.linked >= 1); }],
    ["edition uefa-clubs", "/api/rankings/edition?kind=uefa-clubs&edition=2026", (b) => { assert.match(b.retrievedAt, ISO_UTC); assert.ok(b.rows.length >= 1); }],
    ["associations", "/api/rankings/associations?year=2026", (b) => { assert.match(b.retrievedAt, ISO_UTC); assert.ok(b.rows[0].sourceRow.seasonRankings.length >= 1); }],
  ]) {
    const r = await ask(path);
    assert.equal(r.status, 200, label);
    assert.equal(r.statements.length, 2, `${label} ran ${r.statements.length} statements (expected 2)`);
    check(r.body);
    const hit = await ask(path, { "if-none-match": r.etag });
    assert.deepEqual([hit.status, hit.statements.length], [304, 1], `${label} 304`);
  }
});

test("W2A-WC1 & W2A-CP1..CP2: worldcup.mjs (5->1) and cups.mjs batched query counts & parity", { skip }, async () => {
  const { ask } = traced();

  // W2A-WC1: /api/worldcup/matches/{key} -> 2 statements (data_version + 1)
  for (const key of ["M-1974-38", "M-1974-01"]) {
    const wc = await ask(`/api/worldcup/matches/${key}`);
    assert.equal(wc.status, 200, key);
    assert.equal(wc.statements.length, 2, `/worldcup/matches/${key} ran ${wc.statements.length} (expected 2)`);
    assert.ok(wc.body.data.credit?.license);
    const hit = await ask(`/api/worldcup/matches/${key}`, { "if-none-match": wc.etag });
    assert.deepEqual([hit.status, hit.statements.length], [304, 1], `${key} 304`);
  }
  assert.equal((await ask("/api/worldcup/matches/M-1974-99")).status, 404);

  // W2A-CP1: /api/cups/edition (1 SQL) & /api/cup-snapshot?kind=edition (2 SQL) across formats
  const { cups } = (await ask("/api/cups/index")).body;
  const cupId = (key, format) => cups.find((c) => c.key === key && c.format === format)?.id;
  for (const [key, format, season] of [
    ["euro", "matches-v1", "2024"],
    ["euro", "matches-v1", "2028"],
    ["germany-cup", "rounds-v1", "2025/2026"],
    ["nations-league", "results-v1", "2026/2027"],
    ["ENG_1_premier-league", "table-v1", "2026/2027"],
  ]) {
    const id = cupId(key, format);
    assert.ok(id, `cup ${key} (${format})`);
    const ed = await ask(`/api/cups/edition?competition=${id}&season=${encodeURIComponent(season)}`);
    assert.equal(ed.status, 200, `${key} edition`);
    assert.equal(ed.statements.length, 1, `/cups/edition ${key} ran ${ed.statements.length} (expected 1)`);
    const snap = await ask(`/api/cup-snapshot?kind=edition&competition=${id}&season=${encodeURIComponent(season)}`);
    assert.equal(snap.status, 200, `${key} snapshot`);
    assert.equal(snap.statements.length, 2, `/cup-snapshot ${key} ran ${snap.statements.length} (expected 2)`);
    assert.match(snap.body.worker.checkedAt, ISO_UTC);
    assert.match(snap.body.worker.updatedAt, ISO_UTC);
    const hit = await ask(`/api/cup-snapshot?kind=edition&competition=${id}&season=${encodeURIComponent(season)}`, { "if-none-match": snap.etag });
    assert.deepEqual([hit.status, hit.statements.length], [304, 1], `${key} snapshot 304`);
  }

  // W2A-CP2: /api/cup-index, /api/cup-table (fixtures), /api/cup-snapshot?kind=native -> 2 statements each
  for (const path of [
    "/api/cup-index?kind=supplemental",
    "/api/cup-table?competition=ENG_1_premier-league&season=2026%2F2027&kind=fixtures",
    "/api/cup-snapshot?kind=native&competition=l_3FJFUl&season=2025/2026",
  ]) {
    const r = await ask(path);
    assert.equal(r.status, 200, path);
    assert.equal(r.statements.length, 2, `${path} ran ${r.statements.length} (expected 2)`);
    const hit = await ask(path, { "if-none-match": r.etag });
    assert.deepEqual([hit.status, hit.statements.length], [304, 1], `${path} 304`);
  }
});

test("W2A-MD1..MD6: match-details.mjs batched query counts, h2h timestamp fidelity & PLAYERS_SPEC preservation", { skip }, async () => {
  // Re-seed dedicated match m_08LEIz (runs last so earlier seed.py assertions are untouched).
  const seed = spawnSync("python3", [fileURLToPath(new URL("./seed_match.py", import.meta.url)), DSN], { encoding: "utf8" });
  assert.equal(seed.status, 0, seed.stderr);
  const refresh = spawnSync("python3", ["-c",
    "import sys; from vega.store import connect_local; db=connect_local(sys.argv[1]); db.execute('SELECT agg.refresh_match_zeros(id) FROM core.competition_seasons'); db.close()",
    DSN], { cwd: fileURLToPath(new URL("../../", import.meta.url)), encoding: "utf8" });
  assert.equal(refresh.status, 0, refresh.stderr);

  const { ask } = traced();
  const BASE = "/api/matches/m_08LEIz";

  // Versioned routes: data_version + FIXTURE_SQL + 1 batched body query = 3 total (304 in 1!)
  for (const suffix of ["/lineups", "/players", "/players/display"]) {
    const r = await ask(BASE + suffix);
    assert.equal(r.status, 200, suffix);
    assert.equal(r.statements.length, 3, `${suffix} ran ${r.statements.length} statements (expected 3: data_version + fixture + 1)`);
    assert.match(r.etag, /^W\/"match-(?:lineups|players|display)-v2-/, suffix);
    const hit = await ask(BASE + suffix, { "if-none-match": r.etag });
    assert.deepEqual([hit.status, hit.statements.length], [304, 1], `${suffix} 304`);
  }

  // Non-versioned routes: FIXTURE_SQL + 1 batched body query = 2 total (304 & HEAD in 1!)
  for (const suffix of ["/stats", "/players/halves", "/h2h"]) {
    const r = await ask(BASE + suffix);
    assert.equal(r.status, 200, suffix);
    assert.equal(r.statements.length, 2, `${suffix} ran ${r.statements.length} statements (expected 2: fixture + 1)`);
    const hit = await ask(BASE + suffix, { "if-none-match": r.etag });
    assert.deepEqual([hit.status, hit.statements.length], [304, 1], `${suffix} 304`);
    const head = await ask(BASE + suffix, {}, "HEAD");
    assert.deepEqual([head.status, head.statements.length], [200, 1], `${suffix} HEAD`);
    if (suffix === "/h2h") {
      assert.ok(r.body.data.recent_matches.length > 0);
      for (const m of r.body.data.recent_matches) {
        if (m.time_utc != null) assert.match(m.time_utc, ISO_UTC, "h2h time_utc must match Date.toISOString()");
      }
    }
  }
});
