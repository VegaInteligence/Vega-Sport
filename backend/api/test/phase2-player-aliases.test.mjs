// Phase 2 (PN-52 / Migration 197): historical PitchAPI player key redirects across
// /api/player-honours, /api/scouting/routes alias fan-out + ETag sensitivity, home.mjs unified canonical key, and core.player_native_aliases.
import { test } from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import pg from "pg";
import { get, skip } from "./context.mjs";

const DSN = process.env.VEGA_V2_API_NODE_TEST_DSN;

test("PN-52: historical PitchAPI player key resolves in player-honours, scouting/routes fan-out + ETag, and native aliases (with cleanup)", { skip }, async () => {
  const admin = new pg.Client({ connectionString: DSN });
  await admin.connect();
  let p1Id;
  let p2Id;
  let insertedOldKey = false;
  let insertedNativeAlias = false;
  let priorOldKey = null;
  try {
    const res = await admin.query(
      "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='pitchapi' AND provider_key='p_aaaab1' AND is_current",
    );
    assert.equal(res.rows.length, 1);
    p1Id = res.rows[0].entity_id;
    const r2 = await admin.query(
      "SELECT entity_id FROM core.provider_ids WHERE entity_type='player' AND provider='pitchapi' AND provider_key='p_aaaab2' AND is_current",
    );
    p2Id = r2.rows[0].entity_id;

    // Capture ETag BEFORE attaching p_old52a so we verify ETag changes when alias resolution changes!
    const scoutBefore = await get("/api/scouting/routes?player=p_aaaab1,p_old52a&team=t_aaaaa2");
    assert.equal(scoutBefore.response.status, 200);
    assert.equal(scoutBefore.body.routes.p_old52a, undefined);
    const etagBefore = scoutBefore.response.headers.get("etag");

    // Track pre-existing state so cleanup ONLY deletes rows inserted by this test!
    const existingOld = await admin.query(
      "SELECT entity_id, is_current FROM core.provider_ids WHERE entity_type='player' AND provider='pitchapi' AND provider_key='p_old52a'",
    );
    if (existingOld.rows.length > 0) {
      priorOldKey = existingOld.rows[0];
    } else {
      insertedOldKey = true;
    }

    // Attach a retired historical PitchAPI key 'p_old52a' onto p_aaaab1 (as produced by dual PitchAPI key merge)
    await admin.query(
      `INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current)
       VALUES ('player', 'pitchapi', 'p_old52a', $1, false)
       ON CONFLICT (entity_type, provider, provider_key) DO UPDATE SET entity_id = EXCLUDED.entity_id, is_current = false`,
      [p1Id],
    );
    // Register a promoted native alias for p1Id so p_v{p1Id:07d} also resolves
    const naIns = await admin.query(
      "INSERT INTO core.player_native_aliases(player_id) VALUES ($1) ON CONFLICT DO NOTHING RETURNING player_id",
      [p1Id],
    );
    insertedNativeAlias = naIns.rows.length > 0;

    // 1. /api/player-honours resolves retired PitchAPI key AND promoted native handle identically to current key
    const canonHonours = await get("/api/player-honours?id=p_aaaab1");
    assert.equal(canonHonours.response.status, 200);
    const retiredHonours = await get("/api/player-honours?id=p_old52a");
    assert.equal(retiredHonours.response.status, 200);
    assert.deepEqual(retiredHonours.body, canonHonours.body);

    const nativeKey = `p_v${String(p1Id).padStart(7, "0")}`;
    const nativeHonours = await get(`/api/player-honours?id=${nativeKey}`);
    assert.equal(nativeHonours.response.status, 200);
    assert.deepEqual(nativeHonours.body, canonHonours.body);

    // 2. /api/scouting/routes with BOTH current and retired aliases requested returns BOTH keys AND a fresh ETag!
    const scout = await get("/api/scouting/routes?player=p_aaaab1,p_old52a&team=t_aaaaa2");
    assert.equal(scout.response.status, 200);
    assert.notEqual(scout.response.headers.get("etag"), etagBefore, "scouting/routes ETag must change when alias resolution changes");
    assert.deepEqual(scout.body.routes.p_aaaab1, { "2025/2026": ["l_3FJFUl"] });
    assert.deepEqual(scout.body.routes.p_old52a, { "2025/2026": ["l_3FJFUl"] });

    // 3. Unissued p_v* handle for another PitchAPI-backed active player (p_aaaab2) still returns 404
    const unissuedKey = `p_v${String(p2Id).padStart(7, "0")}`;
    assert.equal((await get(`/api/player-honours?id=${unissuedKey}`)).response.status, 404);
  } finally {
    // Clean up ONLY rows inserted/modified by this test so pre-existing fixtures are never destroyed!
    if (insertedOldKey) {
      await admin.query("DELETE FROM core.provider_ids WHERE entity_type='player' AND provider='pitchapi' AND provider_key='p_old52a'");
    } else if (priorOldKey != null) {
      await admin.query(
        "UPDATE core.provider_ids SET entity_id = $1, is_current = $2 WHERE entity_type='player' AND provider='pitchapi' AND provider_key='p_old52a'",
        [priorOldKey.entity_id, priorOldKey.is_current],
      );
    }
    if (insertedNativeAlias && p1Id != null) {
      await admin.query("DELETE FROM core.player_native_aliases WHERE player_id = $1", [p1Id]);
    }
    await admin.end();
  }
});

