/**
 * GET /api/read/player and GET /api/read/club — one actor's matches of a scope, a page
 * at a time: fixtures, the collected matches in the legacy match record, the actor's
 * appearances, the context teams and competitions. Same parameters and same response
 * as relational-actors.js on main.
 *
 * GET /api/read/league — every match of one competition's season (`played=1`: the
 * finished ones), in the summary detail of the club read. A club profile ranks its club against the league's other clubs: it
 * read each of them (twenty reads of the same matches, each match twice); this is the
 * same matches once.
 *
 * Differences with the legacy read, by construction: `metrics` is empty (the
 * partition metric catalogue has no counterpart here; the site has its own labels);
 * a team's `sampleMatches` counts its collected matches of the scope; the match and
 * appearance records are those of match-record.mjs and performance.mjs.
 *
 * Added here: a club's match to come carries `forecast`, as /api/fixtures gives it, and null
 * without one (FAILURE_MODES_OPTIMISATIONS.md GH139): a fixture without the field is an
 * older answer, and the site reads that match's forecast on its own.
 */
import { reject, validateParams } from "../http.mjs";
import {
  EDITIONS_SQL,
  bindValue,
  checkReadGeneration,
  editionsVersion,
  parseReadScope,
  publicationSql,
  readPageArgs,
  readResponse,
  readValidator,
  scopeVersion,
  versionGate,
  versionParam,
} from "../publication.mjs";
import { assembleMatch, matchRecordColumns } from "../match-record.mjs";
import { FORECAST_COLUMN, fixture } from "./matches.mjs";
import { appearanceRecord } from "./performance.mjs";

const ACTOR = { player: /^p_(?:[A-Za-z0-9]{6}|v\d{7})$/, club: /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/ };

const clubScoresFreshness = (season) =>
  `SELECT greatest(
    (SELECT r.finished_at FROM api.level_run_times r WHERE r.season_id=${season}
      AND EXISTS(SELECT 1 FROM api.player_levels_keys l WHERE l.season_id=${season} AND l.run_id=r.id)
      ORDER BY r.finished_at DESC NULLS LAST LIMIT 1),
    (SELECT r.finished_at FROM api.power_run_times r WHERE r.season_id=${season} AND r.kind='players'
      AND EXISTS(SELECT 1 FROM api.power_players_keys w WHERE w.season_id=${season} AND w.run_id=r.id)
      ORDER BY r.finished_at DESC NULLS LAST LIMIT 1)
  )`;

/** The club's matches to come in the scope and their forecasts, as one value. forecast.refresh
 * rewrites them without an edition's version or a publication (GH139): the club's validators
 * read them. `season`, `club`, `editions` (null: the season's every edition): bound parameters. */
const clubForecasts = (season, club, editions) => {
  const scopeFilter = editions ? ` AND x.competition_season_id=ANY(${editions})` : "";
  return `SELECT coalesce(json_agg(json_build_array(x.match_id,mf.home_win,mf.draw,mf.away_win) ORDER BY x.match_id),'[]'::json)
   FROM (
     SELECT x.match_id FROM api.home_match_dates x
     WHERE x.home_internal_id=${club} AND x.season_id=${season}${scopeFilter} AND x.status='not_started'
     UNION ALL
     SELECT x.match_id FROM api.home_match_dates x
     WHERE x.away_internal_id=${club} AND x.home_internal_id IS DISTINCT FROM ${club} AND x.season_id=${season}${scopeFilter} AND x.status='not_started'
   ) x
   JOIN api.match_forecasts mf ON mf.match_key=x.match_id`;
};

/** A club's match to come says it has no forecast (null); an answer before GH139 has no such field. */
const clubFixture = (row) => (row.status === "not_started" ? { forecast: null, ...fixture(row) } : fixture(row));

