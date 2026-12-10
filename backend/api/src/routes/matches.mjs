/**
 * GET /api/fixtures and GET /api/matches/{id}/summary — same parameters and same
 * response as fixturePage() and summary() of the previous backend's relational-core.js
 * on main, read from api.fixtures, api.match_sides, api.match_shots and
 * api.player_appearances (021_api_matches.sql).
 *
 * Differences with the legacy read, by construction (listed for the parity
 * comparison):
 * - statuses are the normalized ones (a provider "started" reads "in_play");
 * - team statistics are typed columns: `label` is null (the site has its own labels),
 *   `homeRaw`/`awayRaw` repeat the number, `format` is "double" for xG and "integer"
 *   otherwise, `reliable` is true;
 * - a referee or a stadium is its name, as main returns the source's names (main's
 *   club profile prints them as text);
 * - shot periods are the normalized period names (first_half, second_half, …);
 * - `warnings` and `warningCodes` are empty (data warnings are kept in ops);
 * - an appearance id is `<match id>:<player id>`.
 *
 * Added here: `teams=t_…,t_…` (exactly two) keeps the meetings of two clubs, whatever the
 * season, so that a head-to-head is one read and not a league's whole history.
 */
import { editionArtworkFields } from "../edition-artwork.mjs";
import { createHash } from "node:crypto";
import { matchesEtag, reject, send, validateParams } from "../http.mjs";
import { editionsVersion, generationParam, versionGate, versionParam } from "../publication.mjs";

