// PN-80 / OP-03: GET /api/matches/{id}/shots must validate via api.data_version (SHOTS_SPEC),
// returning a 304 in 1 statement when unchanged and a fresh 200 + new ETag (NEVER a stale 304)
// whenever agg.shot_xg recomputes without bumping core.matches.revision.
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import pg from "pg";
import { createReader } from "../src/db.mjs";
import { createHandler } from "../src/handler.mjs";

const DSN = process.env.VEGA_V2_SHOTS_ETAG_TEST_DSN || process.env.VEGA_V2_API_NODE_TEST_DSN;
const skip = !DSN && "requires VEGA_V2_SHOTS_ETAG_TEST_DSN or VEGA_V2_API_NODE_TEST_DSN";
const NOW = Date.parse("2025-09-06T12:00:00Z");
const V2_SHOTS = /^W\/"match-shots-v2-([a-f0-9]{16})-([a-f0-9]{64})"$/;

let owner;
let reader;

before(async () => {
  if (skip) return;
  const target = new URL(DSN);
  if (!["localhost", "127.0.0.1", "[::1]"].includes(target.hostname) || !target.pathname.startsWith("/vega_v2_")) {
    throw new Error("disposable local /vega_v2_* DB required");
  }
  const py = process.env.VEGA_PYTHON || "python3";
  const seed = spawnSync(py, [fileURLToPath(new URL("./seed.py", import.meta.url)), DSN], { encoding: "utf8" });
  assert.equal(seed.status, 0, seed.stderr);
  owner = new pg.Client({ connectionString: DSN });
  await owner.connect();
  reader = createReader(DSN, { role: "vega_read" });
});

after(async () => {
  await reader?.end();
  await owner?.end();
});

function freshHandler() {
  const statements = [];
  const handle = createHandler({
    read: async (sql, ...rest) => {
      statements.push(sql);
      return reader.read(sql, ...rest);
    },
    mediaBase: "https://media.test/",
    clock: () => NOW,
    versions: { strict: true },
  });
  return async (path, headers = {}, method = "GET") => {
    statements.length = 0;
    const response = await handle(new Request("https://api.test" + path, { headers, method }));
    const text = await response.text();
    return {
      status: response.status,
      etag: response.headers.get("etag"),
      body: text ? JSON.parse(text) : null,
      statements: [...statements],
    };
  };
}

test("PN-80 / OP-03: /api/matches/{id}/shots uses versioned v2 ETag and invalidates when agg.shot_xg changes without a match revision bump", { skip }, async () => {
  // Ensure agg.xg_models + initial agg.shot_xg row exist for m_aaaaa1 (match_id=1, season_id=2025, shot_no=1)
  const { rows: [model] } = await owner.query(
    `INSERT INTO agg.xg_models(version, shots, goals, penalty, intercept, angle, distance, distance_sq, angle_distance,
       header, other_body, from_corner, set_piece, fast_break, free_kick, throw_in, individual_play, header_distance)
     VALUES ('xg-v2', 25000, 2500, 0.78, -1.5, 1.0, -0.1, 0, 0, -0.3, -0.2, 0, 0, 0.1, -0.2, 0, 0, 0)
     RETURNING id`,
  );
  await owner.query(
    `INSERT INTO agg.shot_xg(season_id, match_id, shot_no, xg, model_id)
     VALUES (2025, 1, 1, 0.1234, $1)
     ON CONFLICT (season_id, match_id, shot_no) DO UPDATE SET xg = EXCLUDED.xg, model_id = EXCLUDED.model_id`,
    [model.id],
  );
  const { rows: [revBefore] } = await owner.query("SELECT revision FROM core.matches WHERE id = 1");

  const path = "/api/matches/m_aaaaa1/shots";
  const first = await freshHandler()(path);
  assert.equal(first.status, 200);
  assert.match(first.etag, V2_SHOTS, `expected match-shots-v2 ETag, got ${first.etag}`);
  const shot1Before = first.body.data.periods.flatMap((p) => p.shots).find((s) => s.expected_goals_vega != null);
  assert.ok(shot1Before, "expected scored shot with expected_goals_vega");
  assert.ok(Math.abs(shot1Before.expected_goals_vega - 0.1234) < 1e-4);

  // Unchanged revalidation: 304 in exactly 1 statement (api.data_version)
  const cached = await freshHandler()(path, { "if-none-match": first.etag });
  assert.equal(cached.status, 304);
  assert.equal(cached.etag, first.etag);
  assert.equal(cached.statements.length, 1);
  assert.match(cached.statements[0], /api\.data_version\(/);

  // Update agg.shot_xg WITHOUT touching core.matches.revision!
  await owner.query("UPDATE agg.shot_xg SET xg = 0.4567 WHERE season_id = 2025 AND match_id = 1 AND shot_no = 1");
  const { rows: [revAfter] } = await owner.query("SELECT revision FROM core.matches WHERE id = 1");
  assert.equal(revAfter.revision, revBefore.revision, "core.matches.revision must remain unchanged for this test");

  // Re-requesting with old ETag MUST return 200 with a NEW ETag and updated expected_goals_vega (NEVER stale 304!)
  const updated = await freshHandler()(path, { "if-none-match": first.etag });
  assert.equal(updated.status, 200, "updating agg.shot_xg MUST bust /shots ETag even without match revision bump");
  assert.match(updated.etag, V2_SHOTS);
  assert.notEqual(updated.etag, first.etag);
  const shot1After = updated.body.data.periods.flatMap((p) => p.shots).find((s) => s.expected_goals_vega != null);
  assert.ok(Math.abs(shot1After.expected_goals_vega - 0.4567) < 1e-4);

  // Subsequent revalidation with new ETag returns 304 in 1 statement
  const cached2 = await freshHandler()(path, { "if-none-match": updated.etag });
  assert.equal(cached2.status, 304);
  assert.equal(cached2.etag, updated.etag);
  assert.equal(cached2.statements.length, 1);
});