/** The scope and the actor as ids, in one read before the query: the season's id and
 * its editions (publication.mjs EDITIONS_SQL) and the actor's internal id. Bound, they
 * are constants for the planner: one season's partitions, and the indexes on the ids
 * (the same reads on labels took 93 s for a club on 10 November 2026). */
const ACTOR_CACHE = new WeakMap();
const ACTOR_CACHE_TTL_MS = 60_000;
const ACTOR_CACHE_MAX = 2000;
export async function resolveActor(read, kind, scope, actor, { now = Date.now } = {}) {
  let cache = ACTOR_CACHE.get(read);
  if (!cache) {
    cache = new Map();
    ACTOR_CACHE.set(read, cache);
  }
  const key = `${kind}|${scope.season}|${scope.leagueIds === null ? "*" : scope.leagueIds.join(",")}|${actor ?? ""}`;
  const ts = now();
  const hit = cache.get(key);
  if (hit && hit.expires > ts)
    return { seasonId: hit.value.seasonId, ids: [...hit.value.ids], actorId: hit.value.actorId };
  const [row] = await read(
    `SELECT e.season_id,e.ids,${kind === "league" ? "NULL::int" : `api.internal_id('${kind === "player" ? "player" : "team"}',$3)`} AS actor FROM (${EDITIONS_SQL}) e`,
    kind === "league" ? [scope.season, scope.leagueIds] : [scope.season, scope.leagueIds, actor],
  );
  const result = { seasonId: row?.season_id ?? null, ids: (row?.ids || []).map(Number), actorId: row?.actor ?? null };
  if (result.seasonId !== null && (kind === "league" || result.actorId !== null)) {
    if (cache.size >= ACTOR_CACHE_MAX) cache.delete(cache.keys().next().value);
    cache.set(key, { value: { seasonId: result.seasonId, ids: [...result.ids], actorId: result.actorId }, expires: ts + ACTOR_CACHE_TTL_MS });
  }
  return result;
}

// Compact appearance projection for /api/read/club?detail=preview (GH #394 SP-5):
// keeps every field read by clubSquad, inForm, greatAbsent, MatchPreview & MatchContext
// while dropping 55+ unused per-match micro-stat columns.
const PREVIEW_APPEARANCE_COLUMNS = `a.season_id,a.match_id,a.player_id,a.team_id,a.league_id,a.team,a.league,a.season,a.date,
  a.player_name,a.image_url,a.position_number,a.shirt_number,a.starter,a.minutes,a.grade,a.grade_z,a.goals,a.assists,a.xg,a.xa`;