const MATCH = /^m_(?:[A-Za-z0-9]{6}|v\d{7})$/,
  LEAGUE = /^l_(?:[A-Za-z0-9]{6}|v\d{7})$/,
  TEAM = /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/,
  // Accept canonical seasons (2025, 2025/2026) and bounded native edition labels emitted by the API
  // (e.g. "2025 Morocco", "2023 Cote d'Ivoire", "Intl_Friendlies_2026", "2026-2027") while rejecting truncated years like "2025-26" — GH #417 R1.
  SEASON = /^(?:\d{4}(?:[/-]\d{4})?(?: +[A-Za-z][A-Za-z0-9'/ -]{0,60})?|[A-Za-z][A-Za-z0-9_' -]{0,40}\d{4}(?:[/-]\d{4})?)$/;
const PAGE_TTL = 120;
const FINISHED_STABLE_MS = 48 * 3600 * 1000;

/** Tiered freshness for a match response: finished >48h ago is effectively immutable (3600 s),
 * recently finished is 120 s, and upcoming/in-play stays 15 s (PERF-API-5). */
export function finishedMatchTtl(status, kickoffAt, day, now = Date.now()) {
  if (status !== "finished") return 15;
  const raw = kickoffAt ?? (day ? `${String(day).slice(0, 10)}T23:59:59Z` : null);
  const ms = raw instanceof Date ? raw.getTime() : raw ? Date.parse(raw) : NaN;
  return Number.isFinite(ms) && now - ms > FINISHED_STABLE_MS ? 3600 : 120;
}
const digest = (s) => createHash("sha256").update(s).digest("hex");
const dateOk = (s) => /^\d{4}-\d{2}-\d{2}$/.test(s) && Number.isFinite(Date.parse(s)) && new Date(s).toISOString().slice(0, 10) === s;

export const tag = (req, version) => {
  const url = new URL(req.url);
  return `W/"core-v3-${digest(url.pathname + url.search + "|v3|" + version)}"`;
};

const publication = "SELECT generation::text AS version, published_at FROM api.publication";
const fixturePublication = `SELECT g.generation::text AS version, g.published_at,
  coalesce((SELECT max(l.computed_at)::text FROM api.match_lineup_forecasts l), '') || '|' ||
  coalesce((SELECT max(fl.computed_at)::text FROM api.match_forecast_log fl), '') AS forecast_ver
 FROM api.publication g`;
const fixtureEtag = (req, row) => tag(req, `${row.version}|${row.forecast_ver || ""}`);

export function pageArgs(p, defaultLimit, scope) {
  const raw = p.get("limit") ?? String(defaultLimit),
    limit = Number(raw);
  if (!/^[1-9]\d{0,2}$/.test(raw) || limit > 100) reject(400, "Taille de page invalide.");
  const fingerprint = digest(JSON.stringify([scope, limit]));
  let cursor = null;
  if (p.has("cursor")) {
    try {
      const str = p.get("cursor");
      if (!/^[A-Za-z0-9_-]{1,1024}$/.test(str)) throw Error();
      cursor = JSON.parse(Buffer.from(str, "base64url").toString());
      if (
        cursor.scope !== fingerprint ||
        !MATCH.test(cursor.id) ||
        !(cursor.day === null || dateOk(cursor.day)) ||
        typeof cursor.generation !== "string" ||
        cursor.generation.length > 80
      )
        throw Error();
    } catch {
      reject(400, "Curseur invalide.");
    }
  }
  return { limit, cursor, fingerprint };
}

export function nextPage(rows, state, args) {
  if (args.cursor && args.cursor.generation !== state.version) reject(409, "La publication a changé. Rechargez la première page.");
  const last = rows[args.limit - 1];
  const nextCursor =
    rows.length > args.limit
      ? Buffer.from(JSON.stringify({ scope: args.fingerprint, generation: state.version, day: last.day, id: last.id })).toString("base64url")
      : null;
  return { limit: args.limit, nextCursor, generation: state.version };
}

function keyset(alias, dayParam, idParam, order = "asc") {
  const comparison = order === "desc" ? "<" : ">";
  return `(${alias}.day ${comparison} ${dayParam}::date OR (${alias}.day IS NULL AND ${dayParam}::date IS NOT NULL)
 OR (${alias}.day IS NOT DISTINCT FROM ${dayParam}::date AND ${alias}.id ${comparison} ${idParam}))`;
}

const FIXTURE_COLUMNS = `f.id,f.season,f.native_season,f.day,f.time_utc,f.status,f.round_name,f.has_playoff,
 f.home_team_id,f.home_name,f.home_image_url,f.away_team_id,f.away_name,f.away_image_url,
 f.league_id,f.league_name,f.league_image_url,f.edition_emblem_url,f.score_home,f.score_away,f.score_penalty_home,f.score_penalty_away`;

/** The forecast column `fixture()` reads, for the api.fixtures row `f`: null unless upcoming, in play, or suspended.
 * Keeps `home_win`/`draw`/`away_win` from `api.match_forecasts` (existing contract) while preferring confirmed
 * `api.match_lineup_forecasts` expected-goal rates (`home_goals`/`away_goals`). Falls back to `api.match_forecast_log`
 * (then `api.match_lineup_forecasts`) after kick-off if `forecast.refresh` clears `agg.match_forecasts` (GH #399). */
export const FORECAST_COLUMN = `CASE
 WHEN f.status='not_started' THEN (
  SELECT json_build_object(
    'home_win',mf.home_win,'draw',mf.draw,'away_win',mf.away_win,
    'home_goals',coalesce(mlf.home_goals,mf.home_goals),'away_goals',coalesce(mlf.away_goals,mf.away_goals))
  FROM api.match_forecasts mf
  LEFT JOIN api.match_lineup_forecasts mlf ON mlf.match_key=mf.match_key
  WHERE mf.match_key=f.match_id LIMIT 1)
 WHEN f.status IN ('in_play','suspended') THEN coalesce(
  (SELECT json_build_object(
    'home_win',mf.home_win,'draw',mf.draw,'away_win',mf.away_win,
    'home_goals',coalesce(mlf.home_goals,mf.home_goals),'away_goals',coalesce(mlf.away_goals,mf.away_goals))
   FROM api.match_forecasts mf
   LEFT JOIN api.match_lineup_forecasts mlf ON mlf.match_key=mf.match_key
   WHERE mf.match_key=f.match_id LIMIT 1),
  (SELECT json_build_object(
    'home_win',mfl.home_win,'draw',mfl.draw,'away_win',mfl.away_win,
    'home_goals',coalesce(mlf.home_goals,mfl.home_goals),'away_goals',coalesce(mlf.away_goals,mfl.away_goals))
   FROM api.match_forecast_log mfl
   LEFT JOIN api.match_lineup_forecasts mlf ON mlf.match_key=mfl.match_key
   WHERE mfl.match_key=f.match_id LIMIT 1),
  (SELECT json_build_object(
    'home_win',mlf.home_win,'draw',mlf.draw,'away_win',mlf.away_win,
    'home_goals',mlf.home_goals,'away_goals',mlf.away_goals)
   FROM api.match_lineup_forecasts mlf
   WHERE mlf.match_key=f.match_id LIMIT 1))
END AS forecast`;

const round4 = (v) => Math.round(Number(v) * 10000) / 10000;

/** The model's forecast of a match to come (api.match_forecasts' shares), as the site reads it; null without one. */
export function forecastOf(f) {
  return f ? { home: round4(f.home_win), draw: round4(f.draw), away: round4(f.away_win) } : null;
}

/** The expected-goal scoring rates (λ_home, λ_away) carried beside a forecast for client-side live win probabilities (GH #399). */
export function ratesOf(f) {
  if (!f || f.home_goals == null || f.away_goals == null) return null;
  const home = Number(f.home_goals);
  const away = Number(f.away_goals);
  return Number.isFinite(home) && Number.isFinite(away) && home > 0 && away > 0
    ? { home: round4(home), away: round4(away) }
    : null;
}

export function fixture(row) {
  const team = (side) => ({ id: row[side + "_team_id"], name: row[side + "_name"], image_url: row[side + "_image_url"] });
  // Every competition's lists show the forecast of each match to come or in play (VI-19, GH #399).
  const active = row.status === "not_started" || row.status === "in_play" || row.status === "suspended";
  const forecast = active ? forecastOf(row.forecast) : null;
  const rates = active ? ratesOf(row.forecast) : null;
  return {
    ...(forecast && { forecast }),
    ...(rates && { rates }),
    ...editionArtworkFields(row.edition_emblem_url),
    id: row.id,
    season: row.native_season ?? row.season,
    date: row.day,
    time_utc: row.time_utc,
    status: row.status,
    round_name: row.round_name,
    has_playoff: row.has_playoff,
    home_team: team("home"),
    away_team: team("away"),
    league: { id: row.league_id, name: row.league_name, image_url: row.league_image_url },
    score_home: row.score_home,
    score_away: row.score_away,
    score_penalty_home: row.score_penalty_home,
    score_penalty_away: row.score_penalty_away,
  };
}

function list(p, key, pattern, max) {
  const raw = p.get(key) || "",
    values = raw ? raw.split(",") : [];
  if (values.length > max || values.some((v) => !pattern.test(v))) reject(400, "Identifiants invalides.");
  return [...new Set(values)].sort();
}

export async function fixturePage(req, p, read) {
  validateParams(p, ["league", "leagues", "season", "seasons", "teams", "status", "from", "to", "q", "limit", "cursor", "order"]);
  if ((p.has("league") && p.has("leagues")) || (p.has("season") && p.has("seasons"))) reject(400, "Filtres incompatibles.");
  if ((p.has("season") && !p.get("season")) || (p.has("seasons") && !p.get("seasons"))) reject(400, "Saison invalide.");
  const leagues = list(p, p.has("league") ? "league" : "leagues", LEAGUE, 100),
    seasons = list(p, p.has("season") ? "season" : "seasons", SEASON, 2),
    teams = list(p, "teams", TEAM, 2);
  if (p.has("teams") && teams.length !== 2) reject(400, "Deux équipes attendues.");
  const status = p.get("status") || "all",
    order = p.get("order") || "asc",
    from = p.get("from"),
    to = p.get("to"),
    q = p.get("q") || "";
  if (
    !["all", "played", "upcoming"].includes(status) ||
    !["asc", "desc"].includes(order) ||
    (from && !dateOk(from)) ||
    (to && !dateOk(to)) ||
    (from && to && from > to) ||
    q.length > 200
  )
    reject(400, "Filtres invalides.");
  // A search by text reads every fixture of its scope through a LIKE no index serves: without a league, a season or
  // two clubs, every fixture of the base, under the 8 s timeout. Refused before any query (security review of
  // 23 November 2026); the site always sends a season with it (match-pages.js, calendar-week.js).
  if (q && !leagues.length && !seasons.length && !teams.length) reject(400, "Une recherche demande une compétition, une saison ou deux clubs.");
  const args = pageArgs(p, 50, ["fixtures", leagues, seasons, status, from, to, q, ...(order === "desc" ? [order] : []), ...(teams.length ? [{ teams }] : [])]),
    binds = [],
    terms = [];
  const bind = (v) => {
    binds.push(v);
    return "$" + binds.length;
  };
  if (leagues.length) {
    // The leagues' editions first: core.matches is indexed on its edition, not on the public
    // league id the view computes (a league's upcoming fixtures read every match to come
    // of the base: 0.3 s on 11 November 2026, 30 ms through the editions).
    const k = bind(leagues);
    terms.push("f.competition_season_id=ANY(ARRAY(SELECT e.competition_season_id FROM api.edition_keys e WHERE e.league_id=ANY(" + k + "::text[])))");
    terms.push("f.league_id=ANY(" + k + "::text[])");
  }
  if (seasons.length) {
    const k = bind(seasons);
    // Push indexed season_id pruning onto core.matches (matches_season_day_id) so broad
    // /api/fixtures?season=... queries never scan historical seasons across the whole table.
    terms.push(
      "f.season_id=ANY(ARRAY(SELECT DISTINCT e.season_id FROM api.edition_keys e WHERE e.season=ANY(" +
        k +
        "::text[]) OR e.native_label=ANY(" +
        k +
        "::text[])))",
    );
    terms.push("(f.season=ANY(" + k + "::text[]) OR f.native_season=ANY(" + k + "::text[]))");
  }
  if (teams.length) {
    // The two clubs' internal ids, read once: the match's own team columns are indexed.
    const pair = "(ARRAY(SELECT api.internal_id('team',t) FROM unnest(" + bind(teams) + "::text[]) t))";
    terms.push("f.home_internal_id=ANY" + pair + " AND f.away_internal_id=ANY" + pair + " AND f.home_internal_id<>f.away_internal_id");
  }
  if (status !== "all") terms.push(status === "played" ? "f.status='finished'" : "f.status='not_started'");
  if (from) terms.push("f.day>=" + bind(from) + "::date");
  if (to) terms.push("f.day<=" + bind(to) + "::date");
  if (q) {
    const like = "%" + q.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[\\%_]/g, "\\$&") + "%";
    terms.push(
      "regexp_replace(normalize(lower(concat_ws(' ',f.home_name,f.away_name,f.league_name)),NFD),'[̀-ͯ]','','g') LIKE " + bind(like),
    );
  }
  if (args.cursor) terms.push(keyset("f", bind(args.cursor.day), bind(args.cursor.id), order));
  if (req.method === "HEAD" || req.headers.has("if-none-match")) {
    const [g] = await read(fixturePublication);
    if (!g) reject(503, "Publication indisponible.");
    nextPage([], g, args);
    const etag = fixtureEtag(req, g);
    if (req.method === "HEAD" || matchesEtag(req.headers.get("if-none-match"), etag))
      return send(req, null, 200, { etag, ttl: PAGE_TTL });
  }
  const direction = order.toUpperCase();
  const rows = `SELECT ${FIXTURE_COLUMNS},${FORECAST_COLUMN} FROM api.fixtures f ${terms.length ? "WHERE " + terms.join(" AND ") : ""}
 ORDER BY f.day ${direction} NULLS LAST,f.id ${direction} LIMIT ${bind(args.limit + 1)}`;
  // A search by text is given 3 s, not the reader's 8 (db.mjs, PLANNER_SETTINGS.searchTimeout); a list, its one statement.
  const [r] = await read(
    `SELECT g.*,(SELECT coalesce(json_agg(r),'[]'::json) FROM (${rows}) r) AS rows FROM (${fixturePublication}) g`,
    binds,
    q ? { plan: ["searchTimeout"] } : {},
  );
  if (!r) reject(503, "Publication indisponible.");
  const pagination = nextPage(r.rows, r, args);
  return send(req, { data: { matches: r.rows.slice(0, args.limit).map(fixture) }, pagination }, 200, {
    etag: fixtureEtag(req, r),
    ttl: PAGE_TTL,
    maxBytes: 2 * 1024 * 1024,
  });
}

