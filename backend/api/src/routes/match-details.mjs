/**
 * GET /api/matches/{id} and GET /api/matches/{id}/<family> — a match and each of its
 * detail families, in the bodies the site reads today through the legacy provider proxy
 * (`{data}`; legacy /api/pitchapi/matches/{id}[/...]). Routes name what they serve, never a
 * source (030_neutral_reads.sql). Families: lineups, events, shots, stats, players,
 * players/halves, momentum, advanced, advanced/players, advanced/network, heatmaps
 * (`frame=acting_ltr|home_ltr`), h2h. Read from the api views of 031_match_details.sql;
 * the bodies are built by match-families.mjs.
 *
 * Differences with the legacy read, by construction (round-trip tested on a real
 * match, test/match-families.test.mjs):
 * - a value the source sent as null is omitted, as when the source leaves it out;
 * - numbers are the stored ones (reals: the float nearest to the source's value);
 * - players are listed home first in line-up order, network nodes and edges by passes,
 *   heatmap players by side then actions (the source's ties are in no stated order);
 * - a substitute's pitch position is 0, as the source sends it;
 * - head-to-head meetings name the teams without their crests, as the source does;
 * - a family that was not collected, or that the source said was unavailable, is a 404;
 * - each line-up player carries `image_url`, his photo in the base or null, which the source
 *   does not send (FAILURE_MODES § 67).
 *
 * GET /api/matches/{id}/lineups/probable — our probable eleven of each side of a match not started
 * (vega/probable.py, FAILURE_MODES §61), read from api.match_probable_lineups (176): a side not
 * computed is null; a match not `not_started`, or with no side computed, is a 404.
 */
import { createHash } from "node:crypto";
import { float } from "../db.mjs";
import { matchesEtag, reject, send, validateParams } from "../http.mjs";
import { createDataVersions } from "../data-versions.mjs";
import { finishedMatchTtl } from "./matches.mjs";
import { serveMatchPreview } from "./match-preview.mjs";
import * as F from "../match-families.mjs";

const ROUTE = /^\/api\/matches\/(m_(?:[A-Za-z0-9]{6}|v\d{7}))(\/(?:preview|highlights|lineups\/probable|lineups|events|shots|stats|players|players\/(?:halves|display)|momentum|advanced|advanced\/players|advanced\/network|heatmaps|h2h))?$/;
const FAMILY = {
  "/lineups": "lineups", "/events": "events", "/shots": "shots", "/stats": "team_stats", "/players": "player_stats", "/players/display": "player_stats",
  "/players/halves": "player_halves", "/momentum": "momentum", "/advanced": "advanced", "/advanced/players": "advanced_players",
  "/advanced/network": "network", "/heatmaps": "heatmaps", "/h2h": "h2h",
};
const where = "WHERE season_id=$1 AND match_id=$2";
const missing = () => reject(404, "Donnée indisponible.");

// Reuse the publication's measured-zero policy without changing the raw family or the
// season aggregates. These columns have the same meaning on both read views.
const APPEARANCE_STATS = {
  goals: "goals", assists: "assists", xg: "xg", npxg: "npxg", xgot: "xgot", xa: "xa",
  total_shots: "shots", shots_on_target: "shots_on_target", shots_off_target: "shots_off_target",
  blocked_shots: "blocked_shots", shots_woodwork: "shots_woodwork", chances_created: "chances_created",
  big_chances_created: "big_chances_created", big_chances_missed: "big_chances_missed",
  touches_opp_box: "touches_box", passes_into_final_third: "passes_final_third",
  long_balls_accurate: "long_balls_accurate", long_balls_total: "long_balls_attempted",
  accurate_crosses: "accurate_crosses", accurate_crosses_total: "crosses_attempted",
  corners: "corners", throw_ins: "throws", offsides: "offsides", dispossessed: "dispossessed",
  dribbled_past: "dribbled_past", headed_clearances: "headed_clearances", shot_blocks: "blocks",
  aerials_won: "aerials_won", aerials_total: "aerial_duels", ground_duels_won: "ground_duels_won",
  ground_duels_total: "ground_duels", duels_won: "duels_won", duels_lost: "duels_lost",
  was_fouled: "was_fouled", errors_led_to_goal: "errors_led_to_goal",
  goals_prevented: "goals_prevented", xgot_faced: "xgot_faced",
  dribbles_succeeded: "dribbles", dribbles_total: "dribbles_attempted",
};
const displayColumns = Object.entries(APPEARANCE_STATS).map(([key, column]) => `a.${column} AS ${key}`).join(",");
const byPlayer = (rows) => new Map(rows.map((row) => [row.player_id, row]));
const tsDate = (v) => (v == null ? null : v instanceof Date ? v : new Date(v));
const canonTeam = (f, id) =>
  id == null ? id : id === f.home_raw_team_id ? f.home_team_id : id === f.away_raw_team_id ? f.away_team_id : id;
