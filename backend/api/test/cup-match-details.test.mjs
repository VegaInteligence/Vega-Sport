// GH #376 / VI-198 (docs/audits/2026-12-04/cup-match-details-failure-modes.md, CMD-01..CMD-06).
// Written BEFORE the migration and route changes (AGENTS.md):
// - CMD-01: uncollected & CSV-only (open-matchday without match_coverage) cup matches omit `id`.
// - CMD-02: collected cup matches expose `id` across all 4 cup formats (matches-v1, results-v1, rounds-v1, table-v1)
//           and in /api/nations/{id}.
// - CMD-03: single-match detail routes (/summary, /lineups, /events, /shots, /stats, /players, /players/display,
//           /absences, /api/rankings/match) resolve collected cup matches and return 404 for uncollected/archive matches.
// - CMD-04: PitchAPI-era catalog/fixture/manifest reads stay 100% isolated from cup editions.
// - CMD-05: merged-team FK resolution and edition-accurate cup_name ("Euro 2024", not "Euro 2028").
// - CMD-06: strict data-version ETag 304 + invalidation on core.match_coverage writes.
import { before, after, test } from "node:test";
import assert from "node:assert/strict";
import pg from "pg";
import { context, get, skip } from "./context.mjs";

const DSN = process.env.VEGA_V2_API_NODE_TEST_DSN;
const REF_SPAIN_CREST = `https://media.vega.invalid/sha256/${"5c".repeat(32)}.png`;
const REF_ENG_CREST = `https://media.vega.invalid/sha256/${"6d".repeat(32)}.png`;

let owner;
const ids = {};

async function cupId(key, format) {
  const { cups } = (await get("/api/cups/index")).body;
  return cups.find((c) => c.key === key && c.format === format)?.id;
}

async function seedOptaDetails(x, matchRow, { withShot = true, withEvent = true, withGrade = false } = {}) {
  const { id: mid, season_id: sid, home_team_id: htid, away_team_id: atid } = matchRow;
  await x(
    `INSERT INTO core.match_coverage(season_id, match_id, lineups, player_stats, team_stats, shots, events)
     VALUES ($1, $2, 'ok', 'ok', 'ok', $3, $4)
     ON CONFLICT (season_id, match_id) DO UPDATE
       SET lineups='ok', player_stats='ok', team_stats='ok', shots=$3, events=$4`,
    [sid, mid, withShot ? "ok" : "unavailable", withEvent ? "ok" : "unavailable"],
  );
  await x(
    `INSERT INTO core.lineups(season_id, match_id, team_id, side, formation, confirmed)
     VALUES ($1, $2, $3, 'home', '4-3-3', true), ($1, $2, $4, 'away', '4-2-3-1', true)
     ON CONFLICT (season_id, match_id, team_id) DO NOTHING`,
    [sid, mid, htid, atid],
  );
  await x(
    `INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, lineup_order, shirt_number, position_id, is_captain)
     VALUES ($1, $2, $3, 101, true, 1, 19, 91, false), ($1, $2, $4, 104, true, 1, 9, 81, true)
     ON CONFLICT (season_id, match_id, player_id) DO NOTHING`,
    [sid, mid, htid, atid],
  );
  await x(
    `INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, position_id, minutes_played, goals, assists, total_shots, shots_on_target, touches)
     VALUES ($1, $2, $3, 101, 91, 90, 1, 1, 3, 2, 55), ($1, $2, $4, 104, 81, 90, 1, 0, 2, 1, 41)
     ON CONFLICT (season_id, match_id, player_id) DO NOTHING`,
    [sid, mid, htid, atid],
  );
  await x(
    `INSERT INTO core.team_match_stats(season_id, match_id, team_id, period, total_shots, shots_on_target, possession_pct, corners)
     VALUES ($1, $2, $3, 'all', 15, 6, 65, 10), ($1, $2, $4, 'all', 9, 3, 35, 2)
     ON CONFLICT (season_id, match_id, team_id, period) DO UPDATE
       SET total_shots=EXCLUDED.total_shots, shots_on_target=EXCLUDED.shots_on_target,
           possession_pct=EXCLUDED.possession_pct, corners=EXCLUDED.corners`,
    [sid, mid, htid, atid],
  );
  if (withEvent) {
    await x(
      `INSERT INTO core.match_events(season_id, match_id, seq, event_type, minute, period, team_id, player_id, score_home, score_away)
       VALUES ($1, $2, 1, 'goal', 47, 'second_half', $3, 101, 1, 0)
       ON CONFLICT (season_id, match_id, seq) DO NOTHING`,
      [sid, mid, htid],
    );
  }
  if (withShot) {
    await x(
      `INSERT INTO core.shots(season_id, match_id, shot_no, provider_shot_key, team_id, player_id, outcome, body_part, situation, period, x, y, xg, minute, is_on_target, is_inside_box)
       VALUES ($1, $2, 1, '990001', $3, 101, 'goal', 'left_foot', 'regular_play', 'second_half', 94.5, 36.2, 0.24, 47, true, true)
       ON CONFLICT (season_id, match_id, shot_no) DO NOTHING`,
      [sid, mid, htid],
    );
  }
  if (withGrade) {
    const run = (await x("SELECT max(id) AS id FROM agg.power_runs")).rows[0]?.id;
    if (run) {
      await x(
        `INSERT INTO agg.player_match_grades(season_id, match_id, player_id, team_id, role, minutes, z, grade, run_id)
         VALUES ($1, $2, 101, $3, 'centre_forward', 90, 1.8, 84.5, $4)
         ON CONFLICT (season_id, match_id, player_id) DO NOTHING`,
        [sid, mid, htid, run],
      );
    }
  }
}