/**
 * GET /api/fixtures/season?league=l_…&season=…: every fixture of one competition's season in one read (FAILURE_MODES_
 * OPTIMISATIONS.md GH129): the rows of /api/fixtures (status all, its columns and forecast, its order: day, then id) and
 * the publication's generation, in one statement. 1 000 fixtures at most: a longer season is a 413 SEASON_TOO_LARGE and
 * the site reads /api/fixtures' pages, never a season cut short. Its validator and edge time are /api/fixtures'.
 */
export const SEASON_FIXTURES_MAX = 1000;
// Pinned to a publication (`generation`, the site's manifest's): another than the current one is refused (409), never
// answered with the current one's rows under its URL, so that no cache keeps one publication's season as another's
// (GH129-i, GH129-k).
const SEASON_FIXTURES_MAX_BYTES = 4 * 1024 * 1024;
const changed = () => reject(409, "La publication a changé. Rechargez la saison.");
const tooLarge = () => reject(413, `Plus de ${SEASON_FIXTURES_MAX} rencontres : lisez /api/fixtures par pages.`, "SEASON_TOO_LARGE");
// The refusal send() gives a GET whose answer passes its bytes (http.mjs), word for word.
const tooHeavy = (req) => send(req, { error: { code: "PAGE_TOO_LARGE", message: "Réduisez la taille de page.", retry: false } }, 413);
const NAV_FIXTURE_COLUMNS = `f.id,f.season,f.native_season,f.day,f.time_utc,f.status,f.round_name,f.has_playoff,
 f.home_team_id,f.home_name,f.home_image_url,f.away_team_id,f.away_name,f.away_image_url,
 f.score_home,f.score_away,f.score_penalty_home,f.score_penalty_away,
 CASE WHEN f.status='finished' THEN (SELECT s.xg::numeric::float8 FROM api.match_team_stat_rows s WHERE s.season_id=f.season_id AND s.match_id=f.match_id AND s.team_id=f.home_internal_id AND s.period='all') END AS xg_home,
 CASE WHEN f.status='finished' THEN (SELECT s.xg::numeric::float8 FROM api.match_team_stat_rows s WHERE s.season_id=f.season_id AND s.match_id=f.match_id AND s.team_id=f.away_internal_id AND s.period='all') END AS xg_away,
 ${FORECAST_COLUMN}`;