const remapTeam = (f, rows, key) =>
  (f.home_raw_team_id == null && f.away_raw_team_id == null) || (f.home_raw_team_id === f.home_team_id && f.away_raw_team_id === f.away_team_id)
    ? rows
    : rows.map((r) => ({ ...r, [key]: canonTeam(f, r[key]) }));

const LINEUPS_BODY_SQL = `SELECT
  coalesce((SELECT json_agg(row_to_json(t) ORDER BY t.side DESC) FROM api.match_lineup_rows t WHERE t.season_id=$1 AND t.match_id=$2), '[]'::json) AS teams,
  coalesce((SELECT json_agg(row_to_json(p)) FROM (
    SELECT l.*, pp.image_url FROM api.match_lineup_player_rows l
    LEFT JOIN api.player_identities pp ON pp.player_key = api.internal_id('player', l.player_id)
    WHERE l.season_id=$1 AND l.match_id=$2
  ) p), '[]'::json) AS players`;

const STATS_BODY_SQL = `SELECT
  coalesce((SELECT json_agg(row_to_json(s)) FROM api.match_team_stat_rows s WHERE s.season_id=$1 AND s.match_id=$2), '[]'::json) AS stats,
  coalesce((SELECT json_agg(row_to_json(p)) FROM api.match_team_pressing_rows p WHERE p.season_id=$1 AND p.match_id=$2), '[]'::json) AS pressing`;

const PLAYERS_BODY_SQL = `SELECT
  coalesce((SELECT json_agg(row_to_json(r)) FROM (
    SELECT r.*, CASE WHEN g.minutes>=20 OR abs(g.match_index)>=1 THEN g.grade END AS grade
    FROM api.match_player_stat_rows r LEFT JOIN api.match_grades g
      ON g.edition_season=r.season_id AND g.match_key=r.match_id AND g.player_id=r.player_public_id
    WHERE r.season_id=$1 AND r.match_id=$2
  ) r), '[]'::json) AS rows,
  coalesce((SELECT json_agg(json_build_object('player_id', l.player_id, 'is_starter', l.is_starter, 'lineup_order', l.lineup_order, 'position_id', l.position_id))
    FROM api.match_lineup_player_rows l WHERE l.season_id=$1 AND l.match_id=$2), '[]'::json) AS lineup`;

const PLAYERS_DISPLAY_FINISHED_SQL = `SELECT
  coalesce((SELECT json_agg(row_to_json(r)) FROM (
    SELECT r.*, CASE WHEN g.minutes>=20 OR abs(g.match_index)>=1 THEN g.grade END AS grade
    FROM api.match_player_stat_rows r LEFT JOIN api.match_grades g
      ON g.edition_season=r.season_id AND g.match_key=r.match_id AND g.player_id=r.player_public_id
    WHERE r.season_id=$1 AND r.match_id=$2
  ) r), '[]'::json) AS rows,
  coalesce((SELECT json_agg(json_build_object('player_id', l.player_id, 'is_starter', l.is_starter, 'lineup_order', l.lineup_order, 'position_id', l.position_id))
    FROM api.match_lineup_player_rows l WHERE l.season_id=$1 AND l.match_id=$2), '[]'::json) AS lineup,
  coalesce((SELECT json_agg(row_to_json(a)) FROM (
    SELECT a.player_id,${displayColumns} FROM api.player_appearances a
    WHERE a.season_id=$1 AND a.match_id=$2 AND a.minutes>0
  ) a), '[]'::json) AS appearances,
  coalesce((SELECT json_agg(json_build_object('player_id', c.player_id, 'take_ons', c.take_ons, 'take_ons_won', c.take_ons_won))
    FROM api.match_player_advanced_rows c WHERE $3::boolean AND c.season_id=$1 AND c.match_id=$2), '[]'::json) AS carries`;