/** `played`: finished matches only (league and club). `detail`: "full", "summary", or "preview" (club). */
export function actorQuery(kind, scope, actor, includes, pagination, generation, resolved, { played = false, detail = "full" } = {}) {
  const values = [],
    publication = publicationSql(scope, values);
  const fence = generation === null ? "" : ` AND EXISTS(SELECT 1 FROM publication WHERE generation=${bindValue(values, generation)})`;
  const season = `${bindValue(values, resolved.seasonId)}::smallint`,
    // Bound only when used: an unused parameter has no type for PostgreSQL.
    actorId = kind === "league" ? null : `${bindValue(values, resolved.actorId)}::int`,
    editions = scope.leagueIds === null ? null : `${bindValue(values, resolved.ids)}::int[]`;
  const pin = (alias) => `${alias}.season_id=${season}`,
    inScope = (alias) => (editions ? `${pin(alias)} AND ${alias}.competition_season_id=ANY(${editions})` : pin(alias));
  const withAppearances = kind === "player" || includes.has("appearances");
  const isPreview = kind === "club" && detail === "preview";
  const candidates =
    kind === "league"
      ? `SELECT x.season_id,x.match_id,mk.public_id AS id,x.day
         FROM api.home_match_dates x JOIN api.match_keys mk ON mk.match_id=x.match_id
         WHERE ${inScope("x")}${played ? " AND x.status='finished'" : ""}${fence}`
      : kind === "player"
      ? // His matches via pure Index-Only Scans on api.player_match_keys, then lean api.home_match_dates
        // for day/edition filtering so 15-table api.fixtures only runs on the final page `f`.
        `SELECT x.season_id,x.match_id,mk.public_id AS id,x.day
         FROM api.home_match_dates x JOIN api.match_keys mk ON mk.match_id=x.match_id
         WHERE ${inScope("x")} AND x.match_id=ANY(ARRAY(SELECT DISTINCT a.match_id FROM api.player_match_keys a
           WHERE a.player_id=${actorId} AND ${pin("a")}))${fence}`
      : `SELECT x.season_id,x.match_id,mk.public_id AS id,x.day
         FROM (
           SELECT m.season_id,m.match_id,m.day FROM api.home_match_dates m
           WHERE m.home_internal_id=${actorId} AND ${inScope("m")}${played ? " AND m.status='finished'" : ""}
           UNION ALL
           SELECT m.season_id,m.match_id,m.day FROM api.home_match_dates m
           WHERE m.away_internal_id=${actorId} AND m.home_internal_id IS DISTINCT FROM ${actorId} AND ${inScope("m")}${played ? " AND m.status='finished'" : ""}
         ) x
         JOIN api.match_keys mk ON mk.match_id=x.match_id
         WHERE true${fence}`;
  // A club's fixtures are read with their forecast (skipped when played=1 since no upcoming fixtures exist).
  const fixtures = kind === "club" && !played ? `(SELECT f.*,${FORECAST_COLUMN} FROM f) f` : "f",
    forecastKey = kind === "club" && !played && generation !== null ? `(${clubForecasts(season, actorId, editions)}) forecast_key,` : "";
  const limit = bindValue(values, pagination.limit),
    offset = bindValue(values, pagination.offset);
  // The page's matches as an array: one index read per match, where a join against the
  // page would read the season's matches (and, for the appearances, the season's players).
  const paged = (alias) => `${pin(alias)} AND ${alias}.match_id=ANY(ARRAY(SELECT match_id FROM page))`;
  // Skip api.match_team_sides in SQL for /api/read/player?detail=summary (SP-5), and skip
  // per-match match_player_summary aggregate when detail is summary/preview (m.players is built in JS).
  const recordColumns = matchRecordColumns({
    shots: !isPreview && includes.has("shots"),
    players: detail === "full",
    teamStats: !(kind === "player" && detail === "summary"),
    scoring: !isPreview,
    season,
  });
  const appearancesCte = withAppearances
    ? `,
    actor_appearances AS MATERIALIZED (
      SELECT ${isPreview ? PREVIEW_APPEARANCE_COLUMNS : "a.*"},f.id AS match_key,
        f.id||':'||pk.public_id AS appearance_id,
        pk.public_id AS player_key,tk.public_id AS team_key
      FROM f
      JOIN api.player_appearances a ON a.season_id=f.season_id AND a.match_id=f.match_id
      LEFT JOIN api.player_keys pk ON pk.player_id=a.player_id
      LEFT JOIN api.team_keys tk ON tk.team_id=a.team_id
      WHERE a.${kind === "player" ? "player_id" : "team_id"}=${actorId} AND ${paged("a")}
    )`
    : "";
  const sql = `WITH publication AS MATERIALIZED (${publication}),
    actor_matches AS MATERIALIZED (${candidates}),
    page AS MATERIALIZED (SELECT * FROM actor_matches ORDER BY day DESC NULLS LAST,id DESC LIMIT ${limit} OFFSET ${offset}),
    f AS MATERIALIZED (SELECT x.* FROM api.fixtures x WHERE ${paged("x")}),
    context_teams AS MATERIALIZED (SELECT id FROM (SELECT home_internal_id AS id FROM f UNION SELECT away_internal_id FROM f${kind === "club" ? ` UNION SELECT ${actorId}` : ""}) ct WHERE id IS NOT NULL),
    context_team_matches AS MATERIALIZED (
      SELECT x.home_internal_id AS team_id,x.season_id,x.match_id,x.competition_season_id
      FROM api.home_match_dates x
      WHERE ${inScope("x")} AND x.home_internal_id=ANY(ARRAY(SELECT id FROM context_teams))
      UNION ALL
      SELECT x.away_internal_id AS team_id,x.season_id,x.match_id,x.competition_season_id
      FROM api.home_match_dates x
      WHERE ${inScope("x")} AND x.away_internal_id=ANY(ARRAY(SELECT id FROM context_teams))
        AND x.home_internal_id IS DISTINCT FROM x.away_internal_id
    ),
    context_team_stats AS (
      SELECT m.team_id,
        array_agg(DISTINCT e.league_id ORDER BY e.league_id) AS league_ids,
        count(*) FILTER(WHERE d.detail_collected)::int AS sample_matches
      FROM context_team_matches m
      JOIN api.edition_keys e ON e.competition_season_id=m.competition_season_id
      LEFT JOIN api.match_detail_state d ON d.season_id=m.season_id AND d.match_id=m.match_id AND ${pin("d")}
      GROUP BY m.team_id
    )${appearancesCte}
    SELECT publication.*,${forecastKey}(SELECT count(*)::int FROM actor_matches) AS total,
      (SELECT coalesce(json_agg(row_to_json(f) ORDER BY f.day DESC NULLS LAST,f.id DESC),'[]'::json) FROM ${fixtures}) fixtures,
      (SELECT coalesce(json_agg(r ORDER BY r.day DESC NULLS LAST,r.id DESC),'[]'::json) FROM (
         SELECT f.day,f.id,${recordColumns} FROM f) r) records,
      ${
        withAppearances
          ? `(SELECT coalesce(json_agg(r ORDER BY r.match_key,r.appearance_id),'[]'::json) FROM actor_appearances r)`
          : "'[]'::json"
      } appearances,${
        kind === "club" && withAppearances
          ? `
      (SELECT coalesce(jsonb_object_agg(sp.player_public_id, round(coalesce(lv.score, pp.score)::numeric, 1)), '{}'::jsonb)
       FROM (SELECT DISTINCT a.player_id AS player_key, a.player_key AS player_public_id FROM actor_appearances a) sp
       LEFT JOIN api.player_levels_keys lv ON lv.season_id=${season} AND lv.player_key=sp.player_key
       LEFT JOIN api.power_players_keys pp ON pp.season_id=${season} AND pp.player_key=sp.player_key
       WHERE coalesce(lv.score, pp.score) IS NOT NULL) player_scores,`
          : ""
      }
      (SELECT coalesce(json_agg(r ORDER BY r.id),'[]'::json) FROM (
         SELECT k.public_id AS id,k.name,k.image_url,k.country,
           ts.league_ids,
           coalesce(ts.sample_matches,0) AS sample_matches
         FROM api.team_keys k
         LEFT JOIN context_team_stats ts ON ts.team_id=k.team_id
         WHERE k.team_id IN (SELECT id FROM context_teams)) r) teams,
      (SELECT coalesce(json_agg(c ORDER BY c.id),'[]'::json) FROM api.competitions c WHERE c.id IN (SELECT league_id FROM f)) competitions
    FROM publication`;
  return { sql, values, withAppearances };
}