const NAV_SHAPE = "fixtures-season-nav-3";

const finiteNumber = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);

function navFixture(row) {
  const active = row.status === "not_started" || row.status === "in_play" || row.status === "suspended";
  const forecast = active ? forecastOf(row.forecast) : null;
  const rates = active ? ratesOf(row.forecast) : null;
  const xgHome = finiteNumber(row.xg_home);
  const xgAway = finiteNumber(row.xg_away);
  return {
    id: row.id,
    season: row.native_season ?? row.season,
    date: row.day,
    time_utc: row.time_utc,
    status: row.status,
    round_name: row.round_name,
    has_playoff: row.has_playoff,
    home_team: { id: row.home_team_id, name: row.home_name, image_url: row.home_image_url },
    away_team: { id: row.away_team_id, name: row.away_name, image_url: row.away_image_url },
    score_home: row.score_home,
    score_away: row.score_away,
    score_penalty_home: row.score_penalty_home,
    score_penalty_away: row.score_penalty_away,
    ...(xgHome != null && { xg_home: xgHome }),
    ...(xgAway != null && { xg_away: xgAway }),
    ...(forecast && { forecast }),
    ...(rates && { rates }),
  };
}

// The season's fixtures, as /api/fixtures selects them for one league and season.
const SEASON_SELECTION = `f.competition_season_id=ANY(ARRAY(SELECT e.competition_season_id FROM api.edition_keys e WHERE e.league_id=$1)) AND f.league_id=$1
 AND (f.season=$2 OR f.native_season=$2)`;