const HALVES_BODY_SQL = `SELECT
  coalesce((SELECT json_agg(row_to_json(r)) FROM api.match_player_half_rows r WHERE r.season_id=$1 AND r.match_id=$2), '[]'::json) AS rows,
  coalesce((SELECT json_agg(json_build_object('player_id', l.player_id, 'is_starter', l.is_starter, 'lineup_order', l.lineup_order, 'position_id', l.position_id))
    FROM api.match_lineup_player_rows l WHERE l.season_id=$1 AND l.match_id=$2), '[]'::json) AS lineup`;

const H2H_BODY_SQL = `SELECT h.*,
  coalesce((SELECT json_agg(row_to_json(m) ORDER BY m.seq) FROM api.match_h2h_meeting_rows m WHERE m.season_id=$1 AND m.match_id=$2), '[]'::json) AS meetings
FROM api.match_h2h_rows h WHERE h.season_id=$1 AND h.match_id=$2`;

// A match's pass networks, its three families in one statement (GH141): each view's rows as
// row_to_json gives them (the columns SELECT * gave), bound to the match's season and match as
// the three statements were. Their reals are made the numbers the typed rows gave (`float`).
const NETWORK_SQL = `SELECT
  (SELECT coalesce(json_agg(t),'[]'::json) FROM api.match_network_rows t WHERE t.season_id=$1 AND t.match_id=$2) AS teams,
  (SELECT coalesce(json_agg(n),'[]'::json) FROM api.match_network_node_rows n WHERE n.season_id=$1 AND n.match_id=$2) AS nodes,
  (SELECT coalesce(json_agg(e),'[]'::json) FROM api.match_network_edge_rows e WHERE e.season_id=$1 AND e.match_id=$2) AS edges`;
const reals = (names) => (row) => {
  for (const name of names) row[name] = float(row[name]);
  return row;
};

function withLineupPositions(rows, lineup) {
  if (!lineup?.length) return rows;
  const posByPlayer = new Map();
  for (const p of lineup) if (p.position_id != null) posByPlayer.set(p.player_id, p.position_id);
  if (!posByPlayer.size) return rows;
  // Prefer lineup_players.position_id over player_match_stats.position_id (matching power.py),
  // except never let PitchAPI's fallback sub code 0 override an explicit outfield position_id.
  return rows.map((row) => {
    const lpPos = posByPlayer.get(row.player_public_id);
    if (lpPos == null) return row;
    if (lpPos === 0 && row.position_id != null && row.position_id !== 0 && row.position_id !== 11) return row;
    return row.position_id === lpPos ? row : { ...row, position_id: lpPos };
  });
}

function mergeDisplayPlayerRows(rows, appearances, carries) {
  const published = byPlayer(appearances);
  const advanced = byPlayer(carries);
  return rows.map((row) => {
    if (!(row.minutes_played > 0)) return row;
    const display = { ...row };
    const carry = advanced.get(row.player_id);
    // Keep the base pair when published. Only complete a partial pair when both feeds
    // agree on the component already present.
    if (Number.isInteger(carry?.take_ons_won) && Number.isInteger(carry.take_ons) &&
        carry.take_ons_won >= 0 && carry.take_ons_won <= carry.take_ons &&
        (row.dribbles_succeeded == null || row.dribbles_succeeded === carry.take_ons_won) &&
        (row.dribbles_total == null || row.dribbles_total === carry.take_ons)) {
      display.dribbles_succeeded ??= carry.take_ons_won;
      display.dribbles_total ??= carry.take_ons;
    }
    for (const [key, value] of Object.entries(published.get(row.player_id) || {})) {
      if (key !== "player_id" && value != null) display[key] ??= value;
    }
    return display;
  });
}