// The form of each kind's answer (its version names it): to change with it.
// 2: each side's scoring (VI-23 stage 8): a read cached before it would read as unknown.
// club-3: the matches to come's forecasts (GH139): a read cached before has none to show.
// club-4: squad player season Score Vega map (`playerScores`, GH #441) on club reads with appearances.
const SHAPE = { league: "league-2", club: "club-4", player: "player-2" };

/**
 * The version of an actor's read that names no publication. A league's is its edition's.
 * A club's or a player's is made of the editions of his own matches in the scope (a
 * season's every edition changes with any league's match): where the read finds his
 * matches, the fixtures of a club and the appearances of a player. A club's takes its
 * matches to come's forecasts too, in the same statement.
 */
function actorVersion(read, kind, scope, actor, resolved, now, { played = false, withAppearances = false } = {}) {
  if (kind === "league") return scopeVersion(read, SHAPE.league, scope, now);
  const values = [resolved.seasonId, resolved.actorId];
  const editions = scope.leagueIds === null ? null : `${bindValue(values, resolved.ids)}::int[]`;
  const editionFilter = editions ? ` AND m.competition_season_id=ANY(${editions})` : "";
  const source =
    kind === "player"
      ? `SELECT DISTINCT m.competition_season_id AS id
         FROM (SELECT DISTINCT a.match_id FROM api.player_match_keys a WHERE a.player_id=$2::int AND a.season_id=$1::smallint) pm
         JOIN api.home_match_dates m ON m.season_id=$1::smallint AND m.match_id=pm.match_id
         WHERE true${editionFilter}`
      : `SELECT DISTINCT x.competition_season_id AS id
         FROM (
           SELECT m.competition_season_id FROM api.home_match_dates m
           WHERE m.home_internal_id=$2::int AND m.season_id=$1::smallint${editionFilter}
           UNION ALL
           SELECT m.competition_season_id FROM api.home_match_dates m
           WHERE m.away_internal_id=$2::int AND m.home_internal_id IS DISTINCT FROM $2::int AND m.season_id=$1::smallint${editionFilter}
         ) x`;
  const shape = kind === "club" && played ? "club-played-2" : SHAPE[kind];
  const clubExtra =
    kind === "club"
      ? !played && withAppearances
        ? `SELECT json_build_array((${clubForecasts("$1::smallint", "$2::int", editions)}), (${clubScoresFreshness("$1::smallint")}))`
        : !played
          ? clubForecasts("$1::smallint", "$2::int", editions)
          : withAppearances
            ? clubScoresFreshness("$1::smallint")
            : undefined
      : undefined;
  return editionsVersion(
    read,
    [shape, scope.season, actor],
    source,
    values,
    now,
    clubExtra ? { extra: clubExtra } : undefined,
  );
}