export async function seasonFixtures(req, p, read, clock = Date.now) {
  validateParams(p, ["league", "season", "generation", "detail", "v"]);
  const league = p.get("league"),
    season = p.get("season"),
    detail = p.get("detail") || "full";
  if (!LEAGUE.test(league || "") || !SEASON.test(season || "")) reject(400, "Filtres invalides.");
  if (!["full", "nav"].includes(detail)) reject(400, "Détail invalide.");
  // The publication's own text, or a 400 before any query (publication.mjs).
  const pinned = generationParam(p);
  if (detail !== "nav" && p.has("v")) reject(400, "Filtres invalides.");
  const isNav = detail === "nav";
  // Edition-versioned 304 fast-path for detail=nav (GH #394 SP-5): matches the exact
  // season OR native_label editions selected by SEASON_SELECTION in 1 statement.
  let gate = null;
  if (isNav && versionParam(p)) {
    const [vRow] = await read(
      `SELECT coalesce(json_agg(json_build_array(e.competition_season_id,coalesce(v.version,0),e.retrieved_at,e.match_count,
          e.finished_count,e.collected_count,e.team_count) ORDER BY e.competition_season_id),'[]'::json) AS editions,
        coalesce(sum(e.match_count),0)::int AS total_matches,
        json_build_array(
          (SELECT json_build_array(count(*),max(fm.fitted_at)) FROM api.match_forecasts_meta fm
           WHERE fm.season_id=ANY(ARRAY(SELECT DISTINCT ek.season_id FROM api.edition_keys ek WHERE ek.league_id=$1 AND (ek.season=$2 OR ek.native_label=$2)))),
          (SELECT json_build_array(count(*),max(l.computed_at)) FROM api.match_lineup_forecasts l
           WHERE l.season_id=ANY(ARRAY(SELECT DISTINCT ek.season_id FROM api.edition_keys ek WHERE ek.league_id=$1 AND (ek.season=$2 OR ek.native_label=$2)))),
          (SELECT json_build_array(count(*),max(fl.computed_at)) FROM api.match_forecast_log_meta fl
           WHERE fl.season_id=ANY(ARRAY(SELECT DISTINCT ek.season_id FROM api.edition_keys ek WHERE ek.league_id=$1 AND (ek.season=$2 OR ek.native_label=$2))))
        ) AS forecast_ver
       FROM api.editions e
       LEFT JOIN api.versions v ON v.resource_kind='competition_season' AND v.resource_id=e.competition_season_id
       WHERE e.league_id=$1 AND (e.season=$2 OR e.native_label=$2)`,
      [league, season],
    );
    const version = createHash("sha256")
      .update(
        JSON.stringify([
          NAV_SHAPE,
          league,
          season,
          vRow?.editions ?? [],
          vRow?.forecast_ver ?? "",
          Math.floor(clock() / 86_400_000),
        ]),
      )
      .digest("hex")
      .slice(0, 16);
    gate = versionGate(req, p, version, { ttl: PAGE_TTL, stale: { revalidate: 300, error: 3600 } });
    // HEAD never skips the 1,000-fixture / 4 MiB checks (GH129-l/o); conditional GET skips only when <= SEASON_FIXTURES_MAX.
    if (gate.unchanged && req.method !== "HEAD" && Number(vRow?.total_matches || 0) <= SEASON_FIXTURES_MAX) {
      return gate.unchanged;
    }
  }
  // A HEAD and a conditional GET answer as the GET (GH129-l, GH129-o): its two limits, the fixtures (more than 1 000)
  // and the answer's bytes (more than 4 MiB), are the same 413 no-store for them, never a 200 an edge would keep nor a
  // 304. The bytes are known only from the answer: they read the season, rows included, as the GET does (a
  // revalidation costs the GET's statement).
  const cols = isNav ? NAV_FIXTURE_COLUMNS : `${FIXTURE_COLUMNS},${FORECAST_COLUMN}`;
  const rows = `SELECT ${cols} FROM api.fixtures f
 WHERE ${SEASON_SELECTION}
 ORDER BY f.day ASC NULLS LAST,f.id ASC LIMIT ${SEASON_FIXTURES_MAX + 1}`;
  const [r] = await read(`SELECT g.*,(SELECT coalesce(json_agg(r),'[]'::json) FROM (${rows}) r) AS rows FROM (${fixturePublication}) g`, [league, season]);
  if (!r) reject(503, "Publication indisponible.");
  if (pinned !== null && r.version !== pinned) changed();
  if (r.rows.length > SEASON_FIXTURES_MAX) tooLarge();
  const mapper = isNav ? navFixture : fixture;
  const answer = {
    data: { matches: r.rows.map(mapper) },
    meta: { generation: r.version, count: r.rows.length, ...(gate && { version: gate.version }) },
  };
  // send() answers a HEAD or a validator it matches before it measures a body: measured here for them. A GET is
  // measured by send() itself, once.
  if ((req.method === "HEAD" || req.headers.has("if-none-match")) && Buffer.byteLength(JSON.stringify(answer)) > SEASON_FIXTURES_MAX_BYTES)
    return tooHeavy(req);
  return send(req, answer, 200, {
    etag: gate ? gate.etag : fixtureEtag(req, r),
    ttl: PAGE_TTL,
    ...(gate && { stale: { revalidate: 300, error: 3600 } }),
    maxBytes: SEASON_FIXTURES_MAX_BYTES,
  });
}