before(async () => {
  if (skip) return;
  owner = new pg.Client({ connectionString: DSN });
  await owner.connect();
  const x = (sql, values = []) => owner.query(sql, values);

  // Locate seeded cup matches across all 4 cup formats.
  const findCupMatch = async (cupKey, homeName, awayName) => {
    const { rows } = await x(
      `SELECT m.id, m.season_id, m.home_team_id, m.away_team_id, m.competition_season_id
       FROM core.matches m
       JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
       LEFT JOIN core.teams ht ON ht.id = m.home_team_id
       LEFT JOIN core.teams awt ON awt.id = m.away_team_id
       WHERE cs.cup_key = $1
         AND coalesce(m.home_team_name, ht.name) = $2
         AND coalesce(m.away_team_name, awt.name) = $3`,
      [cupKey, homeName, awayName],
    );
    assert.equal(rows.length, 1, `expected match ${cupKey} ${homeName} - ${awayName}`);
    return rows[0];
  };

  const euroFinal = await findCupMatch("open-cups:euro:2024", "Spain", "England");
  const euroOpen = await findCupMatch("open-cups:euro:2024", "Germany", "Scotland");
  const afconOpen = await findCupMatch("nations-results:afcon:2023", "Ivory Coast", "Guinea-Bissau");
  const afconOther = await findCupMatch("nations-results:afcon:2023", "Nigeria", "Equatorial Guinea");
  const dfbFinal = await findCupMatch("openligadb:germany-cup:2025/2026", "FC Bayern München", "VfB Stuttgart");
  const dfbQf = await findCupMatch("openligadb:germany-cup:2025/2026", "Hertha BSC", "SC Freiburg");
  const nationsMatch = await findCupMatch("nations-results:nations-league:2026/2027", "Écosse", "Suisse");
  const ofbMatch = (
    await x(
      `SELECT m.id, m.season_id, m.home_team_id, m.away_team_id, m.competition_season_id, m.home_team_name, m.away_team_name
       FROM core.matches m
       JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
       WHERE cs.cup_key = 'open-matchday:AUT_CUP_ofb-cup:2026/2027' AND m.status = 'finished'
         AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL
       ORDER BY m.archive_position LIMIT 1`,
    )
  ).rows[0];
  assert.ok(ofbMatch, "expected finished OFB Cup match");

  // Ensure Euro 2024 final teams are national teams & test CMD-05 merged_into on Spain's team FK.
  await x(
    `INSERT INTO core.assets(id, kind, source_url, s3_key, content_type)
     VALUES (9501, 'crest', $1, $2, 'image/png'), (9502, 'crest', $3, $4, 'image/png')`,
    [REF_SPAIN_CREST, `sources/v2/images/${"5c".repeat(32)}.png`, REF_ENG_CREST, `sources/v2/images/${"6d".repeat(32)}.png`],
  );
  // Canonical Spain team (with crest) + merge Euro's home_team_id into it so CMD-05 merged_into is exercised!
  // Also insert an uncollected copy on canonical Spain (9501) vs England on 2024-07-14 in a separate cup edition
  // so P1-4 verifies both kept-nation lookup AND mixed canonical/merged deduplication preferring has_cup_detail.
  await x("INSERT INTO core.teams(id, name, is_national, crest_asset_id) VALUES (9501, 'Spain', true, 9501)");
  await x("UPDATE core.teams SET merged_into = 9501, is_national = true WHERE id = $1", [euroFinal.home_team_id]);
  await x("UPDATE core.teams SET is_national = true, crest_asset_id = 9502 WHERE id = $1", [euroFinal.away_team_id]);
  await x("UPDATE core.teams SET is_national = true WHERE id IN ($1, $2)", [euroOpen.home_team_id, euroOpen.away_team_id]);
  await x("INSERT INTO core.competitions(id, name, kind) VALUES (9599, 'Internationals', 'international')");
  const { rows: [dupCs] } = await x(
    `INSERT INTO core.competition_seasons(competition_id, season_id, native_label, cup_key, cup_name)
     VALUES (9599, $1, '2023/2024', 'nations-results:internationals:2023/2024', 'Internationals')
     RETURNING id`,
    [euroFinal.season_id],
  );
  await x(
    `INSERT INTO core.matches(season_id, competition_season_id, match_date, kickoff_at, status,
       home_team_id, away_team_id, home_team_name, away_team_name, home_score, away_score, archive_position, source)
     SELECT $1, $2, '2024-07-14', '2024-07-14T19:00:00Z', 'finished',
       9501, $3, 'Spain', 'England', 2, 1, 99, source
     FROM core.matches WHERE season_id = $1 AND id = $4`,
    [euroFinal.season_id, dupCs.id, euroFinal.away_team_id, euroFinal.id],
  );

  // Ensure season partitions exist for 2023 (Euro 2024 / AFCON 2023) before inserting match detail rows.
  for (const sid of new Set([euroFinal.season_id, afconOpen.season_id, dfbFinal.season_id, nationsMatch.season_id, ofbMatch.season_id])) {
    await x("SELECT core.ensure_season_partitions($1)", [sid]);
  }

  // Seed Opta match_coverage + details onto 1 match per cup format (leaving siblings uncollected!).
  await seedOptaDetails(x, euroFinal, { withShot: true, withEvent: true, withGrade: false });
  await seedOptaDetails(x, afconOpen, { withShot: true, withEvent: true });
  await seedOptaDetails(x, dfbFinal, { withShot: true, withEvent: true });
  await seedOptaDetails(x, nationsMatch, { withShot: false, withEvent: true });
  await seedOptaDetails(x, ofbMatch, { withShot: false, withEvent: true });

  const pub = async (mid) => (await x("SELECT api.public_id('match', $1) AS id", [mid])).rows[0].id;
  ids.euroFinal = { ...euroFinal, publicId: await pub(euroFinal.id) };
  ids.euroOpen = { ...euroOpen, publicId: await pub(euroOpen.id) };
  ids.afconOpen = { ...afconOpen, publicId: await pub(afconOpen.id) };
  ids.afconOther = { ...afconOther, publicId: await pub(afconOther.id) };
  ids.dfbFinal = { ...dfbFinal, publicId: await pub(dfbFinal.id) };
  ids.dfbQf = { ...dfbQf, publicId: await pub(dfbQf.id) };
  ids.nationsMatch = { ...nationsMatch, publicId: await pub(nationsMatch.id) };
  ids.ofbMatch = { ...ofbMatch, publicId: await pub(ofbMatch.id) };
  ids.englandPublic = (await x("SELECT api.public_id('team', $1) AS id", [euroFinal.away_team_id])).rows[0].id;
  ids.germanyPublic = (await x("SELECT api.public_id('team', $1) AS id", [euroOpen.home_team_id])).rows[0].id;
});