async function body(read, f, suffix, params) {
  const at = [f.season_id, f.match_id];
  switch (suffix) {
    case "":
      return F.matchBody(f);
    case "/lineups": {
      // Each player's photo (FAILURE_MODES § 67): read with the line-up in one batched statement.
      const [{ teams, players }] = await read(LINEUPS_BODY_SQL, at);
      return F.lineupsBody(f, teams, players);
    }
    case "/events":
      return F.eventsBody(f.id, remapTeam(f, await read(`SELECT * FROM api.match_event_rows ${where} ORDER BY seq`, at), "team_id"));
    case "/shots":
      return F.shotsBody(f.id, remapTeam(f, await read(`SELECT * FROM api.match_shot_rows ${where} ORDER BY shot_no`, at), "team_id"));
    case "/stats": {
      const [{ stats, pressing }] = await read(STATS_BODY_SQL, at);
      // A team's pressing and territory figures of a period (092), beside its other statistics.
      const rows = stats.map((r) => ({ ...r, ...pressing.find((p) => p.team_id === r.team_id && p.period_name === r.period_name) }));
      return {
        match_id: f.id, away_team: { id: f.away_team_id, name: f.away_name, image_url: f.away_image_url },
        home_team: { id: f.home_team_id, name: f.home_name, image_url: f.home_image_url },
        periods: F.teamStatPeriods(rows.filter((r) => r.team_id === f.home_internal_id), rows.filter((r) => r.team_id === f.away_internal_id)),
      };
    }
    case "/players":
    case "/players/display":
    case "/players/halves": {
      // The whole match's rows carry each player's Vega grade (the halves have none), shown by
      // every reader's one rule: from 20 minutes, or below them when |z| >= 1 (performance.mjs
      // SHOWN, rankings.mjs GRADE_MINUTES, api.player_appearances; FAILURE_MODES §38).
      if (suffix === "/players/display" && f.status === "finished") {
        const [{ rows, lineup, appearances, carries }] = await read(PLAYERS_DISPLAY_FINISHED_SQL, [...at, f.advanced_players === "ok"]);
        return F.playersBody(
          withLineupPositions(mergeDisplayPlayerRows(remapTeam(f, rows, "team_public_id"), appearances, carries), lineup),
          F.playerOrder(f, lineup),
        );
      }
      const [{ rows, lineup }] = await read(suffix === "/players/halves" ? HALVES_BODY_SQL : PLAYERS_BODY_SQL, at);
      const mapped = remapTeam(f, rows, "team_public_id");
      const order = F.playerOrder(f, lineup);
      if (suffix === "/players/halves") return F.halvesBody(f.id, mapped, order);
      return F.playersBody(withLineupPositions(mapped, lineup), order);
    }
    case "/momentum":
      return F.momentumBody(f.id, await read(`SELECT * FROM api.match_momentum_rows ${where} ORDER BY minute`, at));
    case "/advanced":
      return F.advancedTeamsBody(f, remapTeam(f, await read(`SELECT * FROM api.match_team_advanced_rows ${where}`, at), "team_public_id"));
    case "/advanced/players":
      return F.advancedPlayersBody(f.id, remapTeam(f, await read(`SELECT * FROM api.match_player_advanced_rows ${where}`, at), "team_public_id"));
    case "/advanced/network": {
      const [{ teams, nodes, edges }] = await read(NETWORK_SQL, at);
      return F.networkBody(
        f,
        remapTeam(f, teams.map(reals(["window_until_s", "centralization"])), "team_id"),
        nodes.map(reals(["avg_x", "avg_y", "betweenness", "clustering"])),
        edges,
      );
    }
    case "/heatmaps":
      return F.heatmapsBody(f.id, remapTeam(f, await read(`SELECT * FROM api.match_heatmap_rows ${where}`, at), "team_id"), params.get("frame") || "acting_ltr");
    case "/h2h": {
      const [h] = await read(H2H_BODY_SQL, at);
      if (!h) missing();
      const meetings = h.meetings.map((m) => ({ ...m, kickoff_at: tsDate(m.kickoff_at) }));
      return F.h2hBody(f, h, meetings);
    }
  }
  return missing();
}