test("PN-56l: scouting/routes ETag changes on same-root appearance + player/team resource_versions bump (200, never stale 304)", { skip }, async () => {
  const admin = new pg.Client({ connectionString: DSN });
  await admin.connect();
  let key = null;
  let insertedKey = false;
  let createdPid = null;
  let insertedApp = null;
  let teamId = null;
  let priorTeamVer = null;
  let insertedTeamVer = false;
  try {
    const tRes = await admin.query(
      "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND provider_key='t_aaaaa2' AND is_current",
    );
    assert.equal(tRes.rows.length, 1);
    teamId = tRes.rows[0].entity_id;

    // Pick a collision-free PitchAPI key so pre-existing fixtures are never collided with or deleted.
    for (let attempt = 0; attempt < 20; attempt++) {
      const cand = "p_" + crypto.randomBytes(8).toString("base64url").replace(/[^A-Za-z0-9]/g, "").slice(0, 6).padEnd(6, "x");
      const exists = await admin.query(
        "SELECT 1 FROM core.provider_ids WHERE entity_type='player' AND provider='pitchapi' AND provider_key=$1",
        [cand],
      );
      if (exists.rows.length === 0) {
        key = cand;
        break;
      }
    }
    assert.ok(key, "failed to allocate unused PitchAPI test key");
    const url = `/api/scouting/routes?player=${key}&team=t_aaaaa2`;

    const { rows: [{ id }] } = await admin.query("INSERT INTO core.players(name) VALUES ('Round Two ETag Player') RETURNING id");
    createdPid = id;
    const keyIns = await admin.query(
      "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player', 'pitchapi', $1, $2, true) ON CONFLICT DO NOTHING RETURNING provider_key",
      [key, createdPid],
    );
    assert.equal(keyIns.rows.length, 1);
    insertedKey = true;

    const oldResp = await get(url);
    assert.equal(oldResp.response.status, 200);
    assert.equal(oldResp.body.routes[key], undefined);
    const oldTag = oldResp.response.headers.get("etag");
    assert.ok(oldTag);
    assert.equal((await get(url, { "if-none-match": oldTag })).response.status, 304);

    // Add an appearance on the SAME live root ID + bump ops.resource_versions('player', id)
    const appIns = await admin.query(
      `INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played)
       SELECT season_id, match_id, team_id, $1, 90
       FROM core.player_match_stats WHERE team_id IS NOT NULL LIMIT 1
       RETURNING season_id, match_id`,
      [createdPid],
    );
    assert.equal(appIns.rows.length, 1);
    insertedApp = appIns.rows[0];
    await admin.query(
      `INSERT INTO ops.resource_versions(resource_kind, resource_id, version) VALUES ('player', $1, 1)
       ON CONFLICT (resource_kind, resource_id) DO UPDATE SET version = ops.resource_versions.version + 1`,
      [createdPid],
    );

    const condAfterPlayer = await get(url, { "if-none-match": oldTag });
    assert.equal(condAfterPlayer.response.status, 200, "conditional GET must return 200 (not stale 304) after player resource_versions bump");
    const tagAfterPlayer = condAfterPlayer.response.headers.get("etag");
    assert.notEqual(tagAfterPlayer, oldTag);
    assert.ok(condAfterPlayer.body.routes[key], "fresh response must include the newly added route");

    // Also verify team resource_versions bump invalidates the ETag!
    const existingTv = await admin.query(
      "SELECT version FROM ops.resource_versions WHERE resource_kind='team' AND resource_id=$1",
      [teamId],
    );
    if (existingTv.rows.length > 0) priorTeamVer = existingTv.rows[0].version;
    else insertedTeamVer = true;
    await admin.query(
      `INSERT INTO ops.resource_versions(resource_kind, resource_id, version) VALUES ('team', $1, 1)
       ON CONFLICT (resource_kind, resource_id) DO UPDATE SET version = ops.resource_versions.version + 1`,
      [teamId],
    );
    const condAfterTeam = await get(url, { "if-none-match": tagAfterPlayer });
    assert.equal(condAfterTeam.response.status, 200, "conditional GET must return 200 after team resource_versions bump");
    const tagAfterTeam = condAfterTeam.response.headers.get("etag");
    assert.notEqual(tagAfterTeam, tagAfterPlayer);

    // Astra R5 P2: competition/home version bump (e.g. Store.save_references league promotion l_v... -> l_...)
    // must ALSO invalidate /api/scouting/routes ETag and return 200 (never stale 304)!
    const existingHv = await admin.query(
      "SELECT version FROM ops.resource_versions WHERE resource_kind='home' AND resource_id=1",
    );
    const priorHomeVer = existingHv.rows.length > 0 ? existingHv.rows[0].version : null;
    try {
      await admin.query(
        `INSERT INTO ops.resource_versions(resource_kind, resource_id, version) VALUES ('home', 1, 1)
         ON CONFLICT (resource_kind, resource_id) DO UPDATE SET version = ops.resource_versions.version + 1`,
      );
      const condAfterHome = await get(url, { "if-none-match": tagAfterTeam });
      assert.equal(condAfterHome.response.status, 200, "conditional GET must return 200 after home/league version bump");
      assert.notEqual(condAfterHome.response.headers.get("etag"), tagAfterTeam);
    } finally {
      if (priorHomeVer == null) {
        await admin.query("DELETE FROM ops.resource_versions WHERE resource_kind='home' AND resource_id=1");
      } else {
        await admin.query("UPDATE ops.resource_versions SET version=$1 WHERE resource_kind='home' AND resource_id=1", [priorHomeVer]);
      }
    }
  } finally {
    if (insertedTeamVer && teamId != null) {
      await admin.query("DELETE FROM ops.resource_versions WHERE resource_kind='team' AND resource_id=$1", [teamId]);
    } else if (priorTeamVer != null && teamId != null) {
      await admin.query("UPDATE ops.resource_versions SET version=$2 WHERE resource_kind='team' AND resource_id=$1", [teamId, priorTeamVer]);
    }
    if (insertedApp && createdPid != null) {
      await admin.query(
        "DELETE FROM core.player_match_stats WHERE season_id=$1 AND match_id=$2 AND player_id=$3",
        [insertedApp.season_id, insertedApp.match_id, createdPid],
      );
    }
    if (createdPid != null) {
      await admin.query("DELETE FROM ops.resource_versions WHERE resource_kind='player' AND resource_id=$1", [createdPid]);
      if (insertedKey && key != null) {
        await admin.query(
          "DELETE FROM core.provider_ids WHERE entity_type='player' AND provider='pitchapi' AND provider_key=$1 AND entity_id=$2",
          [key, createdPid],
        );
      }
      await admin.query("DELETE FROM core.players WHERE id=$1", [createdPid]);
    }
    await admin.end();
  }
});