after(() => owner?.end());

test("CMD-01 & CMD-02: all 4 cup formats emit id strictly when core.match_coverage is ok", { skip }, async () => {
  // 1. matches-v1 (open-cups:euro:2024)
  const euroComp = await cupId("euro", "matches-v1");
  const euroBody = (await get(`/api/cups/edition?competition=${euroComp}&season=2024`)).body;
  const finalRow = euroBody.matches.find((m) => m.team1 === "Spain" && m.team2 === "England");
  const openRow = euroBody.matches.find((m) => m.team1 === "Germany" && m.team2 === "Scotland");
  assert.equal(finalRow.id, ids.euroFinal.publicId);
  assert.equal("id" in openRow, false, "uncollected open-cups match must omit id");
  // /api/cup-snapshot?kind=edition carries the same id
  const euroSnap = (await get(`/api/cup-snapshot?kind=edition&competition=${euroComp}&season=2024`)).body;
  assert.equal(euroSnap.matches.find((m) => m.team1 === "Spain").id, ids.euroFinal.publicId);

  // 2. results-v1 (nations-results:afcon:2023 & nations-league:2026/2027)
  const afconComp = await cupId("afcon", "results-v1");
  const afconBody = (await get(`/api/cups/edition?competition=${afconComp}&season=2023`)).body;
  assert.equal(afconBody.matches.find((m) => m.home === "Ivory Coast").id, ids.afconOpen.publicId);
  assert.equal("id" in afconBody.matches.find((m) => m.home === "Nigeria"), false);

  const nlComp = await cupId("nations-league", "results-v1");
  const nlBody = (await get(`/api/cups/edition?competition=${nlComp}&season=2026%2F2027`)).body;
  assert.equal(nlBody.matches[0].id, ids.nationsMatch.publicId);

  // 3. rounds-v1 (openligadb:germany-cup:2025/2026)
  const dfbComp = await cupId("germany-cup", "rounds-v1");
  const dfbBody = (await get(`/api/cups/edition?competition=${dfbComp}&season=2025%2F2026`)).body;
  assert.equal(dfbBody.matches.find((m) => m.home === "FC Bayern München").id, ids.dfbFinal.publicId);
  assert.equal("id" in dfbBody.matches.find((m) => m.home === "Hertha BSC"), false);

  // 4. table-v1 (open-matchday:AUT_CUP_ofb-cup collected vs ENG_1_premier-league CSV-only)
  const ofbTable = (await get("/api/cup-table?competition=AUT_CUP_ofb-cup&season=2026%2F2027&kind=results")).body;
  const collectedOfb = ofbTable.find((r) => r.home === ids.ofbMatch.home_team_name && r.away === ids.ofbMatch.away_team_name);
  assert.equal(collectedOfb.id, ids.ofbMatch.publicId);
  const uncollectedOfb = ofbTable.filter((r) => r !== collectedOfb);
  assert.ok(uncollectedOfb.length > 0 && uncollectedOfb.every((r) => !("id" in r)));

  // CSV-only ENG_1_premier-league has team_match_stats from CSV but NO core.match_coverage -> must omit id!
  const engTable = (await get("/api/cup-table?competition=ENG_1_premier-league&season=2026%2F2027&kind=results")).body;
  assert.ok(engTable.length > 0 && engTable.every((r) => !("id" in r)), "CSV-only rows must stay non-clickable");
});