/** Official broadcaster YouTube highlights of a finished match (219_match_highlights.sql): all territories in one cacheable payload. */
async function highlights(read, req, id, params, clock) {
  if (params.has("v") && !/^[\w.-]{1,200}$/.test(params.get("v"))) reject(400, "Paramètre invalide.");
  const [f] = await read(
    `SELECT f.match_id, f.id, f.status, f.kickoff_at, f.day, f.revision FROM api.match_detail_fixtures f WHERE f.match_id=api.internal_id('match',$1)`,
    [id],
  );
  if (!f) reject(404, "Match introuvable.");
  const rows =
    f.status === "finished"
      ? await read(
          `SELECT channel_key, platform, video_id, embed_url, watch_url, broadcaster_name, territories, language, title,
                  published_at, duration_seconds, embeddable, thumbnail_url, region_allowed, region_blocked, region_verified, priority, fetched_at
           FROM api.match_highlights WHERE match_key=$1
           ORDER BY priority ASC, published_at DESC, video_id ASC`,
          [f.match_id],
        )
      : [];
  const iso = (v) => (v == null ? null : (v instanceof Date ? v : new Date(v)).toISOString());
  const items = rows.map((r) => ({
    channel_key: r.channel_key,
    platform: r.platform || "youtube",
    video_id: r.video_id,
    embed_url: r.embed_url ?? null,
    watch_url: r.watch_url ?? null,
    broadcaster_name: r.broadcaster_name,
    territories: Array.isArray(r.territories) ? r.territories : [],
    language: r.language,
    title: r.title,
    published_at: iso(r.published_at),
    duration_seconds: r.duration_seconds == null ? null : Number(r.duration_seconds),
    embeddable: r.embeddable !== false,
    thumbnail_url: r.thumbnail_url,
    region_allowed: Array.isArray(r.region_allowed) ? r.region_allowed : null,
    region_blocked: Array.isArray(r.region_blocked) ? r.region_blocked : null,
    region_verified: r.region_verified !== false,
    priority: Number(r.priority ?? 50),
  }));
  const stamp = rows.map((r) => `${r.channel_key}:${r.platform || "youtube"}:${r.video_id}:${iso(r.fetched_at) ?? ""}`).join(",");
  const url = new URL(req.url);
  const etag = `W/"match-highlights-v1-${createHash("sha256").update(`${url.pathname}|${f.revision}|${stamp}`).digest("hex")}"`;
  const kickoffMs = f.kickoff_at ? new Date(f.kickoff_at).getTime() : NaN;
  const ageMs = Number.isFinite(kickoffMs) ? clock() - kickoffMs : Infinity;
  const ttl =
    f.status !== "finished"
      ? 60
      : ageMs < 7 * 24 * 3600 * 1000
        ? 300
        : finishedMatchTtl(f.status, f.kickoff_at, f.day, clock());
  if (req.method === "HEAD" || matchesEtag(req.headers.get("if-none-match"), etag)) return send(req, null, 200, { etag, ttl });
  return send(req, { data: { match_id: f.id, highlights: items } }, 200, { etag, ttl });
}

/** Our probable elevens (§61): their own rows and ETag (each run of the worker's step writes them again). */
async function probable(read, req, id, params) {
  if (params.has("v") && !/^[\w.-]{1,200}$/.test(params.get("v"))) reject(400, "Paramètre invalide.");
  const [f] = await read(
    `SELECT f.match_id, f.id, f.status, f.revision, f.home_internal_id, f.away_internal_id FROM api.match_detail_fixtures f WHERE f.match_id=api.internal_id('match',$1)`,
    [id],
  );
  if (!f) reject(404, "Match introuvable.");
  if (f.status !== "not_started") missing();
  // One statement, so one snapshot: the worker replaces both tables in one transaction, and two reads could
  // straddle a run, pairing its sides with another run's players (§61t).
  const sides = await read(
    `SELECT l.team_key, l.side, l.method, l.computed_at, l.basis_lineups, l.basis_from::text AS basis_from, l.basis_to::text AS basis_to,
       l.formation, COALESCE((SELECT json_agg(json_build_object('role', p.role, 'ord', p.ord, 'player_id', p.player_id, 'name', p.name,
         'image_url', p.image_url, 'shirt_number', p.shirt_number, 'position_id', p.position_id, 'pitch_x', p.pitch_x, 'pitch_y', p.pitch_y,
         'share', p.share, 'replaces_id', p.replaces_id, 'replaces_name', p.replaces_name, 'absence_kind', p.absence_kind,
         'absence_label', p.absence_label, 'expected_return', p.expected_return::text, 'matches_remaining', p.matches_remaining)
         ORDER BY p.role, p.ord)
         FROM api.match_probable_lineup_players p WHERE p.match_key=l.match_key AND p.team_key=l.team_key), '[]'::json) AS players
     FROM api.match_probable_lineups l WHERE l.match_key=$1`,
    [f.match_id],
  );
  const players = sides.flatMap((s) => s.players.map((p) => ({ ...p, team_key: s.team_key })));
  if (!sides.length) missing();
  const computed = sides.map((s) => new Date(s.computed_at).toISOString()).sort();
  const url = new URL(req.url);
  const etag = `W/"match-v1-${createHash("sha256").update(`${url.pathname}|${f.revision}|${computed.join(",")}`).digest("hex")}"`;
  if (req.method === "HEAD" || matchesEtag(req.headers.get("if-none-match"), etag)) return send(req, null, 200, { etag, ttl: 15 });
  return send(req, { data: F.probableLineupsBody(f, sides, players) }, 200, { etag, ttl: 15 });
}