export function createActorRoute(read, { clock = Date.now } = {}) {
  return async (req, path, params) => {
    const kind = { "/api/read/player": "player", "/api/read/club": "club", "/api/read/league": "league" }[path];
    if (!kind) return null;
    if (!["GET", "HEAD"].includes(req.method)) reject(405, "Méthode non autorisée.");
    const actorKey = kind === "player" ? "player" : "team";
    validateParams(
      params,
      kind === "league"
        ? ["season", "league", "generation", "page", "limit", "detail", "played", "v"]
        : kind === "club"
          ? ["season", "leagues", "league", "generation", "v", actorKey, "page", "limit", "include", "detail", "played"]
          : ["season", "leagues", "league", "generation", "v", actorKey, "page", "limit", "include", "detail"],
    );
    // `played=1`: finished matches alone (league and club). Avoids paging through upcoming
    // matches before reaching played form & appearances on upcoming match pages (GH #394 SP-5).
    const played = params.get("played");
    if (played !== null && played !== "1") reject(400, "Filtre invalide.");
    const includes = new Set((params.get("include") || "").split(",").filter(Boolean));
    if ([...includes].some((value) => !["appearances", "shots"].includes(value))) reject(400, "Détail invalide.");
    const detail = params.get("detail") || "full";
    const allowedDetails = kind === "club" ? ["full", "summary", "preview"] : ["full", "summary"];
    if (!allowedDetails.includes(detail)) reject(400, "Détail invalide.");
    if (detail === "preview" && includes.has("shots")) reject(400, "Détail invalide.");
    const scope = parseReadScope(params),
      pagination = readPageArgs(params, 25);
    // A league is read whole in the summary detail only: one competition, no player rows.
    if (kind === "league" && (scope.leagueIds?.length !== 1 || detail !== "summary")) reject(400, "Périmètre invalide.");
    const actor = kind === "league" ? scope.leagueIds[0] : params.get(actorKey);
    if (kind !== "league" && !ACTOR[kind].test(actor || "")) reject(400, "Identifiant invalide.");
    const playedOnly = played === "1";
    // A read that names no publication is validated by the version of what it is made
    // from: whoever holds it keeps it until a match of its editions changes. A club's read
    // named by its publication is validated by its answer, whose forecasts change under the
    // same publication (GH139), as the presence and discipline reads are.
    const versioned = versionParam(params);
    const cached = versioned || (kind === "club" && !playedOnly) ? null : await readValidator(req, params, scope, read);
    if (cached) return cached;
    // A league's version needs none of its ids: it is asked before anything else.
    let gate = versioned && kind === "league" ? versionGate(req, params, await actorVersion(read, kind, scope, actor, null, clock())) : null;
    if (gate?.unchanged) return gate.unchanged;
    const resolved = await resolveActor(read, kind, scope, actor);
    if (versioned && !gate) {
      gate = versionGate(
        req,
        params,
        await actorVersion(read, kind, scope, actor, resolved, clock(), {
          played: playedOnly,
          withAppearances: kind === "player" || includes.has("appearances"),
        }),
      );
      if (gate.unchanged) return gate.unchanged;
    }
    const request = actorQuery(kind, scope, actor, includes, pagination, params.get("generation"), resolved, { played: playedOnly, detail });
    const [snapshot] = await read(request.sql, request.values);
    checkReadGeneration(params, snapshot?.generation);
    const appearances = (snapshot.appearances || []).map((a) => appearanceRecord(a, { omitNulls: true }));
    const ids = new Map();
    for (const a of appearances) ids.set(a.matchId, [...(ids.get(a.matchId) || []), a.id]);
    const matches = (snapshot.records || [])
      .map((r) => assembleMatch(r))
      .filter(Boolean)
      .map((m) => {
        // As on main: a summary or preview keeps a club's team statistics and its reliability flag only.
        if (detail === "summary" || detail === "preview") {
          if (kind === "player") m.stats = [];
          m.coverage = kind === "player" ? {} : { teamStatsReliable: m.coverage.teamStatsReliable };
        }
        m.players = ids.get(m.id) || [];
        return m;
      });
    const data = {
      meta: {
        storage: "aws-relational",
        currentSeason: scope.season,
        source: "AWS",
        retrievedAt: snapshot.source_retrieved_at,
        startDate: snapshot.start_date,
        endDate: snapshot.end_date,
        shotsLoaded: detail !== "preview" && includes.has("shots"),
        appearancesLoaded: request.withAppearances,
        actor: { kind, id: actor },
        detail,
        notes: [],
      },
      metrics: [],
      competitions: (snapshot.competitions || []).map((c) => ({
        id: c.id, name: c.name, country: c.country, providerCountry: c.country, imageUrl: c.image_url, seasons: c.seasons || [],
      })),
      teams: (snapshot.teams || []).map((t) => ({
        id: t.id, name: t.name, imageUrl: t.image_url, country: t.country ?? null, leagueIds: t.league_ids || [],
        sampleMatches: t.sample_matches, seasons: [scope.season],
      })),
      fixtures: (snapshot.fixtures || []).map(kind === "club" ? clubFixture : fixture),
      matches,
      appearances,
      ...(kind === "club" && request.withAppearances ? { playerScores: snapshot.player_scores || {} } : {}),
    };
    const total = Number(snapshot.total || 0);
    return readResponse(req, params, snapshot, data, {
      pagination: { page: pagination.page, limit: pagination.limit, total, pages: Math.max(1, Math.ceil(total / pagination.limit)) },
      maxBytes: 2 * 1024 * 1024,
      ...(gate ? { version: gate.version, etag: gate.etag } : { periodKey: snapshot.forecast_key ?? null }),
    });
  };
}