test("CMD-02 (nations): /api/nations/{id} marks collected cup matches clickable and leaves uncollected ones non-clickable", { skip }, async () => {
  const eng = (await get(`/api/nations/${ids.englandPublic}?season=2023%2F2024`)).body.data;
  const engFinals = eng.matches.filter((m) => m.date === "2024-07-14");
  assert.equal(engFinals.length, 1, "P1-4: England nation page must deduplicate mixed canonical/merged copies");
  assert.equal(engFinals[0].id, ids.euroFinal.publicId, "dedup must prefer the collected cup copy");

  const ger = (await get(`/api/nations/${ids.germanyPublic}?season=2023%2F2024`)).body.data;
  const openM = ger.matches.find((m) => m.date === "2024-06-14");
  assert.ok(openM, "Euro 2024 opener must appear on Germany nation page");
  assert.equal("id" in openM, false, "uncollected Euro match must omit id on nation page");

  // P1-4: canonical kept Spain (9501 / t_v0009501) must ALSO include its merged-FK Euro 2024 final once!
  const esp = (await get("/api/nations/t_v0009501?season=2023%2F2024")).body.data;
  const espFinals = esp.matches.filter((m) => m.date === "2024-07-14");
  assert.equal(espFinals.length, 1, "kept nation page must include merged-FK cup match exactly once");
  assert.equal(espFinals[0].id, ids.euroFinal.publicId);
  assert.equal(espFinals[0].home.id, "t_v0009501");
});