// GET /api/matches/{id}/players/display (FAILURE_MODES_OPTIMISATIONS.md GH137A): its published zeros change without a new
// match revision, so it is validated by the data versions of what it reads; 60 s once the match is finished, 15 s before.
// Its body ({ data }) and the content of its former tag (W/"match-display-<SHA-256 of data>") are unchanged.
export const FIXTURE_SQL = `SELECT f.*,c.* FROM api.match_detail_fixtures f LEFT JOIN api.match_family_coverage c ON c.season_id=f.season_id AND c.match_id=f.match_id
       WHERE f.match_id=api.internal_id('match',$1)`;
export const DISPLAY_SPEC = {
  family: "match-display", data: true, ttl: [3600, 120, 15], maxBytes: 2 * 1024 * 1024,
  reads: ["api.match_detail_fixtures", "api.match_family_coverage", "api.internal_id", "api.match_player_stat_rows", "api.match_grades",
    "api.match_lineup_player_rows", "api.player_appearances", "api.match_player_advanced_rows"],
  former: (content) => `W/"match-display-${content}"`,
};

// A player's photo can be corrected independently of the match's revision.
const LINEUPS_SPEC = {
  family: "match-lineups", data: true, ttl: [3600, 120, 15], maxBytes: 2 * 1024 * 1024,
  reads: ["api.match_detail_fixtures", "api.match_family_coverage", "api.internal_id", "api.match_lineup_rows",
    "api.match_lineup_player_rows", "api.player_identities"],
};

// A published grade can change while the raw match revision stays the same.
const PLAYERS_SPEC = {
  family: "match-players", data: true, ttl: [3600, 120, 15], maxBytes: 2 * 1024 * 1024,
  reads: ["api.match_detail_fixtures", "api.match_family_coverage", "api.internal_id", "api.match_player_stat_rows", "api.match_grades",
    "api.match_lineup_player_rows"],
};

// Vega's own xG (agg.shot_xg) can recompute while core.matches.revision stays the same (PN-80 / OP-03).
const SHOTS_SPEC = {
  family: "match-shots", data: true, ttl: [3600, 120, 15], maxBytes: 2 * 1024 * 1024,
  reads: ["api.match_detail_fixtures", "api.match_family_coverage", "api.internal_id", "api.match_shot_rows"],
};

const VERSIONED_FAMILIES = {
  "/lineups": LINEUPS_SPEC,
  "/shots": SHOTS_SPEC,
  "/players": PLAYERS_SPEC,
  "/players/display": DISPLAY_SPEC,
};

export function createMatchDetailRoute(read, { versioned = createDataVersions(read), clock = Date.now } = {}) {
  return async (req, path, params) => {
    const m = path.match(ROUTE);
    if (!m) return null;
    const [, id, suffix = ""] = m;
    validateParams(params, suffix === "/heatmaps" ? ["frame", "v"] : ["v"]);
    if (suffix === "/preview") return serveMatchPreview(read, req, id, params, clock);
    if (suffix === "/highlights") return highlights(read, req, id, params, clock);
    if (suffix === "/lineups/probable") return probable(read, req, id, params);
    if (params.has("frame") && !/^(acting_ltr|home_ltr)$/.test(params.get("frame"))) reject(400, "Paramètre invalide.");
    if (params.has("v") && !/^[\w.-]{1,200}$/.test(params.get("v"))) reject(400, "Paramètre invalide.");
    const spec = VERSIONED_FAMILIES[suffix];
    if (spec)
      return versioned(req, params, spec, async (guarded) => {
        const [f] = await guarded(FIXTURE_SQL, [id]);
        if (!f) reject(404, "Match introuvable.");
        if (f[FAMILY[suffix]] !== "ok") missing();
        return { value: await body(guarded, f, suffix, params), ttl: finishedMatchTtl(f.status, f.kickoff_at, f.day, clock()) };
      });
    const [f] = await read(FIXTURE_SQL, [id]);
    if (!f) reject(404, "Match introuvable.");
    if (suffix && f[FAMILY[suffix]] !== "ok") missing();
    const url = new URL(req.url);
    const tagPrefix = suffix === "/stats" ? "match-stats-v2" : "match-v1";
    const etag = `W/"${tagPrefix}-${createHash("sha256").update(`${url.pathname}|${params.get("frame") ?? ""}|${f.revision}`).digest("hex")}"`;
    const ttl = finishedMatchTtl(f.status, f.kickoff_at, f.day, clock());
    if (req.method === "HEAD" || matchesEtag(req.headers.get("if-none-match"), etag)) return send(req, null, 200, { etag, ttl });
    return send(req, { data: await body(read, f, suffix, params) }, 200, { etag, ttl, maxBytes: 2 * 1024 * 1024 });
  };
}