// The overview statistics of a summary (legacy keys of team_statistics) and their columns.
// Labels are null as in team-stats.mjs: the provider's titles are not stored.
const SUMMARY_STATS = [
  ["expected_goals", "xg", null, "double"],
  ["total_shots", "shots", null, "integer"],
  ["ShotsOnTarget", "shots_on_target", null, "integer"],
  ["BallPossesion", "possession", null, "integer"],
  ["big_chance", "big_chances", null, "integer"],
  ["corners", "corners", null, "integer"],
];

const summarySql = `WITH f AS MATERIALIZED (SELECT * FROM api.match_detail_fixtures WHERE match_id=api.internal_id('match',$1))
SELECT g.version||':'||f.revision AS version,row_to_json(f) AS fixture,
 (SELECT json_agg(s ORDER BY s.side DESC) FROM api.match_sides s WHERE s.season_id=f.season_id AND s.match_id=f.match_id) sides,
 (SELECT coalesce(json_agg(json_build_object('id',x.id,
   'team_id',CASE WHEN x.team_id=f.home_internal_id THEN f.home_team_id WHEN x.team_id=f.away_internal_id THEN f.away_team_id ELSE x.team_public_id END,
   'player_id',x.player_public_id,
   'player_name',x.player_name,'minute',x.minute,'minute_added',x.minute_added,'period',x.period,'xg',x.xg,'is_goal',x.is_goal,'is_own_goal',x.is_own_goal)
   ORDER BY x.shot_no),'[]'::json) FROM api.match_shots x WHERE x.season_id=f.season_id AND x.match_id=f.match_id) shots,
 (SELECT row_to_json(d) FROM api.match_detail_state d WHERE d.season_id=f.season_id AND d.match_id=f.match_id) state,
 (SELECT json_build_object('listed',count(*),'played',count(*) FILTER(WHERE a.minutes>0),
   'graded',count(*) FILTER(WHERE a.minutes>0 AND a.grade IS NOT NULL),'xg',count(*) FILTER(WHERE a.minutes>0 AND a.xg IS NOT NULL),
   'xa',count(*) FILTER(WHERE a.minutes>0 AND a.xa IS NOT NULL))
   FROM api.match_player_summary a WHERE a.season_id=f.season_id AND a.match_id=f.match_id) players,
 (SELECT coalesce(json_agg(l ORDER BY l.grade_z DESC,l.id),'[]'::json) FROM (
   SELECT f.id||':'||api.public_id('player',a.player_id) id,api.public_id('player',a.player_id) player_id,f.id match_id,
   CASE WHEN a.team_id=f.home_internal_id THEN f.home_team_id WHEN a.team_id=f.away_internal_id THEN f.away_team_id ELSE api.public_id('team',a.team_id) END team_id,
   CASE WHEN a.team_id=f.home_internal_id THEN f.home_name WHEN a.team_id=f.away_internal_id THEN f.away_name ELSE a.team END team,
   a.player_name AS name,a.image_url,a.minutes,a.grade,a.grade_z,a.goals,a.assists
   FROM api.player_appearances a WHERE a.season_id=f.season_id AND a.match_id=f.match_id AND a.minutes>=60 AND a.grade_z IS NOT NULL
   ORDER BY a.grade_z DESC,1 LIMIT 5) l) leaders,
 f.referee AS referee,
 f.stadium AS stadium
FROM (${publication}) g,f`;