test("CMD-03 & CMD-05: match detail endpoints resolve collected cup matches with accurate cup_name and merged-team safety, and 404 uncollected ones", { skip }, async () => {
  const mid = ids.euroFinal.publicId;
  // Summary
  const sumRes = await get(`/api/matches/${mid}/summary`);
  assert.equal(sumRes.response.status, 200);
  const m = sumRes.body.data.match;
  assert.equal(sumRes.body.data.state, "ready");
  assert.equal(m.id, mid);
  assert.equal(m.league, "Euro 2024", "edition title must be Euro 2024, not Euro 2028");
  assert.equal(m.home.id, "t_v0009501", "merged home team resolves to canonical kept team");
  assert.equal(m.home.imageUrl, REF_SPAIN_CREST, "merged home team carries kept team crest");
  assert.equal(m.away.imageUrl, REF_ENG_CREST);
  assert.equal(m.home.formation, "4-3-3");
  assert.equal(m.shots.length, 1);
  assert.equal(m.shots[0].teamId, "t_v0009501", "P1-1: summary shot teamId must resolve merged home team to canonical kept id");
  assert.equal(m.coverage.players, true);
  assert.equal(m.coverage.shots, true);

  // Match header & all collected families
  assert.equal((await get(`/api/matches/${mid}`)).response.status, 200);
  const lu = await get(`/api/matches/${mid}/lineups`);
  assert.equal(lu.response.status, 200);
  assert.equal(lu.body.data.home_team.id, "t_v0009501");
  assert.equal(lu.body.data.home.starters.length, 1);
  assert.equal(lu.body.data.away.starters.length, 1);

  const ev = await get(`/api/matches/${mid}/events`);
  assert.equal(ev.response.status, 200);
  assert.equal(ev.body.data.events.length, 1);
  assert.equal(ev.body.data.events[0].team_id, "t_v0009501", "merged home event must map to canonical team_id");

  const sh = await get(`/api/matches/${mid}/shots`);
  assert.equal(sh.response.status, 200);
  const allShots = sh.body.data.periods.flatMap((p) => p.shots);
  assert.equal(allShots.length, 1);
  assert.equal(allShots[0].team_id, "t_v0009501", "merged home shot must map to canonical team_id");

  const st = await get(`/api/matches/${mid}/stats`);
  assert.equal(st.response.status, 200);
  assert.equal(st.body.data.home_team.id, "t_v0009501");
  assert.ok(st.body.data.periods.length >= 1);

  const pl = await get(`/api/matches/${mid}/players`);
  assert.equal(pl.response.status, 200);
  assert.equal(pl.body.data.length, 2);
  assert.equal(pl.body.data[0].team_id, "t_v0009501", "home player sorted first with canonical team_id");

  const pld = await get(`/api/matches/${mid}/players/display`);
  assert.equal(pld.response.status, 200);
  assert.equal(pld.body.data.length, 2);
  assert.equal(pld.body.data[0].team_id, "t_v0009501");

  // Ungraded cup match returns 404 cleanly on /api/rankings/match
  assert.equal((await get(`/api/rankings/match?match=${mid}`)).response.status, 404);

  // Uncollected cup match MUST still return 404 on summary and details!
  assert.equal((await get(`/api/matches/${ids.euroOpen.publicId}/summary`)).response.status, 404);
  assert.equal((await get(`/api/matches/${ids.euroOpen.publicId}/lineups`)).response.status, 404);
});

test("CMD-04: PitchAPI-era manifest and /api/fixtures stay 100% isolated from cup editions", { skip }, async () => {
  const manifest = (await get("/api/dashboard/manifest")).body;
  assert.deepEqual(manifest.competitions.map((c) => c.id), ["l_3FJFUl"]);
  assert.deepEqual((await get("/api/fixtures?season=2023/2024")).body.data.matches, []);
});

test("CMD-06: core.match_coverage update invalidates cup edition ETag (304 -> 200)", { skip }, async () => {
  const euroComp = await cupId("euro", "matches-v1");
  const path = `/api/cup-snapshot?kind=edition&competition=${euroComp}&season=2024`;
  const first = await get(path);
  assert.equal(first.response.status, 200);
  const etag = first.response.headers.get("etag");
  assert.ok(etag);
  const cached = await get(path, { "if-none-match": etag });
  assert.equal(cached.response.status, 304);

  // Now mark the Euro opener as collected -> ETag must invalidate and emit id!
  await seedOptaDetails(
    (sql, vals) => owner.query(sql, vals),
    ids.euroOpen,
    { withShot: false, withEvent: true },
  );
  const after = await get(path, { "if-none-match": etag });
  assert.equal(after.response.status, 200, "coverage change must invalidate cached cup snapshot ETag");
  assert.equal(after.body.matches.find((m) => m.team1 === "Germany").id, ids.euroOpen.publicId);
  assert.equal((await get(`/api/matches/${ids.euroOpen.publicId}/summary`)).response.status, 200);
});