const camel = (k) => k.replace(/_([a-z])/g, (_, v) => v.toUpperCase());
const camelRow = (row) => Object.fromEntries(Object.entries(row).map(([k, v]) => [camel(k), v]));

export function summaryMatch(r) {
  const f = r.fixture;
  if (!r.state?.detail_collected) {
    const x = fixture(f);
    return {
      state: "pending",
      match: {
        id: x.id,
        leagueId: x.league.id,
        league: x.league.name,
        ...editionArtworkFields(f.edition_emblem_url),
        season: x.season,
        date: x.date,
        timeUtc: x.time_utc,
        status: x.status,
        home: { ...x.home_team, imageUrl: x.home_team.image_url, score: x.score_home },
        away: { ...x.away_team, imageUrl: x.away_team.image_url, score: x.score_away },
        shots: [],
        stats: [],
        coverage: {},
        warnings: [],
      },
    };
  }
  const sides = Object.fromEntries((r.sides || []).map((s) => [s.side, s]));
  const side = (name) => {
    const s = sides[name] || {};
    return {
      id: f[name + "_team_id"],
      name: f[name + "_name"],
      imageUrl: f[name + "_image_url"],
      formation: s.formation ?? null,
      coach: s.coach ?? null,
      score: f["score_" + name],
      xg: s.xg ?? null,
      shots: s.shots ?? null,
      shotsOnTarget: s.shots_on_target ?? null,
      possession: s.possession ?? null,
      lineupConfirmed: s.lineup_confirmed ?? null,
    };
  };
  const stats = SUMMARY_STATS.filter(([, column]) => sides.home?.[column] != null || sides.away?.[column] != null).map(
    ([key, column, label, format]) => ({
      key,
      label,
      home: sides.home?.[column] ?? null,
      away: sides.away?.[column] ?? null,
      homeRaw: sides.home?.[column] ?? null,
      awayRaw: sides.away?.[column] ?? null,
      format,
      reliable: true,
    }),
  );
  const n = r.players || {};
  return {
    state: "ready",
    match: {
      id: f.id,
      season: f.native_season ?? f.season,
      leagueId: f.league_id,
      league: f.league_name,
      ...editionArtworkFields(f.edition_emblem_url),
      country: f.country,
      date: f.day,
      timeUtc: f.time_utc,
      status: f.status,
      roundName: f.round_name,
      hasPlayoff: f.has_playoff,
      referee: r.referee,
      stadium: r.stadium,
      home: side("home"),
      away: side("away"),
      shots: (r.shots || []).map(camelRow),
      stats,
      coverage: {
        players: Boolean(r.state.player_stats_ok) && n.listed > 0,
        playerStats: n.played > 0,
        grades: n.graded > 0,
        xg: n.xg > 0,
        xa: n.xa > 0,
        shots: Boolean(r.state.shots_ok),
        teamStatsReliable: Boolean(r.state.team_stats_ok),
        listedPlayers: n.listed ?? 0,
        playedPlayers: n.played ?? 0,
        gradedPlayers: n.graded ?? 0,
        xgPlayers: n.xg ?? 0,
        xaPlayers: n.xa ?? 0,
      },
      warnings: [],
      warningCodes: [],
      detailCollected: true,
    },
  };
}

// Representation suffix for summary ETag invalidation across schema/label fixes (GH #417 Astra #9).
const SUMMARY_TAG_VER = "s2";

export async function summary(req, mid, read, clock = Date.now) {
  if (req.method === "HEAD" || req.headers.has("if-none-match")) {
    const [m] = await read(
      `SELECT g.version||':'||f.revision AS version,d.detail_collected,f.status,f.kickoff_at,f.day FROM (${publication}) g,api.match_detail_fixtures f
       LEFT JOIN api.match_detail_state d ON d.season_id=f.season_id AND d.match_id=f.match_id
       WHERE f.match_id=api.internal_id('match',$1)`,
      [mid],
    );
    if (!m) reject(404, "Match introuvable.");
    const ttl = m.detail_collected ? finishedMatchTtl(m.status, m.kickoff_at, m.day, clock()) : 0;
    const etag = tag(req, `${m.version}:${SUMMARY_TAG_VER}`);
    if (req.method === "HEAD" || matchesEtag(req.headers.get("if-none-match"), etag))
      return send(req, null, 200, { etag, ttl });
  }
  const [r] = await read(summarySql, [mid]);
  if (!r) reject(404, "Match introuvable.");
  const { state, match } = summaryMatch(r);
  match.summaryVersion = 1;
  match.leadingPlayers = (r.leaders || []).map(camelRow);
  const ttl = state === "ready" ? finishedMatchTtl(r.fixture.status, r.fixture.kickoff_at, r.fixture.day, clock()) : 0;
  return send(req, { data: { version: 1, state, match } }, 200, {
    etag: tag(req, `${r.version}:${SUMMARY_TAG_VER}`),
    maxBytes: 256 * 1024,
    ttl,
  });
}

export function createMatchRoute(read, { clock = Date.now } = {}) {
  return async (req, path, params) => {
    if (path === "/api/fixtures") return fixturePage(req, params, read);
    if (path === "/api/fixtures/season") return seasonFixtures(req, params, read, clock);
    const id = path.match(/^\/api\/matches\/(m_[A-Za-z0-9_]{6,9})\/summary$/);
    if (id) {
      if (!MATCH.test(id[1])) reject(404, "Match introuvable.");
      validateParams(params, []);
      return summary(req, id[1], read, clock);
    }
    return null;
  };
}
